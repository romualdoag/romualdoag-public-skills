#!/usr/bin/env python3
"""X07 follow-ups to the X05 review (#86): medialib.tag() verified against REAL exiftool.

Two parts (Python 3.9+ standard library only, synthetic files only):

  A. fixture rows (no tools needed): a decoded/File dimension beats a stale EXIF
     one, a signed Composite GPS value beats the unsigned GPS one, bare CreateDate
     prefers Keys over QuickTime, Software resolves deterministically. These fail
     on the pre-X07 medialib because of BEHAVIOUR (checked with a sabotage run:
     the same assertions against `git show origin/main:shared/medialib.py`).

  B. real tools (ffmpeg + ffprobe + exiftool; the whole part is SKIPPED when any
     of them is missing): generates an MKV, an MP4 and a MOV plus JPEGs with and
     without EXIF size, reads them with ml.exiftool_json, and asserts that
     tag(..., kind='duration') matches ffprobe's format=duration (tolerance
     0.05 s, about one frame) and that tag() dimensions match the decoded size.
     Debian CI runs exiftool 13.25 (duration ONLY as Matroska text), ubuntu/macos
     run 13.6x (also numeric Info:Duration), so both versions are covered.

Run: python3 -I tests/test_medialib_real.py   (exit 0 = pass, or all skipped)
Called from tests/check_repo.py via run_all() -> [failure messages].
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "shared"))
import medialib as ml

DUR_TOL = 0.05  # seconds (~1 frame at 30 fps); review asked for <= 0.05 vs ffprobe

TOOLS = ("ffmpeg", "ffprobe", "exiftool")


def _have_tools():
    return [t for t in TOOLS if not shutil.which(t)]


def _check(fail, name, cond, detail=""):
    if not cond:
        fail("%s: %s" % (name, detail) if detail else name)


def fixture_checks(fail):
    """Part A: preferences that fail on the pre-X07 group order (behaviour)."""
    stale = {"IFD0:ImageWidth": 999, "IFD0:ImageHeight": 999,
             "File:ImageWidth": 640, "File:ImageHeight": 480}
    _check(fail, "X07 fixture: decoded File size beats stale EXIF size",
           ml.tag(stale, "ImageWidth", kind="num") == 640
           and ml.tag(stale, "ImageHeight", kind="num") == 480
           and ml.tag(stale, "ImageWidth") == 640,
           repr(ml.tag(stale, "ImageWidth")))
    vid = {"Track1:ImageWidth": 320, "Track1:ImageHeight": 240}
    _check(fail, "X07 fixture: video dimensions resolve via Track*",
           ml.tag(vid, "ImageWidth", kind="num") == 320
           and ml.tag(vid, "ImageHeight", kind="num") == 240,
           repr(ml.tag(vid, "ImageWidth")))
    south = {"GPS:GPSLatitude": 10, "GPS:GPSLatitudeRef": "S",
             "GPS:GPSLongitude": 20, "GPS:GPSLongitudeRef": "W",
             "Composite:GPSLatitude": -10, "Composite:GPSLongitude": -20}
    _check(fail, "X07 fixture: signed Composite GPS beats unsigned GPS",
           float(ml.tag(south, "GPSLatitude")) == -10
           and float(ml.tag(south, "GPSLongitude")) == -20,
           repr(ml.tag(south, "GPSLatitude")))
    north = {"GPS:GPSLatitude": 10, "GPS:GPSLatitudeRef": "N",
             "Composite:GPSLatitude": 10}
    _check(fail, "X07 fixture: northern hemisphere stays positive",
           float(ml.tag(north, "GPSLatitude")) == 10,
           repr(ml.tag(north, "GPSLatitude")))
    dates = {"QuickTime:CreateDate": "2020:01:01 00:00:00",
             "Keys:CreateDate": "2021:07:01 10:00:00+02:00"}
    _check(fail, "X07 fixture: bare CreateDate prefers Keys over QuickTime",
           ml.tag(dates, "CreateDate") == "2021:07:01 10:00:00+02:00"
           and ml.tag(dates, "CreateDate", kind="datetime")[0].isoformat(sep=" ")
           == "2021-07-01 10:00:00",
           repr(ml.tag(dates, "CreateDate")))
    soft = {"File:Software": "file-soft", "Keys:Software": "keys-soft",
            "IFD0:Software": "ifd0-soft"}
    _check(fail, "X07 fixture: Software resolves deterministically (IFD0 first)",
           ml.tag(soft, "Software") == "ifd0-soft",
           repr(ml.tag(soft, "Software")))


def _run(cmd, fail, name):
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=180)
    except (OSError, subprocess.TimeoutExpired) as e:
        fail("%s: could not run %s (%s)" % (name, cmd[0], e))
        return None
    if p.returncode != 0:
        fail("%s: %s exited %d: %s" % (name, cmd[0], p.returncode,
                                      (p.stderr or "")[-300:]))
        return None
    return p


def _make_clip(path, size, fail):
    w, h = size
    cmd = ["ffmpeg", "-y", "-v", "error",
           "-f", "lavfi", "-i", "testsrc=size=%dx%d:rate=30:duration=2" % (w, h),
           "-f", "lavfi", "-i", "sine=frequency=440:duration=2",
           "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac",
           "-shortest", path]
    return _run(cmd, fail, "X07 real: generate %s" % os.path.basename(path)) is not None


def _ffprobe_duration(path, fail):
    p = _run(["ffprobe", "-v", "error", "-show_entries", "format=duration",
              "-of", "csv=p=0", path], fail,
             "X07 real: ffprobe %s" % os.path.basename(path))
    if p is None:
        return None
    try:
        return float(p.stdout.strip())
    except ValueError:
        fail("X07 real: ffprobe duration unparsable for %s: %r"
             % (os.path.basename(path), p.stdout.strip()))
        return None


def real_checks(fail, tmp):
    """Part B: real ffmpeg/exiftool/ffprobe round-trip (skipped without tools)."""
    clips = {"clip.mkv": (320, 240), "clip.mp4": (320, 240), "clip.mov": (320, 240)}
    for name in clips:
        if not _make_clip(os.path.join(tmp, name), clips[name], fail):
            return
    still = os.path.join(tmp, "still.jpg")
    if _run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi",
             "-i", "testsrc=size=640x480:rate=1:duration=1",
             "-frames:v", "1", still], fail, "X07 real: generate still.jpg") is None:
        return
    stale = os.path.join(tmp, "stale.jpg")
    shutil.copyfile(still, stale)
    if _run(["exiftool", "-overwrite_original", "-IFD0:ImageWidth=999",
             "-IFD0:ImageHeight=999", stale], fail,
            "X07 real: write stale EXIF size") is None:
        return
    gps = os.path.join(tmp, "gps.jpg")
    shutil.copyfile(still, gps)
    if _run(["exiftool", "-overwrite_original", "-GPSLatitude=10",
             "-GPSLatitudeRef=S", "-GPSLongitude=20", "-GPSLongitudeRef=W", gps],
            fail, "X07 real: write GPS") is None:
        return
    rot = os.path.join(tmp, "rot.mp4")
    shutil.copyfile(os.path.join(tmp, "clip.mp4"), rot)
    if _run(["exiftool", "-overwrite_original", "-Rotation=90", rot], fail,
            "X07 real: write Rotation") is None:
        return

    paths = [os.path.join(tmp, n) for n in list(clips) + ["still.jpg", "stale.jpg",
                                                          "gps.jpg", "rot.mp4"]]
    try:
        rows = ml.exiftool_json(paths)
    except RuntimeError as e:
        fail("X07 real: exiftool_json failed (%s)" % e)
        return
    row = rows.get(os.path.abspath(paths[0]), {})
    if not row:
        fail("X07 real: exiftool returned no row (keys: %r)" % sorted(rows)[:3])
        return

    for name in clips:
        r = rows.get(os.path.abspath(os.path.join(tmp, name)), {})
        w, h = clips[name]
        dur = ml.tag(r, "Duration", kind="duration")
        probe = _ffprobe_duration(os.path.join(tmp, name), fail)
        raw_parsed = ml.parse_duration(ml.tag(r, "Duration"))
        _check(fail, "X07 real: %s duration matches ffprobe (exiftool %s)"
               % (name, r.get("ExifTool:ExifToolVersion", "?")),
               dur is not None and probe is not None and abs(dur - probe) <= DUR_TOL
               and raw_parsed == dur,
               "tag=%r parsed=%r ffprobe=%r" % (dur, raw_parsed, probe))
        _check(fail, "X07 real: %s dimensions match decoded size" % name,
               ml.tag(r, "ImageWidth", kind="num") == w
               and ml.tag(r, "ImageHeight", kind="num") == h,
               "got %r x %r" % (ml.tag(r, "ImageWidth"), ml.tag(r, "ImageHeight")))
    rs = rows.get(os.path.abspath(still), {})
    _check(fail, "X07 real: JPEG without EXIF size reads decoded size",
           ml.tag(rs, "ImageWidth", kind="num") == 640
           and ml.tag(rs, "ImageHeight", kind="num") == 480,
           "got %r x %r" % (ml.tag(rs, "ImageWidth"), ml.tag(rs, "ImageHeight")))
    rst = rows.get(os.path.abspath(stale), {})
    _check(fail, "X07 real: stale EXIF 999 loses to decoded size",
           ml.tag(rst, "ImageWidth") == 640
           and ml.tag(rst, "ImageWidth", kind="num") == 640
           and ml.tag(rst, "ImageHeight", kind="num") == 480,
           "got %r" % (ml.tag(rst, "ImageWidth"),))
    rg = rows.get(os.path.abspath(gps), {})
    try:
        lat, lon = float(ml.tag(rg, "GPSLatitude")), float(ml.tag(rg, "GPSLongitude"))
    except (TypeError, ValueError):
        lat, lon = None, None
    _check(fail, "X07 real: signed GPS (S/W negative) wins",
           lat == -10 and lon == -20, "got %r, %r" % (lat, lon))
    rr = rows.get(os.path.abspath(rot), {})
    _check(fail, "X07 real: Rotation 90 round-trips",
           ml.tag(rr, "Rotation", kind="num") == 90,
           "got %r" % (ml.tag(rr, "Rotation"),))


def run_all():
    """Return [failure messages] (empty = pass). Real-tool part skips cleanly."""
    failures = []
    fixture_checks(failures.append)
    missing = _have_tools()
    if missing:
        print("test_medialib_real: SKIP real exiftool checks (missing: %s)"
              % ", ".join(missing))
        return failures
    tmp = tempfile.mkdtemp(prefix="x07-medialib-")
    try:
        real_checks(failures.append, tmp)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    return failures


if __name__ == "__main__":
    bad = run_all()
    if bad:
        for m in bad:
            print("FAIL: " + m)
        print("test_medialib_real: %d failure(s)" % len(bad))
        sys.exit(1)
    print("test_medialib_real: all checks passed")
