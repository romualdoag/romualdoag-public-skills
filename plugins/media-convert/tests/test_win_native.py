#!/usr/bin/env python3
"""Native-Windows holes in media-convert (no Git Bash/WSL): fail-before gates.

Run: python3 -I plugins/media-convert/tests/test_win_native.py.

Each functional test FAILS on the pre-fix code and passes after, on any OS.
Children start in the host locale (file names exact) and drop only LC_CTYPE
to "C" when the host locale is UTF-8, reproducing what a native Windows code
page does to an unpinned byte decode. On real native Windows the setlocale is
skipped and the true code page does the job.

Covers: scan.run/apply.run UTF-8 pin (ffprobe -of json and exiftool -j always
emit UTF-8; a locale decode mojibakes non-ASCII tags into false parity diffs)
and fix_stdio (no console crash on CJK paths).
"""
import json
import os
import subprocess
import sys
import tempfile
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


if __name__ == "__main__":
    unittest.main(verbosity=2)
