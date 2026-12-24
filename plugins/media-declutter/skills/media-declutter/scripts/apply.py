#!/usr/bin/env python3
"""Quarantine or delete declutter candidates approved by the owner. Dry run by default.

Usage:
  python3 -I apply.py PLAN_DIR/plan.json --only labels.csv
      [--action quarantine|delete|skip] [--quarantine DIR]
      [--reference DIR ...] [--journal FILE] [--dry-run | --apply]
      [--confirm TOKEN]

Only rows labelled `junk` in the review_ui labels.csv move; `keep` rows never
move and without --only nothing is selected (nothing moves). The whole capture
unit (media members + sidecars + Takeout JSON) travels together. Quarantine is
the default action and moves the unit to `<root>/_declutter/<rel>` (or
`DIR/<rel>` with --quarantine) with SHA-256 journal and byte-identical undo.
Permanent delete is never preselected: it needs --action delete, the full list
is printed by the dry run, its confirmation token is bound to every file's
SHA-256, and units with extra sidecar metadata or hard-link/alias files are
never deleted. Undo reports deleted files as deleted at the user's request.

Safety: dry run unless --apply and --confirm TOKEN (the token is recomputed
from the live selection + every file SHA-256, so changed files or a changed
labels file refuse); stale/changed units are refused whole; never overwrites;
refuses *.photoslibrary, reference folders, media-sensitive marked units
(`_sensivel/`, `.nsfw.`), cloud placeholders (never hashed) and links.
Journal: journal.jsonl + mapping.csv next to the plan (or --journal).
Exit codes: 0 ok, 1 refused (bad plan / forbidden path / bad token),
2 usage, 3 some unit refused.
"""
import argparse
import csv
import datetime as dt
import errno
import hashlib
import json
import os
import shutil
import stat
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import medialib as ml  # noqa: E402

QUARANTINE = "_declutter"
TMP = ".media-declutter-tmp"
EXIT_OK, EXIT_REFUSED, EXIT_USAGE, EXIT_PARTIAL = 0, 1, 2, 3
LABEL_APPROVED = "junk"


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def now():
    return dt.datetime.now().isoformat(timespec="seconds")


def confirmation_token(scope, entries):
    """Short token bound to (path, SHA-256) entries (never preselected delete)."""
    lines = [str(scope)]
    for path, digest in sorted(entries, key=lambda x: (x[0], x[1] or "")):
        lines.append("%s %s" % (path, digest or ""))
    return hashlib.sha256("\n".join(lines).encode("utf-8", "surrogateescape")).hexdigest()[:8]


def _journal_write(jf, rec):
    jf.write(json.dumps(rec, ensure_ascii=False) + "\n")
    jf.flush()
    try:
        os.fsync(jf.fileno())
    except OSError:
        pass


def read_journal(path):
    if not os.path.exists(path):
        return []
    out = []
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            if not line.strip():
                continue
            try:
                rec = json.loads(line)
            except ValueError:
                continue
            if isinstance(rec, dict):
                out.append(rec)
    return out


def _orphan_intent(r):
    """`moving` record whose file was never moved (hard kill before rename)."""
    return (r.get("action") == "apply" and r.get("status") == "moving"
            and r.get("dst") and r.get("src")
            and not os.path.lexists(r["dst"]) and os.path.lexists(r["src"]))


def live_records(recs):
    """apply records not yet undone, keyed by destination (newest wins)."""
    state = {}
    for r in recs:
        if r.get("action") == "apply" and r.get("dst") and not _orphan_intent(r):
            state[r["dst"]] = r
        elif r.get("action") == "undo" and r.get("dst"):
            state.pop(r["dst"], None)
    return state


def _existing(path):
    cur = os.path.abspath(path)
    while not os.path.exists(cur):
        parent = os.path.dirname(cur)
        if parent == cur:
            break
        cur = parent
    return cur


def _volume_key(path):
    try:
        return ("dev", os.stat(_existing(path)).st_dev)
    except OSError:
        drive, _ = os.path.splitdrive(os.path.abspath(path))
        return ("anchor", (drive or os.sep).lower())


def same_volume(a, b):
    return _volume_key(a) == _volume_key(b)


def _link_noclobber(src, dst):
    try:
        os.link(src, dst)
        return True
    except FileExistsError:
        raise
    except OSError as exc:
        if exc.errno in (errno.EPERM, errno.EXDEV, errno.ENOTSUP, errno.EOPNOTSUPP,
                         errno.EMLINK, errno.EACCES, errno.ENOSYS):
            return False
        raise


def _copy_excl(src, dst):
    with open(src, "rb") as fi, open(dst, "xb") as fo:
        shutil.copyfileobj(fi, fo, 1 << 20)
        fo.flush()
        os.fsync(fo.fileno())


def move_file(src, dst, digest):
    """Move one file without overwriting; SHA-256 verified at the destination."""
    ml.refuse_if_photos_library(src, what="source")
    ml.refuse_if_photos_library(dst, what="destination")
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    if os.path.lexists(dst):
        raise RuntimeError("target exists: %s" % dst)
    try:
        if same_volume(src, os.path.dirname(dst)):
            if _link_noclobber(src, dst):
                if sha256(dst) != digest:
                    os.unlink(dst)
                    raise RuntimeError("SHA-256 differs after move: %s" % dst)
                os.unlink(src)
                return
            ml.no_replace_rename(src, dst)
            if sha256(dst) != digest:
                try:
                    ml.no_replace_rename(dst, src)
                except OSError:
                    pass
                raise RuntimeError("SHA-256 differs after move: %s" % dst)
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
            if _link_noclobber(tmp, dst):
                os.unlink(tmp)
            else:
                ml.no_replace_rename(tmp, dst)
        except FileExistsError:
            raise RuntimeError("target exists: %s" % dst)
        finally:
            if os.path.lexists(tmp):
                os.unlink(tmp)
        os.unlink(src)
    except FileExistsError:
        raise RuntimeError("target exists: %s" % dst)


def prune_empty(folder, stop):
    d, stop = os.path.abspath(folder), os.path.abspath(stop)
    while d.startswith(stop.rstrip(os.sep) + os.sep) and os.path.isdir(d) \
            and not os.listdir(d):
        os.rmdir(d)
        d = os.path.dirname(d)


def _regular(path):
    try:
        st = os.lstat(path)
    except OSError:
        return None
    if ml.link_kind(st) or not stat.S_ISREG(st.st_mode):
        return None
    return st


def unit_paths(row):
    out = []
    for key in ("members", "sidecars", "takeouts"):
        for p in row.get(key) or []:
            if not isinstance(p, str):
                continue
            ap = os.path.abspath(p)
            if ap not in out:
                out.append(ap)
    return out


def _role(row, path):
    ap = os.path.abspath(path)
    for p in row.get("members") or []:
        if os.path.abspath(p) == ap:
            return "media"
    for p in row.get("sidecars") or []:
        if os.path.abspath(p) == ap:
            return "sidecar"
    for p in row.get("takeouts") or []:
        if os.path.abspath(p) == ap:
            return "takeout"
    return "member"


def _root_of(path, roots):
    for root in sorted([os.path.abspath(r) for r in roots if r], key=len, reverse=True):
        if ml.path_inside(path, root):
            return root
    return None


def _sensitive_path(path):
    """True when a path is inside `_sensivel` or carries the media-sensitive marker."""
    if ml.has_nsfw_marker(path):
        return True
    parts = os.path.abspath(path).replace("\\", "/").split("/")
    return any(p.casefold() == "_sensivel" for p in parts)


def _unit_reason(row, roots, refs, action):
    """Refusal reason for the whole unit (None = safe), evaluated before any read."""
    if row.get("class") == "keep":
        return "keep row is never moved"
    if not row.get("members"):
        return "plan row has no members"
    files = unit_paths(row)
    for p in files:
        if ml.photos_library_hit(p):
            return "Photos library path is never touched: %s" % p
        if _sensitive_path(p):
            return "media-sensitive marked unit is never moved: %s" % p
        if any(ml.path_inside(p, r) for r in refs):
            return "inside a reference folder (never touched): %s" % p
    if action == "delete" and (row.get("sidecars") or row.get("takeouts")):
        return "unit has extra sidecar metadata (never deleted): %s" % row.get("path")
    total = 0
    for p in files:
        st = _regular(p)
        if st is None:
            return "not a regular file (missing/link/alias): %s" % p
        if ml.is_placeholder(p):
            return "cloud placeholder not downloaded (never read): %s" % p
        if action == "delete" and int(getattr(st, "st_nlink", 1)) > 1:
            return "hard-link alias (never deleted): %s" % p
        total += st.st_size
    want = row.get("size_bytes")
    if isinstance(want, int) and not isinstance(want, bool) and total != want:
        return "unit size changed since the scan (stale plan): %s" % row.get("path")
    return None


def _read_labels(path):
    """(approved paths, problems) from a review_ui labels.csv (path,label)."""
    try:
        with open(path, newline="", encoding="utf-8-sig") as fh:
            rows = list(csv.reader(fh))
    except (OSError, ValueError) as exc:
        raise ValueError("cannot read labels %s: %s" % (path, exc))
    if not rows:
        raise ValueError("labels CSV is empty: %s" % path)
    header = [h.strip().lower() for h in rows[0]]
    if "path" not in header or "label" not in header:
        raise ValueError("labels CSV needs `path` and `label` columns: %s" % path)
    pi, li = header.index("path"), header.index("label")
    approved = []
    for r in rows[1:]:
        if not r or len(r) <= max(pi, li):
            continue
        if r[li].strip().lower() == LABEL_APPROVED and r[pi].strip():
            approved.append(r[pi].strip())
    return approved


def _path_key(path):
    """Canonical spelling for matching labels to plan rows across aliases.

    macOS /var -> /private/var, Windows 8.3 short paths (RUNNER~1) and drive
    letter case all differ between a scan's realpath and a CSV written by the
    owner; compare canonical realpaths, never raw text (#638).
    """
    try:
        return os.path.normcase(os.path.realpath(os.path.abspath(path)))
    except (OSError, ValueError):
        return os.path.normcase(os.path.abspath(path))


def select(plan, labels):
    """(todo, problems) from owner labels: only `junk` rows of this plan move."""
    if not labels:
        return [], []
    approved = _read_labels(labels)
    by_path = {}
    for row in plan.get("rows") or []:
        if isinstance(row, dict) and isinstance(row.get("path"), str):
            by_path[_path_key(row["path"])] = row
    problems, todo, seen = [], [], set()
    for p in approved:
        row = by_path.get(_path_key(p))
        if row is None:
            problems.append("--only: not a candidate of this plan: %s" % p)
            continue
        if id(row) in seen:
            continue
        seen.add(id(row))
        todo.append(row)
    return todo, problems


def _entries_for(rows):
    entries = []
    for row in rows:
        for p in unit_paths(row):
            entries.append((p, sha256(p)))
    return entries


def write_mapping(journal):
    status = {}
    deleted = []
    for r in read_journal(journal):
        if r.get("action") == "apply" and r.get("dst") and not _orphan_intent(r):
            status[r["dst"]] = ("quarantined", r)
        elif r.get("action") == "delete" and r.get("status") == "deleted":
            deleted.append(r)
        elif r.get("action") == "undo" and r.get("dst") in status:
            status[r["dst"]] = ("restored", status[r["dst"]][1])
    with open(os.path.join(os.path.dirname(journal), "mapping.csv"), "w",
              newline="", encoding="utf-8") as mf:
        w = csv.writer(mf)
        w.writerow(["original_path", "quarantine_path", "sha256", "class",
                    "action", "time", "status"])
        for dst, (st, r) in status.items():
            w.writerow([r["src"], dst, r["sha256"], r.get("class", ""),
                        r.get("action", "apply"), r["time"], st])
        for r in deleted:
            w.writerow([r.get("src", ""), "", r.get("sha256", ""),
                        r.get("class", ""), "delete", r.get("time", ""), "deleted"])


def _first_line(out, prefix):
    for line in (out or "").splitlines():
        if line.startswith(prefix):
            return line
    return None


def _print_unit_list(rows, action, roots, explicit_q, jf=None, dry=True):
    """Print the full unit list (one path per line) and return refused rows."""
    refused = []
    for row in rows:
        reason = _unit_reason(row, roots, [], action)
        if reason:
            refused.append((row.get("path"), reason))
            print("REFUSED - %s" % reason)
            continue
        if action == "quarantine":
            first = True
            for p in unit_paths(row):
                root = _root_of(p, roots)
                if root is None:
                    print("REFUSED - file outside every scanned root: %s" % p)
                    refused.append((row.get("path"), "outside roots"))
                    break
                qroot = explicit_q or os.path.join(root, QUARANTINE)
                dst = os.path.join(qroot, os.path.relpath(p, root))
                if first:
                    print("[%s] %s -> %s" % ("dry-run" if dry else "apply",
                                             row.get("path"), dst))
                    first = False
                else:
                    print("    + %s -> %s" % (p, dst))
        else:
            print("[%s] %s" % ("dry-run" if dry else "delete", row.get("path")))
            for p in unit_paths(row):
                print("    - %s" % p)
    return refused


def main(argv=None):
    ml.fix_stdio()
    pa = argparse.ArgumentParser(description=__doc__.splitlines()[0],
                                 allow_abbrev=False)
    pa.add_argument("plan")
    pa.add_argument("--only", default=None,
                    help="review_ui labels.csv (path,label): only label==junk rows move")
    pa.add_argument("--action", choices=("quarantine", "delete", "skip"),
                    default="quarantine",
                    help="quarantine (default) moves to _declutter/; delete is "
                         "permanent and never preselected; skip moves nothing")
    pa.add_argument("--quarantine", default=None)
    pa.add_argument("--reference", action="append", default=[])
    pa.add_argument("--journal", default=None)
    g = pa.add_mutually_exclusive_group()
    g.add_argument("--dry-run", dest="apply", action="store_false", default=False)
    g.add_argument("--apply", dest="apply", action="store_true")
    pa.add_argument("--confirm", default=None,
                    help="confirmation token printed by the dry run")
    a = pa.parse_args(argv)

    plan_path = os.path.abspath(a.plan)
    try:
        with open(plan_path, encoding="utf-8") as fh:
            plan = json.load(fh)
    except (OSError, ValueError) as exc:
        print("bad plan %s: %s" % (a.plan, exc), file=sys.stderr)
        return EXIT_REFUSED
    if not isinstance(plan, dict) or plan.get("schema") != 1 \
            or not isinstance(plan.get("rows"), list):
        print("bad plan %s: not a declutter plan.json (schema 1)" % a.plan,
              file=sys.stderr)
        return EXIT_REFUSED
    if ml.photos_library_hit(plan_path):
        print("REFUSED: plan path is inside a Photos library: %s" % plan_path,
              file=sys.stderr)
        return EXIT_REFUSED
    plan_dir = os.path.dirname(plan_path)
    journal = os.path.abspath(a.journal) if a.journal \
        else os.path.join(plan_dir, "journal.jsonl")
    roots = [os.path.abspath(r) for r in (plan.get("options") or {}).get("roots") or []]
    refs = [os.path.abspath(r) for r in (a.reference or [])]
    for r in refs:
        if not os.path.isdir(r):
            print("not a directory (check for typos): %s" % r, file=sys.stderr)
            return EXIT_USAGE
    if ml.photos_library_hit(journal) or ml.photos_library_hit(plan_dir):
        print("REFUSED: journal/output stays outside Photos libraries",
              file=sys.stderr)
        return EXIT_REFUSED
    explicit_q = os.path.abspath(a.quarantine) if a.quarantine else None
    if explicit_q and ml.photos_library_hit(explicit_q):
        print("REFUSED: --quarantine is inside a Photos library", file=sys.stderr)
        return EXIT_REFUSED
    action = a.action or "quarantine"

    try:
        todo, problems = select(plan, os.path.abspath(a.only) if a.only else None)
    except ValueError as exc:
        print("apply: error: %s" % exc, file=sys.stderr)
        return EXIT_USAGE
    if problems:
        print("REFUSED:")
        for p in problems:
            print("  " + p)
        return EXIT_REFUSED
    if action == "skip":
        if a.apply:
            os.makedirs(os.path.dirname(journal), exist_ok=True)
            with open(journal, "a", encoding="utf-8"):
                pass
            write_mapping(journal)
        print("skip: 0 unit(s) quarantined, 0 deleted")
        return EXIT_OK
    if not todo:
        print("%s: 0 unit(s) selected (no owner-approved junk rows; nothing moves)"
              % ("dry-run" if not a.apply else "done"))
        if a.apply:
            os.makedirs(os.path.dirname(journal), exist_ok=True)
            with open(journal, "a", encoding="utf-8"):
                pass
            write_mapping(journal)
        return EXIT_OK

    if action == "delete":
        if explicit_q:
            print("--quarantine is only valid with --action quarantine",
                  file=sys.stderr)
            return EXIT_USAGE
        issues = []
        for row in todo:
            why = _unit_reason(row, roots, refs, "delete")
            if why:
                issues.append((row.get("path"), why))
        if issues:
            print("REFUSED - nothing was deleted:")
            for where, why in issues[:40]:
                print("  %s: %s" % (where, why))
            return EXIT_PARTIAL
        _print_unit_list(todo, "delete", roots, None, dry=True)
        entries = [(p, sha256(p)) for row in todo for p in unit_paths(row)]
        token = confirmation_token("declutter-delete", entries)
        print("PERMANENT DELETION - deleted at the user's request cannot be undone.")
        print("Confirmation token: %s" % token)
        print("deleted files are reported as not restorable by undo.py.")
        if not a.apply:
            print("Not deleted. To delete, re-run with --apply --confirm %s" % token)
            return EXIT_OK
        if not a.confirm or a.confirm != token:
            print("REFUSED: missing or wrong confirmation token. Nothing was deleted.")
            return EXIT_REFUSED
        approved = dict(entries)
        os.makedirs(os.path.dirname(journal), exist_ok=True)
        jf = open(journal, "a", encoding="utf-8")
        done = 0
        refused = 0
        try:
            for row in todo:
                why = _unit_reason(row, roots, refs, "delete")
                paths = unit_paths(row)
                if why is None:
                    for p in paths:
                        try:
                            # re-check against the SHA-256s the token was bound
                            # to, right before any unlink (no changed window)
                            if sha256(p) != approved.get(p):
                                why = ("changed after the dry-run (SHA-256 differs): %s"
                                       % p)
                                break
                        except OSError as exc:
                            why = "unreadable before delete: %s (%s)" % (p, exc)
                            break
                if why:
                    refused += 1
                    print("REFUSED - %s" % why)
                    continue
                for p in paths:
                    digest = approved[p]
                    base = {"action": "delete", "unit": "declutter:" + row["path"],
                            "src": p, "path": p, "sha256": digest,
                            "class": row.get("class"), "time": now()}
                    _journal_write(jf, dict(base, status="deleting"))
                    os.unlink(p)
                    _journal_write(jf, dict(base, status="deleted", time=now()))
                    done += 1
                for p in paths:
                    root = _root_of(p, roots)
                    if root:
                        prune_empty(os.path.dirname(p), root)
        finally:
            jf.close()
        write_mapping(journal)
        print("%d file(s) deleted permanently" % done)
        if refused:
            print("%d unit(s) refused; nothing of those units was deleted" % refused)
            return EXIT_PARTIAL
        return EXIT_OK

    # ---- quarantine (default) ----
    if a.apply:
        os.makedirs(os.path.dirname(journal), exist_ok=True)
    jf = open(journal, "a", encoding="utf-8") if a.apply else None
    try:
        accepted = []
        refused = []
        for row in todo:
            why = _unit_reason(row, roots, refs, "quarantine")
            if why is None:
                root_ok = True
                for p in unit_paths(row):
                    root = _root_of(p, roots)
                    if root is None:
                        why = "file is outside every scanned root: %s" % p
                        root_ok = False
                        break
                    qroot = explicit_q or os.path.join(root, QUARANTINE)
                    dst = os.path.join(qroot, os.path.relpath(p, root))
                    if any(ml.path_inside(dst, r) for r in refs):
                        why = "quarantine is inside a reference folder: %s" % dst
                        root_ok = False
                        break
                if not root_ok:
                    refused.append((row.get("path"), why))
                    print("REFUSED - %s" % why)
                    continue
                accepted.append(row)
            else:
                refused.append((row.get("path"), why))
                print("REFUSED - %s" % why)
        entries = _entries_for(accepted)
        token = confirmation_token("declutter-quarantine", entries)
        _print_unit_list(accepted, "quarantine", roots, explicit_q, jf=jf,
                         dry=not a.apply)
        print("Confirmation token: %s" % token)
        if not a.apply:
            print("would quarantine %d unit(s), %d refused"
                  % (len(accepted), len(refused)))
            if refused:
                return EXIT_PARTIAL
            return EXIT_OK
        if not a.confirm or a.confirm != token:
            print("REFUSED: missing or wrong confirmation token. Nothing was moved.")
            return EXIT_REFUSED
        done = 0
        for row in accepted:
            moved = []
            unit_id = "declutter:" + row["path"]
            try:
                assert jf is not None
                for p in unit_paths(row):
                    root = _root_of(p, roots)
                    assert root is not None
                    qroot = explicit_q or os.path.join(root, QUARANTINE)
                    dst = os.path.join(qroot, os.path.relpath(p, root))
                    digest = sha256(p)
                    rec = {"action": "apply", "unit": unit_id,
                           "src": p, "dst": dst, "sha256": digest,
                           "quarantine_root": qroot, "role": _role(row, p),
                           "class": row.get("class"), "subclass": row.get("subclass"),
                           "time": now()}
                    # intent first: if interrupted after the move, undo.py still
                    # sees the record and can restore the file
                    _journal_write(jf, dict(rec, status="moving"))
                    try:
                        move_file(p, dst, digest)
                        _journal_write(jf, dict(rec, status="applied"))
                        moved.append((p, dst, digest))
                    except BaseException:
                        if os.path.lexists(dst) and not os.path.lexists(p):
                            move_file(dst, p, sha256(dst))
                        _journal_write(jf, {"action": "undo", "dst": dst, "src": p,
                                            "unit": unit_id, "time": now()})
                        raise
                done += 1
                print("quarantined %s" % row.get("path"))
            except BaseException as exc:  # noqa: BLE001 - rollback even on Ctrl+C
                rollback_error = None
                try:
                    for p, dst, _digest in reversed(moved):
                        move_file(dst, p, sha256(dst))
                        _journal_write(jf, {"action": "undo", "dst": dst, "src": p,
                                            "unit": unit_id, "time": now()})
                except BaseException as rexc:  # noqa: BLE001
                    rollback_error = rexc
                if rollback_error is not None:
                    refused.append((row.get("path"), "failed and rolled back: %s; "
                                    "ROLLBACK FAILED: %s (unit left split, fix by hand)"
                                    % (exc, rollback_error)))
                else:
                    refused.append((row.get("path"), "failed and rolled back: %s" % exc))
                print("REFUSED - %s" % refused[-1][1])
                if isinstance(exc, KeyboardInterrupt):
                    if jf is not None:
                        jf.flush()
                    write_mapping(journal)
                    raise
        if jf is not None:
            jf.flush()
        write_mapping(journal)
        print("done: %d unit(s) quarantined, %d refused" % (done, len(refused)))
        return EXIT_PARTIAL if refused else EXIT_OK
    finally:
        if jf is not None:
            jf.close()


if __name__ == "__main__":
    sys.exit(main())
