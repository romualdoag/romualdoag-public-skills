#!/usr/bin/env python3
"""Revert what apply.py did, using its journal.

Usage: python3 -I undo.py PLAN_DIR/journal.jsonl [--dry-run]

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
    kept, ok, dirs = [], 0, set()
    progress("undo 1/1", 0, len(todo))
    with open(journal, "a", encoding="utf-8") as jf:
        for _ui, r in enumerate(reversed(todo), 1):
            progress("undo 1/1", _ui - 1, len(todo))
            dst, src = r["dst"], r["src"]
            if not os.path.exists(dst):
                kept.append(f"already gone: {dst}")
                continue
            if r["mode"] == "move":
                if os.path.lexists(src):
                    kept.append(f"original path is occupied, left in place: {dst}")
                    continue
                if dry:
                    print(f"[dry-run] move back {dst} -> {src}")
                    continue
                os.makedirs(os.path.dirname(src), exist_ok=True)
                shutil.move(dst, src)
            else:
                if sha256(dst) != r["sha256"]:
                    kept.append(f"changed after copy, kept: {dst}")
                    continue
                if dry:
                    print(f"[dry-run] remove copy {dst}")
                    continue
                os.remove(dst)
            dirs.add((os.path.dirname(dst), os.path.abspath(r.get("dest_root") or os.path.dirname(dst))))
            jf.write(json.dumps({"action": "undo", "dst": dst,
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
