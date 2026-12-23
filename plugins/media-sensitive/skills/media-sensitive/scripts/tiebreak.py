#!/usr/bin/env python3
"""Opt-in extra review passes: local ONNX model opinion on `review` units only (#621/#623).

Usage:
  python3 -I scripts/tiebreak.py --out OUTDIR --tiebreak-model NAME [options]
  python3 -I scripts/scan.py ROOT... --out OUTDIR      # first pass unchanged
  python3 -I scripts/tiebreak.py --out OUTDIR --tiebreak-model marqo-nsfw-384-onnx

Design (owner decision on #621):
- The default first pass (two models over the whole library) is untouched.
- An extra pass is opt-in, runs ONE model per invocation, and scores ONLY units
  whose tier is `review` in OUTDIR/plan.json (never `sensitive` or `safe`).
- Each pass has its own journal (OUTDIR/tiebreak-<model>.jsonl) and resumes:
  untouched/already-scored units are reused without re-running the model.
- Stored per-unit frame times and scores are reused from plan.json; each pass
  picks the most suspicious frames (default 5) and extracts all of a video's
  chosen frames with ONE ffmpeg call per video (the #601 batching rule).
- A later pass can start from the previous pass's `unsure` items with
  `--only-unsure` (items with no score yet are included too).
- Every pass keeps its per-unit score in OUTDIR/tiebreak.json, so report.csv,
  report.html and review.csv show the score, a bucket (`likely_safe` /
  `unsure` / `likely_sensitive`) and the agreement between models.
- Quorum rule (owner): with N extra models that scored an item, a bucket only
  closes with ceil(--tiebreak-quorum * N) votes (default 0.75: 3 of 4 or 4 of
  4; 2 of 4 is a split -> `unsure`). With a single model the bucket is that
  model's opinion and no quorum is claimed (`agreement = single`).
- Buckets are ADVISORY: a pass only scores and groups. It NEVER changes a tier,
  never auto-clears, never writes into the scanned folders and never moves a
  unit to `sensitive` (that remains the owner's explicit decision).
- Models come from scripts/bakeoff_models.json (hash-pinned, status ready).
  Weights are never downloaded here: if the pinned file is not cached the run
  refuses and prints the licence/size plus the fetch_models.py command that
  asks for consent (python3 -I scripts/fetch_models.py --manifest ... --only NAME).
- `--labels labels.csv` (or OUTDIR/labels.csv when present) uses the #611
  owner labels to report precision and miss rate per bucket (aggregate counts
  only, never paths).

`--mock FILE` is the test seam (no weights, no numpy needed): scores come from
JSON keyed by unit id/basename or frame index; the extraction/inference path is
skipped, but selection, buckets, quorum, journal/resume and reports are real.
The JSON may include "call_log": "<file>" to log every chosen frame.

Exit codes: 0 ok, 1 refused/failed (bad plan/state, model missing/invalid,
unreadable labels), 2 usage. The scanned library is never modified.
"""
import argparse
import csv
import hashlib
import json
import math
import os
import re
import secrets
import shutil
import sys
import threading
import time
from collections import defaultdict

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import bakeoff as bk  # noqa: E402
import classify as cl  # noqa: E402
import fetch_models as fm  # noqa: E402
import frames as fr  # noqa: E402
import medialib as ml  # noqa: E402
import scan as sc  # noqa: E402
import tiers  # noqa: E402

VERSION = "2.0.12"
TOOL = "media-sensitive-tiebreak"
PASS_TOOL = "media-sensitive-tiebreak-pass"
STATE_NAME = "tiebreak.json"
JOURNAL_PREFIX = "tiebreak-"
DEFAULT_REGISTRY = os.path.join(HERE, "bakeoff_models.json")
DEFAULT_QUORUM = 0.75
DEFAULT_SAFE_AT = 0.1
DEFAULT_SENSITIVE_AT = 0.8
DEFAULT_MAX_FRAMES = 5
SELECTION_VERSION = 1
STATE_SCHEMA = 1
PASS_SCHEMA = 1
FAIL_EXIT = 42
FAIL_AFTER_ENV = "MEDIA_SENSITIVE_TIEBREAK_FAIL_AFTER"
BUCKETS = ("likely_sensitive", "unsure", "likely_safe")
BUCKET_TITLES = {
    "likely_sensitive": "likely_sensitive",
    "unsure": "unsure",
    "likely_safe": "likely_safe",
}


class TiebreakError(Exception):
    """Refused/failed run (exit 1)."""


# ---- pure helpers (unit-tested; no numpy/onnxruntime) ----------------------

def validate_quorum(value):
    """Quorum fraction in (0, 1]; bool and non-finite values are refused."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError("tiebreak quorum must be a number in (0, 1]")
    q = float(value)
    if not math.isfinite(q) or not 0.0 < q <= 1.0:
        raise ValueError("tiebreak quorum must be in (0, 1] (got %r)" % value)
    return q


def validate_cuts(safe_at, sensitive_at):
    """Bucket cutoffs: 0 <= safe_at <= sensitive_at <= 1."""
    out = []
    for label, value in (("--tiebreak-safe-at", safe_at),
                         ("--tiebreak-sensitive-at", sensitive_at)):
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ValueError("%s must be a number in [0, 1]" % label)
        f = float(value)
        if not math.isfinite(f) or not 0.0 <= f <= 1.0:
            raise ValueError("%s must be in [0, 1] (got %r)" % (label, value))
        out.append(f)
    if out[0] > out[1]:
        raise ValueError("--tiebreak-safe-at must be <= --tiebreak-sensitive-at")
    return out[0], out[1]


def bucket_from_score(score, safe_at=DEFAULT_SAFE_AT, sensitive_at=DEFAULT_SENSITIVE_AT):
    """Score -> advisory bucket. None/unscored is always `unsure`."""
    if score is None:
        return "unsure"
    s = float(score)
    if s >= float(sensitive_at):
        return "likely_sensitive"
    if s < float(safe_at):
        return "likely_safe"
    return "unsure"


def quorum_votes(quorum, n_models):
    """Votes needed for a quorum: ceil(quorum * N), at least 1 (N >= 1)."""
    n = int(n_models)
    if n <= 0:
        return 0
    return max(1, min(n, int(math.ceil(float(quorum) * n - 1e-9))))


def combine_votes(votes, quorum=DEFAULT_QUORUM):
    """Combine one bucket vote per model.

    With ONE vote: bucket is the model's bucket and agreement is `single`
    (no quorum is pretended). With two or more: a bucket closes only when it
    reaches quorum_votes(quorum, N); otherwise the result is `unsure` with
    agreement `split`. Returns {bucket, agreement, votes, quorum_needed}.
    """
    votes = list(votes or [])
    counts = {b: 0 for b in BUCKETS}
    for v in votes:
        counts[v if v in counts else "unsure"] += 1
    n = len(votes)
    if n == 0:
        return {"bucket": "unsure", "agreement": "unscored",
                "votes": counts, "quorum_needed": 0}
    if n == 1:
        b = votes[0] if votes[0] in counts else "unsure"
        return {"bucket": b, "agreement": "single",
                "votes": counts, "quorum_needed": 1}
    need = quorum_votes(quorum, n)
    closed = [b for b in BUCKETS if counts.get(b, 0) >= need]
    if len(closed) == 1:
        return {"bucket": closed[0], "agreement": "quorum %d/%d" % (counts[closed[0]], n),
                "votes": counts, "quorum_needed": need}
    top = max(counts.values())
    return {"bucket": "unsure", "agreement": "split %d/%d" % (top, n),
            "votes": counts, "quorum_needed": need}


def select_unit_frames(unit, max_frames=DEFAULT_MAX_FRAMES):
    """Pick the `max_frames` most suspicious stored frames of one review unit.

    Reuses the frame times/scores stored by the first pass (plan.json); never
    decodes or invents frames. Ranking: frame tier, detector, body, second
    opinion, then time/index for determinism. Returns frame dicts with the
    resolved source path (units whose member file is unknown are skipped).
    """
    by_base = {}
    for f in unit.get("files") or []:
        p = f.get("path")
        if p:
            by_base.setdefault(os.path.basename(p), p)
    out = []
    for f in unit.get("frames") or []:
        base = f.get("file")
        src = by_base.get(base)
        if not src:
            continue
        out.append({
            "file": base, "path": src,
            "i": f.get("i"), "t": f.get("t") or 0.0,
            "orig_tier": f.get("tier"),
            "det_core": f.get("det_core"),
            "det_body": f.get("det_body"),
            "second": f.get("second"),
        })
    out.sort(key=lambda x: (
        -tiers.RANK.get(x.get("orig_tier") or "safe", 0),
        -(float(x.get("det_core") or 0.0)),
        -(float(x.get("det_body") or 0.0)),
        -(float(x.get("second") or 0.0)),
        float(x.get("t") or 0.0),
        int(x.get("i") or 0),
        x.get("file") or "",
    ))
    return out[:max(int(max_frames), 1)]


def unit_fingerprint(unit, selected):
    """Identity of a review unit's stored frames + source file stats.

    A journal/state record is reusable only when this fingerprint matches:
    keyed by unit id, the chosen frame list (file/index/time/original tier) and
    the full stat identity (realpath+size+mtime_ns+ctime_ns+ino+dev) of every
    source file. Any change (plan rescan, file edit/replacement) reparses.
    """
    ident = []
    for f in selected:
        src = f.get("path")
        try:
            st = ml.file_ident(src) if src else None
        except OSError:
            st = None
        ident.append([f.get("file"), f.get("i"), f.get("t"), f.get("orig_tier"),
                      list(st) if st else None])
    blob = {"id": unit.get("id"), "tier": unit.get("tier"), "frames": ident}
    raw = json.dumps(blob, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(raw.encode("utf-8", "surrogateescape")).hexdigest()[:24]


def _norm_label_path(path):
    try:
        return ml.norm_path_key(path)
    except Exception:  # noqa: BLE001 - fall back to a plain normalized path
        return os.path.normcase(os.path.abspath(path))


def evaluate_buckets(combined, units, labels_path, state=None,
                     safe_at=None, sensitive_at=None):
    """Precision / miss rate per advisory bucket using #611 owner labels.

    Aggregate counts only (never paths). Label values follow eval_review.py:
    sensitive/yes/y/1/true/nsfw vs not_sensitive/no/n/0/false/safe/keep.
    Returns {"buckets": {bucket: {labelled, sensitive, not_sensitive, precision,
    miss_rate}}, "total_labelled", "total_sensitive", "unlabelled", plus when
    `state` is given: "passes" (same per-bucket metrics for every pass model)
    and "agreement_labelled" (pairwise bucket cross-tab on labelled units).
    """
    yes = {"sensitive", "yes", "y", "1", "true", "nsfw"}
    no = {"not_sensitive", "not sensitive", "no", "n", "0", "false", "safe", "keep"}
    labels = {}
    try:
        fh = open(labels_path, newline="", encoding="utf-8-sig")
    except OSError as exc:
        raise TiebreakError("cannot read labels %s: %s" % (labels_path, exc))
    with fh:
        reader = csv.DictReader(fh)
        if not reader.fieldnames or "path" not in reader.fieldnames \
                or "label" not in reader.fieldnames:
            raise TiebreakError("labels file needs `path` and `label` columns")
        for lineno, row in enumerate(reader, 2):
            p = (row.get("path") or "").strip()
            if not p:
                continue
            raw = (row.get("label") or "").strip().lower()
            if not raw:
                continue
            if raw in yes:
                labels[_norm_label_path(p)] = True
            elif raw in no:
                labels[_norm_label_path(p)] = False
            else:
                raise TiebreakError("labels row %d has unknown label %r" % (lineno, raw[:30]))
    if safe_at is None:
        safe_at = (state or {}).get("safe_at")
        if safe_at is None:
            safe_at = DEFAULT_SAFE_AT
    if sensitive_at is None:
        sensitive_at = (state or {}).get("sensitive_at")
        if sensitive_at is None:
            sensitive_at = DEFAULT_SENSITIVE_AT
    review_units = [u for u in units if u.get("tier") == "review" and u.get("files")]
    labelled = []
    for u in review_units:
        key = _norm_label_path(u["files"][0]["path"])
        if key in labels:
            labelled.append((u, labels[key]))
    buckets = {b: {"labelled": 0, "sensitive": 0, "not_sensitive": 0}
               for b in BUCKETS}
    total_labelled = total_sensitive = unlabelled = 0
    for u, y in labelled:
        tb = combined.get(u["id"]) or {}
        b = tb.get("bucket") if tb.get("bucket") in buckets else "unsure"
        if tb.get("unscored"):
            unlabelled += 1
            continue
        buckets[b]["labelled"] += 1
        total_labelled += 1
        if y:
            buckets[b]["sensitive"] += 1
            total_sensitive += 1
        else:
            buckets[b]["not_sensitive"] += 1
    for b in BUCKETS:
        row = buckets[b]
        lab = row["labelled"]
        row["precision"] = round(row["sensitive"] / lab, 6) if lab else None
        row["miss_rate"] = round(row["sensitive"] / total_sensitive, 6) if total_sensitive else None
    out = {"buckets": buckets, "total_labelled": total_labelled,
           "total_sensitive": total_sensitive, "unlabelled": unlabelled,
           "basis": "owner labels (#611); aggregate counts only"}
    if state:
        models, scores = _valid_pass_scores(review_units, state)
        passes_ev = {}
        for m in models:
            pb = {b: {"labelled": 0, "sensitive": 0, "not_sensitive": 0}
                  for b in BUCKETS}
            p_labelled = p_sensitive = p_unscored = 0
            for u, y in labelled:
                scv = (scores.get(u["id"]) or {}).get(m)
                if scv is None:
                    p_unscored += 1
                    continue
                b = bucket_from_score(scv, safe_at, sensitive_at)
                pb[b]["labelled"] += 1
                p_labelled += 1
                if y:
                    pb[b]["sensitive"] += 1
                    p_sensitive += 1
                else:
                    pb[b]["not_sensitive"] += 1
            for b in BUCKETS:
                row = pb[b]
                lab = row["labelled"]
                row["precision"] = round(row["sensitive"] / lab, 6) if lab else None
                row["miss_rate"] = (round(row["sensitive"] / p_sensitive, 6)
                                    if p_sensitive else None)
            passes_ev[m] = {"buckets": pb, "total_labelled": p_labelled,
                            "total_sensitive": p_sensitive, "unscored": p_unscored}
        out["passes"] = passes_ev
        out["agreement_labelled"] = compute_agreement(
            review_units, state, safe_at, sensitive_at,
            only_ids={u["id"] for u, _y in labelled})
    return out


# ---- registry / model resolution ------------------------------------------

def load_registry(path=DEFAULT_REGISTRY):
    try:
        with open(path, encoding="utf-8") as fh:
            doc = json.load(fh)
    except (OSError, ValueError) as exc:
        raise TiebreakError("cannot read model registry %s: %s" % (path, exc))
    models = doc.get("models") if isinstance(doc, dict) else None
    if not isinstance(models, list):
        raise TiebreakError("model registry %s has no models list" % path)
    return models


def resolve_model(name, manifest=DEFAULT_REGISTRY):
    """Find a ready, hash-pinned extra-pass model by name and normalize preprocess."""
    models = load_registry(manifest)
    entry = next((m for m in models if m.get("name") == name), None)
    if entry is None:
        known = ", ".join(sorted(str(m.get("name")) for m in models))
        raise TiebreakError("unknown extra-review model %r (known: %s)" % (name, known))
    if entry.get("status", "ready") != "ready":
        raise TiebreakError("model %r is not runnable (status %r): %s"
                            % (name, entry.get("status"), entry.get("disclosure", "")))
    sha = entry.get("sha256")
    if not isinstance(sha, str) or not re.fullmatch(r"[0-9a-f]{64}", sha):
        raise TiebreakError("model %r has no pinned SHA-256 (hash-pinned models only)" % name)
    size = entry.get("size")
    if isinstance(size, bool) or not isinstance(size, int) or size <= 0:
        raise TiebreakError("model %r has no pinned size" % name)
    try:
        pre = bk.normalize_preprocess(entry.get("preprocess"))
    except ValueError as exc:
        raise TiebreakError("model %r has invalid preprocess: %s" % (name, exc))
    out = dict(entry)
    out["preprocess"] = pre
    return out


def model_download_hint(entry, manifest=DEFAULT_REGISTRY):
    """Consent-oriented message shown when the pinned weights are not cached."""
    head = (
        "extra-review model %r is not cached/verified (%s).\n"
        "  licence: %s\n  size: %s\n  %s\n"
        "Nothing was downloaded. Ask the user first, then run:\n"
        % (entry["name"], entry.get("_cache_reason", "missing"),
           entry.get("licence", "unknown"), fm.fmt_size(entry.get("size")),
           entry.get("disclosure", "")))
    if entry.get("export"):
        return head + "  " + bk.export_hint(entry, manifest).replace("\n", "\n  ") + \
            "\n(fetch_models.py cannot download these weights: the pinned ONNX is produced locally)"
    return (
        head +
        "  python3 -I %s --manifest %s --only %s --yes\n"
        "(fetch_models.py verifies the pinned SHA-256 %s before using the file)"
        % (os.path.join(HERE, "fetch_models.py"),
           os.path.abspath(manifest), entry["name"], entry.get("sha256")))


def gpu_entry_refusal(entry, selected_provider):
    """Refuse a quantized int8 entry when a GPU provider was selected (#625).

    `selected_provider` is the effective provider key from
    classify.resolve_execution_providers (not the raw request): a CPU-only host
    that falls back to 'cpu' is allowed to run the int8 graph. When a GPU
    provider is actually selected, an entry carrying `gpu_entry` (e.g.
    Falconsai int8 -> pinned fp32 sibling) is refused with a fetch hint so we
    never present CPU-bound int8 nodes as GPU inference.
    """
    if selected_provider and selected_provider != "cpu" and entry.get("gpu_entry"):
        gpu_name = entry["gpu_entry"]
        return (
            "extra-review model %r is a quantized int8 graph and has no GPU "
            "kernels (DynamicQuantizeLinear falls back to CPU under CUDA; "
            "#609/#625). On GPU use --tiebreak-model %s instead; fetch it only "
            "after the user consents:\n"
            "  python3 -I %s --manifest %s --only %s --yes\n"
            "or pass --gpu-provider cpu to run the int8 graph on CPU."
            % (entry["name"], gpu_name, os.path.join(HERE, "fetch_models.py"),
               os.path.abspath(DEFAULT_REGISTRY), gpu_name))
    return None


# ---- mock seam (tests / CI: no weights, no numpy) -------------------------

class MockTiebreakModel:
    name = "mock"

    def __init__(self, mock_path, entry):
        with open(mock_path, encoding="utf-8") as fh:
            self.data = json.load(fh)
        self.entry = entry
        self.call_log = self.data.get("call_log")
        self._lock = threading.Lock()
        self.info = {"backend": "mock", "model": entry.get("name"),
                     "sha256": entry.get("sha256"),
                     "preprocess": entry.get("preprocess")}

    def _lookup(self, unit, frame):
        units = self.data.get("units") or {}
        frames = self.data.get("frames") or {}
        uid = unit.get("id")
        base = frame.get("file")
        for key in (uid, base):
            if key in frames and isinstance(frames[key], dict):
                for fk in (str(frame.get("i")), "%.3f" % float(frame.get("t") or 0.0),
                           str(frame.get("t"))):
                    if fk in frames[key]:
                        return float(frames[key][fk])
            if key in units:
                val = units[key]
                if isinstance(val, dict):
                    if "score" in val:
                        return float(val["score"])
                    for fk in (str(frame.get("i")), "%.3f" % float(frame.get("t") or 0.0),
                               str(frame.get("t"))):
                        if fk in val:
                            return float(val[fk])
                else:
                    return float(val)
        if "default" in self.data:
            return float(self.data["default"])
        return 0.0

    def score_payloads(self, unit, selected, payloads=None, infer_batch=32):
        """Return per-frame scores aligned with `selected`; logs chosen frames."""
        scores = []
        for frame in selected:
            score = self._lookup(unit, frame)
            scores.append(round(float(score), 6))
            if self.call_log:
                with self._lock, open(self.call_log, "a", encoding="utf-8") as fh:
                    fh.write(json.dumps({"unit": unit.get("id"), "file": frame.get("file"),
                                         "i": frame.get("i"), "t": frame.get("t")}) + "\n")
        return scores


# ---- real model backend ----------------------------------------------------

def _preprocess_payload(payload, pre):
    """payload {raw,width,height} -> (1,3,size,size) float32 tensor."""
    return bk.tensor_from_raw(payload["raw"], int(payload["width"]),
                              int(payload["height"]), pre)


class RealTiebreakModel:
    name = "onnx"

    def __init__(self, entry, models_dir, gpu_provider="cpu",
                 gpu_concurrency=cl.GPU_INFER_CONCURRENCY_DEFAULT,
                 gpu_mem_limit=None, arena_extend_strategy=None):
        try:
            import numpy as np
            import onnxruntime as ort
        except ImportError as exc:
            raise TiebreakError("numpy/onnxruntime missing (%s); run the doctor "
                                "(bash scripts/check_prereqs.sh --json)" % exc)
        self.np = np
        cl.preload_gpu_dlls(ort)
        try:
            available = list(ort.get_available_providers())
        except Exception:  # noqa: BLE001
            available = [cl.CPU_EP]
        self.gpu_requested = cl.normalize_gpu_provider(gpu_provider)
        if isinstance(gpu_concurrency, bool) or not isinstance(gpu_concurrency, int) \
                or gpu_concurrency < 1:
            raise TiebreakError("--gpu-concurrency must be >= 1")
        self.gpu_concurrency = gpu_concurrency
        self.gpu_mem_limit = cl.parse_gpu_mem_limit(gpu_mem_limit)
        self.arena_extend_strategy = arena_extend_strategy or cl.CUDA_ARENA_EXTEND_STRATEGY
        _providers, sel, self.gpu_warning = cl.resolve_execution_providers(
            self.gpu_requested, available)
        refusal = gpu_entry_refusal(entry, sel)
        if refusal:
            raise TiebreakError(refusal)
        self.entry = entry
        self.pre = entry["preprocess"]
        path = fm.model_path(models_dir, entry)
        opts = ort.SessionOptions()
        opts.log_severity_level = 3
        providers = cl.build_session_providers(sel, self.gpu_mem_limit,
                                               self.arena_extend_strategy)
        self.sess = ort.InferenceSession(path, opts, providers=providers)
        actual = list(self.sess.get_providers())
        self.providers = actual
        self.gpu_used = sel if any(ep != cl.CPU_EP for ep in actual) else "cpu"
        if sel != "cpu" and self.gpu_used == "cpu" and not self.gpu_warning:
            self.gpu_warning = ("GPU provider %r fell back to CPU at session level "
                                "(install the matching onnxruntime build to use it)"
                                % (self.gpu_requested,))
        self._gate = cl.InferenceGate(self.gpu_concurrency) if self.gpu_used != "cpu" else None
        self._cpu_latched = False
        self._latch_lock = threading.Lock()
        self.cpu_sess = None
        if self.gpu_used != "cpu":
            cpu_opts = ort.SessionOptions()
            cpu_opts.log_severity_level = 3
            self.cpu_sess = ort.InferenceSession(path, cpu_opts, providers=[cl.CPU_EP])
        shape = self.sess.get_inputs()[0].shape
        first = shape[0] if shape else None
        # Marqo's ONNX graph fixes batch=1; only batch when the graph allows it.
        self.fixed_batch = first if isinstance(first, int) and first > 0 else None
        self.input_name = self.sess.get_inputs()[0].name
        self.info = {
            "backend": "onnx", "model": entry.get("name"), "sha256": entry.get("sha256"),
            "resize_filter": self.pre.get("resize_filter", "bilinear"),
            "gpu_provider": self.gpu_requested, "gpu_used": self.gpu_used,
            "execution_providers": actual, "gpu_concurrency": self.gpu_concurrency,
            "gpu_mem_limit": self.gpu_mem_limit,
            "arena_extend_strategy": self.arena_extend_strategy,
        }

    def _run(self, x):
        if self.cpu_sess is None or self.gpu_used == "cpu":
            return self.sess.run(None, {self.input_name: x})[0]
        if getattr(self, "_cpu_latched", False):
            return self.cpu_sess.run(None, {self.input_name: x})[0]
        gate = self._gate
        if gate is None:
            return self.sess.run(None, {self.input_name: x})[0]
        with gate:
            try:
                return self.sess.run(None, {self.input_name: x})[0]
            except Exception as exc:  # noqa: BLE001 - same GPU tolerance as scan
                with self._latch_lock:
                    first = not self._cpu_latched
                    self._cpu_latched = True
                if first:
                    sys.stderr.write(
                        "warning: GPU inference failed (%s: %s); retrying this batch on CPU "
                        "and staying on CPU for the rest of this run\n" % ("tiebreak", exc))
                return self.cpu_sess.run(None, {self.input_name: x})[0]

    def score_payloads(self, unit, selected, payloads=None, infer_batch=32):
        if payloads is None or len(payloads) != len(selected):
            raise RuntimeError("payloads missing for %s" % unit.get("id"))
        tensors = []
        for payload in payloads:
            if payload is None:
                tensors.append(None)
                continue
            tensors.append(_preprocess_payload(payload, self.pre))
        scores = [None] * len(selected)
        valid = [i for i, t in enumerate(tensors) if t is not None]
        if not valid:
            return scores
        step = self.fixed_batch if self.fixed_batch else max(1, int(infer_batch))
        for start in range(0, len(valid), step):
            chunk_idx = valid[start:start + step]
            batch = self.np.concatenate([tensors[i] for i in chunk_idx], axis=0) \
                if len(chunk_idx) > 1 else tensors[chunk_idx[0]]
            out = self._run(batch)
            out = self.np.asarray(out)
            if out.ndim == 1:
                out = out.reshape(1, -1)
            if out.shape[0] != len(chunk_idx):
                raise RuntimeError("model returned batch shape %s for %d frame(s)"
                                   % (out.shape, len(chunk_idx)))
            for pos, i in enumerate(chunk_idx):
                scores[i] = round(float(bk.score_from_output(out[pos], self.pre)), 6)
        return scores


def _extract_payloads(selected, pre, work, uid, hwaccel=None, hw_failed=None):
    """Extract chosen frames into raw payloads, ONE ffmpeg call per video (#601).

    Returns list aligned with `selected`: {"raw","width","height"} or None.
    """
    out = [None] * len(selected)
    groups = defaultdict(list)
    for idx, frame in enumerate(selected):
        groups[frame["path"]].append((idx, frame))
    size = pre["size"]
    catmull = pre.get("resize_filter", "bilinear") == "catmullrom"
    pad = bool(pre.get("pad_square", False))
    for path, items in groups.items():
        idxs = [i for i, _f in items]
        ext = os.path.splitext(path)[1].lower().lstrip(".")
        try:
            if ext in ml.VIDEO_EXT:
                times = [float(f.get("t") or 0.0) for _i, f in items]
                token = secrets.token_hex(6)
                prefixes = [os.path.join(work, "%s_%d_%s_%d" % (uid, idx, token, k))
                            for k, idx in enumerate(idxs)]
                if catmull:
                    oks, _fell, framesinfo = fr.extract_video_native_raw(
                        path, times, prefixes, batch=None, hwaccel=hwaccel,
                        _hw_failed=hw_failed)
                    for pos, (raw_path, w, h) in enumerate(framesinfo):
                        if raw_path:
                            with open(raw_path, "rb") as fh:
                                out[idxs[pos]] = {"raw": fh.read(), "width": w, "height": h}
                else:
                    oks, _fell, raws = fr.extract_video_raw(
                        path, times, prefixes, [("tb", size, size, pad)], batch=None,
                        hwaccel=hwaccel, _hw_failed=hw_failed)
                    for pos, raw in enumerate(raws):
                        raw_path = raw.get("tb")
                        if raw_path and os.path.isfile(raw_path):
                            with open(raw_path, "rb") as fh:
                                out[idxs[pos]] = {"raw": fh.read(),
                                                  "width": size, "height": size}
                # remove temp raw files now that bytes are in memory
                for prefix in prefixes:
                    for suffix in (".tb.raw", ".native.raw"):
                        rp = prefix + suffix
                        try:
                            if os.path.isfile(rp):
                                os.remove(rp)
                        except OSError:
                            pass
            else:
                if catmull:
                    raw, w, h = fr.raw_rgb_native(path)
                    payload = {"raw": raw, "width": w, "height": h}
                else:
                    raw = fr.raw_rgb(path, size, size, pad)
                    payload = {"raw": raw, "width": size, "height": size}
                for idx in idxs:
                    out[idx] = payload
        except Exception as exc:  # noqa: BLE001 - failure fails only that member/frames
            sys.stderr.write("warning: tiebreak frame extraction failed for %s (%s)\n"
                             % (os.path.basename(path), exc))
    return out


# ---- journal / state -------------------------------------------------------

def safe_model_name(name):
    return re.sub(r"[^A-Za-z0-9._-]+", "_", str(name)).strip("._") or "model"


def journal_path_for(out, model):
    return os.path.join(out, JOURNAL_PREFIX + safe_model_name(model) + ".jsonl")


def pass_settings(entry, a, mock_path):
    return {
        "schema": PASS_SCHEMA, "tool": PASS_TOOL, "version": VERSION,
        "model": entry["name"], "sha256": entry.get("sha256"),
        "preprocess": entry.get("preprocess"), "max_frames": a.max_frames,
        "selection": SELECTION_VERSION,
        "mock": os.path.abspath(mock_path) if mock_path else None,
    }


def load_pass_journal(path):
    """Read a tiebreak pass journal. Returns (settings, {unit_id: rec}, torn)."""
    header, records, torn = None, {}, 0
    try:
        fh = open(path, encoding="utf-8")
    except OSError:
        return None, {}, 0
    with fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                rec = json.loads(line)
            except ValueError:
                torn += 1
                continue
            if not isinstance(rec, dict):
                torn += 1
                continue
            if rec.get("type") == "header":
                header = rec.get("settings")
            elif rec.get("type") == "unit" and isinstance(rec.get("unit"), dict) \
                    and rec["unit"].get("id"):
                records[rec["unit"]["id"]] = rec["unit"]
            else:
                torn += 1
    return header, records, torn


def append_journal(fh, record):
    fh.write(json.dumps({"type": "unit", "unit": record}, sort_keys=True,
                        ensure_ascii=False) + "\n")
    fh.flush()
    os.fsync(fh.fileno())


def compact_journal(path, settings, records):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        fh.write(json.dumps({"type": "header", "settings": settings},
                            sort_keys=True, ensure_ascii=False) + "\n")
        for uid in sorted(records):
            fh.write(json.dumps({"type": "unit", "unit": records[uid]}, sort_keys=True,
                                ensure_ascii=False) + "\n")
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, path)


def load_state(out):
    path = os.path.join(out, STATE_NAME)
    if not os.path.isfile(path):
        return {"schema": STATE_SCHEMA, "tool": TOOL, "version": VERSION,
                "passes": {}, "safe_at": None, "sensitive_at": None, "quorum": None}
    try:
        with open(path, encoding="utf-8") as fh:
            state = json.load(fh)
    except (OSError, ValueError) as exc:
        raise TiebreakError("cannot read %s: %s" % (path, exc))
    if not isinstance(state, dict) or state.get("tool") != TOOL \
            or not isinstance(state.get("passes"), dict):
        raise TiebreakError("%s is not a media-sensitive tiebreak state" % path)
    return state


def save_state(out, state):
    path = os.path.join(out, STATE_NAME)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(state, fh, indent=1, sort_keys=True, ensure_ascii=False)
        fh.write("\n")
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, path)


def load_plan(out):
    path = os.path.join(out, "plan.json")
    try:
        with open(path, encoding="utf-8") as fh:
            plan = json.load(fh)
    except (OSError, ValueError) as exc:
        raise TiebreakError("cannot read %s: %s" % (path, exc))
    if not isinstance(plan, dict) or plan.get("tool") != "media-sensitive" \
            or not isinstance(plan.get("units"), list):
        raise TiebreakError("%s is not a media-sensitive scan output" % path)
    return plan


# ---- pass execution --------------------------------------------------------

def _plan_review_units(plan):
    return [u for u in plan["units"] if u.get("tier") == "review"]


def _existing_model_items(state, model):
    p = (state.get("passes") or {}).get(model)
    if isinstance(p, dict) and isinstance(p.get("items"), dict):
        return p["items"]
    return {}


def run_pass(out, model, manifest=DEFAULT_REGISTRY, models_dir=None, mock=None,
             labels=None, quorum=None, safe_at=None, sensitive_at=None,
             max_frames=DEFAULT_MAX_FRAMES, only_unsure=False, no_resume=False,
             gpu_provider="cpu", gpu_concurrency=cl.GPU_INFER_CONCURRENCY_DEFAULT,
             gpu_mem_limit=None, infer_batch=None, jobs=1, progress=True):
    """Run one extra model pass on OUT/review units, update reports, return summary dict."""
    out = os.path.realpath(out)
    plan = load_plan(out)
    entry = resolve_model(model, manifest)
    state = load_state(out)
    # resolve effective settings (flags override stored state; defaults 0.75/0.1/0.8)
    try:
        raw_q = quorum if quorum is not None else (
            state.get("quorum") if state.get("quorum") is not None else DEFAULT_QUORUM)
        q = validate_quorum(raw_q)
        if safe_at is None:
            safe_at = state.get("safe_at") if state.get("safe_at") is not None else DEFAULT_SAFE_AT
        if sensitive_at is None:
            sensitive_at = (state.get("sensitive_at") if state.get("sensitive_at") is not None
                            else DEFAULT_SENSITIVE_AT)
        safe_at, sensitive_at = validate_cuts(safe_at, sensitive_at)
        if isinstance(max_frames, bool) or not isinstance(max_frames, int) or max_frames < 1:
            raise ValueError("--tiebreak-max-frames must be >= 1")
        if isinstance(jobs, bool) or not isinstance(jobs, int) or jobs < 1:
            raise ValueError("--jobs must be >= 1")
        if infer_batch is None:
            infer_batch = cl.INFER_BATCH
        if isinstance(infer_batch, bool) or not isinstance(infer_batch, int) or infer_batch < 1:
            raise ValueError("--infer-batch must be >= 1")
    except ValueError as exc:
        raise TiebreakError(str(exc))

    # pre-existing passes (this model may already have a pass; keep it for merge)
    model_existing = _existing_model_items(state, model)

    review_units = _plan_review_units(plan)
    selected_by_uid, fp_by_uid = {}, {}
    for u in review_units:
        sel = select_unit_frames(u, max_frames)
        selected_by_uid[u["id"]] = sel
        fp_by_uid[u["id"]] = unit_fingerprint(u, sel)

    # --only-unsure: score only review units the previous passes left unsure
    # (or never scored yet); when funneling, units already decided by one model
    # keep their single-model vote because the new model has no record for them.
    eligible = []
    if only_unsure and state.get("passes"):
        prev = state.get("combined") or compute_combined(plan, state, q, safe_at, sensitive_at)
        for u in review_units:
            tb = prev.get(u["id"])
            if tb is None or tb.get("bucket") == "unsure" or tb.get("unscored"):
                eligible.append(u)
    else:
        eligible = list(review_units)

    # journal resume for this model pass
    jpath = journal_path_for(out, model)
    want = pass_settings(entry, argparse.Namespace(max_frames=max_frames), mock)
    resume = False
    jmap = {}
    if no_resume:
        if os.path.exists(jpath):
            sys.stderr.write("tiebreak: --no-resume: ignoring %s\n" % jpath)
    elif os.path.exists(jpath):
        old, jmap, torn = load_pass_journal(jpath)
        if old == want:
            resume = True
            if torn:
                sys.stderr.write("tiebreak: ignored %d torn journal line(s)\n" % torn)
        else:
            prev_path = jpath + ".prev"
            try:
                shutil.copyfile(jpath, prev_path)
            except OSError:
                pass
            sys.stderr.write("tiebreak: journal settings changed for %s; reprocessing from scratch\n"
                             % model)
            jmap = {}
    # merge state records (e.g. a previous --only-unsure run) for units not
    # scored in this run? Resume hits are validated against the current fingerprint.
    todo = []
    reused = 0
    records_this_run = {}
    for u in eligible:
        uid = u["id"]
        rec = jmap.get(uid)
        if rec and rec.get("fingerprint") == fp_by_uid[uid]:
            reused += 1
            records_this_run[uid] = rec
        else:
            todo.append(u)

    state["safe_at"], state["sensitive_at"], state["quorum"] = safe_at, sensitive_at, q

    # model backend
    if mock:
        backend = MockTiebreakModel(mock, entry)
        model_info = backend.info
    else:
        models_dir = models_dir or fm.default_models_dir()
        ok, why = fm.cached_ok(models_dir, entry)
        if not ok:
            entry["_cache_reason"] = why
            raise TiebreakError(model_download_hint(entry, manifest))
        try:
            backend = RealTiebreakModel(entry, models_dir, gpu_provider=gpu_provider,
                                        gpu_concurrency=gpu_concurrency,
                                        gpu_mem_limit=gpu_mem_limit)
        except ValueError as exc:
            raise TiebreakError(str(exc))
        model_info = backend.info
        if backend.gpu_warning:
            sys.stderr.write("warning: %s\n" % backend.gpu_warning)

    stale_removed = sc.cleanup_stale_work_dirs()
    if stale_removed:
        sys.stderr.write("tiebreak: cleaned %d stale temp dir(s) from an interrupted run\n"
                         % len(stale_removed))
    work = sc.create_work_dir()
    try:
        jf = open(jpath, "a" if (resume and os.path.exists(jpath)) else "w",
                  encoding="utf-8")
    except OSError as exc:
        shutil.rmtree(work, ignore_errors=True)
        raise TiebreakError("cannot write journal %s: %s" % (jpath, exc))
    if jf.tell() == 0:
        jf.write(json.dumps({"type": "header", "settings": want}, sort_keys=True,
                            ensure_ascii=False) + "\n")
        jf.flush()
        os.fsync(jf.fileno())
    try:
        fail_after = int(os.environ.get(FAIL_AFTER_ENV) or 0)
    except ValueError:
        fail_after = 0
    n_new = 0

    def score_one(u):
        uid = u["id"]
        sel = selected_by_uid[uid]
        fp = fp_by_uid[uid]
        if not sel:
            return {"id": uid, "fingerprint": fp, "score": None, "frames": [],
                    "unscored": "no stored frames"}
        payloads = None
        if backend.name != "mock":
            payloads = _extract_payloads(sel, entry["preprocess"], work, uid)
            if not any(p is not None for p in payloads):
                return {"id": uid, "fingerprint": fp, "score": None,
                        "frames": [{"file": f["file"], "i": f["i"], "t": f["t"],
                                    "score": None} for f in sel],
                        "unscored": "frame extraction failed"}
        try:
            frame_scores = backend.score_payloads(u, sel, payloads, infer_batch=infer_batch)
        except Exception as exc:  # noqa: BLE001 - one unit fails, run continues
            sys.stderr.write("warning: tiebreak inference failed for %s (%s)\n"
                             % (os.path.basename(u["files"][0]["path"]), exc))
            return {"id": uid, "fingerprint": fp, "score": None,
                    "frames": [{"file": f["file"], "i": f["i"], "t": f["t"],
                                "score": None} for f in sel],
                    "unscored": "inference failed: %s" % exc}
        frames_out = []
        good = []
        for f, scv in zip(sel, frame_scores):
            val = None if scv is None else round(float(scv), 6)
            frames_out.append({"file": f["file"], "i": f["i"], "t": f["t"], "score": val})
            if val is not None:
                good.append(val)
        if not good:
            return {"id": uid, "fingerprint": fp, "score": None, "frames": frames_out,
                    "unscored": "no frame could be scored"}
        return {"id": uid, "fingerprint": fp, "score": round(max(good), 6),
                "frames": frames_out, "unscored": None}

    try:
        if jobs > 1 and len(todo) > 1:
            from concurrent.futures import ThreadPoolExecutor, as_completed
            with ThreadPoolExecutor(max_workers=min(jobs, len(todo))) as ex:
                futs = {ex.submit(score_one, u): u for u in todo}
                for fut in as_completed(futs):
                    rec = fut.result()
                    records_this_run[rec["id"]] = rec
                    append_journal(jf, rec)
                    n_new += 1
                    if progress:
                        sys.stderr.write("tiebreak: %d/%d\n" % (len(records_this_run), len(eligible)))
                    if fail_after and n_new >= fail_after:
                        os._exit(FAIL_EXIT)
        else:
            for u in todo:
                rec = score_one(u)
                records_this_run[rec["id"]] = rec
                append_journal(jf, rec)
                n_new += 1
                if progress:
                    sys.stderr.write("tiebreak: %d/%d\n" % (len(records_this_run), len(eligible)))
                if fail_after and n_new >= fail_after:
                    os._exit(FAIL_EXIT)
    finally:
        try:
            jf.close()
        except OSError:
            pass
        shutil.rmtree(work, ignore_errors=True)

    # merge with existing records of this model (funnel runs preserve units
    # that were already decided and were not part of --only-unsure)
    review_by_uid = {u["id"]: u for u in review_units}
    merged = {}
    for uid, rec in model_existing.items():
        if uid in review_by_uid and rec.get("fingerprint") == fp_by_uid.get(uid):
            merged[uid] = rec
    for uid, rec in records_this_run.items():
        if uid in review_by_uid and rec.get("fingerprint") == fp_by_uid.get(uid):
            merged[uid] = rec
    # units currently review but never scored by this model in any run stay absent
    settings_pass = dict(want)
    settings_pass["model_info"] = model_info
    state.setdefault("passes", {})[model] = {
        "name": model, "sha256": entry.get("sha256"),
        "preprocess": entry.get("preprocess"), "max_frames": max_frames,
        "mock": os.path.abspath(mock) if mock else None,
        "settings": settings_pass, "items": merged,
    }
    # compact journal to all merged records for this model (sorted)
    try:
        compact_journal(jpath, want, merged)
    except OSError as exc:
        sys.stderr.write("warning: could not compact %s: %s\n" % (jpath, exc))

    combined = compute_combined(plan, state, q, safe_at, sensitive_at)
    state["combined"] = combined
    state["agreement"] = compute_agreement(plan, state, safe_at, sensitive_at)
    # #611 labels: explicit --labels, else OUT/labels.csv when present
    labels_path = labels
    if labels_path is None:
        cand = os.path.join(out, "labels.csv")
        if os.path.isfile(cand):
            labels_path = cand
    if labels_path:
        state["evaluation"] = evaluate_buckets(
            combined, plan["units"], labels_path, state=state,
            safe_at=safe_at, sensitive_at=sensitive_at)
    else:
        state.pop("evaluation", None)
    state["quorum"], state["safe_at"], state["sensitive_at"] = q, safe_at, sensitive_at
    save_state(out, state)
    rewrite_reports(out, plan, state)
    counts = defaultdict(int)
    for u in review_units:
        tb = combined.get(u["id"]) or {}
        counts["unscored" if tb.get("unscored") else (tb.get("bucket") or "unsure")] += 1
    return {"model": model, "eligible": len(eligible), "scored": n_new, "reused": reused,
            "total_review": len(review_units), "buckets": dict(counts),
            "agreement": state.get("agreement"),
            "state": os.path.join(out, STATE_NAME), "journal": jpath}


def _valid_pass_scores(units, state):
    """Per-unit scores from every valid pass record (fingerprint checked)."""
    passes = state.get("passes") or {}
    models = sorted(passes)
    out = {u["id"]: {} for u in units}
    fp_cache = {}
    for m in models:
        p = passes[m] or {}
        items = p.get("items") or {}
        mf = int(p.get("max_frames") or DEFAULT_MAX_FRAMES)
        for u in units:
            uid = u["id"]
            item = items.get(uid)
            if not isinstance(item, dict):
                continue
            key = (uid, mf)
            if key not in fp_cache:
                fp_cache[key] = unit_fingerprint(u, select_unit_frames(u, mf))
            if item.get("fingerprint") and item.get("fingerprint") != fp_cache[key]:
                continue
            scv = item.get("score")
            if scv is None:
                continue
            out[uid][m] = float(scv)
    return models, out


def compute_agreement(plan_or_units, state,
                      safe_at=DEFAULT_SAFE_AT, sensitive_at=DEFAULT_SENSITIVE_AT,
                      only_ids=None):
    """Pairwise bucket cross-tab + score difference across passes.

    Uses only review units where both passes have a valid score; `only_ids`
    restricts to a subset (e.g. owner-labelled units). Aggregate counts only,
    no paths. Returns {"models": [...], "pairs": {"m1|m2": {...}}}.
    """
    units = (_plan_review_units(plan_or_units) if isinstance(plan_or_units, dict)
             else list(plan_or_units))
    models, scores = _valid_pass_scores(units, state)
    pairs = {}
    for i, m1 in enumerate(models):
        for m2 in models[i + 1:]:
            tab = {b: {c: 0 for c in BUCKETS} for b in BUCKETS}
            n = agree = 0
            diffs = []
            for uid, sm in scores.items():
                if only_ids is not None and uid not in only_ids:
                    continue
                if m1 not in sm or m2 not in sm:
                    continue
                b1 = bucket_from_score(sm[m1], safe_at, sensitive_at)
                b2 = bucket_from_score(sm[m2], safe_at, sensitive_at)
                tab[b1][b2] += 1
                n += 1
                agree += 1 if b1 == b2 else 0
                diffs.append(abs(sm[m1] - sm[m2]))
            pairs["%s|%s" % (m1, m2)] = {
                "models": [m1, m2],
                "n": n,
                "agree": agree,
                "agree_rate": round(agree / float(n), 6) if n else None,
                "crosstab": tab,
                "score_mae": round(sum(diffs) / n, 6) if n else None,
                "max_abs_score_diff": round(max(diffs), 6) if diffs else None,
            }
    return {"models": models, "pairs": pairs,
            "basis": "review units scored by both passes; buckets advisory"}


def compute_combined(plan, state, quorum=DEFAULT_QUORUM,
                     safe_at=DEFAULT_SAFE_AT, sensitive_at=DEFAULT_SENSITIVE_AT):
    """Recompute per-review-unit combined buckets from all stored passes."""
    review_units = _plan_review_units(plan)
    passes = state.get("passes") or {}
    models = sorted(passes)
    fp_cache = {}
    combined = {}
    for u in review_units:
        uid = u["id"]
        votes, scores = [], {}
        for m in models:
            item = ((passes[m] or {}).get("items") or {}).get(uid)
            if not isinstance(item, dict):
                continue
            mf = (passes[m] or {}).get("max_frames") or DEFAULT_MAX_FRAMES
            key = (uid, int(mf))
            if key not in fp_cache:
                sel = select_unit_frames(u, int(mf))
                fp_cache[key] = unit_fingerprint(u, sel)
            fp = fp_cache[key]
            if item.get("fingerprint") and item.get("fingerprint") != fp:
                continue
            scv = item.get("score")
            votes.append(bucket_from_score(scv, safe_at, sensitive_at))
            if scv is not None:
                scores[m] = round(float(scv), 4)
        res = combine_votes(votes, quorum)
        vals = [scv for scv in scores.values() if scv is not None]
        combined[uid] = {
            "bucket": res["bucket"],
            "score": round(max(vals), 4) if vals else None,
            "agreement": res["agreement"],
            "votes": res["votes"],
            "scores": scores,
            "unscored": not bool(vals),
        }
    return combined


def rewrite_reports(out, plan, state):
    """Rewrite report.csv/report.html/review.csv/summary.txt with tiebreak columns."""
    combined = compute_combined(plan, state, state.get("quorum", DEFAULT_QUORUM),
                                state.get("safe_at", DEFAULT_SAFE_AT),
                                state.get("sensitive_at", DEFAULT_SENSITIVE_AT))
    payload = {
        "items": combined,
        "passes": [{"model": m, "name": m} for m in sorted((state.get("passes") or {}))],
        "quorum": state.get("quorum", DEFAULT_QUORUM),
        "evaluation": state.get("evaluation"),
        "agreement": state.get("agreement"),
    }
    sc.write_outputs(
        out, plan["units"], plan.get("skipped") or [], plan.get("excluded") or [],
        plan.get("settings") or {}, None,
        incremental=plan.get("incremental"),
        takeout_trash=plan.get("takeout_trash"),
        tiebreak=payload,
    )
    return combined


# ---- CLI -------------------------------------------------------------------

def _maybe_reexec(argv):
    """Use MEDIA_SENSITIVE_PYTHON / the doctor venv when this interpreter lacks numpy+ort.

    Same behaviour as scan.py so `python3 -I scripts/tiebreak.py` works with the
    skill venv created by the doctor (the mock seam skips this entirely).
    """
    if os.environ.get("MEDIA_SENSITIVE_REEXEC"):
        return None
    explicit = bool(os.environ.get("MEDIA_SENSITIVE_PYTHON"))
    target = os.environ.get("MEDIA_SENSITIVE_PYTHON")
    if not target:
        try:
            import numpy  # noqa: F401
            import onnxruntime  # noqa: F401
            return None
        except ImportError:
            target = sc._doctor_venv_python()
            if not os.access(target, os.X_OK):
                return None
    elif not os.path.isabs(target):
        target = shutil.which(target) or target
    if os.path.realpath(target) == os.path.realpath(sys.executable):
        return None
    if explicit and not (os.path.isfile(target) and os.access(target, os.X_OK)):
        sys.stderr.write(
            "Cannot run tiebreak: MEDIA_SENSITIVE_PYTHON=%r is not an executable interpreter.\n"
            "Unset it or point it at one (see check_prereqs.sh --json).\n"
            % os.environ.get("MEDIA_SENSITIVE_PYTHON"))
        return 3
    os.environ["MEDIA_SENSITIVE_REEXEC"] = "1"
    try:
        os.execv(target, [target, os.path.abspath(__file__)] + list(argv))
    except OSError as exc:
        sys.stderr.write("Cannot run tiebreak: cannot start interpreter %r (%s).\n"
                         % (target, exc))
        return 3
    return None


def build_parser():
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter,
        allow_abbrev=False)
    ap.add_argument("--out", help="scan output dir containing plan.json (writes reports here)")
    ap.add_argument("--plan", help="path to plan.json (out = its folder); alternative to --out")
    ap.add_argument("--tiebreak-model", "--model", dest="tiebreak_model", required=True,
                    help="extra model name from scripts/bakeoff_models.json")
    ap.add_argument("--manifest", default=DEFAULT_REGISTRY,
                    help="model registry JSON (default: scripts/bakeoff_models.json)")
    ap.add_argument("--models-dir", help="model cache (default: fetch_models.default_models_dir())")
    ap.add_argument("--mock", help="tests only: JSON scores, no weights/download/numpy")
    ap.add_argument("--labels", help="optional #611 labels.csv for precision/miss rate per bucket "
                                     "(else OUT/labels.csv when present)")
    ap.add_argument("--tiebreak-quorum", type=float, default=None,
                    help="quorum fraction for N models (default 0.75; ceil(0.75*N) votes; "
                         "with 1 model no quorum is claimed)")
    ap.add_argument("--tiebreak-safe-at", type=float, default=None,
                    help="likely_safe cutoff: score < this (default 0.1)")
    ap.add_argument("--tiebreak-sensitive-at", type=float, default=None,
                    help="likely_sensitive cutoff: score >= this (default 0.8)")
    ap.add_argument("--tiebreak-max-frames", type=int, default=DEFAULT_MAX_FRAMES,
                    help="stored frames scored per unit (default 5, most suspicious first)")
    ap.add_argument("--only-unsure", action="store_true",
                    help="score only review units the previous passes left unsure/unscored")
    ap.add_argument("--no-resume", action="store_true",
                    help="ignore this model's tiebreak journal and rescore every eligible unit")
    ap.add_argument("--gpu-provider", default="cpu",
                    choices=("cpu", "auto", "cuda", "dml", "directml", "coreml"))
    ap.add_argument("--gpu-concurrency", type=int,
                    default=cl.GPU_INFER_CONCURRENCY_DEFAULT)
    ap.add_argument("--gpu-mem-limit", default=None)
    ap.add_argument("--infer-batch", type=int, default=cl.INFER_BATCH)
    ap.add_argument("--jobs", type=int, default=1,
                    help="units processed in parallel (default 1; outputs sorted/identical)")
    ap.add_argument("--progress", choices=("on", "off"), default="off",
                    help="stderr progress lines (default off)")
    return ap


def main(argv=None):
    ml.fix_stdio()
    argv = ml.normalize_tz_argv(list(sys.argv[1:] if argv is None else argv))
    ap = build_parser()
    a = ap.parse_args(argv)
    if not a.out and not a.plan:
        ap.error("one of --out or --plan is required")
    out = a.out
    if a.plan:
        p = os.path.abspath(a.plan)
        if out:
            if os.path.realpath(os.path.join(out, "plan.json")) != os.path.realpath(p):
                ap.error("--out and --plan point to different scan outputs")
        out = os.path.dirname(p)
    if not a.mock:
        rc = _maybe_reexec(argv)
        if rc:
            return rc
        try:
            fm.load_manifest(a.manifest)
        except (OSError, ValueError) as exc:
            sys.exit("tiebreak: %s" % exc)
    try:
        summary = run_pass(
            out, a.tiebreak_model, manifest=a.manifest, models_dir=a.models_dir,
            mock=a.mock, labels=a.labels, quorum=a.tiebreak_quorum,
            safe_at=a.tiebreak_safe_at, sensitive_at=a.tiebreak_sensitive_at,
            max_frames=a.tiebreak_max_frames, only_unsure=a.only_unsure,
            no_resume=a.no_resume, gpu_provider=a.gpu_provider,
            gpu_concurrency=a.gpu_concurrency, gpu_mem_limit=a.gpu_mem_limit,
            infer_batch=a.infer_batch, jobs=a.jobs, progress=(a.progress == "on"),
        )
    except TiebreakError as exc:
        sys.stderr.write("tiebreak: %s\n" % exc)
        return 1
    except ValueError as exc:
        sys.stderr.write("tiebreak: %s\n" % exc)
        return 1
    counts = summary["buckets"]
    print("tiebreak pass %s: %d review unit(s), %d scored, %d reused; buckets: "
          "%d likely_sensitive, %d unsure, %d likely_safe, %d unscored -> %s (advisory only; "
          "tiers unchanged, no auto-clear)" % (
              summary["model"], summary["total_review"], summary["scored"], summary["reused"],
              counts.get("likely_sensitive", 0), counts.get("unsure", 0),
              counts.get("likely_safe", 0), counts.get("unscored", 0),
              os.path.join(out, "report.html")))
    return 0


if __name__ == "__main__":
    sys.exit(main())
