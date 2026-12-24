#!/usr/bin/env python3
"""Shared local review UI for every plugin (#204): one labels.csv protocol.

Usage:
  py -I review_ui.py [--profile sensitive|organize|convert|dedup|declutter] REVIEW_CSV \\
      --out labels.csv [--port N] [--no-browser]
  py -I review_ui.py --profile organize REVIEW_CSV --out labels.csv --export overrides.csv

Serves a page on 127.0.0.1 (localhost only, never the LAN) in the user's
browser: it shows each original local media file (image, or video with
<video controls>) with two label buttons, Pular 10 / Pular 100 /
Parar e salvar, plus keyboard shortcuts (S / N / 1 / 2 / Q).

Profiles (auto-detected from the input header, `--profile` overrides it):
  sensitive  media-sensitive review.csv -> labels `sensitive | not_sensitive`
             (the S04 calibration format: path,label,max_detector,
             max_second_opinion,evidence,tier; byte-identical header to
             review_app.py, so both tools read each other's labels.csv).
             Queue ordered by model divergence (most uncertain first) and
             items grouped by score pattern with batch votes.
  organize   media-organize review.csv (datas) -> labels `approve | reject`
             (columns path,label,status,best_guess,best_source,flags).
             Queue keeps file order; groups are the date statuses.
             `--export OVERRIDES` writes overrides.csv
             (path,approved_datetime) for the approved rows that carry a
             best_guess: pass it to scan.py --overrides.
  convert    media-convert review.csv (quality) -> labels `approve | reject`
             (columns path,label,id,rule,reason,planned_losses; path is the
             `src` column). Groups are the rule codes (V1..V6, E1/E2...).
             `--export DECISIONS` writes decisions.csv (id,src,decision)
             for the approved rows and prints the rescan waive flag each
             approved rule needs (V1 --allow-lossy-from-master,
             V2 --drop-data-streams, V3 --extract-bitmap-subs,
             V4 --drop-hdr10plus, V6 --deinterlace bwdif); review items
             stay out of apply until a re-scan with those flags.
  dedup      media-dedup report.csv (keeper) -> labels `approve | reject`
             (columns path,label,group,tier,action,reason,evidence). Only
             actionable rows are queued (action quarantine/review: the
             losers and the related pairs; KEEP rows need no decision).
             Groups are the tiers (exact/same/related).
             `--export KEEP` writes keep.csv (path,action,decision) with
             every rejected row: re-scan with --exclude-list keep.csv to hold
             those files' whole capture units out (or handle them by hand).
  declutter  media-declutter review.csv -> labels `keep | junk`
             (columns path,class,subclass,reasons; path is `path`). Groups
             combine class, origin and capture month/day burst
             (`class|origin|YYYY-MM-DD`); batch votes label only that group
             and resume skips already-labelled rows. No export: labels.csv is
             the keep/junk record for apply.py.

Resume: labels.csv is read on start and already-labelled paths are skipped;
every vote is appended to labels.csv IMMEDIATELY (flush + fsync), so stopping
(Ctrl+C or the Parar button) loses nothing.

labels.csv protocol: the first two columns are always `path,label`;
extra columns are copied from the input row so each plugin can re-join.

Privacy: binds 127.0.0.1 only; /media serves ONLY files listed in the input
(by numeric index, never by path); nothing is uploaded, nothing leaves the
machine, no external requests (the page is a single inline HTML document,
no CDN, no URLs other than the loopback one printed on stdout).

Standard library only; runs with `py -I` (Windows native, no pip;
macOS/Linux with python3 -I). Exit codes: 0 = done/stopped/exported
(labels saved), 2 = usage or data error.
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
VERSION = "2.0.14"
# Session token for CSRF: minted at startup, injected into the served page;
# every POST must echo it (X-Review-Token). simple text cross-origin POSTs
# (text/plain) carry neither this token nor Content-Type: application/json.
REVIEW_TOKEN = secrets.token_hex(16)
PROFILES = ("sensitive", "organize", "convert", "dedup", "declutter")

# Hosts the server may answer: bare loopback only (127.0.0.1:PORT or
# localhost:PORT). Filled in per instance with the bound port; an expected
# Host not seen here (DNS rebinding to an attacker domain) is refused.
def allowed_hosts(port):
    return {"127.0.0.1:%d" % port, "localhost:%d" % port}

APPROVE = "approve"
REJECT = "reject"

# Advisory extra-pass buckets (tiebreak.py, #621): sensitive profile only.
# Ordering + explicit batch votes by bucket; never changes tiers/labels by
# itself and never propagates a vote to another bucket or item.
TIEBREAK_BUCKETS = ("likely_sensitive", "unsure", "likely_safe")
TIEBREAK_TITLES = {
    "likely_sensitive": "Tiebreak: provavelmente sensível",
    "unsure": "Tiebreak: incerto",
    "likely_safe": "Tiebreak: provavelmente seguro",
}


def bucket_rank(bucket):
    b = (bucket or "").strip()
    return TIEBREAK_BUCKETS.index(b) if b in TIEBREAK_BUCKETS else len(TIEBREAK_BUCKETS)


class _Profile:
    def __init__(self, labels, header, media_col, group_order, group_titles,
                 title, buttons):
        self.LABELS = labels
        self.HEADER = header
        self.MEDIA_COL = media_col
        self.GROUP_ORDER = group_order
        self.GROUP_TITLES = group_titles
        self.TITLE = title
        self.BUTTONS = buttons


PROFILE_LABELS = {
    "sensitive": _Profile(
        labels=("sensitive", "not_sensitive"),
        header=["path", "label", "max_detector", "max_second_opinion",
                "evidence", "tier"],
        media_col="path",
        group_order=["second-only-high", "detector-only", "agree-high",
                     "both-mid", "weak-signals", "mixed"],
        group_titles={
            "second-only-high": "Só a 2ª opinião acusa",
            "detector-only": "Só o detector acusa",
            "agree-high": "Ambos altos (mas em review)",
            "both-mid": "Ambos médios",
            "weak-signals": "Sinais fracos",
            "mixed": "Divergentes (outros)",
        },
        title="Revisar mídia sensível",
        buttons=("Sensível (S)", "Não sensível (N)")),
    "organize": _Profile(
        labels=(APPROVE, REJECT),
        header=["path", "label", "status", "best_guess", "best_source", "flags"],
        media_col="path",
        group_order=[],
        group_titles={},
        title="Revisar datas",
        buttons=("Aprovar (S)", "Rejeitar (N)")),
    "convert": _Profile(
        labels=(APPROVE, REJECT),
        header=["path", "label", "id", "rule", "reason", "planned_losses"],
        media_col="src",
        group_order=[],
        group_titles={},
        title="Revisar perdas de conversão",
        buttons=("Aprovar (S)", "Rejeitar (N)")),
    "dedup": _Profile(
        labels=(APPROVE, REJECT),
        header=["path", "label", "group", "tier", "action", "reason", "evidence"],
        media_col="path",
        group_order=["exact", "same", "related"],
        group_titles={
            "exact": "Idênticos (bytes iguais)",
            "same": "Mesmo conteúdo (keeper sugerido)",
            "related": "Parecidos (só olhar, nunca movem)",
        },
        title="Revisar keeper/duplicados",
        buttons=("Aprovar (S)", "Rejeitar (N)")),
    "declutter": _Profile(
        labels=("keep", "junk"),
        header=["path", "label", "class", "subclass", "reasons"],
        media_col="path",
        group_order=[],
        group_titles={},
        title="Revisar conteúdo de baixo valor",
        buttons=("Manter (S)", "Lixo (N)")),
}

# convert rule -> re-scan flag waiving the planned loss (decision-table.md).
# Rules without a waive flag (V5 collision, E1/E2 choices, repair-first)
# need a manual decision: re-scan with other flags or handle by hand.
RULE_FLAGS = {
    "V1": "--allow-lossy-from-master",
    "V2": "--drop-data-streams",
    "V3": "--extract-bitmap-subs",
    "V4": "--drop-hdr10plus",
    "V6": "--deinterlace bwdif",
}

# Score-pattern cutoffs (match scan.py defaults --sensitive-at 0.60,
# --review-at 0.35); they only define the sensitive buckets, never labels.
PATTERN_HI = 0.60
PATTERN_LO = 0.35


def detect_profile(fieldnames):
    """Input header -> profile name. Refuses headers it does not know."""
    fields = set(fieldnames or [])
    if "max_detector" in fields and "max_second_opinion" in fields:
        return "sensitive"
    if "best_guess" in fields:
        return "organize"
    if "rule" in fields and "src" in fields:
        return "convert"
    if "group" in fields and "tier" in fields and "action" in fields:
        return "dedup"
    if "class" in fields and "reasons" in fields:
        return "declutter"
    raise ValueError("cannot detect a review profile from columns %s "
                     "(expected a review.csv/report.csv from media-sensitive, "
                     "media-organize, media-convert, media-dedup or media-declutter)"
                     % sorted(fields))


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
    """Divergence margin between the two sensitive models (0..1).

    The queue shows the most divergent items first: where the models most
    disagree, one of them is wrong, so a human label there teaches the most.
    A missing second opinion counts as maximally uncertain. Accepts the raw
    review.csv strings.
    """
    d = _score(det)
    s = _score(second)
    if s is None:
        return 1.0
    return abs((d if d is not None else 0.0) - s)


def pattern_group(det, second, hi=PATTERN_HI, lo=PATTERN_LO):
    """Bucket a sensitive item by score pattern (cutoffs match scan.py)."""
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
        return "second-only-high"
    if (d_mid or d_hi) and s_lo:
        return "detector-only"
    if d_mid and s_mid:
        return "both-mid"
    if d_lo and s_lo:
        return "weak-signals"
    return "mixed"


def _sens_sort_key(item):
    row = item["row"]
    u = uncertainty(row.get("max_detector"), row.get("max_second_opinion"))
    d = _score(row.get("max_detector"))
    s = _score(row.get("max_second_opinion"))
    base = d if d is not None else 0.0
    avg = (base + (s if s is not None else base)) / 2.0
    return (-u, abs(avg - 0.5), item["path"])


# ---- data -----------------------------------------------------------------


def _row_get(row, col):
    return (row.get(col) or "").strip()


def load_review(path, profile=None):
    """Read a review.csv/report.csv -> (profile, [item]).

    Item: {"path": viewable media path, "row": {input col: value}}.
    Dedup queues only actionable rows (KEEP rows need no decision).
    Refuses files without the profile's media column.
    """
    try:
        fh = open(path, newline="", encoding="utf-8-sig")
    except OSError as exc:
        raise ValueError("cannot read review file %r: %s" % (path, exc))
    with fh:
        reader = csv.DictReader(fh)
        fields = reader.fieldnames or []
        name = profile or detect_profile(fields)
        if name not in PROFILE_LABELS:
            raise ValueError("unknown profile %r (want one of %s)"
                             % (name, ", ".join(PROFILES)))
        prof = PROFILE_LABELS[name]
        if prof.MEDIA_COL not in fields:
            raise ValueError("review file %r has no `%s` column for profile %s"
                             % (path, prof.MEDIA_COL, name))
        items = []
        for row in reader:
            media = _row_get(row, prof.MEDIA_COL)
            if not media:
                continue
            if name == "dedup" and _row_get(row, "action").lower() not in (
                    "quarantine", "review"):
                continue  # KEEP rows (and anything else) need no decision
            items.append({"path": media,
                          "row": {k: (v or "") for k, v in row.items()}})
    if not items:
        raise ValueError("review file %r holds no items to review" % path)
    return name, items


def normkey(path):
    """Resume key: exact path, case-folded on case-insensitive filesystems."""
    return os.path.normcase(os.path.abspath(path)) if os.path.isabs(path) \
        else os.path.normcase(path)


def load_labels(path, labels=None):
    """Read a labels.csv -> {normkey: label}. Missing file = {}.

    Requires the `path` + `label` protocol columns; when `labels` (the
    profile vocabulary) is given, other values are ignored.
    """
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
            if p and lab and (labels is None or lab in labels):
                voted.setdefault(normkey(p), lab)
    return voted


def ensure_labels_file(path, header):
    """Create labels.csv with the header if missing/empty (so resume works)."""
    if os.path.isfile(path) and os.path.getsize(path) > 0:
        return
    parent = os.path.dirname(os.path.abspath(path))
    os.makedirs(parent, exist_ok=True)
    with open(path, "w", newline="", encoding="utf-8") as fh:
        csv.writer(fh).writerow(header)


def repair_truncated_tail(path, header_len):
    """Drop a trailing partial row left by a kill mid-append (#229).

    A vote is one CSV record, not one physical line: a quoted `path` can
    contain embedded newlines (valid POSIX filenames, SEC-CORE-01 #390), so
    this parses the file with csv.reader (strict) and uses line_num to map
    each record back to its byte span. A kill between write() and fsync can
    leave the file ending mid-record (bytes without the closing newline, an
    open quote, a torn UTF-8 character, or a newline with fewer columns than
    the header); only the last, incomplete record is dropped, rewriting the
    exact prefix so earlier votes stay byte-identical. A complete vote whose
    path ends in a newline (or has one in the middle) is never touched.
    Text-mode newlines are normalised (newline="") and decoding is strict
    UTF-8: a torn multibyte character makes the whole tail suspect, so it is
    removed too. Only the last record is ever touched.
    """
    try:
        with open(path, "rb") as fh:
            raw = fh.read()
    except OSError:
        return False
    if not raw:
        return False
    # Physical lines keeping their terminator, so byte offsets stay exact.
    phys = []
    start = 0
    while start < len(raw):
        nl = raw.find(b"\n", start)
        if nl < 0:
            phys.append(raw[start:])
            break
        phys.append(raw[start:nl + 1])
        start = nl + 1
    offsets = [0]
    for line in phys:
        offsets.append(offsets[-1] + len(line))
    texts = []
    bad_line = None
    for idx, line in enumerate(phys):
        try:
            texts.append(line.decode("utf-8"))
        except UnicodeDecodeError:
            bad_line = idx
            break
    records = []  # (start_byte, end_byte, ncols)
    cursor = 0
    err_at = None
    try:
        reader = csv.reader(texts, strict=True)
        for row in reader:
            records.append((offsets[cursor], offsets[reader.line_num], len(row)))
            cursor = reader.line_num
    except csv.Error:
        err_at = cursor
    cut = None
    append_newline = False
    if err_at is not None or bad_line is not None:
        # Only a torn serialized tail is repaired. A complete, newline-
        # terminated file whose malformed record (bad UTF-8 or an unbalanced
        # quote) sits in the middle must never drop the valid votes after it:
        # leave it untouched (review: mid-file corruption regression).
        if raw.endswith(b"\n") and bad_line is None:
            return False
        if bad_line is not None and bad_line != len(phys) - 1:
            return False
    if err_at is not None:
        # open quote (kill mid-field with newline) or malformed CSV tail
        cut = offsets[err_at]
    elif records and records[-1][2] < header_len:
        cut = records[-1][0]
    elif bad_line is not None:
        cut = offsets[bad_line]
    elif not raw.endswith(b"\n"):
        # last record is complete but lost only its newline: keep it, re-add
        append_newline = True
    if cut is None:
        if append_newline:
            with open(path, "ab") as fh:
                fh.write(b"\n")
            return True
        return False
    with open(path, "wb") as fh:
        fh.write(raw[:cut])
    return cut < len(raw)


# Static media tables: the UI must not depend on the OS mime database
# (native Windows / minimal containers lack mkv, m4v, mts, ...). Mirrors
# medialib.VIDEO_EXT / MEDIA_EXT; tests assert the tables stay in sync.
VIDEO_EXT = {"mp4", "mov", "m4v", "3gp", "3g2", "avi", "mkv", "webm", "mts", "m2ts",
             "mpg", "mpeg", "wmv", "flv", "dv", "vob", "insv", "lrv"}
EXT_MIME = {
    # images
    "jpg": "image/jpeg", "jpeg": "image/jpeg", "jpe": "image/jpeg",
    "heic": "image/heic", "heif": "image/heif",
    "png": "image/png", "gif": "image/gif", "webp": "image/webp",
    "tif": "image/tiff", "tiff": "image/tiff", "bmp": "image/bmp",
    "avif": "image/avif",
    "dng": "image/x-adobe-dng", "cr2": "image/x-canon-cr2",
    "cr3": "image/x-canon-cr3", "nef": "image/x-nikon-nef",
    "arw": "image/x-sony-arw", "orf": "image/x-olympus-orf",
    "rw2": "image/x-panasonic-rw2", "raf": "image/x-fuji-raf",
    "pef": "image/x-pentax-pef", "srw": "image/x-samsung-srw",
    # videos
    "mp4": "video/mp4", "mov": "video/quicktime", "m4v": "video/mp4",
    "3gp": "video/3gpp", "3g2": "video/3gpp2", "avi": "video/x-msvideo",
    "mkv": "video/x-matroska", "webm": "video/webm",
    "mts": "video/mp2t", "m2ts": "video/mp2t",
    "mpg": "video/mpeg", "mpeg": "video/mpeg",
    "wmv": "video/x-ms-wmv", "flv": "video/x-flv", "dv": "video/dv",
    "vob": "video/dvd-video", "insv": "video/mp4", "lrv": "video/mp4",
}


def media_kind(path):
    """'video' for a video suffix (own list first, then the OS mime db), else 'image'."""
    ext = os.path.splitext(path)[1].lower().lstrip(".")
    if ext in VIDEO_EXT:
        return "video"
    guessed = EXT_MIME.get(ext)
    if not guessed:
        guessed, _ = mimetypes.guess_type(path)
    if guessed and guessed.split("/")[0] == "video":
        return "video"
    return "image"


def content_type(path):
    ext = os.path.splitext(path)[1].lower().lstrip(".")
    return EXT_MIME.get(ext) or mimetypes.guess_type(path)[0] or "application/octet-stream"


def declutter_group(row):
    """Declutter batch key: class | origin | month/day burst (YYYY-MM-DD)."""
    cls = _row_get(row, "class") or "sem-classe"
    origin = _row_get(row, "origin") or "sem-origem"
    date = _row_get(row, "capture_date")
    burst = date[:10] if len(date) >= 10 else "sem-data"
    return "%s|%s|%s" % (cls, origin, burst)


def group_of(profile, item):
    """Queue group key for an item (batch votes resolve one group at once)."""
    row = item["row"]
    if profile == "sensitive":
        return pattern_group(row.get("max_detector"),
                             row.get("max_second_opinion"))
    if profile == "organize":
        return _row_get(row, "status") or "sem-status"
    if profile == "convert":
        return _row_get(row, "rule") or "sem-regra"
    if profile == "declutter":
        return declutter_group(row)
    return _row_get(row, "tier") or "sem-tier"


def bucket_of(profile, item):
    """Advisory tiebreak bucket column for sensitive items ('' when absent)."""
    if profile != "sensitive":
        return ""
    return _row_get(item.get("row"), "tiebreak_bucket")


def meta_of(profile, item):
    """One-line summary shown under the media (never parsed as markup)."""
    row = item["row"]
    if profile == "sensitive":
        parts = ["detector " + (_row_get(row, "max_detector") or "?"),
                 "2ª opinião " + (_row_get(row, "max_second_opinion") or "?")]
        if _row_get(row, "evidence"):
            parts.append(_row_get(row, "evidence"))
        if _row_get(row, "tiebreak_bucket"):
            tb = "tiebreak " + _row_get(row, "tiebreak_bucket")
            if _row_get(row, "tiebreak_score"):
                tb += " (" + _row_get(row, "tiebreak_score") + ")"
            parts.append(tb)
        return "  ·  ".join(parts)
    if profile == "organize":
        parts = []
        if _row_get(row, "best_guess"):
            parts.append("palpite " + _row_get(row, "best_guess"))
            if _row_get(row, "best_source"):
                parts.append("fonte " + _row_get(row, "best_source"))
        else:
            parts.append("sem palpite (datado à mão)")
        parts.append(_row_get(row, "status") or "sem status")
        if _row_get(row, "flags"):
            parts.append(_row_get(row, "flags"))
        return "  ·  ".join(parts)
    if profile == "convert":
        parts = [_row_get(row, "rule") or "sem regra",
                 _row_get(row, "reason") or "sem motivo"]
        if _row_get(row, "planned_losses"):
            parts.append("perda: " + _row_get(row, "planned_losses"))
        return "  ·  ".join(parts)
    if profile == "declutter":
        parts = [_row_get(row, "class") or "sem classe"]
        if _row_get(row, "subclass"):
            parts.append(_row_get(row, "subclass"))
        if _row_get(row, "reasons"):
            parts.append(_row_get(row, "reasons"))
        return "  ·  ".join(parts)
    parts = [(_row_get(row, "action") or "sem ação"),
             _row_get(row, "reason") or "sem motivo"]
    if _row_get(row, "category"):
        parts.append(_row_get(row, "category"))
    if _row_get(row, "tier") == "related":
        partner = _row_get(row, "partner_path") or _row_get(row, "evidence")
        if partner:
            parts.append("par: " + os.path.basename(partner))
    return "  ·  ".join(parts)


def label_row(profile, item, label):
    """labels.csv row: path,label + the profile's re-join columns."""
    row = item["row"]
    if profile == "sensitive":
        return [item["path"], label, _row_get(row, "max_detector"),
                _row_get(row, "max_second_opinion"), _row_get(row, "evidence"),
                _row_get(row, "tier")]
    if profile == "organize":
        return [item["path"], label, _row_get(row, "status"),
                _row_get(row, "best_guess"), _row_get(row, "best_source"),
                _row_get(row, "flags")]
    if profile == "convert":
        return [item["path"], label, _row_get(row, "id"),
                _row_get(row, "rule"), _row_get(row, "reason"),
                _row_get(row, "planned_losses")]
    if profile == "declutter":
        return [item["path"], label, _row_get(row, "class"),
                _row_get(row, "subclass"), _row_get(row, "reasons")]
    return [item["path"], label, _row_get(row, "group"),
            _row_get(row, "tier"), _row_get(row, "action"),
            _row_get(row, "reason"), _row_get(row, "evidence")]


# ---- adapters: labels.csv -> each plugin's consumable ----------------------


def _next_backup(out_path):
    """First free backup name: <out>.bak, else <out>.bak.1, <out>.bak.2, ...

    Backups are never overwritten: a second --force export keeps the first
    .bak intact and writes the displaced destination to the next free
    numbered name (issue #297).
    """
    backup = out_path + ".bak"
    if not os.path.exists(backup):
        return backup
    i = 1
    while os.path.exists("%s.%d" % (backup, i)):
        i += 1
    return "%s.%d" % (backup, i)


def export_consumable(profile, review_path, labels_path, out_path, force=False):
    """Convert labels.csv into the profile's consumable file.

    Returns (n_rows, hints). Raises ValueError when there is nothing to
    convert (sensitive: labels.csv already IS the consumable), when the
    destination exists without --force (never-overwrite #229), or when
    nothing was voted yet (a lone header is not a result); with --force the
    previous destination is backed up first (<out>.bak, or <out>.bak.N when
    a backup already exists - backups are never overwritten).
    """
    if profile == "sensitive":
        raise ValueError("profile sensitive needs no export: labels.csv "
                         "(path,label,max_detector,max_second_opinion,"
                         "evidence,tier) feeds apply.py --only and the S04 "
                         "fixtures directly")
    if profile == "declutter":
        raise ValueError("profile declutter needs no export: labels.csv "
                         "(path,label,class,subclass,reasons) is the keep/junk "
                         "decision list for the later review/apply step")
    if os.path.isfile(out_path) and not force:
        raise ValueError("export destination %r exists (pass --force to "
                         "overwrite; a backup is made first)" % out_path)
    _, items = load_review(review_path, profile)
    voted = load_labels(labels_path, PROFILE_LABELS[profile].LABELS)
    if not any(normkey(it["path"]) in voted for it in items):
        raise ValueError("labels.csv %r holds no votes yet (nothing to export)"
                         % labels_path)
    if os.path.isfile(out_path) and force:
        backup = _next_backup(out_path)
        try:
            with open(out_path, "rb") as src, open(backup, "xb") as dst:
                while True:
                    chunk = src.read(1024 * 64)
                    if not chunk:
                        break
                    dst.write(chunk)
        except OSError as exc:
            raise ValueError("cannot back up %r to %r: %s"
                             % (out_path, backup, exc))
    by_key = {normkey(it["path"]): it for it in items}
    if profile == "organize":
        kept = [(it, voted[nk]) for nk, it in by_key.items()
                if voted.get(nk) == APPROVE
                and _row_get(it["row"], "best_guess")]
        with open(out_path, "w", newline="", encoding="utf-8") as fh:
            w = csv.writer(fh)
            w.writerow(["path", "approved_datetime"])
            for it, _lab in kept:
                w.writerow([it["path"], _row_get(it["row"], "best_guess")])
        return len(kept), []
    if profile == "convert":
        kept = [(it, voted[nk]) for nk, it in by_key.items()
                if voted.get(nk) == APPROVE]
        with open(out_path, "w", newline="", encoding="utf-8") as fh:
            w = csv.writer(fh)
            w.writerow(["id", "src", "decision"])
            for it, _lab in kept:
                w.writerow([_row_get(it["row"], "id"), it["path"], APPROVE])
        hints = []
        for rule in sorted({_row_get(it["row"], "rule") for it, _ in kept}):
            if rule in RULE_FLAGS:
                hints.append("%s -> re-scan with %s" % (rule, RULE_FLAGS[rule]))
            else:
                hints.append("%s -> manual (no waive flag; see "
                             "references/decision-table.md)" % (rule or "sem-regra"))
        return len(kept), hints
    # dedup: every rejected row is a file the user wants kept / handled by hand.
    kept = [(it, voted[nk]) for nk, it in by_key.items()
            if voted.get(nk) == REJECT]
    with open(out_path, "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["path", "action", "decision"])
        for it, _lab in kept:
            w.writerow([it["path"], _row_get(it["row"], "action"), REJECT])
    return len(kept), []


# ---- server state ----------------------------------------------------------


class _Group:
    """Mutable per-group counters; to_json() is what /api/groups serves."""

    def __init__(self, key, title):
        self.key = key
        self.title = title
        self.total = 0
        self.remaining = 0
        self.top_u = 0.0

    def to_json(self):
        return {"key": self.key, "title": self.title, "total": self.total,
                "remaining": self.remaining, "top_u": self.top_u}


class ReviewState:
    def __init__(self, items, labels_path, profile, voted, learn_model=None,
                 learn_plan=None, learn_near_dup=False, learn_dup_distance=None):
        self.items = items
        self.labels_path = labels_path
        self.profile = profile
        self.lock = threading.Lock()
        self.voted = dict(voted)  # normkey -> label (resume + this session)
        self.learn_model = learn_model
        self.learn_near_dup = bool(learn_near_dup)
        self.learn_dup_distance = learn_dup_distance
        self.learn_scores = {}
        self.dup_groups_by_index = {}
        self.dup_group_list = []
        if profile == "sensitive" and (learn_model is not None or self.learn_near_dup):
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

    def _order(self, indexed):
        if self.profile == "sensitive":
            if self.learn_model is not None:
                def learn_key(q):
                    score = self.learn_scores.get(q["index"])
                    item = self.items[q["index"]]
                    return (bucket_rank(bucket_of(self.profile, item)),
                            0 if score is not None else 1,
                            -(score if score is not None else 0.0),
                            _sens_sort_key(item))
                return sorted(indexed, key=learn_key)
            return sorted(indexed,
                          key=lambda q: (bucket_rank(bucket_of(self.profile,
                                                               self.items[q["index"]])),
                                         _sens_sort_key(self.items[q["index"]])))
        return sorted(indexed, key=lambda q: (q["index"],))

    def remaining(self):
        """Unlabelled items (sensitive: most divergent first; opt-in re-rank)."""
        with self.lock:
            out = []
            for i, it in enumerate(self.items):
                if normkey(it["path"]) not in self.voted:
                    row = {"index": i,
                           "name": os.path.basename(it["path"]),
                           "kind": media_kind(it["path"]),
                           "group": group_of(self.profile, it),
                           "meta": meta_of(self.profile, it)}
                    if bucket_of(self.profile, it):
                        row["bucket"] = bucket_of(self.profile, it)
                    if self.profile == "sensitive" and self.learn_model is not None \
                            and i in self.learn_scores:
                        row["learn_score"] = round(self.learn_scores[i], 6)
                    if self.profile == "sensitive" and self.learn_near_dup \
                            and i in self.dup_groups_by_index:
                        row["dup_group"] = self.dup_groups_by_index[i]
                    out.append(row)
        return self._order(out)

    def has_buckets(self):
        return self.profile == "sensitive" and any(
            bucket_of(self.profile, it) for it in self.items)

    def bucket_info(self):
        """Advisory tiebreak bucket counters (total and still unlabelled)."""
        if self.profile != "sensitive" or not self.has_buckets():
            return []
        with self.lock:
            counts = {b: [0, 0] for b in TIEBREAK_BUCKETS}
            for it in self.items:
                b = bucket_of(self.profile, it)
                if b not in counts:
                    continue
                counts[b][0] += 1
                if normkey(it["path"]) not in self.voted:
                    counts[b][1] += 1
            return [{"key": b, "title": TIEBREAK_TITLES[b], "total": counts[b][0],
                     "remaining": counts[b][1]} for b in TIEBREAK_BUCKETS]

    def vote_bucket(self, bucket, label):
        """Explicit one-click batch vote for one advisory bucket only.

        No automatic labelling and no propagation to other buckets/items; each
        selected row is appended immediately (resume-safe). Returns (ok, info).
        """
        if self.profile != "sensitive":
            return False, "tiebreak buckets are only available for the sensitive profile"
        if bucket not in TIEBREAK_BUCKETS:
            return False, "unknown tiebreak bucket %r" % (bucket,)
        vocab = PROFILE_LABELS[self.profile].LABELS
        if label not in vocab:
            return False, "label must be one of %s" % (list(vocab),)
        with self.lock:
            targets = [it for it in self.items
                       if bucket_of(self.profile, it) == bucket
                       and normkey(it["path"]) not in self.voted]
            targets.sort(key=lambda it: _sens_sort_key(it))
            applied = 0
            try:
                self._append_locked(
                    [label_row(self.profile, it, label) for it in targets])
                for it in targets:
                    self.voted[normkey(it["path"])] = label
                    applied += 1
            except OSError as exc:
                return False, {"applied": applied,
                               "error": "cannot append to labels.csv: %s" % exc}
            labelled, total = self._counts_locked()
        return True, {"applied": applied, "labelled": labelled, "total": total,
                      "saved_in": self.labels_path}

    def dup_groups(self):
        """Near-duplicate groups (advisory grouping only; no auto-labels)."""
        if self.profile != "sensitive" or not self.learn_near_dup:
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
        if self.profile != "sensitive" or not self.learn_near_dup:
            return False, "near-duplicate grouping is off"
        vocab = PROFILE_LABELS[self.profile].LABELS
        if label not in vocab:
            return False, "label must be one of %s" % (list(vocab),)
        group_entry = next((g for g in self.dup_group_list
                            if g["key"] == group), None)
        if group_entry is None:
            return False, "unknown duplicate group %r" % (group,)
        with self.lock:
            targets = [self.items[idx] for idx in group_entry["members"]
                       if normkey(self.items[idx]["path"]) not in self.voted]
            applied = 0
            try:
                self._append_locked(
                    [label_row(self.profile, it, label) for it in targets])
                for it in targets:
                    self.voted[normkey(it["path"])] = label
                    applied += 1
            except OSError as exc:
                return False, {"applied": applied,
                               "error": "cannot append to labels.csv: %s" % exc}
            labelled, total = self._counts_locked()
        return True, {"applied": applied, "labelled": labelled, "total": total,
                      "saved_in": self.labels_path}

    def counts(self):
        with self.lock:
            labelled = sum(1 for it in self.items
                           if normkey(it["path"]) in self.voted)
        return labelled, len(self.items)

    def _append_locked(self, rows):
        """Append rows, writing the header first when the file is new/empty.

        Also repairs a truncated tail row (kill mid-append, #229) before
        appending so the new vote never glues onto a partial row.
        """
        if not os.path.isfile(self.labels_path) or \
                os.path.getsize(self.labels_path) == 0:
            parent = os.path.dirname(os.path.abspath(self.labels_path))
            os.makedirs(parent, exist_ok=True)
            with open(self.labels_path, "w", newline="",
                       encoding="utf-8") as fh:
                csv.writer(fh).writerow(
                    PROFILE_LABELS[self.profile].HEADER)
        else:
            repair_truncated_tail(
                self.labels_path, len(PROFILE_LABELS[self.profile].HEADER))
        with open(self.labels_path, "a", newline="", encoding="utf-8") as fh:
            writer = csv.writer(fh)
            for row in rows:
                writer.writerow(row)
            fh.flush()
            os.fsync(fh.fileno())

    def vote(self, index, label):
        """Append one vote immediately. Returns (ok, info|error)."""
        vocab = PROFILE_LABELS[self.profile].LABELS
        if label not in vocab:
            return False, "label must be one of %s" % (list(vocab),)
        if not isinstance(index, int) or not 0 <= index < len(self.items):
            return False, "unknown item"
        item = self.items[index]
        row = label_row(self.profile, item, label)
        with self.lock:
            if normkey(item["path"]) in self.voted:
                return True, {"duplicate": True, "saved_in": self.labels_path}
            try:
                self._append_locked([row])
            except OSError as exc:
                return False, "cannot append to labels.csv: %s" % exc
            self.voted[normkey(item["path"])] = label
            labelled, total = self._counts_locked()
        return True, {"duplicate": False, "labelled": labelled, "total": total,
                      "saved_in": self.labels_path}

    def _counts_locked(self):
        labelled = sum(1 for it in self.items
                       if normkey(it["path"]) in self.voted)
        return labelled, len(self.items)

    def group_info(self):
        """Per-group counters: total, still unlabelled (what a batch vote
        resolves). Sensitive groups also carry top uncertainty."""
        with self.lock:
            titles = PROFILE_LABELS[self.profile].GROUP_TITLES
            groups = {}
            order = []

            def group(key):
                if key not in groups:
                    groups[key] = _Group(
                        key, titles.get(key, key))
                    order.append(key)
                return groups[key]

            for it in self.items:
                key = group_of(self.profile, it)
                g = group(key)
                g.total += 1
                if normkey(it["path"]) in self.voted:
                    continue
                g.remaining += 1
                if self.profile == "sensitive":
                    u = uncertainty(it["row"].get("max_detector"),
                                    it["row"].get("max_second_opinion"))
                    if u > g.top_u:
                        g.top_u = u
            if self.profile == "sensitive":
                want = [k for k in PROFILE_LABELS["sensitive"].GROUP_ORDER
                        if k in groups]
                want += sorted(k for k in groups
                               if k not in PROFILE_LABELS["sensitive"].GROUP_ORDER)
                return [groups[k].to_json() for k in want]
            return sorted((groups[k].to_json() for k in order),
                          key=lambda g: (-g["remaining"], g["key"]))

    def vote_group(self, group, label):
        """Label every still-unlabelled item of a group at once. Each row is
        appended immediately (resume-safe). Returns (ok, info)."""
        vocab = PROFILE_LABELS[self.profile].LABELS
        known = set(PROFILE_LABELS[self.profile].GROUP_TITLES)
        if self.profile != "sensitive" and not known:
            known = {group_of(self.profile, it) for it in self.items}
        if group not in known:
            # organize/convert accept any group the queue actually shows
            seen = {group_of(self.profile, it) for it in self.items}
            if group not in seen:
                return False, "unknown group %r" % (group,)
        if label not in vocab:
            return False, "label must be one of %s" % (list(vocab),)
        with self.lock:
            targets = [it for it in self.items
                       if group_of(self.profile, it) == group
                       and normkey(it["path"]) not in self.voted]
            if self.profile == "sensitive":
                targets.sort(key=_sens_sort_key)
            else:
                targets.sort(key=lambda it: it["path"])
            applied = 0
            try:
                self._append_locked(
                    [label_row(self.profile, it, label) for it in targets])
                for it in targets:
                    self.voted[normkey(it["path"])] = label
                    applied += 1
            except OSError as exc:
                return False, {"applied": applied,
                               "error": "cannot append to labels.csv: %s" % exc}
            labelled, total = self._counts_locked()
        return True, {"applied": applied, "labelled": labelled, "total": total,
                      "saved_in": self.labels_path}


# ---- HTTP ------------------------------------------------------------------

def build_page(profile, token, learn=False, buckets=False):
    """Single inline HTML document (no external requests of any kind).

    The page carries the per-run CSRF token; fetch() echoes it on every POST
    via the X-Review-Token header.  `learn` appends the opt-in near-duplicate
    group section (sensitive profile only); `buckets` appends the advisory
    tiebreak bucket section when review.csv carries tiebreak_bucket columns.
    Default output is unchanged.
    """
    prof = PROFILE_LABELS[profile]
    yes, no = prof.BUTTONS
    page = """<!DOCTYPE html>
<html lang="pt-BR">
<head>
<meta charset="utf-8">
<title>@@TITLE@@</title>
<style>
body{font-family:sans-serif;max-width:900px;margin:2em auto;padding:0 1em;background:#111;color:#eee}
#stage{background:#000;display:flex;align-items:center;justify-content:center;min-height:320px;margin:1em 0}
#stage img,#stage video{max-width:100%;max-height:60vh}
#meta{color:#ccc;font-size:.9em;margin:.5em 0;min-height:2.5em}
#prog{font-size:1.1em;margin:.5em 0}
button{font-size:1.05em;margin:.25em;padding:.6em 1em;cursor:pointer}
#yes{background:#1f5c2e;color:#fff}
#no{background:#7a1f1f;color:#fff}
#stop{background:#333;color:#fff}
kbd{background:#333;border:1px solid #666;border-radius:4px;padding:0 .4em}
</style>
</head>
<body>
<h1>@@TITLE@@</h1>
<div id="prog">a ligar…</div>
<div id="stage"><span id="empty">a carregar a fila…</span></div>
<div id="meta"></div>
<div>
<button id="yes" title="S">@@YES@@</button>
<button id="no" title="N">@@NO@@</button>
<button id="sk10" title="1">Pular 10 (1)</button>
<button id="sk100" title="2">Pular 100 (2)</button>
<button id="stop" title="Q">Parar e salvar (Q)</button>
</div>
<p style="color:#999">Cada voto é salvo na hora em <code>labels.csv</code>. Pode parar quando quiser — ao voltar, continua de onde parou.</p>
<h2>Grupos</h2>
<p style="color:#999">Cada grupo reúne itens com o mesmo padrão: veja alguns exemplos e, se o padrão estiver claro, rotule o grupo inteiro de uma vez — o número entre parênteses diz quantos itens o lote resolve.</p>
<div id="groups"></div>
<script>
let queue = [], pos = 0, total = 0, done0 = 0;
const YES = @@YESJS@@, NO = @@NOJS@@, TOKEN = @@TOKENJS@@;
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
      stage.textContent = "";
      const p = document.createElement("p");
      p.textContent = "ficheiro não encontrado: " + it.name + " (pode pular)";
      stage.appendChild(p);
    };
  }
  stage.appendChild(m);
  meta.textContent = it.name + "  ·  " + it.meta;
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
  const box = document.getElementById("groups");
  box.textContent = "";
  groups.forEach(function (g) {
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
    btn(YES + " (" + g.remaining + ")", function () {
      voteGroup(g.key, YES);
    }, g.remaining === 0);
    btn(NO + " (" + g.remaining + ")", function () {
      voteGroup(g.key, NO);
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
el("yes").onclick = function () { vote(YES); };
el("no").onclick = function () { vote(NO); };
el("sk10").onclick = function () { skip(10); };
el("sk100").onclick = function () { skip(100); };
el("stop").onclick = stop;
document.addEventListener("keydown", function (e) {
  if (e.target && (e.target.tagName === "INPUT" || e.target.tagName === "TEXTAREA")) return;
  const k = e.key.toLowerCase();
  if (k === "s") vote(YES);
  else if (k === "n") vote(NO);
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
    # Placeholder substitution (never % formatting: the CSS carries % signs).
    # Titles/buttons are server-side constants, never user input; the per-item
    # name/meta travel via textContent only, so no markup is ever evaluated.
    page = (page.replace("@@TITLE@@", prof.TITLE)
                .replace("@@YES@@", yes)
                .replace("@@NO@@", no)
                .replace("@@YESJS@@", json.dumps(prof.LABELS[0]))
                .replace("@@NOJS@@", json.dumps(prof.LABELS[1]))
                .replace("@@TOKENJS@@", json.dumps(token)))
    if learn:
        page = page.replace("</body>", DUP_GROUP_PAGE + "\n</body>")
    if buckets:
        page = page.replace("</body>", BUCKET_GROUP_PAGE + "\n</body>")
    return page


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
    btn(YES + " (grupo explícito)", function () { voteDupGroup(g.key, YES); }, g.remaining === 0);
    btn(NO + " (grupo explícito)", function () { voteDupGroup(g.key, NO); }, g.remaining === 0);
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


BUCKET_GROUP_PAGE = """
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
    btn(YES + " (bucket explícito)", function () { voteBucket(g.key, YES); }, g.remaining === 0);
    btn(NO + " (bucket explícito)", function () { voteBucket(g.key, NO); }, g.remaining === 0);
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
        assert HOST == "127.0.0.1"  # loopback only, never the LAN
        self.state = state
        # One random CSRF token per run; the served page carries it and every
        # POST must echo it (X-Review-Token). A custom token per test server
        # keeps parallel suites independent.
        self.token = token if token is not None else REVIEW_TOKEN
        super().__init__((HOST, port), Handler)
        self.daemon_threads = True


class Handler(BaseHTTPRequestHandler):
    server_version = "ReviewUI/" + VERSION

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

    def _host_ok(self):
        """Refuse requests whose Host is not this loopback server (#229).

        Stops DNS-rebinding reads: a page on an attacker domain reaches the
        same socket but sends its own Host, which never matches the two
        loopback forms. Case-insensitive; a default port 80 is stripped
        before comparing.
        """
        raw = (self.headers.get("Host") or "").strip().lower()
        if raw.endswith(":80"):
            raw = raw[:-3]
        port = self.server.server_address[1]
        return raw in allowed_hosts(port)

    def _json_post_ok(self):
        """Require fetch-style JSON posts + the per-run token (#229).

        text/plain cross-origin posts (simple requests) carry a different
        Content-Type; the token is only known to the served page, so a foreign
        page can do neither. Tokens compare with secrets.compare_digest
        (timing side-channel free).
        """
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

    def _page(self):
        token = getattr(self.server, "token", "") or ""
        body = build_page(self._state().profile, token,
                          learn=self._state().learn_near_dup,
                          buckets=self._state().has_buckets()).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        parts = urlsplit(self.path)
        if parts.path in ("/", "/api/queue", "/api/groups", "/media", "/api/buckets") \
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
            ok, info = self._state().vote_group(payload.get("group"),
                                                payload.get("label"))
            if ok:
                return self._json({"ok": True, "applied": info["applied"],
                                   "detail": info})
            if isinstance(info, dict):
                return self._json({"error": info.get("error"),
                                   "applied": info.get("applied")}, 500)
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
        description="Shared local review UI: label each row of a review.csv / "
                    "report.csv (%s only, nothing leaves the machine)." % HOST)
    ap.allow_abbrev = False  # #287: refuse abbreviated flags
    ap.add_argument("review_csv", help="review.csv (or report.csv for dedup) "
                    "written by scan.py")
    ap.add_argument("--out", required=True,
                    help="labels.csv to write/append (resume supported; "
                    "first columns are always path,label)")
    ap.add_argument("--profile", choices=list(PROFILES),
                    help="review profile (default: detected from the header)")
    ap.add_argument("--export",
                    help="do not serve: convert --out labels.csv into the "
                    "profile's consumable file (overrides/decisions/keep) "
                    "and exit (refuses an existing destination; --force "
                    "overwrites after a backup, never overwriting backups)")
    ap.add_argument("--force", action="store_true",
                    help="with --export: overwrite the destination after "
                    "backing it up (<dest>.bak, or <dest>.bak.N when a "
                    "backup already exists)")
    ap.add_argument("--port", type=int, default=0,
                    help="local port (default: 0 = picked by the OS)")
    ap.add_argument("--no-browser", action="store_true",
                    help="print the URL instead of opening the browser")
    ap.add_argument("--learn-model",
                    help="opt-in (sensitive profile): local learn-review model "
                         "JSON to re-rank the queue; re-rank only, never changes tiers")
    ap.add_argument("--learn-plan",
                    help="optional plan.json joined by path for cached "
                         "embeddings/content hashes")
    ap.add_argument("--learn-near-dup", action="store_true",
                    help="opt-in (sensitive profile): group near-duplicates "
                         "(pHash/dHash) for explicit one-click review")
    ap.add_argument("--learn-dup-distance", type=int,
                    help="near-duplicate Hamming distance threshold (0..64; default 8)")
    return ap


def serve(state, port):
    return ReviewServer(port, state)


def main(argv=None):
    ml.fix_stdio()
    args = build_parser().parse_args(argv)
    if args.export:
        try:
            name, _items = load_review(args.review_csv, args.profile)
            n, hints = export_consumable(name, args.review_csv, args.out,
                                         args.export, force=args.force)
        except ValueError as exc:
            print("review_ui: error: %s" % exc, file=sys.stderr)
            return 2
        print("review_ui: %s: %d row(s) from %s." % (args.export, n, args.out))
        for hint in hints:
            print("review_ui: hint: %s" % hint)
        return 0
    try:
        name, items = load_review(args.review_csv, args.profile)
        voted = load_labels(args.out)
        ensure_labels_file(args.out, PROFILE_LABELS[name].HEADER)
    except ValueError as exc:
        print("review_ui: error: %s" % exc, file=sys.stderr)
        return 2
    remaining = [it for it in items if normkey(it["path"]) not in voted]
    if not remaining:
        print("review_ui: nothing to review (%d item(s), all already in %s)."
              % (len(items), args.out))
        return 0
    learn_model = None
    learn_plan = None
    if args.learn_model or args.learn_plan or args.learn_near_dup \
            or args.learn_dup_distance is not None:
        if name != "sensitive":
            print("review_ui: error: --learn-* flags are only valid for the "
                  "sensitive profile", file=sys.stderr)
            return 2
        if args.learn_dup_distance is not None and not args.learn_near_dup:
            print("review_ui: error: --learn-dup-distance requires --learn-near-dup",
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
        except (ImportError, OSError, ValueError) as exc:
            print("review_ui: error: %s" % exc, file=sys.stderr)
            return 2
    state = ReviewState(items, os.path.abspath(args.out), name, voted,
                        learn_model=learn_model, learn_plan=learn_plan,
                        learn_near_dup=args.learn_near_dup,
                        learn_dup_distance=args.learn_dup_distance)
    try:
        server = serve(state, args.port)
    except OSError as exc:
        print("review_ui: error: cannot bind %s:%d: %s" % (HOST, args.port, exc),
              file=sys.stderr)
        return 2
    url = "http://127.0.0.1:%d/" % server.server_address[1]
    print("review_ui: %d item(s), %d already labelled in %s."
          % (len(items), len(items) - len(remaining), args.out))
    if name == "sensitive":
        print("review_ui: queue order is uncertainty-first (model divergence); "
              "pattern groups with batch votes are on the page.")
    else:
        print("review_ui: batch votes per group are on the page.")
    print("review_ui: open %s" % url)
    print("review_ui: every vote is saved immediately; Ctrl+C or "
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
        print("review_ui: stopped (%d/%d labelled, saved in %s)."
              % (labelled, total, args.out))
        server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
