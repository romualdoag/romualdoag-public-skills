#!/usr/bin/env python3
"""X01: mutating scripts of media-organize must refuse any path inside a *.photoslibrary bundle.
SYNTHETIC fixtures only; nothing outside a temp dir is touched. Usage: python3 -I tests/test_photos_guard.py"""
import hashlib
import json
import os
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPTS = os.path.join(os.path.dirname(HERE), "skills", "media-organize", "scripts")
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


def plan(tmp, ops, dest):
    d = os.path.join(tmp, "plan")
    os.makedirs(d, exist_ok=True)
    groups, operations = [], []
    for i, (src, dst) in enumerate(ops):
        st = os.stat(src)
        groups.append({"main": "g%d" % i, "date": {"datetime": "2020-01-01T00:00:00"}})
        operations.append({"group": "g%d" % i, "src": src, "dst": dst, "size": st.st_size, "mtime": st.st_mtime})
    pj = os.path.join(d, "plan.json")
    with open(pj, "w") as fh:
        json.dump({"schema": 1, "tool": "media-organize",
                   "dest": dest, "groups": groups, "operations": operations}, fh)
    return pj


def main():
    with tempfile.TemporaryDirectory(prefix="x01-organize-") as tmp:
        a, b, have_link = fixture(tmp)
        if not have_link:
            print("SKIP symlink cases (cannot create symlinks here)")
        dest = os.path.join(tmp, "dest")
        os.makedirs(dest)
        lib = os.path.join(tmp, "lib")
        cases = {
            "source inside library": (a, os.path.join(dest, "a.jpg"), dest),
            "destination inside library (case-insensitive)": (b, os.path.join(lib, "Y.PhotosLibrary", "b.jpg"), dest),
            "source via symlink into library": (os.path.join(tmp, "link", "a.jpg"), os.path.join(dest, "a2.jpg"), dest),
            "destination via symlink into library": (b, os.path.join(tmp, "link", "new.jpg"), dest),
            "plan destination root inside library": (b, os.path.join(dest, "b.jpg"), os.path.join(lib, "X.photoslibrary")),
        }
        if not have_link:
            cases = {k: v for k, v in cases.items() if "symlink" not in k}
        for mode in ("copy", "move"):
            for label, (src, dst, root) in cases.items():
                pj = plan(tmp, [(src, dst)], root)
                before = snap(tmp, skip=(pj,))
                rc, out = run("apply.py", pj, "--mode", mode)
                refused("apply --mode %s, %s" % (mode, label), rc, out, before, snap(tmp, skip=(pj,)))
                check(not os.path.exists(os.path.join(tmp, "plan", "journal.jsonl")), "apply %s: no journal written" % label)
        jd = os.path.join(tmp, "jr")
        os.makedirs(jd)
        j = os.path.join(jd, "journal.jsonl")
        undo_cases = {
            "undo copy: dst inside library": {"action": "apply", "mode": "copy", "src": b, "dst": a, "sha256": sha(a), "dest_root": os.path.dirname(a)},
            "undo move: src via symlink into library": {"action": "apply", "mode": "move", "src": os.path.join(tmp, "link", "back.jpg"), "dst": b, "sha256": sha(b)},
        }
        if not have_link:
            undo_cases = {k: v for k, v in undo_cases.items() if "symlink" not in k}
        for label, rec in undo_cases.items():
            with open(j, "w") as fh:
                fh.write(json.dumps(rec) + "\n")
            before = snap(tmp, skip=(j,))
            rc, out = run("undo.py", j)
            refused(label, rc, out, before, snap(tmp, skip=(j,)))
    return finish()


if __name__ == "__main__":
    sys.exit(main())
