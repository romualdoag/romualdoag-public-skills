#!/usr/bin/env python3
"""Move the duplicates chosen by scan.py to a quarantine folder. Dry run by default.

Usage:
  apply.py PLAN_DIR/plan.json [--quarantine DIR] [--reference DIR ...] [--journal FILE]
           [--dry-run | --apply]

What moves: the NON-keepers of `exact` / `same` groups, each together with its sidecars (.xmp, .aae,
Takeout .json) and its Live Photo partner. Never moved: keepers, `related` pairs, anything under a
reference folder (the plan's own plus every --reference). Nothing is ever deleted: duplicates go to
  <scanned root>/_duplicados/<path relative to that root>      (default), or
  DIR/<path relative to its scanned root>                        (--quarantine DIR)
and undo.py puts them back.

Safety: dry run unless --apply; every selected file (and each group's keeper) must still match the plan
(exists, size, mtime, SHA-256) - a group that fails is REFUSED WHOLE (nothing of it moves) and listed, other
groups proceed; a keeper that vanished or changed refuses its group; never overwrites (os.link is atomic and
fails if the target exists); every move is verified by SHA-256 and a group that fails is rolled back;
refuses *.photoslibrary; re-running is idempotent (files the journal shows as moved are skipped).
Journal: journal.jsonl + mapping.csv next to the plan (or --journal).
Exit codes: 0 ok, 1 refused (bad plan / forbidden path), 2 usage, 3 some groups refused.
"""
import argparse
import csv
import datetime as dt
import errno
import hashlib
import json
import os
import shutil
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import medialib as ml  # noqa: E402

QUARANTINE = "_duplicados"
TMP = ".media-dedup-tmp"


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def now():
    return dt.datetime.now().isoformat(timespec="seconds")


def is_under(path, folder):
    path, folder = os.path.abspath(path), os.path.abspath(folder)
    return path == folder or path.startswith(folder.rstrip(os.sep) + os.sep)


def read_journal(path):
    if not os.path.exists(path):
        return []
    with open(path, encoding="utf-8") as fh:
        return [json.loads(line) for line in fh if line.strip()]


def live_records(recs):
    """apply records not yet undone, keyed by destination (newest wins)."""
    state = {}
    for r in recs:
        if r.get("action") == "apply":
            state[r["dst"]] = r
        elif r.get("action") == "undo":
            state.pop(r["dst"], None)
    return state


def write_mapping(journal):
    status = {}
    for r in read_journal(journal):
        if r.get("action") == "apply":
            status[r["dst"]] = ("quarantined", r)
        elif r.get("action") == "undo" and r["dst"] in status:
            status[r["dst"]] = ("restored", status[r["dst"]][1])
    with open(os.path.join(os.path.dirname(journal), "mapping.csv"), "w", newline="", encoding="utf-8") as mf:
        w = csv.writer(mf)
        w.writerow(["original_path", "quarantine_path", "sha256", "role", "keeper", "time", "status"])
        for dst, (st, r) in status.items():
            w.writerow([r["src"], dst, r["sha256"], r["role"], r["keeper"], r["time"], st])


# ---- file operations --------------------------------------------------------------------------
def same_device(a, d):
    try:
        return os.stat(a).st_dev == os.stat(d).st_dev
    except OSError:
        return False


def _link_noclobber(src, dst):
    """Atomically create dst as a second name of src; fails if dst exists. False when the filesystem
    cannot hard-link (caller falls back to copying). FileExistsError propagates."""
    try:
        os.link(src, dst)
        return True
    except FileExistsError:
        raise
    except OSError as exc:
        if exc.errno in (errno.EPERM, errno.EXDEV, errno.ENOTSUP, errno.EOPNOTSUPP, errno.EMLINK,
                         errno.EACCES, errno.ENOSYS):
            return False
        raise


def _copy_excl(src, dst):
    with open(src, "rb") as fi, open(dst, "xb") as fo:
        shutil.copyfileobj(fi, fo, 1 << 20)
        fo.flush()
        os.fsync(fo.fileno())


def move_file(src, dst, digest):
    """Never overwrites; verifies SHA-256 at the destination before the source is removed."""
    ml.refuse_if_photos_library(src, what="source")
    ml.refuse_if_photos_library(dst, what="destination")
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    if os.path.lexists(dst):
        raise RuntimeError("target exists: %s" % dst)
    try:
        if same_device(src, os.path.dirname(dst)) and _link_noclobber(src, dst):
            if sha256(dst) != digest:
                os.unlink(dst)
                raise RuntimeError("SHA-256 differs after move: %s" % dst)
            os.unlink(src)
            return
        tmp = dst + TMP
        try:
            _copy_excl(src, tmp)
        except FileExistsError:
            raise RuntimeError("temporary file exists: %s" % tmp)
        try:
            shutil.copystat(src, tmp)
            if sha256(tmp) != digest:
                raise RuntimeError("copy verification failed: %s" % src)
            linked = _link_noclobber(tmp, dst)
        finally:
            os.unlink(tmp)
        if not linked:
            _copy_excl(src, dst)
            shutil.copystat(src, dst)
            if sha256(dst) != digest:
                os.unlink(dst)
                raise RuntimeError("copy verification failed: %s" % src)
        os.unlink(src)
    except FileExistsError:
        raise RuntimeError("target exists: %s" % dst)


def prune_empty(folder, stop):
    d, stop = os.path.abspath(folder), os.path.abspath(stop)
    while d.startswith(stop.rstrip(os.sep) + os.sep) and os.path.isdir(d) and not os.listdir(d):
        os.rmdir(d)
        d = os.path.dirname(d)


# ---- plan analysis ----------------------------------------------------------------------------
def check_file(path, manifest):
    """None if the file still matches the plan, else the reason."""
    m = manifest.get(path)
    if m is None:
        return "not in the plan's manifest (re-run scan.py): %s" % path
    if not os.path.exists(path):
        return "missing since the scan (stale plan): %s" % path
    st = os.stat(path)
    if st.st_size != m["size"] or st.st_mtime_ns != m["mtime_ns"]:
        return "size/mtime changed since the scan (stale plan): %s" % path
    if sha256(path) != m["sha256"]:
        return "content changed since the scan (stale plan): %s" % path
    return None


def quarantine_target(path, root, qdir):
    rel = os.path.normpath(os.path.relpath(path, root))
    if os.path.isabs(rel) or rel == ".." or rel.startswith(".." + os.sep):
        raise ValueError("file is outside its scanned root: %s" % path)
    qroot = qdir if qdir else os.path.join(root, QUARANTINE)
    return os.path.join(qroot, rel), qroot


def analyse_group(gi, g, plan, refs, qdir, live):
    """-> (jobs, problems). jobs = [(unit_id, role, src, dst, quarantine_root)] for files still to move."""
    manifest = plan["manifest"]
    done_srcs = {r["src"] for r in live.values()}
    keepers = [m for m in g["members"] if m.get("keeper")]
    losers = [m for m in g["members"] if not m["keep"] and not m.get("keeper") and not m.get("reference")]
    problems, jobs, pending = [], [], []
    protected = {m["path"] for m in g["members"] if m["keep"] or m.get("keeper") or m.get("reference")}
    for m in g["members"]:
        for p in [m["path"]] + list(m["sidecars"]) + list(m["live"]):
            if ml.photos_library_hit(p):
                problems.append("refusing a Photos library path: %s" % p)
    for m in losers:
        files = [("media", m["path"])] + [("sidecar", p) for p in m["sidecars"]] + [("live", p) for p in m["live"]]
        for role, p in files:
            if any(is_under(p, r) for r in refs):
                problems.append("file is inside a reference folder (never touched): %s" % p)
            if p in protected:
                problems.append("a file to move is also a protected keeper/reference: %s" % p)
        # files the journal shows as already moved are done; anything else must still be here
        pending.append((m, [(role, p) for role, p in files if os.path.lexists(p) or p not in done_srcs]))
    if not any(pend for _, pend in pending):
        return [], problems  # nothing left to do: idempotent re-run
    if len(keepers) != 1:
        problems.append("group has no single keeper in the plan")
    for k in keepers:
        why = check_file(k["path"], manifest)
        if why:
            problems.append("keeper problem, group refused: " + why)
    for m, pend in pending:
        for role, p in pend:
            why = check_file(p, manifest)
            if why:
                problems.append(why)
                continue
            try:
                dst, qroot = quarantine_target(p, m["root"], qdir)
            except ValueError as e:
                problems.append(str(e))
                continue
            if os.path.lexists(dst):
                problems.append("target already exists: %s" % dst)
            jobs.append(("g%d:%s" % (gi, m["path"]), role, p, dst, qroot))
    keys = [j[3].casefold() for j in jobs]
    if len(set(keys)) != len(keys):
        problems.append("two files of the group map to the same quarantine path")
    return jobs, problems


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("plan")
    ap.add_argument("--quarantine")
    ap.add_argument("--reference", action="append", default=[])
    ap.add_argument("--journal")
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args(argv)
    if a.apply and a.dry_run:
        ap.error("--apply and --dry-run are mutually exclusive")
    plan_path = os.path.abspath(a.plan)
    ml.refuse_if_photos_library(plan_path, what="plan")
    with open(plan_path, encoding="utf-8") as fh:
        plan = json.load(fh)
    if plan.get("schema") != 2 or "manifest" not in plan or "groups" not in plan:
        sys.exit("plan.json has no integrity manifest (schema 2): re-run scan.py with this version")
    refs = [os.path.abspath(r) for r in a.reference] + [os.path.abspath(r) for r in plan.get("reference", [])]
    qdir = os.path.abspath(a.quarantine) if a.quarantine else None
    if qdir:
        ml.refuse_if_photos_library(qdir, what="--quarantine")
        if any(is_under(qdir, r) for r in refs):
            sys.exit("refusing --quarantine inside a reference folder: %s" % qdir)
    for r in plan["roots"]:
        ml.refuse_if_photos_library(r, what="scanned root")
    journal = os.path.abspath(a.journal) if a.journal else os.path.join(os.path.dirname(plan_path), "journal.jsonl")
    live = live_records(read_journal(journal))
    for r in live.values():
        ml.refuse_if_photos_library(r["src"], r["dst"], what="journal path")

    todo, refused, claimed = [], [], {}
    for gi, g in enumerate(plan["groups"]):
        if g["tier"] not in ("exact", "same"):
            continue
        jobs, problems = analyse_group(gi, g, plan, refs, qdir, live)
        for j in jobs:
            k = j[3].casefold()
            if k in claimed:
                problems.append("quarantine path also wanted by another group: %s" % j[3])
        if problems:
            refused.append((g["keeper"], problems))
        elif jobs:
            for j in jobs:
                claimed[j[3].casefold()] = gi
            todo.append((gi, g, jobs))

    n_groups = n_files = 0
    jf = open(journal, "a", encoding="utf-8") if a.apply else None
    try:
        for gi, g, jobs in todo:
            if not a.apply:
                for _, role, src, dst, _ in jobs:
                    print("[dry-run] quarantine (%s) %s -> %s" % (role, src, dst))
                n_groups += 1
                n_files += len(jobs)
                continue
            done = []
            try:
                for j in jobs:
                    move_file(j[2], j[3], plan["manifest"][j[2]]["sha256"])
                    done.append(j)
            except Exception as e:  # noqa: BLE001 - roll the group back
                for j in reversed(done):
                    move_file(j[3], j[2], plan["manifest"][j[2]]["sha256"])
                    prune_empty(os.path.dirname(j[3]), os.path.dirname(j[4]))
                refused.append((g["keeper"], ["failed and rolled back: %s" % e]))
                continue
            for unit, role, src, dst, qroot in done:
                m = plan["manifest"][src]
                jf.write(json.dumps({"action": "apply", "unit": unit, "role": role, "keeper": g["keeper"],
                                     "src": src, "dst": dst, "sha256": m["sha256"], "size": m["size"],
                                     "quarantine_root": qroot, "time": now()}, ensure_ascii=False) + "\n")
            jf.flush()
            n_groups += 1
            n_files += len(done)
    finally:
        if jf:
            jf.close()
    if a.apply:
        write_mapping(journal)
    print("%s: %d group(s), %d file(s) to quarantine" % (
        "applied" if a.apply else "would apply (dry run; add --apply)", n_groups, n_files))
    if a.apply:
        print("journal: %s  (undo: python3 -I undo.py %s)" % (journal, journal))
    if refused:
        print("REFUSED %d group(s) - nothing of them was moved:" % len(refused))
        for keeper, probs in refused:
            print("  group of %s:" % keeper)
            for p in probs[:10]:
                print("    " + p)
        return 3
    return 0


if __name__ == "__main__":
    sys.exit(main())
