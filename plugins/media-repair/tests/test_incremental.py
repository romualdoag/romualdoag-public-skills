#!/usr/bin/env python3
"""Incremental scan (issue #205) for media-repair: fail-before tests.

Same contract as media-organize/test_incremental.py, on diagnose.jsonl +
stats.json: full default writes no scan-state.json; --incremental reuses
journaled lines (identical diagnose.jsonl), records the pointer, picks up a
new old-mtime file, reprocesses a modified file, honours --since, rejects a
bad --since. Synthetic files only, temp dirs, temp --cache.

Run: python3 -I plugins/media-repair/tests/test_incremental.py
"""
import json
import os
import subprocess
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPTS = os.path.join(ROOT, "skills", "media-repair", "scripts")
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


def png(path):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    r = sh(FF + ["-f", "lavfi", "-i", "color=blue:size=64x48", "-frames:v", "1", path])
    assert r.returncode == 0, r.stderr
    old = time.time() - 3600
    os.utime(path, (old, old))


def scan(lib, out, cache, extra=()):
    return sh([sys.executable, "-I", os.path.join(SCRIPTS, "scan.py"), lib,
               "--out", out, "--min-age", "0", "--jobs", "1",
               "--cache", cache] + list(extra))


def journal(out):
    with open(os.path.join(out, "diagnose.jsonl"), encoding="utf-8") as fh:
        return [json.loads(l) for l in fh.read().splitlines() if l.strip()]


def main():
    # realpath: mkdtemp may sit under a symlink (/var on macOS) or an 8.3
    # short name (Windows temp); the scans normalize roots the same way.
    tmp = os.path.realpath(tempfile.mkdtemp(prefix="repair-incr-"))
    lib = os.path.join(tmp, "lib")
    cache = os.path.join(tmp, "cache.sqlite3")
    png(os.path.join(lib, "a.png"))
    png(os.path.join(lib, "b.png"))

    out = os.path.join(tmp, "out")
    r = scan(lib, out, cache)
    check(r.returncode == 0, "full scan exits 0", (r.stderr + r.stdout)[-500:])
    check(not os.path.exists(os.path.join(out, "scan-state.json")),
          "full default writes no scan-state.json")
    full = journal(out)

    r = scan(lib, out, cache, ("--incremental",))
    check(r.returncode == 0, "incremental scan exits 0", (r.stderr + r.stdout)[-500:])
    check(journal(out) == full, "incremental journal is complete (== full journal)")
    st_path = os.path.join(out, "scan-state.json")
    check(os.path.isfile(st_path), "state pointer written")
    st = json.load(open(st_path, encoding="utf-8"))
    check(st.get("tool") == "media-repair" and isinstance(st.get("since_ns"), int),
          "state pointer shape", json.dumps(st)[:200])
    stats = json.load(open(os.path.join(out, "stats.json"), encoding="utf-8"))
    check(stats.get("incremental", {}).get("mode") == "incremental",
          "stats.json carries the incremental block")
    summary = open(os.path.join(out, "summary.txt"), encoding="utf-8").read()
    check("incremental" in summary, "summary reports incremental mode")
    check(stats.get("reused") == 2, "second run reuses both journaled lines",
          json.dumps({k: stats.get(k) for k in ("diagnosed", "reused")}))
    check(stats.get("diagnosed") == 0, "incremental re-diagnoses nothing unchanged")

    newp = os.path.join(lib, "takeout-new.png")
    png(newp)
    old = time.time() - 86400 * 30
    os.utime(newp, (old, old))  # Takeout: new file, month-old mtime
    r = scan(lib, out, cache, ("--incremental",))
    check(r.returncode == 0, "incremental picks up the new file", (r.stderr + r.stdout)[-500:])
    paths = [rec["path"] for rec in journal(out)]
    check(os.path.abspath(newp) in paths and len(paths) == 3,
          "new old-mtime file is diagnosed (not skipped by the pointer)")

    with open(os.path.join(lib, "a.png"), "ab") as fh:
        fh.write(b"\x00")
    r = scan(lib, out, cache, ("--incremental", "--since", "7d"))
    check(r.returncode == 0, "incremental --since exits 0", (r.stderr + r.stdout)[-500:])
    stats = json.load(open(os.path.join(out, "stats.json"), encoding="utf-8"))
    check(stats.get("incremental", {}).get("since") is not None, "--since is recorded")
    r = scan(lib, out, cache, ("--incremental", "--since", "bogus"))
    check(r.returncode != 0, "bad --since exits non-zero")

    print("test_incremental: %s" % ("ALL PASSED" if not FAILED else "%d FAILURES" % len(FAILED)))
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
