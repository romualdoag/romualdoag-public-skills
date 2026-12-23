#!/usr/bin/env python3
"""Find videos with a burned-in social-network stamp (issues #263, #542). READ-ONLY.

Usage:
  python3 -I social_scan.py ROOT [ROOT ...] --out PLAN_DIR [--min-age MIN]
      [--quarantine DIR] [--reference DIR ...] [--no-pixel] [--ocr auto|on|off]
      [--exclude-list FILE] [--jobs N] [--cache FILE]

Layers (see scripts/social_stamp.py and references/social_stamps.json):
  1. downloader filename patterns + container metadata (ffprobe/exiftool, no
     decode) -> cheap candidate signals. Alone they only ever reach `likely`.
     no-camera-tags alone never lists a video (#541): a second independent
     signal (file name, encoder, app resolution with another signal, OCR) is
     required.
  2. pixel wordmark search: small PGM templates rendered from an open-source
     bold font (never a logo image) are searched with ffmpeg `find_rect` at
     360 px width over 5 frames, only in the catalog corners. A supported
     network needs the wordmark at/below its measured cut in >= 2 frames
     (`confirmed`); one frame or the uncertain band is `likely`. Experimental
     networks are `likely` only; name-only networks have no templates.
     Editor watermarks and screen recordings are a separate label, never
     confirmed. When the ffmpeg build lacks `find_rect` (GPL builds have it),
     the scan says so clearly and falls back to the legacy shape/contrast
     check, which never confirms (`likely` at most).
  3. nothing found -> the file is not listed at all.

`--jobs N` (default: CPU count, same as media-dedup scan.py; 1 = serial) runs
the per-video analysis on N threads; the outputs are identical for any N.
`--cache FILE` is the shared content cache (default ml.default_cache_path();
`""` disables): exiftool rows already cached by the dedup scan are reused
instead of reading every file again, and fallback ffprobe results are cached.

Outputs in PLAN_DIR: social_plan.json (per-file AND per-sidecar
size/mtime_ns/SHA-256 manifest for the apply-time stale-plan check, scan
options, tool versions, stats), social_review.csv
([path,label,group,tier,action,reason,evidence]: the media-dedup review_ui
profile reads it directly, labels are approve/reject), summary.txt (counts
only, no file names, per-network tally + supported/experimental/name-only
lists).

Nothing is moved here - social_apply.py does that after review. OCR
(tesseract) is optional corroboration: --ocr auto (default) uses it when
installed and silently skips it otherwise; pixel detection works without it.
"""
import concurrent.futures
import csv
import datetime as dt
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time as _t

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import medialib as ml  # noqa: E402
import social_stamp as stamp  # noqa: E402

PLAN_VERSION = 1
QUARANTINE = "_social_stamp"
SKIP_DIRS = {".git", "@eaDir", ".Trash", ".Trashes", ".Spotlight-V100", ".fseventsd",
             "_duplicados", "_revisar", "_social_stamp", "_declutter", "_sensivel",
             "media-repair-backup"}
META_CHUNK = 500
PROBE_VERSION = 1
PROGRESS_EVERY = 5.0
# #634: social-stamp only. Do NOT add these tags to medialib.EXIF_TAGS:
# Encoder/CompressorName feed ml.is_transcoded(), which can change
# media-organize date decisions; the exiftool cache key includes this list
# (_exif_key), so social rows never reuse a default-tag row that lacks them.
SOCIAL_EXIF_TAGS = ml.EXIF_TAGS + ["-Android*", "-Encoder", "-MajorBrand"]

REVIEW_HEADER = ["path", "label", "group", "tier", "action", "reason", "evidence"]


def parse_args(argv):
    a = {"roots": [], "out": None, "min_age": 10.0, "quarantine": None, "ref": [],
         "no_pixel": False, "ocr": "auto", "exclude_list": None,
         "jobs": os.cpu_count() or 4, "cache": ml.default_cache_path(),
         "include_takeout_trash": False}
    i = 0
    while i < len(argv):
        x = argv[i]
        if x in ("-h", "--help"):
            print(__doc__)
            sys.exit(0)
        if x == "--out":
            a["out"] = argv[i + 1]; i += 2; continue
        if x == "--min-age":
            a["min_age"] = float(argv[i + 1]); i += 2; continue
        if x == "--quarantine":
            a["quarantine"] = os.path.abspath(argv[i + 1]); i += 2; continue
        if x == "--reference":
            i += 1
            while i < len(argv) and not argv[i].startswith("--"):
                a["ref"].append(os.path.abspath(argv[i])); i += 1
            continue
        if x == "--no-pixel":
            a["no_pixel"] = True; i += 1; continue
        if x == "--include-takeout-trash":
            a["include_takeout_trash"] = True; i += 1; continue
        if x == "--ocr":
            if argv[i + 1] not in ("auto", "on", "off"):
                sys.exit("--ocr must be auto|on|off")
            a["ocr"] = argv[i + 1]; i += 2; continue
        if x == "--exclude-list":
            a["exclude_list"] = argv[i + 1]; i += 2; continue
        if x == "--jobs":
            try:
                a["jobs"] = int(argv[i + 1])
            except (TypeError, ValueError):
                sys.exit("--jobs must be an integer >= 1 (1 = serial)")
            i += 2; continue
        if x == "--cache":
            a["cache"] = argv[i + 1]; i += 2; continue
        if x.startswith("--"):
            sys.exit("unknown option %s\n\n%s" % (x, __doc__))
        a["roots"].append(os.path.abspath(x)); i += 1
    if a["jobs"] < 1:
        sys.exit("--jobs must be >= 1 (1 = serial)")
    if not a["roots"] or not a["out"]:
        sys.exit("need at least one ROOT and --out DIR\n\n%s" % __doc__)
    return a


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def ffprobe_info(path):
    """(width, height, duration, encoder_blob). Missing pieces are None/"". """
    try:
        p = subprocess.run(
            ["ffprobe", "-v", "error",
             "-show_entries", "stream=width,height,codec_type:format=duration:format_tags=encoder",
             "-of", "json", path],
            capture_output=True, text=True, errors="replace", timeout=120,
            stdin=subprocess.DEVNULL)
    except (OSError, subprocess.TimeoutExpired):
        return None, None, None, ""
    try:
        info = json.loads(p.stdout or "{}")
    except ValueError:
        return None, None, None, ""
    w = h = None
    for st in info.get("streams", []) or []:
        if st.get("codec_type") == "video" and w is None:
            w, h = st.get("width"), st.get("height")
    fmt = info.get("format", {}) or {}
    try:
        dur = float(fmt.get("duration")) if fmt.get("duration") is not None else None
    except (TypeError, ValueError):
        dur = None
    tags = fmt.get("tags", {}) or {}
    return w, h, dur, str(tags.get("encoder", "") or "")


def tool_versions():
    out = {}
    for bin in ("ffmpeg", "ffprobe", "exiftool", "tesseract"):
        if bin == "tesseract" and os.environ.get("MEDIA_DEDUP_NO_TESSERACT"):
            out[bin] = "missing"
            continue
        try:
            args = [bin, "-ver"] if bin == "exiftool" else (
                [bin, "--version"] if bin == "tesseract" else [bin, "-version"])
            p = subprocess.run(args,
                               capture_output=True, text=True, errors="replace",
                               timeout=30, stdin=subprocess.DEVNULL)
            first = (p.stdout or "").strip().splitlines()
            out[bin] = first[0][:120] if first and p.returncode == 0 else "missing"
        except (OSError, subprocess.TimeoutExpired):
            out[bin] = "missing"
    return out


def meta_dims(m):
    """(width, height, duration) from an exiftool row (same rules as dedup)."""
    w = ml.tag(m, "ImageWidth")
    h = ml.tag(m, "ImageHeight")
    size = ml.tag(m, "ImageSize")
    if size and re.match(r"^\d+[x ]\d+$", str(size)):
        try:
            w, h = (int(x) for x in re.split(r"[x ]", str(size)))
        except ValueError:
            pass
    try:
        w, h = int(w), int(h)
    except (TypeError, ValueError):
        w = h = 0
    dur = ml.video_duration_s(m) if m else None
    return w, h, dur


def probe_info_cached(path, meta, cache, min_age_s, versions):
    """(width, height, duration, encoder) reusing metadata/cache instead of reads.

    Width/height/duration/encoder usually come straight from the exiftool row
    the dedup scan already cached. Only when that row lacks them does ffprobe
    run, and its result is stored under the shared cache key `probe`.
    """
    w, h, dur = meta_dims(meta or {})
    enc = str(ml.tag(meta or {}, "Encoder", "CompressorName") or "")
    if w and h and dur is not None:
        return w, h, dur, enc
    key_versions = {"probe": PROBE_VERSION}
    got = cache.get(path, "probe", key_versions) if cache is not None else None
    if isinstance(got, dict):
        return (got.get("w"), got.get("h"), got.get("dur"), got.get("enc", ""))
    ident0 = ml.file_ident(path) if cache is not None else None
    fw, fh, fd, fenc = ffprobe_info(path)
    value = {"w": fw, "h": fh, "dur": fd, "enc": fenc}
    if cache is not None and ident0 is not None:
        cache.put_ident(path, "probe", value, key_versions, ident0, min_age_s)
    return w or fw, h or fh, dur if dur is not None else fd, enc or fenc


def walk_videos(roots, quarantine, min_age_s, refs=(), exclude=(),
                include_takeout_trash=False, trash_dirs=None, system_dirs=None):
    """Yield (path, skip_reason|None); placeholders are never read (P1).

    Mirrors the media-dedup walk guards through the shared medialib helpers:
    symlinked/junction roots are not scanned, `*.photoslibrary` trees are
    pruned whole (export originals first), symlinked folders and Windows
    junctions/mount points are recorded but never descended into, directory
    loops/aliases (same identity) are visited once, the custom --quarantine
    subtree is pruned, and reference folders are reported but never listed
    (their files can never be quarantined). A Google Takeout trash folder is
    pruned (recorded in `trash_dirs`) unless `include_takeout_trash` is true.
    System/recycle/snapshot folders are always pruned (#646), recorded in
    `system_dirs` when given.
    Files on the --exclude-list (repair-first) are held out with
    EXCLUDE_LIST_REASON.
    """
    qdirs = {os.path.normcase(os.path.abspath(quarantine))} if quarantine else set()
    refdirs = [os.path.abspath(r) for r in refs]
    for root in roots:
        if ml.is_in_photos_library(root):
            yield root, "inside a Photos library (export originals first)"
            continue
        kind = ml.link_kind_at(root)
        if kind:
            yield root, "%s (not followed: scan the target folder instead)" % kind
            continue
        pending = []

        def skip_dir(sub, full):
            try:
                kind = ml.link_kind(os.lstat(full))
            except OSError:
                kind = ""
            if kind:
                return False  # walk_dirs prunes and reports through on_prune
            if sub.lower().endswith(".photoslibrary"):
                pending.append((full, "inside a Photos library (export originals first)"))
                return True
            if os.path.normcase(os.path.abspath(full)) in qdirs or \
                    any(ml.path_inside(os.path.abspath(full), q) for q in qdirs):
                pending.append((full, "inside --quarantine (scan output, not media)"))
                return True
            if ml.is_system_dir_name(sub):
                if system_dirs is not None:
                    system_dirs.append({
                        "path": full, "name": sub,
                        "files": ml.count_dir_files(full, ml.VIDEO_EXT)})
                pending.append((full, ml.SYSTEM_DIR_REASON))
                return True
            if ml.is_takeout_trash_dir(full, root):
                if trash_dirs is not None:
                    trash_dirs.append({
                        "path": full, "name": sub,
                        "files": ml.count_takeout_trash_files(full, ml.MEDIA_EXT)})
                return not include_takeout_trash
            return sub in SKIP_DIRS or sub.startswith(".")

        def on_prune(full, why):
            if why == "symlink":
                pending.append((full, "symlinked folder (not descended into)"))
            elif why == "junction":
                pending.append((full, "junction/mount point (not descended into)"))
            else:
                pending.append((full, "directory already visited (loop or alias, "
                                      "not descended into)"))

        for dirpath, _dirs, files in ml.walk_dirs(root, skip_dir=skip_dir, on_prune=on_prune):
            while pending:
                yield pending.pop(0)
            for f in sorted(files):
                if f.startswith("."):
                    continue
                p = os.path.join(dirpath, f)
                if any(ml.path_inside(os.path.abspath(p), r) for r in refdirs):
                    yield p, "inside a reference folder (never touched)"
                    continue
                if os.path.normcase(os.path.abspath(p)) in qdirs or \
                        any(ml.path_inside(os.path.abspath(p), q) for q in qdirs):
                    yield p, "inside --quarantine (scan output, not media)"
                    continue
                if ml.is_excluded(p, exclude):
                    yield p, ml.EXCLUDE_LIST_REASON
                    continue
                ext = os.path.splitext(f)[1].lower().lstrip(".")
                if ext not in ml.VIDEO_EXT:
                    continue
                try:
                    st = os.lstat(p)
                except OSError:
                    yield p, "unreadable"
                    continue
                kind = ml.link_kind(st)
                if kind:
                    yield p, "%s (never followed)" % kind
                    continue
                if st.st_size == 0:
                    yield p, "empty file (0 bytes, nothing to compare)"
                    continue
                if ml.is_placeholder(p, st):
                    yield p, "cloud placeholder (never read)"
                    continue
                if min_age_s > 0 and _t.time() - st.st_mtime < min_age_s:
                    yield p, "modified in the last %.0f s (still syncing)" % min_age_s
                    continue
                yield p, None


def sidecars(path):
    """Same-stem .xmp/.aae/.json travel with the video (whole unit, P2)."""
    out = []
    stem = os.path.splitext(path)[0]
    for cand in (stem + ".xmp", stem + ".aae", stem + ".json",
                 path + ".json"):
        if os.path.isfile(cand) and not os.path.islink(cand):
            out.append(cand)
    return out


def sidecar_manifest(path):
    """(entries, refusal): recorded metadata for `path`'s sidecars.

    Each entry carries path, size, mtime_ns and SHA-256 so social_apply can
    detect a sidecar changed after the scan (same stale-plan contract as the
    video itself). A cloud placeholder sidecar is refused before any read
    (P1) and leaves the whole video unit alone (P2).
    """
    out = []
    for side in sidecars(path):
        try:
            st = os.stat(side)
        except OSError:
            return None, "sidecar vanished during the scan"
        if ml.is_placeholder(side, st):
            return None, "sidecar is a cloud placeholder (never read)"
        try:
            digest = sha256(side)
        except OSError:
            return None, "sidecar vanished during the scan"
        out.append({"path": os.path.abspath(side), "size": st.st_size,
                    "mtime_ns": st.st_mtime_ns, "sha256": digest})
    return out, None


def has_still_partner(path):
    """A same-stem still image: possibly the still of a Live pair, which must
    never be split from its video (P2) - the unit is left alone."""
    stem = os.path.splitext(path)[0]
    d = os.path.dirname(path)
    try:
        names = set(os.listdir(d))
    except OSError:
        return False
    base = os.path.basename(stem).lower()
    for ext in ml.MEDIA_EXT - ml.VIDEO_EXT:
        if (base + "." + ext) in {n.lower() for n in names}:
            return True
    return False


def ocr_platform_for(src, hit_regions, catalog):
    """Crop the first hit regions to PNGs and read burned text, or None."""
    import tempfile as _tf
    for _t, region in hit_regions[:2]:
        if region not in stamp.REGIONS:
            continue
        fx, fy, fw, fh = stamp.REGIONS[region]
        with _tf.NamedTemporaryFile(suffix=".png", delete=False) as tmp:
            crop = tmp.name
        try:
            cmd = ["ffmpeg", "-nostdin", "-hide_banner", "-v", "error",
                   "-ss", "%.3f" % max(0.0, _t), "-i", src,
                   "-frames:v", "1",
                   "-vf", ("crop=w='iw*%g':h='ih*%g':x='iw*%g':y='ih*%g',"
                           "scale=640:-2" % (fw, fh, fx, fy)),
                   "-y", crop]
            p = subprocess.run(cmd, capture_output=True, timeout=120,
                               stdin=subprocess.DEVNULL)
            if p.returncode != 0:
                continue
            text = stamp.ocr_region_text(crop)
            if text:
                plat = stamp.ocr_match(text, catalog)
                if plat:
                    return plat
        except (OSError, subprocess.TimeoutExpired):
            continue
        finally:
            try:
                os.unlink(crop)
            except OSError:
                pass
    return None


def _best_wordmark_hit(raw, wordmarks):
    """(platform, time, corner) of the best non-none wordmark result."""
    cands = []
    for p, info in (wordmarks or {}).items():
        if info.get("verdict") == "none":
            continue
        res = (raw or {}).get(p) or {}
        vals = res.get("scores") or []
        if not vals:
            continue
        idx = min(range(len(vals)), key=lambda i: vals[i])
        times = res.get("times") or []
        corners = res.get("corners") or []
        t = times[idx] if idx < len(times) else 0.0
        corner = corners[idx] if idx < len(corners) else None
        cands.append((info.get("best", 1.0), p, t, corner))
    if not cands:
        return None
    _score, p, t, corner = min(cands)
    if not corner:
        return None
    return p, t, corner


def _fmt_dur(sec):
    sec = max(0.0, float(sec))
    if sec < 60:
        return "%.1fs" % sec
    m, s = divmod(int(round(sec)), 60)
    if m < 60:
        return "%dm%02ds" % (m, s)
    h, m = divmod(m, 60)
    return "%dh%02dm" % (h, m)


def _progress(done, total, t0, force=False, _state={}):
    if os.environ.get("MEDIA_QUIET"):
        return
    now = _t.monotonic()
    if not force and now - _state.get("at", 0.0) < PROGRESS_EVERY:
        return
    _state["at"] = now
    elapsed = now - t0
    pct = (100.0 * done / total) if total else 100.0
    line = "media-dedup social-stamp: %d/%d videos (%.1f%%) elapsed %s" % (
        done, total, pct, _fmt_dur(elapsed))
    if done > 0 and total and done < total:
        eta = elapsed * (total - done) / done
        line += " ETA ~%s" % _fmt_dur(eta)
    print(line, file=sys.stderr, flush=True)


def main(argv=None):
    ml.fix_stdio()
    argv = sys.argv[1:] if argv is None else argv
    a = parse_args(argv)
    for r in a["roots"] + a["ref"]:
        ml.refuse_link_root(r, what="scan root")
        if not os.path.isdir(r):
            sys.exit("not a directory (check for typos): %s" % r)
        ml.refuse_if_photos_library(r, what="scan root")
    out = os.path.abspath(a["out"])
    ml.refuse_if_photos_library(out, what="--out")
    os.makedirs(out, exist_ok=True)
    qroot = a["quarantine"]

    catalog = stamp.load_catalog(os.path.join(
        os.path.dirname(os.path.abspath(__file__)), os.pardir, "references",
        "social_stamps.json"))
    try:
        templates = stamp.template_specs(catalog)
    except ValueError as exc:
        sys.exit("social-stamp catalog error: %s" % exc)
    versions = tool_versions()
    find_rect_ok = stamp.find_rect_available()
    versions["ffmpeg-find_rect"] = "available" if find_rect_ok else "missing"
    if a["ocr"] == "on" and versions.get("tesseract") == "missing":
        print("WARNING: --ocr on but tesseract is not installed: "
              "shape/contrast detection only (see requirements.tsv tesseract)")
    if not find_rect_ok:
        print("WARNING: ffmpeg find_rect filter is missing (GPL build required; "
              "see doctor row ffmpeg-find_rect): wordmark search skipped, "
              "falling back to shape/contrast (likely at most).")

    scanned = []
    skipped = []
    todo = []
    exclude_set = set()
    exclude_src = None
    if a["exclude_list"]:
        exclude_src = os.path.abspath(a["exclude_list"])
        if not os.path.isfile(exclude_src):
            sys.exit("--exclude-list not found: %s" % a["exclude_list"])
        exclude_set = ml.load_exclude_list(exclude_src)
    walked_all = []
    trash_dirs = []
    system_dirs = []
    for p, why in walk_videos(a["roots"], qroot, a["min_age"] * 60, a["ref"],
                              exclude_set,
                              include_takeout_trash=a["include_takeout_trash"],
                              trash_dirs=trash_dirs, system_dirs=system_dirs):
        walked_all.append(p)
        if why:
            skipped.append((p, why))
        else:
            todo.append(p)
    scanned = todo
    trash_info = ml.takeout_trash_info(trash_dirs, a["include_takeout_trash"])
    system_info = ml.system_dir_info(system_dirs)
    unmatched = ml.find_unmatched_excludes(exclude_src, walked_all) \
        if exclude_src else []

    cache = None
    if a["cache"]:
        ml.refuse_if_photos_library(os.path.abspath(a["cache"]), what="--cache")
        cache = ml.SharedCache(a["cache"])
    meta = {}
    if shutil.which("exiftool") and scanned:
        min_age_s = a["min_age"] * 60.0
        try:
            for m0 in range(0, len(scanned), META_CHUNK):
                chunk = scanned[m0:m0 + META_CHUNK]
                if cache is not None and cache.db is not None:
                    meta.update(ml.exiftool_json_cached(cache, chunk,
                                                       extra=SOCIAL_EXIF_TAGS,
                                                       min_age_s=min_age_s))
                else:
                    meta.update(ml.exiftool_json(chunk, extra=SOCIAL_EXIF_TAGS))
        except RuntimeError as exc:
            if cache is not None:
                cache.close()
            sys.exit(str(exc))

    cat_classes = {s["platform"]: s.get("class", "")
                   for s in catalog.get("stamps", [])}
    ver_plats = sorted(stamp.verified_platforms(catalog))
    fallback_shape = (not a["no_pixel"]) and (not find_rect_ok or not templates)
    probe_versions = {"probe": PROBE_VERSION}
    min_age_s = a["min_age"] * 60.0

    def process_one(path):
        if has_still_partner(path):
            return ("skip", "possible Live partner (same-stem still), left alone")
        m = meta.get(os.path.abspath(path), {})
        w, h, dur, ff_enc = probe_info_cached(path, m, cache, min_age_s,
                                              probe_versions)
        fn_hits = stamp.filename_signals(os.path.basename(path), catalog)
        ms = stamp.metadata_signals(m, w or 0, h or 0, catalog)
        if ff_enc and not ms["encoder"]:
            for s in catalog.get("metadata_hints", {}).get("encoder_substrings", []):
                if s and s in ff_enc:
                    ms["encoder"].append(s)
        wordmarks = {}
        pixel_hits, corners = [], []
        end_card = False
        ocr_plat = None
        if not a["no_pixel"] and w and h:
            if not fallback_shape:
                raw = stamp.search_wordmarks(path, catalog, w, h, dur, specs=templates)
                if raw:
                    wordmarks = stamp.evaluate_wordmarks(raw, catalog)
                    if a["ocr"] in ("auto", "on") and \
                            versions.get("tesseract") != "missing":
                        best = _best_wordmark_hit(raw, wordmarks)
                        if best is not None:
                            _p, bt, bcorner = best
                            ocr_plat = ocr_platform_for(path, [(bt, bcorner)], catalog)
            else:
                # Legacy shape/contrast fallback: only candidates with an
                # independent metadata signal (no-camera-tags alone is not one).
                candidate = stamp._independent_signals({
                    "filename": fn_hits, "encoder": ms["encoder"],
                    "ocr_platform": None,
                    "weak_encoder": catalog.get("metadata_hints", {}).get(
                        "weak_encoder_substrings", [])})
                if candidate:
                    times = stamp.sample_times(dur)
                    frames = stamp.extract_gray(path, times)
                    for t, fw, fh, px in frames:
                        scores = stamp.analyze_frame(px, fw, fh)
                        hit_here = [name for name, sc in scores.items()
                                    if stamp.region_hit(sc)]
                        if hit_here:
                            pixel_hits.append(t)
                            corners.append(sorted(hit_here)[0])
                    end_card = stamp.end_card_signal(frames)
                    if (pixel_hits or end_card) and a["ocr"] in ("auto", "on") \
                            and versions.get("tesseract") != "missing":
                        hit_regions = [(t, c) for t, c in zip(pixel_hits, corners)]
                        if not hit_regions and end_card and frames:
                            hit_regions = [(frames[-1][0], "center")]
                        ocr_plat = ocr_platform_for(path, hit_regions, catalog)
        tier, platform, reason, evidence = stamp.decide({
            "wordmarks": wordmarks,
            "pixel_hits": sorted(pixel_hits), "corners": corners,
            "end_card": end_card, "filename": fn_hits, "encoder": ms["encoder"],
            "app_res": ms["app_res"], "no_camera": ms["no_camera"],
            "ocr_platform": ocr_plat, "classes": cat_classes,
            "weak_encoder": catalog.get("metadata_hints", {}).get(
                "weak_encoder_substrings", []),
            "verified_platforms": ver_plats,
            "allow_confirm": not fallback_shape and not a["no_pixel"],
        })
        independent = bool(fn_hits or stamp._independent_signals({
            "filename": fn_hits, "encoder": ms["encoder"],
            "ocr_platform": ocr_plat,
            "weak_encoder": catalog.get("metadata_hints", {}).get(
                "weak_encoder_substrings", [])}))
        if tier == "none":
            if ms["no_camera"] and not independent:
                return ("left_out", None)
            return ("none", None)
        try:
            st = os.stat(path)
            digest = sha256(path)
        except OSError:
            return ("skip", "vanished during the scan")
        side_entries, side_why = sidecar_manifest(path)
        if side_why:
            return ("skip", side_why)
        return ("file", {
            "path": os.path.abspath(path), "size": st.st_size,
            "mtime_ns": st.st_mtime_ns, "sha256": digest,
            "tier": tier, "platform": platform,
            "action": "quarantine" if tier == "confirmed" else "review",
            "reason": reason, "evidence": "; ".join(evidence),
            "sidecars": side_entries,
            "width": w, "height": h, "duration": dur,
        })

    t0 = _t.monotonic()
    results = [("none", None)] * len(scanned)
    _progress(0, len(scanned), t0, force=True)
    if a["jobs"] > 1 and len(scanned) > 1:
        with concurrent.futures.ThreadPoolExecutor(
                max_workers=a["jobs"], thread_name_prefix="social-scan") as ex:
            futs = {ex.submit(process_one, p): i for i, p in enumerate(scanned)}
            done = 0
            for fut in concurrent.futures.as_completed(futs):
                results[futs[fut]] = fut.result()
                done += 1
                _progress(done, len(scanned), t0)
    else:
        for i, p in enumerate(scanned):
            results[i] = process_one(p)
            _progress(i + 1, len(scanned), t0)
    _progress(len(scanned), len(scanned), t0, force=True)

    files, counts = [], {"confirmed": 0, "likely": 0}
    left_out = 0
    for p, res in zip(scanned, results):
        kind, payload = res
        if kind == "skip":
            skipped.append((p, payload))
        elif kind == "left_out":
            left_out += 1
        elif kind == "file":
            counts[payload["tier"]] += 1
            files.append(payload)

    files.sort(key=lambda f: ({"confirmed": 0, "likely": 1}[f["tier"]], f["path"]))
    per_net = {}
    per_net_tier = {}
    for f in files:
        per_net[f["platform"]] = per_net.get(f["platform"], 0) + 1
        key = (f["platform"], f["tier"])
        per_net_tier[key] = per_net_tier.get(key, 0) + 1
    supported = sorted(stamp.supported_platforms(catalog))
    experimental = sorted(stamp.experimental_platforms(catalog))
    name_only = sorted(stamp.name_only_platforms(catalog))
    stats = {
        "left_out_no_camera_only": left_out,
        "per_network": per_net,
        "supported_networks": supported,
        "experimental_networks": experimental,
        "name_only_networks": name_only,
    }
    with open(os.path.join(out, "social_plan.json"), "w", encoding="utf-8") as fh:
        plan_doc = {"version": PLAN_VERSION, "created": dt.datetime.now().isoformat(timespec="seconds"),
                   "catalog_version": catalog["version"],
                   "roots": [os.path.abspath(r) for r in a["roots"]],
                   "quarantine": qroot,
                   "options": {"min_age": a["min_age"], "no_pixel": a["no_pixel"], "ocr": a["ocr"],
                               "reference": [os.path.abspath(r) for r in a["ref"]],
                               "exclude_list": exclude_src,
                               "exclude_list_unmatched": unmatched,
                               "detection": ("disabled" if a["no_pixel"] else
                                             ("shape-fallback" if fallback_shape else "wordmark")),
                               "templates": len(templates)},
                   "stats": stats,
                   "tool_versions": versions,
                   "files": files}
        if a["include_takeout_trash"]:
            plan_doc["options"]["include_takeout_trash"] = True
        if trash_info["folders"]:
            plan_doc["takeout_trash"] = trash_info
        if system_info["folders"]:
            plan_doc["system_dirs"] = system_info
        json.dump(plan_doc, fh, indent=1, sort_keys=True)
    with open(os.path.join(out, "social_review.csv"), "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(REVIEW_HEADER)
        for f in files:
            w.writerow([f["path"], "", f["platform"], f["tier"], f["action"],
                        f["reason"], f["evidence"]])
    net_line = ", ".join("%s %d" % (p, n) for p, n in
                         sorted(per_net.items(), key=lambda kv: (-kv[1], kv[0])))
    lines = ["media-dedup social-stamp scan %s" % dt.date.today().isoformat(), "",
             "videos scanned : %d" % len(scanned),
             "  confirmed    : %d  (wordmark in >=2 frames at/below the measured cut)" % counts["confirmed"],
             "  likely       : %d  (single frame/uncertain band, experimental, or metadata only)" % counts["likely"],
             "  left out     : %d  (no-camera-tags alone, no independent signal)" % left_out,
             "per network    : %s" % (net_line or "(none)"),
             "supported      : %s" % ", ".join(supported),
             "experimental   : %s" % (", ".join(experimental) or "(none)"),
             "name-only      : %s" % (", ".join(name_only) or "(none)"),
             "skipped        : %d" % len(skipped), ""]
    if not find_rect_ok:
        lines.append("WARNING: ffmpeg find_rect filter is missing (GPL build required): "
                     "wordmark search skipped; fell back to shape/contrast "
                     "detection, so nothing can be `confirmed` (likely at most). "
                     "See doctor row ffmpeg-find_rect.")
    if a["no_pixel"]:
        lines.append("WARNING: --no-pixel: nothing can be `confirmed` (pixel stage skipped).")
    if versions.get("tesseract") == "missing":
        lines.append("NOTE: tesseract not installed: optional OCR corroboration "
                     "skipped (wordmark pixel detection still works).")
    if unmatched:
        lines.append("exclude-list unmatched: %d (entries matching nothing, "
                     "never silently ignored)" % len(unmatched))
    tt_line = ml.takeout_trash_line(trash_info)
    if tt_line:
        lines.append(tt_line)
    system_line = ml.system_dir_line(system_info)
    if system_line:
        lines.append(system_line)
    for reason in sorted({r for _, r in skipped}):
        lines.append("  - %s: %d" % (reason, sum(1 for _, r in skipped if r == reason)))
    lines += ["Pixel wordmarks were measured on synthetic fixtures and the owner's "
              "samples (see tests/test_social_stamp.py and references/social_stamps.json);",
              "real stamps vary more, so treat this as a screening aid: expect misses,",
              "review every row before applying. Only `supported` networks can confirm;",
              "`experimental`/`name-only` entries never confirm, and editor/screen-recording",
              "labels never confirm. Nothing was changed in the scanned folders.",
              "Review social_review.csv, then decide."]
    with open(os.path.join(out, "summary.txt"), "w", encoding="utf-8") as fh:
        fh.write("\n".join(lines) + "\n")
    if cache is not None:
        try:
            line = ("content cache: exiftool %d hits %d misses, probe %d hits %d misses"
                    % (cache.hits("exiftool"), cache.misses("exiftool"),
                       cache.hits("probe"), cache.misses("probe")))
        except Exception:
            line = ""
        if line:
            print(line, file=sys.stderr)
        cache.close()
    print("\n".join(lines))
    print("plan: %s/social_plan.json  review: %s/social_review.csv" % (out, out))
    return 0


if __name__ == "__main__":
    sys.exit(main())
