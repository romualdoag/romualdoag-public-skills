#!/usr/bin/env python3
"""#634 SOCIAL-ANDROID-TAGS: social scan requests Android make/model + Encoder.

Fail-before:
- an MP4 whose only camera metadata is Keys:AndroidMake/AndroidModel was
  reported `no_camera=True` / counted as left_out_no_camera_only;
- a Lavf-encoded MP4 reported an empty encoder (ffprobe skipped because the
  exiftool row already had dimensions) so the encoder evidence never fired;
- the exiftool cache key did not separate the social tag list from the
  default EXIF_TAGS row.
Synthetic MP4s only in a temp dir; HOME/XDG point inside the temp dir (P7).
Run: python3 -I plugins/media-dedup/tests/test_social_android_634.py
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPTS = os.path.normpath(os.path.join(HERE, os.pardir, "skills", "media-dedup", "scripts"))
REFS = os.path.normpath(os.path.join(HERE, os.pardir, "skills", "media-dedup", "references"))
sys.path.insert(0, SCRIPTS)
import medialib as ml  # noqa: E402
import social_scan as ss  # noqa: E402
import social_stamp as stamp  # noqa: E402

FF = ["ffmpeg", "-nostdin", "-hide_banner", "-v", "error", "-y"]
HAVE = bool(shutil.which("ffmpeg") and shutil.which("ffprobe") and shutil.which("exiftool"))


def run(cmd, env=None):
    e = dict(os.environ)
    if env:
        e.update(env)
    return subprocess.run(cmd, capture_output=True, text=True, env=e)


def ff(*args):
    p = run(list(FF) + list(args))
    assert p.returncode == 0, "ffmpeg failed: %s\n%s" % (args, p.stderr[-1000:])


def old(path):
    t = 1_600_000_000
    os.utime(path, (t, t))


def neutral_mp4(path):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    ff("-f", "lavfi", "-i", "testsrc2=size=64x64:rate=5:duration=1",
       "-c:v", "libx264", "-pix_fmt", "yuv420p", path)


def android_mp4(path):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    ff("-f", "lavfi", "-i", "testsrc2=size=64x64:rate=5:duration=1",
       "-c:v", "libx264", "-pix_fmt", "yuv420p",
       "-movflags", "use_metadata_tags",
       "-metadata", "com.android.manufacturer=Google",
       "-metadata", "com.android.model=Pixel", path)


def scan(lib, out, cache, env):
    return run([sys.executable, "-I", os.path.join(SCRIPTS, "social_scan.py"),
                lib, "--out", out, "--min-age", "0", "--no-pixel",
                "--ocr", "off", "--cache", cache], env)


@unittest.skipUnless(HAVE, "needs ffmpeg + ffprobe + exiftool")
class SocialAndroidTagsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp(prefix="social-634-"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.lib = os.path.join(self.tmp, "lib")
        os.makedirs(self.lib)
        self.env = {"HOME": self.tmp,
                    "XDG_CACHE_HOME": os.path.join(self.tmp, "xdg")}
        self.cat = stamp.load_catalog(os.path.join(REFS, "social_stamps.json"))

    def test_metadata_signals_android_keys_are_camera_tags(self):
        for row in (
                {"Keys:AndroidMake": "Google", "Keys:AndroidModel": "Pixel"},
                {"com.android.manufacturer": "Google", "com.android.model": "Pixel"}):
            sig = stamp.metadata_signals(row, 64, 64, self.cat)
            self.assertFalse(sig["no_camera"],
                             "Android make/model must count as camera tags: %r" % row)
        sig = stamp.metadata_signals({"File:FileType": "MP4"}, 64, 64, self.cat)
        self.assertTrue(sig["no_camera"], "no camera tags at all stays no_camera=True")

    def test_android_mp4_no_camera_false_end_to_end(self):
        clip = os.path.join(self.lib, "android_clip.mp4")
        android_mp4(clip)
        old(clip)
        out = os.path.join(self.tmp, "out")
        r = scan(self.lib, out, "", self.env)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr[-2000:])
        with open(os.path.join(out, "social_plan.json"), encoding="utf-8") as fh:
            plan = json.load(fh)
        with open(os.path.join(out, "summary.txt"), encoding="utf-8") as fh:
            summary = fh.read()
        self.assertEqual(plan["stats"]["left_out_no_camera_only"], 0,
                         "Android-tagged clip must not be counted as no-camera:\n%s"
                         % summary)
        self.assertEqual([f["path"] for f in plan.get("files") or []], [],
                         "no-camera=False alone never lists a video")

    def test_lavf_file_reports_encoder(self):
        clip = os.path.join(self.lib, "tiktok_clip.mp4")
        neutral_mp4(clip)
        old(clip)
        out = os.path.join(self.tmp, "out")
        r = scan(self.lib, out, "", self.env)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr[-2000:])
        with open(os.path.join(out, "social_plan.json"), encoding="utf-8") as fh:
            plan = json.load(fh)
        rows = [f for f in plan.get("files") or [] if f["path"].endswith("tiktok_clip.mp4")]
        self.assertEqual(len(rows), 1, "filename-hint clip should be listed: %r"
                         % plan.get("files"))
        self.assertIn("encoder:Lavf", rows[0]["evidence"],
                      "Lavf encoder evidence missing: %r" % rows[0]["evidence"])

    def test_exif_cache_key_includes_tag_list_and_poisoned_row_is_not_reused(self):
        self.assertNotEqual(ml._exif_key(ml.EXIF_TAGS),
                            ml._exif_key(ml.EXIF_TAGS + ["-Encoder"]))
        self.assertNotEqual(ml._exif_key(ml.EXIF_TAGS),
                            ml._exif_key(ml.EXIF_TAGS + ["-Android*"]))
        # Global EXIF_TAGS must stay free of Encoder/Android/MajorBrand: they
        # feed is_transcoded() and could change media-organize date decisions.
        for tag in ("-Encoder", "-Android*", "-MajorBrand"):
            self.assertNotIn(tag, ml.EXIF_TAGS)

        clip = os.path.join(self.lib, "android_clip.mp4")
        android_mp4(clip)
        old(clip)
        cache_path = os.path.join(self.tmp, "cache.sqlite")
        cache = ml.SharedCache(cache_path)
        rows = ml.exiftool_json_cached(cache, [clip], min_age_s=0)
        cache.close()
        row = rows[os.path.abspath(clip)]
        self.assertNotIn("Encoder", " ".join(row), "default row should lack Encoder")
        self.assertNotIn("AndroidMake", " ".join(row),
                         "default row should lack AndroidMake")

        out = os.path.join(self.tmp, "out")
        r = scan(self.lib, out, cache_path, self.env)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr[-2000:])
        self.assertIn("exiftool 0 hits 1 misses", r.stderr,
                      "social scan must miss the default-tag cache row: %s" % r.stderr)
        with open(os.path.join(out, "social_plan.json"), encoding="utf-8") as fh:
            plan = json.load(fh)
        self.assertEqual(plan["stats"]["left_out_no_camera_only"], 0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
