#!/usr/bin/env python3
"""#646 SYSTEM-DIRS for media-sensitive.

Fail-before: the old sensitive walk analysed files inside `#recycle`,
`@Recycle`, `#snapshot` and `$RECYCLE.BIN` folders like library media.
Run: python3 -I plugins/media-sensitive/tests/test_system_dirs.py
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
PLUGIN = os.path.dirname(HERE)
SCAN = os.path.join(PLUGIN, "skills", "media-sensitive", "scripts", "scan.py")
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
    tmp = os.path.realpath(tempfile.mkdtemp(prefix="sensitive-646-"))
    try:
        root = os.path.join(tmp, "lib")
        keep = os.path.join(root, "normal", "keep.jpg")
        jpg(keep, "red")
        for i, name in enumerate(SYSTEM_DIRS):
            jpg(os.path.join(root, name, "copy%d.jpg" % i), "blue")
        jpg(os.path.join(root, "nested", "#recycle", "nested.jpg"), "green")
        lookalike = os.path.join(root, "#recycle-old", "look.jpg")
        jpg(lookalike, "yellow")
        cache = os.path.join(tmp, "cache.sqlite")
        mock = os.path.join(tmp, "mock.json")
        with open(mock, "w", encoding="utf-8") as fh:
            json.dump({"files": {}}, fh)

        out = os.path.join(tmp, "out")
        r = sh([sys.executable, "-I", SCAN, root, "--out", out, "--min-age", "0",
                "--cache", cache, "--mock", mock, "--progress", "off"])
        check(r.returncode == 0, "sensitive scan exits 0", r.stderr[-800:])
        with open(os.path.join(out, "plan.json"), encoding="utf-8") as fh:
            plan = json.load(fh)
        paths = {os.path.abspath(f["path"])
                 for u in plan.get("units") or []
                 for f in u.get("files") or [] if f.get("path")}
        check(os.path.abspath(keep) in paths and os.path.abspath(lookalike) in paths,
              "normal photo and look-alike are analysed", str(sorted(paths)))
        check(not any(has_system_part(p) for p in paths),
              "no system folder photo analysed", str(sorted(paths)))
        skipped = plan.get("skipped") or []
        sys_skips = [s for s in skipped
                     if s.get("reason") == "system/recycle/snapshot folder (never library media)"]
        check(len(sys_skips) == len(SYSTEM_DIRS) + 1,
              "plan reports 8 skipped system folders", repr(sys_skips))
        summary = open(os.path.join(out, "summary.txt"), encoding="utf-8").read()
        check("system/recycle/snapshot folder (never library media): 8" in summary,
              "summary counts skipped system folders", summary[-500:])
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    if FAILED:
        print("\n%d failure(s)" % len(FAILED))
        return 1
    print("\nall checks passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
