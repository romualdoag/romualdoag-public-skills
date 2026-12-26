#!/usr/bin/env python3
"""Local review-evaluation harness for media-sensitive (SENS-REVIEW-RATE #611).

Usage:
  python3 -I scripts/eval_review.py --plan OUT/plan.json --labels labels.csv
  python3 -I scripts/eval_review.py --plan OUT/plan.json --labels labels.csv --json
  python3 -I scripts/eval_review.py --plan OUT/plan.json --labels labels.csv \
      --config candidate.json --recall-floor 0.95 --sweep-corroboration
  python3 -I scripts/eval_review.py --plan OUT/plan.json --sample-safe 100 \
      --sample-out labels-safe.csv [--seed 7]
  python3 -I scripts/eval_review.py --plan OUT/plan.json --sample-review 100 \
      --sample-out labels-review.csv

What it does
  * replays the STORED scores in plan.json (per-frame det_core/det_body/
    det_covered/second) through the current tier rules or a candidate
    calibration config (scripts/calibration.py);
  * joins the owner's local labels.csv (review_app format: path,label,...) to
    plan units and reports recall, miss_rate, review_rate, flagged_rate and
    precision - plus a stratified estimate when the labels carry `tier`;
  * reports the review rate at a fixed recall floor by sweeping the unified
    0.30 corroboration/cut/lone-second cutoff on those labels;
  * fits temperature scaling for the second score (in-sample NLL) and can
    emit a candidate config file; the shipped thresholds never change here;
  * --second-scores FILE (path,score) lets a bakeoff candidate's second score
    replace the stored second opinion for the same replay (#612 bridge).

Privacy: local only, stdlib only, never touches the network.  The labels file
is read and never modified; stdout/JSON contain aggregate counts/metrics only
(no paths, no per-item labels).  `--list-missed` is the only opt-in that
prints local paths, to stdout, and never in the JSON report.

Exit codes: 0 ok, 1 refused/failed (bad data, unmatched labels, unreadable
plan/labels), 2 usage error.
"""
import argparse
import csv
import json
import os
import random
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import calibration as cal  # noqa: E402
import medialib as ml  # noqa: E402

LABELS_HEADER = ["path", "label", "max_detector", "max_second_opinion",
                 "evidence", "tier"]
LABEL_YES = {"sensitive", "yes", "y", "1", "true", "nsfw"}
LABEL_NO = {"not_sensitive", "not sensitive", "no", "n", "0", "false", "safe", "keep"}
RECALL_FLOOR_DEFAULT = 0.95


def _key(path):
    try:
        return ml.norm_path_key(path)
    except Exception:  # noqa: BLE001 - fall back to a plain normalized path
        return os.path.normcase(os.path.abspath(path))


def load_plan(path):
    try:
        with open(path, encoding="utf-8") as fh:
            plan = json.load(fh)
    except (OSError, ValueError) as exc:
        raise ValueError("cannot read plan.json: %s" % exc)
    if not isinstance(plan, dict) or not isinstance(plan.get("units"), list):
        raise ValueError("plan.json has no `units` list")
    return plan


def unit_main_path(unit):
    files = unit.get("files") or []
    if not files or not isinstance(files[0], dict) or not files[0].get("path"):
        return None
    return files[0]["path"]


def unit_is_video(unit):
    p = unit_main_path(unit) or ""
    ext = os.path.splitext(p)[1].lower().lstrip(".")
    return ext in ml.VIDEO_EXT


def unit_max_scores(unit):
    frames = unit.get("frames") or []
    det = max((float(f.get("det_core") or 0.0) for f in frames),
              default=float(unit.get("max_det_core") or 0.0))
    sec_vals = [float(f["second"]) for f in frames if f.get("second") is not None]
    if sec_vals:
        sec = max(sec_vals)
    else:
        sec = unit.get("max_second")
    return det, (None if sec is None else float(sec))


def unit_evidence(unit):
    tops = [f.get("top") for f in (unit.get("frames") or []) if f.get("top")]
    if any(str(t).endswith("_EXPOSED") for t in tops):
        return "exposed region detected"
    if any(str(t).endswith("_COVERED") for t in tops):
        return "covered region detected"
    return "second opinion only" if unit.get("tier") != "safe" else "-"


def load_labels(path):
    """Read labels.csv -> (rows, unlabelled). Rows carry path,label(bool),tier."""
    try:
        fh = open(path, newline="", encoding="utf-8-sig")
    except OSError as exc:
        raise ValueError("cannot read labels.csv: %s" % exc)
    with fh:
        reader = csv.DictReader(fh)
        if not reader.fieldnames or "path" not in reader.fieldnames \
                or "label" not in reader.fieldnames:
            raise ValueError("labels.csv needs `path` and `label` columns")
        rows, unlabelled = [], 0
        for lineno, row in enumerate(reader, 2):
            p = (row.get("path") or "").strip()
            if not p:
                continue
            raw = (row.get("label") or "").strip().lower()
            if not raw:
                unlabelled += 1
                continue
            if raw in LABEL_YES:
                y = True
            elif raw in LABEL_NO:
                y = False
            else:
                raise ValueError("labels.csv row %d has unknown label %r "
                                 "(use sensitive / not_sensitive)" % (lineno, raw[:30]))
            rows.append({
                "path": p, "label": y,
                "tier": (row.get("tier") or "").strip(),
                "max_detector": row.get("max_detector"),
                "max_second_opinion": row.get("max_second_opinion"),
            })
    if not rows:
        raise ValueError("labels.csv has no labelled rows (all blank?)")
    return rows, unlabelled


def load_second_scores(path):
    """Optional candidate second-score map: path,score -> {normkey: float}."""
    try:
        fh = open(path, newline="", encoding="utf-8-sig")
    except OSError as exc:
        raise ValueError("cannot read second-scores file: %s" % exc)
    out = {}
    with fh:
        reader = csv.DictReader(fh)
        cols = reader.fieldnames or []
        score_col = "score" if "score" in cols else ("second" if "second" in cols else None)
        if "path" not in cols or score_col is None:
            raise ValueError("second-scores file needs `path` and `score` columns")
        for lineno, row in enumerate(reader, 2):
            p = (row.get("path") or "").strip()
            raw = (row.get(score_col) or "").strip()
            if not p or not raw:
                continue
            try:
                val = float(raw)
            except ValueError:
                raise ValueError("second-scores row %d is not a number" % lineno)
            if not (0.0 <= val <= 1.0):
                raise ValueError("second-scores row %d is outside [0, 1]" % lineno)
            out[_key(p)] = val
    return out


def build_items(plan, labels, second_scores=None):
    by_key = {}
    for u in plan["units"]:
        p = unit_main_path(u)
        if p:
            by_key[_key(p)] = u
    items, unmatched, overrides = [], 0, 0
    for row in labels:
        u = by_key.get(_key(row["path"]))
        if u is None:
            unmatched += 1
            continue
        frames = [dict(f) for f in (u.get("frames") or [])]
        if not frames:
            # Degraded fallback: labels.csv carries unit maxima; replay as a
            # single image-like frame (no video aggregation possible).
            det = row.get("max_detector")
            sec = row.get("max_second_opinion")
            try:
                det = float(det) if det not in (None, "") else 0.0
            except ValueError:
                det = 0.0
            try:
                sec = float(sec) if sec not in (None, "") else None
            except ValueError:
                sec = None
            frames = [{"det_core": det, "det_body": 0.0, "det_covered": 0.0,
                       "second": sec, "top": None, "t": 0.0}]
        if second_scores is not None:
            override = second_scores.get(_key(row["path"]))
            if override is not None:
                overrides += 1
                for f in frames:
                    f["second"] = override
        items.append({
            "path": row["path"], "unit": u, "label": row["label"],
            "stratum": row["tier"] or (u.get("tier") or ""),
            "is_video": unit_is_video(u), "frames": frames,
        })
    if unmatched:
        raise ValueError("%d labelled row(s) do not match any unit in plan.json "
                         "(%d matched); use the same scan output and labels.csv"
                         % (unmatched, len(items)))
    return items, overrides


def replay(items, cfg):
    pairs = []
    for it in items:
        tier, _reason = cal.unit_tier_config(it["frames"], cfg, it["is_video"])
        pairs.append((it["label"], tier))
    return cal.metrics(pairs)


def baseline_queue_key(item):
    """Review UI uncertainty order (mirrors review_app._sort_key)."""
    det, sec = unit_max_scores(item["unit"])
    u = 1.0 if sec is None else abs(det - sec)
    avg = (det + (sec if sec is not None else det)) / 2.0
    return (-u, abs(avg - 0.5), item["path"])


def learn_review_report(items, cfg, model_path, floor=RECALL_FLOOR_DEFAULT):
    """Opt-in re-rank evaluation: queue effort at equal recall (#613).

    The logistic model only reorders the review queue; predicted tiers and
    labels are untouched, nothing is auto-cleared and no safe verdict is
    copied to a near-duplicate.  Queue scope = labelled items replayed as
    `review` under `cfg`.  Returns aggregate metrics only (no paths).
    """
    import learn_review as lr
    model = lr.load_model(model_path)
    queue = []
    for it in items:
        tier, _reason = cal.unit_tier_config(it["frames"], cfg, it["is_video"])
        if tier == "review":
            queue.append(it)
    scored = [(it, lr.score_unit(model, it["unit"])) for it in queue]
    base_order = sorted(queue, key=baseline_queue_key)
    learned_order = sorted(
        scored,
        key=lambda pair: (-(pair[1] if pair[1] is not None else -1.0),
                          baseline_queue_key(pair[0])))
    base_labels = [bool(it["label"]) for it in base_order]
    learned_labels = [bool(it["label"]) for it, _s in learned_order]
    reduction = cal.queue_reduction(base_labels, learned_labels, floor)
    return {
        "enabled": True,
        "model": {
            "n": model.get("n"), "positives": model.get("positives"),
            "negatives": model.get("negatives"), "l2": model.get("l2"),
            "embedding_version": model.get("embedding_version"),
            "model_version": model.get("model_version"),
            "feature_dim": model.get("feature_dim"),
        },
        "queue_scope": "labelled items replayed as review",
        "n_queue": len(queue),
        "positives_in_queue": reduction.get("positives"),
        "baseline_order": "uncertainty",
        "target_recall": float(floor),
        "queue_reduction": reduction,
        "verdicts_unchanged": True,
        "auto_clear": False,
        "copies_safe_verdicts": False,
        "note": "re-rank only: predicted tiers and labels are unchanged; "
                "never auto-clears or copies a safe verdict to a near-duplicate",
    }


def weighted_estimate(plan, items, cfg):
    """Stratified library estimate when labels carry a plan tier stratum."""
    counts = {}
    for u in plan["units"]:
        t = u.get("tier")
        if t in ("sensitive", "review", "safe"):
            counts[t] = counts.get(t, 0) + 1
    if not counts:
        return None
    per = {}
    for it in items:
        st = it["stratum"]
        if st not in counts:
            continue
        tier, _reason = cal.unit_tier_config(it["frames"], cfg, it["is_video"])
        per.setdefault(st, []).append((it["label"], tier))
    if not per:
        return None
    tp = fp = fn = tn = review = flagged = n_w = 0.0
    strata = []
    for st, pairs in sorted(per.items()):
        N = counts[st]
        n = len(pairs)
        if n == 0 or N == 0:
            continue
        w = float(N) / float(n)
        m = cal.metrics(pairs)
        tp += w * m["tp"]
        fp += w * m["fp"]
        fn += w * m["fn"]
        tn += w * m["tn"]
        review += w * (m["review_rate"] or 0.0) * m["n"]
        flagged += w * (m["flagged_rate"] or 0.0) * m["n"]
        n_w += w * n
        strata.append({"tier": st, "units_in_plan": N, "labelled": n,
                       "weight": round(w, 4)})
    if n_w <= 0:
        return None

    def div(a, b):
        return None if b == 0 else round(float(a) / float(b), 6)

    return {
        "strata": strata,
        "estimated_units": round(n_w, 2),
        "recall": div(tp, tp + fn),
        "miss_rate": div(fn, tp + fn),
        "review_rate": div(review, n_w),
        "flagged_rate": div(flagged, n_w),
        "note": "stratified estimate over the sampled strata only; sensitives in "
                "unsampled strata are not counted",
    }


def write_sample(plan, out_path, sample_safe, sample_review, seed):
    rng = random.Random(seed)
    chosen = []
    for tier, n in (("safe", sample_safe), ("review", sample_review)):
        if not n:
            continue
        cands = [u for u in plan["units"] if u.get("tier") == tier]
        if n > len(cands):
            raise ValueError("plan has only %d %s unit(s), cannot sample %d"
                             % (len(cands), tier, n))
        chosen.extend(rng.sample(cands, n))
    chosen.sort(key=lambda u: (u.get("tier") or "", unit_main_path(u) or ""))
    parent = os.path.dirname(os.path.abspath(out_path))
    os.makedirs(parent, exist_ok=True)
    with open(out_path, "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(LABELS_HEADER)
        for u in chosen:
            p = unit_main_path(u)
            det, sec = unit_max_scores(u)
            w.writerow([p, "", det, "" if sec is None else sec,
                        unit_evidence(u), u.get("tier") or ""])
    return len(chosen)


def build_parser():
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter,
        allow_abbrev=False)
    ap.add_argument("--plan", required=True, help="scan output plan.json (stored scores)")
    ap.add_argument("--labels", help="local labels.csv (review_app format)")
    ap.add_argument("--recall-floor", type=float, default=RECALL_FLOOR_DEFAULT,
                    help="fixed recall floor for the cutoff sweep (default 0.95)")
    ap.add_argument("--config", help="candidate calibration config JSON")
    ap.add_argument("--cutoff", type=float,
                    help="override the unified cut/corroborate/review bar (0..1)")
    ap.add_argument("--temperature", type=float,
                    help="override the second-score temperature (T>0)")
    ap.add_argument("--sweep-corroboration", action="store_true",
                    help="include the full cutoff sweep table")
    ap.add_argument("--emit-config", help="write the candidate config JSON here")
    ap.add_argument("--apply-temperature", action="store_true",
                    help="with --emit-config: use the in-sample fitted temperature")
    ap.add_argument("--second-scores", help="local path,score CSV (bakeoff candidate)")
    ap.add_argument("--learn-model",
                    help="local learn-review model JSON: opt-in re-rank queue "
                         "reduction at equal recall (never changes verdicts)")
    ap.add_argument("--sample-safe", type=int, default=0,
                    help="write a blank labels template sampling N safe units")
    ap.add_argument("--sample-review", type=int, default=0,
                    help="write a blank labels template sampling N review units")
    ap.add_argument("--sample-out", help="output CSV for --sample-safe/--sample-review")
    ap.add_argument("--seed", type=int, default=0, help="sampling seed (default 0)")
    ap.add_argument("--list-missed", action="store_true",
                    help="print local paths of sensitive labels predicted safe")
    ap.add_argument("--json", action="store_true", help="machine-readable stdout")
    ap.add_argument("--out", help="also write the JSON report to this local file")
    return ap


def main(argv=None):
    ml.fix_stdio()
    ap = build_parser()
    a = ap.parse_args(argv)
    if not (0.0 < a.recall_floor <= 1.0):
        ap.error("--recall-floor must be in (0, 1]")

    try:
        plan = load_plan(a.plan)
    except ValueError as exc:
        sys.exit(str(exc))

    # Template mode: create a local labels CSV to fill in (review + random safe).
    if a.sample_safe or a.sample_review:
        if not a.sample_out:
            ap.error("--sample-out is required with --sample-safe/--sample-review")
        if a.sample_safe < 0 or a.sample_review < 0:
            ap.error("sample counts must be >= 0")
        try:
            n = write_sample(plan, a.sample_out, a.sample_safe, a.sample_review, a.seed)
        except ValueError as exc:
            sys.exit(str(exc))
        print("wrote %d blank label row(s) to the local template" % n)
        return 0

    if not a.labels:
        ap.error("--labels is required (or use --sample-safe/--sample-review)")
    try:
        labels, unlabelled = load_labels(a.labels)
        second_scores = load_second_scores(a.second_scores) if a.second_scores else None
        items, overrides = build_items(plan, labels, second_scores)
    except ValueError as exc:
        sys.exit(str(exc))

    try:
        cfg = cal.normalize_config()
        cfg_source = "default"
        if a.config:
            with open(a.config, encoding="utf-8") as fh:
                cfg = cal.normalize_config(json.load(fh))
            cfg_source = "file"
        if a.cutoff is not None:
            cfg = cal.config_with_cutoff(cfg, a.cutoff)
            cfg_source = "cutoff"
        if a.temperature is not None:
            cfg = cal.config_with_temperature(cfg, a.temperature)
            cfg_source = "temperature"
    except (OSError, ValueError) as exc:
        sys.exit("invalid calibration config: %s" % exc)

    default_metrics = replay(items, cfg)
    weighted = weighted_estimate(plan, items, cfg)
    # In-sample temperature fit on unit-level second scores (no media, no network).
    fit_pairs = []
    for it in items:
        vals = [float(f["second"]) for f in it["frames"] if f.get("second") is not None]
        if vals:
            fit_pairs.append((max(vals), it["label"]))
    temp_fit = cal.fit_temperature(fit_pairs)
    try:
        sweep = cal.sweep_cutoff(items, cfg, a.recall_floor)
    except ValueError as exc:
        sys.exit(str(exc))

    report = {
        "tool": "media-sensitive-eval",
        "version": "2.0.16",
        "sample": {
            "n": len(items),
            "sensitive": sum(1 for it in items if it["label"]),
            "not_sensitive": sum(1 for it in items if not it["label"]),
            "unlabelled": unlabelled,
        },
        "config_source": cfg_source,
        "config": cfg,
        "default": default_metrics,
        "weighted": weighted,
        "at_recall_floor": {
            "floor": sweep["floor"], "found": sweep["found"],
            "cutoff": sweep["cutoff"], "metrics": sweep["metrics"],
        },
        "temperature_fit": temp_fit,
        "second_scores_overrides": overrides,
    }
    if a.sweep_corroboration:
        report["at_recall_floor"]["sweep"] = sweep["sweep"]

    if a.learn_model:
        try:
            report["learn_review"] = learn_review_report(
                items, cfg, a.learn_model, a.recall_floor)
        except ValueError as exc:
            sys.exit(str(exc))

    if a.emit_config:
        out_cfg = cal.normalize_config(cfg)
        if a.apply_temperature and temp_fit:
            out_cfg = cal.config_with_temperature(out_cfg, temp_fit["temperature"])
        try:
            parent = os.path.dirname(os.path.abspath(a.emit_config))
            os.makedirs(parent, exist_ok=True)
            with open(a.emit_config, "w", encoding="utf-8") as fh:
                json.dump(out_cfg, fh, indent=2, sort_keys=True)
                fh.write("\n")
        except OSError as exc:
            sys.exit("cannot write candidate config: %s" % exc)
        report["emitted_config"] = os.path.basename(a.emit_config)

    if a.out:
        try:
            with open(a.out, "w", encoding="utf-8") as fh:
                json.dump(report, fh, indent=1, sort_keys=True)
                fh.write("\n")
        except OSError as exc:
            sys.exit("cannot write report: %s" % exc)

    if a.json:
        print(json.dumps(report, indent=1, sort_keys=True))
    else:
        m = default_metrics
        print("media-sensitive review evaluation (local; labels never leave this machine)")
        print("labels: %d labelled (%d sensitive, %d not_sensitive), %d unlabelled skipped"
              % (report["sample"]["n"], report["sample"]["sensitive"],
                 report["sample"]["not_sensitive"], unlabelled))
        print("config: %s (cutoff=%.2f temperature=%.4f)"
              % (cfg_source, cfg["second"]["cut"], cfg["second"]["temperature"]))
        print("default thresholds: recall %s  miss_rate %s  precision %s"
              % (m["recall"], m["miss_rate"], m["precision"]))
        print("  review_rate %s  flagged_rate %s  (tp=%d fp=%d fn=%d tn=%d)"
              % (m["review_rate"], m["flagged_rate"], m["tp"], m["fp"], m["fn"], m["tn"]))
        if weighted:
            print("weighted estimate (%s): recall %s  miss_rate %s  review_rate %s  flagged_rate %s"
                  % ("/".join(s["tier"] for s in weighted["strata"]),
                     weighted["recall"], weighted["miss_rate"],
                     weighted["review_rate"], weighted["flagged_rate"]))
            print("  note: %s" % weighted["note"])
        at = report["at_recall_floor"]
        if at["found"]:
            am = at["metrics"]
            print("recall floor %.2f: cutoff %.2f  recall %s  miss_rate %s  review_rate %s  flagged_rate %s"
                  % (at["floor"], at["cutoff"], am["recall"], am["miss_rate"],
                     am["review_rate"], am["flagged_rate"]))
        else:
            print("recall floor %.2f: no cutoff in the sweep meets the floor" % at["floor"])
        if temp_fit:
            print("temperature fit (in-sample): T=%.4f  nll_before=%.4f  nll_after=%.4f  n=%d"
                  % (temp_fit["temperature"], temp_fit["nll_before"],
                     temp_fit["nll_after"], temp_fit["n"]))
        if a.sweep_corroboration:
            print("cutoff sweep (cutoff recall miss_rate review_rate flagged_rate):")
            for row in sweep["sweep"]:
                print("  %.2f  %s  %s  %s  %s"
                      % (row["cutoff"], row["recall"], row["miss_rate"],
                         row["review_rate"], row["flagged_rate"]))
        if overrides:
            print("second-score overrides applied: %d unit(s)" % overrides)
        if "learn_review" in report:
            lr = report["learn_review"]
            qr = lr["queue_reduction"]
            if qr.get("found"):
                print("learn-review re-rank (opt-in, re-rank only): queue %d -> %d at "
                      "recall floor %.2f (reduction %d, %s%%; %d queue item(s), %d positive)"
                      % (qr["baseline"]["k"], qr["learned"]["k"], qr["target_recall"],
                         qr["queue_reduction"],
                         "%.1f" % (100.0 * (qr["queue_reduction_rate"] or 0.0)),
                         lr["n_queue"], lr["positives_in_queue"] or 0))
            else:
                print("learn-review re-rank (opt-in, re-rank only): no positive label "
                      "in the review queue to measure")
        if a.list_missed:
            missed = []
            for it in items:
                tier, _r = cal.unit_tier_config(it["frames"], cfg, it["is_video"])
                if it["label"] and tier == "safe":
                    missed.append(it["path"])
            print("missed sensitive labels (local only):")
            for p in sorted(missed):
                print("  %s" % p)
    return 0


if __name__ == "__main__":
    sys.exit(main())
