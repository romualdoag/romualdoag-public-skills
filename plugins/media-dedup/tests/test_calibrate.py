#!/usr/bin/env python3
"""#365: calibrate.py --sample-from must not depend on POSIX `cp`.

Runs sample_library with PATH pointing at an empty directory (no cp at all),
on synthetic image files, and checks the copies landed in --work byte-identical.
On the pre-fix code subprocess.run(["cp", ...]) raises FileNotFoundError (or
copies nothing on Windows without Git Bash), so this test fails before the fix.

Run: python3 -I plugins/media-dedup/tests/test_calibrate.py
"""
import os
import shutil
import sys
import tempfile
import time
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import calibrate  # noqa: E402


class SampleWithoutCp(unittest.TestCase):
    def test_sample_library_copies_with_empty_path(self):
        tmp = os.path.realpath(tempfile.mkdtemp(prefix="dedup_cal_sample_"))
        self.addCleanup(shutil.rmtree, tmp, True)
        lib = os.path.join(tmp, "lib")
        work = os.path.join(tmp, "work")
        bin_empty = os.path.join(tmp, "empty-bin")
        os.makedirs(lib)
        os.makedirs(bin_empty)
        payloads = {}
        old = time.time() - 3600
        for name, data in (("a.jpg", b"jpeg-a" * 100), ("b.jpg", b"jpeg-b" * 200)):
            p = os.path.join(lib, name)
            with open(p, "wb") as fh:
                fh.write(data)
            os.utime(p, (old, old))
            payloads[p] = data
        env = {"PATH": bin_empty}
        if os.name == "nt":
            # Keep the Windows system dir so stdlib file APIs still resolve.
            env["PATH"] = bin_empty + os.pathsep + os.environ.get("SystemRoot", r"C:\Windows")
        with mock.patch.dict(os.environ, env, clear=False):
            self.assertEqual(shutil.which("cp"), None,
                             "test environment must have no cp on PATH")
            imgs, vids = calibrate.sample_library(lib, work, 2, 0, seed=1, min_age=0)
        self.assertEqual(len(imgs), 2, "expected two sampled images")
        self.assertEqual(vids, [])
        copied = []
        for dst in imgs:
            self.assertTrue(os.path.isfile(dst), f"copy missing: {dst}")
            with open(dst, "rb") as fh:
                copied.append(fh.read())
            self.assertTrue(os.path.abspath(dst).startswith(os.path.abspath(work) + os.sep))
        self.assertEqual(sorted(copied), sorted(payloads.values()),
                         "copied sample contents differ from the source library")


if __name__ == "__main__":
    unittest.main(verbosity=2)
