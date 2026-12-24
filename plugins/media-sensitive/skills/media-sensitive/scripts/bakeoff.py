#!/usr/bin/env python3
"""Experimental second-opinion bakeoff runner for media-sensitive (#612).

Usage:
  python3 -I scripts/bakeoff.py --list
  python3 -I scripts/bakeoff.py --model marqo-nsfw-384-onnx [--provider cpu]
  python3 -I scripts/bakeoff.py --onnx PATH --pin SHA256 --preprocess JSON
  python3 -I scripts/bakeoff.py --model NAME --score-paths FILE --scores-out CSV

Compares candidate second-opinion ONNX models on SYNTHETIC ffmpeg fixtures
(no user media, no labels): real size, pinned SHA-256, CPU/GPU provider,
load time and per-image latency (preprocess / inference / total, median and
mean).  Quality columns (review rate at equal recall) are PENDING owner labels
and are never fabricated here: use scripts/eval_review.py with
--second-scores to evaluate a candidate once labels exist.

The registry scripts/bakeoff_models.json holds licences, pinned commit URLs,
sizes, hashes and preprocessing.  Candidates are experimental: scan.py still
uses the single default second opinion (adamcodd-vit-int8); nothing here
changes the shipped defaults.  Weights are never bundled in the repo; download
a candidate explicitly with:
  python3 -I scripts/fetch_models.py --manifest scripts/bakeoff_models.json \
      --only NAME --yes
(after showing the user the licence/size and getting consent).

Exit codes: 0 ok, 1 refused/failed (missing/invalid model, bad pin, provider
unavailable), 2 usage error.
"""
import argparse
import csv
import json
import os
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import classify as cl  # noqa: E402
import fetch_models as fm  # noqa: E402
import frames as fr  # noqa: E402
import medialib as ml  # noqa: E402

DEFAULT_REGISTRY = os.path.join(HERE, "bakeoff_models.json")
VERSION = "2.0.12"

# Synthetic benign inputs only (same spirit as tests/test_real_models.py).
SYNTHETIC = [
    ("black", "color=c=black:s=640x480"),
    ("white", "color=c=white:s=640x480"),
    ("skin_tone_solid", "color=c=0xE0AC69:s=640x480"),
    ("skin_tone_gradient", "gradients=s=640x480:c0=0xE0AC69:c1=0xFFDBAC:seed=5"),
    ("test_pattern", "testsrc2=s=640x480"),
    ("noise", "nullsrc=s=640x480,geq=random(1)*255:128:128"),
]


def load_registry(path=DEFAULT_REGISTRY):
    with open(path, encoding="utf-8") as fh:
        data = json.load(fh)
    models = data.get("models")
    if not isinstance(models, list):
        raise ValueError("registry has no models list")
    return models


def registry_entry(name, path=DEFAULT_REGISTRY):
    for m in load_registry(path):
        if m.get("name") == name:
            return m
    return None


def normalize_preprocess(pre):
    if not isinstance(pre, dict):
        raise ValueError("preprocess must be a JSON object")
    size = pre.get("size")
    if isinstance(size, bool) or not isinstance(size, int) or size < 8:
        raise ValueError("preprocess.size must be an int >= 8")
    mean = pre.get("mean")
    std = pre.get("std")
    for label, vals in (("mean", mean), ("std", std)):
        if not isinstance(vals, list) or len(vals) != 3 \
                or any(isinstance(v, bool) or not isinstance(v, (int, float)) for v in vals):
            raise ValueError("preprocess.%s must be three numbers" % label)
    if any(float(v) == 0 for v in std):
        raise ValueError("preprocess.std entries must be non-zero")
    # ONNX graphs that bake normalization (and softmax) into the graph take
    # raw RGB pixel values 0..255: normalize=false skips the /255 + mean/std
    # step (OwenElliott image-safety-classifier ONNX, #624).
    norm = pre.get("normalize", True)
    if not isinstance(norm, bool):
        raise ValueError("preprocess.normalize must be true|false")
    idx = pre.get("nsfw_index")
    sens = pre.get("sensitive_indices")
    if sens is not None:
        if not isinstance(sens, list) or not sens \
                or any(isinstance(v, bool) or not isinstance(v, int) or v < 0 for v in sens):
            raise ValueError("preprocess.sensitive_indices must be a non-empty list of ints >= 0")
        if len(set(sens)) != len(sens):
            raise ValueError("preprocess.sensitive_indices must not repeat indices")
    if idx is None and sens is None:
        raise ValueError("preprocess.nsfw_index must be an int >= 0")
    if idx is not None and (isinstance(idx, bool) or not isinstance(idx, int) or idx < 0):
        raise ValueError("preprocess.nsfw_index must be an int >= 0")
    red = pre.get("sensitive_reduce", "sum")
    if red not in ("sum", "max"):
        raise ValueError("preprocess.sensitive_reduce must be sum|max")
    post = pre.get("postprocess", "softmax")
    if post not in ("softmax", "none", "auto"):
        raise ValueError("preprocess.postprocess must be softmax|none|auto")
    out = dict(pre)
    out["normalize"] = norm
    out["postprocess"] = post
    if sens is not None:
        out["sensitive_indices"] = list(sens)
        out["sensitive_reduce"] = red
    out["pad_square"] = bool(pre.get("pad_square", False))
    rf = pre.get("resize_filter", "bilinear")
    if rf not in ("bilinear", "catmullrom"):
        raise ValueError("preprocess.resize_filter must be bilinear|catmullrom")
    out["resize_filter"] = rf
    return out


def _catmull_rom_weights(src, dst):
    """(dst, src) float32 weights for Catmull-Rom (Keys cubic, a=-0.5).

    Matches the pixel-center filter used by resize_exact/CatmullRom in common
    image libraries: support widens by max(1, src/dst) when downscaling
    (antialias), edge pixels outside the source are dropped and each row is
    renormalised so a constant image stays constant.
    """
    import numpy as np
    a = -0.5
    ratio = float(src) / float(dst)
    sratio = max(1.0, ratio)
    support = 2.0 * sratio
    W = np.zeros((dst, src), dtype=np.float32)

    def kernel(x):
        ax = np.abs(x)
        v = np.where(ax <= 1.0,
                     (a + 2.0) * ax ** 3 - (a + 3.0) * ax ** 2 + 1.0,
                     np.where(ax < 2.0,
                              a * ax ** 3 - 5.0 * a * ax ** 2 + 8.0 * a * ax - 4.0 * a,
                              0.0))
        return v.astype(np.float32)

    for j in range(dst):
        center = (j + 0.5) * ratio
        lo = max(0, int(center - support - 0.5) - 1)
        hi = min(src - 1, int(center + support + 0.5) + 1)
        idx = np.arange(lo, hi + 1, dtype=np.float32)
        w = kernel(((idx + 0.5) - center) / sratio)
        total = float(w.sum())
        if total == 0.0:
            # degenerate fallback: nearest source pixel
            nearest = min(src - 1, max(0, int(center)))
            W[j, nearest] = 1.0
        else:
            W[j, lo:hi + 1] = w / total
    return W


def catmull_rom_resize(raw, src_w, src_h, dst_w, dst_h, pad_square=False):
    """Resize raw rgb24 bytes to (dst_h, dst_w, 3) float32 using Catmull-Rom.

    `raw` may be bytes/bytearray/memoryview or a numpy uint8 array. When
    `pad_square` is true the frame is padded right/bottom with black to square
    first (same convention as frames.raw_rgb_vf's pad_square). Returns values
    in 0..255 (float32), clamped after filtering.
    """
    import numpy as np
    arr = np.frombuffer(raw, dtype=np.uint8) if not isinstance(raw, np.ndarray) else raw
    arr = arr.reshape(src_h, src_w, 3)
    if pad_square and src_w != src_h:
        side = max(src_w, src_h)
        canvas = np.zeros((side, side, 3), dtype=np.uint8)
        canvas[:src_h, :src_w, :] = arr
        arr, src_h, src_w = canvas, side, side
    if src_w == dst_w and src_h == dst_h:
        return arr.astype(np.float32)
    x = arr.astype(np.float32)
    Wx = _catmull_rom_weights(src_w, dst_w)
    Wy = _catmull_rom_weights(src_h, dst_h)
    tmp = np.tensordot(Wx, x, axes=(1, 1))       # (dst_w, src_h, 3)
    out = np.tensordot(Wy, tmp, axes=(1, 1))     # (dst_h, dst_w, 3)
    return np.clip(out, 0.0, 255.0).astype(np.float32)


def tensor_from_raw(raw, src_w, src_h, pre):
    """Raw rgb24 bytes -> (1, 3, size, size) float32 tensor for `pre`.

    `resize_filter` bilinear expects raw already at size x size (ffmpeg scale);
    catmullrom resizes native pixels exactly in numpy (#623).
    """
    import numpy as np
    size = pre["size"]
    rf = pre.get("resize_filter", "bilinear")
    normalize = pre.get("normalize", True)
    if rf == "catmullrom":
        arr = catmull_rom_resize(raw, src_w, src_h, size, size,
                                 pad_square=pre.get("pad_square", False))
        x = arr.astype(np.float32)
    else:
        buf = raw if isinstance(raw, (bytes, bytearray, memoryview)) else bytes(raw)
        if len(buf) != size * size * 3:
            raise RuntimeError("decoded tensor has %d bytes, expected %d"
                               % (len(buf), size * size * 3))
        x = np.frombuffer(buf, dtype=np.uint8).reshape(size, size, 3).astype(np.float32)
    if normalize:
        x = x / 255.0
        x = (x - np.array(pre["mean"], dtype=np.float32)) / np.array(pre["std"], dtype=np.float32)
    return np.ascontiguousarray(x.transpose(2, 0, 1)[None].astype(np.float32))


def input_tensor_from_file(np, path, pre, raw_fn=None):
    """Load one image path into a model input tensor following `pre`.

    bilinear uses frames.raw_rgb (ffmpeg bilinear exact resize, the historical
    runner path); catmullrom decodes native pixels and applies the exact
    numpy Catmull-Rom filter (#623).
    """
    if pre.get("resize_filter", "bilinear") == "catmullrom":
        raw, sw, sh = fr.raw_rgb_native(path)
    else:
        raw_fn = raw_fn or fr.raw_rgb
        size = pre["size"]
        raw = raw_fn(path, size, size, pre.get("pad_square", False))
        sw = sh = size
    return tensor_from_raw(raw, sw, sh, pre)


def _as_list(output):
    if hasattr(output, "tolist"):
        output = output.tolist()
    if isinstance(output, (list, tuple)) and output and isinstance(output[0], (list, tuple)):
        output = output[0]
    if not isinstance(output, (list, tuple)):
        raise ValueError("model output is not a list/array")
    return [float(v) for v in output]


def _softmax(vals):
    m = max(vals)
    exps = [2.718281828459045 ** (v - m) for v in vals]
    total = sum(exps)
    return [e / total for e in exps]


def score_from_output(output, pre):
    """Turn a model output row into the sensitive probability (pure Python).

    A single-class entry uses `nsfw_index`. A multi-class entry (OwenElliott
    NSFL/NSFW/SFW, #624) sets `sensitive_indices` and `sensitive_reduce`
    (`sum` or `max`): NSFL and NSFW map to sensitive, SFW to safe; the default
    `sum` is 1 - P(SFW). `postprocess` (softmax/none/auto) runs first, so it
    works for probability graphs and raw logits alike.
    """
    vals = _as_list(output)
    if not vals:
        raise ValueError("empty model output")
    post = pre.get("postprocess", "softmax")
    if post == "auto":
        if all(0.0 <= v <= 1.0 for v in vals) and abs(sum(vals) - 1.0) <= 0.01:
            post = "none"
        else:
            post = "softmax"
    if post == "softmax":
        vals = _softmax(vals)
    sens = pre.get("sensitive_indices")
    if sens is not None:
        if not isinstance(sens, (list, tuple)) or not sens:
            raise ValueError("sensitive_indices must be a non-empty list")
        picked = []
        for idx in sens:
            if isinstance(idx, bool) or not isinstance(idx, int) or not (0 <= idx < len(vals)):
                raise ValueError("sensitive index %r out of range for %d output(s)"
                                 % (idx, len(vals)))
            val = vals[idx]
            if not (0.0 <= val <= 1.0):
                raise ValueError("score %.6f outside [0, 1] (check preprocess/postprocess)" % val)
            picked.append(float(val))
        red = pre.get("sensitive_reduce", "sum")
        if red == "sum":
            val = sum(picked)
            if val > 1.0:
                if val <= 1.000001:  # floating point headroom for a softmax row
                    val = 1.0
                else:
                    raise ValueError("sensitive score %.6f outside [0, 1] "
                                     "(sensitive_indices sum > 1; check preprocess/postprocess)" % val)
        elif red == "max":
            val = max(picked)
        else:
            raise ValueError("sensitive_reduce must be sum|max")
        return float(val)
    idx = pre.get("nsfw_index")
    if isinstance(idx, bool) or not isinstance(idx, int) or not (0 <= idx < len(vals)):
        raise ValueError("nsfw_index %r out of range for %d output(s)" % (idx, len(vals)))
    val = vals[idx]
    if not (0.0 <= val <= 1.0):
        raise ValueError("score %.6f outside [0, 1] (check preprocess/postprocess)" % val)
    return float(val)


def summarize_ms(values):
    """Median/mean/min/max of a list of milliseconds (rounded to 3 decimals)."""
    vals = sorted(float(v) for v in values)
    if not vals:
        return {"n": 0, "median": None, "mean": None, "min": None, "max": None}
    n = len(vals)
    mid = n // 2
    median = vals[mid] if n % 2 else (vals[mid - 1] + vals[mid]) / 2.0
    return {
        "n": n,
        "median": round(median, 3),
        "mean": round(sum(vals) / n, 3),
        "min": round(vals[0], 3),
        "max": round(vals[-1], 3),
    }


def verify_onnx(path, pin, size=None, allow_unpinned=False):
    """Verify a local ONNX file against its pin; returns (sha256, size_bytes)."""
    if not os.path.isfile(path):
        raise ValueError("ONNX file not found: %s" % os.path.basename(path))
    if not pin and not allow_unpinned:
        raise ValueError("no pinned SHA-256: pass --pin SHA256 (or --allow-unpinned)")
    got_size = os.path.getsize(path)
    if size is not None and got_size != size:
        raise ValueError("size %d != pinned %d" % (got_size, size))
    got = fm.sha256_file(path)
    if pin and got != pin:
        raise ValueError("SHA-256 mismatch (got %s, pinned %s)" % (got, pin))
    return got, got_size


def _ep_for(provider):
    key = (provider or "cpu").strip().lower()
    if key == "cpu":
        return "cpu", cl.CPU_EP
    if key == "directml":
        key = "dml"
    if key not in cl.GPU_EP_FOR:
        raise ValueError("unknown --provider %r (expected cpu, cuda, dml, coreml)" % provider)
    return key, cl.GPU_EP_FOR[key]


def load_session(onnx_path, provider):
    """Load an ONNX session for the requested provider (never silently fake GPU)."""
    import onnxruntime as ort
    key, ep = _ep_for(provider)
    try:
        available = list(ort.get_available_providers())
    except Exception:  # noqa: BLE001
        available = [cl.CPU_EP]
    if key != "cpu" and ep not in available:
        raise RuntimeError("provider %s (%s) is not available on this host "
                           "(available: %s)" % (key, ep, ",".join(available)))
    providers = [cl.CPU_EP] if key == "cpu" else [ep, cl.CPU_EP]
    opts = ort.SessionOptions()
    opts.log_severity_level = 3
    sess = ort.InferenceSession(onnx_path, opts, providers=providers)
    actual = list(sess.get_providers())
    used = "cpu"
    for ep_name, ep_key in ((cl.GPU_EP_FOR.get("cuda"), "cuda"),
                            (cl.GPU_EP_FOR.get("dml"), "dml"),
                            (cl.GPU_EP_FOR.get("coreml"), "coreml")):
        if ep_name and ep_name in actual:
            used = ep_key
            break
    if key != "cpu" and used == "cpu":
        raise RuntimeError("requested provider %s fell back to CPU at session level" % key)
    return sess, used, actual


def export_hint(entry, registry=DEFAULT_REGISTRY):
    """Consent-oriented message for entries exported locally (#626)."""
    return (
        "model %r has no hosted ONNX: export it locally from the pinned "
        "safetensors after the user consents:\n"
        "  python3 -I %s --registry %s --only %s --yes\n"
        "(the script verifies the pinned source SHA-256, exports ONNX in the "
        "pinned environment and verifies the pinned exported SHA-256; "
        "weights never enter the repo)"
        % (entry.get("name"), os.path.join(HERE, "export_graded_models.py"),
           os.path.abspath(registry), entry.get("name")))


def gpu_entry_refusal(entry, provider):
    """Refuse a quantized int8 entry when a GPU provider is requested (#625).

    The int8 ViT graph contains DynamicQuantizeLinear, which has no CUDA
    kernel (#609) and can silently leave most nodes on CPU. Never fake GPU:
    require the pinned fp32 sibling `gpu_entry` instead.
    """
    key = (provider or "cpu").strip().lower()
    if key == "directml":
        key = "dml"
    if key != "cpu" and entry.get("gpu_entry"):
        return ("model %r is a quantized int8 graph and has no GPU kernels "
                "(DynamicQuantizeLinear falls back to CPU under CUDA; #609/#625). "
                "Use --model %s on GPU (fetch it after consent with --only %s), "
                "or --provider cpu"
                % (entry.get("name"), entry.get("gpu_entry"), entry.get("gpu_entry")))
    return None


def _input_tensor(sess, np, png, pre, raw_fn=None):
    return input_tensor_from_file(np, png, pre, raw_fn=raw_fn)


def benchmark_session(sess, pre, fixtures, repeats, np, raw_fn=fr.raw_rgb):
    """Run a session on synthetic PNGs; returns latency stats + scores."""
    pre = normalize_preprocess(pre)
    input_name = sess.get_inputs()[0].name
    if not fixtures:
        raise ValueError("no fixtures to measure")
    # Warmup (not timed).
    warm = _input_tensor(sess, np, fixtures[0][1], pre, raw_fn)
    sess.run(None, {input_name: warm})
    pre_ms, infer_ms, total_ms = [], [], []
    scores = {}
    for name, png in fixtures:
        score = None
        for _ in range(max(1, int(repeats))):
            t0 = time.perf_counter()
            x = _input_tensor(sess, np, png, pre, raw_fn)
            t1 = time.perf_counter()
            out = sess.run(None, {input_name: x})[0]
            t2 = time.perf_counter()
            pre_ms.append((t1 - t0) * 1000.0)
            infer_ms.append((t2 - t1) * 1000.0)
            total_ms.append((t2 - t0) * 1000.0)
            score = score_from_output(out, pre)
        scores[name] = round(score, 6)
    return {
        "scores": scores,
        "preprocess_ms": summarize_ms(pre_ms),
        "infer_ms": summarize_ms(infer_ms),
        "total_ms": summarize_ms(total_ms),
        "runs": len(infer_ms),
    }


def make_fixtures(work, count):
    n = max(1, min(int(count), len(SYNTHETIC)))
    out = []
    for name, src in SYNTHETIC[:n]:
        png = os.path.join(work, name + ".png")
        r = subprocess.run(["ffmpeg", "-nostdin", "-hide_banner", "-v", "error", "-y",
                            "-f", "lavfi", "-i", src, "-frames:v", "1", png],
                           capture_output=True, text=True)
        if r.returncode != 0:
            raise RuntimeError("could not generate synthetic fixture %s: %s"
                               % (name, r.stderr[-200:]))
        out.append((name, png))
    return out


def _parse_preprocess(text):
    if not text:
        raise ValueError("--preprocess is required with --onnx (JSON string or file path)")
    if os.path.isfile(text):
        with open(text, encoding="utf-8") as fh:
            data = json.load(fh)
    else:
        try:
            data = json.loads(text)
        except ValueError as exc:
            raise ValueError("--preprocess is not valid JSON: %s" % exc)
    return normalize_preprocess(data)


def score_paths(sess, pre, paths, out_path, np, raw_fn=fr.raw_rgb):
    """Score local image paths with a candidate model -> path,score CSV (local)."""
    pre = normalize_preprocess(pre)
    input_name = sess.get_inputs()[0].name
    parent = os.path.dirname(os.path.abspath(out_path))
    os.makedirs(parent, exist_ok=True)
    n = 0
    with open(out_path, "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["path", "score"])
        for p in paths:
            x = _input_tensor(sess, np, p, pre, raw_fn)
            out = sess.run(None, {input_name: x})[0]
            w.writerow([p, "%.6f" % score_from_output(out, pre)])
            n += 1
    return n


def build_parser():
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter,
        allow_abbrev=False)
    ap.add_argument("--registry", default=DEFAULT_REGISTRY)
    ap.add_argument("--models-dir", help="model cache (default: fetch_models.default_models_dir())")
    ap.add_argument("--list", action="store_true", help="list registry candidates")
    ap.add_argument("--model", help="registry entry name")
    ap.add_argument("--onnx", help="explicit ONNX path (requires --pin)")
    ap.add_argument("--pin", help="pinned SHA-256 for --onnx")
    ap.add_argument("--size", type=int, help="pinned size in bytes for --onnx")
    ap.add_argument("--preprocess", help="JSON string or file with size/mean/std/nsfw_index")
    ap.add_argument("--resize-filter", choices=("bilinear", "catmullrom"),
                    help="override preprocess.resize_filter for parity measurements "
                         "(default: registry value, else bilinear)")
    ap.add_argument("--allow-unpinned", action="store_true",
                    help="allow --onnx without a SHA-256 pin (prints a warning)")
    ap.add_argument("--provider", default="cpu",
                    help="onnxruntime provider: cpu (default), cuda, dml, coreml")
    ap.add_argument("--repeat", type=int, default=3, help="timed runs per fixture (default 3)")
    ap.add_argument("--fixtures", type=int, default=len(SYNTHETIC),
                    help="number of synthetic fixtures to run (default all)")
    ap.add_argument("--score-paths", help="local file listing image paths to score")
    ap.add_argument("--scores-out", help="output CSV for --score-paths (path,score)")
    ap.add_argument("--json", action="store_true", help="machine-readable stdout")
    ap.add_argument("--out", help="write the JSON report to this local file")
    return ap


def main(argv=None):
    ml.fix_stdio()
    ap = build_parser()
    a = ap.parse_args(argv)

    if a.list:
        try:
            models = load_registry(a.registry)
        except (OSError, ValueError) as exc:
            sys.exit("cannot read registry: %s" % exc)
        for m in models:
            pre = m.get("preprocess") or {}
            if pre and pre.get("sensitive_indices") is not None:
                detail = "size=%s sensitive_idx=%s/%s" % (
                    pre.get("size"),
                    "+".join(str(i) for i in pre["sensitive_indices"]),
                    pre.get("sensitive_reduce", "sum"))
            elif pre:
                detail = "size=%s nsfw_idx=%s" % (pre.get("size"), pre.get("nsfw_index"))
            else:
                detail = "no preprocess"
            if m.get("gpu_entry"):
                detail += " gpu_entry=%s" % m["gpu_entry"]
            if m.get("export"):
                detail += " export=local"
            print("%-28s %-10s %-12s %-12s %s" % (
                m.get("name"), m.get("status", "ready"),
                fm.fmt_size(m.get("size")),
                (m.get("licence") or "").split(" (")[0],
                detail))
            if m.get("sha256"):
                print("  sha256 %s  %s" % (m["sha256"], (m.get("urls") or [""])[0]))
        return 0

    if not a.model and not a.onnx:
        ap.error("one of --list, --model or --onnx is required")
    if a.repeat < 1:
        ap.error("--repeat must be >= 1")

    name = "custom"
    licence = "unknown (unpinned custom ONNX)"
    entry = None
    if a.model:
        try:
            entry = registry_entry(a.model, a.registry)
        except (OSError, ValueError) as exc:
            sys.exit("cannot read registry: %s" % exc)
        if entry is None:
            sys.exit("unknown model %r (use --list)" % a.model)
        if entry.get("status", "ready") != "ready":
            sys.exit("model %r is not runnable (status %r): %s"
                     % (a.model, entry.get("status"), entry.get("disclosure", "")))
        name = entry["name"]
        licence = entry.get("licence", "unknown")
        refusal = gpu_entry_refusal(entry, a.provider)
        if refusal:
            sys.exit(refusal)
        mdir = a.models_dir or fm.default_models_dir()
        path = fm.model_path(mdir, entry)
        try:
            sha, size = verify_onnx(path, entry.get("sha256"), entry.get("size"))
        except ValueError as exc:
            if entry.get("export"):
                sys.exit("%s (%s); %s" % (exc, entry["name"],
                                          export_hint(entry, a.registry)))
            sys.exit("%s (%s); download it with: python3 -I %s --manifest %s --only %s --yes"
                     % (exc, entry["name"], os.path.join(HERE, "fetch_models.py"),
                        a.registry, entry["name"]))
        try:
            pre = normalize_preprocess(entry.get("preprocess"))
        except ValueError as exc:
            sys.exit("invalid preprocess in registry for %s: %s" % (name, exc))
        if a.resize_filter:
            pre["resize_filter"] = a.resize_filter
    else:
        path = a.onnx
        try:
            sha, size = verify_onnx(path, a.pin, a.size, a.allow_unpinned)
            pre = _parse_preprocess(a.preprocess)
        except ValueError as exc:
            sys.exit(str(exc))
        if a.resize_filter:
            pre["resize_filter"] = a.resize_filter
        if not a.pin:
            sys.stderr.write("warning: running an UNPINNED ONNX (--allow-unpinned)\n")

    try:
        import numpy as np
    except ImportError:
        sys.exit("bakeoff needs numpy + onnxruntime (skill venv / MEDIA_SENSITIVE_PYTHON)")
    t_load0 = time.perf_counter()
    try:
        sess, provider_used, actual_eps = load_session(path, a.provider)
    except ImportError:
        sys.exit("bakeoff needs onnxruntime (skill venv / MEDIA_SENSITIVE_PYTHON)")
    except (RuntimeError, ValueError) as exc:
        sys.exit(str(exc))
    load_ms = round((time.perf_counter() - t_load0) * 1000.0, 3)

    try:
        input_name = sess.get_inputs()[0].name
        output_name = sess.get_outputs()[0].name
        if a.score_paths:
            if not a.scores_out:
                ap.error("--scores-out is required with --score-paths")
            with open(a.score_paths, encoding="utf-8") as fh:
                paths = [ln.strip() for ln in fh if ln.strip() and not ln.startswith("#")]
            n = score_paths(sess, pre, paths, a.scores_out, np)
            print("scored %d local image path(s) with %s (local CSV written)" % (n, name))
            return 0
        with tempfile.TemporaryDirectory(prefix="bakeoff-") as work:
            fixtures = make_fixtures(work, a.fixtures)
            t0 = time.perf_counter()
            result = benchmark_session(sess, pre, fixtures, a.repeat, np)
            wall = time.perf_counter() - t0
        report = {
            "tool": "media-sensitive-bakeoff",
            "version": VERSION,
            "model": name,
            "licence": licence,
            "sha256": sha,
            "size_bytes": size,
            "provider_requested": a.provider,
            "provider_used": provider_used,
            "execution_providers": actual_eps,
            "input_name": input_name,
            "output_name": output_name,
            "preprocess": pre,
            "fixtures": len(fixtures),
            "repeat": a.repeat,
            "load_ms": load_ms,
            "benchmark_wall_ms": round(wall * 1000.0, 3),
            "preprocess_ms": result["preprocess_ms"],
            "infer_ms": result["infer_ms"],
            "total_ms": result["total_ms"],
            "scores": result["scores"],
            "quality_metrics": "pending owner labels (review rate at equal recall not measured)",
        }
    except Exception as exc:  # noqa: BLE001
        sys.exit("bakeoff failed: %s" % exc)

    if a.out:
        try:
            with open(a.out, "w", encoding="utf-8") as fh:
                json.dump(report, fh, indent=1, sort_keys=True)
                fh.write("\n")
        except OSError as exc:
            sys.exit("cannot write report: %s" % exc)

    if a.json:
        print(json.dumps(report, indent=1, sort_keys=True))
    else:
        print("bakeoff: %s (%s)" % (name, licence))
        print("  sha256 %s  size %d bytes" % (sha, size))
        print("  provider requested=%s used=%s (%s)"
              % (a.provider, provider_used, ",".join(actual_eps)))
        print("  fixtures=%d repeat=%d  infer_ms median=%.3f mean=%.3f  total_ms median=%.3f"
              % (len(fixtures), a.repeat, report["infer_ms"]["median"],
                 report["infer_ms"]["mean"], report["total_ms"]["median"]))
        for fname, score in sorted(report["scores"].items()):
            print("  score %-18s %.4f" % (fname, score))
        print("  quality metrics: %s" % report["quality_metrics"])
    return 0


if __name__ == "__main__":
    sys.exit(main())
