#!/usr/bin/env python3
"""Repository consistency checks. Run: python3 -I tests/check_repo.py   (exit 0 = pass)

Checks:
  1. every skill copy of a shared file is byte-identical to shared/<file>
  2. SKILL.md frontmatter `name` == its skill folder name
  3. SKILL.md `description` <= 1024 characters
  4. plugins in .claude-plugin/marketplace.json == rows of the README.md catalog table
     == folders in plugins/
  5. doctor tests (tests/test_doctor.py): requirements.tsv checks start with `command -v`,
     DOCTOR_PM simulation of every package manager, JSON validity, RPM Fusion/Packman handling
  6. installer tests (tests/test_install.py) and install docs (README versions, install lines)
  7. medialib tag tests (tests/test_medialib_real.py): X07 fixture preferences +
     real exiftool/ffmpeg/ffprobe round-trip (skipped when tools are missing)
  8. Windows layout tests (tests/test_windows_paths.py): Takeout + iCloud Photos
     root formats, spaces in paths, mixed separators (synthetic fixtures only)
  9. win-setup.ps1 tests (tests/test_win_setup.py): BR mirror first + default
     fallback, curl progress with retry/timeout, skip-if-present, same
     downloader for both ffmpeg variants (static text checks, every OS)
  10. incremental-state tests (tests/test_incremental_state.py): shared
     --incremental pointer helpers (parse_since/load/save/changed_since)
  11. shared review UI (tests/test_review_ui.py): labels.csv protocol for every
     plugin (profiles, adapters, 127.0.0.1-only privacy, -I safety)
Python 3.9+ standard library only.
"""
import filecmp
import json
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PLUGINS = os.path.join(ROOT, "plugins")
SHARED = os.path.join(ROOT, "shared")

failures = []


def fail(msg):
    failures.append(msg)


def rel(path):
    return os.path.relpath(path, ROOT)


def check_shared_copies():
    targets_path = os.path.join(SHARED, "targets.json")
    if not os.path.isfile(targets_path):
        fail("missing shared/targets.json")
        return
    with open(targets_path, encoding="utf-8") as fh:
        targets = json.load(fh)
    for name, skills in targets.items():
        if name.startswith("_"):
            continue
        canonical = os.path.join(SHARED, name)
        if not os.path.isfile(canonical):
            fail("missing canonical file shared/%s" % name)
            continue
        for skill in skills:
            copy = os.path.join(PLUGINS, skill, "skills", skill, "scripts", name)
            if not os.path.isfile(copy):
                fail("missing shared copy %s (run: python3 tools/sync_shared.py)" % rel(copy))
            elif not filecmp.cmp(canonical, copy, shallow=False):
                fail("shared copy differs from shared/%s: %s (run: python3 tools/sync_shared.py)"
                     % (name, rel(copy)))


def parse_frontmatter(text):
    """Return dict of top-level scalar keys from the leading YAML frontmatter block."""
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        return None
    end = None
    for i in range(1, len(lines)):
        if lines[i].strip() == "---":
            end = i
            break
    if end is None:
        return None
    result = {}
    key = None
    for line in lines[1:end]:
        if re.match(r"^[A-Za-z_][A-Za-z0-9_-]*\s*:", line):
            key, _, value = line.partition(":")
            key = key.strip()
            result[key] = value.strip()
        elif key and line[:1] in (" ", "\t"):
            # continuation of a multi-line scalar
            result[key] = (result[key] + " " + line.strip()).strip()
    for k, v in list(result.items()):
        if len(v) >= 2 and v[0] == v[-1] and v[0] in "\"'":
            result[k] = v[1:-1]
    return result


def check_skills():
    if not os.path.isdir(PLUGINS):
        fail("missing plugins/ folder")
        return
    found = 0
    for plugin in sorted(os.listdir(PLUGINS)):
        skills_dir = os.path.join(PLUGINS, plugin, "skills")
        if not os.path.isdir(skills_dir):
            continue
        for skill in sorted(os.listdir(skills_dir)):
            skill_md = os.path.join(skills_dir, skill, "SKILL.md")
            if not os.path.isfile(skill_md):
                continue
            found += 1
            with open(skill_md, encoding="utf-8") as fh:
                fm = parse_frontmatter(fh.read())
            if fm is None:
                fail("%s: no YAML frontmatter" % rel(skill_md))
                continue
            name = fm.get("name", "")
            if name != skill:
                fail("%s: frontmatter name %r != folder name %r" % (rel(skill_md), name, skill))
            desc = fm.get("description", "")
            if not desc:
                fail("%s: missing description" % rel(skill_md))
            elif len(desc) > 1024:
                fail("%s: description is %d chars (max 1024)" % (rel(skill_md), len(desc)))
    if found == 0:
        fail("no SKILL.md found under plugins/*/skills/*/")


def marketplace_plugins():
    path = os.path.join(ROOT, ".claude-plugin", "marketplace.json")
    with open(path, encoding="utf-8") as fh:
        data = json.load(fh)
    return [p["name"] for p in data.get("plugins", [])]


def readme_plugins():
    names = []
    row = re.compile(r"^\|\s*\[([^\]]+)\]\(plugins/([^)/]+)\)\s*\|")
    with open(os.path.join(ROOT, "README.md"), encoding="utf-8") as fh:
        for line in fh:
            m = row.match(line)
            if m:
                if m.group(1) != m.group(2):
                    fail("README.md catalog row: link text %r != plugin folder %r" % (m.group(1), m.group(2)))
                names.append(m.group(2))
    return names


def folder_plugins():
    # only real plugins (ignored leftovers such as __pycache__-only folders do not count)
    return sorted(d for d in os.listdir(PLUGINS)
                  if os.path.isfile(os.path.join(PLUGINS, d, ".claude-plugin", "plugin.json")))


def check_catalogs():
    market = sorted(marketplace_plugins())
    readme = sorted(readme_plugins())
    folders = folder_plugins()
    if not readme:
        fail("README.md catalog table has no plugin rows")
    if market != readme:
        fail("marketplace.json plugins %s != README catalog %s" % (market, readme))
    if market != folders:
        fail("marketplace.json plugins %s != plugins/ folders %s" % (market, folders))
    if readme != folders:
        fail("README catalog %s != plugins/ folders %s" % (readme, folders))


def check_doctor():
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import test_doctor
    for msg in test_doctor.run_all():
        fail(msg)


def check_shared_cache():
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import test_shared_cache
    for msg in test_shared_cache.run_all():
        fail(msg)


def check_incremental_state():
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import test_incremental_state
    for msg in test_incremental_state.run_all():
        fail(msg)


def check_review_ui():
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import test_review_ui
    for msg in test_review_ui.run_all():
        fail(msg)


def check_install():
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import test_install
    for msg in test_install.run_all():
        fail(msg)


def check_install_docs():
    """README versions == plugin.json; every plugin README has the marketplace install line."""
    with open(os.path.join(ROOT, "README.md"), encoding="utf-8") as fh:
        readme = fh.read()
    for name in folder_plugins():
        with open(os.path.join(PLUGINS, name, ".claude-plugin", "plugin.json"), encoding="utf-8") as fh:
            version = json.load(fh).get("version")
        row = [l for l in readme.splitlines() if l.startswith("| [%s](" % name)]
        if not row or not re.search(r"\|\s*%s\b[^|]*\|\s*$" % re.escape(str(version)), row[0]):
            fail("README.md catalog row for %s does not start its status with plugin.json version %s"
                 % (name, version))
        line = "/plugin install %s --marketplace romualdoag/romualdoag-public-skills" % name
        with open(os.path.join(PLUGINS, name, "README.md"), encoding="utf-8") as fh:
            if line not in fh.read():
                fail("plugins/%s/README.md lacks install line: %s" % (name, line))


def check_medialib_real():
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import test_medialib_real
    for msg in test_medialib_real.run_all():
        fail(msg)


def check_windows_paths():
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import test_windows_paths
    for msg in test_windows_paths.run_all():
        fail(msg)


def check_win_setup():
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import test_win_setup
    for msg in test_win_setup.run_all():
        fail(msg)


def main():
    check_shared_copies()
    check_doctor()
    check_shared_cache()
    check_incremental_state()
    check_install()
    check_medialib_real()
    check_review_ui()
    check_windows_paths()
    check_win_setup()
    check_install_docs()
    check_skills()
    check_catalogs()
    if failures:
        for f in failures:
            print("FAIL: " + f)
        print("check_repo: %d failure(s)" % len(failures))
        return 1
    print("check_repo: all checks passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
