#!/usr/bin/env python3
"""#577 TAKEOUT-TRASH-ALBUM: the Google Takeout trash folder is excluded by default.

Fail-before: the old scan walked `Takeout/Google Fotos/Lixeira` (and `Trash`)
like any album; it had no takeout_trash stats/summary and no
--include-takeout-trash flag. A user folder named `Lixeira` outside a Takeout
root must stay scanned.
Run: python3 -I plugins/media-repair/tests/test_takeout_trash.py
"""
import json
import os
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
PLUGIN = os.path.dirname(HERE)
SCAN = os.path.join(PLUGIN, "skills", "media-repair", "scripts", "scan.py")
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


def scan(root, out, extra=()):
    return sh([sys.executable, "-I", SCAN, root, "--out", out, "--min-age", "0",
               "--no-cache", "--jobs", "1", "--fast"] + list(extra))


def diag_paths(out):
    paths = []
    with open(os.path.join(out, "diagnose.jsonl"), encoding="utf-8") as fh:
        for line in fh:
            if line.strip():
                paths.append(json.loads(line)["path"])
    return sorted(paths)


def main():
    tmp = os.path.realpath(tempfile.mkdtemp(prefix="repair-577-"))
    try:
        root = os.path.join(tmp, "lib")
        keep = os.path.join(root, "Takeout", "Google Fotos", "Album", "keep.jpg")
        nested = os.path.join(root, "Takeout", "Google Fotos", "Album", "Nested",
                              "Lixeira", "nested.jpg")
        deleted = os.path.join(root, "Takeout", "Google Fotos", "Lixeira", "deleted.jpg")
        old = os.path.join(root, "Takeout", "Google Fotos", "Trash", "old.jpg")
        outside = os.path.join(root, "Lixeira", "outside.jpg")
        for p in (keep, nested, deleted, old, outside):
            jpg(p)

        out = os.path.join(tmp, "out")
        r = scan(root, out)
        check(r.returncode == 0, "default repair scan exits 0", r.stderr[-800:])
        got = diag_paths(out)
        check(os.path.abspath(keep) in got, "album file scanned")
        check(os.path.abspath(outside) in got,
              "Lixeira outside a Takeout root is still scanned", str(got))
        check(os.path.abspath(nested) in got,
              "nested Lixeira (not top level of Google Fotos) is still scanned", str(got))
        check(os.path.abspath(deleted) not in got and os.path.abspath(old) not in got,
              "Takeout trash folders not scanned by default", str(got))
        with open(os.path.join(out, "stats.json"), encoding="utf-8") as fh:
            stats = json.load(fh)
        tt = stats.get("takeout_trash") or {}
        check(tt.get("folders") == 2 and tt.get("files") == 2
              and tt.get("included") is False,
              "stats record 2 trash folders / 2 media files excluded", repr(tt))
        summary = open(os.path.join(out, "summary.txt"), encoding="utf-8").read()
        check("takeout trash: 2 folder(s), 2 media file(s) excluded" in summary,
              "summary mentions excluded trash count", summary[-500:])

        out_inc = os.path.join(tmp, "out-inc")
        r = scan(root, out_inc, ["--include-takeout-trash"])
        check(r.returncode == 0, "include repair scan exits 0", r.stderr[-800:])
        got_inc = diag_paths(out_inc)
        check(os.path.abspath(deleted) in got_inc and os.path.abspath(old) in got_inc,
              "--include-takeout-trash scans the trash folders", str(got_inc))
        with open(os.path.join(out_inc, "stats.json"), encoding="utf-8") as fh:
            tt_inc = json.load(fh).get("takeout_trash") or {}
        check(tt_inc.get("included") is True and tt_inc.get("files") == 2,
              "stats record included trash", repr(tt_inc))
        summary_inc = open(os.path.join(out_inc, "summary.txt"), encoding="utf-8").read()
        check("2 media file(s) included" in summary_inc,
              "summary mentions included trash", summary_inc[-500:])

        out_gf = os.path.join(tmp, "out-gf")
        r = scan(os.path.join(root, "Takeout", "Google Fotos"), out_gf)
        check(r.returncode == 0, "Google Fotos root scan exits 0", r.stderr[-800:])
        got_gf = diag_paths(out_gf)
        check(os.path.abspath(keep) in got_gf
              and os.path.abspath(deleted) not in got_gf
              and os.path.abspath(old) not in got_gf,
              "Google Fotos scan root excludes its top-level trash", str(got_gf))
    finally:
        import shutil
        shutil.rmtree(tmp, ignore_errors=True)
    if FAILED:
        print("\n%d failure(s)" % len(FAILED))
        return 1
    print("\nall checks passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
