#!/usr/bin/env python3
"""Plan how to organize a media library by capture date. READ-ONLY.

Usage:
  python3 -I scan.py SRC [SRC ...] --dest DEST --out PLAN_DIR
                     [--tz America/Sao_Paulo|local] [--video-local]
                     [--overrides overrides.csv] [--layout year|keep]
                     [--accept-date-only] [--min-age MINUTES] [--include-sensitive]
                     [--cache FILE]
                     [--exclude-list FILE] [--pipeline-written FILE]
                     [--no-resume] [--include-takeout-trash]
                     [--incremental] [--since AGE|DATE] [--state-file FILE]

A Google Takeout trash folder (`Takeout/Google Fotos/Lixeira` or
`Google Photos/Trash`, localized) is skipped by default and counted in the
summary; `--include-takeout-trash` organises it like any other folder.
--min-age (default 10): skip files modified in the last N minutes - they may still
be syncing (iCloud) or extracting (Takeout). Re-run later; finished files are kept.
A young file or a cloud placeholder holds back its WHOLE capture unit (Live Photo
still+video, RAW+JPEG, sidecars): the unit is planned only when every member is
present and settled, so runs never split a capture in two.
--cache (default: the shared metadata cache under the user cache dir,
medialib.default_cache_path(); pass "" to disable): expensive reads (exiftool rows)
are reused across scans - an unchanged library is barely re-read on the second run.
--exclude-list FILE: hold back the listed files' WHOLE capture units (one path per
  line, `#` comments allowed; a CSV with a `path` column, e.g. consolidate's
  repair-list.csv, is accepted directly; matching is NFC + case-insensitive)
  - e.g. files media-repair flagged `repair-first`. Held-back files are counted
  in the summary and listed in plan.json `ignored` with the reason; nothing
  about them is planned or dated. Entries matching nothing are reported as
  `exclude_list_unmatched` (plan + summary).
--pipeline-written FILE: paths written by an earlier pipeline stage (repair
  `*_fixed.*` outputs, dedup `--merge-metadata` XMP sidecars) that are exempt
  from --min-age when they are still byte-identical to their journal record;
  one path per line, `#` comments allowed, same matching as --exclude-list.
--accept-date-only: organise files whose only evidence is a date without time
(WhatsApp IMG-YYYYMMDD-WAnnnn, "holiday 2019-07-04.jpg") as YYYY-MM-DD_000000,
ordered by the WhatsApp counter / original name. Default: send them to review.
--no-resume: ignore --out/units.jsonl and re-resolve every unit (the journal is
still rewritten, so the next run can resume again).

Incremental (issue #205): `--incremental` processes only new/modified files
at full cost - everything else reuses the journal above and the shared cache,
so a growing library (Takeout, WhatsApp, iCloud) costs ~0 for settled files.
Outputs stay complete (same plan.json/plan.csv/review.csv/summary.txt as a
full run); the run additionally records `plan.json: incremental`
{mode/since/reused/processed}, a summary line, and the state pointer in
--out/scan-state.json (or --state-file). `--since 7d|2026-11-01|1700000000`
bounds the rescan: journal hits with any member newer than the cutoff are
re-resolved (e.g. after a model/code fix), older hits stay reused. New paths
are always processed even when their mtime predates the pointer (Takeout
extraction preserves old dates: the journal seen-set, not the mtime, decides
"new"). Full scans stay the default: without --incremental nothing changes
(no state file, byte-identical outputs).

Resume (X-RESUME, #147): the per-unit dates below are journaled in
--out/units.jsonl (one header line + one line per resolved unit, append+fsync).
Re-running the same command resumes automatically: unchanged units skip the
expensive resolve step. Interrupting with Ctrl+C keeps every appended line (no
partial plan is written); re-run to finish with a byte-identical plan
(plan.json modulo its `created` timestamp, plan.csv/review.csv/summary.txt
byte-identical). A changed batch or changed params (tz, video-utc, overrides,
code/exiftool versions) re-resolves what is stale.

Sensitive material (media-sensitive): a file named `<stem>.nsfw.<ext>` keeps the marker in
its new name (`YYYY-MM-DD_HHMMSS_0001.nsfw.<ext>`); the marker never changes the date,
the sequence or collision checks, and if ANY member of a unit (sidecar, Live Photo
partner, Takeout json) carries it the whole unit gets it. Everything under a `_sensivel/`
folder is skipped (and counted in the summary) unless --include-sensitive is given; then
it is organised into DEST/_sensivel/YYYY/ (undated: DEST/_sensivel/_revisar/), keeping the
segregation. `_sensivel/_quarentena/` is never touched.

Writes to PLAN_DIR (never touches SRC or DEST):
  plan.json    every operation (source -> target) with the date evidence
  plan.csv     the same, for spreadsheets
  review.csv   files that need a human decision (suspicious / undated / conflicts)
  summary.txt  counts per date source, status and target folder
  skipped_recent.txt  paths skipped by --min-age (still changing) + wait_until
  units.jsonl  per-unit date journal for resume (see above)

Naming: DEST/YYYY/YYYY-MM-DD_HHMMSS.ext (local capture time). When more than one
file group falls on the same second, every one of them gets _0001, _0002, ...
(ordered by sub-second, burst order, original name). A name already present in
DEST is never reused: an existing bare name counts as the first of its second.
Sidecars (.xmp/.aae/Takeout .json) and Live Photo / RAW+JPEG pairs travel with
their main file and share its new name - but only with positive evidence of ONE
capture (Live ID, matching capture times, a short same-stem motion part without
a Live ID, edited-variant names); a shared stem
alone never groups files (references/grouping.md).
Files whose date is suspicious or unknown go to DEST/_revisar/ with their
original name (see references/date-recovery.md).
"""
import csv
import datetime as dt
import hashlib
import json
import os
import re
import stat
import sys
import time
from collections import Counter, defaultdict

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import medialib as ml  # noqa: E402

SKIP_DIRS = {".git", "@eaDir", ".Trash", ".Trashes", ".Spotlight-V100", ".fseventsd",
             "_revisar", "_duplicados", "_social_stamp", "_declutter",
             "media-repair-backup"}
GOPRO_CLUSTER_GAP_S = 8 * 24 * 3600  # one reset session: clips within the default window (8 days)


# ---- incremental stderr progress (O-PROG, #125) --------------------------------
# Local helper on purpose: the shared copy (scripts/medialib.py) must stay
# byte-identical to shared/medialib.py (tools/sync_shared.py --check gate), so
# these ~20 lines live here instead of there. Progress goes to stderr ONLY -
# stdout is a contract (run_tests.py asserts byte-identical plans/stdout).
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


class _Heartbeat:
    """Periodic stderr 'still working' tick around one long blocking call.

    Count-based progress() stays silent inside a single exiftool chunk (500
    files on a slow disk can take minutes); the heartbeat ticks every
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


# ---- incremental date journal + resume (X-RESUME, #147) ------------------------
# The dates phase (scan 4/6) is the expensive per-unit step on big libraries:
# resolve_date() over every capture unit. Each resolved unit is appended to
# --out/units.jsonl (flush+fsync per line) and the next run resumes
# automatically: entries whose member files are unchanged (path,size,mtime_ns
# per file in ml.unit_files) and whose params match (tz, video_utc, overrides
# content, filename batch counts, code + exiftool versions) skip resolve_date.
# Ctrl+C keeps every appended line (no partial plan is ever written); re-run
# the same command to finish with a byte-identical plan. --no-resume ignores
# (and rewrites) the journal. Privacy: like plan.json, the journal carries
# absolute paths and stays in --out; stderr lines carry counts only.
JOURNAL_NAME = "units.jsonl"
_JOURNAL_VERSION = 1
_FAIL_AFTER_ENV = "MEDIA_ORGANIZE_FAIL_AFTER_UNITS"  # test-only fault injection


def _freeze(o):
    """JSON-safe copy of a resolve_date() dict (datetimes -> tagged strings)."""
    if isinstance(o, dt.datetime):
        return {"$datetime": o.isoformat(sep=" ")}
    if isinstance(o, dict):
        return {k: _freeze(v) for k, v in o.items()}
    if isinstance(o, (list, tuple)):
        return [_freeze(v) for v in o]
    return o


def _thaw(o):
    """Inverse of _freeze: tagged strings -> datetime (naive, as resolved)."""
    if isinstance(o, dict):
        if set(o.keys()) == {"$datetime"}:
            return dt.datetime.fromisoformat(o["$datetime"])
        return {k: _thaw(v) for k, v in o.items()}
    if isinstance(o, list):
        return [_thaw(v) for v in o]
    return o


def _file_sha(path):
    try:
        h = hashlib.sha256()
        with open(path, "rb") as f:
            for chunk in iter(lambda: f.read(1 << 20), b""):
                h.update(chunk)
        return h.hexdigest()[:16]
    except OSError:
        return "missing"


def _code_sha():
    here = os.path.dirname(os.path.abspath(__file__))
    h = hashlib.sha256()
    for name in ("scan.py", "medialib.py"):
        try:
            with open(os.path.join(here, name), "rb") as f:
                h.update(f.read())
        except OSError:
            h.update(b"missing:" + name.encode())
    return h.hexdigest()[:16]


def _exiftool_ver():
    try:
        import subprocess
        p = subprocess.run(["exiftool", "-ver"], capture_output=True, text=True,
                           timeout=60, stdin=subprocess.DEVNULL)
        return p.stdout.strip().splitlines()[0][:32] if p.returncode == 0 else "unknown"
    except Exception:
        return "unknown"


def _stat_fp(paths):
    """Fingerprint for one unit: sorted [abspath, size, mtime_ns] per file."""
    fp = []
    for p in paths:
        try:
            st = os.stat(p)
            fp.append([os.path.abspath(p), st.st_size, st.st_mtime_ns])
        except OSError:
            fp.append([os.path.abspath(p), -1, -1])
    fp.sort()
    return fp


def _journal_header(a, fn_counts):
    return {"type": "x-resume-header", "v": _JOURNAL_VERSION,
            "params": {"tz": a["tz"], "video_utc": a["video_utc"],
                       "overrides_sha": _file_sha(os.path.abspath(a["overrides"]))
                       if a["overrides"] else "none",
                       "fn_counts": dict(sorted(fn_counts.items())),
                       "code_sha": _code_sha(), "exiftool": _exiftool_ver()}}


def _load_journal(path, want):
    """Return (prev, fresh, note): prev maps main abspath -> unit entry.

    `fresh` is True when the caller must (re)write the header: missing/empty
    file, torn header, or params that no longer match (batch or params changed
    -> full re-resolve, never a stale date). Torn tail lines are skipped.
    `note` is a counts-only stderr line (or "")."""
    if not os.path.isfile(path) or os.path.getsize(path) == 0:
        return {}, True, ""
    try:
        with open(path, encoding="utf-8") as f:
            lines = f.read().splitlines()
    except OSError:
        return {}, True, ""
    try:
        head = json.loads(lines[0]) if lines else None
    except ValueError:
        head = None
    if (not isinstance(head, dict) or head.get("type") != "x-resume-header"
            or head.get("v") != _JOURNAL_VERSION
            or head.get("params") != want["params"]):
        return {}, True, ("resume: params/batch changed - re-resolving all units "
                          "(%s kept for reference)" % JOURNAL_NAME)
    prev, torn = {}, 0
    for line in lines[1:]:
        try:
            rec = json.loads(line)
        except ValueError:
            torn += 1
            continue
        if (isinstance(rec, dict) and rec.get("type") == "unit" and rec.get("main")
                and isinstance(rec.get("fp"), list) and isinstance(rec.get("date"), dict)):
            prev[os.path.abspath(rec["main"])] = rec
        else:
            torn += 1
    note = "resume: %d journaled unit(s) loaded%s" % (
        len(prev), " (%d torn line(s) skipped)" % torn if torn else "")
    return prev, False, note


def _append_journal(fh, entry):
    fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
    fh.flush()
    os.fsync(fh.fileno())


def _rewrite_journal(path, header, entries):
    tmp = os.path.join(os.path.dirname(path), ".%s.tmp" % JOURNAL_NAME)
    try:
        with open(tmp, "w", encoding="utf-8") as fh:
            fh.write(json.dumps(header, ensure_ascii=False, sort_keys=True) + "\n")
            for e in entries:
                fh.write(json.dumps(e, ensure_ascii=False, sort_keys=True) + "\n")
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    except OSError:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _usage(msg):
    """Usage error: stderr message and exit 2 (SKILL.md exit-code table)."""
    print(msg, file=sys.stderr)
    sys.exit(2)


def parse_args(argv):
    a = {"src": [], "dest": None, "out": None, "tz": "local", "video_utc": True,
         "overrides": None, "layout": "year", "date_only": False, "min_age": 10.0,
         "include_sensitive": False, "cache": ml.default_cache_path(), "exclude_list": None,
         "pipeline_written": None,
         "no_resume": False, "incremental": False, "since": None, "state_file": None,
         "include_takeout_trash": False}
    it = iter(argv)

    def val(flag):
        try:
            v = next(it)
        except StopIteration:
            _usage("%s needs a value" % flag)
        if v.startswith("--"):
            _usage("%s needs a value" % flag)
        return v

    for x in it:
        if x == "--dest":
            a["dest"] = val(x)
        elif x == "--out":
            a["out"] = val(x)
        elif x == "--tz":
            a["tz"] = val(x)
        elif x == "--video-local":
            a["video_utc"] = False
        elif x == "--overrides":
            a["overrides"] = val(x)
        elif x == "--layout":
            a["layout"] = val(x)
        elif x == "--accept-date-only":
            a["date_only"] = True
        elif x == "--include-sensitive":
            a["include_sensitive"] = True
        elif x == "--include-takeout-trash":
            a["include_takeout_trash"] = True
        elif x == "--incremental":
            a["incremental"] = True
        elif x == "--since":
            a["since"] = val(x)
            a["incremental"] = True
        elif x == "--state-file":
            a["state_file"] = val(x)
            a["incremental"] = True
        elif x == "--no-resume":
            a["no_resume"] = True
        elif x == "--cache":
            a["cache"] = val(x) or None
        elif x == "--min-age":
            raw = val(x)
            try:
                a["min_age"] = float(raw)
            except ValueError:
                _usage("--min-age needs a number")
        elif x == "--exclude-list":
            a["exclude_list"] = val(x)
        elif x == "--pipeline-written":
            a["pipeline_written"] = val(x)
        elif x.startswith("--"):
            _usage("unknown option %s" % x)
        else:
            a["src"].append(x)
    if a["layout"] not in ("year", "keep"):
        _usage("--layout must be year or keep")
    if not a["src"] or not a["dest"] or not a["out"]:
        print(__doc__)
        sys.exit(2)
    return a


def is_placeholder(path):
    # shared helper (#227): macOS dataless flag, Windows Cloud Files attributes
    # (st_file_attributes) or a sparse cloud stub - one gate for every OS.
    return ml.is_placeholder(path)


def refuse_symlink_root(root):
    """Repository link policy: a symlinked/junction scan root is never followed."""
    ml.refuse_link_root(root, what="scan root")


def walk(roots, include_takeout_trash=False, trash_dirs=None, system_dirs=None):
    """Walk scan roots with the repository link policy: symlinked/junction roots
    are refused (never followed), symlinked/junction folders are pruned (shared
    walk helper also guards loops/bind aliases by directory identity), and link
    files are skipped via lstat (no islink-then-stat window). A Google Takeout
    trash folder is pruned (recorded in `trash_dirs`) unless
    `include_takeout_trash` is true. System/recycle/snapshot folders are always
    pruned and recorded in `system_dirs` (#646)."""
    for root in roots:
        root = os.path.abspath(root)
        refuse_symlink_root(root)
        if ml.is_in_photos_library(root):
            sys.exit(f"refusing to scan inside a Photos library: {root} "
                     "(export the originals first, see SKILL.md)")

        def skip(x, full):
            if x in SKIP_DIRS or x.startswith(".") or x.lower().endswith(".photoslibrary"):
                return True
            if ml.is_system_dir_name(x):
                if system_dirs is not None:
                    system_dirs.append({
                        "path": full, "name": x,
                        "files": ml.count_dir_files(full, ml.MEDIA_EXT)})
                return True
            if ml.is_takeout_trash_dir(full, root):
                if trash_dirs is not None:
                    trash_dirs.append({
                        "path": full, "name": x,
                        "files": ml.count_takeout_trash_files(full, ml.MEDIA_EXT)})
                return not include_takeout_trash
            return False

        for d, dirs, files in ml.walk_dirs(root, skip_dir=skip):
            for f in sorted(files):
                if f.startswith(".") or f.startswith("._"):
                    continue
                p = os.path.join(d, f)
                try:
                    st = os.lstat(p)
                except OSError:
                    continue
                if ml.link_kind(st):
                    continue
                yield root, p


SENSITIVE_DIR = "_sensivel"
QUARANTINE_DIR = "_quarentena"


def in_dir(p, name):
    # PATH-P11: realpath + NFC + casefold (a `_SENSIVEL` / `_QUARENTENA`
    # folder spelled with different case, NFD bytes or through a symlink is
    # still honoured). Fail-closed on case-sensitive volumes.
    want = ml.nfc(name).casefold()
    return any(ml.nfc(c).casefold() == want
               for c in os.path.dirname(os.path.realpath(p)).split(os.sep))


def is_sensitive(p):
    return in_dir(p, SENSITIVE_DIR)


def ext_of(p):
    return os.path.splitext(p)[1].lower().lstrip(".")


# ---- grouping: one unit = one capture (references/grouping.md) ----------------------
# The unit builder lives in medialib (shared copy) so media-sensitive follows the same
# rules (S08): ml.collect / ml.build_units / ml.unit_files.
# (Windows Cloud Files placeholder attributes now live in shared/medialib.py,
# #227, so every scan shares one gate.)
# O04: names that look like Apple Photos exports. Camera dumps reuse IMG_/VID_
# too, so this is only a heuristic for the missing-XMP WARNING (counts, no names).
APPLE_EXPORT_RE = re.compile(r"^(img_[eo]?\d+|vid_\d+)$", re.I)


def partition_by_freshness(groups, fresh_set):
    """Split units into (waiting, ready): a unit waits when ANY of its files is still
    fresh (syncing/extracting). One set intersection per unit, the split itself on ids
    in a set - never a second scan per unit. Paths are normalised with abspath on
    both sides, like the caller sets are."""
    waiting = [g for g in groups
               if fresh_set & {os.path.abspath(p) for p in ml.unit_files(g)}]
    waiting_ids = {id(g) for g in waiting}
    return waiting, [g for g in groups if id(g) not in waiting_ids]


def review_csv_rows(planned, review):
    """review.csv rows: every review unit plus any other unit carrying a non-invented
    flag. Membership on ids in a set - never `g in review` (quadratic dict equality)."""
    review_ids = {id(g) for g in review}
    extra = [g for g in planned if id(g) not in review_ids
             and [f for f in g["date"]["flags"] if f != ml.WA_INVENTED_FLAG]]
    return review + extra


def load_overrides(path):
    out = {}
    if not path:
        return out
    with open(path, newline="", encoding="utf-8") as f:
        for row in csv.DictReader(f):
            p = os.path.abspath(row.get("path", ""))
            val = (row.get("approved_datetime") or row.get("datetime") or "").strip()
            if p and val:
                r = ml.parse_dt(val.replace("T", " ") if len(val) > 10 else val + " 00:00:00")
                if r:
                    out[p] = r[0]
    return out


def name_counter(path):
    """Numeric counter in the original name: IMG_1234 -> 1234, WA0007 -> 7, PXL ms."""
    stem = os.path.splitext(ml.strip_nsfw_marker(os.path.basename(path)))[0]
    fn = ml.date_from_filename(path)
    if fn and fn[4]:
        return int(fn[4])
    m = re.search(r"(\d+)(?!.*\d)", stem)
    return int(m.group(1)) if m and len(m.group(1)) <= 6 else 0


def order_key(g):
    sub = str(g["date"]["subsec"] or "")
    if not sub:
        fn = ml.date_from_filename(g["main"])
        if fn and fn[4] and fn[1]:  # PXL_..._005706479 -> milliseconds
            sub = fn[4]
    return (sub.ljust(6, "0"), str(g["burst"]), float(g["runtime"] or 0), name_counter(g["main"]),
            ml.strip_nsfw_marker(os.path.basename(g["main"])).lower(), hashlib.sha1(g["main"].encode()).hexdigest())


def existing_index(dest_dir, sources=frozenset()):
    """Names already in a destination folder: base -> max sequence (0 = bare name).
    Files that are themselves being organised in this run do not count."""
    idx = {}
    if not os.path.isdir(dest_dir):
        return idx
    for f in os.listdir(dest_dir):
        if os.path.join(dest_dir, f).lower() in sources:
            continue
        m = re.match(r"^(\d{4}-\d{2}-\d{2}_\d{6})(?:_(\d{4}))?\.", f)
        if m:
            b = m.group(1).lower()
            idx[b] = max(idx.get(b, -1), int(m.group(2) or 0))
    return idx


def edited_original_guess(g, planned, dir_key):
    """best_guess for an undated edited copy: the original's date, suggestion only.

    The original may stand in the same folder or in a sibling Takeout part; the
    guess is a suggestion for review.csv (never a datetime): (datetime, source)
    when every dated candidate agrees, else None."""
    if g["date"]["datetime"] or not ml.edited_of(g["main"]):
        return None
    core = ml.edited_of(g["main"])[0]
    main_video = ext_of(g["main"]) in ml.VIDEO_EXT
    gkey = dir_key.get(g["dir"])
    got = set()
    for h in planned:
        if h is g:
            continue
        if h["dir"] != g["dir"] and (gkey is None or dir_key.get(h["dir"]) != gkey):
            continue
        hit = [p for p in h["members"] if p not in h["edited"]
               and ml.base_stem(p) == core and (ext_of(p) in ml.VIDEO_EXT) == main_video]
        if hit and h["date"]["datetime"]:
            got.add(h["date"]["datetime"])
    if len(got) == 1:
        return next(iter(got)), "original of edited copy (suggestion)"
    return None


def out_inside_src(src_abs, out_abs):
    """True when the plan folder is inside a source folder (realpath + NFC +
    casefold: a source spelled with different case, NFD bytes or through a
    symlink still refuses an --out under it; fail-closed).
    Native Windows: paths on different drives can never contain each other,
    so False (path_inside compares lexically and never raises for that)."""
    try:
        return ml.path_inside(out_abs, src_abs)
    except (ValueError, OSError):
        return False


def _iso_local(ts):
    """Local-time ISO timestamp (with offset) for plan/skipped_recent files."""
    return dt.datetime.fromtimestamp(ts).astimezone().isoformat(timespec="seconds")


def _fmt_local(ts):
    """Local wall-clock time for the human summary line."""
    return dt.datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M:%S")


def _wait_text(seconds):
    """Remaining wait for the summary WARNING (ceil so '1 s' never reads 0)."""
    secs = max(0, int(seconds + 0.999))
    if secs <= 0:
        return "window elapsed - re-run scan"
    if secs < 60:
        return "%d s left" % secs
    return "%d min left" % ((secs + 59) // 60)


def build_reset_clusters(planned, meta):
    """#668: group GoPro clock-reset suspects into reset-session clusters.

    A suspect unit has every date candidate rejected as a camera clock reset
    and a GoPro marker (Make/handler/firmware tag or GOPR*/GH*/GX*/GS* name).
    Clips are ordered by the rejected camera clock (differences are right even
    when the clock is wrong) and consecutive clips within GOPRO_CLUSTER_GAP_S
    form one cluster: one decision dates the whole cluster. Returns a list of
    deterministic dicts (C1..Cn) or [].
    """
    clips = []
    for g in planned:
        if g["date"].get("datetime"):
            continue  # a valid date won (e.g. GPS): not a suspect
        m = meta.get(os.path.abspath(g["main"]), {})
        if not ml.is_gopro(m, g["main"]):
            continue
        rejected = [c for c in g["date"].get("candidates", [])
                    if c.get("rejected") == "camera clock reset default date"]
        if not rejected:
            continue
        raw = rejected[0].get("datetime")
        if isinstance(raw, dt.datetime):
            clock = raw
        else:
            try:
                clock = dt.datetime.fromisoformat(str(raw))
            except ValueError:
                continue
        model = str(ml.tag(m, "Model") or "")
        clips.append({"path": os.path.abspath(g["main"]), "clock": clock,
                      "members": [os.path.abspath(x) for x in ml.unit_files(g)],
                      "model": model,
                      "default_date": clock.strftime("%Y-%m-%d")})
    if not clips:
        return []
    clips.sort(key=lambda c: (c["clock"], c["path"]))
    groups = [[clips[0]]]
    for c in clips[1:]:
        prev = groups[-1][-1]
        gap = (c["clock"] - prev["clock"]).total_seconds()
        same_reset = (c["clock"].year == prev["clock"].year
                      and c["model"] == prev["model"])
        if gap <= GOPRO_CLUSTER_GAP_S and same_reset:
            groups[-1].append(c)
        else:
            groups.append([c])
    out = []
    for i, grp in enumerate(groups, 1):
        out.append({
            "id": "C%d" % i,
            "reason": "gopro-clock-reset",
            "gopro": True,
            "model": grp[0]["model"],
            "default_date": "%04d-01-01" % grp[0]["clock"].year,
            "clock_start": grp[0]["clock"].isoformat(sep=" "),
            "clock_end": grp[-1]["clock"].isoformat(sep=" "),
            "span_seconds": int((grp[-1]["clock"] - grp[0]["clock"]).total_seconds()),
            "files": [c["path"] for c in grp],
            "clips": [{"path": c["path"], "clock": c["clock"].isoformat(sep=" "),
                       "members": c["members"]} for c in grp],
        })
    return out


def split_title_collisions(planned, meta, roots):
    """#676: units sharing one Takeout `title` with different (or missing) EXIF dates.

    A Takeout `title` is a display/file name, not a capture id: unrelated photos
    can share it. Such a collision must never merge units or let one unit
    inherit the other's date. Files whose own EXIF DateTimeOriginal (+offset)
    and own JSON agree keep their per-file evidence; colliding units stay
    separate and carry an informational flag (listed in review.csv). A unit
    without EXIF in a shared-title group is included too (its JSON must not
    date it from the shared title). Returns the list of collision groups (each
    a list of units) so the summary counts collisions, not files.
    """
    groups = defaultdict(list)
    for g in planned:
        tj = g.get("takeout")
        if not tj:
            continue
        title = ml.read_takeout_title(tj)
        if not title:
            continue
        m = meta.get(os.path.abspath(g["main"]), {})
        r = ml.parse_dt(ml.tag(m, "ExifIFD:DateTimeOriginal", "DateTimeOriginal"))
        when = r[0] if (r and not ml.is_bad_date(r[0])) else None
        scope = ml.album_key(g["dir"], roots)
        if scope is None:
            scope = os.path.normcase(os.path.abspath(g["dir"]))
        groups[(scope, ml.takeout_family_key(title))].append((g, when))
    collided = []
    for _key, xs in sorted(groups.items(), key=lambda kv: str(kv[0])):
        if len(xs) < 2:
            continue
        times = [t for _g, t in xs if t is not None]
        # Same EXIF instant on every member: no collision to split. A missing
        # EXIF date on any member keeps the group flagged (no evidence that it
        # is the same capture), and two different EXIF dates always do.
        if len(times) == len(xs) and max(times) - min(times) <= dt.timedelta(seconds=2):
            continue
        tile = ("%s by %d units with different EXIF dates - kept separate, "
                "per-file date kept" % (ml.TITLE_COLLISION_PREFIX, len(xs)))
        for g, _t in xs:
            if not any(str(f).startswith(ml.TITLE_COLLISION_PREFIX) for f in g["date"]["flags"]):
                g["date"]["flags"].append(tile)
        collided.append([g for g, _t in xs])
    return collided


def main():
    ml.fix_stdio()
    a = parse_args(sys.argv[1:])
    try:
        tz = ml.tzinfo(a["tz"])
    except (ValueError, RuntimeError) as exc:
        _usage(str(exc))
    dest = os.path.abspath(a["dest"])
    out = os.path.abspath(a["out"])
    ml.refuse_if_photos_library(*a["src"], out, what="scan root/--out")
    if a.get("cache"):
        ml.refuse_if_photos_library(a["cache"], what="--cache")
    for s in a["src"]:
        refuse_symlink_root(s)
    for s in a["src"]:
        if out_inside_src(os.path.abspath(s), out):
            sys.exit("--out must be outside the source folders")
    os.makedirs(out, exist_ok=True)

    # ---- incremental state (issue #205) --------------------------------------
    # The pointer never gates correctness: a journal miss is always resolved
    # (new paths even with old mtimes - Takeout extraction preserves old
    # dates, so the journal seen-set, not the mtime, decides "new"). --since
    # only forces re-resolution of journal hits with a member newer than the
    # cutoff; older hits stay reused. Full runs skip all of this entirely.
    incr_since_ns, incr_state, incr_path, incr_forced = None, None, None, set()
    if a["incremental"]:
        incr_path = ml.resolve_state_path(out, a["state_file"])
        if a["since"] is not None:
            try:
                incr_since_ns = ml.parse_since(a["since"])
            except ValueError as exc:
                _usage(str(exc))
        else:
            incr_state = ml.load_scan_state(incr_path, "media-organize")
            incr_since_ns = incr_state.get("since_ns") if incr_state else None
        if incr_since_ns is None:
            print("incremental: no prior state - resolving everything "
                  "(pointer saved for the next run)", file=sys.stderr)

    files, placeholders, fresh = [], [], []
    walked = []
    trash_dirs = []
    system_dirs = []
    now = dt.datetime.now().timestamp()
    sens_skipped = []
    excluded = []
    exclude_set = set()
    exclude_src = None
    if a["exclude_list"]:
        exclude_src = os.path.abspath(a["exclude_list"])
        if not os.path.isfile(exclude_src):
            sys.exit(f"--exclude-list not found: {a['exclude_list']}")
        exclude_set = ml.load_exclude_list(exclude_src)
    pipeline_src = None
    pipeline_set = set()
    if a["pipeline_written"]:
        pipeline_src = os.path.abspath(a["pipeline_written"])
        if not os.path.isfile(pipeline_src):
            sys.exit(f"--pipeline-written not found: {a['pipeline_written']}")
        pipeline_set = ml.load_exclude_list(pipeline_src)
    pipeline_exempt = set()
    for root, p in walk(a["src"], include_takeout_trash=a["include_takeout_trash"],
                        trash_dirs=trash_dirs, system_dirs=system_dirs):
        walked.append(p)
        if ml.is_excluded(p, exclude_set):
            excluded.append((root, p))
        if is_sensitive(p) and (in_dir(p, QUARANTINE_DIR) or not a["include_sensitive"]):
            sens_skipped.append((root, p))
            continue
        if is_placeholder(p):
            placeholders.append((root, p))
        elif a["min_age"] and now - os.stat(p).st_mtime < a["min_age"] * 60:
            if ml.is_excluded(p, pipeline_set):
                pipeline_exempt.add(os.path.abspath(p))
                files.append((root, p))
            else:
                fresh.append((root, p))
        else:
            files.append((root, p))
    progress("scan 1/6 walk", len(walked), len(walked))
    # metadata first: units are formed from capture evidence (references/grouping.md).
    # Reading a fresh file is harmless; the whole final unit waits if any file is fresh.
    # Nested/overlapping sources walk the same file twice: scan it once.
    seen, unique = set(), []
    for r, p in files + fresh:
        if os.path.abspath(p) not in seen:
            seen.add(os.path.abspath(p))
            unique.append((r, p))
    fresh_set0 = {os.path.abspath(p) for _, p in fresh}
    files = [rp for rp in unique if os.path.abspath(rp[1]) not in fresh_set0]
    fresh = [rp for rp in unique if os.path.abspath(rp[1]) in fresh_set0]
    roots = [os.path.abspath(s) for s in a["src"]]
    # Placeholders join the grouping but are never read (reading one would download
    # it): a unit holding one waits as a whole (X03).
    dirs, others = ml.collect(files + fresh)
    ph_set = {os.path.abspath(p) for _, p in placeholders}
    for root, p in placeholders:
        info = dirs.setdefault(os.path.dirname(p), {"media": [], "side": {}})
        if ext_of(p) in ml.MEDIA_EXT:
            info["media"].append((root, p))
        elif ext_of(p) in ml.SIDECAR_EXT:
            info["side"].setdefault(os.path.basename(p), (root, p))
    paths = [p for info in dirs.values() for _, p in info["media"]
             if os.path.abspath(p) not in ph_set] + \
            [p for info in dirs.values() for _, p in info["side"].values()
             if ext_of(p) == "xmp" and os.path.abspath(p) not in ph_set]
    cache = ml.SharedCache(a["cache"]) if a["cache"] else None
    print(f"reading metadata of {len(paths)} files with exiftool ...", file=sys.stderr)
    # exiftool runs one chunk at a time (same 500 as medialib.exiftool_json):
    # chunk here so every chunk boundary is a progress line; merging the
    # per-chunk dicts in order gives the same mapping as a single call.
    meta = {}
    progress("scan 2/6 exiftool", 0, len(paths))
    for _c0 in range(0, len(paths), 500):
        with _Heartbeat("scan 2/6 exiftool", len(paths)):
            meta.update(ml.exiftool_json_cached(cache, paths[_c0:_c0 + 500],
                                                extra=ml.EXIF_TAGS + ["-Label"],
                                                min_age_s=a["min_age"] * 60))
        progress("scan 2/6 exiftool", min(_c0 + 500, len(paths)), len(paths))
    if cache is not None:
        print("metadata cache: %d hits, %d misses (%s)" % (cache.hits(), cache.misses(), a["cache"]),
              file=sys.stderr)
    progress("scan 3/6 units", 0, len(paths))
    groups, side_others, xstats = ml.build_units(dirs, meta, tz, no_read=ph_set, roots=roots)
    progress("scan 3/6 units", len(paths), len(paths))
    # #595: verify every Takeout JSON pairing (camera date vs photoTakenTime;
    # same-folder same-base-name sibling re-pairing; per-family agreement rate
    # for files without a camera date). An untrusted JSON is detached from its
    # unit and reported as ignored, never used for date/GPS/people.
    folder_jsons = {d: [p for n, (_r, p) in info["side"].items()
                        if n.lower().endswith(".json")] for d, info in dirs.items()}
    tstats = ml.verify_takeout_pairings(groups, meta, folder_jsons, organize=True)
    if tstats["claimed"] or tstats["dropped"]:
        drop_abs = {os.path.abspath(x["path"]) for x in tstats["dropped"]}
        claim_abs = {os.path.abspath(x) for x in tstats["claimed"]}
        side_others = [o for o in side_others
                       if os.path.abspath(o[1]) not in drop_abs
                       and os.path.abspath(o[1]) not in claim_abs]
        root_by_abs = {os.path.abspath(p): r for r, p in files + fresh + placeholders}
        for x in tstats["dropped"]:
            side_others.append((root_by_abs.get(os.path.abspath(x["path"]), x.get("root")),
                                x["path"], x["reason"]))
    others += side_others
    # G5: a listed file holds back its WHOLE capture unit (Live partner, XMP/AAE
    # sidecars, edited variants, Takeout jsons) - same rule as min-age and
    # placeholders, never just the listed file. Standalone holdback (no
    # dependency on ml.unit_skip_reason()): it runs on the grouped units before
    # the freshness/placeholder split below. Listed files that formed no unit
    # (not media, orphan sidecars) are still reported with the reason.
    excl_paths = {os.path.abspath(p) for _, p in excluded}
    held = [g for g in groups
            if excl_paths & {os.path.abspath(p) for p in ml.unit_files(g)}]
    groups = [g for g in groups
              if not (excl_paths & {os.path.abspath(p) for p in ml.unit_files(g)})]
    held_files = {os.path.abspath(p) for g in held for p in ml.unit_files(g)}
    root_of = {os.path.abspath(p): r for r, p in files + fresh + placeholders}
    if held_files:
        others = [o for o in others if os.path.abspath(o[1]) not in held_files]
        placeholders = [(r, p) for r, p in placeholders
                        if os.path.abspath(p) not in held_files]
        fresh = [(r, p) for r, p in fresh if os.path.abspath(p) not in held_files]
        sens_skipped = [(r, p) for r, p in sens_skipped
                        if os.path.abspath(p) not in held_files]
        for g in held:
            for p in ml.unit_files(g):
                others.append((root_of.get(os.path.abspath(p), g["root"]), p,
                               ml.EXCLUDE_LIST_REASON))
    leftover = [(r, p) for r, p in excluded
                if os.path.abspath(p) not in held_files]
    if leftover:
        skip = {os.path.abspath(p) for _, p in leftover}
        others = [o for o in others if os.path.abspath(o[1]) not in skip]
        placeholders = [(r, p) for r, p in placeholders
                        if os.path.abspath(p) not in skip]
        fresh = [(r, p) for r, p in fresh if os.path.abspath(p) not in skip]
        sens_skipped = [(r, p) for r, p in sens_skipped
                        if os.path.abspath(p) not in skip]
        others += [(r, p, ml.EXCLUDE_LIST_REASON) for r, p in leftover]
    unmatched = ml.find_unmatched_excludes(exclude_src, walked) if exclude_src else []
    fresh_set = {os.path.abspath(p) for _, p in fresh}
    # O08: placeholders hold first (a unit with both waits as a placeholder),
    # then fresh files - both splits through partition_by_freshness, in order.
    waiting_ph, _rest = partition_by_freshness(groups, ph_set)
    waiting_fresh, groups = partition_by_freshness(_rest, fresh_set)
    covered = {os.path.abspath(p) for g in waiting_fresh + waiting_ph for p in ml.unit_files(g)}
    others = [o for o in others if os.path.abspath(o[1]) not in covered]
    # a placeholder sidecar no unit claimed is still a placeholder, not just an orphan
    others = [(r, p, ml.unit_skip_reason([p])) if os.path.abspath(p) in ph_set else (r, p, rr)
              for r, p, rr in others]
    root_of = {os.path.abspath(p): r for r, p in files + fresh + placeholders}
    wait_files = list(dict.fromkeys([p for g in waiting_fresh for p in ml.unit_files(g)]
                                    + [p for _, p in fresh if os.path.abspath(p) not in covered]))
    fresh = [(root_of[p], p) for p in wait_files]
    ph_seen, ph_wait = set(), []
    for g in waiting_ph:
        for p in ml.unit_files(g):
            if os.path.abspath(p) not in ph_seen:
                ph_seen.add(os.path.abspath(p))
                ph_wait.append((root_of.get(os.path.abspath(p), g["root"]), p,
                                ml.unit_skip_reason(ml.unit_files(g))))
    for r, p in placeholders:
        if os.path.abspath(p) not in ph_seen and os.path.abspath(p) not in covered:
            ph_seen.add(os.path.abspath(p))
            ph_wait.append((r, p, ml.unit_skip_reason([p])))
    others += [(r, p, f"inside {SENSITIVE_DIR}/ - skipped (use --include-sensitive to organise it "
                      "into DEST/_sensivel/; _quarentena/ is never touched)")
               for r, p in sens_skipped]
    others += [(r, p, reason) for r, p, reason in ph_wait]
    others += [(r, p, f"modified less than {a['min_age']:g} min ago (or part of a group that "
                      "is) - still syncing/extracting? re-run later") for r, p in fresh]
    overrides = load_overrides(a["overrides"])
    for g in groups:  # marker on ANY member of the unit marks the whole unit
        g["nsfw"] = any(ml.has_nsfw_marker(x) for x in ml.unit_files(g))
        g["sensitive"] = is_sensitive(g["main"])

    # O23 (issue #138): a filename date repeated in bulk (mass forwarding, e.g.
    # 2025-05-11 in thousands of Takeout-renamed files) loses weight as
    # tie-breaker - detected by counting date-only filename dates in this batch.
    from collections import Counter as _Counter
    _fn_counts = _Counter()
    for g in groups:
        try:
            _fn = ml.date_from_filename(g["main"])
        except Exception:
            _fn = None
        if _fn and not _fn[1]:
            _fn_counts[_fn[0].date().isoformat()] += 1
    filename_date_counts = dict(_fn_counts)

    planned = []
    progress("scan 4/6 dates", 0, len(groups))
    if a["incremental"] and incr_since_ns is not None:
        # --since: re-resolve journal hits touched after the cutoff (bounded
        # rescan, e.g. after a fix); older hits stay reused, misses resolve.
        for g in groups:
            if any(ml.changed_since(p, incr_since_ns) for p in ml.unit_files(g)):
                incr_forced.add(id(g))
        if incr_forced:
            print("incremental: --since re-resolves %d/%d unit(s)" % (len(incr_forced), len(groups)),
                  file=sys.stderr)
    # X-RESUME (#147): journal each resolved unit (append+fsync) so an
    # interrupted run resumes where it stopped. Entries are reused only when
    # the unit's files are unchanged AND the header params still match.
    jpath = os.path.join(out, JOURNAL_NAME)
    jheader, jprev, jentries, jfh = None, {}, [], None
    resumed = 0
    try:
        _fail_after = int(os.environ.get(_FAIL_AFTER_ENV, "0") or 0)
    except ValueError:
        _fail_after = 0
    if not a["no_resume"]:
        jheader = _journal_header(a, filename_date_counts)
        jprev, jfresh, jnote = _load_journal(jpath, jheader)
        if jnote:
            print(jnote, file=sys.stderr)
    else:
        jheader = _journal_header(a, filename_date_counts)
        jprev, jfresh = {}, True
    try:
        jfh = open(jpath, "a" if not jfresh else "w", encoding="utf-8")
        if jfresh:
            _append_journal(jfh, jheader)
    except OSError as exc:
        print("resume: journal unavailable (%s) - continuing without it" % exc,
              file=sys.stderr)
        jfh, jprev = None, {}
    _interrupted = False
    try:
        for _di, g in enumerate(groups, 1):
            key = os.path.abspath(g["main"])
            fp = _stat_fp(ml.unit_files(g))
            old = jprev.get(key)
            if old is not None and old["fp"] == fp and id(g) not in incr_forced:
                g["date"], g["burst"], g["runtime"] = \
                    _thaw(old["date"]), old.get("burst", ""), old.get("runtime", 0)
                resumed += 1
            else:
                m = meta.get(os.path.abspath(g["main"]), {})
                xmps = [s for s in g["sidecars"] if s.lower().endswith(".xmp")]
                xmp = next((s for s in xmps if g["owner"][s] == g["main"]), None) or \
                    next((s for s in xmps if g["owner"][s] in g["members"]), None)
                smeta = meta.get(os.path.abspath(xmp), {}) if xmp else {}
                tko = ml.read_takeout_time(g["takeout"]) if g["takeout"] else None
                info = ml.resolve_date(g["main"], m, smeta, tko, tz, a["video_utc"],
                                       filename_date_counts=filename_date_counts)
                if g.get("takeout_flags"):
                    for f in g["takeout_flags"]:
                        if f not in info["flags"]:
                            info["flags"].append(f)
                    if info["status"] == "ok":
                        info["status"] = "low-confidence"
                if os.path.abspath(g["main"]) in overrides:
                    info.update({"datetime": overrides[os.path.abspath(g["main"])], "subsec": "",
                                 "source": "user override", "confidence": "high", "status": "ok"})
                g["date"] = info
                g["burst"] = ml.tag(m, "BurstUUID") or ""
                g["runtime"] = ml.tag(m, "RunTimeValue") or 0
                if jfh is not None:
                    _append_journal(jfh, {"type": "unit", "main": key, "fp": fp,
                                          "date": _freeze(g["date"]),
                                          "burst": g["burst"], "runtime": g["runtime"]})
            jentries.append({"type": "unit", "main": key, "fp": fp,
                             "date": _freeze(g["date"]),
                             "burst": g["burst"], "runtime": g["runtime"]})
            planned.append(g)
            progress("scan 4/6 dates", _di, len(groups))
            if _fail_after and len(planned) >= _fail_after:
                raise KeyboardInterrupt("test hook %s=%d" % (_FAIL_AFTER_ENV, _fail_after))
    except KeyboardInterrupt:
        _interrupted = True
    finally:
        if jfh is not None:
            try:
                jfh.close()
            except OSError:
                pass
    if _interrupted:
        print("interrupted at %d/%d units: progress kept in %s - "
              "re-run the same command to resume" % (len(planned), len(groups), JOURNAL_NAME),
              file=sys.stderr)
        sys.exit(130)
    if jprev and resumed:
        print("resume: %d/%d units reused from %s" % (resumed, len(groups), JOURNAL_NAME),
              file=sys.stderr)
    if jheader is not None:
        try:
            _rewrite_journal(jpath, jheader, jentries)
        except OSError as exc:
            print("resume: cannot compact %s (%s) - resuming still works" % (JOURNAL_NAME, exc),
                  file=sys.stderr)

    title_split = split_title_collisions(planned, meta, roots)

    # ---- names -----------------------------------------------------------------
    buckets = defaultdict(list)
    review = []
    progress("scan 5/6 names", 0, len(planned))
    for _ni, g in enumerate(planned, 1):
        d = g["date"]
        date_only_ok = a["date_only"] and d["status"] == "low-confidence" and d["datetime"] \
            and not any(f.startswith(("conflict", "uncorroborated")) for f in d["flags"])
        if (d["status"] == "ok" or date_only_ok) and d["datetime"]:
            sroot = os.path.join(dest, SENSITIVE_DIR) if g["sensitive"] else dest
            if a["layout"] == "year":
                folder = os.path.join(sroot, d["datetime"].strftime("%Y"))
            else:
                rel = os.path.relpath(g["dir"], g["root"])
                parts = [x for x in rel.split(os.sep) if x != "."]
                # PATH-P11: already segregated in the source (any case/NFD spelling).
                sens_idx = next((i for i, x in enumerate(parts)
                                 if ml.nfc(x).casefold() == ml.nfc(SENSITIVE_DIR).casefold()), None)
                if g["sensitive"] and sens_idx is not None:
                    parts = parts[sens_idx + 1:]
                folder = os.path.join(sroot, *parts)
            base = d["datetime"].strftime("%Y-%m-%d_%H%M%S")
            buckets[(folder, base.lower())].append(g)
            g["folder"], g["base"] = folder, base
        else:
            g["folder"], g["base"] = os.path.join(
                dest, SENSITIVE_DIR if g["sensitive"] else "", "_revisar"), None
            review.append(g)
        progress("scan 5/6 names", _ni, len(planned))

    ex_cache = {}
    src_set = frozenset(p.lower() for _, p in files)
    for (folder, base_l), gs in buckets.items():
        if folder not in ex_cache:
            ex_cache[folder] = existing_index(folder, src_set)
        existing = ex_cache[folder].get(base_l)  # None / 0 (bare) / n
        gs.sort(key=order_key)
        invented = any(g["date"].get("wa_invented_time") for g in gs)
        if existing is None and len(gs) == 1 and not invented:  # invented: always _NNNN
            gs[0]["final"] = gs[0]["base"]
            continue
        start = 1 if existing is None else max(existing, 1) + 1
        for i, g in enumerate(gs):
            g["final"] = f"{g['base']}_{start + i:04d}"

    # ---- operations -------------------------------------------------------------
    ops, taken = [], set()

    def occupied(t, src):
        if not os.path.lexists(t):
            return False
        try:  # the file itself (in-place run, maybe only the case changes)
            return not os.path.samefile(t, src)
        except OSError:
            return True

    def target(folder, name, src=""):
        t = os.path.join(folder, name)
        key = t.lower()
        n = 1
        while key in taken or occupied(t, src):
            stem, e = os.path.splitext(name)
            if ml.has_nsfw_marker(name) and e.lower() != ".nsfw" and ".nsfw." in name.lower():
                i = name.lower().index(".nsfw.")
                stem, e = name[:i], name[i:]  # keep the marker intact: x (1).nsfw.jpg
            t = os.path.join(folder, f"{stem} ({n}){e}")
            key = t.lower()
            n += 1
        taken.add(key)
        return t

    progress("scan 6/6 write", 0, len(planned))
    persist_dir = os.path.join(out, "persist_xmp")
    persisted_offsets = 0
    for _wi, g in enumerate(planned, 1):
        mk = ml.NSFW_MARKER if g["nsfw"] else ""
        edited = set(g["edited"])

        def prefix(p, g=g, edited=edited):  # each file is named after its OWN role in the unit
            return g["final"] + ("_edit" if p in edited else "")
        for p in g["members"] + g["edited"]:
            e = ext_of(p)
            name = f"{prefix(p)}{mk}.{e}" if g.get("final") else os.path.basename(p)
            ops.append({"group": g["main"], "role": "edited" if p in edited else
                        ("main" if p == g["main"] else "pair"),
                        "src": p, "dst": target(g["folder"], name, p)})
        for s in g["sidecars"]:
            if g.get("final"):
                owner = g["owner"][s]
                b = ml.strip_nsfw_marker(os.path.basename(s))
                stem = os.path.splitext(ml.strip_nsfw_marker(os.path.basename(owner)))[0]
                rest = b[len(stem):] if b.lower().startswith(stem.lower() + ".") \
                    else os.path.splitext(b)[1]  # IMG_O1234.AAE -> .aae
                rest = rest.lower() if rest.count(".") == 1 else \
                    "." + ".".join(x.lower() for x in rest.split(".")[1:])
                name = prefix(owner) + mk + rest
            else:
                name = os.path.basename(s)
            ops.append({"group": g["main"], "role": "sidecar", "src": s,
                        "dst": target(g["folder"], name, s)})
        for p, tj in g["takeouts"].items():  # each json keeps ITS file's extension
            name = f"{prefix(p)}{mk}.{ext_of(p)}.json" if g.get("final") else os.path.basename(tj)
            ops.append({"group": g["main"], "role": "takeout-json", "src": tj,
                        "dst": target(g["folder"], name, tj)})
        # #668: persist a user-approved override date as an XMP sidecar beside
        # the organised copy (no existing XMP sidecar), so a later rescan of
        # DEST reads the corrected date instead of reverting to the camera
        # reset default. The sidecar source lives in PLAN_DIR (never touches
        # SRC); apply journals/copies/undo-drops it like any other sidecar.
        if (g.get("final") and g["date"].get("datetime")
                and g["date"].get("source") == "user override"
                and not any(str(sc).lower().endswith(".xmp") for sc in g["sidecars"])):
            os.makedirs(persist_dir, exist_ok=True)
            tag = hashlib.sha1(os.path.abspath(g["main"]).encode("utf-8")).hexdigest()[:12]
            xsrc = os.path.join(persist_dir, "override-%s.xmp" % tag)
            when = g["date"]["datetime"].strftime("%Y-%m-%dT%H:%M:%S")
            with open(xsrc, "w", encoding="utf-8") as fh:
                fh.write('<x:xmpmeta xmlns:x="adobe:ns:meta/">'
                         '<rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">'
                         '<rdf:Description rdf:about="" '
                         'xmlns:xmp="http://ns.adobe.com/xap/1.0/" '
                         'xmlns:photoshop="http://ns.adobe.com/photoshop/1.0/" '
                         'xmp:Label="%s" xmp:CreateDate="%s" photoshop:DateCreated="%s"/>'
                         '</rdf:RDF></x:xmpmeta>'
                         % (ml.SIDECAR_OVERRIDE_LABEL, when, when))
            xdst = target(g["folder"], prefix(g["main"]) + mk + ".xmp", xsrc)
            ops.append({"group": g["main"], "role": "xmp-persist",
                        "src": os.path.abspath(xsrc), "dst": xdst})
            persisted_offsets += 1
        progress("scan 6/6 write", _wi, len(planned))
    noop = [op["src"] for op in ops if op["src"] == op["dst"]]
    ops = [op for op in ops if op["src"] != op["dst"]]
    for op in ops:
        st = os.stat(op["src"])
        op["size"], op["mtime"] = st.st_size, st.st_mtime

    clusters = build_reset_clusters(planned, meta)
    gi = {g["main"]: g for g in planned}
    incr_info = None
    if a["incremental"]:
        # Complete outputs, like a full run: only new/modified units were
        # resolved at full cost, the rest came from the journal/cache.
        incr_info = {"mode": "incremental", "since": a["since"],
                     "since_ns": incr_since_ns,
                     "reused": resumed, "processed": len(groups) - resumed,
                     "forced": len(incr_forced), "state_file": incr_path}
    # #593: files skipped by --min-age are listed in the plan folder with the
    # exact time they become eligible, and the summary warns with the wait left.
    min_age_s = a["min_age"] * 60.0
    recent_entries = []
    recent_wait_ts = None
    for _r, p in fresh:
        try:
            m = os.stat(p).st_mtime
        except OSError:
            m = now
        wait_ts = m + min_age_s
        recent_entries.append({"path": os.path.abspath(p),
                               "mtime": _iso_local(m),
                               "wait_until": _iso_local(wait_ts)})
        if recent_wait_ts is None or wait_ts > recent_wait_ts:
            recent_wait_ts = wait_ts
    recent_entries.sort(key=lambda e: e["path"])
    plan = {"schema": 1, "tool": "media-organize",
            "created": dt.datetime.now().isoformat(timespec="seconds"), "dest": dest,
            "sources": [os.path.abspath(s) for s in a["src"]], "tz": a["tz"],
            "video_utc": a["video_utc"], "operations": ops,
            "exclude_list": exclude_src,
            "exclude_list_unmatched": len(unmatched),
            "min_age": a["min_age"],
            "skipped_recent": recent_entries,
            "groups": [{"main": g["main"], "members": g["members"], "sidecars": g["sidecars"],
                        "edited": g["edited"], "takeout": g["takeout"],
                        "takeouts": g["takeouts"], "final": g.get("final"),
                        "takeout_verdict": g.get("takeout_verdict"),
                        "nsfw": g["nsfw"], "sensitive": g["sensitive"],
                        "date": {**g["date"], "datetime": g["date"]["datetime"].isoformat(sep=" ")
                                 if g["date"]["datetime"] else None}} for g in planned],
            "ignored": [{"path": p, "reason": r} for _, p, r in others]}
    if clusters:
        plan["clusters"] = clusters
    if tstats["json_total"] or tstats["repaired"] or tstats["untrusted"]:
        plan["takeout_verification"] = {k: tstats[k] for k in
                                        ("verified", "repaired", "untrusted",
                                         "unclaimed_json", "judged", "agreed")}
    if pipeline_src:
        plan["pipeline_written"] = {"source": pipeline_src,
                                    "exempted": len(pipeline_exempt)}
    trash_info = ml.takeout_trash_info(trash_dirs, a["include_takeout_trash"])
    if trash_info["folders"]:
        plan["takeout_trash"] = trash_info
    system_info = ml.system_dir_info(system_dirs)
    if system_info["folders"]:
        plan["system_dirs"] = system_info
    if incr_info is not None:
        plan["incremental"] = incr_info
    with open(os.path.join(out, "plan.json"), "w", encoding="utf-8") as f:
        json.dump(plan, f, indent=1, ensure_ascii=False)
    if clusters:
        with open(os.path.join(out, "clusters.csv"), "w", newline="",
                  encoding="utf-8") as f:
            w = csv.writer(f)
            w.writerow(["cluster_id", "path", "clock_datetime", "model",
                        "clip_clock_date"])
            for c in clusters:
                for cl in c["clips"]:
                    w.writerow([c["id"], cl["path"], cl["clock"], c["model"],
                                cl["clock"][:10]])
    # #593: local list of the min-age holdbacks (paths stay in the plan folder;
    # summary.txt/stdout keep counts only, privacy P12). Always rewritten so a
    # re-scan after the window clears never leaves a stale list behind.
    with open(os.path.join(out, "skipped_recent.txt"), "w", newline="",
              encoding="utf-8") as f:
        w = csv.writer(f, delimiter="\t")
        w.writerow(["path", "mtime", "wait_until"])
        for e in recent_entries:
            w.writerow([e["path"], e["mtime"], e["wait_until"]])
    with open(os.path.join(out, "plan.csv"), "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["src", "dst", "role", "date", "source", "confidence", "status", "flags",
                    "invented_time"])
        for op in ops:
            d = gi[op["group"]]["date"]
            w.writerow([op["src"], op["dst"], op["role"],
                        d["datetime"].isoformat(sep=" ") if d["datetime"] else "", d["source"],
                        d["confidence"], d["status"], " | ".join(d["flags"]),
                        "yes" if d.get("wa_invented_time") else ""])
    dir_key = {d: ml.album_key(d, roots) for d in dirs}
    with open(os.path.join(out, "review.csv"), "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["path", "status", "best_guess", "best_source", "flags", "candidates",
                    "floor_year", "approved_datetime"])
        for g in review_csv_rows(planned, review):
            d = g["date"]
            cands = "; ".join(f"{c['source']}={c['datetime']}" + (f" [{c['rejected']}]"
                                                                   if c.get("rejected") else "")
                              for c in d["candidates"])
            # the resolver's best guess (WhatsApp day anchor, camera clock for ambiguous Takeout),
            # else the first candidate; an undated edited copy suggests its original's date
            first = next((c for c in d["candidates"]), None)
            guess = d["datetime"] or (first["datetime"] if first else "")
            gsrc = d["source"] if d["datetime"] else (first["source"] if first else "")
            if not guess:
                sug = edited_original_guess(g, planned, dir_key)
                if sug:
                    guess, gsrc = sug
            w.writerow([g["main"], d["status"], guess, gsrc, " | ".join(d["flags"]), cands,
                        d["floor_year"] or "", ""])

    takeout_dirs = {g["dir"] for g in planned if g["takeouts"]} | \
        {d for d in dirs if ml.album_key(d, roots) is not None}
    untrusted_mains = {os.path.abspath(g["main"]) for g in planned
                       if (g.get("takeout_verdict") or {}).get("status") == "untrusted"}
    no_json = [p for g in planned if g["dir"] in takeout_dirs
               for p in g["members"] if p not in g["takeouts"]
               and os.path.abspath(p) not in untrusted_mains]
    no_json_dirs = {os.path.dirname(p) for p in no_json}
    # every scanned file appears exactly once: an operation, a no-op in-place
    # rename, or `ignored` with a reason (references/grouping.md)
    seen = Counter(os.path.abspath(p) for p in
                   [op["src"] for op in ops if op.get("role") != "xmp-persist"]
                   + noop + [p for _, p, _ in others])
    scanned = Counter(os.path.abspath(p) for _, p in
                      files + fresh + placeholders + sens_skipped)
    dupes = sorted(p for p, n in seen.items() if n > 1)
    missing = sorted(set(scanned) - set(seen))
    extra = sorted(set(seen) - set(scanned))
    assert not dupes and not missing and not extra, \
        f"partition broken: dupes={dupes[:5]} missing={missing[:5]} extra={extra[:5]}"
    # ---- summary -------------------------------------------------------------------
    src_c = Counter(g["date"]["source"] or "-" for g in planned)
    st_c = Counter(g["date"]["status"] for g in planned)
    seq = sum(1 for g in planned if g.get("final") and re.search(r"_\d{4}$", g["final"]))
    years = Counter(os.path.basename(g["folder"]) for g in planned)
    if a["layout"] == "keep":
        # privacy (F2): keep-layout target folders mirror the user's source album/
        # folder names - summary.txt is pasted into PRs, so print a count only.
        tfolders_line = f"target folders: {len(years)} (see plan.csv)"
    else:
        tfolders_line = "target folders: " + ", ".join(f"{k}={v}" for k, v in sorted(years.items()))
    # the placeholder count is placeholders only: ph_wait also holds the settled
    # members of units that wait because of one placeholder (X03)
    n_ph = sum(1 for _r, p, _rr in ph_wait if os.path.abspath(p) in ph_set)
    lines = [f"files scanned: {len(files)}   groups (photo/video + sidecars): {len(planned)}",
             f"operations: {len(ops)}   ignored: {len(others)}",
             "status: " + ", ".join(f"{k}={v}" for k, v in st_c.most_common()),
             "date source: " + ", ".join(f"{k}={v}" for k, v in src_c.most_common())]
    n_kq = sum(1 for g in planned
               if any(str(f).startswith(ml.KEYS_QT_RESOLVED_PREFIX)
                      for f in g["date"].get("flags", [])))
    if n_kq:
        lines.append(f"date conflicts resolved: {n_kq} (keys vs quicktime)")
    if title_split:
        lines.append(f"title collisions split: {len(title_split)}")
    lines += [
             f"groups with sequence suffix (same second): {seq}",
             tfolders_line,
             f"review needed: {len(review)} (see review.csv)",
             f"skipped: {n_ph} cloud placeholder(s), {len(fresh)} still changing"]
    if recent_entries:
        lines.append(
            f"WARNING: {len(recent_entries)} file(s) skipped as still changing "
            f"(modified less than {a['min_age']:g} min ago) - wait until "
            f"{_fmt_local(recent_wait_ts)} ({_wait_text(recent_wait_ts - now)}) "
            "and re-run; list in skipped_recent.txt")
    if pipeline_exempt:
        lines.append(f"pipeline-written files exempt from --min-age: "
                     f"{len(pipeline_exempt)} (see plan.json pipeline_written)")
    n_excl = sum(1 for _, _, r in others if r == ml.EXCLUDE_LIST_REASON)
    if exclude_src:
        lines.append(f"excluded: {n_excl} file(s) via --exclude-list "
                     "(repair-first: fix with media-repair first)")
        if unmatched:
            lines.append(f"WARNING: {len(unmatched)} --exclude-list entrie(s) matched "
                         "nothing (see plan.json exclude_list_unmatched)")
    n_wa = sum(1 for g in planned if g["date"].get("wa_invented_time"))
    if n_wa:
        lines.append(f"WhatsApp invented time (flag {ml.WA_INVENTED_FLAG}): {n_wa} group(s) - only "
                     "the day is real, named YYYY-MM-DD_000000_NNNN by WA counter "
                     "(000000 is a placeholder, not a capture time); see plan.csv invented_time")
    n_nsfw = sum(1 for g in planned if g["nsfw"])
    if n_nsfw:
        lines.append(f"units carrying the .nsfw marker (kept in the new names): {n_nsfw}")
    if sens_skipped:
        lines.append(f"skipped: {len(sens_skipped)} file(s) inside {SENSITIVE_DIR}/ "
                     "(use --include-sensitive to organise them into DEST/_sensivel/; "
                     f"{QUARANTINE_DIR}/ is never touched)")
    elif a["include_sensitive"] and any(g["sensitive"] for g in planned):
        lines.append(f"sensitive units organised into DEST/{SENSITIVE_DIR}/: "
                     f"{sum(1 for g in planned if g['sensitive'])}")
    tt_line = ml.takeout_trash_line(trash_info)
    if tt_line:
        lines.append(tt_line)
    system_line = ml.system_dir_line(system_info)
    if system_line:
        lines.append(system_line)
    if no_json:
        # privacy: counts + category only - never a real filename (summary.txt and
        # stdout are pasted into PRs; the affected files are in plan.json/plan.csv).
        lines.append(f"WARNING: {len(no_json)} file(s) in Google Takeout folder(s) have no .json - "
                     "extract ALL Takeout zip parts beside each other (sibling `Takeout *` folders "
                     "under the same export root, e.g. `Takeout`, `Takeout 2` / `Takeout (1)`) "
                     "before organising "
                     f"({len(no_json_dirs)} folder(s) affected)")
    if xstats["xjson"] or xstats["xlive"] or xstats["xedit"]:
        lines.append("Takeout sibling parts matched by album path: "
                     f"{xstats['xjson']} json(s), {xstats['xlive']} Live partner(s), "
                     f"{xstats['xedit']} edited file(s) joined with the original")
    if xstats["xamb"]:
        lines.append(f"Takeout sibling parts ambiguous: {xstats['xamb']} file(s) with several "
                     "candidates left unmatched (counts only) - attach them by hand, "
                     "see plan.json \"ignored\"")
    if tstats["json_total"] or tstats["repaired"] or tstats["untrusted"]:
        lines.append(
            f"Takeout sidecar verification: {tstats['verified']} verified, "
            f"{tstats['repaired']} re-paired, {tstats['untrusted']} untrusted "
            "(ignored: no date/GPS/people taken from them), "
            f"{tstats['unclaimed_json']} unclaimed json(s)")
    nx_orphan = sum(1 for _, p, r in others if ext_of(p) in ("xmp", "aae")
                    and r.startswith("orphan sidecar"))
    nx_amb = sum(1 for _, p, r in others if ext_of(p) in ("xmp", "aae")
                 and r.startswith("ambiguous sidecar"))
    if nx_orphan + nx_amb:
        lines.append(f"WARNING: {nx_orphan + nx_amb} XMP/AAE sidecar(s) with no media file "
                     f"({nx_orphan} orphan, {nx_amb} ambiguous: naming several captures) - "
                     "attach them by hand, see plan.json \"ignored\"")
    # O04: Apple Photos exports without their XMP lose the adjusted date (sidecar
    # wins over EXIF). Names are only a heuristic (cameras reuse IMG_/VID_), so the
    # line carries a count, never file names. See references/apple-photos.md.
    n_apple_no_xmp = sum(1 for g in planned
                         if APPLE_EXPORT_RE.match(ml.base_stem(g["main"]))
                         and not any(s.lower().endswith(".xmp") for s in g["sidecars"]))
    if n_apple_no_xmp:
        lines.append(f"WARNING: {n_apple_no_xmp} file(s) look like Apple Photos exports "
                     "without an XMP sidecar - user-adjusted dates may be lost "
                     "(re-export with 'Export IPTC as XMP' or osxphotos with XMP sidecars; "
                     "see references/apple-photos.md)")
    if incr_info is not None:
        lines.append(f"incremental: {resumed} unit(s) reused from the journal, "
                     f"{len(groups) - resumed} resolved at full cost "
                     f"({len(incr_forced)} forced by --since); pointer saved to "
                     f"{os.path.basename(incr_path or ml.SCAN_STATE_NAME)}")
    if persisted_offsets:
        lines.append(f"override dates persisted as XMP sidecars: {persisted_offsets}")
    if clusters:
        lines.append(f"GoPro clock-reset clusters: {len(clusters)} "
                     f"({sum(len(c['clips']) for c in clusters)} clip(s) in _revisar; "
                     f"see clusters.csv)")
    open(os.path.join(out, "summary.txt"), "w", encoding="utf-8").write(
        "\n".join(lines) + "\n")
    if incr_info is not None:
        # State pointer for the next --incremental run: the newest mtime seen
        # (journal misses always resolve, so the pointer is an audit trail,
        # never a skip list). Counts only, never file names (privacy).
        max_ns = incr_since_ns or 0
        for p in walked:
            try:
                stamp = os.stat(p).st_mtime_ns
            except OSError:
                continue
            if stamp > max_ns:
                max_ns = stamp
        if max_ns <= 0:
            max_ns = time.time_ns()
        ml.save_scan_state(incr_path, "media-organize", roots, max_ns,
                           {"reused": resumed, "processed": len(groups) - resumed})
    if cache is not None:
        cache.prune(a["src"])
        cache.close()
    print("\n".join(lines))
    # privacy (F3): only summary.txt is safe to paste elsewhere - the plan path
    # itself is the user's local directory, so collapse $HOME to ~ on stdout.
    home = os.path.expanduser("~")
    out_shown = ("~" + out[len(home):]) if out.startswith(home + os.sep) else out
    print(f"\nplan written to {out_shown}/ (plan.json, plan.csv, review.csv, summary.txt, skipped_recent.txt)")


if __name__ == "__main__":
    main()
