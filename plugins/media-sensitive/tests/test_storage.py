#!/usr/bin/env python3
"""STORAGE-MOVE / STORAGE-PREFLIGHT tests for media-sensitive (#524, #526).

Synthetic files only; no models needed. Simulates free space and volumes with
SPACE_PLAN_TEST_FREE / SPACE_PLAN_TEST_VOLUMES.
Run: python3 -I plugins/media-sensitive/tests/test_storage.py
Called from plugins/media-sensitive/tests/run_tests.py.
"""
import errno
import hashlib
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPTS = os.path.join(ROOT, "skills", "media-sensitive", "scripts")
APPLY = os.path.join(SCRIPTS, "apply.py")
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


def load_apply():
    sys.path.insert(0, SCRIPTS)
    spec = importlib.util.spec_from_file_location("sensitive_apply_storage", APPLY)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def snapshot(root):
    out = {}
    if not os.path.isdir(root):
        return out
    for base, dirs, files in os.walk(root):
        dirs.sort()
        for name in sorted(files):
            p = os.path.join(base, name)
            out[os.path.relpath(p, root).replace(os.sep, "/")] = sha(p)
    return out


def write_plan(path, root, rels):
    from_units = []
    for idx, rel in enumerate(rels):
        p = os.path.join(root, *rel.split("/"))
        os.makedirs(os.path.dirname(p), exist_ok=True)
        if not os.path.exists(p):
            with open(p, "wb") as fh:
                fh.write(("flagged-%d-" % idx).encode() * 100)
        st = os.stat(p)
        rec = {"path": p, "rel": os.path.relpath(p, root).replace(os.sep, "/"),
               "role": "image", "size": st.st_size, "mtime_ns": st.st_mtime_ns,
               "sha256": sha(p)}
        from_units.append({
            "id": "u%d" % idx, "tier": "sensitive", "files": [rec], "sidecars": [],
            "frames": [], "notes": [], "capture_date": "2021-05-01T12:00:00"})
    plan = {"schema": 1, "tool": "media-sensitive", "version": "t",
            "settings": {"references": []}, "summary": {}, "units": from_units,
            "skipped": []}
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(plan, fh)
    return plan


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
    ap = load_apply()

    # ---- link failure: moved without a second full copy
    for case, cross, want_max in (("same-volume", False, 0), ("cross-volume", True, 1)):
        w = os.path.join(tmp, "nocopy-" + case)
        os.makedirs(w)
        src = os.path.join(w, "src.jpg")
        dst = os.path.join(w, "out", "dst.jpg")
        os.makedirs(os.path.dirname(dst))
        data = b"link-failure-payload" * 50
        with open(src, "wb") as fh:
            fh.write(data)
        digest = hashlib.sha256(data).hexdigest()
        calls = {"n": 0}
        real_cf = shutil.copyfileobj
        real_link = os.link
        real_same = ap.same_device

        def counting_cf(fsrc, fdst, *a, **kw):
            calls["n"] += 1
            return real_cf(fsrc, fdst, *a, **kw)

        def nolink(a, b):
            raise OSError(errno.EPERM, "Operation not permitted")

        shutil.copyfileobj = counting_cf
        os.link = nolink
        if cross:
            ap.same_device = lambda a, b: False
        err = None
        try:
            ap.move_file(src, dst, digest)
        except Exception as exc:  # noqa: BLE001 - report as check failure
            err = exc
        finally:
            shutil.copyfileobj = real_cf
            os.link = real_link
            ap.same_device = real_same
        ok("link failure (%s): moved without a second full copy" % case,
           err is None and calls["n"] <= want_max
           and open(dst, "rb").read() == data and not os.path.exists(src)
           and os.listdir(os.path.dirname(dst)) == ["dst.jpg"],
           "err=%r copy_calls=%d left=%s" % (err, calls["n"],
                                             os.listdir(os.path.dirname(dst))))

    # ---- RENAME-FALLBACK #647: Windows not-supported link errors (1/50 -> EINVAL)
    class _WinError(OSError):
        def __init__(self, winerror):
            super().__init__(errno.EIO, "simulated Windows not-supported error")
            self.winerror = winerror

    for label, exc in (("einval", OSError(errno.EINVAL, "Invalid argument")),
                       ("win1", _WinError(1)), ("win50", _WinError(50))):
        w = os.path.join(tmp, "nolink-" + label)
        os.makedirs(w)
        src = os.path.join(w, "src.jpg")
        dst = os.path.join(w, "out", "dst.jpg")
        os.makedirs(os.path.dirname(dst))
        data = b"link-error-payload" * 10
        with open(src, "wb") as fh:
            fh.write(data)
        digest = hashlib.sha256(data).hexdigest()
        real_link = os.link
        real_same = ap.same_device

        def fail_link(a, b, one=exc):
            raise one

        os.link = fail_link
        ap.same_device = lambda a, b: True
        err = None
        try:
            ap.move_file(src, dst, digest)
        except Exception as exc2:  # noqa: BLE001 - report as check failure
            err = exc2
        finally:
            os.link = real_link
            ap.same_device = real_same
        ok("#647 link error (%s): same-volume rename fallback moves the file" % label,
           err is None and open(dst, "rb").read() == data and not os.path.exists(src),
           "err=%r" % (err,))

    # ---- same-volume link failure with wrong digest: refused, source restored
    w = os.path.join(tmp, "wrongdigest")
    os.makedirs(w)
    src = os.path.join(w, "src.jpg")
    dst = os.path.join(w, "out", "dst.jpg")
    data = b"wrong-digest-payload"
    with open(src, "wb") as fh:
        fh.write(data)
    real_link = os.link

    def nolink2(a, b):
        raise OSError(errno.EPERM, "Operation not permitted")

    os.link = nolink2
    err = None
    try:
        ap.move_file(src, dst, "0" * 64)
    except Exception as exc:  # noqa: BLE001
        err = exc
    finally:
        os.link = real_link
    ok("link failure (same-volume): wrong digest refused, source intact",
       isinstance(err, RuntimeError) and not os.path.exists(dst)
       and open(src, "rb").read() == data, repr(err))

    # ---- cross-volume destination that does not fit: refused with zero changes
    w = os.path.join(tmp, "space")
    lib = os.path.join(w, "lib")
    out = os.path.join(w, "out")
    dest = os.path.join(w, "dest")
    os.makedirs(out)
    plan_path = os.path.join(out, "plan.json")
    write_plan(plan_path, lib, ["2021/IMG_0001.jpg", "misc/solo.jpg"])
    before = snapshot(lib)
    env = env_with(free=1, volumes=[[lib, "vol-src"], [dest, "vol-dst"]])
    r = subprocess.run([sys.executable, "-I", APPLY, plan_path,
                        "--disposition", "move", "--dest", dest, "--apply"],
                       capture_output=True, text=True, env=env)
    ok("space: cross-volume destination that does not fit is refused (exit 1)",
       r.returncode == 1 and "not enough free space" in (r.stdout + r.stderr),
       "rc=%s out=%s err=%s" % (r.returncode, r.stdout[-300:], r.stderr[-300:]))
    ok("space: refusal prints numbers/free space",
       "GiB" in (r.stdout + r.stderr) and "free" in (r.stdout + r.stderr),
       (r.stdout + r.stderr)[-400:])
    ok("space: refusal changed zero files (no dest, no journal, no mapping)",
       snapshot(lib) == before and snapshot(dest) == {}
       and not os.path.exists(os.path.join(out, "journal.jsonl"))
       and not os.path.exists(os.path.join(out, "mapping.csv")),
       "%s %s" % (os.listdir(out), snapshot(dest)))

    # same-volume move needs no extra space: not refused on a full disk
    w2 = os.path.join(tmp, "samevol")
    lib2, out2, dest2 = os.path.join(w2, "lib"), os.path.join(w2, "out"), os.path.join(w2, "dest")
    os.makedirs(out2)
    plan2 = os.path.join(out2, "plan.json")
    write_plan(plan2, lib2, ["2021/IMG_0002.jpg"])
    r = subprocess.run([sys.executable, "-I", APPLY, plan2,
                        "--disposition", "move", "--dest", dest2, "--apply"],
                       capture_output=True, text=True, env=env_with(free=1))
    moved = snapshot(dest2)
    ok("space: same-volume move is not blocked by the free-space check",
       r.returncode == 0 and len(moved) == 1
       and tree_empty(lib2), "rc=%s out=%s err=%s" % (r.returncode, r.stdout[-300:], r.stderr[-300:]))

    # ---- PATH-ALIAS #648: reference guard follows directory identity
    w = os.path.join(tmp, "refalias")
    lib = os.path.join(w, "lib")
    os.makedirs(lib)
    keep = os.path.join(lib, "keep.jpg")
    with open(keep, "wb") as fh:
        fh.write(b"reference-bytes" * 8)
    alias_lib = os.path.join(w, "hostname-alias", "lib")
    real_stat = os.stat

    def fake_stat(path, *a, **kw):
        try:
            p = os.path.abspath(os.fspath(path))
        except TypeError:
            return real_stat(path, *a, **kw)
        if p == alias_lib:
            return real_stat(lib, *a, **kw)
        if p == os.path.join(alias_lib, "keep.jpg"):
            return real_stat(keep, *a, **kw)
        return real_stat(path, *a, **kw)

    ap.ml.os.stat = fake_stat
    try:
        protected = ap.is_under(os.path.join(alias_lib, "keep.jpg"), lib)
    finally:
        ap.ml.os.stat = real_stat
    ok("#648 PATH-ALIAS: reference guard matches the folder by directory identity",
       protected is True, repr(protected))

    # ---- SKILL.md: rename uses no extra space; move only costs across volumes
    skill = open(os.path.join(ROOT, "skills", "media-sensitive", "SKILL.md"),
                 encoding="utf-8").read()
    low = skill.lower()
    ok("docs: SKILL says rename uses no extra space and move only costs across volumes",
       "extra space" in low and "rename" in low and "move" in low
       and ("across volumes" in low or "another volume" in low),
       "missing space sentence")


def tree_empty(root):
    return not [p for p in snapshot(root)]


def main():
    tmp = tempfile.mkdtemp(prefix="sens-storage-tests-")
    try:
        run_tests(tmp)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    print("\n%s failure(s)" % fails)
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
