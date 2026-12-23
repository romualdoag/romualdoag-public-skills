#!/usr/bin/env python3
"""#646 SYSTEM-DIRS for media-repair.

Fail-before: the old repair scan had no SKIP_DIRS at all and diagnosed media
inside `#recycle`, `@Recycle`, `#snapshot` and `$RECYCLE.BIN`.
Run: python3 -I plugins/media-repair/tests/test_system_dirs.py
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
PLUGIN = os.path.dirname(HERE)
SCAN = os.path.join(PLUGIN, "skills", "media-repair", "scripts", "scan.py")
FF = ["ffmpeg", "-nostdin", "-hide_banner", "-v", "error", "-y"]
FAILED = []
SYSTEM_DIRS = ("#recycle", "@Recycle", "#snapshot", "@Recently-Snapshot",
               "$RECYCLE.BIN", "System Volume Information", "lost+found")


def check(cond, msg, detail=""):
    if cond:
        print("ok   %s" % msg)
    else:
        FAILED.append(msg)
        print("FAIL %s %s" % (msg, detail))


def sh(cmd):
    return subprocess.run(cmd, capture_output=True, text=True)


def jpg(path, color="red"):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    p = sh(FF + ["-f", "lavfi", "-i", "color=c=%s:s=64x48" % color,
                 "-frames:v", "1", path])
    assert p.returncode == 0, p.stderr


def has_system_part(path):
    low = {n.lower() for n in SYSTEM_DIRS}
    return any(part.lower() in low
               for part in str(path).replace("\\", "/").split("/"))


def diag_paths(out):
    paths = []
    with open(os.path.join(out, "diagnose.jsonl"), encoding="utf-8") as fh:
        for line in fh:
            if line.strip():
                paths.append(json.loads(line)["path"])
    return sorted(paths)


def main():
    tmp = os.path.realpath(tempfile.mkdtemp(prefix="repair-646-"))
    try:
        root = os.path.join(tmp, "lib")
        keep = os.path.join(root, "normal", "keep.jpg")
        jpg(keep, "red")
        for i, name in enumerate(SYSTEM_DIRS):
            jpg(os.path.join(root, name, "copy%d.jpg" % i), "blue")
        jpg(os.path.join(root, "nested", "#recycle", "nested.jpg"), "green")
        lookalike = os.path.join(root, "#recycle-old", "look.jpg")
        jpg(lookalike, "yellow")

        out = os.path.join(tmp, "out")
        r = sh([sys.executable, "-I", SCAN, root, "--out", out, "--min-age", "0",
                "--no-cache", "--jobs", "1", "--fast"])
        check(r.returncode == 0, "repair scan exits 0", r.stderr[-800:])
        got = diag_paths(out)
        check(os.path.abspath(keep) in got and os.path.abspath(lookalike) in got,
              "normal file and look-alike are diagnosed", str(got))
        check(not any(has_system_part(p) for p in got),
              "no system folder file diagnosed", str(got))
        with open(os.path.join(out, "stats.json"), encoding="utf-8") as fh:
            stats = json.load(fh)
        sd = stats.get("system_dirs") or {}
        check(sd.get("folders") == len(SYSTEM_DIRS) + 1
              and sd.get("files") == len(SYSTEM_DIRS) + 1,
              "stats report 8 skipped system folders / 8 media files", repr(sd))
        summary = open(os.path.join(out, "summary.txt"), encoding="utf-8").read()
        check("system folders skipped: 8 folder(s), 8 media file(s)" in summary,
              "summary reports skipped system counts", summary[-400:])
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    if FAILED:
        print("\n%d failure(s)" % len(FAILED))
        return 1
    print("\nall checks passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
