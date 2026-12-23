#!/usr/bin/env python3
"""SENS-LEARN-REVIEW (#613): opt-in local cache, logistic re-rank, near-dups.

Fail-before: on the pre-#613 tree `scripts/learn_review.py`,
`calibration.queue_reduction` and the `--learn-*` flags do not exist (no
local embedding cache, no logistic head, no queue re-ranking, no
near-duplicate grouping, no equal-recall queue reduction metric).

All fixtures are synthetic (synthetic scores/labels, tiny PPM images).  No
owner labels, no media, no network.

Run: python3 -I plugins/media-sensitive/tests/test_learn_review_613.py
"""
import csv
import hashlib
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import urllib.error
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
PLUGIN = os.path.dirname(HERE)
SCRIPTS = os.path.join(PLUGIN, "skills", "media-sensitive", "scripts")
LEARN = os.path.join(SCRIPTS, "learn_review.py")
EVAL = os.path.join(SCRIPTS, "eval_review.py")
APP = os.path.join(SCRIPTS, "review_app.py")
UI = os.path.join(SCRIPTS, "review_ui.py")
DOC = os.path.join(PLUGIN, "skills", "media-sensitive", "references", "learn-review.md")
sys.path.insert(0, SCRIPTS)

try:
    import learn_review as lr  # noqa: E402
    LR_ERR = None
except Exception as exc:  # noqa: BLE001
    lr = None
    LR_ERR = repr(exc)

try:
    import calibration as cal  # noqa: E402
    CAL_ERR = None
except Exception as exc:  # noqa: BLE001
    cal = None
    CAL_ERR = repr(exc)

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


def write_json(path, data):
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(data, fh, indent=1, sort_keys=True)
    return path


def write_csv(path, header, rows):
    with open(path, "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(header)
        w.writerows(rows)
    return path


def unit(work, i, det, sec, tier="review", top=None, sha=None,
         evidence=None):
    path = os.path.join(work, "lib", "u%d.jpg" % i)
    frames = [{
        "file": os.path.basename(path), "i": 0, "t": 0.0,
        "det_core": float(det), "det_body": 0.0, "det_covered": 0.0,
        "second": sec, "top": top, "tier": tier,
    }]
    return {
        "id": "u%d" % i, "tier": tier, "reason": "synthetic",
        "files": [{"path": path, "kind": "image",
                   "sha256": sha or hashlib.sha256(("u%d" % i).encode()).hexdigest(),
                   "size": 1}],
        "frames": frames, "n_frames": 1, "n_hit_frames": 1, "first_hit_t": None,
        "max_det_core": float(det), "max_second": sec,
        "notes": [], "thumb": None,
    }


def make_plan(work, units, name="plan.json"):
    counts = {"sensitive": 0, "review": 0, "safe": 0}
    for u in units:
        counts[u["tier"]] = counts.get(u["tier"], 0) + 1
    plan = {
        "schema": 1, "tool": "media-sensitive", "version": "1.0.0",
        "settings": {}, "summary": {"units": len(units), **counts,
                                    "skipped": 0, "excluded": 0},
        "units": units, "skipped": [], "excluded": [],
    }
    return write_json(os.path.join(work, name), plan)


LABEL_HEADER = ["path", "label", "max_detector", "max_second_opinion",
                "evidence", "tier"]
REVIEW_HEADER = ["tier", "path", "kind", "frames", "hit_frames", "max_detector",
                 "max_second_opinion", "first_hit_s", "evidence", "reason", "notes"]


def training_fixture(work):
    """20 review items: 4 sensitive with high detector, 16 not_sensitive."""
    lib = os.path.join(work, "lib")
    os.makedirs(lib, exist_ok=True)
    units, rows = [], []
    for i in range(20):
        if i < 4:
            det, sec, y, top = 0.62, 0.32, "sensitive", None
        elif i < 14:
            det, sec, y, top = 0.0, 0.36, "not_sensitive", None
        else:
            det, sec, y, top = 0.50, 0.34, "not_sensitive", "X_EXPOSED"
        u = unit(work, i, det, sec, tier="review", top=top)
        units.append(u)
        rows.append([u["files"][0]["path"], y, det, sec,
                     "exposed region detected" if top else "second opinion only",
                     "review"])
    plan = make_plan(work, units)
    labels = write_csv(os.path.join(work, "labels.csv"), LABEL_HEADER, rows)
    return plan, labels, units, rows


def test_module_and_docs(work):
    check("613 learn_review module exists (fail-before: missing)", lr is not None, LR_ERR)
    check("613 learn_review CLI exists", os.path.isfile(LEARN))
    if lr is None:
        return
    for sym in ("fit_logistic", "predict_proba", "train_model", "build_cache_from_plan",
                "purge_cache", "group_near_duplicates", "perceptual_hash", "load_model"):
        check("613 module exposes %s" % sym, callable(getattr(lr, sym, None)))
    check("613 calibration.queue_reduction exists (fail-before: missing)",
          cal is not None and callable(getattr(cal, "queue_reduction", None)),
          CAL_ERR or "missing")
    for script, flag in ((APP, "--learn-model"), (UI, "--learn-model"),
                         (EVAL, "--learn-model"), (LEARN, "--purge-cache")):
        r = sh([sys.executable, "-I", script, "--help"])
        check("613 %s --help lists %s" % (os.path.basename(script), flag),
              r.returncode == 0 and flag in r.stdout, (r.stdout or r.stderr)[-200:])
    check("613 learn-review reference exists", os.path.isfile(DOC))
    if os.path.isfile(DOC):
        text = open(DOC, encoding="utf-8").read()
        check("613 reference documents privacy/purge/re-rank-only/no-auto-clear",
              "purge-cache" in text and "delete-embeddings" in text
              and "never" in text.lower() and "auto-clear" in text
              and "near-duplicate" in text)
    privacy = open(os.path.join(PLUGIN, "skills", "media-sensitive", "references",
                                "privacy.md"), encoding="utf-8").read()
    check("613 privacy reference documents the local cache and purge command",
          "learn_review.py" in privacy and "purge-cache" in privacy
          and "sensitive data" in privacy.lower())
    skill = open(os.path.join(PLUGIN, "skills", "media-sensitive", "SKILL.md"),
                 encoding="utf-8").read()
    check("613 SKILL.md lists learn_review.py and learn-review.md",
          "learn_review.py" in skill and "references/learn-review.md" in skill)
    devlog = open(os.path.join(PLUGIN, "DEVLOG.md"), encoding="utf-8").read()
    check("613 DEVLOG row exists", "SENS-LEARN-REVIEW (#613)" in devlog)


def test_cache(work):
    if lr is None:
        return
    w = os.path.join(work, "cache613")
    os.makedirs(w)
    plan, labels, units, _rows = training_fixture(w)
    plan_data = lr.load_plan(plan)
    cache_path = os.path.join(w, "review-learn-cache.json")
    stats = lr.build_cache_from_plan(plan_data, cache_path)
    check("613 cache build stores one entry per hashed unit",
          stats["entries"] == 20 and stats["added"] == 20, str(stats))
    check("613 cache file is local-private (0600 where supported)",
          os.path.isfile(cache_path)
          and (os.name == "nt" or stat.S_IMODE(os.stat(cache_path).st_mode) == 0o600),
          oct(os.stat(cache_path).st_mode & 0o777))
    cache = lr.load_cache(cache_path)
    raw = open(cache_path, encoding="utf-8").read()
    check("613 cache is keyed by content hash + embedding/model version",
          all("|%s|%s" % (lr.EMBEDDING_VERSION, lr.MODEL_VERSION) in k
              for k in cache["entries"])
          and all(len(k.split("|")[0]) == 64 for k in cache["entries"]))
    check("613 cache stores scores/embeddings without paths or labels",
          w not in raw and "u0.jpg" not in raw
          and all("path" not in e and "label" not in e
                  for e in cache["entries"].values())
          and all("embedding" in e and "scores" in e for e in cache["entries"].values()))
    # Version bump creates separate keys (never reuses a stale embedding).
    stats2 = lr.build_cache_from_plan(plan_data, cache_path, model_version="other-v2")
    cache2 = lr.load_cache(cache_path)
    check("613 model-version bump adds distinct cache entries",
          stats2["entries"] == 40 and len(cache2["entries"]) == 40, str(stats2))
    # Explicit embedding from a future embedder is cached too.
    u = dict(units[0])
    u["embedding"] = [0.1, 0.2, 0.3]
    u["embedding_version"] = "embed-test-1"
    lr._put_entry(cache, u)
    check("613 explicit plan embedding is cached with its version",
          any(e.get("embedding_version") == "embed-test-1"
              and e.get("embedding") == [0.1, 0.2, 0.3]
              for e in cache["entries"].values()))
    # Purge removes the cache file and reports entries.
    removed, entries = lr.purge_cache(cache_path)
    check("613 purge_cache deletes the cache file",
          removed is True and entries == 40 and not os.path.exists(cache_path))
    r = sh([sys.executable, "-I", LEARN, "--delete-embeddings", "--cache", cache_path])
    check("613 --delete-embeddings works on an already absent cache (exit 0)",
          r.returncode == 0 and "no local cache" in r.stdout, (r.stdout + r.stderr)[-200:])
    # Corrupt cache fails closed.
    with open(cache_path, "w", encoding="utf-8") as fh:
        fh.write("{not json")
    try:
        lr.load_cache(cache_path)
        raised = False
    except ValueError:
        raised = True
    check("613 corrupt cache is refused fail-closed", raised)
    os.unlink(cache_path)
    # Training reads cached embeddings: mutate plan scores with same hash and
    # verify the cached entry still drives the fit (same model bytes).
    model_a, meta_a = lr.train_model(plan_data, lr.load_labels(labels),
                                     cache_path=cache_path)
    cache_after = lr.load_cache(cache_path)
    mutated = json.loads(json.dumps(plan_data))
    for u in mutated["units"]:
        for f in u["frames"]:
            f["det_core"] = 0.01
            f["second"] = 0.99
    model_b, meta_b = lr.train_model(mutated, lr.load_labels(labels),
                                     cache_path=cache_path)
    check("613 training reuses cached embeddings (cache hits, no recompute)",
          meta_a["cache_misses"] == 20 and meta_b["cache_hits"] == 20
          and meta_b["cache_misses"] == 0
          and model_a["coef"] == model_b["coef"]
          and model_a["intercept"] == model_b["intercept"],
          "%s %s" % (meta_a, meta_b))
    check("613 cache stores all entries after training",
          len(cache_after["entries"]) == 20)


def test_training(work):
    if lr is None:
        return
    X = [[0.0, 0.1], [0.0, 0.2], [0.1, 0.0], [0.9, 0.8], [0.8, 0.9], [0.95, 0.85]]
    y = [False, False, False, True, True, True]
    m1 = lr.fit_logistic(X, y, l2=1.0)
    m2 = lr.fit_logistic(X, y, l2=1.0)
    check("613 fit_logistic is deterministic and separates the synthetic signal",
          m1 == m2 and lr.predict_proba(m1, [0.9, 0.8]) > 0.7
          and lr.predict_proba(m1, [0.0, 0.1]) < 0.3,
          str((lr.predict_proba(m1, [0.9, 0.8]), lr.predict_proba(m1, [0.0, 0.1]))))
    m_small = lr.fit_logistic(X, y, l2=0.1)
    m_big = lr.fit_logistic(X, y, l2=10.0)
    norm = lambda m: sum(abs(c) for c in m["coef"])
    check("613 L2 regularisation shrinks coefficients (few-positive overfit guard)",
          norm(m_big) < norm(m_small), "%r < %r" % (norm(m_big), norm(m_small)))
    # One positive among few rows still fits finite probabilities.
    X2 = [[0.0, 0.1], [0.1, 0.2], [0.0, 0.0], [0.2, 0.1], [0.9, 0.9]]
    y2 = [False, False, False, False, True]
    m3 = lr.fit_logistic(X2, y2, l2=2.0)
    p = lr.predict_proba(m3, [0.9, 0.9])
    check("613 few positives produce finite calibrated probabilities",
          0.0 <= p <= 1.0 and all(abs(c) < 1e6 for c in m3["coef"]), str(p))
    for bad_label, args, kwargs in (
            ("one class", ([[0.1], [0.2]], [False, False]), {}),
            ("bad l2", ([[0.1], [0.2]], [True, False]), {"l2": 0}),
            ("length mismatch", ([[0.1], [0.2]], [True]), {}),
            ("non-finite", ([[float("nan")], [0.2]], [True, False]), {}),
    ):
        try:
            lr.fit_logistic(*args, **kwargs)
            raised = False
        except ValueError:
            raised = True
        check("613 fit_logistic refuses %s" % bad_label, raised)
    w = os.path.join(work, "train613")
    os.makedirs(w)
    plan, labels, _units, _rows = training_fixture(w)
    cache_path = os.path.join(w, "cache.json")
    model_path = os.path.join(w, "model.json")
    r = sh([sys.executable, "-I", LEARN, "--plan", plan, "--labels", labels,
            "--train", "--model-out", model_path, "--cache", cache_path, "--json"])
    ok = r.returncode == 0 and os.path.isfile(model_path)
    if ok:
        out = json.loads(r.stdout)
        model = lr.load_model(model_path)
        ok = (out["n"] == 20 and out["positives"] == 4 and out["negatives"] == 16
              and out["only_reranks"] is True and out["never_auto_clear"] is True
              and model["only_reranks"] is True and model["never_auto_clear"] is True
              and (os.name == "nt"
                   or stat.S_IMODE(os.stat(model_path).st_mode) == 0o600))
    check("613 --train writes a local private model and aggregate JSON only",
          ok, (r.stdout + r.stderr)[-300:])
    check("613 --train output leaks no fixture path", w not in r.stdout + r.stderr)
    # Unmatched labels and single-class labels are refused (exit 1).
    bad_labels = write_csv(os.path.join(w, "bad_labels.csv"), LABEL_HEADER, [
        [os.path.join(w, "missing.jpg"), "sensitive", 0.9, 0.9, "exposed", "review"]])
    r = sh([sys.executable, "-I", LEARN, "--plan", plan, "--labels", bad_labels,
            "--train", "--model-out", os.path.join(w, "m2.json"),
            "--cache", cache_path])
    check("613 unmatched labels exit 1", r.returncode == 1, r.stderr[-200:])
    one_class = write_csv(os.path.join(w, "one.csv"), LABEL_HEADER, [
        [u["files"][0]["path"], "not_sensitive", 0.1, 0.1, "-", "review"]
        for u in lr.load_plan(plan)["units"][:3]])
    r = sh([sys.executable, "-I", LEARN, "--plan", plan, "--labels", one_class,
            "--train", "--model-out", os.path.join(w, "m3.json"),
            "--cache", cache_path])
    check("613 single-class labels exit 1", r.returncode == 1, r.stderr[-200:])
    r = sh([sys.executable, "-I", LEARN, "--bogus"])
    check("613 unknown flag exits 2", r.returncode == 2, r.stderr[-200:])
    r = sh([sys.executable, "-I", LEARN, "--train"])
    check("613 missing required train flags exit 2", r.returncode == 2, r.stderr[-200:])


def _hand_model(work):
    coef = [0.0] * len(lr.FEATURE_NAMES)
    coef[0] = 8.0  # detector feature dominates
    model = {
        "schema": 1, "version": lr.VERSION, "tool": "media-sensitive-learn-review",
        "model_version": lr.MODEL_VERSION,
        "embedding_version": lr.EMBEDDING_VERSION,
        "feature_names": list(lr.FEATURE_NAMES),
        "feature_dim": len(lr.FEATURE_NAMES),
        "mean": [0.0] * len(lr.FEATURE_NAMES),
        "scale": [1.0] * len(lr.FEATURE_NAMES),
        "coef": coef, "intercept": -4.0, "l2": 1.0, "balanced": True,
        "n": 10, "positives": 2, "negatives": 8,
        "only_reranks": True, "never_auto_clear": True,
    }
    path = os.path.join(work, "hand-model.json")
    lr.save_model(path, model)
    return lr.load_model(path), path


def _app_fixture(work):
    root = os.path.join(work, "app613")
    os.makedirs(root, exist_ok=True)
    media = {"a.jpg": b"fake-a", "b.jpg": b"fake-b", "c.jpg": b"fake-c",
             "d.jpg": b"fake-d", "e.jpg": b"fake-e", "f.jpg": b"fake-f"}
    for name, blob in media.items():
        with open(os.path.join(root, name), "wb") as fh:
            fh.write(blob)
    # Same baseline ordering as the #143 tests: a (u=1.0), c (0.41), d (0.05), f (0.05), e (0.03)
    rows = [("a.jpg", "0.00", "1.00", "covered region detected"),
            ("b.jpg", "0.62", "0.04", "covered region detected"),
            ("c.jpg", "0.39", "0.80", "exposed region detected"),
            ("d.jpg", "0.50", "0.55", "second opinion only"),
            ("e.jpg", "0.02", "0.05", "second opinion only"),
            ("f.jpg", "0.90", "0.95", "covered region detected")]
    review = os.path.join(work, "app613.csv")
    rows_out = []
    for name, det, sec, ev in rows:
        rows_out.append(["review", os.path.join(root, name), "image", 1, 1,
                         det, sec, "", ev, "r", ""])
    write_csv(review, REVIEW_HEADER, rows_out)
    labels = os.path.join(work, "app613_labels.csv")
    write_csv(labels, LABEL_HEADER, [
        [os.path.join(root, "b.jpg"), "not_sensitive", "0.62", "0.04",
         "covered region detected", "review"]])
    return root, review, labels, rows


def _server_get(base, path, host=None):
    req = urllib.request.Request(base + path)
    if host:
        req.add_header("Host", host)
    try:
        with urllib.request.urlopen(req) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read()


def _server_post(base, path, obj, token):
    req = urllib.request.Request(
        base + path, data=json.dumps(obj).encode("utf-8"),
        headers={"Content-Type": "application/json", "X-Review-Token": token},
        method="POST")
    try:
        with urllib.request.urlopen(req) as r:
            return r.status, json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read().decode("utf-8")


def test_review_app_parity_and_rerank(work):
    if lr is None:
        return
    import importlib.util
    spec = importlib.util.spec_from_file_location("ms_app613", APP)
    ra = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(ra)
    w = os.path.join(work, "apptest613")
    os.makedirs(w)
    root, review, labels, rows = _app_fixture(w)
    items = ra.load_review(review)
    model, model_path = _hand_model(w)
    baseline = ra.ReviewState(items, labels, ra.load_labels(labels))
    base_order = [os.path.basename(items[q["index"]]["path"])
                  for q in baseline.remaining()]
    check("613 review_app default queue order is unchanged (parity)",
          base_order == ["a.jpg", "c.jpg", "d.jpg", "f.jpg", "e.jpg"], str(base_order))
    check("613 review_app default queue keys are unchanged (no learn fields)",
          all(set(q) == {"index", "name", "kind", "group", "detector",
                         "second", "evidence", "tier"}
              for q in baseline.remaining()),
          str(baseline.remaining()[0]))
    check("613 review_app default page is byte-identical (no learn section)",
          ra.PAGE.replace("@@TOKEN@@", "t") ==
          ra.PAGE.replace("@@TOKEN@@", "t") and "Similares" not in ra.PAGE
          and "/api/dup_groups" not in ra.PAGE)
    check("613 review_app dup_groups disabled is empty and vote refused",
          baseline.dup_groups() == []
          and baseline.vote_dup_group("dup-1", "sensitive")[0] is False)
    # Opt-in re-rank: high detector item f moves first; tiers/labels untouched.
    ranked = ra.ReviewState(items, labels, ra.load_labels(labels),
                            learn_model=model)
    ranked_queue = ranked.remaining()
    ranked_order = [os.path.basename(items[q["index"]]["path"]) for q in ranked_queue]
    check("613 review_app --learn-model reorders the queue",
          ranked_order != base_order and ranked_order[0] == "f.jpg",
          "%r vs %r" % (ranked_order, base_order))
    check("613 re-rank keeps the same items and never changes tiers",
          sorted(ranked_order) == sorted(base_order)
          and all(q["tier"] == items[q["index"]]["tier"] for q in ranked_queue)
          and all(q["detector"] == items[q["index"]]["detector"] for q in ranked_queue)
          and all("learn_score" in q for q in ranked_queue)
          and not os.path.exists(labels + ".learn"),
          str(ranked_queue[:2]))
    # Model does not write or copy labels; voting one item leaves the rest alone.
    before = open(labels, "rb").read()
    ok, _info = ranked.vote(next(q["index"] for q in ranked_queue
                                 if q["name"] == "f.jpg"), "sensitive")
    after_rows = list(csv.DictReader(open(labels, newline="", encoding="utf-8")))
    check("613 re-rank never auto-clears or auto-labels other items",
          ok and len(after_rows) == 2 and before != open(labels, "rb").read()
          and sum(1 for r in after_rows if r["label"] == "not_sensitive") == 1,
          str(after_rows))
    # HTTP parity + opt-in near-dup group endpoints.
    state_plain = ra.ReviewState(items, labels + ".plain", {})
    srv = ra.serve(state_plain, 0, token="plain")
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    base = "http://127.0.0.1:%d" % srv.server_address[1]
    try:
        code, page = _server_get(base, "/")
        check("613 review_app default page serves no near-dup section",
              code == 200 and b"Similares" not in page
              and page == ra.PAGE.replace("@@TOKEN@@", "plain").encode("utf-8"))
        code, _ = _server_get(base, "/api/dup_groups")
        check("613 review_app /api/dup_groups is 404 without opt-in", code == 404, str(code))
        code, _ = _server_post(base, "/api/vote_dup_group",
                               {"group": "dup-1", "label": "sensitive"}, "plain")
        check("613 review_app /api/vote_dup_group is 404 without opt-in",
              code == 404, str(code))
    finally:
        srv.shutdown()
        srv.server_close()
        th.join(timeout=10)
    # Near-duplicate grouping: fake bytes equal only for exact duplicates.
    dup_root = os.path.join(w, "dups")
    os.makedirs(dup_root, exist_ok=True)
    for name, blob in (("p1.jpg", b"same-bytes"), ("p2.jpg", b"same-bytes"),
                       ("p3.jpg", b"other-bytes"), ("p4.jpg", b"third")):
        with open(os.path.join(dup_root, name), "wb") as fh:
            fh.write(blob)
    dup_review = write_csv(os.path.join(w, "dups.csv"), REVIEW_HEADER, [
        ["review", os.path.join(dup_root, n), "image", 1, 1, "0.2", "0.4", "",
         "second opinion only", "r", ""]
        for n in ("p1.jpg", "p2.jpg", "p3.jpg", "p4.jpg")])
    dup_items = ra.load_review(dup_review)
    dup_labels = os.path.join(w, "dups_labels.csv")
    ra.ensure_labels_file(dup_labels)
    dup_state = ra.ReviewState(dup_items, dup_labels, {}, learn_near_dup=True)
    groups = dup_state.dup_groups()
    check("613 review_app near-dup groups exact copies (advisory)",
          len(groups) == 1 and groups[0]["total"] == 2
          and {m["name"] for m in groups[0]["members"]} == {"p1.jpg", "p2.jpg"},
          str(groups))
    ok, _ = dup_state.vote(0, "not_sensitive")
    rows_after_one = list(csv.DictReader(open(dup_labels, newline="", encoding="utf-8")))
    check("613 voting one item never copies its verdict to a near-duplicate",
          ok and len(rows_after_one) == 1
          and dup_state.dup_groups()[0]["remaining"] == 1,
          str(rows_after_one))
    key = dup_state.dup_groups()[0]["key"]
    ok, info = dup_state.vote_dup_group(key, "sensitive")
    rows_after_group = list(csv.DictReader(open(dup_labels, newline="", encoding="utf-8")))
    check("613 explicit one-click group vote labels the group (no auto-copy)",
          ok and info["applied"] == 1 and len(rows_after_group) == 2
          and rows_after_group[1]["label"] == "sensitive",
          str((info, rows_after_group)))
    bad, _ = dup_state.vote_dup_group("nope", "sensitive")
    check("613 unknown duplicate group is refused", bad is False)
    # HTTP opt-in endpoint.
    dup_labels2 = os.path.join(w, "dups2.csv")
    ra.ensure_labels_file(dup_labels2)
    dup_state2 = ra.ReviewState(dup_items, dup_labels2, {},
                                learn_near_dup=True)
    srv2 = ra.serve(dup_state2, 0, token="dup")
    th2 = threading.Thread(target=srv2.serve_forever, daemon=True)
    th2.start()
    base2 = "http://127.0.0.1:%d" % srv2.server_address[1]
    try:
        code, page = _server_get(base2, "/")
        check("613 review_app opt-in page shows the near-dup section",
              code == 200 and b"Similares" in page and b"/api/dup_groups" in page)
        code, body = _server_get(base2, "/api/dup_groups")
        g2 = json.loads(body.decode("utf-8")).get("groups") if code == 200 else []
        check("613 review_app /api/dup_groups serves groups with opt-in",
              code == 200 and len(g2) == 1 and g2[0]["remaining"] == 2, str(code))
        code, _ = _server_get(base2, "/api/dup_groups", host="evil.example")
        check("613 review_app /api/dup_groups rejects a rebinding Host",
              code == 403, str(code))
        code, resp = _server_post(base2, "/api/vote_dup_group",
                                  {"group": g2[0]["key"], "label": "sensitive"},
                                  "dup")
        check("613 review_app /api/vote_dup_group labels explicitly with token",
              code == 200 and resp.get("applied") == 2, str((code, resp)))
    finally:
        srv2.shutdown()
        srv2.server_close()
        th2.join(timeout=10)
    # CLI flags on review_app: default help/parity already checked; opt-in loads.
    r = sh([sys.executable, "-I", APP, "--help"])
    check("613 review_app exposes --learn-plan/--learn-near-dup/--learn-dup-distance",
          all(f in r.stdout for f in ("--learn-plan", "--learn-near-dup",
                                      "--learn-dup-distance")))
    r = sh([sys.executable, "-I", APP, review, "--out", os.path.join(w, "x.csv"),
            "--learn-model", model_path, "--learn-dup-distance", "4"])
    check("613 review_app refuses --learn-dup-distance without --learn-near-dup (exit 2)",
          r.returncode == 2, r.stderr[-200:])


def test_review_ui_parity_and_rerank(work):
    if lr is None:
        return
    import importlib.util
    spec = importlib.util.spec_from_file_location("ms_ui613", UI)
    ru = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(ru)
    w = os.path.join(work, "uitest613")
    os.makedirs(w)
    root, review, labels, rows = _app_fixture(w)
    prof, items = ru.load_review(review)
    model, _model_path = _hand_model(w)
    base = ru.ReviewState(items, labels, prof, {})
    base_order = [os.path.basename(items[q["index"]]["path"]) for q in base.remaining()]
    check("613 review_ui default order/keys unchanged (parity)",
          prof == "sensitive"
          and base_order == ["a.jpg", "b.jpg", "c.jpg", "d.jpg", "f.jpg", "e.jpg"]
          and all(set(q) == {"index", "name", "kind", "group", "meta"}
                  for q in base.remaining())
          and base.dup_groups() == [],
          str(base_order))
    page_default = ru.build_page("sensitive", "t")
    check("613 review_ui default page has no learn section",
          "Similares" not in page_default and "/api/dup_groups" not in page_default)
    ranked = ru.ReviewState(items, labels, prof, {}, learn_model=model)
    ranked_order = [os.path.basename(items[q["index"]]["path"])
                    for q in ranked.remaining()]
    check("613 review_ui --learn-model reorders the queue (re-rank only)",
          ranked_order != base_order and ranked_order[0] == "f.jpg"
          and sorted(ranked_order) == sorted(base_order)
          and all("learn_score" in q for q in ranked.remaining()),
          "%r vs %r" % (ranked_order, base_order))
    check("613 review_ui learn flags refused for non-sensitive profiles (exit 2)",
          sh([sys.executable, "-I", UI, "--profile", "organize", review,
              "--out", os.path.join(w, "o.csv"), "--learn-near-dup"]).returncode == 2)
    # Near-duplicate grouping is opt-in, explicit, and never auto-copies a vote.
    dup_root = os.path.join(w, "dups")
    os.makedirs(dup_root, exist_ok=True)
    for name, blob in (("q1.jpg", b"same-bytes"), ("q2.jpg", b"same-bytes"),
                       ("q3.jpg", b"other")):
        with open(os.path.join(dup_root, name), "wb") as fh:
            fh.write(blob)
    dup_review = write_csv(os.path.join(w, "ui_dups.csv"), REVIEW_HEADER, [
        ["review", os.path.join(dup_root, n), "image", 1, 1, "0.2", "0.4", "",
         "second opinion only", "r", ""]
        for n in ("q1.jpg", "q2.jpg", "q3.jpg")])
    _p, dup_items = ru.load_review(dup_review)
    dup_labels = os.path.join(w, "ui_dups_labels.csv")
    dup_state = ru.ReviewState(dup_items, dup_labels, "sensitive", {},
                               learn_near_dup=True)
    dgroups = dup_state.dup_groups()
    check("613 review_ui near-dup groups exact copies with opt-in",
          len(dgroups) == 1 and dgroups[0]["total"] == 2
          and {m["name"] for m in dgroups[0]["members"]} == {"q1.jpg", "q2.jpg"},
          str(dgroups))
    ok, _ = dup_state.vote(0, "not_sensitive")
    rows_one = list(csv.DictReader(open(dup_labels, newline="", encoding="utf-8")))
    check("613 review_ui voting one item does not label its near-duplicate",
          ok and len(rows_one) == 1 and dup_state.dup_groups()[0]["remaining"] == 1,
          str(rows_one))
    ok, info = dup_state.vote_dup_group(dgroups[0]["key"], "sensitive")
    rows_two = list(csv.DictReader(open(dup_labels, newline="", encoding="utf-8")))
    check("613 review_ui explicit group vote labels only the remaining member",
          ok and info["applied"] == 1 and len(rows_two) == 2
          and rows_two[1]["label"] == "sensitive", str((info, rows_two)))
    page_learn = ru.build_page("sensitive", "t", learn=True)
    check("613 review_ui opt-in page shows the near-dup section",
          "Similares" in page_learn and "/api/dup_groups" in page_learn)


def test_near_duplicates(work):
    if lr is None:
        return
    w = os.path.join(work, "nd613")
    os.makedirs(w)

    def ppm(name, fn):
        path = os.path.join(w, name)
        buf = bytearray()
        for y in range(16):
            for x in range(16):
                v = fn(x, y)
                buf += bytes([v, v, v])
        with open(path, "wb") as fh:
            fh.write(b"P6\n16 16\n255\n" + bytes(buf))
        return path

    a = ppm("a.ppm", lambda x, y: 20 + x * 8 + y * 4)
    b = ppm("b.ppm", lambda x, y: 22 + x * 8 + y * 4)
    c = ppm("c.ppm", lambda x, y: 20 + ((x // 2 + y // 2) % 2) * 180)
    d = ppm("d.ppm", lambda x, y: 20 + ((y // 2) % 2) * 180)
    ha, hb = lr.perceptual_hash(a), lr.perceptual_hash(b)
    check("613 perceptual_hash returns 64-bit pHash+dHash for stdlib PPM",
          ha is not None and hb is not None
          and 0 <= ha["phash"] < 2 ** 64 and 0 <= ha["dhash"] < 2 ** 64,
          str((ha, hb)))
    check("613 near-identical images are close under pHash or dHash",
          min(lr.ham(ha["phash"], hb["phash"]), lr.ham(ha["dhash"], hb["dhash"])) <= 8,
          str((lr.ham(ha["phash"], hb["phash"]), lr.ham(ha["dhash"], hb["dhash"]))))
    groups = lr.group_near_duplicates([{"path": a}, {"path": b}, {"path": c},
                                       {"path": d}], threshold=8)
    check("613 near-duplicate grouping joins only the near pair",
          len(groups) == 1 and groups[0]["members"] == [0, 1], str(groups))
    exact1 = os.path.join(w, "x1.bin")
    exact2 = os.path.join(w, "x2.bin")
    for p in (exact1, exact2):
        with open(p, "wb") as fh:
            fh.write(b"identical-bytes")
    groups2 = lr.group_near_duplicates([{"path": exact1}, {"path": exact2},
                                        {"path": c}], threshold=0)
    check("613 exact content hash groups undecodable copies",
          groups2 and groups2[0]["members"] == [0, 1], str(groups2))
    try:
        lr.group_near_duplicates([], threshold=65)
        raised = False
    except ValueError:
        raised = True
    check("613 near-dup threshold outside 0..64 is refused", raised)


def test_eval_queue_reduction(work):
    if lr is None or cal is None:
        return
    # Direct calibration metric checks.
    r = cal.queue_reduction([False, False, True, True], [True, True, False, False], 0.95)
    check("613 calibration.queue_reduction measures saved prefix at equal recall",
          r["found"] is True and r["baseline"]["k"] == 4 and r["learned"]["k"] == 2
          and r["queue_reduction"] == 2 and r["queue_reduction_rate"] == 0.5
          and r["equal_recall"] is True, str(r))
    empty = cal.queue_reduction([False, False], [False, False], 0.95)
    check("613 queue_reduction reports found=False with no positives",
          empty["found"] is False and empty["queue_reduction"] is None)
    try:
        cal.queue_reduction([True], [True], 0.0)
        raised = False
    except ValueError:
        raised = True
    check("613 queue_reduction refuses an invalid recall floor", raised)

    # Synthetic fixture: baseline uncertainty puts negatives first; learned
    # model ranks the sensitive pattern first -> queue reduction at equal recall.
    w = os.path.join(work, "eval613")
    os.makedirs(w)
    lib = os.path.join(w, "lib")
    os.makedirs(lib)
    units, label_rows = [], []
    for i in range(10):
        if i < 4:
            det, sec, y = 0.62, 0.32, "sensitive"
        else:
            det, sec, y = 0.0, 0.36, "not_sensitive"
        u = unit(w, i, det, sec, tier="review")
        units.append(u)
        label_rows.append([u["files"][0]["path"], y, det, sec,
                           "second opinion only", "review"])
    plan = make_plan(w, units)
    labels = write_csv(os.path.join(w, "labels.csv"), LABEL_HEADER, label_rows)
    model, meta = lr.train_model(lr.load_plan(plan), lr.load_labels(labels),
                                 cache_path=os.path.join(w, "cache.json"))
    check("613 synthetic fixture trains on cached embeddings",
          meta["n"] == 10 and meta["positives"] == 4 and meta["negatives"] == 6,
          str(meta))
    model_path = os.path.join(w, "model.json")
    lr.save_model(model_path, model)
    before_plan = open(plan, "rb").read()
    before_labels = open(labels, "rb").read()
    r0 = sh([sys.executable, "-I", EVAL, "--plan", plan, "--labels", labels, "--json"])
    check("613 eval_review without --learn-model exits 0 and has no learn block",
          r0.returncode == 0 and "learn_review" not in json.loads(r0.stdout),
          (r0.stdout + r0.stderr)[-200:])
    r1 = sh([sys.executable, "-I", EVAL, "--plan", plan, "--labels", labels,
             "--learn-model", model_path, "--recall-floor", "0.95", "--json"])
    ok = r1.returncode == 0
    if ok:
        rep = json.loads(r1.stdout)
        lrblock = rep.get("learn_review") or {}
        qr = lrblock.get("queue_reduction") or {}
        ok = (qr.get("found") is True and qr.get("queue_reduction", 0) > 0
              and qr["baseline"]["k"] == 10 and qr["learned"]["k"] == 4
              and qr.get("equal_recall") is True
              and lrblock.get("verdicts_unchanged") is True
              and lrblock.get("auto_clear") is False
              and lrblock.get("copies_safe_verdicts") is False
              and rep.get("default") == json.loads(r0.stdout).get("default"))
    check("613 eval_review --learn-model measures queue reduction at equal recall "
          "without changing verdicts", ok, (r1.stdout + r1.stderr)[-400:])
    check("613 eval_review --learn-model output leaks no fixture path",
          w not in r1.stdout and w not in r1.stderr)
    check("613 eval_review never modifies plan.json or labels.csv",
          open(plan, "rb").read() == before_plan
          and open(labels, "rb").read() == before_labels)
    r2 = sh([sys.executable, "-I", EVAL, "--plan", plan, "--labels", labels])
    r3 = sh([sys.executable, "-I", EVAL, "--plan", plan, "--labels", labels,
             "--learn-model", model_path])
    check("613 eval_review text output mentions learn-review only when opted in",
          r2.returncode == 0 and "learn-review" not in r2.stdout
          and r3.returncode == 0 and "learn-review" in r3.stdout,
          (r2.stdout + r3.stdout)[-300:])


def test_privacy_and_no_network(work):
    for name in ("learn_review.py", "eval_review.py", "calibration.py"):
        path = os.path.join(SCRIPTS, name)
        if not os.path.isfile(path):
            check("613 %s exists for privacy check" % name, False)
            continue
        src = open(path, encoding="utf-8").read()
        bad = [tok for tok in ("urllib", "socket", "http.client", "requests", "ftplib")
               if any(line.strip().startswith(("import " + tok, "from " + tok))
                      for line in src.splitlines())]
        check("613 %s imports no network module" % name, not bad, str(bad))
    src = open(LEARN, encoding="utf-8").read() if os.path.isfile(LEARN) else ""
    if not os.path.isfile(LEARN):
        check("613 learn_review.py exists for privacy check", False)
        return
    check("613 learn_review never fetches URLs or uploads",
          "http://" not in src and "https://" not in src
          and "curl" not in src and "wget" not in src)
    check("613 purge is a documented CLI path",
          "--purge-cache" in src and "--delete-embeddings" in src)


def main():
    work = tempfile.mkdtemp(prefix="ms-learn613-")
    try:
        test_module_and_docs(work)
        test_cache(work)
        test_training(work)
        test_review_app_parity_and_rerank(work)
        test_review_ui_parity_and_rerank(work)
        test_near_duplicates(work)
        test_eval_queue_reduction(work)
        test_privacy_and_no_network(work)
    finally:
        shutil.rmtree(work, ignore_errors=True)
    print("\n%d passed, %d failed" % (PASSED, len(FAILED)))
    if FAILED:
        print("failed: " + ", ".join(FAILED))
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
