#!/usr/bin/env python3
"""#364 follow-up: media-organize journal compaction must not orphan .tmp.

The scan closes its append handle before calling _rewrite_journal, so the
Windows open-handle bug does not apply here; what remained was the .tmp leak
when os.replace fails. This test injects a replace failure and checks the
temp file is removed and the previous journal is untouched.

Run: python3 -I plugins/media-organize/tests/test_journal_compact.py
"""
import json
import os
import shutil
import sys
import tempfile
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPTS = os.path.join(ROOT, "skills", "media-organize", "scripts")
sys.path.insert(0, SCRIPTS)
import scan  # noqa: E402


class JournalCompact(unittest.TestCase):
    def test_rewrite_compacts_and_removes_tmp(self):
        tmp = os.path.realpath(tempfile.mkdtemp(prefix="organize_journal_"))
        self.addCleanup(shutil.rmtree, tmp, True)
        path = os.path.join(tmp, scan.JOURNAL_NAME)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write('{"old": true}\n')
        header = {"type": "x-resume-header", "v": 1, "params": {}}
        entries = [{"type": "unit", "main": "/a.jpg", "fp": [1], "date": {}},
                   {"type": "unit", "main": "/b.jpg", "fp": [2], "date": {}}]
        scan._rewrite_journal(path, header, entries)
        with open(path, encoding="utf-8") as fh:
            lines = fh.read().splitlines()
        self.assertEqual(len(lines), 3)
        self.assertEqual(json.loads(lines[0])["type"], "x-resume-header")
        self.assertFalse(os.path.exists(os.path.join(tmp, ".%s.tmp" % scan.JOURNAL_NAME)))

    def test_rewrite_failure_removes_tmp(self):
        """Fail-before: old code left .units.jsonl.tmp behind on replace error."""
        tmp = os.path.realpath(tempfile.mkdtemp(prefix="organize_journal_fail_"))
        self.addCleanup(shutil.rmtree, tmp, True)
        path = os.path.join(tmp, scan.JOURNAL_NAME)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write('{"old": true}\n')
        header = {"type": "x-resume-header", "v": 1, "params": {}}
        entries = [{"type": "unit", "main": "/a.jpg", "fp": [1], "date": {}}]
        with mock.patch.object(scan.os, "replace",
                               side_effect=OSError("injected replace failure")):
            with self.assertRaises(OSError):
                scan._rewrite_journal(path, header, entries)
        self.assertFalse(os.path.exists(os.path.join(tmp, ".%s.tmp" % scan.JOURNAL_NAME)),
                         "failed replace left an orphan .units.jsonl.tmp")
        with open(path, encoding="utf-8") as fh:
            self.assertEqual(fh.read(), '{"old": true}\n')


if __name__ == "__main__":
    unittest.main(verbosity=2)
