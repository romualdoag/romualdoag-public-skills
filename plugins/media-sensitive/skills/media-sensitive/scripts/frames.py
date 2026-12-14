"""Frame extraction for media-sensitive: ffmpeg/ffprobe only (no Pillow, no OpenCV).

Reads user files, writes only to the temp/out paths it is given.
"""
import json
import os
import re
import subprocess

FF = ["ffmpeg", "-nostdin", "-hide_banner", "-v", "error", "-y"]
MAX_SIDE = 1024
DENSE_CAP = 600  # max dense sample instants per video (see dense_times; also documented in references/thresholds.md)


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


def scene_times(path, threshold=0.3, timeout=3600):
    cmd = ["ffmpeg", "-nostdin", "-hide_banner", "-i", path, "-an", "-vf",
           "select='gt(scene,%g)',showinfo" % threshold, "-f", "null", "-"]
    p = run(cmd, timeout)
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


def extract_image(path, out_png):
    """Decode a still image to a PNG of at most MAX_SIDE. Returns True on success."""
    ext = os.path.splitext(path)[1].lower().lstrip(".")
    if ext in GRID_EXT:
        full = out_png + ".full.png"
        p = run(FF + ["-i", path, "-frames:v", "1", "-an", full], 300)
        if p.returncode != 0 or not os.path.isfile(full):
            return False
        p = run(FF + ["-i", full, "-frames:v", "1", "-vf", SCALE, out_png], 300)
        os.remove(full)
    else:
        p = run(FF + ["-i", path, "-frames:v", "1", "-an", "-vf", SCALE, out_png], 300)
    return p.returncode == 0 and os.path.isfile(out_png)


def extract_video_frame(path, t, out_png):
    p = run(FF + ["-ss", "%.3f" % t, "-i", path, "-frames:v", "1", "-an", "-vf", SCALE, out_png], 300)
    return p.returncode == 0 and os.path.isfile(out_png) and os.path.getsize(out_png) > 0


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
    vf = ""
    if pad_square:
        vf = "pad=w='max(iw,ih)':h='max(iw,ih)':x=0:y=0:color=black,"
    vf += "scale=%d:%d:flags=bilinear,format=rgb24" % (width, height)
    p = subprocess.run(["ffmpeg", "-nostdin", "-hide_banner", "-v", "error", "-i", png, "-vf", vf,
                        "-frames:v", "1", "-f", "rawvideo", "-pix_fmt", "rgb24", "-"],
                       capture_output=True, timeout=120)
    if p.returncode != 0 or len(p.stdout) != width * height * 3:
        raise RuntimeError("could not decode frame for the classifier")
    return p.stdout
