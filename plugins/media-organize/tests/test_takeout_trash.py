#!/usr/bin/env python3
"""#577 TAKEOUT-TRASH-ALBUM for media-organize.

Fail-before: the old organize scan planned `Takeout/Google Fotos/Lixeira` and
`Trash` files like albums and had no takeout_trash report/flag.
Run: python3 -I plugins/media-organize/tests/test_takeout_trash.py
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


def scan(root, dest, out, extra=()):
    return sh([sys.executable, "-I", SCAN, root, "--dest", dest, "--out", out,
               "--tz", "UTC", "--min-age", "0", "--cache", ""] + list(extra))


def plan_of(out):
    with open(os.path.join(out, "plan.json"), encoding="utf-8") as fh:
        return json.load(fh)


def main():
    tmp = os.path.realpath(tempfile.mkdtemp(prefix="organize-577-"))
    try:
        root = os.path.join(tmp, "lib")
        dest = os.path.join(tmp, "dest")
        os.makedirs(dest)
        keep = os.path.join(root, "Takeout", "Google Fotos", "Album", "keep.jpg")
        nested = os.path.join(root, "Takeout", "Google Fotos", "Album", "Nested",
                              "Lixeira", "nested.jpg")
        deleted = os.path.join(root, "Takeout", "Google Fotos", "Lixeira", "deleted.jpg")
        old = os.path.join(root, "Takeout", "Google Fotos", "Trash", "old.jpg")
        outside = os.path.join(root, "Lixeira", "outside.jpg")
        for p, color in ((keep, "red"), (nested, "white"), (deleted, "blue"),
                         (old, "green"), (outside, "yellow")):
            jpg(p, color)

        out = os.path.join(tmp, "out")
        r = scan(root, dest, out)
        check(r.returncode == 0, "default organize scan exits 0", r.stderr[-800:])
        plan = plan_of(out)
        mains = {g.get("main") for g in plan.get("groups") or []}
        check(os.path.abspath(keep) in mains and os.path.abspath(outside) in mains
              and os.path.abspath(nested) in mains,
              "album, outside Lixeira and nested Lixeira planned", str(sorted(mains)))
        check(os.path.abspath(deleted) not in mains and os.path.abspath(old) not in mains,
              "Takeout trash folders not planned by default", str(sorted(mains)))
        tt = plan.get("takeout_trash") or {}
        check(tt.get("folders") == 2 and tt.get("files") == 2
              and tt.get("included") is False,
              "plan records 2 trash folders / 2 media files excluded", repr(tt))
        summary = open(os.path.join(out, "summary.txt"), encoding="utf-8").read()
        check("takeout trash: 2 folder(s), 2 media file(s) excluded" in summary,
              "summary mentions excluded trash count", summary[-500:])

        out_inc = os.path.join(tmp, "out-inc")
        r = scan(root, dest, out_inc, ["--include-takeout-trash"])
        check(r.returncode == 0, "include organize scan exits 0", r.stderr[-800:])
        plan_inc = plan_of(out_inc)
        mains_inc = {g.get("main") for g in plan_inc.get("groups") or []}
        check(os.path.abspath(deleted) in mains_inc and os.path.abspath(old) in mains_inc,
              "--include-takeout-trash plans the trash folders", str(sorted(mains_inc)))
        tt_inc = plan_inc.get("takeout_trash") or {}
        check(tt_inc.get("included") is True and tt_inc.get("files") == 2,
              "include plan records included trash", repr(tt_inc))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    if FAILED:
        print("\n%d failure(s)" % len(FAILED))
        return 1
    print("\nall checks passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
