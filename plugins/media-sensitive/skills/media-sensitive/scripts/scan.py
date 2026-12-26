#!/usr/bin/env python3
"""Read-only scan: flag photos/videos that MAY contain adult sexual content, for the owner to review.

Usage:
  scan.py ROOT [ROOT ...] --out OUTDIR [options]

  --out DIR            where plan.json, report.csv, report.html, summary.txt, review.csv and thumbs/
                       are written (must be OUTSIDE every scanned root; nothing is ever written
                       inside the roots)
  --min-age MIN    skip files (and their whole group) modified in the last MIN minutes (default 10)
  --cache FILE     the shared content cache (default: the shared cache under the user cache
                   dir, medialib.default_cache_path(); pass "" to disable). File hashes are
                   reused across scans - a second scan of an unchanged library re-hashes 0 files.
  --exclude-list FILE  hold back the listed files' WHOLE capture units (one path per
                       line, `#` comments allowed; a CSV with a `path` column, e.g.
                       consolidate's repair-list.csv, is accepted directly; matching is
                       NFC + case-insensitive) - e.g. repair-first files from
                       media-repair; reported as skipped with the reason. Runs AFTER
                       the Live/HEIC exclusion, so a listed still never leaks its
                       motion part into the models.
  --include-takeout-trash  also scan the Google Takeout trash folder
                       (`Takeout/Google Fotos/Lixeira` or `Google Photos/Trash`,
                       localized), skipped by default and counted in the summary
  --sensitive-at X     detector score needed for `sensitive` (default 0.60; lower = stricter)
  --review-at X        detector score needed for `review` (default 0.65)
  --no-second-opinion  run the detector alone: NOTHING can then be `sensitive` or `review` (every frame `safe`; S-TIE2 #177 cut: a missing second opinion never flags)
  --models-dir DIR     model cache (default: see fetch_models.py)
  --no-blur            UNBLURRED thumbnails in the report (prints a warning; default is medium blur)
  --even-points N       evenly spaced video instants (default 20; ignored with --dense)
  --dense RATE        dense video sampling: RATE uniform instants per second INSTEAD of
                      --even-points (scene frames are still merged the same way). Refused when
                      a video would need more than 600 dense instants (lower RATE or use the
                      default sampling). Costs ~1-3 s per frame: a 10 min video at 1/s is hours.
  --extract-batch N   video frames per ffmpeg invocation (default: all frames
                      of a video in one call when the command line fits; N
                      forces chunks of N). Frames/tensors stay byte-identical
                      for any N, so it stays out of plan.json like --jobs
                      (S-PERF #215 / SENS-SPAWN-PERF #601: one raw tensor
                      extraction per frame feeds every model)
  --infer-batch N     frames per onnxruntime session.run per model (default 32;
                      S-PERF #215: was 1 run/frame - verdicts identical for any N)
  --hwaccel NAME      opt-in ffmpeg decode acceleration (default off = CPU):
                      off, auto, cuda (NVIDIA, Linux/Windows, needs the driver),
                      d3d11va (Windows, any GPU), videotoolbox (macOS, no driver).
                      auto picks the first method for the OS, else CPU. A backend
                      runs only when `ffmpeg -hwaccels` lists it; a runtime failure
                      warns (hwaccel_fallback) and retries the frames on explicit
                      CPU. Recorded in plan.json; decode-only, so it stays out of
                      the resume journal (switching it does not discard units;
                      verdicts are identical). No install, no driver, no admin:
                      the stock ffmpeg already reports these methods.
  --scene-threshold X  ffmpeg scene-change threshold (default 0.3)
  --tz ZONE            time zone for UTC-based date sources (default: local; e.g. America/Sao_Paulo)
  --jobs N             scan N capture units in parallel (default: CPUs; 1 = serial;
                       stdout/plan.json/report.csv byte-identical for any N)
  --no-resume          ignore an existing units.jsonl and scan every unit again
                       (by default the scan resumes: units whose files are
                       untouched are reused without re-running the models)
  --incremental        process only new/modified units at full cost; the rest
                       reuses units.jsonl and the shared cache (complete
                       outputs, pointer in OUTDIR/scan-state.json)
  --since X            with --incremental (implied): re-scan journal hits with
                       any member newer than X (relative 7d/24h/30m, epoch
                       seconds, or ISO date/datetime)
  --state-file PATH    with --incremental (implied): state-pointer location
                       (default: OUTDIR/scan-state.json)
  --mock FILE          classifier scores from a JSON file (tests only; see classify.py)
  --gpu-provider NAME  opt-in onnxruntime ExecutionProvider: cpu (default),
                       auto (first available of CUDA, DirectML, CoreML, else
                       CPU), cuda (NVIDIA, Linux/Windows), dml (= directml,
                       Windows), or coreml (macOS). A requested GPU backend runs
                       only when the installed onnxruntime build provides it;
                       otherwise the scan warns and falls back to CPU. No new
                       dependency: GPU builds (e.g. onnxruntime-gpu) are never
                       required. Recorded in plan.json/units.jsonl, so changing
                       it reprocesses every unit. CI runs CPU + --mock only.
  --gpu-concurrency N  max simultaneous GPU inference runs on the shared
                       session (default 1, S-GPUMEM #223: N --jobs threads
                       infer on one CUDA context and the arena peaks with
                       concurrency, so the default is conservative - opt in
                       higher only with VRAM to spare; CPU inference is never
                       capped). Recorded in plan.json/units.jsonl.
  --gpu-mem-limit LIM  cap the CUDA arena, e.g. 8GB, 512MB or bytes (default:
                       none). The arena strategy is always kSameAsRequested on
                       CUDA (grow only by what was asked, never doubling on a
                       peak). CPU runs ignore both knobs.
  --progress on|off    stderr progress lines (default: on): `walk: N files`,
                       `exiftool: batch i/k`, per-unit `unidades: [i/N]
                       (f frames) Ts, ETA ~Ms`, plus a heartbeat every 30 s
                       inside long phases (scene decode, unit scan). Counters
                       only, never paths; stdout and plan.json are identical
                       in both modes.
  --export-review DIR  OPT-IN agent tie-break export (S06, off by default): writes size px
                       UNBLURRED hit frames + review_queue.json for `review` units where the
                       two local models genuinely disagree (one says review, the other says
                       safe; units both models find suggestive stay local). Requires
                       --tie-break-provider. Needs the local second opinion (with
                       --no-second-opinion nothing can disagree, so the queue is empty).
                       review_queue.json carries only unit ids + frame images/instants; the
                       local file paths live in review_sources.json (same folder, never send
                       it anywhere). The export folder is private: delete it after merging
                       the verdicts. DIR must be outside every scanned root, outside --out
                       and outside any *.photoslibrary; no scanned root may sit inside DIR
                       either.
  --tie-break-provider NAME  remote vision provider that will see the exported frames
                       (e.g. the host agent model). Named in the per-run consent text.
                       Blank/whitespace-only names are refused.
  --review-size N      longest side of exported tie-break frames (default 384, 16..1024;
                       smaller sources are never upscaled, output sides stay even)

Interpreter: onnxruntime has no wheel for the newest Python versions, so the scan re-runs itself with
$MEDIA_SENSITIVE_PYTHON if set, else with the skill venv created by the doctor
(<user cache>/media-sensitive/venv) when the current interpreter lacks numpy/onnxruntime.

The scan never guesses: if onnxruntime/numpy or the verified models are missing it stops and prints
the commands to fix it. Local only: this script never uses the network. Never deletes, moves or
modifies a scanned file. Refuses *.photoslibrary.

Checkpoint + resume: every scanned capture unit is appended to units.jsonl in
--out (one JSON line per unit, flushed and fsynced, so killing the scan loses
at most the units still in flight). Re-running the same command reuses the
journal lines whose files are untouched (same paths, sizes and mtimes) and
whose inference settings match (thresholds, second opinion, sampling, blur,
time zone, GPU provider/memory, models) - compared by effective behaviour, so
a journal written before a newer setting existed still resumes when the
current run uses that setting's default; anything else is rescanned. A Ctrl+C closes the journal
cleanly and the next run continues; a changed threshold reprocesses every unit
with a warning. Interrupting mid-run and resuming produces byte-identical
plan.json/report.csv to the uninterrupted run, for any --jobs N. On success
the journal is compacted (atomic rewrite) to exactly the reported units.

Incremental (issue #205): `--incremental` scans only new/modified units at
full cost - everything else reuses the journal above and the shared cache.
Outputs stay complete; the run additionally records a top-level
`plan.json: incremental` block {mode/since/reused/processed}, a summary
line, and the state pointer in OUTDIR/scan-state.json (or --state-file).
`--since 7d|2026-11-01|1700000000` bounds the rescan: journal hits with any
member newer than the cutoff are re-scanned, older hits stay reused. New
paths are always scanned even when their mtime predates the pointer (Takeout
extraction preserves old dates: the journal seen-set, not the mtime,
decides "new"). Full scans stay the default: without --incremental nothing
changes (no state file, no new plan keys, byte-identical outputs).
"""
import argparse
import csv
import errno
import hashlib
import html
import json
import os
import re
import secrets
import shutil
import stat
import sys
import tempfile
import threading
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed

JOURNAL_NAME = "units.jsonl"
JOURNAL_SCHEMA = 2  # 2: file records carry the full P6 identity
                    # (realpath+size+mtime_ns+ctime_ns+ino+dev); older journals
                    # are reprocessed from scratch via the header check.
# Exit code of the MEDIA_SENSITIVE_FAIL_AFTER test hook (simulated kill
# mid-run: no cleanup, no outputs, journal left as-is for the resume run).
FAIL_EXIT = 42

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import classify  # noqa: E402
import exclusion  # noqa: E402
import frames as fr  # noqa: E402
import medialib as ml  # noqa: E402
import tiers  # noqa: E402

VERSION = "2.0.16"
SKIP_DIRS = {".git", "@eaDir", ".Trash", ".Trashes", ".Spotlight-V100", ".fseventsd",
             "_revisar", "_duplicados", "_sensivel", "_social_stamp", "_declutter",
             "media-repair-backup"}

EXIFTOOL_PROGRESS_BATCH = 100  # files per `exiftool: batch i/k` line (reporting only)
HEARTBEAT_EVERY_S = 30.0  # heartbeat cadence inside long phases (S-PROG)
HEARTBEAT_ENV = "MEDIA_SENSITIVE_HEARTBEAT_S"  # tests: override the cadence
WORK_PREFIX = "media-sensitive-"  # upload-safe temp dirs; startup cleans stale ones (#628)
OWNER_FILE = ".owner.json"  # pid + started + token inside each work dir (#628)


def _fmt_dur(s):
    """Compact duration for ETA lines: 45s, 3m10s, 1h02m (always after `~`)."""
    s = max(0.0, float(s))
    if s < 60:
        return "%ds" % int(round(s))
    if s < 3600:
        m = int(s // 60)
        return "%dm%02ds" % (m, int(round(s - m * 60)))
    h = int(s // 3600)
    return "%dh%02dm" % (h, int(round((s - h * 3600) / 60)))


def _heartbeat_interval():
    try:
        v = float(os.environ.get(HEARTBEAT_ENV, "") or 0)
    except ValueError:
        return HEARTBEAT_EVERY_S
    return v if v > 0 else HEARTBEAT_EVERY_S


class _Progress:
    """stderr-only progress (S-PROG): counters and durations, never paths (P12).

    stdout and plan.json are untouched, so `--progress on` and `off` produce
    byte-identical results. On a tty the current line is redrawn (`\\r`); anywhere
    else (pipes, logs, CI) every update is a plain `\\n` line - never `\\r`/ANSI.
    """

    def __init__(self, enabled):
        self.enabled = enabled
        try:
            self.tty = sys.stderr.isatty()
        except Exception:
            self.tty = False
        self.state = ""
        self._hb = None

    def _emit(self, msg):
        if not self.enabled:
            return
        try:
            if self.tty:
                sys.stderr.write("\r" + msg + "\x1b[K")
            else:
                sys.stderr.write(msg + "\n")
            sys.stderr.flush()
        except (OSError, ValueError):
            pass

    def walk(self, n):
        self._emit("walk: %d files" % n)

    def batch(self, phase, i, n):
        self._emit("%s: batch %d/%d" % (phase, i, n))

    def unit(self, i, n, frames, t0):
        self.state = "[%d/%d]" % (i, n)
        el = time.time() - t0
        if i > 0 and n > 0:
            eta = el / i * (n - i)
            self._emit("unidades: [%d/%d] (%d frames) %.1fs, ETA ~%s" % (i, n, frames, el, _fmt_dur(eta)))
        else:
            self._emit("unidades: [%d/%d] (%d frames) %.1fs, ETA ~?" % (i, n, frames, el))

    def heartbeat_start(self, label, interval=None):
        if not self.enabled:
            return
        secs = interval if interval else _heartbeat_interval()
        if not secs or secs <= 0:
            return
        stop = threading.Event()
        t0 = time.time()

        def loop():
            while not stop.wait(secs):
                state = (" %s" % self.state) if self.state else ""
                self._emit("heartbeat: %s%s, %s elapsed" % (label, state, _fmt_dur(time.time() - t0)))

        th = threading.Thread(target=loop, daemon=True)
        self._hb = (th, stop)
        th.start()

    def heartbeat_stop(self):
        hb, self._hb = self._hb, None
        if hb:
            th, stop = hb
            stop.set()
            th.join(timeout=10)

    def done(self, n, t0):
        self.state = ""
        self._emit("done: %d units, %s total" % (n, _fmt_dur(time.time() - t0)))

    def close(self):
        if self.enabled and self.tty:
            try:
                sys.stderr.write("\n")
                sys.stderr.flush()
            except (OSError, ValueError):
                pass


def exiftool_batched(paths, prog=None, extra=None, cache=None, min_age_s=0):
    """ml.exiftool_json in progress-sized batches, fronted by the shared
    content cache (S-RESUME2 #202): a resume re-reads no unchanged file, so
    the exclusion phase no longer restarts `exiftool: batch 1/N` from zero.
    The merged dict is identical to a single uncached call (keyed by
    abspath), so batching + caching are reporting/storage-only. Files younger
    than min_age_s are read but never stored (shared put discipline); the
    exiftool version scopes every entry, so an upgrade re-reads. `cache=None`
    (`--cache ""`) keeps the old direct reads."""
    paths = list(paths)
    if not paths:
        return {}
    out = {}
    total = (len(paths) + EXIFTOOL_PROGRESS_BATCH - 1) // EXIFTOOL_PROGRESS_BATCH
    for i in range(total):
        part = paths[i * EXIFTOOL_PROGRESS_BATCH:(i + 1) * EXIFTOOL_PROGRESS_BATCH]
        if cache is not None:
            out.update(ml.exiftool_json_cached(cache, part, extra=extra, min_age_s=min_age_s))
        else:
            out.update(ml.exiftool_json(part, extra=extra))
        if prog is not None:
            prog.batch("exiftool", i + 1, total)
    return out


def ext_of(p):
    return os.path.splitext(p)[1].lower().lstrip(".")


def _is_fresh(path, now, min_age_s):
    """True when `path` was modified less than `min_age_s` seconds ago."""
    if not min_age_s:
        return False
    try:
        return now - os.stat(path).st_mtime < min_age_s
    except OSError:
        return False


def is_placeholder(path):
    # shared helper (#227): macOS dataless flag, Windows Cloud Files attributes
    # (st_file_attributes) or a sparse cloud stub - one gate for every OS.
    return ml.is_placeholder(path)


def in_photoslibrary(path):
    return ml.is_in_photos_library(path)


def walk(roots, skipped, include_takeout_trash=False, trash_dirs=None,
         system_dirs=None):
    """Walk with the shared link policy: symlinks/junctions never followed.

    Linked folders/junctions are pruned by medialib.walk_dirs (loops and bind
    aliases included), and a linked file is skipped via lstat - a symlink into
    a Photos library bundle is never opened, read, hashed or thumbnailed.
    A Google Takeout trash folder is pruned (recorded in `trash_dirs`) unless
    `include_takeout_trash` is true. System/recycle/snapshot folders are always
    pruned and reported in `skipped` (#646).
    """
    for root in roots:
        def skip_dir(name, full):
            if name.lower().endswith(".photoslibrary"):
                skipped.append({"path": full, "reason": "Photos library skipped (export originals first)"})
                return True
            if ml.is_system_dir_name(name):
                if system_dirs is not None:
                    system_dirs.append({
                        "path": full, "name": name,
                        "files": ml.count_dir_files(full, ml.MEDIA_EXT)})
                skipped.append({"path": full, "reason": ml.SYSTEM_DIR_REASON})
                return True
            if ml.is_takeout_trash_dir(full, root):
                if trash_dirs is not None:
                    trash_dirs.append({
                        "path": full, "name": name,
                        "files": ml.count_takeout_trash_files(full, ml.MEDIA_EXT)})
                return not include_takeout_trash
            return name in SKIP_DIRS or name.startswith(".")

        def on_prune(full, why):
            if why == "symlink":
                skipped.append({"path": full, "reason": "symlinked folder (not descended into)"})
            elif why == "junction":
                skipped.append({"path": full, "reason": "junction/mount point (not descended into)"})
            else:
                skipped.append({"path": full, "reason": "directory already visited (loop or alias, not descended into)"})

        for d, dirs, files in ml.walk_dirs(root, skip_dir=skip_dir, on_prune=on_prune):
            for f in sorted(files):
                if f.startswith("."):
                    continue
                p = os.path.join(d, f)
                try:
                    st = os.lstat(p)
                except OSError:
                    skipped.append({"path": p, "reason": "unreadable or vanished during the scan"})
                    continue
                kind = ml.link_kind(st)
                if kind:
                    skipped.append({"path": p, "reason": "%s (not followed: scan the target folder instead)" % kind})
                    continue
                if not stat.S_ISREG(st.st_mode):
                    skipped.append({"path": p, "reason": "not a regular file (fifo, socket or device: nothing to scan)"})
                    continue
                yield root, p


def sha256_of(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for b in iter(lambda: fh.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def file_rec(path, root, role, cache=None, min_age_s=0, ident=None):
    """One files[]/sidecars[] record: stat identity + SHA-256.

    `ident` (an ml.file_ident tuple) pins the recorded identity to a stat taken
    BEFORE the expensive work (P6 stat-before): the hash is always read fresh,
    but the size/mtime/ctime/inode/device describe the bytes the inference ran
    on. A file that changes mid-inference is therefore journaled with its
    pre-work identity, so the next run sees the mismatch and recomputes
    instead of reusing a torn inference. Without `ident` the current stat is
    recorded, as before.
    """
    if ident is None:
        st = os.stat(path)
        ident = (os.path.realpath(path), st.st_size, st.st_mtime_ns,
                 getattr(st, "st_ctime_ns", 0), getattr(st, "st_ino", 0),
                 getattr(st, "st_dev", 0))
    h = ml.sha256_cached(cache, path, min_age_s=min_age_s) if cache is not None else sha256_of(path)
    return {"path": path, "rel": os.path.relpath(path, root), "role": role,
            "real": ident[0], "size": ident[1], "mtime_ns": ident[2],
            "ctime_ns": ident[3], "ino": ident[4], "dev": ident[5], "sha256": h}


def stem_groups(files):
    """Group by directory + stem: used ONLY for the S09 exclusion (fail-closed).

    A file carrying a HEIC brand/extension or an Apple ContentIdentifier/MediaGroupUUID
    excludes its whole folder+stem unit (still AND motion file plus sidecars): a
    same-stem still whose own metadata carries no marker is still never analysed.
    The same rule also closes the reused-counter hole (#238): two same-stem files
    taken years apart (IMG_1234.jpg + IMG_1234.MOV, camera counter restart) share
    the stem key, so an unreadable (fresh) member holds the other one back instead
    of letting it through while its pair is still syncing. True separation of
    different captures sharing a stem belongs to the real grouping (shared capture
    builder, one unit = one capture); here fail-closed wins over precision.
    Runs on basenames (NFC + casefold), so Windows/macOS spelling variants stay
    in the same unit; the exclusion records the hit's detail on every member."""
    by_dir = defaultdict(list)
    for root, p in files:
        by_dir[os.path.dirname(p)].append((root, p))
    groups = []
    for d, items in sorted(by_dir.items()):
        names = [os.path.basename(p) for _, p in items]
        pre = ml.takeout_precompute(names)
        side = {os.path.basename(p): p for _, p in items if ext_of(p) in ml.SIDECAR_EXT}
        used = set()
        stems = defaultdict(list)
        for r, p in items:
            if ext_of(p) in ml.MEDIA_EXT:
                stems[ml.nfc(os.path.splitext(os.path.basename(p))[0]).lower()].append((r, p))
        for stem in sorted(stems):
            members = sorted(stems[stem], key=lambda rp: (ext_of(rp[1]) in ml.VIDEO_EXT,
                                                          ext_of(rp[1]) in ml.RAW_EXT, rp[1]))
            g = {"dir": d, "root": members[0][0], "members": [p for _, p in members], "sidecars": []}
            for _, p in members:
                b = os.path.basename(p)
                st = os.path.splitext(b)[0]
                for cand in (f"{st}.xmp", f"{b}.xmp", f"{st}.XMP", f"{b}.XMP", f"{st}.aae", f"{st}.AAE"):
                    if cand in side and cand not in used:
                        g["sidecars"].append(side[cand])
                        used.add(cand)
                tj = ml.takeout_json_for_precomputed(p, pre)
                if tj and tj not in used and tj in side:
                    g["sidecars"].append(side[tj])
                    used.add(tj)
            groups.append(g)
    return groups


def find_excluded(files, prog=None, cache=None, min_age_s=0, groups=None):
    """Return ([{path, rel, reason, detail}], unreadable paths). Reads metadata/headers only,
    through the shared content cache (S-RESUME2 #202) like the grouping phase.

    `groups` is a precomputed stem_groups(files): main reuses the same grouping for
    its skip expansion instead of rebuilding the Takeout index twice (#509).

    P4-CORRECT (#238): files modified in the last `min_age_s` seconds (fresh,
    still syncing/extracting) and cloud placeholders are NEVER read - not even
    for the fail-closed exclusion. Reading a fresh file would hash an unsettled
    write into the shared cache and mis-exclude (or mis-include) it; reading a
    placeholder would trigger the cloud download. They are reported via
    `unreadable` so the caller holds back their whole stem unit, exactly like a
    file whose metadata could not be verified. `roots` maps every walked path
    (media or not) so sidecar-only stems keep their rel dir.
    """
    roots = {p: r for r, p in files}
    now = time.time()
    deferred = set()
    media = []
    for _, p in files:
        if ext_of(p) not in ml.MEDIA_EXT:
            continue
        if is_placeholder(p):
            deferred.add(p)
            continue
        if _is_fresh(p, now, min_age_s):
            deferred.add(p)
            continue
        media.append(p)
    meta = exiftool_batched(media, prog, extra=["-FileType", "-MIMEType", "-ContentIdentifier", "-MediaGroupUUID"],
                            cache=cache, min_age_s=min_age_s)
    why, unreadable = {}, set(deferred)
    for p in media:
        m = meta.get(os.path.abspath(p))
        h = exclusion.heic_reason(p, m)
        if h:
            why[p] = h
        elif m is None:
            unreadable.add(p)
        elif exclusion.content_id(m):
            why[p] = "Live Photo (Apple ContentIdentifier %s)" % exclusion.content_id(m)
    # P6-CORRECT (#238): a stem unit is excluded, or held back, as a whole. A hit
    # (HEIC marker, Live Photo ID) excludes every member with the hit's detail;
    # an unreadable member (fresh file never read, placeholder never touched, or
    # metadata that could not be verified) holds back the whole unit: a reused
    # camera counter (IMG_1234.jpg settled + IMG_1234.MOV fresh, years apart)
    # must not let the settled file through while its stem pair is still syncing.
    if groups is None:
        groups = stem_groups(files)
    for g in groups:
        hit = [m for m in g["members"] if m in why]
        if not hit:
            if any(m in unreadable for m in g["members"]):
                # cannot rule out a Live pair, or a reused-counter sibling still
                # syncing: the whole stem unit waits, never half of it (#238).
                for m in g["members"]:
                    if m not in why:
                        unreadable.add(m)
            continue
        for m in g["members"] + g["sidecars"]:
            if m not in why:
                # Same folder+stem is not proof of the same capture: a reused
                # camera counter puts two captures under one stem (#294). Keep
                # the hit's detail and say the membership is unverified.
                why[m] = ("%s (same folder+stem as excluded %s; not verified to be "
                          "the same capture - e.g. a reused camera counter)"
                          % (why[hit[0]], os.path.basename(hit[0])))
        unreadable -= set(g["members"])
    out = [{"path": p, "rel": os.path.relpath(p, roots[p]), "reason": exclusion.REASON, "detail": d}
           for p, d in sorted(why.items())]
    return out, unreadable


def resolve_capture(g, meta, tz):
    """Capture date of one unit via medialib.resolve_date (same priority as media-organize:
    XMP sidecar > Takeout JSON > EXIF > QuickTime keys > ... > filename). Only a result whose
    status is `ok` is recorded; suspicious, low-confidence or missing dates stay null (never invented).
    The unit comes from the shared capture builder: sidecars are already assigned to the
    capture they describe, and `takeout` is the main file's own json (a partner's only after
    it proved the same capture). Returns (iso local datetime or None, source or None)."""
    main = g["members"][0]
    xmp = next((s for s in g["sidecars"] if s.lower().endswith(".xmp")), None)
    tj = g.get("takeout")
    tko = ml.read_takeout_time(tj) if tj else None
    info = ml.resolve_date(main, meta.get(os.path.abspath(main), {}),
                           meta.get(os.path.abspath(xmp), {}) if xmp else {}, tko, tz)
    if info["status"] == "ok" and info["datetime"]:
        return info["datetime"].isoformat(), info["source"]
    return None, None


def _default_jobs():
    """Worker count when --jobs is omitted: every CPU (at least 1)."""
    try:
        n = os.cpu_count() or 1
    except NotImplementedError:
        n = 1
    return max(1, n)


def _scan_unit(g, uid, backend, th, a, work, thumbs_dir, meta, tz, cache, min_age_s, durations=None,
               hwstate=None):
    """Scan one capture unit: the body of the old serial loop, now also a thread worker.

    Everything touched here is unit-local (own temp PNG names, own thumb name) or
    read-only/shared-thread-safe (meta, backend sessions, SharedCache guarded by its
    own lock), so any worker count yields the same unit dict; the caller restores
    submission order and sorts before writing outputs.
    """
    # P6 stat-before: identity of every member + sidecar BEFORE the inference
    # runs (a file that changes mid-inference is journaled with this identity,
    # so the next run sees the mismatch and recomputes instead of reusing a
    # torn inference).
    pre = {}
    for p in g["members"] + sorted(set(g["sidecars"]) | set(g["takeouts"].values())):
        ident = ml.file_ident(p)
        if ident is not None:
            pre[p] = ident
    res = scan_group(g, uid, backend, th, a, work, thumbs_dir, durations, hwstate)
    res["id"] = uid
    res["capture_date"], res["date_source"] = resolve_capture(g, meta, tz)
    res["files"] = [file_rec(p, g["root"], "video" if ext_of(p) in ml.VIDEO_EXT else "image",
                             cache, min_age_s, pre.get(p)) for p in g["members"]]
    # P2: the Takeout json travels with the unit (apply renames/moves
    # files + sidecars together; a json left behind would orphan geo data).
    res["sidecars"] = [file_rec(p, g["root"], "sidecar", cache, min_age_s, pre.get(p))
                       for p in sorted(set(g["sidecars"]) | set(g["takeouts"].values()))]
    return res


def rnd(x):
    return None if x is None else round(float(x), 4)


EARLY_EXIT_PROBE = 4  # first inference chunk for a video (SENS-EARLY-EXIT #610)


def _early_chunks(indices, infer_batch):
    """Yield index slices for early-exit video inference: a small probe first
    (catches a very strong single frame early), then geometrically growing
    chunks capped at infer_batch (4, 8, 16, 32, 32...). Coarse-to-fine phases
    and chunking never change the verdicts of a unit that is not stopped
    early: every frame is still scored."""
    if not indices:
        return
    cap = max(1, int(infer_batch))
    start = 0
    size = min(len(indices), EARLY_EXIT_PROBE, cap)
    while start < len(indices):
        yield indices[start:start + size]
        start += size
        size = min(cap, max(1, size * 2))


def scan_group(g, uid, backend, th, a, work, thumbs_dir, durations=None, hwstate=None):
    """Classify every member of one unit. Returns the unit dict (tier, frames, evidence...)."""
    members = g["members"]
    hw = hwstate["method"] if hwstate else None
    # P5-CORRECT (#238): one dead hwaccel backend spawns 2 ffmpeg invocations
    # per chunk; memorize the failure per scan so later chunks (and later units)
    # go straight to CPU.
    hw_failed = hwstate.setdefault("failed", set()) if hwstate else None
    notes = []
    infer_errors = 0  # S-GPUMEM (#223): inference failures fail the unit, never the run
    has_other_image = any(ext_of(p) not in ml.VIDEO_EXT and ext_of(p) not in ml.RAW_EXT for p in members)
    frame_rows, member_results = [], []
    best = {"key": None, "png": None, "video": None}
    # SENS-SPAWN-PERF (#601): the real backend exposes raw tensor specs; one
    # ffmpeg call per video produces det+sec tensors for every frame and every
    # model consumes that same preprocessed frame. The mock backend keeps the
    # PNG path (scores come from JSON; png is the frame identifier).
    raw_specs = getattr(backend, "raw_specs", None) if hasattr(backend, "classify_raw_batch") else None

    def _hw_warn(fell_back):
        if fell_back and hwstate is not None:
            with hwstate["lock"]:
                if not hwstate["warned"]:
                    hwstate["warned"] = True
                    sys.stderr.write("warning: hwaccel_fallback: %s decode failed; "
                                     "retried on CPU\n" % hwstate["requested"])

    def consider(row, png=None, video=None):
        key = (tiers.RANK[row["tier"]], row["det_core"], row["second"] or 0.0)
        if best["key"] is None or key > best["key"]:
            if best["png"] and os.path.exists(best["png"]):
                os.remove(best["png"])
            best["key"], best["png"], best["video"] = key, png, video
        elif png and os.path.exists(png):
            os.remove(png)

    def _row(base, idx, t, res):
        row = {"file": base, "i": idx, "t": rnd(t),
               "det_core": rnd(res["det_core"]),
               "det_body": rnd(res["det_body"]), "det_covered": rnd(res["det_covered"]),
               "second": rnd(res["second"]), "top": res["top"]}
        row["tier"] = tiers.frame_tier(row, th)
        return row

    def _classify_video_chunks(base, path, times, base_times, pairs, raw_mode, rows):
        """SENS-EARLY-EXIT (#610): process coarse grid frames first, then the
        scene-change extras, in early-exit chunks. Tiers only rise (two hits
        >= 1 s apart or one very strong frame -> sensitive), so once the
        accumulated unit_tier is `sensitive` the remaining frames cannot
        change the tier and are not sampled. Tiers are identical to a full
        pass; hit counts/max scores/thumbnail can differ (fewer frames seen)."""
        nonlocal infer_errors
        by_idx = {idx: payload for idx, payload in pairs}
        phases = fr.coarse_fine_indices(base_times, times)
        stop = None

        def _drop_raw(idxs):
            """#628: raw tensors are deleted per frame as soon as they are scored."""
            for idx in idxs:
                for rp in by_idx[idx].values():
                    try:
                        if os.path.isfile(rp):
                            os.remove(rp)
                    except OSError:
                        pass

        for phase in phases:
            idxs = [i for i in phase if i in by_idx]
            for chunk_idx in _early_chunks(idxs, a.infer_batch):
                if raw_mode:
                    items = [(base, idx, None, by_idx[idx]) for idx in chunk_idx]
                else:
                    items = [(base, idx, by_idx[idx]) for idx in chunk_idx]
                try:
                    if raw_mode:
                        try:
                            results = backend.classify_raw_batch(items, batch=a.infer_batch)
                        finally:
                            _drop_raw(chunk_idx)
                    else:
                        results = backend.classify_batch(items, batch=a.infer_batch)
                except Exception as exc:
                    # S-GPUMEM (#223): a CUDA/cuDNN/OOM error fails these
                    # frames (warn, basename only), never the run.
                    sys.stderr.write("warning: inference failed for %s (%d frame(s) skipped: %s)\n"
                                     % (base, len(items), exc))
                    notes.append("%s: inference failed for %d of %d frames, skipped (%s)"
                                 % (base, len(items), len(times), exc))
                    infer_errors += len(items)
                    stop = "infer"
                    break
                for idx, res in zip(chunk_idx, results):
                    row = _row(base, idx, times[idx], res)
                    rows.append(row)
                    if raw_mode:
                        consider(row, video=(path, times[idx]))
                    else:
                        consider(row, png=by_idx[idx])
                if rows and tiers.unit_tier(rows, th, True)[0] == "sensitive":
                    stop = "early"
                    break
            if stop:
                break
        if stop == "early" and len(rows) < len(pairs):
            notes.append("%s: early exit after %d of %d frames - tier already sensitive, "
                         "%d remaining frame(s) not sampled"
                         % (base, len(rows), len(pairs), len(pairs) - len(rows)))

    for mi, path in enumerate(members):
        e = ext_of(path)
        base = os.path.basename(path)
        is_video = e in ml.VIDEO_EXT
        if e in ml.RAW_EXT and has_other_image:
            notes.append("RAW %s not decoded: its JPEG/HEIC sibling is scanned instead" % base)
            continue
        rows, failed = [], 0
        member_infer_before = infer_errors
        base_times = None
        if is_video:
            dur = (durations or {}).get(path) or fr.probe_duration(path)
            if dur is None:
                notes.append("%s: could not read duration - not scanned" % base)
                continue
            try:
                base_times = fr.dense_times(dur, a.dense) if a.dense else fr.even_points(dur, a.even_points)
            except fr.DenseCapExceeded as exc:
                notes.append("%s: dense sampling refused - %s" % (base, exc))
                continue
            scene = fr.scene_times(path, a.scene_threshold, hwaccel=hw, notes=notes)
            times = fr.merge_sample_times(base_times, scene, dur)
        else:
            times = [0.0]
        if is_video and raw_specs:
            prefixes = [os.path.join(work, "%s_%d_%d" % (uid, mi, idx))
                        for idx in range(len(times))]
            oks, fell_back, raws = fr.extract_video_raw(
                path, times, prefixes, raw_specs,
                batch=getattr(a, "extract_batch", None),
                hwaccel=hw, _hw_failed=hw_failed)
            _hw_warn(fell_back)
            pairs = [(idx, raws[idx]) for idx in range(len(times)) if oks[idx]]
            failed = len(times) - len(pairs)
            if pairs:
                try:
                    _classify_video_chunks(base, path, times, base_times, pairs, True, rows)
                finally:
                    for raw in raws:
                        for rp in raw.values():
                            try:
                                if os.path.isfile(rp):
                                    os.remove(rp)
                            except OSError:
                                pass
        elif is_video:
            pngs = [os.path.join(work, "%s_%d_%d.png" % (uid, mi, idx)) for idx in range(len(times))]
            eb = getattr(a, "extract_batch", None)
            batch = eb if eb is not None else fr.EXTRACT_BATCH
            oks, fell_back = fr.extract_video_frames(path, times, pngs, batch=batch,
                                                     hwaccel=hw, _hw_failed=hw_failed)
            _hw_warn(fell_back)
            pairs = [(idx, png) for idx, (ok, png) in enumerate(zip(oks, pngs)) if ok]
            failed = len(times) - len(pairs)
            if pairs:
                _classify_video_chunks(base, path, times, base_times, pairs, False, rows)
        else:
            for idx, t in enumerate(times):
                png = os.path.join(work, "%s_%d_%d.png" % (uid, mi, idx))
                ok = fr.extract_image(path, png)
                if not ok:
                    failed += 1
                    continue
                try:
                    if raw_specs:
                        raw = fr.raw_rgb_multi(png, raw_specs)
                        res = backend.classify_raw_batch(
                            [(base, idx, png, raw)], batch=a.infer_batch)[0]
                    else:
                        res = backend.classify(base, idx, png)
                except Exception as exc:
                    # S-GPUMEM (#223): like the video path above: fail the
                    # frame (warn, basename only), never the run.
                    sys.stderr.write("warning: inference failed for %s frame %d (skipped: %s)\n"
                                     % (base, idx, exc))
                    notes.append("%s: inference failed for frame %d, skipped (%s)" % (base, idx, exc))
                    infer_errors += 1
                    if os.path.exists(png):
                        os.remove(png)
                    continue
                row = _row(base, idx, t, res)
                rows.append(row)
                consider(row, png=png)
        if failed:
            notes.append("%s: %d of %d frames could not be decoded" % (base, failed, len(times)))
        if rows:
            rows.sort(key=lambda r: r["t"])
            tier, reason = tiers.unit_tier(rows, th, is_video)
            member_results.append((tier, reason))
            frame_rows += rows
        elif infer_errors > member_infer_before:
            notes.append("%s: no frame could be classified - inference failed, not scanned" % base)
        else:
            notes.append("%s: no frame could be decoded - not scanned" % base)
    if member_results:
        tier, reason = max(member_results, key=lambda r: tiers.RANK[r[0]])
        # several members of a unit are all scanned: the most severe tier wins
    elif infer_errors:
        tier, reason = "review", "no frame could be classified - inference failed, not scanned"
    else:
        tier, reason = "review", "no frame could be decoded - not scanned"
    thumb = None
    best_png = best["png"]
    if tier != "safe" and best["video"] and (not best_png or not os.path.exists(best_png)):
        # Raw video path keeps no per-frame PNGs: extract the winning frame
        # once, only for flagged units (one extra spawn, never per frame).
        vpath, vt = best["video"]
        tmp_png = os.path.join(work, "%s_best.png" % uid)
        try:
            if fr.extract_video_frame(vpath, vt, tmp_png, hwaccel=hw):
                best_png = tmp_png
        except Exception:
            best_png = None
    if tier != "safe" and best_png and os.path.exists(best_png):
        out = os.path.join(thumbs_dir, uid + ".jpg")
        if fr.make_thumb(best_png, out, blur=not a.no_blur):
            thumb = "thumbs/%s.jpg" % uid
    if best_png and os.path.exists(best_png):
        try:
            os.remove(best_png)
        except OSError:
            pass
    hits = [r for r in frame_rows if r["tier"] == "sensitive"]
    first_hit = min((r["t"] for r in hits), default=None)
    return {"tier": tier, "reason": reason, "frames": frame_rows, "notes": notes, "thumb": thumb,
            "n_frames": len(frame_rows), "n_hit_frames": len(hits), "first_hit_t": first_hit,
            "max_det_core": max((r["det_core"] for r in frame_rows), default=0.0),
            "max_second": max((r["second"] for r in frame_rows if r["second"] is not None), default=None)}


def evidence_label(unit):
    # S34 (nsfwjs taxonomy): only NudeNet's own region suffixes map to a
    # region verdict. A foreign taxonomy (Drawing/Hentai/Sexy/...) must never
    # read as a covered-region finding; it falls through to second-opinion-only.
    tops = [r["top"] for r in unit["frames"] if r["top"]]
    if any(t.endswith("_EXPOSED") for t in tops):
        return "exposed region detected"
    if any(t.endswith("_COVERED") for t in tops):
        return "covered region detected"
    return "second opinion only" if unit["tier"] != "safe" else "-"


_AGE_RE = re.compile(r"(?<![A-Za-z0-9_])age(?![A-Za-z0-9_])", re.IGNORECASE)


TIE_BREAK_SCHEMA = 2
TIE_BREAK_CONSENT = (
    "OPT-IN agent tie-break export (S06): only the low-res UNBLURRED frame images "
    "(frames/*.jpg), their unit ids and per-frame instants leave this machine and "
    "will be seen by the remote provider named below. Everything else - original "
    "file paths and names, capture dates, reasons and scores - stays in "
    "review_sources.json on this machine and must never be pasted to the provider: "
    "send only the contents of frames/. Keep the export folder private and "
    "delete it after merging the verdicts. If you suspect sexual content involving a child: "
    "STOP - do not export, copy, share or keep investigating; report to your local authorities. "
    "The agent never calls any API; only the host agent, with your per-run consent, may show "
    "these frames to the named provider. Verdicts only suggest - the user decides."
)


def _det_says_review(f, th):
    # The detector's own bars: the strong bar, or the corroboration bar (the
    # corroborated-review rule needs the detector at/above it). Body counts too.
    return (f.get("det_core") or 0.0) >= th["rev_corr_det"] or \
        (f.get("det_body") or 0.0) >= th["rev_body"]


def _sec_says_review(f, th):
    # The second opinion's bar is its corroboration bar: since S04 (#46) a lone
    # high second score without detector support is review, so it votes alone.
    s = f.get("second")
    return s is not None and s >= th["rev_second"]


def frame_disagree(f, th):
    """One uncertain frame where the two local models genuinely disagree.

    `review` alone is not disagreement: a frame both models find suggestive
    (a high detector score together with a high second score that still lands
    under the `sensitive` bar, or a moderate detector score with a
    corroborating second) is agreement, even though its tier is `review`.
    Disagreement needs two opinions pointing different ways - the detector at
    or above its bar while the second opinion stays below its corroboration
    bar, or vice versa (each model is judged by its own bar: 0.50 vs 0.30 by
    default). Since S04 (#46) a lone high second score is `review`, so a
    second-only-high frame disagrees (detector silent, second suggestive) and
    can reach the S06 queue; a lone high detector score with a second opinion
    below 0.30 is `safe` since #177, never disagreeing.
    A frame with no second score cannot disagree - only one opinion
    exists - and neither can a frame the tier rules don't call `review`.
    """
    if f.get("second") is None:
        return False
    if tiers.frame_tier(f, th) != "review":
        return False
    return _det_says_review(f, th) != _sec_says_review(f, th)


def is_disagree_unit(unit, th, second_on=True):
    """A `review` unit with at least one genuinely disagreeing frame (see
    `frame_disagree`): one model finds it suggestive, the other does not.

    Disagreement needs two opinions: with `--no-second-opinion` (or a mock
    without second scores) only the detector ran, so nothing counts as
    disagreeing and the unit stays local.
    """
    if not second_on:
        return False
    if unit.get("tier") != "review" or not unit.get("frames"):
        return False
    return any(frame_disagree(f, th) for f in unit["frames"])


def _inside(root, path):
    """True when path equals root or lives under it.

    Case-insensitive on purpose: on case-insensitive filesystems (macOS,
    exFAT/NTFS mounts) `Export` and `export` are the same folder, so an
    exact-case guard could let the export land inside a scanned root.
    `root == "/"` matches every absolute path (everything is inside `/`).
    """
    r, p = root.casefold(), path.casefold()
    if p == r:
        return True
    return p.startswith(r if r.endswith(os.sep) else r + os.sep)


EXPORT_FRAME_RE = r"^[0-9a-f]{16}_[0-9]+\.jpg$"


def _is_tool_frame(name):
    return re.match(EXPORT_FRAME_RE, name.lower()) is not None


def export_tie_break(units, th, export_dir, provider, size=384, second_on=True):
    """Write `size` px hit frames + review_queue.json for disagreeing `review` units.

    Only units the scan already analysed (never excluded Live/HEIC, never skipped)
    are exported. `review_queue.json` carries only unit ids plus frame images and
    instants - the minimum the host agent needs. The local file paths, capture
    dates, reasons and scores go to `review_sources.json` in the same folder
    (local only: never send that file anywhere). A `.tie-break-export` marker
    identifies the folder as a tool export, so a later `--delete-export` can
    refuse anything else. Re-exporting into the same directory clears stale tool
    frames (files named `<unit-id>_<n>.jpg` only - anything else living in
    `frames/` is left alone) and any stale `tie_break_suggestions.json` from an
    earlier merge. Every hit candidate is tried until 3 frames per unit are
    exported; frames that cannot be re-extracted are skipped, and a unit with no
    exportable frame is left out of the queue (with a stderr warning). Without
    the local second opinion (`second_on` false) no unit can disagree, so the
    queue is empty.
    """
    os.makedirs(export_dir, exist_ok=True)
    frames_dir = os.path.join(export_dir, "frames")
    os.makedirs(frames_dir, exist_ok=True)
    for n in sorted(os.listdir(frames_dir)):
        if _is_tool_frame(n):
            try:
                os.remove(os.path.join(frames_dir, n))
            except OSError:
                pass
    stale_sugg = os.path.join(export_dir, "tie_break_suggestions.json")
    try:
        if os.path.isfile(stale_sugg):
            os.remove(stale_sugg)
    except OSError:
        pass
    with open(os.path.join(export_dir, ".tie-break-export"), "w", encoding="utf-8") as fh:
        json.dump({"tool": "media-sensitive-tie-break", "version": VERSION}, fh)
        fh.write("\n")
    queue, sources = [], []
    for u in sorted(units, key=lambda u: u["files"][0]["path"]):
        if not is_disagree_unit(u, th, second_on):
            continue
        by_base = {}
        for f in u["files"]:
            by_base.setdefault(os.path.basename(f["path"]), f["path"])
        cands = sorted((f for f in u["frames"] if f["tier"] != "safe"),
                       key=lambda f: (-tiers.RANK[f["tier"]], -(f["det_core"] or 0.0))) or \
            sorted(u["frames"], key=lambda f: -(f["det_core"] or 0.0))
        exported, full = [], []
        for f in cands:
            if len(exported) >= 3:
                break
            src = by_base.get(f["file"])
            if not src or not os.path.isfile(src):
                continue
            is_video = ext_of(src) in ml.VIDEO_EXT
            dst = os.path.join(frames_dir, "%s_%d.jpg" % (u["id"], len(exported)))
            try:
                ok = fr.export_review_frame(src, f.get("t") or 0.0, is_video, dst, size)
            except Exception:
                ok = False
            if ok:
                exported.append({"image": "frames/%s" % os.path.basename(dst),
                                 "t": f["t"]})
                full.append({"image": "frames/%s" % os.path.basename(dst),
                             "file": f["file"], "t": f["t"],
                             "det_core": f["det_core"], "second": f["second"],
                             "tier": f["tier"]})
            elif os.path.exists(dst):
                try:
                    os.remove(dst)
                except OSError:
                    pass
        if not exported:
            sys.stderr.write("warning: tie-break export skipped unit %s: "
                             "no frame could be re-extracted\n" % u["id"])
            continue
        queue.append({"id": u["id"], "frames": exported})
        sources.append({"id": u["id"], "tier": u["tier"], "reason": u["reason"],
                        "capture_date": u.get("capture_date"),
                        "files": [f["path"] for f in u["files"]],
                        "frames": full})
    doc = {"schema": TIE_BREAK_SCHEMA, "tool": "media-sensitive-tie-break",
           "version": VERSION, "provider": provider, "consent": TIE_BREAK_CONSENT,
           "size": size, "units": queue}
    with open(os.path.join(export_dir, "review_queue.json"), "w", encoding="utf-8") as fh:
        json.dump(doc, fh, indent=1, sort_keys=True, ensure_ascii=False)
        fh.write("\n")
    with open(os.path.join(export_dir, "review_sources.json"), "w", encoding="utf-8") as fh:
        json.dump({"schema": 1, "tool": "media-sensitive-tie-break-sources",
                   "units": sources}, fh, indent=1, sort_keys=True, ensure_ascii=False)
        fh.write("\n")
    return queue


def journal_settings(a, th, second_on, backend):
    """Inference-affecting settings: a journal line is reusable only when these
    match. Membership params (roots, --min-age, --exclude-list) are reconciled
    per run instead: dropped units are forgotten, new units are scanned.
    Decode-only options (--hwaccel, --extract-batch, --infer-batch) stay out:
    verdicts are identical, so switching them keeps the finished units."""
    return {"schema": JOURNAL_SCHEMA, "tool": "media-sensitive", "version": VERSION,
            "thresholds": {k: round(v, 4) for k, v in sorted(th.items())},
            "second_opinion": second_on, "even_points": a.even_points,
            "scene_threshold": a.scene_threshold, "dense_rate": a.dense,
            "blur": not a.no_blur, "tz": a.tz,
            "include_takeout_trash": bool(getattr(a, "include_takeout_trash", False)),
            "mock": os.path.abspath(a.mock) if a.mock else None,
            "models_dir": os.path.abspath(a.models_dir) if a.models_dir else None,
            "classifier": backend.info}


def header_diff(old, new):
    """Setting keys whose journal header disagrees with this run (empty = resume).

    Compared by effective behaviour (S-GPUMEM #223): a key added after resume
    shipped behaves exactly like its default on journals written before it
    existed, so absence must not invalidate them. `tie_break` is export-only
    (reusing units is safe either way) and stays out of the comparison."""
    if not isinstance(old, dict):
        return ["unreadable journal header"]
    if old.get("schema") != JOURNAL_SCHEMA or old.get("tool") != "media-sensitive" \
            or old.get("version") != VERSION:
        return ["journal from another tool version"]
    return sorted(k for k in new if effective_header(old).get(k) != effective_header(new).get(k))


# S-GPUMEM (#223): keys added after resume shipped, with the value an older
# journal implicitly had. A missing key backfills to its default instead of
# invalidating the journal (GPU knobs from S-GPU #182 and S-GPUMEM #223); only
# a real behavioural difference reprocesses. Decode-only hwaccel keys left the
# header in SENS-SPAWN-PERF #601: extra keys in an older header are ignored.
HEADER_BACKFILL = {
    "dense_rate": None,
    "include_takeout_trash": False,
    "mock": None, "models_dir": None,
}
CLASSIFIER_BACKFILL = {
    "gpu_provider": "cpu", "gpu_used": "cpu",
    "execution_providers": [classify.CPU_EP],
    "gpu_concurrency": classify.GPU_INFER_CONCURRENCY_DEFAULT,
    "gpu_mem_limit": None,
    "arena_extend_strategy": classify.CUDA_ARENA_EXTEND_STRATEGY,
}
HEADER_IGNORED = ("tie_break",)  # export-only; reusing units is safe


def effective_header(h):
    """Header with backfilled defaults and export-only keys dropped."""
    out = {k: v for k, v in (h or {}).items() if k not in HEADER_IGNORED}
    for k, v in HEADER_BACKFILL.items():
        out.setdefault(k, v)
    cinfo = dict(out.get("classifier") or {})
    for k, v in CLASSIFIER_BACKFILL.items():
        cinfo.setdefault(k, v)
    out["classifier"] = cinfo
    return out


def load_journal(path):
    """Read units.jsonl. Returns (header_settings_or_None, {unit_id: unit}, torn).
    A torn line (killed mid-append) is skipped, never fatal."""
    jmap, torn, header = {}, 0, None
    try:
        fh = open(path, encoding="utf-8")
    except OSError:
        return None, {}, 0
    with fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                rec = json.loads(line)
            except ValueError:
                torn += 1
                continue
            if not isinstance(rec, dict):
                torn += 1
                continue
            if rec.get("type") == "header":
                header = rec.get("settings")
            elif rec.get("type") == "unit" and isinstance(rec.get("unit"), dict) \
                    and rec["unit"].get("id"):
                jmap[rec["unit"]["id"]] = rec["unit"]
            else:
                torn += 1
    return header, jmap, torn


def journal_hit(ju, g):
    """True when every current member+sidecar matches the stored stat (full
    identity: realpath, size, mtime_ns, ctime_ns, ino, dev - P6): the files are
    untouched, so the stored inference, capture date and hashes are reused
    without re-reading a byte. Anything else (changed, replaced, vanished,
    symlink-swapped) rescans."""
    cur_side = sorted(set(g.get("sidecars", ())) | set(g.get("takeouts", {}).values()))
    if [f.get("path") for f in ju.get("files", [])] != list(g["members"]):
        return False
    if [f.get("path") for f in ju.get("sidecars", [])] != cur_side:
        return False
    try:
        for rec in ju["files"] + ju["sidecars"]:
            cur = ml.file_ident(rec["path"])
            if cur is None:
                return False
            if (cur[0] != rec.get("real", rec["path"])
                    or cur[1:] != (rec.get("size"), rec.get("mtime_ns"),
                                   rec.get("ctime_ns"), rec.get("ino"), rec.get("dev"))):
                return False
    except (OSError, KeyError, TypeError):
        return False
    return True


def thumb_ok(out, junit):
    """A resumed flagged unit needs its thumbnail still on disk, else rescan."""
    t = junit.get("thumb")
    return not t or os.path.isfile(os.path.join(out, t))


def append_journal(fh, unit):
    """One unit per line, flushed + fsynced: killing the scan loses at most the
    units still in flight. Called only from the main thread, so no lock."""
    fh.write(json.dumps({"type": "unit", "unit": unit}, sort_keys=True,
                        ensure_ascii=False) + "\n")
    fh.flush()
    os.fsync(fh.fileno())


def prune_thumbs(thumbs_dir, units):
    """Drop thumbnails no reported unit references (a rescan regenerates them).
    Only our *.jpg names are touched."""
    keep = {os.path.basename(u["thumb"]) for u in units if u.get("thumb")}
    try:
        names = os.listdir(thumbs_dir)
    except OSError:
        return
    for n in names:
        if n.lower().endswith(".jpg") and n not in keep:
            try:
                os.remove(os.path.join(thumbs_dir, n))
            except OSError:
                pass


def compact_journal(path, settings, units):
    """Atomic rewrite (temp + rename, like media-repair): the journal holds
    exactly the reported units, header first, in report order."""
    tmp = os.path.join(os.path.dirname(path), ".%s.tmp" % JOURNAL_NAME)
    with open(tmp, "w", encoding="utf-8") as fh:
        fh.write(json.dumps({"type": "header", "settings": settings},
                            sort_keys=True, ensure_ascii=False) + "\n")
        for u in units:
            fh.write(json.dumps({"type": "unit", "unit": u}, sort_keys=True,
                                ensure_ascii=False) + "\n")
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, path)


def write_outputs(out, units, skipped, excluded, settings, a, incremental=None,
                  takeout_trash=None, tiebreak=None):
    # S41 (S05 ethics): the skill must never estimate age. Fail closed: even a
    # future model/threshold change that mentions age in a verdict must stop the
    # run instead of leaking it into the shareable outputs. Paths are user data
    # and are not scanned, only the tool's own verdict text is.
    for u in units:
        for text in [u.get("reason") or ""] + list(u.get("notes") or []) + [evidence_label(u)]:
            if _AGE_RE.search(text):
                sys.exit("refusing to write shareable outputs mentioning age "
                         "(ethics-limits.md never estimates age): %r" % text[:120])
    counts = defaultdict(int)
    for u in units:
        counts[u["tier"]] += 1
    plan = {"schema": 1, "tool": "media-sensitive", "version": VERSION, "settings": settings,
            "summary": {"units": len(units), "sensitive": counts["sensitive"], "review": counts["review"],
                        "safe": counts["safe"], "skipped": len(skipped), "excluded": len(excluded)},
            "units": units, "skipped": skipped, "excluded": excluded}
    if takeout_trash:
        plan["takeout_trash"] = takeout_trash
    if incremental is not None:
        # Complete outputs, like a full run: only new/modified units were
        # scanned at full cost, the rest came from the journal/cache.
        plan["incremental"] = incremental
    with open(os.path.join(out, "plan.json"), "w", encoding="utf-8") as fh:
        json.dump(plan, fh, indent=1, sort_keys=True, ensure_ascii=False)
        fh.write("\n")

    base_head = ["tier", "path", "kind", "frames", "hit_frames", "max_detector", "max_second_opinion",
                 "first_hit_s", "evidence", "reason", "notes"]
    tb_items = (tiebreak or {}).get("items") or {}
    tb_extra_head = ["tiebreak_bucket", "tiebreak_score", "tiebreak_agreement",
                     "tiebreak_scores"]
    head = base_head + (tb_extra_head if tiebreak is not None else [])

    def row(u):
        main = u["files"][0]["path"]
        kind = "video" if any(ext_of(f["path"]) in ml.VIDEO_EXT for f in u["files"]) else "image"
        if len(u["files"]) > 1:
            kind += "+%d linked" % (len(u["files"]) - 1)
        vals = [u["tier"], main, kind, u["n_frames"], u["n_hit_frames"], u["max_det_core"],
                "" if u["max_second"] is None else u["max_second"],
                "" if u["first_hit_t"] is None else u["first_hit_t"], evidence_label(u),
                u["reason"], "; ".join(u["notes"])]
        if tiebreak is not None:
            tb = tb_items.get(u["id"]) or {}
            score = tb.get("score")
            vals += [
                tb.get("bucket") or "",
                "" if score is None else score,
                tb.get("agreement") or "",
                "; ".join("%s=%s" % (m, s) for m, s in (tb.get("scores") or {}).items()),
            ]
        return vals
    order = sorted(units, key=lambda u: (-tiers.RANK[u["tier"]], u["files"][0]["path"]))
    with open(os.path.join(out, "report.csv"), "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(head)
        for u in order:
            w.writerow(row(u))
    with open(os.path.join(out, "review.csv"), "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(head + ["decision (keep / sensitive)"])
        for u in order:
            if u["tier"] == "review":
                w.writerow(row(u) + [""])

    lines = ["media-sensitive scan %s" % VERSION, "",
             "units scanned : %d" % len(units),
             "  sensitive   : %d  (both models agree)" % counts["sensitive"],
             "  review      : %d  (one model, or uncertain, or not decodable)" % counts["review"],
             "  safe        : %d" % counts["safe"],
             "skipped       : %d" % len(skipped),
             "excluded      : %d  (%s: never analysed, never touched)" % (len(excluded), exclusion.REASON), ""]
    if settings["exclude_list"] and settings["exclude_list_unmatched"]:
        lines.append("WARNING: %d --exclude-list entrie(s) matched nothing "
                     "(see plan.json exclude_list_unmatched)" % settings["exclude_list_unmatched"])
    tt_line = ml.takeout_trash_line(takeout_trash)
    if tt_line:
        lines.append(tt_line)
    for k in sorted({s["reason"] for s in skipped}):
        lines.append("  - %s: %d" % (k, sum(1 for s in skipped if s["reason"] == k)))
    if tiebreak is not None:
        tb_counts = defaultdict(int)
        for u in units:
            if u["tier"] == "review":
                tb = tb_items.get(u["id"]) or {}
                tb_counts["unscored" if tb.get("unscored")
                          else (tb.get("bucket") or "unscored")] += 1
        passes = tiebreak.get("passes") or []
        model_txt = ", ".join(p.get("model") or p.get("name") or "?" for p in passes) or "mock"
        lines.append("extra review pass (opt-in, advisory): %d review unit(s); %d likely_sensitive, "
                     "%d unsure, %d likely_safe, %d unscored" % (
                         counts["review"], tb_counts.get("likely_sensitive", 0),
                         tb_counts.get("unsure", 0), tb_counts.get("likely_safe", 0),
                         tb_counts.get("unscored", 0)))
        lines.append("  models: %s; quorum %.2f; buckets are advisory only - no tier changed, "
                     "no auto-clear; moving to sensitive is the owner's explicit decision" % (
                         model_txt, float(tiebreak.get("quorum", 0.75))))
        ev = tiebreak.get("evaluation")
        if ev:
            for b in ("likely_sensitive", "unsure", "likely_safe"):
                rowb = (ev.get("buckets") or {}).get(b) or {}
                if rowb.get("labelled"):
                    lines.append("  labels %s: %d/%d sensitive (precision %.3f, miss rate %.3f)" % (
                        b, rowb.get("sensitive", 0), rowb.get("labelled", 0),
                        float(rowb.get("precision") or 0.0), float(rowb.get("miss_rate") or 0.0)))
            for m in sorted(ev.get("passes") or {}):
                parts_b = []
                for b in ("likely_sensitive", "unsure", "likely_safe"):
                    rowb = ((ev["passes"][m] or {}).get("buckets") or {}).get(b) or {}
                    if rowb.get("labelled"):
                        parts_b.append("%s %d/%d (precision %.3f, miss rate %.3f)" % (
                            b, rowb.get("sensitive", 0), rowb.get("labelled", 0),
                            float(rowb.get("precision") or 0.0),
                            float(rowb.get("miss_rate") or 0.0)))
                if parts_b:
                    lines.append("  labels pass %s: %s" % (m, "; ".join(parts_b)))
        agr = tiebreak.get("agreement") or {}
        for pkey in sorted(agr.get("pairs") or {}):
            pair = agr["pairs"][pkey] or {}
            if not pair.get("n"):
                continue
            cells = []
            for b1 in ("likely_sensitive", "unsure", "likely_safe"):
                for b2 in ("likely_sensitive", "unsure", "likely_safe"):
                    cnt = ((pair.get("crosstab") or {}).get(b1) or {}).get(b2, 0)
                    if cnt:
                        cells.append("%s/%s=%d" % (b1, b2, cnt))
            lines.append("  agreement %s: n=%d, buckets agree %d/%d (%.3f); score MAE %s, "
                         "max abs diff %s; cross-tab %s" % (
                             " vs ".join(pair.get("models") or pkey.split("|")),
                             pair.get("n"), pair.get("agree", 0), pair.get("n"),
                             float(pair.get("agree_rate") or 0.0),
                             "n/a" if pair.get("score_mae") is None else "%.4f" % pair["score_mae"],
                             "n/a" if pair.get("max_abs_score_diff") is None
                             else "%.4f" % pair["max_abs_score_diff"],
                             ", ".join(cells) or "none"))
    if settings["second_opinion"] is False:
        lines += ["", "WARNING: no second opinion was used, so nothing can be `sensitive`; only `review`."]
    if settings["blur"] is False:
        lines += ["", "WARNING: thumbnails are NOT blurred (--no-blur)."]
    lines += ["Thresholds were calibrated on the owner's labels (S-TIE #141, S-TIE2 #177, full ROC calibration S04 #46). This is a"
              " screening aid, not a verdict: expect false positives and misses (see references/ethics-limits.md).",
              "Nothing was changed in the scanned folders. Review report.html, then decide."]
    if incremental is not None:
        # Counts only, never file names (privacy: summary.txt is pasted into PRs).
        lines.append("incremental: %d unit(s) reused from the journal, %d scanned at full cost; "
                     "pointer saved to %s"
                     % (incremental["reused"], incremental["processed"],
                        os.path.basename(incremental["state_file"] or ml.SCAN_STATE_NAME)))
    with open(os.path.join(out, "summary.txt"), "w", encoding="utf-8") as fh:
        fh.write("\n".join(lines) + "\n")

    esc = html.escape
    cards = []
    for u in order:
        if u["tier"] == "safe":
            continue
        img = '<img src="%s" alt="blurred preview">' % esc(u["thumb"]) if u["thumb"] else \
            '<div class="nothumb">no preview</div>'
        extra = ""
        if tiebreak is not None and u["tier"] == "review":
            tb = tb_items.get(u["id"])
            if tb:
                score = tb.get("score")
                extra = "<br>tiebreak: %s (score %s; %s; %s)" % (
                    esc(tb.get("bucket") or "unscored"),
                    "n/a" if score is None else "%.2f" % float(score),
                    esc(tb.get("agreement") or ""),
                    esc("; ".join("%s=%s" % (m, "n/a" if s is None else "%.2f" % float(s))
                                  for m, s in (tb.get("scores") or {}).items())))
        cards.append('<div class="card %s">%s<div><b>%s</b><br><code>%s</code><br>%s<br>'
                     'detector %.2f - second opinion %s - frames %d (hits %d)%s%s</div></div>' % (
                         u["tier"], img, esc(u["tier"]), esc(u["files"][0]["path"]),
                         esc(u["reason"] + " - " + evidence_label(u)), u["max_det_core"],
                         "n/a" if u["max_second"] is None else "%.2f" % u["max_second"],
                         u["n_frames"], u["n_hit_frames"],
                         "" if u["first_hit_t"] is None else " - first hit at %.1f s" % u["first_hit_t"],
                         extra))
    banner = ""
    if not settings["blur"]:
        banner += '<p class="warn">WARNING: previews are NOT blurred (--no-blur).</p>'
    if settings["second_opinion"] is False:
        banner += '<p class="warn">No second opinion: nothing can be marked sensitive.</p>'
    if tiebreak is not None:
        tb_counts = defaultdict(int)
        for u in units:
            if u["tier"] == "review":
                tb = tb_items.get(u["id"]) or {}
                tb_counts["unscored" if tb.get("unscored")
                          else (tb.get("bucket") or "unscored")] += 1
        banner += ('<p class="warn">Extra review pass (opt-in): buckets are advisory only - '
                   'tiers unchanged, no auto-clear. %d likely_sensitive, %d unsure, %d likely_safe, '
                   '%d unscored. Moving to sensitive is your explicit decision.</p>' % (
                       tb_counts.get("likely_sensitive", 0), tb_counts.get("unsure", 0),
                       tb_counts.get("likely_safe", 0), tb_counts.get("unscored", 0)))
        ev = tiebreak.get("evaluation")
        if ev:
            parts = []
            for b in ("likely_sensitive", "unsure", "likely_safe"):
                rowb = (ev.get("buckets") or {}).get(b) or {}
                if rowb.get("labelled"):
                    parts.append("%s: precision %.3f / miss rate %.3f (%d/%d sensitive)" % (
                        b, float(rowb.get("precision") or 0.0),
                        float(rowb.get("miss_rate") or 0.0),
                        rowb.get("sensitive", 0), rowb.get("labelled", 0)))
            if parts:
                banner += '<p class="tb">Labels (#611): %s</p>' % esc("; ".join(parts))
            for m in sorted(ev.get("passes") or {}):
                parts_p = []
                for b in ("likely_sensitive", "unsure", "likely_safe"):
                    rowb = ((ev["passes"][m] or {}).get("buckets") or {}).get(b) or {}
                    if rowb.get("labelled"):
                        parts_p.append("%s: precision %.3f / miss rate %.3f (%d/%d sensitive)" % (
                            b, float(rowb.get("precision") or 0.0),
                            float(rowb.get("miss_rate") or 0.0),
                            rowb.get("sensitive", 0), rowb.get("labelled", 0)))
                if parts_p:
                    banner += '<p class="tb">Labels pass %s: %s</p>' % (
                        esc(m), esc("; ".join(parts_p)))
        agr = tiebreak.get("agreement") or {}
        for pkey in sorted(agr.get("pairs") or {}):
            pair = agr["pairs"][pkey] or {}
            if not pair.get("n"):
                continue
            cells = []
            for b1 in ("likely_sensitive", "unsure", "likely_safe"):
                for b2 in ("likely_sensitive", "unsure", "likely_safe"):
                    cnt = ((pair.get("crosstab") or {}).get(b1) or {}).get(b2, 0)
                    if cnt:
                        cells.append("%s/%s=%d" % (b1, b2, cnt))
            banner += ('<p class="tb">Agreement %s: n=%d, buckets agree %d/%d (%.3f); '
                       'score MAE %s, max abs diff %s; cross-tab %s</p>' % (
                           esc(" vs ".join(pair.get("models") or pkey.split("|"))),
                           pair.get("n"), pair.get("agree", 0), pair.get("n"),
                           float(pair.get("agree_rate") or 0.0),
                           "n/a" if pair.get("score_mae") is None else "%.4f" % pair["score_mae"],
                           "n/a" if pair.get("max_abs_score_diff") is None
                           else "%.4f" % pair["max_abs_score_diff"],
                           esc(", ".join(cells) or "none")))
    doc = ("<!doctype html><html><head><meta charset='utf-8'>"
           "<meta name=\"robots\" content=\"noindex,nofollow\">"
           "<title>media-sensitive report</title>"
           "<style>body{font-family:sans-serif;margin:1.5em}.card{display:flex;gap:1em;margin:.6em 0;"
           "padding:.6em;border:1px solid #ccc;border-radius:6px}.card.sensitive{border-color:#b00}"
           ".card.review{border-color:#c80}img{max-width:256px;max-height:256px}.nothumb{width:128px;"
           "color:#777}.warn{color:#b00;font-weight:bold}code{word-break:break-all}</style></head><body>"
           "<h1>media-sensitive report</h1>"
           "<p class=\"warn\">Local-only file: it lists file paths. Do not share it; "
           "share summary.txt instead (counts only).</p>"
           "<p>%d sensitive, %d review, %d safe, %d skipped, "
           "%d excluded (%s: not analysed, no preview). "
           "Previews are blurred. Screening aid only: expect mistakes.</p>%s%s</body></html>" % (
               counts["sensitive"], counts["review"], counts["safe"], len(skipped), len(excluded),
               esc(exclusion.REASON), banner,
               "\n".join(cards) or "<p>Nothing flagged.</p>"))
    with open(os.path.join(out, "report.html"), "w", encoding="utf-8") as fh:
        fh.write(doc)


def _temp_root():
    """OS temp root, preferring the standard env vars (TMPDIR/TEMP/TMP).

    Avoids tempfile's cached gettempdir() so a scan started with TMPDIR/TEMP/TMP
    set (tests, CI, user shell) always creates and cleans work dirs there.
    """
    for key in ("TMPDIR", "TEMP", "TMP"):
        value = os.environ.get(key)
        if value and os.path.isdir(value):
            return value
    return tempfile.gettempdir()


def _dir_owned_by_current_user(st):
    if not hasattr(os, "getuid"):
        return True
    try:
        return st.st_uid == os.getuid()
    except OSError:
        return False


def _pid_alive(pid):
    """True when `pid` names a live process (conservative and cross-platform)."""
    if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0:
        return False
    if pid == os.getpid():
        return True
    if os.name == "nt":
        # os.kill(pid, 0) on Windows calls TerminateProcess: never use it as a probe.
        try:
            import ctypes
            from ctypes import wintypes
            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            handle = kernel32.OpenProcess(0x1000, False, int(pid))  # QUERY_LIMITED_INFORMATION
            if not handle:
                return ctypes.get_last_error() == 5  # ERROR_ACCESS_DENIED -> exists
            try:
                code = wintypes.DWORD()
                if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
                    return True  # unknown: never delete
                return code.value == 259  # STILL_ACTIVE
            finally:
                kernel32.CloseHandle(handle)
        except Exception:
            return True
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError as exc:
        return exc.errno != errno.ESRCH
    return True


def _read_owner_marker(path):
    marker = os.path.join(path, OWNER_FILE)
    try:
        st = os.lstat(marker)
        if not stat.S_ISREG(st.st_mode):
            return None
        with open(marker, encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    pid = data.get("pid")
    started = data.get("started")
    token = data.get("token")
    if (not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0
            or not isinstance(started, (int, float)) or isinstance(started, bool)
            or not isinstance(token, str) or not token.strip()):
        return None
    return data


def create_work_dir(temp_root=None):
    """Create this scan's private temp work dir and write its owner marker (#628)."""
    root = temp_root or _temp_root()
    work = tempfile.mkdtemp(prefix=WORK_PREFIX, dir=root)
    marker = os.path.join(work, OWNER_FILE)
    info = {"pid": os.getpid(), "started": time.time(), "token": secrets.token_hex(16)}
    try:
        fd = os.open(marker, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(info, fh, sort_keys=True)
            fh.flush()
            os.fsync(fh.fileno())
    except Exception:
        shutil.rmtree(work, ignore_errors=True)
        raise
    return work


def cleanup_stale_work_dirs(temp_root=None):
    """Remove stale media-sensitive-* work dirs left by a force-killed scan (#628).

    Only a real directory (never a symlink), owned by the current user (POSIX),
    with a valid owner marker and a dead owner PID is removed. A live
    concurrent scan, a marker-less or invalid-marker dir and another user's dir
    are never touched. Returns the list of removed paths.
    """
    root = temp_root or _temp_root()
    removed = []
    try:
        names = os.listdir(root)
    except OSError:
        return removed
    for name in names:
        if not name.startswith(WORK_PREFIX):
            continue
        path = os.path.join(root, name)
        try:
            st = os.lstat(path)
        except OSError:
            continue
        if not stat.S_ISDIR(st.st_mode) or stat.S_ISLNK(st.st_mode):
            continue
        if not _dir_owned_by_current_user(st):
            continue
        info = _read_owner_marker(path)
        if info is None or _pid_alive(info["pid"]):
            continue
        shutil.rmtree(path, ignore_errors=True)
        if not os.path.exists(path):
            removed.append(path)
    return removed


def _cache_dir():
    xdg = os.environ.get("XDG_CACHE_HOME")
    if xdg:
        base = xdg
    elif sys.platform == "darwin":
        base = os.path.join(os.path.expanduser("~"), "Library", "Caches")
    else:
        base = os.path.join(os.path.expanduser("~"), ".cache")
    return os.path.join(base, "media-sensitive")


def _doctor_venv_python(cache_dir=None):
    """The doctor venv's interpreter: venv/Scripts/python.exe on Windows, venv/bin/python elsewhere."""
    base = cache_dir if cache_dir is not None else _cache_dir()
    if os.name == "nt":
        return os.path.join(base, "venv", "Scripts", "python.exe")
    return os.path.join(base, "venv", "bin", "python")


def _maybe_reexec(argv):
    """Switch to MEDIA_SENSITIVE_PYTHON, or to the doctor's venv when this interpreter has no onnxruntime.

    Returns an exit code when the scan cannot start, else None (a successful os.execv never returns).
    """
    if os.environ.get("MEDIA_SENSITIVE_REEXEC"):
        return None
    explicit = bool(os.environ.get("MEDIA_SENSITIVE_PYTHON"))
    target = os.environ.get("MEDIA_SENSITIVE_PYTHON")
    if not target:
        try:
            import numpy  # noqa: F401
            import onnxruntime  # noqa: F401
            return None
        except ImportError:
            target = _doctor_venv_python()
            if not os.access(target, os.X_OK):
                return None  # the backend loader prints the fix
    elif not os.path.isabs(target):
        target = shutil.which(target) or target
    if os.path.realpath(target) == os.path.realpath(sys.executable):
        return None
    if explicit and not (os.path.isfile(target) and os.access(target, os.X_OK)):
        sys.stderr.write(
            "Cannot scan: MEDIA_SENSITIVE_PYTHON=%r is not an executable interpreter.\n"
            "Unset it (the scan then uses this interpreter or the skill venv), or point it at one, e.g.\n"
            "MEDIA_SENSITIVE_PYTHON=<cache>/media-sensitive/venv/bin/python (see check_prereqs.sh --json).\n"
            % os.environ.get("MEDIA_SENSITIVE_PYTHON"))
        return 3
    os.environ["MEDIA_SENSITIVE_REEXEC"] = "1"
    try:
        os.execv(target, [target, os.path.abspath(__file__)] + list(argv))
    except OSError as exc:
        sys.stderr.write("Cannot scan: cannot start the interpreter %r (%s).\n"
                         "Fix MEDIA_SENSITIVE_PYTHON or unset it.\n" % (target, exc))
        return 3
    return None  # unreachable: execv replaced the process


def parse_tz(text):
    try:
        ml.tzinfo(text)
    except (ValueError, RuntimeError) as exc:
        raise argparse.ArgumentTypeError(str(exc))
    return text


def main(argv=None):
    ml.fix_stdio()
    argv = ml.normalize_tz_argv(list(sys.argv[1:] if argv is None else argv))
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter,
                                 allow_abbrev=False)  # #287
    ap.add_argument("roots", nargs="+")
    ap.add_argument("--out", required=True)
    ap.add_argument("--min-age", type=float, default=10.0)
    ap.add_argument("--cache", default=ml.default_cache_path(),
                    help="shared content cache (default: %(default)s; pass \"\" to disable)")
    ap.add_argument("--exclude-list", default=None,
                    help="skip files listed here (one path per line), e.g. repair-first files from media-repair")
    ap.add_argument("--include-takeout-trash", action="store_true",
                    help="also scan the Google Takeout trash folder (Takeout/Google Fotos/Lixeira, localized)")
    ap.add_argument("--sensitive-at", type=float)
    ap.add_argument("--review-at", type=float)
    ap.add_argument("--no-second-opinion", action="store_true")
    ap.add_argument("--models-dir")
    ap.add_argument("--no-blur", action="store_true")
    ap.add_argument("--even-points", type=int, default=20)
    ap.add_argument("--extract-batch", type=int, default=None,
                    help="video frames per ffmpeg invocation (default: all frames of a "
                         "video in one call when the command line fits; N forces chunks "
                         "of N; frames stay byte-identical for any N)")
    ap.add_argument("--infer-batch", type=int, default=classify.INFER_BATCH,
                    help="frames per onnxruntime session.run per model (default: %(default)s; "
                         "verdicts identical for any N)")
    ap.add_argument("--hwaccel", default="off",
                    choices=("off", "auto", "cuda", "d3d11va", "videotoolbox"),
                    help="opt-in ffmpeg decode acceleration (default: off = CPU; auto tries "
                         "the OS backend then CPU; a failing backend warns and retries on CPU)")
    ap.add_argument("--dense", type=float, default=None,
                    help="dense video sampling rate (instants per second, replaces --even-points)")
    ap.add_argument("--scene-threshold", type=float, default=0.3)
    ap.add_argument("--tz", type=parse_tz, default="local")
    ap.add_argument("--jobs", type=int, default=None,
                    help="capture units scanned in parallel (default: CPUs; 1 = serial; "
                         "outputs are byte-identical for any N)")
    ap.add_argument("--no-resume", action="store_true",
                    help="ignore an existing units.jsonl and scan every unit again")
    ap.add_argument("--incremental", action="store_true",
                    help="scan only new/modified units at full cost; the rest reuses "
                         "units.jsonl and the shared cache (complete outputs, pointer in "
                         "OUTDIR/scan-state.json)")
    ap.add_argument("--since", default=None,
                    help="with --incremental (implied): re-scan journal hits with any member "
                         "newer than this cutoff - relative (7d/24h/30m), epoch seconds, "
                         "or ISO date/datetime")
    ap.add_argument("--state-file", default=None,
                    help="with --incremental (implied): state-pointer location "
                         "(default: OUTDIR/scan-state.json)")
    ap.add_argument("--mock")
    ap.add_argument("--gpu-provider", default="cpu",
                    choices=("cpu", "auto", "cuda", "dml", "directml", "coreml"),
                    help="opt-in onnxruntime ExecutionProvider (default: cpu; auto tries "
                         "CUDA/DirectML/CoreML then CPU; a missing GPU backend warns and "
                         "falls back to CPU)")
    ap.add_argument("--gpu-concurrency", type=int, default=None,
                    help="max simultaneous GPU inference runs on the shared session "
                         "(default: 1; higher needs more VRAM; CPU inference is never "
                         "capped; recorded in plan.json/units.jsonl)")
    ap.add_argument("--gpu-mem-limit", default=None,
                    help="cap the CUDA arena, e.g. 8GB, 512MB or bytes "
                         "(default: none; arena is always kSameAsRequested)")
    ap.add_argument("--progress", choices=("on", "off"), default="on",
                    help="stderr progress lines (default: on); stdout/plan.json identical either way")
    ap.add_argument("--export-review", default=None)
    ap.add_argument("--tie-break-provider", default=None)
    ap.add_argument("--review-size", type=int, default=384)
    a = ap.parse_args(argv)
    if a.dense is not None and a.dense <= 0:
        ap.error("--dense needs a positive rate (samples per second)")
    if a.extract_batch is not None and a.extract_batch < 1:
        ap.error("--extract-batch must be >= 1")
    if (a.infer_batch or 0) < 1:
        ap.error("--infer-batch must be >= 1")
    gpu_concurrency = classify.GPU_INFER_CONCURRENCY_DEFAULT \
        if a.gpu_concurrency is None else a.gpu_concurrency
    if gpu_concurrency < 1:
        ap.error("--gpu-concurrency must be >= 1")
    try:
        gpu_mem_limit = classify.parse_gpu_mem_limit(a.gpu_mem_limit)
    except ValueError as exc:
        sys.exit("bad --gpu-mem-limit: %s" % exc)
    if not a.mock:
        rc = _maybe_reexec(argv)
        if rc:
            return rc
    prog = _Progress(a.progress == "on")
    # #628: remove work dirs left behind by a previous scan killed abruptly
    # (SIGKILL/TerminateProcess); live scans and non-owned/no-marker dirs stay.
    stale_removed = cleanup_stale_work_dirs()
    if stale_removed:
        sys.stderr.write("cleaned %d stale media-sensitive temp dir(s) from an interrupted scan\n"
                         % len(stale_removed))

    roots = []
    for raw in a.roots:
        r = os.path.realpath(raw)
        if not os.path.isdir(r):
            sys.exit("not a folder: %s" % raw)
        if in_photoslibrary(r):
            sys.exit("refusing to scan inside a Photos library: %s (export the originals first)" % r)
        # SENS-SCAN-OVERLAP-ROOTS (#465): a repeated, nested or symlink-aliased
        # root is already covered by an earlier/outer root; never walk it twice.
        if any(ml.path_inside(r, kept) for kept in roots):
            continue
        roots = [kept for kept in roots if not ml.path_inside(kept, r)]
        roots.append(r)
    out = os.path.realpath(a.out)
    # Golden rule: refuse *.photoslibrary before any read/write (SEC-R02-02).
    ml.refuse_if_photos_library(a.out, out, what="--out")
    if a.cache:
        ml.refuse_if_photos_library(a.cache, what="--cache")
    if a.state_file:
        ml.refuse_if_photos_library(a.state_file, what="--state-file")
    # S38 (PhotoDNA contrast: local-only tool, no remote lookups/uploads):
    # a remote-looking path would silently become a weird local folder.
    for flag, value in (("--export-review", a.export_review), ("--state-file", a.state_file)):
        if isinstance(value, str) and re.match(r"^[A-Za-z][A-Za-z0-9+.-]*://", value.strip()):
            sys.exit("%s must be a local path (this tool never uses the network): %s" % (flag, value))
    for r in roots:
        if _inside(r, out):
            sys.exit("--out must be OUTSIDE the scanned folders (nothing is written there): %s" % out)
    provider = (a.tie_break_provider or "").strip()
    if a.export_review is not None and not a.export_review.strip():
        sys.exit("--export-review needs a directory (got an empty value)")
    export_dir = os.path.realpath(a.export_review) if (a.export_review or "").strip() else None
    if export_dir and not provider:
        sys.exit("--export-review needs --tie-break-provider (name the remote provider in the per-run consent)")
    if a.tie_break_provider and not export_dir:
        sys.exit("--tie-break-provider needs --export-review (opt-in export directory)")
    if export_dir:
        for r in roots:
            if _inside(r, export_dir):
                sys.exit("--export-review must be OUTSIDE the scanned folders: %s" % export_dir)
            if _inside(export_dir, r):
                sys.exit("--export-review must not contain a scanned root: %s" % r)
        if ml.photos_library_hit(export_dir):
            sys.exit("refusing --export-review inside a Photos library (*.photoslibrary), "
                     "which is managed by Photos.app and is never modified: %s" % export_dir)
        if _inside(out, export_dir) or _inside(export_dir, out):
            sys.exit("--export-review must not overlap --out (keep the private export "
                     "separate from the report): %s" % export_dir)
        if (a.review_size or 0) < 16 or (a.review_size or 0) > 1024:
            sys.exit("--review-size must be 16..1024")
        try:
            frames_probe = os.path.join(export_dir, "frames")
            os.makedirs(frames_probe, exist_ok=True)
            probe = os.path.join(frames_probe, ".tie-break-write-test")
            with open(probe, "w", encoding="utf-8") as fh:
                fh.write("ok")
            os.remove(probe)
        except OSError as exc:
            sys.exit("cannot use --export-review %s: %s" % (export_dir, exc))

    try:
        backend = classify.load_backend(a.mock, a.models_dir, second_opinion=not a.no_second_opinion,
                                        gpu_provider=a.gpu_provider,
                                        gpu_concurrency=gpu_concurrency,
                                        gpu_mem_limit=gpu_mem_limit)
    except classify.BackendUnavailable as exc:
        sys.stderr.write(
            "Cannot scan: %s\nNothing was guessed or scanned. Fix with:\n"
            "  bash %s --json     # doctor (onnxruntime + numpy)\n"
            "  python3 -I %s         # downloads the verified models (asks first)\n" % (
                exc, os.path.join(HERE, "check_prereqs.sh"), os.path.join(HERE, "fetch_models.py")))
        return 3
    except ValueError as exc:
        sys.exit("bad gpu option: %s" % exc)
    if getattr(backend, "gpu_warning", None):
        sys.stderr.write("warning: %s\n" % backend.gpu_warning)
    if getattr(backend, "gpu_used", "cpu") != "cpu":
        # One line for the owner's VRAM before/after measurements (#223).
        sys.stderr.write(
            "gpu: provider %s (requested %s), inference concurrency %d, arena %s%s\n" % (
                backend.gpu_used, backend.gpu_requested, backend.gpu_concurrency,
                backend.arena_extend_strategy,
                (", mem cap %d bytes" % backend.gpu_mem_limit)
                if backend.gpu_mem_limit else ""))
    try:
        hw_requested = fr.normalize_hwaccel(a.hwaccel)
    except ValueError as exc:
        sys.exit("bad --hwaccel: %s" % exc)
    hw_method = fr.resolve_hwaccel(hw_requested, fr.hwaccels())
    if hw_requested != "off" and hw_method is None:
        sys.stderr.write("warning: hwaccel %s unavailable on this machine (CPU used)\n"
                         % hw_requested)
    hw_used = hw_method or "cpu"
    hwstate = {"method": hw_method, "requested": hw_requested,
               "warned": False, "lock": threading.Lock()}
    if a.no_blur:
        sys.stderr.write("WARNING: --no-blur: report thumbnails will NOT be blurred. Keep the report private.\n")
    th = tiers.thresholds(a.sensitive_at, a.review_at)
    os.makedirs(out, exist_ok=True)
    thumbs_dir = os.path.join(out, "thumbs")  # wiped or kept at the resume decision below

    skipped = []
    now = time.time()
    cache = ml.SharedCache(a.cache) if a.cache else None
    files, placeholders, fresh = [], set(), set()
    seen_files = set()
    trash_dirs = []
    system_dirs = []
    for root, p in walk(roots, skipped,
                        include_takeout_trash=a.include_takeout_trash,
                        trash_dirs=trash_dirs, system_dirs=system_dirs):
        # #465: one physical file belongs to exactly one capture unit even when
        # overlapping/aliased roots reach it; the canonical key (realpath + NFC
        # + casefold) also keeps uid/temp PNG/thumb names unique per unit.
        key = ml.norm_path_key(p)
        if key in seen_files:
            continue
        seen_files.add(key)
        files.append((root, p))
    prog.walk(len(files))
    # G5: files the user listed (e.g. repair-first from media-repair). Loaded
    # here, applied per whole unit AFTER the S09 exclusion below: S09 runs on
    # the full walk first, so a listed still never leaks its motion part into
    # the models; a listed file then holds back its entire capture unit.
    exclude_src = None
    exclude_set = set()
    if a.exclude_list:
        exclude_src = os.path.abspath(a.exclude_list)
        if not os.path.isfile(exclude_src):
            sys.exit("--exclude-list not found: %s" % a.exclude_list)
        exclude_set = ml.load_exclude_list(exclude_src)
    walked_paths = [p for _, p in files]
    # User rule: Live Photo units and HEIC/HEIF files are excluded BEFORE any decode, frame, thumbnail
    # or model call (only metadata/headers are read).
    try:
        stem_groups_all = stem_groups(files)
        excluded, unreadable = find_excluded(files, prog, cache, a.min_age * 60,
                                             groups=stem_groups_all)
    except RuntimeError as exc:
        sys.stderr.write("Cannot scan: %s\nWithout exiftool the Live Photo/HEIC exclusion cannot be "
                         "verified, so nothing was scanned.\n" % exc)
        return 3
    excl_paths = {e["path"] for e in excluded}
    # fresh/placeholder members land in `unreadable` without any read (#238):
    # their reason says why they wait instead of blaming unreadable metadata.
    # The whole stem unit waits together, so expand the check to stem siblings:
    # a settled same-stem file waits with its fresh pair (reused camera
    # counter), and vice versa - neither reason invents a verdict.
    stem_of = {}
    for g in stem_groups_all:
        for m in g["members"]:
            stem_of[m] = g["members"]
    for p in sorted(unreadable):
        sibs = stem_of.get(p, [p])
        if any(is_placeholder(q) or (a.min_age and _is_fresh(q, now, a.min_age * 60))
               for q in sibs):
            reason = ml.unit_skip_reason(sibs, now, a.min_age * 60) or \
                "metadata unreadable: Live Photo/HEIC exclusion cannot be verified"
            skipped.append({"path": p, "reason": reason})
        else:
            skipped.append({"path": p, "reason": "metadata unreadable: Live Photo/HEIC exclusion cannot be verified"})
    files = [(r, p) for r, p in files if p not in excl_paths and p not in unreadable]
    for root, p in files:
        if ext_of(p) in ml.MEDIA_EXT or ext_of(p) in ml.SIDECAR_EXT:
            if is_placeholder(p):
                placeholders.add(p)
            elif a.min_age and now - os.stat(p).st_mtime < a.min_age * 60:
                fresh.add(p)
    groups = []
    units_in = []
    try:
        tz = ml.tzinfo(a.tz)
    except (ValueError, RuntimeError) as exc:
        sys.exit(str(exc))
    dirs, _ = ml.collect(files)
    # metadata first: capture units are formed from capture evidence (same rules as
    # media-organize, references/grouping.md in that skill). exiftool_json runs with
    # `-n`, so Duration arrives numeric; Takeout times come from the claimed sidecars.
    # P1: placeholders and fresh files are NEVER read (a read would trigger the
    # cloud download, or catch a half-written file). They still join their unit
    # with empty metadata, and the whole unit waits below.
    noread = {os.path.abspath(p) for p in placeholders | fresh}
    paths = [p for info in dirs.values() for _, p in info["media"]
             if os.path.abspath(p) not in noread] + \
            [p for info in dirs.values() for _, p in info["side"].values()
             if p.lower().endswith(".xmp") and os.path.abspath(p) not in noread]
    try:
        meta = exiftool_batched(paths, prog, cache=cache, min_age_s=a.min_age * 60)
    except RuntimeError as exc:
        sys.stderr.write("WARNING: %s - embedded dates unavailable; only filename dates are used.\n" % exc)
        meta = {}
    raw_units, side_others, _ = ml.build_units(dirs, meta, tz, no_read=noread)
    for g in sorted(raw_units, key=lambda g: g["main"]):
        g = {"dir": g["dir"], "root": g["root"], "members": g["members"] + g["edited"],
             "sidecars": g["sidecars"], "takeout": g["takeout"], "takeouts": g["takeouts"]}
        groups.append(g)
    for _, p, reason in side_others:
        skipped.append({"path": p, "reason": reason})
    for g in groups:
        allp = g["members"] + g["sidecars"] + list(g["takeouts"].values())
        # X03 whole-unit gate (shared helper): a young member or a cloud placeholder
        # holds back the whole unit, so runs never split a capture in two.
        reason = ml.unit_skip_reason(allp, now, a.min_age * 60)
        if reason is not None:
            for p in g["members"]:
                skipped.append({"path": p, "reason": reason})
            continue
        if exclude_set and any(ml.is_excluded(p, exclude_set) for p in allp):
            for p in g["members"] + g["sidecars"]:
                skipped.append({"path": p, "reason": ml.EXCLUDE_LIST_REASON})
            continue
        units_in.append(g)  # (placeholder/fresh/exclude-list holdbacks `continue` above)

    # Dense mode fails fast: refuse the whole run before decoding a single frame when any
    # video would need more than DENSE_CAP dense instants (never silently truncate the rate).
    # The probed durations are reused by the unit workers, so no file is probed twice.
    durations = {}
    if a.dense:
        for g in units_in:
            for p in g["members"]:
                if ext_of(p) in ml.VIDEO_EXT and p not in durations:
                    durations[p] = fr.probe_duration(p)
        for p, dur in sorted(durations.items()):
            if dur is None:
                continue
            try:
                fr.dense_times(dur, a.dense)
            except fr.DenseCapExceeded as exc:
                sys.exit("dense sampling refused for %s: %s" % (p, exc))

    unmatched = ml.find_unmatched_excludes(exclude_src, walked_paths) if exclude_src else []
    # meta was already read above (grouping needs the same capture evidence); reuse it
    # for the capture dates.
    second_on = not a.no_second_opinion and (backend.name != "mock" or backend.second_on)
    want_journal = journal_settings(a, th, second_on, backend)
    journal_path = os.path.join(out, JOURNAL_NAME)
    # ---- incremental state (issue #205) -------------------------------------
    # The pointer never gates correctness: a journal miss is always scanned
    # (new paths even with old mtimes - Takeout extraction preserves old
    # dates, so the journal seen-set, not the mtime, decides "new"). --since
    # only forces re-scanning of journal hits with a member newer than the
    # cutoff; older hits stay reused. Full runs skip all of this entirely.
    incremental = bool(a.incremental or a.since is not None or a.state_file is not None)
    incr_since_ns, incr_path = None, None
    if incremental:
        # S35 (Immich local-only): the state pointer is a write; it must never
        # land inside the library it describes. realpath on both sides: on
        # Windows TEMP paths carry 8.3 short names (RUNNER~1) that abspath keeps
        # while realpath expands, so a lexical compare would miss the nesting.
        incr_path = os.path.realpath(ml.resolve_state_path(out, a.state_file))
        ml.refuse_if_photos_library(a.state_file, incr_path, what="--state-file")
        for r in roots:
            if _inside(r, incr_path):
                sys.exit("--state-file must be OUTSIDE the scanned folders (nothing is written there): %s"
                         % incr_path)
        if a.since is not None:
            try:
                incr_since_ns = ml.parse_since(a.since)
            except ValueError as exc:
                sys.exit("bad --since: %s" % exc)
        else:
            prev_state = ml.load_scan_state(incr_path, "media-sensitive")
            incr_since_ns = prev_state.get("since_ns") if prev_state else None
        if incr_since_ns is None:
            sys.stderr.write("incremental: no prior state - scanning everything "
                             "(pointer saved for the next run)\n")
    tasks = [(g, hashlib.sha256(g["members"][0].encode("utf-8", "surrogateescape")).hexdigest()[:16])
             for g in units_in]
    # S-RESUME (#146): reuse journal units whose files are untouched and whose
    # inference settings match; membership (roots, --min-age, --exclude-list) is
    # reconciled instead: dropped units are forgotten, new files are scanned.
    resume, jmap = False, {}
    fresh_reset = False  # settings changed: journal already truncated to the new header above
    if a.no_resume:
        if os.path.exists(journal_path):
            sys.stderr.write("resume: --no-resume: ignoring %s (full rescan)\n" % journal_path)
    elif os.path.exists(journal_path):
        old, jmap, torn = load_journal(journal_path)
        diff = header_diff(old, want_journal)
        if diff:
            # P7-CORRECT (#238): the 304/787 report said "units.jsonl kept for
            # reference" while opening the journal with "w". The journal is the
            # resume state, not a reference copy: on settings change it is
            # TRUNCATED to header-only before the first unit is appended (a
            # crash then resumes an empty journal, never a mix of old and new
            # verdicts), and the old verdicts are preserved next to it as
            # units.jsonl.prev (same basename the message names).
            prev_path = journal_path + ".prev"
            try:
                if os.path.isfile(journal_path):
                    shutil.copyfile(journal_path, prev_path)
            except OSError as exc:
                sys.stderr.write("resume: could not preserve %s (%s); "
                                 "keeping the old journal untouched\n"
                                 % (JOURNAL_NAME, exc))
                jmap = {}
                diff = []
            else:
                try:
                    jf_keep = open(journal_path, "w", encoding="utf-8")
                    jf_keep.write(json.dumps({"type": "header", "settings": want_journal},
                                             sort_keys=True, ensure_ascii=False) + "\n")
                    jf_keep.flush()
                    os.fsync(jf_keep.fileno())
                    jf_keep.close()
                except OSError as exc:
                    sys.stderr.write("resume: could not reset %s (%s); "
                                     "keeping the old journal untouched\n"
                                     % (JOURNAL_NAME, exc))
                    jmap = {}
                    diff = []
                else:
                    sys.stderr.write("resume: journal settings changed (%s): reprocessing every unit "
                                     "(%s kept for reference)\n" % (", ".join(diff), JOURNAL_NAME + ".prev"))
                    jmap = {}
                    fresh_reset = True
        else:
            resume = True
            if torn:
                sys.stderr.write("resume: ignored %d torn journal line(s)\n" % torn)
    if resume:
        os.makedirs(thumbs_dir, exist_ok=True)  # keep the resumed thumbnails
    else:
        if os.path.isdir(thumbs_dir):
            shutil.rmtree(thumbs_dir)  # ours: regenerated on a fresh scan
        os.makedirs(thumbs_dir)
    units, todo = [], []
    for g, uid in tasks:
        ju = jmap.get(uid)
        # --since: re-scan hits with a member newer than the cutoff (bounded
        # rescan); older hits stay reused, misses always scan.
        forced = (incremental and incr_since_ns is not None
                  and any(ml.changed_since(p, incr_since_ns)
                          for p in g["members"] + list(g.get("sidecars", ()))
                          + list(g.get("takeouts", {}).values())))
        if ju is not None and not forced and journal_hit(ju, g) and thumb_ok(out, ju):
            units.append(ju)
        else:
            todo.append((g, uid))
    n_resumed = len(units)
    if resume:
        sys.stderr.write("resume: reusing %d/%d units from %s\n"
                         % (n_resumed, len(tasks), JOURNAL_NAME))
    try:
        jf = open(journal_path, "a" if (resume or fresh_reset) else "w", encoding="utf-8")
    except OSError as exc:
        sys.exit("cannot write the journal %s: %s" % (journal_path, exc))
    if not resume and not fresh_reset:
        jf.write(json.dumps({"type": "header", "settings": want_journal},
                            sort_keys=True, ensure_ascii=False) + "\n")
        jf.flush()
        os.fsync(jf.fileno())
    try:
        fail_after = int(os.environ.get("MEDIA_SENSITIVE_FAIL_AFTER") or 0)
    except ValueError:
        fail_after = 0  # tests only: _exit(FAIL_EXIT) after N appended units
    try:
        interrupt_after = int(os.environ.get("MEDIA_SENSITIVE_TEST_INTERRUPT_AFTER") or 0)
    except ValueError:
        interrupt_after = 0  # tests only: raise KeyboardInterrupt after N appended units
    work = create_work_dir()
    n_new = 0

    def interrupted():
        """Ctrl+C with workers in flight: every completed unit is already in the
        journal (append+fsync per unit), so closing it is enough and the next
        run continues. Pool threads are non-daemon, so exit promptly."""
        try:
            jf.close()
        except OSError:
            pass
        prog.heartbeat_stop()
        shutil.rmtree(work, ignore_errors=True)
        sys.stderr.write("interrupted: progress saved in %s (%d/%d units); "
                         "re-run the same command to resume\n"
                         % (journal_path, len(units), len(tasks)))
        sys.stderr.flush()
        os._exit(130)

    jobs = _default_jobs() if a.jobs is None else a.jobs
    if jobs < 1:
        ap.error("--jobs must be >= 1")
    # S-PAR: one worker per capture unit (onnxruntime releases the GIL, so threads
    # win on multicore). Results arrive in completion order and the outputs are
    # sorted before writing, so stdout/plan.json/report.csv are byte-identical
    # for any N; --jobs stays out of `settings` for the same reason. The main
    # thread appends each completed unit to the journal (single writer: no lock).
    prog.heartbeat_start("unidades")  # covers scene_times + scan_group (long videos)
    t_units = time.time()
    try:
        if jobs > 1 and len(todo) > 1:
            with ThreadPoolExecutor(max_workers=min(jobs, len(todo)),
                                    thread_name_prefix="unit") as ex:
                futs = {ex.submit(_scan_unit, g, uid, backend, th, a, work, thumbs_dir,
                                  meta, tz, cache, a.min_age * 60, durations, hwstate): uid
                        for g, uid in todo}
                try:
                    for f in as_completed(futs):
                        u = f.result()
                        units.append(u)
                        append_journal(jf, u)
                        n_new += 1
                        prog.unit(len(units), len(tasks), u.get("n_frames", 0), t_units)
                        if interrupt_after and n_new >= interrupt_after:
                            raise KeyboardInterrupt(
                                "simulated Ctrl+C (MEDIA_SENSITIVE_TEST_INTERRUPT_AFTER)")
                        if fail_after and n_new >= fail_after:
                            os._exit(FAIL_EXIT)
                except KeyboardInterrupt:
                    for ff in futs:
                        ff.cancel()
                    ex.shutdown(wait=False, cancel_futures=True)
                    interrupted()
        else:
            try:
                for g, uid in todo:
                    u = _scan_unit(g, uid, backend, th, a, work, thumbs_dir,
                                   meta, tz, cache, a.min_age * 60, durations, hwstate)
                    units.append(u)
                    append_journal(jf, u)
                    n_new += 1
                    prog.unit(len(units), len(tasks), u.get("n_frames", 0), t_units)
                    if interrupt_after and n_new >= interrupt_after:
                        raise KeyboardInterrupt(
                            "simulated Ctrl+C (MEDIA_SENSITIVE_TEST_INTERRUPT_AFTER)")
                    if fail_after and n_new >= fail_after:
                        os._exit(FAIL_EXIT)
            except KeyboardInterrupt:
                interrupted()
    finally:
        prog.heartbeat_stop()
        shutil.rmtree(work, ignore_errors=True)
    try:
        jf.close()
    except OSError:
        pass
    prog.done(len(units_in), t_units)
    prog.close()
    units.sort(key=lambda u: u["files"][0]["path"])
    skipped.sort(key=lambda s: (s["path"], s["reason"]))
    settings = {"thresholds": {k: round(v, 4) for k, v in sorted(th.items())},
                "min_age_min": a.min_age, "even_points": a.even_points, "dense_rate": a.dense,
                "scene_threshold": a.scene_threshold,
                "hwaccel": hw_requested, "hwaccel_used": hw_used,
                "exclude_list": exclude_src,
                "exclude_list_unmatched": len(unmatched),
                "second_opinion": second_on,
                "blur": not a.no_blur, "roots": sorted(roots), "classifier": backend.info,
                "provisional_thresholds": True,
                "tie_break": {"exported": bool(export_dir), "provider": provider or None,
                              "size": a.review_size if export_dir else None,
                              "second_opinion": second_on if export_dir else None}}
    if a.include_takeout_trash:
        settings["include_takeout_trash"] = True
    trash_info = ml.takeout_trash_info(trash_dirs, a.include_takeout_trash)
    incr_info = None
    if incremental:
        # Complete outputs, like a full run: only new/modified units were
        # scanned at full cost, the rest came from the journal/cache.
        # (n_resumed was captured before the workers appended fresh units.)
        incr_info = {"mode": "incremental", "since": a.since,
                     "since_ns": incr_since_ns,
                     "reused": n_resumed, "processed": len(tasks) - n_resumed,
                     "state_file": incr_path}
    write_outputs(out, units, skipped, excluded, settings, a, incremental=incr_info,
                  takeout_trash=trash_info if trash_info["folders"] else None)
    if incr_info is not None:
        # State pointer for the next --incremental run (only on success).
        max_ns = incr_since_ns or 0
        for p in walked_paths:
            try:
                stamp = os.stat(p).st_mtime_ns
            except OSError:
                continue
            if stamp > max_ns:
                max_ns = stamp
        if max_ns <= 0:
            max_ns = time.time_ns()
        ml.save_scan_state(incr_path, "media-sensitive", roots, max_ns,
                           {"reused": n_resumed, "processed": len(tasks) - n_resumed})
    prune_thumbs(thumbs_dir, units)
    try:
        compact_journal(journal_path, want_journal, units)
    except OSError as exc:
        sys.stderr.write("warning: could not compact %s: %s\n" % (journal_path, exc))
    if export_dir:
        try:
            queue = export_tie_break(units, th, export_dir, provider, a.review_size,
                                     second_on)
        except OSError as exc:
            sys.exit("tie-break export failed: %s" % exc)
        if second_on:
            print("tie-break export: %d disagreeing review unit(s) -> %s (provider: %s). "
                  "Keep it private; delete it after merging the verdicts." % (
                      len(queue), os.path.join(export_dir, "review_queue.json"), provider))
        else:
            print("tie-break export: skipped (no local second opinion, so no unit can "
                  "disagree): wrote an empty queue to %s; %d review unit(s) stay local." % (
                      os.path.join(export_dir, "review_queue.json"),
                      sum(1 for u in units if u["tier"] == "review")))
    s = {t: sum(1 for u in units if u["tier"] == t) for t in ("sensitive", "review", "safe")}
    if cache is not None:
        pruned = cache.prune(roots)
        cache.commit()
        sys.stderr.write("content cache: sha256 %d hits %d misses, exiftool %d hits %d misses, pruned %d (%s)\n"
                         % (cache.hits("sha256"), cache.misses("sha256"), cache.hits("exiftool"),
                            cache.misses("exiftool"), pruned, a.cache))
        cache.close()
    print("scanned %d unit(s): %d sensitive, %d review, %d safe; %d skipped; %d excluded (Live Photo/HEIC, not analysed). Report: %s" % (
        len(units), s["sensitive"], s["review"], s["safe"], len(skipped), len(excluded), os.path.join(out, "report.html")))
    return 0


if __name__ == "__main__":
    sys.exit(main())
