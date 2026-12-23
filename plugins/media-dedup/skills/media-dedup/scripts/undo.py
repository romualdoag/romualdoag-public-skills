#!/usr/bin/env python3
"""Restore what apply.py quarantined, using its journal.

Usage: python3 -I undo.py PLAN_DIR/journal.jsonl [--dry-run]

Each unit (a duplicate plus its sidecars / Live Photo partner) is restored as a whole, back to its
original path. A unit is REFUSED (left untouched, listed) when any of its files is missing from the
quarantine, changed since apply (SHA-256 differs) or when something now occupies an original path.
Empty quarantine folders are removed.

`--merge-metadata` sidecars are restored too: an XMP sidecar the merge created is removed again;
one it extended is restored byte-identically from the journaled backup (older journals without a
backup fall back to restoring prior tags). A merge whose sidecar changed since the merge is
REFUSED and kept. The journal records every undo; re-running is safe.
Exit codes: 0 ok, 1 some unit could not be restored, 2 usage.
"""
import json
import os
import shutil
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import apply as ap  # noqa: E402
import medialib as ml  # noqa: E402


def undo_merge(rec, dry):
    """Restore one xmp-merge record. Returns None on success, else the refusal reason."""
    xmp = rec["xmp"]
    if not os.path.exists(xmp):
        return "missing: %s" % xmp
    if ap.sha256(xmp) != rec["sha_after"]:
        return "changed since merge, kept: %s" % xmp
    if dry:
        return None
    backup = rec.get("backup")
    if backup:
        # original sidecar was backed up byte-identically before the merge
        if not os.path.isfile(backup):
            return "backup missing for %s: %s" % (xmp, backup)
        try:
            shutil.copy2(backup, xmp)
            if rec.get("prior_sha") and ap.sha256(xmp) != rec["prior_sha"]:
                return "backup content mismatch for %s: %s" % (xmp, backup)
            if rec.get("prior_mtime_ns") is not None:
                os.utime(xmp, ns=(rec.get("prior_atime_ns", rec["prior_mtime_ns"]),
                                  rec["prior_mtime_ns"]))
        except OSError as exc:
            return "cannot restore backup for %s: %s" % (xmp, exc)
        return None
    if rec.get("prior_sha") is None:
        # the merge created this sidecar: remove it again
        os.unlink(xmp)
        return None
    if shutil.which("exiftool") is None:
        return "exiftool not found for %s (run check_prereqs.sh)" % xmp
    # the merge extended an existing sidecar: put the prior tags back
    cmd = ["exiftool", "-overwrite_original", "-q", "-q"]
    for xtag, value in (rec.get("prior_tags") or {}).items():
        cmd.append("-%s=%s" % (xtag, value) if value not in (None, "") else "-%s=" % xtag)
    cmd.append(os.path.abspath(xmp))
    # error text may echo the file name: never let the locale kill the undo.
    p = subprocess.run(cmd, capture_output=True, text=True, errors="replace")
    if p.returncode != 0:
        return "exiftool restore failed for %s: %s" % (xmp, (p.stderr or p.stdout).strip()[-300:])
    return None


def main(argv=None):
    ml.fix_stdio()
    argv = sys.argv[1:] if argv is None else argv
    if "-h" in argv or "--help" in argv:
        print(__doc__)
        return 0
    journal = None
    dry = False
    for x in argv:
        if x == "--dry-run":
            dry = True
        elif x.startswith("-"):
            print("unknown option %s\n\n%s" % (x, __doc__))
            return 2
        elif journal is None:
            journal = x
        else:
            print("unexpected argument %s\n\n%s" % (x, __doc__))
            return 2
    if journal is None:
        print(__doc__)
        return 2
    journal = os.path.abspath(journal)
    recs = ap.read_journal(journal)
    # Files permanently released by apply.py --release-quarantine cannot be
    # restored; report them explicitly instead of as a generic missing file.
    released = {}
    for r in recs:
        if r.get("action") == "release" and r.get("dst"):
            if r.get("status") == "released" or (
                    r.get("status") == "releasing" and not os.path.lexists(r["dst"])):
                released[r["dst"]] = r
    deleted = {}
    for r in recs:
        if r.get("action") == "delete" and r.get("src"):
            if r.get("status") == "deleted" or (
                    r.get("status") == "deleting" and not os.path.lexists(r["src"])):
                deleted[r["src"]] = r
    units = {}
    for r in ap.live_records(recs).values():
        if r["dst"] in released:
            continue
        units.setdefault(r["unit"], []).append(r)
    for r in recs:
        if r.get("action") == "apply":
            ml.refuse_if_photos_library(r["src"], r["dst"], what="journal path")
        elif r.get("action") == "xmp-merge":
            ml.refuse_if_photos_library(r["keeper"], r["xmp"], what="journal path")
    bad, ok_units, ok_files = [], 0, 0
    # A dry run must not touch anything: the journal is opened for append only when an
    # undo will really be recorded (fclones documents the same --dry-run contract).
    jf = open(journal, "a", encoding="utf-8") if not dry else None
    try:
        merges = ap.merged_live(recs)
        for keeper, rec in sorted(merges.items()):
            why = undo_merge(rec, dry)
            if why:
                bad.append("merge of %s not restored - %s" % (keeper, why))
                continue
            if dry:
                print("[dry-run] unmerge %s (prior %s)" % (
                    rec["xmp"], "absent - would remove" if rec.get("prior_sha") is None
                    else ("backup - would restore byte-identically" if rec.get("backup")
                          else "sidecar - would restore prior tags")))
                ok_units += 1
                ok_files += 1
                continue
            assert jf is not None  # only a real undo opens the journal for append
            jf.write(json.dumps({"action": "undo", "dst": rec["xmp"], "src": keeper,
                                 "merge": keeper, "time": ap.now()}, ensure_ascii=False) + "\n")
            jf.flush()
            ok_units += 1
            ok_files += 1
        for uid, rs in units.items():
            why = None
            for r in rs:
                if not os.path.exists(r["dst"]):
                    why = "missing: %s" % r["dst"]
                elif ap.sha256(r["dst"]) != r["sha256"]:
                    why = "changed since apply, kept: %s" % r["dst"]
                elif os.path.lexists(r["src"]):
                    why = "original path is occupied: %s" % r["src"]
                if why:
                    break
            if why:
                bad.append("unit %s not restored - %s" % (uid, why))
                continue
            if dry:
                for r in rs:
                    print("[dry-run] restore %s -> %s" % (r["dst"], r["src"]))
                ok_units += 1
                ok_files += len(rs)
                continue
            done = []
            try:
                for r in rs:
                    ap.move_file(r["dst"], r["src"], r["sha256"])
                    done.append(r)
            except Exception as e:  # noqa: BLE001
                try:
                    for r in reversed(done):
                        ap.move_file(r["src"], r["dst"], r["sha256"])
                except Exception as re:  # noqa: BLE001 - a failed rollback must not escape main()
                    bad.append("unit %s NOT restored - %s; ROLLBACK FAILED: %s "
                               "(unit left split, fix by hand)" % (uid, e, re))
                else:
                    bad.append("unit %s not restored - %s (rolled back)" % (uid, e))
                continue
            for r in done:
                jf.write(json.dumps({"action": "undo", "dst": r["dst"], "src": r["src"], "time": ap.now()},
                                    ensure_ascii=False) + "\n")
                ap.prune_empty(os.path.dirname(r["dst"]), os.path.dirname(r["quarantine_root"]))
            jf.flush()
            ok_units += 1
            ok_files += len(done)
    finally:
        if jf is not None:
            jf.close()
    if not dry:
        ap.write_mapping(journal)
    print("%s: %d unit(s), %d file(s)" % ("would restore" if dry else "restored", ok_units, ok_files))
    for b in bad:
        print("  " + b)
    if released:
        print("cannot be restored (permanently released by --release-quarantine): %d file(s)"
              % len(released))
        for p in sorted(released):
            print("  " + p)
    if deleted:
        print("deleted at the user's request, cannot be restored: %d file(s)" % len(deleted))
        for p in sorted(deleted):
            print("  " + p)
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
