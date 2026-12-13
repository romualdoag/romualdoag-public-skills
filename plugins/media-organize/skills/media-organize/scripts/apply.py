#!/usr/bin/env python3
"""Execute a plan made by scan.py - only after the user approved it.

Usage:
  python3 -I apply.py PLAN_DIR/plan.json [--mode copy|move] [--apply] [--dry-run]
                      [--set-file-date] [--limit N]

Dry-run unless --apply: without --apply nothing is written, the plan is only
printed. --dry-run is accepted as an explicit spelling of the same default.
--apply and --dry-run together are refused.

--mode copy (default): originals stay where they are; copies are verified by
                       SHA-256 before being recorded.
--mode move          : files are moved (rename on the same disk, copy+verify+
                       delete-source across disks).
--set-file-date      : set the file modification time of the NEW file to the
                       capture date (Finder/Explorer sort by it).

Safety:
  - refuses if a source changed since the plan was made (size or mtime);
  - never overwrites: an existing target aborts that operation;
  - members of a group (photo + sidecars + Live Photo video) are applied
    together; if one fails, the ones already done in that group are rolled back;
  - every completed operation is appended to PLAN_DIR/journal.jsonl, which
    undo.py uses to revert.
"""
import datetime as dt
import hashlib
import json
import os
import shutil
import sys
import time
from collections import OrderedDict
from contextlib import nullcontext

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import medialib as ml  # noqa: E402


# ---- incremental stderr progress (O-PROG, #125) --------------------------------
# Local helper on purpose: the shared copy (scripts/medialib.py) must stay
# byte-identical to shared/medialib.py (tools/sync_shared.py --check gate), so
# these ~20 lines live here instead of there. Progress goes to stderr ONLY -
# stdout is a contract (run_tests.py asserts byte-identical apply output).
# Lines carry counts (+ GB) only, never file names (privacy: stderr is pasted
# into PRs). Small runs stay silent unless MEDIA_ORGANIZE_PROGRESS=1; large
# runs (200+ items) always report. First and last call per (label, total)
# always emit, so 0% and 100% are guaranteed; calls in between emit at most
# every _PROG_EVERY_S seconds. Never \r/ANSI (Windows CI + log friendly).
_PROG_MIN_TOTAL = 200
_PROG_EVERY_S = 5.0
_prog_last = {}


def _progress_on(total):
    flag = os.environ.get("MEDIA_ORGANIZE_PROGRESS", "")
    if flag == "0":
        return False
    return total >= _PROG_MIN_TOTAL or flag == "1"


def progress(label, cur, total, extra=""):
    """Write one `[label cur/total]` (+ extra) line to stderr, throttled."""
    if total <= 0 or not _progress_on(total):
        return
    now = time.monotonic()
    key = (label, total)
    if key in _prog_last and cur < total and now - _prog_last[key] < _PROG_EVERY_S:
        return
    _prog_last[key] = now
    line = "[%s %d/%d]" % (label, cur, total)
    if extra:
        line += " " + extra
    sys.stderr.write(line + "\n")
    sys.stderr.flush()


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def same_device(a, b_dir):
    try:
        return os.stat(a).st_dev == os.stat(b_dir).st_dev
    except OSError:
        return False


def do_op(op, mode):
    src, dst = op["src"], op["dst"]
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    case_only = os.path.lexists(dst) and os.path.samefile(src, dst) and src != dst
    if os.path.lexists(dst) and not case_only:
        raise RuntimeError(f"target exists: {dst}")
    if case_only:
        if mode != "move":
            raise RuntimeError(f"copy onto the same file (case-insensitive disk): {dst}")
        digest = sha256(src)
        tmp = dst + ".media-organize-case"
        os.rename(src, tmp)  # APFS/NTFS: a case-only rename must go through another name
        os.rename(tmp, dst)
        return digest
    digest = sha256(src)
    if mode == "move" and same_device(src, os.path.dirname(dst)):
        os.rename(src, dst)  # atomic, metadata preserved
    else:
        tmp = dst + ".media-organize-tmp"
        shutil.copy2(src, tmp)
        if sha256(tmp) != digest:
            os.remove(tmp)
            raise RuntimeError(f"copy verification failed: {src}")
        os.rename(tmp, dst)
        if mode == "move":
            os.remove(src)
    return digest


def undo_op(rec):
    if rec["mode"] == "move":
        os.makedirs(os.path.dirname(rec["src"]), exist_ok=True)
        if not os.path.lexists(rec["src"]):
            shutil.move(rec["dst"], rec["src"])
    elif os.path.exists(rec["dst"]) and sha256(rec["dst"]) == rec["sha256"]:
        os.remove(rec["dst"])


def main():
    args = [a for a in sys.argv[1:]]
    if not args or args[0].startswith("--"):
        print(__doc__)
        sys.exit(2)
    plan_path = os.path.abspath(args[0])
    mode = "copy"
    if "--mode" in args:
        mode = args[args.index("--mode") + 1]
    if mode not in ("copy", "move"):
        sys.exit("--mode must be copy or move")
    if "--apply" in args and "--dry-run" in args:
        sys.exit("--apply and --dry-run are mutually exclusive")
    dry = "--apply" not in args
    set_date = "--set-file-date" in args
    limit = int(args[args.index("--limit") + 1]) if "--limit" in args else None

    plan = json.load(open(plan_path, encoding="utf-8"))
    if plan.get("tool") != "media-organize" or plan.get("schema") != 1:
        if "schema" not in plan:
            sys.exit("refusing plan without a 'schema' key (made by an older scan.py): "
                     "re-run scan.py to make a new plan, then review it before applying")
        sys.exit(f"refusing plan with unsupported schema {plan.get('schema')!r} "
                 f"(tool={plan.get('tool')!r}; this apply.py handles media-organize schema 1): "
                 "update media-organize and re-run scan.py")
    journal = os.path.join(os.path.dirname(plan_path), "journal.jsonl")
    done_dst = set()
    if os.path.exists(journal):
        for line in open(journal, encoding="utf-8"):
            r = json.loads(line)
            if r.get("action") == "apply":
                done_dst.add(r["dst"])
    dates = {g["main"]: g["date"]["datetime"] for g in plan["groups"]}

    groups = OrderedDict()
    for op in plan["operations"]:
        groups.setdefault(op["group"], []).append(op)

    # never touch a Photos library: sources, destinations, destination root (also via symlinks)
    ml.refuse_if_photos_library(plan.get("dest"), what="plan destination")
    for op in plan["operations"]:
        ml.refuse_if_photos_library(op["src"], what="source")
        ml.refuse_if_photos_library(op["dst"], what="destination")

    # pre-flight: sources unchanged, targets free
    problems = []
    total_ops = sum(len(ops) for ops in groups.values())
    progress("apply 1/2 preflight", 0, total_ops)
    _pi = 0
    for gid, ops in groups.items():
        for op in ops:
            _pi += 1
            progress("apply 1/2 preflight", _pi, total_ops)
            if op["dst"] in done_dst:
                continue
            if not os.path.exists(op["src"]):
                problems.append(f"missing source: {op['src']}")
                continue
            st = os.stat(op["src"])
            if st.st_size != op["size"] or abs(st.st_mtime - op["mtime"]) > 1:
                problems.append(f"source changed since scan: {op['src']}")
            if os.path.lexists(op["dst"]) and not (os.path.exists(op["src"])
                                                   and os.path.samefile(op["src"], op["dst"])):
                problems.append(f"target already exists: {op['dst']}")
    if problems:
        print("REFUSED - re-run scan.py:\n  " + "\n  ".join(problems[:30]))
        if len(problems) > 30:
            print(f"  ... and {len(problems) - 30} more")
        sys.exit(1)

    n_groups = n_ops = 0
    copy_lbl = "apply 2/2 " + mode
    total_bytes = sum(op.get("size", 0) for ops in groups.values() for op in ops
                      if op["dst"] not in done_dst)
    done_bytes = 0

    def _gb():
        return "%.1f/%.1f GB" % (done_bytes / 1e9, total_bytes / 1e9)

    # dry-run (the default) must not leave anything behind, not even the journal
    with open(journal, "a", encoding="utf-8") if not dry else nullcontext() as jf:
        progress(copy_lbl, 0, len(groups), _gb())
        for _ai, (gid, ops) in enumerate(groups.items(), 1):
            progress(copy_lbl, _ai - 1, len(groups), _gb())
            todo = [op for op in ops if op["dst"] not in done_dst]
            if not todo:
                continue
            if limit is not None and n_groups >= limit:
                break
            if dry:
                for op in todo:
                    print(f"[dry-run] {mode} {op['src']} -> {op['dst']}")
                n_groups += 1
                n_ops += len(todo)
                done_bytes += sum(op.get("size", 0) for op in todo)
                continue
            done = []
            try:
                for op in todo:
                    digest = do_op(op, mode)
                    rec = {"action": "apply", "mode": mode, "src": op["src"], "dst": op["dst"],
                           "dest_root": plan["dest"],
                           "sha256": digest, "time": dt.datetime.now().isoformat(timespec="seconds")}
                    done.append(rec)
                    if set_date and dates.get(gid):
                        t = dt.datetime.fromisoformat(dates[gid]).timestamp()
                        os.utime(op["dst"], (t, t))
            except Exception as e:  # noqa: BLE001 - roll back this group
                for rec in reversed(done):
                    undo_op(rec)
                print(f"FAILED group {gid}: {e} (group rolled back)")
                continue
            for rec in done:
                jf.write(json.dumps(rec, ensure_ascii=False) + "\n")
            jf.flush()
            n_groups += 1
            n_ops += len(done)
            done_bytes += sum(op.get("size", 0) for op in todo)
        progress(copy_lbl, len(groups), len(groups), _gb())
    if not dry:
        import csv
        mapping = os.path.join(os.path.dirname(plan_path), "mapping.csv")
        rows = [json.loads(l) for l in open(journal, encoding="utf-8") if l.strip()]
        undone = {r["dst"] for r in rows if r.get("action") == "undo"}
        with open(mapping, "w", newline="", encoding="utf-8") as mf:
            w = csv.writer(mf)
            w.writerow(["original_path", "new_path", "sha256", "mode", "time"])
            for r in rows:
                if r.get("action") == "apply" and r["dst"] not in undone:
                    w.writerow([r["src"], r["dst"], r["sha256"], r["mode"], r["time"]])
    print(f"{'would apply (dry run; add --apply)' if dry else 'applied'}: {n_groups} group(s), {n_ops} file(s), mode={mode}"
          + ("" if dry else f"\njournal: {journal}  (undo: python3 -I undo.py {journal})"))


if __name__ == "__main__":
    main()
