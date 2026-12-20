#!/usr/bin/env python3
"""Find videos with a burned-in social-network stamp (issue #263). READ-ONLY.

Usage:
  python3 -I social_scan.py ROOT [ROOT ...] --out PLAN_DIR [--min-age MIN]
      [--quarantine DIR] [--reference DIR ...] [--no-pixel] [--ocr auto|on|off]
      [--exclude-list FILE]

Layers (see scripts/social_stamp.py and references/social_stamps.json):
  1. downloader filename patterns + container metadata (ffprobe/exiftool, no
     decode) -> cheap candidate signals. Alone they only ever reach `likely`.
  2. pixel analysis on sampled frames: only the catalog `position` regions
     plus the last end-card seconds. A persistent overlay, a stamp that moves
     corners, or a dark outro with a centered block -> `confirmed`, but only
     with a *verified* catalog platform (unverified entries, and movement
     with no verified platform, cap at `likely` until the read-only audit
     the catalog note promises happens).
  3. nothing found -> the file is not listed at all.

Outputs in PLAN_DIR: social_plan.json (per-file AND per-sidecar
size/mtime_ns/SHA-256 manifest for the apply-time stale-plan check, scan
options, tool versions),
social_review.csv ([path,label,group,tier,action,reason,evidence]: the
media-dedup review_ui profile reads it directly, labels are approve/reject),
summary.txt (counts only, no file names).

Nothing is moved here - social_apply.py does that after review. OCR (tesseract)
is optional corroboration: --ocr auto (default) uses it when installed and
silently falls back to shape/contrast detection otherwise.
"""
import csv
import datetime as dt
import hashlib
import json
import os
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
             "_duplicados", "_revisar", QUARANTINE}

REVIEW_HEADER = ["path", "label", "group", "tier", "action", "reason", "evidence"]


def parse_args(argv):
    a = {"roots": [], "out": None, "min_age": 10.0, "quarantine": None, "ref": [],
         "no_pixel": False, "ocr": "auto", "exclude_list": None}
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
        if x == "--ocr":
            if argv[i + 1] not in ("auto", "on", "off"):
                sys.exit("--ocr must be auto|on|off")
            a["ocr"] = argv[i + 1]; i += 2; continue
        if x == "--exclude-list":
            a["exclude_list"] = argv[i + 1]; i += 2; continue
        if x.startswith("--"):
            sys.exit("unknown option %s\n\n%s" % (x, __doc__))
        a["roots"].append(os.path.abspath(x)); i += 1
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
    """(width, height, duration, encoder_blob). Missing pieces are None/""."""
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
        try:
            p = subprocess.run([bin, "-version"] if bin != "exiftool" else [bin, "-ver"],
                               capture_output=True, text=True, errors="replace",
                               timeout=30, stdin=subprocess.DEVNULL)
            first = (p.stdout or "").strip().splitlines()
            out[bin] = first[0][:120] if first and p.returncode == 0 else "missing"
        except (OSError, subprocess.TimeoutExpired):
            out[bin] = "missing"
    return out


def walk_videos(roots, quarantine, min_age_s, refs=(), exclude=()):
    """Yield (path, skip_reason|None); placeholders are never read (P1).

    Mirrors the media-dedup walk guards through the shared medialib helpers:
    symlinked/junction roots are not scanned, `*.photoslibrary` trees are
    pruned whole (export originals first), symlinked folders and Windows
    junctions/mount points are recorded but never descended into, directory
    loops/aliases (same identity) are visited once, the custom --quarantine
    subtree is pruned, and reference folders are reported but never listed
    (their files can never be quarantined). Files on the --exclude-list
    (repair-first) are held out with EXCLUDE_LIST_REASON.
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
                if _t.time() - st.st_mtime < min_age_s:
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
    versions = tool_versions()
    if a["ocr"] == "on" and versions.get("tesseract") == "missing":
        print("WARNING: --ocr on but tesseract is not installed: "
              "shape/contrast detection only (see requirements.tsv tesseract)")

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
    for p, why in walk_videos(a["roots"], qroot, a["min_age"] * 60, a["ref"],
                              exclude_set):
        walked_all.append(p)
        if why:
            skipped.append((p, why))
        else:
            todo.append(p)
    scanned = todo
    unmatched = ml.find_unmatched_excludes(exclude_src, walked_all) \
        if exclude_src else []

    meta = {}
    if shutil.which("exiftool") and scanned:
        try:
            meta = ml.exiftool_json(scanned)
        except RuntimeError as exc:
            sys.exit(str(exc))

    files, counts = [], {"confirmed": 0, "likely": 0}
    for path in scanned:
        if has_still_partner(path):
            skipped.append((path, "possible Live partner (same-stem still), left alone"))
            continue
        w, h, dur, encoder = ffprobe_info(path)
        m = meta.get(os.path.abspath(path), {})
        fn_hits = stamp.filename_signals(os.path.basename(path), catalog)
        # NOTE: no_camera/app_res are read from the RAW exiftool row only. A
        # failed exiftool read yields {} (falsy) so no_camera stays off; the
        # ffprobe encoder tag is merged afterwards and never masks a failure.
        ms = stamp.metadata_signals(m, w or 0, h or 0, catalog)
        if encoder and not ms["encoder"]:
            for s in catalog.get("metadata_hints", {}).get("encoder_substrings", []):
                if s and s in encoder:
                    ms["encoder"].append(s)
        pixel_hits, corners = [], []
        end_card = False
        ocr_plat = None
        candidate = bool(fn_hits or ms["encoder"] or ms["app_res"] or ms["no_camera"])
        if candidate and not a["no_pixel"] and (w and h):
            times = stamp.sample_times(dur)
            frames = stamp.extract_gray(path, times)
            for t, fw, fh, px in frames:
                scores = stamp.analyze_frame(px, fw, fh)
                hit_here = [name for name, sc in scores.items() if stamp.region_hit(sc)]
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
            "pixel_hits": sorted(pixel_hits), "corners": corners,
            "end_card": end_card, "filename": fn_hits, "encoder": ms["encoder"],
            "app_res": ms["app_res"], "no_camera": ms["no_camera"],
            "ocr_platform": ocr_plat,
            "verified_platforms": sorted(stamp.verified_platforms(catalog))})
        if tier == "none":
            continue
        try:
            st = os.stat(path)
            digest = sha256(path)
        except OSError:
            skipped.append((path, "vanished during the scan"))
            continue
        side_entries, side_why = sidecar_manifest(path)
        if side_why:
            skipped.append((path, side_why))
            continue
        counts[tier] += 1
        files.append({
            "path": os.path.abspath(path), "size": st.st_size,
            "mtime_ns": st.st_mtime_ns, "sha256": digest,
            "tier": tier, "platform": platform,
            "action": "quarantine" if tier == "confirmed" else "review",
            "reason": reason, "evidence": "; ".join(evidence),
            "sidecars": side_entries,
            "width": w, "height": h, "duration": dur,
        })

    files.sort(key=lambda f: ({"confirmed": 0, "likely": 1}[f["tier"]], f["path"]))
    with open(os.path.join(out, "social_plan.json"), "w", encoding="utf-8") as fh:
        json.dump({"version": PLAN_VERSION, "created": dt.datetime.now().isoformat(timespec="seconds"),
                   "catalog_version": catalog["version"],
                   "roots": [os.path.abspath(r) for r in a["roots"]],
                   "quarantine": qroot,
                   "options": {"min_age": a["min_age"], "no_pixel": a["no_pixel"], "ocr": a["ocr"],
                               "reference": [os.path.abspath(r) for r in a["ref"]],
                               "exclude_list": exclude_src,
                               "exclude_list_unmatched": unmatched},
                   "tool_versions": versions,
                   "files": files}, fh, indent=1, sort_keys=True)
    with open(os.path.join(out, "social_review.csv"), "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(REVIEW_HEADER)
        for f in files:
            w.writerow([f["path"], "", f["platform"], f["tier"], f["action"],
                        f["reason"], f["evidence"]])
    lines = ["media-dedup social-stamp scan %s" % dt.date.today().isoformat(), "",
             "videos scanned : %d" % len(scanned),
             "  confirmed    : %d  (pixel evidence + verified platform signal)" % counts["confirmed"],
             "  likely       : %d  (metadata/filename only, or unknown-origin mark)" % counts["likely"],
             "skipped        : %d" % len(skipped), ""]
    if unmatched:
        lines.append("exclude-list unmatched: %d (entries matching nothing, "
                     "never silently ignored)" % len(unmatched))
    if a["no_pixel"]:
        lines.append("WARNING: --no-pixel: nothing can be `confirmed` (pixel stage skipped).")
    if versions.get("tesseract") == "missing":
        lines.append("NOTE: tesseract not installed: platform names come from "
                     "filenames/metadata only (requirements.tsv `tesseract`).")
    for reason in sorted({r for _, r in skipped}):
        lines.append("  - %s: %d" % (reason, sum(1 for _, r in skipped if r == reason)))
    lines += ["Pixel bars were tuned on synthetic fixtures (see tests/test_social_stamp.py);",
              "real stamps vary more, so treat this as a screening aid: expect misses,",
              "review every row before applying. `unverified` catalog entries need a",
              "read-only audit on real samples before they can confirm.",
              "Nothing was changed in the scanned folders. Review social_review.csv, then decide."]
    with open(os.path.join(out, "summary.txt"), "w", encoding="utf-8") as fh:
        fh.write("\n".join(lines) + "\n")
    print("\n".join(lines))
    print("plan: %s/social_plan.json  review: %s/social_review.csv" % (out, out))
    return 0


if __name__ == "__main__":
    sys.exit(main())
