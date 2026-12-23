#!/usr/bin/env python3
"""#590 CONS-DEDUP-METADATA/OVERRIDE fail-before tests for media-consolidate.

Covers:
1. consolidate dry-run dedup surfaces metadata hints and forwards
   --merge-metadata to the dedup apply; organize sees the merged date and the
   final destination path carries it (end-to-end pipeline).
2. Per-group keeper override through `dry-run dedup --keeper-overrides FILE`:
   the file is bound to the normal confirm token (editing it refuses the old
   token, exit 6), and apply uses the overridden keeper without editing
   plan.json.

Run: python3 -I plugins/media-consolidate/tests/test_dedup_590.py
"""
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
PLUGIN = os.path.dirname(HERE)
SCRIPTS = os.path.join(PLUGIN, "skills", "media-consolidate", "scripts")
CON = os.path.join(SCRIPTS, "consolidate.py")

FF = ["ffmpeg", "-nostdin", "-hide_banner", "-v", "error", "-y"]
FAILED = []


def check(cond, msg, detail=""):
    if cond:
        print("ok   %s" % msg)
    else:
        FAILED.append(msg)
        print("FAIL %s %s" % (msg, detail))


def run(args):
    return subprocess.run(args, capture_output=True, text=True, timeout=600)


def con(*args):
    return run([sys.executable, "-I", CON] + list(args))


def ff(*args):
    p = run(FF + list(args))
    if p.returncode != 0:
        raise RuntimeError("ffmpeg failed: %s" % (p.stderr or "")[-400:])


def token_of(proc):
    for line in (proc.stdout or "").splitlines():
        if line.startswith("CONFIRM TOKEN:"):
            return line.split(":", 1)[1].strip()
    return None


def init_state(base, name, src, dest, state):
    p = con("init", "--state", state, "--source", src, "--dest", dest,
            "--tz", "America/Sao_Paulo", "--work-mode", "in-place",
            "--min-age", "0", "--skip", "repair", "--skip", "sensitive",
            "--skip", "convert")
    check(p.returncode == 0, "%s: init exits 0" % name, p.stderr[-500:])


def old_mtime(path):
    os.utime(path, (1_600_000_000, 1_600_000_000))


def test_merge_metadata_end_to_end(base):
    root = os.path.join(base, "590-merge")
    src, dest, state = (os.path.join(root, x) for x in ("src", "dest", "state"))
    os.makedirs(src)
    keeper = os.path.join(src, "keeper.jpg")
    small = os.path.join(src, "small.jpg")
    ff("-f", "lavfi", "-i", "testsrc2=size=640x480", "-frames:v", "1", "-q:v", "2", keeper)
    ff("-i", keeper, "-vf", "scale=320:240", "-frames:v", "1", "-q:v", "5", small)
    with open(small + ".json", "w", encoding="utf-8") as fh:
        json.dump({"title": "small.jpg", "people": [{"name": "Alice"}],
                   "description": "holiday",
                   "photoTakenTime": {"timestamp": "1600000000"}}, fh)
    for p in (keeper, small, small + ".json"):
        old_mtime(p)
    init_state(base, "merge", src, dest, state)
    p = con("scan", "--state", state, "dedup")
    check(p.returncode == 0, "merge: scan dedup exits 0", p.stderr[-500:])
    if p.returncode != 0:
        return
    # without --merge-metadata the stage question shows the hints
    p = con("dry-run", "--state", state, "dedup")
    check(p.returncode == 0, "merge: dry-run without merge exits 0", p.stderr[-500:])
    check("dedup metadata:" in (p.stdout or "") and "--merge-metadata" in (p.stdout or ""),
          "merge: dedup stage question surfaces metadata hints", p.stdout[-600:])
    # with --merge-metadata the sibling dry-run merges into <keeper>.xmp
    p = con("dry-run", "--state", state, "dedup", "--merge-metadata")
    check(p.returncode == 0 and bool(token_of(p)),
          "merge: dry-run dedup --merge-metadata exits 0 with token",
          (p.stdout or "")[-400:] + (p.stderr or "")[-400:])
    if p.returncode != 0:
        return
    dry_txt = open(os.path.join(state, "plans", "02-dedup", "dryrun.txt"),
                   encoding="utf-8").read()
    check("[dry-run] merge metadata into" in dry_txt and "people/face tags" in dry_txt,
          "merge: dedup dryrun.txt shows the merge", dry_txt[-800:])
    tok = token_of(p)
    p = con("apply", "--state", state, "dedup", "--confirm", tok or "missing")
    check(p.returncode == 0, "merge: apply dedup exits 0", p.stderr[-600:])
    xmp = keeper + ".xmp"
    check(os.path.isfile(xmp), "merge: keeper XMP sidecar was written")
    check(os.path.isfile(keeper) and not os.path.exists(small),
          "merge: keeper stays, loser quarantined")
    if os.path.isfile(xmp):
        txt = open(xmp, encoding="utf-8", errors="replace").read()
        check("Alice" in txt and "holiday" in txt and "DateTimeOriginal" in txt,
              "merge: merged sidecar carries people/description/date", txt[:500])
    # organize sees the merged date and writes it in the destination path
    p = con("scan", "--state", state, "organize")
    check(p.returncode == 0, "merge: scan organize exits 0", p.stderr[-500:])
    plan = json.load(open(os.path.join(state, "plans", "03-organize", "plan.json"),
                          encoding="utf-8"))
    groups = plan.get("groups") or []
    main = [g for g in groups if g.get("main") == keeper]
    check(bool(main) and str((main[0].get("date") or {}).get("datetime", "")).startswith("2020-09-13"),
          "merge: organize sees the merged date", str(groups)[:600])
    p = con("dry-run", "--state", state, "organize")
    tok = token_of(p)
    check(p.returncode == 0 and bool(tok), "merge: dry-run organize exits 0 with token",
          p.stderr[-400:])
    p = con("apply", "--state", state, "organize", "--confirm", tok or "missing")
    check(p.returncode == 0, "merge: apply organize exits 0", p.stderr[-500:])
    found = []
    for d, _, fs in os.walk(dest):
        for f in fs:
            found.append(os.path.relpath(os.path.join(d, f), dest).replace(os.sep, "/"))
    check(any(x.startswith("2020/2020-09-13_122640") for x in found),
          "merge: destination path carries the merged date", str(found))


def test_keeper_override_bound_to_token(base):
    root = os.path.join(base, "590-override")
    src, dest, state = (os.path.join(root, x) for x in ("src", "dest", "state"))
    os.makedirs(src)
    a = os.path.join(src, "a.jpg")
    b = os.path.join(src, "b.jpg")
    ff("-f", "lavfi", "-i", "testsrc2=size=160x120", "-frames:v", "1", "-q:v", "2", a)
    shutil.copyfile(a, b)
    old_mtime(a)
    old_mtime(b)
    init_state(base, "override", src, dest, state)
    p = con("scan", "--state", state, "dedup")
    check(p.returncode == 0, "override: scan dedup exits 0", p.stderr[-500:])
    if p.returncode != 0:
        return
    plan_path = os.path.join(state, "plans", "02-dedup", "plan.json")
    plan_sha = hashlib.sha256(open(plan_path, "rb").read()).hexdigest()
    plan = json.load(open(plan_path, encoding="utf-8"))
    check(plan["groups"] and plan["groups"][0]["keeper"] == a,
          "override: scan keeper is the first path")
    ov = os.path.join(root, "overrides.csv")
    with open(ov, "w", encoding="utf-8") as fh:
        fh.write("%s,%s\n" % (a, b))
    p = con("dry-run", "--state", state, "dedup", "--keeper-overrides", ov)
    tok1 = token_of(p)
    check(p.returncode == 0 and bool(tok1),
          "override: dry-run accepts --keeper-overrides", p.stderr[-500:])
    if p.returncode != 0:
        return
    dry_txt = open(os.path.join(state, "plans", "02-dedup", "dryrun.txt"),
                   encoding="utf-8").read()
    check("[keeper override]" in dry_txt and b in dry_txt,
          "override: dry-run lists the override", dry_txt[-500:])
    # editing the override file after the dry-run invalidates the token
    with open(ov, "a", encoding="utf-8") as fh:
        fh.write("# changed after dry-run\n")
    p = con("apply", "--state", state, "dedup", "--confirm", tok1 or "missing")
    check(p.returncode == 6, "override: stale override file refuses the old token",
          "rc=%d %s" % (p.returncode, (p.stderr or "")[-300:]))
    check(os.path.isfile(a) and os.path.isfile(b), "override: refusal changed nothing")
    p = con("dry-run", "--state", state, "dedup", "--keeper-overrides", ov)
    tok2 = token_of(p)
    check(p.returncode == 0 and bool(tok2) and tok2 != tok1,
          "override: fresh dry-run gives a new token")
    p = con("apply", "--state", state, "dedup", "--confirm", tok2 or "missing")
    check(p.returncode == 0, "override: apply exits 0", p.stderr[-500:])
    check(os.path.isfile(b) and not os.path.exists(a),
          "override: new keeper stays and old keeper is quarantined")
    check(os.path.isfile(os.path.join(src, "_duplicados", "a.jpg")),
          "override: old keeper moved to _duplicados")
    check(hashlib.sha256(open(plan_path, "rb").read()).hexdigest() == plan_sha,
          "override: plan.json untouched")


def main():
    if shutil.which("ffmpeg") is None or shutil.which("exiftool") is None:
        print("SKIP: ffmpeg/exiftool not installed")
        return 1
    base = os.path.realpath(tempfile.mkdtemp(prefix="cons590-"))
    try:
        test_merge_metadata_end_to_end(base)
        test_keeper_override_bound_to_token(base)
    finally:
        shutil.rmtree(base, ignore_errors=True)
    print("checks: failures=%d" % len(FAILED))
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
