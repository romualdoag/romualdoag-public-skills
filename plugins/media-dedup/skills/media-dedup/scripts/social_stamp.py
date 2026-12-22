#!/usr/bin/env python3
"""SOCIAL-STAMP detection library (issues #263, #542): platform watermarks on videos.

Layered, cheap-first detection of burned-in social-network stamps
(TikTok/Kwai/...) on video files:

  1. filename + container metadata (ffprobe/exiftool rows, no decode) -> cheap
     candidate signals. Alone they only ever reach `likely`, never `confirmed`.
  2. pixel wordmark search: the catalog carries small grayscale PGM wordmark
     templates rendered from open-source bold fonts (TikTok Liberation Sans
     Bold, Kwai Noto Sans Bold; never a logo image). ffmpeg's `find_rect`
     filter searches each template in the catalog corners on 5 frames at
     360 px width over the per-pixel min(R,G,B) plane (white text stays
     visible on yellow; score lower = better). A wordmark found in at
     least two frames at or below the network's measured `cut` confirms a
     `supported` network; one frame or the uncertain band is `likely`; an
     `experimental` network is `likely` at most; `name-only` entries have no
     templates.
  3. legacy shape/contrast fallback (`analyze_frame`): only used when the
     ffmpeg build lacks `find_rect` (GPL builds have it; the doctor checks
     `ffmpeg-find_rect`). It can never `confirm` - at most `likely`.
  4. tier decision: `confirmed` needs the wordmark evidence above plus a
     `supported` network. Metadata only, editor watermarks/screen recordings
     (separate label) and weak pixel marks are `likely` at most.
     `no-camera-tags` alone never lists a video (#541): a second independent
     signal (filename, encoder, app resolution with another signal, OCR) is
     required.

OCR is an OPTIONAL corroboration: when tesseract is installed, burned text
in a hit region can add evidence. Nothing here requires tesseract.

Standard library only. Runs under `python3 -I`.
"""
import json
import os
import re
import shutil
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import medialib as ml  # noqa: E402

CATALOG_VERSION = 1

# Corner/center regions examined, as (x, y, w, h) fractions of the frame.
REGIONS = {
    "top-left": (0.00, 0.00, 0.34, 0.18),
    "top-right": (0.66, 0.00, 0.34, 0.18),
    "bottom-left": (0.00, 0.78, 0.34, 0.22),
    "bottom-right": (0.66, 0.78, 0.34, 0.22),
    "center-left": (0.00, 0.35, 0.30, 0.30),
    "center": (0.30, 0.35, 0.40, 0.30),
}

BRIGHT = 200   # luma at/above this counts as "stamp white"
DARK = 90      # luma at/below this counts as "outline/shadow"
EDGE_RADIUS = 2  # a bright pixel with a dark pixel this close is text-like

# Hit bars, tuned on synthetic fixtures (see tests/test_social_stamp.py) with
# a wide margin towards false negatives: real scenes vary far more than the
# fixtures, and the card prefers a missed stamp over a wrong quarantine.
DENSITY_MIN = 0.004   # text-like edge pixels / region pixels
BRIGHT_MIN = 0.004    # bright fraction floor (ignores noise specks)
BRIGHT_MAX = 0.65     # bright fraction ceiling (a white wall is not a stamp)
ENDCARD_DARK_MEAN = 60.0  # outro background must be this dark on average

# Wordmark search constants (#542): 360 px wide frame, 5 body frames, search
# only inside the catalog corners. mipmaps=2: the default 3 misses small word
# marks on busy backgrounds at this resolution (measured, see DEVLOG).
# The multi-branch find_rect filter graph can segfault intermittently on
# ffmpeg 8.0.x (SIGSEGV, no output); a few retries make the scan reliable
# (the failure is a process crash, not a timer, so retries are cheap).
SEARCH_WIDTH = 360
SEARCH_FRAMES = 5
SEARCH_TIME_FRACTIONS = (0.08, 0.30, 0.50, 0.70, 0.92)
FIND_RECT_MIPMAPS = 2
FIND_RECT_ATTEMPTS = 6

OCR_MIN_CHARS = 3

_FIND_RECT_AVAILABLE = None

_FIND_RECT_LINE = re.compile(
    r"\[find_rect@([A-Za-z0-9_]+) @[^\]]*\]\s+Found at n=(\d+)\s+"
    r"pts_time=([-+\d.]+)\s+x=(-?\d+)\s+y=(-?\d+)\s+with score=([0-9.eE+-]+)")


def load_catalog(path):
    with open(path, encoding="utf-8") as fh:
        cat = json.load(fh)
    if int(cat.get("version", 0)) < CATALOG_VERSION:
        raise ValueError("social_stamps.json version %r is older than %d"
                         % (cat.get("version"), CATALOG_VERSION))
    stamps = cat.get("stamps", [])
    if len(stamps) < 10:
        raise ValueError("social_stamps.json holds only %d stamps" % len(stamps))
    compiled = []
    for rx in cat.get("filename_hints", {}).get("patterns", []):
        try:
            compiled.append(re.compile(rx))
        except re.error as exc:
            raise ValueError("bad filename pattern %r: %s" % (rx, exc))
    cat["_filename_rx"] = compiled
    cat["_template_dir"] = os.path.join(
        os.path.dirname(os.path.abspath(path)),
        cat.get("template_dir", "stamp_templates"))
    return cat


# Downloader/filename fragments that name no platform literally but belong to
# one network's download tooling (a snaptik/ssstik file is a TikTok download).
# Generic downloaders (savefrom, y2mate, fastdl) stay "unknown": they serve
# many networks, so they can never name a platform.
DOWNLOADER_PLATFORM = {
    "snaptik": "tiktok", "ssstik": "tiktok", "musicaldown": "tiktok",
    "tikmate": "tiktok", "snapinsta": "instagram_reels",
    "igram": "instagram_reels",
}

PLATFORM_TOKENS = {
    "tiktok": "tiktok", "douyin": "douyin",
    "kwai": "kwai", "kuaishou": "kuaishou",
    "instagram": "instagram_reels", "reels": "instagram_reels",
    "facebook": "facebook_reels", "youtube": "youtube_shorts",
    "shorts": "youtube_shorts", "snapchat": "snapchat",
    "likee": "likee", "capcut": "capcut",
    "kinemaster": "kinemaster|inshot|vn|vivavideo|youcut",
    "powerdirector": "kinemaster|inshot|vn|vivavideo|youcut",
    "inshot": "kinemaster|inshot|vn|vivavideo|youcut",
    "vivavideo": "kinemaster|inshot|vn|vivavideo|youcut",
    "youcut": "kinemaster|inshot|vn|vivavideo|youcut",
    "screenrecord": "screen_recording", "screen_record": "screen_recording",
    "screen-recording": "screen_recording", "screen recording": "screen_recording",
    "rpreplay": "screen_recording",
}


def stamp_for(catalog, platform):
    for s in catalog.get("stamps", []):
        if s.get("platform") == platform:
            return s
    return None


def supported_platforms(catalog):
    """Platform names whose catalog status is supported (measured cut)."""
    return [s["platform"] for s in catalog.get("stamps", [])
            if s.get("status") == "supported"
            and s.get("class") not in ("editor_watermark", "screen_recording")]


def experimental_platforms(catalog):
    return [s["platform"] for s in catalog.get("stamps", [])
            if s.get("status") == "experimental"
            and s.get("class") not in ("editor_watermark", "screen_recording")]


def name_only_platforms(catalog):
    return [s["platform"] for s in catalog.get("stamps", [])
            if s.get("status") == "name-only"
            and s.get("class") not in ("editor_watermark", "screen_recording")]


def filename_signals(basename, catalog):
    """[(platform, pattern)] guessed from downloader filename patterns.

    The platform guess comes from the catalog platform tokens named in the
    pattern, or from DOWNLOADER_PLATFORM for network-specific downloaders;
    generic patterns (hashes, counters, multi-network tools) yield "unknown".
    """
    hits = []
    plats = {s["platform"]: s["platform"] for s in catalog.get("stamps", [])}
    low = basename.lower()
    for rx in catalog.get("_filename_rx", ()):
        if not rx.search(basename):
            continue
        guess = "unknown"
        frag = (rx.search(basename).group(0) or "").lower()
        for token, plat in PLATFORM_TOKENS.items():
            if token in frag and plat in plats:
                guess = plat
                break
        if guess == "unknown":
            for key, plat in DOWNLOADER_PLATFORM.items():
                if key in frag and plat in plats:
                    guess = plat
                    break
        if guess == "unknown":
            for token, plat in PLATFORM_TOKENS.items():
                if token in low and plat in plats:
                    guess = plat
                    break
        hits.append((guess, rx.pattern))
    return hits


def metadata_signals(meta, width, height, catalog):
    """Cheap container signals from an exiftool row + frame size.

    Returns {"encoder": [...], "app_res": bool, "no_camera": bool}.
    `meta` is a flat exiftool -j row (any key style); missing keys simply
    do not fire (P5: absent metadata is not evidence of anything).
    """
    hints = catalog.get("metadata_hints", {})
    blob = " ".join(str(v) for v in (meta or {}).values())
    enc = [s for s in hints.get("encoder_substrings", []) if s and s in blob]
    app_res = ("%dx%d" % (width, height)) in set(hints.get("app_resolutions", []))
    no_camera = False
    if meta:
        wanted = set(hints.get("no_camera_tags", []))
        present = {n for n in wanted
                   if any(str(v) not in ("", None, 0, "0") for v in [meta.get(k) for k in meta
                                                                      if str(k) == n or str(k).split(":")[-1] == n])}
        no_camera = bool(wanted) and not (wanted & present)
    return {"encoder": enc, "app_res": bool(app_res), "no_camera": bool(no_camera)}


def _parse_pgm(raw):
    """Parse a binary P5 PGM from ffmpeg into (w, h, bytes)."""
    if raw[:2] != b"P5":
        raise ValueError("not a P5 PGM")
    ws = b" \t\r\n\v\f"
    parts, pos, n = [], 2, len(raw)
    while len(parts) < 3:
        while pos < n and raw[pos] in ws:
            pos += 1
        if raw[pos:pos + 1] == b"#":
            while pos < n and raw[pos:pos + 1] != b"\n":
                pos += 1
            continue
        end = pos
        while end < n and raw[end] not in ws:
            end += 1
        parts.append(raw[pos:end])
        pos = end
    w, h, mx = int(parts[0]), int(parts[1]), int(parts[2])
    # Exactly one whitespace separator follows maxval; pixel bytes may be any
    # value (including ASCII whitespace), so never skip a whole run here.
    if pos < n and raw[pos] in ws:
        if raw[pos] == 13 and pos + 1 < n and raw[pos + 1] == 10:
            pos += 2
        else:
            pos += 1
    if mx != 255:
        raise ValueError("only maxval 255 PGM is supported, got %d" % mx)
    return w, h, raw[pos:pos + w * h]


def pgm_dims(path):
    """(width, height) of a P5 PGM file."""
    with open(path, "rb") as fh:
        head = fh.read(256)
    ws = b" \t\r\n\v\f"
    parts, pos = [], 2
    while len(parts) < 2 and pos < len(head):
        while pos < len(head) and head[pos] in ws:
            pos += 1
        end = pos
        while end < len(head) and head[end] not in ws:
            end += 1
        parts.append(head[pos:end])
        pos = end
    if head[:2] != b"P5" or len(parts) < 2:
        raise ValueError("not a P5 PGM: %s" % path)
    return int(parts[0]), int(parts[1])


def template_specs(catalog):
    """Analyzed wordmark templates from the catalog (supported/experimental)."""
    tdir = catalog.get("_template_dir") or ""
    out = []
    for s in catalog.get("stamps", []):
        if s.get("class") in ("editor_watermark", "screen_recording"):
            continue
        status = s.get("status")
        if status not in ("supported", "experimental"):
            continue
        corners = [c for c in (s.get("position") or []) if c in REGIONS]
        if not corners:
            corners = ["top-left"]
        for name in s.get("templates") or []:
            path = os.path.join(tdir, name)
            if not os.path.isfile(path):
                raise ValueError("missing stamp template %s" % path)
            w, h = pgm_dims(path)
            out.append({
                "platform": s["platform"], "status": status,
                "cut": float(s.get("cut", 0.5)),
                "likely_cut": float(s.get("likely_cut", s.get("cut", 0.5))),
                "name": name, "path": path, "w": w, "h": h,
                "corners": corners,
            })
    return out


def find_rect_available():
    """True when this ffmpeg build exposes the GPL `find_rect` filter."""
    global _FIND_RECT_AVAILABLE
    if os.environ.get("MEDIA_DEDUP_NO_FIND_RECT"):
        return False
    if _FIND_RECT_AVAILABLE is None:
        try:
            p = subprocess.run(["ffmpeg", "-hide_banner", "-filters"],
                               capture_output=True, text=True, errors="replace",
                               timeout=30, stdin=subprocess.DEVNULL)
            _FIND_RECT_AVAILABLE = (
                p.returncode == 0 and any(
                    re.search(r"\bfind_rect\b", ln)
                    for ln in (p.stdout or "").splitlines()))
        except (OSError, subprocess.TimeoutExpired):
            _FIND_RECT_AVAILABLE = False
    return _FIND_RECT_AVAILABLE


def extract_gray(src, times, width=320, timeout=300):
    """Decode `times` seconds of `src` to small gray frames.

    Returns [(t, w, h, bytes)] in time order; a timestamp that yields no
    frame is skipped (never fatal: fewer frames just weaken the verdict).
    """
    out = []
    scale = "scale=%d:-2" % width
    for t in times:
        cmd = ["ffmpeg", "-nostdin", "-hide_banner", "-v", "error",
               "-ss", "%.3f" % max(0.0, t), "-i", src,
               "-frames:v", "1", "-vf", scale, "-f", "image2pipe",
               "-vcodec", "pgm", "-"]
        try:
            p = subprocess.run(cmd, capture_output=True, timeout=timeout,
                               stdin=subprocess.DEVNULL)
        except (OSError, subprocess.TimeoutExpired):
            continue
        if p.returncode != 0 or not p.stdout:
            continue
        try:
            w, h, px = _parse_pgm(p.stdout)
        except ValueError:
            continue
        if len(px) < w * h:
            continue
        out.append((t, w, h, px[:w * h]))
    return out


def _region_box(frac, w, h):
    fx, fy, fw, fh = frac
    x0, y0 = int(fx * w), int(fy * h)
    return x0, y0, max(1, int(fw * w)), max(1, int(fh * h))


def analyze_frame(px, w, h):
    """Score every catalog region of one gray frame.

    Returns {region: {"density", "bright_frac", "mean"}} where density is
    the fraction of region pixels that are bright with a dark neighbour
    within EDGE_RADIUS (burned white text with a shadow/outline); bright
    pixels without that pairing (walls, sky, snow) do not count.
    """
    res = {}
    for name, frac in REGIONS.items():
        x0, y0, rw, rh = _region_box(frac, w, h)
        bright = edge = n = 0
        tot = 0
        for y in range(y0, min(y0 + rh, h)):
            base = y * w
            for x in range(x0, min(x0 + rw, w)):
                v = px[base + x]
                tot += v
                n += 1
                if v < BRIGHT:
                    continue
                bright += 1
                found = False
                for dy in range(-EDGE_RADIUS, EDGE_RADIUS + 1):
                    yy = y + dy
                    if yy < 0 or yy >= h:
                        continue
                    for dx in range(-EDGE_RADIUS, EDGE_RADIUS + 1):
                        xx = x + dx
                        if xx < 0 or xx >= w:
                            continue
                        if px[yy * w + xx] <= DARK:
                            found = True
                            break
                    if found:
                        break
                if found:
                    edge += 1
        res[name] = {"density": edge / n if n else 0.0,
                     "bright_frac": bright / n if n else 0.0,
                     "mean": tot / n if n else 0.0}
    return res


def region_hit(score):
    return (score["density"] >= DENSITY_MIN and
            BRIGHT_MIN <= score["bright_frac"] <= BRIGHT_MAX)


def frame_mean(px):
    return sum(px) / len(px) if px else 255.0


def distinct_hits(times, min_gap=1.0):
    """Count hit instants at least min_gap seconds apart (greedy, sorted)."""
    n, last = 0, None
    for t in sorted(times):
        if last is None or t - last >= min_gap:
            n += 1
            last = t
    return n


def wordmark_times(duration):
    """5 frame instants spread over the body (or one when duration is unknown)."""
    if not duration or duration <= 0:
        return [0.0]
    vals = []
    for f in SEARCH_TIME_FRACTIONS:
        t = min(max(0.0, duration * f), max(0.0, duration - 0.05))
        vals.append(round(t, 2))
    out = []
    for t in sorted(vals):
        if not out or t > out[-1]:
            out.append(t)
    return out[:SEARCH_FRAMES] or [0.0]


def _branch_name(platform, idx, corner):
    safe = re.sub(r"[^A-Za-z0-9_]", "_", platform)
    return "%s_%d_%s" % (safe, idx, corner.replace("-", "_"))


def search_wordmarks(src, catalog, width=None, height=None, duration=None,
                     specs=None, timeout=180):
    """Run ffmpeg find_rect over 5 frames at 360 px, catalog corners only.

    Returns {platform: {"scores": [...], "corners": [...], "times": [...]}} or
    {} when the filter is unavailable / ffmpeg fails (never raises: a failed
    decode just leaves the video unlisted).
    """
    if not specs:
        specs = template_specs(catalog)
    if not specs or not find_rect_available():
        return {}
    times = wordmark_times(duration)
    if width and height and width > 0 and height > 0:
        scaled_h = max(2, int(round(SEARCH_WIDTH * float(height) / float(width) / 2.0)) * 2)
    else:
        scaled_h = 640
    branches = []
    for si, sp in enumerate(specs):
        for corner in sp["corners"]:
            branches.append({
                "name": _branch_name(sp["platform"], si, corner),
                "platform": sp["platform"], "spec": sp, "corner": corner,
            })
    if not branches:
        return {}
    inputs, parts = [], []
    for i, t in enumerate(times):
        inputs += ["-ss", "%.3f" % t, "-i", src]
        parts.append("[%d:v]trim=end_frame=1,setpts=PTS-STARTPTS,"
                     "scale=%d:-2:flags=area,format=gbrp,"
                     "geq=r='min(r(X,Y),min(g(X,Y),b(X,Y)))':"
                     "g='min(r(X,Y),min(g(X,Y),b(X,Y)))':"
                     "b='min(r(X,Y),min(g(X,Y),b(X,Y)))',extractplanes=g[f%d]"
                     % (i, SEARCH_WIDTH, i))
    if len(times) == 1:
        base = "[f0]"
    else:
        parts.append("".join("[f%d]" % i for i in range(len(times))) +
                     "concat=n=%d:v=1:a=0[base]" % len(times))
        base = "[base]"
    parts.append("%ssplit=%d%s" % (base, len(branches),
                                   "".join("[b%d]" % i for i in range(len(branches)))))
    maps = []
    for i, br in enumerate(branches):
        fx, fy, fw, fh = REGIONS[br["corner"]]
        x0, y0 = int(fx * SEARCH_WIDTH), int(fy * scaled_h)
        x1, y1 = int((fx + fw) * SEARCH_WIDTH), int((fy + fh) * scaled_h)
        x1 = min(SEARCH_WIDTH, max(x1, x0 + br["spec"]["w"]))
        y1 = min(scaled_h, max(y1, y0 + br["spec"]["h"]))
        x1 = max(x1, min(SEARCH_WIDTH, x0 + 1))
        y1 = max(y1, min(scaled_h, y0 + 1))
        parts.append(
            "[b%d]find_rect@%s=object=%s:threshold=1.0:mipmaps=%d:"
            "xmin=%d:ymin=%d:xmax=%d:ymax=%d[o%d]"
            % (i, br["name"], br["spec"]["name"], FIND_RECT_MIPMAPS,
               x0, y0, x1, y1, i))
        maps += ["-map", "[o%d]" % i]
    cmd = ["ffmpeg", "-nostdin", "-hide_banner", "-nostats", "-v", "info"] + \
        inputs + ["-filter_complex", ";".join(parts)] + maps + \
        ["-an", "-sn", "-dn", "-f", "null", "-"]
    env = dict(os.environ)
    env["LC_ALL"] = "C"
    p = None
    for attempt in range(FIND_RECT_ATTEMPTS):
        try:
            p = subprocess.run(cmd, capture_output=True, text=True,
                               errors="replace", timeout=timeout,
                               stdin=subprocess.DEVNULL,
                               cwd=os.path.dirname(specs[0]["path"]), env=env)
        except OSError:
            return {}
        except subprocess.TimeoutExpired:
            p = None
            continue
        if p.returncode == 0:
            break
    if p is None or p.returncode != 0:
        return {}
    raw = {}
    for ln in ((p.stderr or "") + "\n" + (p.stdout or "")).splitlines():
        m = _FIND_RECT_LINE.search(ln)
        if not m:
            continue
        raw.setdefault(m.group(1), {})[int(m.group(2))] = (
            float(m.group(6)), int(m.group(4)), int(m.group(5)))
    if not raw:
        return {}
    out = {}
    for br in branches:
        pl = br["platform"]
        if pl not in out:
            out[pl] = {"scores": [1.0] * len(times),
                       "corners": [None] * len(times), "times": list(times)}
    for br in branches:
        pl = br["platform"]; got = raw.get(br["name"], {})
        for n in range(len(times)):
            if n not in got:
                continue
            sc = float(got[n][0])
            if sc < out[pl]["scores"][n]:
                out[pl]["scores"][n] = sc
                out[pl]["corners"][n] = br["corner"]
    for pl in out:
        out[pl]["scores"] = [round(s, 4) for s in out[pl]["scores"]]
    return out


def evaluate_wordmarks(scores, catalog):
    """Turn raw per-frame scores into per-platform verdict records.

    `confirmed`: a `supported` network has at least two frames at/below its
    measured `cut` (the second-best frame is the score, so one lucky frame
    never confirms). `likely`: one frame only, the uncertain band
    (`cut < score <= likely_cut`) or an `experimental` network below its
    `likely_cut`. `none`: above `likely_cut` (or status `name-only`).
    """
    out = {}
    for platform, res in (scores or {}).items():
        st = stamp_for(catalog, platform)
        if not st or st.get("status") not in ("supported", "experimental"):
            continue
        cut = float(st.get("cut", 0.5))
        likely_cut = float(st.get("likely_cut", cut))
        vals = list(res.get("scores") or [])
        if not vals:
            continue
        srt = sorted(vals)
        best = srt[0]
        second = srt[1] if len(srt) > 1 else None
        frames_at_cut = sum(1 for v in vals if v <= cut)
        frames_at_likely = sum(1 for v in vals if v <= likely_cut)
        if st.get("status") == "supported" and second is not None and second <= cut:
            verdict = "confirmed"
        elif st.get("status") == "supported" and best <= likely_cut:
            verdict = "likely"
        elif st.get("status") == "experimental" and \
                ((second is not None and second <= likely_cut) or best <= likely_cut):
            verdict = "likely"
        else:
            verdict = "none"
        corners = [c for i, c in enumerate(res.get("corners") or [])
                   if c and vals[i] <= (cut if st.get("status") == "supported"
                                        else likely_cut)]
        out[platform] = {
            "status": st.get("status"), "cut": cut, "likely_cut": likely_cut,
            "best": round(best, 4),
            "second": round(second, 4) if second is not None else None,
            "frames": len(vals), "frames_at_cut": frames_at_cut,
            "frames_at_likely": frames_at_likely,
            "hit_corners": corners, "times": list(res.get("times") or []),
            "verdict": verdict,
        }
    return out


def ocr_available():
    if os.environ.get("MEDIA_DEDUP_NO_TESSERACT"):
        return False
    return shutil.which("tesseract") is not None


def ocr_region_text(png_path, timeout=120):
    """Read burned text from a region crop via tesseract, or None.

    Any failure (missing binary, unreadable image, empty output) is None:
    OCR is corroboration only, never a gate (rule 6).
    """
    if not ocr_available():
        return None
    try:
        p = subprocess.run(["tesseract", png_path, "stdout", "--psm", "6"],
                           capture_output=True, text=True, errors="replace",
                           timeout=timeout, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if p.returncode != 0:
        return None
    text = (p.stdout or "").strip()
    return text if len(text) >= OCR_MIN_CHARS else None


def verified_platforms(catalog):
    """Platforms whose catalog entry is supported (measured cut) and may confirm.

    Kept for the legacy shape path: editor/screen-recording classes never
    name a platform. Entries marked experimental or name-only never confirm.
    """
    return set(supported_platforms(catalog))


def ocr_match(text, catalog):
    """Match OCRed text against catalog `texts` -> platform or None.

    Only a literal token names a platform. `<user>`/`<id>`/`<channel>`
    placeholders alone never do: any handle, credit or e-mail burned into
    the picture would otherwise name the first platform whose entry carries
    `@<user>` (rule 4: never invent a label). A handle-ish run with no
    literal token corroborates only as `unknown`, which never confirms.
    CJK entries match literally.
    """
    if not text:
        return None
    low = text.lower()
    for s in catalog.get("stamps", []):
        if s.get("class") == "editor_watermark":
            continue
        for t in s.get("texts", []):
            # A bare `@<user>`-style placeholder names nothing on its own:
            # strip it first so the leftover "@" cannot match any handle.
            lit = re.sub(r"@<[^>]+>", " ", t)
            lit = re.sub(r"<[^>]+>", " ", lit).strip().lower()
            # Token-boundary match: a handle merely containing a platform
            # word (e.g. @tiktokfan) must not name the platform. CJK
            # literals have no word chars, so the guards are no-ops for them.
            if lit and re.search(r"(?<![a-z0-9])" + re.escape(lit) +
                                 r"(?![a-z0-9])", low):
                return s["platform"]
    if re.search(r"@[\w.]{2,}", text):
        return "unknown"
    return None


def _independent_signals(sig):
    """True when a metadata signal independent of no-camera-tags exists.

    #541: `no-camera-tags` alone never lists. Independent signals are a
    downloader file name, a platform-specific encoder hint (generic ffmpeg
    `Lavf` is listed as weak and never counts alone), app resolution **with**
    another signal, or OCR-named text. App resolution alone is not enough;
    no-camera-tags is never one of them.
    """
    fn = bool(sig.get("filename"))
    weak = {str(x).lower() for x in (sig.get("weak_encoder") or [])}
    enc = any(str(e).lower() not in weak for e in (sig.get("encoder") or []))
    named_ocr = sig.get("ocr_platform") not in (None, "unknown")
    if fn or enc or named_ocr:
        return True
    # app_res only counts together with another signal (already false here),
    # so it never makes a video a candidate on its own.
    return False


def decide(sig):
    """Tier a file from its collected signals.

    sig keys: wordmarks (result of evaluate_wordmarks), pixel_hits [t],
    corners [region] (aligned with pixel_hits), end_card bool,
    filename [(platform, pattern)], encoder [str], app_res bool,
    no_camera bool, ocr_platform (platform|None), classes {platform: class},
    verified_platforms ([platform], optional): the catalog entries supported
    so far (see verified_platforms()); only these can confirm in the legacy
    shape path. allow_confirm (optional, default True): False caps every
    result at `likely` (legacy fallback when find_rect is missing).
    Returns (tier, platform, reason, evidence); tier is confirmed|likely|none.
    "none" means: not listed at all.
    """
    plats = [p for p, _ in (sig.get("filename") or []) if p != "unknown"]
    if sig.get("ocr_platform") and sig["ocr_platform"] != "unknown":
        plats.insert(0, sig["ocr_platform"])
    ver = sig.get("verified_platforms")
    if ver is None:
        platform = plats[0] if plats else "unknown"
        known = bool(plats)
    else:
        picked = [p for p in plats if p in ver]
        known = bool(picked)
        platform = picked[0] if picked else (plats[0] if plats else "unknown")
    if sig.get("ocr_platform") == "unknown" and platform == "unknown":
        platform = "unknown"

    hits = list(sig.get("pixel_hits") or [])
    corners = list(sig.get("corners") or [])
    end_card = bool(sig.get("end_card"))
    allow_confirm = sig.get("allow_confirm", True) is not False

    ev = []
    if sig.get("filename"):
        ev.append("filename:" + ",".join(sorted({p for p, _ in sig["filename"]})))
    if sig.get("encoder"):
        ev.append("encoder:" + ",".join(sorted(set(sig["encoder"]))))
    if sig.get("app_res"):
        ev.append("app-resolution")
    if sig.get("no_camera"):
        ev.append("no-camera-tags")
    if sig.get("ocr_platform"):
        ev.append("ocr:" + sig["ocr_platform"])

    # Editor watermarks and screen recordings are a separate label and never
    # confirm, even if a wordmark happens to be visible (a screen recording of
    # someone else's video is not a network download).
    classes = sig.get("classes") or {}
    screen = [p for p in plats if classes.get(p) == "screen_recording"]
    editor = [p for p in plats if classes.get(p) == "editor_watermark"]
    if screen or editor:
        label = "screen-recording" if screen and not editor else "editor-mark"
        ev.append("class:" + label)
        return ("likely", label,
                "editor watermark / screen recording (separate label; "
                "never confirmed as a network download)", ev)

    wm = sig.get("wordmarks") or {}
    confirmed = [(p, info) for p, info in wm.items()
                 if info.get("verdict") == "confirmed"]
    if confirmed and allow_confirm:
        p, info = min(confirmed, key=lambda kv: (
            kv[1].get("second") if kv[1].get("second") is not None else 2.0, kv[0]))
        ev.append("wordmark:%s frames=%d/%d best=%.3f second=%s cut=%.2f"
                  % (p, info.get("frames_at_cut", 0), info.get("frames", 0),
                     info.get("best", 1.0),
                     ("%.3f" % info["second"]) if info.get("second") is not None else "n/a",
                     info.get("cut", 0.5)))
        corroborated = []
        hc = info.get("hit_corners") or []
        if len(set(c for c in hc if c)) >= 2:
            ev.append("corner-changes:" + "+".join(dict.fromkeys(hc)))
            corroborated.append("corner changes")
        if any(fp == p for fp, _ in (sig.get("filename") or [])):
            ev.append("filename-corroborates:" + p)
            corroborated.append("filename")
        if sig.get("ocr_platform") == p:
            corroborated.append("OCR")
        if sig.get("app_res"):
            corroborated.append("app resolution")
        if corroborated:
            ev.append("corroborated:" + ",".join(corroborated))
        reason = ("wordmark found in %d/%d frames at/below cut %.2f"
                  % (info.get("frames_at_cut", 0), info.get("frames", 0),
                     info.get("cut", 0.5)))
        if corroborated:
            reason += " + " + ", ".join(corroborated)
        return ("confirmed", p, reason, ev)

    likelys = [(p, info) for p, info in wm.items()
               if info.get("verdict") in ("likely", "confirmed")]
    if likelys:
        p, info = min(likelys, key=lambda kv: (
            kv[1].get("best") if kv[1].get("best") is not None else 2.0, kv[0]))
        ev.append("wordmark:%s best=%.3f second=%s cut=%.2f likely_cut=%.2f"
                  % (p, info.get("best", 1.0),
                     ("%.3f" % info["second"]) if info.get("second") is not None else "n/a",
                     info.get("cut", 0.5), info.get("likely_cut", 0.5)))
        if info.get("status") == "experimental":
            reason = ("experimental catalog entry (wordmark score %.3f; "
                      "listed as likely, never confirmed)" % info.get("best", 1.0))
        elif info.get("best", 1.0) <= info.get("cut", 0.5):
            reason = ("wordmark seen in only one frame (one lucky frame is "
                      "not enough; likely)")
            ev.append("single-frame-wordmark")
        else:
            reason = ("wordmark score in the uncertain band (likely; not "
                      "enough frames above the measured cut)")
            ev.append("uncertain-band")
        return ("likely", p, reason, ev)

    # ---- legacy shape/contrast path (only when find_rect is unavailable) ----
    moving = len(set(corners)) >= 2 and len(hits) >= 2
    persistent = distinct_hits(hits) >= 2 and not moving
    weak_pixel = bool(hits) and not persistent and not moving

    def cap(tier, why):
        if tier == "confirmed" and not allow_confirm:
            return ("likely", platform,
                    why + " (pixel confirmation unavailable: find_rect missing; likely at most)", ev)
        return (tier, platform, why, ev)

    if moving:
        ev.append("stamp-moves:%s" % "+".join(dict.fromkeys(corners)))
        if known:
            return cap("confirmed", "stamp changes corners between frames (movement signature) + platform signal")
        if plats:
            ev.append("warning:unverified-platform:%s" % ",".join(sorted(set(plats))))
        else:
            ev.append("warning:unknown-platform")
        return ("likely", platform,
                "stamp moves corners but names no verified platform "
                "(burned captions move too: review before quarantine)", ev)
    if persistent and known:
        ev.append("stamp-persistent:%s" % "+".join(dict.fromkeys(corners)))
        return cap("confirmed", "stamp persists across frames + platform signal")
    if end_card and known:
        ev.append("end-card")
        return cap("confirmed", "platform outro card + platform signal")
    if persistent or end_card:
        if persistent:
            ev.append("stamp-persistent:%s" % "+".join(dict.fromkeys(corners)))
        if end_card:
            ev.append("end-card")
        if plats:
            ev.append("warning:unverified-platform:%s" % ",".join(sorted(set(plats))))
            return ("likely", platform,
                    "stamp-like overlay names an unverified catalog entry "
                    "(read-only audit pending: never confirmed without it)", ev)
        ev.append("warning:could-be-editor-watermark")
        return ("likely", platform,
                "stamp-like overlay of unknown origin (could be an editor "
                "watermark: never confirmed without a network template)", ev)
    if weak_pixel and known:
        ev.append("stamp-weak-single-frame")
        return ("likely", platform,
                "single-frame stamp hint + platform signal", ev)
    if _independent_signals(sig):
        return ("likely", platform,
                "downloader/metadata signals only (no pixel confirmation)", ev)
    return ("none", "unknown", "no social-stamp signals", [])


def sample_times(duration):
    """Frame instants for the legacy shape path: body + end-card window."""
    if duration is None or duration <= 0:
        return [0.5]
    body = [duration * f for f in (0.08, 0.30, 0.50, 0.70, 0.92)]
    times = list(body)
    if duration > 3.0:
        times += [duration - 2.2, duration - 1.2, duration - 0.4]
    seen, out = set(), []
    for t in sorted(times):
        key = round(max(0.0, min(t, max(0.0, duration - 0.05))), 2)
        if key not in seen:
            seen.add(key)
            out.append(key)
    return out


def end_card_signal(frames):
    """True when the tail frames look like a platform outro: dark background
    with a centered bright block (CapCut/TikTok end cards)."""
    if len(frames) < 2:
        return False
    tail = frames[-2:]
    for _t, w, h, px in tail:
        if frame_mean(px) > ENDCARD_DARK_MEAN:
            return False
    _t, w, h, px = tail[-1]
    x0, y0, rw, rh = _region_box(REGIONS["center"], w, h)
    bright = n = 0
    for y in range(y0, min(y0 + rh, h)):
        for x in range(x0, min(x0 + rw, w)):
            n += 1
            if px[y * w + x] >= BRIGHT:
                bright += 1
    return (bright / n) >= 0.02 if n else False


if __name__ == "__main__":
    ml.fix_stdio()
    print(__doc__)
    sys.exit(0)
