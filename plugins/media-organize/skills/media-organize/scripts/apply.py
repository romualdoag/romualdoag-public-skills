#!/usr/bin/env python3
"""Execute a plan made by scan.py - only after the user approved it.

Usage:
  python3 -I apply.py PLAN_DIR/plan.json [--mode copy|move] [--apply] [--dry-run]
                      [--set-file-date] [--limit N] [--jobs N]

--jobs N (default: CPUs; 1 = serial): apply up to N groups in parallel
(threads). Groups are independent (own sources/targets, per-group
rollback), results are collected in plan order and the journal is written
serially, so journal.jsonl/mapping.csv/dest are identical for any N
(except the per-line wall-clock `time` stamps). --jobs 0 is refused.

Dry-run unless --apply: without --apply nothing is written, the plan is only
printed. --dry-run is accepted as an explicit spelling of the same default.
--apply and --dry-run together are refused.

--mode copy (default): originals stay where they are; copies are verified by
                       SHA-256 before being recorded.
--mode move          : files are moved (rename on the same disk, copy+verify+
                       delete-source across disks).
--set-file-date      : set the file modification time of the NEW file to the
                       capture date (Finder/Explorer sort by it).

Safety:
  - refuses if a source changed since the plan was made (size or mtime);
  - never overwrites: an existing target aborts that operation;
  - members of a group (photo + sidecars + Live Photo video) are applied
    together; if one fails, the ones already done in that group are rolled back;
  - every completed operation is appended to PLAN_DIR/journal.jsonl, which
    undo.py uses to revert.
  - write-ahead (#225): before the first op, one `pending` intention record
    per op is appended and fsync'd; a kill/Ctrl+C mid-run leaves intentions
    without completions - undo.py restores those files, and a re-run refuses
    until they are resolved. Covered intentions are compacted away, so a
    complete journal is byte-identical for any --jobs N.
"""
import datetime as dt
import hashlib
import json
import os
import secrets
import shutil
import stat
import sys
import time
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import medialib as ml  # noqa: E402


# ---- incremental stderr progress (O-PROG, #125) --------------------------------
# Local helper on purpose: the shared copy (scripts/medialib.py) must stay
# byte-identical to shared/medialib.py (tools/sync_shared.py --check gate), so
# these ~20 lines live here instead of there. Progress goes to stderr ONLY -
# stdout is a contract (run_tests.py asserts byte-identical apply output).
# Lines carry counts (+ GB) only, never file names (privacy: stderr is pasted
# into PRs). Small runs stay silent unless MEDIA_ORGANIZE_PROGRESS=1; large
# runs (200+ items) always report. First and last call per (label, total)
# always emit, so 0% and 100% are guaranteed; calls in between emit at most
# every _PROG_EVERY_S seconds. Never \r/ANSI (Windows CI + log friendly).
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


def _parse_jobs(args):
    """--jobs value: default CPUs; 1 = serial. Refuses 0/negative/non-integer."""
    if "--jobs" not in args:
        return _default_jobs()
    try:
        n = int(args[args.index("--jobs") + 1])
    except (IndexError, ValueError):
        _usage("--jobs needs an integer >= 1")
    if n < 1:
        _usage("--jobs must be >= 1")
    return n


def _recent_skip_warning(plan):
    """#593: warn when the scan skipped recently modified files (--min-age).

    Counts + wait time only (privacy P12: summary/dry-run text is shareable;
    the paths live in skipped_recent.txt next to plan.json).
    """
    recent = plan.get("skipped_recent")
    if not isinstance(recent, list) or not recent:
        return None
    min_age = plan.get("min_age")
    waits = [e.get("wait_until") for e in recent
             if isinstance(e, dict) and e.get("wait_until")]
    wait_until = max(waits) if waits else ""
    left_txt = ""
    if wait_until:
        try:
            want = dt.datetime.fromisoformat(wait_until)
            now = dt.datetime.now().astimezone()
            if want.tzinfo is None:
                want = want.astimezone()
            left = (want - now).total_seconds()
            if left <= 0:
                left_txt = " (window elapsed - re-run scan to include them)"
            else:
                secs = int(left + 0.999)
                left_txt = " (%s left)" % ("%d s" % secs if secs < 60
                                           else "%d min" % ((secs + 59) // 60))
        except (TypeError, ValueError, OverflowError):
            pass
    age = ("modified less than %g min ago" % float(min_age)
           if isinstance(min_age, (int, float)) else "modified recently")
    return ("WARNING: %d file(s) were skipped by scan as still changing (%s) - "
            "wait until %s%s and re-run scan to include them; see skipped_recent.txt"
            % (len(recent), age, wait_until or "the min-age window", left_txt))


class _Heartbeat:
    """Periodic stderr 'still working' tick around one long blocking stretch.

    Count-based progress() stays silent inside a single slow step (a big
    group copy, one exiftool chunk, one heavy recover row); the heartbeat
    ticks every _HEARTBEAT_S so an operator can tell 'working' from 'stuck'.
    Stderr only, labels/counts only (privacy, like progress()); silent unless
    progress is on (same gate as progress()). Daemon thread: never blocks
    exit, never writes after stop(). Start with `with`.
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


def _apply_group(todo, mode, set_date, date_iso, dest_root, tmp_map=None, digest_map=None,
                 root_map=None, ident_map=None):
    """Apply one group's operations (worker: no prints, no journal writes).

    Returns (recs, failed_msg): completed records in op order, or the failure
    message with the group already rolled back (same rule as the serial loop).
    """
    done = []
    try:
        for op in todo:
            key = (op["src"], op["dst"])
            tmp = (tmp_map or {}).get(key)
            digest = (digest_map or {}).get(key)
            ident = (ident_map or {}).get(key)
            digest = do_op(op, mode, tmp=tmp, digest=digest, ident=ident)
            _kill_hit()
            rec = {"action": "apply", "mode": mode, "src": op["src"], "dst": op["dst"],
                   "dest_root": dest_root,
                   "sha256": digest, "time": dt.datetime.now().isoformat(timespec="seconds")}
            src_root = (root_map or {}).get(key)
            if src_root:
                rec["src_root"] = src_root
            done.append(rec)
            if set_date and date_iso:
                t = dt.datetime.fromisoformat(date_iso).timestamp()
                os.utime(op["dst"], (t, t))
    except Exception as e:  # noqa: BLE001 - roll back this group
        for rec in reversed(done):
            undo_op(rec)
        return [], "FAILED group %s: %s (group rolled back)" % (todo[0]["group"], e)
    return done, None


# ---- write-ahead journal (WAL, #225) ---------------------------------------------------------------
# Every mutation is preceded by a durable `pending` intention record (flush +
# fsync BEFORE the first op) and followed by the normal `apply` record. A
# kill/Ctrl+C mid-run leaves `pending` lines without `apply`: undo.py restores
# those files, and a re-run refuses until they are resolved. Once every group
# of a run completes, covered intentions are compacted away, so a complete
# journal is byte-identical for any --jobs N (and to the pre-WAL format).
# Local helpers on purpose (same as progress/heartbeat above): shared/medialib.py
# must stay byte-identical (tools/sync_shared.py --check gate).
KILL_AFTER_ENV = "MEDIA_ORGANIZE_APPLY_KILL_AFTER"
_kill_ops = 0


def _kill_after():
    """Test-only seam: kill the process after N applied ops. Unset/invalid = off."""
    try:
        return max(0, int(os.environ.get(KILL_AFTER_ENV) or 0))
    except ValueError:
        return 0


def _kill_hit():
    """os._exit (no cleanup, like SIGKILL) once the kill budget is spent."""
    global _kill_ops
    want = _kill_after()
    if not want:
        return
    _kill_ops += 1
    if _kill_ops >= want:
        os._exit(1)


def armed_apply(records):
    """Apply records still armed per dst (last-wins: apply arms, undo disarms).

    Shared by apply's preflight/work filter, its mapping.csv rebuild and
    undo.py, so all three agree on apply -> undo -> apply. A dst disarmed by
    an undo can be applied again; a second apply without undo stays a no-op.
    """
    armed = {}
    for r in records:
        if r.get("action") == "apply" and r.get("dst"):
            armed[r["dst"]] = r
        elif r.get("action") == "undo" and r.get("dst") in armed:
            del armed[r["dst"]]
    return armed


def uncovered_pendings(recs):
    """`pending` records with no later `apply`/`undo` for the same dst (journal order)."""
    seen = set()
    out = []
    for r in reversed(recs):
        if r.get("action") in ("apply", "undo") and r.get("dst"):
            seen.add(r["dst"])
        elif r.get("action") == "pending" and r.get("dst") and r.get("dst") not in seen:
            out.append(r)
    out.reverse()
    return out


def _pending_evidence(r):
    """Why a pending intention needs undo before any re-run (None = no trace)."""
    if os.path.lexists(r["dst"]):
        return "target exists: %s" % r["dst"]
    if not os.path.exists(r["src"]):
        return "source is gone: %s" % r["src"]
    tmp = owned_tmp_path(r)
    if tmp and owned_tmp_present(r):
        return "temporary file left behind: %s" % tmp
    return None


def compact_covered_pendings(journal):
    """Drop `pending` lines covered by a later apply/undo for the same dst.

    Also drops `pending` lines with no filesystem trace (#292): a group that
    failed and rolled back cleanly leaves intentions without completions, but
    `_pending_evidence` is None (target gone, source back, no tmp) so no undo
    is needed and a complete journal must not keep them as unresolved.

    Crash-safe: the rewrite goes to a temp file (flush + fsync) + atomic
    os.replace, so an interruption leaves the previous valid journal behind.
    Returns the number of dropped lines (0 = file untouched)."""
    if not os.path.exists(journal):
        return 0
    with open(journal, encoding="utf-8") as fh:
        lines = fh.readlines()
    if not any('"pending"' in ln for ln in lines):
        return 0
    indexed = [(ln, json.loads(ln)) for ln in lines if ln.strip()]
    if not indexed:
        return 0
    seen, drop = set(), set()
    for i in range(len(indexed) - 1, -1, -1):
        _ln, r = indexed[i]
        if r.get("action") == "pending":
            if r.get("dst") in seen:
                drop.add(i)
        elif r.get("action") in ("apply", "undo") and r.get("dst"):
            seen.add(r["dst"])
    # #292: clean rollbacks leave `pending` without a terminal but with no
    # filesystem trace (target gone, source back, no tmp). They are resolved
    # (nothing for undo.py to restore) so a complete journal must not keep
    # them as unresolved. Pendings with evidence (torn kill, split rollback)
    # are kept: they still need undo before any re-run.
    for i, (_ln, r) in enumerate(indexed):
        if i in drop or r.get("action") != "pending" or not r.get("dst"):
            continue
        # A pending covered by a LATER apply/undo was already dropped above.
        # `seen` now contains earlier completions too, which must NOT mask a
        # later pending with no filesystem trace (apply, then pending(undo)).
        try:
            if _pending_evidence(r) is None:
                drop.add(i)
        except OSError:
            pass
    if not drop:
        return 0
    tmp = journal + ".wal-compact-tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        for i, (ln, _r) in enumerate(indexed):
            if i not in drop:
                fh.write(ln if ln.endswith("\n") else ln + "\n")
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, journal)
    return len(drop)


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def same_device(a, b_dir):
    return ml.storage_same_volume(a, b_dir)


def new_tmp_path(dst):
    """A fresh hidden temp path next to dst; never reuses or overwrites a
    pre-existing file. The random token is recorded in the pending journal
    record so undo can prove which temp belongs to the interrupted op."""
    folder = os.path.dirname(dst)
    base = os.path.basename(dst)
    for _ in range(100):
        p = os.path.join(folder, ".%s.media-organize-%s.tmp" % (base, secrets.token_hex(8)))
        if not os.path.lexists(p):
            return p
    raise RuntimeError("could not allocate a unique temp path next to %s" % dst)


def owned_tmp_path(rec):
    """Return the recorded temp path only when it matches our unique naming
    scheme for this record's dst (same folder, 16-hex token). Legacy fixed
    suffixes and arbitrary journal paths are never treated as ours."""
    tmp, dst = rec.get("tmp"), rec.get("dst")
    if not isinstance(tmp, str) or not isinstance(dst, str) or not tmp or not dst:
        return None
    try:
        if ml.norm_path_key(os.path.dirname(tmp)) != ml.norm_path_key(os.path.dirname(dst)):
            return None
    except (OSError, ValueError):
        return None
    name = os.path.basename(tmp)
    prefix = ".%s.media-organize-" % os.path.basename(dst)
    if not (name.startswith(prefix) and name.endswith(".tmp")):
        return None
    token = name[len(prefix):-4]
    if len(token) != 16 or any(c not in "0123456789abcdef" for c in token):
        return None
    return tmp


def owned_tmp_present(rec):
    """True when the recorded owned temp exists as a regular (non-symlink) file."""
    tmp = owned_tmp_path(rec)
    if not tmp:
        return False
    try:
        st = os.lstat(tmp)
    except OSError:
        return False
    return stat.S_ISREG(st.st_mode) and not stat.S_ISLNK(st.st_mode)


def _copy_to_exclusive(src, tmp):
    """Copy src bytes into tmp created exclusively (O_EXCL|O_NOFOLLOW), then
    copy metadata. A pre-planted file or symlink at tmp is never followed or
    overwritten; a failure removes only the temp we just created."""
    flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    fd = os.open(tmp, flags, 0o600)
    try:
        try:
            rf = open(src, "rb")
        except Exception:
            os.close(fd)
            raise
        try:
            wf = os.fdopen(fd, "wb")
            fd = -1
            with rf, wf:
                shutil.copyfileobj(rf, wf, 1 << 20)
                wf.flush()
                os.fsync(wf.fileno())
        finally:
            if fd >= 0:
                os.close(fd)
        shutil.copystat(src, tmp)
    except Exception:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise


def do_op(op, mode, tmp=None, digest=None, ident=None):
    src, dst = op["src"], op["dst"]
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    case_only = os.path.lexists(dst) and os.path.samefile(src, dst) and src != dst
    if os.path.lexists(dst) and not case_only:
        raise RuntimeError(f"target exists: {dst}")
    if case_only:
        if mode != "move":
            raise RuntimeError(f"copy onto the same file (case-insensitive disk): {dst}")
        if digest is None:
            digest = sha256(src)
        if ident is not None and ml.file_ident(src) != tuple(ident):
            raise RuntimeError(f"source changed during apply: {src}")
        tmp = tmp or new_tmp_path(dst)
        if os.path.lexists(tmp):
            raise RuntimeError(f"temp path already exists (never overwrite): {tmp}")
        os.rename(src, tmp)  # APFS/NTFS: a case-only rename must go through another name
        os.rename(tmp, dst)
        return digest
    if digest is None:
        digest = sha256(src)
    if mode == "move" and same_device(src, os.path.dirname(dst)):
        if ident is not None and ml.file_ident(src) != tuple(ident):
            raise RuntimeError(f"source changed during apply: {src}")
        os.rename(src, dst)  # atomic, metadata preserved
    else:
        tmp = tmp or new_tmp_path(dst)
        if os.path.lexists(tmp):
            raise RuntimeError(f"temp path already exists (never overwrite): {tmp}")
        _copy_to_exclusive(src, tmp)
        try:
            if sha256(tmp) != digest:
                raise RuntimeError(f"copy verification failed: {src}")
            os.rename(tmp, dst)
        except Exception:
            try:
                if os.path.lexists(tmp):
                    os.remove(tmp)
            except OSError:
                pass
            raise
        if mode == "move":
            os.remove(src)
    return digest


def undo_op(rec):
    if rec["mode"] == "move":
        os.makedirs(os.path.dirname(rec["src"]), exist_ok=True)
        if not os.path.lexists(rec["src"]):
            shutil.move(rec["dst"], rec["src"])
    elif os.path.exists(rec["dst"]) and sha256(rec["dst"]) == rec["sha256"]:
        os.remove(rec["dst"])


# Every --flag this script accepts (#287: anything else, including an
# abbreviation like --appl, is refused with exit 2 instead of ignored).
_KNOWN_FLAGS = frozenset((
    "--mode", "--apply", "--dry-run", "--set-file-date", "--limit", "--jobs",
))


def _source_root_for(src, sources):
    """Longest recorded plan source root containing `src` (None when unknown)."""
    best = None
    for root in sources or ():
        try:
            if ml.path_inside(src, root) and (best is None or len(root) > len(best)):
                best = root
        except (OSError, TypeError, ValueError):
            continue
    return best


def main():
    ml.fix_stdio()
    args = [a for a in sys.argv[1:]]
    if not args or args[0].startswith("--"):
        print(__doc__)
        sys.exit(2)
    for i, tok in enumerate(args[1:], 1):  # #287: abbreviations are refused, never ignored
        if tok in ("--mode", "--limit", "--jobs"):
            if i + 1 >= len(args) or args[i + 1].startswith("--"):
                _usage("%s needs a value" % tok)
        elif tok.startswith("--") and tok not in _KNOWN_FLAGS:
            print("unknown option %s" % tok, file=sys.stderr)
            sys.exit(2)
    plan_path = os.path.abspath(args[0])
    mode = "copy"
    if "--mode" in args:
        mode = args[args.index("--mode") + 1]
    if mode not in ("copy", "move"):
        _usage("--mode must be copy or move")
    if "--apply" in args and "--dry-run" in args:
        _usage("--apply and --dry-run are mutually exclusive")
    dry = "--apply" not in args
    set_date = "--set-file-date" in args
    try:
        limit = int(args[args.index("--limit") + 1]) if "--limit" in args else None
    except ValueError:
        _usage("--limit needs an integer")
    jobs = _parse_jobs(args)

    try:
        plan = json.load(open(plan_path, encoding="utf-8"))
    except (OSError, ValueError) as exc:
        _usage("cannot read plan %s: %s" % (plan_path, exc))
    if plan.get("tool") != "media-organize" or plan.get("schema") != 1:
        if "schema" not in plan:
            _usage("refusing plan without a 'schema' key (made by an older scan.py): "
                   "re-run scan.py to make a new plan, then review it before applying")
        _usage(f"refusing plan with unsupported schema {plan.get('schema')!r} "
               f"(tool={plan.get('tool')!r}; this apply.py handles media-organize schema 1): "
               "update media-organize and re-run scan.py")
    recent_warn = _recent_skip_warning(plan)
    if recent_warn:
        print(recent_warn)
    journal = os.path.join(os.path.dirname(plan_path), "journal.jsonl")
    # WAL (#225): ops explained by an interrupted run (pending intentions
    # without apply) defer their missing-source/occupied-target verdict to the
    # triage below. Stale content (size/mtime) is still refused here.
    pend_keys = set()
    prev = []
    if os.path.exists(journal):
        prev = [json.loads(line) for line in open(journal, encoding="utf-8") if line.strip()]
        # last-wins: an undo disarms the dst so apply -> undo -> apply re-applies
        done_dst = set(armed_apply(prev))
        for r in uncovered_pendings(prev):
            if r.get("dir") == "apply":
                pend_keys.add((r["src"], r["dst"]))
    else:
        done_dst = set()
    dates = {g["main"]: g["date"]["datetime"] for g in plan["groups"]}

    groups = OrderedDict()
    for op in plan["operations"]:
        groups.setdefault(op["group"], []).append(op)

    # never touch a Photos library: sources, destinations, destination root (also via symlinks)
    ml.refuse_if_photos_library(plan.get("dest"), what="plan destination")
    for op in plan["operations"]:
        ml.refuse_if_photos_library(op["src"], what="source")
        ml.refuse_if_photos_library(op["dst"], what="destination")

    # pre-flight: sources unchanged, targets free
    problems = []
    total_ops = sum(len(ops) for ops in groups.values())
    progress("apply 1/2 preflight", 0, total_ops)
    _pi = 0
    for gid, ops in groups.items():
        for op in ops:
            _pi += 1
            progress("apply 1/2 preflight", _pi, total_ops)
            if op["dst"] in done_dst:
                continue
            explained = (op["src"], op["dst"]) in pend_keys
            if not os.path.exists(op["src"]):
                if explained:
                    continue  # explained by an interrupted run; the WAL triage decides
                problems.append(f"missing source: {op['src']}")
                continue
            st = os.stat(op["src"])
            if st.st_size != op["size"] or abs(st.st_mtime - op["mtime"]) > 1:
                problems.append(f"source changed since scan: {op['src']}")
            if os.path.lexists(op["dst"]) and not (os.path.exists(op["src"])
                                                   and os.path.samefile(op["src"], op["dst"])):
                if explained:
                    continue  # explained by an interrupted run; the WAL triage decides
                problems.append(f"target already exists: {op['dst']}")
            # SEC-CORE-08 (#394): the copy temp is now a unique hidden name
            # (recorded in the journal); legacy fixed-suffix names are ordinary
            # user files and are never touched or treated as ours here.
    if problems:
        print("REFUSED - re-run scan.py:\n  " + "\n  ".join(problems[:30]))
        if len(problems) > 30:
            print(f"  ... and {len(problems) - 30} more")
        sys.exit(1)

    # SPACE-PREFLIGHT: repeat the space forecast from the plan before the first
    # file (free space may have changed since the scan). Deterministic cost
    # lines only (copy/move needs), never free bytes, so stdout stays
    # byte-identical for any --jobs N and between runs.
    space_ops = []
    _space_groups = 0
    for gid, ops in groups.items():
        todo_space = [op for op in ops if op["dst"] not in done_dst]
        if not todo_space:
            continue
        if limit is not None and _space_groups >= limit:
            break
        _space_groups += 1
        space_ops.extend(todo_space)
    space_report = ml.storage_preflight(
        [{"path": op["src"], "size": op.get("size") or 0, "dst": op["dst"]}
         for op in space_ops],
        dest=plan.get("dest"), mode=mode)
    print(ml.storage_format_costs(space_report))
    if space_report["verdict"] != "fits":
        print(ml.storage_format_report(space_report))
        if space_report["verdict"] == "only-move":
            print("REFUSED - not enough free space for --mode copy; "
                  "--mode move fits (same-volume renames need no extra space)")
        else:
            print("REFUSED - not enough free space for --mode %s; no mode fits"
                  % mode)
        sys.exit(1)

    n_groups = n_ops = 0
    copy_lbl = "apply 2/2 " + mode
    total_bytes = sum(op.get("size", 0) for ops in groups.values() for op in ops
                      if op["dst"] not in done_dst)
    done_bytes = 0

    def _gb():
        return "%.1f/%.1f GB" % (done_bytes / 1e9, total_bytes / 1e9)

    # dry-run (the default) must not leave anything behind, not even the journal
    with open(journal, "a", encoding="utf-8") if not dry else nullcontext() as jf:
        progress(copy_lbl, 0, len(groups), _gb())
        # O-PAR (#162): the ordered work list first (same skip + --limit rule
        # as the serial loop), then groups run in threads and everything
        # observable - prints, FAILED lines, journal appends, progress - is
        # emitted back in plan order, so outputs are identical for any N.
        work = []
        for gid, ops in groups.items():
            todo = [op for op in ops if op["dst"] not in done_dst]
            if not todo:
                continue
            if limit is not None and len(work) >= limit:
                break
            work.append((gid, todo))
        # WAL (#225) triage: intentions of an interrupted run that still touch
        # this run's work block the re-run until undo.py resolves them.
        work_keys = {(op["src"], op["dst"]) for _gid, todo in work for op in todo}
        for r in uncovered_pendings(prev):
            if r.get("dir") != "apply" or (r["src"], r["dst"]) not in work_keys:
                continue
            why = _pending_evidence(r)
            if why:
                print("REFUSED - interrupted run left %s recorded but not completed "
                      "(kill/Ctrl+C mid-apply). Nothing was changed.\n"
                      "Restore first: python3 -I undo.py %s" % (why, journal))
                sys.exit(1)
        tmp_map = {}
        digest_map = {}
        root_map = {}
        ident_map = {}
        if not dry and work:
            # WAL (#225): every op's intention is durable (flush + fsync)
            # BEFORE the first mutation, in plan order, for any --jobs N.
            # Each pending record also carries the unique hidden temp path
            # for that op, so undo can clean only our own interrupted temp,
            # the SHA-256 of the source and its recorded source root (#654):
            # undo verifies the destination before moving it back, so a
            # foreign file left at the target by another run is never moved
            # to the original path, and a missing recorded root keeps the
            # record armed. Sources are hashed up front (in parallel when
            # --jobs > 1) before ANY pending line is written: a failed read
            # leaves no armed intentions behind.
            assert jf is not None  # --apply always opens the journal above
            sources = [os.path.abspath(s) for s in (plan.get("sources") or [])
                       if isinstance(s, str) and s]

            def _prep(item):
                gid, op = item
                try:
                    ident0 = ml.file_ident(op["src"])
                    digest = sha256(op["src"])
                    ident1 = ml.file_ident(op["src"])
                except OSError as exc:
                    return (gid, op, None, str(exc), None)
                if ident0 is not None and ident1 is not None and ident0 != ident1:
                    return (gid, op, None, "source changed while reading", None)
                ident = ident1 if ident0 is not None and ident1 is not None else None
                return (gid, op, digest, None, ident)

            todo_all = [(gid, op) for gid, todo in work for op in todo]
            if not todo_all:
                prepared = []
            elif jobs > 1 and len(todo_all) > 1:
                with ThreadPoolExecutor(max_workers=min(jobs, len(todo_all)),
                                        thread_name_prefix="apply-hash") as ex:
                    prepared = list(ex.map(_prep, todo_all))
            else:
                prepared = [_prep(item) for item in todo_all]
            bad = next((p for p in prepared if p[3] is not None), None)
            if bad is not None:
                print("REFUSED - cannot read source %s (%s); no file was changed."
                      % (bad[1]["src"], bad[3]))
                sys.exit(1)
            entries = []
            for gid, op, digest, _err, ident in prepared:
                key = (op["src"], op["dst"])
                try:
                    tmp = new_tmp_path(op["dst"])
                except (OSError, RuntimeError) as exc:
                    print("REFUSED - cannot allocate temp for %s (%s); no file was changed."
                          % (op["dst"], exc))
                    sys.exit(1)
                tmp_map[key] = tmp
                digest_map[key] = digest
                ident_map[key] = ident
                root_map[key] = _source_root_for(op["src"], sources)
                entries.append((gid, op, tmp, digest, root_map[key]))
            for gid, op, tmp, digest, src_root in entries:
                rec = {"action": "pending", "dir": "apply", "mode": mode,
                       "group": gid, "src": op["src"], "dst": op["dst"],
                       "dest_root": plan["dest"], "tmp": tmp,
                       "sha256": digest,
                       "time": dt.datetime.now().isoformat(timespec="seconds")}
                if src_root:
                    rec["src_root"] = src_root
                jf.write(json.dumps(rec, ensure_ascii=False) + "\n")
            jf.flush()
            os.fsync(jf.fileno())
        with _Heartbeat(copy_lbl, len(groups)):
            if dry:
                # dry-run prints only: never execute (same as the serial loop)
                results = [([], None)] * len(work)
            elif jobs > 1 and len(work) > 1:
                with ThreadPoolExecutor(max_workers=min(jobs, len(work)),
                                        thread_name_prefix="apply") as ex:
                    futs = [ex.submit(_apply_group, todo, mode, set_date, dates.get(gid),
                                      plan["dest"], tmp_map, digest_map, root_map, ident_map)
                            for gid, todo in work]
                    results = [f.result() for f in futs]
            else:
                results = [_apply_group(todo, mode, set_date, dates.get(gid), plan["dest"],
                                        tmp_map, digest_map, root_map, ident_map)
                           for gid, todo in work]
        for (gid, todo), (done, failed) in zip(work, results):
            progress(copy_lbl, n_groups, len(groups), _gb())
            if dry:
                for op in todo:
                    print(f"[dry-run] {mode} {op['src']} -> {op['dst']}")
                n_groups += 1
                n_ops += len(todo)
                done_bytes += sum(op.get("size", 0) for op in todo)
                continue
            if failed:
                print(failed)
                continue
            for rec in done:
                jf.write(json.dumps(rec, ensure_ascii=False) + "\n")
            jf.flush()
            n_groups += 1
            n_ops += len(done)
            done_bytes += sum(op.get("size", 0) for op in todo)
        progress(copy_lbl, len(groups), len(groups), _gb())
        if not dry:
            assert jf is not None  # --apply always opens the journal above
            jf.flush()
            os.fsync(jf.fileno())
    if not dry:
        compact_covered_pendings(journal)
        import csv
        mapping = os.path.join(os.path.dirname(plan_path), "mapping.csv")
        rows = [json.loads(l) for l in open(journal, encoding="utf-8") if l.strip()]
        # Last-wins per dst (#225): an apply re-arms a dst a previous undo
        # disarmed, so apply -> undo -> apply maps the re-applied file.
        armed = armed_apply(rows)
        with open(mapping, "w", newline="", encoding="utf-8") as mf:
            w = csv.writer(mf)
            w.writerow(["original_path", "new_path", "sha256", "mode", "time"])
            for _dst, r in armed.items():
                w.writerow([r["src"], r["dst"], r["sha256"], r["mode"], r["time"]])
    print(f"{'would apply (dry run; add --apply)' if dry else 'applied'}: {n_groups} group(s), {n_ops} file(s), mode={mode}"
          + ("" if dry else f"\njournal: {journal}  (undo: python3 -I undo.py {journal})"))


if __name__ == "__main__":
    main()
