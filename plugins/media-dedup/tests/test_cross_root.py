#!/usr/bin/env python3
"""Cross-root duplicate report tests (issue #208).

Part A (no ffmpeg): a synthetic plan.json straight into cross_root_report -
only groups spanning 2+ roots are reported, with the keeper's source and the
reason each loser lost; single-root groups are skipped and counted.

Part B (real ffmpeg fixtures): one byte-identical picture in three roots
(takeout / icloud / whatsapp), scanned with scan.py across all three roots,
then reported: exactly one cross-root group, keeper = the clean-name copy,
reasons preserved.

Run: python3 -I plugins/media-dedup/tests/test_cross_root.py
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
import cross_root_report as xrep  # noqa: E402

HAVE_TOOLS = bool(shutil.which("ffmpeg") and shutil.which("ffprobe")
                  and shutil.which("exiftool"))


def member(path, root, keep=False, keeper=False, reference=False, why="keeper",
           action=None):
    return {"path": path, "root": root, "keep": keep, "keeper": keeper,
            "reference": reference, "reason": why, "why": why,
            "evidence": [], "w": 64, "h": 48, "size": 100,
            "duration": None, "codec": "JPEG", "dto": "", "gps": "",
            "transcoded": False, "make": "", "sidecars": [], "live": [],
            "sidecar_people": False}


def plan_of(roots, groups):
    return {"created": "2026-01-01T00:00:00", "roots": roots, "schema": 2,
            "manifest": {}, "scan_options": {}, "tool_versions": {},
            "reference": [], "groups": groups, "related": [], "skipped": [],
            "files": {}}


THREE_ROOTS = ["/lib/takeout", "/lib/icloud", "/lib/whatsapp"]


def three_way_group():
    return {"tier": "exact", "keeper": "/lib/icloud/pic.jpg",
            "members": [member("/lib/icloud/pic.jpg", "/lib/icloud",
                               keep=True, keeper=True),
                        member("/lib/takeout/pic(1).jpg", "/lib/takeout",
                               why="duplicate-counter suffix in the file name "
                                   "(Takeout/Drive copy)"),
                        member("/lib/whatsapp/pic.jpg", "/lib/whatsapp",
                               why="path sorts later (final tie-break)")],
            "metadata_hints": []}


class CrossRootRows(unittest.TestCase):
    def test_three_sources_one_winner_with_reasons(self):
        plan = plan_of(THREE_ROOTS, [three_way_group()])
        rows, summary = xrep.cross_root_rows(plan, {})
        self.assertEqual(summary["cross_root"], 1)
        self.assertEqual(summary["groups"], 1)
        self.assertEqual(len(rows), 3)
        keepers = [r for r in rows if r["member_action"] == "KEEP"]
        self.assertEqual(len(keepers), 1)
        self.assertEqual(keepers[0]["keeper_source"], "icloud")
        self.assertEqual(keepers[0]["member_source"], "icloud")
        by_path = {r["member_path"]: r for r in rows}
        self.assertEqual(by_path["/lib/takeout/pic(1).jpg"]["member_source"],
                         "takeout")
        self.assertIn("duplicate-counter",
                      by_path["/lib/takeout/pic(1).jpg"]["reason"])
        self.assertEqual(by_path["/lib/whatsapp/pic.jpg"]["member_source"],
                         "whatsapp")
        # every row names the winning source and why the loser lost
        for r in rows:
            self.assertEqual(r["keeper_source"], "icloud")
            self.assertTrue(r["reason"])

    def test_single_root_group_skipped_and_counted(self):
        solo = {"tier": "exact", "keeper": "/lib/icloud/a.jpg",
                "members": [member("/lib/icloud/a.jpg", "/lib/icloud",
                                   keep=True, keeper=True),
                            member("/lib/icloud/a2.jpg", "/lib/icloud",
                                   why="identical bytes sha256 deadbeef")],
                "metadata_hints": []}
        plan = plan_of(THREE_ROOTS, [solo, three_way_group()])
        rows, summary = xrep.cross_root_rows(plan, {})
        self.assertEqual(summary["groups"], 2)
        self.assertEqual(summary["cross_root"], 1)
        self.assertEqual(summary["single_source"], 1)
        self.assertEqual(len(rows), 3)

    def test_explicit_source_labels_override_basenames(self):
        plan = plan_of(THREE_ROOTS, [three_way_group()])
        labels = {"/lib/takeout": "Takeout", "/lib/icloud": "iCloud",
                  "/lib/whatsapp": "WhatsApp"}
        rows, summary = xrep.cross_root_rows(plan, labels)
        keepers = [r for r in rows if r["member_action"] == "KEEP"]
        self.assertEqual(keepers[0]["keeper_source"], "iCloud")
        sources = {r["member_source"] for r in rows}
        self.assertEqual(sources, {"Takeout", "iCloud", "WhatsApp"})
        self.assertEqual(summary["wins"], {"iCloud": 1})

    def test_explicit_source_labels_match_case_variants(self):
        # #257: on a case-insensitive FS (Windows/macOS) `--source iCloud=PATH`
        # may spell PATH with different case than the plan roots; the explicit
        # label must still win over the basename fallback ('icloud').
        # Fake roots avoid real symlinked prefixes (e.g. /lib -> /usr/lib),
        # so realpath stays lexical and the test is hermetic on every OS.
        roots = ["/xdup257/takeout", "/xdup257/icloud", "/xdup257/whatsapp"]
        grp = {"tier": "exact", "keeper": "/xdup257/icloud/pic.jpg",
               "members": [member("/xdup257/icloud/pic.jpg", roots[1],
                                  keep=True, keeper=True),
                           member("/xdup257/takeout/pic(1).jpg", roots[0],
                                  why="duplicate-counter suffix"),
                           member("/xdup257/whatsapp/pic.jpg", roots[2],
                                  why="path sorts later")],
               "metadata_hints": []}
        plan = plan_of(roots, [grp])
        labels = {r.upper(): n for r, n in
                  zip(roots, ["Takeout", "iCloud", "WhatsApp"])}
        rows, summary = xrep.cross_root_rows(plan, labels)
        keepers = [r for r in rows if r["member_action"] == "KEEP"]
        self.assertEqual(keepers[0]["keeper_source"], "iCloud")
        sources = {r["member_source"] for r in rows}
        self.assertEqual(sources, {"Takeout", "iCloud", "WhatsApp"})
        self.assertEqual(summary["wins"], {"iCloud": 1})

    def test_reference_member_reported_as_reference(self):
        grp = {"tier": "same", "keeper": "/lib/icloud/big.jpg",
               "members": [member("/lib/icloud/big.jpg", "/lib/icloud",
                                  keep=True, keeper=True),
                           member("/lib/takeout/small.jpg", "/lib/takeout",
                                  keep=True, reference=True,
                                  why="reference folder - never moved")],
               "metadata_hints": []}
        plan = plan_of(["/lib/takeout", "/lib/icloud"], [grp])
        rows, _ = xrep.cross_root_rows(plan, {})
        by_path = {r["member_path"]: r for r in rows}
        self.assertEqual(by_path["/lib/takeout/small.jpg"]["member_action"],
                         "reference")

    def test_member_without_root_falls_back_to_prefix(self):
        m = member("/lib/takeout/pic(1).jpg", "/lib/takeout",
                   why="duplicate-counter suffix in the file name "
                       "(Takeout/Drive copy)")
        del m["root"]
        grp = {"tier": "exact", "keeper": "/lib/icloud/pic.jpg",
               "members": [member("/lib/icloud/pic.jpg", "/lib/icloud",
                                  keep=True, keeper=True), m],
               "metadata_hints": []}
        plan = plan_of(["/lib/takeout", "/lib/icloud"], [grp])
        rows, _ = xrep.cross_root_rows(plan, {})
        by_path = {r["member_path"]: r for r in rows}
        self.assertEqual(by_path["/lib/takeout/pic(1).jpg"]["member_source"],
                         "takeout")

    def test_same_basename_roots_stay_distinct(self):
        # two roots both called "Photos" must not collapse into one source:
        # the default label grows (parent folders) until it is unique.
        roots = ["/mnt/a/Photos", "/mnt/b/Photos"]
        grp = {"tier": "exact", "keeper": "/mnt/a/Photos/pic.jpg",
               "members": [member("/mnt/a/Photos/pic.jpg", "/mnt/a/Photos",
                                  keep=True, keeper=True),
                           member("/mnt/b/Photos/pic.jpg", "/mnt/b/Photos",
                                  why="identical bytes sha256 deadbeef")],
               "metadata_hints": []}
        rows, summary = xrep.cross_root_rows(plan_of(roots, [grp]), {})
        self.assertEqual(summary["cross_root"], 1)
        by_path = {r["member_path"]: r for r in rows}
        srcs = {by_path["/mnt/a/Photos/pic.jpg"]["member_source"],
                by_path["/mnt/b/Photos/pic.jpg"]["member_source"]}
        self.assertEqual(len(srcs), 2, srcs)
        # stable: based on the root paths, not on walk order
        again, _ = xrep.cross_root_rows(
            plan_of(list(reversed(roots)), [grp]), {})
        self.assertEqual({r["member_source"] for r in again}, srcs)

    def test_no_cross_root_group_writes_header_only(self):
        solo = {"tier": "exact", "keeper": "/lib/icloud/a.jpg",
                "members": [member("/lib/icloud/a.jpg", "/lib/icloud",
                                   keep=True, keeper=True)],
                "metadata_hints": []}
        plan = plan_of(["/lib/icloud"], [solo])
        rows, summary = xrep.cross_root_rows(plan, {})
        self.assertEqual(rows, [])
        self.assertEqual(summary["cross_root"], 0)


class CrossRootCLI(unittest.TestCase):
    def run_cli(self, *args):
        return subprocess.run([sys.executable, "-I",
                               os.path.join(SCRIPTS, "cross_root_report.py")]
                              + list(args), capture_output=True, text=True)

    def write_plan(self, tmp, plan):
        plan_path = os.path.join(tmp, "plan.json")
        with open(plan_path, "w", encoding="utf-8") as f:
            json.dump(plan, f)
        return plan_path

    def test_cli_writes_csv_and_summary(self):
        tmp = tempfile.mkdtemp(prefix="xrep_cli_")
        try:
            plan_path = self.write_plan(tmp, plan_of(THREE_ROOTS,
                                                     [three_way_group()]))
            out = os.path.join(tmp, "cross_root_report.csv")
            r = self.run_cli(plan_path, "--out", out)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertTrue(os.path.isfile(out))
            with open(out, newline="", encoding="utf-8") as f:
                rows = list(csv.DictReader(f))
            self.assertEqual(len(rows), 3)
            self.assertEqual(
                [c for c in rows[0]] ,
                ["group", "tier", "n_sources", "keeper_path", "keeper_source",
                 "member_path", "member_source", "member_action", "reason"])
            self.assertIn("cross-root: 1", r.stdout)
            self.assertIn("icloud", r.stdout)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_cli_refuses_out_inside_a_root(self):
        tmp = tempfile.mkdtemp(prefix="xrep_gate_")
        try:
            root = os.path.join(tmp, "lib")
            os.makedirs(root)
            plan = plan_of([root], [])
            plan_path = self.write_plan(tmp, plan)
            before = os.listdir(root)
            r = self.run_cli(plan_path, "--out",
                             os.path.join(root, "report.csv"))
            self.assertEqual(r.returncode, 2)
            self.assertEqual(os.listdir(root), before)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_cli_gates_bad_input(self):
        tmp = tempfile.mkdtemp(prefix="xrep_bad_")
        try:
            r = self.run_cli(os.path.join(tmp, "missing.json"))
            self.assertEqual(r.returncode, 2)
            bad = os.path.join(tmp, "bad.json")
            with open(bad, "w", encoding="utf-8") as f:
                json.dump({"schema": 1, "groups": []}, f)
            r = self.run_cli(bad)
            self.assertEqual(r.returncode, 2)
            noroot = os.path.join(tmp, "noroot.json")
            with open(noroot, "w", encoding="utf-8") as f:
                json.dump({"schema": 2}, f)
            r = self.run_cli(noroot)
            self.assertEqual(r.returncode, 2)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


@unittest.skipUnless(HAVE_TOOLS, "needs ffmpeg/ffprobe/exiftool")
class CrossRootEndToEnd(unittest.TestCase):
    def test_same_capture_in_three_roots(self):
        tmp = tempfile.mkdtemp(prefix="xrep_e2e_")
        try:
            roots = {}
            for name in ("takeout", "icloud", "whatsapp"):
                d = os.path.join(tmp, name)
                os.makedirs(d)
                roots[name] = d
            ff = ["ffmpeg", "-nostdin", "-hide_banner", "-v", "error", "-y",
                  "-f", "lavfi", "-i", "nullsrc=size=320x240,format=rgb24",
                  "-frames:v", "1", "-q:v", "2"]
            src = os.path.join(tmp, "src.jpg")
            r = subprocess.run(ff + [src], capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stderr)
            shutil.copy(src, os.path.join(roots["takeout"], "pic(1).jpg"))
            shutil.copy(src, os.path.join(roots["icloud"], "pic.jpg"))
            shutil.copy(src, os.path.join(roots["whatsapp"], "pic.jpg"))
            for d in roots.values():
                for f in os.listdir(d):
                    p = os.path.join(d, f)
                    os.utime(p, (1_600_000_000, 1_600_000_000))
            out = os.path.join(tmp, "plan")
            r = subprocess.run(
                [sys.executable, "-I", os.path.join(SCRIPTS, "scan.py"),
                 roots["takeout"], roots["icloud"], roots["whatsapp"],
                 "--out", out, "--min-age", "0", "--no-thumbs", "--cache", "",
                 "--workers", "1"], capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stderr[-2000:])
            with open(os.path.join(out, "plan.json"), encoding="utf-8") as f:
                plan = json.load(f)
            self.assertEqual(len(plan["groups"]), 1)
            csv_path = os.path.join(out, "cross_root_report.csv")
            r = subprocess.run(
                [sys.executable, "-I",
                 os.path.join(SCRIPTS, "cross_root_report.py"),
                 os.path.join(out, "plan.json"), "--out", csv_path],
                capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stderr)
            with open(csv_path, newline="", encoding="utf-8") as f:
                rows = list(csv.DictReader(f))
            self.assertEqual(len(rows), 3)
            keepers = [x for x in rows if x["member_action"] == "KEEP"]
            self.assertEqual(len(keepers), 1)
            # clean names beat the Takeout (N) counter copy; icloud sorts first
            self.assertEqual(keepers[0]["member_source"], "icloud")
            self.assertTrue(keepers[0]["member_path"].endswith("pic.jpg"))
            self.assertEqual({x["member_source"] for x in rows},
                             {"takeout", "icloud", "whatsapp"})
            for x in rows:
                self.assertEqual(x["keeper_source"], "icloud")
                self.assertTrue(x["reason"])
            # read-only: the three sources are byte-identical to before
            for name, d in roots.items():
                for f in os.listdir(d):
                    self.assertEqual(
                        open(os.path.join(d, f), "rb").read(),
                        open(src, "rb").read())
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    unittest.main(verbosity=2)
