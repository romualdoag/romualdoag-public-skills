#!/usr/bin/env python3
"""Opt-in screenshot detection from pixels for media-declutter (#639).

Library module imported by declutter_scan.py; it has no CLI of its own.

Decodes ONE small raw frame with ffmpeg (`-vf scale=160:320` -> rgb24) and
computes the features in pure Python (Python 3.9+ stdlib only). It never
caches frames or features. The scanner calls it only when `--pixels` is on,
after the Live Photo, media-sensitive, placeholder, fresh and keep-veto
filters, and only for non-HEIC/HEIF image units (owner decision: HEIC not
part of a Live Photo is metadata-only). Screen sizes are learned from
marker-confirmed files in the same scan; there is no hard-coded resolution
table. Thresholds are uncalibrated until the DECLUTTER-EVAL card measures
them on a real library; see references/thresholds.md.
"""
import os
import shutil
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import medialib as ml  # noqa: E402

VERSION = "2.0.12"
PROBE_W = 160
PROBE_H = 320
PIXEL_IMAGE_EXT = {"jpg", "jpeg", "png", "webp", "bmp", "tif", "tiff", "gif"}
HEIC_EXT = {"heic", "heif"}
DECODE_TIMEOUT_S = 30

# Uncalibrated thresholds (synthetic smoke calibration only; see
# references/thresholds.md). Conservative on purpose: this tier only adds
# `review` rows with a reason and never raises a row above review by itself.
THRESHOLDS = {
    "min_portrait_aspect": 1.95,
    "top8_coverage_min": 0.78,
    "uniform_rows_min": 0.045,
    "edge_density_min": 0.012,
    "chat_edge_density_min": 0.008,
    "flat_neighbor_ratio_min": 0.45,
    "status_bar_uniform_min": 0.55,
    "chat_layout_min": 0.10,
    "uniform_row_tolerance": 10,
    "hard_edge_luma": 24,
}
PROBE_PIXELS = PROBE_W * PROBE_H


def _ext(path):
    return os.path.splitext(path or "")[1].lower().lstrip(".")


def is_pixel_eligible_path(path):
    """True only for non-HEIC/HEIF image files allowed in pixel probing."""
    ext = _ext(path)
    if ext in HEIC_EXT:
        return False
    return ext in PIXEL_IMAGE_EXT


def find_ffmpeg(env=None):
    env = os.environ if env is None else env
    override = env.get("DECLUTTER_FFMPEG")
    if override is not None:
        if override and os.path.isfile(override) and os.access(override, os.X_OK):
            return override
        return None
    return shutil.which("ffmpeg", path=env.get("PATH"))


def decode_frame(path, ffmpeg=None, timeout=DECODE_TIMEOUT_S):
    """Decode one 160x320 rgb24 frame; returns bytes or None (no cache)."""
    if not is_pixel_eligible_path(path):
        return None
    try:
        if ml.is_placeholder(path):
            return None
    except OSError:
        return None
    ff = ffmpeg or find_ffmpeg()
    if not ff:
        return None
    cmd = [
        ff, "-nostdin", "-hide_banner", "-v", "error", "-threads", "1",
        "-i", os.path.abspath(path), "-frames:v", "1", "-an",
        "-vf", "scale=%d:%d:flags=area" % (PROBE_W, PROBE_H),
        "-f", "rawvideo", "-pix_fmt", "rgb24", "pipe:1",
    ]
    try:
        proc = subprocess.run(
            cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, timeout=timeout)
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0 or len(proc.stdout) != PROBE_PIXELS * 3:
        return None
    return proc.stdout


def extract_features(buf, width=None, height=None, learned_screens=None):
    """Compute pure-Python features from a 160x320 rgb24 buffer.

    learned_screens is an optional collection of (width, height) pairs learned
    from marker-confirmed files during the same scan (no hard-coded table).
    """
    if len(buf) != PROBE_PIXELS * 3:
        raise ValueError("unexpected probe buffer length")
    n = PROBE_PIXELS
    tol_row = THRESHOLDS["uniform_row_tolerance"]
    hard_luma = THRESHOLDS["hard_edge_luma"]

    counts = {}
    luma = [0] * n
    for i in range(n):
        r = buf[3 * i]
        g = buf[3 * i + 1]
        b = buf[3 * i + 2]
        q = ((r >> 4) << 8) | ((g >> 4) << 4) | (b >> 4)
        counts[q] = counts.get(q, 0) + 1
        luma[i] = (54 * r + 183 * g + 19 * b) >> 8
    top = sorted(counts.values(), reverse=True)[:8]
    top8 = sum(top) / float(n)

    uniform_flags = []
    for y in range(PROBE_H):
        base = y * PROBE_W
        rmin = rmax = buf[3 * base]
        gmin = gmax = buf[3 * base + 1]
        bmin = bmax = buf[3 * base + 2]
        for x in range(1, PROBE_W):
            i = 3 * (base + x)
            r = buf[i]
            g = buf[i + 1]
            b = buf[i + 2]
            if r < rmin:
                rmin = r
            elif r > rmax:
                rmax = r
            if g < gmin:
                gmin = g
            elif g > gmax:
                gmax = g
            if b < bmin:
                bmin = b
            elif b > bmax:
                bmax = b
        rng = max(rmax - rmin, gmax - gmin, bmax - bmin)
        uniform_flags.append(rng <= tol_row)
    uniform_rows = sum(1 for v in uniform_flags if v) / float(PROBE_H)

    edge = 0
    flat = 0
    smooth = 0
    grad_sum = 0
    tot = 0
    for y in range(PROBE_H):
        base = y * PROBE_W
        for x in range(PROBE_W):
            val = luma[base + x]
            if x + 1 < PROBE_W:
                d = abs(val - luma[base + x + 1])
                grad_sum += d
                tot += 1
                if d > hard_luma:
                    edge += 1
                elif 0 < d <= 8:
                    smooth += 1
                elif d == 0:
                    flat += 1
            if y + 1 < PROBE_H:
                d = abs(val - luma[base + PROBE_W + x])
                grad_sum += d
                tot += 1
                if d > hard_luma:
                    edge += 1
                elif 0 < d <= 8:
                    smooth += 1
                elif d == 0:
                    flat += 1
    edge_density = edge / float(tot or 1)
    flat_ratio = flat / float(tot or 1)
    smooth_ratio = smooth / float(tot or 1)
    mean_grad = grad_sum / float(tot or 1)

    k = max(1, int(PROBE_H * 0.05))
    top_uni = sum(1 for v in uniform_flags[:k] if v) / float(k)
    bot_uni = sum(1 for v in uniform_flags[-k:] if v) / float(k)
    status_bar = max(top_uni, bot_uni)

    bg_q, bg_count = max(counts.items(), key=lambda kv: (kv[1], -kv[0]))
    bg_frac = bg_count / float(n)

    def is_bg(idx):
        return (((buf[3 * idx] >> 4) << 8)
                | ((buf[3 * idx + 1] >> 4) << 4)
                | (buf[3 * idx + 2] >> 4)) == bg_q

    left_rows = 0
    right_rows = 0
    for y in range(PROBE_H):
        base = y * PROBE_W
        first = last = -1
        non_bg = 0
        for x in range(PROBE_W):
            if not is_bg(base + x):
                if first < 0:
                    first = x
                last = x
                non_bg += 1
        if first < 0 or non_bg < PROBE_W * 0.08:
            continue
        l = first / float(PROBE_W)
        r = (last + 1) / float(PROBE_W)
        if l <= 0.25 and r <= 0.78 and (r - l) >= 0.15:
            left_rows += 1
        if r >= 0.75 and l >= 0.22 and (r - l) >= 0.15:
            right_rows += 1
    chat_left = left_rows / float(PROBE_H)
    chat_right = right_rows / float(PROBE_H)
    chat_layout = min(chat_left, chat_right)

    learned = False
    if width and height and learned_screens:
        try:
            learned = (int(width), int(height)) in learned_screens
        except (TypeError, ValueError):
            learned = False
    aspect = None
    if width and height and width > 0:
        try:
            aspect = round(float(height) / float(width), 3)
        except (TypeError, ValueError, ZeroDivisionError):
            aspect = None
    return {
        "top8_coverage": round(top8, 4),
        "uniform_rows": round(uniform_rows, 4),
        "edge_density": round(edge_density, 4),
        "flat_neighbor_ratio": round(flat_ratio, 4),
        "smooth_gradient_ratio": round(smooth_ratio, 4),
        "mean_gradient": round(mean_grad, 2),
        "status_bar_uniform": round(status_bar, 3),
        "chat_layout": round(chat_layout, 3),
        "chat_left": round(chat_left, 3),
        "chat_right": round(chat_right, 3),
        "background_ratio": round(bg_frac, 3),
        "learned_screen_size": bool(learned),
        "portrait_aspect": aspect,
    }


def classify_features(features, width=None, height=None):
    """Return pixel trigger tokens for a feature dict (empty = no flag).

    A screenshot-like probe needs the original portrait aspect >= 1.95 (when
    dimensions are known), flat UI structure AND real edges (so dark/smooth
    camera photos with smooth gradients are not flagged).
    """
    if not width or not height or width <= 0:
        return []
    try:
        aspect = float(height) / float(width)
    except (TypeError, ValueError, ZeroDivisionError):
        return []
    if aspect < THRESHOLDS["min_portrait_aspect"]:
        return []
    edge = features.get("edge_density", 0.0)
    flat = features.get("flat_neighbor_ratio", 0.0)
    if edge <= 0 or flat < THRESHOLDS["flat_neighbor_ratio_min"]:
        return []
    triggers = []
    if (features.get("chat_layout", 0.0) >= THRESHOLDS["chat_layout_min"]
            and edge >= THRESHOLDS["chat_edge_density_min"]):
        triggers.append("pixel_chat_layout")
    if (features.get("top8_coverage", 0.0) >= THRESHOLDS["top8_coverage_min"]
            and edge >= THRESHOLDS["edge_density_min"]):
        triggers.append("pixel_flat_ui")
    if (features.get("uniform_rows", 0.0) >= THRESHOLDS["uniform_rows_min"]
            and features.get("status_bar_uniform", 0.0)
            >= THRESHOLDS["status_bar_uniform_min"]
            and edge >= THRESHOLDS["edge_density_min"]):
        triggers.append("pixel_ui_bars")
    if not triggers:
        return []
    reasons = ["pixel_screenshot"] + triggers
    if features.get("learned_screen_size"):
        reasons.append("pixel_learned_screen_size")
    return reasons


def detect(path, width=None, height=None, learned_screens=None, ffmpeg=None,
            timeout=DECODE_TIMEOUT_S):
    """Probe one image and return a result dict (never raises on bad input).

    Keys: probed (bool), flagged (bool), reasons (list), features (dict),
    skipped (short reason when not probed).
    """
    empty = {"probed": False, "flagged": False, "reasons": [], "features": {}}
    if not is_pixel_eligible_path(path):
        res = dict(empty)
        res["skipped"] = "ext"
        return res
    if not width or not height or width <= 0:
        res = dict(empty)
        res["skipped"] = "dims"
        return res
    try:
        if float(height) / float(width) < THRESHOLDS["min_portrait_aspect"]:
            res = dict(empty)
            res["skipped"] = "aspect"
            return res
    except (TypeError, ValueError, ZeroDivisionError):
        res = dict(empty)
        res["skipped"] = "dims"
        return res
    ff = ffmpeg or find_ffmpeg()
    if not ff:
        res = dict(empty)
        res["skipped"] = "ffmpeg"
        return res
    buf = decode_frame(path, ff, timeout=timeout)
    if buf is None:
        res = dict(empty)
        res["skipped"] = "decode"
        return res
    features = extract_features(buf, width, height, learned_screens)
    reasons = classify_features(features, width, height)
    return {
        "probed": True,
        "flagged": bool(reasons),
        "reasons": reasons,
        "features": features,
    }
