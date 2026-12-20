"""Image/video/audio similarity with the Python standard library + the ffmpeg binary.

Decoding (two ffmpeg processes joined by a pipe, see `_decode_cmds`):
  1. decode at NATIVE size and convert to 16-bit RGB with full chroma interpolation
     (any photo/video frame: JPEG, HEIC incl. tiled iPhone grids, PNG, WebP, RAW
     previews, video; EXIF orientation and video rotation applied by ffmpeg);
  2. area-average the RGB picture down to the comparison size.
  Why: a single `ffmpeg -s WxH` run converts and downscales 4:2:0 YUV in one swscale
  step; the chroma plane is then not area-averaged like luma, so a 4:2:0 file
  (camera JPEG, HEIC) and a 4:4:4/RGB copy of the SAME picture differed by up to
  19 per tile on high-frequency colour detail (calibrate.py, testsrc2). Tiled HEIC
  also took a different scaling path than the assembled picture. Two stages give
  every format the same, exact pipeline (identical decodes -> difference 0).

Hashes (64-bit): dHash (gradient) and pHash (32x32 DCT-II, 8x8 low frequencies,
median), following the ImageHash reference algorithms (BSD-2).

Verification: both pictures resized to a common size (long side <= 512 px and <= half
the smaller picture), compared tile by tile (8x8 grid) in RGB - mean absolute and signed
difference per tile.
"Same content" needs EVERY tile to match, so crops, edits, filters and burst
neighbours fail. Still images that pass then get a native-resolution local-detail veto
(local_detail): same-template documents whose digits/amounts differ look identical at
512 px. Videos: every verification point 10..90 % must match at ONE common
time offset (verify_video_frames), and the decoded audio must match too (compare_audio).
Thresholds and margins: references/thresholds.md (tests/calibrate.py).
"""
import array
import math
import operator
import os
import re
import struct
import subprocess
import sys
import tempfile
import threading

FFMPEG = "ffmpeg"
FFPROBE = "ffprobe"
N = 32
_C = [[math.cos(math.pi * k * (2 * n + 1) / (2 * N)) for n in range(N)] for k in range(8)]

# stage 1: colour conversion only (no scaling) with exact chroma upsampling;
# stage 2: RGB -> RGB area average (every source pixel weighted by its covered area)
SWS_CONVERT = "accurate_rnd+full_chroma_int+full_chroma_inp+bitexact"
SWS_SCALE = "area+accurate_rnd+full_chroma_int+bitexact"


def _decode_cmds(path, w, h, pix, t=None, length=None, times=False):
    # times=True (videos only): `showinfo` logs each decoded frame's timestamp relative to
    # the seek point. Not for still images: -vf cannot be combined with the filtergraph
    # ffmpeg builds for tiled HEIC.
    one = [FFMPEG, "-nostdin", "-hide_banner", "-nostats", "-loglevel", "info" if times else "error",
           "-threads", "1"]
    if t is not None:
        one += ["-ss", f"{max(0.0, t):.3f}"]
    if length is not None:
        one += ["-t", f"{length:.3f}"]
    one += ["-i", path]
    one += ["-fps_mode", "passthrough"] if length is not None else ["-frames:v", "1"]
    if times:
        one += ["-vf", "showinfo"]
    one += ["-an", "-sws_flags", SWS_CONVERT, "-pix_fmt", "rgb48le", "-c:v", "rawvideo", "-f", "nut", "-"]
    two = [FFMPEG, "-nostdin", "-v", "error", "-threads", "1", "-f", "nut", "-i", "-",
           "-fps_mode", "passthrough", "-sws_flags", SWS_SCALE, "-s", f"{w}x{h}",
           "-pix_fmt", pix, "-f", "rawvideo", "-"]
    return one, two


_PTS = re.compile(r"\bn:\s*\d+\s+pts:\s*-?\d+\s+pts_time:(-?[0-9.]+(?:e[-+]?\d+)?)")


def _run_pipeline(path, w, h, pix, t=None, length=None, timeout=600, times=False):
    """Raw frames (bytes); with times=True (bytes, [absolute time of each frame])."""
    fail = (b"", []) if times else b""
    one, two = _decode_cmds(path, w, h, pix, t, length, times)
    # stage-1 log goes to a file, not a pipe: nobody drains it while p2 runs
    log = tempfile.TemporaryFile() if times else subprocess.DEVNULL
    try:
        try:
            p1 = subprocess.Popen(one, stdout=subprocess.PIPE, stderr=log)
        except OSError:
            return fail
        try:
            p2 = subprocess.Popen(two, stdin=p1.stdout, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        except OSError:
            p1.kill()
            p1.wait()
            return fail
        p1.stdout.close()  # p2 owns the read end; p1 gets SIGPIPE if p2 exits
        try:
            out, _ = p2.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            p2.kill()
            p1.kill()
            p2.communicate()
            p1.wait()
            return fail
        p1.wait()
        if p1.returncode != 0 or p2.returncode != 0:
            return fail
        if not times:
            return out
        log.seek(0)
        t0 = max(0.0, t) if t is not None else 0.0
        ts = [t0 + float(m.group(1)) for m in _PTS.finditer(log.read().decode("utf-8", "replace"))]
        return out, ts
    finally:
        if times:
            log.close()


def decode(path, w, h, pix="gray", t=None, video=False):
    """Raw pixels of one frame scaled to w x h (bytes) or None."""
    out = _run_pipeline(path, w, h, pix, t)
    bpp = 3 if pix == "rgb24" else 1
    return out if len(out) == w * h * bpp else None


def decode_timed(path, w, h, t, pix="rgb24"):
    """First video frame at or after t: (pixels, its time in seconds) or (None, None)."""
    out, ts = _run_pipeline(path, w, h, pix, t, times=True)
    n = w * h * (3 if pix == "rgb24" else 1)
    if len(out) != n or not ts:   # showinfo may also log the frame after (-frames:v stops later)
        return None, None
    return out, ts[0]


# ------------------------------------------------------------------ batched video sampling (#480)
# One ffmpeg decode pass per file selects all frames the verification points
# need (`select` + `showinfo`).  Pipeline count is independent of the video
# length / number of points, while the selected frames keep the exact
# two-stage native RGB48 -> area-average pixel path of the per-point decoders.
_SHOWINFO_FRAME = re.compile(r"\bn:\s*\d+\s+pts:\s*(-?\d+)\s+pts_time:")
_SHOWINFO_TB = re.compile(r"time_base:\s*(\d+)/(\d+)")


def _fmt_sec(x):
    return format(max(0.0, x), ".6f")


def _run_select_pipeline(path, w, h, expr, timeout=600):
    """Selected raw rgb24 frames (+ [(pts_ticks, actual_seconds)]) or None.

    Stage 1 decodes once with `select='expr',showinfo` at native size (RGB48);
    stage 2 area-averages the selected frames to w x h exactly as the
    per-point decoders do.  None on any decode/parse problem (caller falls
    back to the point-by-point path)."""
    one = [FFMPEG, "-nostdin", "-hide_banner", "-nostats", "-loglevel", "info",
           "-threads", "1", "-i", path, "-fps_mode", "passthrough",
           "-vf", "select='%s',showinfo" % expr, "-an",
           "-sws_flags", SWS_CONVERT, "-pix_fmt", "rgb48le", "-c:v", "rawvideo",
           "-f", "nut", "-"]
    two = [FFMPEG, "-nostdin", "-v", "error", "-threads", "1", "-f", "nut", "-i", "-",
           "-fps_mode", "passthrough", "-sws_flags", SWS_SCALE, "-s", f"{w}x{h}",
           "-pix_fmt", "rgb24", "-f", "rawvideo", "-"]
    log = tempfile.TemporaryFile()
    try:
        try:
            p1 = subprocess.Popen(one, stdout=subprocess.PIPE, stderr=log)
        except OSError:
            return None
        try:
            p2 = subprocess.Popen(two, stdin=p1.stdout, stdout=subprocess.PIPE,
                                  stderr=subprocess.DEVNULL)
        except OSError:
            p1.kill()
            p1.wait()
            return None
        p1.stdout.close()
        try:
            out, _ = p2.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            p2.kill()
            p1.kill()
            p2.communicate()
            p1.wait()
            return None
        p1.wait()
        if p1.returncode != 0 or p2.returncode != 0:
            return None
        log.seek(0)
        text = log.read().decode("utf-8", "replace")
        m = _SHOWINFO_TB.search(text)
        if not m:
            return None
        tb_num, tb_den = int(m.group(1)), int(m.group(2))
        if tb_num <= 0 or tb_den <= 0:
            return None
        frm = w * h * 3
        if frm <= 0 or len(out) % frm:
            return None
        frames = [out[i:i + frm] for i in range(0, len(out), frm)]
        pts = [int(x.group(1)) for x in _SHOWINFO_FRAME.finditer(text)]
        if len(pts) != len(frames):
            return None
        info = [(q, q * tb_num / tb_den) for q in pts]
        return frames, info, tb_num, tb_den
    finally:
        log.close()


def _select_expr_first_at(times):
    """select expression: first frame at/after each time (same as -ss/-frames:v 1)."""
    parts = []
    for i, t in enumerate(times):
        x = _fmt_sec(t)
        if i == 0:
            parts.append("gte(t,%s)*(isnan(prev_selected_t)+lt(prev_selected_t,%s))" % (x, x))
        else:
            parts.append("gte(t,%s)*lt(prev_selected_t,%s)" % (x, x))
    return "+".join("min(1,%s)" % p for p in parts)


def _select_expr_intervals(intervals):
    merged = []
    for a, b in sorted(intervals):
        if merged and a <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], b))
        else:
            merged.append((a, b))
    return "+".join("between(t,%s,%s)" % (_fmt_sec(a), _fmt_sec(b)) for a, b in merged)


def _batch_verify_points(path_a, path_b, w, h, pts, dur_a):
    """Pre-extract every point's A frame and B +-slack window in two passes.

    Returns a list shaped like the old per-point `_point_frames` results; an
    entry is None when that point's A frame or B window has no frames (the
    verify loop then reports the same "could not decode frame at X%" it would
    have produced decoding that point alone).  Returns None only if the whole
    batched extraction could not run (caller falls back to the old path).
    """
    times = [dur_a * f for f in pts]
    if not times:
        return []
    # A: one frame per point (first at/after the point), one pipeline.
    expr_a = _select_expr_first_at(times)
    if len(expr_a) > 60000:
        return None
    res_a = _run_select_pipeline(path_a, w, h, expr_a)
    if res_a is None:
        return None
    fa, ia, num_a, den_a = res_a
    ticks_per_s = den_a / num_a

    def seek_ticks(t_raw):
        s = float("%.3f" % max(0.0, t_raw))
        return int(math.floor(s * ticks_per_s + 0.5))

    a_for = []
    for t_raw in times:
        off = seek_ticks(t_raw)
        idx = next((i for i, (q, _t) in enumerate(ia) if q >= off), None)
        if idx is None:
            a_for.append(None)
            continue
        ta = max(0.0, t_raw) + (ia[idx][0] - off) * num_a / den_a
        a_for.append((fa[idx], ta))
    # B: every frame inside [ta-slack, ta+slack] for each point, one pipeline.
    windows = []
    for pi, item in enumerate(a_for):
        if item is None:
            continue
        _a_px, ta = item
        start = max(0.0, ta - ALIGN_SLACK_S)
        length = ta + ALIGN_SLACK_S - start
        qs = float("%.3f" % start)
        ql = float("%.3f" % length)
        end_t = qs + ql
        windows.append((pi, start, length, qs, end_t))
    out = [None] * len(times)
    if not windows:
        return out
    # Expand the selected intervals a little so boundary frames are present;
    # the Python filter below applies the exact per-window rule.
    margin = 0.1
    intervals = []
    for _pi, start, length, qs, end_t in windows:
        lo = max(0.0, qs - margin)
        hi = end_t + margin
        if hi > lo:
            intervals.append((lo, hi))
    expr_b = _select_expr_intervals(intervals)
    if not expr_b or len(expr_b) > 60000:
        return None
    res_b = _run_select_pipeline(path_b, w, h, expr_b)
    if res_b is None:
        return None
    fb, ib, num_b, den_b = res_b
    ticks_b = den_b / num_b
    for pi, start, length, qs, end_t in windows:
        a_px, ta = a_for[pi]
        off = int(math.floor(qs * ticks_b + 0.5))
        cands = []
        ts_abs = []
        for (q, _t), b_px in zip(ib, fb):
            rel = (q - off) * num_b / den_b
            if q >= off and rel < length - 1e-9:
                tb_abs = start + rel
                ts_abs.append(tb_abs)
                cands.append({"lag": tb_abs - ta, "key": None, "b": b_px})
        if not cands:
            out[pi] = None
            continue
        gaps = sorted(y - x for x, y in zip(ts_abs, ts_abs[1:]) if y > x)
        out[pi] = {"a": a_px, "t": ta, "cands": cands,
                   "frame_s": gaps[len(gaps) // 2] if gaps else None}
    return out

def _batch_enabled():
    return os.environ.get("MEDIA_DEDUP_NO_BATCH") != "1"


# ------------------------------------------------------------------ report thumbnails
# report.html thumbnails used to run a separate single-step `ffmpeg -vf scale`
# command. That path differed from the verify pipeline: chroma/scaling noise (up to
# 24 levels on high-frequency detail) and, worse, any -vf breaks the filtergraph
# ffmpeg builds for tiled (iPhone grid) HEIC, while the two-stage pipeline below
# decodes it (card D02a). Thumbnails now go through the same decode helper as
# hashing and verification, so the user reviews the picture that was compared.
THUMB_WIDTH = 240     # default thumbnail width; height follows the displayed aspect
THUMB_JPEG_Q = "2"    # mjpeg quality of report thumbnails (detail: mean ~0.75, max ~21)
# Bump when the thumbnail pipeline changes (decode flags, scaling, encoder):
# scan.py hashes this into the thumbnail filename so a re-scan never reuses a
# thumbnail made by an older pipeline (stale-cache review of another picture).
# 3: atomic write via temp file + os.replace (pre-#266 crashes could leave a
# truncated JPEG that later scans reused as if it were complete, P14).
THUMB_VERSION = "3"


def native_size(path, t=None):
    """Displayed (w, h) of one frame, or None if it cannot be decoded.

    Decodes one frame at native size to PNG with the stage-1 flags and NO -vf, so
    EXIF orientation, tiled HEIC grids and display-matrix rotation are applied by
    the decoder exactly as in the verify pipeline. Only the first 33 bytes (the
    PNG header carrying width/height) are read; the encoder is then stopped
    instead of piping - and holding in memory - a whole native-size PNG for 24
    bytes of dimensions. ffprobe cannot do this: it reports coded dimensions and
    exposes neither EXIF orientation nor the rotation side data on every build."""
    cmd = [FFMPEG, "-nostdin", "-hide_banner", "-nostats", "-loglevel", "error", "-threads", "1"]
    if t is not None:
        cmd += ["-ss", f"{max(0.0, t):.3f}"]
    cmd += ["-i", path, "-frames:v", "1", "-an", "-sws_flags", SWS_CONVERT,
            "-pix_fmt", "rgb24", "-c:v", "png", "-f", "image2pipe", "-"]
    try:
        p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    except OSError:
        return None
    stop = threading.Timer(600, p.kill)
    try:
        stop.start()
        assert p.stdout is not None  # stdout=PIPE above
        try:
            head = p.stdout.read(33)
        except OSError:
            head = b""
    finally:
        try:
            p.stdout.close()
        except OSError:
            pass
        try:
            p.kill()
        except OSError:
            pass
        p.wait()
        stop.cancel()
    # PNG signature (8) + IHDR chunk: length (4) + "IHDR" (4) + width/height (4 BE each)
    if len(head) < 33 or head[:8] != b"\x89PNG\r\n\x1a\n" or head[12:16] != b"IHDR":
        return None
    w, h = struct.unpack(">II", head[16:24])
    return (w, h) if w > 0 and h > 0 else None


def thumb_size(dw, dh, width=THUMB_WIDTH):
    """Thumbnail (w, h) preserving the displayed aspect; both dimensions even."""
    return max(2, int(round(width / 2) * 2)), max(2, int(round(dh * width / dw / 2) * 2))


def thumbnail_pixels(path, width=THUMB_WIDTH, t=None):
    """Raw rgb24 pixels of the report thumbnail + its (w, h), or (None, None).

    The size comes from native_size() (what the decoder displays) and the pixels
    from decode() (the exact two-stage verify pipeline), so hash, verify and
    thumbnail cannot disagree on orientation or content. When t is past the end
    (a video shorter than the thumbnail offset) the first frame is used instead."""
    size = native_size(path, t) if t is not None else native_size(path)
    tt = t
    if size is None and t is not None:
        size, tt = native_size(path), None
    if size is None:
        return None, None
    tw, th = thumb_size(*size, width)
    px = decode(path, tw, th, "rgb24", tt)
    return (px, (tw, th)) if px else (None, None)


def write_thumbnail(path, dest, width=THUMB_WIDTH, t=None):
    """Write dest as a JPEG report thumbnail; (w, h) of the thumbnail or None.

    The encoder writes a pid-suffixed temp file in the same folder and only
    os.replace()s it onto the final name on success: a mid-encode ffmpeg
    failure (or crash) never leaves a truncated JPEG that later scans would
    reuse as if it were complete (P14). os.replace is atomic on POSIX and
    Windows and works across the same folder on both."""
    px, size = thumbnail_pixels(path, width, t)
    if not px:
        return None
    tw, th = size
    tmp = "%s.part-%d" % (dest, os.getpid())
    cmd = [FFMPEG, "-nostdin", "-v", "error", "-y", "-f", "rawvideo", "-pix_fmt", "rgb24",
           "-s", f"{tw}x{th}", "-i", "-", "-f", "mjpeg", "-q:v", THUMB_JPEG_Q, tmp]
    try:
        p = subprocess.run(cmd, input=px, capture_output=True, timeout=600)
    except (OSError, subprocess.TimeoutExpired):
        _silent_unlink(tmp)
        return None
    if p.returncode != 0 or not os.path.exists(tmp):
        _silent_unlink(tmp)
        return None
    try:
        os.replace(tmp, dest)
    except OSError:
        _silent_unlink(tmp)
        return None
    return size if os.path.exists(dest) else None


def _silent_unlink(path):
    try:
        os.unlink(path)
    except OSError:
        pass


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


# pHash fingerprint points (candidate search / "related" detection). The pixel
# verification uses the denser verify_points() below.
VIDEO_POINTS = (0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8, 0.9)


def video_hashes(path, duration):
    """pHash of frames at fixed fractions of the duration (black/flat frames kept,
    flagged by variance so callers can ignore them)."""
    out = []
    for f in VIDEO_POINTS:
        h = image_hashes(path, duration * f if duration else None)
        out.append(h)
    return out


# ------------------------------------------------------------------ image verification
COMPARE_CAP = 512   # long side of the comparison size (was 256); also <= half the smaller image


def common_size(dims_a, dims_b, cap=COMPARE_CAP):
    """Size to compare two images: aspect of the smaller one, long side <= cap and at most
    HALF the smaller image's size. Both files are then area-averaged by >= 2x, so the
    resampler a copy was made with (bicubic sharpening, aliasing) and codec noise average
    out; real edits do not, because every metric is a per-tile mean (calibration: resized
    copies dropped from max tile 8.8 / mean 6.0 to 4.2 / 3.0, edits unchanged)."""
    (wa, ha), (wb, hb) = dims_a, dims_b
    w, h = (wa, ha) if wa * ha <= wb * hb else (wb, hb)
    s = min(0.5, cap / max(w, h))
    w2, h2 = max(16, int(round(w * s / 2) * 2)), max(16, int(round(h * s / 2) * 2))
    return w2, h2


def tile_diff(a, b, w, h, grid=8):
    """Per-tile RGB differences (0..255) on an 8x8 grid.
    Returns (max, mean, tiles, bias): `tiles` = mean absolute difference per tile,
    `bias` = largest |signed mean difference| of one colour channel in one tile.
    Codec/resampling noise is zero-mean (bias ~0-3); brightness, colour, B&W and tonal
    edits shift whole tiles one way, which the absolute mean alone can hide."""
    tw, th = w // grid, h // grid
    tiles, bias = [], 0.0
    sub = operator.sub
    for gy in range(grid):
        for gx in range(grid):
            s = n = 0
            sc = [0, 0, 0]
            for y in range(gy * th, (gy + 1) * th):
                base = (y * w + gx * tw) * 3
                ra, rb = a[base:base + tw * 3], b[base:base + tw * 3]
                # map() with C-level sub/abs avoids the generator frame per byte;
                # integer sums (and every derived float) are identical.
                s += sum(map(abs, map(sub, ra, rb)))
                for c in range(3):
                    sc[c] += sum(ra[c::3]) - sum(rb[c::3])
                n += len(ra)
            tiles.append(s / n if n else 0)
            if n:
                bias = max(bias, max(abs(x) for x in sc) / (n / 3))
    return max(tiles), sum(tiles) / len(tiles), tiles, bias


def luma_std(rgb):
    """Standard deviation of BT.601 luma of an rgb24 buffer (0..255 scale)."""
    ys = [(299 * rgb[i] + 587 * rgb[i + 1] + 114 * rgb[i + 2]) / 1000 for i in range(0, len(rgb), 3)]
    return math.sqrt(variance(ys)) if ys else 0.0


# Thresholds at the 512-px comparison size - derivation, numbers and margins in
# references/thresholds.md (tests/calibrate.py, synthetic + real photos/videos).
SAME_MAX_TILE = 10.0
SAME_MEAN = 4.0
SAME_BIAS = 3.0     # max |signed per-tile channel mean| - tonal/colour edits
SAME_PHASH = 6      # pHash bits: crops/geometry changes move it even when tiles look alike
# Card D20: the tile mean is relaxed for very dark still images only (low-light
# re-encodes keep sensor noise that area-averaging does not fully cancel; the
# issue #96 audit saw true 4K-vs-720p pairs at mean 4.02 vs limit 4.0, while the
# closest dark DIFF variants sit at 5.2+). Normal exposures always use SAME_MEAN.
SAME_MEAN_DARK = 4.5   # tile-mean limit when BOTH copies are very dark
DARK_LUMA_MAX = 40.0   # mean BT.601 luma (0..255) below which a copy counts as very dark
# "informative" frame: luma standard deviation >= this (0..255). Below it the frame
# is near-uniform (black, white, a flat wall) and cannot prove that two videos match.
INFORMATIVE_STD = 5.0


def _verdict(mx, mean, tiles, bias, size, limits=None):
    tmax, tmean, tbias = limits or (SAME_MAX_TILE, SAME_MEAN, SAME_BIAS)
    return {"max_tile": round(mx, 2), "mean": round(mean, 2), "bias": round(bias, 2), "size": size,
            "same": mx <= tmax and mean <= tmean and bias <= tbias,
            "bad_tiles": sum(1 for t in tiles if t > tmax)}


def compare_frames(path_a, path_b, dims_a, dims_b, t_a=None, t_b=None):
    """Tile comparison of two images (or two video frames). Returns dict or None.
    Still images (t_a/t_b None) that pass the tiles also go through the native-resolution
    local-detail veto (local_detail_aligned): `local` = its value, `local_size` = the size
    it ran at; above LOCAL_MAX the pair is not "same" (`local_veto` True). Card D20:
    pairs whose tile mean only just misses (<= SAME_MEAN_DARK) still count when both
    copies are very dark (`dark` True), and the veto tries small integer shifts of one
    copy first (`local_aligned` True when the search ran)."""
    w, h = common_size(dims_a, dims_b)
    a = decode(path_a, w, h, "rgb24", t_a)
    b = decode(path_b, w, h, "rgb24", t_b)
    if not a or not b:
        return None
    mx, mean, tiles, bias = tile_diff(a, b, w, h)
    tmean, dark = SAME_MEAN, False
    if (t_a is None and t_b is None and SAME_MEAN < mean <= SAME_MEAN_DARK
            and mx <= SAME_MAX_TILE and bias <= SAME_BIAS
            and _mean_luma(a) <= DARK_LUMA_MAX and _mean_luma(b) <= DARK_LUMA_MAX):
        tmean, dark = SAME_MEAN_DARK, True
    v = _verdict(mx, mean, tiles, bias, f"{w}x{h}", (SAME_MAX_TILE, tmean, SAME_BIAS))
    v["dark"] = dark
    v["local"], v["local_size"], v["local_veto"], v["local_aligned"] = None, None, False, False
    if v["same"] and t_a is None and t_b is None:
        loc = local_detail_aligned(path_a, path_b, dims_a, dims_b)
        if loc is None:      # could not decode at native size: not proven the same
            v["same"] = False
            v["local_veto"] = True
        else:
            v["local"], v["local_size"], v["local_aligned"] = round(loc[0], 2), loc[1], loc[2]
            if loc[0] > LOCAL_MAX:
                v["same"] = False
                v["local_veto"] = True
    return v


def _mean_luma(rgb):
    """Mean BT.601 luma (0..255) of an rgb24 buffer."""
    n = len(rgb) // 3
    if not n:
        return 255.0
    return sum(299 * rgb[i] + 587 * rgb[i + 1] + 114 * rgb[i + 2]
               for i in range(0, len(rgb), 3)) / (1000.0 * n)


# ------------------------------------------------------------------ native-resolution local detail
# Why (card D13, audit A01): the 512-px / 8x8-tile check averages a changed digit away - two
# receipts from one template that differ only in an amount reached max tile 4-6 (limit 10).
# This check looks at the full detail BOTH files hold (the smaller file's native size) in
# small blocks, and is used ONLY to veto "same".
# Robust to a 1-px size difference / sub-pixel shift: a pixel only counts where it lies
# OUTSIDE the 3x3 min..max envelope of the other picture (a shift of <= 1 px or an
# interpolation between neighbours stays inside it; ink where the other copy has none
# within 1 px does not). Codec ringing near edges is absorbed by a tolerance of
# LOCAL_TOL + LOCAL_RANGE_K * (local range of the envelope). Symmetric (both directions).
# Numbers and margins: references/thresholds.md "Local detail".
LOCAL_TOL = 32          # luma levels (0..255) every pixel may leave the envelope by
LOCAL_RANGE_K = 0.5     # + this fraction of the envelope's own range (edges ring more)
LOCAL_BLOCK = 8         # block side (px, native); blocks overlap by half
LOCAL_BORDER = 2        # px ignored at each edge (a 1-px pad/crop changes the outermost row)
LOCAL_MAX = 3.0         # max block mean of the excess; above -> not the same picture
LOCAL_MAX_PIXELS = 16_000_000   # larger pictures are area-averaged to this many pixels


def local_size(dims_a, dims_b, max_pixels=LOCAL_MAX_PIXELS):
    """The smaller picture's own size (its full detail), capped at max_pixels."""
    (wa, ha), (wb, hb) = dims_a, dims_b
    w, h = (wa, ha) if wa * ha <= wb * hb else (wb, hb)
    if w * h > max_pixels:
        s = math.sqrt(max_pixels / (w * h))
        w, h = int(w * s), int(h * s)
    return max(1, w), max(1, h)


def _env(px, w, h, f):
    """3x3 max (f=max) or min (f=min) of a gray buffer, edges replicated (separable)."""
    rows = []
    for y in range(h):
        r = px[y * w:(y + 1) * w]
        rows.append(bytes(map(f, r[:1] + r[:-1], r, r[1:] + r[-1:])))
    out = bytearray()
    for y in range(h):
        out += bytes(map(f, rows[max(0, y - 1)], rows[y], rows[min(h - 1, y + 1)]))
    return bytes(out)


def _excess(a, da, ea, b, db, eb):
    """How far each picture leaves the other's 3x3 envelope beyond the tolerance (0..255)."""
    ka, kb = (db - eb) * LOCAL_RANGE_K + LOCAL_TOL, (da - ea) * LOCAL_RANGE_K + LOCAL_TOL
    return int(max(0, b - da - kb, ea - b - kb, a - db - ka, eb - a - ka))


def local_excess(a, b, w, h, block=LOCAL_BLOCK, border=LOCAL_BORDER):
    """Largest mean excess over all block x block windows (stride block/2, border ignored)
    of two gray buffers of the same size."""
    if w < block + 2 * border or h < block + 2 * border:
        return 0.0
    da, ea, db, eb = _env(a, w, h, max), _env(a, w, h, min), _env(b, w, h, max), _env(b, w, h, min)
    ex = bytes(map(_excess, a, da, ea, b, db, eb))
    c = block // 2
    x0, y0 = border, border
    nx, ny = (w - 2 * border) // c, (h - 2 * border) // c
    cells = []                       # sum of every c x c cell
    for cy in range(ny):
        acc = [0] * nx
        for y in range(y0 + cy * c, y0 + (cy + 1) * c):
            base = y * w + x0
            for cx in range(nx):
                acc[cx] += sum(ex[base + cx * c:base + (cx + 1) * c])
        cells.append(acc)
    best = 0
    for cy in range(ny - 1):
        r0, r1 = cells[cy], cells[cy + 1]
        for cx in range(nx - 1):
            s = r0[cx] + r0[cx + 1] + r1[cx] + r1[cx + 1]
            if s > best:
                best = s
    return best / (block * block)


def local_detail(path_a, path_b, dims_a, dims_b):
    """(local excess, "WxH") of two still images at the smaller one's native size, or None
    when either cannot be decoded."""
    w, h = local_size(dims_a, dims_b)
    a = decode(path_a, w, h, "gray")
    b = decode(path_b, w, h, "gray")
    if not a or not b:
        return None
    return local_excess(a, b, w, h), f"{w}x{h}"


# Card D20: registration search for the veto. Re-saved text screenshots land 1-2 px
# off with resampling blur and JPEG block offset, so the plain excess (3-8 on true
# copies) overlaps the weakest template FPs. Trying the 8 neighbouring integer
# positions of one copy and keeping the best separates them again: the true copy
# drops back under the limit while a changed digit still has no counterpart within
# 1 px anywhere. Only runs when the plain excess already fails, and stops at the
# first position under the limit; still images only (compare_frames gates it).
LOCAL_ALIGN = (-1, 0, 1)   # integer-pixel search offsets in each axis


def _shifted(buf, w, h, dx, dy):
    """Integer translation of a gray buffer with edge replication (C-speed slices)."""
    rows = [buf[y * w:(y + 1) * w] for y in range(h)]
    if dy > 0:
        rows = [rows[0]] * dy + rows[:-dy]
    elif dy < 0:
        rows = rows[-dy:] + [rows[-1]] * (-dy)
    out = bytearray()
    for r in rows:
        if dx > 0:
            out += r[:1] * dx + r[:-dx]
        elif dx < 0:
            out += r[-dx:] + r[-1:] * (-dx)
        else:
            out += r
    return bytes(out)


def local_detail_aligned(path_a, path_b, dims_a, dims_b):
    """(best local excess, "WxH", search ran) of two still images, or None when either
    cannot be decoded. The plain excess first; when it fails, the best of the 8
    neighbouring integer positions of the second copy (early exit under the limit)."""
    w, h = local_size(dims_a, dims_b)
    a = decode(path_a, w, h, "gray")
    b = decode(path_b, w, h, "gray")
    if not a or not b:
        return None
    base = local_excess(a, b, w, h)
    if base <= LOCAL_MAX:
        return base, f"{w}x{h}", False
    best = base
    for dy in LOCAL_ALIGN:
        for dx in LOCAL_ALIGN:
            if dx == 0 and dy == 0:
                continue
            v = local_excess(a, _shifted(b, w, h, dx, dy), w, h)
            if v < best:
                best = v
                if best <= LOCAL_MAX:
                    return best, f"{w}x{h}", True
    return best, f"{w}x{h}", True


# ------------------------------------------------------------------ video verification
VERIFY_FIRST, VERIFY_LAST = 0.10, 0.90
VERIFY_MAX_GAP_S = 5.0      # seconds between verification points on long videos
ALIGN_SLACK_S = 0.6         # time alignment search (+- seconds) for frames AND audio
ALIGN_TOL_FRAMES = 1.0      # every point must match within this many frames of the common offset
MIN_INFORMATIVE_POINTS = 3  # informative points that must match for "same"
# Video-frame thresholds - derivation and margins in references/thresholds.md. Only the
# tonal bias differs from photos: lossy re-encodes of small phone clips shift whole tiles
# (real sample: H.264 CRF 28 up to 3.3, VP9 CRF 40 of a 192x368 clip 5.4), while a
# whole-clip +6 % brightness edit is >= 14 (and fails the mean as well).
VIDEO_MAX_TILE = 10.0
VIDEO_MEAN = 4.0
VIDEO_BIAS = 8.0


def verify_points(duration):
    """Fractions of the duration checked pixel by pixel: 10 %, 20 % ... 90 %, densified
    so that consecutive points are never more than VERIFY_MAX_GAP_S apart."""
    span = (VERIFY_LAST - VERIFY_FIRST) * (duration or 0)
    n = max(9, int(math.ceil(span / VERIFY_MAX_GAP_S)) + 1)
    return [round(VERIFY_FIRST + (VERIFY_LAST - VERIFY_FIRST) * i / (n - 1), 6) for i in range(n)]


def decode_window(path, start, length, w, h, pix="rgb24", times=False):
    """EVERY frame of [start, start+length] (native frame rate, no resampling - the exact
    counterpart frame must not be skipped), scaled to w x h, in one pipeline.
    times=True -> (frames, absolute time of each frame)."""
    res = _run_pipeline(path, w, h, pix, start, length, times=times)
    out = res[0] if times else res
    n = w * h * (3 if pix == "rgb24" else 1)
    frames = [out[i:i + n] for i in range(0, len(out) - n + 1, n)]
    if not times:
        return frames
    ts = res[1]
    # frames reach the output in decode order; a filter may log one frame the muxer drops
    return (frames, ts[:len(frames)]) if len(ts) >= len(frames) else ([], [])


def _video_key(mx, mean, bias):
    """Worst value/threshold ratio of a frame pair (<= 1: the frames match)."""
    return max(mx / VIDEO_MAX_TILE, mean / VIDEO_MEAN, bias / VIDEO_BIAS)


def _point_frames(path_a, path_b, w, h, t_a, slack=ALIGN_SLACK_S):
    """A's frame at t_a and EVERY frame of B within +-slack of A's frame time,
    with lag but WITHOUT tile metrics (they are measured lazily by _measure_cand
    when verification actually needs them). None if decoding fails."""
    a, ta = decode_timed(path_a, w, h, t_a)
    if a is None:
        return None
    start = max(0.0, ta - slack)
    frames, ts = decode_window(path_b, start, ta + slack - start, w, h, times=True)
    if not frames:
        return None
    cands = [{"lag": tb - ta, "key": None, "b": b} for b, tb in zip(frames, ts)]
    gaps = sorted(y - x for x, y in zip(ts, ts[1:]) if y > x)
    return {"a": a, "t": ta, "cands": cands, "frame_s": gaps[len(gaps) // 2] if gaps else None}


def _measure_cand(cand, a, w, h):
    """Fill a candidate's tile measurements once (same tile_diff as before)."""
    if cand.get("key") is None:
        mx, mean, tiles, bias = tile_diff(a, cand["b"], w, h)
        cand.update({"mx": mx, "mean": mean, "tiles": tiles, "bias": bias,
                     "key": _video_key(mx, mean, bias)})
    return cand


def point_candidates(path_a, path_b, w, h, t_a, slack=ALIGN_SLACK_S):
    """A's frame at t_a and EVERY frame of B within +-slack of A's frame time, each with
    its lag (time in B - time in A) and tile measurements. None if decoding fails."""
    pc = _point_frames(path_a, path_b, w, h, t_a, slack)
    if pc is None:
        return None
    for cand in pc["cands"]:
        _measure_cand(cand, pc["a"], w, h)
    return pc


def _vote_lazy(pc, prior, w, h):
    """_pick_lag's exact result, measuring candidates lazily.

    Among cands with key <= 1 the old code picks min by (|lag - prior|, key);
    without any match it picks min by (key, |lag - prior|). Candidates are
    measured in groups of increasing |lag - prior|: the first group containing a
    match determines the vote (all members of that group are measured so the
    same key/list-order tie-break applies), and later groups are never touched.
    Returns (matched, vote_lag). When matched is False every candidate is
    measured, so the caller can build the exact no-match result/early exit.
    """
    cands = pc["cands"]
    a = pc["a"]
    order = sorted(range(len(cands)), key=lambda i: abs(cands[i]["lag"] - prior))
    pos = 0
    while pos < len(order):
        d = abs(cands[order[pos]]["lag"] - prior)
        end = pos + 1
        while end < len(order) and abs(cands[order[end]]["lag"] - prior) == d:
            end += 1
        grp = order[pos:end]
        for i in grp:
            _measure_cand(cands[i], a, w, h)
        ok = [i for i in grp if cands[i]["key"] <= 1.0]
        if ok:
            return True, cands[min(ok, key=lambda i: cands[i]["key"])]["lag"]
        pos = end
    return False, None


def _pick_lag(cands, prior):
    """Lag this point votes for: among frames that match, the one closest to the prior
    (near-static content matches at many lags - they must not pull the offset); if
    none matches, the best frame."""
    ok = [c for c in cands if c["key"] <= 1.0]
    if ok:
        return min(ok, key=lambda c: (abs(c["lag"] - prior), c["key"]))["lag"]
    return min(cands, key=lambda c: (c["key"], abs(c["lag"] - prior)))["lag"]


def _verify_video_frames_lazy(path_a, path_b, dims_a, dims_b, dur_a, dur_b, prior_lag=0.0,
                               all_points=False):
    """Lazy-candidate implementation of verify_video_frames (same results)."""
    w, h = common_size(dims_a, dims_b)
    pts = verify_points(max(dur_a, dur_b))
    batch = _batch_verify_points(path_a, path_b, w, h, pts, dur_a) \
        if _batch_enabled() else None
    per = []
    for pi, f in enumerate(pts):
        pc = batch[pi] if batch is not None else _point_frames(path_a, path_b, w, h, dur_a * f)
        if pc is None:
            return False, f"could not decode frame at {f * 100:.0f}%", []
        matched, vote_lag = _vote_lazy(pc, prior_lag, w, h)
        cands = pc["cands"]
        if not matched:
            if not all_points:
                # no frame of B anywhere in the window matches: fails at any
                # offset (same early exit as before, exact best metrics)
                best = min(cands, key=lambda c: c["key"])
                return False, (f"frame at {f * 100:.0f}% differs (best aligned max tile {best['mx']:.2f}, "
                               f"mean {best['mean']:.2f}, bias {best['bias']:.2f})"), []
            pc["vote"] = min(cands, key=lambda c: (c["key"], abs(c["lag"] - prior_lag)))["lag"]
        else:
            pc["vote"] = vote_lag
        pc["std_a"] = luma_std(pc["a"])
        per.append((f, pc))
    votes = sorted(pc["vote"] for _, pc in per if pc["std_a"] >= INFORMATIVE_STD) or \
        sorted(pc["vote"] for _, pc in per)
    m = len(votes)
    lag = votes[m // 2] if m % 2 else (votes[m // 2 - 1] + votes[m // 2]) / 2
    fsec = sorted(pc["frame_s"] for _, pc in per if pc["frame_s"]) or [1 / 30.0]
    tol = ALIGN_TOL_FRAMES * fsec[len(fsec) // 2] + 0.002
    details, informative, first_bad = [], 0, None
    for f, pc in per:
        near = [c for c in pc["cands"] if abs(c["lag"] - lag) <= tol]
        if not near:
            r = {"same": False, "max_tile": None, "mean": None, "bias": None, "lag": None,
                 "informative": pc["std_a"] >= INFORMATIVE_STD, "size": f"{w}x{h}", "bad_tiles": None}
            why = f"frame at {f * 100:.0f}%: no frame of the other copy at the common offset {lag:+.3f}s"
        else:
            for cand in near:
                _measure_cand(cand, pc["a"], w, h)
            c = min(near, key=lambda c: c["key"])
            r = _verdict(c["mx"], c["mean"], c["tiles"], c["bias"], f"{w}x{h}",
                         (VIDEO_MAX_TILE, VIDEO_MEAN, VIDEO_BIAS))
            r["lag"] = round(c["lag"], 4)
            r["std_a"], r["std_b"] = round(pc["std_a"], 2), round(luma_std(c["b"]), 2)
            r["informative"] = max(r["std_a"], r["std_b"]) >= INFORMATIVE_STD
            why = (f"frame at {f * 100:.0f}% differs at the common offset {lag:+.3f}s (max tile "
                   f"{r['max_tile']}, mean {r['mean']}, bias {r['bias']})")
        details.append((f, r))
        informative += int(bool(r["informative"]) and r["same"])
        if not r["same"] and first_bad is None:
            first_bad = why
            if not all_points:
                return False, why, details
    if first_bad:
        return False, first_bad, details
    if informative < MIN_INFORMATIVE_POINTS:
        return False, (f"only {informative} informative frame(s) of {len(pts)} - "
                       f"near-uniform video cannot be proven identical"), details
    return True, (f"all {len(pts)} points 10-90% match at offset {lag:+.3f}s "
                  f"({informative} informative)"), details


def _verify_video_frames_eager(path_a, path_b, dims_a, dims_b, dur_a, dur_b, prior_lag=0.0,
                               all_points=False):
    """Pre-#352 eager candidate measurement, kept as the equivalence reference.

    Every candidate in the +-slack window is tile-measured before voting. The
    public verify_video_frames() dispatches here when lazy=False or when the
    equivalence harness sets MEDIA_DEDUP_EAGER=1, so the suite can prove both
    paths return identical (ok, reason, details)."""
    w, h = common_size(dims_a, dims_b)
    pts = verify_points(max(dur_a, dur_b))
    batch = _batch_verify_points(path_a, path_b, w, h, pts, dur_a) \
        if _batch_enabled() else None
    per = []
    for pi, f in enumerate(pts):
        if batch is not None:
            pc = batch[pi]
            for cand in pc["cands"]:
                _measure_cand(cand, pc["a"], w, h)
        else:
            pc = point_candidates(path_a, path_b, w, h, dur_a * f)
        if pc is None:
            return False, f"could not decode frame at {f * 100:.0f}%", []
        if not all_points and min(c["key"] for c in pc["cands"]) > 1.0:
            # no frame of B anywhere in the window matches: fails at any offset
            best = min(pc["cands"], key=lambda c: c["key"])
            return False, (f"frame at {f * 100:.0f}% differs (best aligned max tile {best['mx']:.2f}, "
                           f"mean {best['mean']:.2f}, bias {best['bias']:.2f})"), []
        pc["vote"] = _pick_lag(pc["cands"], prior_lag)
        pc["std_a"] = luma_std(pc["a"])
        per.append((f, pc))
    votes = sorted(pc["vote"] for _, pc in per if pc["std_a"] >= INFORMATIVE_STD) or \
        sorted(pc["vote"] for _, pc in per)
    m = len(votes)
    lag = votes[m // 2] if m % 2 else (votes[m // 2 - 1] + votes[m // 2]) / 2
    fsec = sorted(pc["frame_s"] for _, pc in per if pc["frame_s"]) or [1 / 30.0]
    tol = ALIGN_TOL_FRAMES * fsec[len(fsec) // 2] + 0.002
    details, informative, first_bad = [], 0, None
    for f, pc in per:
        near = [c for c in pc["cands"] if abs(c["lag"] - lag) <= tol]
        if not near:
            r = {"same": False, "max_tile": None, "mean": None, "bias": None, "lag": None,
                 "informative": pc["std_a"] >= INFORMATIVE_STD, "size": f"{w}x{h}", "bad_tiles": None}
            why = f"frame at {f * 100:.0f}%: no frame of the other copy at the common offset {lag:+.3f}s"
        else:
            c = min(near, key=lambda c: c["key"])
            r = _verdict(c["mx"], c["mean"], c["tiles"], c["bias"], f"{w}x{h}",
                         (VIDEO_MAX_TILE, VIDEO_MEAN, VIDEO_BIAS))
            r["lag"] = round(c["lag"], 4)
            r["std_a"], r["std_b"] = round(pc["std_a"], 2), round(luma_std(c["b"]), 2)
            r["informative"] = max(r["std_a"], r["std_b"]) >= INFORMATIVE_STD
            why = (f"frame at {f * 100:.0f}% differs at the common offset {lag:+.3f}s (max tile "
                   f"{r['max_tile']}, mean {r['mean']}, bias {r['bias']})")
        details.append((f, r))
        informative += int(bool(r["informative"]) and r["same"])
        if not r["same"] and first_bad is None:
            first_bad = why
            if not all_points:
                return False, why, details
    if first_bad:
        return False, first_bad, details
    if informative < MIN_INFORMATIVE_POINTS:
        return False, (f"only {informative} informative frame(s) of {len(pts)} - "
                       f"near-uniform video cannot be proven identical"), details
    return True, (f"all {len(pts)} points 10-90% match at offset {lag:+.3f}s "
                  f"({informative} informative)"), details


def verify_video_frames(path_a, path_b, dims_a, dims_b, dur_a, dur_b, prior_lag=0.0,
                        all_points=False, lazy=None):
    """Pixel verification at EVERY point of verify_points() with ONE time offset.

    1. at each point, every frame of B within +-ALIGN_SLACK_S of A's frame is measured;
       the point votes for the lag of its matching frame closest to prior_lag;
    2. the common offset is the MEDIAN vote of the informative points (re-uploads are
       shifted by a constant few frames);
    3. every point must match at that offset +- ALIGN_TOL_FRAMES frame (times from the
       decoder, so variable frame rate is handled); uninformative points too (black
       vs white fails), and at least MIN_INFORMATIVE_POINTS points must be informative.
    Why one offset: with a free +-0.6 s search per point, a near-static clip whose middle
    second was edited still found an unedited frame next to the edit (real calibration).
    Returns (ok, reason, details); details = [(fraction, verdict dict)]. all_points=True
    measures every point without early exit (calibration).

    #352: candidates are measured lazily (only the lag group that decides each
    point's vote and the frames near the common offset are tile-diffed), which is
    result-identical to measuring the whole window. lazy=False (or the harness
    env MEDIA_DEDUP_EAGER=1) runs the eager reference for equivalence checks."""
    if lazy is None:
        lazy = os.environ.get("MEDIA_DEDUP_EAGER") != "1"
    fn = _verify_video_frames_lazy if lazy else _verify_video_frames_eager
    return fn(path_a, path_b, dims_a, dims_b, dur_a, dur_b, prior_lag=prior_lag,
              all_points=all_points)


# ------------------------------------------------------------------ audio
AUDIO_RATE = 8000
AUDIO_FRAME = 160           # 20 ms analysis frames at 8 kHz ...
AUDIO_HOP = 40              # ... every 5 ms: the lag is found to 5 ms (a 20-ms grid left up to
#                             10 ms of misalignment, enough to break window correlations)
AUDIO_SILENT_DB = -50.0     # frame RMS below this (dBFS) counts as silence
AUDIO_SILENCE_HYST_DB = 10.0  # ... and counts as a silence MISMATCH only if the other copy,
#                             gain-matched, is louder than AUDIO_SILENT_DB + this
AUDIO_AUDIBLE_DB = -50.0    # a track whose loudest frame is below this has no sound
AUDIO_WINDOW_S = 2.0        # local check window
AUDIO_FLAT_DB = 1.0         # envelope std below this (dB) -> stationary, NCC meaningless
# thresholds (references/thresholds.md)
AUDIO_SAME_NCC = 0.94       # global envelope correlation at the best lag
AUDIO_SAME_WIN_NCC = 0.85   # every informative 2-s window
AUDIO_SAME_SPEC = 0.08      # max per-window spectral-descriptor distance
AUDIO_SAME_SILENCE = 0.10   # max fraction of frames silent in one copy but not the other
AUDIO_SAME_LEVEL_DB = 4.0   # max 95th-percentile envelope deviation after gain removal


def has_audio_stream(path):
    try:
        p = subprocess.run([FFPROBE, "-v", "error", "-select_streams", "a", "-show_entries",
                            "stream=index", "-of", "csv=p=0", path], capture_output=True, text=True,
                           timeout=120)
    except (OSError, subprocess.TimeoutExpired):
        return False
    return bool(p.stdout.strip())


def decode_audio(path):
    """First audio stream as mono 8 kHz signed 16-bit samples (array 'h') or None."""
    cmd = [FFMPEG, "-nostdin", "-v", "error", "-threads", "1", "-i", path, "-map", "0:a:0", "-vn",
           "-ac", "1", "-ar", str(AUDIO_RATE), "-f", "s16le", "-acodec", "pcm_s16le", "-"]
    try:
        p = subprocess.run(cmd, capture_output=True, timeout=1800)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if p.returncode != 0:
        return None
    a = array.array("h")
    a.frombytes(p.stdout[:len(p.stdout) // 2 * 2])
    if sys.byteorder == "big":
        a.byteswap()
    return a


def audio_features(samples):
    """Per 20-ms frame, every 5 ms: (log RMS dBFS, zero-crossing rate, high-frequency ratio).
    ZCR and HF ratio (energy of the first difference / energy) describe the spectrum,
    so two steady tones of different pitch differ although their envelopes are flat.
    Sliding window sums keep memory O(1) in the number of samples (issue #479):
    each frame's energy, difference energy and zero-crossing count are updated
    by removing the hop that leaves the window and adding the hop that enters,
    with the same integer sums and float formulas as the old prefix arrays."""
    n = len(samples)
    env, zcr, hfr = [], [], []
    fl = AUDIO_FRAME
    hop = AUDIO_HOP
    if n < fl:
        return {"env": env, "zcr": zcr, "hfr": hfr}
    window = list(samples[:fl])
    e = sum(x * x for x in window)
    d = 0
    z = 0
    prev = window[0]
    for x in window[1:]:
        diff = x - prev
        d += diff * diff
        z += (x >= 0) != (prev >= 0)
        prev = x
    pos = fl
    i0 = 0
    while True:
        rms = math.sqrt(e / fl) / 32768.0
        env.append(20 * math.log10(max(rms, 1e-5)))   # floor -100 dBFS: quiet passages count
        zcr.append(z / (fl - 1))                      # pairs inside the frame
        hfr.append(d / (4.0 * e) if e > 0 else 0.0)   # 0..1 (1 = Nyquist tone)
        if i0 + hop + fl > n:
            break
        # drop the leftmost hop: squares of window[0..hop-1], and the diff/edge
        # terms between window[t] and window[t+1] for t = 0..hop-1
        for t in range(hop):
            x = window[t]
            e -= x * x
            y = window[t + 1]
            diff = y - x
            d -= diff * diff
            if (y >= 0) != (x >= 0):
                z -= 1
        new = samples[pos:pos + hop]
        prev = window[-1]
        for x in new:
            e += x * x
            diff = x - prev
            d += diff * diff
            if (x >= 0) != (prev >= 0):
                z += 1
            prev = x
        window = window[hop:] + list(new)
        pos += hop
        i0 += hop
    return {"env": env, "zcr": zcr, "hfr": hfr}


def _ncc(x, y):
    n = len(x)
    if n < 2:
        return None
    mx, my = sum(x) / n, sum(y) / n
    sxy = sum((a - mx) * (b - my) for a, b in zip(x, y))
    sxx = sum((a - mx) ** 2 for a in x)
    syy = sum((b - my) ** 2 for b in y)
    if sxx <= 0 or syy <= 0:
        return None
    return sxy / math.sqrt(sxx * syy)


def _std(x):
    return math.sqrt(variance(x)) if len(x) > 1 else 0.0


def audible(feat):
    return bool(feat and feat["env"]) and max(feat["env"]) >= AUDIO_AUDIBLE_DB


def compare_audio(fa, fb, slack=ALIGN_SLACK_S):
    """Compare two decoded tracks (audio_features). Lag searched within +-slack (same
    window as the video alignment), chosen by envelope correlation. Then, at that lag:
    global envelope NCC, per-2-s-window NCC (windows where both are stationary are
    judged by the spectrum only), silence agreement, spectral descriptors.
    Returns dict with `same` and the measurements."""
    ea, eb = fa["env"], fb["env"]
    fps = AUDIO_RATE / AUDIO_HOP
    max_lag = int(round(slack * fps))

    def at(lag, step=1):
        a0, b0 = max(0, -lag), max(0, lag)
        n = min(len(ea) - a0, len(eb) - b0)
        if n < fps:  # < 1 s of overlap
            return None
        return _ncc(ea[a0:a0 + n:step], eb[b0:b0 + n:step])
    # coarse (20 ms) then fine (5 ms) lag search, both over the whole overlap
    best = (None, 0)
    for lag in range(-max_lag, max_lag + 1, 4):
        c = at(lag, 4)
        if c is not None and (best[0] is None or c > best[0]):
            best = (c, lag)
    coarse = best[1]
    best = (None, coarse)
    for lag in range(max(-max_lag, coarse - 4), min(max_lag, coarse + 4) + 1):
        c = at(lag)
        if c is not None and (best[0] is None or c > best[0]):
            best = (c, lag)
    lag = best[1]
    a0, b0 = max(0, -lag), max(0, lag)
    n = min(len(ea) - a0, len(eb) - b0)
    if n < 1:
        return {"same": False, "why": "no overlapping audio"}
    A = {k: v[a0:a0 + n] for k, v in fa.items()}
    B = {k: v[b0:b0 + n] for k, v in fb.items()}
    flat = _std(A["env"]) < AUDIO_FLAT_DB and _std(B["env"]) < AUDIO_FLAT_DB
    g = best[0] if not flat else None
    sil_a = [x < AUDIO_SILENT_DB for x in A["env"]]
    sil_b = [x < AUDIO_SILENT_DB for x in B["env"]]
    # overall gain (median dB offset A - B over frames audible in both copies)
    both = [k for k in range(n) if not sil_a[k] and not sil_b[k]]
    off = sorted(A["env"][k] - B["env"][k] for k in both)[len(both) // 2] if both else 0.0
    # silence mismatch after gain matching, with hysteresis: a quiet room-noise floor near
    # -50 dBFS crosses the silence threshold under a mere gain change or re-encode
    # (real clip, +4 dB: 38 % of frames flipped); a muted/cut passage is >= 10 dB away
    loud_db = AUDIO_SILENT_DB + AUDIO_SILENCE_HYST_DB
    silence_mismatch = sum(1 for k in range(n)
                           if (A["env"][k] < AUDIO_SILENT_DB and B["env"][k] + off > loud_db)
                           or (B["env"][k] + off < AUDIO_SILENT_DB and A["env"][k] > loud_db)) / n
    win = int(AUDIO_WINDOW_S * fps)
    min_win, max_spec, windows = None, 0.0, 0
    for s in range(0, n - win // 2, win):
        e = min(n, s + win)
        xa, xb = A["env"][s:e], B["env"][s:e]
        loud = [k for k in range(s, e) if not sil_a[k] and not sil_b[k]]
        if len(loud) >= 0.25 * (e - s):
            spec = max(abs(sum(A[f][k] for k in loud) - sum(B[f][k] for k in loud)) / len(loud)
                       for f in ("zcr", "hfr"))
            max_spec = max(max_spec, spec)
        if _std(xa) >= AUDIO_FLAT_DB or _std(xb) >= AUDIO_FLAT_DB:
            c = _ncc(xa, xb)
            c = -1.0 if c is None else c   # one stationary, the other not -> different
            windows += 1
            min_win = c if min_win is None else min(min_win, c)
    # level deviation: after removing the overall gain (median dB offset), how far the two
    # envelopes are apart (95th percentile, frames audible in either copy). Correlation
    # alone misses a quieter second soundtrack mixed in: it fills the pauses (troughs).
    dev = 0.0
    if both:
        either = [k for k in range(n) if not sil_a[k] or not sil_b[k]]
        dd = sorted(abs(A["env"][k] - B["env"][k] - off) for k in either)
        dev = dd[min(len(dd) - 1, int(0.95 * len(dd)))]
    same = (silence_mismatch <= AUDIO_SAME_SILENCE and max_spec <= AUDIO_SAME_SPEC
            and dev <= AUDIO_SAME_LEVEL_DB
            and (g is None or g >= AUDIO_SAME_NCC)
            and (min_win is None or min_win >= AUDIO_SAME_WIN_NCC))
    return {"same": same, "lag_s": round(lag / fps, 3), "ncc": None if g is None else round(g, 4),
            "min_window_ncc": None if min_win is None else round(min_win, 4),
            "windows": windows, "spectral": round(max_spec, 4), "level_dev_db": round(dev, 2),
            "silence_mismatch": round(silence_mismatch, 4)}


def describe_audio_cmp(c):
    return (f"audio ncc {c.get('ncc')}, min window {c.get('min_window_ncc')}, spectral "
            f"{c.get('spectral')}, level dev {c.get('level_dev_db')} dB, silence mismatch {c.get('silence_mismatch')}, lag {c.get('lag_s')}s")
