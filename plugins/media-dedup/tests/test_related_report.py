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
            scan.write_html(tmp, [], rel)
            self.assertTrue(all(set(r) == {"a", "b", "why"} for r in rel),
                            "write_html mutated its input pairs")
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

    def test_flat_pagination_page_sizes(self):
        tmp = tempfile.mkdtemp(prefix="dedup_relpg_")
        try:
            scan.write_html(tmp, [], make_big_rel())
            with open(os.path.join(tmp, "report.html"), encoding="utf-8") as f:
                page = f.read()
            self.assertEqual(page.count("<div data-pg=0>"), 100,
                             "first flat page must hold 100 pairs")
            self.assertEqual(page.count("<div data-pg=1>"), 65,
                             "second flat page must hold the remaining 65 pairs")
            self.assertNotIn("<div data-pg=2>", page)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


class RelatedRiskBranches(unittest.TestCase):
    def test_tile_branch_capped_at_point_six(self):
        just_over = ("looks alike but 1 tile(s) differ (max 10.10, mean 4.10, "
                     "tonal bias 3.10) - edited/filtered/HDR version?")
        self.assertLessEqual(scan.related_risk(just_over), 0.6)
        far = ("looks alike but 64 tile(s) differ (max 58.30, mean 22.10, "
               "tonal bias 9.40) - edited/filtered/HDR version?")
        self.assertLess(scan.related_risk(far), scan.related_risk(just_over))

    def test_phash_branch_never_outranks_tile(self):
        closest = ("looks alike but 1 tile(s) differ (max 10.00, mean 4.00, "
                   "tonal bias 3.00) - edited/filtered/HDR version?")
        self.assertEqual(scan.related_risk(closest), 0.6)
        for d in range(0, 13):
            self.assertLessEqual(scan.related_risk(f"similar picture (pHash {d})"),
                                 scan.related_risk(closest),
                                 f"pHash {d} outranks the closest tile near-miss")

    def test_framing_aspect_factor(self):
        self.assertAlmostEqual(
            scan.related_risk("similar picture, different framing/aspect (pHash 10)"),
            round((1.0 - 10 / 16.0) * 0.6, 4))

    def test_named_branches(self):
        self.assertEqual(scan.related_risk(
            "separate shots (capture times a vs b) - burst or retake"), 0.05)
        self.assertEqual(scan.related_risk("same scenes, different length (trimmed?)"), 0.5)
        self.assertEqual(scan.related_risk(
            "video looks alike but audio: only one copy has sound"), 0.6)
        self.assertEqual(scan.related_risk(
            "video looks alike but frames differ (pHash)"), 0.35)
        self.assertEqual(scan.related_risk("video looks alike (trimmed?)"), 0.4)
        self.assertEqual(scan.related_risk(
            "looks alike at 640px (tiles max 8.20) but local detail differs - review"), 0.3)


class AssignSeriesUnits(unittest.TestCase):
    def test_small_component_stays_flat(self):
        rel = [{"a": "/lib/a.jpg", "b": p, "why": NEAR_WHY} for p in ("/lib/b.jpg", "/lib/c.jpg")]
        rel.append({"a": "/lib/b.jpg", "b": "/lib/c.jpg", "why": NEAR_WHY})
        self.assertEqual(scan.assign_series(rel), {})

    def test_threshold_boundary(self):
        files = [f"/lib/t{i}.jpg" for i in range(4)]
        rel = [{"a": files[x], "b": files[y], "why": NEAR_WHY}
               for x in range(4) for y in range(x + 1, 4)]
        got = scan.assign_series(rel)
        self.assertEqual(len(got), 6)
        self.assertEqual(set(got.values()), {"S1"})

    def test_category_isolation(self):
        burst = ("separate shots (capture times 2020:01:01 10:00:00.000 vs "
                 "2020:01:01 10:00:01.000) - burst or retake")
        rel = ([{"a": f"/lib/b{i}.jpg", "b": "/lib/d.jpg", "why": burst} for i in range(3)]
               + [{"a": "/lib/d.jpg", "b": f"/lib/e{i}.jpg", "why": NEAR_WHY} for i in range(3)])
        got = scan.assign_series(rel)
        burst_ids = {got[("/lib/b%i.jpg" % i, "/lib/d.jpg")] for i in range(3)}
        edit_ids = {got[("/lib/d.jpg", "/lib/e%i.jpg" % i)] for i in range(3)}
        self.assertEqual(len(burst_ids), 1, "burst star must share one series")
        self.assertEqual(len(edit_ids), 1, "edit star must share one series")
        self.assertNotEqual(next(iter(burst_ids)), next(iter(edit_ids)),
                            "a shared file must not merge burst and edit components")

    def test_empty(self):
        self.assertEqual(scan.assign_series([]), {})


class SeriesDisplayOrder(unittest.TestCase):
    def test_eleven_series_sort_numerically(self):
        rel = []
        for i in range(11):
            files = [f"/lib/s{i:02d}_{j}.jpg" for j in range(4)]
            for x in range(4):
                for y in range(x + 1, 4):
                    rel.append({"a": files[x], "b": files[y], "why": NEAR_WHY})
        tmp = tempfile.mkdtemp(prefix="dedup_relorder_")
        try:
            scan.write_html(tmp, [], rel)
            with open(os.path.join(tmp, "report.html"), encoding="utf-8") as f:
                page = f.read()
            order = re.findall(r"<summary>(S\d+):", page)
            self.assertEqual(order, [f"S{i}" for i in range(1, 12)],
                             f"series display order is not numeric: {order}")
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


class ReportHTMLDetails(unittest.TestCase):
    def test_related_images_lazy(self):
        tmp = tempfile.mkdtemp(prefix="dedup_rellazy_")
        try:
            srcs = []
            for n in range(2):
                p = os.path.join(tmp, f"f{n}.jpg")
                open(p, "wb").close()
                srcs.append(p)
            real_thumb = scan.sl.write_thumbnail
            scan.sl.write_thumbnail = lambda path, dest, **kw: open(dest, "wb").close()
            try:
                scan.write_html(tmp, [], [{"a": srcs[0], "b": srcs[1], "why": NEAR_WHY}])
            finally:
                scan.sl.write_thumbnail = real_thumb
            with open(os.path.join(tmp, "report.html"), encoding="utf-8") as f:
                page = f.read()
            imgs = re.findall(r"<img [^>]*>", page)
            self.assertEqual(len(imgs), 2, f"expected 2 related images, got {imgs}")
            for img in imgs:
                self.assertIn("loading='lazy'", img, f"related image is eager: {img}")
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_series_pairs_paginate(self):
        # a large template-like component must paginate inside its <details>
        # block instead of rendering one giant list of pairs.
        members = [f"/lib/ser_{i:02d}.jpg" for i in range(6)]
        rel = [{"a": members[x], "b": members[y], "why": NEAR_WHY}
               for x in range(len(members)) for y in range(x + 1, len(members))]
        self.assertEqual(len(rel), 15)
        tmp = tempfile.mkdtemp(prefix="dedup_relseries_")
        pg = scan.RELATED_PAGE_SIZE
        scan.RELATED_PAGE_SIZE = 4
        try:
            scan.write_html(tmp, [], rel)
            with open(os.path.join(tmp, "report.html"), encoding="utf-8") as f:
                page = f.read()
        finally:
            scan.RELATED_PAGE_SIZE = pg
            shutil.rmtree(tmp, ignore_errors=True)
        self.assertIn("<details", page)
        self.assertEqual(page.count("data-spg="), 15)
        self.assertIn("showS(", page)
        for r in rel:
            self.assertIn(r["a"], page)

    def test_parallel_thumbnail_generation_is_identical(self):
        # #352: report thumbnails decode in parallel on write_html(workers=N), with
        # the same HTML and byte-identical files as the serial path.
        import threading
        import time
        tmp = tempfile.mkdtemp(prefix="dedup_thumbpar_")
        try:
            paths = []
            for i in range(4):
                p = os.path.join(tmp, f"p{i}.jpg")
                with open(p, "wb") as fh:
                    fh.write(b"src-%d" % i)
                paths.append(p)
            groups = [{"tier": "same", "metadata_hints": [], "members": [
                {"path": p, "keep": i == 0, "w": 4, "h": 3, "size": 10, "codec": "jpeg",
                 "dto": "", "gps": False, "why": "same"}
                for i, p in enumerate(paths[:3])]}]
            rel = [{"a": paths[2], "b": paths[3], "why": NEAR_WHY}]
            real = scan.sl.write_thumbnail
            lock = threading.Lock()
            active = [0, 0]

            def fake(path, target, t=None):
                with lock:
                    active[0] += 1
                    active[1] = max(active[1], active[0])
                time.sleep(0.08)
                with open(target, "wb") as fh:
                    fh.write(b"thumb:" + os.path.basename(path).encode())
                with lock:
                    active[0] -= 1

            scan.sl.write_thumbnail = fake
            os.makedirs(os.path.join(tmp, "s"))
            os.makedirs(os.path.join(tmp, "p"))
            try:
                scan.write_html(os.path.join(tmp, "s"), groups, rel, workers=1)
                scan.write_html(os.path.join(tmp, "p"), groups, rel, workers=3)
            finally:
                scan.sl.write_thumbnail = real
            self.assertGreaterEqual(active[1], 2, "workers=3 did not overlap thumb jobs")
            with open(os.path.join(tmp, "s", "report.html"), "rb") as fh:
                hs = fh.read()
            with open(os.path.join(tmp, "p", "report.html"), "rb") as fh:
                hp = fh.read()
            self.assertEqual(hs, hp)
            ts = sorted(os.listdir(os.path.join(tmp, "s", "thumbs")))
            tp = sorted(os.listdir(os.path.join(tmp, "p", "thumbs")))
            self.assertEqual(ts, tp)
            for name in ts:
                with open(os.path.join(tmp, "s", "thumbs", name), "rb") as fh:
                    a = fh.read()
                with open(os.path.join(tmp, "p", "thumbs", name), "rb") as fh:
                    b = fh.read()
                self.assertEqual(a, b)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_empty_rel_renders_no_pager(self):
        tmp = tempfile.mkdtemp(prefix="dedup_relempty_")
        try:
            scan.write_html(tmp, [], [])
            with open(os.path.join(tmp, "report.html"), encoding="utf-8") as f:
                page = f.read()
            self.assertNotIn("data-pg=", page)
            self.assertNotIn("<details", page)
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
            r = subprocess.run([sys.executable, "-I", os.path.join(SCRIPTS, "scan.py"), lib,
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
            with open(os.path.join(out, "summary.txt"), encoding="utf-8") as f:
                summary = f.read()
            self.assertIn(f"highest {max(risks):.3f}", summary)
            self.assertIn(f"lowest {min(risks):.3f}", summary)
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
