#!/usr/bin/env python3
"""SENS-REVIEW-RATE (#611): local review evaluation harness + calibration framework.

Fail-before: on the pre-#611 tree `scripts/calibration.py` and
`scripts/eval_review.py` do not exist (no way to replay stored scores against
owner labels, no per-class thresholds / temperature scaling / corroboration
cutoff sweep).  All fixtures here are synthetic; no owner labels, no media, no
network.

Run: python3 -I plugins/media-sensitive/tests/test_eval_611.py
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
EVAL = os.path.join(SCRIPTS, "eval_review.py")
sys.path.insert(0, SCRIPTS)
import tiers  # noqa: E402

try:
    import calibration as cal  # noqa: E402
    CAL_ERR = None
except Exception as exc:  # noqa: BLE001 - fail-before must report, not crash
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


def unit(uid, path, tier, frames, is_video=False):
    rows = []
    for i, f in enumerate(frames):
        rows.append({
            "file": os.path.basename(path), "i": i, "t": float(i),
            "det_core": float(f.get("det_core", 0.0)),
            "det_body": float(f.get("det_body", 0.0)),
            "det_covered": float(f.get("det_covered", 0.0)),
            "second": f.get("second"),
            "top": f.get("top"),
            "tier": tier,
        })
    return {
        "id": uid, "tier": tier, "reason": "synthetic",
        "files": [{"path": path, "kind": "video" if is_video else "image",
                   "sha256": "0" * 64, "size": 1}],
        "frames": rows, "n_frames": len(rows), "n_hit_frames": 0, "first_hit_t": None,
        "max_det_core": max((r["det_core"] for r in rows), default=0.0),
        "max_second": max((r["second"] for r in rows if r["second"] is not None), default=None),
        "notes": [], "thumb": None,
    }


def make_plan(work, units):
    counts = {"sensitive": 0, "review": 0, "safe": 0}
    for u in units:
        counts[u["tier"]] = counts.get(u["tier"], 0) + 1
    plan = {
        "schema": 1, "tool": "media-sensitive", "version": "1.0.0",
        "settings": {}, "summary": {"units": len(units), "sensitive": counts["sensitive"],
                                    "review": counts["review"], "safe": counts["safe"],
                                    "skipped": 0, "excluded": 0},
        "units": units, "skipped": [], "excluded": [],
    }
    return write_json(os.path.join(work, "plan.json"), plan)


def write_labels(path, rows):
    with open(path, "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["path", "label", "max_detector", "max_second_opinion", "evidence", "tier"])
        for r in rows:
            w.writerow(r)
    return path


def synthetic_dataset(work):
    lib = os.path.join(work, "lib")
    os.makedirs(lib, exist_ok=True)
    names = ["u0.jpg", "u1.jpg", "u2.jpg", "u3.jpg", "u4.jpg", "u5.jpg"]
    paths = [os.path.join(lib, n) for n in names]
    units = [
        unit("u0", paths[0], "review", [{"det_core": 0.90, "second": 0.60, "top": "X_EXPOSED"}]),
        unit("u1", paths[1], "review", [{"det_core": 0.00, "second": 0.35}]),
        unit("u2", paths[2], "safe", [{"det_core": 0.00, "second": 0.25}]),
        unit("u3", paths[3], "review", [{"det_core": 0.00, "second": 0.40}]),
        unit("u4", paths[4], "review", [{"det_core": 0.70, "second": 0.32, "top": "X_EXPOSED"}]),
        unit("u5", paths[5], "safe", [{"det_core": 0.10, "second": 0.10}]),
    ]
    plan = make_plan(work, units)
    labels = write_labels(os.path.join(work, "labels.csv"), [
        [paths[0], "sensitive", "0.90", "0.60", "exposed region detected", "review"],
        [paths[1], "sensitive", "0.00", "0.35", "second opinion only", "review"],
        [paths[2], "sensitive", "0.00", "0.25", "second opinion only", "safe"],
        [paths[3], "not_sensitive", "0.00", "0.40", "second opinion only", "review"],
        [paths[4], "not_sensitive", "0.70", "0.32", "exposed region detected", "review"],
        [paths[5], "not_sensitive", "0.10", "0.10", "-", "safe"],
    ])
    return plan, labels, paths


def test_calibration_defaults_and_parity():
    check("611 calibration module exists (fail-before: missing)", cal is not None, CAL_ERR)
    if cal is None:
        return
    cfg = cal.DEFAULT_CONFIG
    check("611 default config keeps the 0.30 corroboration/cut/lone-second bars",
          cfg["second"]["cut"] == tiers.SECOND_CUT == 0.30
          and cfg["second"]["corroborate"] == 0.30
          and cfg["second"]["review"] == 0.30
          and cfg["second"]["temperature"] == 1.0,
          str(cfg["second"]))
    check("611 default config keeps the detector bars",
          cfg["detector"]["core"]["sensitive"] == tiers.BASE["sens_det"]
          and cfg["detector"]["core"]["strong"] == tiers.BASE["strong_det"]
          and cfg["detector"]["core"]["review"] == tiers.BASE["rev_det"]
          and cfg["detector"]["core"]["corroborate"] == tiers.BASE["rev_corr_det"]
          and cfg["detector"]["body"]["review"] == tiers.BASE["rev_body"]
          and cfg["detector"]["covered"]["review"] is None
          and cfg["detector"]["core"]["alone"] is True
          and cfg["detector"]["body"]["alone"] is False
          and cfg["detector"]["covered"]["alone"] is False,
          str(cfg["detector"]))
    # Parity with the shipped tier rule over the 114 owner-labelled points.
    with open(os.path.join(PLUGIN, "tests", "fixtures", "s-tie2-177.json"),
              encoding="utf-8") as fh:
        fx = json.load(fh)
    th = tiers.thresholds()
    bad = []
    for c in fx["cases"]:
        f = {"det_core": c["det"], "det_body": 0.0, "det_covered": 0.0, "second": c["second"]}
        if cal.frame_tier_config(f, cfg) != tiers.frame_tier(f, th):
            bad.append(c["idx"])
    check("611 default config replays the 114 owner-labelled points identically", not bad, str(bad[:5]))
    # Dense grid parity, including weak-class and boundary values.
    bad = []
    for core in (0.0, 0.29, 0.30, 0.49, 0.50, 0.59, 0.60, 0.64, 0.65, 0.84, 0.85, 1.0):
        for body in (0.0, 0.49, 0.50, 1.0):
            for covered in (0.0, 0.5, 1.0):
                for second in (None, 0.0, 0.29, 0.30, 0.35, 0.49, 0.50, 0.60, 1.0):
                    f = {"det_core": core, "det_body": body, "det_covered": covered,
                         "second": second}
                    if cal.frame_tier_config(f, cfg) != tiers.frame_tier(f, th):
                        bad.append((core, body, covered, second))
    check("611 default config matches tiers.frame_tier on the boundary grid", not bad, str(bad[:3]))
    # Unit parity (video aggregation) on a few hand-built units.
    for is_video in (False, True):
        for frames in (
            [{"det_core": 0.9, "second": 0.6, "t": 0.0}],
            [{"det_core": 0.7, "second": 0.4, "t": 0.0}, {"det_core": 0.7, "second": 0.4, "t": 2.0}],
            [{"det_core": 0.9, "second": 0.6, "t": 0.0}, {"det_core": 0.9, "second": 0.6, "t": 0.2}],
            [{"det_core": 0.0, "second": 0.4, "t": 0.0}],
        ):
            rows_a, rows_b = [], []
            for f in frames:
                row = dict(f)
                row["tier"] = tiers.frame_tier(row, th)
                rows_a.append(row)
                row2 = dict(f)
                row2["tier"] = cal.frame_tier_config(row2, cfg)
                rows_b.append(row2)
            check("611 unit parity is_video=%s frames=%d" % (is_video, len(frames)),
                  cal.unit_tier_config(rows_b, cfg, is_video)[0]
                  == tiers.unit_tier(rows_a, th, is_video)[0])


def test_weak_classes_and_temperature():
    check("611 calibration helpers exist", cal is not None
          and hasattr(cal, "validate_config") and hasattr(cal, "temp_scale")
          and hasattr(cal, "fit_temperature"))
    if cal is None:
        return
    cfg = cal.DEFAULT_CONFIG
    # A weak class can never be marked alone.
    for weak in ("body", "covered"):
        bad = json.loads(json.dumps(cfg))
        bad["detector"][weak]["alone"] = True
        try:
            cal.validate_config(bad)
            raised = False
        except ValueError as exc:
            raised = "weak" in str(exc).lower() or weak in str(exc)
        check("611 weak class %s refuses alone=true" % weak, raised)
    # And a weak class never triggers a review by itself (second below cut).
    for weak, field in (("body", "det_body"), ("covered", "det_covered")):
        f = {"det_core": 0.0, "det_body": 0.0, "det_covered": 0.0, "second": 0.1}
        f[field] = 1.0
        check("611 weak class %s alone with low second stays safe" % weak,
              cal.frame_tier_config(f, cfg) == "safe")
    check("611 core alone with second at/above the cut is review",
          cal.frame_tier_config({"det_core": 0.70, "second": 0.30}, cfg) == "review")
    # Temperature scaling: identity at 1, softens above 1, sharpens below 1.
    check("611 temp_scale T=1 is identity",
          abs(cal.temp_scale(0.5, 1.0) - 0.5) < 1e-9
          and abs(cal.temp_scale(0.8, 1.0) - 0.8) < 1e-9)
    check("611 temp_scale T>1 pulls toward 0.5",
          0.5 < cal.temp_scale(0.8, 2.0) < 0.8
          and 0.2 < cal.temp_scale(0.2, 2.0) < 0.5)
    check("611 temp_scale T<1 sharpens away from 0.5",
          cal.temp_scale(0.8, 0.5) > 0.8 and cal.temp_scale(0.2, 0.5) < 0.2)
    try:
        cal.temp_scale(0.5, 0.0)
        raised = False
    except ValueError:
        raised = True
    check("611 temp_scale refuses T<=0", raised)
    pairs = [(0.95, 0), (0.92, 0), (0.90, 0), (0.85, 0), (0.80, 1), (0.75, 1)]
    fit = cal.fit_temperature(pairs)
    check("611 fit_temperature improves NLL and finds T>1 on overconfident labels",
          fit is not None and fit["n"] == 6 and fit["temperature"] > 1.0
          and fit["nll_after"] < fit["nll_before"],
          str(fit))
    # Temperature changes replay only when configured (defaults stay 0.30/1.0).
    f = {"det_core": 0.0, "second": 0.35}
    warm = json.loads(json.dumps(cfg))
    warm["second"]["temperature"] = 0.2
    check("611 temperature scaling applies to the second score before the bars",
          cal.frame_tier_config(f, cfg) == "review"
          and cal.frame_tier_config(f, warm) == "safe")
    hot = json.loads(json.dumps(cfg))
    hot["second"]["temperature"] = 5.0
    check("611 temperature >1 can lift a low second into review",
          cal.frame_tier_config({"det_core": 0.0, "second": 0.25}, cfg) == "safe"
          and cal.frame_tier_config({"det_core": 0.0, "second": 0.25}, hot) == "review")
    # Config with a moved corroboration cutoff is accepted, defaults untouched.
    moved = cal.config_with_cutoff(cfg, 0.20)
    check("611 config_with_cutoff moves cut/corroborate/review together",
          moved["second"]["cut"] == moved["second"]["corroborate"]
          == moved["second"]["review"] == 0.20
          and cfg["second"]["cut"] == 0.30
          and tiers.SECOND_CUT == 0.30)


def test_cli_eval_and_sweep(work):
    check("611 eval_review.py exists (fail-before: missing)", os.path.isfile(EVAL))
    if not os.path.isfile(EVAL):
        return
    w = os.path.join(work, "eval611")
    plan, labels, paths = synthetic_dataset(w)
    before = open(labels, "rb").read()
    r = sh([sys.executable, "-I", EVAL, "--plan", plan, "--labels", labels, "--json"])
    check("611 eval_review.py --json exits 0", r.returncode == 0, r.stderr[-400:])
    if r.returncode != 0:
        return
    try:
        rep = json.loads(r.stdout)
    except Exception as exc:  # noqa: BLE001
        check("611 eval_review.py prints valid JSON", False, repr(exc))
        return
    m = rep.get("default", {})
    check("611 default metrics: recall 2/3, miss_rate 1/3, review_rate 1/2, flagged 2/3",
          m.get("tp") == 2 and m.get("fn") == 1 and m.get("fp") == 2 and m.get("tn") == 1
          and abs(m.get("recall", -1) - 2 / 3) < 1e-4
          and abs(m.get("miss_rate", -1) - 1 / 3) < 1e-4
          and abs(m.get("review_rate", -1) - 0.5) < 1e-4
          and abs(m.get("flagged_rate", -1) - 2 / 3) < 1e-4,
          str(m))
    at = rep.get("at_recall_floor", {})
    check("611 at recall floor 0.95 finds cutoff 0.25 with recall 1.0 and review rate 2/3",
          at.get("found") is True and abs(at.get("cutoff", -1) - 0.25) < 1e-9
          and abs(at.get("metrics", {}).get("recall", -1) - 1.0) < 1e-9
          and at.get("metrics", {}).get("miss_rate") == 0.0
          and abs(at.get("metrics", {}).get("review_rate", -1) - 2 / 3) < 1e-4
          and abs(at.get("metrics", {}).get("flagged_rate", -1) - 5 / 6) < 1e-4,
          str(at))
    check("611 report includes an in-sample temperature fit (n=6, T>0)",
          rep.get("temperature_fit") is not None
          and rep["temperature_fit"].get("n") == 6
          and rep["temperature_fit"].get("temperature", 0) > 0,
          str(rep.get("temperature_fit")))
    check("611 default JSON keeps labels local (no fixture path in stdout)",
          os.path.dirname(paths[0]) not in r.stdout
          and "u0.jpg" not in r.stdout)
    check("611 eval_review never modifies labels.csv", open(labels, "rb").read() == before)
    # Human-readable one-command output names review rate and miss rate.
    r2 = sh([sys.executable, "-I", EVAL, "--plan", plan, "--labels", labels])
    check("611 text output reports review_rate, miss_rate and recall_floor",
          r2.returncode == 0 and "review_rate" in r2.stdout
          and "miss_rate" in r2.stdout and "recall" in r2.stdout
          and "floor" in r2.stdout.lower(), r2.stdout[-400:])
    check("611 text output leaks no fixture path", os.path.dirname(paths[0]) not in r2.stdout)
    # --second-scores overrides the stored second opinion (bakeoff bridge).
    sc = os.path.join(w, "candidate.csv")
    with open(sc, "w", newline="", encoding="utf-8") as fh:
        wtr = csv.writer(fh)
        wtr.writerow(["path", "score"])
        for i, p in enumerate(paths):
            wtr.writerow([p, "0.40" if i < 3 else "0.10"])
    r3 = sh([sys.executable, "-I", EVAL, "--plan", plan, "--labels", labels,
             "--second-scores", sc, "--json"])
    ok3 = r3.returncode == 0
    if ok3:
        m3 = json.loads(r3.stdout)["default"]
        ok3 = (abs(m3["recall"] - 1.0) < 1e-9 and abs(m3["review_rate"] - 2 / 6) < 1e-4
               and abs(m3["flagged_rate"] - 3 / 6) < 1e-4)
    check("611 --second-scores replays candidate second scores through the same harness",
          ok3, (r3.stdout or r3.stderr)[-300:])
    # Candidate config JSON (0.20 cutoff) -> recall 1.0.
    cfg_path = os.path.join(w, "cand.json")
    write_json(cfg_path, cal.config_with_cutoff(cal.DEFAULT_CONFIG, 0.20))
    r4 = sh([sys.executable, "-I", EVAL, "--plan", plan, "--labels", labels,
             "--config", cfg_path, "--json"])
    ok4 = r4.returncode == 0 and abs(json.loads(r4.stdout)["default"]["recall"] - 1.0) < 1e-9
    check("611 --config evaluates a candidate cutoff config without changing defaults",
          ok4 and tiers.SECOND_CUT == 0.30, (r4.stdout or r4.stderr)[-300:])
    # --emit-config writes a candidate config and leaves defaults untouched.
    out_cfg = os.path.join(w, "emitted.json")
    r5 = sh([sys.executable, "-I", EVAL, "--plan", plan, "--labels", labels,
             "--emit-config", out_cfg, "--cutoff", "0.25"])
    ok5 = r5.returncode == 0 and os.path.isfile(out_cfg)
    if ok5:
        with open(out_cfg, encoding="utf-8") as fh:
            emitted = json.load(fh)
        ok5 = (emitted["second"]["cut"] == 0.25
               and emitted["second"]["corroborate"] == 0.25
               and emitted["second"]["review"] == 0.25
               and tiers.SECOND_CUT == 0.30
               and cal.DEFAULT_CONFIG["second"]["cut"] == 0.30)
    check("611 --emit-config writes a candidate config, defaults unchanged", ok5,
          (r5.stdout or r5.stderr)[-300:])
    # Blank label rows are skipped (safe sample template workflow).
    tmpl = write_labels(os.path.join(w, "template.csv"), [
        [paths[0], "sensitive", "0.90", "0.60", "exposed region detected", "review"],
        [paths[1], "", "0.00", "0.35", "second opinion only", "review"],
    ])
    r6 = sh([sys.executable, "-I", EVAL, "--plan", plan, "--labels", tmpl, "--json"])
    ok6 = r6.returncode == 0
    if ok6:
        rep6 = json.loads(r6.stdout)
        ok6 = rep6["sample"]["n"] == 1 and rep6["sample"]["unlabelled"] == 1
    check("611 blank label rows are counted as unlabelled and skipped", ok6,
          (r6.stdout or r6.stderr)[-300:])
    # Sampling helpers write the review_app labels header and are deterministic.
    safe_out = os.path.join(w, "safe-template.csv")
    r7 = sh([sys.executable, "-I", EVAL, "--plan", plan, "--sample-safe", "2",
             "--sample-out", safe_out, "--seed", "7"])
    ok7 = r7.returncode == 0 and os.path.isfile(safe_out)
    if ok7:
        with open(safe_out, newline="", encoding="utf-8") as fh:
            rows = list(csv.DictReader(fh))
            fh.seek(0)
            header = next(csv.reader(fh))
        ok7 = (header == ["path", "label", "max_detector", "max_second_opinion",
                          "evidence", "tier"]
               and len(rows) == 2 and all(r["tier"] == "safe" for r in rows)
               and all(r["label"] == "" for r in rows))
        first = open(safe_out, "rb").read()
        r7b = sh([sys.executable, "-I", EVAL, "--plan", plan, "--sample-safe", "2",
                  "--sample-out", safe_out, "--seed", "7"])
        ok7 = ok7 and r7b.returncode == 0 and open(safe_out, "rb").read() == first
    check("611 --sample-safe writes a deterministic labels.csv template from safe units",
          ok7, (r7.stdout or r7.stderr)[-300:])
    rev_out = os.path.join(w, "review-template.csv")
    r8 = sh([sys.executable, "-I", EVAL, "--plan", plan, "--sample-review", "1",
             "--sample-out", rev_out])
    ok8 = r8.returncode == 0 and os.path.isfile(rev_out)
    if ok8:
        with open(rev_out, newline="", encoding="utf-8") as fh:
            rows = list(csv.DictReader(fh))
        ok8 = len(rows) == 1 and rows[0]["tier"] == "review" and rows[0]["label"] == ""
    check("611 --sample-review writes a labels.csv template from review units", ok8,
          (r8.stdout or r8.stderr)[-300:])
    # Exit codes: 1 data error, 2 usage error.
    r9 = sh([sys.executable, "-I", EVAL, "--plan", plan, "--labels",
             os.path.join(w, "missing.csv")])
    check("611 missing labels exits 1", r9.returncode == 1, r9.stderr[-200:])
    r10 = sh([sys.executable, "-I", EVAL, "--bogus-flag"])
    check("611 unknown flag exits 2", r10.returncode == 2, r10.stderr[-200:])


def test_privacy_and_no_network():
    for name in ("eval_review.py", "calibration.py"):
        p = os.path.join(SCRIPTS, name)
        if not os.path.isfile(p):
            check("611 %s exists for privacy check" % name, False)
            continue
        src = open(p, encoding="utf-8").read()
        bad = [tok for tok in ("urllib", "socket", "http.client", "requests", "ftplib")
               if any(line.strip().startswith(("import " + tok, "from " + tok))
                      for line in src.splitlines())]
        check("611 %s imports no network module" % name, not bad, str(bad))
        check("611 %s never uploads" % name, "upload" not in src.lower()
              or "never upload" in src.lower() or "no upload" in src.lower())


def main():
    work = tempfile.mkdtemp(prefix="ms-eval611-")
    try:
        test_calibration_defaults_and_parity()
        test_weak_classes_and_temperature()
        test_cli_eval_and_sweep(work)
        test_privacy_and_no_network()
    finally:
        shutil.rmtree(work, ignore_errors=True)
    print("\n%d passed, %d failed" % (PASSED, len(FAILED)))
    if FAILED:
        print("failed: " + ", ".join(FAILED))
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
