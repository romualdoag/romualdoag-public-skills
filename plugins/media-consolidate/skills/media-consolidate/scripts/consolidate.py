#!/usr/bin/env python3
"""One entry point that consolidates photo/video dumps into a single library.

Thin state machine: no media logic of its own. Every media decision is made by
a sibling skill script run through subprocess (argument list, never shell).
Each mutating stage needs a confirmation token that only its own dry-run
prints. Full checkpoint flow per stage: scan -> dry-run -> apply.

Usage:
  consolidate.py init     --state STATE --source PATH[=LABEL] ... --dest DEST [--tz TZ]
                          [--work DIR] [--work-mode copy|in-place|move] [--reference DIR ...]
                          [--min-age MIN] [--skip STAGE ...] [--skills-dir DIR ...]
  consolidate.py doctor   --state STATE [--json] [--install --yes [--all]]
  consolidate.py status   --state STATE [--json] [--shareable]
  consolidate.py next     --state STATE
  consolidate.py scan     --state STATE STAGE [stage options ...] [--quiet]
  consolidate.py dry-run  --state STATE STAGE [stage options ...] [--quiet]
  consolidate.py apply    --state STATE STAGE --confirm TOKEN [--quiet]
  consolidate.py accept   --state STATE STAGE
  consolidate.py skip     --state STATE STAGE --reason TEXT
  consolidate.py rescan   --state STATE STAGE [stage options ...] [--quiet]
  consolidate.py undo     --state STATE --to STAGE [--dry-run] [--confirm TOKEN] [--quiet]
  consolidate.py release  --state STATE --what convert-backup|duplicates [--include-warned]
                          [--dry-run] [--confirm TOKEN] [--quiet]
  consolidate.py report   --state STATE [--shareable]

Stages: intake -> repair -> dedup (+social-stamp sub-step) -> organize -> sensitive
-> declutter (optional) -> convert (#667: convert runs after sensitive and
declutter so files those stages quarantine/move out are never encoded or backed
up; sensitive still runs before declutter). Optional declutter (opt-in at init
with --with-declutter, default off) only moves owner-approved `junk` labels to
`_declutter/` (or the explicit delete option with its own dry-run token).
The dedup stage also runs media-dedup's social_scan/social_apply (confirmed
tiers only by default; `likely` rows are listed for review, never moved) and the
global undo chains social_undo.py for it (--no-social opts the stage out).
`dry-run dedup --social-labels labels.csv` selects only `approve` rows from the
review labels (including reviewed `likely` rows), quarantines only (never
deletes) and binds the labels file to the confirm token.
`--quiet` silences stderr progress (children inherit MEDIA_QUIET); tokens and
dry-run text are unaffected. Zip/tgz sources require `--work-mode copy`.
Exit codes: 0 ok, 1 sibling failed, 2 usage, 3 sibling partial refusal,
4 missing/incompatible sibling, 5 stale, 6 token mismatch / missing approval,
7 not enough space, 8 locked, 130 interrupted (Ctrl+C: journals flushed,
re-run the same command to resume).

Python 3.9+ standard library only; no network; no media logic.
"""
import argparse
import ast
import csv
import datetime as dt
import hashlib
import json
import os
import re
import secrets
import shutil
import stat
import subprocess
import sys
import tarfile
import threading
import time
import unicodedata
import zipfile
from collections import namedtuple
from concurrent.futures import ThreadPoolExecutor

TOOL = "media-consolidate"
VERSION = "2.0.15"
SCHEMA = 1
# vendored shared helpers (tools/sync_shared.py keeps the copy identical to
# shared/medialib.py); guarded so a missing copy degrades to no progress lines
try:
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import medialib as ml
except ImportError:  # pragma: no cover
    ml = None
# Explicit bash path: a bare "bash" lets Windows resolve System32\bash.exe
# (the WSL launcher) before PATH, running the sibling doctors under the wrong shell.
BASH = shutil.which("bash") or "bash"

STAGES = ["intake", "repair", "dedup", "organize", "sensitive", "declutter", "convert"]
# Optional stages are opt-in at init (--with-declutter) and absent from default
# flows, which stay byte-identical to the pre-declutter pipeline. When present
# declutter runs after sensitive (never in its galleries) and before convert
# (its quarantined files are not converted).
OPTIONAL_STAGES = {"declutter"}
# #667 (owner decision 2026-12-24, reverses #519): convert runs AFTER sensitive
# and declutter, so files quarantined/moved out by them are never converted or
# backed up (time and local disk saved). State files carry this marker so a run
# created with the old order (convert-before-sensitive) is refused with a clear
# message, never reordered midway.
STAGE_ORDER = "sensitive-before-convert"
PLAN_SUBDIR = {
    "intake": "00-intake",
    "repair": "01-repair",
    "dedup": "02-dedup",
    "organize": "03-organize",
    "sensitive": "04-sensitive",
    "declutter": "05-declutter",
    "convert": "06-convert",
}
# Social-stamp (issue #290) runs as a SUB-STEP of the dedup stage, not as its own
# stage (no renumbering of plans/NN-*, no new STAGES entry): the scripts live
# in media-dedup (social_scan/social_apply/social_undo.py) and the dedup stage
# runs them right after its own scan/dry-run/apply, plus social_undo.py on
# global undo. The sub-step owns plans/02-dedup/social/ (its summary.txt and
# journal.jsonl would otherwise collide with the dedup sibling's own files).
SOCIAL_SCRIPTS = ("social_scan.py", "social_apply.py", "social_undo.py")
SOCIAL_SUBDIR = "social"
SOCIAL_PLAN = "social_plan.json"
SOCIAL_JOURNAL = "journal.jsonl"
# #591: when a selected social row is a duplicate that dedup moves/moved, the
# social child gets a filtered copy of the plan (and labels) without it, and
# consolidate reports it as already handled by dedup instead of a refusal.
SOCIAL_EFFECTIVE_PLAN = "social_plan.effective.json"
SOCIAL_EFFECTIVE_LABELS = "labels.effective.csv"
# stage -> sibling skill (intake is done by consolidate itself)
STAGE_SKILL = {
    "repair": "media-repair",
    "dedup": "media-dedup",
    "organize": "media-organize",
    "sensitive": "media-sensitive",
    "convert": "media-convert",
    "declutter": "media-declutter",
}
SKILL_STAGE = {v: k for k, v in STAGE_SKILL.items()}
MIN_VERSION = {
    "media-repair": (1, 0, 0),
    "media-dedup": (1, 0, 0),
    "media-organize": (1, 0, 0),
    "media-sensitive": (1, 0, 0),
    "media-convert": (1, 0, 0),
    "media-declutter": (1, 0, 0),
}
NEEDED_SCRIPTS = {
    "media-repair": ["diagnose.py"],
    "media-dedup": ["scan.py", "apply.py", "undo.py"],
    "media-organize": ["scan.py", "apply.py", "undo.py", "recover_dates.py"],
    "media-sensitive": ["fetch_models.py", "scan.py", "apply.py", "undo.py"],
    "media-convert": ["scan.py", "apply.py", "undo.py"],
    "media-declutter": ["declutter_scan.py", "apply.py", "undo.py"],
}
# Stage options forwarded to siblings (allowlist; everything else is refused).
ALLOWLIST = {
    "intake": {"--jobs", "--takeout-trash"},
    "repair": {"--jobs"},
    "dedup": {"--exact-only", "--workers", "--jobs", "--cache", "--no-thumbs",
              "--exclude-list", "--no-pixel", "--ocr", "--no-social",
              "--social-action", "--social-labels", "--dedup-exact-action",
              "--merge-metadata", "--keeper-overrides", "--keeper-override",
              "--incremental", "--since", "--state-file",
              "--related-detail"},
    "organize": {"--accept-date-only", "--overrides", "--include-sensitive",
                 "--layout", "--video-local", "--exclude-list",
                 "--incremental", "--since", "--state-file"},
    "sensitive": {"--disposition", "--tiers", "--no-second-opinion", "--mock",
                  "--exclude-list", "--gpu-provider", "--hwaccel",
                  "--incremental", "--since", "--state-file"},
    "convert": {"--profile", "--output", "--ac3", "--deinterlace", "--recompress",
                "--preset", "--crf", "--min-saving", "--include-revisar",
                "--jobs", "--exclude-list", "--accept-growth", "--skip-growth-risk",
                "--hwaccel", "--gpu-jobs", "--hybrid-route",
                "--incremental", "--since", "--state-file"},
    "declutter": {"--cache", "--organize-journal",
                  "--declutter-action", "--declutter-labels"},
}
# Never forwarded to a sibling apply/scan (our own --confirm/--apply govern that).
DENYLIST = {"--purge-quarantine", "--yes", "--confirm", "--no-backup", "--force",
            "--purge", "--delete"}
# Options that take a value (for allowlist parsing).
# NOTE: --limit/--only were removed here (orphans: in no ALLOWLIST entry).
# --no-social/--no-pixel/--no-thumbs are flags (never take a value), so they
# stay out of this set; consolidate consumes --no-social itself (never
# forwarded to a sibling).
OPT_WITH_VALUE = {"--jobs", "--workers", "--cache", "--overrides", "--layout", "--disposition",
                  "--tiers", "--mock", "--profile", "--output", "--ac3",
                  "--deinterlace", "--preset", "--crf", "--min-saving",
                  "--hwaccel", "--gpu-provider", "--gpu-jobs", "--hybrid-route",
                  "--reference", "--min-age", "--tz", "--dest", "--work",
                  "--work-mode", "--state", "--source", "--skip", "--skills-dir",
                  "--to", "--confirm", "--reason", "--ocr", "--takeout-trash",
                  "--social-action", "--social-labels", "--dedup-exact-action",
                  "--declutter-action", "--declutter-labels", "--organize-journal",
                  "--keeper-overrides", "--keeper-override",
                  "--since", "--state-file", "--exclude-list", "--only",
                  "--related-detail"}

SKIP_RULES = {
    "intake": "only with --work-mode in-place",
    "repair": "yes (recorded skipped; final report says not diagnosed)",
    "dedup": "yes with a warning (duplicates get _0001 names; no date evidence from copies; stamped re-downloads stay unless the social-stamp sub-step runs)",
    "organize": "never (it creates DEST)",
    "sensitive": "yes (also auto-offered when models are missing and the user declines)",
    "convert": "yes (a 0-item plan is marked done after the user saw it)",
    "declutter": "yes (optional stage: default off unless --with-declutter at init)",
}

EXIT_OK, EXIT_SIBLING_FAIL, EXIT_USAGE = 0, 1, 2
EXIT_PARTIAL, EXIT_SIBLING, EXIT_STALE = 3, 4, 5
EXIT_TOKEN, EXIT_SPACE, EXIT_LOCKED = 6, 7, 8


def eprint(msg):
    sys.stderr.write(str(msg) + "\n")


def sha256_bytes(data):
    return hashlib.sha256(data).hexdigest()


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def parse_version(text):
    try:
        return tuple(int(x) for x in str(text).strip().split("."))
    except ValueError:
        return ()


def read_frontmatter(path):
    """(name, version) from a SKILL.md frontmatter block; (None, None) if absent."""
    try:
        with open(path, encoding="utf-8") as fh:
            lines = fh.read().splitlines()
    except OSError:
        return None, None
    if not lines or lines[0].strip() != "---":
        return None, None
    name, version = None, None
    for line in lines[1:]:
        if line.strip() == "---":
            break
        if line.startswith("name:"):
            name = line.split(":", 1)[1].strip().strip("\"'")
        elif line.strip().startswith("version:"):
            version = line.split(":", 1)[1].strip().strip("\"'")
    return name, version


def atomic_write_json(path, obj):
    tmp = path + ".tmp-%d" % os.getpid()
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(obj, fh, indent=2, sort_keys=True)
        fh.write("\n")
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, path)


def _normalize_intake_inplace(state):
    """#527 item 2: a bad in-place intake record goes back to skipped.

    Before the fix, `scan/dry-run intake` in the default in-place mode was
    accepted (work is None), leaving status scanned/dry-run/failed and
    blocking every later stage. Such a state file is normalized on load.
    Returns True when the state changed.
    """
    cfg = state.get("config") or {}
    if cfg.get("work_mode") == "copy" or cfg.get("work") is not None:
        return False
    rec = (state.get("stages") or {}).get("intake")
    if not isinstance(rec, dict) or rec.get("status") not in ("scanned", "dry-run", "failed"):
        return False
    for key in ("dry_run", "dry_run_opts", "apply", "decisions", "undo"):
        rec.pop(key, None)
    rec["status"] = "skipped"
    rec["skip"] = {"at": time.strftime("%Y-%m-%dT%H:%M:%S"),
                   "reason": "work-mode in-place: sources are already a disposable copy"}
    return True


def _check_state_order(state):
    """#519/#667 item 5: refuse state files created with another stage order."""
    order = state.get("stage_order")
    if order == STAGE_ORDER:
        return
    if order == "convert-before-sensitive":
        eprint("this state was created with an older stage order (convert before "
               "sensitive); finish it with the previous media-consolidate version or "
               "start a new state - refusing to reorder a run midway (#667)")
    else:
        eprint("this state was created with an older stage order (or none); finish it "
               "with the previous media-consolidate version or start a new state - "
               "refusing to reorder a run midway (#667)")
    sys.exit(EXIT_USAGE)


def load_state(state_dir):
    path = os.path.join(state_dir, "consolidate.json")
    if not os.path.isfile(path):
        eprint("no state at %s (run init first)" % path)
        sys.exit(EXIT_USAGE)
    with open(path, encoding="utf-8") as fh:
        state = json.load(fh)
    _check_state_order(state)
    if _normalize_intake_inplace(state):
        save_state(state_dir, state)
    return state


def save_state(state_dir, state):
    from datetime import datetime, timezone
    state["updated"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    clean = {k: v for k, v in state.items() if k != "_state_dir"}
    atomic_write_json(os.path.join(state_dir, "consolidate.json"), clean)


def lock_path(state_dir):
    return os.path.join(state_dir, "consolidate.lock")


def _refuse_live_lock(state_dir):
    """Exit 8 when STATE already has a live lock, without creating anything.

    init runs this read-only probe before path validation so a refusal leaves
    no STATE/log/lock residue inside a protected tree; acquire_lock still does
    the authoritative check/write after validation.
    """
    path = lock_path(state_dir)
    if not os.path.isfile(path):
        return
    try:
        with open(path, encoding="utf-8") as fh:
            old = json.load(fh)
        pid = int(old.get("pid", -1))
        if _pid_alive(pid):
            eprint("locked by pid %d since %s (another run is active)"
                   % (pid, old.get("started", "?")))
            sys.exit(EXIT_LOCKED)
    except (OSError, ValueError):
        pass


def _pid_alive(pid):
    """True when a process with this pid exists AND is still running.

    os.kill(pid, 0) is the POSIX existence probe; on native Windows it is not
    a probe (TerminateProcess semantics), so a read-only handle probe is used
    there instead: WaitForSingleObject(handle, 0) is WAIT_TIMEOUT while the
    process runs and WAIT_OBJECT_0 once it exited. An open handle alone is not
    enough (a reaped child whose parent still holds its handle must read as
    dead), hence the wait test instead of a mere OpenProcess check - and
    GetExitCodeProcess is avoided (it needs query rights the probe must not
    assume). Proved against the real code page in CI windows-native.
    """
    if os.name == "nt":
        try:
            import ctypes
            from ctypes import wintypes
            k32 = ctypes.windll.kernel32
            k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
            k32.OpenProcess.restype = wintypes.HANDLE
            k32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
            k32.WaitForSingleObject.restype = wintypes.DWORD
            k32.CloseHandle.argtypes = [wintypes.HANDLE]
            k32.GetLastError.restype = wintypes.DWORD
            SYNCHRONIZE = 0x00100000
            WAIT_TIMEOUT = 258
            ERROR_ACCESS_DENIED = 5
            h = k32.OpenProcess(SYNCHRONIZE, False, pid)
            if not h:
                # Access denied means the pid exists but belongs to another
                # user (e.g. sudo): the lock holder is alive, not stale.
                # Only a missing pid reads as dead here.
                return k32.GetLastError() == ERROR_ACCESS_DENIED
            try:
                return k32.WaitForSingleObject(h, 0) == WAIT_TIMEOUT
            finally:
                k32.CloseHandle(h)
        except Exception:
            return False
    try:
        os.kill(pid, 0)
        return True
    except PermissionError:
        # EPERM: the pid exists but belongs to another user (e.g. sudo) -
        # the lock holder is alive, so the lock must be honoured. Only
        # ESRCH (no such process) reads as dead.
        return True
    except (OSError, ValueError):
        return False


def acquire_lock(state_dir):
    """Refuse when another live process holds the lock; replace a stale one.

    The lock stores only pid + started (UTC): no machine metadata. Legacy lock
    files carrying extra fields (e.g. host) are still parsed by pid/started.
    """
    path = lock_path(state_dir)
    from datetime import datetime, timezone
    info = {"pid": os.getpid(),
            "started": datetime.now(timezone.utc).isoformat(timespec="seconds")}
    if os.path.isfile(path):
        try:
            with open(path, encoding="utf-8") as fh:
                old = json.load(fh)
            pid = int(old.get("pid", -1))
            if _pid_alive(pid):
                eprint("locked by pid %d since %s (another run is active)"
                       % (pid, old.get("started", "?")))
                sys.exit(EXIT_LOCKED)
            eprint("warning: stale lock from pid %d replaced "
                   "(previous run did not finish cleanly)" % pid)
        except (OSError, ValueError):
            eprint("warning: unreadable lock file replaced")
    atomic_write_json(path, info)
    return info


def release_lock(state_dir, info):
    try:
        with open(lock_path(state_dir), encoding="utf-8") as fh:
            cur = json.load(fh)
        if cur.get("pid") == info.get("pid"):
            os.remove(lock_path(state_dir))  # only our own lock file
    except OSError:
        pass


def lock_status(state_dir):
    path = lock_path(state_dir)
    if not os.path.isfile(path):
        return "unlocked"
    try:
        with open(path, encoding="utf-8") as fh:
            old = json.load(fh)
        if _pid_alive(int(old.get("pid", -1))):
            return "locked by pid %s" % old.get("pid")
        return "stale (previous run did not finish cleanly)"
    except (OSError, ValueError):
        return "stale (previous run did not finish cleanly)"


def _walk_dirs(root, skip_dir=None):
    """Shared walk policy (ml.walk_dirs) with a minimal fallback when the
    vendored medialib copy is missing: symlink/junction folders are never
    descended into; link files are skipped by callers via lstat."""
    if ml is not None:
        return ml.walk_dirs(root, skip_dir=skip_dir)
    def fallback():
        for d, dirs, files in os.walk(root, topdown=True, followlinks=False):
            kept = []
            for name in sorted(dirs):
                full = os.path.join(d, name)
                if name == "media-repair-backup" or _is_system_dir_name(name):
                    continue
                if skip_dir is not None and skip_dir(name, full):
                    continue
                if os.path.islink(full):
                    continue
                kept.append(name)
            dirs[:] = kept
            yield d, dirs, files
    return fallback()


def _refuse_link_root(root, what="walk root"):
    if ml is not None:
        ml.refuse_link_root(root, what=what)


def _norm_path_key(p):
    """Canonical path comparison key: delegate to the shared helper."""
    if ml is not None:
        return ml.norm_path_key(p)
    try:
        rp = os.path.realpath(p)
    except OSError:
        rp = os.path.abspath(p)
    return unicodedata.normalize("NFC", rp).casefold()


def _path_inside(path, folder):
    """True when path is folder or under it, using the shared canonical key."""
    if ml is not None:
        return ml.path_inside(path, folder)
    p = _norm_path_key(path)
    f = _norm_path_key(folder)
    if p == f:
        return True
    base = f.rstrip(os.sep)
    if not base:
        return p.startswith(os.sep)
    return p.startswith(base + os.sep)


def takeout_trash_mode(state):
    """#577: `exclude` (default) or `include` from the state config."""
    cfg = (state or {}).get("config") or {}
    return "include" if cfg.get("takeout_trash") == "include" else "exclude"


def include_takeout_trash(state):
    return takeout_trash_mode(state) == "include"


_SYSTEM_DIR_FALLBACK = frozenset({
    "#recycle", "@recycle", "#snapshot", "@recently-snapshot",
    "$recycle.bin", "system volume information", "lost+found"})


def _is_system_dir_name(name):
    if ml is not None:
        return ml.is_system_dir_name(name)
    return (name or "").casefold() in _SYSTEM_DIR_FALLBACK


def _is_system_member(name):
    parts = str(name or "").replace("\\", "/").split("/")
    return any(_is_system_dir_name(p) for p in parts)


def _trash_skip(root, include_trash, trash_dirs=None, exts=None, system_dirs=None):
    """skip_dir callback for _walk_dirs: prune Google Takeout trash folders and
    system/recycle/snapshot folders (#646; always pruned, case-insensitive).

    Records each detected trash folder in `trash_dirs` (name/path/media count)
    even when included; returns True (prune) unless include_trash.
    """
    def skip(name, full):
        if _is_system_dir_name(name):
            if system_dirs is not None:
                if ml is not None:
                    nfiles = ml.count_dir_files(full, exts)
                else:
                    nfiles = sum(len(files) for _d, _dirs, files in os.walk(full))
                system_dirs.append({"path": full, "name": name, "files": nfiles})
            return True
        if name in ("_declutter",):
            return True
        if ml is not None and ml.is_takeout_trash_dir(full, root):
            if trash_dirs is not None:
                trash_dirs.append({
                    "path": full, "name": name,
                    "files": ml.count_takeout_trash_files(full, exts)})
            return not include_trash
        return False
    return skip


def walk_files(roots, include_takeout_trash=False, system_dirs=None):
    """Sorted (relpath, size, mtime_ns) of every regular file under roots."""
    out = []
    for root in roots:
        root = os.path.abspath(root)
        _refuse_link_root(root, what="walk root")
        if os.path.isfile(root):
            try:
                st = os.lstat(root)
                out.append((root, st.st_size, st.st_mtime_ns))
            except OSError:
                continue
            continue
        skip = _trash_skip(root, include_takeout_trash, system_dirs=system_dirs)
        for dirpath, dirnames, filenames in _walk_dirs(root, skip_dir=skip):
            dirnames.sort()
            for name in sorted(filenames):
                p = os.path.join(dirpath, name)
                try:
                    st = os.lstat(p)
                except OSError:
                    continue
                if ml is not None and ml.link_kind(st):
                    continue
                if not stat.S_ISREG(st.st_mode):
                    continue
                out.append((os.path.relpath(p, root), st.st_size, st.st_mtime_ns))
    out.sort()
    return out


def input_fingerprint(roots, include_takeout_trash=False):
    h = hashlib.sha256()
    for rel, size, mtime_ns in walk_files(roots, include_takeout_trash):
        h.update(("%s\x00%d\x00%d\x00" % (rel, size, mtime_ns)).encode("utf-8"))
    return h.hexdigest()


def photos_hit(path):
    """True when path (raw, absolute or realpath-resolved) is inside a
    *.photoslibrary bundle. Delegates to the shared realpath-aware helper so
    symlink/case/NFC aliases cannot dodge the guard."""
    if ml is not None:
        return ml.photos_library_hit(path) is not None
    p = os.fspath(path)
    if os.altsep:
        p = p.replace(os.altsep, os.sep)
    for form in (p, os.path.abspath(p), os.path.realpath(p)):
        if any(part.lower().endswith(".photoslibrary")
               for part in form.replace(os.altsep or os.sep, os.sep).split(os.sep)):
            return True
    return False


def is_placeholder(st):
    """Cloud placeholder / not-downloaded file. One shared gate (#227): the
    vendored medialib knows the macOS dataless flag, the Windows Cloud Files
    attributes (st_file_attributes) and sparse stubs; the local branch below is
    the standalone fallback when the copy is missing."""
    if ml is not None:
        try:
            return bool(ml.is_placeholder(None, st))
        except Exception:
            pass
    if st.st_size == 0:
        return False
    if getattr(st, "st_flags", 0) & 0x40000000:  # macOS SF_DATALESS
        return True
    # Windows Cloud Files (iCloud for Windows, OneDrive Files On-Demand, #227):
    # FILE_ATTRIBUTE_RECALL_ON_DATA_ACCESS / FILE_ATTRIBUTE_OFFLINE.
    win_fa = getattr(st, "st_file_attributes", 0) or 0
    if win_fa & (0x00400000 | 0x00001000):
        return True
    blocks = getattr(st, "st_blocks", 1)
    return blocks == 0


def free_bytes(path):
    override = os.environ.get("CONSOLIDATE_TEST_STATVFS_FREE")
    if override is not None:  # tests only: fake a nearly-full disk
        return int(override)
    try:
        return shutil.disk_usage(path).free
    except OSError:
        return 0


def tool_versions():
    out = {"python": sys.version.split()[0]}
    for bin_name, flag in (("ffmpeg", "-version"), ("ffprobe", "-version"),
                           ("exiftool", "-ver")):
        exe = shutil.which(bin_name)
        if not exe:
            out[bin_name] = "missing"
            continue
        try:
            p = subprocess.run([exe, flag], stdout=subprocess.PIPE,
                               stderr=subprocess.PIPE, universal_newlines=True,
                               timeout=60)
            first = (p.stdout or p.stderr or "").strip().splitlines()
            out[bin_name] = first[0][:80] if first else "unknown"
        except (OSError, subprocess.SubprocessError):
            out[bin_name] = "unknown"
    return out


REPAIR_MODE = "full"  # do_scan_repair always runs diagnose.py --json --full (P-U2)
# #575: repair backups live under STATE (outside every source/work/dest root);
# repair_batch (#574) passes repair_backup_dir() as replace_original --backup-dir.
REPAIR_BACKUP_ROOT = "repair-backups"


def repair_backup_root(state):
    """Absolute folder under STATE where repair replaces park backups."""
    base = state.get("_state_dir") or "."
    return os.path.join(os.path.abspath(base), REPAIR_BACKUP_ROOT)


def repair_backup_dir(state, path):
    """--backup-dir for replacing `path`: STATE/repair-backups/<rel dir>.

    Mirrors the source/work folder layout so two same-named files in
    different albums never share a backup folder; the backup stays outside
    every source/work/dest root by construction (hook for #574).
    """
    path = os.path.abspath(path)
    cfg = state["config"]
    base = None
    if cfg.get("work_mode") == "copy" and cfg.get("work"):
        base = os.path.realpath(os.path.abspath(cfg["work"]))
    else:
        for src in cfg.get("sources", []):
            root = src.get("path")
            if isinstance(root, str) and _path_inside(path, root):
                base = os.path.realpath(os.path.abspath(root))
                break
    parts = []
    if base is not None and _path_inside(path, base):
        rel_dir = os.path.dirname(os.path.relpath(os.path.realpath(path), base))
        parts = [x for x in rel_dir.split(os.sep) if x and x != "."]
    return os.path.join(repair_backup_root(state), *parts) if parts else repair_backup_root(state)


def _repair_tools(diag_path):
    """{ffmpeg, ffprobe, diagnose} versions scoping repair journal reuse (P6).

    A decoder upgrade can change the verdict surface, so a journaled line is
    only reused when these still match the current run - like the shared
    cache and media-repair's own scan (#231).
    """
    versions = tool_versions()
    try:
        with open(diag_path, "rb") as fh:
            digest = hashlib.sha256(fh.read()).hexdigest()[:16]
    except OSError:
        digest = "unknown"
    return {"ffmpeg": versions.get("ffmpeg", "unknown"),
            "ffprobe": versions.get("ffprobe", "unknown"),
            "diagnose": digest}


def repair_batch_script(state):
    """Path to media-repair's repair_batch.py, or None when the sibling lacks it.

    Old/stub media-repair installs only have diagnose.py: the repair stage
    still scans, and degrades to the previous diagnose-only dry-run/apply
    behavior instead of failing (NEEDED_SCRIPTS stays diagnose.py so doctor
    stubs keep working).
    """
    try:
        skill_dir = find_skill("media-repair",
                               state.get("config", {}).get("skills_dirs", []))
    except (OSError, ValueError, KeyError):
        return None
    if not skill_dir:
        return None
    p = os.path.join(skill_dir, "scripts", "repair_batch.py")
    return p if os.path.isfile(p) else None


# ----------------------------------------------------------------- siblings

def candidate_skill_dirs(skill, extra_dirs):
    """Where siblings are looked for (first hit wins). Section 5.1 of the SPEC."""
    here = os.path.dirname(os.path.abspath(__file__))  # .../skills/<skill>/scripts
    skill_root = os.path.dirname(here)  # .../skills/<skill> (the SKILL.md folder)
    # (scripts/consolidate.py lives in <skill>/scripts/, so one level up.
    # _marketplace_cache_dirs relies on this:
    # .../<marketplace>/<own>/<own-version>/skills/<own>.)
    cands = []
    for d in extra_dirs or []:
        cands.append(os.path.join(d, skill))
    for d in (os.environ.get("MEDIA_SKILLS_DIR") or "").split(os.pathsep):
        d = d.strip()
        if d:
            cands.append(os.path.join(d, skill))
    # side by side with this skill (every install.sh target)
    cands.append(os.path.join(os.path.dirname(skill_root), skill))
    # Claude Code plugin layout (marketplace install).
    # Verified (#252) against claude 2.1: one cache folder per plugin, each
    # versioned: <cache>/<marketplace>/<plugin>/<version>/skills/<plugin>/.
    # The sibling version is unknown, so every installed version is probed,
    # newest first; the older shared-cache shape
    # (<plugin root>/../<sibling>/skills/<sibling>/) is kept as a fallback.
    cands.extend(_marketplace_cache_dirs(skill_root, skill))
    # repo checkout: <repo>/plugins/<skill>/skills/<skill>
    repo = os.path.normpath(os.path.join(here, "..", "..", "..", "..", ".."))
    cands.append(os.path.join(repo, "plugins", skill, "skills", skill))
    seen, out = set(), []
    for c in cands:
        c = os.path.normpath(c)
        if c not in seen:
            seen.add(c)
            out.append(c)
    return out


def _marketplace_cache_dirs(skill_root, skill):
    """Sibling candidates in the marketplace plugin cache (verified #252).

    Consolidate itself can run from two marketplace-cache shapes:
    - one cache folder per plugin, each versioned:
      .../<marketplace>/<own>/<own-version>/skills/<own> (claude 2.1);
    - single shared cache root (older claude):
      .../plugins/<sibling>/skills/<sibling>/.
    The sibling is searched in both shapes; the versioned cache is probed
    first because that is the layout claude 2.1 installs. The sibling
    version is not known, so every installed version is a candidate, newest
    version first (numeric order when the folder names parse as versions).
    Non-version subfolders are skipped; nothing is read outside this cache.
    From any other layout (install.sh side-by-side, repo checkout) the
    sibling roots do not exist and this returns no candidates.
    """
    cands = []
    versioned_mp = os.path.dirname(os.path.dirname(os.path.dirname(
        os.path.dirname(skill_root))))
    sib_root = os.path.join(versioned_mp, skill)
    try:
        versions = sorted(os.listdir(sib_root), key=_version_sort_key,
                          reverse=True)
    except OSError:
        versions = []
    for version in versions:
        cand = os.path.join(sib_root, version, "skills", skill)
        if os.path.isfile(os.path.join(cand, "SKILL.md")):
            cands.append(cand)
    # legacy/sibling-shared cache root: <cache>/plugins/<sibling>/skills/<sibling>/
    # (skill_root = <cache>/plugins/<own>/skills/<own>: two levels up is the
    # plugin's own folder, so ../<sibling> lands beside it under the shared
    # <cache>/plugins root)
    plugin_root = os.path.dirname(os.path.dirname(skill_root))
    for tail in (os.path.join("..", skill, "skills", skill),
                 os.path.join("..", skill)):
        cand = os.path.normpath(os.path.join(plugin_root, tail))
        if os.path.isfile(os.path.join(cand, "SKILL.md")) and \
                cand not in cands:
            cands.append(cand)
    return cands


def _version_sort_key(text):
    """Sort key: numeric dotted versions first (as ints), others by name."""
    try:
        return (0, tuple(int(x) for x in str(text).strip().split(".")))
    except ValueError:
        return (1, (str(text),))


def find_skill(skill, extra_dirs, log=None):
    """Return the skill dir or None; every hit attempt is logged when log is set."""
    for cand in candidate_skill_dirs(skill, extra_dirs):
        sk = os.path.join(cand, "SKILL.md")
        if log is not None:
            log.append(cand)
        if not os.path.isfile(sk):
            continue
        name, _ver = read_frontmatter(sk)
        if name != os.path.basename(cand):
            continue
        scripts = os.path.join(cand, "scripts")
        if not all(os.path.isfile(os.path.join(scripts, s))
                   for s in NEEDED_SCRIPTS[skill]):
            continue
        return cand
    return None


def check_sibling_version(skill_dir, skill):
    """Refuse siblings older than the minimum (exit 4 with the install command)."""
    _name, ver = read_frontmatter(os.path.join(skill_dir, "SKILL.md"))
    if parse_version(ver) < MIN_VERSION[skill]:
        eprint("incompatible %s %s: need >= %s (update media-consolidate or the sibling)\n"
               "install: ./install.sh --agent <client> --skill %s"
               % (skill, ver, ".".join(map(str, MIN_VERSION[skill])), skill))
        sys.exit(EXIT_SIBLING)
    return ver or "?"


def sibling_script(state, skill, script):
    extra = state["config"].get("skills_dirs", [])
    skill_dir = find_skill(skill, extra)
    if skill_dir is None:
        stage = SKILL_STAGE[skill]
        eprint("missing: %s (stage %s)\n"
               "install: ./install.sh --agent <client> --skill %s\n"
               "   or (Claude Code): /plugin install %s@romualdoag-public-skills\n"
               "   or skip the stage: consolidate.py init ... --skip %s"
               % (skill, stage, skill, skill, stage))
        sys.exit(EXIT_SIBLING)
    check_sibling_version(skill_dir, skill)
    return os.path.join(skill_dir, "scripts", script)


def check_plan_compat(stage, plan_path):
    """Refuse unknown/newer sibling plan schemas (section 5.3). Returns the plan."""
    try:
        with open(plan_path, encoding="utf-8") as fh:
            plan = json.load(fh)
    except (OSError, ValueError) as exc:
        eprint("cannot read %s plan %s: %s" % (stage, plan_path, exc))
        sys.exit(EXIT_SIBLING)
    if stage == "dedup":
        if plan.get("schema") != 2 or "manifest" not in plan or "groups" not in plan:
            eprint("incompatible media-dedup plan (need schema 2 with manifest+groups): "
                   "update media-consolidate")
            sys.exit(EXIT_SIBLING)
    elif stage == "organize":
        if plan.get("schema") != 1 or plan.get("tool") != "media-organize":
            eprint("incompatible media-organize plan (need schema 1, tool media-organize; "
                   "re-run scan.py): update media-consolidate or media-organize")
            sys.exit(EXIT_SIBLING)
    elif stage == "sensitive":
        if plan.get("schema") != 1 or plan.get("tool") != "media-sensitive":
            eprint("incompatible media-sensitive plan (need schema 1): update media-consolidate")
            sys.exit(EXIT_SIBLING)
    elif stage == "convert":
        if plan.get("version") != 1 or "tool_versions" not in plan:
            eprint("incompatible media-convert plan (need version 1 with tool_versions): "
                   "update media-consolidate")
            sys.exit(EXIT_SIBLING)
    elif stage == "declutter":
        if plan.get("schema") != 1 or "rows" not in plan \
                or not str(plan.get("tool") or "").startswith("media-declutter/"):
            eprint("incompatible media-declutter plan (need schema 1, tool "
                   "media-declutter/declutter_scan.py, rows): update media-consolidate "
                   "or media-declutter")
            sys.exit(EXIT_SIBLING)
    return plan


def sibling_caps(state, skill):
    """Detect sibling capabilities by probing script text / file presence."""
    extra = state["config"].get("skills_dirs", [])
    skill_dir = find_skill(skill, extra)
    caps = {}
    if skill_dir is None:
        return caps
    scripts = os.path.join(skill_dir, "scripts")
    try:
        if skill == "media-organize":
            with open(os.path.join(scripts, "scan.py"), encoding="utf-8") as fh:
                text = fh.read()
            caps["min_age"] = "--min-age" in text
            caps["include_sensitive"] = "--include-sensitive" in text
            caps["nsfw_marker"] = ".nsfw" in text
            caps["pipeline_written"] = "--pipeline-written" in text
        elif skill == "media-dedup":
            caps["exact_only"] = True
            caps["social"] = all(
                os.path.isfile(os.path.join(scripts, name))
                for name in SOCIAL_SCRIPTS)
        elif skill == "media-sensitive":
            caps["s09_exclusion"] = os.path.isfile(os.path.join(scripts, "exclusion.py"))
        elif skill == "media-convert":
            with open(os.path.join(scripts, "scan.py"), encoding="utf-8") as fh:
                text = fh.read()
            caps["n4b"] = ("N4b" in text or "probable Live motion" in text
                           or "probable-live" in text)
    except OSError:
        pass
    return caps


def pick_python(state, skill):
    """Interpreter for a sibling script (sensitive honours its selected venv)."""
    if skill == "media-sensitive" and os.environ.get("MEDIA_SENSITIVE_PYTHON"):
        return os.environ["MEDIA_SENSITIVE_PYTHON"]
    return sys.executable


# Crash/interrupt hooks for the resume tests (section 9.5): after N operations
# the process dies as if SIGKILLed (CRASH_AFTER, os._exit: no cleanup by
# design, unflushed stdio lost) or as if Ctrl+C arrived (INTERRUPT_AFTER,
# raises KeyboardInterrupt so the journal-flush path is exercised). Both
# counters tick in maybe_crash(), one unit at a time.
_crash_after = None
_interrupt_after = None
_slow_copy_env = None  # CTRL-C-POOLS #239: per-copy sleep cache (None = unparsed)


def _slow_copy_delay():
    """Test-only per-copy sleep in seconds (None when unset/invalid/non-positive)."""
    global _slow_copy_env
    if _slow_copy_env is None:
        try:
            _slow_copy_env = float(os.environ.get("CONSOLIDATE_TEST_SLOW_S", "") or 0)
        except ValueError:
            _slow_copy_env = 0
        if _slow_copy_env <= 0:
            _slow_copy_env = 0
    return _slow_copy_env or None


def maybe_crash():
    global _crash_after, _interrupt_after
    if _crash_after is None:
        raw = os.environ.get("CONSOLIDATE_TEST_CRASH_AFTER")
        _crash_after = int(raw) if raw is not None else -1
    if _interrupt_after is None:
        raw = os.environ.get("CONSOLIDATE_TEST_INTERRUPT_AFTER")
        _interrupt_after = int(raw) if raw is not None else -1
    if _interrupt_after >= 0:
        _interrupt_after -= 1
        if _interrupt_after < 0:
            raise KeyboardInterrupt("simulated Ctrl+C (CONSOLIDATE_TEST_INTERRUPT_AFTER)")
    if _crash_after < 0:
        return
    _crash_after -= 1
    if _crash_after < 0:
        os._exit(137)  # noqa: PGH - simulated SIGKILL, no cleanup by design


def _collect_pipe(pipe, sink):
    """Drain a child pipe into a list (runs on its own thread)."""
    try:
        sink.append(pipe.read())
    finally:
        pipe.close()


def _pump_sibling_stderr(pipe, stage, sink, echo=True):
    """Forward each child stderr line to our own stderr, prefixed by stage.

    Only progress/diagnostics travel here: stdout stays captured (tokens and
    dry-run text live there and must never be echoed or silenced). Real paths
    stay out of the shared-helper progress lines by convention (SPEC 7.6); the
    log below keeps only the one-line summary (+ a stderr tail on failure).
    With echo=False (--quiet) lines are only collected, never printed; the
    failure path still reports the tail.
    """
    try:
        for line in iter(pipe.readline, ""):
            if not line.endswith("\n"):
                line += "\n"
            if echo:
                sys.stderr.write("[%s] %s" % (stage, line))
                sys.stderr.flush()
            sink.append(line)
    finally:
        pipe.close()


def run_sibling(state, stage, argv, log_note="", track=None, untrack=None,
                abort=None, crash_tick=True):
    """Run one sibling argv (list, never shell); journal it; return CompletedProcess.

    stdout is captured (exit codes, tokens and dry-run text are parsed from
    it); stderr streams to our own stderr in real time, one `[stage]`-prefixed
    line at a time, so long scans/applys show progress instead of going
    silent. `consolidate.log` keeps only the one-line summary per run.
    Under MEDIA_QUIET (--quiet) nothing is echoed live, but stderr is still
    collected: the failure path keeps reporting the tail.

    Optional pool hooks (repair scan #534): `track` receives the Popen (so
    the parent can kill in-flight diagnose.py children on Ctrl+C/error),
    `abort` lets a worker kill its own child if the pool was aborted, and
    `crash_tick=False` keeps the test crash seam single-threaded (the main
    thread ticks it in walk order instead).
    """
    if crash_tick:
        maybe_crash()
    state_dir = state["_state_dir"]
    logf = os.path.join(state_dir, "log", "consolidate.log")
    os.makedirs(os.path.dirname(logf), exist_ok=True)
    echo = not os.environ.get("MEDIA_QUIET")
    start = time.time()
    tracked = None
    try:
        # children print paths (fix_stdio keeps them locale-encodable): never
        # let an undecodable byte kill the parent on a native Windows code page.
        # #575: siblings see the state dir (replace_original.py warns when a
        # default backup would land inside a tree this state tracks).
        child_env = dict(os.environ)
        child_env[ml.CONSOLIDATE_STATE_ENV if ml is not None
                  else "MEDIA_CONSOLIDATE_STATE"] = state_dir
        proc = subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                universal_newlines=True, errors="replace", bufsize=1,
                                env=child_env)
        if track is not None:
            track(proc)
            tracked = proc
        if abort is not None and abort.is_set():
            try:
                proc.kill()
            except OSError:
                pass
        out_sink, err_sink = [], []
        to = threading.Thread(target=_collect_pipe, args=(proc.stdout, out_sink))
        te = threading.Thread(target=_pump_sibling_stderr,
                              args=(proc.stderr, stage, err_sink, echo))
        to.daemon = te.daemon = True
        to.start()
        te.start()
        try:
            rc = proc.wait(timeout=86400)
        except BaseException:  # noqa: BLE001 - KeyboardInterrupt AND TimeoutExpired
            # must kill the child: the issue #239 bug was `except Exception`,
            # which misses KeyboardInterrupt, leaving the sibling writing
            # (to WORK/dest) after the parent exits 130.
            try:
                proc.kill()
            except OSError:
                pass
            try:
                proc.wait(timeout=30)
            except Exception:
                pass
            raise
        to.join(timeout=60)
        te.join(timeout=60)
        out = out_sink[0] if out_sink else ""
        proc = subprocess.CompletedProcess(argv, rc, out, "".join(err_sink))
    except (OSError, subprocess.SubprocessError) as exc:
        rc = 1
        proc = subprocess.CompletedProcess(argv, 1, "", str(exc))
    finally:
        if untrack is not None and tracked is not None:
            untrack(tracked)
    dur = time.time() - start
    with open(logf, "a", encoding="utf-8") as fh:
        fh.write("%s stage=%s exit=%d %.1fs %s%s\n" % (
            time.strftime("%Y-%m-%dT%H:%M:%S"), stage, rc, dur,
            " ".join(argv), (" # " + log_note) if log_note else ""))
        if rc not in (0, 3):
            tail = (proc.stderr or "")[-2000:]
            if tail:
                fh.write("  stderr-tail: %s\n" % tail.replace("\n", " | "))
    return proc


def plan_dir(state, stage):
    return os.path.join(state["_state_dir"], "plans", PLAN_SUBDIR[stage])


def stage_in_flow(state, stage):
    """False only for an optional stage that this state never enabled."""
    return stage not in OPTIONAL_STAGES or stage in (state.get("stages") or {})


def stage_status(state, stage):
    stages = state.get("stages") or {}
    if stage not in stages and stage in OPTIONAL_STAGES:
        return "skipped"
    return stages.get(stage, {}).get("status", "todo")


def set_status(state, stage, status):
    state["stages"].setdefault(stage, {})["status"] = status


def partial_accepted(state, stage):
    """True when the user accepted a stage's partial refusals (exit 3)."""
    rec = state["stages"].get(stage, {})
    for decision in rec.get("decisions") or []:
        if isinstance(decision, dict) \
                and decision.get("question") == "partial_refusals" \
                and decision.get("answer") == "continue":
            return True
    return False


def _journal_records(path):
    """Read journal dict lines; torn/malformed lines are skipped, never fatal."""
    out = []
    try:
        with open(path, encoding="utf-8") as fh:
            for line in fh:
                if not line.strip():
                    continue
                try:
                    rec = json.loads(line)
                except (ValueError, TypeError):
                    continue
                if isinstance(rec, dict):
                    out.append(rec)
    except OSError:
        return []
    return out


def _convert_is_growth_rejection(rec):
    """True when an item was rejected only by the >2x size growth guard."""
    failures = [str(x) for x in (rec.get("failures") or [])]
    return bool(failures) and all(
        "--accept-growth" in x or ("output is " in x and "source" in x)
        for x in failures)


def _convert_run_finished(state, proc, info):
    """True when a convert apply run finished (not killed mid-run)."""
    if "summary:" in (proc.stdout or ""):
        return True
    items = info.get("items") if isinstance(info, dict) else None
    if not isinstance(items, dict) or not items:
        return False
    if any(it.get("status") == "committing" for it in items.values()):
        return False
    terminal = ("done", "rejected", "refused", "failed", "kept")
    if any(it.get("status") not in terminal for it in items.values()):
        return False
    try:
        with open(sibling_plan_file(state, "convert"), encoding="utf-8") as fh:
            plan = json.load(fh)
        plan_items = plan.get("items")
    except (OSError, ValueError):
        plan_items = None
    if isinstance(plan_items, list):
        ids = [str(it.get("id")) for it in plan_items
               if isinstance(it, dict) and it.get("id") is not None
               and it.get("class") in ("remux", "reencode")]
        if ids:
            done_ids = {str(k) for k, it in items.items()
                        if it.get("status") in terminal}
            return all(rid in done_ids for rid in ids)
    return True


def _failed_convert_evidence(r):
    """A `failed` record after a `committing` intention may still have parked
    the original in its backup or removed src (unexpected exception after the
    mutation; review of #533)."""
    backup = r.get("backup")
    if isinstance(backup, str) and os.path.lexists(backup):
        return True
    src = r.get("src")
    return isinstance(src, str) and not os.path.lexists(src)


def stage_journal_info(state, stage):
    """Journal-backed work summary for an undoable stage (#533).

    Returns {"has_work": bool, "counts": {...}, "records": ...}. `has_work`
    means there is applied work that was not undone, whatever the stage
    status says (failed/interrupted partial apply included). Never mutates
    state; missing/malformed journal = no work.
    """
    if stage not in UNDO_ORDER or "_state_dir" not in state:
        return {"has_work": False, "counts": {}, "work": 0, "items": {}}
    if stage == "convert":
        last, committing = {}, {}
        for r in _journal_records(undo_journal_path(state, "convert")):
            rid = r.get("id")
            if rid is None:
                continue
            if r.get("op") == "undo":
                if r.get("status") == "undone":
                    last[rid] = {"status": "undone", "rec": r}
                    committing.pop(rid, None)
            elif r.get("op") == "convert":
                st = r.get("status")
                if st is not None:
                    if st == "committing":
                        committing[rid] = r
                    last[rid] = {"status": st, "rec": r}
        counts = {}
        for item in last.values():
            st = item["status"]
            if st == "undone":
                continue
            counts[st] = counts.get(st, 0) + 1

        def _is_work(rid, item):
            st = item["status"]
            if st in ("done", "committing"):
                return True
            # #533 review: a generic exception after `committing` can leave
            # the original parked in its backup; that failed item is work.
            if st == "failed":
                rec = committing.get(rid)
                return rec is not None and _failed_convert_evidence(rec)
            return False

        work = sum(1 for rid, item in last.items() if _is_work(rid, item))
        return {"has_work": work > 0, "counts": counts, "work": work,
                "items": last}
    if stage == "dedup":
        live, merges, deletions = {}, {}, {}
        for r in _journal_records(undo_journal_path(state, "dedup")):
            action = r.get("action")
            if action == "apply" and r.get("dst"):
                live[r["dst"]] = r
            elif action == "undo" and r.get("dst"):
                live.pop(r["dst"], None)
            if action == "xmp-merge" and r.get("keeper"):
                merges[r["keeper"]] = r
            elif action == "undo" and r.get("merge"):
                merges.pop(r["merge"], None)
            if action == "delete" and r.get("src"):
                if r.get("status") == "deleted":
                    deletions[r["src"]] = r
                elif r.get("status") == "deleting":
                    deletions[r["src"]] = r
            elif action == "undo" and r.get("src") in deletions:
                deletions.pop(r["src"], None)
        n = len(live) + len(merges) + len(deletions)
        counts = {}
        if n:
            counts["applied"] = n
        if deletions:
            counts["deleted"] = len(deletions)
        return {"has_work": n > 0, "counts": counts,
                "work": n, "items": {}}
    if stage == "declutter":
        live, deletions = {}, {}
        for r in _journal_records(undo_journal_path(state, "declutter")):
            action = r.get("action")
            if action == "apply" and r.get("dst"):
                orphan = (r.get("status") == "moving" and r.get("src")
                          and not os.path.lexists(r["dst"])
                          and os.path.lexists(r["src"]))
                if not orphan:
                    live[r["dst"]] = r
            elif action == "undo" and r.get("dst"):
                live.pop(r["dst"], None)
            if action == "delete" and r.get("src"):
                if r.get("status") == "deleted" or (
                        r.get("status") == "deleting"
                        and not os.path.lexists(r["src"])):
                    deletions[r["src"]] = r
            elif action == "undo" and r.get("src") in deletions:
                deletions.pop(r["src"], None)
        n = len(live) + len(deletions)
        counts = {}
        if n:
            counts["applied"] = n
        if deletions:
            counts["deleted"] = len(deletions)
        return {"has_work": n > 0, "counts": counts,
                "work": n, "items": {}}
    if stage in ("organize", "sensitive"):
        armed, pending = {}, set()
        for r in _journal_records(undo_journal_path(state, stage)):
            action = r.get("action")
            dst = r.get("dst")
            if action == "apply" and dst:
                armed[dst] = r
                pending.discard(dst)
            elif action in ("undo", "purge") and dst:
                armed.pop(dst, None)
                pending.discard(dst)
            elif action == "pending" and dst and r.get("dir") == "apply":
                pending.add(dst)
        n = len(armed)
        counts = {}
        if n:
            counts["applied"] = n
        if pending:
            counts["pending"] = len(pending)
        return {"has_work": bool(armed or pending), "counts": counts,
                "work": n + len(pending), "items": {}}
    if stage == "repair":
        live = {}
        for r in _journal_records(undo_journal_path(state, "repair")):
            if r.get("op") == "repair" and r.get("status") == "created" \
                    and r.get("output"):
                live[r["output"]] = r
            elif r.get("op") == "undo" and r.get("status") == "undone" \
                    and r.get("output"):
                live.pop(r["output"], None)
        counts = {"fixed": len(live)} if live else {}
        return {"has_work": bool(live), "counts": counts, "work": len(live),
                "items": {}}
    return {"has_work": False, "counts": {}, "work": 0, "items": {}}


def format_counts(counts):
    if not isinstance(counts, dict) or not counts:
        return ""
    return ", ".join("%s=%s" % (k, counts[k]) for k in sorted(counts))


def stage_undoable(state, stage):
    """True when the stage still owns applied work (status OR journal).

    #533: decided from the journal too, not only from the recorded status:
    a failed/interrupted apply that already changed files is always an undo
    target, and a re-scan cannot hide its journal from undo.
    """
    rec = state["stages"].get(stage, {})
    st = stage_status(state, stage)
    if st in ("applied", "applied-with-refusals"):
        return True
    if st == "skipped" and (rec.get("skip") or {}).get("was_applied"):
        return True
    return stage_journal_info(state, stage)["has_work"]


def stage_is_partial(state, stage, rec=None):
    """#551: True only when the stage stopped early, had refusals, or failed.

    Journal work alone only makes the stage undoable (`undoable` in the
    reports): a fully applied dedup/organize has journal counts for every
    planned move and is still complete, not partial.
    """
    rec = state["stages"].get(stage, {}) if rec is None else rec
    status = rec.get("status", "todo")
    if status in ("failed", "applied-with-refusals"):
        return True
    apply = rec.get("apply") or {}
    if apply.get("partial") or apply.get("exit") not in (0, None):
        return True
    if status == "skipped":
        was = (rec.get("skip") or {}).get("was_applied")
        if was and was not in ("applied", "done", "undone", "skipped"):
            return True
        return False
    if stage in UNDO_ORDER and status not in ("applied", "done", "undone"):
        return bool(stage_journal_info(state, stage)["has_work"])
    return False


def undo_failed(state, stage):
    rec = state["stages"].get(stage, {})
    undo = rec.get("undo")
    return isinstance(undo, dict) and undo.get("exit") not in (0, None)


def prev_stages_ok(state, stage, ok=("applied", "skipped", "done")):
    idx = STAGES.index(stage)
    for prev in STAGES[:idx]:
        st = stage_status(state, prev)
        if st in ok:
            continue
        if st == "applied-with-refusals" and partial_accepted(state, prev):
            continue
        return False, prev
    return True, None


def mark_later_scanned_stale(state, stage):
    """Rescanning N marks every later merely-scanned stage stale (section 3.5)."""
    idx = STAGES.index(stage)
    for later in STAGES[idx + 1:]:
        if stage_status(state, later) in ("scanned", "dry-run"):
            set_status(state, later, "stale")


def reset_stage_records(state, stage):
    """A new scan invalidates the old token, apply record and pending undo."""
    rec = state["stages"].setdefault(stage, {})
    for key in ("dry_run", "dry_run_opts", "apply", "decisions", "undo", "skip",
                "social_labels", "declutter_labels"):
        rec.pop(key, None)
    state.pop("pending_undo", None)


def estimate_bytes(state, stage):
    """Free-space estimate on the target volume (section 7.5); 0 = no new data."""
    cfg = state["config"]
    if stage == "intake" and cfg.get("work_mode") == "copy":
        total, _n = intake_plan_size(cfg)
        return total
    if stage == "dedup":
        return sum(need for _anchor, need in _dedup_space_needs(state))
    if stage == "organize":
        roots = stage_roots(state, stage)
        dest = os.path.abspath(cfg["dest"])
        try:
            same = all(os.stat(r).st_dev == os.stat(dest)
                       for r in roots if os.path.exists(r)) if os.path.exists(dest) else True
        except OSError:
            same = True
        return 0 if same else dir_size(roots, include_takeout_trash(state))
    if stage == "convert":
        # SPEC 7.5: sum of PLANNED item sizes (backup keeps every original) +
        # the convert per-item 2x + 1 GiB rule. Read the plan when one exists
        # (re-encode/remux sizes only); fall back to the DEST walk for a
        # convert apply without a sibling scan (same shape, overestimates).
        planned = _planned_convert_sizes(state)
        if planned is not None:
            vids, biggest = planned
        else:
            roots = stage_roots(state, stage)
            vids, biggest = 0, 0
            for _rel, size, _mt in walk_files(roots, include_takeout_trash(state)):
                vids += size
                biggest = max(biggest, size)
        return vids + 2 * biggest + (1 << 30)  # backup + per-item 2x + 1 GiB margin
    return 0


def _planned_convert_sizes(state):
    """(sum, biggest) of planned convert work items; None without a plan."""
    try:
        with open(sibling_plan_file(state, "convert"), encoding="utf-8") as fh:
            plan = json.load(fh)
    except (OSError, ValueError):
        return None
    items = plan.get("items")
    if not isinstance(items, list):
        return None
    vids, biggest = 0, 0
    for item in items:
        if not isinstance(item, dict):
            continue
        if item.get("class") not in ("remux", "reencode"):
            continue
        try:
            size = int(item.get("size") or 0)
        except (TypeError, ValueError):
            continue
        vids += size
        biggest = max(biggest, size)
    return vids, biggest


def dir_size(roots, include_takeout_trash=False):
    return sum(size for _rel, size, _mt in walk_files(roots, include_takeout_trash))


def _dedup_space_needs(state):
    """[(anchor, need)] per dedup root: the default quarantine is a rename.

    consolidate never forwards --quarantine, so the sibling default applies:
    `<root>/_duplicados`, on the root's own volume (SPEC 7.5, 0 new bytes).
    Only a quarantine that actually sits on another device charges bytes.
    """
    needs = []
    for root in stage_roots(state, "dedup"):
        root = os.path.abspath(root)
        if not os.path.exists(root):
            continue
        qdir = os.path.join(root, "_duplicados")
        try:
            same = True if not os.path.exists(qdir) \
                else os.stat(qdir).st_dev == os.stat(root).st_dev
        except OSError:
            same = True
        if same:
            continue
        needs.append((qdir, dir_size([root], include_takeout_trash(state))))
    return needs


def space_needs(state, stage):
    """[(anchor, bytes)] to check on each target volume before apply."""
    if stage == "dedup":
        return _dedup_space_needs(state)
    cfg = state["config"]
    if stage == "organize":
        # #525: organize is a same-volume move/rename in move/in-place mode
        # (and work->dest in copy mode): it needs no extra bytes when both
        # sides share a volume. Only a cross-volume organize charges bytes.
        dest = os.path.abspath(cfg["dest"])
        try:
            dkey = os.stat(_nearest_existing(dest)).st_dev
            roots = [r for r in work_roots(state) if os.path.exists(r)]
            same = bool(roots) and all(os.stat(r).st_dev == dkey for r in roots)
        except OSError:
            same = False
        if same:
            return []
        return [(dest, estimate_bytes(state, stage))]
    need = estimate_bytes(state, stage)
    if need <= 0:
        return []
    anchor = os.path.abspath(cfg["dest"])
    if stage == "intake":
        anchor = os.path.abspath(cfg.get("work") or state["_state_dir"])
    return [(anchor, need)]


def check_space(state, stage, needs=None):
    needs = space_needs(state, stage) if needs is None else needs
    by_volume = {}
    for anchor, need in needs:
        if need <= 0:
            continue
        try:
            key = os.stat(anchor).st_dev
        except OSError:
            key = os.path.abspath(anchor)
        entry = by_volume.setdefault(key, [anchor, 0])
        entry[1] += need
    for anchor, need in by_volume.values():
        free = free_bytes(anchor)
        margin = space_margin()
        if free < need + margin:
            eprint("not enough space on %s: need ~%s + %s margin, free %s "
                   "(refusing before any change)"
                   % (anchor, _size_str(need), _size_str(margin), _size_str(free)))
            sys.exit(EXIT_SPACE)


# ----------------------------------------------------------------- stage roots

def work_roots(state):
    """Input roots for repair/dedup/organize: verified copies, or sources in place."""
    cfg = state["config"]
    if cfg.get("work_mode") == "copy":
        work = os.path.abspath(cfg["work"])
        roots = [os.path.join(work, s["label"]) for s in cfg["sources"]]
        return [r for r in roots if os.path.exists(r)] or [work]
    return [s["path"] for s in cfg["sources"]]


def stage_roots(state, stage):
    cfg = state["config"]
    if stage in ("intake",):
        return [s["path"] for s in cfg["sources"]]
    if stage in ("repair", "dedup", "organize"):
        return work_roots(state)
    if stage in ("sensitive", "declutter"):
        return [os.path.abspath(cfg["dest"])]
    if stage == "convert":
        dest = os.path.abspath(cfg["dest"])
        years = sorted(d for d in os.listdir(dest)
                       if os.path.isdir(os.path.join(dest, d)) and len(d) == 4 and d.isdigit()) \
            if os.path.isdir(dest) else []
        roots = [os.path.join(dest, y) for y in years]
        if state["stages"].get("convert", {}).get("scan_opts", {}).get("include_revisar"):
            rev = os.path.join(dest, "_revisar")
            if os.path.isdir(rev):
                roots.append(rev)
        return roots
    return []


def space_margin():
    """Reserved margin (1 GiB); tests may simulate a small disk margin."""
    raw = os.environ.get("CONSOLIDATE_TEST_SPACE_MARGIN")
    if raw is not None:
        try:
            return max(0, int(raw))
        except ValueError:
            pass
    return 1 << 30


def parse_size_arg(text, what="size"):
    """Parse bytes or a KiB/MiB/GiB suffix (1024-based); exits 2 on bad input."""
    if text is None:
        return None
    s = str(text).strip().lower().replace("_", "")
    mult = 1
    for suffix, power in (("kib", 1), ("kb", 1), ("k", 1),
                          ("mib", 2), ("mb", 2), ("m", 2),
                          ("gib", 3), ("gb", 3), ("g", 3),
                          ("tib", 4), ("tb", 4), ("t", 4),
                          ("b", 0)):
        if s.endswith(suffix):
            s = s[:-len(suffix)]
            mult = 1 << (10 * power)
            break
    try:
        value = float(s)
    except ValueError:
        eprint("%s: invalid %s %r (use bytes or a KiB/MiB/GiB suffix)" % (TOOL, what, text))
        sys.exit(EXIT_USAGE)
    if value < 0 or int(round(value * mult)) <= 0:
        eprint("%s: %s must be > 0" % (TOOL, what))
        sys.exit(EXIT_USAGE)
    return int(round(value * mult))


def _nearest_existing(path):
    cur = os.path.abspath(path)
    while not os.path.exists(cur):
        parent = os.path.dirname(cur)
        if parent == cur:
            break
        cur = parent
    return cur


def _volume_key(path):
    try:
        return ("dev", os.stat(_nearest_existing(path)).st_dev)
    except OSError:
        drive, _ = os.path.splitdrive(os.path.abspath(path))
        return ("anchor", (drive or os.sep).lower())


def _volume_label(path):
    drive, _ = os.path.splitdrive(os.path.abspath(path))
    return (drive + os.sep) if drive else os.sep


def _item_video_ext(name):
    name = name.split(" :: ", 1)[-1]
    return os.path.splitext(name)[1].lower() in _video_ext_set()


def _source_space_rows(cfg):
    """Per-source sizes for the forecast (stat/metadata only, no copy)."""
    rows = []
    for src in cfg.get("sources", []):
        path, label = src["path"], src["label"]
        kind = src.get("kind") or source_kind(path)
        try:
            st_size = os.path.getsize(path) if kind == "archive" else 0
        except OSError:
            st_size = 0
        try:
            items, _sk = _list_source_items(path, label, kind, -1e18, time.time())
        except SystemExit:
            raise
        except Exception:
            items = []
        sizes = [(i.get("size") or 0) for i in items]
        vid_sizes = [i.get("size") or 0 for i in items
                     if _item_video_ext(i.get("src") or "")]
        rows.append({"path": path, "label": label, "kind": kind,
                     "bytes": sum(sizes), "largest": max(sizes) if sizes else 0,
                     "archive_bytes": st_size, "video_sizes": vid_sizes,
                     "n": len(items)})
    return rows


def _convert_plan_json(state):
    try:
        with open(sibling_plan_file(state, "convert"), encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError, KeyError):
        return None


def _convert_item_forecast(plan, item):
    """(size, est, low, high) bytes for one convert work item (#597/#670).

    Uses the plan's growth_forecast (by source codec and target profile) when
    present; old plans without it keep the source-size estimate (factor 1.0).
    """
    try:
        size = int(item.get("size") or 0)
    except (TypeError, ValueError):
        size = 0
    if item.get("class") != "reencode":
        return {"size": size, "est": size, "low": size, "high": size}
    fc = plan.get("growth_forecast") if isinstance(plan, dict) else None
    codecs = fc.get("codecs") if isinstance(fc, dict) else None
    codec = ((item.get("video") or {}).get("codec_name") or "unknown").lower()
    plan_profile = ((plan.get("settings") or {}).get("profile")
                    if isinstance(plan, dict) else None) or "compat"
    prof = (item.get("profile") or plan_profile).lower()
    ent = None
    if isinstance(codecs, dict):
        if prof != str(plan_profile).lower():
            ent = codecs.get("%s@%s" % (codec, prof))
        if ent is None:
            ent = codecs.get(codec) or (fc.get("default") if isinstance(fc, dict) else None)
    if not isinstance(ent, dict):
        ent = {"factor": 1.0, "low": 1.0, "high": 1.0}
    return {"size": size,
            "est": int(round(size * float(ent.get("factor", 1.0)))),
            "low": int(round(size * float(ent.get("low", 1.0)))),
            "high": int(round(size * float(ent.get("high", 1.0))))}


def convert_growth_lines(plan, accept_growth=False, skip_growth_risk=False):
    """Growth forecast + growth-guard rejection risk lines from a convert plan (#597)."""
    fc = plan.get("growth_forecast") if isinstance(plan, dict) else None
    if not isinstance(fc, dict) or not fc.get("reencode_items"):
        return []
    lines = ["convert growth forecast (estimate; output/input ratio by source codec; actual output varies):"]
    for codec in sorted(fc.get("codecs") or {}):
        e = fc["codecs"][codec]
        lines.append(
            "  %s: %d item(s), %.2f GiB -> ~%.2f GiB (range %.2f-%.2f GiB; ~%.1fx, range %.1f-%.1fx)" % (
                codec, e.get("items", 0), _gil(e.get("src_bytes", 0)),
                _gil(e.get("out_bytes", 0)), _gil(e.get("low_bytes", 0)),
                _gil(e.get("high_bytes", 0)), e.get("factor", 1.0),
                e.get("low", 1.0), e.get("high", 1.0)))
    if fc.get("hwaccel") == "hybrid":
        lines.append("  hybrid encode: CPU + GPU pools share one queue; GPU-routed items use "
                     "hardware encoding (higher size/quality trade-off, NVENC field median "
                     "2.4x vs CPU ~2.0x); --gpu-jobs N and --hybrid-route large control it")
    elif fc.get("hwaccel") and fc.get("hwaccel") != "off":
        lines.append("  hardware encode (%s): higher growth assumed (NVENC field median 2.4x vs CPU ~2.0x)"
                     % fc["hwaccel"])
    n = fc.get("reject_candidates", 0)
    exp = fc.get("reject_expected", 0)
    risk = fc.get("reject_at_risk", 0)
    gr = fc.get("guard_ratio", 2.0)
    if accept_growth:
        lines.append("convert growth guard (>%.1fx): --accept-growth is set: ~%d of %d re-encode item(s) "
                     "above %.1fx will be applied instead of rejected (estimate)" % (gr, exp, n, gr))
    elif skip_growth_risk:
        lines.append("convert growth guard (>%.1fx): --skip-growth-risk is set: %d of %d re-encode item(s) "
                     "whose forecast range may exceed %.1fx will be skipped before encoding (estimate)"
                     % (gr, risk, n, gr))
    elif n:
        lines.append("convert growth guard (>%.1fx): ~%d of %d re-encode item(s) estimated to be rejected "
                     "(estimate; up to %d could exceed %.1fx); --accept-growth applies them, "
                     "--skip-growth-risk skips them, or skip the stage" % (gr, exp, n, risk, gr))
    plan_profile = ((plan.get("settings") or {}).get("profile")
                    if isinstance(plan, dict) else None) or "compat"
    uncal = []
    for key in sorted(fc.get("codecs") or {}):
        base_codec, _, target = key.partition("@")
        target = target or str(plan_profile).lower()
        if target == "hevc" and base_codec not in ("vp9", "av1"):
            uncal.append(base_codec)
    if uncal:
        lines.append("  note: no HEVC calibration for %s; compat factors used as a "
                     "conservative fallback" % ", ".join(sorted(set(uncal))))
    tip = fc.get("hevc_tip") if isinstance(fc, dict) else None
    line = tip.get("line") if isinstance(tip, dict) else None
    if isinstance(line, str) and line:
        lines.append(line)
    return lines


def _forecast_convert_items(state, rows):
    plan = _convert_plan_json(state)
    if isinstance(plan, dict) and isinstance(plan.get("items"), list):
        items = []
        for it in plan["items"]:
            if isinstance(it, dict) and it.get("class") in ("remux", "reencode"):
                items.append(_convert_item_forecast(plan, it))
        return items
    out = []
    for r in rows:
        for size in r.get("video_sizes") or []:
            out.append({"size": size, "est": size, "low": size, "high": size})
    return out


def _forecast_dedup_bytes(state, rows):
    """Losers' bytes (quarantined in _duplicados; same-volume rename)."""
    plan = None
    try:
        with open(sibling_plan_file(state, "dedup"), encoding="utf-8") as fh:
            plan = json.load(fh)
    except (OSError, ValueError, KeyError):
        plan = None
    if not isinstance(plan, dict) or not isinstance(plan.get("groups"), list):
        return 0
    manifest = plan.get("manifest") or {}

    def msize(path):
        rec = manifest.get(path) if isinstance(manifest, dict) else None
        return (rec or {}).get("size") or 0 if isinstance(rec, dict) else 0
    total = 0
    for g in plan["groups"]:
        for m in g.get("members") or []:
            if m.get("keep") or m.get("reference"):
                continue
            total += m.get("size") or msize(m.get("path"))
            for p in list(m.get("sidecars") or []) + list(m.get("live") or []):
                total += msize(p)
    return total


def _forecast_organize(state, rows):
    """[(src, dst, size)] from the organize plan, or a source-size estimate."""
    plan = None
    try:
        with open(sibling_plan_file(state, "organize"), encoding="utf-8") as fh:
            plan = json.load(fh)
    except (OSError, ValueError, KeyError):
        plan = None
    ops = []
    if isinstance(plan, dict) and isinstance(plan.get("operations"), list):
        for op in plan["operations"]:
            if not isinstance(op, dict):
                continue
            try:
                ops.append((op.get("src") or "", op.get("dst") or "",
                            int(op.get("size") or 0)))
            except (TypeError, ValueError):
                pass
        return ops, plan.get("dest") or ""
    cfg = state.get("config") or {}
    dest = cfg.get("dest") or ""
    for r in rows:
        for _s in range(r.get("n") or 0):
            pass
        # estimate: whole source tree goes to dest; per-file detail unavailable
        ops.append((r["path"], dest, r.get("bytes") or 0))
    return ops, dest


def space_forecast(state):
    """#525: per-volume total forecast: free now, peak extra, end used.

    Estimate at init (source/inventory based) and exact after a scan (uses the
    sibling plan.json bytes). Figures are bytes only: no file names.
    """
    cfg = state.get("config") or {}
    selected = cfg.get("stages_selected") or STAGES
    rows = _source_space_rows(cfg)
    volumes = {}

    def vol(path):
        key = _volume_key(path)
        v = volumes.get(key)
        if v is None:
            v = volumes[key] = {"key": key, "anchor": _volume_label(path),
                                "probe": _nearest_existing(path),
                                "base": 0, "peak": 0, "end": 0}
        return v

    def add(v, persistent=0, transient=0):
        v["peak"] = max(v["peak"], v["base"] + persistent + transient)
        v["base"] += persistent
        v["end"] = max(v["end"], v["base"])

    # --- intake (copy mode only; archives one at a time, deleted by the user)
    if "intake" in selected and cfg.get("work_mode") == "copy":
        wpath = cfg.get("work") or os.path.join(state.get("_state_dir") or ".", "work")
        wv = vol(wpath)
        fixed = 0
        arch_same = []
        for r in rows:
            sv = vol(r["path"])
            if r["kind"] == "archive":
                if sv["key"] == wv["key"]:
                    arch_same.append(r)
                else:
                    add(wv, persistent=r["bytes"])
                    add(sv, persistent=0, transient=0)
            else:
                fixed += r["bytes"]
                add(sv, persistent=0, transient=0)
        if fixed:
            add(wv, persistent=fixed)
        if arch_same:
            cum_u = prev_a = peak_sched = 0
            for r in arch_same:
                cum_u += r["bytes"]
                peak_sched = max(peak_sched, cum_u - prev_a)
                prev_a += r["archive_bytes"]
            final_extra = max(0, cum_u - prev_a)
            # reset accounting: schedule replaces the naive sum for same-volume archives
            v = wv
            v["peak"] = max(v["peak"], v["base"] + peak_sched)
            v["base"] += final_extra
            v["end"] = max(v["end"], v["base"])

    # --- organize (always move)
    if "organize" in selected:
        ops, _dest = _forecast_organize(state, rows)
        total_by_dst = {}
        for src, dst, size in ops:
            if not dst or size <= 0:
                continue
            sv, dv = _volume_key(src), _volume_key(dst)
            if sv == dv:
                continue
            key = dv
            total_by_dst.setdefault(key, [dst, 0, 0])
            total_by_dst[key][1] += size
            total_by_dst[key][2] = max(total_by_dst[key][2], size)
        for _k, (dst, total, _biggest) in total_by_dst.items():
            dv = vol(dst)
            old_base = dv["base"]
            add(dv, persistent=total)
            dv["peak"] = max(dv["peak"], old_base + total)
        # copy mode work area frees what moved cross-volume to DEST
        if cfg.get("work_mode") == "copy":
            wpath = cfg.get("work")
            if wpath:
                wv = vol(wpath)
                moved_out = 0
                for src, dst, size in ops:
                    if dst and size > 0 and _volume_key(src) == wv["key"] \
                            and _volume_key(dst) != wv["key"]:
                        moved_out += size
                if moved_out:
                    wv["base"] = max(0, wv["base"] - moved_out)
                    wv["end"] = wv["base"]

    # --- dedup quarantine (retained footprint; same-volume rename, no peak)
    if "dedup" in selected:
        qbytes = _forecast_dedup_bytes(state, rows)
        if qbytes:
            roots = stage_roots(state, "dedup") if hasattr(state, "get") else []
            mode = cfg.get("work_mode")
            if mode != "copy":
                # in-place: _duplicados stays in each source root
                for r in rows:
                    if r["kind"] in ("folder", "file") and r["bytes"]:
                        v = vol(r["path"])
                        v["end"] = max(v["end"], v["base"] + qbytes)
                        break
            else:
                wv = vol(cfg.get("work") or ".")
                wv["end"] = max(wv["end"], wv["base"])

    # --- convert (budgeted batches when --max-new-bytes was recorded)
    convert_breakdown = None
    if "convert" in selected:
        citems = [x for x in _forecast_convert_items(state, rows) if x.get("size", 0) > 0]
        if citems:
            budget = cfg.get("convert_budget_bytes")
            bdir = convert_backup_dir(state) if cfg.get("dest") else "."
            bv = vol(bdir)
            dv = vol(cfg.get("dest") or ".")
            backup_total = sum(x["size"] for x in citems)
            if budget:
                batches, cur, cur_sum = [], [], 0
                for x in citems:
                    if cur and cur_sum + x["size"] > budget:
                        batches.append(cur)
                        cur, cur_sum = [], 0
                    cur.append(x)
                    cur_sum += x["size"]
                if cur:
                    batches.append(cur)
                for b in batches:
                    bback = sum(x["size"] for x in b)
                    bbig = max(x["est"] for x in b)
                    if bv["key"] == dv["key"]:
                        v = dv
                        v["peak"] = max(v["peak"], v["base"] + bback + 2 * bbig)
                    else:
                        bv["peak"] = max(bv["peak"], bv["base"] + bback)
                        dv["peak"] = max(dv["peak"], dv["base"] + 2 * bbig)
                # release after each accepted batch: nothing retained
                backup_total = max(sum(x["size"] for x in b) for b in batches)
            else:
                total = sum(x["size"] for x in citems)
                big = max(x["est"] for x in citems)
                if bv["key"] == dv["key"]:
                    add(dv, persistent=total, transient=2 * big)
                else:
                    add(bv, persistent=total, transient=0)
                    add(dv, persistent=0, transient=2 * big)
            plan = _convert_plan_json(state)
            fc = plan.get("growth_forecast") if isinstance(plan, dict) else None
            fc = fc if isinstance(fc, dict) else {}
            convert_breakdown = {"backup_bytes": backup_total,
                                 "output_bytes": sum(x["est"] for x in citems),
                                 "output_low_bytes": sum(x["low"] for x in citems),
                                 "output_high_bytes": sum(x["high"] for x in citems),
                                 "reject_candidates": fc.get("reject_candidates", 0),
                                 "reject_expected": fc.get("reject_expected", 0),
                                 "reject_at_risk": fc.get("reject_at_risk", 0)}

    # --- sensitive rename/move inside DEST: 0 new bytes
    out = []
    labels = {}
    for key in sorted(volumes, key=lambda k: str(volumes[k]["anchor"])):
        v = volumes[key]
        anchor = v["anchor"]
        if anchor in labels:
            labels[anchor] += 1
            anchor = "%s #%d" % (anchor, labels[anchor])
        else:
            labels[anchor] = 1
        try:
            free = free_bytes(v["probe"])
        except Exception:
            free = 0
        peak, end = v["peak"], v["end"]
        margin = space_margin() if peak > 0 else 0
        short = max(0, peak + margin - free) if peak > 0 else 0
        out.append({"anchor": anchor, "free_now": free, "peak": peak,
                    "end_used": end, "margin": margin, "shortfall": short})
    result = {"volumes": out}
    if convert_breakdown:
        result["convert"] = convert_breakdown
    return result


def _gil(n):
    return n / float(1 << 30)


def _size_str(n):
    n = float(n)
    for unit, div in (("GiB", 1 << 30), ("MiB", 1 << 20), ("KiB", 1 << 10)):
        if abs(n) >= div or unit == "KiB":
            return "%.1f %s" % (n / div, unit)
    return "%d B" % int(n)


def format_space_forecast(fc, exact=False):
    lines = ["space forecast (%s):" % ("exact" if exact else "estimate")]
    for v in fc.get("volumes", []):
        line = ("volume %s: free %s, peak +%s, end used %s"
                % (v["anchor"], _size_str(v["free_now"]), _size_str(v["peak"]),
                   _size_str(v["end_used"])))
        if v["peak"] > 0:
            line += " (+%s margin)" % _size_str(v["margin"])
        if v["shortfall"] > 0:
            line += " -> SHORT by %s" % _size_str(v["shortfall"])
        lines.append(line)
    c = fc.get("convert")
    if isinstance(c, dict) and (c.get("backup_bytes") or c.get("output_bytes")):
        out_b = c.get("output_bytes", 0)
        low_b = c.get("output_low_bytes", out_b)
        high_b = c.get("output_high_bytes", out_b)
        lines.append(
            "convert estimate: backups kept until release %s; converted outputs after release %s "
            "(range %s-%s; estimate, not a guarantee; actual output growth is shown after apply)"
            % (_size_str(c.get("backup_bytes", 0)), _size_str(out_b),
               _size_str(low_b), _size_str(high_b)))
        if c.get("reject_candidates"):
            lines.append(
                "convert growth guard (>2.0x): ~%d of %d re-encode item(s) estimated to be rejected "
                "(estimate); --accept-growth applies them, --skip-growth-risk skips them, "
                "or skip the stage" % (c.get("reject_expected", 0), c.get("reject_candidates", 0)))
    if all(v["shortfall"] <= 0 for v in fc.get("volumes", [])):
        lines.append("space forecast: OK")
    return "\n".join(lines)


def emit_space_forecast(state, exact=False, save=True):
    fc = space_forecast(state)
    saved = {"exact": bool(exact), "volumes": fc["volumes"]}
    if fc.get("convert"):
        saved["convert"] = fc["convert"]
    state["space_forecast"] = saved
    print(format_space_forecast(fc, exact=exact))
    if save and state.get("_state_dir"):
        save_state(state["_state_dir"], state)
    return fc


def convert_backup_dir(state):
    return os.path.join(os.path.dirname(os.path.abspath(state["config"]["dest"])),
                        "media-convert-backup")


# ----------------------------------------------------------------- intake

ARCHIVE_EXT = {".zip", ".tgz", ".tar.gz", ".tar"}


def source_kind(path):
    if os.path.isdir(path):
        return "folder"
    low = path.lower()
    if low.endswith(".zip") or low.endswith(".tgz") or low.endswith(".tar.gz") or low.endswith(".tar"):
        return "archive"
    return "file"


def safe_member_path(base, member):
    """Zip-slip/tar-slip guard: member must stay inside base."""
    target = os.path.normpath(os.path.join(base, member))
    if target != base and not target.startswith(base + os.sep):
        return None
    return target


def _source_stat(path):
    """(size, mtime_ns, ctime_ns) of a source path itself; None on error.

    P6: the archive fast path must not reuse a listing on (size, mtime)
    alone - a rewrite that restores size+mtime (or a swapped inode) would
    silently reuse a stale member list. ctime cannot be set from userland,
    so any rewrite bumps it and forces a re-list.
    """
    try:
        st = os.stat(path)
    except OSError:
        return None
    return [st.st_size, st.st_mtime_ns, getattr(st, "st_ctime_ns", 0)]


HEARTBEAT_EVERY_S = 30.0  # manifest heartbeat cadence during intake apply (X-PAR #167)
HEARTBEAT_ENV = "CONSOLIDATE_HEARTBEAT_S"  # tests: override the cadence


def _heartbeat_interval():
    try:
        v = float(os.environ.get(HEARTBEAT_ENV, "") or 0)
    except ValueError:
        return HEARTBEAT_EVERY_S
    return v if v > 0 else HEARTBEAT_EVERY_S


def _checked_jobs(raw):
    """Validate one --jobs value (exit 2 otherwise)."""
    try:
        jobs = int(raw)
    except (TypeError, ValueError):
        eprint("--jobs takes an integer, got %r" % (raw,))
        sys.exit(EXIT_USAGE)
    if jobs < 1:
        eprint("--jobs must be >= 1 (1 = serial)")
        sys.exit(EXIT_USAGE)
    return jobs


def _intake_jobs(opts):
    """--jobs value for intake scan/rescan/apply (default 1 = serial).

    Callers run check_stage_opts("intake", opts) first, so only --jobs
    (besides refused denylisted/unknown options) can reach here.
    """
    jobs = 1
    i = 0
    while i < len(opts):
        o = opts[i]
        if o == "--jobs":
            if i + 1 >= len(opts):
                eprint("--jobs needs a value (N >= 1)")
                sys.exit(EXIT_USAGE)
            jobs = _checked_jobs(opts[i + 1])
            i += 2
        elif o.startswith("--jobs="):
            jobs = _checked_jobs(o.split("=", 1)[1])
            i += 1
        else:
            i += 1
    return jobs


def _intake_takeout_trash(opts):
    """Explicit --takeout-trash value on `scan/rescan intake` (None when absent)."""
    val = None
    i = 0
    while i < len(opts or []):
        o = opts[i]
        if o == "--takeout-trash":
            if i + 1 >= len(opts):
                eprint("--takeout-trash needs exclude|include")
                sys.exit(EXIT_USAGE)
            val = opts[i + 1]
            i += 2
            continue
        if o.startswith("--takeout-trash="):
            val = o.split("=", 1)[1]
        i += 1
    if val is not None and val not in ("exclude", "include"):
        eprint("--takeout-trash accepts exclude|include (got %r)" % val)
        sys.exit(EXIT_USAGE)
    return val


REPAIR_JOBS_CAP = 8  # CPU count cap for the per-file diagnose pool (#534)
CONVERT_JOBS_CAP = 8  # CPU count cap for the convert probe pool (#596)


def _default_repair_jobs():
    try:
        n = os.cpu_count() or 1
    except NotImplementedError:
        n = 1
    return max(1, min(n, REPAIR_JOBS_CAP))


def _default_convert_jobs():
    """CPU-based default for the convert scan probe pool (#596).

    Same policy as repair scan: CPU count capped at 8 (CONVERT_JOBS_CAP), at
    least 1. `--jobs 1` is serial; `--jobs N` is forwarded verbatim.
    """
    try:
        n = os.cpu_count() or 1
    except NotImplementedError:
        n = 1
    return max(1, min(n, CONVERT_JOBS_CAP))


def _extract_jobs_opt(opts):
    """Pull every --jobs option out of opts -> (jobs or None, rest).

    Validates the value (exit 2 on missing/0/non-integer) and normalizes
    `--jobs=N` to an integer so callers can rebuild one canonical pair.
    """
    out, jobs, i = [], None, 0
    opts = list(opts)
    while i < len(opts):
        o = opts[i]
        if o == "--jobs":
            if i + 1 >= len(opts):
                eprint("--jobs needs a value (N >= 1)")
                sys.exit(EXIT_USAGE)
            jobs = _checked_jobs(opts[i + 1])
            i += 2
            continue
        if o.startswith("--jobs="):
            jobs = _checked_jobs(o.split("=", 1)[1])
            i += 1
            continue
        out.append(o)
        i += 1
    return jobs, out


def _repair_jobs(opts):
    """--jobs N for repair scan (default: CPU count capped; 1 = serial)."""
    jobs = _default_repair_jobs()
    i = 0
    while i < len(opts):
        o = opts[i]
        if o == "--jobs":
            if i + 1 >= len(opts):
                eprint("--jobs needs a value (N >= 1)")
                sys.exit(EXIT_USAGE)
            jobs = _checked_jobs(opts[i + 1])
            i += 2
        elif o.startswith("--jobs="):
            jobs = _checked_jobs(o.split("=", 1)[1])
            i += 1
        else:
            i += 1
    return jobs


def _fmt_eta(seconds):
    try:
        s = max(0, int(round(float(seconds))))
    except (TypeError, ValueError):
        return "?"
    if s >= 3600:
        return "%dh%02dm" % (s // 3600, (s % 3600) // 60)
    if s >= 60:
        return "%dm%02ds" % (s // 60, s % 60)
    return "%ds" % s


def _repair_progress(done, total, t0, pstate):
    """Stderr progress with an ETA estimate (throttled; MEDIA_QUIET silences)."""
    if os.environ.get("MEDIA_QUIET"):
        return
    now = time.monotonic()
    if total and done < total and pstate.get("t") is not None \
            and now - pstate["t"] < 5.0:
        return
    pstate["t"] = now
    if total <= 0:
        eta = "0s"
    elif done <= 0:
        eta = "?"
    else:
        elapsed = max(now - t0, 1e-6)
        eta_s = max(0.0, (total - done) * elapsed / done)
        eta = _fmt_eta(eta_s)
    sys.stderr.write("media-consolidate: repair: %d/%d ETA %s\n"
                     % (done, total, eta))
    sys.stderr.flush()


def _start_manifest_heartbeat(counter, total, stop):
    """Re-emit the intake apply progress line while a copy stalls the ticks.

    A single huge file can keep one copy_verified/extract_member busy for
    minutes with no per-item tick; this daemon thread re-emits
    `media-consolidate: intake <done>/<total>` every HEARTBEAT_EVERY_S so a
    watcher (or CI log) sees the apply is alive. Stderr only through
    ml.progress (MEDIA_QUIET silences it); the manifest content is untouched.
    The only thread that lives outside a pool. Returns the thread (None when
    the vendored medialib is missing); the caller sets `stop` and joins.
    """
    _ml = ml
    if _ml is None:
        return None

    def loop():
        while not stop.wait(_heartbeat_interval()):
            _ml.progress("media-consolidate: intake", counter["done"], total,
                         state=None)

    th = threading.Thread(target=loop, name="intake-manifest-heartbeat",
                          daemon=True)
    th.start()
    return th


def _list_source_items(path, label, kind, min_age_s, now,
                       include_takeout_trash=False, trash_dirs=None,
                       system_dirs=None):
    """Planned (src, rel, size, mtime_ns, kind) items for ONE source.

    Same rules as the former whole-tree intake_items: archives contribute
    their members, young files and cloud placeholders are skipped and
    counted, never copied. A Google Takeout trash folder is skipped by
    default (recorded in `trash_dirs`) unless `include_takeout_trash` is true.
    System/recycle/snapshot folders are always skipped (#646).
    Returns (items, skipped) where skipped holds one record per skipped file
    (src/rel/size/mtime_ns/kind/reason), so a resume can re-apply the age gate
    with its own clock.
    """
    items, skipped = [], []
    media_ext = ml.MEDIA_EXT if ml is not None else {
        "jpg", "jpeg", "png", "heic", "heif", "mp4", "mov", "avi", "mkv"}
    arch_trash = {}

    def record_arch_trash(member):
        if ml is None:
            return None
        norm = member.replace("\\", "/")
        parts = [x for x in norm.split("/") if x not in ("", ".")]
        for i in range(len(parts) - 2):
            if (parts[i].casefold() == ml.TAKEOUT_DIR_NAME
                    and parts[i + 1].casefold() in ml.GOOGLE_PHOTOS_ROOT_NAMES
                    and parts[i + 2].casefold() in ml.TAKEOUT_TRASH_DIR_NAMES):
                tdir = os.path.join(path, *parts[:i + 3])
                rec = arch_trash.setdefault(
                    tdir, {"path": tdir, "name": parts[i + 2], "files": 0})
                if os.path.splitext(member)[1].lower().lstrip(".") in media_ext:
                    rec["files"] += 1
                return tdir
        return None

    def skip(src, rel, size, mtime_ns, kind, reason):
        skipped.append({"src": src, "rel": rel, "size": size,
                        "mtime_ns": mtime_ns, "kind": kind, "reason": reason})

    if kind == "archive":
        try:
            if zipfile.is_zipfile(path):
                with zipfile.ZipFile(path) as zf:
                    for info in zf.infolist():
                        if info.is_dir():
                            continue
                        if _is_system_member(info.filename):
                            continue
                        rel = os.path.join(label, info.filename)
                        if safe_member_path(os.path.abspath(os.path.join("work", label)),
                                            info.filename) is None:
                            continue
                        in_trash = record_arch_trash(info.filename) is not None
                        if in_trash and not include_takeout_trash:
                            continue
                        dt = time.mktime(info.date_time + (0, 0, -1))
                        if now - dt < min_age_s and dt <= now:
                            skip(path + " :: " + info.filename, rel, info.file_size,
                                 int(dt * 1e9), "zip-member", "young")
                            continue
                        items.append({"src": path + " :: " + info.filename,
                                      "rel": rel, "size": info.file_size,
                                      "mtime_ns": int(dt * 1e9), "kind": "zip-member"})
            elif tarfile.is_tarfile(path):
                with tarfile.open(path) as tf:
                    for m in tf.getmembers():
                        if not m.isfile():
                            continue
                        if _is_system_member(m.name):
                            continue
                        rel = os.path.join(label, m.name)
                        if safe_member_path("work", m.name) is None and \
                                safe_member_path(os.path.abspath("work"), m.name) is None:
                            continue
                        in_trash = record_arch_trash(m.name) is not None
                        if in_trash and not include_takeout_trash:
                            continue
                        if now - m.mtime < min_age_s:
                            skip(path + " :: " + m.name, rel, m.size,
                                 int(m.mtime * 1e9), "tar-member", "young")
                            continue
                        items.append({"src": path + " :: " + m.name,
                                      "rel": rel, "size": m.size,
                                      "mtime_ns": int(m.mtime * 1e9), "kind": "tar-member"})
            else:
                eprint("warning: not a readable archive, treated as one file: %s" % path)
                st = os.stat(path)
                items.append({"src": path, "rel": os.path.join(label, os.path.basename(path)),
                              "size": st.st_size, "mtime_ns": st.st_mtime_ns, "kind": "file"})
        except (OSError, zipfile.BadZipFile, tarfile.TarError) as exc:
            eprint("warning: cannot list archive %s: %s" % (path, exc))
    elif os.path.isdir(path):
        # Shared link policy: a symlink/junction root is refused and link
        # folders are pruned; link files are skipped via lstat (never followed
        # into a *.photoslibrary bundle).
        _refuse_link_root(path, what="source")
        skip_dir = _trash_skip(path, include_takeout_trash, trash_dirs, media_ext,
                               system_dirs)
        for dirpath, dirnames, filenames in _walk_dirs(path, skip_dir=skip_dir):
            if photos_hit(dirpath):
                eprint("refusing: source inside a Photos library: %s" % dirpath)
                sys.exit(EXIT_USAGE)
            dirnames.sort()
            dirnames[:] = [d for d in dirnames if not d.startswith(".")]
            for name in sorted(filenames):
                if name.startswith("."):
                    continue
                full = os.path.join(dirpath, name)
                try:
                    lst = os.lstat(full)
                except OSError:
                    continue
                if ml is not None and ml.link_kind(lst):
                    continue
                if not stat.S_ISREG(lst.st_mode):
                    continue
                try:
                    st = os.stat(full)
                except OSError:
                    continue
                rel = os.path.join(label, os.path.relpath(full, path))
                if is_placeholder(st):
                    skip(full, rel, st.st_size, st.st_mtime_ns, "file", "placeholder")
                    continue
                if now - st.st_mtime < min_age_s:
                    skip(full, rel, st.st_size, st.st_mtime_ns, "file", "young")
                    continue
                items.append({"src": full, "rel": rel, "size": st.st_size,
                              "mtime_ns": st.st_mtime_ns, "kind": "file"})
    else:
        st = os.stat(path)
        items.append({"src": path, "rel": os.path.join(label, os.path.basename(path)),
                      "size": st.st_size, "mtime_ns": st.st_mtime_ns, "kind": "file"})
    if arch_trash and trash_dirs is not None:
        trash_dirs.extend(arch_trash.values())
    return items, skipped


def intake_items(cfg, system_dirs=None):
    """Planned (src, rel, size, mtime_ns, kind) for every source file.

    Archives contribute their members (uncompressed sizes from the directory).
    Young files and cloud placeholders are skipped and counted, never copied.
    """
    min_age_s = float(cfg.get("min_age_minutes", 10)) * 60.0
    now = time.time()
    include_trash = cfg.get("takeout_trash") == "include"
    items, skipped = [], {"young": 0, "placeholder": 0}
    for src in cfg["sources"]:
        path, label = src["path"], src["label"]
        kind = src.get("kind") or source_kind(path)
        src_items, src_skipped = _list_source_items(path, label, kind, min_age_s, now,
                                                    include_takeout_trash=include_trash,
                                                    system_dirs=system_dirs)
        items.extend(src_items)
        for sk in src_skipped:
            if sk.get("reason") in skipped:
                skipped[sk["reason"]] += 1
    items.sort(key=lambda i: i["rel"])
    return items, skipped


def intake_plan_size(cfg):
    items, _sk = intake_items(cfg)
    return sum(i["size"] for i in items), len(items)


def _intake_tmp_token_ok(token):
    return (isinstance(token, str) and len(token) == 16
            and all(c in "0123456789abcdef" for c in token))


def _new_intake_tmp(dst):
    """Hidden unique tokenized temp path beside dst and its ownership token.

    The name is unpredictable (secrets.token_hex) so a pre-planted file or
    symlink cannot sit at the planned path; the pending journal records the
    exact path+token before creation so the sweep removes only our own temps.
    """
    token = secrets.token_hex(8)
    name = ".%s.consolidate-%s.part" % (os.path.basename(dst), token)
    return os.path.join(os.path.dirname(dst), name), token


def _open_exclusive_tmp(path):
    """Create path exclusively (O_CREAT|O_EXCL|O_NOFOLLOW, 0600).

    Never follows or truncates a pre-existing file/symlink: an existing path
    is refused with IOError instead of silently replacing it.
    """
    flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY
    flags |= getattr(os, "O_NOFOLLOW", 0)
    flags |= getattr(os, "O_BINARY", 0)
    try:
        return os.open(path, flags, 0o600)
    except OSError as exc:
        raise IOError("refusing existing or unusable temp path %s: %s" % (path, exc))


def _lstat_regular_same(path, created_st):
    """True when path is still the regular inode we created (never a link)."""
    try:
        st = os.lstat(path)
    except OSError:
        return False
    if ml is not None and ml.link_kind(st):
        return False
    if not stat.S_ISREG(st.st_mode):
        return False
    if created_st is not None and (st.st_dev != created_st.st_dev
                                   or st.st_ino != created_st.st_ino):
        return False
    return True


def _remove_own_tmp(path, created_st):
    """Remove ONLY the regular temp inode we created; never a link/other file."""
    if created_st is None or not _lstat_regular_same(path, created_st):
        return False
    try:
        os.remove(path)
        return True
    except OSError:
        return False


def copy_verified(src, dst, part=None, register=None):
    """Copy one file via an exclusive tokenized temp; verify once; rename.

    Hashes src while it is copied (one read), fsyncs, then hashes the temp
    once to verify the persisted bytes (<=2 full reads; returns the digest
    for the manifest so nothing re-reads the renamed file). `part`/`register`
    are test and pending-journal hooks; production generates a unique hidden
    `<basename>.consolidate-<token>.part` beside dst.
    """
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    if part is None:
        part, token = _new_intake_tmp(dst)
    else:
        token = None
    if register is not None:
        register(part, dst, token)
    h_src = hashlib.sha256()
    st_created = None
    try:
        with open(src, "rb") as fin:
            fd = _open_exclusive_tmp(part)
            st_created = os.fstat(fd)
            with os.fdopen(fd, "wb") as fout:
                while True:
                    chunk = fin.read(1 << 20)
                    if not chunk:
                        break
                    h_src.update(chunk)
                    fout.write(chunk)
                fout.flush()
                os.fsync(fout.fileno())
        h_part = sha256_file(part)
        if h_part != h_src.hexdigest():
            raise IOError("SHA-256 mismatch copying %s" % src)
        if not _lstat_regular_same(part, st_created):
            raise IOError("refusing changed temp path %s" % part)
        shutil.copystat(src, part)
        if not _lstat_regular_same(part, st_created):
            raise IOError("refusing changed temp path %s" % part)
        os.replace(part, dst)
        return h_part
    except BaseException:
        if st_created is not None:
            _remove_own_tmp(part, st_created)
        raise


def extract_member(archive, member, dst, mtime_ns=None, part=None, register=None):
    """Extract one archive member via the same exclusive tokenized temp.

    Hashes the member stream while extracting and the fsynced temp once
    (SHA-256 compare; <=2 reads) and returns the verified digest for the
    manifest. Same ownership/O_EXCL/no-follow rules as copy_verified.
    """
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    if part is None:
        part, token = _new_intake_tmp(dst)
    else:
        token = None
    if register is not None:
        register(part, dst, token)
    h_ext = hashlib.sha256()
    st_created = None

    def _stream(fin, fout):
        while True:
            chunk = fin.read(1 << 20)
            if not chunk:
                break
            h_ext.update(chunk)
            fout.write(chunk)
        fout.flush()
        os.fsync(fout.fileno())

    try:
        if zipfile.is_zipfile(archive):
            with zipfile.ZipFile(archive) as zf:
                with zf.open(member) as fin:
                    fd = _open_exclusive_tmp(part)
                    st_created = os.fstat(fd)
                    with os.fdopen(fd, "wb") as fout:
                        _stream(fin, fout)
        else:
            with tarfile.open(archive) as tf:
                fin = tf.extractfile(member)
                if fin is None:
                    raise IOError("cannot extract %s from %s" % (member, archive))
                with fin:
                    fd = _open_exclusive_tmp(part)
                    st_created = os.fstat(fd)
                    with os.fdopen(fd, "wb") as fout:
                        _stream(fin, fout)
        h_part = sha256_file(part)
        if h_part != h_ext.hexdigest():
            raise IOError("SHA-256 mismatch extracting %s from %s" % (member, archive))
        if mtime_ns is not None:
            # Same mtime the plan/manifest recorded (archive member date), so
            # the sibling --min-age gate sees the real age, not extraction time.
            if not _lstat_regular_same(part, st_created):
                raise IOError("refusing changed temp path %s" % part)
            os.utime(part, ns=(int(mtime_ns), int(mtime_ns)))
        if not _lstat_regular_same(part, st_created):
            raise IOError("refusing changed temp path %s" % part)
        os.replace(part, dst)
        return h_part
    except BaseException:
        if st_created is not None:
            _remove_own_tmp(part, st_created)
        raise


def _path_under(root, path):
    root_a = os.path.normcase(os.path.abspath(root))
    path_a = os.path.normcase(os.path.abspath(path))
    try:
        return os.path.commonpath([root_a, path_a]) == root_a
    except ValueError:
        return False


def _intake_tmp_matches(tmp, dst, token):
    """True when tmp is the hidden tokenized temp path beside dst (and token)."""
    if not _intake_tmp_token_ok(token):
        return False
    tmp_a = os.path.abspath(tmp)
    dst_a = os.path.abspath(dst)
    if os.path.dirname(tmp_a) != os.path.dirname(dst_a):
        return False
    want = ".%s.consolidate-%s.part" % (os.path.basename(dst_a), token)
    return os.path.basename(tmp_a) == want


def _load_intake_pending(path):
    """Read pending temp ownership records; torn/malformed lines are skipped."""
    out = []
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
                if isinstance(rec, dict) and all(
                        isinstance(rec.get(k), str) for k in ("tmp", "dst", "token")):
                    out.append(rec)
    except OSError:
        pass
    return out


class _IntakePending:
    """Append-only ownership journal for tokenized intake temps (thread-safe)."""

    def __init__(self, path):
        self.path = path
        self.lock = threading.Lock()

    def register(self, tmp, dst, token):
        if not token:
            return
        line = json.dumps({"tmp": tmp, "dst": dst, "token": token}, sort_keys=True) + "\n"
        with self.lock:
            with open(self.path, "a", encoding="utf-8") as fh:
                fh.write(line)
                fh.flush()
                os.fsync(fh.fileno())


def _prune_intake_pending(path):
    """Drop pending records whose temp path no longer exists (success/cleanup)."""
    recs = _load_intake_pending(path)
    keep = [r for r in recs if os.path.lexists(r["tmp"])]
    try:
        if keep:
            tmp_path = path + ".new"
            with open(tmp_path, "w", encoding="utf-8") as fh:
                for rec in keep:
                    fh.write(json.dumps(rec, sort_keys=True) + "\n")
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp_path, path)
        elif os.path.isfile(path):
            os.remove(path)
    except OSError:
        pass


def _sweep_intake_temps(work, pdir):
    """Remove only tokenized temps registered in our pending journal.

    Never follows or deletes links/unknown files: a pre-planted symlink or
    user file ending `.consolidate-part` (or any unregistered temp-like path)
    is preserved and reported on stderr. Owned temps must be regular lstat
    files at the exact recorded dst/token path under WORK.
    """
    work = os.path.abspath(work)
    pending_path = os.path.join(pdir, "pending.jsonl")
    records = _load_intake_pending(pending_path)
    handled = set()
    kept = []
    for rec in records:
        tmp, dst, token = rec["tmp"], rec["dst"], rec["token"]
        tmp_a, dst_a = os.path.abspath(tmp), os.path.abspath(dst)
        handled.add(os.path.normcase(tmp_a))
        if not (_path_under(work, tmp_a) and _path_under(work, dst_a)
                and _intake_tmp_matches(tmp_a, dst_a, token)):
            eprint("intake: preserving unowned pending temp entry (%s)" % os.path.basename(tmp_a))
            kept.append(rec)
            continue
        try:
            st = os.lstat(tmp_a)
        except OSError:
            continue  # already gone (renamed or cleaned before crash)
        if (ml is not None and ml.link_kind(st)) or not stat.S_ISREG(st.st_mode):
            eprint("intake: preserving non-regular file at owned temp path (%s)"
                   % os.path.basename(tmp_a))
            kept.append(rec)
            continue
        try:
            os.remove(tmp_a)
        except OSError as exc:
            eprint("intake: could not remove owned temp (%s): %s"
                   % (os.path.basename(tmp_a), exc))
            kept.append(rec)
    # Unknown temp-like leftovers are preserved and reported, never removed.
    for dirpath, _dn, filenames in _walk_dirs(work):
        for name in sorted(filenames):
            full = os.path.join(dirpath, name)
            if os.path.normcase(os.path.abspath(full)) in handled:
                continue
            if name.endswith(".consolidate-part") or (
                    name.startswith(".") and ".consolidate-" in name
                    and name.endswith(".part")):
                eprint("intake: preserving unknown temp-like file: %s" % name)
    try:
        if kept:
            tmp_path = pending_path + ".new"
            with open(tmp_path, "w", encoding="utf-8") as fh:
                for rec in kept:
                    fh.write(json.dumps(rec, sort_keys=True) + "\n")
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp_path, pending_path)
        elif os.path.isfile(pending_path):
            os.remove(pending_path)
    except OSError:
        pass


def _load_intake_journal(path):
    """Read back a (possibly torn) intake journal.

    Returns {journal_key: {"stat", "items", "skipped"}} for sources whose
    listing completed (a source_done after their last source_start).
    A new source_start invalidates the previous sequence for that source,
    so a crash-then-resume-then-crash chain can never reuse stale lines;
    partial sources are re-listed, torn/malformed lines skipped. Items come
    back with exactly the plan schema (src/rel/size/mtime_ns/kind).
    """
    done, pending, buf, skips = {}, {}, {}, {}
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
                if not isinstance(rec, dict):
                    continue
                mark = rec.get("jl")
                if mark == "source_start":
                    key = (rec.get("source"), rec.get("label"))
                    if key[0]:
                        done.pop(key, None)
                        pending[key] = rec.get("stat")
                        buf[key] = []
                        skips[key] = []
                elif mark == "item":
                    key = (rec.get("source"), rec.get("label"))
                    if key in pending:
                        item = {k: rec[k] for k in ("src", "rel", "size", "mtime_ns", "kind")
                                if k in rec}
                        if set(item) == {"src", "rel", "size", "mtime_ns", "kind"}:
                            buf[key].append(item)
                elif mark == "skip":
                    key = (rec.get("source"), rec.get("label"))
                    if key in pending:
                        sk = {k: rec[k] for k in ("src", "rel", "size", "mtime_ns",
                                                 "kind", "reason") if k in rec}
                        if set(sk) == {"src", "rel", "size", "mtime_ns", "kind", "reason"}:
                            skips[key].append(sk)
                elif mark == "source_done":
                    key = (rec.get("source"), rec.get("label"))
                    if key in pending:
                        done[key] = {"stat": pending.pop(key), "items": buf.pop(key),
                                     "skipped": skips.pop(key)}
    except OSError:
        pass
    return done


def _resolve_archive_skip(skip, min_age_s, now):
    """Re-apply the age gate with the resume-time clock to a journaled skip.

    Archive member metadata is frozen while the archive file itself is
    unchanged (the reuse precondition), so only the gate verdict can have
    moved: a member young at crash time may have aged into scope by resume
    time ("old enough" is sticky the other way). Mirrors _list_source_items.
    Returns ("item", item) or ("skip", skip).
    """
    mtime = skip["mtime_ns"] / 1e9
    if skip.get("kind") == "zip-member":
        young = now - mtime < min_age_s and skip["mtime_ns"] <= int(now * 1e9)
    else:
        young = now - mtime < min_age_s
    if young:
        return "skip", skip
    return "item", {k: skip[k] for k in ("src", "rel", "size", "mtime_ns", "kind")}


def _compact_intake_journal(path, ordered):
    """Rewrite the journal from the final in-memory listing (crash-safe).

    `ordered` is [(key, stat, items, skipped)] in config source order.
    Written to a fixed-name temp file (fsync) + atomic rename, so an
    interruption can only leave the previous valid journal behind (a
    torn temp file is overwritten by the next run).
    """
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        for (spath, label), stat, items, skipped in ordered:
            fh.write(json.dumps({"v": 1, "jl": "source_start", "source": spath,
                                 "label": label, "stat": stat}, sort_keys=True) + "\n")
            for sk in skipped:
                rec = dict(sk)
                rec.update({"v": 1, "jl": "skip", "source": spath, "label": label})
                fh.write(json.dumps(rec, sort_keys=True) + "\n")
            for item in items:
                rec = dict(item)
                rec.update({"v": 1, "jl": "item", "source": spath, "label": label})
                fh.write(json.dumps(rec, sort_keys=True) + "\n")
            fh.write(json.dumps({"v": 1, "jl": "source_done", "source": spath,
                                 "label": label, "stat": stat,
                                 "items": len(items),
                                 "skipped": len(skipped)}, sort_keys=True) + "\n")
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, path)


def _emit_journal_source(jf, spath, label, stat, items, skipped):
    """Append one complete fresh-listing sequence (start, skips, items, done).

    Skips are journaled before items, so a crash on the first item still
    leaves the skips recorded. Every line is flushed (an os._exit SIGKILL
    simulation discards unflushed stdio); fsync is batched every 200 lines
    and at the source boundary. Crash ticks fire once per item.
    """
    pending = 0

    def out(obj):
        nonlocal pending
        jf.write(json.dumps(obj, sort_keys=True) + "\n")
        jf.flush()  # SIGKILL-visible; durability comes from the fsync below
        pending += 1
        if pending >= 200:
            os.fsync(jf.fileno())
            pending = 0

    out({"v": 1, "jl": "source_start", "source": spath, "label": label, "stat": stat})
    for sk in skipped:
        rec = dict(sk)
        rec.update({"v": 1, "jl": "skip", "source": spath, "label": label})
        out(rec)
    for it in items:
        maybe_crash()
        rec = dict(it)
        rec.update({"v": 1, "jl": "item", "source": spath, "label": label})
        out(rec)
    out({"v": 1, "jl": "source_done", "source": spath, "label": label,
         "stat": stat, "items": len(items), "skipped": len(skipped)})
    os.fsync(jf.fileno())


def _intake_inplace(state):
    """True when intake is a no-op: in-place (move) mode has no working copy."""
    return (state.get("config") or {}).get("work_mode", "in-place") != "copy"


def _intake_inplace_noop(state):
    """#527: in-place intake commands print a notice, leave the stage skipped."""
    _normalize_intake_inplace(state)
    if stage_status(state, "intake") != "skipped":
        rec = state["stages"].setdefault("intake", {})
        rec["status"] = "skipped"
        rec["skip"] = {"at": time.strftime("%Y-%m-%dT%H:%M:%S"),
                       "reason": "work-mode in-place: sources are already a disposable copy"}
    print("intake: nothing to do: in-place mode works directly on the given folders")


def do_scan_intake(state, jobs=1):
    """List every source into plan.json, journaling progress incrementally.

    Each source's listing is appended to plans/00-intake/intake.jsonl
    (skips first, then items, then a source boundary marker; every line
    flushed, fsync every 200 lines). A re-run after an interruption re-lists
    folders and single files (cheap, always fresh) and reuses the journaled
    items of archives whose own (size, mtime_ns, ctime_ns) stat still matches
    (P6: ctime catches rewrites that restore size+mtime) - member metadata is
    frozen while the archive is unchanged, so only the age gate can have
    moved, and journaled skips are re-resolved with the resume-time clock.
    The resumed plan.json is identical to an uninterrupted run.
    Ctrl+C flushes the journal and re-raises (main reports exit 130).

    X-PAR #167: --jobs N lists the sources on a ThreadPoolExecutor (os.walk
    and archive reads are I/O-bound, the GIL is released). Futures are
    collected in config submission order and the journal/plan drain below
    runs in that order, so plan.json and intake.jsonl are byte-identical
    for any N; --jobs stays out of the plan (resume is N-independent).
    """
    cfg = state["config"]
    pdir = plan_dir(state, "intake")
    os.makedirs(pdir, exist_ok=True)
    reset_stage_records(state, "intake")
    journal_path = os.path.join(pdir, "intake.jsonl")
    reused = _load_intake_journal(journal_path)
    if jobs < 1:
        eprint("--jobs must be >= 1 (1 = serial)")
        sys.exit(EXIT_USAGE)
    min_age_s = float(cfg.get("min_age_minutes", 10)) * 60.0
    now = time.time()
    include_trash = include_takeout_trash(state)
    sources = [(os.path.abspath(s["path"]), s["label"]) for s in cfg["sources"]]
    kinds = {os.path.abspath(s["path"]): (s.get("kind") or source_kind(s["path"]))
             for s in cfg["sources"]}
    items, skipped = [], {"young": 0, "placeholder": 0}
    trash_dirs = []
    system_dirs = []
    used, pstate = [], {}
    nsrc = len(sources)

    def count_skip(sk):
        if sk.get("reason") in skipped:
            skipped[sk["reason"]] += 1

    # X-PAR #167 phase 1: list every source that cannot reuse the journal.
    # jobs > 1 runs the listings on a ThreadPoolExecutor; results are
    # collected in config submission order (never written from a worker),
    # so the journal/plan drain in phase 2 is identical for any N.
    # CTRL-C-POOLS #239: created outside the with-block so pool teardown
    # never waits for queued listings on the interrupt path (the drain
    # below raises KeyboardInterrupt through fut.result() while queued
    # futures are cancelled without waiting).
    fresh = {}
    ex = None
    if jobs > 1 and len(sources) > 1:
        ex = ThreadPoolExecutor(max_workers=min(jobs, len(sources)),
                                thread_name_prefix="intake-scan")
        try:
            futs = {}
            for (spath, label) in sources:
                key = (spath, label)
                kind = kinds.get(spath) or source_kind(spath)
                st = _source_stat(spath)
                old = reused.get(key)
                if kind == "archive" and old is not None and st is not None \
                        and old["stat"] == st:
                    continue  # resume fast path: nothing to list
                futs[key] = (st, ex.submit(_list_source_items, spath, label,
                                           kind, min_age_s, now, include_trash,
                                           trash_dirs, system_dirs))
            for (spath, label) in sources:
                key = (spath, label)
                if key not in futs:
                    continue  # resume fast path: nothing was listed
                # (st, (items, skipped)) in config order; result()
                # re-raises a listing failure in order, like the serial loop.
                st, fut = futs[key]
                fresh[key] = (st, fut.result())
        except KeyboardInterrupt:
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

    with open(journal_path, "a", encoding="utf-8") as jf:
        try:
            for n, (spath, label) in enumerate(sources, 1):
                if ml is not None:
                    ml.progress("media-consolidate: intake scan", n - 1, nsrc, state=pstate)
                key = (spath, label)
                kind = kinds.get(spath) or source_kind(spath)
                if key in fresh:
                    st = fresh[key][0]
                else:
                    st = _source_stat(spath)
                old = reused.get(key)
                if kind == "archive" and old is not None and st is not None \
                        and old["stat"] == st:
                    # frozen listing: reuse items, re-resolve skips with now.
                    # Silent (no new journal lines): the old complete
                    # sequence stays the last word for this source.
                    src_items = list(old["items"])
                    src_skipped = []
                    for sk in old["skipped"]:
                        verdict, rec = _resolve_archive_skip(sk, min_age_s, now)
                        if verdict == "item":
                            src_items.append(rec)
                        else:
                            src_skipped.append(rec)
                    for sk in src_skipped:
                        count_skip(sk)
                    items.extend(src_items)
                    used.append((key, st, src_items, src_skipped))
                    if ml is not None:
                        ml.progress("media-consolidate: intake scan", n, nsrc, state=pstate)
                    continue
                if key in fresh:
                    src_items, src_skipped = fresh[key][1]
                else:
                    src_items, src_skipped = _list_source_items(spath, label, kind,
                                                               min_age_s, now,
                                                               include_trash, trash_dirs,
                                                               system_dirs)
                _emit_journal_source(jf, spath, label, st, src_items, src_skipped)
                for sk in src_skipped:
                    count_skip(sk)
                items.extend(src_items)
                used.append((key, st, src_items, src_skipped))
                if ml is not None:
                    ml.progress("media-consolidate: intake scan", n, nsrc, state=pstate)
        except KeyboardInterrupt:
            try:
                jf.flush()
                os.fsync(jf.fileno())
            except OSError:
                pass
            eprint("intake scan interrupted: journal kept; re-run scan to resume")
            raise
        jf.flush()
        os.fsync(jf.fileno())
    if ml is not None:
        ml.progress("media-consolidate: intake scan", nsrc, nsrc, state=pstate)
    items.sort(key=lambda i: i["rel"])
    trash_info = ml.takeout_trash_info(trash_dirs, include_trash)
    system_info = ml.system_dir_info(system_dirs) if ml is not None else {"folders": 0, "files": 0, "dirs": []}
    plan = {"tool": TOOL, "stage": "intake", "version": VERSION,
            "items": items, "skipped": skipped}
    if trash_info["folders"]:
        plan["takeout_trash"] = trash_info
    if system_info["folders"]:
        plan["system_dirs"] = system_info
    atomic_write_json(os.path.join(pdir, "plan.json"), plan)
    _compact_intake_journal(journal_path, used)
    with open(os.path.join(pdir, "summary.txt"), "w", encoding="utf-8") as fh:
        fh.write("intake plan: %d files (%.1f MiB) from %d source(s)\n"
                 % (len(items), sum(i["size"] for i in items) / (1 << 20), len(cfg["sources"])))
        fh.write("skipped: %d young (< %s min), %d cloud placeholders\n"
                 % (skipped["young"], cfg.get("min_age_minutes", 10), skipped["placeholder"]))
        tt_line = ml.takeout_trash_line(trash_info)
        if tt_line:
            fh.write(tt_line + "\n")
        system_line = ml.system_dir_line(system_info)
        if system_line:
            fh.write(system_line + "\n")
    fg = input_fingerprint([s["path"] for s in cfg["sources"]],
                           include_takeout_trash(state))
    rec = state["stages"].setdefault("intake", {})
    rec["scan"] = {"at": time.strftime("%Y-%m-%dT%H:%M:%S"),
                   "plan": os.path.join("plans", PLAN_SUBDIR["intake"], "plan.json"),
                   "plan_sha256": sha256_file(os.path.join(pdir, "plan.json")),
                   "input_fingerprint": fg, "tool_versions": tool_versions(),
                   "counts": {"files": len(items)}}
    if trash_info["folders"]:
        rec["scan"]["takeout_trash"] = trash_info
    if system_info["folders"]:
        rec["scan"]["system_dirs"] = system_info
    set_status(state, "intake", "scanned")
    mark_later_scanned_stale(state, "intake")
    print("intake: %d files planned, %d young skipped, %d placeholders skipped"
          % (len(items), skipped["young"], skipped["placeholder"]))


def do_dryrun_intake(state):
    pdir = plan_dir(state, "intake")
    with open(os.path.join(pdir, "plan.json"), "rb") as fh:
        plan_bytes = fh.read()
    plan = json.loads(plan_bytes.decode("utf-8"))
    total = sum(i["size"] for i in plan["items"])
    has_archives = any(" :: " in i["src"] for i in plan["items"])
    with open(os.path.join(pdir, "dryrun.txt"), "w", encoding="utf-8") as fh:
        fh.write("intake will copy %d files (%.1f MiB) into the work area\n"
                 % (len(plan["items"]), total / (1 << 20)))
        fh.write("sources stay read-only; every copy is SHA-256 verified\n")
        if has_archives:
            fh.write("archives are extracted one at a time; after each one you may "
                     "delete that archive (this skill never deletes sources)\n")
    with open(os.path.join(pdir, "dryrun.txt"), "rb") as fh:
        dry_bytes = fh.read()
    token = sha256_bytes(plan_bytes + dry_bytes + b"intake")[:8]
    rec = state["stages"].setdefault("intake", {})
    rec["dry_run"] = {"at": time.strftime("%Y-%m-%dT%H:%M:%S"),
                      "token": token,
                      "output": os.path.join("plans", PLAN_SUBDIR["intake"], "dryrun.txt")}
    set_status(state, "intake", "dry-run")
    print("CONFIRM TOKEN: %s" % token)


def _copy_intake_item(item, dst, pending=None):
    """Copy/extract one planned intake item and return its verified hash.

    Runs on the caller thread when jobs=1, on pool threads otherwise; every
    item writes its own dst, so any worker count yields the same rec. The
    manifest append stays on the caller thread in plan order. copy_verified/
    extract_member return the digest computed while copying (+ one temp
    verification), so the renamed file is never hashed again here.
    """
    _slow = _slow_copy_delay()  # CTRL-C-POOLS #239 test seam (None in production)
    if _slow is not None:
        time.sleep(_slow)  # keep the pool busy while the SIGINT test fires
    register = pending.register if pending is not None else None
    try:
        if " :: " in item["src"]:
            archive, member = item["src"].split(" :: ", 1)
            digest = extract_member(archive, member, dst, mtime_ns=item.get("mtime_ns"),
                                    register=register)
        else:
            digest = copy_verified(item["src"], dst, register=register)
        if item.get("size") is not None and os.path.getsize(dst) != int(item["size"]):
            raise IOError("size mismatch extracting/copying %s (expected %s, got %s)"
                          % (item["src"], item["size"], os.path.getsize(dst)))
    except zipfile.BadZipFile as exc:
        raise IOError("archive member CRC/size check failed: %s" % exc)
    return {"src": item["src"], "rel": item["rel"], "work": dst, "size": item["size"],
            "mtime": item["mtime_ns"], "sha256": digest}


def do_apply_intake(state, jobs=1):
    """Copy every planned file into WORK, appending one manifest line each.

    X-PAR #167: --jobs N copies on a ThreadPoolExecutor (copy and hash are
    I/O-bound). Reuse decisions stay serial (cheap stat; sha only on size
    match); copies run on the pool; the manifest drain below runs in plan
    order, so manifest.jsonl is byte-identical for any N. A manifest
    heartbeat thread re-emits the stderr progress line while a single huge
    file stalls the per-item ticks. --jobs stays out of the plan and the
    counts (resume is N-independent).
    """
    cfg = state["config"]
    pdir = plan_dir(state, "intake")
    with open(os.path.join(pdir, "plan.json"), encoding="utf-8") as fh:
        plan = json.load(fh)
    work = os.path.abspath(cfg["work"])
    manifest = os.path.join(pdir, "manifest.jsonl")
    done = {}
    if os.path.isfile(manifest):  # resume: keep already verified copies
        with open(manifest, encoding="utf-8") as fh:
            for line in fh:
                if line.strip():
                    try:
                        r = json.loads(line)
                        # older manifests lack "rel": derive it from the work path
                        rel = r.get("rel") or os.path.relpath(r["work"], work)
                        done[rel] = r
                    except (ValueError, KeyError):
                        continue
    # Sweep only our registered tokenized temps (never unknown *.consolidate-part
    # user files/symlinks; links are preserved and reported, never followed).
    pending_path = os.path.join(pdir, "pending.jsonl")
    _sweep_intake_temps(work, pdir)
    pending = _IntakePending(pending_path)
    if jobs < 1:
        eprint("--jobs must be >= 1 (1 = serial)")
        sys.exit(EXIT_USAGE)
    counts = {"copied": 0, "reused": 0}
    total_items = len(plan["items"])
    pstate = {}  # caller-owned throttle memory for ml.progress
    # Ordered actions in plan order: the drain below (and only it) touches
    # the manifest, so the file is identical for any --jobs.
    all_actions = []  # ("reuse", item, dst) | ("copy", item, dst)
    item_ok = {}
    for item in plan["items"]:
        dst = os.path.join(work, item["rel"])
        old = done.get(item["rel"])
        if old and old.get("size") == item["size"] and os.path.isfile(dst) \
                and sha256_file(dst) == old.get("sha256"):
            all_actions.append(("reuse", item, dst))
            item_ok[item["rel"]] = True
        else:
            all_actions.append(("copy", item, dst))

    def _arc_of(item):
        src = item.get("src") or ""
        return src.split(" :: ", 1)[0] if " :: " in src else None

    archive_groups = []
    for src_cfg in cfg["sources"]:
        if (src_cfg.get("kind") or source_kind(src_cfg["path"])) != "archive":
            continue
        apath = os.path.realpath(os.path.abspath(src_cfg["path"]))
        members = [i for i in plan["items"] if _arc_of(i) in (apath, src_cfg["path"])]
        archive_groups.append({"path": apath, "items": members})
    selected_arch = None
    if archive_groups:
        for g in archive_groups:
            if not all(item_ok.get(i["rel"]) for i in g["items"]):
                selected_arch = g["path"]
                break
    if archive_groups and selected_arch is not None:
        actions = [a for a in all_actions
                   if _arc_of(a[1]) is None or _arc_of(a[1]) == selected_arch]
    else:
        actions = list(all_actions)
    for kind, _item, _dst in actions:
        if kind == "reuse":
            counts["reused"] += 1
    total_items = len(actions)
    copies = [(item, dst) for (kind, item, dst) in actions if kind == "copy"]
    counter = {"done": 0}  # completed units, read by the heartbeat thread
    stop = threading.Event()
    hb = _start_manifest_heartbeat(counter, total_items, stop)
    try:
        with open(manifest, "a", encoding="utf-8") as mf:
            try:
                def drain(resolve):
                    for n, (kind, item, dst) in enumerate(actions, 1):
                        maybe_crash()
                        if ml is not None:
                            ml.progress("media-consolidate: intake", n, total_items,
                                        state=pstate)
                        counter["done"] = n
                        if kind == "reuse":
                            continue
                        rec = resolve(item, dst)
                        mf.write(json.dumps(rec, sort_keys=True) + "\n")
                        mf.flush()
                        os.fsync(mf.fileno())
                        counts["copied"] += 1
                        item_ok[item["rel"]] = True

                if jobs > 1 and len(copies) > 1:
                    # CTRL-C-POOLS #239: created OUTSIDE the with-block so
                    # pool teardown never waits for queued futures on the
                    # interrupt path (cancel + no-wait shutdown); the journal
                    # keeps the lines drained so far, in plan order.
                    ex = ThreadPoolExecutor(max_workers=min(jobs, len(copies)),
                                            thread_name_prefix="intake-copy")
                    try:
                        futs = {item["rel"]: ex.submit(_copy_intake_item, item, dst, pending)
                                for item, dst in copies}
                        # collect in plan (submission) order, never from a worker
                        drain(lambda item, dst: futs[item["rel"]].result())
                    except KeyboardInterrupt:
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
                    drain(lambda item, dst: _copy_intake_item(item, dst, pending))
            except KeyboardInterrupt:
                try:
                    mf.flush()
                    os.fsync(mf.fileno())
                except OSError:
                    pass
                eprint("intake apply interrupted: manifest kept; re-run apply to resume")
                raise
    finally:
        stop.set()
        if hb is not None:
            hb.join()
    _prune_intake_pending(pending_path)
    rec = state["stages"].setdefault("intake", {})
    if archive_groups and selected_arch is not None:
        grp = next(g for g in archive_groups if g["path"] == selected_arch)
        gbytes = sum(i.get("size") or 0 for i in grp["items"])
        print("intake: archive extracted and verified: %s (%d files, %.1f MiB); "
              "you may delete this archive now (this skill never deletes sources)"
              % (selected_arch, len(grp["items"]), gbytes / float(1 << 20)))
        remaining = [g for g in archive_groups
                     if not all(item_ok.get(i["rel"]) for i in g["items"])]
        if remaining:
            with open(os.path.join(pdir, "summary.txt"), "a", encoding="utf-8") as fh:
                fh.write("part: archive verified (%d files); %d archive(s) remain\n"
                         % (len(grp["items"]), len(remaining)))
            rec["apply"] = {"at": time.strftime("%Y-%m-%dT%H:%M:%S"),
                            "partial": True, "counts": counts,
                            "archives_completed": len(archive_groups) - len(remaining),
                            "archives_total": len(archive_groups)}
            set_status(state, "intake", "dry-run")
            print("intake: %d archive(s) remain; run apply again with the same token "
                  "to extract the next one" % len(remaining))
            return
    with open(os.path.join(pdir, "summary.txt"), "a", encoding="utf-8") as fh:
        fh.write("applied: %d copied, %d reused verified\n" % (counts["copied"], counts["reused"]))
    rec["apply"] = {"at": time.strftime("%Y-%m-%dT%H:%M:%S"),
                    "output_fingerprint": input_fingerprint([work], include_takeout_trash(state)),
                    "counts": counts}
    set_status(state, "intake", "applied")
    print("intake applied: %d copied, %d reused verified" % (counts["copied"], counts["reused"]))


# ----------------------------------------------------------------- repair

def media_files(roots, include_takeout_trash=False, trash_dirs=None,
                system_dirs=None):
    if ml is not None:
        exts = ml.MEDIA_EXT
    else:
        exts = {"jpg", "jpeg", "png", "heic", "heif", "mp4", "mov", "avi", "mkv"}
    out = []
    for root in roots:
        root = os.path.abspath(root)
        _refuse_link_root(root, what="scan root")
        skip = _trash_skip(root, include_takeout_trash, trash_dirs, exts,
                           system_dirs)
        for dirpath, dirnames, filenames in _walk_dirs(root, skip_dir=skip):
            dirnames.sort()
            for name in sorted(filenames):
                if name.startswith("."):
                    continue
                full = os.path.join(dirpath, name)
                try:
                    st = os.lstat(full)
                except OSError:
                    continue
                if ml is not None and ml.link_kind(st):
                    continue
                if not stat.S_ISREG(st.st_mode):
                    continue
                ext = os.path.splitext(name)[1].lower().lstrip(".")
                if ext in exts:
                    out.append(full)
    return sorted(out)


_RepairEntry = namedtuple("_RepairEntry",
                           ["size", "mtime", "ctime", "sha256", "record"])
"""One loaded repair-journal line. Field access (entry.record) instead of
indexes: the finalize step once read [3] after sha256 was inserted (#304
shipped diagnose.jsonl full of bare hashes on Windows)."""


def _load_repair_journal(path):
    """Read back a (possibly torn) repair journal: last complete line wins.

    Keys each record by path; torn or malformed lines are skipped. Returns
    {path: _RepairEntry}; pre-HARDEN2 lines without
    "ctime" come back with ctime None (never reused: re-diagnosed once,
    then rewritten with ctime); pre-#293 lines without "tools"/"mode"
    never match the current run either (re-diagnosed once, then rewritten
    with them); lines without "sha256" never match files whose content
    hash is known (re-diagnosed once, then rewritten with it).
    """
    prev = {}
    try:
        with open(path, encoding="utf-8") as fh:
            for line in fh:
                if not line.strip():
                    continue
                try:
                    r = json.loads(line)
                except ValueError:
                    continue
                if isinstance(r, dict) and r.get("path") is not None:
                    try:
                        prev[r["path"]] = _RepairEntry(
                            r["size"], r["mtime"],
                            r.get("ctime"), r.get("sha256"), r)
                    except KeyError:
                        continue
    except OSError:
        pass
    return prev


def _repair_reusable(rec):
    """A journaled repair verdict worth reusing on resume.

    Transient ERROR lines are always re-diagnosed: a one-off ffmpeg
    hiccup must not become a permanent verdict.
    """
    return rec.get("verdict") not in ("ERROR", None)


def _repair_content_sha(path, st):
    """Content hash for small files (<=1MiB); None when big or unreadable.

    On Windows ctime is the creation time, so stat alone cannot catch a
    same-size rewrite with a restored mtime. Hashing only small files keeps
    the resume cheap: big files keep stat identity, and a hash mismatch (or a
    journal line without one) simply re-diagnoses once.
    """
    if st.st_size > (1 << 20):
        return None
    try:
        h = hashlib.sha256()
        with open(path, "rb") as fh:
            for chunk in iter(lambda: fh.read(1 << 20), b""):
                h.update(chunk)
        return h.hexdigest()
    except OSError:
        return None


_NO_SHA = object()


def _repair_reusable_entry(old, st, tools, path, sha=_NO_SHA):
    """Full resume key for one journaled line: identity, tools, mode (P6).

    (size, mtime_ns, ctime_ns) must still match, the line must come from the
    same diagnose mode under the same decoder versions, and the verdict must
    be reusable. Small files (<=1MiB) also carry a content hash: on Windows
    ctime is the creation time, so a same-size rewrite with a restored mtime
    would otherwise reuse a stale verdict. Lines from pre-#293 journals (no
    tools/mode recorded) or without a hash where one is now known never
    match and are re-diagnosed once, then rewritten with the identity.

    Callers that already hashed the file right after its stat (the P6
    journal path) pass sha so the verdict and the stored identity describe
    the same instant; omitted, the hash is computed from the file now.
    """
    if sha is _NO_SHA:
        sha = _repair_content_sha(path, st)
    return ((old.size, old.mtime, old.ctime, old.sha256) ==
            (st.st_size, st.st_mtime_ns, getattr(st, "st_ctime_ns", 0), sha)
            and old.record.get("tools") == tools
            and old.record.get("mode") == REPAIR_MODE
            and _repair_reusable(old.record))


def _repair_verdict_classes(diag=None):
    """(broken, convert) verdict sets read from media-repair diagnose.py (#569).

    The verdict codes have one owner: media-repair's diagnose.py documents
    them in its module docstring ("Verdict codes" block); read that list
    from the sibling source instead of keeping a second hard-coded copy
    here (and without touching diagnose.py, so its content hash and the
    diagnose.jsonl `tools` fingerprint stay unchanged). Only the
    convert-handled class (INCOMPATIBLE_CODEC) is named here: it is the
    split this stage applies. A stub/missing diagnose.py yields an empty
    verdict list, so every non-OK verdict counts as broken.
    """
    verdicts = ()
    if diag:
        try:
            with open(diag, encoding="utf-8") as fh:
                tree = ast.parse(fh.read())
            doc = ast.get_docstring(tree) or ""
            found, in_block = [], False
            for line in doc.splitlines():
                if not in_block:
                    if line.strip().startswith("Verdict codes"):
                        in_block = True
                    continue
                m = re.match(r"^ {4}([A-Z][A-Z0-9_]+)\s", line)
                if m:
                    found.append(m.group(1))
            verdicts = tuple(found)
        except (OSError, SyntaxError, ValueError):
            verdicts = ()
    convert = set()
    if not verdicts or "INCOMPATIBLE_CODEC" in verdicts:
        convert.add("INCOMPATIBLE_CODEC")
    broken = set(verdicts) - {"OK"} - convert
    return broken, convert


def _repair_row_findings(rec):
    """Findings text for repair-list.csv: explanation plus first decoder lines."""
    text = str(rec.get("findings", "") or "")
    parts = [text] if text else []
    for line in (rec.get("decode_lines") or [])[:3]:
        line = str(line)
        if line and not any(line in p for p in parts):
            parts.append(line[:300])
    return " | ".join(parts)[:1000]


def do_scan_repair(state, jobs=None):
    """Diagnose every media file, journaling each verdict incrementally.

    plans/01-repair/diagnose.jsonl is opened in append mode and never
    truncated mid-run: each completed unit is flushed + fsync'd, so a
    kill -9 loses at most the in-flight file. A re-run reuses journaled
    lines whose (size, mtime, ctime), diagnose mode (--full) and decoder
    versions (ffmpeg/ffprobe/diagnose.py) still match, rewriting only the
    rest; at the end the journal is rewritten atomically in walk order, so
    an interrupted-and-resumed scan is byte-identical to a full run.
    Ctrl+C flushes the journal and re-raises (main reports exit 130).

    #534: the per-file diagnose subprocesses run in a thread pool of `jobs`
    workers (default from CLI: CPU count capped). Workers only diagnose and
    return records; the main thread is the single journal writer and commits
    results in walk order (flush + fsync per record), so diagnose.jsonl is
    byte-identical for 1 vs N jobs and resume stays deterministic.
    """
    cfg = state["config"]
    pdir = plan_dir(state, "repair")
    os.makedirs(pdir, exist_ok=True)
    reset_stage_records(state, "repair")
    roots = stage_roots(state, "repair")
    diag = sibling_script(state, "media-repair", "diagnose.py")
    broken_verdicts, transcode_verdicts = _repair_verdict_classes(diag)
    py = pick_python(state, "media-repair")
    out_path = os.path.join(pdir, "diagnose.jsonl")
    prev = _load_repair_journal(out_path)
    tools = _repair_tools(diag)
    trash_dirs = []
    system_dirs = []
    files = media_files(roots, include_takeout_trash(state), trash_dirs=trash_dirs,
                        system_dirs=system_dirs)
    trash_info = ml.takeout_trash_info(trash_dirs, include_takeout_trash(state))
    system_info = ml.system_dir_info(system_dirs)
    n_files = len(files)
    pstate = {}  # caller-owned throttle memory
    t0 = time.monotonic()
    counts, broken_rows, transcode_rows = {}, [], []
    n = 0
    if jobs is None:
        jobs = _default_repair_jobs()
    try:
        jobs = int(jobs)
    except (TypeError, ValueError):
        jobs = 1
    if jobs < 1:
        eprint("--jobs must be >= 1 (1 = serial)")
        sys.exit(EXIT_USAGE)

    def record_for(path, st, sha, proc):
        verdict, findings = "UNKNOWN", (proc.stdout or "")[-500:]
        decode_lines, decode_meta = [], {}
        if proc.returncode == 0:
            try:
                obj = json.loads(proc.stdout or "{}")
                verdict = obj.get("verdict", "UNKNOWN")
                findings = obj.get("explanation", obj.get("findings", findings))
                decode_lines = obj.get("decode_lines") or []
                for key in ("decode_error_lines", "decode_benign_lines",
                            "decode_class", "decode_audio_only",
                            "decode_classes", "trailing_padding_bytes",
                            "truncated_by_index", "truncated_by_atoms",
                            "png_errors", "bad_header", "decode_errors_sample",
                            "signature", "format", "duration", "streams"):
                    if key in obj:
                        decode_meta[key] = obj.get(key)
            except ValueError:
                pass
        else:
            verdict = "ERROR"
        rec = {"path": path, "size": st.st_size,
               "mtime": st.st_mtime_ns,
               "ctime": getattr(st, "st_ctime_ns", 0),
               "sha256": sha,
               "mode": REPAIR_MODE,
               "tools": tools,
               "verdict": verdict,
               "findings": findings,
               "decode_lines": decode_lines}
        rec.update(decode_meta)
        return rec

    parallel = jobs > 1 and n_files > 1
    if not parallel:
        try:
            with open(out_path, "a", encoding="utf-8") as out:
                for n, path in enumerate(files, 1):
                    _repair_progress(n, n_files, t0, pstate)
                    try:
                        st = os.stat(path)
                    except OSError:
                        continue
                    # P6: hash the content at stat time, BEFORE diagnose runs; a
                    # same-size rewrite during the diagnosis must not pair the
                    # old verdict with the new content's hash.
                    sha = _repair_content_sha(path, st)
                    old = prev.get(path)
                    if old is not None and _repair_reusable_entry(old, st, tools, path, sha):
                        continue  # journaled already: the line stays in the file
                    maybe_crash()
                    # P-U2: the whole video is decoded (thorough by default; correctness first)
                    proc = run_sibling(state, "repair", [py, "-I", diag, path, "--json", "--full"])
                    rec = record_for(path, st, sha, proc)
                    out.write(json.dumps(rec, sort_keys=True) + "\n")
                    out.flush()
                    os.fsync(out.fileno())
        except KeyboardInterrupt:
            eprint("repair scan interrupted after %d/%d files: journal kept; re-run scan to resume"
                   % (n, n_files))
            raise
        _repair_progress(n_files, n_files, t0, pstate)
    else:
        # Phase 1 (main): stat + hash + resume decision in walk order, BEFORE
        # any diagnose subprocess runs (P6).
        tasks = []
        for path in files:
            try:
                st = os.stat(path)
            except OSError:
                tasks.append({"path": path, "st": None, "sha": None, "mode": "skip"})
                continue
            sha = _repair_content_sha(path, st)
            old = prev.get(path)
            if old is not None and _repair_reusable_entry(old, st, tools, path, sha):
                tasks.append({"path": path, "st": st, "sha": sha, "mode": "reuse"})
            else:
                tasks.append({"path": path, "st": st, "sha": sha, "mode": "run"})
        abort = threading.Event()
        running = {}
        rlock = threading.Lock()

        def track(proc):
            with rlock:
                running[id(proc)] = proc

        def untrack(proc):
            with rlock:
                running.pop(id(proc), None)

        def kill_running():
            with rlock:
                procs = list(running.values())
            for proc in procs:
                try:
                    proc.kill()
                except OSError:
                    pass

        def run_one(task):
            if abort.is_set():
                return None
            proc = run_sibling(state, "repair",
                               [py, "-I", diag, task["path"], "--json", "--full"],
                               track=track, untrack=untrack, abort=abort,
                               crash_tick=False)
            return record_for(task["path"], task["st"], task["sha"], proc)

        pool = None
        completed = 0
        fut_by_pos = {}
        if any(t["mode"] == "run" for t in tasks):
            pool = ThreadPoolExecutor(max_workers=jobs, thread_name_prefix="repair-scan")
        try:
            with open(out_path, "a", encoding="utf-8") as out:
                next_submit = 0
                next_commit = 0
                window = max(1, jobs * 2)
                while next_commit < len(tasks):
                    while next_commit < len(tasks) and tasks[next_commit]["mode"] != "run":
                        next_commit += 1
                        completed += 1
                        _repair_progress(completed, n_files, t0, pstate)
                    while pool is not None and next_submit < len(tasks) \
                            and len(fut_by_pos) < window:
                        if tasks[next_submit]["mode"] == "run":
                            fut_by_pos[next_submit] = pool.submit(run_one, tasks[next_submit])
                        next_submit += 1
                    if next_commit >= len(tasks):
                        break
                    fut = fut_by_pos.pop(next_commit)
                    rec = fut.result()
                    if rec is not None:
                        out.write(json.dumps(rec, sort_keys=True) + "\n")
                        out.flush()
                        os.fsync(out.fileno())
                    next_commit += 1
                    completed += 1
                    _repair_progress(completed, n_files, t0, pstate)
                    maybe_crash()
        except KeyboardInterrupt:
            abort.set()
            if pool is not None:
                try:
                    pool.shutdown(wait=False, cancel_futures=True)
                except Exception:
                    pass
                pool = None
            for fut in list(fut_by_pos.values()):
                fut.cancel()
            kill_running()
            eprint("repair scan interrupted after %d/%d files: journal kept; re-run scan to resume"
                   % (completed, n_files))
            raise
        finally:
            if pool is not None:
                if sys.exc_info()[1] is not None:
                    abort.set()
                    try:
                        pool.shutdown(wait=False, cancel_futures=True)
                    except Exception:
                        pass
                    kill_running()
                else:
                    pool.shutdown(wait=True)
        _repair_progress(n_files, n_files, t0, pstate)
    final = _load_repair_journal(out_path)
    tmp = out_path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        for path in files:
            if path in final:
                fh.write(json.dumps(final[path].record, sort_keys=True) + "\n")
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, out_path)
    n_informational = 0
    with open(out_path, encoding="utf-8") as fh:
        for line in fh:
            if line.strip():
                try:
                    r = json.loads(line)
                except ValueError:
                    continue
                v = r.get("verdict", "UNKNOWN")
                counts[v] = counts.get(v, 0) + 1
                if v == "OK":
                    if (r.get("decode_benign_lines") or 0) > 0:
                        n_informational += 1
                    continue
                if v in transcode_verdicts:
                    transcode_rows.append(r)
                elif v in broken_verdicts or v != "OK":
                    broken_rows.append(r)
    n_broken, n_transcode = len(broken_rows), len(transcode_rows)
    classes = {"broken": n_broken, "transcode": n_transcode,
               "informational": n_informational}
    with open(os.path.join(pdir, "summary.txt"), "w", encoding="utf-8") as fh:
        fh.write("repair diagnose: %d files\n" % sum(counts.values()))
        for verdict in sorted(counts):
            fh.write("  %s: %d\n" % (verdict, counts[verdict]))
        fh.write("%s broken, %s valid but not widely playable (convert handles them)\n"
                 % (format(n_broken, ","), format(n_transcode, ",")))
        fh.write("%s informational (benign decoder noise, not damage)\n"
                 % format(n_informational, ","))
        tt_line = ml.takeout_trash_line(trash_info)
        if tt_line:
            fh.write(tt_line + "\n")
        system_line = ml.system_dir_line(system_info)
        if system_line:
            fh.write(system_line + "\n")
    for name, list_rows in (("repair-list.csv", broken_rows),
                            ("transcode-list.csv", transcode_rows)):
        with open(os.path.join(pdir, name), "w", encoding="utf-8",
                  newline="") as fh:
            w = csv.writer(fh)
            w.writerow(["path", "verdict", "findings"])
            for r in list_rows:
                w.writerow([r["path"], r["verdict"],
                            _repair_row_findings(r)])
    repair_plan = None
    rb = repair_batch_script(state)
    if rb and broken_rows:
        repair_plan = os.path.join(pdir, "repair-plan.json")
        py = pick_python(state, "media-repair")
        proc = run_sibling(state, "repair",
                           [py, "-I", rb, "plan", "--diagnose", out_path,
                            "--out", repair_plan])
        if proc.returncode != 0:
            eprint("repair plan failed: %s"
                   % ((proc.stderr or proc.stdout or "")[-500:]))
            repair_plan = None
    rec = state["stages"].setdefault("repair", {})
    rec["backup_root"] = REPAIR_BACKUP_ROOT
    rec["scan"] = {"at": time.strftime("%Y-%m-%dT%H:%M:%S"),
                   "plan": os.path.join("plans", PLAN_SUBDIR["repair"], "diagnose.jsonl"),
                   "plan_sha256": sha256_file(out_path),
                   "input_fingerprint": input_fingerprint(roots, include_takeout_trash(state)),
                   "tool_versions": tool_versions(),
                   "counts": counts, "classes": classes}
    if repair_plan:
        rec["scan"]["repair_plan"] = os.path.join(
            "plans", PLAN_SUBDIR["repair"], "repair-plan.json")
    if trash_info["folders"]:
        rec["scan"]["takeout_trash"] = trash_info
    if system_info["folders"]:
        rec["scan"]["system_dirs"] = system_info
    set_status(state, "repair", "scanned")
    mark_later_scanned_stale(state, "repair")
    print("repair: %d files diagnosed, %s broken, %s valid but not widely playable "
          "(convert handles them), %s informational (see repair-list.csv / transcode-list.csv)"
          % (sum(counts.values()), format(n_broken, ","),
             format(n_transcode, ","), format(n_informational, ",")))


def do_dryrun_repair(state):
    pdir = plan_dir(state, "repair")
    diag_path = os.path.join(pdir, "diagnose.jsonl")
    plan_path = os.path.join(pdir, "repair-plan.json")
    dry_path = os.path.join(pdir, "dryrun.txt")
    rec = state["stages"].setdefault("repair", {})
    rec.setdefault("backup_root", REPAIR_BACKUP_ROOT)
    rb = repair_batch_script(state)
    if rb:
        py = pick_python(state, "media-repair")
        if not os.path.isfile(plan_path):
            proc = run_sibling(state, "repair",
                               [py, "-I", rb, "plan", "--diagnose", diag_path,
                                "--out", plan_path])
            if proc.returncode != 0:
                eprint("repair plan failed: %s"
                       % ((proc.stderr or proc.stdout or "")[-1000:]))
                set_status(state, "repair", "failed")
                if state.get("_state_dir"):
                    save_state(state["_state_dir"], state)
                sys.exit(1)
        proc = run_sibling(state, "repair",
                           [py, "-I", rb, "dry-run", "--plan", plan_path,
                            "--out", dry_path])
        if proc.returncode == EXIT_STALE:
            set_status(state, "repair", "stale")
            if state.get("_state_dir"):
                save_state(state["_state_dir"], state)
            eprint("repair: plan is stale; re-run scan repair")
            sys.exit(EXIT_STALE)
        if proc.returncode != 0:
            eprint("repair dry-run failed: %s"
                   % ((proc.stderr or proc.stdout or "")[-1000:]))
            set_status(state, "repair", "failed")
            if state.get("_state_dir"):
                save_state(state["_state_dir"], state)
            sys.exit(1)
        with open(dry_path, "rb") as fh:
            dry_bytes = fh.read()
        token = sha256_bytes(primary_bytes(state, "repair") + dry_bytes + b"repair")[:8]
        rec["dry_run"] = {"at": time.strftime("%Y-%m-%dT%H:%M:%S"), "token": token,
                          "output": os.path.join("plans", PLAN_SUBDIR["repair"],
                                                 "dryrun.txt")}
        set_status(state, "repair", "dry-run")
        out = (proc.stdout or "").rstrip("\n")
        if out:
            print(out)
        if "CONFIRM TOKEN:" not in out:
            print("CONFIRM TOKEN: %s" % token)
        return
    # legacy fallback: a media-repair install without repair_batch.py
    with open(diag_path, "rb") as fh:
        diag_bytes = fh.read()
    with open(dry_path, "w", encoding="utf-8") as fh:
        fh.write("repair is diagnose-only: fixing is manual, one file at a time,\n"
                 "with the media-repair playbooks. This apply only records that the\n"
                 "list was reviewed; nothing is modified.\n")
    with open(dry_path, "rb") as fh:
        dry_bytes = fh.read()
    token = sha256_bytes(diag_bytes + dry_bytes + b"repair")[:8]
    rec["dry_run"] = {"at": time.strftime("%Y-%m-%dT%H:%M:%S"), "token": token,
                      "output": os.path.join("plans", PLAN_SUBDIR["repair"], "dryrun.txt")}
    set_status(state, "repair", "dry-run")
    print("CONFIRM TOKEN: %s" % token)


def repair_journal_counts(state):
    """fixed/failed/manual counts from plans/01-repair/journal.jsonl (#574)."""
    p = os.path.join(plan_dir(state, "repair"), "journal.jsonl")
    latest = {}
    for r in _read_jsonl_records(p):
        if r.get("op") == "repair" and r.get("source"):
            latest[r["source"]] = r
        elif r.get("op") == "undo" and r.get("status") == "undone" \
                and r.get("source"):
            cur = latest.get(r["source"])
            if cur is not None and cur.get("output") == r.get("output"):
                latest.pop(r["source"], None)
    return {"fixed": sum(1 for r in latest.values() if r.get("status") == "created"),
            "failed": sum(1 for r in latest.values() if r.get("status") == "failed"),
            "manual": sum(1 for r in latest.values() if r.get("status") == "manual")}


def do_apply_repair(state):
    rec = state["stages"].setdefault("repair", {})
    rec.setdefault("backup_root", REPAIR_BACKUP_ROOT)
    pdir = plan_dir(state, "repair")
    rb = repair_batch_script(state)
    if rb:
        plan_path = os.path.join(pdir, "repair-plan.json")
        dry_path = os.path.join(pdir, "dryrun.txt")
        journal = os.path.join(pdir, "journal.jsonl")
        token = (rec.get("dry_run") or {}).get("token")
        if not token:
            eprint("repair: run dry-run first (no token recorded); refusing")
            sys.exit(EXIT_TOKEN)
        py = pick_python(state, "media-repair")
        proc = run_sibling(state, "repair",
                           [py, "-I", rb, "apply", "--plan", plan_path,
                            "--confirm", token, "--dryrun", dry_path,
                            "--journal", journal])
        out = (proc.stdout or "").strip()
        if out:
            print(out)
        counts = repair_journal_counts(state)
        fingerprint = input_fingerprint(stage_roots(state, "repair"),
                                        include_takeout_trash(state))
        if proc.returncode == EXIT_STALE:
            set_status(state, "repair", "stale")
            if state.get("_state_dir"):
                save_state(state["_state_dir"], state)
            eprint("repair: plan is stale; re-run scan repair")
            sys.exit(EXIT_STALE)
        if proc.returncode == EXIT_TOKEN:
            eprint("repair: token does not match the current plan + dry-run")
            sys.exit(EXIT_TOKEN)
        if proc.returncode not in (0, 3):
            rec["apply"] = {"at": time.strftime("%Y-%m-%dT%H:%M:%S"),
                            "exit": proc.returncode, "counts": counts,
                            "output_fingerprint": fingerprint}
            set_status(state, "repair", "failed")
            if state.get("_state_dir"):
                save_state(state["_state_dir"], state)
            eprint("repair apply failed:\n%s"
                   % ((proc.stderr or "")[-2000:]))
            sys.exit(1)
        rec["apply"] = {"at": time.strftime("%Y-%m-%dT%H:%M:%S"),
                        "exit": proc.returncode, "counts": counts,
                        "output_fingerprint": fingerprint}
        if proc.returncode == 3:
            set_status(state, "repair", "applied-with-refusals")
            print("repair applied with refusals (exit 3) - review the journal "
                  "and repair-list before continuing")
            if state.get("_state_dir"):
                save_state(state["_state_dir"], state)
            sys.exit(EXIT_PARTIAL)
        else:
            set_status(state, "repair", "applied")
        return
    # legacy fallback: media-repair without repair_batch.py
    rec["apply"] = {"at": time.strftime("%Y-%m-%dT%H:%M:%S"),
                    "output_fingerprint": input_fingerprint(stage_roots(state, "repair"),
                                                             include_takeout_trash(state)),
                    "counts": rec.get("scan", {}).get("counts", {})}
    set_status(state, "repair", "applied")
    print("repair recorded as reviewed (diagnose-only; files unchanged)")


# ------------------------------------------------- sibling-backed stages

def check_stage_opts(stage, opts):
    """Validate passthrough stage options against the allowlist/denylist."""
    allowed = ALLOWLIST[stage]
    i = 0
    while i < len(opts):
        opt = opts[i]
        if opt in DENYLIST:
            eprint("refusing denylisted option %s (never forwarded to a sibling)" % opt)
            sys.exit(EXIT_USAGE)
        if opt.startswith("--"):
            name = opt.split("=", 1)[0]
            if name in DENYLIST:
                eprint("refusing denylisted option %s (never forwarded to a sibling)" % opt)
                sys.exit(EXIT_USAGE)
            if name not in allowed:
                eprint("option %s is not allowed for stage %s (allowlist: %s)"
                      % (opt, stage, sorted(allowed) or "none"))
                sys.exit(EXIT_USAGE)
            if "=" not in opt and name in OPT_WITH_VALUE and name in allowed:
                i += 2
                continue
        i += 1


def fmt_min_age_convert(minutes):
    total_s = float(minutes) * 60.0
    if total_s >= 60 and total_s == int(total_s) and int(total_s) % 60 == 0:
        return "%dm" % int(total_s // 60)
    if total_s == int(total_s):
        return "%ds" % int(total_s)
    return "%.1fs" % total_s


SCAN_ONLY_OPTS = {
    "dedup": {"--exact-only", "--workers", "--jobs", "--cache", "--no-thumbs",
              "--exclude-list", "--no-pixel", "--ocr", "--no-social",
              "--social-action", "--social-labels", "--dedup-exact-action",
              "--incremental", "--since", "--state-file"},
    "organize": {"--accept-date-only", "--overrides", "--include-sensitive",
                 "--layout", "--video-local", "--exclude-list",
                 "--incremental", "--since", "--state-file"},
    "sensitive": {"--no-second-opinion", "--mock", "--exclude-list",
                  "--gpu-provider", "--hwaccel",
                  "--incremental", "--since", "--state-file"},
    "convert": {"--profile", "--ac3", "--deinterlace", "--recompress",
                "--preset", "--crf", "--min-saving", "--jobs", "--exclude-list",
                "--hwaccel",
                "--incremental", "--since", "--state-file"},
    "declutter": {"--cache", "--organize-journal",
                  "--declutter-action", "--declutter-labels"},
}
APPLY_ONLY_OPTS = {
    "dedup": {"--social-action", "--social-labels", "--dedup-exact-action",
              "--merge-metadata", "--keeper-overrides", "--keeper-override"},
    "organize": set(),
    "sensitive": {"--disposition", "--tiers"},
    "convert": {"--only", "--accept-growth", "--skip-growth-risk",
                "--gpu-jobs", "--hybrid-route"},
    "declutter": {"--declutter-action", "--declutter-labels"},
}
# Options valid on both the sibling scan and its dry-run/apply (#596: convert
# --jobs probes N files on scan and converts N items on dry-run/apply; #597:
# --hwaccel selects the encoder on scan and on dry-run/apply). Sensitive's
# --gpu-provider/--hwaccel stay scan-only (apply.py decodes nothing, #601).
BOTH_OPTS = {
    "convert": {"--jobs", "--hwaccel"},
}


def split_opts(stage, extra_opts):
    """Split passthrough options into (scan_opts, apply_opts)."""
    scan_o, apply_o = [], []
    apply_only = APPLY_ONLY_OPTS.get(stage, set())
    both = BOTH_OPTS.get(stage, set())
    i = 0
    while i < len(extra_opts):
        o = extra_opts[i]
        name = o.split("=", 1)[0] if o.startswith("--") else o
        takes_val = "=" not in o and name in OPT_WITH_VALUE and o.startswith("--")
        if name in apply_only:
            apply_o.append(o)
            if takes_val:
                i += 1
                if i < len(extra_opts):
                    apply_o.append(extra_opts[i])
        elif name in both:
            scan_o.append(o)
            apply_o.append(o)
            if takes_val:
                i += 1
                if i < len(extra_opts):
                    scan_o.append(extra_opts[i])
                    apply_o.append(extra_opts[i])
        else:
            scan_o.append(o)
            if takes_val:
                i += 1
                if i < len(extra_opts):
                    scan_o.append(extra_opts[i])
        i += 1
    return scan_o, apply_o


def _per_stage_state_file(given, stage):
    """Namespace one user --state-file per sibling stage.

    The shared pointer (shared/medialib.py load_scan_state) is single-tool:
    a file written with tool=dedup is ignored by tool=organize, so forwarding
    one path verbatim to every sibling stage means the pointer is never
    reused and each stage overwrites the other. Rewriting
    ``<given>`` to ``<stem>-<stage><ext>`` keeps the CLI compatible while
    giving every sibling its own pointer.
    """
    if not given:
        return given
    base, ext = os.path.splitext(given)
    if not ext:
        return "%s-%s.json" % (given, stage)
    return "%s-%s%s" % (base, stage, ext)


def _rewrite_state_file_opts(stage, extra_opts):
    """Copy extra_opts with --state-file namespaced per stage (see above)."""
    out = []
    i = 0
    while i < len(extra_opts):
        o = extra_opts[i]
        name = o.split("=", 1)[0] if o.startswith("--") else o
        if name == "--state-file":
            if "=" in o:
                _flag, val = o.split("=", 1)
                out.append("--state-file=%s" % _per_stage_state_file(val, stage))
            else:
                out.append(o)
                i += 1
                if i < len(extra_opts):
                    out.append(_per_stage_state_file(extra_opts[i], stage))
        else:
            out.append(o)
        i += 1
    return out


def repair_exclude_list(state):
    """(count, abspath) of repair-first rows, or (0, None) when none.

    Counts data rows (beyond the header) of plans/01-repair/repair-list.csv
    when the header carries a `path` column the sibling scanners accept as
    --exclude-list (G5/G6: dedup/organize/sensitive/convert scans). Since
    #569 repair-list.csv lists only broken verdicts; valid INCOMPATIBLE_CODEC
    files live in transcode-list.csv (convert handles them) and a legacy
    repair-list.csv row with OK/INCOMPATIBLE_CODEC is never counted here.
    The report surfaces the count + absolute path (never file contents) so
    the agent can re-scan with the list; absolute because sibling scans
    inherit the caller's cwd (consolidate never chdir's), so a state-relative
    path would resolve against the wrong directory. Nothing is forwarded
    silently (repair-first stays an explicit, recorded decision).
    """
    cand = os.path.abspath(os.path.join(plan_dir(state, "repair"),
                                        "repair-list.csv"))
    try:
        with open(cand, encoding="utf-8", newline="") as fh:
            rows = list(csv.reader(fh))
    except (OSError, ValueError):
        return 0, None
    if not rows:
        return 0, None
    header = [c.strip().strip("\"'").lower() for c in rows[0]]
    if "path" not in header:
        return 0, None
    diag = None
    try:
        skill_dir = find_skill("media-repair",
                               state.get("config", {}).get("skills_dirs", []))
        if skill_dir:
            diag = os.path.join(skill_dir, "scripts", "diagnose.py")
    except (OSError, ValueError, KeyError):
        diag = None
    _broken, transcode = _repair_verdict_classes(diag)
    vi = header.index("verdict") if "verdict" in header else None

    def counts_row(r):
        if not any(c.strip() for c in r):
            return False
        if vi is not None and vi < len(r):
            v = r[vi].strip().strip("\"'")
            if v == "OK" or v in transcode:
                return False
        return True

    n = sum(1 for r in rows[1:] if counts_row(r))
    return n, (cand if n else None)


def repair_decode_samples(state, limit=20):
    """First decoder lines per diagnosed file for the final report (no paths)."""
    p = os.path.join(plan_dir(state, "repair"), "diagnose.jsonl")
    out = []
    try:
        with open(p, encoding="utf-8", errors="backslashreplace") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    r = json.loads(line)
                except ValueError:
                    continue
                lines = r.get("decode_lines") or []
                v = r.get("verdict", "UNKNOWN")
                if not lines or v in ("SKIPPED", "ERROR"):
                    continue
                out.append({"verdict": v,
                            "class": "informational" if v == "OK" else "real",
                            "lines": [str(x)[:300] for x in lines[:3]]})
                if len(out) >= limit:
                    break
    except (OSError, ValueError):
        return []
    return out


def sibling_scan_argv(state, stage, extra_opts):
    """Build the sibling scan argv for a stage (section 5.4 adapter)."""
    cfg = state["config"]
    skill = STAGE_SKILL[stage]
    py = pick_python(state, skill)
    pdir = plan_dir(state, stage)
    os.makedirs(pdir, exist_ok=True)
    min_age = float(cfg.get("min_age_minutes", 10))
    refs = [os.path.abspath(r) for r in cfg.get("references", [])]
    if stage == "dedup" and cfg.get("dest_existed"):
        dest = os.path.abspath(cfg["dest"])
        if dest not in refs:
            refs.append(dest)
    tz = cfg.get("tz") or "local"
    if stage == "dedup":
        scan = sibling_script(state, skill, "scan.py")
        argv = [py, "-I", scan] + stage_roots(state, stage) + ["--out", pdir]
        for r in refs:
            argv += ["--reference", r]
        argv += ["--min-age", "%g" % min_age]
    elif stage == "organize":
        scan = sibling_script(state, skill, "scan.py")
        argv = [py, "-I", scan] + stage_roots(state, stage) + \
            ["--dest", os.path.abspath(cfg["dest"]), "--out", pdir,
             "--tz", tz, "--min-age", "%d" % int(min_age)]
    elif stage == "sensitive":
        scan = sibling_script(state, skill, "scan.py")
        argv = [py, "-I", scan] + stage_roots(state, stage) + \
            ["--out", pdir, "--min-age", "%g" % min_age, "--tz=" + tz]
    elif stage == "convert":
        scan = sibling_script(state, skill, "scan.py")
        argv = [py, "-I", scan] + stage_roots(state, stage) + \
            ["--out", pdir, "--min-age", fmt_min_age_convert(min_age),
             "--backup-dir", convert_backup_dir(state)]
        for r in refs:
            argv += ["--reference", r]
    elif stage == "declutter":
        scan = sibling_script(state, skill, "declutter_scan.py")
        argv = [py, "-I", scan] + stage_roots(state, stage) + \
            ["--out", pdir, "--min-age", "%g" % min_age]
    else:
        raise AssertionError(stage)
    if stage == "dedup":
        # The dedup scan never sees the social-stamp/consolidate flags: they
        # belong to the social sub-step (do_scan_social) or consolidate itself.
        extra_opts = _strip_opts(list(extra_opts),
                                 {"--no-pixel", "--ocr", "--no-social",
                                  "--social-action", "--social-labels",
                                  "--dedup-exact-action"})
    if include_takeout_trash(state):
        argv.append("--include-takeout-trash")
    return argv + _rewrite_state_file_opts(stage, list(extra_opts))


def sibling_plan_file(state, stage):
    pdir = plan_dir(state, stage)
    if stage == "convert":
        for name in ("plan.json",):
            cand = os.path.join(pdir, name)
            if os.path.isfile(cand):
                return cand
        return os.path.join(pdir, "plan.json")
    return os.path.join(pdir, "plan.json")


def _plan_takeout_trash(plan_path):
    """The sibling scan's takeout_trash record (counts-only when present)."""
    try:
        with open(plan_path, encoding="utf-8") as fh:
            plan = json.load(fh)
    except (OSError, ValueError):
        return None
    tt = plan.get("takeout_trash") if isinstance(plan, dict) else None
    if isinstance(tt, dict) and tt.get("folders"):
        return tt
    return None


# ----------------------------------------------------------------- #593 min-age visibility
def _intact_written_file(path, sha):
    """True when `path` is a regular file still matching its journal SHA-256."""
    if not isinstance(path, str) or not path:
        return False
    try:
        if not os.path.isfile(path) or os.path.islink(path):
            return False
        return (not sha) or sha256_file(path) == sha
    except OSError:
        return False


def pipeline_written_paths(state):
    """Paths written by earlier pipeline stages that are safe to exempt from
    organize's --min-age (#593): live repair `*_fixed.*` outputs and live dedup
    `--merge-metadata` XMP sidecars, only while still byte-identical to the
    journal record. A file edited by hand after the journal is not exempt."""
    if "_state_dir" not in state:
        return []
    out = set()
    live = {}
    for r in _journal_records(undo_journal_path(state, "repair")):
        if r.get("op") == "repair" and r.get("status") == "created" and r.get("output"):
            live[r["output"]] = r
        elif r.get("op") == "undo" and r.get("status") == "undone" and r.get("output"):
            live.pop(r["output"], None)
    for path, rec in live.items():
        if _intact_written_file(path, rec.get("output_sha256")):
            out.add(os.path.abspath(path))
    merges = {}
    for r in _journal_records(undo_journal_path(state, "dedup")):
        action = r.get("action")
        if action == "xmp-merge" and r.get("keeper"):
            merges[r["keeper"]] = r
        elif action == "undo" and r.get("merge"):
            merges.pop(r["merge"], None)
    for _keeper, rec in merges.items():
        xmp = rec.get("xmp")
        if _intact_written_file(xmp, rec.get("sha_after")):
            out.add(os.path.abspath(xmp))
    return sorted(out)


def _parse_iso_dt(value):
    try:
        got = dt.datetime.fromisoformat(value)
    except (TypeError, ValueError, OverflowError):
        return None
    if got.tzinfo is None:
        got = got.astimezone()
    return got


def organize_recent_skipped(state, now=None):
    """Counts + wait time of organize files held back by --min-age (#593).

    Reads plans/03-organize/plan.json skipped_recent (paths stay in the plan
    folder; consolidate only surfaces counts/time). Returns None when empty or
    when an older media-organize did not record the field.
    """
    try:
        with open(sibling_plan_file(state, "organize"), encoding="utf-8") as fh:
            plan = json.load(fh)
    except (OSError, ValueError):
        return None
    entries = plan.get("skipped_recent") if isinstance(plan, dict) else None
    if not isinstance(entries, list) or not entries:
        return None
    waits = []
    for e in entries:
        if isinstance(e, dict) and e.get("wait_until"):
            got = _parse_iso_dt(e["wait_until"])
            if got is not None:
                waits.append((got, e["wait_until"]))
    latest = max(waits, key=lambda x: x[0]) if waits else None
    now_dt = now or dt.datetime.now().astimezone()
    if now_dt.tzinfo is None:
        now_dt = now_dt.astimezone()
    wait_seconds = None
    if latest is not None:
        wait_seconds = max(0, int((latest[0] - now_dt).total_seconds()))
    return {"count": len(entries), "min_age": plan.get("min_age"),
            "wait_until": latest[1] if latest else None,
            "wait_seconds": wait_seconds,
            "file": os.path.join("plans", PLAN_SUBDIR["organize"],
                                 "skipped_recent.txt")}


def _recent_record(info):
    return {k: info.get(k) for k in ("count", "min_age", "wait_until", "file")
            if info.get(k) is not None}


def format_recent_skipped_warning(info):
    """Human WARNING line for scan/dry-run stdout (counts + wait time only)."""
    if not info:
        return None
    left = info.get("wait_seconds")
    if left is None:
        wait_txt = ""
    elif left <= 0:
        wait_txt = " (window elapsed - re-run scan to include them)"
    else:
        secs = int(left + 0.999)
        wait_txt = " (%s left)" % ("%d s" % secs if secs < 60
                                   else "%d min" % ((secs + 59) // 60))
    min_age = info.get("min_age")
    age = ("modified less than %g min ago" % float(min_age)
           if isinstance(min_age, (int, float)) else "modified recently")
    return ("WARNING: organize skipped %d file(s) as still changing (%s) - "
            "wait until %s%s and re-run scan; see %s"
            % (info.get("count", 0), age,
               info.get("wait_until") or "the min-age window", wait_txt,
               info.get("file") or "skipped_recent.txt"))


# ----------------------------------------------------------------- social-stamp sub-step (dedup stage, issue #290)

# Sibling-bound, never forwarded to the dedup scan itself (scan.py rejects
# unknown options): --no-social is consumed by consolidate, --no-pixel/--ocr
# belong to social_scan.py only. --jobs/--cache are shared: the dedup scan and
# its social sub-step both accept them (same output for any N; cache reused).
SOCIAL_SCAN_OPTS = {"--exclude-list", "--no-pixel", "--ocr", "--jobs", "--cache"}


def _strip_opts(opts, drop):
    """Copy opts minus every flag in drop (plus its value, if it takes one)."""
    out = []
    i = 0
    while i < len(opts):
        o = opts[i]
        name = o.split("=", 1)[0] if o.startswith("--") else o
        if name in drop:
            if "=" not in o and name in OPT_WITH_VALUE:
                i += 1
            i += 1
            continue
        out.append(o)
        i += 1
    return out


def social_supported(state):
    """True when the resolved media-dedup ships the social-stamp scripts."""
    return bool(sibling_caps(state, "media-dedup").get("social"))


def social_plan_file(state):
    return os.path.join(plan_dir(state, "dedup"), SOCIAL_SUBDIR, SOCIAL_PLAN)


def social_subdir(state):
    return os.path.join(plan_dir(state, "dedup"), SOCIAL_SUBDIR)


def social_journal_file(state):
    return os.path.join(social_subdir(state), SOCIAL_JOURNAL)


def social_plan_counts(state):
    """(confirmed, likely) from the social plan; (0, 0) when unreadable."""
    try:
        with open(social_plan_file(state), encoding="utf-8") as fh:
            plan = json.load(fh)
    except (OSError, ValueError):
        return 0, 0
    files = plan.get("files")
    if not isinstance(files, list):
        return 0, 0
    tiers = [f.get("tier") for f in files if isinstance(f, dict)]
    return tiers.count("confirmed"), tiers.count("likely")


def check_social_plan(state):
    """Refuse a malformed social plan (same shape social_apply.py requires)."""
    try:
        with open(social_plan_file(state), encoding="utf-8") as fh:
            plan = json.load(fh)
    except (OSError, ValueError) as exc:
        eprint("cannot read social-stamp plan %s: %s" % (social_plan_file(state), exc))
        return False
    if not isinstance(plan, dict) or plan.get("version") != 1 or "files" not in plan:
        eprint("incompatible social-stamp plan (need version 1 with files): "
               "update media-dedup")
        return False
    return True


def sibling_social_scan_argv(state, scan_opts):
    """Argv for the social scan: cfg roots/refs/min-age + social-only extras."""
    skill = STAGE_SKILL["dedup"]
    py = pick_python(state, skill)
    sdir = social_subdir(state)
    os.makedirs(sdir, exist_ok=True)
    min_age = float(state["config"].get("min_age_minutes", 10))
    scan = sibling_script(state, skill, "social_scan.py")
    argv = [py, "-I", scan] + stage_roots(state, "dedup") + \
        ["--out", sdir, "--min-age", "%g" % min_age]
    for r in [os.path.abspath(x) for x in state["config"].get("references", [])]:
        argv += ["--reference", r]
    if state["config"].get("dest_existed"):
        dest = os.path.abspath(state["config"]["dest"])
        if dest not in [os.path.abspath(x) for x in state["config"].get("references", [])]:
            argv += ["--reference", dest]
    for o in _strip_opts(list(scan_opts), set(ALLOWLIST["dedup"]) - SOCIAL_SCAN_OPTS):
        argv.append(o)
    if include_takeout_trash(state):
        argv.append("--include-takeout-trash")
    return argv


def sibling_social_dryrun_argv(state, action=None, labels=None, plan_path=None):
    """Argv for the social apply dry-run (confirmed rows by default).

    With `labels` (the reviewed path,label CSV) it passes `--only FILE` so the
    sibling selects only approve rows, including reviewed `likely` rows.
    `plan_path` is the original social plan, or the #591 filtered copy when
    some selected rows are already handled by the dedup sub-step.
    The journal defaults to journal.jsonl next to the plan (inside
    plans/02-dedup/social/), so it never touches the dedup sibling's files.
    """
    skill = STAGE_SKILL["dedup"]
    py = pick_python(state, skill)
    argv = [py, "-I", sibling_script(state, skill, "social_apply.py"),
            plan_path or social_plan_file(state), "--action", action or "skip"]
    if labels:
        argv += ["--only", os.path.abspath(labels)]
    for r in [os.path.abspath(x) for x in state["config"].get("references", [])]:
        argv += ["--reference", r]
    if state["config"].get("dest_existed"):
        dest = os.path.abspath(state["config"]["dest"])
        if dest not in [os.path.abspath(x) for x in state["config"].get("references", [])]:
            argv += ["--reference", dest]
    return argv


def _take_stage_opt(opts, name):
    """Remove option `name` (with its value) from opts; return (value, rest)."""
    out, val, i = [], None, 0
    opts = list(opts)
    while i < len(opts):
        o = opts[i]
        if o == name:
            if i + 1 >= len(opts):
                eprint("%s needs a value" % name)
                sys.exit(EXIT_USAGE)
            val = opts[i + 1]
            i += 2
            continue
        if o.startswith(name + "="):
            val = o.split("=", 1)[1]
            i += 1
            continue
        out.append(o)
        i += 1
    if val is not None and val not in ("delete", "quarantine", "skip"):
        eprint("%s accepts delete|quarantine|skip (got %r)" % (name, val))
        sys.exit(EXIT_USAGE)
    return val, out


def _take_labels_opt(opts):
    """Remove `--social-labels FILE` (or =FILE) from opts; return (value, rest)."""
    out, val, i = [], None, 0
    opts = list(opts)
    while i < len(opts):
        o = opts[i]
        if o == "--social-labels":
            if i + 1 >= len(opts):
                eprint("--social-labels needs a CSV file")
                sys.exit(EXIT_USAGE)
            val = opts[i + 1]
            i += 2
            continue
        if o.startswith("--social-labels="):
            val = o.split("=", 1)[1]
            i += 1
            continue
        out.append(o)
        i += 1
    return val, out


def validate_social_labels(path):
    """Absolute labels CSV path; requires the review_ui `path,label` header."""
    labels = os.path.abspath(path)
    if not os.path.isfile(labels):
        eprint("--social-labels: file not found: %s" % path)
        sys.exit(EXIT_USAGE)
    try:
        with open(labels, newline="", encoding="utf-8") as fh:
            rows = list(csv.reader(fh))
    except (OSError, ValueError) as exc:
        eprint("--social-labels: cannot read %s: %s" % (path, exc))
        sys.exit(EXIT_USAGE)
    header = [h.strip().lower() for h in rows[0]] if rows else []
    if "path" not in header or "label" not in header:
        eprint("--social-labels: the CSV needs `path` and `label` columns "
               "(the review_ui labels.csv format): %s" % path)
        sys.exit(EXIT_USAGE)
    return labels


def social_labels_approved_counts(state, labels):
    """(confirmed, likely) approved rows matching the social plan (counts only)."""
    try:
        with open(social_plan_file(state), encoding="utf-8") as fh:
            plan = json.load(fh)
    except (OSError, ValueError):
        return 0, 0
    tiers = {}
    for f in plan.get("files") or []:
        if isinstance(f, dict) and isinstance(f.get("path"), str):
            tiers[f["path"]] = f.get("tier")
    approved = []
    try:
        with open(labels, newline="", encoding="utf-8") as fh:
            rows = list(csv.reader(fh))
    except (OSError, ValueError):
        return 0, 0
    if rows:
        header = [h.strip().lower() for h in rows[0]]
        if "path" in header and "label" in header:
            pi, li = header.index("path"), header.index("label")
            for r in rows[1:]:
                if len(r) > max(pi, li) and r[li].strip().lower() == "approve":
                    approved.append(r[pi])
    return (sum(1 for p in approved if tiers.get(p) == "confirmed"),
            sum(1 for p in approved if tiers.get(p) == "likely"))


def validate_declutter_labels(path):
    """Absolute labels CSV path; requires the review_ui `path,label` header."""
    labels = os.path.abspath(path)
    if not os.path.isfile(labels):
        eprint("--declutter-labels: file not found: %s" % path)
        sys.exit(EXIT_USAGE)
    try:
        with open(labels, newline="", encoding="utf-8") as fh:
            rows = list(csv.reader(fh))
    except (OSError, ValueError) as exc:
        eprint("--declutter-labels: cannot read %s: %s" % (path, exc))
        sys.exit(EXIT_USAGE)
    header = [h.strip().lower() for h in rows[0]] if rows else []
    if "path" not in header or "label" not in header:
        eprint("--declutter-labels: the CSV needs `path` and `label` columns "
               "(the review_ui labels.csv format): %s" % path)
        sys.exit(EXIT_USAGE)
    return labels


def _take_declutter_labels_opt(opts):
    """Remove `--declutter-labels FILE` (or =FILE) from opts; return (value, rest)."""
    out, val, i = [], None, 0
    opts = list(opts)
    while i < len(opts):
        o = opts[i]
        if o == "--declutter-labels":
            if i + 1 >= len(opts):
                eprint("--declutter-labels needs a CSV file")
                sys.exit(EXIT_USAGE)
            val = opts[i + 1]
            i += 2
            continue
        if o.startswith("--declutter-labels="):
            val = o.split("=", 1)[1]
            i += 1
            continue
        out.append(o)
        i += 1
    return val, out


def declutter_selected_counts(state, labels):
    """(junk, keep) labelled rows matching the declutter plan (counts only)."""
    try:
        with open(sibling_plan_file(state, "declutter"), encoding="utf-8") as fh:
            plan = json.load(fh)
    except (OSError, ValueError):
        return 0, 0
    def _pkey(p):
        try:
            return os.path.normcase(os.path.realpath(os.path.abspath(p)))
        except (OSError, ValueError):
            return os.path.normcase(os.path.abspath(p))
    paths = {_pkey(r.get("path")) for r in plan.get("rows") or []
             if isinstance(r, dict) and isinstance(r.get("path"), str)}
    junk = keep = 0
    try:
        with open(labels, newline="", encoding="utf-8") as fh:
            rows = list(csv.reader(fh))
    except (OSError, ValueError):
        return 0, 0
    if rows:
        header = [h.strip().lower() for h in rows[0]]
        if "path" in header and "label" in header:
            pi, li = header.index("path"), header.index("label")
            for r in rows[1:]:
                if len(r) <= max(pi, li) or _pkey(r[pi]) not in paths:
                    continue
                lab = r[li].strip().lower()
                if lab == "junk":
                    junk += 1
                elif lab == "keep":
                    keep += 1
    return junk, keep


def sibling_declutter_dryrun_argv(state, action, labels=None, plan_path=None):
    """Argv for the declutter apply dry-run (only owner-approved junk rows)."""
    skill = STAGE_SKILL["declutter"]
    py = pick_python(state, skill)
    argv = [py, "-I", sibling_script(state, skill, "apply.py"),
            plan_path or sibling_plan_file(state, "declutter"),
            "--action", action or "quarantine"]
    if labels:
        argv += ["--only", os.path.abspath(labels)]
    for r in [os.path.abspath(x) for x in state["config"].get("references", [])]:
        argv += ["--reference", r]
    return argv


def sibling_declutter_apply_argv(state, plan_path=None):
    """Argv for the declutter apply (same recorded action/labels/token)."""
    rec = state["stages"].get("declutter", {})
    dry = rec.get("dry_run") or {}
    info = dry.get("declutter") if isinstance(dry.get("declutter"), dict) else {}
    action = info.get("action") or "quarantine"
    labels = info.get("labels")
    argv = sibling_declutter_dryrun_argv(state, action, labels, plan_path) + ["--apply"]
    if info.get("token"):
        argv += ["--confirm", info["token"]]
    return argv


def _opt_value(opts, name):
    """Value of option `name` in opts (or None)."""
    for i, o in enumerate(opts or []):
        if o == name and i + 1 < len(opts or []):
            return opts[i + 1]
        if o.startswith(name + "="):
            return o.split("=", 1)[1]
    return None


def sibling_social_apply_argv(state, plan_path=None, labels_path=None):
    """Argv for the social apply (confirmed rows by default, or --only labels).

    Without labels it passes --allow-unreviewed: the consolidate dry-run prints
    the confirmed selection (and SKILL requires showing that list to the user),
    so the explicit yes to the confirm token IS the review; `likely` rows never
    move (select() without --only picks confirmed rows only).  With labels the
    sibling gets `--only labels.csv --action quarantine`: only approve rows
    move, likely rows are never deleted, and the labels file is bound by the
    consolidate token.  For `delete` the child's own token from the dry-run is
    forwarded too.  #591: `plan_path`/`labels_path` may point to the filtered
    effective copies when selected rows were already handled by dedup.
    """
    rec = state["stages"].get("dedup", {})
    dry = rec.get("dry_run") or {}
    social = dry.get("social") if isinstance(dry.get("social"), dict) else {}
    action = social.get("action") or "skip"
    labels = labels_path if labels_path is not None else social.get("labels")
    if labels:
        if action != "quarantine":
            eprint("dedup apply: --social-labels only quarantines approved rows "
                   "(likely rows are never deleted); refusing action %r" % action)
            sys.exit(EXIT_USAGE)
        return sibling_social_dryrun_argv(state, "quarantine", labels, plan_path) + ["--apply"]
    argv = sibling_social_dryrun_argv(state, action, None, plan_path) + ["--apply", "--allow-unreviewed"]
    if action == "delete" and social.get("token"):
        argv += ["--confirm", social["token"]]
    return argv


def _load_json_file(path):
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return None


def _dedup_plan_info(state):
    """(groups, manifest) from the dedup scan plan; empty when unreadable."""
    plan = _load_json_file(sibling_plan_file(state, "dedup"))
    if not isinstance(plan, dict):
        return [], {}
    groups = plan.get("groups") if isinstance(plan.get("groups"), list) else []
    manifest = plan.get("manifest") if isinstance(plan.get("manifest"), dict) else {}
    return groups, manifest


def _dedup_related_counts(state):
    """Related pair counts from the dedup plan (#587): total/actionable/series.

    Actionable excludes burst/retake pairs (`separate shots ...`), which are
    expected different photos. Mirrors media-dedup's stable category mapping.
    """
    plan = _load_json_file(sibling_plan_file(state, "dedup"))
    if not isinstance(plan, dict):
        return {"total_pairs": 0, "actionable_pairs": 0, "burst_pairs": 0, "series": 0}
    rel = plan.get("related") if isinstance(plan.get("related"), list) else []
    total = burst = 0
    series = set()
    for r in rel:
        if not isinstance(r, dict):
            continue
        why = r.get("why") or ""
        n = 1
        if "pair_count" in r:
            try:
                n = max(1, int(r["pair_count"]))
            except (TypeError, ValueError):
                n = 1
        elif "members_a" in r or "members_b" in r:
            ma = r.get("members_a") or [r.get("a")]
            mb = r.get("members_b") or [r.get("b")]
            n = max(1, len(ma) * len(mb))
        total += n
        if why.startswith("separate shots"):
            burst += n
        if r.get("series"):
            series.add(r["series"])
    return {"total_pairs": total, "actionable_pairs": total - burst,
            "burst_pairs": burst, "series": len(series)}


def _dedup_related_line(counts):
    """One-line dedup related summary quoting the actionable count (#587)."""
    return ("dedup related: %d pair(s) total, %d actionable (excludes "
            "bursts/retakes), %d series"
            % (counts["total_pairs"], counts["actionable_pairs"], counts["series"]))


def _dedup_losers(state, exact_action="quarantine"):
    """Media paths the dedup plan marks as losers to move/delete."""
    groups, _manifest = _dedup_plan_info(state)
    out = set()
    for g in groups:
        if not isinstance(g, dict):
            continue
        tier = g.get("tier")
        if tier not in ("exact", "same"):
            continue
        if tier == "exact" and exact_action == "skip":
            continue
        for m in g.get("members") or []:
            if not isinstance(m, dict):
                continue
            if m.get("keep") or m.get("keeper") or m.get("reference"):
                continue
            p = m.get("path")
            if isinstance(p, str):
                out.add(p)
    return out


def _split_quarantine_src(rest, manifest):
    """Source path of a dedup `[dry-run] quarantine` line (handles ' -> ' in names)."""
    keys = set(manifest) if manifest else set()
    positions, start = [], 0
    while True:
        i = rest.find(" -> ", start)
        if i < 0:
            break
        positions.append(i)
        start = i + 4
    for i in positions:
        src = rest[:i]
        if src in keys:
            return src
    return rest[:positions[0]] if positions else None


def _dedup_dryrun_handled(state, stdout, exact_action="quarantine", rc=None):
    """Media paths dedup dry-run says it will move/delete (#591 overlap).

    Parsing the sibling dry-run output respects groups it refused (their
    paths never appear as planned moves); a sibling that prints no move
    lines and no REFUSED marker falls back to the plan losers so simple
    stubs still work. With --dedup-exact-action delete the dry-run stops at
    the delete confirmation token (rc 2) before listing same-group moves, so
    every plan loser is planned to leave (deleted or quarantined) once the
    confirm token is passed on apply.
    """
    if exact_action == "delete" and rc == 2:
        return _dedup_losers(state, "delete")
    _groups, manifest = _dedup_plan_info(state)
    moved = set()
    saw_move = False
    q_prefix = "[dry-run] quarantine (media) "
    d_prefix = "  [delete] "
    for raw in (stdout or "").splitlines():
        line = raw.rstrip("\r")
        if line.startswith(q_prefix):
            src = _split_quarantine_src(line[len(q_prefix):], manifest)
            if src:
                moved.add(src)
                saw_move = True
        elif line.startswith(d_prefix):
            m = re.match(r"^(.*?) \(\d+(?:\.\d+)? MiB\)  keeper: ",
                         line[len(d_prefix):])
            if m:
                moved.add(m.group(1))
                saw_move = True
    if saw_move:
        return moved
    if "REFUSED" in (stdout or ""):
        return set()
    return _dedup_losers(state, exact_action)


def _dedup_apply_handled(state):
    """Media paths dedup has moved/deleted (#591 overlap at apply time).

    Reads the live dedup journal records; also trusts a missing origin whose
    expected `_duplicados/` copy exists with the plan's SHA-256 (crashed run
    or a stub that moves without journaling the source path).
    """
    pdir = plan_dir(state, "dedup")
    journal = os.path.join(pdir, "journal.jsonl")
    live = {}
    deleted = set()
    for r in _journal_records(journal):
        action = r.get("action")
        if action == "apply" and r.get("dst"):
            live[r["dst"]] = r
        elif action == "undo" and r.get("dst"):
            live.pop(r["dst"], None)
        if action == "delete" and r.get("src"):
            if r.get("status") in ("deleted", "deleting"):
                deleted.add(r["src"])
        elif action == "undo" and r.get("src") in deleted:
            deleted.discard(r["src"])
    handled = set(deleted)
    for r in live.values():
        src = r.get("src")
        if isinstance(src, str):
            handled.add(src)
    plan = _load_json_file(sibling_plan_file(state, "dedup"))
    groups = plan.get("groups") if isinstance(plan, dict) and isinstance(plan.get("groups"), list) else []
    manifest = plan.get("manifest") if isinstance(plan, dict) and isinstance(plan.get("manifest"), dict) else {}
    roots = plan.get("roots") if isinstance(plan, dict) and isinstance(plan.get("roots"), list) else []
    for g in groups:
        if not isinstance(g, dict) or g.get("tier") not in ("exact", "same"):
            continue
        for m in g.get("members") or []:
            if not isinstance(m, dict):
                continue
            if m.get("keep") or m.get("keeper") or m.get("reference"):
                continue
            p = m.get("path")
            if not isinstance(p, str) or os.path.lexists(p):
                continue
            root = m.get("root")
            if not isinstance(root, str):
                root = next((r for r in roots if isinstance(r, str) and _path_inside(p, r)), None)
            if not root:
                continue
            try:
                rel = os.path.relpath(p, root)
            except ValueError:
                continue
            if rel == ".." or rel.startswith(".." + os.sep):
                continue
            expected = os.path.join(root, "_duplicados", rel)
            if not os.path.isfile(expected):
                continue
            meta = manifest.get(p)
            digest = meta.get("sha256") if isinstance(meta, dict) else None
            if digest and sha256_file(expected) != digest:
                continue
            handled.add(p)
    return handled


def _social_plan_data(state):
    plan = _load_json_file(social_plan_file(state))
    if not isinstance(plan, dict) or not isinstance(plan.get("files"), list):
        return None
    return plan


def _labels_approve_paths(labels):
    """Paths with label==approve in a review_ui labels CSV."""
    out = []
    try:
        with open(labels, newline="", encoding="utf-8") as fh:
            rows = list(csv.reader(fh))
    except (OSError, ValueError):
        return out
    if not rows:
        return out
    header = [h.strip().lower() for h in rows[0]]
    if "path" not in header or "label" not in header:
        return out
    pi, li = header.index("path"), header.index("label")
    for r in rows[1:]:
        if r and len(r) > max(pi, li) and r[li].strip().lower() == "approve":
            out.append(r[pi])
    return out


def social_selected_paths(state, action, labels):
    """Plan paths social_apply selects for action/labels (same rules as select())."""
    plan = _social_plan_data(state)
    if plan is None or action == "skip":
        return []
    files = [f for f in plan["files"]
             if isinstance(f, dict) and isinstance(f.get("path"), str)]
    by_path = {f["path"]: f for f in files}
    if action == "delete":
        if labels:
            wanted = [by_path[p] for p in _labels_approve_paths(labels) if p in by_path]
        else:
            wanted = [f for f in files if f.get("tier") == "confirmed"]
        return [f["path"] for f in wanted
                if f.get("tier") == "confirmed"
                and str(f.get("platform") or "").lower() in ("tiktok", "kwai")]
    if action != "quarantine":
        return []
    if labels:
        return [p for p in _labels_approve_paths(labels) if p in by_path]
    return [f["path"] for f in files if f.get("tier") == "confirmed"]


def _write_filtered_labels(src, dst, overlap_keys, overlap_raw):
    with open(src, newline="", encoding="utf-8") as fh:
        rows = list(csv.reader(fh))
    if not rows:
        with open(dst, "w", encoding="utf-8"):
            pass
        return
    header = [h.strip().lower() for h in rows[0]]
    pi = header.index("path") if "path" in header else None
    out = [rows[0]]
    for r in rows[1:]:
        if pi is not None and r and len(r) > pi:
            if r[pi] in overlap_raw or _norm_path_key(r[pi]) in overlap_keys:
                continue
        out.append(r)
    with open(dst, "w", newline="", encoding="utf-8") as fh:
        csv.writer(fh).writerows(out)


def prepare_social_effective(state, action, labels, handled):
    """Filter dedup-handled rows out of the social child's plan/labels (#591).

    Returns (plan_path, labels_path, overlap_paths, selected_paths). When no
    selected row is handled by dedup the original files are used unchanged;
    otherwise a filtered copy lives next to the social journal (same dir, so
    social_apply still writes its journal/mapping beside social_plan.json).
    """
    plan_path = social_plan_file(state)
    plan = _social_plan_data(state)
    selected = social_selected_paths(state, action, labels) if plan is not None else []
    handled_keys = {_norm_path_key(p) for p in handled if isinstance(p, str)}
    overlap, seen = [], set()
    for p in selected:
        k = _norm_path_key(p)
        if k in handled_keys and k not in seen:
            overlap.append(p)
            seen.add(k)
    if not overlap or plan is None:
        return plan_path, labels, overlap, selected
    eff = dict(plan)
    eff["files"] = [f for f in plan["files"]
                    if not (isinstance(f, dict) and isinstance(f.get("path"), str)
                            and _norm_path_key(f["path"]) in seen)]
    eff_plan = os.path.join(social_subdir(state), SOCIAL_EFFECTIVE_PLAN)
    atomic_write_json(eff_plan, eff)
    eff_labels = labels
    if labels:
        eff_labels = os.path.join(social_subdir(state), SOCIAL_EFFECTIVE_LABELS)
        _write_filtered_labels(labels, eff_labels, seen, set(overlap))
    return eff_plan, eff_labels, overlap, selected


def social_group_warnings(state, selected, handled):
    """(all_stamped, no_copy) duplicate-group keeper lists (#591 warning).

    all_stamped: every copy of the group is a selected social row.
    no_copy: every copy leaves the active library (selected social rows plus
    dedup losers); the keeper being stamped is enough to leave no copy.
    """
    groups, _manifest = _dedup_plan_info(state)
    sel = {_norm_path_key(p) for p in selected if isinstance(p, str)}
    hnd = {_norm_path_key(p) for p in handled if isinstance(p, str)}
    all_stamped, no_copy = [], []
    for g in groups:
        if not isinstance(g, dict) or g.get("tier") not in ("exact", "same"):
            continue
        members = [m.get("path") for m in (g.get("members") or [])
                   if isinstance(m, dict) and isinstance(m.get("path"), str)]
        if not members:
            continue
        keys = [_norm_path_key(p) for p in members]
        keeper = g.get("keeper") or members[0]
        if all(k in sel for k in keys):
            all_stamped.append(keeper)
        if all(k in sel or k in hnd for k in keys):
            no_copy.append(keeper)
    return all_stamped, no_copy


def format_social_no_copy_warning(no_copy, all_stamped=0):
    msg = ("WARNING: %d duplicate group(s) would leave no copy in the library "
           "(stamped copies quarantined and duplicates moved by dedup)" % no_copy)
    if all_stamped:
        msg += " (%d with every copy stamped)" % all_stamped
    return msg + "\n"


def _social_summary_counts(stdout):
    """(quarantined, refused) from the social_apply summary line, or None."""
    for line in reversed((stdout or "").splitlines()):
        m = re.match(r"^(?:would quarantine|done): (\d+) file\(s\) quarantined, (\d+) refused$",
                     line.strip())
        if m:
            return int(m.group(1)), int(m.group(2))
    return None


def do_scan_social(state, scan_opts):
    """Run the social scan inside the dedup stage; returns the status record.

    (confirmed, likely) counts come from the validated plan. An explicit
    --no-social disables the sub-step; a sibling without the scripts is
    reported as unsupported (old media-dedup); any other failure fails the
    stage (explicit, never a silent skip: --no-social is the escape hatch).
    A disabled/unsupported sub-step removes a stale social subdir left by an
    earlier scan, so dry-run/apply/undo never act on a plan the user opted
    out of. The sub-step has its own progress (social_scan stderr) and its
    own elapsed time shown/recorded, so a long wait is explained (#541).
    """
    if "--no-social" in scan_opts or not social_supported(state):
        try:
            shutil.rmtree(social_subdir(state))
        except OSError:
            pass
        if "--no-social" in scan_opts:
            return {"status": "disabled", "reason": "--no-social"}
        return {"status": "unsupported",
                "reason": "media-dedup without social_scan.py (update media-dedup)"}
    print("dedup social-stamp sub-step: scanning (own step, own time) ...", flush=True)
    t0 = time.time()
    proc = run_sibling(state, "dedup", sibling_social_scan_argv(state, scan_opts))
    elapsed = round(time.time() - t0, 1)
    if proc.returncode != 0:
        eprint("dedup social-stamp scan failed:\\n%s" % ((proc.stderr or "")[-2000:]))
        set_status(state, "dedup", "failed")
        save_state(state["_state_dir"], state)
        sys.exit(1)
    if not check_social_plan(state):
        set_status(state, "dedup", "failed")
        save_state(state["_state_dir"], state)
        sys.exit(1)
    confirmed, likely = social_plan_counts(state)
    print("dedup social-stamp scanned: %s (%d confirmed, %d likely) in %.1fs"
          % (social_plan_file(state), confirmed, likely, elapsed))
    return {"status": "ran", "confirmed": confirmed, "likely": likely,
            "seconds": elapsed,
            "plan": os.path.join("plans", PLAN_SUBDIR["dedup"], SOCIAL_SUBDIR, SOCIAL_PLAN)}


def do_scan_sibling(state, stage, extra_opts):
    cfg = state["config"]
    check_stage_opts(stage, extra_opts)
    if stage == "convert":
        # #597/#598: apply-only options are never forwarded to the scan;
        # refuse them explicitly instead of silently dropping them.
        for bad in ("--accept-growth", "--skip-growth-risk", "--gpu-jobs", "--hybrid-route"):
            if bad in extra_opts or any(o.startswith(bad + "=") for o in extra_opts):
                eprint("%s is only supported on `dry-run convert` (apply option)" % bad)
                sys.exit(EXIT_USAGE)
    if stage == "dedup" and _opt_value(extra_opts, "--social-labels") is not None:
        eprint("--social-labels is only supported on `dry-run dedup` (it binds "
               "the reviewed labels to the confirm token)")
        sys.exit(EXIT_USAGE)
    if stage == "declutter":
        for bad in ("--declutter-labels", "--declutter-action"):
            if bad in extra_opts or any(o.startswith(bad + "=") for o in extra_opts):
                eprint("%s is only supported on `dry-run declutter` (it binds "
                       "the reviewed labels/action to the confirm token)" % bad)
                sys.exit(EXIT_USAGE)
    roots = stage_roots(state, stage)
    if not roots or not any(os.path.exists(r) for r in roots):
        if stage == "convert":
            eprint("convert: no YYYY/ folders under DEST yet (organize produced nothing "
                   "to convert) - pass --include-revisar at scan time to include DEST/_revisar/, "
                   "or skip convert")
        else:
            eprint("%s: input roots do not exist yet %s (run the previous stage first)"
                  % (stage, roots))
        sys.exit(EXIT_USAGE)
    if stage == "convert" and not roots:
        eprint("convert: nothing to scan")
        sys.exit(EXIT_USAGE)
    opts, _apply_opts = split_opts(stage, list(extra_opts))
    convert_jobs = None
    if stage == "convert" and "--include-revisar" in opts:
        rec = state["stages"].setdefault("convert", {})
        rec["scan_opts"] = {"include_revisar": True}
        roots = stage_roots(state, stage)  # recompute with _revisar
        opts = [o for o in opts if o != "--include-revisar"]
    if stage == "convert":
        # #596: probe parallelism. Default is CPU-based like repair scan
        # (CPU count capped at 8, 1 = serial); --jobs N / --jobs=N is
        # validated here and forwarded as one canonical pair. --jobs stays
        # out of the sibling plan settings, so resume is N-independent.
        jobs, opts = _extract_jobs_opt(opts)
        convert_jobs = _default_convert_jobs() if jobs is None else jobs
        opts = opts + ["--jobs", str(convert_jobs)]
    if stage == "sensitive":
        caps = sibling_caps(state, "media-sensitive")
        if not caps.get("s09_exclusion", True):
            eprint("media-sensitive without the S09 Live/HEIC exclusion is too old "
                   "(update media-sensitive)")
            sys.exit(EXIT_SIBLING)
    if stage == "convert":
        caps = sibling_caps(state, "media-convert")
        if not caps.get("n4b", True):
            eprint("media-convert without the N4b probable-Live-motion rule is too old "
                   "(update media-convert)")
            sys.exit(EXIT_SIBLING)
    argv = sibling_scan_argv(state, stage, opts)
    pipeline_written = []
    if stage == "organize" and sibling_caps(state, "media-organize").get("pipeline_written"):
        pipeline_written = pipeline_written_paths(state)
        if pipeline_written:
            pw_file = os.path.join(plan_dir(state, "organize"), "pipeline_written.txt")
            os.makedirs(os.path.dirname(pw_file), exist_ok=True)
            with open(pw_file, "w", encoding="utf-8") as fh:
                fh.write("# paths written by earlier pipeline stages (exempt from --min-age)\n")
                for path in pipeline_written:
                    fh.write(path + "\n")
            argv = argv + ["--pipeline-written", pw_file]
    proc = run_sibling(state, stage, argv)
    if proc.returncode != 0:
        eprint("%s scan failed:\n%s" % (stage, (proc.stderr or "")[-2000:]))
        set_status(state, stage, "failed")
        save_state(state["_state_dir"], state)
        sys.exit(1)
    reset_stage_records(state, stage)
    plan_path = sibling_plan_file(state, stage)
    plan_obj = check_plan_compat(stage, plan_path)
    rec = state["stages"].setdefault(stage, {})
    rec["scan"] = {"at": time.strftime("%Y-%m-%dT%H:%M:%S"),
                   "argv": argv,
                   "plan": os.path.join("plans", PLAN_SUBDIR[stage], "plan.json"),
                   "plan_sha256": sha256_file(plan_path),
                   "input_fingerprint": input_fingerprint(stage_roots(state, stage),
                                                            include_takeout_trash(state)),
                   "tool_versions": tool_versions()}
    if stage == "declutter" and isinstance(plan_obj, dict) \
            and isinstance(plan_obj.get("counts"), dict):
        rec["scan"]["counts"] = dict(plan_obj["counts"])
    if pipeline_written:
        rec["scan"]["pipeline_written"] = len(pipeline_written)
    tt_info = _plan_takeout_trash(plan_path)
    if tt_info:
        rec["scan"]["takeout_trash"] = tt_info
    if stage == "convert":
        rec["scan"]["jobs"] = convert_jobs
    if stage == "dedup":
        rec["scan"]["social"] = do_scan_social(state, list(extra_opts))
        rec["scan"]["related"] = _dedup_related_counts(state)
    recent = organize_recent_skipped(state) if stage == "organize" else None
    if recent:
        rec["scan"]["recent_skipped"] = _recent_record(recent)
    rec["scan_opts"] = rec.get("scan_opts", {})
    if stage == "convert" and "--include-revisar" in extra_opts:
        rec["scan_opts"]["include_revisar"] = True
    set_status(state, stage, "scanned")
    mark_later_scanned_stale(state, stage)
    if stage == "convert":
        print("convert scanned: %s (jobs=%d)" % (plan_path, convert_jobs))
    else:
        print("%s scanned: %s" % (stage, plan_path))
    if stage == "dedup":
        print(_dedup_related_line(rec["scan"]["related"]))
    if recent:
        print(format_recent_skipped_warning(recent))


def sibling_dryrun_argv(state, stage, extra_opts):
    """Sibling apply in dry-run (no --apply): the argv we show the user."""
    skill = STAGE_SKILL[stage]
    py = pick_python(state, skill)
    pdir = plan_dir(state, stage)
    plan = sibling_plan_file(state, stage)
    cfg = state["config"]
    if stage == "dedup":
        apply = sibling_script(state, skill, "apply.py")
        argv = [py, "-I", apply, plan]
        for r in [os.path.abspath(x) for x in cfg.get("references", [])]:
            argv += ["--reference", r]
        if cfg.get("dest_existed"):
            argv += ["--reference", os.path.abspath(cfg["dest"])]
        # consolidate's --dedup-exact-action maps to the sibling's --exact-action
        i = 0
        while i < len(extra_opts):
            o = extra_opts[i]
            if o == "--dedup-exact-action" and i + 1 < len(extra_opts):
                argv += ["--exact-action", extra_opts[i + 1]]
                i += 2
                continue
            if o.startswith("--dedup-exact-action="):
                argv.append("--exact-action=" + o.split("=", 1)[1])
                i += 1
                continue
            argv.append(o)
            i += 1
    elif stage == "organize":
        apply = sibling_script(state, skill, "apply.py")
        argv = [py, "-I", apply, plan, "--mode", "move"]
    elif stage == "sensitive":
        apply = sibling_script(state, skill, "apply.py")
        disp = tiers = None
        it = iter(extra_opts)
        for o in it:
            if o == "--disposition":
                disp = next(it, None)
            elif o.startswith("--disposition="):
                disp = o.split("=", 1)[1]
            elif o == "--tiers":
                tiers = next(it, None)
            elif o.startswith("--tiers="):
                tiers = o.split("=", 1)[1]
        argv = [py, "-I", apply, plan, "--disposition", disp or "rename"]
        if tiers:
            argv += ["--tiers", tiers]
        argv += ["--dest", os.path.abspath(cfg["dest"])]
        for r in [os.path.abspath(x) for x in cfg.get("references", [])]:
            argv += ["--reference", r]
        # NB: decisions are recorded once in do_dryrun_sibling, not here
        # (this builder also runs at apply time to rebuild the argv).
    elif stage == "convert":
        apply = sibling_script(state, skill, "apply.py")
        argv = [py, "-I", apply, pdir, "--backup-dir", convert_backup_dir(state)]
        _scan_o, apply_o = split_opts(stage, list(extra_opts))
        argv += apply_o
    else:
        raise AssertionError(stage)
    return argv


def _dedup_override_bytes(state):
    """Bytes binding per-group keeper overrides to the dedup confirm token."""
    rec = state.get("stages", {}).get("dedup") or {}
    opts = list(rec.get("dry_run_opts") or [])
    out = b""
    i = 0
    while i < len(opts):
        o = opts[i]
        val = None
        kind = None
        if o == "--keeper-overrides" and i + 1 < len(opts):
            kind, val = "file", opts[i + 1]
            i += 2
        elif o.startswith("--keeper-overrides="):
            kind, val = "file", o.split("=", 1)[1]
            i += 1
        elif o == "--keeper-override" and i + 1 < len(opts):
            kind, val = "inline", opts[i + 1]
            i += 2
        elif o.startswith("--keeper-override="):
            kind, val = "inline", o.split("=", 1)[1]
            i += 1
        if kind == "file":
            try:
                with open(val, "rb") as fh:
                    data = fh.read()
            except OSError:
                data = b"<MISSING>"
            out += b"\0KEEPER-OVERRIDES\0" + data
        elif kind == "inline":
            out += b"\0KEEPER-OVERRIDE\0" + val.encode("utf-8", "surrogateescape")
        if kind is None:
            i += 1
    return out


def primary_bytes(state, stage):
    pdir = plan_dir(state, stage)
    if stage == "repair":
        # #574: the repair token binds repair-plan.json (plan bytes + dry-run
        # bytes + "repair", the same scheme repair_batch.py uses); legacy
        # states without a plan keep binding diagnose.jsonl.
        plan_p = os.path.join(pdir, "repair-plan.json")
        if os.path.isfile(plan_p):
            with open(plan_p, "rb") as fh:
                return fh.read()
        name = "diagnose.jsonl"
    else:
        name = "plan.json"
    with open(os.path.join(pdir, name), "rb") as fh:
        data = fh.read()
    if stage == "dedup":
        # The confirm token also binds the social sub-step plan: a hand edit
        # of social_plan.json after the dry-run invalidates the token (exit 6)
        # instead of applying on changed data. Absent file = no social run.
        try:
            with open(social_plan_file(state), "rb") as fh:
                data += b"\0SOCIAL-STAMP\0" + fh.read()
        except OSError:
            pass
        # #592: a --social-labels run binds the reviewed labels CSV too, so
        # editing the approval list after the dry-run refuses the old token.
        labels = (state.get("stages", {}).get("dedup") or {}).get("social_labels")
        if labels:
            try:
                with open(labels, "rb") as fh:
                    data += b"\0SOCIAL-LABELS\0" + fh.read()
            except OSError:
                data += b"\0SOCIAL-LABELS-MISSING\0"
        data += _dedup_override_bytes(state)
    if stage == "declutter":
        labels = (state.get("stages", {}).get("declutter") or {}).get("declutter_labels")
        if labels:
            try:
                with open(labels, "rb") as fh:
                    data += b"\0DECLUTTER-LABELS\0" + fh.read()
            except OSError:
                data += b"\0DECLUTTER-LABELS-MISSING\0"
    return data


def _dedup_plan_review_counts(state):
    """(groups with metadata hints, groups with date conflicts) from dedup plan."""
    try:
        with open(sibling_plan_file(state, "dedup"), encoding="utf-8") as fh:
            plan = json.load(fh)
    except (OSError, ValueError):
        return 0, 0
    groups = plan.get("groups") or []
    hints = sum(1 for g in groups if isinstance(g, dict) and g.get("metadata_hints"))
    dates = sum(1 for g in groups if isinstance(g, dict) and g.get("date_conflicts"))
    return hints, dates


def social_dryrun_due(state, extra_opts):
    """True when this dry-run must include the social sub-step output."""
    rec = state["stages"].get("dedup", {})
    if rec.get("scan", {}).get("social", {}).get("status") != "ran":
        return False
    if "--no-social" in list(extra_opts):
        return False
    return os.path.isfile(social_plan_file(state))


def convert_batch_resume_ok(state, stage):
    """True while a budgeted convert run has unfinished batches (#525).

    Converting a batch changes DEST bytes (target extension/content), so the
    stage input fingerprint legitimately differs for the next batch; the plan
    still protects every remaining item individually.
    """
    if stage != "convert":
        return False
    rec = state["stages"].get("convert", {})
    if not rec.get("convert_budget_bytes"):
        return False
    if not (rec.get("batches") or rec.get("convert_batch")):
        return False
    return stage_status(state, stage) in ("scanned", "dry-run", "stale")


def apply_resume_ok(state, stage, token):
    """True when retrying the recorded apply token of a partial/failed apply.

    A partial apply (exit 3) moved files itself, so the pre-apply input
    fingerprint no longer matches; the sibling is idempotent per unit and
    re-runs the SAME token (SPEC 3.4) without going stale.
    """
    rec = state["stages"].get(stage, {})
    if stage == "intake" and (rec.get("apply") or {}).get("partial"):
        dry = rec.get("dry_run") or {}
        return bool(dry.get("token")) and token == dry.get("token")
    if convert_batch_resume_ok(state, stage) and rec.get("convert_batch"):
        dry = rec.get("dry_run") or {}
        return bool(dry.get("token")) and token == dry.get("token")
    if stage_status(state, stage) not in ("applied-with-refusals", "failed"):
        return False
    dry = rec.get("dry_run") or {}
    return bool(dry.get("token")) and token == dry.get("token")


def _snapshot_media(roots, include_trash=False):
    """{norm_path_key(abs): {rel, size, mtime_ns}} for media files under roots."""
    exts = ml.MEDIA_EXT if ml is not None else {
        "jpg", "jpeg", "png", "heic", "heif", "mp4", "mov", "avi", "mkv"}
    out = {}
    for root in roots:
        root = os.path.abspath(root)
        if os.path.isfile(root):
            if os.path.splitext(root)[1].lower().lstrip(".") in exts:
                try:
                    st = os.lstat(root)
                except OSError:
                    continue
                out[_norm_path_key(root)] = {
                    "rel": os.path.basename(root), "size": st.st_size,
                    "mtime_ns": st.st_mtime_ns}
            continue
        if not os.path.isdir(root):
            continue
        skip = _trash_skip(root, include_trash)
        for dirpath, dirnames, filenames in _walk_dirs(root, skip_dir=skip):
            dirnames.sort()
            for name in sorted(filenames):
                if name.startswith("."):
                    continue
                if os.path.splitext(name)[1].lower().lstrip(".") not in exts:
                    continue
                p = os.path.join(dirpath, name)
                try:
                    st = os.lstat(p)
                except OSError:
                    continue
                if ml is not None and ml.link_kind(st):
                    continue
                if not stat.S_ISREG(st.st_mode):
                    continue
                out[_norm_path_key(p)] = {
                    "rel": os.path.relpath(p, root).replace(os.sep, "/"),
                    "size": st.st_size, "mtime_ns": st.st_mtime_ns}
    return out


def _rel_to_roots(path, roots):
    for root in sorted([os.path.abspath(r) for r in roots if r],
                       key=len, reverse=True):
        if _path_inside(path, root):
            return os.path.relpath(path, root).replace(os.sep, "/")
    return os.path.basename(path)


def _previous_repair_snapshot(state, roots):
    """Previous media snapshot from plans/01-repair/diagnose.jsonl (or None)."""
    path = os.path.join(plan_dir(state, "repair"), "diagnose.jsonl")
    if not os.path.isfile(path):
        return None
    out = {}
    try:
        with open(path, encoding="utf-8", errors="backslashreplace") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    rec = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(rec, dict) or not rec.get("path"):
                    continue
                mtime = rec.get("mtime_ns")
                if mtime is None:
                    mtime = rec.get("mtime")
                if (isinstance(mtime, (int, float)) and not isinstance(mtime, bool)
                        and mtime < 1e12):
                    mtime = int(mtime * 1e9)
                out[_norm_path_key(rec["path"])] = {
                    "rel": _rel_to_roots(rec["path"], roots),
                    "size": rec.get("size"), "mtime_ns": mtime}
    except OSError:
        return None
    return out


def inputs_changed_detail(state, stage, prev):
    """Counts removed/added/modified + top folders for the changed-inputs warning.

    Uses the previous repair journal when the previous stage is repair (the
    case the operator hits: trash folder deleted after repair), else None.
    """
    if prev != "repair":
        return None
    roots = stage_roots(state, stage)
    cur = _snapshot_media(roots, include_takeout_trash(state))
    old = _previous_repair_snapshot(state, roots)
    if old is None:
        return None
    removed = [k for k in old if k not in cur]
    added = [k for k in cur if k not in old]
    modified = [k for k in old if k in cur
                and (old[k]["size"] != cur[k]["size"]
                     or old[k]["mtime_ns"] != cur[k]["mtime_ns"])]
    folders = {}

    def bump(rel):
        folder = os.path.dirname(rel).replace("\\", "/") or "."
        folders[folder] = folders.get(folder, 0) + 1

    for k in removed:
        bump(old[k]["rel"])
    for k in added:
        bump(cur[k]["rel"])
    for k in modified:
        bump(cur[k]["rel"])
    detail = "%d removed, %d added, %d modified" % (len(removed), len(added), len(modified))
    top = sorted(folders.items(), key=lambda kv: (-kv[1], kv[0]))[:3]
    if top:
        detail += "; top folders: " + ", ".join("%s=%d" % kv for kv in top)
    return detail


def inputs_changed_warning(state, stage, prev):
    """Full warning text for cmd_scan when the previous output changed."""
    msg = ("%s: inputs changed since %s applied "
           "(still syncing or edited by hand); continuing, but a re-scan "
           "of %s may be needed" % (stage, prev, prev))
    detail = inputs_changed_detail(state, stage, prev)
    if detail:
        msg += " (%s)" % detail
    return msg


def check_fresh(state, stage):
    """Refuse when the inputs changed since the scan (exit 5, mark stale)."""
    rec = state["stages"].get(stage, {})
    old = rec.get("scan", {}).get("input_fingerprint")
    now = input_fingerprint(stage_roots(state, stage), include_takeout_trash(state))
    if old is not None and now != old:
        set_status(state, stage, "stale")
        eprint("%s: files changed since the scan (still syncing or edited by hand); "
               "re-scan" % stage)
        return False
    return True


_CONVERT_TERMINAL = ("done", "rejected", "refused", "failed", "kept")


def _extract_budget_opt(opts):
    """Pull the explicit --max-new-bytes option out of stage options."""
    out, budget, i = [], None, 0
    opts = list(opts)
    while i < len(opts):
        o = opts[i]
        if o == "--max-new-bytes":
            if i + 1 >= len(opts):
                eprint("--max-new-bytes needs a value")
                sys.exit(EXIT_USAGE)
            budget = opts[i + 1]
            i += 2
            continue
        if o.startswith("--max-new-bytes="):
            budget = o.split("=", 1)[1]
            i += 1
            continue
        out.append(o)
        i += 1
    return out, budget


def _convert_plan_items(state):
    try:
        with open(sibling_plan_file(state, "convert"), encoding="utf-8") as fh:
            plan = json.load(fh)
    except (OSError, ValueError, KeyError):
        return []
    items = []
    for it in plan.get("items") or []:
        if not isinstance(it, dict):
            continue
        if it.get("class") in ("remux", "reencode"):
            try:
                size = int(it.get("size") or 0)
            except (TypeError, ValueError):
                size = 0
            items.append({"id": str(it.get("id")), "size": size})
    return items


def _convert_journal_terminal_ids(state):
    p = os.path.join(plan_dir(state, "convert"), "journal.jsonl")
    latest = {}
    for r in _read_jsonl_records(p):
        if r.get("op") == "convert" and r.get("id") is not None:
            latest[str(r["id"])] = r.get("status")
        elif r.get("op") == "undo" and r.get("id") is not None \
                and r.get("status") == "undone":
            latest[str(r["id"])] = "undone"
    return {i for i, st in latest.items() if st in _CONVERT_TERMINAL}


def _convert_remaining_items(state):
    done = _convert_journal_terminal_ids(state)
    return [it for it in _convert_plan_items(state) if it["id"] not in done]


def _select_convert_batch(state, budget, what="--max-new-bytes"):
    remaining = _convert_remaining_items(state)
    if not remaining:
        eprint("convert: no remaining convert items for a budgeted batch")
        sys.exit(EXIT_USAGE)
    ids, total, biggest = [], 0, 0
    for it in remaining:
        size = it["size"]
        if ids and total + size > budget:
            break
        if not ids and size > budget:
            eprint("convert: next item is %d bytes, larger than %s=%d; "
                   "raise the budget" % (size, what, budget))
            sys.exit(EXIT_USAGE)
        ids.append(it["id"])
        total += size
        biggest = max(biggest, size)
    return {"ids": ids, "batch_bytes": total, "biggest": biggest,
            "remaining_before": len(remaining), "remaining_after": len(remaining) - len(ids)}


def _convert_batch_needs(state, batch):
    """[(anchor, need)] for one budgeted convert batch (backup + 2x temp)."""
    cfg = state["config"]
    need = batch.get("batch_bytes", 0) + 2 * batch.get("biggest", 0)
    if need <= 0:
        return []
    return [(os.path.abspath(convert_backup_dir(state)), need)]


def do_dryrun_sibling(state, stage, extra_opts):
    opts = list(extra_opts)
    budget_arg = None
    if stage == "convert":
        opts, budget_arg = _extract_budget_opt(opts)
    elif any(o == "--max-new-bytes" or o.startswith("--max-new-bytes=") for o in opts):
        eprint("--max-new-bytes is only supported for stage convert")
        sys.exit(EXIT_USAGE)
    extra_opts = opts
    check_stage_opts(stage, extra_opts)
    rec = state["stages"].get(stage)
    if not rec or not rec.get("scan"):
        eprint("%s: run scan first" % stage)
        sys.exit(EXIT_USAGE)
    if not convert_batch_resume_ok(state, stage) and not check_fresh(state, stage):
        save_state(state["_state_dir"], state)
        sys.exit(EXIT_STALE)
    _scan_o, apply_o = split_opts(stage, list(extra_opts))
    social_action = None
    social_labels = None
    if stage == "dedup":
        social_action, apply_o = _take_stage_opt(apply_o, "--social-action")
        social_labels, apply_o = _take_labels_opt(apply_o)
        if social_labels is not None:
            social_labels = validate_social_labels(social_labels)
            if social_action not in (None, "quarantine"):
                eprint("--social-labels only quarantines approved rows "
                       "(likely rows are never deleted); refusing "
                       "--social-action %s" % social_action)
                sys.exit(EXIT_USAGE)
            social_action = "quarantine"
            if not social_dryrun_due(state, extra_opts):
                eprint("--social-labels needs the social-stamp scan plan "
                       "(run scan dedup first, without --no-social)")
                sys.exit(EXIT_USAGE)
        if social_labels:
            rec["social_labels"] = social_labels
        else:
            rec.pop("social_labels", None)
        exact_val = _opt_value(apply_o, "--dedup-exact-action")
        if exact_val is not None and exact_val not in ("delete", "quarantine", "skip"):
            eprint("--dedup-exact-action accepts delete|quarantine|skip (got %r)" % exact_val)
            sys.exit(EXIT_USAGE)
    declutter_action = None
    declutter_labels = None
    if stage == "declutter":
        declutter_action, apply_o = _take_stage_opt(apply_o, "--declutter-action")
        declutter_labels, apply_o = _take_declutter_labels_opt(apply_o)
        if declutter_labels is not None:
            declutter_labels = validate_declutter_labels(declutter_labels)
        if declutter_action is None:
            declutter_action = "quarantine"
        if declutter_labels:
            rec["declutter_labels"] = declutter_labels
        else:
            rec.pop("declutter_labels", None)
    if stage == "convert":
        # #596: convert apply.py also takes --jobs N (parallel item encode);
        # it is recorded in dry_run_opts and reused verbatim on apply.
        jobs, apply_o = _extract_jobs_opt(apply_o)
        if jobs is not None:
            apply_o = apply_o + ["--jobs", str(jobs)]
        if budget_arg is not None:
            budget = parse_size_arg(budget_arg, "--max-new-bytes")
            rec["convert_budget_bytes"] = budget
        else:
            budget = rec.get("convert_budget_bytes")
        if budget:
            batch = _select_convert_batch(state, budget)
            rec["convert_batch"] = dict(batch, budget=budget)
            apply_o = apply_o + ["--only", ",".join(batch["ids"])]
            print("convert batch: %d item(s), %.1f MiB planned (budget %.1f MiB; "
                  "%d item(s) remain after this batch)"
                  % (len(batch["ids"]), batch["batch_bytes"] / float(1 << 20),
                     budget / float(1 << 20), batch["remaining_after"]))
        else:
            rec.pop("convert_batch", None)
    argv = (sibling_declutter_dryrun_argv(state, declutter_action, declutter_labels)
            if stage == "declutter"
            else sibling_dryrun_argv(state, stage, apply_o))
    if stage == "sensitive":
        disp = tiers = None
        it = iter(list(extra_opts))
        for o in it:
            if o == "--disposition":
                disp = next(it, None)
            elif o.startswith("--disposition="):
                disp = o.split("=", 1)[1]
            elif o == "--tiers":
                tiers = next(it, None)
            elif o.startswith("--tiers="):
                tiers = o.split("=", 1)[1]
        rec["decisions"] = rec.get("decisions", []) + [
            {"at": time.strftime("%Y-%m-%dT%H:%M:%S"),
             "disposition": disp or "rename", "tiers": tiers or "sensitive"}]
    rec["dry_run_opts"] = apply_o
    exact_action = _opt_value(apply_o, "--dedup-exact-action") if stage == "dedup" else None
    proc = run_sibling(state, stage, argv)
    allowed_rc = (0, 3, 2) if (stage == "dedup" and exact_action == "delete") else (0, 3)
    if proc.returncode not in allowed_rc:
        eprint("%s dry-run failed:\n%s" % (stage, (proc.stderr or "")[-2000:]))
        set_status(state, stage, "failed")
        save_state(state["_state_dir"], state)
        sys.exit(1)
    partial = proc.returncode == 3
    exact_delete_token = None
    if stage == "dedup" and exact_action == "delete":
        exact_delete_token = _release_sibling_token(proc.stdout or "")
    social = None
    social_overlap = []
    social_all_stamped, social_no_copy = [], []
    if stage == "dedup" and social_dryrun_due(state, extra_opts):
        if not social_supported(state):
            eprint("dedup dry-run: the social-stamp plan exists but media-dedup "
                   "no longer ships social_apply.py (update media-dedup); refusing")
            set_status(state, stage, "failed")
            save_state(state["_state_dir"], state)
            sys.exit(1)
        dedup_handled = _dedup_dryrun_handled(
            state, proc.stdout or "",
            _opt_value(apply_o, "--dedup-exact-action") or "quarantine",
            rc=proc.returncode)
        eff_plan, eff_labels, social_overlap, social_selected = \
            prepare_social_effective(state, social_action, social_labels, dedup_handled)
        social_all_stamped, social_no_copy = social_group_warnings(
            state, social_selected, dedup_handled)
        social = run_sibling(
            state, stage,
            sibling_social_dryrun_argv(state, social_action, eff_labels, eff_plan))
        social_allowed = (0, 3, 2) if social_action == "delete" else (0, 3)
        if social.returncode not in social_allowed:
            eprint("%s social-stamp dry-run failed:\n%s"
                  % (stage, (social.stderr or "")[-2000:]))
            set_status(state, stage, "failed")
            save_state(state["_state_dir"], state)
            sys.exit(1)
        partial = partial or social.returncode == 3
    pdir = plan_dir(state, stage)
    social_block = None
    social_approved = None
    if social is not None:
        if social_labels:
            social_approved = social_labels_approved_counts(state, social_labels)
            header = ("\n--- social-stamp sub-step (approved labels: "
                      "%d confirmed, %d likely; quarantine only) ---\n"
                      % social_approved)
        else:
            header = "\n--- social-stamp sub-step (confirmed tiers only) ---\n"
        body = "".join("[already handled by dedup] %s\n" % p
                       for p in social_overlap)
        body += (social.stdout or "")
        if body and not body.endswith("\n"):
            body += "\n"
        if social_overlap:
            body += ("already handled by dedup: %d file(s) "
                     "(dedup moves them; not refused)\n" % len(social_overlap))
        if social_no_copy:
            body += format_social_no_copy_warning(
                len(social_no_copy), len(social_all_stamped))
        social_block = header + body
        if social.returncode == 3:
            social_block += "\n[social-stamp partial refusal: exit 3]\n"
    recent = organize_recent_skipped(state) if stage == "organize" else None
    recent_warn = format_recent_skipped_warning(recent) if recent else None
    dedup_related = _dedup_related_counts(state) if stage == "dedup" else None
    dedup_related_line = _dedup_related_line(dedup_related) if dedup_related is not None else None
    convert_growth_block = ""
    if stage == "convert":
        # #597: forecast output growth and growth-guard rejection risk before apply.
        glines = convert_growth_lines(
            _convert_plan_json(state),
            accept_growth=("--accept-growth" in apply_o),
            skip_growth_risk=("--skip-growth-risk" in apply_o))
        if glines:
            convert_growth_block = "\n".join(glines) + "\n"
    with open(os.path.join(pdir, "dryrun.txt"), "w", encoding="utf-8") as fh:
        fh.write(proc.stdout or "")
        if convert_growth_block and "growth guard" not in (proc.stdout or ""):
            fh.write(convert_growth_block)
        if recent_warn and "still changing" not in (proc.stdout or ""):
            fh.write(recent_warn + "\n")
        if dedup_related_line and "dedup related:" not in (proc.stdout or ""):
            fh.write(dedup_related_line + "\n")
        if proc.returncode == 3:
            fh.write("\n[sibling partial refusal: exit 3]\n")
        if social_block is not None:
            fh.write(social_block)
    with open(os.path.join(pdir, "dryrun.txt"), "rb") as fh:
        dry_bytes = fh.read()
    token = sha256_bytes(primary_bytes(state, stage) + dry_bytes + stage.encode())[:8]
    rec["dry_run"] = {"at": time.strftime("%Y-%m-%dT%H:%M:%S"), "token": token,
                      "output": os.path.join("plans", PLAN_SUBDIR[stage], "dryrun.txt")}
    if recent:
        rec["dry_run"]["recent_skipped"] = _recent_record(recent)
    if stage == "dedup":
        if exact_delete_token:
            rec["dry_run"]["exact_delete_token"] = exact_delete_token
        if dedup_related is not None:
            rec["dry_run"]["related"] = dedup_related
        social_info = {"status": "ran"} if social is not None else {"status": "skipped"}
        if social is not None:
            social_info["action"] = social_action or "skip"
            social_info["overlap"] = len(social_overlap)
            if social_all_stamped:
                social_info["all_stamped_groups"] = len(social_all_stamped)
            if social_no_copy:
                social_info["no_copy_groups"] = len(social_no_copy)
            if social_labels:
                social_info["labels"] = social_labels
                social_info["labels_sha256"] = sha256_file(social_labels)
                if social_approved is not None:
                    social_info["approved"] = {
                        "confirmed": social_approved[0],
                        "likely": social_approved[1]}
            elif social_action == "delete":
                social_info["token"] = _release_sibling_token(social.stdout or "")
        rec["dry_run"]["social"] = social_info
    if stage == "declutter":
        declutter_info = {"action": declutter_action}
        dtoken = _release_sibling_token(proc.stdout or "")
        if declutter_labels:
            declutter_info["labels"] = declutter_labels
            declutter_info["labels_sha256"] = sha256_file(declutter_labels)
            junk_n, keep_n = declutter_selected_counts(state, declutter_labels)
            declutter_info["approved"] = {"junk": junk_n, "keep": keep_n}
        if dtoken:
            declutter_info["token"] = dtoken
        rec["dry_run"]["declutter"] = declutter_info
    set_status(state, stage, "dry-run")
    # The exact-delete dry-run prints the full permanent-deletion list and its
    # own confirm token; surface it on stdout so the agent can show the user.
    if stage == "dedup" and exact_action == "delete":
        print((proc.stdout or "").rstrip("\n"))
    # The social sub-step applies confirmed rows with --allow-unreviewed on the
    # user's yes, so its dry-run list must reach stdout too (not only
    # dryrun.txt): the agent has to show the user which files would move.
    if social_block is not None:
        print(social_block.rstrip("\n"))
    if stage == "declutter" and (proc.stdout or "").strip():
        print((proc.stdout or "").rstrip("\n"))
    # #593: surface min-age holdbacks at the organize stage question too.
    if recent_warn:
        print(recent_warn)
    # #597: the convert dry-run shows the growth forecast/rejection risk on
    # stdout too (the sibling dry-run output stays in dryrun.txt).
    if convert_growth_block:
        print(convert_growth_block.rstrip("\n"))
    # #587: the dedup stage question quotes the actionable related count.
    if dedup_related_line:
        print(dedup_related_line)
    if stage == "dedup":
        hint_groups, date_groups = _dedup_plan_review_counts(state)
        if hint_groups and "--merge-metadata" not in apply_o:
            print("dedup metadata: %d group(s) have metadata hints the keeper lacks; "
                  "re-run with --merge-metadata to merge date/GPS/people/description "
                  "into <keeper>.xmp (opt-in)" % hint_groups)
        if date_groups:
            print("dedup date conflicts: %d group(s) with conflicting dates "
                  "(listed in plan.json date_conflicts and report.html)" % date_groups)
    print("CONFIRM TOKEN: %s" % token)


def check_token(state, stage, token):
    rec = state["stages"].get(stage, {})
    dry = rec.get("dry_run")
    if not dry or not dry.get("token"):
        eprint("%s: run dry-run first (no token exists); refusing to apply" % stage)
        sys.exit(EXIT_TOKEN)
    if stage in ("dedup", "organize", "sensitive", "convert", "intake", "repair"):
        # Golden rule 3: the token binds the CURRENT plan + dry-run bytes for
        # every stage (intake plan.json, repair diagnose.jsonl, siblings via
        # primary_bytes). A hand edit after the dry-run changes the bytes, so
        # the recomputed want differs and the old token is refused (exit 6).
        want = sha256_bytes(primary_bytes(state, stage)
                            + open(os.path.join(plan_dir(state, stage), "dryrun.txt"),
                                   "rb").read()
                            + stage.encode())[:8]
    else:
        # Unknown future stage: verify against the live bytes, never the echo.
        want = sha256_bytes(primary_bytes(state, stage)
                            + open(os.path.join(plan_dir(state, stage), "dryrun.txt"),
                                   "rb").read()
                            + stage.encode())[:8]
    if token != dry["token"] or token != want:
        eprint("%s: token does not match the current plan + dry-run "
               "(re-scan or re-dry-run changed it); refusing" % stage)
        sys.exit(EXIT_TOKEN)


def do_apply_sibling(state, stage):
    rec = state["stages"].get(stage, {})
    if stage == "declutter":
        argv = sibling_declutter_apply_argv(state)
    else:
        argv = list(rec.get("dry_run_argv") or [])
        if not argv:
            # rebuild deterministically: dry-run argv + --apply
            argv = sibling_dryrun_argv(state, stage, rec.get("dry_run_opts", [])) + ["--apply"]
    if stage == "dedup":
        tok = (rec.get("dry_run") or {}).get("exact_delete_token")
        if tok and "--confirm" not in argv:
            argv += ["--confirm", tok]
    proc = run_sibling(state, stage, argv)
    social_proc = None
    if stage == "dedup" and proc.returncode in (0, 3):
        social_info = rec.get("dry_run", {}).get("social", {})
        social_due = social_info.get("status") == "ran"
        social_action = social_info.get("action", "quarantine")
        if social_info.get("labels") and social_action != "quarantine":
            eprint("dedup apply: --social-labels only quarantines approved rows "
                   "(likely rows are never deleted); refusing action %r"
                   % social_action)
            rec["apply"] = {"at": time.strftime("%Y-%m-%dT%H:%M:%S"), "exit": 1}
            set_status(state, stage, "failed")
            save_state(state["_state_dir"], state)
            sys.exit(1)
        if social_due and social_action not in ("delete", "quarantine"):
            social_due = False  # skip: no mutation, no journal to require on undo
        if social_due:
            if not social_supported(state):
                eprint("dedup apply: the dry-run included social-stamp but media-dedup "
                       "no longer ships social_apply.py (update media-dedup); refusing")
                rec["apply"] = {"at": time.strftime("%Y-%m-%dT%H:%M:%S"),
                                "exit": 1}
                set_status(state, stage, "failed")
                save_state(state["_state_dir"], state)
                sys.exit(1)
            # Dedup first, social second: a social move only refuses its own
            # file (others proceed), while a dedup move after a social one
            # would void the whole dedup group (exit 3, P8-safe but coarser).
            # #591: rows dedup already moved (journal/_duplicados) are filtered
            # out of the social child's plan and reported as already handled,
            # so dry-run and apply count the same files and apply exits 0.
            dedup_handled = _dedup_apply_handled(state)
            eff_plan, eff_labels, overlap, selected = prepare_social_effective(
                state, social_action, social_info.get("labels"), dedup_handled)
            all_stamped, no_copy = social_group_warnings(
                state, selected, dedup_handled)
            social_proc = run_sibling(
                state, stage, sibling_social_apply_argv(state, eff_plan, eff_labels))
            if social_proc.returncode == 0 and not os.path.isfile(social_journal_file(state)):
                # social_apply returns early for an empty delete selection
                # without opening its journal; keep the undo contract (a
                # journal always exists after a successful social apply) so
                # `undo --to dedup` can chain the empty social leg and then
                # restore the dedup-handled rows from the dedup journal.
                try:
                    os.makedirs(social_subdir(state), exist_ok=True)
                    with open(social_journal_file(state), "a", encoding="utf-8"):
                        pass
                except OSError:
                    pass
            rec["social_apply"] = {"at": time.strftime("%Y-%m-%dT%H:%M:%S"),
                                   "exit": social_proc.returncode}
            if overlap:
                rec["social_apply"]["overlap"] = len(overlap)
            if no_copy:
                rec["social_apply"]["no_copy_groups"] = len(no_copy)
            counts = _social_summary_counts(social_proc.stdout or "")
            if counts is not None:
                rec["social_apply"]["quarantined"] = counts[0]
                rec["social_apply"]["refused"] = counts[1]
                print("dedup social-stamp: %d file(s) quarantined, %d refused, "
                      "%d already handled by dedup"
                      % (counts[0], counts[1], len(overlap)))
            if no_copy:
                print(format_social_no_copy_warning(
                    len(no_copy), len(all_stamped)).rstrip("\n"))
    # #533: media-convert's apply still exits 1 on rejected/refused items; a
    # run that finished (summary line) with some items done is a partial
    # apply, not a failed stage. Growth-only rejections are the expected
    # normal case (applied); any other post-apply verdict is a refusal
    # (applied-with-refusals, exit 3). Runs that died before finishing keep
    # failed, and the journal still makes them undo targets.
    convert_counts = None
    convert_partial = False
    if stage == "convert" and proc.returncode not in (0, 3):
        info = stage_journal_info(state, stage)
        counts = dict(info["counts"])
        if counts and _convert_run_finished(state, proc, info):
            bad_items = [it for it in info["items"].values()
                         if it["status"] in ("rejected", "refused", "failed")]
            growth_only = all(
                it["status"] == "rejected"
                and _convert_is_growth_rejection(it["rec"])
                for it in bad_items)
            convert_counts = counts
            convert_partial = bool(bad_items)
            proc.returncode = 0 if growth_only else 3
    rcs = [proc.returncode] + ([social_proc.returncode] if social_proc else [])
    if any(rc not in (0, 3) for rc in rcs):
        if social_proc is not None and social_proc.returncode not in (0, 3):
            eprint("%s social-stamp apply failed:\n%s"
                  % (stage, (social_proc.stderr or "")[-2000:]))
            bad = social_proc.returncode
        else:
            eprint("%s apply failed:\n%s" % (stage, (proc.stderr or "")[-2000:]))
            bad = proc.returncode
        apply_rec = {"at": time.strftime("%Y-%m-%dT%H:%M:%S"), "exit": bad}
        info = stage_journal_info(state, stage)
        if info["has_work"] and info["counts"]:
            apply_rec["counts"] = dict(info["counts"])
            apply_rec["partial"] = True
        rec["apply"] = apply_rec
        set_status(state, stage, "failed")
        save_state(state["_state_dir"], state)
        sys.exit(1)
    if any(rc == 3 for rc in rcs):
        rec["apply"] = {"at": time.strftime("%Y-%m-%dT%H:%M:%S"), "exit": 3}
        if convert_counts is not None:
            rec["apply"]["counts"] = convert_counts
            rec["apply"]["partial"] = True
        else:
            info = stage_journal_info(state, stage)
            if info["counts"]:
                rec["apply"]["counts"] = dict(info["counts"])
        set_status(state, stage, "applied-with-refusals")
        extra = ""
        if rec["apply"].get("counts"):
            extra = " [%s]" % format_counts(rec["apply"]["counts"])
        print("%s applied with refusals (exit 3)%s - review them before continuing"
              % (stage, extra))
        save_state(state["_state_dir"], state)
        sys.exit(EXIT_PARTIAL)
    if stage == "convert" and rec.get("convert_batch"):
        batch = rec.pop("convert_batch")
        remaining = _convert_remaining_items(state)
        if remaining:
            rec.setdefault("batches", []).append(
                {"at": time.strftime("%Y-%m-%dT%H:%M:%S"), "ids": batch.get("ids"),
                 "budget": batch.get("budget"), "remaining": len(remaining),
                 "exit": 0})
            rec.pop("dry_run", None)
            rec.pop("dry_run_opts", None)
            set_status(state, stage, "scanned")
            save_state(state["_state_dir"], state)
            print("convert batch applied: %d item(s); %d item(s) remain - run dry-run "
                  "convert --max-new-bytes %d for the next batch"
                  % (len(batch.get("ids") or []), len(remaining),
                     rec.get("convert_budget_bytes") or batch.get("budget") or 0))
            return
    rec["apply"] = {"at": time.strftime("%Y-%m-%dT%H:%M:%S"), "exit": 0,
                    "output_fingerprint": input_fingerprint(next_roots(state, stage),
                                                             include_takeout_trash(state))}
    if convert_counts is not None:
        rec["apply"]["counts"] = convert_counts
        if convert_partial:
            rec["apply"]["partial"] = True
    if stage == "declutter":
        ji = stage_journal_info(state, stage)
        if ji["counts"]:
            rec["apply"]["counts"] = dict(ji["counts"])
    set_status(state, stage, "applied")
    if convert_counts is not None:
        print("%s applied [%s]" % (stage, format_counts(convert_counts)))
    else:
        print("%s applied" % stage)
    if stage == "sensitive":
        warn = backup_warning(state)
        if warn:
            print("warning: " + warn["message"])


def next_roots(state, stage):
    """The next stage's input roots right after this stage applied (section 3.3)."""
    idx = STAGES.index(stage)
    if idx + 1 < len(STAGES):
        return stage_roots(state, STAGES[idx + 1])
    return stage_roots(state, stage)


# ----------------------------------------------------------------- init

def _label_key(label):
    """Case-insensitive label key: WORK/<label> collides on macOS/Windows FS (P11).

    NFC first: Fotó in composed (NFC) and decomposed (NFD) form is the same
    file on APFS/HFS+ but different code points, so the raw casefold check
    would pass them as distinct labels.
    """
    try:
        return unicodedata.normalize("NFC", os.path.normcase(label)).casefold()
    except Exception:
        return label.casefold()


def parse_source_arg(arg):
    if "=" in arg and not os.path.exists(arg) and os.path.exists(arg.split("=", 1)[0]):
        path, label = arg.split("=", 1)
    elif "=" in arg and os.path.exists(arg.rsplit("=", 1)[0]):
        path, label = arg.rsplit("=", 1)
    else:
        path, label = arg, os.path.basename(os.path.abspath(arg).rstrip(os.sep)) or "src"
    label = label.replace("/", "_").replace("\\", "_").replace(":", "_").strip() or "src"
    if label in (".", ".."):
        # WORK/<label> would escape the work area (STATE/work/../..).
        eprint("init: invalid source label %r (refusing path escape)" % label)
        sys.exit(EXIT_USAGE)
    return os.path.abspath(path), label


def cmd_init(args):
    state_dir = os.path.abspath(args.state)
    # SEC-R02-04: refuse a Photos library before creating STATE/log/lock, so a
    # refusal leaves zero residue inside the bundle. photos_hit is realpath-
    # aware (shared medialib helper), covering symlink/case/NFC aliases.
    if photos_hit(state_dir):
        eprint("init: refusing state inside a Photos library (*.photoslibrary): %s"
               % state_dir)
        sys.exit(EXIT_USAGE)
    # Preserve the locked-state contract (exit 8) before argument validation,
    # but read-only: no directory/lock is created until every path is checked.
    _refuse_live_lock(state_dir)
    if not args.source:
        eprint("init: at least one --source PATH[=LABEL] is required")
        sys.exit(EXIT_USAGE)
    if not args.dest:
        eprint("init: --dest is required")
        sys.exit(EXIT_USAGE)
    dest_raw = os.path.abspath(args.dest)
    if photos_hit(dest_raw):
        eprint("init: refusing dest inside a Photos library: %s" % dest_raw)
        sys.exit(EXIT_USAGE)
    work_mode = args.work_mode or "in-place"  # P-U1: no working-area copy by default
    if work_mode == "move":  # #525: move is an alias of in-place
        work_mode = "in-place"
    if work_mode not in ("copy", "in-place"):
        eprint("init: --work-mode must be copy, in-place or move")
        sys.exit(EXIT_USAGE)
    sources = []
    for s in args.source:
        path, label = parse_source_arg(s)
        if not os.path.exists(path):
            eprint("init: source does not exist: %s" % path)
            sys.exit(EXIT_USAGE)
        if photos_hit(path):
            eprint("refusing: source is inside a Photos library (*.photoslibrary): %s\n"
                   "export originals first (Photos: File > Export > Export Unmodified "
                   "Original + Export IPTC as XMP, or osxphotos export)" % path)
            sys.exit(EXIT_USAGE)
        path = os.path.realpath(path)  # canonical stored config path (symlink alias)
        kind = source_kind(path)
        if work_mode == "in-place" and kind == "archive":
            eprint("init: archive sources need --work-mode copy: %s" % path)
            sys.exit(EXIT_USAGE)
        if any(_label_key(x["label"]) == _label_key(label) for x in sources):
            eprint("init: duplicate source label %r" % label)
            sys.exit(EXIT_USAGE)
        sources.append({"label": label, "path": path, "kind": kind})
    dest = os.path.realpath(dest_raw)
    work = os.path.realpath(os.path.abspath(args.work) if args.work
                            else os.path.join(state_dir, "work"))
    # section 7.2: WORK, STATE and DEST must not be inside a source or each other
    # (except WORK under STATE, the default). SEC-R02-05 compares canonical
    # paths (realpath + NFC + casefold) so symlink/case/NFC aliases cannot
    # bypass containment or the source read-only invariant.
    for name, p in (("work", work), ("dest", dest)):
        for s in sources:
            if _path_inside(p, s["path"]):
                eprint("init: %s (%s) is inside source %s: refusing" % (name, p, s["path"]))
                sys.exit(EXIT_USAGE)
            if _path_inside(s["path"], p):
                if not (name == "dest" and os.path.exists(p)):
                    eprint("init: source %s is inside %s (%s): refusing"
                           % (s["path"], name, p))
                    sys.exit(EXIT_USAGE)
        if photos_hit(p):
            eprint("init: refusing %s inside a Photos library: %s" % (name, p))
            sys.exit(EXIT_USAGE)
    for s in sources:
        if _path_inside(state_dir, s["path"]):
            eprint("init: state (%s) is inside source %s: refusing"
                   % (state_dir, s["path"]))
            sys.exit(EXIT_USAGE)
        if _path_inside(s["path"], state_dir):
            eprint("init: source %s is inside state (%s): refusing"
                   % (s["path"], state_dir))
            sys.exit(EXIT_USAGE)
    references = []
    for r in (args.reference or []):
        raw_r = os.path.abspath(r)
        if photos_hit(raw_r):
            eprint("refusing: reference is inside a Photos library (*.photoslibrary): %s\n"
                   "export originals first (Photos: File > Export > Export Unmodified "
                   "Original + Export IPTC as XMP, or osxphotos export)" % r)
            sys.exit(EXIT_USAGE)
        references.append(os.path.realpath(raw_r))
    for a, b in (("state", state_dir), ("work", work), ("dest", dest)):
        for c, d in (("state", state_dir), ("work", work), ("dest", dest)):
            if a < c:
                if _path_inside(b, d) or _path_inside(d, b):
                    if not (a == "state" and c == "work"
                            and _path_inside(work, state_dir)
                            and _norm_path_key(work) != _norm_path_key(state_dir)):
                        eprint("init: %s (%s) and %s (%s) overlap: refusing" % (a, b, c, d))
                        sys.exit(EXIT_USAGE)
    skips = args.skip or []
    for s in skips:
        if s not in STAGES:
            eprint("init: unknown stage %r (stages: %s)" % (s, ", ".join(STAGES)))
            sys.exit(EXIT_USAGE)
        if s == "organize":
            eprint("init: organize cannot be skipped (it creates DEST)")
            sys.exit(EXIT_USAGE)
    with_declutter = bool(getattr(args, "with_declutter", False))
    tz = args.tz or "local"
    if tz != "local":
        try:
            if ml is not None:
                ml.tzinfo(tz)
            else:
                from zoneinfo import ZoneInfo
                ZoneInfo(tz)
        except Exception as exc:
            eprint("init: %s" % exc)
            sys.exit(EXIT_USAGE)
    budget = getattr(args, "max_new_bytes", None)
    takeout_trash = getattr(args, "takeout_trash", None) or "exclude"
    cfg = {"sources": sources,
           "work": work if work_mode == "copy" else None,
           "work_mode": work_mode,
           "dest": dest, "dest_existed": False,
           "references": references,
           "tz": tz, "min_age_minutes": float(args.min_age if args.min_age is not None else 10),
           "takeout_trash": takeout_trash,
           "stages_selected": [s for s in STAGES if s not in skips
                               and (s not in OPTIONAL_STAGES or with_declutter)],
           "skills_dirs": [os.path.abspath(d) for d in (args.skills_dir or [])]}
    if budget is not None:
        cfg["convert_budget_bytes"] = parse_size_arg(budget, "--max-new-bytes")
    from datetime import datetime, timezone
    state = {"schema": SCHEMA, "tool": TOOL, "version": VERSION,
             "stage_order": STAGE_ORDER,
             "created": datetime.now(timezone.utc).isoformat(timespec="seconds"),
             "updated": datetime.now(timezone.utc).isoformat(timespec="seconds"),
             "config": cfg, "siblings": {}, "tool_versions": tool_versions(),
             "stages": {}, "warnings": []}
    for s in STAGES:
        if s in OPTIONAL_STAGES and not with_declutter:
            continue  # default flow is byte-identical: optional stage absent
        if s in skips:
            state["stages"][s] = {"status": "skipped",
                                  "skip": {"at": time.strftime("%Y-%m-%dT%H:%M:%S"),
                                           "reason": "skipped at init"}}
        else:
            state["stages"][s] = {"status": "todo"}
    # P-U1: in-place mode works directly on the given folders; there is
    # nothing to copy, so intake is recorded skipped (the user's decision).
    if work_mode == "in-place":
        state["stages"]["intake"] = {"status": "skipped",
                                     "skip": {"at": time.strftime("%Y-%m-%dT%H:%M:%S"),
                                              "reason": "work-mode in-place: sources are "
                                                        "already a disposable copy"}}
    elif "intake" not in skips:
        state["stages"]["intake"] = {"status": "todo"}
    # every selected stage's sibling must exist now (section 5.2)
    for stage in cfg["stages_selected"]:
        if stage == "intake":
            continue
        skill = STAGE_SKILL[stage]
        extra = cfg["skills_dirs"]
        skill_dir = find_skill(skill, extra)
        if skill_dir is None:
            eprint("missing: %s (stage %s)\n"
                   "install: ./install.sh --agent <client> --skill %s\n"
                   "   or (Claude Code): /plugin install %s@romualdoag-public-skills\n"
                   "   or skip the stage: consolidate.py init ... --skip %s"
                   % (skill, stage, skill, skill, stage))
            sys.exit(EXIT_SIBLING)
        _name, ver = read_frontmatter(os.path.join(skill_dir, "SKILL.md"))
        state["siblings"][skill] = {"dir": skill_dir, "version": ver or "?"}
    # #525: total forecast before any change; an insufficient disk is refused
    # here with per-volume numbers, leaving STATE/DEST/WORK uncreated.
    fc = space_forecast(state)
    if any(v["shortfall"] > 0 for v in fc["volumes"]):
        eprint(format_space_forecast(fc, exact=False))
        eprint("init: not enough space for the selected flow; refusing before any change")
        sys.exit(EXIT_SPACE)
    state["space_forecast"] = {"exact": False, "volumes": fc["volumes"]}
    # Path validation (and sibling discovery) finished: only now create STATE,
    # log and lock, then DEST/WORK and the state file.
    os.makedirs(state_dir, exist_ok=True)
    os.makedirs(os.path.join(state_dir, "log"), exist_ok=True)
    info = acquire_lock(state_dir)
    try:
        dest_existed = os.path.isdir(dest) and bool(os.listdir(dest))
        if dest_existed:
            print("note: DEST exists and is non-empty: it becomes a dedup --reference "
                  "(it never loses a file)")
        else:
            os.makedirs(dest, exist_ok=True)
        if work_mode == "copy":
            os.makedirs(work, exist_ok=True)
        cfg["dest_existed"] = dest_existed
        state["_state_dir"] = state_dir
        save_state(state_dir, state)
        mode_note = ("move/in-place: the given folders are changed directly"
                     if work_mode == "in-place" else
                     "copy: verified copies into WORK; sources stay read-only")
        print("initialized %s (work_mode=%s [%s], dest_existed=%s)"
              % (state_dir, work_mode, mode_note, dest_existed))
        print(format_space_forecast(
            {"volumes": [dict(v, shortfall=0) for v in fc["volumes"]]}, exact=False))
    finally:
        release_lock(state_dir, info)


# ----------------------------------------------------------------- doctor

def cmd_doctor(args):
    state_dir = os.path.abspath(args.state)
    state = load_state(state_dir)
    state["_state_dir"] = state_dir
    cfg = state["config"]
    info = acquire_lock(state_dir)
    try:
        stages = [s for s in cfg["stages_selected"] if s != "intake"]
        if args.install and not args.yes:
            eprint("doctor: --install needs --yes (ask the user first)")
            sys.exit(EXIT_USAGE)
        by_skill, merged = {}, {"tools": {}, "notes": [], "prerequisite_steps": [],
                                "manual_steps": [], "install_blocked": False,
                                "install_required": "", "install_all": ""}
        doctor_ran = False
        stages_skipped = []
        indeterminate = False
        for stage in stages:
            skill = STAGE_SKILL[stage]
            skill_dir = find_skill(skill, cfg.get("skills_dirs", []))
            if skill_dir is None:
                indeterminate = True
                stages_skipped.append({"stage": stage, "skill": skill,
                                       "reason": "sibling skill not found"})
                merged["notes"].append("doctor skipped %s: sibling skill not found" % skill)
                continue
            doctor = os.path.join(skill_dir, "scripts", "check_prereqs.sh")
            if not os.path.isfile(doctor):
                indeterminate = True
                stages_skipped.append({"stage": stage, "skill": skill,
                                       "reason": "check_prereqs.sh not found"})
                merged["notes"].append("doctor skipped %s: check_prereqs.sh not found" % skill)
                continue
            # No bash on native Windows (no Git Bash/WSL): record the failure
            # and fail closed instead of a traceback or a vacuous required_ok.
            try:
                proc = subprocess.run([BASH, doctor, "--json"], stdout=subprocess.PIPE,
                                      stderr=subprocess.PIPE, universal_newlines=True,
                                      errors="replace", timeout=600)
            except OSError as exc:
                note = ("doctor could not run (%s): native Windows without Git Bash/WSL" % exc)
                by_skill[skill] = {"tools": [], "notes": [note]}
                indeterminate = True
                stages_skipped.append({"stage": stage, "skill": skill,
                                       "reason": "doctor could not run"})
                continue
            try:
                data = json.loads(proc.stdout or "")
            except ValueError:
                data = None
            if (not isinstance(data, dict) or not isinstance(data.get("tools"), list)
                    or not data["tools"] or proc.returncode not in (0, 1)):
                note = "doctor returned no valid tool report (rc=%d)" % proc.returncode
                entry = data if isinstance(data, dict) else {}
                entry = dict(entry)
                entry["tools"] = entry.get("tools") if isinstance(entry.get("tools"), list) else []
                notes = list(entry.get("notes") or []) if isinstance(entry.get("notes"), list) else []
                notes.append(note)
                entry["notes"] = notes
                by_skill[skill] = entry
                indeterminate = True
                stages_skipped.append({"stage": stage, "skill": skill,
                                       "reason": note})
                continue
            by_skill[skill] = data
            doctor_ran = True
            for t in data.get("tools", []):
                name = t.get("name")
                cur = merged["tools"].get(name)
                rank = {"ok": 0, "unknown": 1, "missing": 2}
                if cur is None or rank.get(t.get("status"), 0) > rank.get(cur.get("status"), 0):
                    merged["tools"][name] = dict(t)
                    if cur is not None:
                        merged["tools"][name]["purpose"] = cur.get("purpose", "") + "; " + \
                            t.get("purpose", "")
                else:
                    if t.get("purpose") and t["purpose"] not in cur.get("purpose", ""):
                        cur["purpose"] = (cur.get("purpose", "") + "; " + t["purpose"]).strip("; ")
                if t.get("level") == "required":
                    merged["tools"][name]["level"] = "required"
            for key in ("notes", "prerequisite_steps", "manual_steps"):
                for item in data.get(key, []) or []:
                    if item not in merged[key]:
                        merged[key].append(item)
            if data.get("install_blocked"):
                merged["install_blocked"] = True
            for key in ("install_required", "install_all"):
                val = data.get(key) or ""
                if val and val not in merged[key]:
                    merged[key] = (merged[key] + "\n" + val).strip()
        merged_tools = sorted(merged["tools"].values(), key=lambda t: t.get("name", ""))
        required_ok = (doctor_ran and not indeterminate and bool(merged_tools)
                       and all(t.get("status") == "ok" for t in merged_tools
                               if t.get("level") == "required"))
        doc = {"required_ok": required_ok, "doctor_ran": doctor_ran,
               "stages_skipped": stages_skipped, "by_skill": by_skill,
               "tools": merged_tools, "notes": merged["notes"],
               "prerequisite_steps": merged["prerequisite_steps"],
               "manual_steps": merged["manual_steps"],
               "install_blocked": merged["install_blocked"],
               "install_required": merged["install_required"],
               "install_all": merged["install_all"]}
        if args.install:
            if not doctor_ran or indeterminate:
                eprint("doctor: no valid doctor report; refusing --install "
                       "(cannot verify prerequisites)")
                sys.exit(1)
            for stage in stages:
                skill = STAGE_SKILL[stage]
                skill_dir = find_skill(skill, cfg.get("skills_dirs", []))
                if skill_dir is None:
                    continue
                doctor = os.path.join(skill_dir, "scripts", "check_prereqs.sh")
                argv = [BASH, doctor, "--install", "--yes"] + (["--all"] if args.all else [])
                proc = run_sibling(state, "doctor", argv, log_note=skill)
                print(proc.stdout or "")
            # re-check without holding this lock twice (release; the recursive
            # call re-acquires; the outer finally then no-ops on the gone file)
            save_state(state_dir, state)
            release_lock(state_dir, info)
            args.install = False
            cmd_doctor(args)
            return
        if args.json:
            print(json.dumps(doc, indent=2, sort_keys=True))
        else:
            print("combined doctor: %d tools, required_ok=%s"
                  % (len(merged_tools), required_ok))
            for t in merged_tools:
                print("  %-14s %-8s %-8s %s" % (
                    t.get("name"), t.get("level"), t.get("status"), t.get("purpose", "")))
            if merged["notes"]:
                print("notes:")
                for n in merged["notes"]:
                    print("  - %s" % n)
            if merged["install_required"]:
                print("install_required:\n%s" % merged["install_required"])
            if merged["manual_steps"]:
                print("manual_steps (shown, never run):")
                for m in merged["manual_steps"]:
                    print("  - %s" % m)
        save_state(state_dir, state)
        if not required_ok:
            sys.exit(1)
    finally:
        release_lock(state_dir, info)


# ----------------------------------------------------------------- skip / rescan

def cmd_skip(args):
    state_dir = os.path.abspath(args.state)
    state = load_state(state_dir)
    state["_state_dir"] = state_dir
    info = acquire_lock(state_dir)
    try:
        stage = args.stage
        if stage not in STAGES:
            eprint("skip: unknown stage %r" % stage)
            sys.exit(EXIT_USAGE)
        if stage == "organize":
            eprint("skip: organize cannot be skipped (it creates DEST)")
            sys.exit(EXIT_USAGE)
        if not args.reason:
            eprint("skip: --reason TEXT is required (a skip is a recorded user decision)")
            sys.exit(EXIT_USAGE)
        if stage in OPTIONAL_STAGES and not stage_in_flow(state, stage):
            eprint("skip: %s is not enabled in this state; re-init with --with-%s "
                   "to enable the optional stage" % (stage, stage))
            sys.exit(EXIT_USAGE)
        idx = STAGES.index(stage)
        for later in STAGES[idx + 1:]:
            if stage_status(state, later) in ("applied", "applied-with-refusals", "done") \
                    or (later in UNDO_ORDER and stage_journal_info(state, later)["has_work"]):
                eprint("skip: stage %s is already applied; undo it (and every later "
                       "applied stage) first" % later)
                sys.exit(EXIT_USAGE)
        prior = stage_status(state, stage)
        has_work = stage in UNDO_ORDER and stage_journal_info(state, stage)["has_work"]
        rec = state["stages"].setdefault(stage, {})
        skip = {"at": time.strftime("%Y-%m-%dT%H:%M:%S"), "reason": args.reason}
        if prior in ("applied", "applied-with-refusals"):
            skip["was_applied"] = prior
        elif has_work:
            skip["was_applied"] = prior or "applied-with-refusals"
        elif prior == "skipped":
            old_skip = rec.get("skip") or {}
            if old_skip.get("was_applied"):
                skip["was_applied"] = old_skip["was_applied"]
        rec["skip"] = skip
        set_status(state, stage, "skipped")
        save_state(state_dir, state)
        print("%s skipped (%s)" % (stage, args.reason))
    finally:
        release_lock(state_dir, info)


def cmd_accept(args):
    """Record the user's decision to continue after a partial refusal (exit 3)."""
    state_dir = os.path.abspath(args.state)
    state = load_state(state_dir)
    state["_state_dir"] = state_dir
    info = acquire_lock(state_dir)
    try:
        stage = args.stage
        if stage not in STAGES:
            eprint("accept: unknown stage %r" % stage)
            sys.exit(EXIT_USAGE)
        if stage_status(state, stage) != "applied-with-refusals":
            eprint("accept: stage %s is not awaiting a partial-refusal decision "
                   "(status=%s)" % (stage, stage_status(state, stage)))
            sys.exit(EXIT_USAGE)
        rec = state["stages"].setdefault(stage, {})
        rec["decisions"] = rec.get("decisions", []) + [
            {"at": time.strftime("%Y-%m-%dT%H:%M:%S"),
             "question": "partial_refusals", "answer": "continue"}]
        save_state(state_dir, state)
        print("%s refusals accepted; recorded decision to continue" % stage)
    finally:
        release_lock(state_dir, info)


def cmd_rescan(args):
    state_dir = os.path.abspath(args.state)
    apply_quiet(args)
    state = load_state(state_dir)
    state["_state_dir"] = state_dir
    info = acquire_lock(state_dir)
    try:
        stage = args.stage
        if stage not in STAGES:
            eprint("rescan: unknown stage %r" % stage)
            sys.exit(EXIT_USAGE)
        if stage == "intake" and _intake_inplace(state):
            _intake_inplace_noop(state)
            save_state(state_dir, state)
            return
        idx = STAGES.index(stage)
        for later in STAGES[idx:]:
            if stage_undoable(state, later) or stage_status(state, later) == "done":
                if later != stage:
                    eprint("rescan: stage %s is already applied; undo it (and every "
                           "later applied stage) first" % later)
                    sys.exit(EXIT_USAGE)
                if stage_status(state, stage) == "applied-with-refusals":
                    eprint("rescan: stage %s applied with refusals; accept %s to continue, "
                           "retry the same apply token, or undo --to %s first"
                           % (stage, stage, stage))
                elif stage_journal_info(state, stage)["has_work"]:
                    counts = stage_journal_info(state, stage)["counts"]
                    eprint("rescan: stage %s has partial applied work in its journal%s; "
                           "retry the same apply token or undo --to %s first"
                           % (stage, (" (%s)" % format_counts(counts)) if counts else "",
                              stage))
                else:
                    eprint("rescan: stage %s is already applied; undo --to %s first"
                           % (stage, stage))
                sys.exit(EXIT_USAGE)
        if stage in ("intake",):
            check_stage_opts(stage, args.opts or [])
            tt_mode = _intake_takeout_trash(args.opts or [])
            if tt_mode is not None:
                state["config"]["takeout_trash"] = tt_mode
            do_scan_intake(state, _intake_jobs(args.opts or []))
        elif stage == "repair":
            check_stage_opts(stage, args.opts or [])
            do_scan_repair(state, _repair_jobs(args.opts or []))
        else:
            do_scan_sibling(state, stage, args.opts or [])
        emit_space_forecast(state, exact=True, save=False)
        save_state(state_dir, state)
    finally:
        release_lock(state_dir, info)


def apply_quiet(args):
    """`--quiet`: silence our own + every child's stderr progress via the env.

    The env is inherited by every sibling subprocess, so helper-based progress
    lines vanish without touching any sibling argv (no sibling parses --quiet
    yet; when they do, argv forwarding can be added). stdout (tokens, dry-run
    text, plans) is never affected.
    """
    if getattr(args, "quiet", False):
        os.environ["MEDIA_QUIET"] = "1"


# ----------------------------------------------------------------- scan / dry-run / apply dispatch

def cmd_scan(args):
    state_dir = os.path.abspath(args.state)
    apply_quiet(args)
    state = load_state(state_dir)
    state["_state_dir"] = state_dir
    info = acquire_lock(state_dir)
    try:
        stage = args.stage
        if stage not in STAGES:
            eprint("scan: unknown stage %r" % stage)
            sys.exit(EXIT_USAGE)
        if stage == "intake" and _intake_inplace(state):
            _intake_inplace_noop(state)
            save_state(state_dir, state)
            return
        if stage_status(state, stage) in ("applied", "applied-with-refusals", "done") \
                or stage_journal_info(state, stage)["has_work"]:
            st = stage_status(state, stage)
            if st == "applied-with-refusals":
                eprint("scan: stage %s applied with refusals; accept %s to continue, "
                       "retry the same apply token, or undo --to %s first"
                       % (stage, stage, stage))
            elif stage_journal_info(state, stage)["has_work"] and st not in ("applied", "done"):
                counts = stage_journal_info(state, stage)["counts"]
                eprint("scan: stage %s has partial applied work in its journal%s; "
                       "retry the same apply token or undo --to %s first"
                       % (stage, (" (%s)" % format_counts(counts)) if counts else "",
                          stage))
            else:
                eprint("scan: stage %s is already applied; undo --to %s first" % (stage, stage))
            sys.exit(EXIT_USAGE)
        # section 3.3: warn when the previous output changed under our feet
        idx = STAGES.index(stage)
        if idx > 0:
            prev = STAGES[idx - 1]
            out_fg = state["stages"].get(prev, {}).get("apply", {}).get("output_fingerprint")
            if out_fg and out_fg != input_fingerprint(stage_roots(state, stage),
                                                       include_takeout_trash(state)):
                msg = inputs_changed_warning(state, stage, prev)
                eprint("warning: " + msg)
                state.setdefault("warnings", []).append(
                    {"at": time.strftime("%Y-%m-%dT%H:%M:%S"), "message": msg})
        if stage == "intake":
            check_stage_opts(stage, args.opts or [])
            tt_mode = _intake_takeout_trash(args.opts or [])
            if tt_mode is not None:
                state["config"]["takeout_trash"] = tt_mode
            do_scan_intake(state, _intake_jobs(args.opts or []))
        elif stage == "repair":
            check_stage_opts(stage, args.opts or [])
            do_scan_repair(state, _repair_jobs(args.opts or []))
        else:
            do_scan_sibling(state, stage, args.opts or [])
        emit_space_forecast(state, exact=True, save=False)
        save_state(state_dir, state)
    finally:
        release_lock(state_dir, info)


def cmd_dryrun(args):
    state_dir = os.path.abspath(args.state)
    apply_quiet(args)
    state = load_state(state_dir)
    state["_state_dir"] = state_dir
    info = acquire_lock(state_dir)
    try:
        stage = args.stage
        if stage not in STAGES:
            eprint("dry-run: unknown stage %r" % stage)
            sys.exit(EXIT_USAGE)
        if stage == "intake" and _intake_inplace(state):
            _intake_inplace_noop(state)
            save_state(state_dir, state)
            return
        if stage_status(state, stage) in ("applied", "applied-with-refusals", "done"):
            eprint("dry-run: stage %s is already applied" % stage)
            sys.exit(EXIT_USAGE)
        if stage == "intake":
            if not check_fresh(state, stage):
                save_state(state_dir, state)
                sys.exit(EXIT_STALE)
            do_dryrun_intake(state)
        elif stage == "repair":
            if not check_fresh(state, stage):
                save_state(state_dir, state)
                sys.exit(EXIT_STALE)
            do_dryrun_repair(state)
        else:
            do_dryrun_sibling(state, stage, args.opts or [])
        save_state(state_dir, state)
    finally:
        release_lock(state_dir, info)


def cmd_apply(args):
    state_dir = os.path.abspath(args.state)
    apply_quiet(args)
    state = load_state(state_dir)
    state["_state_dir"] = state_dir
    info = acquire_lock(state_dir)
    try:
        stage = args.stage
        if stage not in STAGES:
            eprint("apply: unknown stage %r" % stage)
            sys.exit(EXIT_USAGE)
        if stage == "intake" and _intake_inplace(state):
            _intake_inplace_noop(state)
            save_state(state_dir, state)
            return
        if not args.confirm:
            eprint("apply: --confirm TOKEN is required (only an explicit yes applies)")
            sys.exit(EXIT_TOKEN)
        if getattr(args, "max_new_bytes", None) is not None:
            budget = parse_size_arg(args.max_new_bytes, "--max-new-bytes")
            if stage != "convert":
                eprint("apply: --max-new-bytes is only supported for stage convert")
                sys.exit(EXIT_USAGE)
            b = (state["stages"].get("convert") or {}).get("convert_batch") or {}
            if not b:
                eprint("apply: run dry-run convert --max-new-bytes first")
                sys.exit(EXIT_USAGE)
            if b.get("budget") != budget:
                eprint("apply: --max-new-bytes %d does not match the dry-run batch "
                       "budget %s; re-run dry-run" % (budget, b.get("budget")))
                sys.exit(EXIT_TOKEN)
        if stage_status(state, stage) in ("applied", "done"):
            eprint("apply: stage %s is already applied" % stage)
            sys.exit(EXIT_USAGE)
        ok, prev = prev_stages_ok(state, stage)
        if not ok:
            eprint("apply: previous stage %s is not applied|skipped|done; refusing" % prev)
            sys.exit(EXIT_TOKEN)
        if stage in STAGES and state["stages"].get(stage, {}).get("status") not in \
                ("dry-run", "scanned", "failed", "stale", "applied-with-refusals"):
            eprint("apply: run scan and dry-run for %s first" % stage)
            sys.exit(EXIT_TOKEN)
        if not apply_resume_ok(state, stage, args.confirm) \
                and not check_fresh(state, stage):
            save_state(state_dir, state)
            sys.exit(EXIT_STALE)
        _rec = state["stages"].get(stage, {})
        if stage == "convert" and _rec.get("convert_batch"):
            check_space(state, stage,
                        needs=_convert_batch_needs(state, _rec["convert_batch"]))
        else:
            check_space(state, stage)
        check_token(state, stage, args.confirm)
        if stage == "intake":
            jobs = args.jobs if args.jobs is not None else 1
            if jobs < 1:
                eprint("--jobs must be >= 1 (1 = serial)")
                sys.exit(EXIT_USAGE)
            do_apply_intake(state, jobs)
        elif getattr(args, "jobs", None) is not None:
            eprint("--jobs is only supported for stage intake "
                   "(sibling stages take their own scan flags)")
            sys.exit(EXIT_USAGE)
        elif stage == "repair":
            do_apply_repair(state)
        else:
            do_apply_sibling(state, stage)
        save_state(state_dir, state)
    finally:
        release_lock(state_dir, info)


# ----------------------------------------------------------------- status / next / report

def shareable_summary(state):
    """Counts only: no filenames, folder names, dates, GPS or labels (section 7.6)."""
    out = {"tool": TOOL, "version": VERSION, "stages": {}}
    for stage in STAGES:
        if not stage_in_flow(state, stage):
            continue
        rec = state["stages"].get(stage, {})
        info = {"status": rec.get("status", "todo")}
        scan = rec.get("scan", {})
        if isinstance(scan.get("counts"), dict):
            info["counts"] = scan["counts"]
        if rec.get("apply", {}).get("counts"):
            info["applied_counts"] = {k: v for k, v in rec["apply"]["counts"].items()}
        if stage in UNDO_ORDER:
            ji = stage_journal_info(state, stage)
            if ji["has_work"] and ji["counts"]:
                info["journal_counts"] = dict(ji["counts"])
                info["undoable"] = True
        if stage == "repair":
            rc = repair_journal_counts(state)
            info["repair_counts"] = rc
            info["fixed"] = rc["fixed"]
            info["failed"] = rc["failed"]
            info["manual"] = rc["manual"]
        out["stages"][stage] = info
    return out


def cmd_status(args):
    state_dir = os.path.abspath(args.state)
    state = load_state(state_dir)
    state["_state_dir"] = state_dir
    if args.json:
        if args.shareable:
            print(json.dumps(shareable_summary(state), indent=2, sort_keys=True))
        else:
            state = dict(state)
            stages = dict(state.get("stages") or {})
            for stage in UNDO_ORDER:
                ji = stage_journal_info(state, stage)
                if ji["has_work"] and ji["counts"]:
                    rec = dict(stages.get(stage) or {})
                    rec["journal_counts"] = dict(ji["counts"])
                    stages[stage] = rec
            state["stages"] = stages
            state.pop("_state_dir", None)
            print(json.dumps(state, indent=2, sort_keys=True))
        return
    if args.shareable:
        for stage in STAGES:
            if not stage_in_flow(state, stage):
                continue
            rec = state["stages"].get(stage, {})
            st = rec.get("status", "todo")
            extra = ""
            if stage in UNDO_ORDER:
                ji = stage_journal_info(state, stage)
                if ji["has_work"] and ji["counts"]:
                    extra = " (%s)" % format_counts(ji["counts"])
            print("%-10s %s%s" % (stage, st, extra))
        return
    print("state: %s  lock: %s" % (state_dir, lock_status(state_dir)))
    for stage in STAGES:
        if not stage_in_flow(state, stage):
            continue
        rec = state["stages"].get(stage, {})
        st = rec.get("status", "todo")
        extra = rec.get("scan", {}).get("counts", "")
        if stage in UNDO_ORDER and st not in ("applied", "undone"):
            ji = stage_journal_info(state, stage)
            if ji["has_work"]:
                extra = "partial: %s" % (format_counts((rec.get("apply") or {}).get("counts")
                                                       or ji["counts"]) or "?")
        print("%-10s %-20s %s" % (stage, st, extra))
    print("next: %s" % next_step(state))


def next_step(state):
    for stage in STAGES:
        if not stage_in_flow(state, stage):
            continue
        st = stage_status(state, stage)
        if st == "applied-with-refusals":
            if partial_accepted(state, stage):
                continue
            counts = (state["stages"].get(stage, {}).get("apply") or {}).get("counts")
            if not counts and stage in UNDO_ORDER:
                counts = stage_journal_info(state, stage)["counts"]
            extra = (" (%s)" % format_counts(counts)) if counts else ""
            return ("review %s refusals%s then accept %s (or undo --to %s)"
                    % (stage, extra, stage, stage))
        if st in ("applied", "skipped", "done"):
            continue
        if st == "failed" or (stage in UNDO_ORDER
                              and stage_journal_info(state, stage)["has_work"]):
            info = stage_journal_info(state, stage) if stage in UNDO_ORDER \
                else {"has_work": False, "counts": {}}
            if info["has_work"]:
                counts = (state["stages"].get(stage, {}).get("apply") or {}).get("counts") \
                    or info["counts"]
                extra = (" (%s)" % format_counts(counts)) if counts else ""
                return ("review %s partial work%s then retry the same apply token "
                        "or undo --to %s" % (stage, extra, stage))
        if st in ("todo", "failed", "stale"):
            return "scan %s" % stage
        if st == "scanned":
            if stage == "convert":
                budget = (state["stages"].get("convert") or {}).get("convert_budget_bytes")
                if budget:
                    return "dry-run convert --max-new-bytes %d" % budget
            return "dry-run %s" % stage
        if st == "dry-run":
            return "apply %s --confirm TOKEN (only after the user said yes)" % stage
    return "report (all stages applied or skipped)"


def cmd_next(args):
    state_dir = os.path.abspath(args.state)
    state = load_state(state_dir)
    state["_state_dir"] = state_dir
    print(next_step(state))


def _read_jsonl_records(path):
    out = []
    try:
        with open(path, encoding="utf-8") as fh:
            for line in fh:
                if line.strip():
                    try:
                        rec = json.loads(line)
                    except ValueError:
                        continue
                    if isinstance(rec, dict):
                        out.append(rec)
    except OSError:
        pass
    return out


def _video_ext_set():
    exts = getattr(ml, "VIDEO_EXT", None) if ml is not None else None
    if exts:
        return {("." + e.lower().lstrip(".")) for e in exts}
    return {".mp4", ".mov", ".avi", ".mkv", ".m4v", ".mpg", ".mpeg", ".wmv",
            ".flv", ".3gp", ".webm", ".ts", ".mts", ".m2ts"}


def backup_warning(state):
    """#667: safeguard when a flagged video was converted without its marker.

    Sensitive runs BEFORE convert now, so a flagged video that survives into
    convert is the `.nsfw` rename disposition: the marker must stay in the
    converted target name and in the backup original. This counts-only warning
    fires only when a converted output/backup recorded for a sensitive unit
    lost the `.nsfw` marker (a regression, never silent). Returns None in the
    normal case; never includes paths.
    """
    cconv = _read_jsonl_records(os.path.join(plan_dir(state, "convert"),
                                             "journal.jsonl"))
    if not cconv:
        return None
    csens = _read_jsonl_records(os.path.join(plan_dir(state, "sensitive"),
                                             "journal.jsonl"))
    if not csens:
        return None
    # Latest convert state per id; an undone item no longer owns its backup.
    last = {}
    for r in cconv:
        if r.get("id") is not None:
            last[r["id"]] = r
    by_src = {}
    for r in last.values():
        if r.get("op") != "convert" or r.get("status") != "done":
            continue
        src = r.get("src")
        if not src:
            continue
        backup = r.get("backup")
        target = r.get("target") or src
        if not backup or not os.path.isfile(backup):
            continue
        by_src[_norm_path_key(src)] = {"backup": backup, "target": target}
    if not by_src:
        return None
    # Live sensitive apply records (newest wins per dst, undo/purge clears).
    live = {}
    for r in csens:
        act = r.get("action")
        if act == "apply" and r.get("dst"):
            live[r["dst"]] = r
        elif act in ("undo", "purge") and r.get("dst"):
            live.pop(r["dst"], None)
    vex = _video_ext_set()
    units, backups = set(), set()
    for r in live.values():
        src = r.get("src") or ""
        dst = r.get("dst") or src
        ext = os.path.splitext(src or dst)[1].lower()
        if ext not in vex:
            continue
        conv = None
        for cand in (dst, src):
            if cand and _norm_path_key(cand) in by_src:
                conv = by_src[_norm_path_key(cand)]
                break
        if not conv:
            continue  # moved/quarantined out of the year folders: not converted
        if _has_nsfw_marker(os.path.basename(conv["target"])) \
                and _has_nsfw_marker(os.path.basename(conv["backup"])):
            continue  # marker preserved in output and backup: expected zero-work path
        units.add(r.get("unit") or src)
        backups.add(_norm_path_key(conv["backup"]))
    if not backups:
        return None
    return {"flagged_videos": len(units), "backup_originals": len(backups),
            "message": ("media-convert-backup holds original(s) of flagged videos whose "
                        "converted output/backup lost the sensitive marker (%d flagged "
                        "video(s), %d original(s))" % (len(units), len(backups)))}


def _has_nsfw_marker(name):
    if ml is not None and hasattr(ml, "has_nsfw_marker"):
        return bool(ml.has_nsfw_marker(name))
    low = str(name or "").lower()
    return ".nsfw." in low or low.endswith(".nsfw")


def _dir_usage(path):
    if not os.path.exists(path):
        return {"bytes": 0, "files": 0}
    total = files = 0
    for dirpath, dirnames, filenames in _walk_dirs(path):
        dirnames.sort()
        for name in sorted(filenames):
            full = os.path.join(dirpath, name)
            try:
                st = os.lstat(full)
            except OSError:
                continue
            if ml is not None and ml.link_kind(st):
                continue
            if stat.S_ISREG(st.st_mode):
                total += st.st_size
                files += 1
    return {"bytes": total, "files": files}


def space_used_report(state):
    """#525 item 6: space used by _duplicados, convert backup and WORK."""
    cfg = state.get("config") or {}
    dup_paths = []
    try:
        roots = work_roots(state)
    except Exception:
        roots = []
    for r in roots:
        cand = os.path.join(r, "_duplicados")
        if os.path.exists(cand):
            dup_paths.append(cand)
    dups = {"bytes": 0, "files": 0}
    for p in dup_paths:
        u = _dir_usage(p)
        dups["bytes"] += u["bytes"]
        dups["files"] += u["files"]
    backup = _dir_usage(convert_backup_dir(state)) if cfg.get("dest") else {"bytes": 0, "files": 0}
    work = {"bytes": 0, "files": 0}
    if cfg.get("work_mode") == "copy" and cfg.get("work"):
        work = _dir_usage(cfg["work"])
    return {
        "duplicates": dict(dups, how_to_free=(
            "after organize, run `consolidate.py release --state STATE --what duplicates` "
            "(own dry-run and confirm token; keeper resolved through the organize/convert "
            "journals, SHA-256 verified); this skill never deletes by hand or automatically")),
        "convert_backup": dict(backup, how_to_free=(
            "after the conversion is accepted, run "
            "`consolidate.py release --state STATE --what convert-backup` (own dry-run "
            "and confirm token) or delete the backup folder by hand; keep it while undo "
            "is still needed")),
        "working_area": dict(work, how_to_free=(
            "in copy mode, the working area can be deleted by hand after the final report "
            "and once undo is no longer needed; in move mode there is no working area")),
    }


def _release_audit(rec):
    """Counts-only audit of a recorded permanent release (#553)."""
    rel = rec.get("release") if isinstance(rec, dict) else None
    if not isinstance(rel, dict):
        return None
    files, nbytes = rel.get("released"), rel.get("bytes")
    if isinstance(files, bool) or isinstance(nbytes, bool):
        return None
    if isinstance(files, int) and isinstance(nbytes, int) and files >= 0 and nbytes >= 0:
        return {"released": files, "files": files, "bytes": nbytes}
    return None


def _released_total(state):
    """Top-level permanent-release audit (files/bytes + per-stage counts)."""
    by_stage, total_files, total_bytes = {}, 0, 0
    for stage in STAGES:
        info = _release_audit(state.get("stages", {}).get(stage, {}))
        if info:
            by_stage[stage] = info
            total_files += info["released"]
            total_bytes += info["bytes"]
    if not by_stage:
        return None
    return {"files": total_files, "bytes": total_bytes, "by_stage": by_stage}


def _find_takeout_trash_dirs(roots):
    found = []
    for root in roots:
        if not root:
            continue
        root = os.path.abspath(root)
        if not os.path.isdir(root):
            continue
        exts = ml.MEDIA_EXT if ml is not None else None
        skip = _trash_skip(root, False, found, exts)
        for _d, _dirs, _files in _walk_dirs(root, skip_dir=skip):
            pass
    return found


def takeout_trash_report(state):
    """#577: per-trash excluded/included counts for the final report."""
    cfg = state.get("config") or {}
    mode = takeout_trash_mode(state)
    if ml is None:
        return {"mode": mode, "excluded": mode == "exclude",
                "folders": 0, "files": 0, "dirs": []}
    try:
        roots = work_roots(state)
    except Exception:
        roots = []
    found = _find_takeout_trash_dirs(roots)
    if not found:
        found = _find_takeout_trash_dirs(
            [s.get("path") for s in cfg.get("sources", [])
             if isinstance(s.get("path"), str) and os.path.isdir(s.get("path"))])
    if not found:
        for st in (state.get("stages") or {}).values():
            tt = ((st or {}).get("scan") or {}).get("takeout_trash")
            if isinstance(tt, dict):
                found.extend(tt.get("dirs") or [])
    info = ml.takeout_trash_info(found, mode == "include")
    return {"mode": mode, "excluded": mode == "exclude",
            "folders": info["folders"], "files": info["files"],
            "dirs": info["dirs"]}


def shareable_report(state):
    """SEC-R02-06: shareable final report is an allowlist of status + counts.

    Free-form fields (skip_reason from `skip --reason`, social plan path/reason)
    and any path/name never appear here; the non-shareable report keeps them.
    """
    out = {"tool": TOOL, "version": VERSION, "stages": {}}
    for stage in STAGES:
        if not stage_in_flow(state, stage):
            continue
        rec = state["stages"].get(stage, {})
        info = {"status": rec.get("status", "todo")}
        scan = rec.get("scan", {})
        if isinstance(scan.get("counts"), dict):
            info["scan_counts"] = dict(scan["counts"])
        if isinstance(scan.get("classes"), dict):
            info["classes"] = dict(scan["classes"])
        social = scan.get("social")
        if isinstance(social, dict):
            sinfo = {}
            if isinstance(social.get("status"), str):
                sinfo["status"] = social["status"]
            for key in ("confirmed", "likely"):
                if isinstance(social.get(key), int) and not isinstance(social.get(key), bool):
                    sinfo[key] = social[key]
            if sinfo:
                info["social"] = sinfo
        if isinstance(rec.get("apply", {}).get("counts"), dict):
            info["apply_counts"] = dict(rec["apply"]["counts"])
        rel = _release_audit(rec)
        if rel:
            info["release"] = rel
        if stage_is_partial(state, stage, rec):
            info["partial"] = True
        if stage in UNDO_ORDER:
            ji = stage_journal_info(state, stage)
            if ji["has_work"] and ji["counts"]:
                info["journal_counts"] = dict(ji["counts"])
                info["undoable"] = True
        if stage == "repair":
            rc = repair_journal_counts(state)
            info["repair_counts"] = rc
            info["fixed"] = rc["fixed"]
            info["failed"] = rc["failed"]
            info["manual"] = rc["manual"]
        if rec.get("skip"):
            info["skipped"] = True
        if stage == "sensitive":
            warn = backup_warning(state)
            if warn:
                info["backup_warning"] = warn
        out["stages"][stage] = info
    warn = backup_warning(state)
    if warn:
        out["backup_warning"] = warn
    out["space_used"] = space_used_report(state)
    released = _released_total(state)
    if released:
        out["released"] = released
    tt = takeout_trash_report(state)
    out["trash"] = {"mode": tt["mode"], "excluded": tt["excluded"],
                    "folders": tt["folders"], "files": tt["files"]}
    return out


def stage_counts_for_report(state, stage):
    """Counts for the final report (never filenames)."""
    rec = state["stages"].get(stage, {})
    out = {"status": rec.get("status", "todo")}
    counts = rec.get("scan", {}).get("counts")
    if isinstance(counts, dict):
        out["scan_counts"] = counts
    if isinstance(rec.get("scan", {}).get("classes"), dict):
        out["classes"] = rec["scan"]["classes"]
    if isinstance(rec.get("scan", {}).get("social"), dict):
        out["social"] = rec["scan"]["social"]
    if isinstance(rec.get("apply", {}).get("counts"), dict):
        out["apply_counts"] = rec["apply"]["counts"]
    rel = _release_audit(rec)
    if rel:
        out["release"] = rel
    if stage_is_partial(state, stage, rec):
        out["partial"] = True
    if stage in UNDO_ORDER:
        ji = stage_journal_info(state, stage)
        if ji["has_work"] and ji["counts"]:
            if "apply_counts" not in out:
                out["apply_counts"] = dict(ji["counts"])
            out["journal_counts"] = dict(ji["counts"])
            out["undoable"] = True
    if rec.get("skip"):
        out["skip_reason"] = rec["skip"].get("reason")
    if stage == "repair":
        out["backup_root"] = (repair_backup_root(state)
                              if state.get("_state_dir") else REPAIR_BACKUP_ROOT)
        rc = repair_journal_counts(state)
        out["repair_counts"] = rc
        out["fixed"] = rc["fixed"]
        out["failed"] = rc["failed"]
        out["manual"] = rc["manual"]
    return out


def cmd_report(args):
    state_dir = os.path.abspath(args.state)
    state = load_state(state_dir)
    state["_state_dir"] = state_dir
    if args.shareable:
        print(json.dumps(shareable_report(state), indent=2, sort_keys=True))
        return
    cfg = state["config"]
    rep = {"tool": TOOL, "version": VERSION,
           "stages": {s: stage_counts_for_report(state, s) for s in STAGES
                      if stage_in_flow(state, s)}}
    rep["journals"] = {}
    for stage, sub in (("repair", "01-repair"), ("dedup", "02-dedup"),
                       ("organize", "03-organize"),
                       ("sensitive", PLAN_SUBDIR["sensitive"]),
                       ("declutter", PLAN_SUBDIR["declutter"]),
                       ("convert", PLAN_SUBDIR["convert"])):
        if not stage_in_flow(state, stage):
            continue
        pdir = os.path.join(state_dir, "plans", sub)
        if stage == "repair":
            names = ("journal.jsonl", "repair-plan.json", "dryrun.txt")
        else:
            names = ("journal.jsonl", "mapping.csv", "plan.json")
        if stage == "dedup":
            names += ("social/social_plan.json", "social/social_review.csv",
                      "social/journal.jsonl", "social/mapping.csv")
        for name in names:
            cand = os.path.join(pdir, name)
            if os.path.isfile(cand):
                rep["journals"].setdefault(stage, []).append(
                    os.path.join("plans", sub, name))
    undo_chain = "declutter (optional) -> " if "declutter" in state.get("stages", {}) else ""
    rep["undo"] = ("undo --to STAGE reverses convert -> " + undo_chain +
                   "sensitive -> organize -> dedup "
                   "-> repair (the dedup step also restores _social_stamp/ via "
                   "social_undo.py; repair is last, its journal removes only the "
                   "*_fixed.* files it created)")
    warn = backup_warning(state)
    if warn:
        rep["stages"]["sensitive"]["backup_warning"] = warn
        rep["backup_warning"] = warn
    n_first, first_rel = repair_exclude_list(state)
    if n_first:
        rep["repair_first"] = {
            "count": n_first, "list": first_rel,
            "hint": "rescan dedup/organize/sensitive/convert with "
                    "--exclude-list %s to hold the broken files out (repair-first, explicit)" % first_rel}
    samples = repair_decode_samples(state)
    if samples:
        rep["stages"]["repair"]["decode_samples"] = samples
    rep["space_used"] = space_used_report(state)
    released = _released_total(state)
    if released:
        rep["released"] = released
    rep["takeout_trash"] = takeout_trash_report(state)
    rep["cleanup_by_hand"] = [cfg.get("work"), "WORK/<label>/_duplicados",
                              "WORK/<label>/_social_stamp",
                              "media-convert-backup next to DEST"]
    if "declutter" in state.get("stages", {}):
        rep["cleanup_by_hand"].append("DEST/_declutter")
    rep["deleted"] = ("nothing is deleted unless the user explicitly chooses delete "
                      "for exact copies, confirmed supported-network stamps or "
                      "owner-approved declutter junk units "
                      "(dry-run list + explicit confirm token)")
    print(json.dumps(rep, indent=2, sort_keys=True))


# ----------------------------------------------------------------- release

def _release_sibling_token(stdout):
    for line in (stdout or "").splitlines():
        if "confirmation token:" in line.lower():
            tail = line.split(":", 1)[1].strip()
            if tail:
                return tail.split()[0]
    return None


def _release_candidate_paths(stdout):
    paths = []
    for line in (stdout or "").splitlines():
        s = line.strip()
        if s.startswith("[") and "] " in s:
            rest = s.split("] ", 1)[1].strip()
            if rest:
                paths.append(rest)
    return paths


def _release_paths_bytes(paths):
    total = 0
    for p in paths:
        try:
            total += os.path.getsize(p)
        except OSError:
            pass
    return total


def _journal_moves(path):
    """{norm(src): dst} from one journal (apply arms, undo/purge disarm)."""
    moves = {}
    for r in _read_jsonl_records(path):
        act = r.get("action")
        if act == "apply" and r.get("src") and r.get("dst"):
            # #668 review: declutter journals write an intent record (status
            # "moving") before the move; skip it when the destination was
            # never created (orphan intent after a kill), otherwise keep it.
            if r.get("status") == "moving" and not os.path.lexists(r["dst"]):
                continue
            moves[os.path.normcase(os.path.abspath(r["src"]))] = r["dst"]
        elif act in ("undo", "purge") and r.get("dst"):
            gone = os.path.normcase(os.path.abspath(r["dst"]))
            for k, v in list(moves.items()):
                if os.path.normcase(os.path.abspath(v)) == gone:
                    del moves[k]
    return moves


def _organize_moves(state):
    """{norm(src): dst} from the organize journal (apply arms, undo disarms)."""
    return _journal_moves(undo_journal_path(state, "organize"))


def _resolve_moves(path, moves_list):
    """Follow a path through successive journals (organize -> sensitive -> declutter)."""
    cur = path
    for moves in moves_list:
        cur = moves.get(os.path.normcase(os.path.abspath(cur)), cur)
    return cur


def _convert_release_view(state):
    """(latest convert records, release states) from the convert journal.

    Release states are keyed by str(id) and include the legacy consolidate
    release.jsonl file so old states stay readable after the unified release.
    """
    cjournal = os.path.join(plan_dir(state, "convert"), "journal.jsonl")
    latest, rel = {}, {}
    for r in _read_jsonl_records(cjournal):
        rid = r.get("id")
        op = r.get("op")
        if rid is None:
            continue
        rid_s = str(rid)
        if op == "convert" and r.get("status") in (
                "done", "rejected", "refused", "failed", "kept"):
            latest[rid_s] = r
            rel.pop(rid_s, None)
        elif op == "undo" and r.get("status") == "undone":
            latest.pop(rid_s, None)
            rel.pop(rid_s, None)
        elif op == "release" and r.get("status") in ("releasing", "released"):
            rel[rid_s] = r
    legacy = os.path.join(plan_dir(state, "convert"), "release.jsonl")
    for r in _read_jsonl_records(legacy):
        if r.get("op") == "release" and r.get("id") is not None \
                and r.get("status") in ("releasing", "released"):
            rel[str(r["id"])] = r
    return latest, rel


def _convert_is_released(rec, rel):
    rst = rel.get(str(rec.get("id")))
    if not rst:
        return False
    if rst.get("status") == "released":
        return True
    if rst.get("status") == "releasing":
        backup = rec.get("backup")
        return not (backup and os.path.isfile(backup))
    return False


def _dedup_keeper_entries(state):
    """Map each journaled dedup keeper to its current path after organize/convert.

    Organize moves/renames the keeper (journal src->dst). Convert may have
    replaced it in place: the converted target hash is checked and the
    original backup (which still carries the keeper SHA-256) becomes the
    resolved keeper. When that backup was released the duplicate is the last
    copy of the original, so the entry is marked unavailable and dedup
    refuses it.
    """
    keepers = {}
    for r in _read_jsonl_records(undo_journal_path(state, "dedup")):
        if r.get("action") == "apply" and r.get("keeper"):
            keepers[r["keeper"]] = r.get("keeper_sha256")
    # #667 item 3: sensitive/declutter ran before convert, so a keeper renamed
    # or moved there must still resolve to its pre/current path before convert.
    moves = [_organize_moves(state),
             _journal_moves(undo_journal_path(state, "sensitive")),
             _journal_moves(undo_journal_path(state, "declutter"))]
    latest, rel = _convert_release_view(state)
    by_src = {}
    for rid, rec in latest.items():
        if rec.get("op") == "convert" and rec.get("src"):
            by_src[os.path.normcase(os.path.abspath(rec["src"]))] = (rid, rec)
    entries = {}
    for kp in sorted(keepers):
        ksha = keepers[kp]
        cur = _resolve_moves(kp, moves)
        conv = by_src.get(os.path.normcase(os.path.abspath(cur)))
        entry = {"path": cur}
        if conv and conv[1].get("status") == "done" and conv[1].get("mode") == "replace":
            rid, rec = conv
            src_sha, tgt_sha = rec.get("src_sha256"), rec.get("target_sha256")
            target = rec.get("target")
            backup = rec.get("backup")
            if not src_sha or (ksha and src_sha != ksha):
                entry = {"path": None,
                         "reason": "keeper changed before conversion (source SHA-256 differs)"}
            elif not target or not os.path.isfile(target) or not tgt_sha \
                    or sha256_file(target) != tgt_sha:
                entry = {"path": None,
                         "reason": "converted keeper target is missing or changed"}
            elif _convert_is_released(rec, rel):
                entry = {"path": None,
                         "reason": ("keeper was converted and its original backup was "
                                    "released: duplicate is the last copy of the original")}
            elif not backup or not os.path.isfile(backup):
                entry = {"path": None,
                         "reason": ("keeper was converted and its original backup is "
                                    "missing: duplicate is the last copy of the original")}
            elif ksha and sha256_file(backup) != ksha:
                entry = {"path": None,
                         "reason": "converted keeper original backup changed"}
            else:
                entry = {"path": backup}
        entries[kp] = entry
    return entries


def _write_dedup_keeper_map(state):
    path = os.path.join(plan_dir(state, "dedup"), "keeper-map.json")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    atomic_write_json(path, _dedup_keeper_entries(state))
    return path


def _organize_kept_map(state):
    """{organized dst: current path} for released-stay-converted items.

    #553: a converted sidecar renamed with the target is mapped back to its
    organized name too, so organize undo finds it and returns it to the
    library instead of reporting "already gone". The media entry stays the
    converted target path; organize undo gives it the target extension when
    restoring to the original library folder.
    """
    latest, rel = _convert_release_view(state)
    out = {}
    for _rid, rec in latest.items():
        if rec.get("op") != "convert" or rec.get("status") != "done" \
                or rec.get("mode") != "replace":
            continue
        if not _convert_is_released(rec, rel):
            continue
        src, target = rec.get("src"), rec.get("target")
        if not src or not target:
            continue
        if os.path.normcase(os.path.abspath(src)) == os.path.normcase(os.path.abspath(target)):
            continue
        if os.path.isfile(target):
            out[os.path.abspath(src)] = os.path.abspath(target)
            sdir, tdir = os.path.dirname(os.path.abspath(src)), os.path.dirname(os.path.abspath(target))
            for pair in rec.get("sidecars") or rec.get("sidecars_renamed") or []:
                if not isinstance(pair, (list, tuple)) or len(pair) < 2:
                    continue
                old, new = pair[0], pair[1]
                if not isinstance(old, str) or not isinstance(new, str) or not old or not new:
                    continue
                cur = os.path.join(tdir, new)
                if os.path.isfile(cur):
                    out[os.path.join(sdir, old)] = cur
    return out


def _ensure_organize_kept_map(state):
    path = os.path.join(plan_dir(state, "organize"), "undo-kept-map.json")
    entries = _organize_kept_map(state)
    if not entries:
        try:
            os.remove(path)
        except OSError:
            pass
        return None
    os.makedirs(os.path.dirname(path), exist_ok=True)
    atomic_write_json(path, entries)
    return path


def _release_argv(state, what, include_warned=False):
    if what == "convert-backup":
        skill = "media-convert"
        py = pick_python(state, skill)
        apply = sibling_script(state, skill, "apply.py")
        argv = [py, "-I", apply, plan_dir(state, "convert"), "--release-backup"]
        if include_warned:
            argv.append("--include-warned")
        return argv
    skill = "media-dedup"
    py = pick_python(state, skill)
    apply = sibling_script(state, skill, "apply.py")
    journal = os.path.join(plan_dir(state, "dedup"), "journal.jsonl")
    keeper_map = _write_dedup_keeper_map(state)
    return [py, "-I", apply, "--release-quarantine", "--journal", journal,
            "--keeper-map", keeper_map]


def _release_sensitive_note(state, what):
    """#519/#546/#667: explain release while sensitive is applied (never silent)."""
    if stage_status(state, "sensitive") in ("applied", "applied-with-refusals") \
            or stage_undoable(state, "sensitive"):
        if what == "convert-backup":
            warn = backup_warning(state)
            if warn:
                print("warning: " + warn["message"]
                      + "; releasing the backup permanently deletes those originals")
            else:
                print("note: sensitive is applied and ran before convert; originals in "
                      "the convert backup were already scanned, and flagged videos keep "
                      "the .nsfw marker in the converted output and backup")
        else:
            print("note: sensitive is applied; _duplicados is outside DEST and was not "
                  "scanned by sensitive; releasing duplicates permanently deletes files "
                  "that may be sensitive")


def cmd_release(args):
    """#525/#546: explicit release via the sibling implementations (convert/dedup)."""
    state_dir = os.path.abspath(args.state)
    apply_quiet(args)
    state = load_state(state_dir)
    state["_state_dir"] = state_dir
    if args.dry_run and args.confirm:
        eprint("release: --dry-run and --confirm exclude each other")
        sys.exit(EXIT_USAGE)
    what = getattr(args, "what", "convert-backup")
    if what not in ("convert-backup", "duplicates"):
        eprint("release: --what must be convert-backup or duplicates")
        sys.exit(EXIT_USAGE)
    info = acquire_lock(state_dir)
    try:
        if what == "convert-backup":
            rec = state["stages"].get("convert", {})
            accepted = (stage_status(state, "convert") in ("applied", "applied-with-refusals")
                        or bool(rec.get("batches")))
            if not accepted:
                eprint("release: convert has not been applied/accepted yet; release of the "
                       "convert backup comes after the user accepted the conversion")
                sys.exit(EXIT_USAGE)
        include_warned = bool(getattr(args, "include_warned", False)) and what == "convert-backup"
        stage = "convert" if what == "convert-backup" else "dedup"
        label = "convert-backup" if what == "convert-backup" else "duplicates"
        dry = bool(args.dry_run) or not args.confirm
        if dry:
            argv = _release_argv(state, what, include_warned)
            proc = run_sibling(state, stage, argv)
            out = proc.stdout or ""
            if out:
                print(out.rstrip("\n"))
            if proc.returncode == 1:
                eprint("release: refused; nothing was released")
                sys.exit(1)
            if proc.returncode not in (0, 2):
                eprint("release: failed (exit %d): %s"
                       % (proc.returncode, (proc.stderr or "")[-500:]))
                sys.exit(1)
            token = _release_sibling_token(out)
            if not token:
                print("release %s (dry-run): nothing eligible (0 files, 0 B)" % label)
                return
            paths = _release_candidate_paths(out)
            total = _release_paths_bytes(paths)
            print("release %s (dry-run): %d file(s), %s eligible"
                  % (label, len(paths), _size_str(total)))
            _release_sensitive_note(state, what)
            print("confirm permanently deletes these originals; undo cannot restore them")
            state["pending_release"] = {"what": what, "token": token,
                                        "include_warned": include_warned,
                                        "at": time.strftime("%Y-%m-%dT%H:%M:%S")}
            save_state(state_dir, state)
            print("CONFIRM TOKEN: %s" % token)
            return
        pending = state.get("pending_release") or {}
        if pending.get("what") != what or pending.get("token") != args.confirm:
            eprint("release: token does not match the current release dry-run; refusing")
            sys.exit(EXIT_TOKEN)
        if what == "convert-backup" and not include_warned and pending.get("include_warned"):
            include_warned = True
        argv = _release_argv(state, what, include_warned)
        proc = run_sibling(state, stage, argv)
        out = proc.stdout or ""
        token = _release_sibling_token(out)
        if proc.returncode != 2 or not token or token != pending.get("token"):
            eprint("release: backups or converted targets changed since the dry-run; "
                   "re-run release --dry-run")
            sys.exit(EXIT_TOKEN)
        paths = _release_candidate_paths(out)
        total = _release_paths_bytes(paths)
        proc2 = run_sibling(state, stage, argv + ["--yes", "--confirm", token])
        out2 = proc2.stdout or ""
        if out2:
            print(out2.rstrip("\n"))
        stage_rec = state["stages"].setdefault(stage, {})
        if proc2.returncode != 0:
            stage_rec["release"] = {"at": time.strftime("%Y-%m-%dT%H:%M:%S"),
                                    "exit": proc2.returncode,
                                    "error": (proc2.stderr or out2 or "").strip()[-300:]}
            save_state(state_dir, state)
            eprint("release: stopped: %s"
                   % ((proc2.stderr or out2 or "").strip()[-500:] or "sibling failed"))
            sys.exit(1)
        stage_rec["release"] = {"at": time.strftime("%Y-%m-%dT%H:%M:%S"), "exit": 0,
                                "released": len(paths), "bytes": total}
        state.pop("pending_release", None)
        save_state(state_dir, state)
        print("released %d %s file(s), %s freed"
              % (len(paths), label, _size_str(total)))
    finally:
        release_lock(state_dir, info)


# ----------------------------------------------------------------- undo

UNDO_ORDER = ["convert", "declutter", "sensitive", "organize", "dedup", "repair"]  # strictly reverse


def undo_argv(state, stage, dry):
    """Sibling undo argv(s) for a stage (section 4.1 table).

    Returns [(label, argv)]: the dedup stage chains the social-stamp undo
    FIRST (reverse of the apply order dedup -> social), then the dedup undo.
    """
    skill = STAGE_SKILL[stage]
    py = pick_python(state, skill)
    pdir = plan_dir(state, stage)
    if stage == "convert":
        undo = sibling_script(state, skill, "undo.py")
        argv = [py, "-I", undo, pdir]
        recovery = _ensure_convert_recovery(state)
        if recovery:
            argv += ["--recover-map", recovery]
    elif stage == "repair":
        rb = sibling_script(state, skill, "repair_batch.py")
        if not os.path.isfile(rb):
            eprint("missing repair_batch.py in media-repair (stage repair); "
                   "update media-repair to undo repair outputs")
            sys.exit(EXIT_SIBLING)
        argv = [py, "-I", rb, "undo", os.path.join(pdir, "journal.jsonl")]
    else:
        undo = sibling_script(state, skill, "undo.py")
        journal = os.path.join(pdir, "journal.jsonl")
        argv = [py, "-I", undo, journal]
        if stage == "organize":
            kept = _ensure_organize_kept_map(state)
            if kept:
                argv += ["--kept-map", kept]
    if dry:
        argv.append("--dry-run")
    argvs = [(stage, argv)]
    if stage == "dedup":
        social = social_undo_argv(state, dry)
        if social is not None:
            argvs = [("dedup (social-stamp)", social), (stage, argv)]
    return argvs


def social_undo_argv(state, dry):
    """Argv for the social-stamp undo, or None when nothing social reverts."""
    if not os.path.isfile(social_journal_file(state)):
        return None
    skill_dir = find_skill(STAGE_SKILL["dedup"],
                           state["config"].get("skills_dirs", []))
    if skill_dir is None:
        return None
    undo = os.path.join(skill_dir, "scripts", "social_undo.py")
    if not os.path.isfile(undo):
        return None
    argv = [pick_python(state, STAGE_SKILL["dedup"]), "-I", undo,
            social_journal_file(state)]
    if dry:
        argv.append("--dry-run")
    return argv


def social_undo_required(state):
    """True when a missing social journal must refuse the global undo.

    The sub-step wrote its journal on every apply; a journal missing while
    the applied plan still lists files means hand deletion (same rule as the
    sibling journals). An empty plan (or none) binds as empty instead.
    """
    rec = state["stages"].get("dedup", {})
    if rec.get("social_apply") is None:
        return False
    confirmed, likely = social_plan_counts(state)
    return (confirmed + likely) > 0


def undo_targets(state, to_stage):
    """Applied stages at and after TO, in strictly reverse order (section 4.1)."""
    idx = STAGES.index(to_stage)
    wanted = [s for s in UNDO_ORDER if STAGES.index(s) >= idx]
    return [s for s in wanted if stage_undoable(state, s)]


def undo_uncovered_applied(state, to_stage, targets):
    """An applied/partial stage in the undo scope that targets does not cover.

    #533 guard: refuse the whole undo before any change when later work would
    be left behind (strict reverse coverage of every journal with applied
    work). Returns the stage name or None.
    """
    idx = STAGES.index(to_stage)
    covered = set(targets)
    for stage in STAGES[idx:]:
        if stage not in UNDO_ORDER:
            continue
        rec = state["stages"].get(stage, {})
        applied = (stage_status(state, stage) in ("applied", "applied-with-refusals")
                   or (stage_status(state, stage) == "skipped"
                       and (rec.get("skip") or {}).get("was_applied")))
        if (applied or stage_journal_info(state, stage)["has_work"]) \
                and stage not in covered:
            return stage
    return None


def undo_blocking_stage(state, to_stage):
    """Failed-undo stage in the scope of `undo --to to_stage`, or None.

    A stage whose undo failed keeps its applied status; a broader undo that
    would include it must be refused until the user retries `undo --to STAGE`
    on the failed stage itself (strict reverse order, SPEC 4.1).
    """
    idx = STAGES.index(to_stage)
    for stage in UNDO_ORDER:
        if STAGES.index(stage) < idx:
            continue
        if stage != to_stage and undo_failed(state, stage):
            return stage
    return None


def undo_journal_path(state, stage):
    """Journal backing the global undo for one stage (all siblings use it).

    Every sibling undo reads `plans/NN-stage/journal.jsonl` (convert via its
    plan dir, which holds the same file). The global undo never parses the
    journals - it only hashes them so a hand edit between dry-run and confirm
    invalidates the token (exit 6) instead of applying on changed data.
    The dedup hash additionally binds the social-stamp sub-step journal
    (plans/02-dedup/social/journal.jsonl); see undo_journal_shas.
    """
    return os.path.join(plan_dir(state, stage), "journal.jsonl")


def _convert_recovery_entries(state):
    """{id: {final_src, moved_output, target}} for an already-undone organize.

    #533 fix 5: recovery for a broken state where organize undo moved the
    converted output back to WORK while convert was skipped. Only used when
    the organize stage is recorded undone (normal undo restores in the clean
    order); paths come from the organize apply records, hashes from convert.
    """
    if stage_status(state, "organize") != "undone":
        return {}
    org_ops = {}
    for r in _journal_records(undo_journal_path(state, "organize")):
        if r.get("action") == "apply" and r.get("dst") and r.get("src"):
            org_ops[os.path.normcase(os.path.abspath(r["dst"]))] = r["src"]
    if not org_ops:
        return {}
    info = stage_journal_info(state, "convert")
    out = {}
    for rid, item in info["items"].items():
        if item["status"] != "done":
            continue
        rec = item["rec"]
        src, target = rec.get("src"), rec.get("target")
        final = None
        for p in (src, target):
            if p:
                final = org_ops.get(os.path.normcase(os.path.abspath(p)))
                if final:
                    break
        if not final:
            continue
        tsha = rec.get("target_sha256")
        moved = None
        for p in (target, final):
            try:
                if p and os.path.isfile(p) and tsha and sha256_file(p) == tsha:
                    moved = p
                    break
            except OSError:
                pass
        out[str(rid)] = {"final_src": final,
                         "moved_output": moved or target,
                         "target": target}
    return out


def _ensure_convert_recovery(state):
    """Write/remove the deterministic convert recovery map; return its path."""
    path = os.path.join(plan_dir(state, "convert"), "undo-recovery.json")
    entries = _convert_recovery_entries(state)
    if not entries:
        try:
            os.remove(path)
        except OSError:
            pass
        return None
    os.makedirs(os.path.dirname(path), exist_ok=True)
    atomic_write_json(path, {"version": 1, "items": entries})
    return path


def undo_journal_shas(state, stages):
    """{stage: sha256(journal)}; None when the journal is missing/unreadable.

    For dedup the hash covers the sibling journal plus the social-stamp
    sub-step journal (or an empty marker when the sub-step never applied,
    mirroring the convert-empty rule). A social journal that vanishes after
    a real social apply binds as missing (None) and refuses like any other
    hand-deleted journal. For convert the hash also binds the deterministic
    recovery map (#533 fix 5) when one applies, so a changed organize journal
    between dry-run and confirm invalidates the token (exit 6).
    """
    out = {}
    for stage in stages:
        try:
            with open(undo_journal_path(state, stage), "rb") as fh:
                blob = fh.read()
        except OSError:
            blob = None
        if stage == "convert" and blob is not None:
            rec_path = _ensure_convert_recovery(state)
            if rec_path:
                try:
                    with open(rec_path, "rb") as fh:
                        blob += b"\0RECOVERY-MAP\0" + fh.read()
                except OSError:
                    blob += b"\0RECOVERY-MAP-MISSING\0"
        if stage == "organize" and blob is not None:
            kept_path = _ensure_organize_kept_map(state)
            if kept_path:
                try:
                    with open(kept_path, "rb") as fh:
                        blob += b"\0KEPT-MAP\0" + fh.read()
                except OSError:
                    blob += b"\0KEPT-MAP-MISSING\0"
        if stage != "dedup" or blob is None:
            out[stage] = sha256_bytes(blob) if blob is not None else None
            continue
        try:
            with open(social_journal_file(state), "rb") as fh:
                social_blob = fh.read()
        except OSError:
            social_blob = None
        if social_blob is None and social_undo_required(state):
            out[stage] = None
        else:
            out[stage] = sha256_bytes(blob + b"\0SOCIAL-STAMP\0" +
                                      (social_blob or b""))
    return out


def _undo_stage_is_empty(state, stage):
    """True when an applied stage has no journaled work to revert.

    A convert apply over a 0-item plan writes no journal lines at all
    (convio.append_journal is only called per item), so journal.jsonl never
    exists - yet the stage status is "applied". There is nothing to revert:
    the sibling undo --dry-run over the plan dir reports "0 item(s)" and
    exit 0. Other stages always write their journal on apply, so a missing
    journal there means hand deletion and must keep refusing.
    """
    if stage == "repair":
        # #574: repair_batch apply always writes journal.jsonl (even empty);
        # a legacy diagnose-only repair state has no repair-plan.json and
        # nothing to undo.
        plan_p = os.path.join(plan_dir(state, "repair"), "repair-plan.json")
        return not os.path.isfile(plan_p)
    if stage != "convert":
        return False
    try:
        with open(sibling_plan_file(state, stage), encoding="utf-8") as fh:
            plan = json.load(fh)
    except (OSError, ValueError):
        return False
    items = plan.get("items")
    if not isinstance(items, list):
        return False
    return len(items) == 0


def undo_token(to_stage, journal_shas, outputs, targets):
    """Token binding the scope, the journal SHAs and the sibling dry-runs."""
    blob = ("undo-to-" + to_stage + "\n").encode()
    blob += ("\n".join("%s:%s" % (s, journal_shas.get(s)) for s in targets)
             + "\n").encode()
    blob += "\n".join(outputs).encode()
    return sha256_bytes(blob)[:8]


def cmd_undo(args):
    state_dir = os.path.abspath(args.state)
    apply_quiet(args)
    state = load_state(state_dir)
    state["_state_dir"] = state_dir
    if args.to not in STAGES:
        eprint("undo: unknown stage %r" % args.to)
        sys.exit(EXIT_USAGE)
    if args.dry_run and args.confirm:
        eprint("undo: --dry-run and --confirm exclude each other")
        sys.exit(EXIT_USAGE)
    # #667 item 2: convert now runs AFTER sensitive, so the old refusal is
    # inverted: undo sensitive is refused while convert is still applied (run
    # `undo --to convert` first). Undoing convert itself while sensitive is
    # applied is the normal reverse path and is allowed.
    if args.to == "sensitive" and stage_undoable(state, "convert"):
        eprint("undo: convert is applied after sensitive; run `undo --to convert` "
               "first (refusing to undo sensitive while convert is applied)")
        sys.exit(EXIT_USAGE)
    # the optional declutter stage still sits above sensitive/organize/dedup:
    # undo it on its own before any stage earlier than it (convert sits above
    # declutter and is undone by its own scope).
    if args.to != "declutter" and STAGES.index(args.to) <= STAGES.index("declutter") \
            and stage_undoable(state, "declutter"):
        eprint("undo: declutter is applied after %s; run `undo --to declutter` "
               "first (refusing out-of-order undo to %s)" % (args.to, args.to))
        sys.exit(EXIT_USAGE)
    # UNDO-GLOBAL (#211): bare `undo --to STAGE` dry-runs (dry-run default).
    # An explicit `--dry-run` is the same; only `--confirm TOKEN` mutates.
    dry = bool(args.dry_run) or not args.confirm
    info = acquire_lock(state_dir)
    try:
        blocked = undo_blocking_stage(state, args.to)
        if blocked is not None:
            eprint("undo: stage %s failed to undo earlier; retry `undo --to %s` "
                   "first (refusing broader undo to %s)"
                   % (blocked, blocked, args.to))
            sys.exit(EXIT_PARTIAL)
        targets = undo_targets(state, args.to)
        uncovered = undo_uncovered_applied(state, args.to, targets)
        if uncovered is not None:
            eprint("undo: stage %s has applied work outside this undo scope; "
                   "refusing before any change" % uncovered)
            sys.exit(EXIT_SIBLING_FAIL)
        if dry:
            if not targets:
                print("nothing to undo (no applied stage at or after %s)" % args.to)
                return
            journal_shas = undo_journal_shas(state, targets)
            for stage in targets:
                if journal_shas.get(stage) is None and not _undo_stage_is_empty(state, stage):
                    eprint("undo: journal missing for stage %s: %s "
                           "(was it deleted by hand?); refusing before any change"
                           % (stage, undo_journal_path(state, stage)))
                    sys.exit(EXIT_SIBLING_FAIL)
            # Empty stages (convert over a 0-item plan) have no journal by
            # design: bind the token to the empty byte-string SHA so the
            # confirm path verifies "still empty" instead of skipping the
            # SHA check for them (a journal appearing later invalidates it).
            for stage in targets:
                if journal_shas.get(stage) is None:
                    journal_shas[stage] = sha256_bytes(b"")
            outputs = []
            for stage in targets:
                for label, argv in undo_argv(state, stage, dry=True):
                    proc = run_sibling(state, stage, argv)
                    outputs.append(proc.stdout or "")
                    print("--- %s undo dry-run ---" % label)
                    print(proc.stdout or "")
            token = undo_token(args.to, journal_shas, outputs, targets)
            state["pending_undo"] = {"to": args.to, "token": token,
                                     "targets": list(targets),
                                     "journals": dict(journal_shas),
                                     "at": time.strftime("%Y-%m-%dT%H:%M:%S")}
            save_state(state_dir, state)
            print("CONFIRM TOKEN: %s" % token)
            return
        pending = state.get("pending_undo") or {}
        if pending.get("to") != args.to or pending.get("token") != args.confirm:
            eprint("undo: token does not match the current undo dry-run; refusing")
            sys.exit(EXIT_TOKEN)
        # SHA verification (#211): the journals must be byte-identical to the
        # dry-run. A hand edit (or a new sibling run) invalidates the token.
        # Legacy pending_undo records (pre-#211, without journals/targets)
        # skip no check: without the recorded SHAs there is nothing to verify
        # against, so they are refused and the user re-runs the dry-run.
        if "journals" not in pending or "targets" not in pending:
            eprint("undo: this dry-run predates journal binding "
                   "(re-run undo --to %s to review); refusing" % args.to)
            sys.exit(EXIT_TOKEN)
        if list(pending.get("targets") or []) != list(targets):
            eprint("undo: applied stages changed since the dry-run "
                   "(re-run undo --to %s to review); refusing" % args.to)
            sys.exit(EXIT_TOKEN)
        current = undo_journal_shas(state, targets)
        for stage in targets:
            want = (pending.get("journals") or {}).get(stage)
            got = current.get(stage)
            if got is None:
                if _undo_stage_is_empty(state, stage) and want == sha256_bytes(b""):
                    continue  # still empty: nothing appeared since the dry-run
                eprint("undo: journal missing for stage %s since the dry-run: %s; "
                       "refusing" % (stage, undo_journal_path(state, stage)))
                sys.exit(EXIT_TOKEN)
            if want != got:
                eprint("undo: journal for stage %s changed since the dry-run "
                       "(sha %s -> %s); re-run undo --to %s to review; refusing"
                       % (stage, want, got, args.to))
                sys.exit(EXIT_TOKEN)
        for stage in targets:
            for label, argv in undo_argv(state, stage, dry=False):
                proc = run_sibling(state, stage, argv)
                rec = state["stages"].setdefault(stage, {})
                if proc.returncode != 0:
                    rec["undo"] = {"at": time.strftime("%Y-%m-%dT%H:%M:%S"),
                                   "exit": proc.returncode, "label": label,
                                   "failed": True}
                    save_state(state_dir, state)
                    # stop at the first refused stage (4.1): later stages are
                    # already undone; earlier ones stay untouched. The stage
                    # keeps its applied status so the next undo retries it
                    # first instead of skipping it.
                    eprint("undo stopped at %s (a unit was refused); earlier stages untouched"
                           % label)
                    sys.exit(EXIT_PARTIAL if proc.returncode == 1 else 1)
            rec["undo"] = {"at": time.strftime("%Y-%m-%dT%H:%M:%S"), "exit": 0}
            set_status(state, stage, "undone")
            # undoing N invalidates every later merely-scanned plan
            mark_later_scanned_stale(state, stage)
            print("%s undone" % stage)
        state.pop("pending_undo", None)
        save_state(state_dir, state)
    finally:
        release_lock(state_dir, info)


# ----------------------------------------------------------------- main

def build_parser():
    ap = argparse.ArgumentParser(prog="consolidate.py", description=__doc__.splitlines()[0],
                                 allow_abbrev=False)  # #287: --conf must not parse as --confirm
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("init")
    p.add_argument("--state", required=True)
    p.add_argument("--source", action="append", default=[])
    p.add_argument("--dest")
    p.add_argument("--tz")
    p.add_argument("--work")
    p.add_argument("--work-mode", choices=["copy", "in-place", "move"])
    p.add_argument("--max-new-bytes", dest="max_new_bytes", default=None,
                   help="convert budget (bytes or KiB/MiB/GiB): forecast/run "
                        "convert in budgeted batches (default: whole stage)")
    p.add_argument("--reference", action="append", default=[])
    p.add_argument("--min-age", type=float)
    p.add_argument("--takeout-trash", choices=["exclude", "include"], default=None,
                   help="Google Takeout trash folder (Lixeira/Trash/Bin/...): "
                        "exclude (default) or include it in every stage")
    p.add_argument("--skip", action="append", default=[])
    p.add_argument("--with-declutter", action="store_true", default=False,
                   help="enable the optional declutter stage (runs last, after "
                        "sensitive; default: off, existing flows unchanged)")
    p.add_argument("--skills-dir", action="append", default=[])

    p = sub.add_parser("doctor")
    p.add_argument("--state", required=True)
    p.add_argument("--json", action="store_true")
    p.add_argument("--install", action="store_true")
    p.add_argument("--yes", action="store_true")
    p.add_argument("--all", action="store_true")

    p = sub.add_parser("status")
    p.add_argument("--state", required=True)
    p.add_argument("--json", action="store_true")
    p.add_argument("--shareable", action="store_true")

    p = sub.add_parser("next")
    p.add_argument("--state", required=True)

    for name in ("scan", "dry-run", "rescan"):
        p = sub.add_parser(
            name,
            help="run STAGE with extra stage options forwarded to the sibling scan",
            epilog="extra options after STAGE are forwarded to the sibling scan "
                   "when allowlisted for that stage (see check_stage_opts); "
                   "refused options exit 2")
        p.add_argument("--state", required=True)
        p.add_argument("stage",
                       help="stage name (intake, repair, dedup, organize, "
                            "sensitive, convert); extra stage options after "
                            "STAGE are parsed manually and forwarded")
        p.add_argument("--quiet", action="store_true",
                       help="silence stderr progress (children inherit MEDIA_QUIET); "
                            "stdout tokens/dry-run text are unaffected")

    p = sub.add_parser("apply")
    p.add_argument("--state", required=True)
    p.add_argument("stage")
    p.add_argument("--confirm")
    p.add_argument("--jobs", type=int, default=None,
                   help="intake only: copy N files in parallel (default 1 = serial; "
                        "manifest.jsonl is byte-identical for any N)")
    p.add_argument("--max-new-bytes", dest="max_new_bytes", default=None,
                   help="convert only: match the budget used by the dry-run batch "
                        "(explicit action; never automatic)")
    p.add_argument("--quiet", action="store_true",
                   help="silence stderr progress (children inherit MEDIA_QUIET); "
                        "stdout tokens/dry-run text are unaffected")

    p = sub.add_parser("skip")
    p.add_argument("--state", required=True)
    p.add_argument("stage")
    p.add_argument("--reason")

    p = sub.add_parser("accept")
    p.add_argument("--state", required=True)
    p.add_argument("stage")

    p = sub.add_parser("undo", description="Reverse applied stages strictly reverse "
                         "(sensitive -> convert -> organize -> dedup -> repair, the dedup "
                         "step including its social-stamp sub-step) from the sibling "
                         "journals. Bare `undo --to STAGE` dry-runs (dry-run default); "
                         "only `--confirm TOKEN` mutates. The token binds the journal "
                         "SHA-256s, so a journal changed since the dry-run is refused.")
    p.add_argument("--state", required=True)
    p.add_argument("--to", required=True)
    p.add_argument("--dry-run", action="store_true",
                   help="explicit dry-run (default when --confirm is absent)")
    p.add_argument("--confirm")
    p.add_argument("--quiet", action="store_true",
                   help="silence stderr progress (children inherit MEDIA_QUIET); "
                        "stdout tokens/dry-run text are unaffected")

    p = sub.add_parser("release", description="Explicit release of convert backups "
                         "(#525): dry-run by default, own confirm token; only files the "
                         "convert journal recorded as done whose target and backup still "
                         "match the journaled SHA-256; never automatic.")
    p.add_argument("--state", required=True)
    p.add_argument("--what", choices=["convert-backup", "duplicates"],
                   default="convert-backup")
    p.add_argument("--include-warned", action="store_true",
                   help="also release items with a quality warning")
    p.add_argument("--dry-run", action="store_true",
                   help="explicit dry-run (default when --confirm is absent)")
    p.add_argument("--confirm")
    p.add_argument("--quiet", action="store_true",
                   help="silence stderr progress (children inherit MEDIA_QUIET); "
                        "stdout tokens/dry-run text are unaffected")

    p = sub.add_parser("report")
    p.add_argument("--state", required=True)
    p.add_argument("--shareable", action="store_true")
    for _sp in sub.choices.values():  # #287: no abbreviations in subcommands
        _sp.allow_abbrev = False
    return ap


def _fix_stdio():
    # same as medialib.fix_stdio() (this orchestrator avoids a hard medialib
    # import): never crash printing a non-ASCII path on a native Windows console.
    for _s in (sys.stdout, sys.stderr):
        _rec = getattr(_s, "reconfigure", None)
        if _rec is not None:
            try:
                _rec(errors="backslashreplace")
            except Exception:
                pass


def main(argv=None):
    _fix_stdio()
    # passthrough stage options are parsed manually (after the STAGE word)
    raw = list(sys.argv[1:] if argv is None else argv)
    if ml is not None:
        raw = ml.normalize_tz_argv(raw)
    ap = build_parser()
    if len(raw) >= 2 and raw[0] in ("scan", "dry-run", "rescan") and "--state" in raw:
        # isolate our flags from sibling-bound stage options
        try:
            si = raw.index("--state")
            state_dir = raw[si + 1]
        except IndexError:
            ap.parse_args(raw)
            return 2
        rest = raw[:si] + raw[si + 2:]
        cmd = rest[0]
        if len(rest) < 2 or rest[1].startswith("--"):
            eprint("%s: a STAGE is required" % cmd)
            return EXIT_USAGE
        stage, opts = rest[1], rest[2:]
        opts = [o for o in opts if o != "--"]  # allow an explicit `--` separator
        # --quiet is ours (never forwarded: no sibling parses it yet; the child
        # env below silences every helper-based progress line instead)
        quiet = "--quiet" in opts
        opts = [o for o in opts if o != "--quiet"]
        args = ap.parse_args([cmd, "--state", state_dir, stage])
        args.opts = opts
        args.quiet = quiet
    else:
        args = ap.parse_args(raw)
        if getattr(args, "cmd", None) in ("scan", "dry-run", "rescan"):
            args.opts = []
    if args.cmd == "init":
        cmd_init(args)
    elif args.cmd == "doctor":
        cmd_doctor(args)
    elif args.cmd == "status":
        cmd_status(args)
    elif args.cmd == "next":
        cmd_next(args)
    elif args.cmd == "scan":
        cmd_scan(args)
    elif args.cmd == "dry-run":
        cmd_dryrun(args)
    elif args.cmd == "apply":
        cmd_apply(args)
    elif args.cmd == "accept":
        cmd_accept(args)
    elif args.cmd == "skip":
        cmd_skip(args)
    elif args.cmd == "rescan":
        cmd_rescan(args)
    elif args.cmd == "undo":
        cmd_undo(args)
    elif args.cmd == "release":
        cmd_release(args)
    elif args.cmd == "report":
        cmd_report(args)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        # clean Ctrl+C (X-RESUME #147): per-stage journals are flushed by
        # their own handlers; the lock was already released by the cmd
        # finally-block. No traceback: re-running resumes where it stopped.
        # CTRL-C-POOLS #239: threading._shutdown joins every non-daemon
        # thread at interpreter exit - lingering pool workers cannot be
        # daemonized after start (RuntimeError), so the only prompt exit is
        # os._exit: pools are already shut down without waiting on this
        # path, journals flushed by their own handlers.
        sys.stderr.write("interrupted: progress kept; re-run the same command to resume\n")
        try:
            sys.stderr.flush()
        except OSError:
            pass
        os._exit(130)
