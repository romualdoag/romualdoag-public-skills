#!/usr/bin/env python3
"""Incremental scan (issue #205) for media-convert: fail-before tests.

Same contract as the organize/repair incremental tests, on plan.json +
summary: full default writes no scan-state.json; --incremental reuses
journaled units (identical plan modulo `created`/`incremental`), records the
pointer, picks up a new old-mtime file, honours --since, rejects a bad
--since. Synthetic files only (one tiny mp4), temp dirs, temp --cache.

Run: python3 -I plugins/media-convert/tests/test_incremental.py
"""
import json
import os
import subprocess
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPTS = os.path.join(ROOT, "skills", "media-convert", "scripts")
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


def vid(path, seed=0):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    r = sh(FF + ["-f", "lavfi", "-i", "testsrc=size=160x120:rate=5:duration=1",
                 "-c:v", "libx264", "-pix_fmt", "yuv420p",
                 "-vf", "hue=h=%d" % seed, path])
    assert r.returncode == 0, r.stderr
    old = time.time() - 3600
    os.utime(path, (old, old))


def scan(lib, out, cache, extra=()):
    return sh([sys.executable, "-I", os.path.join(SCRIPTS, "scan.py"), lib,
               "--out", out, "--min-age", "0",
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
    tmp = os.path.realpath(tempfile.mkdtemp(prefix="convert-incr-"))
    lib = os.path.join(tmp, "lib")
    cache = os.path.join(tmp, "cache.sqlite3")
    vid(os.path.join(lib, "a.mp4"))

    out = os.path.join(tmp, "out")
    r = scan(lib, out, cache)
    check(r.returncode == 0, "full scan exits 0", r.stderr[-800:])
    check(not os.path.exists(os.path.join(out, "scan-state.json")),
          "full default writes no scan-state.json")
    full = norm(plan_of(out))
    n_full = len(plan_of(out)["items"])

    r = scan(lib, out, cache, ("--incremental",))
    check(r.returncode == 0, "incremental scan exits 0", r.stderr[-800:])
    inc = plan_of(out)
    check(inc.get("incremental", {}).get("mode") == "incremental",
          "plan carries the incremental block")
    check(norm(inc) == full, "incremental plan is complete (== full plan)")
    st_path = os.path.join(out, "scan-state.json")
    check(os.path.isfile(st_path), "state pointer written")
    st = json.load(open(st_path, encoding="utf-8"))
    check(st.get("tool") == "media-convert" and isinstance(st.get("since_ns"), int),
          "state pointer shape", json.dumps(st)[:200])
    summary = open(os.path.join(out, "summary.txt"), encoding="utf-8").read()
    check("incremental" in summary, "summary reports incremental mode")
    check("reused" in r.stderr, "second run reuses journaled units", r.stderr[-500:])

    newp = os.path.join(lib, "takeout-new.mp4")
    vid(newp, seed=90)
    old = time.time() - 86400 * 30
    os.utime(newp, (old, old))  # Takeout: new file, month-old mtime
    r = scan(lib, out, cache, ("--incremental",))
    check(r.returncode == 0, "incremental picks up the new file", r.stderr[-800:])
    items = plan_of(out)["items"]
    check(len(items) == n_full + 1 and
          os.path.basename(newp) in [os.path.basename(i["src"]) for i in items],
          "new old-mtime file is planned (not skipped by the pointer)")
    grown = norm(plan_of(out))

    r = scan(lib, out, cache, ("--incremental", "--since", "7d"))
    check(r.returncode == 0, "incremental --since exits 0", r.stderr[-800:])
    check(plan_of(out).get("incremental", {}).get("since") is not None,
          "--since is recorded in the plan")
    check(norm(plan_of(out)) == grown, "--since reprocess keeps the complete plan")
    r = scan(lib, out, cache, ("--incremental", "--since", "bogus"))
    check(r.returncode != 0, "bad --since exits non-zero")

    print("test_incremental: %s" % ("ALL PASSED" if not FAILED else "%d FAILURES" % len(FAILED)))
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
