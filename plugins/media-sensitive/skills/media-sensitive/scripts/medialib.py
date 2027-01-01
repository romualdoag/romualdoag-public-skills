"""Shared helpers for the media-* skills (standard library only).

- exiftool batch reading (bounded direct-argv batches, no `-@` argfile)
- capture-date resolution with source + confidence
- sidecar / Live Photo grouping helpers
- capture-unit builder: one unit = one capture (references/grouping.md in
  media-organize; used by media-organize and media-sensitive)

This file is copied verbatim into each skill that needs it so that every skill
folder stays self-contained (portable Agent Skills). Keep the copies identical
(tests/check_shared.py in the repo verifies it).
"""
import csv
import datetime as dt
import errno
import functools
import hashlib
import json
import math
import os
import re
import shutil
import sqlite3
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unicodedata
from collections import defaultdict

try:
    from zoneinfo import ZoneInfo
except ImportError:  # pragma: no cover
    ZoneInfo = None

MEDIA_EXT = {
    # images
    "jpg", "jpeg", "jpe", "heic", "heif", "png", "gif", "webp", "tif", "tiff", "bmp", "avif",
    "dng", "cr2", "cr3", "nef", "arw", "orf", "rw2", "raf", "pef", "srw",
    # video
    "mp4", "mov", "m4v", "3gp", "3g2", "avi", "mkv", "webm", "mts", "m2ts", "mpg", "mpeg",
    "wmv", "flv", "dv", "vob", "insv", "lrv",
}
VIDEO_EXT = {"mp4", "mov", "m4v", "3gp", "3g2", "avi", "mkv", "webm", "mts", "m2ts", "mpg",
             "mpeg", "wmv", "flv", "dv", "vob", "insv", "lrv"}
RAW_EXT = {"dng", "cr2", "cr3", "nef", "arw", "orf", "rw2", "raf", "pef", "srw"}
SIDECAR_EXT = {"xmp", "aae", "json"}
# Directory created by media-repair replace_original.py next to a replaced
# original (the damaged originals plus replace-log.jsonl). Every walk skips it
# by exact directory name - only the name, never a <stamp>__<name> file in a
# normal folder or a look-alike folder name. Same rule as the sibling output
# folders (_duplicados/, _revisar/, _social_stamp/) plus this shared guard.
REPAIR_BACKUP_DIR = "media-repair-backup"
# Env var media-consolidate sets for its sibling subprocesses: the state dir
# of the running pipeline, so media-repair replace_original.py can warn when a
# replacement's default backup would land inside a tracked tree.
CONSOLIDATE_STATE_ENV = "MEDIA_CONSOLIDATE_STATE"

EXIF_TAGS = [
    "-time:all", "-ContentIdentifier", "-MediaGroupUUID", "-BurstUUID", "-RunTimeValue",
    "-RunTimeScale", "-Make", "-Model", "-Software", "-HandlerDescription", "-FirmwareVersion",
    "-ImageWidth",
    "-ImageHeight", "-CompressorID", "-VideoCodec", "-Duration", "-FileType", "-MIMEType",
    "-Orientation", "-Rotation", "-GPSLatitude", "-GPSLongitude", "-GPSDateStamp", "-GPSTimeStamp", "-BitsPerSample",
    "-AvgBitrate", "-ColorTransfer?", "-ImageSize",
]

BAD_DATE_EXACT = {"1970-01-01 00:00:00", "1904-01-01 00:00:00", "2036-01-01 23:59:59",
                  "1980-01-01 00:00:00", "2000-01-01 00:00:00"}
# Factory-default dates a camera records when its clock was never set / reset
# (#668: GoPro libraries showed 2009-01-0x, 2013-01-01 and 2015-01-01 besides
# the older 2000/2001/2002/2010-01-01). The reset clock keeps running, so a
# GoPro reset session spans the default day plus the following days.
GOPRO_RESET_YEARS = frozenset({2000, 2001, 2002, 2009, 2010, 2013, 2015})
GOPRO_RESET_AFTER_DAYS = 7  # default day + 7 following days (Jan 1..8)
CLOCK_RESET_DAYS = ({(y, 1, 1) for y in GOPRO_RESET_YEARS}
                    | {(2009, 1, d) for d in range(2, 10)})


# ------------------------------------------------------------ stdio (native Windows)
def fix_stdio():
    """Never crash printing non-ASCII paths on a native Windows console.

    When stdout/stderr go to a pipe or file, CPython encodes them with the
    active code page (cp1252/cp437): printing a CJK/emoji file name then raises
    UnicodeEncodeError and kills the run. Reconfiguring with errors=
    "backslashreplace" keeps the platform encoding (Latin output byte-identical
    everywhere) and turns only the unencodable characters into ASCII escapes
    instead of a traceback. No-op where it is unsupported (StringIO, pipes
    without reconfigure). Call once at the top of every CLI main().
    """
    for stream in (sys.stdout, sys.stderr):
        rec = getattr(stream, "reconfigure", None)
        if rec is None:
            continue
        try:
            rec(errors="backslashreplace")
        except Exception:
            pass


# ------------------------------------------------------------ Photos library guard
def photos_library_hit(path):
    """Return the first form of `path` (as given, absolute, or symlink-resolved) that has a path
    component ending in ".photoslibrary" (case-insensitive), else None. Works for paths that do
    not exist yet (realpath resolves the existing prefix), so destinations are covered too."""
    if path is None:
        return None
    path = os.fspath(path)
    forms = [path, os.path.abspath(path), os.path.realpath(path)]
    for form in forms:
        parts = form.replace("\\", "/").split("/")
        if any(p.lower().endswith(".photoslibrary") for p in parts):
            return form
    return None


def is_in_photos_library(path):
    return photos_library_hit(path) is not None


# ------------------------------------------------------------ Google Takeout trash (#577)
# Google Takeout exports Google Photos as `Takeout/Google Photos/...` or
# `Takeout/Google Fotos/...` (localized). The Photos trash is a top-level
# folder inside that root, named in the export locale: Trash (en-US), Bin
# (en-GB), Lixeira (pt-BR), Papelera (es), Corbeille (fr), Papierkorb (de),
# Cestino (it). Only that exact position is the trash: a user folder named
# `Lixeira` anywhere else stays part of the library.
TAKEOUT_DIR_NAME = "takeout"
GOOGLE_PHOTOS_ROOT_NAMES = frozenset({"google photos", "google fotos"})
TAKEOUT_TRASH_DIR_NAMES = frozenset({
    "trash", "bin", "lixeira", "papelera", "corbeille", "papierkorb", "cestino",
})


def _fold_dir_name(name):
    return unicodedata.normalize("NFC", name or "").casefold()


# ------------------------------------------------------------ system / recycle / snapshot dirs (#646)
# Directory names created by OS/NAS tools for recycle bins, snapshots and
# filesystem recovery. They are never library media; every scan and the
# consolidate pipeline prune them case-insensitively at any depth:
#   Synology DSM: #recycle (recycle bin), #snapshot (visible snapshot dir)
#   QNAP QTS: @Recycle (recycle bin), @Recently-Snapshot (snapshot versions)
#   Windows: $RECYCLE.BIN, System Volume Information
#   Linux ext2/3/4: lost+found
# Sources: Synology KB "Snapshots"/community #recycle; QNAP forum @Recycle/
# @Recently-Snapshot; Microsoft $Recycle.bin/System Volume Information;
# man7 mklost+found(8). Exact folder name only (a look-alike stays scanned).
SYSTEM_DIR_NAMES = ("#recycle", "@recycle", "#snapshot", "@recently-snapshot",
                    "$recycle.bin", "system volume information", "lost+found")
_SYSTEM_DIR_SET = frozenset(SYSTEM_DIR_NAMES)
SYSTEM_DIR_REASON = "system/recycle/snapshot folder (never library media)"


def is_system_dir_name(name):
    """True for a folder name created by an OS/NAS recycle bin or snapshot."""
    return _fold_dir_name(name) in _SYSTEM_DIR_SET


def system_dir_in_path(path):
    """First path component that is a system folder (relative or absolute), else None."""
    if path is None:
        return None
    try:
        text = os.fspath(path)
    except TypeError:
        return None
    for part in str(text).replace("\\", "/").split("/"):
        if is_system_dir_name(part):
            return part
    return None


def system_dir_hit(path):
    """Return the first system-folder component of `path` (as given, abspath or
    realpath, like photos_library_hit), else None. Used by scans and by dedup
    apply to refuse a keeper inside a recycle/snapshot folder."""
    if path is None:
        return None
    try:
        p = os.fspath(path)
    except TypeError:
        return None
    for form in (p, os.path.abspath(p), os.path.realpath(p)):
        hit = system_dir_in_path(form)
        if hit:
            return hit
    return None


def is_in_system_dir(path):
    return system_dir_hit(path) is not None


def system_dir_info(dirs):
    """Report shape for system folders skipped by a scan ({folders, files, dirs})."""
    seen, out = set(), []
    for rec in dirs or []:
        p = rec.get("path")
        if not p:
            continue
        key = norm_path_key(p)
        if key in seen:
            continue
        seen.add(key)
        out.append({"name": rec.get("name") or os.path.basename(p),
                    "path": p, "files": int(rec.get("files") or 0)})
    out.sort(key=lambda r: os.path.normcase(r["path"]))
    return {"folders": len(out), "files": sum(r["files"] for r in out), "dirs": out}


def system_dir_line(info):
    """One summary line for a system_dir_info() record (None when empty)."""
    if not info or not info.get("folders"):
        return None
    return ("system folders skipped: %d folder(s), %d media file(s) "
            "(recycle bin/snapshot; never library media)"
            % (info["folders"], info["files"]))


def is_takeout_trash_dir(path, root=None):
    """True when `path` is the top-level trash folder of a Google Takeout
    Google Photos/Fotos root.

    Accepted layout: `<...>/Takeout/Google Photos|Google Fotos/<Trash>/` (or
    the same when `root` is the Google Photos/Fotos folder itself, so
    `Google Fotos/Lixeira` is recognised when that folder is the scan root).
    A folder named `Lixeira` (or any other locale name) anywhere else is
    False: the rule never triggers outside a Takeout Google Photos root.
    """
    if path is None:
        return False
    try:
        p = os.path.normpath(os.fspath(path))
    except TypeError:
        return False
    if _fold_dir_name(os.path.basename(p)) not in TAKEOUT_TRASH_DIR_NAMES:
        return False
    parent = os.path.dirname(p)
    if _fold_dir_name(os.path.basename(parent)) not in GOOGLE_PHOTOS_ROOT_NAMES:
        return False
    if _fold_dir_name(os.path.basename(os.path.dirname(parent))) == TAKEOUT_DIR_NAME:
        return True
    if root is not None:
        try:
            if norm_path_key(parent) == norm_path_key(os.path.abspath(os.fspath(root))):
                return True
        except (TypeError, OSError, ValueError):
            pass
    return False


def takeout_trash_dir_for(path, root=None):
    """The Google Takeout trash folder containing `path` (or itself), else None."""
    if path is None:
        return None
    try:
        cur = os.path.abspath(os.fspath(path))
    except TypeError:
        return None
    while True:
        if is_takeout_trash_dir(cur, root):
            return cur
        parent = os.path.dirname(cur)
        if parent == cur:
            return None
        cur = parent


def in_takeout_trash(path, root=None):
    """True when `path` is inside a Google Takeout trash folder (or is one)."""
    return takeout_trash_dir_for(path, root) is not None


def count_takeout_trash_files(path, exts=None):
    """Count regular non-hidden files under `path` (all, or extensions in `exts`)."""
    total = 0
    exts = {e.lower().lstrip(".") for e in exts} if exts else None
    for d, _dirs, files in walk_dirs(path, skip_dir=lambda name, full: name.startswith(".")):
        for name in files:
            if name.startswith("."):
                continue
            p = os.path.join(d, name)
            try:
                st = os.lstat(p)
            except OSError:
                continue
            if link_kind(st) or not stat.S_ISREG(st.st_mode):
                continue
            if exts is not None and os.path.splitext(name)[1].lower().lstrip(".") not in exts:
                continue
            total += 1
    return total


def count_dir_files(path, exts=None):
    """Count regular non-hidden files under `path` (all, or extensions in `exts`)."""
    return count_takeout_trash_files(path, exts)


def takeout_trash_info(dirs, included=False):
    """Report shape for the trash folders detected by a scan.

    `dirs` is a list of {"path", "name", "files"} records (duplicates by path
    are collapsed). Returns {"included", "folders", "files", "dirs"}.
    """
    seen, out = set(), []
    for rec in dirs or []:
        p = rec.get("path")
        if not p:
            continue
        key = norm_path_key(p)
        if key in seen:
            continue
        seen.add(key)
        out.append({"name": rec.get("name") or os.path.basename(p),
                    "path": p, "files": int(rec.get("files") or 0)})
    out.sort(key=lambda r: os.path.normcase(r["path"]))
    return {"included": bool(included), "folders": len(out),
            "files": sum(r["files"] for r in out), "dirs": out}


def takeout_trash_line(info):
    """One summary line for a takeout_trash_info() record (None when empty)."""
    if not info or not info.get("folders"):
        return None
    verb = "included" if info.get("included") else "excluded"
    tail = ("(included with --include-takeout-trash)" if info.get("included")
            else "(Google Takeout trash; --include-takeout-trash scans it)")
    return ("takeout trash: %d folder(s), %d media file(s) %s %s"
            % (info["folders"], info["files"], verb, tail))


# ------------------------------------------------------------ path comparisons (PATH-P11)
def norm_path_key(p):
    """Canonical comparison key for one filesystem path: local Windows
    admin-share spelling mapped to its drive form + realpath (resolves
    symlinks, so a guard cannot be dodged through a link) + NFC (macOS
    writes NFD bytes on disk) + casefold (os.path.normcase is identity on
    macOS and POSIX, so compare case-insensitively everywhere instead:
    fail-closed, like the --exclude-list keys). Lexical only: never reads
    the files."""
    p = os.fspath(p)
    try:
        rp = _windows_local_admin_path(p)
        try:
            rp = os.path.realpath(rp)
        except OSError:
            rp = os.path.abspath(rp)
        rp = _windows_local_admin_path(rp)
    except OSError:
        rp = os.path.abspath(os.fspath(p))
    return unicodedata.normalize("NFC", rp).casefold()


def _inside_by_dir_identity(path, folder):
    """True when an existing directory ancestor of `path` is the same physical
    directory as `folder` (alias spelling `os.path.realpath` did not
    canonicalize: Windows UNC admin/hostname/IP share, bind mount).

    Walks `path`'s parent chain and compares the identity keys of each existing
    directory (`physical_file_keys`: dev+ino when the filesystem reports it,
    plus canonical realpath) with `folder`'s. Returns None when the answer
    cannot be determined (folder unreadable, no usable identity, unexpected
    stat error): the caller fails closed. A missing path/folder (ENOENT /
    ENOTDIR) is definite, not unsure: lexical comparison already covers it.
    """
    try:
        fst = os.stat(folder)
    except (FileNotFoundError, NotADirectoryError):
        return False
    except OSError:
        return None
    if not stat.S_ISDIR(fst.st_mode):
        return False
    fkeys = physical_file_keys(folder, fst)
    if not fkeys:
        return None
    try:
        cur = os.path.abspath(os.fspath(path))
    except (TypeError, ValueError):
        return None
    unsure = False
    while True:
        st = None
        try:
            st = os.stat(cur)
        except (FileNotFoundError, NotADirectoryError):
            pass
        except OSError:
            unsure = True
        if st is not None and stat.S_ISDIR(st.st_mode):
            if physical_file_keys(cur, st) & fkeys:
                return True
        parent = os.path.dirname(cur)
        if parent == cur:  # filesystem root
            return None if unsure else False
        cur = parent


def path_inside(path, folder):
    """True when `path` is `folder` itself or lives under it (separator-aware).

    Both sides go through norm_path_key (local Windows admin shares mapped to
    their drive form, realpath + NFC + casefold), so a reference/quarantine/
    source folder spelled with different case, NFD bytes, through a symlink or
    via `\\\\localhost\\C$`/127.0.0.1 still protects what is under it. When the
    lexical keys differ, the directory identity is compared up the parent chain
    of `path` (dev+ino / canonical realpath), so another UNC hostname/IP spelling
    of the same folder or a bind mount still counts as inside. Fail-closed: a
    case variant counts as inside, and an identity lookup that cannot be
    verified counts as inside rather than risk touching a protected file."""
    p = norm_path_key(path)
    f = norm_path_key(folder)
    if p == f:
        return True
    base = f.rstrip(os.sep)
    if not base:  # `folder` is a filesystem root (POSIX "/"): every absolute path is inside
        return p.startswith(os.sep)
    if p.startswith(base + os.sep):
        return True
    ident = _inside_by_dir_identity(path, folder)
    return True if ident is None else ident


def refuse_if_photos_library(*paths, what="path"):
    """Exit with code 1 and a clear message if ANY path is inside a *.photoslibrary bundle.
    Call it for every source, destination, backup and quarantine folder BEFORE touching anything."""
    import sys
    for p in paths:
        hit = photos_library_hit(p)
        if hit:
            sys.stderr.write("REFUSED: %s is inside a Photos library (*.photoslibrary), which is "
                             "managed by Photos.app and is never modified: %s\n" % (what, p))
            sys.exit(1)


# ------------------------------------------------------------ link / junction / loop policy (DEDUP-PATH-ALIAS)
IO_REPARSE_TAG_MOUNT_POINT = 0xA0000003  # Windows directory junction (mount point reparse tag)


def link_kind(st):
    """'symlink' or 'junction' when an lstat result is a link the walk must not
    follow, else ''.

    On Windows a directory junction returns S_ISLNK=False and os.path.islink=False;
    it is a reparse point with st_reparse_tag == IO_REPARSE_TAG_MOUNT_POINT, so
    os.walk descends into it (and follows a `sub -> ..` junction forever). Cloud
    placeholders (OneDrive / iCloud Files On-Demand) are reparse points with OTHER
    tags: they are deliberately NOT links here, so the placeholder gate (P1) still
    sees them instead of silently dropping a capture member.
    """
    try:
        mode = getattr(st, "st_mode", 0) or 0
        if stat.S_ISLNK(mode):
            return "symlink"
        if (getattr(st, "st_reparse_tag", 0) or 0) == IO_REPARSE_TAG_MOUNT_POINT:
            return "junction"
    except (AttributeError, OSError, TypeError, ValueError):
        pass
    return ""


def link_kind_at(path):
    """link_kind(os.lstat(path)), or '' when the path cannot be lstat'ed."""
    try:
        return link_kind(os.lstat(path))
    except OSError:
        return ""


def refuse_link_root(root, what="scan root"):
    """Refuse a symlink or Windows junction as a scan root (never followed)."""
    kind = link_kind_at(root)
    if kind:
        sys.exit("REFUSED: %s is a %s (never followed: pass the target folder instead): %s"
                 % (what, kind, os.path.abspath(root)))


def dir_identity(path, st=None):
    """Identity of one directory for walk loop/bind-alias protection.

    Uses (st_dev, st_ino) from lstat when the filesystem reports a non-zero inode;
    falls back to the normalized realpath otherwise (old Windows file ids). The
    stored device keeps a bind mount/junction alias of the same directory equal to
    its target only when the OS reports the same identity, which is exactly what
    the loop guard needs: a re-visited directory is never descended into twice.
    """
    try:
        st = os.lstat(path) if st is None else st
    except OSError:
        return None
    ino = getattr(st, "st_ino", 0) or 0
    dev = getattr(st, "st_dev", 0) or 0
    if ino:
        return ("dev_ino", dev, ino)
    try:
        return ("real", os.path.normcase(os.path.realpath(path)))
    except OSError:
        return None


def walk_dirs(root, skip_dir=None, on_prune=None, sort_key=None):
    """os.walk(root, followlinks=False) under the repository link policy.

    - Symlinks and Windows directory junctions/mount-point reparse points are
      never descended into. `skip_dir(name, full)` runs first for the caller's
      own filters; a directory named exactly `media-repair-backup` (the
      replace_original.py backup folder) is always skipped first, like the
      link policy; `on_prune(full, kind)` reports a pruned entry (`kind` is
      'symlink', 'junction' or 'loop').
    - Every directory identity (st_dev, st_ino; realpath fallback) is visited
      at most once per generator call, so a junction/bind-mount loop or an
      in-tree directory alias cannot multiply the walk without bound.
    - Yields (dirpath, dirnames, filenames) with dirnames already filtered;
      mutating the yielded dirnames list further is safe (os.walk contract).
    """
    visited = set()
    rid = dir_identity(root)
    if rid is not None:
        visited.add(rid)
    key = sort_key or (lambda x: x)
    for d, dirs, files in os.walk(root, topdown=True, followlinks=False):
        kept = []
        for name in sorted(dirs, key=key):
            full = os.path.join(d, name)
            if name == REPAIR_BACKUP_DIR:
                continue
            if skip_dir is not None and skip_dir(name, full):
                continue
            try:
                st = os.lstat(full)
            except OSError:
                continue
            kind = link_kind(st)
            if kind:
                if on_prune is not None:
                    on_prune(full, kind)
                continue
            ident = dir_identity(full, st)
            if ident is None:
                continue
            if ident in visited:
                if on_prune is not None:
                    on_prune(full, "loop")
                continue
            visited.add(ident)
            kept.append(name)
        dirs[:] = kept
        yield d, dirs, files


def _windows_local_admin_path(p):
    r"""Map a local Windows admin-share path to its local drive form, else p.

    `\\localhost\C$\dir` (or the machine's own hostname / 127.0.0.1) is the
    local C: volume: canonicalizing it makes `os.path.realpath` / identity keys
    agree with `C:\dir` even on Pythons whose realpath keeps the UNC prefix.
    No-op on POSIX and on remote shares.
    """
    if os.name != "nt":
        return p
    try:
        s = os.fspath(p)
    except TypeError:
        return p
    raw = s
    if raw.startswith("\\\\?\\UNC\\"):
        raw = "\\\\" + raw[8:]
    elif raw.startswith("\\\\?\\"):
        raw = raw[4:]
    if not raw.startswith("\\\\"):
        return raw
    parts = raw[2:].split("\\", 2)
    if len(parts) < 2:
        return s
    host = parts[0].lower()
    local = {"localhost", "127.0.0.1", ".", (os.environ.get("COMPUTERNAME") or "").lower()}
    share = parts[1]
    if host in local and len(share) == 2 and share[1] == "$" and share[0].isalpha():
        rest = parts[2] if len(parts) > 2 else ""
        return share[0].upper() + ":\\" + rest
    return s


def physical_file_keys(path, st=None):
    """Comparison keys that identify the physical file at `path`.

    The key set is empty when `path` cannot be stat'ed. Otherwise it contains
    ("dev_ino", st_dev, st_ino) when the filesystem reports a non-zero inode
    (hard links, junction paths and POSIX bind mounts all share it) and
    ("real", normcase(realpath)) as the fallback/complement: it catches aliases
    whose st_dev differs (Windows admin share/subst, older Python junction
    realpath) without case-folding case-sensitive POSIX paths. Two paths are
    the same physical file iff their key sets intersect.
    """
    try:
        st = os.stat(path) if st is None else st
    except OSError:
        return set()
    keys = set()
    ino = getattr(st, "st_ino", 0) or 0
    if ino:
        keys.add(("dev_ino", getattr(st, "st_dev", 0) or 0, ino))
    try:
        rp = os.path.realpath(_windows_local_admin_path(path))
        keys.add(("real", os.path.normcase(_windows_local_admin_path(rp))))
    except OSError:
        pass
    return keys


def same_physical_file(a, b):
    """True when paths `a` and `b` name the same physical file (identity keys
    intersect). False when either cannot be stat'ed."""
    ka = physical_file_keys(a)
    return bool(ka and ka & physical_file_keys(b))


# --------------------------------------------------------------------- exiftool
# SEC-CORE-01 (#390): POSIX passes paths directly as argv entries, never through
# a `-@` argfile. ExifTool reads each argfile line as a separate argument, so a
# filename containing a newline split into options: a folder with `ok.jpg` and
# `ok.jpg\n-overwrite_original\n-artist=HACKED.jpg` made a read-only scan run
# exiftool in write mode and rewrite metadata of every file in the same chunk.
# Direct argv has no line syntax to inject into. A relative path starting with
# "-" would still be taken as an option, so it is anchored to an absolute path.
# `-charset filename=utf8` (already in the command) keeps non-ASCII names working
# on Windows/macOS. Windows keeps the UTF-8 argfile because ExifTool's Perl CLI
# cannot take non-ASCII file names on the command line; there CR/LF paths are
# refused outright (Win32 forbids them in file names) and a leading dash is
# already anchored, so an argfile line can never become an option. The batch
# keeps the command line bounded on every OS.
EXIFTOOL_ARGV_BATCH = 100  # max paths per exiftool process (argv, no argfile)


def _exiftool_path_arg(path):
    """One path for exiftool's argv that can never be parsed as an option.

    Only an argument starting with "-" is an option to exiftool, and no absolute
    path starts with it: a leading dash means a relative path, which is anchored
    with abspath. Newlines/CR need no escaping here: argv has no line protocol,
    the name is passed through as one argument.
    """
    p = os.fsdecode(os.fspath(path))
    if p.startswith("-"):
        p = os.path.abspath(p)
    return p


def _run_exiftool_batch(opts, part):
    """Run exiftool once for at most EXIFTOOL_ARGV_BATCH paths (bounded argv).

    POSIX: the paths are direct argv entries, so a newline in a name is just a
    character, never an option boundary. Windows: the Perl CLI cannot take UTF-8
    file names on the command line (the ExifTool manual recommends the UTF-8
    `-@` argfile there), so vetted paths go through it; a CR/LF path is refused
    (Win32 forbids those in file names), never written as an argfile line.
    exiftool -j always emits UTF-8: the decode is pinned so a native Windows
    locale (cp1252) cannot mojibake non-ASCII names/tags into misses.
    """
    if os.name != "nt":
        return subprocess.run(opts + part, capture_output=True, text=True,
                              encoding="utf-8", errors="replace")
    for p in part:
        if "\n" in p or "\r" in p:
            raise ValueError("exiftool_json: refusing a path containing a newline or "
                             "carriage return on Windows (SEC-CORE-01): %r" % (p,))
    with tempfile.NamedTemporaryFile("w", delete=False, suffix=".args",
                                     encoding="utf-8") as af:
        for p in part:
            af.write(p + "\n")
        argfile = af.name
    try:
        return subprocess.run(opts + ["-@", argfile], capture_output=True, text=True,
                              encoding="utf-8", errors="replace")
    finally:
        os.unlink(argfile)


def exiftool_json(paths, extra=None, chunk=500, on_chunk=None):
    """Read metadata for many files with as few exiftool runs as possible.
    Returns {abs_path: {group:tag: value}}.

    `chunk` is the number of paths per progress step; each step runs exiftool in
    direct-argv batches of at most EXIFTOOL_ARGV_BATCH paths (SEC-CORE-01: no
    `-@` argfile on POSIX, so a filename with a newline cannot inject options;
    Windows vets the argfile paths and refuses CR/LF).
    `on_chunk(done, total)` is an optional progress hook called on the caller
    thread after every chunk merges (done files of total): stderr-only use,
    must never mutate rows. Outputs are identical with or without it.
    """
    if not shutil.which("exiftool"):
        raise RuntimeError("exiftool not found (macOS/Linux: bash scripts/check_prereqs.sh;"
                           " native Windows without Git Bash/WSL: QUICKSTART-WINDOWS.md)")
    out = {}
    paths = [_exiftool_path_arg(p) for p in paths]
    opts = ["exiftool", "-j", "-G1", "-n", "-charset", "filename=utf8",
            "-api", "LargeFileSupport=1", "-q", "-q"] + list(extra or EXIF_TAGS)
    batch = max(1, min(EXIFTOOL_ARGV_BATCH, chunk))
    for i in range(0, len(paths), chunk):
        part = paths[i:i + chunk]
        for j in range(0, len(part), batch):
            proc = _run_exiftool_batch(opts, part[j:j + batch])
            try:
                rows = json.loads(proc.stdout) if proc.stdout.strip() else []
            except json.JSONDecodeError:
                rows = []
            for r in rows:
                out[os.path.abspath(r.get("SourceFile", ""))] = r
        if on_chunk is not None:
            on_chunk(min(i + chunk, len(paths)), len(paths))
    return out


# Explicit group priority for bare tag names (X05). exiftool emits the same value
# under different groups depending on its version (e.g. 13.25 reports a Matroska
# duration ONLY as text `Matroska:Duration`, newer versions also emit numeric
# `Info:Duration`), so scanning keys in row order is version-dependent. tag()
# resolves bare names through this table (callers may pass groups= to override).
# An entry ending in "*" matches a group prefix ("Track*" covers Track1, Track2,
# ...) resolved in sorted key order, so it stays deterministic. Order rationale
# (X07): "File" (the decoded/file-header size) beats EXIF dimensions, whose stale
# values survive edits; the signed "Composite" GPS value beats the unsigned "GPS"
# one (with -n the hemisphere sits in a separate Ref tag).
TAG_GROUPS = {
    "Duration": ("Info", "Matroska", "QuickTime", "Track*", "MPEG", "ASF", "RIFF", "File", "Composite"),
    "CreateDate": ("Keys", "QuickTime", "ItemList", "ExifIFD", "EXIF",
                   "XMP-xmp", "XMP-photoshop", "Composite"),
    "CreationDate": ("Keys", "QuickTime", "ItemList"),
    "DateTimeOriginal": ("ExifIFD", "EXIF", "XMP-exif", "IPTC", "Composite"),
    "MediaCreateDate": ("Track*", "QuickTime"),
    "TrackCreateDate": ("Track*", "QuickTime"),
    "ImageWidth": ("File", "ExifIFD", "EXIF", "IFD0", "PNG", "JFIF", "Track*", "Matroska",
                   "RIFF", "ASF", "Composite"),
    "ImageHeight": ("File", "ExifIFD", "EXIF", "IFD0", "PNG", "JFIF", "Track*", "Matroska",
                    "RIFF", "ASF", "Composite"),
    "SourceImageWidth": ("Track*", "QuickTime"),
    "SourceImageHeight": ("Track*", "QuickTime"),
    "ImageSize": ("Composite", "File"),
    "Rotation": ("Composite", "QuickTime", "EXIF"),
    "Orientation": ("EXIF", "ExifIFD", "IFD0", "Composite"),
    "Make": ("EXIF", "ExifIFD", "IFD0", "UserData"),
    "Model": ("EXIF", "ExifIFD", "IFD0", "UserData"),
    "LensModel": ("EXIF", "ExifIFD", "MakerNotes", "Composite"),
    "CompressorID": ("QuickTime", "Matroska", "Track*", "File"),
    "VideoCodec": ("QuickTime", "Matroska", "Track*", "File"),
    "FileType": ("File",),
    "BitsPerSample": ("EXIF", "ExifIFD", "PNG", "File", "Composite"),
    "GPSDateStamp": ("GPS", "EXIF", "ExifIFD", "Composite"),
    "GPSTimeStamp": ("GPS", "EXIF", "ExifIFD", "Composite"),
    "GPSLatitude": ("Composite", "GPS", "EXIF", "ExifIFD"),
    "GPSLongitude": ("Composite", "GPS", "EXIF", "ExifIFD"),
    "OffsetTimeOriginal": ("EXIF", "ExifIFD"),
    "OffsetTimeDigitized": ("EXIF", "ExifIFD"),
    "OffsetTime": ("EXIF", "ExifIFD"),
    "SubSecTimeOriginal": ("EXIF", "ExifIFD"),
    "ContentIdentifier": ("Keys", "MakerNotes"),
    "MediaGroupUUID": ("Keys", "MakerNotes"),
    "BurstUUID": ("Keys", "MakerNotes"),
    "RunTimeValue": ("Keys",),
    "RunTimeScale": ("Keys",),
    "HandlerDescription": ("QuickTime", "Matroska", "Track*", "File"),
    "FirmwareVersion": ("UserData", "QuickTime", "MakerNotes", "EXIF", "Composite"),
    "Encoder": ("QuickTime", "Matroska", "Track*", "EXIF", "File"),
    "Software": ("EXIF", "ExifIFD", "IFD0", "QuickTime", "Keys", "File"),
    "CompressorName": ("QuickTime", "File"),
}

_EMPTY_TAG_VALUES = (None, "", "0000:00:00 00:00:00")


def _tag_non_empty(value):
    return value not in _EMPTY_TAG_VALUES


def _bare_candidates(meta, name, groups):
    """Non-empty values for bare tag `name` in priority order: the `groups` in order
    (deterministic), then the unprefixed key, then a row-order scan (last resort
    for groups with no listed priority)."""
    for g in groups or ():
        if g.endswith("*"):
            prefix = g[:-1]
            for k in sorted(meta):
                grp, sep, base = k.partition(":")
                if sep and grp.startswith(prefix) and base == name and _tag_non_empty(meta[k]):
                    yield meta[k]
        else:
            v = meta.get(g + ":" + name)
            if _tag_non_empty(v):
                yield v
    v = meta.get(name)
    if _tag_non_empty(v):
        yield v
    for k, v in meta.items():
        if k.split(":", 1)[-1] == name and _tag_non_empty(v):
            yield v


_DURATION_HMS_RE = re.compile(r"^(?:(\d+):)?(\d{1,3}):(\d{1,2}(?:\.\d+)?)$")


def parse_duration(value):
    """Seconds from an exiftool Duration value, or None. Accepts a number, "8.02 s"
    and "[H:]MM:SS(.fffffffff)". Why: exiftool 13.25 (Debian stable) reports a
    Matroska file's duration ONLY as the tag string "00:00:08.021000000", even with
    -n; float() of it failed, the video got duration 0 and a true re-encode was
    classified "different" (media-dedup card D11)."""
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        v = float(value)
        return v if v > 0 and math.isfinite(v) else None
    t = str(value).strip()
    if t.lower().endswith(" s"):
        t = t[:-2].strip()
    try:
        v = float(t)
        return v if v > 0 and math.isfinite(v) else None
    except ValueError:
        pass
    m = _DURATION_HMS_RE.match(t)
    if not m:
        return None
    v = int(m.group(1) or 0) * 3600 + int(m.group(2)) * 60 + float(m.group(3))
    return v if v > 0 else None


def _to_number(value):
    """int/float from an exiftool value ("320" -> 320, "8.021" -> 8.021, "8.02 s" ->
    8.02), or None when unparsable. Zero is a valid result (Rotation 0)."""
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        v = float(value)
        return (int(v) if v.is_integer() else v) if math.isfinite(v) else None
    t = str(value).strip()
    if t.lower().endswith(" s"):
        t = t[:-2].strip()
    try:
        v = float(t)
    except ValueError:
        return None
    if not math.isfinite(v):
        return None
    return int(v) if v.is_integer() else v


def _coerce(value, kind):
    if kind == "str":
        return str(value)
    if kind == "num":
        return _to_number(value)
    if kind == "duration":
        return parse_duration(value)
    if kind == "datetime":
        return parse_dt(value)
    raise ValueError("kind must be one of str/num/duration/datetime, got %r" % (kind,))


def tag(meta, *names, groups=None, kind=None):
    """First non-empty value among tag names (with or without group prefix).

    A bare name resolves through an explicit group priority (the `groups` tuple,
    defaulting to TAG_GROUPS[name]) instead of exiftool's row order, so the same
    file gives the same value on exiftool 13.25 and 13.6x. Names that already
    carry a group ("ExifIFD:DateTimeOriginal") are exact lookups, tried first in
    argument order. A bare name without `groups` resolves through TAG_GROUPS[name]
    (explicit order), not exiftool's row order: where the old row scan depended
    on the exiftool version, this order is pinned - and it intentionally differs
    from the old scan on stale EXIF dimensions (File wins) and S/W GPS
    (signed Composite wins).

    kind=None returns the raw value; "str"/"num"/"duration" (seconds, float) /
    "datetime" (a parse_dt() tuple) return the parsed value, skipping values that
    do not parse (then trying the next name)."""
    if kind is not None and kind not in ("str", "num", "duration", "datetime"):
        raise ValueError("kind must be one of str/num/duration/datetime, got %r" % (kind,))
    for n in names:
        if ":" in n:
            cands = (meta.get(n),) if _tag_non_empty(meta.get(n)) else ()
        else:
            order = groups if groups is not None else TAG_GROUPS.get(n)
            if order:
                cands = _bare_candidates(meta, n, order)
            else:
                cands = (item for k, item in meta.items()
                         if k.split(":", 1)[-1] == n and _tag_non_empty(item))
        for v in cands:
            if kind is None:
                return v
            parsed = _coerce(v, kind)
            if parsed is not None:
                return parsed
    return None


# --------------------------------------------------------------------- dates
_DT_RE = re.compile(r"(\d{4})[:\-](\d{2})[:\-](\d{2})[ T](\d{2}):(\d{2}):(\d{2})(\.\d+)?"
                    r"\s*(Z|[+\-]\d{2}:?\d{2})?")


def parse_dt(value):
    """'2013:05:09 09:30:32.12-03:00' -> (naive datetime, tz-offset minutes or None, subsec str)."""
    if value is None:
        return None
    m = _DT_RE.search(str(value))
    if not m:
        return None
    y, mo, d, h, mi, s = (int(x) for x in m.groups()[:6])
    try:
        naive = dt.datetime(y, mo, d, h, mi, s)
    except ValueError:
        return None
    off = None
    if m.group(8):
        z = m.group(8)
        if z == "Z":
            off = 0
        else:
            sign = -1 if z[0] == "-" else 1
            z = z[1:].replace(":", "")
            off = sign * (int(z[:2]) * 60 + int(z[2:]))
    sub = (m.group(7) or "").lstrip(".")
    return naive, off, sub


_TZ_OFFSET_RE = re.compile(r"^([+-])(\d{1,2})(?::?(\d{2}))?$")


def _local_zoneinfo():
    """Best-effort IANA zone for the local clock, or None when no zone name
    is available (e.g. native Windows without tzdata).

    Order: TZ env var when it names an IANA zone, else the /etc/localtime
    symlink target under .../zoneinfo/, else /etc/timezone. Returning a
    ZoneInfo (not a fixed offset) keeps DST rules for every date.
    """
    if ZoneInfo is None:
        return None
    candidates = []
    tz_env = os.environ.get("TZ")
    if tz_env:
        key = tz_env.strip()
        if key.startswith(":"):
            key = key[1:]
        if key:
            candidates.append(key)
    else:
        try:
            target = os.path.realpath("/etc/localtime")
            marker = "/zoneinfo/"
            if marker in target:
                key = target.split(marker, 1)[1]
                candidates.append(key)
                for prefix in ("posix/", "right/"):
                    if key.startswith(prefix):
                        candidates.append(key[len(prefix):])
        except OSError:
            pass
        try:
            with open("/etc/timezone", encoding="utf-8") as fh:
                key = fh.read().strip()
            if key:
                candidates.append(key)
        except OSError:
            pass
    for key in candidates:
        try:
            return ZoneInfo(key)
        except Exception:  # invalid POSIX TZ string or no tzdb on this system
            continue
    return None


def tzinfo(name):
    """Resolve --tz names. UTC/Z/fixed offsets never need the tzdata database;
    IANA names still require it and fail with an actionable message.

    "local" resolves the system IANA zone (TZ, /etc/localtime, /etc/timezone)
    so DST is applied at the converted instant, like any other IANA zone.
    Only when no zone name is available (native Windows without tzdata) it
    falls back to the current fixed UTC offset, documented in date-sources.md.
    """
    if name in (None, "", "local"):
        local = _local_zoneinfo()
        if local is not None:
            return local
        return dt.datetime.now().astimezone().tzinfo
    raw = str(name).strip()
    if raw.upper() in ("UTC", "Z"):
        return dt.timezone.utc
    m = _TZ_OFFSET_RE.match(raw)
    if m:
        sign = -1 if m.group(1) == "-" else 1
        hours = int(m.group(2))
        minutes = int(m.group(3) or 0)
        if hours > 23 or minutes > 59:
            raise ValueError("invalid UTC offset %r (need +HH:MM within +/-23:59)" % (name,))
        return dt.timezone(dt.timedelta(hours=hours, minutes=minutes) * sign)
    if ZoneInfo is None:
        raise RuntimeError("zoneinfo not available (Python >= 3.9 required)")
    try:
        return ZoneInfo(raw)
    except Exception as exc:  # ZoneInfoNotFoundError: no system tz db / invalid key
        raise ValueError(
            "unknown time zone %r: IANA zone names need the tzdata database; "
            "install tzdata (e.g. apk add tzdata, apt-get install tzdata, "
            "pip install tzdata) or use UTC / a fixed offset like +03:00"
            % (name,)
        ) from exc


def normalize_tz_argv(argv):
    """Rewrite `--tz -03:00` as `--tz=-03:00` before argparse.

    argparse's negative-number matcher (Python 3.9-3.13) treats a colon-form
    offset like `-03:00` as an option-like token, so `--tz -03:00` fails with
    "expected one argument" on those versions (3.14 accepts it). Join only
    that exact pair (a negative fixed offset); another option such as
    `--tz --out` stays separate so it is never swallowed as the timezone
    value, `--tz=VALUE` is left untouched, and tokens after `--` are never
    rewritten. Returns a new list.
    """
    out = []
    i = 0
    n = len(argv)
    while i < n:
        tok = argv[i]
        if tok == "--":
            out.extend(argv[i:])
            break
        if tok == "--tz" and i + 1 < n:
            nxt = str(argv[i + 1])
            m = _TZ_OFFSET_RE.match(nxt)
            if m and m.group(1) == "-":
                out.append("--tz=" + nxt)
                i += 2
                continue
        out.append(tok)
        i += 1
    return out


def utc_to_local(naive_utc, tz):
    return naive_utc.replace(tzinfo=dt.timezone.utc).astimezone(tz).replace(tzinfo=None)


def is_bad_date(naive, now=None):
    if naive is None:
        return "missing"
    s = naive.strftime("%Y-%m-%d %H:%M:%S")
    if s in BAD_DATE_EXACT:
        return f"sentinel date {s}"
    if naive.year < 1901:
        return "year before 1901"
    if naive.year in (1900, 1901) and naive.month == 1 and naive.day == 1:
        return "sentinel date (1900/1901-01-01)"
    now = now or dt.datetime.now()
    if naive > now + dt.timedelta(days=2):
        return "date in the future"
    return None


# minimum plausible year by codec / container (digital capture cannot be older)
CODEC_FLOOR = {"vp09": 2013, "vp9": 2013, "av01": 2018, "av1": 2018, "hvc1": 2013, "hev1": 2013,
               "hevc": 2013, "avc1": 2003, "h264": 2003, "heic": 2015, "heif": 2015}


TRANSCODER_HINTS = ("google", "whatsapp", "telegram", "lavf", "handbrake", "ffmpeg", "youtube")


def is_transcoded(meta):
    """True when the file was re-encoded by a service/tool (codec says nothing about capture)."""
    for k in ("HandlerDescription", "Encoder", "Software", "CompressorName"):
        v = str(tag(meta, k) or "").lower()
        if any(h in v for h in TRANSCODER_HINTS):
            return True
    return False


def plausibility_floor(ext, meta):
    """Earliest year this file could have been captured (None if unknown)."""
    floors = []
    codec = str(tag(meta, "CompressorID", "VideoCodec") or "").lower()
    # the codec dates the ENCODING, not the capture: only trust it for camera-native files
    if codec in CODEC_FLOOR and not is_transcoded(meta):
        floors.append(CODEC_FLOOR[codec])
    if ext in CODEC_FLOOR:
        floors.append(CODEC_FLOOR[ext])
    w, h = tag(meta, "ImageWidth"), tag(meta, "ImageHeight")
    try:
        w, h = int(w), int(h)
        if ext in VIDEO_EXT and w * h >= 1920 * 1080:
            # landscape full HD: camcorders/action cams (~2005+); portrait full HD: phones (~2011+)
            floors.append(2011 if h > w else 2005)
    except (TypeError, ValueError):
        pass
    if tag(meta, "Make") and ext not in RAW_EXT:
        floors.append(1995)  # digital camera EXIF
    return max(floors) if floors else None


# filename patterns: (regex, has_time, is_utc, confidence, note) - first match wins.
# Digit runs are anchored with lookarounds so random numbers are not read as dates.
_Y = r"(?P<y>(?:19[89]|20[0-9])\d)"
_MO = r"(?P<m>0[1-9]|1[0-2])"
_D = r"(?P<d>0[1-9]|[12]\d|3[01])"
_H = r"(?P<H>[01]\d|2[0-3])"
_MI = r"(?P<M>[0-5]\d)"
_S = r"(?P<S>[0-5]\d)"
# Google Photos download names: `YYYYMMDD_HHMMSS_HEX8`, UTC. Re-downloads and duplicates add a
# prefix (`3_`, `Copy of 3_`, `Copy of Copy of 3_`) or suffixes (`(2)`, `(1)(2)`, `.1`); match the
# core anywhere in the stem, bounded by start/`_`/space before and end/`(n)`/`.n` after (the `.nsfw`
# marker is stripped first). `(?<![A-Za-z]_)` keeps `IMG_<date>_<time>_<hex8>`-style camera names out.
GOOGLE_NAME_NOTE = "Google Photos download name (UTC)"
FILENAME_PATTERNS = [
    (r"(?:^|(?<=[_ ]))(?<![A-Za-z]_)" + _Y + _MO + _D + "_" + _H + _MI + _S
     + r"_[0-9A-F]{8}(?:\s?\(\d+\)|\.\d+)*$",
     True, True, "medium", GOOGLE_NAME_NOTE),
    (r"^PXL_" + _Y + _MO + _D + "_" + _H + _MI + _S + r"(?P<ms>\d{3})?",
     True, True, "medium", "Google Pixel name (UTC)"),
    (r"(?:IMG|VID|AUD|PTT|STK)-" + _Y + _MO + _D + r"-WA(?P<n>\d{4})", False, False,
     "medium", "WhatsApp: date the receiving phone saved it, no time; WA counter orders the day"),
    (r"(?<!\d)" + _Y + _MO + _D + r"[-_ T]?" + _H + _MI + _S + r"(?P<ms>\d{3})?(?!\d)", True, False, "medium",
     "YYYYMMDD[_-]hhmmss in filename (camera/phone local time)"),
    (r"(?<!\d)" + _Y + r"[-_.]" + _MO + r"[-_.]" + _D + r"[-_ .T]" + _H + r"[-_.:h]?" + _MI
     + r"[-_.:m]?" + _S + r"(?!\d)", True, False, "medium",
     "YYYY-MM-DD hh.mm.ss style in filename (Dropbox/signal/screenshots, local time)"),
    (r"(?<!\d)" + _Y + r"[-_.]" + _MO + r"[-_.]" + _D + r" at " + _H + r"\." + _MI
     + r"\." + _S + r"(?!\d)", True, False, "medium",
     "YYYY-MM-DD at hh.mm.ss style in filename (macOS screenshots, local time)"),
    (r"(?<!\d)" + _Y + r"-" + _MO + r"-" + _D + r"(?!\d)", False, False, "low", "date only in filename"),
]

PT_MONTHS = {"janeiro": 1, "fevereiro": 2, "março": 3, "marco": 3, "abril": 4, "maio": 5,
             "junho": 6, "julho": 7, "agosto": 8, "setembro": 9, "outubro": 10,
             "novembro": 11, "dezembro": 12}
EN_MONTHS = {m.lower(): i for i, m in enumerate(
    ["January", "February", "March", "April", "May", "June", "July", "August", "September",
     "October", "November", "December"], 1)}


UNIX_NAME_RE = re.compile(r"(?:RPReplay_Final|^|[_\-])(?P<ts>1[0-9]{9})(?P<ms>[0-9]{3})?(?:$|[_\-. ])")


NSFW_MARKER = ".nsfw"  # written by media-sensitive: <stem>.nsfw.<ext>


def has_nsfw_marker(name):
    """True when a file name carries the media-sensitive marker (`x.nsfw.jpg`, `x.nsfw.jpg.json`)."""
    return NSFW_MARKER + "." in os.path.basename(name).lower()


def strip_nsfw_marker(name):
    """Remove the first `.nsfw` that precedes another dot (`x.nsfw.jpg` -> `x.jpg`)."""
    return re.sub(r"\.nsfw(?=\.)", "", name, count=1, flags=re.I)


# WhatsApp writes an EXIF DateTimeOriginal whose HH:MM is its own file counter (WA0012 -> 00:12)
# with :00 seconds; only the day is real (references/date-sources.md "WhatsApp invented time").
# WhatsApp videos write the same counter into QuickTime:CreateDate with :04 seconds,
# in local time (O18).
WA_INVENTED_FLAG = "wa_invented_time"
WA_NAME_RE = re.compile(r"(?<![A-Za-z])(?:IMG|VID)-" + _Y + _MO + _D + r"-WA(?P<n>\d{4})(?!\d)")

# Screen-recording filename tokens (shared by media-dedup/social_stamp.py and
# media-declutter): one source of truth, no per-skill copies.
SCREEN_RECORDING_NAME_TOKENS = (
    "screenrecord", "screen_record", "screen-recording", "screen recording",
    "rpreplay",
)


def screen_recording_name_token(name):
    """The screen-recording filename token found in `name` (lower-case), or None."""
    low = nfc(name or "").lower()
    for tok in SCREEN_RECORDING_NAME_TOKENS:
        if tok in low:
            return tok
    return None


def wa_counter_times(n):
    """(hour, minute) pairs the WhatsApp app derives from counter `n` (0..9999): the four digits
    read as HHMM (WA0012 -> 00:12, WA0130 -> 01:30). Invalid clock values (HH >= 24 or MM >= 60)
    give nothing. The "minutes since midnight" reading (WA0075 -> 01:15) is NOT used (user
    decision 2026-12-10): such a time is kept as a real time."""
    h, m = divmod(int(n), 100)
    return {(h, m)} if h < 24 and m < 60 else set()


def wa_invented(name, naive, subsec=""):
    """True when `naive` (an EXIF-style local time) is the time WhatsApp invented for file
    `name`: same day as the name, no sub-seconds, HH:MM in wa_counter_times(counter),
    and seconds == 0 (stills and videos) or seconds == 4 (videos only: QuickTime
    CreateDate written in local time with :04, O18). `subsec` is the fractional-seconds
    part parse_dt() splits off (EXIF SubSecTimeOriginal, fractional ISO offsets): any
    nonzero digit means a real capture, never invented."""
    m = WA_NAME_RE.search(os.path.splitext(strip_nsfw_marker(os.path.basename(name)))[0])
    if not m or naive is None:
        return False
    try:
        day = dt.date(int(m.group("y")), int(m.group("m")), int(m.group("d")))
    except ValueError:
        return False
    if naive.date() != day or naive.microsecond != 0:
        return False
    if any(d != "0" for d in re.sub(r"\D", "", str(subsec or ""))):
        return False
    if (naive.hour, naive.minute) not in wa_counter_times(m.group("n")):
        return False
    if naive.second == 0:
        return True
    if naive.second == 4:
        ext = os.path.splitext(strip_nsfw_marker(os.path.basename(name)))[1].lower().lstrip(".")
        return ext in VIDEO_EXT
    return False


def wa_takeout_renamed(media_path, meta):
    """True when Takeout renamed a WhatsApp file and the WA counter was lost (O19).

    Google Takeout renames some WhatsApp images to `<date>(<n>).jpg`: the name
    carries no WA counter, but the file keeps `Software=WhatsApp`, an invented
    `:00` capture time and no camera `Make`. The day is right, the time is
    invented: such files get the same U3 placeholder treatment. A real camera
    photo (a `Make`, or no WhatsApp `Software`) is never affected."""
    stem = os.path.splitext(strip_nsfw_marker(os.path.basename(media_path)))[0]
    if WA_NAME_RE.search(stem):
        return False  # the counter survived: the U3 rule handles it
    fn = date_from_filename(media_path)
    if not fn or fn[1]:
        return False  # no date in the name, or the name carries a time: only date-only
    # `<date>(<n>).jpg` names carry no clock (O19); timestamped names (camera/phone
    # local time, UTC download/Pixel names, organised YYYY-MM-DD_HHMMSS) keep theirs
    sw = str(tag(meta, "Software") or "")
    if "whatsapp" not in sw.lower():
        return False
    if tag(meta, "Make"):
        return False
    return True


def date_from_filename(name, tz=None):
    stem = os.path.splitext(strip_nsfw_marker(os.path.basename(name)))[0]
    # Unix timestamps in names (iOS screen recordings RPReplay_Final<unix>, many apps): UTC
    m = UNIX_NAME_RE.search(stem)
    if m and not re.search(r"(19|20)\d{6}[_\-]\d{6}", stem):
        ts = int(m.group("ts"))
        if 946684800 <= ts <= 4102444800:  # 2000..2100
            utc = dt.datetime.fromtimestamp(ts, dt.timezone.utc).replace(tzinfo=None)
            local = utc_to_local(utc, tz) if tz else utc
            return local, True, "medium", "Unix timestamp in filename (UTC converted to local)", None
    for rx, has_time, is_utc, conf, note in FILENAME_PATTERNS:
        m = re.search(rx, stem)
        if not m:
            continue
        g = m.groupdict()
        try:
            if has_time:
                d = dt.datetime(int(g["y"]), int(g["m"]), int(g["d"]),
                                int(g["H"]), int(g["M"]), int(g["S"]))
            else:
                d = dt.datetime(int(g["y"]), int(g["m"]), int(g["d"]))
        except ValueError:
            continue
        if is_utc and tz:
            d = utc_to_local(d, tz)
        return d, has_time, conf, note, g.get("n") or g.get("ms")
    return None


def date_from_folder(path):
    """Apple Photos 'Moments' folders: 'Lisboa, 3 de junho de 2015' / 'May 9, 2013'."""
    folder = unicodedata.normalize("NFC", os.path.basename(os.path.dirname(path))).lower()
    m = re.search(r"(\d{1,2}) de ([a-zç]+) de (\d{4})", folder)
    if m and m.group(2) in PT_MONTHS:
        try:
            return dt.datetime(int(m.group(3)), PT_MONTHS[m.group(2)], int(m.group(1)))
        except ValueError:
            return None
    m = re.search(r"([a-z]+) (\d{1,2}), (\d{4})", folder)
    if m and m.group(1) in EN_MONTHS:
        try:
            return dt.datetime(int(m.group(3)), EN_MONTHS[m.group(1)], int(m.group(2)))
        except ValueError:
            return None
    return None


# --------------------------------------------------------------------- Takeout
def takeout_json_for(media_path, siblings):
    """Find the Google Takeout sidecar that belongs to THIS file (never a related one).

    Mirrors GooglePhotosTakeoutHelper / Neo "own sidecar" strategies:
      name.ext.supplemental-metadata.json (current exports) and name.ext.json (older)
      bracket swap   image(1).jpg -> image.jpg(1).json / image.jpg.supplemental-metadata(1).json
      space counters image (1).jpg <-> image.jpg.supplemental-metadata (1).json (both spellings match)
      truncation     sidecar names cut at 51 chars (e.g. .supplemental-met.json, .suppl.json)
      no extension   name.json for files uploaded without one
      Pixel motion   PXL_x.MP.jpg -> PXL_x.MP.json
    Heuristic matches (-edited copies, other extension) are NOT returned: a related
    photo's date must not be applied to this file (GPTH Neo issue #139).

    A space counter in the MEDIA name (`IMG (2).jpg`) is usually literal (Windows),
    not a Takeout duplicate: only the same spacing is tried, never the other one.
    Matching is by file name; when the sidecar FILE name carries no usable name (cut
    past recognition), use takeout_title_matches on read_takeout_title instead.

    Implemented via the D14 precomputed matcher below (counter-spacing unification,
    truncation with dup-counter guards); whenever the pre-D14 matcher returned a
    file, this returns the same file - the extra spellings only fire on old misses.
    """
    return takeout_json_for_precomputed(media_path, takeout_precompute(siblings))


def read_takeout_time(json_path):
    """Capture time of one Takeout sidecar, or None. Never raises.

    A cloud placeholder is never read (touching one would trigger the
    download): it reports None, like a missing sidecar. Most callers go
    through the `no_read` set of `build_units`; this guard covers the calls
    that name a sidecar path directly (dedup keeper scoring, organize
    dates), where no gate stands between the reader and the JSON."""
    if json_path is not None and _is_placeholder_json(json_path):
        return None
    try:
        with open(json_path, encoding="utf-8") as f:
            data = json.load(f)
        ts = int(data["photoTakenTime"]["timestamp"])
        if ts <= 0:
            return None
        return dt.datetime.fromtimestamp(ts, dt.timezone.utc).replace(tzinfo=None)
    except (OSError, KeyError, ValueError, TypeError, json.JSONDecodeError,
            RecursionError, MemoryError):
        return None


# --------------------------------------- Takeout cross-part matcher (D14, #71) --
# Shared with media-dedup (scan.py): folded index + claim resolution + `title`
# fallback for sidecars whose FILE name carries no usable name, and the
# album-relative key that joins sibling Takeout parts. Behaviour is pinned by
# plugins/media-dedup/tests/run_tests.py (D14 cases); the organize-side exact
# matcher above (takeout_json_exact / claim_cross_part_takeouts) is untouched.
TAKEOUT_ROOT_RE = re.compile(r"^takeout(\s*\(\d+\))?$", re.I)


def takeout_album_key(dirpath):
    """Album-relative key shared by sibling Takeout parts: the path below the nearest
    real `Takeout` / `Takeout (N)` export root, so `Takeout/Google Fotos/Album` and
    `Takeout (1)/Google Fotos/Album` share `('google fotos', 'album')`. Only an
    exact root name counts: an album merely starting with `takeout`
    (e.g. `Takeout pizza`) is an album, and a folder like `takeout-old` is not a
    Takeout tree. The nearest match wins so an outer `TakeoutBackup/` ancestor
    cannot split sibling parts. () for files directly under a root (all roots
    share it). None outside a Takeout tree: only Takeout parts ever match across
    folders."""
    parts = [nfc(p).lower() for p in os.path.abspath(dirpath).split(os.sep)]
    for i in range(len(parts) - 1, -1, -1):
        if TAKEOUT_ROOT_RE.match(parts[i]):
            return tuple(parts[i + 1:])
    return None


_TAKEOUT_COUNTER_RE = re.compile(r"^(?P<prefix>.*?)(?P<counter>\s*\(\d+\))?$")


def _split_takeout_counter(stem):
    """`'IMG_A (1)'` -> `('IMG_A', ' (1)')`; `'IMG_A'` -> `('IMG_A', '')`."""
    m = _TAKEOUT_COUNTER_RE.match(stem)
    if not m:  # unreachable: every group is optional, but keep ty happy
        return stem, ""
    return m.group("prefix"), (m.group("counter") or "")


@functools.lru_cache(maxsize=65536)
def _takeout_fold(name):
    """NFC lower-case with the ` (1)` / `(1)` counter spellings unified: Google writes
    both, and zips disagree on the space. Only whitespace directly before a
    parenthesized counter `(digits)` is collapsed, so distinct names such as
    `Trip (Paris).jpg` and `Trip(Paris).jpg` stay distinct. Cached: cross-part
    matching folds every sidecar once per folder instead of once per needy file."""
    return re.sub(r"\s+(\(\d+\))", r"\1", nfc(name).lower())


def takeout_precompute(siblings):
    """Folded index over one folder's sidecar names, built once and reused for every
    media file in (and across parts into) that folder: `exact` maps the plain
    lower-cased name to its file, `folded` maps the counter-spacing-unified name
    to every file spelling it (both `(1)` twins stay visible), `stems` maps each
    folded `.json` stem back to its folded name for the truncation search."""
    exact = {}
    folded = {}
    for s in sorted(siblings):
        if not s.lower().endswith(".json"):
            continue
        exact.setdefault(nfc(s).lower(), s)
        folded.setdefault(_takeout_fold(s), []).append(s)
    stems = {flow[:-5]: flow for flow in folded}
    return (exact, folded, stems)


def takeout_json_for_precomputed(media_path, pre, skip=()):
    """takeout_json_for against a takeout_precompute index; `skip` holds sidecar
    basenames already claimed elsewhere, so cross-part matching never reuses them.
    The truncation search enumerates prefixes of each target name (plus the counter
    twin) instead of scanning every sidecar per file: those stems are exactly the
    sidecars that can match, so needy x sidecars stays a dict-lookup loop."""
    exact, folded, stems = pre
    skip = set(skip)
    base = nfc(os.path.basename(media_path))
    stem, ext = os.path.splitext(base)
    prefix, counter = _split_takeout_counter(stem)
    core = prefix + ext
    space_counter = bool(counter) and counter.startswith(" ")
    if counter:
        dm = re.search(r"\d+", counter)
        digits = dm.group(0) if dm else ""
        # M2: a space counter in the media name is likely literal; reaching for
        # the other spelling attached another photo's date (round-2 fix).
        other = "" if space_counter else " (%s)" % digits
    else:
        other = ""
    # the pre-space-counter order is kept first: whenever the old matcher returned a
    # file, the new one returns the same file (extra spellings only fire on old misses)
    wanted = [f"{core}.supplemental-metadata{counter}.json", f"{core}{counter}.json",
              f"{base}.supplemental-metadata.json", f"{base}.json", f"{stem}.json"]
    if base.lower().endswith(".mp.jpg"):
        wanted.append(base[:-4] + ".json")
    for w in wanted:
        hit = exact.get(w.lower())
        if hit is not None and hit not in skip:
            return hit
    if counter and other:
        wanted += [f"{core}.supplemental-metadata{other}.json", f"{core}{other}.json",
                   f"{base}.supplemental-metadata{counter}.json",
                   f"{base}.supplemental-metadata{other}.json"]
    if not space_counter:
        # the fold pass unifies counter spacings; a space-counter media name must
        # not reach across to the other spelling (M2), its exact hits are above.
        for w in wanted:
            cands = folded.get(_takeout_fold(w))
            if cands:
                for c in cands:
                    if c not in skip:
                        return c
    # truncated sidecars: "<stem>.supplemental-metadata" or "<stem>" cut short (<= 51 chars total)
    # core targets strip a trailing counter spelling (dup counters); full-stem targets
    # cover real-name parens such as `Photo (2023).jpg`, whose `(2023)` also parses as
    # a counter but must be kept. Each target only matches stems carrying its own name
    # prefix, and a counter media only matches stems that kept its counter, so
    # `DUP(1).jpg` still cannot steal `DUP.jpg`'s sidecar.
    fold_counter = _takeout_fold(counter) if counter else ""
    targets = [(_takeout_fold(core + ".supplemental-metadata"), _takeout_fold(core) + ".", True),
               (_takeout_fold(core), _takeout_fold(core) + ".", True),
               (_takeout_fold(base + ".supplemental-metadata"), _takeout_fold(base) + ".", False),
               (_takeout_fold(base), _takeout_fold(base) + ".", False)]
    for full_target, need_prefix, strippable in targets:
        hit = None
        n = len(full_target)
        for k in range(n + 1):
            if counter and strippable:
                # a dup counter only matches stems that kept it (as the tail):
                # `DUP(1).jpg` cannot take `DUP.jpg`'s cut sidecar (H2).
                cands = [full_target[:k] + fold_counter]
            elif counter and fold_counter not in full_target[:k]:
                # full-stem targets keep real-name parens, but a cut that lost a
                # real dup counter belongs to the bare file, not to `(N)` (H2).
                continue
            else:
                cands = [full_target[:k]]
            for st in cands:
                flow = stems.get(st)
                if flow is None:
                    continue
                # the cut must keep the whole media name, or be a long (>= 40 chars) truncated name
                if st != full_target and \
                        (st.startswith(need_prefix) or (len(st) >= 40 and len(flow) >= 46)):
                    for orig in folded[flow]:
                        if orig in skip:
                            continue
                        if space_counter and counter.lower() not in nfc(orig).lower():
                            continue
                        cand = (flow, orig)
                        if hit is None or cand < hit:
                            hit = cand
        if hit is not None:
            return hit[1]
    return None


def takeout_resolve_claims(claims):
    """`{json name: [media paths]}` -> `{media path: json name}`: one sidecar attaches to
    one file. A json claimed by several files goes to the file it actually names
    (verified by re-matching, so a `X.jpg...(1).json` sidecar goes to `X(1).jpg`,
    never to the bare `X.jpg` whose `title` fallback also claimed it), else to
    nobody (P4: ambiguity attaches nothing). Only name claims belong here: title
    fallbacks are settled separately and never overrule a name match."""
    out = {}
    for tj, paths in claims.items():
        if len(paths) == 1:
            out[paths[0]] = tj
            continue
        # re-match with the same D14 matcher (takeout_json_for on the wip branch
        # is exactly this precomputed composition; the main-branch homonym kept
        # the older in-folder semantics and must not be used here).
        pre = takeout_precompute([tj])
        own = [p for p in paths
               if takeout_json_for_precomputed(p, pre) == tj]
        if len(own) == 1:
            out[own[0]] = tj
    return out


_TAKEOUT_JSON_MAX_BYTES = 1 << 20


def _is_placeholder_json(json_path):
    """True when a Takeout sidecar must not be read: a cloud placeholder.

    The scan's whole-unit gate runs later (and it works on capture units,
    not on raw JSON paths), but the sidecar reads below (`title_of`,
    `_same_bytes`, `sidecar_flags`, `resolve_capture` via `read_takeout_time`)
    all run BEFORE any gate. A placeholder JSON read here would trigger the
    cloud download during the claim phase, so any JSON that is a placeholder
    is skipped unread (title None / bytes unequal / presence-only score /
    no Takeout time). Fabricated stats in tests (Windows attributes on any
    OS) are honoured: only `st` is consulted, the path is never re-statted.
    """
    try:
        st = os.stat(json_path)
    except OSError:
        return False
    return is_placeholder(json_path, st)


def read_takeout_title(json_path):
    """The `title` field of a Takeout sidecar (the media file name it belongs to), or None
    when the file has none or is unreadable. Never raises. Files over 1 MiB are not
    parsed at all: real sidecars are ~1 KiB, anything bigger is not one.
    A cloud placeholder is never read (touching one would trigger the download):
    it reports None, like an unreadable sidecar. The scan's whole-unit gate runs
    later, but the claim phases that call this run BEFORE any gate."""
    try:
        if os.path.getsize(json_path) > _TAKEOUT_JSON_MAX_BYTES:
            return None
    except OSError:
        return None
    if _is_placeholder_json(json_path):
        return None
    try:
        with open(json_path, encoding="utf-8") as f:
            data = json.load(f)
        title = data.get("title") if isinstance(data, dict) else None
        return title if isinstance(title, str) and title.strip() else None
    except (OSError, ValueError, RecursionError, MemoryError):
        return None


def takeout_title_matches(media_basename, title):
    """True when a sidecar `title` names exactly this media file (counter spacing
    ` (1)` vs `(1)` unified, NFC, case-insensitive): the fallback when the sidecar FILE
    name carries no usable name."""
    if not title:
        return False
    return _takeout_fold(media_basename) == _takeout_fold(title)


# --------------------------------------- Takeout pairing verification (#595) ----
# A Takeout sidecar is only trusted when it plausibly belongs to the file. With a
# camera date (EXIF DateTimeOriginal / Apple Keys:CreationDate), the paired JSON's
# photoTakenTime must agree within 14 h (a UTC/local offset can be up to 14 h, so a
# larger gap is a contradiction). On a contradiction, the same folder's same
# base-name sidecars are searched for one that matches the camera instant within 1 s
# at a whole/half-hour offset, and the pairing is repaired (reported). Same-base-name
# families (counter variants) are judged as a group from their camera-dated files:
# without a camera date, counter pairing is only trusted when >= 5 camera-dated
# files agree >= 95%; otherwise the JSON is detached and the file goes to review
# instead of being dated by it. An untrusted JSON is never read for GPS/people or
# keeper scoring either: shared by organize (dates, JSON move) and dedup (keeper
# scoring, metadata hints, merge).
TAKEOUT_AGREE_TOL_S = 14 * 3600
TAKEOUT_REPAIR_TOL_S = 1
TAKEOUT_FAMILY_MIN_SAMPLES = 5
TAKEOUT_FAMILY_TRUST_RATE = 0.95
_TAKEOUT_COUNTER_TAIL_RE = re.compile(r"\s*\(\d+\)$")
_TAKEOUT_COUNTER_STEM_RE = re.compile(r"^(?P<core>.*?)(?:\s*\(\d+\))$")


def takeout_family_key(name):
    """Base-name family key shared by counter variants of one media name:
    `IMG(1).jpg`, `IMG.jpg.supplemental-metadata(2).json` and `IMG.jpg` all ->
    `img.jpg` (folded: NFC, lower case, counter spacing unified, counter and
    `.supplemental-metadata`/`.json` suffixes stripped)."""
    s = _takeout_fold(os.path.basename(name or ""))
    if s.endswith(".json"):
        s = s[:-5]
    s = _TAKEOUT_COUNTER_TAIL_RE.sub("", s)
    if s.endswith(".supplemental-metadata"):
        s = s[:-len(".supplemental-metadata")]
    s = _TAKEOUT_COUNTER_TAIL_RE.sub("", s)
    stem, ext = os.path.splitext(s)
    m = _TAKEOUT_COUNTER_STEM_RE.match(stem)
    if m:
        stem = m.group("core")
    return stem + ext


def camera_date(meta_row):
    """Local camera clock of one file from its metadata row (EXIF DateTimeOriginal
    or Apple Keys:CreationDate), else None. Never raises."""
    if not isinstance(meta_row, dict):
        return None
    for keys in (("ExifIFD:DateTimeOriginal", "DateTimeOriginal"),
                 ("Keys:CreationDate", "QuickTime:Keys:CreationDate")):
        r = parse_dt(tag(meta_row, *keys))
        if r and not is_bad_date(r[0]):
            return r[0]
    return None


def takeout_instant_matches(camera_dt, takeout_utc, tol_s=TAKEOUT_REPAIR_TOL_S):
    """True when a Takeout photoTakenTime equals the camera instant at a whole or
    half-hour UTC/local offset within +-14 h (tolerance `tol_s`, default 1 s)."""
    if camera_dt is None or takeout_utc is None:
        return False
    base = (camera_dt - takeout_utc).total_seconds()
    for k in range(-28, 29):
        if abs(base - k * 1800.0) <= tol_s:
            return True
    return False


def takeout_times_agree(camera_dt, takeout_utc):
    """None when one side is unknown; True when the camera clock and the paired
    photoTakenTime are within TAKEOUT_AGREE_TOL_S (14 h), else False."""
    if camera_dt is None or takeout_utc is None:
        return None
    return abs((camera_dt - takeout_utc).total_seconds()) <= TAKEOUT_AGREE_TOL_S


def _meta_row_for(meta, path):
    if not meta:
        return {}
    return meta.get(os.path.abspath(path)) or meta.get(path) or {}


def verify_takeout_pairings(units, meta, folder_jsons, organize=False):
    """Verify (and when possible repair) every unit's Takeout JSON pairing.

    `units`: dicts with `main` (organize) or `path` (dedup), optional `takeout`,
    organize `takeouts` {media path: json path}, dedup `sidecars` (JSON included).
    `meta`: {path: exiftool row}. `folder_jsons`: {folder: [json paths]} listing
    every JSON sidecar of each folder (needed for sibling search / unclaimed).
    `organize=True` updates `takeouts`/`takeout`; dedup updates `sidecars`/`takeout`.
    Every unit gets `takeout_verdict` {status: verified|repaired|untrusted|no_sidecar,
    json, reason}; an untrusted JSON is detached from the unit and its reason goes to
    `takeout_flags` (never read for date/GPS/people). Returns stats: counts plus
    `claimed` (final assigned JSON paths) and `dropped` [{path, reason, root}] for
    organize to move those JSONs to `ignored`.
    """
    stats = {"verified": 0, "repaired": 0, "untrusted": 0, "unclaimed_json": 0,
             "judged": 0, "agreed": 0, "json_total": 0, "claimed": set(), "dropped": []}
    units = list(units)
    fj = defaultdict(list)
    for d, paths in (folder_jsons or {}).items():
        seen = set()
        for p in paths or ():
            if p and p not in seen:
                seen.add(p)
                fj[d].append(p)
    jinfo = {}

    def json_meta(p):
        if p not in jinfo:
            title = read_takeout_title(p)
            fam = takeout_family_key(title) if title else takeout_family_key(os.path.basename(p))
            jinfo[p] = {"time": read_takeout_time(p), "family": fam}
        return jinfo[p]

    mains, cur_json, cameras, families = {}, {}, {}, {}
    for i, u in enumerate(units):
        main = u.get("main") or u.get("path")
        mains[i] = main
        folder = os.path.dirname(main)
        js = u.get("takeout")
        if not js:
            js = next((s for s in (u.get("sidecars") or [])
                       if str(s).lower().endswith(".json")), None)
        cur_json[i] = js
        if js:
            json_meta(js)
            if js not in fj[folder]:
                fj[folder].append(js)
        cameras[i] = camera_date(_meta_row_for(meta, main))
        families[i] = (folder, takeout_family_key(os.path.basename(main)))
    all_json = set()
    for d in fj:
        for p in fj[d]:
            json_meta(p)
            all_json.add(p)
    stats["json_total"] = len(all_json)
    # family agreement rate on the ORIGINAL counter pairing (the trust signal):
    # a fully shuffled family must stay untrusted even after its camera-dated
    # files are re-paired below.
    fam_stats = defaultdict(lambda: {"judged": 0, "agreed": 0, "media": 0, "jsons": 0})
    for i in range(len(units)):
        fs = fam_stats[families[i]]
        fs["media"] += 1
        js = cur_json[i]
        if js and cameras[i] is not None and jinfo[js]["time"] is not None:
            fs["judged"] += 1
            if takeout_times_agree(cameras[i], jinfo[js]["time"]):
                fs["agreed"] += 1
    json_fam_count = defaultdict(int)
    for d, paths in fj.items():
        for p in paths:
            json_fam_count[(d, jinfo[p]["family"])] += 1
    for key, fs in fam_stats.items():
        fs["jsons"] = json_fam_count.get(key, 0)
        stats["judged"] += fs["judged"]
        stats["agreed"] += fs["agreed"]
    protected = set()
    mismatched = {}
    for i in range(len(units)):
        js, cam = cur_json[i], cameras[i]
        if not js or cam is None or jinfo[js]["time"] is None:
            continue
        if takeout_times_agree(cam, jinfo[js]["time"]):
            protected.add(js)
        else:
            mismatched[i] = (cam, jinfo[js]["time"])
    proposals = {}
    for i in mismatched:
        cam = cameras[i]
        folder, fam = families[i]
        cands = []
        for jp in sorted(set(fj.get(folder, []))):
            if jp == cur_json[i] or jp in protected:
                continue
            ji = jinfo[jp]
            if ji["family"] != fam or ji["time"] is None:
                continue
            if takeout_instant_matches(cam, ji["time"]):
                cands.append(jp)
        if len(cands) == 1:
            proposals[i] = cands[0]
    by_target = defaultdict(list)
    for i, jp in proposals.items():
        by_target[jp].append(i)
    for jp, xs in list(by_target.items()):
        if len(xs) > 1:  # P4: two files match the same JSON -> ambiguous, no repair
            for i in xs:
                proposals.pop(i, None)
    final = dict(cur_json)
    for i, jp in proposals.items():
        final[i] = jp
    proposed_targets = {jp: i for i, jp in proposals.items()}
    stolen = set()
    for k in range(len(units)):
        jp = final[k]
        if jp and jp in proposed_targets and proposed_targets[jp] != k and k not in proposals:
            final[k] = None
            stolen.add(k)
    for i, u in enumerate(units):
        old_js = cur_json[i]
        new_js = final[i]
        cam = cameras[i]
        folder, fam = families[i]
        fs = fam_stats[families[i]]
        status, reason = "no_sidecar", None
        if i in stolen:
            status = "untrusted"
            reason = ("conflict: Takeout sidecar was re-paired to another file "
                      "(wrong counter pairing) - sidecar ignored")
        elif new_js:
            if proposals.get(i) == new_js and new_js != old_js:
                status = "repaired"
            elif cam is not None:
                tko = jinfo[new_js]["time"]
                if tko is not None and not takeout_times_agree(cam, tko):
                    status = "untrusted"
                    reason = ("conflict: Takeout sidecar photoTakenTime contradicts the camera "
                              "date by %.1f day(s) (wrong sidecar pairing?) - sidecar ignored"
                              % (abs((cam - tko).total_seconds()) / 86400.0))
                else:
                    status = "verified"
            else:
                shared = fs["media"] > 1 or fs["jsons"] > 1
                if not shared:
                    status = "verified"
                else:
                    judged = fs["judged"]
                    rate = (fs["agreed"] / float(judged)) if judged else 0.0
                    if judged >= TAKEOUT_FAMILY_MIN_SAMPLES and rate >= TAKEOUT_FAMILY_TRUST_RATE:
                        status = "verified"
                    else:
                        status = "untrusted"
                        if judged:
                            reason = ("uncorroborated: Takeout sidecar pairing in a shared "
                                      "base-name family is untrusted (%d%% agreement over %d "
                                      "camera-dated file(s)) - sidecar ignored, no date from it"
                                      % (round(rate * 100), judged))
                        else:
                            reason = ("uncorroborated: Takeout sidecar pairing in a shared "
                                      "base-name family is untrusted (no camera-dated file to "
                                      "judge it) - sidecar ignored, no date from it")
        if status == "untrusted" and reason is None:
            if i in mismatched:
                cam0, tko0 = mismatched[i]
                reason = ("conflict: Takeout sidecar photoTakenTime contradicts the camera date "
                          "by %.1f day(s) (wrong sidecar pairing?) - sidecar ignored"
                          % (abs((cam0 - tko0).total_seconds()) / 86400.0))
            else:
                reason = ("conflict: Takeout sidecar pairing failed verification - sidecar ignored")
        if status == "untrusted":
            stats["untrusted"] += 1
            new_js = None
            final[i] = None
        elif status == "verified":
            stats["verified"] += 1
        elif status == "repaired":
            stats["repaired"] += 1
        if organize:
            tk = dict(u.get("takeouts") or {})
            if new_js != old_js:
                for k in [k for k, v in tk.items() if v == old_js]:
                    tk.pop(k, None)
                if new_js:
                    tk[mains[i]] = new_js
                u["takeouts"] = tk
                u["takeout"] = new_js or next(
                    (tk[p] for p in u.get("members", []) if p in tk), None)
        else:
            sc = [s for s in (u.get("sidecars") or []) if s != old_js] if old_js \
                else list(u.get("sidecars") or [])
            if new_js and new_js not in sc:
                sc.append(new_js)
            u["sidecars"] = sc
            u["takeout"] = new_js
        u["takeout_verdict"] = {"status": status, "json": new_js, "reason": reason}
        if status == "untrusted" and reason:
            u["takeout_flags"] = [reason]
    assigned = {jp for jp in final.values() if jp}
    stats["claimed"] = assigned
    dropped = {}
    for i, u in enumerate(units):
        old = cur_json[i]
        if old and old not in assigned and old not in dropped:
            v = u.get("takeout_verdict") or {}
            if v.get("status") == "repaired":
                reason = "unclaimed Takeout json (no file claims it after re-pairing)"
            else:
                reason = "untrusted Takeout json: " + (v.get("reason") or "pairing failed verification")
            dropped[old] = {"path": old, "reason": reason, "root": u.get("root")}
    stats["dropped"] = list(dropped.values())
    stats["unclaimed"] = sorted(all_json - assigned)
    stats["unclaimed_json"] = len(stats["unclaimed"])
    return stats


# --------------------------------------------------------------------- resolution
_OFFSET_RE = re.compile(r"\s*([+\-])(\d{2}):?(\d{2})\s*")


def parse_offset(value):
    """'+01:00' / '-0330' -> minutes; None for blanks, malformed or implausible offsets."""
    m = _OFFSET_RE.fullmatch(str(value)) if value not in (None, "") else None
    if not m or int(m.group(3)) >= 60:
        return None
    mins = (int(m.group(2)) * 60 + int(m.group(3))) * (-1 if m.group(1) == "-" else 1)
    return mins if abs(mins) <= 14 * 60 and mins % 15 == 0 else None


def file_offset(meta):
    """The file's own UTC offset as (minutes, source) or (None, None).
    OffsetTimeOriginal > OffsetTimeDigitized > OffsetTime > Keys:CreationDate > in-file XMP.
    A literal "Z" in an OffsetTime* tag is offset +00:00 local (iOS writes it when the local
    zone is UTC+0, e.g. London/Lisbon in winter) - O16, date-sources.md."""
    for k in ("OffsetTimeOriginal", "OffsetTimeDigitized", "OffsetTime"):
        v = tag(meta, k)
        o = 0 if str(v or "").strip().upper() == "Z" else parse_offset(v)
        if o is not None:
            return o, k
    for keys, label in ((("Keys:CreationDate", "QuickTime:CreationDate", "ItemList:CreationDate"),
                         "Keys:CreationDate"),
                        (("XMP-exif:DateTimeOriginal", "XMP-xmp:CreateDate", "XMP-photoshop:DateCreated"),
                         "in-file XMP date")):
        r = parse_dt(tag(meta, *keys))
        if r and r[1] is not None and abs(r[1]) <= 14 * 60 and r[1] % 15 == 0:
            return r[1], label
    return None, None


def _tz_shaped(seconds, tol=90):
    """A whole quarter hour <= 14 h (+-tol): the signature of a UTC/local or zone mix-up."""
    s = abs(seconds)
    q = round(s / 900) * 900
    return 0 < q <= 14 * 3600 and abs(s - q) <= tol


def is_gopro(meta, path=""):
    """True when the file is a GoPro capture (#668): Make/Model/handler/firmware
    tags (GoPro writes Make/Model/FirmwareVersion into UserData and the handler
    as `GoPro AVC`/`GoPro H.265`) or a GoPro file name (GOPR*/GH*/GX*/GS*) -
    the name marker survives Takeout re-encodes that drop the camera Make."""
    meta = meta or {}
    for key in ("Make", "Model", "HandlerDescription", "Encoder", "FirmwareVersion",
                "Software"):
        val = tag(meta, key)
        if not val:
            continue
        sv = str(val).strip().lower()
        if "gopro" in sv:
            return True
        if key == "Model" and re.search(r"\bhero\d", sv):
            return True
        if key == "FirmwareVersion" and re.match(r"^(?:hd|h\d{2})[\.\d]", sv):
            return True
    if path:
        stem = os.path.splitext(strip_nsfw_marker(os.path.basename(str(path))))[0]
        stem = re.sub(r"^(?:copy of\s+)+", "", stem, flags=re.I).strip()
        stem = re.sub(r"\s*\(\d+\)$", "", stem)
        if re.match(r"^(?:gopr\d|g[hsx]\d)", stem, re.I):
            return True
    return False


def is_clock_reset_date(d, meta, path=""):
    """True when (y,m,d) is a camera factory-default reset date (#668).

    Any camera Make makes the listed default days suspect; a GoPro (tags or
    name) also covers the following days because the reset clock keeps
    running (multi-day reset sessions, e.g. 2009-01-03..08)."""
    if d is None:
        return False
    ymd = (d.year, d.month, d.day)
    if is_gopro(meta, path):
        if ymd in CLOCK_RESET_DAYS:
            return True
        return (d.year in GOPRO_RESET_YEARS and d.month == 1
                and 1 <= d.day <= 1 + GOPRO_RESET_AFTER_DAYS)
    return bool(tag(meta, "Make")) and ymd in CLOCK_RESET_DAYS


SIDECAR_OVERRIDE_LABEL = "media-organize approved override"


def _candidate_rejection(src, d, meta, floor, path="", approved_override=False):
    bad = is_bad_date(d)
    # #668: an override sidecar written by organize's --overrides persistence
    # carries our label; its user-approved date wins even inside a reset window.
    if not bad and is_clock_reset_date(d, meta, path) \
            and src not in ("filename", "folder name", "GPS time (UTC)") \
            and not (approved_override and src.startswith("sidecar ")):
        bad = "camera clock reset default date"
    if not bad and floor and d.year < floor:
        bad = f"before {floor}, impossible for this format/codec"
    return bad


# ORGANIZE-DATE-PRIORITY #676: a Keys:CreationDate conflict resolved by
# preferring Keys over QuickTime CreateDate carries this flag prefix; scan.py
# counts it for the summary (`date conflicts resolved: N (keys vs quicktime)`).
KEYS_QT_RESOLVED_PREFIX = "resolved: Keys:CreationDate preferred over QuickTime CreateDate"
# Title-collision split flags use this prefix (`title collisions split: N`).
TITLE_COLLISION_PREFIX = "title collision: Takeout title shared"

# O23 (issue #138): a solitary date-only filename never beats a minute-level
# consensus of >=2 independent sources. A filename date seen in bulk in this
# batch (mass forwarding, e.g. 2025-05-11 in thousands of Takeout-renamed
# WhatsApp files) loses weight as tie-breaker - detected by counting.
MASS_DUPLICATE_THRESHOLD = 100
O23_TOL_S = 60
O23_MIN_SOURCES = 2


def resolve_date(media_path, meta, sidecar_meta, takeout_utc, tz, video_utc=True,
                 filename_date_counts=None):
    """Return a dict: {datetime, subsec, source, confidence, flags[], candidates[]}.
    `datetime` is local wall-clock time of capture (naive).
    Origins (one vote per clock), offsets and Takeout semantics: references/date-sources.md.
    `filename_date_counts`: optional {YYYY-MM-DD: n} of date-only filename dates in
    this batch (O23, issue #138). A date seen in bulk (>= MASS_DUPLICATE_THRESHOLD
    files, e.g. a mass-forwarding date) loses weight as tie-breaker."""
    ext = os.path.splitext(media_path)[1].lower().lstrip(".")
    is_video = ext in VIDEO_EXT
    floor = plausibility_floor(ext, meta)
    cands = []
    flags = []

    def add(src, conf, d, sub="", note="", origin="", **extra):
        if d is None:
            return None
        cands.append(dict({"source": src, "confidence": conf, "datetime": d, "subsec": sub,
                           "note": note, "origin": origin}, **extra))
        return cands[-1]

    # ---- parse everything first: the offset and the Takeout meaning need the whole picture
    r_dto = parse_dt(tag(meta, "ExifIFD:DateTimeOriginal", "DateTimeOriginal"))
    r_keys = parse_dt(tag(meta, "Keys:CreationDate", "QuickTime:CreationDate", "ItemList:CreationDate"))
    r_cd = None if is_video else \
        parse_dt(tag(meta, "ExifIFD:CreateDate", "XMP-xmp:CreateDate", "XMP-photoshop:DateCreated"))
    r_qt = parse_dt(tag(meta, "QuickTime:CreateDate", "Track1:MediaCreateDate")) if is_video else None
    gps_utc = None
    gd, gt = tag(meta, "GPSDateStamp"), tag(meta, "GPSTimeStamp")
    if gd and gt:
        try:
            y, mo, d = (int(x) for x in str(gd).replace("-", ":").split(":")[:3])
            hh, mm, ss = (int(float(x)) for x in str(gt).split(":")[:3])
            gps_utc = dt.datetime(y, mo, d, hh, mm, ss)
        except (ValueError, TypeError):
            gps_utc = None

    # ---- offset for UTC sources: the file's own > reliable GPS-derived > --tz
    # ("Z" in an OffsetTime* tag is +00:00 local, see file_offset)
    off, off_src = file_offset(meta)
    z_offset = bool(off_src and off_src.startswith("OffsetTime")) and \
        str(tag(meta, off_src) or "").strip().upper() == "Z"
    if off is None and r_dto and gps_utc and \
            not _candidate_rejection("EXIF DateTimeOriginal", r_dto[0], meta, floor,
                                      media_path) and \
            not _candidate_rejection("GPS time (UTC)", gps_utc, meta, floor, media_path):
        delta = (r_dto[0] - gps_utc).total_seconds()
        q = round(delta / 900) * 900
        tz_at = gps_utc.replace(tzinfo=dt.timezone.utc).astimezone(tz).utcoffset()
        # 0 is only trusted where --tz is UTC too (some cameras keep their clock on UTC)
        if abs(q) <= 14 * 3600 and abs(delta - q) <= 90 and (q != 0 or tz_at == dt.timedelta(0)):
            off, off_src = int(q // 60), "GPS-derived"
    if off_src == "GPS-derived" and off is not None:
        # O21: a stale GPS stamp hours from the capture can still land within 90 s
        # of a quarter hour and yield a bogus offset. Corroborate with Takeout and
        # QuickTime when present: the offset must map at least one reading onto
        # the camera clock (real-UTC conversion), or a raw value must equal the
        # camera clock itself (wall-clock/device-local reading). Otherwise the GPS
        # stamp disagrees with an independent clock: ignore it (--tz instead), so a
        # Takeout time converted with a bogus offset can never win silently.
        _off = int(off)

        def _off_ok(utc_val, raw_val):
            conv = (utc_val + dt.timedelta(minutes=_off)
                    if utc_val is not None else None)
            return any(v is not None and r_dto
                       and abs((v - r_dto[0]).total_seconds()) <= 120
                       for v in (conv, raw_val))
        if ((takeout_utc is not None and not _off_ok(takeout_utc, takeout_utc))
                or (r_qt is not None and not _off_ok(r_qt[0], r_qt[0]))):
            flags.append(f"conflict: GPS-derived offset "
                         f"{'-' if _off < 0 else '+'}{abs(_off) // 60:02d}:{abs(_off) % 60:02d} "
                         f"disagrees with Takeout/QuickTime (stale GPS stamp?) - ignored")
            off, off_src = None, None
    assumed = off is None
    eff_tz = tz if assumed else dt.timezone(dt.timedelta(minutes=off))
    how = (f"--tz {getattr(tz, 'key', tz)} (assumed)" if assumed
           else f"offset {'-' if off < 0 else '+'}{abs(off) // 60:02d}:{abs(off) % 60:02d} from {off_src}")

    if z_offset:
        how += " (\"Z\" = +00:00 local, as iOS writes it)"
    # "Z" guard: camera clock minus GPS UTC = a whole (quarter) hour != 0 is evidence that the
    # clock is not on +00:00 local after all (e.g. a camera kept on UTC, or a wrong "Z"):
    # never silent - review with the reason (decided after A02c, O16 #97)
    if z_offset and r_dto and gps_utc and \
            not _candidate_rejection("EXIF DateTimeOriginal", r_dto[0], meta, floor,
                                      media_path) and \
            not _candidate_rejection("GPS time (UTC)", gps_utc, meta, floor, media_path):
        z_delta = (r_dto[0] - gps_utc).total_seconds()
        if _tz_shaped(z_delta):
            zm = int(round(z_delta / 900)) * 15
            flags.append(f"conflict: timezone? {off_src} is \"Z\" (+00:00 local), but camera clock "
                         f"minus GPS UTC = {'-' if zm < 0 else '+'}{abs(zm) // 60:02d}:{abs(zm) % 60:02d}"
                         f" - the camera clock may not be +00:00 local time")

    # ---- in-file times (camera clock / device clock)
    fn_local = date_from_filename(media_path)  # without tz conversion
    # a UTC-pattern name (Google download, Pixel PXL_, Unix timestamp) holds UTC: when the
    # QuickTime raw time equals it, the device wrote UTC (as the spec says) and the name was
    # derived from that same clock - never evidence that the device wrote local time, and not
    # an independent vote either. Only a local-time camera pattern can prove "device local".
    utc_name = bool(fn_local and fn_local[1] and "UTC" in fn_local[3])
    device_local = bool(r_qt and fn_local and fn_local[1] and not utc_name
                        and abs((r_qt[0] - fn_local[0]).total_seconds()) <= 2)
    name_from_qt = bool(r_qt and utc_name and abs((r_qt[0] - fn_local[0]).total_seconds()) <= 2)
    # WhatsApp videos write the counter into QuickTime:CreateDate as HH:MM with :04
    # seconds in LOCAL time (O18): never UTC-convert the raw value, so wa_invented
    # sees the counter and drops it. The invented value is not a camera clock, but it
    # anchors shifted-copy detection below (a whole-hour-shifted sidecar/Takeout copy
    # of it is a copy of the invented time, dropped with it).
    wa_qt_local = bool(is_video and r_qt and wa_invented(media_path, r_qt[0], r_qt[2]))
    qt_val = None
    if r_qt:
        if device_local:
            qt_val = ("QuickTime CreateDate (device wrote local time)", r_qt[0],
                      "raw value equals the camera filename time, so it is local, not UTC", False)
        elif wa_qt_local:
            qt_val = ("QuickTime CreateDate (WhatsApp invented time, local)", r_qt[0],
                      f"raw HH:MM equals the WA counter with :{r_qt[0].second:02d} seconds, "
                      "so it is local, not UTC", False)
        elif video_utc:
            qt_val = ("QuickTime CreateDate (UTC)", utc_to_local(r_qt[0], eff_tz),
                      f"UTC converted to local with {how}", assumed)
        else:
            qt_val = ("QuickTime CreateDate (as local)", r_qt[0], "", False)
    camera_clock = [x[0] for x in (r_dto, r_keys, r_cd) if x] + ([r_qt[0]] if device_local else [])
    in_file = [(x[0], "camera") for x in (r_dto, r_keys, r_cd) if x] + \
        ([(qt_val[1], "device-utc")] if qt_val else [])

    def same_as_in_file(d):
        return next((o for v, o in in_file if abs((v - d).total_seconds()) <= 120), None)

    # 1. Apple Photos / Lightroom XMP sidecar (user-adjusted date, local + offset)
    sidecar_approved = bool(sidecar_meta) and \
        str(tag(sidecar_meta, "XMP-xmp:Label") or "") == SIDECAR_OVERRIDE_LABEL
    for k in ("XMP-photoshop:DateCreated", "XMP-exif:DateTimeOriginal", "XMP-xmp:CreateDate"):
        r = parse_dt(sidecar_meta.get(k)) if sidecar_meta else None
        if r:
            add(f"sidecar {k}", "high", r[0], r[2], "local time from XMP sidecar",
                "sidecar", approved_override=sidecar_approved)
            break
    # 2. Google Takeout json: its meaning depends on the file's offset (date-sources.md)
    if takeout_utc:
        src, copy = "takeout photoTakenTime", " - Google's copy of the in-file time"
        if not assumed or not camera_clock:
            local = utc_to_local(takeout_utc, eff_tz)
            o = same_as_in_file(local)
            add(src, "high", local, "", f"real UTC converted to local with {how}" + (copy if o else ""),
                o or "cloud", dependent=(o == "camera"))
        else:
            as_utc = utc_to_local(takeout_utc, tz)
            o_wall, o_utc = same_as_in_file(takeout_utc), same_as_in_file(as_utc)
            if o_wall:
                add(src, "high", takeout_utc, "", "wall clock stored as UTC (the file has no offset)"
                    + copy, o_wall, dependent=(o_wall == "camera"))
            elif o_utc:
                add(src, "high", as_utc, "", f"real UTC converted to local with {how}" + copy,
                    o_utc, dependent=(o_utc == "camera"))
            else:
                # meaning unknown: never chosen while the camera clock is valid, never a vote;
                # the best guess stays on the camera clock (review). An exact quarter-hour
                # difference (+ JSON geo) would fit a trip abroad, but the zone cannot be checked
                # without a coordinates -> zone database: review, implied offset in the flag.
                c_amb = add(src, "high", takeout_utc, "", "the file has no offset: wall clock or UTC "
                            "unknown", "cloud", ambiguous=True, alt=as_utc)
                diff = (camera_clock[0] - takeout_utc).total_seconds()
                implied = ""
                if _tz_shaped(diff, tol=0):
                    m_ = int(round(diff / 60))
                    implied = (f"; camera clock - photoTakenTime = {'-' if m_ < 0 else '+'}"
                               f"{abs(m_) // 60:02d}:{abs(m_) % 60:02d} (a trip abroad? not verifiable)")
                # flagged after the WhatsApp step (a shifted copy of a WhatsApp time is settled there)
                c_amb["ambiguous_flag"] = (
                    f"conflict: Takeout photoTakenTime is ambiguous - the file has no UTC "
                    f"offset and neither reading matches the camera clock (wall clock "
                    f"{takeout_utc:%Y-%m-%d %H:%M}, UTC->local {as_utc:%Y-%m-%d %H:%M})" + implied)
    # 3. EXIF capture time (local)
    if r_dto:
        sub = str(tag(meta, "SubSecTimeOriginal") or r_dto[2] or "")
        add("EXIF DateTimeOriginal", "high", r_dto[0], sub,
            f"local time; {off_src} \"Z\" = +00:00" if z_offset else "", "camera", assumed_tz=False)
    # 4. Apple QuickTime Keys:CreationDate (local + offset)
    if r_keys:
        add("QuickTime Keys:CreationDate", "high", r_keys[0], r_keys[2], "local time with offset",
            "camera")
    # 5. EXIF/XMP CreateDate inside the file (same camera clock as DateTimeOriginal: same origin)
    if r_cd:
        add("embedded CreateDate", "medium", r_cd[0], r_cd[2], "", "camera", assumed_tz=False)
    # 6. QuickTime CreateDate (UTC by spec, but many phones write local time)
    if qt_val:
        add(qt_val[0], "medium", qt_val[1], r_qt[2] if r_qt else "", qt_val[2], "device-utc",
            assumed_tz=qt_val[3])
    # 7. filename (UTC patterns converted with the same offset as every other UTC source)
    fn = date_from_filename(media_path, eff_tz)
    if fn:
        d, has_time, conf, note, _ = fn
        fn_utc = "UTC" in note
        c = add("filename", conf if has_time else "low", d, "",
                note + (f" - converted with {how}" if fn_utc else ""), "filename",
                assumed_tz=fn_utc and assumed)
        if name_from_qt:  # same origin as the QuickTime candidate: one vote
            c.update(dependent=True, origin="device-utc")
    # 7b. GPS time (always UTC, set by satellites - a camera clock check)
    if gps_utc:
        if off_src == "GPS-derived":
            add("GPS time (UTC)", "medium", utc_to_local(gps_utc, eff_tz), "",
                "satellite time; the offset was derived from it, so it equals the camera clock",
                "camera", dependent=True)
        else:
            add("GPS time (UTC)", "medium", utc_to_local(gps_utc, eff_tz), "",
                f"satellite time converted to local with {how}", "gps", assumed_tz=assumed)
    # 8. folder name (date only)
    fd = date_from_folder(media_path)
    if fd:
        add("folder name", "low", fd, "", "date only (Apple Photos moment / album)", "folder")

    # WhatsApp names: the filename day is the anchor (date-sources.md "WhatsApp anchoring").
    # A sidecar/Takeout value equal to an in-file time shifted by whole hours (same mm:ss) is a
    # tz/DST-shifted COPY of it (Apple Photos re-reading the WhatsApp time), not a second clock.
    # Takeout-renamed files (O19: `<date>(<n>).jpg`, counter lost) anchor the same way: the
    # name still carries the right day, only the clock is invented.
    wa_renamed = wa_takeout_renamed(media_path, meta)
    wa_day = (fn_local[0].date() if fn_local and (fn_local[3].startswith("WhatsApp") or wa_renamed)
              else None)
    if wa_day:
        # the invented QuickTime value is dropped below, but it still anchors copy
        # detection: without it a shifted copy of the :04 time is never recognised.
        wa_qt_src = qt_val[0] if (wa_qt_local and qt_val) else None
        cam = [c for c in cands
               if (c["origin"] == "camera" or c["source"] == wa_qt_src) and not c.get("dependent")]
        for c in cands:
            if not c["source"].startswith(("sidecar", "takeout")) or c["origin"] == "camera":
                continue
            # an ambiguous Takeout value is tried with both readings (wall clock, UTC->local)
            hits = [(e, r, (r - e["datetime"]).total_seconds())
                    for r in [c["datetime"]] + ([c["alt"]] if c.get("alt") else []) for e in cam]
            hits = [x for x in hits if x[2] != 0 and x[2] % 3600 == 0 and abs(x[2]) <= 14 * 3600]
            if hits:  # prefer the 1 h reading (the DST class)
                e, reading, sec = min(hits, key=lambda x: abs(x[2]))
                h = int(sec // 3600)
                c.update(wa_copy_of=e["source"], wa_shift_h=h, wa_copy_dt=reading, origin="camera",
                         note=(c["note"] + " - " if c["note"] else "") +
                         f"WhatsApp: {e['source']} shifted by {h:+d} h (same mm:ss), a copy, not a clock")
    # WhatsApp names its files IMG-YYYYMMDD-WAnnnn and writes an EXIF time that is only the
    # counter (HH:MM == counter as HHMM, :00; videos: QuickTime with :04, local): drop
    # every in-file/sidecar/Takeout time that is that invented value, and every
    # whole-hour-shifted copy of it; a real time from any origin then wins as usual,
    # else the day is kept.
    wa_dropped = [c for c in cands if c["source"] not in ("filename", "folder name")
                  and wa_invented(media_path, c["datetime"], c.get("subsec"))]
    dropped_src = {c["source"] for c in wa_dropped}
    wa_dropped += [c for c in cands if c.get("wa_copy_of") in dropped_src and c not in wa_dropped]
    # Takeout-renamed WhatsApp files (O19): no WA counter in the name, but Software
    # says WhatsApp and there is no camera Make. The in-file :00 capture time (no
    # sub-seconds, same day as the name) is invented: drop it so a real time from
    # another origin wins, else the filename day is kept as a U3 placeholder.
    wa_renamed_dropped = []
    if wa_renamed and fn_local:
        wa_renamed_dropped = [
            c for c in cands
            if c["source"] not in ("filename", "folder name")
            and c["origin"] in ("camera", "device-utc")
            and c["datetime"].date() == fn_local[0].date()
            and c["datetime"].second == 0 and c["datetime"].microsecond == 0
            and not c.get("subsec")]
        wa_dropped += [c for c in wa_renamed_dropped if c not in wa_dropped]
        # shifted copies of a dropped renamed time (e.g. a sidecar holding the invented
        # time - 1 h across midnight, a different date so the day filter missed it) are
        # copies, not clocks: drop them like the WA-counter rule does above.
        dropped_src = {c["source"] for c in wa_dropped}
        wa_dropped += [c for c in cands if c.get("wa_copy_of") in dropped_src
                       and c not in wa_dropped]
    if wa_dropped:
        cands = [c for c in cands if c not in wa_dropped]

    def wa_settled(c):
        """a +-1 h copy of a real WhatsApp in-file time, on the filename day (the DST class)"""
        return bool(wa_day) and abs(c.get("wa_shift_h") or 0) == 1 and \
            c["wa_copy_dt"].date() == wa_day and \
            any(e["source"] == c["wa_copy_of"] and e["datetime"].date() == wa_day for e in cands)
    for c in cands:
        if c.get("ambiguous_flag") and not wa_settled(c):
            flags.append(c["ambiguous_flag"])
    for c in cands:
        c["rejected"] = _candidate_rejection(c["source"], c["datetime"], meta, floor,
                                              media_path,
                                              approved_override=bool(c.get("approved_override")))
        if c["rejected"]:
            flags.append(f"{c['source']}: {c['rejected']}")
    valid_all = [c for c in cands if not c["rejected"]]
    # #676: Keys:CreationDate (with an explicit offset) is the Apple capture
    # clock. When QuickTime:CreateDate disagrees beyond the 2 min tolerance and
    # the gap is NOT a whole/quarter-hour (UTC/local) offset, Keys wins: all
    # Track/Media dates read the same movie header clock, and a filename that
    # matches it was derived from that re-encode/share timestamp, so neither
    # may outvote Keys by consensus.
    keys_c = next((c for c in valid_all
                   if c["source"] == "QuickTime Keys:CreationDate"
                   and r_keys and r_keys[1] is not None), None)
    qt_c = next((c for c in valid_all
                 if c["origin"] == "device-utc"
                 and c["source"].startswith("QuickTime CreateDate")), None)
    keys_qt_resolved = False
    keys_qt_delta = 0.0
    if keys_c is not None and qt_c is not None:
        keys_qt_delta = abs((qt_c["datetime"] - keys_c["datetime"]).total_seconds())
        if keys_qt_delta > 120 and not _tz_shaped(keys_qt_delta):
            keys_qt_resolved = True

    def keys_clock(c):
        """True when candidate `c` is the Apple camera clock Keys describes
        (Keys itself, or EXIF/embedded sharing the same capture clock)."""
        return bool(keys_qt_resolved and keys_c is not None and c is not None
                    and c.get("origin") == "camera"
                    and abs((c["datetime"] - keys_c["datetime"]).total_seconds()) <= 120)
    # a dependent copy (or an ambiguous Takeout value) is chosen only when nothing else is valid
    chosen = next((c for c in valid_all if not c.get("dependent") and not c.get("ambiguous")), None) \
        or next(iter(valid_all), None)
    # consensus: if >=2 other ORIGINS agree (+-2 min) against the chosen one, follow them
    if chosen:
        valid = [c for c in valid_all if c["confidence"] in ("high", "medium")
                 and not c.get("dependent") and not c.get("ambiguous")]

        def agree(a, b):
            return abs((a["datetime"] - b["datetime"]).total_seconds()) <= 120

        def origins(group):
            return len({c["origin"] for c in group})
        mine = [c for c in valid if agree(c, chosen)]
        best = max(([c for c in valid if agree(c, o)] for o in valid), key=origins, default=[])
        # UTC values converted with the ASSUMED --tz cannot prove a tz-shaped difference
        tz_guess = bool(best) and all(c.get("assumed_tz") for c in best) and \
            not chosen.get("assumed_tz") and \
            _tz_shaped((best[0]["datetime"] - chosen["datetime"]).total_seconds())
        # #676: never let QuickTime/Track/Media (or a filename derived from
        # that re-encode timestamp) outvote Keys:CreationDate by consensus.
        qt_outvote = (keys_clock(chosen) and bool(best)
                      and agree(best[0], qt_c) and not agree(best[0], chosen))
        if origins(best) >= 2 and origins(best) > origins(mine) and not agree(best[0], chosen) \
                and not tz_guess and not qt_outvote:
            flags.append(f"corrected by consensus: {chosen['source']} said "
                         f"{chosen['datetime']:%Y-%m-%d %H:%M}, but "
                         + " + ".join(c["source"] for c in best)
                         + f" agree on {best[0]['datetime']:%Y-%m-%d %H:%M}")
            overridden = chosen
            chosen = dict(best[0], confidence="medium",
                          source=" + ".join(c["source"] for c in best))
            for c in cands:
                if agree(c, overridden):
                    c["overridden"] = True
        elif tz_guess and origins(best) >= 2 and origins(best) > origins(mine):
            flags.append(f"conflict: timezone? " + " + ".join(c["source"] for c in best)
                         + f" agree on {best[0]['datetime']:%Y-%m-%d %H:%M}, but only after a "
                         f"conversion with the assumed --tz (the file has no offset) - "
                         f"{chosen['source']} says {chosen['datetime']:%Y-%m-%d %H:%M}")
    # O23 (issue #138): a solitary date-only filename never beats a minute-level
    # consensus of >=2 independent SOURCES (EXIF, embedded, Takeout, QuickTime,
    # GPS). The classic origin-count misses EXIF == embedded == Takeout (one
    # camera clock + Google's copy of it) against a mass-forwarded filename
    # date (e.g. 2025-05-11 in thousands of Takeout-renamed WhatsApp files):
    # the filename is the WhatsApp/Takeout-renamed anchor and would win below,
    # sending ~26k files to review. Count distinct SOURCES here, not origins;
    # a GPS time derived from itself never counts (equal by construction).
    # A filename date seen in bulk in this batch loses weight (counted in
    # scan.py, passed as filename_date_counts): a mass-duplicated date is
    # itself a threat, so the correction also applies with no
    # WhatsApp/Takeout anchor and no filename chosen.
    o23_applied = False
    fn_weak = next((c for c in valid_all if c["source"] == "filename"
                    and c["confidence"] == "low"
                    and c["datetime"].time() == dt.time(0, 0)), None)
    if fn_weak and chosen:
        def o23_agree(a, b):
            return abs((a["datetime"] - b["datetime"]).total_seconds()) <= O23_TOL_S

        pool = [c for c in valid_all
                if c["confidence"] in ("high", "medium")
                and c["source"] not in ("filename", "folder name")
                and not c.get("ambiguous")
                and not (c.get("dependent") and c["source"].startswith("GPS"))]
        best_o23 = max(([c for c in pool if o23_agree(c, o)] for o in pool),
                       key=lambda g: len({x["source"] for x in g}), default=[])
        o23_srcs = {c["source"] for c in best_o23}
        far = bool(best_o23) and abs(
            (best_o23[0]["datetime"] - fn_weak["datetime"]).total_seconds()) > 86400
        if len(o23_srcs) >= O23_MIN_SOURCES and far and not o23_agree(best_o23[0], fn_weak):
            tz_guess_o23 = bool(best_o23) and all(c.get("assumed_tz") for c in best_o23) \
                and not fn_weak.get("assumed_tz") \
                and _tz_shaped((best_o23[0]["datetime"] - fn_weak["datetime"]).total_seconds())
            # never override a user-adjusted sidecar silently: it stays review
            sidecar_conflict = any(c["source"].startswith("sidecar")
                                   and not o23_agree(c, best_o23[0]) for c in pool)
            mass_n = (filename_date_counts or {}).get(fn_weak["datetime"].date().isoformat())
            mass = bool(mass_n and mass_n >= MASS_DUPLICATE_THRESHOLD)
            anchor_threat = (wa_day == fn_weak["datetime"].date()) or \
                (chosen and chosen["source"] == "filename") or mass
            if not tz_guess_o23 and not sidecar_conflict and anchor_threat:
                base = next((c for c in best_o23 if not c.get("dependent")), best_o23[0])
                o23_sources = " + ".join(c["source"] for c in best_o23)
                flags.append(f"corrected by consensus: {fn_weak['source']} said "
                             f"{fn_weak['datetime']:%Y-%m-%d %H:%M}, but "
                             + o23_sources
                             + f" agree on {base['datetime']:%Y-%m-%d %H:%M}")
                if mass:
                    flags.append(f"filename date {fn_weak['datetime'].date():%Y-%m-%d} "
                                 f"appears {mass_n} times in this batch "
                                 f"(mass-duplicated forwarding date?) - downweighted")
                for c in cands:
                    if c["source"] == "filename" and \
                            c["datetime"] == fn_weak["datetime"]:
                        c["overridden"] = True
                chosen = dict(base, confidence="medium", source=o23_sources)
                o23_applied = True
    # WhatsApp anchor: a date off the filename day is never chosen silently (midnight-crossing
    # sidecars, user-adjusted dates > 1 day away): review, best guess kept on the filename day
    # (O23 skips it: a minute-level consensus of >=2 sources beats the solitary filename).
    if wa_day and chosen and chosen["datetime"].date() != wa_day and not o23_applied:
        days = abs((chosen["datetime"].date() - wa_day).days)
        flags.append(f"conflict: WhatsApp name day {wa_day:%Y-%m-%d} is the anchor, but "
                     f"{chosen['source']} says {chosen['datetime']:%Y-%m-%d %H:%M} "
                     + (f"({days} days away)" if days > 1 else "(the day before/after)"))
        on_day = [c for c in valid_all if c["datetime"].date() == wa_day]
        guess = next((c for c in on_day if not c.get("dependent")), None) or next(iter(on_day), None)
        if guess:
            for c in cands:
                if c["source"] in chosen["source"].split(" + "):
                    c["overridden"] = True
            chosen = guess

    if keys_clock(chosen):
        # Camera clock (Keys, or EXIF sharing it) wins; record the resolved
        # conflict as informational (not a `conflict:` status flag; the row
        # still appears in review.csv through review_csv_rows).
        flags.append(
            f"{KEYS_QT_RESOLVED_PREFIX} {keys_c['datetime']:%Y-%m-%d %H:%M:%S} over "
            f"QuickTime CreateDate {qt_c['datetime']:%Y-%m-%d %H:%M:%S} "
            f"({keys_qt_delta / 3600.0:.1f} h apart, not a whole-hour offset; "
            "Track/Media share the QuickTime clock)")
        for c in cands:
            if c is qt_c:
                c["overridden"] = True

    def wa_pair(a, b):
        """a real WhatsApp in-file time and its +-1 h copy, both on the filename day: not a
        conflict (larger whole-hour shifts are the UTC/local mix-up and stay a conflict).
        O20: the copy rule settles against EVERY camera-origin tag carrying the same
        clock value (DateTimeOriginal, Keys:CreationDate, embedded CreateDate), not
        only the one the copy was recorded against. "Same clock" tolerates a small
        skew (+-2 min, as in same_as_in_file/agree): the tags are one clock read twice."""
        if (a.get("wa_copy_of") == b["source"] and wa_settled(a)) or \
                (b.get("wa_copy_of") == a["source"] and wa_settled(b)):
            return True
        for copy, other in ((a, b), (b, a)):
            if not copy.get("wa_copy_of") or not wa_settled(copy):
                continue
            if other.get("origin") != "camera":
                continue
            orig = next((e for e in cands if e["source"] == copy["wa_copy_of"]), None)
            if orig is not None and other is not orig and \
                    abs((other["datetime"] - orig["datetime"]).total_seconds()) <= 120:
                return True
        return False
    # cross-check: strongest valid vs others (> 1 day apart)
    if chosen:
        for c in cands:
            if c is chosen or c["rejected"] or c.get("overridden") or c["source"] in ("folder name",) \
                    or c["source"] in chosen["source"].split(" + ") or wa_pair(c, chosen):
                continue
            if keys_clock(chosen) and c is qt_c:
                continue  # resolved in favour of the Keys camera clock above
            delta = abs((c["datetime"] - chosen["datetime"]).total_seconds())
            hours = delta / 3600
            if 0.9 < hours <= 14.1 and abs(hours - round(hours)) * 3600 <= 90 \
                    and c["confidence"] != "low":
                flags.append(f"conflict: timezone? {c['source']} says {c['datetime']:%Y-%m-%d %H:%M} "
                             f"({round(hours)} h apart) - one of them is UTC treated as local or "
                             f"vice-versa")
            elif _tz_shaped(delta) and c["confidence"] != "low":
                # O21: a quarter-hour-shaped gap that is not a whole number of hours
                # (e.g. 10 h 15 min from a stale GPS-derived offset) is never chosen
                # silently either: only exact clock agreement is ok.
                hh, mm = divmod(int(round(delta / 60)), 60)
                flags.append(f"conflict: timezone? {c['source']} says {c['datetime']:%Y-%m-%d %H:%M} "
                             f"({hh} h {mm:02d} min apart) - one of them is UTC treated as local or "
                             f"vice-versa")
            elif delta > 86400 and c["confidence"] != "low":
                if chosen["source"].startswith("sidecar") and c["source"] != "filename":
                    # Apple Photos / Lightroom sidecars carry dates the user adjusted on purpose
                    flags.append(f"info: sidecar date differs from {c['source']} "
                                 f"({c['datetime']:%Y-%m-%d %H:%M}) - probably adjusted by the user")
                else:
                    flags.append(f"conflict: disagrees with {c['source']} ({c['datetime']:%Y-%m-%d %H:%M}) "
                                 f"by {delta / 86400:.1f} days")
    wa_flag = bool(chosen and chosen["source"] == "filename"
                   and not chosen_has_time(chosen)
                   and ((wa_dropped and WA_NAME_RE.search(os.path.basename(media_path)))
                        or (wa_renamed_dropped and wa_renamed)))
    if wa_flag:
        flags.append(WA_INVENTED_FLAG)
    status = "ok"
    uuid_name = re.fullmatch(r"[0-9A-Fa-f]{8}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{12}",
                             os.path.splitext(strip_nsfw_marker(os.path.basename(media_path)))[0])
    if chosen and is_transcoded(meta) and not tag(meta, "Make") and not date_from_filename(media_path) \
            and (uuid_name or chosen["source"].startswith("QuickTime")):
        flags.append("uncorroborated: re-encoded file, no camera data, no date in name - the "
                     "only date may have been invented by the service that re-encoded it")
    if chosen is None:
        status = "suspicious" if cands else "undated"
    elif wa_flag and not any(f.startswith(("uncorroborated", "conflict")) for f in flags):
        status = "ok"  # the real day, placeholder 000000 (U3): stays in the year folder
    elif chosen["confidence"] == "low" or not chosen_has_time(chosen) or \
            any(f.startswith(("uncorroborated", "conflict")) for f in flags):
        status = "low-confidence"
    return {"datetime": chosen["datetime"] if chosen else None,
            "subsec": chosen["subsec"] if chosen else "",
            "source": chosen["source"] if chosen else None,
            "confidence": chosen["confidence"] if chosen else None,
            "status": status, "flags": flags, "floor_year": floor,
            "wa_invented_time": wa_flag,
            "candidates": [{k: v.isoformat(sep=" ") if isinstance(v, dt.datetime) else v
                            for k, v in c.items()} for c in cands]}


def chosen_has_time(c):
    return c["source"] not in ("folder name",) and not (
        c["source"] == "filename" and c["datetime"].time() == dt.time(0, 0))


def nfc(s):
    return unicodedata.normalize("NFC", s)


# ---- capture units: one unit = one capture (references/grouping.md) ------------
# Shared by media-organize and media-sensitive (S08): scan.py renames / reports
# every file of a unit together, so a unit must hold exactly one capture: the
# photo/video itself plus the files that are provably *the same moment* (Live
# Photo motion part, RAW of a JPEG, edited render) and the sidecars that describe
# them. Sharing a file name is NOT evidence. Ambiguity -> separate units, never
# merge.
LIVE_STILL = {"jpg", "jpeg", "heic", "heif"}
LIVE_VIDEO = {"mov", "mp4"}
RENDITION = {"jpg", "jpeg", "heic", "heif", "tif", "tiff"}
LIVE_TOL = 2   # s, Live Photo still vs motion part (same capture clock)
LIVE_BEFORE = 6  # s, equal Live ID only: the motion part may START this long before the still
MOTION_MAX_S = 4.5  # s, Takeout Live/motion part without ContentIdentifier (same evidence as convert N4b)
RAW_TOL = 1    # s, RAW vs in-camera JPEG/HEIC (same shutter)
EDIT_TOL = 2   # s, edited render/copy vs original (renders keep the capture time)
EDITED_COPY_RE = re.compile(r"^(?P<core>.+?)-(?:edited|editado|editada)(?P<n>\s*\(\d+\))?$", re.I)
APPLE_EDIT_RE = re.compile(r"^img_e(\d+)$", re.I)

TAKEOUT_PART_RE = re.compile(r"^takeout(?:\s*\(\d+\)|-\d+|\s+\d{1,3})?$", re.I)


def album_key(dirpath, roots):
    """Album key shared by sibling Takeout parts: (export root, path below Takeout*).

    The export root is the folder that CONTAINS the `Takeout*` folder, so
    `parts/Takeout` + `parts/Takeout (1)` share `('parts', ('google fotos', 'album'))`
    but two different exports (`accA/Takeout` vs `accB/Takeout`) never match, even
    with Google's default album names. Only real Takeout root names match
    (`Takeout`, `Takeout (n)`, `Takeout-n`, `Takeout N` with N = 1-3 digits as
    macOS Archive Utility writes `Takeout 2`, `Takeout 3`; a 4-digit `Takeout 2019`
    is a user folder, never a part): a library that merely lives under e.g.
    `.../takeout_backup/...` is not a Takeout tree, and folders above the scan root
    never count. The `Takeout*` folder itself (no service child below it) is not
    a part either: only folders below it (service/album) ever match across
    folders. None outside a Takeout tree: only Takeout parts ever match across
    folders."""
    d = os.path.abspath(dirpath)
    for r in roots:
        r = os.path.abspath(r)
        if d == r or not d.startswith(r + os.sep):
            continue
        below = os.path.relpath(d, r).split(os.sep)
        for i, comp in enumerate(below):
            if TAKEOUT_PART_RE.match(nfc(comp)):
                if i + 1 >= len(below):
                    return None
                export = os.path.join(r, *below[:i]) if i else r
                return (nfc(export).lower(),
                        tuple(nfc(c).lower() for c in below[i + 1:]))
    return None

# Album-level sidecars Google Takeout writes next to the media (pt-BR / EN):
# they describe the album, not a photo, so they are never an orphan sidecar.
ALBUM_METADATA_NAMES = {"metadados.json", "metadata.json"}


def _ext(p):
    return os.path.splitext(p)[1].lower().lstrip(".")


def base_stem(p):
    """Lower-case NFC stem without the .nsfw marker: the key files of one capture share."""
    return nfc(os.path.splitext(strip_nsfw_marker(os.path.basename(p)))[0]).lower()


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
        dirs[d] = {"media": [(r, p) for r, p in items if _ext(p) in MEDIA_EXT],
                   "side": {os.path.basename(p): (r, p) for r, p in items
                            if _ext(p) in SIDECAR_EXT}}
        others += [(r, p, "not media") for r, p in items
                   if _ext(p) not in MEDIA_EXT and _ext(p) not in SIDECAR_EXT]
    return dirs, others


def evidence_times(p, meta, takeout_utc, tz):
    """Capture times written AT capture, for grouping only (never names, folders, XMP or
    QuickTime CreateDate, whose UTC/local meaning depends on the device).
    {"local": camera wall clock, "utc": own Takeout time, "mixed": local, else Takeout
    converted with --tz} - any of them None when unknown."""
    m = meta.get(os.path.abspath(p), {})
    vals = [tag(m, "ExifIFD:DateTimeOriginal", "DateTimeOriginal"),
            tag(m, "Keys:CreationDate", "QuickTime:CreationDate", "ItemList:CreationDate")]
    if _ext(p) not in VIDEO_EXT:
        vals.append(tag(m, "ExifIFD:CreateDate", "XMP-xmp:CreateDate", "XMP-photoshop:DateCreated"))
    local = None
    for v in vals:
        r = parse_dt(v)
        if r and not is_bad_date(r[0]):
            local = r[0]
            break
    utc = takeout_utc if takeout_utc and not is_bad_date(takeout_utc) else None
    return {"local": local, "utc": utc,
            "mixed": local or (utc_to_local(utc, tz) if utc else None)}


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


def times_agree(a, b, tol):
    d = _delta(a, b)
    return d is not None and d <= tol


def video_duration_s(m):
    """Video length in seconds from exiftool metadata, or None when unknown (never
    guessed). Explicit group order + typed parse (X05): numeric `Info:Duration` on
    newer exiftool and text `Matroska:Duration` ("00:00:08.021000000") on 13.25 give
    the same value."""
    return tag(m, "Duration", kind="duration")


def times_contradict(a, b, tol, tz_ok=False):
    """Both times known and incompatible. tz_ok: a whole quarter-hour offset <= 14 h is a
    UTC/local mix-up, not a different capture."""
    d = _delta(a, b)
    if d is None or d <= tol:
        return False
    return not (tz_ok and d <= 14 * 3600 + tol and abs(d - round(d / 900) * 900) <= tol)


def live_contradict(still, video):
    """Equal Live ID: the video may start up to LIVE_BEFORE s before the still (Apple records
    ~1.5 s before and ~1.5 s after the shutter; A02c showed real pairs starting 5 s
    before - Takeout json 1 s resolution plus independent clock rounding - so the
    window is 6 s, O22) but at most LIVE_TOL s after it. Else as
    times_contradict(tz_ok=True): a whole quarter-hour offset <= 14 h is a UTC/local mix-up."""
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
    return [(s, v) for s, v in pairs if not live_contradict(pool[s], pool[v])]


def _unique_pairs(cands):
    """Accept an edge only when both ends have exactly one candidate of this type."""
    n = defaultdict(int)
    for a, b in cands:
        n[a] += 1
        n[b] += 1
    return [(a, b) for a, b in cands if n[a] == 1 and n[b] == 1]


def main_order(a):
    """Main file of a unit: non-RAW still, then RAW, then video."""
    return (a["ext"] in VIDEO_EXT, a["ext"] in RAW_EXT, a["path"])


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
                if not (pool[s]["cid"] and pool[v]["cid"]) and times_agree(pool[s], pool[v], LIVE_TOL):
                    cand_live.add((s, v))
        for s in (i for i in xs if pool[i]["ext"] in LIVE_STILL):  # E1c: Takeout motion without Live ID
            for v in (i for i in xs if pool[i]["ext"] in LIVE_VIDEO):
                if (pool[s]["cid"] is None and pool[v]["cid"] is None
                        and pool[v]["dur"] is not None and pool[v]["dur"] <= MOTION_MAX_S
                        and not times_contradict(pool[s], pool[v], LIVE_TOL, tz_ok=True)):
                    cand_live.add((s, v))
        for r in (i for i in xs if pool[i]["ext"] in RAW_EXT):
            for j in (i for i in xs if pool[i]["ext"] in RENDITION):  # E2
                if times_agree(pool[r], pool[j], RAW_TOL):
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
    full name (with extension) it carries, else nobody (returned as ambiguous). The folder's
    Takeout index is built ONCE and reused for every atom (#509)."""
    claims = defaultdict(list)
    pre = takeout_precompute(names)
    for a in atoms:
        p = a["path"]
        tj = takeout_json_for_precomputed(p, pre)
        if not tj and has_nsfw_marker(os.path.basename(p)):
            tj = takeout_json_for_precomputed(os.path.join(os.path.dirname(p),
                                                          strip_nsfw_marker(os.path.basename(p))), pre)
        if tj:
            claims[tj].append(a)
    ambiguous = []
    for tj, xs in sorted(claims.items()):
        if len(xs) > 1:
            low = nfc(tj).lower()
            xs = [a for a in xs if any(low.startswith(nfc(b).lower() + ".") for b in
                                       (os.path.basename(a["path"]),
                                        strip_nsfw_marker(os.path.basename(a["path"]))))]
        if len(xs) == 1:
            xs[0]["takeout_name"] = tj
        else:
            ambiguous.append(tj)
    return ambiguous


def sidecar_claimant_index(atoms):
    """Lookup tables for sidecar_claimants: exact stripped folder name and stem ->
    atoms in their original order (built once per folder, #509)."""
    by_name = defaultdict(list)
    by_stem = defaultdict(list)
    for a in atoms:
        by_name[nfc(strip_nsfw_marker(os.path.basename(a["path"]))).lower()].append(a)
        by_stem[a["stem"]].append(a)
    return by_name, by_stem


def sidecar_claimants(name, atoms, index=None):
    """Atoms a .xmp/.aae sidecar may belong to: exact `name.ext.xmp`, else by stem.
    `index` is sidecar_claimant_index(atoms) built once per folder; without it the
    original per-sidecar scan runs, so single-name callers keep the same interface."""
    inner = os.path.splitext(nfc(strip_nsfw_marker(name)).lower())[0]
    if index is not None:
        by_name, by_stem = index
        exact = by_name.get(inner)
        if exact:
            return list(exact)
        st = re.sub(r"^img_o(\d+)$", r"img_\1", inner)  # Apple IMG_O1234.AAE -> IMG_1234
        return list(by_stem.get(st, ()))
    exact = [a for a in atoms
             if nfc(strip_nsfw_marker(os.path.basename(a["path"]))).lower() == inner]
    if exact:
        return exact
    st = re.sub(r"^img_o(\d+)$", r"img_\1", inner)  # Apple IMG_O1234.AAE -> IMG_1234
    return [a for a in atoms if a["stem"] == st]


def takeout_json_exact(media_path, sibs_lower):
    """The Takeout json that names exactly THIS file: `name.ext.json` /
    `name.ext.supplemental-metadata.json` (+ the `(n)` counter / bracket-swap
    forms Google writes for duplicate names). Never the `stem.json`
    no-extension heuristic, never truncation: across parts a wrong json is a
    wrong date attached with status ok (grouping.md). `sibs_lower` maps
    lower-cased sibling names to their real names (built once per folder)."""
    base = nfc(os.path.basename(media_path))
    stem, ext = os.path.splitext(base)
    m = re.match(r"^(.*?)(\(\d+\))$", stem)
    counter = m.group(2) if m else ""
    core = (m.group(1) if m else stem) + ext
    for w in (f"{core}.supplemental-metadata{counter}.json", f"{core}{counter}.json",
              f"{base}.supplemental-metadata.json", f"{base}.json"):
        if w.lower() in sibs_lower:
            return sibs_lower[w.lower()]
    return None


def claim_cross_part_takeouts(ctx):
    """A photo's .json is often in the sibling Takeout part (another `Takeout *`
    zip extracted next to this one): match atoms that found no json in their own
    folder against the exact own-name jsons of folders with the same album key
    ((export root, path below `Takeout*`)). Two passes over the whole key group:
    attach only when the atom has exactly one candidate AND that json has exactly
    one claimant (in-folder claims count too); otherwise nothing is attached and
    the atom is counted as ambiguous. Jsons already ambiguous in their own folder
    never travel. Returns (matched, ambiguous)."""
    by_key = defaultdict(list)
    for d, c in ctx.items():
        if c["key"] is not None:
            by_key[c["key"]].append(d)
    sibmaps = {}  # sibling jsons, built once per folder, minus own ambiguous ones
    for d, c in ctx.items():
        if c["key"] is None:
            continue
        sibmaps[d] = {nfc(n).lower(): n for n in c["side"]
                      if n.lower().endswith(".json") and n not in c["amb"]}
    by_atom = defaultdict(list)  # (dir, path) -> [(sibling dir, json)]
    by_json = defaultdict(list)  # (sibling dir, json) -> [(dir, path)]
    for d, c in ctx.items():
        if c["key"] is None:
            continue
        for a in c["atoms"]:
            if a["takeout_name"]:
                continue
            got = set()
            for od in by_key[c["key"]]:
                if od == d:
                    continue
                sm = sibmaps.get(od)
                if not sm:
                    continue
                tj = takeout_json_exact(a["path"], sm)
                if not tj and has_nsfw_marker(os.path.basename(a["path"])):
                    tj = takeout_json_exact(os.path.join(
                        os.path.dirname(a["path"]),
                        strip_nsfw_marker(os.path.basename(a["path"]))), sm)
                if tj:
                    got.add((od, tj))
            for od, tj in got:
                by_atom[(d, a["path"])].append((od, tj))
                by_json[(od, tj)].append((d, a["path"]))
    for od, c in ctx.items():  # in-folder claims also own the json: they block rivals
        for a in c["atoms"]:
            if a["takeout_name"]:
                by_json[(od, a["takeout_name"])].append((od, a["path"]))
    matched, ambiguous = 0, 0
    for (d, p), lst in sorted(by_atom.items()):
        if len(lst) == 1 and len(by_json[lst[0]]) == 1:
            od, tj = lst[0]
            a = next(x for x in ctx[d]["atoms"] if x["path"] == p)
            a["takeout_name"], a["takeout_dir"] = tj, od
            ctx[od]["used_json"].add(tj)
            matched += 1
        else:
            ambiguous += 1
    return matched, ambiguous


def merge_cross_part_units(units, atoms_by_path, dir_key):
    """Join units split across sibling Takeout parts by album-relative path.
    A still in one part and its Live partner / `-edited` copy in another part
    share the stem and the `<service>/<album>/` path below `Takeout*`: they are
    one capture. The unit date always stays the original's: edited copies only
    join, they never date (grouping.md E4). Returns (live_joins, edited_joins)."""
    live_joins, edited_joins = 0, 0
    single = [u for u in units if len(u["members"]) == 1 and not u["edited"]]
    by_key_stem = defaultdict(list)
    for u in single:
        k = dir_key.get(u["dir"])
        if k is None:
            continue
        a = atoms_by_path[u["members"][0]]
        if not a["edited"]:
            by_key_stem[(k, a["stem"])].append(u)
    gone = set()
    for (k, stem), us in sorted(by_key_stem.items(), key=lambda kv: kv[0]):
        stills = [u for u in us if not atoms_by_path[u["members"][0]]["video"]]
        videos = [u for u in us if atoms_by_path[u["members"][0]]["video"]]
        if len(stills) != 1 or len(videos) != 1:
            continue
        su, vu = stills[0], videos[0]
        if id(vu) in gone or vu["dir"] == su["dir"]:
            continue
        sa = atoms_by_path[su["members"][0]]
        va = atoms_by_path[vu["members"][0]]
        if sa["ext"] not in LIVE_STILL or sa["ext"] in RAW_EXT \
                or va["ext"] not in LIVE_VIDEO:
            continue
        if sa["cid"] is None and va["cid"] is None:
            if not (va["dur"] is not None and va["dur"] <= MOTION_MAX_S
                    and not times_contradict(sa, va, LIVE_TOL, tz_ok=True)):
                continue
        elif not (sa["cid"] and sa["cid"] == va["cid"]
                  and not live_contradict(sa, va)):
            continue
        tk = dict(su["takeouts"])
        tk.update(vu["takeouts"])
        members = sorted(su["members"] + vu["members"],
                         key=lambda p: main_order(atoms_by_path[p]))
        main = members[0]
        su.update({"members": members, "main": main,
                   "sidecars": su["sidecars"] + vu["sidecars"],
                   "owner": {**su["owner"], **vu["owner"]}, "takeouts": tk,
                   "takeout": tk.get(main) or next((tk[p] for p in members
                                                    if p in tk), None)})
        gone.add(id(vu))
        live_joins += 1
    units[:] = [u for u in units if id(u) not in gone]
    # edited copies whose original stands in a sibling part: same E4 time rule
    # as same-folder copies (Apple renders: no contradiction; other copies: an
    # agreeing own time), joined with the original - never the other way round.
    targets = defaultdict(list)
    for u in units:
        k = dir_key.get(u["dir"])
        if k is None:
            continue
        for p in u["members"]:
            a = atoms_by_path[p]
            if not a["edited"]:
                targets[(k, a["stem"], a["video"])].append(u)
    for u in list(units):
        if len(u["members"]) != 1 or u["edited"]:
            continue
        e = u["members"][0]
        ea = atoms_by_path[e]
        if not ea["edited"]:
            continue
        core, how = ea["edited"]
        k = dir_key.get(u["dir"])
        cands = [t for t in targets.get((k, core, ea["video"]), [])
                 if t is not u and t["dir"] != u["dir"]]
        cands = [t for t in cands
                 if sum(1 for p in t["members"] if atoms_by_path[p]["stem"] == core
                        and not atoms_by_path[p]["edited"]) == 1]
        if len(cands) != 1:
            continue
        t = cands[0]
        oa = next(atoms_by_path[p] for p in t["members"]
                  if atoms_by_path[p]["stem"] == core and not atoms_by_path[p]["edited"])
        ok = not times_contradict(ea, oa, EDIT_TOL) if how == "apple" else times_agree(ea, oa, EDIT_TOL)
        if not ok:
            continue
        t["edited"] = sorted(t["edited"] + [e])
        t["sidecars"] += u["sidecars"]
        t["owner"].update(u["owner"])
        if ea["takeout_name"]:
            t["takeouts"][e] = os.path.join(ea.get("takeout_dir") or u["dir"],
                                            ea["takeout_name"])
        units.remove(u)
        edited_joins += 1
    return live_joins, edited_joins


def build_units(dirs, meta, tz, no_read=frozenset(), roots=None):
    """Units of one capture each (see references/grouping.md).
    Returns (units, others, stats) with sibling-part match counts.
    `no_read`: absolute paths whose content must not be touched (cloud placeholders,
    fresh files) - their Takeout times are skipped (None), so they group with empty
    evidence and the caller holds the whole unit back (P1). Empty by default.
    `roots`: scan roots for the album key (export root, path below `Takeout*`);
    sibling Takeout parts match only below the same export root. None disables
    cross-part matching (shared use by media-sensitive)."""
    units, others = [], []
    ctx, atoms_by_path = {}, {}
    roots = [os.path.abspath(r) for r in (roots or [])]
    for d, info in dirs.items():
        side = info["side"]
        atoms = []
        for r, p in info["media"]:
            m = meta.get(os.path.abspath(p), {})
            cid = tag(m, "ContentIdentifier", "MediaGroupUUID")
            atoms.append({"path": p, "root": r, "stem": base_stem(p), "ext": _ext(p),
                          "video": _ext(p) in VIDEO_EXT, "cid": str(cid) if cid else None,
                          "dur": video_duration_s(m),
                          "edited": edited_of(p), "takeout_name": None, "takeout_dir": d,
                          "sidecars": []})
            atoms_by_path[p] = atoms[-1]
        amb_json = claim_takeout_jsons(atoms, list(side))
        ctx[d] = {"side": side, "atoms": atoms, "amb": amb_json, "key": album_key(d, roots),
                  "used_json": {a["takeout_name"] for a in atoms if a["takeout_name"]},
                  "side_index": sidecar_claimant_index(atoms)}
    xjson, xamb = claim_cross_part_takeouts(ctx)
    for d, c in ctx.items():
        # Takeout times are grouping evidence: read them after every claim,
        # including matches from the sibling part.
        for a in c["atoms"]:
            tj = os.path.join(a["takeout_dir"], a["takeout_name"]) \
                if a["takeout_name"] else None
            tko = read_takeout_time(tj) \
                if tj and os.path.abspath(tj) not in no_read else None
            a["t"] = evidence_times(a["path"], meta, tko, tz)
    for d, c in ctx.items():
        side, atoms, amb_json = c["side"], c["atoms"], c["amb"]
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
                ok = [u for u, a in idx[(core, e["video"])] if not times_contradict(e, a, EDIT_TOL)]
            else:  # Takeout/editor copies may be re-uploads: require an agreeing own time
                ok = [u for u, a in idx[(core, e["video"])] if times_agree(e, a, EDIT_TOL)]
            us = {id(u): u for u in ok}
            if len(us) == 1:
                next(iter(us.values()))["edited"].append(e)
            else:
                leftover.append(e)
        # 3. edited files without a unique original stand alone (still paired by E1/E2).
        # Placeholders pair separately in 3b (they were never read: no evidence times).
        ph_left = [e for e in leftover if os.path.abspath(e["path"]) in no_read]
        leftover = [e for e in leftover if os.path.abspath(e["path"]) not in no_read]
        dir_units += [{"atoms": c, "edited": []} for c in pair_atoms(leftover)]
        if no_read:
            # 3b. placeholders were never read: attach each lone placeholder atom to
            # the one same-stem unit in its folder (ambiguous ones stand alone).
            full = [u for u in dir_units if not (len(u["atoms"]) == 1 and not u["edited"]
                                                 and os.path.abspath(u["atoms"][0]["path"]) in no_read)]
            orphans = ([u for u in dir_units if len(u["atoms"]) == 1 and not u["edited"]
                       and os.path.abspath(u["atoms"][0]["path"]) in no_read]
                       + [{"atoms": [e], "edited": []} for e in ph_left])
            by_stem = defaultdict(list)
            for u in full:
                for x in u["atoms"] + u["edited"]:
                    by_stem[x["stem"]].append(u)
            for u in orphans:
                x = u["atoms"][0]
                hosts = {id(h): h for h in by_stem.get(x["stem"], [])}
                if len(hosts) == 1:
                    host = next(iter(hosts.values()))
                    (host["edited"] if x["edited"] else host["atoms"]).append(x)
                else:
                    full.append(u)
            dir_units = full
        unit_of = {}
        for u in dir_units:
            for a in u["atoms"] + u["edited"]:
                unit_of[a["path"]] = id(u)
        # 4. XMP/AAE sidecars: their own file, or the single unit / still they can belong to
        used = set(c["used_json"]) | set(amb_json)
        for name in sorted(side):
            if name in used or _ext(name) == "json":
                continue
            cl = sidecar_claimants(name, atoms, c.get("side_index"))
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
                if nfc(name).lower() in ALBUM_METADATA_NAMES:
                    others.append((r, p, "takeout album metadata (describes the album, "
                                        "not a media file - no date is read from it)"))
                else:
                    others.append((r, p, "orphan sidecar"))
        for u in dir_units:
            members, edited = u["atoms"], sorted(u["edited"], key=lambda a: a["path"])
            main = members[0]
            alls = members + edited
            tk = {a["path"]: os.path.join(a["takeout_dir"], a["takeout_name"])
                  for a in alls if a["takeout_name"]}
            units.append({
                "dir": d, "root": main["root"], "main": main["path"],
                "members": [a["path"] for a in members], "edited": [a["path"] for a in edited],
                "sidecars": [s for a in alls for s in a["sidecars"]],
                "owner": {s: a["path"] for a in alls for s in a["sidecars"]},
                "takeouts": tk,
                # unit date: the main file's own json; a partner's only after it proved the capture
                "takeout": tk.get(main["path"]) or next((tk[a["path"]] for a in members
                                                         if a["path"] in tk), None)})
    dir_key = {d: c["key"] for d, c in ctx.items()}
    xlive, xedit = merge_cross_part_units(units, atoms_by_path, dir_key)
    return units, others, {"xjson": xjson, "xlive": xlive, "xedit": xedit, "xamb": xamb}


def unit_files(g):
    return g["members"] + g["edited"] + g["sidecars"] + list(g["takeouts"].values())
# --------------------------------------------------------------------- cloud / freshness
SF_DATALESS = 0x40000000  # macOS: iCloud Drive / File Provider placeholder not downloaded
# Windows Cloud Files placeholders (iCloud for Windows, OneDrive Files On-Demand,
# #227): FILE_ATTRIBUTE_RECALL_ON_DATA_ACCESS (0x400000, partially downloaded) and
# FILE_ATTRIBUTE_OFFLINE (0x1000, cloud-only). They ride on
# os.stat().st_file_attributes, which only exists on Windows; getattr keeps
# POSIX/macOS (no such field) unaffected. The sparse-block check below cannot
# fire on Windows (no st_blocks there), so without this branch the shared gate
# would let a cloud-only file through and the scan would read it - triggering
# the download (or failing).
WIN_RECALL_ON_DATA_ACCESS = 0x00400000
WIN_OFFLINE = 0x00001000


def is_placeholder(path, st=None):
    """True when `path` is a cloud placeholder, not a fully local file: the macOS
    dataless flag, the Windows Cloud Files attributes, or a sparse stub (bytes
    promised but no block on disk). Reading one would trigger a download (or
    fail), so scans skip it - always the whole capture unit (see
    unit_skip_reason), never just the file. `st` may be a fabricated stat (tests
    pass Windows attributes on any OS); only `st` is consulted then, `path` is
    never re-statted."""
    try:
        st = os.stat(path) if st is None else st
    except OSError:
        return False
    if getattr(st, "st_flags", 0) & SF_DATALESS:
        return True
    try:
        fa = getattr(st, "st_file_attributes", 0) or 0
    except Exception:
        fa = 0
    if fa & (WIN_RECALL_ON_DATA_ACCESS | WIN_OFFLINE):
        return True
    return st.st_size > 0 and getattr(st, "st_blocks", 1) == 0


def unit_skip_reason(paths, now=None, min_age_s=0):
    """Whole-unit gate shared by every scan: None when every member of the capture
    unit is present, fully local and older than `min_age_s`, else a human-readable
    reason naming the culprit. A Live Photo still+video, a RAW+JPEG pair or a file
    with its sidecars is ONE capture: when any member is still syncing (young) or
    a cloud placeholder, the unit waits together instead of being split across runs.
    Missing files are ignored (other rules report them)."""
    if now is None:
        now = time.time()
    young = None
    for p in sorted(set(paths)):
        try:
            st = os.stat(p)
        except OSError:
            continue
        if is_placeholder(p, st):
            return ("cloud placeholder not downloaded (%s) - the whole unit waits "
                    "(reading it would trigger the download)" % os.path.basename(p))
        if min_age_s and now - st.st_mtime < min_age_s and young is None:
            young = p
    if young is not None:
        mins = min_age_s / 60.0
        return ("modified less than %g min ago (or part of a unit that was) (%s) - "
                "still syncing/extracting? re-run later" % (mins, os.path.basename(young)))
    return None


# --------------------------------------------------------------------- shared content cache
# One sqlite cache shared by every skill (X03): expensive per-file work (SHA-256,
# exiftool rows, perceptual hashes) is done once per (content, tool versions) and
# reused by every later scan. Each entry is keyed by the file's realpath and is a
# hit only when size, mtime_ns, change time, inode AND device still match, plus
# the tool versions. On POSIX the change time is st_ctime_ns and userland cannot
# set it, so a same-size edit that restores the mtime (touch -r / cp -p) still
# misses. On Windows st_ctime_ns is the *creation* time, not a change time (#649):
# the NTFS ChangeTime is read via GetFileInformationByHandleEx instead, and when
# that query fails the identity is untrusted (cache miss, never stored) rather
# than falling back to the birth time. Thread-safe (dedup hashes in a worker
# pool) and multi-process safe (WAL + short transactions + busy timeout).
# Standard library only.
SHARED_CACHE_VERSION = 1
# SQLite INTEGER is signed 64-bit: Windows file ids (st_ino) do not fit, so the
# stat tuple masks them down (POSIX ids already fit: masking is a no-op there).
_SQLITE_INT_MAX = (1 << 63) - 1
# Files modified more recently than this are never stored: a file that changes
# while it is being read must never become a cache entry (TOCTOU). Scans also
# pass their own --min-age so settling files are read but never stored.
RACY_WINDOW_S = 2.0
_COMMIT_EVERY = 50  # commit the write transaction after this many puts
_IS_WINDOWS = os.name == "nt"
# FILETIME epoch (1601-01-01) to Unix epoch, in 100 ns ticks.
_FILETIME_UNIX_EPOCH_TICKS = 116444736000000000


def _win_change_time_ns(path):
    """NTFS ChangeTime of `path` in Unix-epoch ns, or None on any failure (#649).

    Windows st_ctime_ns is the creation time and does not move on a same-size
    edit with a restored mtime, so the cache identity must use the real change
    time from GetFileInformationByHandleEx(FileBasicInfo). Failures return None:
    callers skip caching instead of trusting the birth time.
    """
    if not _IS_WINDOWS:
        return None
    try:
        import ctypes
        from ctypes import wintypes

        class _FileBasicInfo(ctypes.Structure):
            _fields_ = [("CreationTime", ctypes.c_int64),
                        ("LastAccessTime", ctypes.c_int64),
                        ("LastWriteTime", ctypes.c_int64),
                        ("ChangeTime", ctypes.c_int64),
                        ("FileAttributes", wintypes.DWORD)]

        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        create = k32.CreateFileW
        create.restype = wintypes.HANDLE
        create.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
                           ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD,
                           wintypes.HANDLE]
        query = k32.GetFileInformationByHandleEx
        query.restype = wintypes.BOOL
        query.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p,
                          wintypes.DWORD]
        close = k32.CloseHandle
        close.restype = wintypes.BOOL
        close.argtypes = [wintypes.HANDLE]
        handle = create(path, 0x80, 0x7, None, 3, 0, None)  # read attrs; share R/W/D
        invalid = ctypes.c_void_p(-1).value
        if not handle or handle in (-1, invalid):
            return None
        try:
            info = _FileBasicInfo()
            if not query(handle, 0, ctypes.byref(info), ctypes.sizeof(info)):
                return None
            ticks = int(info.ChangeTime) - _FILETIME_UNIX_EPOCH_TICKS
            return ticks * 100
        finally:
            close(handle)
    except Exception:  # noqa: BLE001 - cache identity must never crash a scan
        return None


def change_time_ns(path, st):
    """Change time used by the full file identity (P6 / #649).

    POSIX: st_ctime_ns (kernel-updated, cannot be set by userland). Windows:
    NTFS ChangeTime queried from `path`; None means the identity cannot be
    trusted (the caller must skip caching instead of using the creation time).
    """
    if _IS_WINDOWS:
        return _win_change_time_ns(path)
    return getattr(st, "st_ctime_ns", 0)


def ident_tuple(real, st):
    """Full file identity (P6): (realpath, size, mtime_ns, change_ns, ino, dev).

    `real` must already be the realpath; `st` an os.stat result. The change
    time is st_ctime_ns on POSIX and the NTFS ChangeTime on Windows (#649;
    None when unreadable -> file_ident returns None). ino/dev keep only the low
    63 bits (NTFS file ids use the full unsigned 64 bits, which Python refuses
    to bind to SQLite INTEGER; POSIX ids already fit, so masking is a no-op
    there). Missing attributes (exotic filesystems) read as 0, like
    SharedCache._stat_tuple. Standard library only.
    """
    return (real, st.st_size, st.st_mtime_ns, change_time_ns(real, st),
            getattr(st, "st_ino", 0) & _SQLITE_INT_MAX,
            getattr(st, "st_dev", 0) & _SQLITE_INT_MAX)


def file_ident(path):
    """The full identity of the file at `path` (P6), or None when it cannot
    be stat'ed (vanished mid-scan) or its change time cannot be trusted
    (Windows NTFS query failed, #649). The realpath is resolved first, so a
    symlink swap changes the identity even when the stat tuple would not.
    """
    try:
        real = os.path.realpath(path)
        st = os.stat(real)
    except OSError:
        return None
    ident = ident_tuple(real, st)
    if ident[3] is None:
        return None
    return ident


# Versioned side tables swept by SharedCache.prune (P6 DoD): table name ->
# {"version_col": column holding the version string,
#  "current": zero-arg callable returning the current version,
#  "paths": callable turning a row key into the [paths] it was computed from}.
# Registered by the owning scan (e.g. media-dedup registers its pair-verdict
# `v` table); skills whose process never imports that scan simply have no
# entry and their prune() skips the table when it is absent.
_SIDE_TABLES = {}


def register_versioned_table(table, version_col, current_fn, paths_fn):
    """Register a versioned side table for prune(). Idempotent (re-registering
    the same table replaces the entry)."""
    _SIDE_TABLES[table] = {"version_col": version_col, "current": current_fn,
                           "paths": paths_fn}


def default_cache_path():
    """The shared cache file every scan uses unless `--cache FILE` overrides it."""
    xdg = os.environ.get("XDG_CACHE_HOME")
    if xdg:
        base = xdg
    elif sys.platform == "darwin":
        base = os.path.join(os.path.expanduser("~"), "Library", "Caches")
    else:
        base = os.path.join(os.path.expanduser("~"), ".cache")
    return os.path.join(base, "media-tools", "shared-cache.sqlite3")


_EXIFTOOL_VERSION = None
_EXIFTOOL_PROBED = False


def exiftool_version():
    """`exiftool -ver` (None when exiftool is missing); cached per process,
    including the missing-binary case (no re-spawn on every call)."""
    global _EXIFTOOL_VERSION, _EXIFTOOL_PROBED
    if _EXIFTOOL_VERSION is None and not _EXIFTOOL_PROBED:
        try:
            p = subprocess.run(["exiftool", "-ver"], capture_output=True, text=True,
                               stdin=subprocess.DEVNULL)
            _EXIFTOOL_VERSION = p.stdout.strip() or "unknown" if p.returncode == 0 else None
        except OSError:
            _EXIFTOOL_VERSION = None
        finally:
            _EXIFTOOL_PROBED = True
    return _EXIFTOOL_VERSION


def _sqlite_text_ok(value):
    """False for a POSIX path carrying undecodable bytes (lone surrogates).

    SQLite binds str as strict UTF-8, so such paths raise UnicodeEncodeError;
    skip cache access for them instead of failing the scan (REPAIR-NONUTF8)."""
    if not isinstance(value, str):
        return False
    try:
        value.encode("utf-8")
        return True
    except UnicodeEncodeError:
        return False


class SharedCache:
    """sqlite key/value store: (realpath, versions, key) -> JSON value.

    `versions` (a dict of tool versions) scopes the entry, with
    `SHARED_CACHE_VERSION` folded in: old rows go stale on any cache-format
    change. A row is a hit only when size, mtime_ns, change time (st_ctime_ns
    on POSIX, NTFS ChangeTime on Windows, #649), inode and device still match,
    so newer tools and any file change never read stale values.
    `key` namespaces the payload ('sha256', 'exiftool:<tags>', 'phash', ...).
    `path=None` disables the cache: `get` always misses and `put` stores
    nothing (tests, `--cache ""` scans); `stats` still counts hits/misses.

    Concurrency: WAL mode + a 30 s busy timeout + a commit every _COMMIT_EVERY
    puts, so two scans can share one file. Any sqlite/OS error degrades to
    "no cache" with one stderr warning - a cache must never fail a scan."""

    def __init__(self, path=None):
        self.path = path
        self.lock = threading.RLock()
        self.db = None
        self.degraded = False
        self._warned = False
        self._pending = 0
        self.stats = {"hit": {}, "miss": {}}
        if path:
            try:
                parent = os.path.dirname(os.path.abspath(path))
                made_parent = not os.path.isdir(parent)
                os.makedirs(parent, exist_ok=True)
                if made_parent:
                    os.chmod(parent, 0o700)
                self.db = sqlite3.connect(path, timeout=30, check_same_thread=False)
                os.chmod(path, 0o600)
                with self.lock:
                    self.db.execute("PRAGMA journal_mode=WAL;")
                    self.db.execute("PRAGMA busy_timeout=30000;")
                    self._ensure_schema()
                    self.db.commit()
                for suffix in ("-wal", "-shm"):
                    try:
                        os.chmod(path + suffix, 0o600)
                    except OSError:
                        pass
            except (OSError, sqlite3.Error) as exc:
                self._degrade("cannot use cache %s (%s)" % (path, exc))

    def _ensure_schema(self):
        self.db.execute(
            "CREATE TABLE IF NOT EXISTS media_cache (path TEXT NOT NULL, size INTEGER NOT NULL, "
            "mtime_ns INTEGER NOT NULL, ctime_ns INTEGER NOT NULL DEFAULT 0, "
            "ino INTEGER NOT NULL DEFAULT 0, dev INTEGER NOT NULL DEFAULT 0, "
            "versions TEXT NOT NULL DEFAULT '', key TEXT NOT NULL DEFAULT '', "
            "value TEXT NOT NULL, PRIMARY KEY (path, versions, key))")
        cols = {r[1] for r in self.db.execute("PRAGMA table_info(media_cache)")}
        for col in ("ctime_ns", "ino", "dev"):
            if col not in cols:
                self.db.execute("ALTER TABLE media_cache ADD COLUMN %s INTEGER NOT NULL DEFAULT 0" % col)

    def _warn(self, msg):
        if not self._warned:
            self._warned = True
            print("shared cache warning: %s - continuing without cache" % msg, file=sys.stderr)

    def _degrade(self, msg):
        """Drop the database (already holding the lock, or single-threaded init):
        every later call is a miss/no-op with no further warnings."""
        self._warn(msg)
        try:
            if self.db is not None:
                self.db.close()
        except sqlite3.Error:
            pass
        finally:
            self.db = None
            self.degraded = True

    @staticmethod
    def _flat_versions(versions):
        merged = dict(versions or {})
        merged["_shared_cache"] = SHARED_CACHE_VERSION
        return json.dumps(merged, sort_keys=True)

    @staticmethod
    def _stat_tuple(st, path=None):
        # ino/dev keep only the low 63 bits: NTFS file ids use the full unsigned
        # 64 bits, which Python refuses to bind to SQLite INTEGER (OverflowError).
        # POSIX ids already fit, so masking is a no-op there; the entry key still
        # starts with (path, size, mtime_ns, ctime_ns), so identity is unaffected.
        # On Windows st_ctime_ns is the birth time (#649): use the NTFS change
        # time when `path` is given and return None when it cannot be read (the
        # caller then treats the file as untrusted: miss, never stored). `path`
        # is optional only for legacy one-argument callers (unit tests).
        ctime_ns = getattr(st, "st_ctime_ns", 0)
        if _IS_WINDOWS and path is not None:
            ctime_ns = _win_change_time_ns(path)
            if ctime_ns is None:
                return None
        return (st.st_size, st.st_mtime_ns, ctime_ns,
                getattr(st, "st_ino", 0) & _SQLITE_INT_MAX,
                getattr(st, "st_dev", 0) & _SQLITE_INT_MAX)

    def _count(self, kind, key):
        self.stats[kind][key] = self.stats[kind].get(key, 0) + 1

    def get(self, path, key, versions=None):
        """The cached value, or None (miss: absent, file changed, or versions differ)."""
        real = os.path.realpath(path)
        try:
            st = os.stat(real)
        except OSError:
            with self.lock:
                self._count("miss", key)
            return None
        cur = self._stat_tuple(st, real)
        if cur is None:  # untrusted identity (Windows change time unavailable)
            with self.lock:
                self._count("miss", key)
            return None
        with self.lock:
            if self.db is None or not _sqlite_text_ok(real):
                self._count("miss", key)
                return None
            try:
                row = self.db.execute(
                    "SELECT size, mtime_ns, ctime_ns, ino, dev, value FROM media_cache "
                    "WHERE path=? AND versions=? AND key=?",
                    (real, self._flat_versions(versions), key)).fetchone()
            except sqlite3.Error as exc:
                self._degrade("read failed (%s)" % exc)
                self._count("miss", key)
                return None
        if row is None or tuple(row[:5]) != cur:
            with self.lock:
                self._count("miss", key)
            return None
        try:
            value = json.loads(row[5])
        except ValueError:
            with self.lock:
                self._count("miss", key)
            return None
        with self.lock:
            self._count("hit", key)
        return value

    def put(self, path, key, value, versions=None, min_age_s=0):
        """Store `value` for the file's current stat. Returns True when stored;
        False when the file is young (younger than RACY_WINDOW_S or `min_age_s`,
        i.e. still syncing/extracting), missing, or the cache is disabled or
        degraded. Young files are read but never stored."""
        if self.db is None:
            return False
        try:
            st0 = os.stat(os.path.realpath(path))
        except OSError:
            return False
        return self.put_if_unchanged(path, key, value, versions, st0, min_age_s)

    def put_if_unchanged(self, path, key, value, versions, st0, min_age_s=0):
        """Store `value` against `st0`, but only when a fresh stat still matches
        it (size, mtime_ns, ctime_ns, ino, dev): a file that changed while it
        was being hashed/read is never cached (TOCTOU). Returns True if stored.
        #649: on Windows the pre-read ChangeTime is not in `st0`, so callers
        doing slow work must capture `file_ident` BEFORE the work and store with
        `put_ident` (this helper stays for the immediate `put()` path)."""
        if self.db is None:
            return False
        real = os.path.realpath(path)
        if not _sqlite_text_ok(real):
            return False
        try:
            if time.time() - st0.st_mtime < RACY_WINDOW_S:
                return False
            if min_age_s and time.time() - st0.st_mtime < min_age_s:
                return False
            st1 = os.stat(real)
        except OSError:
            return False
        t0 = self._stat_tuple(st0, real)
        t1 = self._stat_tuple(st1, real)
        if t0 is None or t1 is None or t1 != t0:
            return False
        try:
            payload = json.dumps(value)
        except (TypeError, ValueError):
            return False
        with self.lock:
            if self.db is None:
                return False
            try:
                self.db.execute(
                    "INSERT OR REPLACE INTO media_cache "
                    "(path, size, mtime_ns, ctime_ns, ino, dev, versions, key, value) "
                    "VALUES (?,?,?,?,?,?,?,?,?)",
                    (real,) + t1 + (self._flat_versions(versions), key, payload))
                self._pending += 1
                if self._pending >= _COMMIT_EVERY:
                    self._commit_locked()
            except (sqlite3.Error, OverflowError) as exc:
                self._degrade("write failed (%s)" % exc)
                return False
        return True

    def put_ident(self, path, key, value, versions, ident, min_age_s=0):
        """Store `value` against the verified identity `ident` (a file_ident
        tuple captured before the work and re-checked after it, P6), but only
        when a fresh stat still matches it: a file that changed while it was
        being hashed/read is never cached (TOCTOU). Returns True if stored.

        Unlike put_if_unchanged (which takes an os.stat result), put_ident
        takes the already-verified tuple, so callers that stat'ed before and
        after the work do not pay a third stat inside put()."""
        if self.db is None or ident is None:
            return False
        try:
            real, size, mtime_ns, ctime_ns, ino, dev = ident
            mtime_s = mtime_ns / 1e9
        except (TypeError, ValueError):
            return False
        if not _sqlite_text_ok(real) or os.path.realpath(path) != real:
            return False
        try:
            if time.time() - mtime_s < RACY_WINDOW_S:
                return False
            if min_age_s and time.time() - mtime_s < min_age_s:
                return False
            st1 = os.stat(real)
        except OSError:
            return False
        t1 = self._stat_tuple(st1, real)
        if t1 is None or t1 != (size, mtime_ns, ctime_ns, ino, dev):
            return False
        try:
            payload = json.dumps(value)
        except (TypeError, ValueError):
            return False
        with self.lock:
            if self.db is None:
                return False
            try:
                self.db.execute(
                    "INSERT OR REPLACE INTO media_cache "
                    "(path, size, mtime_ns, ctime_ns, ino, dev, versions, key, value) "
                    "VALUES (?,?,?,?,?,?,?,?,?)",
                    (real, size, mtime_ns, ctime_ns, ino, dev,
                     self._flat_versions(versions), key, payload))
                self._pending += 1
                if self._pending >= _COMMIT_EVERY:
                    self._commit_locked()
            except (sqlite3.Error, OverflowError) as exc:
                self._degrade("write failed (%s)" % exc)
                return False
        return True

    def _commit_locked(self):
        self.db.commit()
        self._pending = 0

    def commit(self):
        with self.lock:
            if self.db is None:
                return
            try:
                self._commit_locked()
            except sqlite3.Error as exc:
                self._degrade("commit failed (%s)" % exc)

    def close(self):
        with self.lock:
            if self.db is None:
                return
            try:
                self._commit_locked()
            except sqlite3.Error:
                pass
            try:
                self.db.close()
            except sqlite3.Error:
                pass
            self.db = None

    def prune(self, roots=None):
        """Delete stale rows: entries whose versions predate SHARED_CACHE_VERSION
        and entries whose file is gone (the missing-path sweep is limited to
        `roots` when given, so a temporarily unmounted library is never wiped).
        Registered versioned side tables (e.g. media-dedup's pair-verdict `v`
        table, P6 DoD) get the same treatment: rows whose version differs from
        the current one go, then rows computed from files that no longer exist
        go (also limited to `roots` when given).
        Runs once per scan; returns the number of rows deleted."""
        if self.db is None:
            return 0
        with self.lock:
            if self.db is None:
                return 0
            try:
                stale = 0
                for rowid, versions in self.db.execute("SELECT rowid, versions FROM media_cache").fetchall():
                    try:
                        v = json.loads(versions)
                    except ValueError:
                        v = None
                    if not isinstance(v, dict) or v.get("_shared_cache") != SHARED_CACHE_VERSION:
                        self.db.execute("DELETE FROM media_cache WHERE rowid=?", (rowid,))
                        stale += 1
                if roots is not None:
                    prefixes = [os.path.realpath(r) for r in roots]
                else:
                    prefixes = None
                gone = 0
                for (p,) in self.db.execute("SELECT DISTINCT path FROM media_cache").fetchall():
                    if prefixes is not None and not any(p == r or p.startswith(r.rstrip(os.sep) + os.sep) for r in prefixes):
                        continue
                    if not os.path.exists(p):
                        self.db.execute("DELETE FROM media_cache WHERE path=?", (p,))
                        gone += 1
                side = self._prune_side_tables(prefixes)
                self._commit_locked()
                return stale + gone + side
            except sqlite3.Error as exc:
                self._degrade("prune failed (%s)" % exc)
                return 0

    def _prune_side_tables(self, prefixes):
        """Sweep registered versioned side tables (P6). `prefixes` are the
        realpath roots limiting the missing-file sweep (None = everywhere).
        Returns the number of rows deleted. Missing tables (this process never
        registered them, or this cache file predates them) are skipped."""
        try:
            tables = {r[0] for r in self.db.execute(
                "SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
        except sqlite3.Error:
            return 0
        deleted = 0
        for table, spec in _SIDE_TABLES.items():
            if table not in tables:
                continue
            try:
                cols = {r[1] for r in self.db.execute("PRAGMA table_info(%s)" % table).fetchall()}
            except sqlite3.Error:
                continue
            vcol = spec.get("version_col")
            if not vcol or vcol not in cols or "key" not in cols:
                continue
            try:
                current = spec["current"]()
            except Exception:
                continue
            for (k,) in self.db.execute(
                    "SELECT key FROM %s WHERE %s IS NOT ?" % (table, vcol), (current,)).fetchall():
                self.db.execute("DELETE FROM %s WHERE key=?" % table, (k,))
                deleted += 1
            paths_fn = spec.get("paths")
            if paths_fn is None:
                continue
            for (k,) in self.db.execute("SELECT key FROM %s" % table).fetchall():
                try:
                    paths = paths_fn(k)
                except Exception:
                    continue
                if not paths or not all(isinstance(x, str) for x in paths):
                    continue
                if prefixes is not None and not any(
                        p == r or p.startswith(r.rstrip(os.sep) + os.sep)
                        for p in (os.path.realpath(x) for x in paths) for r in prefixes):
                    continue
                if any(not os.path.exists(x) for x in paths):
                    self.db.execute("DELETE FROM %s WHERE key=?" % table, (k,))
                    deleted += 1
        return deleted

    def misses(self, prefix=""):
        """Misses for one key (or key prefix, e.g. 'exiftool')."""
        return sum(n for k, n in self.stats["miss"].items() if k.startswith(prefix))

    def hits(self, prefix=""):
        return sum(n for k, n in self.stats["hit"].items() if k.startswith(prefix))


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def sha256_cached(cache, path, versions=None, min_age_s=0):
    """Content hash, from the shared cache when the file has not changed.

    Young files (younger than RACY_WINDOW_S or `min_age_s`) are always hashed
    but never stored; a file that changed while it was hashed is not stored
    either (the full pre-read identity is compared before and after, #649)."""
    if cache is None:
        return sha256_file(path)
    ident0 = cache.ident(path) if hasattr(cache, "ident") else None
    if ident0 is None:
        # plain SharedCache (no ident helper): capture the identity here
        ident0 = file_ident(path)
    if ident0 is not None:
        got = cache.get(path, "sha256", versions)
        if got is not None:
            return got
    got = sha256_file(path)
    if ident0 is not None:
        cache.put_ident(path, "sha256", got, versions, ident0, min_age_s)
    return got


# exiftool always reports these pseudo-tags, but they describe the READING, not the
# content: atime changes on every read, so cached rows must not carry them (a cached
# row would otherwise never equal a fresh one). No scan uses them for decisions.
VOLATILE_TAGS = frozenset({"System:FileAccessDate", "System:FileInodeChangeDate"})


def _stable_row(row):
    return {k: v for k, v in row.items() if k not in VOLATILE_TAGS}


def _exif_key(extra):
    tags = list(extra) if extra is not None else list(EXIF_TAGS)
    return "exiftool:" + hashlib.sha1(json.dumps(tags).encode()).hexdigest()[:12]


def exiftool_json_cached(cache, paths, versions=None, extra=None, min_age_s=0):
    """exiftool_json() with the shared cache in front: only files the cache does not
    know (new, changed, or read with other tool versions) are really re-read.
    Returns {abspath: row} like exiftool_json: every input path gets its own key,
    so a symlink and its target resolve to the same row under both keys.

    Each file is stat'ed before the read and re-stat'ed after: a row for a file
    that changed mid-read - or for a file that is still young - is used but
    never stored."""
    if cache is None:
        return {p: _stable_row(row) for p, row in exiftool_json(paths, extra=extra).items()}
    key = _exif_key(extra)
    if versions is None:
        versions = {"exiftool": exiftool_version() or "unknown"}
    by_real = {}
    for p in paths:
        a = os.path.abspath(p)
        by_real.setdefault(os.path.realpath(p), []).append(a)
    out, miss, ident0 = {}, {}, {}
    for real, abspaths in by_real.items():
        row = cache.get(abspaths[0], key, versions)
        if row is None:
            try:
                st = os.stat(real)
            except OSError:
                continue  # vanished mid-scan: no row, like a direct read would give
            ident = ident_tuple(real, st)  # change time captured BEFORE the read
            ident0[real] = ident if ident[3] is not None else None
            miss[real] = abspaths[0]
        else:
            for a in abspaths:
                out[a] = dict(row)
    if miss:
        rows = exiftool_json(list(miss.values()), extra=extra)
        for real, rep in miss.items():
            row = rows.get(rep)
            if row is None:
                continue
            row = _stable_row(row)
            if ident0.get(real) is not None:
                cache.put_ident(rep, key, row, versions, ident0[real], min_age_s)
            for a in by_real[real]:
                out[a] = dict(row)
    return out


# ------------------------------------------------------- --exclude-list (G5)
# Shared `--exclude-list FILE` for every scan (organize, dedup, sensitive,
# convert): one path per line. Files media-repair flagged `repair-first` can be
# listed here so sibling scans skip them instead of planning work on broken
# input. Skipped files are reported with EXCLUDE_LIST_REASON.
EXCLUDE_LIST_REASON = "excluded by --exclude-list (repair-first: fix with media-repair first)"


def _exclude_keys(path):
    """Every match key for one filesystem path: NFC abspath + realpath, each
    also in casefolded form. os.path.normcase is a no-op on macOS, so compare
    case-insensitively everywhere instead: fail-closed for an exclusion list
    (a case variant still refers to plausibly the same file)."""
    ap = nfc(os.path.abspath(path))
    try:
        rp = nfc(os.path.realpath(path))
    except OSError:
        rp = ap
    return {ap, ap.casefold(), rp, rp.casefold()}


def _split_exclude_rows(path):
    """Raw entries of an exclude-list file: one path per line (`#` comments and
    blank lines ignored), or a CSV with a `path` column - that is
    media-consolidate's repair-list.csv, usable here directly. Only the first
    non-blank, non-comment line decides: when it parses as a header naming a
    `path` column, that column is read; otherwise every line is a path."""
    with open(os.path.abspath(path), encoding="utf-8") as fh:
        rows = [ln.strip() for ln in fh]
    rows = [r for r in rows if r and not r.startswith("#")]
    if not rows:
        return []
    cols = next(csv.reader([rows[0]]))
    idx = next((i for i, c in enumerate(cols) if c.strip().casefold() == "path"), None)
    if idx is None:
        return rows
    out = []
    for row in csv.reader(rows[1:]):
        if len(row) > idx and row[idx].strip():
            out.append(row[idx].strip())
    return out


def _expand_exclude_entry(line, base):
    line = os.path.expanduser(line)
    if not os.path.isabs(line):
        line = os.path.join(base, line)
    return _exclude_keys(os.path.normpath(line))


def load_exclude_list(path):
    """Read an exclude-list file, return a set of normalized match keys.

    Blank lines and `#` comments are skipped. `~` is expanded. Relative entries
    resolve against the list file's own directory (absolute paths recommended).
    A CSV with a `path` column (media-consolidate's repair-list.csv) is
    accepted directly. Both sides (list entries and walked paths) are matched
    NFC-normalized and case-insensitively (see _exclude_keys), so an NFC entry
    matches an NFD file on disk and vice versa.
    Raises FileNotFoundError when the list file does not exist.
    """
    base = os.path.dirname(os.path.abspath(path))
    out = set()
    for line in _split_exclude_rows(path):
        out.update(_expand_exclude_entry(line, base))
    return out


def is_excluded(path, exclude_set):
    """True when `path` is listed in a set from load_exclude_list()."""
    if not exclude_set:
        return False
    return bool(_exclude_keys(os.path.normpath(path)) & exclude_set)


def find_unmatched_excludes(path, scanned_paths):
    """Raw list entries matching none of scanned_paths (NFC + case-insensitive
    on both sides). A list that matches nothing is never silently ignored: the
    scans report the count in summary.txt and as `exclude_list_unmatched`."""
    scanned_keys = set()
    for p in scanned_paths:
        scanned_keys.update(_exclude_keys(os.path.normpath(p)))
    base = os.path.dirname(os.path.abspath(path))
    return [line for line in _split_exclude_rows(path)
            if not (_expand_exclude_entry(line, base) & scanned_keys)]


# ------------------------------------------------------------------ incremental state
# Per-scan pointer for incremental runs (issue #205): only new/modified files
# cost expensive work, everything else reuses the scan journals and the shared
# cache; full scans stay the default. One small JSON file per scan
# (<out>/scan-state.json unless --state-file overrides it):
# {"v", "tool", "updated", "since_ns", "roots", "counts"}.
# Portable on purpose: json + os.replace atomic writes, no symlinks, no fcntl,
# no platform-only calls - macOS and native Windows alike. A missing, corrupt
# or foreign-tool state file loads as None: the scan falls back to a full-cost
# run, never a crash, never silently skipping files.
SCAN_STATE_VERSION = 1
SCAN_STATE_NAME = "scan-state.json"


def parse_since(text, now=None):
    """Cutoff for `--since` as mtime nanoseconds: relative (`90s`, `30m`,
    `24h`, `7d`, `1w`), epoch seconds (`1700000000`, floats allowed) or an
    ISO date/datetime (`2026-11-01`, `2026-11-01T10:30:00`; naive means local
    time). Raises ValueError on anything else."""
    if text is None:
        raise ValueError("--since needs a value (e.g. 7d, 2026-11-01)")
    text = str(text).strip()
    if not text:
        raise ValueError("--since needs a value (e.g. 7d, 2026-11-01)")
    if now is None:
        now = time.time_ns()
    m = re.match(r"^([0-9]+(?:\.[0-9]+)?)\s*([smhdwSMHDW])$", text)
    if m:
        amount, unit = float(m.group(1)), m.group(2).lower()
        secs = {"s": 1, "m": 60, "h": 3600, "d": 86400, "w": 7 * 86400}[unit]
        return int(now - amount * secs * 1e9)
    if re.match(r"^[0-9]+(?:\.[0-9]+)?$", text):
        try:
            return int(float(text) * 1e9)
        except (ValueError, OverflowError):
            pass
    try:
        parsed = dt.datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        parsed = None
    if parsed is not None:
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=tzinfo("local"))
        return int(parsed.timestamp() * 1e9)
    raise ValueError("bad --since %r: use a relative age (90s/30m/24h/7d/1w), "
                     "epoch seconds, or ISO date/datetime (2026-11-01)" % text)


def resolve_state_path(out, explicit):
    """State-file path: an explicit --state-file wins, else <out>/scan-state.json."""
    if explicit:
        return os.path.abspath(explicit)
    return os.path.join(os.path.abspath(out), SCAN_STATE_NAME)


def load_scan_state(path, tool):
    """The stored pointer, or None when there is none usable (missing file,
    unreadable, corrupt JSON, newer version, or written by another tool):
    callers then run at full cost and rewrite the state, never crashing."""
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return None
    if (not isinstance(data, dict) or data.get("v") != SCAN_STATE_VERSION
            or data.get("tool") != tool
            or not isinstance(data.get("since_ns"), int)):
        return None
    return data


def save_scan_state(path, tool, roots, since_ns, counts=None):
    """Atomically write the state pointer (tmp file + os.replace, so a kill
    can only leave the previous valid state behind). Warns and returns False
    on any error instead of failing the scan; returns True when written."""
    try:
        parent = os.path.dirname(os.path.abspath(path))
        os.makedirs(parent, exist_ok=True)
        payload = {"v": SCAN_STATE_VERSION, "tool": tool,
                   "updated": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                   "since_ns": int(since_ns),
                   "roots": sorted(os.path.abspath(r) for r in (roots or [])),
                   "counts": dict(counts or {})}
        tmp = os.path.join(parent, ".%s.%d.tmp" % (os.path.basename(path), os.getpid()))
        with open(tmp, "w", encoding="utf-8", errors="backslashreplace") as fh:
            fh.write(json.dumps(payload, sort_keys=True, ensure_ascii=False) + "\n")
        os.replace(tmp, path)
        return True
    except (OSError, ValueError, TypeError) as exc:
        print("warning: cannot write scan state %s (%s) - continuing" % (path, exc),
              file=sys.stderr)
        return False


def changed_since(path, since_ns, st=None):
    """True when `path` is newer than the pointer (strict mtime_ns compare):
    missing files count as changed (processed, never silently skipped)."""
    if since_ns is None:
        return True
    try:
        stamp = st.st_mtime_ns if st is not None else os.stat(path).st_mtime_ns
    except OSError:
        return True
    return stamp > since_ns


# ------------------------------------------------------------------ storage preflight
# STORAGE-PREFLIGHT (#526): one read-only forecast shared by every skill.
# It only stats files and reads archive indexes / free space: no hashing, no
# media bytes. Counts and bytes only, never file names, so the text and JSON
# outputs are safe to paste into reports. Tests simulate a second volume and
# a full disk with the seams below (same spirit as media-consolidate's
# SPACE_PLAN_TEST_FREE):
#   SPACE_PLAN_TEST_FREE      integer free bytes for every volume, or "unknown"
#   SPACE_PLAN_TEST_VOLUMES   JSON {"<path prefix>": "<volume name>", ...}
#                             (longest matching prefix wins) to fake volumes
STORAGE_GIB = 1 << 30
STORAGE_MARGIN = STORAGE_GIB
STORAGE_MODES = ("copy", "move", "replace")
STORAGE_TEST_FREE_ENV = "SPACE_PLAN_TEST_FREE"
STORAGE_TEST_VOLUMES_ENV = "SPACE_PLAN_TEST_VOLUMES"
STORAGE_ARCHIVE_SUFFIXES = (
    ".zip", ".tar", ".tar.gz", ".tgz", ".tar.bz2", ".tbz2", ".tar.xz", ".txz",
)


def storage_existing(path):
    """Nearest existing ancestor of path (absolute). Always returns a path."""
    cur = os.path.abspath(os.fspath(path))
    while not os.path.exists(cur):
        parent = os.path.dirname(cur)
        if parent == cur:
            break
        cur = parent
    return cur


def _storage_anchor(path):
    """Display root of path's volume: `C:\\` on Windows, `/` on POSIX."""
    drive, _ = os.path.splitdrive(os.path.abspath(os.fspath(path)))
    if drive:
        return drive + os.sep
    return os.sep


def _storage_test_volume(path):
    """Faked volume name from SPACE_PLAN_TEST_VOLUMES, or None."""
    raw = os.environ.get(STORAGE_TEST_VOLUMES_ENV)
    if not raw:
        return None
    try:
        data = json.loads(raw)
    except (TypeError, ValueError):
        return None
    pairs = data.items() if isinstance(data, dict) else data
    try:
        pairs = list(pairs)
    except TypeError:
        return None
    cur = os.path.normcase(os.path.abspath(os.fspath(path)))
    best = None
    for pair in pairs:
        if not (isinstance(pair, (list, tuple)) and len(pair) == 2):
            continue
        prefix, label = pair
        if not isinstance(prefix, str) or not isinstance(label, str) or not label:
            continue
        pref = os.path.normcase(os.path.abspath(prefix)).rstrip("\\/")
        if pref and (cur == pref or cur.startswith(pref + os.sep)):
            if best is None or len(pref) > best[0]:
                best = (len(pref), label)
    return best[1] if best else None


def storage_volume(path):
    """Volume holding `path` (nearest existing parent when it does not exist).

    Returns {"key": hashable identity, "anchor": display root, "sample": path
    used to read free space}. The file name is never included in `anchor`.
    """
    p = os.fspath(path)
    test = _storage_test_volume(p)
    anchor = _storage_anchor(p)
    sample = storage_existing(p)
    if test is not None:
        return {"key": ("test", test), "anchor": test, "sample": sample}
    try:
        return {"key": ("dev", os.stat(sample).st_dev), "anchor": anchor, "sample": sample}
    except OSError:
        drive, _ = os.path.splitdrive(os.path.abspath(p))
        return {"key": ("anchor", (drive or os.sep).lower()), "anchor": anchor, "sample": sample}


def storage_same_volume(a, b):
    """True when both paths resolve to the same volume (nearest existing parent)."""
    return storage_volume(a)["key"] == storage_volume(b)["key"]


def storage_free_bytes(path):
    """Free bytes on path's volume, or None when free space cannot be read.

    None means "unknown" and is never treated as fits by callers.
    """
    override = os.environ.get(STORAGE_TEST_FREE_ENV)
    if override is not None:
        text = str(override).strip().lower()
        if text in ("", "unknown", "none", "?", "null"):
            return None
        try:
            return max(0, int(override))
        except ValueError:
            return None
    try:
        return int(shutil.disk_usage(storage_existing(path)).free)
    except OSError:
        return None


def storage_archive_size(path):
    """(uncompressed_bytes, files) from a zip/tar index, or None when unavailable.

    Reads only the archive index (zip central directory / tar headers), never
    extracts files. Falls back to None on corrupt/unsupported archives.
    """
    low = os.fspath(path).lower()
    try:
        if low.endswith(".zip"):
            import zipfile
            with zipfile.ZipFile(path) as zf:
                infos = [i for i in zf.infolist() if not i.is_dir()]
            return sum(int(i.file_size or 0) for i in infos), len(infos)
        if low.endswith(tuple(s for s in STORAGE_ARCHIVE_SUFFIXES if s != ".zip")):
            import tarfile
            total = count = 0
            with tarfile.open(path, "r:*") as tf:
                for member in tf.getmembers():
                    if member.isfile():
                        total += int(member.size or 0)
                        count += 1
            return total, count
    except Exception:  # noqa: BLE001 - unreadable archive index just falls back
        return None
    return None


def _storage_scan_folder(root, archive_index=True):
    """(local_bytes, local_files, placeholder_bytes, placeholder_files) under root.

    Metadata only: os.scandir/stat, never reads a regular file's content.
    Symlinks and junctions are skipped (not followed). Archives count by their
    uncompressed index size when available.
    """
    local_bytes = local_files = ph_bytes = ph_files = 0
    stack = [root]
    while stack:
        folder = stack.pop()
        try:
            with os.scandir(folder) as it:
                children = list(it)
        except OSError:
            continue
        for child in children:
            try:
                if child.is_dir(follow_symlinks=False):
                    stack.append(child.path)
                    continue
                if not child.is_file(follow_symlinks=False):
                    continue
                st = child.stat(follow_symlinks=False)
            except OSError:
                continue
            size = int(st.st_size or 0)
            count = 1
            if archive_index:
                packed = storage_archive_size(child.path)
                if packed is not None:
                    size, count = int(packed[0]), int(packed[1])
            if is_placeholder(child.path, st):
                ph_bytes += size
                ph_files += count
            else:
                local_bytes += size
                local_files += count
    return local_bytes, local_files, ph_bytes, ph_files


def _storage_entry(entry, archive_index=True):
    """Normalize one source entry (path or dict) without reading file content."""
    dst = output = None
    explicit_size = explicit_files = explicit_placeholder = None
    if isinstance(entry, dict):
        path = entry.get("path") or entry.get("src")
        if not path:
            raise ValueError("storage source entry needs a path")
        dst = entry.get("dst")
        output = entry.get("output_bytes")
        explicit_size = entry.get("size")
        explicit_files = entry.get("files")
        explicit_placeholder = entry.get("placeholder")
    else:
        path = entry
    path = os.fspath(path)
    if explicit_size is not None:
        size = max(0, int(explicit_size))
        count = max(0, int(explicit_files)) if explicit_files is not None else 1
        placeholder = bool(explicit_placeholder) if explicit_placeholder is not None else False
        if explicit_placeholder is None and os.path.isfile(path):
            try:
                st = os.stat(path)
            except OSError:
                st = None
            if st is not None and is_placeholder(path, st):
                placeholder = True
        if placeholder:
            return {"path": path, "dst": dst, "output_bytes": output,
                    "local_bytes": 0, "files": 0,
                    "placeholder_bytes": size, "placeholders": count,
                    "charge": size}
        return {"path": path, "dst": dst, "output_bytes": output,
                "local_bytes": size, "files": count,
                "placeholder_bytes": 0, "placeholders": 0, "charge": size}
    if os.path.isdir(path):
        lb, lf, pb, pf = _storage_scan_folder(path, archive_index)
    else:
        lb = lf = pb = pf = 0
        try:
            st = os.stat(path)
        except OSError:
            st = None
        if st is not None and os.path.isfile(path):
            size = int(st.st_size or 0)
            count = 1
            if archive_index:
                packed = storage_archive_size(path)
                if packed is not None:
                    size, count = int(packed[0]), int(packed[1])
            if is_placeholder(path, st):
                pb, pf = size, count
            else:
                lb, lf = size, count
    return {"path": path, "dst": dst, "output_bytes": output,
            "local_bytes": lb, "files": lf,
            "placeholder_bytes": pb, "placeholders": pf, "charge": lb + pb}


def _storage_fmt_bytes(n):
    if n is None:
        return "unknown"
    return "%d bytes (%.2f GiB)" % (n, n / float(STORAGE_GIB))


def storage_preflight(sources, *, dest=None, work=None, backup=None, mode="copy",
                      output_bytes=None, margin=STORAGE_MARGIN, archive_index=True):
    """Read-only space forecast for a copy, move or replace operation.

    `sources`: iterable of paths or dicts {"path", "size"?, "files"?,
    "placeholder"?, "dst"?, "output_bytes"?}. Directories are measured
    recursively from metadata; archives use their uncompressed index size
    when available; cloud placeholders are counted separately.
    `dest` / `work` / `backup`: destination / staging / backup paths (they may
    not exist yet; the nearest existing parent decides their volume).
    `mode`: requested operation ("copy", "move" or "replace").
    Returns a JSON-serialisable dict; per volume and overall it reports source
    bytes/files, placeholders, free bytes (None = unknown), need for copy,
    move and replace, verdict ("fits", "only-move", "none") and bytes missing.
    Text/JSON outputs contain counts and bytes only, never file names.
    """
    if mode not in STORAGE_MODES:
        raise ValueError("mode must be one of: %s" % ", ".join(STORAGE_MODES))
    margin = 0 if margin is None else max(0, int(margin))
    if sources is None:
        sources = []
    if isinstance(sources, (str, bytes, os.PathLike)) or isinstance(sources, dict):
        sources = [sources]
    entries = [_storage_entry(s, archive_index) for s in sources]

    volumes = {}
    samples = {}
    target_vols = {m: set() for m in STORAGE_MODES}

    def vol(path):
        info = storage_volume(path)
        key = info["key"]
        if key not in volumes:
            volumes[key] = {
                "volume_key": key, "anchor": info["anchor"],
                "source_bytes": 0, "source_files": 0,
                "placeholder_bytes": 0, "placeholder_files": 0,
                "need_copy": 0, "need_move": 0, "need_replace": 0,
            }
            samples[key] = info["sample"]
        return key

    total_source = total_files = total_ph = total_ph_files = 0
    cross_volume = False
    for entry in entries:
        skey = vol(entry["path"])
        volumes[skey]["source_bytes"] += entry["local_bytes"]
        volumes[skey]["source_files"] += entry["files"]
        volumes[skey]["placeholder_bytes"] += entry["placeholder_bytes"]
        volumes[skey]["placeholder_files"] += entry["placeholders"]
        total_source += entry["local_bytes"]
        total_files += entry["files"]
        total_ph += entry["placeholder_bytes"]
        total_ph_files += entry["placeholders"]

        target = entry["dst"] or dest or (work if mode == "copy" else None)
        charge = entry["charge"]
        if mode == "copy":
            if not target:
                raise ValueError("copy needs a destination (dest or per-entry dst)")
            tkey = vol(target)
            target_vols["copy"].add(tkey)
            volumes[tkey]["need_copy"] += charge
            if work:
                wkey = vol(work)
                target_vols["copy"].add(wkey)
                if wkey != tkey:
                    volumes[wkey]["need_copy"] += charge
        elif mode == "move":
            if not target:
                raise ValueError("move needs a destination (dest or per-entry dst)")
            tkey = vol(target)
            target_vols["move"].add(tkey)
            if storage_same_volume(entry["path"], target):
                pass  # same-volume move is a rename: zero new bytes
            else:
                cross_volume = True
                volumes[tkey]["need_move"] += charge

    # copy/move needs are also reported for the unrequested mode so a caller
    # can print both costs (and compare them) from the same report.
    for entry in entries:
        target = entry["dst"] or dest or work
        if not target:
            continue
        tkey = vol(target)
        charge = entry["charge"]
        if mode != "copy":
            target_vols["copy"].add(tkey)
            volumes[tkey]["need_copy"] += charge
            if work:
                wkey = vol(work)
                target_vols["copy"].add(wkey)
                if wkey != tkey:
                    volumes[wkey]["need_copy"] += charge
        if mode != "move":
            target_vols["move"].add(tkey)
            if not storage_same_volume(entry["path"], target):
                cross_volume = True
                volumes[tkey]["need_move"] += charge

    # replace: originals stay in the backup; new space = estimated outputs.
    total_charge = sum(e["charge"] for e in entries)
    outputs = []
    for entry in entries:
        if entry["output_bytes"] is not None:
            outputs.append(max(0, int(entry["output_bytes"])))
        elif output_bytes is not None:
            outputs.append(None)  # allocated below
        else:
            outputs.append(entry["charge"])
    if output_bytes is not None and any(o is None for o in outputs):
        wanted = max(0, int(output_bytes))
        if total_charge > 0:
            assigned = 0
            for idx, entry in enumerate(entries):
                if outputs[idx] is not None:
                    assigned += outputs[idx]
                    continue
                if idx == len(entries) - 1:
                    out = max(0, wanted - assigned)
                else:
                    out = wanted * entry["charge"] // total_charge
                outputs[idx] = out
                assigned += out
        else:
            q, r = divmod(wanted, max(1, len(entries)))
            for idx in range(len(entries)):
                if outputs[idx] is None:
                    outputs[idx] = q + (1 if idx < r else 0)
    for entry, out in zip(entries, outputs):
        target = entry["dst"] or dest or entry["path"]
        tkey = vol(target)
        target_vols["replace"].add(tkey)
        volumes[tkey]["need_replace"] += max(0, int(out))
    if backup:
        bkey = vol(backup)
        target_vols["replace"].add(bkey)
        for entry in entries:
            if not storage_same_volume(entry["path"], backup):
                volumes[bkey]["need_replace"] += entry["charge"]

    # deterministic display labels: anchor, numbered only when shared
    ordered = sorted(volumes, key=lambda k: (volumes[k]["anchor"], str(k)))
    anchor_counts = {}
    for key in ordered:
        anchor_counts[volumes[key]["anchor"]] = anchor_counts.get(volumes[key]["anchor"], 0) + 1
    seen_anchor = {}
    free_by_key = {}
    vol_reports = []
    for key in ordered:
        info = volumes[key]
        anchor = info["anchor"]
        if anchor_counts[anchor] > 1:
            seen_anchor[anchor] = seen_anchor.get(anchor, 0) + 1
            label = "%s #%d" % (anchor, seen_anchor[anchor])
        else:
            label = anchor
        free = storage_free_bytes(samples[key])
        free_by_key[key] = free

        def fits(need):
            return free is not None and free >= need + margin

        def missing(need):
            if free is None:
                return None
            return max(0, need + margin - free)

        fc, fm, fr = fits(info["need_copy"]), fits(info["need_move"]), fits(info["need_replace"])
        if fc:
            verdict = "fits"
        elif fm:
            verdict = "only-move"
        else:
            verdict = "none"
        vol_reports.append({
            "volume": label,
            "anchor": anchor,
            "source_bytes": info["source_bytes"],
            "source_files": info["source_files"],
            "placeholder_bytes": info["placeholder_bytes"],
            "placeholder_files": info["placeholder_files"],
            "free_bytes": free,
            "free_status": "known" if free is not None else "unknown",
            "need_copy": info["need_copy"],
            "need_move": info["need_move"],
            "need_replace": info["need_replace"],
            "fits_copy": fc, "fits_move": fm, "fits_replace": fr,
            "missing_bytes": missing(info["need_copy"]),
            "missing_copy_bytes": missing(info["need_copy"]),
            "missing_move_bytes": missing(info["need_move"]),
            "missing_replace_bytes": missing(info["need_replace"]),
            "verdict": verdict,
        })

    def mode_result(m):
        keys = sorted(target_vols[m], key=lambda k: (volumes[k]["anchor"], str(k)))
        if not keys:
            return {"fits": True, "missing_bytes": 0}
        ok = True
        unknown = False
        missing_total = 0
        for key in keys:
            need = volumes[key]["need_" + m]
            free = free_by_key[key]
            if free is None:
                ok = False
                unknown = True
            elif free < need + margin:
                ok = False
                missing_total += need + margin - free
        return {"fits": ok, "missing_bytes": None if unknown else missing_total}

    mode_results = {m: mode_result(m) for m in STORAGE_MODES}
    if mode == "copy":
        if mode_results["copy"]["fits"]:
            verdict = "fits"
        elif mode_results["move"]["fits"]:
            verdict = "only-move"
        else:
            verdict = "none"
    else:
        verdict = "fits" if mode_results[mode]["fits"] else "none"

    notes = []
    if cross_volume:
        notes.append("source and destination are on different volumes: move also needs "
                     "the source size on the destination, so move does not save space "
                     "there; use a destination on the source volume.")
    if mode == "replace":
        notes.append("replace keeps the originals in the backup: new space is the "
                     "estimated outputs; replace alone does not free space (use batches "
                     "or a backup folder on another drive).")
    if total_ph_files:
        notes.append("%d cloud placeholder(s), %s: opening them downloads data and "
                     "they are counted separately." % (total_ph_files, _storage_fmt_bytes(total_ph)))
    unknown_vols = sum(1 for v in vol_reports if v["free_status"] == "unknown")
    if unknown_vols:
        notes.append("free space is unknown on %d volume(s): unknown is never treated "
                     "as fits." % unknown_vols)

    needs = {m: sum(v["need_" + m] for v in vol_reports) for m in STORAGE_MODES}
    report = {
        "mode": mode,
        "verdict": verdict,
        "fits": mode_results[mode]["fits"],
        "missing_bytes": mode_results[mode]["missing_bytes"],
        "missing": {m: mode_results[m]["missing_bytes"] for m in STORAGE_MODES},
        "modes": mode_results,
        "needs": needs,
        "source_bytes": total_source,
        "source_files": total_files,
        "placeholder_bytes": total_ph,
        "placeholder_files": total_ph_files,
        "total_source_bytes": total_source + total_ph,
        "margin_bytes": margin,
        "cross_volume": cross_volume,
        "move_saves_bytes": needs["copy"] - needs["move"],
        "volumes": vol_reports,
        "notes": notes,
    }
    return report


def storage_format_report(report):
    """Human text for a storage_preflight report: counts and bytes only."""
    needs = report.get("needs") or {}
    lines = [
        "storage preflight (%s): %d file(s), %s source (+ %d placeholder(s), %s); "
        "copy needs %s; move needs %s; replace needs %s; margin %s" % (
            report.get("mode", "copy"), report.get("source_files", 0),
            _storage_fmt_bytes(report.get("source_bytes", 0)),
            report.get("placeholder_files", 0),
            _storage_fmt_bytes(report.get("placeholder_bytes", 0)),
            _storage_fmt_bytes(needs.get("copy", 0)),
            _storage_fmt_bytes(needs.get("move", 0)),
            _storage_fmt_bytes(needs.get("replace", 0)),
            _storage_fmt_bytes(report.get("margin_bytes", STORAGE_MARGIN)),
        )
    ]
    for v in report.get("volumes", []):
        free = v.get("free_bytes")
        free_txt = "unknown" if free is None else "%s (%s)" % (
            _storage_fmt_bytes(free), v.get("free_status", "known"))
        lines.append(
            "  volume %s: source %d file(s), %s; placeholders %d file(s), %s; "
            "free %s; copy needs %s, move needs %s, replace needs %s -> %s" % (
                v["volume"], v["source_files"], _storage_fmt_bytes(v["source_bytes"]),
                v["placeholder_files"], _storage_fmt_bytes(v["placeholder_bytes"]),
                free_txt, _storage_fmt_bytes(v["need_copy"]),
                _storage_fmt_bytes(v["need_move"]),
                _storage_fmt_bytes(v["need_replace"]), v["verdict"],
            ))
    missing = report.get("missing_bytes")
    verdict_line = "verdict: %s (mode=%s)" % (report.get("verdict"), report.get("mode"))
    if missing is not None:
        verdict_line += " missing %s" % _storage_fmt_bytes(missing)
    lines.append(verdict_line)
    for note in report.get("notes") or []:
        lines.append("note: " + note)
    return "\n".join(lines)


def storage_format_costs(report):
    """Deterministic per-volume copy/move cost lines (no free bytes).

    Used by apply steps that must stay byte-identical for any --jobs N even
    when the disk's free bytes move between two runs.
    """
    lines = []
    for v in report.get("volumes", []):
        if not (v.get("need_copy") or v.get("need_move")):
            continue
        lines.append("space on %s: copy needs %s, move needs %s" % (
            v["volume"], _storage_fmt_bytes(v["need_copy"]),
            _storage_fmt_bytes(v["need_move"])))
    if not lines:
        needs = report.get("needs") or {}
        lines.append("space: copy needs %s, move needs %s" % (
            _storage_fmt_bytes(needs.get("copy", 0)),
            _storage_fmt_bytes(needs.get("move", 0))))
    return "\n".join(lines)


def _storage_cli(argv=None):
    """CLI: python3 -I medialib.py storage-preflight SRC... --dest DIR [--json]."""
    fix_stdio()
    import argparse
    ap = argparse.ArgumentParser(prog="medialib.py", allow_abbrev=False)
    ap.add_argument("command", choices=("storage-preflight",))
    ap.add_argument("sources", nargs="+")
    ap.add_argument("--dest", default=None)
    ap.add_argument("--work", default=None)
    ap.add_argument("--backup", default=None)
    ap.add_argument("--mode", choices=STORAGE_MODES, default="copy")
    ap.add_argument("--output-bytes", type=int, default=None)
    ap.add_argument("--margin-bytes", type=int, default=None)
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    report = storage_preflight(
        args.sources, dest=args.dest, work=args.work, backup=args.backup,
        mode=args.mode, output_bytes=args.output_bytes,
        margin=STORAGE_MARGIN if args.margin_bytes is None else args.margin_bytes)
    if args.json:
        print(json.dumps(report, sort_keys=True, ensure_ascii=False))
    else:
        print(storage_format_report(report))
    return 0


def no_replace_rename(src, dst):
    """Rename src to dst without ever replacing an existing dst.

    Windows os.rename refuses an existing target natively. On POSIX uses
    renameat2(RENAME_NOREPLACE) on Linux and renamex_np(RENAME_EXCL) on macOS;
    filesystems that reject the flag fall back to an atomic hard link + unlink
    for regular files (link fails with EEXIST if dst appears). When neither a
    no-replace rename flag nor a hard link is available the call fails with
    OSError(ENOTSUP) instead of a plain os.rename, which would overwrite dst
    on POSIX. Raises FileExistsError when dst exists and OSError otherwise.
    """
    src_s, dst_s = os.fspath(src), os.fspath(dst)
    if os.name == "nt":
        try:
            os.rename(src_s, dst_s)
            return
        except OSError as exc:
            if os.path.lexists(dst_s):
                raise FileExistsError(errno.EEXIST, os.strerror(errno.EEXIST), dst_s) from exc
            raise
    if os.path.lexists(dst_s):
        raise FileExistsError(errno.EEXIST, os.strerror(errno.EEXIST), dst_s)
    sysname = sys.platform
    flags = None
    func_name = None
    if sysname.startswith("linux"):
        func_name, flags = "renameat2", 1  # RENAME_NOREPLACE
    elif sysname == "darwin":
        func_name, flags = "renamex_np", 0x00000004  # RENAME_EXCL
    if func_name:
        try:
            import ctypes
            libc = ctypes.CDLL(None, use_errno=True)
            fn = getattr(libc, func_name, None)
            if fn is not None:
                ctypes.set_errno(0)
                if func_name == "renameat2":
                    fn.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int,
                                   ctypes.c_char_p, ctypes.c_uint]
                    fn.restype = ctypes.c_int
                    rc = fn(-100, os.fsencode(src_s), -100, os.fsencode(dst_s), flags)
                else:
                    fn.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_uint]
                    fn.restype = ctypes.c_int
                    rc = fn(os.fsencode(src_s), os.fsencode(dst_s), flags)
                if rc == 0:
                    return
                err = ctypes.get_errno()
                if err in (errno.EEXIST, errno.ENOTEMPTY):
                    raise FileExistsError(errno.EEXIST, os.strerror(err), dst_s)
                if err not in (errno.ENOSYS, errno.EINVAL, errno.ENOTSUP,
                               errno.EOPNOTSUPP):
                    raise OSError(err, os.strerror(err), src_s)
        except ImportError:
            pass
    if os.path.lexists(dst_s):
        raise FileExistsError(errno.EEXIST, os.strerror(errno.EEXIST), dst_s)
    # Fallback when the FS rejects renameat2/RENAME_EXCL: hard link + unlink
    # is an atomic no-replace for regular files (a dst created in between
    # makes link() fail with EEXIST instead of being overwritten; review gap
    # of #536). Directories/symlinks (or a FS without hard links) fall through
    # to the fail-closed error below: a plain os.rename can replace an
    # existing dst on POSIX (RENAME-FALLBACK #647).
    try:
        os.link(src_s, dst_s, follow_symlinks=False)
    except FileExistsError:
        raise FileExistsError(errno.EEXIST, os.strerror(errno.EEXIST), dst_s)
    except (OSError, NotImplementedError):
        pass
    else:
        try:
            os.unlink(src_s)
        except OSError:
            # Only roll back the link (unlink dst) after proving src still
            # exists as the same file. unlink(src) can remove src and still
            # raise (replayed/interrupted request): then dst is the only name
            # left and must be kept. Unknown/error states keep dst too.
            src_st = dst_st = None
            try:
                src_st = os.lstat(src_s)
            except OSError:
                pass
            try:
                dst_st = os.lstat(dst_s)
            except OSError:
                pass
            src_ino = getattr(src_st, "st_ino", 0) or 0
            dst_ino = getattr(dst_st, "st_ino", 0) or 0
            if src_ino and dst_ino and os.path.samestat(src_st, dst_st):
                try:
                    os.unlink(dst_s)
                except OSError:
                    pass
            raise
        return
    raise OSError(errno.ENOTSUP,
                  "no atomic no-replace rename available on this filesystem "
                  "(no renameat2/RENAME_EXCL and no hard links)", src_s)


# ------------------------------------------------------------ decoder stderr classification
# Shared by media-repair's diagnose.py and media-convert's full-decode gate
# (CONV-DECODE-NOISE #674, REPAIR-DECODE-FP #571): every skill must give the
# same broken/benign answer for the same ffmpeg stderr. Only real decoder-origin
# failures are errors; muxer/probe-only noise is informational. Keep this table
# and the helpers in this one place so the two skills cannot drift.
DECODE_LINES_MAX = 8
DECODE_LINE_CHARS = 300
DECODE_STRICTNESS = "-err_detect crccheck+bitstream+buffer"
# Muxer/probe-only noise: the null muxer complaining about equal consecutive
# dts on playable multi-stream files, ffmpeg's auto-inserted alphamerge filter
# on HEIC stills whose auxiliary layer differs by a pixel, and the mjpeg
# decoder walking embedded preview data (only benign with exit 0 and SOI/EOI).
MUXER_DTS_RE = re.compile(
    r"^\[(?:out#[^\]\s]*/)?null @ 0xADDR\] .*non monotonically increasing dts to muxer\b")
ALPHAMERGE_RE = re.compile(
    r"^\[Parsed_alphamerge_\d+ @ 0xADDR\] Input frame sizes do not match\b")
MJPEG_OVERREAD_RE = re.compile(r"^\[mjpeg @ 0xADDR\] overread \d+\b")
# Decoder tags whose errors mean only the audio stream is damaged (video
# decoded cleanly -> copy video, re-encode audio).
AUDIO_DECODERS = {
    "aac", "aac_at", "aac_fixed", "ac3", "eac3", "alac", "dca", "truehd",
    "flac", "mp3", "mp3adu", "mp3adufloat", "mp3float", "mp3on4",
    "mp3on4float", "opus", "libopus", "vorbis", "libvorbis", "wmav1", "wmav2",
}


def decode_scrub(line):
    """Replace volatile ffmpeg tokens (decoder context addresses) with a placeholder.

    Journals (scan.py diagnose.jsonl) must be byte-identical across runs,
    so raw `[mjpeg @ 0x...]` pointers can never be stored. Called on every
    stored decoder/ffprobe line. glibc printf %p yields `0x...`, but Windows
    MSVC printf %p has no 0x prefix (`[h264 @ 000001EF0211E140]`): both
    normalize to 0xADDR so resume/--jobs journals match on every OS.
    Idempotent: already-scrubbed 0xADDR is left alone.
    """
    line = re.sub(r"0[xX](?!ADDR\b)[0-9a-fA-F]+", "0xADDR", line)
    return re.sub(r"(\[[^\s\[\]@]+ @ )(?:0[xX])?[0-9a-fA-F]{4,}(?![0-9a-fA-F])",
                  r"\g<1>0xADDR", line)


def decode_scrub_line(line, path):
    """Scrub addresses and the diagnosed path (ffmpeg may echo it) for storage."""
    line = decode_scrub(line)
    if path:
        for p in (path, os.path.abspath(path)):
            if p:
                line = line.replace(p, "FILE")
    return line


def decode_lines_store(lines, max_n=DECODE_LINES_MAX):
    """First max_n unique lines, each truncated (stable across runs/OS)."""
    out, seen = [], set()
    for line in lines or []:
        line = (line or "").strip()[:DECODE_LINE_CHARS]
        if not line or line in seen:
            continue
        seen.add(line)
        out.append(line)
        if len(out) >= max_n:
            break
    return out


def decode_line_decoder(line):
    """Decoder tag of an ffmpeg log line (`[aac @ 0xADDR]`, `[aist#0:1/aac @ ...]`)."""
    m = re.match(r"^\[([^\]\s]+) @ 0xADDR\]", line or "")
    if not m:
        return ""
    tag = m.group(1)
    if "/" in tag:
        tag = tag.rsplit("/", 1)[1]
    if tag.startswith("dec:"):
        tag = tag[4:]
    return tag


def decode_jpeg_markers_ok(path, sig):
    """SOI at the start and EOI at the end (JPEG); embedded JPEG for HEIC/AVIF.

    The `[mjpeg] overread` line is only informational when ffmpeg exits 0 and
    the markers prove the main image (or the embedded preview) is intact
    (REPAIR-DECODE-FP #571). Only still-image signatures qualify: a video
    container with stray FF D8/FF D9 bytes in its payload (sig="video"/"mp4")
    must never turn a real overread into benign noise (#674 review).
    """
    if sig not in ("jpeg", "heic", "avif"):
        return False
    try:
        if sig == "jpeg":
            if os.path.getsize(path) < 4:
                return False
            with open(path, "rb") as f:
                if f.read(2) != b"\xff\xd8":
                    return False
                f.seek(-2, os.SEEK_END)
                return f.read(2) == b"\xff\xd9"
        seen_soi, prev = False, b""
        with open(path, "rb") as f:
            while True:
                chunk = f.read(1 << 20)
                if not chunk:
                    return False
                data = prev + chunk
                if not seen_soi:
                    i = data.find(b"\xff\xd8")
                    if i < 0:
                        prev = data[-1:]
                        continue
                    seen_soi = True
                    data = data[i + 2:]
                if b"\xff\xd9" in data:
                    return True
                prev = data[-1:]
    except OSError:
        return False


def decode_audio_only_errors(lines):
    """True when every tagged line is from an audio decoder (video clean)."""
    tags = [decode_line_decoder(l) for l in lines]
    audio = [t for t in tags if t in AUDIO_DECODERS or t.startswith("pcm_")]
    other = [t for t in tags if t and t not in AUDIO_DECODERS
             and not t.startswith("pcm_")]
    return bool(audio) and not other


def classify_decode_lines(lines, rc, sig, path):
    """Split scrubbed stderr lines into (real, benign, classes).

    Real decoder-origin lines stay errors; muxer/probe-only noise is benign.
    An overread line is benign only with exit 0 AND intact SOI/EOI markers.
    A non-zero exit with no real line is never OK (synthetic error line).
    """
    real, benign, classes = [], [], {}
    overread_ok = rc == 0 and decode_jpeg_markers_ok(path, sig)
    for line in lines or []:
        if MUXER_DTS_RE.search(line):
            benign.append(line)
            kind = "muxer_dts"
        elif ALPHAMERGE_RE.search(line):
            benign.append(line)
            kind = "alphamerge"
        elif MJPEG_OVERREAD_RE.search(line) and overread_ok and sig in ("jpeg", "heic", "avif"):
            benign.append(line)
            kind = "mjpeg_overread"
        else:
            real.append(line)
            kind = "decoder"
        classes[kind] = classes.get(kind, 0) + 1
    if rc != 0 and not real:
        real = list(lines) or ["ffmpeg exited with code %s" % rc]
        classes = {"decoder": len(real)}
        benign = []
    return real, benign, {k: v for k, v in classes.items() if v}


# ------------------------------------------------------------------ progress
QUIET_ENV = "MEDIA_QUIET"


def progress(msg, done, total=None, every=5.0, state=None):
    """One stderr progress line, throttled: `<skill>: <phase>: <done>[/<total>]`.

    `msg` already carries the skill + phase (English technical, NEVER a
    filename - SPEC 7.6 privacy: stderr may be watched, stdout/plan.json must
    stay byte-identical with or without progress). `total=None` means the total
    is unknown yet (streaming phase): print at most every `every` seconds; the
    caller prints the exact final line with total=done at the end. A known
    total reaching 100 % (`done >= total`) always prints, even inside the
    throttle window, and flushes.

    `state` is a dict owned by the CALLER (e.g. a local `{}` per loop) mapping
    msg -> last-print monotonic time; pass a fresh dict per test. `None` means
    one-shot: print unconditionally. There is deliberately no mutable default
    argument: throttle memory must never leak between callers.

    `MEDIA_QUIET` set (any value) silences progress. Quiet never touches
    stdout: tokens, dry-run text and plans are unaffected.
    """
    if os.environ.get(QUIET_ENV):
        return
    if total is not None and done >= total:
        pass  # final line always prints
    elif state is None:
        pass  # one-shot line
    else:
        now = time.monotonic()
        if now - state.get(msg, 0.0) < every:
            return
        state[msg] = now
    sys.stderr.write("%s: %s%s\n" % (msg, done, ("/%s" % total) if total is not None else ""))
    sys.stderr.flush()


if __name__ == "__main__":
    _storage_cli()
