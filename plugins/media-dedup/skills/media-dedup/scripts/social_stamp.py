#!/usr/bin/env python3
"""SOCIAL-STAMP detection library (issue #263): platform watermarks on videos.

Layered, cheap-first detection of burned-in social-network stamps
(TikTok/Kwai/Reels/...) on video files:

  1. filename + container metadata (ffprobe/exiftool rows, no decode) -> cheap
     candidate signals. Alone they only ever reach `likely`, never `confirmed`.
  2. pixel analysis on sampled frames (ffmpeg -> gray PGM, pure stdlib):
     only the catalog `position` regions plus the last `end_card.seconds`
     are examined. A bright overlay with a dark outline persisting across
     frames, a stamp that changes corners, or a dark outro with a centered
     block are the pixel signals.
  3. tier decision: `confirmed` needs pixel evidence plus a catalog
     platform audited so far (movement, persistence, or an outro with a
     named *verified* platform); anything weaker - metadata only, a lone
     persistent mark of unknown origin (editor watermarks look the same),
     an unverified catalog entry, or movement with no verified platform
     (burned captions move too) - is `likely` at most.

OCR is an OPTIONAL corroboration: when tesseract is installed, burned text
in a hit region is read and matched against the catalog `texts` to name the
platform. Without it the shape/contrast fallback applies and the doctor
(requirements.tsv `tesseract`, level `recommended`) reports it.

Standard library only. Runs under `python3 -I`.
"""
import json
import os
import re
import shutil
import subprocess
import sys

CATALOG_VERSION = 1

# Corner/center regions examined, as (x, y, w, h) fractions of the frame.
# The full frame is never scanned: the catalog says where each network burns
# its stamp, and a text-like overlay anywhere else is out of scope (P5: the
# detector only claims what the catalog describes).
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
BRIGHT_MAX = 0.65    # bright fraction ceiling (a white wall is not a stamp)
ENDCARD_DARK_MEAN = 60.0  # outro background must be this dark on average

OCR_MIN_CHARS = 3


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
    "inshot": "kinemaster|inshot|vn|vivavideo|youcut",
    "vivavideo": "kinemaster|inshot|vn|vivavideo|youcut",
    "youcut": "kinemaster|inshot|vn|vivavideo|youcut",
}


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
    parts, pos, n = [], 2, len(raw)
    while len(parts) < 3:
        while pos < n and chr(raw[pos]).isspace():
            pos += 1
        if raw[pos:pos + 1] == b"#":
            while pos < n and raw[pos:pos + 1] != b"\n":
                pos += 1
            continue
        end = pos
        while end < n and not chr(raw[end]).isspace():
            end += 1
        parts.append(raw[pos:end])
        pos = end
    w, h, mx = int(parts[0]), int(parts[1]), int(parts[2])
    while pos < n and chr(raw[pos]).isspace():
        pos += 1
    if mx != 255:
        raise ValueError("only maxval 255 PGM is supported, got %d" % mx)
    return w, h, raw[pos:pos + w * h]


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


def ocr_available():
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
    """Platforms whose catalog entry is audited and may confirm.

    An entry counts only when its `status` starts with `verified` and it is
    not an editor watermark (an editor mark looks pixel-identical to a
    network stamp, so it never names a platform). Every other entry -
    `unverified`, sources-disagree, editors - caps at `likely` until the
    read-only audit the catalog note and summary.txt promise happens first.
    """
    out = set()
    for s in catalog.get("stamps", []):
        if s.get("class") == "editor_watermark":
            continue
        if str(s.get("status", "")).startswith("verified"):
            out.add(s["platform"])
    return out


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


def decide(sig):
    """Tier a file from its collected signals.

    sig keys: pixel_hits [t], corners [region] (aligned with pixel_hits),
    end_card bool, filename [(platform, pattern)], encoder [str],
    app_res bool, no_camera bool, ocr_platform (platform|None),
    verified_platforms ([platform], optional): the catalog entries audited
    so far (see verified_platforms()); only these can confirm. When the
    caller did not consult the catalog (key absent), any named platform
    counts, except `unknown` itself.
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
        # The reviewer still sees the detected name (context), but only a
        # verified pick can confirm: known is False here, so every return
        # below this point caps the tier at likely.
        platform = picked[0] if picked else (plats[0] if plats else "unknown")
    if sig.get("ocr_platform") == "unknown" and platform == "unknown":
        platform = "unknown"

    hits = list(sig.get("pixel_hits") or [])
    corners = list(sig.get("corners") or [])
    end_card = bool(sig.get("end_card"))
    meta_only = bool(sig.get("filename") or sig.get("encoder")
                     or sig.get("app_res") or sig.get("no_camera"))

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

    moving = len(set(corners)) >= 2 and len(hits) >= 2
    persistent = distinct_hits(hits) >= 2 and not moving
    weak_pixel = bool(hits) and not persistent and not moving

    if moving:
        ev.append("stamp-moves:%s" % "+".join(dict.fromkeys(corners)))
        if known:
            return ("confirmed", platform,
                    "stamp changes corners between frames (movement signature) + platform signal",
                    ev)
        if plats:
            ev.append("warning:unverified-platform:%s" % ",".join(sorted(set(plats))))
        else:
            ev.append("warning:unknown-platform")
        return ("likely", platform,
                "stamp moves corners but names no verified platform "
                "(burned captions move too: review before quarantine)",
                ev)
    if persistent and known:
        ev.append("stamp-persistent:%s" % "+".join(dict.fromkeys(corners)))
        return ("confirmed", platform,
                "stamp persists across frames + platform signal", ev)
    if end_card and known:
        ev.append("end-card")
        return ("confirmed", platform,
                "platform outro card + platform signal", ev)
    if persistent or end_card:
        if persistent:
            ev.append("stamp-persistent:%s" % "+".join(dict.fromkeys(corners)))
        if end_card:
            ev.append("end-card")
        if plats:
            ev.append("warning:unverified-platform:%s" % ",".join(sorted(set(plats))))
            return ("likely", platform,
                    "stamp-like overlay names an unverified catalog entry "
                    "(read-only audit pending: never confirmed without it)",
                    ev)
        ev.append("warning:could-be-editor-watermark")
        return ("likely", platform,
                "stamp-like overlay of unknown origin (could be an editor "
                "watermark: never confirmed without a network template)",
                ev)
    if weak_pixel and known:
        ev.append("stamp-weak-single-frame")
        return ("likely", platform,
                "single-frame stamp hint + platform signal", ev)
    if meta_only:
        return ("likely", platform,
                "downloader/metadata signals only (no pixel confirmation)",
                ev or ["metadata-only"])
    return ("none", "unknown", "no social-stamp signals", [])


def sample_times(duration):
    """Frame instants: spread over the body plus the end-card window."""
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
    print(__doc__)
    sys.exit(0)
