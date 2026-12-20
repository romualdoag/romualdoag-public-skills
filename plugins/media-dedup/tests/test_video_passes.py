#!/usr/bin/env python3
"""DEDUP-VIDEO-VERIFY-PASSES (#480): verification opens a bounded number of
ffmpeg pipelines per pair, independent of duration / number of points.

Fail-before: each verification point decoded A and B with two ffmpeg stages
each -> 4 Popen calls per point (120 s = 21 points = 84; 600 s = 97 points =
388).  The batched extractor selects every needed frame in one decode pass per
side (4 Popen total per pair) and must return the exact same (ok, why, details)
as the legacy per-point path (MEDIA_DEDUP_NO_BATCH=1).
Run: python3 -I plugins/media-dedup/tests/test_video_passes.py
"""
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPTS = os.path.normpath(os.path.join(HERE, os.pardir, "skills", "media-dedup", "scripts"))
sys.path.insert(0, SCRIPTS)
import simlib as sl  # noqa: E402

FF = ["ffmpeg", "-nostdin", "-hide_banner", "-v", "error", "-y"]
HAVE = bool(shutil.which("ffmpeg") and shutil.which("ffprobe"))


def ff(*args):
    r = subprocess.run(FF + list(args), capture_output=True, text=True)
    if r.returncode != 0:
        raise RuntimeError("ffmpeg failed: %s\n%s" % (args, r.stderr[-2000:]))


@unittest.skipUnless(HAVE, "needs ffmpeg + ffprobe")
class VideoBatchPasses(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="dedup_video_passes_")
        cls.v120 = os.path.join(cls.tmp, "long120.mp4")
        ff("-f", "lavfi", "-i", "testsrc2=size=640x360:rate=25", "-t", "120",
           "-c:v", "libx264", "-preset", "ultrafast", "-crf", "30",
           "-pix_fmt", "yuv420p", "-an", cls.v120)
        cls.v600 = os.path.join(cls.tmp, "long600.mp4")
        ff("-f", "lavfi", "-i", "testsrc2=size=160x90:rate=25", "-t", "600",
           "-c:v", "libx264", "-preset", "ultrafast", "-crf", "30",
           "-pix_fmt", "yuv420p", "-an", cls.v600)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def verify_counted(self, path, dims, dur, **kw):
        real = subprocess.Popen
        calls = []

        def counting(*a, **k):
            calls.append(a[0] if a else k.get("args"))
            return real(*a, **k)

        with mock.patch.object(sl.subprocess, "Popen", side_effect=counting):
            res = sl.verify_video_frames(path, path, dims, dims, dur, dur, **kw)
        return res, len(calls)

    def test_120s_pair_at_most_4_pipelines_and_identical_to_legacy(self):
        dims = (640, 360)
        old = os.environ.pop("MEDIA_DEDUP_NO_BATCH", None)
        try:
            res, n = self.verify_counted(self.v120, dims, 120.0)
            self.assertLessEqual(n, 4, "120 s pair opened %d Popen (expected <= 4)" % n)
            self.assertTrue(res[0], res[1])
            self.assertIn("all 21 points", res[1])
            os.environ["MEDIA_DEDUP_NO_BATCH"] = "1"
            legacy = sl.verify_video_frames(self.v120, self.v120, dims, dims,
                                            120.0, 120.0)
        finally:
            if old is not None:
                os.environ["MEDIA_DEDUP_NO_BATCH"] = old
            else:
                os.environ.pop("MEDIA_DEDUP_NO_BATCH", None)
        self.assertEqual(res, legacy, "batched result differs from per-point legacy path")

    def test_600s_pair_keeps_pipeline_count_constant(self):
        res, n = self.verify_counted(self.v600, (160, 90), 600.0)
        self.assertLessEqual(n, 4, "600 s pair opened %d Popen (expected <= 4)" % n)
        self.assertTrue(res[0], res[1])
        self.assertIn("all 97 points", res[1])


if __name__ == "__main__":
    unittest.main(verbosity=2)
