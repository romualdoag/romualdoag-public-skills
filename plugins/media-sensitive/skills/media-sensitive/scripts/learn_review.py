#!/usr/bin/env python3
"""Local learned re-ranking for the media-sensitive review queue (SENS-LEARN-REVIEW #613).

Opt-in only.  The module is pure standard library: no new dependencies, no
network, no media uploads, no model downloads.

What it does
  * cache: stores score-derived feature embeddings (and, for a future
    embedder, an explicit `embedding` list carried by plan units) keyed by
    content SHA-256 + embedding version + model version.  The cache is local
    and treated as sensitive data: 0600 file permissions where the OS
    supports them, no paths, no labels, and `--purge-cache` /
    `--delete-embeddings` deletes it.
  * train: fits a small L2-regularised logistic regression on the owner's
    local labels.csv (review_app format: path,label,...) using the cached
    embeddings.  Class-balanced weights plus L2 keep few positives from
    overfitting; at least one positive and one negative label are required.
  * re-rank: scores unlabelled review items so the local review UI can order
    them.  It ONLY re-ranks: predicted tiers, labels and files are never
    changed, no item is auto-cleared, and a `safe` verdict is never copied to
    a near-duplicate.
  * near-duplicates: stdlib dHash/pHash (PDQ-style 64-bit perceptual hash) and
    exact content-hash grouping for one-click review groups.  Grouping is
    advisory/ordering only; the owner still votes explicitly.

Candidate embedder: SigLIP2 ONNX is not bundled here (no new dependency or
download in this card).  Plan units may carry an `embedding` list plus
`embedding_version`; the cache and trainer consume it when present.  The
shipped default embedding is deterministic and derived from the stored
detector/second-opinion scores, so rescoring needs no re-decoding.

Usage
  python3 -I scripts/learn_review.py --plan OUT/plan.json --build-cache
  python3 -I scripts/learn_review.py --plan OUT/plan.json --labels labels.csv \
      --train --model-out learn-model.json [--cache FILE] [--l2 1.0]
  python3 -I scripts/learn_review.py --purge-cache [--cache FILE]
  python3 -I scripts/learn_review.py --delete-embeddings [--cache FILE]

Exit codes: 0 ok, 1 refused/failed (bad data, unmatched labels, missing
classes, corrupt cache), 2 usage error.
"""
import argparse
import csv
import hashlib
import json
import math
import os
import struct
import subprocess
import sys
import tempfile
import zlib

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
try:
    import medialib as ml  # noqa: E402
except Exception:  # noqa: BLE001 - the module stays usable standalone
    ml = None

VERSION = "2.0.11"
SCHEMA = 1
EMBEDDING_VERSION = "scores-v1"
MODEL_VERSION = "media-sensitive-1.0.0"
DEFAULT_L2 = 1.0
NEAR_DUP_DISTANCE = 8
VIDEO_EXT = {"mp4", "mov", "m4v", "3gp", "3g2", "avi", "mkv", "webm", "mts",
             "m2ts", "mpg", "mpeg", "wmv", "flv", "dv", "vob", "insv", "lrv"}
FEATURE_NAMES = ("det_core", "second", "det_x_second", "divergence",
                 "second_ge_cut", "det_ge_review", "exposed", "covered",
                 "second_only", "is_video")
LABEL_YES = {"sensitive", "yes", "y", "1", "true", "nsfw"}
LABEL_NO = {"not_sensitive", "not sensitive", "no", "n", "0", "false", "safe", "keep"}


# ---- paths and small helpers ----------------------------------------------

def _key(path):
    if ml is not None:
        try:
            return ml.norm_path_key(path)
        except Exception:  # noqa: BLE001
            pass
    return os.path.normcase(os.path.abspath(path))


def default_cache_path():
    """Local user-cache path for the learn-review cache (never a library path)."""
    if os.environ.get("XDG_CACHE_HOME"):
        base = os.environ["XDG_CACHE_HOME"]
    elif sys.platform == "darwin":
        base = os.path.expanduser("~/Library/Caches")
    elif os.name == "nt":
        base = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~/.cache")
    else:
        base = os.path.expanduser("~/.cache")
    return os.path.join(base, "media-sensitive", "review-learn-cache.json")


def _score(value):
    if value is None or value == "":
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _clamp01(value):
    value = float(value)
    if value < 0.0:
        return 0.0
    if value > 1.0:
        return 1.0
    return value


def _is_video_path(path):
    return os.path.splitext(str(path or ""))[1].lower().lstrip(".") in VIDEO_EXT


# ---- score extraction and feature embedding --------------------------------

def unit_scores(unit):
    """Summary scores of a plan unit (same fields review.csv carries)."""
    frames = unit.get("frames") or []
    det = max((float(f.get("det_core") or 0.0) for f in frames),
              default=float(unit.get("max_det_core") or 0.0))
    sec_vals = [float(f["second"]) for f in frames if f.get("second") is not None]
    if sec_vals:
        second = max(sec_vals)
    else:
        second = _score(unit.get("max_second"))
    tops = [str(f.get("top") or "") for f in frames if f.get("top")]
    if any(t.endswith("_EXPOSED") for t in tops):
        evidence = "exposed region detected"
    elif any(t.endswith("_COVERED") for t in tops):
        evidence = "covered region detected"
    elif unit.get("tier") != "safe":
        evidence = "second opinion only"
    else:
        evidence = "-"
    files = unit.get("files") or []
    kind = ""
    path = ""
    if files and isinstance(files[0], dict):
        kind = str(files[0].get("kind") or "")
        path = str(files[0].get("path") or "")
    is_video = kind.lower().startswith("video") or _is_video_path(path)
    return {"det_core": _clamp01(det), "second": None if second is None else _clamp01(second),
            "evidence": evidence, "is_video": is_video}


def scores_from_review_item(item):
    """Summary scores from a review_app.py or review_ui.py item dict."""
    row = item.get("row") if isinstance(item.get("row"), dict) else item
    det = _score(item.get("detector", row.get("max_detector")))
    second = _score(item.get("second", row.get("max_second_opinion")))
    evidence = str(item.get("evidence", row.get("evidence")) or "")
    kind = str(item.get("kind", row.get("kind")) or "")
    path = str(item.get("path") or row.get("path") or "")
    is_video = kind.lower().startswith("video") or _is_video_path(path)
    return {"det_core": _clamp01(det if det is not None else 0.0),
            "second": None if second is None else _clamp01(second),
            "evidence": evidence, "is_video": is_video}


def features_from_scores(scores):
    """Deterministic score embedding (no decode, no network)."""
    det = _clamp01(scores.get("det_core") or 0.0)
    second = _clamp01(scores.get("second") or 0.0)
    ev = str(scores.get("evidence") or "").lower()
    return [
        det,
        second,
        det * second,
        abs(det - second),
        1.0 if second >= 0.30 else 0.0,
        1.0 if det >= 0.65 else 0.0,
        1.0 if "exposed" in ev else 0.0,
        1.0 if "covered" in ev else 0.0,
        1.0 if "second opinion only" in ev else 0.0,
        1.0 if scores.get("is_video") else 0.0,
    ]


def unit_embedding(unit):
    """(embedding, embedding_version) for a plan unit.

    An explicit plan `embedding` list (candidate future embedder) wins over the
    deterministic score embedding; both are cached by content hash + version.
    """
    emb = unit.get("embedding")
    if isinstance(emb, list) and emb and all(
            isinstance(v, (int, float)) and not isinstance(v, bool)
            and math.isfinite(float(v)) for v in emb):
        return ([float(v) for v in emb],
                str(unit.get("embedding_version") or "embedding-v1"))
    return features_from_scores(unit_scores(unit)), EMBEDDING_VERSION


def content_hash(unit):
    """Content SHA-256 of the unit's main file (plan carries it; never a path)."""
    files = unit.get("files") or []
    if files and isinstance(files[0], dict):
        sha = str(files[0].get("sha256") or "").strip().lower()
        if len(sha) == 64 and all(c in "0123456789abcdef" for c in sha):
            return sha
    return None


# ---- local sensitive cache -------------------------------------------------

def _cache_key(sha256, embedding_version=EMBEDDING_VERSION,
               model_version=MODEL_VERSION):
    return "%s|%s|%s" % (sha256, embedding_version, model_version)


def new_cache():
    return {"schema": SCHEMA, "tool": "media-sensitive-learn-review",
            "version": VERSION, "entries": {}}


def load_cache(path):
    if not os.path.isfile(path):
        return new_cache()
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError) as exc:
        raise ValueError("cannot read learn-review cache: %s" % exc)
    if not isinstance(data, dict) or data.get("schema") != SCHEMA \
            or not isinstance(data.get("entries"), dict):
        raise ValueError("learn-review cache has an unsupported or corrupt schema")
    for key, entry in data["entries"].items():
        if not isinstance(entry, dict) or not isinstance(entry.get("embedding"), list):
            raise ValueError("learn-review cache entry %r is corrupt" % (key[:24],))
        for val in entry["embedding"]:
            if isinstance(val, bool) or not isinstance(val, (int, float)) \
                    or not math.isfinite(float(val)):
                raise ValueError("learn-review cache entry %r has a bad embedding" % (key[:24],))
    return data


def _write_private_json(path, data):
    """Atomic local write with 0600 permissions where the OS supports it."""
    parent = os.path.dirname(os.path.abspath(path))
    if parent:
        try:
            created = not os.path.isdir(parent)
            os.makedirs(parent, mode=0o700, exist_ok=True)
            if created and os.name != "nt":
                try:
                    os.chmod(parent, 0o700)
                except OSError:
                    pass
        except OSError as exc:
            raise ValueError("cannot create local cache folder: %s" % exc)
    tmp = None
    try:
        fd, tmp = tempfile.mkstemp(prefix=".learn-review-", suffix=".tmp", dir=parent)
        if os.name != "nt":
            try:
                os.chmod(tmp, 0o600)
            except OSError:
                pass
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(data, fh, indent=1, sort_keys=True)
            fh.write("\n")
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
        if os.name != "nt":
            try:
                os.chmod(path, 0o600)
            except OSError:
                pass
    except OSError as exc:
        raise ValueError("cannot write local file: %s" % exc)
    finally:
        if tmp and os.path.exists(tmp):
            try:
                os.unlink(tmp)
            except OSError:
                pass


def save_cache(path, cache):
    _write_private_json(path, cache)


def purge_cache(path):
    """Delete the local cache file. Returns (removed, entries_removed)."""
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
            raise ValueError("cannot delete learn-review cache: %s" % exc)
        return True, entries
    return False, 0


def _put_entry(cache, unit, model_version=MODEL_VERSION):
    sha = content_hash(unit)
    if not sha:
        return None
    emb, ver = unit_embedding(unit)
    scores = unit_scores(unit)
    key = _cache_key(sha, ver, model_version)
    entry = {
        "sha256": sha,
        "model_version": model_version,
        "embedding_version": ver,
        "embedding": [float(v) for v in emb],
        "scores": {
            "det_core": scores["det_core"],
            "second": scores["second"],
            "evidence": scores["evidence"],
            "is_video": bool(scores["is_video"]),
        },
    }
    existed = key in cache["entries"]
    changed = existed and cache["entries"].get(key) != entry
    cache["entries"][key] = entry
    return "updated" if changed else ("same" if existed else "added")


def build_cache_from_plan(plan, cache_path, model_version=MODEL_VERSION):
    """Store embeddings/scores for every hashed plan unit (no paths/labels)."""
    cache = load_cache(cache_path) if cache_path else new_cache()
    stats = {"units": len(plan.get("units") or []), "entries": 0,
             "added": 0, "updated": 0, "unchanged": 0, "skipped": 0}
    for unit in plan.get("units") or []:
        if not isinstance(unit, dict):
            stats["skipped"] += 1
            continue
        res = _put_entry(cache, unit, model_version)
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

def load_plan(path):
    try:
        with open(path, encoding="utf-8") as fh:
            plan = json.load(fh)
    except (OSError, ValueError) as exc:
        raise ValueError("cannot read plan.json: %s" % exc)
    if not isinstance(plan, dict) or not isinstance(plan.get("units"), list):
        raise ValueError("plan.json has no `units` list")
    return plan


def plan_units_by_path(plan):
    out = {}
    for unit in plan.get("units") or []:
        if not isinstance(unit, dict):
            continue
        files = unit.get("files") or []
        if files and isinstance(files[0], dict) and files[0].get("path"):
            out[_key(files[0]["path"])] = unit
    return out


def load_labels(path):
    """Read labels.csv -> [{'path','label'(bool)}]; blanks skipped."""
    try:
        fh = open(path, newline="", encoding="utf-8-sig")
    except OSError as exc:
        raise ValueError("cannot read labels.csv: %s" % exc)
    with fh:
        reader = csv.DictReader(fh)
        if not reader.fieldnames or "path" not in reader.fieldnames \
                or "label" not in reader.fieldnames:
            raise ValueError("labels.csv needs `path` and `label` columns")
        rows = []
        for lineno, row in enumerate(reader, 2):
            p = (row.get("path") or "").strip()
            if not p:
                continue
            raw = (row.get("label") or "").strip().lower()
            if not raw:
                continue
            if raw in LABEL_YES:
                y = True
            elif raw in LABEL_NO:
                y = False
            else:
                raise ValueError("labels.csv row %d has unknown label %r "
                                 "(use sensitive / not_sensitive)" % (lineno, raw[:30]))
            rows.append({"path": p, "label": y})
    if not rows:
        raise ValueError("labels.csv has no labelled rows (all blank?)")
    return rows


def prepare_training(plan, labels, cache_path=None, model_version=MODEL_VERSION,
                     use_cache=True):
    """Join labels to plan units and build X/y from cached embeddings.

    Returns (X, y, meta).  A pre-built cache entry is used as-is, so rescoring
    needs no re-decode/recompute; missing entries are computed and saved.
    """
    by_key = plan_units_by_path(plan)
    cache = new_cache()
    cache_dirty = False
    if cache_path and use_cache:
        cache = load_cache(cache_path)
    X, y, versions = [], [], set()
    unmatched = 0
    hits = misses = 0
    for row in labels:
        unit = by_key.get(_key(row["path"]))
        if unit is None:
            unmatched += 1
            continue
        sha = content_hash(unit)
        if sha and cache_path is not None and use_cache:
            emb, ver = unit_embedding(unit)
            key = _cache_key(sha, ver, model_version)
            entry = cache["entries"].get(key)
            if isinstance(entry, dict) and isinstance(entry.get("embedding"), list):
                emb = [float(v) for v in entry["embedding"]]
                versions.add(entry.get("embedding_version") or ver)
                hits += 1
            else:
                versions.add(ver)
                misses += 1
                _put_entry(cache, unit, model_version)
                cache_dirty = True
            X.append(emb)
            y.append(bool(row["label"]))
        else:
            emb, ver = unit_embedding(unit)
            versions.add(ver)
            X.append(emb)
            y.append(bool(row["label"]))
            if cache_path is not None and sha and use_cache:
                _put_entry(cache, unit, model_version)
                cache_dirty = True
    if unmatched:
        raise ValueError("%d labelled row(s) do not match any unit in plan.json "
                         "(%d matched); use the same scan output and labels.csv"
                         % (unmatched, len(X)))
    if not X:
        raise ValueError("no labelled rows matched plan units")
    if len(versions) > 1:
        raise ValueError("mixed embedding versions in the labelled sample: %s"
                         % sorted(versions))
    if cache_dirty and cache_path:
        save_cache(cache_path, cache)
    meta = {"n": len(X), "positives": sum(1 for v in y if v),
            "negatives": sum(1 for v in y if not v),
            "embedding_version": next(iter(versions)) if versions else EMBEDDING_VERSION,
            "cache_hits": hits, "cache_misses": misses,
            "cache_entries": len(cache["entries"]) if cache_path else 0}
    return X, y, meta


def _sigmoid(z):
    if z >= 0:
        return 1.0 / (1.0 + math.exp(-min(z, 60.0)))
    ez = math.exp(max(z, -60.0))
    return ez / (1.0 + ez)


def _solve_linear(A, b):
    """Gaussian elimination with partial pivoting (pure stdlib)."""
    n = len(b)
    M = [list(A[i]) + [b[i]] for i in range(n)]
    for col in range(n):
        piv = max(range(col, n), key=lambda r: abs(M[r][col]))
        if abs(M[piv][col]) < 1e-12:
            M[piv][col] = 1e-12
        if piv != col:
            M[col], M[piv] = M[piv], M[col]
        pv = M[col][col]
        for r in range(col + 1, n):
            factor = M[r][col] / pv
            if factor:
                for c in range(col, n + 1):
                    M[r][c] -= factor * M[col][c]
    x = [0.0] * n
    for r in range(n - 1, -1, -1):
        s = M[r][n] - sum(M[r][c] * x[c] for c in range(r + 1, n))
        x[r] = s / M[r][r]
    return x


def fit_logistic(X, y, l2=DEFAULT_L2, balanced=True, max_iter=60, tol=1e-8,
                 feature_names=None):
    """Small L2-regularised logistic regression (IRLS/Newton, stdlib only).

    Features are standardised with the training mean/std; the L2 penalty
    applies to the feature coefficients (never the intercept).  Balanced class
    weights give the few positives the same total weight as the negatives;
    l2 must be > 0 so few positives cannot fit a perfect separating hyperplane
    with unbounded weights.
    """
    if not isinstance(l2, (int, float)) or isinstance(l2, bool) or float(l2) <= 0:
        raise ValueError("l2 must be > 0, got %r" % (l2,))
    if not X or len(X) != len(y):
        raise ValueError("X and y must be non-empty and have the same length")
    dim = len(X[0])
    if dim == 0 or any(len(row) != dim for row in X):
        raise ValueError("all feature rows must have the same non-zero length")
    for row in X:
        for v in row:
            if isinstance(v, bool) or not isinstance(v, (int, float)) \
                    or not math.isfinite(float(v)):
                raise ValueError("features must be finite numbers")
    n = len(y)
    y = [1 if v else 0 for v in y]
    pos = sum(y)
    neg = n - pos
    if pos == 0 or neg == 0:
        raise ValueError("training needs at least one sensitive and one "
                         "not_sensitive label (got %d sensitive, %d not_sensitive)"
                         % (pos, neg))
    mean = [sum(float(row[j]) for row in X) / n for j in range(dim)]
    scale = []
    for j in range(dim):
        var = sum((float(row[j]) - mean[j]) ** 2 for row in X) / n
        scale.append(math.sqrt(var) if var > 1e-18 else 1.0)
    Z = [[(float(row[j]) - mean[j]) / scale[j] for j in range(dim)] + [1.0]
         for row in X]
    weights = [1.0] * n
    if balanced:
        w_pos = n / (2.0 * pos)
        w_neg = n / (2.0 * neg)
        weights = [w_pos if v else w_neg for v in y]
    beta = [0.0] * (dim + 1)
    for _ in range(max_iter):
        grad = [0.0] * (dim + 1)
        hess = [[0.0] * (dim + 1) for _ in range(dim + 1)]
        for i, z in enumerate(Z):
            eta = sum(beta[j] * z[j] for j in range(dim + 1))
            p = min(max(_sigmoid(eta), 1e-9), 1.0 - 1e-9)
            err = weights[i] * (p - y[i])
            w = max(weights[i] * p * (1.0 - p), 1e-12)
            for j in range(dim + 1):
                grad[j] += err * z[j]
                wz = w * z[j]
                for k in range(j, dim + 1):
                    hess[j][k] += wz * z[k]
        for j in range(dim + 1):
            for k in range(j):
                hess[j][k] = hess[k][j]
        for j in range(dim):
            grad[j] += float(l2) * beta[j]
            hess[j][j] += float(l2)
        for j in range(dim + 1):
            hess[j][j] += 1e-9
        step = _solve_linear(hess, grad)
        new_beta = [beta[j] - step[j] for j in range(dim + 1)]
        if max(abs(v) for v in step) < tol:
            beta = new_beta
            break
        beta = new_beta
    return {
        "schema": SCHEMA,
        "version": VERSION,
        "tool": "media-sensitive-learn-review",
        "model_version": MODEL_VERSION,
        "embedding_version": EMBEDDING_VERSION,
        "feature_names": (list(feature_names) if feature_names is not None
                          else (list(FEATURE_NAMES) if dim == len(FEATURE_NAMES)
                                else ["embedding_%d" % j for j in range(dim)])),
        "feature_dim": dim,
        "mean": [round(v, 10) for v in mean],
        "scale": [round(v, 10) for v in scale],
        "coef": [round(v, 10) for v in beta[:dim]],
        "intercept": round(beta[dim], 10),
        "l2": float(l2),
        "balanced": bool(balanced),
        "n": n,
        "positives": pos,
        "negatives": neg,
        "only_reranks": True,
        "never_auto_clear": True,
    }


def train_model(plan, labels, cache_path=None, l2=DEFAULT_L2,
                model_version=MODEL_VERSION, use_cache=True):
    """Prepare cached embeddings and fit the logistic head. Returns (model, meta)."""
    X, y, meta = prepare_training(plan, labels, cache_path=cache_path,
                                  model_version=model_version, use_cache=use_cache)
    dim = len(X[0])
    names = None
    if meta.get("embedding_version") == EMBEDDING_VERSION and dim == len(FEATURE_NAMES):
        names = FEATURE_NAMES
    model = fit_logistic(X, y, l2=l2, feature_names=names)
    model["model_version"] = model_version
    model["embedding_version"] = meta.get("embedding_version", EMBEDDING_VERSION)
    model["cache_hits"] = meta.get("cache_hits", 0)
    model["cache_misses"] = meta.get("cache_misses", 0)
    model["n"] = meta["n"]
    model["positives"] = meta["positives"]
    model["negatives"] = meta["negatives"]
    return model, meta


def save_model(path, model):
    _write_private_json(path, model)


def load_model(path):
    try:
        with open(path, encoding="utf-8") as fh:
            model = json.load(fh)
    except (OSError, ValueError) as exc:
        raise ValueError("cannot read learn-review model: %s" % exc)
    if not isinstance(model, dict) or model.get("schema") != SCHEMA:
        raise ValueError("learn-review model has an unsupported schema")
    dim = model.get("feature_dim")
    if not isinstance(dim, int) or dim <= 0:
        raise ValueError("learn-review model has no valid feature_dim")
    for key in ("mean", "scale", "coef"):
        vals = model.get(key)
        if not isinstance(vals, list) or len(vals) != dim or any(
                isinstance(v, bool) or not isinstance(v, (int, float))
                or not math.isfinite(float(v)) for v in vals):
            raise ValueError("learn-review model field %r is invalid" % key)
    if isinstance(model.get("intercept"), bool) or \
            not isinstance(model.get("intercept"), (int, float)):
        raise ValueError("learn-review model intercept is invalid")
    return model


def predict_proba(model, features):
    """Probability for one embedding under the trained logistic head."""
    if len(features) != model["feature_dim"]:
        raise ValueError("feature length %d != model dimension %d"
                         % (len(features), model["feature_dim"]))
    z = float(model["intercept"])
    for j, value in enumerate(features):
        z += float(model["coef"][j]) * ((float(value) - float(model["mean"][j]))
                                        / float(model["scale"][j]))
    return _sigmoid(z)


def score_unit(model, unit):
    """Model probability for a plan unit, or None when dimensions/version differ."""
    emb, ver = unit_embedding(unit)
    if len(emb) != model["feature_dim"]:
        return None
    if ver != model.get("embedding_version"):
        return None
    return predict_proba(model, emb)


def score_review_item(model, item, unit=None):
    """Model probability for a review_app/review_ui item, or None if unsupported."""
    if unit is not None:
        return score_unit(model, unit)
    if model.get("feature_names") != list(FEATURE_NAMES) or \
            model.get("feature_dim") != len(FEATURE_NAMES):
        return None
    return predict_proba(model, features_from_scores(scores_from_review_item(item)))


# ---- perceptual hashes and near-duplicate grouping -------------------------

_N = 32
_C = [[math.cos(math.pi * k * (2 * n + 1) / (2 * _N)) for n in range(_N)]
      for k in range(8)]


def _resample_gray(px, w, h, nw, nh):
    if w == nw and h == nh:
        return bytes(px)
    out = bytearray(nw * nh)
    for y in range(nh):
        y0, y1 = y * h / float(nh), (y + 1) * h / float(nh)
        yy0, yy1 = int(y0), max(int(y0) + 1, int(math.ceil(y1)))
        for x in range(nw):
            x0, x1 = x * w / float(nw), (x + 1) * w / float(nw)
            xx0, xx1 = int(x0), max(int(x0) + 1, int(math.ceil(x1)))
            s = a = 0.0
            for yy in range(max(0, yy0), min(h, yy1)):
                wy = min(y1, yy + 1) - max(y0, yy)
                row = yy * w
                for xx in range(max(0, xx0), min(w, xx1)):
                    wx = min(x1, xx + 1) - max(x0, xx)
                    s += px[row + xx] * wx * wy
                    a += wx * wy
            out[y * nw + x] = int(round(s / a)) if a else 0
    return bytes(out)


def phash_from_gray(px):
    """64-bit pHash: 32x32 gray -> 8x8 low-frequency DCT-II, median threshold."""
    if len(px) != _N * _N:
        raise ValueError("pHash expects a 32x32 gray buffer")
    rows = [px[y * _N:(y + 1) * _N] for y in range(_N)]
    r1 = [[sum(_C[k][n] * row[n] for n in range(_N)) for k in range(8)]
          for row in rows]
    co = [[sum(_C[k][y] * r1[y][u] for y in range(_N)) for u in range(8)]
          for k in range(8)]
    flat = [v for r in co for v in r]
    srt = sorted(flat)
    med = (srt[31] + srt[32]) / 2.0
    return sum(1 << i for i, v in enumerate(flat) if v > med)


def dhash_from_gray(px):
    """64-bit dHash: 9x8 gray gradient (left > right bits)."""
    if len(px) != 9 * 8:
        raise ValueError("dHash expects a 9x8 gray buffer")
    bits = 0
    i = 0
    for y in range(8):
        row = px[y * 9:(y + 1) * 9]
        for x in range(8):
            if row[x + 1] > row[x]:
                bits |= 1 << i
            i += 1
    return bits


def ham(a, b):
    return bin(int(a) ^ int(b)).count("1")


def _png_gray(data):
    if data[:8] != b"\x89PNG\r\n\x1a\n":
        return None
    pos = 8
    width = height = bit_depth = color_type = interlace = None
    idat = bytearray()
    while pos + 8 <= len(data):
        length = struct.unpack(">I", data[pos:pos + 4])[0]
        ctype = data[pos + 4:pos + 8]
        chunk = data[pos + 8:pos + 8 + length]
        pos += 12 + length
        if ctype == b"IHDR":
            if len(chunk) < 13:
                return None
            width, height, bit_depth, color_type, _comp, _filt, interlace = \
                struct.unpack(">IIBBBBB", chunk[:13])
        elif ctype == b"IDAT":
            idat.extend(chunk)
        elif ctype == b"IEND":
            break
    if not width or not height or bit_depth != 8 or interlace != 0 \
            or color_type not in (0, 2, 4, 6):
        return None
    try:
        raw = zlib.decompress(bytes(idat))
    except zlib.error:
        return None
    bpp = {0: 1, 2: 3, 4: 2, 6: 4}[color_type]
    stride = width * bpp
    if len(raw) < (stride + 1) * height:
        return None
    prev = bytearray(stride)
    out = bytearray(width * height)
    idx = 0
    for y in range(height):
        ft = raw[idx]
        idx += 1
        row = bytearray(raw[idx:idx + stride])
        idx += stride
        if ft == 1:
            for i in range(bpp, stride):
                row[i] = (row[i] + row[i - bpp]) & 255
        elif ft == 2:
            for i in range(stride):
                row[i] = (row[i] + prev[i]) & 255
        elif ft == 3:
            for i in range(stride):
                a = row[i - bpp] if i >= bpp else 0
                row[i] = (row[i] + ((a + prev[i]) >> 1)) & 255
        elif ft == 4:
            for i in range(stride):
                a = row[i - bpp] if i >= bpp else 0
                b = prev[i]
                c = prev[i - bpp] if i >= bpp else 0
                p = a + b - c
                pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
                pr = a if (pa <= pb and pa <= pc) else (b if pb <= pc else c)
                row[i] = (row[i] + pr) & 255
        elif ft != 0:
            return None
        for x in range(width):
            o = x * bpp
            if color_type in (0, 4):
                g = row[o]
            else:
                g = (299 * row[o] + 587 * row[o + 1] + 114 * row[o + 2]) // 1000
            out[y * width + x] = g
        prev = row
    return width, height, bytes(out)


def _pnm_gray(data):
    if not (data.startswith(b"P5") or data.startswith(b"P6")):
        return None
    magic = data[:2]
    tokens = []
    i = 2
    while len(tokens) < 3 and i < len(data):
        while i < len(data) and data[i:i + 1].isspace():
            i += 1
        if data[i:i + 1] == b"#":
            while i < len(data) and data[i:i + 1] not in (b"\n", b"\r"):
                i += 1
            continue
        start = i
        while i < len(data) and not data[i:i + 1].isspace():
            i += 1
        if i == start:
            break
        tokens.append(data[start:i])
    if len(tokens) < 3:
        return None
    try:
        width, height, maxval = (int(t) for t in tokens[:3])
    except ValueError:
        return None
    if width <= 0 or height <= 0 or maxval != 255:
        return None
    while i < len(data) and data[i:i + 1].isspace():
        i += 1
    bpp = 1 if magic == b"P5" else 3
    need = width * height * bpp
    raw = data[i:i + need]
    if len(raw) < need:
        return None
    if bpp == 1:
        return width, height, bytes(raw)
    out = bytearray(width * height)
    for p in range(width * height):
        o = p * 3
        out[p] = (299 * raw[o] + 587 * raw[o + 1] + 114 * raw[o + 2]) // 1000
    return width, height, bytes(out)


def decode_gray32(path):
    """32x32 gray bytes from PNG/PNM (stdlib) or a local ffmpeg frame."""
    try:
        with open(path, "rb") as fh:
            head = fh.read(16)
            if head.startswith(b"\x89PNG\r\n\x1a\n"):
                data = head + fh.read()
                got = _png_gray(data)
            elif head.startswith((b"P5", b"P6")):
                data = head + fh.read()
                got = _pnm_gray(data)
            else:
                got = None
    except OSError:
        return None
    if got is None:
        try:
            proc = subprocess.run(
                ["ffmpeg", "-nostdin", "-hide_banner", "-v", "error",
                 "-threads", "1", "-i", path, "-frames:v", "1",
                 "-vf", "scale=%d:%d:flags=area" % (_N, _N),
                 "-pix_fmt", "gray", "-f", "rawvideo", "-"],
                capture_output=True, timeout=30)
        except (OSError, subprocess.TimeoutExpired):
            return None
        if proc.returncode != 0 or len(proc.stdout) != _N * _N:
            return None
        return proc.stdout
    width, height, gray = got
    return _resample_gray(gray, width, height, _N, _N)


def perceptual_hash(path):
    """{'phash': int, 'dhash': int, 'flat': bool} of a local image/frame, or None."""
    gray = decode_gray32(path)
    if not gray:
        return None
    try:
        mean = sum(gray) / float(len(gray))
        variance = sum((v - mean) ** 2 for v in gray) / float(len(gray))
        return {"phash": phash_from_gray(gray),
                "dhash": dhash_from_gray(_resample_gray(gray, _N, _N, 9, 8)),
                "flat": variance < 4.0}
    except ValueError:
        return None


def sha256_file(path):
    h = hashlib.sha256()
    try:
        with open(path, "rb") as fh:
            while True:
                chunk = fh.read(1024 * 128)
                if not chunk:
                    break
                h.update(chunk)
    except OSError:
        return None
    return h.hexdigest()


def group_near_duplicates(items, threshold=NEAR_DUP_DISTANCE, hash_fn=None):
    """Group exact copies + perceptual near-duplicates (advisory only).

    items: [{'path': ..., optional 'sha256': ...}, ...].  Returns deterministic
    groups [{'key': 'dup-1', 'members': [indices], 'size': n}, ...] with size
    >= 2.  Never reads or writes labels; grouping is ordering/UI only.
    """
    if not isinstance(threshold, int) or isinstance(threshold, bool) \
            or not (0 <= threshold <= 64):
        raise ValueError("near-duplicate threshold must be an integer in 0..64")
    n = len(items)
    parent = list(range(n))

    def find(a):
        while parent[a] != a:
            parent[a] = parent[parent[a]]
            a = parent[a]
        return a

    def union(a, b):
        ra, rb = find(a), find(b)
        if ra != rb:
            if ra < rb:
                parent[rb] = ra
            else:
                parent[ra] = rb

    exact = {}
    for i, item in enumerate(items):
        path = item.get("path") if isinstance(item, dict) else None
        sha = (item.get("sha256") if isinstance(item, dict) else None) or None
        if not sha and path and os.path.isfile(path):
            sha = sha256_file(path)
        if sha:
            if sha in exact:
                union(i, exact[sha])
            else:
                exact[sha] = i
    fps = []
    for item in items:
        path = item.get("path") if isinstance(item, dict) else None
        fp = None
        if hash_fn is not None:
            fp = hash_fn(path)
        elif path and os.path.isfile(path):
            fp = perceptual_hash(path)
        if isinstance(fp, dict):
            if fp.get("flat"):
                fps.append((None, None))
            else:
                fps.append((fp.get("phash"), fp.get("dhash")))
        elif isinstance(fp, int):
            fps.append((int(fp), None))
        else:
            fps.append((None, None))

    def close(a, b):
        pairs = [(x, y) for x, y in ((a[0], b[0]), (a[1], b[1]))
                 if x is not None and y is not None]
        return any(ham(x, y) <= threshold for x, y in pairs)

    buckets = {}
    for i, (ph, dh) in enumerate(fps):
        cand = set()
        for tag, value in (("p", ph), ("d", dh)):
            if value is None:
                continue
            for band in range(16):
                nib = (int(value) >> (4 * band)) & 0xF
                for j in buckets.get((tag, band, nib), ()):
                    cand.add(j)
        for j in cand:
            if close(fps[i], fps[j]):
                union(i, j)
        for tag, value in (("p", ph), ("d", dh)):
            if value is None:
                continue
            for band in range(16):
                nib = (int(value) >> (4 * band)) & 0xF
                buckets.setdefault((tag, band, nib), []).append(i)
    groups = {}
    for i in range(n):
        groups.setdefault(find(i), []).append(i)
    out = []
    for members in groups.values():
        if len(members) < 2:
            continue
        out.append(sorted(members))
    out.sort(key=lambda m: m[0])
    return [{"key": "dup-%d" % (i + 1), "members": members, "size": len(members)}
            for i, members in enumerate(out)]


# ---- CLI -------------------------------------------------------------------

def build_parser():
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter,
        allow_abbrev=False)
    ap.add_argument("--plan", help="scan output plan.json")
    ap.add_argument("--labels", help="local labels.csv (review_app format)")
    ap.add_argument("--cache", help="local learn-review cache file (default: user cache)")
    ap.add_argument("--build-cache", action="store_true",
                    help="store score/embedding entries for plan units")
    ap.add_argument("--train", action="store_true",
                    help="train the logistic head on labels using the cache")
    ap.add_argument("--model-out", help="write the local model JSON here (with --train)")
    ap.add_argument("--l2", type=float, default=DEFAULT_L2,
                    help="L2 regularisation strength (default 1.0)")
    ap.add_argument("--purge-cache", action="store_true",
                    help="delete the local cache (scores/embeddings)")
    ap.add_argument("--delete-embeddings", action="store_true",
                    help="alias for --purge-cache")
    ap.add_argument("--json", action="store_true", help="machine-readable stdout")
    return ap


def main(argv=None):
    ml.fix_stdio()
    ap = build_parser()
    a = ap.parse_args(argv)
    cache_path = a.cache or default_cache_path()
    if a.purge_cache or a.delete_embeddings:
        try:
            removed, entries = purge_cache(cache_path)
        except ValueError as exc:
            print("learn_review: error: %s" % exc, file=sys.stderr)
            return 1
        out = {"action": "purge-cache", "removed": removed, "entries_removed": entries}
        if a.json:
            print(json.dumps(out, sort_keys=True))
        elif removed:
            print("learn_review: local cache purged (%d entr%s removed)"
                  % (entries, "y" if entries == 1 else "ies"))
        else:
            print("learn_review: no local cache to purge")
        return 0
    if a.build_cache:
        if not a.plan:
            ap.error("--plan is required with --build-cache")
        try:
            plan = load_plan(a.plan)
            stats = build_cache_from_plan(plan, cache_path)
        except ValueError as exc:
            print("learn_review: error: %s" % exc, file=sys.stderr)
            return 1
        if a.json:
            print(json.dumps(stats, sort_keys=True))
        else:
            print("learn_review: local cache built: %d entr%s (%d added, %d updated, "
                  "%d unchanged, %d skipped)"
                  % (stats["entries"], "y" if stats["entries"] == 1 else "ies",
                     stats["added"], stats["updated"], stats["unchanged"], stats["skipped"]))
        return 0
    if a.train:
        if not a.plan or not a.labels or not a.model_out:
            ap.error("--plan, --labels and --model-out are required with --train")
        try:
            plan = load_plan(a.plan)
            labels = load_labels(a.labels)
            model, meta = train_model(plan, labels, cache_path=cache_path, l2=a.l2)
            save_model(a.model_out, model)
        except ValueError as exc:
            print("learn_review: error: %s" % exc, file=sys.stderr)
            return 1
        out = {"action": "train", "n": meta["n"], "positives": meta["positives"],
               "negatives": meta["negatives"], "l2": float(a.l2),
               "cache_hits": meta["cache_hits"], "cache_misses": meta["cache_misses"],
               "cache_entries": meta["cache_entries"],
               "only_reranks": True, "never_auto_clear": True}
        if a.json:
            print(json.dumps(out, sort_keys=True))
        else:
            print("learn_review: trained logistic head on %d label(s) "
                  "(%d sensitive, %d not_sensitive), L2=%g; cache %d hit(s)/%d miss(es); "
                  "model saved locally (re-rank only, never auto-clear)"
                  % (meta["n"], meta["positives"], meta["negatives"], float(a.l2),
                     meta["cache_hits"], meta["cache_misses"]))
        return 0
    ap.error("choose --build-cache, --train or --purge-cache/--delete-embeddings")
    return 2


if __name__ == "__main__":
    sys.exit(main())
