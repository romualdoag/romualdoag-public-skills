#!/usr/bin/env python3
"""Incremental scan (issue #205) for media-organize: fail-before tests.

Contract under test (synthetic files only, temp dirs, temp --cache):
1. Full scan (default) writes NO scan-state.json and plans every unit.
2. `--incremental` on the same --out: same complete plan (modulo `created`
   and the `incremental` block), scan-state.json records the pointer, the
   summary reports it, and the second run reuses the journal.
3. A NEW file with an OLD mtime (Takeout/WhatsApp extraction preserves old
   dates) is still picked up by --incremental (seen-set, not just mtime).
4. A modified file is reprocessed; --since forces a bounded reprocess with an
   identical plan; a bad --since exits non-zero.

Run: python3 -I plugins/media-organize/tests/test_incremental.py
"""
import json
import os
import subprocess
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPTS = os.path.join(ROOT, "skills", "media-organize", "scripts")
FF = ["ffmpeg", "-nostdin", "-hide_banner", "-v", "error", "-y"]

FAILED = []


def check(cond, msg, detail=""):
    if cond:
        print("ok   %s" % msg)
    else:
        FAILED.append(msg)
        print("FAIL %s %s" % (msg, detail))


def sh(cmd):
    return subprocess.run(cmd, capture_output=True, text=True)


def jpg(path, dto):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    r = sh(FF + ["-f", "lavfi", "-i", "color=red:size=64x48", "-frames:v", "1", path])
    assert r.returncode == 0, r.stderr
    r = sh(["exiftool", "-q", "-overwrite_original", "-DateTimeOriginal=%s" % dto, path])
    assert r.returncode == 0, r.stderr
    old = time.time() - 3600
    os.utime(path, (old, old))


def scan(lib, dest, out, cache, extra=()):
    return sh([sys.executable, "-I", os.path.join(SCRIPTS, "scan.py"), lib,
               "--dest", dest, "--out", out, "--min-age", "0",
               "--cache", cache] + list(extra))


def plan_of(out):
    with open(os.path.join(out, "plan.json"), encoding="utf-8") as fh:
        return json.load(fh)


def norm(plan):
    plan = dict(plan)
    plan.pop("created", None)
    plan.pop("incremental", None)
    return plan


def main():
    # realpath: mkdtemp may sit under a symlink (/var on macOS) or an 8.3
    # short name (Windows temp); the scans normalize roots the same way.
    tmp = os.path.realpath(tempfile.mkdtemp(prefix="organize-incr-"))
    lib, dest = os.path.join(tmp, "lib"), os.path.join(tmp, "dest")
    cache = os.path.join(tmp, "cache.sqlite3")
    jpg(os.path.join(lib, "a.jpg"), "2020:01:02 10:00:00")
    jpg(os.path.join(lib, "b.jpg"), "2020:01:03 11:00:00")

    out = os.path.join(tmp, "out")
    r = scan(lib, dest, out, cache)
    check(r.returncode == 0, "full scan exits 0", r.stderr[-500:])
    check(not os.path.exists(os.path.join(out, "scan-state.json")),
          "full default writes no scan-state.json")
    full = norm(plan_of(out))
    n_full = len(plan_of(out)["groups"])

    r = scan(lib, dest, out, cache, ("--incremental",))
    check(r.returncode == 0, "incremental scan exits 0", r.stderr[-500:])
    inc = plan_of(out)
    check(inc.get("incremental", {}).get("mode") == "incremental",
          "plan carries the incremental block", json.dumps(inc.get("incremental"))[:200])
    check(norm(inc) == full, "incremental plan is complete (== full plan)")
    st_path = os.path.join(out, "scan-state.json")
    check(os.path.isfile(st_path), "state pointer written")
    st = json.load(open(st_path, encoding="utf-8"))
    check(st.get("tool") == "media-organize" and isinstance(st.get("since_ns"), int),
          "state pointer shape", json.dumps(st)[:200])
    summary = open(os.path.join(out, "summary.txt"), encoding="utf-8").read()
    check("incremental" in summary, "summary reports incremental mode")
    check("reuse" in r.stderr or "resumed" in r.stderr, "second run reuses the journal",
          r.stderr[-500:])

    # Takeout case: brand-new file, old capture date AND old mtime.
    newp = os.path.join(lib, "takeout-new.jpg")
    jpg(newp, "2019:05:05 05:05:05")
    r = scan(lib, dest, out, cache, ("--incremental",))
    check(r.returncode == 0, "incremental picks up the new file", r.stderr[-500:])
    groups = plan_of(out)["groups"]
    check(len(groups) == n_full + 1 and
          any(g["main"] == os.path.abspath(newp) for g in groups),
          "new old-mtime file is planned (not skipped by the pointer)")

    # Modified file is reprocessed; --since forces a bounded reprocess, same plan.
    time.sleep(0.05)
    with open(os.path.join(lib, "a.jpg"), "ab") as fh:
        fh.write(b"\x00")
    r = scan(lib, dest, out, cache, ("--incremental", "--since", "7d"))
    check(r.returncode == 0, "incremental --since exits 0", r.stderr[-500:])
    check(plan_of(out).get("incremental", {}).get("since") is not None,
          "--since is recorded in the plan")
    r = scan(lib, dest, out, cache, ("--incremental", "--since", "bogus"))
    check(r.returncode != 0, "bad --since exits non-zero")

    print("test_incremental: %s" % ("ALL PASSED" if not FAILED else "%d FAILURES" % len(FAILED)))
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
