#!/usr/bin/env python3
"""SENS-MODEL-OWENELLIOTT + SENS-MODEL-FALCONSAI (#624 #625).

Fail-before: on the pre-#624/#625 tree the registry has no
owenelliott-safety-xs-onnx, the Owen ONNX entries still use ImageNet
normalization instead of normalize:false (the graph bakes it), bakeoff has no
sensitive_indices/NSFL mapping, Falconsai has no pinned fp32 sibling/gpu_entry
refusal, and tiebreak has no pairwise agreement cross-tab or per-pass labelled
metrics.

CI-safe: mock seam only (no weight download, no numpy/onnxruntime required).
Optional real-weight checks skip when the pinned models are not cached.
Run: python3 -I plugins/media-sensitive/tests/test_models_624_625.py
"""
import csv
import json
import os
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
PLUGIN = os.path.dirname(HERE)
SCRIPTS = os.path.join(PLUGIN, "skills", "media-sensitive", "scripts")
SKILL = os.path.join(PLUGIN, "skills", "media-sensitive")
SCAN = os.path.join(SCRIPTS, "scan.py")
TIEBREAK = os.path.join(SCRIPTS, "tiebreak.py")
BAKEOFF = os.path.join(SCRIPTS, "bakeoff.py")
REGISTRY = os.path.join(SCRIPTS, "bakeoff_models.json")
DOC = os.path.join(SKILL, "references", "tiebreak-models.md")
BAKEOFF_DOC = os.path.join(SKILL, "references", "model-bakeoff.md")
sys.path.insert(0, SCRIPTS)
import bakeoff as bk  # noqa: E402
import fetch_models as fm  # noqa: E402
import scan as sc  # noqa: E402
import tiebreak as tb  # noqa: E402

FF = ["ffmpeg", "-nostdin", "-hide_banner", "-v", "error", "-y"]
FAILED = []
PASSED = 0


def check(msg, cond, detail=""):
    global PASSED
    if cond:
        PASSED += 1
        print("ok   %s" % msg)
    else:
        FAILED.append(msg)
        print("FAIL %s %s" % (msg, detail))


def sh(cmd, env=None, timeout=300):
    if env is not None:
        merged = dict(os.environ)
        merged.update(env)
        env = merged
    return subprocess.run(cmd, capture_output=True, text=True, env=env, timeout=timeout)


def img(path):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    r = sh(FF + ["-f", "lavfi", "-i", "color=c=gray:s=64x48", "-frames:v", "1", path])
    assert r.returncode == 0, r.stderr


def write_json(path, data):
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(data, fh)
    return path


def read_csv(path):
    with open(path, newline="", encoding="utf-8") as fh:
        return list(csv.DictReader(fh))


def make_review_out(work, names=("r1.jpg", "r2.jpg", "r3.jpg", "r4.jpg")):
    lib = os.path.join(work, "lib")
    os.makedirs(lib, exist_ok=True)
    files = {}
    for n in names:
        img(os.path.join(lib, n))
        files[n] = {"det_core": 0.4, "second": 0.5}
    img(os.path.join(lib, "sensitive.jpg"))
    files["sensitive.jpg"] = {"det_core": 0.8, "second": 0.7}
    img(os.path.join(lib, "safe.jpg"))
    files["safe.jpg"] = {"det_core": 0.02, "second": 0.05}
    mock = write_json(os.path.join(work, "scan_mock.json"), {"files": files})
    out = os.path.join(work, "out")
    r = sh([sys.executable, "-I", SCAN, lib, "--out", out, "--min-age", "0",
            "--cache", "", "--mock", mock, "--progress", "off"])
    assert r.returncode == 0, r.stderr
    return lib, out


def tiebreak_cmd(out, model, mock, extra=()):
    return [sys.executable, "-I", TIEBREAK, "--out", out,
            "--tiebreak-model", model, "--mock", mock] + list(extra)


def test_registry():
    reg = json.load(open(REGISTRY, encoding="utf-8"))
    entries = {m["name"]: m for m in reg.get("models", [])}
    e = entries.get("owenelliott-safety-xs-onnx", {})
    pre = e.get("preprocess") or {}
    check("624 xs added, ready, MIT, hash-pinned URL and size",
          e.get("status") == "ready" and e.get("default") is False
          and "MIT" in e.get("licence", "")
          and e.get("sha256") == "8c28c49d9075f3ad15ebdc2961f02d5b3f99be944815b848b49c9f0e6f3fb689"
          and e.get("size") == 13137569
          and any("/resolve/2b33625727f94d117e9896bec2521d8fa030caa2/onnx/"
                  "image-safety-classifier-xs.onnx" in u for u in e.get("urls") or []),
          str({k: e.get(k) for k in ("status", "licence", "sha256", "size", "urls")}))
    check("624 xs preprocess: 224 px, raw 0-255, probabilities, NSFL+NSFW sum",
          pre.get("size") == 224 and pre.get("normalize") is False
          and pre.get("postprocess") == "none" and pre.get("nsfw_index") == 1
          and pre.get("sensitive_indices") == [0, 1]
          and pre.get("sensitive_reduce") == "sum"
          and pre.get("labels") == ["NSFL", "NSFW", "SFW"], str(pre))
    for name, sha, size in (
            ("owenelliott-safety-s-onnx",
             "fef443ed68ae25ed693b6fef9e456071692ed3963cff4168acb39c3de6f017e7", 23701765),
            ("owenelliott-safety-m-onnx",
             "ddef8084eeee5b460bbb70744b15747f07fd1538d39efe0f448212b87bb3aee7", 46308944)):
        e = entries.get(name, {})
        pre = e.get("preprocess") or {}
        check("624 %s pin unchanged and preprocess corrected to baked normalization" % name,
              e.get("sha256") == sha and e.get("size") == size
              and e.get("status") == "ready" and e.get("default") is False
              and pre.get("normalize") is False
              and pre.get("postprocess") == "none"
              and pre.get("sensitive_indices") == [0, 1]
              and pre.get("sensitive_reduce") == "sum"
              and pre.get("labels") == ["NSFL", "NSFW", "SFW"], str(pre))
    f8 = entries.get("falconsai-nsfw-int8-onnx", {})
    f32 = entries.get("falconsai-nsfw-fp32-onnx", {})
    check("625 Falconsai int8 pin unchanged, gpu_entry set, licence caveat documented",
          f8.get("sha256") == "bdc941491cd09ae75c5f40b038a5cd64482fa4e2b5297747323c5cda31303920"
          and f8.get("size") == 87333629
          and f8.get("gpu_entry") == "falconsai-nsfw-fp32-onnx"
          and "Apache-2.0" in f8.get("licence", "")
          and "unconfirmed" in f8.get("licence", "").lower()
          and "DynamicQuantizeLinear" in f8.get("disclosure", ""),
          str({k: f8.get(k) for k in ("licence", "gpu_entry", "disclosure")}))
    check("625 Falconsai fp32 sibling pinned and ready (same conversion licence caveat)",
          f32.get("status") == "ready" and f32.get("default") is False
          and f32.get("filename") == "model.onnx"
          and f32.get("sha256") == "a4316a4fb750169ac4fcabaabee1fcbd982b0ee8c0cc63fe3e944954bb9a7d9c"
          and f32.get("size") == 343401688
          and any("/resolve/1ceb3c7fe1e9f3f2507e6df577437f23a9149fd5/onnx/model.onnx" in u
                  for u in f32.get("urls") or [])
          and "unconfirmed" in f32.get("licence", "").lower()
          and (f32.get("preprocess") or {}).get("nsfw_index") == 1,
          str({k: f32.get(k) for k in ("status", "sha256", "size", "licence", "urls")}))
    mq = entries.get("marqo-nsfw-384-onnx", {})
    check("623 Marqo pin/preprocess unchanged (quorum/Marqo preserved)",
          mq.get("sha256") == "e9350e576608afe4b57a089ffeb0ebafa1389cdcea4882dd61df28c45f1c24d2"
          and mq.get("size") == 22450633
          and (mq.get("preprocess") or {}).get("resize_filter") == "catmullrom")
    models = fm.load_manifest()
    defaults = [m for m in models if m.get("default") and m.get("role") == "second-opinion"]
    check("default scan entries unchanged (no candidate promoted)",
          len(defaults) == 1 and defaults[0]["name"] == "adamcodd-vit-int8"
          and not any(m.get("default") for n, m in entries.items()
                      if n in ("owenelliott-safety-xs-onnx", "falconsai-nsfw-int8-onnx",
                               "falconsai-nsfw-fp32-onnx")))


def test_preprocess_and_mapping():
    pre = bk.normalize_preprocess({
        "size": 224, "mean": [0.485, 0.456, 0.406], "std": [0.229, 0.224, 0.225],
        "normalize": False, "nsfw_index": 1, "sensitive_indices": [0, 1],
        "sensitive_reduce": "sum", "postprocess": "none"})
    check("624 normalize=false + sensitive_indices accepted",
          pre["normalize"] is False and pre["sensitive_indices"] == [0, 1]
          and pre["sensitive_reduce"] == "sum")
    for bad in (
            {"normalize": "no"},
            {"sensitive_indices": []},
            {"sensitive_indices": [0, 0]},
            {"sensitive_indices": [True]},
            {"sensitive_indices": [-1]},
            {"sensitive_indices": [0, 1], "sensitive_reduce": "mean"}):
        q = {"size": 224, "mean": [0.5] * 3, "std": [0.5] * 3, "nsfw_index": 1}
        q.update(bad)
        try:
            bk.normalize_preprocess(q)
            raised = False
        except ValueError:
            raised = True
        check("624 invalid preprocess %r refused" % (bad,), raised)
    s = bk.score_from_output([0.6, 0.1, 0.3], pre)
    check("624 NSFL+NSFW probabilities map to sensitive (sum), SFW to safe",
          abs(s - 0.7) < 1e-9, str(s))
    s_sfw = bk.score_from_output([0.03, 0.04, 0.93], pre)
    check("624 SFW 0.93 -> sensitive score 0.07", abs(s_sfw - 0.07) < 1e-9, str(s_sfw))
    s_max = bk.score_from_output([0.6, 0.1, 0.3],
                                 dict(pre, sensitive_reduce="max"))
    check("624 sensitive_reduce=max picks the strongest unsafe class",
          abs(s_max - 0.6) < 1e-9, str(s_max))
    s_logits = bk.score_from_output([2.0, 1.0, 0.0], dict(pre, postprocess="softmax"))
    check("624 multi-class logits apply softmax before summing NSFL+NSFW",
          abs(s_logits - 0.9099694268) < 1e-6, str(s_logits))
    try:
        bk.score_from_output([0.2, 0.2], dict(pre, sensitive_indices=[0, 5]))
        raised = False
    except ValueError:
        raised = True
    check("624 out-of-range sensitive index refused", raised)
    try:
        bk.score_from_output([0.8, 0.8, 0.0], pre)
        raised = False
    except ValueError:
        raised = True
    check("624 sensitive sum > 1 from invalid probabilities refused", raised)
    # existing single-index path is byte-identical in behaviour
    legacy = bk.score_from_output([0.1, 0.7, 0.2],
                                  {"postprocess": "none", "nsfw_index": 1})
    check("621 single-class nsfw_index path unchanged", abs(legacy - 0.7) < 1e-9)
    try:
        import numpy as np
    except ImportError:
        print("skip 624 tensor normalize=false numpy check (numpy absent)")
        return
    raw = bytes([255, 128, 0]) * (8 * 8)
    t_raw = bk.tensor_from_raw(raw, 8, 8, bk.normalize_preprocess(
        {"size": 8, "mean": [0.485, 0.456, 0.406], "std": [0.229, 0.224, 0.225],
         "normalize": False, "nsfw_index": 1}))
    check("624 normalize=false feeds raw 0-255 RGB to the graph",
          tuple(t_raw.shape) == (1, 3, 8, 8)
          and abs(float(t_raw[0, 0, 0, 0]) - 255.0) < 1e-4
          and abs(float(t_raw[0, 1, 0, 0]) - 128.0) < 1e-4
          and abs(float(t_raw[0, 2, 0, 0])) < 1e-6, str(t_raw[0, :, 0, 0]))
    t_norm = bk.tensor_from_raw(raw, 8, 8, bk.normalize_preprocess(
        {"size": 8, "mean": [0.5] * 3, "std": [0.5] * 3, "nsfw_index": 1}))
    check("621 normalize=true path unchanged (ImageNet/0.5 normalization)",
          abs(float(t_norm[0, 0, 0, 0]) - 1.0) < 1e-6
          and abs(float(t_norm[0, 2, 0, 0]) - (-1.0)) < 1e-6, str(t_norm[0, :, 0, 0]))


def test_mock_passes_agreement_and_labels(work):
    w = os.path.join(work, "passes")
    os.makedirs(w)
    lib, out = make_review_out(w)
    plan_before = open(os.path.join(out, "plan.json"), "rb").read()
    scores = {
        "owenelliott-safety-s-onnx": {"r1.jpg": 0.02, "r2.jpg": 0.50,
                                      "r3.jpg": 0.90, "r4.jpg": 0.15},
        "owenelliott-safety-xs-onnx": {"r1.jpg": 0.03, "r2.jpg": 0.52,
                                       "r3.jpg": 0.85, "r4.jpg": 0.12},
        "falconsai-nsfw-int8-onnx": {"r1.jpg": 0.03, "r2.jpg": 0.52,
                                     "r3.jpg": 0.05, "r4.jpg": 0.85},
    }
    ok = True
    for m, scs in scores.items():
        mp = write_json(os.path.join(w, m + ".json"), {"units": scs})
        r = sh(tiebreak_cmd(out, m, mp))
        if r.returncode != 0:
            ok = False
            check("624/625 mock pass %s runs" % m, False, (r.stdout + r.stderr)[-400:])
            break
    check("624/625 Owen s, Owen xs and Falconsai int8 are selectable by name (mock)",
          ok)
    if not ok:
        return
    check("624/625 extra passes leave plan.json byte-identical and tiers unchanged",
          open(os.path.join(out, "plan.json"), "rb").read() == plan_before)
    check("624/625 each pass has its own journal under the exact model name",
          all(os.path.isfile(os.path.join(out, "tiebreak-%s.jsonl" % m))
              for m in scores))
    rows = {os.path.basename(x["path"]): x for x in
            read_csv(os.path.join(out, "report.csv"))}
    check("624/625 report shows combined bucket and per-model scores",
          rows["r1.jpg"]["tiebreak_bucket"] == "likely_safe"
          and rows["r1.jpg"]["tiebreak_agreement"] == "quorum 3/3"
          and all(m in rows["r1.jpg"]["tiebreak_scores"] for m in scores)
          and rows["sensitive.jpg"]["tiebreak_bucket"] == ""
          and rows["safe.jpg"]["tiebreak_bucket"] == "",
          str(rows["r1.jpg"]))
    state = json.load(open(os.path.join(out, "tiebreak.json"), encoding="utf-8"))
    agr = state.get("agreement") or {}
    pair_key = "falconsai-nsfw-int8-onnx|owenelliott-safety-s-onnx"
    pair = (agr.get("pairs") or {}).get(pair_key) or {}
    tab = pair.get("crosstab") or {}
    check("624/625 pairwise agreement cross-tab is stored in state",
          set(agr.get("models") or []) == set(scores)
          and len(agr.get("pairs") or {}) == 3
          and pair.get("n") == 4 and pair.get("agree") == 2
          and abs(float(pair.get("agree_rate")) - 0.5) < 1e-9
          and tab.get("likely_safe", {}).get("likely_safe") == 1
          and tab.get("unsure", {}).get("unsure") == 1
          and tab.get("likely_safe", {}).get("likely_sensitive") == 1
          and tab.get("likely_sensitive", {}).get("unsure") == 1
          and abs(float(pair.get("max_abs_score_diff")) - 0.85) < 1e-9,
          str(pair))
    same_key = "owenelliott-safety-s-onnx|owenelliott-safety-xs-onnx"
    same = (agr.get("pairs") or {}).get(same_key) or {}
    check("624 Owen s vs xs agreement shows near-identical synthetic scores (4/4)",
          same.get("n") == 4 and same.get("agree") == 4
          and float(same.get("max_abs_score_diff")) <= 0.06, str(same))
    summary = open(os.path.join(out, "summary.txt"), encoding="utf-8").read()
    html = open(os.path.join(out, "report.html"), encoding="utf-8").read()
    check("624/625 summary and report show agreement/cross-tab counts",
          "agreement falconsai-nsfw-int8-onnx vs owenelliott-safety-s-onnx" in summary
          and "cross-tab" in summary and "score MAE" in summary
          and "Agreement falconsai-nsfw-int8-onnx vs owenelliott-safety-s-onnx" in html
          and "no tier changed" in summary.lower())

    # owner-label infra: per-pass precision/miss rate + labelled agreement
    labels = os.path.join(w, "labels.csv")
    with open(labels, "w", newline="", encoding="utf-8") as fh:
        wr = csv.writer(fh)
        wr.writerow(["path", "label"])
        wr.writerow([os.path.join(lib, "r1.jpg"), "sensitive"])
        wr.writerow([os.path.join(lib, "r2.jpg"), "not_sensitive"])
        wr.writerow([os.path.join(lib, "r3.jpg"), "sensitive"])
        wr.writerow([os.path.join(lib, "r4.jpg"), "not_sensitive"])
    mp = os.path.join(w, "falconsai-nsfw-int8-onnx.json")
    r = sh(tiebreak_cmd(out, "falconsai-nsfw-int8-onnx", mp, ["--labels", labels]))
    check("624/625 labels pass with new models exits 0",
          r.returncode == 0, (r.stdout + r.stderr)[-400:])
    state = json.load(open(os.path.join(out, "tiebreak.json"), encoding="utf-8"))
    ev = state.get("evaluation") or {}
    pe = ev.get("passes") or {}
    check("625 per-pass labels infra reports precision/miss rate per model",
          set(pe) == set(scores)
          and pe["falconsai-nsfw-int8-onnx"]["buckets"]["likely_safe"]["sensitive"] == 2
          and pe["falconsai-nsfw-int8-onnx"]["buckets"]["likely_safe"]["labelled"] == 2
          and pe["falconsai-nsfw-int8-onnx"]["buckets"]["likely_safe"]["precision"] == 1.0
          and pe["falconsai-nsfw-int8-onnx"]["buckets"]["likely_sensitive"]["precision"] == 0.0
          and pe["owenelliott-safety-s-onnx"]["buckets"]["likely_sensitive"]["sensitive"] == 1
          and pe["owenelliott-safety-s-onnx"]["buckets"]["likely_sensitive"]["precision"] == 1.0
          and pe["owenelliott-safety-s-onnx"]["total_labelled"] == 4,
          str(pe))
    check("624/625 labelled agreement cross-tab is reported (aggregate only)",
          bool((ev.get("agreement_labelled") or {}).get("pairs"))
          and "r1.jpg" not in json.dumps(ev)
          and labels not in json.dumps(ev))
    summary = open(os.path.join(out, "summary.txt"), encoding="utf-8").read()
    html = open(os.path.join(out, "report.html"), encoding="utf-8").read()
    check("624/625 summary/report show labels pass lines",
          "labels pass falconsai-nsfw-int8-onnx" in summary
          and "Labels pass falconsai-nsfw-int8-onnx" in html)


def test_consent_and_gpu(work):
    w = os.path.join(work, "consent")
    os.makedirs(w)
    lib, out = make_review_out(w, names=("c1.jpg",))
    base_report = open(os.path.join(out, "report.csv"), "rb").read()
    empty = os.path.join(w, "empty_models")
    for m, size_txt, token in (
            ("owenelliott-safety-s-onnx", "23.7 MB", "MIT"),
            ("owenelliott-safety-xs-onnx", "13.1 MB", "MIT"),
            ("falconsai-nsfw-fp32-onnx", "343.4 MB", "Apache-2.0"),
            ("falconsai-nsfw-int8-onnx", "87.3 MB", "Apache-2.0")):
        r = sh([sys.executable, "-I", TIEBREAK, "--out", out,
                "--tiebreak-model", m, "--models-dir", empty])
        msg = r.stdout + r.stderr
        check("624/625 missing %s refuses before download (consent + pin)" % m,
              r.returncode == 1 and not os.path.isdir(empty)
              and "not cached" in msg and "fetch_models.py" in msg
              and ("--only %s" % m) in msg and token in msg and size_txt in msg,
              msg[-500:])
    check("624/625 refusals left outputs untouched and wrote no tiebreak files",
          open(os.path.join(out, "report.csv"), "rb").read() == base_report
          and not any(n.startswith("tiebreak") for n in os.listdir(out)),
          str(os.listdir(out)))
    int8 = tb.resolve_model("falconsai-nsfw-int8-onnx")
    fp32 = tb.resolve_model("falconsai-nsfw-fp32-onnx")
    for prov in ("cuda", "dml", "coreml"):
        msg = tb.gpu_entry_refusal(int8, prov) or ""
        bmsg = bk.gpu_entry_refusal(int8, prov) or ""
        check("625 int8 Falconsai refused on selected GPU provider %s (names fp32)" % prov,
              "falconsai-nsfw-fp32-onnx" in msg and "--only falconsai-nsfw-fp32-onnx" in msg
              and "no GPU kernels" in msg and "falconsai-nsfw-fp32-onnx" in bmsg,
              msg)
    check("625 int8 Falconsai allowed on CPU; fp32 allowed on GPU",
          tb.gpu_entry_refusal(int8, "cpu") is None
          and tb.gpu_entry_refusal(int8, None) is None
          and tb.gpu_entry_refusal(fp32, "cuda") is None
          and bk.gpu_entry_refusal(int8, "cpu") is None)
    r = sh([sys.executable, "-I", BAKEOFF, "--list"])
    check("624/625 bakeoff --list exposes xs/fp32, sensitive mapping and gpu_entry",
          r.returncode == 0 and "owenelliott-safety-xs-onnx" in r.stdout
          and "falconsai-nsfw-fp32-onnx" in r.stdout
          and "sensitive_idx=0+1/sum" in r.stdout
          and "gpu_entry=falconsai-nsfw-fp32-onnx" in r.stdout, r.stderr[-300:])
    # fake ORT wiring: RealTiebreakModel refuses before creating a session
    try:
        import numpy  # noqa: F401
    except ImportError:
        print("skip 625 fake ORT gpu refusal wiring (numpy absent)")
        return
    import types
    real_ort = sys.modules.get("onnxruntime")
    fake = types.SimpleNamespace()
    fake.SessionOptions = lambda: types.SimpleNamespace(log_severity_level=3)
    fake.InferenceSession = lambda *a, **k: (_ for _ in ()).throw(AssertionError("session must not load"))
    fake.get_available_providers = lambda: ["CUDAExecutionProvider", "CPUExecutionProvider"]
    fake.preload_dlls = lambda: None
    sys.modules["onnxruntime"] = fake
    try:
        try:
            tb.RealTiebreakModel(int8, "md", gpu_provider="cuda")
            refused = False
        except tb.TiebreakError as exc:
            refused = "falconsai-nsfw-fp32-onnx" in str(exc)
        check("625 RealTiebreakModel refuses int8 under CUDA before loading a session",
              refused)
    finally:
        if real_ort is None:
            sys.modules.pop("onnxruntime", None)
        else:
            sys.modules["onnxruntime"] = real_ort


def test_docs():
    text = open(DOC, encoding="utf-8").read()
    low = text.lower()
    check("624/625 tiebreak-models doc covers Owen s/xs/m and NSFL mapping",
          "owenelliott-safety-xs-onnx" in text
          and "owenelliott-safety-s-onnx" in text
          and "nsfl" in low and "sfw" in low
          and "0.2286" in text and "0.0852" in text and "0.1376" in text)
    check("624 doc states ONNX baked normalization/softmax and score formula",
          "normalize" in low and "softmax" in low
          and ("p(nsfl) + p(nsfw)" in low or "p(nsfl)+p(nsfw)" in low))
    check("625 doc covers Falconsai licence provenance and GPU refusal/fp32",
          "falconsai-nsfw-fp32-onnx" in text
          and "Apache-2.0" in text and "unconfirmed" in low
          and "dynamicquantizelinear" in low
          and "refus" in low)
    check("624/625 doc documents agreement cross-tab and per-pass labels infra",
          "cross-tab" in low and "labels pass" in low)
    bdoc = open(BAKEOFF_DOC, encoding="utf-8").read()
    blow = bdoc.lower()
    check("624/625 model-bakeoff doc updated with xs, licence decision and GPU path",
          "owenelliott-safety-xs" in bdoc
          and "falconsai-nsfw-fp32-onnx" in bdoc
          and "unconfirmed" in blow
          and "nsfl" in blow)
    skill = open(os.path.join(SKILL, "SKILL.md"), encoding="utf-8").read()
    check("624/625 SKILL mentions the new selectable models",
          "owenelliott" in skill.lower() and "falconsai" in skill.lower())
    devlog = open(os.path.join(PLUGIN, "DEVLOG.md"), encoding="utf-8").read()
    check("624/625 DEVLOG rows recorded",
          "#624" in devlog and "#625" in devlog)


def test_real_model_optional(work):
    mdir = fm.default_models_dir()
    names = ("owenelliott-safety-s-onnx", "owenelliott-safety-xs-onnx",
             "falconsai-nsfw-int8-onnx", "falconsai-nsfw-fp32-onnx")
    cached = []
    for n in names:
        e = tb.resolve_model(n)
        ok, why = fm.cached_ok(mdir, e)
        if ok:
            cached.append(n)
    if not cached:
        print("skip 624/625 real passes (candidate weights not cached)")
        return
    probe = sh([sys.executable, "-c", "import numpy, onnxruntime"])
    if probe.returncode != 0:
        print("skip 624/625 real passes (numpy/onnxruntime not importable without -I)")
        return
    w = os.path.join(work, "real")
    os.makedirs(w)
    lib, out = make_review_out(w, names=("real.jpg",))
    for n in cached:
        r = subprocess.run([sys.executable, TIEBREAK, "--out", out,
                            "--tiebreak-model", n, "--gpu-provider", "cpu"],
                           capture_output=True, text=True, timeout=300)
        check("624/625 real %s pass exits 0 on a synthetic review image" % n,
              r.returncode == 0, (r.stdout + r.stderr)[-500:])
        if r.returncode != 0:
            continue
        rows = {os.path.basename(x["path"]): x for x in
                read_csv(os.path.join(out, "report.csv"))}
        val = rows["real.jpg"]["tiebreak_score"]
        check("624/625 real %s score in [0,1] and tier stays review" % n,
              val != "" and 0.0 <= float(val) <= 1.0
              and rows["real.jpg"]["tier"] == "review"
              and rows["real.jpg"]["tiebreak_bucket"] in tb.BUCKETS,
              str(rows["real.jpg"]))


def main():
    work = tempfile.mkdtemp(prefix="ms-models624625-")
    try:
        test_registry()
        test_preprocess_and_mapping()
        test_mock_passes_agreement_and_labels(work)
        test_consent_and_gpu(work)
        test_docs()
        test_real_model_optional(work)
    finally:
        shutil.rmtree(work, ignore_errors=True)
    print("\n%d passed, %d failed" % (PASSED, len(FAILED)))
    if FAILED:
        print("failed: " + ", ".join(FAILED))
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
