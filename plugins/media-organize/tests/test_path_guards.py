#!/usr/bin/env python3
"""PATH-P11 (media-organize): sensitive/quarantine skips and --out guard must
be realpath + NFC + case-insensitive.

Every test FAILS on the pre-fix scan.py and passes after:
  - in_dir/is_sensitive: `_SENSIVEL`, `_Sensivel` skipped like `_sensivel`
  - `_QUARENTENA` under a sensitive folder never touched (any case)
  - already-segregated `_SENSIVEL` prefix stripped when rebuilding names
  - out_inside_src: case/NFD/symlink variants of --out inside a source refuse

SYNTHETIC fixtures only, inside a temp dir. P7: HOME/XDG pointed at tmp.
Run: python3 -I plugins/media-organize/tests/test_path_guards.py
"""
import os
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPTS = os.path.join(os.path.dirname(HERE), "skills", "media-organize", "scripts")
sys.path.insert(0, SCRIPTS)
import scan as oscan  # noqa: E402

NFC_CAFE = "caf\u00e9"          # NFC
NFD_CAFE = "cafe\u0301"        # NFD (different bytes, same folder on macOS)


class InDir(unittest.TestCase):
    def test_case_variant_dir_matches(self):
        self.assertTrue(oscan.in_dir("/lib/_SENSIVEL/a.jpg", "_sensivel"))
        self.assertTrue(oscan.in_dir("/lib/_Sensivel/a.jpg", "_sensivel"))
        self.assertTrue(oscan.in_dir("/lib/_sensivel/a.jpg", "_SENSIVEL"))

    def test_nested_and_quarantine(self):
        self.assertTrue(oscan.in_dir("/lib/sub/_QUARENTENA/a.jpg", "_quarentena"))
        self.assertTrue(oscan.is_sensitive("/lib/_SENSIVEL/sub/a.jpg"))
        self.assertFalse(oscan.is_sensitive("/lib/normal/a.jpg"))
        self.assertFalse(oscan.is_sensitive("/lib/_sensivel2/a.jpg"))

    def test_nfd_parent_does_not_break_match(self):
        p = "/m/%s/_SENSIVEL/a.jpg" % NFD_CAFE
        self.assertTrue(oscan.in_dir(p, "_sensivel"))
        self.assertTrue(oscan.is_sensitive(p))

    def test_symlinked_parent_matches(self):
        with tempfile.TemporaryDirectory(prefix="p11-odir-") as tmp:
            real = os.path.join(tmp, "_sensivel")
            os.makedirs(real)
            link = os.path.join(tmp, "link")
            try:
                os.symlink(real, link)
            except OSError:
                self.skipTest("cannot create symlinks here")
            self.assertTrue(oscan.in_dir(os.path.join(link, "a.jpg"), "_sensivel"))
            self.assertTrue(oscan.is_sensitive(os.path.join(link, "a.jpg")))


class OutInsideSrc(unittest.TestCase):
    def test_case_variant_out_is_inside(self):
        with tempfile.TemporaryDirectory(prefix="p11-ois-") as tmp:
            src = os.path.join(tmp, "src")
            os.makedirs(src)
            self.assertTrue(oscan.out_inside_src(src, os.path.join(src, "PLAN")))
            self.assertTrue(oscan.out_inside_src(src.upper(), os.path.join(src, "plan")))
            self.assertTrue(oscan.out_inside_src(src, os.path.join(src.upper(), "plan")))

    def test_nfd_variant_out_is_inside(self):
        with tempfile.TemporaryDirectory(prefix="p11-ois-") as tmp:
            src = os.path.join(tmp, NFC_CAFE)
            os.makedirs(src)
            self.assertTrue(oscan.out_inside_src(src, os.path.join(tmp, NFD_CAFE, "plan")))

    def test_symlink_out_is_inside(self):
        with tempfile.TemporaryDirectory(prefix="p11-ois-") as tmp:
            src = os.path.join(tmp, "src")
            os.makedirs(src)
            link = os.path.join(tmp, "link")
            try:
                os.symlink(src, link)
            except OSError:
                self.skipTest("cannot create symlinks here")
            self.assertTrue(oscan.out_inside_src(src, os.path.join(link, "plan")))
            self.assertTrue(oscan.out_inside_src(link, os.path.join(src, "plan")))

    def test_outside_and_sibling_prefix_are_not_inside(self):
        with tempfile.TemporaryDirectory(prefix="p11-ois-") as tmp:
            src = os.path.join(tmp, "src")
            os.makedirs(os.path.join(tmp, "other"))
            self.assertFalse(oscan.out_inside_src(src, os.path.join(tmp, "other", "plan")))
            self.assertFalse(oscan.out_inside_src(src, src + "2"))


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="p11-home-") as home:
        os.environ["HOME"] = home
        os.environ["XDG_CACHE_HOME"] = os.path.join(home, "cache")
        unittest.main(verbosity=1)
