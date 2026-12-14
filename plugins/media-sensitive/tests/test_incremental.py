#!/usr/bin/env python3
"""Incremental scan (issue #205) for media-sensitive: fail-before tests.

Same contract as the other incremental tests, on plan.json + summary, with
the --mock classifier (no models, no numpy): full default writes no
scan-state.json; --incremental reuses journaled units (identical plan modulo
`incremental`), records the pointer, picks up a new old-mtime file, honours
--since, rejects a bad --since. Synthetic files only, temp dirs, temp --cache.

Run: python3 -I plugins/media-sensitive/tests/test_incremental.py
"""
import json
import os
import subprocess
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPTS = os.path.join(ROOT, "skills", "media-sensitive", "scripts")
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


def img(path):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    r = sh(FF + ["-f", "lavfi", "-i", "testsrc2=size=160x120", "-frames:v", "1", path])
    assert r.returncode == 0, r.stderr
    old = time.time() - 3600
    os.utime(path, (old, old))


def scan(lib, out, cache, mock, extra=()):
    return sh([sys.executable, "-I", os.path.join(SCRIPTS, "scan.py"), lib,
               "--out", out, "--min-age", "0",
               "--cache", cache, "--mock", mock, "--progress", "off"] + list(extra))


def plan_of(out):
    with open(os.path.join(out, "plan.json"), encoding="utf-8") as fh:
        return json.load(fh)


def norm(plan):
    plan = dict(plan)
    plan.pop("incremental", None)
    return plan


def main():
    # realpath: mkdtemp may sit under a symlink (/var on macOS) or an 8.3
    # short name (Windows temp); the scans normalize roots the same way.
    tmp = os.path.realpath(tempfile.mkdtemp(prefix="sensitive-incr-"))
    lib = os.path.join(tmp, "lib")
    cache = os.path.join(tmp, "cache.sqlite3")
    img(os.path.join(lib, "a.jpg"))
    img(os.path.join(lib, "b.jpg"))
    mock = os.path.join(tmp, "mock.json")
    with open(mock, "w", encoding="utf-8") as fh:
        json.dump({"files": {"a.jpg": {"det_core": 0.02, "second": 0.05},
                             "b.jpg": {"det_core": 0.02, "second": 0.05}}}, fh)

    out = os.path.join(tmp, "out")
    r = scan(lib, out, cache, mock)
    check(r.returncode == 0, "full scan exits 0", r.stderr[-800:])
    check(not os.path.exists(os.path.join(out, "scan-state.json")),
          "full default writes no scan-state.json")
    full = norm(plan_of(out))
    n_full = len(plan_of(out)["units"])

    r = scan(lib, out, cache, mock, ("--incremental",))
    check(r.returncode == 0, "incremental scan exits 0", r.stderr[-800:])
    inc = plan_of(out)
    check(inc.get("incremental", {}).get("mode") == "incremental",
          "plan carries the incremental block")
    check(norm(inc) == full, "incremental plan is complete (== full plan)")
    st_path = os.path.join(out, "scan-state.json")
    check(os.path.isfile(st_path), "state pointer written")
    st = json.load(open(st_path, encoding="utf-8"))
    check(st.get("tool") == "media-sensitive" and isinstance(st.get("since_ns"), int),
          "state pointer shape", json.dumps(st)[:200])
    check("reusing" in r.stderr, "second run reuses journaled units", r.stderr[-500:])

    newp = os.path.join(lib, "takeout-new.jpg")
    img(newp)
    old = time.time() - 86400 * 30
    os.utime(newp, (old, old))  # Takeout: new file, month-old mtime
    with open(mock, "w", encoding="utf-8") as fh:
        json.dump({"files": {"a.jpg": {"det_core": 0.02, "second": 0.05},
                             "b.jpg": {"det_core": 0.02, "second": 0.05},
                             "takeout-new.jpg": {"det_core": 0.02, "second": 0.05}}}, fh)
    r = scan(lib, out, cache, mock, ("--incremental",))
    check(r.returncode == 0, "incremental picks up the new file", r.stderr[-800:])
    units = plan_of(out)["units"]
    mains = [u["files"][0]["path"] for u in units]
    check(len(units) == n_full + 1 and os.path.abspath(newp) in mains,
          "new old-mtime file is scanned (not skipped by the pointer)")

    r = scan(lib, out, cache, mock, ("--incremental", "--since", "7d"))
    check(r.returncode == 0, "incremental --since exits 0", r.stderr[-800:])
    check(plan_of(out).get("incremental", {}).get("since") is not None,
          "--since is recorded in the plan")
    r = scan(lib, out, cache, mock, ("--incremental", "--since", "bogus"))
    check(r.returncode != 0, "bad --since exits non-zero")

    print("test_incremental: %s" % ("ALL PASSED" if not FAILED else "%d FAILURES" % len(FAILED)))
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
