#!/usr/bin/env python3
"""Opt-in embedding/text bakeoff for media-declutter (DECLUTTER-MODEL #640).

Usage:
  python3 -I declutter_bakeoff.py --list
  python3 -I declutter_bakeoff.py --mock mock.json --vectors vectors.json \
      --labels labels.csv [--inventory inventory.csv] --json
  python3 -I declutter_bakeoff.py --model clip-vit-b32-vision-int8 \
      --vectors vectors.json --labels labels.csv [--pad-square] --out report.json

What it does
- scores already-labelled local samples (or explicit paths) with an opt-in
  vision embedding model and/or the PP-OCRv5 text detector;
- zero-shot classes keep / meme / card / ad / other use PRECOMPUTED text
  vectors from the owner (no text vectors are invented or bundled);
- compares three ranking modes: existing metadata cues, zero-shot junk score,
  and zero-shot + text-area ratio (weighted average, `--alpha`);
- `junk_score` only sorts candidates: the runner never writes a label, never
  auto-clears/moves media and never propagates a label across a perceptual-
  hash group (phash groups, when requested, are diagnostics only);
- reports aggregate counts/metrics only (no paths/names); optional
  --scores-out is a private local CSV of scores (no label column);
- --pad-square tests the full-frame letterbox against the model's center crop
  (tall cards lose headlines under center crop);
- weights are never downloaded here: only cached, hash-verified files are
  used (see declutter_fetch_models.py for the consent-gated fetch);
- mock mode (--mock FILE) exercises scoring/metrics with no download, no
  numpy and no onnxruntime (CI-safe).

Exit codes: 0 ok, 1 refused/failed (bad args/data, missing model, missing
numpy/onnxruntime), 2 usage error.
"""
import argparse
import csv
import json
import math
import os
import statistics
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import declutter_fetch_models as dfm  # noqa: E402
import declutter_phash as phash  # noqa: E402
import medialib as ml  # noqa: E402

VERSION = "2.0.16"
DEFAULT_REGISTRY = os.path.join(HERE, "declutter_bakeoff_models.json")
ALL_LABELS = ("keep", "meme", "card", "ad", "other")
JUNK_LABELS = ("meme", "card", "ad")
VALID_MODES = ("cues", "zero_shot", "zero_shot+text_ratio")
FIT_CHOICES = ("center_crop", "pad_square", "stretch")
RESAMPLE_CHOICES = ("bilinear", "bicubic")
FF = ["ffmpeg", "-nostdin", "-hide_banner", "-v", "error"]
DEFAULT_ZERO_SHOT_SCALE = 20.0
DEFAULT_ALPHA = 0.5
VENV_RECIPE = ("create an isolated venv under the user cache (after consent): "
               "<py> -m venv \"$XDG_CACHE_HOME/media-declutter/venv\" && "
               "\"$XDG_CACHE_HOME/media-declutter/venv/bin/pip\" install numpy "
               "onnxruntime==1.32.0 ; run this script with that venv's python")


def load_registry(path=DEFAULT_REGISTRY):
    with open(path, encoding="utf-8") as fh:
        data = json.load(fh)
    models = data.get("models")
    if not isinstance(models, list):
        raise ValueError("registry has no models list")
    return data, models


def registry_meta(path=DEFAULT_REGISTRY):
    data, models = load_registry(path)
    return {
        "models": models,
        "rejected": data.get("rejected") or [],
        "labels": data.get("labels") or list(ALL_LABELS),
        "junk_labels": data.get("junk_labels") or list(JUNK_LABELS),
        "prompts": data.get("prompts") or {},
    }


def registry_entry(name, path=DEFAULT_REGISTRY):
    for m in load_registry(path)[1]:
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
                or any(isinstance(v, bool) or not isinstance(v, (int, float))
                       for v in vals):
            raise ValueError("preprocess.%s must be three numbers" % label)
    if any(float(v) == 0 for v in std):
        raise ValueError("preprocess.std entries must be non-zero")
    norm = pre.get("normalize", True)
    if not isinstance(norm, bool):
        raise ValueError("preprocess.normalize must be true|false")
    fit = pre.get("fit", "center_crop")
    if fit not in FIT_CHOICES:
        raise ValueError("preprocess.fit must be %s" % "|".join(FIT_CHOICES))
    resample = pre.get("resample", "bilinear")
    if resample not in RESAMPLE_CHOICES:
        raise ValueError("preprocess.resample must be bilinear|bicubic")
    threshold = pre.get("threshold", 0.3)
    if isinstance(threshold, bool) or not isinstance(threshold, (int, float)) \
            or not (0.0 < float(threshold) < 1.0):
        raise ValueError("preprocess.threshold must be in (0, 1)")
    out = dict(pre)
    out["size"] = size
    out["mean"] = [float(v) for v in mean]
    out["std"] = [float(v) for v in std]
    out["normalize"] = norm
    out["fit"] = fit
    out["resample"] = resample
    out["threshold"] = float(threshold)
    return out


def fit_recipe(size, fit, resample):
    flags = "bicubic" if resample == "bicubic" else "bilinear"
    # format=rgb24 BEFORE pad/crop so odd-dimension 4:2:0 JPEGs do not fail
    # chroma-subsampling constraints; pad is centred (letterbox).
    prefix = "format=rgb24,"
    if fit == "center_crop":
        return (prefix + "scale=%d:%d:force_original_aspect_ratio=increase:"
                "flags=%s,crop=%d:%d,format=rgb24"
                % (size, size, flags, size, size))
    if fit == "pad_square":
        return (prefix + "pad=w='max(iw,ih)':h='max(iw,ih)':"
                "x='(ow-iw)/2':y='(oh-ih)/2':color=black,"
                "scale=%d:%d:flags=%s,format=rgb24" % (size, size, flags))
    return prefix + "scale=%d:%d:flags=%s,format=rgb24" % (size, size, flags)


def decode_raw(path, size, fit="center_crop", resample="bilinear", timeout=120):
    """Decode one image/video frame to raw rgb24 bytes at size x size.

    P1: cloud placeholders are never read.  Fit is center_crop (CLIP default),
    pad_square (full-frame letterbox) or stretch.
    """
    if not os.path.isfile(path):
        raise ValueError("media file missing")
    if ml.is_placeholder(path):
        raise ValueError("cloud placeholder (never read)")
    vf = fit_recipe(int(size), fit, resample)
    cmd = FF + ["-i", path, "-frames:v", "1", "-an", "-vf", vf,
                "-f", "rawvideo", "-pix_fmt", "rgb24", "-"]
    try:
        p = subprocess.run(cmd, capture_output=True, timeout=timeout)
    except (OSError, subprocess.SubprocessError) as exc:
        raise RuntimeError("ffmpeg decode failed: %s" % exc)
    want = int(size) * int(size) * 3
    if p.returncode != 0 or len(p.stdout) != want:
        raise RuntimeError("ffmpeg decode failed (rc=%s, bytes=%d, want=%d)"
                           % (p.returncode, len(p.stdout), want))
    return p.stdout


def raw_to_numpy(np, raw, size, pre):
    x = np.frombuffer(raw, dtype=np.uint8).reshape(size, size, 3).astype(np.float32)
    if pre.get("normalize", True):
        x = x / 255.0
        x = (x - np.array(pre["mean"], dtype=np.float32)) \
            / np.array(pre["std"], dtype=np.float32)
    return np.ascontiguousarray(x.transpose(2, 0, 1)[None].astype(np.float32))


def normalize_vec(values):
    vals = [float(v) for v in values]
    if not vals:
        raise ValueError("empty vector")
    if any(math.isnan(v) or math.isinf(v) for v in vals):
        raise ValueError("vector contains NaN/Inf")
    norm = math.sqrt(sum(v * v for v in vals))
    if norm <= 0.0:
        raise ValueError("zero-norm vector")
    return [v / norm for v in vals]


def load_text_vectors(path):
    """Load precomputed zero-shot text vectors from a JSON file.

    Accepted shape: {"keep": [...], "meme": [...], ...} or
    {"vectors": {...}, "dim": N}.  All five classes must be present and have
    the same positive dimension; vectors are L2-normalised here.
    """
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError) as exc:
        raise ValueError("cannot read text vectors: %s" % exc)
    if isinstance(data, dict) and isinstance(data.get("vectors"), dict):
        data = data["vectors"]
    if not isinstance(data, dict):
        raise ValueError("text vectors must be a JSON object label -> vector")
    missing = [lab for lab in ALL_LABELS if lab not in data]
    if missing:
        raise ValueError("text vectors missing label(s): %s" % ", ".join(missing))
    vectors, dim = {}, None
    for lab in ALL_LABELS:
        vals = data[lab]
        if not isinstance(vals, (list, tuple)):
            raise ValueError("text vector %r must be a list" % lab)
        if dim is None:
            dim = len(vals)
        elif len(vals) != dim:
            raise ValueError("text vectors have inconsistent dimensions")
        vectors[lab] = normalize_vec(vals)
    if not dim:
        raise ValueError("text vectors are empty")
    return vectors, dim


def cosine(a, b):
    if len(a) != len(b):
        raise ValueError("vector dimensions differ (%d vs %d)" % (len(a), len(b)))
    na = math.sqrt(sum(v * v for v in a))
    nb = math.sqrt(sum(v * v for v in b))
    if na <= 0 or nb <= 0:
        raise ValueError("zero-norm vector in cosine")
    return sum(x * y for x, y in zip(a, b)) / (na * nb)


def softmax(vals):
    if not vals:
        raise ValueError("empty softmax input")
    m = max(vals)
    exps = [math.exp(v - m) for v in vals]
    total = sum(exps)
    if total <= 0:
        raise ValueError("bad softmax total")
    return [e / total for e in exps]


def zero_shot_probabilities(embedding, vectors, scale=DEFAULT_ZERO_SHOT_SCALE):
    labels = list(ALL_LABELS)
    vec = normalize_vec(embedding)
    scores = []
    for lab in labels:
        tv = vectors.get(lab)
        if tv is None:
            raise ValueError("missing text vector %r" % lab)
        scores.append(cosine(vec, tv) * float(scale))
    probs = softmax(scores)
    return {lab: probs[i] for i, lab in enumerate(labels)}


def junk_score_from_probs(probs, junk_labels=JUNK_LABELS):
    val = sum(float(probs.get(l, 0.0)) for l in junk_labels)
    return min(1.0, max(0.0, val))


def _flatten_floats(obj):
    if hasattr(obj, "tolist"):
        obj = obj.tolist()
    out = []

    def walk(v):
        if isinstance(v, (list, tuple)):
            for x in v:
                walk(x)
        else:
            out.append(float(v))

    walk(obj)
    if not out:
        raise ValueError("empty model output")
    return out


def embedding_from_output(output, np=None):
    """Turn a model output into one L2-normalised embedding vector.

    Handles (batch, dim) and (batch, tokens, dim) outputs (mean-pools tokens).
    """
    if np is not None:
        arr = np.asarray(output)
        if arr.ndim == 3:
            arr = arr.mean(axis=1)
        if arr.ndim == 2:
            arr = arr[0]
        vals = [float(v) for v in arr.reshape(-1)]
    else:
        vals = _flatten_floats(output)
    return normalize_vec(vals)


def pick_output_index(sess, preferred_substrings, required=False):
    """Pick the session output whose name matches a preferred substring.

    Vision exports often expose last_hidden_state and the projected embedding;
    the projected embedding is the one in text-vector space.  When required
    is True and no name matches, raises instead of silently returning output 0
    (wrong features would score without a dimension error when hidden size ==
    projection size).  With required False it falls back to output 0.
    """
    outs = list(sess.get_outputs() or [])
    prefs = tuple(p.lower() for p in preferred_substrings)
    names = [str(getattr(out, "name", out) or "") for out in outs]
    for i, name in enumerate(names):
        low = name.lower()
        if any(p in low for p in prefs):
            return i
    if required:
        raise ValueError("no preferred model output found among %s; pass "
                         "--embedding-output NAME explicitly" % names)
    return 0


def find_named_output(sess, name):
    """Exact output index by name (for an explicit --embedding-output)."""
    outs = list(sess.get_outputs() or [])
    names = [str(getattr(out, "name", out) or "") for out in outs]
    for i, out_name in enumerate(names):
        if out_name == name:
            return i
    raise ValueError("model output %r not found (available: %s)"
                     % (name, names))


def probe_size(path, timeout=30):
    """(width, height) of the first media stream via ffprobe, or None."""
    try:
        p = subprocess.run(
            ["ffprobe", "-v", "error", "-select_streams", "v:0",
             "-show_entries", "stream=width,height", "-of", "csv=p=0", path],
            capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.SubprocessError):
        return None
    if p.returncode != 0:
        return None
    for line in (p.stdout or "").splitlines():
        parts = [x.strip() for x in line.split(",")]
        if len(parts) >= 2:
            try:
                w, h = int(parts[0]), int(parts[1])
            except ValueError:
                continue
            if w > 0 and h > 0:
                return w, h
    return None


def text_area_ratio(output, threshold=0.3, content_fraction=1.0):
    """Fraction of the text-detector probability map above threshold (0..1).

    `content_fraction` (default 1.0) rescales the denominator for letterboxed
    pad_square inputs so padding bars do not dilute the text-area feature.
    """
    vals = _flatten_floats(output)
    if any(v < 0.0 or v > 1.0 for v in vals):
        vals = [1.0 / (1.0 + math.exp(-max(-50.0, min(50.0, v)))) for v in vals]
    hits = sum(1 for v in vals if v >= float(threshold))
    ratio = hits / float(len(vals))
    frac = float(content_fraction)
    if not (0.0 < frac <= 1.0):
        raise ValueError("content_fraction must be in (0, 1]")
    if frac < 1.0:
        ratio = min(1.0, ratio / frac)
    return round(ratio, 6)


def cues_score(row):
    cls = str((row or {}).get("class") or "").strip()
    if cls == "junk-candidate":
        return 1.0
    if cls == "review":
        return 0.5
    return 0.0


def combined_score(zero_shot_junk, text_ratio, alpha=DEFAULT_ALPHA):
    alpha = float(alpha)
    if not (0.0 <= alpha <= 1.0):
        raise ValueError("alpha must be in [0, 1]")
    z = min(1.0, max(0.0, float(zero_shot_junk)))
    t = min(1.0, max(0.0, float(text_ratio)))
    return round(alpha * z + (1.0 - alpha) * t, 6)


def roc_auc(labels, scores):
    """Rank-based ROC AUC with half credit for ties; None if one class only."""
    pairs = list(zip([bool(v) for v in labels], [float(s) for s in scores]))
    pos = [s for y, s in pairs if y]
    neg = [s for y, s in pairs if not y]
    if not pos or not neg:
        return None
    wins = 0.0
    for p in pos:
        for n in neg:
            if p > n:
                wins += 1.0
            elif p == n:
                wins += 0.5
    return round(wins / float(len(pos) * len(neg)), 6)


def recall_at_fpr(labels, scores, max_fpr=0.01):
    """Best junk recall among score thresholds with keeper FPR <= max_fpr."""
    pairs = sorted(zip([float(s) for s in scores], [bool(v) for v in labels]),
                   key=lambda t: t[0], reverse=True)
    n_junk = sum(1 for _s, y in pairs if y)
    n_keep = len(pairs) - n_junk
    if n_junk == 0 or n_keep == 0:
        return {"found": False, "max_fpr": float(max_fpr), "recall": None,
                "false_flag_rate": None, "threshold": None,
                "n_junk": n_junk, "n_keep": n_keep}
    best = None
    for i in range(len(pairs)):
        threshold = pairs[i][0]
        if i + 1 < len(pairs) and pairs[i + 1][0] == threshold:
            continue
        # include all items with score >= threshold (ties included)
        tp = sum(1 for s, y in pairs if s >= threshold and y)
        fp = sum(1 for s, y in pairs if s >= threshold and not y)
        fpr = fp / float(n_keep)
        recall = tp / float(n_junk)
        if fpr <= float(max_fpr) + 1e-12:
            if best is None or recall > best["recall"]:
                best = {"found": True, "max_fpr": float(max_fpr),
                        "recall": round(recall, 6),
                        "false_flag_rate": round(fpr, 6),
                        "threshold": round(threshold, 6),
                        "tp": tp, "fp": fp, "n_junk": n_junk, "n_keep": n_keep}
    if best is None:
        return {"found": False, "max_fpr": float(max_fpr), "recall": None,
                "false_flag_rate": None, "threshold": None,
                "n_junk": n_junk, "n_keep": n_keep}
    return best


def fpr_at_recall(labels, scores, floor=0.95):
    """Lowest keeper FPR needed to reach `floor` junk recall."""
    pairs = sorted(zip([float(s) for s in scores], [bool(v) for v in labels]),
                   key=lambda t: t[0], reverse=True)
    n_junk = sum(1 for _s, y in pairs if y)
    n_keep = len(pairs) - n_junk
    if n_junk == 0 or n_keep == 0:
        return {"found": False, "recall_floor": float(floor),
                "false_flag_rate": None, "threshold": None}
    best = None
    for i in range(len(pairs)):
        threshold = pairs[i][0]
        if i + 1 < len(pairs) and pairs[i + 1][0] == threshold:
            continue
        tp = sum(1 for s, y in pairs if s >= threshold and y)
        fp = sum(1 for s, y in pairs if s >= threshold and not y)
        recall = tp / float(n_junk)
        if recall >= float(floor) - 1e-12:
            fpr = fp / float(n_keep)
            if best is None or fpr < best["false_flag_rate"]:
                best = {"found": True, "recall_floor": float(floor),
                        "recall": round(recall, 6),
                        "false_flag_rate": round(fpr, 6),
                        "threshold": round(threshold, 6)}
    if best is None:
        return {"found": False, "recall_floor": float(floor),
                "false_flag_rate": None, "threshold": None}
    return best


def summarize_scores(scores):
    vals = sorted(float(s) for s in scores)
    if not vals:
        return {"n": 0, "min": None, "median": None, "max": None}
    return {"n": len(vals), "min": round(vals[0], 6),
            "median": round(statistics.median(vals), 6),
            "max": round(vals[-1], 6)}


def evaluate_modes(labels, mode_scores, max_fpr=0.01, recall_floor=0.95):
    labs = [l == "junk" for l in labels]
    out = {"n": len(labs),
           "n_keep": sum(1 for y in labs if not y),
           "n_junk": sum(1 for y in labs if y), "modes": {}}
    for mode in VALID_MODES:
        if mode not in mode_scores:
            continue
        sc = mode_scores[mode]
        out["modes"][mode] = {
            "auc": roc_auc(labs, sc),
            "recall_at_keep_fpr_1pct": recall_at_fpr(labs, sc, max_fpr),
            "fpr_at_junk_recall_95pct": fpr_at_recall(labs, sc, recall_floor),
            "score_summary": summarize_scores(sc),
        }
    out["note"] = ("junk_score only sorts candidates; no threshold is written "
                   "and no label is propagated across a perceptual-hash group")
    return out


def load_labels(path):
    try:
        fh = open(path, newline="", encoding="utf-8-sig")
    except OSError as exc:
        raise ValueError("cannot read labels: %s" % exc)
    rows, unlabelled, seen = [], 0, {}
    with fh:
        reader = csv.DictReader(fh)
        fields = reader.fieldnames or []
        if "path" not in fields or "label" not in fields:
            raise ValueError("labels.csv needs `path` and `label` columns")
        for lineno, row in enumerate(reader, 2):
            p = (row.get("path") or "").strip()
            if not p:
                continue
            raw = (row.get("label") or "").strip().lower()
            if not raw:
                unlabelled += 1
                continue
            if raw not in ("keep", "junk"):
                raise ValueError("labels row %d has unknown label %r (use keep/junk)"
                                 % (lineno, raw[:30]))
            k = ml.norm_path_key(p)
            if k in seen:
                raise ValueError("labels row %d repeats a path already labelled "
                                 "on row %d" % (lineno, seen[k]))
            seen[k] = lineno
            rows.append({"path": p, "label": raw,
                         "class": (row.get("class") or "").strip(),
                         "subclass": (row.get("subclass") or "").strip(),
                         "reasons": (row.get("reasons") or "").strip()})
    if not rows:
        raise ValueError("labels.csv has no labelled rows")
    return rows, unlabelled


def load_inventory_map(path):
    try:
        fh = open(path, newline="", encoding="utf-8-sig")
    except OSError as exc:
        raise ValueError("cannot read inventory: %s" % exc)
    out = {}
    with fh:
        reader = csv.DictReader(fh)
        if "path" not in (reader.fieldnames or []):
            raise ValueError("inventory needs a path column")
        for row in reader:
            p = (row.get("path") or "").strip()
            if p:
                out[ml.norm_path_key(p)] = row
    return out


def _mock_lookup(mapping, path, what):
    if not isinstance(mapping, dict):
        raise ValueError("mock %s must be an object" % what)
    for key in (path, os.path.basename(path)):
        if key in mapping:
            return mapping[key]
    nk = ml.norm_path_key(path)
    for k, v in mapping.items():
        if ml.norm_path_key(k) == nk:
            return v
    raise ValueError("mock %s has no entry for an item" % what)


def resolve_provider(requested="cpu", available=()):
    """Return (providers, used, warning); adapted from the sensitive backend."""
    key = (requested or "cpu").strip().lower()
    if key == "directml":
        key = "dml"
    if key == "cpu":
        return ["CPUExecutionProvider"], "cpu", None
    ep_for = {"cuda": "CUDAExecutionProvider", "dml": "DmlExecutionProvider",
              "coreml": "CoreMLExecutionProvider"}
    if key not in ep_for:
        raise ValueError("unknown --provider %r (expected cpu, cuda, dml, coreml)"
                         % requested)
    if ep_for[key] not in set(available or ()):
        raise RuntimeError("provider %s (%s) is not available on this host "
                           "(available: %s); never silently faking GPU"
                           % (key, ep_for[key], ", ".join(available or ())))
    return [ep_for[key], "CPUExecutionProvider"], key, None


def load_session(onnx_path, provider="cpu"):
    """Load an ONNX session with explicit provider read-back (never fake GPU)."""
    try:
        import onnxruntime as ort
    except ImportError as exc:
        raise RuntimeError("onnxruntime missing (%s); %s" % (exc, VENV_RECIPE))
    try:
        available = list(ort.get_available_providers())
    except Exception:  # noqa: BLE001
        available = ["CPUExecutionProvider"]
    providers, used, _warning = resolve_provider(provider, available)
    opts = ort.SessionOptions()
    opts.log_severity_level = 3
    sess = ort.InferenceSession(onnx_path, opts, providers=providers)
    actual = list(sess.get_providers())
    if used != "cpu" and not any("CPUExecutionProvider" not in ep for ep in actual):
        raise RuntimeError("provider %s fell back to CPU at session level" % used)
    return sess, usage_provider(actual, used), actual


def usage_provider(actual, requested_used):
    for ep, key in (("CUDAExecutionProvider", "cuda"),
                    ("DmlExecutionProvider", "dml"),
                    ("CoreMLExecutionProvider", "coreml")):
        if ep in actual:
            return key
    return "cpu"


def run_embedding(sess, np, pre, path, fit_override=None, timeout=120,
                  output_name=None):
    fit = fit_override or pre["fit"]
    raw = decode_raw(path, pre["size"], fit, pre["resample"], timeout=timeout)
    x = raw_to_numpy(np, raw, pre["size"], pre)
    input_name = sess.get_inputs()[0].name
    outputs = sess.run(None, {input_name: x})
    if output_name:
        idx = find_named_output(sess, output_name)
    else:
        idx = pick_output_index(
            sess, ("image_embeds", "pooler_output", "sentence_embedding",
                   "embedding"), required=True)
    out = outputs[idx] if idx < len(outputs) else outputs[0]
    return embedding_from_output(out, np)


def run_text_ratio(sess, np, pre, path, fit_override=None, timeout=120):
    fit = fit_override or pre["fit"]
    raw = decode_raw(path, pre["size"], fit, pre["resample"], timeout=timeout)
    x = raw_to_numpy(np, raw, pre["size"], pre)
    input_name = sess.get_inputs()[0].name
    outputs = sess.run(None, {input_name: x})
    idx = pick_output_index(sess, ("det", "prob", "predict"))
    out = outputs[idx] if idx < len(outputs) else outputs[0]
    content_fraction = 1.0
    if fit == "pad_square":
        geom = probe_size(path)
        if geom:
            w, h = geom
            side = float(max(w, h))
            content_fraction = (float(w) * float(h)) / (side * side)
    return text_area_ratio(out, pre.get("threshold", 0.3), content_fraction)


def _skip_reason(exc):
    """Short aggregate skip-reason token (no paths, P12)."""
    msg = str(exc).lower()
    if isinstance(exc, OSError):
        return "os_error"
    if "placeholder" in msg:
        return "placeholder"
    if "no entry for an item" in msg:
        return "mock_missing"
    if "missing" in msg:
        return "missing"
    if "dimension" in msg:
        return "dimension_mismatch"
    if "decode" in msg or "ffmpeg" in msg:
        return "decode_error"
    if isinstance(exc, RuntimeError):
        return "runtime_error"
    return "value_error"


def _parse_modes(text):
    modes = [m.strip() for m in (text or "").split(",") if m.strip()]
    if not modes:
        raise ValueError("--modes cannot be empty")
    for m in modes:
        if m not in VALID_MODES:
            raise ValueError("unknown mode %r (valid: %s)"
                             % (m, ", ".join(VALID_MODES)))
    return modes


def build_parser():
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter,
        allow_abbrev=False)
    ap.add_argument("--registry", default=DEFAULT_REGISTRY)
    ap.add_argument("--models-dir", help="model cache (default: declutter_fetch_models.default_models_dir())")
    ap.add_argument("--list", action="store_true", help="list registry candidates")
    ap.add_argument("--model", help="registry embedder name")
    ap.add_argument("--text-model", help="registry text-detector name (PP-OCRv5)")
    ap.add_argument("--mock", help="mock JSON (embeddings/text_ratio/vectors; no download, no numpy)")
    ap.add_argument("--vectors", help="precomputed zero-shot text vectors JSON")
    ap.add_argument("--labels", help="local labels.csv (keep/junk; review_ui format)")
    ap.add_argument("--inventory", help="PRIVATE inventory CSV for cue/class joins")
    ap.add_argument("--paths", help="local file listing image paths (no labels)")
    ap.add_argument("--modes", default=",".join(VALID_MODES),
                    help="comma-separated modes: cues,zero_shot,zero_shot+text_ratio")
    ap.add_argument("--alpha", type=float, default=DEFAULT_ALPHA,
                    help="zero_shot weight in combined score (default 0.5)")
    ap.add_argument("--fit", choices=FIT_CHOICES,
                    help="override preprocess fit (center_crop|pad_square|stretch)")
    ap.add_argument("--pad-square", action="store_true",
                    help="shortcut for --fit pad_square (full-frame letterbox)")
    ap.add_argument("--embedding-output",
                    help="explicit ONNX output name for the projected embedding "
                         "(default: prefer image_embeds/embedding, else fail)")
    ap.add_argument("--provider", default="cpu",
                    help="onnxruntime provider: cpu (default), cuda, dml, coreml")
    ap.add_argument("--phash", action="store_true",
                    help="report near-duplicate perceptual-hash group counts only "
                         "(diagnostic; never changes scores or labels)")
    ap.add_argument("--scores-out", help="private local CSV path,cues,zero_shot,text_ratio,combined")
    ap.add_argument("--out", help="aggregate JSON report (counts only, no paths)")
    ap.add_argument("--json", action="store_true", help="machine-readable stdout")
    return ap


def main(argv=None):
    ml.fix_stdio()
    ap = build_parser()
    a = ap.parse_args(argv)

    if a.list:
        try:
            meta = registry_meta(a.registry)
        except (OSError, ValueError) as exc:
            sys.exit("cannot read registry: %s" % exc)
        for m in meta["models"]:
            pre = m.get("preprocess") or {}
            print("%-26s %-12s %-9s %-12s %s" % (
                m["name"], m.get("status", "ready"), dfm.fmt_size(m.get("size")),
                (m.get("licence") or "").split(" (")[0],
                "size=%s fit=%s" % (pre.get("size"), pre.get("fit"))))
            if m.get("sha256"):
                print("  sha256 %s  %s" % (m["sha256"], (m.get("urls") or [""])[0]))
        for r in meta["rejected"]:
            print("%-26s %-12s %s | %s" % (r.get("name"), "rejected",
                                           r.get("licence", ""), r.get("reason", "")))
        return 0

    if not a.model and not a.mock:
        ap.error("one of --list, --model or --mock is required (opt-in)")
    if not a.labels and not a.paths:
        ap.error("--labels or --paths is required")
    try:
        modes = _parse_modes(a.modes)
    except ValueError as exc:
        ap.error(str(exc))
    if not (0.0 <= a.alpha <= 1.0):
        ap.error("--alpha must be in [0, 1]")
    if a.pad_square and a.fit and a.fit != "pad_square":
        ap.error("--pad-square conflicts with --fit %s" % a.fit)

    try:
        meta = registry_meta(a.registry)
        vectors = None
        mock = None
        mock_vectors = None
        if a.mock:
            try:
                with open(a.mock, encoding="utf-8") as fh:
                    mock = json.load(fh)
            except (OSError, ValueError) as exc:
                raise ValueError("cannot read mock file: %s" % exc)
            if not isinstance(mock, dict):
                raise ValueError("mock file must be a JSON object")
            if isinstance(mock.get("vectors"), dict):
                tmp_path = None
                # reuse the same validator/normaliser
                vectors = {}
                dim = None
                for lab in ALL_LABELS:
                    if lab not in mock["vectors"]:
                        raise ValueError("mock vectors missing label %r" % lab)
                    vals = mock["vectors"][lab]
                    if dim is None:
                        dim = len(vals)
                    elif len(vals) != dim:
                        raise ValueError("mock vectors dimensions differ")
                    vectors[lab] = normalize_vec(vals)
            mock_vectors = vectors
        if a.vectors:
            vectors, _dim = load_text_vectors(a.vectors)
        elif vectors is None and mock_vectors is not None:
            vectors = mock_vectors

        # ---- items ----
        if a.labels:
            labels_rows, unlabelled = load_labels(a.labels)
            inv = load_inventory_map(a.inventory) if a.inventory else {}
            items = []
            for row in labels_rows:
                inv_row = inv.get(ml.norm_path_key(row["path"])) or {}
                cls = row["class"] or (inv_row.get("class") or "").strip()
                items.append({
                    "path": row["path"], "label": row["label"],
                    "class": cls,
                    "subclass": row["subclass"] or (inv_row.get("subclass") or "").strip(),
                    "reasons": row["reasons"] or (inv_row.get("reasons") or "").strip(),
                })
        elif a.paths:
            try:
                with open(a.paths, encoding="utf-8") as fh:
                    paths = [ln.strip() for ln in fh
                             if ln.strip() and not ln.startswith("#")]
            except OSError as exc:
                raise ValueError("cannot read paths file: %s" % exc)
            if not paths:
                raise ValueError("paths file is empty")
            labels_rows, unlabelled, items = [], 0, [
                {"path": p, "label": None, "class": "", "subclass": "",
                 "reasons": ""} for p in paths]

        # ---- model setup (mock or cached real) ----
        model_info = {"name": "mock", "licence": "n/a (mock)", "sha256": None,
                      "size_bytes": None}
        pre = None
        fit_used = None
        sess = None
        text_sess = None
        np = None
        text_pre = None
        if a.mock:
            fit_used = a.fit or ("pad_square" if a.pad_square else "center_crop")
            pre = {"fit": fit_used, "size": None}
            if a.model:
                entry = registry_entry(a.model, a.registry)
                if entry is None:
                    raise ValueError("unknown model %r (use --list)" % a.model)
                model_info = {"name": entry["name"],
                              "licence": entry.get("licence", ""),
                              "sha256": entry.get("sha256"),
                              "size_bytes": entry.get("size")}
        else:
            entry = registry_entry(a.model, a.registry)
            if entry is None:
                raise ValueError("unknown model %r (use --list)" % a.model)
            if entry.get("status", "ready") != "ready":
                raise ValueError("model %r is not runnable (status %r): %s"
                                 % (a.model, entry.get("status"),
                                    entry.get("disclosure", "")))
            mdir = a.models_dir or dfm.default_models_dir()
            ok, why = dfm.cached_ok(mdir, entry)
            if not ok:
                raise ValueError("model %r not cached (%s); show licence/size "
                                 "and get consent, then run declutter_fetch_models.py "
                                 "--manifest %s --only %s --yes"
                                 % (entry["name"], why,
                                    os.path.join(HERE, "declutter_bakeoff_models.json"),
                                    entry["name"]))
            pre = normalize_preprocess(entry.get("preprocess"))
            if a.pad_square:
                pre["fit"] = "pad_square"
            elif a.fit:
                pre["fit"] = a.fit
            fit_used = pre["fit"]
            try:
                import numpy as np
            except ImportError as exc:
                raise RuntimeError("numpy missing (%s); %s" % (exc, VENV_RECIPE))
            sess, provider_used, actual_eps = load_session(
                dfm.model_path(mdir, entry), a.provider)
            model_info = {
                "name": entry["name"], "licence": entry.get("licence", ""),
                "sha256": entry.get("sha256"), "size_bytes": entry.get("size"),
                "provider_requested": a.provider, "provider_used": provider_used,
                "execution_providers": actual_eps,
            }
            if a.text_model:
                tentry = registry_entry(a.text_model, a.registry)
                if tentry is None:
                    raise ValueError("unknown text model %r" % a.text_model)
                if tentry.get("status", "ready") != "ready":
                    raise ValueError("text model %r is not runnable" % a.text_model)
                if tentry.get("role") != "text-detector":
                    raise ValueError("text model %r has role %r, expected "
                                     "text-detector" % (a.text_model,
                                                        tentry.get("role")))
                tok, twhy = dfm.cached_ok(mdir, tentry)
                if not tok:
                    raise ValueError("text model %r not cached (%s); fetch after "
                                     "consent with declutter_fetch_models.py "
                                     "--only %s --yes" % (tentry["name"], twhy,
                                                          tentry["name"]))
                text_pre = normalize_preprocess(tentry.get("preprocess"))
                text_sess, _tp, _teps = load_session(
                    dfm.model_path(mdir, tentry), a.provider)
                model_info["text_model"] = {
                    "name": tentry["name"], "licence": tentry.get("licence", ""),
                    "sha256": tentry.get("sha256"), "size_bytes": tentry.get("size"),
                }

        need_zero = any(m in modes for m in ("zero_shot", "zero_shot+text_ratio"))
        need_text = "zero_shot+text_ratio" in modes
        if need_zero and vectors is None:
            raise ValueError("zero-shot modes need --vectors FILE (precomputed "
                             "keep/meme/card/ad/other text vectors) or mock vectors")
        if need_text and not a.mock and text_sess is None:
            raise ValueError("zero_shot+text_ratio needs --text-model %s (or "
                             "--modes without it)" % "ppocrv5-mobile-det-onnx")

        # ---- score every item independently (never by phash group) ----
        rows = []
        scored_items = []
        skipped_items = 0
        skip_reasons = {}
        timings = {"embed_ms": [], "text_ms": []}
        for it in items:
            p = it["path"]
            row = {"path": p, "cues": None, "zero_shot": None,
                   "text_ratio": None, "combined": None}
            if "cues" in modes:
                row["cues"] = cues_score(it) if it.get("class") else None
            try:
                if a.mock:
                    if need_zero:
                        emb = _mock_lookup(mock.get("embeddings", {}), p, "embeddings")
                        t0 = time.perf_counter()
                        probs = zero_shot_probabilities(emb, vectors)
                        timings["embed_ms"].append((time.perf_counter() - t0) * 1000.0)
                        row["zero_shot"] = junk_score_from_probs(probs)
                    if need_text:
                        tr_map = mock.get("text_ratio") or {}
                        row["text_ratio"] = float(_mock_lookup(tr_map, p, "text_ratio"))
                else:
                    if need_zero:
                        t0 = time.perf_counter()
                        emb = run_embedding(sess, np, pre, p,
                                            output_name=a.embedding_output)
                        probs = zero_shot_probabilities(emb, vectors)
                        timings["embed_ms"].append((time.perf_counter() - t0) * 1000.0)
                        row["zero_shot"] = junk_score_from_probs(probs)
                    if need_text:
                        t0 = time.perf_counter()
                        if text_sess is not None:
                            row["text_ratio"] = run_text_ratio(
                                text_sess, np, text_pre, p)
                        else:
                            raise ValueError("zero_shot+text_ratio needs a text model")
                        timings["text_ms"].append((time.perf_counter() - t0) * 1000.0)
                if row["zero_shot"] is not None and row["text_ratio"] is not None:
                    row["combined"] = combined_score(
                        row["zero_shot"], row["text_ratio"], a.alpha)
            except (ValueError, RuntimeError, OSError) as exc:
                # One placeholder/missing/undecodable/mock-missing item never
                # aborts the whole report; it is counted as skipped (no path
                # printed, P12) and broken down by aggregate reason token.
                skipped_items += 1
                reason = _skip_reason(exc)
                skip_reasons[reason] = skip_reasons.get(reason, 0) + 1
                continue
            rows.append(row)
            scored_items.append(it)
        if not rows:
            raise ValueError("all %d item(s) were skipped (missing/placeholder/"
                             "undecodable or missing mock data)" % len(items))

        # Aggregate report: counts/metrics only, no paths.
        report = {
            "tool": "media-declutter-bakeoff",
            "version": VERSION,
            "mock": bool(a.mock),
            "model": model_info,
            "fit": fit_used,
            "alpha": a.alpha,
            "requested_modes": modes,
            "phash_diagnostic_only": bool(a.phash),
            "note": ("experimental opt-in bakeoff; junk_score only sorts and "
                     "never writes labels; no label is propagated across a "
                     "perceptual-hash group; weights never bundled/downloaded "
                     "here"),
        }
        if a.phash:
            groups, ginfo = phash.group_paths([it["path"] for it in items])
            report["near_duplicate_groups"] = {
                "groups": ginfo["groups"], "items": ginfo["items"],
                "hashed": ginfo["hashed"], "fallback": ginfo["fallback"],
                "note": "diagnostic only; scores and labels computed per item; "
                        "nothing propagated across a group",
            }
        mode_scores = {}
        mode_notes = {}
        for mode in modes:
            if mode == "cues":
                if rows and all(r["cues"] is not None for r in rows):
                    mode_scores[mode] = [r["cues"] for r in rows]
                else:
                    mode_notes[mode] = ("unavailable: at least one scored item "
                                        "has no stored class")
            elif mode == "zero_shot":
                if rows and all(r["zero_shot"] is not None for r in rows):
                    mode_scores[mode] = [r["zero_shot"] for r in rows]
            elif mode == "zero_shot+text_ratio":
                if rows and all(r["combined"] is not None for r in rows):
                    mode_scores[mode] = [r["combined"] for r in rows]
        if mode_notes:
            report["mode_notes"] = mode_notes
        report["skipped_items"] = skipped_items
        report["skipped_by_reason"] = skip_reasons
        if a.labels:
            report["sample"] = {
                "n": len(scored_items),
                "keep": sum(1 for it in scored_items if it["label"] == "keep"),
                "junk": sum(1 for it in scored_items if it["label"] == "junk"),
                "unlabelled": unlabelled,
                "skipped": skipped_items,
            }
            report["metrics"] = evaluate_modes(
                [it["label"] for it in scored_items], mode_scores, max_fpr=0.01,
                recall_floor=0.95)
            report["quality_metrics"] = ("measured on the supplied local labels; "
                                         "ranking metrics only")
        else:
            report["sample"] = {"n": len(scored_items), "skipped": skipped_items}
            report["metrics"] = None
            report["quality_metrics"] = ("pending owner labels; only aggregate "
                                         "score/latency stats reported")
            report["score_summary"] = {m: summarize_scores(s) for m, s in mode_scores.items()}
        if timings["embed_ms"]:
            report["latency_ms"] = {
                "embed_n": len(timings["embed_ms"]),
                "embed_median": round(statistics.median(timings["embed_ms"]), 3),
                "embed_mean": round(sum(timings["embed_ms"]) / len(timings["embed_ms"]), 3),
            }
        if timings["text_ms"]:
            report.setdefault("latency_ms", {}).update({
                "text_n": len(timings["text_ms"]),
                "text_median": round(statistics.median(timings["text_ms"]), 3),
                "text_mean": round(sum(timings["text_ms"]) / len(timings["text_ms"]), 3),
            })

        if a.scores_out:
            parent = os.path.dirname(os.path.abspath(a.scores_out))
            os.makedirs(parent, exist_ok=True)
            with open(a.scores_out, "w", newline="", encoding="utf-8") as fh:
                w = csv.writer(fh)
                w.writerow(["path", "cues", "zero_shot", "text_ratio", "combined"])
                for r in rows:
                    w.writerow([r["path"],
                                "" if r["cues"] is None else "%.6f" % r["cues"],
                                "" if r["zero_shot"] is None else "%.6f" % r["zero_shot"],
                                "" if r["text_ratio"] is None else "%.6f" % r["text_ratio"],
                                "" if r["combined"] is None else "%.6f" % r["combined"]])
        if a.out:
            parent = os.path.dirname(os.path.abspath(a.out))
            os.makedirs(parent, exist_ok=True)
            with open(a.out, "w", encoding="utf-8") as fh:
                json.dump(report, fh, indent=1, sort_keys=True)
                fh.write("\n")
    except (ValueError, RuntimeError, OSError) as exc:
        print("declutter_bakeoff: error: %s" % exc, file=sys.stderr)
        return 1

    if a.json:
        print(json.dumps(report, indent=1, sort_keys=True))
        return 0
    print("declutter-bakeoff: %s (mock=%s, fit=%s)"
          % (model_info["name"], report["mock"], fit_used))
    if report.get("metrics"):
        for mode, res in report["metrics"]["modes"].items():
            print("  mode %-22s auc=%s recall@fpr1%%=%s"
                  % (mode, res["auc"],
                     (res["recall_at_keep_fpr_1pct"] or {}).get("recall")))
    print("  quality: %s" % report["quality_metrics"])
    print("  note: %s" % report["note"])
    return 0


if __name__ == "__main__":
    sys.exit(main())
