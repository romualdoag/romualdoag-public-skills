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
        print("SKIP: exiftool not installed (exiftool cache test)")
        return
    if not shutil.which("ffmpeg"):
        print("SKIP: ffmpeg not installed (exiftool cache test)")
        return
    p = os.path.join(tmp, "e.jpg")
    import subprocess
    r = subprocess.run(["ffmpeg", "-nostdin", "-hide_banner", "-v", "error", "-y",
                        "-f", "lavfi", "-i", "color=red:size=32x24", "-frames:v", "1", p],
                       capture_output=True)
    if r.returncode != 0:
        print("SKIP: ffmpeg could not generate the fixture (exiftool cache test)")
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


def t_exif_key_tags(fail, tmp):
    """P6: the exiftool cache key must include the requested tag list (#634)."""
    base = ml._exif_key(None)
    if base != ml._exif_key(ml.EXIF_TAGS):
        fail("default exiftool key must hash EXIF_TAGS")
    if base == ml._exif_key(ml.EXIF_TAGS + ["-Encoder"]):
        fail("exiftool key must change when an extra tag is requested")
    if base == ml._exif_key(ml.EXIF_TAGS + ["-Android*"]):
        fail("exiftool key must change for the Android wildcard tag")
    if ml._exif_key(["-Make"]) == ml._exif_key(["-Model"]):
        fail("exiftool key must hash the tag names, not only their count")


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
    # tmpfs works; some copy-on-write datasets always report 1 - then skip gracefully.
    # Windows has no st_blocks at all: the sparse half of this test is skipped there.
    stub_dir = tmp
    sparse_cands = [tempfile.gettempdir()] if os.name == "nt" else ["/tmp", "/dev/shm"]
    for cand in sparse_cands:
        try:
            probe = os.path.join(cand, "x03blocks%d" % os.getpid())
            open(probe, "wb").close()
            os.truncate(probe, 5_000_000)
            zero = getattr(os.stat(probe), "st_blocks", 1) == 0
            os.unlink(probe)
            if zero:
                stub_dir = tempfile.mkdtemp(prefix="x03stub-", dir=cand)
                break
        except OSError:
            continue
    s = os.path.join(stub_dir, "stub.mov")
    with open(s, "wb") as fh:
        fh.truncate(5_000_000)
    if getattr(os.stat(s), "st_blocks", 1) == 0:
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
    prev = os.environ.get("XDG_CACHE_HOME")
    os.environ["XDG_CACHE_HOME"] = tmp
    try:
        p = ml.default_cache_path()
    finally:
        if prev is None:
            del os.environ["XDG_CACHE_HOME"]
        else:
            os.environ["XDG_CACHE_HOME"] = prev
    if p != os.path.join(tmp, "media-tools", "shared-cache.sqlite3"):
        fail("default cache path must live under XDG_CACHE_HOME, got %r" % (p,))


def t_change_during_read(fail, tmp):
    p = os.path.join(tmp, "grow.bin")
    _w(p, b"A" * 100)
    _old(p)
    c = ml.SharedCache(os.path.join(tmp, "c.sqlite3"))
    if ml.sha256_cached(c, p) != hashlib.sha256(b"A" * 100).hexdigest():
        fail("setup: first hash must be of the file content")
    with open(p, "ab") as fh:
        fh.write(b"C" * 50)
    _old(p)  # settled, so only the mid-read guard can save this entry
    mid = hashlib.sha256(b"A" * 100 + b"C" * 50).hexdigest()
    orig = ml.sha256_file

    def sneaky(path):
        h = orig(path)
        with open(path, "ab") as fh:  # the file grows AFTER it was hashed
            fh.write(b"B" * 100)
        return h

    ml.sha256_file = sneaky
    try:
        got = ml.sha256_cached(c, p)
    finally:
        ml.sha256_file = orig
    if got != mid:
        fail("hash must come from the bytes that were read, got %r" % (got,))
    if c.get(p, "sha256") is not None:
        fail("a file that changed while it was hashed must not be cached (TOCTOU)")
    final = hashlib.sha256(b"A" * 100 + b"C" * 50 + b"B" * 100).hexdigest()
    if ml.sha256_cached(c, p) != final:
        fail("after a mid-read change the next hash must reflect the new content")
    c.close()


def t_same_size_same_mtime(fail, tmp):
    if os.name == "nt":
        # Windows st_ctime is the birth time, not the change time: a same-size edit
        # with a restored mtime leaves the whole guard tuple unchanged, so the
        # ctime/inode guard cannot fire there. Skipped (POSIX-only behaviour).
        print("skip same-size same-mtime test (Windows st_ctime is birthtime)")
        return
    p = os.path.join(tmp, "same.bin")
    _w(p, b"A" * 100)
    _old(p)
    c = ml.SharedCache(os.path.join(tmp, "c.sqlite3"))
    h1 = ml.sha256_cached(c, p)
    before = os.stat(p)
    time.sleep(0.05)  # coarse filesystem timestamp ticks can repeat back-to-back
    with open(p, "r+b") as fh:  # same size, new content
        fh.seek(0)
        fh.write(b"B")
    os.utime(p, (before.st_atime, before.st_mtime))  # ... with the mtime restored
    if ml.sha256_cached(c, p) == h1:
        fail("same-size edit with restored mtime must miss (ctime/inode guard)")
    c.close()


def t_windows_change_time(fail, tmp):
    """#649: Windows st_ctime_ns is the creation time, not a change time.

    Simulated Windows: the stat's st_ctime_ns stays frozen (birth time) while
    the NTFS ChangeTime advances after a same-size edit with the mtime restored.
    The old code trusts st_ctime_ns and returns the stale cached SHA-256; the
    fixed identity uses the NTFS change time. When that query fails the file is
    untrusted: file_ident is None and nothing is served/stored from the cache.
    """
    import unittest.mock as mock
    p = os.path.join(tmp, "win_same.bin")
    q = os.path.join(tmp, "win_unavail.bin")
    _w(p, b"A" * 100)
    _w(q, b"Q" * 100)
    _old(p)
    _old(q)
    real_p, real_q = os.path.realpath(p), os.path.realpath(q)
    st_p, st_q = os.stat(p), os.stat(q)
    creation_ns = getattr(st_p, "st_ctime_ns", 0)
    change = {"ns": 1_600_000_000_000_000_000}
    c = ml.SharedCache(os.path.join(tmp, "win.sqlite3"))
    real_os_stat = os.stat

    class WinStat:
        def __init__(self, st):
            self._st = st

        def __getattr__(self, name):
            if name == "st_ctime_ns":
                return creation_ns  # Windows birth time: never moves on edit
            return getattr(self._st, name)

    def flat_stat(path, *args, **kwargs):
        st = real_os_stat(path, *args, **kwargs)
        try:
            rp = os.path.realpath(path)
        except (TypeError, OSError):
            rp = path
        if rp == real_p:
            return WinStat(st_p)
        if rp == real_q:
            return WinStat(st_q)
        return st

    try:
        with mock.patch.object(ml, "_IS_WINDOWS", True, create=True), \
                mock.patch.object(ml, "_win_change_time_ns",
                                  lambda path: change["ns"], create=True), \
                mock.patch.object(ml.os, "stat", flat_stat):
            h1 = ml.sha256_cached(c, p)
            id1 = ml.file_ident(p)
            if h1 != hashlib.sha256(b"A" * 100).hexdigest():
                fail("setup: first Windows hash must be of the file content")
            with open(p, "r+b") as fh:  # same size, new content
                fh.seek(0)
                fh.write(b"B")
            os.utime(p, ns=(st_p.st_atime_ns, st_p.st_mtime_ns))  # restore mtime
            change["ns"] += 1_000_000_000  # NTFS ChangeTime advances
            h2 = ml.sha256_cached(c, p)
            want = hashlib.sha256(b"B" + b"A" * 99).hexdigest()
            if h2 == h1:
                fail("Windows same-size edit with restored mtime returned the "
                     "stale cached SHA-256 (#649)")
            if h2 != want:
                fail("Windows same-size edit must hash the new bytes, got %r" % h2)
            id2 = ml.file_ident(p)
            if id1 is None or id2 is None or id1 == id2:
                fail("Windows file identity must change when the NTFS ChangeTime "
                     "advances even if the birth time is constant (#649)")
            # unavailable NTFS change time: never trust the birth time
            with mock.patch.object(ml, "_win_change_time_ns",
                                   lambda path: None, create=True):
                if c.put(q, "sha256", "stale") is not False:
                    fail("unavailable Windows change time must refuse cache puts")
                if c.get(q, "sha256") is not None:
                    fail("unavailable Windows change time must not serve cache rows")
                if ml.file_ident(q) is not None:
                    fail("unavailable Windows change time must make file_ident None")
                hq = ml.sha256_cached(c, q)
                if hq != hashlib.sha256(b"Q" * 100).hexdigest():
                    fail("untrusted file must still be hashed from its content")
    finally:
        c.close()


def t_windows_change_time_real(fail, tmp):
    """#649: exercise the real NTFS ChangeTime query on native Windows."""
    if os.name != "nt":
        print("skip real Windows ChangeTime test (not Windows)")
        return
    p = os.path.join(tmp, "win_real.bin")
    _w(p, b"A" * 100)
    _old(p)
    real = os.path.realpath(p)
    c1 = ml._win_change_time_ns(real)
    if c1 is None:
        fail("_win_change_time_ns returned None on native Windows (cache silently off)")
        return
    if abs(c1 / 1e9 - time.time()) > 300:
        fail("_win_change_time_ns is not near wall-clock time (epoch/unit bug): %r" % (c1,))
    c = ml.SharedCache(os.path.join(tmp, "win_real.sqlite3"))
    try:
        h1 = ml.sha256_cached(c, p)
        if h1 != hashlib.sha256(b"A" * 100).hexdigest():
            fail("setup: first native Windows hash must be of the file content")
        st = os.stat(p)
        time.sleep(0.05)
        with open(p, "r+b") as fh:  # same size, new content, mtime restored
            fh.seek(0)
            fh.write(b"B")
        os.utime(p, ns=(st.st_atime_ns, st.st_mtime_ns))
        if ml.sha256_cached(c, p) == h1:
            fail("real Windows same-size edit with restored mtime hit the stale hash (#649)")
        if not c.get(p, "sha256") or c.get(p, "sha256") == h1:
            fail("real Windows cache must not keep the stale hash after the edit")
    finally:
        c.close()


def t_windows_change_during_work(fail, tmp):
    """#649: a Windows edit that moves the NTFS ChangeTime while the hash is
    running must not be stored against the post-edit change time."""
    import unittest.mock as mock
    p = os.path.join(tmp, "win_mid.bin")
    _w(p, b"A" * 100)
    _old(p)
    real_p = os.path.realpath(p)
    st_p = os.stat(p)
    creation_ns = getattr(st_p, "st_ctime_ns", 0)
    change = {"ns": 1_600_000_000_000_000_000}
    c = ml.SharedCache(os.path.join(tmp, "win_mid.sqlite3"))
    real_os_stat = os.stat

    class WinStat:
        def __getattr__(self, name):
            if name == "st_ctime_ns":
                return creation_ns
            return getattr(st_p, name)

    def flat_stat(path, *args, **kwargs):
        st = real_os_stat(path, *args, **kwargs)
        try:
            rp = os.path.realpath(path)
        except (TypeError, OSError):
            rp = path
        return WinStat() if rp == real_p else st

    orig_hash = ml.sha256_file

    def sneaky(path):
        h = orig_hash(path)  # hash the old bytes, THEN edit the file in place
        with open(path, "r+b") as fh:
            fh.seek(0)
            fh.write(b"B")
        os.utime(path, ns=(st_p.st_atime_ns, st_p.st_mtime_ns))
        change["ns"] += 1_000_000_000
        return h

    try:
        with mock.patch.object(ml, "_IS_WINDOWS", True, create=True), \
                mock.patch.object(ml, "_win_change_time_ns",
                                  lambda path: change["ns"], create=True), \
                mock.patch.object(ml.os, "stat", flat_stat), \
                mock.patch.object(ml, "sha256_file", sneaky):
            h = ml.sha256_cached(c, p)
            if h != hashlib.sha256(b"A" * 100).hexdigest():
                fail("setup: Windows hash must come from the bytes read")
            if c.get(p, "sha256") is not None:
                fail("a Windows same-size edit during the read must not be cached "
                     "against the post-edit ChangeTime (#649)")
    finally:
        c.close()


def t_young_never_stored(fail, tmp):
    p = os.path.join(tmp, "young.bin")
    _w(p)  # mtime is now: still syncing/extracting
    c = ml.SharedCache(os.path.join(tmp, "c.sqlite3"))
    if c.put(p, "k", "v") is not False:
        fail("put of a young file must refuse (return False), not store")
    h = ml.sha256_cached(c, p)
    if c.get(p, "sha256") is not None:
        fail("the hash of a young file must be computed but never stored")
    if c.hits("sha256") != 0:
        fail("young file reads must never be hits, stats %r" % (c.stats,))
    _old(p)  # settled: caching works again
    ml.sha256_cached(c, p)
    if c.get(p, "sha256") != h:
        fail("settled files must be cached")
    c.close()


def t_parallel_scans(fail, tmp):
    db = os.path.join(tmp, "c.sqlite3")
    errs = []

    def holder():
        try:
            c = ml.SharedCache(db)
            p = os.path.join(tmp, "hold.bin")
            _w(p)
            _old(p)
            c.put(p, "k", "v")
            time.sleep(6)  # hold the write transaction open, like a long scan
            c.commit()
            c.close()
        except Exception as exc:  # noqa: BLE001
            errs.append("holder: %r" % (exc,))

    def writer():
        try:
            time.sleep(0.5)
            c = ml.SharedCache(db)
            p = os.path.join(tmp, "w.bin")
            _w(p)
            _old(p)
            c.put(p, "k2", "v2")  # must wait on the lock, never crash
            c.commit()
            if c.get(p, "k2") != "v2":
                errs.append("writer: entry lost")
            c.close()
        except Exception as exc:  # noqa: BLE001
            errs.append("writer: %r" % (exc,))

    th = threading.Thread(target=holder)
    tw = threading.Thread(target=writer)
    th.start()
    tw.start()
    th.join(60)
    tw.join(60)
    if th.is_alive() or tw.is_alive():
        fail("parallel scans deadlocked")
    if errs:
        fail("two scans sharing one cache file must not fail: %r" % (errs,))


def t_huge_stat(fail, tmp):
    # Windows NTFS file ids use the full unsigned 64 bits: the stat tuple must
    # fit the SQLite INTEGER range or every cache write crashes (OverflowError).
    import unittest.mock as mock
    p = os.path.join(tmp, "huge.bin")
    _w(p)
    _old(p)
    real = os.stat(p)

    class Huge:
        st_size = real.st_size
        st_mtime = real.st_mtime
        st_mtime_ns = real.st_mtime_ns
        st_ctime_ns = getattr(real, "st_ctime_ns", 0)
        st_ino = 1 << 70
        st_dev = 1 << 70

    tup = ml.SharedCache._stat_tuple(Huge())
    if any(v > (1 << 63) - 1 for v in tup):
        fail("stat tuple exceeds SQLite INTEGER: %r" % (tup,))
    c = ml.SharedCache(os.path.join(tmp, "c.sqlite3"))
    with mock.patch.object(os, "stat", return_value=Huge()):
        try:
            ok = c.put(p, "k", "v")
        except OverflowError as exc:
            fail("cache put with huge file ids raised OverflowError: %s" % exc)
            ok = None
        if ok is not True or c.get(p, "k") != "v":
            fail("cache must round-trip files with huge file ids")
    c.close()


def t_degrade_no_crash(fail, tmp):
    c = ml.SharedCache(tmp)  # a directory, not a file: unusable
    if not c.degraded:
        fail("an unusable cache path must degrade, not crash")
    if c.get(os.path.join(tmp, "nope"), "k") is not None:
        fail("a degraded cache must always miss")
    if c.put(os.path.join(tmp, "nope"), "k", "v") is not False:
        fail("a degraded cache must refuse puts")
    c.commit()
    c.close()  # must not raise
    if c.prune([tmp]) != 0:
        fail("prune on a degraded cache must be a no-op")
    blocker = os.path.join(tmp, "not-a-dir")
    _w(blocker)  # a regular file: building a cache dir under it fails on every OS
    c2 = ml.SharedCache(os.path.join(blocker, "c.sqlite3"))
    if not c2.degraded:
        fail("an unwritable cache dir must degrade, not crash")
    c2.close()


def t_wal_mode(fail, tmp):
    c = ml.SharedCache(os.path.join(tmp, "c.sqlite3"))
    try:
        mode = c.db.execute("PRAGMA journal_mode").fetchone()[0].lower()
    except (sqlite3.Error, TypeError):
        mode = "?"
    if mode != "wal":
        fail("cache must run in WAL mode for concurrent scans, got %r" % (mode,))
    c.close()


def t_prune(fail, tmp):
    db = os.path.join(tmp, "c.sqlite3")
    keep = os.path.join(tmp, "keep.bin")
    _w(keep)
    _old(keep)
    gone = os.path.join(tmp, "gone.bin")
    _w(gone)
    _old(gone)
    other_roots = [os.path.join(tmp, "unmounted")]  # never scanned: prune must not touch it
    c = ml.SharedCache(db)
    c.put(keep, "k", "v")
    c.put(gone, "k", "v")
    c.db.execute(  # a pre-version row (no _shared_cache marker): stale by definition
        "INSERT OR REPLACE INTO media_cache "
        "(path, size, mtime_ns, ctime_ns, ino, dev, versions, key, value) "
        "VALUES (?,?,?,?,?,?,?,?,?)",
        (os.path.realpath(keep),) + ml.SharedCache._stat_tuple(os.stat(keep)) + ("{}", "oldkey", '"old"'))
    c.commit()
    os.unlink(gone)
    n = c.prune([tmp])
    if n != 2:
        fail("prune must drop the missing-file row and the stale-version row, dropped %d" % n)
    if c.get(keep, "k") != "v":
        fail("prune must keep live rows")
    if c.db.execute("SELECT COUNT(*) FROM media_cache WHERE key='oldkey'").fetchone()[0] != 0:
        fail("stale-version rows must be deleted, not just missed")
    if c.db.execute("SELECT COUNT(*) FROM media_cache WHERE path=?", (os.path.realpath(gone),)).fetchone()[0] != 0:
        fail("rows of missing files must be deleted")
    if c.prune(other_roots) != 0:
        fail("prune limited to other roots must not touch this library's rows")
    c.close()


def t_symlink_exif(fail, tmp):
    if not shutil.which("exiftool") or not shutil.which("ffmpeg"):
        print("SKIP: exiftool/ffmpeg not installed (symlink exif cache test)")
        return
    import subprocess
    p = os.path.join(tmp, "e.jpg")
    r = subprocess.run(["ffmpeg", "-nostdin", "-hide_banner", "-v", "error", "-y",
                        "-f", "lavfi", "-i", "color=red:size=32x24", "-frames:v", "1", p],
                       capture_output=True)
    if r.returncode != 0:
        print("SKIP: ffmpeg could not generate the fixture (symlink exif cache test)")
        return
    _old(p)
    link = os.path.join(tmp, "link.jpg")
    try:
        os.symlink(p, link)
    except OSError:
        return  # no symlinks here: skip
    c = ml.SharedCache(os.path.join(tmp, "c.sqlite3"))
    rows = ml.exiftool_json_cached(c, [p, link])
    ap, al = os.path.abspath(p), os.path.abspath(link)
    if ap not in rows or al not in rows:
        fail("symlink and target must BOTH resolve (got %r)" % (sorted(rows),))
    elif rows[ap] != rows[al]:
        fail("symlink and target must share the same row")
    c.close()


def t_file_ident(fail, tmp):
    p = os.path.join(tmp, "i.bin")
    _w(p, b"A" * 100)
    _old(p)
    ident = ml.file_ident(p)
    if ident is None:
        fail("file_ident must return the identity of a live file")
        return
    real, size, mtime_ns, ctime_ns, ino, dev = ident
    if real != os.path.realpath(p) or size != 100:
        fail("file_ident must carry the realpath and size, got %r" % (ident,))
    st = os.stat(p)
    if mtime_ns != st.st_mtime_ns or ctime_ns != ml.change_time_ns(os.path.realpath(p), st):
        fail("file_ident must carry mtime_ns/ctime_ns from the stat")
    if ml.file_ident(os.path.join(tmp, "missing.bin")) is not None:
        fail("file_ident of a missing file must be None")
    # same size + restored mtime, replaced inode: the identity must change
    # (P6: the verdict/journal gates that use it never serve stale rows).
    q = os.path.join(tmp, "swap.bin")
    _w(q, b"B" * 100)
    os.utime(q, (st.st_atime, st.st_mtime))
    os.replace(q, p)
    st2 = os.stat(p)
    os.utime(p, (st2.st_atime, st.st_mtime))  # restore the mtime exactly
    ident2 = ml.file_ident(p)
    if ident2 is None or ident2 == ident:
        if os.name == "nt":
            # Windows st_ctime is the birth time and recycled file ids can
            # repeat: same size + restored mtime may genuinely compare equal.
            print("skip inode-swap identity check (Windows file-id semantics)")
            return
        fail("replaced inode with restored mtime must change the identity")


def t_prune_side_tables(fail, tmp):
    lib = os.path.join(tmp, "lib")
    os.makedirs(lib)
    keep = os.path.join(lib, "keep.bin")
    gone = os.path.join(lib, "gone.bin")
    _w(keep, b"k" * 10)
    _w(gone, b"g" * 10)
    _old(keep)
    _old(gone)
    db = os.path.join(tmp, "c.sqlite3")
    c = ml.SharedCache(db)
    c.db.execute("CREATE TABLE IF NOT EXISTS v (key TEXT PRIMARY KEY, v INT, value TEXT)")
    c.commit()
    cur = "CURRENT-TEST-VERSION"
    ml.register_versioned_table("v", "v", lambda: cur,
                                lambda k: [e[0] for e in json.loads(k.split(":", 1)[1])[0]])
    try:
        ident_keep = ml.file_ident(keep)
        ident_gone = ml.file_ident(gone)
        key_keep = "t:" + json.dumps([[list(ident_keep), list(ident_keep)]])
        key_gone = "t:" + json.dumps([[list(ident_gone), list(ident_gone)]])
        c.db.execute("INSERT OR REPLACE INTO v VALUES (?,?,?)", (key_keep, cur, "[]"))
        c.db.execute("INSERT OR REPLACE INTO v VALUES (?,?,?)", (key_gone, cur, "[]"))
        c.db.execute("INSERT OR REPLACE INTO v VALUES (?,?,?)", ("t:stale", "OLD", "[]"))
        c.commit()
        os.unlink(gone)
        n = c.prune([lib])
        if n < 2:
            fail("prune must sweep the side table (stale version + missing file), dropped %d" % n)
        rows = {r[0] for r in c.db.execute("SELECT key FROM v").fetchall()}
        if "t:stale" in rows:
            fail("prune must delete side-table rows with a stale version")
        if key_gone in rows:
            fail("prune must delete side-table rows computed from missing files")
        if key_keep not in rows:
            fail("prune must keep current side-table rows of live files")
        if c.prune([os.path.join(tmp, "unmounted")]) != 0:
            fail("roots-limited prune must not touch another library's side rows")
    finally:
        ml._SIDE_TABLES.pop("v", None)
    c.close()


def run_all():
    """Run every check; return a list of failure messages (like test_doctor)."""
    failures = []

    def fail(msg):
        failures.append("test_shared_cache: " + msg)

    tmp = tempfile.mkdtemp(prefix="shared-cache-test-")
    prev_xdg = os.environ.get("XDG_CACHE_HOME")
    os.environ["XDG_CACHE_HOME"] = os.path.join(tmp, "xdg")  # P7: never the real user cache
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
        t_exif_key_tags(fail, tmp)
        t_unit_skip(fail, tmp)
        t_default_path(fail, tmp)
        t_huge_stat(fail, tmp)
        t_change_during_read(fail, tmp)
        t_same_size_same_mtime(fail, tmp)
        t_windows_change_time(fail, tmp)
        t_windows_change_time_real(fail, tmp)
        t_windows_change_during_work(fail, tmp)
        t_young_never_stored(fail, tmp)
        t_parallel_scans(fail, tmp)
        t_degrade_no_crash(fail, tmp)
        t_wal_mode(fail, tmp)
        t_prune(fail, tmp)
        t_symlink_exif(fail, tmp)
        t_file_ident(fail, tmp)
        t_prune_side_tables(fail, tmp)
    finally:
        if prev_xdg is None:
            del os.environ["XDG_CACHE_HOME"]
        else:
            os.environ["XDG_CACHE_HOME"] = prev_xdg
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
