#!/usr/bin/env python3
"""Reverse what apply.py did, using its journal.

Usage: python3 -I undo.py PLAN_DIR/journal.jsonl [--dry-run] [--jobs N] [--progress on|off]

Each unit (a photo plus its sidecars / Live Photo partner) is restored as a whole: renamed or moved
back to its original path. A unit is REFUSED (left untouched, listed) when any of its files is missing,
changed since apply (SHA-256 differs) or when something now occupies an original path. Files that
were permanently deleted by `apply.py --purge-quarantine` cannot be restored and are reported.
Empty folders left behind under the destination are removed. The journal records every undo.
Exit codes: 0 ok, 1 some unit could not be restored, 2 usage.
"""
import json
import os
import sys
from concurrent.futures import ThreadPoolExecutor

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import apply as ap  # noqa: E402
import medialib as ml  # noqa: E402


def restore_unit(rs):
    """Restore every file of one unit; a failure rolls the unit back. Returns
    (done_records, None) or (None, error). No journal writes here: the caller
    drains workers in submission order and writes the journal serially, so the
    journal is byte-identical for any --jobs N."""
    done = []
    try:
        for r in rs:
            ap.move_file(r["dst"], r["src"], r["sha256"])
            done.append(r)
    except Exception as e:  # noqa: BLE001
        for r in reversed(done):
            ap.move_file(r["src"], r["dst"], r["sha256"])
        return None, e
    return done, None


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if not argv or argv[0].startswith("--"):
        print(__doc__)
        return 2
    journal = os.path.abspath(argv[0])
    dry = "--dry-run" in argv[1:]
    jobs = ap._default_jobs()
    show = True
    rest = [t for t in argv[1:] if t != "--dry-run"]
    i = 0
    while i < len(rest):
        tok = rest[i]
        if tok == "--jobs":
            if i + 1 >= len(rest):
                print("--jobs needs a value (>= 1)\n" + __doc__)
                return 2
            try:
                jobs = int(rest[i + 1])
            except ValueError:
                print("--jobs needs an integer >= 1, got %r\n%s" % (rest[i + 1], __doc__))
                return 2
            if jobs < 1:
                print("--jobs must be >= 1\n" + __doc__)
                return 2
            i += 2
        elif tok == "--progress":
            if i + 1 >= len(rest) or rest[i + 1] not in ("on", "off"):
                print("--progress accepts only: on, off\n" + __doc__)
                return 2
            show = rest[i + 1] == "on"
            i += 2
        else:
            print("unknown option: %s\n%s" % (tok, __doc__))
            return 2
    recs = ap.read_journal(journal)
    purged = sorted({r["dst"] for r in recs if r.get("action") == "purge"})
    units = {}
    for r in ap.live_records(recs).values():
        units.setdefault(r["unit"], []).append(r)
    for r in recs:
        if r.get("action") == "apply":
            ml.refuse_if_photos_library(r["src"], r["dst"], what="journal path")
    plan_path = os.path.join(os.path.dirname(journal), "plan.json")
    excluded = set()
    if os.path.exists(plan_path):
        with open(plan_path, encoding="utf-8") as fh:
            excluded = ap.exclusion.excluded_paths(json.load(fh))
    for r in recs:
        if r.get("action") == "apply" and ap.excluded_problems([r["src"], r["dst"]], excluded):
            print("REFUSED - the journal lists a Live Photo/HEIC file (%s); nothing was restored: %s" % (
                ap.exclusion.REASON, r["src"]))
            return 1
    bad, ok_units, ok_files = [], 0, 0
    with open(journal, "a", encoding="utf-8") as jf:
        todo = []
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
            todo.append((uid, rs))
        if todo and not dry:
            # S-PAR2: workers restore whole units in parallel; the main thread
            # drains them in submission order and writes the journal serially,
            # so the journal is byte-identical for any --jobs N.
            if jobs > 1 and len(todo) > 1:
                with ThreadPoolExecutor(max_workers=min(jobs, len(todo)),
                                        thread_name_prefix="undo") as ex:
                    futs = [ex.submit(restore_unit, rs) for _, rs in todo]
                    ordered = [f.result() for f in futs]
            else:
                ordered = [restore_unit(rs) for _, rs in todo]
            for (uid, rs), (done, err) in zip(todo, ordered):
                if err is not None:
                    bad.append("unit %s not restored - %s (rolled back)" % (uid, err))
                    continue
                for r in done:
                    jf.write(json.dumps({"action": "undo", "dst": r["dst"], "src": r["src"], "time": ap.now()},
                                        ensure_ascii=False) + "\n")
                    if r.get("dest_root"):
                        ap.prune_empty(os.path.dirname(r["dst"]), os.path.dirname(r["dest_root"]))
                jf.flush()
                ok_units += 1
                ok_files += len(done)
                ap.emit_progress(show, "media-sensitive: undo: [%d/%d] units" % (ok_units, len(todo)))
    if not dry:
        ap.write_mapping(journal)
    print("%s: %d unit(s), %d file(s)" % ("would restore" if dry else "restored", ok_units, ok_files))
    for b in bad:
        print("  " + b)
    if purged:
        print("cannot be restored (permanently deleted by --purge-quarantine): %d file(s)" % len(purged))
        for p in purged:
            print("  " + p)
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
