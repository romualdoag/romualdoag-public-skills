"""Perceptual-hash helper for media-declutter (#636/#640).

Used only by the local evaluation harness (train/test split by near-duplicate
group) and by the optional bakeoff diagnostics.  The read-only v1 scan never
imports this module and never decodes pixels.

Design:
- 64-bit difference hash (dHash) from an ffmpeg 9x8 grayscale decode plus the
  mean luma; two items are near-duplicates only when both the Hamming distance
  is within `threshold` and the mean-luma difference is within
  `luma_tolerance`.  The luma guard keeps distinct solid-colour fixtures from
  collapsing into one all-zero dHash group.
- Cloud placeholders are never read: ml.is_placeholder() runs before ffmpeg
  (P1).  Unreadable/unhashed items get a unique group (fail-closed: never
  group across an unknown item).
- Pure standard library + ffmpeg.  No network, no numpy.
"""
import os
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import medialib as ml  # noqa: E402

FF = ["ffmpeg", "-nostdin", "-hide_banner", "-v", "error"]


def dhash_from_gray(raw, width=9, height=8):
    """64-bit dHash from width*height gray bytes (default 9x8). Returns hex."""
    if len(raw) != width * height:
        raise ValueError("gray frame has %d bytes, expected %d"
                         % (len(raw), width * height))
    bits = 0
    for y in range(height):
        row = raw[y * width:(y + 1) * width]
        for x in range(width - 1):
            bits = (bits << 1) | (1 if row[x] > row[x + 1] else 0)
    return "%016x" % bits


def dhash_file(path, timeout=60):
    """Return {'hash': hex16, 'luma': float} for one media file.

    Raises RuntimeError when the file is missing, a placeholder or cannot be
    decoded.  Never reads a cloud placeholder.
    """
    try:
        if not os.path.isfile(path):
            raise RuntimeError("not a regular file")
        if ml.is_placeholder(path):
            raise RuntimeError("cloud placeholder (never read)")
    except OSError as exc:
        raise RuntimeError("stat failed: %s" % exc)
    cmd = FF + ["-i", path, "-frames:v", "1", "-an",
                "-vf", "scale=9:8:flags=bilinear,format=gray",
                "-f", "rawvideo", "-"]
    try:
        p = subprocess.run(cmd, capture_output=True, timeout=timeout)
    except (OSError, subprocess.SubprocessError) as exc:
        raise RuntimeError("ffmpeg hash decode failed: %s" % exc)
    if p.returncode != 0 or len(p.stdout) != 72:
        raise RuntimeError("ffmpeg hash decode failed (rc=%s, bytes=%d)"
                           % (p.returncode, len(p.stdout)))
    raw = p.stdout
    return {"hash": dhash_from_gray(raw), "luma": sum(raw) / float(len(raw))}


def hamming_hex(a, b):
    return bin(int(a, 16) ^ int(b, 16)).count("1")


def near_duplicate(a, b, threshold=8, luma_tolerance=24.0):
    """True when two dhash records are near-duplicates."""
    if not a or not b:
        return False
    if abs(float(a.get("luma", 0.0)) - float(b.get("luma", 0.0))) > float(luma_tolerance):
        return False
    return hamming_hex(a["hash"], b["hash"]) <= int(threshold)


def group_paths(paths, threshold=8, luma_tolerance=24.0, hash_fn=None):
    """Cluster paths by near-duplicate perceptual hash.

    Returns (groups, info): groups maps the original path string to a stable
    group id ('g0001', ...); info carries counts only (hashed, fallback,
    groups, pairs_near).  Deterministic: paths are processed in sorted
    normalized-key order and group ids follow the sorted member order.
    """
    hash_fn = hash_fn or dhash_file
    uniq = {}
    for p in paths:
        uniq.setdefault(ml.norm_path_key(p), p)
    keys = sorted(uniq)
    records = []
    fallback = 0
    for k in keys:
        p = uniq[k]
        try:
            rec = hash_fn(p)
        except Exception:  # noqa: BLE001 - unreadable item gets a unique group
            rec = None
        if rec is None:
            fallback += 1
        records.append((k, p, rec))

    parent = list(range(len(records)))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    def union(i, j):
        ri, rj = find(i), find(j)
        if ri != rj:
            parent[max(ri, rj)] = min(ri, rj)

    pairs_near = 0
    unhashable = []
    for i in range(len(records)):
        if records[i][2] is None:
            unhashable.append(i)
            continue
        ri = records[i][2]
        for j in range(i + 1, len(records)):
            rj = records[j][2]
            if rj is None:
                continue
            if near_duplicate(ri, rj, threshold, luma_tolerance):
                pairs_near += 1
                union(i, j)
    for i in unhashable[1:]:
        # Fail-closed: items whose hash could not be computed stay in ONE
        # unhashed group, so an unreadable/undecodable item can never be
        # split against another unhashed item across train/test.
        union(unhashable[0], i)
    members = {}
    for i, (_k, p, _rec) in enumerate(records):
        members.setdefault(find(i), []).append(p)
    ordered = sorted((sorted(v, key=ml.norm_path_key) for v in members.values()),
                     key=lambda group: ml.norm_path_key(group[0]))
    groups_unique = {}
    for idx, group in enumerate(ordered, 1):
        gid = "g%04d" % idx
        for p in group:
            groups_unique[p] = gid
    groups = {}
    for p in paths:
        k = ml.norm_path_key(p)
        groups[p] = groups_unique[uniq[k]]
    info = {"items": len(records), "hashed": len(records) - fallback,
            "fallback": fallback, "groups": len(ordered),
            "pairs_near": pairs_near}
    return groups, info
