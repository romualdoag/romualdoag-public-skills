#!/usr/bin/env python3
"""Related-pairs report tests (D18, issue #75): risk order, series collapse, no cap.

Part A (no ffmpeg): 600 synthetic related pairs straight into scan.write_html -
every pair must be reachable in report.html (the old code capped at 500), flat
pairs paginated and ordered by risk (closest to "same" first), and the big
template-like component collapsed into one expandable <details> block.

Part B (real ffmpeg fixtures): one base picture plus local-edit variants that
are all mutually related form a single series end to end (scan.py -> plan.json,
report.csv, report.html).

Run: python3 -I plugins/media-dedup/tests/test_related_report.py
"""
import csv
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPTS = os.path.join(os.path.dirname(HERE), "skills", "media-dedup", "scripts")
sys.path.insert(0, SCRIPTS)
import scan  # noqa: E402

HAVE_TOOLS = bool(shutil.which("ffmpeg") and shutil.which("ffprobe")
                  and shutil.which("exiftool"))

TILE_WHY = ("looks alike but 64 tile(s) differ (max 58.30, mean 22.10, "
            "tonal bias 9.40) - edited/filtered/HDR version?")
NEAR_WHY = ("looks alike but 3 tile(s) differ (max 10.50, mean 4.20, "
            "tonal bias 3.10) - edited/filtered/HDR version?")


def make_big_rel():
    """600 related pairs: 30 template-like files (435 tile-differ pairs, one
    component) + 5 risky near-miss pairs + lone low-risk pairs."""
    rel = []
    members = [f"/lib/tmpl_{i:02d}.jpg" for i in range(30)]
    for x in range(len(members)):
        for y in range(x + 1, len(members)):
            rel.append({"a": members[x], "b": members[y], "why": TILE_WHY})
    for i in range(5):
        rel.append({"a": f"/lib/keep_a{i}.jpg", "b": f"/lib/keep_b{i}.jpg",
                    "why": NEAR_WHY})
    for i in range(160):
        rel.append({"a": f"/lib/lone_a{i:03d}.jpg", "b": f"/lib/lone_b{i:03d}.jpg",
                    "why": f"similar picture (pHash {7 + (i % 6)})"})
    assert len(rel) == 435 + 5 + 160
    return rel


class ReportSized(unittest.TestCase):
    def test_all_pairs_reachable_ordered_and_collapsed(self):
        tmp = tempfile.mkdtemp(prefix="dedup_relrep_")
        try:
            rel = make_big_rel()
            scan.write_html(tmp, [], [dict(r) for r in rel])
            with open(os.path.join(tmp, "report.html"), encoding="utf-8") as f:
                page = f.read()
            # pair rows use bare <div class=m> (group member cells are quoted);
            # with no groups rendered, half that count is the pairs shown
            got = page.count("<div class=m>") // 2
            self.assertEqual(got, len(rel),
                             f"report.html shows {got} of {len(rel)} related pairs (500 cap?)")
            # the template-like component collapses into one expandable block
            self.assertIn("<details", page, "no collapsed template-series block")
            self.assertIn("30 files, 435 pairs", page)
            # flat pairs paginate instead of capping
            self.assertIn("data-pg=", page, "flat related pairs are not paginated")
            # flat pairs are ordered by risk, closest to "same" first
            flat_risks = [float(m) for m in
                          re.findall(r"<div data-pg=\d+><div class='g rp'>.*?<p>risk (\d+\.\d+)", page)]
            self.assertTrue(flat_risks, "no flat related pairs found")
            self.assertEqual(flat_risks, sorted(flat_risks, reverse=True),
                             "flat related pairs are not ordered by risk (highest first)")
            self.assertGreater(flat_risks[0], 0.5, "riskiest pair should be near-miss like")
            # every pair's files are named somewhere in the page
            for r in rel:
                self.assertIn(r["a"], page)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


@unittest.skipUnless(HAVE_TOOLS, "needs ffmpeg/ffprobe/exiftool")
class TemplateSeriesEndToEnd(unittest.TestCase):
    def test_template_variants_form_series(self):
        tmp = tempfile.mkdtemp(prefix="dedup_series_")
        try:
            lib, out = os.path.join(tmp, "lib"), os.path.join(tmp, "out")
            os.makedirs(lib)
            ff = ["ffmpeg", "-nostdin", "-hide_banner", "-v", "error", "-y"]
            plasma = ("nullsrc=size=1280x960,format=rgb24,geq="
                      "r='128+127*sin(X/88+Y/204+sin(Y/64)*3)':"
                      "g='128+127*sin(X/81-Y/105+sin(X/204)*2)':"
                      "b='128+127*sin((X+Y)/152+sin(X*Y/183600)*4)'")
            base = os.path.join(lib, "base.jpg")
            subprocess.run(ff + ["-f", "lavfi", "-i", plasma,
                                 "-frames:v", "1", "-q:v", "2", base], check=True)
            variants = []
            # brightness ladder: pHash stays close but every tile shifts, the
            # "template series" signature of issue #75 (all 64 tiles differ)
            for v in ("0.06", "0.09", "0.12"):
                p = os.path.join(lib, f"bright{v}.jpg")
                subprocess.run(ff + ["-i", base, "-vf", f"eq=brightness={v}",
                                     "-frames:v", "1", "-q:v", "2", p], check=True)
                variants.append(p)
            # grey boxes at different spots: another homogeneous component
            for i, pos in enumerate(("x=100:y=100", "x=700:y=100", "x=100:y=550",
                                    "x=700:y=550", "x=400:y=300", "x=850:y=350")):
                p = os.path.join(lib, f"edit{i}.jpg")
                subprocess.run(ff + ["-i", base, "-vf",
                                     f"drawbox={pos}:w=448:h=336:color=gray:t=fill",
                                     "-frames:v", "1", "-q:v", "2", p], check=True)
                variants.append(p)
            for p in [base] + variants:
                os.utime(p, (1_600_000_000, 1_600_000_000))
            r = subprocess.run([sys.executable, "-I", SCRIPTS + "/scan.py", lib,
                                "--out", out, "--min-age", "0", "--workers", "2"],
                               capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, "scan.py failed: " + r.stderr[-2000:])
            with open(os.path.join(out, "plan.json"), encoding="utf-8") as f:
                plan = json.load(f)
            names = {os.path.basename(p) for p in [base] + variants}
            rel = [x for x in plan["related"]
                   if os.path.basename(x["a"]) in names and os.path.basename(x["b"]) in names]
            star = [x for x in rel
                    if os.path.basename(x["a"]) == "base.jpg"
                    or os.path.basename(x["b"]) == "base.jpg"]
            self.assertGreaterEqual(len(star), 9,
                                    f"expected all 9 variants related to base, got {len(star)}")
            series = {x.get("series") for x in star}
            self.assertTrue(all(series),
                            f"star pairs missing a series: {series}")
            tile_series = {x.get("series") for x in rel if "tile(s) differ" in x["why"]}
            tile_series.discard(None)
            self.assertTrue(tile_series,
                            "no tile-differ (template-like) series in the plan")
            self.assertTrue(all("risk" in x for x in plan["related"]),
                            "plan.json related pairs have no risk score")
            risks = [x["risk"] for x in plan["related"]]
            self.assertEqual(risks, sorted(risks, reverse=True),
                             "plan.json related pairs are not ordered by risk")
            with open(os.path.join(out, "report.csv"), encoding="utf-8") as f:
                rows = list(csv.reader(f))
            csv_rel = [w for w in rows[1:] if w[1] == "related"]
            self.assertEqual(len(csv_rel), len(plan["related"]),
                             "report.csv does not carry every related pair")
            with open(os.path.join(out, "report.html"), encoding="utf-8") as f:
                page = f.read()
            self.assertIn("<details", page, "series not collapsed in report.html")
            self.assertIn(next(iter(series)), page)
            for v in variants:
                self.assertIn(os.path.basename(v), page)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    unittest.main(verbosity=2)
