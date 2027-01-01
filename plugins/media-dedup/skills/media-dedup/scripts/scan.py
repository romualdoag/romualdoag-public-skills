#!/usr/bin/env python3
"""Find duplicate photos/videos by CONTENT, not by name. READ-ONLY.

Usage:
  python3 -I scan.py ROOT [ROOT ...] --out PLAN_DIR [--reference DIR ...]
                     [--cache FILE] [--jobs N] [--min-age MIN] [--exact-only]
                     [--no-thumbs] [--min-size BYTES] [--quarantine DIR]
                     [--incremental] [--since AGE|DATE] [--state-file FILE]
                     [--exclude-list FILE] [--related-detail full|series]
  (--workers N is a deprecated alias of --jobs N.)

Walk notes: symlinks and Windows directory junctions/mount-point reparse points
(files and folders) are never followed (a linked/junction scan root is refused),
only regular files are compared, and each directory identity is visited once
(loop/bind-alias guard). The same physical file reached by two paths (junction,
admin share, subst, bind mount, hard link) is one unit: extra paths are
reported as aliases, never as duplicates of themselves (hard links included -
both names stay). OneDrive/CloudFiles placeholders are not junctions and still
wait at the whole-unit gate. Empty (0-byte) files are only listed as skipped,
and a previous custom --quarantine DIR can be excluded with that same flag (the
default _duplicados/ is always skipped). Missing scan folders are refused (a
typo'd --reference must never silently drop protection).

--exclude-list FILE: hold back the listed files' WHOLE capture units (one path per
line, `#` comments and blank lines ignored, or a CSV with a `path` column such as
media-consolidate's repair-list.csv or the review UI's keep.csv). A listed file
holds back its still + Live video + sidecars together (same whole-unit rule as
min-age and placeholders, never just the listed file). Listed files are reported
with the reason and counted in summary.txt; entries matching nothing are reported
as `exclude_list_unmatched` (plan + summary).

--cache: shared content cache (default: the user cache dir file from
  medialib.default_cache_path(); pass "" to disable). File paths with sizes,
  SHA-256/partial hashes, perceptual features and exiftool rows (dates, GPS when
  present) - no media bytes. A young file or a cloud placeholder is never
  stored, and holds back its WHOLE capture unit (still + Live video + sidecars):
  the unit waits together instead of being split across runs.

Tiers:
  exact    identical bytes (size -> partial hash -> SHA-256)
  same     the same picture/video in another file (re-encoded, resized, HEIC vs
           JPEG, rotated by EXIF): same aspect ratio, pHash distance <= 6 and EVERY
           tile of an 8x8 grid matching in colour, without a tonal shift, at a
           common size (long side <= 512 px, <= half the smaller file), and no local
           detail difference at the smaller file's native size (same-template documents
           with other digits fail here); videos: same duration (+-1 %), pHash frame set, EVERY
           verification point 10..90 % matching at one common time offset, and the
           decoded audio matching (or both silent/without audio).
  related  similar but NOT the same (bursts, edits, crops, filters, HDR/normal,
           trimmed videos) - reported only, never moved.

Groups are not transitive (card D13): a file joins a group only when it is verified same
DIRECTLY with the keeper and with every other member (A~B and B~C with A != C never puts A
and C together); a same pair left out this way is listed as related.

In every exact/same group one keeper is chosen (see keeper_compare): outside the
Google Takeout trash folder > reference folder > most pixels > bit depth > camera
original (not re-encoded) > capture date present > codec class (real file type,
not the extension) > bitrate/size (same codec only) > Live Photo > richer
metadata (sidecar contents count) > older capture date > clean file name (no
duplicate counter) > lexicographic path. A Google Takeout trash folder
(`Takeout/Google Fotos/Lixeira` or `Google Photos/Trash`, localized) is skipped
by default and counted in the summary; `--include-takeout-trash` scans it (and
then a copy outside the trash always wins keeper over a trash copy). Output is
deterministic (sorted, sort_keys); each loser records why it lost.

Outputs in PLAN_DIR: plan.json, report.csv, report.html (+ thumbs/), summary.txt.
report.csv related rows carry `category` (stable code: chained_same,
edited_or_reencoded, similar_picture, different_framing,
same_scenes_diff_length, video_looks_alike, other, separate_shot_burst) and
`partner_path`; `evidence` stays the evidence column. Related rows are ordered
by actionability (chained "looks the same" first, bursts/retakes last) while
plan.json keeps its risk order and every record. summary.txt counts rows and
pairs by category plus the actionable count (excludes separate_shot_burst) and
series.
`--related-detail series` collapses each related series to one representative
row in report.csv (series pair/file counts in reason/evidence); plan.json and
report.html stay complete. Default `full` keeps one row per related record.
units.jsonl is the incremental resume journal: every finished capture unit
appends its perceptual fingerprint (fsync per batch), so a killed run keeps
its progress - rerun the same command to resume. Nothing is moved here -
apply.py does that after approval.

Incremental (issue #205): `--incremental` recomputes fingerprints only for
new/modified units - everything else reuses the journal above and the shared
content cache. Outputs stay complete (same plan.json/report.* as a full
run); the run additionally records `scan_options: incremental`
{mode/since/reused/processed}, a summary line, and the state pointer in
PLAN_DIR/scan-state.json (or --state-file). `--since 7d|2026-11-01|
1700000000` bounds the rescan: journal hits with any member newer than the
cutoff are recomputed, older hits stay reused. New paths are always hashed
even when their mtime predates the pointer (Takeout extraction preserves old
dates: the journal seen-set, not the mtime, decides "new"). Full scans stay
the default: without --incremental nothing changes (no state file, no new
scan options, byte-identical outputs).
"""
import bisect
import concurrent.futures as cf
import csv
import datetime as dt
import hashlib
import html
import json
import os
import re
import signal
import sqlite3
import stat
import subprocess
import sys
import time
from collections import defaultdict

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import medialib as ml  # noqa: E402
import simlib as sl  # noqa: E402

try:
    from concurrent.futures.process import BrokenProcessPool as _BrokenPool
except ImportError:  # pragma: no cover - very old Pythons
    _BrokenPool = ()

CACHE_VERSION = 6  # 4: two-stage decode (exact chroma), 9 video pHash points; 5: video durations; 6: HEIF primary item/Tile Grid + irot/Exif orientation decode
#                    exiftool could not parse (MKV on exiftool 13.25) were 0 -> cached pHashes all frame 0
# Verdict cache version: coupled to CACHE_VERSION and to every threshold that feeds a
# verdict, so a threshold bump or fingerprint change can never serve stale verdicts.
# The trailing fullid marker is the P6 file-identity discipline: verdict keys carry
# realpath+size+mtime_ns+ctime_ns+inode+dev (not path+size+mtime), and a row is only
# stored when the files still match the key after the decode (stat-before/stat-after).
# A failed decode (None) is NEVER cached: a missing decoder or transient error must be
# retried on the next run, not replayed forever. The audio marker moves with the
# audio-verdict semantics: au1 treated an undecodable audio stream as silence (SAME),
# au2 reports AUDIO_UNKNOWN instead (never SAME), so pre-#266 SAME rows must expire.
VERDICT_VERSION = (f"{CACHE_VERSION}:ph{sl.SAME_PHASH}:loc{sl.LOCAL_MAX}:"
                   f"inf{sl.INFORMATIVE_STD}:au2:"
                   f"meanD{sl.SAME_MEAN_DARK}:al1:fullid1")
FEATURE_CHUNK = 256    # feature tasks per process-pool batch (bounded memory, periodic cache commit)
VERIFY_CHUNK = 512     # image/video verification pairs per process-pool batch
META_CHUNK = 500       # metadata exiftool paths per progress batch (same as the medialib chunk)
SKIP_DIRS = {".git", "@eaDir", ".Trash", ".Trashes", ".Spotlight-V100", ".fseventsd",
             "_duplicados", "_revisar", "_social_stamp", "_declutter", "_sensivel",
             "media-repair-backup"}
IMAGE_EXT = ml.MEDIA_EXT - ml.VIDEO_EXT

# Live-partner pairing guard (card D16; organize E1a/E1c, convert N4b): a same-stem
# video is the still's motion part only with positive evidence - an equal Apple
# ContentIdentifier on both sides, or (neither side carries one and) a short known
# duration (<= LIVE_MAX_S) with exactly one still and one video sharing the stem.
# Anything else (long or unknown duration, several stills or videos on the stem,
# a one-sided or mismatched ID) stays a unit of its own: ambiguity attaches
# nothing (P4), so an unrelated video is never quarantined with a still (A01).
LIVE_MAX_S = 4.5  # s, Takeout Live/motion part ceiling (same evidence convert N4b uses)


# ------------------------------------------------------------------ args / walk
def parse_args(argv):
    a = {"roots": [], "out": None, "ref": [], "cache": ml.default_cache_path(),
         "workers": os.cpu_count() or 4,
         "min_age": 10.0, "exact_only": False, "thumbs": True, "min_size": 0, "quarantine": None,
         "incremental": False, "since": None, "state_file": None, "exclude_list": None,
         "include_takeout_trash": False, "related_detail": "full"}
    jobs = workers_flag = None
    i = 0
    while i < len(argv):
        x = argv[i]
        if x in ("-h", "--help"):
            print(__doc__)
            sys.exit(0)
        if x == "--out":
            a["out"] = argv[i + 1]; i += 2; continue
        if x == "--reference":
            i += 1
            while i < len(argv) and not argv[i].startswith("--"):
                a["ref"].append(os.path.abspath(argv[i])); i += 1
            continue
        if x == "--cache":
            a["cache"] = argv[i + 1]; i += 2; continue
        if x == "--jobs":
            jobs = int(argv[i + 1]); i += 2; continue
        if x == "--workers":  # deprecated alias of --jobs (same process pool)
            workers_flag = int(argv[i + 1]); i += 2; continue
        if x == "--min-age":
            a["min_age"] = float(argv[i + 1]); i += 2; continue
        if x == "--min-size":
            a["min_size"] = max(0, int(argv[i + 1])); i += 2; continue
        if x == "--quarantine":
            a["quarantine"] = os.path.abspath(argv[i + 1]); i += 2; continue
        if x == "--incremental":
            a["incremental"] = True; i += 1; continue
        if x == "--since":
            a["since"] = argv[i + 1]; a["incremental"] = True; i += 2; continue
        if x == "--state-file":
            a["state_file"] = argv[i + 1]; a["incremental"] = True; i += 2; continue
        if x == "--exclude-list":
            a["exclude_list"] = argv[i + 1]; i += 2; continue
        if x == "--related-detail":
            a["related_detail"] = argv[i + 1]; i += 2; continue
        if x.startswith("--related-detail="):
            a["related_detail"] = x.split("=", 1)[1]; i += 1; continue
        if x == "--exact-only":
            a["exact_only"] = True
        elif x == "--include-takeout-trash":
            a["include_takeout_trash"] = True
        elif x == "--no-thumbs":
            a["thumbs"] = False
        elif x.startswith("--"):
            sys.exit(f"unknown option {x}")
        else:
            a["roots"].append(os.path.abspath(x))
        i += 1
    if jobs is not None and workers_flag is not None and jobs != workers_flag:
        sys.exit("--jobs and --workers disagree (deprecated alias): give one value")
    if jobs is not None:
        a["workers"] = jobs
    elif workers_flag is not None:
        a["workers"] = workers_flag
    if a["workers"] < 1:
        sys.exit("--jobs/--workers must be >= 1")
    if a["related_detail"] not in ("full", "series"):
        sys.exit("--related-detail must be full or series")
    if not a["roots"] or not a["out"]:
        print(__doc__)
        sys.exit(2)
    a["roots"] += [r for r in a["ref"] if r not in a["roots"]]
    return a


def walk(roots, min_age=None, min_size=0, exclude=(), include_takeout_trash=False,
         trash_dirs=None, system_dirs=None):
    """Hardened walk: symlinks and Windows junctions/mount-point reparse points
    are never followed (a linked/junction scan root is skipped), only regular
    non-empty files are listed (plus --min-size / --quarantine exclusion), and
    each directory identity is visited once per root (loop/bind-alias guard).
    A Google Takeout trash folder is pruned (recorded in `trash_dirs`) unless
    `include_takeout_trash` is true. System/recycle/snapshot folders are always
    pruned (recorded in `system_dirs`) and reported as skipped (#646).
    Freshness (min_age) and cloud placeholders are NOT decided here: they wait
    for the WHOLE capture unit gate after build_units (see main), so a young
    Live video or sidecar still holds back its still - never just itself.
    min_age is accepted for compatibility and ignored."""
    # realpath (not abspath): a relative root and a symlinked parent must still match
    # an excluded dir spelled differently (e.g. /var/... vs /private/var/...).
    excl = [os.path.realpath(e) for e in exclude]
    files, skipped = [], []
    t0 = time.monotonic()
    _progress("walk", 0, phase="1/8", t0=t0, force=True)
    for root in roots:
        if ml.is_in_photos_library(root):
            sys.exit(f"refusing to scan inside a Photos library: {root} (export originals first)")
        kind = ml.link_kind_at(root)
        if kind:
            skipped.append((root, f"{kind} (not followed: scan the target folder instead)"))
            continue
        rr = os.path.realpath(root)
        if any(ml.path_inside(rr, e) for e in excl):
            skipped.append((root, "inside --quarantine (scan output, not media)"))
            continue

        def skip_dir(sub, full):
            rf = os.path.realpath(full)
            if any(ml.path_inside(rf, e) for e in excl):
                skipped.append((full, "inside --quarantine (scan output, not media)"))
                return True
            if ml.is_system_dir_name(sub):
                if system_dirs is not None:
                    system_dirs.append({
                        "path": full, "name": sub,
                        "files": ml.count_dir_files(full, ml.MEDIA_EXT)})
                skipped.append((full, ml.SYSTEM_DIR_REASON))
                return True
            if ml.is_takeout_trash_dir(full, root):
                if trash_dirs is not None:
                    trash_dirs.append({
                        "path": full, "name": sub,
                        "files": ml.count_takeout_trash_files(full, ml.MEDIA_EXT)})
                return not include_takeout_trash
            return (sub in SKIP_DIRS or sub.startswith(".")
                    or sub.lower().endswith(".photoslibrary"))

        def on_prune(full, why):
            if why == "symlink":
                skipped.append((full, "symlinked folder (not descended into)"))
            elif why == "junction":
                skipped.append((full, "junction/mount point (not descended into)"))
            else:
                skipped.append((full, "directory already visited (loop or alias, "
                                      "not descended into)"))

        for d, dirs, fs in ml.walk_dirs(root, skip_dir=skip_dir, on_prune=on_prune):
            _check_interrupted()
            # rd resolves a symlinked ancestor once per directory, so the per-file
            # exclusion check below is a lexical join (no stat storm on big trees).
            rd = os.path.realpath(d)
            for f in sorted(fs):
                _check_interrupted()
                if f.startswith("."):
                    continue
                p = os.path.join(d, f)
                rp = rd + os.sep + f
                if any(ml.path_inside(rp, e) for e in excl):
                    skipped.append((p, "inside --quarantine (scan output, not media)"))
                    continue
                # One lstat (never follows): a symlink can never pass as a regular file,
                # and there is no islink-then-stat window for a swap attack.
                try:
                    st = os.lstat(p)
                except OSError:
                    skipped.append((p, "unreadable or vanished during the scan"))
                    continue
                kind = ml.link_kind(st)
                if kind:
                    skipped.append((p, f"{kind} (not followed: scan the target folder instead)"))
                    continue
                if not stat.S_ISREG(st.st_mode):
                    skipped.append((p, "not a regular file (fifo, socket or device: nothing to compare)"))
                    continue
                if st.st_size == 0:
                    skipped.append((p, "empty file (0 bytes, nothing to compare)"))
                    continue
                if min_size and st.st_size < min_size:
                    skipped.append((p, f"smaller than --min-size {min_size} bytes"))
                    continue
                files.append((root, p, st.st_size, st.st_mtime))
            _progress("walk", len(files), phase="1/8", t0=t0)
    _progress("walk", len(files), len(files), phase="1/8", t0=t0, force=True)
    return files, skipped


def ext(p):
    return os.path.splitext(p)[1].lower().lstrip(".")


def _sidecar_names(known, low, b, st):
    """On-disk sidecar basenames for stem `st` / file `b`, in candidate order.

    Exact match first, else a case-insensitive (NFC) hit for mixed-case
    extensions (e.g. `.Xmp`); each call returns each file at most once, never
    attaching the same file twice within one call. Cross-unit ownership is
    enforced by the callers: build_units claims a name only for the first main
    carrying it, guard_live_units passes a stem no on-disk file can equal so
    the split video gets only its file-level names ({video}.xmp/{video}.XMP +
    its Takeout JSON), never the still's stem-level edits. `known` holds exact
    on-disk names (a set or dict), `low` maps nfc(name).lower() -> exact
    on-disk name. Callers needing "claimed once across MANY mains"
    (build_units' per-stem loop) must ALSO dedupe the call results against
    each other: _sidecar_names alone cannot see the other call. Rationale: on
    case-sensitive filesystems two DIFFERENT mains can legitimately request
    the same lowercase key (M2: photo.JPG + PHOTO.jpg -> PHOTO.xmp); without
    the caller's claimed-set the second call re-attaches it and the file ends
    up owned twice.
    """
    out, seen = [], set()
    for c in (f"{b}.xmp", f"{b}.XMP", f"{st}.xmp", f"{st}.XMP",
              f"{st}.aae", f"{st}.AAE"):
        name = c if c in known else None
        if name is None:
            cand = low.get(ml.nfc(c).lower())
            # Lowercase fallback only when CAND is this file's name modulo
            # ASCII case (same length: M.jpg -> M.Xmp). A longer foreign
            # sidecar (M2: photo.JPG vs PHOTO.jpg.xmp) also lowercases equal
            # but is never claimed here; it resolves through its own owner's
            # exact candidate instead. Stem candidates keep the plain fallback
            # (their name cannot contain another file's basename + ".xmp").
            if cand is None:
                continue
            if c.startswith(b + "."):
                # Per-file fallback only for a case-variant of THIS file's own
                # sidecar: drop the trailing ".xmp" (4 chars, either case) and
                # require it to equal THIS basename modulo case.
                # M.jpg -> M.Xmp passes ("m.jpg" == "m.jpg"); a foreign file
                # (M2: photo.JPG vs PHOTO.jpg.xmp) fails ("photo.jpg" !=
                # "photo.jpg" with the other file's ".jpg" still inside).
                if ml.nfc(cand[:-4]).lower() != ml.nfc(b).lower():
                    continue
            name = cand
        if name in seen:
            continue
        seen.add(name)
        out.append(name)
    return out


def _same_bytes(paths):
    """True when every existing file in `paths` has identical SHA-256 bytes.

    A cloud placeholder is never read (touching one would trigger the
    download): any placeholder in `paths` reports False, so the claim is
    left ambiguous (P4) instead of downloading the sidecar during the claim
    phase, which runs BEFORE the whole-unit gate."""
    for p in paths:
        try:
            st = os.stat(p)
        except OSError:
            return False
        if ml.is_placeholder(p, st):
            return False
    digest = None
    for p in paths:
        h = hashlib.sha256()
        try:
            with open(p, "rb") as f:
                for chunk in iter(lambda: f.read(1 << 20), b""):
                    h.update(chunk)
        except OSError:
            return False
        if digest is None:
            digest = h.hexdigest()
        elif h.hexdigest() != digest:
            return False
    return digest is not None


def claim_cross_part_takeouts(units, names_by_dir, dir_key, claimed, precomp):
    """A photo's .json is often in the sibling Takeout part (another `Takeout *` zip
    extracted next to this one). Settle every still-needy unit in a fixed order so a
    filename match always beats a sidecar-`title` fallback for the same unit:

      1. cross-part NAME: units with no sidecar try the still-unclaimed jsons of
         folders sharing their album key, by file name (one lookup per folder and
         basename over a precomputed index, not needy x sidecars);
      2. own-folder TITLE: the sidecar FILE name carries no usable name (cut past
         recognition), so fall back to the sidecar `title` field, still in the
         media's own folder. Exactly one title twin attaches (P4);
      3. cross-part TITLE: same fallback in the sibling parts; a title claimed by
         several units attaches to nobody (P4).

    A json claimed by several units goes to the one whose full name it carries,
    else to nobody; a unit matching several jsons takes them only when every copy
    is byte-identical (overlapping extracts: all copies travel with the unit),
    else nothing (P4). Every attached sidecar lands in `claimed`, so one sidecar
    never serves two files. Returns {cross_matched, cross_ambiguous,
    own_title_matched}: P4 skips are reported, not silently dropped."""
    stats = {"cross_matched": 0, "cross_ambiguous": 0, "own_title_matched": 0}
    titles = {}
    t0 = time.monotonic()
    _progress("takeout claims", 0, phase="1/8", t0=t0, force=True)
    n_claim_steps = 0

    def title_of(d, n):
        if (d, n) not in titles:
            titles[(d, n)] = ml.read_takeout_title(os.path.join(d, n))
        return titles[(d, n)]

    def attach(upath, keys):
        u = by_path[upath]
        for od, tj in keys:
            u["sidecars"].append(os.path.join(od, tj))
            claimed.add((od, tj))
        u["takeout"] = os.path.join(*keys[0])

    by_path = {u["path"]: u for u in units}
    by_key = defaultdict(list)
    for d, k in dir_key.items():
        if k is not None:
            by_key[k].append(d)
    json_names = {d: sorted(n for n in names if n.lower().endswith(".json"))
                  for d, names in names_by_dir.items()}

    def settle_name(per_unit):
        for upath, keys in sorted(per_unit.items()):
            keys = sorted(set(keys))
            if any(k in claimed for k in keys):
                continue
            u = by_path[upath]
            if u.get("takeout"):
                continue
            if len(keys) > 1 and not _same_bytes([os.path.join(d, n) for d, n in keys]):
                stats["cross_ambiguous"] += 1
                continue
            attach(upath, keys)
            stats["cross_matched"] += 1

    # phase 1: cross-part NAME matches
    if by_key:
        needy = sorted((u for u in units
                        if not u.get("takeout") and dir_key.get(os.path.dirname(u["path"])) is not None),
                       key=lambda u: os.path.normpath(u["path"]))
        for key in sorted(by_key):
            n_claim_steps += 1
            _progress("takeout claims", n_claim_steps, phase="1/8", t0=t0)
            ods = sorted(by_key[key])
            by_base = defaultdict(list)
            for u in needy:
                if dir_key.get(os.path.dirname(u["path"])) == key:
                    by_base[os.path.basename(u["path"])].append(u["path"])
            if not by_base:
                continue
            claims = defaultdict(list)  # (dir, json name) -> [unit path]
            for od in ods:
                skip = {n for (dd, n) in claimed if dd == od}
                pre = precomp.get(od)
                if pre is None:
                    continue
                for b in sorted(by_base):
                    paths = [p for p in by_base[b] if os.path.dirname(p) != od]
                    if not paths:
                        continue
                    tj = ml.takeout_json_for_precomputed(paths[0], pre, skip)
                    if tj:
                        claims[(od, tj)].extend(paths)
            per_unit = defaultdict(list)  # unit path -> [(dir, json)]
            for (od, tj), paths in sorted(claims.items()):
                for upath in ml.takeout_resolve_claims({tj: sorted(set(paths))}):
                    per_unit[upath].append((od, tj))
                # shared claims the name-carry rule cannot settle stay without a json (P4)
            settle_name(per_unit)

    # phase 2: own-folder TITLE fallback for units still without a sidecar
    units_by_dir = defaultdict(list)
    for u in units:
        if not u.get("takeout"):
            units_by_dir[os.path.dirname(u["path"])].append(u)
    for d in sorted(units_by_dir):
        n_claim_steps += 1
        _progress("takeout claims", n_claim_steps, phase="1/8", t0=t0)
        claims = defaultdict(list)  # json name -> [unit path]
        for u in units_by_dir[d]:
            b = os.path.basename(u["path"])
            tjs = [n for n in json_names.get(d, [])
                   if (d, n) not in claimed and ml.takeout_title_matches(b, title_of(d, n))]
            if len(tjs) == 1:
                claims[tjs[0]].append(u["path"])
        for tj, paths in sorted(claims.items()):
            if (d, tj) in claimed:
                continue
            paths = sorted(set(paths))
            if len(paths) == 1 and not by_path[paths[0]].get("takeout"):
                attach(paths[0], [(d, tj)])
                stats["own_title_matched"] += 1
            # several units sharing one title twin attach to nobody (P4)

    # phase 3: cross-part TITLE fallback for units still without a sidecar
    if by_key:
        needy = sorted((u for u in units
                        if not u.get("takeout") and dir_key.get(os.path.dirname(u["path"])) is not None),
                       key=lambda u: os.path.normpath(u["path"]))
        if needy:
            needy_by_fold = defaultdict(list)
            for u in needy:
                needy_by_fold[ml._takeout_fold(os.path.basename(u["path"]))].append(u)
            claims = defaultdict(list)  # (dir, json name) -> [unit path]
            for key in sorted(by_key):
                n_claim_steps += 1
                _progress("takeout claims", n_claim_steps, phase="1/8", t0=t0)
                ods = sorted(by_key[key])
                for od in ods:
                    for n in json_names.get(od, []):
                        if (od, n) in claimed:
                            continue
                        t = title_of(od, n)
                        if not t:
                            continue
                        for u in needy_by_fold.get(ml._takeout_fold(t), []):
                            ud = os.path.dirname(u["path"])
                            if ud == od or dir_key.get(ud) != key:
                                continue
                            if u.get("takeout"):
                                continue
                            claims[(od, n)].append(u["path"])
            per_unit = defaultdict(list)
            for (od, n), paths in sorted(claims.items()):
                paths = sorted(set(paths))
                if (od, n) in claimed:
                    continue
                if len(paths) == 1:
                    per_unit[paths[0]].append((od, n))
                else:
                    stats["cross_ambiguous"] += 1
            settle_name(per_unit)
    _progress("takeout claims", n_claim_steps, n_claim_steps, phase="1/8", t0=t0, force=True)
    return stats


def build_units(files):
    """A unit = main media + its sidecars (+ the same-stem video candidate).

    Takeout .json sidecars are claimed by file name first (own folder, then sibling
    Takeout parts sharing the album-relative path below `Takeout*/`), then by the
    sidecar's `title` field (own folder first, then sibling parts). A filename match
    always beats a `title` fallback for the same unit, and a claimed sidecar is never
    reused. A json claimed by several files attaches to nobody unless it names one
    of them (P4). Returns (units, stats) with the cross-part attach/ambiguous counts.

    Every same-stem video starts attached to the first still; guard_live_units
    (once durations and ContentIdentifiers are known) splits the ones that are
    not Live motion parts back into units of their own."""
    by_dir = defaultdict(list)
    for root, p, size, mtime in files:
        by_dir[os.path.dirname(p)].append((root, p, size, mtime))
    names_by_dir = {d: [os.path.basename(p) for _, p, _, _ in items]
                    for d, items in by_dir.items()}
    dir_key = {d: ml.takeout_album_key(d) for d in by_dir}
    precomp = {d: ml.takeout_precompute(names) for d, names in names_by_dir.items()}
    claimed = set()  # (dir, json basename) already attached to a unit
    units = []
    t0 = time.monotonic()
    dirs = sorted(by_dir)
    _progress("build", 0, len(dirs), phase="1/8", t0=t0, force=True)
    for di, d in enumerate(dirs, 1):
        items = by_dir[d]
        names = names_by_dir[d]
        media = [it for it in items if ext(it[1]) in ml.MEDIA_EXT]
        side = {os.path.basename(p): p for _, p, _, _ in items
                if ext(p) in ml.SIDECAR_EXT or ml.nfc(os.path.basename(p)).lower().endswith(".xmp")}
        side_low = {ml.nfc(c).lower(): c for c in side}
        # A per-file XMP (PHOTO.jpg.xmp, STILL.mp4.xmp) describes its own
        # file's rendering, never the stem: only its owner may claim it, via
        # its exact {b}.xmp candidate. Foreign same-stem files can never take
        # it through the lowercase fallback (M2: photo.JPG -/-> PHOTO.jpg.xmp);
        # enforced in _sidecar_names + the claimed-set below.
        by_stem = defaultdict(list)
        for it in media:
            by_stem[ml.nfc(os.path.splitext(os.path.basename(it[1]))[0]).lower()].append(it)
        pend = []  # (item, xmp/aae sidecars, live extras) in deterministic order
        claims = defaultdict(list)  # json name -> [media path], name matches only
        for stem in sorted(by_stem):
            its = by_stem[stem]
            imgs = [i for i in its if ext(i[1]) in IMAGE_EXT]
            vids = [i for i in its if ext(i[1]) in ml.VIDEO_EXT]
            live = bool(imgs and vids)
            mains = imgs if live else its  # Live Photo: the still represents the pair
            claimed_side = set()  # xmp/aae file: owned at most once per stem (H1/M1/M2)
            for it in mains:
                root, p, size, mtime = it
                b = os.path.basename(p)
                st = os.path.splitext(b)[0]
                sc = []
                for n in _sidecar_names(side, side_low, b, st):
                    nl = ml.nfc(n).lower()
                    if nl in claimed_side:
                        continue  # another main already owns this exact file
                    claimed_side.add(nl)
                    sc.append(side[n])
                tj = ml.takeout_json_for_precomputed(p, precomp[d])
                if tj:
                    claims[tj].append(p)
                extra = [v[1] for v in vids] if live and it is mains[0] else []
                pend.append((it, sc, extra))
        resolved = ml.takeout_resolve_claims(claims)
        for it, sc, extra in pend:
            root, p, size, mtime = it
            tj = resolved.get(p)
            if tj:
                sc.append(os.path.join(d, tj))
                claimed.add((d, tj))
            u = {"root": root, "path": p, "size": size, "mtime": mtime,
                 "kind": "video" if ext(p) in ml.VIDEO_EXT else "image",
                 "sidecars": sc, "live": extra,
                 "takeout": os.path.join(d, tj) if tj else None}
            ident = ml.file_ident(p)  # P6: full identity for verdict keys
            if ident is not None:
                u["real"] = ident[0]
                u["mtime_ns"] = ident[2]
                u["ctime_ns"] = ident[3]
                u["ino"] = ident[4]
                u["dev"] = ident[5]
            units.append(u)
        _progress("build", di, len(dirs), phase="1/8", t0=t0)
    _progress("build", len(dirs), len(dirs), phase="1/8", t0=t0)
    stats = claim_cross_part_takeouts(units, names_by_dir, dir_key, claimed, precomp)
    return units, stats


def live_cid(m):
    """Apple ContentIdentifier (or MediaGroupUUID fallback) for Live pairing, or None."""
    v = ml.tag(m, "ContentIdentifier", "MediaGroupUUID")
    return str(v) if v not in (None, "") else None


def content_identifier(m):
    """Strict Apple ContentIdentifier (no MediaGroupUUID fallback) for same-capture."""
    v = ml.tag(m, "ContentIdentifier")
    return str(v) if v not in (None, "") else None


def live_video_duration(m, path):
    """Known video duration (s) for the Live guard, 0.0 when unknown.

    A cloud placeholder is never probed (ffprobe on one would trigger the
    download): it reports unknown, and the whole-unit gate below holds the
    unit back."""
    d = media_duration(m)
    if not d and ext(path) in ml.VIDEO_EXT and not ml.is_placeholder(path):
        d = ffprobe_duration(path)
    return d or 0.0


def should_attach_live(n_imgs, n_vids, still_cid, video_cid, video_dur):
    """True only for a unique still+video pair with Live evidence: an equal Apple
    ContentIdentifier on both sides, or (neither side carries one and) a short known
    duration (<= LIVE_MAX_S). Anything else is ambiguous and attaches nothing."""
    if n_imgs != 1 or n_vids != 1:
        return False
    if still_cid or video_cid:
        return bool(still_cid and video_cid and still_cid == video_cid)
    return bool(video_dur) and video_dur <= LIVE_MAX_S


def guard_live_units(units, meta, walked=None):
    """Split same-stem videos that are not Live motion parts into units of their own.

    build_units attaches every same-stem video to the first still before metadata is
    known. Here durations and ContentIdentifiers are known, so each candidate is
    re-checked with should_attach_live (duration + uniqueness, organize E1a/E1c):
    a rejected video becomes a unit of its own carrying only its file-level
    sidecars ({video}.xmp/{video}.XMP + its own Takeout JSON) - the still keeps
    its stem-level edits ({still}.xmp/{still}.aae) either way (P4), so a
    quarantined duplicate can never drag the keeper's adjustments with it. An
    attached video goes through os.stat first: one that vanished mid-scan -
    attached or not - fails loudly. `walked` is the set of files the walk saw
    (defaults to every media/sidecar path already on the units); a vanished
    file is silent only when the walk itself skipped it (min_age, placeholder),
    so per-folder listdir can never smuggle back an out-of-set file. Exists
    checks run BEFORE the duration/CID verdict so a vanished video can never
    pass as attached (or be judged on a stale row). Returns the number of splits.

    NOTE on `walked=None` (unit tests): the default derives the set from the
    units, so a per-file sidecar build_units already placed on a unit counts
    as walked. Videos never own sidecars at build time, so the guard's
    per-video hit uses the same rule production does: only in-walk files.
    """
    groups = defaultdict(list)
    for i, u in enumerate(units):
        groups[(os.path.dirname(u["path"]),
                ml.nfc(os.path.splitext(os.path.basename(u["path"]))[0]).lower())].append(i)
    dir_names = {}
    dir_lows = {}
    splits = 0
    newcomers = []
    t0 = time.monotonic()
    _progress("live guard", 0, len(units), phase="2/8", t0=t0, force=True)
    for gi, u in enumerate(units, 1):
        _progress("live guard", gi, len(units), phase="2/8", t0=t0)
        if not u["live"]:
            continue
        key = (os.path.dirname(u["path"]),
               ml.nfc(os.path.splitext(os.path.basename(u["path"]))[0]).lower())
        members = groups[key]
        n_imgs = sum(1 for i in members if units[i]["kind"] == "image")
        attached = list(u["live"])
        n_vids = len(attached) + sum(1 for i in members if units[i]["kind"] == "video")
        still_cid = live_cid(meta.get(os.path.abspath(u["path"]), {}))
        if walked is None:
            walked = set()
            for x in units:
                walked.add(os.path.abspath(x["path"]))
                walked.update(os.path.abspath(p) for p in x["sidecars"])
                walked.update(os.path.abspath(p) for p in x["live"])
        keep = []
        for v in attached:
            try:
                st_v = os.stat(v)  # before the verdict: never attach a ghost (M5b)
            except OSError:
                if os.path.abspath(v) in walked:
                    raise FileNotFoundError(
                        f"live guard: video vanished mid-scan: {v} (re-run scan.py)")
                # The walk itself skipped it (placeholder/min_age): drop quietly.
                continue
            vm = meta.get(os.path.abspath(v), {})
            if should_attach_live(n_imgs, n_vids, still_cid, live_cid(vm),
                                  live_video_duration(vm, v)):
                keep.append(v)
                continue
            d = os.path.dirname(v)
            if d not in dir_names:
                try:
                    listing = os.listdir(d)
                except OSError:
                    listing = []
                dir_names[d] = set(listing)
                dir_lows[d] = {ml.nfc(c).lower(): c for c in listing}
            names, low = dir_names[d], dir_lows[d]
            b = os.path.basename(v)
            b_low = ml.nfc(b).lower()
            # The split video's own sidecars: {video}.xmp (+ case variants) and
            # its Takeout JSON. Matched directly (exact, else the lowercase
            # hit only when it is THIS file's name modulo case, exactly like
            # _sidecar_names' per-file branch), never through stem candidates:
            # stem-level names ({still}.xmp/.aae) stay with the still either
            # way (H1/P4). Only in-walk files pass (M6).
            sc = []
            hit = b + ".xmp" if b + ".xmp" in names else None
            if hit is None:
                cand = low.get(b_low + ".xmp")
                if cand is not None and ml.nfc(cand[:-4]).lower() == b_low:
                    hit = cand
            if hit is not None and os.path.abspath(os.path.join(d, hit)) in walked:
                sc.append(os.path.join(d, hit))
            tj = ml.takeout_json_for(v, names)
            if tj is not None and os.path.abspath(os.path.join(d, tj)) not in walked:
                tj = None  # same walked-set rule as above (M6)
            if tj:
                sc.append(os.path.join(d, tj))
            ident_v = ml.ident_tuple(os.path.realpath(v), st_v)  # P6: full identity
            newcomers.append({"root": u["root"], "path": v, "size": st_v.st_size,
                              "mtime": st_v.st_mtime, "kind": "video",
                              "sidecars": sc, "live": [],
                              "real": ident_v[0], "mtime_ns": ident_v[2],
                              "ctime_ns": ident_v[3], "ino": ident_v[4],
                              "dev": ident_v[5]})
            splits += 1
        u["live"] = keep
    for u in newcomers:
        describe(u, meta)
        units.append(u)
    return splits


# ------------------------------------------------------------------ content cache
# Payload versions for this scan's SharedCache entries: perceptual-feature
# entries are only reused when the decode pipeline is unchanged, but the
# byte-content hashes ("part", "sha256") are pipeline-independent and stay
# unversioned so every skill shares them.
VERSIONS = {"dedup": CACHE_VERSION}

# D12 short field names ("p"/"s"/"feat") mapped onto the shared keys
# ("part"/"sha256"/"feat"): the threaded exact phase and the seeded test
# fixtures use the short names, the shared readers (part_hash,
# sha256_cached, features) use the long ones - both hit the same rows.
_FIELD_KEY = {"p": "part", "s": "sha256", "feat": "feat"}


class Cache(ml.SharedCache):
    """Shared content cache + persistent pair-verdict table (card D12).

    File-level rows (part/sha256/feat/exiftool) live in the shared
    media_cache table, so every skill reuses them; pair verdicts (image
    compare_frames and video same_video outcomes, which cost decodes) live
    in a `v` table in the SAME file, keyed on both files' identity plus
    VERDICT_VERSION. A rerun or a killed run resumes instead of
    recomputing. A failed decode (None) is never stored: the next run
    retries it instead of replaying the failure.
    """

    def __init__(self, path):
        super().__init__(path or None)
        if self.db is not None:
            try:
                with self.lock:
                    self.db.execute("CREATE TABLE IF NOT EXISTS v "
                                    "(key TEXT PRIMARY KEY, v INT, value TEXT)")
                    self.db.commit()
            except sqlite3.Error as exc:
                # #649: a broken/locked cache database must never abort a scan;
                # SharedCache degrades to no-cache, and the verdict table follows.
                with self.lock:
                    self._degrade("verdict table unavailable (%s)" % exc)

    # -- D12 unit-dict API (threaded exact phase, streaming feature phase,
    # -- tests): get/put take the unit dict and the short field name. The
    # -- shared (path, key, versions) API stays available for part_hash,
    # -- features and sha256_cached.
    def get(self, path_or_unit, key=None, versions=None):
        if isinstance(path_or_unit, dict):
            return super().get(path_or_unit["path"], _FIELD_KEY[key],
                               VERSIONS if key == "feat" else None)
        return super().get(path_or_unit, key, versions)

    def put(self, path_or_unit, key=None, value=None, versions=None, min_age_s=0):
        if isinstance(path_or_unit, dict):
            return super().put(path_or_unit["path"], _FIELD_KEY[key], value,
                               VERSIONS if key == "feat" else None)
        return super().put(path_or_unit, key, value, versions, min_age_s)

    # -- verdict cache: pair outcomes that cost decodes (image compare_frames, video
    # -- same_video). Keyed on both files' FULL identity (realpath + size +
    # -- mtime_ns + ctime_ns + inode + device, P6) plus VERDICT_VERSION, so same
    # -- files + same code always give the same verdict back. The key embeds the
    # -- pre-decode stat: vput re-stats after the decode and only stores when the
    # -- files still match (stat-before/stat-after), so a file that changed while
    # -- it was read is used for this run only, never cached and never reused.
    # -- The key is a JSON tuple (never parsed, only compared): paths containing colons
    # -- or quotes cannot collide the way a naive ":".join could.
    @staticmethod
    def ident(path):
        """Full identity of one file (P6), or None when it vanished mid-scan."""
        return ml.file_ident(path)

    @staticmethod
    def _ident(x):
        """Normalise a vkey endpoint to (real, size, mtime_ns, ctime_ns, ino, dev).

        Units carry the full fields; a bare (real, size, ...) tuple passes
        through; legacy dicts (path/size/mtime, e.g. older unit shapes in
        tests) degrade to (realpath, size, mtime_ns, 0, 0, 0)."""
        if isinstance(x, (tuple, list)):
            x = list(x)
            if len(x) == 6:
                return (str(x[0]), int(x[1]), int(x[2]), int(x[3] or 0),
                        int(x[4] or 0), int(x[5] or 0))
            raise ValueError("bad verdict identity %r" % (x,))
        if isinstance(x, dict):
            path = x["path"]
            if "mtime_ns" in x:
                return (x.get("real") or os.path.realpath(path), int(x["size"]),
                        int(x["mtime_ns"]), int(x.get("ctime_ns") or 0),
                        int(x.get("ino") or 0), int(x.get("dev") or 0))
            return (os.path.realpath(path), int(x["size"]),
                    int(float(x["mtime"]) * 1e9), 0, 0, 0)
        raise TypeError("bad verdict endpoint %r" % (x,))

    @staticmethod
    def vkey(kind, a, b):
        x, y = sorted((Cache._ident(a), Cache._ident(b)))
        return kind + ":" + json.dumps([list(x), list(y)], separators=(",", ":"))

    @staticmethod
    def _key_idents(key):
        """The two file identities baked into a verdict key, or None when the
        key is foreign (older format) or corrupt: never trust, never store."""
        try:
            kind, payload = key.split(":", 1)
            pairs = json.loads(payload)
            if not kind or not isinstance(pairs, list) or len(pairs) != 2:
                return None
            out = []
            for ident in pairs:
                if not isinstance(ident, list) or len(ident) != 6:
                    return None
                real, size, mtime_ns, ctime_ns, ino, dev = ident
                out.append((str(real), (int(size), int(mtime_ns),
                                        int(ctime_ns or 0), int(ino or 0), int(dev or 0))))
            return tuple(out)
        except (ValueError, TypeError):
            return None

    def vget(self, key):
        """(found, value): found is False on a cache miss. Failed decodes (None)
        are never stored, so a miss also means 'retry the decode'. A hit means
        the files are byte-identical to the verified pair: the key carries the
        pre-decode identity and vput only stores when the post-decode stat
        still matches it. Any sqlite3 error degrades to no-cache (#649), never
        aborting the scan."""
        if not self.db:
            return False, None
        with self.lock:
            if self.db is None:
                return False, None
            try:
                r = self.db.execute("SELECT value FROM v WHERE key=? AND v=?",
                                    (key, VERDICT_VERSION)).fetchone()
            except sqlite3.Error as exc:
                self._degrade("verdict read failed (%s)" % exc)
                return False, None
        if not r:
            return False, None
        try:
            return True, json.loads(r[0])
        except (ValueError, TypeError):
            return False, None

    def vput(self, key, value):
        """Store a verdict, but only when both files still match the identity
        baked into `key` (stat-after around the decode, P6): a file that
        changed while it was decoded is never cached, so the torn verdict is
        used for this run only and recomputed next run. Returns True if stored.
        Foreign keys (older format) are refused, never stored. Any sqlite3 error
        degrades to no-cache (#649) and returns False."""
        if not self.db:
            return False
        idents = self._key_idents(key)
        if idents is None:
            return False
        try:
            for real, tup in idents:
                cur = ml.file_ident(real)
                if cur is None or tuple(cur) != (real,) + tup:
                    return False
        except OSError:
            return False
        if self.db:
            with self.lock:
                if self.db is None:
                    return False
                try:
                    self.db.execute("INSERT OR REPLACE INTO v VALUES (?,?,?)",
                                    (key, VERDICT_VERSION, json.dumps(value)))
                except sqlite3.Error as exc:
                    self._degrade("verdict write failed (%s)" % exc)
                    return False
                return True
        return False


def _v_key_paths(key):
    """The [paths] a verdict key was computed from (for prune's missing-file
    sweep): the realpaths baked into both endpoint identities."""
    idents = Cache._key_idents(key)
    if idents is None:
        return []
    return [real for real, _tup in idents]


ml.register_versioned_table("v", "v", lambda: VERDICT_VERSION, _v_key_paths)


def part_hash(u, cache, min_age_s=0):
    """First+last 64 KB fingerprint, cached with stat-before/stat-after discipline."""
    if cache is None:
        return sha256(u["path"], True)
    ident0 = ml.file_ident(u["path"])
    if ident0 is None:
        return sha256(u["path"], True)
    got = cache.get(u["path"], "part", None)
    if got is not None:
        return got
    h = sha256(u["path"], True)
    cache.put_ident(u["path"], "part", h, None, ident0, min_age_s)
    return h


def sha256(path, partial=False):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        if partial:
            h.update(f.read(65536))
            try:
                f.seek(-65536, 2)
            except OSError:
                f.seek(0)
            h.update(f.read(65536))
        else:
            for chunk in iter(lambda: f.read(1 << 20), b""):
                h.update(chunk)
    return h.hexdigest()


# ------------------------------------------------------------------ metadata
def parse_duration(v):
    """Seconds from an exiftool Duration value. Shared implementation (X05 group
    order + typed parse live in medialib); this alias keeps the D11 callers and
    tests on one implementation instead of a drifting copy (P10)."""
    return ml.parse_duration(v)


def media_duration(m):
    """Duration (s) from an exiftool row via the shared tag order (X05): the
    container group (Info, Matroska, ...) decides, not exiftool row order, so
    the same file gives the same duration on exiftool 13.25 and 13.6x."""
    return ml.tag(m, "Duration", kind="duration") or 0.0


def ffprobe_duration(path):
    """Container duration from ffprobe (s), 0.0 if unknown. Fallback when exiftool gives
    none: a video without a duration is never compared, so a silent 0 hides duplicates."""
    try:
        p = subprocess.run([sl.FFPROBE, "-v", "error", "-show_entries", "format=duration", "-of",
                            "csv=p=0", path], capture_output=True, text=True, timeout=120)
    except (OSError, subprocess.TimeoutExpired):
        return 0.0
    return parse_duration(p.stdout.strip()) or 0.0


def tool_versions():
    """ffmpeg / ffprobe / exiftool version strings in plan.json, plus the ffmpeg build
    configuration line, so an audit re-run can reproduce the exact tool setup."""
    out = {}
    probes = (("ffmpeg", ["-hide_banner", "-version"]),
              ("ffprobe", ["-version"]),
              ("exiftool", ["-ver"]))
    for exe, args in probes:
        try:
            # version banners are ASCII/UTF-8 on every platform: pin the decode
            # so a native Windows locale (cp1252) never turns them into "unknown".
            p = subprocess.run([exe] + args, capture_output=True, text=True,
                               encoding="utf-8", errors="replace", timeout=60)
        except OSError:
            out[exe] = "missing"
            continue
        except subprocess.TimeoutExpired:
            out[exe] = "unknown"
            continue
        if "\ufffd" in (p.stdout or ""):
            # undecodable bytes in the banner (a locale decode on old code):
            # the tool ran but produced nothing usable.
            out[exe] = "unknown"
            continue
        lines = (p.stdout or "").strip().splitlines()
        if not lines or p.returncode != 0:
            out[exe] = "unknown"
            continue
        first = lines[0].strip()
        if exe == "ffmpeg":
            cfg = next((ln.strip() for ln in lines[1:]
                        if ln.strip().startswith("configuration:")), "")
            out[exe] = first + (" | " + cfg if cfg else "")
        else:
            out[exe] = first
    return out


def sidecar_hints(keeper, members):
    """Hint strings for sidecar content the keeper lacks. Ratings/labels often live
    only in a loser's XMP, so the plan must say so before the user deletes the
    quarantine. Known sidecars (.json Takeout, .xmp) compare parsed content, not
    paths (#589); unknown types (e.g. .aae) and unreadable files keep the
    conservative warning. A keeper holding any other sidecar (e.g. its own .aae)
    must not silence a warning about the loser's .xmp."""
    return sidecar_review(keeper, members)[0]


def describe(u, meta):
    m = meta.get(os.path.abspath(u["path"]), {})
    w = ml.tag(m, "ImageWidth")
    h = ml.tag(m, "ImageHeight")
    size = ml.tag(m, "ImageSize")
    if size and re.match(r"^\d+[x ]\d+$", str(size)):
        w, h = (int(x) for x in re.split(r"[x ]", str(size)))
    try:
        w, h = int(w), int(h)
    except (TypeError, ValueError):
        w = h = 0
    orient = ml.tag(m, "Orientation")
    rot = ml.tag(m, "Rotation")
    swapped = (str(orient) in ("5", "6", "7", "8")) or (str(rot) in ("90", "270", "-90"))
    if ext(u["path"]) in ("heic", "heif"):
        # HEIC/HEIF displayed orientation is owned by simlib (irot property takes
        # precedence over Exif Orientation); a JPEG-in-.heic copy has no HEIF
        # container, falls back to the ExifTool tags above.
        try:
            ho = sl.image_orientation(u["path"])
        except Exception:
            ho = None
        if ho:
            swapped = ho in (5, 6, 7, 8)
    if swapped:
        w, h = h, w
    dur = media_duration(m)
    if not dur and ext(u["path"]) in ml.VIDEO_EXT:
        dur = ffprobe_duration(u["path"])
    dto_raw = ml.tag(m, "ExifIFD:DateTimeOriginal", "DateTimeOriginal", "Keys:CreationDate")
    dto = ml.parse_dt(dto_raw)
    # capture_offset: only DateTimeOriginal's own offset / OffsetTimeOriginal
    # (used by same-capture key); dto_offset keeps the broader fallback for the
    # rest of the pipeline (OffsetTimeDigitized/OffsetTime describe writer clock).
    cap_off = dto[1] if dto else None
    if cap_off is None:
        cap_off = _offset_minutes(ml.tag(
            m, "ExifIFD:OffsetTimeOriginal", "OffsetTimeOriginal"))
    dto_off = cap_off
    if dto_off is None:
        dto_off = _offset_minutes(ml.tag(
            m, "ExifIFD:OffsetTimeDigitized", "OffsetTimeDigitized",
            "ExifIFD:OffsetTime", "OffsetTime"))
    u.update({
        "w": w, "h": h, "pixels": w * h, "duration": dur,
        "codec": str(ml.tag(m, "CompressorID", "VideoCodec", "FileType") or ""),
        "filetype": str(ml.tag(m, "FileType") or ""),
        "bitdepth": int(float(str(ml.tag(m, "BitsPerSample") or 8).split()[0] or 8)),
        "transcoded": ml.is_transcoded(m),
        "make": str(ml.tag(m, "Make") or ""), "model": str(ml.tag(m, "Model") or ""),
        "dto": dto[0].isoformat(sep=" ") if dto else "",
        "dto_offset": dto_off, "capture_offset": cap_off,
        "subsec": str(ml.tag(m, "SubSecTimeOriginal") or ""),
        "cid": live_cid(m), "content_identifier": content_identifier(m),
        "gps": bool(ml.tag(m, "GPSLatitude")),
        "meta_score": sum(bool(x) for x in (dto, ml.tag(m, "GPSLatitude"), ml.tag(m, "Make"),
                                             ml.tag(m, "Model"), ml.tag(m, "LensModel"))),
        "sidecar_score": 0, "sidecar_date": False, "sidecar_geo": False,
        "sidecar_people": False,
    })
    describe_sidecars(u)


def _offset_minutes(v):
    """'−03:00' / '+0530' / '-3' -> signed offset in minutes, else None."""
    if v is None:
        return None
    m = re.match(r"^\s*([+-])(\d{1,2})(?::?(\d{2}))?\s*$", str(v))
    if not m:
        return None
    sign = -1 if m.group(1) == "-" else 1
    return sign * (int(m.group(2)) * 60 + int(m.group(3) or 0))


def describe_sidecars(u):
    """Recompute the sidecar-derived fields of one unit (keeper scoring, hints,
    metadata merge). Called again after Takeout pairing verification (#595)
    detaches an untrusted JSON, so no score/date/GPS/people comes from it."""
    sc_score, sc_date, sc_geo, sc_people = sidecar_flags(u["sidecars"])
    sc_time = sidecar_time(u["sidecars"])
    u.update({"sidecar_score": sc_score, "sidecar_date": sc_date, "sidecar_geo": sc_geo,
              "sidecar_people": sc_people, "sidecar_description": sidecar_description(u["sidecars"]),
              "sidecar_dto": sc_time.isoformat(sep=" ") if sc_time else ""})


def aspect(u):
    return u["w"] / u["h"] if u["w"] and u["h"] else 0


# ------------------------------------------------------------------ perceptual features
def features(u, cache, min_age_s=0):
    ident0 = None
    if cache is not None:
        ident0 = ml.file_ident(u["path"])
        if ident0 is not None:
            c = cache.get(u["path"], "feat", VERSIONS)
            if c is not None:
                return c
    if u["kind"] == "image":
        h = sl.image_hashes(u["path"])
        f = {"img": list(h) if h else None}
        if f["img"] is None and ext(u["path"]) in ("heic", "heif") and sl.heif_undecodable(u["path"]):
            f["heif_undecodable"] = True
    else:
        vh = sl.video_hashes(u["path"], u["duration"])
        f = {"vid": [list(x) if x else None for x in vh]}
    if cache is not None and ident0 is not None:
        cache.put_ident(u["path"], "feat", f, VERSIONS, ident0, min_age_s)
    return f


def informative(fr):
    """pHash fingerprint frame usable for matching: luma variance > 25 (std >= 5),
    i.e. not a near-uniform (black/white/flat) frame - same rule as
    simlib.INFORMATIVE_STD used by the pixel verification."""
    return fr is not None and fr[2] > sl.INFORMATIVE_STD ** 2


_AUDIO = {}

# audio_features_of value when a unit HAS an audio stream but it could not be
# decoded (ffmpeg missing/crashed, unsupported codec): the sound is UNKNOWN,
# never silence (P5). A plain picklable string (not an object() sentinel) so it
# survives the spawn pickling of the pooled verify path on macOS/Windows.
AUDIO_UNKNOWN = "audio-unknown"


def audio_features_of(path):
    """Decoded-audio features of one file (memoised in audio_of): None = no audio
    stream or no sound; AUDIO_UNKNOWN = a stream exists but decode failed."""
    if not sl.has_audio_stream(path):
        return None
    samples = sl.decode_audio(path)
    if not samples:
        return AUDIO_UNKNOWN
    f = sl.audio_features(samples)
    return f if sl.audible(f) else None


def audio_of(u):
    """Decoded-audio features of a unit (memoised): None = no audio stream or no
    sound; AUDIO_UNKNOWN = a stream exists but decode failed (never SAME)."""
    if u["path"] not in _AUDIO:
        _AUDIO[u["path"]] = audio_features_of(u["path"])
    return _AUDIO[u["path"]]


def _video_prefilter(a, b):
    """Cheap gates of same_video (duration, informative frames, pHash hits) - pure
    metadata/integer math on the cached fingerprints, no decodes. Returns (True, None)
    when full pixel+audio verification is needed, else (False, why) exactly as
    same_video would return."""
    if not a["duration"] or not b["duration"]:
        return False, "no duration"
    if abs(a["duration"] - b["duration"]) > max(0.3, 0.01 * max(a["duration"], b["duration"])):
        return False, "different duration"
    fa = [x for x in a["feat"]["vid"] if informative(x)]
    fb = [x for x in b["feat"]["vid"] if informative(x)]
    if len(fa) < 2 or len(fb) < 2:
        return False, "not enough informative frames"
    hits = sum(1 for x in fa if any(sl.ham(x[0], y[0]) <= sl.SAME_PHASH + 4 for y in fb))
    if hits / len(fa) < 0.6:
        return False, "frames differ (pHash)"
    return True, None


def _video_verify_data(path_a, path_b, dims_a, dims_b, dur_a, dur_b, aud_a, aud_b):
    """Pixel verification at EVERY point 10..90 % at one common time offset, then the
    decoded audio. Pure function of its arguments (no globals): the expensive half of
    same_video, safe to run in a worker process. Returns (same, why)."""
    ok, why, _ = sl.verify_video_frames(path_a, path_b, dims_a, dims_b, dur_a, dur_b)
    if not ok:
        return False, why
    aa, ab = aud_a, aud_b
    if aa == AUDIO_UNKNOWN or ab == AUDIO_UNKNOWN:
        return False, ("audio unknown: one copy's audio stream could not be decoded, "
                       "so the sound cannot confirm the match (never assumed silent)")
    if aa is None and ab is None:
        return True, f"same frames (time-aligned, {why}); no sound in either"
    if (aa is None) != (ab is None):
        return False, "audio: only one copy has sound (muted/stripped or dubbed copy?)"
    c = sl.compare_audio(aa, ab)
    if not c["same"]:
        return False, "audio differs: " + sl.describe_audio_cmp(c)
    return True, f"same frames (time-aligned, {why}); same audio ({sl.describe_audio_cmp(c)})"


def same_video(a, b):
    """Same duration (+-1 %), most frames present in the other video (any order, like
    vPDQ), pixel verification at EVERY point 10..90 % at one common time offset, then the
    decoded audio. Returns (same, why); why starts with "frame"/"audio" when the videos
    look alike but are not the same (reported as related)."""
    if not a["duration"] or not b["duration"]:
        return False, "no duration"
    if abs(a["duration"] - b["duration"]) > max(0.3, 0.01 * max(a["duration"], b["duration"])):
        return False, "different duration"
    fa = [x for x in a["feat"]["vid"] if informative(x)]
    fb = [x for x in b["feat"]["vid"] if informative(x)]
    if len(fa) < 2 or len(fb) < 2:
        return False, "not enough informative frames"
    hits = sum(1 for x in fa if any(sl.ham(x[0], y[0]) <= sl.SAME_PHASH + 4 for y in fb))
    if hits / len(fa) < 0.6:
        return False, "frames differ (pHash)"
    ok, why, _ = sl.verify_video_frames(a["path"], b["path"], (a["w"], a["h"]), (b["w"], b["h"]),
                                        a["duration"], b["duration"])
    if not ok:
        return False, why
    aa, ab = audio_of(a), audio_of(b)
    if aa == AUDIO_UNKNOWN or ab == AUDIO_UNKNOWN:
        return False, ("audio unknown: one copy's audio stream could not be decoded, "
                       "so the sound cannot confirm the match (never assumed silent)")
    if aa is None and ab is None:
        return True, f"same frames (time-aligned, {why}); no sound in either"
    if (aa is None) != (ab is None):
        return False, "audio: only one copy has sound (muted/stripped or dubbed copy?)"
    c = sl.compare_audio(aa, ab)
    if not c["same"]:
        return False, "audio differs: " + sl.describe_audio_cmp(c)
    return True, f"same frames (time-aligned, {why}); same audio ({sl.describe_audio_cmp(c)})"


# ------------------------------------------------------------------ parallel workers
# Every worker below is a module-level function of plain data (spawn-safe: no
# closures, no shared cache/DB handles, no module globals). The parent keeps the
# sqlite cache and the verdicts dict; workers only compute. Application of results
# stays serial in a fixed pair order, so --jobs 1 and --jobs N give
# byte-identical plans (--workers N is the same setting under its old name).

def _feat_task(payload):
    """Perceptual fingerprint of one unit. payload: (path, kind, duration)."""
    path, kind, duration = payload
    if kind == "image":
        h = sl.image_hashes(path)
        return {"img": list(h) if h else None}
    vh = sl.video_hashes(path, duration)
    return {"vid": [list(x) if x else None for x in vh]}


def _img_verify_task(payload):
    """Tile comparison of one image pair. payload: (path_a, path_b, dims_a, dims_b).
    Returns the compare_frames dict or None (decode failed)."""
    pa, pb, da, db = payload
    return sl.compare_frames(pa, pb, tuple(da), tuple(db))


def _audio_task(path):
    """Decoded-audio features of one file (None = no audio stream or no sound;
    AUDIO_UNKNOWN = stream present but undecodable - a picklable string)."""
    return audio_features_of(path)


def _vid_verify_task(payload):
    """Full video verification of one pair. payload: (path_a, path_b, dims_a, dims_b,
    dur_a, dur_b, aud_a, aud_b). Returns [same, why]."""
    pa, pb, da, db, dua, dub, aud_a, aud_b = payload
    ok, why = _video_verify_data(pa, pb, tuple(da), tuple(db), dua, dub, aud_a, aud_b)
    return [ok, why]


def _ignore_sigint():
    """Pool-worker initializer (spawn-safe: module-level, no closures).

    Ctrl+C stops the parent scan, never a worker: a worker killed by SIGINT
    (terminal Ctrl+C hits the whole foreground group; Windows delivers
    CTRL_BREAK to the group) would print a KeyboardInterrupt traceback on the
    shared stderr and wedge the parent in shutdown(wait=True). Workers exit
    when the parent cancels the pool; a daemon thread ends them when the
    parent itself dies abruptly (see _watch_parent, #445).
    """
    for name in ("SIGINT", "SIGBREAK"):
        try:
            signal.signal(getattr(signal, name), signal.SIG_IGN)
        except (AttributeError, OSError, ValueError):
            pass
    _watch_parent()


def _watch_parent():
    """Daemon thread: end this pool worker when its parent process dies.

    Pool workers block on the call queue, so a killed parent (SIGKILL,
    os._exit, Windows TerminateProcess) leaves them blocked forever as
    orphans (POOL-ORPHANS-WIN #445, seen on native Windows after a killed
    apply.py; scan.py builds its pool the same way). multiprocessing.
    parent_process().sentinel (3.8+) becomes ready when the parent exits - a
    pipe fd on POSIX fork/spawn, a process handle on Windows - so a daemon
    thread waits on it and exits the worker with os._exit. Daemon matters:
    normal pool shutdown ends the worker while the parent is still alive and
    must not wait on this thread. A fingerprint/verify task in progress is
    abandoned with the worker; resume recovers the unjournaled unit.
    """
    try:
        import multiprocessing as _mp
        import threading as _th
        parent = _mp.parent_process()
        sentinel = getattr(parent, "sentinel", None) if parent is not None else None
        if sentinel is None:
            return
    except Exception:
        return

    def _wait():
        try:
            from multiprocessing.connection import wait as _mp_wait
            _mp_wait([sentinel])
        except Exception:
            return
        os._exit(1)

    try:
        _th.Thread(target=_wait, name="pool-parent-watch", daemon=True).start()
    except Exception:
        return


_RESULT_POLL_S = 0.05  # Future.result() slice: prompt Ctrl+C even where the
# platform wait is not directly interruptible (macOS spawn/kqueue), and the
# batch order is unchanged (results are still consumed in submit order).

# Explicit interrupt state (#501): a SIGINT/SIGBREAK delivered while CPython is
# running a weakref/GC callback raises KeyboardInterrupt inside that callback,
# where Python prints it as "Exception ignored" and clears it. Relying only on
# the exception reaching main() then lets the scan finish with exit 0. The
# handler records the interrupt before raising, and every polling/long loop
# re-raises from that flag even when the original exception was swallowed.
_INTERRUPTED = False

# #518: Python 3.14 starts Linux process pools with the forkserver method. A
# SIGINT that raises KeyboardInterrupt inside connect_to_new_process() closes
# the socket mid-handshake and the fork server's answer_challenge() then prints
# a ConnectionResetError traceback on the shared stderr (CPython only catches
# EOFError/BrokenPipeError there). Defer only the exception while pool.submit()
# starts/spawns workers: the durable _INTERRUPTED flag still records the
# interrupt, the handshake finishes normally, and _check_interrupted() aborts
# right after, so the pool is cancelled without resetting the fork server.
_DEFERRED_SIGINT = 0


def _on_sigint(signum, frame):
    global _INTERRUPTED
    if _INTERRUPTED:
        # A second Ctrl+C always escapes, even while a deferred handshake is
        # still stuck (review of #518: never turn Ctrl+C into a no-op).
        raise KeyboardInterrupt
    _INTERRUPTED = True
    if _DEFERRED_SIGINT:
        return
    raise KeyboardInterrupt


class _DeferInterrupt:
    """Hold SIGINT as a flag during a process-pool start/spawn handshake (#518)."""

    def __enter__(self):
        global _DEFERRED_SIGINT
        _DEFERRED_SIGINT += 1

    def __exit__(self, *exc):
        global _DEFERRED_SIGINT
        _DEFERRED_SIGINT -= 1
        return False


def _check_interrupted():
    """Abort from the flag even if the handler's exception was swallowed (#501)."""
    if _INTERRUPTED:
        raise KeyboardInterrupt


def _pool(workers):
    """A process pool, or None when workers <= 1 (serial path, same results)."""
    if workers is not None and workers > 1:
        return cf.ProcessPoolExecutor(max_workers=workers,
                                      initializer=_ignore_sigint)
    return None


class _PoolBroken(Exception):
    """The process pool died mid-batch (worker crash/OOM). The batch is retried on
    a fresh pool; only if that dies too does the scan degrade to serial."""


_FAILED = object()  # one task raised: genuine per-file failure, not a pool problem


def _reset_pool(pool, workers):
    try:
        pool.shutdown(cancel_futures=True)
    except Exception:
        pass
    return _pool(workers)


def _map(pool, fn, tasks, chunksize=1):
    """executor.map when pooled, builtin map when serial - same order either way.

    Per-task errors become _FAILED (one bad file never discards its batch); a dead
    pool raises _PoolBroken so the caller can recreate it. A worker None (failed
    decode) is a normal result, not an error.
    """
    if pool is None:
        out = []
        for t in tasks:
            _check_interrupted()
            try:
                out.append(fn(t))
            except Exception:
                out.append(_FAILED)
            _check_interrupted()
        return out
    try:
        with _DeferInterrupt():
            futs = [pool.submit(fn, t) for t in tasks]
    except Exception:
        raise _PoolBroken()
    _check_interrupted()
    out = []
    try:
        for f in futs:
            while True:
                _check_interrupted()
                try:
                    out.append(f.result(timeout=_RESULT_POLL_S))
                    break
                except cf.TimeoutError:
                    _check_interrupted()
                    continue
                except _BrokenPool:
                    raise _PoolBroken()
                except Exception:
                    out.append(_FAILED)
                    break
            _check_interrupted()
    except KeyboardInterrupt:
        # Ctrl+C mid-batch (macos/windows pool path): never wait for the batch
        # to drain - cancel it so the caller exits 130 at once. Orphaned
        # in-flight workers stay in our process group; the caller reaps them
        # (killpg/taskkill, same pre-existing behaviour as SIGKILLed runs).
        try:
            pool.shutdown(wait=False, cancel_futures=True)
        except Exception:
            pass
        raise
    return out


class _Pool:
    """Process pool with per-task errors and auto-recreate on breakage.

    map() preserves task order. A _FAILED entry means that one task raised (retry
    it serially or record a non-same verdict); the pool itself stays usable. When
    the pool dies, it is recreated and the batch retried once; if the fresh pool
    dies too, the scan degrades to serial for the rest of the run instead of
    crashing or silently skipping work.
    """

    def __init__(self, workers):
        self.workers = workers
        self.pool = _pool(workers)

    def map(self, fn, tasks, chunksize=1):
        try:
            return _map(self.pool, fn, tasks, chunksize)
        except _PoolBroken:
            pass
        except KeyboardInterrupt:
            # Ctrl+C is not pool breakage: never retry, never wait - abort and
            # let the caller exit 130 (macos/windows pool path).
            self.abort()
            raise
        self.pool = _reset_pool(self.pool, self.workers)
        try:
            return _map(self.pool, fn, tasks, chunksize)
        except _PoolBroken:
            pass
        try:
            self.pool.shutdown(cancel_futures=True)
        except Exception:
            pass
        self.pool = None
        return _map(None, fn, tasks, chunksize)

    def abort(self):
        """SIGINT path: cancel without waiting (prompt exit 130).

        Orphaned in-flight workers stay in our process group for the caller
        to reap (killpg/taskkill); the normal shutdown() below keeps waiting
        for results on clean completion.
        """
        if self.pool is not None:
            try:
                self.pool.shutdown(wait=False, cancel_futures=True)
            except Exception:
                pass
            self.pool = None

    def shutdown(self):
        if self.pool is not None:
            try:
                self.pool.shutdown()
            except Exception:
                pass
            self.pool = None


# ------------------------------------------------------------------ resume journal
# Incremental checkpoint (issue #147, same pattern as #146): every finished
# capture unit appends one line to <out>/units.jsonl (fsync per chunk), so a
# killed run (Ctrl+C, SIGKILL, reboot) keeps its progress. The next run with
# the same output-affecting options reuses the recorded perceptual
# fingerprints for units whose (path, size, mtime, ctime, inode, device)
# still match (same identity discipline as the shared cache, P6); anything
# else is recomputed. Pair verdicts keep resuming through the shared cache
# `v` table (card D12). A torn last line (kill mid-write) is ignored, and a
# header mismatch (options/code changed) restarts the journal from scratch.
# Parent-only: pool workers never touch it (results land serially, in order).
JOURNAL_VERSION = 1
JOURNAL_NAME = "units.jsonl"

_OPEN_JOURNALS = []


class Journal:
    """Append-only per-unit checkpoint in the plan dir (see above)."""

    def __init__(self, out, params):
        self.path = os.path.join(out, JOURNAL_NAME)
        self.params = dict(params)
        self.fh = None
        self.pid = os.getpid()
        self.kept = {}      # path -> unit record (stat identity + feat) from a previous run
        self.stats = {}     # path -> verified full identity (ml.file_ident tuple)
        self.resumed = 0    # journal hits reused instead of recomputed
        self.wrote = 0      # unit lines appended this run
        _OPEN_JOURNALS.append(self)

    def begin(self):
        """Open for append, loading a previous run when its header still matches."""
        if self.pid != os.getpid():
            return
        if os.path.isfile(self.path):
            try:
                with open(self.path, encoding="utf-8") as fh:
                    head = json.loads(fh.readline() or "null")
            except (OSError, ValueError):
                head = None
            if (isinstance(head, dict) and head.get("t") == "header"
                    and head.get("v") == JOURNAL_VERSION
                    and head.get("params") == self.params):
                self._load_units()
                try:
                    self.fh = open(self.path, "a", encoding="utf-8")
                except OSError as exc:
                    print(f"warning: journal {self.path} unavailable ({exc}); "
                          f"continuing without resume", file=sys.stderr)
                return
        try:
            self.fh = open(self.path, "w", encoding="utf-8")
            self.fh.write(json.dumps({"t": "header", "v": JOURNAL_VERSION,
                                      "params": self.params}, sort_keys=True) + "\n")
            self.sync()
        except OSError as exc:
            print(f"warning: journal {self.path} unavailable ({exc}); "
                  f"continuing without resume", file=sys.stderr)
            self.fh = None

    def _load_units(self):
        kept = {}
        try:
            with open(self.path, encoding="utf-8") as fh:
                fh.readline()
                for line in fh:
                    try:
                        rec = json.loads(line)
                    except ValueError:
                        continue  # torn tail from a kill mid-write: ignore
                    if (isinstance(rec, dict) and rec.get("t") == "unit"
                            and isinstance(rec.get("feat"), dict)
                            and isinstance(rec.get("path"), str)):
                        kept[rec["path"]] = rec
        except OSError:
            return
        self.kept = kept

    def reuse(self, u):
        """A recorded fingerprint for this unit, or None (recompute).

        The full identity (realpath + size + mtime_ns + ctime_ns + ino + dev,
        P6) must still match: anything else means the file changed since the
        record was written. A hit also remembers the validated identity, so
        finish() compacts with the same stat instead of re-statting (a file
        that changes between reuse and finish is dropped, never blessed)."""
        rec = self.kept.get(u["path"])
        if rec is None:
            return None
        cur = ml.file_ident(u["path"])
        if cur is None:
            return None
        if (cur[0] != rec.get("real", rec.get("path"))
                or cur[1:] != (rec.get("size"), rec.get("mtime_ns"),
                               rec.get("ctime_ns"), rec.get("ino"), rec.get("dev"))):
            return None
        self.stats[u["path"]] = cur
        return rec["feat"]

    def append(self, pairs, pre=None):
        """Record freshly computed (unit, feat) pairs (buffered; call sync).

        `pre` maps path -> the full identity captured BEFORE the work (P6
        stat-before). A pair is written only when a fresh stat still matches
        it (stat-after): a file that changed while it was hashed keeps its
        fingerprint in memory for this run only and is recomputed next run.
        A path missing from a provided `pre` changed mid-work too (its serial
        retry never settled) and is never written: journaling it with a fresh
        stat would bless a torn fingerprint for the next run. Without `pre`
        (older callers, unit tests) the pair is written with the current
        stat, as before."""
        if self.fh is None or self.pid != os.getpid():
            return
        for u, feat in pairs:
            if not isinstance(feat, dict):
                continue
            if pre is not None and u["path"] not in pre:
                continue  # changed mid-work, no stat-before: never journal it
            exp = pre.get(u["path"]) if pre else None
            cur = ml.file_ident(u["path"])
            if cur is None:
                continue  # vanished mid-scan: nothing to resume
            if exp is not None and tuple(cur) != tuple(exp):
                continue  # changed mid-work: in memory only, recompute next run
            ident = cur
            self.stats[u["path"]] = ident
            self.fh.write(json.dumps({"t": "unit", "path": u["path"], "real": ident[0],
                                      "size": ident[1], "mtime_ns": ident[2],
                                      "ctime_ns": ident[3], "ino": ident[4],
                                      "dev": ident[5], "feat": feat},
                                     sort_keys=True) + "\n")
            self.wrote += 1

    def sync(self):
        """Flush + fsync: everything appended so far survives a kill."""
        if self.fh is None or self.pid != os.getpid():
            return
        try:
            self.fh.flush()
            os.fsync(self.fh.fileno())
        except OSError as exc:
            print(f"warning: journal {self.path} fsync failed ({exc})",
                  file=sys.stderr)

    def finish(self, units):
        """Compacting rewrite on clean completion: header + this run's units.

        Only units whose recorded identity (from reuse or append) still matches
        the file are compacted; a file that changed after its fingerprint was
        recorded is dropped, so the compacted journal never blesses a torn
        fingerprint with a fresh stat (P6)."""
        # Close the append handle BEFORE os.replace: on native Windows an open
        # handle on the target makes os.replace fail with WinError 5 and leaves
        # the .tmp orphan in the plan dir. Close flushes + fsyncs first, so the
        # swap remains atomic and durable.
        self.close()
        if self.pid == os.getpid():
            recs = []
            for u in units:
                f = u.get("feat")
                if not isinstance(f, dict):
                    continue
                ident = self.stats.get(u["path"])
                if ident is None:
                    continue  # never verified (unstable mid-work write): recompute next run
                cur = ml.file_ident(u["path"])
                if cur is None or tuple(cur) != tuple(ident):
                    continue  # changed after recording: never bless it
                recs.append({"t": "unit", "path": u["path"], "real": ident[0],
                             "size": ident[1], "mtime_ns": ident[2],
                             "ctime_ns": ident[3], "ino": ident[4],
                             "dev": ident[5], "feat": f})
            tmp = self.path + ".tmp"
            try:
                with open(tmp, "w", encoding="utf-8") as fh:
                    fh.write(json.dumps({"t": "header", "v": JOURNAL_VERSION,
                                          "params": self.params}, sort_keys=True) + "\n")
                    for r in recs:
                        fh.write(json.dumps(r, sort_keys=True) + "\n")
                    fh.flush()
                    os.fsync(fh.fileno())
                os.replace(tmp, self.path)
            except OSError as exc:
                try:
                    os.unlink(tmp)
                except OSError:
                    pass
                print(f"warning: cannot compact {self.path} ({exc})", file=sys.stderr)

    def close(self):
        """Flush + fsync + close (also runs on Ctrl+C via the registry)."""
        try:
            if self.fh is not None and self.pid == os.getpid():
                try:
                    self.fh.flush()
                    os.fsync(self.fh.fileno())
                finally:
                    self.fh.close()
        except OSError:
            pass
        finally:
            self.fh = None
            if self in _OPEN_JOURNALS:
                _OPEN_JOURNALS.remove(self)


def _fmt_dur(sec):
    """Compact duration: 0s, 41s, 2m10s, 1h3m. Never negative."""
    sec = max(0, int(sec))
    if sec < 60:
        return f"{sec}s"
    if sec < 3600:
        return f"{sec // 60}m{sec % 60:02d}s"
    return f"{sec // 3600}h{(sec % 3600) // 60:02d}m"


def _progress(msg, done, total=None, phase=None, t0=None, force=False, _state={}):
    """Throttled stderr progress (every ~5 s or at 100 %): never into plan.json.

    Also an interrupt checkpoint: every phase/batch boundary reaches this, so
    a SIGINT swallowed in a GC/weakref callback still aborts promptly (#501).

    total=None means 'unknown yet' (streaming phases): print on throttle only,
    the caller prints the exact final line with total=done at the end.

    phase is the fixed 1-8 number ("1/8" walk+build+gate, "2/8" metadata,
    "3/8" exact, "4/8" fingerprints, "5/8" images, "6/8" videos, "7/8"
    groups+manifest, "8/8" report/thumbs; exact_only skips 4-6 and keeps the
    numbering). With a phase the line carries percent, elapsed and ETA
    (always with `~`: a warm cache oscillates). t0 must be time.monotonic().
    Without a phase the legacy "msg: done[/total]" line is printed, so old
    callers and unit tests keep working.

    Progress lives only in the parent and only at batch boundaries
    (>= FEATURE/VERIFY_CHUNK granularity): pool workers never print, and
    nothing here writes to stdout, plan.json or report.csv, so the bench's
    capture_output and the jobs-1-vs-N byte-identical plan are unaffected.
    Per-message counters are read-only w.r.t. grouping: they never reorder
    any application of verdicts (card D12 guarantee).
    """
    now = time.monotonic()
    _check_interrupted()
    if t0 is not None:
        _state[msg + "#t0"] = t0
    last = _state.get(msg, None)
    # An identical consecutive line is never repeated: the 0 % opener and the
    # 100 % closer each print once (callers force them), steady state throttles.
    if not force and last is not None and (done, total) == _state.get(msg + "#last"):
        return
    if ((total is not None and done >= total) or force or last is None
            or now - last > 5):
        # A repeated first call (e.g. the 0 % opener of an empty phase followed
        # by its 100 % closer) must still print: only the steady-state
        # throttle window suppresses, never the edges.
        _state[msg] = now
        _state[msg + "#last"] = (done, total)
        if phase is None:
            print(f"{msg}: {done}" + (f"/{total}" if total is not None else ""),
                  file=sys.stderr)
            return
        start = _state.get(msg + "#t0", now)
        el = max(0.0, now - start)
        if total is None:
            if done <= 0:
                print(f"[dedup {phase}] {msg} 0 (0%, {_fmt_dur(el)})",
                      file=sys.stderr)
            else:
                rate = f", ~{done / el:.0f}/s" if el > 0.5 else ""
                print(f"[dedup {phase}] {msg} {done} ({_fmt_dur(el)}{rate})",
                      file=sys.stderr)
        else:
            pct = 100 if not total else min(100, int(done * 100 / total))
            if done >= total:
                print(f"[dedup {phase}] {msg} {done}/{total} ({pct}%, {_fmt_dur(el)})",
                      file=sys.stderr)
            elif done <= 0:
                print(f"[dedup {phase}] {msg} 0/{total} (0%, {_fmt_dur(el)})",
                      file=sys.stderr)
            else:
                eta = f", ETA ~{_fmt_dur(el / done * (total - done))}" if done else ""
                print(f"[dedup {phase}] {msg} {done}/{total} ({pct}%, {_fmt_dur(el)}{eta})",
                      file=sys.stderr)


def _vid_hashes(u):
    """Informative frame pHashes of a unit, as a tuple of ints."""
    return tuple(fr[0] for fr in ((u.get("feat") or {}).get("vid") or ()) if informative(fr))


def _frames_hit_at_least(fa, fb, limit, need):
    """True when >= need frames of fa have a frame of fb within `limit` bits.

    Exact equivalent of sum(any(ham <= limit))/len(fa) >= 0.6 with the callers'
    needed-hit count, with a cheap early exit when the threshold is unreachable
    (the phase-6 gate loop calls this for millions of pairs; #588).
    """
    if len(fa) < 2 or len(fb) < 2:
        return False
    max_miss = len(fa) - need
    hits = 0
    miss = 0
    for x in fa:
        found = False
        for y in fb:
            if (x ^ y).bit_count() <= limit:
                found = True
                break
        if found:
            hits += 1
        else:
            miss += 1
            if miss > max_miss:
                return False
    return hits >= need


def _hits_needed(n):
    """Smallest k with k/n >= 0.6, using the same float division as the check."""
    k = 0
    while k / n < 0.6:
        k += 1
    return k


def related_video(a, b):
    """Trimmed/edited copies: a majority of frames of one appear in the other."""
    fa = _vid_hashes(a)
    fb = _vid_hashes(b)
    if len(fa) < 2 or len(fb) < 2:
        return False
    return _frames_hit_at_least(fa, fb, 8, _hits_needed(len(fa)))


def burst_guard(a, b):
    """Two camera originals taken at different instants are different shots."""
    if a["kind"] != "image" or a["transcoded"] or b["transcoded"]:
        return False
    if not (a["make"] and b["make"] and a["dto"] and b["dto"]):
        return False
    return (a["dto"], a["subsec"]) != (b["dto"], b["subsec"])


def _image_gates(A, B):
    """Cheap gates of image_pair (fingerprints, framing, burst, pHash band): no
    decodes. Returns (verdict, why) when decided, else (None, d) meaning the pair
    needs a tile comparison (compare_frames)."""
    fa, fb = (A.get("feat") or {}).get("img"), (B.get("feat") or {}).get("img")
    if not fa or not fb:
        return "different", ""
    d = sl.ham(fa[0], fb[0])
    if d > 12:
        return "different", ""
    if not A["pixels"] or not B["pixels"] or abs(aspect(A) - aspect(B)) > 0.02 * max(aspect(A), aspect(B)):
        if d <= 8:
            return "related", f"similar picture, different framing/aspect (pHash {d})"
        return "different", ""
    if burst_guard(A, B):
        return "related", (f"separate shots (capture times {A['dto']}.{A['subsec']} vs "
                           f"{B['dto']}.{B['subsec']}) - burst or retake")
    if d > sl.SAME_PHASH:
        return "related", f"similar picture (pHash {d})"
    return None, d


def _image_after_compare(A, B, d, c):
    """Verdict from a tile comparison (compare_frames dict, or None when the
    decode failed). Pure function of its arguments: the worker result and the
    serial retry lead to the same verdict."""
    if c and c["same"]:
        extra = ""
        if c.get("dark"):
            extra += " (dark-frame mean relaxed)"
        if c.get("local_aligned"):
            extra += " (local detail aligned)"
        return "same", (f"pHash {d}, tiles max {c['max_tile']} mean {c['mean']} bias {c['bias']} "
                        f"@ {c['size']}, local detail {c['local']} @ {c['local_size']}{extra}")
    if c and c["local_veto"] and c["local"] is None:
        # never measured (P8): the native-size decode failed - not proven the same
        return "related", (f"looks alike at {c['size']} (tiles max {c['max_tile']}) but local detail "
                           f"not verified (decode at native size failed; local detail n/a) - review")
    if c and c["local_veto"]:
        return "related", (f"looks alike at {c['size']} (tiles max {c['max_tile']}) but local detail "
                           f"differs at {c['local_size'] or 'native size'} (block {c['local']} > "
                           f"{sl.LOCAL_MAX:g}) - same template with different text/digits, or a small edit?")
    if c:
        return "related", (f"looks alike but {c['bad_tiles']} tile(s) differ "
                           f"(max {c['max_tile']}, mean {c['mean']}, tonal bias {c['bias']}) - "
                           f"edited/filtered/HDR version?")
    # decode failed: similar fingerprints but nothing proven - review, and never
    # cached, so a fixed decoder or file is retried on the next run
    return "related", f"similar picture (pHash {d})"


def image_pair(A, B):
    """Every check two still images go through: ("same", evidence), ("related", why) or
    ("different", ""). Used for candidate pairs AND for the on-demand direct checks of the
    grouping, so a member is never admitted on a weaker test than a candidate edge."""
    g = _image_gates(A, B)
    if g[0] is not None:
        return g
    _, d = g
    c = sl.compare_frames(A["path"], B["path"], (A["w"], A["h"]), (B["w"], B["h"]))
    return _image_after_compare(A, B, d, c)


def _video_ordered(A, B):
    """Shorter video first (pathkey tiebreak), like video_pair: verification points
    and related checks always come from the shorter copy."""
    if (A["duration"], pathkey(A)) > (B["duration"], pathkey(B)):
        return B, A
    return A, B


def _video_after_verify(A, B, ok, why):
    """Verdict from a finished pixel+audio verification. Pure function of its
    arguments: pooled and serial verification lead to the same verdict."""
    if ok:
        return "same", f"video: duration {A['duration']:.2f}/{B['duration']:.2f}s, {why}"
    if why.startswith(("frame", "only", "audio")):
        if why.startswith("audio") or related_video(A, B):
            return "related", f"video looks alike but {why}"
    return "different", ""


def video_pair(A, B):
    """Every check two videos go through (see image_pair). The shorter video is always A
    (related_video and the verification points are taken from A)."""
    A, B = _video_ordered(A, B)
    if not (A.get("feat") or {}).get("vid") or not (B.get("feat") or {}).get("vid"):
        return "different", ""
    if abs(B["duration"] - A["duration"]) > max(0.3, 0.01 * max(A["duration"], B["duration"])):
        if related_video(A, B):
            return "related", "same scenes, different length (trimmed/edited copy?)"
        return "different", ""
    ok, why = same_video(A, B)
    return _video_after_verify(A, B, ok, why)


# ------------------------------------------------------------------ keeper
# Keeper components (the full rule lives in references/keeper.md): reference folder >
# pixels > bit depth > camera original > capture date PRESENT > codec class (from the
# real file type, not the extension) > bitrate/size (same codec only) > Live Photo >
# metadata richness (sidecar contents count) > older capture date > clean file name
# (no duplicate counter) > lexicographic path.
CODEC_CLASS_IMAGE = {**{e: 3 for e in ("png", "tif", "tiff", "dng", "cr2", "cr3", "nef", "nrw",
                                       "arw", "orf", "rw2", "raf", "pef", "srw")},
                     "heic": 2, "heif": 2, "jpg": 2, "jpeg": 2}
CODEC_CLASS_VIDEO_LOSSLESS = ("prores", "apch", "apcn", "apcs", "apco", "ap4h", "ap4x",
                              "ffv1", "huffyuv", "ffvh", "utvideo", "ffv1")
CODEC_CLASS_VIDEO_CAMERA = ("hevc", "hvc1", "hev1", "h264", "avc1", "avc", "h.264", "h.265")

# exiftool FileType -> normalized extension. A JPEG renamed to .png still reports
# FileType JPEG, so the extension of a mislabelled copy never outranks the real thing.
FILETYPE_IMAGE_EXT = {
    "JPEG": "jpg", "JPG": "jpg", "JPE": "jpg",
    "PNG": "png", "TIFF": "tif", "TIF": "tif",
    "HEIC": "heic", "HEIF": "heic",
    "GIF": "gif", "BMP": "bmp", "WEBP": "webp", "AVIF": "avif",
    "DNG": "dng", "CR2": "cr2", "CR3": "cr3", "NEF": "nef", "NRW": "nrw",
    "ARW": "arw", "ORF": "orf", "RW2": "rw2", "RAF": "raf", "PEF": "pef", "SRW": "srw",
}

# Takeout/Drive duplicate counters: "IMG_1(1).jpg" is the copy, "IMG_1.jpg" the name
# the camera or the user gave. Sorting the clean name first is stable and favours the
# original over a bulk re-saved duplicate. A trailing (YYYY) year is part of a real
# name ("Photo (2023).jpg"), never a counter: only the copy ("Photo (2023)(1).jpg")
# sorts after the original.
COUNTER_SUFFIX_RE = re.compile(r"\(\d+\)$")
_YEAR_PARENS_RE = re.compile(r"\((?:19|20)\d{2}\)$")

SIDECAR_MAX_READ = 262144  # sidecars are small text files; a bigger file only counts presence

# a people/face signal in a sidecar key or tag: "people", "PersonDisplayName",
# "faceRegions" match; "surface"/"interface" must not (letter boundaries).
_PEOPLE_RE = re.compile(r"(?<![a-z])(people|persons?|faces?|facial)(?![a-z])", re.IGNORECASE)

# XMP/AAE capture-date and GPS keys (attribute or element form, plist sibling form).
_DATE_KEYS = ("CreateDate", "DateCreated", "creationDate", "DateTimeOriginal")
_GPS_KEYS = ("GPSLatitude", "GPSLongitude")
_REGIONLIST_RE = re.compile(r"<[^>]*RegionList[^>]*>(.*?)</[^>]*RegionList[^>]*>", re.DOTALL)


def _split_camel(s):
    return re.sub(r"(?<=[a-z])(?=[A-Z])", " ", s)


def _has_value(v):
    """True when a sidecar value carries something (a name, a coordinate, tags)."""
    if v is None:
        return False
    if isinstance(v, bool):
        return v
    if isinstance(v, (int, float)):
        return v != 0
    if isinstance(v, str):
        return v.strip() != ""
    if isinstance(v, dict):
        return any(_has_value(x) for x in v.values())
    if isinstance(v, (list, tuple)):
        return any(_has_value(x) for x in v)
    return True


def _json_has_people(data):
    stack = [data]
    while stack:
        cur = stack.pop()
        if isinstance(cur, dict):
            for k, v in cur.items():
                if _PEOPLE_RE.search(_split_camel(str(k))) and _has_value(v):
                    return True
                stack.append(v)
        elif isinstance(cur, list):
            stack.extend(cur)
    return False


def _geo_has_coords(*candidates):
    """True when any Takeout geo block carries a real coordinate.

    Google writes 0.0/0.0 for unknown, so (0, 0) is Null Island, not a place;
    either axis alone still counts (the Equator and the Meridian are real).
    """
    for geo in candidates:
        if not isinstance(geo, dict):
            continue
        try:
            lat = float(geo.get("latitude") or 0)
            lon = float(geo.get("longitude") or 0)
        except (ValueError, TypeError):
            continue
        if lat != 0.0 or lon != 0.0:
            return True
    return False


def _xmp_values(text, key):
    """Candidate values for an XMP key: attribute values and element text."""
    vals = re.findall(r"(?<![A-Za-z0-9_.-])" + key + r"\s*=\s*\"([^\"]*)\"", text)
    vals += re.findall(r"(?<![A-Za-z0-9_.-])" + key + r"\s*=\s*'([^']*)'", text)
    vals += re.findall(r"<[^>]*?(?<![A-Za-z0-9_.-])" + key + r"[^>]*?>([^<]*)<", text)
    return vals


def _plist_values(text, key):
    """Candidate values for a plist/AAE `<key>` sibling (dates, coords, faces)."""
    vals = []
    for m in re.finditer(r"<key>\s*" + key + r"\s*</key>", text):
        nm = re.match(r"\s*<([A-Za-z0-9_.-]+)([^>]*)>", text[m.end():])
        if not nm or nm.group(2).strip().endswith("/"):
            continue
        rest = text[m.end() + nm.end():]
        close = "</" + nm.group(1) + ">"
        inner = rest[:rest.find(close)] if close in rest else rest[:2000]
        vals.append(re.sub(r"<[^>]*>", "", inner))
    return vals


def _is_date_value(v):
    v = v.strip()
    if not v:
        return False
    if ml.parse_dt(v) is not None:
        return True
    try:
        if float(v) > 0:  # numeric timestamp (Takeout/AAE style)
            return True
    except ValueError:
        pass
    m = re.search(r"([1-9]\d{3})[:\-](\d{2})[:\-](\d{2})", v)  # date-only YYYY-MM-DD
    if m:
        try:
            dt.date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
            return True
        except ValueError:
            pass
    return False


def _is_geo_value(v):
    try:
        return any(float(n) != 0.0 for n in re.findall(r"[-+]?\d+(?:\.\d+)?", v))
    except ValueError:
        return False


def _xmp_has_people(text):
    for m in _REGIONLIST_RE.finditer(text):  # a non-empty region list is faces
        if m.group(1).strip():
            return True
    names = set(re.findall(r"<\s*/?\s*([A-Za-z0-9_:.-]+)", text))
    names.update(re.findall(r"([A-Za-z0-9_:.-]+)\s*=", text))
    for name in names:
        base = name.split(":")[-1]
        if not _PEOPLE_RE.search(_split_camel(base)):
            continue
        vals = list(_xmp_values(text, base)) + list(_xmp_list_values(text, base))
        if any(v.strip() and v.strip() not in ("0", "0.0") for v in vals):
            return True
    for m in re.finditer(r"<key>([^<]*)</key>", text):  # AAE plist keys
        if not _PEOPLE_RE.search(_split_camel(m.group(1).strip())):
            continue
        nm = re.match(r"\s*<([A-Za-z0-9_.-]+)([^>]*)>", text[m.end():])
        if not nm or nm.group(2).strip().endswith("/"):
            continue
        rest = text[m.end() + nm.end():]
        close = "</" + nm.group(1) + ">"
        inner = rest[:rest.find(close)] if close in rest else rest[:2000]
        inner_text = re.sub(r"<[^>]*>", "", inner).strip()
        if inner_text and inner_text not in ("0", "0.0", "false", "False"):
            return True
    return False


def _parse_sidecar_date(v):
    """Earliest-usable datetime from one sidecar date candidate (XMP/AAE text or
    Takeout/AAE numeric timestamp), or None. Accepts exactly what _is_date_value
    accepts, so has_date and sidecar_dto never disagree."""
    v = v.strip()
    if not v or not _is_date_value(v):
        return None
    parsed = ml.parse_dt(v)
    if parsed is not None:
        return parsed[0]
    try:
        ts = float(v)
        if ts > 0:
            return dt.datetime.fromtimestamp(ts, dt.timezone.utc).replace(tzinfo=None)
    except (ValueError, OverflowError, OSError):
        pass
    m = re.search(r"([1-9]\d{3})[:\-](\d{2})[:\-](\d{2})", v)
    if m:
        try:
            return dt.datetime(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        except ValueError:
            pass
    return None


def sidecar_time(paths):
    """Earliest capture datetime from sidecar files (Takeout photoTakenTime,
    parseable XMP/AAE date), or None. Step 10 (older date wins) compares this
    when a copy has no embedded date."""
    best = None
    for p in paths or []:
        try:
            if ml.is_placeholder(p):
                # cloud placeholder: never read (a read would trigger the
                # download). The whole-unit gate normally holds the unit
                # back; this covers a file evicted between the gate and the
                # metadata read (P1), like sidecar_flags below.
                continue
            if os.path.getsize(p) > SIDECAR_MAX_READ:
                continue
            if p.lower().endswith(".json"):
                t = ml.read_takeout_time(p)
                cands = [t] if t is not None else []
            else:  # .xmp / .aae
                with open(p, encoding="utf-8", errors="replace") as f:
                    text = f.read(SIDECAR_MAX_READ)
                cands = [_parse_sidecar_date(v) for k in _DATE_KEYS
                         for v in _xmp_values(text, k) + _plist_values(text, k)]
            for t in cands:
                if t is not None and (best is None or t < best):
                    best = t
        except (OSError, ValueError, TypeError):
            continue
    return best


def sidecar_flags(paths):
    """(score, has_date, has_geo, has_people) summed over the unit's sidecar files.

    Presence alone counts 1 (the copy carries curation someone kept). A Takeout JSON
    adds for a capture timestamp, non-zero geoData (or geoDataExif when geoData is
    zeroed/unknown) and non-empty people/face tags; an XMP/AAE sidecar adds for a
    parseable capture-date value, numeric GPS values and non-empty person/face-region
    tags. Unreadable or huge files only count presence - they never break the scan.
    """
    score = 0
    has_date = has_geo = has_people = False
    for p in paths or []:
        score += 1
        try:
            st = os.stat(p)
        except OSError:
            continue
        try:
            if st.st_size > SIDECAR_MAX_READ:
                continue
            if ml.is_placeholder(p, st):
                # cloud placeholder: count presence only, never read (a read
                # would trigger the download). Keeper scoring runs BEFORE the
                # whole-unit gate, so no gate stands between this and the file.
                continue
            if p.lower().endswith(".json"):
                with open(p, encoding="utf-8") as f:
                    data = json.load(f)
                if not isinstance(data, dict):
                    continue
                if ml.read_takeout_time(p) is not None:
                    score += 1
                    has_date = True
                if _geo_has_coords(data.get("geoData"), data.get("geoDataExif")):
                    score += 1
                    has_geo = True
                if _json_has_people(data):
                    score += 2
                    has_people = True
            else:  # .xmp / .aae
                with open(p, encoding="utf-8", errors="replace") as f:
                    text = f.read(SIDECAR_MAX_READ)
                if any(_is_date_value(v) for k in _DATE_KEYS
                       for v in _xmp_values(text, k) + _plist_values(text, k)):
                    score += 1
                    has_date = True
                if any(_is_geo_value(v) for k in _GPS_KEYS
                       for v in _xmp_values(text, k) + _plist_values(text, k)):
                    score += 1
                    has_geo = True
                if _xmp_has_people(text):
                    score += 2
                    has_people = True
        except (OSError, ValueError, TypeError):
            continue
    return score, has_date, has_geo, has_people


def sidecar_description(paths):
    """True when a known sidecar carries a non-empty description field."""
    for p in paths or []:
        kind, content = _sidecar_content(p)
        if content is None:
            continue
        if kind == "json" and content.get("description"):
            return True
        if kind == "xmp" and content.get("description"):
            return True
    return False


# ---- sidecar content comparison (#589) --------------------------------------------
# Hints must fire only when a duplicate really holds curation the keeper does not.
# Known sidecars are parsed and compared field by field instead of by path (a
# Takeout JSON always has a different path from the keeper's own JSON). Unknown
# types (.aae) and unreadable/unparseable files keep the conservative warning.
_TAKEOUT_JSON_KEYS = frozenset({
    "title", "description", "favorited", "people", "geoData", "geoDataExif",
    "photoTakenTime", "creationTime",
})
_FIELD_ORDER = ("people", "GPS", "date", "description", "favorited",
                "rating", "label", "regions", "keywords")


def _round_coord(v):
    try:
        x = round(float(v), 4)
    except (TypeError, ValueError):
        return None
    return 0.0 if x == 0 else x


def _takeout_geo(data):
    for key in ("geoData", "geoDataExif"):
        geo = data.get(key)
        if not isinstance(geo, dict):
            continue
        try:
            lat = float(geo.get("latitude") or 0)
            lon = float(geo.get("longitude") or 0)
        except (TypeError, ValueError):
            continue
        if lat != 0.0 or lon != 0.0:
            rlat, rlon = _round_coord(lat), _round_coord(lon)
            if rlat is not None and rlon is not None:
                return (rlat, rlon)
    return None


def _takeout_date(data):
    pt = data.get("photoTakenTime")
    if not isinstance(pt, dict):
        return None
    try:
        ts = int(float(pt.get("timestamp")))
    except (TypeError, ValueError, OverflowError):
        return None
    return ts if ts > 0 else None


def _json_description(data):
    v = data.get("description")
    if isinstance(v, str):
        s = v.strip()
        if s:
            return ml.nfc(s)
    return None


def _json_favorited(data):
    v = data.get("favorited")
    if isinstance(v, bool):
        return v
    if isinstance(v, str):
        return v.strip().lower() in ("true", "1", "yes")
    return bool(v)


def _json_people_names(data):
    """Names/values under people/face keys, as a set (order and duplicates ignored)."""
    names = set()

    def collect(v):
        if isinstance(v, str):
            s = v.strip()
            if s:
                names.add(ml.nfc(s))
        elif isinstance(v, dict):
            nm = v.get("name")
            if isinstance(nm, str) and nm.strip():
                names.add(ml.nfc(nm.strip()))
            for k, val in v.items():
                if k == "name":
                    continue
                if _PEOPLE_RE.search(_split_camel(str(k))):
                    collect(val)
        elif isinstance(v, list):
            for x in v:
                collect(x)

    if isinstance(data, dict):
        for k, v in data.items():
            if _PEOPLE_RE.search(_split_camel(str(k))):
                collect(v)
    return names


def _origin_leaves(v):
    out = []
    if isinstance(v, dict):
        for _k, vv in v.items():
            out.extend(_origin_leaves(vv))
    elif isinstance(v, (list, tuple)):
        for x in v:
            out.extend(_origin_leaves(x))
    elif isinstance(v, (str, int, float)) and not isinstance(v, bool):
        s = str(v).strip()
        if s and s not in ("0", "None"):
            out.append(s)
    return out


def _takeout_origin(data):
    """Human form of Takeout's `googlePhotosOrigin` (e.g. mobileUpload / IOS_PHONE,
    thirdPartyApp: Apple Data and Privacy), or None when absent."""
    g = data.get("googlePhotosOrigin") if isinstance(data, dict) else None
    if not isinstance(g, dict):
        return None
    parts = []
    for key, val in g.items():
        leaves = _origin_leaves(val)
        if not leaves:
            parts.append(str(key))
        elif str(key) == "thirdPartyApp":
            parts.append(f"{key}: {' / '.join(leaves)}")
        else:
            parts.append(f"{key} / {' / '.join(leaves)}")
    return "; ".join(parts) if parts else None


def _xmp_clean_value(v):
    s = html.unescape(v or "")
    return " ".join(s.split())


def _xmp_list_values(text, key):
    """XMP values for a key: attribute/element text plus rdf:li items of a container."""
    vals = set()
    for v in _xmp_values(text, key):
        s = _xmp_clean_value(v)
        if s:
            vals.add(s)
    pat = re.compile(
        r"<[A-Za-z0-9_.-]*:?%s(?![A-Za-z0-9_.-])[^>]*>(.*?)</[A-Za-z0-9_.:-]*%s\s*>"
        % (re.escape(key), re.escape(key)), re.DOTALL)
    for m in pat.finditer(text):
        inner = m.group(1)
        items = re.findall(
            r"<[A-Za-z0-9_.-]*:?li(?![A-Za-z0-9_.-])[^>]*>(.*?)</[A-Za-z0-9_.:-]*li\s*>",
            inner, re.DOTALL)
        if items:
            for item in items:
                s = _xmp_clean_value(re.sub(r"<[^>]*>", " ", item))
                if s:
                    vals.add(s)
        else:
            s = _xmp_clean_value(re.sub(r"<[^>]*>", " ", inner))
            if s:
                vals.add(s)
    return vals


def _xmp_ratings(text):
    vals = set()
    for v in _xmp_values(text, "Rating"):
        s = _xmp_clean_value(v)
        if not s:
            continue
        try:
            n = int(float(s))
        except (TypeError, ValueError):
            vals.add(s)
            continue
        if n != 0:
            vals.add(str(n))
    return vals


def _xmp_labels(text):
    return {s for s in (_xmp_clean_value(v) for v in _xmp_values(text, "Label")) if s}


def _xmp_keywords(text):
    vals = set()
    for key in ("subject", "hierarchicalSubject", "Keywords"):
        vals |= _xmp_list_values(text, key)
    return vals


def _xmp_regions(text):
    vals = set()
    for m in _REGIONLIST_RE.finditer(text):
        inner = m.group(1)
        if not inner.strip():
            continue
        names = {s for s in (_xmp_clean_value(v) for v in _xmp_values(inner, "Name")) if s}
        if names:
            vals |= names
        else:
            canon = _xmp_clean_value(re.sub(r"<[^>]*>", " ", inner))
            if canon:
                vals.add(canon)
    tag_names = set(re.findall(r"<\s*/?\s*([A-Za-z0-9_:.-]+)", text))
    tag_names.update(re.findall(r"([A-Za-z0-9_:.-]+)\s*=", text))
    for name in tag_names:
        base = name.split(":")[-1]
        if not _PEOPLE_RE.search(_split_camel(base)):
            continue
        cand = list(_xmp_values(text, base)) + list(_xmp_list_values(text, base))
        for v in cand:
            s = _xmp_clean_value(v)
            if s and s not in ("0", "0.0", "false", "False"):
                vals.add(s)
    return vals


_XMP_DESC_RE = re.compile(
    r"<(?![^>]*rdf:Description)(?:[A-Za-z0-9_.-]+:)?description"
    r"(?![A-Za-z0-9_.-])[^>]*>(.*?)</(?:[A-Za-z0-9_.:-]+:)?description\s*>",
    re.IGNORECASE | re.DOTALL)


def _xmp_description(text):
    """dc:description / xmp:Description values (never rdf:Description blocks)."""
    vals = set()
    for m in _XMP_DESC_RE.finditer(text):
        inner = m.group(1)
        items = re.findall(
            r"<[A-Za-z0-9_.-]*:?li(?![A-Za-z0-9_.-])[^>]*>(.*?)</[A-Za-z0-9_.:-]*li\s*>",
            inner, re.DOTALL)
        if items:
            for item in items:
                s = _xmp_clean_value(re.sub(r"<[^>]*>", " ", item))
                if s:
                    vals.add(s)
        else:
            s = _xmp_clean_value(re.sub(r"<[^>]*>", " ", inner))
            if s:
                vals.add(s)
    for m in re.finditer(r"(?:dc|xmp|photoshop):description\s*=\s*[\"']([^\"']*)[\"']",
                         text, re.IGNORECASE):
        s = _xmp_clean_value(m.group(1))
        if s:
            vals.add(s)
    return vals


def _xmp_sidecar_content(text):
    return {"rating": _xmp_ratings(text), "label": _xmp_labels(text),
            "regions": _xmp_regions(text), "keywords": _xmp_keywords(text),
            "description": _xmp_description(text)}


def _sidecar_content(path):
    """(kind, parsed content) for a sidecar; content None when unknown/unreadable.

    .json is parsed as a Google Takeout JSON (description, favorited, people as a
    set, rounded GPS, photoTakenTime); .xmp carries rating/label/regions/keywords.
    Everything else (e.g. .aae) is 'other' and never read."""
    lower = path.lower()
    if lower.endswith(".json"):
        kind = "json"
    elif lower.endswith(".xmp"):
        kind = "xmp"
    else:
        return "other", None
    try:
        st = os.stat(path)
    except OSError:
        return kind, None
    if st.st_size > SIDECAR_MAX_READ:
        return kind, None
    if ml.is_placeholder(path, st):
        return kind, None
    try:
        if kind == "json":
            with open(path, encoding="utf-8") as f:
                data = json.load(f)
            if not isinstance(data, dict) or not any(k in data for k in _TAKEOUT_JSON_KEYS):
                return kind, None
            return kind, {
                "description": _json_description(data),
                "favorited": _json_favorited(data),
                "people": _json_people_names(data),
                "gps": _takeout_geo(data),
                "date": _takeout_date(data),
                "origin": _takeout_origin(data),
            }
        with open(path, encoding="utf-8", errors="replace") as f:
            text = f.read(SIDECAR_MAX_READ)
        if "<" not in text:
            return kind, None
        return kind, _xmp_sidecar_content(text)
    except (OSError, ValueError, TypeError, json.JSONDecodeError,
            RecursionError, MemoryError):
        return kind, None


def _keeper_sidecar_state(keeper):
    state = {
        "paths": set(keeper.get("sidecars") or []),
        "unreadable": set(),
        "json": {"description": set(), "favorited": False, "people": set(),
                 "gps": set(), "date": set()},
        "xmp": {"rating": set(), "label": set(), "regions": set(), "keywords": set(),
                "description": set()},
    }
    for sc in keeper.get("sidecars") or []:
        kind, content = _sidecar_content(sc)
        if kind == "other":
            continue
        if content is None:
            state["unreadable"].add(kind)
            continue
        if kind == "json":
            j = state["json"]
            if content["description"] is not None:
                j["description"].add(content["description"])
            if content["favorited"]:
                j["favorited"] = True
            j["people"] |= content["people"]
            if content["gps"] is not None:
                j["gps"].add(content["gps"])
            if content["date"] is not None:
                j["date"].add(content["date"])
        else:
            x = state["xmp"]
            for f in ("rating", "label", "regions", "keywords", "description"):
                x[f] |= content[f]
    return state


def _fmt_coords(coords):
    return ", ".join(f"{lat:.4f},{lon:.4f}" for lat, lon in sorted(coords))


def _fmt_date(ts):
    try:
        return dt.datetime.fromtimestamp(ts, dt.timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
    except (OverflowError, OSError, ValueError):
        return str(ts)


def _fmt_dates(ts_set):
    return ", ".join(_fmt_date(t) for t in sorted(ts_set))


def sidecar_review(keeper, members, skip_fields=()):
    """(hints, conflicts) for sidecars a loser carries that the keeper lacks.

    Content of known sidecars is compared against the keeper's own sidecars (and
    embedded flags for GPS/date); a field already reported by the group's merge
    hints is skipped. Conflicting values (both sides have the field, different
    values) are recorded separately for the summary; the keeper is never changed.
    """
    state = _keeper_sidecar_state(keeper)
    skip = set(skip_fields or ())
    keeper_has_geo = bool(keeper.get("gps") or keeper.get("sidecar_geo")
                          or state["json"]["gps"])
    keeper_has_date = bool(keeper.get("dto") or keeper.get("sidecar_dto")
                           or keeper.get("sidecar_date") or state["json"]["date"])
    hints = []
    conflicts = []
    for m in members:
        if m.get("keeper") or not m.get("sidecars"):
            continue
        for sc in m["sidecars"]:
            if sc in state["paths"]:
                continue
            kind, content = _sidecar_content(sc)
            if kind == "other" or content is None or kind in state["unreadable"]:
                hints.append(f"sidecar {sc} from {m['path']} the keeper lacks "
                              f"(ratings/labels may live there - merge before deleting the quarantine)")
                continue
            missing = set()
            if kind == "json":
                j = state["json"]
                if content["description"] is not None:
                    if not j["description"]:
                        missing.add("description")
                    elif content["description"] not in j["description"]:
                        conflicts.append(f"description from {m['path']} differs from the keeper")
                if content["favorited"] and not j["favorited"]:
                    missing.add("favorited")
                if content["people"] - j["people"]:
                    missing.add("people")
                if content["gps"] is not None:
                    if not keeper_has_geo:
                        missing.add("GPS")
                    elif j["gps"] and content["gps"] not in j["gps"]:
                        conflicts.append(
                            f"GPS from {m['path']}: keeper {_fmt_coords(j['gps'])} "
                            f"vs duplicate {_fmt_coords({content['gps']})}")
                if content["date"] is not None:
                    if not keeper_has_date:
                        missing.add("date")
                    elif j["date"] and content["date"] not in j["date"]:
                        conflicts.append(
                            f"capture date from {m['path']}: keeper {_fmt_dates(j['date'])} "
                            f"vs duplicate {_fmt_date(content['date'])}")
            else:
                x = state["xmp"]
                if content["rating"]:
                    if not x["rating"]:
                        missing.add("rating")
                    elif content["rating"] != x["rating"]:
                        conflicts.append(
                            f"rating from {m['path']}: keeper {', '.join(sorted(x['rating']))} "
                            f"vs duplicate {', '.join(sorted(content['rating']))}")
                if content["label"] - x["label"]:
                    missing.add("label")
                if content["regions"] - x["regions"]:
                    missing.add("regions")
                if content["keywords"] - x["keywords"]:
                    missing.add("keywords")
                if content["description"]:
                    if not x["description"]:
                        missing.add("description")
                    elif content["description"] - x["description"]:
                        conflicts.append(f"description from {m['path']} differs from the keeper")
            for f in list(missing):
                if f in skip or (f == "regions" and "people" in skip):
                    missing.discard(f)
            if missing:
                fields = [f for f in _FIELD_ORDER if f in missing]
                hints.append(f"sidecar {sc} from {m['path']} the keeper lacks: "
                              f"{', '.join(fields)} (merge before deleting the quarantine)")
    return hints, conflicts


def _hint_fields(hint):
    """Field names a metadata hint names (used by summary.txt per-field counts)."""
    if hint.startswith("GPS from "):
        return {"GPS"}
    if hint.startswith("capture date from "):
        return {"date"}
    if hint.startswith("people/face tags from "):
        return {"people"}
    if hint.startswith("sidecar "):
        marker = " the keeper lacks: "
        if marker in hint:
            tail = hint.split(marker, 1)[1].split(" (", 1)[0]
            return {f.strip() for f in tail.split(",") if f.strip()}
        return {"sidecar"}
    return set()


def real_image_ext(u):
    """Image format from the real file type (exiftool FileType), not the extension."""
    ft = str(u.get("filetype") or "").strip().upper()
    if ft in FILETYPE_IMAGE_EXT:
        return FILETYPE_IMAGE_EXT[ft]
    return ext(u["path"])


def codec_id(u):
    """Codec identity used to decide whether bitrate/size are comparable."""
    if u["kind"] == "image":
        e = real_image_ext(u)
        return {"jpeg": "jpg", "tiff": "tif", "heif": "heic"}.get(e, e)
    return u["codec"].lower().strip()


def codec_class(u):
    if u["kind"] == "image":
        return CODEC_CLASS_IMAGE.get(real_image_ext(u), 1)
    c = u["codec"].lower().strip()
    if any(c.startswith(x) for x in CODEC_CLASS_VIDEO_LOSSLESS):
        return 3
    if any(c.startswith(x) for x in CODEC_CLASS_VIDEO_CAMERA) and not u["transcoded"]:
        return 2
    return 1


def is_reference(u, refs):
    # PATH-P11: realpath + NFC + casefold (a reference folder spelled with
    # different case/NFD bytes, or reached through a symlink, still protects
    # its files: they are never moved). Fail-closed on case-sensitive volumes.
    return any(ml.path_inside(u["path"], r) for r in refs)


def collapse_physical_aliases(units, refs):
    """Collapse units whose main file is the same PHYSICAL file reached through
    a second path (junction, Windows admin share, subst drive, POSIX bind
    mount, or a real hard link with st_nlink > 1).

    Real hard links share (st_dev, st_ino) with their sibling name: they are
    the same physical file, so the extra names are reported as aliases and
    never grouped as duplicates or quarantined (the data stays in place under
    every name). The representative preferred is a reference-folder path when
    one exists (its protection must survive), else the lexicographic path.
    Returns (kept_units, aliases) with aliases = [{"path", "kept"}] sorted by
    path so output is deterministic and independent of walk order.
    """
    n = len(units)
    parent = list(range(n))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    def union(a, b):
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[rb] = ra

    owner = {}
    for i, u in enumerate(units):
        for k in ml.physical_file_keys(u["path"]):
            if k in owner:
                union(i, owner[k])
            else:
                owner[k] = i
    groups = defaultdict(list)
    for i in range(n):
        groups[find(i)].append(i)
    keep, aliases = set(), []
    for idxs in groups.values():
        if len(idxs) == 1:
            keep.add(idxs[0])
            continue
        ranked = sorted(idxs, key=lambda i: (_unit_in_takeout_trash(units[i]),
                                             0 if is_reference(units[i], refs) else 1,
                                             pathkey(units[i]), i))
        canon = ranked[0]
        keep.add(canon)
        for i in ranked[1:]:
            aliases.append({"path": units[i]["path"], "kept": units[canon]["path"]})
    aliases.sort(key=lambda a: os.path.normpath(a["path"]))
    return [u for i, u in enumerate(units) if i in keep], aliases


def rate(u):
    """bitrate (video, bit/s) or file size (image, bytes)."""
    if u["kind"] == "video":
        return u["size"] * 8 / u["duration"] if u["duration"] else 0
    return u["size"]


def meta_richness(u):
    return u["meta_score"] + u.get("sidecar_score", 1 if u["sidecars"] else 0)


def capture_ts(u):
    """Earliest plausible capture timestamp: embedded date and sidecar date,
    whichever is earlier (both local wall-clock strings in the plan)."""
    vals = []
    for key in ("dto", "sidecar_dto"):
        v = u.get(key)
        if v:
            try:
                vals.append(dt.datetime.fromisoformat(v).timestamp())
            except ValueError:
                pass
    return min(vals) if vals else None


INFO_FIELDS = ("embedded_date", "sidecar_date", "GPS", "people", "description", "camera_make")


def info_fields(u):
    """Distinct information types the copy carries (keeper ranking metadata)."""
    out = set()
    if u.get("dto"):
        out.add("embedded_date")
    if u.get("sidecar_date") or u.get("sidecar_dto"):
        out.add("sidecar_date")
    if u.get("gps") or u.get("sidecar_geo"):
        out.add("GPS")
    if u.get("sidecar_people"):
        out.add("people")
    if u.get("sidecar_description"):
        out.add("description")
    if u.get("make"):
        out.add("camera_make")
    return out


def pathkey(u):
    return os.path.normpath(u["path"]).replace(os.sep, "/")


def same_codec_group(group_units):
    """Step 6 applies only when ALL members share one codec (keeps the order a strict total order)."""
    return len({codec_id(u) for u in group_units}) == 1


def has_counter_suffix(path):
    """True when the file stem ends in a Takeout/Drive duplicate counter (N)."""
    stem = os.path.splitext(os.path.basename(path))[0]
    if _YEAR_PARENS_RE.search(stem):
        return False
    return bool(COUNTER_SUFFIX_RE.search(stem))


def _unit_in_takeout_trash(u):
    return ml.in_takeout_trash(u.get("path"), u.get("root"))


def same_capture_format_rank(u):
    """Original-capture format preference for a same-capture group (#675): a real
    HEIC/HEIF wins over a JPEG, and JPEG bytes in a .heic file (Google Photos
    low-res copy) rank last. Only consulted when the group is a same-capture
    class; normal groups keep the existing keeper order unchanged."""
    if u.get("kind") != "image":
        return 0
    real = real_image_ext(u)
    extp = ext(u.get("path", ""))
    if extp in ("heic", "heif") and real in ("jpg", "jpeg"):
        return 0
    if real in ("heic", "heif"):
        return 2
    return 1


def keeper_sort_key(u, refs, use_rate, same_capture=False):
    """Ascending tuple: sorted(units, key=...) puts the keeper FIRST. Most important first;
    bigger-is-better values are negated, so only older date and path compare ascending."""
    ts = capture_ts(u)
    has_date = bool(u["dto"]) or bool(u.get("sidecar_date"))
    return (_unit_in_takeout_trash(u), -is_reference(u, refs), -u["pixels"], -u["bitdepth"],
            -(same_capture_format_rank(u) if same_capture else 0),
            -(not u["transcoded"]), -has_date, -codec_class(u),
            -(rate(u) if use_rate else 0), -bool(u["live"]), -len(info_fields(u)),
            -meta_richness(u), ts is None, ts or 0.0, has_counter_suffix(u["path"]), pathkey(u))


KEY_NAMES = ["Takeout trash", "reference", "pixels", "bit depth", "same-capture format",
             "camera original", "capture date present", "codec class", "bitrate/size",
             "Live Photo", "metadata", "metadata", "capture date", "capture date",
             "source name", "path"]


def keeper_compare(win, lose, refs, use_rate, same_capture=False):
    """(component, reason) for the first component where `lose` lost to `win`."""
    ka = keeper_sort_key(win, refs, use_rate, same_capture=same_capture)
    kb = keeper_sort_key(lose, refs, use_rate, same_capture=same_capture)
    for n, (x, y) in enumerate(zip(ka, kb)):
        if x != y:
            name = KEY_NAMES[n]
            break
    else:
        return "identical", "same path"
    reasons = {
        "Takeout trash": "inside the Google Takeout trash folder (a copy outside it is preferred)",
        "reference": "not under a --reference folder",
        "pixels": f"fewer pixels {lose['w']}x{lose['h']} < {win['w']}x{win['h']}",
        "bit depth": f"lower bit depth {lose['bitdepth']} < {win['bitdepth']}",
        "same-capture format": "not the original capture format (JPEG bytes in .heic / low-res copy)",
        "camera original": "re-encoded by a service/tool (not the camera original)",
        "capture date present": "no capture date (the other copy is dated)",
        "codec class": f"lower codec class {codec_class(lose)} < {codec_class(win)} "
                       f"({codec_id(lose) or '?'} vs {codec_id(win) or '?'})",
        "bitrate/size": (f"lower bitrate {rate(lose) / 1e6:.2f} < {rate(win) / 1e6:.2f} Mbit/s"
                         if win["kind"] == "video" else f"smaller file {lose['size']} < {win['size']} bytes"),
        "Live Photo": "no Live Photo pair",
        "metadata": (f"less metadata {len(info_fields(lose))} info field(s) < "
                     f"{len(info_fields(win))} info field(s) {sorted(info_fields(lose))} < "
                     f"{sorted(info_fields(win))}" if info_fields(lose) != info_fields(win)
                     else f"less metadata {meta_richness(lose)} < {meta_richness(win)}"),
        "capture date": "later or missing capture date",
        "source name": "duplicate-counter suffix in the file name (Takeout/Drive copy)",
        "path": "path sorts later (final tie-break)",
    }
    return name, reasons[name]


def rank_group(group_units, refs, same_capture=False):
    """Deterministic order, best keeper first. Returns (ranked, use_rate)."""
    use_rate = same_codec_group(group_units)
    return sorted(group_units,
                  key=lambda u: keeper_sort_key(u, refs, use_rate, same_capture=same_capture)), use_rate


# ------------------------------------------------------------------ same-capture class (#675)
# Apple ContentIdentifier + DateTimeOriginal(+offset) + camera model identifies two
# stills taken by the same capture (a HEIC original and a Google Photos low-res
# JPEG-in-.heic copy). Metadata alone is only a CANDIDATE: the existing perceptual
# check must confirm the same picture (allowing resize/rotation/format) before the
# pair is treated as duplicates; a same-ID pair that fails it (edit/crop/burst or a
# stray collision) is listed as related, never actionable. Orphans (one still with
# a JPEG-in-.heic name but no same-ID partner) are never candidates at all.
def _same_capture_key(u):
    if u.get("kind") != "image":
        return None
    # Strict Apple ContentIdentifier when describe() provided it; plain test
    # dicts that only carry `cid` keep working. A MediaGroupUUID alone is never
    # enough for same-capture (it identifies a Live pair, not a capture).
    cid = u["content_identifier"] if "content_identifier" in u else u.get("cid")
    dto = u.get("dto")
    model = re.sub(r"\s+", " ", str(u.get("model") or "").strip()).casefold()
    if not cid or not dto or not model:
        return None
    off = u["capture_offset"] if "capture_offset" in u else u.get("dto_offset")
    return (str(cid), str(dto), off, model)


def _rot_dims(dims, rot):
    try:
        odd = (int(rot) % 180) == 90
    except (TypeError, ValueError):
        odd = False
    return (dims[1], dims[0]) if odd else dims


def _same_capture_confirm(A, B, skip_rot0=False):
    """(verdict, evidence/why) for a same-capture candidate pair.

    Applies the existing cheap gates first (burst guard + pHash band, evaluated
    on the rotated candidate when needed) and then the existing tile/local-detail
    comparison (simlib.compare_frames), trying 90/180/270-degree rotations for a
    copy whose orientation was lost. Returns ("same", evidence) only when the
    existing perceptual check confirms the same picture, else ("related", why)."""
    dims_a, dims_b = (A.get("w") or 0, A.get("h") or 0), (B.get("w") or 0, B.get("h") or 0)
    if not (dims_a[0] and dims_a[1] and dims_b[0] and dims_b[1]):
        return "related", "same capture ID but image dimensions unknown (visual check not possible)"
    if burst_guard(A, B):
        sa = str(A.get("subsec") or "").strip()
        sb = str(B.get("subsec") or "").strip()
        # Only a differing subsecond on BOTH sides is a burst/retake veto. A copy
        # that lost SubSecTimeOriginal (empty on one side) must still reach the
        # visual confirmation - the copy is often the Takeout JPEG-in-.heic one.
        if sa and sb:
            return "related", (f"same capture ID but visually different: separate shots "
                               f"(capture times {A['dto']}.{sa} vs {B['dto']}.{sb}) "
                               f"- burst or retake")
    aspect_a = dims_a[0] / dims_a[1]
    best = None
    aspect_bad = False
    decode_failed = False
    rots = (90, 180, 270) if skip_rot0 else (0, 90, 180, 270)

    def _phash(u, rot):
        if rot == 0 and (u.get("feat") or {}).get("img"):
            return u["feat"]["img"][0]
        g = sl.decode(u["path"], 32, 32, "gray", rot=rot)
        return sl.phash_from(g) if g else None

    pa = _phash(A, 0)
    for rot in rots:
        rb = _rot_dims(dims_b, rot)
        aspect_b = rb[0] / rb[1]
        if abs(aspect_a - aspect_b) > 0.02 * max(aspect_a, aspect_b):
            aspect_bad = True
            continue
        pb = _phash(B, rot)
        if pa is None or pb is None:
            decode_failed = True
            continue
        d = sl.ham(pa, pb)
        if d > sl.SAME_PHASH:
            # existing _image_gates band: >12 bits is a different picture,
            # SAME_PHASH < d <= 12 is only a similar picture (related, never same)
            detail = (f"similar picture (pHash {d})" if d <= 12
                      else f"pHash {d} away (different picture)")
            detail = detailsuffix(detail, rot)
            rank = (999, float(d), 999.0)
            if best is None or rank < best[0]:
                best = (rank, detail)
            continue
        try:
            c = sl.compare_frames(A["path"], B["path"], dims_a, dims_b, rot_b=rot)
        except Exception:
            c = None
        if not c:
            decode_failed = True
            continue
        if c.get("same"):
            ev = (f"same capture (ContentIdentifier match, same DateTimeOriginal+offset, "
                  f"same camera model); pHash {d}, tiles max {c['max_tile']} mean {c['mean']} "
                  f"bias {c['bias']} @ {c['size']}, local detail {c['local']} @ {c['local_size']}")
            if rot:
                ev += f" (copy rotated {rot} deg to match)"
            if c.get("dark"):
                ev += " (dark-frame mean relaxed)"
            if c.get("local_aligned"):
                ev += " (local detail aligned)"
            return "same", ev
        if c.get("local_veto") and c.get("local") is None:
            detail = (f"local detail not verified at {c.get('local_size') or 'native size'} "
                      f"(decode failed)")
        elif c.get("local_veto"):
            detail = (f"local detail differs at {c.get('local_size')} "
                      f"(block {c.get('local')} > {sl.LOCAL_MAX:g})")
        else:
            detail = (f"{c.get('bad_tiles')} tile(s) differ (max {c.get('max_tile')}, "
                      f"mean {c.get('mean')}, tonal bias {c.get('bias')})")
        rank = (c.get("bad_tiles") if c.get("bad_tiles") is not None else 999,
                c.get("max_tile") if c.get("max_tile") is not None else 999.0,
                c.get("mean") if c.get("mean") is not None else 999.0)
        if best is None or rank < best[0]:
            best = (rank, detailsuffix(detail, rot))
    if best is not None:
        return "related", "same capture ID but visually different: " + best[1]
    if decode_failed:
        return "related", "same capture ID but visual check failed (decode failed)"
    if aspect_bad:
        return "related", "same capture ID but visually different: different framing/aspect"
    return "related", "same capture ID but visually different"


def detailsuffix(detail, rot):
    return detail + (f" (after rotating copy {rot} deg)" if rot else "")


def _unit_origin(u):
    """googlePhotosOrigin text from the unit's Takeout JSON sidecar, or None."""
    for sc in u.get("sidecars") or []:
        if not str(sc).lower().endswith(".json"):
            continue
        try:
            kind, content = _sidecar_content(sc)
        except Exception:
            continue
        if kind == "json" and content and content.get("origin"):
            return content["origin"]
    return None


# ------------------------------------------------------------------ related report
# Issue #75: at library scale the related list had thousands of pairs but report.html
# showed only the first 500, sorted by path. Related pairs are now ordered by RISK
# (closest to "same" first), template series (many files all related to each other,
# e.g. the same card layout with different text: pHash close but every tile differs)
# collapse into one expandable block, and the html paginates instead of capping.
# report.csv keeps every pair. Risk/series are derived from the pair's own "why"
# (plus its paths), so old plans without the keys still render.
RELATED_PAGE_SIZE = 100   # flat (non-series) pairs per html page; every pair stays reachable
SERIES_MIN_MEMBERS = 4    # a connected related component this big collapses into one block

_RELATED_PHASH_RE = re.compile(r"\(pHash (\d+)\)")
_RELATED_TILE_RE = re.compile(r"(\d+) tile\(s\) differ \(max ([\d.]+), mean ([\d.]+), tonal bias ([\d.]+)\)")


def related_category(why):
    """Coarse kind of a related pair, used to keep series homogeneous."""
    if why.startswith("separate shots"):
        return "burst"
    if why.startswith("looks alike but"):
        return "edit"
    if "framing/aspect" in why:
        return "framing"
    if why.startswith("similar picture"):
        return "similar"
    if why.startswith("same scenes"):
        return "trim"
    if why.startswith("video looks alike"):
        return "videolook"
    return "other"


def related_risk(why):
    """Higher = closer to "same" = review first. Pure function of the pair's "why"."""
    m = _RELATED_TILE_RE.search(why)
    if m:
        mx, mean, bias = float(m.group(2)), float(m.group(3)), float(m.group(4))
        close = max(mx / sl.SAME_MAX_TILE, mean / sl.SAME_MEAN, bias / sl.SAME_BIAS, 1.0)
        return round(0.6 / close, 4)
    m = _RELATED_PHASH_RE.search(why)
    if m:
        base = max(0.0, 1.0 - int(m.group(1)) / 16.0)
        if "framing/aspect" in why:
            base *= 0.6
        return round(min(base, 0.6), 4)
    if why.startswith("separate shots"):
        return 0.05
    if why.startswith("same scenes"):
        return 0.5
    if why.startswith("video looks alike"):
        if "audio" in why and "frame" not in why:
            return 0.6
        if "frame" in why:
            return 0.35
        return 0.4
    return 0.3


def _rel_members(r):
    """All file paths a related record stands for (#507).

    Legacy 1-a-1 pairs carry only a/b; a compact class-pair record carries
    members_a/members_b so every file stays reachable without materialising
    the |A| x |B| Cartesian product.
    """
    if "members_a" in r or "members_b" in r:
        return list(r.get("members_a") or []) + list(r.get("members_b") or [])
    return [r["a"], r["b"]]


def _rel_pair_count(r):
    """Number of underlying file pairs a related record represents (#507)."""
    if "pair_count" in r:
        try:
            return max(1, int(r["pair_count"]))
        except (TypeError, ValueError):
            pass
    if "members_a" in r or "members_b" in r:
        ma = r.get("members_a") or [r["a"]]
        mb = r.get("members_b") or [r["b"]]
        return max(1, len(ma) * len(mb))
    return 1


# Stable related category codes (#587). The order is ACTIONABILITY: the pairs
# most likely to need a decision come first and expected burst/retake pairs
# last. report.csv carries the code; plan.json keeps its existing fields/order.
RELATED_CODES = (
    "chained_same",            # looks the same but not grouped (chained match)
    "edited_or_reencoded",     # looks alike, tiles/local detail differ
    "similar_picture",         # similar picture (pHash)
    "different_framing",       # similar picture, different framing/aspect
    "same_scenes_diff_length", # same scenes, different length (video trim)
    "video_looks_alike",       # video looks alike but a frame/audio differs
    "other",                   # unclassified/legacy why text
    "separate_shot_burst",     # separate shots (capture times differ), burst/retake
)
_RELATED_CODE_RANK = {c: i for i, c in enumerate(RELATED_CODES)}
RELATED_ACTIONABLE_EXCLUDES = ("separate_shot_burst",)
CSV_COLUMNS = ["group", "tier", "action", "path", "resolution", "size_bytes", "duration",
               "codec", "capture_date", "gps", "reason", "evidence", "risk", "series",
               "category", "partner_path"]


def related_code(why):
    """Stable category code for a related pair's `why` text (#587)."""
    w = why or ""
    if w.startswith("looks the same"):
        return "chained_same"
    if w.startswith("looks alike"):
        return "edited_or_reencoded"
    if "framing/aspect" in w:
        return "different_framing"
    if w.startswith("similar picture"):
        return "similar_picture"
    if w.startswith("same scenes"):
        return "same_scenes_diff_length"
    if w.startswith("video looks alike"):
        return "video_looks_alike"
    if w.startswith("separate shots"):
        return "separate_shot_burst"
    return "other"


def related_sort_key(r):
    """Actionability order for related output (#587): category, then risk desc."""
    try:
        risk = float(r.get("risk") or 0)
    except (TypeError, ValueError):
        risk = 0.0
    return (_RELATED_CODE_RANK[related_code(r.get("why", ""))], -risk,
            r.get("a", ""), r.get("b", ""), r.get("why", ""))


def related_counts(rel):
    """Counts by category/series for summary.txt and dry-run output (#587)."""
    by_pairs = {c: 0 for c in RELATED_CODES}
    by_records = {c: 0 for c in RELATED_CODES}
    total_pairs = total_records = non_series_pairs = 0
    series = set()
    has_compact = False
    for r in rel:
        code = related_code(r.get("why", ""))
        n = _rel_pair_count(r)
        total_pairs += n
        total_records += 1
        by_pairs[code] += n
        by_records[code] += 1
        if r.get("series"):
            series.add(r["series"])
        else:
            non_series_pairs += n
        if "members_a" in r or "members_b" in r:
            has_compact = True
    actionable_pairs = total_pairs - sum(by_pairs[c] for c in RELATED_ACTIONABLE_EXCLUDES)
    actionable_records = total_records - sum(by_records[c] for c in RELATED_ACTIONABLE_EXCLUDES)
    return {
        "total_pairs": total_pairs, "total_records": total_records,
        "actionable_pairs": actionable_pairs, "actionable_records": actionable_records,
        "non_series_pairs": non_series_pairs, "series": len(series),
        "by_category_pairs": by_pairs, "by_category_records": by_records,
        "has_compact": has_compact,
    }


def _related_why_cell(r):
    """Human `reason` cell for one related record (class-pair detail kept)."""
    why_cell = r.get("why", "")
    if "members_a" in r or "members_b" in r:
        # Compact class pair (#507): one line per class pair, with the
        # count and every member path, never |A| x |B| CSV rows.
        ma = list(r.get("members_a") or [r.get("a")])
        mb = list(r.get("members_b") or [r.get("b")])
        why_cell = (f"{why_cell} [class pair {len(ma)}x{len(mb)} = "
                    f"{_rel_pair_count(r)} pairs; members: "
                    + " | ".join(ma + mb) + "]")
    return why_cell


def related_csv_rows(rel, detail="full"):
    """report.csv rows (dicts keyed by CSV_COLUMNS) ordered by actionability (#587).

    detail="full": one row per related record.
    detail="series": one representative row per series (counts/size in
    reason/evidence) plus one row per non-series record; plan.json is untouched.
    """
    ordered = sorted(rel, key=related_sort_key)
    if detail == "series":
        units = []
        series_recs = defaultdict(list)
        for r in ordered:
            sid = r.get("series")
            if sid:
                series_recs[sid].append(r)
            else:
                units.append((related_sort_key(r), "", [r]))
        for sid, recs in series_recs.items():
            recs.sort(key=related_sort_key)
            units.append((related_sort_key(recs[0]), sid, recs))
        units.sort(key=lambda u: (u[0], u[1]))
    else:
        units = [(related_sort_key(r), "", [r]) for r in ordered]
    rows = []
    for _key, _sid, recs in units:
        rep = recs[0]
        sid = rep.get("series")
        why_cell = _related_why_cell(rep)
        evidence = rep.get("why", "")
        try:
            risk = max(float(x.get("risk") or 0) for x in recs)
        except (TypeError, ValueError):
            risk = 0.0
        if detail == "series" and sid:
            members = set()
            pairs = 0
            for x in recs:
                members.update(_rel_members(x))
                pairs += _rel_pair_count(x)
            cats = sorted({related_code(x.get("why", "")) for x in recs},
                          key=lambda c: _RELATED_CODE_RANK[c])
            summ = (f"series {sid}: {pairs} pair(s), {len(members)} file(s), "
                    f"{len(recs)} record(s); categories: {','.join(cats)}")
            why_cell = f"{why_cell} [{summ}]"
            evidence = f"{evidence} [{summ}]"
        rows.append({
            "group": "", "tier": "related", "action": "review",
            "path": rep.get("a", ""), "resolution": "", "size_bytes": "",
            "duration": "", "codec": "", "capture_date": "", "gps": "",
            "reason": why_cell, "evidence": evidence,
            "risk": f"{risk:.3f}", "series": sid or "",
            "category": related_code(rep.get("why", "")),
            "partner_path": rep.get("b", ""),
        })
    return rows


def related_summary_lines(rel, detail="full", csv_rows=None, rows=None):
    """summary.txt / dry-run lines: total, actionable, category and series counts."""
    c = related_counts(rel)
    if rows is None:
        if detail == "full":
            row_counts = dict(c["by_category_records"])
            if csv_rows is None:
                csv_rows = c["total_records"]
        else:
            rows = related_csv_rows(rel, detail)
    if rows is not None:
        row_counts = {code: 0 for code in RELATED_CODES}
        for row in rows:
            row_counts[row["category"]] += 1
        if csv_rows is None:
            csv_rows = len(rows)
    lines = [
        (f"related (review only, never moved): {c['total_pairs']} pair(s)"
         + (f" in {c['total_records']} record(s)" if c["has_compact"] else "")
         + f", in {c['series']} series + {c['non_series_pairs']} single pair(s)"),
        (f"related actionable (excludes {','.join(RELATED_ACTIONABLE_EXCLUDES)}): "
         f"{c['actionable_pairs']} pair(s)"),
        ("related by category: " + ", ".join(
            f"{code} {row_counts[code]}" for code in RELATED_CODES)),
        ("related by category pairs: " + ", ".join(
            f"{code} {c['by_category_pairs'][code]}" for code in RELATED_CODES)),
        (f"related report.csv rows: {csv_rows} (detail {detail}; "
         f"plan.json keeps {c['total_records']} record(s))"),
    ]
    return lines


def assign_series(rel):
    """{(a, b): series_id} for pairs in a large homogeneous related component.

    Union-find over the related graph, edges kept within one category so a burst
    cluster never merges with an edit cluster through a shared file. Compact
    class-pair records (#507) connect every member of both classes (the record
    is one node per file, not the full Cartesian product). Components
    with >= SERIES_MIN_MEMBERS members collapse into one expandable html block
    (S1, S2, ... ordered by size, then first path). Deterministic.
    """
    parent = {}

    def find(x):
        parent.setdefault(x, x)
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    for r in rel:
        c = related_category(r["why"])
        ms = _rel_members(r)
        if not ms:
            continue
        root = find((c, ms[0]))
        for p in ms[1:]:
            b = find((c, p))
            if root != b:
                parent[max(root, b)] = min(root, b)
                root = find((c, ms[0]))
    members = defaultdict(set)
    comp_of = {}
    for r in rel:
        ms = _rel_members(r)
        if not ms:
            continue
        k = find((related_category(r["why"]), ms[0]))
        comp_of[(r["a"], r["b"])] = k
        for p in ms:
            members[k].add(p)
    big = sorted((k for k, m in members.items() if len(m) >= SERIES_MIN_MEMBERS),
                 key=lambda k: (-len(members[k]), sorted(members[k])[0]))
    ids = {k: f"S{i + 1}" for i, k in enumerate(big)}
    return {pair: ids[k] for pair, k in comp_of.items() if k in ids}


# ------------------------------------------------------------------ main
def _now():
    return time.perf_counter()


def main():
    ml.fix_stdio()
    # SIGINT (Ctrl+C) and, on Windows, CTRL_BREAK_EVENT: record the interrupt
    # in the module flag AND raise KeyboardInterrupt. The flag is the durable
    # signal (#501): even if CPython swallows the exception inside a weakref/GC
    # callback ("Exception ignored in ..."), the polling loops and phase
    # checkpoints re-raise and main exits 130 with the resume hint.
    global _INTERRUPTED, _DEFERRED_SIGINT
    _INTERRUPTED = False
    _DEFERRED_SIGINT = 0
    for _name in ("SIGINT", "SIGBREAK"):
        try:
            signal.signal(getattr(signal, _name), _on_sigint)
        except (AttributeError, OSError, ValueError):
            pass
    try:
        _main()
        _check_interrupted()
    except KeyboardInterrupt:
        for j in list(_OPEN_JOURNALS):
            try:
                j.close()
            except Exception:
                pass
        print("dedup scan interrupted (Ctrl+C): progress kept in units.jsonl "
              "(+ the shared cache); rerun the same command to resume.",
              file=sys.stderr)
        try:
            sys.stderr.flush()
        except Exception:
            pass
        # os._exit, not SystemExit: pool workers/threads are already cancelled
        # above, and teardown must not wait for them (macOS spawn/kqueue hangs
        # in shutdown(wait=True) past the 120 s CI budget). Same observable
        # contract: exit 130, one clean resume hint, no traceback (#146 pattern).
        os._exit(130)


def _main():
    a = parse_args(sys.argv[1:])
    out = os.path.abspath(a["out"])
    for r in a["roots"]:
        if ml.path_inside(out, r):
            sys.exit("--out must be outside the scanned folders")
    ml.refuse_if_photos_library(*a["roots"], out, what="scan root/--out")
    if a.get("cache"):
        ml.refuse_if_photos_library(a["cache"], what="--cache")
    for r in a["roots"]:
        ml.refuse_link_root(r, what="scan path")
        if not os.path.isdir(r):
            sys.exit(f"scan path is not a directory: {r} (typo? a --reference folder must exist)")
    os.makedirs(out, exist_ok=True)
    min_age_s = a["min_age"] * 60
    # ---- incremental state (issue #205) -------------------------------------
    # The pointer never gates correctness: a journal miss is always hashed
    # (new paths even with old mtimes - Takeout extraction preserves old
    # dates, so the journal seen-set, not the mtime, decides "new"). --since
    # only forces recomputation of journal hits with a member newer than the
    # cutoff; older hits stay reused. Full runs skip all of this entirely.
    incr_since_ns, incr_path = None, None
    if a["incremental"]:
        incr_path = ml.resolve_state_path(out, a["state_file"])
        if a["since"] is not None:
            try:
                incr_since_ns = ml.parse_since(a["since"])
            except ValueError as exc:
                sys.exit(str(exc))
        else:
            prev_state = ml.load_scan_state(incr_path, "media-dedup")
            incr_since_ns = prev_state.get("since_ns") if prev_state else None
        if incr_since_ns is None:
            print("incremental: no prior state - hashing everything "
                  "(pointer saved for the next run)", file=sys.stderr)
    now = dt.datetime.now().timestamp()
    # G5/247: --exclude-list holds back whole capture units (repair-first files,
    # rejected keep.csv rows). Fingerprints stay reusable across lists (content
    # keyed), so the journal key is untouched; only grouping changes.
    exclude_src = None
    exclude_set = set()
    unmatched = []
    n_excl = 0
    if a["exclude_list"]:
        exclude_src = os.path.abspath(a["exclude_list"])
        if not os.path.isfile(exclude_src):
            sys.exit(f"--exclude-list not found: {a['exclude_list']}")
        exclude_set = ml.load_exclude_list(exclude_src)
    cache = Cache(a["cache"])
    # Incremental resume journal (--exact-only computes no fingerprints, so it
    # neither reads nor replaces a full run's journal).
    journal = None
    if not a["exact_only"]:
        journal = Journal(out, {"exact_only": False, "min_age_min": a["min_age"],
                                "min_size_bytes": a["min_size"],
                                "quarantine": a["quarantine"],
                                "verdict": VERDICT_VERSION, "cache": CACHE_VERSION})
        journal.begin()
    t_phase = {}
    pstate = {}  # caller-owned throttle memory for ml.progress (X-PROG)
    t0 = _now()
    excl = [a["quarantine"]] if a["quarantine"] else []
    trash_dirs = []
    system_dirs = []
    files, skipped = walk(a["roots"], a["min_age"], a["min_size"], excl,
                          include_takeout_trash=a["include_takeout_trash"],
                          trash_dirs=trash_dirs, system_dirs=system_dirs)
    trash_info = ml.takeout_trash_info(trash_dirs, a["include_takeout_trash"])
    system_info = ml.system_dir_info(system_dirs)
    files = list({f[1]: f for f in files}.values())  # a reference nested in a root is walked twice
    units, tq = build_units(files)
    units.sort(key=pathkey)  # no dependence on walk order
    # DEDUP-PATH-ALIAS: the same physical file seen through two paths (junction,
    # admin share, subst, bind mount, hard link) is ONE unit, never a duplicate
    # of itself. Drop the alias units before any gate/hash/grouping; the paths
    # are reported in plan["aliases"], plan["skipped"] and the summary.
    units, aliases = collapse_physical_aliases(units, a["ref"])
    for al in aliases:
        skipped.append((al["path"], "same physical file as %s (path alias, counted once)"
                        % al["kept"]))
    # Whole-unit gate (#88, same verdict text as the other scans): a capture
    # unit (still + Live video + sidecars) waits together when any member is
    # young or a cloud placeholder, so runs never split or half-hash a capture.
    # Blocked units skip the metadata read and every hash below. Files no unit
    # claims keep the old per-file verdict.
    gated, skipped = [], skipped
    t_gate = time.monotonic()
    _progress("gate", 0, len(units), phase="1/8", t0=t_gate, force=True)
    for gi, u in enumerate(units, 1):
        _check_interrupted()
        _progress("gate", gi, len(units), phase="1/8", t0=t_gate)
        reason = ml.unit_skip_reason([u["path"]] + u["sidecars"] + u["live"], now, min_age_s)
        if reason is None:
            gated.append(u)
        else:
            skipped.append((u["path"], reason))
    covered = {p for u in units for p in [u["path"]] + u["sidecars"] + u["live"]}
    for _, p, _, _ in files:
        if p in covered:
            continue
        try:
            st = os.stat(p)
        except OSError:
            continue
        if ml.is_placeholder(p, st):
            skipped.append((p, "cloud placeholder not downloaded"))
        elif min_age_s and now - st.st_mtime < min_age_s:
            skipped.append((p, f"modified < {a['min_age']:g} min ago (still syncing?)"))
    # G5/247 holdback: a listed file holds back its WHOLE capture unit (still +
    # Live video + sidecars), the same rule as min-age/placeholders - never just
    # the listed file. Listed files that formed no unit (orphan sidecars, notes)
    # are still reported with the reason instead of being planned.
    if exclude_src is not None:
        walked = [os.path.abspath(f[1]) for f in files]
        walked_orig = {os.path.abspath(f[1]): f[1] for f in files}
        listed = {p for p in walked if ml.is_excluded(p, exclude_set)}
        held = [u for u in gated
                if {os.path.abspath(p) for p in [u["path"]] + u["sidecars"] + u["live"]} & listed]
        held_ids = {id(u) for u in held}
        held_files = {os.path.abspath(p) for u in held
                      for p in [u["path"]] + u["sidecars"] + u["live"]}
        for u in held:
            skipped.append((u["path"], ml.EXCLUDE_LIST_REASON))
        for p in sorted(listed - held_files):
            skipped.append((walked_orig.get(p, p), ml.EXCLUDE_LIST_REASON))
        gated = [u for u in gated if id(u) not in held_ids]
        n_excl = len(held_files) + len(listed - held_files)
        unmatched = ml.find_unmatched_excludes(exclude_src, walked)
    units = gated
    t_phase["walk"] = _now() - t0
    print(f"{len(files)} files, {len(units)} media units; reading metadata ...", file=sys.stderr)
    live_paths = list(dict.fromkeys(p for u in units for p in u["live"]))
    # Metadata read in META_CHUNK batches with phase progress (local batching:
    # shared/ stays untouched). One merged dict, same rows as a single call.
    all_meta_paths = [u["path"] for u in units] + live_paths
    meta = {}
    t_meta = time.monotonic()
    if not all_meta_paths:
        _progress("metadata", 0, 0, phase="2/8", t0=t_meta, force=True)
    else:
        _progress("metadata", 0, len(all_meta_paths), phase="2/8", t0=t_meta, force=True)
    for m0 in range(0, len(all_meta_paths), META_CHUNK):
        _check_interrupted()
        chunk = all_meta_paths[m0:m0 + META_CHUNK]
        if cache.db is not None:
            meta.update(ml.exiftool_json_cached(cache, chunk, min_age_s=min_age_s))
        else:
            meta.update(ml.exiftool_json(chunk))
        _progress("metadata", min(m0 + META_CHUNK, len(all_meta_paths)),
                  len(all_meta_paths), phase="2/8", t0=t_meta)
    for u in units:
        describe(u, meta)
    n_split = guard_live_units(units, meta, walked={os.path.abspath(f[1]) for f in files})
    if n_split:
        print(f"live guard: {n_split} same-stem video(s) are not motion parts "
              f"(> {LIVE_MAX_S:g} s, unknown duration, ambiguous stem or Live ID) - "
              f"units of their own", file=sys.stderr)
        units.sort(key=pathkey)  # newcomers appended unsorted
    # #595: verify every Takeout JSON pairing (camera date vs photoTakenTime,
    # same-folder same-base-name re-pairing, per-family agreement rate). An
    # untrusted JSON is detached from its unit and its sidecar fields are
    # recomputed, so keeper scoring, metadata hints and --merge-metadata never
    # trust a sidecar that failed verification.
    folder_jsons = defaultdict(list)
    for _r, _p, _s, _m in files:
        if str(_p).lower().endswith(".json"):
            folder_jsons[os.path.dirname(_p)].append(_p)
    tstats = ml.verify_takeout_pairings(units, meta, folder_jsons, organize=False)
    for u in units:
        describe_sidecars(u)
    t_phase["metadata"] = _now() - t0
    n_img = sum(u["kind"] == "image" for u in units)
    n_vid = sum(u["kind"] == "video" for u in units)
    idx = {u["path"]: i for i, u in enumerate(units)}

    # ---- exact: byte-identical classes (SHA-256 equality is transitive, so union-find is exact here)
    cls = list(range(len(units)))

    def rep(i):
        while cls[i] != i:
            cls[i] = cls[cls[i]]
            i = cls[i]
        return i

    # ---- exact (hashing is I/O-bound; threads; grouping stays serial, same order)
    t0 = _now()
    t_ex = time.monotonic()
    by_size = defaultdict(list)
    for i, u in enumerate(units):
        by_size[u["size"]].append(i)
    exact_groups = [(size, ids) for size, ids in by_size.items()
                    if len(ids) >= 2 and size > 0]
    n_exact = sum(len(ids) for _, ids in exact_groups)
    if not exact_groups:
        _progress("exact", 0, 0, phase="3/8", t0=t_ex, force=True)
    else:
        _progress("exact", 0, n_exact, phase="3/8", t0=t_ex, force=True)
    n_exact_done = 0
    ex = cf.ThreadPoolExecutor(a["workers"])
    _ex_hard = False
    try:
        for size, ids in exact_groups:
            _check_interrupted()
            # cached rows first, the rest hashed in threads. A computed value
            # is used even when the cache refuses to store it (a young file is
            # read but never stored), exactly like part_hash/sha256_cached.
            ph_of = {}
            for i in ids:
                ph_of[i] = cache.get(units[i], "p")
            need = [i for i in ids if ph_of[i] is None]
            for i, ph in zip(need, ex.map(lambda i: sha256(units[i]["path"], True), need)):
                _check_interrupted()
                cache.put(units[i], "p", ph)
                ph_of[i] = cache.get(units[i], "p")
                if ph_of[i] is None:
                    ph_of[i] = ph  # young file: computed but never stored
            part = defaultdict(list)
            for i in ids:
                part[ph_of[i]].append(i)
            for ph, sub in part.items():
                if len(sub) < 2:
                    continue
                hh_of = {}
                for i in sub:
                    hh_of[i] = cache.get(units[i], "s")
                need = [i for i in sub if hh_of[i] is None]
                for i, hh in zip(need, ex.map(lambda i: sha256(units[i]["path"]), need)):
                    _check_interrupted()
                    cache.put(units[i], "s", hh)
                    hh_of[i] = cache.get(units[i], "s")
                    if hh_of[i] is None:
                        hh_of[i] = hh  # young file: computed but never stored
                full = defaultdict(list)
                for i in sub:
                    hh = hh_of[i]
                    units[i]["sha256"] = hh
                    full[hh].append(i)
                for hh, g in full.items():
                    g = sorted(g)
                    for i in g[1:]:
                        cls[rep(i)] = rep(g[0])
            # incremental commit: a killed run resumes instead of rehashing everything
            cache.commit()
            n_exact_done += len(ids)
            _progress("exact", n_exact_done, n_exact, phase="3/8", t0=t_ex)
    except KeyboardInterrupt:
        # Ctrl+C mid-hash: never wait for running hashes - cancel and let the
        # caller exit 130 at once (same pool-path contract as _map).
        _ex_hard = True
        try:
            ex.shutdown(wait=False, cancel_futures=True)
        except Exception:
            pass
        raise
    finally:
        if not _ex_hard:
            try:
                ex.shutdown()
            except Exception:
                pass
    cache.commit()
    t_phase["exact"] = _now() - t0
    members_of = defaultdict(list)          # class representative -> unit indices
    for i in range(len(units)):
        members_of[rep(i)].append(i)

    # ---- pair verdicts between classes (memoised: computed once per pair of classes)
    verdicts = {}                           # (rep a, rep b), a < b -> (verdict, text)

    def verdict(i, j):
        x, y = sorted((rep(i), rep(j)))
        if x == y:
            return "same", "identical bytes"
        if (x, y) not in verdicts:
            A, B = units[x], units[y]
            if A["kind"] != B["kind"] or a["exact_only"]:
                verdicts[(x, y)] = ("different", "")
            elif A["kind"] == "image":
                verdicts[(x, y)] = image_pair(A, B)
            else:
                verdicts[(x, y)] = video_pair(A, B)
        return verdicts[(x, y)]

    vstat = {"img_hit": 0, "img_new": 0, "vid_hit": 0, "vid_new": 0,
             "aud_new": 0, "img_pairs": 0, "vid_pairs": 0}
    if not a["exact_only"]:
        # ---- perceptual features (CPU-bound DCT/tile math: processes, not threads;
        # ---- the ffmpeg decodes already ran in parallel, the pure-Python math did not)
        t0 = _now()
        t_fp = time.monotonic()
        print(f"computing perceptual hashes with {a['workers']} workers ...", file=sys.stderr)
        for u in units:
            u["feat"] = cache.get(u, "feat")
        if journal is not None:
            # Resume: fingerprints checkpointed by a killed run are reused when
            # the file is untouched; the rest is recomputed below. --since
            # forces recomputation of hits with a member newer than the cutoff
            # (bounded rescan); older hits stay reused, misses always hash.
            for u in units:
                if u["feat"] is None:
                    if (incr_since_ns is not None and any(
                            ml.changed_since(p, incr_since_ns)
                            for p in [u["path"]] + list(u.get("sidecars", ()))
                            + list(u.get("live", ())))):
                        continue
                    f = journal.reuse(u)
                    if f is not None:
                        u["feat"] = f
                        journal.resumed += 1
        missing = [i for i, u in enumerate(units) if u["feat"] is None]
        n_missing = len(missing)
        # Progress/ETA count ONLY the units that are actually hashed: on a
        # resume the cached hits are done before the phase starts and must
        # not make the ETA look near zero while uncached work remains (#588).
        _progress("fingerprints", 0, n_missing if n_missing else len(units),
                  phase="4/8", t0=t_fp, force=True)
        pool = _Pool(a["workers"])
        try:
            for s in range(0, len(missing), FEATURE_CHUNK):
                _check_interrupted()
                blk = missing[s:s + FEATURE_CHUNK]
                tasks = [(units[i]["path"], units[i]["kind"], units[i]["duration"]) for i in blk]
                # P6 stat-before: identity of every file BEFORE the hashes run.
                pre = {units[i]["path"]: ml.file_ident(units[i]["path"]) for i in blk}
                res = pool.map(_feat_task, tasks, chunksize=4)
                stable = {}
                for i, f in zip(blk, res):
                    if f is _FAILED:
                        # worker died on this file (not a decode miss): one serial
                        # retry, then fail loud like the old serial path did
                        f = _feat_task((units[i]["path"], units[i]["kind"], units[i]["duration"]))
                    u = units[i]
                    if not isinstance(f, dict):
                        # failed decode (None): never cached (retried next run,
                        # same as before); nothing to journal either.
                        u["feat"] = f
                        continue
                    cur = ml.file_ident(u["path"])
                    if cur is not None and cur == pre.get(u["path"]):
                        u["feat"] = f
                        cache.put_ident(u["path"], "feat", f, VERSIONS, cur, min_age_s)
                        stable[u["path"]] = cur
                        continue
                    # changed while it was hashed: one serial retry on the
                    # settled bytes, then stat-after again.
                    r0 = ml.file_ident(u["path"])
                    f2 = _feat_task((u["path"], u["kind"], u["duration"]))
                    cur2 = ml.file_ident(u["path"])
                    if isinstance(f2, dict) and r0 is not None and cur2 == r0:
                        u["feat"] = f2
                        cache.put_ident(u["path"], "feat", f2, VERSIONS, cur2, min_age_s)
                        stable[u["path"]] = r0
                    else:
                        # still changing: keep the freshest value in memory for
                        # this run only, never cache it, never journal it.
                        u["feat"] = f2 if isinstance(f2, dict) else f
                if journal is not None:
                    journal.append([(units[i], units[i]["feat"]) for i in blk], pre=stable)
                    journal.sync()
                cache.commit()
                _progress("fingerprints", s + len(blk), n_missing,
                          phase="4/8", t0=t_fp)
                ml.progress("media-dedup: fingerprints", s + len(blk), n_missing, state=pstate)
            if not missing:
                # warm cache: nothing to hash, close the phase at 100 %
                _progress("fingerprints", 0, 0,
                          phase="4/8", t0=t_fp, force=True)
        finally:
            pool.shutdown()
        t_phase["features"] = _now() - t0
        # ---- images: aspect buckets + multi-index on 8 bytes of the pHash.
        # ---- The old code materialised every candidate pair in one set (~30M pairs,
        # ---- GBs of RAM on a real library). Buckets stream here instead: each bucket
        # ---- yields its pairs in lex order, each pair is handled exactly once (in the
        # ---- smallest bucket containing it), and only pairs needing a tile comparison
        # ---- go to the process pool in bounded batches. Results land in verdicts, the
        # ---- same dict the serial grouping reads, so --jobs 1 and --jobs N give
        # ---- byte-identical plans (grouping and related are built downstream, sorted).
        t0 = _now()
        t_img = time.monotonic()
        reps = [r for r in members_of
                if units[r]["kind"] == "image" and (units[r]["feat"] or {}).get("img")]
        key8 = {}
        for r in reps:
            ph = units[r]["feat"]["img"][0]
            key8[r] = tuple((ph >> (8 * k)) & 0xFF for k in range(8))
        buckets = {}
        for r in reps:
            for k in range(8):
                buckets.setdefault((k, key8[r][k]), []).append(r)
        included = {bk: sorted(ids) for bk, ids in buckets.items() if 1 < len(ids) < 5000}
        # Weight progress/ETA by the number of pairs each bucket really visits
        # (bucket sizes are very uneven; counting buckets made the ETA wildly
        # wrong, #588). Candidate count is printed before any comparison.
        bucket_work = {bk: len(ids) * (len(ids) - 1) // 2 for bk, ids in included.items()}
        total_work = sum(bucket_work.values())
        pool = _Pool(a["workers"])
        try:
            print(f"comparing images with {a['workers']} workers ...", file=sys.stderr)
            print(f"image candidates: {total_work} pair(s) in {len(included)} bucket(s)",
                  file=sys.stderr)
            n_pairs = 0
            batch = []  # (x, y, key, d)
            n_vk = len(included)
            _progress("image buckets", 0, total_work, phase="5/8", t0=t_img, force=True)

            def flush_img():
                if not batch:
                    return
                tasks = [(units[x]["path"], units[y]["path"],
                          (units[x]["w"], units[x]["h"]), (units[y]["w"], units[y]["h"]))
                         for (x, y, _, _) in batch]
                res = pool.map(_img_verify_task, tasks, chunksize=4)
                for (x, y, key, d), c in zip(batch, res):
                    if c is _FAILED:
                        # worker died on this file (not a decode miss): one serial
                        # retry, then fail loud like the old serial path did
                        A, B = units[x], units[y]
                        c = sl.compare_frames(A["path"], B["path"],
                                              (A["w"], A["h"]), (B["w"], B["h"]))
                    if c is None:
                        # failed decode: similar fingerprints but nothing proven.
                        # Never recomputed here (that was a double decode) and never
                        # cached, so a fixed decoder or file is retried next run.
                        verdicts[(x, y)] = _image_after_compare(units[x], units[y], d, None)
                        continue
                    if cache.vput(key, c):
                        vstat["img_new"] += 1
                    verdicts[(x, y)] = _image_after_compare(units[x], units[y], d, c)
                batch.clear()
                cache.commit()

            work_done = 0
            for bk in sorted(included):
                _check_interrupted()
                ids = included[bk]
                for xi in range(len(ids)):
                    _check_interrupted()
                    work_done += len(ids) - xi - 1
                    x = ids[xi]
                    kx = key8[x]
                    for yi in range(xi + 1, len(ids)):
                        y = ids[yi]
                        ky = key8[y]
                        # exactly-once: handle the pair in its smallest included bucket
                        first = None
                        for k in range(8):
                            if kx[k] == ky[k] and (k, kx[k]) in included:
                                first = (k, kx[k])
                                break
                        if first != bk:
                            continue
                        n_pairs += 1
                        A, B = units[x], units[y]
                        g = _image_gates(A, B)
                        if g[0] is not None:
                            verdicts[(x, y)] = g
                            continue
                        _, d = g
                        key = Cache.vkey("img", A, B)
                        found, c = cache.vget(key)
                        if found and c is None:
                            found = False  # never trust a stored decode failure: retry it
                        if found:
                            vstat["img_hit"] += 1
                            verdicts[(x, y)] = _image_after_compare(A, B, d, c)
                        else:
                            batch.append((x, y, key, d))
                            if len(batch) >= VERIFY_CHUNK:
                                flush_img()
                _progress("image buckets", work_done, total_work, phase="5/8", t0=t_img)
                ml.progress("media-dedup: image buckets", work_done, total_work, state=pstate)
            if batch:
                flush_img()
            _progress("image buckets", total_work, total_work, phase="5/8", t0=t_img)
            ml.progress("media-dedup: image buckets", total_work, total_work, state=pstate)
            vstat["img_pairs"] = n_pairs
        finally:
            pool.shutdown()
        t_phase["images"] = _now() - t0
        # ---- videos: aspect + duration buckets. Cheap gates (duration window,
        # ---- informative frames, pHash hits) run serially in the original
        # ---- nested-loop order. Cache-miss audio fingerprints and pixel
        # ---- verifications are accumulated across gate blocks and run in the
        # ---- process pool in bounded batches (results are per-pair pure and
        # ---- grouping/related sort keys, so the plan is byte-identical).
        t0 = _now()
        t_vid = time.monotonic()
        vreps = [r for r in members_of
                 if units[r]["kind"] == "video" and (units[r]["feat"] or {}).get("vid")]
        vb = defaultdict(list)
        for r in vreps:
            vb[round(aspect(units[r]), 1)].append(r)
        # Index candidates by aspect bucket + duration sorted window: each
        # bucket is sorted by (duration, rep), the candidate set for x is the
        # contiguous slice y in (x, first y with duration > 3*dur_x+5] (the
        # boundary pair belongs to the visit set, as in the original loop).
        # The exact total is known up front, so phase 6 has ONE monotonic
        # counter and the user sees the candidate pair count before it starts.
        buckets_sorted = []
        total_vpairs = 0
        for ids in vb.values():
            ids.sort(key=lambda r: (units[r]["duration"], r))
            durs = [units[r]["duration"] for r in ids]
            his = []
            for xi in range(len(ids)):
                hi = bisect.bisect_right(durs, durs[xi] * 3 + 5, lo=xi + 1)
                if hi < len(ids):
                    hi += 1  # the legacy loop appends the first out-of-window y
                his.append(hi)
                total_vpairs += max(0, hi - (xi + 1))
            buckets_sorted.append((ids, durs, his))
        pool = _Pool(a["workers"])
        try:
            print(f"comparing videos with {a['workers']} workers ...", file=sys.stderr)
            print(f"video candidates: {total_vpairs} pair(s) in {len(vb)} bucket(s)",
                  file=sys.stderr)
            if total_vpairs:
                _progress("video pairs", 0, total_vpairs, phase="6/8", t0=t_vid, force=True)
            else:
                _progress("video pairs", 0, phase="6/8", t0=t_vid, force=True)
            n_vpairs = 0
            video_pending = []  # (xy, A, B, key) cache-miss verifications

            def flush_video():
                """Verify all queued cache-miss pairs in bounded pool batches.

                The cheap gates are very selective (a few thousand full checks
                over millions of visited pairs), so running one pool.map per
                512-pair gate block left the worker pool almost idle (often a
                single task per block). Accumulating misses across blocks keeps
                the pool busy; verdicts are pure per pair, and grouping/related
                are built from sorted keys, so results and the plan are
                byte-identical to the per-block order.
                """
                if not video_pending:
                    return
                batch = video_pending[:]
                video_pending.clear()
                need_aud = set()
                for xy, A, B, key in batch:
                    if A["path"] not in _AUDIO:
                        need_aud.add(A["path"])
                    if B["path"] not in _AUDIO:
                        need_aud.add(B["path"])
                if need_aud:
                    aud_paths = sorted(need_aud)
                    res = pool.map(_audio_task, aud_paths, chunksize=1)
                    for pp, ff in zip(aud_paths, res):
                        if ff is _FAILED:
                            ff = audio_features_of(pp)
                        _AUDIO[pp] = ff
                    vstat["aud_new"] += len(aud_paths)
                worker_chunk = max(64, (a["workers"] or 1) * 4)
                total = len(batch)
                for s in range(0, total, worker_chunk):
                    sub = batch[s:s + worker_chunk]
                    tasks = [(A["path"], B["path"], (A["w"], A["h"]), (B["w"], B["h"]),
                              A["duration"], B["duration"],
                              _AUDIO[A["path"]], _AUDIO[B["path"]])
                             for xy, A, B, key in sub]
                    res = pool.map(_vid_verify_task, tasks, chunksize=1)
                    for (xy, A, B, key), r in zip(sub, res):
                        if r is _FAILED:
                            # worker died on this pair: one serial retry,
                            # then fail loud like the old serial path did
                            r = list(_video_verify_data(
                                A["path"], B["path"], (A["w"], A["h"]), (B["w"], B["h"]),
                                A["duration"], B["duration"],
                                _AUDIO[A["path"]], _AUDIO[B["path"]]))
                        if cache.vput(key, r):
                            vstat["vid_new"] += 1
                        verdicts[xy] = _video_after_verify(A, B, r[0], r[1])
                    cache.commit()
            # Fast exact gate: precompute per-rep ordered key and informative
            # frame hashes once; skip storing "different" pairs (only non-
            # different entries are read downstream) and keep the exact same
            # candidate set / verdict decisions as the old nested loop.
            vinfo = {}
            for r in vreps:
                u = units[r]
                frames = _vid_hashes(u)
                vinfo[r] = (u["duration"], pathkey(u), frames, _hits_needed(len(frames)) if len(frames) >= 2 else 0,
                            _hits_needed(len(frames)) if len(frames) >= 2 else 0)
            done_vpairs = 0
            for ids, durs, his in buckets_sorted:
                _check_interrupted()
                infos = [vinfo[r] for r in ids]
                for xi in range(len(ids)):
                    _check_interrupted()
                    rx = ids[xi]
                    dx, pkx, fx, needx, _ = infos[xi]
                    hi = his[xi]
                    for yi in range(xi + 1, hi):
                        ry = ids[yi]
                        dy, pky, fy, needy, _ = infos[yi]
                        n_vpairs += 1
                        if not fx or not fy:
                            continue
                        if (dx, pkx) <= (dy, pky):
                            A, B, fa, fb, need = units[rx], units[ry], fx, fy, needx
                            xy = (rx, ry) if rx < ry else (ry, rx)
                        else:
                            A, B, fa, fb, need = units[ry], units[rx], fy, fx, needy
                            xy = (rx, ry) if rx < ry else (ry, rx)
                        if abs(dy - dx) > max(0.3, 0.01 * max(dy, dx)):
                            if _frames_hit_at_least(fa, fb, 8, need):
                                verdicts[xy] = ("related", "same scenes, different length (trimmed/edited copy?)")
                            continue
                        if not dx or not dy or len(fa) < 2 or len(fb) < 2:
                            continue
                        if not _frames_hit_at_least(fa, fb, 10, need):
                            if _frames_hit_at_least(fa, fb, 8, need):
                                verdicts[xy] = ("related", "video looks alike but frames differ (pHash)")
                            continue
                        key = Cache.vkey("vid", A, B)
                        found, v = cache.vget(key)
                        if found:
                            vstat["vid_hit"] += 1
                            verdicts[xy] = _video_after_verify(A, B, v[0], v[1])
                        else:
                            video_pending.append((xy, A, B, key))
                            if len(video_pending) >= VERIFY_CHUNK:
                                flush_video()
                    done_vpairs += hi - (xi + 1)
                    _progress("video pairs", done_vpairs, total_vpairs, phase="6/8", t0=t_vid)
                    ml.progress("media-dedup: video pairs", done_vpairs, total_vpairs, state=pstate)
            flush_video()
            n_vpairs = total_vpairs
            if total_vpairs:
                _progress("video pairs", total_vpairs, total_vpairs, phase="6/8", t0=t_vid)
                ml.progress("media-dedup: video pairs", total_vpairs, total_vpairs, state=pstate)
            else:
                _progress("video pairs", 0, 0, phase="6/8", t0=t_vid, force=True)
                ml.progress("media-dedup: video pairs", 0, 0, state=pstate)
            vstat["vid_pairs"] = total_vpairs
        finally:
            pool.shutdown()
        t_phase["videos"] = _now() - t0

    # ---- same-capture class (#675): metadata candidates (same Apple ContentIdentifier,
    # same DateTimeOriginal+offset, same camera model) must be CONFIRMED by the existing
    # perceptual check (resize/rotation/format allowed) before they count as duplicates.
    # A same-ID pair that fails the visual check stays related (never actionable).
    sc_pairs = set()
    if not a["exact_only"]:
        # Bucket by (ContentIdentifier, DateTimeOriginal, camera model); the UTC
        # offset is required to MATCH when both sides have one, but a Takeout copy
        # that lost OffsetTimeOriginal (+/-hh:mm) still becomes a candidate and
        # the visual check decides. Two non-null different offsets are rejected.
        sc_keys = defaultdict(list)
        for i, u in enumerate(units):
            k = _same_capture_key(u)
            if k is not None:
                sc_keys[(k[0], k[1], k[3])].append((rep(i), k[2]))
        cand_pairs = set()
        for entries in sc_keys.values():
            if len(entries) < 2:
                continue
            for xi in range(len(entries)):
                xa, oa = entries[xi]
                for yi in range(xi + 1, len(entries)):
                    xb, ob = entries[yi]
                    if xa == xb:
                        continue
                    if oa is not None and ob is not None and oa != ob:
                        continue
                    cand_pairs.add((min(xa, xb), max(xa, xb)))
        for x, y in sorted(cand_pairs):
            if x == y:
                continue
            existing = verdicts.get((x, y))
            if existing and existing[0] == "same":
                # already confirmed same by the normal perceptual path: keep its
                # evidence, just record the same-capture class (no re-decode).
                sc_pairs.add((x, y))
                if "same capture" not in existing[1]:
                    verdicts[(x, y)] = ("same", existing[1] + (
                        "; same capture (ContentIdentifier match, same "
                        "DateTimeOriginal+offset, same camera model)"))
                continue
            # Gate-"related" verdicts (burst guard/pHash/framing) did not run the
            # full tile check, so retry rotation 0 as well; a compare-"related"
            # ("looks alike ...") keeps its verdict without a duplicate decode.
            gate_related = bool(existing and existing[0] == "related"
                                and not existing[1].startswith("looks alike"))
            v, why = _same_capture_confirm(units[x], units[y],
                                           skip_rot0=existing is not None and not gate_related)
            if v == "same":
                verdicts[(x, y)] = ("same", why)
                sc_pairs.add((x, y))
            elif existing is not None:
                # never demote an existing verdict with a weaker retry; a pair
                # already related stays related, a gate-"different" pair becomes
                # related (same-ID pairs are never silently dropped)
                if existing[0] == "related":
                    if "same capture" not in existing[1]:
                        verdicts[(x, y)] = ("related", "same capture ID but visually different: "
                                            + existing[1])
                elif existing[0] == "different":
                    verdicts[(x, y)] = ("related", why)
            else:
                verdicts[(x, y)] = ("related", why)

    # ---- groups (card D13): no transitive grouping. A "same" edge only proposes a component;
    # a group is built around its keeper and a class joins only if it is verified "same" DIRECTLY
    # with the keeper AND with every member admitted before it (clique). A chain A~B~C with
    # A != C therefore never puts A and C in one group, whichever of them is the keeper.
    t0 = _now()
    t_gr = time.monotonic()
    comp = {r: r for r in members_of}

    def croot(r):
        while comp[r] != r:
            comp[r] = comp[comp[r]]
            r = comp[r]
        return r
    for x, y in sorted(k for k, (v, _) in verdicts.items() if v == "same"):
        comp[croot(x)] = croot(y)
    components = defaultdict(list)
    for r in sorted(members_of):
        components[croot(r)].append(r)

    final = []                              # list of lists of class representatives
    for root in sorted(components):
        remaining = components[root]
        while remaining:
            _check_interrupted()
            if len(remaining) == 1:
                final.append(remaining)
                break
            ranked, _ = rank_group([units[i] for r in remaining for i in members_of[r]], a["ref"])
            order = []
            for u in ranked:                # classes in the order of their best-ranked unit
                r = rep(idx[u["path"]])
                if r not in order:
                    order.append(r)
            group = [order[0]]
            for r in order[1:]:
                if all(verdict(r, g)[0] == "same" for g in group):
                    group.append(r)
            final.append(group)
            remaining = [r for r in remaining if r not in group]

    group_of = {}
    out_groups = []
    if not final:
        _progress("groups", 0, 0, phase="7/8", t0=t_gr, force=True)
    else:
        _progress("groups", 0, len(final), phase="7/8", t0=t_gr, force=True)
    for gn, group in enumerate(final):
        _check_interrupted()
        _progress("groups", gn + 1, len(final), phase="7/8", t0=t_gr)
        ids = [i for r in group for i in members_of[r]]
        for r in group:
            group_of[r] = gn
        if len(ids) < 2:
            continue
        sc_reps = {r for r in group if any((min(r, o), max(r, o)) in sc_pairs
                                           for o in group if o != r)}
        is_sc = bool(sc_reps)
        ranked, use_rate = rank_group([units[i] for i in ids], a["ref"], same_capture=is_sc)
        keep = ranked[0]
        kr = rep(idx[keep["path"]])

        def edge(r1, r2):
            if r1 == r2:
                return f"identical bytes sha256 {units[r1]['sha256'][:12]}"
            return verdict(r1, r2)[1]
        members = []
        loser_flags = {}
        for u in sorted(ranked, key=pathkey):
            i = idx[u["path"]]
            is_ref = is_reference(u, a["ref"])
            if u is keep:
                reason = "keeper"
                ev = sorted({edge(kr, rep(idx[o["path"]])) for o in ranked if o is not keep})[:2]
            else:
                if is_ref:
                    reason = "reference folder - never moved"
                else:
                    _, reason = keeper_compare(keep, u, a["ref"], use_rate, same_capture=is_sc)
                ev = [edge(kr, rep(i))]     # the loser's DIRECT verification against the keeper
            if u is not keep and not is_ref:
                loser_flags[u["path"]] = u
            findings = []
            mbr_sc = rep(i) in sc_reps
            if is_sc and mbr_sc and not u is keep:
                # Extension mismatch finding: JPEG bytes in a .heic file name (the
                # Google Photos low-res copy this class exists for), with the
                # Takeout googlePhotosOrigin explanation when the sidecar has it.
                ex = ext(u["path"])
                real = real_image_ext(u)
                if ex in ("heic", "heif") and real in ("jpg", "jpeg"):
                    origin = _unit_origin(u)
                    msg = "JPEG bytes stored in a .heic file (Google Photos low-res copy"
                    if origin:
                        msg += f"; googlePhotosOrigin: {origin}"
                    msg += ")"
                    findings.append({"kind": "extension_mismatch", "message": msg,
                                     "real_format": "jpeg", "extension": ex,
                                     "origin": origin})
            mbr = {"path": u["path"], "keep": u is keep or is_ref, "reference": is_ref,
                   "keeper": u is keep, "reason": reason, "why": reason,
                   "evidence": ev, "w": u["w"], "h": u["h"], "size": u["size"],
                   "duration": u["duration"], "codec": u["codec"], "dto": u["dto"],
                   "sidecar_dto": u.get("sidecar_dto", ""),
                   "sidecar_date": u.get("sidecar_date", False),
                   "sidecar_geo": u.get("sidecar_geo", False),
                   "gps": u["gps"], "transcoded": u["transcoded"], "make": u["make"],
                   "sidecars": u["sidecars"], "live": u["live"], "root": u["root"],
                   "sidecar_people": u["sidecar_people"]}
            if mbr_sc:
                mbr["same_capture"] = True
            if findings:
                mbr["findings"] = findings
            members.append(mbr)
        # Flag curation the keeper lacks so it is never lost silently: embedded tags or
        # sidecar contents (Takeout JSON geoData/people, XMP regions). Merging them
        # into the keeper is D07's opt-in job; here they are only reported.
        keep_geo = keep["gps"] or keep["sidecar_geo"]
        keep_date = bool(keep["dto"]) or keep["sidecar_date"]
        keep_people = keep["sidecar_people"]
        merge = []
        for mbr in members:
            if not mbr["keep"]:
                u = loser_flags.get(mbr["path"], {})
                if (mbr["gps"] or u.get("sidecar_geo")) and not keep_geo:
                    merge.append(f"GPS from {mbr['path']}")
                if (mbr["dto"] or u.get("sidecar_date")) and not keep_date:
                    merge.append(f"capture date from {mbr['path']}")
                if u.get("sidecar_people") and not keep_people:
                    merge.append(f"people/face tags from {mbr['path']}")
        grp = {"tier": "exact" if len(group) == 1 else "same", "keeper": keep["path"],
               "members": members, "metadata_hints": merge,
               "metadata_conflicts": []}
        if is_sc:
            grp["same_capture"] = True
        out_groups.append(grp)
    out_groups.sort(key=lambda g: os.path.normpath(g["keeper"]))
    for g in out_groups:  # sidecar content the keeper lacks (#589: compare content, not paths)
        km = next(m for m in g["members"] if m["keeper"])
        already = set()
        for h in g["metadata_hints"]:
            already |= _hint_fields(h)
        hints, conflicts = sidecar_review(km, g["members"], skip_fields=already)
        g["metadata_hints"].extend(hints)
        g["metadata_conflicts"] = conflicts
        # Dates get their own review list instead of being hidden in free text
        # (#590): sidecar_review conflicts plus any member-level date disagreement.
        dates = [c for c in conflicts if "date" in c.lower()]
        keeper_dates = set()
        member_dates = []
        for m in g["members"]:
            vals = {m.get("dto"), m.get("sidecar_dto")} - {"", None}
            if m.get("keeper"):
                keeper_dates |= vals
            else:
                member_dates.append((m["path"], vals))
        for path, vals in member_dates:
            if keeper_dates and vals - keeper_dates:
                if not any(path in c for c in dates):
                    dates.append("capture date conflict: keeper %s vs %s %s"
                                 % (", ".join(sorted(keeper_dates)), path,
                                    ", ".join(sorted(vals - keeper_dates))))
        if not keeper_dates:
            loser_all = set()
            for _p, vals in member_dates:
                loser_all |= vals
            if len(loser_all) > 1:
                dates.append("capture date conflict: duplicates disagree (%s)"
                             % ", ".join(sorted(loser_all)))
        if dates:
            g["date_conflicts"] = dates

    # related: every pair of classes that looks alike but is not in one final group, including
    # "same" pairs split by the clique rule (reported, never moved).
    #
    # #507: never materialise |Cx| x |Cy| file pairs. A 1-a-1 class pair keeps
    # the legacy per-file record ({a, b, why}); a pair of larger exact classes
    # becomes ONE compact class-pair record carrying both member lists, the
    # pair count and representative a/b paths (same verdict/risk/series keys).
    # No `seen` tuple set of all file pairs: class pairs in `verdicts` are
    # already unique (one entry per exact-class pair).
    rel = []
    nondiff = sorted((k, val) for k, val in verdicts.items() if val[0] != "different")
    for (x, y), (v, why) in nondiff:
        if group_of[x] == group_of[y]:
            continue
        if v == "same":
            why = (f"looks the same ({why}), but not grouped: not the same as every member of the "
                   f"other's group (chained match) - review")
        mx, my = members_of[x], members_of[y]
        if len(mx) == 1 and len(my) == 1:
            i, j = mx[0], my[0]
            k = (i, j) if i < j else (j, i)
            if units[i]["kind"] == "video":   # shorter video first (as before D13)
                k = tuple(sorted(k, key=lambda n: (units[n]["duration"], n)))
            rel.append({"a": units[k[0]]["path"], "b": units[k[1]]["path"], "why": why})
            continue
        classes = [(x, mx), (y, my)]
        if units[x]["kind"] == "video":
            classes.sort(key=lambda cm: (units[cm[0]]["duration"], cm[1][0], cm[0]))
        (cx, mx_o), (cy, my_o) = classes
        ma = [units[i]["path"] for i in mx_o]
        mb = [units[i]["path"] for i in my_o]
        rel.append({"a": ma[0], "b": mb[0], "why": why, "class_pair": True,
                    "pair_count": len(ma) * len(mb),
                    "members_a": ma, "members_b": mb})
    series_of = assign_series(rel)
    for r in rel:
        r["risk"] = related_risk(r["why"])
        s = series_of.get((r["a"], r["b"]))
        r["series"] = s
    rel.sort(key=lambda r: (-r["risk"], r["a"], r["b"], r["why"]))

    # identity of every file apply.py may touch (members, sidecars, Live Photo partners) so a stale
    # plan is detected by size + mtime + SHA-256, not just size/mtime
    manifest = {}
    vanished = set()
    n_manifest = 0
    for g in out_groups:
        for mbr in g["members"]:
            n_manifest += 1 + len(mbr["sidecars"]) + len(mbr["live"])
    _progress("manifest", 0, n_manifest, phase="7/8", t0=t_gr, force=True)
    n_manifest_done = 0
    for g in out_groups:
        for mbr in g["members"]:
            for p in [mbr["path"]] + list(mbr["sidecars"]) + list(mbr["live"]):
                _check_interrupted()
                n_manifest_done += 1
                _progress("manifest", n_manifest_done, n_manifest, phase="7/8", t0=t_gr)
                if p not in manifest and p not in vanished:
                    try:
                        st = os.stat(p)
                        digest = ml.sha256_cached(cache, p, None, min_age_s)
                    except OSError:
                        # A file/sidecar/Live partner that vanished or became
                        # unreadable during a long scan must not abort the whole
                        # run at the last phase: report it, drop every group
                        # and related pair that references it, keep going.
                        vanished.add(p)
                        skipped.append((p, "vanished or unreadable during manifest (re-run scan.py)"))
                        continue
                    manifest[p] = {"size": st.st_size, "mtime_ns": st.st_mtime_ns,
                                   "sha256": digest}
    dropped_paths = set()
    dropped_units = set()
    if vanished:
        kept = []
        for g in out_groups:
            paths = [mbr["path"] for mbr in g["members"]] + \
                    [p for mbr in g["members"] for p in list(mbr["sidecars"]) + list(mbr["live"])]
            if any(p in vanished or p not in manifest for p in paths):
                dropped_paths.update(paths)
                dropped_units.update(mbr["path"] for mbr in g["members"])
            else:
                kept.append(g)
        out_groups = kept
        if dropped_paths:
            dropped_paths |= dropped_units
            kept_rel = []
            for r in rel:
                if "members_a" in r or "members_b" in r:
                    # compact class pair (#507): drop vanished members from both
                    # sides, recompute count, drop the record when a side empties
                    ma = [p for p in (r.get("members_a") or [r["a"]])
                          if p not in dropped_paths]
                    mb = [p for p in (r.get("members_b") or [r["b"]])
                          if p not in dropped_paths]
                    if not ma or not mb:
                        continue
                    nr = dict(r)
                    nr.update({"a": ma[0], "b": mb[0], "members_a": ma,
                               "members_b": mb, "pair_count": len(ma) * len(mb)})
                    kept_rel.append(nr)
                elif r["a"] not in dropped_paths and r["b"] not in dropped_paths:
                    kept_rel.append(r)
            rel = kept_rel
            for p in list(manifest):
                if p in dropped_paths:
                    manifest.pop(p, None)

    # #675: findings that need the manifest - a same-capture loser's Live motion
    # video byte-identical to the keeper's (expected for this class).
    for g in out_groups:
        if not g.get("same_capture"):
            continue
        km = next((m for m in g["members"] if m.get("keeper")), None)
        if km is None:
            continue
        keep_sha = {manifest.get(p, {}).get("sha256") for p in (km.get("live") or [])}
        keep_sha.discard(None)
        if not keep_sha:
            continue
        for mbr in g["members"]:
            if mbr.get("keeper"):
                continue
            hit = None
            for p in mbr.get("live") or []:
                d = manifest.get(p, {}).get("sha256")
                if d and d in keep_sha:
                    hit = d
                    break
            if hit:
                if not isinstance(mbr.get("findings"), list):
                    mbr["findings"] = []
                mbr["findings"].append({
                    "kind": "live_motion_identical",
                    "message": "Live motion video is byte-identical to the keeper's motion video",
                    "sha256": hit, "matches_keeper_live": True})
    for g in out_groups:
        for mbr in g["members"]:
            if not mbr.get("findings"):
                continue
            msgs = [f.get("message", "") for f in mbr["findings"] if isinstance(f, dict)]
            msgs = [x for x in msgs if x]
            if msgs:
                mbr["evidence"] = list(mbr.get("evidence") or []) + [
                    "finding: " + x for x in msgs]

    _check_interrupted()
    plan = {"created": dt.datetime.now().isoformat(timespec="seconds"), "roots": a["roots"],
            "schema": 2, "manifest": manifest,
            "scan_options": {"exact_only": a["exact_only"], "min_age_min": a["min_age"],
                             "min_size_bytes": a["min_size"], "workers": a["workers"],
                             "quarantine": a["quarantine"],
                             "exclude_list": exclude_src,
                             "exclude_list_unmatched": len(unmatched)},
            "tool_versions": tool_versions(),
            "reference": a["ref"], "groups": out_groups, "related": rel,
            "aliases": aliases,
            "skipped": [{"path": p, "reason": r} for p, r in skipped],
            "files": {u["path"]: [u["size"], u["mtime"]]
                      for u in units if u["path"] not in dropped_units}}
    if tstats["json_total"] or tstats["repaired"] or tstats["untrusted"]:
        plan["takeout_verification"] = {k: tstats[k] for k in
                                        ("verified", "repaired", "untrusted",
                                         "unclaimed_json", "judged", "agreed")}
    if a["include_takeout_trash"]:
        plan["scan_options"]["include_takeout_trash"] = True
    if trash_info["folders"]:
        plan["takeout_trash"] = trash_info
    if system_info["folders"]:
        plan["system_dirs"] = system_info
    if a["incremental"]:
        # Complete outputs, like a full run: only new/modified units were
        # hashed at full cost, the rest came from the journal/cache.
        j_resumed_pre = journal.resumed if journal is not None else 0
        plan["scan_options"]["incremental"] = {
            "mode": "incremental", "since": a["since"], "since_ns": incr_since_ns,
            "reused": j_resumed_pre, "processed": len(units) - j_resumed_pre,
            "state_file": incr_path}
    with open(os.path.join(out, "plan.json"), "w", encoding="utf-8") as pf:
        json.dump(plan, pf, indent=1, ensure_ascii=False, sort_keys=True)
    _check_interrupted()
    with open(os.path.join(out, "report.csv"), "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(CSV_COLUMNS)
        for n, g in enumerate(out_groups, 1):
            for mbr in g["members"]:
                w.writerow([n, g["tier"], "KEEP" if mbr["keep"] else "quarantine", mbr["path"],
                            f"{mbr['w']}x{mbr['h']}", mbr["size"], mbr["duration"] or "", mbr["codec"],
                            mbr["dto"], mbr["gps"], mbr["why"], " | ".join(mbr["evidence"]), "", "",
                            "", ""])
        rel_csv_rows = related_csv_rows(rel, a["related_detail"])
        for row in rel_csv_rows:
            w.writerow([row[k] for k in CSV_COLUMNS])
    if a["thumbs"]:
        _check_interrupted()
        write_html(out, out_groups, rel, workers=a["workers"])
    if journal is not None:
        journal.finish(units)
    t_phase["groups"] = _now() - t0
    if cache.db is not None:
        pruned = cache.prune(a["roots"])
        print(f"content cache: sha256 {cache.hits('sha256')} hits {cache.misses('sha256')} misses, "
              f"partial {cache.hits('part')} hits {cache.misses('part')} misses, "
              f"features {cache.hits('feat')} hits {cache.misses('feat')} misses, "
              f"exiftool {cache.hits('exiftool')} hits {cache.misses('exiftool')} misses, "
              f"pruned {pruned} ({a['cache']})", file=sys.stderr)
        cache.close()
    j_resumed = journal.resumed if journal is not None else 0
    j_wrote = journal.wrote if journal is not None else 0
    n_q = sum(1 for g in out_groups for m in g["members"] if not m["keep"])
    freed = sum(m["size"] for g in out_groups for m in g["members"] if not m["keep"])
    hint_field_counts = defaultdict(int)
    for g in out_groups:
        fields = set()
        for h in g.get("metadata_hints") or []:
            fields |= _hint_fields(h)
        for f in fields:
            hint_field_counts[f] += 1
    conflict_groups = sum(1 for g in out_groups if g.get("metadata_conflicts"))
    date_conflict_groups = sum(1 for g in out_groups if g.get("date_conflicts"))
    hint_breakdown = (f"people {hint_field_counts['people']}, GPS {hint_field_counts['GPS']}, "
                      f"date {hint_field_counts['date']}, "
                      f"description {hint_field_counts['description']}")
    extra_fields = [f"{k} {hint_field_counts[k]}" for k in sorted(hint_field_counts)
                    if k not in ("people", "GPS", "date", "description")]
    if extra_fields:
        hint_breakdown += ", " + ", ".join(extra_fields)
    sc_groups = [g for g in out_groups if g.get("same_capture")]
    sc_losers = [m for g in sc_groups for m in g["members"] if not m["keep"]]
    sc_bytes = sum(m["size"] for m in sc_losers)
    heif_bad = sum(1 for u in units if (u.get("feat") or {}).get("heif_undecodable"))
    lines = [f"scanned: {len(files)} files, {len(units)} media units ({n_img} "
             f"images, {n_vid} videos)",
             f"duplicate groups: {len(out_groups)} (exact {sum(g['tier'] == 'exact' for g in out_groups)}, "
             f"same content {sum(g['tier'] == 'same' for g in out_groups)})",
             f"same-capture low-res copies: {len(sc_groups)} groups ({len(sc_losers)} files, "
             f"{sc_bytes / 1e9:.2f} GB)",
             *([f"HEIC not decodable: {heif_bad} (ffprobe exposes no HEIF item streams for "
                f"tiled/multi-stream files; upgrade ffmpeg/ffprobe)"] if heif_bad else []),
             f"to quarantine after approval: {n_q} files, {freed / 1e6:.1f} MB",
             space_can_free(out_groups),
             *related_summary_lines(rel, a["related_detail"], csv_rows=len(rel_csv_rows),
                                    rows=rel_csv_rows),
             f"related risk order: highest {max((r['risk'] for r in rel), default=0):.3f}, "
             f"lowest {min((r['risk'] for r in rel), default=0):.3f}",
             f"metadata hints (keeper lacks date/GPS/people tags a duplicate has): "
             f"{sum(1 for g in out_groups if g['metadata_hints'])} ({hint_breakdown})",
             f"metadata conflicts (duplicate has a different value for a field the keeper has): "
             f"{conflict_groups}",
             f"date conflicts (keeper vs duplicate disagree; review list): {date_conflict_groups}",
             f"skipped: {len(skipped)} (cloud placeholders / still syncing)",
             f"takeout: {tq['cross_matched']} cross-part + {tq['own_title_matched']} own-folder title attached, "
             f"{tq['cross_ambiguous']} ambiguous (P4, left unattached)",
             f"takeout verification: {tstats['verified']} verified, {tstats['repaired']} re-paired, "
             f"{tstats['untrusted']} untrusted (ignored: no date/GPS/people taken from them), "
             f"{tstats['unclaimed_json']} unclaimed json(s)",
             f"workers: {a['workers']} (process pool; --jobs 1 runs the same steps serially)",
             f"phase timings (s): " + ", ".join(f"{k} {t_phase.get(k, 0.0):.1f}"
                                                for k in ("walk", "metadata", "exact", "features",
                                                          "images", "videos", "groups")),
             f"pairs compared: {vstat['img_pairs']} image / {vstat['vid_pairs']} video "
             f"(tile verifications computed {vstat['img_new']}, video verifications computed "
             f"{vstat['vid_new']}, audio fingerprints decoded {vstat['aud_new']})",
             f"verdict cache: {vstat['img_hit']} image + {vstat['vid_hit']} video hits "
             f"(reruns resume instead of recomputing)",
             f"journal: {j_resumed} units resumed from units.jsonl, {j_wrote} recorded "
             f"(rerun the same command to resume an interrupted scan)"]
    if vanished:
        lines.append(f"vanished during manifest: {len(vanished)} file(s) "
                     "(removed from plan; re-run scan.py)")
    if aliases:
        lines.append(f"aliases (same physical file, counted once): {len(aliases)}")
    if exclude_src:
        lines.append(f"excluded: {n_excl} file(s) via --exclude-list "
                     "(repair-first: fix with media-repair first)")
        if unmatched:
            lines.append(f"WARNING: {len(unmatched)} --exclude-list entrie(s) matched "
                         "nothing (see plan.json exclude_list_unmatched)")
    tt_line = ml.takeout_trash_line(trash_info)
    if tt_line:
        lines.append(tt_line)
    system_line = ml.system_dir_line(system_info)
    if system_line:
        lines.append(system_line)
    if a["incremental"]:
        # Counts only, never file names (privacy: summary.txt is pasted into PRs).
        inc = plan["scan_options"]["incremental"]
        lines.append(f"incremental: {inc['reused']} unit(s) reused from the journal, "
                     f"{inc['processed']} hashed at full cost; pointer saved to "
                     f"{os.path.basename(inc['state_file'] or ml.SCAN_STATE_NAME)}")
        # State pointer for the next --incremental run (only on success).
        max_ns = incr_since_ns or 0
        for _f in files:
            try:
                stamp = os.stat(_f[1]).st_mtime_ns
            except (OSError, IndexError, TypeError):
                continue
            if stamp > max_ns:
                max_ns = stamp
        if max_ns <= 0:
            max_ns = time.time_ns()
        ml.save_scan_state(inc["state_file"], "media-dedup", a["roots"], max_ns,
                           {"reused": inc["reused"], "processed": inc["processed"]})
    open(os.path.join(out, "summary.txt"), "w", encoding="utf-8").write("\n".join(lines) + "\n")
    print("\n".join(lines))
    print(f"\nplan: {out}/plan.json  report: {out}/report.html, report.csv")


def thumb_name(path, size, mtime_ns, version=None):
    """Report thumbnail file name: pipeline version + source size + mtime.

    Exposed at module level so the cache-identity test calls THIS function
    instead of reimplementing the formula (#331): a pipeline-version bump
    must produce a different name for the same file, or the pre-fix writer's
    truncated JPEG would be reused.
    """
    ver = sl.THUMB_VERSION if version is None else version
    key = f"{ver}|{size}|{mtime_ns}|{path}"
    return hashlib.sha1(key.encode()).hexdigest()[:16] + ".jpg"


def space_can_free(groups):
    """Counts and bytes only (no file names): freeable space split by tier."""
    stats = {"exact": [0, 0], "same": [0, 0]}
    for g in groups:
        tier = g.get("tier") if g.get("tier") in stats else "same"
        for m in g.get("members", []):
            if not m.get("keep"):
                stats[tier][0] += 1
                stats[tier][1] += m.get("size") or 0
    n = stats["exact"][0] + stats["same"][0]
    total = stats["exact"][1] + stats["same"][1]
    return ("space you can free: %d files, %.2f GB (exact: %d files, %.2f GB; "
            "same: %d files, %.2f GB)"
            % (n, total / 1e9, stats["exact"][0], stats["exact"][1] / 1e9,
               stats["same"][0], stats["same"][1] / 1e9))


def write_html(out, groups, rel, workers=1):
    # Equivalence harness (see simlib.verify_video_frames): MEDIA_DEDUP_EAGER=1
    # also forces the pre-#352 serial thumbnail path.
    if os.environ.get("MEDIA_DEDUP_EAGER") == "1":
        workers = 1
    tdir = os.path.join(out, "thumbs")
    os.makedirs(tdir, exist_ok=True)
    t_rep = time.monotonic()

    shown = [dict(r) for r in rel]
    for r in shown:
        r.setdefault("risk", related_risk(r["why"]))
    if any("series" not in r for r in shown):
        series_of = assign_series(shown)
        for r in shown:
            r.setdefault("series", series_of.get((r["a"], r["b"])))
    # Phase 8 total is exact: one thumb per group member plus two per pair row.
    n_thumbs = 2 * len(shown)
    for g in groups:
        n_thumbs += len(g["members"])
    thumb_state = [0]

    def bump():
        thumb_state[0] += 1
        _progress("thumbs", thumb_state[0], n_thumbs, phase="8/8", t0=t_rep)

    if not n_thumbs:
        _progress("thumbs", 0, 0, phase="8/8", t0=t_rep, force=True)
    else:
        _progress("thumbs", 0, n_thumbs, phase="8/8", t0=t_rep, force=True)

    # Generate every missing thumbnail once before writing rows; independent
    # files decode in parallel on the scan's worker count (ffmpeg -threads 1 per
    # decode). HTML order and thumbnail bytes are unchanged.
    wanted, seen_paths = [], set()
    for g in groups:
        for m in g["members"]:
            p = m["path"]
            if p not in seen_paths:
                seen_paths.add(p)
                wanted.append(p)
    for r in shown:
        for p in (r["a"], r["b"]):
            if p not in seen_paths:
                seen_paths.add(p)
                wanted.append(p)
    thumb_names, thumb_jobs = {}, {}
    for path in wanted:
        try:
            st = os.stat(path)
        except OSError:
            continue
        name = thumb_name(path, st.st_size, st.st_mtime_ns)
        thumb_names[path] = name
        t = os.path.join(tdir, name)
        if not os.path.exists(t):
            thumb_jobs[path] = (t, 1.0 if ext(path) in ml.VIDEO_EXT else None)

    def ensure_thumb(item):
        path, (t, tt) = item
        sl.write_thumbnail(path, t, t=tt)
        return path

    if thumb_jobs:
        if workers and workers > 1 and len(thumb_jobs) > 1:
            with cf.ThreadPoolExecutor(max_workers=workers) as ex:
                futs = [ex.submit(ensure_thumb, it) for it in thumb_jobs.items()]
                for fut in cf.as_completed(futs):
                    fut.result()
                    bump()
        else:
            for it in thumb_jobs.items():
                ensure_thumb(it)
                bump()
    generated_first = set(thumb_jobs)
    referenced = set()

    def pair_row(r):
        ta, tb = thumb(r["a"]), thumb(r["b"])
        ia = f"<img loading='lazy' decoding='async' src='{ta}'>" if ta else "<span class=np>(no preview)</span>"
        ib = f"<img loading='lazy' decoding='async' src='{tb}'>" if tb else "<span class=np>(no preview)</span>"
        sid = f" [{e(r['series'])}]" if r["series"] else ""
        if "members_a" in r or "members_b" in r:
            # Compact class pair (#507): one expandable block with the count and
            # every member path, never |A| x |B| pair rows (nothing hidden).
            ma = list(r.get("members_a") or [r["a"]])
            mb = list(r.get("members_b") or [r["b"]])
            return (f"<div class='g rp cp'><div class=m>{ia}{e(r['a'])}</div>"
                    f"<div class=m>{ib}{e(r['b'])}</div>"
                    f"<p>risk {r['risk']:.3f}{sid} - {e(r['why'])} - class pair: "
                    f"{len(ma)} x {len(mb)} = {_rel_pair_count(r)} pair(s)</p>"
                    f"<details><summary>all {len(ma) + len(mb)} file(s) in this class pair"
                    f"</summary><p>A, {len(ma)} file(s):<br>"
                    + "<br>".join(e(p) for p in ma) + "</p><p>B, "
                    + f"{len(mb)} file(s):<br>" + "<br>".join(e(p) for p in mb)
                    + "</p></details></div>")
        return (f"<div class='g rp'><div class=m>{ia}{e(r['a'])}</div>"
                f"<div class=m>{ib}{e(r['b'])}</div>"
                f"<p>risk {r['risk']:.3f}{sid} - {e(r['why'])}</p></div>")

    series = defaultdict(list)
    for r in shown:
        if r["series"]:
            series[r["series"]].append(r)
    order = related_sort_key
    flat = sorted((r for r in shown if not r["series"]), key=order)
    for v in series.values():
        v.sort(key=order)
    series_ids = sorted(series, key=lambda s: (
        min(_RELATED_CODE_RANK[related_code(r.get("why", ""))] for r in series[s]),
        -max(r["risk"] for r in series[s]),
        int(s[1:]) if s[1:].isdigit() else 0, s))
    npages = max(1, (len(flat) + RELATED_PAGE_SIZE - 1) // RELATED_PAGE_SIZE)

    def thumb(path):
        # Through the shared decode helper (card D10): the same two-stage pipeline as
        # hashing/verification, so the reviewed thumbnail cannot differ in orientation
        # or content from what was compared. Videos use the frame at 1 s, like before.
        # The name carries the thumbnail-pipeline version plus the source size and
        # mtime: a re-scan into an existing PLAN_DIR never reuses a thumbnail made
        # by an older pipeline, nor one of a file replaced at the same path.
        if path in referenced:
            bump()
        else:
            referenced.add(path)
            if path not in generated_first:
                bump()
        name = thumb_names.get(path)
        if not name:
            return None
        return "thumbs/" + name if os.path.exists(os.path.join(tdir, name)) else None
    e = html.escape
    total_pairs = sum(_rel_pair_count(r) for r in shown)
    n_series_pairs = sum(_rel_pair_count(r) for v in series.values() for r in v)
    flat_pairs = sum(_rel_pair_count(r) for r in flat)
    n_compact = sum(1 for r in shown if "members_a" in r or "members_b" in r)
    rows = ["<!doctype html><meta charset=utf-8><title>media-dedup report</title><style>"
            "body{font:14px system-ui;margin:16px;background:#fafafa;color:#222}"
            ".g{background:#fff;border:1px solid #ddd;border-radius:8px;padding:12px;margin:12px 0}"
            ".m{display:inline-block;vertical-align:top;width:250px;margin:4px;font-size:12px;word-break:break-all}"
            ".k{outline:3px solid #2a2}.q{outline:3px solid #c33;opacity:.85}img{max-width:240px;display:block}.np{color:#999;font-style:italic}"
            "summary{cursor:pointer;font-weight:bold}"
            ".pager{position:sticky;top:0;background:#fafafa;padding:8px 0}"
            "@media(prefers-color-scheme:dark){body{background:#111;color:#ddd}.g{background:#1b1b1b;border-color:#333}.pager{background:#111}}"
            "</style><h1>media-dedup report</h1>"
            f"<p>{len(groups)} group(s). Green = keep, red = quarantine after approval. "
            f"{e(space_can_free(groups))}. "
            f"{total_pairs} related pair(s) at the end (never moved), ordered by "
            f"actionability (chained 'looks the same' first, bursts/retakes last; "
            f"risk breaks ties): {len(series)} template series "
            f"({n_series_pairs} pairs, collapsed below) + {flat_pairs} single pair(s)."
            + (f" {n_compact} class pair(s) listed once with every member." if n_compact else "")
            + "</p>"]
    for n, g in enumerate(groups, 1):
        rows.append(f"<div class=g><b>#{n} {g['tier']}</b>")
        for m in g["members"]:
            th = thumb(m["path"])
            img = (f"<img loading='lazy' decoding='async' src='{th}'>" if th
                   else "<span class=np>(no preview)</span>")
            rows.append(f"<div class='m {'k' if m['keep'] else 'q'}'>{img}"
                        f"<b>{'KEEP' if m['keep'] else 'quarantine'}</b> {m['w']}x{m['h']}, "
                        f"{m['size'] / 1e6:.2f} MB {e(m['codec'])}<br>{e(m['dto'] or m.get('sidecar_dto') or 'no date')}"
                        f"{' GPS' if m['gps'] else ''}<br>{e(m['path'])}<br><i>{e(m['why'])}</i></div>")
        for m in g["members"]:
            for f in m.get("findings") or []:
                if isinstance(f, dict) and f.get("message"):
                    rows.append("<p>Finding: " + e(f["message"]) + "</p>")
        if g["metadata_hints"]:
            rows.append("<p>Metadata hint: " + e("; ".join(g["metadata_hints"])) + "</p>")
        if g.get("metadata_conflicts"):
            rows.append("<p>Metadata conflict: " + e("; ".join(g["metadata_conflicts"])) + "</p>")
        if g.get("date_conflicts"):
            rows.append("<p>Date conflict: " + e("; ".join(g["date_conflicts"])) + "</p>")
        rows.append("</div>")
    if rel:
        rows.append("<h2>Related (review only, never moved - closest to 'same' first)</h2>")
        spgs = {}
        for sid in series_ids:
            members = sorted({p for r in series[sid] for p in _rel_members(r)})
            top = max(r["risk"] for r in series[sid])
            npairs = sum(_rel_pair_count(r) for r in series[sid])
            rows.append(f"<details class=g><summary>{e(sid)}: {len(members)} files, "
                        f"{npairs} pairs (highest risk {top:.3f}) - click to expand</summary>")
            rows.append("<p>" + "<br>".join(e(p) for p in members) + "</p>")
            chunks = [series[sid][i:i + RELATED_PAGE_SIZE]
                      for i in range(0, len(series[sid]), RELATED_PAGE_SIZE)]
            if len(chunks) > 1:
                spgs[sid] = len(chunks)
                rows.append(f"<div class=pager><button onclick='showS(\"{sid}\",(SPGC[\"{sid}\"]||0)-1)'>&lt; prev</button> "
                            f"<span id=spgn-{sid}></span> "
                            f"<button onclick='showS(\"{sid}\",(SPGC[\"{sid}\"]||0)+1)'>next &gt;</button></div>")
            for i, chunk in enumerate(chunks):
                for r in chunk:
                    prow = pair_row(r)
                    rows.append(f"<div data-spg={sid}:{i}>" + prow + "</div>"
                                if len(chunks) > 1 else prow)
            rows.append("</details>")
        if spgs:
            rows.append("<script>var SPGS=" + json.dumps(spgs) + ";var SPGC={};"
                        "function showS(s,n){var P=SPGS[s];n=(n+P)%P;SPGC[s]=n;"
                        "document.querySelectorAll('div[data-spg]').forEach(function(d){"
                        "var k=d.getAttribute('data-spg').split(':');"
                        "if(k[0]===s){d.style.display=(+k[1]===n?'':'none');}});"
                        "document.getElementById('spgn-'+s).textContent=(n+1)+' / '+P;}"
                        + "".join(f"showS('{sid}',0);" for sid in spgs) + "</script>")
        if flat:
            rows.append(f"<div class=pager><button onclick='show(pg-1)'>&lt; prev</button> "
                        f"<span id=pgn></span> "
                        f"<button onclick='show(pg+1)'>next &gt;</button></div>")
            for i, r in enumerate(flat):
                rows.append(f"<div data-pg={i // RELATED_PAGE_SIZE}>" + pair_row(r) + "</div>")
            rows.append("<script>"
                        f"let pg=0;const PGS={npages};"
                        "function show(n){pg=(n+PGS)%PGS;"
                        "document.querySelectorAll('[data-pg]').forEach(d=>{"
                        "d.style.display=d.getAttribute('data-pg')==pg?'':'none'});"
                        "document.getElementById('pgn').textContent=(pg+1)+' / '+PGS;}"
                        "show(0);</script>")
    open(os.path.join(out, "report.html"), "w", encoding="utf-8").write("\n".join(rows))
    _progress("thumbs", n_thumbs, n_thumbs, phase="8/8", t0=t_rep, force=True)


if __name__ == "__main__":
    main()
