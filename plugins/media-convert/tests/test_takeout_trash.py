#!/usr/bin/env python3
"""#577 TAKEOUT-TRASH-ALBUM for media-convert.

Fail-before: the old convert scan planned videos in `Takeout/Google Fotos/
Lixeira` and `Trash` and had no takeout_trash report/flag.
Run: python3 -I plugins/media-convert/tests/test_takeout_trash.py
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


def scan(root, out, extra=()):
    return sh([sys.executable, "-I", SCAN, root, "--out", out, "--min-age", "0",
               "--progress", "off", "--cache", ""] + list(extra))


def plan_of(out):
    with open(os.path.join(out, "plan.json"), encoding="utf-8") as fh:
        return json.load(fh)


def plan_srcs(plan):
    roots = plan.get("roots") or []
    out = set()
    for it in plan.get("items") or []:
        src = it.get("src") or ""
        root = roots[it.get("root", 0)] if it.get("root", 0) < len(roots) else ""
        out.add(os.path.abspath(os.path.join(root, src)))
    return out


def main():
    tmp = os.path.realpath(tempfile.mkdtemp(prefix="convert-577-"))
    try:
        root = os.path.join(tmp, "lib")
        keep = os.path.join(root, "Takeout", "Google Fotos", "Album", "keep.mp4")
        nested = os.path.join(root, "Takeout", "Google Fotos", "Album", "Nested",
                              "Lixeira", "nested.mp4")
        deleted = os.path.join(root, "Takeout", "Google Fotos", "Lixeira", "deleted.mp4")
        old = os.path.join(root, "Takeout", "Google Fotos", "Trash", "old.mp4")
        outside = os.path.join(root, "Lixeira", "outside.mp4")
        for p in (keep, nested, deleted, old, outside):
            mp4(p)

        out = os.path.join(tmp, "out")
        r = scan(root, out)
        check(r.returncode == 0, "default convert scan exits 0", r.stderr[-800:])
        plan = plan_of(out)
        srcs = plan_srcs(plan)
        check(os.path.abspath(keep) in srcs and os.path.abspath(outside) in srcs
              and os.path.abspath(nested) in srcs,
              "album, outside Lixeira and nested Lixeira planned", str(sorted(srcs)))
        check(os.path.abspath(deleted) not in srcs and os.path.abspath(old) not in srcs,
              "Takeout trash folders not planned by default", str(sorted(srcs)))
        tt = plan.get("takeout_trash") or {}
        check(tt.get("folders") == 2 and tt.get("files") == 2
              and tt.get("included") is False,
              "plan records 2 trash folders / 2 media files excluded", repr(tt))
        summary = open(os.path.join(out, "summary.txt"), encoding="utf-8").read()
        check("takeout trash: 2 folder(s), 2 media file(s) excluded" in summary,
              "summary mentions excluded trash count", summary[-500:])

        out_excl = os.path.join(tmp, "out-excl")
        r = scan(root, out_excl, ["--include-excluded"])
        check(r.returncode == 0, "--include-excluded scan exits 0", r.stderr[-800:])
        srcs_excl = plan_srcs(plan_of(out_excl))
        check(os.path.abspath(deleted) not in srcs_excl
              and os.path.abspath(old) not in srcs_excl,
              "--include-excluded does not reopen the Takeout trash", str(sorted(srcs_excl)))

        out_inc = os.path.join(tmp, "out-inc")
        r = scan(root, out_inc, ["--include-takeout-trash"])
        check(r.returncode == 0, "include convert scan exits 0", r.stderr[-800:])
        plan_inc = plan_of(out_inc)
        srcs_inc = plan_srcs(plan_inc)
        check(os.path.abspath(deleted) in srcs_inc and os.path.abspath(old) in srcs_inc,
              "--include-takeout-trash plans the trash folders", str(sorted(srcs_inc)))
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
