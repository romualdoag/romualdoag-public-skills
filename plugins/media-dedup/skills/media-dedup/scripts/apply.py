#!/usr/bin/env python3
"""Move the duplicates chosen by scan.py to a quarantine folder. Dry run by default.

Usage:
  apply.py PLAN_DIR/plan.json [--quarantine DIR] [--reference DIR ...] [--journal FILE]
           [--dry-run | --apply]

What moves: the NON-keepers of `exact` / `same` groups, each together with its sidecars (.xmp, .aae,
Takeout .json) and its Live Photo partner. Never moved: keepers, `related` pairs, anything under a
reference folder (the plan's own plus every --reference). Nothing is ever deleted: duplicates go to
  <scanned root>/_duplicados/<path relative to that root>      (default), or
  DIR/<path relative to its scanned root>                        (--quarantine DIR)
and undo.py puts them back.

With --merge-metadata (opt-in): when a quarantined loser has a capture date, GPS, people/face
tags or a description the keeper lacks, that data is merged into the keeper's XMP sidecar
(<keeper>.xmp, created or extended via exiftool - the media file itself is never modified)
and journaled; an edited sidecar is backed up byte-identically and undo.py restores it
(removes a created one). The earliest plausible capture date wins (embedded or sidecar).
Conflicting dates are NEVER merged (listed in the report/date_conflicts and reported), and
the group still quarantines normally. Reference keepers are never touched.

Safety: dry run unless --apply; every selected file (and each group's keeper) must still match the plan
(exists, size, mtime, SHA-256) - a group that fails is REFUSED WHOLE (nothing of it moves) and listed, other
groups proceed; a file whose physical identity (device+inode/realpath) equals the keeper/reference is refused
as a path alias (never moved against itself); a keeper that vanished or changed refuses its group; never
overwrites (os.link is atomic and fails if the target exists); every move is verified by SHA-256 and a group
that fails is rolled back; refuses *.photoslibrary; re-running is idempotent (files the journal shows as moved
are skipped).
Journal: journal.jsonl + mapping.csv next to the plan (or --journal).
Exit codes: 0 ok, 1 refused (bad plan / forbidden path), 2 usage, 3 some groups refused.
"""
import argparse
import csv
import datetime as dt
import errno
import hashlib
import json
import math
import os
import shutil
import stat
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import medialib as ml  # noqa: E402
import scan as scan_mod  # noqa: E402  (#587 related category/actionable counts)

QUARANTINE = "_duplicados"
TMP = ".media-dedup-tmp"

# ---- opt-in metadata merge (card D07) ---------------------------------------------------
# GPS tags copied from the donor loser into the keeper's XMP sidecar (donor tag ->
# XMP tag). Written with explicit XMP-exif: targets: the plain GPS: group is not writable
# into an XMP file, and EXIF:DateTimeOriginal alone cannot create one (verified against
# exiftool 13.25). Refs (N/S, E/W) are derived from the coordinates by exiftool.
MERGE_GPS_COPY = (
    ("GPSLatitude", "XMP-exif:GPSLatitude"),
    ("GPSLongitude", "XMP-exif:GPSLongitude"),
    ("GPSAltitude", "XMP-exif:GPSAltitude"),
    ("GPSDateStamp", "XMP-exif:GPSDateStamp"),
    ("GPSTimeStamp", "XMP-exif:GPSTimeStamp"),
)
MERGE_DATE_XMP = "XMP-exif:DateTimeOriginal"
# Two donor GPS readings must agree this closely (degrees, ~10 cm) or they conflict.
GPS_TOL = 1e-6
# Tag set for merge reads: the shared default plus GPSAltitude (a merged field).
MERGE_EXTRA = ml.EXIF_TAGS + ["-GPSAltitude"]


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def now():
    return dt.datetime.now().isoformat(timespec="seconds")


def confirmation_token(scope, entries):
    """Short token bound to (path, SHA-256) entries (permanent-delete gate)."""
    lines = [str(scope)]
    for path, digest in sorted(entries, key=lambda x: (x[0], x[1] or "")):
        lines.append("%s %s" % (path, digest or ""))
    return hashlib.sha256("\n".join(lines).encode("utf-8", "surrogateescape")).hexdigest()[:8]


def _regular_file(path):
    """True only for an existing regular file (never a symlink/junction/file alias)."""
    try:
        st = os.lstat(path)
    except OSError:
        return False
    return stat.S_ISREG(st.st_mode)


def _same_bytes(a, b):
    """Byte-by-byte equality of two regular files (extra guard before a delete)."""
    try:
        if os.stat(a).st_size != os.stat(b).st_size:
            return False
        with open(a, "rb") as fa, open(b, "rb") as fb:
            while True:
                ca = fa.read(1 << 20)
                cb = fb.read(1 << 20)
                if ca != cb:
                    return False
                if not ca:
                    return True
    except OSError:
        return False


def _journal_write(jf, rec):
    jf.write(json.dumps(rec, ensure_ascii=False) + "\n")
    jf.flush()
    try:
        os.fsync(jf.fileno())
    except OSError:
        pass


def system_dir_below_roots(path, roots):
    """System-folder component of `path` below a scanned root (#646).

    A plan explicitly rooted inside a system folder (e.g. a mounted snapshot
    path passed as the scan root) is not treated as a library copy inside that
    folder; only descendants of the scanned roots are refused as keepers.
    """
    if not roots:
        return ml.system_dir_hit(path)
    forms = (os.path.abspath(path), os.path.realpath(path))
    for r in roots:
        root_forms = (os.path.abspath(r), os.path.realpath(r))
        for root in root_forms:
            for form in forms:
                try:
                    rel = os.path.relpath(form, root)
                except ValueError:
                    continue
                if rel == os.pardir or rel.startswith(os.pardir + os.sep):
                    continue
                hit = ml.system_dir_in_path(rel)
                if hit:
                    return hit
    return None


def keeper_location(path, roots, refs):
    """(label, kind) of the keeper path relative to scanned roots/reference folders."""
    for r in refs:
        if is_under(path, r):
            return ("reference folder %s" % r, "reference")
    for r in roots:
        if is_under(path, r):
            return ("scanned root %s" % r, "root")
    return ("outside scanned roots/reference folders", "outside")


def _sidecars_equivalent(plan, loser_sidecars, keeper_sidecars):
    """True when every loser sidecar is byte-identical to a keeper sidecar of the same type."""
    manifest = plan["manifest"]
    kmap = {}
    for p in keeper_sidecars:
        kmap.setdefault(os.path.splitext(p)[1].lower(), set()).add(
            manifest.get(p, {}).get("sha256"))
    for p in loser_sidecars:
        ext = os.path.splitext(p)[1].lower()
        digest = manifest.get(p, {}).get("sha256")
        if digest is None or digest not in kmap.get(ext, set()):
            return False, p
    return True, None


def _live_equivalent(plan, loser_live, keeper_live):
    """Live Photo pair deletable only when the keeper has the matching exact pair."""
    if not loser_live:
        return True, None
    manifest = plan["manifest"]
    if len(loser_live) != len(keeper_live):
        return False, loser_live[0]
    lmap = sorted((os.path.splitext(p)[1].lower(), manifest.get(p, {}).get("sha256"))
                  for p in loser_live)
    kmap = sorted((os.path.splitext(p)[1].lower(), manifest.get(p, {}).get("sha256"))
                  for p in keeper_live)
    if lmap != kmap or any(d is None for _, d in lmap):
        return False, loser_live[0]
    return True, None


def exact_delete_units(plan, refs):
    """Build exact-tier delete candidates.

    Returns (units, fallback, problems):
      units: [{group, loser, keeper, files, keeper_files, keeper_path, keeper_sha,
               keeper_location, root, location_label}]
      fallback: [(gi, reason)] exact groups to quarantine instead of delete
      problems: structural/missing-keeper/alias refusals (refuse the whole batch)
    """
    units, fallback, problems = [], [], []
    manifest = plan["manifest"]
    roots = plan["roots"]
    alias_paths = {a.get("path") for a in (plan.get("aliases") or []) if isinstance(a, dict)}
    for gi, g in enumerate(plan["groups"]):
        if g.get("tier") != "exact":
            continue
        keepers = [m for m in g["members"] if m.get("keeper")]
        losers = [m for m in g["members"]
                  if not m.get("keep") and not m.get("keeper") and not m.get("reference")]
        if not losers:
            continue
        if len(keepers) != 1:
            problems.append("group of %s has no single keeper in the plan" % g.get("keeper"))
            continue
        km = keepers[0]
        keeper = km["path"]
        hit = system_dir_below_roots(keeper, roots)
        if hit:
            problems.append("keeper is inside a system/recycle/snapshot folder (%s): %s"
                            % (hit, keeper))
            continue
        loc_label, loc_kind = keeper_location(keeper, roots, refs)
        if loc_kind == "outside":
            fallback.append((gi, "keeper is outside scanned roots/reference folders: %s"
                             % keeper))
            continue
        fallback_why = None
        for lm in losers:
            ok, bad = _sidecars_equivalent(plan, lm.get("sidecars") or [],
                                           km.get("sidecars") or [])
            if not ok:
                fallback_why = ("loser sidecar carries metadata the keeper lacks: %s" % bad)
                break
            ok, bad = _live_equivalent(plan, lm.get("live") or [], km.get("live") or [])
            if not ok:
                fallback_why = ("Live Photo pair is not an exact copy of the keeper pair: %s"
                                % bad)
                break
        if fallback_why:
            fallback.append((gi, fallback_why))
            continue
        for lm in losers:
            lfiles = [("media", lm["path"])] + \
                [("sidecar", p) for p in (lm.get("sidecars") or [])] + \
                [("live", p) for p in (lm.get("live") or [])]
            kfiles = [("media", km["path"])] + \
                [("sidecar", p) for p in (km.get("sidecars") or [])] + \
                [("live", p) for p in (km.get("live") or [])]
            if lm["path"] in alias_paths:
                problems.append("file to delete is a reported alias: %s" % lm["path"])
            units.append({"group": g, "loser": lm, "keeper": km, "files": lfiles,
                          "keeper_files": kfiles, "keeper_path": keeper,
                          "keeper_sha": manifest.get(keeper, {}).get("sha256"),
                          "keeper_location": loc_label, "root": lm["root"]})
    return units, fallback, problems


def preflight_exact_deletes(units, plan, refs):
    """Verify every exact group (loser and keeper) before ANY deletion; [] when safe."""
    manifest = plan["manifest"]
    problems = []
    seen = set()
    for u in units:
        lm, km = u["loser"], u["keeper"]
        loser, keeper = lm["path"], km["path"]
        # protect reference folders (keeper may live there; a loser never may)
        for role, p in u["files"]:
            if any(is_under(p, r) for r in refs):
                problems.append("file to delete is inside a reference folder: %s" % p)
            if p in seen:
                problems.append("two deletions map to the same path: %s" % p)
            seen.add(p)
            if ml.photos_library_hit(p):
                problems.append("refusing a Photos library path: %s" % p)
            if not _regular_file(p):
                problems.append("not a regular file (missing/symlink/junction): %s" % p)
                continue
            if os.stat(p).st_nlink > 1:
                problems.append("file is a hard-link alias (deleting it frees nothing): %s" % p)
        for role, p in u["keeper_files"]:
            if ml.photos_library_hit(p):
                problems.append("refusing a Photos library path: %s" % p)
        hit = system_dir_below_roots(keeper, plan.get("roots") or [])
        if hit:
            problems.append("keeper is inside a system/recycle/snapshot folder (%s): %s"
                            % (hit, keeper))
        # keeper must exist as a regular file and still match the plan
        if not _regular_file(keeper):
            problems.append("keeper is missing or not a regular file: %s" % keeper)
            continue
        for role, p in u["files"] + u["keeper_files"]:
            why = check_file(p, manifest)
            if why:
                problems.append(why)
        if manifest.get(loser, {}).get("sha256") != manifest.get(keeper, {}).get("sha256"):
            problems.append("group is not byte-identical (SHA-256 differs): %s" % loser)
        try:
            lkeys = ml.physical_file_keys(loser)
            kkeys = ml.physical_file_keys(keeper)
        except OSError:
            lkeys, kkeys = set(), set()
        if lkeys & kkeys:
            problems.append("file to delete is the same physical file as its keeper (alias): %s"
                            % loser)
        if not _same_bytes(loser, keeper):
            problems.append("file and keeper bytes differ: %s" % loser)
    return problems


def delete_token_for_units(units, plan):
    entries = []
    for u in units:
        for _role, p in u["files"] + u["keeper_files"]:
            entries.append((p, plan["manifest"].get(p, {}).get("sha256")))
    return confirmation_token("exact-delete", entries)


def is_under(path, folder):
    # PATH-P11: realpath + NFC + casefold via the shared helper (a reference
    # folder spelled with different case/NFD bytes, or reached through a
    # symlink, still protects its files).
    return ml.path_inside(path, folder)


def read_journal(path):
    if not os.path.exists(path):
        return []
    with open(path, encoding="utf-8") as fh:
        return [json.loads(line) for line in fh if line.strip()]


def live_records(recs):
    """apply records not yet undone/released, keyed by destination (newest wins)."""
    state = {}
    for r in recs:
        if r.get("action") == "apply":
            state[r["dst"]] = r
        elif r.get("action") == "undo":
            state.pop(r["dst"], None)
        elif r.get("action") == "release" and r.get("status") == "released":
            state.pop(r["dst"], None)
    return state


def merged_live(recs):
    """Live xmp-merge records keyed by keeper (an "undo" with a "merge" key clears one)."""
    state = {}
    for r in recs:
        if r.get("action") == "xmp-merge" and r.get("keeper"):
            state[r["keeper"]] = r
        elif r.get("action") == "undo" and r.get("merge"):
            state.pop(r["merge"], None)
    return state


def is_video(path):
    return os.path.splitext(path)[1].lower().lstrip(".") in ml.VIDEO_EXT


def _member_sidecar_info(member):
    """Parsed sidecar curation of one plan member: people, descriptions, GPS."""
    people, descriptions = set(), set()
    gps = None
    for sc in member.get("sidecars") or []:
        try:
            kind, content = scan_mod._sidecar_content(sc)
        except Exception:  # noqa: BLE001 - a bad sidecar must never abort the merge
            continue
        if content is None:
            continue
        if kind == "json":
            people |= set(content.get("people") or ())
            if content.get("description"):
                descriptions.add(content["description"])
            if content.get("gps") is not None and gps is None:
                gps = tuple(content["gps"])
        else:
            people |= set(content.get("regions") or ())
            descriptions |= set(content.get("description") or ())
    return people, descriptions, gps


def _member_sidecar_gps(member):
    return _member_sidecar_info(member)[2]


def donor_coords(meta):
    """(lat, lon) floats from a -n exiftool row, or None when unusable."""
    try:
        lat = float(ml.tag(meta, "GPSLatitude"))
        lon = float(ml.tag(meta, "GPSLongitude"))
    except (TypeError, ValueError):
        return None
    if not (-90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0):
        return None
    return (lat, lon)


def _dm_get(donor_meta, path):
    """Fresh exiftool row for a plan path (keys are absolute; tolerate either)."""
    return donor_meta.get(os.path.abspath(path), donor_meta.get(path, {}))


def _gps_agree(coords):
    """All (lat, lon) readings within GPS_TOL degrees of the first (Euclidean).

    Grid bucketing (round(c/TOL)) splits readings 1e-10 degrees apart across a
    .5 boundary and groups readings ~1e-6 apart in one bucket; a distance check
    is the actual agreement test.
    """
    if len(coords) < 2:
        return True
    la0, lo0 = coords[0]
    return all(math.hypot(la - la0, lo - lo0) <= GPS_TOL for la, lo in coords[1:])


def plan_merge(g, donor_meta):
    """Decide the metadata merge for one group.

    Returns (ops, notes). ops is {"date": (donor, "YYYY-MM-DD HH:MM:SS"), "gps": donor,
    "people": {"donors": [...], "names": [...]}, "description": (donor, text)}
    (keys present only when that field merges); notes are (kind, text) with kind
    "conflict" (data exists on both sides and disagrees: never merged) or "skip"
    (nothing to merge, or merging it would be unsafe). Decisions come from the
    plan's own fields plus parsed sidecar content; donor_meta is the fresh
    exiftool read used for embedded GPS agreement.
    """
    keepers = [m for m in g["members"] if m.get("keeper")]
    keeper = keepers[0] if len(keepers) == 1 else None
    if keeper is None:
        return {}, []
    losers = [m for m in g["members"] if not m.get("keep") and not m.get("reference")]
    ops, notes = {}, []
    if keeper.get("reference"):
        return {}, [("skip", "keeper is in a reference folder (never touched)")]

    def _dates(m):
        out = []
        for key in ("dto", "sidecar_dto"):
            v = m.get(key)
            if v and v not in out:
                out.append(v)
        return out

    # ---- capture date: earliest plausible value, embedded or sidecar ----------
    # The plan dto is local wall-clock time for stills (EXIF DateTimeOriginal); a
    # video donor dto may be a UTC timestamp, which must never be written as
    # sidecar "local" time, so video donors only contribute GPS.
    # For the merge decision only the EMBEDDED keeper date counts here; an
    # existing keeper XMP date is caught (and kept) by the sidecar guard below.
    keeper_dates = {keeper.get("dto")} - {"", None}
    if not keeper_dates:
        candidates = []
        for m in losers:
            if is_video(m["path"]):
                continue
            for d in _dates(m):
                candidates.append((m["path"], d))
        video_dated = [m for m in losers if is_video(m["path"]) and _dates(m)]
        if candidates and not any(not is_video(p) for p, _ in candidates):
            notes.append(("skip", "capture date only on video donors (UTC-ambiguous, not merged)"))
        elif len({d for _, d in candidates}) > 1:
            notes.append(("conflict", "losers disagree on capture date (%s, not merged)"
                           % ", ".join(sorted("%s from %s" % (d, os.path.basename(p))
                                              for p, d in candidates))))
        elif candidates:
            # earliest plausible date among the losers (including sidecar dates)
            def _dt(v):
                try:
                    return dt.datetime.fromisoformat(v)
                except ValueError:
                    return dt.datetime.max
            p, d = min(candidates, key=lambda pd: (_dt(pd[1]), pd[0]))
            ops["date"] = (p, d)
        elif video_dated:
            notes.append(("skip", "capture date only on video donors (UTC-ambiguous, not merged)"))
    else:
        for m in losers:
            extra = [d for d in _dates(m) if d not in keeper_dates]
            if extra:
                notes.append(("conflict", "keeper has capture date %s but %s has %s (not merged)"
                               % (", ".join(sorted(keeper_dates)), os.path.basename(m["path"]),
                                  ", ".join(sorted(extra)))))
                break

    # ---- GPS: union when the keeper lacks it; disagreements reported --------
    keeper_has_gps = bool(keeper.get("gps") or keeper.get("sidecar_geo")
                          or _member_sidecar_gps(keeper))
    if not keeper_has_gps:
        gps_candidates = []  # (path, coords, embedded?)
        for m in losers:
            coords = None
            embedded = False
            if m.get("gps"):
                coords = donor_coords(_dm_get(donor_meta, m["path"]))
                embedded = coords is not None
            if coords is None:
                side = _member_sidecar_gps(m)
                if side is not None:
                    coords = tuple(side)
            if coords is not None:
                gps_candidates.append((m["path"], coords, embedded))
        coords = [c for _, c, _ in gps_candidates]
        if gps_candidates and not _gps_agree(coords):
            notes.append(("conflict", "losers disagree on GPS (%s, not merged)"
                           % ", ".join(os.path.basename(p) for p, _, _ in gps_candidates)))
        elif gps_candidates:
            path, coords0, embedded = gps_candidates[0]
            if embedded:
                ops["gps"] = path
            else:
                ops["gps"] = {"from": path, "coords": [coords0[0], coords0[1]]}
        elif any(m.get("gps") for m in losers):
            notes.append(("skip", "loser GPS is unreadable (not merged)"))
    else:
        kcoords = None
        if keeper.get("gps"):
            kcoords = donor_coords(_dm_get(donor_meta, keeper["path"]))
        if kcoords is None:
            kcoords = _member_sidecar_gps(keeper)
        if kcoords is not None:
            for m in losers:
                c = donor_coords(_dm_get(donor_meta, m["path"])) if m.get("gps") else None
                if c is None:
                    c = _member_sidecar_gps(m)
                if c is None:
                    continue
                if math.hypot(c[0] - kcoords[0], c[1] - kcoords[1]) > GPS_TOL:
                    notes.append(("conflict", "keeper has GPS but %s has a different GPS (not merged)"
                                   % os.path.basename(m["path"])))
                    break

    # ---- people/face tags: union of every loser's parsed sidecar people -----
    keeper_people = set(_member_sidecar_info(keeper)[0])
    all_people = set(keeper_people)
    people_donors = []
    for m in losers:
        got = set(_member_sidecar_info(m)[0])
        if got - keeper_people and m["path"] not in people_donors:
            people_donors.append(m["path"])
        all_people |= got
    if all_people - keeper_people:
        ops["people"] = {"donors": people_donors, "names": sorted(all_people)}

    # ---- description: copy one missing description; disagreements reported ---
    keeper_desc = set(_member_sidecar_info(keeper)[1])
    if not keeper_desc:
        found = []
        for m in losers:
            for d in sorted(_member_sidecar_info(m)[1]):
                if (m["path"], d) not in found:
                    found.append((m["path"], d))
        distinct = sorted({d for _, d in found})
        if len(distinct) == 1:
            ops["description"] = (found[0][0], distinct[0])
        elif len(distinct) > 1:
            notes.append(("conflict", "losers disagree on description (%s, not merged)"
                           % ", ".join("%s from %s" % (os.path.basename(p), d[:40])
                                       for p, d in found)))
    else:
        for m in losers:
            extra = set(_member_sidecar_info(m)[1]) - keeper_desc
            if extra:
                notes.append(("conflict", "keeper has description but %s has a different description (not merged)"
                               % os.path.basename(m["path"])))
                break
    return ops, notes

def keeper_xmp(keeper):
    return keeper + ".xmp"


def prior_tags(xmp):
    """Current values of the tags a merge may overwrite (None = tag absent)."""
    if not os.path.exists(xmp):
        return None
    meta = ml.exiftool_json([xmp], extra=MERGE_EXTRA).get(os.path.abspath(xmp), {})
    out = {}
    for dtag, xtag in MERGE_GPS_COPY:
        out[xtag] = ml.tag(meta, dtag)
    out[MERGE_DATE_XMP] = ml.tag(meta, "DateTimeOriginal")
    json.dumps(out)  # must stay journal-serialisable
    return out


def _xmp_has_gps(prior):
    return (prior is not None
            and prior.get("XMP-exif:GPSLatitude") is not None
            and prior.get("XMP-exif:GPSLongitude") is not None)


def _xmp_has_date(prior):
    return prior is not None and prior.get(MERGE_DATE_XMP) is not None


def _sidecar_guard(xmp, ops):
    """Which merge fields survive the keeper's existing sidecar.

    A pre-existing <keeper>.xmp is never silently overwritten: a capture date
    or GPS it already carries is kept and reported as a skip. An evicted
    <keeper>.xmp (cloud placeholder) merges nothing: reading it would trigger
    the download (P1). Returns (use_gps, use_date, notes).
    """
    use_gps, use_date = "gps" in ops, "date" in ops
    if not use_gps and not use_date:
        return False, False, []
    if _refuse_placeholder(xmp) is not None:
        return False, False, [(
            "skip", "keeper sidecar is a cloud placeholder (not downloaded, not merged)")]
    prior = prior_tags(xmp)
    if prior is None:
        return use_gps, use_date, []
    notes = []
    if use_gps and _xmp_has_gps(prior):
        notes.append(("skip", "keeper sidecar already has GPS (not overwritten)"))
        use_gps = False
    if use_date and _xmp_has_date(prior):
        notes.append(("skip", "keeper sidecar already has a capture date (not overwritten)"))
        use_date = False
    return use_gps, use_date, notes


def _guard_all(xmp, ops):
    """Effective merge ops after the keeper sidecar guard (GPS/date/people/description).

    Keeps `_sidecar_guard`'s contract for GPS/date (existing tests) and applies
    the same never-overwrite rule to people and description: only missing
    people names are added; an existing description is kept and reported.
    """
    if not ops:
        return {}, []
    if "people" not in ops and "description" not in ops:
        use_gps, use_date, notes = _sidecar_guard(xmp, ops)
        out = {}
        if use_gps and "gps" in ops:
            out["gps"] = ops["gps"]
        if use_date and "date" in ops:
            out["date"] = ops["date"]
        return out, notes
    if _refuse_placeholder(xmp) is not None:
        return {}, [(
            "skip", "keeper sidecar is a cloud placeholder (not downloaded, not merged)")]
    prior = prior_tags(xmp)
    out = dict(ops)
    notes = []
    if prior is not None:
        if "gps" in out and _xmp_has_gps(prior):
            notes.append(("skip", "keeper sidecar already has GPS (not overwritten)"))
            out.pop("gps")
        if "date" in out and _xmp_has_date(prior):
            notes.append(("skip", "keeper sidecar already has a capture date (not overwritten)"))
            out.pop("date")
    if os.path.exists(xmp):
        kind, content = scan_mod._sidecar_content(xmp)
        if content:
            if "people" in out:
                existing = set(content.get("regions") or ())
                names = [n for n in out["people"]["names"] if n not in existing]
                if names:
                    out["people"] = dict(out["people"], names=names)
                else:
                    out.pop("people")
                    notes.append(("skip", "keeper sidecar already has people/face tags (not overwritten)"))
            if "description" in out and content.get("description"):
                out.pop("description")
                notes.append(("skip", "keeper sidecar already has a description (not overwritten)"))
    return out, notes


def _gps_from(gps_op):
    return gps_op.get("from") if isinstance(gps_op, dict) else gps_op


def _merge_lines(g, ops):
    """Human-readable [(kind, detail)] for an ops dict from plan_merge (for logs)."""
    lines = []
    if "date" in ops:
        donor, dto = ops["date"]
        lines.append(("date", "capture date %s from %s" % (dto, os.path.basename(donor))))
    if "gps" in ops:
        lines.append(("gps", "GPS from %s" % os.path.basename(_gps_from(ops["gps"]))))
    if "people" in ops:
        p = ops["people"]
        donor = ", ".join(os.path.basename(x) for x in p.get("donors") or [])
        lines.append(("people", "people/face tags from %s: %s" % (donor, ", ".join(p.get("names") or []))))
    if "description" in ops:
        donor, _text = ops["description"]
        lines.append(("description", "description from %s" % os.path.basename(donor)))
    return lines


def run_merge(xmp, gps_donor, dto_value, people=None, description=None):
    """Copy the donor's GPS/date/people/description into the keeper's XMP sidecar.

    Never touches the media file. Creates the sidecar when absent, extends it when
    present. Returns the list of XMP tags written. Raises RuntimeError when exiftool
    refuses.
    """
    if not shutil.which("exiftool"):
        raise RuntimeError("exiftool not found - run check_prereqs.sh")
    cmd = ["exiftool", "-overwrite_original", "-q", "-q"]
    written = []
    if gps_donor is not None:
        if isinstance(gps_donor, dict):
            coords = gps_donor.get("coords") or []
            if len(coords) == 2:
                cmd += ["-XMP-exif:GPSLatitude=%.6f" % float(coords[0]),
                        "-XMP-exif:GPSLongitude=%.6f" % float(coords[1])]
                written += ["XMP-exif:GPSLatitude", "XMP-exif:GPSLongitude"]
        else:
            gps_donor = os.path.abspath(gps_donor)
            meta = ml.exiftool_json([gps_donor], extra=MERGE_EXTRA).get(gps_donor, {})
            cmd += ["-tagsFromFile", gps_donor]
            for dtag, xtag in MERGE_GPS_COPY:
                if ml.tag(meta, dtag) not in (None, ""):
                    cmd.append("-%s<%s" % (xtag, dtag))
                    written.append(xtag)
    if dto_value is not None:
        # Plan dto "YYYY-MM-DD HH:MM:SS" -> EXIF "YYYY:MM:DD HH:MM:SS"; exiftool
        # normalises it to ISO on write, which parse_dt (and media-organize) reads back.
        cmd.append("-%s=%s" % (MERGE_DATE_XMP, dto_value.replace("-", ":", 2)))
        written.append(MERGE_DATE_XMP)
    for name in people or []:
        cmd.append("-XMP-iptcExt:PersonInImage=%s" % name)
        written.append("XMP-iptcExt:PersonInImage")
    if description:
        cmd.append("-XMP-dc:Description=%s" % description)
        written.append("XMP-dc:Description")
    xmp = os.path.abspath(xmp)
    ml.refuse_if_photos_library(xmp, what="merge destination")
    cmd.append(xmp)
    # error text may echo the file name: never let the locale kill the merge.
    p = subprocess.run(cmd, capture_output=True, text=True, errors="replace")
    if p.returncode != 0 or not os.path.exists(xmp):
        raise RuntimeError("exiftool merge failed for %s: %s" % (xmp, (p.stderr or p.stdout).strip()[-300:]))
    return written

def _apply_merge(g, ops, done, jf, moved=None):
    """Execute a planned merge after the group's moves; journal the xmp-merge record.

    `moved` maps original paths to quarantine destinations from earlier runs, so a
    donor quarantined by a previous partial run still resolves. Returns
    (merged, notes): merged is the journaled {field: {...}} (None when the sidecar
    already covered everything and nothing was written); notes report sidecar
    skips. An existing sidecar is backed up byte-identically before editing
    (journaled `backup`), and a failed merge restores the sidecar (removes it
    when the merge created it) before re-raising, so a rolled-back group leaves
    no sidecar trace.
    """
    keeper = g["keeper"]
    xmp = keeper_xmp(keeper)
    if _refuse_placeholder(xmp) is not None:
        # an evicted <keeper>.xmp: prior_tags/sha256/run_merge would all read
        # (and run_merge would write) the placeholder, triggering the cloud
        # download (P1). The merge is best-effort metadata: skip it with a
        # note, never touch the file.
        return None, [(
            "skip", "keeper sidecar is a cloud placeholder (not downloaded, not merged)")]
    prior = prior_tags(xmp)
    prior_sha = sha256(xmp) if os.path.exists(xmp) else None
    prior_stat = os.stat(xmp) if os.path.exists(xmp) else None
    eff, notes = _guard_all(xmp, ops)
    if not eff:
        return None, notes
    combined = dict(moved or {})
    combined.update({src: dst for _, _, src, dst, _ in done})

    def resolve(src):
        if src in combined:
            return combined[src]
        raise RuntimeError("donor no longer tracked: %s" % src)

    gps_donor = None
    if "gps" in eff:
        gps_donor = eff["gps"]
        if isinstance(gps_donor, str):
            gps_donor = resolve(gps_donor)
    dto_value = None
    if "date" in eff:
        donor_src, dto_value = eff["date"]
        resolve(donor_src)
    people_names = list(eff["people"]["names"]) if "people" in eff else []
    description = eff["description"][1] if "description" in eff else None
    if os.path.exists(xmp):
        with open(xmp, "rb") as fh:
            xmp_backup = fh.read()
    else:
        xmp_backup = None
    backup_path = None
    jname = getattr(jf, "name", None)
    if prior_sha is not None and isinstance(jname, str):
        backup_dir = os.path.join(os.path.dirname(os.path.abspath(jname)), "merge-backups")
        try:
            os.makedirs(backup_dir, exist_ok=True)
            backup_path = os.path.join(backup_dir, "%s__%s" % (prior_sha[:16], os.path.basename(xmp)))
            shutil.copy2(xmp, backup_path)
        except OSError:
            backup_path = None
    try:
        extra = {}
        if people_names:
            extra["people"] = people_names
        if description is not None:
            extra["description"] = description
        written = run_merge(xmp, gps_donor, dto_value, **extra)
        if not written:
            if xmp_backup is None and os.path.exists(xmp):
                os.unlink(xmp)
            if backup_path and os.path.exists(backup_path):
                os.unlink(backup_path)
            return None, notes + [("skip", "donor tags unreadable at merge time (not merged)")]
        prior_record = {t: prior[t] for t in written if prior is not None and t in prior}
        if prior is None:
            prior_record = None
        merged = {}
        if "gps" in eff:
            merged["gps"] = {"from": _gps_from(eff["gps"])}
        if "date" in eff:
            merged["date"] = {"from": eff["date"][0], "value": eff["date"][1]}
        if "people" in eff:
            merged["people"] = {"from": [d for d in eff["people"].get("donors") or []],
                                "names": people_names}
        if "description" in eff:
            merged["description"] = {"from": eff["description"][0], "value": description}
        rec = {"action": "xmp-merge", "unit": "merge:" + keeper, "keeper": keeper,
               "xmp": xmp, "prior_sha": prior_sha, "prior_tags": prior_record,
               "merged": merged, "sha_after": sha256(xmp), "time": now()}
        if backup_path:
            rec["backup"] = backup_path
        if prior_stat is not None:
            rec["prior_mtime_ns"] = prior_stat.st_mtime_ns
            rec["prior_atime_ns"] = prior_stat.st_atime_ns
        jf.write(json.dumps(rec, ensure_ascii=False) + "\n")
        jf.flush()
    except Exception:
        try:
            if xmp_backup is None:
                if os.path.exists(xmp):
                    os.unlink(xmp)
            else:
                with open(xmp, "wb") as fh:
                    fh.write(xmp_backup)
                if prior_stat is not None:
                    os.utime(xmp, ns=(prior_stat.st_atime_ns, prior_stat.st_mtime_ns))
            if backup_path and os.path.exists(backup_path):
                os.unlink(backup_path)
        except OSError:
            pass
        raise
    return merged, notes

def write_mapping(journal):
    status = {}
    released = set()
    for r in read_journal(journal):
        if r.get("action") == "apply":
            status[r["dst"]] = ("quarantined", r)
        elif r.get("action") == "undo" and r["dst"] in status:
            status[r["dst"]] = ("restored", status[r["dst"]][1])
        elif r.get("action") == "release" and r.get("status") == "released":
            released.add(r["dst"])
    for dst in released:
        if dst in status:
            status[dst] = ("released", status[dst][1])
    with open(os.path.join(os.path.dirname(journal), "mapping.csv"), "w", newline="", encoding="utf-8") as mf:
        w = csv.writer(mf)
        w.writerow(["original_path", "quarantine_path", "sha256", "role", "keeper", "time", "status"])
        for dst, (st, r) in status.items():
            w.writerow([r["src"], dst, r["sha256"], r["role"], r["keeper"], r["time"], st])


# ---- file operations --------------------------------------------------------------------------
def _existing(path):
    """Nearest existing ancestor of path (abspath). Always returns a path."""
    cur = os.path.abspath(path)
    while not os.path.exists(cur):
        parent = os.path.dirname(cur)
        if parent == cur:
            break
        cur = parent
    return cur


def _volume_key(path):
    """Volume identity of path: device number, else the drive anchor."""
    try:
        return ("dev", os.stat(_existing(path)).st_dev)
    except OSError:
        drive, _ = os.path.splitdrive(os.path.abspath(path))
        return ("anchor", (drive or os.sep).lower())


def same_volume(a, b):
    return _volume_key(a) == _volume_key(b)


def same_device(a, d):
    try:
        return os.stat(a).st_dev == os.stat(d).st_dev
    except OSError:
        return False


def free_bytes(path):
    """Free bytes on path's volume. SPACE_PLAN_TEST_FREE fakes it in tests."""
    override = os.environ.get("SPACE_PLAN_TEST_FREE")
    if override is not None:  # tests only: fake a nearly-full disk
        try:
            return int(override)
        except ValueError:
            return 0
    try:
        return shutil.disk_usage(_existing(path)).free
    except OSError:
        return 0


def _link_noclobber(src, dst):
    """Atomically create dst as a second name of src; fails if dst exists. False when the filesystem
    cannot hard-link (caller falls back to a no-overwrite rename/copy). FileExistsError propagates."""
    try:
        os.link(src, dst)
        return True
    except FileExistsError:
        raise
    except OSError as exc:
        # EINVAL covers Windows "not supported" errors 1/50 (no hard links on
        # FAT/exFAT-like filesystems); the winerror check is belt-and-braces.
        if (exc.errno in (errno.EPERM, errno.EXDEV, errno.ENOTSUP, errno.EOPNOTSUPP,
                          errno.EMLINK, errno.EACCES, errno.ENOSYS, errno.EINVAL)
                or getattr(exc, "winerror", None) in (1, 50)):
            return False
        raise


def _rename_noclobber(src, dst):
    """Rename src to dst without ever replacing an existing dst (no extra bytes).

    Delegates to the shared ``medialib.no_replace_rename`` (Linux
    renameat2(RENAME_NOREPLACE), macOS renamex_np(RENAME_EXCL = 0x4), Windows
    os.rename, atomic hard-link fallback when the filesystem rejects the flag).
    Raises FileExistsError when dst already exists.
    """
    ml.no_replace_rename(src, dst)


def _copy_excl(src, dst):
    with open(src, "rb") as fi, open(dst, "xb") as fo:
        shutil.copyfileobj(fi, fo, 1 << 20)
        fo.flush()
        os.fsync(fo.fileno())


def move_file(src, dst, digest):
    """Never overwrites; verifies SHA-256 at the destination before the source is removed.

    Same volume: hard link, else a no-overwrite rename (zero extra bytes, no
    second copy). Cross volume: copy ONE file to a temp on the destination,
    verify, then place it by rename (or hard link) and only then remove the
    source; peak extra space is one file, never the library.
    """
    ml.refuse_if_photos_library(src, what="source")
    ml.refuse_if_photos_library(dst, what="destination")
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    if os.path.lexists(dst):
        raise RuntimeError("target exists: %s" % dst)
    try:
        if same_volume(src, os.path.dirname(dst)):
            if _link_noclobber(src, dst):
                if sha256(dst) != digest:
                    os.unlink(dst)
                    raise RuntimeError("SHA-256 differs after move: %s" % dst)
                os.unlink(src)
                return
            # No hard links (e.g. exFAT): a same-volume rename needs no new bytes.
            _rename_noclobber(src, dst)
            if sha256(dst) != digest:
                try:
                    _rename_noclobber(dst, src)
                except OSError:
                    pass
                raise RuntimeError("SHA-256 differs after move: %s" % dst)
            return
        tmp = dst + TMP
        try:
            _copy_excl(src, tmp)
        except FileExistsError:
            raise RuntimeError("temporary file exists: %s" % tmp)
        try:
            shutil.copystat(src, tmp)
            if sha256(tmp) != digest:
                raise RuntimeError("copy verification failed: %s" % src)
            if _link_noclobber(tmp, dst):
                os.unlink(tmp)
            else:
                # No hard links: rename the VERIFIED temp instead of copying again.
                _rename_noclobber(tmp, dst)
        except FileExistsError:
            raise RuntimeError("target exists: %s" % dst)
        finally:
            if os.path.lexists(tmp):
                os.unlink(tmp)
        os.unlink(src)
    except FileExistsError:
        raise RuntimeError("target exists: %s" % dst)


def prune_empty(folder, stop):
    d, stop = os.path.abspath(folder), os.path.abspath(stop)
    while d.startswith(stop.rstrip(os.sep) + os.sep) and os.path.isdir(d) and not os.listdir(d):
        os.rmdir(d)
        d = os.path.dirname(d)


# ---- apply-time placeholder refusal (P1, issue #228) ------------------------------
# The scan's whole-unit gate holds placeholder members back, but an evicted file
# (placeholder with the same size/mtime) passes the stat checks below: hashing
# it would trigger the cloud download at apply time. Refuse first, hash never.


def _refuse_placeholder(path):
    """Refusal reason when `path` is a cloud placeholder, else None.

    `st` may be fabricated in tests (Windows attributes on any OS); only `st`
    is consulted, the path is never re-statted. Fabricated stats must name the
    path (see the callers): when the stat belongs to another file, refuse
    fail-closed rather than hashing a possible placeholder."""
    try:
        st = os.stat(path)
    except OSError:
        return None
    if ml.is_placeholder(path, st):
        return ("cloud placeholder not downloaded (evicted between scan and "
                "apply - re-run scan.py after hydration): %s" % path)
    return None


# ---- plan analysis ----------------------------------------------------------------------------
def check_file(path, manifest):
    """None if the file still matches the plan, else the reason."""
    m = manifest.get(path)
    if m is None:
        return "not in the plan's manifest (re-run scan.py): %s" % path
    if not os.path.exists(path):
        return "missing since the scan (stale plan): %s" % path
    st = os.stat(path)
    if st.st_size != m["size"] or st.st_mtime_ns != m["mtime_ns"]:
        return "size/mtime changed since the scan (stale plan): %s" % path
    ph = _refuse_placeholder(path)
    if ph:
        return ph
    if sha256(path) != m["sha256"]:
        return "content changed since the scan (stale plan): %s" % path
    return None


def quarantine_target(path, root, qdir):
    rel = os.path.normpath(os.path.relpath(path, root))
    if os.path.isabs(rel) or rel == ".." or rel.startswith(".." + os.sep):
        raise ValueError("file is outside its scanned root: %s" % path)
    qroot = qdir if qdir else os.path.join(root, QUARANTINE)
    return os.path.join(qroot, rel), qroot


def _recovered(path, expected, manifest):
    """True when `expected` is the crashed-run quarantine copy of `path`.

    A crash between the move and the journal write leaves the origin gone and
    the destination in place with no journal record. Trust it only when the
    bytes still match the plan (a foreign file at the expected path must never
    count as done). Rare path: hashing runs only for a missing origin whose
    expected target exists without a journal record.
    """
    digest = manifest.get(path, {}).get("sha256")
    if digest is None:
        return False
    if _refuse_placeholder(expected) or _refuse_placeholder(path):
        # a placeholder must never be hashed to prove a crash recovery -
        # refuse instead and let the operator hydrate + re-run.
        return False
    try:
        return sha256(expected) == digest
    except OSError:
        return False


def analyse_group(gi, g, plan, refs, qdir, live, already_moved=None):
    """-> (jobs, problems). jobs = [(unit_id, role, src, dst, quarantine_root)] for files still to move.

    already_moved maps original -> quarantine paths found on disk where a file is
    gone from its original spot but its expected quarantine target exists (a
    crashed first run, or a hand-dropped journal record). The caller seeds the
    merge resolver with it so a donor quarantined by an earlier run still
    resolves even when no job remains for this run.
    """
    manifest = plan["manifest"]
    done_srcs = {r["src"] for r in live.values()}
    keepers = [m for m in g["members"] if m.get("keeper")]
    losers = [m for m in g["members"] if not m["keep"] and not m.get("keeper") and not m.get("reference")]
    problems, jobs, pending = [], [], []
    protected_list = [m["path"] for m in g["members"]
                      if m["keep"] or m.get("keeper") or m.get("reference")]
    protected = set(protected_list)
    # DEDUP-PATH-ALIAS last line of defence: a keeper/reference and a file to
    # quarantine must be different PHYSICAL files (path aliases, junctions,
    # admin shares, subst and hard links share identity keys). A hand-made or
    # stale plan naming the same physical file under two paths is refused whole.
    protected_keys = {}
    for p in sorted(protected):
        for k in ml.physical_file_keys(p):
            protected_keys.setdefault(k, p)
    for m in g["members"]:
        for p in [m["path"]] + list(m["sidecars"]) + list(m["live"]):
            if ml.photos_library_hit(p):
                problems.append("refusing a Photos library path: %s" % p)
    for m in losers:
        files = [("media", m["path"])] + [("sidecar", p) for p in m["sidecars"]] + [("live", p) for p in m["live"]]
        for role, p in files:
            if any(is_under(p, r) for r in refs):
                problems.append("file is inside a reference folder (never touched): %s" % p)
            if p in protected:
                problems.append("a file to move is also a protected keeper/reference: %s" % p)
            else:
                keys = ml.physical_file_keys(p)
                hit = sorted({protected_keys[k] for k in keys if k in protected_keys})
                if hit:
                    problems.append("file to move is the same physical file as a keeper/reference "
                                    "(path alias): %s == %s" % (p, hit[0]))
        # files the journal shows as already moved are done; anything else must still be here.
        # a file gone from its original whose expected quarantine target exists on
        # disk is also done (a crashed first run, or a dropped journal record) -
        # but recorded for the merge resolver so the donor still resolves later.
        # without a journal record only hash-verified content counts (a crash
        # between the move and the journal write): anything else stays a refusal
        # and is never trusted.
        todo_here = []
        for role, p in files:
            if os.path.lexists(p):
                todo_here.append((role, p))
                continue
            try:
                expected, _ = quarantine_target(p, m["root"], qdir)
            except ValueError:
                todo_here.append((role, p))
                continue
            if p in done_srcs and os.path.lexists(expected):
                if already_moved is not None:
                    already_moved[p] = expected
            elif os.path.lexists(expected) and _recovered(p, expected, plan["manifest"]):
                if already_moved is not None:
                    already_moved[p] = expected
            else:
                todo_here.append((role, p))
        pending.append((m, todo_here))
    if not any(pend for _, pend in pending):
        return [], problems  # nothing left to do: idempotent re-run
    if len(keepers) != 1:
        problems.append("group has no single keeper in the plan")
    for k in keepers:
        hit = system_dir_below_roots(k["path"], plan.get("roots") or [])
        if hit:
            problems.append("keeper is inside a system/recycle/snapshot folder (%s): %s"
                            % (hit, k["path"]))
        why = check_file(k["path"], manifest)
        if why:
            problems.append("keeper problem, group refused: " + why)
    for m, pend in pending:
        for role, p in pend:
            why = check_file(p, manifest)
            if why:
                problems.append(why)
                continue
            try:
                dst, qroot = quarantine_target(p, m["root"], qdir)
            except ValueError as e:
                problems.append(str(e))
                continue
            if os.path.lexists(dst):
                problems.append("target already exists: %s" % dst)
            jobs.append(("g%d:%s" % (gi, m["path"]), role, p, dst, qroot))
    keys = [j[3].casefold() for j in jobs]
    if len(set(keys)) != len(keys):
        problems.append("two files of the group map to the same quarantine path")
    return jobs, problems


def _release_records(recs):
    """State of release records per quarantined path: dst -> last release record."""
    rel = {}
    for r in recs:
        if r.get("action") == "release" and r.get("dst"):
            rel[r["dst"]] = r
    return rel


def _load_keeper_map(path):
    """Load consolidate's keeper path map: original keeper -> current path/entry."""
    with open(path, encoding="utf-8") as fh:
        raw = json.load(fh)
    if not isinstance(raw, dict):
        raise ValueError("keeper map must be a JSON object")
    out = {}
    for key, val in raw.items():
        if not isinstance(key, str) or not key:
            raise ValueError("keeper map keys must be non-empty paths")
        out[os.path.normcase(os.path.abspath(key))] = val
    return out


def release_quarantine(a):
    """Permanently free space used by quarantined duplicates (separate, explicit step).

    Dry-run by default: lists eligible files and prints a confirmation token. Only
    files the journal recorded as quarantined are candidates; exact groups only
    unless `same` is requested. Each file's keeper must still exist with the
    planned SHA-256 and the quarantined file must still match its journaled
    SHA-256; otherwise nothing is released. `--keeper-map FILE` resolves a
    keeper moved/renamed by a sibling stage (consolidate's organize/convert
    journals); the SHA-256 rule is unchanged. Every release is journaled before
    the file is unlinked, so undo.py reports what can no longer be restored.
    """
    if not a.journal:
        sys.exit("--release-quarantine needs --journal FILE")
    if a.dry_run and a.yes:
        sys.exit("--dry-run and --yes are mutually exclusive")
    journal = os.path.abspath(a.journal)
    ml.refuse_if_photos_library(journal, what="--journal")
    keeper_map = {}
    if getattr(a, "keeper_map", None):
        km = os.path.abspath(a.keeper_map)
        ml.refuse_if_photos_library(km, what="--keeper-map")
        try:
            keeper_map = _load_keeper_map(km)
        except (OSError, ValueError) as exc:
            sys.exit("--keeper-map: cannot read %s: %s" % (km, exc))
    if a.include_same:
        tiers = ["exact", "same"]
    else:
        tiers = [t.strip() for t in (a.tiers or "").split(",") if t.strip()]
    if not tiers or any(t not in ("exact", "same") for t in tiers):
        sys.exit("--tiers accepts only: exact, same (comma separated)")
    recs = read_journal(journal)
    live = live_records(recs)
    rel = _release_records(recs)
    only = [os.path.abspath(p) for p in (a.only or [])]
    live_by_path = {}
    for r in live.values():
        live_by_path[os.path.abspath(r["dst"])] = r
        live_by_path[os.path.abspath(r["src"])] = r
    problems = []
    selected = []
    if only:
        seen_only = set()
        for p in only:
            r = live_by_path.get(p)
            if r is None or p not in (os.path.abspath(r["dst"]), os.path.abspath(r["src"])):
                problems.append("not in the journal (never released): %s" % p)
                continue
            if r["dst"] in seen_only:
                continue
            seen_only.add(r["dst"])
            selected.append(r)
    else:
        selected = list(live.values())
    if problems:
        print("REFUSED - nothing was released:")
        for p in problems:
            print("  " + p)
        return 1
    cands, notes = [], []
    seen_units = {}
    for r in sorted(selected, key=lambda x: (x.get("time", ""), x["dst"])):
        dst = r["dst"]
        if dst in rel and rel[dst].get("status") == "released":
            continue  # already released
        if rel.get(dst, {}).get("status") == "releasing" and not os.path.lexists(dst):
            notes.append("already released by an interrupted run: %s" % dst)
            continue
        tier = r.get("tier")
        if tier not in ("exact", "same"):
            problems.append("journal record has no tier (older apply journal), not released: %s" % dst)
            continue
        if tier not in tiers:
            notes.append("tier %s not requested (default exact; use --include-same/--tiers): %s"
                         % (tier, dst))
            continue
        root = r.get("quarantine_root")
        if not root or not is_under(dst, root) or ml.photos_library_hit(dst):
            problems.append("not inside the journal's quarantine folder, never released: %s" % dst)
            continue
        ph = _refuse_placeholder(dst)
        if ph:
            problems.append(ph)
            continue
        if not os.path.isfile(dst):
            problems.append("already gone: %s" % dst)
            continue
        if sha256(dst) != r["sha256"]:
            problems.append("changed since quarantine, never released: %s" % dst)
            continue
        keeper = r.get("keeper")
        ksha = r.get("keeper_sha256")
        if not ksha:
            problems.append("journal record has no keeper SHA-256 (older apply journal), not released: %s" % dst)
            continue
        original_keeper = keeper
        if keeper_map and keeper:
            entry = keeper_map.get(os.path.normcase(os.path.abspath(keeper)))
            if isinstance(entry, dict) and (entry.get("unavailable") or entry.get("path") is None):
                why = (entry.get("reason") or entry.get("unavailable")
                       or "keeper is unavailable")
                problems.append("keeper is unavailable, duplicate kept: %s (%s)"
                                % (original_keeper, why))
                continue
            if isinstance(entry, str) and entry:
                keeper = entry
            elif isinstance(entry, dict) and isinstance(entry.get("path"), str) and entry["path"]:
                keeper = entry["path"]
        label = keeper if keeper == original_keeper else "%s (resolved from %s)" % (keeper, original_keeper)
        # Review of #546: a wrong/malicious keeper map must never point the
        # keeper at the duplicate itself (or an alias) nor into the quarantine
        # tree, or the unlink would destroy the last copy.
        qroot = r.get("quarantine_root")
        try:
            same = bool(keeper) and (os.path.normcase(os.path.abspath(keeper)) ==
                                     os.path.normcase(os.path.abspath(dst)))
            if not same and keeper and os.path.exists(keeper) and os.path.lexists(dst):
                same = os.path.samefile(keeper, dst)
        except OSError:
            same = True  # cannot prove they differ: refuse
        if same or not keeper:
            problems.append("keeper resolves to the duplicate itself, not released: %s" % label)
            continue
        if qroot and ml.path_inside(os.path.abspath(keeper), os.path.abspath(qroot)):
            problems.append("keeper is inside the quarantine tree, not released: %s" % label)
            continue
        kp = _refuse_placeholder(keeper)
        if kp:
            problems.append("keeper is a cloud placeholder, not released: %s" % label)
            continue
        if not keeper or not os.path.isfile(keeper):
            problems.append("keeper is missing, duplicate kept: %s" % label)
            continue
        if sha256(keeper) != ksha:
            problems.append("keeper changed since the scan, duplicate kept: %s" % label)
            continue
        cands.append(r)
        seen_units.setdefault(r.get("unit"), []).append(r)
    print("quarantined files recorded in the journal and still intact (tiers: %s): %d"
          % (",".join(tiers), len(cands)))
    for r in cands:
        print("  [%s] %s" % (r.get("tier"), r["dst"]))
    for n in notes:
        print("  note: " + n)
    if problems:
        print("REFUSED - nothing was released:")
        for p in problems:
            print("  " + p)
        return 1
    if not cands:
        print("nothing to release")
        return 0
    token = hashlib.sha256(("release-quarantine\n" + "\n".join(
        "%s %s" % (r["dst"], r["sha256"]) for r in cands)).encode(
            "utf-8", "surrogateescape")).hexdigest()[:8]
    print("PERMANENT DELETION - released duplicates cannot be restored. Confirmation token: %s" % token)
    if not a.yes or a.dry_run:
        print("Not released. To release, re-run with --yes --confirm %s" % token)
        return 2
    given = a.confirm
    if given is None and sys.stdin.isatty():
        given = input("Type the token to confirm: ").strip()
    if given != token:
        print("REFUSED: missing or wrong confirmation token. Nothing was released.")
        return 1
    with open(journal, "a", encoding="utf-8") as jf:
        for r in cands:
            base = {"action": "release", "status": "releasing", "unit": r.get("unit"),
                    "role": r.get("role"), "keeper": r.get("keeper"), "src": r["src"],
                    "dst": r["dst"], "sha256": r["sha256"], "size": r.get("size"),
                    "quarantine_root": r.get("quarantine_root"), "time": now()}
            jf.write(json.dumps(base, ensure_ascii=False) + "\n")
            jf.flush()
            os.fsync(jf.fileno())
            os.remove(r["dst"])
            prune_empty(os.path.dirname(r["dst"]), r.get("quarantine_root") or r["dst"])
            jf.write(json.dumps(dict(base, status="released", time=now()), ensure_ascii=False) + "\n")
            jf.flush()
            os.fsync(jf.fileno())
    write_mapping(journal)
    print("released %d file(s); undo can no longer restore them" % len(cands))
    return 0


def _override_entries_from_text(text):
    """Parse keeper override file content: JSON or CSV/TSV `old,new` lines."""
    raw = text.lstrip()
    entries = []
    if raw.startswith("{") or raw.startswith("["):
        data = json.loads(text)
        if isinstance(data, dict):
            for k, v in data.items():
                entries.append((str(k), str(v)))
        elif isinstance(data, list):
            for item in data:
                if isinstance(item, dict):
                    key = item.get("group", item.get("old", item.get("old_keeper",
                                                                    item.get("keeper", item.get("current_keeper")))))
                    val = item.get("new", item.get("new_keeper", item.get("keeper", item.get("path"))))
                    if key is None or val is None:
                        raise ValueError("list entries need group/old and keeper/new")
                    entries.append((str(key), str(val)))
                elif isinstance(item, (list, tuple)) and len(item) == 2:
                    entries.append((str(item[0]), str(item[1])))
                else:
                    raise ValueError("unsupported override list entry: %r" % (item,))
        else:
            raise ValueError("unsupported override JSON")
        return entries
    for row in csv.reader(text.splitlines()):
        row = [c.strip() for c in row]
        if not row or all(not c for c in row) or row[0].startswith("#"):
            continue
        if len(row) >= 3 and row[0].isdigit():
            key, val = row[0], (row[2] or row[1])
        elif len(row) >= 2:
            key, val = row[0], row[1]
        else:
            cell = row[0]
            sep = "=>" if "=>" in cell else ("=" if "=" in cell else None)
            if sep is None:
                raise ValueError("override line needs OLD,NEW or OLD=NEW: %r" % cell)
            key, val = cell.split(sep, 1)
            key, val = key.strip(), val.strip()
        if (key.lower() in ("group", "keeper", "current_keeper", "old_keeper", "old", "from")
                and val.lower() in ("new_keeper", "keeper", "current_keeper", "new", "to", "path")):
            continue  # header row
        if not key or not val:
            raise ValueError("empty keeper override field")
        entries.append((key, val))
    return entries


def load_keeper_overrides(files, inline):
    entries = []
    for path in files or []:
        p = os.path.abspath(path)
        ml.refuse_if_photos_library(p, what="--keeper-overrides")
        try:
            with open(p, encoding="utf-8") as fh:
                text = fh.read()
        except OSError as exc:
            raise ValueError("cannot read %s: %s" % (p, exc))
        entries.extend(_override_entries_from_text(text))
    for spec in inline or []:
        entries.extend(_override_entries_from_text(spec))
    return entries


def apply_keeper_overrides(plan, entries, refs):
    """Apply per-group keeper overrides to the in-memory plan.

    A group is named either by its 1-based report number or by its current
    keeper path; the new keeper must be a member of that group. Reference
    keepers are never overridden (their files must never move). Returns
    [(group_number, old_keeper, new_keeper)] for the dry-run log.
    """
    changed = []
    groups = plan.get("groups") or []
    for key, target in entries:
        gi = None
        if str(key).isdigit():
            n = int(str(key))
            if 1 <= n <= len(groups):
                gi = n - 1
            else:
                raise ValueError("keeper override group %s is not in the plan" % key)
        else:
            k = os.path.normcase(os.path.realpath(os.path.abspath(str(key))))
            for i, g in enumerate(groups):
                if os.path.normcase(os.path.realpath(os.path.abspath(g.get("keeper", "")))) == k:
                    gi = i
                    break
            if gi is None:
                raise ValueError("keeper override: no group whose keeper is %s" % key)
        g = groups[gi]
        target_member = None
        tgt_norm = os.path.normcase(os.path.realpath(os.path.abspath(str(target))))
        for m in g.get("members") or []:
            if (m.get("path") == target or
                    os.path.normcase(os.path.realpath(os.path.abspath(m.get("path", "")))) == tgt_norm):
                target_member = m
                break
        if target_member is None:
            raise ValueError("keeper override: %s is not a member of group %d" % (target, gi + 1))
        old = g.get("keeper")
        if os.path.normcase(os.path.realpath(os.path.abspath(old or ""))) == tgt_norm:
            continue
        if (any(m.get("reference") for m in g.get("members") or [])
                and not target_member.get("reference")):
            raise ValueError("keeper override: group %d has a reference keeper (never overridden)"
                             % (gi + 1))
        old_member = None
        for m in g.get("members") or []:
            if m.get("keeper") or m.get("path") == old:
                old_member = m
            if m is target_member:
                if not m.get("reference"):
                    m["keep"] = True
                    m["keeper"] = True
                    m["reason"] = "keeper override (user choice)"
                    m["why"] = m["reason"]
        if old_member is not None and old_member is not target_member:
            old_member["keep"] = False
            old_member["keeper"] = False
            old_member["reason"] = "keeper override: %s chosen" % target_member["path"]
            old_member["why"] = old_member["reason"]
        g["keeper"] = target_member["path"]
        changed.append((gi + 1, old, target_member["path"]))
    return changed


def main(argv=None):
    ml.fix_stdio()
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter,
                                 allow_abbrev=False)  # #287
    ap.add_argument("plan", nargs="?")
    ap.add_argument("--quarantine")
    ap.add_argument("--reference", action="append", default=[])
    ap.add_argument("--journal")
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--exact-action", choices=("delete", "quarantine", "skip"), default=None,
                    help="what to do with exact-tier copies: the question defaults to delete; "
                         "without an explicit answer (flag omitted) exact copies are quarantined; "
                         "delete is permanent and needs the token from the --apply dry run")
    ap.add_argument("--merge-metadata", action="store_true",
                    help="also copy a capture date/GPS the keeper lacks from a quarantined "
                         "loser into <keeper>.xmp (created/extended via exiftool, journaled, "
                         "undone by undo.py); conflicting dates are reported, never merged")
    ap.add_argument("--release-quarantine", action="store_true",
                    help="separate permanent step: delete quarantined duplicates (dry-run by "
                         "default, needs --yes --confirm TOKEN; exact groups only unless same is asked)")
    ap.add_argument("--tiers", default="exact",
                    help="release-quarantine tiers (default exact; use exact,same or --include-same)")
    ap.add_argument("--include-same", action="store_true",
                    help="release-quarantine: also allow tier same")
    ap.add_argument("--only", action="append", default=[],
                    help="release-quarantine: only this journaled path (repeatable)")
    ap.add_argument("--keeper-map",
                    help="release-quarantine: JSON mapping of original keeper paths to their "
                         "current path (or {path, unavailable/reason}) from a sibling journal")
    ap.add_argument("--keeper-overrides", action="append", default=[], metavar="FILE",
                    help="per-group keeper override file (JSON or CSV old_keeper,new_keeper; "
                         "or group_number,new_keeper); dry-run shows the choice, no plan edit")
    ap.add_argument("--keeper-override", action="append", default=[], metavar="OLD=NEW",
                    help="per-group keeper override inline (repeatable): current keeper path "
                         "or group number = member path")
    ap.add_argument("--yes", action="store_true")
    ap.add_argument("--confirm")
    a = ap.parse_args(argv)
    if a.release_quarantine:
        return release_quarantine(a)
    if not a.plan:
        ap.error("plan is required")
    if a.apply and a.dry_run:
        ap.error("--apply and --dry-run are mutually exclusive")
    if a.merge_metadata and not shutil.which("exiftool"):
        sys.exit("exiftool not found (required for --merge-metadata): run check_prereqs.sh")
    plan_path = os.path.abspath(a.plan)
    ml.refuse_if_photos_library(plan_path, what="plan")
    with open(plan_path, encoding="utf-8") as fh:
        plan = json.load(fh)
    if plan.get("schema") != 2 or "manifest" not in plan or "groups" not in plan:
        sys.exit("plan.json has no integrity manifest (schema 2): re-run scan.py with this version")
    refs = [os.path.abspath(r) for r in a.reference] + [os.path.abspath(r) for r in plan.get("reference", [])]
    override_entries = []
    try:
        override_entries = load_keeper_overrides(a.keeper_overrides, a.keeper_override)
    except ValueError as exc:
        sys.exit("--keeper-overrides: %s" % exc)
    keeper_overrides = []
    if override_entries:
        try:
            keeper_overrides = apply_keeper_overrides(plan, override_entries, refs)
        except ValueError as exc:
            sys.exit(str(exc))
    qdir = os.path.abspath(a.quarantine) if a.quarantine else None
    if qdir:
        ml.refuse_if_photos_library(qdir, what="--quarantine")
        if any(is_under(qdir, r) for r in refs):
            sys.exit("refusing --quarantine inside a reference folder: %s" % qdir)
    for r in plan["roots"]:
        ml.refuse_if_photos_library(r, what="scanned root")
    journal = os.path.abspath(a.journal) if a.journal else os.path.join(os.path.dirname(plan_path), "journal.jsonl")
    live = live_records(read_journal(journal))
    for r in live.values():
        ml.refuse_if_photos_library(r["src"], r["dst"], what="journal path")
    moved = {r["src"]: r["dst"] for r in live.values()}
    merged_keepers = set(merged_live(read_journal(journal)))
    exact_action = a.exact_action or "quarantine"
    for gi, old_k, new_k in keeper_overrides:
        print("[keeper override] group %d: %s -> %s" % (gi, old_k, new_k))

    # ---- exact-tier permanent delete (owner decision: delete by default answer;
    # quarantine when the agent has no explicit user answer, skip leaves exact alone).
    delete_units, delete_fallback, delete_problems = [], [], []
    delete_groups = set()
    if exact_action == "delete":
        delete_units, delete_fallback, delete_problems = exact_delete_units(plan, refs)
        for u in delete_units:
            for gi, g in enumerate(plan["groups"]):
                if g is u["group"]:
                    delete_groups.add(gi)
                    break
    delete_token = None
    do_delete = False
    if exact_action == "delete" and delete_units:
        problems = list(delete_problems) + preflight_exact_deletes(delete_units, plan, refs)
        if problems:
            print("REFUSED - nothing was deleted:")
            for p in problems[:40]:
                print("  " + p)
            return 3
        delete_token = delete_token_for_units(delete_units, plan)
        total_del = sum(plan["manifest"].get(u["loser"]["path"], {}).get("size") or 0
                        for u in delete_units)
        print("exact copies to delete permanently: %d file(s), %.1f MiB"
              % (len(delete_units), total_del / float(1 << 20)))
        by_loc = {}
        for u in delete_units:
            by_loc.setdefault(u["keeper_location"], []).append(u)
        for loc in sorted(by_loc):
            print("keeper location: %s" % loc)
            for u in by_loc[loc]:
                lsize = plan["manifest"].get(u["loser"]["path"], {}).get("size") or 0
                print("  [delete] %s (%.1f MiB)  keeper: %s"
                      % (u["loser"]["path"], lsize / float(1 << 20), u["keeper_path"]))
                for role, p in u["files"]:
                    if role != "media":
                        print("    + %s %s" % (role, p))
        for _gi, why in delete_fallback:
            print("  [quarantine instead] %s" % why)
        print("PERMANENT DELETION - exact copies deleted at the user's request cannot be undone.")
        print("Confirmation token: %s" % delete_token)
        if not a.apply or not a.confirm:
            print("Not deleted. To delete, re-run with --apply --confirm %s" % delete_token)
            return 2
        if a.confirm != delete_token:
            print("REFUSED: missing or wrong confirmation token. Nothing was deleted.")
            return 1
        do_delete = True
    elif exact_action == "delete" and delete_problems:
        print("REFUSED - nothing was deleted:")
        for p in delete_problems[:40]:
            print("  " + p)
        return 3
    elif exact_action == "delete" and delete_fallback and not a.apply:
        for _gi, why in delete_fallback:
            print("[dry-run] quarantine instead: %s" % why)

    todo, refused, claimed = [], [], {}
    merge_only = []  # (gi, g): everything moved already, but the merge is missing
    for gi, g in enumerate(plan["groups"]):
        if g["tier"] not in ("exact", "same"):
            continue
        if g["tier"] == "exact":
            if exact_action == "skip":
                continue
            if exact_action == "delete" and gi in delete_groups:
                continue
        already_moved = {}
        jobs, problems = analyse_group(gi, g, plan, refs, qdir, live, already_moved)
        moved.update(already_moved)
        for j in jobs:
            k = j[3].casefold()
            if k in claimed:
                problems.append("quarantine path also wanted by another group: %s" % j[3])
        if problems:
            refused.append((g["keeper"], problems))
        elif jobs:
            for j in jobs:
                claimed[j[3].casefold()] = gi
            todo.append((gi, g, jobs))
        elif already_moved and a.merge_metadata:
            # nothing left to move, but a merge-grade donor sits in quarantine
            # with no journaled merge (crashed first run): still eligible
            keepers = [m for m in g["members"] if m.get("keeper")]
            keeper = keepers[0]["path"] if len(keepers) == 1 else None
            if keeper is not None and keeper not in merged_keepers:
                merge_only.append((gi, g))

    n_groups = n_files = 0
    n_deleted = 0
    n_deleted_bytes = 0
    n_q_same = 0
    n_merged, n_conflicts = 0, 0
    # Cross-volume quarantine only: check that the destination volume can hold
    # every byte that must be copied there. Same-volume quarantine is a rename
    # and needs no new space, so it is never blocked by this check.
    if a.apply:
        need_by_vol = {}
        sample_by_vol = {}
        for _gi, _g, jobs in todo:
            for _unit, _role, src, dst, _qroot in jobs:
                if same_volume(src, os.path.dirname(dst)):
                    continue
                key = _volume_key(dst)
                sample_by_vol.setdefault(key, os.path.dirname(dst))
                need_by_vol[key] = need_by_vol.get(key, 0) + (
                    plan["manifest"].get(src, {}).get("size") or 0)
        for key, need in sorted(need_by_vol.items(), key=lambda kv: str(kv[0])):
            if need <= 0:
                continue
            have = free_bytes(sample_by_vol[key])
            if have < need:
                print("REFUSED: quarantine is on another volume and needs %d byte(s), "
                      "only %d free; nothing was changed" % (need, have))
                return 1
    jf = open(journal, "a", encoding="utf-8") if a.apply else None
    try:
        if do_delete and jf is not None:
            manifest = plan["manifest"]
            for u in delete_units:
                # verify again right before this deletion (changed file refuses it)
                why = preflight_exact_deletes([u], plan, refs)
                if why:
                    refused.append((u["keeper_path"], ["deleted batch refused before %s: %s"
                                                       % (u["loser"]["path"], why[0])]))
                    break
                loser = u["loser"]["path"]
                keeper = u["keeper_path"]
                lsha = manifest.get(loser, {}).get("sha256")
                lsize = manifest.get(loser, {}).get("size") or 0
                sides = [{"path": p, "role": role, "size": manifest.get(p, {}).get("size"),
                          "sha256": manifest.get(p, {}).get("sha256")}
                         for role, p in u["files"] if role != "media"]
                base = {"action": "delete", "unit": "exact:" + loser, "role": "exact-copy",
                        "tier": "exact", "src": loser, "path": loser, "sha256": lsha,
                        "size": lsize, "keeper": keeper, "keeper_sha256": u["keeper_sha"],
                        "sidecars": sides, "time": now()}
                _journal_write(jf, dict(base, status="deleting"))
                for role, p in u["files"]:
                    if role != "media" and os.path.lexists(p):
                        os.unlink(p)
                os.unlink(loser)
                _journal_write(jf, dict(base, status="deleted", time=now()))
                prune_empty(os.path.dirname(loser), u["root"])
                n_deleted += 1
                n_deleted_bytes += lsize
                print("deleted %s (keeper %s)" % (loser, keeper))
        for gi, g, jobs in todo + [(gi, g, []) for gi, g in merge_only]:
            merge_ops, merge_notes, donor_meta = {}, [], {}
            if a.merge_metadata:
                keepers = [m for m in g["members"] if m.get("keeper")]
                keeper = keepers[0]["path"] if len(keepers) == 1 else None
                if keeper is not None and keeper not in merged_keepers:
                    losers = [m["path"] for m in g["members"]
                              if not m["keep"] and not m.get("reference")]
                    km = keepers[0]
                    query = [p for p in losers if os.path.exists(moved.get(p, p))]
                    if km.get("gps") and os.path.exists(keeper):
                        query.append(keeper)
                    # placeholders are never read: a donor evicted between
                    # scan and apply would be downloaded by this exiftool
                    # pass (analyse_group already refused the group, but the
                    # dry-run path builds merge_ops without moving anything).
                    query = [p for p in query if not _refuse_placeholder(moved.get(p, p))]
                    if query:
                        raw = ml.exiftool_json(
                            [moved.get(p, p) for p in query], extra=MERGE_EXTRA)
                        by_live = {os.path.abspath(moved.get(p, p)):
                                   raw.get(os.path.abspath(moved.get(p, p)), {})
                                   for p in query}
                        donor_meta = {os.path.abspath(p):
                                      by_live.get(os.path.abspath(moved.get(p, p)), {})
                                      for p in query}
                    merge_ops, merge_notes = plan_merge(g, donor_meta)
            if not a.apply:
                for _, role, src, dst, _ in jobs:
                    print("[dry-run] quarantine (%s) %s -> %s" % (role, src, dst))
                shown = {}
                if a.merge_metadata:
                    eff_ops, side_skips = _guard_all(
                        keeper_xmp(g["keeper"]), merge_ops)
                    shown = {k: eff_ops[k] for k in eff_ops
                             if k in ("gps", "date", "people", "description")}
                    for _, detail in _merge_lines(g, shown):
                        print("[dry-run] merge metadata into %s: %s" % (keeper_xmp(g["keeper"]), detail))
                    for kind, text in list(merge_notes) + side_skips:
                        print("[merge %s] group of %s: %s" % (kind, g["keeper"], text))
                n_groups += 1
                n_files += len(jobs)
                n_merged += 1 if shown else 0
                n_conflicts += sum(1 for kind, _ in merge_notes if kind == "conflict")
                continue
            done = []
            merged = None
            try:
                for j in jobs:
                    move_file(j[2], j[3], plan["manifest"][j[2]]["sha256"])
                    done.append(j)
                if merge_ops:
                    merged, extra_notes = _apply_merge(g, merge_ops, done, jf, moved)
                    merge_notes.extend(extra_notes)
            except Exception as e:  # noqa: BLE001 - roll the group back
                try:
                    for j in reversed(done):
                        move_file(j[3], j[2], plan["manifest"][j[2]]["sha256"])
                        prune_empty(os.path.dirname(j[3]), os.path.dirname(j[4]))
                except Exception as re:  # noqa: BLE001 - a failed rollback must not escape main()
                    refused.append((g["keeper"], ["failed and rolled back: %s; ROLLBACK FAILED: %s "
                                                 "(group left split, fix by hand)" % (e, re)]))
                else:
                    refused.append((g["keeper"], ["failed and rolled back: %s" % e]))
                continue
            for unit, role, src, dst, qroot in done:
                m = plan["manifest"][src]
                jf.write(json.dumps({"action": "apply", "unit": unit, "role": role, "keeper": g["keeper"],
                                     "tier": g.get("tier"),
                                     "keeper_sha256": plan["manifest"].get(g["keeper"], {}).get("sha256"),
                                     "src": src, "dst": dst, "sha256": m["sha256"], "size": m["size"],
                                     "quarantine_root": qroot, "time": now()}, ensure_ascii=False) + "\n")
            jf.flush()
            n_groups += 1
            n_files += len(done)
            if g.get("tier") == "same":
                n_q_same += len(done)
            if merged:
                merged_keepers.add(g["keeper"])
                n_merged += 1
                shown = {k: merge_ops[k] for k in merged if k in merge_ops}
                print("[merge] %s: %s" % (keeper_xmp(g["keeper"]),
                                          "; ".join(d for _, d in _merge_lines(g, shown))))
            for kind, text in merge_notes:
                print("[merge %s] group of %s: %s" % (kind, g["keeper"], text))
                if kind == "conflict":
                    n_conflicts += 1
    finally:
        if jf:
            jf.close()
    if a.apply:
        write_mapping(journal)
    print("%s: %d group(s), %d file(s) to quarantine" % (
        "applied" if a.apply else "would apply (dry run; add --apply)", n_groups, n_files))
    if a.apply and exact_action == "delete":
        print("%d exact copies deleted (%.1f MiB), %d quarantined (same), %d related listed"
              % (n_deleted, n_deleted_bytes / float(1 << 20), n_q_same,
                 len(plan.get("related") or [])))
    if plan.get("related"):
        for _line in scan_mod.related_summary_lines(plan["related"]):
            print(_line)
    if a.merge_metadata:
        print("metadata merge: %d group(s) merged into <keeper>.xmp, %d conflict(s) reported (never merged)" % (
            n_merged, n_conflicts))
    if a.apply:
        print("journal: %s  (undo: python3 -I undo.py %s)" % (journal, journal))
    if refused:
        print("REFUSED %d group(s) - nothing of them was moved:" % len(refused))
        for keeper, probs in refused:
            print("  group of %s:" % keeper)
            for p in probs[:10]:
                print("    " + p)
        return 3
    return 0


if __name__ == "__main__":
    sys.exit(main())
