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

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import medialib as ml  # noqa: E402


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
    with open(journal, "a", encoding="utf-8") as jf:
        for r in reversed(todo):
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
