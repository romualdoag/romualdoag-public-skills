#!/usr/bin/env python3
"""Unit tests for the shared content cache + whole-unit skip helper (X03, card #58).

Synthetic temp files only. Standard library only.
Run: python3 -I tests/test_shared_cache.py   (exit 0 = pass)
Also runs inside tests/check_repo.py (repo consistency, CI).
"""
import hashlib
import json
import os
import shutil
import sqlite3
import sys
import tempfile
import threading
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "shared"))
import medialib as ml  # noqa: E402


def _w(path, data=b"x" * 100):
    with open(path, "wb") as fh:
        fh.write(data)


def _old(path, minutes=60):
    t = time.time() - minutes * 60
    os.utime(path, (t, t))


def t_cache_roundtrip(fail, tmp):
    p = os.path.join(tmp, "a.bin")
    _w(p)
    _old(p)
    c = ml.SharedCache(os.path.join(tmp, "c.sqlite3"))
    c.put(p, "k", {"a": [1, 2]}, {"exiftool": "13.25"})
    got = c.get(p, "k", {"exiftool": "13.25"})
    if got != {"a": [1, 2]}:
        fail("cache roundtrip: got %r" % (got,))
    c.close()


def t_invalidate_on_change(fail, tmp):
    p = os.path.join(tmp, "b.bin")
    _w(p)
    _old(p)
    c = ml.SharedCache(os.path.join(tmp, "c.sqlite3"))
    c.put(p, "k", "v1", {"t": 1})
    with open(p, "ab") as fh:
        fh.write(b"more")
    if c.get(p, "k", {"t": 1}) is not None:
        fail("cache must miss after the content changed")
    c.put(p, "k", "v2", {"t": 1})
    _old(p, minutes=120)  # same size, other mtime
    if c.get(p, "k", {"t": 1}) is not None:
        fail("cache must miss after mtime changed (same size)")
    c.close()


def t_versions_scope(fail, tmp):
    p = os.path.join(tmp, "c.bin")
    _w(p)
    _old(p)
    c = ml.SharedCache(os.path.join(tmp, "c.sqlite3"))
    c.put(p, "k", "v1", {"exiftool": "13.25"})
    if c.get(p, "k", {"exiftool": "12.0"}) is not None:
        fail("cache must miss when tool versions differ")
    if c.get(p, "k", {"exiftool": "13.25"}) != "v1":
        fail("cache must hit with the same tool versions (dict order free)")
    c.put(p, "k", "v1", {"exiftool": "13.25"})
    if c.get(p, "k", {"exiftool": "13.25"}) != "v1":
        fail("dict key order must not matter")
    c.close()


def t_missing_and_memory(fail, tmp):
    c = ml.SharedCache(os.path.join(tmp, "c.sqlite3"))
    if c.get(os.path.join(tmp, "nope.bin"), "k") is not None:
        fail("missing file must be a miss, not an error")
    c.close()
    m = ml.SharedCache(None)  # memory-only: never stores, never crashes
    p = os.path.join(tmp, "m.bin")
    _w(p)
    m.put(p, "k", "v")
    if m.get(p, "k") is not None:
        fail("memory-only cache must always miss")
    m.commit()
    m.close()


def t_realpath_keying(fail, tmp):
    p = os.path.join(tmp, "r.bin")
    _w(p)
    _old(p)
    link = os.path.join(tmp, "link.bin")
    try:
        os.symlink(p, link)
    except OSError:
        return  # no symlinks here: skip
    c = ml.SharedCache(os.path.join(tmp, "c.sqlite3"))
    c.put(p, "k", "v", {"t": 1})
    if c.get(link, "k", {"t": 1}) != "v":
        fail("cache key must be the realpath: symlink must hit the target entry")
    c.close()


def t_persists(fail, tmp):
    p = os.path.join(tmp, "p.bin")
    _w(p)
    _old(p)
    db = os.path.join(tmp, "c.sqlite3")
    c = ml.SharedCache(db)
    c.put(p, "k", "v", {"t": 1})
    c.commit()
    c.close()
    c2 = ml.SharedCache(db)
    if c2.get(p, "k", {"t": 1}) != "v":
        fail("committed entries must survive close/reopen")
    c2.close()


def t_threads(fail, tmp):
    db = os.path.join(tmp, "c.sqlite3")
    c = ml.SharedCache(db)
    errs = []

    def worker(n):
        try:
            p = os.path.join(tmp, "t%d.bin" % n)
            _w(p, ("data-%d" % n).encode() * 10)
            _old(p)
            c.put(p, "k", n, {"t": 1})
            if c.get(p, "k", {"t": 1}) != n:
                errs.append(n)
        except Exception as exc:  # noqa: BLE001
            errs.append(repr(exc))

    ts = [threading.Thread(target=worker, args=(n,)) for n in range(8)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    c.close()
    if errs:
        fail("threaded put/get failed: %r" % (errs,))


def t_sha256_cached(fail, tmp):
    p = os.path.join(tmp, "s.bin")
    _w(p, b"content")
    _old(p)
    c = ml.SharedCache(os.path.join(tmp, "c.sqlite3"))
    want = hashlib.sha256(b"content").hexdigest()
    if ml.sha256_cached(c, p) != want:
        fail("sha256_cached must hash the file")
    c.stats["miss"].clear()
    c.stats["hit"].clear()
    ml.sha256_cached(c, p)
    if c.misses("sha256") != 0 or c.hits("sha256") != 1:
        fail("second sha256 of an unchanged file must be a cache hit (stats %r)" % (c.stats,))
    with open(p, "ab") as fh:
        fh.write(b"x")
    if ml.sha256_cached(c, p) == want:
        fail("sha256 must be recomputed after the file changed")
    c.close()


def t_exiftool_cached(fail, tmp):
    if not shutil.which("exiftool"):
        print("skip exiftool cache test (no exiftool)")
        return
    p = os.path.join(tmp, "e.jpg")
    import subprocess
    r = subprocess.run(["ffmpeg", "-nostdin", "-hide_banner", "-v", "error", "-y",
                        "-f", "lavfi", "-i", "color=red:size=32x24", "-frames:v", "1", p],
                       capture_output=True)
    if r.returncode != 0:
        print("skip exiftool cache test (no ffmpeg)")
        return
    _old(p)
    c = ml.SharedCache(os.path.join(tmp, "c.sqlite3"))
    rows1 = ml.exiftool_json_cached(c, [p])
    rows0 = {k: ml._stable_row(v) for k, v in ml.exiftool_json([p]).items()}
    if rows1 != rows0:
        fail("cached exiftool rows must equal a direct read")
    c.stats["miss"].clear()
    c.stats["hit"].clear()
    ml.exiftool_json_cached(c, [p])
    if c.misses("exiftool") != 0:
        fail("second read of an unchanged file must not re-run exiftool (stats %r)" % (c.stats,))
    c.close()


def t_unit_skip(fail, tmp):
    a = os.path.join(tmp, "u1.jpg")
    b = os.path.join(tmp, "u2.jpg")
    _w(a)
    _w(b)
    _old(a, minutes=120)
    _old(b, minutes=120)
    if ml.unit_skip_reason([a, b], min_age_s=600) is not None:
        fail("a settled unit must not be skipped")
    if ml.unit_skip_reason([], min_age_s=600) is not None:
        fail("an empty unit must not be skipped")
    if ml.unit_skip_reason([a, os.path.join(tmp, "gone.jpg")], min_age_s=600) is not None:
        fail("missing members are ignored, not a skip")
    r = ml.unit_skip_reason([a, b], min_age_s=600 * 60 * 24)
    if r is None or "min ago" not in r:
        fail("a young member must hold back the whole unit, got %r" % (r,))
    if ml.unit_skip_reason([b], min_age_s=0) is not None:
        fail("min_age 0 disables the freshness gate")
    # pure sparse stub = cloud placeholder (needs a FS that reports holes as 0 blocks:
    # tmpfs works; some copy-on-write datasets always report 1 - then skip gracefully)
    stub_dir = tmp
    for cand in ("/tmp", "/dev/shm"):
        try:
            probe = os.path.join(cand, "x03blocks%d" % os.getpid())
            open(probe, "wb").close()
            os.truncate(probe, 5_000_000)
            zero = os.stat(probe).st_blocks == 0
            os.unlink(probe)
            if zero:
                stub_dir = tempfile.mkdtemp(prefix="x03stub-", dir=cand)
                break
        except OSError:
            continue
    s = os.path.join(stub_dir, "stub.mov")
    with open(s, "wb") as fh:
        fh.truncate(5_000_000)
    if os.stat(s).st_blocks == 0:
        if not ml.is_placeholder(s):
            fail("sparse stub must count as a cloud placeholder")
        r = ml.unit_skip_reason([a, s], min_age_s=0)
        if r is None or "placeholder" not in r or "whole unit" not in r:
            fail("a placeholder member must hold back the whole unit, got %r" % (r,))
    else:
        print("skip placeholder stub test (this FS allocates blocks on truncate)")
    if stub_dir != tmp:
        shutil.rmtree(stub_dir, ignore_errors=True)
    if ml.is_placeholder(a):
        fail("a fully local file is not a placeholder")
    if ml.is_placeholder(os.path.join(tmp, "gone.jpg")):
        fail("a missing file is not a placeholder")


def t_default_path(fail, tmp):
    os.environ["XDG_CACHE_HOME"] = tmp
    try:
        p = ml.default_cache_path()
    finally:
        del os.environ["XDG_CACHE_HOME"]
    if p != os.path.join(tmp, "media-tools", "shared-cache.sqlite3"):
        fail("default cache path must live under XDG_CACHE_HOME, got %r" % (p,))


def run_all():
    """Run every check; return a list of failure messages (like test_doctor)."""
    failures = []

    def fail(msg):
        failures.append("test_shared_cache: " + msg)

    tmp = tempfile.mkdtemp(prefix="shared-cache-test-")
    try:
        t_cache_roundtrip(fail, tmp)
        t_invalidate_on_change(fail, tmp)
        t_versions_scope(fail, tmp)
        t_missing_and_memory(fail, tmp)
        t_realpath_keying(fail, tmp)
        t_persists(fail, tmp)
        t_threads(fail, tmp)
        t_sha256_cached(fail, tmp)
        t_exiftool_cached(fail, tmp)
        t_unit_skip(fail, tmp)
        t_default_path(fail, tmp)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    return failures


def main():
    failures = run_all()
    for f in failures:
        print("FAIL: " + f)
    print("test_shared_cache: %d failure(s)" % len(failures))
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
