#!/usr/bin/env python3
"""Related review volume (#587): stable category/partner_path columns, summary
counts, actionability order and --related-detail series collapse.

Part A (no media): pure fixtures for every stable category code, CSV columns
(append-only, evidence kept), summary counts matching the CSV rows, series
collapse row count = series + non-series records, compact class-pair records.
Part B (real ffmpeg/exiftool fixtures): one small library per category, then a
burst series + video pair to prove --related-detail series collapses rows while
plan.json stays byte-identical (groups/verdicts/related unchanged).

Run: python3 -I plugins/media-dedup/tests/test_related_volume.py
"""
import copy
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

HAVE = bool(shutil.which("ffmpeg") and shutil.which("ffprobe")
            and shutil.which("exiftool"))
FF = ["ffmpeg", "-nostdin", "-hide_banner", "-v", "error", "-y"]
STAMP = 1_600_000_000
OLD_COLUMNS = ["group", "tier", "action", "path", "resolution", "size_bytes", "duration",
               "codec", "capture_date", "gps", "reason", "evidence", "risk", "series"]

WHY = {
    "chained_same": ("looks the same (pHash 0, tiles max 1.5 mean 1.0 bias 2.0 @ 480x360, "
                     "local detail 0.0 @ 1280x960), but not grouped: not the same as every "
                     "member of the other's group (chained match) - review"),
    "edited_or_reencoded": ("looks alike but 3 tile(s) differ (max 12.0, mean 8.0, "
                            "tonal bias 15.0) - edited/filtered/HDR version?"),
    "similar_picture": "similar picture (pHash 10)",
    "different_framing": "similar picture, different framing/aspect (pHash 6)",
    "same_scenes_diff_length": "same scenes, different length (trimmed/edited copy?)",
    "video_looks_alike": "video looks alike but frame at 40% differs (best aligned max tile 9)",
    "other": "legacy reason that matches no known pattern",
    "separate_shot_burst": ("separate shots (capture times 2001:02:03 04:05:06.100 vs "
                            "2001:02:03 04:05:06.400) - burst or retake"),
}


def make_rel():
    rel = []
    for i, code in enumerate(scan.RELATED_CODES):
        rel.append({"a": f"/lib/{code}_a.jpg", "b": f"/lib/{code}_b.jpg",
                    "why": WHY[code], "risk": 0.1 + 0.05 * i})
    return rel


def summary_lines(rel, detail="full", rows=None):
    lines = scan.related_summary_lines(rel, detail, csv_rows=rows)
    out = {}
    for line in lines:
        if line.startswith("related by category: "):
            out["category"] = dict(
                (p.split()[0], int(p.split()[1]))
                for p in line.split(": ", 1)[1].split(", "))
        elif line.startswith("related by category pairs: "):
            out["category_pairs"] = dict(
                (p.split()[0], int(p.split()[1]))
                for p in line.split(": ", 1)[1].split(", "))
        elif line.startswith("related actionable"):
            out["actionable"] = int(line.rsplit(": ", 1)[1].split()[0])
        elif line.startswith("related (review only"):
            out["total"] = int(line.split(": ", 1)[1].split()[0])
        elif line.startswith("related report.csv rows:"):
            out["rows"] = int(line.split(":", 1)[1].split()[0])
    return lines, out


class RelatedCodes(unittest.TestCase):
    def test_stable_codes_and_actionability_order(self):
        self.assertEqual(scan.RELATED_CODES, (
            "chained_same", "edited_or_reencoded", "similar_picture",
            "different_framing", "same_scenes_diff_length", "video_looks_alike",
            "other", "separate_shot_burst"))
        for code in scan.RELATED_CODES:
            self.assertEqual(scan.related_code(WHY[code]), code)
        self.assertEqual(scan.related_code(
            "looks alike at 640px (tiles max 8.20) but local detail differs - review"),
            "edited_or_reencoded")
        self.assertEqual(scan.related_code(
            "video looks alike but audio: only one copy has sound"), "video_looks_alike")


class CsvAndSummary(unittest.TestCase):
    def test_csv_columns_are_append_only(self):
        self.assertEqual(scan.CSV_COLUMNS[:len(OLD_COLUMNS)], OLD_COLUMNS)
        self.assertEqual(scan.CSV_COLUMNS[len(OLD_COLUMNS):], ["category", "partner_path"])

    def test_full_rows_category_partner_order_and_summary(self):
        rel = make_rel()
        rows = scan.related_csv_rows(rel, "full")
        self.assertEqual([r["category"] for r in rows], list(scan.RELATED_CODES))
        for r, code in zip(rows, scan.RELATED_CODES):
            self.assertEqual(r["path"], f"/lib/{code}_a.jpg")
            self.assertEqual(r["partner_path"], f"/lib/{code}_b.jpg")
            self.assertEqual(r["tier"], "related")
            self.assertEqual(r["action"], "review")
            self.assertNotEqual(r["evidence"], r["partner_path"],
                                "evidence must not be the partner path")
            self.assertIn(WHY[code], r["evidence"])
            self.assertIn(WHY[code], r["reason"])
        lines, counts = summary_lines(rel, "full", rows=len(rows))
        self.assertEqual(counts["total"], len(rows))
        self.assertEqual(counts["rows"], len(rows))
        self.assertEqual(counts["category"], dict((c, 1) for c in scan.RELATED_CODES))
        self.assertEqual(counts["actionable"], len(rows) - 1)
        self.assertTrue(any("related report.csv rows: 8" in l for l in lines))

    def test_series_collapse_row_count_and_representative(self):
        rel = []
        files = ["/lib/burst_%d.jpg" % i for i in range(4)]
        for x in range(4):
            for y in range(x + 1, 4):
                rel.append({"a": files[x], "b": files[y], "why": WHY["separate_shot_burst"],
                            "risk": 0.05, "series": "S1"})
        rel.append({"a": "/lib/edit_a.jpg", "b": "/lib/edit_b.jpg",
                    "why": WHY["edited_or_reencoded"], "risk": 0.5, "series": None})
        rel.append({"a": "/lib/sim_a.jpg", "b": "/lib/sim_b.jpg",
                    "why": WHY["similar_picture"], "risk": 0.4, "series": None})
        before = copy.deepcopy(rel)
        full = scan.related_csv_rows(rel, "full")
        collapsed = scan.related_csv_rows(rel, "series")
        self.assertEqual(len(full), 8)
        self.assertEqual(len(collapsed), 2 + 1, "series + non-series rows")
        self.assertEqual(rel, before, "related_csv_rows mutated its input")
        srow = [r for r in collapsed if r["series"] == "S1"]
        self.assertEqual(len(srow), 1)
        srow = srow[0]
        self.assertEqual(srow["category"], "separate_shot_burst")
        self.assertIn("series S1: 6 pair(s), 4 file(s), 6 record(s)", srow["reason"])
        self.assertIn("series S1: 6 pair(s), 4 file(s), 6 record(s)", srow["evidence"])
        self.assertEqual([r["category"] for r in collapsed[:2]],
                         ["edited_or_reencoded", "similar_picture"])
        lines, counts = summary_lines(rel, "series", rows=len(collapsed))
        self.assertEqual(counts["rows"], 3)
        self.assertEqual(counts["total"], 8)
        self.assertEqual(counts["category"], {
            "chained_same": 0, "edited_or_reencoded": 1, "similar_picture": 1,
            "different_framing": 0, "same_scenes_diff_length": 0,
            "video_looks_alike": 0, "other": 0, "separate_shot_burst": 1})
        self.assertEqual(counts["category_pairs"]["separate_shot_burst"], 6)
        self.assertEqual(counts["actionable"], 2)
        self.assertTrue(any("detail series" in l and "plan.json keeps 8 record(s)" in l
                            for l in lines))

    def test_compact_class_pair_keeps_members_and_pairs(self):
        rel = [{"a": "/lib/a0.png", "b": "/lib/b0.png",
                "why": WHY["different_framing"], "risk": 0.55, "series": None,
                "class_pair": True, "pair_count": 4,
                "members_a": ["/lib/a0.png", "/lib/a1.png"],
                "members_b": ["/lib/b0.png", "/lib/b1.png"]}]
        rows = scan.related_csv_rows(rel, "full")
        self.assertEqual(len(rows), 1)
        r = rows[0]
        self.assertEqual(r["category"], "different_framing")
        self.assertEqual(r["partner_path"], "/lib/b0.png")
        self.assertIn("class pair 2x2 = 4 pairs", r["reason"])
        self.assertIn("/lib/a1.png", r["reason"])
        _lines, counts = summary_lines(rel, "full", rows=1)
        self.assertEqual(counts["total"], 4)
        self.assertEqual(counts["category"]["different_framing"], 1)


@unittest.skipUnless(HAVE, "needs ffmpeg/ffprobe/exiftool")
class CategoryEndToEnd(unittest.TestCase):
    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp(prefix="dedup_vol_"))
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def _run(self, lib, name="out", extra=()):
        for d, _, fs in os.walk(lib):
            for f in fs:
                os.utime(os.path.join(d, f), (STAMP, STAMP))
        out = os.path.join(self.tmp, name)
        env = dict(os.environ, XDG_CACHE_HOME=os.path.join(self.tmp, "xdg"))
        cmd = [sys.executable, "-I", os.path.join(SCRIPTS, "scan.py"), lib,
               "--out", out, "--min-age", "0", "--no-thumbs", "--cache", "",
               "--jobs", "2"] + list(extra)
        r = subprocess.run(cmd, capture_output=True, text=True, env=env, timeout=180)
        self.assertEqual(r.returncode, 0, r.stdout[-1000:] + r.stderr[-2000:])
        with open(os.path.join(out, "report.csv"), newline="", encoding="utf-8") as fh:
            rows = list(csv.DictReader(fh))
        with open(os.path.join(out, "plan.json"), encoding="utf-8") as fh:
            plan = json.load(fh)
        with open(os.path.join(out, "summary.txt"), encoding="utf-8") as fh:
            summary = fh.read()
        return out, rows, plan, summary, r.stdout

    def _new_lib(self, name):
        lib = os.path.join(self.tmp, name)
        os.makedirs(lib)
        return lib

    @staticmethod
    def _ff(*args):
        subprocess.run(FF + list(args), check=True, capture_output=True, text=True)

    @staticmethod
    def _exif(*args):
        subprocess.run(["exiftool", "-overwrite_original", "-q", "-q"] + list(args),
                       check=True, capture_output=True, text=True)

    @staticmethod
    def _plasma(k):
        a, b, c = 11 + 7 * k, 9 + 5 * k, 61 + 13 * k
        return (f"nullsrc=size=1280x960,format=rgb24,geq="
                f"r='128+127*sin(X/{a}+Y/{c}+sin(Y/{b})*3)':"
                f"g='128+127*sin(X/{b}-Y/{a}+sin(X/{c})*2)':"
                f"b='128+127*sin((X+Y)/{c}+sin(X*Y/183600)*4)'")

    def _photo(self, path, k, *vf):
        args = ["-f", "lavfi", "-i", self._plasma(k), "-frames:v", "1"]
        if vf:
            args += ["-vf", ",".join(vf)]
        self._ff(*(args + ["-q:v", "2", path]))

    def _derive(self, src, dst, *vf):
        args = ["-i", src]
        if vf:
            args += ["-vf", ",".join(vf)]
        self._ff(*(args + ["-frames:v", "1", "-q:v", "2", dst]))

    def _check_summary(self, rows, summary):
        rel_rows = [r for r in rows if r["tier"] == "related"]
        by_cat = dict((c, 0) for c in scan.RELATED_CODES)
        for r in rel_rows:
            self.assertIn(r["category"], scan.RELATED_CODES)
            self.assertTrue(r["partner_path"])
            self.assertNotEqual(r["evidence"], r["partner_path"])
            by_cat[r["category"]] += 1
        line = next(l for l in summary.splitlines() if l.startswith("related by category: "))
        got = dict((p.split()[0], int(p.split()[1]))
                   for p in line.split(": ", 1)[1].split(", "))
        self.assertEqual(got, by_cat, "summary category counts != CSV rows")
        actionable = len(rel_rows) - by_cat["separate_shot_burst"]
        self.assertIn("related actionable (excludes separate_shot_burst): %d pair(s)"
                      % actionable, summary)
        self.assertIn("related report.csv rows: %d (detail full" % len(rel_rows), summary)
        ranks = [scan._RELATED_CODE_RANK[r["category"]] for r in rel_rows]
        self.assertEqual(ranks, sorted(ranks), "CSV related rows not in actionability order")

    def test_each_category(self):
        cases = {}

        def chain(lib):
            self._ff("-f", "lavfi", "-i", "testsrc2=size=960x720", "-frames:v", "1",
                     os.path.join(lib, "chain_a.png"))
            for n, k in (("b", 2), ("c", 4)):
                self._ff("-i", os.path.join(lib, "chain_a.png"), "-vf",
                         f"lutrgb=r=val+{k}:g=val+{k}:b=val+{k}", "-frames:v", "1",
                         os.path.join(lib, f"chain_{n}.png"))
        cases["chained_same"] = chain

        def edited(lib):
            self._photo(os.path.join(lib, "a.jpg"), 21)
            self._derive(os.path.join(lib, "a.jpg"), os.path.join(lib, "b.jpg"),
                         "eq=brightness=0.06")
        cases["edited_or_reencoded"] = edited

        def similar(lib):
            self._ff("-f", "lavfi", "-i", "testsrc2=size=640x480", "-frames:v", "1",
                     os.path.join(lib, "a.png"))
            self._ff("-i", os.path.join(lib, "a.png"), "-vf", "crop=iw*0.9:ih*0.9",
                     "-frames:v", "1", os.path.join(lib, "b.png"))
        cases["similar_picture"] = similar

        def framing(lib):
            self._ff("-f", "lavfi", "-i", "testsrc2=size=640x480", "-frames:v", "1",
                     os.path.join(lib, "a.png"))
            self._ff("-f", "lavfi", "-i", "testsrc2=size=640x440", "-frames:v", "1",
                     os.path.join(lib, "b.png"))
        cases["different_framing"] = framing

        def burst(lib):
            self._photo(os.path.join(lib, "b1.jpg"), 7)
            self._derive(os.path.join(lib, "b1.jpg"), os.path.join(lib, "b2.jpg"),
                         "crop=iw-20:ih-12:20:12,pad=iw+20:ih+12:0:0")
            for n, sub in (("b1", "100"), ("b2", "400")):
                self._exif("-Make=SynthCam", "-Model=Fixture 1",
                           "-DateTimeOriginal=2001:02:03 04:05:06",
                           f"-SubSecTimeOriginal={sub}", os.path.join(lib, n + ".jpg"))
        cases["separate_shot_burst"] = burst

        def trimvideo(lib):
            self._ff("-f", "lavfi", "-i", "mandelbrot=size=480x270:rate=30",
                     "-f", "lavfi", "-i", "anoisesrc=d=8:c=pink:a=0.5:seed=3", "-t", "8",
                     "-c:v", "libx264", "-crf", "14", "-pix_fmt", "yuv420p",
                     "-c:a", "aac", "-b:a", "128k", "-shortest",
                     os.path.join(lib, "clip.mp4"))
            self._ff("-i", os.path.join(lib, "clip.mp4"), "-t", "4.5", "-c:v", "libx264",
                     "-crf", "14", "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "128k",
                     os.path.join(lib, "clip_trim.mp4"))
        cases["same_scenes_diff_length"] = trimvideo

        def editvideo(lib):
            self._ff("-f", "lavfi", "-i", "testsrc2=size=320x180:rate=30",
                     "-f", "lavfi", "-i", "anoisesrc=d=4:c=pink:a=0.5:seed=3", "-t", "4",
                     "-c:v", "libx264", "-crf", "20", "-pix_fmt", "yuv420p",
                     "-c:a", "aac", "-b:a", "96k", "-shortest",
                     os.path.join(lib, "clip.mp4"))
            self._ff("-i", os.path.join(lib, "clip.mp4"), "-vf",
                     "drawbox=x=0:y=0:w=iw:h=ih:color=red@0.9:t=fill:enable='between(t,1.5,2.5)'",
                     "-c:v", "libx264", "-crf", "20", "-pix_fmt", "yuv420p",
                     "-c:a", "aac", "-b:a", "96k", os.path.join(lib, "clip_edit.mp4"))
        cases["video_looks_alike"] = editvideo

        for expected, build in cases.items():
            lib = self._new_lib("lib_" + expected)
            build(lib)
            _out, rows, plan, summary, stdout = self._run(lib, "out_" + expected)
            rel_rows = [r for r in rows if r["tier"] == "related"]
            self.assertTrue(any(r["category"] == expected for r in rel_rows),
                            f"{expected}: got {[r['category'] for r in rel_rows]}")
            for r in rel_rows:
                self.assertTrue(os.path.isabs(r["partner_path"]))
                self.assertNotEqual(r["partner_path"], r["path"])
            self._check_summary(rows, summary)
            self.assertIn("related actionable", stdout)
            self.assertIn("related by category:", stdout)
            # plan.json keeps its complete risk-ordered related records
            self.assertEqual(len(plan["related"]), len(rel_rows))
            risks = [x["risk"] for x in plan["related"]]
            self.assertEqual(risks, sorted(risks, reverse=True))

    def test_series_collapse_keeps_plan_complete_and_identical(self):
        lib = self._new_lib("series_lib")
        src = os.path.join(lib, "burst_0.jpg")
        self._photo(src, 24)
        for i in range(1, 4):
            self._derive(src, os.path.join(lib, f"burst_{i}.jpg"),
                         f"crop=iw-{2 * i}:ih-{2 * i}:{i}:{i},pad=iw+{2 * i}:ih+{2 * i}:0:0")
        for i, sub in enumerate(("100", "200", "300", "400")):
            self._exif("-Make=SynthCam", "-Model=Fixture 1",
                       "-DateTimeOriginal=2001:02:03 04:05:06",
                       f"-SubSecTimeOriginal={sub}", os.path.join(lib, f"burst_{i}.jpg"))
        self._ff("-f", "lavfi", "-i", "mandelbrot=size=480x270:rate=30",
                 "-f", "lavfi", "-i", "anoisesrc=d=8:c=pink:a=0.5:seed=3", "-t", "8",
                 "-c:v", "libx264", "-crf", "14", "-pix_fmt", "yuv420p",
                 "-c:a", "aac", "-b:a", "128k", "-shortest", os.path.join(lib, "clip.mp4"))
        self._ff("-i", os.path.join(lib, "clip.mp4"), "-t", "4.5", "-c:v", "libx264",
                 "-crf", "14", "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "128k",
                 os.path.join(lib, "clip_trim.mp4"))
        out_f, rows_f, plan_f, sum_f, _ = self._run(lib, "out_full", ("--related-detail", "full"))
        out_s, rows_s, plan_s, sum_s, _ = self._run(lib, "out_series",
                                                    ("--related-detail", "series"))
        rel_f = [r for r in rows_f if r["tier"] == "related"]
        rel_s = [r for r in rows_s if r["tier"] == "related"]
        self.assertEqual(len(rel_f), 7, "6 burst pairs + 1 video pair")
        self.assertEqual(len(rel_s), 2, "1 burst series + 1 non-series video pair")
        srows = [r for r in rel_s if r["series"] == "S1"]
        self.assertEqual(len(srows), 1)
        self.assertIn("series S1: 6 pair(s), 4 file(s), 6 record(s)", srows[0]["reason"])
        self.assertEqual(srows[0]["category"], "separate_shot_burst")
        self.assertTrue(any(r["category"] == "same_scenes_diff_length" for r in rel_s))
        self.assertIn("related report.csv rows: 2 (detail series; plan.json keeps 7 record(s))",
                      sum_s)
        self.assertEqual(len(plan_f["related"]), 7)
        self.assertEqual(len(plan_s["related"]), 7)
        self.assertEqual(json.dumps(plan_f["groups"], sort_keys=True),
                         json.dumps(plan_s["groups"], sort_keys=True))
        self.assertEqual(json.dumps(plan_f["related"], sort_keys=True),
                         json.dumps(plan_s["related"], sort_keys=True),
                         "plan.json related changed with --related-detail")
        self.assertEqual(json.dumps(plan_f["manifest"], sort_keys=True),
                         json.dumps(plan_s["manifest"], sort_keys=True))


if __name__ == "__main__":
    unittest.main(verbosity=2)
