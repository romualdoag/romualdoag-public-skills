#!/usr/bin/env python3
"""#646 SYSTEM-DIRS for media-convert.

Fail-before: the old convert scan planned videos inside `#recycle`, `@Recycle`,
`#snapshot` and `$RECYCLE.BIN` folders.
Run: python3 -I plugins/media-convert/tests/test_system_dirs.py
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
PLUGIN = os.path.dirname(HERE)
SCAN = os.path.join(PLUGIN, "skills", "media-convert", "scripts", "scan.py")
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


def mp4(path):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    p = sh(FF + ["-f", "lavfi", "-i", "testsrc2=size=64x48:rate=5:duration=1",
                 "-c:v", "libx264", "-pix_fmt", "yuv420p", path])
    assert p.returncode == 0, p.stderr


def has_system_part(path):
    low = {n.lower() for n in SYSTEM_DIRS}
    return any(part.lower() in low
               for part in str(path).replace("\\", "/").split("/"))


def plan_srcs(plan):
    roots = plan.get("roots") or []
    out = set()
    for it in plan.get("items") or []:
        src = it.get("src") or ""
        root = roots[it.get("root", 0)] if it.get("root", 0) < len(roots) else ""
        out.add(os.path.abspath(os.path.join(root, src)))
    return out


def main():
    tmp = os.path.realpath(tempfile.mkdtemp(prefix="convert-646-"))
    try:
        root = os.path.join(tmp, "lib")
        keep = os.path.join(root, "normal", "keep.mp4")
        mp4(keep)
        for i, name in enumerate(SYSTEM_DIRS):
            mp4(os.path.join(root, name, "copy%d.mp4" % i))
        mp4(os.path.join(root, "nested", "#recycle", "nested.mp4"))
        lookalike = os.path.join(root, "#recycle-old", "look.mp4")
        mp4(lookalike)

        out = os.path.join(tmp, "out")
        r = sh([sys.executable, "-I", SCAN, root, "--out", out, "--min-age", "0",
                "--progress", "off", "--cache", ""])
        check(r.returncode == 0, "convert scan exits 0", r.stderr[-800:])
        with open(os.path.join(out, "plan.json"), encoding="utf-8") as fh:
            plan = json.load(fh)
        srcs = plan_srcs(plan)
        check(os.path.abspath(keep) in srcs and os.path.abspath(lookalike) in srcs,
              "normal video and look-alike are planned", str(sorted(srcs)))
        check(not any(has_system_part(p) for p in srcs),
              "no system folder video planned", str(sorted(srcs)))
        sd = plan.get("system_dirs") or {}
        check(sd.get("folders") == len(SYSTEM_DIRS) + 1
              and sd.get("files") == len(SYSTEM_DIRS) + 1,
              "plan reports 8 skipped system folders / 8 media files", repr(sd))
        summary = open(os.path.join(out, "summary.txt"), encoding="utf-8").read()
        check("system folders skipped: 8 folder(s), 8 media file(s)" in summary,
              "summary reports skipped system counts", summary[-400:])

        out_excl = os.path.join(tmp, "out-excl")
        r = sh([sys.executable, "-I", SCAN, root, "--out", out_excl,
                "--min-age", "0", "--progress", "off", "--cache", "",
                "--include-excluded"])
        check(r.returncode == 0, "--include-excluded scan exits 0", r.stderr[-800:])
        srcs_excl = plan_srcs(json.load(open(os.path.join(out_excl, "plan.json"),
                                             encoding="utf-8")))
        check(not any(has_system_part(p) for p in srcs_excl),
              "--include-excluded does not reopen system folders", str(sorted(srcs_excl)))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    if FAILED:
        print("\n%d failure(s)" % len(FAILED))
        return 1
    print("\nall checks passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
