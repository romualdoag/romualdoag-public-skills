#!/usr/bin/env python3
"""X07 follow-ups to the X05 review (#86): medialib.tag() verified against REAL exiftool.

Two parts (Python 3.9+ standard library only, synthetic files only):

  A. fixture rows (no tools needed): a decoded/File dimension beats a stale
     EXIF/ExifIFD/IFD0/PNG one, a signed Composite GPS value beats the unsigned
     GPS one (float and kind='num'; bare GPS used when Composite is absent),
     bare CreateDate prefers Keys over QuickTime over ItemList over ExifIFD
     over EXIF, Software prefers EXIF over ExifIFD over IFD0 over QuickTime
     over Keys over File, Duration prefers Info over Matroska over QuickTime
     over Track*, Matroska dimensions and GPS zero resolve. These fail on the
     pre-X07 medialib because of BEHAVIOUR (checked with a sabotage run: the
     same assertions against `git show origin/main:shared/medialib.py`).

  B. real tools (ffmpeg + ffprobe + exiftool; the whole part is SKIPPED when any
     of them is missing): generates an MKV, an MP4 and a MOV (builtin mpeg4
     encoder, so LGPL-only ffmpeg builds without libx264 work too) plus JPEGs
     without EXIF size, reads them with ml.exiftool_json, and asserts that
     tag(..., kind='duration') matches ffprobe's format=duration (tolerance
     0.05 s, about one frame) and that tag() dimensions match the decoded size.
     Debian CI runs exiftool 13.25 (duration ONLY as Matroska text), ubuntu/macos
     run 13.6x (also numeric Info:Duration), so both versions are covered.
     Also round-trips CreateDate (JPEG EXIF + MP4 QuickTime, kind='datetime'),
     Software, N/E + zero GPS (float and kind='num'), and dimensions on the
     rotated MP4. sec_core_01_checks() runs the SEC-CORE-01 (#390) regression:
     a newline filename plus a companion JPEG whose Artist must stay ORIGINAL,
     and a relative leading-dash name; both fail on the old `-@` argfile code.

Run: python3 -I tests/test_medialib_real.py   (exit 0 = pass, or all skipped)
Called from tests/check_repo.py via run_all() -> [failure messages].
"""
import contextlib
import datetime as dt
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "shared"))
import medialib as ml

DUR_TOL = 0.05  # seconds (~1 frame at 30 fps); review asked for <= 0.05 vs ffprobe

TOOLS = ("ffmpeg", "ffprobe", "exiftool")


def _missing_tools():
    return [t for t in TOOLS if not shutil.which(t)]


def _check(fail, name, cond, detail=""):
    if not cond:
        fail("%s: %s" % (name, detail) if detail else name)


def _row(rows, path):
    return rows.get(os.path.abspath(path)) or rows.get(os.path.realpath(path), {})


def fixture_checks(fail):
    """Part A: preferences that fail on the pre-X07 group order (behaviour)."""
    for _grp in ("IFD0", "ExifIFD", "EXIF", "PNG"):
        _stale = {_grp + ":ImageWidth": 999, _grp + ":ImageHeight": 999,
                  "File:ImageWidth": 640, "File:ImageHeight": 480}
        _check(fail, "X07 fixture: decoded File size beats stale %s size" % _grp,
               ml.tag(_stale, "ImageWidth", kind="num") == 640
               and ml.tag(_stale, "ImageHeight", kind="num") == 480
               and ml.tag(_stale, "ImageWidth") == 640,
               repr(ml.tag(_stale, "ImageWidth")))
    vid = {"Track1:ImageWidth": 320, "Track1:ImageHeight": 240}
    _check(fail, "X07 fixture: video dimensions resolve via Track*",
           ml.tag(vid, "ImageWidth", kind="num") == 320
           and ml.tag(vid, "ImageHeight", kind="num") == 240,
           repr(ml.tag(vid, "ImageWidth")))
    mkv = {"Matroska:ImageWidth": 320, "Matroska:ImageHeight": 240}
    _check(fail, "X07 fixture: Matroska dimensions resolve deterministically",
           ml.tag(mkv, "ImageWidth", kind="num") == 320
           and ml.tag(mkv, "ImageHeight", kind="num") == 240,
           repr(ml.tag(mkv, "ImageWidth")))
    dur = {"Track1:Duration": 1, "QuickTime:Duration": 2,
           "Matroska:Duration": "00:00:03.021000000", "Info:Duration": 4}
    _check(fail, "X07 fixture: Duration prefers Info over Matroska over QuickTime over Track*",
           ml.tag(dur, "Duration", kind="duration") == 4,
           repr(ml.tag(dur, "Duration")))
    _check(fail, "X07 fixture: Duration prefers Matroska over QuickTime",
           ml.tag({"QuickTime:Duration": 2,
                   "Matroska:Duration": "00:00:03.021000000"},
                  "Duration", kind="duration") is not None
           and abs(ml.tag({"QuickTime:Duration": 2,
                           "Matroska:Duration": "00:00:03.021000000"},
                          "Duration", kind="duration") - 3.021) < 0.001,
           repr(ml.tag({"QuickTime:Duration": 2,
                        "Matroska:Duration": "00:00:03.021000000"}, "Duration")))
    _check(fail, "X07 fixture: Duration prefers QuickTime over Track*",
           ml.tag({"Track1:Duration": 1, "QuickTime:Duration": 2},
                  "Duration", kind="duration") == 2
           and ml.tag({"Track2:Duration": 1, "QuickTime:Duration": 2},
                      "Duration", kind="duration") == 2,
           repr(ml.tag({"Track1:Duration": 1,
                        "QuickTime:Duration": 2}, "Duration")))
    old = {"Matroska:Duration": "00:00:08.021000000"}
    parsed = ml.tag(old, "Duration", kind="duration")
    _check(fail, "X07 fixture: 13.25 text-only Matroska duration parses",
           parsed is not None and abs(parsed - 8.021) < 0.001,
           repr(ml.tag(old, "Duration")))
    south = {"GPS:GPSLatitude": 10, "GPS:GPSLatitudeRef": "S",
             "GPS:GPSLongitude": 20, "GPS:GPSLongitudeRef": "W",
             "Composite:GPSLatitude": -10, "Composite:GPSLongitude": -20}
    _check(fail, "X07 fixture: signed Composite GPS beats unsigned GPS",
           float(ml.tag(south, "GPSLatitude")) == -10
           and float(ml.tag(south, "GPSLongitude")) == -20
           and ml.tag(south, "GPSLatitude", kind="num") == -10
           and ml.tag(south, "GPSLongitude", kind="num") == -20,
           repr(ml.tag(south, "GPSLatitude")))
    north = {"GPS:GPSLatitude": 10, "GPS:GPSLatitudeRef": "N",
             "Composite:GPSLatitude": 10}
    _check(fail, "X07 fixture: northern hemisphere stays positive",
           float(ml.tag(north, "GPSLatitude")) == 10,
           repr(ml.tag(north, "GPSLatitude")))
    zero = {"GPS:GPSLatitude": 0, "Composite:GPSLatitude": 0,
            "GPS:GPSLongitude": 0, "Composite:GPSLongitude": 0}
    _check(fail, "X07 fixture: equator/prime-meridian zero survives",
           ml.tag(zero, "GPSLatitude", kind="num") == 0
           and ml.tag(zero, "GPSLongitude", kind="num") == 0,
           repr(ml.tag(zero, "GPSLatitude")))
    _check(fail, "X07 fixture: GPS value used when Composite is absent",
           ml.tag({"GPS:GPSLatitude": 10, "GPS:GPSLatitudeRef": "S"},
                  "GPSLatitude") == 10
           and ml.tag({"GPS:GPSLatitude": 10, "GPS:GPSLatitudeRef": "S"},
                      "GPSLatitude", kind="num") == 10
           and ml.tag({"GPS:GPSLongitude": 20, "GPS:GPSLongitudeRef": "W"},
                      "GPSLongitude", kind="num") == 20,
           repr(ml.tag({"GPS:GPSLatitude": 10}, "GPSLatitude")))
    dates = {"QuickTime:CreateDate": "2020:01:01 00:00:00",
             "Keys:CreateDate": "2021:07:01 10:00:00+02:00"}
    _check(fail, "X07 fixture: bare CreateDate prefers Keys over QuickTime",
           ml.tag(dates, "CreateDate") == "2021:07:01 10:00:00+02:00"
           and ml.tag(dates, "CreateDate", kind="datetime")[0].isoformat(sep=" ")
           == "2021-07-01 10:00:00",
           repr(ml.tag(dates, "CreateDate")))
    _check(fail, "X07 fixture: CreateDate prefers QuickTime over ItemList over ExifIFD over EXIF",
           ml.tag({"QuickTime:CreateDate": "2020:01:01 00:00:00",
                   "ItemList:CreateDate": "2021:06:01 00:00:00"},
                  "CreateDate") == "2020:01:01 00:00:00"
           and ml.tag({"ItemList:CreateDate": "2021:06:01 00:00:00",
                       "ExifIFD:CreateDate": "2021:01:01 00:00:00"},
                      "CreateDate") == "2021:06:01 00:00:00"
           and ml.tag({"ExifIFD:CreateDate": "2021:01:01 00:00:00",
                       "EXIF:CreateDate": "2020:06:01 00:00:00"},
                      "CreateDate") == "2021:01:01 00:00:00",
           repr(ml.tag({"ItemList:CreateDate": "2021:06:01 00:00:00",
                        "ExifIFD:CreateDate": "2021:01:01 00:00:00"}, "CreateDate")))
    soft = {"File:Software": "file-soft", "Keys:Software": "keys-soft",
            "IFD0:Software": "ifd0-soft"}
    _check(fail, "X07 fixture: Software resolves deterministically (IFD0 first)",
           ml.tag(soft, "Software") == "ifd0-soft",
           repr(ml.tag(soft, "Software")))
    _check(fail, "X07 fixture: Software prefers EXIF over ExifIFD over IFD0",
           ml.tag({"EXIF:Software": "exif-soft",
                   "ExifIFD:Software": "exififd-soft",
                   "IFD0:Software": "ifd0-soft"}, "Software") == "exif-soft"
           and ml.tag({"ExifIFD:Software": "exififd-soft",
                       "IFD0:Software": "ifd0-soft"},
                      "Software") == "exififd-soft",
           repr(ml.tag({"EXIF:Software": "exif-soft",
                        "ExifIFD:Software": "exififd-soft"}, "Software")))
    _check(fail, "X07 fixture: Software prefers QuickTime over Keys over File",
           ml.tag({"QuickTime:Software": "qt-soft",
                   "Keys:Software": "keys-soft",
                   "File:Software": "file-soft"}, "Software") == "qt-soft"
           and ml.tag({"Keys:Software": "keys-soft",
                       "File:Software": "file-soft"},
                      "Software") == "keys-soft",
           repr(ml.tag({"Keys:Software": "keys-soft",
                        "File:Software": "file-soft"}, "Software")))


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
           "-c:v", "mpeg4", "-pix_fmt", "yuv420p", "-c:a", "aac",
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
    still_png = os.path.join(tmp, "still.png")
    if _run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi",
             "-i", "testsrc=size=640x480:rate=1:duration=1",
             "-frames:v", "1", still_png], fail, "X07 real: generate still.png") is None:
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
    gpsne = os.path.join(tmp, "gpsNE.jpg")
    shutil.copyfile(still, gpsne)
    if _run(["exiftool", "-overwrite_original", "-GPSLatitude=10",
             "-GPSLatitudeRef=N", "-GPSLongitude=20", "-GPSLongitudeRef=E", gpsne],
            fail, "X07 real: write GPS N/E") is None:
        return
    gps0 = os.path.join(tmp, "gps0.jpg")
    shutil.copyfile(still, gps0)
    if _run(["exiftool", "-overwrite_original", "-GPSLatitude=0",
             "-GPSLatitudeRef=N", "-GPSLongitude=0", "-GPSLongitudeRef=E", gps0],
            fail, "X07 real: write GPS zero") is None:
        return
    date = os.path.join(tmp, "date.jpg")
    shutil.copyfile(still, date)
    if _run(["exiftool", "-overwrite_original", "-CreateDate=2021:07:01 10:00:00",
             date], fail, "X07 real: write CreateDate") is None:
        return
    soft = os.path.join(tmp, "soft.jpg")
    shutil.copyfile(still, soft)
    if _run(["exiftool", "-overwrite_original", "-Software=x07-soft", soft],
            fail, "X07 real: write Software") is None:
        return
    cdate = os.path.join(tmp, "cdate.mp4")
    shutil.copyfile(os.path.join(tmp, "clip.mp4"), cdate)
    if _run(["exiftool", "-overwrite_original",
             "-QuickTime:CreateDate=2021:07:01 10:00:00", cdate],
            fail, "X07 real: write QuickTime CreateDate") is None:
        return
    rot = os.path.join(tmp, "rot.mp4")
    shutil.copyfile(os.path.join(tmp, "clip.mp4"), rot)
    if _run(["exiftool", "-overwrite_original", "-Rotation=90", rot], fail,
            "X07 real: write Rotation") is None:
        return

    paths = [os.path.join(tmp, n) for n in list(clips) + ["still.jpg", "still.png", "stale.jpg",
                                                          "gps.jpg", "gpsNE.jpg", "gps0.jpg",
                                                          "date.jpg", "soft.jpg",
                                                          "cdate.mp4", "rot.mp4"]]
    try:
        rows = ml.exiftool_json(paths)
    except RuntimeError as e:
        fail("X07 real: exiftool_json failed (%s)" % e)
        return
    _check(fail, "X07 real: exiftool returned rows", bool(_row(rows, paths[0])),
           "keys: %r" % sorted(rows)[:3])

    for name in clips:
        r = _row(rows, os.path.join(tmp, name))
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
    rs = _row(rows, still)
    _check(fail, "X07 real: JPEG without EXIF size reads decoded size",
           ml.tag(rs, "ImageWidth", kind="num") == 640
           and ml.tag(rs, "ImageHeight", kind="num") == 480,
           "got %r x %r" % (ml.tag(rs, "ImageWidth"), ml.tag(rs, "ImageHeight")))
    rp = _row(rows, still_png)
    _check(fail, "X07 real: PNG without EXIF size reads decoded size",
           ml.tag(rp, "ImageWidth", kind="num") == 640
           and ml.tag(rp, "ImageHeight", kind="num") == 480,
           "got %r x %r" % (ml.tag(rp, "ImageWidth"), ml.tag(rp, "ImageHeight")))
    rst = _row(rows, stale)
    _check(fail, "X07 real: stale EXIF 999 loses to decoded size",
           ml.tag(rst, "ImageWidth") == 640
           and ml.tag(rst, "ImageWidth", kind="num") == 640
           and ml.tag(rst, "ImageHeight", kind="num") == 480,
           "got %r" % (ml.tag(rst, "ImageWidth"),))
    rg = _row(rows, gps)
    try:
        lat, lon = float(ml.tag(rg, "GPSLatitude")), float(ml.tag(rg, "GPSLongitude"))
    except (TypeError, ValueError):
        lat, lon = None, None
    _check(fail, "X07 real: signed GPS (S/W negative) wins",
           lat == -10 and lon == -20, "got %r, %r" % (lat, lon))
    _check(fail, "X07 real: signed GPS (S/W negative) wins via kind=num",
           ml.tag(rg, "GPSLatitude", kind="num") == -10
           and ml.tag(rg, "GPSLongitude", kind="num") == -20,
           "got %r, %r" % (ml.tag(rg, "GPSLatitude", kind="num"),
                           ml.tag(rg, "GPSLongitude", kind="num")))
    rg2 = _row(rows, gpsne)
    try:
        nlat, nlon = float(ml.tag(rg2, "GPSLatitude")), float(ml.tag(rg2, "GPSLongitude"))
    except (TypeError, ValueError):
        nlat, nlon = None, None
    _check(fail, "X07 real: N/E stays positive (float and num)",
           nlat == 10 and nlon == 20
           and ml.tag(rg2, "GPSLatitude", kind="num") == 10
           and ml.tag(rg2, "GPSLongitude", kind="num") == 20,
           "got %r, %r" % (nlat, nlon))
    rg0 = _row(rows, gps0)
    _check(fail, "X07 real: GPS zero round-trips via kind=num",
           ml.tag(rg0, "GPSLatitude", kind="num") == 0
           and ml.tag(rg0, "GPSLongitude", kind="num") == 0,
           "got %r, %r" % (ml.tag(rg0, "GPSLatitude"), ml.tag(rg0, "GPSLongitude")))
    rd = _row(rows, date)
    dd = ml.tag(rd, "CreateDate", kind="datetime")
    _check(fail, "X07 real: JPEG CreateDate round-trips (kind=datetime)",
           ml.tag(rd, "CreateDate") == "2021:07:01 10:00:00"
           and dd is not None and dd[0] == dt.datetime(2021, 7, 1, 10, 0, 0),
           "got %r" % (ml.tag(rd, "CreateDate"),))
    rc = _row(rows, cdate)
    cd = ml.tag(rc, "CreateDate", kind="datetime")
    _check(fail, "X07 real: MP4 QuickTime CreateDate round-trips (kind=datetime)",
           ml.tag(rc, "CreateDate") == "2021:07:01 10:00:00"
           and cd is not None and cd[0] == dt.datetime(2021, 7, 1, 10, 0, 0),
           "got %r" % (ml.tag(rc, "CreateDate"),))
    rw = _row(rows, soft)
    _check(fail, "X07 real: Software round-trips",
           ml.tag(rw, "Software") == "x07-soft",
           "got %r" % (ml.tag(rw, "Software"),))
    rr = _row(rows, rot)
    _check(fail, "X07 real: Rotation 90 round-trips, dimensions stay decoded",
           ml.tag(rr, "Rotation", kind="num") == 90
           and ml.tag(rr, "ImageWidth", kind="num") == 320
           and ml.tag(rr, "ImageHeight", kind="num") == 240,
           "got %r %r x %r" % (ml.tag(rr, "Rotation"), ml.tag(rr, "ImageWidth"),
                               ml.tag(rr, "ImageHeight")))
    # X-PAR #167 (fail-before: TypeError on the pre-hook medialib): the
    # optional on_chunk hook fires once per chunk with (done, total) and
    # leaves the rows identical.
    calls = []
    try:
        hooked = ml.exiftool_json(paths, chunk=3,
                                  on_chunk=lambda d, t: calls.append((d, t)))
    except (RuntimeError, TypeError) as e:
        fail("X-PAR real: exiftool_json on_chunk failed (%s)" % e)
        return
    total = len(paths)
    _check(fail, "X-PAR real: on_chunk fires per chunk, done ends at total",
           calls == [(min(i + 3, total), total) for i in range(0, total, 3)],
           "got %r" % (calls,))
    stable = lambda rs: {p: {k: v for k, v in r.items()  # noqa: E731
                             if k != "System:FileAccessDate"}
                         for p, r in rs.items()}
    _check(fail, "X-PAR real: rows identical with or without on_chunk",
           stable(hooked) == stable(rows),
           "hooked=%d plain=%d" % (len(hooked), len(rows)))


def tzinfo_checks(fail):
    """#380: UTC/Z/fixed offsets resolve without tzdata; IANA names need the
    database and fail with an actionable message instead of a raw traceback."""
    class _NoTZDB:
        def __init__(self, name):
            raise RuntimeError("No time zone found with key %s" % name)

    orig = ml.ZoneInfo
    ml.ZoneInfo = _NoTZDB
    try:
        for label, want in (("UTC", dt.timedelta(0)), ("Z", dt.timedelta(0)),
                            ("+00:00", dt.timedelta(0)), ("+03:00", dt.timedelta(hours=3)),
                            ("-02:30", dt.timedelta(hours=-2, minutes=-30))):
            try:
                tz = ml.tzinfo(label)
                off = tz.utcoffset(dt.datetime(2020, 1, 1))
            except Exception as exc:  # noqa: BLE001
                fail("tzinfo(%r) must work without tzdata, raised %r" % (label, exc))
                continue
            _check(fail, "tzinfo(%r) resolves to fixed offset %s" % (label, want),
                   off == want, repr(off))
        try:
            ml.tzinfo("America/Sao_Paulo")
            fail("tzinfo(IANA) with no tzdata must fail")
        except Exception as exc:  # noqa: BLE001
            msg = str(exc).lower()
            _check(fail, "tzinfo(IANA) error mentions tzdata and how to install it",
                   "tzdata" in msg and "install" in msg, repr(str(exc)))
        # local without tzdata falls back to the current fixed offset (never crashes)
        try:
            local = ml.tzinfo("local")
            _check(fail, "tzinfo(local) falls back to fixed offset without tzdata",
                   local.utcoffset(dt.datetime(2026, 1, 15))
                   == dt.datetime.now().astimezone().utcoffset(),
                   repr(local))
        except Exception as exc:  # noqa: BLE001
            fail("tzinfo(local) must work without tzdata, raised %r" % (exc,))
    finally:
        ml.ZoneInfo = orig


def _tzdb_has_zone(name):
    """True when the IANA zone `name` resolves in this interpreter's tzdb.

    Slim images such as alpine:latest ship no tzdata; medialib.tzinfo('local')
    documents a fixed-offset fallback there (covered by tzinfo_checks), so the
    DST probe only applies when the zone database exists.
    """
    if getattr(ml, "ZoneInfo", None) is None:
        return False
    try:
        ml.ZoneInfo(name)
        return True
    except Exception:  # noqa: BLE001 - missing/invalid tzdb entry
        return False


def tz_local_dst_checks(fail):
    """TZ-LOCAL-DST (#459): tzinfo('local') follows the local zone's DST rules.

    Fail-before: tzinfo('local') returned a fixed offset (today's), so in
    America/New_York both January and July UTC sources came out at 07:00 and
    parse_since used today's offset for every date in the year.

    Skips explicitly when the host has no tzdata for America/New_York (e.g.
    alpine:latest with a doctor that does not declare it); the fixed-offset
    fallback without tzdata is asserted in tzinfo_checks.
    """
    if os.name == "nt" or not hasattr(time, "tzset"):
        print("test_medialib_real: SKIP TZ local DST (no tzset on this platform)")
        return
    zone = "America/New_York"
    if not _tzdb_has_zone(zone):
        print("test_medialib_real: SKIP TZ local DST "
              "(no tzdata: %s not in the zone database)" % zone)
        return
    shared = os.path.join(ROOT, "shared")
    code = (
        "import datetime as dt, json, sys, time\n"
        "time.tzset()\n"
        "sys.path.insert(0, %r)\n"
        "import medialib as ml\n"
        "try:\n"
        "    ml.ZoneInfo('America/New_York')\n"
        "except Exception:\n"
        "    print(json.dumps({'skip': 'no tzdata: America/New_York missing'}))\n"
        "    raise SystemExit(0)\n"
        "tz = ml.tzinfo('local')\n"
        "meta = {'QuickTime:CreateDate': '2026:07:15 12:00:00'}\n"
        "out = {\n"
        "  'jan': ml.utc_to_local(dt.datetime(2026, 1, 15, 12), tz).isoformat(sep=' '),\n"
        "  'jul': ml.utc_to_local(dt.datetime(2026, 7, 15, 12), tz).isoformat(sep=' '),\n"
        "  'resolve': ml.resolve_date('/x/clip.mp4', meta, None, None, tz)['datetime']"
        ".isoformat(sep=' '),\n"
        "  'since_jul': dt.datetime.fromtimestamp(ml.parse_since('2026-07-01') / 1e9,"
        " dt.timezone.utc).isoformat(),\n"
        "  'since_jan': dt.datetime.fromtimestamp(ml.parse_since('2026-01-01') / 1e9,"
        " dt.timezone.utc).isoformat(),\n"
        "}\n"
        "print(json.dumps(out))\n"
    ) % shared
    env = dict(os.environ)
    env["TZ"] = zone
    p = subprocess.run([sys.executable, "-I", "-c", code], env=env,
                       capture_output=True, text=True, timeout=120)
    try:
        data = json.loads(p.stdout)
    except ValueError:
        fail("TZ-LOCAL-DST probe failed rc=%s out=%r err=%r"
             % (p.returncode, p.stdout[-300:], p.stderr[-500:]))
        return
    if data.get("skip"):
        print("test_medialib_real: SKIP TZ local DST (%s)" % data["skip"])
        return
    _check(fail, "TZ-LOCAL-DST: winter UTC -> local is EST (-05:00)",
           data["jan"] == "2026-01-15 07:00:00", str(data))
    _check(fail, "TZ-LOCAL-DST: summer UTC -> local is EDT (-04:00)",
           data["jul"] == "2026-07-15 08:00:00", str(data))
    _check(fail, "TZ-LOCAL-DST: resolve_date QuickTime UTC uses summer DST",
           data["resolve"] == "2026-07-15 08:00:00", str(data))
    _check(fail, "TZ-LOCAL-DST: parse_since 2026-07-01 uses -04:00, not today's offset",
           data["since_jul"] == "2026-07-01T04:00:00+00:00", str(data))
    _check(fail, "TZ-LOCAL-DST: parse_since 2026-01-01 uses -05:00",
           data["since_jan"] == "2026-01-01T05:00:00+00:00", str(data))


def tz_local_dst_skip_checks(fail):
    """TZ-LOCAL-DST harness: no zone database -> explicit SKIP, not 5 failures.

    Fail-before: on alpine:latest (no tzdata; repair/dedup doctors do not
    declare it) tz_local_dst_checks ran with the documented fixed-offset
    fallback and failed all five DST assertions.
    """
    if os.name == "nt" or not hasattr(time, "tzset"):
        print("test_medialib_real: SKIP TZ local DST guard (no tzset on this platform)")
        return

    class _NoZone:
        def __init__(self, name):
            raise RuntimeError("No time zone found with key %s" % name)

    orig = ml.ZoneInfo
    ml.ZoneInfo = _NoZone
    buf = io.StringIO()
    inner = []
    try:
        with contextlib.redirect_stdout(buf):
            tz_local_dst_checks(inner.append)
    finally:
        ml.ZoneInfo = orig
    out = buf.getvalue()
    _check(fail, "TZ-LOCAL-DST: missing tzdata skips with no failures",
           inner == [], repr(inner))
    _check(fail, "TZ-LOCAL-DST: skip message names tzdata",
           "SKIP TZ local DST" in out and "tzdata" in out, repr(out))


def sec_core_01_checks(fail, tmp):
    """SEC-CORE-01 (#390): a filename cannot inject exiftool options.

    Fail-before: the old `exiftool_json` wrote each path as one line of a `-@`
    argfile. With a file named `ok.jpg\\n-overwrite_original\\n-artist=HACKED.jpg`
    in the same batch, exiftool saw extra lines `-overwrite_original` and
    `-artist=HACKED.jpg`: it returned 0 rows and rewrote the companion's Artist
    from ORIGINAL to HACKED.jpg during a read-only scan. A relative name starting
    with `-` was also parsed as an option and produced 0 rows. The fixed code
    passes every path as a direct argv entry (bounded batches) and anchors a
    leading dash: the companion keeps ORIGINAL and both files are read.
    """
    base = os.path.join(tmp, "sec01")
    os.makedirs(base)
    normal = os.path.join(base, "normal.jpg")
    if _run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi",
             "-i", "testsrc=size=64x48:rate=1:duration=1", "-frames:v", "1", normal],
            fail, "SEC-CORE-01: generate normal.jpg") is None:
        return
    if _run(["exiftool", "-overwrite_original", "-artist=ORIGINAL", normal], fail,
            "SEC-CORE-01: write ORIGINAL artist") is None:
        return
    if os.name == "nt":
        # Win32 forbids newline in file names, so the argfile-splitting payload
        # cannot exist here; the leading-dash relative case below still runs.
        print("test_medialib_real: SKIP SEC-CORE-01 newline part "
              "(Windows forbids newline in file names)")
    else:
        evil = os.path.join(base, "ok.jpg\n-overwrite_original\n-artist=HACKED.jpg")
        shutil.copyfile(normal, evil)
        try:
            rows = ml.exiftool_json([normal, evil])
        except Exception as exc:  # noqa: BLE001
            fail("SEC-CORE-01: exiftool_json raised on a newline filename (%r)" % (exc,))
            rows = {}
        _check(fail, "SEC-CORE-01: newline-named pair both read as files",
               bool(_row(rows, normal)) and bool(_row(rows, evil)),
               "rows=%r" % sorted(rows)[:3])
        p = subprocess.run(["exiftool", "-s3", "-artist", normal], capture_output=True,
                           text=True, encoding="utf-8", errors="replace")
        _check(fail, "SEC-CORE-01: companion Artist stays ORIGINAL (options not injected)",
               p.stdout.strip() == "ORIGINAL",
               "Artist=%r (injected -artist=HACKED.jpg?)" % p.stdout.strip())
    # a relative path starting with '-' must be read as a file, never as an option
    dash = "-dash.jpg"
    shutil.copyfile(normal, os.path.join(base, dash))
    cwd = os.getcwd()
    try:
        os.chdir(base)
        drow = ml.exiftool_json([dash])
    finally:
        os.chdir(cwd)
    _check(fail, "SEC-CORE-01: relative leading-dash path read as a file",
           bool(_row(drow, os.path.join(base, dash))),
           "rows=%r" % list(drow)[:3])


def walk_repair_backup_checks(fail):
    """#575: walk_dirs skips the exact directory name media-repair-backup and
    nothing else (a look-alike folder and a <stamp>__<name> file in a normal
    folder stay listed). Fails on the old medialib walk."""
    tmp = tempfile.mkdtemp(prefix="x07-rb575-")
    try:
        lib = os.path.join(tmp, "lib")
        rels = [
            "a.jpg",
            os.path.join("media-repair-backup", "20261221-120000__a.jpg"),
            os.path.join("media-repair-backup", "replace-log.jsonl"),
            os.path.join("normal", "20261221-120000__b.jpg"),
            os.path.join("media-repair-backup-old", "c.jpg"),
        ]
        for rel in rels:
            p = os.path.join(lib, rel)
            os.makedirs(os.path.dirname(p), exist_ok=True)
            with open(p, "w") as fh:
                fh.write("x")
        got = []
        for d, _dirs, files in ml.walk_dirs(lib):
            got += [os.path.join(d, f) for f in files]
        got = sorted(os.path.relpath(p, lib).replace(os.sep, "/") for p in got)
        want = ["a.jpg", "media-repair-backup-old/c.jpg",
                "normal/20261221-120000__b.jpg"]
        _check(fail, "walk_dirs skips media-repair-backup/ (exact dir name only)",
               got == want, "got %r" % (got,))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def walk_takeout_trash_checks(fail):
    """#577: Takeout trash folder detection lives in shared medialib: only a
    top-level locale trash dir under Takeout/Google Photos|Fotos (or a
    Google Photos/Fotos scan root); a Lixeira elsewhere stays library."""
    tmp = tempfile.mkdtemp(prefix="x07-trash577-")
    try:
        gf = os.path.join(tmp, "Takeout", "Google Fotos")
        for name in ("Trash", "Bin", "Lixeira", "Papelera", "Corbeille",
                     "Papierkorb", "Cestino"):
            _check(fail, "takeout trash locale %s detected" % name,
                   ml.is_takeout_trash_dir(os.path.join(gf, name)))
        _check(fail, "Google Photos root detected",
               ml.is_takeout_trash_dir(os.path.join(tmp, "Takeout", "Google Photos", "Bin")))
        _check(fail, "Lixeira outside Takeout is not trash",
               not ml.is_takeout_trash_dir(os.path.join(tmp, "Lixeira")))
        _check(fail, "nested Lixeira is not top-level trash",
               not ml.is_takeout_trash_dir(os.path.join(gf, "Album", "Lixeira")))
        _check(fail, "Google Fotos scan root detects its Lixeira child",
               ml.is_takeout_trash_dir(os.path.join(tmp, "Google Fotos", "Lixeira"),
                                       root=os.path.join(tmp, "Google Fotos")))
        _check(fail, "takeout_trash_dir_for returns the trash ancestor",
               ml.takeout_trash_dir_for(os.path.join(gf, "Lixeira", "a", "b.jpg"))
               == os.path.join(gf, "Lixeira"))
        _check(fail, "in_takeout_trash is False outside Takeout",
               not ml.in_takeout_trash(os.path.join(tmp, "Lixeira", "a.jpg")))
        trash = os.path.join(gf, "Lixeira")
        os.makedirs(trash)
        for rel in ("a.jpg", "b.mp4", "note.txt", ".hidden.jpg"):
            with open(os.path.join(trash, rel), "w") as fh:
                fh.write("x")
        _check(fail, "count_takeout_trash_files counts media extensions only",
               ml.count_takeout_trash_files(trash, ml.MEDIA_EXT) == 2)
        info = ml.takeout_trash_info([{"path": trash, "name": "Lixeira", "files": 2}], False)
        _check(fail, "takeout_trash_info collapses and totals",
               info["folders"] == 1 and info["files"] == 2 and info["included"] is False)
        _check(fail, "takeout_trash_line mentions excluded count and flag",
               "2 media file(s) excluded" in (ml.takeout_trash_line(info) or "")
               and "--include-takeout-trash" in (ml.takeout_trash_line(info) or ""))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def run_all():
    """Return [failure messages] (empty = pass). Real-tool part skips cleanly."""
    failures = []
    fixture_checks(failures.append)
    walk_repair_backup_checks(failures.append)
    walk_takeout_trash_checks(failures.append)
    tzinfo_checks(failures.append)
    tz_local_dst_skip_checks(failures.append)
    tz_local_dst_checks(failures.append)
    try:
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        import test_storage_preflight
        failures.extend(test_storage_preflight.run_all())
    except Exception as exc:  # noqa: BLE001 - report import/run failure as a check
        failures.append("storage preflight tests crashed: %r" % (exc,))
    missing = _missing_tools()
    if missing:
        print("test_medialib_real: SKIP real exiftool checks (missing: %s)"
              % ", ".join(missing))
        return failures
    tmp = tempfile.mkdtemp(prefix="x07-medialib-")
    try:
        real_checks(failures.append, tmp)
        sec_core_01_checks(failures.append, tmp)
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
