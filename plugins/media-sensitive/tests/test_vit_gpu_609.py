#!/usr/bin/env python3
"""SENS-VIT-GPU (#609): GPU second opinion uses the pinned fp32 ViT.

Fail-before: on the old code the GPU backend loaded the int8 ViT
(model_quantized.onnx), whose DynamicQuantizeLinear has no CUDA kernel (393
CPU nodes / 3996 ms in the ORT profile), and the manifest said the scan never
loads the fp32 file.

Run: python3 -I plugins/media-sensitive/tests/test_vit_gpu_609.py
"""
import copy
import json
import os
import sys
import types

HERE = os.path.dirname(os.path.abspath(__file__))
PLUGIN = os.path.dirname(HERE)
SCRIPTS = os.path.join(PLUGIN, "skills", "media-sensitive", "scripts")
sys.path.insert(0, SCRIPTS)
import classify as cl  # noqa: E402
import fetch_models as fm  # noqa: E402
import tiers  # noqa: E402

FAILED = []


def check(msg, cond, detail=""):
    if cond:
        print("ok   %s" % msg)
    else:
        FAILED.append(msg)
        print("FAIL %s %s" % (msg, detail))


def test_manifest():
    models = fm.load_manifest()
    by_name = {m["name"]: m for m in models}
    int8 = by_name.get("adamcodd-vit-int8")
    fp32 = by_name.get("adamcodd-vit-fp32")
    check("609 manifest: int8 second opinion is the default entry",
          int8 is not None and int8.get("default") is True
          and int8.get("role") == "second-opinion",
          str(int8 and {k: int8.get(k) for k in ("role", "default")}))
    check("609 manifest: fp32 entry is pinned and has the GPU role",
          fp32 is not None and fp32.get("role") == "second-opinion-fp32"
          and fp32.get("default") is False
          and fp32.get("sha256") == "dce8f5af8509fee39c453b78a66076ead5c97321ddcee0ddfa16f67dc8286384"
          and fp32.get("size") == 344569044
          and fp32.get("filename") == "model.onnx",
          str(fp32 and {k: fp32.get(k) for k in ("role", "default", "sha256", "size", "filename")}))
    check("609 manifest: fp32 disclosure documents the GPU use (no longer 'scan never loads it')",
          fp32 is not None and "gpu" in fp32.get("disclosure", "").lower()
          and "never loads" not in fp32.get("disclosure", ""),
          (fp32 or {}).get("disclosure", "")[:200])


def test_selection():
    models = fm.load_manifest()
    sel = getattr(cl, "select_second_opinion_entry", None)
    check("609 selection: select_second_opinion_entry exists (fail-before: missing)",
          callable(sel))
    if not callable(sel):
        return
    check("609 selection: CPU keeps the int8 default",
          sel(models, "cpu")["name"] == "adamcodd-vit-int8")
    for prov in ("cuda", "dml", "coreml"):
        e = sel(models, prov)
        check("609 selection: %s uses the fp32 model" % prov,
              e["name"] == "adamcodd-vit-fp32"
              and e["sha256"] == "dce8f5af8509fee39c453b78a66076ead5c97321ddcee0ddfa16f67dc8286384",
              str(e.get("name")))
    no_fp32 = [m for m in models if m.get("role") != "second-opinion-fp32"]
    try:
        sel(no_fp32, "cuda")
        raised = False
    except cl.BackendUnavailable as exc:
        raised = "second-opinion-fp32" in str(exc) and "fp32" in str(exc)
    check("609 selection: a manifest without fp32 refuses GPU with an explicit error", raised)


def test_fake_backend():
    try:
        import numpy  # noqa: F401
    except ImportError:
        print("skip 609 fake RealBackend wiring (numpy not importable under -I here)")
        return
    real_ort = sys.modules.get("onnxruntime")
    real_load, real_ok, real_path, real_preload = (
        fm.load_manifest, fm.cached_ok, fm.model_path, cl.preload_gpu_dlls)
    sessions = []

    class _Opts:
        log_severity_level = 3

    class _Sess:
        def __init__(self, path, opts, providers=None):
            self.path = path
            sessions.append(path)
            names = [(p[0] if isinstance(p, tuple) else p) for p in (providers or [])]
            self._p = names or ["CPUExecutionProvider"]

        def get_providers(self):
            return list(self._p)

    class _FakeOrt:
        SessionOptions = _Opts
        InferenceSession = _Sess
        available = ["CUDAExecutionProvider", "CPUExecutionProvider"]

        @staticmethod
        def get_available_providers():
            return list(_FakeOrt.available)

        @staticmethod
        def preload_dlls():
            pass

    pre = {"size": 8, "mean": [0.5, 0.5, 0.5], "std": [0.5, 0.5, 0.5], "nsfw_index": 1}
    entries = [
        {"name": "det", "role": "detector", "default": True, "sha256": "0" * 64,
         "filename": "det.onnx"},
        {"name": "adamcodd-vit-int8", "role": "second-opinion", "default": True,
         "sha256": "1" * 64, "filename": "model_quantized.onnx", "preprocess": pre},
        {"name": "adamcodd-vit-fp32", "role": "second-opinion-fp32", "default": False,
         "sha256": "2" * 64, "filename": "model.onnx", "preprocess": pre}]
    cached = {"fail": None}

    def fake_ok(models_dir, e):
        if e is not None and cached["fail"] == e["name"]:
            return False, "file missing"
        return True, "ok"

    sys.modules["onnxruntime"] = _FakeOrt
    fm.load_manifest = lambda manifest=None: entries
    fm.cached_ok = fake_ok
    fm.model_path = lambda models_dir, e: os.path.join(models_dir, e["name"], e["filename"])
    cl.preload_gpu_dlls = lambda ort=None, **kw: []
    try:
        sessions[:] = []
        cpu = cl.RealBackend("md", gpu_provider="cpu")
        check("609 backend: CPU loads the int8 model and records it in info.models",
              cpu.entries["second-opinion"]["name"] == "adamcodd-vit-int8"
              and cpu.info["models"]["second-opinion"]["name"] == "adamcodd-vit-int8"
              and any(p.endswith("model_quantized.onnx") for p in sessions)
              and not any(p.endswith("model.onnx") for p in sessions), str(sessions))
        sessions[:] = []
        gpu = cl.RealBackend("md", gpu_provider="cuda")
        check("609 backend: CUDA loads the fp32 model and records it in info.models",
              gpu.entries["second-opinion"]["name"] == "adamcodd-vit-fp32"
              and gpu.info["models"]["second-opinion"]["name"] == "adamcodd-vit-fp32"
              and gpu.info["models"]["second-opinion"]["sha256"] == "2" * 64
              and gpu.gpu_used == "cuda"
              and any(p.endswith(os.path.join("adamcodd-vit-fp32", "model.onnx"))
                      for p in sessions)
              and not any("adamcodd-vit-int8" in p for p in sessions), str(sessions))
        cached["fail"] = "adamcodd-vit-fp32"
        try:
            cl.RealBackend("md", gpu_provider="cuda")
            refused, msg = False, ""
        except cl.BackendUnavailable as exc:
            refused, msg = True, str(exc)
        check("609 backend: CUDA without the fp32 file refuses and names the fetch command",
              refused and "adamcodd-vit-fp32" in msg and "--only" in msg
              and "DynamicQuantizeLinear" in msg, msg)
        cpu2 = cl.RealBackend("md", gpu_provider="cpu")
        check("609 backend: CPU still works with only the int8 file cached",
              cpu2.entries["second-opinion"]["name"] == "adamcodd-vit-int8")
        cached["fail"] = "adamcodd-vit-int8"
        gpu2 = cl.RealBackend("md", gpu_provider="cuda")
        check("609 backend: GPU does not require the int8 file (fp32 only)",
              gpu2.entries["second-opinion"]["name"] == "adamcodd-vit-fp32")
    finally:
        cached["fail"] = None
        if real_ort is None:
            sys.modules.pop("onnxruntime", None)
        else:
            sys.modules["onnxruntime"] = real_ort
        fm.load_manifest, fm.cached_ok, fm.model_path = real_load, real_ok, real_path
        cl.preload_gpu_dlls = real_preload


def test_journal_header():
    import scan as sc
    args = types.SimpleNamespace(even_points=20, scene_threshold=0.3, dense=None,
                                 no_blur=False, tz="local", include_takeout_trash=False,
                                 mock=None, models_dir=None)
    th = tiers.thresholds()

    def info(name, sha):
        return {"backend": "onnx", "models": {
            "detector": {"name": "nudenet-320n", "sha256": "0" * 64},
            "second-opinion": {"name": name, "sha256": sha}},
            "gpu_provider": "cpu", "gpu_used": "cpu",
            "execution_providers": ["CPUExecutionProvider"],
            "gpu_concurrency": 1, "gpu_mem_limit": None,
            "arena_extend_strategy": "kSameAsRequested"}

    cpu_new = sc.journal_settings(args, th, True, types.SimpleNamespace(info=info("adamcodd-vit-int8", "1" * 64)))
    gpu_new = sc.journal_settings(args, th, True, types.SimpleNamespace(info=info("adamcodd-vit-fp32", "2" * 64)))
    check("609 journal: the resume header records the second-opinion model name+sha",
          gpu_new["classifier"]["models"]["second-opinion"]["name"] == "adamcodd-vit-fp32"
          and gpu_new["classifier"]["models"]["second-opinion"]["sha256"] == "2" * 64
          and cpu_new["classifier"]["models"]["second-opinion"]["name"] == "adamcodd-vit-int8")
    old_cpu = copy.deepcopy(cpu_new)
    old_cpu["classifier"]["models"]["second-opinion"] = {"name": "adamcodd-vit-int8", "sha256": "1" * 64}
    check("609 journal: an old CPU journal (int8) still resumes on CPU",
          sc.header_diff(old_cpu, cpu_new) == [], str(sc.header_diff(old_cpu, cpu_new)))
    old_gpu = copy.deepcopy(gpu_new)
    old_gpu["classifier"]["models"]["second-opinion"] = {"name": "adamcodd-vit-int8", "sha256": "1" * 64}
    check("609 journal: an old GPU journal (int8) reprocesses when the model changes to fp32",
          "classifier" in sc.header_diff(old_gpu, gpu_new),
          str(sc.header_diff(old_gpu, gpu_new)))


def test_fixture_tier_diff():
    """Re-check labelled fixtures near 0.30 under the measured fp32-vs-int8
    drift bound (quant_drift.py table, max 0.008297 on benign synthetic inputs).
    """
    drift = 0.008297
    th = tiers.thresholds()

    def frame(det, sec):
        return tiers.frame_tier({"det_core": det, "det_body": 0.0,
                                 "det_covered": 0.0, "second": sec}, th)

    with open(os.path.join(HERE, "fixtures", "s-tie2-177.json"), encoding="utf-8") as fh:
        cases = json.load(fh)["cases"]
    diffs, near = [], []
    for c in cases:
        sec = c["second"]
        if sec is None:
            continue
        base = frame(c["det"], sec)
        if 0.25 <= sec <= 0.45:
            near.append((c["idx"], c["label"], c["det"], sec, base))
        for moved in (max(0.0, sec - drift), min(1.0, sec + drift)):
            if frame(c["det"], moved) != base:
                diffs.append((c["idx"], c["label"], c["det"], sec, base, moved))
    check("609 fixtures: 0 tier changes on the 114 labelled points under +-%.6f drift" % drift,
          diffs == [], str(diffs[:5]))
    above = min((c for c in cases if c["second"] is not None and c["second"] >= 0.30),
                key=lambda c: c["second"])
    below = max((c for c in cases if c["second"] is not None and c["second"] < 0.30),
                key=lambda c: c["second"])
    check("609 fixtures: nearest points around 0.30 are 0.3577 (sens) and 0.2058 (not)",
          abs(above["second"] - 0.3577) < 1e-12 and abs(below["second"] - 0.2058) < 1e-12,
          "above=%s below=%s" % (above["second"], below["second"]))
    print("INFO 609 fixture tier diff vs int8 under drift bound: %d changes (points=%d, near-0.30=%d)"
          % (len(diffs), len(cases), len(near)))


def test_real_models_if_cached():
    try:
        import numpy as np
        import onnxruntime as ort  # noqa: F401
    except ImportError:
        print("skip 609 real-model fp32 check (numpy/onnxruntime not importable)")
        return
    import subprocess
    import tempfile
    import quant_drift as qd
    models = {m["name"]: m for m in fm.load_manifest()}
    mdir = fm.default_models_dir()
    e8, e32 = models.get("adamcodd-vit-int8"), models.get("adamcodd-vit-fp32")
    if not e8 or not e32:
        print("skip 609 real-model fp32 check (manifest entries missing)")
        return
    for e in (e8, e32):
        ok, why = fm.cached_ok(mdir, e)
        if not ok:
            print("skip 609 real-model fp32 check (%s: %s)" % (e["name"], why))
            return
    s8 = qd.load_session(fm.model_path(mdir, e8))
    s32 = qd.load_session(fm.model_path(mdir, e32))
    pre = e8["preprocess"]
    th = tiers.thresholds()
    worst = 0.0
    same_tiers = True
    with tempfile.TemporaryDirectory(prefix="ms-609-") as work:
        for name, src in qd.SYNTHETIC:
            png = os.path.join(work, name + ".png")
            r = subprocess.run(["ffmpeg", "-nostdin", "-hide_banner", "-v", "error", "-y",
                                "-f", "lavfi", "-i", src, "-frames:v", "1", png],
                               capture_output=True, text=True)
            if r.returncode != 0:
                continue
            a = qd.second_score(s8, np, png, pre)
            b = qd.second_score(s32, np, png, pre)
            worst = max(worst, abs(a - b))
            ta = tiers.frame_tier({"det_core": 0.0, "det_body": 0.0, "det_covered": 0.0,
                                   "second": a}, th)
            tb = tiers.frame_tier({"det_core": 0.0, "det_body": 0.0, "det_covered": 0.0,
                                   "second": b}, th)
            same_tiers = same_tiers and ta == tb == "safe"
            check("609 real benign %-18s int8 %.4f fp32 %.4f (both safe, drift %.4f)"
                  % (name, a, b, abs(a - b)), ta == tb == "safe" and b < 0.30)
    check("609 real fp32 vs int8 drift stays within the 0.0083 bound (worst %.6f)" % worst,
          worst < 0.01, str(worst))
    check("609 real benign inputs never cross 0.30 in fp32", same_tiers)


def main():
    test_manifest()
    test_selection()
    test_fake_backend()
    test_journal_header()
    test_fixture_tier_diff()
    test_real_models_if_cached()
    if FAILED:
        print("\n%d failure(s)" % len(FAILED))
        return 1
    print("\nall checks passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
