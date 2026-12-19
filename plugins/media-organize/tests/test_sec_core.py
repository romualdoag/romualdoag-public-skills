#!/usr/bin/env python3
"""SEC-CORE-HARDENING (#394) for media-organize: SEC-CORE-06/07/08/09.

SYNTHETIC fixtures only, inside a temp dir. Every check fails on the pre-fix
behaviour and passes after:
  - scan --out/--cache inside *.photoslibrary refused before creating anything
  - walk (scan + recover_dates --search) refuses symlinked roots, prunes
    symlinked folders and skips symlink files via lstat; --search refuses a
    library root
  - apply ignores a pre-planted legacy fixed-suffix temp (regular file or
    symlink); undo never deletes legacy suffix files and only sweeps a
    journal-recorded unique owned temp
  - native-Windows SKILL text asks first before provisioning and uses
    win-setup.ps1 -VerifyOnly
Run: python3 -I plugins/media-organize/tests/test_sec_core.py
"""
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest.mock as mock

HERE = os.path.dirname(os.path.abspath(__file__))
PLUGIN = os.path.dirname(HERE)
SCRIPTS = os.path.join(PLUGIN, "skills", "media-organize", "scripts")
SKILL = os.path.join(PLUGIN, "skills", "media-organize", "SKILL.md")
FAILS = []
IO_REPARSE_TAG_MOUNT_POINT = 0xA0000003


class FakeStat:
    def __init__(self, **kw):
        self.__dict__.update(kw)


def fake_lstat_for(target, fake):
    """Patch os.lstat only for `target` (normalised abspath), real for the rest."""
    target = os.path.normcase(os.path.abspath(target))
    real = os.lstat

    def fake_lstat(path, *a, **k):
        try:
            key = os.path.normcase(os.path.abspath(os.fspath(path)))
        except TypeError:
            key = None
        if key == target:
            return fake
        return real(path, *a, **k)
    return mock.patch.object(os, "lstat", side_effect=fake_lstat)


def check(cond, msg):
    print("%s  %s" % ("ok  " if cond else "FAIL", msg))
    if not cond:
        FAILS.append(msg)


def run(script, *args, **kw):
    env = dict(os.environ, XDG_CACHE_HOME=kw.pop("xdg", os.path.join(os.getcwd(), ".xdg-unused")))
    p = subprocess.run([sys.executable, "-I", os.path.join(SCRIPTS, script)] + list(args),
                       capture_output=True, text=True, env=env)
    return p.returncode, p.stdout + p.stderr


def can_symlink(tmp):
    try:
        os.symlink(os.path.join(tmp, "nope"), os.path.join(tmp, "probe-link"))
        os.unlink(os.path.join(tmp, "probe-link"))
        return True
    except OSError:
        return False


def make_plan(tmp, src, dst, dest):
    d = os.path.join(tmp, "plan")
    os.makedirs(d, exist_ok=True)
    st = os.stat(src)
    pj = os.path.join(d, "plan.json")
    with open(pj, "w", encoding="utf-8") as fh:
        json.dump({"schema": 1, "tool": "media-organize", "dest": dest,
                   "groups": [{"main": "g0", "date": {"datetime": "2020-01-01T00:00:00"}}],
                   "operations": [{"group": "g0", "src": src, "dst": dst,
                                   "size": st.st_size, "mtime": st.st_mtime}]}, fh)
    return pj


def scan_photoslibrary_guard():
    with tempfile.TemporaryDirectory(prefix="sec394-org-06-") as tmp:
        xdg = os.path.join(tmp, "xdg")
        lib = os.path.join(tmp, "lib", "X.photoslibrary")
        os.makedirs(os.path.join(lib, "originals"))
        src = os.path.join(tmp, "src")
        os.makedirs(src)
        dest = os.path.join(tmp, "dest")
        os.makedirs(dest)
        out_in_lib = os.path.join(lib, "plan")
        rc, text = run("scan.py", src, "--dest", dest, "--out", out_in_lib, "--tz", "local",
                       "--min-age", "0", "--cache", "", xdg=xdg)
        check(rc != 0 and "photos library" in text.lower() and "REFUSED" in text.upper(),
              "SEC-CORE-06 organize scan --out inside *.photoslibrary refused (rc=%s): %s"
              % (rc, text[-200:]))
        check(not os.path.exists(out_in_lib),
              "SEC-CORE-06 organize scan --out inside library creates nothing")
        out_ok = os.path.join(tmp, "plan-ok")
        cache_in_lib = os.path.join(lib, "cache.sqlite3")
        rc, text = run("scan.py", src, "--dest", dest, "--out", out_ok, "--tz", "local",
                       "--min-age", "0", "--cache", cache_in_lib, xdg=xdg)
        check(rc != 0 and "photos library" in text.lower() and "REFUSED" in text.upper(),
              "SEC-CORE-06 organize scan --cache inside *.photoslibrary refused (rc=%s): %s"
              % (rc, text[-200:]))
        check(not os.path.exists(out_ok) and not os.path.exists(cache_in_lib),
              "SEC-CORE-06 organize scan --cache inside library creates nothing")


def walk_symlink_policy():
    sys.path.insert(0, SCRIPTS)
    import scan as oscan
    with tempfile.TemporaryDirectory(prefix="sec394-org-07-") as tmp:
        root = os.path.join(tmp, "src")
        outside = os.path.join(tmp, "outside")
        os.makedirs(root)
        os.makedirs(outside)
        real = os.path.join(root, "ok.jpg")
        with open(real, "wb") as fh:
            fh.write(b"ok")
        target = os.path.join(outside, "target.jpg")
        with open(target, "wb") as fh:
            fh.write(b"target")
        extdir = os.path.join(outside, "dir")
        os.makedirs(extdir)
        with open(os.path.join(extdir, "hidden.jpg"), "wb") as fh:
            fh.write(b"hidden")
        if not can_symlink(tmp):
            print("SKIP symlink cases (cannot create symlinks here)")
            return
        os.symlink(target, os.path.join(root, "link.jpg"))
        os.symlink(extdir, os.path.join(root, "linkdir"))
        os.symlink(root, os.path.join(tmp, "linkroot"))
        listed = [p for _r, p in oscan.walk([root])]
        check(real in listed, "SEC-CORE-07 organize walk still yields regular files")
        check(not any(os.path.basename(p) == "link.jpg" for p in listed),
              "SEC-CORE-07 organize walk skips symlink files via lstat")
        check(not any("linkdir" in p or "hidden.jpg" in p for p in listed),
              "SEC-CORE-07 organize walk never descends symlinked folders")
        raised = False
        try:
            list(oscan.walk([os.path.join(tmp, "linkroot")]))
        except SystemExit as e:
            raised = "symlink" in str(e.code).lower()
        check(raised, "SEC-CORE-07 organize walk refuses symlinked root")
        # CLI also refuses before creating --out
        out = os.path.join(tmp, "outlink")
        rc, text = run("scan.py", os.path.join(tmp, "linkroot"), "--dest",
                       os.path.join(tmp, "dest"), "--out", out, "--tz", "local",
                       "--min-age", "0", "--cache", "", xdg=os.path.join(tmp, "xdg"))
        check(rc != 0 and "symlink" in text.lower() and not os.path.exists(out),
              "SEC-CORE-07 organize scan CLI refuses symlinked root before makedirs")


def make_review_plan(tmp, item):
    pdir = os.path.join(tmp, "plan")
    os.makedirs(pdir, exist_ok=True)
    with open(os.path.join(pdir, "plan.json"), "w", encoding="utf-8") as fh:
        json.dump({"sources": [os.path.abspath(os.path.dirname(item))], "groups": []}, fh)
    with open(os.path.join(pdir, "review.csv"), "w", encoding="utf-8", newline="") as fh:
        fh.write("path,status,best_guess,best_source,flags,candidates,floor_year,approved_datetime\n")
        fh.write("%s,undated,,,,,,\n" % os.path.abspath(item))
    return pdir


def recover_search_guards():
    with tempfile.TemporaryDirectory(prefix="sec394-org-07r-") as tmp:
        lib = os.path.join(tmp, "lib")
        os.makedirs(lib)
        mystery = os.path.join(lib, "mystery.jpg")
        with open(mystery, "wb") as fh:
            fh.write(b"mystery-bytes")
        pdir = make_review_plan(tmp, mystery)
        search = os.path.join(tmp, "search")
        os.makedirs(search)
        if can_symlink(tmp):
            os.symlink(search, os.path.join(tmp, "searchlink"))
            rc, text = run("recover_dates.py", pdir, "--search", os.path.join(tmp, "searchlink"),
                           "--no-ocr", "--jobs", "1", "--tz", "local",
                           xdg=os.path.join(tmp, "xdg"))
            check(rc != 0 and "symlink" in text.lower(),
                  "SEC-CORE-07 recover_dates --search refuses symlinked root (rc=%s): %s"
                  % (rc, text[-200:]))
            check(not os.path.exists(os.path.join(pdir, "recovery.csv")),
                  "SEC-CORE-07 recover_dates symlink refusal happens before writing recovery.csv")
        plib = os.path.join(tmp, "Plib", "X.photoslibrary")
        os.makedirs(plib)
        rc, text = run("recover_dates.py", pdir, "--search", plib, "--no-ocr", "--jobs", "1",
                       "--tz", "local", xdg=os.path.join(tmp, "xdg"))
        check(rc != 0 and "photos library" in text.lower() and "REFUSED" in text.upper(),
              "SEC-CORE-07 recover_dates --search refuses *.photoslibrary root (rc=%s): %s"
              % (rc, text[-200:]))


def organize_temp_ownership():
    with tempfile.TemporaryDirectory(prefix="sec394-org-08-") as tmp:
        xdg = os.path.join(tmp, "xdg")
        # 1) apply must not overwrite a pre-existing user file matching the old fixed suffix
        src = os.path.join(tmp, "src", "a.jpg")
        os.makedirs(os.path.dirname(src))
        with open(src, "wb") as fh:
            fh.write(b"new-source-bytes")
        dest = os.path.join(tmp, "dest")
        os.makedirs(dest)
        dst = os.path.join(dest, "a.jpg")
        legacy = dst + ".media-organize-tmp"
        with open(legacy, "wb") as fh:
            fh.write(b"user-legacy-sentinel")
        pj = make_plan(tmp, src, dst, dest)
        rc, text = run("apply.py", pj, "--mode", "copy", "--apply", "--jobs", "1", xdg=xdg)
        ok = (rc == 0 and os.path.isfile(dst) and open(dst, "rb").read() == b"new-source-bytes"
              and os.path.isfile(legacy) and open(legacy, "rb").read() == b"user-legacy-sentinel")
        check(ok, "SEC-CORE-08 organize apply preserves a pre-existing legacy-suffix temp file")
        # 2) a pre-planted symlink at the old fixed suffix is never followed/overwritten
        if can_symlink(tmp):
            src2 = os.path.join(tmp, "src2", "b.jpg")
            os.makedirs(os.path.dirname(src2))
            with open(src2, "wb") as fh:
                fh.write(b"new-b-bytes")
            dest2 = os.path.join(tmp, "dest2")
            os.makedirs(dest2)
            victim = os.path.join(tmp, "victim.bin")
            with open(victim, "wb") as fh:
                fh.write(b"victim-original")
            dst2 = os.path.join(dest2, "b.jpg")
            link = dst2 + ".media-organize-tmp"
            os.symlink(victim, link)
            pj2 = os.path.join(tmp, "plan2.json")
            st = os.stat(src2)
            with open(pj2, "w", encoding="utf-8") as fh:
                json.dump({"schema": 1, "tool": "media-organize", "dest": dest2,
                           "groups": [{"main": "g0", "date": {"datetime": "2020-01-01T00:00:00"}}],
                           "operations": [{"group": "g0", "src": src2, "dst": dst2,
                                           "size": st.st_size, "mtime": st.st_mtime}]}, fh)
            rc, text = run("apply.py", pj2, "--mode", "copy", "--apply", "--jobs", "1", xdg=xdg)
            check(rc == 0 and os.path.isfile(dst2)
                  and open(dst2, "rb").read() == b"new-b-bytes"
                  and open(victim, "rb").read() == b"victim-original"
                  and os.path.islink(link),
                  "SEC-CORE-08 organize apply never follows a legacy-suffix symlink")
        # 3) undo pending ignores legacy suffix and sweeps only its own recorded temp
        udir = os.path.join(tmp, "undo")
        os.makedirs(udir)
        jsrc = os.path.join(udir, "s.jpg")
        with open(jsrc, "wb") as fh:
            fh.write(b"source-intact")
        jdst = os.path.join(udir, "d.jpg")
        jr = os.path.join(udir, "journal.jsonl")
        legacy2 = jdst + ".media-organize-tmp"
        with open(legacy2, "wb") as fh:
            fh.write(b"legacy-user-file")
        base = {"action": "pending", "dir": "apply", "mode": "copy", "group": "g0",
                "src": jsrc, "dst": jdst, "dest_root": udir,
                "time": "2026-01-01T00:00:00"}
        with open(jr, "w", encoding="utf-8") as fh:
            fh.write(json.dumps(base) + "\n")
        rc, text = run("undo.py", jr, "--jobs", "1", xdg=xdg)
        check(rc == 0 and os.path.isfile(legacy2)
              and open(legacy2, "rb").read() == b"legacy-user-file",
              "SEC-CORE-08 organize undo never deletes a legacy-suffix user file")
        owned = os.path.join(udir, ".d.jpg.media-organize-0123456789abcdef.tmp")
        with open(owned, "wb") as fh:
            fh.write(b"our-interrupted-temp")
        with open(jr, "w", encoding="utf-8") as fh:
            fh.write(json.dumps(dict(base, tmp=owned)) + "\n")
        rc, text = run("undo.py", jr, "--jobs", "1", xdg=xdg)
        check(rc == 0 and not os.path.lexists(owned) and os.path.isfile(jsrc),
              "SEC-CORE-08 organize undo sweeps a journal-recorded unique owned temp")


def docs_consent():
    text = open(SKILL, encoding="utf-8").read()
    check("ask the user first" in text.lower() and "win-setup.ps1 -VerifyOnly" in text
          and "provisioning" in text,
          "SEC-CORE-09 organize SKILL requires asking first and -VerifyOnly")


def walk_reparse_loop_policy():
    """DEDUP-PATH-ALIAS (#415): organize's shared walk must prune Windows
    directory junctions (mount-point reparse tag), skip a junction root and
    visit each directory identity once (loop/bind alias guard). Synthetic
    fake lstat lets this fail-before on every OS (old walk only checked
    S_ISLNK/islink, so it descended the junction/loop and accepted the root)."""
    sys.path.insert(0, SCRIPTS)
    import scan as oscan
    with tempfile.TemporaryDirectory(prefix="alias415-org-") as tmp:
        # 1) in-root junction directory is pruned
        root = os.path.join(tmp, "src")
        junc = os.path.join(root, "junc")
        os.makedirs(junc)
        with open(os.path.join(root, "ok.jpg"), "wb") as fh:
            fh.write(b"ok")
        with open(os.path.join(junc, "hidden.jpg"), "wb") as fh:
            fh.write(b"hidden")
        fake = FakeStat(st_mode=stat.S_IFDIR | 0o755, st_reparse_tag=IO_REPARSE_TAG_MOUNT_POINT,
                        st_dev=1, st_ino=2, st_nlink=1, st_size=0, st_mtime=0)
        with fake_lstat_for(junc, fake):
            listed = [p for _r, p in oscan.walk([root])]
        check(any(p.endswith("ok.jpg") for p in listed),
              "PATH-ALIAS organize walk still yields regular files")
        check(not any(os.path.basename(p) == "hidden.jpg" or "junc" in p for p in listed),
              "PATH-ALIAS organize walk prunes a junction directory (not descended)")

        # 2) loop/bind alias directory (same identity as root) is pruned
        root2 = os.path.join(tmp, "src2")
        loop = os.path.join(root2, "loop")
        os.makedirs(loop)
        with open(os.path.join(root2, "ok2.jpg"), "wb") as fh:
            fh.write(b"ok2")
        with open(os.path.join(loop, "inner.jpg"), "wb") as fh:
            fh.write(b"inner")
        real = os.lstat(root2)
        fake_loop = FakeStat(st_mode=stat.S_IFDIR | 0o755, st_reparse_tag=0,
                             st_dev=real.st_dev, st_ino=real.st_ino, st_nlink=1,
                             st_size=0, st_mtime=0)
        with fake_lstat_for(loop, fake_loop):
            listed2 = [p for _r, p in oscan.walk([root2])]
        check(not any(os.path.basename(p) == "inner.jpg" or "loop" in p for p in listed2),
              "PATH-ALIAS organize walk prunes a repeated directory identity (loop/alias)")

        # 3) junction root is refused
        fake_root = FakeStat(st_mode=stat.S_IFDIR | 0o755,
                             st_reparse_tag=IO_REPARSE_TAG_MOUNT_POINT,
                             st_dev=1, st_ino=2, st_nlink=1, st_size=0, st_mtime=0)
        raised = False
        with fake_lstat_for(root, fake_root):
            try:
                list(oscan.walk([root]))
            except SystemExit as e:
                raised = "junction" in str(e.code).lower()
        check(raised, "PATH-ALIAS organize walk refuses a junction scan root")


def main():
    scan_photoslibrary_guard()
    walk_symlink_policy()
    walk_reparse_loop_policy()
    recover_search_guards()
    organize_temp_ownership()
    docs_consent()
    print("%d failure(s)" % len(FAILS))
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
