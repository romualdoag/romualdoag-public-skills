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


def _can_symlink():
    """Whether this machine lets us create symlinks (Windows needs dev mode or elevation)."""
    try:
        with tempfile.TemporaryDirectory(prefix="symlink-probe-") as d:
            src = os.path.join(d, "s")
            with open(src, "w") as fh:
                fh.write("x")
            os.symlink(src, os.path.join(d, "l"))
        return True
    except OSError:
        return False


HAVE_SYMLINK = _can_symlink()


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

    @unittest.skipUnless(HAVE_SYMLINK, "needs symlink privilege")
    def test_file_symlink_is_skipped_not_followed(self):
        target = self.real("target.jpg")
        link = self.p("link.jpg")
        os.symlink(target, link)
        files, skipped = scan.walk([self.tmp], 0)
        self.assertEqual([f[1] for f in files], [target])
        by_path = dict(skipped)
        self.assertIn(link, by_path)
        self.assertIn("symlink", by_path[link].lower())

    @unittest.skipUnless(HAVE_SYMLINK, "needs symlink privilege")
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

    @unittest.skipUnless(HAVE_SYMLINK, "needs symlink privilege")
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

    def test_quarantine_excluded_with_relative_root(self):
        # Advisor F1: walk() compared an abspath'd exclude list against raw
        # os.walk paths, so a relative root re-scanned the quarantine as media.
        os.makedirs(os.path.join(self.tmp, "lib", "_q"))
        with open(os.path.join(self.tmp, "lib", "keep.jpg"), "wb") as fh:
            fh.write(b"x" * 100)
        with open(os.path.join(self.tmp, "lib", "_q", "old.jpg"), "wb") as fh:
            fh.write(b"y" * 200)
        cwd = os.getcwd()
        os.chdir(os.path.join(self.tmp, "lib"))
        try:
            files, _ = scan.walk(["."], 0, exclude=[os.path.join(".", "_q")])
        finally:
            os.chdir(cwd)
        self.assertEqual([f[1] for f in files], [os.path.join(".", "keep.jpg")])

    def test_quarantine_subtree_is_pruned_not_listed(self):
        # Advisor F1: dirs[:] never pruned the excluded tree, so every file under
        # --quarantine got its own skipped entry. Now the directory is recorded once.
        q = self.p("lib", "_q")
        os.makedirs(os.path.join(q, "nested"))
        for name in ("old.jpg", os.path.join("nested", "older.jpg")):
            with open(os.path.join(q, name), "wb") as fh:
                fh.write(b"y" * 200)
        keep = self.real(os.path.join("lib", "keep.jpg"))
        files, skipped = scan.walk([self.p("lib")], 0, exclude=[q])
        self.assertEqual([f[1] for f in files], [keep])
        q_entries = [(p, r) for p, r in skipped if "_q" in p]
        self.assertEqual(len(q_entries), 1)
        self.assertEqual(q_entries[0][0], q)

    @unittest.skipUnless(HAVE_SYMLINK, "needs symlink privilege")
    def test_symlinked_root_is_not_followed(self):
        # Advisor F4: os.walk follows root itself even when it is a symlink.
        outside = self.p("outside")
        os.makedirs(outside)
        with open(os.path.join(outside, "pic.jpg"), "wb") as fh:
            fh.write(b"z" * 100)
        linkroot = self.p("linkroot")
        os.symlink(outside, linkroot)
        files, skipped = scan.walk([linkroot], 0)
        self.assertEqual(files, [])
        self.assertTrue(any("symlink" in r for _, r in skipped))

    @unittest.skipUnless(HAVE_SYMLINK, "needs symlink privilege")
    def test_symlinked_hidden_dir_is_silently_ignored(self):
        # Advisor F7: a symlinked .git was recorded in skipped while a plain .git
        # is silently ignored. Hidden/skip dirs are filtered before symlink noting.
        outside = self.p("outside")
        os.makedirs(outside)
        os.symlink(outside, os.path.join(self.tmp, ".git"))
        files, skipped = scan.walk([self.tmp], 0)
        self.assertFalse(any(".git" in p for p, _ in skipped))

    def test_unreadable_file_is_recorded(self):
        keep = self.real("keep.jpg")
        gone = self.real("gone.jpg")
        real_lstat = os.lstat

        def fake_lstat(path, *a, **k):
            if path == gone:
                raise FileNotFoundError(path)
            return real_lstat(path, *a, **k)

        with mock.patch.object(scan.os, "lstat", side_effect=fake_lstat):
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
        self.assertEqual(a["quarantine"], os.path.abspath("/q"))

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
        self.assertFalse(os.path.exists(self.p("out")))

    def test_reference_file_is_refused_and_out_untouched(self):
        # Advisor F6: a file passed as --reference must be refused like a missing
        # dir (isdir is False for both), before --out is created.
        root = self.p("lib")
        os.makedirs(root)
        not_a_dir = self.real("file.jpg")
        r = subprocess.run([sys.executable, "-I",
                            os.path.join(SCRIPTS, "scan.py"), root,
                            "--out", self.p("out"),
                            "--reference", not_a_dir],
                           capture_output=True, text=True)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("--reference", r.stderr)
        self.assertFalse(os.path.exists(self.p("out")))

    @unittest.skipUnless(HAVE_SYMLINK, "needs symlink privilege")
    def test_symlinked_root_is_refused(self):
        # Advisor F4: a symlinked scan root must be refused, never descended into.
        outside = self.p("outside")
        os.makedirs(outside)
        with open(os.path.join(outside, "pic.jpg"), "wb") as fh:
            fh.write(b"z" * 100)
        linkroot = self.p("linkroot")
        os.symlink(outside, linkroot)
        r = subprocess.run([sys.executable, "-I",
                            os.path.join(SCRIPTS, "scan.py"), linkroot,
                            "--out", self.p("out")],
                           capture_output=True, text=True)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("symlink", (r.stdout + r.stderr).lower())

    def test_help_exits_zero_with_usage(self):
        # DOC-AUDIT #184 ALTA: scan documents 10 flags but -h/--help died as
        # "unknown option". Both must print the module usage and exit 0.
        for flag in ("-h", "--help"):
            r = subprocess.run([sys.executable, "-I",
                                os.path.join(SCRIPTS, "scan.py"), flag],
                               capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, f"{flag}: {r.stderr[-1000:]}")
            self.assertIn("Usage:", r.stdout)
            self.assertFalse(os.path.exists(self.p("out")))


@unittest.skipUnless(HAVE_TOOLS, "needs ffmpeg + exiftool")
class PlanMetadata(Tmp):
    """D06-08: plan.json records the scan options and tool versions (fclones speaks
    machine-readable JSON reports; an audit re-run must know what produced a plan)."""

    def test_plan_has_scan_options_and_tool_versions(self):
        root = self.p("lib")
        os.makedirs(root)
        ff("-f", "lavfi", "-i", "testsrc2=size=64x64", "-frames:v", "1", os.path.join(root, "a.png"))
        shutil.copy2(os.path.join(root, "a.png"), os.path.join(root, "b.png"))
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

    def test_quarantine_excluded_end_to_end(self):
        # Advisor F6: --quarantine passed to scan.py keeps a previous quarantine
        # copy out of groups/files; the dir is recorded once in skipped.
        root = self.p("lib")
        os.makedirs(root)
        ff("-f", "lavfi", "-i", "testsrc2=size=64x64", "-frames:v", "1", os.path.join(root, "a.png"))
        shutil.copy2(os.path.join(root, "a.png"), os.path.join(root, "b.png"))
        q = os.path.join(root, "prev_q")
        os.makedirs(q)
        shutil.copy2(os.path.join(root, "a.png"), os.path.join(q, "c.png"))
        out = self.p("out")
        r = subprocess.run([sys.executable, "-I", os.path.join(SCRIPTS, "scan.py"),
                            root, "--out", out, "--exact-only", "--no-thumbs",
                            "--min-age", "0", "--quarantine", q],
                           capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr[-2000:])
        with open(os.path.join(out, "plan.json"), encoding="utf-8") as fh:
            plan = json.load(fh)
        self.assertEqual(len(plan["groups"]), 1)
        self.assertFalse(any(p.startswith(q) for p in plan["files"]))
        q_skips = [s for s in plan["skipped"] if s["path"] == q]
        self.assertEqual(len(q_skips), 1)
        self.assertIn("quarantine", q_skips[0]["reason"])


class ToolVersions(unittest.TestCase):
    """Advisor F3/F6: tool_versions() must never crash the scan, and every
    fallback branch ("missing"/"unknown") is pinned (no tools needed: mocked)."""

    def _run(self, behaviour):
        with mock.patch.object(scan.subprocess, "run", side_effect=behaviour):
            return scan.tool_versions()

    def test_missing_binary_is_missing(self):
        out = self._run(OSError(2, "no such file"))
        self.assertEqual(out, {"ffmpeg": "missing", "ffprobe": "missing", "exiftool": "missing"})

    def test_nonzero_exit_is_unknown(self):
        def rc1(*a, **k):
            return subprocess.CompletedProcess(a[0], 1, stdout="", stderr="x")
        out = self._run(rc1)
        self.assertTrue(all(v == "unknown" for v in out.values()))

    def test_non_utf8_output_is_unknown_not_a_crash(self):
        def mojibake(*a, **k):
            # what a UTF-8 decode with errors="replace" yields for non-UTF-8
            # bytes (and what a locale decode yields on native Windows): usable
            # text is gone, so the version reads as unknown, never a crash.
            return subprocess.CompletedProcess(
                a[0], 0, stdout="ffmpeg version \ufffd.\ufffd.\ufffd\n", stderr="")
        out = self._run(mojibake)
        self.assertTrue(all(v == "unknown" for v in out.values()))

    def test_timeout_is_unknown_not_a_crash(self):
        def slow(*a, **k):
            raise subprocess.TimeoutExpired(a[0], 60)
        out = self._run(slow)
        self.assertTrue(all(v == "unknown" for v in out.values()))

    def test_ffmpeg_config_line_is_recorded(self):
        def ver(*a, **k):
            exe = a[0][0]
            if exe == "ffmpeg":
                stdout = ("ffmpeg version 7.1\nbuilt with gcc\n"
                          "configuration: --enable-libheif --enable-nvdec\nlibavutil 59.\n")
            elif exe == "ffprobe":
                stdout = "ffprobe version 7.1\n"
            else:
                stdout = "13.25\n"
            return subprocess.CompletedProcess(a[0], 0, stdout=stdout, stderr="")
        out = self._run(ver)
        self.assertTrue(out["ffmpeg"].startswith("ffmpeg version"))
        self.assertIn("--enable-libheif", out["ffmpeg"])
        self.assertTrue(out["ffprobe"].startswith("ffprobe version"))
        self.assertEqual(out["exiftool"], "13.25")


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

    def test_dry_run_on_restorable_file_changes_nothing(self):
        # Advisor F5: the happy path (dst present and intact) previously had no
        # coverage: nothing may move, the journal must stay byte-identical.
        content = b"restorable-bytes"
        digest = hashlib.sha256(content).hexdigest()
        qroot = self.p("q")
        os.makedirs(qroot)
        dst = os.path.join(qroot, "src.jpg")
        with open(dst, "wb") as fh:
            fh.write(content)
        rec = {"action": "apply", "unit": "g0:x", "role": "media", "keeper": "/k/a.jpg",
               "src": self.p("src.jpg"), "dst": dst,
               "sha256": digest, "size": len(content), "quarantine_root": qroot,
               "time": "2026-01-01T00:00:00"}
        journal = self.p("journal.jsonl")
        with open(journal, "w", encoding="utf-8") as fh:
            fh.write(json.dumps(rec) + "\n")
        with open(journal, "rb") as fh:
            before = fh.read()
        rc = undo_mod.main([journal, "--dry-run"])
        self.assertEqual(rc, 0)
        self.assertTrue(os.path.exists(dst))  # not moved
        self.assertFalse(os.path.lexists(self.p("src.jpg")))  # not restored
        with open(journal, "rb") as fh:
            self.assertEqual(fh.read(), before)
        self.assertFalse(os.path.exists(self.p("mapping.csv")))


class UndoArgv(Tmp):
    """DOC-AUDIT #184 MEDIA: undo validated nothing - a typo'd flag ran as a
    normal undo and --help exited 2. Unknown options (and extra positionals)
    are refused with exit 2; -h/--help prints the usage and exits 0."""

    def test_help_exits_zero_with_usage(self):
        for flag in ("-h", "--help"):
            r = subprocess.run([sys.executable, "-I",
                                os.path.join(SCRIPTS, "undo.py"), flag],
                               capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, f"{flag}: {r.stderr[-1000:]}")
            self.assertIn("Usage:", r.stdout)

    def test_unknown_option_is_refused(self):
        journal = self.p("journal.jsonl")
        with open(journal, "w", encoding="utf-8") as fh:
            fh.write("")
        for argv in ([journal, "--typo"], ["--dry-run", "--typo"],
                      [journal, journal]):
            rc = undo_mod.main(list(argv))
            self.assertEqual(rc, 2, f"{argv} must be refused with exit 2")
        with open(journal, "rb") as fh:
            self.assertEqual(fh.read(), b"")  # refused: journal untouched

    def test_help_via_main_exits_zero(self):
        self.assertEqual(undo_mod.main(["--help"]), 0)
        self.assertEqual(undo_mod.main(["-h"]), 0)


class ReportNotice(Tmp):
    """D06-09/D18: report.html never hides related pairs (side-by-side review
    must show nothing hidden, PhotoSweeper-style). D06-09 announced the old
    500-pair truncation; D18 removed the cap (risk order, series collapse,
    pagination), so every pair stays reachable and there is no notice."""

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

    def test_nothing_is_truncated(self):
        # D18: the 500 cap is gone - all 501 pairs are reachable, paginated.
        html = self._write(501)
        self.assertNotIn("first 500", html)
        self.assertEqual(html.count("<div class=m>") // 2, 501)
        self.assertIn("data-pg=", html)

    def test_exactly_500_has_no_notice(self):
        # Advisor F6: the old truncation boundary stays silent.
        html = self._write(500)
        self.assertNotIn("first 500", html)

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

    def test_keeper_non_xmp_sidecar_does_not_suppress_loser_xmp(self):
        # Advisor F2: the old `if not keeper.get("sidecars")` gate dropped every
        # warning as soon as the keeper held ANY sidecar (e.g. its own .aae).
        keeper = {"path": "/k/a.jpg", "keeper": True, "sidecars": ["/k/a.aae"]}
        loser = {"path": "/k/b.jpg", "keeper": False, "sidecars": ["/k/b.xmp"]}
        hints = scan.sidecar_hints(keeper, [keeper, loser])
        self.assertEqual(len(hints), 1)
        self.assertIn("/k/b.xmp", hints[0])

    def test_no_hint_when_keeper_already_has_the_sidecar(self):
        keeper = {"path": "/k/a.jpg", "keeper": True,
                  "sidecars": ["/k/a.jpg.xmp", "/k/b.jpg.xmp"]}
        loser = {"path": "/k/b.jpg", "keeper": False, "sidecars": ["/k/b.jpg.xmp"]}
        self.assertEqual(scan.sidecar_hints(keeper, [keeper, loser]), [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
