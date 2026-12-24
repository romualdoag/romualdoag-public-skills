#!/usr/bin/env python3
"""Opt-in local re-ranking of declutter candidates from owner keep/junk labels (#643).

Reads a PRIVATE plan.json (declutter_scan.py) and the owner's local labels.csv
(review_ui declutter profile: path,label,... with keep/junk only).  Fits a
small stdlib L2-regularised logistic head on metadata-derived features and
ONLY orders candidates.  It never writes labels, never preselects, clears,
moves or deletes media, and never propagates a label across a near-duplicate
(grouping is advisory for held-out splits/diagnostics only).

- own labels: keep/junk only; sensitive/not_sensitive labels are rejected;
- own model file (tool = media-declutter-learn-review) and local private
  cache (0600, keyed by content SHA-256 + feature/model version, no paths or
  labels, `--purge-cache`/`--delete-embeddings` removes it);
- stdlib only, no network, no uploads, no model downloads;
- default behaviour leaves plan/review outputs unchanged; scan only reorders
  rows when the owner passes `--learn-model`;
- `--eval` runs a held-out near-duplicate-group split and compares cues,
  optional bakeoff modes (zero_shot, text_ratio, combined) and the probe;
  it uses declutter_eval.py/declutter_phash.py when present, otherwise a
  stdlib fallback with the same group-integrity rules.

Usage
  python3 -I scripts/declutter_learn.py --plan OUT/plan.json --build-cache
  python3 -I scripts/declutter_learn.py --plan OUT/plan.json --labels labels.csv \
      --train --model-out learn-model.json [--cache FILE] [--l2 1.0]
  python3 -I scripts/declutter_learn.py --plan OUT/plan.json --model learn-model.json \
      --rank --rank-out ranked.csv
  python3 -I scripts/declutter_learn.py --plan OUT/plan.json --labels labels.csv \
      --eval [--scores bakeoff-scores.csv] [--seed 7] [--test-fraction 0.3]
  python3 -I scripts/declutter_learn.py --purge-cache [--cache FILE]

Exit codes: 0 ok, 1 refused/failed (bad data, unmatched labels, missing
classes, corrupt cache, wrong model), 2 usage error.
"""
import argparse
import csv
import json
import math
import os
import random
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import learn_core as lc  # noqa: E402
import medialib as ml  # noqa: E402

VERSION = "2.0.13"
SCHEMA = 1
TOOL = "media-declutter-learn-review"
EMBEDDING_VERSION = "declutter-row-v1"
MODEL_VERSION = "media-declutter-learn-1.0.0"
DEFAULT_L2 = 1.0
LABEL_KEEP = "keep"
LABEL_JUNK = "junk"
FEATURE_NAMES = (
    "class_junk", "class_review", "kind_video", "origin_whatsapp",
    "has_capture_date", "reason_screenshot", "reason_useful",
    "reason_screen_recording", "reason_video", "reason_pixel_or_ocr",
    "subclass_chat", "subclass_forwarded_video", "size_log",
)


def _key(path):
    try:
        return ml.norm_path_key(path)
    except Exception:  # noqa: BLE001 - synthetic paths in tests
        return os.path.normcase(os.path.abspath(path))


def default_cache_path():
    if os.environ.get("XDG_CACHE_HOME"):
        base = os.environ["XDG_CACHE_HOME"]
    elif sys.platform == "darwin":
        base = os.path.join(os.path.expanduser("~"), "Library", "Caches")
    elif os.name == "nt":
        base = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~/.cache")
    else:
        base = os.path.expanduser("~/.cache")
    return os.path.join(base, "media-declutter", "declutter-learn-cache.json")


def _reasons_text(row):
    val = row.get("reasons")
    if isinstance(val, (list, tuple)):
        return " ".join(str(v) for v in val)
    return str(val or "")


def features_from_row(row):
    """Deterministic metadata feature vector for one plan row (no pixels)."""
    row = row or {}
    cls = str(row.get("class") or "")
    subclass = str(row.get("subclass") or "").lower()
    reasons = _reasons_text(row).lower()
    kind = str(row.get("kind") or "")
    origin = str(row.get("origin") or "").lower()
    try:
        size = float(row.get("size_bytes") or 0.0)
    except (TypeError, ValueError):
        size = 0.0
    size_log = math.log1p(max(0.0, size)) / 20.0
    return [
        1.0 if cls == "junk-candidate" else 0.0,
        1.0 if cls == "review" else 0.0,
        1.0 if (kind == "video" or "video" in subclass) else 0.0,
        1.0 if origin == "whatsapp" else 0.0,
        1.0 if str(row.get("capture_date") or "").strip() else 0.0,
        1.0 if "screenshot" in reasons else 0.0,
        1.0 if "useful_name_hint" in reasons else 0.0,
        1.0 if "screen_recording" in reasons else 0.0,
        1.0 if "video_" in reasons or "video" in subclass else 0.0,
        1.0 if ("pixel_" in reasons or "ocr_" in reasons) else 0.0,
        1.0 if subclass == "chat" else 0.0,
        1.0 if subclass in ("forwarded video", "forwarded_video") else 0.0,
        max(0.0, min(2.0, size_log)),
    ]


def _valid_sha(value):
    sha = str(value or "").strip().lower()
    return sha if len(sha) == 64 and all(c in "0123456789abcdef" for c in sha) else None


def content_hash(row):
    sha = _valid_sha((row or {}).get("sha256"))
    if sha:
        return sha
    path = (row or {}).get("path")
    if path and os.path.isfile(path):
        return lc.sha256_file(path)
    return None


# ---- local sensitive cache -------------------------------------------------

def _feature_digest(features):
    """Stable digest of the feature vector (metadata-derived, not content)."""
    import hashlib
    rounded = [round(float(v), 10) for v in features]
    return hashlib.sha256(json.dumps(rounded).encode("utf-8")).hexdigest()[:16]


def _cache_key(sha256, feature_digest, embedding_version=EMBEDDING_VERSION,
               model_version=MODEL_VERSION):
    return "%s|%s|%s|%s" % (sha256, feature_digest, embedding_version,
                            model_version)


def new_cache():
    return {"schema": SCHEMA, "tool": TOOL, "version": VERSION, "entries": {}}


def load_cache(path):
    if not os.path.isfile(path):
        return new_cache()
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError) as exc:
        raise ValueError("cannot read declutter learn cache: %s" % exc)
    if not isinstance(data, dict) or data.get("schema") != SCHEMA \
            or data.get("tool") != TOOL or not isinstance(data.get("entries"), dict):
        raise ValueError("declutter learn cache has an unsupported or corrupt schema")
    for key, entry in data["entries"].items():
        if not isinstance(entry, dict) or not isinstance(entry.get("embedding"), list):
            raise ValueError("declutter learn cache entry %r is corrupt" % (key[:24],))
        for val in entry["embedding"]:
            if isinstance(val, bool) or not isinstance(val, (int, float)) \
                    or not math.isfinite(float(val)):
                raise ValueError("declutter learn cache entry %r has a bad value" % (key[:24],))
    return data


def save_cache(path, cache):
    lc.write_private_json(path, cache)


def purge_cache(path):
    entries = 0
    if os.path.isfile(path):
        try:
            with open(path, encoding="utf-8") as fh:
                data = json.load(fh)
            if isinstance(data, dict) and isinstance(data.get("entries"), dict):
                entries = len(data["entries"])
        except (OSError, ValueError):
            entries = 0
        try:
            os.unlink(path)
        except OSError as exc:
            raise ValueError("cannot delete declutter learn cache: %s" % exc)
        return True, entries
    return False, 0


def _put_entry(cache, row, model_version=MODEL_VERSION, sha=None, features=None):
    if sha is None:
        sha = content_hash(row)
    if not sha:
        return None
    emb = list(features) if features is not None else features_from_row(row)
    key = _cache_key(sha, _feature_digest(emb), EMBEDDING_VERSION, model_version)
    entry = {
        "sha256": sha,
        "model_version": model_version,
        "embedding_version": EMBEDDING_VERSION,
        "embedding": [float(v) for v in emb],
    }
    existed = key in cache["entries"]
    changed = existed and cache["entries"].get(key) != entry
    cache["entries"][key] = entry
    return "updated" if changed else ("same" if existed else "added")


def load_plan(path):
    try:
        with open(path, encoding="utf-8") as fh:
            plan = json.load(fh)
    except (OSError, ValueError) as exc:
        raise ValueError("cannot read plan.json: %s" % exc)
    rows = plan.get("rows") if isinstance(plan, dict) else None
    if not isinstance(rows, list):
        raise ValueError("plan.json has no `rows` list (run declutter_scan.py)")
    return plan


def build_cache_from_plan(plan, cache_path, model_version=MODEL_VERSION):
    cache = load_cache(cache_path) if cache_path else new_cache()
    stats = {"rows": len(plan.get("rows") or []), "entries": 0,
             "added": 0, "updated": 0, "unchanged": 0, "skipped": 0}
    for row in plan.get("rows") or []:
        if not isinstance(row, dict):
            stats["skipped"] += 1
            continue
        res = _put_entry(cache, row, model_version)
        if res is None:
            stats["skipped"] += 1
        elif res == "added":
            stats["added"] += 1
        elif res == "updated":
            stats["updated"] += 1
        else:
            stats["unchanged"] += 1
    stats["entries"] = len(cache["entries"])
    if cache_path:
        save_cache(cache_path, cache)
    return stats


# ---- labels and training ---------------------------------------------------

def load_labels(path):
    """Read declutter labels.csv -> [{'path','label'(bool, True=junk)}].

    Only keep/junk are accepted: media-sensitive labels (sensitive,
    not_sensitive, etc.) are rejected on purpose so the two models cannot be
    mixed.
    """
    try:
        fh = open(path, newline="", encoding="utf-8-sig")
    except OSError as exc:
        raise ValueError("cannot read labels.csv: %s" % exc)
    with fh:
        reader = csv.DictReader(fh)
        if not reader.fieldnames or "path" not in reader.fieldnames \
                or "label" not in reader.fieldnames:
            raise ValueError("labels.csv needs `path` and `label` columns")
        rows, seen = [], {}
        for lineno, row in enumerate(reader, 2):
            p = (row.get("path") or "").strip()
            if not p:
                continue
            raw = (row.get("label") or "").strip().lower()
            if not raw:
                continue
            if raw not in (LABEL_KEEP, LABEL_JUNK):
                raise ValueError(
                    "labels.csv row %d has unknown label %r: declutter labels "
                    "are keep/junk only (media-sensitive labels are rejected)"
                    % (lineno, raw[:30]))
            k = _key(p)
            if k in seen:
                raise ValueError("labels.csv row %d repeats a path already "
                                 "labelled on row %d" % (lineno, seen[k]))
            seen[k] = lineno
            rows.append({"path": p, "label": raw == LABEL_JUNK})
    if not rows:
        raise ValueError("labels.csv has no labelled rows (all blank?)")
    return rows


def prepare_training(plan, labels, cache_path=None, model_version=MODEL_VERSION,
                     use_cache=True):
    by_key = {_key(r.get("path")): r for r in (plan.get("rows") or [])
              if isinstance(r, dict) and r.get("path")}
    cache = new_cache()
    cache_dirty = False
    if cache_path and use_cache:
        cache = load_cache(cache_path)
    X, y, hits, misses, unmatched = [], [], 0, 0, 0
    for row in labels:
        plan_row = by_key.get(_key(row["path"]))
        if plan_row is None:
            unmatched += 1
            continue
        sha = content_hash(plan_row)
        expected = features_from_row(plan_row)
        emb = None
        if sha and cache_path and use_cache:
            key = _cache_key(sha, _feature_digest(expected), EMBEDDING_VERSION,
                             model_version)
            entry = cache["entries"].get(key)
            if isinstance(entry, dict) and isinstance(entry.get("embedding"), list) \
                    and [round(float(v), 10) for v in entry["embedding"]] == \
                    [round(float(v), 10) for v in expected]:
                emb = [float(v) for v in entry["embedding"]]
                hits += 1
        if emb is None:
            emb = expected
            if sha and cache_path and use_cache:
                misses += 1
                _put_entry(cache, plan_row, model_version, sha=sha,
                           features=expected)
                cache_dirty = True
        X.append(emb)
        y.append(bool(row["label"]))
    if unmatched:
        raise ValueError("%d labelled row(s) do not match any plan row (%d "
                         "matched); use the same scan output and labels.csv"
                         % (unmatched, len(X)))
    if not X:
        raise ValueError("no labelled rows matched plan rows")
    if len(set(len(r) for r in X)) != 1:
        raise ValueError("mixed feature lengths in labelled rows")
    if cache_dirty and cache_path:
        save_cache(cache_path, cache)
    meta = {"n": len(X), "positives": sum(1 for v in y if v),
            "negatives": sum(1 for v in y if not v),
            "embedding_version": EMBEDDING_VERSION,
            "cache_hits": hits, "cache_misses": misses,
            "cache_entries": len(cache["entries"]) if cache_path else 0}
    return X, y, meta


def train_model(plan, labels, cache_path=None, l2=DEFAULT_L2,
                model_version=MODEL_VERSION, use_cache=True):
    X, y, meta = prepare_training(plan, labels, cache_path=cache_path,
                                  model_version=model_version, use_cache=use_cache)
    model = lc.fit_logistic(
        X, y, l2=l2, feature_names=list(FEATURE_NAMES), schema=SCHEMA,
        version=VERSION, tool=TOOL, model_version=model_version,
        embedding_version=EMBEDDING_VERSION,
        positive_name="junk", negative_name="keep")
    model["model_version"] = model_version
    model["embedding_version"] = EMBEDDING_VERSION
    model["cache_hits"] = meta["cache_hits"]
    model["cache_misses"] = meta["cache_misses"]
    model["n"] = meta["n"]
    model["positives"] = meta["positives"]
    model["negatives"] = meta["negatives"]
    model["only_reranks"] = True
    model["never_auto_clear"] = True
    model["never_propagates_labels"] = True
    return model, meta


def save_model(path, model):
    lc.write_private_json(path, model)


def load_model(path):
    try:
        with open(path, encoding="utf-8") as fh:
            model = json.load(fh)
    except (OSError, ValueError) as exc:
        raise ValueError("cannot read declutter learn model: %s" % exc)
    if not isinstance(model, dict) or model.get("schema") != SCHEMA:
        raise ValueError("declutter learn model has an unsupported schema")
    if model.get("tool") != TOOL:
        raise ValueError("not a declutter learn model (tool %r); media-sensitive "
                         "models are rejected" % (model.get("tool"),))
    dim = model.get("feature_dim")
    if not isinstance(dim, int) or dim <= 0:
        raise ValueError("declutter learn model has no valid feature_dim")
    for key in ("mean", "scale", "coef"):
        vals = model.get(key)
        if not isinstance(vals, list) or len(vals) != dim or any(
                isinstance(v, bool) or not isinstance(v, (int, float))
                or not math.isfinite(float(v)) for v in vals):
            raise ValueError("declutter learn model field %r is invalid" % key)
    if any(float(v) <= 0 for v in model["scale"]):
        raise ValueError("declutter learn model scale entries must be > 0")
    if isinstance(model.get("intercept"), bool) or \
            not isinstance(model.get("intercept"), (int, float)) \
            or not math.isfinite(float(model.get("intercept"))):
        raise ValueError("declutter learn model intercept is invalid")
    return model


def score_row(model, row):
    features = features_from_row(row)
    if len(features) != model["feature_dim"]:
        return None
    return lc.predict_proba(model, features)


def score_rows(model, rows):
    return [score_row(model, row) for row in rows]


def rank_rows(model, rows):
    """Return (ordered_rows_with_score, scores) — ordering only, no mutation."""
    scored = []
    for i, row in enumerate(rows):
        score = score_row(model, row)
        scored.append((i, score, row))
    if any(score is None for _i, score, _r in scored):
        return None, [score for _i, score, _r in scored]
    scored.sort(key=lambda t: (-round(t[1], 9), t[0]))
    out = []
    for rank, (idx, score, row) in enumerate(scored, 1):
        item = dict(row)
        item["learn_score"] = round(float(score), 6)
        item["learn_rank"] = rank
        out.append(item)
    return out, [t[1] for t in scored]


# ---- held-out evaluation ---------------------------------------------------

def _labels_file_rows(path, plan):
    """Join plan rows to owner labels; keeps raw labels path for errors."""
    labels = load_labels(path)
    by_key = {_key(r.get("path")): r for r in plan.get("rows") or []
              if isinstance(r, dict) and r.get("path")}
    items, unmatched = [], 0
    for row in labels:
        plan_row = by_key.get(_key(row["path"]))
        if plan_row is None:
            unmatched += 1
            continue
        item = dict(plan_row)
        item["label"] = LABEL_JUNK if row["label"] else LABEL_KEEP
        items.append(item)
    if unmatched:
        raise ValueError("%d labelled row(s) do not match any plan row (%d "
                         "matched); use the same scan output and labels.csv"
                         % (unmatched, len(items)))
    if not items:
        raise ValueError("no labelled rows matched plan rows")
    return items


def _fallback_group_split(items, seed=0, test_fraction=0.3, threshold=8,
                          hash_fn=None):
    groups = lc.group_near_duplicates(
        [{"path": it["path"], "sha256": it.get("sha256")} for it in items],
        threshold=threshold, hash_fn=hash_fn)
    gid_of = {}
    for i in range(len(items)):
        gid_of[i] = "g%d" % (i + 1)
    for g in groups:
        for member in g["members"]:
            gid_of[member] = g["key"]
    gids = sorted(set(gid_of.values()))
    rng = random.Random(seed)
    shuffled = list(gids)
    rng.shuffle(shuffled)
    if test_fraction <= 0.0:
        n_test = 0
    elif len(gids) <= 1:
        n_test = 0
    else:
        n_test = int(round(len(gids) * test_fraction))
        n_test = max(1, min(len(gids) - 1, n_test))
    test_gids = set(shuffled[:n_test])
    splits = {}
    for i, it in enumerate(items):
        gid = gid_of[i]
        splits[it["path"]] = "test" if gid in test_gids else "train"
    return splits, {"harness": "builtin", "groups": len(gids),
                    "groups_train": len(gids) - len(test_gids),
                    "groups_test": len(test_gids),
                    "rows_train": sum(1 for v in splits.values() if v == "train"),
                    "rows_test": sum(1 for v in splits.values() if v == "test")}


def held_out_split(items, seed=0, test_fraction=0.3, hash_fn=None,
                   eval_module=None):
    """Split by near-duplicate group, preferring declutter_eval when present."""
    if eval_module is None:
        try:
            import declutter_eval as eval_module  # type: ignore
        except Exception:  # noqa: BLE001
            eval_module = None
    if eval_module is not None and callable(getattr(eval_module, "near_duplicate_split", None)):
        try:
            splits, info = eval_module.near_duplicate_split(
                items, seed, test_fraction)
            out = {"harness": "declutter_eval", "groups": info.get("near_duplicate_groups"),
                   "groups_train": info.get("groups_train"),
                   "groups_test": info.get("groups_test"),
                   "rows_train": info.get("rows_train"),
                   "rows_test": info.get("rows_test"),
                   "test_split_empty": info.get("test_split_empty"),
                   "split_warning": info.get("split_warning"),
                   "group_integrity": info.get("group_integrity")}
            # An empty side (single group or all files unhashable) leaves the
            # probe untrained; fall back to the builtin content-hash split so
            # the evaluation still has train and test rows.
            if (not splits
                    or not any(v == "test" for v in splits.values())
                    or not any(v == "train" for v in splits.values())):
                raise ValueError("eval harness split has an empty side")
            return splits, out
        except Exception:  # noqa: BLE001 - fallback keeps the tool usable alone
            pass
    return _fallback_group_split(items, seed, test_fraction, hash_fn=hash_fn)


def _cues_score(row):
    cls = str((row or {}).get("class") or "")
    if cls == "junk-candidate":
        return 1.0
    if cls == "review":
        return 0.5
    return 0.0


def roc_auc(labels, scores):
    pos = [s for y, s in zip(labels, scores) if y]
    neg = [s for y, s in zip(labels, scores) if not y]
    if not pos or not neg:
        return None
    wins = 0.0
    for p in pos:
        for n in neg:
            if p > n:
                wins += 1.0
            elif p == n:
                wins += 0.5
    return round(wins / float(len(pos) * len(neg)), 6)


def queue_reduction(labels, scores, recall_floor=0.95):
    """Prefix positions needed to reach recall_floor (baseline vs ranked)."""
    if not (0.0 < float(recall_floor) <= 1.0):
        raise ValueError("recall_floor must be in (0, 1]")
    n_junk = sum(1 for y in labels if y)
    if n_junk == 0:
        return {"found": False, "recall_floor": float(recall_floor),
                "baseline_k": None, "ranked_k": None}
    need = int(math.ceil(float(recall_floor) * n_junk))
    base_order = list(range(len(labels)))
    ranked_order = sorted(range(len(labels)),
                          key=lambda i: (-float(scores[i]), i))
    def _k(order):
        got = 0
        for pos, i in enumerate(order, 1):
            if labels[i]:
                got += 1
                if got >= need:
                    return pos
        return len(order)
    return {"found": True, "recall_floor": float(recall_floor),
            "need": need, "n_junk": n_junk,
            "baseline_k": _k(base_order), "ranked_k": _k(ranked_order)}


def _load_mode_scores(path):
    """Read optional bakeoff scores CSV (path,cues,zero_shot,text_ratio,combined)."""
    if not path:
        return {}
    try:
        fh = open(path, newline="", encoding="utf-8-sig")
    except OSError as exc:
        raise ValueError("cannot read scores file: %s" % exc)
    modes = {}
    with fh:
        reader = csv.DictReader(fh)
        fields = reader.fieldnames or []
        if "path" not in fields:
            raise ValueError("scores file needs a path column")
        for row in reader:
            p = (row.get("path") or "").strip()
            if not p:
                continue
            entry = {}
            for name in ("cues", "zero_shot", "text_ratio", "combined"):
                if name in fields and row.get(name) not in (None, ""):
                    try:
                        entry[name] = float(row[name])
                    except ValueError:
                        continue
            modes[_key(p)] = entry
    return modes


def _probe_text_combined(probe_scores, text_scores, alpha=0.5):
    return [round(alpha * p + (1.0 - alpha) * t, 6)
            for p, t in zip(probe_scores, text_scores)]


def evaluate_learn(plan, labels_path, seed=0, test_fraction=0.3, l2=DEFAULT_L2,
                   scores_path=None, hash_fn=None, eval_module=None):
    """Held-out metrics comparing cues, optional bakeoff modes and the probe."""
    items = _labels_file_rows(labels_path, plan)
    splits, split_info = held_out_split(
        items, seed=seed, test_fraction=test_fraction, hash_fn=hash_fn,
        eval_module=eval_module)
    train = [it for it in items if splits[it["path"]] == "train"]
    test = [it for it in items if splits[it["path"]] == "test"]
    report = {
        "tool": "media-declutter-learn", "version": VERSION,
        "seed": seed, "test_fraction": test_fraction,
        "split": split_info,
        "probe_trained": False, "modes": {},
        "note": ("held-out by near-duplicate group; a label is never copied "
                 "across a group; re-rank/ordering metrics only, no verdict "
                 "change, no auto-clear, no label propagated"),
    }
    if not train or not test:
        return report
    if not any(it["label"] == LABEL_JUNK for it in train) or \
            not any(it["label"] == LABEL_KEEP for it in train):
        report["probe_note"] = "train split needs both keep and junk labels"
    else:
        X = [features_from_row(it) for it in train]
        y = [it["label"] == LABEL_JUNK for it in train]
        model = lc.fit_logistic(
            X, y, l2=l2, feature_names=list(FEATURE_NAMES), schema=SCHEMA,
            version=VERSION, tool=TOOL, model_version=MODEL_VERSION,
            embedding_version=EMBEDDING_VERSION,
            positive_name="junk", negative_name="keep")
        report["probe_trained"] = True
        test_labels = [it["label"] == LABEL_JUNK for it in test]
        probe_scores = [lc.predict_proba(model, features_from_row(it))
                        for it in test]
        mode_scores = {
            "cues": [_cues_score(it) for it in test],
            "probe": probe_scores,
        }
        external = _load_mode_scores(scores_path) if scores_path else {}
        if external:
            by_key = {_key(it["path"]): it for it in test}
            extern_modes = {}
            for key, entry in external.items():
                if key in by_key:
                    for name, val in entry.items():
                        extern_modes.setdefault(name, {})[key] = val
            if "cues" in extern_modes and len(extern_modes["cues"]) == len(test):
                mode_scores["cues_bakeoff"] = [
                    extern_modes["cues"].get(_key(it["path"]), 0.0) for it in test]
            for name in ("zero_shot", "text_ratio", "combined"):
                if name in extern_modes and len(extern_modes[name]) == len(test):
                    vals = [extern_modes[name].get(_key(it["path"]), 0.0)
                            for it in test]
                    mode_scores[name] = vals
                    if name == "text_ratio":
                        mode_scores["probe+text_ratio"] = _probe_text_combined(
                            probe_scores, vals)
        for name, scores in mode_scores.items():
            report["modes"][name] = {
                "n": len(scores),
                "auc": roc_auc(test_labels, scores),
                "queue_reduction": queue_reduction(test_labels, scores, 0.95),
            }
    report["n_labelled"] = len(items)
    report["n_keep"] = sum(1 for it in items if it["label"] == LABEL_KEEP)
    report["n_junk"] = sum(1 for it in items if it["label"] == LABEL_JUNK)
    return report


def _reference_roots(plan):
    roots = []
    opts = (plan or {}).get("options") if isinstance(plan, dict) else None
    if isinstance(opts, dict):
        for r in opts.get("roots") or []:
            if isinstance(r, str) and r.strip():
                roots.append(os.path.abspath(r))
    return roots


def guard_local_output(path, plan=None):
    """Refuse to write a learn output inside a Photos library or scanned root."""
    if not path:
        return
    ap = os.path.abspath(path)
    if ml.is_in_photos_library(ap):
        raise ValueError("REFUSED: %s is inside a Photos library "
                         "(*.photoslibrary); choose a folder outside it" % ap)
    for root in _reference_roots(plan):
        if ml.path_inside(ap, root):
            raise ValueError("REFUSED: %s is inside scanned root %s "
                             "(learn outputs must stay outside the library)"
                             % (ap, root))


# ---- CLI -------------------------------------------------------------------

def _write_private_csv(path, header, rows):
    parent = os.path.dirname(os.path.abspath(path))
    if parent:
        try:
            os.makedirs(parent, mode=0o700, exist_ok=True)
        except OSError as exc:
            raise ValueError("cannot create local folder: %s" % exc)
    tmp = None
    try:
        fd, tmp = tempfile.mkstemp(prefix=".declutter-rank-", suffix=".tmp",
                                   dir=parent)
        if os.name != "nt":
            try:
                os.chmod(tmp, 0o600)
            except OSError:
                pass
        with os.fdopen(fd, "w", newline="", encoding="utf-8") as fh:
            w = csv.writer(fh)
            w.writerow(header)
            w.writerows(rows)
        os.replace(tmp, path)
        if os.name != "nt":
            try:
                os.chmod(path, 0o600)
            except OSError:
                pass
    except OSError as exc:
        raise ValueError("cannot write local ranked file: %s" % exc)
    finally:
        if tmp and os.path.exists(tmp):
            try:
                os.unlink(tmp)
            except OSError:
                pass


def build_parser():
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter,
        allow_abbrev=False)
    ap.add_argument("--plan", help="scan output plan.json (private local file)")
    ap.add_argument("--labels", help="local labels.csv (keep/junk only)")
    ap.add_argument("--cache", help="local learn cache file (default: user cache)")
    ap.add_argument("--model", help="local declutter learn model JSON (for --rank)")
    ap.add_argument("--model-out", help="write the local model JSON here (--train)")
    ap.add_argument("--rank-out", help="private local CSV path,rank,score (--rank)")
    ap.add_argument("--scores", help="optional bakeoff scores CSV for --eval")
    ap.add_argument("--l2", type=float, default=DEFAULT_L2,
                    help="L2 regularisation strength (default 1.0)")
    ap.add_argument("--seed", type=int, default=0, help="split seed for --eval")
    ap.add_argument("--test-fraction", type=float, default=0.3,
                    help="near-duplicate group fraction held out (default 0.3)")
    ap.add_argument("--build-cache", action="store_true",
                    help="store local feature entries for plan rows")
    ap.add_argument("--train", action="store_true",
                    help="fit the logistic head on local keep/junk labels")
    ap.add_argument("--rank", action="store_true",
                    help="order plan rows by the model (advisory only)")
    ap.add_argument("--eval", action="store_true",
                    help="held-out evaluation (ordering metrics only)")
    ap.add_argument("--purge-cache", action="store_true",
                    help="delete the local cache (features/embeddings)")
    ap.add_argument("--delete-embeddings", action="store_true",
                    help="alias for --purge-cache")
    ap.add_argument("--json", action="store_true", help="machine-readable stdout")
    return ap


def main(argv=None):
    ml.fix_stdio()
    ap = build_parser()
    a = ap.parse_args(argv)
    cache_path = a.cache if a.cache is not None else default_cache_path()
    if cache_path == "":
        cache_path = None
    if a.purge_cache or a.delete_embeddings:
        try:
            if cache_path:
                guard_local_output(cache_path)
            removed, entries = (purge_cache(cache_path) if cache_path
                                else (False, 0))
        except ValueError as exc:
            print("declutter_learn: error: %s" % exc, file=sys.stderr)
            return 1
        out = {"action": "purge-cache", "removed": removed,
               "entries_removed": entries}
        if a.json:
            print(json.dumps(out, sort_keys=True))
        elif removed:
            print("declutter_learn: local cache purged (%d entr%s removed)"
                  % (entries, "y" if entries == 1 else "ies"))
        else:
            print("declutter_learn: no local cache to purge")
        return 0
    if a.build_cache:
        if not a.plan:
            ap.error("--plan is required with --build-cache")
        try:
            if not cache_path:
                raise ValueError("cache is disabled (--cache \"\"): "
                                 "--build-cache needs a local cache file")
            plan = load_plan(a.plan)
            guard_local_output(cache_path, plan)
            stats = build_cache_from_plan(plan, cache_path)
        except ValueError as exc:
            print("declutter_learn: error: %s" % exc, file=sys.stderr)
            return 1
        if a.json:
            print(json.dumps(stats, sort_keys=True))
        else:
            print("declutter_learn: local cache built: %d entr%s (%d added, "
                  "%d updated, %d unchanged, %d skipped)"
                  % (stats["entries"], "y" if stats["entries"] == 1 else "ies",
                     stats["added"], stats["updated"], stats["unchanged"],
                     stats["skipped"]))
        return 0
    if a.train:
        if not a.plan or not a.labels or not a.model_out:
            ap.error("--plan, --labels and --model-out are required with --train")
        try:
            plan = load_plan(a.plan)
            guard_local_output(cache_path, plan)
            guard_local_output(a.model_out, plan)
            labels = load_labels(a.labels)
            model, meta = train_model(plan, labels, cache_path=cache_path,
                                      l2=a.l2)
            save_model(a.model_out, model)
        except ValueError as exc:
            print("declutter_learn: error: %s" % exc, file=sys.stderr)
            return 1
        out = {"action": "train", "n": meta["n"],
               "positives": meta["positives"], "negatives": meta["negatives"],
               "l2": float(a.l2), "cache_hits": meta["cache_hits"],
               "cache_misses": meta["cache_misses"],
               "cache_entries": meta["cache_entries"],
               "only_reranks": True, "never_auto_clear": True,
               "never_propagates_labels": True}
        if a.json:
            print(json.dumps(out, sort_keys=True))
        else:
            print("declutter_learn: trained logistic head on %d label(s) "
                  "(%d junk, %d keep), L2=%g; cache %d hit(s)/%d miss(es); "
                  "model saved locally (re-rank only, never auto-clear, never "
                  "copies labels to near-duplicates)"
                  % (meta["n"], meta["positives"], meta["negatives"], float(a.l2),
                     meta["cache_hits"], meta["cache_misses"]))
        return 0
    if a.rank:
        if not a.plan or not a.model or not a.rank_out:
            ap.error("--plan, --model and --rank-out are required with --rank")
        try:
            plan = load_plan(a.plan)
            guard_local_output(a.rank_out, plan)
            model = load_model(a.model)
            rows = plan.get("rows") or []
            ranked, scores = rank_rows(model, rows)
            if ranked is None:
                raise ValueError("model feature dimension does not match plan rows")
            _write_private_csv(
                a.rank_out, ["path", "rank", "score", "class", "subclass"],
                [[r["path"], r["learn_rank"], "%.6f" % r["learn_score"],
                  r.get("class", ""), r.get("subclass", "")] for r in ranked])
        except ValueError as exc:
            print("declutter_learn: error: %s" % exc, file=sys.stderr)
            return 1
        out = {"action": "rank", "rows": len(ranked), "only_reranks": True,
               "never_auto_clear": True, "labels_written": 0}
        if a.json:
            print(json.dumps(out, sort_keys=True))
        else:
            print("declutter_learn: ranked %d row(s) into a private local file "
                  "(ordering only; no label, class or file was changed)"
                  % len(ranked))
        return 0
    if a.eval:
        if not a.plan or not a.labels:
            ap.error("--plan and --labels are required with --eval")
        try:
            plan = load_plan(a.plan)
            report = evaluate_learn(
                plan, a.labels, seed=a.seed, test_fraction=a.test_fraction,
                l2=a.l2, scores_path=a.scores)
        except ValueError as exc:
            print("declutter_learn: error: %s" % exc, file=sys.stderr)
            return 1
        if a.json:
            print(json.dumps(report, indent=1, sort_keys=True))
            return 0
        print("declutter_learn held-out evaluation (counts only; no paths)")
        print("  labelled %d (keep %d, junk %d); harness %s; rows train/test %s/%s"
              % (report["n_labelled"], report["n_keep"], report["n_junk"],
                 report["split"].get("harness"),
                 report["split"].get("rows_train"),
                 report["split"].get("rows_test")))
        if report.get("probe_note"):
            print("  probe: %s" % report["probe_note"])
        for name in sorted(report.get("modes") or {}):
            m = report["modes"][name]
            qr = m.get("queue_reduction") or {}
            print("  mode %-18s auc=%s queue_k=%s->%s" % (
                name, m.get("auc"), qr.get("baseline_k"), qr.get("ranked_k")))
        print("  note: %s" % report["note"])
        return 0
    ap.error("choose --build-cache, --train, --rank, --eval or "
             "--purge-cache/--delete-embeddings")
    return 2


if __name__ == "__main__":
    sys.exit(main())