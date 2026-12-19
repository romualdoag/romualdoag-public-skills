#!/usr/bin/env python3
"""Native-Windows holes in media-dedup (no Git Bash/WSL): fail-before gates.

Run: python3 -I plugins/media-dedup/tests/test_win_native.py
(or via plugins/media-dedup/tests/run_tests.py part 1).

Each functional test FAILS on the pre-fix code and passes after, on any OS.
The trick: the child starts in the host locale (file names exact - on Windows
the fs encoding is always UTF-8) and then drops only LC_CTYPE to "C" when the
host locale is UTF-8. That reproduces exactly what a native Windows code page
does to an unpinned byte decode, without touching file-name handling. On a
real native Windows box the setlocale is skipped and the true code page does
the job. No real media tools needed: a fake exiftool answers -ver/-j with
UTF-8 JSON, so the suite is hermetic and fast.

Covers: shared exiftool_json UTF-8 pin (CJK SourceFile keys + capture dates
surviving the decode), tool_versions under a hostile locale, summary.txt
encoding, fix_stdio (no console crash on CJK paths), worker picklability (gate
for the spawn path used on Windows), a real ProcessPoolExecutor round-trip and
pool workers dying with a killed parent (POOL-ORPHANS-WIN #445).
"""
import json
import os
import pickle
import shutil
import signal
import struct
import subprocess
import sys
import tempfile
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPTS = os.path.join(os.path.dirname(HERE), "skills", "media-dedup", "scripts")
sys.path.insert(0, SCRIPTS)

# Only the decode is simulated: when the host already speaks UTF-8, drop
# LC_CTYPE to C inside the child (fs encoding stays UTF-8, names stay exact).
SIM_PRELUDE = (
    "import locale; "
    "loc = locale.getpreferredencoding(False).lower().replace('-', ''); "
    "fs = __import__('sys').getfilesystemencoding().lower().replace('-', ''); "
    "sim = (loc == 'utf8' and fs == 'utf8'); "
    "locale.setlocale(locale.LC_ALL, 'C') if sim else None; "
)

FAKE_EXIFTOOL = r'''
import json, os, sys
argv = sys.argv[1:]
if "-ver" in argv:
    # a non-ASCII build tag: real ffmpeg -version banners echo the build path,
    # which on Windows often holds an accent (C:\Users\José\...). ASCII-only
    # fakes would never exercise the locale decode.
    sys.stdout.buffer.write("13.68 José\n".encode("utf-8"))
    sys.exit(0)
paths = []
if "-@" in argv:
    with open(argv[argv.index("-@") + 1], encoding="utf-8") as fh:
        paths = [ln.rstrip("\n") for ln in fh if ln.strip()]
else:
    # SEC-CORE-01 (#390): paths arrive as direct argv entries now; keep only
    # real files (options such as -charset/-api also take non-dash values).
    paths = [a for a in argv if not a.startswith("-") and os.path.exists(a)]
rows = [{"SourceFile": p, "File:FileType": "JPEG",
         "EXIF:ImageWidth": 64, "EXIF:ImageHeight": 48,
         "ExifIFD:DateTimeOriginal": "2023:05:06 07:08:09",
         "Composite:ImageSize": "64x48"} for p in paths]
sys.stdout.buffer.write(json.dumps(rows, ensure_ascii=False).encode("utf-8"))
'''


def make_fake_bin(tmp):
    bindir = os.path.join(tmp, "fakebin")
    os.makedirs(bindir)
    fake_py = os.path.join(bindir, "fake_exiftool.py")
    with open(fake_py, "w", encoding="utf-8") as fh:
        fh.write(FAKE_EXIFTOOL)
    shim = os.path.join(bindir, "exiftool")
    with open(shim, "w", encoding="utf-8") as fh:
        fh.write("#!/usr/bin/env python3\nimport runpy, sys\n"
                 "sys.argv = ['exiftool'] + sys.argv[1:]\n"
                 "runpy.run_path(%r, run_name='__main__')\n" % fake_py)
    os.chmod(shim, 0o755)
    # NOTE: a .bat twin is shipped for documentation, but Windows CreateProcess
    # never runs .bat without a shell, so subprocess(["exiftool", ...]) skips it
    # and finds the real tool. On native Windows the tests below therefore use
    # the REAL exiftool (present in CI) instead of the fake.
    with open(os.path.join(bindir, "exiftool.bat"), "w", encoding="utf-8") as fh:
        fh.write('@py -I "%s" %%*\n' % fake_py)
    return bindir


def write_jpeg(path, dto=b"2023:05:06 07:08:09\x00"):
    """Minimal valid JPEG (SOI/APP0/APP1-Exif/DQT/SOF0 64x48/DHT/SOS/EOI).

    The EXIF DateTimeOriginal is baked in at generation time (pure python):
    stamping it afterwards via `exiftool -overwrite_original FILE` fails on
    native Windows when FILE holds non-ASCII (the Perl CLI cannot take that
    argv without `-charset filename=utf8`), while READING the same name through
    `exiftool_json` (direct argv + `-charset filename=utf8` since #390) works
    everywhere. exiftool reads FileType + dimensions +
    the date below on every platform."""
    assert len(dto) == 20
    tiff = bytearray(b"II*\x00" + struct.pack("<I", 8))
    exif_ifd_off = 8 + 2 + 12 + 4
    str_off = exif_ifd_off + 2 + 12 + 4
    tiff += struct.pack("<H", 1)
    tiff += struct.pack("<HHI", 0x8769, 4, 1) + struct.pack("<I", exif_ifd_off)
    tiff += struct.pack("<I", 0)
    tiff += struct.pack("<H", 1)
    tiff += struct.pack("<HHI", 0x9003, 2, 20) + struct.pack("<I", str_off)
    tiff += struct.pack("<I", 0)
    tiff += dto
    app1 = b"Exif\x00\x00" + bytes(tiff)

    def chunk(marker, payload):
        return b"\xff" + marker + struct.pack(">H", len(payload) + 2) + payload
    out = bytearray(b"\xff\xd8")
    out += chunk(b"\xe0", b"JFIF\x00\x01\x02\x00\x00\x01\x00\x01\x00\x00")
    out += chunk(b"\xe1", app1)
    out += chunk(b"\xdb", b"\x00" + bytes(range(64)))
    sof0 = struct.pack(">BHHB", 8, 48, 64, 3)
    for cid, samp in ((1, 0x22), (2, 0x11), (3, 0x11)):
        sof0 += struct.pack(">BBB", cid, samp, 0)
    out += chunk(b"\xc0", sof0)
    out += chunk(b"\xc4", b"\x00" * 29)
    out += chunk(b"\xda", b"\x03\x01\x00\x02\x11\x03\x11\x00\x3f\x00") + b"\xd2\xcf\x20"
    out += b"\xff\xd9"
    with open(path, "wb") as fh:
        fh.write(bytes(out))


def child(code, env, cjk_args=()):
    """Run -c code in a child that simulates the Windows code page for decoding."""
    return subprocess.run([sys.executable, "-I", "-c", SIM_PRELUDE + code] + list(cjk_args),
                          capture_output=True, text=True, env=env, timeout=300)


def child_scan(env, *args):
    """Run the real scan.py with a simulated Windows code page for decoding."""
    code = (SIM_PRELUDE + "import runpy, sys; sys.argv = ['scan.py'] + sys.argv[1:]; "
            "runpy.run_path(%r, run_name='__main__')" % os.path.join(SCRIPTS, "scan.py"))
    return subprocess.run([sys.executable, "-I", "-c", code] + list(args),
                          capture_output=True, text=True, env=env, timeout=600)


class WinNative(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = os.path.realpath(tempfile.mkdtemp(prefix="dedup_winnative_"))
        cls.bindir = make_fake_bin(cls.tmp)
        # On native Windows the fake cannot run (CreateProcess skips .bat),
        # so the tests use the REAL exiftool there (present in CI); elsewhere
        # the hermetic fake drives the fail-before simulation.
        cls.use_fake = os.name != "nt"
        cls.env = dict(os.environ)
        if cls.use_fake:
            cls.env["PATH"] = cls.bindir + os.pathsep + cls.env.get("PATH", "")
        elif not shutil.which("exiftool"):
            raise unittest.SkipTest("native Windows needs a real exiftool")

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def _fixture_jpegs(self, lib, names):
        """Byte-identical valid JPEG twins (capture date baked in at
        generation, so no exiftool write round-trip is needed)."""
        first = os.path.join(lib, names[0])
        write_jpeg(first)
        for n in names[1:]:
            shutil.copy2(first, os.path.join(lib, n))

    def test_exiftool_json_utf8(self):
        """exiftool -j is UTF-8: CJK SourceFile keys must survive the decode."""
        lib = os.path.join(self.tmp, "lib1")
        os.makedirs(lib)
        names = ["日本語-foto.jpg", "ação-na-serra.jpg"]
        if self.use_fake:
            for n in names:
                with open(os.path.join(lib, n), "wb") as fh:
                    fh.write(os.urandom(4096))
        else:
            self._fixture_jpegs(lib, names)
        code = ("import json, os, sys; sys.path.insert(0, %r); "
                "import medialib as ml; "
                # ASCII-safe printing: the test asserts on decoded keys, it must
                # not depend on the child's own stdout encoding (cp1252 pipe).
                "out = ml.exiftool_json([os.path.join(%r, n) for n in %r]); "
                "print(json.dumps(sorted(out)))" % (SCRIPTS, lib, names))
        r = child(code, self.env)
        self.assertEqual(r.returncode, 0,
                         "exiftool_json crashed under simulation:\n" + r.stderr[-2000:])
        got = json.loads(r.stdout)
        self.assertEqual([os.path.basename(p) for p in got], sorted(names),
                         "CJK SourceFile keys mojibaked by the locale decode:\n" + r.stdout[-500:])

    def test_tool_versions_under_hostile_locale(self):
        """version banners (often non-ASCII build paths) must decode, not degrade."""
        code = ("import sys; sys.path.insert(0, %r); "
                "import scan as sc; import json; "
                "print(json.dumps(sc.tool_versions()))" % SCRIPTS)
        r = child(code, self.env)
        self.assertEqual(r.returncode, 0, "tool_versions crashed:\n" + r.stderr[-2000:])
        if self.use_fake:
            self.assertEqual(json.loads(r.stdout)["exiftool"], "13.68 José")
        else:
            # real tool: must report a version, never missing/unknown/crash.
            ver = json.loads(r.stdout)["exiftool"]
            self.assertTrue(ver and ver not in ("missing", "unknown"), ver)

    def test_scan_exact_only_cjk_end_to_end(self):
        """scan --exact-only over CJK names: plan/csv/summary land WITH metadata."""
        lib = os.path.join(self.tmp, "lib2")
        os.makedirs(lib)
        names = ["日本語-foto.jpg", "日本語-foto-copia.jpg"]
        if self.use_fake:
            payload = os.urandom(65536)
            for n in names:
                with open(os.path.join(lib, n), "wb") as fh:
                    fh.write(payload)
        else:
            self._fixture_jpegs(lib, names)
        out = os.path.join(self.tmp, "plan2")
        r = child_scan(self.env, lib, "--out", out, "--min-age", "0",
                       "--workers", "1", "--cache", "", "--exact-only", "--no-thumbs")
        self.assertEqual(r.returncode, 0, "scan failed:\n" + r.stderr[-3000:])
        with open(os.path.join(out, "plan.json"), encoding="utf-8") as fh:
            plan = json.load(fh)
        self.assertEqual(len(plan["groups"]), 1, "expected one exact group")
        self.assertEqual(plan["groups"][0]["tier"], "exact")
        # fail-before: the fake exiftool reports a capture date per file; with an
        # unpinned (locale) decode the SourceFile keys mojibake, the rows miss,
        # and every dto below is empty.
        dtos = [m.get("dto") for g in plan["groups"] for m in g["members"]]
        self.assertTrue(all(d and d.startswith("2023-05-06") for d in dtos),
                        "capture dates lost (exiftool rows missed their files): %r" % dtos)
        with open(os.path.join(out, "report.csv"), encoding="utf-8") as fh:
            self.assertIn("日本語-foto", fh.read())
        with open(os.path.join(out, "summary.txt"), encoding="utf-8") as fh:
            self.assertIn("duplicate groups: 1", fh.read())

    def test_fix_stdio_survives_cp1252_console(self):
        """printing a CJK path to a strict cp1252 stdout must not raise."""
        code = ("import sys; sys.path.insert(0, %r); "
                "sys.stdout.reconfigure(encoding='cp1252', errors='strict'); "
                "import medialib as ml; ml.fix_stdio(); "
                "print('quarantine 日本の写真.jpg -> ok')" % SCRIPTS)
        r = child(code, self.env)
        self.assertEqual(r.returncode, 0,
                         "print to cp1252 stdout raised:\n" + r.stderr[-2000:])

    def test_workers_are_spawn_safe_picklable(self):
        """module-level workers of plain data (the Windows spawn contract)."""
        import scan as sc
        for fn in (sc._feat_task, sc._img_verify_task, sc._audio_task, sc._vid_verify_task):
            pickle.dumps(fn)

    def test_process_pool_roundtrip(self):
        """a real ProcessPoolExecutor round-trip (spawn on native Windows)."""
        import scan as sc
        pool = sc._Pool(2)
        try:
            self.assertEqual(pool.map(_ok_task, ["a", "b"]), ["ok:a", "ok:b"])
        finally:
            pool.shutdown()


def _ok_task(t):
    """Top-level so spawn children can import it (same contract as scan workers)."""
    return "ok:" + t


POOL_ORPHAN_PARENT = r'''
import os
import sys
import time
SCRIPTS = __SCRIPTS__
sys.path.insert(0, SCRIPTS)
import scan as pool_mod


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
    second. Uses scan.py's real _pool factory so the initializer wiring is
    what is under test.
    """

    def test_workers_die_when_parent_is_killed(self):
        tmp = os.path.realpath(tempfile.mkdtemp(prefix="dedup_pool_orphans_"))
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
    dedup profile (keeper) on 127.0.0.1 and exports keep.csv."""

    def test_dedup_profile_serve_vote_export(self):
        import csv
        import importlib.util
        import threading
        import urllib.request
        tmp = tempfile.mkdtemp(prefix="dedup_review_ui_")
        self.addCleanup(shutil.rmtree, tmp, True)

        def load(name, path):
            spec = importlib.util.spec_from_file_location(name, path)
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            return mod

        local = load("dedup_review_ui", os.path.join(SCRIPTS, "review_ui.py"))
        repo = os.path.dirname(os.path.dirname(os.path.dirname(HERE)))
        canon = load("dedup_review_ui_canon",
                     os.path.join(repo, "shared", "review_ui.py"))
        self.assertEqual(local.VERSION, canon.VERSION)
        self.assertEqual(local.PROFILE_LABELS["dedup"].HEADER,
                         canon.PROFILE_LABELS["dedup"].HEADER)
        for name in ("k.jpg", "q.jpg"):
            with open(os.path.join(tmp, name), "wb") as fh:
                fh.write(b"fake-" + name.encode())
        report = os.path.join(tmp, "report.csv")
        with open(report, "w", newline="", encoding="utf-8") as fh:
            w = csv.writer(fh)
            w.writerow(["group", "tier", "action", "path", "resolution",
                        "size_bytes", "duration", "codec", "capture_date",
                        "gps", "reason", "evidence", "risk", "series"])
            w.writerow(["1", "same", "KEEP", os.path.join(tmp, "k.jpg"),
                        "4032x3024", 100, "", "jpeg", "2020:01:01", "",
                        "keeper", "", "", ""])
            w.writerow(["1", "same", "quarantine", os.path.join(tmp, "q.jpg"),
                        "1600x1200", 50, "", "jpeg", "", "", "fewer pixels",
                        "", "", ""])
        labels = os.path.join(tmp, "labels.csv")
        prof, items = local.load_review(report)
        self.assertEqual(prof, "dedup")
        self.assertEqual([os.path.basename(i["path"]) for i in items], ["q.jpg"])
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
                base + "/api/vote",
                data=json.dumps({"index": 0, "label": "reject"}).encode(),
                headers={"Content-Type": "application/json",
                         "X-Review-Token": server.token}, method="POST")
            with urllib.request.urlopen(req) as resp:
                self.assertEqual(resp.status, 200)
            out = os.path.join(tmp, "keep.csv")
            n, _hints = local.export_consumable("dedup", report, labels, out)
            self.assertEqual(n, 1)
            with open(out, newline="", encoding="utf-8") as fh:
                rows = list(csv.DictReader(fh))
            self.assertEqual(rows[0]["path"], os.path.join(tmp, "q.jpg"))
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
