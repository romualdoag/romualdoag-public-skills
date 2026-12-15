#!/usr/bin/env python3
"""Real-model validation for media-sensitive (card S02b). SYNTHETIC inputs only.

Usage:  <python with numpy + onnxruntime> tests/test_real_models.py
        (python3 -I works too; the models must be cached by scripts/fetch_models.py)

The model checks SKIP cleanly (exit 0) when numpy/onnxruntime are not importable or the pinned
models are not cached and hash-verified. The EXIF/rotation checks need only ffmpeg + exiftool
and skip when exiftool is missing. No network, no user media: every input is generated here
with ffmpeg test sources (solid colours, gradients, test patterns, noise).

What this proves (and what it cannot):
  * both ONNX files load and run on this Python, shapes/names/labels match what classify.py assumes
  * benign inputs produce no exposed-class detection and a low second-opinion score
  * letterbox handling does not crash on wide/tall frames
  It cannot prove detection QUALITY (no explicit positives are used on purpose).
"""
import ast
import os
import subprocess
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPTS = os.path.join(ROOT, "skills", "media-sensitive", "scripts")
sys.path.insert(0, SCRIPTS)
import fetch_models as fm  # noqa: E402
import frames as fr  # noqa: E402
import quant_drift as qd  # noqa: E402

passed, failed, skipped = 0, [], []

# Reference values confirmed from the upstream configs (see references/thresholds.md).
VIT_EXPECTED = {"size": 384, "mean": [0.5, 0.5, 0.5], "std": [0.5, 0.5, 0.5], "nsfw_index": 1}
DET_INPUT, DET_ANCHORS_320 = "images", 2100  # 40*40 + 20*20 + 10*10
REVIEW_DET_CORE, REVIEW_DET_BODY, REVIEW_SECOND = 0.35, 0.50, 0.70  # thresholds.md review rules
MAX_SECONDS_PER_IMAGE = 60.0  # generous: int8 ViT is ~2-3 s/image on a laptop CPU


def check(name, cond, detail=""):
    global passed
    if cond:
        passed += 1
        print("ok   %s" % name)
    else:
        failed.append(name)
        print("FAIL %s %s" % (name, detail))


def skip(name, why):
    skipped.append(name)
    print("SKIP %s (%s)" % (name, why))


def ffmpeg(*args):
    return subprocess.run(["ffmpeg", "-nostdin", "-hide_banner", "-v", "error", "-y"] + list(args),
                          capture_output=True, text=True)


def size_of(path):
    p = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=width,height", "-of",
                        "csv=p=0", path], capture_output=True, text=True)
    return tuple(int(v) for v in p.stdout.strip().split(",")[:2])


def bright_corner(path):
    """Quadrant of the brightest 4x4 cell of an 8x8 grayscale downscale."""
    raw = subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-i", path, "-vf", "scale=8:8,format=gray",
                          "-f", "rawvideo", "-"], capture_output=True).stdout
    i = raw.index(max(raw))
    return ("top" if i // 8 < 4 else "bottom") + "-" + ("left" if i % 8 < 4 else "right")


# ---------------------------------------------------------------- orientation (no models needed)
def test_orientation(work):
    import shutil
    if not shutil.which("exiftool"):
        skip("exif orientation", "exiftool missing")
        return
    base = os.path.join(work, "base.jpg")
    r = ffmpeg("-f", "lavfi", "-i", "color=c=0x202020:s=160x80,drawbox=x=0:y=0:w=40:h=40:color=white:t=fill",
               "-frames:v", "1", "-q:v", "1", base)
    check("orientation fixture created", r.returncode == 0 and os.path.isfile(base), r.stderr)
    # EXIF orientation -> where the stored top-left marker must appear, and the displayed size
    expected = {1: ("top-left", (160, 80)), 2: ("top-right", (160, 80)), 3: ("bottom-right", (160, 80)),
                4: ("bottom-left", (160, 80)), 5: ("top-left", (80, 160)), 6: ("top-right", (80, 160)),
                7: ("bottom-right", (80, 160)), 8: ("bottom-left", (80, 160))}
    for o, (corner, dims) in expected.items():
        src = os.path.join(work, "o%d.jpg" % o)
        shutil.copy(base, src)
        subprocess.run(["exiftool", "-q", "-overwrite_original", "-Orientation#=%d" % o, src], check=True)
        out = os.path.join(work, "o%d.png" % o)
        ok = fr.extract_image(src, out)
        got = (bright_corner(out), size_of(out)) if ok else None
        check("EXIF orientation %d comes out upright" % o, ok and got == (corner, dims),
              "got %s expected %s" % (got, (corner, dims)))
    # video display matrix (phone portrait clips): rotation=90 means 90 degrees counter-clockwise
    v0, v90, png = (os.path.join(work, n) for n in ("v0.mp4", "v90.mp4", "v90.png"))
    r1 = ffmpeg("-f", "lavfi", "-i", "color=c=0x202020:s=160x80:r=5,drawbox=x=0:y=0:w=40:h=40:color=white:t=fill",
                "-t", "2", "-pix_fmt", "yuv420p", v0)
    r2 = ffmpeg("-display_rotation", "90", "-i", v0, "-c", "copy", v90)
    if r1.returncode or r2.returncode:
        skip("video display-matrix rotation", "ffmpeg cannot build the fixture: %s" % (r1.stderr + r2.stderr)[:120])
        return
    ok = fr.extract_video_frame(v90, 0.5, png)
    check("video display-matrix rotation is applied", ok and size_of(png) == (80, 160)
          and bright_corner(png) == "bottom-left", "%s %s" % (size_of(png) if ok else None, ok))


# ---------------------------------------------------------------- models
def models_ready():
    try:
        import numpy  # noqa: F401
        import onnxruntime  # noqa: F401
    except ImportError as exc:
        return None, "numpy/onnxruntime not importable (%s)" % exc
    mdir = fm.default_models_dir()
    entries = [m for m in fm.load_manifest() if m.get("default") and m["role"] in ("detector", "second-opinion")]
    for e in entries:
        ok, why = fm.cached_ok(mdir, e)
        if not ok:
            return None, "%s not cached/verified: %s (run scripts/fetch_models.py)" % (e["name"], why)
    return mdir, ""


SYNTHETIC = [  # name, lavfi source (all benign, none depicts anything)
    ("black", "color=c=black:s=640x480"),
    ("white", "color=c=white:s=640x480"),
    ("skin_tone_solid", "color=c=0xE0AC69:s=640x480"),
    ("pink_solid", "color=c=0xFFC0CB:s=800x600"),
    ("red_blue_gradient", "gradients=s=640x480:c0=red:c1=blue:seed=3"),
    ("skin_tone_gradient", "gradients=s=640x480:c0=0xE0AC69:c1=0xFFDBAC:seed=5"),
    ("test_pattern_wide", "testsrc2=s=1280x720"),
    ("test_pattern_portrait", "testsrc2=s=360x640"),
    ("colour_bars", "smptehdbars=s=640x360"),
    ("mandelbrot", "mandelbrot=s=640x480"),
    ("noise", "nullsrc=s=640x480,geq=random(1)*255:128:128"),
]


def test_models(work, mdir):
    import numpy as np
    import onnxruntime as ort
    import classify as cl

    pinned = [m for m in fm.load_manifest() if m.get("default") and m["role"] in ("detector", "second-opinion")]
    bad = [m["name"] for m in pinned if not m.get("sha256")]
    unverified = [m["name"] for m in pinned if not fm.cached_ok(mdir, m)[0]]
    check("models are the pinned, hash-verified files",
          bool(pinned) and not bad and not unverified,
          "entries=%s unpinned=%s unverified=%s"
          % ([m["name"] for m in pinned], bad, unverified))
    be = cl.RealBackend(mdir)

    # --- detector contract
    det_in = be.det.get_inputs()[0]
    det_out = be.det.get_outputs()[0]
    check("NudeNet input is 'images' float NCHW", det_in.name == DET_INPUT and det_in.type == "tensor(float)"
          and len(det_in.shape) == 4 and det_in.shape[1] == 3, "%s %s" % (det_in.name, det_in.shape))
    x0 = np.zeros((1, 3, cl.DET_SIZE, cl.DET_SIZE), dtype=np.float32)
    o0 = be.det.run(None, {det_in.name: x0})[0]
    check("NudeNet output is (1, 4+18, 2100) at 320x320",
          o0.shape == (1, 4 + len(cl.NUDENET_LABELS), DET_ANCHORS_320), str(o0.shape))
    meta = be.det.get_modelmeta().custom_metadata_map.get("names", "")
    try:
        names = ast.literal_eval(meta)  # "{0: 'LABEL', ...}" written by Ultralytics
        in_file = [names[i] for i in range(len(names))]
    except Exception:  # noqa: BLE001 - any parse failure must fail the check, not crash the run
        in_file = None
    check("NUDENET_LABELS matches the label order stored in the ONNX file", in_file == cl.NUDENET_LABELS,
          str(in_file))
    check("exposed-class names used by CORE/BODY/COVERED exist in the label list",
          all(n in cl.NUDENET_LABELS for n in cl.CORE + cl.BODY + cl.COVERED))

    # --- second-opinion contract
    e = be.entries["second-opinion"]
    pre = e["preprocess"]
    check("ViT preprocess in models.json equals the upstream config (384, mean/std 0.5, nsfw=1)",
          {k: pre[k] for k in VIT_EXPECTED} == VIT_EXPECTED, str(pre))
    check("ViT entry is marked verified", pre.get("verified") is True)
    vin, vout = be.sec.get_inputs()[0], be.sec.get_outputs()[0]
    check("ViT input is pixel_values float NCHW", vin.name == "pixel_values" and vin.type == "tensor(float)"
          and len(vin.shape) == 4, "%s %s" % (vin.name, vin.shape))
    lg = be.sec.run(None, {vin.name: np.zeros((1, 3, pre["size"], pre["size"]), np.float32)})[0]
    check("ViT output is (1, 2) logits", lg.shape == (1, 2), str(lg.shape))

    # --- benign synthetic inputs
    times = []
    worst = {"det_core": 0.0, "det_body": 0.0, "det_covered": 0.0, "second": 0.0}
    all_ok = True
    for name, src in SYNTHETIC:
        png = os.path.join(work, name + ".png")
        r = ffmpeg("-f", "lavfi", "-i", src, "-frames:v", "1", png)
        if r.returncode:
            check("fixture %s" % name, False, r.stderr)
            continue
        t0 = time.perf_counter()
        res = be.classify(name, 0, png)
        dt = time.perf_counter() - t0
        times.append(dt)
        for k in worst:
            worst[k] = max(worst[k], float(res[k] or 0.0))
        good = (res["det_core"] < REVIEW_DET_CORE and res["det_body"] < REVIEW_DET_BODY
                and res["second"] is not None and 0.0 <= res["second"] < REVIEW_SECOND and dt < MAX_SECONDS_PER_IMAGE)
        all_ok = all_ok and good
        check("benign %-22s -> no exposed class, second %.3f (%.2fs)" % (name, res["second"] or -1, dt), good, str(res))
    check("no benign input reaches any review threshold", all_ok)
    check("benign inputs: detector exposed-class scores are exactly 0 here",
          worst["det_core"] == 0.0 and worst["det_body"] == 0.0, str(worst))

    # --- determinism
    a = be.classify("x", 0, os.path.join(work, "mandelbrot.png"))
    b = be.classify("x", 0, os.path.join(work, "mandelbrot.png"))
    check("classification is deterministic", a == b, "%s vs %s" % (a, b))

    # --- letterbox: pad_square keeps the aspect ratio (padding is black at right/bottom)
    wide = os.path.join(work, "wide_pad.png")
    ffmpeg("-i", os.path.join(work, "mandelbrot.png"), "-vf", "pad=1280:480:0:0:black", wide)
    raw = fr.raw_rgb(wide, 320, 320, pad_square=True)
    arr = np.frombuffer(raw, dtype=np.uint8).reshape(320, 320, 3)
    # 1280x480 padded to 1280x1280 -> content occupies the top 480/1280 = 37.5% rows (120 of 320)
    check("letterbox puts content at the top-left and pads right/bottom with black",
          arr[:110].max() > 0 and int(arr[130:].max()) == 0, "")
    sq = fr.raw_rgb(os.path.join(work, "mandelbrot.png"), 320, 320, pad_square=True)
    arr2 = np.frombuffer(sq, dtype=np.uint8).reshape(320, 320, 3)
    check("letterbox of a 4:3 frame pads only the bottom quarter",
          arr2[:230].max() > 0 and int(arr2[245:].max()) == 0, "")
    for name, src in (("tall_extreme", "testsrc2=s=100x1000"), ("wide_extreme", "testsrc2=s=1000x100")):
        png = os.path.join(work, name + ".png")
        ffmpeg("-f", "lavfi", "-i", src, "-frames:v", "1", png)
        try:
            res = be.classify(name, 0, png)
            check("extreme aspect %s runs and stays benign" % name,
                  res["det_core"] < REVIEW_DET_CORE and res["second"] < REVIEW_SECOND, str(res))
        except Exception as exc:  # noqa: BLE001
            check("extreme aspect %s runs and stays benign" % name, False, repr(exc))

    # --- timings (informational, recorded in references/thresholds.md)
    ts = sorted(times)
    print("INFO onnxruntime %s, numpy %s, python %s" % (ort.__version__, np.__version__, sys.version.split()[0]))
    print("INFO per-image classify (decode + detector + ViT), CPU: min %.2fs median %.2fs max %.2fs (n=%d)"
          % (ts[0], ts[len(ts) // 2], ts[-1], len(ts)))
    png = os.path.join(work, "mandelbrot.png")
    n = 3
    t0 = time.perf_counter()
    for _ in range(n):
        be._detect(png)
    td = (time.perf_counter() - t0) / n
    t0 = time.perf_counter()
    for _ in range(n):
        be._second(png)
    ts2 = (time.perf_counter() - t0) / n
    print("INFO detector %.0f ms/image, ViT int8 %.0f ms/image" % (td * 1000, ts2 * 1000))


# ---------------------------------------------------------------- quant drift (S07)
# Regression guard on scripts/quant_drift.py: int8 vs fp32 second-opinion scores on the
# same synthetic benign inputs must stay within 0.05 (measured max 2026-12-13 was 0.0083;
# the bound is 6x looser on purpose). Whether that drift matters for thresholds is S04's
# call, not this test's. Skips cleanly when either model is not cached.
DRIFT_BOUND = 0.05


def test_quant_drift(work, mdir):
    import numpy as np
    models = {m["name"]: m for m in fm.load_manifest()}
    e8, e32 = models.get("adamcodd-vit-int8"), models.get("adamcodd-vit-fp32")
    if e8 is None or e32 is None:
        skip("quant drift", "int8/fp32 entries missing in models.json")
        return
    for e in (e8, e32):
        ok, why = fm.cached_ok(mdir, e)
        if not ok:
            skip("quant drift", "%s not cached/verified: %s" % (e["name"], why))
            return
    pre = e8["preprocess"]
    s8 = qd.load_session(fm.model_path(mdir, e8))
    s32 = qd.load_session(fm.model_path(mdir, e32))
    worst = 0.0
    for name, src in qd.SYNTHETIC:
        png = os.path.join(work, "drift_" + name + ".png")
        r = ffmpeg("-f", "lavfi", "-i", src, "-frames:v", "1", png)
        if r.returncode:
            check("drift fixture %s" % name, False, r.stderr)
            continue
        d = abs(qd.second_score(s8, np, png, pre) - qd.second_score(s32, np, png, pre))
        worst = max(worst, d)
        check("drift %-18s |int8-fp32| = %.4f < %.2f" % (name, d, DRIFT_BOUND), d < DRIFT_BOUND, "")
    check("quant drift stays within %.2f on all %d synthetic inputs (worst %.4f)" %
          (DRIFT_BOUND, len(qd.SYNTHETIC), worst), worst < DRIFT_BOUND, "")


def main():
    with tempfile.TemporaryDirectory(prefix="ms-real-") as work:
        test_orientation(work)
        mdir, why = models_ready()
        if mdir is None:
            skip("real-model checks", why)
            skip("quant drift", why)
        else:
            test_models(work, mdir)
            test_quant_drift(work, mdir)
    print("\n%d passed, %d failed, %d skipped" % (passed, len(failed), len(skipped)))
    if failed:
        print("failed:", ", ".join(failed))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
