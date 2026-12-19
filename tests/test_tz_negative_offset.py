#!/usr/bin/env python3
"""SMALL-GAPS-1219 (#419): negative fixed UTC offsets as separate --tz argv.

`--tz -03:00` is a valid fixed offset (`ml.tzinfo` accepts -HH:MM), but
argparse on Python 3.9-3.13 treats `-03:00` as an option-like token (the
negative-number matcher only accepts plain numbers), so the CLI exits 2 with
"argument --tz: expected one argument"; Python 3.14 accepts it. Covers the
shared normalizer and the three argparse entry points: media-convert scan,
media-sensitive scan and media-consolidate init (which also emits
--tz=VALUE to its sibling scans).

Fail-before: every check here fails on the old code (missing helper and the
argparse refusal); invalid offsets and `--tz --out` stay refused.
Run: python3 -I tests/test_tz_negative_offset.py
"""
import json
import os
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "shared"))
import medialib as ml  # noqa: E402

CONVERT = os.path.join(ROOT, "plugins", "media-convert", "skills", "media-convert", "scripts")
SENSITIVE = os.path.join(ROOT, "plugins", "media-sensitive", "skills", "media-sensitive", "scripts")
CONSOLIDATE = os.path.join(ROOT, "plugins", "media-consolidate", "skills", "media-consolidate", "scripts")


def _check(fail, name, cond, detail=""):
    if not cond:
        fail("%s: %s" % (name, detail) if detail else name)


def _run(args, env=None, cwd=None):
    return subprocess.run(args, capture_output=True, text=True, timeout=180,
                          env=env, cwd=cwd)


def _py_probe(scripts, body):
    code = "import sys; sys.path.insert(0, %r); " % scripts + body
    return _run([sys.executable, "-I", "-c", code])


def tz_argv_checks(fail):
    # 1. shared normalizer: only `--tz` + negative fixed offset becomes one token
    norm = getattr(ml, "normalize_tz_argv", None)
    _check(fail, "TZ-ARGV normalizer exists in shared medialib",
           callable(norm), repr(norm))
    if callable(norm):
        _check(fail, "TZ-ARGV normalizer joins --tz -03:00",
               norm(["--tz", "-03:00", "root"]) == ["--tz=-03:00", "root"],
               repr(norm(["--tz", "-03:00", "root"])))
        _check(fail, "TZ-ARGV normalizer leaves --tz=-03:00 untouched",
               norm(["--tz=-03:00"]) == ["--tz=-03:00"])
        _check(fail, "TZ-ARGV normalizer leaves --tz America/Sao_Paulo as-is",
               norm(["--tz", "America/Sao_Paulo"]) == ["--tz", "America/Sao_Paulo"])
        _check(fail, "TZ-ARGV normalizer never swallows another option",
               norm(["--tz", "--out", "plan"]) == ["--tz", "--out", "plan"],
               repr(norm(["--tz", "--out", "plan"])))
        _check(fail, "TZ-ARGV normalizer stops at --",
               norm(["--", "--tz", "-03:00"]) == ["--", "--tz", "-03:00"])

    # 2. media-convert scan parse_args accepts the negative offset (and rejects -25:00)
    r = _py_probe(CONVERT,
                  "import scan; a = scan.parse_args(['--out', 'o', '--tz', '-03:00', 'r']); "
                  "print(a.tz)")
    _check(fail, "TZ-ARGV convert scan parses --tz -03:00",
           r.returncode == 0 and r.stdout.strip() == "-03:00",
           "rc=%s out=%r err=%r" % (r.returncode, r.stdout[-200:], r.stderr[-300:]))
    r = _py_probe(CONVERT,
                  "import scan\n"
                  "try:\n"
                  "    scan.parse_args(['--out', 'o', '--tz=-25:00', 'r'])\n"
                  "except SystemExit as e:\n"
                  "    print('exit', e.code)\n")
    _check(fail, "TZ-ARGV convert scan rejects --tz=-25:00",
           r.returncode == 0 and "exit 2" in r.stdout,
           "rc=%s out=%r err=%r" % (r.returncode, r.stdout[-200:], r.stderr[-300:]))

    # 3. media-sensitive scan CLI: empty synthetic root, mock classifier
    with tempfile.TemporaryDirectory(prefix="tz419-") as tmp:
        env = dict(os.environ)
        env["HOME"] = tmp
        env["XDG_CACHE_HOME"] = os.path.join(tmp, "xdg")
        root = os.path.join(tmp, "root")
        os.makedirs(root)
        mock = os.path.join(tmp, "mock.json")
        with open(mock, "w", encoding="utf-8") as fh:
            json.dump({"files": {}}, fh)
        out = os.path.join(tmp, "out")
        r = _run([sys.executable, "-I", os.path.join(SENSITIVE, "scan.py"),
                  root, "--out", out, "--tz", "-03:00", "--mock", mock,
                  "--cache", ""], env=env)
        _check(fail, "TZ-ARGV sensitive scan parses --tz -03:00",
               r.returncode == 0 and "scanned 0 unit(s)" in r.stdout,
               "rc=%s out=%r err=%r" % (r.returncode, r.stdout[-300:], r.stderr[-300:]))
        out_bad = os.path.join(tmp, "out-bad")
        r = _run([sys.executable, "-I", os.path.join(SENSITIVE, "scan.py"),
                  root, "--out", out_bad, "--tz=-25:00", "--mock", mock,
                  "--cache", ""], env=env)
        _check(fail, "TZ-ARGV sensitive scan rejects --tz=-25:00 before writing --out",
               r.returncode == 2 and not os.path.exists(out_bad),
               "rc=%s exists=%s err=%r" % (r.returncode, os.path.exists(out_bad), r.stderr[-300:]))

        # 4. media-consolidate init CLI: empty source, organize skill from the repo
        src = os.path.join(tmp, "src")
        os.makedirs(src)
        state = os.path.join(tmp, "state")
        dest = os.path.join(tmp, "dest")
        r = _run([sys.executable, "-I", os.path.join(CONSOLIDATE, "consolidate.py"),
                  "init", "--state", state, "--source", src, "--dest", dest,
                  "--tz", "-03:00", "--skip", "repair", "--skip", "dedup",
                  "--skip", "sensitive", "--skip", "convert",
                  "--skills-dir", os.path.join(ROOT, "plugins", "media-organize", "skills")],
                 env=env)
        state_file = os.path.join(state, "consolidate.json")
        stored = None
        if os.path.isfile(state_file):
            with open(state_file, encoding="utf-8") as fh:
                stored = json.load(fh).get("config", {}).get("tz")
        _check(fail, "TZ-ARGV consolidate init parses --tz -03:00",
               r.returncode == 0 and stored == "-03:00",
               "rc=%s stored=%r err=%r" % (r.returncode, stored, r.stderr[-300:]))

        # 5. consolidate emits --tz=VALUE to the argparse sibling (sensitive);
        # organize has its own parser and keeps the two-token form
        if not os.path.isfile(state_file):
            _check(fail, "TZ-ARGV consolidate sensitive sibling receives --tz=-03:00",
                   False, "init did not create the state file")
        else:
            body = (
                "import json, os\n"
                "import consolidate as con\n"
                "st = json.load(open(%r, encoding='utf-8'))\n"
                "st['_state_dir'] = os.path.dirname(%r)\n"
                "con.sibling_script = lambda *a, **k: '/fake/scan.py'\n"
                "con.pick_python = lambda *a, **k: sys.executable\n"
                "s = con.sibling_scan_argv(st, 'sensitive', [])\n"
                "o = con.sibling_scan_argv(st, 'organize', [])\n"
                "print('sensitive', '--tz=-03:00' in s, '--tz' in s)\n"
                "print('organize', o[o.index('--tz') + 1] == '-03:00')\n"
            ) % (state_file, state_file)
            r = _py_probe(CONSOLIDATE, body)
            _check(fail, "TZ-ARGV consolidate sensitive sibling receives --tz=-03:00",
                   r.returncode == 0
                   and "sensitive True False" in r.stdout
                   and "organize True" in r.stdout,
                   "rc=%s out=%r err=%r" % (r.returncode, r.stdout[-300:], r.stderr[-300:]))


def run_all():
    failures = []
    tz_argv_checks(failures.append)
    return failures


def main():
    failures = run_all()
    for msg in failures:
        print("FAIL: " + msg)
    print("test_tz_negative_offset: %d failure(s)" % len(failures))
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
