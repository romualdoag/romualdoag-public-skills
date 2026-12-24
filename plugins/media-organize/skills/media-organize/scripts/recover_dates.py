#!/usr/bin/env python3
"""Look for evidence of the real capture date of files sent to review. READ-ONLY.

Usage:
  python3 -I recover_dates.py PLAN_DIR [--search DIR-or-DEDUP_PLAN.json ...] [--tz NAME]
                              [--no-ocr] [--sheets] [--jobs N]
                              [--trip-window START:END] [--reference-photos DIR ...]
                              [--cluster-day ID=YYYY-MM-DD ...]
                              [--cluster-time ID=HH:MM[:SS] ...]
                              [--overrides FILE]

--jobs N (default: CPUs; 1 = serial): match N review rows in parallel
(threads) and read exiftool chunks in parallel. Rows are independent;
results are collected in review.csv order and recovery.csv is written
serially, so recovery.csv/stdout are identical for any N. `--sheets`
contact sheets are rendered serially; each row gets its own unique sheet
name (row index + sanitised basename), so equal basenames never collide.
--jobs 0 is refused.

For every row of PLAN_DIR/review.csv it gathers:
  1. copies of the same content in other libraries (--search), with their dates
     (exact bytes, or for videos: same duration + same frames). Each --search
     argument is either a library folder or a media-dedup plan.json (schema 2):
     every file is then also matched against its dedup group members, whose
     capture dates are used as evidence;
  2. dates in the filename (Unix timestamps, camera patterns) - already in review.csv;
  3. OCR of dates printed in the first seconds of videos / in images
     (needs an ffmpeg with the 'ocr' filter, e.g. Homebrew ffmpeg-full);
  4. the date range of neighbouring files in the same source folder;
  5. --sheets: a contact sheet (6 thumbnails) per item in PLAN_DIR/sheets/, so the
     agent or the user can recognise the event visually.

Writes PLAN_DIR/recovery.csv with suggestions and confidence. It NEVER applies a
date: the user approves by copying the chosen date into overrides.csv
(path,approved_datetime) and re-running scan.py --overrides.
"""
import csv
import datetime as dt
from collections import Counter
import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import medialib as ml  # noqa: E402


# ---- incremental stderr progress (O-PROG, #125) --------------------------------
# Local helper on purpose: the shared copy (scripts/medialib.py) must stay
# byte-identical to shared/medialib.py (tools/sync_shared.py --check gate), so
# these ~20 lines live here instead of there. Progress goes to stderr ONLY -
# stdout is a contract (run_tests.py asserts byte-identical recovery output).
# Lines carry counts only, never file names (privacy: stderr is pasted into
# PRs). Small runs stay silent unless MEDIA_ORGANIZE_PROGRESS=1; large runs
# (200+ items) always report. First and last call per (label, total) always
# emit, so 0% and 100% are guaranteed; calls in between emit at most every
# _PROG_EVERY_S seconds. Never \r/ANSI (Windows CI + log friendly).
_PROG_MIN_TOTAL = 200
_PROG_EVERY_S = 5.0
_prog_last = {}


def _progress_on(total):
    flag = os.environ.get("MEDIA_ORGANIZE_PROGRESS", "")
    if flag == "0":
        return False
    return total >= _PROG_MIN_TOTAL or flag == "1"


def progress(label, cur, total, extra=""):
    """Write one `[label cur/total]` (+ extra) line to stderr, throttled."""
    if total <= 0 or not _progress_on(total):
        return
    now = time.monotonic()
    key = (label, total)
    if key in _prog_last and cur < total and now - _prog_last[key] < _PROG_EVERY_S:
        return
    _prog_last[key] = now
    line = "[%s %d/%d]" % (label, cur, total)
    if extra:
        line += " " + extra
    sys.stderr.write(line + "\n")
    sys.stderr.flush()

def _default_jobs():
    """Worker count when --jobs is omitted: every CPU (at least 1)."""
    try:
        n = os.cpu_count() or 1
    except NotImplementedError:
        n = 1
    return max(1, n)


def _usage(msg):
    """Usage error: stderr message and exit 2 (SKILL.md exit-code table)."""
    print(msg, file=sys.stderr)
    sys.exit(2)


def _parse_jobs(value):
    """--jobs value: default CPUs; 1 = serial. Refuses 0/negative/non-integer."""
    if value is None:
        return _default_jobs()
    try:
        n = int(value)
    except (TypeError, ValueError):
        _usage("--jobs needs an integer >= 1")
    if n < 1:
        _usage("--jobs must be >= 1")
    return n


class _Heartbeat:
    """Periodic stderr 'still working' tick around one long blocking stretch.

    Count-based progress() stays silent inside a single slow step (one
    exiftool chunk, one heavy row of probes/OCR); the heartbeat ticks every
    interval so an operator can tell 'working' from 'stuck'. Stderr only,
    labels/counts only (privacy, like progress()); silent unless progress is
    on (same gate as progress()). Daemon thread: never blocks exit, never
    writes after stop(). Start with `with`.
    """

    def __init__(self, label, total, interval_s=None):
        self.label = label
        self.total = total
        if interval_s is None:
            try:
                interval_s = float(os.environ.get("MEDIA_ORGANIZE_HEARTBEAT_S", "30"))
            except ValueError:
                interval_s = 30.0
        self.interval_s = interval_s
        self._stop = None
        self._thread = None
        self._t0 = 0.0

    def __enter__(self):
        if self.interval_s <= 0 or not _progress_on(self.total):
            return self
        import threading
        self._t0 = time.monotonic()
        self._stop = threading.Event()

        def _tick():
            while not self._stop.wait(self.interval_s):
                el = int(time.monotonic() - self._t0)
                sys.stderr.write("[%s still working %ds]\n" % (self.label, el))
                sys.stderr.flush()

        self._thread = threading.Thread(target=_tick, name="heartbeat", daemon=True)
        self._thread.start()
        return self

    def __exit__(self, *exc):
        if self._stop is not None:
            self._stop.set()
            self._thread.join()
            self._stop = None
        return False


OCR_FFMPEG = None
for cand in ("/opt/homebrew/opt/ffmpeg-full/bin/ffmpeg", "/usr/local/opt/ffmpeg-full/bin/ffmpeg",
             shutil.which("ffmpeg") or ""):
    if cand and os.path.exists(cand):
        p = subprocess.run([cand, "-hide_banner", "-filters"], capture_output=True, text=True)
        if re.search(r"\bocr\b", p.stdout):
            OCR_FFMPEG = cand
            break

DATE_TEXT = [
    (r"\b(?P<d>[0-3]?\d)[/.\-](?P<m>[01]?\d)[/.\-](?P<y>(?:19|20)\d{2})(?:\D+(?P<H>[0-2]?\d)[:h](?P<M>[0-5]\d))?", "dmy"),
    (r"\b(?P<y>(?:19|20)\d{2})[/.\-](?P<m>[01]?\d)[/.\-](?P<d>[0-3]?\d)(?:\D+(?P<H>[0-2]?\d)[:h](?P<M>[0-5]\d))?", "ymd"),
]


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def probe(path):
    p = subprocess.run(["ffprobe", "-v", "error", "-show_entries",
                        "format=duration:stream=width,height,codec_type", "-of", "json", path],
                       capture_output=True, text=True)
    try:
        d = json.loads(p.stdout)
        v = next((s for s in d.get("streams", []) if s.get("codec_type") == "video"), {})
        return float(d.get("format", {}).get("duration") or 0), v.get("width"), v.get("height")
    except (json.JSONDecodeError, ValueError):
        return 0.0, None, None


def frames_sig(path, duration, n=3, size=16):
    """Tiny grayscale thumbnails at fixed fractions of the video (aspect-normalised)."""
    sig = []
    for i in range(1, n + 1):
        t = duration * i / (n + 1)
        p = subprocess.run(["ffmpeg", "-v", "error", "-ss", f"{t:.3f}", "-i", path, "-frames:v", "1",
                            "-vf", f"scale={size}:{size},format=gray", "-f", "rawvideo", "-"],
                           capture_output=True)
        if len(p.stdout) != size * size:
            return None
        sig.append(p.stdout)
    return sig


def sig_distance(a, b):
    return sum(abs(x - y) for fa, fb in zip(a, b) for x, y in zip(fa, fb)) / (len(a) * len(a[0]))


def parse_dto(s):
    """Parse a media-dedup member capture date ("YYYY-MM-DD HH:MM[:SS]"). None if unusable."""
    if not s or not isinstance(s, str):
        return None
    try:
        d = dt.datetime.fromisoformat(s.strip())
    except ValueError:
        return None
    if not (1990 <= d.year <= dt.datetime.now().year):
        return None
    return d


def plan_entry_fresh(path, files, manifest):
    """Check a dedup-plan record against the file on disk.

    Compares the current size + mtime with the plan's `files` entry and, when
    the path is in `manifest`, with size + mtime_ns + sha256. Returns
    (True, "") when fresh, (False, reason) on any mismatch. Paths recorded in
    neither index (minimal hand-written plans) are unstamped and assumed fresh.
    """
    rec, mani = files.get(path), manifest.get(path)
    if rec is None and mani is None:
        return True, ""
    try:
        st = os.stat(path)
    except OSError:
        return False, "missing from disk (deleted or moved since the dedup scan)"
    if rec is not None:
        try:
            size, mtime = rec
        except (TypeError, ValueError):
            size, mtime = None, None
        if size is not None and st.st_size != size:
            return False, f"size changed since the dedup scan ({size} -> {st.st_size})"
        if mtime is not None and abs(st.st_mtime - float(mtime)) > 1:
            return False, "mtime changed since the dedup scan"
    if isinstance(mani, dict):
        if "size" in mani and st.st_size != mani["size"]:
            return False, f"size changed since the dedup scan ({mani['size']} -> {st.st_size})"
        if "mtime_ns" in mani and st.st_mtime_ns != mani["mtime_ns"]:
            return False, "mtime changed since the dedup scan"
        if mani.get("sha256") and sha256(path) != mani["sha256"]:
            return False, "content changed since the dedup scan (sha256)"
    return True, ""


def _paths_overlap(roots, sources):
    """True when any dedup root equals or nests with any organize source."""
    for r in roots:
        for s in sources:
            if r == s or r.startswith(s + os.sep) or s.startswith(r + os.sep):
                return True
    return False


def load_dedup_members(plan_paths):
    """Map every absolute file path to its dedup group siblings.

    Returns (members, meta): members is {realpath: [(sibling_realpath, tier,
    dto), ...]} (realpath on both sides so symlinked mounts still match);
    meta holds the merged `files` / `manifest` freshness indexes (keyed by
    realpath), the plans' `roots` and the plan paths. Only `exact` and `same`
    tiers become evidence - `related` pairs are separate shots (see #70) and
    never date evidence. Plans that cannot be read, are not JSON objects with
    a "groups" list, or do not carry exactly `"schema": 2` are fatal:
    silently ignoring them could lose evidence (or invent it from another
    tool's format).
    """
    members = defaultdict(list)
    files, manifest, roots = {}, {}, []
    for plan_path in plan_paths:
        if not os.path.isfile(plan_path):
            print(f"error: --search plan not found: {plan_path}", file=sys.stderr)
            sys.exit(2)
        try:
            with open(plan_path, encoding="utf-8") as f:
                dplan = json.load(f)
        except (OSError, ValueError) as e:
            print(f"error: cannot read dedup plan {plan_path}: {e}", file=sys.stderr)
            sys.exit(2)
        if not isinstance(dplan, dict) or not isinstance(dplan.get("groups"), list):
            print(f"error: {plan_path} is not a dedup plan (no 'groups' list) - "
                  f"pass a media-dedup plan.json or a library folder", file=sys.stderr)
            sys.exit(2)
        if dplan.get("schema") != 2:
            if "schema" not in dplan:
                print(f"error: refusing dedup plan without a 'schema' key: {plan_path} "
                      f"(made by an older media-dedup scan.py): re-run the media-dedup "
                      f"scan.py to make a new plan", file=sys.stderr)
            else:
                print(f"error: refusing dedup plan with unsupported schema {dplan['schema']!r}: "
                      f"{plan_path} (this recover_dates.py handles media-dedup schema 2): "
                      f"update media-organize and re-run the media-dedup scan.py", file=sys.stderr)
            sys.exit(2)
        for p, rec in (dplan.get("files") or {}).items():
            files[os.path.realpath(p)] = rec
        for p, rec in (dplan.get("manifest") or {}).items():
            manifest[os.path.realpath(p)] = rec
        roots.extend(dplan.get("roots") or [])
        for g in dplan["groups"]:
            if not isinstance(g, dict):
                continue
            tier = g.get("tier", "?")
            if tier not in ("exact", "same"):
                continue  # `related` pairs are separate shots - never date evidence
            mbrs = g.get("members") or []
            paths = [m.get("path") for m in mbrs if isinstance(m, dict) and m.get("path")]
            for m in mbrs:
                if not isinstance(m, dict) or not m.get("path"):
                    continue
                key = os.path.realpath(m["path"])
                for sp in paths:
                    rsp = os.path.realpath(sp)
                    if rsp == key:
                        continue
                    sib = next((x for x in mbrs if x.get("path") == sp), {})
                    members[key].append((rsp, tier, sib.get("dto", "")))
    return members, {"files": files, "manifest": manifest, "roots": roots,
                     "plans": list(plan_paths)}


def split_search(search):
    """Split --search arguments into (library folders, dedup plan.json files)."""
    dirs, plans = [], []
    for p in search:
        if p.lower().endswith(".json"):
            if not os.path.isfile(p):
                print(f"error: --search plan not found: {p}", file=sys.stderr)
                sys.exit(2)
            plans.append(p)
        else:
            dirs.append(p)
    return dirs, plans


def ocr_dates(path, is_video):
    if not OCR_FFMPEG:
        return []
    vf = "fps=1," if is_video else ""
    cmd = [OCR_FFMPEG, "-v", "error"] + (["-t", "6"] if is_video else []) + [
        "-i", path, "-vf", vf + "scale='min(1280,iw)':-2,format=gray,ocr=language=eng,"
        "metadata=print:key=lavfi.ocr.text:file=-", "-f", "null", "-"]
    p = subprocess.run(cmd, capture_output=True, text=True, errors="replace", timeout=300)
    found = []
    for line in p.stdout.splitlines():
        if not line.startswith("lavfi.ocr.text="):
            continue
        txt = line.split("=", 1)[1]
        for rx, _ in DATE_TEXT:
            for m in re.finditer(rx, txt):
                g = m.groupdict()
                try:
                    d = dt.datetime(int(g["y"]), int(g["m"]), int(g["d"]),
                                    int(g["H"] or 0), int(g["M"] or 0))
                except ValueError:
                    continue
                if 1990 <= d.year <= dt.datetime.now().year:
                    found.append((d, txt.strip()[:80]))
    uniq = {}
    for d, t in found:
        uniq.setdefault(d, t)
    return sorted(uniq.items())


def contact_sheet(path, is_video, out_jpg):
    os.makedirs(os.path.dirname(out_jpg), exist_ok=True)
    if is_video:
        dur = probe(path)[0] or 1
        vf = f"fps={6 / max(dur, 0.1):.4f},scale=320:-2,tile=3x2"
        cmd = ["ffmpeg", "-v", "error", "-y", "-i", path, "-vf", vf, "-frames:v", "1", out_jpg]
    else:
        cmd = ["ffmpeg", "-v", "error", "-y", "-i", path, "-vf", "scale=960:-2", "-frames:v", "1",
               out_jpg]
    subprocess.run(cmd, capture_output=True)
    return out_jpg if os.path.exists(out_jpg) else ""


def sheet_path(plan_dir, index, src_path):
    """Unique, deterministic contact-sheet path for one review row.

    Row index in review.csv order + sanitised basename: two items with the
    same basename in different folders never overwrite each other, on case-
    insensitive filesystems either, and no full path is leaked into the name.
    """
    base = os.path.basename(src_path)
    base = "".join("_" if (c in '/\\:*?"<>|' or ord(c) < 32) else c for c in base)
    return os.path.join(plan_dir, "sheets", "%04d_%s.jpg" % (index, base))


def _match_row(r, ctx):
    """Match one review row against every evidence source (worker: no prints,
    no file writes, read-only access to ctx).

    Returns (parts, stale_inc): parts holds everything but the contact sheet
    (rendered serially - two rows can share a file name); stale_inc counts
    the dedup entries skipped as stale in this row.
    """
    path = r["path"]
    is_video = os.path.splitext(path)[1].lower().lstrip(".") in ml.VIDEO_EXT
    sugg = []
    # 1. same content elsewhere
    if ctx["search_dirs"]:
        size = os.path.getsize(path)
        h = None
        for other in ctx["by_size"].get(size, []):
            if os.path.abspath(other) == os.path.abspath(path):
                continue
            h = h or sha256(path)
            if sha256(other) == h:
                sugg.append(("identical copy", other))
        if is_video:
            dur, w, hh = probe(path)
            mine = None
            for other, (od, ow, oh) in ctx["vid_meta"].items():
                if os.path.abspath(other) == os.path.abspath(path) or not dur or not od:
                    continue
                if abs(od - dur) > 0.15 or not w or not ow or abs(w / hh - ow / oh) > 0.02:
                    continue
                mine = mine or frames_sig(path, dur)
                theirs = frames_sig(other, od)
                if mine and theirs and sig_distance(mine, theirs) < 6:
                    sugg.append(("same video content", other))
    content = []
    if sugg:
        with _Heartbeat("recover 2/4 match exiftool", len(sugg)):
            meta = ml.exiftool_json([o for _, o in sugg])
        for kind, other in sugg:
            info = ml.resolve_date(other, meta.get(os.path.abspath(other), {}), {}, None,
                                   ctx["tz"])
            if info["datetime"] and info["status"] == "ok":
                content.append((info["datetime"], f"{kind}: {other} ({info['source']})", "high"))
    # 1b. dedup group members (same rules as the folder search; stale entries
    # skipped and counted, never used)
    dedup_note, conflict_items, stale_inc = "", [], 0
    dedup_members, dedup_meta = ctx["dedup_members"], ctx["dedup_meta"]
    if dedup_members:
        rkey = os.path.realpath(path)
        sibs = dedup_members.get(rkey, [])
        if sibs and (rkey in dedup_meta["files"] or rkey in dedup_meta["manifest"]):
            if not os.path.exists(rkey):
                stale_inc += 1
                dedup_note = ("dedup entries stale (review file deleted or moved "
                              "since the dedup scan) - re-run media-dedup scan")
                sibs = []
            else:
                fresh, why_stale = plan_entry_fresh(rkey, dedup_meta["files"],
                                                    dedup_meta["manifest"])
                if not fresh:
                    stale_inc += 1
                    dedup_note = (f"dedup entries stale ({why_stale}) - "
                                  f"re-run media-dedup scan")
                    sibs = []
        if sibs:
            sugg_paths = {os.path.realpath(s) for s, _ in sugg}
            cands = []
            for sib, tier, dto in sibs:
                if sib in sugg_paths:
                    continue  # already counted via folder search
                if not os.path.exists(sib):
                    # deleted/moved since the dedup scan (or never on disk):
                    # stale, never dto evidence (P5 - same rule as a missing
                    # review file above; plan_entry_fresh alone would call an
                    # unrecorded path fresh)
                    stale_inc += 1
                    continue
                fresh, why_stale = plan_entry_fresh(sib, dedup_meta["files"],
                                                    dedup_meta["manifest"])
                if not fresh:
                    stale_inc += 1
                    continue
                info = ctx["sib_resolved"].get(sib)
                if info is not None:
                    ev = f"dedup group member ({tier}): {sib} ({info['source']})"
                    if tier == "same":
                        ev += " - visual match, verify"
                    cands.append((info["datetime"], ev,
                                  "high" if tier == "exact" else "medium"))
                    continue
                d = parse_dto(dto)
                if d:
                    ev = f"dedup group member ({tier}): {sib} (dto)"
                    if tier == "same":
                        ev += " - visual match, verify"
                    cands.append((d, ev, "medium"))
            if len(cands) >= 2:
                ordered = sorted(cands, key=lambda c: (c[0], c[1]))
                spread = (ordered[-1][0] - ordered[0][0]).total_seconds()
                if spread > 2:
                    dedup_note = (f"conflict: dedup members disagree by {spread:.0f}s "
                                  f"({ordered[0][1]} vs {ordered[-1][1]}) - verify visually")
                    conflict_items = [f"{d} {ev}" for d, ev, _ in ordered]
                else:
                    content.append(ordered[0])
            elif cands:
                content.append(cands[0])
    # 3. OCR
    ocr = ocr_dates(path, is_video) if ctx["use_ocr"] else []
    # 4. neighbours
    nb = sorted(ctx["folder_dates"].get(os.path.dirname(path), []))
    neighbour = f"{nb[0]} .. {nb[-1]} ({len(nb)} files)" if nb else ""
    if content:
        best, conf, why = content[0][0], content[0][2], content[0][1]
    elif ocr:
        best, conf, why = ocr[0][0], "medium", f"OCR text '{ocr[0][1]}'"
    elif r.get("best_source") == "filename" or "filename" in r.get("flags", ""):
        m = re.search(r"filename \((\d{4}-\d{2}-\d{2} \d{2}:\d{2})\)", r.get("flags", ""))
        best = m.group(1) if m else r.get("best_guess", "")
        conf, why = "medium", "date in filename"
    else:
        best, conf, why = "", "none", "no evidence found - ask the user (see sheet) or keep in _revisar"
    if dedup_note:
        if conf == "none":
            why = dedup_note
        elif dedup_note.startswith("conflict:"):
            why = f"{why} | {dedup_note}"
    return {"path": path, "status": r["status"], "current_date": r["best_guess"],
            "suggested_datetime": str(best)[:19], "confidence": conf, "evidence": why,
            "ocr": " | ".join(f"{d:%Y-%m-%d %H:%M} '{t}'" for d, t in ocr),
            "same_content": " | ".join([f"{d} {w}" for d, w, _ in content]
                                        + conflict_items),
            "neighbours": neighbour, "sheet": "", "approved_datetime": "",
            "_needs_sheet": ctx["sheets"], "_is_video": is_video}, stale_inc


def _parse_date(text, what):
    try:
        return dt.datetime.strptime(str(text).strip(), "%Y-%m-%d").date()
    except ValueError:
        _usage("%s needs YYYY-MM-DD" % what)


def _parse_trip_window(text):
    t = str(text).strip()
    sep = ".." if ".." in t else (":" if ":" in t else None)
    if sep is None:
        _usage("--trip-window needs START:END (YYYY-MM-DD:YYYY-MM-DD)")
    a, b = t.split(sep, 1)
    start, end = _parse_date(a, "--trip-window start"), _parse_date(b, "--trip-window end")
    if end < start:
        _usage("--trip-window end is before start")
    return start, end


def _parse_offset_seconds(text):
    """'+02:30:00'/'-01:15' -> seconds; exit 2 on malformed input."""
    t = str(text).strip()
    if not t:
        _usage("--cluster-offset needs +HH:MM[:SS]")
    m = re.fullmatch(r"([+-])(\d{1,2}):([0-5]\d)(?::([0-5]\d))?", t)
    if not m:
        _usage("--cluster-offset needs +HH:MM[:SS] (got %r)" % text)
    hh, mm, ss = int(m.group(2)), int(m.group(3)), int(m.group(4) or 0)
    sec = hh * 3600 + mm * 60 + ss
    if sec > 14 * 3600:
        _usage("--cluster-offset must be at most 14 hours")
    return -sec if m.group(1) == "-" else sec


def _parse_clock_time(text):
    """'HH:MM'/'HH:MM:SS' -> datetime.time; exit 2 on malformed input."""
    t = str(text).strip()
    for fmt in ("%H:%M:%S", "%H:%M"):
        try:
            return dt.datetime.strptime(t, fmt).time()
        except ValueError:
            continue
    _usage("--cluster-time needs HH:MM[:SS] (got %r)" % text)


def _fmt_offset(seconds):
    sign = "-" if seconds < 0 else "+"
    s = abs(int(seconds))
    return "%s%02d:%02d:%02d" % (sign, s // 3600, (s % 3600) // 60, s % 60)


def load_reference_photos(dirs, tz, jobs=None):
    """Dated photos in DIR (trustworthy metadata only) for a trip window.

    Returns rows [{"path", "datetime", "source", "confidence"}] sorted by
    (datetime, path). Reads metadata only; never moves/edits anything. Photos
    whose date is missing or a camera reset default are ignored (a reference
    must itself be trustworthy).
    """
    paths = []
    for root in dirs:
        root = os.path.abspath(root)
        if not os.path.isdir(root):
            _usage("--reference-photos folder not found: %s" % root)
        ml.refuse_if_photos_library(root, what="--reference-photos")
        ml.refuse_link_root(root, what="--reference-photos")
    for root in dirs:
        root = os.path.abspath(root)
        for d, dirnames, files in ml.walk_dirs(
                root, skip_dir=lambda name, full: (
                    name.startswith(".") or name.lower().endswith(".photoslibrary")
                    or ml.is_system_dir_name(name))):
            dirnames[:] = [x for x in dirnames if not (x.startswith(".")
                                                       or x.lower().endswith(".photoslibrary")
                                                       or ml.is_system_dir_name(x))]
            for f in sorted(files):
                if f.startswith("."):
                    continue
                p = os.path.join(d, f)
                if os.path.splitext(f)[1].lower().lstrip(".") not in ml.MEDIA_EXT:
                    continue
                try:
                    st = os.lstat(p)
                except OSError:
                    continue
                if ml.link_kind(st) or ml.is_placeholder(p):
                    continue
                paths.append(p)
    paths = sorted(set(paths))
    if not paths:
        return []
    chunks = [paths[i:i + 500] for i in range(0, len(paths), 500)]
    metas = []
    for c in chunks:
        try:
            metas.append(ml.exiftool_json(c))
        except Exception as exc:
            print("warning: reference photos metadata unavailable (%s)" % exc,
                  file=sys.stderr)
            return []
    rows = []
    for c, m in zip(chunks, metas):
        for p in c:
            info = ml.resolve_date(p, m.get(os.path.abspath(p), {}), {}, None, tz)
            if info.get("datetime") and info.get("status") == "ok" and \
                    not any(str(f).startswith("gopro") for f in info.get("flags", [])):
                rows.append({"path": p,
                             "datetime": info["datetime"].isoformat(sep=" "),
                             "source": info.get("source") or "",
                             "confidence": info.get("confidence") or ""})
    rows.sort(key=lambda r: (r["datetime"], r["path"]))
    return rows


def cluster_sheet_path(plan_dir, cluster_id, index, src_path):
    base = os.path.basename(src_path)
    base = "".join("_" if (c in '/\\:*?"<>|' or ord(c) < 32) else c for c in base)
    return os.path.join(plan_dir, "sheets",
                        "cluster_%s_%02d_%s.jpg" % (cluster_id, index, base))


def reference_sheet_path(plan_dir, index, src_path):
    base = os.path.basename(src_path)
    base = "".join("_" if (c in '/\\:*?"<>|' or ord(c) < 32) else c for c in base)
    return os.path.join(plan_dir, "sheets", "ref_%04d_%s.jpg" % (index, base))


def propose_clusters(plan, plan_dir, rows, ref_rows, trip_window, day_map, offset_map,
                     overrides_path, tz, sheets):
    """Propose a day and a per-cluster offset for GoPro reset clusters (#668).

    Day and time confidence are reported separately and honestly:
      - day: user/--cluster-day (high), single-day window/reference range
        (medium), multi-day window (none: needs --cluster-day after the
        visual comparison), no window (none).
      - time: a user-supplied offset (high, e.g. measured against GPS-dated
        phone photos), otherwise synthetic noon start keeping the real clock
        intervals (marked synthetic: time of day is NOT known).
    Writes cluster_recovery.csv, optionally contact sheets and the
    --overrides file for approval (approved_datetime stays empty; the user /
    agent copies the proposed datetime into it after review).
    """
    clusters = plan.get("clusters") or []
    if not clusters:
        return []
    bounds = None
    if trip_window:
        bounds = (trip_window[0], trip_window[1])
    if ref_rows:
        dates = []
        for r in ref_rows:
            try:
                dates.append(dt.datetime.fromisoformat(r["datetime"]).date())
            except ValueError:
                pass
        if dates:
            rb = (min(dates), max(dates))
            bounds = rb if bounds is None else (max(bounds[0], rb[0]), min(bounds[1], rb[1]))
    if bounds and bounds[1] < bounds[0]:
        bounds = None
    op_by_src = {}
    for op in plan.get("operations") or []:
        if op.get("role") == "main" and op.get("src") and op.get("dst"):
            op_by_src[os.path.abspath(op["src"])] = os.path.abspath(op["dst"])
    known = {c["id"] for c in clusters}
    for cid in list(day_map) + list(offset_map):
        if cid not in known:
            _usage("unknown cluster id %r (known: %s)" % (cid, ", ".join(sorted(known))))
    out, out_rows, ov_rows = [], [], []
    for c in clusters:
        cid = c["id"]
        clocks = []
        for cl in c.get("clips") or []:
            try:
                clocks.append((cl["path"], dt.datetime.fromisoformat(cl["clock"])))
            except (KeyError, ValueError):
                continue
        if not clocks:
            continue
        clocks.sort(key=lambda x: (x[1], x[0]))
        clock_start = clocks[0][1]
        proposed_day = None
        day_conf, day_ev = "none", ""
        if cid in day_map:
            proposed_day = day_map[cid]
            day_conf, day_ev = "high", "user-selected cluster day (--cluster-day)"
        elif bounds:
            if bounds[0] == bounds[1]:
                proposed_day = bounds[0]
                day_conf = "medium"
                day_ev = ("trip window/reference photos cover a single day "
                          "(%s)" % proposed_day)
            else:
                day_ev = ("window covers %d days (%s..%s); compare the sheets and pass "
                          "--cluster-day %s=YYYY-MM-DD"
                          % ((bounds[1] - bounds[0]).days + 1, bounds[0], bounds[1], cid))
        else:
            day_ev = ("no trip window or reference photos; pass --trip-window or "
                      "--cluster-day %s=YYYY-MM-DD" % cid)
        offset_sec = None
        time_conf, time_ev = "none", ""
        if cid in offset_map:
            if proposed_day is None:
                time_ev = ("a start time needs a day first (--cluster-day or a "
                           "single-day window)")
            else:
                anchor = dt.datetime.combine(proposed_day, offset_map[cid])
                offset_sec = int((anchor - clock_start).total_seconds())
                time_conf = "high"
                time_ev = ("user-supplied start time on the proposed day "
                           "(e.g. matched against GPS-dated phone photos)")
        elif proposed_day is not None:
            noon = dt.datetime.combine(proposed_day, dt.time(12, 0, 0))
            offset_sec = int((noon - clock_start).total_seconds())
            time_conf = "synthetic"
            time_ev = ("synthetic noon start, real clock intervals preserved "
                       "(no GPS/reference time match; time of day is NOT known)")
        prop_rows = []
        if offset_sec is not None:
            for path, clk in clocks:
                t = clk + dt.timedelta(seconds=offset_sec)
                prop_rows.append((path, t))
        sheets_list = []
        if sheets:
            for i, (path, _clk) in enumerate(clocks, 1):
                is_vid = os.path.splitext(path)[1].lower().lstrip(".") in ml.VIDEO_EXT
                sp = cluster_sheet_path(plan_dir, cid, i, path)
                if contact_sheet(path, is_vid, sp):
                    sheets_list.append(sp)
        first = prop_rows[0][1].isoformat(sep=" ") if prop_rows else ""
        last = prop_rows[-1][1].isoformat(sep=" ") if prop_rows else ""
        rec = {
            "cluster_id": cid,
            "clips": len(clocks),
            "default_date": c.get("default_date", ""),
            "model": c.get("model", ""),
            "clock_start": clock_start.isoformat(sep=" "),
            "clock_end": clocks[-1][1].isoformat(sep=" "),
            "proposed_day": str(proposed_day) if proposed_day else "",
            "day_confidence": day_conf,
            "day_evidence": day_ev,
            "offset_seconds": "" if offset_sec is None else offset_sec,
            "proposed_offset": "" if offset_sec is None else _fmt_offset(offset_sec),
            "time_confidence": time_conf,
            "time_evidence": time_ev,
            "first_proposed": first,
            "last_proposed": last,
            "sheets": " | ".join(sheets_list),
        }
        out.append(rec)
        out_rows.append(rec)
        for path, _clk in clocks:
            rec_cells = [path, "", "", cid, day_conf, time_conf,
                         "" if offset_sec is None else offset_sec,
                         day_ev + ("; " + time_ev if time_ev else "")]
            if prop_rows:
                val = dict(prop_rows)[path].strftime("%Y-%m-%d %H:%M:%S")
                rec_cells[2] = val
            ov_rows.append(rec_cells)
            dst = op_by_src.get(os.path.abspath(path))
            if dst and dst != path:
                rec_cells2 = list(rec_cells)
                rec_cells2[0] = dst
                ov_rows.append(rec_cells2)
    fields = ["cluster_id", "clips", "default_date", "model", "clock_start", "clock_end",
              "proposed_day", "day_confidence", "day_evidence", "offset_seconds",
              "proposed_offset", "time_confidence", "time_evidence", "first_proposed",
              "last_proposed", "sheets"]
    with open(os.path.join(plan_dir, "cluster_recovery.csv"), "w", newline="",
              encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        w.writerows(out_rows)
    if overrides_path:
        with open(overrides_path, "w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            w.writerow(["path", "approved_datetime", "proposed_datetime", "cluster_id",
                        "day_confidence", "time_confidence", "offset_seconds", "evidence"])
            for r in ov_rows:
                w.writerow(r)
    return out


def main():
    ml.fix_stdio()
    a = sys.argv[1:]
    if not a or a[0].startswith("--"):
        print(__doc__)
        sys.exit(2)
    plan_dir = os.path.abspath(a[0])
    search = []
    i = 1
    tzname, use_ocr, sheets, jobs_arg = "local", True, False, None
    trip_window = None
    ref_photos = []
    day_map, offset_map = {}, {}
    overrides_out = None
    while i < len(a):
        tok = a[i]
        if tok == "--search":
            i += 1
            before = len(search)
            while i < len(a) and not a[i].startswith("--"):
                search.append(os.path.abspath(a[i]))
                i += 1
            if len(search) == before:
                _usage("--search needs at least one folder or dedup plan")
            continue
        if tok in ("--trip-window", "--reference-photos", "--cluster-day",
                   "--cluster-time", "--overrides"):
            if i + 1 >= len(a) or a[i + 1].startswith("--"):
                _usage("%s needs a value" % tok)
            val = a[i + 1]
            i += 2
            if tok == "--trip-window":
                trip_window = _parse_trip_window(val)
            elif tok == "--reference-photos":
                ref_photos.append(os.path.abspath(val))
                while i < len(a) and not a[i].startswith("--"):
                    ref_photos.append(os.path.abspath(a[i]))
                    i += 1
            elif tok == "--cluster-day":
                if "=" not in val:
                    _usage("--cluster-day needs ID=YYYY-MM-DD")
                cid, day = val.split("=", 1)
                day_map[cid] = _parse_date(day, "--cluster-day")
            elif tok == "--cluster-time":
                if "=" not in val:
                    _usage("--cluster-time needs ID=HH:MM[:SS]")
                cid, tm = val.split("=", 1)
                offset_map[cid] = _parse_clock_time(tm)
            else:
                overrides_out = os.path.abspath(val)
            continue
        if tok == "--tz":
            if i + 1 >= len(a) or a[i + 1].startswith("--"):
                _usage("--tz needs a timezone name")
            tzname = a[i + 1]
            i += 2
            continue
        if tok == "--jobs":
            if i + 1 >= len(a) or a[i + 1].startswith("--"):
                _usage("--jobs needs an integer >= 1")
            jobs_arg = a[i + 1]
            i += 2
            continue
        if tok == "--no-ocr":
            use_ocr = False
            i += 1
            continue
        if tok == "--sheets":
            sheets = True
            i += 1
            continue
        if tok.startswith("--"):
            _usage("unknown option %s" % tok)
        _usage("unexpected argument %s" % tok)
    jobs = _parse_jobs(jobs_arg)
    try:
        tz = ml.tzinfo(tzname)
    except (ValueError, RuntimeError) as exc:
        _usage(str(exc))
    plan = json.load(open(os.path.join(plan_dir, "plan.json"), encoding="utf-8"))
    clusters = plan.get("clusters") or []
    rows = list(csv.DictReader(open(os.path.join(plan_dir, "review.csv"), encoding="utf-8")))
    rows = [r for r in rows if r["status"] in ("suspicious", "undated", "low-confidence")]
    ref_rows = []
    if ref_photos:
        ref_rows = load_reference_photos(ref_photos, tz, jobs)
        if sheets:
            for ri, rr in enumerate(ref_rows, 1):
                is_vid = os.path.splitext(rr["path"])[1].lower().lstrip(".") in ml.VIDEO_EXT
                rr["sheet"] = contact_sheet(rr["path"], is_vid,
                                            reference_sheet_path(plan_dir, ri, rr["path"]))
        with open(os.path.join(plan_dir, "reference_photos.csv"), "w", newline="",
                  encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=["path", "datetime", "source",
                                              "confidence", "sheet"])
            w.writeheader()
            for rr in ref_rows:
                w.writerow({"path": rr["path"], "datetime": rr["datetime"],
                            "source": rr["source"], "confidence": rr["confidence"],
                            "sheet": rr.get("sheet", "")})
    if not rows and not clusters:
        print("nothing to recover")
        return

    # neighbours: dates of good files per source folder
    folder_dates = defaultdict(list)
    for g in plan["groups"]:
        if g["date"]["status"] == "ok" and g["date"]["datetime"]:
            folder_dates[os.path.dirname(g["main"])].append(g["date"]["datetime"])

    # index of the search libraries (size -> paths; duration for videos)
    # plus dedup group members from any --search plan.json
    search_dirs, plan_files = split_search(search)
    dedup_members, dedup_meta = load_dedup_members(plan_files)
    matched, stale = 0, 0
    if plan_files:
        print(f"loaded {len(plan_files)} dedup plan(s): "
              f"{sum(len(v) for v in dedup_members.values())} group membership(s) ...",
              file=sys.stderr)
        matched = sum(1 for r in rows if os.path.realpath(r["path"]) in dedup_members)
        print(f"matched {matched} of {len(rows)} review items in the dedup plan(s)",
              file=sys.stderr)
        if matched == 0:
            print("warning: matched 0 review items in the dedup plan(s) - the plan "
                  "may be from another library or mount point", file=sys.stderr)
        org_sources = [os.path.realpath(s) for s in plan.get("sources", [])]
        dedup_roots = [os.path.realpath(rt) for rt in dedup_meta["roots"]]
        if dedup_roots and org_sources and not _paths_overlap(dedup_roots, org_sources):
            print(f"warning: dedup plan roots {dedup_meta['roots']} do not overlap "
                  f"the organize plan sources {plan.get('sources', [])} - the plan "
                  f"may be from another library", file=sys.stderr)
    by_size, videos = defaultdict(list), []
    vid_meta = {}
    if search_dirs:
        print(f"indexing {len(search_dirs)} search folder(s) ...", file=sys.stderr)
        for root in search_dirs:
            ml.refuse_link_root(root, what="--search root")
            ml.refuse_if_photos_library(root, what="--search root")
        for root in search_dirs:
            for d, dirs, files in ml.walk_dirs(
                    root, skip_dir=lambda name, full: (
                        name.startswith(".") or name.lower().endswith(".photoslibrary")
                        or ml.is_system_dir_name(name))):
                dirs[:] = [x for x in dirs if not (x.startswith(".")
                                                   or x.lower().endswith(".photoslibrary")
                                                   or ml.is_system_dir_name(x))]
                for f in sorted(files):
                    p = os.path.join(d, f)
                    try:
                        st = os.lstat(p)
                    except OSError:
                        continue
                    if ml.link_kind(st):
                        continue
                    if ml.is_placeholder(p):
                        continue  # P1: never read/probe/hash a cloud placeholder
                    e = os.path.splitext(f)[1].lower().lstrip(".")
                    if e not in ml.MEDIA_EXT:
                        continue
                    try:
                        by_size[os.path.getsize(p)].append(p)
                    except OSError:
                        continue
                    if e in ml.VIDEO_EXT:
                        videos.append(p)
        n_indexed = sum(len(v) for v in by_size.values())
        progress("recover 1/4 index", n_indexed, n_indexed)
        progress("recover 1/4 index", 0, len(videos))
        for _vi, p in enumerate(videos, 1):
            vid_meta[p] = probe(p)
            progress("recover 1/4 index", _vi, len(videos))
    # re-resolve every dedup sibling that still exists with the same date rules
    # the folder --search path uses (raw dto is only a medium fallback below)
    sib_resolved = {}
    if plan_files:
        sib_paths = sorted({sib for v in dedup_members.values() for sib, _, _ in v
                            if os.path.exists(sib) and not ml.is_placeholder(sib)})
        if sib_paths:
            # O-PAR (#162): one exiftool process per 500 chunk, chunks in
            # threads (subprocess releases the GIL); dicts merged back in
            # chunk order, the same mapping as one call. The resolve loop is
            # threaded too; both stay in sorted order so evidence is
            # identical for any N.
            progress("recover 2/4 match", 0, len(sib_paths))
            chunks = [sib_paths[_s0:_s0 + 500] for _s0 in range(0, len(sib_paths), 500)]
            with _Heartbeat("recover 2/4 match exiftool", len(sib_paths)):
                if jobs > 1 and len(chunks) > 1:
                    with ThreadPoolExecutor(max_workers=min(jobs, len(chunks)),
                                            thread_name_prefix="exiftool") as ex:
                        metas = [f.result() for f in
                                 [ex.submit(ml.exiftool_json, c) for c in chunks]]
                else:
                    metas = [ml.exiftool_json(c) for c in chunks]
            sib_meta = {}
            _done = 0
            for c, m in zip(chunks, metas):
                sib_meta.update(m)
                _done += len(c)
                progress("recover 2/4 match", min(_done, len(sib_paths)),
                         len(sib_paths))
            progress("recover 2/4 resolve", 0, len(sib_paths))

            def _resolve_sib(sib):
                info = ml.resolve_date(sib, sib_meta.get(os.path.abspath(sib), {}),
                                       {}, None, tz)
                return sib, (info if (info["datetime"] and info["status"] == "ok")
                             else None)

            with _Heartbeat("recover 2/4 resolve", len(sib_paths)):
                if jobs > 1 and len(sib_paths) > 1:
                    with ThreadPoolExecutor(max_workers=min(jobs, len(sib_paths)),
                                            thread_name_prefix="resolve") as ex:
                        resolved = [f.result() for f in
                                    [ex.submit(_resolve_sib, s) for s in sib_paths]]
                else:
                    resolved = [_resolve_sib(s) for s in sib_paths]
            for _si, (sib, info) in enumerate(resolved, 1):
                if info is not None:
                    sib_resolved[sib] = info
                progress("recover 2/4 resolve", _si, len(sib_paths))
    out_rows = []
    progress("recover 2/4 match", 0, len(rows))
    if use_ocr:
        progress("recover 3/4 ocr", 0, len(rows))
    if sheets:
        progress("recover 4/4 sheets", 0, len(rows))
    # O-PAR (#162): rows are independent (own probes/OCR/resolve), so they
    # match in threads; contact sheets stay serial and each row gets its own
    # deterministic name (sheet_path), and every progress line is emitted back
    # in review.csv order, so recovery.csv/stdout are identical for any N.
    ctx = {"search_dirs": search_dirs, "by_size": by_size, "vid_meta": vid_meta,
           "folder_dates": folder_dates, "use_ocr": use_ocr,
           "dedup_members": dedup_members, "dedup_meta": dedup_meta,
           "sib_resolved": sib_resolved, "tz": tz, "sheets": sheets}
    with _Heartbeat("recover rows", len(rows)):
        if jobs > 1 and len(rows) > 1:
            with ThreadPoolExecutor(max_workers=min(jobs, len(rows)),
                                    thread_name_prefix="recover") as ex:
                matched = [f.result() for f in [ex.submit(_match_row, r, ctx) for r in rows]]
        else:
            matched = [_match_row(r, ctx) for r in rows]
    for _ri, (parts, stale_inc) in enumerate(matched, 1):
        progress("recover 2/4 match", _ri, len(rows))
        stale += stale_inc
        if use_ocr:
            progress("recover 3/4 ocr", _ri, len(rows))
        if sheets:
            parts = dict(parts)
            parts["sheet"] = contact_sheet(parts["path"], parts["_is_video"],
                                           sheet_path(plan_dir, _ri, parts["path"]))
            progress("recover 4/4 sheets", _ri, len(rows))
        parts = {k: v for k, v in parts.items() if not k.startswith("_")}
        out_rows.append(parts)
    out = os.path.join(plan_dir, "recovery.csv")
    fields = list(out_rows[0].keys()) if out_rows else [
        "path", "status", "current_date", "suggested_datetime", "confidence",
        "evidence", "ocr", "same_content", "neighbours", "sheet",
        "approved_datetime"]
    with open(out, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        w.writerows(out_rows)
    c = Counter(r["confidence"] for r in out_rows)
    print(f"{len(out_rows)} item(s): " + ", ".join(f"{k}={v}" for k, v in c.most_common()))
    props = propose_clusters(plan, plan_dir, rows, ref_rows, trip_window, day_map,
                             offset_map, overrides_out, tz, sheets)
    if props:
        okn = sum(1 for p in props if p["proposed_day"])
        print(f"{len(props)} clock-reset cluster(s): {okn} with a proposed day, "
              f"{len(props) - okn} need a day (cluster_recovery.csv"
              + (", overrides written: %s" % overrides_out if overrides_out else "") + ")")
    if stale:
        print(f"{stale} stale dedup entries ignored - re-run media-dedup scan",
              file=sys.stderr)
    print(f"OCR: {'on (' + OCR_FFMPEG + ')' if OCR_FFMPEG and use_ocr else 'off'}")
    print(f"written: {out}\nApprove by filling approved_datetime and passing the file to "
          f"scan.py --overrides.")


if __name__ == "__main__":
    main()
