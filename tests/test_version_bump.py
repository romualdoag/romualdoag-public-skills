#!/usr/bin/env python3
"""REL-VERSION-BUMP (#620): shipped-file change without a version bump fails.

Synthetic git repositories in temp dirs only; the real repository is never
modified. Called from tests/check_repo.py and runnable alone:

    python3 -I tests/test_version_bump.py

Python 3.9+ standard library only.
"""
import os
import shutil
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))


def _write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)


def _git(git, repo, *args):
    env = dict(os.environ)
    for key in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE"):
        env.pop(key, None)
    return subprocess.run([git, "-C", repo] + list(args), capture_output=True,
                          text=True, env=env)


def _must_git(git, repo, *args):
    p = _git(git, repo, *args)
    if p.returncode != 0:
        raise RuntimeError("git %s failed: %s" % (" ".join(args), p.stderr.strip()))
    return p.stdout


BASELINE = {
    "plugins/demo/.claude-plugin/plugin.json":
        '{\n  "name": "demo",\n  "version": "2.0.0"\n}\n',
    "plugins/demo/skills/demo/SKILL.md":
        "---\nname: demo\nmetadata:\n  version: \"2.0.0\"\n---\n# Demo\n",
    "plugins/demo/skills/demo/scripts/scan.py": "VERSION = \"2.0.0\"\n",
    "plugins/demo/skills/demo/references/privacy.md": "# Privacy\n",
    "plugins/demo/README.md": "# demo\n",
    "plugins/demo/LICENSE": "MIT\n",
    "plugins/demo/QUICKSTART-WINDOWS.md": "# Windows\n",
    "plugins/demo/DEVLOG.md": "# DEVLOG demo\n",
    "plugins/demo/SPEC.md": "# SPEC demo\n",
    "plugins/demo/tests/run_tests.py": "print('ok')\n",
    "plugins/demo/evals/check.sh": "#!/usr/bin/env bash\nexit 0\n",
    "plugins/demo/fixture/sample.jpg": "not-a-real-jpeg\n",
    "README.md": "# repo\n",
}


def make_repo(git, tmp, name, version="2.0.0"):
    repo = os.path.join(tmp, name)
    os.makedirs(repo)
    _must_git(git, repo, "init", "-q")
    _must_git(git, repo, "symbolic-ref", "HEAD", "refs/heads/main")
    _must_git(git, repo, "config", "user.name", "Test")
    _must_git(git, repo, "config", "user.email", "test@example.invalid")
    for rel, text in BASELINE.items():
        if rel.endswith("plugin.json") and version != "2.0.0":
            text = text.replace('"2.0.0"', '"%s"' % version)
        if rel.endswith("SKILL.md") and version != "2.0.0":
            text = text.replace('"2.0.0"', '"%s"' % version)
        if rel.endswith("scan.py") and version != "2.0.0":
            text = text.replace('"2.0.0"', '"%s"' % version)
        _write(os.path.join(repo, rel), text)
    _must_git(git, repo, "add", "-A")
    _must_git(git, repo, "commit", "-q", "-m", "baseline")

    def branch(name2):
        _must_git(git, repo, "checkout", "-q", "-b", name2, "main")

    return repo, branch


def therefore_modify(tmp, repo, rel, text=None, append="\n# changed\n"):
    path = os.path.join(repo, rel)
    if text is None:
        with open(path, "r", encoding="utf-8") as fh:
            text = fh.read() + append
    _write(path, text)


def run_all():
    msgs = []
    if not shutil.which("git"):
        print("test_version_bump: git not found, skipping synthetic git checks")
        return msgs

    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import check_repo
    if not hasattr(check_repo, "version_bump_findings"):
        return ["version-bump: check_repo.version_bump_findings is missing"]

    tmp = tempfile.mkdtemp(prefix="version-bump-620-")
    try:
        env_base = {"REPO_VERSION_BASE": "main", "GITHUB_BASE_REF": ""}
        env_auto = {"REPO_VERSION_BASE": "", "GITHUB_BASE_REF": ""}

        # 1. shipped script changed, version unchanged -> fail
        git = shutil.which("git")
        repo, branch = make_repo(git, tmp, "fail")
        branch("feature")
        therefore_modify(tmp, repo, "plugins/demo/skills/demo/scripts/scan.py")
        _must_git(git, repo, "add", "-A")
        _must_git(git, repo, "commit", "-q", "-m", "shipped change")
        problems, note = check_repo.version_bump_findings(repo, env=env_base)
        if not problems or not any("demo" in p and "2.0.0" in p for p in problems):
            msgs.append("version-bump: shipped file changed without bump did not fail (%r, note=%r)"
                        % (problems, note))

        # same case with the automatic local main base (no remote, no env)
        problems2, note2 = check_repo.version_bump_findings(repo, env=env_auto)
        if problems2 != problems:
            msgs.append("version-bump: local main base without a remote did not match "
                        "REPO_VERSION_BASE=main (%r vs %r, note=%r)"
                        % (problems2, problems, note2))

        # explicit invalid override must fail loudly, not skip silently
        bad_problems, _bad_note = check_repo.version_bump_findings(
            repo, env={"REPO_VERSION_BASE": "no-such-ref", "GITHUB_BASE_REF": ""})
        if not bad_problems or not any("REPO_VERSION_BASE" in p for p in bad_problems):
            msgs.append("version-bump: invalid REPO_VERSION_BASE did not fail clearly (%r)"
                        % (bad_problems,))

        # 2. shipped script changed + version bumped -> pass
        repo, branch = make_repo(git, tmp, "pass")
        branch("feature")
        therefore_modify(tmp, repo, "plugins/demo/skills/demo/scripts/scan.py")
        therefore_modify(tmp, repo, "plugins/demo/.claude-plugin/plugin.json",
                         text='{\n  "name": "demo",\n  "version": "2.0.1"\n}\n')
        _must_git(git, repo, "add", "-A")
        _must_git(git, repo, "commit", "-q", "-m", "shipped change + bump")
        problems, note = check_repo.version_bump_findings(repo, env=env_base)
        if problems:
            msgs.append("version-bump: bumped shipped change failed: %r (note=%r)"
                        % (problems, note))

        # 3. internal docs/tests/evals/fixture only -> pass without a bump
        repo, branch = make_repo(git, tmp, "internal")
        branch("feature")
        for rel in ("plugins/demo/DEVLOG.md", "plugins/demo/SPEC.md",
                    "plugins/demo/tests/run_tests.py", "plugins/demo/evals/check.sh",
                    "plugins/demo/fixture/sample.jpg", "README.md"):
            therefore_modify(tmp, repo, rel)
        _must_git(git, repo, "add", "-A")
        _must_git(git, repo, "commit", "-q", "-m", "internal docs only")
        problems, note = check_repo.version_bump_findings(repo, env=env_base)
        if problems:
            msgs.append("version-bump: internal-only change failed: %r (note=%r)"
                        % (problems, note))

        # 4. plugin README is shipped: docs change there needs a bump too
        repo, branch = make_repo(git, tmp, "readme")
        branch("feature")
        therefore_modify(tmp, repo, "plugins/demo/README.md")
        _must_git(git, repo, "add", "-A")
        _must_git(git, repo, "commit", "-q", "-m", "plugin readme")
        problems, note = check_repo.version_bump_findings(repo, env=env_base)
        if not problems or not any("demo" in p for p in problems):
            msgs.append("version-bump: shipped README change without bump did not fail: %r"
                        % (problems,))

        # 5. new plugin with no base manifest -> pass (nothing to bump yet)
        repo, branch = make_repo(git, tmp, "newplugin")
        branch("feature")
        _write(os.path.join(repo, "plugins/new/.claude-plugin/plugin.json"),
               '{\n  "name": "new",\n  "version": "1.0.0"\n}\n')
        _write(os.path.join(repo, "plugins/new/skills/new/SKILL.md"), "# new\n")
        _must_git(git, repo, "add", "-A")
        _must_git(git, repo, "commit", "-q", "-m", "new plugin")
        problems, note = check_repo.version_bump_findings(repo, env=env_base)
        if problems:
            msgs.append("version-bump: new plugin without base manifest failed: %r" % (problems,))

        # 6. no git repository -> clear skip, no failure
        plain = os.path.join(tmp, "plain")
        for rel, text in BASELINE.items():
            _write(os.path.join(plain, rel), text)
        problems, note = check_repo.version_bump_findings(plain, env=env_auto)
        if problems:
            msgs.append("version-bump: non-git tree failed instead of skipping: %r" % (problems,))
        if not note or "SKIP" not in note or "not a git repository" not in note:
            msgs.append("version-bump: non-git tree lacked a clear SKIP note: %r" % (note,))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    return msgs


if __name__ == "__main__":
    failures = run_all()
    for m in failures:
        print("FAIL " + m)
    if failures:
        print("test_version_bump: %d failure(s)" % len(failures))
        sys.exit(1)
    print("test_version_bump: all checks passed")
    sys.exit(0)
