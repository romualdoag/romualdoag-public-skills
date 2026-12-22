#!/usr/bin/env python3
"""Synthetic fixtures for the CLI fix_stdio gate (#594). Called from
tests/check_repo.py; also runnable alone:
    python3 -I tests/test_fix_stdio_cli.py        (exit 0 = pass)

Every fixture is a temporary mini-repo (synthetic scripts only). Nothing in
the real repo is modified. Python 3.9+ standard library only.
"""
import os
import shutil
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "tests"))


def _write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)


def _run_rule(check_repo, files):
    """Run check_repo.check_fix_stdio_clis() against a synthetic tree."""
    base = tempfile.mkdtemp(prefix="fix-stdio-cli-")
    old_root, old_plugins, old_shared = (check_repo.ROOT, check_repo.PLUGINS,
                                         check_repo.SHARED)
    try:
        for name, text in files.items():
            _write(os.path.join(base, "plugins", "media-x", "skills", "media-x",
                                "scripts", name), text)
        check_repo.ROOT = base
        check_repo.PLUGINS = os.path.join(base, "plugins")
        check_repo.SHARED = os.path.join(base, "shared")
        before = len(check_repo.failures)
        try:
            check_repo.check_fix_stdio_clis()
            return list(check_repo.failures[before:])
        finally:
            del check_repo.failures[before:]
    finally:
        check_repo.ROOT, check_repo.PLUGINS, check_repo.SHARED = (
            old_root, old_plugins, old_shared)
        shutil.rmtree(base, ignore_errors=True)


CASES = (
    ("good main calls ml.fix_stdio first",
     {"good.py": "import medialib as ml\n\n\ndef main():\n"
                 "    ml.fix_stdio()\n    print('ok')\n"},
     False),
    ("good main docstring then ml.fix_stdio",
     {"doc.py": "import medialib as ml\n\n\ndef main():\n"
                "    \"\"\"CLI.\"\"\"\n    ml.fix_stdio()\n    print('ok')\n"},
     False),
    ("good main calls local _fix_stdio",
     {"local.py": "def _fix_stdio():\n    pass\n\n\ndef main():\n"
                  "    _fix_stdio()\n    print('ok')\n"},
     False),
    ("bad main missing fix_stdio",
     {"bad.py": "def main():\n    print('x')\n"},
     True),
    ("bad main calls fix_stdio after printing",
     {"late.py": "import medialib as ml\n\n\ndef main():\n"
                 "    print('x')\n    ml.fix_stdio()\n"},
     True),
    ("good __main__ guard inline ml.fix_stdio",
     {"guard_ok.py": "import medialib as ml\n\n"
                     "if __name__ == '__main__':\n"
                     "    ml.fix_stdio()\n    print('ok')\n"},
     False),
    ("bad __main__ guard inline prints first",
     {"guard_bad.py": "if __name__ == '__main__':\n    print('x')\n"},
     True),
    ("good __main__ guard delegates to helper starting with fix_stdio",
     {"helper_ok.py": "def _cli():\n    fix_stdio()\n    print('ok')\n\n\n"
                      "if __name__ == '__main__':\n    _cli()\n"},
     False),
    ("bad __main__ guard delegates to helper without fix_stdio",
     {"helper_bad.py": "def _cli():\n    print('x')\n\n\n"
                       "if __name__ == '__main__':\n    _cli()\n"},
     True),
    ("library without CLI entry is ignored",
     {"lib.py": "def helper():\n    print('x')\n"},
     False),
    ("main_order is not a CLI main",
     {"order.py": "def main_order(a):\n    print('x')\n"},
     False),
    ("one bad CLI among good ones is reported",
     {"a.py": "import medialib as ml\n\n\ndef main():\n    ml.fix_stdio()\n",
      "b.py": "def main():\n    print('x')\n"},
     True),
)


def run_all():
    import check_repo
    msgs = []
    for name, files, should_fail in CASES:
        try:
            got = _run_rule(check_repo, files)
        except Exception as exc:  # noqa: BLE001 - fail-before reports, never crashes
            msgs.append("fix-stdio-cli: %s raised %r" % (name, exc))
            continue
        if should_fail:
            if not got:
                msgs.append("fix-stdio-cli: %s was accepted (expected a failure)"
                            % name)
            elif not any("fix_stdio" in m for m in got):
                msgs.append("fix-stdio-cli: %s failure does not mention fix_stdio: %r"
                            % (name, got))
        elif got:
            msgs.append("fix-stdio-cli: %s was rejected: %r" % (name, got))
    return msgs


if __name__ == "__main__":
    errs = run_all()
    for e in errs:
        print("FAIL: " + e)
    print("test_fix_stdio_cli: %d failure(s)" % len(errs))
    sys.exit(1 if errs else 0)
