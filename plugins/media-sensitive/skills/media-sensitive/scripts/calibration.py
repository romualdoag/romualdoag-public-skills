#!/usr/bin/env python3
"""Calibration framework for media-sensitive review tiers (SENS-REVIEW-RATE #611).

Pure standard-library module: no media decoding, no network, no model calls.
It replays *stored* scores (plan.json frames) under a calibration config and
keeps the shipped thresholds as the default.

Config structure (JSON-serialisable):
  second:
    temperature  temperature-scaling factor for the second-opinion probability
                 (T=1 is identity; T>1 softens toward 0.5; T<1 sharpens).
                 Applied as sigmoid(logit(p) / T) before every second bar.
    cut          S-TIE2 cut: second below this is `safe` (default 0.30).
    corroborate  corroboration bar for weak detector classes (default 0.30).
    review       lone-second review bar (default 0.30).
    sensitive    second bar for the 0.60 detector rule (default 0.50).
    strong       second bar for the 0.85 detector rule (default 0.30).
  detector:
    core         exposed genitalia/anus/breast classes (strong, may flag alone):
                 review / sensitive / strong / corroborate bars.
    body         exposed buttocks (weak: never triggers alone).
    covered      covered genitalia/breast classes (weak: never triggers alone).
    `alone` must be false for weak classes (validate_config refuses true).

The default config is byte-for-byte equivalent to tiers.BASE + SECOND_CUT on
every input (parity is pinned by tests/test_eval_611.py).  Any change to the
shipped thresholds needs owner labels and a harness justification; this module
only evaluates candidate configs and never mutates tiers.py.
"""
import copy
import math

WEAK_CLASSES = ("body", "covered")
DETECTOR_CLASSES = ("core", "body", "covered")
SECOND_FIELDS = ("temperature", "cut", "corroborate", "review", "sensitive", "strong")

DEFAULT_CONFIG = {
    "version": 1,
    "second": {
        "temperature": 1.0,
        "cut": 0.30,
        "corroborate": 0.30,
        "review": 0.30,
        "sensitive": 0.50,
        "strong": 0.30,
    },
    "detector": {
        "core": {
            "review": 0.65,
            "sensitive": 0.60,
            "strong": 0.85,
            "corroborate": 0.50,
            "alone": True,
        },
        "body": {"review": 0.50, "alone": False},
        "covered": {"review": None, "alone": False},
    },
}


def default_config():
    """Fresh deep copy of the shipped defaults (never share mutable state)."""
    return copy.deepcopy(DEFAULT_CONFIG)


def normalize_config(cfg=None):
    """Merge a partial candidate config over the defaults and validate it."""
    if cfg is None:
        return default_config()
    if not isinstance(cfg, dict):
        raise ValueError("config must be a JSON object")
    out = default_config()
    second = cfg.get("second")
    if second is not None:
        if not isinstance(second, dict):
            raise ValueError("config.second must be an object")
        for k, v in second.items():
            if k not in SECOND_FIELDS:
                raise ValueError("unknown config.second key %r" % (k,))
            out["second"][k] = v
    det = cfg.get("detector")
    if det is not None:
        if not isinstance(det, dict):
            raise ValueError("config.detector must be an object")
        for cls, vals in det.items():
            if cls not in DETECTOR_CLASSES:
                raise ValueError("unknown detector class %r" % (cls,))
            if not isinstance(vals, dict):
                raise ValueError("config.detector.%s must be an object" % cls)
            for k, v in vals.items():
                if k not in ("review", "sensitive", "strong", "corroborate", "alone"):
                    raise ValueError("unknown config.detector.%s key %r" % (cls, k))
                out["detector"][cls][k] = v
    return validate_config(out)


def _num(name, value, allow_none=False):
    if value is None and allow_none:
        return
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError("%s must be a number, got %r" % (name, value))
    if not (0.0 <= float(value) <= 1.0):
        raise ValueError("%s must be in [0, 1], got %r" % (name, value))


def validate_config(cfg):
    """Refuse impossible configs (weak classes alone, bad probabilities)."""
    if not isinstance(cfg, dict):
        raise ValueError("config must be a JSON object")
    sec = cfg.get("second")
    if not isinstance(sec, dict):
        raise ValueError("config.second must be an object")
    t = sec.get("temperature")
    if isinstance(t, bool) or not isinstance(t, (int, float)) or float(t) <= 0:
        raise ValueError("second.temperature must be > 0, got %r" % (t,))
    for k in ("cut", "corroborate", "review", "sensitive", "strong"):
        _num("second.%s" % k, sec.get(k))
    det = cfg.get("detector")
    if not isinstance(det, dict):
        raise ValueError("config.detector must be an object")
    for cls in DETECTOR_CLASSES:
        vals = det.get(cls)
        if not isinstance(vals, dict):
            raise ValueError("config.detector.%s is missing" % cls)
        for k in ("review", "sensitive", "strong", "corroborate"):
            if k in vals:
                _num("detector.%s.%s" % (cls, k), vals[k], allow_none=True)
        alone = vals.get("alone", False)
        if not isinstance(alone, bool):
            raise ValueError("detector.%s.alone must be a boolean" % cls)
        if cls in WEAK_CLASSES and alone:
            raise ValueError(
                "weak detector class %r can never trigger alone (alone must be false)" % cls)
    return cfg


def config_with_cutoff(cfg, cutoff):
    """Candidate config moving the unified 0.30 cut/corroborate/lone-second bar."""
    out = normalize_config(cfg)
    value = float(cutoff)
    if not (0.0 <= value <= 1.0):
        raise ValueError("cutoff must be in [0, 1], got %r" % (cutoff,))
    out["second"]["cut"] = value
    out["second"]["corroborate"] = value
    out["second"]["review"] = value
    return validate_config(out)


def config_with_temperature(cfg, temperature):
    """Candidate config with temperature scaling on the second score."""
    out = normalize_config(cfg)
    out["second"]["temperature"] = float(temperature)
    return validate_config(out)


def temp_scale(prob, temperature):
    """Temperature scaling on a stored probability: sigmoid(logit(p) / T)."""
    if temperature is None:
        temperature = 1.0
    if isinstance(temperature, bool) or not isinstance(temperature, (int, float)) \
            or float(temperature) <= 0:
        raise ValueError("temperature must be > 0, got %r" % (temperature,))
    if prob is None:
        return None
    p = float(prob)
    if p <= 0.0:
        return 0.0
    if p >= 1.0:
        return 1.0
    if float(temperature) == 1.0:
        return p
    z = math.log(p / (1.0 - p)) / float(temperature)
    if z >= 0:
        return 1.0 / (1.0 + math.exp(-z))
    ez = math.exp(z)
    return ez / (1.0 + ez)


def _binary_nll(pairs, temperature):
    total = 0.0
    for p, y in pairs:
        q = temp_scale(p, temperature)
        q = min(max(q, 1e-9), 1.0 - 1e-9)
        if y:
            total -= math.log(q)
        else:
            total -= math.log(1.0 - q)
    return total


def fit_temperature(pairs):
    """Fit T by minimising binary NLL on (second_probability, sensitive_bool) pairs.

    In-sample fit on the owner's labels (or synthetic test labels): this is a
    calibration aid, not proof of held-out improvement.  Returns None when
    there is no usable pair.  Deterministic log-grid + local refinement; T=1
    is always a candidate so the fit never worsens in-sample NLL.
    """
    usable = [(float(p), bool(y)) for p, y in pairs if p is not None]
    if not usable:
        return None
    before = _binary_nll(usable, 1.0)
    # Log-spaced grid from 0.05 to 20 plus the identity.
    grid = [0.05 * (400.0 ** (i / 240.0)) for i in range(241)] + [1.0]
    best_t = min(grid, key=lambda t: (_binary_nll(usable, t), abs(t - 1.0)))
    lo, hi = max(1e-3, best_t * 0.8), best_t * 1.25
    for i in range(81):
        t = lo * (hi / lo) ** (i / 80.0)
        if _binary_nll(usable, t) < _binary_nll(usable, best_t):
            best_t = t
    after = _binary_nll(usable, best_t)
    if after >= before:
        best_t, after = 1.0, before
    return {
        "temperature": round(best_t, 4),
        "nll_before": round(before, 6),
        "nll_after": round(after, 6),
        "n": len(usable),
    }


def frame_tier_config(f, cfg):
    """Replay one stored frame dict under a calibration config.

    f: det_core / det_body / det_covered (floats) and second (float or None).
    Ignores any stored `tier`: the config decides.
    """
    cfg = cfg if isinstance(cfg, dict) and "second" in cfg else normalize_config(cfg)
    sec = cfg["second"]
    det = cfg["detector"]
    core = float(f.get("det_core") or 0.0)
    body = float(f.get("det_body") or 0.0)
    covered = float(f.get("det_covered") or 0.0)
    raw_second = f.get("second")
    s = None if raw_second is None else temp_scale(raw_second, sec["temperature"])
    if s is not None:
        core_cfg = det["core"]
        if (core >= core_cfg["sensitive"] and s >= sec["sensitive"]) or \
                (core >= core_cfg["strong"] and s >= sec["strong"]):
            return "sensitive"
    if s is None or s < sec["cut"]:
        return "safe"
    if s >= sec["review"]:
        return "review"
    core_cfg = det["core"]
    # Strong class: may trigger alone (subject to the cut above).
    if core_cfg.get("review") is not None and core >= core_cfg["review"]:
        return "review"
    corroborated = s >= sec["corroborate"]
    if corroborated:
        # Weak classes never trigger alone: they need the second opinion's
        # corroboration (the core corroboration bar has its own check below).
        for cls, value in (("body", body), ("covered", covered)):
            thr = det[cls].get("review")
            if thr is not None and value >= thr and not det[cls].get("alone", False):
                return "review"
        thr = core_cfg.get("corroborate")
        if thr is not None and core >= thr:
            return "review"
    return "safe"


def is_very_strong_config(f, cfg):
    return float(f.get("det_core") or 0.0) >= cfg["detector"]["core"]["strong"]


def unit_tier_config(frames, cfg, is_video):
    """Replay a unit (image or video) under a calibration config.

    Mirrors tiers.unit_tier: image = highest frame tier; video `sensitive`
    needs >= 2 hit frames >= 1 s apart or one very strong frame, else review.
    Returns (tier, reason).
    """
    import tiers  # local import keeps this module usable on its own
    if not frames:
        return "review", "no frame could be decoded - not scanned"
    rows = []
    for f in frames:
        row = dict(f)
        row["tier"] = frame_tier_config(row, cfg)
        rows.append(row)
    top = max((r["tier"] for r in rows), key=tiers.RANK.get)
    if not is_video or top != "sensitive":
        return top, ("both models agree" if top == "sensitive" else
                     "one model suggestive" if top == "review" else "no model flagged it")
    hits = [r for r in rows if r["tier"] == "sensitive"]
    if tiers.distinct_hits([r.get("t", 0.0) for r in hits]) >= 2:
        return "sensitive", "%d hit frames, both models agree" % len(hits)
    if any(is_very_strong_config(r, cfg) for r in hits):
        return "sensitive", "one very strong frame, both models agree"
    return "review", "single weak hit frame in a video (needs >= 2 hit frames >= 1 s apart)"


def metrics(pairs):
    """Binary metrics from [(label_is_sensitive, predicted_tier), ...]."""
    tp = fp = fn = tn = review = sensitive = 0
    for y, tier in pairs:
        flagged = tier in ("review", "sensitive")
        if y and flagged:
            tp += 1
        elif y and not flagged:
            fn += 1
        elif not y and flagged:
            fp += 1
        else:
            tn += 1
        if tier == "review":
            review += 1
        elif tier == "sensitive":
            sensitive += 1
    n = len(pairs)

    def div(a, b):
        return None if b == 0 else round(float(a) / float(b), 6)

    return {
        "n": n, "tp": tp, "fp": fp, "fn": fn, "tn": tn,
        "recall": div(tp, tp + fn),
        "miss_rate": div(fn, tp + fn),
        "precision": div(tp, tp + fp),
        "false_positive_rate": div(fp, fp + tn),
        "review_rate": div(review, n),
        "flagged_rate": div(tp + fp, n),
        "sensitive_rate": div(sensitive, n),
        "safe_rate": div(tn + fn, n),
    }


def prefix_at_recall(order_labels, floor=0.95):
    """Smallest queue prefix whose sensitive-label recall reaches `floor`.

    order_labels is the queue order as booleans (True = owner-labelled
    sensitive).  Returns counts and the prefix length k; k is None when the
    queue has no positive label.  Pure ranking metric: never changes labels.
    """
    if isinstance(floor, bool) or not isinstance(floor, (int, float)) \
            or not (0.0 < float(floor) <= 1.0):
        raise ValueError("recall floor must be in (0, 1], got %r" % (floor,))
    labels = [bool(v) for v in order_labels]
    positives = sum(1 for v in labels if v)
    if positives == 0:
        return {"n": len(labels), "positives": 0, "k": None,
                "positives_caught": 0, "recall": None}
    seen = 0
    k = 0
    for i, value in enumerate(labels, 1):
        if value:
            seen += 1
        k = i
        if seen / float(positives) >= float(floor) - 1e-12:
            break
    return {"n": len(labels), "positives": positives, "k": k,
            "positives_caught": seen,
            "recall": round(seen / float(positives), 6)}


def queue_reduction(baseline_labels, learned_labels, floor=0.95):
    """Queue effort reduction at equal recall (baseline vs re-ranked order).

    Both orders must hold the same labels.  Each is cut at the smallest prefix
    reaching `floor` recall of positive (sensitive) labels; the reduction is
    baseline k - learned k.  Advisory measurement only: no verdict changes.
    """
    base = [bool(v) for v in baseline_labels]
    learned = [bool(v) for v in learned_labels]
    if len(base) != len(learned):
        raise ValueError("baseline and learned orders must have the same length")
    b = prefix_at_recall(base, floor)
    l = prefix_at_recall(learned, floor)
    if b["k"] is None or l["k"] is None:
        return {"found": False, "target_recall": float(floor), "n": len(base),
                "positives": b["positives"], "baseline": b, "learned": l,
                "queue_reduction": None, "queue_reduction_rate": None}
    reduction = b["k"] - l["k"]
    rate = None if b["k"] == 0 else round(reduction / float(b["k"]), 6)
    return {
        "found": True,
        "target_recall": float(floor),
        "n": len(base),
        "positives": b["positives"],
        "baseline": b,
        "learned": l,
        "queue_reduction": reduction,
        "queue_reduction_rate": rate,
        "equal_recall": b["recall"] == l["recall"],
    }


def sweep_cutoff(items, base_cfg, floor=0.95, grid=None):
    """Sweep the unified corroboration cutoff and pick the best operating point.

    items: [{"frames": [...], "is_video": bool, "label": bool}, ...].
    A point is eligible when recall >= floor; among eligible points the lowest
    flagged rate wins (then lowest review rate, then the highest cutoff so a
    tie stays closest to the shipped 0.30).  Returns found=False when no
    cutoff meets the floor.
    """
    if not (0.0 < float(floor) <= 1.0):
        raise ValueError("recall floor must be in (0, 1], got %r" % (floor,))
    if grid is None:
        grid = [round(0.05 + 0.01 * i, 2) for i in range(91)]
        if 0.30 not in grid:
            grid.append(0.30)
            grid.sort()
    sweep = []
    best = None
    for cutoff in grid:
        cfg = config_with_cutoff(base_cfg, cutoff)
        pairs = []
        for it in items:
            tier, _reason = unit_tier_config(it["frames"], cfg, it["is_video"])
            pairs.append((bool(it["label"]), tier))
        m = metrics(pairs)
        row = {"cutoff": round(float(cutoff), 4), "recall": m["recall"],
               "miss_rate": m["miss_rate"], "review_rate": m["review_rate"],
               "flagged_rate": m["flagged_rate"]}
        sweep.append(row)
        if m["recall"] is None or m["recall"] < float(floor):
            continue
        key = (m["flagged_rate"], m["review_rate"], -float(cutoff))
        if best is None or key < best[0]:
            best = (key, cutoff, m)
    out = {"floor": float(floor), "found": best is not None,
           "cutoff": None if best is None else round(float(best[1]), 4),
           "metrics": None if best is None else best[2],
           "sweep": sweep}
    return out
