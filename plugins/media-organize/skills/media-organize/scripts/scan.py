#!/usr/bin/env python3
"""Plan how to organize a media library by capture date. READ-ONLY.

Usage:
  python3 -I scan.py SRC [SRC ...] --dest DEST --out PLAN_DIR
                     [--tz America/Sao_Paulo|local] [--video-local]
                     [--overrides overrides.csv] [--layout year|keep]
                     [--accept-date-only] [--min-age MINUTES] [--include-sensitive]

--min-age (default 10): skip files modified in the last N minutes - they may still
be syncing (iCloud) or extracting (Takeout). Re-run later; finished files are kept.
--accept-date-only: organise files whose only evidence is a date without time
(WhatsApp IMG-YYYYMMDD-WAnnnn, "holiday 2019-07-04.jpg") as YYYY-MM-DD_000000,
ordered by the WhatsApp counter / original name. Default: send them to review.

Sensitive material (media-sensitive): a file named `<stem>.nsfw.<ext>` keeps the marker in
its new name (`YYYY-MM-DD_HHMMSS_0001.nsfw.<ext>`); the marker never changes the date,
the sequence or collision checks, and if ANY member of a unit (sidecar, Live Photo
partner, Takeout json) carries it the whole unit gets it. Everything under a `_sensivel/`
folder is skipped (and counted in the summary) unless --include-sensitive is given; then
it is organised into DEST/_sensivel/YYYY/ (undated: DEST/_sensivel/_revisar/), keeping the
segregation. `_sensivel/_quarentena/` is never touched.

Writes to PLAN_DIR (never touches SRC or DEST):
  plan.json    every operation (source -> target) with the date evidence
  plan.csv     the same, for spreadsheets
  review.csv   files that need a human decision (suspicious / undated / conflicts)
  summary.txt  counts per date source, status and target folder

Naming: DEST/YYYY/YYYY-MM-DD_HHMMSS.ext (local capture time). When more than one
file group falls on the same second, every one of them gets _0001, _0002, ...
(ordered by sub-second, burst order, original name). A name already present in
DEST is never reused: an existing bare name counts as the first of its second.
Sidecars (.xmp/.aae/Takeout .json) and Live Photo / RAW+JPEG pairs travel with
their main file and share its new name - but only with positive evidence of ONE
capture (Live ID, matching capture times, a short same-stem motion part without
a Live ID, edited-variant names); a shared stem
alone never groups files (references/grouping.md).
Files whose date is suspicious or unknown go to DEST/_revisar/ with their
original name (see references/date-recovery.md).
"""
import csv
import datetime as dt
import hashlib
import json
import os
import re
import sys
from collections import defaultdict

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import medialib as ml  # noqa: E402

SKIP_DIRS = {".git", "@eaDir", ".Trash", ".Trashes", ".Spotlight-V100", ".fseventsd",
             "_revisar", "_duplicados"}


def parse_args(argv):
    a = {"src": [], "dest": None, "out": None, "tz": "local", "video_utc": True,
         "overrides": None, "layout": "year", "date_only": False, "min_age": 10.0,
         "include_sensitive": False}
    it = iter(argv)
    for x in it:
        if x == "--dest":
            a["dest"] = next(it)
        elif x == "--out":
            a["out"] = next(it)
        elif x == "--tz":
            a["tz"] = next(it)
        elif x == "--video-local":
            a["video_utc"] = False
        elif x == "--overrides":
            a["overrides"] = next(it)
        elif x == "--layout":
            a["layout"] = next(it)
        elif x == "--accept-date-only":
            a["date_only"] = True
        elif x == "--include-sensitive":
            a["include_sensitive"] = True
        elif x == "--min-age":
            a["min_age"] = float(next(it))
        elif x.startswith("--"):
            sys.exit(f"unknown option {x}")
        else:
            a["src"].append(x)
    if not a["src"] or not a["dest"] or not a["out"]:
        print(__doc__)
        sys.exit(2)
    return a


SF_DATALESS = 0x40000000  # macOS: iCloud Drive / File Provider placeholder not downloaded


def is_placeholder(path):
    try:
        st = os.stat(path)
    except OSError:
        return False
    if getattr(st, "st_flags", 0) & SF_DATALESS:
        return True
    return st.st_size > 0 and getattr(st, "st_blocks", 1) == 0  # sparse cloud stub


def walk(roots):
    for root in roots:
        root = os.path.abspath(root)
        if ml.is_in_photos_library(root):
            sys.exit(f"refusing to scan inside a Photos library: {root} "
                     "(export the originals first, see SKILL.md)")
        for d, dirs, files in os.walk(root):
            dirs[:] = sorted(x for x in dirs if x not in SKIP_DIRS and not x.startswith(".")
                             and not x.lower().endswith(".photoslibrary"))
            for f in sorted(files):
                if f.startswith(".") or f.startswith("._"):
                    continue
                yield root, os.path.join(d, f)


SENSITIVE_DIR = "_sensivel"
QUARANTINE_DIR = "_quarentena"


def in_dir(p, name):
    return name in os.path.dirname(os.path.abspath(p)).split(os.sep)


def is_sensitive(p):
    return in_dir(p, SENSITIVE_DIR)


def ext_of(p):
    return os.path.splitext(p)[1].lower().lstrip(".")


# ---- grouping: one unit = one capture (references/grouping.md) ----------------------
LIVE_STILL = {"jpg", "jpeg", "heic", "heif"}
LIVE_VIDEO = {"mov", "mp4"}
RENDITION = {"jpg", "jpeg", "heic", "heif", "tif", "tiff"}
LIVE_TOL = 2   # s, Live Photo still vs motion part (same capture clock)
LIVE_BEFORE = 4  # s, equal Live ID only: the motion part may START this long before the still
MOTION_MAX_S = 4.5  # s, Takeout Live/motion part without ContentIdentifier (G4, same evidence as convert N4b)
RAW_TOL = 1    # s, RAW vs in-camera JPEG/HEIC (same shutter)
EDIT_TOL = 2   # s, edited render/copy vs original (renders keep the capture time)
EDITED_COPY_RE = re.compile(r"^(?P<core>.+?)-(?:edited|editado|editada)(?P<n>\(\d+\))?$", re.I)
APPLE_EDIT_RE = re.compile(r"^img_e(\d+)$", re.I)


def base_stem(p):
    """Lower-case NFC stem without the .nsfw marker: the key files of one capture share."""
    return ml.nfc(os.path.splitext(ml.strip_nsfw_marker(os.path.basename(p)))[0]).lower()


def edited_of(p):
    """(original stem, 'apple'|'copy') for edited variants, else None."""
    st = base_stem(p)
    m = APPLE_EDIT_RE.match(st)
    if m:
        return f"img_{m.group(1)}", "apple"
    m = EDITED_COPY_RE.match(st)
    if m:
        return m.group("core") + (m.group("n") or ""), "copy"
    return None


def collect(files):
    """Split scanned files per folder into media, sidecars and non-media (no metadata needed)."""
    by_dir = defaultdict(list)
    for root, p in files:
        by_dir[os.path.dirname(p)].append((root, p))
    dirs, others = {}, []
    for d, items in by_dir.items():
        dirs[d] = {"media": [(r, p) for r, p in items if ext_of(p) in ml.MEDIA_EXT],
                   "side": {os.path.basename(p): (r, p) for r, p in items
                            if ext_of(p) in ml.SIDECAR_EXT}}
        others += [(r, p, "not media") for r, p in items
                   if ext_of(p) not in ml.MEDIA_EXT and ext_of(p) not in ml.SIDECAR_EXT]
    return dirs, others


def evidence_times(p, meta, takeout_utc, tz):
    """Capture times written AT capture, for grouping only (never names, folders, XMP or
    QuickTime CreateDate, whose UTC/local meaning depends on the device).
    {"local": camera wall clock, "utc": own Takeout time, "mixed": local, else Takeout
    converted with --tz} - any of them None when unknown."""
    m = meta.get(os.path.abspath(p), {})
    vals = [ml.tag(m, "ExifIFD:DateTimeOriginal", "DateTimeOriginal"),
            ml.tag(m, "Keys:CreationDate", "QuickTime:CreationDate", "ItemList:CreationDate")]
    if ext_of(p) not in ml.VIDEO_EXT:
        vals.append(ml.tag(m, "ExifIFD:CreateDate", "XMP-xmp:CreateDate", "XMP-photoshop:DateCreated"))
    local = None
    for v in vals:
        r = ml.parse_dt(v)
        if r and not ml.is_bad_date(r[0]):
            local = r[0]
            break
    utc = takeout_utc if takeout_utc and not ml.is_bad_date(takeout_utc) else None
    return {"local": local, "utc": utc,
            "mixed": local or (ml.utc_to_local(utc, tz) if utc else None)}


def _signed(a, b):
    """b minus a in seconds, comparing like with like: Takeout vs Takeout (both UTC: --tz
    and travel do not matter), else camera clock vs camera clock, else mixed. None when
    either side has no capture time."""
    for k in ("utc", "local", "mixed"):
        if a["t"][k] is not None and b["t"][k] is not None:
            return (b["t"][k] - a["t"][k]).total_seconds()
    return None


def _delta(a, b):
    d = _signed(a, b)
    return None if d is None else abs(d)


def _agree(a, b, tol):
    d = _delta(a, b)
    return d is not None and d <= tol


def video_duration_s(m):
    """Video length in seconds from exiftool metadata. exiftool_json runs with
    `-n`, so Duration is usually already a number of seconds; plain '3.2 s'
    text is accepted too. None when unknown (never guessed)."""
    v = ml.tag(m, "Duration")
    if v is None:
        return None
    try:
        return float(v)
    except (TypeError, ValueError):
        pass
    mt = re.match(r"\s*(\d+(?:\.\d+)?)\s*s", str(v), re.I)
    return float(mt.group(1)) if mt else None


def _contradict(a, b, tol, tz_ok=False):
    """Both times known and incompatible. tz_ok: a whole quarter-hour offset <= 14 h is a
    UTC/local mix-up, not a different capture."""
    d = _delta(a, b)
    if d is None or d <= tol:
        return False
    return not (tz_ok and d <= 14 * 3600 + tol and abs(d - round(d / 900) * 900) <= tol)


def _live_contradict(still, video):
    """Equal Live ID: the video may start up to LIVE_BEFORE s before the still (Apple records
    ~1.5 s before and ~1.5 s after the shutter) but at most LIVE_TOL s after it. Else as
    _contradict(tz_ok=True): a whole quarter-hour offset <= 14 h is a UTC/local mix-up."""
    d = _signed(still, video)
    if d is None or -LIVE_BEFORE <= d <= LIVE_TOL:
        return False
    return not (abs(d) <= 14 * 3600 + LIVE_TOL and abs(abs(d) - round(abs(d) / 900) * 900) <= LIVE_TOL)


COPY_PREFIX_RE = re.compile(r"^(?:copy of |copia de |cópia de )+", re.I)
COUNTER_RE = re.compile(r"^(?P<core>.*?)(?: ?\((?P<n>\d+)\))$")


def copy_key(stem):
    """(core, copy marker) of a same-folder copy name: `img_1`, `img_1(1)`, `img_1 (1)` and
    `copy of img_1` share the core; the marker tells the copies apart."""
    cp = bool(COPY_PREFIX_RE.match(stem))
    stem = COPY_PREFIX_RE.sub("", stem)
    m = COUNTER_RE.match(stem)
    return (m.group("core"), (cp, int(m.group("n")))) if m else (stem, (cp, 0))


def _live_id_pairs(pool, xs):
    """(still, video) edges among the files sharing ONE Live ID in a folder. Exactly one still
    + one video: that pair (any stem). Copies (several stills/videos): one still with one
    video only when core name AND copy marker are equal and unique on both sides; the rest
    stay single. Never more than one still + one video, never a chain."""
    S = [i for i in xs if pool[i]["ext"] in LIVE_STILL]
    V = [i for i in xs if pool[i]["ext"] in LIVE_VIDEO]
    if len(xs) == 2 and len(S) == 1 and len(V) == 1:
        pairs = [(S[0], V[0])]
    else:
        ks, kv = defaultdict(list), defaultdict(list)
        for i in S:
            ks[copy_key(pool[i]["stem"])].append(i)
        for i in V:
            kv[copy_key(pool[i]["stem"])].append(i)
        pairs = [(a[0], kv[k][0]) for k, a in ks.items() if len(a) == 1 and len(kv.get(k, ())) == 1]
    return [(s, v) for s, v in pairs if not _live_contradict(pool[s], pool[v])]


def _unique_pairs(cands):
    """Accept an edge only when both ends have exactly one candidate of this type."""
    n = defaultdict(int)
    for a, b in cands:
        n[a] += 1
        n[b] += 1
    return [(a, b) for a, b in cands if n[a] == 1 and n[b] == 1]


def main_order(a):
    """Main file of a unit: non-RAW still, then RAW, then video."""
    return (a["ext"] in ml.VIDEO_EXT, a["ext"] in ml.RAW_EXT, a["path"])


def pair_atoms(pool):
    """Live Photo (E1) and RAW+rendition (E2) edges between single files -> components.
    Each atom has at most one edge of each type, so a unit never chains."""
    cand_live, cand_raw = set(), set()
    by_cid, by_stem = defaultdict(list), defaultdict(list)
    for i, a in enumerate(pool):
        by_stem[a["stem"]].append(i)
        if a["cid"]:
            by_cid[a["cid"]].append(i)
    for xs in by_cid.values():  # E1a: equal Live ID (see _live_id_pairs)
        cand_live.update(_live_id_pairs(pool, xs))
    for xs in by_stem.values():
        for s in (i for i in xs if pool[i]["ext"] in LIVE_STILL):
            for v in (i for i in xs if pool[i]["ext"] in LIVE_VIDEO):  # E1b: same stem + same time
                if not (pool[s]["cid"] and pool[v]["cid"]) and _agree(pool[s], pool[v], LIVE_TOL):
                    cand_live.add((s, v))
        for s in (i for i in xs if pool[i]["ext"] in LIVE_STILL):  # E1c: Takeout motion without Live ID (G4)
            for v in (i for i in xs if pool[i]["ext"] in LIVE_VIDEO):
                if (pool[s]["cid"] is None and pool[v]["cid"] is None
                        and pool[v]["dur"] is not None and pool[v]["dur"] <= MOTION_MAX_S
                        and not _contradict(pool[s], pool[v], LIVE_TOL, tz_ok=True)):
                    cand_live.add((s, v))
        for r in (i for i in xs if pool[i]["ext"] in ml.RAW_EXT):
            for j in (i for i in xs if pool[i]["ext"] in RENDITION):  # E2
                if _agree(pool[r], pool[j], RAW_TOL):
                    cand_raw.add((r, j))
    parent = list(range(len(pool)))

    def find(x):
        while parent[x] != x:
            x = parent[x]
        return x
    for cands in (cand_live, cand_raw):  # typed edges: a file never takes two of one type
        for a, b in _unique_pairs(sorted(cands)):
            parent[find(a)] = find(b)
    comps = defaultdict(list)
    for i, a in enumerate(pool):
        comps[find(i)].append(a)
    return [sorted(c, key=main_order) for c in comps.values()]


def claim_takeout_jsons(atoms, names):
    """Each Takeout json belongs to exactly the file it names; shared claims -> the file whose
    full name it carries, else nobody (returned as ambiguous)."""
    claims = defaultdict(list)
    for a in atoms:
        p = a["path"]
        tj = ml.takeout_json_for(p, names)
        if not tj and ml.has_nsfw_marker(os.path.basename(p)):
            tj = ml.takeout_json_for(os.path.join(os.path.dirname(p),
                                                  ml.strip_nsfw_marker(os.path.basename(p))), names)
        if tj:
            claims[tj].append(a)
    ambiguous = []
    for tj, xs in sorted(claims.items()):
        if len(xs) > 1:
            low = ml.nfc(tj).lower()
            xs = [a for a in xs if any(low.startswith(ml.nfc(b).lower() + ".") for b in
                                       (os.path.basename(a["path"]),
                                        ml.strip_nsfw_marker(os.path.basename(a["path"]))))]
        if len(xs) == 1:
            xs[0]["takeout_name"] = tj
        else:
            ambiguous.append(tj)
    return ambiguous


def sidecar_claimants(name, atoms):
    """Atoms a .xmp/.aae sidecar may belong to: exact `name.ext.xmp`, else by stem."""
    inner = os.path.splitext(ml.nfc(ml.strip_nsfw_marker(name)).lower())[0]
    exact = [a for a in atoms
             if ml.nfc(ml.strip_nsfw_marker(os.path.basename(a["path"]))).lower() == inner]
    if exact:
        return exact
    st = re.sub(r"^img_o(\d+)$", r"img_\1", inner)  # Apple IMG_O1234.AAE -> IMG_1234
    return [a for a in atoms if a["stem"] == st]


def build_units(dirs, meta, tz):
    """Units of one capture each (see references/grouping.md). Returns (units, others)."""
    units, others = [], []
    for d, info in dirs.items():
        side = info["side"]
        atoms = []
        for r, p in info["media"]:
            m = meta.get(os.path.abspath(p), {})
            cid = ml.tag(m, "ContentIdentifier", "MediaGroupUUID")
            atoms.append({"path": p, "root": r, "stem": base_stem(p), "ext": ext_of(p),
                          "video": ext_of(p) in ml.VIDEO_EXT, "cid": str(cid) if cid else None,
                          "dur": video_duration_s(m),
                          "edited": edited_of(p), "takeout_name": None, "sidecars": []})
        amb_json = claim_takeout_jsons(atoms, list(side))
        for a in atoms:
            tko = ml.read_takeout_time(os.path.join(d, a["takeout_name"])) if a["takeout_name"] else None
            a["t"] = evidence_times(a["path"], meta, tko, tz)
        # 1. originals pair among themselves (edited variants kept apart)
        dir_units = [{"atoms": c, "edited": []} for c in pair_atoms([a for a in atoms if not a["edited"]])]
        # 2. an edited variant joins the ONE unit holding its original (E3 Apple, E4 copies)
        idx = defaultdict(list)
        for u in dir_units:
            for a in u["atoms"]:
                idx[(a["stem"], a["video"])].append((u, a))
        leftover = []
        for e in sorted((a for a in atoms if a["edited"]), key=lambda a: a["path"]):
            core, how = e["edited"]
            if how == "apple":  # renders often lose EXIF: unknown time is fine, a different one is not
                ok = [u for u, a in idx[(core, e["video"])] if not _contradict(e, a, EDIT_TOL)]
            else:  # Takeout/editor copies may be re-uploads: require an agreeing own time
                ok = [u for u, a in idx[(core, e["video"])] if _agree(e, a, EDIT_TOL)]
            us = {id(u): u for u in ok}
            if len(us) == 1:
                next(iter(us.values()))["edited"].append(e)
            else:
                leftover.append(e)
        # 3. edited files without a unique original stand alone (still paired by E1/E2)
        dir_units += [{"atoms": c, "edited": []} for c in pair_atoms(leftover)]
        unit_of = {}
        for u in dir_units:
            for a in u["atoms"] + u["edited"]:
                unit_of[a["path"]] = id(u)
        # 4. XMP/AAE sidecars: their own file, or the single unit / still they can belong to
        used = {a["takeout_name"] for a in atoms if a["takeout_name"]} | set(amb_json)
        for name in sorted(side):
            if name in used or ext_of(name) == "json":
                continue
            cl = sidecar_claimants(name, atoms)
            if not cl:
                continue
            owner = None
            if len({unit_of[a["path"]] for a in cl}) == 1:
                owner = sorted(cl, key=lambda a: (bool(a["edited"]),) + main_order(a))[0]
            else:
                stills = [a for a in cl if not a["video"]]
                owner = stills[0] if len(stills) == 1 else None
            used.add(name)
            if owner is None:
                others.append((side[name][0], side[name][1],
                               "ambiguous sidecar: its name matches several separate captures "
                               "(references/grouping.md) - attach it by hand"))
            else:
                owner["sidecars"].append(side[name][1])
        for name in amb_json:
            others.append((side[name][0], side[name][1],
                           "ambiguous Takeout json: several files claim it - attach it by hand"))
        for name, (r, p) in side.items():
            if name not in used:
                others.append((r, p, "orphan sidecar"))
        for u in dir_units:
            members, edited = u["atoms"], sorted(u["edited"], key=lambda a: a["path"])
            main = members[0]
            alls = members + edited
            tk = {a["path"]: os.path.join(d, a["takeout_name"]) for a in alls if a["takeout_name"]}
            units.append({
                "dir": d, "root": main["root"], "main": main["path"],
                "members": [a["path"] for a in members], "edited": [a["path"] for a in edited],
                "sidecars": [s for a in alls for s in a["sidecars"]],
                "owner": {s: a["path"] for a in alls for s in a["sidecars"]},
                "takeouts": tk,
                # unit date: the main file's own json; a partner's only after it proved the capture
                "takeout": tk.get(main["path"]) or next((tk[a["path"]] for a in members
                                                         if a["path"] in tk), None)})
    return units, others


def unit_files(g):
    return g["members"] + g["edited"] + g["sidecars"] + list(g["takeouts"].values())


def load_overrides(path):
    out = {}
    if not path:
        return out
    with open(path, newline="", encoding="utf-8") as f:
        for row in csv.DictReader(f):
            p = os.path.abspath(row.get("path", ""))
            val = (row.get("approved_datetime") or row.get("datetime") or "").strip()
            if p and val:
                r = ml.parse_dt(val.replace("T", " ") if len(val) > 10 else val + " 00:00:00")
                if r:
                    out[p] = r[0]
    return out


def name_counter(path):
    """Numeric counter in the original name: IMG_1234 -> 1234, WA0007 -> 7, PXL ms."""
    stem = os.path.splitext(ml.strip_nsfw_marker(os.path.basename(path)))[0]
    fn = ml.date_from_filename(path)
    if fn and fn[4]:
        return int(fn[4])
    m = re.search(r"(\d+)(?!.*\d)", stem)
    return int(m.group(1)) if m and len(m.group(1)) <= 6 else 0


def order_key(g):
    sub = str(g["date"]["subsec"] or "")
    if not sub:
        fn = ml.date_from_filename(g["main"])
        if fn and fn[4] and fn[1]:  # PXL_..._005706479 -> milliseconds
            sub = fn[4]
    return (sub.ljust(6, "0"), str(g["burst"]), float(g["runtime"] or 0), name_counter(g["main"]),
            ml.strip_nsfw_marker(os.path.basename(g["main"])).lower(), hashlib.sha1(g["main"].encode()).hexdigest())


def existing_index(dest_dir, sources=frozenset()):
    """Names already in a destination folder: base -> max sequence (0 = bare name).
    Files that are themselves being organised in this run do not count."""
    idx = {}
    if not os.path.isdir(dest_dir):
        return idx
    for f in os.listdir(dest_dir):
        if os.path.join(dest_dir, f).lower() in sources:
            continue
        m = re.match(r"^(\d{4}-\d{2}-\d{2}_\d{6})(?:_(\d{4}))?\.", f)
        if m:
            b = m.group(1).lower()
            idx[b] = max(idx.get(b, -1), int(m.group(2) or 0))
    return idx


def main():
    a = parse_args(sys.argv[1:])
    tz = ml.tzinfo(a["tz"])
    dest = os.path.abspath(a["dest"])
    out = os.path.abspath(a["out"])
    for s in a["src"]:
        if os.path.commonpath([os.path.abspath(s), out]) == os.path.abspath(s):
            sys.exit("--out must be outside the source folders")
    os.makedirs(out, exist_ok=True)

    files, placeholders, fresh = [], [], []
    now = dt.datetime.now().timestamp()
    sens_skipped = []
    for root, p in walk(a["src"]):
        if is_sensitive(p) and (in_dir(p, QUARANTINE_DIR) or not a["include_sensitive"]):
            sens_skipped.append((root, p))
            continue
        if is_placeholder(p):
            placeholders.append((root, p))
        elif a["min_age"] and now - os.stat(p).st_mtime < a["min_age"] * 60:
            fresh.append((root, p))
        else:
            files.append((root, p))
    # metadata first: units are formed from capture evidence (references/grouping.md).
    # Reading a fresh file is harmless; the whole final unit waits if any file is fresh.
    dirs, others = collect(files + fresh)
    paths = [p for info in dirs.values() for _, p in info["media"]] + \
            [p for info in dirs.values() for _, p in info["side"].values() if ext_of(p) == "xmp"]
    print(f"reading metadata of {len(paths)} files with exiftool ...", file=sys.stderr)
    meta = ml.exiftool_json(paths)
    groups, side_others = build_units(dirs, meta, tz)
    others += side_others
    fresh_set = {p for _, p in fresh}
    root_of = {p: r for r, p in files + fresh}
    waiting = [g for g in groups if fresh_set & set(unit_files(g))]
    groups = [g for g in groups if not (fresh_set & set(unit_files(g)))]
    others = [o for o in others if o[1] not in fresh_set]
    wait_files = list(dict.fromkeys([p for g in waiting for p in unit_files(g)]
                                    + [p for _, p in fresh]))
    fresh = [(root_of[p], p) for p in wait_files]
    others += [(r, p, f"inside {SENSITIVE_DIR}/ - skipped (use --include-sensitive to organise it "
                      "into DEST/_sensivel/; _quarentena/ is never touched)")
               for r, p in sens_skipped]
    others += [(r, p, "cloud placeholder not downloaded - download it first (reading would "
                      "trigger the download)") for r, p in placeholders]
    others += [(r, p, f"modified less than {a['min_age']:g} min ago (or part of a group that "
                      "is) - still syncing/extracting? re-run later") for r, p in fresh]
    overrides = load_overrides(a["overrides"])
    for g in groups:  # marker on ANY member of the unit marks the whole unit
        g["nsfw"] = any(ml.has_nsfw_marker(x) for x in unit_files(g))
        g["sensitive"] = is_sensitive(g["main"])

    planned = []
    for g in groups:
        m = meta.get(os.path.abspath(g["main"]), {})
        xmps = [s for s in g["sidecars"] if s.lower().endswith(".xmp")]
        xmp = next((s for s in xmps if g["owner"][s] == g["main"]), None) or \
            next((s for s in xmps if g["owner"][s] in g["members"]), None)
        smeta = meta.get(os.path.abspath(xmp), {}) if xmp else {}
        tko = ml.read_takeout_time(g["takeout"]) if g["takeout"] else None
        info = ml.resolve_date(g["main"], m, smeta, tko, tz, a["video_utc"])
        if os.path.abspath(g["main"]) in overrides:
            info.update({"datetime": overrides[os.path.abspath(g["main"])], "subsec": "",
                         "source": "user override", "confidence": "high", "status": "ok"})
        g["date"] = info
        g["burst"] = ml.tag(m, "BurstUUID") or ""
        g["runtime"] = ml.tag(m, "RunTimeValue") or 0
        planned.append(g)

    # ---- names -----------------------------------------------------------------
    buckets = defaultdict(list)
    review = []
    for g in planned:
        d = g["date"]
        date_only_ok = a["date_only"] and d["status"] == "low-confidence" and d["datetime"] \
            and not any(f.startswith(("conflict", "uncorroborated")) for f in d["flags"])
        if (d["status"] == "ok" or date_only_ok) and d["datetime"]:
            sroot = os.path.join(dest, SENSITIVE_DIR) if g["sensitive"] else dest
            if a["layout"] == "year":
                folder = os.path.join(sroot, d["datetime"].strftime("%Y"))
            else:
                rel = os.path.relpath(g["dir"], g["root"])
                parts = [x for x in rel.split(os.sep) if x != "."]
                if g["sensitive"] and SENSITIVE_DIR in parts:  # already segregated in the source
                    parts = parts[parts.index(SENSITIVE_DIR) + 1:]
                folder = os.path.join(sroot, *parts)
            base = d["datetime"].strftime("%Y-%m-%d_%H%M%S")
            buckets[(folder, base.lower())].append(g)
            g["folder"], g["base"] = folder, base
        else:
            g["folder"], g["base"] = os.path.join(
                dest, SENSITIVE_DIR if g["sensitive"] else "", "_revisar"), None
            review.append(g)

    ex_cache = {}
    src_set = frozenset(p.lower() for _, p in files)
    for (folder, base_l), gs in buckets.items():
        if folder not in ex_cache:
            ex_cache[folder] = existing_index(folder, src_set)
        existing = ex_cache[folder].get(base_l)  # None / 0 (bare) / n
        gs.sort(key=order_key)
        invented = any(g["date"].get("wa_invented_time") for g in gs)
        if existing is None and len(gs) == 1 and not invented:  # invented: always _NNNN
            gs[0]["final"] = gs[0]["base"]
            continue
        start = 1 if existing is None else max(existing, 1) + 1
        for i, g in enumerate(gs):
            g["final"] = f"{g['base']}_{start + i:04d}"

    # ---- operations -------------------------------------------------------------
    ops, taken = [], set()

    def occupied(t, src):
        if not os.path.lexists(t):
            return False
        try:  # the file itself (in-place run, maybe only the case changes)
            return not os.path.samefile(t, src)
        except OSError:
            return True

    def target(folder, name, src=""):
        t = os.path.join(folder, name)
        key = t.lower()
        n = 1
        while key in taken or occupied(t, src):
            stem, e = os.path.splitext(name)
            if ml.has_nsfw_marker(name) and e.lower() != ".nsfw" and ".nsfw." in name.lower():
                i = name.lower().index(".nsfw.")
                stem, e = name[:i], name[i:]  # keep the marker intact: x (1).nsfw.jpg
            t = os.path.join(folder, f"{stem} ({n}){e}")
            key = t.lower()
            n += 1
        taken.add(key)
        return t

    for g in planned:
        mk = ml.NSFW_MARKER if g["nsfw"] else ""
        edited = set(g["edited"])

        def prefix(p, g=g, edited=edited):  # each file is named after its OWN role in the unit
            return g["final"] + ("_edit" if p in edited else "")
        for p in g["members"] + g["edited"]:
            e = ext_of(p)
            name = f"{prefix(p)}{mk}.{e}" if g.get("final") else os.path.basename(p)
            ops.append({"group": g["main"], "role": "edited" if p in edited else
                        ("main" if p == g["main"] else "pair"),
                        "src": p, "dst": target(g["folder"], name, p)})
        for s in g["sidecars"]:
            if g.get("final"):
                owner = g["owner"][s]
                b = ml.strip_nsfw_marker(os.path.basename(s))
                stem = os.path.splitext(ml.strip_nsfw_marker(os.path.basename(owner)))[0]
                rest = b[len(stem):] if b.lower().startswith(stem.lower() + ".") \
                    else os.path.splitext(b)[1]  # IMG_O1234.AAE -> .aae
                rest = rest.lower() if rest.count(".") == 1 else \
                    "." + ".".join(x.lower() for x in rest.split(".")[1:])
                name = prefix(owner) + mk + rest
            else:
                name = os.path.basename(s)
            ops.append({"group": g["main"], "role": "sidecar", "src": s,
                        "dst": target(g["folder"], name, s)})
        for p, tj in g["takeouts"].items():  # each json keeps ITS file's extension
            name = f"{prefix(p)}{mk}.{ext_of(p)}.json" if g.get("final") else os.path.basename(tj)
            ops.append({"group": g["main"], "role": "takeout-json", "src": tj,
                        "dst": target(g["folder"], name, tj)})
    ops = [op for op in ops if op["src"] != op["dst"]]
    for op in ops:
        st = os.stat(op["src"])
        op["size"], op["mtime"] = st.st_size, st.st_mtime

    gi = {g["main"]: g for g in planned}
    plan = {"schema": 1, "tool": "media-organize",
            "created": dt.datetime.now().isoformat(timespec="seconds"), "dest": dest,
            "sources": [os.path.abspath(s) for s in a["src"]], "tz": a["tz"],
            "video_utc": a["video_utc"], "operations": ops,
            "groups": [{"main": g["main"], "members": g["members"], "sidecars": g["sidecars"],
                        "edited": g["edited"], "takeout": g["takeout"],
                        "takeouts": g["takeouts"], "final": g.get("final"),
                        "nsfw": g["nsfw"], "sensitive": g["sensitive"],
                        "date": {**g["date"], "datetime": g["date"]["datetime"].isoformat(sep=" ")
                                 if g["date"]["datetime"] else None}} for g in planned],
            "ignored": [{"path": p, "reason": r} for _, p, r in others]}
    with open(os.path.join(out, "plan.json"), "w", encoding="utf-8") as f:
        json.dump(plan, f, indent=1, ensure_ascii=False)
    with open(os.path.join(out, "plan.csv"), "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["src", "dst", "role", "date", "source", "confidence", "status", "flags",
                    "invented_time"])
        for op in ops:
            d = gi[op["group"]]["date"]
            w.writerow([op["src"], op["dst"], op["role"],
                        d["datetime"].isoformat(sep=" ") if d["datetime"] else "", d["source"],
                        d["confidence"], d["status"], " | ".join(d["flags"]),
                        "yes" if d.get("wa_invented_time") else ""])
    with open(os.path.join(out, "review.csv"), "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["path", "status", "best_guess", "best_source", "flags", "candidates",
                    "floor_year", "approved_datetime"])
        for g in review + [g for g in planned if g not in review and
                           [f for f in g["date"]["flags"] if f != ml.WA_INVENTED_FLAG]]:
            d = g["date"]
            cands = "; ".join(f"{c['source']}={c['datetime']}" + (f" [{c['rejected']}]"
                                                                   if c.get("rejected") else "")
                              for c in d["candidates"])
            # the resolver's best guess (WhatsApp day anchor, camera clock for ambiguous Takeout),
            # else the first candidate
            first = next((c for c in d["candidates"]), None)
            guess = d["datetime"] or (first["datetime"] if first else "")
            gsrc = d["source"] if d["datetime"] else (first["source"] if first else "")
            w.writerow([g["main"], d["status"], guess, gsrc, " | ".join(d["flags"]), cands,
                        d["floor_year"] or "", ""])

    takeout_dirs = {g["dir"] for g in planned if g["takeouts"]}
    no_json = [p for g in planned if g["dir"] in takeout_dirs
               for p in g["members"] if p not in g["takeouts"]]
    # ---- summary -------------------------------------------------------------------
    from collections import Counter
    src_c = Counter(g["date"]["source"] or "-" for g in planned)
    st_c = Counter(g["date"]["status"] for g in planned)
    seq = sum(1 for g in planned if g.get("final") and re.search(r"_\d{4}$", g["final"]))
    years = Counter(os.path.basename(g["folder"]) for g in planned)
    lines = [f"files scanned: {len(files)}   groups (photo/video + sidecars): {len(planned)}",
             f"operations: {len(ops)}   ignored: {len(others)}",
             "status: " + ", ".join(f"{k}={v}" for k, v in st_c.most_common()),
             "date source: " + ", ".join(f"{k}={v}" for k, v in src_c.most_common()),
             f"groups with sequence suffix (same second): {seq}",
             "target folders: " + ", ".join(f"{k}={v}" for k, v in sorted(years.items())),
             f"review needed: {len(review)} (see review.csv)",
             f"skipped: {len(placeholders)} cloud placeholder(s), {len(fresh)} still changing"]
    n_wa = sum(1 for g in planned if g["date"].get("wa_invented_time"))
    if n_wa:
        lines.append(f"WhatsApp invented time (flag {ml.WA_INVENTED_FLAG}): {n_wa} group(s) - only "
                     "the day is real, named YYYY-MM-DD_000000_NNNN by WA counter "
                     "(000000 is a placeholder, not a capture time); see plan.csv invented_time")
    n_nsfw = sum(1 for g in planned if g["nsfw"])
    if n_nsfw:
        lines.append(f"units carrying the .nsfw marker (kept in the new names): {n_nsfw}")
    if sens_skipped:
        lines.append(f"skipped: {len(sens_skipped)} file(s) inside {SENSITIVE_DIR}/ "
                     "(use --include-sensitive to organise them into DEST/_sensivel/; "
                     f"{QUARANTINE_DIR}/ is never touched)")
    elif a["include_sensitive"] and any(g["sensitive"] for g in planned):
        lines.append(f"sensitive units organised into DEST/{SENSITIVE_DIR}/: "
                     f"{sum(1 for g in planned if g['sensitive'])}")
    if no_json:
        lines.append(f"WARNING: {len(no_json)} file(s) in Google Takeout folders have no .json - "
                     "extract ALL Takeout zip parts into the same folder before organising "
                     f"(e.g. {os.path.basename(no_json[0])})")
    open(os.path.join(out, "summary.txt"), "w", encoding="utf-8").write("\n".join(lines) + "\n")
    print("\n".join(lines))
    print(f"\nplan written to {out}/ (plan.json, plan.csv, review.csv, summary.txt)")


if __name__ == "__main__":
    main()
