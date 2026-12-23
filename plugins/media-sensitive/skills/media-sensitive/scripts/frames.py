"""Frame extraction for media-sensitive: ffmpeg/ffprobe only (no Pillow, no OpenCV).

Reads user files, writes only to the temp/out paths it is given.
"""
import json
import os
import re
import subprocess
import sys

FF = ["ffmpeg", "-nostdin", "-hide_banner", "-v", "error", "-y"]
MAX_SIDE = 1024
DENSE_CAP = 600  # max dense sample instants per video (see dense_times; also documented in references/thresholds.md)
EXTRACT_BATCH = 8  # video frames per ffmpeg invocation (S-PERF #215; was 1 spawn/frame)

# Opt-in decode acceleration (S-PERF #215; CPU stays the default). Methods are
# ffmpeg `-hwaccels` names: cuda (NVIDIA, Linux/Windows, needs the driver),
# d3d11va (Windows, any GPU), videotoolbox (macOS, no driver needed).
HWACCEL_CHOICES = ("off", "auto", "cuda", "d3d11va", "videotoolbox")
_AUTO_ORDER = {"win32": ("cuda", "d3d11va"),
               "darwin": ("videotoolbox",)}
_DEFAULT_AUTO_ORDER = ("cuda", "d3d11va", "videotoolbox")
# Test seams (mirroring media-convert's MEDIA_CONVERT_APPLY_FORCE_HW): FORCE_HW
# pretends a backend is reported (no probing); FAIL_HW pretends every hwaccel
# invocation fails, so the explicit-CPU retry is exercisable on GPU-less CI.
FORCE_HW_ENV = "MEDIA_SENSITIVE_FORCE_HW"
FAIL_HW_ENV = "MEDIA_SENSITIVE_FAIL_HW"


class DenseCapExceeded(ValueError):
    pass
GRID_EXT = {"heic", "heif"}  # tiled (grid) images: decode WITHOUT -vf, downscale in a 2nd pass
SCALE = ("scale=w='min(%d,iw)':h='min(%d,ih)':force_original_aspect_ratio=decrease:"
         "force_divisible_by=2" % (MAX_SIDE, MAX_SIDE))


def run(cmd, timeout=600):
    return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)


def probe_duration(path):
    p = run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "json", path], 120)
    try:
        d = float(json.loads(p.stdout)["format"]["duration"])
    except (ValueError, KeyError, TypeError):
        return None
    return d if d > 0 else None


def even_points(duration, n=20):
    """Midpoints of n equal segments (first/last frames are often black or fades)."""
    return [(i + 0.5) * duration / n for i in range(n)]


def dense_times(duration, rate):
    """Uniform midpoints of 1/rate-second slices (rate = samples per second).

    Dense mode replaces the fixed even_points grid so short events in long videos are not
    missed. Raises DenseCapExceeded when the grid would hold more than DENSE_CAP instants:
    the caller must refuse the run (never silently truncate the rate)."""
    if not rate or rate <= 0:
        raise ValueError("--dense needs a positive rate (samples per second), got %r" % (rate,))
    n = max(1, int(round(duration * rate)))
    if n > DENSE_CAP:
        raise DenseCapExceeded(
            "%d dense instants (%.1f s at %g/s) exceed the cap of %d: lower --dense, "
            "use a shorter video, or run the default scene + 20-point sampling" %
            (n, duration, rate, DENSE_CAP))
    return [(i + 0.5) / rate for i in range(n)]


def scene_times(path, threshold=0.3, timeout=3600, hwaccel=None, notes=None):
    """Scene-change instants of a video (pts_time values of select/showinfo hits).

    SKILL.md promises a warning + explicit-CPU retry when hwaccel decode fails,
    and the extract path retries per chunk; scene detection runs before it, so it
    applies the same rule once, up front: a failed hwaccel probe warns
    (hwaccel_fallback) and retries on CPU. A failed CPU probe warns
    (scene_detection_failed), records the miss in `notes` when given (the scan
    passes its unit notes, so the gap stays visible in plan.json instead of
    reading as "no scene changes"), and returns [] (the even-points grid still
    samples the video).
    """
    cmd = ["ffmpeg", "-nostdin", "-hide_banner"] + hwaccel_input_args(hwaccel) + \
        ["-i", path, "-an", "-vf",
         "select='gt(scene,%g)',showinfo" % threshold, "-f", "null", "-"]
    p = run(cmd, timeout)
    if p.returncode != 0 and hwaccel is not None:
        sys.stderr.write("warning: hwaccel_fallback: scene detection with %s failed; "
                         "retried on CPU\n" % hwaccel)
        p = run(["ffmpeg", "-nostdin", "-hide_banner", "-i", path, "-an", "-vf",
                 "select='gt(scene,%g)',showinfo" % threshold, "-f", "null", "-"],
                timeout)
    if p.returncode != 0:
        msg = ("%s: scene detection failed (ffmpeg exit %s); sampled instants "
               "use the even-point grid only" % (os.path.basename(path), p.returncode))
        sys.stderr.write("warning: scene_detection_failed: %s\n" % msg)
        if notes is not None:
            notes.append(msg)
        return []
    return sorted(float(m) for m in re.findall(r"pts_time:([0-9.]+)", p.stderr))


def merge_sample_times(even, scene, duration, window=0.5, cap=60, after_cut=0.08):
    """Union of the even points (always kept) and scene-change instants.
    Scene instants move slightly after the cut, are thinned evenly to `cap`, and are dropped when
    within `window` seconds of an instant already chosen (so a strobe/fast-cut clip cannot flood
    the classifier and nothing is double counted)."""
    sc = [min(s + after_cut, max(duration - 0.05, 0.0)) for s in scene]
    if len(sc) > cap:
        sc = [sc[int(i * len(sc) / cap)] for i in range(cap)]
    chosen = list(even)
    for s in sc:
        if all(abs(s - c) >= window for c in chosen):
            chosen.append(s)
    return sorted(chosen)


def coarse_fine_indices(base_times, merged_times):
    """Split merged sample instants into (coarse, fine) index lists (SENS-EARLY-EXIT #610).

    `coarse` are the base grid instants (even points or --dense) in chronological
    order; `fine` are the scene-change extras merged on top of them. Both lists
    together are exactly `merged_times` (same set, same order per phase), so a
    full pass sees the same instants as before. The scan processes coarse first
    and stops sampling a video once its tier is already `sensitive`; tiers only
    rise, so the final tier is identical.
    """
    base = set(base_times)
    coarse = [i for i, t in enumerate(merged_times) if t in base]
    fine = [i for i, t in enumerate(merged_times) if t not in base]
    return coarse, fine


def normalize_hwaccel(value):
    """Canonical hwaccel key ('off'|'auto'|'cuda'|'d3d11va'|'videotoolbox'). Raises ValueError."""
    key = (value or "").strip().lower()
    if key in HWACCEL_CHOICES:
        return key
    raise ValueError(
        "unknown --hwaccel %r (expected one of: %s)" % (value, "|".join(HWACCEL_CHOICES)))


def hwaccels(ffmpeg="ffmpeg"):
    """Method names from `ffmpeg -hwaccels` (empty set when unreadable)."""
    try:
        p = subprocess.run([ffmpeg, "-hide_banner", "-hwaccels"], capture_output=True,
                           text=True, errors="replace", stdin=subprocess.DEVNULL, timeout=60)
    except OSError:
        return set()
    if p.returncode != 0:
        return set()
    return {ln.strip().split()[0] for ln in p.stdout.splitlines()
            if ln.strip() and not ln.startswith("Hardware")}


def resolve_hwaccel(requested="off", available=(), platform=None):
    """Decode method name or None (CPU). Never raises.

    `available` = ffmpeg -hwaccels output; `auto` picks the first method for
    the OS (CUDA first on Windows/Linux, VideoToolbox on macOS). CPU is the
    default and the only fallback: a missing/unusable backend means CPU, never
    a re-resolved `auto`. The FORCE_HW seam pretends a backend is reported
    (tests on GPU-less CI); the FAIL_HW seam (extract path) pretends it fails.
    """
    forced = (os.environ.get(FORCE_HW_ENV) or "").strip()
    if forced:
        key = normalize_hwaccel(forced)
        if key == "off":
            return None
        if key != "auto":
            return key
        requested = "auto"
    key = normalize_hwaccel(requested)
    if key == "off":
        return None
    have = set(available or ())
    if key == "auto":
        plat = sys.platform if platform is None else platform
        order = _AUTO_ORDER.get(plat, _DEFAULT_AUTO_ORDER)
        for cand in order:
            if cand in have:
                return cand
        return None
    return key if key in have else None


def hwaccel_input_args(method):
    """ffmpeg input args for a resolved decode method ([] = CPU)."""
    return ["-hwaccel", method] if method else []


def extract_image(path, out_png):
    """Decode a still image to a PNG of at most MAX_SIDE. Returns True on success."""
    ext = os.path.splitext(path)[1].lower().lstrip(".")
    if ext in GRID_EXT:
        full = out_png + ".full.png"
        p = run(FF + ["-i", path, "-frames:v", "1", "-an", full], 300)
        if p.returncode != 0 or not os.path.isfile(full):
            # S40: a failed first pass must not leave a partial .full.png behind.
            try:
                if os.path.isfile(full):
                    os.remove(full)
            except OSError:
                pass
            return False
        p = run(FF + ["-i", full, "-frames:v", "1", "-vf", SCALE, out_png], 300)
        os.remove(full)
    else:
        p = run(FF + ["-i", path, "-frames:v", "1", "-an", "-vf", SCALE, out_png], 300)
    if p.returncode != 0 and os.path.isfile(out_png):
        # S40: never leave a partial decode behind (temp-frame audit).
        try:
            os.remove(out_png)
        except OSError:
            pass
    return p.returncode == 0 and os.path.isfile(out_png)


def extract_video_frame(path, t, out_png, hwaccel=None):
    oks, _ = extract_video_frames(path, [t], [out_png], batch=1, hwaccel=hwaccel,
                                  _hw_failed=set())
    return oks[0]


def _extract_chunk(path, times, out_pngs, hwaccel=None, timeout=300):
    """One ffmpeg invocation decoding len(times) frames (one input seek per
    instant, one mapped output per frame, same SCALE filter as the serial
    path, so bytes are identical). Returns per-frame success."""
    cmd = list(FF)
    for t in times:
        cmd += ["-ss", "%.3f" % t] + hwaccel_input_args(hwaccel) + ["-i", path]
    for i, out in enumerate(out_pngs):
        cmd += ["-map", "%d:v" % i, "-frames:v", "1", "-an", "-vf", SCALE, out]
    p = run(cmd, timeout)
    if p.returncode != 0:
        return [False] * len(times)
    return [os.path.isfile(o) and os.path.getsize(o) > 0 for o in out_pngs]


def extract_video_frames(path, times, out_pngs, batch=None, hwaccel=None, timeout=300,
                         _hw_failed=None):
    """Extract one PNG per instant with ceil(n/batch) ffmpeg invocations.

    Returns (oks, fell_back): per-frame success, and whether a failed hwaccel
    chunk was retried on explicit CPU (never a re-resolved `auto`). The
    FAIL_HW seam pretends every hwaccel chunk fails, so the CPU retry is
    exercisable where no GPU exists.

    `_hw_failed` is an optional `set` the caller owns: the first failed hwaccel
    chunk adds `hwaccel` to it and later chunks skip the doomed backend and go
    straight to CPU instead of spawning 2 ffmpeg invocations per chunk (#238:
    one failure already proves the backend unusable for this file).
    """
    n = len(times)
    if n == 0:
        return [], False
    if batch is None:
        batch = EXTRACT_BATCH
    if batch < 1:
        raise ValueError("batch must be >= 1, got %r" % (batch,))
    if len(out_pngs) != n:
        raise ValueError("times (%d) and outputs (%d) must match" % (n, len(out_pngs)))
    skip_hw = hwaccel is not None and _hw_failed is not None and hwaccel in _hw_failed
    oks, fell_back = [False] * n, False
    for start in range(0, n, batch):
        sl = slice(start, start + batch)
        if hwaccel is None or skip_hw:
            chunk_ok = _extract_chunk(path, times[sl], out_pngs[sl], None, timeout)
        else:
            k = min(start + batch, n) - start
            hw_ok = [False] * k if os.environ.get(FAIL_HW_ENV) == "1" \
                else _extract_chunk(path, times[sl], out_pngs[sl], hwaccel, timeout)
            if all(hw_ok):
                chunk_ok = hw_ok
            else:
                cpu_ok = _extract_chunk(path, times[sl], out_pngs[sl], None, timeout)
                if any(c and not h for c, h in zip(cpu_ok, hw_ok)):
                    fell_back = True
                if _hw_failed is not None:
                    _hw_failed.add(hwaccel)
                    skip_hw = True
                chunk_ok = cpu_ok
        oks[sl] = chunk_ok
    return oks, fell_back


def make_thumb(src_png, out_jpg, blur=True, size=256, sigma=10):
    """Thumbnail with MEDIUM blur by default (size 256 + gaussian sigma 10)."""
    vf = "scale=w='min(%d,iw)':h='min(%d,ih)':force_original_aspect_ratio=decrease" % (size, size)
    if blur:
        vf += ",gblur=sigma=%d" % sigma
    p = run(FF + ["-i", src_png, "-frames:v", "1", "-vf", vf, "-q:v", "4", out_jpg], 120)
    return p.returncode == 0 and os.path.isfile(out_jpg)


def export_review_frame(src, t, is_video, dst_jpg, size=384):
    """Export one UNBLURRED low-res frame for the opt-in agent tie-break (S06).

    Longest side is scaled to `size` px, aspect kept. The caller must have the
    user's per-run consent naming the remote provider; the export folder is
    private and must be deleted after the verdicts are merged. Returns True on
    success. Never reads Live Photo/HEIC units (the caller excludes them first).
    """
    vf = ("scale=w='min(iw,%d)':h='min(ih,%d)':force_original_aspect_ratio=decrease:"
          "force_divisible_by=2" % (size, size))
    if is_video:
        cmd = FF + ["-ss", "%.3f" % float(t or 0.0), "-i", src,
               "-frames:v", "1", "-an", "-vf", vf, "-q:v", "4", dst_jpg]
    else:
        cmd = FF + ["-i", src, "-frames:v", "1", "-an", "-vf", vf, "-q:v", "4", dst_jpg]
    p = run(cmd, 300)
    return p.returncode == 0 and os.path.isfile(dst_jpg) and os.path.getsize(dst_jpg) > 0


def raw_rgb(png, width, height, pad_square=False):
    """Decode a PNG to raw rgb24 bytes at width x height. pad_square pads right/bottom with black
    to a square first (NudeNet reference behaviour) so the aspect ratio is kept."""
    vf = raw_rgb_vf(width, height, pad_square)
    p = subprocess.run(["ffmpeg", "-nostdin", "-hide_banner", "-v", "error", "-i", png, "-vf", vf,
                        "-frames:v", "1", "-f", "rawvideo", "-pix_fmt", "rgb24", "-"],
                       capture_output=True, timeout=120)
    if p.returncode != 0 or len(p.stdout) != width * height * 3:
        raise RuntimeError("could not decode frame for the classifier")
    return p.stdout


def raw_rgb_vf(width, height, pad_square=False):
    """ffmpeg -vf chain for one model tensor (shared by raw_rgb and video raw extraction)."""
    vf = ""
    if pad_square:
        vf = "pad=w='max(iw,ih)':h='max(iw,ih)':x=0:y=0:color=black,"
    return vf + "scale=%d:%d:flags=bilinear,format=rgb24" % (width, height)


def probe_geometry(path):
    """(width, height) of the first video stream/image, rotation-aware; None on failure."""
    try:
        p = run(["ffprobe", "-v", "error", "-select_streams", "v:0",
                 "-show_entries", "stream=width,height:stream_tags=rotate:stream_side_data=rotation",
                 "-of", "json", path], 120)
        stream = json.loads(p.stdout or "{}").get("streams", [{}])[0]
        w, h = int(stream["width"]), int(stream["height"])
        if w <= 0 or h <= 0:
            return None
        rot = (stream.get("tags") or {}).get("rotate")
        if rot is None:
            for item in stream.get("side_data_list") or []:
                if "rotation" in item:
                    rot = item["rotation"]
                    break
        try:
            deg = abs(int(round(float(rot)))) % 180 if rot is not None else 0
        except (TypeError, ValueError):
            deg = 0
        if deg == 90:
            w, h = h, w
        return w, h
    except (OSError, subprocess.SubprocessError, ValueError, TypeError, KeyError, IndexError):
        return None


def raw_rgb_native(path):
    """Decode one still image to raw rgb24 bytes at native size: (bytes, width, height).

    One ffmpeg call (no scaling); used by the Catmull-Rom exact resize path
    (#623) which resizes in numpy instead of ffmpeg's bilinear scale filter.
    """
    geom = probe_geometry(path)
    p = subprocess.run(["ffmpeg", "-nostdin", "-hide_banner", "-v", "error", "-i", path,
                        "-frames:v", "1", "-an", "-f", "rawvideo", "-pix_fmt", "rgb24", "-"],
                       capture_output=True, timeout=120)
    if p.returncode != 0:
        raise RuntimeError("could not decode frame for the classifier")
    data = p.stdout
    if geom is not None:
        w, h = geom
        if len(data) == w * h * 3:
            return data, w, h
        if len(data) == h * w * 3:
            return data, h, w
    raise RuntimeError("could not decode frame for the classifier")


def _native_filter(times):
    return ";".join("[%d:v]format=rgb24[o%d]" % (i, i) for i in range(len(times)))


def _extract_native_chunk(path, times, out_prefixes, hwaccel=None, timeout=300):
    """One ffmpeg invocation decoding len(times) native-size RGB frames.

    Used by the Catmull-Rom exact preprocessing path (#623): every chosen frame
    of a video comes out of ONE ffmpeg call (same #601 batching rule), without
    the bilinear scale filter, so numpy can apply the exact filter.
    Returns [(raw_path or None, width, height)].
    """
    geom = probe_geometry(path)
    if geom is None:
        return [(None, 0, 0)] * len(times)
    w, h = geom
    script = out_prefixes[0] + ".native.filter"
    try:
        with open(script, "w", encoding="utf-8") as fh:
            fh.write(_native_filter(times))
        cmd = list(FF)
        for t in times:
            cmd += ["-ss", "%.3f" % t] + hwaccel_input_args(hwaccel) + ["-i", path]
        cmd += [filter_script_flag(), script]
        for i, prefix in enumerate(out_prefixes):
            cmd += ["-map", "[o%d]" % i, "-frames:v", "1", "-an",
                    "-f", "rawvideo", "-pix_fmt", "rgb24", "%s.native.raw" % prefix]
        p = run(cmd, timeout)
    finally:
        try:
            if os.path.isfile(script):
                os.remove(script)
        except OSError:
            pass
    out = []
    for prefix in out_prefixes:
        rp = "%s.native.raw" % prefix
        ok, dims = False, (0, 0)
        if p.returncode == 0 and os.path.isfile(rp):
            size = os.path.getsize(rp)
            if size == w * h * 3:
                ok, dims = True, (w, h)
            elif size == h * w * 3:
                ok, dims = True, (h, w)
        if not ok:
            try:
                if os.path.isfile(rp):
                    os.remove(rp)
            except OSError:
                pass
            rp = None
        out.append((rp, dims[0], dims[1]))
    return out


def extract_video_native_raw(path, times, out_prefixes, batch=None, hwaccel=None,
                             timeout=300, _hw_failed=None):
    """Extract chosen video instants as native-size raw RGB, one ffmpeg call
    per video when the frames fit (batch=None packs all; #601/#623).

    Returns (oks, fell_back, frames) where frames[i] = (raw_path_or_None, w, h).
    """
    n = len(times)
    frames = [(None, 0, 0)] * n
    if n == 0:
        return [], False, frames
    if len(out_prefixes) != n:
        raise ValueError("times (%d) and prefixes (%d) must match" % (n, len(out_prefixes)))
    if batch is not None and batch < 1:
        raise ValueError("batch must be >= 1, got %r" % (batch,))
    if batch is not None:
        chunks = [list(range(i, min(i + batch, n))) for i in range(0, n, batch)]
    else:
        chunks = [list(range(n))]
    skip_hw = hwaccel is not None and _hw_failed is not None and hwaccel in _hw_failed
    oks, fell_back = [False] * n, False
    for idxs in chunks:
        ts = [times[k] for k in idxs]
        pfs = [out_prefixes[k] for k in idxs]
        if hwaccel is None or skip_hw:
            chunk = _extract_native_chunk(path, ts, pfs, None, timeout)
        else:
            hw = [(None, 0, 0)] * len(idxs) if os.environ.get(FAIL_HW_ENV) == "1" \
                else _extract_native_chunk(path, ts, pfs, hwaccel, timeout)
            if all(item[0] for item in hw):
                chunk = hw
            else:
                cpu = _extract_native_chunk(path, ts, pfs, None, timeout)
                if any(c[0] and not h[0] for c, h in zip(cpu, hw)):
                    fell_back = True
                if _hw_failed is not None:
                    _hw_failed.add(hwaccel)
                    skip_hw = True
                chunk = cpu
        for k, item in zip(idxs, chunk):
            frames[k] = item
            oks[k] = item[0] is not None
    return oks, fell_back, frames


def raw_rgb_multi(png, specs):
    """Decode one PNG once into raw rgb24 tensors for several (name, w, h, pad_square)
    specs in ONE ffmpeg spawn (SENS-SPAWN-PERF #601). Byte-identical to raw_rgb per
    spec (same filters, same PNG input). Returns {name: bytes}."""
    files, cmd = {}, list(FF) + ["-i", png]
    for name, w, h, pad in specs:
        rp = "%s.%s.raw" % (png, name)
        files[name] = rp
        cmd += ["-map", "0:v", "-frames:v", "1", "-an", "-vf", raw_rgb_vf(w, h, pad),
                "-f", "rawvideo", "-pix_fmt", "rgb24", rp]
    try:
        p = subprocess.run(cmd, capture_output=True, timeout=120)
        out = {}
        for name, w, h, _pad in specs:
            rp = files[name]
            if p.returncode != 0 or not os.path.isfile(rp) \
                    or os.path.getsize(rp) != w * h * 3:
                raise RuntimeError("could not decode frame for the classifier")
            with open(rp, "rb") as fh:
                out[name] = fh.read()
        return out
    finally:
        for rp in files.values():
            try:
                if os.path.isfile(rp):
                    os.remove(rp)
            except OSError:
                pass


# SENS-SPAWN-PERF (#601): raw tensors for every frame of a unit come out of
# the same ffmpeg invocations as the extraction, with the PNG-equivalent
# conversion (SCALE,format=rgb24) so the tensors are byte-identical to the
# old extract-PNG + raw_rgb(png) chain. RAW_CMD_BUDGET keeps the argv under
# the Windows CreateProcess limit (32767 chars): a typical 20-80 frame unit
# fits in one invocation; dense/extreme units split into a few chunks.
RAW_CMD_BUDGET = 28000


def _raw_filter(times, specs):
    """filter_complex graph: each input decoded once through SCALE -> RGB24
    (same conversion as the PNG intermediate) and split to every model tensor."""
    parts = []
    for i in range(len(times)):
        if len(specs) == 1:
            _name, w, h, pad = specs[0]
            parts.append("[%d:v]%s,format=rgb24,%s[o%d_0]"
                         % (i, SCALE, raw_rgb_vf(w, h, pad), i))
        else:
            parts.append("[%d:v]%s,format=rgb24,split=%d%s"
                         % (i, SCALE, len(specs),
                            "".join("[m%d_%d]" % (i, j) for j in range(len(specs)))))
            for j, (_name, w, h, pad) in enumerate(specs):
                parts.append("[m%d_%d]%s[o%d_%d]"
                             % (i, j, raw_rgb_vf(w, h, pad), i, j))
    return ";".join(parts)


_FILTER_FLAG = None


def filter_script_flag():
    """Return the ffmpeg option that reads the filter graph from a file.

    ffmpeg 7 deprecated -filter_complex_script in favour of -/filter_complex
    and newer builds (9.x) removed the old spelling; older builds (4.3-6)
    only know -filter_complex_script. Probe once per process (directly, not
    through run(), so tests counting ffmpeg spawns stay exact).
    """
    global _FILTER_FLAG
    if _FILTER_FLAG is not None:
        return _FILTER_FLAG
    flag = "-filter_complex_script"
    try:
        p = subprocess.run(list(FF[:1]) + ["-version"],
                           capture_output=True, text=True, timeout=30)
        text = (p.stdout or "") + (p.stderr or "")
        m = re.search(r"ffmpeg version n?(\d+)\.(\d+)", text, re.I)
        # -/filter_complex exists since ffmpeg 7.1; git snapshots ("N-...")
        # are recent builds that have it; 4.3-7.0 only know the old option.
        if m:
            if (int(m.group(1)), int(m.group(2))) >= (7, 1):
                flag = "-/filter_complex"
        elif "ffmpeg version N-" in text or "ffmpeg version n" in text:
            flag = "-/filter_complex"
    except (OSError, subprocess.SubprocessError):
        pass
    _FILTER_FLAG = flag
    return flag


def _raw_cmd(path, times, prefixes, specs, hwaccel=None, script_path="filter.txt"):
    cmd = list(FF)
    for t in times:
        cmd += ["-ss", "%.3f" % t] + hwaccel_input_args(hwaccel) + ["-i", path]
    cmd += [filter_script_flag(), script_path]
    for i in range(len(times)):
        for j, (name, _w, _h, _pad) in enumerate(specs):
            cmd += ["-map", "[o%d_%d]" % (i, j), "-frames:v", "1", "-an",
                    "-f", "rawvideo", "-pix_fmt", "rgb24",
                    "%s.%s.raw" % (prefixes[i], name)]
    return cmd


def _extract_raw_chunk(path, times, prefixes, specs, hwaccel=None, timeout=300):
    """One ffmpeg invocation writing one raw tensor file per frame per spec."""
    script = prefixes[0] + ".filter"
    try:
        with open(script, "w", encoding="utf-8") as fh:
            fh.write(_raw_filter(times, specs))
        p = run(_raw_cmd(path, times, prefixes, specs, hwaccel, script), timeout)
    finally:
        try:
            if os.path.isfile(script):
                os.remove(script)
        except OSError:
            pass
    oks = []
    for i in range(len(times)):
        ok = p.returncode == 0
        if ok:
            for name, w, h, _pad in specs:
                rp = "%s.%s.raw" % (prefixes[i], name)
                if not os.path.isfile(rp) or os.path.getsize(rp) != w * h * 3:
                    ok = False
                    break
        if not ok:
            for name, _w, _h, _pad in specs:
                rp = "%s.%s.raw" % (prefixes[i], name)
                try:
                    if os.path.isfile(rp):
                        os.remove(rp)
                except OSError:
                    pass
        oks.append(ok)
    return oks


def extract_video_raw(path, times, out_prefixes, specs, batch=None, hwaccel=None,
                      timeout=300, _hw_failed=None):
    """Extract every instant as raw model tensors in ceil(n/batch) ffmpeg calls.

    `specs` is [(name, width, height, pad_square), ...]; files are written as
    `<out_prefix>.<name>.raw` and returned in `raws[i] = {name: path}` (paths
    stay valid until the caller removes them). batch=None packs all frames of
    the unit into one invocation when the command line fits RAW_CMD_BUDGET,
    else into the fewest budget-sized chunks (never per frame/per model).
    Same hwaccel failure semantics as extract_video_frames: a failed hwaccel
    chunk retries on explicit CPU and memorises the dead backend.
    Returns (oks, fell_back, raws).
    """
    n = len(times)
    raws = [{name: "%s.%s.raw" % (p, name) for name, _w, _h, _pad in specs}
            for p in out_prefixes]
    if n == 0:
        return [], False, raws
    if len(out_prefixes) != n:
        raise ValueError("times (%d) and prefixes (%d) must match" % (n, len(out_prefixes)))
    if batch is not None and batch < 1:
        raise ValueError("batch must be >= 1, got %r" % (batch,))
    if not specs:
        raise ValueError("at least one raw tensor spec is required")
    if batch is not None:
        chunks = [list(range(i, min(i + batch, n))) for i in range(0, n, batch)]
    else:
        chunks, cur = [], []
        for idx in range(n):
            trial = cur + [idx]
            if cur and len(" ".join(_raw_cmd(
                    path, [times[k] for k in trial], [out_prefixes[k] for k in trial],
                    specs, hwaccel))) > RAW_CMD_BUDGET:
                chunks.append(cur)
                cur = [idx]
            else:
                cur = trial
        if cur:
            chunks.append(cur)
    skip_hw = hwaccel is not None and _hw_failed is not None and hwaccel in _hw_failed
    oks, fell_back = [False] * n, False
    for idxs in chunks:
        ts = [times[k] for k in idxs]
        pfs = [out_prefixes[k] for k in idxs]
        if hwaccel is None or skip_hw:
            chunk_ok = _extract_raw_chunk(path, ts, pfs, specs, None, timeout)
        else:
            k = len(idxs)
            hw_ok = [False] * k if os.environ.get(FAIL_HW_ENV) == "1" \
                else _extract_raw_chunk(path, ts, pfs, specs, hwaccel, timeout)
            if all(hw_ok):
                chunk_ok = hw_ok
            else:
                cpu_ok = _extract_raw_chunk(path, ts, pfs, specs, None, timeout)
                if any(c and not h for c, h in zip(cpu_ok, hw_ok)):
                    fell_back = True
                if _hw_failed is not None:
                    _hw_failed.add(hwaccel)
                    skip_hw = True
                chunk_ok = cpu_ok
        for k, ok in zip(idxs, chunk_ok):
            oks[k] = ok
    return oks, fell_back, raws
