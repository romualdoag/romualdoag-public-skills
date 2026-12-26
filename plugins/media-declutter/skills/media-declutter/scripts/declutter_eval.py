#!/usr/bin/env python3
"""Local calibration harness for media-declutter (DECLUTTER-EVAL #636).

Usage:
  python3 -I declutter_eval.py --inventory history.csv \
      --sample-uniform 100 --sample-out labels.csv --seed 7
  python3 -I declutter_eval.py --inventory history.csv \
      --sample-targeted 40 --stratum origin=whatsapp --stratum class=keep \
      --sample-out targeted.csv --seed 7
  python3 -I declutter_eval.py --inventory history.csv --labels labels.csv \
      [--seed 7] [--test-fraction 0.3] [--json] [--out report.json] \
      [--summary summary.txt]

What it does
- reads a PRIVATE local inventory CSV written by declutter_scan.py
  --eval-inventory (all analysed units, including keep).  --plan is refused:
  plan.json lists candidates only (no keepers), so calibration false-flag
  metrics would be degenerate and uniform sampling would not cover keepers;
- samples a template deterministically from --seed, either UNIFORM over the
  whole universe or TARGETED over named strata, never mixing the two in one
  run.  The template header is the review_ui.py declutter protocol
  (path,label,class,subclass,reasons); fill label with keep/junk using
  review_ui.py;
- joins the owner labels, then reports precision/recall per class and Wilson
  95% intervals:
    * primary: false-flag rate on keepers received from messenger
      (owner keep + origin=whatsapp, predicted review/junk-candidate);
    * false-flag rate on all keepers;
    * junk recall overall and per junk subclass (labels subclass column,
      copied from the scan or filled by the owner);
- splits labelled items into train/test by near-duplicate perceptual-hash
  group (declutter_phash.py, ffmpeg; placeholders never read) and verifies
  no group crosses the split.  Grouping is for the split only: a label is
  NEVER propagated across a group;
- never modifies media, labels or plan; never uses the network.

Privacy: labels and media paths stay on the owner's machine.  stdout/JSON and
the shareable summary contain aggregate counts/metrics only (no paths, no
names).  --list-false-flags / --list-missed are opt-in local path listings
(stdout only, never in JSON/summary).

Exit codes: 0 ok, 1 refused/failed (bad plan/inventory/labels, unmatched
labels), 2 usage error.
"""
import argparse
import csv
import json
import math
import os
import random
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import declutter_phash as phash  # noqa: E402
import medialib as ml  # noqa: E402

VERSION = "2.0.16"
LABELS_HEADER = ["path", "label", "class", "subclass", "reasons"]
LABEL_KEEP = "keep"
LABEL_JUNK = "junk"
FLAGGED_CLASSES = ("review", "junk-candidate")
CLASSES = ("keep", "review", "junk-candidate")
WILSON_Z = 1.959963984540054  # two-sided 95%
PHASH_THRESHOLD_DEFAULT = 8
LUMA_TOLERANCE_DEFAULT = 24.0


def _key(path):
    try:
        return ml.norm_path_key(path)
    except Exception:  # noqa: BLE001 - fallback for import-only synthetic paths
        return os.path.normcase(os.path.abspath(path))


def _reasons_text(value):
    if isinstance(value, (list, tuple)):
        return ";".join(str(v) for v in value)
    return str(value or "")


def _ext(path):
    return os.path.splitext(path or "")[1].lower().lstrip(".")


def _kind_from_path(path):
    return "video" if _ext(path) in ml.VIDEO_EXT else "image"


def load_plan(path):
    try:
        with open(path, encoding="utf-8") as fh:
            plan = json.load(fh)
    except (OSError, ValueError) as exc:
        raise ValueError("cannot read plan: %s" % exc)
    rows = plan.get("rows") if isinstance(plan, dict) else None
    if not isinstance(rows, list):
        raise ValueError("plan.json has no `rows` list (run declutter_scan.py)")
    out = []
    for r in rows:
        if not isinstance(r, dict) or not r.get("path"):
            continue
        out.append({
            "path": r["path"],
            "class": r.get("class") or "keep",
            "subclass": r.get("subclass") or "",
            "reasons": _reasons_text(r.get("reasons")),
            "origin": r.get("origin") or "unknown",
            "capture_date": r.get("capture_date") or "",
            "kind": r.get("kind") or _kind_from_path(r["path"]),
        })
    if not out:
        raise ValueError("plan.json has no rows to evaluate")
    return out, "plan"


def load_inventory(path):
    try:
        fh = open(path, newline="", encoding="utf-8-sig")
    except OSError as exc:
        raise ValueError("cannot read inventory: %s" % exc)
    out = []
    with fh:
        reader = csv.DictReader(fh)
        fields = reader.fieldnames or []
        if "path" not in fields or "class" not in fields:
            raise ValueError("inventory needs `path` and `class` columns")
        for row in reader:
            p = (row.get("path") or "").strip()
            if not p:
                continue
            out.append({
                "path": p,
                "class": (row.get("class") or "keep").strip() or "keep",
                "subclass": (row.get("subclass") or "").strip(),
                "reasons": (row.get("reasons") or "").strip(),
                "origin": (row.get("origin") or "unknown").strip() or "unknown",
                "capture_date": (row.get("capture_date") or "").strip(),
                "kind": (row.get("kind") or _kind_from_path(p)).strip()
                        or _kind_from_path(p),
            })
    if not out:
        raise ValueError("inventory has no rows")
    return out, "inventory"


def load_labels(path):
    """Read review_ui declutter labels.csv -> (rows, unlabelled)."""
    try:
        fh = open(path, newline="", encoding="utf-8-sig")
    except OSError as exc:
        raise ValueError("cannot read labels: %s" % exc)
    rows, unlabelled, seen = [], 0, {}
    with fh:
        reader = csv.DictReader(fh)
        fields = reader.fieldnames or []
        if "path" not in fields or "label" not in fields:
            raise ValueError("labels.csv needs `path` and `label` columns")
        for lineno, row in enumerate(reader, 2):
            p = (row.get("path") or "").strip()
            if not p:
                continue
            raw = (row.get("label") or "").strip().lower()
            if not raw:
                unlabelled += 1
                continue
            if raw not in (LABEL_KEEP, LABEL_JUNK):
                raise ValueError("labels.csv row %d has unknown label %r "
                                 "(declutter uses keep or junk)" % (lineno, raw[:30]))
            k = _key(p)
            if k in seen:
                raise ValueError("labels.csv row %d repeats a path already "
                                 "labelled on row %d" % (lineno, seen[k]))
            seen[k] = lineno
            rows.append({
                "path": p, "label": raw,
                "class": (row.get("class") or "").strip(),
                "subclass": (row.get("subclass") or "").strip(),
                "reasons": (row.get("reasons") or "").strip(),
            })
    if not rows:
        raise ValueError("labels.csv has no labelled rows (all blank?)")
    return rows, unlabelled


def build_items(universe, labels):
    by_key = {_key(r["path"]): r for r in universe}
    items, unmatched = [], 0
    for row in labels:
        u = by_key.get(_key(row["path"]))
        if u is None:
            unmatched += 1
            continue
        items.append({
            "path": u["path"],
            "pred_class": u["class"],
            "pred_subclass": u["subclass"],
            "origin": u["origin"],
            "kind": u["kind"],
            "label": row["label"],
            "subclass": row["subclass"] or u["subclass"],
            "reasons": row["reasons"] or u["reasons"],
        })
    if unmatched:
        raise ValueError("%d labelled row(s) do not match any unit in the "
                         "inventory/plan (%d matched); use the same scan output "
                         "and labels file" % (unmatched, len(items)))
    return items


def _norm_str(value):
    return str(value or "").strip().casefold()


def parse_stratum(spec):
    if "=" not in spec:
        raise ValueError("--stratum must be FIELD=VALUE, got %r" % spec)
    field, value = spec.split("=", 1)
    field = field.strip().lower()
    if field not in ("origin", "class", "subclass", "kind"):
        raise ValueError("--stratum field must be origin, class, subclass or kind")
    if not value.strip():
        raise ValueError("--stratum VALUE cannot be empty")
    return field, value.strip()


def write_sample(universe, out_path, mode, n, seed, strata=(), force=False):
    if os.path.exists(out_path) and not force:
        raise ValueError("output %r already exists: refusing to overwrite it "
                         "(labels are precious; pass --force explicitly to replace)"
                         % out_path)
    if os.path.isdir(out_path):
        raise ValueError("output %r is a directory" % out_path)
    rows = sorted(universe, key=lambda r: _key(r["path"]))
    rng = random.Random(seed)
    chosen = []
    if mode == "uniform":
        if n > len(rows):
            raise ValueError("inventory/plan has only %d unit(s), cannot sample %d"
                             % (len(rows), n))
        chosen = rng.sample(rows, n)
    elif mode == "targeted":
        if not strata:
            raise ValueError("targeted sampling needs at least one --stratum FIELD=VALUE")
        seen = set()
        for field, value in strata:
            cands = [r for r in rows if _norm_str(r.get(field)) == _norm_str(value)]
            if n > len(cands):
                raise ValueError("stratum %s=%s has only %d unit(s), cannot sample %d"
                                 % (field, value, len(cands), n))
            for r in rng.sample(cands, n):
                k = _key(r["path"])
                if k not in seen:
                    seen.add(k)
                    chosen.append(r)
    else:
        raise ValueError("unknown sampling mode %r" % mode)
    chosen.sort(key=lambda r: _key(r["path"]))
    parent = os.path.dirname(os.path.abspath(out_path))
    os.makedirs(parent, exist_ok=True)
    with open(out_path, "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(LABELS_HEADER)
        for r in chosen:
            w.writerow([r["path"], "", r["class"], r["subclass"], r["reasons"]])
    return len(chosen)


def wilson_interval(k, n, z=WILSON_Z):
    """Two-sided Wilson score interval for k/n; None when n == 0."""
    n = int(n)
    k = int(k)
    if n <= 0:
        return None
    if k < 0 or k > n:
        raise ValueError("wilson count %d outside 0..%d" % (k, n))
    p = k / float(n)
    z2 = z * z
    denom = 1.0 + z2 / n
    center = (p + z2 / (2.0 * n)) / denom
    half = (z * math.sqrt(p * (1.0 - p) / n + z2 / (4.0 * n * n))) / denom
    lo = max(0.0, center - half)
    hi = min(1.0, center + half)
    return [round(lo, 6), round(hi, 6)]


def _proportion(k, n):
    if n <= 0:
        return {"count": int(k), "n": 0, "rate": None, "wilson95": None}
    return {"count": int(k), "n": int(n),
            "rate": round(k / float(n), 6),
            "wilson95": wilson_interval(k, n)}


def keepers_needed_for_bound(target=0.01, confidence=0.95):
    """Small n with 0 flags whose exact one-sided upper bound is <= target.

    Bound for 0/n is 1 - (1-confidence)^(1/n); returns the first integer n
    where that bound is <= target (299 for target=0.01, confidence=0.95,
    i.e. 'about 300' as in the card; the two-sided Wilson bound needs 381).
    """
    if not (0.0 < target < 1.0) or not (0.0 < confidence < 1.0):
        raise ValueError("target and confidence must be in (0, 1)")
    alpha = 1.0 - confidence
    n = math.ceil(math.log(alpha) / math.log(1.0 - target) - 1e-12)
    while 1.0 - alpha ** (1.0 / n) > target:
        n += 1
    while n > 1 and 1.0 - alpha ** (1.0 / (n - 1)) <= target:
        n -= 1
    return n


def compute_metrics(items):
    n_keep = sum(1 for it in items if it["label"] == LABEL_KEEP)
    n_junk = sum(1 for it in items if it["label"] == LABEL_JUNK)
    tp = fp = fn = tn = 0
    for it in items:
        flagged = it["pred_class"] in FLAGGED_CLASSES
        junk = it["label"] == LABEL_JUNK
        if junk and flagged:
            tp += 1
        elif junk and not flagged:
            fn += 1
        elif not junk and flagged:
            fp += 1
        else:
            tn += 1

    keepers = [it for it in items if it["label"] == LABEL_KEEP]
    messenger_keepers = [it for it in keepers
                         if _norm_str(it.get("origin")) == "whatsapp"]
    ff_mess = sum(1 for it in messenger_keepers
                  if it["pred_class"] in FLAGGED_CLASSES)
    ff_all = sum(1 for it in keepers if it["pred_class"] in FLAGGED_CLASSES)

    junk_items = [it for it in items if it["label"] == LABEL_JUNK]
    caught = sum(1 for it in junk_items if it["pred_class"] in FLAGGED_CLASSES)
    flagged_items = [it for it in items if it["pred_class"] in FLAGGED_CLASSES]
    flagged_junk = sum(1 for it in flagged_items
                       if it["label"] == LABEL_JUNK)

    # One-vs-rest precision/recall per predicted class.  Precision is for the
    # class itself (keep precision = owner keep among predicted keep; flagged
    # classes use owner junk as positive); owner_junk_rate is always reported
    # so the keep class is never shown inverted.
    per_class_or = {}
    total_keep = sum(1 for it in items if it["label"] == LABEL_KEEP)
    for cls in CLASSES:
        pred_rows = [it for it in items if it["pred_class"] == cls]
        pred_c = len(pred_rows)
        owner_junk_c = sum(1 for it in pred_rows if it["label"] == LABEL_JUNK)
        if cls == "keep":
            tp_c = sum(1 for it in pred_rows if it["label"] == LABEL_KEEP)
            denom_recall = total_keep
        else:
            tp_c = owner_junk_c
            denom_recall = n_junk
        per_class_or[cls] = {
            "n_predicted": pred_c,
            "owner_junk": owner_junk_c,
            "owner_keep": pred_c - owner_junk_c,
            "owner_junk_rate": _proportion(owner_junk_c, pred_c),
            "precision": _proportion(tp_c, pred_c),
            "recall": _proportion(tp_c, denom_recall),
        }

    recall_by_subclass = {}
    subtotal = {}
    for it in junk_items:
        sub = it.get("subclass") or "unknown"
        d = subtotal.setdefault(sub, [0, 0])
        d[1] += 1
        if it["pred_class"] in FLAGGED_CLASSES:
            d[0] += 1
    for sub in sorted(subtotal):
        caught_s, total_s = subtotal[sub]
        recall_by_subclass[sub] = _proportion(caught_s, total_s)

    # Owner-junk rate per predicted subclass (precision-like, categories only).
    subclass_breakdown = {}
    for it in flagged_items:
        sub = it.get("pred_subclass") or "unknown"
        d = subclass_breakdown.setdefault(sub, [0, 0])
        d[1] += 1
        if it["label"] == LABEL_JUNK:
            d[0] += 1
    by_pred_subclass = {}
    for sub in sorted(subclass_breakdown):
        j, total = subclass_breakdown[sub]
        by_pred_subclass[sub] = _proportion(j, total)

    return {
        "n_labelled": len(items),
        "labelled_keep": n_keep,
        "labelled_junk": n_junk,
        "confusion": {"tp": tp, "fp": fp, "fn": fn, "tn": tn},
        "false_flag_rate_messenger_keepers": _proportion(ff_mess, len(messenger_keepers)),
        "false_flag_rate_all_keepers": _proportion(ff_all, len(keepers)),
        "junk_recall": _proportion(caught, len(junk_items)),
        "junk_precision": _proportion(flagged_junk, len(flagged_items)),
        "per_class": per_class_or,
        "recall_by_subclass": recall_by_subclass,
        "recall_by_subclass_note": (
            "subclass comes from the labels subclass column (copied from the "
            "scan by review_ui; owner-filled for missed rows). Owner junk rows "
            "with no subclass land in unknown; treat subclass recalls as "
            "optimistic until the owner fills subclass for missed junk."),
        "owner_junk_rate_by_predicted_subclass": by_pred_subclass,
    }


def verify_group_integrity(splits_by_path, groups, items):
    """Return False when two items of one near-duplicate group differ in split.

    Kept as a separate pure check so tests can inject a bad split mapping and
    prove the verification can actually fail (not a tautology).
    """
    seen = {}
    for it in items:
        p = it["path"]
        sp = splits_by_path.get(p)
        if sp not in ("train", "test"):
            return False
        gid = groups.get(p)
        if gid is None:
            return False
        if gid in seen and seen[gid] != sp:
            return False
        seen[gid] = sp
    return True


def near_duplicate_split(items, seed, test_fraction=0.3,
                         threshold=PHASH_THRESHOLD_DEFAULT,
                         luma_tolerance=LUMA_TOLERANCE_DEFAULT, hash_fn=None):
    """Split item indices into train/test by near-duplicate group.

    Returns (splits_by_path, info).  Every item of a group lands in the same
    split; the seed shuffles groups deterministically.  Never copies a label
    across a group.
    """
    groups, ginfo = phash.group_paths(
        [it["path"] for it in items], threshold=threshold,
        luma_tolerance=luma_tolerance, hash_fn=hash_fn)
    gids = sorted(set(groups.values()))
    rng = random.Random(seed)
    shuffled = list(gids)
    rng.shuffle(shuffled)
    if not (0.0 < test_fraction < 1.0) and test_fraction != 0.0:
        raise ValueError("--test-fraction must be in [0, 1)")
    warning = None
    if test_fraction <= 0.0:
        n_test = 0
        warning = "test split empty: --test-fraction is 0; all metrics are in-sample"
    elif len(gids) <= 1:
        n_test = 0
        warning = ("test split empty: only one near-duplicate group; all metrics "
                   "are in-sample (no held-out test rows)")
    else:
        n_test = int(round(len(gids) * test_fraction))
        n_test = max(1, min(len(gids) - 1, n_test))
    test_gids = set(shuffled[:n_test])
    split_of = {}
    for gid in gids:
        split_of[gid] = "test" if gid in test_gids else "train"
    by_path = {it["path"]: split_of[groups[it["path"]]] for it in items}
    info = {
        "seed": seed,
        "test_fraction": test_fraction,
        "phash_threshold": threshold,
        "luma_tolerance": luma_tolerance,
        "near_duplicate_groups": ginfo["groups"],
        "pairs_near": ginfo["pairs_near"],
        "items_hashed": ginfo["hashed"],
        "items_unhashed_grouped_together": ginfo["fallback"],
        "groups_train": len(gids) - len(test_gids),
        "groups_test": len(test_gids),
        "rows_train": sum(1 for sp in by_path.values() if sp == "train"),
        "rows_test": sum(1 for sp in by_path.values() if sp == "test"),
        "test_split_empty": n_test == 0,
        "split_warning": warning,
        "group_integrity": verify_group_integrity(by_path, groups, items),
    }
    return by_path, info


def evaluate(items, seed, test_fraction=0.3, threshold=PHASH_THRESHOLD_DEFAULT,
             luma_tolerance=LUMA_TOLERANCE_DEFAULT, hash_fn=None):
    all_metrics = compute_metrics(items)
    splits, sinfo = near_duplicate_split(
        items, seed, test_fraction, threshold, luma_tolerance, hash_fn=hash_fn)
    train = [it for it in items if splits[it["path"]] == "train"]
    test = [it for it in items if splits[it["path"]] == "test"]
    return {
        "all": all_metrics,
        "split": dict(sinfo, metrics={
            "train": compute_metrics(train) if train else None,
            "test": compute_metrics(test) if test else None,
        }),
    }


def _fmt_prop(prop):
    if not prop or prop.get("rate") is None:
        return "n/a (n=0)"
    lo, hi = prop["wilson95"]
    return "%d/%d = %.4f  Wilson95 [%.4f, %.4f]" % (
        prop["count"], prop["n"], prop["rate"], lo, hi)


def summary_text(report):
    m = report["metrics"]["all"]
    sp = report["metrics"]["split"]
    lines = [
        "media-declutter evaluation summary (counts only; no paths or names)",
        "labelled: %d (keep %d, junk %d); unlabelled skipped %d"
        % (report["sample"]["n"], report["sample"]["keep"],
           report["sample"]["junk"], report["sample"]["unlabelled"]),
        "confusion: tp=%d fp=%d fn=%d tn=%d" % (
            m["confusion"]["tp"], m["confusion"]["fp"],
            m["confusion"]["fn"], m["confusion"]["tn"]),
        "false-flag rate, messenger keepers: %s"
        % _fmt_prop(m["false_flag_rate_messenger_keepers"]),
        "false-flag rate, all keepers: %s"
        % _fmt_prop(m["false_flag_rate_all_keepers"]),
        "junk recall: %s" % _fmt_prop(m["junk_recall"]),
        "junk precision: %s" % _fmt_prop(m["junk_precision"]),
        "recall by junk subclass:",
    ]
    if not m["recall_by_subclass"]:
        lines.append("  none")
    for sub in sorted(m["recall_by_subclass"]):
        lines.append("  %s: %s" % (sub, _fmt_prop(m["recall_by_subclass"][sub])))
    lines += [
        "train/test split by near-duplicate group: %d group(s) "
        "(train %d, test %d), rows train %d, test %d, unhashed grouped %d, "
        "group_integrity=%s"
        % (sp["near_duplicate_groups"], sp["groups_train"], sp["groups_test"],
           sp["rows_train"], sp["rows_test"],
           sp["items_unhashed_grouped_together"], sp["group_integrity"]),
    ]
    if sp.get("split_warning"):
        lines.append("SPLIT WARNING: %s" % sp["split_warning"])
    if sp["metrics"]["test"]:
        tm = sp["metrics"]["test"]
        lines.append("test false-flag rate, messenger keepers: %s"
                     % _fmt_prop(tm["false_flag_rate_messenger_keepers"]))
        lines.append("test false-flag rate, all keepers: %s"
                     % _fmt_prop(tm["false_flag_rate_all_keepers"]))
        lines.append("test junk recall: %s" % _fmt_prop(tm["junk_recall"]))
    lines += [
        "keepers needed with 0 false flags to bound the rate under 1%%: %d "
        "(exact one-sided 95%%; rule of three ~300; Wilson two-sided ~381)"
        % keepers_needed_for_bound(0.01, 0.95),
        "thresholds remain uncalibrated until owner labels exist; this report "
        "does not change any shipped rule.",
    ]
    return "\n".join(lines) + "\n"


def build_parser():
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter,
        allow_abbrev=False)
    src = ap.add_mutually_exclusive_group()
    src.add_argument("--plan", help="scan output plan.json (candidates only)")
    src.add_argument("--inventory",
                     help="PRIVATE local inventory CSV from declutter_scan.py "
                          "--eval-inventory (includes keep rows)")
    ap.add_argument("--labels", help="local labels.csv from review_ui.py (keep/junk)")
    ap.add_argument("--seed", type=int, default=0, help="sampling/split seed (default 0)")
    ap.add_argument("--sample-uniform", type=int, default=0,
                    help="write a template sampling N units uniformly")
    ap.add_argument("--sample-targeted", type=int, default=0,
                    help="write a template sampling N units per --stratum")
    ap.add_argument("--stratum", action="append", default=[],
                    help="targeted stratum FIELD=VALUE (origin,class,subclass,kind), "
                         "repeatable; never combined with --sample-uniform")
    ap.add_argument("--sample-out", help="output CSV for sampling modes")
    ap.add_argument("--force", action="store_true",
                    help="with sampling: overwrite an existing --sample-out file")
    ap.add_argument("--test-fraction", type=float, default=0.3,
                    help="near-duplicate group fraction held out as test (default 0.3)")
    ap.add_argument("--phash-threshold", type=int, default=PHASH_THRESHOLD_DEFAULT,
                    help="dHash Hamming threshold for near-duplicate groups (default 8)")
    ap.add_argument("--luma-tolerance", type=float, default=LUMA_TOLERANCE_DEFAULT,
                    help="mean-luma tolerance for near-duplicate groups (default 24)")
    ap.add_argument("--list-false-flags", action="store_true",
                    help="print local paths of keepers predicted flagged (stdout only)")
    ap.add_argument("--list-missed", action="store_true",
                    help="print local paths of junk labels predicted keep (stdout only)")
    ap.add_argument("--summary", help="write the counts-only shareable summary here")
    ap.add_argument("--out", help="write the aggregate JSON report here (private)")
    ap.add_argument("--json", action="store_true", help="machine-readable stdout")
    return ap


def _load_source(args):
    if args.inventory:
        return load_inventory(args.inventory)
    if args.plan:
        return load_plan(args.plan)
    return None, None


def main(argv=None):
    ml.fix_stdio()
    ap = build_parser()
    a = ap.parse_args(argv)
    sampling = bool(a.sample_uniform or a.sample_targeted)
    if sampling:
        if a.sample_uniform and a.sample_targeted:
            ap.error("--sample-uniform and --sample-targeted are never mixed")
        if a.sample_uniform < 0 or a.sample_targeted < 0:
            ap.error("sample counts must be >= 0")
        if not a.sample_out:
            ap.error("--sample-out is required with --sample-uniform/--sample-targeted")
        if not a.inventory and not a.plan:
            ap.error("--inventory or --plan is required")
        if a.sample_uniform and a.stratum:
            ap.error("--stratum is only valid with --sample-targeted (never mixed)")
        if a.sample_targeted and not a.stratum:
            ap.error("--sample-targeted needs at least one --stratum FIELD=VALUE")
        try:
            universe, _source = _load_source(a)
            if _source == "plan":
                raise ValueError(
                    "--plan lists candidate rows only (no keepers), so uniform "
                    "calibration sampling cannot cover keepers; write the "
                    "private inventory with declutter_scan.py --eval-inventory "
                    "and pass --inventory")
            strata = [parse_stratum(s) for s in a.stratum] if a.sample_targeted else ()
            n = write_sample(universe, a.sample_out, "uniform" if a.sample_uniform
                             else "targeted", a.sample_uniform or a.sample_targeted,
                             a.seed, strata, force=a.force)
        except (ValueError, OSError) as exc:
            sys.exit(str(exc))
        print("wrote %d blank label row(s) (%s mode, seed %d)"
              % (n, "uniform" if a.sample_uniform else "targeted", a.seed))
        return 0

    if a.stratum:
        ap.error("--stratum requires --sample-targeted")
    if not a.labels:
        ap.error("--labels is required (or use --sample-uniform/--sample-targeted)")
    if not a.inventory and not a.plan:
        ap.error("--inventory or --plan is required")
    if not (0.0 <= a.test_fraction < 1.0):
        ap.error("--test-fraction must be in [0, 1)")
    if a.phash_threshold < 0 or a.luma_tolerance < 0:
        ap.error("hash thresholds must be >= 0")

    try:
        universe, source = _load_source(a)
        if source == "plan":
            raise ValueError(
                "--plan lists candidate rows only (no keepers): calibration "
                "false-flag rates and junk recall would be degenerate (every "
                "candidate is flagged). Write the private inventory with "
                "declutter_scan.py --eval-inventory and pass --inventory")
        labels, unlabelled = load_labels(a.labels)
        items = build_items(universe, labels)
        report = {
            "tool": "media-declutter-eval",
            "version": VERSION,
            "seed": a.seed,
            "source": source,
            "sample": {
                "n": len(items),
                "keep": sum(1 for it in items if it["label"] == LABEL_KEEP),
                "junk": sum(1 for it in items if it["label"] == LABEL_JUNK),
                "unlabelled": unlabelled,
            },
            "metrics": evaluate(items, a.seed, a.test_fraction,
                                a.phash_threshold, a.luma_tolerance),
            "keepers_needed_under_1pct_zero_flags": keepers_needed_for_bound(0.01, 0.95),
            "note": ("local calibration only; labels stay on this machine; "
                     "near-duplicate groups only split train/test and never "
                     "propagate a label; thresholds stay uncalibrated"),
        }
    except ValueError as exc:
        sys.exit(str(exc))

    try:
        if a.summary:
            parent = os.path.dirname(os.path.abspath(a.summary))
            os.makedirs(parent, exist_ok=True)
            with open(a.summary, "w", encoding="utf-8") as fh:
                fh.write(summary_text(report))
        if a.out:
            parent = os.path.dirname(os.path.abspath(a.out))
            os.makedirs(parent, exist_ok=True)
            with open(a.out, "w", encoding="utf-8") as fh:
                json.dump(report, fh, indent=1, sort_keys=True)
                fh.write("\n")
    except OSError as exc:
        sys.exit("cannot write report: %s" % exc)

    if a.json:
        print(json.dumps(report, indent=1, sort_keys=True))
        return 0

    print("media-declutter evaluation (local; labels never leave this machine)")
    print(summary_text(report), end="")
    if a.list_false_flags:
        false_flags = [it["path"] for it in items
                       if it["label"] == LABEL_KEEP
                       and it["pred_class"] in FLAGGED_CLASSES]
        print("false-flagged keepers (local only):")
        for p in sorted(false_flags):
            print("  %s" % p)
    if a.list_missed:
        missed = [it["path"] for it in items
                  if it["label"] == LABEL_JUNK
                  and it["pred_class"] not in FLAGGED_CLASSES]
        print("missed junk labels (local only):")
        for p in sorted(missed):
            print("  %s" % p)
    return 0


if __name__ == "__main__":
    sys.exit(main())
