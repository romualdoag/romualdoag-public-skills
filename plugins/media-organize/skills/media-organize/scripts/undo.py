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


def main():
    if len(sys.argv) < 2:
        print(__doc__)
        sys.exit(2)
    journal = os.path.abspath(sys.argv[1])
    dry = "--dry-run" in sys.argv
    recs = [json.loads(l) for l in open(journal, encoding="utf-8") if l.strip()]
    for r in recs:
        if r.get("action") == "apply":
            ml.refuse_if_photos_library(r["src"], what="journal source")
            ml.refuse_if_photos_library(r["dst"], what="journal destination")
    undone = {r["dst"] for r in recs if r.get("action") == "undo"}
    todo = [r for r in recs if r.get("action") == "apply" and r["dst"] not in undone]
    jobs = _parse_jobs(sys.argv[1:])
    kept, ok, dirs = [], 0, set()
    # O-PAR (#162): records are independent (own src/dst), so they revert in
    # threads; everything observable - dry-run prints, journal appends, kept
    # messages, progress - is emitted back in revert (newest-first) order, so
    # the restored tree and the journal are identical for any N.
    ordered = list(reversed(todo))
    progress("undo 1/1", 0, len(todo))
    with _Heartbeat("undo 1/1", len(todo)):
        if jobs > 1 and len(ordered) > 1:
            with ThreadPoolExecutor(max_workers=min(jobs, len(ordered)),
                                    thread_name_prefix="undo") as ex:
                futs = [ex.submit(_undo_record, r, dry) for r in ordered]
                results = [f.result() for f in futs]
        else:
            results = [_undo_record(r, dry) for r in ordered]
    with open(journal, "a", encoding="utf-8") as jf:
        for _ui, (r, (kind, payload)) in enumerate(zip(ordered, results), 1):
            progress("undo 1/1", _ui - 1, len(todo))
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
        progress("undo 1/1", len(todo), len(todo))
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
