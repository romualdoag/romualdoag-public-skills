#!/usr/bin/env python3
"""#577 TAKEOUT-TRASH-ALBUM for media-dedup (scan.py + social_scan.py).

Fail-before: the old dedup scan/social walk scanned `Takeout/Google Fotos/
Lixeira` and `Trash` like albums, had no takeout_trash report/flag, and with
--include-takeout-trash a trash copy could win keeper (reference/path tie).
A `Lixeira` folder outside a Takeout root must stay scanned.
Run: python3 -I plugins/media-dedup/tests/test_takeout_trash.py
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
PLUGIN = os.path.dirname(HERE)
SCRIPTS = os.path.join(PLUGIN, "skills", "media-dedup", "scripts")
SCAN = os.path.join(SCRIPTS, "scan.py")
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


def mp4(path):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    p = sh(FF + ["-f", "lavfi", "-i", "testsrc2=size=64x48:rate=5:duration=1",
                 "-c:v", "libx264", "-pix_fmt", "yuv420p", path])
    assert p.returncode == 0, p.stderr


def scan(root, out, cache, extra=()):
    return sh([sys.executable, "-I", SCAN, root, "--out", out, "--min-age", "0",
               "--jobs", "1", "--exact-only", "--no-thumbs", "--cache", cache]
              + list(extra))


def plan_of(out):
    with open(os.path.join(out, "plan.json"), encoding="utf-8") as fh:
        return json.load(fh)


def main():
    tmp = os.path.realpath(tempfile.mkdtemp(prefix="dedup-577-"))
    try:
        root = os.path.join(tmp, "lib")
        album = os.path.join(root, "Takeout", "Google Fotos", "ZAlbum", "photo.jpg")
        trash_photo = os.path.join(root, "Takeout", "Google Fotos", "Lixeira", "photo.jpg")
        deleted = os.path.join(root, "Takeout", "Google Fotos", "Lixeira", "deleted.jpg")
        old = os.path.join(root, "Takeout", "Google Fotos", "Trash", "old.jpg")
        outside = os.path.join(root, "Lixeira", "outside.jpg")
        nested = os.path.join(root, "Takeout", "Google Fotos", "Album", "Nested",
                              "Lixeira", "nested.jpg")
        for p, color in ((album, "red"), (deleted, "blue"), (old, "green"),
                         (outside, "yellow"), (nested, "white")):
            jpg(p, color)
        shutil.copyfile(album, trash_photo)
        mp4(os.path.join(root, "Takeout", "Google Fotos", "Album", "keep.mp4"))
        mp4(os.path.join(root, "Takeout", "Google Fotos", "Trash", "clip.mp4"))
        mp4(os.path.join(root, "Lixeira", "outside.mp4"))

        cache = os.path.join(tmp, "cache.sqlite")
        out = os.path.join(tmp, "out")
        r = scan(root, out, cache)
        check(r.returncode == 0, "default dedup scan exits 0", r.stderr[-800:])
        plan = plan_of(out)
        files = set(plan.get("files") or {})
        check(os.path.abspath(album) in files and os.path.abspath(outside) in files
              and os.path.abspath(nested) in files,
              "album, outside Lixeira and nested Lixeira scanned", str(sorted(files)))
        check(os.path.abspath(trash_photo) not in files
              and os.path.abspath(deleted) not in files
              and os.path.abspath(old) not in files,
              "Takeout trash folders not scanned by default", str(sorted(files)))
        tt = plan.get("takeout_trash") or {}
        check(tt.get("folders") == 2 and tt.get("files") == 4
              and tt.get("included") is False,
              "plan records 2 trash folders / 4 media files excluded", repr(tt))
        summary = open(os.path.join(out, "summary.txt"), encoding="utf-8").read()
        check("takeout trash: 2 folder(s), 4 media file(s) excluded" in summary,
              "summary mentions excluded trash count", summary[-500:])

        out_inc = os.path.join(tmp, "out-inc")
        r = scan(root, out_inc, cache, [
            "--include-takeout-trash", "--reference",
            os.path.join(root, "Takeout", "Google Fotos", "Lixeira")])
        check(r.returncode == 0, "include dedup scan exits 0", r.stderr[-800:])
        plan_inc = plan_of(out_inc)
        tt_inc = plan_inc.get("takeout_trash") or {}
        check(tt_inc.get("included") is True and tt_inc.get("files") == 4,
              "include plan records the trash folders", repr(tt_inc))
        groups = plan_inc.get("groups") or []
        photo_group = None
        for g in groups:
            paths = [m.get("path") for m in g.get("members") or []]
            if os.path.abspath(album) in paths and os.path.abspath(trash_photo) in paths:
                photo_group = g
                break
        check(photo_group is not None,
              "with include, the album and trash copies form a group", repr(groups)[:400])
        if photo_group is not None:
            check(os.path.abspath(photo_group.get("keeper", "")) == os.path.abspath(album),
                  "keeper is the copy outside the Takeout trash (even if trash is a reference)",
                  repr(photo_group.get("keeper")))

        sys.path.insert(0, SCRIPTS)
        import social_scan as ss
        got_default = [p for p, why in ss.walk_videos([root], None, 0)
                       if p.lower().endswith(".mp4")]
        check(os.path.abspath(os.path.join(root, "Takeout", "Google Fotos", "Trash",
                                           "clip.mp4")) not in got_default,
              "social_scan walk skips Takeout trash by default", str(got_default))
        check(os.path.abspath(os.path.join(root, "Lixeira", "outside.mp4")) in got_default,
              "social_scan walk keeps Lixeira outside a Takeout root", str(got_default))
        got_inc = [p for p, why in ss.walk_videos([root], None, 0,
                                                  include_takeout_trash=True)
                   if p.lower().endswith(".mp4")]
        check(os.path.abspath(os.path.join(root, "Takeout", "Google Fotos", "Trash",
                                           "clip.mp4")) in got_inc,
              "social_scan walk includes Takeout trash with the flag", str(got_inc))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    if FAILED:
        print("\n%d failure(s)" % len(FAILED))
        return 1
    print("\nall checks passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
