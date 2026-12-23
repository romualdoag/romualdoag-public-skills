#!/usr/bin/env python3
"""STORAGE-MOVE / STORAGE-PREFLIGHT tests for media-repair (#523, #526).

Uses synthetic byte files and --from-jsonl (fresh OK line) so no ffmpeg/exiftool
is needed. Simulates free space and volumes with SPACE_PLAN_TEST_FREE /
SPACE_PLAN_TEST_VOLUMES. Run:
  python3 -I plugins/media-repair/tests/test_storage.py
Called from plugins/media-repair/tests/run_tests.py.
"""
import contextlib
import errno
import hashlib
import importlib.util
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPTS = os.path.join(ROOT, "skills", "media-repair", "scripts")
REPLACE = os.path.join(SCRIPTS, "replace_original.py")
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
        h.update(fh.read())
    return h.hexdigest()


def load_replace():
    spec = importlib.util.spec_from_file_location("repair_replace_storage", REPLACE)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def make_fixture(base, name, orig_data=b"ORIGINAL-DATA", fixed_data=b"REPAIRED-DATA"):
    d = os.path.join(base, name)
    orig_dir = os.path.join(d, "orig")
    fixed_dir = os.path.join(d, "fixed")
    os.makedirs(orig_dir)
    os.makedirs(fixed_dir)
    orig = os.path.join(orig_dir, "clip.bin")
    fixed = os.path.join(fixed_dir, "clip_fixed.bin")
    with open(orig, "wb") as fh:
        fh.write(orig_data)
    with open(fixed, "wb") as fh:
        fh.write(fixed_data)
    st = os.stat(fixed)
    jl = os.path.join(d, "diagnose.jsonl")
    with open(jl, "w", encoding="utf-8") as fh:
        fh.write(json.dumps({
            "path": os.path.abspath(fixed), "size": st.st_size,
            "mtime_ns": st.st_mtime_ns, "sha256": sha(fixed),
            "verdict": "OK", "mode": "full", "decode_skipped": False,
        }) + "\n")
    return d, orig_dir, fixed_dir, orig, fixed, jl


def call_inproc(mod, args):
    old = sys.argv
    sys.argv = [REPLACE] + list(args)
    out, err = io.StringIO(), io.StringIO()
    rc = 0
    try:
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            mod.main()
    except SystemExit as exc:
        rc = exc.code if isinstance(exc.code, int) else 1
    finally:
        sys.argv = old
    return rc, out.getvalue(), err.getvalue()


def env_with(free=None, volumes=None):
    env = dict(os.environ)
    env.pop("SPACE_PLAN_TEST_FREE", None)
    env.pop("SPACE_PLAN_TEST_VOLUMES", None)
    if free is not None:
        env["SPACE_PLAN_TEST_FREE"] = str(free)
    if volumes is not None:
        env["SPACE_PLAN_TEST_VOLUMES"] = json.dumps(volumes)
    return env


def run_cli(args, env=None):
    return subprocess.run([sys.executable, "-I", REPLACE] + list(args),
                          capture_output=True, text=True, env=env)


def run_tests(tmp):
    mod = load_replace()

    # ---- same volume: backup is a hard link sharing the data before the swap
    d, orig_dir, fixed_dir, orig, fixed, jl = make_fixture(tmp, "hardlink")
    bk = os.path.join(d, "backup")
    orig_sha = sha(orig)
    fixed_sha = sha(fixed)
    before_orig_ino = os.stat(orig).st_ino
    seen = []
    real_replace = os.replace

    def spy_replace(src, dst):
        # at the swap, original and backup must share the same inode/data
        if os.path.isdir(bk):
            entries = [os.path.join(bk, n) for n in os.listdir(bk)
                       if n != "replace-log.jsonl"]
            seen.append((len(entries),
                         bool(entries) and os.path.samefile(orig, entries[0]),
                         bool(entries) and os.stat(orig).st_ino == os.stat(entries[0]).st_ino))
        return real_replace(src, dst)

    mod.os.replace = spy_replace
    try:
        rc, out, err = call_inproc(mod, [orig, fixed, "--expect-sha256", orig_sha,
                                         "--from-jsonl", jl, "--backup-dir", bk])
    finally:
        mod.os.replace = real_replace
    rec = json.loads(out.splitlines()[0]) if rc == 0 and out.strip() else {}
    backup = rec.get("backup") or ""
    ok("hardlink: replace succeeds", rc == 0 and sha(orig) == fixed_sha,
       "rc=%s err=%s" % (rc, err[-300:]))
    ok("hardlink: backup and original shared the data before the swap",
       seen and seen[0][0] == 1 and seen[0][1] and seen[0][2],
       repr(seen))
    ok("hardlink: backup keeps the original SHA-256 after the swap",
       backup and os.path.isfile(backup) and sha(backup) == orig_sha
       and os.stat(backup).st_ino == before_orig_ino,
       repr(rec))
    ok("hardlink: backup mode recorded as hardlink",
       rec.get("backup_mode") == "hardlink", repr(rec))
    ok("hardlink: fixed file stays by default", os.path.isfile(fixed))

    # ---- --move-fixed: two files (backup + repaired), not three
    d, orig_dir, fixed_dir, orig, fixed, jl = make_fixture(tmp, "movefixed")
    orig_sha = sha(orig)
    fixed_sha = sha(fixed)
    rc, out, err = call_inproc(mod, [orig, fixed, "--expect-sha256", orig_sha,
                                     "--from-jsonl", jl, "--move-fixed"])
    rec = json.loads(out.splitlines()[0]) if rc == 0 and out.strip() else {}
    files = []
    for base, dirs, names in os.walk(d):
        for n in names:
            if n != "diagnose.jsonl" and n != "replace-log.jsonl":
                files.append(os.path.join(base, n))
    logp = os.path.join(orig_dir, "media-repair-backup", "replace-log.jsonl")
    logline = {}
    if os.path.isfile(logp):
        with open(logp, encoding="utf-8") as fh:
            lines = [json.loads(x) for x in fh if x.strip()]
            logline = lines[-1] if lines else {}
    ok("--move-fixed: replaces and removes the repaired file (same volume)",
       rc == 0 and sha(orig) == fixed_sha and not os.path.exists(fixed),
       "rc=%s err=%s" % (rc, err[-300:]))
    ok("--move-fixed: leaves two files (backup + repaired), not three",
       len(files) == 2 and any(os.path.basename(f).endswith("__clip.bin") for f in files)
       and orig in files, repr(files))
    ok("--move-fixed: recorded in replace-log.jsonl",
       rec.get("move_fixed") is True and logline.get("move_fixed") is True
       and logline.get("backup_mode") == "hardlink", repr((rec, logline)))

    # ---- link failure falls back to the verified copy
    d, orig_dir, fixed_dir, orig, fixed, jl = make_fixture(tmp, "nolink")
    orig_sha = sha(orig)
    fixed_sha = sha(fixed)
    real_link = os.link

    def no_link(a, b):
        raise OSError(errno.EPERM, "Operation not permitted")

    mod.os.link = no_link
    try:
        rc, out, err = call_inproc(mod, [orig, fixed, "--expect-sha256", orig_sha,
                                         "--from-jsonl", jl])
    finally:
        mod.os.link = real_link
    rec = json.loads(out.splitlines()[0]) if rc == 0 and out.strip() else {}
    backup = rec.get("backup") or ""
    ok("link failure: falls back to a verified copy backup",
       rc == 0 and backup and os.path.isfile(backup) and sha(backup) == orig_sha
       and sha(orig) == fixed_sha and rec.get("backup_mode") == "copy",
       "rc=%s rec=%s err=%s" % (rc, rec, err[-300:]))

    # ---- RENAME-FALLBACK #647: Windows "not supported" link errors (1/50 -> EINVAL)
    class _WinError(OSError):
        def __init__(self, winerror):
            super().__init__(errno.EIO, "simulated Windows not-supported error")
            self.winerror = winerror

    for label, exc in (("einval", OSError(errno.EINVAL, "Invalid argument")),
                       ("win1", _WinError(1)), ("win50", _WinError(50))):
        d, orig_dir, fixed_dir, orig, fixed, jl = make_fixture(tmp, "nolink-" + label)
        orig_sha = sha(orig)
        fixed_sha = sha(fixed)

        def no_link(a, b, one=exc):
            raise one

        mod.os.link = no_link
        try:
            rc, out, err = call_inproc(mod, [orig, fixed, "--expect-sha256", orig_sha,
                                             "--from-jsonl", jl])
        except Exception as exc2:  # noqa: BLE001 - report as check failure
            rc, out, err = -1, "", "raised %r" % (exc2,)
        finally:
            mod.os.link = real_link
        rec = json.loads(out.splitlines()[0]) if rc == 0 and out.strip() else {}
        backup = rec.get("backup") or ""
        ok("#647 link failure (%s): falls back to a verified copy backup" % label,
           rc == 0 and backup and os.path.isfile(backup) and sha(backup) == orig_sha
           and sha(orig) == fixed_sha and rec.get("backup_mode") == "copy",
           "rc=%s rec=%s err=%s" % (rc, rec, err[-300:]))

    # ---- cross-volume backup also uses the verified copy (volume seam)
    d, orig_dir, fixed_dir, orig, fixed, jl = make_fixture(tmp, "crossbackup")
    bk = os.path.join(d, "otherdrive")
    os.makedirs(bk)
    orig_sha = sha(orig)
    fixed_sha = sha(fixed)
    old = os.environ.copy()
    try:
        os.environ.update(env_with(volumes=[[orig_dir, "vol-src"], [bk, "vol-bk"]]))
        rc, out, err = call_inproc(mod, [orig, fixed, "--expect-sha256", orig_sha,
                                         "--from-jsonl", jl, "--backup-dir", bk])
    finally:
        os.environ.clear()
        os.environ.update(old)
    rec = json.loads(out.splitlines()[0]) if rc == 0 and out.strip() else {}
    backup = rec.get("backup") or ""
    ok("cross-volume backup: kept the verified copy, not a hard link",
       rc == 0 and backup and sha(backup) == orig_sha and sha(orig) == fixed_sha
       and rec.get("backup_mode") == "copy", repr(rec) + err[-200:])

    # ---- failure between link and swap: original stays, no stray backup
    d, orig_dir, fixed_dir, orig, fixed, jl = make_fixture(tmp, "swapfail")
    orig_sha = sha(orig)
    orig_bytes = open(orig, "rb").read()
    real_replace = os.replace

    def fail_replace(a, b):
        raise OSError("simulated swap failure")

    mod.os.replace = fail_replace
    crashed = None
    try:
        call_inproc(mod, [orig, fixed, "--expect-sha256", orig_sha,
                          "--from-jsonl", jl])
        crash_ok = False
    except OSError as exc:
        crashed = exc
        crash_ok = True
    finally:
        mod.os.replace = real_replace
    bk = os.path.join(orig_dir, "media-repair-backup")
    stray = []
    if os.path.isdir(bk):
        stray = [n for n in os.listdir(bk) if n != "replace-log.jsonl"]
    temps = [n for n in os.listdir(orig_dir) if n.startswith(".media-repair-")]
    ok("swap failure: exception reported, original unchanged, no stray backup/temp",
       crash_ok and open(orig, "rb").read() == orig_bytes and sha(orig) == orig_sha
       and not stray and not temps and not os.path.exists(os.path.join(bk, "replace-log.jsonl")),
       "crash=%r stray=%r temps=%r" % (crashed, stray, temps))

    # ---- free space check refuses with the numbers before changing anything
    d, orig_dir, fixed_dir, orig, fixed, jl = make_fixture(tmp, "nospace")
    orig_sha = sha(orig)
    orig_bytes = open(orig, "rb").read()
    env = env_with(free=1)
    r = run_cli([orig, fixed, "--expect-sha256", orig_sha, "--from-jsonl", jl], env=env)
    ok("space: replace refuses when free space is too small (exit 1)",
       r.returncode == 1 and "REFUSED" in (r.stderr + r.stdout),
       "rc=%s out=%s err=%s" % (r.returncode, r.stdout[-200:], r.stderr[-400:]))
    ok("space: refusal prints numbers (bytes/GiB) and changes nothing",
       "GiB" in (r.stderr + r.stdout)
       and open(orig, "rb").read() == orig_bytes
       and not os.path.isdir(os.path.join(orig_dir, "media-repair-backup"))
       and os.path.isfile(fixed),
       "err=%s" % r.stderr[-400:])

    # ---- --move-fixed across volumes: copy, verify, then remove fixed
    d, orig_dir, fixed_dir, orig, fixed, jl = make_fixture(tmp, "movefixed-xvol")
    orig_sha = sha(orig)
    fixed_sha = sha(fixed)
    old = os.environ.copy()
    try:
        os.environ.update(env_with(free=10 * GIB,
                                   volumes=[[orig_dir, "vol-a"], [fixed_dir, "vol-b"]]))
        rc, out, err = call_inproc(mod, [orig, fixed, "--expect-sha256", orig_sha,
                                         "--from-jsonl", jl, "--move-fixed"])
    finally:
        os.environ.clear()
        os.environ.update(old)
    rec = json.loads(out.splitlines()[0]) if rc == 0 and out.strip() else {}
    ok("--move-fixed cross-volume: copies, verifies, swaps and removes fixed",
       rc == 0 and sha(orig) == fixed_sha and not os.path.exists(fixed)
       and rec.get("move_fixed") is True, repr(rec) + err[-200:])

    # ---- SKILL.md: space costs per option, never suggest --no-backup to save space
    skill = open(os.path.join(ROOT, "skills", "media-repair", "SKILL.md"),
                 encoding="utf-8").read()
    low = skill.lower()
    ok("docs: SKILL documents --move-fixed and space used by each option",
       "--move-fixed" in skill and "space" in low
       and "no-backup" in low
       and ("never" in low or "não" in low.lower()),
       "missing --move-fixed / space wording")


def main():
    tmp = tempfile.mkdtemp(prefix="repair-storage-tests-")
    try:
        run_tests(tmp)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    print("\n%s failure(s)" % fails)
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
