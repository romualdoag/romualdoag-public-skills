#!/usr/bin/env python3
"""Quarantine videos flagged by social_scan.py. Dry run by default.

Usage:
  social_apply.py PLAN_DIR/social_plan.json [--only CSV] [--quarantine DIR]
      [--reference DIR ...] [--journal FILE] [--dry-run | --apply]

What moves: the selected files plus their sidecars (.xmp/.aae/Takeout .json).
With --only labels.csv every approve-row moves (the user decided); without
--only, a dry run lists the `confirmed` rows, but --apply refuses them
unreviewed (`likely` is never moved on its own). Pass --only labels.csv
(written by review_ui, path,label,...: only label==approve rows move) or a
social_review.csv edited by hand (same rule on its `label` column), or pass
--allow-unreviewed to quarantine every confirmed row sight unseen.

Safety: dry run unless --apply; every file AND each of its sidecars must still
match the plan (exists, size, mtime, SHA-256; the scan records the sidecar
manifest too) - a file that fails is REFUSED WHOLE (nothing of it
moves) and others proceed; never overwrites (atomic os.link, fails if the
target exists); every move is SHA-256 verified and a failed unit is rolled
back; refuses *.photoslibrary and reference folders; re-running is idempotent
(files the journal shows as moved are skipped).
Journal: journal.jsonl + mapping.csv next to the plan (or --journal);
social_undo.py restores from it.
Exit codes: 0 ok, 1 refused (bad plan / forbidden path), 2 usage, 3 some refused.
"""
import argparse
import csv
import json
import os
import stat
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import apply as ap  # noqa: E402 - move/journal primitives (move_file, sha256, ...)
import medialib as ml  # noqa: E402

QUARANTINE = "_social_stamp"
# Networks whose confirmed stamps may be permanently deleted (owner decision).
# `likely`, experimental/name-only/editor marks and all other networks are
# never deleted (they keep the review-only behaviour).
SUPPORTED_NETWORKS = ("tiktok", "kwai")


def select(plan_files, only):
    """(todo, problems): plan file dicts to quarantine."""
    by_path = {f["path"]: f for f in plan_files}
    if not only:
        return [f for f in plan_files if f.get("tier") == "confirmed"], []
    with open(only, newline="", encoding="utf-8") as fh:
        rows = list(csv.reader(fh))
    if not rows or "path" not in [h.strip().lower() for h in rows[0]]:
        sys.exit("--only: the CSV needs a header with a `path` column (review.csv or labels.csv)")
    header = [h.strip().lower() for h in rows[0]]
    pi = header.index("path")
    problems = []
    if "label" in header:
        li = header.index("label")
        wanted = [r[pi] for r in rows[1:]
                  if r and len(r) > max(pi, li) and r[li].strip().lower() == "approve"]
    else:
        wanted = [r[pi] for r in rows[1:]
                  if r and len(r) > pi and by_path.get(r[pi], {}).get("tier") == "confirmed"]
    todo = []
    for p in wanted:
        if p not in by_path:
            problems.append("--only: not a file of this plan: %s" % p)
        else:
            todo.append(by_path[p])
    return todo, problems


def select_delete(plan_files, only):
    """Only confirmed rows of a supported network are eligible for deletion.

    Returns (todo, problems, skipped): `skipped` names rows that were selected
    (or present) but are never deletable (likely / unsupported / editor mark).
    """
    by_path = {f["path"]: f for f in plan_files}
    problems = []
    if not only:
        wanted = [f for f in plan_files if f.get("tier") == "confirmed"]
    else:
        with open(only, newline="", encoding="utf-8") as fh:
            rows = list(csv.reader(fh))
        if not rows or "path" not in [h.strip().lower() for h in rows[0]]:
            sys.exit("--only: the CSV needs a header with a `path` column (review.csv or labels.csv)")
        header = [h.strip().lower() for h in rows[0]]
        pi = header.index("path")
        if "label" in header:
            li = header.index("label")
            names = [r[pi] for r in rows[1:]
                     if r and len(r) > max(pi, li) and r[li].strip().lower() == "approve"]
        else:
            names = [r[pi] for r in rows[1:]
                     if r and len(r) > pi and by_path.get(r[pi], {}).get("tier") == "confirmed"]
        wanted = []
        for p in names:
            if p not in by_path:
                problems.append("--only: not a file of this plan: %s" % p)
            else:
                wanted.append(by_path[p])
    todo, skipped = [], []
    for f in wanted:
        pf = str(f.get("platform") or "").lower()
        if f.get("tier") == "confirmed" and pf in SUPPORTED_NETWORKS:
            todo.append(f)
        else:
            skipped.append(f)
    return todo, problems, skipped


def _root_of(path, roots):
    for root in roots:
        try:
            rel = os.path.relpath(path, root)
        except ValueError:
            continue  # different drive (native Windows): not under this root
        if not rel.startswith(".." + os.sep) and rel != "..":
            return root
    return None


def _regular(path):
    try:
        st = os.lstat(path)
    except OSError:
        return False
    return stat.S_ISREG(st.st_mode)


def preflight_delete(todo, roots, refs):
    """[(path, reason)] why the whole delete batch must be refused ([] = safe)."""
    issues, seen = [], set()
    for f in todo:
        src = f["path"]
        sidecars, side_err = plan_sidecars(f)
        if side_err:
            issues.append((src, side_err))
            sidecars = []
        if _root_of(src, roots) is None:
            issues.append((src, "file is outside every scanned root: %s" % src))
        for r in refs:
            if ml.path_inside(src, r):
                issues.append((src, "file is inside a reference folder (never touched): %s" % src))
        for p, want in [(src, f)] + sidecars:
            if p in seen:
                issues.append((p, "two deletions map to the same path: %s" % p))
            seen.add(p)
            if ml.photos_library_hit(p):
                issues.append((p, "refusing a Photos library path: %s" % p))
            if not _regular(p):
                issues.append((p, "not a regular file (missing/symlink/junction): %s" % p))
                continue
            try:
                if os.stat(p).st_nlink > 1:
                    issues.append((p, "file is a hard-link alias (deleting it frees nothing): %s" % p))
            except OSError:
                pass
            why = stale_reason(p, want["size"], want["mtime_ns"], want["sha256"])
            if why:
                issues.append((p, why))
    return issues


def _placeholder_refusal(path, st=None):
    """Refusal reason when `path` is a cloud placeholder, else None.

    A file evicted between scan and apply keeps the same size/mtime, so the
    stat checks pass and hashing it would trigger the cloud download (P1):
    refuse first, hash never. `st` may be an already-taken stat (avoids a
    re-stat); only `st` is consulted then.
    """
    if ml.is_placeholder(path, st):
        return ("cloud placeholder not downloaded (evicted between scan and "
                "apply - re-run scan.py after hydration): %s" % path)
    return None


def plan_sidecars(f):
    """([(path, meta)], error) from a plan file's sidecars list.

    The scan records {path, size, mtime_ns, sha256} per sidecar so apply can
    refuse a sidecar changed after the scan (P5: never compare it with its
    own current state). A legacy path-only entry cannot be checked and is
    refused as a stale plan until re-scanned.
    """
    out = []
    for sc in f.get("sidecars") or []:
        if isinstance(sc, str):
            return [], ("sidecar has no size/mtime/SHA manifest in the plan "
                        "(stale plan: re-scan): %s" % sc)
        if not isinstance(sc, dict) or not isinstance(sc.get("path"), str) \
                or type(sc.get("size")) is not int \
                or type(sc.get("mtime_ns")) is not int \
                or not isinstance(sc.get("sha256"), str):
            return [], ("malformed sidecar entry in plan (need path, size, "
                        "mtime_ns, sha256; re-scan)")
        out.append((sc["path"], sc))
    return out, None


def stale_reason(path, want_size, want_mtime_ns, want_sha):
    try:
        st = os.stat(path)
    except OSError:
        return "missing since the scan (stale plan): %s" % path
    if st.st_size != want_size or st.st_mtime_ns != want_mtime_ns:
        return "size/mtime changed since the scan (stale plan): %s" % path
    ph = _placeholder_refusal(path, st)
    if ph:
        return ph
    if ap.sha256(path) != want_sha:
        return "content changed since the scan (stale plan): %s" % path
    return None


def main(argv=None):
    ml.fix_stdio()
    argv = sys.argv[1:] if argv is None else argv
    pa = argparse.ArgumentParser(description=__doc__.splitlines()[0],
                                 allow_abbrev=False)  # #287
    pa.add_argument("plan")
    pa.add_argument("--only", default=None)
    pa.add_argument("--action", choices=("delete", "quarantine", "skip"), default=None,
                    help="confirmed supported-network videos: delete is the default answer "
                         "of the question (permanent, needs --apply --confirm TOKEN from the "
                         "dry run); quarantine moves to _social_stamp/; without an explicit "
                         "answer the action is skip")
    pa.add_argument("--yes", action="store_true",
                    help="accepted for symmetry; alone it never confirms a permanent delete")
    pa.add_argument("--confirm", default=None,
                    help="confirmation token printed by the --action delete dry run")
    pa.add_argument("--allow-unreviewed", action="store_true", default=False,
                    help="with --apply and no --only, quarantine every "
                         "confirmed row sight unseen (default: refused, "
                         "review first and pass --only labels.csv)")
    pa.add_argument("--quarantine", default=None)
    pa.add_argument("--reference", action="append", default=[])
    pa.add_argument("--journal", default=None)
    g = pa.add_mutually_exclusive_group()
    g.add_argument("--dry-run", dest="apply", action="store_false", default=False)
    g.add_argument("--apply", dest="apply", action="store_true")
    a = pa.parse_args(argv)

    plan_path = os.path.abspath(a.plan)
    try:
        with open(plan_path, encoding="utf-8") as fh:
            plan = json.load(fh)
    except (OSError, ValueError) as exc:
        sys.exit("bad plan %s: %s" % (a.plan, exc))
    if not isinstance(plan, dict) or plan.get("version") != 1 or "files" not in plan:
        sys.exit("bad plan %s: not a social_plan.json (version 1)" % a.plan)
    plan_dir = os.path.dirname(plan_path)
    journal = os.path.abspath(a.journal) if a.journal else os.path.join(plan_dir, "journal.jsonl")
    roots = [os.path.abspath(r) for r in plan.get("roots", [])]
    refs = [os.path.abspath(r) for r in (a.reference or [])]
    for r in refs:
        if not os.path.isdir(r):
            sys.exit("not a directory (check for typos): %s" % r)
    ml.refuse_if_photos_library(plan_path, journal, what="plan")
    if a.quarantine:
        ml.refuse_if_photos_library(os.path.abspath(a.quarantine), what="--quarantine")

    action = a.action or "skip"
    n_likely = sum(1 for f in plan["files"] if f.get("tier") == "likely")

    if action == "delete":
        todo, problems, skipped = select_delete(plan["files"], os.path.abspath(a.only) if a.only else None)
        if problems:
            print("REFUSED:")
            for p in problems:
                print("  " + p)
            return 1
        # idempotent re-run: files already journaled as deleted are skipped
        deleted_paths = set()
        if os.path.exists(journal):
            for r in ap.read_journal(journal):
                if r.get("action") == "delete" and r.get("status") == "deleted":
                    deleted_paths.add(r.get("src"))
        todo = [f for f in todo if f["path"] not in deleted_paths]
        if not todo:
            print("0 stamped videos deleted (0.0 MiB), 0 quarantined, %d listed as likely"
                  % n_likely)
            return 0
        issues = preflight_delete(todo, roots, refs)
        if issues:
            print("REFUSED - nothing was deleted:")
            for where, why in issues[:40]:
                print("  %s: %s" % (where, why))
            return 3
        entries = []
        for f in todo:
            entries.append((f["path"], f["sha256"]))
            sidecars, _err = plan_sidecars(f)
            for p, want in sidecars:
                entries.append((p, want["sha256"]))
        token = ap.confirmation_token("social-delete", entries)
        total = sum(f.get("size") or 0 for f in todo)
        print("stamped videos to delete permanently: %d video(s), %.1f MiB"
              % (len(todo), total / float(1 << 20)))
        for f in todo:
            print("  [delete] %s (%.1f MiB) platform=%s score=%s"
                  % (f["path"], (f.get("size") or 0) / float(1 << 20),
                     f.get("platform", "?"), f.get("score")))
            sidecars, _err = plan_sidecars(f)
            for p, _want in sidecars:
                print("    + sidecar %s" % p)
        if skipped:
            print("  kept (never deleted): %d row(s) not confirmed/supported" % len(skipped))
        print("PERMANENT DELETION - deleted at the user's request cannot be undone.")
        print("Confirmation token: %s" % token)
        if not a.apply or not a.confirm:
            print("Not deleted. To delete, re-run with --apply --confirm %s" % token)
            return 2
        if a.confirm != token:
            print("REFUSED: missing or wrong confirmation token. Nothing was deleted.")
            return 1
        jf = open(journal, "a", encoding="utf-8")
        done = 0
        try:
            for f in todo:
                src = f["path"]
                issues = preflight_delete([f], roots, refs)
                if issues:
                    print("REFUSED before %s: %s" % (src, issues[0][1]))
                    return 3
                sidecars, _err = plan_sidecars(f)
                sides = [{"path": p, "size": want.get("size"), "sha256": want.get("sha256")}
                         for p, want in sidecars]
                platform = f.get("platform")
                base = {"action": "delete", "unit": "social:" + src, "role": "social-stamp",
                        "src": src, "path": src, "sha256": f["sha256"], "size": f["size"],
                        "tier": f.get("tier"), "platform": platform, "network": platform,
                        "score": f.get("score"), "reason": f.get("reason"),
                        "evidence": f.get("evidence"), "sidecars": sides, "time": ap.now()}
                ap._journal_write(jf, dict(base, status="deleting"))
                for p, _want in sidecars:
                    if os.path.lexists(p):
                        os.unlink(p)
                os.unlink(src)
                ap._journal_write(jf, dict(base, status="deleted", time=ap.now()))
                root = _root_of(src, roots)
                if root:
                    ap.prune_empty(os.path.dirname(src), root)
                done += 1
                print("deleted %s" % src)
        finally:
            jf.close()
        write_mapping(journal)
        print("%d stamped videos deleted (%.1f MiB), 0 quarantined, %d listed as likely"
              % (done, total / float(1 << 20), n_likely))
        return 0

    if action == "skip":
        todo, problems = [], []
        print("skip: 0 stamped videos deleted (0.0 MiB), 0 quarantined, %d listed as likely"
              % n_likely)
        return 1 if problems else 0

    todo, problems = select(plan["files"], os.path.abspath(a.only) if a.only else None)
    if problems:
        print("REFUSED:")
        for p in problems:
            print("  " + p)
        return 1
    if not a.only and a.apply and not a.allow_unreviewed and todo:
        print("REFUSED: --apply without --only would quarantine %d unreviewed "
              "confirmed file(s). Review social_review.csv first "
              "(review_ui.py), then re-run with --only labels.csv, or pass "
              "--allow-unreviewed to quarantine every confirmed row sight "
              "unseen." % len(todo))
        return 1

    live = ap.live_records(ap.read_journal(journal))
    live_by_src = {}
    for r in live.values():
        live_by_src.setdefault(r["src"], r)
    refused, done = [], 0
    jf = open(journal, "a", encoding="utf-8") if a.apply else None
    try:
        for f in todo:
            src = f["path"]
            sidecars, side_err = plan_sidecars(f)
            unit_paths = [src] + [p for p, _ in sidecars]
            why = side_err
            if why is None:
                for r in refs:
                    if ml.path_inside(src, r):
                        why = "file is inside a reference folder (never touched): %s" % src
            if why is None:
                for p, want in [(src, f)] + sidecars:
                    ml.refuse_if_photos_library(p, what="source")
                    why = stale_reason(p, want["size"], want["mtime_ns"],
                                       want["sha256"])
                    if why is not None:
                        break
            if src in live_by_src and os.path.exists(live_by_src[src]["dst"]):
                print("[skip] already quarantined: %s" % src)
                continue
            dst = None
            qroot = os.path.abspath(a.quarantine) if a.quarantine else None
            if why is None:
                for root in roots:
                    try:
                        rel = os.path.relpath(src, root)
                    except ValueError:
                        continue  # different drive (native Windows): not under this root
                    if not rel.startswith(".." + os.sep) and rel != "..":
                        if qroot is None:
                            qroot = os.path.join(root, QUARANTINE)
                        dst = os.path.join(qroot, rel)
                        break
                if dst is None:
                    why = "file is outside every scanned root: %s" % src
            if why is None:
                for r in refs:
                    if ml.path_inside(dst, r):
                        why = "quarantine is inside a reference folder: %s" % dst
            if why is not None:
                refused.append((src, why))
                print("REFUSED - %s" % why)
                continue
            if not a.apply:
                print("[dry-run] quarantine %s -> %s (%s, tier %s)"
                      % (src, dst, f.get("platform", "?"), f.get("tier", "?")))
                done += 1
                continue
            assert dst is not None and qroot is not None  # else `why` is set above
            moved = []
            try:
                assert jf is not None  # only a real apply opens the journal
                for p in unit_paths:
                    if p == src:
                        d = dst
                    elif os.path.dirname(p) == os.path.dirname(src):
                        d = os.path.join(os.path.dirname(dst), os.path.basename(p))
                    else:
                        d = os.path.join(os.path.dirname(dst),
                                         os.path.relpath(p, os.path.dirname(src)))
                    rec = {"action": "apply", "unit": "social:" + src, "src": p, "dst": d,
                           "sha256": ap.sha256(p), "quarantine_root": qroot,
                           "role": "social-stamp", "tier": f.get("tier"),
                           "platform": f.get("platform"), "time": ap.now()}
                    ap.move_file(p, d, rec["sha256"])
                    jf.write(json.dumps(rec, ensure_ascii=False) + "\n")
                    moved.append((p, d))
                jf.flush()
                ap.prune_empty(os.path.dirname(dst), qroot)
                done += 1
                print("quarantined %s -> %s" % (src, dst))
            except Exception as e:  # noqa: BLE001
                try:
                    for p, d in reversed(moved):
                        ap.move_file(d, p, ap.sha256(d))
                except Exception as re:  # noqa: BLE001 - a failed rollback must not escape main()
                    refused.append((src, "failed and rolled back: %s; ROLLBACK FAILED: %s "
                                        "(unit left split, fix by hand)" % (e, re)))
                else:
                    refused.append((src, "failed and rolled back: %s" % e))
                print("REFUSED - %s" % refused[-1][1])
        if a.apply:
            write_mapping(journal)
    finally:
        if jf is not None:
            jf.close()
    print("%s: %d file(s) quarantined, %d refused"
          % ("would quarantine" if not a.apply else "done", done, len(refused)))
    if a.apply and action == "quarantine":
        print("%d stamped videos deleted (0.0 MiB), %d quarantined, %d listed as likely"
              % (0, done, n_likely))
    return 3 if refused else 0


def write_mapping(journal):
    status = {}
    deleted = []
    for r in ap.read_journal(journal):
        if r.get("action") == "apply":
            status[r["dst"]] = ("quarantined", r)
        elif r.get("action") == "delete" and r.get("status") == "deleted":
            deleted.append(r)
        elif r.get("action") == "undo" and r["dst"] in status:
            status[r["dst"]] = ("restored", status[r["dst"]][1])
    with open(os.path.join(os.path.dirname(journal), "mapping.csv"), "w",
              newline="", encoding="utf-8") as mf:
        w = csv.writer(mf)
        w.writerow(["original_path", "quarantine_path", "sha256", "tier", "platform", "time", "status"])
        for dst, (st, r) in status.items():
            w.writerow([r["src"], dst, r["sha256"], r.get("tier", ""),
                        r.get("platform", ""), r["time"], st])
        for r in deleted:
            w.writerow([r.get("src", r.get("path")), "", r.get("sha256", ""),
                        r.get("tier", ""), r.get("platform", ""), r.get("time", ""),
                        "deleted"])


if __name__ == "__main__":
    sys.exit(main())
