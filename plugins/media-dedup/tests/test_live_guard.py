#!/usr/bin/env python3
"""media-dedup D16 live-partner guard tests (card #73).

should_attach_live branches (duration + uniqueness + Live ID), guard sidecar
ownership (a split video takes only its file-level sidecars, the still keeps
its stem-level edits and no file is owned twice), mixed-case sidecar
discovery, walked-set filtering, and loud failure on a video that vanishes
mid-scan.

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
    r = scan.build_units([(d, os.path.join(d, n), 8, 1.0) for n in names])
    return r[0] if isinstance(r, tuple) else r  # round 2: (units, stats)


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
        # H1 (fixed): the still keeps its stem-level edits (STILL.xmp/.aae);
        # a split video takes only its own file-level sidecars ({video}.xmp +
        # its Takeout JSON). Before the fix the guard moved STILL.xmp/.aae to
        # the newcomer, so a quarantined duplicate dragged the keeper's
        # adjustments with it (probe: newcomer ['STILL.aae', 'STILL.xmp']).
        d = os.path.join(self.tmp, "own")
        os.makedirs(d)
        mkfile(d, "STILL.jpg")
        mkfile(d, "STILL.mp4")
        mkfile(d, "STILL.xmp")   # the still's own edits: the still keeps them (H1)
        mkfile(d, "STILL.aae")   # either way; the split video must not take them
        mkfile(d, "STILL.jpg.xmp")  # still-specific ({b}.xmp): stays with the still
        mkfile(d, "STILL.mp4.xmp")  # video-specific ({b}.xmp): travels with the split
        mkfile(d, "STILL.mp4.supplemental-metadata.json", "{}")
        units = units_for(d, ["STILL.jpg", "STILL.xmp", "STILL.aae", "STILL.jpg.xmp",
                              "STILL.mp4.supplemental-metadata.json", "STILL.mp4"])
        # NOTE: STILL.mp4.xmp is on disk but NOT in the walked set (like a
        # min_age-skipped file): the guard must not attach it (M6). The
        # walked-name variant below covers the in-walk handover.
        still = units[0]
        self.assertEqual(still["live"], [os.path.join(d, "STILL.mp4")])
        meta = meta_for(d, {"STILL.jpg": {},
                            "STILL.mp4": {"Duration": 10.0}})  # long: must split
        walked = {os.path.abspath(os.path.join(d, n)) for n in
                  ("STILL.jpg", "STILL.xmp", "STILL.aae", "STILL.jpg.xmp",
                   "STILL.mp4.supplemental-metadata.json", "STILL.mp4")}
        self.assertEqual(scan.guard_live_units(units, meta, walked=walked), 1)
        newcomer = [u for u in units if u["path"].endswith("STILL.mp4")][0]
        self.assertEqual(sorted(os.path.basename(p) for p in newcomer["sidecars"]),
                         ["STILL.mp4.supplemental-metadata.json"])
        self.assertEqual(sorted(os.path.basename(p) for p in still["sidecars"]),
                         ["STILL.aae", "STILL.jpg.xmp", "STILL.xmp"])
        self.assertEqual(set(still["sidecars"]) & set(newcomer["sidecars"]), set())
        self.assertEqual(still["live"], [])

    def test_split_takes_video_specific_xmp_when_walked(self):
        # Companion to the above: when {video}.xmp IS in the walked set, the
        # split newcomer takes it (plus its Takeout JSON), still no stem-level
        # files.
        d = os.path.join(self.tmp, "own2")
        os.makedirs(d)
        mkfile(d, "V.jpg")
        mkfile(d, "V.mp4")
        mkfile(d, "V.mp4.xmp")
        mkfile(d, "V.mp4.supplemental-metadata.json", "{}")
        units = units_for(d, ["V.jpg", "V.mp4.xmp", "V.mp4.supplemental-metadata.json", "V.mp4"])
        self.assertEqual(units[0]["sidecars"], [])  # video owns nothing at build
        meta = meta_for(d, {"V.jpg": {}, "V.mp4": {"Duration": 10.0}})
        walked = {os.path.abspath(os.path.join(d, n)) for n in
                  ("V.jpg", "V.mp4.xmp", "V.mp4.supplemental-metadata.json", "V.mp4")}
        self.assertEqual(scan.guard_live_units(units, meta, walked=walked), 1)
        newcomer = [u for u in units if u["path"].endswith("V.mp4")][0]
        self.assertEqual(sorted(os.path.basename(p) for p in newcomer["sidecars"]),
                         ["V.mp4.supplemental-metadata.json", "V.mp4.xmp"])

    def test_split_sidecars_come_from_the_walked_set(self):
        # M6: a sidecar that appears on disk between the walk and the guard
        # must not be attached to the newcomer (its abspath is not in `walked`).
        d = os.path.join(self.tmp, "walked")
        os.makedirs(d)
        mkfile(d, "K.jpg")
        mkfile(d, "K.mp4")
        units = units_for(d, ["K.jpg", "K.mp4"])
        meta = meta_for(d, {"K.jpg": {}, "K.mp4": {"Duration": 10.0}})
        mkfile(d, "K.mp4.xmp")  # lands on disk after the walk
        walked = {os.path.abspath(os.path.join(d, n)) for n in ("K.jpg", "K.mp4")}
        self.assertEqual(scan.guard_live_units(units, meta, walked=walked), 1)
        newcomer = [u for u in units if u["path"].endswith("K.mp4")][0]
        self.assertEqual(newcomer["sidecars"], [])

    def test_mixed_case_sidecars_are_discovered_once(self):
        # M.Xmp/M.Aae are the still's own stem-level edits discovered via the
        # case-insensitive fallback; the still keeps them, the split video
        # takes nothing (H1). Exactly-once is asserted by the still owning
        # each file once (no dupes inside its list).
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
        self.assertEqual(newcomer["sidecars"], [])
        self.assertEqual(sorted(os.path.basename(p) for p in units[0]["sidecars"]),
                         ["M.Aae", "M.Xmp"])
        self.assertEqual(len(units[0]["sidecars"]), len(set(units[0]["sidecars"])))

    def test_two_stills_share_one_stem_sidecar_once(self):
        # M1: build_units must not hand the same stem sidecar to both stills.
        d = os.path.join(self.tmp, "amb2")
        os.makedirs(d)
        mkfile(d, "LG_AMBIG.JPG")
        mkfile(d, "LG_AMBIG.jpeg")
        mkfile(d, "LG_AMBIG.mp4")
        mkfile(d, "LG_AMBIG.xmp")
        units = units_for(d, ["LG_AMBIG.JPG", "LG_AMBIG.jpeg", "LG_AMBIG.xmp", "LG_AMBIG.mp4"])
        owners = [u for u in units
                  if any(p.endswith("LG_AMBIG.xmp") for p in u["sidecars"])]
        self.assertEqual(len(owners), 1)
        meta = meta_for(d, {"LG_AMBIG.JPG": {}, "LG_AMBIG.jpeg": {},
                            "LG_AMBIG.mp4": {"Duration": 2.0}})
        self.assertEqual(scan.guard_live_units(units, meta), 1)
        owners = [u for u in units
                  if any(p.endswith("LG_AMBIG.xmp") for p in u["sidecars"])]
        self.assertEqual(len(owners), 1)  # the split video takes none of it
        self.assertTrue(owners[0]["path"].endswith(".JPG"))

    def test_case_variants_share_one_sidecar_once(self):
        # M2: on a case-sensitive fs only the exact-case main owns PHOTO.xmp.
        # (The photo.JPG request resolves through the stem fallback to the
        # same file, so the caller's claimed-set gives it to the first main;
        # either way it is owned exactly once.)
        d = os.path.join(self.tmp, "case")
        os.makedirs(d)
        mkfile(d, "photo.JPG")
        mkfile(d, "PHOTO.jpg")
        mkfile(d, "PHOTO.xmp")
        units = units_for(d, ["photo.JPG", "PHOTO.jpg", "PHOTO.xmp"])
        owners = [u for u in units
                  if any(p.endswith("PHOTO.xmp") for p in u["sidecars"])]
        self.assertEqual(len(owners), 1)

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

    def test_vanished_short_video_fails_loudly_instead_of_attaching(self):
        # M5b: the exists-check runs before the duration verdict, so a vanished
        # 2 s video is loud, never a ghost attached to the still.
        d = os.path.join(self.tmp, "gone2")
        os.makedirs(d)
        mkfile(d, "W.jpg")
        w = mkfile(d, "W.mp4")
        units = units_for(d, ["W.jpg", "W.mp4"])
        os.remove(w)
        meta = meta_for(d, {"W.jpg": {}, "W.mp4": {"Duration": 2.0}})
        with self.assertRaises(FileNotFoundError):
            scan.guard_live_units(units, meta)


if __name__ == "__main__":
    unittest.main(verbosity=2)
