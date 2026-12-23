#!/usr/bin/env python3
"""Restore what media-declutter apply.py quarantined, using its journal.

Usage: python3 -I undo.py PLAN_DIR/journal.jsonl [--dry-run]

Each capture unit (media + sidecars + Takeout JSON) is restored as a whole,
back to its original path. A unit is REFUSED (left untouched, listed) when a
file is missing from the quarantine, changed since apply (SHA-256 differs) or
when something now occupies an original path. Empty quarantine folders are
removed. Files permanently deleted at the user's request are reported as
"deleted at the user's request, cannot be restored".

The journal records every undo; re-running is safe.
Exit codes: 0 ok, 1 some unit could not be restored, 2 usage.
"""
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import apply as ap  # noqa: E402 - move/journal primitives
import medialib as ml  # noqa: E402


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
    if not os.path.isfile(journal):
        print("undo: journal not found: %s" % journal)
        return 1
    ml.refuse_if_photos_library(journal, what="journal")
    recs = ap.read_journal(journal)
    deleted = {}
    for r in recs:
        if r.get("action") == "delete" and r.get("src"):
            if r.get("status") == "deleted" or (
                    r.get("status") == "deleting" and not os.path.lexists(r["src"])):
                deleted[r["src"]] = r
    units = {}
    for r in ap.live_records(recs).values():
        units.setdefault(r.get("unit") or r["src"], []).append(r)
    for r in recs:
        if r.get("action") == "apply":
            ml.refuse_if_photos_library(r["src"], r["dst"], what="journal path")
    bad, ok_units, ok_files = [], 0, 0
    jf = open(journal, "a", encoding="utf-8") if not dry else None
    try:
        for uid, rs in sorted(units.items()):
            why = None
            for r in rs:
                if not os.path.isfile(r["dst"]) or os.path.islink(r["dst"]):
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
            assert jf is not None  # only a real undo opens the journal
            done = []
            try:
                for r in rs:
                    ap.move_file(r["dst"], r["src"], r["sha256"])
                    done.append(r)
            except Exception as exc:  # noqa: BLE001
                try:
                    for r in reversed(done):
                        ap.move_file(r["src"], r["dst"], r["sha256"])
                except Exception as rexc:  # noqa: BLE001
                    bad.append("unit %s NOT restored - %s; ROLLBACK FAILED: %s "
                               "(unit left split, fix by hand)" % (uid, exc, rexc))
                else:
                    bad.append("unit %s not restored - %s (rolled back)" % (uid, exc))
                continue
            for r in done:
                ap._journal_write(jf, {"action": "undo", "dst": r["dst"],
                                       "src": r["src"], "unit": uid,
                                       "time": ap.now()})
                ap.prune_empty(os.path.dirname(r["dst"]), r.get("quarantine_root")
                               or os.path.dirname(r["dst"]))
            jf.flush()
            ok_units += 1
            ok_files += len(done)
    finally:
        if jf is not None:
            jf.close()
    if not dry:
        ap.write_mapping(journal)
    print("%s: %d unit(s), %d file(s)"
          % ("would restore" if dry else "restored", ok_units, ok_files))
    for b in bad:
        print("  " + b)
    if deleted:
        print("deleted at the user's request, cannot be restored: %d file(s)"
              % len(deleted))
        for p in sorted(deleted):
            print("  " + p)
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
