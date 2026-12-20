#!/usr/bin/env python3
"""Compact related representation for exact-class pairs (#507).

Fail-before: two exact classes of N copies linked by `_image_gates`
(different framing/aspect <= pHash 8, `testsrc2` 320x200 vs 320x208) made the
old scan materialise |C1| x |C2| = N*N related records/dicts in plan.json and
report.csv. The new code emits ONE compact class-pair record carrying both
member lists and the pair count; every file stays reachable in plan.json,
report.csv and report.html, while 1-a-1 pairs keep the legacy per-file rows.

Run: python3 -I plugins/media-dedup/tests/test_related_classes.py
"""
import csv
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPTS = os.path.join(os.path.dirname(HERE), "skills", "media-dedup", "scripts")
sys.path.insert(0, SCRIPTS)
import scan  # noqa: E402

FF = ["ffmpeg", "-nostdin", "-hide_banner", "-v", "error", "-y"]
HAVE = bool(shutil.which("ffmpeg") and shutil.which("ffprobe")
            and shutil.which("exiftool"))
STAMP = 1_600_000_000
N = 50


def make_pair_pngs(tmp):
    """testsrc2 320x200 (A) and 320x208 (B): pHash 2, aspect 4 % -> related."""
    a, b = os.path.join(tmp, "a.png"), os.path.join(tmp, "b.png")
    for path, size in ((a, "320x200"), (b, "320x208")):
        r = subprocess.run(FF + ["-f", "lavfi", "-i", "testsrc2=size=" + size,
                                 "-frames:v", "1", path],
                           capture_output=True, text=True)
        if r.returncode != 0:
            raise RuntimeError("ffmpeg failed: " + r.stderr)
    return a, b


def run_scan(lib, out, jobs=2, thumbs=False):
    cmd = [sys.executable, "-I", os.path.join(SCRIPTS, "scan.py"), lib,
           "--out", out, "--min-age", "0", "--cache", "", "--jobs", str(jobs)]
    if not thumbs:
        cmd.append("--no-thumbs")
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0:
        raise AssertionError("scan failed:\n" + r.stdout + r.stderr[-3000:])
    return r


def read_plan(out):
    with open(os.path.join(out, "plan.json"), encoding="utf-8") as fh:
        return json.load(fh)


@unittest.skipUnless(HAVE, "needs ffmpeg/ffprobe/exiftool")
class RelatedClassPair(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="dedup_relclass_")
        src = os.path.join(cls.tmp, "src")
        os.makedirs(src)
        a, b = make_pair_pngs(src)
        cls.lib = os.path.join(cls.tmp, "lib")
        os.makedirs(cls.lib)
        cls.a_paths, cls.b_paths = [], []
        for i in range(N):
            pa = os.path.join(cls.lib, "a_%03d.png" % i)
            pb = os.path.join(cls.lib, "b_%03d.png" % i)
            shutil.copyfile(a, pa)
            shutil.copyfile(b, pb)
            cls.a_paths.append(pa)
            cls.b_paths.append(pb)
        for p in cls.a_paths + cls.b_paths:
            os.utime(p, (STAMP, STAMP))
        cls.out = os.path.join(cls.tmp, "out")
        run_scan(cls.lib, cls.out, jobs=2)
        cls.plan = read_plan(cls.out)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def test_two_exact_classes_stay_compact_not_cartesian(self):
        rel = self.plan["related"]
        self.assertLessEqual(len(rel), 4,
                             "related materialised N^2 rows for two exact classes: %d" % len(rel))
        cps = [r for r in rel if r.get("class_pair")]
        self.assertEqual(len(cps), 1, "expected exactly one compact class-pair record")
        r = cps[0]
        self.assertEqual(r["pair_count"], N * N)
        self.assertEqual(r["members_a"], self.a_paths)
        self.assertEqual(r["members_b"], self.b_paths)
        self.assertIn("framing/aspect", r["why"])
        self.assertEqual(sum(scan._rel_pair_count(x) for x in rel), N * N)
        self.assertIn("series", r)
        self.assertIsNotNone(r["series"])
        plan_size = os.path.getsize(os.path.join(self.out, "plan.json"))
        csv_size = os.path.getsize(os.path.join(self.out, "report.csv"))
        self.assertLess(plan_size, 250_000,
                        "plan.json still carries the Cartesian expansion (%d bytes)" % plan_size)
        self.assertLess(csv_size, 150_000,
                        "report.csv still carries the Cartesian expansion (%d bytes)" % csv_size)
        with open(os.path.join(self.out, "report.csv"), encoding="utf-8", newline="") as fh:
            rows = list(csv.reader(fh))
        rel_rows = [w for w in rows[1:] if len(w) > 1 and w[1] == "related"]
        self.assertLessEqual(len(rel_rows), 4,
                             "report.csv has %d related rows (expected O(1) class pairs)" % len(rel_rows))
        with open(os.path.join(self.out, "summary.txt"), encoding="utf-8") as fh:
            summary = fh.read()
        self.assertIn("%d pair(s)" % (N * N), summary)
        self.assertIn("related (review only, never moved): %d pair(s) in 1 record(s)" % (N * N),
                      summary)

    def test_every_file_is_reachable_in_report_and_csv(self):
        csv_path = os.path.join(self.out, "report.csv")
        with open(csv_path, encoding="utf-8") as fh:
            csv_text = fh.read()
        for p in self.a_paths + self.b_paths:
            self.assertTrue(p in csv_text, "file missing from report.csv: %s" % p)
        # Render the stored compact related records (no thumbnails needed).
        html_out = os.path.join(self.tmp, "html_out")
        os.makedirs(html_out)
        real_thumb = scan.sl.write_thumbnail
        scan.sl.write_thumbnail = lambda path, dest, **kw: open(dest, "wb").close()
        try:
            scan.write_html(html_out, [], self.plan["related"], workers=1)
        finally:
            scan.sl.write_thumbnail = real_thumb
        with open(os.path.join(html_out, "report.html"), encoding="utf-8") as fh:
            page = fh.read()
        self.assertTrue("class pair" in page, "report.html has no compact class-pair block")
        self.assertTrue(("%d pair(s)" % (N * N)) in page, "pair count missing from report.html")
        self.assertIn("<details", page)
        for p in self.a_paths + self.b_paths:
            self.assertTrue(p in page, "file missing from report.html: %s" % p)
        self.assertLess(len(page.encode("utf-8")), 2_000_000)


@unittest.skipUnless(HAVE, "needs ffmpeg/ffprobe/exiftool")
class JobsDeterminism(unittest.TestCase):
    def test_jobs_1_vs_4_byte_identical_with_compact_classes(self):
        tmp = tempfile.mkdtemp(prefix="dedup_relclass_jobs_")
        try:
            src = os.path.join(tmp, "src")
            os.makedirs(src)
            a, b = make_pair_pngs(src)
            lib = os.path.join(tmp, "lib")
            os.makedirs(lib)
            for i in range(4):
                for name, s in (("a_%d.png" % i, a), ("b_%d.png" % i, b)):
                    p = os.path.join(lib, name)
                    shutil.copyfile(s, p)
                    os.utime(p, (STAMP, STAMP))
            outs = {}
            for jobs in (1, 4):
                out = os.path.join(tmp, "out%d" % jobs)
                run_scan(lib, out, jobs=jobs, thumbs=True)
                outs[jobs] = out
            p1, p4 = read_plan(outs[1]), read_plan(outs[4])
            p1.pop("created", None)
            p4.pop("created", None)
            p1.get("scan_options", {}).pop("workers", None)
            p4.get("scan_options", {}).pop("workers", None)
            self.assertEqual(json.dumps(p1, sort_keys=True), json.dumps(p4, sort_keys=True),
                             "plan.json differs for --jobs 1 vs 4")
            rel = p1["related"]
            self.assertEqual(len(rel), 1)
            self.assertEqual(rel[0]["pair_count"], 16)
            for name in ("report.csv", "report.html"):
                with open(os.path.join(outs[1], name), "rb") as fh:
                    one = fh.read()
                with open(os.path.join(outs[4], name), "rb") as fh:
                    four = fh.read()
                self.assertEqual(one, four, "%s differs for --jobs 1 vs 4" % name)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


class SeriesExpansion(unittest.TestCase):
    def test_assign_series_counts_every_compact_member(self):
        rel = [{
            "a": "/lib/a0.jpg", "b": "/lib/b0.jpg",
            "why": "looks alike but 64 tile(s) differ (max 58.30, mean 22.10, tonal bias 9.40)",
            "class_pair": True, "pair_count": 16,
            "members_a": ["/lib/a%d.jpg" % i for i in range(4)],
            "members_b": ["/lib/b%d.jpg" % i for i in range(4)],
        }]
        got = scan.assign_series(rel)
        self.assertEqual(got, {("/lib/a0.jpg", "/lib/b0.jpg"): "S1"},
                         "compact class-pair members must join one series component")


if __name__ == "__main__":
    unittest.main(verbosity=2)
