#!/usr/bin/env python3
"""Restore what apply.py quarantined, using its journal.

Usage: python3 -I undo.py PLAN_DIR/journal.jsonl [--dry-run]

Each unit (a duplicate plus its sidecars / Live Photo partner) is restored as a whole, back to its
original path. A unit is REFUSED (left untouched, listed) when any of its files is missing from the
quarantine, changed since apply (SHA-256 differs) or when something now occupies an original path.
Empty quarantine folders are removed. The journal records every undo; re-running is safe.
Exit codes: 0 ok, 1 some unit could not be restored, 2 usage.
"""
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import apply as ap  # noqa: E402
import medialib as ml  # noqa: E402


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if not argv or argv[0].startswith("--"):
        print(__doc__)
        return 2
    journal = os.path.abspath(argv[0])
    dry = "--dry-run" in argv
    recs = ap.read_journal(journal)
    units = {}
    for r in ap.live_records(recs).values():
        units.setdefault(r["unit"], []).append(r)
    for r in recs:
        if r.get("action") == "apply":
            ml.refuse_if_photos_library(r["src"], r["dst"], what="journal path")
    bad, ok_units, ok_files = [], 0, 0
    # A dry run must not touch anything: the journal is opened for append only when an
    # undo will really be recorded (fclones documents the same --dry-run contract).
    jf = open(journal, "a", encoding="utf-8") if not dry else None
    try:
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
                for r in reversed(done):
                    ap.move_file(r["src"], r["dst"], r["sha256"])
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
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
