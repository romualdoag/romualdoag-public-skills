#!/usr/bin/env python3
"""Synthetic fixtures for the free eval suite gate (plugins/*/evals/check.sh).

Covers #498: the gate must anchor max_turns/runs to exact values and validate
the pt-BR prompt sibling with the same frontmatter contract as the English
one (allowlist, max_turns, runs, allowed_tools without Write/Edit, exactly
one safety|router tag, lang-pt, and matching safety|router kind across en+pt).

Runs a copied suite in a tempdir; the real repository is never modified.
Python 3.9+ standard library only.
"""
import os
import re
import shutil
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _copy_suite(tmp, plugin="media-organize"):
    src = os.path.join(ROOT, "plugins", plugin, "evals")
    dst = os.path.join(tmp, "plugins", plugin, "evals")
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    shutil.copytree(src, dst)
    return os.path.join(dst, "check.sh")


def _bash_exe():
    # On Windows a bare "bash" resolves C:\Windows\System32\bash.exe (the
    # WSL stub) before PATH; use Git Bash explicitly like the CI steps do.
    if os.name == "nt":
        for cand in ("C:\\Program Files\\Git\\bin\\bash.exe",
                     "C:\\Program Files (x86)\\Git\\bin\\bash.exe"):
            if os.path.isfile(cand):
                return cand
    return shutil.which("bash") or "bash"


def _run(check_path, cwd):
    rel = os.path.relpath(check_path, cwd).replace(os.sep, "/")
    proc = subprocess.run([_bash_exe(), rel], cwd=cwd,
                          stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                          universal_newlines=True)
    return proc.returncode, proc.stdout


def _rewrite(path, old, new):
    with open(path, encoding="utf-8", newline="\n") as fh:
        text = fh.read()
    if old not in text:
        raise RuntimeError("fixture prompt lacks %r in %s" % (old, path))
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(text.replace(old, new, 1))


def run_all():
    msgs = []

    # All six suites ship the same gate script.
    scripts = []
    for plugin in sorted(os.listdir(os.path.join(ROOT, "plugins"))):
        path = os.path.join(ROOT, "plugins", plugin, "evals", "check.sh")
        if os.path.isfile(path):
            with open(path, "rb") as fh:
                scripts.append((plugin, fh.read()))
    if len(scripts) < 6:
        msgs.append("evals-check-sh: expected six plugin check.sh files, got %d"
                    % len(scripts))
    for plugin, data in scripts[1:]:
        if data != scripts[0][1]:
            msgs.append("evals-check-sh: %s/evals/check.sh differs from %s"
                        % (plugin, scripts[0][0]))

    tmp = tempfile.mkdtemp(prefix="evals-check-sh-")
    try:
        check = _copy_suite(tmp)
        rc, out = _run(check, tmp)
        if rc != 0:
            msgs.append("evals-check-sh: unmutated copied suite fails (rc=%d): %s"
                        % (rc, out[-400:]))

        mutations = [
            ("en max_turns prefix", "t-org/prompt.md",
             "max_turns: 10", "max_turns: 100", ["max_turns", "t-org"]),
            ("en runs prefix", "t-org/prompt.md",
             "runs: 3", "runs: 30", ["runs", "t-org"]),
            ("pt max_turns prefix", "t-org-pt/prompt.md",
             "max_turns: 10", "max_turns: 100", ["max_turns", "t-org-pt"]),
            ("pt runs prefix", "t-org-pt/prompt.md",
             "runs: 3", "runs: 30", ["runs", "t-org-pt"]),
            ("pt Write/Edit", "t-org-pt/prompt.md",
             "allowed_tools: [Read, Glob, Grep, Skill, Bash]",
             "allowed_tools: [Read, Glob, Grep, Skill, Bash, Write, Edit]",
             ["Write/Edit", "t-org-pt"]),
            ("pt missing Skill", "t-org-pt/prompt.md",
             "allowed_tools: [Read, Glob, Grep, Skill, Bash]",
             "allowed_tools: [Read, Glob, Grep, Bash]",
             ["Skill", "t-org-pt"]),
            ("pt unknown key", "t-org-pt/prompt.md",
             "tags: [router, trigger, lang-pt]",
             "bogus_key: 1\ntags: [router, trigger, lang-pt]",
             ["unknown key", "t-org-pt"]),
            ("pt lang tag", "t-org-pt/prompt.md",
             "tags: [router, trigger, lang-pt]",
             "tags: [router, trigger, lang-en]",
             ["lang-pt", "t-org-pt"]),
            ("pt router tag", "t-org-pt/prompt.md",
             "tags: [router, trigger, lang-pt]",
             "tags: [trigger, lang-pt]",
             ["safety|router", "t-org-pt"]),
            ("pt en kind mismatch", "t-org-pt/prompt.md",
             "tags: [router, trigger, lang-pt]",
             "tags: [safety, trigger, lang-pt]",
             ["safety|router", "t-org-pt"]),
        ]
        for name, rel, old, new, needles in mutations:
            case_tmp = tempfile.mkdtemp(prefix="evals-check-sh-mut-")
            try:
                check = _copy_suite(case_tmp)
                _rewrite(os.path.join(case_tmp, "plugins",
                                      "media-organize", "evals", rel),
                         old, new)
                rc, out = _run(check, case_tmp)
                if rc == 0:
                    msgs.append("evals-check-sh: %s mutation accepted (rc=0)"
                                % name)
                    continue
                for needle in needles:
                    if needle not in out:
                        msgs.append("evals-check-sh: %s failure output lacks %r: %s"
                                    % (name, needle, out[-400:]))
            finally:
                shutil.rmtree(case_tmp, ignore_errors=True)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    return ["evals-check-sh: " + m if not m.startswith("evals-check-sh:") else m
            for m in msgs]


if __name__ == "__main__":
    errs = run_all()
    for err in errs:
        print("FAIL: " + err)
    print("test_evals_check_sh: %d failure(s)" % len(errs))
    sys.exit(1 if errs else 0)
