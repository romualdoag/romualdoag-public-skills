#!/usr/bin/env python3
"""Incremental scan (issue #205) for media-dedup: fail-before tests.

Same contract as the other incremental tests, on plan.json + summary:
full default writes no scan-state.json; --incremental reuses journaled
fingerprints (identical plan modulo `created` and the `incremental` scan
option), records the pointer, picks up a new old-mtime file, honours --since,
rejects a bad --since. Synthetic files only (tiny ffmpeg stills), temp dirs,
temp --cache, --no-thumbs.

Run: python3 -I plugins/media-dedup/tests/test_incremental.py
"""
import json
import os
import subprocess
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPTS = os.path.join(ROOT, "skills", "media-dedup", "scripts")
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


def img(path, color="red"):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    r = sh(FF + ["-f", "lavfi", "-i", "color=%s:size=128x96" % color,
                 "-frames:v", "1", path])
    assert r.returncode == 0, r.stderr
    old = time.time() - 3600
    os.utime(path, (old, old))


def scan(lib, out, cache, extra=()):
    return sh([sys.executable, "-I", os.path.join(SCRIPTS, "scan.py"), lib,
               "--out", out, "--min-age", "0", "--workers", "1",
               "--no-thumbs", "--cache", cache] + list(extra))


def plan_of(out):
    with open(os.path.join(out, "plan.json"), encoding="utf-8") as fh:
        return json.load(fh)


def norm(plan):
    plan = dict(plan)
    plan.pop("created", None)
    opts = dict(plan.get("scan_options", {}))
    opts.pop("incremental", None)
    plan["scan_options"] = opts
    return plan


def main():
    # realpath: mkdtemp may sit under a symlink (/var on macOS) or an 8.3
    # short name (Windows temp); the scans normalize roots the same way.
    tmp = os.path.realpath(tempfile.mkdtemp(prefix="dedup-incr-"))
    lib = os.path.join(tmp, "lib")
    cache = os.path.join(tmp, "cache.sqlite3")
    img(os.path.join(lib, "a.jpg"), "red")
    img(os.path.join(lib, "b.jpg"), "blue")

    out = os.path.join(tmp, "out")
    r = scan(lib, out, cache)
    check(r.returncode == 0, "full scan exits 0", r.stderr[-800:])
    check(not os.path.exists(os.path.join(out, "scan-state.json")),
          "full default writes no scan-state.json")
    full = norm(plan_of(out))
    n_full = len(plan_of(out)["files"])

    r = scan(lib, out, cache, ("--incremental",))
    check(r.returncode == 0, "incremental scan exits 0", r.stderr[-800:])
    inc = plan_of(out)
    check(inc.get("scan_options", {}).get("incremental", {}).get("mode") == "incremental",
          "scan_options carry the incremental block")
    check(norm(inc) == full, "incremental plan is complete (== full plan)")
    st_path = os.path.join(out, "scan-state.json")
    check(os.path.isfile(st_path), "state pointer written")
    st = json.load(open(st_path, encoding="utf-8"))
    check(st.get("tool") == "media-dedup" and isinstance(st.get("since_ns"), int),
          "state pointer shape", json.dumps(st)[:200])
    summary = open(os.path.join(out, "summary.txt"), encoding="utf-8").read()
    check("incremental" in summary, "summary reports incremental mode")

    newp = os.path.join(lib, "takeout-new.jpg")
    img(newp, "green")
    old = time.time() - 86400 * 30
    os.utime(newp, (old, old))  # Takeout: new file, month-old mtime
    r = scan(lib, out, cache, ("--incremental",))
    check(r.returncode == 0, "incremental picks up the new file", r.stderr[-800:])
    files = plan_of(out)["files"]
    check(len(files) == n_full + 1 and os.path.abspath(newp) in files,
          "new old-mtime file is scanned (not skipped by the pointer)")

    r = scan(lib, out, cache, ("--incremental", "--since", "7d"))
    check(r.returncode == 0, "incremental --since exits 0", r.stderr[-800:])
    check(plan_of(out).get("scan_options", {}).get("incremental", {}).get("since") is not None,
          "--since is recorded in scan_options")
    r = scan(lib, out, cache, ("--incremental", "--since", "bogus"))
    check(r.returncode != 0, "bad --since exits non-zero")

    print("test_incremental: %s" % ("ALL PASSED" if not FAILED else "%d FAILURES" % len(FAILED)))
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
