#!/usr/bin/env python3
"""SENS-TIEBREAK + SENS-MODEL-MARQO (#621 #623): opt-in extra review passes.

Fail-before: on the pre-#621/#623 tree `scripts/tiebreak.py` does not exist,
`bakeoff_models.json` has no `resize_filter`, `bakeoff.py` has no Catmull-Rom
path, `scan.write_outputs` has no tiebreak columns, and `review_app.py` /
`review_ui.py` have no bucket ordering or `/api/vote_bucket` endpoints.

CI-safe: all main checks use the `--mock` seam (no weight download, no numpy or
onnxruntime needed). Synthetic ffmpeg fixtures only; the owner's library is
never touched. Optional real-weight checks skip when Marqo is not cached.

Run: python3 -I plugins/media-sensitive/tests/test_tiebreak_621_623.py
"""
import csv
import hashlib
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import urllib.error
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
PLUGIN = os.path.dirname(HERE)
REPO = os.path.dirname(os.path.dirname(PLUGIN))
SCRIPTS = os.path.join(PLUGIN, "skills", "media-sensitive", "scripts")
SKILL = os.path.join(PLUGIN, "skills", "media-sensitive")
SCAN = os.path.join(SCRIPTS, "scan.py")
TIEBREAK = os.path.join(SCRIPTS, "tiebreak.py")
BAKEOFF = os.path.join(SCRIPTS, "bakeoff.py")
REGISTRY = os.path.join(SCRIPTS, "bakeoff_models.json")
DOC = os.path.join(SKILL, "references", "tiebreak-models.md")
sys.path.insert(0, SCRIPTS)
import bakeoff as bk  # noqa: E402
import fetch_models as fm  # noqa: E402
import frames as fr  # noqa: E402
import scan as sc  # noqa: E402

try:
    import tiebreak as tb  # noqa: E402
    TB_ERR = None
except Exception as exc:  # noqa: BLE001
    tb = None
    TB_ERR = repr(exc)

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


def vid(path, dur=2):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    r = sh(FF + ["-f", "lavfi", "-i", "testsrc2=size=96x64:rate=10:duration=%d" % dur,
                 "-c:v", "libx264", "-pix_fmt", "yuv420p", path])
    assert r.returncode == 0, r.stderr


def write_json(path, data):
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(data, fh)
    return path


def read_csv(path):
    with open(path, newline="", encoding="utf-8") as fh:
        return list(csv.DictReader(fh))


def scan_cmd(lib, out, mock):
    return [sys.executable, "-I", SCAN, lib, "--out", out, "--min-age", "0",
            "--cache", "", "--mock", mock, "--progress", "off"]


def make_review_lib(work, names=("r1.jpg", "r2.jpg", "r3.jpg")):
    lib = os.path.join(work, "lib")
    os.makedirs(lib, exist_ok=True)
    files = {}
    for n in names:
        img(os.path.join(lib, n))
        files[n] = {"det_core": 0.4, "second": 0.5}
    # one sensitive + one safe (must never be scored by an extra pass)
    img(os.path.join(lib, "s_sensitive.jpg"))
    files["s_sensitive.jpg"] = {"det_core": 0.8, "second": 0.7}
    img(os.path.join(lib, "s_safe.jpg"))
    files["s_safe.jpg"] = {"det_core": 0.02, "second": 0.05}
    mock = write_json(os.path.join(work, "scan_mock.json"), {"files": files})
    out = os.path.join(work, "scan_out")
    r = sh(scan_cmd(lib, out, mock))
    assert r.returncode == 0, r.stderr
    return lib, out


def clone_out(out, dst):
    shutil.copytree(out, dst)
    return dst


def tiebreak_cmd(out, model, mock, extra=()):
    return [sys.executable, "-I", TIEBREAK, "--out", out,
            "--tiebreak-model", model, "--mock", mock] + list(extra)


def tree(root):
    snap = []
    for d, dirs, files in os.walk(root):
        for n in sorted(dirs + files):
            p = os.path.join(d, n)
            st = os.stat(p)
            snap.append((os.path.relpath(p, root), st.st_size, st.st_mtime_ns))
    return sorted(snap)


def test_existence_and_docs():
    check("621 tiebreak.py exists (fail-before: missing)", os.path.isfile(TIEBREAK))
    check("621 tiebreak module imports (stdlib-only path)", tb is not None, TB_ERR)
    if tb is not None:
        for sym in ("bucket_from_score", "quorum_votes", "combine_votes",
                    "select_unit_frames", "evaluate_buckets", "run_pass",
                    "resolve_model", "compute_combined"):
            check("621 tiebreak exports %s" % sym, callable(getattr(tb, sym, None)))
    r = sh([sys.executable, "-I", TIEBREAK, "--help"])
    check("621 tiebreak --help exposes the opt-in flags",
          r.returncode == 0 and all(f in r.stdout for f in (
              "--tiebreak-model", "--tiebreak-quorum", "--tiebreak-safe-at",
              "--tiebreak-sensitive-at", "--tiebreak-max-frames", "--only-unsure",
              "--labels", "--no-resume", "--mock")),
          (r.stdout + r.stderr)[-400:])
    check("621 tiebreak doc exists", os.path.isfile(DOC))
    if os.path.isfile(DOC):
        text = open(DOC, encoding="utf-8").read()
        low = text.lower()
        check("621 doc states buckets are advisory, never tier/auto-clear",
              "advisory" in low and "never changes a tier" in low
              and "auto-clear" in low)
        check("621 doc states owner quorum ceil(0.75*N) and single-model no fake quorum",
              "ceil(0.75" in low and "3 of 4" in low and "4 of 4" in low
              and "one" in low and "single" in low and "no quorum is pretended" in low)
        check("623 doc documents Marqo catmullrom vs bilinear parity and what was not validated",
              "marqo" in low and "catmull" in low and "bilinear" in low
              and "not validated" in low and "timm" in low
              and "0.00455" in text and "resize_exact/catmullrom" in low)
    skill = open(os.path.join(SKILL, "SKILL.md"), encoding="utf-8").read()
    readme = open(os.path.join(PLUGIN, "README.md"), encoding="utf-8").read()
    check("621 SKILL.md and README mention tiebreak.py and the reference doc",
          "tiebreak.py" in skill and "tiebreak-models.md" in skill
          and "--tiebreak-model" in skill and "tiebreak.py" in readme
          and "tiebreak-models.md" in readme)
    check("621 tiebreak source has no network imports (local only)",
          "urllib" not in open(TIEBREAK, encoding="utf-8").read()
          and "requests" not in open(TIEBREAK, encoding="utf-8").read())


def test_pure_logic():
    if tb is None:
        return
    for score, want in ((0.0, "likely_safe"), (0.099, "likely_safe"),
                        (0.1, "unsure"), (0.5, "unsure"), (0.7999, "unsure"),
                        (0.8, "likely_sensitive"), (1.0, "likely_sensitive"),
                        (None, "unsure")):
        check("621 score %.4f -> %s" % (-1 if score is None else score, want),
              tb.bucket_from_score(score) == want, tb.bucket_from_score(score))
    check("621 custom cuts are honored",
          tb.bucket_from_score(0.4, 0.5, 0.7) == "likely_safe"
          and tb.bucket_from_score(0.6, 0.5, 0.7) == "unsure"
          and tb.bucket_from_score(0.7, 0.5, 0.7) == "likely_sensitive")
    check("621 quorum_votes is ceil(0.75*N): 4->3, 3->3, 2->2, 1->1",
          [tb.quorum_votes(0.75, n) for n in (4, 3, 2, 1)] == [3, 3, 2, 1],
          str([tb.quorum_votes(0.75, n) for n in (4, 3, 2, 1)]))
    check("621 quorum_votes accepts configurable values",
          tb.quorum_votes(0.5, 4) == 2 and tb.quorum_votes(1.0, 3) == 3
          and tb.quorum_votes(0.6, 5) == 3)
    c = tb.combine_votes(["likely_safe"])
    check("621 single model -> its bucket, agreement single, no fake quorum",
          c["bucket"] == "likely_safe" and c["agreement"] == "single"
          and c["quorum_needed"] == 1, str(c))
    c = tb.combine_votes(["likely_safe", "likely_safe", "likely_safe", "likely_sensitive"])
    check("621 quorum 3/4 closes likely_safe",
          c["bucket"] == "likely_safe" and c["agreement"] == "quorum 3/4", str(c))
    c = tb.combine_votes(["likely_sensitive"] * 4)
    check("621 quorum 4/4 closes likely_sensitive",
          c["bucket"] == "likely_sensitive" and c["agreement"] == "quorum 4/4", str(c))
    c = tb.combine_votes(["likely_safe", "likely_safe", "likely_sensitive", "likely_sensitive"])
    check("621 2/4 split does not close -> unsure",
          c["bucket"] == "unsure" and c["agreement"] == "split 2/4", str(c))
    c = tb.combine_votes(["likely_safe", "likely_safe", "likely_sensitive"])
    check("621 3 models need 3/3 (2/3 is a split)",
          c["bucket"] == "unsure" and c["agreement"] == "split 2/3"
          and c["quorum_needed"] == 3, str(c))
    c = tb.combine_votes(["likely_safe"] * 3)
    check("621 3/3 quorum closes", c["bucket"] == "likely_safe"
          and c["agreement"] == "quorum 3/3", str(c))
    c = tb.combine_votes(["likely_safe", "likely_sensitive"])
    check("621 2 models 1/1 split -> unsure",
          c["bucket"] == "unsure" and c["agreement"] == "split 1/2", str(c))
    c = tb.combine_votes(["likely_safe", "likely_safe"])
    check("621 2/2 quorum closes", c["bucket"] == "likely_safe"
          and c["agreement"] == "quorum 2/2", str(c))
    c = tb.combine_votes(["likely_safe", "likely_safe", "likely_sensitive", "unsure"],
                         quorum=0.5)
    check("621 configurable quorum 0.5 closes 2/4",
          c["bucket"] == "likely_safe" and c["agreement"] == "quorum 2/4", str(c))
    for bad in (0, -0.1, 1.1, True, "0.75", float("nan")):
        try:
            tb.validate_quorum(bad)
            raised = False
        except ValueError:
            raised = True
        check("621 invalid quorum %r refused" % (bad,), raised)
    for safe, sens in ((-0.1, 0.8), (0.9, 0.8), (0.1, 1.2), (True, 0.8)):
        try:
            tb.validate_cuts(safe, sens)
            raised = False
        except ValueError:
            raised = True
        check("621 invalid cuts %r/%r refused" % (safe, sens), raised)

    # frame selection reuses stored times/scores, top 5 most suspicious first
    unit = {
        "id": "u1", "tier": "review",
        "files": [{"path": "/lib/clip.mp4"}],
        "frames": [
            {"file": "clip.mp4", "i": i, "t": i * 0.5, "tier": "review" if i < 3 else "safe",
             "det_core": 0.1 * i, "det_body": 0.0, "second": 0.05 * i}
            for i in range(8)
        ],
    }
    sel = tb.select_unit_frames(unit, 5)
    check("621 frame selection takes the top 5 most suspicious stored frames",
          len(sel) == 5 and [f["i"] for f in sel][:3] == [2, 1, 0]
          and all(f["file"] == "clip.mp4" for f in sel), str([f["i"] for f in sel]))
    check("621 frame selection returns fewer when fewer frames exist",
          len(tb.select_unit_frames({"id": "x", "files": [{"path": "/a.jpg"}],
                                     "frames": [{"file": "a.jpg", "i": 0, "t": 0.0,
                                                 "tier": "review", "det_core": 0.4}]}, 5)) == 1)


def test_golden_no_flag_parity(work):
    """No-flag scan outputs stay byte-identical to the pre-#621 tree.

    Golden hashes were captured by running origin/main scan.write_outputs on
    this exact synthetic fixture (line endings normalised to LF).
    """
    out = os.path.join(work, "golden")
    os.makedirs(out)
    units = [
        {"id": "aa11", "tier": "sensitive", "reason": "both models agree", "frames": [
            {"file": "a.jpg", "i": 0, "t": 0.0, "det_core": 0.8, "det_body": 0.0,
             "det_covered": 0.0, "second": 0.7, "top": "FEMALE_BREAST_EXPOSED",
             "tier": "sensitive"}],
         "notes": [], "thumb": "thumbs/aa11.jpg", "n_frames": 1, "n_hit_frames": 1,
         "first_hit_t": 0.0, "max_det_core": 0.8, "max_second": 0.7,
         "files": [{"path": "/lib/a.jpg"}], "sidecars": [],
         "capture_date": "2024-01-02T03:04:05", "date_source": "exif"},
        {"id": "bb22", "tier": "review", "reason": "one model suggestive", "frames": [
            {"file": "b.mp4", "i": 3, "t": 1.5, "det_core": 0.4, "det_body": 0.0,
             "det_covered": 0.0, "second": 0.5, "top": None, "tier": "review"}],
         "notes": ["note one"], "thumb": "thumbs/bb22.jpg", "n_frames": 1,
         "n_hit_frames": 0, "first_hit_t": None, "max_det_core": 0.4, "max_second": 0.5,
         "files": [{"path": "/lib/b.mp4"}], "sidecars": [],
         "capture_date": None, "date_source": None},
        {"id": "cc33", "tier": "safe", "reason": "low scores", "frames": [
            {"file": "c.jpg", "i": 0, "t": 0.0, "det_core": 0.02, "det_body": 0.0,
             "det_covered": 0.0, "second": 0.05, "top": None, "tier": "safe"}],
         "notes": [], "thumb": None, "n_frames": 1, "n_hit_frames": 0,
         "first_hit_t": None, "max_det_core": 0.02, "max_second": 0.05,
         "files": [{"path": "/lib/c.jpg"}], "sidecars": [],
         "capture_date": None, "date_source": None},
    ]
    skipped = [{"path": "/lib/fresh.jpg", "reason": "modified recently"}]
    excluded = [{"path": "/lib/p.heic", "rel": "p.heic",
                 "reason": "user rule: Live Photo/HEIC", "detail": "HEIC/HEIF (ftyp)"}]
    settings = {"thresholds": {"review_at": 0.65, "sensitive_at": 0.6},
                "min_age_min": 10.0, "even_points": 20, "dense_rate": None,
                "scene_threshold": 0.3, "hwaccel": "off", "hwaccel_used": "cpu",
                "exclude_list": None, "exclude_list_unmatched": 0,
                "second_opinion": True, "blur": True, "roots": ["/lib"],
                "classifier": {"backend": "mock"}, "provisional_thresholds": True,
                "tie_break": {"exported": False, "provider": None, "size": None,
                              "second_opinion": None}}
    sc.write_outputs(out, units, skipped, excluded, settings, None)
    golden = {
        "plan.json": "3374dacb21ed966e193f921dec6caef594c8cce25ce541aaeca2883110fe7bb4",
        "report.csv": "23b05146541825cfdd768a9961c1f5e5f100d041751abeddcfd40cc6a5c2e659",
        "review.csv": "34f52a7afd10eccf47e77fd333475e147a61c7241cea970f8ea21be7147f1ba6",
        "report.html": "0f8fdd281e02ce92f453c46c9ec80138781b2e90e20c35a42dcb6f1b2e57c35d",
        "summary.txt": "d51565c672199c3f4a02d12c3f2538c1b4316870fc0ca77138fa728d14b4e73e",
    }
    for name, want in sorted(golden.items()):
        data = open(os.path.join(out, name), "rb").read().replace(b"\r\n", b"\n")
        if name in ("plan.json", "summary.txt"):
            # the release version is bumped with the repo; parity is about
            # everything else (old release line was 2.0.1)
            data = data.replace(sc.VERSION.encode("utf-8"), b"2.0.1")
        got = hashlib.sha256(data).hexdigest()
        check("621 no-flag %s is byte-identical to the pre-change golden" % name,
              got == want, "%s != %s" % (got, want))

    # CLI level: no flag -> no tiebreak columns/files; a later scan without
    # flag after a tiebreak run restores the exact no-flag reports.
    lib, out2 = make_review_lib(os.path.join(work, "parity_cli"))
    base = {}
    for name in ("plan.json", "report.csv", "review.csv", "report.html", "summary.txt"):
        base[name] = open(os.path.join(out2, name), "rb").read().replace(b"\r\n", b"\n")
    head = next(csv.reader(open(os.path.join(out2, "report.csv"), newline="",
                               encoding="utf-8")))
    check("621 no-flag report.csv keeps the old header (no tiebreak columns)",
          head == ["tier", "path", "kind", "frames", "hit_frames", "max_detector",
                   "max_second_opinion", "first_hit_s", "evidence", "reason", "notes"],
          str(head))
    check("621 no-flag run creates no tiebreak files",
          not any(n.startswith("tiebreak") for n in os.listdir(out2)),
          str(os.listdir(out2)))
    r = sh(scan_cmd(lib, out2, os.path.join(os.path.dirname(lib), "scan_mock.json")))
    check("621 rescan without flag stays byte-identical (normalised)",
          r.returncode == 0 and all(
              open(os.path.join(out2, n), "rb").read().replace(b"\r\n", b"\n") == base[n]
              for n in base), r.stderr[-300:])
    if tb is not None:
        tm = write_json(os.path.join(work, "parity_tb.json"),
                        {"units": {"r1.jpg": 0.05, "r2.jpg": 0.5, "r3.jpg": 0.95}})
        r = sh(tiebreak_cmd(out2, "marqo-nsfw-384-onnx", tm))
        check("621 tiebreak pass runs on the parity fixture", r.returncode == 0,
              (r.stdout + r.stderr)[-300:])
        r = sh(scan_cmd(lib, out2, os.path.join(os.path.dirname(lib), "scan_mock.json")))
        check("621 a later scan without flag restores the exact no-flag outputs",
              r.returncode == 0 and all(
                  open(os.path.join(out2, n), "rb").read().replace(b"\r\n", b"\n") == base[n]
                  for n in base), r.stderr[-300:])


def test_review_only_single_model(work):
    if tb is None:
        return
    w = os.path.join(work, "revonly")
    os.makedirs(w)
    lib, base_out = make_review_lib(w)
    before_tree = tree(lib)
    plan_before = open(os.path.join(base_out, "plan.json"), "rb").read()
    out = clone_out(base_out, os.path.join(w, "out_tb"))
    call_log = os.path.join(w, "calls.jsonl")
    tm = write_json(os.path.join(w, "tm.json"), {
        "call_log": call_log,
        "units": {"r1.jpg": 0.05, "r2.jpg": 0.9, "r3.jpg": 0.5,
                  "s_sensitive.jpg": 0.99, "s_safe.jpg": 0.99},
    })
    r = sh(tiebreak_cmd(out, "marqo-nsfw-384-onnx", tm))
    check("621 single mock pass exits 0", r.returncode == 0, (r.stdout + r.stderr)[-400:])
    check("621 a mock extra pass writes a journal and state",
          os.path.isfile(os.path.join(out, "tiebreak-marqo-nsfw-384-onnx.jsonl"))
          and os.path.isfile(os.path.join(out, "tiebreak.json")))
    check("621 plan.json is byte-identical after the extra pass (tiers untouched)",
          open(os.path.join(out, "plan.json"), "rb").read() == plan_before)
    check("621 scanned library untouched", tree(lib) == before_tree)
    calls = [json.loads(ln) for ln in open(call_log, encoding="utf-8") if ln.strip()]
    called_files = {c["file"] for c in calls}
    check("621 extra pass scores ONLY review units (never sensitive/safe)",
          called_files == {"r1.jpg", "r2.jpg", "r3.jpg"}, str(sorted(called_files)))
    rows = {os.path.basename(x["path"]): x for x in
            read_csv(os.path.join(out, "report.csv"))}
    rep_head = list(next(csv.reader(open(os.path.join(out, "report.csv"), newline="",
                                         encoding="utf-8"))))
    rev_head = list(next(csv.reader(open(os.path.join(out, "review.csv"), newline="",
                                         encoding="utf-8"))))
    check("621 report.csv/review.csv gain score+bucket+agreement columns",
          rep_head[-4:] == ["tiebreak_bucket", "tiebreak_score",
                            "tiebreak_agreement", "tiebreak_scores"]
          and rev_head[:-1] == rep_head and rev_head[-1] == "decision (keep / sensitive)",
          str((rep_head, rev_head)))
    check("621 single model bucket likely_safe / likely_sensitive / unsure",
          rows["r1.jpg"]["tiebreak_bucket"] == "likely_safe"
          and float(rows["r1.jpg"]["tiebreak_score"]) == 0.05
          and rows["r1.jpg"]["tiebreak_agreement"] == "single"
          and rows["r2.jpg"]["tiebreak_bucket"] == "likely_sensitive"
          and float(rows["r2.jpg"]["tiebreak_score"]) == 0.9
          and rows["r3.jpg"]["tiebreak_bucket"] == "unsure",
          str({k: rows[k] for k in ("r1.jpg", "r2.jpg", "r3.jpg")}))
    check("621 sensitive/safe rows stay without tiebreak values and tiers",
          rows["s_sensitive.jpg"]["tiebreak_bucket"] == ""
          and rows["s_safe.jpg"]["tiebreak_bucket"] == ""
          and rows["s_sensitive.jpg"]["tier"] == "sensitive"
          and rows["s_safe.jpg"]["tier"] == "safe"
          and rows["r2.jpg"]["tier"] == "review")
    revrows = {os.path.basename(x["path"]): x for x in
               read_csv(os.path.join(out, "review.csv"))}
    check("621 review.csv carries bucket and score for review rows only",
          set(revrows) == {"r1.jpg", "r2.jpg", "r3.jpg"}
          and revrows["r2.jpg"]["tiebreak_bucket"] == "likely_sensitive")
    html = open(os.path.join(out, "report.html"), encoding="utf-8").read()
    summary = open(os.path.join(out, "summary.txt"), encoding="utf-8").read()
    check("621 report.html and summary show buckets + advisory/no-tier-change note",
          "likely_sensitive" in html and "likely_safe" in html
          and "advisory" in html.lower() and "tiers unchanged" in html.lower()
          and "advisory" in summary.lower() and "no tier changed" in summary.lower()
          and "marqo-nsfw-384-onnx" in summary)
    state = json.load(open(os.path.join(out, "tiebreak.json"), encoding="utf-8"))
    check("621 state stores per-pass per-unit scores and vectors (agreement ready)",
          state.get("tool") == "media-sensitive-tiebreak"
          and "marqo-nsfw-384-onnx" in state["passes"]
          and len(state["passes"]["marqo-nsfw-384-onnx"]["items"]) == 3
          and state["combined"] and "scores" in next(iter(state["combined"].values())))
    # --plan is accepted as an alternative to --out
    out_plan = clone_out(base_out, os.path.join(w, "out_plan"))
    tm2 = write_json(os.path.join(w, "tm2.json"), {"units": {"r1.jpg": 0.05}})
    r = sh([sys.executable, "-I", TIEBREAK, "--plan", os.path.join(out_plan, "plan.json"),
            "--tiebreak-model", "marqo-nsfw-384-onnx", "--mock", tm2])
    check("621 --plan runs against plan.json's folder", r.returncode == 0,
          (r.stdout + r.stderr)[-300:])


def test_quorum_e2e(work):
    if tb is None:
        return
    w = os.path.join(work, "quorum")
    os.makedirs(w)
    lib, base_out = make_review_lib(w, names=("qa.jpg", "qb.jpg", "qc.jpg", "qd.jpg"))
    out = clone_out(base_out, os.path.join(w, "out"))
    plan_before = open(os.path.join(out, "plan.json"), "rb").read()
    models = ["marqo-nsfw-384-onnx", "owenelliott-safety-s-onnx",
              "owenelliott-safety-m-onnx", "falconsai-nsfw-int8-onnx"]
    # scores per model: qa 4/4 safe; qb 3/4 safe + 1 sensitive; qc 2/2 split;
    # qd 4/4 sensitive
    scores = [
        {"qa.jpg": 0.01, "qb.jpg": 0.01, "qc.jpg": 0.01, "qd.jpg": 0.90},
        {"qa.jpg": 0.02, "qb.jpg": 0.02, "qc.jpg": 0.90, "qd.jpg": 0.95},
        {"qa.jpg": 0.01, "qb.jpg": 0.03, "qc.jpg": 0.02, "qd.jpg": 0.90},
        {"qa.jpg": 0.02, "qb.jpg": 0.90, "qc.jpg": 0.90, "qd.jpg": 0.90},
    ]
    ok = True
    for m, scs in zip(models, scores):
        mp = write_json(os.path.join(w, "m_%s.json" % m), {"units": scs})
        r = sh(tiebreak_cmd(out, m, mp))
        if r.returncode != 0:
            ok = False
            check("621 4-model pass %s runs" % m, False, (r.stdout + r.stderr)[-300:])
            break
    check("621 four extra-model passes run on the same review set", ok)
    if not ok:
        return
    rows = {os.path.basename(x["path"]): x for x in
            read_csv(os.path.join(out, "report.csv"))}
    check("621 4/4 closes likely_safe (qa)", rows["qa.jpg"]["tiebreak_bucket"] == "likely_safe"
          and rows["qa.jpg"]["tiebreak_agreement"] == "quorum 4/4",
          str(rows["qa.jpg"]))
    check("621 quorum 3/4 closes likely_safe (qb)",
          rows["qb.jpg"]["tiebreak_bucket"] == "likely_safe"
          and rows["qb.jpg"]["tiebreak_agreement"] == "quorum 3/4",
          str(rows["qb.jpg"]))
    check("621 split 2/4 -> unsure (qc)",
          rows["qc.jpg"]["tiebreak_bucket"] == "unsure"
          and rows["qc.jpg"]["tiebreak_agreement"] == "split 2/4",
          str(rows["qc.jpg"]))
    check("621 4/4 closes likely_sensitive (qd)",
          rows["qd.jpg"]["tiebreak_bucket"] == "likely_sensitive"
          and rows["qd.jpg"]["tiebreak_agreement"] == "quorum 4/4",
          str(rows["qd.jpg"]))
    check("621 per-model scores are recorded for agreement display",
          all(m in rows["qb.jpg"]["tiebreak_scores"] for m in models)
          and float(rows["qb.jpg"]["tiebreak_score"]) == 0.9,
          rows["qb.jpg"]["tiebreak_scores"])
    check("621 tiers/plan unchanged after 4 passes",
          open(os.path.join(out, "plan.json"), "rb").read() == plan_before
          and rows["qd.jpg"]["tier"] == "review")
    state = json.load(open(os.path.join(out, "tiebreak.json"), encoding="utf-8"))
    check("621 state keeps all four passes", set(state["passes"]) == set(models))
    # configurable quorum: rerun the last model pass with 1.0 -> qb 3/4 no longer closes
    mp = os.path.join(w, "m_%s.json" % models[-1])
    r = sh(tiebreak_cmd(out, models[-1], mp, ["--tiebreak-quorum", "1.0"]))
    rows2 = {os.path.basename(x["path"]): x for x in
             read_csv(os.path.join(out, "report.csv"))}
    check("621 configurable --tiebreak-quorum 1.0 requires 4/4 (qb -> unsure)",
          r.returncode == 0 and rows2["qb.jpg"]["tiebreak_bucket"] == "unsure"
          and rows2["qb.jpg"]["tiebreak_agreement"] == "split 3/4"
          and rows2["qa.jpg"]["tiebreak_bucket"] == "likely_safe",
          str((r.returncode, rows2["qb.jpg"])))


def test_only_unsure_funnel(work):
    if tb is None:
        return
    w = os.path.join(work, "funnel")
    os.makedirs(w)
    lib, base_out = make_review_lib(w, names=("fa.jpg", "fb.jpg", "fc.jpg"))
    out = clone_out(base_out, os.path.join(w, "out"))
    m1 = write_json(os.path.join(w, "m1.json"),
                    {"units": {"fa.jpg": 0.02, "fb.jpg": 0.4, "fc.jpg": 0.9}})
    r = sh(tiebreak_cmd(out, "marqo-nsfw-384-onnx", m1))
    check("621 funnel pass 1 runs", r.returncode == 0, (r.stdout + r.stderr)[-300:])
    log2 = os.path.join(w, "calls2.jsonl")
    m2 = write_json(os.path.join(w, "m2.json"), {
        "call_log": log2,
        "units": {"fa.jpg": 0.9, "fb.jpg": 0.02, "fc.jpg": 0.02}})
    r = sh(tiebreak_cmd(out, "owenelliott-safety-s-onnx", m2, ["--only-unsure"]))
    check("621 --only-unsure pass runs", r.returncode == 0,
          (r.stdout + r.stderr)[-300:])
    calls = {json.loads(ln)["file"] for ln in open(log2, encoding="utf-8") if ln.strip()}
    check("621 --only-unsure scores only the previous unsure unit",
          calls == {"fb.jpg"}, str(sorted(calls)))
    rows = {os.path.basename(x["path"]): x for x in
            read_csv(os.path.join(out, "report.csv"))}
    check("621 funnel pass keeps single-model bucket for units it skipped",
          rows["fa.jpg"]["tiebreak_bucket"] == "likely_safe"
          and rows["fa.jpg"]["tiebreak_agreement"] == "single"
          and rows["fc.jpg"]["tiebreak_bucket"] == "likely_sensitive"
          and rows["fc.jpg"]["tiebreak_agreement"] == "single",
          str((rows["fa.jpg"], rows["fc.jpg"])))
    check("621 funnel pass votes on the unsure unit (split 1/2 -> unsure)",
          rows["fb.jpg"]["tiebreak_bucket"] == "unsure"
          and rows["fb.jpg"]["tiebreak_agreement"] == "split 1/2"
          and "marqo-nsfw-384-onnx=0.4" in rows["fb.jpg"]["tiebreak_scores"]
          and "owenelliott-safety-s-onnx=0.02" in rows["fb.jpg"]["tiebreak_scores"],
          str(rows["fb.jpg"]))


def test_resume_and_extraction(work):
    if tb is None:
        return
    w = os.path.join(work, "resume")
    os.makedirs(w)
    lib, base_out = make_review_lib(w, names=("ra.jpg", "rb.jpg", "rc.jpg", "rd.jpg"))
    out = clone_out(base_out, os.path.join(w, "out"))
    tmp = os.path.join(w, "tmpdir")
    os.makedirs(tmp)
    log = os.path.join(w, "calls.jsonl")
    mp = write_json(os.path.join(w, "m.json"), {
        "call_log": log,
        "units": {"ra.jpg": 0.05, "rb.jpg": 0.9, "rc.jpg": 0.5, "rd.jpg": 0.02}})
    env = {"MEDIA_SENSITIVE_TIEBREAK_FAIL_AFTER": "2",
           "TMPDIR": tmp, "TEMP": tmp, "TMP": tmp}
    r = sh(tiebreak_cmd(out, "marqo-nsfw-384-onnx", mp), env=env)
    check("621 simulated kill exits with the FAIL_AFTER code",
          r.returncode == 42, str((r.returncode, r.stderr[-200:])))
    jp = os.path.join(out, "tiebreak-marqo-nsfw-384-onnx.jsonl")
    lines = [ln for ln in open(jp, encoding="utf-8") if ln.strip()]
    check("621 kill left header + 2 journaled units (append per unit)",
          len(lines) == 3, str(len(lines)))
    # append a torn line: resume must skip it, not crash
    with open(jp, "a", encoding="utf-8") as fh:
        fh.write('{"type":"unit","unit":')
    r = sh(tiebreak_cmd(out, "marqo-nsfw-384-onnx", mp), env=env | {"MEDIA_SENSITIVE_TIEBREAK_FAIL_AFTER": ""})
    check("621 resume after kill exits 0", r.returncode == 0,
          (r.stdout + r.stderr)[-400:])
    calls = [json.loads(ln)["file"] for ln in open(log, encoding="utf-8") if ln.strip()]
    check("621 resume scores only the 2 remaining units (no rescore of completed)",
          len(calls) == 4 and sorted(calls) == ["ra.jpg", "rb.jpg", "rc.jpg", "rd.jpg"],
          str(calls))
    rows = {os.path.basename(x["path"]): x for x in
            read_csv(os.path.join(out, "report.csv"))}
    check("621 resumed run has complete buckets for all review units",
          len(rows) == 6 and all(rows[k]["tiebreak_bucket"] for k in
                                 ("ra.jpg", "rb.jpg", "rc.jpg", "rd.jpg")),
          str({k: rows[k]["tiebreak_bucket"] for k in ("ra.jpg", "rb.jpg", "rc.jpg", "rd.jpg")}))
    jlines = [ln for ln in open(jp, encoding="utf-8") if ln.strip()]
    check("621 journal compacted to header + all 4 records (torn line gone)",
          len(jlines) == 5 and "torn" not in open(jp, encoding="utf-8").read()
          and not any('"unit":' in x and not x.rstrip().endswith("}") for x in jlines),
          str(len(jlines)))
    check("621 stale work dir from the killed run was cleaned",
          not any(n.startswith("media-sensitive-") for n in os.listdir(tmp)),
          str(os.listdir(tmp)))
    check("621 resume did not touch the scanned library",
          all(os.path.isfile(os.path.join(lib, n)) for n in
              ("ra.jpg", "rb.jpg", "rc.jpg", "rd.jpg")))

    # one ffmpeg call per video for both preprocessing paths (#601 model)
    vlib = os.path.join(w, "vlib")
    vid(os.path.join(vlib, "clip.mp4"), 2)
    pre_bil = bk.normalize_preprocess({"size": 32, "mean": [0.5, 0.5, 0.5],
                                       "std": [0.5, 0.5, 0.5], "nsfw_index": 0})
    pre_cat = dict(pre_bil, resize_filter="catmullrom")
    selected = [{"path": os.path.join(vlib, "clip.mp4"), "file": "clip.mp4",
                 "i": k, "t": 0.2 + k * 0.3} for k in range(5)]
    vwork = os.path.join(w, "vwork")
    os.makedirs(vwork)
    calls_n = []
    orig_run = fr.run

    def counting_run(cmd, timeout=600):
        if cmd and os.path.basename(str(cmd[0])) == "ffmpeg":
            calls_n.append(cmd)
        return orig_run(cmd, timeout)

    fr.run = counting_run
    try:
        payloads = tb._extract_payloads(selected, pre_bil, vwork, "vid1")
        check("621 bilinear video extraction uses UMA chamada ffmpeg for all frames",
              len(calls_n) == 1 and all(p and p["width"] == 32 and p["height"] == 32
                                        for p in payloads),
              "calls=%d payloads=%s" % (len(calls_n), [bool(p) for p in payloads]))
        calls_n.clear()
        payloads2 = tb._extract_payloads(selected, pre_cat, vwork, "vid2")
        check("623 catmullrom video extraction uses UMA chamada ffmpeg (native frames)",
              len(calls_n) == 1 and all(p and p["width"] > 0 and p["height"] > 0
                                        for p in payloads2),
              "calls=%d payloads=%s" % (len(calls_n), [bool(p) for p in payloads2]))
    finally:
        fr.run = orig_run
    shutil.rmtree(vwork, ignore_errors=True)


def test_consent_and_pins(work):
    if tb is None:
        return
    w = os.path.join(work, "consent")
    os.makedirs(w)
    lib, base_out = make_review_lib(w, names=("ca.jpg",))
    out = clone_out(base_out, os.path.join(w, "out"))
    empty_models = os.path.join(w, "empty_models")
    r = sh([sys.executable, "-I", TIEBREAK, "--out", out,
            "--tiebreak-model", "marqo-nsfw-384-onnx", "--models-dir", empty_models])
    msg = r.stdout + r.stderr
    check("623 missing Marqo weights refuse without downloading (exit 1)",
          r.returncode == 1 and not os.path.isdir(empty_models)
          and "not cached" in msg and "fetch_models.py" in msg
          and "--manifest" in msg and "--only marqo-nsfw-384-onnx" in msg,
          msg[-500:])
    check("623 refusal shows licence, size and asks consent",
          "Apache-2.0" in msg and "22.5 MB" in msg and "Ask the user first" in msg,
          msg[-500:])
    check("621 missing weight refusal did not touch the scan outputs/tiers",
          open(os.path.join(out, "report.csv"), "rb").read()
          == open(os.path.join(base_out, "report.csv"), "rb").read()
          and not any(n.startswith("tiebreak") for n in os.listdir(out)),
          str(os.listdir(out)))

    # fake weights with a wrong hash are refused by the pin (no onnxruntime needed)
    manifest = write_json(os.path.join(w, "fake_manifest.json"), {
        "models": [{"name": "fake-extra", "role": "extra", "default": False,
                    "status": "ready", "filename": "model.onnx", "urls": ["file:///x"],
                    "sha256": "0" * 64, "size": 10, "licence": "MIT test",
                    "disclosure": "fake model for tests",
                    "preprocess": {"size": 8, "mean": [0.5, 0.5, 0.5],
                                   "std": [0.5, 0.5, 0.5], "nsfw_index": 0,
                                   "postprocess": "softmax", "resize_filter": "bilinear"}}]})
    mdir = os.path.join(w, "models")
    os.makedirs(os.path.join(mdir, "fake-extra"))
    with open(os.path.join(mdir, "fake-extra", "model.onnx"), "wb") as fh:
        fh.write(b"0123456789")
    r = sh([sys.executable, "-I", TIEBREAK, "--out", out,
            "--tiebreak-model", "fake-extra", "--manifest", manifest,
            "--models-dir", mdir])
    check("621 fake weights with wrong SHA-256 are refused (hash-pinned)",
          r.returncode == 1 and "SHA-256 mismatch" in (r.stdout + r.stderr),
          (r.stdout + r.stderr)[-400:])

    # unknown model, unpinned model, non-ready model
    r = sh([sys.executable, "-I", TIEBREAK, "--out", out,
            "--tiebreak-model", "does-not-exist", "--mock", manifest])
    check("621 unknown extra model refused (exit 1)",
          r.returncode == 1 and "unknown" in (r.stdout + r.stderr).lower(),
          (r.stdout + r.stderr)[-300:])
    for name, entry, needle in (
            ("unpinned-extra", {"sha256": None}, "no pinned sha-256"),
            ("planned-extra", {"sha256": "a" * 64, "status": "planned"}, "not runnable")):
        e = {"name": name, "role": "extra", "default": False, "status": "ready",
             "filename": "model.onnx", "urls": ["file:///x"], "size": 1,
             "licence": "MIT", "disclosure": "fake",
             "preprocess": {"size": 8, "mean": [0.5, 0.5, 0.5],
                            "std": [0.5, 0.5, 0.5], "nsfw_index": 0}}
        e.update(entry)
        mp = write_json(os.path.join(w, "%s.json" % name), {"models": [e]})
        r = sh([sys.executable, "-I", TIEBREAK, "--out", out,
                "--tiebreak-model", name, "--manifest", mp, "--mock", mp])
        check("621 %s refused (%s)" % (name, needle),
              r.returncode == 1 and needle in (r.stdout + r.stderr).lower(),
              (r.stdout + r.stderr)[-300:])
    r = sh([sys.executable, "-I", TIEBREAK, "--tiebreak-model", "marqo-nsfw-384-onnx"])
    check("621 tiebreak without --out/--plan exits 2", r.returncode == 2, r.stderr[-200:])


def test_preprocess_parity_metadata():
    reg = json.load(open(REGISTRY, encoding="utf-8"))
    entries = {m["name"]: m for m in reg.get("models", [])}
    e = entries.get("marqo-nsfw-384-onnx", {})
    pre = e.get("preprocess") or {}
    check("623 Marqo is ready, hash-pinned, Apache-2.0 and not default",
          e.get("status") == "ready" and e.get("default") is False
          and e.get("sha256") == "e9350e576608afe4b57a089ffeb0ebafa1389cdcea4882dd61df28c45f1c24d2"
          and e.get("size") == 22450633 and "Apache-2.0" in e.get("licence", ""),
          str({k: e.get(k) for k in ("status", "sha256", "size", "licence")}))
    check("623 Marqo preprocess declares resize_filter catmullrom (manifest parity)",
          pre.get("resize_filter") == "catmullrom" and pre.get("size") == 384
          and pre.get("nsfw_index") == 0 and pre.get("mean") == [0.5, 0.5, 0.5]
          and pre.get("std") == [0.5, 0.5, 0.5])
    norm = bk.normalize_preprocess(pre)
    check("623 normalize_preprocess accepts catmullrom and defaults bilinear",
          norm.get("resize_filter") == "catmullrom"
          and bk.normalize_preprocess({"size": 8, "mean": [0.5] * 3, "std": [0.5] * 3,
                                       "nsfw_index": 0}).get("resize_filter") == "bilinear")
    try:
        bk.normalize_preprocess({"size": 8, "mean": [0.5] * 3, "std": [0.5] * 3,
                                 "nsfw_index": 0, "resize_filter": "lanczos"})
        raised = False
    except ValueError:
        raised = True
    check("623 unknown resize_filter refused", raised)
    if tb is not None:
        entry = tb.resolve_model("marqo-nsfw-384-onnx")
        check("623 Marqo selectable by name through tiebreak",
              entry["name"] == "marqo-nsfw-384-onnx"
              and entry["preprocess"]["resize_filter"] == "catmullrom")
    r = sh([sys.executable, "-I", BAKEOFF, "--list"])
    check("623 bakeoff --list exposes Marqo resize info without numpy",
          r.returncode == 0 and "marqo-nsfw-384-onnx" in r.stdout, r.stderr[-200:])
    # numpy helper checks (skip cleanly when numpy is absent, e.g. CI -I)
    try:
        import numpy as np
    except ImportError:
        print("skip 623 numpy Catmull-Rom helper checks (numpy absent)")
        return
    flat = bytes([200]) * (20 * 10 * 3)
    out = bk.catmull_rom_resize(flat, 20, 10, 8, 8)
    check("623 Catmull-Rom keeps a constant image constant (shape 8x8x3)",
          tuple(out.shape) == (8, 8, 3)
          and float(np.abs(out - 200.0).max()) < 1e-3, str(float(np.abs(out - 200.0).max())))
    arr = np.arange(20 * 10 * 3, dtype=np.uint8).reshape(10, 20, 3)
    out2 = bk.catmull_rom_resize(arr.tobytes(), 20, 10, 8, 8)
    check("623 Catmull-Rom resizes gradients without clipping outside [0,255]",
          out2.shape == (8, 8, 3) and float(out2.min()) >= 0.0
          and float(out2.max()) <= 255.0)
    pre_cat = bk.normalize_preprocess({"size": 8, "mean": [0.5] * 3,
                                       "std": [0.5] * 3, "nsfw_index": 0,
                                       "resize_filter": "catmullrom"})
    t = bk.tensor_from_raw(arr.tobytes(), 20, 10, pre_cat)
    check("623 tensor_from_raw catmullrom returns NCHW float32 (1,3,8,8)",
          tuple(t.shape) == (1, 3, 8, 8) and str(t.dtype) == "float32")


def test_labels_evaluation(work):
    if tb is None:
        return
    w = os.path.join(work, "labels")
    os.makedirs(w)
    lib, base_out = make_review_lib(w, names=("l1.jpg", "l2.jpg", "l3.jpg", "l4.jpg"))
    out = clone_out(base_out, os.path.join(w, "out"))
    tm = write_json(os.path.join(w, "tm.json"), {
        "units": {"l1.jpg": 0.9, "l2.jpg": 0.85, "l3.jpg": 0.05, "l4.jpg": 0.4}})
    labels = os.path.join(w, "labels.csv")
    with open(labels, "w", newline="", encoding="utf-8") as fh:
        wr = csv.writer(fh)
        wr.writerow(["path", "label", "max_detector", "max_second_opinion",
                     "evidence", "tier"])
        wr.writerow([os.path.join(lib, "l1.jpg"), "sensitive", "0.4", "0.5", "", "review"])
        wr.writerow([os.path.join(lib, "l2.jpg"), "not_sensitive", "0.4", "0.5", "", "review"])
        wr.writerow([os.path.join(lib, "l3.jpg"), "sensitive", "0.4", "0.5", "", "review"])
        wr.writerow([os.path.join(lib, "l4.jpg"), "not_sensitive", "0.4", "0.5", "", "review"])
    r = sh(tiebreak_cmd(out, "marqo-nsfw-384-onnx", tm, ["--labels", labels]))
    check("621 --labels pass runs", r.returncode == 0, (r.stdout + r.stderr)[-400:])
    state = json.load(open(os.path.join(out, "tiebreak.json"), encoding="utf-8"))
    ev = state.get("evaluation") or {}
    b = ev.get("buckets") or {}
    check("621 labels evaluation reports precision/miss rate per bucket",
          b.get("likely_sensitive", {}).get("labelled") == 2
          and b["likely_sensitive"]["sensitive"] == 1
          and b["likely_sensitive"]["not_sensitive"] == 1
          and abs(b["likely_sensitive"]["precision"] - 0.5) < 1e-6
          and abs(b["likely_sensitive"]["miss_rate"] - 0.5) < 1e-6
          and b.get("likely_safe", {}).get("labelled") == 1
          and b["likely_safe"]["sensitive"] == 1
          and abs(b["likely_safe"]["precision"] - 1.0) < 1e-6
          and abs(b["likely_safe"]["miss_rate"] - 0.5) < 1e-6
          and b.get("unsure", {}).get("labelled") == 1
          and b["unsure"]["sensitive"] == 0
          and ev.get("total_labelled") == 4 and ev.get("total_sensitive") == 2,
          str(ev))
    summary = open(os.path.join(out, "summary.txt"), encoding="utf-8").read()
    html = open(os.path.join(out, "report.html"), encoding="utf-8").read()
    check("621 label metrics appear in summary/report as aggregate counts only (no paths)",
          "labels likely_sensitive" in summary and "precision" in summary
          and "miss rate" in summary and "Labels (#611)" in html
          and labels not in summary and labels not in html
          and "l1.jpg" not in json.dumps(ev), summary[-400:])
    # auto-detect OUT/labels.csv when --labels is omitted
    out2 = clone_out(base_out, os.path.join(w, "out_auto"))
    shutil.copyfile(labels, os.path.join(out2, "labels.csv"))
    r = sh(tiebreak_cmd(out2, "marqo-nsfw-384-onnx", tm))
    state2 = json.load(open(os.path.join(out2, "tiebreak.json"), encoding="utf-8"))
    check("621 OUT/labels.csv is used automatically when present",
          r.returncode == 0 and (state2.get("evaluation") or {}).get("total_labelled") == 4,
          str(state2.get("evaluation")))


def _load_mod(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _bucket_csv(path, rows, header_extra=True):
    head = ["tier", "path", "kind", "frames", "hit_frames", "max_detector",
            "max_second_opinion", "first_hit_s", "evidence", "reason", "notes"]
    if header_extra:
        head += ["tiebreak_bucket", "tiebreak_score", "tiebreak_agreement",
                 "tiebreak_scores"]
    with open(path, "w", newline="", encoding="utf-8") as fh:
        wr = csv.writer(fh)
        wr.writerow(head)
        for row in rows:
            wr.writerow(row)


def _bucket_row(path, name, det, sec, bucket, score="0.5", ev="second opinion only"):
    return ["review", path, "image", 1, 1, det, sec, "", ev, "r", "",
            bucket, score, "single", "marqo-nsfw-384-onnx=%s" % score]


def test_review_ui_buckets(work):
    ra = _load_mod("ms_review_app_621", os.path.join(SCRIPTS, "review_app.py"))
    ru = _load_mod("ms_review_ui_621", os.path.join(SCRIPTS, "review_ui.py"))
    w = os.path.join(work, "ui")
    os.makedirs(w)
    media = {"a.jpg": b"a", "b.jpg": b"b", "c.jpg": b"c", "d.jpg": b"d"}
    for n, blob in media.items():
        with open(os.path.join(w, n), "wb") as fh:
            fh.write(blob)
    p = {n: os.path.join(w, n) for n in media}
    rows = [
        _bucket_row(p["a.jpg"], "a", "0.10", "0.90", "likely_safe"),
        _bucket_row(p["b.jpg"], "b", "0.40", "0.50", "likely_sensitive"),
        _bucket_row(p["c.jpg"], "c", "0.50", "0.55", "unsure"),
        _bucket_row(p["d.jpg"], "d", "0.60", "0.55", "likely_safe"),
    ]
    review = os.path.join(w, "review.csv")
    _bucket_csv(review, rows)

    # ---- review_app.py -------------------------------------------------------
    items = ra.load_review(review)
    check("621 review_app parses tiebreak_bucket/score columns",
          all(it["bucket"] for it in items)
          and items[0]["tscore"] == "0.5", str(items[0]))
    labels = os.path.join(w, "app_labels.csv")
    state = ra.ReviewState(items, labels, {})
    order = [os.path.basename(items[q["index"]]["path"]) for q in state.remaining()]
    check("621 review_app orders queue by bucket (likely_sensitive, unsure, likely_safe)",
          order == ["b.jpg", "c.jpg", "a.jpg", "d.jpg"], str(order))
    info = {g["key"]: g for g in state.bucket_info()}
    check("621 review_app /api/buckets counters per bucket",
          info["likely_sensitive"]["total"] == 1 and info["likely_sensitive"]["remaining"] == 1
          and info["unsure"]["total"] == 1 and info["likely_safe"]["total"] == 2,
          str(info))
    ok, res = state.vote_bucket("likely_safe", "not_sensitive")
    saved = read_csv(labels)
    check("621 review_app explicit bucket vote labels only that bucket (no propagation)",
          ok and res["applied"] == 2 and len(saved) == 2
          and {os.path.basename(r["path"]) for r in saved} == {"a.jpg", "d.jpg"}
          and all(r["label"] == "not_sensitive" for r in saved)
          and list(saved[0].keys()) == ra.LABELS_HEADER, str(saved))
    remaining_after = [os.path.basename(items[q["index"]]["path"])
                       for q in state.remaining()]
    check("621 review_app other buckets stay unlabelled after a bucket batch vote",
          remaining_after == ["b.jpg", "c.jpg"], str(remaining_after))
    ok_bad, why = state.vote_bucket("nope", "sensitive")
    check("621 review_app unknown bucket refused", not ok_bad and "unknown" in why,
          str(why))
    # HTTP endpoints (+ token / Host gates)
    labels2 = os.path.join(w, "app_labels2.csv")
    state2 = ra.ReviewState(ra.load_review(review), labels2, {})
    server = ra.serve(state2, 0, token="tok-bucket")
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = "http://127.0.0.1:%d" % server.server_address[1]
    try:
        code, page = urllib.request.urlopen(base + "/").status, None
        page = urllib.request.urlopen(base + "/").read()
        check("621 review_app page includes the bucket section and endpoint",
              code == 200 and b"/api/vote_bucket" in page
              and b"bucket" in page, str(code))
        body = json.loads(urllib.request.urlopen(base + "/api/buckets").read().decode())
        check("621 review_app HTTP /api/buckets lists tiebreak buckets",
              [b["key"] for b in body["buckets"]] == ["likely_sensitive", "unsure",
                                                      "likely_safe"], str(body))
        req = urllib.request.Request(
            base + "/api/vote_bucket",
            data=json.dumps({"bucket": "likely_sensitive", "label": "sensitive"}).encode(),
            headers={"Content-Type": "application/json", "X-Review-Token": "tok-bucket"},
            method="POST")
        with urllib.request.urlopen(req) as resp:
            resp_body = json.loads(resp.read().decode())
            code = resp.status
        saved2 = read_csv(labels2)
        check("621 review_app HTTP /api/vote_bucket labels explicitly with token",
              code == 200 and resp_body.get("applied") == 1
              and len(saved2) == 1 and saved2[0]["label"] == "sensitive"
              and os.path.basename(saved2[0]["path"]) == "b.jpg", str((code, resp_body)))
        req = urllib.request.Request(
            base + "/api/vote_bucket",
            data=json.dumps({"bucket": "likely_sensitive", "label": "sensitive"}).encode(),
            headers={"Content-Type": "application/json"}, method="POST")
        try:
            urllib.request.urlopen(req)
            code = 200
        except urllib.error.HTTPError as exc:
            code = exc.code
        check("621 review_app /api/vote_bucket refuses missing token", code == 403, str(code))
        req = urllib.request.Request(
            base + "/api/buckets", headers={"Host": "evil.example"})
        try:
            urllib.request.urlopen(req)
            code = 200
        except urllib.error.HTTPError as exc:
            code = exc.code
        check("621 review_app /api/buckets rejects rebinding Host", code == 403, str(code))
        req = urllib.request.Request(
            base + "/api/vote_bucket",
            data=json.dumps({"bucket": "nope", "label": "sensitive"}).encode(),
            headers={"Content-Type": "application/json", "X-Review-Token": "tok-bucket"},
            method="POST")
        try:
            urllib.request.urlopen(req)
            code = 200
        except urllib.error.HTTPError as exc:
            code = exc.code
        check("621 review_app /api/vote_bucket unknown bucket -> 422", code == 422, str(code))
        urllib.request.urlopen(urllib.request.Request(
            base + "/api/stop", data=b"{}",
            headers={"Content-Type": "application/json",
                     "X-Review-Token": "tok-bucket"}, method="POST"))
        thread.join(timeout=10)
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=10)

    # ---- shared review_ui.py (sensitive profile) ----------------------------
    prof, items2 = ru.load_review(review)
    check("621 review_ui detects sensitive profile with bucket columns",
          prof == "sensitive" and len(items2) == 4)
    labels3 = os.path.join(w, "ui_labels.csv")
    state3 = ru.ReviewState(items2, labels3, prof, {})
    order3 = [os.path.basename(items2[q["index"]]["path"]) for q in state3.remaining()]
    check("621 review_ui queue orders by bucket too",
          order3 == ["b.jpg", "c.jpg", "a.jpg", "d.jpg"], str(order3))
    check("621 review_ui queue rows carry the advisory bucket",
          all(q.get("bucket") for q in state3.remaining()))
    ok, res = state3.vote_bucket("likely_safe", "not_sensitive")
    saved3 = read_csv(labels3)
    check("621 review_ui explicit bucket batch vote writes S04 labels only",
          ok and res["applied"] == 2 and len(saved3) == 2
          and all(r["label"] == "not_sensitive" for r in saved3)
          and list(saved3[0].keys()) == ru.PROFILE_LABELS["sensitive"].HEADER,
          str(saved3))
    check("621 review_ui bucket info counts remaining",
          {g["key"]: g["remaining"] for g in state3.bucket_info()} == {
              "likely_sensitive": 1, "unsure": 1, "likely_safe": 0},
          str(state3.bucket_info()))
    # page includes bucket section only when buckets are present
    page_b = ru.build_page("sensitive", "t", buckets=True)
    page_n = ru.build_page("sensitive", "t")
    check("621 review_ui page includes bucket section only when buckets exist",
          "/api/vote_bucket" in page_b and "/api/vote_bucket" not in page_n
          and b"http" not in page_n.encode() and b"http" not in page_b.encode())
    labels4 = os.path.join(w, "ui_labels4.csv")
    state4 = ru.ReviewState(ru.load_review(review)[1], labels4, "sensitive", {})
    server2 = ru.ReviewServer(0, state4, token="tok-ui")
    thread2 = threading.Thread(target=server2.serve_forever, daemon=True)
    thread2.start()
    base2 = "http://127.0.0.1:%d" % server2.server_address[1]
    try:
        body = json.loads(urllib.request.urlopen(base2 + "/api/buckets").read().decode())
        check("621 review_ui HTTP /api/buckets serves bucket counters",
              [b["key"] for b in body["buckets"]] == ["likely_sensitive", "unsure",
                                                      "likely_safe"], str(body))
        req = urllib.request.Request(
            base2 + "/api/vote_bucket",
            data=json.dumps({"bucket": "likely_safe", "label": "not_sensitive"}).encode(),
            headers={"Content-Type": "application/json", "X-Review-Token": "tok-ui"},
            method="POST")
        with urllib.request.urlopen(req) as resp:
            resp_body = json.loads(resp.read().decode())
            code = resp.status
        check("621 review_ui HTTP /api/vote_bucket applies explicit batch",
              code == 200 and resp_body.get("applied") == 2, str((code, resp_body)))
        req = urllib.request.Request(
            base2 + "/api/vote_bucket",
            data=json.dumps({"bucket": "nope", "label": "sensitive"}).encode(),
            headers={"Content-Type": "application/json", "X-Review-Token": "tok-ui"},
            method="POST")
        try:
            urllib.request.urlopen(req)
            code = 200
        except urllib.error.HTTPError as exc:
            code = exc.code
        check("621 review_ui /api/vote_bucket unknown bucket -> 422", code == 422, str(code))
        urllib.request.urlopen(urllib.request.Request(
            base2 + "/api/stop", data=b"{}",
            headers={"Content-Type": "application/json",
                     "X-Review-Token": "tok-ui"}, method="POST"))
        thread2.join(timeout=10)
    finally:
        server2.shutdown()
        server2.server_close()
        thread2.join(timeout=10)
    # non-sensitive profile refuses bucket votes
    org_items = [{"path": p["a.jpg"], "row": {"status": "x"}}]
    st = ru.ReviewState(org_items, os.path.join(w, "o.csv"), "organize", {})
    ok_ns, why_ns = st.vote_bucket("likely_safe", "approve")
    check("621 review_ui bucket votes only on the sensitive profile",
          not ok_ns and "sensitive" in why_ns, str(why_ns))
    # default labels header / page unchanged without tiebreak columns
    review_plain = os.path.join(w, "review_plain.csv")
    _bucket_csv(review_plain, [r[:11] for r in rows], header_extra=False)
    p2, items5 = ru.load_review(review_plain)
    st5 = ru.ReviewState(items5, os.path.join(w, "p5.csv"), p2, {})
    check("621 review_ui without bucket columns has no buckets and old page",
          st5.bucket_info() == [] and not st5.has_buckets()
          and "/api/vote_bucket" not in ru.build_page("sensitive", "t"),
          str(st5.bucket_info()))
    items6 = ra.load_review(review_plain)
    st6 = ra.ReviewState(items6, os.path.join(w, "p6.csv"), {})
    check("621 review_app without bucket columns has old keys/order and no buckets",
          all(set(q) == {"index", "name", "kind", "group", "detector", "second",
                         "evidence", "tier"} for q in st6.remaining())
          and st6.bucket_info() == [] and not st6.has_buckets(),
          str(st6.remaining()[0]))


def test_real_model_optional(work):
    """Optional real Marqo pass when the pinned weights are cached locally.

    Skips cleanly in CI (no candidate weights are downloaded)."""
    if tb is None or not os.path.isfile(TIEBREAK):
        return
    try:
        entry = tb.resolve_model("marqo-nsfw-384-onnx")
    except Exception:
        return
    mdir = fm.default_models_dir()
    ok, why = fm.cached_ok(mdir, entry)
    if not ok:
        print("skip 623 real Marqo pass (%s not cached: %s)" % (entry["name"], why))
        return
    probe = sh([sys.executable, "-c", "import numpy, onnxruntime"])
    if probe.returncode != 0:
        print("skip 623 real Marqo pass (numpy/onnxruntime not importable without -I)")
        return
    w = os.path.join(work, "real")
    os.makedirs(w)
    lib, base_out = make_review_lib(w, names=("real.jpg",))
    out = clone_out(base_out, os.path.join(w, "out"))
    r = subprocess.run([sys.executable, TIEBREAK, "--out", out,
                        "--tiebreak-model", "marqo-nsfw-384-onnx"],
                       capture_output=True, text=True, timeout=300)
    check("623 real Marqo pass exits 0 on a synthetic review image",
          r.returncode == 0, (r.stdout + r.stderr)[-500:])
    if r.returncode != 0:
        return
    rows = {os.path.basename(x["path"]): x for x in
            read_csv(os.path.join(out, "report.csv"))}
    scv = float(rows["real.jpg"]["tiebreak_score"])
    check("623 real Marqo score in [0,1] and tier stays review",
          0.0 <= scv <= 1.0 and rows["real.jpg"]["tier"] == "review"
          and rows["real.jpg"]["tiebreak_bucket"] in tb.BUCKETS,
          str(rows["real.jpg"]))


def main():
    work = tempfile.mkdtemp(prefix="ms-tb621-")
    try:
        test_existence_and_docs()
        test_pure_logic()
        test_golden_no_flag_parity(work)
        test_review_only_single_model(work)
        test_quorum_e2e(work)
        test_only_unsure_funnel(work)
        test_resume_and_extraction(work)
        test_consent_and_pins(work)
        test_preprocess_parity_metadata()
        test_labels_evaluation(work)
        test_review_ui_buckets(work)
        test_real_model_optional(work)
    finally:
        shutil.rmtree(work, ignore_errors=True)
    print("\n%d passed, %d failed" % (PASSED, len(FAILED)))
    if FAILED:
        print("failed: " + ", ".join(FAILED))
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
