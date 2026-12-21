#!/usr/bin/env python3
"""REPAIR-BACKUP-IN-TREE (#575): walkers skip media-repair-backup/ exactly.

Fail-before: the dedup scan and the social-stamp scan listed the backup of a
replaced original as library media (exact group / social candidate) and
counted it in the plan/report. Only the exact directory name is skipped: a
<stamp>__<name> file in a normal folder and a look-alike folder name stay
scanned. SYNTHETIC fixtures only in a temp dir (P7: XDG points at the temp).

Run: python3 -I plugins/media-dedup/tests/test_repair_backup.py
"""
import base64
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPTS = os.path.normpath(os.path.join(HERE, os.pardir, "skills", "media-dedup", "scripts"))
sys.path.insert(0, SCRIPTS)
import social_scan as ss  # noqa: E402

PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAusB9Y9Zl1sAAAAASUVORK5CYII=")
FF = ["ffmpeg", "-nostdin", "-hide_banner", "-v", "error", "-y"]
STAMP = "20261221-120000"


def write(path, data=PNG):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as fh:
        fh.write(data)
    return path


def has_backup_part(path):
    return "media-repair-backup" in str(path).replace("\\", "/").split("/")


def backup_in_text(text):
    return ("media-repair-backup/" in text) or ("media-repair-backup\\" in text)


class RepairBackupDedupTest(unittest.TestCase):
    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp(prefix="dedup_rb575_"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.env = dict(os.environ, XDG_CACHE_HOME=os.path.join(self.tmp, "xdg"))

    def p(self, *parts):
        return os.path.join(self.tmp, *parts)

    def test_scan_skips_repair_backup_exactly(self):
        lib = self.p("lib")
        a = write(os.path.join(lib, "a.jpg"))
        write(os.path.join(lib, "media-repair-backup", STAMP + "__a.jpg"))
        write(os.path.join(lib, "media-repair-backup", "replace-log.jsonl"), b"{}\n")
        normal = write(os.path.join(lib, "normal", STAMP + "__b.jpg"), PNG + b"\0")
        lookalike = write(os.path.join(lib, "media-repair-backup-old", "c.jpg"), PNG + b"\0\0")
        out = self.p("out")
        r = subprocess.run(
            [sys.executable, "-I", os.path.join(SCRIPTS, "scan.py"), lib,
             "--out", out, "--min-age", "0", "--exact-only", "--no-thumbs",
             "--cache", ""], capture_output=True, text=True, env=self.env)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        with open(os.path.join(out, "plan.json"), encoding="utf-8") as fh:
            plan = json.load(fh)
        files = list(plan["files"])
        self.assertFalse(any(has_backup_part(p) for p in files),
                         "backup listed as media: %r" % files)
        self.assertIn(a, files)
        self.assertIn(normal, files)
        self.assertIn(lookalike, files)
        self.assertFalse(any(has_backup_part(p) for p in plan["manifest"]))
        for g in plan.get("groups", []):
            for m in g.get("members") or []:
                mp = m.get("path") if isinstance(m, dict) else m
                self.assertFalse(has_backup_part(mp), "backup in group: %r" % m)
        for name in ("report.csv", "report.html", "summary.txt"):
            path = os.path.join(out, name)
            if os.path.isfile(path):
                with open(path, encoding="utf-8", errors="replace") as fh:
                    text = fh.read()
                self.assertFalse(backup_in_text(text),
                                 "%s mentions the backup: %r" % (name, text[-500:]))

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"),
                         "needs ffmpeg/ffprobe")
    def test_social_scan_skips_repair_backup_exactly(self):
        lib = self.p("social")
        clip = self.p("clip.mp4")
        r = subprocess.run(FF + ["-f", "lavfi", "-i", "testsrc2=size=64x64:rate=5:duration=1",
                                 "-c:v", "libx264", "-pix_fmt", "yuv420p", clip],
                           capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        with open(clip, "rb") as fh:
            data = fh.read()
        # downloader filename -> likely, so the scanned file is listed in the plan
        a = write(os.path.join(lib, "tiktok_a.mp4"), data)
        write(os.path.join(lib, "media-repair-backup", STAMP + "__tiktok_a.mp4"), data)
        normal = write(os.path.join(lib, "normal", STAMP + "__tiktok_b.mp4"), data)
        lookalike = write(os.path.join(lib, "media-repair-backup-old", "tiktok_c.mp4"), data)
        for path in (a, normal, lookalike):
            os.utime(path, (1_600_000_000, 1_600_000_000))
        walked = [p for p, _why in ss.walk_videos([lib], None, 0, [])]
        self.assertFalse(any(has_backup_part(p) for p in walked), "walked backup: %r" % walked)
        self.assertIn(a, walked)
        self.assertIn(normal, walked)
        self.assertIn(lookalike, walked)
        out = self.p("social_out")
        r = subprocess.run(
            [sys.executable, "-I", os.path.join(SCRIPTS, "social_scan.py"), lib,
             "--out", out, "--min-age", "0", "--no-pixel", "--ocr", "off",
             "--cache", ""], capture_output=True, text=True, env=self.env)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        with open(os.path.join(out, "social_plan.json"), encoding="utf-8") as fh:
            plan = json.load(fh)
        paths = [f["path"] for f in plan.get("files", [])]
        self.assertFalse(any(has_backup_part(p) for p in paths),
                         "backup in social plan: %r" % paths)
        self.assertTrue(any(p.endswith("tiktok_a.mp4") for p in paths),
                        "normal video not scanned: %r" % paths)
        self.assertTrue(any(p.endswith("tiktok_b.mp4") for p in paths),
                        "pattern file not scanned: %r" % paths)
        self.assertTrue(any(p.endswith("tiktok_c.mp4") for p in paths),
                        "look-alike dir not scanned: %r" % paths)
        for name in ("social_review.csv", "summary.txt"):
            path = os.path.join(out, name)
            if os.path.isfile(path):
                with open(path, encoding="utf-8", errors="replace") as fh:
                    text = fh.read()
                self.assertFalse(backup_in_text(text), "%s mentions backup" % name)


if __name__ == "__main__":
    unittest.main()
