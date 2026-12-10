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
neighbours fail. Videos: every verification point 10..90 % must match after time
alignment, and the decoded audio must match too (see compare_audio).
Thresholds and margins: references/thresholds.md (tests/calibrate.py).
"""
import array
import math
import subprocess
import sys

FFMPEG = "ffmpeg"
FFPROBE = "ffprobe"
N = 32
_C = [[math.cos(math.pi * k * (2 * n + 1) / (2 * N)) for n in range(N)] for k in range(8)]

# stage 1: colour conversion only (no scaling) with exact chroma upsampling;
# stage 2: RGB -> RGB area average (every source pixel weighted by its covered area)
SWS_CONVERT = "accurate_rnd+full_chroma_int+full_chroma_inp+bitexact"
SWS_SCALE = "area+accurate_rnd+full_chroma_int+bitexact"


def _decode_cmds(path, w, h, pix, t=None, length=None):
    one = [FFMPEG, "-nostdin", "-v", "error", "-threads", "1"]
    if t is not None:
        one += ["-ss", f"{max(0.0, t):.3f}"]
    if length is not None:
        one += ["-t", f"{length:.3f}"]
    one += ["-i", path]
    one += ["-fps_mode", "passthrough"] if length is not None else ["-frames:v", "1"]
    one += ["-an", "-sws_flags", SWS_CONVERT, "-pix_fmt", "rgb48le", "-c:v", "rawvideo", "-f", "nut", "-"]
    two = [FFMPEG, "-nostdin", "-v", "error", "-threads", "1", "-f", "nut", "-i", "-",
           "-fps_mode", "passthrough", "-sws_flags", SWS_SCALE, "-s", f"{w}x{h}",
           "-pix_fmt", pix, "-f", "rawvideo", "-"]
    return one, two


def _run_pipeline(path, w, h, pix, t=None, length=None, timeout=600):
    one, two = _decode_cmds(path, w, h, pix, t, length)
    try:
        p1 = subprocess.Popen(one, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    except OSError:
        return b""
    try:
        p2 = subprocess.Popen(two, stdin=p1.stdout, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    except OSError:
        p1.kill()
        p1.wait()
        return b""
    p1.stdout.close()  # p2 owns the read end; p1 gets SIGPIPE if p2 exits
    try:
        out, _ = p2.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        p2.kill()
        p1.kill()
        p2.communicate()
        p1.wait()
        return b""
    p1.wait()
    if p1.returncode != 0 or p2.returncode != 0:
        return b""
    return out


def decode(path, w, h, pix="gray", t=None, video=False):
    """Raw pixels of one frame scaled to w x h (bytes) or None."""
    out = _run_pipeline(path, w, h, pix, t)
    bpp = 3 if pix == "rgb24" else 1
    return out if len(out) == w * h * bpp else None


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
    for gy in range(grid):
        for gx in range(grid):
            s = n = 0
            sc = [0, 0, 0]
            for y in range(gy * th, (gy + 1) * th):
                base = (y * w + gx * tw) * 3
                ra, rb = a[base:base + tw * 3], b[base:base + tw * 3]
                s += sum(abs(x - z) for x, z in zip(ra, rb))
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
# "informative" frame: luma standard deviation >= this (0..255). Below it the frame
# is near-uniform (black, white, a flat wall) and cannot prove that two videos match.
INFORMATIVE_STD = 5.0


def _verdict(mx, mean, tiles, bias, size):
    return {"max_tile": round(mx, 2), "mean": round(mean, 2), "bias": round(bias, 2), "size": size,
            "same": mx <= SAME_MAX_TILE and mean <= SAME_MEAN and bias <= SAME_BIAS,
            "bad_tiles": sum(1 for t in tiles if t > SAME_MAX_TILE)}


def compare_frames(path_a, path_b, dims_a, dims_b, t_a=None, t_b=None):
    """Tile comparison of two images (or two video frames). Returns dict or None."""
    w, h = common_size(dims_a, dims_b)
    a = decode(path_a, w, h, "rgb24", t_a)
    b = decode(path_b, w, h, "rgb24", t_b)
    if not a or not b:
        return None
    return _verdict(*tile_diff(a, b, w, h), f"{w}x{h}")


# ------------------------------------------------------------------ video verification
VERIFY_FIRST, VERIFY_LAST = 0.10, 0.90
VERIFY_MAX_GAP_S = 5.0      # seconds between verification points on long videos
ALIGN_SLACK_S = 0.6         # time alignment window (+- seconds) for frames AND audio
MIN_INFORMATIVE_POINTS = 3  # informative points that must match for "same"


def verify_points(duration):
    """Fractions of the duration checked pixel by pixel: 10 %, 20 % ... 90 %, densified
    so that consecutive points are never more than VERIFY_MAX_GAP_S apart."""
    span = (VERIFY_LAST - VERIFY_FIRST) * (duration or 0)
    n = max(9, int(math.ceil(span / VERIFY_MAX_GAP_S)) + 1)
    return [round(VERIFY_FIRST + (VERIFY_LAST - VERIFY_FIRST) * i / (n - 1), 6) for i in range(n)]


def decode_window(path, start, length, w, h, pix="rgb24"):
    """EVERY frame of [start, start+length] (native frame rate, no resampling - the exact
    counterpart frame must not be skipped), scaled to w x h, in one pipeline."""
    out = _run_pipeline(path, w, h, pix, start, length)
    n = w * h * (3 if pix == "rgb24" else 1)
    return [out[i:i + n] for i in range(0, len(out) - n + 1, n)]


def compare_aligned(path_a, path_b, dims_a, dims_b, t_a, t_b, slack=ALIGN_SLACK_S):
    """Video frame of A at t_a vs the best-aligned frame of B in [t_b - slack, t_b + slack].
    Re-uploads and re-encodes are often shifted by a few frames; a fixed position
    then compares different moments of a shaky phone video. `informative` is True when
    A's frame or B's best-aligned frame is not near-uniform."""
    w, h = common_size(dims_a, dims_b)
    a = decode(path_a, w, h, "rgb24", t_a)
    if not a:
        return None
    best = None
    exact = decode(path_b, w, h, "rgb24", t_b)
    for b in ([exact] if exact else []) + decode_window(path_b, t_b - slack, 2 * slack, w, h):
        mx, mean, tiles, bias = tile_diff(a, b, w, h)
        key = (max(mx / SAME_MAX_TILE, mean / SAME_MEAN, bias / SAME_BIAS), mx, mean)
        if best is None or key < best[0]:
            best = (key, mx, mean, tiles, bias, b)
    if best is None:
        return None
    _, mx, mean, tiles, bias, b = best
    r = _verdict(mx, mean, tiles, bias, f"{w}x{h}")
    r["std_a"], r["std_b"] = round(luma_std(a), 2), round(luma_std(b), 2)
    r["informative"] = max(r["std_a"], r["std_b"]) >= INFORMATIVE_STD
    return r


def verify_video_frames(path_a, path_b, dims_a, dims_b, dur_a, dur_b):
    """Pixel verification at EVERY point of verify_points(): each point must match after
    time alignment (uninformative points too - black vs white still fails), and at least
    MIN_INFORMATIVE_POINTS informative points must have matched.
    Returns (ok, reason, details)."""
    pts = verify_points(max(dur_a, dur_b))
    details, informative = [], 0
    for f in pts:
        c = compare_aligned(path_a, path_b, dims_a, dims_b, dur_a * f, dur_b * f)
        if not c:
            return False, f"could not decode frame at {f * 100:.0f}%", details
        details.append((f, c))
        if not c["same"]:
            return False, (f"frame at {f * 100:.0f}% differs (best aligned max tile "
                           f"{c['max_tile']}, mean {c['mean']})"), details
        informative += c["informative"]
    if informative < MIN_INFORMATIVE_POINTS:
        return False, (f"only {informative} informative frame(s) of {len(pts)} - "
                       f"near-uniform video cannot be proven identical"), details
    return True, f"all {len(pts)} points 10-90% match ({informative} informative)", details


# ------------------------------------------------------------------ audio
AUDIO_RATE = 8000
AUDIO_FRAME = 160           # 20 ms analysis frames at 8 kHz ...
AUDIO_HOP = 40              # ... every 5 ms: the lag is found to 5 ms (a 20-ms grid left up to
#                             10 ms of misalignment, enough to break window correlations)
AUDIO_SILENT_DB = -50.0     # frame RMS below this (dBFS) counts as silence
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
    Prefix sums keep it linear in the number of samples."""
    n = len(samples)
    sq, dq, zc = [0] * (n + 1), [0] * (n + 1), [0] * (n + 1)
    prev = samples[0] if n else 0
    for i in range(n):
        x = samples[i]
        sq[i + 1] = sq[i] + x * x
        d = x - prev
        dq[i + 1] = dq[i] + d * d
        zc[i + 1] = zc[i] + ((x >= 0) != (prev >= 0))
        prev = x
    env, zcr, hfr = [], [], []
    fl = AUDIO_FRAME
    for i in range(0, n - fl + 1, AUDIO_HOP):
        e = sq[i + fl] - sq[i]
        rms = math.sqrt(e / fl) / 32768.0
        env.append(20 * math.log10(max(rms, 1e-5)))   # floor -100 dBFS: quiet passages count
        zcr.append((zc[i + fl] - zc[i + 1]) / (fl - 1))        # pairs inside the frame
        d = dq[i + fl] - dq[i + 1]
        hfr.append(d / (4.0 * e) if e > 0 else 0.0)            # 0..1 (1 = Nyquist tone)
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
    silence_mismatch = sum(1 for x, y in zip(sil_a, sil_b) if x != y) / n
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
    both = [k for k in range(n) if not sil_a[k] and not sil_b[k]]
    dev = 0.0
    if both:
        off = sorted(A["env"][k] - B["env"][k] for k in both)[len(both) // 2]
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
