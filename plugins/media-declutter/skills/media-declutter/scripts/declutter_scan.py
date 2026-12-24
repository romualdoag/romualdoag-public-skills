#!/usr/bin/env python3
"""Read-only low-value content scan (DECLUTTER-SCAN-CORE #635, #637, #639,
DECLUTTER-VIDEO #641, DECLUTTER-LEARN #643).

Usage:
  python3 -I declutter_scan.py ROOT [ROOT ...] --out PLAN_DIR
      [--min-age MIN] [--cache FILE] [--organize-journal FILE ...]
      [--include-takeout-trash] [--ocr] [--pixels] [--video] [--learn-model MODEL.json]

What it does (see ../../SPEC.md):
- walks the roots with the shared library guards (symlinks/junctions never
  followed, *.photoslibrary skipped, Takeout trash skipped by default);
- checks cloud placeholders with ml.is_placeholder BEFORE any read (P1) and
  holds back whole capture units that are placeholders, fresh or unreadable;
- groups whole capture units with ml.build_units (shared grouping rules, P2);
- never analyses or lists Live Photo units (fail-closed: ContentIdentifier /
  MediaGroupUUID, same-stem still+video pair, or probable motion part);
- metadata-only by default (never decodes pixels unless opt-in flags are
  given); reads media metadata with ml.exiftool_json_cached(..., extra=
  ml.EXIF_TAGS + ["-UserComment", "-ExposureTime", "-FNumber"]) without
  changing the shared tag list;
- opt-in `--ocr` (textclass.py): local Tesseract OCR on screenshot
  candidates; keyword/shape classes stay in memory, only category ids and the
  numeric text-area ratio are persisted; missing engine warns once and
  continues with output identical to the flag being off; no network, no
  downloads, no OCR cache;
- opt-in `--pixels` (pixels.py): local ffmpeg 160x320 raw probe for unmarked
  image candidates; adds `review` rows only (never junk by itself), never for
  HEIC/HEIF/Live/video units, screen sizes learned from marker-confirmed
  files (no hard-coded table); missing ffmpeg warns once and continues as
  without the flag;
- metadata-only by default; opt-in `--video` runs one local ffmpeg pass per
  video candidate (freeze/scdet/cropdetect) plus optional local OCR only on
  unresolved clips, never on Live/HEIC/vetoed units, never junk by itself;
- opt-in `--learn-model` re-orders rows only (local stdlib logistic model from
  keep/junk labels; never changes classes, labels or files);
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
from collections import Counter

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import medialib as ml  # noqa: E402
import pixels as px  # noqa: E402
import textclass as tc  # noqa: E402
import clip_scan as cs  # noqa: E402

VERSION = "2.0.13"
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
    ap.add_argument("--ocr", action="store_true",
                    help="opt-in local OCR on screenshot candidates (Tesseract; "
                         "no downloads/network; missing engine warns once and "
                         "continues as if the flag were off)")
    ap.add_argument("--pixels", action="store_true",
                    help="opt-in screenshot detection from pixels via local "
                         "ffmpeg (adds review rows only; HEIC/HEIF and Live "
                         "units are never probed; missing ffmpeg warns once)")
    ap.add_argument("--video", action="store_true",
                    help="opt-in forwarded/motivational/ad/meme video pass: one "
                         "local ffmpeg structure pass per video candidate, "
                         "optional local OCR on unresolved clips; lists only "
                         "review rows with two signal families (never junk)")
    ap.add_argument("--learn-model",
                    help="opt-in local declutter learn model JSON: re-order "
                         "rows by model score (ordering only; never changes "
                         "class, reasons, labels or files)")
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


def _orientation_swaps(value):
    """True when EXIF orientation rotates 90/270 (dimensions are swapped)."""
    if isinstance(value, (int, float)):
        return int(value) in (5, 6, 7, 8)
    s = str(value or "").strip().lower()
    m = re.search(r"\b([1-8])\b", s)
    if m:
        return int(m.group(1)) in (5, 6, 7, 8)
    return "rotate 90" in s or "rotate 270" in s


def _first_image_dims(metas):
    """Return (width, height) from metadata tags, or (None, None)."""
    for meta in metas:
        w = h = None
        size = None
        orient = None
        for k, v in (meta or {}).items():
            bare = k.split(":", 1)[-1]
            if v is None:
                continue
            if bare == "ImageWidth":
                try:
                    w = int(float(v))
                except (TypeError, ValueError):
                    pass
            elif bare == "ImageHeight":
                try:
                    h = int(float(v))
                except (TypeError, ValueError):
                    pass
            elif bare == "ImageSize" and isinstance(v, str) and "x" in v:
                size = v
            elif bare == "Orientation":
                orient = v
        if (not w or not h) and size:
            parts = size.lower().split("x", 1)
            try:
                w = int(parts[0].strip())
                h = int(parts[1].strip())
            except (IndexError, ValueError):
                pass
        if w and h and w > 0 and h > 0:
            if _orientation_swaps(orient):
                return int(h), int(w)
            return int(w), int(h)
    return None, None


def _unit_media_members(unit):
    return [os.path.abspath(p) for p in unit["members"]
            if _is_media(p)]


def _unit_pixel_eligible(unit):
    """Whole unit must be non-HEIC/HEIF image members (never video/raw)."""
    media = _unit_media_members(unit)
    if not media:
        return False
    return all(px.is_pixel_eligible_path(p) for p in media)


def _unit_ocr_eligible(unit):
    """Whole unit must consist of OCR-eligible images (no HEIC/HEIF/video)."""
    media = _unit_media_members(unit)
    if not media:
        return False
    return all(tc.is_ocr_eligible_path(p) for p in media)


def _pick_eligible_image(unit, eligible_fn):
    candidates = [unit.get("main")] + list(unit["members"])
    seen = set()
    for p in candidates:
        if not p:
            continue
        ap = os.path.abspath(p)
        if ap in seen:
            continue
        seen.add(ap)
        if _is_media(ap) and eligible_fn(ap):
            return ap
    return None


def _apply_ocr_result(ctx, result):
    """Merge one OCR category into a candidate context (category id only)."""
    category = result.get("category")
    if category not in tc.CATEGORIES:
        return False
    reasons = ctx["reasons"]
    reasons.append("ocr_%s" % category)
    ctx["ocr_class"] = category
    feats = dict(ctx.get("features") or {})
    feats["text_area_ratio"] = result.get("text_area_ratio", 0.0)
    ctx["features"] = feats
    useful = any(r.startswith("useful_name_hint:") for r in reasons)
    if category == "chat":
        ctx["subclass"] = "chat"
        # Only a marker-based screenshot can become junk-candidate; a
        # pixel-only row stays review (the pixel tier never raises it).
        if (useful or not ctx.get("marker")
                or ctx.get("class") != "junk-candidate"):
            ctx["class"] = "review"
        else:
            ctx["class"] = "junk-candidate"
    elif category == "review":
        ctx["subclass"] = "chat"
        ctx["class"] = "review"
    else:  # keep_suggested and screenshot_other are useful/other, never junk
        ctx["subclass"] = "screenshot"
        ctx["class"] = "review"
    return True


def _duration_hint(metas):
    """Seconds from a Duration metadata tag, or None (never fails)."""
    for meta in metas or ():
        for k, v in (meta or {}).items():
            if k.split(":", 1)[-1] != "Duration" or v is None:
                continue
            if isinstance(v, (int, float)) and not isinstance(v, bool):
                return float(v)
            text = str(v).strip()
            try:
                return float(text.split()[0])
            except (ValueError, IndexError):
                pass
            m = re.match(r"^\s*(\d+):(\d+):(\d+(?:\.\d+)?)", text)
            if m:
                return int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3))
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
         include_takeout_trash=False, now=None, ocr=False, pixels=False,
         video=False, learn_model=None,
         eval_inventory=None, force_inventory=False):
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

    # Opt-in passes: never install/download anything; a missing engine/tool is
    # one warning and the scan continues with output identical to the flag off.
    ocr_active = False
    ocr_engine = None
    if ocr:
        engine, why = tc.detect_engine()
        if engine:
            ocr_active = True
            ocr_engine = engine
        else:
            sys.stderr.write(
                "declutter_scan: warning: OCR requested but unavailable (%s); "
                "continuing without OCR\n" % why)
            sys.stderr.flush()
    pixels_active = False
    if pixels:
        if px.find_ffmpeg() is None:
            sys.stderr.write(
                "declutter_scan: warning: pixel probing requested but ffmpeg "
                "unavailable; continuing without pixels\n")
            sys.stderr.flush()
        else:
            pixels_active = True

    video_active = False
    video_engine = None
    if video:
        if cs.find_ffmpeg() is None:
            sys.stderr.write(
                "declutter_scan: warning: video probe requested but ffmpeg "
                "unavailable; continuing without video probe\n")
            sys.stderr.flush()
        else:
            video_active = True
            video_engine, why = cs.detect_engine()
            if video_engine is None:
                sys.stderr.write(
                    "declutter_scan: warning: video OCR unavailable (%s); "
                    "continuing without OCR (missing OCR only removes "
                    "signals)\n" % why)
                sys.stderr.flush()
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

    # Optional resumable cache for the opt-in video structure/OCR features.
    video_cache = None
    if video_active and cache_path:
        try:
            video_cache = ml.SharedCache(cache_path)
        except Exception:  # noqa: BLE001 - cache is advisory
            video_cache = None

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
    keep_vetoed = 0
    keep_no_signal = 0
    pixel_probed = 0
    pixel_flagged = 0
    pixel_learned_matches = 0
    ocr_analyzed = 0
    ocr_failed = 0
    ocr_cats = {c: 0 for c in tc.CATEGORIES}
    pending_no_signal = []
    pending_candidates = []
    marker_dims = []
    if video_active:
        counts.update({
            "video_probed": 0, "video_ocr_analyzed": 0,
            "video_ocr_failed": 0, "video_listed": 0, "video_likely": 0,
        })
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
        metas_by_path = {os.path.abspath(p): meta.get(os.path.abspath(p), {})
                         for p in unit["members"] + unit["sidecars"]}
        # Live Photo exclusion runs first: never analysed, never listed, no
        # names output, even when the unit also carries a sensitive marker.
        if _is_live_unit(unit, metas_by_path, stem_index):
            counts["skipped_live_photo"] += 1
            continue
        if _sensitive_excluded(unit):
            counts["skipped_sensitive"] += 1
            continue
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
        marker = any(_screenshot_marker(m) for m in metas)

        if video_active and is_video and cls == "keep" and not reasons:
            # Opt-in video pass (never for vetoed / Live / screen-recorded units).
            feats = None
            # Names (journal originals / Takeout titles) affect provenance and
            # therefore the OCR decision, so they are part of the cache key.
            video_cache_versions = {
                "clip": cs.rules_version(),
                "ocr": "%s:%s" % (
                    (video_engine or {}).get("name") or "none",
                    ",".join((video_engine or {}).get("langs") or [])),
                "names": _sha1(*sorted(str(n or "") for n in names)),
            }
            if video_cache is not None:
                try:
                    got = video_cache.get(unit["main"], "video-clip",
                                          video_cache_versions)
                    if isinstance(got, dict):
                        feats = got
                except Exception:  # noqa: BLE001
                    feats = None
            if feats is None:
                feats = cs.extract_features(
                    unit["main"], names=names, vetoes=[],
                    duration_hint=_duration_hint(metas),
                    ocr_engine=video_engine)
                if (video_cache is not None and feats.get("probed")
                        and not (feats.get("ocr_attempted")
                                 and not feats.get("ocr_ok"))):
                    try:
                        video_cache.put(unit["main"], "video-clip", feats,
                                        video_cache_versions,
                                        min_age_s=min_age_s)
                    except Exception:  # noqa: BLE001
                        pass
            if feats.get("probed"):
                counts["video_probed"] += 1
            if feats.get("ocr_attempted"):
                counts["video_ocr_analyzed"] += 1
                if not feats.get("ocr_ok"):
                    counts["video_ocr_failed"] += 1
            decision = cs.evaluate_clip(feats, names=names, vetoes=[],
                                        speech_keyword=False)
            if decision.get("listed"):
                cls = decision["class"]
                subclass = decision["subclass"]
                reasons = decision["reasons"]
                counts["video_listed"] += 1
                if decision.get("verdict") == "likely":
                    counts["video_likely"] += 1
        if cls == "keep":
            if reasons:
                keep_vetoed += 1
                if inventory_rows is not None:
                    inventory_rows.append({
                        "path": os.path.abspath(unit["main"]),
                        "class": "keep",
                        "subclass": "",
                        "reasons": reasons,
                        "origin": ("whatsapp" if _is_whatsapp(
                            names, metas, side["title"]) else "unknown"),
                        "capture_date": _capture_date(metas, original_name),
                        "size_bytes": _unit_size(unit),
                        "kind": "video" if is_video else "image",
                    })
                continue
            if pixels_active and _unit_pixel_eligible(unit):
                pending_no_signal.append({
                    "unit": unit, "metas": metas, "side": side, "names": names,
                    "is_video": is_video, "original_name": original_name,
                    "xmp_rating": xmp_rating, "class": "keep",
                    "subclass": "", "reasons": [], "features": None,
                    "ocr_class": None,
                })
            else:
                keep_no_signal += 1
                if inventory_rows is not None:
                    inventory_rows.append({
                        "path": os.path.abspath(unit["main"]),
                        "class": "keep",
                        "subclass": "",
                        "reasons": [],
                        "origin": ("whatsapp" if _is_whatsapp(
                            names, metas, side["title"]) else "unknown"),
                        "capture_date": _capture_date(metas, original_name),
                        "size_bytes": _unit_size(unit),
                        "kind": "video" if is_video else "image",
                    })
            continue

        origin = "whatsapp" if _is_whatsapp(names, metas, side["title"]) else "unknown"
        capture_date = _capture_date(metas, original_name)
        ctx = {
            "unit": unit, "metas": metas, "side": side, "names": names,
            "is_video": is_video, "original_name": original_name,
            "xmp_rating": xmp_rating, "origin": origin,
            "capture_date": capture_date, "class": cls,
            "subclass": subclass, "reasons": list(reasons),
            "features": None, "ocr_class": None, "marker": marker,
        }
        if marker and not is_video:
            w, h = _first_image_dims(metas)
            if w and h:
                marker_dims.append((int(w), int(h)))
        pending_candidates.append(ctx)

    learned_screens = set(marker_dims) if pixels_active else set()
    if pixels_active:
        for ctx in pending_no_signal:
            unit = ctx["unit"]
            target = _pick_eligible_image(unit, px.is_pixel_eligible_path)
            if not target:
                keep_no_signal += 1
                if inventory_rows is not None:
                    inventory_rows.append({
                        "path": os.path.abspath(unit["main"]),
                        "class": "keep",
                        "subclass": "",
                        "reasons": [],
                        "origin": ("whatsapp" if _is_whatsapp(
                            ctx["names"], ctx["metas"],
                            ctx["side"]["title"]) else "unknown"),
                        "capture_date": _capture_date(
                            ctx["metas"], ctx["original_name"]),
                        "size_bytes": _unit_size(unit),
                        "kind": "video" if ctx.get("is_video") else "image",
                    })
                continue
            w, h = _first_image_dims(ctx["metas"])
            res = px.detect(target, width=w, height=h,
                            learned_screens=learned_screens)
            if res.get("probed"):
                pixel_probed += 1
            if res.get("flagged"):
                pixel_flagged += 1
                feats = dict(res.get("features") or {})
                ctx["class"] = "review"
                ctx["subclass"] = "screenshot"
                ctx["reasons"] = list(res.get("reasons") or ["pixel_screenshot"])
                ctx["features"] = feats
                ctx["origin"] = ("whatsapp" if _is_whatsapp(
                    ctx["names"], ctx["metas"], ctx["side"]["title"])
                    else "unknown")
                ctx["capture_date"] = _capture_date(
                    ctx["metas"], ctx["original_name"])
                if feats.get("learned_screen_size"):
                    pixel_learned_matches += 1
                pending_candidates.append(ctx)
            else:
                keep_no_signal += 1
                if inventory_rows is not None:
                    inventory_rows.append({
                        "path": os.path.abspath(unit["main"]),
                        "class": "keep",
                        "subclass": "",
                        "reasons": [],
                        "origin": ("whatsapp" if _is_whatsapp(
                            ctx["names"], ctx["metas"],
                            ctx["side"]["title"]) else "unknown"),
                        "capture_date": _capture_date(
                            ctx["metas"], ctx["original_name"]),
                        "size_bytes": _unit_size(unit),
                        "kind": "video" if ctx.get("is_video") else "image",
                    })

    if ocr_active:
        for ctx in pending_candidates:
            if ctx["subclass"] != "screenshot":
                continue
            unit = ctx["unit"]
            if not _unit_ocr_eligible(unit):
                continue
            target = _pick_eligible_image(unit, tc.is_ocr_eligible_path)
            if not target:
                continue
            res = tc.classify_image(target, engine=ocr_engine)
            if not res:
                ocr_failed += 1
                if ctx["class"] == "junk-candidate":
                    ctx["class"] = "review"
                if "ocr_failed" not in ctx["reasons"]:
                    ctx["reasons"].append("ocr_failed")
                continue
            if _apply_ocr_result(ctx, res):
                ocr_analyzed += 1
                ocr_cats[res["category"]] = ocr_cats.get(res["category"], 0) + 1

    rows = []
    for ctx in pending_candidates:
        unit = ctx["unit"]
        row = {
            "unit_id": "u" + _sha1(*sorted(unit["members"]))[:12],
            "path": os.path.abspath(unit["main"]),
            "members": [os.path.abspath(p) for p in unit["members"]],
            "sidecars": [os.path.abspath(p) for p in unit["sidecars"]],
            "takeouts": [os.path.abspath(p) for p in unit["takeouts"].values()],
            "class": ctx["class"],
            "subclass": ctx["subclass"],
            "reasons": ctx["reasons"],
            "origin": ctx.get("origin", "unknown"),
            "capture_date": ctx.get("capture_date", ""),
            "original_name": ctx.get("original_name", os.path.basename(unit["main"])),
            "size_bytes": _unit_size(unit),
            "kind": "video" if ctx.get("is_video") else "image",
        }
        if ctx.get("ocr_class"):
            row["ocr_class"] = ctx["ocr_class"]
        if ctx.get("features"):
            row["features"] = ctx["features"]
        rows.append(row)
        if inventory_rows is not None:
            inventory_rows.append({
                "path": row["path"], "class": row["class"],
                "subclass": row["subclass"], "reasons": row["reasons"],
                "origin": row["origin"], "capture_date": row["capture_date"],
                "size_bytes": row["size_bytes"], "kind": row["kind"],
            })

    counts["keep"] = keep_vetoed + keep_no_signal
    counts["keep_vetoed"] = keep_vetoed
    counts["keep_no_signal"] = keep_no_signal
    counts["review"] = sum(1 for r in rows if r["class"] == "review")
    counts["junk-candidate"] = sum(1 for r in rows
                                   if r["class"] == "junk-candidate")
    if pixels_active:
        counts["pixel_probed"] = pixel_probed
        counts["pixel_flagged"] = pixel_flagged
        counts["pixel_learned_sizes"] = len(learned_screens)
        counts["pixel_learned_screen_size_matches"] = pixel_learned_matches
    if ocr_active:
        counts["ocr_analyzed"] = ocr_analyzed
        counts["ocr_failed"] = ocr_failed
        for cat in tc.CATEGORIES:
            counts["ocr_" + cat] = ocr_cats.get(cat, 0)

    if video_cache is not None:
        try:
            video_cache.commit()
        except Exception:  # noqa: BLE001
            pass
        try:
            video_cache.close()
        except Exception:  # noqa: BLE001
            pass
    rows.sort(key=lambda r: r["path"])
    if learn_model:
        import declutter_learn as dl  # noqa: E402 - lazy opt-in path
        try:
            model = dl.load_model(learn_model)
        except ValueError as exc:
            raise RuntimeError("REFUSED: --learn-model unusable: %s" % exc)
        ranked, _scores = dl.rank_rows(model, rows)
        if ranked is None:
            raise RuntimeError("REFUSED: --learn-model feature dimension does "
                               "not match this plan")
        rows = ranked
        counts["learn_reranked"] = len(rows)
    created = dt.datetime.now().isoformat(timespec="seconds")
    options = {
        "roots": [os.path.abspath(r) for r in roots],
        "min_age": min_age,
        "organize_journals": [os.path.abspath(p) for p in journals],
        "include_takeout_trash": bool(include_takeout_trash),
    }
    if ocr_active:
        options["ocr"] = True
        options["ocr_engine"] = ocr_engine.get("name")
        options["ocr_langs"] = list(ocr_engine.get("langs") or [])
    if pixels_active:
        options["pixels"] = True
    if video_active:
        options["video"] = True
    if learn_model:
        options["learn_model"] = os.path.abspath(learn_model)
        options["learn_only_reranks"] = True
    note = "uncalibrated metadata signals; review list only, nothing preselected"
    if ocr_active or pixels_active:
        extras = []
        if ocr_active:
            extras.append("opt-in local OCR category ids + text-area ratio "
                          "only, no recognised text stored")
        if pixels_active:
            extras.append("opt-in pixel probe review rows only, numeric "
                          "features, screen sizes learned from markers")
        note += " (" + "; ".join(extras) + ")"
    plan = {
        "schema": PLAN_SCHEMA,
        "tool": "media-declutter/declutter_scan.py",
        "version": VERSION,
        "created": created,
        "options": options,
        "counts": counts,
        "rows": rows,
        "exif_tags": EXIF_EXTRA_TAGS,
        "note": note,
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
    options = plan.get("options") or {}
    ocr_on = bool(options.get("ocr"))
    pixels_on = bool(options.get("pixels"))
    mode = "metadata only"
    if ocr_on or pixels_on:
        parts = ["metadata"]
        if ocr_on:
            parts.append("opt-in OCR")
        if pixels_on:
            parts.append("opt-in pixels")
        mode = " + ".join(parts)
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
        "media-declutter scan (%s; counts only, no paths/names)" % mode,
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
    ]
    extra_lines = []
    if pixels_on:
        extra_lines.append("pixel probes         : %d (flagged %d)" % (
            counts.get("pixel_probed", 0), counts.get("pixel_flagged", 0)))
        extra_lines.append("learned screen sizes : %d (matches %d)" % (
            counts.get("pixel_learned_sizes", 0),
            counts.get("pixel_learned_screen_size_matches", 0)))
    if ocr_on:
        extra_lines.append("OCR analyzed         : %d (failed %d)" % (
            counts.get("ocr_analyzed", 0), counts.get("ocr_failed", 0)))
        extra_lines.append(
            "OCR categories       : keep_suggested %d, chat %d, review %d, "
            "screenshot_other %d" % tuple(
                counts.get("ocr_" + c, 0) for c in tc.CATEGORIES))
    lines += extra_lines
    if "video_probed" in counts:
        lines += [
            "video probed         : %d" % counts["video_probed"],
            "video ocr analyzed   : %d (failed %d)" % (
                counts["video_ocr_analyzed"], counts["video_ocr_failed"]),
            "video listed         : %d (likely %d)" % (
                counts["video_listed"], counts["video_likely"]),
        ]
    if "learn_reranked" in counts:
        lines.append("learn re-ranked     : %d (ordering only)" % counts["learn_reranked"])
    lines.append(
        "thresholds are uncalibrated; every row is a review candidate and nothing "
        "was preselected, moved or deleted.")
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
    if "video_probed" in counts:
        order += [("video probed", "video_probed"),
                  ("video OCR analisado", "video_ocr_analyzed"),
                  ("video OCR falhou", "video_ocr_failed"),
                  ("video listado", "video_listed"),
                  ("video likely", "video_likely")]
    if "learn_reranked" in counts:
        order.append(("learn re-ordenado", "learn_reranked"))
    for label, key in order:
        html_lines.append("<tr><td>%s</td><td>%d</td></tr>" % (label, counts[key]))
    if pixels_on:
        html_lines.append(
            "<tr><td>pixels: probes / flagged</td><td>%d / %d</td></tr>" % (
                counts.get("pixel_probed", 0), counts.get("pixel_flagged", 0)))
        html_lines.append(
            "<tr><td>tela aprendida: tamanhos / matches</td><td>%d / %d</td></tr>"
            % (counts.get("pixel_learned_sizes", 0),
               counts.get("pixel_learned_screen_size_matches", 0)))
    if ocr_on:
        html_lines.append(
            "<tr><td>OCR: analisados / falhas</td><td>%d / %d</td></tr>" % (
                counts.get("ocr_analyzed", 0), counts.get("ocr_failed", 0)))
        html_lines.append(
            "<tr><td>OCR: keep_suggested / chat / review / screenshot_other</td>"
            "<td>%d / %d / %d / %d</td></tr>" % tuple(
                counts.get("ocr_" + c, 0) for c in tc.CATEGORIES))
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
            ocr=args.ocr, pixels=args.pixels,
            eval_inventory=args.eval_inventory,
            force_inventory=args.force_inventory,
            video=args.video,
            learn_model=args.learn_model,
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