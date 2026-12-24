#!/usr/bin/env python3
"""SENS-BAKEOFF (#612): experimental second-opinion model bakeoff runner + registry.

Fail-before: on the pre-#612 tree `scripts/bakeoff.py` and
`scripts/bakeoff_models.json` do not exist (no parametrised ONNX runner, no
licence/hash registry for the candidate second-opinion models).

Fixtures are synthetic (ffmpeg test sources).  Label-dependent columns
(review rate at equal recall) are deliberately pending until the owner labels
a sample with the #611 harness: no quality metric is fabricated here.

Run: python3 -I plugins/media-sensitive/tests/test_bakeoff_612.py
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
PLUGIN = os.path.dirname(HERE)
SCRIPTS = os.path.join(PLUGIN, "skills", "media-sensitive", "scripts")
BAKEOFF = os.path.join(SCRIPTS, "bakeoff.py")
REGISTRY = os.path.join(SCRIPTS, "bakeoff_models.json")
DOC = os.path.join(PLUGIN, "skills", "media-sensitive", "references", "model-bakeoff.md")
sys.path.insert(0, SCRIPTS)
import fetch_models as fm  # noqa: E402

try:
    import bakeoff as bk  # noqa: E402
    BK_ERR = None
except Exception as exc:  # noqa: BLE001
    bk = None
    BK_ERR = repr(exc)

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


def sh(cmd):
    return subprocess.run(cmd, capture_output=True, text=True)


def load_registry():
    with open(REGISTRY, encoding="utf-8") as fh:
        return json.load(fh)


def test_registry():
    check("612 bakeoff registry exists (fail-before: missing)", os.path.isfile(REGISTRY))
    check("612 bakeoff runner exists (fail-before: missing)", os.path.isfile(BAKEOFF))
    if not os.path.isfile(REGISTRY):
        return
    reg = load_registry()
    entries = {m["name"]: m for m in reg.get("models", [])}
    ready = {"marqo-nsfw-384-onnx", "owenelliott-safety-s-onnx", "falconsai-nsfw-int8-onnx"}
    check("612 registry carries the three downloadable ONNX candidates",
          ready <= set(entries), str(sorted(entries)))
    for name in sorted(ready):
        e = entries.get(name, {})
        urls = e.get("urls") or []
        check("612 %s is hash-pinned, sized, licensed and not default" % name,
              bool(e.get("sha256")) and len(e.get("sha256", "")) == 64
              and isinstance(e.get("size"), int) and e["size"] > 0
              and e.get("default") is False
              and e.get("status") == "ready"
              and bool(urls) and all("/resolve/" in u for u in urls)
              and all("/resolve/main/" not in u for u in urls)
              and bool(e.get("licence")),
              str({k: e.get(k) for k in ("sha256", "size", "default", "status", "urls")}))
        pre = e.get("preprocess") or {}
        check("612 %s carries a runnable preprocess spec" % name,
              isinstance(pre.get("size"), int) and pre["size"] >= 32
              and len(pre.get("mean", [])) == 3 and len(pre.get("std", [])) == 3
              and isinstance(pre.get("nsfw_index"), int)
              and pre.get("postprocess") in ("softmax", "none", "auto"),
              str(pre))
    # Expected pinned hashes from the HF LFS metadata (verified downloads).
    check("612 Marqo ONNX pin is the third-party conversion hash",
          entries.get("marqo-nsfw-384-onnx", {}).get("sha256")
          == "e9350e576608afe4b57a089ffeb0ebafa1389cdcea4882dd61df28c45f1c24d2"
          and entries.get("marqo-nsfw-384-onnx", {}).get("size") == 22450633)
    check("612 OwenElliott-s ONNX pin matches the MIT model card repo",
          entries.get("owenelliott-safety-s-onnx", {}).get("sha256")
          == "fef443ed68ae25ed693b6fef9e456071692ed3963cff4168acb39c3de6f017e7"
          and entries.get("owenelliott-safety-s-onnx", {}).get("size") == 23701765)
    check("612 Falconsai int8 ONNX pin matches the community conversion",
          entries.get("falconsai-nsfw-int8-onnx", {}).get("sha256")
          == "bdc941491cd09ae75c5f40b038a5cd64482fa4e2b5297747323c5cda31303920"
          and entries.get("falconsai-nsfw-int8-onnx", {}).get("size") == 87333629)
    fp = entries.get("freepik-nsfw-detector", {})
    check("612 Freepik is recorded as an export-only ONNX candidate (#626)",
          fp.get("status") == "ready" and fp.get("default") is False
          and "MIT" in fp.get("licence", "")
          and isinstance(fp.get("export"), dict) and not fp.get("urls")
          and isinstance(fp.get("sha256"), str) and len(fp.get("sha256", "")) == 64)
    nn = entries.get("nudenet-640m-borderline", {})
    check("612 NudeNet 640m is borderline-only, AGPL-3.0 and not downloadable",
          nn.get("status") == "planned" and "AGPL-3.0" in nn.get("licence", "")
          and "borderline" in (nn.get("disclosure", "") + nn.get("notes", "")).lower()
          and not nn.get("sha256") and not nn.get("urls"))
    vlm = entries.get("optional-vlm-rerank", {})
    check("612 optional local VLM is review-only, never auto-clear, planned",
          vlm.get("status") == "planned"
          and "never auto-clear" in (vlm.get("disclosure", "") + vlm.get("notes", "")).lower()
          and "review" in (vlm.get("disclosure", "") + vlm.get("notes", "")).lower())
    # The default scan manifest and default second opinion are untouched.
    models = fm.load_manifest()
    defaults = [m for m in models if m.get("default") and m.get("role") == "second-opinion"]
    check("612 scan defaults still use the single pinned AdamCodd int8 second opinion",
          len(defaults) == 1 and defaults[0]["name"] == "adamcodd-vit-int8"
          and not any(m["name"] in ready for m in models),
          str([m["name"] for m in defaults]))


def test_cli_refusals(work):
    check("612 bakeoff module imports (fail-before: missing)", bk is not None, BK_ERR)
    if not os.path.isfile(BAKEOFF):
        return
    r = sh([sys.executable, "-I", BAKEOFF, "--list"])
    check("612 bakeoff.py --list exits 0 without numpy/onnxruntime",
          r.returncode == 0 and "marqo-nsfw-384-onnx" in r.stdout
          and "nudenet-640m-borderline" in r.stdout, r.stderr[-300:])
    dummy = os.path.join(work, "dummy.onnx")
    with open(dummy, "wb") as fh:
        fh.write(b"not an onnx model")
    pre = '{"size":8,"mean":[0.5,0.5,0.5],"std":[0.5,0.5,0.5],"nsfw_index":1,"postprocess":"softmax"}'
    r = sh([sys.executable, "-I", BAKEOFF, "--onnx", dummy, "--pin", "0" * 64,
            "--preprocess", pre, "--fixtures", "1"])
    check("612 --onnx with mismatched pin exits 1 before loading onnxruntime",
          r.returncode == 1 and "SHA-256" in (r.stdout + r.stderr),
          (r.stdout + r.stderr)[-300:])
    r = sh([sys.executable, "-I", BAKEOFF, "--onnx", dummy, "--preprocess", pre])
    check("612 --onnx without a pin is refused (exit 1)",
          r.returncode == 1 and "pin" in (r.stdout + r.stderr).lower(),
          (r.stdout + r.stderr)[-300:])
    r = sh([sys.executable, "-I", BAKEOFF, "--model", "does-not-exist"])
    check("612 unknown --model is refused (exit 1)",
          r.returncode == 1 and "unknown" in (r.stdout + r.stderr).lower(),
          (r.stdout + r.stderr)[-300:])
    r = sh([sys.executable, "-I", BAKEOFF, "--bogus-flag"])
    check("612 unknown flag exits 2", r.returncode == 2, r.stderr[-200:])
    r = sh([sys.executable, "-I", os.path.join(SCRIPTS, "fetch_models.py"),
            "--manifest", REGISTRY, "--only", "freepik-nsfw-detector", "--yes", "--offline"])
    check("612 fetch_models refuses the export-only Freepik entry (exit 1)",
          r.returncode == 1, (r.stdout + r.stderr)[-300:])
    r = sh([sys.executable, "-I", os.path.join(SCRIPTS, "fetch_models.py"),
            "--manifest", REGISTRY, "--list"])
    check("612 fetch_models --manifest bakeoff_models.json --list works offline",
          r.returncode == 0 and "marqo-nsfw-384-onnx" in r.stdout, r.stderr[-300:])


def test_pure_helpers():
    check("612 bakeoff pure helpers exist", bk is not None
          and hasattr(bk, "score_from_output") and hasattr(bk, "summarize_ms"))
    if bk is None:
        return
    pre1 = {"postprocess": "softmax", "nsfw_index": 1}
    s1 = bk.score_from_output([2.0, 0.0], pre1)
    check("612 softmax logits -> probability at nsfw_index",
          abs(s1 - (1.0 / (1.0 + 2.718281828459045 ** 2))) < 1e-6, str(s1))
    pre0 = {"postprocess": "softmax", "nsfw_index": 0}
    s0 = bk.score_from_output([2.0, 0.0], pre0)
    check("612 nsfw_index 0 selects the first class (Marqo NSFW first)",
          abs(s0 - (1.0 / (1.0 + 2.718281828459045 ** -2))) < 1e-6, str(s0))
    s3 = bk.score_from_output([0.1, 0.7, 0.2], {"postprocess": "none", "nsfw_index": 1})
    check("612 pre-softmax probabilities are used as-is with postprocess none",
          abs(s3 - 0.7) < 1e-9, str(s3))
    sa = bk.score_from_output([0.1, 0.7, 0.2], {"postprocess": "auto", "nsfw_index": 1})
    check("612 auto detects probability outputs", abs(sa - 0.7) < 1e-9, str(sa))
    sb = bk.score_from_output([1.0, 1.0, 1.0], {"postprocess": "auto", "nsfw_index": 1})
    check("612 auto softmaxes raw logits", abs(sb - 1 / 3) < 1e-9, str(sb))
    try:
        bk.score_from_output([0.1, 0.9], {"postprocess": "softmax", "nsfw_index": 5})
        raised = False
    except ValueError:
        raised = True
    check("612 out-of-range nsfw_index is refused", raised)
    ms = bk.summarize_ms([1.0, 2.0, 3.0, 4.0])
    check("612 summarize_ms reports median/mean/min/max",
          ms.get("median") == 2.5 and ms.get("mean") == 2.5
          and ms.get("min") == 1.0 and ms.get("max") == 4.0, str(ms))


def test_real_model_optional():
    """Measure a cached candidate when onnxruntime + weights exist here.

    CI has no weights/onnxruntime: the check skips cleanly.  No label-dependent
    quality metric is asserted - only size/hash/latency/scores sanity.
    """
    if not os.path.isfile(BAKEOFF) or not os.path.isfile(REGISTRY):
        return
    reg = load_registry()
    e = {m["name"]: m for m in reg.get("models", [])}.get("marqo-nsfw-384-onnx")
    if not e:
        return
    mdir = fm.default_models_dir()
    ok, why = fm.cached_ok(mdir, e)
    if not ok:
        print("skip 612 real-model bakeoff (%s not cached: %s)" % (e["name"], why))
        return
    # Spawn without -I: on this host onnxruntime/numpy live in the user site
    # (CI either has them in the interpreter or skips above).
    r = subprocess.run([sys.executable, BAKEOFF, "--model", e["name"],
                        "--fixtures", "2", "--repeat", "1", "--json"],
                       capture_output=True, text=True)
    check("612 real bakeoff run exits 0 on synthetic fixtures",
          r.returncode == 0, (r.stdout + r.stderr)[-500:])
    if r.returncode != 0:
        return
    try:
        rep = json.loads(r.stdout)
    except Exception as exc:  # noqa: BLE001
        check("612 real bakeoff prints JSON", False, repr(exc))
        return
    check("612 real bakeoff reports pinned size/hash and positive CPU latency",
          rep.get("size_bytes") == e["size"] and rep.get("sha256") == e["sha256"]
          and rep.get("provider_used") == "cpu"
          and rep.get("infer_ms", {}).get("median", 0) > 0
          and rep.get("fixtures") == 2,
          str({k: rep.get(k) for k in ("size_bytes", "sha256", "provider_used",
                                       "infer_ms", "fixtures")}))
    scores = rep.get("scores") or {}
    check("612 real bakeoff scores stay in [0,1] (sanity only, no quality claim)",
          len(scores) == 2 and all(0.0 <= v <= 1.0 for v in scores.values()), str(scores))


def test_docs():
    check("612 model-bakeoff reference exists", os.path.isfile(DOC))
    if os.path.isfile(DOC):
        text = open(DOC, encoding="utf-8").read()
        low = text.lower()
        check("612 reference documents licence, size, CPU and GPU columns and pending labels",
              "licen" in low and "size" in low and "cpu" in low and "gpu" in low
              and "review rate" in low and "pending" in low)
        check("612 reference lists all candidates and the recommendation",
              all(tok in text for tok in ("Marqo", "Freepik", "OwenElliott", "Falconsai",
                                          "NudeNet", "VLM"))
              and "recommend" in low)
        check("612 reference states NudeNet 640m is AGPL-3.0 borderline-only and VLM never auto-clears",
              "AGPL-3.0" in text and "borderline" in low and "never auto-clear" in low)
        check("612 reference gives no fabricated label-dependent metric",
              "pending" in low and "no owner labels" in low)
    readme = open(os.path.join(PLUGIN, "README.md"), encoding="utf-8").read()
    check("612 README mentions the local review harness and the experimental bakeoff",
          "eval_review.py" in readme and "bakeoff.py" in readme)


def main():
    work = tempfile.mkdtemp(prefix="ms-bakeoff612-")
    try:
        test_registry()
        test_cli_refusals(work)
        test_pure_helpers()
        test_real_model_optional()
        test_docs()
    finally:
        shutil.rmtree(work, ignore_errors=True)
    print("\n%d passed, %d failed" % (PASSED, len(FAILED)))
    if FAILED:
        print("failed: " + ", ".join(FAILED))
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
