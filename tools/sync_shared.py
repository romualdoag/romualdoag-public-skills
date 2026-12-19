#!/usr/bin/env python3
"""Copy canonical shared files (shared/) into every skill listed in targets.json.

Copies both the shared skill scripts (shared/targets.json) and the canonical
behavioural-eval graders (shared/evals/targets.json); the only per-skill
variation in eval graders is the {{skill}} placeholder, replaced with the
destination skill name.

Usage:
  python3 tools/sync_shared.py           # copy canonical files into skills and evals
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
EVALS = os.path.join(SHARED, "evals")
EVALS_TARGETS = os.path.join(EVALS, "targets.json")


def load_targets(path=TARGETS):
    with open(path, encoding="utf-8") as fh:
        data = json.load(fh)
    # keys starting with "_" are comments, not files
    return {k: v for k, v in data.items() if not k.startswith("_")}


def load_eval_targets(path=EVALS_TARGETS):
    with open(path, encoding="utf-8") as fh:
        data = json.load(fh)
    return {k: v for k, v in data.items() if not k.startswith("_")}


def destinations(name, skills):
    for skill in skills:
        yield skill, os.path.join(ROOT, "plugins", skill, "skills", skill, "scripts", name)


def eval_destinations(config):
    for skill, cases in sorted(config.get("destinations", {}).items()):
        for dest_case in cases:
            yield skill, dest_case


def render_eval_bytes(canonical, skill):
    with open(canonical, "rb") as fh:
        return fh.read().replace(b"{{skill}}", skill.encode("utf-8"))


def sync_evals(check_only=False):
    problems = []
    if not os.path.isfile(EVALS_TARGETS):
        return ["missing eval targets file: shared/evals/targets.json"]
    for case, config in sorted(load_eval_targets().items()):
        grader_dir = os.path.join(EVALS, case, "graders")
        if not os.path.isdir(grader_dir):
            problems.append("missing canonical graders folder: shared/evals/%s/graders" % case)
            continue
        canonical_names = sorted(
            name for name in os.listdir(grader_dir)
            if name.endswith(".md") and os.path.isfile(os.path.join(grader_dir, name)))
        if not canonical_names:
            problems.append("no canonical graders in shared/evals/%s/graders" % case)
            continue
        for skill, dest_case in eval_destinations(config):
            dest_dir = os.path.join(ROOT, "plugins", skill, "evals", dest_case, "graders")
            case_dir = os.path.dirname(dest_dir)
            if not os.path.isdir(case_dir):
                problems.append("missing eval case folder for %s: %s"
                                % (skill, os.path.relpath(case_dir, ROOT)))
                continue
            if not os.path.isdir(dest_dir):
                if check_only:
                    problems.append("missing graders folder for %s: %s"
                                    % (skill, os.path.relpath(dest_dir, ROOT)))
                    continue
                os.makedirs(dest_dir)
            for grader in canonical_names:
                canonical = os.path.join(grader_dir, grader)
                dest = os.path.join(dest_dir, grader)
                expected = render_eval_bytes(canonical, skill)
                current = None
                if os.path.isfile(dest):
                    with open(dest, "rb") as fh:
                        current = fh.read()
                same = current == expected
                if check_only:
                    if not same:
                        problems.append("differs: %s (canonical shared/evals/%s/graders/%s)"
                                        % (os.path.relpath(dest, ROOT), case, grader))
                    continue
                if not same:
                    with open(dest, "wb") as fh:
                        fh.write(expected)
                    print("copied shared/evals/%s/graders/%s -> %s"
                          % (case, grader, os.path.relpath(dest, ROOT)))
                else:
                    print("up to date: %s" % os.path.relpath(dest, ROOT))
            allowed = set(canonical_names)
            extras = config.get("extra_graders", {}).get(skill, [])
            allowed.update(extras)
            for extra in extras:
                if not os.path.isfile(os.path.join(dest_dir, extra)):
                    problems.append("missing declared extra grader: %s"
                                    % os.path.relpath(os.path.join(dest_dir, extra), ROOT))
            for name in sorted(os.listdir(dest_dir)):
                if name.endswith(".md") and name not in allowed:
                    problems.append(
                        "undeclared grader in shared case %s: %s "
                        "(remove it or declare it under extra_graders in shared/evals/targets.json)"
                        % (dest_case, os.path.relpath(os.path.join(dest_dir, name), ROOT)))
    return problems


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
    problems.extend(sync_evals(check_only=check_only))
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
