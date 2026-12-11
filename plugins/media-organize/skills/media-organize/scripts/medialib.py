"""Shared helpers for the media-* skills (standard library only).

- exiftool batch reading (one process for many files)
- capture-date resolution with source + confidence
- sidecar / Live Photo grouping helpers

This file is copied verbatim into each skill that needs it so that every skill
folder stays self-contained (portable Agent Skills). Keep the copies identical
(tests/check_shared.py in the repo verifies it).
"""
import datetime as dt
import functools
import hashlib
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unicodedata

try:
    from zoneinfo import ZoneInfo
except ImportError:  # pragma: no cover
    ZoneInfo = None

MEDIA_EXT = {
    # images
    "jpg", "jpeg", "jpe", "heic", "heif", "png", "gif", "webp", "tif", "tiff", "bmp", "avif",
    "dng", "cr2", "cr3", "nef", "arw", "orf", "rw2", "raf", "pef", "srw",
    # video
    "mp4", "mov", "m4v", "3gp", "3g2", "avi", "mkv", "webm", "mts", "m2ts", "mpg", "mpeg",
    "wmv", "flv", "dv", "vob", "insv", "lrv",
}
VIDEO_EXT = {"mp4", "mov", "m4v", "3gp", "3g2", "avi", "mkv", "webm", "mts", "m2ts", "mpg",
             "mpeg", "wmv", "flv", "dv", "vob", "insv", "lrv"}
RAW_EXT = {"dng", "cr2", "cr3", "nef", "arw", "orf", "rw2", "raf", "pef", "srw"}
SIDECAR_EXT = {"xmp", "aae", "json"}

EXIF_TAGS = [
    "-time:all", "-ContentIdentifier", "-MediaGroupUUID", "-BurstUUID", "-RunTimeValue",
    "-RunTimeScale", "-Make", "-Model", "-Software", "-HandlerDescription", "-ImageWidth",
    "-ImageHeight", "-CompressorID", "-VideoCodec", "-Duration", "-FileType", "-MIMEType",
    "-Orientation", "-Rotation", "-GPSLatitude", "-GPSLongitude", "-GPSDateStamp", "-GPSTimeStamp", "-BitsPerSample",
    "-AvgBitrate", "-ColorTransfer?", "-ImageSize",
]

BAD_DATE_EXACT = {"1970-01-01 00:00:00", "1904-01-01 00:00:00", "2036-01-01 23:59:59",
                  "1980-01-01 00:00:00", "2000-01-01 00:00:00"}
CLOCK_RESET_DAYS = {(2000, 1, 1), (2001, 1, 1), (2002, 1, 1), (2010, 1, 1), (2015, 1, 1)}


# ------------------------------------------------------------ Photos library guard
def photos_library_hit(path):
    """Return the first form of `path` (as given, absolute, or symlink-resolved) that has a path
    component ending in ".photoslibrary" (case-insensitive), else None. Works for paths that do
    not exist yet (realpath resolves the existing prefix), so destinations are covered too."""
    if path is None:
        return None
    path = os.fspath(path)
    forms = [path, os.path.abspath(path), os.path.realpath(path)]
    for form in forms:
        parts = form.replace("\\", "/").split("/")
        if any(p.lower().endswith(".photoslibrary") for p in parts):
            return form
    return None


def is_in_photos_library(path):
    return photos_library_hit(path) is not None


def refuse_if_photos_library(*paths, what="path"):
    """Exit with code 1 and a clear message if ANY path is inside a *.photoslibrary bundle.
    Call it for every source, destination, backup and quarantine folder BEFORE touching anything."""
    import sys
    for p in paths:
        hit = photos_library_hit(p)
        if hit:
            sys.stderr.write("REFUSED: %s is inside a Photos library (*.photoslibrary), which is "
                             "managed by Photos.app and is never modified: %s\n" % (what, p))
            sys.exit(1)


# --------------------------------------------------------------------- exiftool
def exiftool_json(paths, extra=None, chunk=500):
    """Read metadata for many files with as few exiftool runs as possible.
    Returns {abs_path: {group:tag: value}}."""
    if not shutil.which("exiftool"):
        raise RuntimeError("exiftool not found - run check_prereqs.sh")
    out = {}
    paths = list(paths)
    for i in range(0, len(paths), chunk):
        part = paths[i:i + chunk]
        with tempfile.NamedTemporaryFile("w", delete=False, suffix=".args",
                                         encoding="utf-8") as af:
            for p in part:
                af.write(p + "\n")
            argfile = af.name
        try:
            cmd = ["exiftool", "-j", "-G1", "-n", "-charset", "filename=utf8",
                   "-api", "LargeFileSupport=1", "-q", "-q"] + (extra or EXIF_TAGS) + ["-@", argfile]
            p = subprocess.run(cmd, capture_output=True, text=True, errors="replace")
            try:
                rows = json.loads(p.stdout) if p.stdout.strip() else []
            except json.JSONDecodeError:
                rows = []
            for r in rows:
                out[os.path.abspath(r.get("SourceFile", ""))] = r
        finally:
            os.unlink(argfile)
    return out


def tag(meta, *names):
    """First non-empty value among tag names (with or without group prefix)."""
    for n in names:
        if ":" in n:
            v = meta.get(n)
            if v not in (None, "", "0000:00:00 00:00:00"):
                return v
        else:
            for k, v in meta.items():
                if k.split(":", 1)[-1] == n and v not in (None, "", "0000:00:00 00:00:00"):
                    return v
    return None


# --------------------------------------------------------------------- dates
_DT_RE = re.compile(r"(\d{4})[:\-](\d{2})[:\-](\d{2})[ T](\d{2}):(\d{2}):(\d{2})(\.\d+)?"
                    r"\s*(Z|[+\-]\d{2}:?\d{2})?")


def parse_dt(value):
    """'2013:05:09 09:30:32.12-03:00' -> (naive datetime, tz-offset minutes or None, subsec str)."""
    if value is None:
        return None
    m = _DT_RE.search(str(value))
    if not m:
        return None
    y, mo, d, h, mi, s = (int(x) for x in m.groups()[:6])
    try:
        naive = dt.datetime(y, mo, d, h, mi, s)
    except ValueError:
        return None
    off = None
    if m.group(8):
        z = m.group(8)
        if z == "Z":
            off = 0
        else:
            sign = -1 if z[0] == "-" else 1
            z = z[1:].replace(":", "")
            off = sign * (int(z[:2]) * 60 + int(z[2:]))
    sub = (m.group(7) or "").lstrip(".")
    return naive, off, sub


def tzinfo(name):
    if name in (None, "", "local"):
        return dt.datetime.now().astimezone().tzinfo
    if ZoneInfo is None:
        raise RuntimeError("zoneinfo not available (Python >= 3.9 required)")
    return ZoneInfo(name)


def utc_to_local(naive_utc, tz):
    return naive_utc.replace(tzinfo=dt.timezone.utc).astimezone(tz).replace(tzinfo=None)


def is_bad_date(naive, now=None):
    if naive is None:
        return "missing"
    s = naive.strftime("%Y-%m-%d %H:%M:%S")
    if s in BAD_DATE_EXACT:
        return f"sentinel date {s}"
    if naive.year < 1901:
        return "year before 1901"
    if naive.year in (1900, 1901) and naive.month == 1 and naive.day == 1:
        return "sentinel date (1900/1901-01-01)"
    now = now or dt.datetime.now()
    if naive > now + dt.timedelta(days=2):
        return "date in the future"
    return None


# minimum plausible year by codec / container (digital capture cannot be older)
CODEC_FLOOR = {"vp09": 2013, "vp9": 2013, "av01": 2018, "av1": 2018, "hvc1": 2013, "hev1": 2013,
               "hevc": 2013, "avc1": 2003, "h264": 2003, "heic": 2015, "heif": 2015}


TRANSCODER_HINTS = ("google", "whatsapp", "telegram", "lavf", "handbrake", "ffmpeg", "youtube")


def is_transcoded(meta):
    """True when the file was re-encoded by a service/tool (codec says nothing about capture)."""
    for k in ("HandlerDescription", "Encoder", "Software", "CompressorName"):
        v = str(tag(meta, k) or "").lower()
        if any(h in v for h in TRANSCODER_HINTS):
            return True
    return False


def plausibility_floor(ext, meta):
    """Earliest year this file could have been captured (None if unknown)."""
    floors = []
    codec = str(tag(meta, "CompressorID", "VideoCodec") or "").lower()
    # the codec dates the ENCODING, not the capture: only trust it for camera-native files
    if codec in CODEC_FLOOR and not is_transcoded(meta):
        floors.append(CODEC_FLOOR[codec])
    if ext in CODEC_FLOOR:
        floors.append(CODEC_FLOOR[ext])
    w, h = tag(meta, "ImageWidth"), tag(meta, "ImageHeight")
    try:
        w, h = int(w), int(h)
        if ext in VIDEO_EXT and w * h >= 1920 * 1080:
            # landscape full HD: camcorders/action cams (~2005+); portrait full HD: phones (~2011+)
            floors.append(2011 if h > w else 2005)
    except (TypeError, ValueError):
        pass
    if tag(meta, "Make") and ext not in RAW_EXT:
        floors.append(1995)  # digital camera EXIF
    return max(floors) if floors else None


# filename patterns: (regex, has_time, is_utc, confidence, note) - first match wins.
# Digit runs are anchored with lookarounds so random numbers are not read as dates.
_Y = r"(?P<y>(?:19[89]|20[0-9])\d)"
_MO = r"(?P<m>0[1-9]|1[0-2])"
_D = r"(?P<d>0[1-9]|[12]\d|3[01])"
_H = r"(?P<H>[01]\d|2[0-3])"
_MI = r"(?P<M>[0-5]\d)"
_S = r"(?P<S>[0-5]\d)"
FILENAME_PATTERNS = [
    (r"^" + _Y + _MO + _D + "_" + _H + _MI + _S + r"_[0-9A-F]{8}$",
     True, True, "medium", "Google Photos download name (UTC)"),
    (r"^PXL_" + _Y + _MO + _D + "_" + _H + _MI + _S + r"(?P<ms>\d{3})?",
     True, True, "medium", "Google Pixel name (UTC)"),
    (r"(?:IMG|VID|AUD|PTT|STK)-" + _Y + _MO + _D + r"-WA(?P<n>\d{4})", False, False,
     "medium", "WhatsApp: date the receiving phone saved it, no time; WA counter orders the day"),
    (r"(?<!\d)" + _Y + _MO + _D + r"[-_ T]?" + _H + _MI + _S + r"(?P<ms>\d{3})?(?!\d)", True, False, "medium",
     "YYYYMMDD[_-]hhmmss in filename (camera/phone local time)"),
    (r"(?<!\d)" + _Y + r"[-_.]" + _MO + r"[-_.]" + _D + r"[-_ .T]" + _H + r"[-_.:h]?" + _MI
     + r"[-_.:m]?" + _S + r"(?!\d)", True, False, "medium",
     "YYYY-MM-DD hh.mm.ss style in filename (Dropbox/signal/screenshots, local time)"),
    (r"(?<!\d)" + _Y + r"-" + _MO + r"-" + _D + r"(?!\d)", False, False, "low", "date only in filename"),
]

PT_MONTHS = {"janeiro": 1, "fevereiro": 2, "março": 3, "marco": 3, "abril": 4, "maio": 5,
             "junho": 6, "julho": 7, "agosto": 8, "setembro": 9, "outubro": 10,
             "novembro": 11, "dezembro": 12}
EN_MONTHS = {m.lower(): i for i, m in enumerate(
    ["January", "February", "March", "April", "May", "June", "July", "August", "September",
     "October", "November", "December"], 1)}


UNIX_NAME_RE = re.compile(r"(?:RPReplay_Final|^|[_\-])(?P<ts>1[0-9]{9})(?P<ms>[0-9]{3})?(?:$|[_\-. ])")


NSFW_MARKER = ".nsfw"  # written by media-sensitive: <stem>.nsfw.<ext>


def has_nsfw_marker(name):
    """True when a file name carries the media-sensitive marker (`x.nsfw.jpg`, `x.nsfw.jpg.json`)."""
    return NSFW_MARKER + "." in os.path.basename(name).lower()


def strip_nsfw_marker(name):
    """Remove the first `.nsfw` that precedes another dot (`x.nsfw.jpg` -> `x.jpg`)."""
    return re.sub(r"\.nsfw(?=\.)", "", name, count=1, flags=re.I)


def date_from_filename(name, tz=None):
    stem = os.path.splitext(strip_nsfw_marker(os.path.basename(name)))[0]
    # Unix timestamps in names (iOS screen recordings RPReplay_Final<unix>, many apps): UTC
    m = UNIX_NAME_RE.search(stem)
    if m and not re.search(r"(19|20)\d{6}[_\-]\d{6}", stem):
        ts = int(m.group("ts"))
        if 946684800 <= ts <= 4102444800:  # 2000..2100
            utc = dt.datetime.fromtimestamp(ts, dt.timezone.utc).replace(tzinfo=None)
            local = utc_to_local(utc, tz) if tz else utc
            return local, True, "medium", "Unix timestamp in filename (UTC converted to local)", None
    for rx, has_time, is_utc, conf, note in FILENAME_PATTERNS:
        m = re.search(rx, stem)
        if not m:
            continue
        g = m.groupdict()
        try:
            if has_time:
                d = dt.datetime(int(g["y"]), int(g["m"]), int(g["d"]),
                                int(g["H"]), int(g["M"]), int(g["S"]))
            else:
                d = dt.datetime(int(g["y"]), int(g["m"]), int(g["d"]))
        except ValueError:
            continue
        if is_utc and tz:
            d = utc_to_local(d, tz)
        return d, has_time, conf, note, g.get("n") or g.get("ms")
    return None


def date_from_folder(path):
    """Apple Photos 'Moments' folders: 'Lisboa, 3 de junho de 2015' / 'May 9, 2013'."""
    folder = unicodedata.normalize("NFC", os.path.basename(os.path.dirname(path))).lower()
    m = re.search(r"(\d{1,2}) de ([a-zç]+) de (\d{4})", folder)
    if m and m.group(2) in PT_MONTHS:
        try:
            return dt.datetime(int(m.group(3)), PT_MONTHS[m.group(2)], int(m.group(1)))
        except ValueError:
            return None
    m = re.search(r"([a-z]+) (\d{1,2}), (\d{4})", folder)
    if m and m.group(1) in EN_MONTHS:
        try:
            return dt.datetime(int(m.group(3)), EN_MONTHS[m.group(1)], int(m.group(2)))
        except ValueError:
            return None
    return None


# --------------------------------------------------------------------- Takeout
TAKEOUT_ROOT_RE = re.compile(r"^takeout(\s*\(\d+\))?$", re.I)


def takeout_album_key(dirpath):
    """Album-relative key shared by sibling Takeout parts: the path below the nearest
    real `Takeout` / `Takeout (N)` export root, so `Takeout/Google Fotos/Album` and
    `Takeout (1)/Google Fotos/Album` share `('google fotos', 'album')`. Only an
    exact root name counts: an album merely starting with `takeout`
    (e.g. `Takeout pizza`) is an album, and a folder like `takeout-old` is not a
    Takeout tree. The nearest match wins so an outer `TakeoutBackup/` ancestor
    cannot split sibling parts. () for files directly under a root (all roots
    share it). None outside a Takeout tree: only Takeout parts ever match across
    folders."""
    parts = [nfc(p).lower() for p in os.path.abspath(dirpath).split(os.sep)]
    for i in range(len(parts) - 1, -1, -1):
        if TAKEOUT_ROOT_RE.match(parts[i]):
            return tuple(parts[i + 1:])
    return None


_TAKEOUT_COUNTER_RE = re.compile(r"^(?P<prefix>.*?)(?P<counter>\s*\(\d+\))?$")


def _split_takeout_counter(stem):
    """`'IMG_A (1)'` -> `('IMG_A', ' (1)')`; `'IMG_A'` -> `('IMG_A', '')`."""
    m = _TAKEOUT_COUNTER_RE.match(stem)
    if not m:  # unreachable: every group is optional, but keep ty happy
        return stem, ""
    return m.group("prefix"), (m.group("counter") or "")


@functools.lru_cache(maxsize=65536)
def _takeout_fold(name):
    """NFC lower-case with the ` (1)` / `(1)` counter spellings unified: Google writes
    both, and zips disagree on the space. Only whitespace directly before a
    parenthesized counter `(digits)` is collapsed, so distinct names such as
    `Trip (Paris).jpg` and `Trip(Paris).jpg` stay distinct. Cached: cross-part
    matching folds every sidecar once per folder instead of once per needy file."""
    return re.sub(r"\s+(\(\d+\))", r"\1", nfc(name).lower())


def takeout_precompute(siblings):
    """Folded index over one folder's sidecar names, built once and reused for every
    media file in (and across parts into) that folder: `exact` maps the plain
    lower-cased name to its file, `folded` maps the counter-spacing-unified name
    to every file spelling it (both `(1)` twins stay visible), `stems` maps each
    folded `.json` stem back to its folded name for the truncation search."""
    exact = {}
    folded = {}
    for s in sorted(siblings):
        if not s.lower().endswith(".json"):
            continue
        exact.setdefault(nfc(s).lower(), s)
        folded.setdefault(_takeout_fold(s), []).append(s)
    stems = {flow[:-5]: flow for flow in folded}
    return (exact, folded, stems)


def takeout_json_for(media_path, siblings):
    """Find the Google Takeout sidecar that belongs to THIS file (never a related one).

    Mirrors GooglePhotosTakeoutHelper / Neo "own sidecar" strategies:
      name.ext.supplemental-metadata.json (current exports) and name.ext.json (older)
      bracket swap   image(1).jpg -> image.jpg(1).json / image.jpg.supplemental-metadata(1).json
      space counters image (1).jpg <-> image.jpg.supplemental-metadata (1).json (both spellings match)
      truncation     sidecar names cut at 51 chars (e.g. .supplemental-met.json, .suppl.json)
      no extension   name.json for files uploaded without one
      Pixel motion   PXL_x.MP.jpg -> PXL_x.MP.json
    Heuristic matches (-edited copies, other extension) are NOT returned: a related
    photo's date must not be applied to this file (GPTH Neo issue #139).

    A space counter in the MEDIA name (`IMG (2).jpg`) is usually literal (Windows),
    not a Takeout duplicate: only the same spacing is tried, never the other one.
    Matching is by file name; when the sidecar FILE name carries no usable name (cut
    past recognition), use takeout_title_matches on read_takeout_title instead."""
    return takeout_json_for_precomputed(media_path, takeout_precompute(siblings))


def takeout_json_for_precomputed(media_path, pre, skip=()):
    """takeout_json_for against a takeout_precompute index; `skip` holds sidecar
    basenames already claimed elsewhere, so cross-part matching never reuses them.
    The truncation search enumerates prefixes of each target name (plus the counter
    twin) instead of scanning every sidecar per file: those stems are exactly the
    sidecars that can match, so needy x sidecars stays a dict-lookup loop."""
    exact, folded, stems = pre
    skip = set(skip)
    base = nfc(os.path.basename(media_path))
    stem, ext = os.path.splitext(base)
    prefix, counter = _split_takeout_counter(stem)
    core = prefix + ext
    space_counter = bool(counter) and counter.startswith(" ")
    if counter:
        dm = re.search(r"\d+", counter)
        digits = dm.group(0) if dm else ""
        # M2: a space counter in the media name is likely literal; reaching for
        # the other spelling attached another photo's date (round-2 fix).
        other = "" if space_counter else " (%s)" % digits
    else:
        other = ""
    # the pre-space-counter order is kept first: whenever the old matcher returned a
    # file, the new one returns the same file (extra spellings only fire on old misses)
    wanted = [f"{core}.supplemental-metadata{counter}.json", f"{core}{counter}.json",
              f"{base}.supplemental-metadata.json", f"{base}.json", f"{stem}.json"]
    if base.lower().endswith(".mp.jpg"):
        wanted.append(base[:-4] + ".json")
    for w in wanted:
        hit = exact.get(w.lower())
        if hit is not None and hit not in skip:
            return hit
    if counter and other:
        wanted += [f"{core}.supplemental-metadata{other}.json", f"{core}{other}.json",
                   f"{base}.supplemental-metadata{counter}.json",
                   f"{base}.supplemental-metadata{other}.json"]
    if not space_counter:
        # the fold pass unifies counter spacings; a space-counter media name must
        # not reach across to the other spelling (M2), its exact hits are above.
        for w in wanted:
            cands = folded.get(_takeout_fold(w))
            if cands:
                for c in cands:
                    if c not in skip:
                        return c
    # truncated sidecars: "<stem>.supplemental-metadata" or "<stem>" cut short (<= 51 chars total)
    # core targets strip a trailing counter spelling (dup counters); full-stem targets
    # cover real-name parens such as `Photo (2023).jpg`, whose `(2023)` also parses as
    # a counter but must be kept. Each target only matches stems carrying its own name
    # prefix, and a counter media only matches stems that kept its counter, so
    # `DUP(1).jpg` still cannot steal `DUP.jpg`'s sidecar.
    fold_counter = _takeout_fold(counter) if counter else ""
    targets = [(_takeout_fold(core + ".supplemental-metadata"), _takeout_fold(core) + ".", True),
               (_takeout_fold(core), _takeout_fold(core) + ".", True),
               (_takeout_fold(base + ".supplemental-metadata"), _takeout_fold(base) + ".", False),
               (_takeout_fold(base), _takeout_fold(base) + ".", False)]
    for full_target, need_prefix, strippable in targets:
        hit = None
        n = len(full_target)
        for k in range(n + 1):
            if counter and strippable:
                # a dup counter only matches stems that kept it (as the tail):
                # `DUP(1).jpg` cannot take `DUP.jpg`'s cut sidecar (H2).
                cands = [full_target[:k] + fold_counter]
            elif counter and fold_counter not in full_target[:k]:
                # full-stem targets keep real-name parens, but a cut that lost a
                # real dup counter belongs to the bare file, not to `(N)` (H2).
                continue
            else:
                cands = [full_target[:k]]
            for st in cands:
                flow = stems.get(st)
                if flow is None:
                    continue
                # the cut must keep the whole media name, or be a long (>= 40 chars) truncated name
                if st != full_target and \
                        (st.startswith(need_prefix) or (len(st) >= 40 and len(flow) >= 46)):
                    for orig in folded[flow]:
                        if orig in skip:
                            continue
                        if space_counter and counter.lower() not in nfc(orig).lower():
                            continue
                        cand = (flow, orig)
                        if hit is None or cand < hit:
                            hit = cand
        if hit is not None:
            return hit[1]
    return None


def takeout_resolve_claims(claims):
    """`{json name: [media paths]}` -> `{media path: json name}`: one sidecar attaches to
    one file. A json claimed by several files goes to the file it actually names
    (verified by re-matching, so a `X.jpg...(1).json` sidecar goes to `X(1).jpg`,
    never to the bare `X.jpg` whose `title` fallback also claimed it), else to
    nobody (P4: ambiguity attaches nothing). Only name claims belong here: title
    fallbacks are settled separately and never overrule a name match."""
    out = {}
    for tj, paths in claims.items():
        if len(paths) == 1:
            out[paths[0]] = tj
            continue
        own = [p for p in paths if takeout_json_for(p, [tj]) == tj]
        if len(own) == 1:
            out[own[0]] = tj
    return out


_TAKEOUT_JSON_MAX_BYTES = 1 << 20


def read_takeout_title(json_path):
    """The `title` field of a Takeout sidecar (the media file name it belongs to), or None
    when the file has none or is unreadable. Never raises. Files over 1 MiB are not
    parsed at all: real sidecars are ~1 KiB, anything bigger is not one."""
    try:
        if os.path.getsize(json_path) > _TAKEOUT_JSON_MAX_BYTES:
            return None
    except OSError:
        return None
    try:
        with open(json_path, encoding="utf-8") as f:
            data = json.load(f)
        title = data.get("title") if isinstance(data, dict) else None
        return title if isinstance(title, str) and title.strip() else None
    except (OSError, ValueError, RecursionError, MemoryError):
        return None


def takeout_title_matches(media_basename, title):
    """True when a sidecar `title` names exactly this media file (counter spacing
    ` (1)` vs `(1)` unified, NFC, case-insensitive): the fallback when the sidecar FILE
    name carries no usable name."""
    if not title:
        return False
    return _takeout_fold(media_basename) == _takeout_fold(title)


def read_takeout_time(json_path):
    try:
        with open(json_path, encoding="utf-8") as f:
            data = json.load(f)
        ts = int(data["photoTakenTime"]["timestamp"])
        if ts <= 0:
            return None
        return dt.datetime.fromtimestamp(ts, dt.timezone.utc).replace(tzinfo=None)
    except (OSError, KeyError, ValueError, TypeError, json.JSONDecodeError):
        return None


# --------------------------------------------------------------------- resolution
def resolve_date(media_path, meta, sidecar_meta, takeout_utc, tz, video_utc=True):
    """Return a dict: {datetime, subsec, source, confidence, flags[], candidates[]}.
    `datetime` is local wall-clock time of capture (naive)."""
    ext = os.path.splitext(media_path)[1].lower().lstrip(".")
    cands = []

    def add(src, conf, d, sub="", note=""):
        if d is not None:
            cands.append({"source": src, "confidence": conf, "datetime": d, "subsec": sub,
                          "note": note})

    # 1. Apple Photos / Lightroom XMP sidecar (user-adjusted date, local + offset)
    for k in ("XMP-photoshop:DateCreated", "XMP-exif:DateTimeOriginal", "XMP-xmp:CreateDate"):
        r = parse_dt(sidecar_meta.get(k)) if sidecar_meta else None
        if r:
            add(f"sidecar {k}", "high", r[0], r[2], "local time from XMP sidecar")
            break
    # 2. Google Takeout JSON (UTC)
    if takeout_utc:
        add("takeout photoTakenTime", "high", utc_to_local(takeout_utc, tz), "",
            "UTC converted to local")
    # 3. EXIF capture time (local)
    r = parse_dt(tag(meta, "ExifIFD:DateTimeOriginal", "DateTimeOriginal"))
    if r:
        sub = str(tag(meta, "SubSecTimeOriginal") or r[2] or "")
        add("EXIF DateTimeOriginal", "high", r[0], sub)
    # 4. Apple QuickTime Keys:CreationDate (local + offset)
    r = parse_dt(tag(meta, "Keys:CreationDate", "QuickTime:CreationDate", "ItemList:CreationDate"))
    if r:
        add("QuickTime Keys:CreationDate", "high", r[0], r[2], "local time with offset")
    # 5. EXIF/XMP CreateDate inside the file
    r = parse_dt(tag(meta, "ExifIFD:CreateDate", "XMP-xmp:CreateDate", "XMP-photoshop:DateCreated"))
    if r and ext not in VIDEO_EXT:
        add("embedded CreateDate", "medium", r[0], r[2])
    # 6. QuickTime CreateDate (UTC by spec, but many phones write local time)
    r = parse_dt(tag(meta, "QuickTime:CreateDate", "Track1:MediaCreateDate"))
    fn_local = date_from_filename(media_path)  # without tz conversion
    device_local = bool(r and fn_local and fn_local[1] and "UTC" not in fn_local[3]
                        and abs((r[0] - fn_local[0]).total_seconds()) <= 2)
    if r and ext in VIDEO_EXT:
        if device_local:
            add("QuickTime CreateDate (device wrote local time)", "medium", r[0], "",
                "raw value equals the camera filename time, so it is local, not UTC")
        elif video_utc:
            add("QuickTime CreateDate (UTC)", "medium", utc_to_local(r[0], tz), "",
                "UTC converted to local (same as Apple Photos)")
        else:
            add("QuickTime CreateDate (as local)", "medium", r[0])
    # 7. filename
    fn = date_from_filename(media_path, tz)
    if fn:
        d, has_time, conf, note, _ = fn
        add("filename", conf if has_time else "low", d, "", note)
    # 7b. GPS time (always UTC, set by satellites - a camera clock check)
    gd, gt = tag(meta, "GPSDateStamp"), tag(meta, "GPSTimeStamp")
    if gd and gt:
        try:
            y, mo, d = (int(x) for x in str(gd).replace("-", ":").split(":")[:3])
            hh, mm, ss = (int(float(x)) for x in str(gt).split(":")[:3])
            add("GPS time (UTC)", "medium", utc_to_local(dt.datetime(y, mo, d, hh, mm, ss), tz), "",
                "satellite time converted to local")
        except (ValueError, TypeError):
            pass
    # 8. folder name (date only)
    fd = date_from_folder(media_path)
    if fd:
        add("folder name", "low", fd, "", "date only (Apple Photos moment / album)")

    flags = []
    floor = plausibility_floor(ext, meta)
    chosen = None
    for c in cands:
        bad = is_bad_date(c["datetime"])
        if not bad and tag(meta, "Make") and \
                (c["datetime"].year, c["datetime"].month, c["datetime"].day) in CLOCK_RESET_DAYS \
                and c["source"] not in ("filename", "folder name", "GPS time (UTC)"):
            bad = "camera clock reset default date"
        if not bad and floor and c["datetime"].year < floor:
            bad = f"before {floor}, impossible for this format/codec"
        c["rejected"] = bad
        if bad:
            flags.append(f"{c['source']}: {bad}")
        elif chosen is None:
            chosen = c
    # consensus: if >=2 other medium/high sources agree (+-2 min) against the chosen one, follow them
    if chosen:
        valid = [c for c in cands if not c["rejected"] and c["confidence"] in ("high", "medium")]

        def agree(a, b):
            return abs((a["datetime"] - b["datetime"]).total_seconds()) <= 120
        mine = [c for c in valid if agree(c, chosen)]
        best = max(([c for c in valid if agree(c, o)] for o in valid), key=len, default=[])
        if len(best) >= 2 and len(best) > len(mine) and not agree(best[0], chosen):
            flags.append(f"corrected by consensus: {chosen['source']} said "
                         f"{chosen['datetime']:%Y-%m-%d %H:%M}, but "
                         + " + ".join(c["source"] for c in best)
                         + f" agree on {best[0]['datetime']:%Y-%m-%d %H:%M}")
            overridden = chosen
            chosen = dict(best[0], confidence="medium",
                          source=" + ".join(c["source"] for c in best))
            for c in cands:
                if agree(c, overridden):
                    c["overridden"] = True
    # cross-check: strongest valid vs others (> 1 day apart)
    if chosen:
        for c in cands:
            if c is chosen or c["rejected"] or c.get("overridden") or c["source"] in ("folder name",) \
                    or c["source"] in chosen["source"].split(" + "):
                continue
            delta = abs((c["datetime"] - chosen["datetime"]).total_seconds())
            hours = delta / 3600
            if 0.9 < hours <= 14.1 and abs(hours - round(hours)) * 3600 <= 90 \
                    and c["confidence"] != "low":
                flags.append(f"conflict: timezone? {c['source']} says {c['datetime']:%Y-%m-%d %H:%M} "
                             f"({round(hours)} h apart) - one of them is UTC treated as local or "
                             f"vice-versa")
            elif delta > 86400 and c["confidence"] != "low":
                if chosen["source"].startswith("sidecar") and c["source"] != "filename":
                    # Apple Photos / Lightroom sidecars carry dates the user adjusted on purpose
                    flags.append(f"info: sidecar date differs from {c['source']} "
                                 f"({c['datetime']:%Y-%m-%d %H:%M}) - probably adjusted by the user")
                else:
                    flags.append(f"conflict: disagrees with {c['source']} ({c['datetime']:%Y-%m-%d %H:%M}) "
                                 f"by {delta / 86400:.1f} days")
    status = "ok"
    uuid_name = re.fullmatch(r"[0-9A-Fa-f]{8}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{12}",
                             os.path.splitext(strip_nsfw_marker(os.path.basename(media_path)))[0])
    if chosen and is_transcoded(meta) and not tag(meta, "Make") and not date_from_filename(media_path) \
            and (uuid_name or chosen["source"].startswith("QuickTime")):
        flags.append("uncorroborated: re-encoded file, no camera data, no date in name - the "
                     "only date may have been invented by the service that re-encoded it")
    if chosen is None:
        status = "suspicious" if cands else "undated"
    elif chosen["confidence"] == "low" or not chosen_has_time(chosen) or \
            any(f.startswith(("uncorroborated", "conflict")) for f in flags):
        status = "low-confidence"
    return {"datetime": chosen["datetime"] if chosen else None,
            "subsec": chosen["subsec"] if chosen else "",
            "source": chosen["source"] if chosen else None,
            "confidence": chosen["confidence"] if chosen else None,
            "status": status, "flags": flags, "floor_year": floor,
            "candidates": [{**c, "datetime": c["datetime"].isoformat(sep=" ")} for c in cands]}


def chosen_has_time(c):
    return c["source"] not in ("folder name",) and not (
        c["source"] == "filename" and c["datetime"].time() == dt.time(0, 0))


def nfc(s):
    return unicodedata.normalize("NFC", s)

# --------------------------------------------------------------------- cloud / freshness
SF_DATALESS = 0x40000000  # macOS: iCloud Drive / File Provider placeholder not downloaded


def is_placeholder(path, st=None):
    """True when `path` is a cloud placeholder, not a fully local file: the macOS
    dataless flag, or a sparse stub (bytes promised but no block on disk). Reading
    one would trigger a download (or fail), so scans skip it - always the whole
    capture unit (see unit_skip_reason), never just the file."""
    try:
        st = os.stat(path) if st is None else st
    except OSError:
        return False
    if getattr(st, "st_flags", 0) & SF_DATALESS:
        return True
    return st.st_size > 0 and getattr(st, "st_blocks", 1) == 0


def unit_skip_reason(paths, now=None, min_age_s=0):
    """Whole-unit gate shared by every scan: None when every member of the capture
    unit is present, fully local and older than `min_age_s`, else a human-readable
    reason naming the culprit. A Live Photo still+video, a RAW+JPEG pair or a file
    with its sidecars is ONE capture: when any member is still syncing (young) or
    a cloud placeholder, the unit waits together instead of being split across runs.
    Missing files are ignored (other rules report them)."""
    if now is None:
        now = time.time()
    young = None
    for p in sorted(set(paths)):
        try:
            st = os.stat(p)
        except OSError:
            continue
        if is_placeholder(p, st):
            return ("cloud placeholder not downloaded (%s) - the whole unit waits "
                    "(reading it would trigger the download)" % os.path.basename(p))
        if min_age_s and now - st.st_mtime < min_age_s and young is None:
            young = p
    if young is not None:
        mins = min_age_s / 60.0
        return ("modified less than %g min ago (or part of a unit that was) (%s) - "
                "still syncing/extracting? re-run later" % (mins, os.path.basename(young)))
    return None


# --------------------------------------------------------------------- shared content cache
# One sqlite cache shared by every skill (X03): expensive per-file work (SHA-256,
# exiftool rows, perceptual hashes) is done once per (content, tool versions) and
# reused by every later scan. Each entry is keyed by the file's realpath and is a
# hit only when size, mtime_ns, ctime_ns, inode AND device still match, plus the
# tool versions: userland cannot set ctime, so a same-size edit that restores the
# mtime (touch -r / cp -p) still misses. Thread-safe (dedup hashes in a worker
# pool) and multi-process safe (WAL + short transactions + busy timeout).
# Standard library only.
SHARED_CACHE_VERSION = 1
# Files modified more recently than this are never stored: a file that changes
# while it is being read must never become a cache entry (TOCTOU). Scans also
# pass their own --min-age so settling files are read but never stored.
RACY_WINDOW_S = 2.0
_COMMIT_EVERY = 50  # commit the write transaction after this many puts


def default_cache_path():
    """The shared cache file every scan uses unless `--cache FILE` overrides it."""
    xdg = os.environ.get("XDG_CACHE_HOME")
    if xdg:
        base = xdg
    elif sys.platform == "darwin":
        base = os.path.join(os.path.expanduser("~"), "Library", "Caches")
    else:
        base = os.path.join(os.path.expanduser("~"), ".cache")
    return os.path.join(base, "media-tools", "shared-cache.sqlite3")


_EXIFTOOL_VERSION = None
_EXIFTOOL_PROBED = False


def exiftool_version():
    """`exiftool -ver` (None when exiftool is missing); cached per process,
    including the missing-binary case (no re-spawn on every call)."""
    global _EXIFTOOL_VERSION, _EXIFTOOL_PROBED
    if _EXIFTOOL_VERSION is None and not _EXIFTOOL_PROBED:
        try:
            p = subprocess.run(["exiftool", "-ver"], capture_output=True, text=True,
                               stdin=subprocess.DEVNULL)
            _EXIFTOOL_VERSION = p.stdout.strip() or "unknown" if p.returncode == 0 else None
        except OSError:
            _EXIFTOOL_VERSION = None
        finally:
            _EXIFTOOL_PROBED = True
    return _EXIFTOOL_VERSION


class SharedCache:
    """sqlite key/value store: (realpath, versions, key) -> JSON value.

    `versions` (a dict of tool versions) scopes the entry, with
    `SHARED_CACHE_VERSION` folded in: old rows go stale on any cache-format
    change. A row is a hit only when size, mtime_ns, ctime_ns, inode and device
    still match, so newer tools and any file change never read stale values.
    `key` namespaces the payload ('sha256', 'exiftool:<tags>', 'phash', ...).
    `path=None` disables the cache: `get` always misses and `put` stores
    nothing (tests, `--cache ""` scans); `stats` still counts hits/misses.

    Concurrency: WAL mode + a 30 s busy timeout + a commit every _COMMIT_EVERY
    puts, so two scans can share one file. Any sqlite/OS error degrades to
    "no cache" with one stderr warning - a cache must never fail a scan."""

    def __init__(self, path=None):
        self.path = path
        self.lock = threading.RLock()
        self.db = None
        self.degraded = False
        self._warned = False
        self._pending = 0
        self.stats = {"hit": {}, "miss": {}}
        if path:
            try:
                parent = os.path.dirname(os.path.abspath(path))
                made_parent = not os.path.isdir(parent)
                os.makedirs(parent, exist_ok=True)
                if made_parent:
                    os.chmod(parent, 0o700)
                self.db = sqlite3.connect(path, timeout=30, check_same_thread=False)
                os.chmod(path, 0o600)
                with self.lock:
                    self.db.execute("PRAGMA journal_mode=WAL;")
                    self.db.execute("PRAGMA busy_timeout=30000;")
                    self._ensure_schema()
                    self.db.commit()
                for suffix in ("-wal", "-shm"):
                    try:
                        os.chmod(path + suffix, 0o600)
                    except OSError:
                        pass
            except (OSError, sqlite3.Error) as exc:
                self._degrade("cannot use cache %s (%s)" % (path, exc))

    def _ensure_schema(self):
        self.db.execute(
            "CREATE TABLE IF NOT EXISTS media_cache (path TEXT NOT NULL, size INTEGER NOT NULL, "
            "mtime_ns INTEGER NOT NULL, ctime_ns INTEGER NOT NULL DEFAULT 0, "
            "ino INTEGER NOT NULL DEFAULT 0, dev INTEGER NOT NULL DEFAULT 0, "
            "versions TEXT NOT NULL DEFAULT '', key TEXT NOT NULL DEFAULT '', "
            "value TEXT NOT NULL, PRIMARY KEY (path, versions, key))")
        cols = {r[1] for r in self.db.execute("PRAGMA table_info(media_cache)")}
        for col in ("ctime_ns", "ino", "dev"):
            if col not in cols:
                self.db.execute("ALTER TABLE media_cache ADD COLUMN %s INTEGER NOT NULL DEFAULT 0" % col)

    def _warn(self, msg):
        if not self._warned:
            self._warned = True
            print("shared cache warning: %s - continuing without cache" % msg, file=sys.stderr)

    def _degrade(self, msg):
        """Drop the database (already holding the lock, or single-threaded init):
        every later call is a miss/no-op with no further warnings."""
        self._warn(msg)
        try:
            if self.db is not None:
                self.db.close()
        except sqlite3.Error:
            pass
        finally:
            self.db = None
            self.degraded = True

    @staticmethod
    def _flat_versions(versions):
        merged = dict(versions or {})
        merged["_shared_cache"] = SHARED_CACHE_VERSION
        return json.dumps(merged, sort_keys=True)

    @staticmethod
    def _stat_tuple(st):
        return (st.st_size, st.st_mtime_ns, getattr(st, "st_ctime_ns", 0),
                getattr(st, "st_ino", 0), getattr(st, "st_dev", 0))

    def _count(self, kind, key):
        self.stats[kind][key] = self.stats[kind].get(key, 0) + 1

    def get(self, path, key, versions=None):
        """The cached value, or None (miss: absent, file changed, or versions differ)."""
        real = os.path.realpath(path)
        try:
            st = os.stat(real)
        except OSError:
            with self.lock:
                self._count("miss", key)
            return None
        with self.lock:
            if self.db is None:
                self._count("miss", key)
                return None
            try:
                row = self.db.execute(
                    "SELECT size, mtime_ns, ctime_ns, ino, dev, value FROM media_cache "
                    "WHERE path=? AND versions=? AND key=?",
                    (real, self._flat_versions(versions), key)).fetchone()
            except sqlite3.Error as exc:
                self._degrade("read failed (%s)" % exc)
                self._count("miss", key)
                return None
        if row is None or tuple(row[:5]) != self._stat_tuple(st):
            with self.lock:
                self._count("miss", key)
            return None
        try:
            value = json.loads(row[5])
        except ValueError:
            with self.lock:
                self._count("miss", key)
            return None
        with self.lock:
            self._count("hit", key)
        return value

    def put(self, path, key, value, versions=None, min_age_s=0):
        """Store `value` for the file's current stat. Returns True when stored;
        False when the file is young (younger than RACY_WINDOW_S or `min_age_s`,
        i.e. still syncing/extracting), missing, or the cache is disabled or
        degraded. Young files are read but never stored."""
        if self.db is None:
            return False
        try:
            st0 = os.stat(os.path.realpath(path))
        except OSError:
            return False
        return self.put_if_unchanged(path, key, value, versions, st0, min_age_s)

    def put_if_unchanged(self, path, key, value, versions, st0, min_age_s=0):
        """Store `value` against `st0`, but only when a fresh stat still matches
        it (size, mtime_ns, ctime_ns, ino, dev): a file that changed while it
        was being hashed/read is never cached (TOCTOU). Returns True if stored."""
        real = os.path.realpath(path)
        try:
            if time.time() - st0.st_mtime < RACY_WINDOW_S:
                return False
            if min_age_s and time.time() - st0.st_mtime < min_age_s:
                return False
            st1 = os.stat(real)
        except OSError:
            return False
        if self._stat_tuple(st1) != self._stat_tuple(st0):
            return False
        try:
            payload = json.dumps(value)
        except (TypeError, ValueError):
            return False
        with self.lock:
            if self.db is None:
                return False
            try:
                self.db.execute(
                    "INSERT OR REPLACE INTO media_cache "
                    "(path, size, mtime_ns, ctime_ns, ino, dev, versions, key, value) "
                    "VALUES (?,?,?,?,?,?,?,?,?)",
                    (real,) + self._stat_tuple(st1) + (self._flat_versions(versions), key, payload))
                self._pending += 1
                if self._pending >= _COMMIT_EVERY:
                    self._commit_locked()
            except sqlite3.Error as exc:
                self._degrade("write failed (%s)" % exc)
                return False
        return True

    def _commit_locked(self):
        self.db.commit()
        self._pending = 0

    def commit(self):
        with self.lock:
            if self.db is None:
                return
            try:
                self._commit_locked()
            except sqlite3.Error as exc:
                self._degrade("commit failed (%s)" % exc)

    def close(self):
        with self.lock:
            if self.db is None:
                return
            try:
                self._commit_locked()
            except sqlite3.Error:
                pass
            try:
                self.db.close()
            except sqlite3.Error:
                pass
            self.db = None

    def prune(self, roots=None):
        """Delete stale rows: entries whose versions predate SHARED_CACHE_VERSION
        and entries whose file is gone (the missing-path sweep is limited to
        `roots` when given, so a temporarily unmounted library is never wiped).
        Runs once per scan; returns the number of rows deleted."""
        with self.lock:
            if self.db is None:
                return 0
            try:
                stale = 0
                for rowid, versions in self.db.execute("SELECT rowid, versions FROM media_cache").fetchall():
                    try:
                        v = json.loads(versions)
                    except ValueError:
                        v = None
                    if not isinstance(v, dict) or v.get("_shared_cache") != SHARED_CACHE_VERSION:
                        self.db.execute("DELETE FROM media_cache WHERE rowid=?", (rowid,))
                        stale += 1
                if roots is not None:
                    prefixes = [os.path.realpath(r) for r in roots]
                else:
                    prefixes = None
                gone = 0
                for (p,) in self.db.execute("SELECT DISTINCT path FROM media_cache").fetchall():
                    if prefixes is not None and not any(p == r or p.startswith(r.rstrip(os.sep) + os.sep) for r in prefixes):
                        continue
                    if not os.path.exists(p):
                        self.db.execute("DELETE FROM media_cache WHERE path=?", (p,))
                        gone += 1
                self._commit_locked()
                return stale + gone
            except sqlite3.Error as exc:
                self._degrade("prune failed (%s)" % exc)
                return 0

    def misses(self, prefix=""):
        """Misses for one key (or key prefix, e.g. 'exiftool')."""
        return sum(n for k, n in self.stats["miss"].items() if k.startswith(prefix))

    def hits(self, prefix=""):
        return sum(n for k, n in self.stats["hit"].items() if k.startswith(prefix))


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def sha256_cached(cache, path, versions=None, min_age_s=0):
    """Content hash, from the shared cache when the file has not changed.

    Young files (younger than RACY_WINDOW_S or `min_age_s`) are always hashed
    but never stored; a file that changed while it was hashed is not stored
    either (the stat is compared before and after the read)."""
    if cache is None:
        return sha256_file(path)
    try:
        st0 = os.stat(os.path.realpath(path))
    except OSError:
        st0 = None
    if st0 is not None:
        got = cache.get(path, "sha256", versions)
        if got is not None:
            return got
    got = sha256_file(path)
    if st0 is not None:
        cache.put_if_unchanged(path, "sha256", got, versions, st0, min_age_s)
    return got


# exiftool always reports these pseudo-tags, but they describe the READING, not the
# content: atime changes on every read, so cached rows must not carry them (a cached
# row would otherwise never equal a fresh one). No scan uses them for decisions.
VOLATILE_TAGS = frozenset({"System:FileAccessDate", "System:FileInodeChangeDate"})


def _stable_row(row):
    return {k: v for k, v in row.items() if k not in VOLATILE_TAGS}


def _exif_key(extra):
    tags = list(extra) if extra is not None else list(EXIF_TAGS)
    return "exiftool:" + hashlib.sha1(json.dumps(tags).encode()).hexdigest()[:12]


def exiftool_json_cached(cache, paths, versions=None, extra=None, min_age_s=0):
    """exiftool_json() with the shared cache in front: only files the cache does not
    know (new, changed, or read with other tool versions) are really re-read.
    Returns {abspath: row} like exiftool_json: every input path gets its own key,
    so a symlink and its target resolve to the same row under both keys.

    Each file is stat'ed before the read and re-stat'ed after: a row for a file
    that changed mid-read - or for a file that is still young - is used but
    never stored."""
    if cache is None:
        return {p: _stable_row(row) for p, row in exiftool_json(paths, extra=extra).items()}
    key = _exif_key(extra)
    if versions is None:
        versions = {"exiftool": exiftool_version() or "unknown"}
    by_real = {}
    for p in paths:
        a = os.path.abspath(p)
        by_real.setdefault(os.path.realpath(p), []).append(a)
    out, miss, st0 = {}, {}, {}
    for real, abspaths in by_real.items():
        row = cache.get(abspaths[0], key, versions)
        if row is None:
            try:
                st0[real] = os.stat(real)
            except OSError:
                continue  # vanished mid-scan: no row, like a direct read would give
            miss[real] = abspaths[0]
        else:
            for a in abspaths:
                out[a] = dict(row)
    if miss:
        rows = exiftool_json(list(miss.values()), extra=extra)
        for real, rep in miss.items():
            row = rows.get(rep)
            if row is None:
                continue
            row = _stable_row(row)
            cache.put_if_unchanged(rep, key, row, versions, st0[real], min_age_s)
            for a in by_real[real]:
                out[a] = dict(row)
    return out