#!/usr/bin/env python3
"""Reverse what apply.py did, using its journal.

Usage: python3 -I undo.py PLAN_DIR/journal.jsonl [--dry-run] [--jobs N] [--progress on|off]

Each unit (a photo plus its sidecars / Live Photo partner) is restored as a whole: renamed or moved
back to its original path. A unit is REFUSED (left untouched, listed) when any of its files is missing,
changed since apply (SHA-256 differs) or when something now occupies an original path. Files that
were permanently deleted by `apply.py --purge-quarantine` cannot be restored and are reported.
Empty folders left behind under the destination are removed. The journal records every undo.
Exit codes: 0 ok, 1 some unit could not be restored, 2 usage.

Write-ahead journal (#225): intentions of an interrupted apply run (`pending`
lines without `apply`) are resolved first - restored, adopted, or reported -
then the normal pass runs with its own `pending` intentions fsync'd before
the first move back. Covered intentions are compacted away, so a complete
journal is byte-identical for any --jobs N.
"""
import json
import os
import stat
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
        try:
            for r in reversed(done):
                ap.move_file(r["src"], r["dst"], r["sha256"])
        except Exception as re:  # noqa: BLE001 - a failed rollback must not escape the worker
            return None, RuntimeError("failed: %s; ROLLBACK FAILED: %s "
                                      "(unit left split, fix by hand)" % (e, re))
        return None, e
    return done, None


def _pending_state(r):
    """Filesystem truth for one uncovered `pending` intention.

    Returns (op, note) with op in {"move-back", "remove-dst", "adopt",
    "noop", "impossible"}; "adopt" journals the missing undo line for an
    already-completed restore, "noop" needs nothing. Verification is by
    SHA-256 against the journaled digest; anything unverifiable is
    "impossible" (reported, never touched). `dir` decides the ambiguous
    middle: "apply" reverts toward the pre-run state, "undo" performs the
    restore that never got journaled. Unreadable paths verify as False, so a
    dangling symlink or permission error refuses instead of crashing."""
    def _verified(path):
        try:
            return os.path.lexists(path) and ap.sha256(path) == r["sha256"]
        except OSError:
            return False
    dst_ok = _verified(r["dst"]) if os.path.lexists(r["dst"]) else False
    src_ok = _verified(r["src"]) if os.path.exists(r["src"]) else False
    exists_dst, exists_src = os.path.lexists(r["dst"]), os.path.exists(r["src"])
    if r.get("dir") == "undo":
        if not exists_dst and src_ok:
            return "adopt", ""
        if dst_ok and not exists_src:
            return "move-back", ""
        if exists_dst and exists_src:
            return "impossible", "original path is occupied: %s" % r["src"]
        return "impossible", "cannot restore, neither side is intact: %s" % r["dst"]
    if dst_ok and not exists_src:
        return "move-back", ""
    if dst_ok and src_ok:
        return "remove-dst", ""
    if not exists_dst and src_ok:
        if "tmp" in r:
            # #493: only the tokenized temp recorded by apply is ours to
            # remove; symlinks/non-regular/wrong-dir paths are kept (never followed).
            tmp = r.get("tmp")
            if not isinstance(tmp, str) or not ap.is_own_tmp_path(r["dst"], tmp):
                return "impossible", "unrecognized temporary path kept: %s" % (tmp,)
            if not os.path.lexists(tmp):
                return "noop", ""
            try:
                st = os.lstat(tmp)
            except OSError:
                return "impossible", "cannot verify temporary file kept: %s" % tmp
            if not stat.S_ISREG(st.st_mode):
                return "impossible", "temporary path is not a regular file, kept: %s" % tmp
            return "clean-tmp", ""
        # Legacy pending (no recorded temp): never derive the old fixed
        # `<dst>.media-sensitive-tmp` suffix; an unknown file there is kept.
        legacy = r["dst"] + ".media-sensitive-tmp"
        if os.path.lexists(legacy):
            return "impossible", "unknown temporary file kept: %s" % legacy
        return "noop", ""
    if exists_dst and exists_src:
        return "impossible", "target is not our file, kept: %s" % r["dst"]
    return "impossible", "cannot restore, neither side is intact: %s" % r["dst"]


def _restore_pending_file(r, op, dry):
    """Perform one pending resolution (worker: no prints, journal by caller).

    Returns (ok, note): ok journals one undo line; "noop"/"adopt" are handled
    by the caller (adopt journals, noop is silent)."""
    if dry:
        return True, ""
    if op == "move-back":
        ap.move_file(r["dst"], r["src"], r["sha256"])
    elif op == "remove-dst":
        os.remove(r["dst"])
    elif op == "clean-tmp":
        # Interrupted copy path: the source is intact and the target was
        # never placed. Junk cleanup, not a user-data operation: the caller
        # journals nothing for it.
        pass
    else:  # pragma: no cover - defensive: unknown kinds never queue
        raise ValueError("unknown pending op: %s" % op)
    tmp = r.get("tmp")
    if isinstance(tmp, str) and ap.is_own_tmp_path(r["dst"], tmp) and os.path.lexists(tmp):
        try:
            if stat.S_ISREG(os.lstat(tmp).st_mode):  # our own regular temp only, never a symlink
                os.unlink(tmp)
        except OSError:
            pass
    return True, ""


def main(argv=None):
    ml.fix_stdio()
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
    for r in recs:
        if r.get("action") in ("apply", "pending"):
            ml.refuse_if_photos_library(r["src"], r["dst"], what="journal path")
    plan_path = os.path.join(os.path.dirname(journal), "plan.json")
    excluded = set()
    if os.path.exists(plan_path):
        with open(plan_path, encoding="utf-8") as fh:
            excluded = ap.exclusion.excluded_paths(json.load(fh))
    for r in recs:
        if r.get("action") in ("apply", "pending") and ap.excluded_problems([r["src"], r["dst"]], excluded):
            print("REFUSED - the journal lists a Live Photo/HEIC file (%s); nothing was restored: %s" % (
                ap.exclusion.REASON, r["src"]))
            return 1
    bad, ok_units, ok_files = [], 0, 0
    with open(journal, "a", encoding="utf-8") as jf:
        jf.write(ap.record_boundary(journal))
        # WAL (#225) pending pass: intentions of an interrupted run are
        # resolved before anything else - oldest first (journal order), so a
        # re-run or a second undo converges. Each file is independent here
        # (the crashed unit was never atomic): success journals one undo
        # line, failure is reported and retried next time.
        pgroups = {}
        for r in ap.uncovered_pendings(recs):
            pgroups.setdefault(r.get("unit") or r["dst"], []).append(r)
        ptodo = []
        for uid, rs in pgroups.items():
            for r in rs:
                op, note = _pending_state(r)
                if op == "noop":
                    continue
                if op == "impossible":
                    bad.append("unit %s not restored - %s" % (uid, note))
                    continue
                if op == "adopt":
                    if dry:
                        print("[dry-run] adopt completed restore %s -> %s" % (r["dst"], r["src"]))
                        ok_files += 1
                        continue
                    jf.write(json.dumps({"action": "undo", "dst": r["dst"], "src": r["src"],
                                         "time": ap.now()}, ensure_ascii=False) + "\n")
                    recs.append({"action": "undo", "dst": r["dst"], "src": r["src"]})
                    ok_files += 1
                    continue
                if dry:
                    if op == "clean-tmp":
                        print("[dry-run] remove temp file(s) for %s" % r["dst"])
                    else:
                        print("[dry-run] restore %s -> %s" % (r["dst"], r["src"]))
                    ok_files += 1
                    continue
                ptodo.append((uid, r, op))
        if ptodo:
            # Same parallelism contract as the normal pass: workers mutate,
            # the main thread journals serially in submission (journal) order.
            # Failures are per file (the crashed unit was never atomic): one
            # bad file is reported, the rest still restore.
            def _guarded(r, op):
                try:
                    _restore_pending_file(r, op, dry)
                    return True, ""
                except Exception as e:  # noqa: BLE001 - per-file report below
                    return False, str(e)

            if jobs > 1 and len(ptodo) > 1:
                with ThreadPoolExecutor(max_workers=min(jobs, len(ptodo)),
                                        thread_name_prefix="undo-wal") as ex:
                    futs = [ex.submit(_guarded, r, op) for _, r, op in ptodo]
                    pres = [f.result() for f in futs]
            else:
                pres = [_guarded(r, op) for _, r, op in ptodo]
            for (uid, r, _op), (ok, err) in zip(ptodo, pres):
                if not ok:
                    bad.append("unit %s not restored - %s" % (uid, err))
                    continue
                if _op == "clean-tmp":
                    continue  # junk cleanup, not a user-data operation: not journaled
                jf.write(json.dumps({"action": "undo", "dst": r["dst"], "src": r["src"],
                                     "time": ap.now()}, ensure_ascii=False) + "\n")
                recs.append({"action": "undo", "dst": r["dst"], "src": r["src"]})
                if r.get("dest_root"):
                    ap.prune_empty(os.path.dirname(r["dst"]), os.path.dirname(r["dest_root"]))
                jf.flush()
                ok_files += 1
        # Normal pass: live_records is last-wins, so dsts the pending pass
        # just resolved are already disarmed here.
        units = {}
        for r in ap.live_records(recs).values():
            units.setdefault(r["unit"], []).append(r)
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
        # WAL (#225) for the restore itself: intentions durable before the
        # first move back, in submission order, for any --jobs N.
        if todo and not dry:
            for _uid, rs in todo:
                for r in rs:
                    jf.write(json.dumps(dict(r, action="pending", dir="undo", time=ap.now()),
                                        ensure_ascii=False) + "\n")
            jf.flush()
            os.fsync(jf.fileno())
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
            jf.flush()
            os.fsync(jf.fileno())
    if not dry:
        ap.compact_covered_pendings(journal)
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
