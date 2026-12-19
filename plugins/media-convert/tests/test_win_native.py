#!/usr/bin/env python3
"""Native-Windows holes in media-convert (no Git Bash/WSL): fail-before gates.

Run: python3 -I plugins/media-convert/tests/test_win_native.py.

Each functional test FAILS on the pre-fix code and passes after, on any OS.
Children start in the host locale (file names exact) and drop only LC_CTYPE
to "C" when the host locale is UTF-8, reproducing what a native Windows code
page does to an unpinned byte decode. On real native Windows the setlocale is
skipped and the true code page does the job.

Covers: scan.run/apply.run UTF-8 pin (ffprobe -of json and exiftool -j always
emit UTF-8; a locale decode mojibakes non-ASCII tags into false parity diffs),
fix_stdio (no console crash on CJK paths) and pool workers dying with a killed
parent (POOL-ORPHANS-WIN #445).
"""
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPTS = os.path.join(os.path.dirname(HERE), "skills", "media-convert", "scripts")
sys.path.insert(0, SCRIPTS)

SIM_PRELUDE = (
    "import locale; "
    "loc = locale.getpreferredencoding(False).lower().replace('-', ''); "
    "fs = __import__('sys').getfilesystemencoding().lower().replace('-', ''); "
    "sim = (loc == 'utf8' and fs == 'utf8'); "
    "locale.setlocale(locale.LC_ALL, 'C') if sim else None; "
)

# A UTF-8 emitter: stands in for `ffprobe -of json` / `exiftool -j`, which are
# always UTF-8 on every platform. argv-safe (ASCII only); the payload is bytes.
EMIT_UTF8 = (
    "import sys; sys.stdout.buffer.write("
    "'{\"streams\": [{\"codec_name\": \"h264\", \"tags\": "
    "{\"handler_name\": \"ação 日本語\"}}]}'.encode('utf-8'))"
)


def child(code, env):
    return subprocess.run([sys.executable, "-I", "-c", SIM_PRELUDE + code],
                          capture_output=True, text=True, env=env, timeout=300)


class WinNative(unittest.TestCase):
    def test_scan_run_decodes_utf8(self):
        """scan.run must decode tool JSON as UTF-8, not mojibake tags."""
        code = ("import json, subprocess, sys; sys.path.insert(0, %r); "
                "from scan import run; "
                "p = run([sys.executable, '-c', %r]); "
                # ASCII-safe printing: assert on decoded text, never on the
                # child's own stdout encoding (cp1252 pipe under Git Bash).
                "print(json.dumps({'rc': p.returncode, 'out': p.stdout}))" % (SCRIPTS, EMIT_UTF8))
        r = child(code, dict(os.environ))
        self.assertEqual(r.returncode, 0, "child crashed:\n" + r.stderr[-2000:])
        got = json.loads(r.stdout)
        self.assertEqual(got["rc"], 0)
        self.assertIn("ação 日本語", got["out"],
                      "tag mojibaked by the locale decode: %r" % got["out"][-200:])

    def test_apply_run_decodes_utf8(self):
        """apply.run must decode tool JSON as UTF-8, not mojibake tags."""
        code = ("import json, subprocess, sys; sys.path.insert(0, %r); "
                "from apply import run; "
                "p = run([sys.executable, '-c', %r]); "
                # ASCII-safe printing: assert on decoded text, never on the
                # child's own stdout encoding (cp1252 pipe under Git Bash).
                "print(json.dumps({'rc': p.returncode, 'out': p.stdout}))" % (SCRIPTS, EMIT_UTF8))
        r = child(code, dict(os.environ))
        self.assertEqual(r.returncode, 0, "child crashed:\n" + r.stderr[-2000:])
        got = json.loads(r.stdout)
        self.assertEqual(got["rc"], 0)
        self.assertIn("ação 日本語", got["out"],
                      "tag mojibaked by the locale decode: %r" % got["out"][-200:])

    def test_fix_stdio_survives_cp1252_console(self):
        """printing a CJK path to a strict cp1252 stdout must not raise."""
        code = ("import sys; sys.path.insert(0, %r); "
                "sys.stdout.reconfigure(encoding='cp1252', errors='strict'); "
                "import medialib as ml; ml.fix_stdio(); "
                "print('convert 日本の写真.jpg -> ok')" % SCRIPTS)
        r = child(code, dict(os.environ))
        self.assertEqual(r.returncode, 0,
                         "print to cp1252 stdout raised:\n" + r.stderr[-2000:])


POOL_ORPHAN_PARENT = r'''
import os
import sys
import time
SCRIPTS = __SCRIPTS__
sys.path.insert(0, SCRIPTS)
import apply as pool_mod


def _sleep_task(pid_file, seconds):
    tmp = pid_file + ".part"
    with open(tmp, "w") as fh:
        fh.write(str(os.getpid()))
    os.replace(tmp, pid_file)
    time.sleep(seconds)
    return os.getpid()


if __name__ == "__main__":
    pid_base = sys.argv[1]
    ready = sys.argv[2]
    pool = pool_mod._pool(2)
    futs = [pool.submit(_sleep_task, "%s.%d" % (pid_base, i), 120) for i in range(2)]
    deadline = time.time() + 60
    while time.time() < deadline:
        if all(os.path.exists("%s.%d" % (pid_base, i)) for i in range(2)):
            break
        time.sleep(0.05)
    tmp_ready = ready + ".part"
    with open(tmp_ready, "w") as fh:
        fh.write(str(os.getpid()))
    os.replace(tmp_ready, ready)
    time.sleep(300)
'''


def _pid_alive(pid):
    """True while this pid is a live process (zombies count as dead).

    os.kill(pid, 0) is POSIX-only; on Windows it kills, so probe a
    SYNCHRONIZE handle with WaitForSingleObject instead.
    """
    if os.name == "nt":
        try:
            import ctypes
            from ctypes import wintypes
            k32 = ctypes.windll.kernel32
            k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
            k32.OpenProcess.restype = wintypes.HANDLE
            k32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
            k32.WaitForSingleObject.restype = wintypes.DWORD
            k32.CloseHandle.argtypes = [wintypes.HANDLE]
            k32.GetLastError.restype = wintypes.DWORD
            SYNCHRONIZE = 0x00100000
            WAIT_TIMEOUT = 258
            ERROR_ACCESS_DENIED = 5
            h = k32.OpenProcess(SYNCHRONIZE, False, pid)
            if not h:
                return k32.GetLastError() == ERROR_ACCESS_DENIED
            try:
                return k32.WaitForSingleObject(h, 0) == WAIT_TIMEOUT
            finally:
                k32.CloseHandle(h)
        except Exception:
            return False
    try:
        with open("/proc/%d/stat" % pid, "r") as fh:
            stat = fh.read()
        rp = stat.rfind(")")
        if rp != -1 and stat[rp + 2:rp + 3] == "Z":
            return False  # zombie: already exited, just not reaped yet
    except OSError:
        pass
    try:
        os.kill(pid, 0)
        return True
    except PermissionError:
        return True
    except (OSError, ValueError):
        return False


class TestPoolOrphans(unittest.TestCase):
    """POOL-ORPHANS-WIN (#445): a killed pool parent must not leave workers.

    Fail-before: the old initializer installs no parent-death watchdog, so
    the two workers stay blocked on the call queue after the parent is killed
    (SIGKILL on POSIX, TerminateProcess on Windows) and this test's bounded
    wait sees them still alive. The fix waits on parent_process().sentinel in
    a daemon thread and exits the worker; they are gone in well under a
    second. Uses apply.py's real _pool factory so the initializer wiring is
    what is under test.
    """

    def test_workers_die_when_parent_is_killed(self):
        tmp = os.path.realpath(tempfile.mkdtemp(prefix="convert_pool_orphans_"))
        self.addCleanup(shutil.rmtree, tmp, True)
        script = os.path.join(tmp, "mini_parent.py")
        with open(script, "w", encoding="utf-8") as fh:
            fh.write(POOL_ORPHAN_PARENT.replace("__SCRIPTS__", repr(SCRIPTS)))
        pid_base = os.path.join(tmp, "worker")
        ready = os.path.join(tmp, "ready")
        log_path = os.path.join(tmp, "parent.log")
        with open(log_path, "wb") as lf:
            proc = subprocess.Popen(
                [sys.executable, "-I", script, pid_base, ready],
                stdout=lf, stderr=subprocess.STDOUT)
        worker_pids = []
        try:
            deadline = time.time() + 120
            while time.time() < deadline and not os.path.exists(ready):
                if proc.poll() is not None:
                    break
                time.sleep(0.05)
            with open(log_path, encoding="utf-8", errors="replace") as fh:
                log_text = fh.read()
            self.assertIsNone(
                proc.poll(),
                "mini parent exited before its workers started (rc=%s):\n%s"
                % (proc.returncode, log_text[-2000:]))
            self.assertTrue(
                os.path.exists(ready),
                "pool workers did not start within 120 s:\n" + log_text[-2000:])
            for i in range(2):
                path = "%s.%d" % (pid_base, i)
                deadline = time.time() + 10
                pid = None
                while time.time() < deadline:
                    try:
                        with open(path, encoding="utf-8") as fh:
                            pid = int(fh.read().strip())
                        break
                    except (OSError, ValueError):
                        time.sleep(0.05)
                self.assertIsNotNone(pid, "worker pid file missing: %s" % path)
                if pid is None:
                    self.fail("worker pid file missing: %s" % path)
                worker_pids.append(pid)
            self.assertTrue(all(_pid_alive(p) for p in worker_pids),
                            "pool workers must be alive before the kill: %s" % worker_pids)
            proc.kill()  # SIGKILL on POSIX, TerminateProcess on Windows: parent only
            proc.wait(timeout=30)
            deadline = time.time() + 30
            while time.time() < deadline:
                if not any(_pid_alive(p) for p in worker_pids):
                    break
                time.sleep(0.1)
            alive = [p for p in worker_pids if _pid_alive(p)]
            self.assertEqual(
                alive, [],
                "pool workers outlived their killed parent (orphans): pids=%s" % alive)
        finally:
            if proc.poll() is None:
                try:
                    proc.kill()
                    proc.wait(timeout=10)
                except Exception:
                    pass
            for pid in worker_pids:
                if _pid_alive(pid):
                    try:
                        os.kill(pid, getattr(signal, "SIGKILL", signal.SIGTERM))
                    except Exception:
                        pass


class TestReviewUI(unittest.TestCase):
    """Shared review UI (#204): the synced scripts/review_ui.py copy serves the
    convert profile (quality) on 127.0.0.1 and exports decisions.csv."""

    def test_convert_profile_serve_vote_export(self):
        import csv
        import importlib.util
        import threading
        import urllib.request
        tmp = tempfile.mkdtemp(prefix="convert_review_ui_")
        self.addCleanup(shutil.rmtree, tmp, True)

        def load(name, path):
            spec = importlib.util.spec_from_file_location(name, path)
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            return mod

        local = load("conv_review_ui", os.path.join(SCRIPTS, "review_ui.py"))
        repo = os.path.dirname(os.path.dirname(os.path.dirname(HERE)))
        canon = load("conv_review_ui_canon",
                     os.path.join(repo, "shared", "review_ui.py"))
        self.assertEqual(local.VERSION, canon.VERSION)
        self.assertEqual(local.PROFILE_LABELS["convert"].HEADER,
                         canon.PROFILE_LABELS["convert"].HEADER)
        for name in ("v1.mp4", "v2.mp4"):
            with open(os.path.join(tmp, name), "wb") as fh:
                fh.write(b"fake-" + name.encode())
        review = os.path.join(tmp, "review.csv")
        with open(review, "w", newline="", encoding="utf-8") as fh:
            w = csv.writer(fh)
            w.writerow(["id", "src", "class", "rule", "reason", "target",
                        "profile", "size", "duration", "planned_changes",
                        "planned_losses", "flags"])
            w.writerow(["3", os.path.join(tmp, "v1.mp4"), "review", "V2",
                        "data stream", "t.mp4", "compat", 10, 5.0,
                        "audio copy", "dropped tmcd", ""])
            w.writerow(["7", os.path.join(tmp, "v2.mp4"), "review", "V1",
                        "master", "t2.mp4", "hevc", 20, 6.0, "re-encode",
                        "lossy master", ""])
        labels = os.path.join(tmp, "labels.csv")
        prof, items = local.load_review(review)
        self.assertEqual((prof, len(items)), ("convert", 2))
        state = local.ReviewState(items, labels, prof,
                                  local.load_labels(labels))
        server = local.serve(state, 0)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        try:
            self.assertEqual(server.server_address[0], "127.0.0.1")
            base = "http://127.0.0.1:%d" % server.server_address[1]
            req = urllib.request.Request(
                base + "/api/vote_group",
                data=json.dumps({"group": "V2",
                                 "label": "approve"}).encode(),
                headers={"Content-Type": "application/json",
                         "X-Review-Token": server.token}, method="POST")
            with urllib.request.urlopen(req) as resp:
                self.assertEqual(resp.status, 200)
            out = os.path.join(tmp, "decisions.csv")
            n, hints = local.export_consumable("convert", review, labels, out)
            self.assertEqual(n, 1)
            with open(out, newline="", encoding="utf-8") as fh:
                rows = list(csv.DictReader(fh))
            self.assertEqual(rows[0]["id"], "3")
            self.assertTrue(any("drop-data-streams" in h for h in hints),
                            str(hints))
            req = urllib.request.Request(base + "/api/stop", data=b"{}",
                                         headers={"Content-Type":
                                                  "application/json",
                                                  "X-Review-Token":
                                                  server.token},
                                         method="POST")
            with urllib.request.urlopen(req):
                pass
            thread.join(timeout=10)
            self.assertFalse(thread.is_alive())
        finally:
            server.shutdown()
            thread.join(timeout=10)


if __name__ == "__main__":
    unittest.main(verbosity=2)
