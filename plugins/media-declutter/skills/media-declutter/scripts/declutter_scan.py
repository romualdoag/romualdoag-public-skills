#!/usr/bin/env python3
"""Read-only low-value content scan using metadata signals (DECLUTTER-SCAN-CORE #635).

Usage:
  python3 -I declutter_scan.py ROOT [ROOT ...] --out PLAN_DIR
      [--min-age MIN] [--cache FILE] [--organize-journal FILE ...]
      [--include-takeout-trash]

What it does (see ../../SPEC.md):
- walks the roots with the shared library guards (symlinks/junctions never
  followed, *.photoslibrary skipped, Takeout trash skipped by default);
- checks cloud placeholders with ml.is_placeholder BEFORE any read (P1) and
  holds back whole capture units that are placeholders, fresh or unreadable;
- groups whole capture units with ml.build_units (shared grouping rules, P2);
- never analyses or lists Live Photo units (fail-closed: ContentIdentifier /
  MediaGroupUUID, same-stem still+video pair, or probable motion part);
- never analyses pixels in v1 (metadata only) and never uses ffmpeg;
- reads media metadata with ml.exiftool_json_cached(..., extra=ml.EXIF_TAGS +
  ["-UserComment", "-ExposureTime", "-FNumber"]) without changing the shared
  tag list;
- reads Takeout sidecar title/origin next to ml.read_takeout_time and
  ml.read_takeout_title;
- recovers original names/dates from media-organize journals when given
  (--organize-journal journal.jsonl|mapping.csv, repeatable or a plan dir);
- writes plan.json (candidates + counts), review.csv (no label column, nothing
  preselected), report.html and summary.txt (counts only, no paths/names).

Classification (uncalibrated thresholds, see SPEC.md):
- keep vetoes: camera make/model, exposure (ExposureTime/FNumber), GPS,
  favorites (Takeout favorited or XMP Rating >= 4); people tag is NOT a veto;
- screenshot marker: UserComment containing "Screenshot" (EXIF or XMP);
- screen recordings: shared media-names tokens (ml.screen_recording_name_token);
- forbidden lone signals (missing EXIF/make/date, WhatsApp origin, short
  duration, low resolution) never classify a row by themselves;
- useful screenshot name hints downgrade a marked screenshot to `review`.

Exit codes: 0 ok, 1 refused/error, 2 usage error.
Outputs stay private except summary.txt/report.html, which carry counts only.
"""
import argparse
import csv
import datetime as dt
import hashlib
import json
import os
import re
import stat
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import medialib as ml  # noqa: E402

VERSION = "2.0.8"
PLAN_SCHEMA = 1
OUT_FILES = ("plan.json", "review.csv", "report.html", "summary.txt")
REVIEW_HEADER = ["path", "class", "subclass", "reasons", "origin",
                 "capture_date", "size_bytes"]
# Private local inventory for DECLUTTER-EVAL (#636): every analysed unit,
# including keep rows.  Written only on explicit --eval-inventory, never by
# default and never shared (it carries local paths).
INVENTORY_HEADER = ["path", "class", "subclass", "reasons", "origin",
                    "capture_date", "size_bytes", "kind"]
EXIF_EXTRA = ["-UserComment", "-ExposureTime", "-FNumber"]
EXIF_EXTRA_TAGS = list(ml.EXIF_TAGS) + EXIF_EXTRA

SKIP_DIRS = {
    ".git", "@eaDir", ".Trash", ".Trashes", ".Spotlight-V100", ".fseventsd",
    "_revisar", "_duplicados", "_sensivel", "_social_stamp", "_declutter",
    "media-repair-backup",
}
USEFUL_SCREENSHOT_TOKENS = (
    "comprovante", "recibo", "receipt", "invoice", "fatura", "extrato",
    "statement", "boleto", "ingresso", "ingressos", "ticket", "reserva",
    "booking", "reservation", "boarding", "bilhete", "pagamento", "payment",
    "pix", "transferencia", "transferência", "videochamada", "video call",
    "video-call", "videochamada", "meet", "zoom",
)
WA_TITLE_RE = re.compile(r"(?i)(?:^|[-_ ])wa\d{4}(?!\d)")
MAX_SIDECAR_JSON = 1 << 20


def _ext(p):
    return os.path.splitext(p)[1].lower().lstrip(".")


def _is_media(p):
    return _ext(p) in ml.MEDIA_EXT


def _is_sidecar(p):
    return _ext(p) in ml.SIDECAR_EXT


def _key(p):
    """Stable match key for paths (NFC + casefolded normcase)."""
    try:
        return ml.norm_path_key(p)
    except Exception:  # pragma: no cover - defensive fallback
        return os.path.normcase(os.path.normpath(ml.nfc(os.path.abspath(p))))


def _json_safe(path):
    return os.path.abspath(path)


def parse_args(argv=None):
    ap = argparse.ArgumentParser(
        description="Read-only media-declutter scan (metadata only, no pixels).",
        allow_abbrev=False)
    ap.add_argument("roots", nargs="+", help="library folder(s) to scan")
    ap.add_argument("--out", required=True,
                    help="plan output folder (must be outside every scanned root)")
    ap.add_argument("--min-age", type=float, default=10.0,
                    help="skip members newer than MIN minutes (default 10)")
    ap.add_argument("--cache",
                    default=ml.default_cache_path(),
                    help="shared content cache file (default: user cache dir; "
                         "\"\" disables it)")
    ap.add_argument("--organize-journal", action="append", default=[],
                    help="media-organize journal.jsonl or mapping.csv (or its "
                         "plan folder), repeatable; recovers original names/dates")
    ap.add_argument("--include-takeout-trash", action="store_true",
                    help="also scan Google Takeout trash folders")
    ap.add_argument("--eval-inventory",
                    help="PRIVATE local CSV of every analysed unit (including "
                         "keep) for DECLUTTER-EVAL sampling; never share it; "
                         "must be outside every scanned root (default: off)")
    ap.add_argument("--force-inventory", action="store_true",
                    help="with --eval-inventory: allow replacing an existing file")
    return ap.parse_args(argv)


def _walk(roots, out_dir, include_takeout_trash=False, skip_counts=None):
    """Yield (root, path); link/placeholder checks happen before any read (P1).

    Links are never followed: ml.walk_dirs prunes linked folders and this
    function rejects every file whose lstat is a link or non-regular file;
    *.photoslibrary is skipped; Takeout trash is skipped by default.
    """
    out_abs = os.path.abspath(out_dir)
    if skip_counts is None:
        skip_counts = {}
    for root in roots:
        root = os.path.abspath(root)
        if ml.is_in_photos_library(root):
            continue
        kind = ml.link_kind_at(root)
        if kind:
            continue

        def skip_dir(sub, full):
            if sub.lower().endswith(".photoslibrary"):
                return True
            if os.path.abspath(full) == out_abs or ml.path_inside(out_abs, full):
                return True
            if ml.is_takeout_trash_dir(full, root) and not include_takeout_trash:
                return True
            return sub in SKIP_DIRS or sub.startswith(".")

        for dirpath, _dirs, files in ml.walk_dirs(root, skip_dir=skip_dir):
            for name in sorted(files):
                if name.startswith("."):
                    continue
                p = os.path.join(dirpath, name)
                if not (_is_media(p) or _is_sidecar(p)):
                    continue
                try:
                    st = os.lstat(p)
                except OSError:
                    skip_counts["non_regular"] = skip_counts.get("non_regular", 0) + 1
                    continue
                kind = ml.link_kind(st)
                if kind:
                    skip_counts["link"] = skip_counts.get("link", 0) + 1
                    continue
                if not stat.S_ISREG(st.st_mode):
                    skip_counts["non_regular"] = skip_counts.get("non_regular", 0) + 1
                    continue
                if st.st_size == 0:
                    skip_counts["empty"] = skip_counts.get("empty", 0) + 1
                    continue
                yield root, p


def load_organize_journals(paths):
    """Map current organized path key -> original source path from journals/maps.

    Accepts a media-organize journal.jsonl (apply/undo records), a mapping.csv
    (original_path,new_path), or a plan folder containing either. Never raises
    on a vanished file; a missing explicit path raises ValueError so the caller
    can return a usage error.
    """
    mapping = {}
    for raw in paths:
        if not os.path.exists(raw):
            raise ValueError("organize journal not found: %s" % raw)
        targets = []
        if os.path.isdir(raw):
            for name in ("journal.jsonl", "mapping.csv"):
                cand = os.path.join(raw, name)
                if os.path.isfile(cand):
                    targets.append(cand)
            if not targets:
                raise ValueError("no journal.jsonl/mapping.csv in %s" % raw)
        else:
            targets = [raw]
        for path in targets:
            low = path.lower()
            if low.endswith(".csv"):
                try:
                    with open(path, newline="", encoding="utf-8-sig") as fh:
                        for row in csv.DictReader(fh):
                            orig = (row.get("original_path") or "").strip()
                            new = (row.get("new_path") or "").strip()
                            if orig and new:
                                mapping[_key(new)] = orig
                except (OSError, csv.Error):
                    continue
                continue
            try:
                with open(path, encoding="utf-8") as fh:
                    for line in fh:
                        line = line.strip()
                        if not line:
                            continue
                        try:
                            rec = json.loads(line)
                        except ValueError:
                            continue
                        if not isinstance(rec, dict):
                            continue
                        action = rec.get("action")
                        dst = rec.get("dst")
                        if action == "apply" and dst and rec.get("src"):
                            mapping[_key(dst)] = rec["src"]
                        elif action == "undo" and dst:
                            mapping.pop(_key(dst), None)
            except OSError:
                continue
    return mapping


def _safe_sidecar_read(path):
    """Read a Takeout JSON sidecar once, with the P1 placeholder guard.

    Returns {} for missing/placeholder/oversized/unreadable files. Title and
    time still go through ml.read_takeout_title/read_takeout_time so shared
    guards stay authoritative; this only adds favorited/geoData/people keys.
    """
    try:
        if not os.path.isfile(path):
            return {}
        if os.path.getsize(path) > MAX_SIDECAR_JSON:
            return {}
        if ml.is_placeholder(path):
            return {}
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError, RecursionError, MemoryError):
        return {}
    if not isinstance(data, dict):
        return {}
    geo = data.get("geoData") or data.get("geoDataExif") or {}
    geo_ok = False
    if isinstance(geo, dict):
        lat, lon = geo.get("latitude"), geo.get("longitude")
        geo_ok = bool(lat or lon)
    return {
        "favorited": bool(data.get("favorited")),
        "geo": geo_ok,
        "people": bool(data.get("people")),
    }


def _xmp_rating(text):
    """Highest xmp:Rating value in an XMP sidecar text, or None."""
    best = None
    for rx in (r"(?i)(?:xmp:)?Rating[^>]*>\s*([0-5](?:\.\d+)?)\s*<",
               r"(?i)(?:\b|:)Rating\s*=\s*[\"']([0-5](?:\.\d+)?)[\"']"):
        for m in re.finditer(rx, text or ""):
            try:
                val = float(m.group(1))
            except ValueError:
                continue
            if best is None or val > best:
                best = val
    return best


def _read_xmp_rating(path):
    try:
        st = os.stat(path)
        if ml.is_placeholder(path, st):
            return None
        if st.st_size > MAX_SIDECAR_JSON:
            return None
        with open(path, encoding="utf-8", errors="replace") as fh:
            return _xmp_rating(fh.read())
    except OSError:
        return None


def _truthy_tag(value):
    if value is None:
        return False
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value != 0
    s = str(value).strip()
    if not s or s.lower() in ("0", "0.0", "false", "none", "n/a"):
        return False
    return True


def _has_tag(meta, *names):
    for name in names:
        if ":" in name:
            if _truthy_tag(meta.get(name)):
                return True
            continue
        for k, v in (meta or {}).items():
            if k.split(":", 1)[-1] == name and _truthy_tag(v):
                return True
    return False


def _screenshot_marker(meta):
    for k, v in (meta or {}).items():
        if k.split(":", 1)[-1] != "UserComment" or v is None:
            continue
        flat = re.sub(r"[\s_-]+", "", str(v).lower())
        if "screenshot" in flat:
            return True
    return False


def _vetoes(metas, side, xmp_rating):
    """Keep-veto reason tokens for one unit (empty list = no veto)."""
    reasons = []
    for meta in metas:
        if _has_tag(meta, "Make", "Model"):
            reasons.append("veto_camera")
        if _has_tag(meta, "ExposureTime", "FNumber"):
            reasons.append("veto_exposure")
        if _has_tag(meta, "GPSLatitude", "GPSLongitude", "GPSPosition"):
            reasons.append("veto_gps")
    if side.get("geo"):
        reasons.append("veto_gps")
    if side.get("favorited") or (xmp_rating is not None and xmp_rating >= 4):
        reasons.append("veto_favorite")
    return sorted(set(reasons))


def _useful_name_hint(names):
    for name in names:
        if not name:
            continue
        low = ml.nfc(name).lower()
        for tok in USEFUL_SCREENSHOT_TOKENS:
            if tok in low:
                return tok
    return None


def _is_whatsapp(names, metas, title):
    cand = list(names) + ([title] if title else [])
    for name in cand:
        if not name:
            continue
        if ml.WA_NAME_RE.search(name) or WA_TITLE_RE.search(name):
            return True
    for meta in metas:
        sw = ml.tag(meta or {}, "Software") or ""
        if "whatsapp" in str(sw).lower():
            return True
    return False


def _capture_date(metas, original_name):
    for meta in metas:
        for name in ("ExifIFD:DateTimeOriginal", "ExifIFD:CreateDate",
                     "DateTimeOriginal", "CreateDate",
                     "Keys:CreationDate", "QuickTime:CreationDate",
                     "QuickTime:CreateDate", "XMP-xmp:CreateDate"):
            v = ml.tag(meta or {}, name)
            parsed = ml.parse_dt(v)
            if not parsed:
                continue
            naive = parsed[0]
            if ml.is_bad_date(naive):
                continue
            return naive.strftime("%Y-%m-%d %H:%M:%S")
    if original_name:
        got = ml.date_from_filename(original_name)
        if got and got[0] is not None:
            d = got[0]
            if isinstance(d, dt.datetime):
                return d.strftime("%Y-%m-%d %H:%M:%S")
            return d.strftime("%Y-%m-%d")
    return ""


def _build_stem_index(roots, out_dir):
    """Filename-only index over the UNPRUNED roots (no content read).

    Used for the fail-closed Live Photo check: a same-stem still+video pair
    counts as Live even when the video lives in a skipped folder such as
    `_duplicados/` or `_revisar/`. Links are never followed and Photos
    libraries are never entered; only directory entries are listed.
    """
    idx = {}
    out_abs = os.path.abspath(out_dir)
    for root in roots:
        root = os.path.abspath(root)
        if ml.is_in_photos_library(root) or ml.link_kind_at(root):
            continue

        def skip_dir(sub, full):
            if sub.lower().endswith(".photoslibrary"):
                return True
            if os.path.abspath(full) == out_abs or ml.path_inside(out_abs, full):
                return True
            return sub.startswith(".")

        for dirpath, _dirs, files in ml.walk_dirs(root, skip_dir=skip_dir):
            for name in sorted(files):
                if name.startswith("."):
                    continue
                p = os.path.join(dirpath, name)
                if not _is_media(p):
                    continue
                try:
                    st = os.lstat(p)
                except OSError:
                    continue
                if ml.link_kind(st) or not stat.S_ISREG(st.st_mode):
                    continue
                idx.setdefault((os.path.normcase(root), ml.base_stem(p)),
                               set()).add(_ext(p))
    return idx


def _is_live_unit(unit, metas_by_path, stem_index):
    """Fail-closed Live Photo test: CID, in-unit still+video, or same-stem pair."""
    members = unit["members"] + unit["edited"]
    exts = set()
    root_key = os.path.normcase(os.path.abspath(unit.get("root") or ""))
    for p in members:
        meta = metas_by_path.get(os.path.abspath(p), {})
        if ml.tag(meta, "ContentIdentifier", "MediaGroupUUID"):
            return True
        exts.add(_ext(p))
        pair_exts = stem_index.get((root_key, ml.base_stem(p)), set())
        if (pair_exts & ml.LIVE_STILL) and (pair_exts & ml.LIVE_VIDEO):
            return True
    if (exts & ml.LIVE_STILL) and (exts & ml.LIVE_VIDEO):
        return True
    return False


def _sensitive_excluded(unit):
    for p in unit["members"] + unit["edited"] + unit["sidecars"]:
        if ml.has_nsfw_marker(os.path.basename(p)):
            return True
        parts = os.path.abspath(p).replace("\\", "/").split("/")
        if "_sensivel" in parts:
            return True
    return False


def _unit_size(unit):
    total = 0
    # unit["members"] already includes raw["members"] + raw["edited"]; summing
    # unit["edited"] again would double-count edited variants.
    for p in (unit["members"] + unit["sidecars"]
              + list(unit["takeouts"].values())):
        try:
            total += os.stat(p).st_size
        except OSError:
            continue
    return total


def classify(metas, side, names, xmp_rating, is_video):
    """Return (class, subclass, reasons) for one non-Live, non-veto candidate.

    Keep-vetoes must be evaluated by the caller (or passed here via side);
    this function only applies positive signals after vetoes were checked.
    """
    vetoes = _vetoes(metas, side, xmp_rating)
    if vetoes:
        return "keep", "", vetoes
    marker = any(_screenshot_marker(m) for m in metas)
    screen_tok = None
    for name in list(names) + ([side.get("title")] if side.get("title") else []):
        tok = ml.screen_recording_name_token(name or "")
        if tok:
            screen_tok = tok
            break
    if is_video and screen_tok:
        reasons = ["screen_recording_name:%s" % screen_tok]
        if marker:
            reasons.append("usercomment_screenshot")
        useful = _useful_name_hint(names)
        if useful:
            reasons.append("useful_name_hint:%s" % useful)
        return "review", "screen_recording", reasons
    if marker:
        reasons = ["usercomment_screenshot"]
        cls, subclass = "junk-candidate", "screenshot"
        useful = _useful_name_hint(names)
        if useful:
            cls = "review"
            reasons.append("useful_name_hint:%s" % useful)
        return cls, subclass, reasons
    return "keep", "", []


def _sha1(*parts):
    h = hashlib.sha1()
    for p in parts:
        h.update(str(p).encode("utf-8", "surrogatepass"))
        h.update(b"\0")
    return h.hexdigest()


def scan(roots, out_dir, min_age=10.0, cache_path=None, journals=(),
         include_takeout_trash=False, now=None, eval_inventory=None,
         force_inventory=False):
    """Run the read-only scan and write outputs; returns result dict."""
    out_dir = os.path.abspath(out_dir)
    inv_path = os.path.abspath(eval_inventory) if eval_inventory else None
    if ml.is_in_photos_library(out_dir):
        raise RuntimeError("REFUSED: --out %s is inside a Photos library "
                           "(*.photoslibrary): choose a folder outside it" % out_dir)
    if inv_path and os.path.exists(inv_path) and not force_inventory:
        raise RuntimeError("REFUSED: --eval-inventory %s already exists; pass "
                           "--force-inventory to replace it" % inv_path)
    if inv_path and ml.is_in_photos_library(inv_path):
        raise RuntimeError("REFUSED: --eval-inventory %s is inside a Photos "
                           "library (*.photoslibrary): choose a folder outside it"
                           % inv_path)
    if inv_path and os.path.isdir(inv_path):
        raise RuntimeError("REFUSED: --eval-inventory %s is a folder; pass a "
                           "file path outside the library" % inv_path)
    if inv_path and os.path.basename(inv_path) in OUT_FILES:
        raise RuntimeError("REFUSED: --eval-inventory %s uses the name of a "
                           "scan output (%s); choose another name such as "
                           "inventory.csv so the plan can never be clobbered"
                           % (inv_path, "/".join(OUT_FILES)))
    for root in roots:
        root_abs = os.path.abspath(root)
        if ml.is_in_photos_library(root_abs):
            raise RuntimeError("REFUSED: %s is inside a Photos library "
                               "(*.photoslibrary): export originals first" % root)
        kind = ml.link_kind_at(root_abs)
        if kind:
            raise RuntimeError("REFUSED: scan root %s is a %s (never followed: "
                               "pass the target folder instead)" % (root, kind))
        if not os.path.exists(root_abs):
            raise RuntimeError("scan root not found: %s" % root)
        if not os.path.isdir(root_abs):
            raise RuntimeError("scan root is not a folder: %s" % root)
        if ml.path_inside(out_dir, root_abs):
            raise RuntimeError("REFUSED: --out %s is inside scanned root %s "
                               "(the scan must never write inside the library)"
                               % (out_dir, root_abs))
        if inv_path and ml.path_inside(inv_path, root_abs):
            raise RuntimeError("REFUSED: --eval-inventory %s is inside scanned "
                               "root %s (the scan must never write inside the "
                               "library)" % (inv_path, root_abs))
    os.makedirs(out_dir, exist_ok=True)
    journal_map = load_organize_journals(list(journals))
    if now is None:
        now = time.time()
    min_age_s = max(0.0, float(min_age or 0.0)) * 60.0

    walked = []
    placeholders, fresh = set(), set()
    skip_counts = {}
    seen_walked = set()
    for root, p in _walk(roots, out_dir, include_takeout_trash, skip_counts):
        key = _key(p)
        if key in seen_walked:
            continue  # overlapping/nested roots: one physical file, one unit
        seen_walked.add(key)
        walked.append((os.path.abspath(root), os.path.abspath(p)))
        try:
            st = os.lstat(p)
        except OSError:
            continue
        if ml.is_placeholder(p, st):
            placeholders.add(os.path.abspath(p))
        elif min_age_s and now - st.st_mtime < min_age_s:
            fresh.add(os.path.abspath(p))
    dirs, _others = ml.collect(walked)
    noread = {os.path.abspath(p) for p in placeholders | fresh}

    # metadata: exactly the shared tags plus the declutter extras; the shared
    # list is NEVER changed (#635).
    meta_paths = []
    for info in dirs.values():
        for _r, p in info["media"]:
            if os.path.abspath(p) not in noread:
                meta_paths.append(p)
    cache = ml.SharedCache(cache_path) if cache_path else None
    try:
        if meta_paths:
            meta = ml.exiftool_json_cached(
                cache, meta_paths, extra=EXIF_EXTRA_TAGS,
                min_age_s=min_age_s)
        else:
            meta = {}
        raw_units, side_others, _stats = ml.build_units(
            dirs, meta, ml.tzinfo("local"), no_read=noread,
            roots=[os.path.abspath(r) for r in roots])
    finally:
        if cache is not None:
            try:
                cache.commit()
            except Exception:  # noqa: BLE001 - cache is advisory
                pass
            try:
                cache.close()
            except Exception:  # noqa: BLE001
                pass

    # Fail-closed Live Photo index over the unpruned roots (filename-only,
    # no content read): catches a partner sitting in a skipped sibling folder.
    stem_index = _build_stem_index(roots, out_dir)

    counts = {
        "units_total": 0,
        "keep": 0,
        "review": 0,
        "junk-candidate": 0,
        "keep_vetoed": 0,
        "keep_no_signal": 0,
        "skipped_placeholder": 0,
        "skipped_fresh": 0,
        "skipped_live_photo": 0,
        "skipped_sensitive": 0,
        "skipped_other": 0,
        "skipped_metadata": 0,
        "skipped_link": skip_counts.get("link", 0),
        "skipped_empty": skip_counts.get("empty", 0),
        "skipped_non_regular": skip_counts.get("non_regular", 0),
    }
    rows = []
    inventory_rows = [] if eval_inventory else None
    for raw in sorted(raw_units, key=lambda g: g["main"]):
        unit = {
            "dir": raw.get("dir"), "root": raw.get("root"),
            "main": raw.get("main") or raw["members"][0],
            "members": raw["members"] + raw.get("edited", []),
            "edited": raw.get("edited", []),
            "sidecars": raw.get("sidecars", []),
            "takeouts": raw.get("takeouts", {}),
            "takeout": raw.get("takeout"),
        }
        counts["units_total"] += 1
        allp = (unit["members"] + unit["sidecars"]
                + list(unit["takeouts"].values()))
        reason = ml.unit_skip_reason(allp, now, min_age_s)
        if reason is not None:
            if "cloud placeholder" in reason:
                counts["skipped_placeholder"] += 1
            elif "modified less than" in reason:
                counts["skipped_fresh"] += 1
            else:
                counts["skipped_other"] += 1
            continue
        if _sensitive_excluded(unit):
            counts["skipped_sensitive"] += 1
            continue
        metas_by_path = {os.path.abspath(p): meta.get(os.path.abspath(p), {})
                         for p in unit["members"] + unit["sidecars"]}
        if _is_live_unit(unit, metas_by_path, stem_index):
            counts["skipped_live_photo"] += 1
            continue  # Live Photo: never analysed, never listed, no names output
        # Missing metadata must fail closed: without the exiftool row the
        # keep vetoes cannot be verified, so never classify from name/sidecar.
        media_members = [os.path.abspath(p) for p in unit["members"]
                         if _is_media(p)]
        if any(p not in meta for p in media_members):
            counts["skipped_metadata"] += 1
            continue

        # Takeout sidecar: title/origin next to read_takeout_time; no placeholder read.
        side = {"title": None, "time": None, "favorited": False, "geo": False,
                "people": False}
        takeout_paths = []
        if unit.get("takeout"):
            takeout_paths.append(unit["takeout"])
        takeout_paths += [p for p in unit["takeouts"].values()
                          if p not in takeout_paths]
        for tj in takeout_paths:
            if not tj or os.path.abspath(tj) in noread:
                continue
            title = ml.read_takeout_title(tj)
            ttime = ml.read_takeout_time(tj)
            extra = _safe_sidecar_read(tj)
            if side["title"] is None and title:
                side["title"] = title
            if side["time"] is None and ttime is not None:
                side["time"] = ttime
            for k in ("favorited", "geo", "people"):
                side[k] = bool(side[k] or extra.get(k))

        originals = []
        for p in [unit["main"]] + unit["members"] + unit["edited"]:
            orig = journal_map.get(_key(p))
            originals.append(os.path.basename(orig) if orig else None)
        original_name = next((n for n in originals if n), os.path.basename(unit["main"]))
        names = [os.path.basename(p) for p in unit["members"] + unit["edited"]]
        names += [n for n in originals if n]
        if side["title"]:
            names.append(side["title"])
        metas = [metas_by_path[os.path.abspath(p)]
                 for p in unit["members"] if os.path.abspath(p) in metas_by_path]
        # XMP sidecar favorites (Rating >= 4); placeholder-safe read.
        xmp_rating = None
        for sc in unit["sidecars"]:
            if _ext(sc) in ("xmp", "aae"):
                val = _read_xmp_rating(sc)
                if val is not None and (xmp_rating is None or val > xmp_rating):
                    xmp_rating = val
        is_video = any(_ext(p) in ml.VIDEO_EXT for p in unit["members"])
        cls, subclass, reasons = classify(metas, side, names, xmp_rating, is_video)
        if cls == "keep":
            counts["keep"] += 1
            if reasons:
                counts["keep_vetoed"] += 1
            else:
                counts["keep_no_signal"] += 1
            if inventory_rows is not None:
                inventory_rows.append({
                    "path": os.path.abspath(unit["main"]),
                    "class": "keep",
                    "subclass": "",
                    "reasons": reasons,
                    "origin": ("whatsapp" if _is_whatsapp(names, metas, side["title"])
                               else "unknown"),
                    "capture_date": _capture_date(metas, original_name),
                    "size_bytes": _unit_size(unit),
                    "kind": "video" if is_video else "image",
                })
            continue
        origin = "whatsapp" if _is_whatsapp(names, metas, side["title"]) else "unknown"
        capture_date = _capture_date(metas, original_name)
        row = {
            "unit_id": "u" + _sha1(*sorted(unit["members"]))[:12],
            "path": os.path.abspath(unit["main"]),
            "members": [os.path.abspath(p) for p in unit["members"]],
            "sidecars": [os.path.abspath(p) for p in unit["sidecars"]],
            "takeouts": [os.path.abspath(p) for p in unit["takeouts"].values()],
            "class": cls,
            "subclass": subclass,
            "reasons": reasons,
            "origin": origin,
            "capture_date": capture_date,
            "original_name": original_name,
            "size_bytes": _unit_size(unit),
            "kind": "video" if is_video else "image",
        }
        rows.append(row)
        counts[cls] += 1
        if inventory_rows is not None:
            inventory_rows.append({
                "path": row["path"], "class": row["class"],
                "subclass": row["subclass"], "reasons": row["reasons"],
                "origin": row["origin"], "capture_date": row["capture_date"],
                "size_bytes": row["size_bytes"], "kind": row["kind"],
            })

    rows.sort(key=lambda r: r["path"])
    created = dt.datetime.now().isoformat(timespec="seconds")
    plan = {
        "schema": PLAN_SCHEMA,
        "tool": "media-declutter/declutter_scan.py",
        "version": VERSION,
        "created": created,
        "options": {
            "roots": [os.path.abspath(r) for r in roots],
            "min_age": min_age,
            "organize_journals": [os.path.abspath(p) for p in journals],
            "include_takeout_trash": bool(include_takeout_trash),
        },
        "counts": counts,
        "rows": rows,
        "exif_tags": EXIF_EXTRA_TAGS,
        "note": "uncalibrated metadata signals; review list only, nothing preselected",
    }
    _write_outputs(out_dir, plan, rows, counts, created)
    if inventory_rows is not None:
        _write_inventory(inv_path, inventory_rows)
    return {"plan": plan, "rows": rows, "counts": counts, "out": out_dir,
            "inventory": inventory_rows}


def _reasons_text(reasons):
    return ";".join(reasons or [])


def _write_inventory(inv_path, inventory_rows):
    """Write the private eval inventory (paths live here, never in reports)."""
    parent = os.path.dirname(inv_path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    with open(inv_path, "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(INVENTORY_HEADER)
        for row in sorted(inventory_rows, key=lambda r: r["path"]):
            w.writerow([
                row["path"], row["class"], row["subclass"],
                _reasons_text(row["reasons"]), row["origin"],
                row["capture_date"], row["size_bytes"], row["kind"],
            ])


def _write_outputs(out_dir, plan, rows, counts, created):
    with open(os.path.join(out_dir, "plan.json"), "w", encoding="utf-8") as fh:
        json.dump(plan, fh, ensure_ascii=False, indent=2, sort_keys=True)
        fh.write("\n")
    with open(os.path.join(out_dir, "review.csv"), "w", newline="",
              encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(REVIEW_HEADER)
        for row in rows:
            w.writerow([
                row["path"], row["class"], row["subclass"],
                _reasons_text(row["reasons"]), row["origin"],
                row["capture_date"], row["size_bytes"],
            ])
    lines = [
        "media-declutter scan (metadata only; counts only, no paths/names)",
        "units total          : %d" % counts["units_total"],
        "keep                 : %d (vetoed %d, no signal %d)" % (
            counts["keep"], counts["keep_vetoed"], counts["keep_no_signal"]),
        "review               : %d" % counts["review"],
        "junk-candidate       : %d" % counts["junk-candidate"],
        "skipped placeholder  : %d" % counts["skipped_placeholder"],
        "skipped fresh        : %d" % counts["skipped_fresh"],
        "skipped live photo   : %d" % counts["skipped_live_photo"],
        "skipped sensitive    : %d" % counts["skipped_sensitive"],
        "skipped metadata     : %d" % counts["skipped_metadata"],
        "skipped link/empty/other : %d/%d/%d/%d" % (
            counts["skipped_link"], counts["skipped_empty"],
            counts["skipped_non_regular"], counts["skipped_other"]),
        "thresholds are uncalibrated; every row is a review candidate and nothing "
        "was preselected, moved or deleted.",
    ]
    with open(os.path.join(out_dir, "summary.txt"), "w", encoding="utf-8") as fh:
        fh.write("\n".join(lines) + "\n")
    html_lines = [
        "<!DOCTYPE html>",
        "<html lang=\"pt-BR\"><head><meta charset=\"utf-8\">",
        "<title>media-declutter scan</title>",
        "<style>body{font-family:sans-serif;max-width:760px;margin:2em auto;"
        "padding:0 1em;background:#111;color:#eee}table{border-collapse:collapse}"
        "td,th{border:1px solid #444;padding:.35em .7em;text-align:left}</style>",
        "</head><body>",
        "<h1>media-declutter scan</h1>",
        "<p>Somente contagens (sem caminhos ou nomes). Gerado em %s.</p>" % created,
        "<table><tr><th>Classe / contagem</th><th>Unidades</th></tr>",
    ]
    order = [
        ("unidades varridas", "units_total"),
        ("keep", "keep"),
        ("review", "review"),
        ("junk-candidate", "junk-candidate"),
        ("skip placeholder", "skipped_placeholder"),
        ("skip recentes", "skipped_fresh"),
        ("skip Live Photo", "skipped_live_photo"),
        ("skip sensível", "skipped_sensitive"),
        ("skip metadata", "skipped_metadata"),
        ("skip link", "skipped_link"),
        ("skip vazio", "skipped_empty"),
        ("skip não-regular", "skipped_non_regular"),
        ("skip outros", "skipped_other"),
    ]
    for label, key in order:
        html_lines.append("<tr><td>%s</td><td>%d</td></tr>" % (label, counts[key]))
    html_lines += [
        "</table>",
        "<p>Limiares não calibrados; nada foi pré-selecionado, movido ou apagado.</p>",
        "</body></html>",
    ]
    with open(os.path.join(out_dir, "report.html"), "w", encoding="utf-8") as fh:
        fh.write("\n".join(html_lines) + "\n")


def main(argv=None):
    ml.fix_stdio()
    args = parse_args(argv)
    roots = [os.path.abspath(r) for r in args.roots]
    try:
        result = scan(
            roots, args.out, min_age=args.min_age,
            cache_path=(args.cache or None),
            journals=args.organize_journal,
            include_takeout_trash=args.include_takeout_trash,
            eval_inventory=args.eval_inventory,
            force_inventory=args.force_inventory,
        )
    except ValueError as exc:
        print("declutter_scan: error: %s" % exc, file=sys.stderr)
        return 2
    except RuntimeError as exc:
        print("declutter_scan: error: %s" % exc, file=sys.stderr)
        return 1
    c = result["counts"]
    print("scanned %d unit(s): %d review, %d junk-candidate, %d keep; "
          "%d skipped (placeholder %d, fresh %d, live %d, sensitive %d, other %d); "
          "report: %s" % (
              c["units_total"], c["review"], c["junk-candidate"], c["keep"],
              c["skipped_placeholder"] + c["skipped_fresh"]
              + c["skipped_live_photo"] + c["skipped_sensitive"]
              + c["skipped_other"],
              c["skipped_placeholder"], c["skipped_fresh"],
              c["skipped_live_photo"], c["skipped_sensitive"],
              c["skipped_other"], os.path.join(result["out"], "report.html")))
    return 0


if __name__ == "__main__":
    sys.exit(main())
