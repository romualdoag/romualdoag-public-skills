#!/usr/bin/env python3
"""DEDUP-PATH-ALIAS (#415): the same physical file through two paths is ONE unit.

Fail-before (each test asserts behaviour that the pre-fix scripts break):
- a hard-link alias (two names, one inode) used to form an exact group and
  `apply.py --apply` quarantined one of its names;
- a hand-made schema-2 plan whose keeper and loser are the same physical file
  (different paths, same inode/realpath) used to be applied instead of refused;
- a Windows junction directory (reparse tag == IO_REPARSE_TAG_MOUNT_POINT) is
  not S_ISLNK: old walk followed it, so an in-root alias became an exact group,
  a junction root was scanned, and a `sub -> ..` junction loop multiplied units;
- Windows local paths via admin share `\\\\localhost\\C$` / `subst` drive formed
  exact groups with the local path (conditional on availability, skip reason
  printed / skipTest);
- POSIX hard links are the always-available identity case; a bind mount is
  tested when the process can mount (root), otherwise skipped with reason;
- cloud-placeholder reparse points (OneDrive/iCloud) must NOT be treated as
  junctions: walk still yields them for the whole-unit placeholder gate.

SYNTHETIC fixtures only in a temp dir. P7: XDG cache points at the temp dir.
Run: python3 -I plugins/media-dedup/tests/test_path_alias.py
"""
import base64
import hashlib
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
import unittest.mock as mock

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPTS = os.path.join(os.path.dirname(HERE), "skills", "media-dedup", "scripts")
sys.path.insert(0, SCRIPTS)
import medialib as ml  # noqa: E402
import scan as dscan  # noqa: E402

HAVE_EXIFTOOL = bool(shutil.which("exiftool"))
# 1x1 PNG (valid signature + IHDR/IDAT/IEND) - enough for --exact-only scans.
PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAusB9Y9Zl1sAAAAASUVORK5CYII=")
IO_REPARSE_TAG_MOUNT_POINT = 0xA0000003
IO_REPARSE_TAG_CLOUD = 0x9000001A


def write_png(path, data=PNG):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as fh:
        fh.write(data)
    return path


def sha256(path):
    with open(path, "rb") as fh:
        return hashlib.sha256(fh.read()).hexdigest()


def read_text(path):
    with open(path, encoding="utf-8") as fh:
        return fh.read()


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


def make_alias_plan(tmp, lib, keeper, loser):
    """Hand-made schema-2 plan with keeper/loser as distinct paths of one file."""
    out = os.path.join(tmp, "hand-plan")
    os.makedirs(out, exist_ok=True)
    st = os.stat(keeper)
    digest = sha256(keeper)

    def member(path, keep):
        return {"path": path, "keep": keep, "keeper": keep, "reference": False,
                "reason": "keeper" if keep else "loser", "why": "exact",
                "evidence": [], "w": 1, "h": 1, "size": st.st_size, "duration": 0.0,
                "codec": "", "dto": "", "gps": False, "transcoded": False, "make": "",
                "sidecar_people": False, "sidecars": [], "live": [], "root": lib,
                "sidecar_dto": ""}

    plan = {
        "schema": 2, "roots": [lib], "reference": [],
        "manifest": {p: {"size": st.st_size, "mtime_ns": st.st_mtime_ns,
                         "sha256": digest} for p in (keeper, loser)},
        "groups": [{"tier": "exact", "keeper": keeper,
                    "members": [member(keeper, True), member(loser, False)],
                    "metadata_hints": []}],
    }
    path = os.path.join(out, "plan.json")
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(plan, fh)
    return path


class Tmp(unittest.TestCase):
    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp(prefix="dedup_alias_"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.env = dict(os.environ, XDG_CACHE_HOME=os.path.join(self.tmp, "xdg"))

    def p(self, *parts):
        return os.path.join(self.tmp, *parts)

    def run_scan(self, roots, out, extra=(), timeout=120):
        cmd = [sys.executable, "-I", os.path.join(SCRIPTS, "scan.py")] + list(roots)
        cmd += ["--out", out, "--min-age", "0", "--exact-only", "--no-thumbs",
                "--cache", ""] + list(extra)
        return subprocess.run(cmd, capture_output=True, text=True, env=self.env,
                              timeout=timeout)

    def load_plan(self, out):
        with open(os.path.join(out, "plan.json"), encoding="utf-8") as fh:
            return json.load(fh)


class AliasCore(Tmp):
    """Identity collapse in scan and the apply-time last line of defence."""

    @unittest.skipUnless(HAVE_EXIFTOOL, "needs exiftool")
    def test_hardlink_alias_not_grouped_and_reported(self):
        lib = self.p("lib")
        os.makedirs(lib)
        real = write_png(os.path.join(lib, "only.png"))
        alias = os.path.join(lib, "same-file.png")
        try:
            os.link(real, alias)
        except OSError as exc:
            self.skipTest("hard links unavailable: %s" % exc)
        out = self.p("out")
        r = self.run_scan([lib], out)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        plan = self.load_plan(out)
        self.assertEqual(plan["groups"], [],
                         "the same physical file must never form a duplicate group")
        als = plan.get("aliases", [])
        self.assertEqual(len(als), 1, "the second path must be reported as an alias")
        self.assertEqual({als[0]["path"], als[0]["kept"]}, {real, alias})
        self.assertEqual(list(plan["files"]), [als[0]["kept"]])
        sk = {s["path"]: s["reason"] for s in plan["skipped"]}
        self.assertIn(als[0]["path"], sk)
        self.assertIn("path alias", sk[als[0]["path"]])
        self.assertIn("aliases (same physical file, counted once): 1",
                      read_text(os.path.join(out, "summary.txt")))
        self.assertTrue(os.path.isfile(real) and os.path.isfile(alias))

    @unittest.skipUnless(HAVE_EXIFTOOL, "needs exiftool")
    def test_reference_alias_representative_preferred(self):
        """When the same physical file is both in a scan root and a reference
        path, the reference spelling is the representative (protection survives)."""
        root = self.p("root")
        ref = self.p("ref")
        os.makedirs(root)
        os.makedirs(ref)
        a = write_png(os.path.join(root, "a.png"))
        b = os.path.join(ref, "a-ref.png")
        try:
            os.link(a, b)
        except OSError as exc:
            self.skipTest("hard links unavailable: %s" % exc)
        out = self.p("out")
        r = self.run_scan([root], out, extra=["--reference", ref])
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        plan = self.load_plan(out)
        self.assertEqual(plan["groups"], [])
        als = plan.get("aliases", [])
        self.assertEqual(len(als), 1)
        # The reference path is preferred as kept; root path becomes alias.
        self.assertEqual(als[0]["kept"], b)
        self.assertEqual(als[0]["path"], a)

    def test_handmade_plan_same_physical_keeper_loser_refused(self):
        lib = self.p("lib")
        os.makedirs(lib)
        keeper = write_png(os.path.join(lib, "keeper.png"))
        loser = os.path.join(lib, "alias.png")
        try:
            os.link(keeper, loser)
        except OSError as exc:
            self.skipTest("hard links unavailable: %s" % exc)
        plan = make_alias_plan(self.tmp, lib, keeper, loser)
        r = subprocess.run([sys.executable, "-I", os.path.join(SCRIPTS, "apply.py"),
                            plan, "--apply"], capture_output=True, text=True, env=self.env)
        self.assertEqual(r.returncode, 3, r.stdout + r.stderr)
        self.assertIn("same physical file", r.stdout)
        self.assertIn("path alias", r.stdout)
        self.assertTrue(os.path.isfile(keeper) and os.path.isfile(loser))
        self.assertFalse(os.path.exists(os.path.join(lib, "_duplicados")))

    def test_handmade_plan_keeper_equals_loser_same_path_refused(self):
        lib = self.p("lib")
        os.makedirs(lib)
        only = write_png(os.path.join(lib, "only.png"))
        plan = make_alias_plan(self.tmp, lib, only, only)
        r = subprocess.run([sys.executable, "-I", os.path.join(SCRIPTS, "apply.py"),
                            plan, "--apply"], capture_output=True, text=True, env=self.env)
        self.assertEqual(r.returncode, 3, r.stdout + r.stderr)
        self.assertTrue(os.path.isfile(only))
        self.assertFalse(os.path.exists(os.path.join(lib, "_duplicados")))


class WalkBytes(Tmp):
    """The shared walk policy on synthetic stats (runs on every OS)."""

    def test_fake_junction_dir_pruned_and_reported(self):
        lib = self.p("lib")
        os.makedirs(os.path.join(lib, "junc"))
        write_png(os.path.join(lib, "ok.png"))
        inner = write_png(os.path.join(lib, "junc", "inner.png"))
        junc = os.path.join(lib, "junc")
        fake = FakeStat(st_mode=stat.S_IFDIR | 0o755, st_reparse_tag=IO_REPARSE_TAG_MOUNT_POINT,
                        st_dev=1, st_ino=2, st_nlink=1, st_size=0, st_mtime=0)
        with fake_lstat_for(junc, fake):
            files, skipped = dscan.walk([lib], 0)
        listed = [f[1] for f in files]
        self.assertFalse(any("inner.png" in p for p in listed),
                         "junction folder was descended into: %r" % listed)
        reasons = [r for p, r in skipped if p == junc]
        self.assertTrue(reasons and "junction" in reasons[0].lower(),
                        "junction folder must be reported as skipped: %r" % skipped)

    def test_fake_junction_root_skipped(self):
        lib = self.p("lib")
        write_png(os.path.join(lib, "ok.png"))
        fake = FakeStat(st_mode=stat.S_IFDIR | 0o755, st_reparse_tag=IO_REPARSE_TAG_MOUNT_POINT,
                        st_dev=1, st_ino=2, st_nlink=1, st_size=0, st_mtime=0)
        with fake_lstat_for(lib, fake):
            files, skipped = dscan.walk([lib], 0)
        self.assertEqual(files, [], "junction root was followed")
        self.assertTrue(any(p == lib and "junction" in r.lower() for p, r in skipped),
                        "junction root not reported: %r" % skipped)

    def test_fake_directory_identity_loop_pruned(self):
        lib = self.p("lib")
        loop = os.path.join(lib, "loop")
        os.makedirs(loop)
        write_png(os.path.join(lib, "ok.png"))
        write_png(os.path.join(loop, "inner.png"))
        real = os.lstat(lib)
        fake = FakeStat(st_mode=stat.S_IFDIR | 0o755, st_reparse_tag=0,
                        st_dev=real.st_dev, st_ino=real.st_ino, st_nlink=1,
                        st_size=0, st_mtime=0)
        with fake_lstat_for(loop, fake):
            files, skipped = dscan.walk([lib], 0)
        listed = [f[1] for f in files]
        self.assertFalse(any("inner.png" in p for p in listed),
                         "loop directory (same identity as root) was descended into")
        reasons = [r for p, r in skipped if p == loop]
        self.assertTrue(reasons and "loop or alias" in reasons[0].lower(),
                        "loop/alias skip reason missing: %r" % skipped)

    def test_cloud_placeholder_reparse_is_not_a_junction(self):
        lib = self.p("cloud")
        os.makedirs(lib)
        cloud = write_png(os.path.join(lib, "placeholder.png"))
        st = os.lstat(cloud)
        fake = FakeStat(st_mode=st.st_mode, st_dev=st.st_dev, st_ino=st.st_ino,
                        st_nlink=st.st_nlink, st_size=st.st_size, st_mtime=st.st_mtime,
                        st_reparse_tag=IO_REPARSE_TAG_CLOUD,
                        st_file_attributes=0x00400000)
        self.assertTrue(ml.is_placeholder(cloud, fake),
                        "cloud placeholder attributes must stay detected")
        with fake_lstat_for(cloud, fake):
            files, skipped = dscan.walk([lib], 0)
        self.assertIn(cloud, [f[1] for f in files],
                      "a cloud placeholder reparse point must reach the whole-unit gate")
        self.assertFalse(any(p == cloud and "junction" in r.lower() for p, r in skipped))


class PosixCases(Tmp):
    """POSIX identity cases: hard links always; bind mount when permitted."""

    @unittest.skipUnless(sys.platform.startswith("linux") and os.geteuid() == 0
                         and shutil.which("mount") and shutil.which("umount"),
                         "bind mount test needs Linux root + mount/umount")
    @unittest.skipUnless(HAVE_EXIFTOOL, "needs exiftool")
    def test_bind_mount_alias_not_grouped(self):
        lib = self.p("lib")
        real = os.path.join(lib, "real")
        os.makedirs(real)
        write_png(os.path.join(real, "only.png"))
        mounted = self.p("mounted")
        os.makedirs(mounted)
        m = subprocess.run(["mount", "--bind", real, mounted],
                           capture_output=True, text=True)
        if m.returncode != 0:
            self.skipTest("bind mount unavailable: %s" % (m.stderr or m.stdout).strip()[-120:])
        try:
            out = self.p("out")
            r = self.run_scan([real, mounted], out)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            plan = self.load_plan(out)
            self.assertEqual(plan["groups"], [], "bind mount alias formed a duplicate group")
            self.assertEqual(len(plan.get("aliases", [])), 1)
        finally:
            subprocess.run(["umount", mounted], capture_output=True, text=True)


@unittest.skipUnless(sys.platform == "win32", "native Windows junction/share/subst cases")
class WindowsCases(Tmp):
    def mklink_junction(self, link, target):
        os.makedirs(os.path.dirname(link), exist_ok=True)
        r = subprocess.run('cmd /c mklink /J "%s" "%s"' % (link, target),
                           capture_output=True, text=True)
        if r.returncode != 0:
            self.skipTest("mklink /J unavailable: %s" % (r.stderr or r.stdout).strip()[-120:])

    @unittest.skipUnless(HAVE_EXIFTOOL, "needs exiftool")
    def test_junction_alias_inside_root_no_group(self):
        lib = self.p("lib")
        real = os.path.join(lib, "real")
        os.makedirs(real)
        write_png(os.path.join(real, "only.png"))
        alias = os.path.join(lib, "alias")
        self.mklink_junction(alias, real)
        out = self.p("out")
        r = self.run_scan([lib], out)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        plan = self.load_plan(out)
        self.assertEqual(plan["groups"], [], "junction alias became a duplicate group")
        self.assertFalse(any(os.path.normcase(p).startswith(
            os.path.normcase(alias + os.sep)) for p in plan["files"]),
            "junction alias path leaked into plan files")
        self.assertTrue(any(os.path.normcase(s["path"]) == os.path.normcase(alias)
                            and "junction" in s["reason"].lower() for s in plan["skipped"]),
                        "junction alias not reported in skipped: %r" % plan["skipped"])

    def test_junction_root_refused_before_out(self):
        lib = self.p("lib")
        os.makedirs(lib)
        write_png(os.path.join(lib, "only.png"))
        alias = self.p("alias-root")
        self.mklink_junction(alias, lib)
        out = self.p("out-refused")
        r = self.run_scan([alias], out)
        self.assertNotEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("junction", (r.stdout + r.stderr).lower())
        self.assertFalse(os.path.exists(out), "out created before junction root refusal")

    @unittest.skipUnless(HAVE_EXIFTOOL, "needs exiftool")
    def test_junction_loop_single_units_no_blowup(self):
        lib = self.p("lib")
        os.makedirs(os.path.join(lib, "sub"))
        for name in ("a.png", "b.png", "c.png"):
            write_png(os.path.join(lib, name))
        loop = os.path.join(lib, "sub", "loop")
        self.mklink_junction(loop, lib)
        out = self.p("out-loop")
        r = self.run_scan([lib], out, timeout=120)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        plan = self.load_plan(out)
        self.assertEqual(len(plan["files"]), 3,
                         "junction loop multiplied units: %d" % len(plan["files"]))
        self.assertIn("3 files, 3 media units", r.stdout)

    @unittest.skipUnless(HAVE_EXIFTOOL, "needs exiftool")
    def test_local_admin_share_alias_no_group(self):
        lib = self.p("lib")
        os.makedirs(lib)
        write_png(os.path.join(lib, "only.png"))
        drive, rest = os.path.splitdrive(lib)
        if len(drive) != 2 or not meta_drive_ok(drive):
            self.skipTest("local admin share path not derivable on this drive")
        share_lib = "\\\\localhost\\%s$%s" % (drive[0], rest)
        try:
            available = os.path.isdir(share_lib)
        except OSError:
            available = False
        if not available:
            self.skipTest("\\\\localhost\\%s$ share unavailable" % drive[0])
        out = self.p("out-share")
        r = self.run_scan([lib, share_lib], out)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        plan = self.load_plan(out)
        self.assertEqual(plan["groups"], [], "admin-share alias formed a duplicate group")
        self.assertEqual(len(plan.get("aliases", [])), 1)

    @unittest.skipUnless(HAVE_EXIFTOOL, "needs exiftool")
    def test_subst_drive_alias_no_group(self):
        if not shutil.which("subst"):
            self.skipTest("subst command unavailable")
        lib = self.p("lib")
        os.makedirs(lib)
        write_png(os.path.join(lib, "only.png"))
        used = {os.path.splitdrive(os.path.abspath(x))[0].upper()
                for x in (os.getcwd(), self.tmp)}
        letter = next((c for c in "ZYXWVUTSRQPONMLKJIHGFED"
                       if ("%s:" % c) not in used and not os.path.exists("%s:\\" % c)), None)
        if letter is None:
            self.skipTest("no free drive letter for subst")
        drive = "%s:" % letter
        s = subprocess.run(["subst", drive, self.tmp], capture_output=True, text=True)
        if s.returncode != 0:
            self.skipTest("subst unavailable: %s" % (s.stderr or s.stdout).strip()[-120:])
        try:
            alt_lib = drive + "\\" + os.path.relpath(lib, self.tmp)
            out = self.p("out-subst")
            r = self.run_scan([lib, alt_lib], out)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            plan = self.load_plan(out)
            self.assertEqual(plan["groups"], [], "subst drive alias formed a duplicate group")
            self.assertEqual(len(plan.get("aliases", [])), 1)
        finally:
            subprocess.run(["subst", drive, "/D"], capture_output=True, text=True)


def meta_drive_ok(drive):
    """Drive letter A-Z is usable for a \\\\localhost\\X$ path."""
    return len(drive) == 2 and drive[0].isalpha() and drive[1] == ":"


if __name__ == "__main__":
    unittest.main(verbosity=2)
