#!/usr/bin/env python3
"""STORAGE-MOVE / STORAGE-PREFLIGHT tests for media-organize (#522, #526).

Synthetic files and a minimal synthetic plan; no ffmpeg/exiftool needed.
Simulates free space and a second volume with SPACE_PLAN_TEST_FREE and
SPACE_PLAN_TEST_VOLUMES (same seams as media-consolidate space_plan.py).
Run: python3 -I plugins/media-organize/tests/test_storage.py
Called from plugins/media-organize/tests/run_tests.py.
"""
import contextlib
import hashlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPTS = os.path.join(ROOT, "skills", "media-organize", "scripts")
APPLY = os.path.join(SCRIPTS, "apply.py")
UNDO = os.path.join(SCRIPTS, "undo.py")
GIB = 1 << 30
fails = 0


def ok(name, cond, detail=""):
    global fails
    if cond:
        print("PASS  " + name)
    else:
        fails += 1
        print("FAIL  " + name + (" :: " + str(detail)[:400] if detail else ""))


def sha(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def snapshot(root):
    out = {}
    if not os.path.isdir(root):
        return out
    for base, dirs, files in os.walk(root):
        dirs.sort()
        for name in sorted(files):
            p = os.path.join(base, name)
            out[os.path.relpath(p, root).replace(os.sep, "/")] = (
                os.path.getsize(p), sha(p))
    return out


def tree_paths(root):
    out = []
    if not os.path.isdir(root):
        return out
    for base, dirs, files in os.walk(root):
        for name in files:
            out.append(os.path.join(base, name))
    return out


def write_plan(path, dest, items):
    """items: [(src, dst, content)]"""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    ops, groups = [], []
    for idx, (src, dst, content) in enumerate(items):
        os.makedirs(os.path.dirname(src), exist_ok=True)
        if content is not None:
            with open(src, "wb") as fh:
                fh.write(content)
        st = os.stat(src)
        gid = "g%d" % idx
        groups.append({"main": src, "date": {"datetime": "2020-01-01T10:00:00"}})
        ops.append({"group": gid, "src": src, "dst": dst,
                    "size": st.st_size, "mtime": st.st_mtime})
    plan = {"tool": "media-organize", "schema": 1, "dest": dest,
            "created": "2020-01-01T00:00:00", "groups": groups, "operations": ops}
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(plan, fh)
    return plan


def run(cmd, env=None):
    return subprocess.run(cmd, capture_output=True, text=True, env=env)


def env_with(free=None, volumes=None):
    env = dict(os.environ)
    env.pop("SPACE_PLAN_TEST_FREE", None)
    env.pop("SPACE_PLAN_TEST_VOLUMES", None)
    if free is not None:
        env["SPACE_PLAN_TEST_FREE"] = str(free)
    if volumes is not None:
        env["SPACE_PLAN_TEST_VOLUMES"] = json.dumps(volumes)
    return env


def run_tests(tmp):
    # ---- copy does not fit: refused with zero changes, move offered and works
    lib = os.path.join(tmp, "fit-lib")
    dest = os.path.join(tmp, "fit-dest")
    plan_path = os.path.join(tmp, "fit-plan", "plan.json")
    items = []
    contents = {}
    expected = {}
    for i in range(2):
        src = os.path.join(lib, "in", "f%d.bin" % i)
        dst = os.path.join(dest, "2020", "2020-01-01_100000_%04d.bin" % i)
        data = (("file-%d-" % i).encode() * 500)[:3000 + i]
        items.append((src, dst, data))
        contents[src] = hashlib.sha256(data).hexdigest()
        expected[os.path.relpath(dst, dest).replace(os.sep, "/")] = hashlib.sha256(data).hexdigest()
    write_plan(plan_path, dest, items)
    before_lib = snapshot(lib)
    env = env_with(free=GIB + 500)
    big_env = env_with(free=10 * GIB)

    r = run([sys.executable, "-I", APPLY, plan_path, "--mode", "copy"], env=big_env)
    ok("space: dry-run prints copy and move costs",
       r.returncode == 0 and "copy needs" in r.stdout and "move needs" in r.stdout,
       r.stdout[-400:] + r.stderr[-200:])

    r = run([sys.executable, "-I", APPLY, plan_path, "--mode", "copy"], env=env)
    ok("space: dry-run with short space is refused too (exit 1, both costs printed)",
       r.returncode == 1 and "copy needs" in r.stdout and "move needs" in r.stdout
       and "--mode move" in r.stdout,
       "rc=%s out=%s err=%s" % (r.returncode, r.stdout[-400:], r.stderr[-200:]))

    r = run([sys.executable, "-I", APPLY, plan_path, "--mode", "copy", "--apply"], env=env)
    ok("space: copy that does not fit is refused (exit 1)",
       r.returncode == 1, "rc=%s out=%s err=%s" % (r.returncode, r.stdout[-400:], r.stderr[-200:]))
    ok("space: refusal names the mode that fits (move)",
       "REFUSED" in r.stdout and "--mode move" in r.stdout and "move fits" in r.stdout,
       r.stdout[-500:])
    ok("space: refusal prints numbers and no file names",
       "GiB" in r.stdout and "free" in r.stdout
       and "f0.bin" not in r.stdout and lib not in r.stdout,
       r.stdout[-500:])
    ok("space: refused copy changed zero files (no dest, no journal)",
       snapshot(lib) == before_lib and tree_paths(dest) == []
       and not os.path.exists(os.path.join(os.path.dirname(plan_path), "journal.jsonl")),
       "%s %s" % (tree_paths(dest), os.listdir(os.path.dirname(plan_path))))

    # same plan in move mode succeeds; undo restores every hash
    r = run([sys.executable, "-I", APPLY, plan_path, "--mode", "move", "--apply"], env=env)
    ok("space: same plan in move mode succeeds",
       r.returncode == 0 and "applied: 2 group(s), 2 file(s)" in r.stdout,
       r.stdout[-400:] + r.stderr[-200:])
    moved = snapshot(dest)
    ok("space: move put every destination hash in place",
       len(moved) == 2 and all(moved.get(rel, (0, ""))[1] == h
                               for rel, h in expected.items()),
       str(moved))
    r = run([sys.executable, "-I", UNDO, os.path.join(os.path.dirname(plan_path), "journal.jsonl")])
    ok("space: undo after move restores every original hash",
       r.returncode == 0 and snapshot(lib) == before_lib and tree_paths(dest) == [],
       r.stdout[-400:] + r.stderr[-200:] + str(snapshot(lib)))

    # ---- simulated cross-volume move: never more than one duplicated file
    cv_lib = os.path.join(tmp, "cv-lib")
    cv_dst = os.path.join(tmp, "cv-dest")
    cv_plan = os.path.join(tmp, "cv-plan", "plan.json")
    cv_items = []
    for i in range(3):
        src = os.path.join(cv_lib, "p%d.bin" % i)
        dst = os.path.join(cv_dst, "2020", "p%d.bin" % i)
        data = (("cross-%d-" % i).encode() * 400)[:1200 + i]
        cv_items.append((src, dst, data))
    write_plan(cv_plan, cv_dst, cv_items)
    before = snapshot(cv_lib)

    sys.path.insert(0, SCRIPTS)
    import apply as apmod  # noqa: E402
    real_copy = apmod._copy_to_exclusive
    seen = []

    def counting_copy(src, tmp):
        real_copy(src, tmp)
        # count all files on both sides at the moment the current tmp exists
        seen.append(len(tree_paths(cv_dst)) + len(tree_paths(cv_lib)))

    old_argv = sys.argv
    apmod._copy_to_exclusive = counting_copy
    old_env = os.environ.copy()
    try:
        os.environ.update(env_with(
            free=10 * GIB, volumes=[[cv_lib, "vol-src"], [cv_dst, "vol-dst"]]))
        sys.argv = ["apply.py", cv_plan, "--mode", "move", "--apply", "--jobs", "1"]
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            apmod.main()
        rc = 0
    except SystemExit as exc:
        rc = exc.code if isinstance(exc.code, int) else 1
    finally:
        apmod._copy_to_exclusive = real_copy
        sys.argv = old_argv
        os.environ.clear()
        os.environ.update(old_env)
    after = snapshot(cv_dst)
    ok("cross-volume move: simulated second volume used the copy path",
       rc == 0 and len(seen) == 3, "rc=%s seen=%r" % (rc, seen))
    ok("cross-volume move: at no point more than one file duplicated",
       seen and max(seen) <= len(cv_items) + 1, repr(seen))
    ok("cross-volume move: all files moved and source emptied",
       len(after) == 3 and tree_paths(cv_lib) == [], str(after))

    # ---- kill in the middle of a cross-volume move: undo recovers with no loss
    k_lib = os.path.join(tmp, "kill-lib")
    k_dst = os.path.join(tmp, "kill-dest")
    k_plan = os.path.join(tmp, "kill-plan", "plan.json")
    k_items = []
    for i in range(4):
        src = os.path.join(k_lib, "k%d.bin" % i)
        dst = os.path.join(k_dst, "2020", "k%d.bin" % i)
        k_items.append((src, dst, (("kill-%d" % i).encode() * 200)))
    write_plan(k_plan, k_dst, k_items)
    before_k = snapshot(k_lib)
    kenv = env_with(free=10 * GIB,
                    volumes=[[k_lib, "vol-src"], [k_dst, "vol-dst"]])
    kenv["MEDIA_ORGANIZE_APPLY_KILL_AFTER"] = "1"
    r = run([sys.executable, "-I", APPLY, k_plan, "--mode", "move",
             "--apply", "--jobs", "1"], env=kenv)
    ok("cross-volume kill: apply dies mid-run (exit 1)",
       r.returncode == 1, "rc=%s out=%s err=%s" % (r.returncode, r.stdout[-200:], r.stderr[-200:]))
    r = run([sys.executable, "-I", UNDO,
             os.path.join(os.path.dirname(k_plan), "journal.jsonl")])
    ok("cross-volume kill: undo recovers with no file lost",
       r.returncode == 0 and snapshot(k_lib) == before_k and tree_paths(k_dst) == [],
       "rc=%s out=%s err=%s lib=%s dst=%s" % (
           r.returncode, r.stdout[-300:], r.stderr[-300:],
           list(snapshot(k_lib)), tree_paths(k_dst)))

    # ---- SKILL.md wording: copy/move asked in plain words, no backup is a warning
    skill = open(os.path.join(ROOT, "skills", "media-organize", "SKILL.md"),
                 encoding="utf-8").read()
    ok("docs: SKILL asks copy or move and recommends move when copy does not fit",
       "copy or move" in skill.lower()
       and "move" in skill.lower()
       and "only when the user asks and has a backup" not in skill
       and "storage-preflight" in skill,
       "missing new copy/move wording")


def main():
    tmp = tempfile.mkdtemp(prefix="org-storage-tests-")
    try:
        run_tests(tmp)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    print("\n%s failure(s)" % fails)
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
