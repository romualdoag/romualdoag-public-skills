#!/usr/bin/env python3
"""SEC-CORE-HARDENING (#394) for media-repair: SEC-CORE-07 walk symlink policy.

Fail-before: the old walk yields symlink files and descends/accepts symlinked
roots, while diagnose refuses only library targets. Run:
python3 -I plugins/media-repair/tests/test_sec_core.py
"""
import os
import stat
import subprocess
import sys
import tempfile
import unittest.mock as mock

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPTS = os.path.join(os.path.dirname(HERE), "skills", "media-repair", "scripts")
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


def can_symlink(tmp):
    try:
        os.symlink(os.path.join(tmp, "nope"), os.path.join(tmp, "probe-link"))
        os.unlink(os.path.join(tmp, "probe-link"))
        return True
    except OSError:
        return False


def main():
    sys.path.insert(0, SCRIPTS)
    import scan as rscan
    with tempfile.TemporaryDirectory(prefix="sec394-repair-07-") as tmp:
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
        else:
            os.symlink(target, os.path.join(root, "link.jpg"))
            os.symlink(extdir, os.path.join(root, "linkdir"))
            linkroot = os.path.join(tmp, "linkroot")
            os.symlink(root, linkroot)
            listed = list(rscan.walk([root]))
            check(real in listed, "SEC-CORE-07 repair walk still yields regular files")
            check(not any(os.path.basename(p) == "link.jpg" for p in listed),
                  "SEC-CORE-07 repair walk skips symlink files via lstat")
            check(not any("linkdir" in p or "hidden.jpg" in p for p in listed),
                  "SEC-CORE-07 repair walk never descends symlinked folders")
            raised = False
            try:
                list(rscan.walk([linkroot]))
            except SystemExit as e:
                raised = "symlink" in str(e.code).lower()
            check(raised, "SEC-CORE-07 repair walk refuses symlinked root")
            out = os.path.join(tmp, "out")
            p = subprocess.run([sys.executable, "-I", os.path.join(SCRIPTS, "scan.py"),
                                linkroot, "--out", out, "--no-cache", "--jobs", "1"],
                               capture_output=True, text=True,
                               env=dict(os.environ, XDG_CACHE_HOME=os.path.join(tmp, "xdg")))
            text = p.stdout + p.stderr
            check(p.returncode != 0 and "symlink" in text.lower() and not os.path.exists(out),
                  "SEC-CORE-07 repair scan CLI refuses symlinked root before makedirs (rc=%s): %s"
                  % (p.returncode, text[-200:]))
        walk_reparse_loop_policy()
    print("%d failure(s)" % len(FAILS))
    return 1 if FAILS else 0


def walk_reparse_loop_policy():
    """DEDUP-PATH-ALIAS (#415): repair's shared walk prunes junction dirs,
    loop/bind repeated identities and refuses a junction root (fake lstat is
    cross-platform; old walk only checked S_ISLNK)."""
    sys.path.insert(0, SCRIPTS)
    import scan as rscan
    with tempfile.TemporaryDirectory(prefix="alias415-rep-") as tmp:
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
            listed = list(rscan.walk([root]))
        check(any(p.endswith("ok.jpg") for p in listed),
              "PATH-ALIAS repair walk still yields regular files")
        check(not any("hidden.jpg" in p or "junc" in p for p in listed),
              "PATH-ALIAS repair walk prunes a junction directory")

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
            listed2 = list(rscan.walk([root2]))
        check(not any("inner.jpg" in p or "loop" in p for p in listed2),
              "PATH-ALIAS repair walk prunes a repeated directory identity")

        fake_root = FakeStat(st_mode=stat.S_IFDIR | 0o755,
                             st_reparse_tag=IO_REPARSE_TAG_MOUNT_POINT,
                             st_dev=1, st_ino=2, st_nlink=1, st_size=0, st_mtime=0)
        raised = False
        with fake_lstat_for(root, fake_root):
            try:
                list(rscan.walk([root]))
            except SystemExit as e:
                raised = "junction" in str(e.code).lower()
        check(raised, "PATH-ALIAS repair walk refuses a junction scan root")


if __name__ == "__main__":
    sys.exit(main())
