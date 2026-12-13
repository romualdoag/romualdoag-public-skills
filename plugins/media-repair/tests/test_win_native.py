#!/usr/bin/env python3
"""Native-Windows holes in media-repair (no Git Bash/WSL): fail-before gates.

Run: python3 -I plugins/media-repair/tests/test_win_native.py.

Each functional test FAILS on the pre-fix code and passes after, on any OS.
Children start in the host locale (file names exact) and drop only LC_CTYPE
to "C" when the host locale is UTF-8, reproducing what a native Windows code
page does to an unpinned byte decode. On real native Windows the setlocale is
skipped and the true code page does the job. No real media tools needed: fake
ffprobe/ffmpeg stand-ins make diagnose reach OK on a synthetic valid PNG, so
the suite is hermetic and fast.

Covers: diagnose.run UTF-8 pin (ffprobe JSON is always UTF-8), diagnose +
replace_original + png_fix_crc console safety on CJK paths (_fix_stdio), and
replace-log.jsonl UTF-8 pin (CJK record must land intact, not crash the run).
"""
import hashlib
import json
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
import zlib

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPTS = os.path.join(os.path.dirname(HERE), "skills", "media-repair", "scripts")
sys.path.insert(0, SCRIPTS)

SIM_PRELUDE = (
    "import locale; "
    "loc = locale.getpreferredencoding(False).lower().replace('-', ''); "
    "fs = __import__('sys').getfilesystemencoding().lower().replace('-', ''); "
    "sim = (loc == 'utf8' and fs == 'utf8'); "
    "locale.setlocale(locale.LC_ALL, 'C') if sim else None; "
)

FAKE_FFPROBE = r'''
import json, sys
sys.stdout.buffer.write(json.dumps({
    "streams": [{"index": 0, "codec_type": "video", "codec_name": "png",
                 "width": 8, "height": 8}],
    "format": {"format_name": "png", "duration": "1.0"}}).encode("utf-8"))
'''

FAKE_FFMPEG = r'''
import sys
sys.exit(0)
'''


def write_png(path, rgb):
    def chunk(ctype, data):
        return struct.pack(">I", len(data)) + ctype + data + struct.pack(
            ">I", zlib.crc32(ctype + data) & 0xFFFFFFFF)
    raw = b"".join(b"\x00" + bytes(rgb) * 8 for _ in range(8))
    with open(path, "wb") as fh:
        fh.write(b"\x89PNG\r\n\x1a\n")
        fh.write(chunk(b"IHDR", struct.pack(">IIBBBBB", 8, 8, 8, 2, 0, 0, 0)))
        fh.write(chunk(b"IDAT", zlib.compress(raw)))
        fh.write(chunk(b"IEND", b""))


def make_fake_bin(tmp):
    bindir = os.path.join(tmp, "fakebin")
    os.makedirs(bindir)
    for name, body in (("ffprobe", FAKE_FFPROBE), ("ffmpeg", FAKE_FFMPEG)):
        mod = os.path.join(bindir, "fake_%s.py" % name)
        with open(mod, "w", encoding="utf-8") as fh:
            fh.write(body)
        shim = os.path.join(bindir, name)
        with open(shim, "w", encoding="utf-8") as fh:
            fh.write("#!/usr/bin/env python3\nimport runpy, sys\n"
                     "sys.argv = [%r] + sys.argv[1:]\n"
                     "runpy.run_path(%r, run_name='__main__')\n" % (name, mod))
        os.chmod(shim, 0o755)
        with open(os.path.join(bindir, name + ".bat"), "w", encoding="utf-8") as fh:
            fh.write('@py -I "%s" %%*\n' % mod)
    return bindir


def child(code, env, *args):
    return subprocess.run([sys.executable, "-I", "-c", SIM_PRELUDE + code] + list(args),
                          capture_output=True, text=True, env=env, timeout=300)


def child_script(env, script, *args, cp1252=False):
    """Run one of the real skill scripts with a simulated code page for decoding."""
    pre = SIM_PRELUDE
    if cp1252:
        pre += ("import sys; sys.stdout.reconfigure(encoding='cp1252', errors='strict'); "
                "sys.stderr.reconfigure(encoding='cp1252', errors='strict'); ")
    code = (pre + "import runpy, sys; sys.argv = [%r] + sys.argv[1:]; "
            "runpy.run_path(%r, run_name='__main__')"
            % (os.path.basename(script), os.path.join(SCRIPTS, script)))
    return subprocess.run([sys.executable, "-I", "-c", code] + list(args),
                          capture_output=True, text=True, env=env, timeout=300)


class WinNative(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = os.path.realpath(tempfile.mkdtemp(prefix="repair_winnative_"))
        cls.env = dict(os.environ)
        # Windows CreateProcess never runs the .bat fakes without a shell, so
        # on native Windows the REAL tools (present in CI) are used; elsewhere
        # the hermetic fakes below drive the suite.
        if os.name != "nt":
            cls.env["PATH"] = make_fake_bin(cls.tmp) + os.pathsep + cls.env.get("PATH", "")
        elif not shutil.which("ffprobe") or not shutil.which("ffmpeg"):
            raise unittest.SkipTest("native Windows needs real ffprobe/ffmpeg")
        lib = os.path.join(cls.tmp, "lib")
        os.makedirs(lib)
        cls.orig = os.path.join(lib, "日本語-original.png")
        cls.fixed = os.path.join(lib, "日本語-fixed.png")
        write_png(cls.orig, (200, 30, 30))
        write_png(cls.fixed, (30, 200, 30))

    def test_diagnose_run_decodes_utf8(self):
        """diagnose.run must decode tool output as UTF-8, not mojibake it."""
        code = ("import sys; sys.path.insert(0, %r); "
                "from diagnose import run; "
                "rc, out, _ = run([sys.executable, '-c', %r]); "
                # ASCII-safe printing: assert on decoded text, never on the
                # child's own stdout encoding (cp1252 pipe under Git Bash).
                "import json; print(json.dumps({'rc': rc, 'out': out}))"
                % (SCRIPTS, "import sys; sys.stdout.buffer.write('ação 日本語'.encode('utf-8'))"))
        r = child(code, self.env)
        self.assertEqual(r.returncode, 0, "child crashed:\n" + r.stderr[-2000:])
        got = json.loads(r.stdout)
        self.assertIn("ação 日本語", got["out"],
                      "tool output mojibaked by the locale decode: %r" % got["out"][-200:])

    def test_diagnose_main_cjk_to_cp1252_console(self):
        """diagnose of a CJK path to a strict cp1252 console: no traceback, OK."""
        r = child_script(self.env, "diagnose.py", self.orig, cp1252=True)
        self.assertEqual(r.returncode, 0,
                         "diagnose crashed on a CJK path:\n" + r.stderr[-2000:])
        self.assertIn("VERDICT: OK", r.stdout)

    def test_replace_original_cjk_end_to_end(self):
        """replace_original on CJK names: REPLACED + intact UTF-8 log line."""
        with open(self.orig, "rb") as fh:
            digest = hashlib.sha256(fh.read()).hexdigest()
        r = child_script(self.env, "replace_original.py",
                         self.orig, self.fixed, "--expect-sha256", digest)
        self.assertEqual(r.returncode, 0,
                         "replace_original failed:\n" + (r.stderr or r.stdout)[-3000:])
        self.assertIn("REPLACED", r.stdout)
        log = os.path.join(os.path.dirname(self.orig),
                            "media-repair-backup", "replace-log.jsonl")
        with open(log, encoding="utf-8") as fh:
            rec = json.loads(fh.read().strip().splitlines()[-1])
        self.assertEqual(rec["original"], self.orig)
        self.assertEqual(rec["fixed"], self.fixed)

    def test_png_fix_crc_cjk_to_cp1252_console(self):
        """png_fix_crc of a CJK path to a strict cp1252 console: no traceback."""
        bad = os.path.join(self.tmp, "lib", "日本語-bad.png")
        with open(self.orig, "rb") as fh:
            data = bytearray(fh.read())
        data[-8:-4] = b"\x00\x00\x00\x00"  # wreck the IEND CRC only
        with open(bad, "wb") as fh:
            fh.write(bytes(data))
        dst = os.path.join(self.tmp, "lib", "日本語-rewrote.png")
        r = child_script(self.env, "png_fix_crc.py", bad, dst, cp1252=True)
        self.assertEqual(r.returncode, 0,
                         "png_fix_crc crashed on a CJK path:\n" + r.stderr[-2000:])
        self.assertTrue(os.path.isfile(dst))


if __name__ == "__main__":
    unittest.main(verbosity=2)
