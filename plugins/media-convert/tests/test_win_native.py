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
fix_stdio (no console crash on CJK paths), pool workers dying with a killed
parent (POOL-ORPHANS-WIN #445), undo refusing a locked owned temp and
completing after release (CONVERT-FFMPEG-ORPHAN #450), and no ffmpeg child
outliving a killed apply.py (--jobs 1 and --jobs 2, #450).
"""
import hashlib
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


def _process_table():
    """pid -> (ppid, name) of live processes (Windows Toolhelp32, POSIX ps)."""
    table = {}
    if os.name == "nt":
        try:
            import ctypes
            from ctypes import wintypes

            class PROCESSENTRY32W(ctypes.Structure):
                _fields_ = [
                    ("dwSize", wintypes.DWORD),
                    ("cntUsage", wintypes.DWORD),
                    ("th32ProcessID", wintypes.DWORD),
                    ("th32DefaultHeapID", ctypes.c_size_t),
                    ("th32ModuleID", wintypes.DWORD),
                    ("cntThreads", wintypes.DWORD),
                    ("th32ParentProcessID", wintypes.DWORD),
                    ("pcPriClassBase", ctypes.c_long),
                    ("dwFlags", wintypes.DWORD),
                    ("szExeFile", wintypes.WCHAR * 260),
                ]

            k32 = ctypes.windll.kernel32
            k32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
            k32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
            k32.Process32FirstW.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
            k32.Process32FirstW.restype = wintypes.BOOL
            k32.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
            k32.Process32NextW.restype = wintypes.BOOL
            k32.CloseHandle.argtypes = [wintypes.HANDLE]
            k32.CloseHandle.restype = wintypes.BOOL
            h = k32.CreateToolhelp32Snapshot(0x00000002, 0)  # TH32CS_SNAPPROCESS
            if h and h != ctypes.c_void_p(-1).value:
                try:
                    e = PROCESSENTRY32W()
                    e.dwSize = ctypes.sizeof(PROCESSENTRY32W)
                    ok = k32.Process32FirstW(h, ctypes.byref(e))
                    while ok:
                        table[int(e.th32ProcessID)] = (int(e.th32ParentProcessID),
                                                       str(e.szExeFile))
                        ok = k32.Process32NextW(h, ctypes.byref(e))
                finally:
                    k32.CloseHandle(h)
        except Exception:
            pass
        return table
    # /proc first: minimal containers (fedora/alpine images, #448-sibling
    # matrix run) have no ps/procps installed, so a ps-only table is empty
    # and TestEncoderOrphans cannot see the ffmpeg child.
    if os.path.isdir("/proc"):
        try:
            for name in os.listdir("/proc"):
                if not name.isdigit():
                    continue
                try:
                    with open("/proc/%s/stat" % name, encoding="utf-8",
                              errors="replace") as fh:
                        data = fh.read()
                    lp = data.rindex(")")
                    comm = data[data.index("(") + 1:lp]
                    rest = data[lp + 2:].split()
                    table[int(name)] = (int(rest[1]), comm)
                except (OSError, ValueError, IndexError):
                    continue
        except OSError:
            table = {}
        if table:
            return table
    try:
        p = subprocess.run(["ps", "-ax", "-o", "pid=,ppid=,comm="],
                           capture_output=True, text=True)
    except OSError:
        return table
    for line in p.stdout.splitlines():
        parts = line.strip().split(None, 2)
        if len(parts) < 2:
            continue
        try:
            pid, ppid = int(parts[0]), int(parts[1])
        except ValueError:
            continue
        table[pid] = (ppid, parts[2].strip() if len(parts) > 2 else "")
    return table


def _descendant_pids(table, root_pid):
    out = []
    for pid in table:
        cur, seen = pid, set()
        while cur in table and cur not in seen:
            seen.add(cur)
            ppid = table[cur][0]
            if ppid == root_pid:
                out.append(pid)
                break
            cur = ppid
    return out


def _ffmpeg_descendants(root_pid):
    table = _process_table()
    return [pid for pid in _descendant_pids(table, root_pid)
            if os.path.basename(table[pid][1]).lower().startswith("ffmpeg")]


def _stable_ffmpeg_descendants(root_pid, want, min_age=1.0, timeout=120):
    """ffmpeg descendants alive continuously for min_age seconds.

    apply.py runs short ffmpeg probes (`-encoders`, `-filters`) before the
    encode; requiring a live pid across polls filters those out so the kill
    lands while the real encoder child is running.
    """
    seen = {}
    deadline = time.time() + timeout
    while time.time() < deadline:
        now = time.monotonic()
        cur = set(_ffmpeg_descendants(root_pid))
        for pid in list(seen):
            if pid not in cur:
                del seen[pid]
        for pid in cur:
            seen.setdefault(pid, now)
        stable = sorted(p for p, t in seen.items() if now - t >= min_age)
        if len(stable) >= want:
            return stable
        time.sleep(0.1)
    return []


class TestUndoLockedTemp(unittest.TestCase):
    """CONVERT-FFMPEG-ORPHAN (#450): undo must not hide an owned temp it could
    not remove.

    On Windows an ffmpeg child still holding the temp open makes os.remove
    fail with PermissionError. The old _sweep_encode_tmps swallowed every
    OSError, journaled `undone` and never looked at that temp again. The fix
    refuses (exit 1), keeps the intention open, names the file and reason;
    after the lock is released a later undo removes it and exits 0.
    """

    UNDO = os.path.join(SCRIPTS, "undo.py")

    def _fixture(self, tmp, mode):
        lib = os.path.join(tmp, "lib_" + mode)
        os.makedirs(lib)
        plan_dir = os.path.join(tmp, "plan_" + mode)
        os.makedirs(plan_dir)
        rid = "c1" if mode == "replace" else "cb1"
        stem = "clip" if mode == "replace" else "bclip"
        src = os.path.join(lib, stem + ".mov")
        target = os.path.join(lib, stem + ".mp4")
        original = b"original-bytes-" * 50
        with open(src, "wb") as fh:
            fh.write(original)
        tmp_path = os.path.join(lib, ".%s.mcv-%s-0123456789abcdef.tmp.mp4" % (stem, rid))
        backup = os.path.join(lib, "media-convert-backup", stem + ".mov") if mode == "replace" else None
        rec = {"op": "convert", "id": rid, "src": src, "target": target, "rule": "E1",
               "class": "reencode", "mode": mode, "tool_versions": {},
               "backup": backup, "backup_root": os.path.dirname(backup) if backup else None,
               "status": "committing", "src_sha256": hashlib.sha256(original).hexdigest(),
               "subtitle_sidecars": [], "sidecar_paths": [], "tmp": tmp_path}
        with open(os.path.join(plan_dir, "journal.jsonl"), "w", encoding="utf-8") as fh:
            fh.write(json.dumps(rec) + "\n")
        return {"plan": plan_dir, "lib": lib, "src": src, "target": target,
                "tmp": tmp_path, "id": rid, "original": original}

    def _journal(self, plan_dir):
        with open(os.path.join(plan_dir, "journal.jsonl"), encoding="utf-8") as fh:
            return [json.loads(line) for line in fh if line.strip()]

    def _undone_journaled(self, plan_dir, rid):
        return any(r.get("op") == "undo" and r.get("id") == rid
                   and r.get("status") == "undone" for r in self._journal(plan_dir))

    def _run_undo(self, plan_dir):
        return subprocess.run([sys.executable, "-I", self.UNDO, plan_dir],
                              capture_output=True, text=True)

    def _assert_refused_and_open(self, f, r, tag):
        self.assertEqual(r.returncode, 1, "%s: undo must exit 1: %s" % (tag, r.stdout[-500:]))
        self.assertIn("[%s] refused" % f["id"], r.stdout, tag)
        self.assertIn(f["tmp"], r.stdout, "%s: refusal must name the temp" % tag)
        self.assertIn("still in use", r.stdout, tag)
        self.assertIn("wait for ffmpeg to finish and run undo again", r.stdout, tag)
        self.assertTrue(os.path.isfile(f["tmp"]), "%s: temp must still be there" % tag)
        recs = self._journal(f["plan"])
        self.assertTrue(any(r_.get("op") == "convert" and r_.get("id") == f["id"]
                            and r_.get("status") == "committing" for r_ in recs),
                        "%s: intention must stay open: %s" % (tag, recs))
        self.assertFalse(self._undone_journaled(f["plan"], f["id"]),
                         "%s: a failed sweep must not journal undone" % tag)

    def _assert_completed(self, f, r, tag):
        self.assertEqual(r.returncode, 0, "%s: later undo must exit 0: %s" % (tag, r.stdout[-500:]))
        self.assertFalse(os.path.exists(f["tmp"]), "%s: temp must be removed" % tag)
        with open(f["src"], "rb") as fh:
            self.assertEqual(fh.read(), f["original"], "%s: original intact" % tag)
        self.assertTrue(self._undone_journaled(f["plan"], f["id"]),
                        "%s: undo must be journaled" % tag)

    @unittest.skipUnless(os.name == "nt", "open-file delete lock is Windows-only")
    def test_open_temp_refused_then_completes(self):
        for mode in ("replace", "beside"):
            with self.subTest(mode=mode):
                tmp = os.path.realpath(tempfile.mkdtemp(prefix="convert_undo_lock_"))
                self.addCleanup(shutil.rmtree, tmp, True)
                f = self._fixture(tmp, mode)
                handle = open(f["tmp"], "wb")
                handle.write(b"partial-encode")
                handle.flush()
                try:
                    r = self._run_undo(f["plan"])
                    self._assert_refused_and_open(f, r, "open/%s" % mode)
                finally:
                    handle.close()
                r = self._run_undo(f["plan"])
                self._assert_completed(f, r, "open/%s" % mode)

    def test_simulated_removal_failure_refused_then_completes(self):
        for mode in ("replace", "beside"):
            with self.subTest(mode=mode):
                tmp = os.path.realpath(tempfile.mkdtemp(prefix="convert_undo_sim_"))
                self.addCleanup(shutil.rmtree, tmp, True)
                f = self._fixture(tmp, mode)
                with open(f["tmp"], "wb") as fh:
                    fh.write(b"partial-encode")
                code = (
                    "import os, sys\n"
                    "sys.path.insert(0, %r)\n"
                    "import undo\n"
                    "locked = %r\n"
                    "real_remove = os.remove\n"
                    "def fake_remove(path, *a, **k):\n"
                    "    if os.path.normcase(os.path.abspath(path)) == os.path.normcase(os.path.abspath(locked)):\n"
                    "        raise PermissionError(13, 'Permission denied', locked)\n"
                    "    return real_remove(path, *a, **k)\n"
                    "os.remove = fake_remove\n"
                    "sys.exit(undo.main([%r]))\n"
                ) % (SCRIPTS, f["tmp"], f["plan"])
                r = subprocess.run([sys.executable, "-I", "-c", code],
                                   capture_output=True, text=True)
                self._assert_refused_and_open(f, r, "simulated/%s" % mode)
                r = self._run_undo(f["plan"])
                self._assert_completed(f, r, "simulated/%s" % mode)

    def test_temp_already_gone_still_succeeds(self):
        for mode in ("replace", "beside"):
            with self.subTest(mode=mode):
                tmp = os.path.realpath(tempfile.mkdtemp(prefix="convert_undo_gone_"))
                self.addCleanup(shutil.rmtree, tmp, True)
                f = self._fixture(tmp, mode)
                r = self._run_undo(f["plan"])
                self.assertEqual(r.returncode, 0, "%s: %s" % (mode, r.stdout[-500:]))
                self.assertIn("[%s] undone" % f["id"], r.stdout)
                self.assertFalse(os.path.exists(f["tmp"]))
                with open(f["src"], "rb") as fh:
                    self.assertEqual(fh.read(), f["original"])
                self.assertTrue(self._undone_journaled(f["plan"], f["id"]))


class TestEncoderOrphans(unittest.TestCase):
    """CONVERT-FFMPEG-ORPHAN (#450): after the parent apply.py is killed
    mid-encode, no ffmpeg child may stay alive (--jobs 1 serial + --jobs 2
    pool). Fail-before: the old apply.py has no Job Object, no PDEATHSIG and
    the worker watchdog exits without killing its encoder, so ffmpeg keeps
    writing the temp for the whole encode.

    Windows-native covers the Job Object (kill-on-close) for both paths;
    Linux covers the serial PR_SET_PDEATHSIG and the worker watchdog;
    macOS covers --jobs 2 through the worker watchdog (no PDEATHSIG).
    """

    def _make_lib(self, tmp, n):
        lib = os.path.join(tmp, "lib")
        os.makedirs(lib)
        for i in range(n):
            path = os.path.join(lib, "c%d.mov" % i)
            p = subprocess.run(
                ["ffmpeg", "-nostdin", "-hide_banner", "-v", "error", "-y",
                 "-f", "lavfi", "-i", "testsrc2=s=1280x720:r=10:d=80",
                 "-f", "lavfi", "-i", "sine=d=80",
                 "-c:v", "mpeg4", "-q:v", "2", "-c:a", "aac", path],
                capture_output=True, text=True)
            self.assertEqual(p.returncode, 0, "fixture ffmpeg failed: " + p.stderr[-500:])
            subprocess.run(
                ["exiftool", "-q", "-overwrite_original",
                 "-Keys:Make=TestMake", "-Keys:Model=TestModel",
                 "-Keys:GPSCoordinates=10.5, 20.25, 30",
                 "-Keys:CreationDate=2001:02:03 04:05:06+01:00",
                 "-XMP-dc:Description=synthetic", path],
                capture_output=True, text=True)
            os.utime(path, (981173106, 981173106))
        pd = os.path.join(tmp, "plan")
        p = subprocess.run([sys.executable, "-I", os.path.join(SCRIPTS, "scan.py"),
                            lib, "--out", pd], capture_output=True, text=True)
        self.assertEqual(p.returncode, 0, "scan failed: " + p.stderr[-1000:])
        with open(os.path.join(pd, "plan.json"), encoding="utf-8") as fh:
            plan = json.load(fh)
        ids = [it["id"] for it in plan["items"] if it["class"] in ("remux", "reencode")]
        self.assertGreaterEqual(len(ids), n, "fixture not runnable: %s" % ids)
        return pd, lib

    def _run_case(self, jobs):
        tmp = os.path.realpath(tempfile.mkdtemp(prefix="convert_enc_orphan_"))
        self.addCleanup(shutil.rmtree, tmp, True)
        pd, lib = self._make_lib(tmp, jobs)
        log_path = os.path.join(tmp, "apply.log")
        proc = None
        recorded = []
        try:
            with open(log_path, "wb") as lf:
                proc = subprocess.Popen(
                    [sys.executable, "-I", os.path.join(SCRIPTS, "apply.py"),
                     pd, "--apply", "--jobs", str(jobs)],
                    stdout=lf, stderr=subprocess.STDOUT)
            # Tool-version probes run before the item temps exist; waiting for
            # an .mcv tmp plus a stable ffmpeg excludes those short probes.
            deadline = time.time() + 120
            while time.time() < deadline and proc.poll() is None:
                try:
                    if any(".mcv-" in f and f.endswith(".tmp.mp4")
                           for f in os.listdir(lib)):
                        break
                except OSError:
                    pass
                time.sleep(0.05)
            ff_pids = _stable_ffmpeg_descendants(proc.pid, jobs)
            with open(log_path, encoding="utf-8", errors="replace") as fh:
                log_text = fh.read()
            self.assertIsNone(proc.poll(),
                              "apply.py exited before the kill (rc=%s):\n%s"
                              % (proc.returncode, log_text[-2000:]))
            self.assertEqual(len(ff_pids), jobs,
                             "expected %d live ffmpeg child(ren) mid-encode, got %s:\n%s"
                             % (jobs, ff_pids, log_text[-2000:]))
            table = _process_table()
            recorded = sorted(set(ff_pids) | set(_descendant_pids(table, proc.pid)))
            proc.kill()  # SIGKILL on POSIX, TerminateProcess on Windows: parent only
            proc.wait(timeout=30)
            deadline = time.time() + 6
            while time.time() < deadline:
                alive = [p for p in ff_pids if _pid_alive(p)]
                if not alive:
                    break
                time.sleep(0.1)
            alive = [p for p in ff_pids if _pid_alive(p)]
            self.assertEqual(alive, [],
                             "ffmpeg child(ren) still alive 6 s after the killed "
                             "apply.py (jobs=%d): pids=%s" % (jobs, alive))
        finally:
            if proc is not None and proc.poll() is None:
                try:
                    proc.kill()
                    proc.wait(timeout=10)
                except Exception:
                    pass
            for pid in recorded:
                if _pid_alive(pid):
                    try:
                        os.kill(pid, getattr(signal, "SIGKILL", signal.SIGTERM))
                    except Exception:
                        pass

    def test_ffmpeg_dies_with_killed_parent_jobs_1(self):
        if sys.platform == "darwin":
            self.skipTest("macOS has no PR_SET_PDEATHSIG; serial --jobs 1 parent "
                          "SIGKILL cannot be observed by the child (Windows Job "
                          "Object and Linux PDEATHSIG cover this path)")
        self._run_case(1)

    def test_ffmpeg_dies_with_killed_parent_jobs_2(self):
        self._run_case(2)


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
