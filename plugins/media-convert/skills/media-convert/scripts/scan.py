#!/usr/bin/env python3
"""Plan how to bring a video library to one playable standard. READ-ONLY (no encoding here).

Usage:
  python3 -I scan.py ROOT [ROOT ...] --out PLAN_DIR
        [--reference DIR]... [--min-age 10m] [--profile compat|hevc] [--recompress]
        [--crf N] [--preset slow|slower|veryslow] [--min-saving 0.10]
        [--output replace|beside] [--backup-dir NAME] [--deinterlace keep|bwdif]
        [--ac3 aac|copy] [--sdr-copy] [--drop-data-streams] [--extract-bitmap-subs]
        [--include-excluded] [--include-takeout-trash] [--exclude-list FILE] [--drop-hdr10plus] [--allow-lossy-from-master]
        [--hwaccel off|auto|nvenc|amf|qsv|vaapi|videotoolbox]
        [--ffmpeg PATH] [--ffprobe PATH] [--tz Area/City] [--progress on|off]
        [--jobs N]
        [--incremental] [--since AGE|DATE] [--state-file FILE]

ffmpeg/ffprobe: --ffmpeg/--ffprobe, else env MEDIA_CONVERT_FFMPEG / MEDIA_CONVERT_FFPROBE,
else `ffmpeg`/`ffprobe` on PATH.
--jobs N: probe N files in parallel (default 1 = serial). ffprobe/decode/hash are
external processes, so threads give a direct gain; outputs are byte-identical for
any N (units complete in walk order, --jobs stays out of the plan settings, so
resume works across N).
--min-age: plain number = minutes, or Ns/Nm/Nh/Nd. Default 10m.
--cache FILE: the shared content cache (default: the shared cache under the user cache
dir, medialib.default_cache_path(); pass "" to disable). File hashes and exiftool rows
are reused across scans - a second scan of an unchanged library re-hashes 0 files.
A young file or a cloud placeholder holds back its WHOLE capture unit (a video with
its same-stem stills and Takeout json): the unit is planned only when every member is
present and settled, so runs never split a capture in two.
--include-excluded: also descend into the default-excluded folders below.

Folders `_sensivel/`, `_duplicados/` and `media-convert-backup/` (any letter case,
at any depth) are quarantine/output areas of sibling skills and of a previous convert
run: scan skips them by default and records `include_excluded: false` in the plan
settings. Pass `--include-excluded` to scan them anyway. A folder named exactly
`media-repair-backup/` (media-repair replace backups) is always skipped, even with
`--include-excluded` (exact name; a `<stamp>__<name>` file in a normal folder stays
scanned). A Google Takeout trash folder (`Takeout/Google Fotos/Lixeira` or
`Google Photos/Trash`, localized) is skipped by default and counted in the
summary; `--include-takeout-trash` scans it (even with `--include-excluded`).
`--exclude-list FILE` holds back the listed files (one path per line, `#` comments
allowed; a CSV with a `path` column, e.g. consolidate's repair-list.csv, is
accepted directly; matching is NFC + case-insensitive) - e.g. files
media-repair flagged `repair-first`. They are recorded as
`never` items (rule N0) with the reason, so no probe, decode or plan touches them.
The whole relevant capture unit is held (P2): the video entry pulls its
listed stills in, so a bare listed still becomes N0 too (never probed,
decoded or planned) while the unlisted video itself is held out (no plan
item at all). Entries matching nothing are reported as
`exclude_list_unmatched`.

Writes only to PLAN_DIR: plan.json (deterministic: sorted keys, only `created` varies),
report.csv, review.csv, report.html (class counts, per-file reason, planned losses, estimated work,
a quality section with the D4 thresholds, and a per-item quality column: `n/a` for
never-touch classes, `pending` for convertible items at scan time, the final item status
after apply), summary.txt - plus the shared content cache
(see --cache above: a sqlite file of file paths with sizes, SHA-256 hashes and
exiftool rows, i.e. dates and GPS when the file has them; no media bytes).
Pass --cache "" to disable it. The decision table lives in convlib.py
(SPEC section 1, first match wins); every item carries its rule id and a reason.

Resumable (X-RESUME #147): every finished unit is appended (fsync) to
PLAN_DIR/units.jsonl; re-running the same command reuses journaled units
whose file stat and settings still match, so interrupt (Ctrl+C exits 130
with the progress kept) + re-run produces the same plan.json/report.*
as one uninterrupted run. Changed settings reprocess the affected units.

Incremental (issue #205): `--incremental` probes only new/modified files
at full cost - everything else reuses the journal above and the shared
content cache. Outputs stay complete (same plan.json/report.* as a full
run); the run additionally records a top-level `plan.json: incremental`
block {mode/since/reused/processed}, a summary line, and the state pointer
in PLAN_DIR/scan-state.json (or --state-file). `--since 7d|2026-11-01|
1700000000` bounds the rescan: journal hits newer than the cutoff are
re-probed, older hits stay reused. New paths are always probed even when
their mtime predates the pointer (Takeout extraction preserves old dates:
the journal seen-set, not the mtime, decides "new"). Full scans stay the
default: without --incremental nothing changes (no state file, no new plan
keys, byte-identical outputs).
"""
import argparse
import copy
import csv
import datetime as dt
import contextlib
import hashlib
import html
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import unicodedata
from concurrent.futures import ThreadPoolExecutor

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import convlib as cl  # noqa: E402
import hwaccel as hw  # noqa: E402
import medialib as ml  # noqa: E402

# --------------------------------------------------------------------------- stderr progress (C-PROG #127)
# Counts only, never filenames. stdout and plan.json are contracts: progress only
# goes to stderr (see --progress), so `plan.json` bytes are identical on/off.
PROGRESS_EVERY_S = 5.0    # throttled counter lines
HEARTBEAT_EVERY_S = 60.0  # "still working" while one phase blocks with no item done


def _stderr(msg):
    print(msg, file=sys.stderr, flush=True)


def _fmt_eta(seconds):
    """Approximate remaining time for the stderr progress counter (#596)."""
    seconds = max(0, int(seconds))
    if seconds < 60:
        return "~%ds" % seconds
    if seconds < 3600:
        return "~%dm%02ds" % (seconds // 60, seconds % 60)
    return "~%dh%02dm" % (seconds // 3600, (seconds % 3600) // 60)


class _Progress:
    """Throttled `label cur/total ETA` counter on stderr. First and last always emit."""

    def __init__(self, enabled, label, total, every_s=PROGRESS_EVERY_S):
        self.enabled, self.label, self.total = enabled, label, total
        self.every_s = every_s
        self.t0 = self.last = time.monotonic()

    def tick(self, cur, extra=""):
        if not self.enabled or self.total <= 0:
            return
        now = time.monotonic()
        if cur >= self.total:
            cur = self.total
        if cur <= 1 or cur >= self.total or now - self.last >= self.every_s:
            self.last = now
            if cur <= 0:
                eta = "?"
            else:
                elapsed = max(now - self.t0, 1e-6)
                eta = _fmt_eta(max(0.0, (self.total - cur) * elapsed / cur))
            line = "[%s] %d/%d ETA %s" % (self.label, cur, self.total, eta)
            if extra:
                line += " " + extra
            _stderr(line)


class _Heartbeat(threading.Thread):
    """Daemon `still working` line while a phase blocks (joined by _phase)."""

    def __init__(self, msg_fn, every_s=HEARTBEAT_EVERY_S):
        super().__init__(daemon=True)
        self._msg_fn, self._every = msg_fn, every_s
        # NOTE: never name this `_stop`: threading.Thread already has a _stop()
        # method and join() calls it (TypeError on some Pythons, e.g. 3.12).
        self._stop_event = threading.Event()

    def run(self):
        while not self._stop_event.wait(self._every):
            try:
                _stderr(self._msg_fn())
            except Exception:
                break

    def close(self):
        self._stop_event.set()
        self.join(timeout=10)


@contextlib.contextmanager
def _phase(enabled, label, every_s=HEARTBEAT_EVERY_S):
    """Announce a long silent phase on stderr + heartbeat until it ends."""
    t0 = time.monotonic()
    hb = None
    if enabled:
        _stderr("[%s] start" % label)
        hb = _Heartbeat(lambda: "[%s] still working (%ds elapsed)" % (label, int(time.monotonic() - t0)),
                        every_s)
        hb.start()
    try:
        yield
    finally:
        if hb is not None:
            hb.close()
            _stderr("[%s] done in %ds" % (label, int(time.monotonic() - t0)))

SKIP_DIRS = {".git", "@eaDir", ".Trash", ".Trashes", ".Spotlight-V100", ".fseventsd",
             "media-repair-backup"}
# G2: quarantine/output folders of sibling skills and of a previous convert run.
# Skipped by default (matched case-insensitively, at any depth) unless
# --include-excluded is given. The backup folder is also skipped when --backup-dir
# renames it (walk compares against settings["backup_dir"] too). SKIP_DIRS adds
# media-repair-backup (exact name, always skipped like .git).
DEFAULT_EXCLUDED_DIRS = frozenset({"_sensivel", "_duplicados", "_social_stamp",
                                   "_declutter", "media-convert-backup"})
STILL_EXT = {"jpg", "jpeg", "jpe", "heic", "heif"}

# N4b motion-photo markers (exiftool tag base names, case-insensitive; the value must not be 0/empty).
# Google: XMP-GCamera MotionPhoto / MicroVideo (+ their Version/Offset), Container directory item
# semantic "MotionPhoto". Samsung: EmbeddedVideoType / EmbeddedVideoFile / MotionPhoto_Data (trailer).
# Takeout JSON: any key that contains one of MOTION_JSON_KEYS (best effort: Takeout JSON has no
# documented motion field, so this only catches exports that carry one).
MOTION_TAGS = {"motionphoto", "motionphotoversion", "microvideo", "microvideoversion", "microvideooffset",
               "embeddedvideotype", "embeddedvideofile", "motionphoto_data"}
MOTION_JSON_KEYS = ("motionphoto", "microvideo")


def cl_marks_motion(meta):
    for k, v in (meta or {}).items():
        base = k.split(":", 1)[-1].casefold()
        if v in (None, "", 0, "0", False):
            continue
        if base in MOTION_TAGS or (base.endswith("semantic") and "motionphoto" in str(v).casefold()):
            return True
    return False
PLAN_VERSION = 1

# --------------------------------------------------------------------------- incremental journal + resume (X-RESUME #147)
# Every phase-3 unit (one walk entry) is appended to <out>/units.jsonl with an
# fsync as soon as it completes; a re-run reuses the journaled item when the
# file stat and the settings still match, so interrupting the scan and
# re-running the same command produces the same plan.json/report.* as one
# uninterrupted run. Rules N0/N2/N3 are never resumed: they are cheap (no
# probe, decode or hash) and depend on wall-clock time (N3 min-age /
# placeholders / unit waits), the exclude-list file (N0) or reference folders
# (N2) - recomputing them keeps resume correct when time passes or flags
# change between runs. The shared content cache (X03) is untouched by this.
UNITS_JOURNAL = "units.jsonl"
JOURNAL_VERSION = 3  # 3: raw on-disk rel paths (NFD preserved), not NFC;
                     # v2 stored NFC-normalised rels that never matched NFD
                     # files on non-normalising filesystems (Linux/NTFS/exFAT)
                     # 2: records carry the full P6 identity
                     # (real+size+mtime_ns+ctime_ns+ino+dev); older journals
                     # never match (v gate) and are reprocessed from scratch.
VOLATILE_RULES = frozenset({"N0", "N2", "N3"})
# CODE_VERSION: bump when the conversion decisions change without a settings or
# tool change (the journal fingerprint folds it in, P6: a code upgrade never
# reuses probe results computed by older decisions).
CODE_VERSION = 1
# Test-only seam: when set to N, the scan raises KeyboardInterrupt after N
# phase-3 units, simulating a Ctrl+C mid-run (the fail-before resume test).
FAIL_AFTER_ENV = "MEDIA_CONVERT_SCAN_FAIL_AFTER"


def settings_fingerprint(st):
    """Short hash of every decision-affecting setting (X-RESUME #147), plus the
    tool versions and CODE_VERSION (P6): an ffmpeg/ffprobe/exiftool upgrade, a
    libx265 appearance/disappearance, or a decision-code change never reuses
    probe results computed under older tools. Callers pass them inside `st`
    ("tool_versions"/"code_version" keys); a settings dict without them
    fingerprints exactly as before."""
    snap = {k: v for k, v in st.items() if k != "exclude_list_unmatched"}
    return hashlib.sha256(json.dumps(snap, sort_keys=True, ensure_ascii=True,
                                     default=str).encode("utf-8")).hexdigest()[:16]


def load_unit_journal(path, roots, fingerprint):
    """Last matching record per (root, rel, kind): stat + settings must match.

    Records whose roots differ from this run's are ignored (a reused --out for
    another library starts fresh, with a note). Corrupt lines are skipped.
    Returns (prev, last_any): prev holds only records whose settings match
    this run; last_any holds the last record per key regardless of settings,
    so the driver can tell "changed settings, reprocess" apart from "new".
    N0 expansions journal one line per member item (dicts, never lists).
    """
    prev, last_any = {}, {}
    try:
        with open(path, encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    rec = json.loads(line)
                except ValueError:
                    continue
                if (not isinstance(rec, dict) or rec.get("v") != JOURNAL_VERSION
                        or not isinstance(rec.get("item"), dict)):
                    continue
                if rec.get("root") not in roots:
                    continue
                key = (rec["root"], rec.get("rel"), rec.get("kind"))
                last_any[key] = rec
                if rec.get("settings") == fingerprint:
                    prev[key] = rec
    except OSError:
        return {}, {}
    return prev, last_any


def compact_unit_journal(path):
    """Rewrite the journal keeping only the last record per key (atomic)."""
    try:
        with open(path, encoding="utf-8") as fh:
            lines = [l for l in fh.read().splitlines() if l.strip()]
    except OSError:
        return
    last = {}
    for line in lines:
        try:
            rec = json.loads(line)
        except ValueError:
            continue
        if isinstance(rec, dict) and rec.get("root") is not None:
            last[(rec.get("root"), rec.get("rel"), rec.get("kind"))] = line
    if len(last) == len(lines):
        return
    tmp = path + ".tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as fh:
            for _k in sorted(last):
                fh.write(last[_k] + "\n")
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    except OSError:
        with contextlib.suppress(OSError):
            os.remove(tmp)


def append_unit_record(fh, root, rel, kind, size, mtime_ns, fingerprint, item,
                       real=None, ctime_ns=None, ino=None, dev=None):
    rec = {"v": JOURNAL_VERSION, "root": root, "rel": rel, "kind": kind,
           "size": size, "mtime_ns": mtime_ns, "rule": item.get("rule"),
           "settings": fingerprint, "item": item}
    if real is not None:  # P6 full identity; older readers ignore the extras
        rec.update({"real": real, "ctime_ns": ctime_ns, "ino": ino, "dev": dev})
    fh.write(json.dumps(rec, sort_keys=True, ensure_ascii=False) + "\n")
    fh.flush()
    os.fsync(fh.fileno())


def journal_reusable(rec, kind, size, mtime_ns):
    """True when the journaled item can be reused as-is (X-RESUME #147).

    The legacy gate (kind + rule + size + mtime_ns) still applies, and when the
    record carries a root/rel the live file is re-stat'ed and its FULL identity
    (realpath + size + mtime_ns + ctime_ns + inode + device, P6) must match the
    record: a same-size edit with a restored mtime, a replaced inode, or a
    symlink swap is reprocessed, never resumed. Records without root/rel (pure
    unit-test shapes) keep the legacy gate only."""
    if not (rec.get("kind") == kind == "file"
            and rec.get("rule") not in VOLATILE_RULES
            and rec.get("size") == size and rec.get("mtime_ns") == mtime_ns):
        return False
    root, rel = rec.get("root"), rec.get("rel")
    if root is None or rel is None:
        return True
    if rec.get("ctime_ns") is None or rec.get("ino") is None or rec.get("dev") is None:
        return False  # pre-P6 record shape: reprocess once, then it is rewritten
    cur = ml.file_ident(os.path.join(root, rel))
    if cur is None:
        return False
    return (cur[0] == rec.get("real", cur[0])
            and cur[1:] == (rec.get("size"), rec.get("mtime_ns"),
                            rec.get("ctime_ns"), rec.get("ino"), rec.get("dev")))


def fail_after_limit():
    try:
        return max(0, int(os.environ.get(FAIL_AFTER_ENV) or 0))
    except ValueError:
        return 0


def slow_probe_s():
    """Test-only per-probe sleep in seconds (None when unset/invalid/non-positive).

    CTRL-C-POOLS #239: keeps every pool worker busy while the SIGINT test
    fires. Subprocess-visible (env var) so it works on Windows, where the
    pool runs in worker threads of the same process.
    """
    try:
        val = float(os.environ.get("MEDIA_CONVERT_SCAN_TEST_SLOW_S", "") or 0)
    except ValueError:
        return None
    return val if val > 0 else None


def nfc(s):
    return unicodedata.normalize("NFC", s)


def ext_of(p):
    return os.path.splitext(p)[1].lower().lstrip(".")


def parse_age(text):
    m = re.fullmatch(r"(\d+(?:\.\d+)?)([smhd]?)", str(text).strip().lower())
    if not m:
        raise argparse.ArgumentTypeError("bad duration %r (use 10, 30s, 10m, 2h, 1d)" % text)
    mult = {"s": 1, "m": 60, "": 60, "h": 3600, "d": 86400}[m.group(2)]
    return float(m.group(1)) * mult


def parse_tz(text):
    try:
        ml.tzinfo(text)
    except (ValueError, RuntimeError) as exc:
        raise argparse.ArgumentTypeError(str(exc))
    return text


def parse_args(argv):
    ap = argparse.ArgumentParser(description="media-convert scan (read-only)",
                                 allow_abbrev=False)  # #287
    ap.add_argument("roots", nargs="+")
    ap.add_argument("--out", required=True)
    ap.add_argument("--reference", action="append", default=[])
    ap.add_argument("--min-age", type=parse_age, default=600.0)
    ap.add_argument("--cache", default=ml.default_cache_path(),
                    help="shared content cache (default: %(default)s; pass \"\" to disable)")
    ap.add_argument("--profile", choices=["compat", "hevc"], default="compat")
    ap.add_argument("--recompress", action="store_true")
    ap.add_argument("--crf", type=int)
    ap.add_argument("--preset", choices=["slow", "slower", "veryslow"], default="slow")
    ap.add_argument("--min-saving", type=float, default=cl.DEFAULT_SETTINGS["min_saving"])
    ap.add_argument("--output", choices=["replace", "beside"], default=cl.DEFAULT_SETTINGS["output"])
    ap.add_argument("--backup-dir", default=cl.DEFAULT_SETTINGS["backup_dir"])
    ap.add_argument("--deinterlace", choices=["keep", "bwdif"], default=cl.DEFAULT_SETTINGS["deinterlace"])
    ap.add_argument("--ac3", choices=["aac", "copy"], default=cl.DEFAULT_SETTINGS["ac3"])
    ap.add_argument("--sdr-copy", action="store_true")
    ap.add_argument("--drop-data-streams", action="store_true")
    ap.add_argument("--extract-bitmap-subs", action="store_true")
    ap.add_argument("--include-excluded", action="store_true",
                    help="also scan default-excluded folders (_sensivel/, _duplicados/, media-convert-backup/)")
    ap.add_argument("--include-takeout-trash", action="store_true",
                    help="also scan the Google Takeout trash folder (Takeout/Google Fotos/Lixeira, localized)")
    ap.add_argument("--exclude-list", default=None,
                    help="skip files listed here (one path per line), e.g. repair-first files from media-repair")
    ap.add_argument("--drop-hdr10plus", action="store_true")
    ap.add_argument("--allow-lossy-from-master", action="store_true")
    ap.add_argument("--hwaccel", choices=hw.CHOICES, default="off",
                    help="opt-in hardware encoder (auto-detect via ffmpeg -hwaccels/-encoders); "
                         "CPU is the default and the automatic fallback when hardware fails")
    ap.add_argument("--ffmpeg")
    ap.add_argument("--ffprobe")
    ap.add_argument("--tz", type=parse_tz,
                    help="reserved for the converter (apply); recorded in the plan")
    ap.add_argument("--progress", choices=["on", "off"], default="on",
                    help="stderr progress counters (i/N per phase + heartbeats); 'off' silences stderr, plan.json is identical either way")
    ap.add_argument("--jobs", type=int, default=1,
                    help="probe N files in parallel (default 1 = serial; outputs are byte-identical for any N)")
    ap.add_argument("--incremental", action="store_true",
                    help="process only new/modified files at full cost; the rest reuses "
                         "units.jsonl and the shared cache (complete outputs, pointer in "
                         "PLAN_DIR/scan-state.json)")
    ap.add_argument("--since", default=None,
                    help="with --incremental (implied): re-probe journal hits newer than this "
                         "cutoff - relative (7d/24h/30m), epoch seconds, or ISO date/datetime")
    ap.add_argument("--state-file", default=None,
                    help="with --incremental (implied): state-pointer location "
                         "(default: PLAN_DIR/scan-state.json)")
    a = ap.parse_args(ml.normalize_tz_argv(list(argv)))
    if a.jobs is None:
        a.jobs = 1
    if a.jobs < 1:
        ap.error("--jobs must be >= 1")
    return a


def build_settings(a):
    st = json.loads(json.dumps(cl.DEFAULT_SETTINGS))
    st.update({
        "profile": a.profile, "preset": a.preset, "min_saving": a.min_saving, "output": a.output,
        "backup_dir": a.backup_dir, "deinterlace": a.deinterlace, "ac3": a.ac3,
        "recompress": a.recompress, "sdr_copy": a.sdr_copy,
        "drop_data_streams": a.drop_data_streams, "extract_bitmap_subs": a.extract_bitmap_subs,
        "drop_hdr10plus": a.drop_hdr10plus, "allow_lossy_from_master": a.allow_lossy_from_master,
        "include_excluded": a.include_excluded, "min_age_s": a.min_age, "tz": a.tz,
        "exclude_list": os.path.abspath(a.exclude_list) if a.exclude_list else None,
        "hwaccel": a.hwaccel,
    })
    if a.include_takeout_trash:
        st["include_takeout_trash"] = True
    if a.crf is not None:  # --crf N: base CRF of the profile in use; the SD variant stays one lower
        st["crf_h264"] = a.crf
        st["crf_h264_sd"] = a.crf - 1
        st["crf_hevc"] = a.crf
    return st


# --------------------------------------------------------------------------- tools
def run(cmd, **kw):
    # ffprobe -of json and exiftool -j always emit UTF-8: pin the decode so a
    # native Windows locale (cp1252) cannot mojibake tags/names into false diffs.
    return subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8",
                          errors="replace", stdin=subprocess.DEVNULL, **kw)


def tool_versions(ffmpeg, ffprobe):
    def first(cmd, rx):
        try:
            m = re.search(rx, run(cmd).stdout)
            return m.group(1) if m else None
        except OSError:
            return None
    enc = run([ffmpeg, "-hide_banner", "-encoders"]).stdout
    flt = run([ffmpeg, "-hide_banner", "-filters"]).stdout
    return {
        "ffmpeg": first([ffmpeg, "-version"], r"ffmpeg version (\S+)"),
        "ffprobe": first([ffprobe, "-version"], r"ffprobe version (\S+)"),
        "exiftool": (run(["exiftool", "-ver"]).stdout.strip() or None),
        "libx264": " libx264 " in enc,
        "libx265": " libx265 " in enc,
        "libvmaf": " libvmaf " in flt,
        "zscale": " zscale " in flt,
        "hwaccel": hw.available(ffmpeg),
    }


def ffprobe_json(ffprobe, path):
    p = run([ffprobe, "-v", "error", "-show_format", "-show_streams", "-show_chapters",
             "-of", "json", path])
    if p.returncode != 0 or not p.stdout.strip():
        return None
    try:
        return json.loads(p.stdout)
    except ValueError:
        return None


def first_frame_side_data(ffprobe, path):
    p = run([ffprobe, "-v", "error", "-select_streams", "v:0", "-read_intervals", "%+#1",
             "-show_frames", "-show_entries", "frame=side_data_list", "-of", "json", path])
    try:
        frames = json.loads(p.stdout).get("frames", [])
    except ValueError:
        return []
    return (frames[0].get("side_data_list") or []) if frames else []


def frame_flags(ffprobe, path, n=12):
    """[(interlaced_frame, top_field_first)] of the first n decoded video frames."""
    p = run([ffprobe, "-v", "error", "-select_streams", "v:0", "-read_intervals", "%%+#%d" % n, "-show_frames",
             "-show_entries", "frame=interlaced_frame,top_field_first", "-of", "json", path])
    try:
        frames = json.loads(p.stdout).get("frames", [])
    except ValueError:
        return []
    return [(int(f.get("interlaced_frame") or 0), int(f.get("top_field_first") or 0)) for f in frames]


def fill_field_order(ffprobe, path, probe):
    """When the container leaves field_order unknown (DV in AVI...), read it from the decoded frames, so an
    interlaced source is never re-encoded as progressive. Mutates and returns probe."""
    v = cl.main_video(probe) if probe else None
    if v is not None and (v.get("field_order") or "unknown") == "unknown":
        fo = cl.field_order_from_frames(frame_flags(ffprobe, path))
        if fo:
            v["field_order"] = fo
            v["field_order_source"] = "frames"
    return probe


def packet_pts(ffprobe, path):
    p = run([ffprobe, "-v", "error", "-select_streams", "v:0", "-show_entries", "packet=pts,dts",
             "-of", "csv=p=0", path])
    return cl.parse_pts_dts_csv(p.stdout)


def decode_result(ffmpeg, path):
    """Run the full-decode gate and classify stderr with the shared media-repair rules.

    CONV-DECODE-NOISE #674: the same helper media-repair uses (`ml.classify_decode_lines`,
    REPAIR-DECODE-FP #571) splits real decoder errors from muxer/probe-only noise
    (null-muxer non-monotonic dts, alphamerge, mjpeg overread with intact markers).
    Returns {rc, real, benign, classes, lines, error}; benign lines are informational
    and recorded on the item as `decode_warnings`, never repair-first/R1.
    """
    p = run([ffmpeg, "-nostdin", "-hide_banner", "-v", "error",
             "-err_detect", "crccheck+bitstream+buffer", "-i", path,
             "-map", "0:v", "-map", "0:a?", "-f", "null", "-"])  # subtitles cannot go to the null muxer
    ext = ext_of(path)
    sig = "jpeg" if ext in ("jpg", "jpeg", "jpe") else "video"
    raw = [ml.decode_scrub_line(l, path) for l in (p.stderr or "").splitlines() if l.strip()]
    real, benign, classes = ml.classify_decode_lines(raw, p.returncode, sig, path)
    return {"rc": p.returncode, "real": real, "benign": benign, "classes": classes,
            "lines": ml.decode_lines_store(raw + real),
            "error": (real[0] if real else "")}


def decode_stderr(ffmpeg, path):
    """First real decoder error line (legacy helper; benign noise is not an error)."""
    res = decode_result(ffmpeg, path)
    return (res.get("error") or "").strip()


def sha256_file(path):
    # shared helper (X03): plain hashing; scans use ml.sha256_cached instead.
    return ml.sha256_file(path)


# --------------------------------------------------------------------------- walking
def is_placeholder(st):
    # shared helper (#227): macOS dataless flag, Windows Cloud Files attributes
    # (st_file_attributes via ml.is_placeholder), sparse stub, or empty file.
    if st.st_size == 0:
        return True
    return ml.is_placeholder(None, st)


def walk(roots, backup_name, include_excluded=False, include_takeout_trash=False,
         trash_dirs=None, system_dirs=None):
    """Yield (root_idx, root_abs, kind, abs_path); kind is 'file' or 'photoslibrary'.
    Never follows symlinks/junctions (a link/kernel-junction root is refused, not
    descended into; the shared walk helper also prunes by directory identity so
    junction/bind loops cannot multiply entries); never descends into
    *.photoslibrary (reported once); a root inside a bundle is refused.
    The configured backup folder and DEFAULT_EXCLUDED_DIRS (case-insensitive) are
    skipped unless include_excluded is True. A Google Takeout trash folder is
    pruned (recorded in `trash_dirs`) unless include_takeout_trash is True.
    System/recycle/snapshot folders are always pruned and recorded in
    `system_dirs` (#646)."""
    for i, root in enumerate(roots):
        root = os.path.abspath(root)
        ml.refuse_if_photos_library(root, what="scan root")
        ml.refuse_link_root(root, what="scan root")
        for d, dirs, files in ml.walk_dirs(root, sort_key=nfc):
            keep = []
            for x in dirs:
                full = os.path.join(d, x)
                if x.lower().endswith(".photoslibrary"):
                    yield i, root, "photoslibrary", full
                elif ml.is_system_dir_name(x):
                    if system_dirs is not None:
                        system_dirs.append({
                            "path": full, "name": x,
                            "files": ml.count_dir_files(full, ml.MEDIA_EXT)})
                    continue
                elif x in SKIP_DIRS or x.startswith("."):
                    continue
                elif ml.is_takeout_trash_dir(full, root):
                    if trash_dirs is not None:
                        trash_dirs.append({
                            "path": full, "name": x,
                            "files": ml.count_takeout_trash_files(full, ml.MEDIA_EXT)})
                    if include_takeout_trash:
                        keep.append(x)
                    continue
                elif not include_excluded and (x == backup_name or x.casefold() in DEFAULT_EXCLUDED_DIRS):
                    continue
                else:
                    keep.append(x)
            dirs[:] = keep
            for f in sorted(files, key=nfc):
                full = os.path.join(d, f)
                if f.startswith("."):
                    continue
                try:
                    st = os.lstat(full)
                except OSError:
                    continue
                if ml.link_kind(st):
                    continue
                if ext_of(f) in ml.VIDEO_EXT:
                    yield i, root, "file", full


def under(path, base):
    """Same contract as medialib.path_inside (PATH-P11 #261): realpath + NFC +
    casefold, separator-aware. The scan/apply --reference guards migrated here
    so a reference spelled with different case, NFD bytes or through a symlink
    still protects what is under it. Fail-closed like ml.path_inside."""
    return ml.path_inside(path, base)


def target_for(abs_src, settings):
    d, name = os.path.split(abs_src)
    stem, ext = os.path.splitext(name)
    if settings["output"] == "replace":
        return abs_src if ext.lower() == ".mp4" else os.path.join(d, stem + ".mp4")
    return os.path.join(d, stem + (".conv.mp4" if ext.lower() == ".mp4" else ".mp4"))


def fold(p):
    return nfc(p).casefold()


# --------------------------------------------------------------------------- summaries
def video_summary(probe, hdr):
    v = cl.main_video(probe)
    if v is None:
        return {}
    rot = None
    for sd in v.get("side_data_list", []) or []:
        if "rotation" in sd:
            rot = sd["rotation"]
    keys = ("codec_name", "profile", "level", "pix_fmt", "width", "height", "sample_aspect_ratio",
            "avg_frame_rate", "r_frame_rate", "field_order", "color_range", "color_space",
            "color_transfer", "color_primaries", "codec_tag_string", "time_base", "nb_frames")
    out = {k: v.get(k) for k in keys}
    out["bit_depth"] = cl.bit_depth(v)
    out["rotation"] = rot
    out["duration"] = cl.duration_of(probe, {})
    out["hdr"] = hdr
    out["audio"] = [{"codec": a.get("codec_name"), "channels": a.get("channels"),
                     "layout": a.get("channel_layout"), "sample_rate": a.get("sample_rate"),
                     "language": (a.get("tags") or {}).get("language")} for a in cl.streams(probe, "audio")]
    out["subtitles"] = [s.get("codec_name") for s in cl.streams(probe, "subtitle")]
    out["data"] = [s.get("codec_tag_string") or s.get("codec_name") for s in cl.streams(probe, "data")]
    out["chapters"] = len(probe.get("chapters", []))
    return out


def sidecar_moves(abs_src, abs_target, settings, names=None):
    """`<full name>.<ext>` sidecars follow a renamed file in replace mode (listing only)."""
    if settings["output"] != "replace" or abs_src == abs_target:
        return []
    d, name = os.path.split(abs_src)
    new = os.path.basename(abs_target)
    out = []
    if names is None:
        try:
            names = sorted(os.listdir(d), key=nfc)
        except OSError:
            return []
    for n in names:
        if n != name and n.startswith(name + ".") and not os.path.isdir(os.path.join(d, n)):
            out.append([n, new + n[len(name):]])
    return out


# --------------------------------------------------------------------------- main scan
def still_key(name):
    """(core, copy markers, counter) of a name: `Copy of ` prefixes and a trailing `(n)` / ` (n)`
    are Takeout/Photos duplicate markers; two names pair only when core AND markers agree."""
    stem = nfc(os.path.splitext(name)[0]).casefold().strip()
    copies = 0
    while stem.startswith("copy of "):
        stem, copies = stem[8:].lstrip(), copies + 1
    m = re.match(r"^(.*?)\s?\((\d+)\)$", stem)
    return (m.group(1), copies, m.group(2)) if m else (stem, copies, "")


def same_stem_stills(p, index=None):
    d, name = os.path.split(p)
    if index is None:
        index = build_dir_index(d)
    return list(index["stills_by_key"].get(still_key(name), [])), index["names"]


def build_dir_index(d):
    """One directory listing + sibling lookup tables per folder (#508).

    `names` is the nfc-sorted os.listdir (same order as before), `stills_by_key`
    groups still paths by still_key, `stills_by_stem` by casefolded stem and
    `takeout` is the D14 precomputed sidecar index. Scans reuse this instead of
    listing/sorting the folder for every video (old O(N^2 log N)).
    """
    try:
        names = sorted(os.listdir(d), key=nfc)
    except OSError:
        names = []
    stills = []
    by_key, by_stem = {}, {}
    for n in names:
        if ext_of(n) in STILL_EXT:
            full = os.path.join(d, n)
            stills.append(full)
            by_key.setdefault(still_key(n), []).append(full)
            by_stem.setdefault(os.path.splitext(n)[0].casefold(), []).append(full)
    return {"names": names, "names_set": set(names), "stills": stills,
            "stills_by_key": by_key, "stills_by_stem": by_stem,
            "takeout": ml.takeout_precompute(names)}


def motion_still_exists(p, index=None):
    return bool(same_stem_stills(p, index)[0])


def still_is_local(s):
    # A sibling still that is a cloud placeholder must never be read:
    # exiftool on it would trigger the download. The video itself is held
    # back as a whole unit anyway (X03: unit_skip_reason names the
    # placeholder culprit), so excluding it here loses no verdict - the
    # N3 wait fires before any N4/N4b rule can consult a sibling read.
    try:
        return not ml.is_placeholder(s, os.stat(s))
    except OSError:
        return False


def json_marks_motion(path, siblings=None, takeout_pre=None):
    if takeout_pre is None:
        if siblings is None:
            try:
                siblings = sorted(os.listdir(os.path.dirname(path)), key=nfc)
            except OSError:
                siblings = []
        takeout_pre = ml.takeout_precompute(siblings)
    j = ml.takeout_json_for_precomputed(path, takeout_pre)
    if not j:
        return False
    jp = os.path.join(os.path.dirname(path), j)
    try:
        if ml.is_placeholder(jp, os.stat(jp)):
            # reading the sibling JSON would trigger the download; the
            # whole unit waits via X03 anyway, so report no marker.
            return False
    except OSError:
        return False
    try:
        with open(jp, encoding="utf-8") as fh:
            txt = fh.read().casefold()
    except (OSError, UnicodeError):
        return False
    return any(k in txt for k in MOTION_JSON_KEYS)


def motion_marker_for(p):
    """Module-level motion-marker probe (apply.py's forged-plan defence).

    Same evidence as the scan-time `motion_marker` closure (video exif +
    Takeout JSON, same-stem stills exif + Takeout JSON), but stateless: no
    caches, no pool. Only local files are ever read (a placeholder video
    reports no marker, and placeholder stills/JSONs are skipped: reading
    one would trigger the download, and the whole unit waits via X03
    anyway - PLACEHOLDER-SIDE #228). P13: exiftool/ffprobe reads only.
    """
    try:
        if ml.is_placeholder(p, os.stat(p)):
            return False
    except OSError:
        return False
    index = build_dir_index(os.path.dirname(p))
    siblings = index["names"]
    got = ml.exiftool_json_cached(None, [p], extra=["-a"], min_age_s=0)
    if cl_marks_motion(got.get(os.path.abspath(p), {})):
        return True
    if json_marks_motion(p, siblings, index["takeout"]):
        return True
    stills, _sibs = same_stem_stills(p, index)
    stills = [s for s in stills if still_is_local(s)]
    if stills:
        got = ml.exiftool_json_cached(None, stills, extra=["-a"], min_age_s=0)
        for s in stills:
            if cl_marks_motion(got.get(os.path.abspath(s), {})):
                return True
            if json_marks_motion(s, siblings, index["takeout"]):
                return True
    return False


def _guard_photos_library(a):
    """SEC-CORE-04 (#393): refuse every *.photoslibrary path this scan could read or
    write (roots, --out/plan dir, --cache, backup/state/exclude-list, references)
    BEFORE any stats/read/write. A symlinked root is never followed."""
    roots = [os.path.abspath(r) for r in a.roots]
    ml.refuse_if_photos_library(*roots, os.path.abspath(a.out), what="scan root/--out")
    if getattr(a, "cache", None):
        ml.refuse_if_photos_library(a.cache, what="--cache")
    if getattr(a, "backup_dir", None):
        ml.refuse_if_photos_library(a.backup_dir, what="--backup-dir")
    if getattr(a, "state_file", None):
        ml.refuse_if_photos_library(a.state_file, what="--state-file")
    if getattr(a, "exclude_list", None):
        ml.refuse_if_photos_library(a.exclude_list, what="--exclude-list")
    for r in getattr(a, "reference", []) or []:
        ml.refuse_if_photos_library(r, what="--reference")
    for r in roots:
        ml.refuse_link_root(r, what="scan root")
    return roots


def scan(a):
    roots = _guard_photos_library(a)
    st = build_settings(a)
    ffmpeg = a.ffmpeg or os.environ.get("MEDIA_CONVERT_FFMPEG") or "ffmpeg"
    ffprobe = a.ffprobe or os.environ.get("MEDIA_CONVERT_FFPROBE") or "ffprobe"
    for tool in (ffmpeg, ffprobe, "exiftool"):
        if not shutil.which(tool):
            sys.exit("required tool not found: %s (run scripts/check_prereqs.sh)" % tool)
    versions = tool_versions(ffmpeg, ffprobe)
    refs = [os.path.abspath(r) for r in a.reference]
    for r in roots:
        if not os.path.isdir(r):
            sys.exit("not a directory: %s" % r)
    prog = getattr(a, "progress", "on") == "on"
    # #508: one listing/sort + sibling index per directory, reused by every
    # video (same_stem_stills/unit_members/xmp_unit_members/has_still_pair/
    # motion_marker/takeout precompute). Built serially before the probe pool;
    # the lock keeps lazy lookup safe for in-process/parallel callers.
    dir_index_cache = {}
    dir_index_lock = threading.Lock()

    def index_of(p):
        d = os.path.dirname(p)
        idx = dir_index_cache.get(d)
        if idx is None:
            with dir_index_lock:
                idx = dir_index_cache.get(d)
                if idx is None:
                    idx = build_dir_index(d)
                    dir_index_cache[d] = idx
        return idx

    with _phase(prog, "scan 1/4 walk"):
        trash_dirs = []
        system_dirs = []
        entries = sorted(walk(roots, st["backup_dir"], st["include_excluded"],
                              include_takeout_trash=a.include_takeout_trash,
                              trash_dirs=trash_dirs, system_dirs=system_dirs),
                         key=lambda e: (e[0], nfc(os.path.relpath(e[3], e[1]))))
        trash_info = ml.takeout_trash_info(trash_dirs, a.include_takeout_trash)
        system_info = ml.system_dir_info(system_dirs)
    if prog:
        n_files = sum(1 for _i, _r, k, _p in entries if k == "file")
        _stderr("[scan 1/4] walk: %d entries (%d files)" % (len(entries), n_files))
    # G5: files the user listed (e.g. repair-first from media-repair) are recorded
    # as never/N0 items with the reason - no probe, decode or plan touches them.
    exclude_set = set()
    if st["exclude_list"]:
        if not os.path.isfile(st["exclude_list"]):
            sys.exit("--exclude-list not found: %s" % a.exclude_list)
        exclude_set = ml.load_exclude_list(st["exclude_list"])
    # Entries matching nothing are never silently ignored (reported in the
    # plan settings and summary). A listed still is pulled in as N0 via the
    # video entry (the walk "sees" the sibling stills it consults for N4b,
    # not just the video files it plans - so a listed still still counts
    # as matched); the unlisted video itself is held out (no plan item).
    st["exclude_list_unmatched"] = 0
    if st["exclude_list"]:
        seen = [p for _, _, k, p in entries if k == "file"]
        for p in list(seen):
            # fill the per-directory index once, then reuse it for every video
            seen += same_stem_stills(p, index_of(p))[0]
        st["exclude_list_unmatched"] = len(
            ml.find_unmatched_excludes(st["exclude_list"], seen))
    # target-collision pre-pass: two sources -> same target name, or target already on disk
    counts = {}
    for _i, _r, kind, p in entries:
        if kind == "file":
            counts[fold(target_for(p, st))] = counts.get(fold(target_for(p, st)), 0) + 1

    def collides(p):
        t = target_for(p, st)
        if counts.get(fold(t), 0) > 1:
            return True
        return t != p and os.path.lexists(t)

    now = dt.datetime.now().timestamp()
    metas = {}
    file_paths = [p for _i, _r, k, p in entries if k == "file"]
    cache = ml.SharedCache(a.cache) if a.cache else None

    def pre_ctx(p, root):
        stt = os.stat(p)
        return {"in_reference": any(under(p, r) for r in refs), "placeholder": is_placeholder(stt),
                "min_age_s": st["min_age_s"], "age_s": now - stt.st_mtime}, stt

    need_meta = []
    pre = {}
    for i, root, kind, p in entries:
        if kind != "file":
            continue
        ctx, stt = pre_ctx(p, root)
        pre[p] = (ctx, stt)
        if cl.decide(None, {}, ctx, st).rule not in ("N2", "N3"):
            need_meta.append(p)
    # X03 whole-unit gate: a capture unit (the video with its same-stem stills and
    # Takeout json) waits together when any member is young or a cloud placeholder,
    # so runs never plan half a capture. Units blocked here skip the metadata read.

    def unit_members(p, index):
        # Same-stem stills of one walk entry. Here (the N0 expansion) the
        # walk entry p is always a video (walk yields VIDEO_EXT only), so
        # this is {video, its same-stem stills}. Sidecar types (.xmp/.aae/
        # Takeout json) are deliberately NOT expanded: walk() would never
        # yield them as items anyway, and they need no N0 item (organize/
        # sensitive report them inside the held unit; convert never planned
        # them). The still that would otherwise vanish becomes an N0 item.
        key = still_key(os.path.basename(p))
        members = [p]
        for full in index["stills_by_key"].get(key, []):
            if full != p:
                members.append(full)
        return members

    def xmp_unit_members(p, index):
        # Superset used ONLY for the X03 whole-unit gate below (unchanged):
        # stills plus .xmp/.aae/Takeout-json sidecars.
        members = unit_members(p, index)
        d = os.path.dirname(p)
        base = os.path.basename(p)
        for n in (base + ".xmp", base + ".aae"):
            if n in index["names_set"]:
                members.append(os.path.join(d, n))
        tj = ml.takeout_json_for_precomputed(p, index["takeout"])
        if tj:
            members.append(os.path.join(d, tj))
        return members

    unit_wait = {}
    for i, root, kind, p in entries:
        if kind != "file":
            continue
        r = ml.unit_skip_reason(xmp_unit_members(p, index_of(p)), now, st["min_age_s"])
        if r is not None:
            unit_wait[p] = r
    need_meta = [p for p in need_meta if p not in unit_wait]
    try:
        # Same 500-path chunking as medialib.exiftool_json: same merged dict, but a
        # throttled i/N line per chunk instead of silence (X03 cache semantics kept:
        # one cached call per chunk, prune still once per scan at the end).
        metas = {}
        mp = _Progress(prog, "scan 2/4 metadata", len(need_meta))
        if prog and not need_meta:
            _stderr("[scan 2/4] metadata 0/0")
        for ci in range(0, len(need_meta), 500):
            part = ml.exiftool_json_cached(cache, need_meta[ci:ci + 500], extra=["-a"],
                                           min_age_s=st["min_age_s"])
            metas.update(part)
            mp.tick(min(ci + 500, len(need_meta)))
    except RuntimeError as e:
        sys.exit(str(e))

    still_cache = {}
    # C-PAR #159: still/motion pair caches are filled lazily during the probe
    # phase, which now runs on worker threads. Dict reads/writes go through
    # this lock; the exiftool subprocess itself runs outside it, so a lost
    # race only repeats one deterministic lookup, never corrupts state.
    # SharedCache (sqlite) already serializes internally with its own RLock.
    cache_lock = threading.Lock()

    def has_still_pair(p, meta):
        d, name = os.path.split(p)
        index = index_of(p)
        stem = os.path.splitext(name)[0].casefold()
        stills = index["stills"]
        if any(still_is_local(s) for s in index["stills_by_stem"].get(stem, [])):
            return True
        cid = ml.tag(meta, "ContentIdentifier", "MediaGroupUUID")
        if not cid:
            return False
        with cache_lock:
            todo = [s for s in stills if s not in still_cache and still_is_local(s)]
        if todo:
            got = ml.exiftool_json_cached(cache, todo, extra=["-a"],
                                          min_age_s=st["min_age_s"])
            with cache_lock:
                for s in todo:
                    if s not in still_cache:
                        still_cache[s] = ml.tag(got.get(os.path.abspath(s), {}), "ContentIdentifier", "MediaGroupUUID")
        with cache_lock:
            return any(still_cache.get(s) == cid for s in stills if still_is_local(s))

    motion_cache = {}

    def motion_still_pair(p):
        return motion_still_exists(p, index_of(p))

    def motion_marker(p, meta):
        if cl_marks_motion(meta):
            return True
        index = index_of(p)
        siblings = index["names"]
        stills, _sibs = same_stem_stills(p, index)
        stills = [s for s in stills if still_is_local(s)]
        if json_marks_motion(p, siblings, index["takeout"]):
            return True
        with cache_lock:
            todo = [s for s in stills if s not in motion_cache]
        if todo:
            got = ml.exiftool_json_cached(cache, todo, extra=["-a"],
                                          min_age_s=st["min_age_s"])
            with cache_lock:
                for s in todo:
                    if s not in motion_cache:
                        motion_cache[s] = cl_marks_motion(got.get(os.path.abspath(s), {})) or json_marks_motion(s, siblings, index["takeout"])
        with cache_lock:
            return any(motion_cache.get(s) for s in stills)

    def probe_one(i, root, kind, p):
        # CTRL-C-POOLS #239 test seam: deliberately LAST in probe_one, after
        # all real probe work - SIGINT lands while every pool thread is busy
        # inside this sleep instead of inside an ffprobe/exiftool pipe read
        # (whose cleanup path is what wedged exit 130 before the fix).
        # CONVERT-NFD-PATHS (#469): keep the raw on-disk relative path; nfc()
        # is for comparison keys only, never for filesystem access.
        rel = os.path.relpath(p, root)
        item = {"src": rel, "root": i}
        if kind == "photoslibrary":
            d = cl.decide(None, {}, {"photoslibrary": True}, st)
            item.update({"size": None, "mtime_ns": None, "birthtime_ns": None, "sha256": None,
                         "target": None, "profile": None, "video": {}, "vfr": None, "pts_digest": None,
                         "pts_count": None, "sidecars_renamed": []})
            return _finish(item, d)
        if exclude_set and (ml.is_excluded(p, exclude_set)
                            or any(ml.is_excluded(m, exclude_set)
                                   for m in unit_members(p, index_of(p)) if m != p)):
            # G5 + P2: N0 holds the whole relevant capture unit - every
            # listed video (walk() yields VIDEO_EXT only) plus every listed
            # same-stem still, which would otherwise vanish (stills are
            # never walk entries) - like min-age / placeholders hold the
            # whole unit (X03) and like organize/sensitive hold listed
            # units. The branch also runs when only the STILL is listed:
            # the video entry pulls its listed stills in. An unlisted
            # motion partner gets no plan item at all (it is held with the
            # listed still, out of the plan - never probed, decoded or
            # converted; a later scan without the list re-pairs it into
            # N4b `never` by siblings on disk).
            held = sorted([p] + [m for m in unit_members(p, index_of(p))
                                 if m != p and ml.is_excluded(m, exclude_set)])
            if not ml.is_excluded(p, exclude_set):
                # Bare listed still: only the still itself is N0. The
                # unlisted video gets no plan item (held with it, out of
                # the plan, instead of a separate N4b video item).
                held = [m for m in held if m != p]
            excl_d = cl.Decision("never", "N0", ml.EXCLUDE_LIST_REASON, None, [], [], [])
            out = []
            for h in held:
                hi = {"src": os.path.relpath(h, root), "root": i}
                hi.update({"size": None, "mtime_ns": None, "birthtime_ns": None, "sha256": None,
                           "target": None, "profile": None, "video": {}, "vfr": None, "pts_digest": None,
                           "pts_count": None, "sidecars_renamed": []})
                out.append(_finish(hi, excl_d))
            return out
        ctx, stt = pre[p]
        meta = metas.get(p, {})
        bt = getattr(stt, "st_birthtime", None)
        item.update({"size": stt.st_size, "mtime_ns": stt.st_mtime_ns,
                     "birthtime_ns": int(bt * 1e9) if bt else None, "sha256": None, "target": None,
                     "profile": None, "video": {}, "vfr": None, "pts_digest": None, "pts_count": None,
                     "sidecars_renamed": []})
        pre_d = cl.decide(None, {}, ctx, st)
        probe = None
        if p in unit_wait and pre_d.rule != "N2":
            # the unit waits as a whole: name the culprit member (X03)
            pre_d = pre_d._replace(cls="never", rule="N3",
                                   reason="capture unit waits: " + unit_wait[p])
        if pre_d.rule in ("N2", "N3"):
            return _finish(item, pre_d)
        probe = fill_field_order(ffprobe, p, ffprobe_json(ffprobe, p))
        v = cl.main_video(probe) if probe else None
        hdr = {}
        if v is not None and cl.is_hdr(v):
            sd = first_frame_side_data(ffprobe, p)
            types = [x.get("side_data_type", "") for x in sd]
            hdr = {"kind": "HDR10" if v.get("color_transfer") == "smpte2084" else "HLG",
                   "hdr10plus": any("SMPTE2094-40" in t for t in types),
                   "mastering_display": next((x for x in sd if x.get("side_data_type") == "Mastering display metadata"), None),
                   "content_light_level": next((x for x in sd if x.get("side_data_type") == "Content light level metadata"), None)}
        abs_t = target_for(p, st)
        subs_out = []
        if st["extract_bitmap_subs"] and probe:
            stem = os.path.splitext(os.path.basename(abs_t))[0]
            subs_out = [dict(g, name=os.path.relpath(os.path.join(os.path.dirname(abs_t), g["name"]), root))
                        for g in cl.bitmap_sidecars(probe, stem)]
        sub_collision = any(os.path.lexists(os.path.join(root, g["name"])) for g in subs_out)
        dec_box = {}

        def decode_for_item(p=p, box=dec_box):
            if "r" not in box:
                box["r"] = decode_result(ffmpeg, p)
            return box["r"]

        ctx = dict(ctx)
        ctx.update({"has_still_pair": lambda p=p, m=meta: has_still_pair(p, m),
                    "motion_still_pair": lambda p=p: motion_still_pair(p),
                    "motion_marker": lambda p=p, m=meta: motion_marker(p, m),
                    "decode_result": decode_for_item,
                    "decode_stderr": lambda p=p: (decode_for_item(p).get("error") or ""),
                    "hdr10plus": bool(hdr.get("hdr10plus")), "target_collision": collides(p) or sub_collision})
        d = cl.decide(probe, meta, ctx, st)
        dec = dec_box.get("r")
        if dec and dec.get("benign") and d.cls != "never":
            warns = ml.decode_lines_store(dec["benign"])
            if warns:
                item["decode_warnings"] = warns
                flags = list(d.flags)
                if not any("decode noise" in f for f in flags):
                    flags.append("decode noise (informational): " + warns[0][:200])
                d = d._replace(flags=flags)
        if d.cls in ("remux", "reencode"):
            item["target"] = os.path.relpath(abs_t, root)
            if subs_out:
                item["subtitle_sidecars"] = subs_out
            item["sidecars_renamed"] = sidecar_moves(
                p, abs_t, st, index_of(p)["names"] if st["output"] == "replace" else None)
            item["sha256"] = ml.sha256_cached(cache, p, min_age_s=st["min_age_s"])
            item["video"] = video_summary(probe, hdr)
            pa = cl.pts_analysis(packet_pts(ffprobe, p))
            item["vfr"], item["pts_digest"], item["pts_count"] = pa["vfr"], pa["pts_digest"], pa["count"]
            if d.profile == "hevc" and not versions["libx265"]:
                d = d._replace(cls="review", flags=d.flags + ["blocked: libx265 missing in selected ffmpeg"],
                               reason=d.reason + " [BLOCKED: libx265 missing]")
        elif probe:
            item["video"] = video_summary(probe, hdr)
        if d.profile:
            item["profile"] = d.profile
        if _slow_s is not None:
            time.sleep(_slow_s)
        return _finish(item, d)

    # --- phase 3 driver: incremental journal + resume (X-RESUME #147) ---------
    # Units complete in walk order; each one is appended (fsync) to
    # units.jsonl before the next starts. A re-run reuses journaled items
    # whose file stat and settings still match, so interrupt + resume yields
    # the same items (same order, same ids) as one uninterrupted run.
    # C-PAR #159: the probe itself runs on a ThreadPoolExecutor (ffprobe,
    # decode, hash and exiftool are external processes, so threads win).
    # Results are collected in submission (walk) order and the journal append
    # + progress tick drain follows the same order, so plan.json, the reports
    # and units.jsonl are byte-identical for any --jobs. Reused journal units
    # never enter the pool; --jobs stays out of `settings`, so the settings
    # fingerprint (and resume) is N-independent.
    jobs = getattr(a, "jobs", 1)
    if jobs is None:
        jobs = 1
    if jobs < 1:
        sys.exit("--jobs must be >= 1")
    # ---- incremental state (issue #205) -------------------------------------
    # The pointer never gates correctness: a journal miss is always probed
    # (new paths even with old mtimes - Takeout extraction preserves old
    # dates, so the journal seen-set, not the mtime, decides "new"). --since
    # only forces re-probing of journal hits newer than the cutoff; older
    # hits stay reused. Incremental flags stay out of `settings`, so the
    # settings fingerprint (and resume) is mode-independent. Full runs skip
    # all of this entirely.
    incremental = getattr(a, "incremental", False) or \
        getattr(a, "since", None) is not None or getattr(a, "state_file", None) is not None
    incr_since_ns, incr_path = None, None
    if incremental:
        incr_path = ml.resolve_state_path(a.out, getattr(a, "state_file", None))
        if getattr(a, "since", None) is not None:
            try:
                incr_since_ns = ml.parse_since(a.since)
            except ValueError as exc:
                sys.exit(str(exc))
        else:
            prev_state = ml.load_scan_state(incr_path, "media-convert")
            incr_since_ns = prev_state.get("since_ns") if prev_state else None
        if incr_since_ns is None:
            _stderr("incremental: no prior state - probing everything "
                    "(pointer saved for the next run)")
    shash = settings_fingerprint({**st, "tool_versions": versions,
                                   "code_version": CODE_VERSION})
    os.makedirs(a.out, exist_ok=True)
    jpath = os.path.join(os.path.abspath(a.out), UNITS_JOURNAL)
    compact_unit_journal(jpath)
    prev, last_any = load_unit_journal(jpath, roots, shash)
    if prev and prog:
        _stderr("[scan 3/4] resume: %d journaled unit(s) match this run" % len(prev))
    elif last_any and prog:
        _stderr("[scan 3/4] resume: settings changed, %d journaled unit(s) reprocessed" % len(last_any))
    fail_after = fail_after_limit()
    _slow_s = slow_probe_s()  # CTRL-C-POOLS #239 test seam (None in production)
    # Serial pass: journal reuse is a cheap stat compare, done in walk order.
    # The journal identity is the pre-probe stat (P6 stat-before, same
    # discipline as the shared cache): a file that changes mid-probe is
    # journaled with the stat the probe started from, so the next run sees the
    # mismatch and reprocesses instead of reusing a torn probe.
    items: list = [None] * len(entries)
    by_pos = {}
    probe_args = []  # (pos, i, root, kind, p): units the pool must probe
    reused = restatted = 0
    max_ns = 0
    for pos, (i, root, kind, p) in enumerate(entries):
        rel = os.path.relpath(p, root)
        if kind == "file":
            ident = ml.file_ident(p)
            if ident is None:  # vanished between walk and probe: probe it, never journal it
                size, mtime_ns = pre[p][1].st_size, pre[p][1].st_mtime_ns
                ident = (os.path.realpath(p), size, mtime_ns, 0, 0, 0)
            size, mtime_ns = ident[1], ident[2]
            if mtime_ns and mtime_ns > max_ns:
                max_ns = mtime_ns
        else:
            size, mtime_ns, ident = None, None, None
        rec = prev.get((root, rel, kind))
        # --since: re-probe hits touched after the cutoff (bounded rescan);
        # older hits stay reused, misses always probe.
        forced = (incremental and incr_since_ns is not None and mtime_ns is not None
                  and mtime_ns > incr_since_ns)
        if rec is not None and journal_reusable(rec, kind, size, mtime_ns) and not forced:
            # Plain (non-expansion) journal line: dict item. N0 expansions
            # journal one line per member (a list is never stored as `item`,
            # so there is nothing else to restore here).
            items[pos] = copy.deepcopy(rec["item"])
            reused += 1
        else:
            if rec is not None or (root, rel, kind) in last_any:
                restatted += 1
            by_pos[pos] = (rel, size, mtime_ns, ident)
            probe_args.append((pos, i, root, kind, p))

    def drain(resolve):
        """Collect probed units in walk order: journal append + tick per unit.

        probe_one returns one item, or a list when an N0 holdback expands to
        the whole capture unit (the listed walk entry plus same-stem stills,
        which walk() never yields as video files).
        """
        for n, (i, root, kind, p) in enumerate(entries, 1):
            pp.tick(n)
            pos = n - 1
            if items[pos] is None:
                rel, size, mtime_ns, ident = by_pos[pos]
                got = resolve(pos, i, root, kind, p)
                if isinstance(got, list):
                    # N0 expansion: the walk entry plus its listed stills.
                    # Journal every member under its OWN src (one line per
                    # member, each with its own stat + P6 identity), so
                    # resume keys, --since cutoffs and failure accounting
                    # treat each member independently. The still is stat'ed
                    # here: stills are never walk entries, so the resume
                    # loop never stat'ed them. A rerun with the same
                    # settings re-probes N0 lines anyway (VOLATILE).
                    for x in got:
                        xi = ml.file_ident(os.path.join(root, x["src"]))
                        if xi is None:  # vanished between probe and journal
                            append_unit_record(jf, root, x["src"], "file", size, mtime_ns, shash, x)
                        else:
                            append_unit_record(jf, root, x["src"], "file", xi[1], xi[2], shash, x,
                                               xi[0], xi[3], xi[4], xi[5])
                    items[pos] = got
                else:
                    items[pos] = got
                    if ident is not None:
                        append_unit_record(jf, root, rel, kind, size, mtime_ns, shash, items[pos],
                                           ident[0], ident[3], ident[4], ident[5])
                    else:
                        append_unit_record(jf, root, rel, kind, size, mtime_ns, shash, items[pos])
            if fail_after and n >= fail_after:
                raise KeyboardInterrupt("%s=%d reached" % (FAIL_AFTER_ENV, fail_after))

    jf = open(jpath, "a", encoding="utf-8")
    ex = None
    try:
        pp = _Progress(prog, "scan 3/4 probe", len(entries))
        with _phase(prog, "scan 3/4 probe"):
            if jobs > 1 and len(probe_args) > 1:
                # CTRL-C-POOLS #239: the pool is created OUTSIDE the try whose
                # __exit__/shutdown would otherwise wait for every queued
                # future. On Ctrl+C we cancel + shut down WITHOUT waiting, so
                # exit 130 is prompt (< 2 s); the journal keeps the units
                # drained so far, in walk order.
                ex = ThreadPoolExecutor(max_workers=min(jobs, len(probe_args)),
                                        thread_name_prefix="probe")
                try:
                    futs = {pos: ex.submit(probe_one, i, root, kind, p)
                            for pos, i, root, kind, p in probe_args}
                    drain(lambda pos, i, root, kind, p: futs[pos].result())
                except KeyboardInterrupt:
                    # CTRL-C-POOLS #239: cancel + shut down WITHOUT waiting -
                    # the with-statement __exit__ would join every queued
                    # future. Swallowed here: the outer handler commits the
                    # shared cache, closes the journal and re-raises.
                    try:
                        ex.shutdown(wait=False, cancel_futures=True)
                    except Exception:
                        pass
                    ex = None
                    raise
                finally:
                    if ex is not None:
                        ex.shutdown(wait=True)
                    ex = None
            else:
                drain(lambda _pos, i, root, kind, p: probe_one(i, root, kind, p))
    except KeyboardInterrupt:
        if ex is not None:
            try:
                ex.shutdown(wait=False, cancel_futures=True)
            except Exception:
                pass
            ex = None
        if cache is not None:  # keep the shared-cache rows probed so far
            with contextlib.suppress(Exception):
                cache.commit()
                cache.close()
        raise
    finally:
        if ex is not None:
            ex.shutdown(wait=True)
            ex = None
        with contextlib.suppress(OSError):
            jf.close()
    if prog and (reused or restatted):
        _stderr("[scan 3/4] resume: %d reused, %d reprocessed (changed file or settings)" % (reused, restatted))

    # Flatten N0 unit expansions (a listed entry's probe_one may return the
    # unit's items as a list) in walk order, then number them. N0 lines are
    # VOLATILE (never journal-reused), so a rerun always re-probes them.
    flat = []
    for it in items:
        flat.extend(it if isinstance(it, list) else [it])
    items = flat
    for n, it in enumerate(items, 1):
        it["id"] = "%06d" % n
    if cache is not None:
        pruned = cache.prune(roots)
        cache.commit()
        if prog:  # stderr is the progress channel: --progress off silences this too
            print("content cache: sha256 %d hits %d misses, exiftool %d hits %d misses, pruned %d (%s)"
                  % (cache.hits("sha256"), cache.misses("sha256"), cache.hits("exiftool"),
                     cache.misses("exiftool"), pruned, a.cache), file=sys.stderr)
        cache.close()
    plan = {"version": PLAN_VERSION,
            "created": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "tool_versions": versions, "settings": st,
            "roots": roots, "references": refs, "items": items}
    if trash_info["folders"]:
        plan["takeout_trash"] = trash_info
    if system_info["folders"]:
        plan["system_dirs"] = system_info
    if incremental:
        # Complete outputs, like a full run: only new/modified units were
        # probed at full cost, the rest came from the journal/cache.
        plan["incremental"] = {"mode": "incremental",
                               "since": getattr(a, "since", None),
                               "since_ns": incr_since_ns,
                               "reused": reused, "processed": len(entries) - reused,
                               "state_file": incr_path, "max_ns": max_ns or None}
    return plan


def _finish(item, d):
    item.update({"class": d.cls, "rule": d.rule, "reason": d.reason,
                 "planned_changes": d.planned_changes, "planned_losses": d.planned_losses,
                 "flags": d.flags})
    if d.profile:
        item["profile"] = d.profile
    return item


# --------------------------------------------------------------------------- reports
CLASSES = ["never", "keep", "remux", "reencode", "review", "repair-first"]


def _existing_path(path):
    cur = os.path.abspath(path)
    while not os.path.exists(cur):
        parent = os.path.dirname(cur)
        if parent == cur:
            break
        cur = parent
    return cur


def _same_vol(a, b):
    try:
        return os.stat(_existing_path(a)).st_dev == os.stat(_existing_path(b)).st_dev
    except OSError:
        return os.path.splitdrive(os.path.abspath(a))[0].lower() == \
            os.path.splitdrive(os.path.abspath(b))[0].lower()


# --------------------------------------------------------------------------- growth forecast
# #597: expected output/source size ratio for a re-encode to H.264 (compat
# profile, preset slow, CRF 18 / 17 for height <= 576), by source codec.
# Measured on synthetic fixtures (testsrc2/mandelbrot/life/cellauto, 640x360
# and 1280x720, 5 s) and anchored on the field sample in #597: 15,136 VP9
# Takeout files re-encoded on CPU gave ~2.0x (23/40 rejected by the >2.0x
# guard, 2.0-3.1x); NVENC gave a median 2.4x (9/16 >2x). The range is the
# honest spread, not a guarantee: source bitrate/content dominate. Unknown
# codecs use the default (1.0x, 0.5-2.0x). E2 (--recompress) and remux are
# estimated as the source size. Factors and limits are documented in
# references/quality.md ("Size growth forecast").
GROWTH_GUARD_RATIO = 2.0
HWACCEL_GROWTH_MULT = 1.2
GROWTH_FACTORS = {
    "vp9": {"factor": 2.0, "low": 1.3, "high": 3.1, "reject_share": 0.575},
    "av1": {"factor": 1.7, "low": 1.2, "high": 2.6, "reject_share": 0.25},
    "hevc": {"factor": 1.6, "low": 1.1, "high": 2.6, "reject_share": 0.25},
    "vp8": {"factor": 2.2, "low": 1.4, "high": 4.0, "reject_share": 0.50},
    "mpeg2video": {"factor": 1.0, "low": 0.5, "high": 2.0, "reject_share": 0.05},
    "mpeg4": {"factor": 0.7, "low": 0.3, "high": 1.5, "reject_share": 0.0},
}
GROWTH_FACTOR_DEFAULT = {"factor": 1.0, "low": 0.5, "high": 2.0, "reject_share": 0.05}
# #670: factors keyed by target profile; the compat table above is unchanged.
# HEVC (libx265 preset slow CRF 20) measured on the #597 synthetic suite
# (testsrc2/mandelbrot/life/cellauto, 640x360 and 1280x720, 5 s; VP9 CRF 38 /
# SVT-AV1 CRF 38; ffmpeg 7.1.5, libx265): paired HEVC/H.264 output ratio
# median 0.88 for VP9 (0.65-1.00) and 0.94 for AV1 (0.63-1.04). The hevc
# rows scale the compat point/range/reject_share by those medians (first-order
# estimate; see references/quality.md). Only vp9/av1 were measured; other
# source codecs fall back to the compat row until calibrated.
GROWTH_HEVC_FACTORS = {
    "vp9": {"factor": 1.8, "low": 1.1, "high": 2.7, "reject_share": 0.51},
    "av1": {"factor": 1.6, "low": 1.1, "high": 2.4, "reject_share": 0.23},
}
GROWTH_PROFILES = {"compat": GROWTH_FACTORS, "hevc": GROWTH_HEVC_FACTORS}
HEVC_TIP_MIN_SHARE = 0.20


def _growth_entry(codec, hwaccel, profile="compat"):
    codec = (codec or "").lower()
    profile = (profile or "compat").lower()
    table = GROWTH_PROFILES.get(profile) or GROWTH_FACTORS
    base = table.get(codec)
    if base is None:
        base = GROWTH_FACTORS.get(codec, GROWTH_FACTOR_DEFAULT)
    factor = float(base["factor"])
    low = float(base["low"])
    high = float(base["high"])
    if hwaccel and hwaccel not in ("off", None):
        # #597 field sample: NVENC median 2.4x vs CPU ~2.0x.
        factor *= HWACCEL_GROWTH_MULT
        high *= HWACCEL_GROWTH_MULT
    return {"factor": factor, "low": low, "high": high,
            "reject_share": float(base["reject_share"])}


def _growth_item_profile(item, plan_profile):
    return (item.get("profile") or plan_profile or "compat").lower()


def _build_growth_forecast(plan, profile_override=None):
    """Forecast body (#597/#670); returns (forecast dict, raw expected rejections).

    Factors are keyed by (source codec, target profile): the item's target
    profile (item["profile"], e.g. forced hevc for HDR/10-bit) picks the row.
    The plan settings profile is the default; mixed plans keep the composite
    codec key "codec@profile" for items targeting a non-default profile, while
    the common uniform case keeps the legacy bare codec key.
    """
    settings = plan.get("settings") or {}
    hwaccel = settings.get("hwaccel") or "off"
    plan_profile = (settings.get("profile") or "compat").lower()
    default_profile = (profile_override or plan_profile).lower()
    override = (profile_override or "").lower() or None
    items = plan.get("items") or []
    codecs = {}
    src_bytes = out_bytes = low_bytes = high_bytes = 0
    work_n = reencode_n = reject_candidates = reject_at_risk = 0
    reject_expected = 0.0
    for it in items:
        if not isinstance(it, dict):
            continue
        cls = it.get("class")
        if cls not in ("remux", "reencode"):
            continue
        work_n += 1
        try:
            size = int(it.get("size") or 0)
        except (TypeError, ValueError):
            size = 0
        if cls == "remux":
            est = low = high = size
        else:
            reencode_n += 1
            item_prof = _growth_item_profile(it, plan_profile)
            if override and item_prof == plan_profile:
                item_prof = override
            codec = ((it.get("video") or {}).get("codec_name") or "unknown").lower()
            key = codec if item_prof == plan_profile else "%s@%s" % (codec, item_prof)
            ent = codecs.get(key)
            if ent is None:
                ent = codecs[key] = dict(_growth_entry(codec, hwaccel, item_prof),
                                         items=0, src_bytes=0, out_bytes=0,
                                         low_bytes=0, high_bytes=0,
                                         reject_expected=0.0)
            ent["items"] += 1
            ent["src_bytes"] += size
            est = int(round(size * ent["factor"]))
            low = int(round(size * ent["low"]))
            high = int(round(size * ent["high"]))
            ent["out_bytes"] += est
            ent["low_bytes"] += low
            ent["high_bytes"] += high
            if it.get("rule") == "E1":
                reject_candidates += 1
                if ent["high"] > GROWTH_GUARD_RATIO:
                    reject_at_risk += 1
                ent["reject_expected"] += ent["reject_share"]
                reject_expected += ent["reject_share"]
        src_bytes += size
        out_bytes += est
        low_bytes += low
        high_bytes += high
    for ent in codecs.values():
        ent["reject_expected"] = int(ent["reject_expected"] + 0.5)
    fc = {"estimate": True, "guard_ratio": GROWTH_GUARD_RATIO,
          "hwaccel": hwaccel, "codecs": codecs,
          "default": _growth_entry("unknown", hwaccel, default_profile),
          "items": work_n, "reencode_items": reencode_n,
          "reject_candidates": reject_candidates,
          "reject_at_risk": reject_at_risk,
          "reject_expected": int(reject_expected + 0.5),
          "src_bytes": src_bytes, "output_bytes": out_bytes,
          "output_low_bytes": low_bytes, "output_high_bytes": high_bytes,
          "net_bytes": out_bytes - src_bytes,
          "net_low_bytes": low_bytes - src_bytes,
          "net_high_bytes": high_bytes - src_bytes}
    return fc, reject_expected


def _hevc_tip(plan, fc, raw_expected):
    """#670: suggestion info when compat risk is high and HEVC lowers it."""
    settings = plan.get("settings") or {}
    if (settings.get("profile") or "compat").lower() == "hevc":
        return None
    n = fc.get("reject_candidates") or 0
    if not n:
        return None
    cur_share = float(raw_expected) / float(n)
    if cur_share <= HEVC_TIP_MIN_SHARE:
        return None
    hfc, hraw = _build_growth_forecast(plan, profile_override="hevc")
    hn = hfc.get("reject_candidates") or 0
    if not hn:
        return None
    hevc_share = float(hraw) / float(hn)
    if hevc_share >= cur_share:
        return None
    re_src = sum(int(e.get("src_bytes") or 0)
                 for e in (hfc.get("codecs") or {}).values())
    re_out = sum(int(e.get("out_bytes") or 0)
                 for e in (hfc.get("codecs") or {}).values())
    ratio = (re_out / float(re_src)) if re_src else float(
        (hfc.get("default") or {}).get("factor", 1.0))
    return {"ratio": round(ratio, 2),
            "rejections": int(hfc.get("reject_expected") or 0),
            "reject_share": round(hevc_share, 3),
            "current_reject_share": round(cur_share, 3)}


def hevc_tip_line(plan, tip):
    """Shared text for summary/report/dry-run/consolidate/space-plan.

    growth_forecast stores the formatted line inside hevc_tip so every reader
    (media-convert, consolidate, space_plan) prints the exact same text.
    """
    if isinstance(tip.get("line"), str) and tip["line"]:
        return tip["line"]
    st = plan.get("settings") or {}
    return ("tip: --profile hevc (Apple-native) forecasts ~%.1fx, ~%d rejections "
            "(trade-off: less universal outside Apple devices/older players; "
            "HEVC CRF %s quality policy unchanged; low-confidence 5 s synthetic "
            "estimate; rescan with --profile hevc)"
            % (float(tip.get("ratio", 1.0)), int(tip.get("rejections", 0)),
               st.get("crf_hevc", 20)))


def hevc_tip_info(plan, fc=None):
    """Stored tip only (#670): older compat plans have no tip in any tool."""
    if not isinstance(fc, dict) or "codecs" not in fc:
        fc = ensure_growth_forecast(plan)
    tip = fc.get("hevc_tip")
    return tip if isinstance(tip, dict) else None


def growth_forecast(plan):
    """Structured per-codec growth forecast for the plan (#597/#670).

    Estimate only: factors are empirical (see GROWTH_FACTORS / GROWTH_HEVC_FACTORS).
    Remux items copy the video stream, so their output is the source size;
    re-encode items use the (source codec, target profile) factor. Rejection
    risk counts E1 items (the >2.0x growth guard; E2 has its own min-saving keep
    rule) whose factor's measured share exceeded 2x. For a compat plan whose
    forecast rejection share is high (>20%) and whose HEVC forecast lowers it,
    the dict records `hevc_tip` for the summary/dry-run suggestion.
    """
    settings = plan.get("settings") or {}
    fc, raw = _build_growth_forecast(plan)
    plan_profile = (settings.get("profile") or "compat").lower()
    if plan_profile == "hevc":
        fc["profile"] = "hevc"  # #670: distinguishes the fixed HEVC forecast
    tip = _hevc_tip(plan, fc, raw)
    if tip:
        tip["line"] = hevc_tip_line(plan, tip)
        fc["hevc_tip"] = tip
    return fc


def ensure_growth_forecast(plan):
    fc = plan.get("growth_forecast")
    prof = ((plan.get("settings") or {}).get("profile") or "compat").lower()
    stale = not isinstance(fc, dict) or "codecs" not in fc
    if not stale and prof == "hevc" and fc.get("profile") != "hevc":
        stale = True  # pre-#670 HEVC plan stored the compat-profile factors
    if not stale:
        # pre-#670 mixed plans (compat + forced HEVC 10-bit/HDR) merged the
        # forced items into the compat codec entry; recompute to split them.
        codecs = fc.get("codecs") or {}
        for it in plan.get("items") or []:
            if not isinstance(it, dict) or it.get("class") != "reencode":
                continue
            ip = (it.get("profile") or prof).lower()
            if ip == prof:
                continue
            codec = ((it.get("video") or {}).get("codec_name") or "unknown").lower()
            if "%s@%s" % (codec, ip) not in codecs:
                stale = True
                break
    if stale:
        fc = growth_forecast(plan)
        plan["growth_forecast"] = fc
    return fc


def growth_item_entry(item, fc, plan_profile="compat"):
    """Effective forecast entry for one item (None for remux/non-work)."""
    if item.get("class") != "reencode":
        return None
    codec = ((item.get("video") or {}).get("codec_name") or "unknown").lower()
    codecs = fc.get("codecs") or {}
    prof = _growth_item_profile(item, plan_profile)
    ent = None
    if prof != (plan_profile or "compat").lower():
        ent = codecs.get("%s@%s" % (codec, prof))
    if ent is None:
        ent = codecs.get(codec)
    return ent or fc.get("default") or GROWTH_FACTOR_DEFAULT


def growth_risk_item(item, fc, plan_profile="compat"):
    """True when the item's forecast range can exceed the 2.0x growth guard."""
    if item.get("class") != "reencode" or item.get("rule") != "E1":
        return False
    ent = growth_item_entry(item, fc, plan_profile)
    return bool(ent) and float(ent.get("high", 0)) > float(
        fc.get("guard_ratio") or GROWTH_GUARD_RATIO)


def _gib(n):
    return (n or 0) / float(2 ** 30)


def growth_forecast_lines(plan, accept_growth=False, skip_growth_risk=False):
    """Human lines for summary/dry-run: per-codec estimate + rejection risk."""
    fc = ensure_growth_forecast(plan)
    if not fc.get("reencode_items"):
        return []
    lines = ["growth forecast (estimate; output/input ratio by source codec; actual output varies):"]
    for codec in sorted(fc.get("codecs", {})):
        ent = fc["codecs"][codec]
        lines.append(
            "  %s: %d item(s), %.2f GiB -> ~%.2f GiB (range %.2f-%.2f GiB; ~%.1fx, range %.1f-%.1fx)" % (
                codec, ent.get("items", 0), _gib(ent.get("src_bytes", 0)),
                _gib(ent.get("out_bytes", 0)), _gib(ent.get("low_bytes", 0)),
                _gib(ent.get("high_bytes", 0)), ent.get("factor", 1.0),
                ent.get("low", 1.0), ent.get("high", 1.0)))
    if fc.get("hwaccel") == "hybrid":
        lines.append("  hybrid encode: CPU + GPU pools share one queue; GPU-routed items use "
                     "hardware encoding (higher size/quality trade-off, NVENC field median "
                     "2.4x vs CPU ~2.0x); --gpu-jobs N and --hybrid-route large control it")
    elif fc.get("hwaccel") and fc.get("hwaccel") != "off":
        lines.append("  hardware encode (%s): +%.0f%% growth assumed (NVENC field median 2.4x vs CPU ~2.0x)"
                     % (fc["hwaccel"], (HWACCEL_GROWTH_MULT - 1.0) * 100))
    n = fc.get("reject_candidates", 0)
    exp = fc.get("reject_expected", 0)
    risk = fc.get("reject_at_risk", 0)
    gr = fc.get("guard_ratio", GROWTH_GUARD_RATIO)
    if accept_growth:
        lines.append("growth guard (>%.1fx): --accept-growth is set: ~%d of %d re-encode item(s) "
                     "above %.1fx will be applied instead of rejected (estimate)" % (gr, exp, n, gr))
    elif skip_growth_risk:
        lines.append("growth guard (>%.1fx): --skip-growth-risk is set: %d of %d re-encode item(s) "
                     "whose forecast range may exceed %.1fx will be skipped before encoding (estimate)"
                     % (gr, risk, n, gr))
    elif n:
        lines.append("growth guard (>%.1fx): ~%d of %d re-encode item(s) estimated to be rejected "
                     "(estimate; up to %d could exceed %.1fx); --accept-growth applies them, "
                     "--skip-growth-risk skips them, or skip the stage" % (gr, exp, n, risk, gr))
    plan_profile = ((plan.get("settings") or {}).get("profile") or "compat").lower()
    uncal = []
    for key in sorted(fc.get("codecs", {})):
        base_codec, _, target = key.partition("@")
        target = target or plan_profile
        if target == "hevc" and base_codec not in GROWTH_HEVC_FACTORS:
            uncal.append(base_codec)
    if uncal:
        lines.append("  note: no HEVC calibration for %s; compat factors used as a "
                     "conservative fallback" % ", ".join(sorted(set(uncal))))
    tip = hevc_tip_info(plan, fc)
    if tip:
        lines.append(hevc_tip_line(plan, tip))
    return lines


def space_forecast_lines(plan, same_volume_fn=None):
    """Disk forecast from the plan (counts/bytes only, no file names).

    replace + backup on the same volume: new bytes are the converted outputs
    (forecast by source codec, #597; estimate only) plus the biggest temp file.
    replace + backup on another volume: the originals are copied to that backup
    volume, plus the biggest temp on the target. Also reports the space after
    release (backups removed, converted files stay) with an honest range and
    the growth-guard rejection risk.
    """
    same_volume_fn = same_volume_fn or _same_vol
    s = plan.get("settings") or {}
    roots = plan.get("roots") or []
    work = [i for i in plan.get("items", []) if i.get("class") in ("remux", "reencode")]
    if not work:
        return []
    fc = ensure_growth_forecast(plan)
    mode = s.get("output", "replace")
    plan_profile = s.get("profile") or "compat"

    def item_bytes(it):
        size = it.get("size") or 0
        ent = growth_item_entry(it, fc, plan_profile)
        if ent is None:
            return size, size, size
        return (int(round(size * ent["factor"])), int(round(size * ent["low"])),
                int(round(size * ent["high"])))

    if mode != "replace":
        total = total_low = total_high = 0
        for it in work:
            est, low, high = item_bytes(it)
            total += est
            total_low += low
            total_high += high
        return ["space forecast (beside): %.2f GiB of new outputs (range %.2f-%.2f GiB; "
                "originals kept; estimate)" % (_gib(total), _gib(total_low), _gib(total_high)),
                "space after release: not applicable (beside keeps originals; nothing to release)"] \
            + growth_forecast_lines(plan)
    configured = s.get("backup_dir") or "media-convert-backup"
    same_n, same_out, same_max = 0, 0, 0
    other_n, other_src, other_max, other_growth = 0, 0, 0, 0
    total_out = total_src = total_low = total_high = 0
    for it in work:
        size = it.get("size") or 0
        est, low, high = item_bytes(it)
        try:
            root = roots[it.get("root", 0)]
        except (IndexError, TypeError):
            continue
        if os.path.isabs(configured):
            bdir = configured
        else:
            bdir = os.path.join(root, configured)
        total_out += est
        total_low += low
        total_high += high
        total_src += size
        if same_volume_fn(root, bdir):
            same_n += 1
            same_out += est
            same_max = max(same_max, est)
        else:
            other_n += 1
            other_src += size
            other_max = max(other_max, est)
            other_growth += max(0, est - size)
    lines = []
    if same_n:
        need = same_out + same_max
        lines.append("space forecast (same-volume backup): %.2f GiB = %.2f GiB estimated outputs "
                     "+ %.2f GiB biggest temp" % (need / 2 ** 30, same_out / 2 ** 30, same_max / 2 ** 30))
    if other_n:
        lines.append("space forecast (other-volume backup): %.2f GiB of originals on the backup volume "
                     "(+ %.2f GiB biggest temp on the target%s)"
                     % (other_src / 2 ** 30, other_max / 2 ** 30,
                        ", + %.2f GiB output growth" % (other_growth / 2 ** 30) if other_growth else ""))
    net = total_out - total_src
    net_low = total_low - total_src
    net_high = total_high - total_src
    lines.append("space after release: %.2f GiB estimated outputs remain (range %.2f-%.2f GiB), "
                 "%.2f GiB originals released; net target usage ~%+.2f GiB "
                 "(range %+.2f to %+.2f GiB; estimate, not a guarantee)"
                 % (total_out / 2 ** 30, total_low / 2 ** 30, total_high / 2 ** 30,
                    total_src / 2 ** 30, net / 2 ** 30, net_low / 2 ** 30, net_high / 2 ** 30))
    lines += growth_forecast_lines(plan)
    return lines


def summary_lines(plan, after_apply=False, terminal=None):
    """Shared scan-summary block (C05): one helper, no drift between report.html and summary.txt.

    terminal (C05-15): {status: count} of the apply journal's terminal records;
    when given with after_apply, the summary shows final outcomes, not just
    the planned classes."""
    items = plan["items"]
    by_cls = {c: [i for i in items if i["class"] == c] for c in CLASSES}
    by_rule = {}
    for it in items:
        by_rule[it["rule"]] = by_rule.get(it["rule"], 0) + 1
    work = [i for i in items if i["class"] in ("remux", "reencode")]
    work_bytes = sum(i["size"] or 0 for i in work)
    re_secs = sum((i["video"] or {}).get("duration") or 0 for i in by_cls["reencode"])
    s = plan["settings"]
    if after_apply:
        lines = ["media-convert scan summary (after apply; per-item results in the quality column below)"]
    else:
        lines = ["media-convert scan summary (read-only plan; nothing was changed)"]
    lines += ["files considered: %d" % len(items), ""]
    lines += ["%-13s %d" % (c, len(by_cls[c])) for c in CLASSES]
    n_excl = sum(1 for it in items if it["rule"] == "N0")
    if n_excl:
        lines += ["excluded via --exclude-list: %d (repair-first: fix with media-repair first)" % n_excl]
    tt_line = ml.takeout_trash_line(plan.get("takeout_trash"))
    if tt_line:
        lines += [tt_line]
    system_line = ml.system_dir_line(plan.get("system_dirs"))
    if system_line:
        lines += [system_line]
    if s.get("exclude_list") and s.get("exclude_list_unmatched"):
        lines += ["WARNING: %d --exclude-list entrie(s) matched nothing "
                  "(see plan.json settings exclude_list_unmatched)" % s["exclude_list_unmatched"]]
    lines += ["", "by rule: " + ", ".join("%s=%d" % kv for kv in sorted(by_rule.items())), "",
              "to write: %d files, %.2f GiB; re-encode media time: %.1f h" % (
                  len(work), work_bytes / 2 ** 30, re_secs / 3600.0)]
    lines += space_forecast_lines(plan)
    lines += [
              "settings: profile=%s output=%s deinterlace=%s ac3=%s quality warnings=%s hwaccel=%s preset=%s crf=%s/%s/%s min_saving=%.2f" % (
                  s["profile"], s["output"], s["deinterlace"], s["ac3"], s["quality_warning_policy"],
                  s.get("hwaccel", "off"), s["preset"], s["crf_h264_sd"], s["crf_h264"], s["crf_hevc"],
                  s["min_saving"]),
              "quality thresholds (PROVISIONAL, audit A03): " + ", ".join(
                  "%s WARN<%s%s" % (k, (s.get("thresholds") or {}).get(k, {}).get("warn"),
                                     ("/floor %s" % (s.get("thresholds") or {}).get(k, {}).get("fail"))
                                     if (s.get("thresholds") or {}).get(k, {}).get("fail") is not None else "")
                  for k in ("ssim_mean", "psnr_mean", "psnr_p1")),
              "next: review report.html / review.csv, then run apply"]
    if after_apply and terminal:
        lines += ["outcomes: " + ", ".join("%s=%d" % kv for kv in sorted(terminal.items())) +
                  " (final status per item is in the quality column above)"]
    return lines


def quality_section_lines(plan):
    """Human-readable quality policy block (C05): thresholds from the plan settings (D4)."""
    th = (plan.get("settings") or {}).get("thresholds") or {}
    lines = ["quality (measured at apply time, full length; thresholds PROVISIONAL, calibrated in audit A03):"]
    for key, label in (("ssim_mean", "SSIM mean"), ("psnr_mean", "PSNR-Y mean"),
                       ("psnr_p1", "PSNR-Y 1% low"), ("vmaf_mean", "VMAF mean (SDR)"),
                       ("vmaf_p1", "VMAF 1% low (SDR)")):
        t = th.get(key) or {}
        lines.append("  %s: WARN below %s%s" % (label, t.get("warn"), "" if t.get("fail") is None else "; floor %s" % t.get("fail")))
    lines += ["D4: below a WARN threshold the item is still applied and the warning is listed",
              "(apply summary, quality.csv, journal); structural and metadata-parity failures still block.",
              "VMAF needs libvmaf in the selected ffmpeg, else it is recorded as 'skipped (no libvmaf)'.",
              "After apply this report shows the per-item verdict; numbers live in quality.csv",
              "and the per-frame files under metrics/."]
    return lines


def scan_time_cell(it):
    """Quality column at scan time (C05): never-touch classes will never be measured."""
    if it["class"] not in ("remux", "reencode"):
        return "n/a (class %s)" % it["class"]
    return "pending (measured at apply time)"


def render_report_html(plan, quality_map=None, terminal=None):
    """Full report.html text. quality_map {id: verdict + detail}; None = scan time.

    After apply (quality_map given) the summary block is titled "after apply" and no
    longer claims "nothing was changed"; the stale "(not part of this release)"
    parenthetical is gone in both modes (apply exists). terminal (C05-15) carries
    the apply journal's {status: count} so the summary shows final outcomes."""
    after_apply = quality_map is not None
    e = html.escape
    cols = ["id", "src", "class", "rule", "reason", "target", "profile", "size", "duration",
            "planned_changes", "planned_losses", "flags", "quality"]

    def row(it, quality_map=None):
        if quality_map is None:
            q = scan_time_cell(it)
        else:
            q = quality_map.get(it["id"], scan_time_cell(it) if it["class"] not in ("remux", "reencode") else "not run")
        return [it["id"], it["src"], it["class"], it["rule"], it["reason"], it["target"] or "",
                it["profile"] or "", it["size"] if it["size"] is not None else "",
                (it["video"] or {}).get("duration") or "", "; ".join(it["planned_changes"]),
                "; ".join(it["planned_losses"]), "; ".join(it["flags"]), q]

    lines = summary_lines(plan, after_apply=after_apply, terminal=terminal)
    items = plan["items"]
    parts = ["<!doctype html><meta charset='utf-8'><title>media-convert plan</title>",
             "<style>body{font:14px sans-serif}td,th{border:1px solid #bbb;padding:2px 6px}"
             "table{border-collapse:collapse}</style><h1>media-convert plan</h1><pre>%s</pre>"
             % e("\n".join(lines)),
             "<h2>quality</h2><pre>%s</pre>" % e("\n".join(quality_section_lines(plan))),
             "<table><tr>" + "".join("<th>%s</th>" % e(c) for c in cols) + "</tr>"]
    for it in items:
        parts.append("<tr>" + "".join("<td>%s</td>" % e(str(x)) for x in row(it, quality_map)) + "</tr>")
    parts.append("</table>")
    return "\n".join(parts), "\n".join(lines)


def write_reports(plan, out, quality_map=None):
    ml.refuse_if_photos_library(out, what="--out/plan dir")
    os.makedirs(out, exist_ok=True)
    ensure_growth_forecast(plan)
    with open(os.path.join(out, "plan.json"), "w", encoding="utf-8") as fh:
        json.dump(plan, fh, sort_keys=True, indent=1, ensure_ascii=False)
        fh.write("\n")
    cols = ["id", "src", "class", "rule", "reason", "target", "profile", "size", "duration",
            "planned_changes", "planned_losses", "flags"]

    def row(it):
        return [it["id"], it["src"], it["class"], it["rule"], it["reason"], it["target"] or "",
                it["profile"] or "", it["size"] if it["size"] is not None else "",
                (it["video"] or {}).get("duration") or "", "; ".join(it["planned_changes"]),
                "; ".join(it["planned_losses"]), "; ".join(it["flags"])]
    items = plan["items"]
    for name, sel in (("report.csv", items),
                      ("review.csv", [i for i in items if i["class"] in ("review", "repair-first")])):
        with open(os.path.join(out, name), "w", newline="", encoding="utf-8") as fh:
            w = csv.writer(fh)
            w.writerow(cols)
            for it in sel:
                w.writerow(row(it))
    lines = summary_lines(plan, after_apply=quality_map is not None)
    if plan.get("incremental"):
        # Counts only, never file names (privacy: summary.txt is pasted into PRs).
        inc = plan["incremental"]
        lines.append("incremental: %d unit(s) reused from the journal, %d probed at full cost; "
                     "pointer saved to %s"
                     % (inc["reused"], inc["processed"],
                        os.path.basename(inc["state_file"] or ml.SCAN_STATE_NAME)))
    with open(os.path.join(out, "summary.txt"), "w", encoding="utf-8") as fh:
        fh.write("\n".join(lines) + "\n")
    html_text, _ = render_report_html(plan, quality_map)
    with open(os.path.join(out, "report.html"), "w", encoding="utf-8") as fh:
        fh.write(html_text + "\n")
    return "\n".join(lines)


def main(argv=None):
    ml.fix_stdio()
    a = parse_args(sys.argv[1:] if argv is None else argv)
    if a.sdr_copy:
        # C05-16: --sdr-copy is planned, not implemented (SPEC): HDR sources
        # keep HDR. Warn loudly instead of silently producing HDR output.
        _stderr("WARNING: --sdr-copy is planned but not implemented yet: HDR sources keep HDR")
    try:
        plan = scan(a)
    except KeyboardInterrupt:
        _stderr("interrupted: progress kept in %s; re-run the same command to resume" %
                os.path.join(os.path.abspath(a.out), UNITS_JOURNAL))
        # CTRL-C-POOLS #239: threading._shutdown joins every non-daemon
        # thread at interpreter exit - pool workers sleeping in the slow
        # seam (or blocked in an ffprobe/exiftool pipe read) cannot be
        # daemonized after start (RuntimeError), so the only prompt exit is
        # os._exit: the pool is shut down without waiting, the journal and
        # the shared cache are flushed/closed above. In-process callers
        # (the test suite imports scan.main) must NOT die: return 130
        # instead of exiting when argv was passed explicitly.
        try:
            sys.stdout.flush()
        except (OSError, ValueError):
            pass
        try:
            sys.stderr.flush()
        except (OSError, ValueError):
            pass
        if argv is not None:
            return 130
        os._exit(130)
    text = write_reports(plan, a.out)
    if plan.get("incremental"):
        # State pointer for the next --incremental run (only on success: an
        # interrupted run keeps the previous pointer via its journal).
        inc = plan["incremental"]
        pointer = inc.get("max_ns") or inc.get("since_ns") or time.time_ns()
        ml.save_scan_state(inc["state_file"], "media-convert",
                           [os.path.abspath(r) for r in a.roots], pointer,
                           {"reused": inc["reused"], "processed": inc["processed"]})
    print(text)
    if getattr(a, "progress", "on") == "on":
        _stderr("[scan 4/4] write: plan.json (%d items)" % len(plan["items"]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
