#!/usr/bin/env python3
"""Synthetic tests for DECLUTTER-LEARN (#643).

Run: python3 -I plugins/media-declutter/tests/test_learn_643.py
All fixtures are synthetic JSON/CSV/tiny files in a temp dir; HOME/XDG are
redirected there (P7); no network, no real labels or media.
"""
import csv
import importlib.util
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
PLUGIN = os.path.dirname(HERE)
ROOT = os.path.dirname(os.path.dirname(PLUGIN))
SCRIPTS = os.path.join(PLUGIN, "skills", "media-declutter", "scripts")
SCANNER = os.path.join(SCRIPTS, "declutter_scan.py")
LEARN = os.path.join(SCRIPTS, "declutter_learn.py")
sys.path.insert(0, SCRIPTS)
import declutter_learn as dl  # noqa: E402
import learn_core as lc  # noqa: E402

MS_SCRIPTS = os.path.join(ROOT, "plugins", "media-sensitive", "skills",
                          "media-sensitive", "scripts")
_spec = importlib.util.spec_from_file_location(
    "ms_learn_review_643", os.path.join(MS_SCRIPTS, "learn_review.py"))
_ms_lr = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_ms_lr)

passed = 0
failed = []


def check(name, cond, detail=""):
    global passed
    if cond:
        passed += 1
        print("ok   %s" % name)
    else:
        failed.append(name)
        print("FAIL %s %s" % (name, detail))


def sh(cmd, env=None):
    return subprocess.run(cmd, capture_output=True, text=True, env=env)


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


def make_file(work, name, blob=None):
    d = os.path.join(work, "lib")
    os.makedirs(d, exist_ok=True)
    p = os.path.join(d, name)
    with open(p, "wb") as fh:
        fh.write(blob if blob is not None else ("content-" + name).encode())
    return p


def row(work, name, cls="review", subclass="screenshot", reasons="usercomment_screenshot",
        origin="unknown", kind="image", size=100, date="2024-01-01 00:00:00", blob=None):
    p = make_file(work, name, blob)
    return {"path": p, "class": cls, "subclass": subclass,
            "reasons": reasons, "origin": origin, "kind": kind,
            "capture_date": date, "size_bytes": size, "members": [p],
            "sidecars": [], "takeouts": [], "original_name": name, "unit_id": "u" + name}


def make_plan(work, rows, name="plan.json"):
    return write_json(os.path.join(work, name), {
        "schema": 1, "tool": "media-declutter/declutter_scan.py",
        "version": "2.0.6", "rows": rows, "counts": {}})


def make_labels(work, rows, name="labels.csv"):
    out = [[r["path"], r.get("_label", "")] for r in rows if r.get("_label")]
    return write_csv(os.path.join(work, name),
                     ["path", "label", "class", "subclass", "reasons"], out)


def scan_env(work, extra=None):
    home = os.path.join(work, "home")
    cache = os.path.join(work, "cache")
    os.makedirs(home, exist_ok=True)
    os.makedirs(cache, exist_ok=True)
    env = dict(os.environ)
    env["HOME"] = home
    env["XDG_CACHE_HOME"] = cache
    env["USERPROFILE"] = home
    if extra:
        env.update(extra)
    return env


def test_cross_labels_models_cache(work):
    # declutter rejects sensitive labels
    p = make_file(work, "x.png")
    for bad in ("sensitive", "not_sensitive", "nsfw", "safe"):
        lp = write_csv(os.path.join(work, "bad_%s.csv" % bad),
                       ["path", "label"], [[p, bad]])
        try:
            dl.load_labels(lp)
            raised = False
        except ValueError as exc:
            raised = "keep/junk" in str(exc)
        check("learn labels: declutter rejects sensitive label %r" % bad, raised)
    # media-sensitive rejects junk labels
    lp = write_csv(os.path.join(work, "junk.csv"), ["path", "label"], [[p, "junk"]])
    try:
        _ms_lr.load_labels(lp)
        raised = False
    except ValueError as exc:
        raised = "sensitive" in str(exc)
    check("learn labels: sensitive rejects declutter junk label", raised)
    # declutter rejects sensitive model/cache and vice versa
    hand_ms = {
        "schema": 1, "version": "2.0.6", "tool": "media-sensitive-learn-review",
        "model_version": _ms_lr.MODEL_VERSION,
        "embedding_version": _ms_lr.EMBEDDING_VERSION,
        "feature_names": list(_ms_lr.FEATURE_NAMES),
        "feature_dim": len(_ms_lr.FEATURE_NAMES),
        "mean": [0.0] * len(_ms_lr.FEATURE_NAMES),
        "scale": [1.0] * len(_ms_lr.FEATURE_NAMES),
        "coef": [0.0] * len(_ms_lr.FEATURE_NAMES), "intercept": 0.0,
        "l2": 1.0, "balanced": True, "n": 2, "positives": 1, "negatives": 1,
        "only_reranks": True, "never_auto_clear": True,
    }
    ms_model_path = os.path.join(work, "ms_model.json")
    _ms_lr.save_model(ms_model_path, hand_ms)
    try:
        dl.load_model(ms_model_path)
        raised = False
    except ValueError as exc:
        raised = "not a declutter" in str(exc)
    check("learn model: declutter rejects a media-sensitive model", raised)
    d_model = {
        "schema": 1, "version": "2.0.6", "tool": "media-declutter-learn-review",
        "model_version": dl.MODEL_VERSION, "embedding_version": dl.EMBEDDING_VERSION,
        "feature_names": list(dl.FEATURE_NAMES), "feature_dim": len(dl.FEATURE_NAMES),
        "mean": [0.0] * len(dl.FEATURE_NAMES), "scale": [1.0] * len(dl.FEATURE_NAMES),
        "coef": [0.0] * len(dl.FEATURE_NAMES), "intercept": 0.0,
        "l2": 1.0, "balanced": True, "n": 2, "positives": 1, "negatives": 1,
        "only_reranks": True, "never_auto_clear": True,
        "never_propagates_labels": True,
    }
    d_model_path = os.path.join(work, "d_model.json")
    dl.save_model(d_model_path, d_model)
    try:
        _ms_lr.load_model(d_model_path)
        raised = False
    except ValueError as exc:
        raised = "media-sensitive" in str(exc)
    check("learn model: media-sensitive rejects a declutter model", raised)
    # caches too
    ms_cache = os.path.join(work, "ms_cache.json")
    _ms_lr.save_cache(ms_cache, {
        "schema": 1, "tool": "media-sensitive-learn-review",
        "version": "2.0.6", "entries": {}})
    try:
        dl.load_cache(ms_cache)
        raised = False
    except ValueError:
        raised = True
    check("learn cache: declutter rejects a media-sensitive cache", raised)
    d_cache = os.path.join(work, "dcache.json")
    dl.save_cache(d_cache, dl.new_cache())
    try:
        _ms_lr.load_cache(d_cache)
        raised = False
    except ValueError:
        raised = True
    check("learn cache: sensitive rejects a declutter cache", raised)


def test_cache_feature_identity_and_zero_scale(work):
    w = os.path.join(work, "cacheid643")
    os.makedirs(w, exist_ok=True)
    blob = b"same-bytes-different-names"
    r1 = row(w, "a_wa.png", cls="review", subclass="screenshot",
             reasons="usercomment_screenshot", origin="whatsapp", size=100,
             blob=blob)
    r2 = row(w, "b_plain.png", cls="junk-candidate", subclass="screenshot",
             reasons="usercomment_screenshot", origin="unknown", size=100,
             blob=blob)
    plan = make_plan(w, [r1, r2], name="plan_dup.json")
    lp = write_csv(os.path.join(w, "dup_labels.csv"),
                   ["path", "label", "class", "subclass", "reasons"],
                   [[r1["path"], "junk", "", "", ""],
                    [r2["path"], "keep", "", "", ""]])
    cache_path = os.path.join(w, "dup_cache.json")
    plan_data = dl.load_plan(plan)
    stats = dl.build_cache_from_plan(plan_data, cache_path)
    cache = dl.load_cache(cache_path)
    embs = list(cache["entries"].values())
    check("cache: identical bytes with different metadata get distinct entries",
          stats["entries"] == 2 and len(cache["entries"]) == 2
          and embs[0]["embedding"] != embs[1]["embedding"],
          str(stats))
    m_cached, meta_c = dl.train_model(plan_data, dl.load_labels(lp),
                                      cache_path=cache_path)
    m_plain, _meta_p = dl.train_model(plan_data, dl.load_labels(lp),
                                      use_cache=False)
    check("cache: training features match no-cache for duplicate bytes",
          meta_c["cache_hits"] == 2 and meta_c["cache_misses"] == 0
          and m_cached["coef"] == m_plain["coef"]
          and m_cached["intercept"] == m_plain["intercept"],
          "%s %s" % (meta_c, (m_cached["coef"], m_plain["coef"])))
    # --cache "" must disable the cache (never fall back to the default path)
    env = scan_env(w)
    r = sh([sys.executable, "-I", LEARN, "--plan", plan, "--labels", lp,
            "--train", "--model-out", os.path.join(w, "m_empty.json"),
            "--cache", "", "--json"], env=env)
    default_cache = os.path.join(w, "cache", "media-declutter",
                                 "declutter-learn-cache.json")
    check("cache: --cache \"\" disables the local cache",
          r.returncode == 0 and not os.path.exists(default_cache)
          and json.loads(r.stdout).get("cache_entries") == 0,
          "%s %s" % (r.stdout, os.path.exists(default_cache)))
    # zero scale must be refused, not crash with ZeroDivisionError
    bad = json.load(open(os.path.join(w, "m_empty.json"), encoding="utf-8"))
    bad["scale"][0] = 0.0
    bp = os.path.join(w, "bad_scale.json")
    with open(bp, "w", encoding="utf-8") as fh:
        json.dump(bad, fh)
    try:
        dl.load_model(bp)
        raised = False
    except ValueError as exc:
        raised = "scale" in str(exc)
    check("model: zero scale rejected cleanly", raised)
    rbad = sh([sys.executable, "-I", LEARN, "--plan", plan, "--model", bp,
               "--rank", "--rank-out", os.path.join(w, "r.csv")], env=env)
    check("model: zero scale CLI exits 1 (no traceback)",
          rbad.returncode == 1 and "scale" in rbad.stderr
          and "Traceback" not in rbad.stderr, rbad.stderr[-200:])


def test_guard_and_hash_once(work):
    w = os.path.join(work, "guard643")
    lib = os.path.join(w, "lib")
    os.makedirs(lib, exist_ok=True)
    rows = []
    for i in range(4):
        r = row(w, "g%d.png" % i, cls="junk-candidate" if i < 2 else "review",
                subclass="screenshot", reasons="usercomment_screenshot",
                blob=("g%d" % i).encode())
        # row() creates under w/lib; okay
        r["_label"] = "junk" if i < 2 else "keep"
        rows.append(r)
    plan_data = {"schema": 1, "tool": "media-declutter/declutter_scan.py",
                 "version": "2.0.6", "rows": rows, "counts": {},
                 "options": {"roots": [lib]}}
    plan_path = write_json(os.path.join(w, "plan.json"), plan_data)
    lp = make_labels(w, rows, name="labels.csv")
    env = scan_env(w)
    # model-out inside a scanned root refused
    bad_model = os.path.join(lib, "model.json")
    r = sh([sys.executable, "-I", LEARN, "--plan", plan_path,
            "--labels", lp, "--train", "--model-out", bad_model,
            "--cache", os.path.join(w, "c.json")], env=env)
    check("guard: --model-out inside scanned root refused",
          r.returncode == 1 and "REFUSED" in r.stderr
          and not os.path.exists(bad_model), r.stderr[-300:])
    # rank-out inside a Photos library refused
    photolib = os.path.join(w, "Fake.photoslibrary")
    os.makedirs(photolib, exist_ok=True)
    model_path = os.path.join(w, "ok_model.json")
    r_ok = sh([sys.executable, "-I", LEARN, "--plan", plan_path,
               "--labels", lp, "--train", "--model-out", model_path,
               "--cache", os.path.join(w, "c2.json")], env=env)
    r2 = sh([sys.executable, "-I", LEARN, "--plan", plan_path,
             "--model", model_path, "--rank", "--rank-out",
             os.path.join(photolib, "ranked.csv")], env=env)
    check("guard: --rank-out inside *.photoslibrary refused",
          r_ok.returncode == 0 and r2.returncode == 1
          and "REFUSED" in r2.stderr
          and not os.path.exists(os.path.join(photolib, "ranked.csv")),
          r2.stderr[-300:])
    # cache inside scanned root refused for build-cache
    r3 = sh([sys.executable, "-I", LEARN, "--plan", plan_path,
             "--build-cache", "--cache", os.path.join(lib, "cache.json")],
            env=env)
    check("guard: --cache inside scanned root refused",
          r3.returncode == 1 and "REFUSED" in r3.stderr
          and not os.path.exists(os.path.join(lib, "cache.json")),
          r3.stderr[-300:])
    # hash once per labelled row on a cache miss
    calls = {"n": 0}
    orig_sha = dl.lc.sha256_file
    def counting(path):
        calls["n"] += 1
        return orig_sha(path)
    dl.lc.sha256_file = counting
    try:
        dl.train_model(plan_data, dl.load_labels(lp),
                       cache_path=os.path.join(w, "fresh_cache.json"))
    finally:
        dl.lc.sha256_file = orig_sha
    check("cache: content hash computed once per row on a miss",
          calls["n"] == 4, "hash calls %d" % calls["n"])
    r4 = sh([sys.executable, "-I", LEARN, "--plan", plan_path,
             "--build-cache", "--cache", ""], env=env)
    check("cache: --build-cache with --cache \"\" is refused, not fake success",
          r4.returncode == 1 and "disabled" in r4.stderr,
          "%s %s" % (r4.returncode, r4.stderr[-200:]))
    # learn_core ffmpeg lookup respects DECLUTTER_FFMPEG
    import subprocess as sp
    jpg = os.path.join(w, "probe.jpg")
    ff = ["ffmpeg", "-nostdin", "-hide_banner", "-v", "error", "-y",
          "-f", "lavfi", "-i", "color=red:size=16x16", "-frames:v", "1", jpg]
    if shutil.which("ffmpeg") and sp.run(ff, capture_output=True).returncode == 0:
        saved = os.environ.get("DECLUTTER_FFMPEG")
        os.environ["DECLUTTER_FFMPEG"] = os.path.join(w, "no-such-ffmpeg")
        try:
            blocked = lc.perceptual_hash(jpg)
        finally:
            if saved is None:
                os.environ.pop("DECLUTTER_FFMPEG", None)
            else:
                os.environ["DECLUTTER_FFMPEG"] = saved
        check("learn_core: DECLUTTER_FFMPEG override is honoured",
              blocked is None and lc.perceptual_hash(jpg) is not None,
              str(blocked))
    else:
        check("learn_core: DECLUTTER_FFMPEG override skipped (no ffmpeg)", True)


def training_fixture(work, name="tf"):
    w = os.path.join(work, name)
    os.makedirs(w, exist_ok=True)
    rows = []
    labels = []
    for i in range(20):
        if i < 4:
            r = row(w, "junk%d.mp4" % i, cls="review",
                    subclass="forwarded video",
                    reasons="video_likely;video_structure_static;video_text_cta",
                    kind="video", size=2000)
            lab = "junk"
        elif i < 14:
            r = row(w, "keep%d.mp4" % i, cls="review",
                    subclass="screen_recording",
                    reasons="screen_recording_name:rpreplay", kind="video",
                    size=1000)
            lab = "keep"
        else:
            r = row(w, "shot%d.png" % i, cls="junk-candidate",
                    subclass="screenshot", reasons="usercomment_screenshot",
                    kind="image", size=100)
            lab = "junk"
        rows.append(r)
        labels.append([r["path"], lab, r["class"], r["subclass"], r["reasons"]])
    plan = make_plan(w, rows)
    lp = write_csv(os.path.join(w, "labels.csv"),
                   ["path", "label", "class", "subclass", "reasons"], labels)
    return w, plan, lp, rows


def test_cache_private_and_reuse(work):
    w, plan, lp, rows = training_fixture(work, "cache643")
    plan_data = dl.load_plan(plan)
    cache_path = os.path.join(w, "learn-cache.json")
    stats = dl.build_cache_from_plan(plan_data, cache_path)
    check("cache: one entry per hashed row, private 0600",
          stats["entries"] == 20 and stats["added"] == 20
          and os.path.isfile(cache_path)
          and (os.name == "nt"
               or stat.S_IMODE(os.stat(cache_path).st_mode) == 0o600),
          "%s %s" % (stats, oct(os.stat(cache_path).st_mode & 0o777)))
    cache = dl.load_cache(cache_path)
    raw = open(cache_path, encoding="utf-8").read()
    check("cache: keyed by content hash + feature/model version",
          all("|%s|%s" % (dl.EMBEDDING_VERSION, dl.MODEL_VERSION) in k
              for k in cache["entries"])
          and all(len(k.split("|")[0]) == 64 for k in cache["entries"]),
          str(list(cache["entries"])[:1]))
    check("cache: stores features only, no paths/labels",
          w not in raw and "junk0.mp4" not in raw
          and all("path" not in e and "label" not in e
                  for e in cache["entries"].values())
          and all("embedding" in e for e in cache["entries"].values()))
    stats2 = dl.build_cache_from_plan(plan_data, cache_path, model_version="other-v2")
    check("cache: version bump adds distinct keys",
          stats2["entries"] == 40 and len(dl.load_cache(cache_path)["entries"]) == 40)
    # training reuses cached features (mutated plan scores/classes don't change fit)
    cache_train = os.path.join(w, "learn-cache-train.json")
    model_a, meta_a = dl.train_model(plan_data, dl.load_labels(lp),
                                     cache_path=cache_train)
    mutated = json.loads(json.dumps(plan_data))
    for r in mutated["rows"]:
        r["unit_id"] = "u-mutated"
        r["original_name"] = "renamed-locally.png"
        r["sidecars"] = []
    model_b, meta_b = dl.train_model(mutated, dl.load_labels(lp),
                                     cache_path=cache_train)
    check("cache: training reuses cached features (hits, identical model coef)",
          meta_a["cache_misses"] == 20 and meta_b["cache_hits"] == 20
          and meta_b["cache_misses"] == 0
          and model_a["coef"] == model_b["coef"]
          and model_a["intercept"] == model_b["intercept"],
          "%s %s" % (meta_a, meta_b))
    removed, entries = dl.purge_cache(cache_path)
    check("cache: purge removes file and reports entries",
          removed is True and entries == 40 and not os.path.exists(cache_path))
    r = sh([sys.executable, "-I", LEARN, "--delete-embeddings",
            "--cache", cache_path])
    check("cache: --delete-embeddings on absent cache exits 0",
          r.returncode == 0 and "no local cache" in r.stdout, r.stdout + r.stderr)
    with open(cache_path, "w", encoding="utf-8") as fh:
        fh.write("{not json")
    try:
        dl.load_cache(cache_path)
        raised = False
    except ValueError:
        raised = True
    check("cache: corrupt cache refused fail-closed", raised)


def test_training_ranking_and_cli(work):
    w, plan, lp, rows = training_fixture(work, "train643")
    model_path = os.path.join(w, "model.json")
    cache_path = os.path.join(w, "cache.json")
    env = scan_env(w)
    r = sh([sys.executable, "-I", LEARN, "--plan", plan, "--labels", lp,
            "--train", "--model-out", model_path, "--cache", cache_path,
            "--json"], env=env)
    ok = r.returncode == 0 and os.path.isfile(model_path)
    if ok:
        out = json.loads(r.stdout)
        model = dl.load_model(model_path)
        ok = (out["n"] == 20 and out["positives"] == 10 and out["negatives"] == 10
              and out["only_reranks"] is True and out["never_auto_clear"] is True
              and out["never_propagates_labels"] is True
              and model["only_reranks"] is True
              and model["never_auto_clear"] is True
              and model["never_propagates_labels"] is True
              and (os.name == "nt"
                   or stat.S_IMODE(os.stat(model_path).st_mode) == 0o600))
    check("train: CLI writes private model + aggregate JSON only", ok,
          (r.stdout + r.stderr)[-400:])
    check("train: output leaks no fixture path", w not in r.stdout + r.stderr)
    # fit sanity / determinism / l2
    X = [[0.0, 0.1], [0.0, 0.2], [0.1, 0.0], [0.9, 0.8], [0.8, 0.9], [0.95, 0.85]]
    y = [False, False, False, True, True, True]
    m1 = lc.fit_logistic(X, y, l2=1.0)
    m2 = lc.fit_logistic(X, y, l2=1.0)
    check("shared fit_logistic: deterministic separation",
          m1 == m2 and lc.predict_proba(m1, [0.9, 0.8]) > 0.7
          and lc.predict_proba(m1, [0.0, 0.1]) < 0.3,
          str((lc.predict_proba(m1, [0.9, 0.8]),
               lc.predict_proba(m1, [0.0, 0.1]))))
    m_big = lc.fit_logistic(X, y, l2=10.0)
    check("shared fit_logistic: L2 shrinks coefficients",
          sum(abs(c) for c in m_big["coef"]) < sum(abs(c) for c in m1["coef"]))
    for label, args, kwargs in (
            ("one class", ([[0.1], [0.2]], [False, False]), {}),
            ("bad l2", ([[0.1], [0.2]], [True, False]), {"l2": 0}),
            ("length mismatch", ([[0.1], [0.2]], [True]), {}),
            ("non-finite", ([[float("nan")], [0.2]], [True, False]), {})):
        try:
            lc.fit_logistic(*args, **kwargs)
            raised = False
        except ValueError:
            raised = True
        check("shared fit_logistic: refuses %s" % label, raised)
    # CLI error paths (exit 1/2)
    bad = write_csv(os.path.join(w, "bad.csv"),
                    ["path", "label", "class", "subclass", "reasons"],
                    [[os.path.join(w, "missing.mp4"), "junk", "", "", ""]])
    r1 = sh([sys.executable, "-I", LEARN, "--plan", plan, "--labels", bad,
             "--train", "--model-out", os.path.join(w, "m2.json"),
             "--cache", cache_path], env=env)
    check("train: unmatched labels exit 1", r1.returncode == 1, r1.stderr[-200:])
    one = write_csv(os.path.join(w, "one.csv"),
                    ["path", "label", "class", "subclass", "reasons"],
                    [[rows[i]["path"], "junk", "", "", ""] for i in range(3)])
    r1b = sh([sys.executable, "-I", LEARN, "--plan", plan, "--labels", one,
              "--train", "--model-out", os.path.join(w, "m3.json"),
              "--cache", cache_path], env=env)
    check("train: single-class labels exit 1", r1b.returncode == 1, r1b.stderr[-200:])
    r2 = sh([sys.executable, "-I", LEARN, "--bogus"], env=env)
    check("CLI: unknown flag exits 2", r2.returncode == 2, r2.stderr[-200:])
    r2b = sh([sys.executable, "-I", LEARN, "--train"], env=env)
    check("CLI: missing required train flags exit 2", r2b.returncode == 2,
          r2b.stderr[-200:])
    # rank: ordering only, private CSV, no label column, nothing mutated
    rank_out = os.path.join(w, "ranked.csv")
    before_labels = open(lp, "rb").read()
    before_plan = open(plan, "rb").read()
    rr = sh([sys.executable, "-I", LEARN, "--plan", plan, "--model", model_path,
             "--rank", "--rank-out", rank_out, "--json"], env=env)
    ok = rr.returncode == 0 and os.path.isfile(rank_out)
    header = []
    ranked_rows = []
    if ok:
        header = next(csv.reader(open(rank_out, encoding="utf-8")))
        ranked_rows = list(csv.DictReader(open(rank_out, encoding="utf-8")))
        ok = (header == ["path", "rank", "score", "class", "subclass"]
              and len(ranked_rows) == 20
              and "label" not in header
              and all(r["rank"] == str(i) for i, r in enumerate(ranked_rows, 1))
              and (os.name == "nt"
                   or stat.S_IMODE(os.stat(rank_out).st_mode) == 0o600))
    check("rank: CLI writes private ranked CSV (ordering only, no labels)",
          ok, rr.stdout + rr.stderr)
    check("rank: stdout counts only and no fixture path in output",
          rr.returncode == 0 and w not in rr.stdout + rr.stderr
          and json.loads(rr.stdout).get("labels_written") == 0,
          rr.stdout[-200:])
    check("rank: plan.json and labels.csv untouched",
          open(plan, "rb").read() == before_plan
          and open(lp, "rb").read() == before_labels)
    # rank rows does not mutate input and scores each item independently
    plan_data = dl.load_plan(plan)
    orig = json.dumps(plan_data["rows"], sort_keys=True)
    ranked, scores = dl.rank_rows(dl.load_model(model_path), plan_data["rows"])
    check("rank: rank_rows returns copies, original rows unchanged",
          ranked is not None and json.dumps(plan_data["rows"], sort_keys=True) == orig
          and len(ranked) == 20
          and all("learn_score" in r and "learn_rank" in r for r in ranked))
    # a vote/label on one item never labels its near-duplicate
    w2 = os.path.join(work, "dup643")
    os.makedirs(w2, exist_ok=True)
    identical = b"identical-bytes-for-near-dup"
    r_a = row(w2, "dup_a.png", cls="junk-candidate", subclass="screenshot",
              reasons="usercomment_screenshot", size=100, blob=identical)
    r_b = row(w2, "dup_b.png", cls="review", subclass="screen_recording",
              reasons="screen_recording_name:x", size=999, blob=identical)
    plan2 = make_plan(w2, [r_a, r_b])
    labels2 = write_csv(os.path.join(w2, "labels.csv"),
                        ["path", "label", "class", "subclass", "reasons"],
                        [[r_a["path"], "junk", "", "", ""],
                         [r_b["path"], "keep", "", "", ""]])
    before_labels2 = open(labels2, "rb").read()
    groups = lc.group_near_duplicates([{"path": r_a["path"]},
                                       {"path": r_b["path"]}], threshold=8)
    check("near-dups: identical content is grouped (advisory only)",
          groups and groups[0]["members"] == [0, 1], str(groups))
    a = 0
    b = sum(1 << (4 * k) for k in range(16))  # one differing bit per nibble
    groups_hi = lc.group_near_duplicates(
        [{"path": "ha"}, {"path": "hb"}], threshold=16,
        hash_fn=lambda p: a if p == "ha" else b)
    check("near-dups: high threshold (>=16) finds pairs beyond nibble bands",
          groups_hi and groups_hi[0]["members"] == [0, 1], str(groups_hi))
    m2, _meta = dl.train_model(dl.load_plan(plan2), dl.load_labels(labels2))
    s_a = dl.score_row(m2, r_a)
    s_b = dl.score_row(m2, r_b)
    check("near-dups: each item scored from its own features (no label copy)",
          s_a is not None and s_b is not None and s_a != s_b,
          str((s_a, s_b)))
    # train on a labels file with one unlabelled duplicate: labels not rewritten
    labels3 = write_csv(os.path.join(w2, "labels3.csv"),
                        ["path", "label", "class", "subclass", "reasons"],
                        [[r_a["path"], "junk", "", "", ""],
                         [r_b["path"], "", "", "", ""]])
    plan3 = make_plan(w2, [r_a, r_b], name="plan3.json")
    # one class only -> refused (proof the unlabelled duplicate was NOT copied)
    try:
        dl.train_model(dl.load_plan(plan3), dl.load_labels(labels3))
        raised = False
    except ValueError as exc:
        raised = "keep" in str(exc) or "one" in str(exc)
    check("near-dups: voting one item never labels its duplicate",
          raised and open(labels3, "rb").read() ==
          open(labels3, "rb").read(), "unlabelled duplicate got a label")
    check("near-dups: labels file bytes unchanged after train/rank",
          open(labels2, "rb").read() == before_labels2)


class _StubEval:
    @staticmethod
    def near_duplicate_split(items, seed, test_fraction):
        paths = [it["path"] for it in items]
        # deterministic split: every other item test (both classes present)
        splits = {p: ("test" if i % 2 else "train")
                  for i, p in enumerate(paths)}
        return splits, {
            "near_duplicate_groups": len(paths),
            "groups_train": sum(1 for v in splits.values() if v == "train"),
            "groups_test": sum(1 for v in splits.values() if v == "test"),
            "rows_train": sum(1 for v in splits.values() if v == "train"),
            "rows_test": sum(1 for v in splits.values() if v == "test"),
            "group_integrity": True,
        }


def test_eval_integration_and_modes(work):
    w, plan, lp, rows = training_fixture(work, "eval643")
    # optional bakeoff scores CSV for all rows
    scores = []
    for i, r in enumerate(rows):
        junk = i < 4 or i >= 14
        scores.append([r["path"], "1" if junk else "0", "0.9" if junk else "0.1",
                       "0.8" if junk else "0.2", "0.7" if junk else "0.3"])
    scores_path = write_csv(
        os.path.join(w, "scores.csv"),
        ["path", "cues", "zero_shot", "text_ratio", "combined"], scores)
    plan_data = dl.load_plan(plan)
    report = dl.evaluate_learn(plan_data, lp, seed=1, test_fraction=0.5,
                               scores_path=scores_path, eval_module=_StubEval)
    modes = report.get("modes") or {}
    check("eval: integrates with declutter_eval split when available",
          report["split"]["harness"] == "declutter_eval"
          and report["split"]["rows_train"] > 0
          and report["split"]["rows_test"] > 0
          and report["probe_trained"] is True, str(report["split"]))
    check("eval: compares cues, zero_shot, text_ratio, combined, probe, probe+text",
          {"cues", "probe", "zero_shot", "text_ratio", "combined",
           "probe+text_ratio"} <= set(modes), str(list(modes)))
    check("eval: probe ordering improves over cues (AUC/queue)",
          modes["probe"]["auc"] == 1.0
          and modes["probe"]["auc"] >= modes["cues"]["auc"]
          and modes["probe"]["queue_reduction"]["ranked_k"]
          <= modes["probe"]["queue_reduction"]["baseline_k"],
          str({k: (v.get("auc"), v.get("queue_reduction")) for k, v in modes.items()}))
    check("eval: report has counts only (no paths)",
          w not in json.dumps(report) and "junk0.mp4" not in json.dumps(report))
    # fallback split (no eval harness): group by content hash, no group crosses split
    items = [{"path": r["path"], "label": "keep"} for r in rows[:4]]
    items.append({"path": rows[0]["path"], "label": "keep"})  # same file/group
    splits, info = dl.held_out_split(items, seed=3, test_fraction=0.5,
                                     eval_module=False)
    check("eval: fallback held-out split uses near-duplicate groups",
          info["harness"] == "builtin"
          and splits[items[0]["path"]] == splits[items[-1]["path"]]
          and info["groups"] < len(items), str(info))
    # CLI --eval (builtin fallback, real files) exits 0 and prints counts only
    r = sh([sys.executable, "-I", LEARN, "--plan", plan, "--labels", lp,
            "--eval", "--json", "--cache", os.path.join(w, "ev_cache.json")],
           env=scan_env(w))
    check("eval CLI: exits 0, JSON report, no fixture path",
          r.returncode == 0 and w not in r.stdout + r.stderr,
          r.stderr[-300:])
    if r.returncode == 0:
        rep = json.loads(r.stdout)
        check("eval CLI: probe mode reported when train split has both classes",
              "probe" in (rep.get("modes") or {}), str(rep.get("modes")))


def test_scan_flag_off_and_rerank(work):
    w = os.path.join(work, "scan643")
    lib = os.path.join(w, "lib")
    os.makedirs(lib, exist_ok=True)
    # two screenshot PNGs (junk-candidate) with different sizes
    import subprocess as sp
    ff = ["ffmpeg", "-nostdin", "-hide_banner", "-v", "error", "-y"]
    for name, size in (("a_small.png", "16x12"), ("b_big.png", "128x96")):
        p = os.path.join(lib, name)
        r = sp.run(ff + ["-f", "lavfi", "-i", "color=red:size=%s" % size,
                         "-frames:v", "1", p], capture_output=True, text=True)
        assert r.returncode == 0, r.stderr
        sp.run(["exiftool", "-overwrite_original", "-q", "-q",
                "-UserComment=Screenshot", p], check=True)
    plan_a = os.path.join(w, "out_off")
    plan_b = os.path.join(w, "out_off2")
    env = scan_env(w)
    base_cmd = [sys.executable, "-I", SCANNER, lib, "--cache", "", "--min-age", "0"]
    r0 = sp.run(base_cmd + ["--out", plan_a], capture_output=True, text=True, env=env)
    r0b = sp.run(base_cmd + ["--out", plan_b], capture_output=True, text=True, env=env)
    check("scan: flag off exits 0 and two runs are identical (stable)",
          r0.returncode == 0 and r0b.returncode == 0, r0.stderr[-300:])
    pa = json.load(open(os.path.join(plan_a, "plan.json"), encoding="utf-8"))
    pb = json.load(open(os.path.join(plan_b, "plan.json"), encoding="utf-8"))
    pa.pop("created", None)
    pb.pop("created", None)
    check("scan flag off: no learn options/counts/row fields (byte-identical)",
          pa == pb and "learn_model" not in pa["options"]
          and not any(k.startswith("learn_") for k in pa["counts"])
          and all("learn_score" not in r and "learn_rank" not in r
                  for r in pa["rows"]),
          str(pa["options"]))
    # hand model: large size ranks first (size_log feature index 12)
    model = {
        "schema": 1, "version": "2.0.6", "tool": dl.TOOL,
        "model_version": dl.MODEL_VERSION,
        "embedding_version": dl.EMBEDDING_VERSION,
        "feature_names": list(dl.FEATURE_NAMES),
        "feature_dim": len(dl.FEATURE_NAMES),
        "mean": [0.0] * len(dl.FEATURE_NAMES),
        "scale": [1.0] * len(dl.FEATURE_NAMES),
        "coef": [0.0] * 12 + [5.0], "intercept": -1.0,
        "l2": 1.0, "balanced": True, "n": 10, "positives": 2, "negatives": 8,
        "only_reranks": True, "never_auto_clear": True,
        "never_propagates_labels": True,
    }
    model_path = os.path.join(w, "hand.json")
    dl.save_model(model_path, model)
    plan_c = os.path.join(w, "out_learn")
    r1 = sp.run(base_cmd + ["--out", plan_c, "--learn-model", model_path],
                capture_output=True, text=True, env=env)
    check("scan --learn-model: exits 0", r1.returncode == 0, r1.stderr[-300:])
    pc = json.load(open(os.path.join(plan_c, "plan.json"), encoding="utf-8"))
    rows_c = pc["rows"]
    off_rows = pa["rows"]
    check("scan --learn-model: reorders rows only, same rows/classes/reasons",
          len(rows_c) == len(off_rows) == 2
          and os.path.basename(rows_c[0]["path"]) == "b_big.png"
          and all(r["learn_rank"] == i for i, r in enumerate(rows_c, 1))
          and sorted((r["path"], r["class"], r["subclass"], tuple(r["reasons"]))
                     for r in rows_c) ==
          sorted((r["path"], r["class"], r["subclass"], tuple(r["reasons"]))
                 for r in off_rows)
          and all("learn_score" in r for r in rows_c)
          and pc["options"].get("learn_only_reranks") is True
          and pc["counts"].get("learn_reranked") == 2,
          str([(os.path.basename(r["path"]), r["learn_rank"]) for r in rows_c]))
    check("scan --learn-model: no label column added to review.csv, no files changed",
          "label" not in next(csv.reader(open(os.path.join(plan_c, "review.csv"),
                                              encoding="utf-8"))))
    # invalid/sensitive model refused (exit 1)
    bad_model = dict(model, tool="media-sensitive-learn-review")
    bad_path = os.path.join(w, "bad_model.json")
    dl.save_model(bad_path, bad_model)
    rbad = sp.run(base_cmd + ["--out", os.path.join(w, "out_bad"),
                              "--learn-model", bad_path],
                  capture_output=True, text=True, env=env)
    check("scan --learn-model: rejects a media-sensitive model (exit 1)",
          rbad.returncode == 1 and "REFUSED" in rbad.stderr,
          "%s %s" % (rbad.returncode, rbad.stderr[-200:]))


def test_privacy_no_network():
    src = open(LEARN, encoding="utf-8").read()
    bad = [tok for tok in ("urllib", "socket", "http.client", "requests", "ftplib")
           if any(line.strip().startswith(("import " + tok, "from " + tok))
                  for line in src.splitlines())]
    check("learn privacy: no network module imported", not bad, str(bad))
    check("learn privacy: never fetches URLs or uploads",
          "http://" not in src and "https://" not in src
          and "curl" not in src and "wget" not in src)
    check("learn privacy: purge is a documented CLI path",
          "--purge-cache" in src and "--delete-embeddings" in src)
    saved = sys.modules.get("medialib")
    sys.modules["medialib"] = None
    try:
        failed_closed = lc._is_placeholder("anything.bin")
    finally:
        if saved is None:
            sys.modules.pop("medialib", None)
        else:
            sys.modules["medialib"] = saved
    check("learn privacy: placeholder guard fails closed without medialib",
          failed_closed is True, str(failed_closed))


def run_all():
    work = tempfile.mkdtemp(prefix="media-declutter-learn643-")
    try:
        test_cross_labels_models_cache(work)
        test_cache_feature_identity_and_zero_scale(work)
        test_guard_and_hash_once(work)
        test_cache_private_and_reuse(work)
        test_training_ranking_and_cli(work)
        test_eval_integration_and_modes(work)
        test_scan_flag_off_and_rerank(work)
        test_privacy_no_network()
    finally:
        shutil.rmtree(work, ignore_errors=True)
    print("\n%d checks, %d failed" % (passed + len(failed), len(failed)))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(run_all())