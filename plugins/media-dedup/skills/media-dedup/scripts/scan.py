#!/usr/bin/env python3
"""Find duplicate photos/videos by CONTENT, not by name. READ-ONLY.

Usage:
  python3 -I scan.py ROOT [ROOT ...] --out PLAN_DIR [--reference DIR ...]
                     [--cache FILE] [--workers N] [--min-age MIN] [--exact-only]
                     [--no-thumbs]

Tiers:
  exact    identical bytes (size -> partial hash -> SHA-256)
  same     the same picture/video in another file (re-encoded, resized, HEIC vs
           JPEG, rotated by EXIF): same aspect ratio, pHash distance <= 6 and EVERY
           tile of an 8x8 grid matching in colour at a common size; videos: same
           duration (+-1 %) and matching frames at 10/30/50/70/90 %.
  related  similar but NOT the same (bursts, edits, crops, filters, HDR/normal,
           trimmed videos) - reported only, never moved.

In every exact/same group one keeper is chosen: reference folder > most pixels >
bit depth > not re-encoded by a service > Live Photo > higher bitrate/size >
richer metadata (date, GPS, camera) > older capture date > shorter path.

Outputs in PLAN_DIR: plan.json, report.csv, report.html (+ thumbs/), summary.txt.
Nothing is moved here - apply.py does that after approval.
"""
import concurrent.futures as cf
import csv
import datetime as dt
import hashlib
import html
import json
import os
import re
import sqlite3
import sys
from collections import defaultdict

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import medialib as ml  # noqa: E402
import simlib as sl  # noqa: E402

CACHE_VERSION = 3
SKIP_DIRS = {".git", "@eaDir", ".Trash", ".Trashes", ".Spotlight-V100", ".fseventsd",
             "_duplicados", "_revisar"}
IMAGE_EXT = ml.MEDIA_EXT - ml.VIDEO_EXT


# ------------------------------------------------------------------ args / walk
def parse_args(argv):
    a = {"roots": [], "out": None, "ref": [], "cache": None, "workers": os.cpu_count() or 4,
         "min_age": 10.0, "exact_only": False, "thumbs": True}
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


def walk(roots, min_age):
    now = dt.datetime.now().timestamp()
    files, skipped = [], []
    for root in roots:
        if ".photoslibrary" in root:
            sys.exit(f"refusing to scan inside a Photos library: {root} (export originals first)")
        for d, dirs, fs in os.walk(root):
            dirs[:] = sorted(x for x in dirs if x not in SKIP_DIRS and not x.startswith(".")
                             and not x.endswith(".photoslibrary"))
            for f in sorted(fs):
                if f.startswith("."):
                    continue
                p = os.path.join(d, f)
                try:
                    st = os.stat(p)
                except OSError:
                    continue
                if getattr(st, "st_flags", 0) & 0x40000000 or \
                        (st.st_size > 0 and getattr(st, "st_blocks", 1) == 0):
                    skipped.append((p, "cloud placeholder not downloaded"))
                elif min_age and now - st.st_mtime < min_age * 60:
                    skipped.append((p, f"modified < {min_age:g} min ago (still syncing?)"))
                else:
                    files.append((root, p, st.st_size, st.st_mtime))
    return files, skipped


def ext(p):
    return os.path.splitext(p)[1].lower().lstrip(".")


def build_units(files):
    """A unit = main media + its sidecars (+ Live Photo video with the same stem)."""
    by_dir = defaultdict(list)
    for root, p, size, mtime in files:
        by_dir[os.path.dirname(p)].append((root, p, size, mtime))
    units = []
    for d, items in by_dir.items():
        names = [os.path.basename(p) for _, p, _, _ in items]
        media = [it for it in items if ext(it[1]) in ml.MEDIA_EXT]
        side = {os.path.basename(p): p for _, p, _, _ in items if ext(p) in ml.SIDECAR_EXT}
        by_stem = defaultdict(list)
        for it in media:
            by_stem[ml.nfc(os.path.splitext(os.path.basename(it[1]))[0]).lower()].append(it)
        for stem, its in by_stem.items():
            imgs = [i for i in its if ext(i[1]) in IMAGE_EXT]
            vids = [i for i in its if ext(i[1]) in ml.VIDEO_EXT]
            live = bool(imgs and vids)
            mains = imgs if live else its  # Live Photo: the still represents the pair
            for it in mains:
                root, p, size, mtime = it
                b = os.path.basename(p)
                st = os.path.splitext(b)[0]
                sc = [side[c] for c in (f"{st}.xmp", f"{b}.xmp", f"{st}.XMP", f"{b}.XMP",
                                        f"{st}.aae", f"{st}.AAE") if c in side]
                tj = ml.takeout_json_for(p, names)
                if tj:
                    sc.append(os.path.join(d, tj))
                extra = [v[1] for v in vids] if live and it is mains[0] else []
                units.append({"root": root, "path": p, "size": size, "mtime": mtime,
                              "kind": "video" if ext(p) in ml.VIDEO_EXT else "image",
                              "sidecars": sc, "live": extra})
    return units


# ------------------------------------------------------------------ cache
class Cache:
    def __init__(self, path):
        import threading
        self.lock = threading.Lock()
        self.db = None
        if path:
            os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
            self.db = sqlite3.connect(path, check_same_thread=False)
            self.db.execute("CREATE TABLE IF NOT EXISTS f (path TEXT, size INT, mtime REAL, "
                            "v INT, field TEXT, value TEXT, PRIMARY KEY (path, field))")

    def get(self, u, field):
        if not self.db:
            return None
        with self.lock:
            r = self.db.execute("SELECT value FROM f WHERE path=? AND field=? AND size=? AND mtime=? "
                                "AND v=?", (u["path"], field, u["size"], u["mtime"], CACHE_VERSION)).fetchone()
        return json.loads(r[0]) if r else None

    def put(self, u, field, value):
        if self.db:
            with self.lock:
                self.db.execute("INSERT OR REPLACE INTO f VALUES (?,?,?,?,?,?)",
                                (u["path"], u["size"], u["mtime"], CACHE_VERSION, field, json.dumps(value)))

    def commit(self):
        if self.db:
            with self.lock:
                self.db.commit()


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
    try:
        dur = float(ml.tag(m, "Duration") or 0)
    except (TypeError, ValueError):
        dur = 0.0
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
def features(u, cache):
    c = cache.get(u, "feat")
    if c is not None:
        return c
    if u["kind"] == "image":
        h = sl.image_hashes(u["path"])
        f = {"img": list(h) if h else None}
    else:
        vh = sl.video_hashes(u["path"], u["duration"])
        f = {"vid": [list(x) if x else None for x in vh]}
    cache.put(u, "feat", f)
    return f


def informative(fr):
    return fr is not None and fr[2] > 25.0  # skip black/flat frames


def same_video(a, b):
    """Same duration (+-1 %), most frames present in the other video (any order, like
    vPDQ), then pixel verification of two informative moments with time alignment."""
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
    checked = 0
    for f in (0.3, 0.7, 0.5, 0.1, 0.9):
        if checked == 2:
            break
        c = sl.compare_aligned(a["path"], b["path"], (a["w"], a["h"]), (b["w"], b["h"]),
                               a["duration"] * f, b["duration"] * f)
        if not c:
            return False, "could not decode"
        if c["variance"] < 25:  # black/flat moment proves nothing - try another one
            continue
        if not c["same"]:
            return False, f"frame at {int(f * 100)}% differs (best aligned max tile {c['max_tile']})"
        checked += 1
    return (checked == 2), ("same frames (time-aligned)" if checked == 2 else "only flat frames")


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


# ------------------------------------------------------------------ keeper
def keeper_key(u, refs):
    is_ref = any(u["path"].startswith(r + os.sep) for r in refs)
    rate = (u["size"] * 8 / u["duration"]) if u["kind"] == "video" and u["duration"] else \
        (u["size"] / u["pixels"] if u["pixels"] else 0)
    ts = 0.0
    if u["dto"]:
        try:
            ts = -dt.datetime.fromisoformat(u["dto"]).timestamp()
        except ValueError:
            ts = 0.0
    return (is_ref, u["pixels"], u["bitdepth"], not u["transcoded"], bool(u["live"]), rate,
            u["meta_score"], ts, -len(u["path"]))


KEY_NAMES = ["reference folder", "more pixels", "higher bit depth", "camera original (not re-encoded)",
             "Live Photo pair", "higher bitrate/size", "richer metadata", "older capture date",
             "shorter path"]


def why_keeper(k, other, refs):
    a, b = keeper_key(k, refs), keeper_key(other, refs)
    for name, x, y in zip(KEY_NAMES, a, b):
        if x != y:
            return name
    return "tie (first found)"


# ------------------------------------------------------------------ main
def main():
    a = parse_args(sys.argv[1:])
    out = os.path.abspath(a["out"])
    if any(out == r or out.startswith(r + os.sep) for r in a["roots"]):
        sys.exit("--out must be outside the scanned folders")
    os.makedirs(out, exist_ok=True)
    cache = Cache(a["cache"] or os.path.join(out, "cache.sqlite"))
    files, skipped = walk(a["roots"], a["min_age"])
    units = build_units(files)
    print(f"{len(files)} files, {len(units)} media units; reading metadata ...", file=sys.stderr)
    meta = ml.exiftool_json([u["path"] for u in units])
    for u in units:
        describe(u, meta)
    idx = {u["path"]: i for i, u in enumerate(units)}

    parent = list(range(len(units)))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i
    edges = {}  # (i, j) -> (tier, evidence)

    def link(i, j, tier, ev):
        i, j = min(i, j), max(i, j)
        edges[(i, j)] = (tier, ev)
        parent[find(i)] = find(j)

    # ---- exact
    by_size = defaultdict(list)
    for i, u in enumerate(units):
        by_size[u["size"]].append(i)
    for size, ids in by_size.items():
        if len(ids) < 2 or size == 0:
            continue
        part = defaultdict(list)
        for i in ids:
            part[cache.get(units[i], "p") or sha256(units[i]["path"], True)].append(i)
        for ph, sub in part.items():
            for i in sub:
                cache.put(units[i], "p", ph)
            if len(sub) < 2:
                continue
            full = defaultdict(list)
            for i in sub:
                hh = cache.get(units[i], "s") or sha256(units[i]["path"])
                cache.put(units[i], "s", hh)
                units[i]["sha256"] = hh
                full[hh].append(i)
            for hh, g in full.items():
                for i in g[1:]:
                    link(g[0], i, "exact", f"identical bytes sha256 {hh[:12]}")
    cache.commit()

    related = []
    if not a["exact_only"]:
        # ---- perceptual features (parallel)
        print(f"computing perceptual hashes with {a['workers']} workers ...", file=sys.stderr)
        with cf.ThreadPoolExecutor(a["workers"]) as ex:
            for u, f in zip(units, ex.map(lambda u: features(u, cache), units)):
                u["feat"] = f
        cache.commit()
        # ---- images: aspect buckets + multi-index on 8 bytes of the pHash
        imgs = [i for i, u in enumerate(units) if u["kind"] == "image" and u["feat"].get("img")]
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
            if find(i) == find(j) and (min(i, j), max(i, j)) in edges:
                continue
            A, B = units[i], units[j]
            d = sl.ham(A["feat"]["img"][0], B["feat"]["img"][0])
            if d > 12:
                continue
            if not A["pixels"] or not B["pixels"] or abs(aspect(A) - aspect(B)) > 0.02 * max(aspect(A), aspect(B)):
                if d <= 8:
                    related.append((i, j, f"similar picture, different framing/aspect (pHash {d})"))
                continue
            if burst_guard(A, B):
                related.append((i, j, f"separate shots (capture times {A['dto']}.{A['subsec']} vs "
                                      f"{B['dto']}.{B['subsec']}) - burst or retake"))
                continue
            if d <= sl.SAME_PHASH:
                c = sl.compare_frames(A["path"], B["path"], (A["w"], A["h"]), (B["w"], B["h"]))
                if c and c["same"]:
                    link(i, j, "same", f"pHash {d}, tiles max {c['max_tile']} mean {c['mean']} @ {c['size']}")
                    continue
                if c:
                    related.append((i, j, f"looks alike but {c['bad_tiles']} tile(s) differ "
                                          f"(max {c['max_tile']}) - edited/filtered/HDR version?"))
                    continue
            related.append((i, j, f"similar picture (pHash {d})"))
        # ---- videos: aspect + duration buckets
        vids = [i for i, u in enumerate(units) if u["kind"] == "video" and u["feat"].get("vid")]
        vb = defaultdict(list)
        for i in vids:
            vb[round(aspect(units[i]), 1)].append(i)
        for ids in vb.values():
            ids.sort(key=lambda i: units[i]["duration"])
            for x in range(len(ids)):
                for y in range(x + 1, len(ids)):
                    A, B = units[ids[x]], units[ids[y]]
                    if B["duration"] - A["duration"] > max(0.3, 0.01 * B["duration"]):
                        if related_video(A, B):
                            related.append((ids[x], ids[y], "same scenes, different length "
                                                            "(trimmed/edited copy?)"))
                        if B["duration"] > A["duration"] * 3 + 5:
                            break
                        continue
                    if find(ids[x]) == find(ids[y]):
                        continue
                    ok, why = same_video(A, B)
                    if ok:
                        link(ids[x], ids[y], "same", f"video: duration {A['duration']:.2f}/{B['duration']:.2f}s, {why}")
                    elif why.startswith("frame") or why.startswith("frames"):
                        if related_video(A, B):
                            related.append((ids[x], ids[y], f"video looks alike but {why}"))

    # ---- groups
    groups = defaultdict(list)
    for i in range(len(units)):
        groups[find(i)].append(i)
    out_groups = []
    for gid, ids in groups.items():
        if len(ids) < 2:
            continue
        ids.sort(key=lambda i: keeper_key(units[i], a["ref"]), reverse=True)
        keep = units[ids[0]]
        tiers = {edges[(min(x, y), max(x, y))][0] for x in ids for y in ids
                 if (min(x, y), max(x, y)) in edges}
        members = []
        for i in ids:
            u = units[i]
            is_ref = any(u["path"].startswith(r + os.sep) for r in a["ref"])
            ev = [edges[k][1] for k in edges if i in k and (k[0] in ids and k[1] in ids)]
            members.append({"path": u["path"], "keep": i == ids[0] or is_ref, "reference": is_ref,
                            "why": "keeper" if i == ids[0] else ("reference folder - never moved" if is_ref
                                                                  else f"keeper wins: {why_keeper(keep, u, a['ref'])}"),
                            "evidence": ev[:2], "w": u["w"], "h": u["h"], "size": u["size"],
                            "duration": u["duration"], "codec": u["codec"], "dto": u["dto"],
                            "gps": u["gps"], "transcoded": u["transcoded"], "make": u["make"],
                            "sidecars": u["sidecars"], "live": u["live"], "root": u["root"]})
        merge = []
        for mbr in members[1:]:
            if not mbr["keep"]:
                if mbr["gps"] and not keep["gps"]:
                    merge.append(f"GPS from {mbr['path']}")
                if mbr["dto"] and not keep["dto"]:
                    merge.append(f"capture date from {mbr['path']}")
        out_groups.append({"tier": "exact" if tiers == {"exact"} else "same", "members": members,
                           "metadata_hints": merge})
    out_groups.sort(key=lambda g: g["members"][0]["path"])

    rel = []
    seen = set()
    for i, j, why in related:
        k = (min(i, j), max(i, j))
        if k in seen or find(i) == find(j):
            continue
        seen.add(k)
        rel.append({"a": units[i]["path"], "b": units[j]["path"], "why": why})

    plan = {"created": dt.datetime.now().isoformat(timespec="seconds"), "roots": a["roots"],
            "reference": a["ref"], "groups": out_groups, "related": rel,
            "skipped": [{"path": p, "reason": r} for p, r in skipped],
            "files": {u["path"]: [u["size"], u["mtime"]] for u in units}}
    json.dump(plan, open(os.path.join(out, "plan.json"), "w", encoding="utf-8"), indent=1,
              ensure_ascii=False)
    with open(os.path.join(out, "report.csv"), "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["group", "tier", "action", "path", "resolution", "size_bytes", "duration",
                    "codec", "capture_date", "gps", "reason", "evidence"])
        for n, g in enumerate(out_groups, 1):
            for mbr in g["members"]:
                w.writerow([n, g["tier"], "KEEP" if mbr["keep"] else "quarantine", mbr["path"],
                            f"{mbr['w']}x{mbr['h']}", mbr["size"], mbr["duration"] or "", mbr["codec"],
                            mbr["dto"], mbr["gps"], mbr["why"], " | ".join(mbr["evidence"])])
        for r in rel:
            w.writerow(["", "related", "review", r["a"], "", "", "", "", "", "", r["why"], r["b"]])
    if a["thumbs"]:
        write_html(out, out_groups, rel)
    n_q = sum(1 for g in out_groups for m in g["members"] if not m["keep"])
    freed = sum(m["size"] for g in out_groups for m in g["members"] if not m["keep"])
    lines = [f"scanned: {len(files)} files, {len(units)} media units ({sum(u['kind'] == 'image' for u in units)} "
             f"images, {sum(u['kind'] == 'video' for u in units)} videos)",
             f"duplicate groups: {len(out_groups)} (exact {sum(g['tier'] == 'exact' for g in out_groups)}, "
             f"same content {sum(g['tier'] == 'same' for g in out_groups)})",
             f"to quarantine after approval: {n_q} files, {freed / 1e6:.1f} MB",
             f"related (review only, never moved): {len(rel)} pair(s)",
             f"metadata hints (keeper lacks date/GPS a duplicate has): "
             f"{sum(1 for g in out_groups if g['metadata_hints'])}",
             f"skipped: {len(skipped)} (cloud placeholders / still syncing)"]
    open(os.path.join(out, "summary.txt"), "w").write("\n".join(lines) + "\n")
    print("\n".join(lines))
    print(f"\nplan: {out}/plan.json  report: {out}/report.html, report.csv")


def write_html(out, groups, rel):
    tdir = os.path.join(out, "thumbs")
    os.makedirs(tdir, exist_ok=True)

    def thumb(path):
        name = hashlib.sha1(path.encode()).hexdigest()[:16] + ".jpg"
        t = os.path.join(tdir, name)
        if not os.path.exists(t):
            import subprocess
            is_vid = ext(path) in ml.VIDEO_EXT
            subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y"] + (["-ss", "1"] if is_vid else [])
                           + ["-i", path, "-frames:v", "1", "-vf", "scale=240:-2", t], capture_output=True)
            if not os.path.exists(t) and is_vid:
                subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-i", path, "-frames:v", "1",
                                "-vf", "scale=240:-2", t], capture_output=True)
        return "thumbs/" + name
    e = html.escape
    rows = ["<!doctype html><meta charset=utf-8><title>media-dedup report</title><style>"
            "body{font:14px system-ui;margin:16px;background:#fafafa;color:#222}"
            ".g{background:#fff;border:1px solid #ddd;border-radius:8px;padding:12px;margin:12px 0}"
            ".m{display:inline-block;vertical-align:top;width:250px;margin:4px;font-size:12px;word-break:break-all}"
            ".k{outline:3px solid #2a2}.q{outline:3px solid #c33;opacity:.85}img{max-width:240px;display:block}"
            "@media(prefers-color-scheme:dark){body{background:#111;color:#ddd}.g{background:#1b1b1b;border-color:#333}}"
            "</style><h1>media-dedup report</h1>"
            f"<p>{len(groups)} group(s). Green = keep, red = quarantine after approval. "
            f"{len(rel)} related pair(s) at the end (never moved).</p>"]
    for n, g in enumerate(groups, 1):
        rows.append(f"<div class=g><b>#{n} {g['tier']}</b>")
        for m in g["members"]:
            rows.append(f"<div class='m {'k' if m['keep'] else 'q'}'><img src='{thumb(m['path'])}'>"
                        f"<b>{'KEEP' if m['keep'] else 'quarantine'}</b> {m['w']}x{m['h']}, "
                        f"{m['size'] / 1e6:.2f} MB {e(m['codec'])}<br>{e(m['dto'] or 'no date')}"
                        f"{' GPS' if m['gps'] else ''}<br>{e(m['path'])}<br><i>{e(m['why'])}</i></div>")
        if g["metadata_hints"]:
            rows.append("<p>Metadata hint: " + e("; ".join(g["metadata_hints"])) + "</p>")
        rows.append("</div>")
    if rel:
        rows.append("<h2>Related (review only)</h2>")
        for r in rel[:500]:
            rows.append(f"<div class=g><div class=m><img src='{thumb(r['a'])}'>{e(r['a'])}</div>"
                        f"<div class=m><img src='{thumb(r['b'])}'>{e(r['b'])}</div><p>{e(r['why'])}</p></div>")
    open(os.path.join(out, "report.html"), "w", encoding="utf-8").write("\n".join(rows))


if __name__ == "__main__":
    main()
