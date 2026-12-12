"""User rule (2026-12-10): media-sensitive NEVER analyses Live Photo units or HEIC/HEIF files.

This module decides, from metadata and file headers only (no decoding, no frames, no model), which
files are excluded. scan.py excludes them before any decode; apply.py/undo.py refuse them.

Detection:
  HEIC/HEIF  - extension heic/heif/hif (case-insensitive), OR the ISO-BMFF `ftyp` header names a
               HEIF brand, OR exiftool reports FileType/MIMEType heic/heif (catches a renamed .jpg).
  Live Photo - any image or video carrying an Apple ContentIdentifier / MediaGroupUUID (the still and
               the motion file of a pair share it; Apple writes it only for Live Photos), and every
               file of the same directory+stem unit as such a file (JPG+MOV pairs).
"""
import os

REASON = "user rule: Live Photo/HEIC"
HEIF_EXT = {"heic", "heif", "hif"}
HEIF_BRANDS = {b"heic", b"heix", b"hevc", b"hevx", b"heim", b"heis", b"hevm", b"hevs", b"mif1", b"msf1"}
HEIF_MIME_PARTS = ("heic", "heif")


def ext_of(p):
    return os.path.splitext(p)[1].lower().lstrip(".")


def heif_by_header(path):
    """True when the file starts with an ISO-BMFF ftyp box naming a HEIF brand (any extension)."""
    try:
        with open(path, "rb") as fh:
            head = fh.read(64)
    except OSError:
        return False
    if len(head) < 12 or head[4:8] != b"ftyp":
        return False
    size = int.from_bytes(head[0:4], "big")
    end = min(size if size >= 16 else 64, len(head))
    major = head[8:12]
    brands = [major] + [head[i:i + 4] for i in range(16, end - 3, 4)]
    if major in (b"avif", b"avis"):
        return False  # AVIF lists mif1 as a compatible brand; it is not HEIC
    return any(b in HEIF_BRANDS for b in brands)


def heic_reason(path, meta=None):
    """Why this file counts as HEIC/HEIF, or None."""
    if ext_of(path) in HEIF_EXT:
        return "HEIC/HEIF file (extension)"
    if heif_by_header(path):
        return "HEIC/HEIF content (file header; extension does not match)"
    for k, v in (meta or {}).items():
        name = k.split(":", 1)[-1]
        if name in ("FileType", "MIMEType", "FileTypeExtension") and isinstance(v, str):
            low = v.lower()
            if any(part in low for part in HEIF_MIME_PARTS):
                return "HEIC/HEIF content (exiftool %s=%s; extension does not match)" % (name, v)
    return None


def content_id(meta):
    for k, v in (meta or {}).items():
        if k.split(":", 1)[-1] in ("ContentIdentifier", "MediaGroupUUID") and v not in (None, ""):
            return str(v)
    return None


def excluded_paths(plan):
    """Set of excluded absolute paths recorded in a plan.json."""
    out = set()
    for e in plan.get("excluded", []):
        if isinstance(e, dict) and "path" in e:
            out.update((e["path"], os.path.realpath(e["path"])))
    return out
