#!/usr/bin/env python3
"""Local review UI for labelling `review` items (media-sensitive S-LABEL #143).

Usage:
  py -I review_app.py review.csv --out labels.csv [--port N] [--no-browser]

Serves a page on 127.0.0.1 (localhost only, never the LAN) in the user's
browser: it shows each original local media file (image, or video with
<video controls>) with buttons Sensivel / Nao sensivel / Pular 10 /
Pular 100 / Parar e salvar, plus keyboard shortcuts (S / N / 1 / 2 / Q).

Scale (150k libraries: labelling one by one is infeasible):
- the queue shows the most uncertain items first, where uncertainty is the
  divergence margin between the two models (abs(detector - second_opinion);
  a missing second opinion counts as maximally uncertain);
- items are grouped by score pattern (second-only-high, detector-only,
  agree-high, both-mid, weak-signals, mixed - cutoffs match the scan.py
  defaults 0.60/0.35); each group shows how many items a batch vote
  resolves, with "ver exemplos" jumping the main view to that pattern.
The goal is calibrating with hundreds of labels, not thousands: each vote
(one by one or batch) lands in labels.csv.

Resume: labels.csv is read on start and already-labelled paths are skipped;
every vote is appended to labels.csv IMMEDIATELY (flush + fsync), so stopping
(Ctrl+C or the Parar button) loses nothing.

labels.csv columns (the format that feeds the S04 calibration fixtures):
  path                 absolute path, exactly as in review.csv
  label                `sensitive` | `not_sensitive` (the user's vote)
  max_detector         detector score copied from review.csv
  max_second_opinion   second-opinion score copied from review.csv
  evidence             coarse evidence label copied from review.csv
  tier                 unit tier copied from review.csv (always `review`)
Scores travel with the label so S04 can fit thresholds from labels.csv
alone; paths let the owner re-join with the scan outputs. Anonymised
fixtures (scores only, no paths) are derived from this file, never from
the images - the agent calibrating S04 must never open the media.

Privacy: binds 127.0.0.1 only; /media serves ONLY files listed in
review.csv (by numeric index, never by path); nothing is uploaded, nothing
leaves the machine, no external requests (the page is a single inline
HTML document, no CDN).

Standard library only; runs with `py -I` (Windows native, no pip).
Exit codes: 0 = done/stopped (labels saved), 2 = usage or data error.
"""

import argparse
import csv
import json
import mimetypes
import os
import secrets
import sys
import threading
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import medialib as ml  # noqa: E402

HOST = "127.0.0.1"
VERSION = "2.0.15"
# Session token for CSRF: minted at startup, injected into the served page;
# every POST must echo it (X-Review-Token). simple text cross-origin POSTs
# (text/plain) carry neither this token nor Content-Type: application/json.
REVIEW_TOKEN = secrets.token_hex(16)


def allowed_hosts(port):
    """Loopback hosts this server may answer (DNS-rebinding guard, #229)."""
    return {"127.0.0.1:%d" % port, "localhost:%d" % port}

LABEL_YES = "sensitive"
LABEL_NO = "not_sensitive"
LABELS = (LABEL_YES, LABEL_NO)
LABELS_HEADER = ["path", "label", "max_detector", "max_second_opinion",
                 "evidence", "tier"]

# Advisory extra-pass buckets (tiebreak.py, #621): ordering + explicit batch
# votes by bucket. Never a tier change and never a propagation to other items.
TIEBREAK_BUCKETS = ("likely_sensitive", "unsure", "likely_safe")
TIEBREAK_TITLES = {
    "likely_sensitive": "Tiebreak: provavelmente sensível",
    "unsure": "Tiebreak: incerto",
    "likely_safe": "Tiebreak: provavelmente seguro",
}


def bucket_rank(bucket):
    """Queue order for the advisory bucket: likely_sensitive, unsure, likely_safe."""
    b = (bucket or "").strip()
    return TIEBREAK_BUCKETS.index(b) if b in TIEBREAK_BUCKETS else len(TIEBREAK_BUCKETS)

# Score-pattern buckets for batch labelling (150k-scale libraries: labelling
# one by one is infeasible, so the UI groups items whose scores look alike
# and offers one vote per group after seeing a few examples). Cutoffs match
# the scan.py defaults (--sensitive-at 0.60, --review-at 0.35); they only
# define the buckets, never the labels.
PATTERN_HI = 0.60
PATTERN_LO = 0.35
GROUP_TITLES = {
    "second-only-high": "Só a 2ª opinião acusa",
    "detector-only": "Só o detector acusa",
    "agree-high": "Ambos altos (mas em review)",
    "both-mid": "Ambos médios",
    "weak-signals": "Sinais fracos",
    "mixed": "Divergentes (outros)",
}
GROUP_ORDER = ["second-only-high", "detector-only", "agree-high",
               "both-mid", "weak-signals", "mixed"]


def _score(text):
    """Score text -> float or None (empty / garbage means 'model did not fire')."""
    if text is None:
        return None
    if isinstance(text, (int, float)):
        return float(text)
    text = text.strip()
    if not text:
        return None
    try:
        return float(text)
    except ValueError:
        return None


def uncertainty(det, second):
    """Divergence margin between the two models (0..1, higher = first in queue).

    The queue shows the most divergent items first: where the models most
    disagree, one of them is wrong, so a human label there teaches the S04
    calibration the most. A missing second opinion counts as maximally
    uncertain (only one model spoke). Accepts the raw review.csv strings.
    """
    d = _score(det)
    s = _score(second)
    if s is None:
        return 1.0
    return abs((d if d is not None else 0.0) - s)


def _sort_key(item):
    u = uncertainty(item["detector"], item["second"])
    d = _score(item["detector"])
    s = _score(item["second"])
    base = d if d is not None else 0.0
    avg = (base + (s if s is not None else base)) / 2.0
    return (-u, abs(avg - 0.5), item["path"])


def _item_sort_key(item):
    """Queue key: advisory bucket first (if present), then uncertainty order."""
    return (bucket_rank(item.get("bucket")),) + _sort_key(item)


def pattern_group(det, second, evidence="", hi=PATTERN_HI, lo=PATTERN_LO):
    """Bucket an item by score pattern (see GROUP_TITLES). Deterministic;
    accepts the raw review.csv strings. Evidence text does NOT change the
    bucket (it is shown per item and counted per group)."""
    d = _score(det)
    s = _score(second)
    d = d if d is not None else 0.0
    d_hi, d_mid, d_lo = d >= hi, lo <= d < hi, d < lo
    s_hi = s is not None and s >= hi
    s_mid = s is not None and lo <= s < hi
    s_lo = s is None or s < lo
    if d_hi and s_hi:
        return "agree-high"
    if s_hi and d_lo:
        return "second-only-high"  # e.g. second-only high on COVERED (#141)
    if (d_mid or d_hi) and s_lo:
        return "detector-only"     # e.g. mid detector + low second (#141)
    if d_mid and s_mid:
        return "both-mid"
    if d_lo and s_lo:
        return "weak-signals"
    return "mixed"


# ---- data -----------------------------------------------------------------

def load_review(path):
    """Read review.csv -> list of item dicts. Refuses files without a `path` column."""
    try:
        fh = open(path, newline="", encoding="utf-8-sig")
    except OSError as exc:
        raise ValueError("cannot read review.csv %r: %s" % (path, exc))
    with fh:
        reader = csv.DictReader(fh)
        if not reader.fieldnames or "path" not in reader.fieldnames:
            raise ValueError("review.csv %r has no `path` column" % path)
        items = []
        for row in reader:
            p = (row.get("path") or "").strip()
            if not p:
                continue
            items.append({
                "path": p,
                "kind": (row.get("kind") or "").strip(),
                "detector": (row.get("max_detector") or "").strip(),
                "second": (row.get("max_second_opinion") or "").strip(),
                "evidence": (row.get("evidence") or "").strip(),
                "tier": (row.get("tier") or "").strip(),
                "bucket": (row.get("tiebreak_bucket") or "").strip(),
                "tscore": (row.get("tiebreak_score") or "").strip(),
            })
    if not items:
        raise ValueError("review.csv %r holds no items" % path)
    return items


def normkey(path):
    """Resume key: exact path, case-folded on case-insensitive filesystems."""
    return os.path.normcase(os.path.abspath(path)) if os.path.isabs(path) else os.path.normcase(path)


def load_labels(path):
    """Read an existing labels.csv -> {normkey: label}. Missing file = {}."""
    voted = {}
    if not os.path.isfile(path):
        return voted
    with open(path, newline="", encoding="utf-8") as fh:
        reader = csv.DictReader(fh)
        if not reader.fieldnames or "path" not in reader.fieldnames \
                or "label" not in reader.fieldnames:
            raise ValueError("labels.csv %r is not a labels file "
                             "(needs `path` and `label` columns)" % path)
        for row in reader:
            p = (row.get("path") or "").strip()
            lab = (row.get("label") or "").strip()
            if p and lab in LABELS:
                voted.setdefault(normkey(p), lab)
    return voted


def ensure_labels_file(path):
    """Create labels.csv with the header if missing/empty (so resume works)."""
    if os.path.isfile(path) and os.path.getsize(path) > 0:
        return
    parent = os.path.dirname(os.path.abspath(path))
    os.makedirs(parent, exist_ok=True)
    with open(path, "w", newline="", encoding="utf-8") as fh:
        csv.writer(fh).writerow(LABELS_HEADER)


def repair_truncated_tail(path, header_len):
    """Drop a trailing partial row left by a kill mid-append (#229).

    A vote is one CSV row; a kill between the write() and the fsync can leave
    the file ending mid-row. The next append would glue onto it: the row
    parses as garbage and csv.DictReader silently drops the vote while the UI
    already said "saved". Returns True when bytes were added/removed. Only
    the last row is ever touched; strict UTF-8 decode treats a torn
    multibyte character as a truncated tail.
    """
    try:
        with open(path, "rb") as fh:
            raw = fh.read()
    except OSError:
        return False
    if not raw:
        return False
    lines = raw.split(b"\n")
    if raw.endswith(b"\n"):
        last = lines[-2] if len(lines) >= 2 else b""
        if not last:
            return False
        try:
            ncols = len(next(csv.reader([last.decode("utf-8")])))
        except (UnicodeDecodeError, csv.Error):
            with open(path, "wb") as fh:
                fh.write(b"\n".join(lines[:-2]) + b"\n")
            return True
        if ncols < header_len:
            with open(path, "wb") as fh:
                fh.write(b"\n".join(lines[:-2]) + b"\n")
            return True
        return False
    last = lines[-1]
    try:
        ncols = len(next(csv.reader([last.decode("utf-8")])))
    except (UnicodeDecodeError, csv.Error):
        with open(path, "wb") as fh:
            fh.write(b"\n".join(lines[:-1]) + b"\n")
        return True
    if ncols < header_len:
        with open(path, "wb") as fh:
            fh.write(b"\n".join(lines[:-1]) + b"\n")
        return True
    with open(path, "ab") as fh:
        fh.write(b"\n")
    return True


def media_kind(path):
    """'video' when the OS maps the suffix to video/*, else 'image'."""
    guessed, _ = mimetypes.guess_type(path)
    if guessed and guessed.split("/")[0] == "video":
        return "video"
    return "image"


def content_type(path):
    guessed, _ = mimetypes.guess_type(path)
    return guessed or "application/octet-stream"


# ---- server state ----------------------------------------------------------

class _Group:
    """Mutable per-pattern counters; to_json() is what /api/groups serves."""

    def __init__(self, key):
        self.key = key
        self.title = GROUP_TITLES[key]
        self.total = 0
        self.remaining = 0
        self.top_u = 0.0
        self.covered = 0
        self.exposed = 0
        self.other = 0

    def to_json(self):
        return {"key": self.key, "title": self.title, "total": self.total,
                "remaining": self.remaining, "top_u": self.top_u,
                "evidence": {"covered": self.covered, "exposed": self.exposed,
                             "other": self.other}}


class ReviewState:
    def __init__(self, items, labels_path, voted, learn_model=None,
                 learn_plan=None, learn_near_dup=False, learn_dup_distance=None):
        self.items = items
        self.labels_path = labels_path
        self.lock = threading.Lock()
        self.voted = dict(voted)  # normkey -> label (resume + this session)
        self.learn_model = learn_model
        self.learn_near_dup = bool(learn_near_dup)
        self.learn_dup_distance = learn_dup_distance
        self.learn_scores = {}
        self.dup_groups_by_index = {}
        self.dup_group_list = []
        if learn_model is not None or self.learn_near_dup:
            import learn_review as lr
            plan_by_key = {}
            if learn_plan:
                plan_by_key = lr.plan_units_by_path(learn_plan)
            if learn_model is not None:
                for i, it in enumerate(items):
                    unit = plan_by_key.get(lr._key(it["path"]))
                    score = lr.score_review_item(learn_model, it, unit)
                    if score is not None:
                        self.learn_scores[i] = float(score)
            if self.learn_near_dup:
                probe = []
                for it in items:
                    unit = plan_by_key.get(lr._key(it["path"]))
                    sha = lr.content_hash(unit) if unit else None
                    probe.append({"path": it["path"], "sha256": sha})
                threshold = (lr.NEAR_DUP_DISTANCE if learn_dup_distance is None
                             else int(learn_dup_distance))
                groups = lr.group_near_duplicates(probe, threshold=threshold)
                self.dup_group_list = groups
                for g in groups:
                    for idx in g["members"]:
                        self.dup_groups_by_index[idx] = g["key"]

    def remaining(self):
        """Unlabelled items, most uncertain (divergent) first; opt-in re-rank."""
        with self.lock:
            out = []
            for i, it in enumerate(self.items):
                if normkey(it["path"]) not in self.voted:
                    row = {"index": i,
                           "name": os.path.basename(it["path"]),
                           "kind": media_kind(it["path"]),
                           "group": pattern_group(it["detector"], it["second"],
                                                  it["evidence"]),
                           "detector": it["detector"],
                           "second": it["second"],
                           "evidence": it["evidence"],
                           "tier": it["tier"]}
                    if (it.get("bucket") or "").strip():
                        row["bucket"] = it["bucket"]
                        row["tscore"] = it.get("tscore") or ""
                    if self.learn_model is not None and i in self.learn_scores:
                        row["learn_score"] = round(self.learn_scores[i], 6)
                    if self.learn_near_dup and i in self.dup_groups_by_index:
                        row["dup_group"] = self.dup_groups_by_index[i]
                    out.append(row)
        if self.learn_model is not None:
            def learn_key(q):
                score = self.learn_scores.get(q["index"])
                item = self.items[q["index"]]
                base = _sort_key(item)
                return (bucket_rank(item.get("bucket")),
                        0 if score is not None else 1,
                        -(score if score is not None else 0.0), base)
            out.sort(key=learn_key)
        else:
            out.sort(key=lambda q: _item_sort_key(self.items[q["index"]]))
        return out

    def has_buckets(self):
        return any((it.get("bucket") or "").strip() for it in self.items)

    def bucket_info(self):
        """Advisory tiebreak bucket counters (total and still unlabelled)."""
        if not self.has_buckets():
            return []
        with self.lock:
            counts = {b: [0, 0] for b in TIEBREAK_BUCKETS}
            for it in self.items:
                b = (it.get("bucket") or "").strip()
                if b not in counts:
                    continue
                counts[b][0] += 1
                if normkey(it["path"]) not in self.voted:
                    counts[b][1] += 1
            return [{"key": b, "title": TIEBREAK_TITLES[b], "total": counts[b][0],
                     "remaining": counts[b][1]} for b in TIEBREAK_BUCKETS]

    def vote_bucket(self, bucket, label):
        """Explicit one-click batch vote for one advisory bucket only.

        The owner clicks the button: nothing is automatic, and voting a bucket
        never labels another bucket (no propagation). Each selected row is
        appended immediately (resume-safe). Returns (ok, info|error).
        """
        if bucket not in TIEBREAK_BUCKETS:
            return False, "unknown tiebreak bucket %r" % (bucket,)
        if label not in LABELS:
            return False, "label must be one of %s" % (list(LABELS),)
        with self.lock:
            targets = [it for it in self.items
                       if (it.get("bucket") or "").strip() == bucket
                       and normkey(it["path"]) not in self.voted]
            targets.sort(key=_item_sort_key)
            applied = 0
            try:
                if not os.path.isfile(self.labels_path) or \
                        os.path.getsize(self.labels_path) == 0:
                    parent = os.path.dirname(os.path.abspath(self.labels_path))
                    os.makedirs(parent, exist_ok=True)
                    with open(self.labels_path, "w", newline="",
                              encoding="utf-8") as fh:
                        csv.writer(fh).writerow(LABELS_HEADER)
                else:
                    repair_truncated_tail(self.labels_path, len(LABELS_HEADER))
                with open(self.labels_path, "a", newline="", encoding="utf-8") as fh:
                    writer = csv.writer(fh)
                    for item in targets:
                        writer.writerow([item["path"], label, item["detector"],
                                         item["second"], item["evidence"], item["tier"]])
                        self.voted[normkey(item["path"])] = label
                        applied += 1
                    fh.flush()
                    os.fsync(fh.fileno())
            except OSError as exc:
                return False, {"applied": applied,
                               "error": "cannot append to labels.csv: %s" % exc}
            labelled, total = self._counts_locked()
        return True, {"applied": applied, "labelled": labelled, "total": total,
                      "saved_in": self.labels_path}

    def dup_groups(self):
        """Near-duplicate groups (advisory grouping only; no auto-labels)."""
        if not self.learn_near_dup:
            return []
        with self.lock:
            labelled = set(self.voted)
            out = []
            for g in self.dup_group_list:
                members = [{"index": idx,
                            "name": os.path.basename(self.items[idx]["path"])}
                           for idx in g["members"]]
                remaining = sum(
                    1 for idx in g["members"]
                    if normkey(self.items[idx]["path"]) not in labelled)
                out.append({"key": g["key"], "title": "Similares",
                            "total": len(g["members"]), "remaining": remaining,
                            "members": members})
            return out

    def vote_dup_group(self, group, label):
        """Explicit one-click group vote (never automatic, never safe-copied)."""
        if not self.learn_near_dup:
            return False, "near-duplicate grouping is off"
        if label not in LABELS:
            return False, "label must be one of %s" % (list(LABELS),)
        group_entry = next((g for g in self.dup_group_list
                            if g["key"] == group), None)
        if group_entry is None:
            return False, "unknown duplicate group %r" % (group,)
        with self.lock:
            targets = [self.items[idx] for idx in group_entry["members"]
                       if normkey(self.items[idx]["path"]) not in self.voted]
            applied = 0
            try:
                repair_truncated_tail(self.labels_path, len(LABELS_HEADER))
                with open(self.labels_path, "a", newline="", encoding="utf-8") as fh:
                    writer = csv.writer(fh)
                    for item in targets:
                        writer.writerow([item["path"], label, item["detector"],
                                         item["second"], item["evidence"], item["tier"]])
                        self.voted[normkey(item["path"])] = label
                        applied += 1
                    fh.flush()
                    os.fsync(fh.fileno())
            except OSError as exc:
                return False, {"applied": applied,
                               "error": "cannot append to labels.csv: %s" % exc}
            labelled, total = self._counts_locked()
        return True, {"applied": applied, "labelled": labelled, "total": total,
                      "saved_in": self.labels_path}

    def counts(self):
        with self.lock:
            labelled = sum(1 for it in self.items if normkey(it["path"]) in self.voted)
        return labelled, len(self.items)

    def vote(self, index, label):
        """Append one vote immediately. Returns (ok, info|error)."""
        if label not in LABELS:
            return False, "label must be one of %s" % (list(LABELS),)
        if not isinstance(index, int) or not 0 <= index < len(self.items):
            return False, "unknown item"
        item = self.items[index]
        row = [item["path"], label, item["detector"], item["second"],
               item["evidence"], item["tier"]]
        with self.lock:
            if normkey(item["path"]) in self.voted:
                return True, {"duplicate": True, "saved_in": self.labels_path}
            try:
                repair_truncated_tail(self.labels_path, len(LABELS_HEADER))
                with open(self.labels_path, "a", newline="", encoding="utf-8") as fh:
                    csv.writer(fh).writerow(row)
                    fh.flush()
                    os.fsync(fh.fileno())
            except OSError as exc:
                return False, "cannot append to labels.csv: %s" % exc
            self.voted[normkey(item["path"])] = label
            labelled, total = self._counts_locked()
        return True, {"duplicate": False, "labelled": labelled, "total": total,
                      "saved_in": self.labels_path}

    def _counts_locked(self):
        labelled = sum(1 for it in self.items if normkey(it["path"]) in self.voted)
        return labelled, len(self.items)

    def group_info(self):
        """Per-pattern counters: total, still unlabelled (what a batch vote
        resolves), top uncertainty, evidence split over the remaining items."""
        with self.lock:
            groups = {key: _Group(key) for key in GROUP_ORDER}
            for it in self.items:
                key = pattern_group(it["detector"], it["second"], it["evidence"])
                g = groups[key]
                g.total += 1
                if normkey(it["path"]) in self.voted:
                    continue
                g.remaining += 1
                u = uncertainty(it["detector"], it["second"])
                if u > g.top_u:
                    g.top_u = u
                ev = (it["evidence"] or "").lower()
                if "covered" in ev:
                    g.covered += 1
                elif "exposed" in ev:
                    g.exposed += 1
                else:
                    g.other += 1
            return sorted((g.to_json() for g in groups.values()),
                          key=lambda g: (-g["top_u"], g["key"]))

    def vote_group(self, group, label):
        """Label every still-unlabelled item of a pattern group at once.
        Each row is appended immediately (resume-safe). Returns (ok, info)."""
        if group not in GROUP_TITLES:
            return False, "unknown group %r" % (group,)
        if label not in LABELS:
            return False, "label must be one of %s" % (list(LABELS),)
        with self.lock:
            targets = [it for it in self.items
                       if pattern_group(it["detector"], it["second"], it["evidence"]) == group
                       and normkey(it["path"]) not in self.voted]
            targets.sort(key=_sort_key)
            applied = 0
            try:
                repair_truncated_tail(self.labels_path, len(LABELS_HEADER))
                with open(self.labels_path, "a", newline="", encoding="utf-8") as fh:
                    writer = csv.writer(fh)
                    for it in targets:
                        writer.writerow([it["path"], label, it["detector"], it["second"],
                                         it["evidence"], it["tier"]])
                        self.voted[normkey(it["path"])] = label
                        applied += 1
                    fh.flush()
                    os.fsync(fh.fileno())
            except OSError as exc:
                return False, {"applied": applied,
                               "error": "cannot append to labels.csv: %s" % exc}
            labelled, total = self._counts_locked()
        return True, {"applied": applied, "labelled": labelled, "total": total,
                      "saved_in": self.labels_path}


# ---- HTTP ------------------------------------------------------------------

PAGE = """<!DOCTYPE html>
<html lang="pt-BR">
<head>
<meta charset="utf-8">
<title>Revisar mídia sensível</title>
<style>
body{font-family:sans-serif;max-width:900px;margin:2em auto;padding:0 1em;background:#111;color:#eee}
#stage{background:#000;display:flex;align-items:center;justify-content:center;min-height:320px;margin:1em 0}
#stage img,#stage video{max-width:100%;max-height:60vh}
#meta{color:#ccc;font-size:.9em;margin:.5em 0;min-height:2.5em}
#prog{font-size:1.1em;margin:.5em 0}
button{font-size:1.05em;margin:.25em;padding:.6em 1em;cursor:pointer}
#yes{background:#7a1f1f;color:#fff}
#no{background:#1f5c2e;color:#fff}
#stop{background:#333;color:#fff}
kbd{background:#333;border:1px solid #666;border-radius:4px;padding:0 .4em}
</style>
</head>
<body>
<h1>Revisar mídia</h1>
<p style="color:#f66;font-weight:bold">Privado: esta página mostra os ficheiros originais. Não partilhe este endereço.</p>
<div id="prog">a ligar…</div>
<div id="stage"><span id="empty">a carregar a fila…</span></div>
<div id="meta"></div>
<div>
<button id="yes" title="S">Sensível (S)</button>
<button id="no" title="N">Não sensível (N)</button>
<button id="sk10" title="1">Pular 10 (1)</button>
<button id="sk100" title="2">Pular 100 (2)</button>
<button id="stop" title="Q">Parar e salvar (Q)</button>
</div>
<p style="color:#999">Cada voto é salvo na hora em <code>labels.csv</code>. Pode parar quando quiser — ao voltar, continua de onde parou.</p>
<h2>Grupos por padrão de scores</h2>
<p style="color:#999">A fila mostra primeiro os casos em que os dois modelos mais divergem (mais informativos para calibrar). Cada grupo reúne itens com o mesmo padrão de scores: veja alguns exemplos e, se o padrão estiver claro, rotule o grupo inteiro de uma vez — o número entre parênteses diz quantos itens o lote resolve.</p>
<div id="groups"></div>
<script>
let queue = [], pos = 0, total = 0, done0 = 0;
const TOKEN = "@@TOKEN@@";
function postOpts(obj) {
  return {method: "POST",
    headers: {"Content-Type": "application/json", "X-Review-Token": TOKEN},
    body: JSON.stringify(obj)};
}
async function loadQueue() {
  const s = await (await fetch("/api/queue")).json();
  queue = s.remaining; total = s.total; done0 = s.labelled; pos = 0;
  render();
}
async function loadGroups() {
  const g = await (await fetch("/api/groups")).json();
  renderGroups(g.groups);
}
function el(id) { return document.getElementById(id); }
function render() {
  el("prog").textContent = (done0 + pos) + " de " + total;
  const stage = el("stage"), meta = el("meta");
  if (pos >= queue.length) {
    stage.innerHTML = "<p>Concluído — tudo rotulado. Pode fechar esta aba.</p>";
    meta.textContent = "";
    return;
  }
  const it = queue[pos];
  stage.innerHTML = "";
  let m;
  if (it.kind === "video") {
    m = document.createElement("video");
    m.controls = true;
    m.preload = "metadata";
    const src = document.createElement("source");
    src.src = "/media?i=" + it.index;
    m.appendChild(src);
  } else {
    m = document.createElement("img");
    m.alt = "item em revisão";
    m.src = "/media?i=" + it.index;
    m.onerror = function () {
      // textContent (never innerHTML): the name comes from the local scan
      // output and must not be parsed as markup.
      stage.textContent = "";
      const p = document.createElement("p");
      p.textContent = "ficheiro não encontrado: " + it.name + " (pode pular)";
      stage.appendChild(p);
    };
  }
  stage.appendChild(m);
  // textContent (never innerHTML): names/scores come from the local scan
  // output and must not be parsed as markup.
  meta.textContent = it.name + "  ·  detector " + (it.detector || "?") +
    "  ·  2ª opinião " + (it.second || "?") +
    (it.evidence ? "  ·  " + it.evidence : "") +
    (it.bucket ? "  ·  tiebreak " + it.bucket + (it.tscore ? " (" + it.tscore + ")" : "") : "");
}
async function vote(label) {
  if (pos >= queue.length) return;
  const it = queue[pos];
  await fetch("/api/vote", postOpts({index: it.index, label: label}));
  pos++;
  render();
  loadGroups();
}
function renderGroups(groups) {
  // DOM methods + textContent only (titles/counters are server data).
  const box = document.getElementById("groups");
  box.textContent = "";
  groups.forEach(function (g) {
    const div = document.createElement("div");
    div.style.cssText = "border:1px solid #444;padding:.5em 1em;margin:.4em 0";
    const head = document.createElement("b");
    head.textContent = g.title + " — restam " + g.remaining + " de " + g.total;
    div.appendChild(head);
    const ev = document.createElement("span");
    ev.style.color = "#999";
    ev.textContent = "  (covered " + g.evidence.covered +
      ", exposed " + g.evidence.exposed + ", outros " + g.evidence.other + ")";
    div.appendChild(ev);
    div.appendChild(document.createElement("br"));
    function btn(text, fn, disabled) {
      const b = document.createElement("button");
      b.textContent = text;
      b.disabled = !!disabled;
      b.onclick = fn;
      div.appendChild(b);
      return b;
    }
    btn("Sensível (resolve " + g.remaining + ")", function () {
      voteGroup(g.key, "sensitive");
    }, g.remaining === 0);
    btn("Não sensível (resolve " + g.remaining + ")", function () {
      voteGroup(g.key, "not_sensitive");
    }, g.remaining === 0);
    btn("ver exemplos", function () { showExample(g.key); }, g.remaining === 0);
    box.appendChild(div);
  });
}
async function voteGroup(key, label) {
  await fetch("/api/vote_group", postOpts({group: key, label: label}));
  loadQueue();
  loadGroups();
}
function showExample(key) {
  const i = queue.findIndex(function (q) { return q.group === key; });
  if (i >= 0) {
    pos = i;
    render();
    document.getElementById("stage").scrollIntoView();
  }
}
function skip(n) { pos = Math.min(pos + n, queue.length); render(); }
async function stop() {
  await fetch("/api/stop", postOpts({}));
  document.body.innerHTML = "<p>Salvo em labels.csv. Pode fechar esta aba.</p>";
}
el("yes").onclick = function () { vote("sensitive"); };
el("no").onclick = function () { vote("not_sensitive"); };
el("sk10").onclick = function () { skip(10); };
el("sk100").onclick = function () { skip(100); };
el("stop").onclick = stop;
document.addEventListener("keydown", function (e) {
  if (e.target && (e.target.tagName === "INPUT" || e.target.tagName === "TEXTAREA")) return;
  const k = e.key.toLowerCase();
  if (k === "s") vote("sensitive");
  else if (k === "n") vote("not_sensitive");
  else if (k === "1") skip(10);
  else if (k === "2") skip(100);
  else if (k === "q" || k === "escape") stop();
});
loadQueue();
loadGroups();
</script>
</body>
</html>
"""


DUP_GROUP_PAGE = """
<h2>Similares (quase duplicados)</h2>
<p style="color:#999">Agrupamento só para revisão em um clique: nada é rotulado automaticamente e um veredicto "não sensível" nunca é copiado para um similar. Rotular o grupo abaixo é uma ação explícita sua.</p>
<div id="dupgroups"></div>
<script>
async function loadDupGroups() {
  const r = await (await fetch("/api/dup_groups")).json();
  const box = document.getElementById("dupgroups");
  box.textContent = "";
  (r.groups || []).forEach(function (g) {
    const div = document.createElement("div");
    div.style.cssText = "border:1px solid #444;padding:.5em 1em;margin:.4em 0";
    const head = document.createElement("b");
    head.textContent = g.title + " " + g.key + " — restam " + g.remaining + " de " + g.total;
    div.appendChild(head);
    div.appendChild(document.createElement("br"));
    function btn(text, fn, disabled) {
      const b = document.createElement("button");
      b.textContent = text;
      b.disabled = !!disabled;
      b.onclick = fn;
      div.appendChild(b);
      return b;
    }
    btn("ver exemplos", function () { showDupExample(g.key); }, g.remaining === 0);
    btn("Sensível (grupo explícito)", function () { voteDupGroup(g.key, "sensitive"); }, g.remaining === 0);
    btn("Não sensível (grupo explícito)", function () { voteDupGroup(g.key, "not_sensitive"); }, g.remaining === 0);
    box.appendChild(div);
  });
}
async function voteDupGroup(key, label) {
  await fetch("/api/vote_dup_group", postOpts({group: key, label: label}));
  loadQueue(); loadGroups(); loadDupGroups();
}
function showDupExample(key) {
  const i = queue.findIndex(function (q) { return q.dup_group === key; });
  if (i >= 0) { pos = i; render(); document.getElementById("stage").scrollIntoView(); }
}
loadDupGroups();
</script>
"""


BUCKET_PAGE = """
<h2>Buckets do passe extra (tiebreak, opt-in)</h2>
<p style="color:#999">Os buckets são só orientação do modelo extra: nada muda de tier e nada é auto-limpo. A fila ordena por bucket (provavelmente sensível, incerto, provavelmente seguro). Rotular um bucket inteiro é uma ação explícita sua e não propaga o voto para outros buckets ou itens.</p>
<div id="tbbuckets"></div>
<script>
async function loadBuckets() {
  const r = await (await fetch("/api/buckets")).json();
  const box = document.getElementById("tbbuckets");
  box.textContent = "";
  (r.buckets || []).forEach(function (g) {
    const div = document.createElement("div");
    div.style.cssText = "border:1px solid #444;padding:.5em 1em;margin:.4em 0";
    const head = document.createElement("b");
    head.textContent = g.title + " — restam " + g.remaining + " de " + g.total;
    div.appendChild(head);
    div.appendChild(document.createElement("br"));
    function btn(text, fn, disabled) {
      const b = document.createElement("button");
      b.textContent = text;
      b.disabled = !!disabled;
      b.onclick = fn;
      div.appendChild(b);
      return b;
    }
    btn("Sensível (bucket explícito)", function () { voteBucket(g.key, "sensitive"); }, g.remaining === 0);
    btn("Não sensível (bucket explícito)", function () { voteBucket(g.key, "not_sensitive"); }, g.remaining === 0);
    btn("ver exemplos", function () { showBucketExample(g.key); }, g.remaining === 0);
    box.appendChild(div);
  });
}
async function voteBucket(key, label) {
  await fetch("/api/vote_bucket", postOpts({bucket: key, label: label}));
  loadQueue(); loadGroups(); loadBuckets();
}
function showBucketExample(key) {
  const i = queue.findIndex(function (q) { return q.bucket === key; });
  if (i >= 0) { pos = i; render(); document.getElementById("stage").scrollIntoView(); }
}
loadBuckets();
</script>
"""


class ReviewServer(ThreadingHTTPServer):
    """HTTP server on 127.0.0.1 carrying the review state (one port, one run)."""

    state = None  # set per instance by serve(); handlers read self._state()

    def __init__(self, port, state, token=None):
        self.state = state
        # One random CSRF token per run; the served page carries it and every
        # POST must echo it (X-Review-Token).
        self.token = token if token is not None else REVIEW_TOKEN
        super().__init__((HOST, port), Handler)
        self.daemon_threads = True


class Handler(BaseHTTPRequestHandler):
    server_version = "ReviewApp/" + VERSION

    def log_message(self, format, *args):  # quiet: stdout stays for the user
        pass

    def _state(self):
        # getattr: BaseServer's stub knows no `state`; ReviewServer always sets it.
        return getattr(self.server, "state")

    def _json(self, obj, status=200):
        body = json.dumps(obj).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _page(self):
        token = getattr(self.server, "token", "") or ""
        page = PAGE.replace("@@TOKEN@@", token)
        if self._state().learn_near_dup:
            page = page.replace("</body>", DUP_GROUP_PAGE + "\n</body>")
        if self._state().has_buckets():
            page = page.replace("</body>", BUCKET_PAGE + "\n</body>")
        body = page.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _host_ok(self):
        """Refuse requests whose Host is not this loopback server (#229)."""
        raw = (self.headers.get("Host") or "").strip().lower()
        if raw.endswith(":80"):
            raw = raw[:-3]
        port = self.server.server_address[1]
        return raw in allowed_hosts(port)

    def _json_post_ok(self):
        """Require fetch-style JSON posts + the per-run token (#229)."""
        ctype = (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
        if ctype != "application/json":
            self._json({"error": "content-type must be application/json"}, 403)
            return False
        token = self.headers.get("X-Review-Token") or ""
        want = getattr(self.server, "token", "") or ""
        if not want or not secrets.compare_digest(token, want):
            self._json({"error": "bad or missing X-Review-Token"}, 403)
            return False
        return True

    def do_GET(self):
        parts = urlsplit(self.path)
        if parts.path in ("/", "/api/queue", "/api/groups", "/media") \
                and not self._host_ok():
            return self._json({"error": "bad host"}, 403)
        if parts.path == "/":
            return self._page()
        if parts.path == "/api/queue":
            state = self._state()
            labelled, total = state.counts()
            return self._json({"labelled": labelled, "total": total,
                               "remaining": state.remaining()})
        if parts.path == "/api/groups":
            return self._json({"groups": self._state().group_info()})
        if parts.path == "/api/buckets":
            if not self._host_ok():
                return self._json({"error": "bad host"}, 403)
            return self._json({"buckets": self._state().bucket_info()})
        if parts.path == "/api/dup_groups":
            if not self._state().learn_near_dup:
                return self._json({"error": "not found"}, 404)
            if not self._host_ok():
                return self._json({"error": "bad host"}, 403)
            return self._json({"groups": self._state().dup_groups()})
        if parts.path == "/media":
            try:
                idx = int(parse_qs(parts.query).get("i", [""])[0])
            except ValueError:
                return self._json({"error": "bad index"}, 400)
            items = self._state().items
            if not 0 <= idx < len(items):
                return self._json({"error": "unknown item"}, 404)
            path = items[idx]["path"]
            if not os.path.isfile(path):
                return self._json({"error": "file not found"}, 404)
            try:
                fh = open(path, "rb")
            except OSError:
                return self._json({"error": "cannot read file"}, 404)
            with fh:
                try:
                    size = os.fstat(fh.fileno()).st_size
                    self.send_response(200)
                    self.send_header("Content-Type", content_type(path))
                    self.send_header("Content-Length", str(size))
                    self.end_headers()
                    while True:
                        chunk = fh.read(1024 * 64)
                        if not chunk:
                            break
                        self.wfile.write(chunk)
                except (BrokenPipeError, ConnectionResetError):
                    pass
            return
        return self._json({"error": "not found"}, 404)

    def do_POST(self):
        parts = urlsplit(self.path)
        if parts.path == "/api/vote_dup_group":
            if not self._state().learn_near_dup:
                return self._json({"error": "not found"}, 404)
        if parts.path not in ("/api/stop", "/api/vote", "/api/vote_group",
                              "/api/vote_dup_group", "/api/vote_bucket"):
            return self._json({"error": "not found"}, 404)
        if not self._host_ok():
            return self._json({"error": "bad host"}, 403)
        if not self._json_post_ok():
            return
        if parts.path == "/api/stop":
            length = int(self.headers.get("Content-Length") or 0)
            if length:
                self.rfile.read(length)
            self._json({"saved_in": self._state().labels_path})
            threading.Thread(target=self.server.shutdown, daemon=True).start()
            return
        if parts.path == "/api/vote":
            try:
                length = int(self.headers.get("Content-Length") or 0)
                payload = json.loads(self.rfile.read(length).decode("utf-8") or "{}")
            except (ValueError, UnicodeDecodeError):
                return self._json({"error": "bad json"}, 400)
            ok, info = self._state().vote(payload.get("index"), payload.get("label"))
            if ok:
                return self._json({"ok": True, "detail": info})
            return self._json({"error": info}, 422)
        if parts.path == "/api/vote_group":
            try:
                length = int(self.headers.get("Content-Length") or 0)
                payload = json.loads(self.rfile.read(length).decode("utf-8") or "{}")
            except (ValueError, UnicodeDecodeError):
                return self._json({"error": "bad json"}, 400)
            if not isinstance(payload.get("group"), str):
                return self._json({"error": "group must be a string"}, 422)
            ok, info = self._state().vote_group(payload.get("group"), payload.get("label"))
            if ok:
                return self._json({"ok": True, "applied": info["applied"], "detail": info})
            if isinstance(info, dict):
                return self._json({"error": info.get("error"), "applied": info.get("applied")},
                                  500)
            return self._json({"error": info}, 422)
        if parts.path == "/api/vote_dup_group":
            try:
                length = int(self.headers.get("Content-Length") or 0)
                payload = json.loads(self.rfile.read(length).decode("utf-8") or "{}")
            except (ValueError, UnicodeDecodeError):
                return self._json({"error": "bad json"}, 400)
            if not isinstance(payload.get("group"), str):
                return self._json({"error": "group must be a string"}, 422)
            ok, info = self._state().vote_dup_group(payload.get("group"),
                                                    payload.get("label"))
            if ok:
                return self._json({"ok": True, "applied": info["applied"],
                                   "detail": info})
            if isinstance(info, dict):
                return self._json({"error": info.get("error"),
                                   "applied": info.get("applied")}, 500)
            return self._json({"error": info}, 422)
        if parts.path == "/api/vote_bucket":
            try:
                length = int(self.headers.get("Content-Length") or 0)
                payload = json.loads(self.rfile.read(length).decode("utf-8") or "{}")
            except (ValueError, UnicodeDecodeError):
                return self._json({"error": "bad json"}, 400)
            if not isinstance(payload.get("bucket"), str):
                return self._json({"error": "bucket must be a string"}, 422)
            ok, info = self._state().vote_bucket(payload.get("bucket"),
                                                 payload.get("label"))
            if ok:
                return self._json({"ok": True, "applied": info["applied"],
                                   "detail": info})
            if isinstance(info, dict):
                return self._json({"error": info.get("error"),
                                   "applied": info.get("applied")}, 500)
            return self._json({"error": info}, 422)
        return self._json({"error": "not found"}, 404)


# ---- CLI -------------------------------------------------------------------

def build_parser():
    ap = argparse.ArgumentParser(
        description="Local review UI: label each media in review.csv as "
                    "sensitive / not_sensitive (%s only, nothing leaves the machine)." % HOST)
    ap.allow_abbrev = False  # #287: refuse abbreviated flags
    ap.add_argument("review_csv", help="review.csv written by scan.py")
    ap.add_argument("--out", required=True, help="labels.csv to write/append (resume supported)")
    ap.add_argument("--port", type=int, default=0,
                    help="local port (default: 0 = picked by the OS)")
    ap.add_argument("--no-browser", action="store_true",
                    help="print the URL instead of opening the browser")
    ap.add_argument("--learn-model",
                    help="opt-in: local learn-review model JSON to re-rank the "
                         "queue (re-rank only; never auto-clears or changes tiers)")
    ap.add_argument("--learn-plan",
                    help="optional plan.json joined by path for cached "
                         "embeddings/content hashes")
    ap.add_argument("--learn-near-dup", action="store_true",
                    help="opt-in: group near-duplicates (pHash/dHash) for "
                         "explicit one-click review; never auto-labels")
    ap.add_argument("--learn-dup-distance", type=int,
                    help="near-duplicate Hamming distance threshold (0..64; default 8)")
    return ap


def serve(state, port, token=None):
    return ReviewServer(port, state, token=token)


def main(argv=None):
    ml.fix_stdio()
    args = build_parser().parse_args(argv)
    try:
        items = load_review(args.review_csv)
        voted = load_labels(args.out)
        ensure_labels_file(args.out)
    except ValueError as exc:
        print("review_app: error: %s" % exc, file=sys.stderr)
        return 2
    remaining = [it for it in items if normkey(it["path"]) not in voted]
    if not remaining:
        print("review_app: nothing to review (%d item(s), all already in %s)."
              % (len(items), args.out))
        return 0
    learn_model = None
    learn_plan = None
    if args.learn_model or args.learn_plan or args.learn_near_dup \
            or args.learn_dup_distance is not None:
        if args.learn_dup_distance is not None and not args.learn_near_dup:
            print("review_app: error: --learn-dup-distance requires --learn-near-dup",
                  file=sys.stderr)
            return 2
        try:
            import learn_review as lr
            if args.learn_model:
                learn_model = lr.load_model(args.learn_model)
            if args.learn_plan:
                learn_plan = lr.load_plan(args.learn_plan)
            if args.learn_dup_distance is not None and \
                    not (0 <= args.learn_dup_distance <= 64):
                raise ValueError("--learn-dup-distance must be in 0..64")
        except (OSError, ValueError) as exc:
            print("review_app: error: %s" % exc, file=sys.stderr)
            return 2
    state = ReviewState(items, os.path.abspath(args.out), voted,
                        learn_model=learn_model, learn_plan=learn_plan,
                        learn_near_dup=args.learn_near_dup,
                        learn_dup_distance=args.learn_dup_distance)
    try:
        server = serve(state, args.port)
    except OSError as exc:
        print("review_app: error: cannot bind %s:%d: %s" % (HOST, args.port, exc),
              file=sys.stderr)
        return 2
    url = "http://%s:%d/" % (HOST, server.server_address[1])
    print("review_app: %d item(s), %d already labelled in %s."
          % (len(items), len(items) - len(remaining), args.out))
    print("review_app: queue order is uncertainty-first (model divergence); "
          "pattern groups with batch votes are on the page.")
    print("review_app: open %s" % url)
    print("review_app: every vote is saved immediately; Ctrl+C or "
          "'Parar e salvar' stops (nothing is lost).")
    if not args.no_browser:
        try:
            webbrowser.open(url)
        except Exception:
            pass
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        labelled, total = state.counts()
        print("review_app: stopped (%d/%d labelled, saved in %s)."
              % (labelled, total, args.out))
        server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
