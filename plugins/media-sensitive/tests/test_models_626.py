#!/usr/bin/env python3
"""SENS-MODEL-GRADED (#626): Freepik and LukeJacob2023 exported ONNX passes.

Fail-before: on the pre-#626 tree the registry has no
lukejacob-nsfw-detector entry, Freepik is status no-onnx with no export recipe,
scripts/export_graded_models.py does not exist, tiebreak/bakeoff have no
export hint, and neither model is selectable as an opt-in review pass.

CI-safe: mock seam only for tiebreak passes (no weights, no numpy/onnxruntime);
export dry-run/consent/refusal paths run without torch; optional real checks
skip when the exported ONNX is not cached.
Run: python3 -I plugins/media-sensitive/tests/test_models_626.py
"""
import contextlib
import csv
import hashlib
import io
import json
import math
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
FETCH = os.path.join(SCRIPTS, "fetch_models.py")
EXPORT = os.path.join(SCRIPTS, "export_graded_models.py")
REGISTRY = os.path.join(SCRIPTS, "bakeoff_models.json")
MODELS_JSON = os.path.join(SCRIPTS, "models.json")
DOC = os.path.join(SKILL, "references", "tiebreak-models.md")
BAKEOFF_DOC = os.path.join(SKILL, "references", "model-bakeoff.md")
sys.path.insert(0, SCRIPTS)
import bakeoff as bk  # noqa: E402
import export_graded_models as eg  # noqa: E402
import fetch_models as fm  # noqa: E402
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


def sh(cmd, env=None, timeout=300, input_text=None):
    if env is not None:
        merged = dict(os.environ)
        merged.update(env)
        env = merged
    return subprocess.run(cmd, capture_output=True, text=True, env=env,
                          timeout=timeout, input=input_text)


def img(path):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    r = sh(FF + ["-f", "lavfi", "-i", "color=c=gray:s=64x48", "-frames:v", "1", path])
    assert r.returncode == 0, r.stderr


def write_json(path, data):
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(data, fh)
    return path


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


def read_csv(path):
    with open(path, newline="", encoding="utf-8") as fh:
        return list(csv.DictReader(fh))


def test_registry():
    check("626 export script exists (fail-before: missing)", os.path.isfile(EXPORT))
    reg = json.load(open(REGISTRY, encoding="utf-8"))
    entries = {m["name"]: m for m in reg.get("models", [])}
    # Pins verified 2026-12-23: source/config SHA-256+size against the HF API
    # LFS oid/size and real downloads; exported ONNX hashes reproduced by two
    # independent exports in the pinned Linux x86_64 environment (and re-checked
    # after the config-file fix).
    for name, lic in (("freepik-nsfw-detector", "MIT"),
                      ("lukejacob-nsfw-detector", "Apache-2.0")):
        e = entries.get(name, {})
        exp = e.get("export") or {}
        check("626 %s is ready, opt-in, licensed and hash-pinned" % name,
              e.get("status") == "ready" and e.get("default") is False
              and lic in e.get("licence", "")
              and isinstance(e.get("sha256"), str) and len(e.get("sha256", "")) == 64
              and isinstance(e.get("size"), int) and e["size"] > 0
              and e.get("filename") == "model.onnx" and e.get("urls") == [],
              str({k: e.get(k) for k in ("status", "default", "licence", "sha256", "size", "urls")}))
        check("626 %s carries a complete export recipe" % name,
              exp.get("script") == "scripts/export_graded_models.py"
              and exp.get("loader") in ("vit", "timm_wrapper")
              and isinstance(exp.get("source_sha256"), str) and len(exp["source_sha256"]) == 64
              and isinstance(exp.get("config_sha256"), str) and len(exp["config_sha256"]) == 64
              and isinstance(exp.get("source_size"), int) and exp["source_size"] > 0
              and isinstance(exp.get("config_size"), int) and exp["config_size"] > 0
              and "/resolve/" in exp.get("source_url", "")
              and "/resolve/main/" not in exp.get("source_url", "")
              and "/resolve/" in exp.get("config_url", "")
              and exp.get("opset") == 17
              and exp.get("input_name") == "pixel_values"
              and exp.get("output_name") == "logits"
              and all(k in (exp.get("env") or {}) for k in eg.ENV_KEYS),
              str(exp))
        try:
            eg.validate_recipe(e)
            ok = True
        except Exception as exc:  # noqa: BLE001
            ok = False
            detail = repr(exc)
        check("626 %s export recipe validates and env pins match registry" % name,
              ok and (exp.get("env") or {}).get("torch") == "2.6.0+cpu"
              and (exp.get("env") or {}).get("transformers") == "4.48.1"
              and (exp.get("env") or {}).get("timm") == "1.0.15",
              locals().get("detail", ""))
    fp = entries.get("freepik-nsfw-detector", {})
    fpre = fp.get("preprocess") or {}
    check("626 Freepik pins the verified source safetensors hash (64 hex)",
          (fp.get("export") or {}).get("source_sha256")
          == "024a9d4818fae2656403bf626c9f8c9e7789c2da274749fbebb1060d8fdaa7ab"
          and (fp.get("export") or {}).get("source_size") == 172725672
          and (fp.get("export") or {}).get("loader") == "timm_wrapper")
    check("626 Freepik exported ONNX pin and graded mapping (medium+high)",
          fp.get("sha256") == "f2fd5ce8061511977abd0d7c5959e2d96a1b295b8d90c0159ec2dcea8af3805e"
          and fp.get("size") == 358241262
          and fpre.get("size") == 448
          and fpre.get("sensitive_indices") == [2, 3]
          and fpre.get("sensitive_reduce") == "sum"
          and fpre.get("labels") == ["neutral", "low", "medium", "high"]
          and fpre.get("resize_filter") == "catmullrom",
          str({"sha": fp.get("sha256"), "pre": fpre}))
    luke = entries.get("lukejacob-nsfw-detector", {})
    lpre = luke.get("preprocess") or {}
    check("626 LukeJacob pins source and exported ONNX hashes",
          (luke.get("export") or {}).get("source_sha256")
          == "54d25f4f8fe459481c52a7edfdde251a1211bfc62cf05102ea435c001610fa1f"
          and (luke.get("export") or {}).get("source_size") == 343233204
          and (luke.get("export") or {}).get("loader") == "vit"
          and luke.get("sha256") == "9379dd3b09b98aae5f6fc127054cd7cbc9ac8ad589fbf54cb80dfa97b5069e79"
          and luke.get("size") == 343357620)
    check("626 LukeJacob graded mapping (hentai+porn; sexy excluded)",
          lpre.get("size") == 224
          and lpre.get("sensitive_indices") == [1, 3]
          and lpre.get("sensitive_reduce") == "sum"
          and lpre.get("labels") == ["drawings", "hentai", "neutral", "porn", "sexy"]
          and lpre.get("mean") == [0.5, 0.5, 0.5]
          and lpre.get("std") == [0.5, 0.5, 0.5],
          str(lpre))
    # All ready registry entries must have a 64-hex hash (14f...).
    bad = [m["name"] for m in reg.get("models", [])
           if m.get("status") == "ready"
           and not (isinstance(m.get("sha256"), str) and len(m["sha256"]) == 64)]
    check("626 every ready registry entry has a 64-hex SHA-256", not bad, str(bad))
    # default scan manifest untouched
    defaults = fm.load_manifest(MODELS_JSON)
    names = {m["name"] for m in defaults}
    check("626 exported graded models are not in the default scan manifest",
          "freepik-nsfw-detector" not in names and "lukejacob-nsfw-detector" not in names
          and all(m.get("default") is False for m in reg["models"]
                  if m.get("name") in ("freepik-nsfw-detector", "lukejacob-nsfw-detector")))


def test_pure_helpers():
    reg = {m["name"]: m for m in json.load(open(REGISTRY, encoding="utf-8"))["models"]}
    fp = reg["freepik-nsfw-detector"]
    luke = reg["lukejacob-nsfw-detector"]
    # score mapping
    pre_f = bk.normalize_preprocess(fp["preprocess"])
    pre_l = bk.normalize_preprocess(luke["preprocess"])
    s = bk.score_from_output([0.5, 0.2, 0.2, 0.1],
                             dict(pre_f, postprocess="none"))
    check("626 Freepik score = P(medium)+P(high), low excluded",
          abs(s - 0.3) < 1e-9, str(s))
    s = bk.score_from_output([0.1, 0.2, 0.3, 0.25, 0.15],
                             dict(pre_l, postprocess="none"))
    check("626 Luke score = P(hentai)+P(porn), sexy excluded",
          abs(s - 0.45) < 1e-9, str(s))
    s_logits = bk.score_from_output(list(range(5)), pre_l)
    want_logits = (math.exp(1) + math.exp(3)) / sum(math.exp(i) for i in range(5))
    check("626 Luke logits go through softmax before sum",
          abs(s_logits - want_logits) < 1e-9, "%s vs %s" % (s_logits, want_logits))
    # export hints
    hint = bk.export_hint(fp)
    check("626 bakeoff export hint names the export script and consent",
          "export_graded_models.py" in hint and "--yes" in hint
          and "safetensors" in hint and "SHA-256" in hint, hint)
    dh = tb.model_download_hint(dict(fp, _cache_reason="file missing"))
    check("626 tiebreak download hint points export entries at the exporter",
          "export_graded_models.py" in dh and "Nothing was downloaded" in dh
          and fp["licence"] in dh and "no hosted ONNX" in dh, dh)
    dh2 = tb.model_download_hint(dict(luke, _cache_reason="file missing"))
    check("626 tiebreak hint for Luke also uses the exporter",
          "export_graded_models.py" in dh2 and "Apache-2.0" in dh2, dh2)
    check("626 resolve_model accepts both new entries",
          tb.resolve_model("freepik-nsfw-detector")["preprocess"]["size"] == 448
          and tb.resolve_model("lukejacob-nsfw-detector")["preprocess"]["size"] == 224)
    # exporter pure helpers
    check("626 validate_recipe rejects a malformed source hash",
          bool(eg.validate_recipe(fp)))
    broken = json.loads(json.dumps(fp))
    broken["export"]["source_sha256"] = "0" * 63
    try:
        eg.validate_recipe(broken)
        raised = False
    except eg.ExportError:
        raised = True
    check("626 validate_recipe rejects 63-hex source SHA-256", raised)
    bad = eg.env_mismatches({"platform": "linux-x86_64", "python": "3.13",
                             "torch": "0.0", "transformers": "4.48.1",
                             "timm": "1.0.15", "safetensors": "0.5.3",
                             "onnx": "1.24.0", "onnxruntime": "1.32.0",
                             "numpy": "2.5.5"},
                            {"platform": "linux-x86_64", "python": "3.13",
                             "torch": "2.6.0+cpu",
                             "transformers": "4.48.1", "timm": "1.0.15",
                             "safetensors": "0.5.3", "onnx": "1.24.0",
                             "onnxruntime": "1.32.0", "numpy": "2.5.5"})
    check("626 env_mismatches reports a wrong torch version",
          len(bad) == 1 and bad[0][0] == "torch", str(bad))
    check("626 export env pins platform and onnxruntime too",
          "platform" in eg.ENV_KEYS and "onnxruntime" in eg.ENV_KEYS)
    tmp = tempfile.mkdtemp(prefix="ms626pin-")
    try:
        p = os.path.join(tmp, "fake.bin")
        with open(p, "wb") as fh:
            fh.write(b"abc")
        try:
            eg.verify_pinned_file(p, "0" * 64, 3, "source")
            raised = False
        except eg.ExportError as exc:
            raised = "SHA-256 mismatch" in str(exc)
        check("626 verify_pinned_file refuses a hash mismatch", raised)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_export_cli(work):
    os.makedirs(work, exist_ok=True)
    # dry-run: no torch, no download, prints pins/env
    mdir = os.path.join(work, "models_dry")
    r = sh([sys.executable, "-I", EXPORT, "--only", "freepik-nsfw-detector",
            "--dry-run", "--models-dir", mdir])
    out = r.stdout + r.stderr
    check("626 exporter --dry-run exits 0 without torch/download",
          r.returncode == 0 and "nothing downloaded or exported" in out
          and "024a9d4818fae2656403bf626c9f8c9e7789c2da274749fbebb1060d8fdaa7ab" in out
          and "torch=2.6.0+cpu" in out and "transformers=4.48.1" in out
          and not os.path.exists(mdir), out[-500:])
    # --list works without torch; unreadable registry is a one-line error
    r = sh([sys.executable, "-I", EXPORT, "--list", "--models-dir", mdir])
    check("626 exporter --list lists both candidates without torch",
          r.returncode == 0 and "freepik-nsfw-detector" in r.stdout
          and "lukejacob-nsfw-detector" in r.stdout
          and "source sha256" in r.stdout, (r.stdout + r.stderr)[-400:])
    r = sh([sys.executable, "-I", EXPORT, "--list", "--registry",
            os.path.join(work, "missing-registry.json")])
    check("626 exporter --list reports an unreadable registry without traceback",
          r.returncode == 1 and "cannot read registry" in (r.stdout + r.stderr)
          and "Traceback" not in (r.stdout + r.stderr),
          (r.stdout + r.stderr)[-300:])
    # consent refusal: non-tty without --yes (env registry matches this interpreter)
    env_doc = json.load(open(REGISTRY, encoding="utf-8"))
    have_env = dict(eg.env_summary())
    for m in env_doc["models"]:
        if isinstance(m.get("export"), dict):
            m["export"]["env"] = dict(have_env)
    envreg = write_json(os.path.join(work, "reg_env.json"), env_doc)
    r = sh([sys.executable, "-I", EXPORT, "--registry", envreg, "--only",
            "lukejacob-nsfw-detector", "--models-dir", mdir], input_text="")
    check("626 exporter refuses without consent and writes nothing",
          r.returncode == 1 and "not a terminal" in (r.stdout + r.stderr)
          and "nothing downloaded" in (r.stdout + r.stderr)
          and not os.path.exists(mdir), (r.stdout + r.stderr)[-300:])
    # a single offline file still requires consent for the other file (#626 review)
    for flag in ("--config-file", "--source-file"):
        dummy = os.path.join(work, "dummy-" + flag.strip("-"))
        with open(dummy, "wb") as fh:
            fh.write(b"not-a-real-file")
        r = sh([sys.executable, "-I", EXPORT, "--registry", envreg, "--only",
                "lukejacob-nsfw-detector", flag, dummy, "--models-dir", mdir],
               input_text="")
        check("626 exporter refuses single-file %s without consent" % flag,
              r.returncode == 1 and "not a terminal" in (r.stdout + r.stderr)
              and "nothing downloaded" in (r.stdout + r.stderr)
              and not os.path.exists(mdir), (r.stdout + r.stderr)[-300:])
    # deterministic env mismatch: a temp registry pins an impossible torch version
    reg = json.load(open(REGISTRY, encoding="utf-8"))
    for m in reg["models"]:
        if m.get("name") == "freepik-nsfw-detector":
            m["export"]["env"]["torch"] = "9.9.9"
    badreg = write_json(os.path.join(work, "badreg.json"), reg)
    r = sh([sys.executable, "-I", EXPORT, "--registry", badreg, "--only",
            "freepik-nsfw-detector", "--yes", "--models-dir", mdir])
    out = r.stdout + r.stderr
    check("626 exporter refuses a mismatched export env before download",
          r.returncode == 1 and "does not match" in out
          and "nothing was downloaded" in out and "torch required 9.9.9" in out
          and not os.path.exists(mdir), out[-500:])
    r = sh([sys.executable, "-I", EXPORT, "--registry", badreg, "--only",
            "freepik-nsfw-detector", "--models-dir", mdir], input_text="")
    out = r.stdout + r.stderr
    check("626 exporter checks the export env before asking for consent",
          r.returncode == 1 and "does not match" in out
          and "not a terminal" not in out and not os.path.exists(mdir), out[-400:])
    # fetch_models refuses export entries with an actionable message (no network)
    r = sh([sys.executable, "-I", FETCH, "--manifest", REGISTRY, "--only",
            "freepik-nsfw-detector", "--yes", "--models-dir", mdir])
    check("626 fetch_models refuses the export entry and names the exporter",
          r.returncode == 1 and "no hosted ONNX" in r.stdout
          and "export_graded_models.py" in r.stdout, (r.stdout + r.stderr)[-400:])
    check("626 fetch refusal left no files", not os.path.exists(mdir))


def test_export_flow(work):
    """Offline export wiring/pin refusal without torch (stub ONNX exporter)."""
    os.makedirs(work, exist_ok=True)
    src = os.path.join(work, "source.bin")
    with open(src, "wb") as fh:
        fh.write(b"fake-safetensors-bytes")
    cfg = os.path.join(work, "verified-freepik-config.json")
    with open(cfg, "wb") as fh:
        fh.write(b"{}")
    # decoy config.json next to the renamed verified config (#626 review): the
    # exporter must use the verified file path, never dirname(config)/config.json.
    with open(os.path.join(work, "config.json"), "wb") as fh:
        fh.write(b'{"decoy": true}')
    reg_doc = json.load(open(REGISTRY, encoding="utf-8"))
    entry = next(m for m in reg_doc["models"] if m["name"] == "freepik-nsfw-detector")
    entry["export"]["source_sha256"] = fm.sha256_file(src)
    entry["export"]["source_size"] = os.path.getsize(src)
    entry["export"]["config_sha256"] = fm.sha256_file(cfg)
    entry["export"]["config_size"] = os.path.getsize(cfg)
    out_bytes = b"fake-onnx-bytes"
    entry["sha256"] = hashlib.sha256(out_bytes).hexdigest()
    entry["size"] = len(out_bytes)
    goodreg = write_json(os.path.join(work, "reg_ok.json"), reg_doc)
    mdir = os.path.join(work, "models")
    orig_check, orig_export = eg.check_env, eg.export_onnx
    calls = []

    def fake_export(ent, config_path, source_path, out_path):
        calls.append((ent["name"], config_path, source_path, out_path))
        with open(out_path, "wb") as fh:
            fh.write(out_bytes)
        return hashlib.sha256(out_bytes).hexdigest(), len(out_bytes), 1e-6

    try:
        eg.check_env = lambda ent: None
        eg.export_onnx = fake_export
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = eg.main(["--registry", goodreg, "--only", "freepik-nsfw-detector",
                          "--models-dir", mdir, "--source-file", src,
                          "--config-file", cfg])
        dest = os.path.join(mdir, "freepik-nsfw-detector", "model.onnx")
        parent = os.path.dirname(dest)
        leftovers = os.listdir(parent) if os.path.isdir(parent) else ["missing"]
        check("626 offline export verifies source/config and writes ONNX atomically",
              rc == 0 and os.path.isfile(dest)
              and open(dest, "rb").read() == out_bytes
              and leftovers == ["model.onnx"] and len(calls) == 1
              and calls[0][1] == cfg and calls[0][2] == src,
              "%r %r %r" % (rc, leftovers, err.getvalue()[-200:]))
        r = sh([sys.executable, "-I", FETCH, "--manifest", goodreg, "--only",
                "freepik-nsfw-detector", "--yes", "--models-dir", mdir])
        check("626 fetch_models accepts an already cached export entry",
              r.returncode == 0 and "already cached" in r.stdout,
              (r.stdout + r.stderr)[-300:])

        # exported ONNX pin mismatch: refuse, no destination file, no temp leftover
        reg_bad = json.loads(json.dumps(reg_doc))
        eb = next(m for m in reg_bad["models"] if m["name"] == "freepik-nsfw-detector")
        eb["sha256"] = "0" * 64
        badpin = write_json(os.path.join(work, "reg_badpin.json"), reg_bad)
        mdir2 = os.path.join(work, "models_bad")
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = eg.main(["--registry", badpin, "--only", "freepik-nsfw-detector",
                          "--models-dir", mdir2, "--source-file", src,
                          "--config-file", cfg])
        parent2 = os.path.join(mdir2, "freepik-nsfw-detector")
        check("626 exported ONNX pin mismatch refuses and leaves no file/temp",
              rc == 1 and "SHA-256 mismatch" in err.getvalue()
              and (not os.path.isdir(parent2) or os.listdir(parent2) == [])
              and len(calls) == 2,
              "rc=%r err=%r ls=%r" % (rc, err.getvalue()[-200:],
                                      os.listdir(parent2) if os.path.isdir(parent2) else None))

        # source pin mismatch: refuse before calling the exporter
        reg_bad2 = json.loads(json.dumps(reg_doc))
        eb2 = next(m for m in reg_bad2["models"] if m["name"] == "freepik-nsfw-detector")
        eb2["export"]["source_sha256"] = "0" * 64
        badsrc = write_json(os.path.join(work, "reg_badsrc.json"), reg_bad2)
        mdir3 = os.path.join(work, "models_badsrc")
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = eg.main(["--registry", badsrc, "--only", "freepik-nsfw-detector",
                          "--models-dir", mdir3, "--source-file", src,
                          "--config-file", cfg])
        check("626 source pin mismatch refuses before calling the exporter",
              rc == 1 and "source SHA-256 mismatch" in err.getvalue()
              and len(calls) == 2 and not os.path.exists(mdir3),
              "rc=%r err=%r" % (rc, err.getvalue()[-200:]))
    finally:
        eg.check_env, eg.export_onnx = orig_check, orig_export


def test_missing_model_hints(work):
    lib, out = make_review_out(work)
    mdir = os.path.join(work, "empty_models")
    before = sorted(os.listdir(out))
    r = sh([sys.executable, "-I", BAKEOFF, "--model", "freepik-nsfw-detector",
            "--models-dir", mdir, "--fixtures", "1", "--repeat", "1"])
    check("626 bakeoff missing export model exits 1 naming exporter",
          r.returncode == 1 and "export_graded_models.py" in (r.stdout + r.stderr)
          and "no hosted ONNX" in (r.stdout + r.stderr),
          (r.stdout + r.stderr)[-400:])
    r = sh([sys.executable, "-I", TIEBREAK, "--out", out, "--tiebreak-model",
            "lukejacob-nsfw-detector", "--models-dir", mdir, "--progress", "off"])
    check("626 tiebreak missing export model refuses before download",
          r.returncode == 1 and "export_graded_models.py" in (r.stdout + r.stderr)
          and "Nothing was downloaded" in (r.stdout + r.stderr)
          and "Apache-2.0" in (r.stdout + r.stderr),
          (r.stdout + r.stderr)[-500:])
    check("626 refusals left scan outputs untouched",
          sorted(os.listdir(out)) == before)


def test_mock_passes(work):
    lib, out = make_review_out(work)
    fp_mock = write_json(os.path.join(work, "fp_mock.json"), {"default": 0.05})
    luke_mock = write_json(os.path.join(work, "luke_mock.json"), {"default": 0.9})
    r = sh(tiebreak_cmd(out, "freepik-nsfw-detector", fp_mock, ["--progress", "off"]))
    check("626 Freepik mock pass exits 0 with advisory buckets",
          r.returncode == 0 and "freepik-nsfw-detector" in r.stdout
          and "advisory only" in r.stdout, (r.stdout + r.stderr)[-400:])
    r2 = sh(tiebreak_cmd(out, "lukejacob-nsfw-detector", luke_mock, ["--progress", "off"]))
    check("626 Luke mock pass exits 0", r2.returncode == 0, (r2.stdout + r2.stderr)[-400:])
    state = json.load(open(os.path.join(out, "tiebreak.json"), encoding="utf-8"))
    passes = state.get("passes") or {}
    check("626 both new models stored as separate passes",
          "freepik-nsfw-detector" in passes and "lukejacob-nsfw-detector" in passes)
    check("626 default quorum stays 0.75", state.get("quorum") == 0.75)
    pair = (state.get("agreement") or {}).get("pairs", {}).get(
        "freepik-nsfw-detector|lukejacob-nsfw-detector")
    check("626 agreement cross-tab reports the new model pair",
          pair and pair.get("n") == 4 and pair.get("agree") == 0
          and pair.get("agree_rate") == 0.0
          and pair["crosstab"]["likely_safe"]["likely_sensitive"] == 4
          and abs((pair.get("score_mae") or 0) - 0.85) < 1e-6
          and abs((pair.get("max_abs_score_diff") or 0) - 0.85) < 1e-6,
          str(pair))
    combined = state.get("combined") or {}
    review_uids = [u["id"] for u in json.load(open(os.path.join(out, "plan.json")))
                   ["units"] if u["tier"] == "review"]
    check("626 2-model split (1 likely_safe, 1 likely_sensitive) stays unsure, no fake quorum",
          all(combined[u]["bucket"] == "unsure"
              and combined[u]["agreement"] == "split 1/2"
              and combined[u]["votes"] == {"likely_sensitive": 1, "unsure": 0,
                                            "likely_safe": 1}
              for u in review_uids),
          str([combined[u] for u in review_uids[:1]]))
    # add a third model agreeing with Freepik -> 2/3 is below ceil(0.75*3)=3
    marqo_mock = write_json(os.path.join(work, "marqo_mock.json"), {"default": 0.05})
    r3 = sh(tiebreak_cmd(out, "marqo-nsfw-384-onnx", marqo_mock, ["--progress", "off"]))
    state = json.load(open(os.path.join(out, "tiebreak.json"), encoding="utf-8"))
    combined = state.get("combined") or {}
    check("626 2/3 at 75% quorum is still a split (ceil(0.75*3)=3)",
          r3.returncode == 0
          and all(combined[u]["bucket"] == "unsure"
                  and combined[u]["agreement"] == "split 2/3"
                  and combined[u]["votes"] == {"likely_sensitive": 1, "unsure": 0,
                                                "likely_safe": 2}
                  for u in review_uids),
          str([combined[u] for u in review_uids[:1]]))
    rows = read_csv(os.path.join(out, "report.csv"))
    review_rows = [row for row in rows if row.get("tier") == "review"]
    check("626 report.csv carries tiebreak columns for new passes",
          review_rows and all("tiebreak_bucket" in row and "tiebreak_scores" in row
                              for row in review_rows)
          and all("freepik-nsfw-detector=" in row["tiebreak_scores"]
                  and "lukejacob-nsfw-detector=" in row["tiebreak_scores"]
                  for row in review_rows),
          str(review_rows[:1]))
    # tiers unchanged
    plan = json.load(open(os.path.join(out, "plan.json"), encoding="utf-8"))
    check("626 tiers unchanged after new passes",
          all(u["tier"] in ("review", "sensitive", "safe") for u in plan["units"])
          and sum(1 for u in plan["units"] if u["tier"] == "review") == 4
          and sum(1 for u in plan["units"] if u["tier"] == "sensitive") == 1
          and sum(1 for u in plan["units"] if u["tier"] == "safe") == 1)
    # a unanimous third vote closes the bucket with quorum 3/3
    luke_safe = write_json(os.path.join(work, "luke_mock_safe.json"), {"default": 0.05})
    r4 = sh(tiebreak_cmd(out, "lukejacob-nsfw-detector", luke_safe, ["--progress", "off"]))
    state = json.load(open(os.path.join(out, "tiebreak.json"), encoding="utf-8"))
    combined = state.get("combined") or {}
    check("626 unanimous 3/3 closes likely_safe with quorum 3/3",
          r4.returncode == 0
          and all(combined[u]["bucket"] == "likely_safe"
                  and combined[u]["agreement"] == "quorum 3/3" for u in review_uids),
          str([combined[u] for u in review_uids[:1]]))


def test_export_tiny_optional(work):
    """Run the real build_model/export_onnx path on a tiny random ViT when available."""
    probe = sh([sys.executable, "-c",
                "import torch, transformers, timm, safetensors, onnx, onnxruntime"])
    if probe.returncode != 0:
        print("skip 626 tiny real exporter check (torch/transformers stack absent)")
        return
    os.makedirs(work, exist_ok=True)
    import torch
    from transformers import ViTConfig, ViTForImageClassification
    from safetensors.torch import save_file
    torch.manual_seed(0)
    cfg = ViTConfig(image_size=32, patch_size=16, hidden_size=32, num_hidden_layers=1,
                    num_attention_heads=2, intermediate_size=64, num_labels=5,
                    id2label={0: "a", 1: "b", 2: "c", 3: "d", 4: "e"})
    state = ViTForImageClassification(cfg).state_dict()
    src = os.path.join(work, "tiny.safetensors")
    save_file({k: v.contiguous() for k, v in state.items()}, src)
    cfg_path = os.path.join(work, "verified-tiny.json")
    with open(cfg_path, "w", encoding="utf-8") as fh:
        json.dump(cfg.to_dict(), fh)
    # decoy config.json: build_model must read the verified file, not the decoy
    with open(os.path.join(work, "config.json"), "w", encoding="utf-8") as fh:
        json.dump({"decoy": True}, fh)
    entry = {
        "name": "tiny-vit", "filename": "model.onnx", "sha256": None, "size": None,
        "preprocess": {"size": 32, "mean": [0.5, 0.5, 0.5], "std": [0.5, 0.5, 0.5],
                       "sensitive_indices": [1, 3], "sensitive_reduce": "sum",
                       "postprocess": "softmax"},
        "export": {"loader": "vit", "source_url": "https://example.invalid/x",
                   "source_sha256": fm.sha256_file(src),
                   "source_size": os.path.getsize(src),
                   "config_url": "https://example.invalid/c",
                   "config_sha256": fm.sha256_file(cfg_path),
                   "config_size": os.path.getsize(cfg_path),
                   "opset": 17, "input_name": "pixel_values",
                   "output_name": "logits", "env": dict(eg.env_summary())},
    }
    out = os.path.join(work, "tiny.onnx")
    orig_check = eg.check_env
    try:
        eg.check_env = lambda ent: None
        sha, size, diff = eg.export_onnx(entry, cfg_path, src, out)
        check("626 tiny real ViT export builds model, exports ONNX and checks parity",
              os.path.isfile(out) and size == os.path.getsize(out)
              and len(sha) == 64 and diff <= 1e-3, "%s %s %s" % (sha, size, diff))
        bad = dict(state)
        bad.pop(next(iter(bad)))
        badsrc = os.path.join(work, "tiny_bad.safetensors")
        save_file(bad, badsrc)
        try:
            eg.build_model(entry, cfg_path, badsrc)
            raised = False
        except eg.ExportError:
            raised = True
        check("626 tiny real ViT loader refuses mismatched state dict", raised)
    finally:
        eg.check_env = orig_check


def test_real_optional():
    """Optional: real exported ONNX pass when the files are cached here."""
    reg = {m["name"]: m for m in json.load(open(REGISTRY, encoding="utf-8"))["models"]}
    probe = sh([sys.executable, "-c", "import numpy, onnxruntime"])
    if probe.returncode != 0:
        print("skip 626 real exported-model check (onnxruntime/numpy missing)")
        return
    mdir = fm.default_models_dir()
    for name in ("freepik-nsfw-detector", "lukejacob-nsfw-detector"):
        e = reg[name]
        ok, why = fm.cached_ok(mdir, e)
        if not ok:
            print("skip 626 real %s (%s)" % (name, why))
            continue
        # Without -I like the other real-weight checks: onnxruntime lives in user site.
        r = sh([sys.executable, BAKEOFF, "--model", name, "--fixtures", "2",
                "--repeat", "1", "--json"], timeout=300)
        check("626 real %s bakeoff exits 0 on synthetic fixtures" % name,
              r.returncode == 0, (r.stdout + r.stderr)[-500:])
        if r.returncode == 0:
            rep = json.loads(r.stdout)
            check("626 real %s reports pinned hash/size and scores in [0,1]" % name,
                  rep.get("sha256") == e["sha256"] and rep.get("size_bytes") == e["size"]
                  and all(0.0 <= v <= 1.0 for v in (rep.get("scores") or {}).values()),
                  str({k: rep.get(k) for k in ("sha256", "size_bytes", "scores")}))


def test_docs():
    check("626 model-bakeoff reference exists", os.path.isfile(BAKEOFF_DOC))
    text = open(BAKEOFF_DOC, encoding="utf-8").read()
    low = text.lower()
    check("626 model-bakeoff documents the graded export decision",
          "freepik" in low and "lukejacob" in low and "export_graded_models.py" in text
          and "source safetensors pin" in low and "pinned" in low and "agreement" in low
          and "pending" in low and "owner labels" in low
          and "2.6.0+cpu" in text and "4.48.1" in text and "timm==1.0.15" in text.replace(" ", ""),
          "")
    check("626 model-bakeoff no longer says Freepik has no ONNX",
          "Freepik has no ONNX" not in text and "Freepik stays `no-onnx`" not in text)
    check("626 model-bakeoff records both exported hashes and synthetic agreement",
          "f2fd5ce8" in text and "9379dd3b" in text
          and "agreement" in low and "synthetic" in low)
    ttext = open(DOC, encoding="utf-8").read()
    tlow = ttext.lower()
    check("626 tiebreak-models lists both new selectable models",
          "freepik-nsfw-detector" in ttext and "lukejacob-nsfw-detector" in ttext
          and "export_graded_models.py" in ttext
          and "p(medium)+p(high)" in tlow and "p(hentai)+p(porn)" in tlow
          and "pending" in tlow and "advisory" in tlow)
    readme = open(os.path.join(PLUGIN, "README.md"), encoding="utf-8").read()
    check("626 plugin README mentions the graded models/export",
          "freepik-nsfw-detector" in readme and "lukejacob-nsfw-detector" in readme
          and "export_graded_models.py" in readme)
    skill = open(os.path.join(SKILL, "SKILL.md"), encoding="utf-8").read()
    check("626 SKILL names the new selectable models and export script",
          "freepik-nsfw-detector" in skill and "lukejacob-nsfw-detector" in skill
          and "export_graded_models.py" in skill)


def main():
    work = tempfile.mkdtemp(prefix="ms-models626-")
    try:
        test_registry()
        test_pure_helpers()
        test_export_cli(os.path.join(work, "cli"))
        test_export_flow(os.path.join(work, "flow"))
        test_missing_model_hints(os.path.join(work, "hints"))
        test_mock_passes(os.path.join(work, "mock"))
        test_export_tiny_optional(os.path.join(work, "tiny"))
        test_real_optional()
        test_docs()
    finally:
        shutil.rmtree(work, ignore_errors=True)
    print("\n%d passed, %d failed" % (PASSED, len(FAILED)))
    if FAILED:
        print("failed: " + "; ".join(FAILED))
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
