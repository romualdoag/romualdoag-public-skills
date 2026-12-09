"""Image/video similarity with the Python standard library + the ffmpeg binary.

Decoding: ffmpeg turns any photo/video frame (JPEG, HEIC incl. tiled iPhone
grids, PNG, WebP, RAW previews, video) into raw pixels. EXIF orientation and
video rotation are applied by ffmpeg. `-s WxH` is used (not -vf) because tiled
HEIC is assembled by an internal filtergraph that rejects -vf.

Hashes (64-bit): dHash (gradient) and pHash (32x32 DCT-II, 8x8 low
frequencies, median), following the ImageHash reference algorithms (BSD-2).
Verification: both images resized to a common size, compared tile by tile
(8x8 grid) in RGB - mean absolute difference per tile. "Same content" needs
EVERY tile to match, so crops, edits, filters and burst neighbours fail.
"""
import math
import subprocess

FFMPEG = "ffmpeg"
N = 32
_C = [[math.cos(math.pi * k * (2 * n + 1) / (2 * N)) for n in range(N)] for k in range(8)]


def decode(path, w, h, pix="gray", t=None, video=False):
    """Raw pixels of one frame scaled to w x h (bytes) or None."""
    cmd = [FFMPEG, "-nostdin", "-v", "error", "-threads", "1"]
    if t is not None:
        cmd += ["-ss", f"{t:.3f}"]
    cmd += ["-i", path, "-frames:v", "1", "-sws_flags", "area", "-s", f"{w}x{h}",
            "-pix_fmt", pix, "-f", "rawvideo", "-"]
    try:
        p = subprocess.run(cmd, capture_output=True, timeout=120)
    except subprocess.TimeoutExpired:
        return None
    bpp = 3 if pix == "rgb24" else 1
    return p.stdout if len(p.stdout) == w * h * bpp else None


def phash_from(px):
    rows = [px[y * N:(y + 1) * N] for y in range(N)]
    r1 = [[sum(_C[k][n] * row[n] for n in range(N)) for k in range(8)] for row in rows]
    co = [[sum(_C[k][y] * r1[y][u] for y in range(N)) for u in range(8)] for k in range(8)]
    flat = [v for r in co for v in r]
    srt = sorted(flat)
    med = (srt[31] + srt[32]) / 2
    return sum(1 << i for i, v in enumerate(flat) if v > med)


def dhash_from(px9x8):
    bits, i = 0, 0
    for y in range(8):
        r = px9x8[y * 9:(y + 1) * 9]
        for x in range(8):
            if r[x + 1] > r[x]:
                bits |= 1 << i
            i += 1
    return bits


def variance(px):
    n = len(px)
    m = sum(px) / n
    return sum((v - m) ** 2 for v in px) / n


def ham(a, b):
    return bin(a ^ b).count("1")


def resample(px, w, h, nw, nh):
    """Area-average resample of a gray buffer (used to get 9x8 for dHash from 32x32)."""
    out = bytearray()
    for y in range(nh):
        y0, y1 = y * h / nh, (y + 1) * h / nh
        for x in range(nw):
            x0, x1 = x * w / nw, (x + 1) * w / nw
            s = a = 0.0
            for yy in range(int(y0), min(h, int(-(-y1 // 1)))):
                wy = min(y1, yy + 1) - max(y0, yy)
                for xx in range(int(x0), min(w, int(-(-x1 // 1)))):
                    wx = min(x1, xx + 1) - max(x0, xx)
                    s += px[yy * w + xx] * wx * wy
                    a += wx * wy
            out.append(int(round(s / a)) if a else 0)
    return bytes(out)


def image_hashes(path, t=None):
    """(phash, dhash, variance) of a photo or of a video frame at time t - one decode."""
    g = decode(path, N, N, "gray", t)
    if not g:
        return None
    return phash_from(g), dhash_from(resample(g, N, N, 9, 8)), variance(g)


VIDEO_POINTS = (0.1, 0.3, 0.5, 0.7, 0.9)


def video_hashes(path, duration):
    """pHash of frames at fixed fractions of the duration (black/flat frames kept,
    flagged by variance so callers can ignore them)."""
    out = []
    for f in VIDEO_POINTS:
        h = image_hashes(path, duration * f if duration else None)
        out.append(h)
    return out


def common_size(dims_a, dims_b, cap=256):
    """Size to compare two images: aspect of the smaller one, long side <= cap."""
    (wa, ha), (wb, hb) = dims_a, dims_b
    w, h = (wa, ha) if wa * ha <= wb * hb else (wb, hb)
    s = min(1.0, cap / max(w, h))
    w2, h2 = max(16, int(round(w * s / 2) * 2)), max(16, int(round(h * s / 2) * 2))
    return w2, h2


def tile_diff(a, b, w, h, grid=8):
    """Per-tile mean absolute RGB difference (0..255). Returns (max, mean, list)."""
    tw, th = w // grid, h // grid
    tiles = []
    for gy in range(grid):
        for gx in range(grid):
            s = n = 0
            for y in range(gy * th, (gy + 1) * th):
                base = (y * w + gx * tw) * 3
                ra, rb = a[base:base + tw * 3], b[base:base + tw * 3]
                s += sum(abs(x - z) for x, z in zip(ra, rb))
                n += len(ra)
            tiles.append(s / n if n else 0)
    return max(tiles), sum(tiles) / len(tiles), tiles


# thresholds from tests/calibrate.py on real photos: same-content variants reached
# max_tile 3.3 / mean 1.9; brightness +6% gave 12 / 11, local edits 56+, crops 41+.
SAME_MAX_TILE = 10.0
SAME_MEAN = 4.0
SAME_PHASH = 6      # pHash bits: crops/geometry changes move it even when tiles look alike


def decode_window(path, start, length, w, h, pix="rgb24"):
    """EVERY frame of [start, start+length] (native frame rate, no resampling - the exact
    counterpart frame must not be skipped), scaled to w x h, in one ffmpeg run."""
    cmd = [FFMPEG, "-nostdin", "-v", "error", "-threads", "1", "-ss", f"{max(0.0, start):.3f}",
           "-t", f"{length:.3f}", "-i", path, "-fps_mode", "passthrough", "-sws_flags", "area",
           "-s", f"{w}x{h}", "-pix_fmt", pix, "-f", "rawvideo", "-"]
    try:
        p = subprocess.run(cmd, capture_output=True, timeout=180)
    except subprocess.TimeoutExpired:
        return []
    n = w * h * (3 if pix == "rgb24" else 1)
    return [p.stdout[i:i + n] for i in range(0, len(p.stdout) - n + 1, n)]


def compare_aligned(path_a, path_b, dims_a, dims_b, t_a, t_b, slack=0.6):
    """Video frame of A at t_a vs the best-aligned frame of B in [t_b - slack, t_b + slack].
    Re-uploads and re-encodes are often shifted by a few frames; a fixed position
    then compares different moments of a shaky phone video."""
    w, h = common_size(dims_a, dims_b)
    a = decode(path_a, w, h, "rgb24", t_a)
    if not a:
        return None
    best = None
    exact = decode(path_b, w, h, "rgb24", t_b)
    for b in ([exact] if exact else []) + decode_window(path_b, t_b - slack, 2 * slack, w, h):
        mx, mean, tiles = tile_diff(a, b, w, h)
        if best is None or (mx, mean) < (best[0], best[1]):
            best = (mx, mean, tiles)
    if best is None:
        return None
    mx, mean, tiles = best
    return {"max_tile": round(mx, 2), "mean": round(mean, 2), "size": f"{w}x{h}",
            "same": mx <= SAME_MAX_TILE and mean <= SAME_MEAN,
            "bad_tiles": sum(1 for t in tiles if t > SAME_MAX_TILE),
            "variance": variance(a[::3])}


def compare_frames(path_a, path_b, dims_a, dims_b, t_a=None, t_b=None):
    """Tile comparison of two images (or two video frames). Returns dict or None."""
    w, h = common_size(dims_a, dims_b)
    a = decode(path_a, w, h, "rgb24", t_a)
    b = decode(path_b, w, h, "rgb24", t_b)
    if not a or not b:
        return None
    mx, mean, tiles = tile_diff(a, b, w, h)
    return {"max_tile": round(mx, 2), "mean": round(mean, 2), "size": f"{w}x{h}",
            "same": mx <= SAME_MAX_TILE and mean <= SAME_MEAN,
            "bad_tiles": sum(1 for t in tiles if t > SAME_MAX_TILE)}
