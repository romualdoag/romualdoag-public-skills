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
for the spawn path used on Windows) and a real ProcessPoolExecutor round-trip.
"""
import json
import os
import pickle
import shutil
import subprocess
import sys
import tempfile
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
import json, sys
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
    # Windows resolves exiftool via PATHEXT (.bat), never a bare extensionless file.
    with open(os.path.join(bindir, "exiftool.bat"), "w", encoding="utf-8") as fh:
        fh.write('@py -I "%s" %%*\n' % fake_py)
    return bindir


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
        cls.env = dict(os.environ)
        cls.env["PATH"] = cls.bindir + os.pathsep + cls.env.get("PATH", "")

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def test_exiftool_json_utf8(self):
        """exiftool -j is UTF-8: CJK SourceFile keys must survive the decode."""
        lib = os.path.join(self.tmp, "lib1")
        os.makedirs(lib)
        names = ["日本語-foto.jpg", "ação-na-serra.jpg"]
        for n in names:
            with open(os.path.join(lib, n), "wb") as fh:
                fh.write(os.urandom(4096))
        code = ("import json, os, sys; sys.path.insert(0, %r); "
                "import medialib as ml; "
                "out = ml.exiftool_json([os.path.join(%r, n) for n in %r]); "
                "print(json.dumps(sorted(out), ensure_ascii=False))" % (SCRIPTS, lib, names))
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
                "print(json.dumps(sc.tool_versions(), ensure_ascii=False))" % SCRIPTS)
        r = child(code, self.env)
        self.assertEqual(r.returncode, 0, "tool_versions crashed:\n" + r.stderr[-2000:])
        self.assertEqual(json.loads(r.stdout)["exiftool"], "13.68 José")

    def test_scan_exact_only_cjk_end_to_end(self):
        """scan --exact-only over CJK names: plan/csv/summary land WITH metadata."""
        lib = os.path.join(self.tmp, "lib2")
        os.makedirs(lib)
        payload = os.urandom(65536)
        names = ["日本語-foto.jpg", "日本語-foto-copia.jpg"]
        for n in names:
            with open(os.path.join(lib, n), "wb") as fh:
                fh.write(payload)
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


if __name__ == "__main__":
    unittest.main(verbosity=2)
