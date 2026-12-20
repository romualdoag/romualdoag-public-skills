#!/usr/bin/env python3
"""X-RESUME: incremental checkpoint + resume in the media-dedup scan (#147).

Fail-before (#147, same pattern as #146): killing the scan mid-run and
resuming produces a result identical to one uninterrupted run (plan.json
modulo `created`/workers provenance, report.csv byte-identical).

Covered here (synthetic media only, temp dir + temp XDG cache: P7):
1. SIGKILL mid-scan, then resume with the same command: identical outputs,
   and the resume run reports journal hits (it did not recompute everything).
2. Ctrl+C (SIGINT) mid-scan: exit 130, a clean one-line resume hint on
   stderr (no traceback), a parseable journal; resume is identical.
3. Changed output-affecting options restart the journal (0 resumed).
4. A torn journal tail (kill mid-write) is ignored: resume is identical.
5. Unit-level: partial-journal reuse (changed files are recomputed).

Run: python3 -I plugins/media-dedup/tests/test_resume.py
"""
import contextlib
import io
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPTS = os.path.join(os.path.dirname(HERE), "skills", "media-dedup", "scripts")
FF = ["ffmpeg", "-nostdin", "-hide_banner", "-v", "error", "-y"]
STAMP = 1_600_000_000


def _strip_spawn_noise(text):
    """Drop traceback blocks from multiprocessing startup noise.

    Two exact startup blocks are dropped, never a real crash:
    - Windows spawn_main children after Ctrl+C: a child that never finished
      starting fails duplicating its pipe handle inside spawn.py (WinError 5)
      and prints its own traceback into the shared stderr.
    - Linux Python 3.14+ fork server interrupted mid-handshake (#518): the
      forkserver.py main frame at answer_challenge ends in
      ConnectionResetError or EOFError when the parent closes the socket.
    Any other Traceback - even one inside spawn.py/forkserver.py without those
    tokens - is kept so the assertions still fail on a real crash.
    """
    marker = "Traceback (most recent call last):"
    parts = (text or "").split(marker)
    out = [parts[0]]
    for block in parts[1:]:
        head = block[:400]
        if ("spawn.py" in head and "spawn_main" in head
                and "DuplicateHandle" in block and "WinError 5" in block):
            continue
        if _is_forkserver_startup_noise(block):
            continue
        out.append(marker + block)
    return "".join(out)


def _is_forkserver_startup_noise(block):
    """True only for the fork server's interrupted handshake traceback (#518).

    Requires the multiprocessing/forkserver.py frame in main, an
    answer_challenge frame, and a final ConnectionResetError/EOFError line
    (the parent closed the socket before the auth exchange finished). Anything
    else stays visible.
    """
    lines = [ln.strip() for ln in block.splitlines() if ln.strip()]
    if len(lines) < 3:
        return False
    frames = lines[:-1]
    if not any("forkserver.py" in ln and ln.endswith(", in main") for ln in frames):
        return False
    if not any("answer_challenge" in ln for ln in frames):
        return False
    return lines[-1].startswith(("ConnectionResetError", "EOFError"))


def _spawn_noise_filter():
    """The traceback noise filter, or identity when it is missing.

    Failing back to identity makes the assertions below fail on the behaviour
    (the spawn_main traceback survives), not with a NameError (#331).
    """
    fn = globals().get("_strip_spawn_noise")
    return fn if callable(fn) else (lambda text: text)


def run(cmd, **kw):
    return subprocess.run(cmd, capture_output=True, text=True, **kw)


def ff(*args):
    r = run(FF + list(args))
    if r.returncode != 0:
        raise RuntimeError("ffmpeg failed: " + " ".join(args) + "\n" + r.stderr)


def plasma(k, size="320x240"):
    a, b, c = 11 + 7 * k, 9 + 5 * k, 61 + 13 * k
    return (f"nullsrc=size={size},format=rgb24,geq="
            f"r='128+127*sin(X/{a}+Y/{c}+sin(Y/{b})*3)':"
            f"g='128+127*sin(X/{b + 13}-Y/{a + 17}+sin(X/{c})*2)':"
            f"b='128+127*sin((X+Y)/{a + b}+sin(X*Y/{c * 900})*4)'")


def journal_lines(out):
    p = os.path.join(out, "units.jsonl")
    if not os.path.isfile(p):
        return []
    with open(p, encoding="utf-8") as fh:
        return [ln for ln in fh.read().splitlines() if ln.strip()]


def scan_args(lib, out, cache, workers=2):
    return [sys.executable, "-I", os.path.join(SCRIPTS, "scan.py"),
            lib, "--out", out, "--min-age", "0",
            "--workers", str(workers), "--no-thumbs",
            "--cache", cache]


# #501: run scan.main() with one deterministic SIGINT delivered while CPython
# is running a weakref callback during GC (os._exit(130) still expected). The
# hook fires at the first fingerprints progress checkpoint after >= 2 units
# were journaled; on POSIX the real SIGINT is sent to this process, on native
# Windows (where os.kill(SIGINT) terminates) the installed SIGINT handler is
# invoked directly - both raise KeyboardInterrupt inside the weakref callback,
# exactly the "Exception ignored in: ... WeakSet._remove" swallow.
_GC_SWALLOW_WRAPPER = r"""
import gc, os, signal, sys, weakref
scripts, lib, out, cache = sys.argv[1:]
sys.path.insert(0, scripts)
import scan as sc
_orig_progress = sc._progress
_state = {"fired": False}

class _Cycle:
    pass

def _trigger():
    def cb(_ref):
        if sys.platform == "win32":
            signal.getsignal(signal.SIGINT)(signal.SIGINT, None)
        else:
            os.kill(os.getpid(), signal.SIGINT)
        x = 0
        for i in range(100000):
            x += i
    x = _Cycle()
    x.me = x
    ref = weakref.ref(x, cb)
    del x
    gc.collect()
    assert ref() is None

def _wrapped(msg, done, total=None, phase=None, t0=None, force=False):
    if not _state["fired"] and msg == "fingerprints" and done >= 2:
        _state["fired"] = True
        _trigger()
    return _orig_progress(msg, done, total, phase, t0, force)

sc._progress = _wrapped
sys.argv = ["scan.py", lib, "--out", out, "--min-age", "0",
            "--workers", "2", "--no-thumbs", "--cache", cache]
sc.main()
"""


# #518: deterministic SIGINT during the fork server authentication handshake
# (Python 3.14 Linux default start method). The patched parent waits until the
# fork server has sent its challenge response, then raises SIGINT before the
# parent reads it: closing the socket at that point made the fork server's
# answer_challenge() print ConnectionResetError. With the deferred-interrupt
# guard the handshake finishes, the scan aborts right after with exit 130 and
# the resume hint, and no fork server traceback reaches stderr.
_FORKSERVER_HANDSHAKE_SIGINT_WRAPPER = r"""
import multiprocessing, os, select, signal, sys
scripts, lib, out, cache = sys.argv[1:]
sys.path.insert(0, scripts)
if multiprocessing.get_start_method() != "forkserver":
    print("SKIP not forkserver")
    raise SystemExit(0)
import multiprocessing.connection as mpc
import scan as sc
_orig_deliver = mpc.deliver_challenge
_orig_recv = mpc.Connection.recv_bytes
_state = {"fired": False, "in_deliver": False}

def _deliver(connection, authkey, *a, **k):
    _state["in_deliver"] = True
    try:
        return _orig_deliver(connection, authkey, *a, **k)
    finally:
        _state["in_deliver"] = False

def _recv(self, *a, **k):
    if _state["in_deliver"] and not _state["fired"]:
        try:
            select.select([self], [], [], 2)
        except Exception:
            pass
        _state["fired"] = True
        sys.stderr.write("forkserver handshake SIGINT\n")
        sys.stderr.flush()
        os.kill(os.getpid(), signal.SIGINT)
    return _orig_recv(self, *a, **k)

mpc.deliver_challenge = _deliver
mpc.Connection.recv_bytes = _recv
sys.argv = ["scan.py", lib, "--out", out, "--min-age", "0",
            "--workers", "2", "--no-thumbs", "--cache", cache]
sc.main()
"""


def load(out):
    with open(os.path.join(out, "plan.json")) as f:
        plan = json.load(f)
    plan.pop("created", None)
    plan.get("scan_options", {}).pop("workers", None)
    with open(os.path.join(out, "report.csv"), "rb") as f:
        csv_bytes = f.read()
    with open(os.path.join(out, "summary.txt")) as f:
        summary = f.read()
    return plan, csv_bytes, summary


def assertPlansEqual(tc, p1, p2):
    tc.assertEqual(json.dumps(p1, sort_keys=True),
                   json.dumps(p2, sort_keys=True),
                   "plans differ (beyond created/workers provenance)")


class ScanCase(unittest.TestCase):
    lib = ""


class KillResume(ScanCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = os.path.realpath(tempfile.mkdtemp(prefix="dedup_resume_"))
        os.environ["XDG_CACHE_HOME"] = os.path.join(cls.tmp, "xdg")
        lib = cls.lib = os.path.join(cls.tmp, "lib")
        os.makedirs(lib)
        # 18 small images: exact copies, resizes (same), distinct pictures.
        for k in range(1, 10):
            ff("-f", "lavfi", "-i", plasma(k), "-frames:v", "1",
               "-q:v", "2", os.path.join(lib, f"p{k:02d}.jpg"))
        shutil.copy2(os.path.join(lib, "p01.jpg"), os.path.join(lib, "p01_copy.jpg"))
        shutil.copy2(os.path.join(lib, "p02.jpg"), os.path.join(lib, "p02_copy.jpg"))
        ff("-i", os.path.join(lib, "p03.jpg"), "-vf", "scale=160:120",
           "-frames:v", "1", "-q:v", "3", os.path.join(lib, "p03_small.jpg"))
        ff("-i", os.path.join(lib, "p04.jpg"), "-vf", "scale=160:120",
           "-frames:v", "1", "-q:v", "3", os.path.join(lib, "p04_small.jpg"))
        for dd, _, fs in os.walk(cls.tmp):
            for f in fs:
                os.utime(os.path.join(dd, f), (STAMP, STAMP))
        # Reference: one uninterrupted run (own out dir + own warm cache).
        cls.ref_out = os.path.join(cls.tmp, "ref")
        cls.ref_cache = os.path.join(cls.tmp, "ref.sqlite")
        r = run(scan_args(cls.lib, cls.ref_out, cls.ref_cache))
        assert r.returncode == 0, "reference scan failed:\n" + r.stderr[-2000:]
        cls.ref_plan, cls.ref_csv, _ = load(cls.ref_out)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def start_victim(self, tag, cache=None):
        # stdout/stderr go to files, not pipes: pool grandchildren inherit
        # them, and communicate() on a pipe would wait for those orphans
        # after the parent is killed. wait() + files never block.
        # start_new_session: orphaned pool workers stay in the victim's
        # process group, so reap() can killpg them (fork workers linger
        # after a SIGKILLed/SIGINTed parent, pre-existing pool behaviour).
        # Windows ignores start_new_session, so pass CREATE_NEW_PROCESS_GROUP
        # explicitly: CTRL_BREAK_EVENT is delivered to the group.
        out = os.path.join(self.tmp, tag)
        if cache is None:
            cache = os.path.join(self.tmp, tag + ".sqlite")
        so = open(os.path.join(self.tmp, tag + ".stdout"), "w")
        se = open(os.path.join(self.tmp, tag + ".stderr"), "w")
        kw = {}
        if sys.platform == "win32":
            kw["creationflags"] = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        proc = subprocess.Popen(scan_args(self.lib, out, cache),
                                stdout=so, stderr=se, text=True,
                                start_new_session=True, **kw)
        proc._logfiles = (so, se)
        return proc, out, cache

    def reap(self, proc, sig=None, timeout=120):
        """Signal the parent, wait for it, then kill the process tree
        (reaps orphaned pool workers) and collect stdio."""
        try:
            if sig is not None:
                proc.send_signal(sig)
            proc.wait(timeout=timeout)
        finally:
            self._kill_tree(proc)
            for fh in getattr(proc, "_logfiles", ()):
                try:
                    fh.close()
                except Exception:
                    pass
        return proc.returncode

    def _kill_tree(self, proc):
        """Best-effort reap of the victim + orphaned pool workers."""
        if sys.platform == "win32":
            # No process groups: taskkill the tree (parent + spawned workers).
            try:
                subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                               capture_output=True, timeout=30)
                return
            except Exception:
                pass
            try:
                proc.kill()
            except Exception:
                pass
            return
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError, OSError):
            pass

    def stdio(self, tag):
        with open(os.path.join(self.tmp, tag + ".stdout")) as fh:
            o = fh.read()
        with open(os.path.join(self.tmp, tag + ".stderr")) as fh:
            e = fh.read()
        return o, e

    def wait_for_journal(self, proc, out, need=3, timeout=240):
        """Wait until the scan checkpointed `need` units (or fail: on the old
        code no journal ever appears - that is the fail-before behaviour)."""
        t0 = time.monotonic()
        while time.monotonic() - t0 < timeout:
            if proc.poll() is not None:
                return False  # finished before we could kill it
            if len(journal_lines(out)) >= need:
                return True
            time.sleep(0.05)
        self.fail(f"no incremental journal in {out}/units.jsonl after {timeout}s "
                  f"(killed-run progress must checkpoint per unit, #147)")

    def test_kill9_then_resume_is_identical(self):
        # --cache "": no shared cache, so the resume comes from units.jsonl
        # alone (with a cache file the warm cache would serve first).
        proc, out, cache = self.start_victim("victim", cache="")
        try:
            self.assertTrue(self.wait_for_journal(proc, out),
                            "scan finished before SIGKILL (fixture too fast?)")
            if hasattr(signal, "SIGKILL"):
                rc = self.reap(proc, signal.SIGKILL, timeout=60)  # crash/reboot/OOM
            else:
                # Windows has no SIGKILL: TerminateProcess is the closest crash.
                proc.kill()
                rc = self.reap(proc, None, timeout=60)
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait()
        _, stderr = self.stdio("victim")
        if hasattr(signal, "SIGKILL"):
            self.assertEqual(rc, -signal.SIGKILL)
        else:
            self.assertIsNotNone(rc)
        self.assertFalse(os.path.isfile(os.path.join(out, "plan.json")),
                         "a killed scan must not leave a complete plan.json")
        self.assertGreaterEqual(len(journal_lines(out)), 3)
        r = run(scan_args(self.lib, out, ""))
        self.assertEqual(r.returncode, 0, "resume scan failed:\n" + r.stderr[-2000:])
        plan, csv_bytes, summary = load(out)
        assertPlansEqual(self, self.ref_plan, plan)
        self.assertEqual(self.ref_csv, csv_bytes, "report.csv differs after resume")
        self.assertIn("journal:", summary)
        resumed = int([ln for ln in summary.splitlines()
                       if ln.startswith("journal:")][0].split()[1])
        self.assertGreater(resumed, 0, "resume run recomputed every unit")

    def test_sigint_is_clean_and_resumable(self):
        # Windows cannot send SIGINT (send_signal rejects it): CTRL_BREAK_EVENT
        # to the CREATE_NEW_PROCESS_GROUP group raises KeyboardInterrupt in the
        # child the same way, so the 130 + resume-hint contract is identical.
        sig = getattr(signal, "CTRL_BREAK_EVENT", signal.SIGINT)
        proc, out, cache = self.start_victim("intr")
        try:
            self.assertTrue(self.wait_for_journal(proc, out),
                            "scan finished before SIGINT (fixture too fast?)")
            rc = self.reap(proc, sig, timeout=120)  # Ctrl+C
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait()
        _, stderr = self.stdio("intr")
        self.assertEqual(rc, 130,
                         "Ctrl+C must exit 130, not traceback/crash:\n" + (stderr or "")[-2000:])
        self.assertNotIn("Traceback", _spawn_noise_filter()(stderr))
        self.assertIn("resume", stderr.lower())
        # every journal line parses (clean shutdown, no torn file left behind
        # beyond a kill-mid-write tail, which resume must ignore anyway)
        for ln in journal_lines(out):
            json.loads(ln)
        r = run(scan_args(self.lib, out, cache))
        self.assertEqual(r.returncode, 0, "post-SIGINT resume failed:\n" + r.stderr[-2000:])
        plan, csv_bytes, _ = load(out)
        assertPlansEqual(self, self.ref_plan, plan)
        self.assertEqual(self.ref_csv, csv_bytes, "report.csv differs after SIGINT resume")

    def test_sigint_swallowed_in_gc_callback_still_exits_130(self):
        """#501 deterministic regression: SIGINT landing in a weakref/GC callback
        is printed as 'Exception ignored' and the KeyboardInterrupt is swallowed
        by CPython; the explicit interrupt flag must still abort the scan with
        exit 130 + the resume hint, and the journal must stay resumable."""
        out = os.path.join(self.tmp, "gcintr")
        cache = os.path.join(self.tmp, "gcintr.sqlite")
        r = run([sys.executable, "-I", "-c", _GC_SWALLOW_WRAPPER,
                 SCRIPTS, self.lib, out, cache], timeout=300)
        self.assertEqual(r.returncode, 130,
                         "a swallowed SIGINT must still exit 130, not finish with 0:\n"
                         + (r.stderr or "")[-2000:])
        # CPython 3.12 prints "Exception ignored in: <function ...>"; 3.13
        # prints "Exception ignored on calling weakref callback ...".
        self.assertIn("Exception ignored", r.stderr,
                      "the test did not reproduce the swallowed weakref/GC callback:\n"
                      + (r.stderr or "")[-2000:])
        self.assertIn("resume", r.stderr.lower())
        self.assertNotIn("Traceback", _spawn_noise_filter()(
            "\n".join(ln for ln in r.stderr.splitlines()
                      if not ln.startswith(("Exception ignored", "Traceback", "  File ",
                                            "    ", "KeyboardInterrupt")))))
        self.assertFalse(os.path.isfile(os.path.join(out, "plan.json")),
                         "an interrupted scan must not leave a complete plan.json")
        lines = journal_lines(out)
        self.assertGreaterEqual(len(lines), 3, "journal was not flushed before exit 130")
        for ln in lines:
            json.loads(ln)
        r2 = run(scan_args(self.lib, out, cache))
        self.assertEqual(r2.returncode, 0, "post-SIGINT resume failed:\n" + r2.stderr[-2000:])
        plan, csv_bytes, summary = load(out)
        assertPlansEqual(self, self.ref_plan, plan)
        self.assertEqual(self.ref_csv, csv_bytes, "report.csv differs after SIGINT resume")
        self.assertIn("journal:", summary)

    def test_spawn_noise_is_not_a_traceback(self):
        """A Windows child spawn_main WinError 5 block is startup noise, not
        a crash; any other traceback still fails the assertion (#324)."""
        noise = ("dedup scan interrupted (Ctrl+C): progress kept; rerun to resume.\n"
                 "Traceback (most recent call last):\n"
                 '  File "<string>", line 1, in <module>\n'
                 '  File "C:\\hostedtoolcache\\Py\\Lib\\multiprocessing\\spawn.py", line 113, in spawn_main\n'
                 "    new_handle = reduction.duplicate(pipe_handle,\n"
                 '  File "C:\\hostedtoolcache\\Py\\Lib\\multiprocessing\\reduction.py", line 79, in duplicate\n'
                 "    return _winapi.DuplicateHandle(\n"
                 "PermissionError: [WinError 5] Access is denied\n")
        strip = _spawn_noise_filter()
        self.assertNotIn("Traceback", strip(noise),
                         "the Windows spawn_main WinError 5 noise must be filtered "
                         "out (it used to trip the SIGINT no-traceback assertion)")
        self.assertIn("resume", noise)  # the hint survives the filter
        real_crash = noise.replace("spawn.py", "scan.py").replace("DuplicateHandle", "boom")
        self.assertIn("Traceback", strip(real_crash))
        # a spawn.py traceback WITHOUT the WinError 5 DuplicateHandle error
        # is a real failure and must stay visible
        other_spawn = ("Traceback (most recent call last):\n"
                       '  File "C:\\Lib\\multiprocessing\\spawn.py", line 50, in spawn_main\n'
                       "ValueError: bad state\n")
        self.assertIn("Traceback", strip(other_spawn))

    def test_forkserver_noise_is_not_a_traceback(self):
        """A fork server answer_challenge ConnectionResetError/EOFError block
        from an interrupted handshake is startup noise, not a crash; any other
        forkserver.py traceback still fails the assertion (#518)."""
        noise = ("dedup scan interrupted (Ctrl+C): progress kept; rerun to resume.\n"
                 "Traceback (most recent call last):\n"
                 '  File "/usr/lib/python3.14/multiprocessing/forkserver.py", line 326, in main\n'
                 "    connection.answer_challenge(\n"
                 '  File "/usr/lib/python3.14/multiprocessing/connection.py", line 1004, in answer_challenge\n'
                 "    response = connection.recv_bytes(256)\n"
                 '  File "/usr/lib/python3.14/multiprocessing/connection.py", line 416, in _recv\n'
                 "    chunk = read(handle, to_read)\n"
                 "ConnectionResetError: [Errno 104] Connection reset by peer\n")
        eof_noise = ("Traceback (most recent call last):\n"
                     '  File "/usr/lib/python3.14/multiprocessing/forkserver.py", line 326, in main\n'
                     "    connection.answer_challenge(\n"
                     '  File "/usr/lib/python3.14/multiprocessing/connection.py", line 413, in _recv\n'
                     "    raise EOFError\n"
                     "EOFError\n")
        strip = _spawn_noise_filter()
        self.assertNotIn("Traceback", strip(noise),
                         "the fork server answer_challenge ConnectionResetError "
                         "noise must be filtered out (#518)")
        self.assertNotIn("Traceback", strip(eof_noise),
                         "the fork server answer_challenge EOFError noise must "
                         "be filtered out (#518)")
        self.assertIn("resume", strip(noise))  # the hint survives the filter
        # a forkserver.py traceback ending in any other exception is a real
        # failure and must stay visible
        real_crash = noise.replace(
            "ConnectionResetError: [Errno 104] Connection reset by peer",
            "RuntimeError: fork server broke")
        self.assertIn("Traceback", strip(real_crash))
        # a forkserver.py traceback outside answer_challenge must stay visible
        other_fs = ("Traceback (most recent call last):\n"
                    '  File "/usr/lib/python3.14/multiprocessing/forkserver.py", line 333, in main\n'
                    "    raise RuntimeError('bad forkserver state')\n"
                    "RuntimeError: bad forkserver state\n")
        self.assertIn("Traceback", strip(other_fs))
        # ConnectionResetError from a non-forkserver frame is a real failure
        other_reset = ("Traceback (most recent call last):\n"
                       '  File "/usr/lib/python3.14/multiprocessing/connection.py", line 416, in _recv\n'
                       "    chunk = read(handle, to_read)\n"
                       "ConnectionResetError: [Errno 104] Connection reset by peer\n")
        self.assertIn("Traceback", strip(other_reset))

    def test_forkserver_handshake_sigint_is_clean(self):
        """#518 deterministic: SIGINT during the fork server authentication
        handshake must end in 130 + resume hint with no traceback on stderr.

        Runs where the default start method is forkserver (Linux / Python
        3.14); other platforms skip cleanly.
        """
        out = os.path.join(self.tmp, "fsintr")
        cache = os.path.join(self.tmp, "fsintr.sqlite")
        r = run([sys.executable, "-I", "-c",
                 _FORKSERVER_HANDSHAKE_SIGINT_WRAPPER,
                 SCRIPTS, self.lib, out, cache], timeout=300)
        if "SKIP not forkserver" in (r.stdout or ""):
            self.skipTest("default start method is not forkserver on this Python")
        self.assertIn("forkserver handshake SIGINT", r.stderr or "",
                      "the deterministic handshake SIGINT did not fire:\n"
                      + (r.stderr or "")[-2000:])
        self.assertEqual(r.returncode, 130,
                         "SIGINT during fork server handshake must exit 130:\n"
                         + (r.stderr or "")[-2000:])
        self.assertNotIn("Traceback", r.stderr or "",
                         "the fork server handshake traceback must not reach stderr:\n"
                         + (r.stderr or "")[-2000:])
        self.assertIn("resume", (r.stderr or "").lower())

    def test_changed_option_restarts_journal(self):
        out = os.path.join(self.tmp, "optchange")
        cache = os.path.join(self.tmp, "optchange.sqlite")
        r = run(scan_args(self.lib, out, cache))
        self.assertEqual(r.returncode, 0, "scan failed:\n" + r.stderr[-2000:])
        self.assertGreater(len(journal_lines(out)), 3)
        # same out dir, output-affecting option changed: the stale journal is
        # ignored (0 resumed), the result is still correct.
        args = scan_args(self.lib, out, cache) + ["--min-size", "1"]
        r = run(args)
        self.assertEqual(r.returncode, 0, "rescan failed:\n" + r.stderr[-2000:])
        plan, csv_bytes, summary = load(out)
        # the option under test only changes scan provenance, not verdicts
        norm_ref = json.loads(json.dumps(self.ref_plan))
        norm_ref["scan_options"].pop("min_size_bytes", None)
        plan["scan_options"].pop("min_size_bytes", None)
        assertPlansEqual(self, norm_ref, plan)
        self.assertEqual(self.ref_csv, csv_bytes)
        line = [ln for ln in summary.splitlines() if ln.startswith("journal:")][0]
        self.assertTrue(line.split()[1] == "0", f"stale journal was reused: {line}")

    def test_torn_tail_resumes(self):
        out = os.path.join(self.tmp, "torn")
        cache = os.path.join(self.tmp, "torn.sqlite")
        r = run(scan_args(self.lib, out, cache))
        self.assertEqual(r.returncode, 0, "scan failed:\n" + r.stderr[-2000:])
        lines = journal_lines(out)
        self.assertGreater(len(lines), 3)
        jp = os.path.join(out, "units.jsonl")
        with open(jp, "w", encoding="utf-8") as fh:
            fh.write("\n".join(lines[:-1]) + "\n")
            fh.write(lines[-1][: len(lines[-1]) // 2])  # torn write, no newline
        for f in ("plan.json", "report.csv", "report.html", "summary.txt"):
            try:
                os.remove(os.path.join(out, f))
            except OSError:
                pass
        r = run(scan_args(self.lib, out, cache))
        self.assertEqual(r.returncode, 0, "resume after torn tail failed:\n" + r.stderr[-2000:])
        plan, csv_bytes, _ = load(out)
        assertPlansEqual(self, self.ref_plan, plan)
        self.assertEqual(self.ref_csv, csv_bytes)


class JournalUnits(unittest.TestCase):
    """Partial-journal reuse without subprocesses."""

    def test_partial_reuse_and_identity(self):
        sys.path.insert(0, SCRIPTS)
        import scan as sc
        tmp = os.path.realpath(tempfile.mkdtemp(prefix="dedup_journal_"))
        self.addCleanup(shutil.rmtree, tmp, True)
        params = {"exact_only": False, "min_age_min": 0, "min_size_bytes": 0,
                  "quarantine": None, "verdict": "vtest", "cache": 5}
        a = os.path.join(tmp, "a.jpg")
        b = os.path.join(tmp, "b.jpg")
        open(a, "wb").write(b"a" * 100)
        open(b, "wb").write(b"b" * 100)
        j = sc.Journal(tmp, params)
        j.begin()
        ua, ub = {"path": a}, {"path": b}
        j.append([(ua, {"img": [1, 2, 3.5]}), (ub, {"vid": [[1, 2.5, None]]})])
        j.sync()
        self.assertEqual(j.wrote, 2)
        j.close()  # simulate a kill: no finish(), journal stays partial
        j2 = sc.Journal(tmp, params)
        try:
            j2.begin()
            self.assertEqual(j2.reuse(ua), {"img": [1, 2, 3.5]})
            self.assertEqual(j2.reuse(ub), {"vid": [[1, 2.5, None]]})
            j2.resumed += 2
            # a changed file is recomputed, never trusted
            with open(a, "ab") as fh:
                fh.write(b"more")
            self.assertIsNone(j2.reuse(ua))
            self.assertEqual(j2.reuse({"path": os.path.join(tmp, "nope.jpg")}), None)
            # a fresh unit is computed and appended
            c = os.path.join(tmp, "c.jpg")
            open(c, "wb").write(b"c" * 50)
            uc = {"path": c}
            self.assertIsNone(j2.reuse(uc))
        finally:
            j2.close()
        for ln in journal_lines(tmp):
            json.loads(ln)

    def _open_journal(self, tmp):
        """Journal with two appended units, append handle still open."""
        sys.path.insert(0, SCRIPTS)
        import scan as sc
        a = os.path.join(tmp, "a.jpg")
        b = os.path.join(tmp, "b.jpg")
        with open(a, "wb") as fh:
            fh.write(b"a" * 100)
        with open(b, "wb") as fh:
            fh.write(b"b" * 100)
        params = {"exact_only": False, "min_age_min": 0, "min_size_bytes": 0,
                  "quarantine": None, "verdict": "vtest", "cache": 5}
        j = sc.Journal(tmp, params)
        j.begin()
        fa, fb = {"img": [1, 2, 3.5]}, {"img": [4, 5, 6.5]}
        ua, ub = {"path": a, "feat": fa}, {"path": b, "feat": fb}
        j.append([(ua, fa), (ub, fb)])
        j.sync()
        return sc, j, ua, ub

    def test_finish_closes_handle_before_replace_and_compacts(self):
        """#364: finish() must close the append handle before os.replace.

        On native Windows an open handle on the target makes os.replace fail
        with WinError 5. The spy fails the old code on any OS because the
        append handle is still open at replace time; it also checks the
        compaction result and that no .tmp remains.
        """
        tmp = os.path.realpath(tempfile.mkdtemp(prefix="dedup_journal_finish_"))
        self.addCleanup(shutil.rmtree, tmp, True)
        sc, j, ua, ub = self._open_journal(tmp)
        seen = []
        real_replace = sc.os.replace

        def spy(src, dst):
            seen.append((src, dst, j.fh))
            return real_replace(src, dst)

        with mock.patch.object(sc.os, "replace", side_effect=spy):
            j.finish([ua, ub])
        self.assertEqual(len(seen), 1, "os.replace was not called once")
        self.assertIsNone(seen[0][2],
                          "journal append handle still open at os.replace "
                          "(Windows native: WinError 5)")
        self.assertFalse(os.path.isfile(j.path + ".tmp"), "orphan units.jsonl.tmp left")
        lines = [json.loads(ln) for ln in journal_lines(tmp)]
        self.assertEqual(len(lines), 3, "compacted journal should be header + 2 units")
        self.assertEqual(lines[0].get("t"), "header")
        self.assertEqual({os.path.basename(x["path"]) for x in lines[1:]}, {"a.jpg", "b.jpg"})

    def test_finish_removes_tmp_when_replace_fails(self):
        """#364: a failed replace must clean up units.jsonl.tmp (no orphan)."""
        tmp = os.path.realpath(tempfile.mkdtemp(prefix="dedup_journal_fail_"))
        self.addCleanup(shutil.rmtree, tmp, True)
        sc, j, ua, ub = self._open_journal(tmp)
        with open(j.path, "rb") as fh:
            before = fh.read()
        err = io.StringIO()
        with mock.patch.object(sc.os, "replace",
                               side_effect=OSError("injected replace failure")):
            with contextlib.redirect_stderr(err):
                j.finish([ua, ub])
        self.assertIn("cannot compact", err.getvalue())
        self.assertFalse(os.path.exists(j.path + ".tmp"),
                         "failed replace left an orphan units.jsonl.tmp")
        self.assertIsNone(j.fh)
        with open(j.path, "rb") as fh:
            self.assertEqual(fh.read(), before,
                             "failed compaction must leave the append journal intact")


if __name__ == "__main__":
    for tool in ("ffmpeg", "ffprobe", "exiftool"):
        if not shutil.which(tool):
            print(f"FAIL: {tool} not found")
            sys.exit(1)
    unittest.main(verbosity=2)
