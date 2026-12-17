#!/usr/bin/env python3
"""X01: mutating scripts of media-repair must refuse any path inside a *.photoslibrary bundle.
SYNTHETIC fixtures only; nothing outside a temp dir is touched. Usage: python3 -I tests/test_photos_guard.py"""
import hashlib
import json
import os
import subprocess
import sys
import tempfile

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
        before = snap(tmp)
        rc, out = run("scan.py", os.path.join(tmp, "ok"), "--out", os.path.join(tmp, "scan-ok"))
        check(rc == 0 and "Photos library" not in out,
              "scan: ordinary paths are not flagged (rc %s)" % rc)
    return finish()


if __name__ == "__main__":
    sys.exit(main())
