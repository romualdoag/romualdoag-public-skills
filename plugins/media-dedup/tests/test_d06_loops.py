#!/usr/bin/env python3
"""Improvement-loop tests (card D06, 10 loops confronted with existing dedup tools).

SYNTHETIC fixtures only (temp dirs, tiny generated files); nothing outside the temp
dir is touched. Run: python3 -I plugins/media-dedup/tests/test_d06_loops.py

Each test pins a behaviour that is MISSING on the code before D06 (verified by running
this file against origin/wip/media-dedup: every test fails or errors there).
"""
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
import unittest.mock as mock

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPTS = os.path.join(os.path.dirname(HERE), "skills", "media-dedup", "scripts")
sys.path.insert(0, SCRIPTS)
import scan  # noqa: E402
import undo as undo_mod  # noqa: E402

FF = ["ffmpeg", "-nostdin", "-v", "error", "-y"]
HAVE_TOOLS = bool(shutil.which("ffmpeg") and shutil.which("exiftool"))


def ff(*args):
    subprocess.run(FF + list(args), check=True)


class Tmp(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="dedup_d06_")
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)

    def p(self, *parts):
        return os.path.join(self.tmp, *parts)

    def real(self, name, size=100):
        path = self.p(name)
        with open(path, "wb") as fh:
            fh.write(os.urandom(size))
        return path


class WalkHardening(Tmp):
    """D06-01/02/03/04/05: walk() classifies instead of following, hanging or hiding."""

    def test_file_symlink_is_skipped_not_followed(self):
        target = self.real("target.jpg")
        link = self.p("link.jpg")
        os.symlink(target, link)
        files, skipped = scan.walk([self.tmp], 0)
        self.assertEqual([f[1] for f in files], [target])
        by_path = dict(skipped)
        self.assertIn(link, by_path)
        self.assertIn("symlink", by_path[link].lower())

    def test_symlinked_folder_is_not_descended_into(self):
        content = self.p("content-outside-scan")
        os.makedirs(content)
        with open(os.path.join(content, "inside.jpg"), "wb") as fh:
            fh.write(b"x" * 100)
        scan_root = self.p("scan")
        os.makedirs(scan_root)
        os.symlink(content, os.path.join(scan_root, "linkdir"))
        files, skipped = scan.walk([scan_root], 0)
        self.assertEqual(files, [])
        self.assertTrue(any("symlink" in r for _, r in skipped))

    def test_dangling_symlink_is_reported_not_silent(self):
        link = self.p("dangling.jpg")
        os.symlink(self.p("no-such-target.jpg"), link)
        files, skipped = scan.walk([self.tmp], 0)
        self.assertEqual(files, [])
        self.assertEqual(len(skipped), 1)

    @unittest.skipUnless(hasattr(os, "mkfifo"), "needs fifo support")
    def test_fifo_is_skipped_without_blocking(self):
        os.mkfifo(self.p("pipe.jpg"))
        keep = self.real("keep.jpg")
        files, skipped = scan.walk([self.tmp], 0)
        self.assertEqual([f[1] for f in files], [keep])
        self.assertTrue(any("regular file" in r for _, r in skipped))

    def test_empty_file_is_listed_as_skipped(self):
        empty = self.p("empty.jpg")
        open(empty, "wb").close()
        keep = self.real("keep.jpg")
        files, skipped = scan.walk([self.tmp], 0)
        self.assertEqual([f[1] for f in files], [keep])
        self.assertIn("empty", dict(skipped)[empty].lower())

    def test_min_size_filters_small_files(self):
        small = self.real("small.jpg", size=10)
        big = self.real("big.jpg", size=5000)
        files, skipped = scan.walk([self.tmp], 0, min_size=1000)
        self.assertEqual([f[1] for f in files], [big])
        self.assertIn("--min-size", dict(skipped)[small])

    def test_quarantine_dir_is_excluded(self):
        q = self.p("quarantine")
        os.makedirs(q)
        with open(os.path.join(q, "old.jpg"), "wb") as fh:
            fh.write(b"y" * 200)
        keep = self.real("keep.jpg")
        files, skipped = scan.walk([self.tmp], 0, exclude=[q])
        self.assertEqual([f[1] for f in files], [keep])
        self.assertTrue(any("quarantine" in r for _, r in skipped))

    def test_unreadable_file_is_recorded(self):
        keep = self.real("keep.jpg")
        gone = self.real("gone.jpg")
        real_stat = os.stat

        def fake_stat(path, *a, **k):
            if path == gone:
                raise FileNotFoundError(path)
            return real_stat(path, *a, **k)

        with mock.patch.object(scan.os, "stat", side_effect=fake_stat):
            files, skipped = scan.walk([self.tmp], 0)
        self.assertEqual([f[1] for f in files], [keep])
        self.assertTrue(any("unreadable" in r or "vanished" in r for _, r in skipped))

    def test_old_walk_call_style_still_works(self):
        keep = self.real("keep.jpg")
        files, _ = scan.walk([self.tmp], 0)
        self.assertEqual([f[1] for f in files], [keep])


class ScanArgs(Tmp):
    """D06-04/05/06: new flags are parsed; missing folders are refused."""

    def test_min_size_and_quarantine_parsed(self):
        a = scan.parse_args(["/r", "--out", "/o", "--min-size", "1024",
                             "--quarantine", "/q"])
        self.assertEqual(a["min_size"], 1024)
        self.assertEqual(a["quarantine"], "/q")

    def test_negative_min_size_becomes_zero(self):
        a = scan.parse_args(["/r", "--out", "/o", "--min-size", "-5"])
        self.assertEqual(a["min_size"], 0)

    def test_missing_root_is_refused(self):
        r = subprocess.run([sys.executable, "-I",
                            os.path.join(SCRIPTS, "scan.py"),
                            os.path.join(self.tmp, "no-such-root"),
                            "--out", self.p("out")],
                           capture_output=True, text=True)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("not a directory", r.stderr)
        self.assertFalse(os.path.exists(self.p("out")))

    def test_missing_reference_is_refused(self):
        root = self.p("lib")
        os.makedirs(root)
        r = subprocess.run([sys.executable, "-I",
                            os.path.join(SCRIPTS, "scan.py"), root,
                            "--out", self.p("out"),
                            "--reference", os.path.join(self.tmp, "no-such-ref")],
                           capture_output=True, text=True)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("--reference", r.stderr)


@unittest.skipUnless(HAVE_TOOLS, "needs ffmpeg + exiftool")
class PlanMetadata(Tmp):
    """D06-08: plan.json records the scan options and tool versions (fclones speaks
    machine-readable JSON reports; an audit re-run must know what produced a plan)."""

    def test_plan_has_scan_options_and_tool_versions(self):
        root = self.p("lib")
        os.makedirs(root)
        ff("-f", "lavfi", "-i", "testsrc2=size=64x64", "-frames:v", "1", root + "/a.png")
        shutil.copy2(root + "/a.png", root + "/b.png")
        out = self.p("out")
        r = subprocess.run([sys.executable, "-I", os.path.join(SCRIPTS, "scan.py"),
                            root, "--out", out, "--exact-only", "--no-thumbs",
                            "--min-age", "0", "--min-size", "10"],
                           capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr[-2000:])
        with open(os.path.join(out, "plan.json"), encoding="utf-8") as fh:
            plan = json.load(fh)
        self.assertEqual(plan["scan_options"]["exact_only"], True)
        self.assertEqual(plan["scan_options"]["min_age_min"], 0)
        self.assertEqual(plan["scan_options"]["min_size_bytes"], 10)
        self.assertEqual(plan["scan_options"]["quarantine"], None)
        self.assertIn("ffmpeg", plan["tool_versions"])
        self.assertTrue(plan["tool_versions"]["ffmpeg"].startswith("ffmpeg version"))
        self.assertTrue(plan["tool_versions"]["exiftool"][0].isdigit())
        self.assertEqual(len(plan["groups"]), 1)  # the exact pair still groups


class UndoDryRun(Tmp):
    """D06-07: undo --dry-run must not create or modify anything (fclones --dry-run
    tells what WOULD change and changes nothing)."""

    def test_dry_run_creates_no_journal(self):
        journal = self.p("j", "journal.jsonl")
        os.makedirs(self.p("j"))
        rc = undo_mod.main([journal, "--dry-run"])
        self.assertEqual(rc, 0)
        self.assertFalse(os.path.exists(journal))

    def test_dry_run_writes_no_mapping_and_keeps_journal(self):
        rec = {"action": "apply", "unit": "g0:x", "role": "media", "keeper": "/k/a.jpg",
               "src": self.p("src.jpg"), "dst": self.p("q", "src.jpg"),
               "sha256": "0" * 64, "size": 3, "quarantine_root": self.p("q"),
               "time": "2026-01-01T00:00:00"}
        journal = self.p("journal.jsonl")
        with open(journal, "w", encoding="utf-8") as fh:
            fh.write(json.dumps(rec) + "\n")
        with open(journal, "rb") as fh:
            before = fh.read()
        rc = undo_mod.main([journal, "--dry-run"])
        self.assertEqual(rc, 1)  # dst is missing: reported, not restored
        with open(journal, "rb") as fh:
            self.assertEqual(fh.read(), before)
        self.assertFalse(os.path.exists(self.p("mapping.csv")))


class ReportNotice(Tmp):
    """D06-09: report.html says when the related list is truncated (side-by-side
    review must show what is hidden, PhotoSweeper-style)."""

    def _write(self, n_rel):
        out = self.p("out")
        os.makedirs(os.path.join(out, "thumbs"))
        member = {"path": self.p("a.jpg"), "keep": True, "w": 10, "h": 10,
                  "size": 100, "duration": 0.0, "codec": "", "dto": "",
                  "gps": False, "why": "keeper"}
        groups = [{"tier": "exact", "keeper": member["path"], "members": [member],
                   "metadata_hints": []}]
        rel = [{"a": self.p(f"r{i}a.jpg"), "b": self.p(f"r{i}b.jpg"),
                "why": "similar"} for i in range(n_rel)]
        for path in [member["path"]] + [x for r in rel for x in (r["a"], r["b"])]:
            name = hashlib.sha1(path.encode()).hexdigest()[:16] + ".jpg"
            open(os.path.join(out, "thumbs", name), "wb").close()
        scan.write_html(out, groups, rel)
        with open(os.path.join(out, "report.html"), encoding="utf-8") as fh:
            return fh.read()

    def test_truncation_is_announced(self):
        html = self._write(501)
        self.assertIn("first 500 of 501", html)
        self.assertIn("report.csv", html)

    def test_short_list_has_no_notice(self):
        html = self._write(3)
        self.assertNotIn("first 500", html)


class SidecarHints(unittest.TestCase):
    """D06-10: the plan warns when the keeper lacks a sidecar a loser has (ratings and
    labels live in XMP; the review must see that before the quarantine is deleted)."""

    def test_loser_sidecar_is_hinted(self):
        keeper = {"path": "/k/a.jpg", "keeper": True, "sidecars": []}
        loser = {"path": "/k/b.jpg", "keeper": False, "sidecars": ["/k/b.jpg.xmp"]}
        hints = scan.sidecar_hints(keeper, [keeper, loser])
        self.assertEqual(len(hints), 1)
        self.assertIn("/k/b.jpg.xmp", hints[0])
        self.assertIn("/k/b.jpg", hints[0])

    def test_no_hint_when_keeper_has_sidecars(self):
        keeper = {"path": "/k/a.jpg", "keeper": True, "sidecars": ["/k/a.jpg.xmp"]}
        loser = {"path": "/k/b.jpg", "keeper": False, "sidecars": ["/k/b.jpg.xmp"]}
        self.assertEqual(scan.sidecar_hints(keeper, [keeper, loser]), [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
