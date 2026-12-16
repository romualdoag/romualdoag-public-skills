#!/usr/bin/env python3
"""Copy canonical shared files (shared/) into every skill listed in shared/targets.json.

Usage:
  python3 tools/sync_shared.py           # copy canonical files into skill scripts/ folders
  python3 tools/sync_shared.py --check   # only report differences; exit 1 if any

Python 3.9+ standard library only. Copies keep the executable bit of the canonical file.
"""
import argparse
import filecmp
import json
import os
import shutil
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SHARED = os.path.join(ROOT, "shared")
TARGETS = os.path.join(SHARED, "targets.json")


def load_targets(path=TARGETS):
    with open(path, encoding="utf-8") as fh:
        data = json.load(fh)
    # keys starting with "_" are comments, not files
    return {k: v for k, v in data.items() if not k.startswith("_")}


def destinations(name, skills):
    for skill in skills:
        yield skill, os.path.join(ROOT, "plugins", skill, "skills", skill, "scripts", name)


def sync(check_only=False):
    problems = []
    for name, skills in sorted(load_targets().items()):
        canonical = os.path.join(SHARED, name)
        if not os.path.isfile(canonical):
            problems.append("missing canonical file: shared/%s" % name)
            continue
        for skill, dest in destinations(name, skills):
            dest_dir = os.path.dirname(dest)
            if not os.path.isdir(dest_dir):
                problems.append("missing scripts folder for %s: %s" % (skill, dest_dir))
                continue
            same = os.path.isfile(dest) and filecmp.cmp(canonical, dest, shallow=False)
            if check_only:
                if not same:
                    problems.append("differs: %s (canonical shared/%s)" % (os.path.relpath(dest, ROOT), name))
                continue
            if not same:
                shutil.copy2(canonical, dest)  # copy2 keeps the mode (executable bit)
                print("copied shared/%s -> %s" % (name, os.path.relpath(dest, ROOT)))
            else:
                print("up to date: %s" % os.path.relpath(dest, ROOT))
    return problems


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0],
                                     allow_abbrev=False)  # #287
    parser.add_argument("--check", action="store_true", help="report differences only; exit 1 if any")
    args = parser.parse_args()
    problems = sync(check_only=args.check)
    if args.check:
        if problems:
            for p in problems:
                print("FAIL " + p, file=sys.stderr)
            print("run: python3 tools/sync_shared.py", file=sys.stderr)
            return 1
        print("shared copies are in sync")
    elif problems:
        for p in problems:
            print("FAIL " + p, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
