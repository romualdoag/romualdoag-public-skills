#!/usr/bin/env python3
"""apply.py --merge-metadata / undo.py xmp-merge tests (D07). Synthetic media only
(ffmpeg + exiftool in a temp dir); nothing outside the temp dir is touched.

Run: python3 -I plugins/media-dedup/tests/test_merge.py
"""
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPTS = os.path.join(os.path.dirname(HERE), "skills", "media-dedup", "scripts")
FF = ["ffmpeg", "-nostdin", "-v", "error", "-y"]
HAVE = bool(shutil.which("ffmpeg") and shutil.which("ffprobe") and shutil.which("exiftool"))


def ff(*args):
    subprocess.run(FF + list(args), check=True)


def run(script, *args):
    return subprocess.run([sys.executable, "-I", os.path.join(SCRIPTS, script)] + list(args),
                          capture_output=True, text=True)


def exif(*args):
    r = subprocess.run(["exiftool", "-overwrite_original", "-q", "-q"] + list(args),
                       capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr


def exif_read(path):
    r = subprocess.run(["exiftool", "-j", "-n", "-G1", "-GPSLatitude", "-GPSLongitude",
                        "-DateTimeOriginal", path], capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr
    rows = json.loads(r.stdout)
    assert rows, "no exiftool row for %s" % path
    return {k.split(":", 1)[-1]: v for k, v in rows[0].items()}


def digest(p):
    with open(p, "rb") as f:
        return hashlib.sha256(f.read()).hexdigest()


def tree(root):
    """{relative path: (sha256, mtime_ns)} of every file under root."""
    out = {}
    for d, _, fs in os.walk(root):
        for f in fs:
            p = os.path.join(d, f)
            out[os.path.relpath(p, root)] = (digest(p), os.stat(p).st_mtime_ns)
    return out


@unittest.skipUnless(HAVE, "needs ffmpeg + ffprobe + exiftool")
class MergeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp(prefix="dedup_merge_"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.root = os.path.join(self.tmp, "lib")
        os.makedirs(self.root)
        self.out = os.path.join(self.tmp, "out")
        # keeper: big photo without any capture date or GPS
        ff("-f", "lavfi", "-i", "testsrc2=size=1280x960", "-frames:v", "1", "-q:v", "2",
           self.root + "/keeper.jpg")
        # loser: smaller re-encode WITH capture date + GPS (loses on pixels)
        ff("-i", self.root + "/keeper.jpg", "-vf", "scale=640:480", "-frames:v", "1",
           "-q:v", "5", self.root + "/small.jpg")
        exif("-Make=SynthCam", "-DateTimeOriginal=2001:02:03 04:05:06",
             "-GPSLatitude=10.5", "-GPSLatitudeRef=N",
             "-GPSLongitude=20.5", "-GPSLongitudeRef=E",
             self.root + "/small.jpg")

    def scan(self, *extra, roots=None):
        res = run("scan.py", *(roots or [self.root]), "--out", self.out,
                  "--min-age", "0", "--no-thumbs", *extra)
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        with open(self.out + "/plan.json") as f:
            self.plan = json.load(f)
        return self.plan

    @property
    def plan_path(self):
        return self.out + "/plan.json"

    def group(self):
        gs = [g for g in self.plan["groups"]
              if any(m["path"].endswith("keeper.jpg") for m in g["members"])]
        self.assertEqual(len(gs), 1, "keeper group not found")
        return gs[0]

    def test_no_merge_by_default(self):
        """Opt-in: without --merge-metadata nothing is written next to the keeper."""
        self.scan()
        self.assertEqual(self.group()["keeper"], self.root + "/keeper.jpg")
        res = run("apply.py", self.plan_path, "--apply")
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertFalse(os.path.exists(self.root + "/keeper.jpg.xmp"))
        self.assertNotIn("metadata merge", res.stdout)

    def test_dry_run_reports_merge_without_changing(self):
        self.scan()
        before = tree(self.tmp)
        res = run("apply.py", self.plan_path, "--merge-metadata")
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertIn("[dry-run] merge metadata into", res.stdout)
        self.assertIn("GPS from small.jpg", res.stdout)
        self.assertIn("capture date 2001-02-03 04:05:06 from small.jpg", res.stdout)
        self.assertEqual(before, tree(self.tmp))

    def test_merge_gps_and_date_then_undo_removes_sidecar(self):
        """Keeper without GPS/date + loser with GPS/date -> keeper XMP; undo removes it."""
        self.scan()
        before = tree(self.tmp)
        res = run("apply.py", self.plan_path, "--apply", "--merge-metadata")
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertIn("[merge]", res.stdout)
        xmp = self.root + "/keeper.jpg.xmp"
        self.assertTrue(os.path.isfile(xmp), "keeper sidecar was not created")
        tags = exif_read(xmp)
        self.assertAlmostEqual(float(tags["GPSLatitude"]), 10.5, places=4)
        self.assertAlmostEqual(float(tags["GPSLongitude"]), 20.5, places=4)
        self.assertIn("2001:02:03", str(tags["DateTimeOriginal"]))
        journal = open(self.out + "/journal.jsonl").read()
        self.assertIn('"action": "xmp-merge"', journal)
        # the loser still quarantines normally, alongside the merge
        self.assertTrue(os.path.isfile(self.root + "/_duplicados/small.jpg"))
        # idempotent re-run merges nothing new
        res = run("apply.py", self.plan_path, "--apply", "--merge-metadata")
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertIn("0 group(s)", res.stdout)
        # undo restores the loser AND removes the created sidecar, byte-identically
        res = run("undo.py", self.out + "/journal.jsonl")
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        restored = tree(self.tmp)
        for k, v in before.items():
            self.assertEqual(restored.get(k), v, k)
        self.assertNotIn("keeper.jpg.xmp", restored.get("lib", {}))
        self.assertFalse(os.path.exists(xmp))
        self.assertFalse(os.path.exists(self.root + "/_duplicados"))
        self.assertEqual(run("undo.py", self.out + "/journal.jsonl").returncode, 0)

    def test_merge_extends_existing_xmp_and_undo_restores_prior_tags(self):
        """A pre-existing keeper sidecar keeps its tags; the merge only adds, undo restores."""
        ex(self.root + "/keeper.jpg.xmp", title="keep me")
        self.scan()
        self.assertEqual(self.group()["keeper"], self.root + "/keeper.jpg")
        res = run("apply.py", self.plan_path, "--apply", "--merge-metadata")
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        tags = exif_read(self.root + "/keeper.jpg.xmp")
        self.assertAlmostEqual(float(tags["GPSLatitude"]), 10.5, places=4)
        self.assertIn("2001:02:03", str(tags["DateTimeOriginal"]))
        res = run("undo.py", self.out + "/journal.jsonl")
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        tags = exif_read(self.root + "/keeper.jpg.xmp")
        self.assertNotIn("GPSLatitude", tags)
        self.assertNotIn("DateTimeOriginal", tags)
        # prior content survived the round trip
        r = subprocess.run(["exiftool", "-j", "-Title", self.root + "/keeper.jpg.xmp"],
                           capture_output=True, text=True)
        self.assertIn("keep me", r.stdout)

    def test_conflicting_dates_are_not_merged(self):
        """Keeper date D1 + loser date D2 -> date reported, never merged; GPS still merges.

        The loser carries no Make (not a second camera original), so the scan
        burst guard stays off and the pair groups; the apply layer then refuses
        the date (two camera originals with different dates never group at all:
        the scanner lists them as related, never moved).
        """
        exif("-Make=SynthCam", "-DateTimeOriginal=2001:02:03 04:05:06", self.root + "/keeper.jpg")
        exif("-Make=", "-DateTimeOriginal=2005:06:07 08:09:10",
             "-GPSLatitude=10.5", "-GPSLatitudeRef=N",
             "-GPSLongitude=20.5", "-GPSLongitudeRef=E",
             self.root + "/small.jpg")
        self.scan()
        self.assertEqual(self.group()["keeper"], self.root + "/keeper.jpg")
        res = run("apply.py", self.plan_path, "--apply", "--merge-metadata")
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertIn("[merge conflict]", res.stdout)
        self.assertIn("2001-02-03 04:05:06", res.stdout)
        self.assertIn("2005-06-07 08:09:10", res.stdout)
        # the independent GPS still merges, but no capture date is written
        tags = exif_read(self.root + "/keeper.jpg.xmp")
        self.assertAlmostEqual(float(tags["GPSLatitude"]), 10.5, places=4)
        self.assertNotIn("DateTimeOriginal", tags)
        # the loser still quarantines normally, alongside the partial merge
        self.assertTrue(os.path.isfile(self.root + "/_duplicados/small.jpg"))
        self.assertEqual(run("undo.py", self.out + "/journal.jsonl").returncode, 0)
        self.assertFalse(os.path.exists(self.root + "/keeper.jpg.xmp"))

    def test_reference_keeper_is_never_touched(self):
        ref = os.path.join(self.tmp, "ref")
        os.makedirs(ref)
        shutil.copy2(self.root + "/keeper.jpg", ref + "/master.jpg")
        self.scan("--reference", ref, roots=[self.root])
        gs = [g for g in self.plan["groups"]
              if any(m["path"].endswith("master.jpg") for m in g["members"])]
        self.assertEqual(len(gs), 1)
        self.assertEqual(gs[0]["keeper"], ref + "/master.jpg")
        before = tree(ref)
        res = run("apply.py", self.plan_path, "--apply", "--merge-metadata",
                  "--reference", ref)
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertEqual(before, tree(ref))
        self.assertFalse(os.path.exists(ref + "/master.jpg.xmp"))
        self.assertTrue(os.path.isfile(self.root + "/_duplicados/keeper.jpg"))


def ex(path, title):
    r = subprocess.run(["exiftool", "-q", "-q", "-XMP-dc:Title=" + title, path],
                       capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr


if __name__ == "__main__":
    unittest.main(verbosity=2)
