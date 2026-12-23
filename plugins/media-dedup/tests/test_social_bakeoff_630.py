#!/usr/bin/env python3
"""SOCIAL-STAMP-MODEL-BAKEOFF (#630): opt-in read-only social bakeoff harness.

Fail-before: on the pre-#630 tree `scripts/social_bakeoff.py` and
`scripts/social_bakeoff_models.json` do not exist.

All checks are mock-model / synthetic-fixture only: no weights are downloaded,
no user media is read and nothing is written inside the scanned library.
The real Tesseract binary is optional; the OCR scorer is exercised with a
monkeypatched text reader so CI stays free of model downloads.

Run: python3 -I plugins/media-dedup/tests/test_social_bakeoff_630.py
"""
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPTS = os.path.normpath(os.path.join(HERE, os.pardir, "skills", "media-dedup", "scripts"))
SKILL = os.path.normpath(os.path.join(HERE, os.pardir, "skills", "media-dedup"))
REFS = os.path.join(SKILL, "references")
BAKEOFF = os.path.join(SCRIPTS, "social_bakeoff.py")
REGISTRY = os.path.join(SCRIPTS, "social_bakeoff_models.json")
CATALOG = os.path.join(REFS, "social_stamps.json")
FF = ["ffmpeg", "-nostdin", "-hide_banner", "-v", "error", "-y"]

sys.path.insert(0, SCRIPTS)
try:
    import social_bakeoff as sb  # noqa: E402
    SB_ERR = None
except Exception as exc:  # noqa: BLE001
    sb = None
    SB_ERR = repr(exc)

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


def run(cmd):
    return subprocess.run(cmd, capture_output=True, text=True)


def sha(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        h.update(fh.read())
    return h.hexdigest()


def make_plan(tmp, items):
    lib = os.path.join(tmp, "lib")
    plan_dir = os.path.join(tmp, "plan")
    os.makedirs(lib, exist_ok=True)
    os.makedirs(plan_dir, exist_ok=True)
    files = []
    for name, tier, platform in items:
        p = os.path.join(lib, name)
        with open(p, "wb") as fh:
            fh.write(b"synthetic-" + name.encode("utf-8"))
        files.append({
            "path": p, "size": os.path.getsize(p), "mtime_ns": 0,
            "sha256": sha(p), "tier": tier, "platform": platform,
            "action": "quarantine" if tier == "confirmed" else "review",
            "reason": "synthetic fixture", "evidence": "synthetic",
            "sidecars": [], "width": 360, "height": 640, "duration": 4.0,
        })
    plan = {
        "version": 1, "created": "2026-12-23T00:00:00", "catalog_version": 1,
        "roots": [lib], "quarantine": None, "options": {},
        "stats": {}, "tool_versions": {}, "files": files,
    }
    plan_path = os.path.join(plan_dir, "social_plan.json")
    with open(plan_path, "w", encoding="utf-8") as fh:
        json.dump(plan, fh, indent=1, sort_keys=True)
    with open(os.path.join(plan_dir, "summary.txt"), "w", encoding="utf-8") as fh:
        fh.write("synthetic summary\n")
    return plan_dir, plan_path, lib


def make_registry(tmp, names):
    entries = []
    for name in names:
        entries.append({
            "name": name, "role": "mock-test", "default": False,
            "status": "ready", "backend": "mock", "local": True,
            "filename": None, "urls": [], "sha256": None, "size": None,
            "licence": "MIT (synthetic mock, no weights)",
            "disclosure": "mock model for tests",
            "preprocess": {"kind": "mock"},
        })
    path = os.path.join(tmp, "models.json")
    with open(path, "w", encoding="utf-8") as fh:
        json.dump({"models": entries}, fh, indent=1, sort_keys=True)
    return path


def test_registry():
    check("630 bakeoff runner exists (fail-before: missing)", os.path.isfile(BAKEOFF))
    check("630 bakeoff registry exists (fail-before: missing)", os.path.isfile(REGISTRY))
    if not (os.path.isfile(BAKEOFF) and os.path.isfile(REGISTRY)):
        return
    entries = {m["name"]: m for m in sb.load_registry(REGISTRY)}
    check("630 registry carries the tesseract local baseline and PP-OCRv5 ONNX pair",
          {"tesseract-local-ocr", "pp-ocrv5-mobile-det-onnx",
           "pp-ocrv5-mobile-rec-onnx"} <= set(entries), str(sorted(entries)))
    for name in sorted(entries):
        check("630 %s is never a default" % name,
              entries[name].get("default") is False)
    for name in ("pp-ocrv5-mobile-det-onnx", "pp-ocrv5-mobile-rec-onnx"):
        e = entries[name]
        urls = e.get("urls") or []
        check("630 %s is pinned by commit URL + SHA-256 + size + Apache-2.0" % name,
              bool(e.get("sha256")) and len(e["sha256"]) == 64
              and isinstance(e.get("size"), int) and e["size"] > 0
              and "Apache-2.0" in e.get("licence", "")
              and bool(urls) and all("/resolve/" in u and "/resolve/main/" not in u for u in urls)
              and isinstance(e.get("preprocess"), dict) and e["preprocess"],
              str({k: e.get(k) for k in ("sha256", "size", "licence", "urls")}))
    check("630 AGPL ONNX candidate is flagged isolated-evaluation-only",
          entries.get("ayan4m1-yolo11-watermark-onnx", {}).get("status")
          == "isolated-evaluation-only"
          and "AGPL-3.0" in entries["ayan4m1-yolo11-watermark-onnx"].get("licence", ""))
    check("630 unlicensed pddlyp candidate is rejected-license",
          entries.get("pddlyp-dcd-watermark", {}).get("status") == "rejected-license")
    check("630 TikTok/corzent .pt candidates are not runnable (requires-export)",
          entries.get("beanyzoldyck-tiktok-watermark-yolo", {}).get("status") == "requires-export"
          and entries.get("corzent-yolo11x-watermark", {}).get("status") == "requires-export")
    check("630 tesseract baseline is local (no download/pin required)",
          entries["tesseract-local-ocr"].get("local") is True
          and entries["tesseract-local-ocr"].get("backend") == "tesseract")
    # no weights in the repo / skill tree
    found = []
    for dirpath, _dirs, files in os.walk(os.path.join(os.path.dirname(SKILL), os.pardir)):
        if os.sep + ".git" in dirpath:
            continue
        for f in files:
            if f.endswith((".onnx", ".pt", ".pth", ".bin", ".safetensors")):
                found.append(os.path.join(dirpath, f))
    check("630 no model weights are bundled in the plugin tree", not found, str(found))


def test_quorum_and_buckets():
    check("630 quorum is ceil(0.75*N) for N>=2 and single never claims quorum",
          sb.quorum_needed(1) == 1 and sb.quorum_needed(2) == 2
          and sb.quorum_needed(3) == 3 and sb.quorum_needed(4) == 3
          and sb.quorum_needed(5) == 4)
    stamp = ["stamp"] * 4
    clean = ["clean"] * 4
    b = sb.bucket_for(stamp, 4)
    check("630 4/4 stamp -> likely_stamp with quorum",
          b["bucket"] == "likely_stamp" and b["quorum_met"] is True and b["needed"] == 3)
    b = sb.bucket_for(["stamp", "stamp", "stamp", "clean"], 4)
    check("630 3/4 stamp -> likely_stamp (75% quorum)",
          b["bucket"] == "likely_stamp" and b["quorum_met"] is True and b["stamp"] == 3)
    b = sb.bucket_for(["stamp", "stamp", "clean", "clean"], 4)
    check("630 2/4 stamp -> split (no quorum)",
          b["bucket"] == "split" and b["quorum_met"] is False)
    b = sb.bucket_for(clean, 4)
    check("630 4/4 clean -> likely_clean (advisory reduction)",
          b["bucket"] == "likely_clean" and b["quorum_met"] is True)
    b = sb.bucket_for(["stamp", "stamp", "clean"], 3)
    check("630 2/3 stamp -> split (quorum for 3 is 3)",
          b["bucket"] == "split" and b["needed"] == 3 and b["quorum_met"] is False)
    b = sb.bucket_for(["stamp"], 1)
    check("630 single model -> single bucket, quorum_met False (never pretends quorum)",
          b["bucket"] == "single" and b["quorum_met"] is False and b["stamp"] == 1)
    b = sb.bucket_for([], 0)
    check("630 no votes -> unscored", b["bucket"] == "unscored" and b["quorum_met"] is False)


def test_uncertain_only_and_confirmed_untouched():
    tmp = tempfile.mkdtemp(prefix="sb630_")
    try:
        plan_dir, plan_path, lib = make_plan(tmp, [
            ("likely_single.mp4", "likely", "tiktok"),
            ("confirmed_stamp.mp4", "confirmed", "tiktok"),
            ("likely_kwai.mp4", "likely", "kwai"),
        ])
        with open(plan_path, "rb") as fh:
            before_plan = fh.read()
        before_lib = {f: sha(os.path.join(lib, f)) for f in os.listdir(lib)}
        entries = [{"name": "m1", "status": "ready", "local": True}]
        reg = make_registry(tmp, ["m1"])
        out = os.path.join(tmp, "out")
        seen = []

        def factory(entry):
            def score(item):
                seen.append(os.path.basename(item["path"]))
                return {"vote": "stamp", "platform": item["platform"], "score": 1.0}
            return score

        report = sb.run_bakeoff(plan_path, ["m1"], out, registry_path=reg,
                                scorer_factory=factory, resume=True)
        check("630 single model scopes likely rows as single (no quorum claimed)",
              sorted(seen) == ["likely_kwai.mp4", "likely_single.mp4"]
              and report["uncertain_input"] == 2 and report["confirmed_skipped"] == 1,
              str(seen) + " " + str(report))
        check("630 confirmed items demoted: 0 by construction",
              report.get("confirmed_demoted") == 0
              and report["buckets"].get("single") == 2)
        check("630 plan, summary and library bytes unchanged (read-only)",
              open(plan_path, "rb").read() == before_plan
              and {f: sha(os.path.join(lib, f)) for f in os.listdir(lib)} == before_lib)
        rj = json.load(open(os.path.join(out, "social_bakeoff.json"), encoding="utf-8"))
        raw = json.dumps(rj)
        check("630 report carries aggregate counts only, no paths or file names",
              lib not in raw and "likely_single" not in raw
              and "confirmed_stamp" not in raw and rj.get("label_metrics", "").startswith("pending"))
        check("630 out inside a scanned root is refused",
              _raises(sb.run_bakeoff, plan_path, ["m1"], os.path.join(lib, "out"),
                      registry_path=reg, scorer_factory=factory))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def _raises(fn, *args, **kwargs):
    try:
        fn(*args, **kwargs)
    except (ValueError, RuntimeError, OSError):
        return True
    return False


def test_quorum_3_of_4_end_to_end():
    tmp = tempfile.mkdtemp(prefix="sb630q_")
    try:
        plan_dir, plan_path, lib = make_plan(tmp, [("likely_a.mp4", "likely", "tiktok")])
        names = ["m1", "m2", "m3", "m4"]
        reg = make_registry(tmp, names)
        votes = {"m1": "stamp", "m2": "stamp", "m3": "stamp", "m4": "clean"}
        out = os.path.join(tmp, "out")

        def factory(entry):
            return lambda item: {"vote": votes[entry["name"]],
                                 "platform": "tiktok" if votes[entry["name"]] == "stamp" else None,
                                 "score": 1.0 if votes[entry["name"]] == "stamp" else 0.0}

        report = sb.run_bakeoff(plan_path, names, out, registry_path=reg,
                                scorer_factory=factory, resume=True)
        check("630 4 mock models with 3 stamp / 1 clean -> likely_stamp (quorum 3)",
              report["buckets"]["likely_stamp"] == 1
              and report["models"][0]["name"] == "m1"
              and len(report["models"]) == 4,
              str(report))
        # 2 of 4 -> split
        votes.update({"m2": "clean"})
        out2 = os.path.join(tmp, "out2")
        report2 = sb.run_bakeoff(plan_path, names, out2, registry_path=reg,
                                 scorer_factory=factory, resume=True)
        check("630 2/4 votes -> split", report2["buckets"]["split"] == 1)
        # single model does not claim quorum
        out3 = os.path.join(tmp, "out3")
        report3 = sb.run_bakeoff(plan_path, ["m1"], out3, registry_path=reg,
                                 scorer_factory=factory, resume=True)
        check("630 single model reports single, not a quorum bucket",
              report3["buckets"]["single"] == 1
              and report3["buckets"]["likely_stamp"] == 0)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_journal_resume_and_truncated_line():
    tmp = tempfile.mkdtemp(prefix="sb630r_")
    try:
        plan_dir, plan_path, lib = make_plan(tmp, [("likely_a.mp4", "likely", "tiktok")])
        reg = make_registry(tmp, ["m1"])
        out = os.path.join(tmp, "out")
        calls = []

        def factory(entry):
            def score(item):
                calls.append(1)
                return {"vote": "clean", "platform": None, "score": 0.0}
            return score

        r1 = sb.run_bakeoff(plan_path, ["m1"], out, registry_path=reg,
                            scorer_factory=factory, resume=True)
        r2 = sb.run_bakeoff(plan_path, ["m1"], out, registry_path=reg,
                            scorer_factory=factory, resume=True)
        jpath = os.path.join(out, "bakeoff-m1.jsonl")
        check("630 journal resumes without rescoring finished items",
              len(calls) == 1 and os.path.isfile(jpath)
              and r2["resumed"] >= 1, "calls=%d r1=%s" % (len(calls), r1))
        with open(jpath, "a", encoding="utf-8") as fh:
            fh.write('{"key": "truncated')
        r3 = sb.run_bakeoff(plan_path, ["m1"], out, registry_path=reg,
                            scorer_factory=factory, resume=True)
        check("630 truncated trailing journal line is tolerated on resume",
              len(calls) == 1 and r3["uncertain_input"] == 1)
        r4 = sb.run_bakeoff(plan_path, ["m1"], out, registry_path=reg,
                            scorer_factory=factory, resume=False)
        check("630 --no-resume rescores everything", len(calls) == 2 and not r4["resumed"])
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_option_off_and_usage():
    tmp = tempfile.mkdtemp(prefix="sb630o_")
    try:
        plan_dir, plan_path, lib = make_plan(tmp, [("likely_a.mp4", "likely", "tiktok")])
        before = sha(plan_path)
        r = run([sys.executable, "-I", BAKEOFF, "--plan", plan_dir])
        check("630 missing --model(s) is a usage error and changes nothing",
              r.returncode == 2 and not os.path.exists(os.path.join(plan_dir, "social_bakeoff"))
              and sha(plan_path) == before)
        r = run([sys.executable, "-I", BAKEOFF, "--list"])
        check("630 --list exits 0 and writes no plan output",
              r.returncode == 0 and "tesseract-local-ocr" in r.stdout
              and "pp-ocrv5-mobile-det-onnx" in r.stdout
              and not os.path.exists(os.path.join(plan_dir, "social_bakeoff")))
        r = run([sys.executable, "-I", BAKEOFF, "--help"])
        check("630 --help works", r.returncode == 0 and "social_bakeoff" in r.stdout)
        # non-ready model is refused before touching anything
        r = run([sys.executable, "-I", BAKEOFF, "--plan", plan_dir,
                 "--out", os.path.join(tmp, "out"), "--models", "ayan4m1-yolo11-watermark-onnx"])
        check("630 non-ready/AGPL-only model is refused without writing",
              r.returncode == 1 and not os.path.exists(os.path.join(tmp, "out"))
              and "AGPL" in (r.stdout + r.stderr))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_social_scan_outputs_unchanged_without_bakeoff():
    if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
        print("SKIP: ffmpeg/ffprobe missing for scan fingerprint check")
        return
    if not os.path.isfile(os.path.join(SCRIPTS, "social_scan.py")):
        return
    tmp = tempfile.mkdtemp(prefix="sb630g_")
    try:
        lib = os.path.join(tmp, "lib")
        os.makedirs(lib)
        clip = os.path.join(lib, "neutral.mp4")
        r = run(FF + ["-f", "lavfi", "-i", "testsrc2=s=360x640:d=1:r=25",
                      "-pix_fmt", "yuv420p", "-c:v", "mpeg4", "-q:v", "5",
                      "-fflags", "+bitexact", "-flags", "+bitexact", clip])
        assert r.returncode == 0, r.stderr
        out1 = os.path.join(tmp, "out1")
        env = dict(os.environ)
        env["MEDIA_DEDUP_NO_TESSERACT"] = "1"
        r = subprocess.run([sys.executable, "-I", os.path.join(SCRIPTS, "social_scan.py"),
                            lib, "--out", out1, "--min-age", "0", "--ocr", "off",
                            "--no-pixel", "--jobs", "1"],
                           capture_output=True, text=True, env=env)
        check("630 social_scan still runs unchanged (no bakeoff flag/behaviour)",
              r.returncode == 0, r.stderr[-500:])
        # The bakeoff harness is opt-in: importing/running it with a mock model
        # does not modify the scan outputs or the library.
        plan = json.load(open(os.path.join(out1, "social_plan.json"), encoding="utf-8"))
        plan["files"].append({
            "path": os.path.join(lib, "synthetic_likely.mp4"), "size": 1, "mtime_ns": 0,
            "sha256": "0" * 64, "tier": "likely", "platform": "tiktok",
            "action": "review", "reason": "synthetic", "evidence": "synthetic",
            "sidecars": [], "width": 360, "height": 640, "duration": 1.0,
        })
        with open(os.path.join(out1, "social_plan.json"), "w", encoding="utf-8") as fh:
            json.dump(plan, fh, indent=1, sort_keys=True)
        with open(os.path.join(lib, "synthetic_likely.mp4"), "wb") as fh:
            fh.write(b"x")
        snap = {f: sha(os.path.join(out1, f)) for f in os.listdir(out1) if os.path.isfile(os.path.join(out1, f))}
        snap.update({f: sha(os.path.join(lib, f)) for f in os.listdir(lib)})
        reg = make_registry(tmp, ["m1"])

        def factory(entry):
            return lambda item: {"vote": "clean", "platform": None, "score": 0.0}
        sb.run_bakeoff(os.path.join(out1, "social_plan.json"), ["m1"],
                       os.path.join(tmp, "bout"), registry_path=reg,
                       scorer_factory=factory, resume=True)
        check("630 bakeoff run leaves social_scan outputs and library byte-identical",
              {f: sha(os.path.join(out1, f)) for f in os.listdir(out1) if os.path.isfile(os.path.join(out1, f))}
              == {k: v for k, v in snap.items() if os.path.isfile(os.path.join(out1, k))}
              and {f: sha(os.path.join(lib, f)) for f in os.listdir(lib)}
              == {k: v for k, v in snap.items() if os.path.isfile(os.path.join(lib, k))})
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_ocr_scorer_and_crops():
    if sb is None:
        return
    # pure crop helper: synthetic frame with a bright block in the top-left
    w, h = 360, 640
    px = bytearray([20] * (w * h))
    for y in range(10, 50):
        for x in range(10, 110):
            px[y * w + x] = 250
    crops = sb.corner_crops_from_frame(bytes(px), w, h)
    check("630 corner crop builder returns the four corner crops with PGM headers",
          len(crops) == 4 and all(c["pgm"].startswith(b"P5\n") for c in crops)
          and {c["corner"] for c in crops} == {"top-left", "top-right", "bottom-left", "bottom-right"})
    tl = next(c for c in crops if c["corner"] == "top-left")
    head, _sep, body = tl["pgm"].partition(b"\n")
    # easiest concrete check: PGM contains inverted (dark) pixels for the bright block
    check("630 bright text is mapped dark on a white crop", min(body) == 0 and max(body) == 255)
    if sb is None:
        return
    orig = sb.ocr_pgm_bytes
    fake_crops = [{"t": 0.0, "corner": "top-left", "pgm": tl["pgm"]}]
    cat = sb._load_catalog()
    try:
        sb.ocr_pgm_bytes = lambda pgm, psms=None, timeout=60: "TikTok"
        res = sb.score_tesseract({"name": "t"}, {"path": "/x"}, cat, crops=fake_crops)
        check("630 tesseract scorer votes stamp + platform on a literal wordmark",
              res["vote"] == "stamp" and res["platform"] == "tiktok")
        sb.ocr_pgm_bytes = lambda pgm, psms=None, timeout=60: "Follow me on TikTok"
        res = sb.score_tesseract({"name": "t"}, {"path": "/x"}, cat, crops=fake_crops)
        check("630 overlay caption mentioning a network is the documented OCR false-positive risk",
              res["vote"] == "stamp" and res["platform"] == "tiktok")
        sb.ocr_pgm_bytes = lambda pgm, psms=None, timeout=60: "sunset at the beach"
        res = sb.score_tesseract({"name": "t"}, {"path": "/x"}, cat, crops=fake_crops)
        check("630 non-network text -> clean vote, unknown/None platform",
              res["vote"] == "clean" and res["platform"] is None)
        sb.ocr_pgm_bytes = lambda pgm, psms=None, timeout=60: "@someuser"
        res = sb.score_tesseract({"name": "t"}, {"path": "/x"}, cat, crops=fake_crops)
        check("630 bare @handle does not name a platform", res["vote"] == "clean")
    finally:
        sb.ocr_pgm_bytes = orig
    # optional real crop extraction on a synthetic video
    if shutil.which("ffmpeg") and shutil.which("ffprobe"):
        tmp = tempfile.mkdtemp(prefix="sb630c_")
        try:
            clip = os.path.join(tmp, "c.mp4")
            r = run(FF + ["-f", "lavfi", "-i", "testsrc2=s=360x640:d=1:r=25",
                          "-pix_fmt", "yuv420p", "-c:v", "mpeg4", "-q:v", "5", clip])
            if r.returncode == 0:
                crops = sb.extract_corner_crops(
                    {"path": clip, "duration": 1.0, "width": 360, "height": 640},
                    max_frames=2)
                check("630 synthetic video yields 2 frames x 4 corner crops",
                      len(crops) == 8 and all(c["pgm"].startswith(b"P5\n") for c in crops))
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


def main():
    print("social bakeoff #630 tests")
    if sb is None:
        print("module import failed: %s" % SB_ERR)
    for fn in (test_registry, test_quorum_and_buckets,
               test_uncertain_only_and_confirmed_untouched,
               test_quorum_3_of_4_end_to_end,
               test_journal_resume_and_truncated_line,
               test_option_off_and_usage,
               test_social_scan_outputs_unchanged_without_bakeoff,
               test_ocr_scorer_and_crops):
        try:
            fn()
        except Exception as exc:  # noqa: BLE001
            check("%s crashed" % fn.__name__, False, repr(exc))
    print("\n%d passed, %d failed" % (PASSED, len(FAILED)))
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
