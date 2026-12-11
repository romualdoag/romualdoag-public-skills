#!/usr/bin/env python3
"""Find duplicate photos/videos by CONTENT, not by name. READ-ONLY.

Usage:
  python3 -I scan.py ROOT [ROOT ...] --out PLAN_DIR [--reference DIR ...]
                     [--cache FILE] [--workers N] [--min-age MIN] [--exact-only]
                     [--no-thumbs] [--min-size BYTES] [--quarantine DIR]

Walk notes: symlinks (files and folders) are never followed (a symlinked scan root
is refused), only regular files are
compared, empty (0-byte) files are only listed as skipped, and a previous custom
--quarantine DIR can be excluded with that same flag (the default _duplicados/ is
always skipped). Missing scan folders are refused (a typo'd --reference must never
silently drop protection).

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

In every exact/same group one keeper is chosen (see keeper_compare): reference folder >
most pixels > bit depth > camera original (not re-encoded) > codec class > bitrate/size
(same codec only) > Live Photo > richer metadata > older capture date > lexicographic
path. Output is deterministic (sorted, sort_keys); each loser records why it lost.

Outputs in PLAN_DIR: plan.json, report.csv, report.html (+ thumbs/), summary.txt.
Nothing is moved here - apply.py does that after approval.
"""
import concurrent.futures as cf
import csv
import datetime as dt
import hashlib
import html
import json
import math
import os
import re
import stat
import subprocess
import sys
from collections import defaultdict

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import medialib as ml  # noqa: E402
import simlib as sl  # noqa: E402

CACHE_VERSION = 5  # 4: two-stage decode (exact chroma), 9 video pHash points; 5: video durations
#                    exiftool could not parse (MKV on exiftool 13.25) were 0 -> cached pHashes all frame 0
SKIP_DIRS = {".git", "@eaDir", ".Trash", ".Trashes", ".Spotlight-V100", ".fseventsd",
             "_duplicados", "_revisar"}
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
         "min_age": 10.0, "exact_only": False, "thumbs": True, "min_size": 0, "quarantine": None}
    i = 0
    while i < len(argv):
        x = argv[i]
        if x == "--out":
            a["out"] = argv[i + 1]; i += 2; continue
        if x == "--reference":
            i += 1
            while i < len(argv) and not argv[i].startswith("--"):
                a["ref"].append(os.path.abspath(argv[i])); i += 1
            continue
        if x == "--cache":
            a["cache"] = argv[i + 1]; i += 2; continue
        if x == "--workers":
            a["workers"] = int(argv[i + 1]); i += 2; continue
        if x == "--min-age":
            a["min_age"] = float(argv[i + 1]); i += 2; continue
        if x == "--min-size":
            a["min_size"] = max(0, int(argv[i + 1])); i += 2; continue
        if x == "--quarantine":
            a["quarantine"] = os.path.abspath(argv[i + 1]); i += 2; continue
        if x == "--exact-only":
            a["exact_only"] = True
        elif x == "--no-thumbs":
            a["thumbs"] = False
        elif x.startswith("--"):
            sys.exit(f"unknown option {x}")
        else:
            a["roots"].append(os.path.abspath(x))
        i += 1
    if not a["roots"] or not a["out"]:
        print(__doc__)
        sys.exit(2)
    a["roots"] += [r for r in a["ref"] if r not in a["roots"]]
    return a


def walk(roots, min_age=None, min_size=0, exclude=()):
    """Hardened walk: symlinks never followed, only regular non-empty files listed
    (plus --min-size / --quarantine exclusion). Freshness (min_age) and cloud
    placeholders are NOT decided here: they wait for the WHOLE capture unit gate
    after build_units (see main), so a young Live video or sidecar still holds
    back its still - never just itself. min_age is accepted for compatibility
    and ignored."""
    # realpath (not abspath): a relative root and a symlinked parent must still match
    # an excluded dir spelled differently (e.g. /var/... vs /private/var/...).
    excl = [os.path.realpath(e) for e in exclude]
    files, skipped = [], []
    for root in roots:
        if ".photoslibrary" in root:
            sys.exit(f"refusing to scan inside a Photos library: {root} (export originals first)")
        if os.path.islink(root):
            skipped.append((root, "symlink (not followed: scan the target folder instead)"))
            continue
        rr = os.path.realpath(root)
        if any(rr == e or rr.startswith(e + os.sep) for e in excl):
            skipped.append((root, "inside --quarantine (scan output, not media)"))
            continue
        for d, dirs, fs in os.walk(root):
            # Prune excluded subtrees (a --quarantine inside a root): record the directory
            # once instead of descending and reporting every file under it.
            for sub in sorted(dirs):
                full = os.path.join(d, sub)
                rf = os.path.realpath(full)
                if any(rf == e or rf.startswith(e + os.sep) for e in excl):
                    skipped.append((full, "inside --quarantine (scan output, not media)"))
                    dirs.remove(sub)
            dirs[:] = sorted(x for x in dirs if x not in SKIP_DIRS and not x.startswith(".")
                             and not x.endswith(".photoslibrary"))
            for sub in sorted(dirs):
                if os.path.islink(os.path.join(d, sub)):
                    skipped.append((os.path.join(d, sub), "symlinked folder (not descended into)"))
            # rd resolves a symlinked ancestor once per directory, so the per-file
            # exclusion check below is a lexical join (no stat storm on big trees).
            rd = os.path.realpath(d)
            for f in sorted(fs):
                if f.startswith("."):
                    continue
                p = os.path.join(d, f)
                rp = rd + os.sep + f
                if any(rp == e or rp.startswith(e + os.sep) for e in excl):
                    skipped.append((p, "inside --quarantine (scan output, not media)"))
                    continue
                # One lstat (never follows): a symlink can never pass as a regular file,
                # and there is no islink-then-stat window for a swap attack.
                try:
                    st = os.lstat(p)
                except OSError:
                    skipped.append((p, "unreadable or vanished during the scan"))
                    continue
                if stat.S_ISLNK(st.st_mode):
                    skipped.append((p, "symlink (not followed: scan the target folder instead)"))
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
    """True when every existing file in `paths` has identical SHA-256 bytes."""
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
    for d in sorted(by_dir):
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
            units.append({"root": root, "path": p, "size": size, "mtime": mtime,
                          "kind": "video" if ext(p) in ml.VIDEO_EXT else "image",
                          "sidecars": sc, "live": extra,
                          "takeout": os.path.join(d, tj) if tj else None})
    stats = claim_cross_part_takeouts(units, names_by_dir, dir_key, claimed, precomp)
    return units, stats


def live_cid(m):
    """Apple ContentIdentifier of an exiftool row, or None."""
    v = ml.tag(m, "ContentIdentifier", "MediaGroupUUID")
    return str(v) if v not in (None, "") else None


def live_video_duration(m, path):
    """Known video duration (s) for the Live guard, 0.0 when unknown."""
    d = media_duration(m)
    if not d and ext(path) in ml.VIDEO_EXT:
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
    for u in units:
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
            newcomers.append({"root": u["root"], "path": v, "size": st_v.st_size,
                              "mtime": st_v.st_mtime, "kind": "video",
                              "sidecars": sc, "live": []})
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


def part_hash(u, cache, min_age_s=0):
    """First+last 64 KB fingerprint, cached with stat-before/stat-after discipline."""
    if cache is None:
        return sha256(u["path"], True)
    try:
        st0 = os.stat(os.path.realpath(u["path"]))
    except OSError:
        return sha256(u["path"], True)
    got = cache.get(u["path"], "part", None)
    if got is not None:
        return got
    h = sha256(u["path"], True)
    cache.put_if_unchanged(u["path"], "part", h, None, st0, min_age_s)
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
_HMS = re.compile(r"^(?:(\d+):)?(\d+):(\d+(?:\.\d+)?)$")


def parse_duration(v):
    """Seconds from an exiftool Duration value, or None. Accepts a number, "8.021",
    "8.02 s" and "[H:]MM:SS(.fffffffff)". Why: exiftool 13.25 (Debian stable) reports a
    Matroska file's duration ONLY as the tag string "00:00:08.021000000", even with -n;
    float() of it failed, the video got duration 0 and a true re-encode was classified
    "different" (card D11)."""
    if isinstance(v, bool) or v is None:
        return None
    if isinstance(v, (int, float)):
        return float(v) if v > 0 and math.isfinite(v) else None
    t = str(v).strip()
    if t.endswith(" s"):
        t = t[:-2].strip()
    try:
        x = float(t)
        return x if x > 0 and math.isfinite(x) else None
    except ValueError:
        pass
    mm = _HMS.match(t)
    if not mm:
        return None
    x = int(mm.group(1) or 0) * 3600 + int(mm.group(2)) * 60 + float(mm.group(3))
    return x if x > 0 else None


def media_duration(m):
    """Duration (s) from an exiftool row: the first parsable "*:Duration" in key order (a
    numeric container value or a tag string - whichever this exiftool version emits)."""
    for k, v in m.items():
        if k.split(":", 1)[-1] == "Duration":
            x = parse_duration(v)
            if x:
                return x
    return 0.0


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
            p = subprocess.run([exe] + args, capture_output=True, text=True, timeout=60)
        except OSError:
            out[exe] = "missing"
            continue
        except (subprocess.TimeoutExpired, ValueError):
            # Timeout, or output undecodable in the active locale (UnicodeDecodeError
            # is a ValueError): the tool ran but produced nothing usable.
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
    """Hint strings for sidecars the keeper lacks. Ratings/labels often live only in a
    loser's XMP, so the plan must say so before the user deletes the quarantine.
    Compared per sidecar: a keeper holding any other sidecar (e.g. its own .aae)
    must not silence a warning about the loser's .xmp."""
    hints = []
    have = set(keeper.get("sidecars") or [])
    for m in members:
        if m.get("keeper") or not m.get("sidecars"):
            continue
        for sc in m["sidecars"]:
            if sc not in have:
                hints.append(f"sidecar {sc} from {m['path']} the keeper lacks "
                              f"(ratings/labels may live there - merge before deleting the quarantine)")
    return hints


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
    if (str(orient) in ("5", "6", "7", "8")) or (str(rot) in ("90", "270", "-90")):
        w, h = h, w
    dur = media_duration(m)
    if not dur and ext(u["path"]) in ml.VIDEO_EXT:
        dur = ffprobe_duration(u["path"])
    dto = ml.parse_dt(ml.tag(m, "ExifIFD:DateTimeOriginal", "DateTimeOriginal", "Keys:CreationDate"))
    u.update({
        "w": w, "h": h, "pixels": w * h, "duration": dur,
        "codec": str(ml.tag(m, "CompressorID", "VideoCodec", "FileType") or ""),
        "bitdepth": int(float(str(ml.tag(m, "BitsPerSample") or 8).split()[0] or 8)),
        "transcoded": ml.is_transcoded(m),
        "make": str(ml.tag(m, "Make") or ""), "model": str(ml.tag(m, "Model") or ""),
        "dto": dto[0].isoformat(sep=" ") if dto else "",
        "subsec": str(ml.tag(m, "SubSecTimeOriginal") or ""),
        "gps": bool(ml.tag(m, "GPSLatitude")),
        "meta_score": sum(bool(x) for x in (dto, ml.tag(m, "GPSLatitude"), ml.tag(m, "Make"),
                                             ml.tag(m, "Model"), ml.tag(m, "LensModel"))),
    })


def aspect(u):
    return u["w"] / u["h"] if u["w"] and u["h"] else 0


# ------------------------------------------------------------------ perceptual features
def features(u, cache, min_age_s=0):
    if cache is not None:
        try:
            st0 = os.stat(os.path.realpath(u["path"]))
        except OSError:
            st0 = None
        if st0 is not None:
            c = cache.get(u["path"], "feat", VERSIONS)
            if c is not None:
                return c
    else:
        st0 = None
    if u["kind"] == "image":
        h = sl.image_hashes(u["path"])
        f = {"img": list(h) if h else None}
    else:
        vh = sl.video_hashes(u["path"], u["duration"])
        f = {"vid": [list(x) if x else None for x in vh]}
    if cache is not None and st0 is not None:
        cache.put_if_unchanged(u["path"], "feat", f, VERSIONS, st0, min_age_s)
    return f


def informative(fr):
    """pHash fingerprint frame usable for matching: luma variance > 25 (std >= 5),
    i.e. not a near-uniform (black/white/flat) frame - same rule as
    simlib.INFORMATIVE_STD used by the pixel verification."""
    return fr is not None and fr[2] > sl.INFORMATIVE_STD ** 2


_AUDIO = {}


def audio_of(u):
    """Decoded-audio features of a unit (memoised): None = no audio stream or no sound."""
    if u["path"] not in _AUDIO:
        f = None
        if sl.has_audio_stream(u["path"]):
            samples = sl.decode_audio(u["path"])
            if samples:
                f = sl.audio_features(samples)
                if not sl.audible(f):
                    f = None
        _AUDIO[u["path"]] = f
    return _AUDIO[u["path"]]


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
    if aa is None and ab is None:
        return True, f"same frames (time-aligned, {why}); no sound in either"
    if (aa is None) != (ab is None):
        return False, "audio: only one copy has sound (muted/stripped or dubbed copy?)"
    c = sl.compare_audio(aa, ab)
    if not c["same"]:
        return False, "audio differs: " + sl.describe_audio_cmp(c)
    return True, f"same frames (time-aligned, {why}); same audio ({sl.describe_audio_cmp(c)})"


def related_video(a, b):
    """Trimmed/edited copies: a majority of frames of one appear in the other."""
    fa = [x for x in a["feat"]["vid"] if informative(x)]
    fb = [x for x in b["feat"]["vid"] if informative(x)]
    if len(fa) < 2 or len(fb) < 2:
        return False
    hits = sum(1 for x in fa if any(sl.ham(x[0], y[0]) <= 8 for y in fb))
    return hits / len(fa) >= 0.6


def burst_guard(a, b):
    """Two camera originals taken at different instants are different shots."""
    if a["kind"] != "image" or a["transcoded"] or b["transcoded"]:
        return False
    if not (a["make"] and b["make"] and a["dto"] and b["dto"]):
        return False
    return (a["dto"], a["subsec"]) != (b["dto"], b["subsec"])


def image_pair(A, B):
    """Every check two still images go through: ("same", evidence), ("related", why) or
    ("different", ""). Used for candidate pairs AND for the on-demand direct checks of the
    grouping, so a member is never admitted on a weaker test than a candidate edge."""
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
    if d <= sl.SAME_PHASH:
        c = sl.compare_frames(A["path"], B["path"], (A["w"], A["h"]), (B["w"], B["h"]))
        if c and c["same"]:
            return "same", (f"pHash {d}, tiles max {c['max_tile']} mean {c['mean']} bias {c['bias']} "
                            f"@ {c['size']}, local detail {c['local']} @ {c['local_size']}")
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
    return "related", f"similar picture (pHash {d})"


def video_pair(A, B):
    """Every check two videos go through (see image_pair). The shorter video is always A
    (related_video and the verification points are taken from A)."""
    if (A["duration"], pathkey(A)) > (B["duration"], pathkey(B)):
        A, B = B, A
    if not (A.get("feat") or {}).get("vid") or not (B.get("feat") or {}).get("vid"):
        return "different", ""
    if abs(B["duration"] - A["duration"]) > max(0.3, 0.01 * max(A["duration"], B["duration"])):
        if related_video(A, B):
            return "related", "same scenes, different length (trimmed/edited copy?)"
        return "different", ""
    ok, why = same_video(A, B)
    if ok:
        return "same", f"video: duration {A['duration']:.2f}/{B['duration']:.2f}s, {why}"
    if why.startswith(("frame", "only", "audio")):
        if why.startswith("audio") or related_video(A, B):
            return "related", f"video looks alike but {why}"
    return "different", ""


# ------------------------------------------------------------------ keeper
# Codec class (component 5 of the keeper rule): lossless / original-camera codec before
# re-encoded. Images by file extension: PNG/TIFF/RAW = 3, HEIC/HEIF/JPEG = 2, other = 1.
# Videos by codec: ProRes/lossless = 3; HEVC/H.264 NOT transcoded (camera original) = 2;
# anything else (or transcoded) = 1.
CODEC_CLASS_IMAGE = {**{e: 3 for e in ("png", "tif", "tiff", "dng", "cr2", "cr3", "nef", "nrw",
                                       "arw", "orf", "rw2", "raf", "pef", "srw")},
                     "heic": 2, "heif": 2, "jpg": 2, "jpeg": 2}
CODEC_CLASS_VIDEO_LOSSLESS = ("prores", "apch", "apcn", "apcs", "apco", "ap4h", "ap4x",
                              "ffv1", "huffyuv", "ffvh", "utvideo", "ffv1")
CODEC_CLASS_VIDEO_CAMERA = ("hevc", "hvc1", "hev1", "h264", "avc1", "avc", "h.264", "h.265")


def codec_id(u):
    """Codec identity used to decide whether bitrate/size are comparable."""
    if u["kind"] == "image":
        e = ext(u["path"])
        return {"jpeg": "jpg", "tiff": "tif", "heif": "heic"}.get(e, e)
    return u["codec"].lower().strip()


def codec_class(u):
    if u["kind"] == "image":
        return CODEC_CLASS_IMAGE.get(ext(u["path"]), 1)
    c = u["codec"].lower().strip()
    if any(c.startswith(x) for x in CODEC_CLASS_VIDEO_LOSSLESS):
        return 3
    if any(c.startswith(x) for x in CODEC_CLASS_VIDEO_CAMERA) and not u["transcoded"]:
        return 2
    return 1


def is_reference(u, refs):
    p = os.path.normpath(u["path"])
    return any(p.startswith(os.path.normpath(r) + os.sep) for r in refs)


def rate(u):
    """bitrate (video, bit/s) or file size (image, bytes)."""
    if u["kind"] == "video":
        return u["size"] * 8 / u["duration"] if u["duration"] else 0
    return u["size"]


def meta_richness(u):
    return u["meta_score"] + bool(u["sidecars"])


def capture_ts(u):
    if u["dto"]:
        try:
            return dt.datetime.fromisoformat(u["dto"]).timestamp()
        except ValueError:
            pass
    return None


def pathkey(u):
    return os.path.normpath(u["path"]).replace(os.sep, "/")


def same_codec_group(group_units):
    """Step 6 applies only when ALL members share one codec (keeps the order a strict total order)."""
    return len({codec_id(u) for u in group_units}) == 1


def keeper_sort_key(u, refs, use_rate):
    """Ascending tuple: sorted(units, key=...) puts the keeper FIRST. Most important first;
    bigger-is-better values are negated, so only older date and path compare ascending."""
    ts = capture_ts(u)
    return (-is_reference(u, refs), -u["pixels"], -u["bitdepth"], -(not u["transcoded"]),
            -codec_class(u), -(rate(u) if use_rate else 0), -bool(u["live"]),
            -meta_richness(u), ts is None, ts or 0.0, pathkey(u))


KEY_NAMES = ["reference", "pixels", "bit depth", "camera original", "codec class", "bitrate/size",
             "Live Photo", "metadata", "capture date", "capture date", "path"]


def keeper_compare(win, lose, refs, use_rate):
    """(component, reason) for the first component where `lose` lost to `win`."""
    ka, kb = keeper_sort_key(win, refs, use_rate), keeper_sort_key(lose, refs, use_rate)
    for n, (x, y) in enumerate(zip(ka, kb)):
        if x != y:
            name = KEY_NAMES[n]
            break
    else:
        return "identical", "same path"
    reasons = {
        "reference": "not under a --reference folder",
        "pixels": f"fewer pixels {lose['w']}x{lose['h']} < {win['w']}x{win['h']}",
        "bit depth": f"lower bit depth {lose['bitdepth']} < {win['bitdepth']}",
        "camera original": "re-encoded by a service/tool (not the camera original)",
        "codec class": f"lower codec class {codec_class(lose)} < {codec_class(win)} "
                       f"({codec_id(lose) or '?'} vs {codec_id(win) or '?'})",
        "bitrate/size": (f"lower bitrate {rate(lose) / 1e6:.2f} < {rate(win) / 1e6:.2f} Mbit/s"
                         if win["kind"] == "video" else f"smaller file {lose['size']} < {win['size']} bytes"),
        "Live Photo": "no Live Photo pair",
        "metadata": f"less metadata {meta_richness(lose)} < {meta_richness(win)}",
        "capture date": "later or missing capture date",
        "path": "path sorts later (final tie-break)",
    }
    return name, reasons[name]


def rank_group(group_units, refs):
    """Deterministic order, best keeper first. Returns (ranked, use_rate)."""
    use_rate = same_codec_group(group_units)
    return sorted(group_units, key=lambda u: keeper_sort_key(u, refs, use_rate)), use_rate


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


def assign_series(rel):
    """{(a, b): series_id} for pairs in a large homogeneous related component.

    Union-find over the related graph, edges kept within one category so a burst
    cluster never merges with an edit cluster through a shared file. Components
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
        a, b = find((c, r["a"])), find((c, r["b"]))
        if a != b:
            parent[max(a, b)] = min(a, b)
    members = defaultdict(set)
    comp_of = {}
    for r in rel:
        k = find((related_category(r["why"]), r["a"]))
        comp_of[(r["a"], r["b"])] = k
        members[k].add(r["a"])
        members[k].add(r["b"])
    big = sorted((k for k, m in members.items() if len(m) >= SERIES_MIN_MEMBERS),
                 key=lambda k: (-len(members[k]), sorted(members[k])[0]))
    ids = {k: f"S{i + 1}" for i, k in enumerate(big)}
    return {pair: ids[k] for pair, k in comp_of.items() if k in ids}


# ------------------------------------------------------------------ main
def main():
    a = parse_args(sys.argv[1:])
    out = os.path.abspath(a["out"])
    if any(out == r or out.startswith(r + os.sep) for r in a["roots"]):
        sys.exit("--out must be outside the scanned folders")
    for r in a["roots"]:
        if os.path.islink(r):
            sys.exit(f"scan path is a symlink (never followed: pass the target folder instead): {r}")
        if not os.path.isdir(r):
            sys.exit(f"scan path is not a directory: {r} (typo? a --reference folder must exist)")
    os.makedirs(out, exist_ok=True)
    min_age_s = a["min_age"] * 60
    now = dt.datetime.now().timestamp()
    cache = ml.SharedCache(a["cache"]) if a["cache"] else None
    excl = [a["quarantine"]] if a["quarantine"] else []
    files, skipped = walk(a["roots"], a["min_age"], a["min_size"], excl)
    files = list({f[1]: f for f in files}.values())  # a reference nested in a root is walked twice
    units, tq = build_units(files)
    units.sort(key=pathkey)  # no dependence on walk order
    # Whole-unit gate (#88, same verdict text as the other scans): a capture
    # unit (still + Live video + sidecars) waits together when any member is
    # young or a cloud placeholder, so runs never split or half-hash a capture.
    # Blocked units skip the metadata read and every hash below. Files no unit
    # claims keep the old per-file verdict.
    gated, skipped = [], skipped
    for u in units:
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
    units = gated
    print(f"{len(files)} files, {len(units)} media units; reading metadata ...", file=sys.stderr)
    live_paths = list(dict.fromkeys(p for u in units for p in u["live"]))
    if cache is not None:
        meta = ml.exiftool_json_cached(cache, [u["path"] for u in units] + live_paths, min_age_s=min_age_s)
    else:
        meta = ml.exiftool_json([u["path"] for u in units] + live_paths)
    for u in units:
        describe(u, meta)
    n_split = guard_live_units(units, meta, walked={os.path.abspath(f[1]) for f in files})
    if n_split:
        print(f"live guard: {n_split} same-stem video(s) are not motion parts "
              f"(> {LIVE_MAX_S:g} s, unknown duration, ambiguous stem or Live ID) - "
              f"units of their own", file=sys.stderr)
        units.sort(key=pathkey)  # newcomers appended unsorted
    idx = {u["path"]: i for i, u in enumerate(units)}

    # ---- exact: byte-identical classes (SHA-256 equality is transitive, so union-find is exact here)
    cls = list(range(len(units)))

    def rep(i):
        while cls[i] != i:
            cls[i] = cls[cls[i]]
            i = cls[i]
        return i

    by_size = defaultdict(list)
    for i, u in enumerate(units):
        by_size[u["size"]].append(i)
    for size, ids in by_size.items():
        if len(ids) < 2 or size == 0:
            continue
        part = defaultdict(list)
        for i in ids:
            part[part_hash(units[i], cache, min_age_s)].append(i)
        for ph, sub in part.items():
            if len(sub) < 2:
                continue
            full = defaultdict(list)
            for i in sub:
                hh = ml.sha256_cached(cache, units[i]["path"], None, min_age_s)
                units[i]["sha256"] = hh
                full[hh].append(i)
            for hh, g in full.items():
                g = sorted(g)
                for i in g[1:]:
                    cls[rep(i)] = rep(g[0])
    if cache is not None:
        cache.commit()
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

    if not a["exact_only"]:
        # ---- perceptual features (parallel)
        print(f"computing perceptual hashes with {a['workers']} workers ...", file=sys.stderr)
        with cf.ThreadPoolExecutor(a["workers"]) as ex:
            for u, f in zip(units, ex.map(lambda u: features(u, cache, min_age_s), units)):
                u["feat"] = f
        if cache is not None:
            cache.commit()
        # ---- images: candidates from a multi-index on 8 bytes of the pHash
        imgs = [i for i in members_of if units[i]["kind"] == "image" and units[i]["feat"].get("img")]
        chunks = defaultdict(set)
        for i in imgs:
            ph = units[i]["feat"]["img"][0]
            for k in range(8):
                chunks[(k, (ph >> (8 * k)) & 0xFF)].add(i)
        cand = set()
        for ids in chunks.values():
            if len(ids) > 1 and len(ids) < 5000:
                ids = sorted(ids)
                for x in range(len(ids)):
                    for y in range(x + 1, len(ids)):
                        cand.add((ids[x], ids[y]))
        for i, j in sorted(cand):
            verdict(i, j)
        # ---- videos: aspect + duration buckets (every pair verified directly - no transitive skip)
        vids = [i for i in members_of if units[i]["kind"] == "video" and units[i]["feat"].get("vid")]
        vb = defaultdict(list)
        for i in vids:
            vb[round(aspect(units[i]), 1)].append(i)
        for ids in vb.values():
            ids.sort(key=lambda i: (units[i]["duration"], i))
            for x in range(len(ids)):
                for y in range(x + 1, len(ids)):
                    A, B = units[ids[x]], units[ids[y]]
                    verdict(ids[x], ids[y])
                    if B["duration"] > A["duration"] * 3 + 5:
                        break

    # ---- groups (card D13): no transitive grouping. A "same" edge only proposes a component;
    # a group is built around its keeper and a class joins only if it is verified "same" DIRECTLY
    # with the keeper AND with every member admitted before it (clique). A chain A~B~C with
    # A != C therefore never puts A and C in one group, whichever of them is the keeper.
    comp = {r: r for r in members_of}

    def croot(r):
        while comp[r] != r:
            comp[r] = comp[comp[r]]
            r = comp[r]
        return r
    for (x, y), (v, _) in sorted(verdicts.items()):
        if v == "same":
            comp[croot(x)] = croot(y)
    components = defaultdict(list)
    for r in sorted(members_of):
        components[croot(r)].append(r)

    final = []                              # list of lists of class representatives
    for root in sorted(components):
        remaining = components[root]
        while remaining:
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
    for gn, group in enumerate(final):
        ids = [i for r in group for i in members_of[r]]
        for r in group:
            group_of[r] = gn
        if len(ids) < 2:
            continue
        ranked, use_rate = rank_group([units[i] for i in ids], a["ref"])
        keep = ranked[0]
        kr = rep(idx[keep["path"]])

        def edge(r1, r2):
            if r1 == r2:
                return f"identical bytes sha256 {units[r1]['sha256'][:12]}"
            return verdict(r1, r2)[1]
        members = []
        for u in sorted(ranked, key=pathkey):
            i = idx[u["path"]]
            is_ref = is_reference(u, a["ref"])
            if u is keep:
                reason = "keeper"
                ev = sorted({edge(kr, rep(idx[o["path"]])) for o in ranked if o is not keep})[:2]
            else:
                reason = "reference folder - never moved" if is_ref else keeper_compare(keep, u, a["ref"], use_rate)[1]
                ev = [edge(kr, rep(i))]     # the loser's DIRECT verification against the keeper
            members.append({"path": u["path"], "keep": u is keep or is_ref, "reference": is_ref,
                            "keeper": u is keep, "reason": reason, "why": reason,
                            "evidence": ev, "w": u["w"], "h": u["h"], "size": u["size"],
                            "duration": u["duration"], "codec": u["codec"], "dto": u["dto"],
                            "gps": u["gps"], "transcoded": u["transcoded"], "make": u["make"],
                            "sidecars": u["sidecars"], "live": u["live"], "root": u["root"]})
        merge = []
        for mbr in members:
            if not mbr["keep"]:
                if mbr["gps"] and not keep["gps"]:
                    merge.append(f"GPS from {mbr['path']}")
                if mbr["dto"] and not keep["dto"]:
                    merge.append(f"capture date from {mbr['path']}")
        out_groups.append({"tier": "exact" if len(group) == 1 else "same", "keeper": keep["path"],
                           "members": members, "metadata_hints": merge})
    out_groups.sort(key=lambda g: os.path.normpath(g["keeper"]))
    for g in out_groups:  # sidecars the keeper lacks (ratings/labels may live in a loser)
        km = next(m for m in g["members"] if m["keeper"])
        g["metadata_hints"].extend(sidecar_hints(km, g["members"]))

    # related: every pair of classes that looks alike but is not in one final group, including
    # "same" pairs split by the clique rule (reported, never moved)
    rel = []
    seen = set()
    for (x, y), (v, why) in sorted(verdicts.items()):
        if v == "different" or group_of[x] == group_of[y]:
            continue
        if v == "same":
            why = (f"looks the same ({why}), but not grouped: not the same as every member of the "
                   f"other's group (chained match) - review")
        for i in members_of[x]:
            for j in members_of[y]:
                k = (min(i, j), max(i, j))
                if k not in seen:
                    seen.add(k)
                    if units[i]["kind"] == "video":   # shorter video first (as before D13)
                        k = tuple(sorted(k, key=lambda n: (units[n]["duration"], n)))
                    rel.append({"a": units[k[0]]["path"], "b": units[k[1]]["path"], "why": why})
    series_of = assign_series(rel)
    for r in rel:
        r["risk"] = related_risk(r["why"])
        s = series_of.get((r["a"], r["b"]))
        r["series"] = s
    rel.sort(key=lambda r: (-r["risk"], r["a"], r["b"], r["why"]))

    # identity of every file apply.py may touch (members, sidecars, Live Photo partners) so a stale
    # plan is detected by size + mtime + SHA-256, not just size/mtime
    manifest = {}
    for g in out_groups:
        for mbr in g["members"]:
            for p in [mbr["path"]] + list(mbr["sidecars"]) + list(mbr["live"]):
                if p not in manifest:
                    st = os.stat(p)
                    manifest[p] = {"size": st.st_size, "mtime_ns": st.st_mtime_ns,
                                   "sha256": ml.sha256_cached(cache, p, None, min_age_s)}

    plan = {"created": dt.datetime.now().isoformat(timespec="seconds"), "roots": a["roots"],
            "schema": 2, "manifest": manifest,
            "scan_options": {"exact_only": a["exact_only"], "min_age_min": a["min_age"],
                             "min_size_bytes": a["min_size"], "workers": a["workers"],
                             "quarantine": a["quarantine"]},
            "tool_versions": tool_versions(),
            "reference": a["ref"], "groups": out_groups, "related": rel,
            "skipped": [{"path": p, "reason": r} for p, r in skipped],
            "files": {u["path"]: [u["size"], u["mtime"]] for u in units}}
    with open(os.path.join(out, "plan.json"), "w", encoding="utf-8") as pf:
        json.dump(plan, pf, indent=1, ensure_ascii=False, sort_keys=True)
    with open(os.path.join(out, "report.csv"), "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["group", "tier", "action", "path", "resolution", "size_bytes", "duration",
                    "codec", "capture_date", "gps", "reason", "evidence", "risk", "series"])
        for n, g in enumerate(out_groups, 1):
            for mbr in g["members"]:
                w.writerow([n, g["tier"], "KEEP" if mbr["keep"] else "quarantine", mbr["path"],
                            f"{mbr['w']}x{mbr['h']}", mbr["size"], mbr["duration"] or "", mbr["codec"],
                            mbr["dto"], mbr["gps"], mbr["why"], " | ".join(mbr["evidence"]), "", ""])
        for r in rel:
            w.writerow(["", "related", "review", r["a"], "", "", "", "", "", "", r["why"], r["b"],
                        f"{r['risk']:.3f}", r["series"] or ""])
    if a["thumbs"]:
        write_html(out, out_groups, rel)
    if cache is not None:
        pruned = cache.prune(a["roots"])
        print(f"content cache: sha256 {cache.hits('sha256')} hits {cache.misses('sha256')} misses, "
              f"partial {cache.hits('part')} hits {cache.misses('part')} misses, "
              f"features {cache.hits('feat')} hits {cache.misses('feat')} misses, "
              f"exiftool {cache.hits('exiftool')} hits {cache.misses('exiftool')} misses, "
              f"pruned {pruned} ({a['cache']})", file=sys.stderr)
        cache.close()
    n_q = sum(1 for g in out_groups for m in g["members"] if not m["keep"])
    freed = sum(m["size"] for g in out_groups for m in g["members"] if not m["keep"])
    lines = [f"scanned: {len(files)} files, {len(units)} media units ({sum(u['kind'] == 'image' for u in units)} "
             f"images, {sum(u['kind'] == 'video' for u in units)} videos)",
             f"duplicate groups: {len(out_groups)} (exact {sum(g['tier'] == 'exact' for g in out_groups)}, "
             f"same content {sum(g['tier'] == 'same' for g in out_groups)})",
             f"to quarantine after approval: {n_q} files, {freed / 1e6:.1f} MB",
             f"related (review only, never moved): {len(rel)} pair(s), "
             f"in {len({r['series'] for r in rel if r['series']})} series + "
             f"{sum(1 for r in rel if not r['series'])} single pair(s)",
             f"related risk order: highest {max((r['risk'] for r in rel), default=0):.3f}, "
             f"lowest {min((r['risk'] for r in rel), default=0):.3f}",
             f"metadata hints (keeper lacks date/GPS a duplicate has): "
             f"{sum(1 for g in out_groups if g['metadata_hints'])}",
             f"skipped: {len(skipped)} (cloud placeholders / still syncing)",
             f"takeout: {tq['cross_matched']} cross-part + {tq['own_title_matched']} own-folder title attached, "
             f"{tq['cross_ambiguous']} ambiguous (P4, left unattached)"]
    open(os.path.join(out, "summary.txt"), "w").write("\n".join(lines) + "\n")
    print("\n".join(lines))
    print(f"\nplan: {out}/plan.json  report: {out}/report.html, report.csv")


def write_html(out, groups, rel):
    tdir = os.path.join(out, "thumbs")
    os.makedirs(tdir, exist_ok=True)

    shown = [dict(r) for r in rel]
    for r in shown:
        r.setdefault("risk", related_risk(r["why"]))
    if any("series" not in r for r in shown):
        series_of = assign_series(shown)
        for r in shown:
            r.setdefault("series", series_of.get((r["a"], r["b"])))

    def pair_row(r):
        ta, tb = thumb(r["a"]), thumb(r["b"])
        ia = f"<img loading='lazy' decoding='async' src='{ta}'>" if ta else "<span class=np>(no preview)</span>"
        ib = f"<img loading='lazy' decoding='async' src='{tb}'>" if tb else "<span class=np>(no preview)</span>"
        sid = f" [{e(r['series'])}]" if r["series"] else ""
        return (f"<div class='g rp'><div class=m>{ia}{e(r['a'])}</div>"
                f"<div class=m>{ib}{e(r['b'])}</div>"
                f"<p>risk {r['risk']:.3f}{sid} - {e(r['why'])}</p></div>")

    series = defaultdict(list)
    for r in shown:
        if r["series"]:
            series[r["series"]].append(r)
    order = lambda r: (-r["risk"], r["a"], r["b"], r["why"])
    flat = sorted((r for r in shown if not r["series"]), key=order)
    for v in series.values():
        v.sort(key=order)
    series_ids = sorted(series, key=lambda s: (-max(r["risk"] for r in series[s]),
                                               int(s[1:]) if s[1:].isdigit() else 0, s))
    npages = max(1, (len(flat) + RELATED_PAGE_SIZE - 1) // RELATED_PAGE_SIZE)

    def thumb(path):
        # Through the shared decode helper (card D10): the same two-stage pipeline as
        # hashing/verification, so the reviewed thumbnail cannot differ in orientation
        # or content from what was compared. Videos use the frame at 1 s, like before.
        # The name carries the thumbnail-pipeline version plus the source size and
        # mtime: a re-scan into an existing PLAN_DIR never reuses a thumbnail made
        # by an older pipeline, nor one of a file replaced at the same path.
        try:
            st = os.stat(path)
        except OSError:
            return None
        key = f"{sl.THUMB_VERSION}|{st.st_size}|{st.st_mtime_ns}|{path}"
        name = hashlib.sha1(key.encode()).hexdigest()[:16] + ".jpg"
        t = os.path.join(tdir, name)
        if not os.path.exists(t):
            sl.write_thumbnail(path, t, t=1.0 if ext(path) in ml.VIDEO_EXT else None)
        return "thumbs/" + name if os.path.exists(t) else None
    e = html.escape
    n_series_pairs = sum(len(v) for v in series.values())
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
            f"{len(rel)} related pair(s) at the end (never moved), ordered by risk "
            f"(closest to 'same' first): {len(series)} template series "
            f"({n_series_pairs} pairs, collapsed below) + {len(flat)} single pair(s).</p>"]
    for n, g in enumerate(groups, 1):
        rows.append(f"<div class=g><b>#{n} {g['tier']}</b>")
        for m in g["members"]:
            th = thumb(m["path"])
            img = f"<img src='{th}'>" if th else "<span class=np>(no preview)</span>"
            rows.append(f"<div class='m {'k' if m['keep'] else 'q'}'>{img}"
                        f"<b>{'KEEP' if m['keep'] else 'quarantine'}</b> {m['w']}x{m['h']}, "
                        f"{m['size'] / 1e6:.2f} MB {e(m['codec'])}<br>{e(m['dto'] or 'no date')}"
                        f"{' GPS' if m['gps'] else ''}<br>{e(m['path'])}<br><i>{e(m['why'])}</i></div>")
        if g["metadata_hints"]:
            rows.append("<p>Metadata hint: " + e("; ".join(g["metadata_hints"])) + "</p>")
        rows.append("</div>")
    if rel:
        rows.append("<h2>Related (review only, never moved - closest to 'same' first)</h2>")
        for sid in series_ids:
            members = sorted({p for r in series[sid] for p in (r["a"], r["b"])})
            top = max(r["risk"] for r in series[sid])
            rows.append(f"<details class=g><summary>{e(sid)}: {len(members)} files, "
                        f"{len(series[sid])} pairs (highest risk {top:.3f}) - click to expand</summary>")
            rows.append("<p>" + "<br>".join(e(p) for p in members) + "</p>")
            for r in series[sid]:
                rows.append(pair_row(r))
            rows.append("</details>")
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


if __name__ == "__main__":
    main()
