#!/usr/bin/env python3
"""Revert what apply.py did, using its journal.

Usage: python3 -I undo.py PLAN_DIR/journal.jsonl [--dry-run] [--jobs N]

--jobs N (default: CPUs; 1 = serial): revert up to N records in parallel
(threads). Records are independent (own src/dst); results are collected in
revert (newest-first) order and the journal is appended serially, so the
restored tree and the journal are identical for any N (except the
per-line wall-clock `time` stamps). --jobs 0 is refused.

- mode=move: each file is moved back to its original path (never overwriting
  something that appeared there in the meantime);
- mode=copy: each copy is removed ONLY if it is still byte-identical (SHA-256)
  to what was copied - a copy you edited afterwards is kept and reported.
Empty folders left behind in the destination are removed. Operations are
reverted newest first, and the journal records each undo.

Write-ahead (#225): intentions of an interrupted apply run (`pending` lines
without `apply`) are resolved first - restored, adopted, or reported - then
the normal pass runs with its own `pending` intentions fsync'd before the
first revert. Covered intentions are compacted away, so a complete journal
is byte-identical for any --jobs N.
"""
import datetime as dt
import hashlib
import json
import os
import shutil
import sys
import time
from concurrent.futures import ThreadPoolExecutor

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import medialib as ml  # noqa: E402
import apply as ap  # noqa: E402  (WAL helpers: uncovered_pendings/compact; same dir, no cycle)


# ---- incremental stderr progress (O-PROG, #125) --------------------------------
# Local helper on purpose: the shared copy (scripts/medialib.py) must stay
# byte-identical to shared/medialib.py (tools/sync_shared.py --check gate), so
# these ~20 lines live here instead of there. Progress goes to stderr ONLY -
# stdout is a contract (run_tests.py asserts byte-identical undo output).
# Lines carry counts only, never file names (privacy: stderr is pasted into
# PRs). Small runs stay silent unless MEDIA_ORGANIZE_PROGRESS=1; only large
# journals (200+ records) report. First and last call per (label, total) always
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


def _parse_jobs(args):
    """--jobs value: default CPUs; 1 = serial. Refuses 0/negative/non-integer."""
    if "--jobs" not in args:
        return _default_jobs()
    try:
        n = int(args[args.index("--jobs") + 1])
    except (IndexError, ValueError):
        sys.exit("--jobs needs an integer >= 1")
    if n < 1:
        sys.exit("--jobs must be >= 1")
    return n


class _Heartbeat:
    """Periodic stderr 'still working' tick around one long blocking stretch.

    Count-based progress() stays silent inside a single slow step; the
    heartbeat ticks every interval so an operator can tell 'working' from
    'stuck'. Stderr only, labels/counts only (privacy, like progress());
    silent unless progress is on (same gate as progress()). Daemon thread:
    never blocks exit, never writes after stop(). Start with `with`.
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


def _undo_record(r, dry):
    """Revert one journal record (worker: no prints, no journal writes).

    Returns (kind, payload): ("gone", None) when the copy is already gone,
    ("kept", message) when it must stay, ("dry", line) for a dry-run print,
    ("ok", dir_entry) on success - (dst dir, dest root) for the later
    empty-folder cleanup.
    """
    dst, src = r["dst"], r["src"]
    if not os.path.exists(dst):
        return "gone", None
    if r["mode"] == "move":
        if os.path.lexists(src):
            return "kept", f"original path is occupied, left in place: {dst}"
        if dry:
            return "dry", f"[dry-run] move back {dst} -> {src}"
        os.makedirs(os.path.dirname(src), exist_ok=True)
        shutil.move(dst, src)
    else:
        if sha256(dst) != r["sha256"]:
            return "kept", f"changed after copy, kept: {dst}"
        if dry:
            return "dry", f"[dry-run] remove copy {dst}"
        os.remove(dst)
    return "ok", (os.path.dirname(dst),
                  os.path.abspath(r.get("dest_root") or os.path.dirname(dst)))


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _pending_state(r):
    """Filesystem truth for one uncovered `pending` intention.

    Returns (op, note) with op in {"move-back", "remove-dst", "adopt",
    "noop", "impossible"}. Copy mode can verify against the live source
    (never deleted); move mode trusts only atomic-rename states and
    live-vs-live equality. `dir` decides the ambiguous middle: "apply"
    reverts toward the pre-run state, "undo" performs the restore that never
    got journaled. Anything unverifiable is "impossible" (reported, never
    touched).
    """
    src, dst = r["src"], r["dst"]
    exists_src, exists_dst = os.path.exists(src), os.path.lexists(dst)
    if r.get("dir") == "undo":
        if not exists_dst and exists_src:
            return "adopt", ""
        if exists_dst and not exists_src:
            return "move-back", ""
        if exists_dst and exists_src:
            return "impossible", "original path is occupied: %s" % src
        return "impossible", "cannot restore, neither side is intact: %s" % dst
    if r.get("mode") == "copy":
        # The source is never deleted in copy mode: orphan copies are
        # verified live-vs-live, so no stored digest is needed.
        if not exists_src:
            return "impossible", "source is gone: %s" % src
        if not exists_dst:
            if os.path.lexists(dst + ".media-organize-tmp"):
                return "clean-tmp", ""
            return "noop", ""
        try:
            same = sha256(dst) == sha256(src)
        except OSError:
            return "impossible", "cannot verify: %s" % dst
        if same:
            return "remove-dst", ""
        return "impossible", "target is not our copy, kept: %s" % dst
    # move mode: same-disk renames are atomic (exactly one side exists);
    # cross-disk leaves verified copies (do_op verifies before deleting).
    tmp = dst + ".media-organize-tmp"
    case_tmp = dst + ".media-organize-case"
    if exists_src and not exists_dst:
        if os.path.lexists(tmp):
            return "clean-tmp", ""
        return "noop", ""
    if not exists_src and exists_dst:
        return "move-back", ""
    if exists_src and exists_dst:
        try:
            same = sha256(dst) == sha256(src)
        except OSError:
            return "impossible", "cannot verify: %s" % dst
        if same:
            return "remove-dst", ""
        return "impossible", "target is not our file, kept: %s" % dst
    # Neither side exists: a case-only rename may sit at its temp name.
    if os.path.lexists(case_tmp) and not exists_dst:
        return "move-back-case", ""
    return "impossible", "cannot restore, neither side is intact: %s" % dst


def _restore_pending(rec, kind, dry):
    """Revert one pending intention (worker: no prints, no journal writes).

    Returns (kind, payload) with the same protocol as _undo_record.
    """
    src, dst = rec["src"], rec["dst"]
    actual = dst
    if kind in ("move-back", "move-back-case"):
        actual = dst if kind == "move-back" else dst + ".media-organize-case"
        if not os.path.lexists(actual):
            return "gone", None
        if os.path.lexists(src):
            return "kept", "original path is occupied, left in place: %s" % dst
        if dry:
            return "dry", "[dry-run] move back %s -> %s" % (actual, src)
        os.makedirs(os.path.dirname(src), exist_ok=True)
        shutil.move(actual, src)
    elif kind == "remove-dst":
        if not os.path.lexists(dst):
            return "gone", None
        if dry:
            return "dry", "[dry-run] remove orphan %s" % dst
        os.remove(dst)
    elif kind == "clean-tmp":
        # Interrupted copy path: the source is intact and the target was
        # never placed. Removing our own temp file is junk cleanup, not a
        # user-data operation, so the caller journals nothing for it.
        if dry:
            return "dry", "[dry-run] remove temp file(s) for %s" % dst
        for tmp in (dst + ".media-organize-tmp", dst + ".media-organize-case"):
            if os.path.lexists(tmp):
                os.remove(tmp)
        return "tmp", None
    else:  # pragma: no cover - defensive: unknown kinds never queue
        return "kept", "unknown restore kind, kept: %s" % dst
    # Temp files of our own interrupted copy path are redundant once the
    # source is intact and the target is gone.
    for tmp in (dst + ".media-organize-tmp", dst + ".media-organize-case"):
        if tmp != actual and os.path.lexists(tmp) and os.path.exists(src) \
                and not os.path.lexists(dst):
            try:
                os.remove(tmp)
            except OSError:
                pass
    return "ok", (os.path.dirname(dst),
                  os.path.abspath(rec.get("dest_root") or os.path.dirname(dst)))


def main():
    if len(sys.argv) < 2:
        print(__doc__)
        sys.exit(2)
    _skip = False  # #287: abbreviations are refused, never ignored
    for tok in sys.argv[2:]:
        if _skip:
            _skip = False
            continue
        if tok == "--jobs":
            _skip = True  # its integer value follows; validated in _parse_jobs
            continue
        if tok.startswith("--") and tok != "--dry-run":
            print("unknown option %s" % tok, file=sys.stderr)
            sys.exit(2)
    journal = os.path.abspath(sys.argv[1])
    dry = "--dry-run" in sys.argv
    recs = [json.loads(l) for l in open(journal, encoding="utf-8") if l.strip()]
    for r in recs:
        if r.get("action") in ("apply", "pending"):
            ml.refuse_if_photos_library(r["src"], what="journal source")
            ml.refuse_if_photos_library(r["dst"], what="journal destination")
    # Last-wins per dst (#225): an apply re-arms a dst a previous undo
    # disarmed, so apply -> undo -> apply is revertible again.
    armed = {}
    for r in recs:
        if r.get("action") == "apply" and r.get("dst"):
            armed[r["dst"]] = r
        elif r.get("action") == "undo" and r.get("dst") in armed:
            del armed[r["dst"]]
    todo = [armed[dst] for dst in reversed(list(armed))]
    jobs = _parse_jobs(sys.argv[1:])
    kept, ok, dirs = [], 0, set()
    # WAL (#225) pending pass first: intentions of an interrupted run are
    # resolved before anything else. Each record is independent (own src/dst);
    # success journals one undo line, failure is reported and retried later.
    ptodo = []
    for r in ap.uncovered_pendings(recs):
        op, note = _pending_state(r)
        if op == "noop":
            continue
        if op == "impossible":
            kept.append(note)
            continue
        if op == "adopt":
            if dry:
                print("[dry-run] adopt completed restore %s -> %s" % (r["dst"], r["src"]))
                continue
            ptodo.append((r, "adopt"))
            continue
        if dry:
            print(_restore_pending(r, op, True)[1])
            continue
        ptodo.append((r, op))
    # O-PAR (#162): records are independent (own src/dst), so they revert in
    # threads; everything observable - dry-run prints, journal appends, kept
    # messages, progress - is emitted back in revert (newest-first) order, so
    # the restored tree and the journal are identical for any N.
    # Dsts the pending pass is about to touch are excluded here: their state
    # is in flight and the pending pass journals for them.
    pend_dsts = {r["dst"] for r, op in ptodo if op != "adopt"}
    todo = [r for r in todo if r["dst"] not in pend_dsts]
    ordered = list(reversed(todo))
    pordered = list(reversed(ptodo))
    progress("undo 1/1", 0, len(todo) + len(pordered))
    with _Heartbeat("undo 1/1", len(todo) + len(pordered)):
        def _guarded(rec, kind):
            try:
                return _restore_pending(rec, kind, dry)
            except Exception as e:  # noqa: BLE001 - one bad intention never aborts the pass
                return "kept", "not restored - %s" % e

        if jobs > 1 and len(pordered) > 1:
            with ThreadPoolExecutor(max_workers=min(jobs, len(pordered)),
                                    thread_name_prefix="undo-wal") as ex:
                futs = [ex.submit(_guarded, r, op) for r, op in pordered]
                pres = [f.result() for f in futs]
        else:
            pres = [_guarded(r, op) for r, op in pordered]
        if jobs > 1 and len(ordered) > 1:
            with ThreadPoolExecutor(max_workers=min(jobs, len(ordered)),
                                    thread_name_prefix="undo") as ex:
                futs = [ex.submit(_undo_record, r, dry) for r in ordered]
                results = [f.result() for f in futs]
        else:
            results = [_undo_record(r, dry) for r in ordered]
    with open(journal, "a", encoding="utf-8") as jf:
        _ui = 0
        resolved = set()
        for (r, op), (kind, payload) in zip(pordered, pres):
            progress("undo 1/1", _ui, len(todo) + len(pordered))
            _ui += 1
            if kind == "gone":
                continue  # raced away between classify and restore; nothing to do
            if kind == "tmp":
                continue  # junk cleanup, not a user-data operation: not journaled
            if kind == "kept":
                kept.append(payload)
                continue
            if kind == "dry":
                print(payload)
                continue
            if op == "adopt":
                jf.write(json.dumps({"action": "undo", "dst": r["dst"],
                                     "time": dt.datetime.now().isoformat(timespec="seconds")}) + "\n")
                resolved.add(r["dst"])
                ok += 1
                continue
            dirs.add(payload)
            jf.write(json.dumps({"action": "undo", "dst": r["dst"],
                                 "time": dt.datetime.now().isoformat(timespec="seconds")}) + "\n")
            resolved.add(r["dst"])
            ok += 1
        if todo and not dry:
            # WAL (#225) for the restore itself: intentions durable before
            # the first revert, in revert order, for any --jobs N.
            for r in ordered:
                jf.write(json.dumps(dict(r, action="pending", dir="undo",
                                         time=dt.datetime.now().isoformat(timespec="seconds")),
                                    ensure_ascii=False) + "\n")
            jf.flush()
            os.fsync(jf.fileno())
        for _ui2, (r, (kind, payload)) in enumerate(zip(ordered, results), 1):
            progress("undo 1/1", _ui + _ui2 - 1, len(todo) + len(pordered))
            if r["dst"] in resolved:
                continue
            if kind == "gone":
                kept.append(f"already gone: {r['dst']}")
                continue
            if kind == "kept":
                kept.append(payload)
                continue
            if kind == "dry":
                print(payload)
                continue
            dirs.add(payload)
            jf.write(json.dumps({"action": "undo", "dst": r["dst"],
                                 "time": dt.datetime.now().isoformat(timespec="seconds")}) + "\n")
            ok += 1
        progress("undo 1/1", len(todo) + len(pordered), len(todo) + len(pordered))
        if not dry:
            jf.flush()
            os.fsync(jf.fileno())
    if not dry:
        ap.compact_covered_pendings(journal)
    # remove folders emptied by the undo, but never the destination root or anything above it
    for d, root in sorted(dirs, key=lambda x: len(x[0]), reverse=True):
        d = os.path.abspath(d)
        while d.startswith(root + os.sep) and os.path.isdir(d) and not os.listdir(d):
            os.rmdir(d)
            d = os.path.dirname(d)
    print(f"{'would revert' if dry else 'reverted'}: {ok if not dry else len(todo)} operation(s)")
    for k in kept:
        print("  " + k)


if __name__ == "__main__":
    main()
