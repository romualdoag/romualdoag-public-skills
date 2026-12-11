#!/usr/bin/env python3
"""media-dedup D16 live-partner guard tests (card #73).

should_attach_live branches (duration + uniqueness + Live ID), guard sidecar
ownership (a split video takes its sidecars, the still keeps no copy), mixed-case
sidecar discovery, and loud failure on a video that vanishes mid-scan.

Pure unit tests (temp dir + crafted metadata); no ffmpeg needed.
Run: python3 -I plugins/media-dedup/tests/test_live_guard.py
"""
import json
import os
import shutil
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPTS = os.path.join(os.path.dirname(HERE), "skills", "media-dedup", "scripts")
sys.path.insert(0, SCRIPTS)

import scan  # noqa: E402


def mkfile(d, name, content="x"):
    p = os.path.join(d, name)
    with open(p, "w") as f:
        f.write(content)
    return p


def units_for(d, names):
    """build_units over real files (sizes/mtimes are placeholders; the guard re-stats)."""
    return scan.build_units([(d, os.path.join(d, n), 8, 1.0) for n in names])


def meta_for(d, rows):
    """{abspath: exiftool-style row} from {basename: row}."""
    return {os.path.abspath(os.path.join(d, n)): r for n, r in rows.items()}


class ShouldAttachLive(unittest.TestCase):
    def test_equal_cid_attaches_despite_long_duration(self):
        self.assertTrue(scan.should_attach_live(1, 1, "A", "A", 10.0))

    def test_mismatched_cid_splits(self):
        self.assertFalse(scan.should_attach_live(1, 1, "A", "B", 2.0))

    def test_one_sided_cid_on_still_splits(self):
        self.assertFalse(scan.should_attach_live(1, 1, "A", None, 2.0))

    def test_one_sided_cid_on_video_splits(self):
        self.assertFalse(scan.should_attach_live(1, 1, None, "B", 2.0))

    def test_two_videos_split(self):
        self.assertFalse(scan.should_attach_live(1, 2, None, None, 2.0))

    def test_two_stills_split(self):
        self.assertFalse(scan.should_attach_live(2, 1, None, None, 2.0))

    def test_unknown_duration_splits(self):
        self.assertFalse(scan.should_attach_live(1, 1, None, None, 0.0))

    def test_short_duration_without_cids_attaches(self):
        self.assertTrue(scan.should_attach_live(1, 1, None, None, 3.0))

    def test_boundary_attaches(self):
        self.assertTrue(scan.should_attach_live(1, 1, None, None, scan.LIVE_MAX_S))

    def test_above_boundary_splits(self):
        self.assertFalse(scan.should_attach_live(1, 1, None, None, scan.LIVE_MAX_S + 0.1))


class GuardSidecars(unittest.TestCase):
    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp(prefix="dedup_live_guard_"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)

    def test_split_moves_sidecars_without_dual_ownership(self):
        d = os.path.join(self.tmp, "own")
        os.makedirs(d)
        mkfile(d, "STILL.jpg")
        mkfile(d, "STILL.mp4")
        mkfile(d, "STILL.xmp")
        mkfile(d, "STILL.aae")
        mkfile(d, "STILL.jpg.xmp")  # still-specific ({b}.xmp): stays with the still
        mkfile(d, "STILL.mp4.supplemental-metadata.json", "{}")
        units = units_for(d, ["STILL.jpg", "STILL.xmp", "STILL.aae", "STILL.jpg.xmp",
                              "STILL.mp4.supplemental-metadata.json", "STILL.mp4"])
        still = units[0]
        self.assertEqual(still["live"], [os.path.join(d, "STILL.mp4")])
        meta = meta_for(d, {"STILL.jpg": {},
                            "STILL.mp4": {"Duration": 10.0}})  # long: must split
        self.assertEqual(scan.guard_live_units(units, meta), 1)
        newcomer = [u for u in units if u["path"].endswith("STILL.mp4")][0]
        self.assertEqual(sorted(os.path.basename(p) for p in newcomer["sidecars"]),
                         ["STILL.aae", "STILL.mp4.supplemental-metadata.json", "STILL.xmp"])
        self.assertEqual([os.path.basename(p) for p in still["sidecars"]], ["STILL.jpg.xmp"])
        self.assertEqual(set(still["sidecars"]) & set(newcomer["sidecars"]), set())
        self.assertEqual(still["live"], [])

    def test_mixed_case_sidecars_are_discovered_once(self):
        d = os.path.join(self.tmp, "mixed")
        os.makedirs(d)
        mkfile(d, "M.jpg")
        mkfile(d, "M.mp4")
        mkfile(d, "M.Xmp")
        mkfile(d, "M.Aae")
        units = units_for(d, ["M.jpg", "M.Xmp", "M.Aae", "M.mp4"])
        self.assertEqual(sorted(os.path.basename(p) for p in units[0]["sidecars"]),
                         ["M.Aae", "M.Xmp"])
        meta = meta_for(d, {"M.jpg": {}, "M.mp4": {"Duration": 10.0}})
        self.assertEqual(scan.guard_live_units(units, meta), 1)
        newcomer = [u for u in units if u["path"].endswith("M.mp4")][0]
        self.assertEqual(sorted(os.path.basename(p) for p in newcomer["sidecars"]),
                         ["M.Aae", "M.Xmp"])
        self.assertEqual(units[0]["sidecars"], [])
        self.assertEqual(len(newcomer["sidecars"]), len(set(newcomer["sidecars"])))

    def test_two_videos_on_one_stem_both_split(self):
        d = os.path.join(self.tmp, "amb")
        os.makedirs(d)
        mkfile(d, "TWO.jpg")
        mkfile(d, "TWO.mp4")
        mkfile(d, "TWO.mov")
        units = units_for(d, ["TWO.jpg", "TWO.mp4", "TWO.mov"])
        self.assertEqual(len(units[0]["live"]), 2)
        meta = meta_for(d, {"TWO.jpg": {},
                            "TWO.mp4": {"Duration": 2.0},
                            "TWO.mov": {"Duration": 2.0}})  # short but ambiguous: split both
        self.assertEqual(scan.guard_live_units(units, meta), 2)
        self.assertEqual(units[0]["live"], [])
        self.assertEqual(len(units), 3)

    def test_vanished_video_fails_loudly(self):
        d = os.path.join(self.tmp, "gone")
        os.makedirs(d)
        mkfile(d, "V.jpg")
        v = mkfile(d, "V.mp4")
        units = units_for(d, ["V.jpg", "V.mp4"])
        os.remove(v)
        meta = meta_for(d, {"V.jpg": {}, "V.mp4": {"Duration": 10.0}})
        with self.assertRaises(FileNotFoundError) as cm:
            scan.guard_live_units(units, meta)
        self.assertIn(v, str(cm.exception))


if __name__ == "__main__":
    unittest.main(verbosity=2)
