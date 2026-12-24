#!/usr/bin/env python3
"""Opt-in read-only social-stamp model bakeoff (#630).

Usage:
  python3 -I scripts/social_bakeoff.py --list
  python3 -I scripts/social_bakeoff.py --plan SOCIAL_PLAN --models NAME[,NAME] \
      [--out DIR] [--no-resume] [--quorum 0.75] [--json]

Runs candidate extra opinions ONLY on uncertain rows (`likely` / experimental /
name-only) from an existing `social_plan.json`; `confirmed` rows are never
scored or demoted.  It reads the source video read-only (same 5 frame times,
360 px width, min(R,G,B) plane and catalog corner regions as `social_stamp`),
writes its resumable per-model journal and an aggregate report only into
`--out` (which must be outside every scanned root), and never edits the plan,
the library or any tier.  Buckets are advisory.

Quorum (owner rule): with several extra models a bucket needs
`ceil(0.75 * N)` votes (N = models that scored the item); with fewer models a
single vote is reported as `single` and never claims a quorum.

The registry is `social_bakeoff_models.json`: candidate licences, pinned
commit URLs + SHA-256 + size and preprocess notes.  Weight files are never in
the repo and never downloaded by this harness or CI.  Models that are not
`ready` (planned, needs ONNX export, AGPL isolated-only, unlicensed) are
refused before anything is created.  Tesseract is the only locally runnable
baseline; tests use mock scorers.  Label-dependent quality columns are pending
owner labels and are never fabricated here.

Outputs in OUT: `social_bakeoff.json` (aggregate counts only, no paths),
`social_bakeoff.txt` (counts only) and `bakeoff-<model>.jsonl` (resume journal,
hashed item keys only).  Exit codes: 0 ok, 1 refused/failed, 2 usage error.
"""
import argparse
import datetime as dt
import hashlib
import json
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import medialib as ml  # noqa: E402
import social_stamp as stamp  # noqa: E402

VERSION = "2.0.13"
DEFAULT_REGISTRY = os.path.join(HERE, "social_bakeoff_models.json")
DEFAULT_CATALOG = os.path.normpath(
    os.path.join(HERE, os.pardir, "references", "social_stamps.json"))
QUORUM_RATIO = 0.75
CORNERS = ("top-left", "top-right", "bottom-left", "bottom-right")
SEARCH_WIDTH = 360
MAX_FRAMES = 5
OCR_UPSCALE = 3
OCR_BRIGHT = 200
OCR_MARGIN = 8
OCR_PSMS = ("11", "6")
_ALLOWED_STATUS = {
    "ready", "planned", "requires-export", "isolated-evaluation-only",
    "no-onnx", "rejected-license",
}
_CATALOG_CACHE = None


class ModelUnavailable(RuntimeError):
    """A registry candidate cannot run here (missing weights/tool/refused)."""


def _load_catalog(path=None):
    global _CATALOG_CACHE
    if path is not None:
        return stamp.load_catalog(path)
    if _CATALOG_CACHE is None:
        _CATALOG_CACHE = stamp.load_catalog(DEFAULT_CATALOG)
    return _CATALOG_CACHE


def _is_pinned_url(url):
    return isinstance(url, str) and "/resolve/" in url and "/resolve/main/" not in url


def load_registry(path=DEFAULT_REGISTRY):
    """Load and validate the candidate registry -> list of entries."""
    with open(path, encoding="utf-8") as fh:
        data = json.load(fh)
    models = data.get("models")
    if not isinstance(models, list) or not models:
        raise ValueError("registry has no models list")
    seen = set()
    for m in models:
        if not isinstance(m, dict):
            raise ValueError("registry entry is not an object")
        name = m.get("name")
        if not isinstance(name, str) or not name or name in seen:
            raise ValueError("registry entry has a missing/duplicate name: %r" % (name,))
        seen.add(name)
        status = m.get("status")
        if status not in _ALLOWED_STATUS:
            raise ValueError("%s: unknown status %r" % (name, status))
        if m.get("default") is not False:
            raise ValueError("%s: candidates must declare default: false" % name)
        if not m.get("licence"):
            raise ValueError("%s: missing licence" % name)
        if not isinstance(m.get("preprocess"), dict) or not m["preprocess"]:
            raise ValueError("%s: missing preprocess" % name)
        urls = m.get("urls") or []
        if urls:
            if not isinstance(m.get("sha256"), str) or len(m["sha256"]) != 64 \
                    or any(c not in "0123456789abcdef" for c in m["sha256"]):
                raise ValueError("%s: pinned URL without a 64-hex SHA-256" % name)
            if isinstance(m.get("size"), bool) or not isinstance(m.get("size"), int) \
                    or m["size"] <= 0:
                raise ValueError("%s: pinned URL without a positive size" % name)
            if not all(_is_pinned_url(u) for u in urls):
                raise ValueError("%s: URLs must pin a commit (/resolve/<sha>/, not main)" % name)
        if status == "ready":
            if m.get("local") is not True and not urls:
                raise ValueError("%s: ready model needs a pinned URL or local: true" % name)
            if not m.get("backend"):
                raise ValueError("%s: ready model needs a backend" % name)
    return models


def registry_entry(name, path=DEFAULT_REGISTRY):
    for m in load_registry(path):
        if m.get("name") == name:
            return m
    return None


def quorum_needed(n, ratio=QUORUM_RATIO):
    """ceil(ratio * n) votes needed; 0 when nothing was scored."""
    if isinstance(n, bool) or not isinstance(n, int) or n < 0:
        raise ValueError("n must be an int >= 0")
    if isinstance(ratio, bool) or not isinstance(ratio, (int, float)) \
            or not (0.0 < float(ratio) <= 1.0):
        raise ValueError("quorum ratio must be in (0, 1]")
    if n == 0:
        return 0
    return int(math.ceil(float(ratio) * n))


def bucket_for(votes, n_models=None, ratio=QUORUM_RATIO):
    """Advisory bucket for one item from the extra models' votes.

    votes may be a list of "stamp"/"clean" or a {model: vote} mapping.
    With >= 2 valid votes a bucket needs ceil(ratio*N) agreement; a single
    vote is `single` and never claims a quorum.
    """
    if isinstance(votes, dict):
        vals = [v for v in votes.values() if v in ("stamp", "clean")]
    else:
        vals = [v for v in (votes or []) if v in ("stamp", "clean")]
    n = len(vals)
    stamp_n = sum(1 for v in vals if v == "stamp")
    clean_n = sum(1 for v in vals if v == "clean")
    needed = quorum_needed(n, ratio) if n >= 2 else (1 if n == 1 else 0)
    if n == 0:
        bucket, met = "unscored", False
    elif n == 1:
        bucket, met = "single", False
    elif stamp_n >= needed:
        bucket, met = "likely_stamp", True
    elif clean_n >= needed:
        bucket, met = "likely_clean", True
    else:
        bucket, met = "split", False
    return {
        "bucket": bucket, "voters": n, "stamp": stamp_n, "clean": clean_n,
        "needed": needed, "quorum_met": met,
    }


def load_plan(plan_arg):
    """Accept a social_plan.json path or the plan directory -> (doc, dir, path)."""
    path = os.path.abspath(plan_arg)
    if os.path.isdir(path):
        path = os.path.join(path, "social_plan.json")
    if not os.path.isfile(path):
        raise ValueError("social_plan.json not found: %s" % plan_arg)
    try:
        with open(path, encoding="utf-8") as fh:
            doc = json.load(fh)
    except (OSError, ValueError) as exc:
        raise ValueError("cannot read plan: %s" % exc)
    if not isinstance(doc, dict) or not isinstance(doc.get("files"), list):
        raise ValueError("not a social_plan.json (missing files list)")
    return doc, os.path.dirname(path), path


def uncertain_items(plan, catalog=None):
    """Plan rows that may be scored: never `confirmed` (likely/experimental)."""
    out = []
    for f in plan.get("files") or []:
        if not isinstance(f, dict) or not f.get("path"):
            continue
        if f.get("tier") == "confirmed":
            continue
        if f.get("tier") not in ("likely", "experimental"):
            continue
        out.append(f)
    return out


def confirmed_count(plan):
    return sum(1 for f in (plan.get("files") or [])
               if isinstance(f, dict) and f.get("tier") == "confirmed")


def item_key(item):
    """Stable hashed key for the journal (no path stored in reports)."""
    blob = ("%s|%s" % (os.path.abspath(str(item.get("path", ""))),
                       str(item.get("sha256", "")))).encode("utf-8", "replace")
    return hashlib.sha256(blob).hexdigest()


def _inside(path, root):
    p = os.path.normcase(os.path.abspath(path))
    r = os.path.normcase(os.path.abspath(root))
    return p == r or p.startswith(r + os.sep)


def extract_min_frame(src, t, width=SEARCH_WIDTH, timeout=120):
    """Decode one frame at time t as min(R,G,B) gray -> (w, h, bytes) or None."""
    vf = ("scale=%d:-2:flags=area,format=gbrp,"
          "geq=r='min(r(X,Y),min(g(X,Y),b(X,Y)))':"
          "g='min(r(X,Y),min(g(X,Y),b(X,Y)))':"
          "b='min(r(X,Y),min(g(X,Y),b(X,Y)))',extractplanes=g"
          % int(width))
    cmd = ["ffmpeg", "-nostdin", "-hide_banner", "-v", "error",
           "-ss", "%.3f" % max(0.0, float(t)), "-i", src, "-frames:v", "1",
           "-vf", vf, "-f", "image2pipe", "-vcodec", "pgm", "-"]
    try:
        p = subprocess.run(cmd, capture_output=True, timeout=timeout,
                           stdin=subprocess.DEVNULL)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if p.returncode != 0 or not p.stdout:
        return None
    try:
        w, h, px = stamp._parse_pgm(p.stdout)
    except ValueError:
        return None
    if len(px) < w * h:
        return None
    return w, h, px[:w * h]


def corner_crops_from_frame(px, w, h, corners=None, upscale=OCR_UPSCALE,
                            bright=OCR_BRIGHT, margin=OCR_MARGIN):
    """Crop catalog corners, binarise bright text and upscale -> PGM dicts."""
    out = []
    for corner in (corners or CORNERS):
        frac = stamp.REGIONS.get(corner)
        if not frac:
            continue
        x0, y0, rw, rh = stamp._region_box(frac, w, h)
        x0 = max(0, min(w - 1, x0))
        y0 = max(0, min(h - 1, y0))
        cw = max(1, min(rw, w - x0))
        ch = max(1, min(rh, h - y0))
        scale = max(1, int(upscale))
        nw = cw * scale + 2 * margin
        nh = ch * scale + 2 * margin
        buf = bytearray(b"\xff" * (nw * nh))
        for yy in range(ch):
            row = (y0 + yy) * w + x0
            for xx in range(cw):
                if px[row + xx] >= bright:
                    dy0 = margin + yy * scale
                    dx0 = margin + xx * scale
                    for sy in range(scale):
                        base = (dy0 + sy) * nw + dx0
                        for sx in range(scale):
                            buf[base + sx] = 0
        pgm = b"P5\n%d %d\n255\n" % (nw, nh) + bytes(buf)
        out.append({"corner": corner, "w": nw, "h": nh, "pgm": pgm})
    return out


def extract_corner_crops(item, corners=None, width=SEARCH_WIDTH,
                         max_frames=MAX_FRAMES, timeout=120):
    """Read-only corner crops for one uncertain item (same times as wordmark)."""
    src = item.get("path")
    if not src or not os.path.isfile(src):
        return []
    times = stamp.wordmark_times(item.get("duration"))[:int(max_frames)]
    out = []
    for t in times:
        frame = extract_min_frame(src, t, width=width, timeout=timeout)
        if not frame:
            continue
        w, h, px = frame
        for crop in corner_crops_from_frame(px, w, h, corners=corners):
            crop = dict(crop)
            crop["t"] = t
            out.append(crop)
    return out


def ocr_pgm_bytes(pgm, psms=None, timeout=60):
    """Run local tesseract on PGM bytes, trying sparse/block modes; text or ''."""
    if os.environ.get("MEDIA_DEDUP_NO_TESSERACT") or not shutil.which("tesseract"):
        return ""
    try:
        with tempfile.NamedTemporaryFile(suffix=".pgm", delete=False) as fh:
            fh.write(pgm)
            path = fh.name
    except OSError:
        return ""
    texts = []
    try:
        for psm in (psms or OCR_PSMS):
            try:
                p = subprocess.run(["tesseract", path, "stdout", "--psm", str(psm)],
                                   capture_output=True, text=True, errors="replace",
                                   timeout=timeout, stdin=subprocess.DEVNULL)
            except (OSError, subprocess.TimeoutExpired):
                continue
            if p.returncode == 0 and (p.stdout or "").strip():
                texts.append(p.stdout.strip())
    finally:
        try:
            os.unlink(path)
        except OSError:
            pass
    return "\n".join(texts)


def score_tesseract(entry, item, catalog, crop_fn=None, crops=None):
    """OCR-vote one item: literal catalog platform in corner text -> stamp."""
    if crops is None:
        crops = crop_fn(item) if crop_fn is not None else extract_corner_crops(item)
    psms = ((entry or {}).get("preprocess") or {}).get("psm") or OCR_PSMS
    chars = 0
    for crop in crops or []:
        pgm = crop.get("pgm") if isinstance(crop, dict) else None
        if not pgm:
            continue
        text = ocr_pgm_bytes(pgm, psms=psms)
        if not text:
            continue
        chars += len(text)
        plat = stamp.ocr_match(text, catalog)
        if plat and plat != "unknown":
            return {"vote": "stamp", "platform": plat, "score": 1.0,
                    "ocr_chars": len(text)}
    return {"vote": "clean", "platform": None, "score": 0.0, "ocr_chars": chars}


def make_scorer(entry, catalog):
    """Return a scorer callable for a ready registry entry."""
    backend = entry.get("backend")
    if backend == "tesseract":
        if os.environ.get("MEDIA_DEDUP_NO_TESSERACT") or not shutil.which("tesseract"):
            raise ModelUnavailable(
                "model %r needs the local tesseract binary (MEDIA_DEDUP_NO_TESSERACT or "
                "missing); no weights are downloaded by this harness" % entry.get("name"))
        pre = entry.get("preprocess") or {}
        return lambda item: score_tesseract(
            entry, item, catalog,
            crop_fn=lambda it: extract_corner_crops(
                it, corners=pre.get("corners"), width=pre.get("width", SEARCH_WIDTH),
                max_frames=pre.get("max_frames", MAX_FRAMES)))
    raise ModelUnavailable(
        "model %r backend %r is not implemented in this harness (%s)"
        % (entry.get("name"), backend, entry.get("disclosure", "")))


def _safe_name(name):
    return re.sub(r"[^A-Za-z0-9_.-]", "_", str(name))


def _read_journal(path):
    """Load valid records from a JSONL journal; tolerate a truncated last line."""
    done = {}
    if not os.path.isfile(path):
        return done
    try:
        with open(path, encoding="utf-8") as fh:
            lines = fh.readlines()
    except OSError:
        return done
    for idx, line in enumerate(lines):
        line = line.strip()
        if not line:
            continue
        try:
            rec = json.loads(line)
        except ValueError:
            # Only a trailing partial line (interrupted append) is expected;
            # anything else is ignored record-by-record too (safe resume).
            if idx == len(lines) - 1:
                continue
            continue
        if not isinstance(rec, dict) or not rec.get("key"):
            continue
        if rec.get("vote") in ("stamp", "clean"):
            done[rec["key"]] = rec
    return done


def _summarize_ms(values):
    vals = sorted(float(v) for v in values if isinstance(v, (int, float)))
    if not vals:
        return {"n": 0, "median": None, "mean": None, "min": None, "max": None}
    n = len(vals)
    mid = n // 2
    med = vals[mid] if n % 2 else (vals[mid - 1] + vals[mid]) / 2.0
    return {"n": n, "median": round(med, 3),
            "mean": round(sum(vals) / n, 3),
            "min": round(vals[0], 3), "max": round(vals[-1], 3)}


def run_bakeoff(plan_arg, model_names, out_dir, registry_path=DEFAULT_REGISTRY,
                scorer_factory=None, resume=True, quorum_ratio=QUORUM_RATIO,
                catalog_path=None):
    """Run extra models on uncertain rows and write aggregate reports.

    Returns the aggregate report dict.  Raises ValueError/ModelUnavailable
    before creating OUT when paths, models or registry entries are invalid.
    """
    if isinstance(model_names, str):
        model_names = [m.strip() for m in model_names.split(",") if m.strip()]
    model_names = [str(m).strip() for m in (model_names or []) if str(m).strip()]
    if not model_names:
        raise ValueError("at least one --models NAME is required")
    if len(set(model_names)) != len(model_names):
        raise ValueError("duplicate model name in --models")
    if isinstance(quorum_ratio, bool) or not isinstance(quorum_ratio, (int, float)) \
            or not (0.0 < float(quorum_ratio) <= 1.0):
        raise ValueError("--quorum must be in (0, 1]")
    plan, plan_dir, plan_path = load_plan(plan_arg)
    catalog = _load_catalog(catalog_path)
    items = uncertain_items(plan, catalog)
    skipped_confirmed = confirmed_count(plan)

    out = os.path.abspath(out_dir)
    for root in plan.get("roots") or []:
        if _inside(out, root):
            raise ValueError("--out is inside a scanned root (never write in the library)")
    if ml.is_in_photos_library(out):
        raise ValueError("--out is inside a Photos library (refused)")

    entries = []
    for name in model_names:
        try:
            entry = registry_entry(name, registry_path)
        except (OSError, ValueError) as exc:
            raise ValueError("cannot read registry: %s" % exc)
        if entry is None:
            raise ValueError("unknown model %r (use --list)" % name)
        if entry.get("status") != "ready":
            raise ModelUnavailable(
                "model %r is not runnable (status %r): %s"
                % (name, entry.get("status"), entry.get("disclosure", "")))
        entries.append(entry)

    scorers = []
    for entry in entries:
        try:
            scorer = scorer_factory(entry) if scorer_factory is not None \
                else make_scorer(entry, catalog)
        except ModelUnavailable:
            raise
        except Exception as exc:  # noqa: BLE001
            raise ModelUnavailable("model %r failed to load: %s" % (entry["name"], exc))
        if not callable(scorer):
            raise ModelUnavailable("model %r scorer is not callable" % entry["name"])
        scorers.append((entry, scorer))

    os.makedirs(out, exist_ok=True)
    votes = {name: {} for name in model_names}
    model_reports = []
    total_resumed = 0
    for entry, scorer in scorers:
        name = entry["name"]
        jpath = os.path.join(out, "bakeoff-%s.jsonl" % _safe_name(name))
        done = _read_journal(jpath) if resume else {}
        if not resume:
            with open(jpath, "w", encoding="utf-8") as fh:
                fh.write("")
        model_scored = model_resumed = errors = 0
        stamp_n = clean_n = 0
        lat = []
        for item in items:
            key = item_key(item)
            rec = done.get(key) if resume else None
            if rec and rec.get("vote") in ("stamp", "clean"):
                votes[name][key] = rec
                model_resumed += 1
                if rec["vote"] == "stamp":
                    stamp_n += 1
                else:
                    clean_n += 1
                if isinstance(rec.get("ms"), (int, float)):
                    lat.append(rec["ms"])
                continue
            t0 = time.perf_counter()
            try:
                res = scorer(item)
                if not isinstance(res, dict):
                    raise ValueError("scorer returned %r" % type(res).__name__)
                vote = res.get("vote")
                if vote not in ("stamp", "clean"):
                    raise ValueError("invalid vote %r" % (vote,))
                rec = {
                    "key": key, "model": name, "vote": vote,
                    "platform": res.get("platform"),
                    "score": res.get("score"),
                    "ms": round((time.perf_counter() - t0) * 1000.0, 3),
                }
            except Exception as exc:  # noqa: BLE001
                errors += 1
                rec = {
                    "key": key, "model": name, "vote": "error",
                    "platform": None, "score": 0.0,
                    "ms": round((time.perf_counter() - t0) * 1000.0, 3),
                    "error": type(exc).__name__,
                }
            try:
                with open(jpath, "a", encoding="utf-8") as fh:
                    fh.write(json.dumps(rec, sort_keys=True) + "\n")
                    fh.flush()
                    os.fsync(fh.fileno())
            except OSError as exc:
                raise ModelUnavailable("cannot write journal: %s" % exc)
            if rec["vote"] == "error":
                continue
            done[key] = rec
            votes[name][key] = rec
            model_scored += 1
            if rec["vote"] == "stamp":
                stamp_n += 1
            else:
                clean_n += 1
            if isinstance(rec.get("ms"), (int, float)):
                lat.append(rec["ms"])
        total_resumed += model_resumed
        model_reports.append({
            "name": name,
            "licence": entry.get("licence"),
            "backend": entry.get("backend"),
            "local": bool(entry.get("local")),
            "scored": model_scored + model_resumed,
            "newly_scored": model_scored,
            "resumed": model_resumed,
            "errors": errors,
            "vote_stamp": stamp_n,
            "vote_clean": clean_n,
            "latency_ms": _summarize_ms(lat),
        })

    buckets = {"likely_stamp": 0, "likely_clean": 0, "split": 0,
               "single": 0, "unscored": 0}
    for item in items:
        key = item_key(item)
        vlist = []
        for name in model_names:
            rec = votes[name].get(key)
            if rec and rec.get("vote") in ("stamp", "clean"):
                vlist.append(rec["vote"])
        b = bucket_for(vlist, len(model_names), quorum_ratio)
        buckets[b["bucket"]] += 1
    report = {
        "tool": "media-dedup-social-bakeoff",
        "version": VERSION,
        "created": dt.datetime.now().isoformat(timespec="seconds"),
        "plan_version": plan.get("version"),
        "catalog_version": plan.get("catalog_version"),
        "models": model_reports,
        "quorum_ratio": float(quorum_ratio),
        "quorum_rule": "ceil(quorum_ratio * N) votes with N>=2; a single model reports 'single' and never claims a quorum",
        "uncertain_input": len(items),
        "confirmed_skipped": skipped_confirmed,
        "confirmed_demoted": 0,
        "resumed": total_resumed,
        "buckets": buckets,
        "advisory": "buckets are advisory: no tier change, no move, no file written in the library",
        "label_metrics": "pending owner labels (not measured)",
    }
    with open(os.path.join(out, "social_bakeoff.json"), "w", encoding="utf-8") as fh:
        json.dump(report, fh, indent=1, sort_keys=True)
        fh.write("\n")
    lines = [
        "media-dedup social bakeoff %s" % dt.date.today().isoformat(),
        "",
        "uncertain rows scored : %d" % report["uncertain_input"],
        "confirmed skipped     : %d (never scored or demoted)" % report["confirmed_skipped"],
        "buckets               : likely_stamp=%d likely_clean=%d split=%d single=%d unscored=%d"
        % (buckets["likely_stamp"], buckets["likely_clean"], buckets["split"],
           buckets["single"], buckets["unscored"]),
        "quorum rule           : %s" % report["quorum_rule"],
        "label metrics         : %s" % report["label_metrics"],
    ]
    for m in model_reports:
        lines.append("model %-28s scored=%d resumed=%d errors=%d stamp=%d clean=%d median_ms=%s"
                     % (m["name"], m["scored"], m["resumed"], m["errors"],
                        m["vote_stamp"], m["vote_clean"],
                        m["latency_ms"]["median"]))
    lines += ["", "Advisory only: no tier changed, no file moved, nothing written in the scanned folders."]
    with open(os.path.join(out, "social_bakeoff.txt"), "w", encoding="utf-8") as fh:
        fh.write("\n".join(lines) + "\n")
    return report


def build_parser():
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter,
        allow_abbrev=False)
    ap.add_argument("--list", action="store_true", help="list registry candidates")
    ap.add_argument("--plan", help="existing SOCIAL_PLAN dir or social_plan.json")
    ap.add_argument("--out", help="output dir outside the scanned roots (default: PLAN/social_bakeoff)")
    ap.add_argument("--models", action="append", default=[],
                    help="registry model name(s), comma-separated or repeated (opt-in)")
    ap.add_argument("--registry", default=DEFAULT_REGISTRY)
    ap.add_argument("--quorum", type=float, default=QUORUM_RATIO,
                    help="quorum ratio for multi-model buckets (default 0.75)")
    ap.add_argument("--no-resume", action="store_true",
                    help="ignore an existing journal and rescore every item")
    ap.add_argument("--json", action="store_true", help="print the report as JSON")
    return ap


def _print_list(registry_path):
    try:
        models = load_registry(registry_path)
    except (OSError, ValueError) as exc:
        sys.exit("cannot read registry: %s" % exc)
    for m in models:
        size = m.get("size")
        size_s = "%d B" % size if isinstance(size, int) else "-"
        print("%-34s %-24s %-12s %-14s %s" % (
            m.get("name"), m.get("status", ""), m.get("backend") or "-",
            size_s, (m.get("licence") or "").split(" (")[0]))
        if m.get("sha256"):
            print("  sha256 %s  %s" % (m["sha256"], (m.get("urls") or [""])[0]))
    return 0


def main(argv=None):
    ml.fix_stdio()
    ap = build_parser()
    a = ap.parse_args(argv)
    if a.list:
        return _print_list(a.registry)
    if not a.plan:
        ap.error("--plan is required (or use --list)")
    names = []
    for chunk in a.models or []:
        names += [x.strip() for x in chunk.split(",") if x.strip()]
    if not names:
        ap.error("at least one --models NAME is required (opt-in; no default model runs)")
    if a.quorum <= 0 or a.quorum > 1:
        ap.error("--quorum must be in (0, 1]")
    out = a.out
    if not out:
        try:
            _doc, plan_dir, _path = load_plan(a.plan)
        except ValueError as exc:
            sys.exit(str(exc))
        out = os.path.join(plan_dir, "social_bakeoff")
    try:
        report = run_bakeoff(a.plan, names, out, registry_path=a.registry,
                             scorer_factory=None, resume=not a.no_resume,
                             quorum_ratio=a.quorum)
    except ValueError as exc:
        sys.exit(str(exc))
    except ModelUnavailable as exc:
        sys.exit(str(exc))
    if a.json:
        print(json.dumps(report, indent=1, sort_keys=True))
    else:
        with open(os.path.join(os.path.abspath(out), "social_bakeoff.txt"),
                  encoding="utf-8") as fh:
            print(fh.read().rstrip())
        print("report: %s/social_bakeoff.json" % os.path.abspath(out))
    return 0


if __name__ == "__main__":
    sys.exit(main())
