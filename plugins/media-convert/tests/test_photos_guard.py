#!/usr/bin/env python3
"""X01: mutating scripts of media-convert must refuse any path inside a *.photoslibrary bundle.
SYNTHETIC fixtures only; nothing outside a temp dir is touched. Usage: python3 -I tests/test_photos_guard.py"""
import hashlib
import json
import os
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPTS = os.path.join(os.path.dirname(HERE), "skills", "media-convert", "scripts")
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

import shutil

sys.path.insert(0, SCRIPTS)


def mkplan(tmp, src_rel, target_rel, settings=None):
    import scan as sc
    p = os.path.join(tmp, src_rel)
    st = os.stat(p)
    s = {"output": "replace", "backup_dir": "media-convert-backup", "deinterlace": "none"}
    s.update(settings or {})
    item = {"id": "i1", "root": 0, "src": src_rel, "target": target_rel, "rule": "R1", "class": "remux",
            "size": st.st_size, "mtime_ns": st.st_mtime_ns, "sha256": sha(p)}
    d = os.path.join(tmp, "plan")
    os.makedirs(d, exist_ok=True)
    jp = os.path.join(d, "journal.jsonl")
    if os.path.exists(jp):
        os.remove(jp)
    with open(os.path.join(d, "plan.json"), "w") as fh:
        json.dump({"settings": s, "roots": [tmp], "references": [], "items": [item],
                   "tool_versions": sc.tool_versions("ffmpeg", "ffprobe")}, fh)
    return d


def main():
    if not all(shutil.which(t) for t in ("ffmpeg", "ffprobe", "exiftool")):
        print("SKIP  ffmpeg/ffprobe/exiftool missing")
        return 0
    with tempfile.TemporaryDirectory(prefix="x01-convert-") as tmp:
        a, b, have_link = fixture(tmp)
        if not have_link:
            print("SKIP symlink cases (cannot create symlinks here)")
        lib, ok = os.path.join(tmp, "lib"), os.path.join(tmp, "ok")
        cases = [
            ("source inside library", "lib/X.photoslibrary/originals/a.jpg", "ok/a.mp4", None),
            ("source via symlink", "link/a.jpg", "ok/a.mp4", None),
            ("target inside library (case-insensitive)", "ok/b.jpg", "lib/Y.PhotosLibrary/b.mp4", None),
            ("target via symlink", "ok/b.jpg", "link/b.mp4", None),
            ("backup folder inside library", "ok/b.jpg", "ok/b.mp4", {"backup_dir": os.path.join(lib, "Y.PhotosLibrary", "bk")}),
            ("backup folder via symlink", "ok/b.jpg", "ok/b.mp4", {"backup_dir": os.path.join(tmp, "link", "bk")}),
        ]
        if not have_link:
            cases = [c for c in cases if "symlink" not in c[0]]
        for label, src, tgt, st in cases:
            pd = mkplan(tmp, src, tgt, st)
            before = snap(lib, ok)
            rc, out = run("apply.py", pd, "--apply")
            jp = os.path.join(pd, "journal.jsonl")
            if os.path.exists(jp):
                with open(jp) as fh:
                    out += fh.read()
            refused("apply %s" % label, rc, out, before, snap(lib, ok), word="photoslibrary")
        pd = os.path.join(tmp, "plan")
        jp = os.path.join(pd, "journal.jsonl")
        undo_cases = (
            ("undo: target inside library", {"src": b, "target": a, "backup": None}),
            ("undo: backup inside library", {"src": b, "target": b, "backup": a}),
            ("undo: src via symlink into library", {"src": os.path.join(tmp, "link", "a.jpg"), "target": b, "backup": None}),
        )
        if not have_link:
            undo_cases = [c for c in undo_cases if "symlink" not in c[0]]
        for label, rec in undo_cases:
            rec.update({"op": "convert", "status": "done", "id": "u1", "mode": "beside",
                        "target_sha256": sha(rec["target"]), "backup_sha256": None, "src_sha256": None})
            with open(jp, "w") as fh:
                fh.write(json.dumps(rec) + "\n")
            before = snap(tmp, skip=(jp,))
            rc, out = run("undo.py", pd)
            refused(label, rc, out, before, snap(tmp, skip=(jp,)))

        # SEC-CORE-04 (#393): read-only scan must still refuse library roots
        # (including a symlinked root), and --out/--cache/--backup-dir inside a
        # bundle must be refused before anything is read or written.
        out_outside = os.path.join(tmp, "scan-outside")
        scan_cases = [
            ("scan root inside library",
             [os.path.join(lib, "X.photoslibrary"), "--out", out_outside]),
            ("scan --out inside library (case-insensitive)",
             [ok, "--out", os.path.join(lib, "Y.PhotosLibrary", "o")]),
            ("scan --cache inside library",
             [ok, "--out", out_outside, "--cache",
              os.path.join(lib, "Y.PhotosLibrary", "cache.sqlite3")]),
            ("scan --backup-dir inside library",
             [ok, "--out", out_outside, "--backup-dir",
              os.path.join(lib, "Y.PhotosLibrary", "bk")]),
        ]
        if have_link:
            scan_cases += [
                ("scan root via symlink into library",
                 [os.path.join(tmp, "link"), "--out", out_outside]),
                ("scan --out via symlink into library",
                 [ok, "--out", os.path.join(tmp, "link", "o")]),
            ]
        for label, args in scan_cases:
            argv = list(args)
            if "--cache" not in argv:
                argv += ["--cache", ""]
            before = snap(tmp)
            rc, out = run("scan.py", *(argv + ["--progress", "off"]))
            refused(label, rc, out, before, snap(tmp))
        if have_link:
            # an ordinary symlinked root is refused too (never followed), with a
            # message that names the symlink rather than a Photos library.
            link_ok = os.path.join(tmp, "oklink")
            try:
                os.symlink(ok, link_ok)
            except OSError:
                link_ok = None
            if link_ok:
                before = snap(tmp)
                rc, out = run("scan.py", link_ok, "--out", os.path.join(tmp, "scan-link-out"),
                              "--cache", "", "--progress", "off")
                check(rc != 0 and "REFUSED" in out.upper() and "symlink" in out.lower(),
                      "scan symlink root (ordinary target): refused as symlink (rc %s)" % rc)
                check(before == snap(tmp), "scan symlink root (ordinary target): nothing touched")
        out_ok = os.path.join(tmp, "scan-ok-out")
        rc, out = run("scan.py", ok, "--out", out_ok, "--cache", "", "--progress", "off")
        check(rc == 0 and "Photos library" not in out,
              "scan: ordinary paths are not flagged (rc %s)" % rc)
        check(os.path.isfile(os.path.join(out_ok, "plan.json")),
              "scan: ordinary paths still write plan.json")
        # plan dir inside a bundle is refused before apply/undo read or write it
        bad_pd = os.path.join(lib, "Y.PhotosLibrary", "plan_in")
        os.makedirs(bad_pd, exist_ok=True)
        before = snap(tmp)
        rc, out = run("apply.py", bad_pd)
        refused("apply plan dir inside library", rc, out, before, snap(tmp))
        before = snap(tmp)
        rc, out = run("undo.py", bad_pd)
        refused("undo plan dir inside library", rc, out, before, snap(tmp))
    return finish()


if __name__ == "__main__":
    sys.exit(main())
