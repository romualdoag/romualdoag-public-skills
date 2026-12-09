#!/usr/bin/env python3
"""Calibrate the "same content" thresholds.

Usage: python3 -I tests/calibrate.py [IMAGE ...] [--work DIR]
For each source image (default: synthetic ffmpeg patterns) it builds variants
that MUST count as the same content (re-encodes, resizes, HEIC, EXIF rotation)
and variants that must NOT (crop, B&W, brightness, local edit, burst neighbour,
real rotation), then prints hash distances and tile differences.
Variants are written only to the work directory.
"""
import os
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "skills", "media-dedup", "scripts"))
import simlib as sl  # noqa: E402

FF = ["ffmpeg", "-nostdin", "-v", "error", "-y"]
SAME = ["recompress_q12", "half_size", "small_480", "png_to_jpg", "heic", "exif_rotated"]
DIFF = ["crop_5pct", "black_white", "brightness", "local_edit", "burst_next", "rotated_pixels"]


def make(src, w):
    v = {}

    def ff(name, args, ext="jpg"):
        out = os.path.join(w, f"{name}.{ext}")
        subprocess.run(FF + ["-i", src] + args + [out], check=True)
        v[name] = out
    ff("ref", ["-q:v", "2"])
    ff("recompress_q12", ["-q:v", "12"])
    ff("half_size", ["-vf", "scale=iw/2:-2", "-q:v", "3"])
    ff("small_480", ["-vf", "scale=480:-2", "-q:v", "4"])
    ff("png_to_jpg", [], "png")
    if shutil.which("sips"):
        out = os.path.join(w, "heic.heic")
        subprocess.run(["sips", "-s", "format", "heic", src, "--out", out], capture_output=True)
        if os.path.exists(out):
            v["heic"] = out
    ff("crop_5pct", ["-vf", "crop=iw*0.95:ih*0.95", "-q:v", "2"])
    ff("black_white", ["-vf", "hue=s=0", "-q:v", "2"])
    ff("brightness", ["-vf", "eq=brightness=0.06", "-q:v", "2"])
    ff("local_edit", ["-vf", "drawbox=x=iw*0.4:y=ih*0.4:w=iw*0.12:h=ih*0.12:color=red:t=fill", "-q:v", "2"])
    ff("rotated_pixels", ["-vf", "transpose=1", "-q:v", "2"])
    # EXIF-rotated copy of a pre-rotated image: displays like the reference
    pre = os.path.join(w, "prerot.jpg")
    subprocess.run(FF + ["-i", src, "-vf", "transpose=2", "-q:v", "2", pre], check=True)
    if shutil.which("exiftool"):
        subprocess.run(["exiftool", "-q", "-overwrite_original", "-n", "-Orientation=6", pre], check=True)
        v["exif_rotated"] = pre
    return v


def dims(path):
    p = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
                        "stream=width,height:stream_side_data=rotation", "-of", "csv=p=0", path],
                       capture_output=True, text=True)
    # decode once at native size to get the displayed (oriented) size cheaply
    q = subprocess.run(["ffmpeg", "-v", "error", "-i", path, "-frames:v", "1", "-s", "64x64",
                        "-f", "null", "-"], capture_output=True)
    parts = [x for x in p.stdout.replace("\n", ",").split(",") if x.strip()]
    w, h = int(parts[0]), int(parts[1])
    rot = abs(int(float(parts[2]))) if len(parts) > 2 else 0
    if os.path.basename(path).startswith("prerot"):
        rot = 90
    return (h, w) if rot in (90, 270) else (w, h)


def main():
    args = sys.argv[1:]
    work = None
    if "--work" in args:
        work = args[args.index("--work") + 1]
        args = [a for a in args if a not in ("--work", work)]
    work = work or tempfile.mkdtemp(prefix="dedup-cal-")
    sources = args
    if not sources:
        os.makedirs(work, exist_ok=True)
        for name, lav in (("mandel", "mandelbrot=size=1600x1200:start_scale=2.5"),
                          ("testsrc", "testsrc2=size=1600x1200"),
                          ("noise", "gradients=size=1600x1200:nb_colors=4")):
            out = os.path.join(work, f"src_{name}.png")
            subprocess.run(FF + ["-f", "lavfi", "-i", lav, "-frames:v", "1", out], check=True)
            sources.append(out)
    worst_same = {"phash": 0, "max_tile": 0, "mean": 0}
    best_diff = {"phash": 64, "max_tile": 999, "mean": 999}
    for src in sources:
        w = os.path.join(work, os.path.splitext(os.path.basename(src))[0])
        os.makedirs(w, exist_ok=True)
        v = make(src, w)
        ref = v["ref"]
        rh = sl.image_hashes(ref)
        print(f"\n== {os.path.basename(src)}")
        print(f"{'variant':16s} {'expect':6s} {'phash':>5s} {'dhash':>5s} {'maxTile':>8s} {'mean':>6s} verdict")
        for name, path in v.items():
            if name == "ref":
                continue
            h = sl.image_hashes(path)
            c = sl.compare_frames(ref, path, dims(ref), dims(path))
            exp = "same" if name in SAME else "diff"
            ok = c and (c["same"] == (exp == "same"))
            print(f"{name:16s} {exp:6s} {sl.ham(rh[0], h[0]):5d} {sl.ham(rh[1], h[1]):5d} "
                  f"{c['max_tile']:8.2f} {c['mean']:6.2f} {'OK' if ok else 'WRONG'}")
            k = worst_same if exp == "same" else best_diff
            agg = max if exp == "same" else min
            k["phash"] = agg(k["phash"], sl.ham(rh[0], h[0]))
            k["max_tile"] = agg(k["max_tile"], c["max_tile"])
            k["mean"] = agg(k["mean"], c["mean"])
    print(f"\nworst SAME : {worst_same}\nclosest DIFF: {best_diff}")
    print(f"current thresholds: max_tile <= {sl.SAME_MAX_TILE}, mean <= {sl.SAME_MEAN}")


if __name__ == "__main__":
    main()
