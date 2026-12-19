#!/usr/bin/env python3
"""SEC-CORE-HARDENING (#394) for media-repair: SEC-CORE-07 walk symlink policy.

Fail-before: the old walk yields symlink files and descends/accepts symlinked
roots, while diagnose refuses only library targets. Run:
python3 -I plugins/media-repair/tests/test_sec_core.py
"""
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
    print("%d failure(s)" % len(FAILS))
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
