#!/usr/bin/env python3
"""X01: mutating scripts of media-repair must refuse any path inside a *.photoslibrary bundle.
SYNTHETIC fixtures only; nothing outside a temp dir is touched. Usage: python3 -I tests/test_photos_guard.py"""
import hashlib
import json
import os
import struct
import subprocess
import sys
import tempfile
import zlib

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPTS = os.path.join(os.path.dirname(HERE), "skills", "media-repair", "scripts")
FAILS = []


def check(cond, msg):
    print("%s  %s" % ("ok  " if cond else "FAIL", msg))
    if not cond:
        FAILS.append(msg)


def sha(p):
    with open(p, "rb") as fh:
        return hashlib.sha256(fh.read()).hexdigest()


def write_png(path, bad_crc=False):
    """Minimal 1x1 RGB PNG; bad_crc corrupts only the IEND checksum."""
    def chunk(ctype, data):
        crc = zlib.crc32(ctype + data) & 0xFFFFFFFF
        if bad_crc and ctype == b"IEND":
            crc ^= 0xFF
        return struct.pack(">I4s", len(data), ctype) + data + struct.pack(">I", crc)
    with open(path, "wb") as fh:
        fh.write(b"\x89PNG\r\n\x1a\n")
        fh.write(chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0)))
        fh.write(chunk(b"IDAT", zlib.compress(b"\x00\x00\x00\x00")))
        fh.write(chunk(b"IEND", b""))


def snap(*roots, skip=()):
    """{path: (sha256, mtime_ns)} for everything under roots (symlinks not followed)."""
    out = {}
    for r in roots:
        for d, dirs, files in os.walk(r):
            for f in files + dirs:
                p = os.path.join(d, f)
                if p in skip:
                    continue
                out[p] = (sha(p) if os.path.isfile(p) and not os.path.islink(p) else None,
                          os.lstat(p).st_mtime_ns)
    return out


def fixture(tmp):
    """Synthetic: lib/X.photoslibrary/originals/a.jpg, lib/Y.PhotosLibrary/ (empty), ok/b.jpg,
    link -> lib/X.photoslibrary/originals (a symlink whose own name looks harmless)."""
    a = os.path.join(tmp, "lib", "X.photoslibrary", "originals", "a.jpg")
    b = os.path.join(tmp, "ok", "b.jpg")
    for p, data in ((a, b"synthetic-a" * 50), (b, b"synthetic-b" * 50)):
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "wb") as fh:
            fh.write(data)
    os.makedirs(os.path.join(tmp, "lib", "Y.PhotosLibrary"), exist_ok=True)
    try:
        os.symlink(os.path.dirname(a), os.path.join(tmp, "link"))
    except OSError:
        return a, b, False  # no symlink privilege (Windows without dev mode): symlink cases skip
    return a, b, True


def run(script, *args):
    p = subprocess.run([sys.executable, "-I", os.path.join(SCRIPTS, script)] + list(args),
                       capture_output=True, text=True)
    return p.returncode, p.stdout + p.stderr


def refused(label, rc, out, before, after, word="Photos library"):
    check(rc != 0 and "REFUSED" in out.upper() and word.lower() in out.lower(),
          "%s: exit %s with a clear message" % (label, rc))
    check(before == after, "%s: nothing touched (sha256/mtime of every fixture unchanged)" % label)


def finish():
    print("%d failure(s)" % len(FAILS))
    return 1 if FAILS else 0


def main():
    with tempfile.TemporaryDirectory(prefix="x01-repair-") as tmp:
        a, b, have_link = fixture(tmp)
        if not have_link:
            print("SKIP symlink cases (cannot create symlinks here)")
        link = os.path.join(tmp, "link", "a.jpg")
        lib = os.path.join(tmp, "lib")
        h = sha(b)
        cases = {
            "ORIGINAL inside library": (a, b, []),
            "FIXED inside library": (b, a, []),
            "ORIGINAL via symlink into library": (link, b, []),
            "FIXED via symlink into library": (b, link, []),
            "--backup-dir inside library (case-insensitive)": (b, b, ["--backup-dir", os.path.join(lib, "Y.PhotosLibrary", "bk")]),
            "--backup-dir via symlink": (b, b, ["--backup-dir", os.path.join(tmp, "link", "bk")]),
        }
        if not have_link:
            cases = {k: v for k, v in cases.items() if "symlink" not in k}
        for label, (o, f, extra) in cases.items():
            before = snap(tmp)
            rc, out = run("replace_original.py", o, f, "--expect-sha256", h, *extra)
            refused("replace_original %s" % label, rc, out, before, snap(tmp))
        # no false positive: ordinary paths get past the guard (and fail later for other reasons)
        rc, out = run("replace_original.py", b, os.path.join(tmp, "ok", "missing.jpg"), "--expect-sha256", h)
        check("Photos library" not in out, "replace_original: ordinary paths are not flagged")
        # scan.py is read-only but must still refuse library roots (X01, R-PROG #129)
        with tempfile.TemporaryDirectory(prefix="x01-scan-out-") as outd:
            before = snap(tmp)
            rc, out = run("scan.py", os.path.join(lib, "X.photoslibrary"), "--out",
                           os.path.join(outd, "o"))
            refused("scan root inside library", rc, out, before, snap(tmp))
            before = snap(tmp)
            rc, out = run("scan.py", os.path.join(tmp, "ok"), "--out",
                           os.path.join(lib, "Y.PhotosLibrary", "o"))
            refused("scan --out inside library", rc, out, before, snap(tmp))
        # diagnose.py is read-only but must not read inside the bundle either
        before = snap(tmp)
        rc, out = run("diagnose.py", a, "--json")
        refused("diagnose input inside library", rc, out, before, snap(tmp))
        # png_fix_crc is stdlib-only but must still refuse INPUT and OUTPUT inside a
        # bundle before reading or creating anything (SEC-CORE-05)
        bad_png = os.path.join(tmp, "ok", "badcrc.png")
        write_png(bad_png)
        cases = [
            ("INPUT inside library", a, os.path.join(tmp, "out-src.png")),
            ("OUTPUT inside library", bad_png, os.path.join(lib, "X.photoslibrary", "out.png")),
            ("OUTPUT inside library (case-insensitive)", bad_png,
             os.path.join(lib, "Y.PhotosLibrary", "out.png")),
        ]
        if have_link:
            cases += [
                ("INPUT via symlink into library", link, os.path.join(tmp, "out-link1.png")),
                ("OUTPUT via symlink into library", bad_png, os.path.join(tmp, "link", "out.png")),
            ]
        for label, src, dst in cases:
            before = snap(tmp)
            rc, out = run("png_fix_crc.py", src, dst)
            refused("png_fix_crc %s" % label, rc, out, before, snap(tmp))
        fixed_png = os.path.join(tmp, "ok", "fixed.png")
        rc, out = run("png_fix_crc.py", bad_png, fixed_png)
        check(rc == 0 and os.path.isfile(fixed_png) and "Photos library" not in out,
              "png_fix_crc: ordinary paths are not flagged and output is written (rc %s)" % rc)
        with open(fixed_png, "rb") as fh:
            fdata = fh.read()
        iend = fdata.rfind(b"IEND")
        check(iend >= 4 and len(fdata) >= iend + 8 and struct.unpack(">I", fdata[iend - 4:iend])[0] == 0
              and struct.unpack(">I", fdata[iend + 4:iend + 8])[0] == (zlib.crc32(b"IEND") & 0xFFFFFFFF),
              "png_fix_crc: ordinary path output has the IEND CRC corrected")
        before = snap(tmp)
        rc, out = run("scan.py", os.path.join(tmp, "ok"), "--out", os.path.join(tmp, "scan-ok"))
        check(rc == 0 and "Photos library" not in out,
              "scan: ordinary paths are not flagged (rc %s)" % rc)
    return finish()


if __name__ == "__main__":
    sys.exit(main())
