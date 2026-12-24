#!/usr/bin/env python3
"""#646 SYSTEM-DIRS for media-organize.

Fail-before: the old organize walk scanned `#recycle`, `@Recycle`, `#snapshot`
and `$RECYCLE.BIN` folders as normal albums.
Run: python3 -I plugins/media-organize/tests/test_system_dirs.py
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
PLUGIN = os.path.dirname(HERE)
SCAN = os.path.join(PLUGIN, "skills", "media-organize", "scripts", "scan.py")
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


def main():
    tmp = os.path.realpath(tempfile.mkdtemp(prefix="organize-646-"))
    try:
        root = os.path.join(tmp, "lib")
        dest = os.path.join(tmp, "dest")
        os.makedirs(dest)
        keep = os.path.join(root, "normal", "keep.jpg")
        jpg(keep, "red")
        for i, name in enumerate(SYSTEM_DIRS):
            jpg(os.path.join(root, name, "copy%d.jpg" % i), "blue")
        jpg(os.path.join(root, "nested", "#recycle", "nested.jpg"), "green")
        lookalike = os.path.join(root, "#recycle-old", "look.jpg")
        jpg(lookalike, "yellow")

        out = os.path.join(tmp, "out")
        r = sh([sys.executable, "-I", SCAN, root, "--dest", dest, "--out", out,
                "--tz", "UTC", "--min-age", "0", "--cache", ""])
        check(r.returncode == 0, "organize scan exits 0", r.stderr[-800:])
        with open(os.path.join(out, "plan.json"), encoding="utf-8") as fh:
            plan = json.load(fh)
        seen = set()
        for g in plan.get("groups") or []:
            seen.add(g.get("main"))
            seen.update(g.get("members") or [])
            seen.update(g.get("takeout") or [])
            seen.update((g.get("takeouts") or {}).values())
        for op in plan.get("operations") or []:
            seen.add(op.get("src"))
        for it in plan.get("ignored") or []:
            seen.add(it.get("path"))
        check(os.path.abspath(keep) in seen and os.path.abspath(lookalike) in seen,
              "normal file and look-alike are planned", str(sorted(seen)))
        check(not any(has_system_part(p) for p in seen if p),
              "no system folder file planned", str(sorted(p for p in seen if p)))
        sd = plan.get("system_dirs") or {}
        check(sd.get("folders") == len(SYSTEM_DIRS) + 1
              and sd.get("files") == len(SYSTEM_DIRS) + 1,
              "plan reports 8 skipped system folders / 8 media files", repr(sd))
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
