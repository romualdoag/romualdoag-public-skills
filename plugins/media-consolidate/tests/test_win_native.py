#!/usr/bin/env python3
"""Native-Windows holes in media-consolidate (no Git Bash/WSL): fail-before gates.

Run: python3 -I plugins/media-consolidate/tests/test_win_native.py.

Each test FAILS on the pre-fix code and passes after, on any OS.

Covers: _pid_alive (os.kill(pid, 0) is a POSIX existence probe - on native
Windows it is NOT a probe, so the lock used a read-only handle there instead),
doctor without bash (no traceback when Git Bash/WSL is absent: the skill is
recorded, not crashed), run_sibling with a missing binary (FileNotFoundError
is an OSError, not a SubprocessError: journal rc=1 instead of a traceback),
and _fix_stdio (no console crash on CJK paths).
"""
import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPTS = os.path.join(os.path.dirname(HERE), "skills", "media-consolidate", "scripts")
sys.path.insert(0, SCRIPTS)
import consolidate as con


class WinNative(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = os.path.realpath(tempfile.mkdtemp(prefix="con_winnative_"))

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def test_pid_alive_self_and_dead(self):
        """a live pid is alive; a reaped child is not (both OSes, no tools).

        The child sleeps: on Windows there is no zombie state, so an instantly
        exiting child would already read as dead (exit code set) by the time
        the probe runs - a race, not a signal.
        """
        proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
        try:
            self.assertTrue(con._pid_alive(proc.pid))
        finally:
            proc.kill()
            proc.wait()
        self.assertFalse(con._pid_alive(proc.pid))
        self.assertTrue(con._pid_alive(os.getpid()))

    def test_acquire_lock_replaces_stale(self):
        """REGRESSION GATE (passes before and after on POSIX): a lock file
        pointing at a dead pid is replaced, not held forever. On native
        Windows CI this exercises the fixed _pid_alive path end to end."""
        state_dir = os.path.join(self.tmp, "stale-state")
        os.makedirs(state_dir)
        with open(os.path.join(state_dir, "consolidate.json"), "w", encoding="utf-8") as fh:
            json.dump({"config": {}}, fh)
        proc = subprocess.Popen([sys.executable, "-c", "pass"])
        proc.wait()
        with open(con.lock_path(state_dir), "w", encoding="utf-8") as fh:
            json.dump({"pid": proc.pid, "host": "test", "started": "never"}, fh)
        info = con.acquire_lock(state_dir)
        try:
            self.assertEqual(info["pid"], os.getpid())
        finally:
            con.release_lock(state_dir, info)
        self.assertFalse(os.path.exists(con.lock_path(state_dir)))

    def _doctor_state(self):
        state_dir = os.path.join(self.tmp, "doc-state-%d" % time.time_ns())
        os.makedirs(state_dir)
        skill_dir = os.path.join(state_dir, "media-repair")
        os.makedirs(os.path.join(skill_dir, "scripts"))
        with open(os.path.join(skill_dir, "scripts", "check_prereqs.sh"), "w",
                  encoding="utf-8") as fh:
            fh.write("#!/bin/sh\necho '{}'\n")
        with open(os.path.join(state_dir, "consolidate.json"), "w", encoding="utf-8") as fh:
            json.dump({"config": {"stages_selected": ["repair"],
                                  "skills_dirs": [state_dir]},
                       "stages": {}}, fh)
        return state_dir

    def test_doctor_without_bash(self):
        """no bash on the box: the skill is recorded with a note, no traceback."""
        state_dir = self._doctor_state()
        args = argparse.Namespace(state=state_dir, install=False, yes=False,
                                  all=False, json=True)
        import io
        from contextlib import redirect_stdout
        buf = io.StringIO()
        with mock.patch.object(con, "BASH", "/nonexistent-bash-xyz"):
            with redirect_stdout(buf):
                try:
                    con.cmd_doctor(args)
                except SystemExit as e:
                    self.assertIn(e.code, (0, 1))
        doc = json.loads(buf.getvalue())
        notes = doc["by_skill"]["media-repair"]["notes"]
        self.assertTrue(any("doctor could not run" in n for n in notes),
                        "missing-bash note not recorded: %r" % notes)

    def test_run_sibling_missing_binary(self):
        """a missing sibling binary journals rc=1 instead of raising."""
        state_dir = os.path.join(self.tmp, "sib-state")
        os.makedirs(state_dir, exist_ok=True)
        state = {"_state_dir": state_dir}
        proc = con.run_sibling(state, "repair", ["/nonexistent-binary-xyz", "--x"])
        self.assertEqual(proc.returncode, 1)
        # the failure is journaled, never a traceback: Windows reports
        # "[WinError 2] ..." without the file name, POSIX includes it.
        self.assertTrue(proc.stderr.strip(), "sibling failure left no trace")
        self.assertTrue("Traceback" not in proc.stderr)

    def test_fix_stdio_survives_cp1252_console(self):
        """eprint of a mixed path to a strict cp1252 stderr must not raise.

        fix_stdio keeps the platform encoding (Latin bytes stay Latin, only
        the unencodable run becomes ASCII escapes), so the child is read back
        with that same encoding - exactly what a cp1252 parent (or console)
        sees on native Windows."""
        code = ("import sys; sys.path.insert(0, %r); "
                "sys.stderr.reconfigure(encoding='cp1252', errors='strict'); "
                "import consolidate as con; con._fix_stdio(); "
                "con.eprint('ação 日本の写真.jpg -> ok')" % SCRIPTS)
        r = subprocess.run([sys.executable, "-I", "-c", code],
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                           timeout=120)
        self.assertEqual(r.returncode, 0,
                         "eprint to cp1252 stderr raised")
        err = r.stderr.decode("cp1252")
        self.assertIn("ação", err)
        self.assertIn("\\u", err)


if __name__ == "__main__":
    unittest.main(verbosity=2)
