"""Classifier backends for media-sensitive.

  MockBackend  - reads scores from a JSON file (tests only, no models, no numpy)
  RealBackend  - NudeNet 320n detector + second-opinion ViT, numpy + onnxruntime; frames are
                 decoded by ffmpeg (no Pillow/OpenCV). Runs fully offline.

Every backend returns, per frame:
  {"det_core": float, "det_body": float, "det_covered": float, "top": str|None, "second": float|None}
FACE_* classes are never used (no face, gender or identity features).

Mock JSON format:
  {"second_opinion": true,                       # optional, false -> second always None
   "files": {"name.jpg": {"det_core": .7, "second": .6},
             "clip.mp4": {"default": {"det_core": 0}, "frames": {"3": {"det_core": .9, "second": .8}}}}}
Keys are file basenames; frame numbers are the 0-based index in time order after de-duplication.
"""
import json
import os
import re
import sys
import threading

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import fetch_models as fm  # noqa: E402
import frames as fr  # noqa: E402
import tiers  # noqa: E402

# NudeNet 3.4.2 label order (index = class channel). Taken from the reference nudenet.py;
# S04 must confirm it against the real weights (decode parity).
NUDENET_LABELS = [
    "FEMALE_GENITALIA_COVERED", "FACE_FEMALE", "BUTTOCKS_EXPOSED", "FEMALE_BREAST_EXPOSED",
    "FEMALE_GENITALIA_EXPOSED", "MALE_BREAST_EXPOSED", "ANUS_EXPOSED", "FEET_EXPOSED",
    "BELLY_COVERED", "FEET_COVERED", "ARMPITS_COVERED", "ARMPITS_EXPOSED", "FACE_MALE",
    "BELLY_EXPOSED", "MALE_GENITALIA_EXPOSED", "ANUS_COVERED", "FEMALE_BREAST_COVERED",
    "BUTTOCKS_COVERED"]
CORE = ("FEMALE_GENITALIA_EXPOSED", "MALE_GENITALIA_EXPOSED", "ANUS_EXPOSED", "FEMALE_BREAST_EXPOSED")
BODY = ("BUTTOCKS_EXPOSED",)
COVERED = ("FEMALE_GENITALIA_COVERED", "FEMALE_BREAST_COVERED")
DET_SIZE = 320
DET_SCORE, DET_IOU = 0.25, 0.45
INFER_BATCH = 32  # frames per onnxruntime session.run (S-PERF #215; was 1 run/frame)

# S-GPU (#182): opt-in onnxruntime ExecutionProviders. CPU is the default and
# the only path CI exercises (runners have no GPU). GPU backends activate only
# when the installed onnxruntime build provides them; otherwise the scan warns
# on stderr and falls back to CPU. No new dependency: onnxruntime-gpu and
# friends are never required.
GPU_PROVIDER_ALIASES = {
    "cpu": "cpu",
    "cuda": "cuda",
    "dml": "dml",
    "directml": "dml",
    "coreml": "coreml",
}
GPU_EP_FOR = {
    "cuda": "CUDAExecutionProvider",
    "dml": "DmlExecutionProvider",
    "coreml": "CoreMLExecutionProvider",
}
GPU_AUTO_ORDER = ("cuda", "dml", "coreml")
CPU_EP = "CPUExecutionProvider"
# SENS-VIT-GPU (#609): the int8 ViT graph uses DynamicQuantizeLinear, which
# has no CUDA kernel in ONNX Runtime, so most of its nodes run on CPU. Every
# GPU backend therefore uses the pinned fp32 ViT from the same upstream repo
# (models.json role second-opinion-fp32); CPU keeps the int8 default.
GPU_SECOND_OPINION_ROLE = "second-opinion-fp32"
SECOND_OPINION_ROLE = "second-opinion"

# S-GPUMEM (#223): one shared session per model, so N --jobs threads infer
# on the same CUDA context. The arena grows at the concurrency peak and never
# shrinks, so concurrent runs OOM where serial ones fit: GPU inference is
# gated to GPU_INFER_CONCURRENCY_DEFAULT simultaneous session.run calls
# (opt-in higher with --gpu-concurrency), and the CUDA arena is capped by
# behaviour, not by hope: kSameAsRequested (grow only by what was asked,
# never by doubling) plus an optional gpu_mem_limit byte cap.
GPU_INFER_CONCURRENCY_DEFAULT = 1
CUDA_ARENA_EXTEND_STRATEGY = "kSameAsRequested"


def parse_gpu_mem_limit(value):
    """CUDA arena cap in bytes (S-GPUMEM #223): None/'' -> None (no cap);
    int -> bytes; '8GB'/'512MB'/'1024KB'/'123' (case-insensitive, spaces
    allowed). Raises ValueError on anything else (including 0/negatives)."""
    if value is None:
        return None
    if isinstance(value, bool):
        raise ValueError("bad --gpu-mem-limit: %r (need e.g. 8GB, 512MB, or bytes)" % (value,))
    if isinstance(value, int):
        if value < 1:
            raise ValueError("bad --gpu-mem-limit: %r (must be >= 1 byte)" % (value,))
        return value
    s = str(value).strip()
    if not s:
        return None
    m = re.match(r"^([0-9]+(?:\.[0-9]+)?)\s*([kKmMgG]?[bB]?)?$", s)
    if not m:
        raise ValueError("bad --gpu-mem-limit: %r (need e.g. 8GB, 512MB, or bytes)" % (value,))
    mult = {"": 1, "b": 1, "kb": 1024, "mb": 1024 ** 2, "gb": 1024 ** 3}
    unit = (m.group(2) or "").lower()
    if unit not in mult:
        raise ValueError("bad --gpu-mem-limit: %r (need e.g. 8GB, 512MB, or bytes)" % (value,))
    out = int(float(m.group(1)) * mult[unit])
    if out < 1:
        raise ValueError("bad --gpu-mem-limit: %r (must be >= 1 byte)" % (value,))
    return out


def cuda_provider_options(gpu_mem_limit=None, arena_extend_strategy=None):
    """CUDAExecutionProvider options dict (S-GPUMEM #223). The arena never
    doubles on a peak: kSameAsRequested unless overridden; the byte cap is
    included only when set (onnxruntime wants it as a string)."""
    opts = {"arena_extend_strategy": arena_extend_strategy or CUDA_ARENA_EXTEND_STRATEGY}
    if gpu_mem_limit is not None:
        opts["gpu_mem_limit"] = str(int(gpu_mem_limit))
    return opts


def build_session_providers(gpu_used, gpu_mem_limit=None, arena_extend_strategy=None):
    """Provider list for InferenceSession (S-GPUMEM #223). CUDA carries its
    (name, options) tuple first + CPU fallback, so a missing kernel still
    runs; every other backend keeps the plain provider names."""
    if gpu_used == "cuda":
        return [("CUDAExecutionProvider",
                 cuda_provider_options(gpu_mem_limit, arena_extend_strategy)),
                CPU_EP]
    if gpu_used == "cpu":
        return [CPU_EP]
    return [GPU_EP_FOR[gpu_used], CPU_EP]


# SENS-CUDA-DLL (#600): the pip nvidia-* wheels keep cudnn64_9.dll /
# cublasLt64_13.dll under site-packages/nvidia/**/bin, which Windows never
# searches. Before any session is created on Windows, call
# onnxruntime.preload_dlls() when the installed build has it AND put every
# nvidia DLL directory on PATH / os.add_dll_directory (handles kept alive).
# Idempotent: repeated calls do not duplicate PATH entries or handles.
_DLL_STATE = {"preload_calls": 0, "preload_attempted": False, "dirs": set(),
              "handles": [], "errors": []}


def _reset_gpu_dll_state():
    """Test seam: forget cached preload/DLL-dir state (handles are fakes there)."""
    _DLL_STATE.update({"preload_calls": 0, "preload_attempted": False,
                       "dirs": set(), "handles": [], "errors": []})


def _site_packages_dirs():
    """site-packages candidates of the running interpreter, stdlib only."""
    out = []
    try:
        import sysconfig
        paths = sysconfig.get_paths()
        for key in ("purelib", "platlib"):
            p = paths.get(key)
            if p and p not in out:
                out.append(p)
    except Exception:
        pass
    try:
        import site
        for p in site.getsitepackages():
            if p and p not in out:
                out.append(p)
        if hasattr(site, "getusersitepackages"):
            up = site.getusersitepackages()
            if up and up not in out:
                out.append(up)
    except Exception:
        pass
    return out


def nvidia_dll_dirs(site_paths=None):
    """Directories holding *.dll under <site-packages>/nvidia (pip CUDA wheels).

    The wheel layout moves between generations (e.g. nvidia/cu13/bin/x86_64
    and nvidia/cudnn/bin), so walk the nvidia tree instead of fixed subpaths.
    Sorted for deterministic PATH order; empty when no wheel is installed.
    """
    if site_paths is None:
        site_paths = _site_packages_dirs()
    found, seen = [], set()
    for sp in site_paths:
        root = os.path.join(sp, "nvidia")
        if not os.path.isdir(root):
            continue
        for d, _dirs, files in os.walk(root):
            if any(f.lower().endswith(".dll") for f in files):
                nd = os.path.normcase(os.path.normpath(d))
                if nd not in seen:
                    seen.add(nd)
                    found.append(d)
    return sorted(found)


def preload_gpu_dlls(ort=None, platform=None, env=None, add_dll_directory=None,
                     site_paths=None):
    """Windows CUDA DLL bootstrap before creating onnxruntime sessions (#600).

    Returns the directories newly appended to PATH ([] off Windows or when
    already present). Idempotent; never raises: a failing preload_dlls or
    add_dll_directory is recorded in _DLL_STATE['errors'] and the PATH fallback
    still runs. os.add_dll_directory handles stay referenced for process life.
    """
    plat = platform if platform is not None else sys.platform
    if plat not in ("win32", "nt", "cygwin", "msys"):
        return []
    env = os.environ if env is None else env
    if ort is None:
        try:
            import onnxruntime as ort
        except Exception:
            ort = None
    dirs = nvidia_dll_dirs(site_paths)
    sep = ";" if plat in ("win32", "nt") else os.pathsep
    path_key = next((k for k in env.keys() if k.upper() == "PATH"), "PATH")
    entries = [e for e in (env.get(path_key) or "").split(sep) if e]
    norm_entries = {os.path.normcase(os.path.normpath(e.rstrip("\\/"))) for e in entries}
    add_fn = add_dll_directory
    if add_fn is None and plat in ("win32", "nt"):
        add_fn = getattr(os, "add_dll_directory", None)
    added = []
    for d in dirs:
        nd = os.path.normcase(os.path.normpath(d))
        if nd not in norm_entries:
            added.append(d)
            norm_entries.add(nd)
        if add_fn is not None and nd not in _DLL_STATE["dirs"]:
            try:
                _DLL_STATE["handles"].append(add_fn(d))
                _DLL_STATE["dirs"].add(nd)
            except Exception as exc:
                _DLL_STATE["errors"].append("add_dll_directory %s: %s" % (d, exc))
    if added:
        base = env.get(path_key) or ""
        env[path_key] = sep.join(([base] if base else []) + added)
    if ort is not None and not _DLL_STATE["preload_attempted"]:
        fn = getattr(ort, "preload_dlls", None)
        if callable(fn):
            _DLL_STATE["preload_attempted"] = True
            _DLL_STATE["preload_calls"] += 1
            try:
                # onnxruntime.preload_dlls prints failures to stdout; capture
                # them so scan stdout stays byte-identical/quiet.
                import contextlib
                import io
                buf = io.StringIO()
                with contextlib.redirect_stdout(buf):
                    fn()
                if buf.getvalue().strip():
                    _DLL_STATE["errors"].append("preload_dlls: %s" % buf.getvalue().strip())
            except Exception as exc:
                _DLL_STATE["errors"].append("preload_dlls: %s" % exc)
    return added


class InferenceGate:
    """Cap on simultaneous GPU session.run calls (S-GPUMEM #223).

    One backend (one shared session pair) serves every --jobs worker thread;
    the gate serialises the GPU runs so the CUDA arena peaks at `limit`
    concurrent inferences instead of `--jobs`. CPU inference never goes
    through the gate. No onnxruntime needed: pure threading, CI-testable.
    """

    def __init__(self, concurrency=GPU_INFER_CONCURRENCY_DEFAULT):
        if isinstance(concurrency, bool) or not isinstance(concurrency, int) \
                or concurrency < 1:
            raise ValueError("gpu concurrency must be an int >= 1, got %r" % (concurrency,))
        self.limit = concurrency
        self._sem = threading.Semaphore(concurrency)

    def __enter__(self):
        self._sem.acquire()
        return self

    def __exit__(self, *exc):
        self._sem.release()
        return False


def normalize_gpu_provider(value):
    """Canonical provider key ('cpu'|'auto'|'cuda'|'dml'|'coreml'). Raises ValueError."""
    key = (value or "").strip().lower()
    if key == "auto":
        return "auto"
    key = GPU_PROVIDER_ALIASES.get(key, None)
    if key is None:
        raise ValueError(
            "unknown --gpu-provider %r (expected one of: cpu, auto, cuda, dml, directml, coreml)" % (value,))
    return key


def resolve_execution_providers(requested="cpu", available=()):
    """Pure provider resolution (no onnxruntime import; `available` = ort.get_available_providers()).

    Returns (providers, used, warning): `providers` is the list for
    InferenceSession (requested GPU EP first + CPU fallback, so a missing
    kernel still runs); `used` is the canonical key actually selected
    ('cpu' on fallback); `warning` names the fallback or None.
    """
    key = normalize_gpu_provider(requested)
    have = set(available or ())
    if key == "cpu":
        return ([CPU_EP], "cpu", None)
    if key == "auto":
        for cand in GPU_AUTO_ORDER:
            if GPU_EP_FOR[cand] in have:
                return ([GPU_EP_FOR[cand], CPU_EP], cand, None)
        return ([CPU_EP], "cpu", None)
    ep = GPU_EP_FOR[key]
    if ep in have:
        return ([ep, CPU_EP], key, None)
    return ([CPU_EP], "cpu",
            "GPU provider %r (%s) is not available in this onnxruntime build; "
            "falling back to CPU (install the matching onnxruntime build to use it)" % (key, ep))


def select_second_opinion_entry(models, gpu_selected):
    """Pick the second-opinion manifest entry for the selected provider.

    SENS-VIT-GPU (#609): the int8 ViT uses DynamicQuantizeLinear, which has no
    CUDA kernel, so any non-CPU provider must use the pinned fp32 ViT (role
    second-opinion-fp32). CPU keeps the int8 default. Raises BackendUnavailable
    when the required entry is missing from the manifest.
    """
    if gpu_selected != "cpu":
        e = next((m for m in models if m.get("role") == GPU_SECOND_OPINION_ROLE), None)
        if e is None:
            raise BackendUnavailable(
                "GPU second-opinion model missing from manifest (role %s): the int8 "
                "ViT needs DynamicQuantizeLinear, which has no CUDA kernel; the GPU "
                "path requires the pinned fp32 model" % GPU_SECOND_OPINION_ROLE)
        return e
    return next((m for m in models if m.get("role") == SECOND_OPINION_ROLE
                 and m.get("default")), None)


class BackendUnavailable(Exception):
    pass


class MockBackend:
    name = "mock"
    raw_specs = None  # no tensor extraction: scores come from JSON, frames stay PNG paths

    def __init__(self, path, second_opinion=True, gpu_provider="cpu",
                 gpu_concurrency=GPU_INFER_CONCURRENCY_DEFAULT, gpu_mem_limit=None,
                 arena_extend_strategy=None):
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
        self.files = data.get("files", {})
        self.second_on = data.get("second_opinion", True) and second_opinion
        # Mock ignores execution: scores come from JSON. The flags are still
        # validated + recorded so `--gpu-provider` never changes mock verdicts
        # and a provider change still invalidates the resume journal.
        self.gpu_requested = normalize_gpu_provider(gpu_provider)
        if isinstance(gpu_concurrency, bool) or not isinstance(gpu_concurrency, int) \
                or gpu_concurrency < 1:
            raise ValueError("--gpu-concurrency must be >= 1, got %r" % (gpu_concurrency,))
        self.gpu_concurrency = gpu_concurrency
        self.gpu_mem_limit = parse_gpu_mem_limit(gpu_mem_limit)
        self.arena_extend_strategy = arena_extend_strategy or CUDA_ARENA_EXTEND_STRATEGY
        self.providers = [CPU_EP]
        self.gpu_used = "cpu"
        self.gpu_warning = None
        self.info = {"backend": "mock", "gpu_provider": self.gpu_requested,
                     "gpu_used": "cpu", "execution_providers": [CPU_EP],
                     "gpu_concurrency": self.gpu_concurrency,
                     "gpu_mem_limit": self.gpu_mem_limit,
                     "arena_extend_strategy": self.arena_extend_strategy}
        self.call_log = data.get("call_log")  # tests: JSON-lines file of every frame handed to the classifier
        self._lock = threading.Lock()  # S-PAR: one line per frame stays intact under --jobs N

    def classify(self, key, idx, png):
        if self.call_log:
            with self._lock, open(self.call_log, "a", encoding="utf-8") as fh:
                fh.write(json.dumps({"key": key, "idx": idx, "png": png}) + "\n")
        spec = self.files.get(key, {})
        base = spec.get("default")
        if base is None:
            base = {k: v for k, v in spec.items() if k != "frames"}
        rec = dict(base)
        rec.update(spec.get("frames", {}).get(str(idx), {}))
        if rec.get("error") is not None:
            # S-GPUMEM (#223) test seam: fail this frame like a CUDA error
            # (illegal memory access, CUDNN_STATUS_EXECUTION_FAILURE) so the
            # scan's per-unit tolerance is exercisable without a GPU.
            raise RuntimeError(str(rec["error"]))
        out = {"det_core": float(rec.get("det_core", 0.0)), "det_body": float(rec.get("det_body", 0.0)),
               "det_covered": float(rec.get("det_covered", 0.0)), "top": rec.get("top"),
               "second": None}
        if self.second_on and rec.get("second") is not None:
            out["second"] = float(rec["second"])
        return out

    def classify_batch(self, items, batch=None):
        """One classify() per item, chunked like RealBackend so --infer-batch
        is exercised on the mock path too. items: [(key, idx, png), ...]."""
        if batch is None:
            batch = INFER_BATCH
        if batch < 1:
            raise ValueError("batch must be >= 1, got %r" % (batch,))
        out = []
        for start in range(0, len(items), batch):
            out.extend(self.classify(k, i, p) for k, i, p in items[start:start + batch])
        return out

    def classify_raw_batch(self, items, batch=None):
        """SENS-SPAWN-PERF (#601) interface parity: raw tensors are ignored on
        the mock path (scores come from JSON; png stays the frame identifier)."""
        return self.classify_batch([(k, i, p) for k, i, p, _raw in items], batch=batch)


def nms(boxes, scores, iou_thr):
    """Class-agnostic NMS. boxes: (N,4) numpy xyxy. Returns kept indices (score order)."""
    import numpy as np
    order = scores.argsort()[::-1]
    keep = []
    areas = (boxes[:, 2] - boxes[:, 0]) * (boxes[:, 3] - boxes[:, 1])
    while order.size:
        i = order[0]
        keep.append(int(i))
        rest = order[1:]
        if not rest.size:
            break
        x1 = np.maximum(boxes[i, 0], boxes[rest, 0])
        y1 = np.maximum(boxes[i, 1], boxes[rest, 1])
        x2 = np.minimum(boxes[i, 2], boxes[rest, 2])
        y2 = np.minimum(boxes[i, 3], boxes[rest, 3])
        inter = np.maximum(0, x2 - x1) * np.maximum(0, y2 - y1)
        iou = inter / np.maximum(areas[i] + areas[rest] - inter, 1e-9)
        order = rest[iou <= iou_thr]
    return keep


def decode_yolo(output, score_thr=DET_SCORE, iou_thr=DET_IOU, labels=NUDENET_LABELS):
    """output: numpy (1, 4+C, N) YOLOv8 head. Returns {label: best score} after NMS."""
    import numpy as np
    preds = np.squeeze(output, axis=0).T  # (N, 4+C)
    scores_all = preds[:, 4:]
    cls = scores_all.argmax(axis=1)
    conf = scores_all.max(axis=1)
    m = conf >= score_thr
    if not m.any():
        return {}
    p, cls, conf = preds[m], cls[m], conf[m]
    cx, cy, w, h = p[:, 0], p[:, 1], p[:, 2], p[:, 3]
    boxes = np.stack([cx - w / 2, cy - h / 2, cx + w / 2, cy + h / 2], axis=1)
    best = {}
    for i in nms(boxes, conf, iou_thr):
        label = labels[int(cls[i])] if int(cls[i]) < len(labels) else "CLASS_%d" % int(cls[i])
        best[label] = max(best.get(label, 0.0), float(conf[i]))
    return best


def summarize(best):
    def top_of(names):
        vals = [(best.get(n, 0.0), n) for n in names]
        return max(vals)
    core, core_n = top_of(CORE)
    body, body_n = top_of(BODY)
    cov, cov_n = top_of(COVERED)
    ranked = max([(core, core_n), (body, body_n), (cov, cov_n)])
    return {"det_core": core, "det_body": body, "det_covered": cov,
            "top": ranked[1] if ranked[0] > 0 else None}


def softmax(x):
    import numpy as np
    e = np.exp(x - x.max())
    return e / e.sum()


class RealBackend:
    name = "onnx"

    # P8-CORRECT (#238): the session only tries the requested backend when the
    # installed build provides it; the effective backend is read back from the
    # session, so the recorded `gpu_used`/`execution_providers` describe what
    # ran, never what was asked. Without this a silent CPU fallback records GPU.
    def _mk_session(self, ort, opts, path, providers):
        sess = ort.InferenceSession(path, opts, providers=list(providers))
        return sess, list(sess.get_providers())

    def __init__(self, models_dir, manifest=fm.DEFAULT_MANIFEST, second_opinion=True,
                 gpu_provider="cpu", gpu_concurrency=GPU_INFER_CONCURRENCY_DEFAULT,
                 gpu_mem_limit=None, arena_extend_strategy=None):
        try:
            import numpy as np
            import onnxruntime as ort
        except ImportError as exc:
            raise BackendUnavailable("numpy/onnxruntime missing (%s)" % exc)
        self.np = np
        # SENS-CUDA-DLL (#600): load pip-wheel CUDA/cuDNN DLLs before the
        # providers are queried and the sessions are created.
        preload_gpu_dlls(ort)
        models = fm.load_manifest(manifest)
        # Resolve the provider BEFORE picking the second-opinion model: a GPU
        # backend needs the fp32 ViT (SENS-VIT-GPU #609), CPU keeps the int8
        # default. The effective provider is still read back from the sessions.
        try:
            available = list(ort.get_available_providers())
        except Exception:
            available = [CPU_EP]
        self.gpu_requested = normalize_gpu_provider(gpu_provider)
        if isinstance(gpu_concurrency, bool) or not isinstance(gpu_concurrency, int) \
                or gpu_concurrency < 1:
            raise ValueError("--gpu-concurrency must be >= 1, got %r" % (gpu_concurrency,))
        self.gpu_concurrency = gpu_concurrency
        self.gpu_mem_limit = parse_gpu_mem_limit(gpu_mem_limit)
        self.arena_extend_strategy = arena_extend_strategy or CUDA_ARENA_EXTEND_STRATEGY
        _providers, _sel, self.gpu_warning = resolve_execution_providers(
            self.gpu_requested, available)
        det_e = next((m for m in models if m["role"] == "detector" and m.get("default")), None)
        ok, why = fm.cached_ok(models_dir, det_e) if det_e else (False, "not in manifest")
        if not ok:
            raise BackendUnavailable("detector model not ready: %s (%s)"
                                     % (det_e["name"] if det_e else "detector", why))
        self.entries = {"detector": det_e}
        if second_opinion:
            sec_e = select_second_opinion_entry(models, _sel)
            if _sel != "cpu":
                ok, why = fm.cached_ok(models_dir, sec_e)
                if not ok:
                    raise BackendUnavailable(
                        "second-opinion model not ready for GPU: %s (%s); the GPU path uses "
                        "the fp32 ViT (int8 DynamicQuantizeLinear has no CUDA kernel). "
                        "Fetch it with: python3 -I fetch_models.py --only %s"
                        % (sec_e["name"], why, sec_e["name"]))
            else:
                ok, why = fm.cached_ok(models_dir, sec_e) if sec_e else (False, "not in manifest")
                if not ok:
                    raise BackendUnavailable("second-opinion model not ready: %s (%s)"
                                             % (sec_e["name"] if sec_e else "second-opinion", why))
            # Keyed by the logical role so info.models keeps one stable shape
            # and the resume header records the exact model that ran (name+sha).
            self.entries[SECOND_OPINION_ROLE] = sec_e
        # Session providers carry the S-GPUMEM (#223) CUDA arena options and
        # the #238 session-level read-back stays on _mk_session below: the
        # recorded providers are what the session reports, never the request.
        self.session_providers = build_session_providers(
            _sel, self.gpu_mem_limit, self.arena_extend_strategy)
        opts = ort.SessionOptions()
        opts.log_severity_level = 3
        self.det, det_eps = self._mk_session(
            ort, opts, fm.model_path(models_dir, self.entries["detector"]),
            self.session_providers if _sel == "cuda" else _providers)
        self.sec = None
        sec_eps = []
        if second_opinion:
            e = self.entries["second-opinion"]
            self.sec, sec_eps = self._mk_session(
                ort, opts, fm.model_path(models_dir, e),
                self.session_providers if _sel == "cuda" else _providers)
            self.pre = e["preprocess"]
        if self.sec is not None and set(sec_eps) != set(det_eps):
            raise BackendUnavailable("detector and second-opinion sessions disagree on providers "
                                     "(%s vs %s)" % (det_eps, sec_eps))
        # P8-CORRECT (#238): the recorded backend is read back from the session,
        # never the request: onnxruntime falls back to CPU silently when the
        # requested EP has no kernel, so `gpu_used`/`execution_providers` must
        # describe what runs. A disagreement between the two sessions (one fell
        # back, the other did not) refuses instead of recording a split verdict.
        self.providers = det_eps
        self.gpu_used = _sel
        if _sel != "cpu" and not any(ep != CPU_EP for ep in det_eps):
            # the requested EP is gone at session level: it fell back to CPU.
            self.gpu_used = "cpu"
            if not self.gpu_warning:
                self.gpu_warning = ("GPU provider %r fell back to CPU at session level "
                                    "(install the matching onnxruntime build to use it)"
                                    % (self.gpu_requested,))
        self.info = {"backend": "onnx",
                     "models": {r: {"name": e["name"], "sha256": e["sha256"]} for r, e in self.entries.items()},
                     "gpu_provider": self.gpu_requested, "gpu_used": self.gpu_used,
                     "execution_providers": list(self.providers),
                     "gpu_concurrency": self.gpu_concurrency,
                     "gpu_mem_limit": self.gpu_mem_limit,
                     "arena_extend_strategy": self.arena_extend_strategy}
        # S-GPUMEM (#223): one shared session pair for every --jobs thread.
        # GPU runs go through the gate (default 1 at a time); a GPU failure
        # (CUDA error, cuDNN failure, OOM) warns once, retries the batch on
        # CPU-only sessions, and latches to CPU for the rest of the run: an
        # inference error never kills the scan. CPU-only runs need no gate
        # and no fallback sessions.
        self._gate = InferenceGate(self.gpu_concurrency) if self.gpu_used != "cpu" else None
        self._cpu_latched = False
        self._latch_lock = threading.Lock()
        self.det_cpu = self.sec_cpu = None
        if self.gpu_used != "cpu":
            cpu_opts = ort.SessionOptions()
            cpu_opts.log_severity_level = 3
            self.det_cpu, _ = self._mk_session(
                ort, cpu_opts, fm.model_path(models_dir, self.entries["detector"]), [CPU_EP])
            if second_opinion:
                self.sec_cpu, _ = self._mk_session(
                    ort, cpu_opts, fm.model_path(models_dir, e), [CPU_EP])
        # SENS-SPAWN-PERF (#601): raw tensor specs produced by one ffmpeg call
        # per video (shared by both models instead of one decode per model).
        self.raw_specs = [("det", DET_SIZE, DET_SIZE, True)]
        if second_opinion:
            self.raw_specs.append(("sec", self.pre["size"], self.pre["size"], False))

    def _guarded_run(self, sess, cpu_sess, feed, what, input_name=None):
        """One session.run: gated + GPU-fallible, CPU always available (S-GPUMEM #223).

        GPU path serialises through the gate; a GPU exception retries this
        batch on the CPU session and latches the backend to CPU (warn once).
        CPU-only backends (cpu_sess None) run straight through."""
        if input_name is None:
            input_name = sess.get_inputs()[0].name
        if cpu_sess is None or getattr(self, "gpu_used", "cpu") == "cpu":
            return sess.run(None, {input_name: feed})[0]
        if getattr(self, "_cpu_latched", False):
            return cpu_sess.run(None, {input_name: feed})[0]
        gate = getattr(self, "_gate", None)  # set whenever a GPU backend is in use (never None here)
        if gate is None:
            return sess.run(None, {input_name: feed})[0]
        with gate:
            try:
                return sess.run(None, {input_name: feed})[0]
            except Exception as exc:
                with self._latch_lock:
                    first = not self._cpu_latched
                    self._cpu_latched = True
                if first:
                    sys.stderr.write(
                        "warning: GPU inference failed (%s: %s); retrying this batch on CPU "
                        "and staying on CPU for the rest of this run\n" % (what, exc))
                return cpu_sess.run(None, {input_name: feed})[0]

    def _raw_bytes(self, value):
        if isinstance(value, (bytes, bytearray, memoryview)):
            return bytes(value)
        with open(value, "rb") as fh:
            return fh.read()

    def _pre_det_raw(self, raw):
        np = self.np
        buf = self._raw_bytes(raw)
        if len(buf) != DET_SIZE * DET_SIZE * 3:
            raise RuntimeError("detector tensor has %d bytes, expected %d"
                               % (len(buf), DET_SIZE * DET_SIZE * 3))
        x = np.frombuffer(buf, dtype=np.uint8).reshape(DET_SIZE, DET_SIZE, 3).transpose(2, 0, 1)
        return x.astype(np.float32) / 255.0

    def _pre_det(self, png):
        return self._pre_det_raw(fr.raw_rgb(png, DET_SIZE, DET_SIZE, pad_square=True))

    def _detect_arrays(self, arrs):
        x = self.np.stack(arrs)
        out = self._guarded_run(self.det, getattr(self, "det_cpu", None), x, "detector")
        return [summarize(decode_yolo(out[i:i + 1])) for i in range(len(arrs))]

    def _detect(self, png):
        return self._detect_arrays([self._pre_det(png)])[0]

    def _detect_batch(self, pngs):
        """One session.run for the whole batch (S-PERF #215)."""
        return self._detect_arrays([self._pre_det(p) for p in pngs])

    def _detect_raw_batch(self, raws):
        """SENS-SPAWN-PERF (#601): same batched run from pre-decoded raw tensors."""
        return self._detect_arrays([self._pre_det_raw(r) for r in raws])

    def _pre_sec_raw(self, raw):
        np = self.np
        s = self.pre["size"]
        buf = self._raw_bytes(raw)
        if len(buf) != s * s * 3:
            raise RuntimeError("second-opinion tensor has %d bytes, expected %d"
                               % (len(buf), s * s * 3))
        x = np.frombuffer(buf, dtype=np.uint8).reshape(s, s, 3).astype(np.float32) / 255.0
        x = (x - np.array(self.pre["mean"], dtype=np.float32)) / np.array(self.pre["std"], dtype=np.float32)
        return x.transpose(2, 0, 1).astype(np.float32)

    def _pre_sec(self, png):
        return self._pre_sec_raw(fr.raw_rgb(png, self.pre["size"], self.pre["size"]))

    def _second_arrays(self, arrs):
        x = self.np.stack(arrs)
        logits = self._guarded_run(self.sec, getattr(self, "sec_cpu", None), x, "second-opinion")
        if logits.ndim != 2 or logits.shape[0] != len(arrs) or logits.shape[1] != 2:
            raise RuntimeError("second-opinion model returned shape %s, expected (%d, 2)"
                               % (logits.shape, len(arrs)))
        return [float(softmax(row)[self.pre["nsfw_index"]]) for row in logits]

    def _second(self, png):
        logits = self._guarded_run(
            self.sec, getattr(self, "sec_cpu", None), self._pre_sec(png)[None],
            "second-opinion").reshape(-1)
        if logits.size != 2:
            raise RuntimeError("second-opinion model returned %d outputs, expected 2" % logits.size)
        return float(softmax(logits)[self.pre["nsfw_index"]])

    def _second_batch(self, pngs):
        """One session.run for the whole batch (S-PERF #215)."""
        return self._second_arrays([self._pre_sec(p) for p in pngs])

    def _second_raw_batch(self, raws):
        """SENS-SPAWN-PERF (#601): same batched run from pre-decoded raw tensors."""
        return self._second_arrays([self._pre_sec_raw(r) for r in raws])

    def _empty_det(self):
        """Detector placeholder for frames skipped by the SENS-EARLY-EXIT (#610)
        second-opinion cut: second < 0.30 already makes frame_tier `safe`, so
        the detector output cannot change the tier. Frames with second >= 0.30
        (and --no-second-opinion runs) still run the detector."""
        return summarize({})

    def _classify_png_chunk(self, pngs):
        """Second opinion first; skip the detector when second < SECOND_CUT.
        Never gates the second model on the detector: a high second alone is
        still `review` (S04 #46)."""
        secs = self._second_batch(pngs) if self.sec is not None else [None] * len(pngs)
        if self.sec is None:
            dets = self._detect_batch(pngs)
        else:
            dets = [self._empty_det() for _ in pngs]
            need = [i for i, s in enumerate(secs)
                    if s is not None and s >= tiers.SECOND_CUT]
            if need:
                got = self._detect_batch([pngs[i] for i in need])
                for pos, i in enumerate(need):
                    dets[i] = got[pos]
        out = []
        for det, sec in zip(dets, secs):
            res = dict(det)
            res["second"] = sec
            out.append(res)
        return out

    def _classify_raw_chunk(self, chunk):
        have_raw = all(raw and "det" in raw for _k, _i, _p, raw in chunk)
        if self.sec is not None:
            if have_raw and all("sec" in raw for _k, _i, _p, raw in chunk):
                secs = self._second_raw_batch([raw["sec"] for _k, _i, _p, raw in chunk])
                dets = [self._empty_det() for _ in chunk]
                need = [i for i, s in enumerate(secs)
                        if s is not None and s >= tiers.SECOND_CUT]
                if need:
                    got = self._detect_raw_batch([chunk[i][3]["det"] for i in need])
                    for pos, i in enumerate(need):
                        dets[i] = got[pos]
                out = []
                for det, sec in zip(dets, secs):
                    res = dict(det)
                    res["second"] = sec
                    out.append(res)
                return out
            return self._classify_png_chunk([png for _k, _i, png, _raw in chunk])
        if have_raw:
            dets = self._detect_raw_batch([raw["det"] for _k, _i, _p, raw in chunk])
        else:
            dets = self._detect_batch([png for _k, _i, png, _raw in chunk])
        out = []
        for det in dets:
            res = dict(det)
            res["second"] = None
            out.append(res)
        return out

    def classify(self, key, idx, png):
        sec = self._second(png) if self.sec is not None else None
        if sec is not None and sec < tiers.SECOND_CUT:
            res = self._empty_det()
        else:
            res = self._detect(png)
        res["second"] = sec
        return res

    def classify_batch(self, items, batch=None):
        """Classify [(key, idx, png), ...] with one session.run per model per
        chunk (S-PERF #215). Returns results aligned with items."""
        if batch is None:
            batch = INFER_BATCH
        if batch < 1:
            raise ValueError("batch must be >= 1, got %r" % (batch,))
        out = []
        for start in range(0, len(items), batch):
            chunk = items[start:start + batch]
            out.extend(self._classify_png_chunk([p for _, _, p in chunk]))
        return out

    def classify_raw_batch(self, items, batch=None):
        """Classify [(key, idx, png, raw), ...] where `raw` is {name: path|bytes}
        from frames.extract_video_raw/raw_rgb_multi (SENS-SPAWN-PERF #601): one
        decode/preprocess per frame feeds every model, never one per model.
        Falls back to png decoding when a chunk has no raw tensors."""
        if batch is None:
            batch = INFER_BATCH
        if batch < 1:
            raise ValueError("batch must be >= 1, got %r" % (batch,))
        out = []
        for start in range(0, len(items), batch):
            out.extend(self._classify_raw_chunk(items[start:start + batch]))
        return out


def load_backend(mock=None, models_dir=None, second_opinion=True, gpu_provider="cpu",
                 gpu_concurrency=GPU_INFER_CONCURRENCY_DEFAULT, gpu_mem_limit=None,
                 arena_extend_strategy=None):
    if mock:
        return MockBackend(mock, second_opinion, gpu_provider, gpu_concurrency, gpu_mem_limit,
                           arena_extend_strategy)
    return RealBackend(models_dir or fm.default_models_dir(), second_opinion=second_opinion,
                       gpu_provider=gpu_provider, gpu_concurrency=gpu_concurrency,
                       gpu_mem_limit=gpu_mem_limit, arena_extend_strategy=arena_extend_strategy)
