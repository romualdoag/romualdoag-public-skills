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
           os.path.join(self.root, "keeper.jpg"))
        # loser: smaller re-encode WITH capture date + GPS (loses on pixels)
        ff("-i", os.path.join(self.root, "keeper.jpg"), "-vf", "scale=640:480", "-frames:v", "1",
           "-q:v", "5", os.path.join(self.root, "small.jpg"))
        exif("-Make=SynthCam", "-DateTimeOriginal=2001:02:03 04:05:06",
             "-GPSLatitude=10.5", "-GPSLatitudeRef=N",
             "-GPSLongitude=20.5", "-GPSLongitudeRef=E",
             os.path.join(self.root, "small.jpg"))

    def scan(self, *extra, roots=None):
        res = run("scan.py", *(roots or [self.root]), "--out", self.out,
                  "--min-age", "0", "--no-thumbs", *extra)
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        with open(os.path.join(self.out, "plan.json")) as f:
            self.plan = json.load(f)
        return self.plan

    @property
    def plan_path(self):
        return os.path.join(self.out, "plan.json")

    def group(self):
        gs = [g for g in self.plan["groups"]
              if any(m["path"].endswith("keeper.jpg") for m in g["members"])]
        self.assertEqual(len(gs), 1, "keeper group not found")
        return gs[0]

    def test_no_merge_by_default(self):
        """Opt-in: without --merge-metadata nothing is written next to the keeper."""
        self.scan()
        self.assertEqual(self.group()["keeper"], os.path.join(self.root, "keeper.jpg"))
        res = run("apply.py", self.plan_path, "--apply")
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertFalse(os.path.exists(os.path.join(self.root, "keeper.jpg.xmp")))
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
        xmp = os.path.join(self.root, "keeper.jpg.xmp")
        self.assertTrue(os.path.isfile(xmp), "keeper sidecar was not created")
        tags = exif_read(xmp)
        self.assertAlmostEqual(float(tags["GPSLatitude"]), 10.5, places=4)
        self.assertAlmostEqual(float(tags["GPSLongitude"]), 20.5, places=4)
        self.assertIn("2001:02:03", str(tags["DateTimeOriginal"]))
        journal = open(os.path.join(self.out, "journal.jsonl")).read()
        self.assertIn('"action": "xmp-merge"', journal)
        # the loser still quarantines normally, alongside the merge
        self.assertTrue(os.path.isfile(os.path.join(self.root, "_duplicados", "small.jpg")))
        # idempotent re-run merges nothing new
        res = run("apply.py", self.plan_path, "--apply", "--merge-metadata")
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertIn("0 group(s)", res.stdout)
        # undo restores the loser AND removes the created sidecar, byte-identically
        res = run("undo.py", os.path.join(self.out, "journal.jsonl"))
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        restored = tree(self.tmp)
        for k, v in before.items():
            self.assertEqual(restored.get(k), v, k)
        self.assertNotIn("keeper.jpg.xmp", restored.get("lib", {}))
        self.assertFalse(os.path.exists(xmp))
        self.assertFalse(os.path.exists(os.path.join(self.root, "_duplicados")))
        self.assertEqual(run("undo.py", os.path.join(self.out, "journal.jsonl")).returncode, 0)

    def test_merge_extends_existing_xmp_and_undo_restores_prior_tags(self):
        """A pre-existing empty keeper sidecar is extended; undo restores absence."""
        ex(os.path.join(self.root, "keeper.jpg.xmp"), title="keep me")
        self.scan()
        self.assertEqual(self.group()["keeper"], os.path.join(self.root, "keeper.jpg"))
        res = run("apply.py", self.plan_path, "--apply", "--merge-metadata")
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        tags = exif_read(os.path.join(self.root, "keeper.jpg.xmp"))
        self.assertAlmostEqual(float(tags["GPSLatitude"]), 10.5, places=4)
        self.assertIn("2001:02:03", str(tags["DateTimeOriginal"]))
        res = run("undo.py", os.path.join(self.out, "journal.jsonl"))
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        tags = exif_read(os.path.join(self.root, "keeper.jpg.xmp"))
        self.assertNotIn("GPSLatitude", tags)
        self.assertNotIn("DateTimeOriginal", tags)
        # prior content survived the round trip
        r = subprocess.run(["exiftool", "-j", "-Title", os.path.join(self.root, "keeper.jpg.xmp")],
                           capture_output=True, text=True)
        self.assertIn("keep me", r.stdout)

    def test_merge_never_overwrites_existing_sidecar_tags(self):
        """A keeper XMP that already has GPS/date keeps it; nothing is merged."""
        subprocess.run(["exiftool", "-overwrite_original", "-q", "-q",
                        "-XMP-exif:GPSLatitude=1.0", "-XMP-exif:GPSLongitude=2.0",
                        "-XMP-exif:DateTimeOriginal=1999:01:02 03:04:05",
                        os.path.join(self.root, "keeper.jpg.xmp")], check=True)
        self.scan()
        res = run("apply.py", self.plan_path, "--apply", "--merge-metadata")
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertIn("already has", res.stdout)
        tags = exif_read(os.path.join(self.root, "keeper.jpg.xmp"))
        self.assertAlmostEqual(float(tags["GPSLatitude"]), 1.0, places=4)
        self.assertIn("1999:01:02", str(tags["DateTimeOriginal"]))
        self.assertNotIn('"action": "xmp-merge"',
                         open(os.path.join(self.out, "journal.jsonl")).read())

    def test_conflicting_dates_are_not_merged(self):
        """Keeper date D1 + loser date D2 -> date reported, never merged; GPS still merges.

        The loser carries no Make (not a second camera original), so the scan
        burst guard stays off and the pair groups; the apply layer then refuses
        the date (two camera originals with different dates never group at all:
        the scanner lists them as related, never moved).
        """
        exif("-Make=SynthCam", "-DateTimeOriginal=2001:02:03 04:05:06", os.path.join(self.root, "keeper.jpg"))
        exif("-Make=", "-DateTimeOriginal=2005:06:07 08:09:10",
             "-GPSLatitude=10.5", "-GPSLatitudeRef=N",
             "-GPSLongitude=20.5", "-GPSLongitudeRef=E",
             os.path.join(self.root, "small.jpg"))
        self.scan()
        self.assertEqual(self.group()["keeper"], os.path.join(self.root, "keeper.jpg"))
        res = run("apply.py", self.plan_path, "--apply", "--merge-metadata")
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertIn("[merge conflict]", res.stdout)
        self.assertIn("2001-02-03 04:05:06", res.stdout)
        self.assertIn("2005-06-07 08:09:10", res.stdout)
        # the independent GPS still merges, but no capture date is written
        tags = exif_read(os.path.join(self.root, "keeper.jpg.xmp"))
        self.assertAlmostEqual(float(tags["GPSLatitude"]), 10.5, places=4)
        self.assertNotIn("DateTimeOriginal", tags)
        # the loser still quarantines normally, alongside the partial merge
        self.assertTrue(os.path.isfile(os.path.join(self.root, "_duplicados", "small.jpg")))
        self.assertEqual(run("undo.py", os.path.join(self.out, "journal.jsonl")).returncode, 0)
        self.assertFalse(os.path.exists(os.path.join(self.root, "keeper.jpg.xmp")))

    def test_reference_keeper_is_never_touched(self):
        ref = os.path.join(self.tmp, "ref")
        os.makedirs(ref)
        shutil.copy2(os.path.join(self.root, "keeper.jpg"), os.path.join(ref, "master.jpg"))
        self.scan("--reference", ref, roots=[self.root])
        gs = [g for g in self.plan["groups"]
              if any(m["path"].endswith("master.jpg") for m in g["members"])]
        self.assertEqual(len(gs), 1)
        self.assertEqual(gs[0]["keeper"], os.path.join(ref, "master.jpg"))
        before = tree(ref)
        res = run("apply.py", self.plan_path, "--apply", "--merge-metadata",
                  "--reference", ref)
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertEqual(before, tree(ref))
        self.assertFalse(os.path.exists(os.path.join(ref, "master.jpg.xmp")))
        self.assertTrue(os.path.isfile(os.path.join(self.root, "_duplicados", "keeper.jpg")))

    def _scan_two_losers(self):
        """Keeper + two GPS losers (one dated re-encode to pin the group)."""
        ff("-y", "-i", os.path.join(self.root, "small.jpg"), "-vf", "scale=800:600", "-q:v", "5",
           os.path.join(self.root, "mid.jpg"))
        exif("-Make=SynthCam", "-DateTimeOriginal=2001:02:03 04:05:06",
             "-GPSLatitude=10.5", "-GPSLatitudeRef=N",
             "-GPSLongitude=20.5", "-GPSLongitudeRef=E",
             os.path.join(self.root, "mid.jpg"))
        return self.scan()

    def test_conflicting_gps_losers_are_not_merged(self):
        """Two losers with disagreeing GPS -> conflict reported, GPS not merged."""
        self._scan_two_losers()
        exif("-Make=SynthCam", "-DateTimeOriginal=2001:02:03 04:05:06",
             "-GPSLatitude=30.0", "-GPSLatitudeRef=N",
             "-GPSLongitude=40.0", "-GPSLongitudeRef=E",
             os.path.join(self.root, "small.jpg"))
        gs = [g for g in self.scan()["groups"]
              if any(m["path"].endswith("keeper.jpg") for m in g["members"])]
        self.assertEqual(len(gs), 1)
        losers = [m for m in gs[0]["members"] if not m.get("keep")]
        self.assertEqual(len(losers), 2, [m["path"] for m in gs[0]["members"]])
        res = run("apply.py", self.plan_path, "--apply", "--merge-metadata")
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertIn("[merge conflict]", res.stdout)
        self.assertIn("losers disagree on GPS", res.stdout)
        # date still merges; the disputed GPS is left out entirely
        tags = exif_read(os.path.join(self.root, "keeper.jpg.xmp"))
        self.assertIn("2001:02:03", str(tags.get("DateTimeOriginal", "")))
        self.assertNotIn("GPSLatitude", tags)

    def test_keeper_gps_disagreement_is_reported(self):
        """Keeper GPS + different loser GPS -> conflict reported, GPS not merged."""
        exif("-Make=SynthCam", "-GPSLatitude=10.5", "-GPSLatitudeRef=N",
             "-GPSLongitude=20.5", "-GPSLongitudeRef=E",
             os.path.join(self.root, "keeper.jpg"))
        exif("-Make=", "-GPSLatitude=30.0", "-GPSLatitudeRef=N",
             "-GPSLongitude=40.0", "-GPSLongitudeRef=E",
             os.path.join(self.root, "small.jpg"))
        gs = [g for g in self.scan()["groups"]
              if any(m["path"].endswith("keeper.jpg") for m in g["members"])]
        self.assertEqual(len(gs), 1)
        self.assertEqual([bool(m.get("keep")) for m in gs[0]["members"]].count(True), 1)
        res = run("apply.py", self.plan_path, "--apply", "--merge-metadata")
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertIn("[merge conflict]", res.stdout)
        self.assertIn("keeper has GPS", res.stdout)
        # date still merges; the disputed GPS is left out entirely
        tags = exif_read(os.path.join(self.root, "keeper.jpg.xmp"))
        self.assertIn("2001:02:03", str(tags.get("DateTimeOriginal", "")))
        self.assertNotIn("GPSLatitude", tags)

    def test_video_donor_contributes_gps_but_not_date(self):
        """A video loser's GPS merges at plan level; its date stays out (UTC)."""
        import sys
        sys.path.insert(0, SCRIPTS)
        try:
            import apply as ap
            import unittest.mock as mock
            g = {"members": [{"path": "/k.mp4", "keeper": True, "keep": True,
                              "dto": "", "gps": False},
                             {"path": "/d.mp4", "keep": False, "dto": "2001-02-03 04:05:06",
                              "gps": True}]}
            dm = {"/d.mp4": {"GPS:GPSLatitude": 10.5, "GPS:GPSLongitude": 20.5},
                  "/k.mp4": {}}
            with mock.patch.object(ap, "is_video", return_value=True):
                ops, notes = ap.plan_merge(g, dm)
            self.assertEqual(ops, {"gps": "/d.mp4"})
            self.assertTrue(any("UTC-ambiguous" in t for _, t in notes))
            self.assertNotIn("date", ops)
        finally:
            sys.path.remove(SCRIPTS)
            sys.modules.pop("apply", None)

    def test_southern_western_gps_round_trip(self):
        """S/W donor coords arrive negative; undo removes the created sidecar."""
        exif("-GPSLatitude=10.5", "-GPSLatitudeRef=S",
             "-GPSLongitude=20.5", "-GPSLongitudeRef=W",
             os.path.join(self.root, "small.jpg"))
        self.scan()
        res = run("apply.py", self.plan_path, "--apply", "--merge-metadata")
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        tags = exif_read(os.path.join(self.root, "keeper.jpg.xmp"))
        self.assertAlmostEqual(float(tags["GPSLatitude"]), -10.5, places=4)
        self.assertAlmostEqual(float(tags["GPSLongitude"]), -20.5, places=4)
        self.assertEqual(run("undo.py", os.path.join(self.out, "journal.jsonl")).returncode, 0)
        self.assertFalse(os.path.exists(os.path.join(self.root, "keeper.jpg.xmp")))

    def test_undo_refuses_tampered_or_missing_sidecar(self):
        """undo.py --dry-run validates: a changed/missing sidecar exits nonzero."""
        self.scan()
        res = run("apply.py", self.plan_path, "--apply", "--merge-metadata")
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        xmp = os.path.join(self.root, "keeper.jpg.xmp")
        with open(xmp, "ab") as fh:
            fh.write(b"tamper")
        dry = run("undo.py", os.path.join(self.out, "journal.jsonl"), "--dry-run")
        self.assertNotEqual(dry.returncode, 0, dry.stdout + dry.stderr)
        self.assertIn("changed since merge", dry.stdout + dry.stderr)
        self.assertEqual(run("undo.py", os.path.join(self.out, "journal.jsonl")).returncode, 1)
        self.assertIn("changed since merge",
                      run("undo.py", os.path.join(self.out, "journal.jsonl"), "--dry-run").stdout)
        os.unlink(xmp)
        missing = run("undo.py", os.path.join(self.out, "journal.jsonl"), "--dry-run")
        self.assertNotEqual(missing.returncode, 0, missing.stdout + missing.stderr)
        self.assertIn("missing", missing.stdout + missing.stderr)

    def test_undo_reports_missing_exiftool_cleanly(self):
        """undo of an extended sidecar without exiftool refuses instead of crashing."""
        self.scan()
        res = run("apply.py", self.plan_path, "--apply", "--merge-metadata")
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        import pathlib
        journal = pathlib.Path(os.path.join(self.out, "journal.jsonl")).read_text()
        rec = [json.loads(line) for line in journal.splitlines()
               if '"xmp-merge"' in line][0]
        rec["prior_sha"] = "dead"
        rec["prior_tags"] = {}
        import hashlib
        rec["sha_after"] = hashlib.sha256(
            pathlib.Path(os.path.join(self.root, "keeper.jpg.xmp")).read_bytes()).hexdigest()
        sys.path.insert(0, SCRIPTS)
        try:
            import apply as ap
            import undo as u
            old = os.environ.get("PATH", "")
            os.environ["PATH"] = self.tmp  # no exiftool here
            try:
                self.assertIn("exiftool", u.undo_merge(rec, False))
            finally:
                os.environ["PATH"] = old
        finally:
            sys.path.remove(SCRIPTS)
            for m in ("apply", "undo"):
                sys.modules.pop(m, None)

    def test_partial_rerun_merges_from_quarantine(self):
        """A donor quarantined by a crashed first run still merges on re-run."""
        self.scan()
        first = run("apply.py", self.plan_path, "--apply", "--merge-metadata")
        self.assertEqual(first.returncode, 0, first.stdout + first.stderr)
        self.assertTrue(os.path.isfile(os.path.join(self.root, "keeper.jpg.xmp")))
        # simulate a crash AFTER the moves but BEFORE the merge journal write:
        # the merge record is dropped while the loser stays quarantined
        journal = os.path.join(self.out, "journal.jsonl")
        lines = [json.loads(ln) for ln in open(journal).read().splitlines()]
        dropped = [ln for ln in lines if ln.get("action") != "xmp-merge"]
        self.assertLess(len(dropped), len(lines))
        open(journal, "w").write("".join(json.dumps(r) + "\n" for r in dropped))
        os.unlink(os.path.join(self.root, "keeper.jpg.xmp"))
        res = run("apply.py", self.plan_path, "--apply", "--merge-metadata")
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertIn("[merge]", res.stdout)
        self.assertTrue(os.path.isfile(os.path.join(self.root, "keeper.jpg.xmp")))
        self.assertEqual(run("undo.py", journal).returncode, 0)
        self.assertFalse(os.path.exists(os.path.join(self.root, "keeper.jpg.xmp")))

    def test_failed_merge_leaves_no_sidecar(self):
        """A merge that fails half-way is rolled back: no stray XMP remains."""
        sys.path.insert(0, SCRIPTS)
        try:
            import apply as ap
            orig = ap.run_merge

            def boom(xmp, gps_donor, dto_value):
                open(xmp, "wb").write(b"partial")
                raise RuntimeError("simulated exiftool fail")

            ap.run_merge = boom
            keeper = os.path.join(self.tmp, "k.jpg")
            try:
                ap._apply_merge({"keeper": keeper}, {"date": ("/d", "2001-02-03 04:05:06")},
                                [("u", "media", "/d", "/q/d", "/q")], __import__("io").StringIO(), {})
            except RuntimeError:
                pass
            else:
                self.fail("expected RuntimeError")
            finally:
                ap.run_merge = orig
            self.assertFalse(os.path.exists(keeper + ".xmp"))
        finally:
            sys.path.remove(SCRIPTS)
            sys.modules.pop("apply", None)


def ex(path, title):
    r = subprocess.run(["exiftool", "-q", "-q", "-XMP-dc:Title=" + title, path],
                       capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr


class PlaceholderKeeperSidecar(unittest.TestCase):
    """DEDUP-SAFETY2 (P1): an evicted <keeper>.xmp must never be read.

    The merge-metadata path queries donors through the placeholder-refusing
    filter, but the keeper's own sidecar was read (exiftool + SHA-256) and
    written (exiftool merge) with no gate - touching it triggers the cloud
    download. Fail-before: the old code calls exiftool on the placeholder
    (the assertion below fires); the new code skips the merge with a note
    before any read. Hermetic: fabricated Windows stats, no tools needed.
    """

    def test_placeholder_keeper_sidecar_skips_merge_unread(self):
        import unittest.mock as mock
        sys.path.insert(0, SCRIPTS)
        try:
            import apply as ap
            tmp = os.path.realpath(tempfile.mkdtemp(prefix="dedup_mergeph_"))
            self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
            keeper = os.path.join(tmp, "keeper.jpg")
            open(keeper, "wb").write(b"\xff\xd8" + b"0" * 5000)
            donor = os.path.join(tmp, "donor.jpg")
            open(donor, "wb").write(b"\xff\xd8" + b"1" * 5000)
            xmp = keeper + ".xmp"
            open(xmp, "w").write(
                "<x:xmpmeta><rdf:Description>"
                "<exif:GPSLatitude>10.5</exif:GPSLatitude>"
                "</rdf:Description></x:xmpmeta>")
            target = os.path.realpath(xmp)

            class FakeWin:
                st_blocks = 8
                st_flags = 0
                st_file_attributes = 0x00400000  # RECALL_ON_DATA_ACCESS

            real_stat = os.stat
            size = real_stat(target).st_size

            def fake_stat(path, *a, **k):
                if os.path.realpath(path) == target:
                    st = FakeWin()
                    st.st_size = size
                    return st
                return real_stat(path, *a, **k)

            real_open = open
            opened = []

            def spy_open(path, *a, **k):
                if os.path.realpath(str(path)) == target:
                    opened.append(str(path))
                return real_open(path, *a, **k)

            def no_read(*a, **k):
                raise AssertionError("placeholder keeper sidecar must not be read")

            with mock.patch.object(os, "stat", side_effect=fake_stat), \
                    mock.patch("builtins.open", side_effect=spy_open), \
                    mock.patch.object(ap.ml, "exiftool_json", side_effect=no_read):
                use_gps, use_date, skips = ap._sidecar_guard(
                    xmp, {"gps": donor, "date": (donor, "2001-02-03 04:05:06")})
                self.assertEqual((use_gps, use_date), (False, False),
                                 "a placeholder keeper sidecar merges nothing")
                self.assertTrue(any("placeholder" in t for _, t in skips),
                                "the skip must name the placeholder, got %r" % (skips,))
                merged, notes = ap._apply_merge(
                    {"keeper": keeper}, {"gps": donor}, [],
                    __import__("io").StringIO(), {donor: donor})
                self.assertIsNone(merged,
                                  "a placeholder keeper sidecar merges nothing")
                self.assertTrue(any("placeholder" in t for _, t in notes),
                                "the skip must name the placeholder, got %r" % (notes,))
            self.assertEqual(opened, [],
                             "a placeholder keeper sidecar must never be opened")
            self.assertEqual(open(xmp).read().count("GPSLatitude"), 2,
                             "the evicted sidecar must be left untouched")
        finally:
            sys.path.remove(SCRIPTS)
            sys.modules.pop("apply", None)


if __name__ == "__main__":
    unittest.main(verbosity=2)
