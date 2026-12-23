#!/usr/bin/env python3
"""DECLUTTER-MODEL (#640): opt-in embedding/text bakeoff tests (synthetic only).

Fail-before: before #640 the plugin has no declutter_bakeoff.py, no pinned
candidate registry, no pad-to-square preprocess, no zero-shot/cue comparison,
no consent-gated fetch helper and no research note; the mock tests still run
without any weight download, numpy or onnxruntime.

Run: python3 -I plugins/media-declutter/tests/test_bakeoff_640.py
No network; all fixtures synthetic; HOME/XDG redirected to a temp dir (P7).
"""
import csv
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
PLUGIN = os.path.dirname(HERE)
SKILL = os.path.join(PLUGIN, "skills", "media-declutter")
SCRIPTS = os.path.join(SKILL, "scripts")
BAKEOFF = os.path.join(SCRIPTS, "declutter_bakeoff.py")
FETCH = os.path.join(SCRIPTS, "declutter_fetch_models.py")
REGISTRY = os.path.join(SCRIPTS, "declutter_bakeoff_models.json")
MODEL_DOC = os.path.join(SKILL, "references", "model-bakeoff.md")
EVAL_DOC = os.path.join(SKILL, "references", "eval.md")
SCANNER = os.path.join(SCRIPTS, "declutter_scan.py")
sys.path.insert(0, SCRIPTS)
import declutter_bakeoff as bk  # noqa: E402
import declutter_fetch_models as fm  # noqa: E402

FF = ["ffmpeg", "-nostdin", "-hide_banner", "-v", "error", "-y"]
FAILED = []
PASSED = 0


def check(name, cond, detail=""):
    global PASSED
    if cond:
        PASSED += 1
        print("ok   %s" % name)
    else:
        FAILED.append(name)
        print("FAIL %s %s" % (name, detail))


def sh(cmd, env=None, timeout=180, stdin=None):
    return subprocess.run(cmd, capture_output=True, text=True, env=env,
                          timeout=timeout, stdin=stdin)


def env_for(work):
    home = os.path.join(work, "home")
    cache = os.path.join(work, "cache")
    os.makedirs(home, exist_ok=True)
    os.makedirs(cache, exist_ok=True)
    env = dict(os.environ)
    env["HOME"] = home
    env["XDG_CACHE_HOME"] = cache
    env["USERPROFILE"] = home
    return env


def img(path, color="blue", extra_vf=None):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    src = "color=%s:size=64x48" % color
    if extra_vf:
        src = src + "," + extra_vf
    r = sh(FF + ["-f", "lavfi", "-i", src, "-frames:v", "1", path])
    assert r.returncode == 0, r.stderr
    return path


def write_json(path, obj):
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(obj, fh)
    return path


def sha256_bytes(data):
    return hashlib.sha256(data).hexdigest()


def test_registry_and_docs():
    check("640 bakeoff script exists (fail-before: missing)", os.path.isfile(BAKEOFF))
    check("640 fetch helper exists", os.path.isfile(FETCH))
    check("640 registry exists", os.path.isfile(REGISTRY))
    if not os.path.isfile(REGISTRY):
        return
    meta = bk.registry_meta()
    entries = {m["name"]: m for m in meta["models"]}
    check("640 registry carries the three card candidates",
          set(entries) == {"clip-vit-b32-vision-int8", "siglip2-base-vision-int8",
                           "ppocrv5-mobile-det-onnx"}, str(sorted(entries)))
    pins = {
        "clip-vit-b32-vision-int8": (88648877,
            "0ab0c1b3ace708e539633af1744d5a95247fe4e14d3e08ff197ef82a6cb9bd93",
            "MIT"),
        "siglip2-base-vision-int8": (94553333,
            "0dd31785a2713f1113ef2272472165c69d580473dae38d7b47568ac587795e70",
            "Apache-2.0"),
        "ppocrv5-mobile-det-onnx": (4826518,
            "a431985659dc921974177a95adcfbb90fd9e51989a5e04d70d0d75f597b6e61d",
            "Apache-2.0"),
    }
    for name, (size, sha, lic) in pins.items():
        e = entries.get(name, {})
        urls = e.get("urls") or []
        pre = bk.normalize_preprocess(e.get("preprocess"))
        check("640 %s is pinned, sized, licensed, opt-in and not default" % name,
              e.get("status") == "ready" and e.get("default") is False
              and e.get("size") == size and e.get("sha256") == sha
              and lic in e.get("licence", "")
              and bool(urls) and all("/resolve/" in u for u in urls)
              and all("/resolve/main/" not in u for u in urls)
              and pre["size"] >= 224, str({k: e.get(k) for k in (
                  "status", "default", "size", "sha256", "licence", "urls")}))
    check("640 CLIP licence keeps the upstream deployment caveat",
          "out of scope" in entries["clip-vit-b32-vision-int8"]["licence"])
    check("640 PP-OCRv5 entry is a text-detector feature only",
          entries["ppocrv5-mobile-det-onnx"]["role"] == "text-detector"
          and "text-area" in entries["ppocrv5-mobile-det-onnx"]["disclosure"])
    rej = {r["name"]: r for r in meta["rejected"]}
    check("640 MobileCLIP rejected (research-only licence)",
          rej.get("mobileclip", {}).get("status") == "rejected"
          and "research-only" in rej["mobileclip"].get("reason", ""))
    check("640 public meme classifiers rejected (no clear licence/ONNX)",
          rej.get("public-meme-classifiers", {}).get("status") == "rejected"
          and "licence" in rej["public-meme-classifiers"].get("reason", ""))
    check("640 research note exists with numbers and go/no-go",
          os.path.isfile(MODEL_DOC))
    if os.path.isfile(MODEL_DOC):
        doc = open(MODEL_DOC, encoding="utf-8").read()
        check("640 note states no weights downloaded/measured and NO-GO",
              "no candidate weight" in doc and "NO-GO" in doc
              and "PENDING" in doc and "88648877" in doc.replace(",", "")
              and "94553333" in doc.replace(",", "")
              and "4826518" in doc.replace(",", ""), doc[:300])
    check("640 eval reference documents the ~300 keepers bound",
          os.path.isfile(EVAL_DOC)
          and "299" in open(EVAL_DOC, encoding="utf-8").read()
          and "300" in open(EVAL_DOC, encoding="utf-8").read())


def test_cli_list_and_no_weights_message(work):
    env = env_for(work)
    r = sh([sys.executable, "-I", BAKEOFF, "--list"], env=env)
    check("640 bakeoff --list exits 0 without downloading anything",
          r.returncode == 0 and "clip-vit-b32-vision-int8" in r.stdout
          and "mobileclip" in r.stdout, r.stderr[-300:])
    rl = sh([sys.executable, "-I", FETCH, "--list"], env=env)
    check("640 fetch --list exits 0 and shows cache missing",
          rl.returncode == 0 and "clip-vit-b32-vision-int8" in rl.stdout
          and "file missing" in rl.stdout, rl.stderr[-300:])
    # No default model: --only is required.
    r0 = sh([sys.executable, "-I", FETCH], env=env)
    check("640 fetch without --only is a usage error (opt-in, exit 2)",
          r0.returncode == 2, str(r0.returncode))
    rmiss = sh([sys.executable, "-I", FETCH, "--only",
                "clip-vit-b32-vision-int8", "--verify"], env=env)
    check("640 fetch --verify missing pinned model exits 1",
          rmiss.returncode == 1 and "NOT READY" in rmiss.stdout,
          rmiss.stdout[-300:])
    # Real bakeoff refuses an uncached model without touching the network.
    lib = os.path.join(work, "lib_uncached")
    p = img(os.path.join(lib, "one.jpg"), "gray")
    paths = os.path.join(work, "paths.txt")
    with open(paths, "w", encoding="utf-8") as fh:
        fh.write(p + "\n")
    rb = sh([sys.executable, "-I", BAKEOFF, "--model",
             "clip-vit-b32-vision-int8", "--paths", paths, "--json"], env=env)
    check("640 real bakeoff refuses uncached model with consent/fetch hint (exit 1)",
          rb.returncode == 1 and "not cached" in rb.stderr
          and "consent" in rb.stderr and "declutter_fetch_models.py" in rb.stderr,
          rb.stderr[-400:])
    cache_models = os.path.join(env["XDG_CACHE_HOME"], "media-declutter", "models")
    check("640 uncached refusal downloads/writes no model weight",
          not os.path.exists(cache_models), str(os.path.exists(cache_models)))


def test_fetch_consent_verify_and_download(work):
    env = env_for(work)
    models_dir = os.path.join(work, "models")
    payload = b"synthetic-fake-model-bytes" * 100
    fake_src = os.path.join(work, "fake_source.bin")
    with open(fake_src, "wb") as fh:
        fh.write(payload)
    sha = sha256_bytes(payload)
    entry = {
        "name": "fake-model", "role": "embedder", "default": False,
        "status": "ready", "filename": "fake.onnx",
        "urls": ["file:///" + fake_src.replace("\\", "/")],
        "sha256": sha, "size": len(payload), "licence": "MIT",
        "disclosure": "synthetic test model",
    }
    manifest = write_json(os.path.join(work, "manifest.json"),
                          {"models": [entry]})
    # No --yes and no terminal -> refused, nothing written.
    r_no = sh([sys.executable, "-I", FETCH, "--manifest", manifest,
               "--models-dir", models_dir, "--only", "fake-model"],
              env=env, stdin=subprocess.DEVNULL)
    dest = os.path.join(models_dir, "fake-model", "fake.onnx")
    check("640 fetch without --yes/non-tty refuses and writes nothing",
          r_no.returncode == 1 and not os.path.exists(dest),
          "%s %s" % (r_no.returncode, r_no.stdout[-200:]))
    # With --yes: file:// download verifies SHA and size, then verifies cached.
    r_yes = sh([sys.executable, "-I", FETCH, "--manifest", manifest,
                "--models-dir", models_dir, "--only", "fake-model", "--yes"], env=env)
    check("640 fetch --yes downloads and verifies pinned file:// fixture",
          r_yes.returncode == 0 and os.path.isfile(dest)
          and open(dest, "rb").read() == payload, r_yes.stdout[-300:])
    r_v = sh([sys.executable, "-I", FETCH, "--manifest", manifest,
              "--models-dir", models_dir, "--only", "fake-model", "--verify"], env=env)
    check("640 fetch --verify passes on the verified cached fixture",
          r_v.returncode == 0 and "ok" in r_v.stdout, r_v.stdout[-300:])
    # Tampered bytes -> verify fails.
    with open(dest, "ab") as fh:
        fh.write(b"x")
    r_tamper = sh([sys.executable, "-I", FETCH, "--manifest", manifest,
                   "--models-dir", models_dir, "--only", "fake-model", "--verify"],
                  env=env)
    check("640 fetch --verify refuses tampered cached file",
          r_tamper.returncode == 1 and "NOT READY" in r_tamper.stdout,
          r_tamper.stdout[-300:])
    # Wrong pin -> download refused, destination absent.
    bad_entry = dict(entry, name="bad-model", sha256="0" * 64)
    bad_manifest = write_json(os.path.join(work, "bad_manifest.json"),
                              {"models": [bad_entry]})
    r_bad = sh([sys.executable, "-I", FETCH, "--manifest", bad_manifest,
                "--models-dir", models_dir, "--only", "bad-model", "--yes"], env=env)
    bad_dest = os.path.join(models_dir, "bad-model", "fake.onnx")
    check("640 fetch refuses SHA-256 mismatch and leaves no destination",
          r_bad.returncode == 1 and not os.path.exists(bad_dest)
          and "SHA-256 mismatch" in r_bad.stdout, r_bad.stdout[-300:])


def test_pad_square_vs_center_crop(work):
    # Tall synthetic card: white headline band on top, black body.
    card = os.path.join(work, "tall_card.png")
    r = sh(FF + ["-f", "lavfi", "-i",
                 "color=c=black:s=80x240,drawbox=x=0:y=0:w=80:h=40:color=white:t=fill",
                 "-frames:v", "1", card])
    assert r.returncode == 0, r.stderr
    center = bk.decode_raw(card, 32, fit="center_crop", resample="bilinear")
    padded = bk.decode_raw(card, 32, fit="pad_square", resample="bilinear")
    stretch = bk.decode_raw(card, 32, fit="stretch", resample="bilinear")
    check("640 preprocess returns 32x32 RGB tensors for all fits",
          len(center) == len(padded) == len(stretch) == 32 * 32 * 3)
    top_center = sum(center[:32 * 8 * 3])
    top_padded = sum(padded[:32 * 8 * 3])
    check("640 center crop cuts the tall card headline (top band black)",
          top_center == 0, str(top_center))
    check("640 pad-to-square keeps the tall card headline (top band visible)",
          top_padded > 0, str(top_padded))
    check("640 pad-square and center-crop tensors differ",
          center != padded)
    check("640 pad recipe converts RGB before padding (odd 4:2:0 safe)",
          bk.fit_recipe(32, "pad_square", "bilinear").startswith("format=rgb24,")
          and bk.fit_recipe(32, "pad_square", "bilinear").find("pad=")
          < bk.fit_recipe(32, "pad_square", "bilinear").find("scale="))
    check("640 probe_size reads synthetic tall-card geometry",
          bk.probe_size(card) == (80, 240), str(bk.probe_size(card)))
    fake_rec = FakeSess([FakeIO("det_map")], outputs=[[[0.9, 0.9, 0.1, 0.1]]])
    old_decode, old_raw = bk.decode_raw, bk.raw_to_numpy
    try:
        bk.decode_raw = lambda *_a, **_k: b"raw"
        bk.raw_to_numpy = lambda *_a, **_k: "tensor"
        tr_pad = bk.run_text_ratio(
            fake_rec, None, {"size": 32, "fit": "pad_square",
                             "resample": "bilinear", "threshold": 0.3}, card)
        check("640 pad_square text ratio rescales by non-padding content fraction",
              tr_pad == 1.0, str(tr_pad))
    finally:
        bk.decode_raw, bk.raw_to_numpy = old_decode, old_raw
    check("640 decode_raw refuses a missing file",
          _raises(lambda: bk.decode_raw(os.path.join(work, "no.png"), 32)))
    # Odd dimensions (PNG always; JPEG yuvj420p via Pillow when available).
    odd_png = os.path.join(work, "odd.png")
    r_odd = sh(FF + ["-f", "lavfi", "-i", "testsrc2=s=641x481",
                     "-frames:v", "1", odd_png])
    check("640 pad_square handles odd-dimension input",
          r_odd.returncode == 0
          and len(bk.decode_raw(odd_png, 32, fit="pad_square")) == 32 * 32 * 3)
    odd_ok = False
    try:
        from PIL import Image
        odd_jpg = os.path.join(work, "odd_yuvj420.jpg")
        Image.new("RGB", (641, 481), (180, 30, 30)).save(
            odd_jpg, "JPEG", quality=90)
        odd_ok = True
        dec = bk.decode_raw(odd_jpg, 32, fit="pad_square")
        check("640 pad_square handles odd-dimension 4:2:0 JPEG (format first)",
              len(dec) == 32 * 32 * 3)
    except ImportError:
        check("640 odd-dimension 4:2:0 JPEG check skipped (Pillow absent)", True)


def _raises(fn):
    try:
        fn()
    except Exception:  # noqa: BLE001
        return True
    return False


class FakeIO:
    def __init__(self, name):
        self.name = name


class FakeSess:
    def __init__(self, outputs_meta, outputs=None):
        self._outputs = outputs_meta
        self.outputs = outputs if outputs is not None else [None] * len(outputs_meta)
        self.returns = self.outputs

    def get_inputs(self):
        return [FakeIO("pixel_values")]

    def get_outputs(self):
        return self._outputs

    def run(self, _names, _feed):
        return self.returns


class _FakeOrt:
    def __init__(self, providers):
        self._providers = providers

    def get_available_providers(self):
        return list(self._providers)

    class SessionOptions:
        log_severity_level = 0

    class InferenceSession:
        def __init__(self, path, opts, providers=None):
            self._providers = list(providers or ["CPUExecutionProvider"])

        def get_providers(self):
            return list(self._providers)


def test_scoring_math_and_ranking():
    check("640 normalize_vec L2-normalises and refuses zero/NaN",
          abs(sum(v * v for v in bk.normalize_vec([3, 4])) - 1.0) < 1e-9
          and _raises(lambda: bk.normalize_vec([0, 0]))
          and _raises(lambda: bk.normalize_vec([float("nan"), 1])))
    check("640 cosine/softmax produce a probability distribution",
          abs(bk.cosine([1, 0], [1, 0]) - 1.0) < 1e-9
          and abs(sum(bk.softmax([1.0, 2.0, 3.0])) - 1.0) < 1e-9)
    vectors = {
        "keep": bk.normalize_vec([1, 0, 0]),
        "meme": bk.normalize_vec([0, 1, 0]),
        "card": bk.normalize_vec([0, 1, 0]),
        "ad": bk.normalize_vec([0, 0, 1]),
        "other": bk.normalize_vec([0.5, 0, 0.5]),
    }
    keep_probs = bk.zero_shot_probabilities([1, 0, 0], vectors)
    junk_probs = bk.zero_shot_probabilities([0, 1, 0], vectors)
    check("640 zero-shot keep image gets low junk_score; meme/card image high",
          bk.junk_score_from_probs(keep_probs) < 0.2
          and bk.junk_score_from_probs(junk_probs) > 0.8,
          str((bk.junk_score_from_probs(keep_probs),
               bk.junk_score_from_probs(junk_probs))))
    vf = os.path.join(HERE, "..", "skills", "media-declutter", "scripts",
                      "declutter_bakeoff_models.json")
    vec_path = os.path.join(tempfile.gettempdir(), "no-such-vectors.json")
    check("640 missing text-vector label is refused",
          _raises(lambda: bk.load_text_vectors(vec_path)))
    check("640 text_area_ratio computes fraction of probability map above threshold",
          bk.text_area_ratio([[[[0.9, 0.1], [0.8, 0.2]]]], 0.3) == 0.5
          and bk.text_area_ratio([[0.9, 0.1, 0.8, 0.2]], 0.3) == 0.5)
    check("640 text_area_ratio rescales for pad_square content fraction",
          bk.text_area_ratio([[0.9, 0.1, 0.8, 0.2]], 0.3, 0.25) == 1.0
          and bk.text_area_ratio([[0.9, 0.9, 0.9, 0.1]], 0.3, 0.5) == 1.0
          and _raises(lambda: bk.text_area_ratio([0.5], 0.3, 0.0)))
    check("640 pick_output_index selects projected embedding over hidden state",
          bk.pick_output_index(FakeSess([FakeIO("last_hidden_state"),
                                         FakeIO("image_embeds")]),
                               ("image_embeds", "embedding")) == 1
          and bk.pick_output_index(FakeSess([FakeIO("logits")]),
                                   ("image_embeds",)) == 0
          and _raises(lambda: bk.pick_output_index(
              FakeSess([FakeIO("last_hidden_state")]), ("image_embeds",),
              required=True))
          and bk.find_named_output(FakeSess([FakeIO("a"), FakeIO("b")]), "b") == 1
          and _raises(lambda: bk.find_named_output(
              FakeSess([FakeIO("a")]), "b")))
    fake = FakeSess([FakeIO("last_hidden_state"), FakeIO("image_embeds")],
                    outputs=[[[9.0, 9.0]], [[3.0, 4.0]]])
    old_decode, old_raw = bk.decode_raw, bk.raw_to_numpy
    try:
        bk.decode_raw = lambda *_a, **_k: b"x"
        bk.raw_to_numpy = lambda *_a, **_k: "tensor"
        emb = bk.run_embedding(fake, None, {"size": 32, "fit": "center_crop",
                                            "resample": "bilinear"}, "x.jpg")
        check("640 run_embedding uses the selected embedding output tensor",
              len(emb) == 2 and abs(emb[0] - 0.6) < 1e-9
              and abs(emb[1] - 0.8) < 1e-9, str(emb))
        fake._outputs = [FakeIO("det_map")]
        fake.returns = [[[0.9, 0.1, 0.8, 0.2]]]
        tr = bk.run_text_ratio(fake, None,
                               {"size": 32, "fit": "stretch",
                                "resample": "bilinear", "threshold": 0.3}, "x.jpg")
        check("640 run_text_ratio uses the detector output map", tr == 0.5, str(tr))
    finally:
        bk.decode_raw, bk.raw_to_numpy = old_decode, old_raw
    # Fake onnxruntime module: load_session resolves CPU and refuses fake GPU.
    fake_ort = _FakeOrt(["CPUExecutionProvider"])
    old_mod = sys.modules.get("onnxruntime")
    sys.modules["onnxruntime"] = fake_ort
    try:
        sess, used, actual = bk.load_session("fake.onnx", "cpu")
        check("640 load_session reads back the CPU provider from a fake ORT",
              used == "cpu" and actual == ["CPUExecutionProvider"]
              and sess is not None)
        check("640 load_session refuses a requested GPU provider not present",
              _raises(lambda: bk.load_session("fake.onnx", "cuda")))
    finally:
        if old_mod is None:
            sys.modules.pop("onnxruntime", None)
        else:
            sys.modules["onnxruntime"] = old_mod
    check("640 combined_score weights zero-shot and text ratio",
          bk.combined_score(0.8, 0.2, 0.5) == 0.5
          and bk.combined_score(0.8, 0.2, 1.0) == 0.8
          and _raises(lambda: bk.combined_score(0.5, 0.5, 2.0)))
    check("640 cues_score maps scan classes to a sortable baseline",
          bk.cues_score({"class": "junk-candidate"}) == 1.0
          and bk.cues_score({"class": "review"}) == 0.5
          and bk.cues_score({"class": "keep"}) == 0.0)
    labels = [True, True, False, False]
    check("640 ROC AUC perfect ranking is 1.0",
          bk.roc_auc(labels, [0.9, 0.4, 0.3, 0.1]) == 1.0)
    overlap = [0.9, 0.4, 0.5, 0.1]  # one keeper sits between the two junk scores
    ra = bk.recall_at_fpr(labels, overlap, max_fpr=0.0)
    check("640 recall_at_fpr(0) catches the top junk only without keeper FP",
          ra["found"] and ra["recall"] == 0.5
          and ra["false_flag_rate"] == 0.0, str(ra))
    rb = bk.recall_at_fpr(labels, overlap, max_fpr=0.5)
    check("640 recall_at_fpr(0.5) reaches full junk recall",
          rb["found"] and rb["recall"] == 1.0
          and rb["false_flag_rate"] == 0.5, str(rb))
    fr = bk.fpr_at_recall(labels, overlap, floor=0.95)
    check("640 fpr_at_recall(0.95) reports the needed keeper false-flag rate",
          fr["found"] and fr["false_flag_rate"] == 0.5, str(fr))
    check("640 resolve_provider never fakes an unavailable GPU",
          bk.resolve_provider("cpu", ["CPUExecutionProvider"])[1] == "cpu"
          and _raises(lambda: bk.resolve_provider("cuda", ["CPUExecutionProvider"]))
          and bk.resolve_provider("cuda", ["CUDAExecutionProvider",
                                           "CPUExecutionProvider"])[1] == "cuda")


def test_mock_cli_and_independence(work):
    lib = os.path.join(work, "lib_mock")
    # Two near-duplicates (same synthetic pattern) plus two distinct images.
    k1 = img(os.path.join(lib, "keep_dup_a.jpg"), "blue")
    k2 = os.path.join(lib, "keep_dup_b.jpg")
    r = sh(FF + ["-f", "lavfi", "-i", "color=blue:size=64x48",
                 "-frames:v", "1", "-q:v", "20", k2])
    assert r.returncode == 0, r.stderr
    m1 = img(os.path.join(lib, "meme_a.jpg"), "red")
    m2 = img(os.path.join(lib, "ad_b.jpg"), "green")
    labels = os.path.join(work, "labels.csv")
    with open(labels, "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["path", "label", "class", "subclass", "reasons"])
        w.writerow([k1, "keep", "keep", "", ""])
        w.writerow([k2, "keep", "review", "screenshot", "useful_name_hint:x"])
        w.writerow([m1, "junk", "junk-candidate", "card/meme",
                    "usercomment_screenshot"])
        w.writerow([m2, "junk", "review", "screenshot", "usercomment_screenshot"])
    vectors = {"keep": [1, 0, 0], "meme": [0, 1, 0], "card": [0.2, 0.8, 0],
               "ad": [0, 0.1, 0.9], "other": [0.5, 0.5, 0]}
    mock = write_json(os.path.join(work, "mock.json"), {
        "vectors": vectors,
        "embeddings": {k1: [1, 0, 0], k2: [0.95, 0.05, 0],
                       m1: [0, 1, 0], m2: [0.1, 0, 0.9]},
        "text_ratio": {k1: 0.0, k2: 0.4, m1: 0.5, m2: 0.9},
    })
    scores_out = os.path.join(work, "scores.csv")
    r = sh([sys.executable, "-I", BAKEOFF, "--mock", mock, "--labels", labels,
            "--json", "--phash", "--scores-out", scores_out], env=env_for(work))
    check("640 mock bakeoff CLI exits 0 (no download, no numpy needed)",
          r.returncode == 0, r.stderr[-500:])
    if r.returncode != 0:
        return
    rep = json.loads(r.stdout)
    check("640 mock report compares cues, zero-shot and zero-shot+text ratio",
          set(rep["metrics"]["modes"]) == {"cues", "zero_shot",
                                           "zero_shot+text_ratio"}
          and all(v["auc"] is not None for v in rep["metrics"]["modes"].values()),
          str(rep["metrics"]["modes"]))
    check("640 mock report carries no paths or names (P12)",
          all(tok not in r.stdout for tok in ("lib_mock", "keep_dup", "meme_a",
                                              "ad_b", work))
          and "junk_score only sorts" in rep["metrics"]["note"])
    check("640 mock report marks junk_score sorting-only and no propagation",
          "never writes labels" in rep["note"]
          and "no label is propagated" in rep["note"])
    check("640 phash diagnostics report group count without propagating labels",
          rep["near_duplicate_groups"]["groups"] >= 2
          and "nothing propagated" in rep["near_duplicate_groups"]["note"])
    srows = list(csv.DictReader(open(scores_out, newline="", encoding="utf-8")))
    by_base = {os.path.basename(row["path"]): row for row in srows}
    check("640 private scores CSV has score columns and no label column",
          list(srows[0].keys()) == ["path", "cues", "zero_shot", "text_ratio",
                                    "combined"]
          and "label" not in srows[0], str(list(srows[0].keys())))
    check("640 near-duplicate pair keeps independent scores (no group averaging)",
          by_base["keep_dup_a.jpg"]["combined"] != by_base["keep_dup_b.jpg"]["combined"],
          str((by_base["keep_dup_a.jpg"], by_base["keep_dup_b.jpg"])))
    # alpha knobs change combined only, zero-shot unchanged.
    r_a1 = sh([sys.executable, "-I", BAKEOFF, "--mock", mock, "--labels", labels,
               "--alpha", "1.0", "--modes", "zero_shot,zero_shot+text_ratio",
               "--scores-out", scores_out + ".a1"], env=env_for(work))
    r_a0 = sh([sys.executable, "-I", BAKEOFF, "--mock", mock, "--labels", labels,
               "--alpha", "0.0", "--modes", "zero_shot,zero_shot+text_ratio",
               "--scores-out", scores_out + ".a0"], env=env_for(work))
    check("640 alpha flows drive combined score only",
          r_a1.returncode == 0 and r_a0.returncode == 0)
    if r_a1.returncode == 0 and r_a0.returncode == 0:
        a1 = {os.path.basename(x["path"]): x for x in csv.DictReader(
            open(scores_out + ".a1", newline="", encoding="utf-8"))}
        a0 = {os.path.basename(x["path"]): x for x in csv.DictReader(
            open(scores_out + ".a0", newline="", encoding="utf-8"))}
        check("640 alpha=1 combined equals zero_shot; alpha=0 equals text_ratio",
              a1["meme_a.jpg"]["combined"] == a1["meme_a.jpg"]["zero_shot"]
              and a0["ad_b.jpg"]["combined"] == a0["ad_b.jpg"]["text_ratio"],
              str((a1["meme_a.jpg"], a0["ad_b.jpg"])))
    # cues-only mock does not require embeddings/vectors.
    mock_cues = write_json(os.path.join(work, "mock_cues.json"), {})
    rc = sh([sys.executable, "-I", BAKEOFF, "--mock", mock_cues, "--labels",
             labels, "--modes", "cues", "--json"], env=env_for(work))
    check("640 cues-only mode runs without embeddings or vectors",
          rc.returncode == 0 and "cues" in rc.stdout, rc.stderr[-300:])
    # Missing text ratio for combined mode -> exit 1.
    bad_mock = write_json(os.path.join(work, "bad_mock.json"),
                          {"vectors": vectors, "embeddings": {}, "text_ratio": {}})
    r_missing = sh([sys.executable, "-I", BAKEOFF, "--mock", bad_mock,
                    "--labels", labels, "--modes", "zero_shot+text_ratio"],
                   env=env_for(work))
    check("640 missing mock embeddings/text_ratio refused (exit 1)",
          r_missing.returncode == 1, r_missing.stderr[-300:])
    # One bad item is skipped and counted; report still produced (no abort).
    partial_mock = write_json(os.path.join(work, "partial_mock.json"), {
        "vectors": vectors,
        "embeddings": {k1: [1, 0, 0]},
    })
    partial_labels = os.path.join(work, "partial_labels.csv")
    with open(partial_labels, "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["path", "label", "class", "subclass", "reasons"])
        w.writerow([k1, "keep", "keep", "", ""])
        w.writerow([m1, "junk", "junk-candidate", "card/meme", "x"])
    r_part = sh([sys.executable, "-I", BAKEOFF, "--mock", partial_mock,
                 "--labels", partial_labels, "--modes", "cues,zero_shot",
                 "--json"], env=env_for(work))
    ok_part = r_part.returncode == 0
    if ok_part:
        rp = json.loads(r_part.stdout)
        ok_part = (rp["skipped_items"] == 1 and rp["sample"]["n"] == 1
                   and rp["sample"]["skipped"] == 1
                   and rp.get("skipped_by_reason", {}).get("mock_missing") == 1
                   and "meme_a" not in r_part.stdout)
    check("640 one unscorable item is skipped/counted without aborting report",
          ok_part, (r_part.stdout or r_part.stderr)[-300:])
    # Duplicate labels refused.
    dup_labels = os.path.join(work, "dup_labels640.csv")
    with open(dup_labels, "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["path", "label", "class", "subclass", "reasons"])
        w.writerow([k1, "keep", "keep", "", ""])
        w.writerow([k1, "junk", "review", "", "x"])
    r_dup = sh([sys.executable, "-I", BAKEOFF, "--mock", mock,
                "--labels", dup_labels, "--json"], env=env_for(work))
    check("640 duplicate labelled path refused (exit 1)",
          r_dup.returncode == 1 and "repeats a path" in r_dup.stderr,
          r_dup.stderr[-300:])
    # Missing class -> cues mode unavailable instead of mixing 0.0 with keep.
    noclass_labels = os.path.join(work, "noclass_labels.csv")
    with open(noclass_labels, "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["path", "label", "class", "subclass", "reasons"])
        w.writerow([k1, "keep", "", "", ""])
        w.writerow([m1, "junk", "", "", ""])
    r_nc = sh([sys.executable, "-I", BAKEOFF, "--mock", mock,
               "--labels", noclass_labels, "--modes", "cues,zero_shot",
               "--json"], env=env_for(work))
    ok_nc = r_nc.returncode == 0
    if ok_nc:
        rnc = json.loads(r_nc.stdout)
        ok_nc = ("cues" not in rnc["metrics"]["modes"]
                 and "cues" in (rnc.get("mode_notes") or {}))
    check("640 cues mode omitted with note when items have no class",
          ok_nc, (r_nc.stdout or r_nc.stderr)[-300:])
    # Output path errors are clean exit 1 (no traceback).
    r_outdir = sh([sys.executable, "-I", BAKEOFF, "--mock", mock, "--labels",
                   labels, "--out", work], env=env_for(work))
    check("640 bakeoff --out directory exits cleanly (1, no traceback)",
          r_outdir.returncode == 1 and "Traceback" not in r_outdir.stderr,
          r_outdir.stderr[-300:])
    # Option off / opt-in CLI and exit codes.
    r_usage = sh([sys.executable, "-I", BAKEOFF], env=env_for(work))
    check("640 bakeoff with no --model/--mock is a usage error (exit 2)",
          r_usage.returncode == 2, str(r_usage.returncode))
    r_conflict = sh([sys.executable, "-I", BAKEOFF, "--mock", mock, "--labels",
                     labels, "--pad-square", "--fit", "center_crop"],
                    env=env_for(work))
    check("640 conflicting --pad-square and --fit is usage error (exit 2)",
          r_conflict.returncode == 2, str(r_conflict.returncode))
    r_unknown = sh([sys.executable, "-I", BAKEOFF, "--model", "nope",
                    "--paths", labels], env=env_for(work))
    check("640 unknown model exits 1", r_unknown.returncode == 1)
    src = open(BAKEOFF, encoding="utf-8").read()
    bad = [tok for tok in ("urllib", "socket", "http.client", "requests", "ftplib")
           if any(ln.strip().startswith(("import " + tok, "from " + tok))
                  for ln in src.splitlines())]
    check("640 bakeoff script imports no network module", not bad, str(bad))
    scan_src = open(SCANNER, encoding="utf-8").read()
    check("640 scanned default path never references bakeoff/models",
          "declutter_bakeoff" not in scan_src
          and "declutter_fetch_models" not in scan_src
          and "onnxruntime" not in scan_src)


def run_all():
    work = tempfile.mkdtemp(prefix="declutter-bakeoff640-")
    try:
        test_registry_and_docs()
        test_cli_list_and_no_weights_message(work)
        test_fetch_consent_verify_and_download(work)
        test_pad_square_vs_center_crop(work)
        test_scoring_math_and_ranking()
        test_mock_cli_and_independence(work)
    finally:
        shutil.rmtree(work, ignore_errors=True)
    print("\n%d checks, %d failed" % (PASSED + len(FAILED), len(FAILED)))
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(run_all())
