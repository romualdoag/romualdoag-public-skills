#!/usr/bin/env python3
"""Revert what apply.py did (SPEC section 6.3), newest first, from PLAN_DIR/journal.jsonl.

Usage: python3 -I undo.py PLAN_DIR [--only ID,...] [--dry-run] [--jobs N]

Per converted item:
  - the converted file is removed ONLY if its SHA-256 still equals `target_sha256`; otherwise the
    item is refused and reported (you changed it, nothing is lost);
  - the original is restored from the backup only if the backup still matches `backup_sha256`
    (times restored); the original path must be free (or be the converted file itself);
  - renamed sidecars are renamed back; extracted bitmap-subtitle `.mks` sidecars are removed (same SHA rule);
  - `beside` items: only the new file is removed (same SHA rule), the original was never moved.
Each success appends an `undo` line, so running undo twice is a no-op.
Exit codes: 0 ok, 1 some items refused, 2 usage error.

--jobs N: verify+restore N items on threads (default 1 = serial). Items are
independent (targets are unique per plan); the journal lines are still
appended newest-first in the parent, so the journal is identical for any N
(C-PAR2 #163).
"""
import argparse
import concurrent.futures as cf
import os
import shutil
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import convio as io_  # noqa: E402
import medialib as ml  # noqa: E402


def same_dev(a, b):
    return os.stat(a).st_dev == os.stat(b).st_dev


def undo_item(rec, dry):
    src, target, backup = rec["src"], rec["target"], rec.get("backup")
    if not os.path.isfile(target):
        return "refused", "converted file is gone: " + target
    if io_.sha256_file(target) != rec["target_sha256"]:
        return "refused", "converted file changed since conversion, kept: " + target
    subs = rec.get("subtitle_sidecars") or []  # [[path, sha256]] of extracted bitmap-subtitle .mks files
    for path, sha in subs:
        if not os.path.isfile(path):
            return "refused", "subtitle sidecar is gone: " + path
        if io_.sha256_file(path) != sha:
            return "refused", "subtitle sidecar changed since conversion, kept: " + path
    if rec["mode"] == "beside":
        if dry:
            return "dry", "would remove %s%s" % (target, "".join(" + " + p for p, _h in subs))
        os.remove(target)
        for path, _sha in subs:
            os.remove(path)
        return "undone", "removed %s (original untouched)" % target
    if not backup or not os.path.isfile(backup):
        return "refused", "backup is missing: %s" % backup
    if io_.sha256_file(backup) != rec["backup_sha256"]:
        return "refused", "backup changed, not restoring: " + backup
    if os.path.lexists(src) and src != target:
        return "refused", "original path is occupied: " + src
    if dry:
        return "dry", "would restore %s from backup" % src
    aside = None
    if src == target:  # same name (e.g. MP4 -> MP4): park the converted file, restore, then drop it
        aside = os.path.join(os.path.dirname(target), ".%s.mcv-undo.tmp" % os.path.basename(target))
        os.rename(target, aside)
    try:
        os.makedirs(os.path.dirname(src), exist_ok=True)
        if same_dev(os.path.dirname(backup), os.path.dirname(src)):
            os.rename(backup, src)
        else:
            shutil.copy2(backup, src)
            if io_.sha256_file(src) != rec["backup_sha256"]:
                os.remove(src)
                raise OSError("restored copy failed verification")
            os.remove(backup)
        if io_.sha256_file(src) != rec["src_sha256"]:
            raise OSError("restored file does not match the original SHA-256")
    except OSError as e:
        if aside and os.path.exists(aside) and not os.path.lexists(target):
            os.rename(aside, target)
        return "refused", "restore failed, converted file kept: %s" % e
    if aside:
        os.remove(aside)
    elif os.path.exists(target):
        os.remove(target)
    for path, _sha in subs:
        os.remove(path)
    for old, new in rec.get("sidecars", []):
        d = os.path.dirname(src)
        o, n = os.path.join(d, old), os.path.join(d, new)
        if os.path.isfile(n) and not os.path.lexists(o):
            os.rename(n, o)
    return "undone", "restored %s" % src


def main(argv=None):
    ml.fix_stdio()
    ap = argparse.ArgumentParser()
    ap.add_argument("plan_dir")
    ap.add_argument("--only")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--jobs", type=int, default=1, metavar="N",
                    help="restore N items on threads (default 1 = serial); journal identical for any N")
    a = ap.parse_args(sys.argv[1:] if argv is None else argv)
    if a.jobs is None:
        a.jobs = 1
    if a.jobs < 1:
        ap.error("--jobs must be >= 1")
    plan_dir = a.plan_dir
    if os.path.isfile(plan_dir):
        plan_dir = os.path.dirname(os.path.abspath(plan_dir))
    recs = io_.read_journal(plan_dir)
    for r in recs:
        if r.get("op") == "convert":
            ml.refuse_if_photos_library(r.get("src"), r.get("target"), r.get("backup"),
                                        *[p for p, _h in r.get("subtitle_sidecars") or []], what="journal path")
    state = io_.item_state(recs)
    only = set(a.only.split(",")) if a.only else None
    todo = [r for r in recs if r.get("op") == "convert" and r.get("status") == "done"
            and state.get(r["id"]) == "done" and (not only or r["id"] in only)]
    ordered = list(reversed(todo))  # newest first, like the serial loop below
    refused = 0
    if a.jobs == 1 or not ordered:
        for rec in ordered:
            status, msg = undo_item(rec, a.dry_run)
            print("[%s] %s: %s" % (rec["id"], status, msg))
            if status == "refused":
                refused += 1
            elif status == "undone":
                io_.append_journal(plan_dir, {"op": "undo", "id": rec["id"], "status": "undone", "src": rec["src"],
                                              "target": rec["target"]})
                if rec.get("backup") and rec.get("backup_root"):
                    root = rec["backup_root"]
                    # the default backup folder is removed too once empty; a user-chosen folder is kept
                    stop = os.path.dirname(root) if os.path.basename(root) == "media-convert-backup" else root
                    io_.remove_if_empty_upto(os.path.dirname(rec["backup"]), stop)
    else:
        # C-PAR2 #163: hashing (the slow part) runs on threads; the journal
        # and the prints still drain newest-first in the parent, so the
        # journal is identical for any --jobs.
        with cf.ThreadPoolExecutor(max_workers=min(a.jobs, len(ordered)),
                                   thread_name_prefix="mcv-undo") as ex:
            got = list(ex.map(lambda rec: undo_item(rec, a.dry_run), ordered))
        for rec, (status, msg) in zip(ordered, got):
            print("[%s] %s: %s" % (rec["id"], status, msg))
            if status == "refused":
                refused += 1
            elif status == "undone":
                io_.append_journal(plan_dir, {"op": "undo", "id": rec["id"], "status": "undone", "src": rec["src"],
                                              "target": rec["target"]})
                if rec.get("backup") and rec.get("backup_root"):
                    root = rec["backup_root"]
                    stop = os.path.dirname(root) if os.path.basename(root) == "media-convert-backup" else root
                    io_.remove_if_empty_upto(os.path.dirname(rec["backup"]), stop)
    if not a.dry_run:
        io_.write_mapping(plan_dir)
    print("%d item(s) %s, %d refused" % (len(todo) - refused, "would be reverted" if a.dry_run else "processed", refused))
    return 1 if refused else 0


if __name__ == "__main__":
    sys.exit(main())
