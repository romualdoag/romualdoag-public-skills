#!/usr/bin/env python3
"""CACHE-IDENTITY P6 (#234): verdict keys and the feature journal carry the full
file identity (realpath+size+mtime_ns+ctime_ns+inode+dev), stats run
before/after the work, and nothing torn is ever cached or reused.

Fail-before: every check below FAILS on the pre-#234 scan.py for behavioural
reasons (same verdict key for a replaced inode, torn verdict stored, torn
fingerprint journaled and re-served on resume) and passes after.

Run: python3 -I plugins/media-dedup/tests/test_cache_identity.py
(Wired into run_tests.py Part 1, each module in its own process.)
"""
import contextlib
import hashlib
import io
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPTS = os.path.join(os.path.dirname(HERE), "skills", "media-dedup", "scripts")
FF = ["ffmpeg", "-nostdin", "-hide_banner", "-v", "error", "-y"]
STAMP = 1_600_000_000


def run(cmd, **kw):
    return subprocess.run(cmd, capture_output=True, text=True, **kw)


def ff(*args):
    r = run(FF + list(args))
    if r.returncode != 0:
        raise RuntimeError("ffmpeg failed: " + " ".join(args) + "\n" + r.stderr)


def backdate(root):
    for dd, _, fs in os.walk(root):
        for f in fs:
            os.utime(os.path.join(dd, f), (STAMP, STAMP))


def swap_inode(path):
    """Replace the file with different bytes at the same size and mtime.

    Same path, same size, same mtime_ns - but a new inode and ctime: the old
    (path, size, mtime) identity cannot tell them apart, the P6 identity can.
    """
    st = os.stat(path)
    with open(path, "rb") as fh:
        data = fh.read()
    alt = (b"Z" if data[:1] != b"Z" else b"Y") + data[1:]
    tmp = path + ".swap"
    with open(tmp, "wb") as fh:
        fh.write(alt)
    os.utime(tmp, ns=(st.st_atime_ns, st.st_mtime_ns))
    os.replace(tmp, path)
    os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns))  # restore the mtime exactly


def unit_of(path):
    """A verdict-key endpoint with the full P6 identity, like scan units.

    Built with os.stat only (no scan helpers), so the test also runs against
    the pre-#234 code and fails there for behavioural reasons.
    """
    st = os.stat(os.path.realpath(path))
    mask = (1 << 63) - 1
    real = os.path.realpath(path)
    size, mtime_ns = st.st_size, st.st_mtime_ns
    try:
        import medialib as _ml
        ctime_ns = _ml.change_time_ns(real, st) or 0
    except Exception:
        ctime_ns = getattr(st, "st_ctime_ns", 0)
    return {"path": path, "size": size, "mtime": mtime_ns / 1e9, "real": real,
            "mtime_ns": mtime_ns, "ctime_ns": ctime_ns,
            "ino": getattr(st, "st_ino", 0) & mask,
            "dev": getattr(st, "st_dev", 0) & mask}


def journal_rec(out, path):
    with open(os.path.join(out, "units.jsonl"), encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            rec = json.loads(line)
            if rec.get("t") == "unit" and rec.get("path") == path:
                return rec
    return None


class VKeyIdentity(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        sys.path.insert(0, SCRIPTS)
        import scan as sc
        cls.scan = sc

    def test_order_independent_and_colon_safe(self):
        sc = self.scan
        a = {"path": "/tmp/a:b/c.jpg", "size": 10, "mtime": 1.5}
        b = {"path": "/tmp/d.jpg", "size": 20, "mtime": 2.5}
        self.assertEqual(sc.Cache.vkey("img", a, b), sc.Cache.vkey("img", b, a))
        other = ({"path": "/tmp/a", "size": 1, "mtime": 1.5},
                 {"path": "b/c.jpg:/tmp/d.jpg", "size": 20, "mtime": 2.5})
        self.assertNotEqual(sc.Cache.vkey("img", a, b), sc.Cache.vkey("img", *other))

    def test_full_identity_distinguishes_replaced_inode(self):
        sc = self.scan
        tmp = os.path.realpath(tempfile.mkdtemp(prefix="dedup_vkey_"))
        self.addCleanup(shutil.rmtree, tmp, True)
        a = os.path.join(tmp, "a.jpg")
        b = os.path.join(tmp, "b.jpg")
        open(a, "wb").write(b"A" * 100)
        open(b, "wb").write(b"B" * 100)
        backdate(tmp)
        before = sc.Cache.vkey("img", unit_of(a), unit_of(b))
        self.assertEqual(before, sc.Cache.vkey("img", unit_of(b), unit_of(a)))
        swap_inode(a)  # same path/size/mtime, new inode+ctime
        after = sc.Cache.vkey("img", unit_of(a), unit_of(b))
        self.assertNotEqual(before, after,
                            "a replaced inode with restored mtime must change the verdict key")


class VPutSeam(unittest.TestCase):
    """vput only stores when both files still match the key (stat-after)."""

    @classmethod
    def setUpClass(cls):
        sys.path.insert(0, SCRIPTS)
        import scan as sc
        cls.scan = sc

    def test_changed_during_decode_is_not_cached(self):
        sc = self.scan
        tmp = os.path.realpath(tempfile.mkdtemp(prefix="dedup_vput_"))
        self.addCleanup(shutil.rmtree, tmp, True)
        a = os.path.join(tmp, "a.jpg")
        b = os.path.join(tmp, "b.jpg")
        open(a, "wb").write(b"A" * 100)
        open(b, "wb").write(b"B" * 100)
        backdate(tmp)
        cache = sc.Cache(os.path.join(tmp, "c.sqlite3"))
        try:
            key = sc.Cache.vkey("img", unit_of(a), unit_of(b))
            with open(a, "ab") as fh:  # the file changes while it is decoded
                fh.write(b"more")
            cache.vput(key, [True, "same pixels"])
            found, _ = cache.vget(key)
            self.assertFalse(found, "a verdict for a file that changed mid-decode "
                                    "must not be cached (it would be re-served stale)")
            # control: untouched files cache and hit normally
            key2 = sc.Cache.vkey("img", unit_of(a), unit_of(b))
            cache.vput(key2, [True, "same pixels"])
            found2, val2 = cache.vget(key2)
            self.assertTrue(found2, "a verdict for untouched files must be cached")
            self.assertEqual(val2, [True, "same pixels"])
            # control: a foreign (older-format) key is never trusted
            cache.vput("img:garbage", [True, "x"])
            self.assertFalse(cache.vget("img:garbage")[0],
                             "a foreign verdict key must never be stored")
        finally:
            cache.close()

    def test_journal_reuse_needs_full_identity(self):
        sc = self.scan
        tmp = os.path.realpath(tempfile.mkdtemp(prefix="dedup_jreuse_"))
        self.addCleanup(shutil.rmtree, tmp, True)
        params = {"exact_only": False, "min_age_min": 0, "min_size_bytes": 0,
                  "quarantine": None, "verdict": "vtest", "cache": 5}
        a = os.path.join(tmp, "a.jpg")
        open(a, "wb").write(b"A" * 100)
        backdate(tmp)
        j = sc.Journal(tmp, params)
        try:
            j.begin()
            ua = {"path": a}
            j.append([(ua, {"img": [1, 2, 3.5]})])
            j.sync()
            self.assertEqual(j.wrote, 1)
        finally:
            j.close()  # simulate a kill: no finish(), journal stays partial
        j2 = sc.Journal(tmp, params)
        try:
            j2.begin()
            self.assertEqual(j2.reuse(ua), {"img": [1, 2, 3.5]})
            swap_inode(a)  # same path/size/mtime, new inode+ctime
            self.assertIsNone(j2.reuse(ua), "a replaced inode with restored mtime "
                                            "must recompute, never reuse the journal")
        finally:
            j2.close()


class JournalSeam(unittest.TestCase):
    """End to end: a file that changes while it is hashed is retried and the
    torn fingerprint is never journaled nor re-served (DoD of #234)."""

    def _lib(self, tmp):
        lib = os.path.join(tmp, "lib")
        os.makedirs(lib)
        ff("-f", "lavfi", "-i", "color=red:size=96x72", "-frames:v", "1",
           os.path.join(lib, "t.jpg"))
        ff("-f", "lavfi", "-i", "color=green:size=96x72", "-frames:v", "1",
           os.path.join(lib, "u1.jpg"))
        ff("-f", "lavfi", "-i", "color=blue:size=96x72", "-frames:v", "1",
           os.path.join(lib, "blue.jpg"))
        backdate(lib)
        return lib

    def _main(self, sc, lib, out, cache):
        argv = ["scan.py", lib, "--out", out, "--cache", cache,
                "--jobs", "1", "--min-age", "0", "--no-thumbs"]
        old = sys.argv
        sys.argv = argv
        try:
            with contextlib.redirect_stdout(io.StringIO()), \
                    contextlib.redirect_stderr(io.StringIO()):
                sc.main()
        except SystemExit as exc:
            self.fail("scan exited %r" % (exc,))
        finally:
            sys.argv = old

    def test_seam_fingerprint_never_reused(self):
        if not shutil.which("ffmpeg"):
            self.skipTest("needs ffmpeg")
        sys.path.insert(0, SCRIPTS)
        import scan as sc
        tmp = os.path.realpath(tempfile.mkdtemp(prefix="dedup_seam_"))
        self.addCleanup(shutil.rmtree, tmp, True)
        os.environ["XDG_CACHE_HOME"] = os.path.join(tmp, "xdg")  # P7
        lib = self._lib(tmp)
        target = os.path.join(lib, "t.jpg")
        with open(os.path.join(lib, "blue.jpg"), "rb") as fh:
            blue = fh.read()
        out = os.path.join(tmp, "out")
        cache = os.path.join(tmp, "c.sqlite3")
        orig = sc._feat_task
        fired = []
        target_real = os.path.realpath(target)

        def seam(payload):
            f = orig(payload)  # hash first, THEN change the file underneath
            if payload[0] is not None and os.path.realpath(payload[0]) == target_real and not fired:
                fired.append(1)
                with open(target, "wb") as fh:
                    fh.write(blue)
            return f

        sc._feat_task = seam
        try:
            self._main(sc, lib, out, cache)
        finally:
            sc._feat_task = orig
        self.assertEqual(fired, [1], "the seam must fire exactly once")
        fresh = sc._feat_task((target, "image", 0.0))
        rec = journal_rec(out, target)
        self.assertIsNotNone(rec, "the target must be journaled")
        self.assertEqual(rec["feat"], fresh,
                         "run 1 must journal the settled content, never the torn read")
        # run 2 (same out + cache, no seam): the torn fingerprint must not
        # come back - the journal holds the settled identity, so this is a hit
        # on the right content, not a replay of the torn one.
        self._main(sc, lib, out, cache)
        fresh2 = sc._feat_task((target, "image", 0.0))
        rec2 = journal_rec(out, target)
        self.assertIsNotNone(rec2, "the target must still be journaled after resume")
        self.assertEqual(rec2["feat"], fresh2,
                         "run 2 must serve the settled fingerprint, never the torn one")
        self.assertEqual(fresh2, fresh, "the settled content must be stable across runs")


class JournalDoubleChange(unittest.TestCase):
    """DEDUP-SAFETY2 (P6): a file that changes during the parallel hash AND
    again during the serial retry must never be journaled.

    Fail-before: on the old `Journal.append`, a path missing from `pre`
    (which only holds the stable files) is written with its fresh stat, so
    the still-changing file is journaled with a torn fingerprint + new
    identity and re-served on the next run. Passes after: `append` journals
    nothing without a stat-before.
    """

    def test_double_change_never_journaled(self):
        if not shutil.which("ffmpeg"):
            self.skipTest("needs ffmpeg")
        sys.path.insert(0, SCRIPTS)
        import scan as sc
        tmp = os.path.realpath(tempfile.mkdtemp(prefix="dedup_seam2_"))
        self.addCleanup(shutil.rmtree, tmp, True)
        os.environ["XDG_CACHE_HOME"] = os.path.join(tmp, "xdg")  # P7
        host = JournalSeam("test_seam_fingerprint_never_reused")
        lib = host._lib(tmp)
        target = os.path.join(lib, "t.jpg")
        with open(os.path.join(lib, "blue.jpg"), "rb") as fh:
            blue = fh.read()
        out = os.path.join(tmp, "out")
        cache = os.path.join(tmp, "c.sqlite3")
        orig = sc._feat_task
        fired = []
        target_real = os.path.realpath(target)

        def seam(payload):
            f = orig(payload)  # hash first, THEN change the file underneath
            if (payload[0] is not None
                    and os.path.realpath(payload[0]) == target_real
                    and len(fired) < 2):
                fired.append(1)
                with open(target, "wb") as fh:
                    fh.write(blue)
            return f

        sc._feat_task = seam
        try:
            host._main(sc, lib, out, cache)
        finally:
            sc._feat_task = orig
        self.assertEqual(fired, [1, 1],
                         "the seam must fire on the hash AND on the serial retry")
        rec = journal_rec(out, target)
        self.assertIsNone(rec,
                          "a file that changed during the hash and the retry "
                          "must not be journaled (torn fingerprint + fresh "
                          "stat would be re-served next run)")


class StaleVersions(unittest.TestCase):
    """DEDUP-SAFETY2: rows cached under an older pipeline version are never reused.

    Fail-before: the audit string is built from the previous version, so on
    the old code it EQUALS the running version and the row is served; after
    the bump it is a miss. Behavioural: both go through the real vget/vput
    and the real thumbnail-name scheme.
    """

    def test_stale_verdict_version_never_served(self):
        sys.path.insert(0, SCRIPTS)
        import scan as sc
        tmp = os.path.realpath(tempfile.mkdtemp(prefix="dedup_stalev_"))
        self.addCleanup(shutil.rmtree, tmp, True)
        a = os.path.join(tmp, "a.jpg")
        b = os.path.join(tmp, "b.jpg")
        open(a, "wb").write(b"A" * 100)
        open(b, "wb").write(b"B" * 100)
        backdate(tmp)
        # the pre-#266 audio semantics (undecodable audio treated as silence,
        # SAME verdicts cached): must never be served after the au1 -> au2 bump.
        stale_v = sc.VERDICT_VERSION.replace(":au2:", ":au1:")
        self.assertNotEqual(stale_v, sc.VERDICT_VERSION,
                            "VERDICT_VERSION must record the post-#266 audio "
                            "semantics (au2): a SAME cached as silence must expire")
        cache = sc.Cache(os.path.join(tmp, "c.sqlite3"))
        try:
            key = sc.Cache.vkey("img", unit_of(a), unit_of(b))
            with cache.lock:
                cache.db.execute("INSERT OR REPLACE INTO v VALUES (?,?,?)",
                                 (key, stale_v, json.dumps([True, "same pixels"])))
                cache.db.commit()
            found, _ = cache.vget(key)
            self.assertFalse(found,
                             "a SAME verdict cached under the pre-#266 audio "
                             "semantics must never be served")
            # control: the current version still stores and hits normally.
            self.assertTrue(cache.vput(key, [True, "same pixels"]))
            found2, val2 = cache.vget(key)
            self.assertTrue(found2, "a verdict under the current version must hit")
            self.assertEqual(val2, [True, "same pixels"])
        finally:
            cache.close()

    def test_stale_thumbnail_version_renames(self):
        sys.path.insert(0, SCRIPTS)
        import scan as sc
        # report thumbnails carry the pipeline version in their file name, so
        # a re-scan never reuses a thumbnail from an older pipeline (P14: the
        # pre-#266 writer could leave a truncated JPEG behind). The test calls
        # the REAL naming function used by write_html (scan.thumb_name) so a
        # version dropped from the key fails here, instead of a copy of the
        # formula that would stay green (#331).
        self.assertTrue(callable(getattr(sc, "thumb_name", None)),
                        "scan.py must expose thumb_name() (the report writer's "
                        "real thumbnail naming function)")
        path = os.path.join("lib", "pic.jpg")
        size, mtime_ns = 12345, 1_600_000_000_000_000_000
        cur = sc.thumb_name(path, size, mtime_ns, sc.sl.THUMB_VERSION)
        old = sc.thumb_name(path, size, mtime_ns, "2")
        self.assertNotEqual(cur, old,
                            "THUMB_VERSION must change after the #266 atomic-"
                            "write fix, or truncated pre-fix thumbnails are reused")
        # the key must actually use the version, size and mtime fields
        self.assertEqual(cur, sc.thumb_name(path, size, mtime_ns))
        self.assertNotEqual(cur, sc.thumb_name(path, size, mtime_ns, "old-version"))
        self.assertNotEqual(cur, sc.thumb_name(path, size + 1, mtime_ns))
        self.assertNotEqual(cur, sc.thumb_name(path, size, mtime_ns + 1))

    def test_write_html_uses_thumb_name(self):
        """The report writer must call the SAME naming function the test pins:
        monkeypatching sl.write_thumbnail lets write_html run on synthetic bytes
        and the emitted <img src> must equal scan.thumb_name(...)."""
        sys.path.insert(0, SCRIPTS)
        import scan as sc
        self.assertTrue(callable(getattr(sc, "thumb_name", None)),
                        "scan.py must expose thumb_name()")
        tmp = os.path.realpath(tempfile.mkdtemp(prefix="dedup_thumbname_"))
        self.addCleanup(shutil.rmtree, tmp, True)
        img = os.path.join(tmp, "pic.jpg")
        with open(img, "wb") as fh:
            fh.write(b"\xff\xd8\xff\xd9")
        out = os.path.join(tmp, "out")
        os.makedirs(out)
        st = os.stat(img)
        want = sc.thumb_name(img, st.st_size, st.st_mtime_ns, sc.sl.THUMB_VERSION)
        called = []
        real_thumb = sc.sl.write_thumbnail

        def fake_thumb(path, target, t=None):
            called.append((path, target, t))
            with open(target, "wb") as fh:
                fh.write(b"thumb")

        sc.sl.write_thumbnail = fake_thumb
        try:
            with contextlib.redirect_stderr(io.StringIO()):
                sc.write_html(out, [{
                    "tier": "exact", "metadata_hints": [],
                    "members": [{"path": img, "keep": True, "w": 4, "h": 3,
                                 "size": 1234, "codec": "jpeg", "dto": None,
                                 "gps": False, "why": "same bytes"}]}], [])
        finally:
            sc.sl.write_thumbnail = real_thumb
        with open(os.path.join(out, "report.html"), encoding="utf-8") as fh:
            html = fh.read()
        self.assertIn("thumbs/" + want, html,
                      "write_html must name the thumbnail with scan.thumb_name()")
        self.assertEqual([os.path.basename(t[1]) for t in called], [want])


class SQLiteDegrade(unittest.TestCase):
    """#649 (CACHE-CTIME): a locked or broken cache database must never abort a
    scan. vget/vput (and the verdict-table setup) catch sqlite3.Error and
    degrade to no-cache like SharedCache. Fail-before: the old vget/vput raised
    OperationalError straight out of the scan."""

    @classmethod
    def setUpClass(cls):
        sys.path.insert(0, SCRIPTS)
        import scan as sc
        cls.scan = sc

    def _pair(self, tmp, prefix):
        sc = self.scan
        a = os.path.join(tmp, prefix + "_a.jpg")
        b = os.path.join(tmp, prefix + "_b.jpg")
        open(a, "wb").write(b"A" * 100)
        open(b, "wb").write(b"B" * 100)
        backdate(tmp)
        key = sc.Cache.vkey("img", unit_of(a), unit_of(b))
        return a, b, key

    def _lock(self, db):
        locker = sqlite3.connect(db, timeout=0)
        locker.execute("BEGIN EXCLUSIVE")
        return locker

    def test_locked_db_vget_degrades(self):
        sc = self.scan
        tmp = os.path.realpath(tempfile.mkdtemp(prefix="dedup_lock_vget_"))
        self.addCleanup(shutil.rmtree, tmp, True)
        _a, _b, key = self._pair(tmp, "g")
        db = os.path.join(tmp, "c.sqlite3")
        cache = sc.Cache(db)
        try:
            cache.db.execute("PRAGMA journal_mode=DELETE;")
            cache.db.execute("PRAGMA busy_timeout=0;")
            locker = self._lock(db)
            try:
                found, val = cache.vget(key)  # old code raises OperationalError
                self.assertFalse(found, "a locked cache must be a miss, not a crash")
                self.assertEqual(val, None)
                self.assertTrue(cache.degraded, "locked cache must degrade to no-cache")
            finally:
                locker.rollback()
                locker.close()
        finally:
            cache.close()

    def test_locked_db_vput_degrades(self):
        sc = self.scan
        tmp = os.path.realpath(tempfile.mkdtemp(prefix="dedup_lock_vput_"))
        self.addCleanup(shutil.rmtree, tmp, True)
        _a, _b, key = self._pair(tmp, "p")
        db = os.path.join(tmp, "c.sqlite3")
        cache = sc.Cache(db)
        try:
            cache.db.execute("PRAGMA journal_mode=DELETE;")
            cache.db.execute("PRAGMA busy_timeout=0;")
            locker = self._lock(db)
            try:
                ok = cache.vput(key, [True, "same pixels"])  # old raises
                self.assertFalse(ok, "a locked cache must refuse the verdict, not abort")
                self.assertTrue(cache.degraded)
            finally:
                locker.rollback()
                locker.close()
        finally:
            cache.close()

    def test_verdict_table_error_degrades_init(self):
        from unittest import mock
        sc = self.scan
        tmp = os.path.realpath(tempfile.mkdtemp(prefix="dedup_badtable_"))
        self.addCleanup(shutil.rmtree, tmp, True)
        db = os.path.join(tmp, "c.sqlite3")
        real_connect = sqlite3.connect

        class BadConn:
            def __init__(self, real):
                self._real = real

            def execute(self, sql, *args, **kwargs):
                if sql.strip().startswith("CREATE TABLE IF NOT EXISTS v"):
                    raise sqlite3.OperationalError("injected verdict table failure")
                return self._real.execute(sql, *args, **kwargs)

            def __getattr__(self, name):
                return getattr(self._real, name)

        with mock.patch.object(sqlite3, "connect",
                               lambda *a, **kw: BadConn(real_connect(*a, **kw))):
            cache = sc.Cache(db)  # old code raises OperationalError here
        try:
            self.assertTrue(cache.degraded,
                            "a verdict-table failure must degrade, not abort the scan")
            self.assertIsNone(cache.db)
            self.assertEqual(cache.vget("k"), (False, None))
            self.assertFalse(cache.vput("k", [True, "x"]))
        finally:
            cache.close()


if __name__ == "__main__":
    for tool in ("ffmpeg", "ffprobe", "exiftool"):
        if not shutil.which(tool):
            print("FAIL: %s not found" % tool)
            sys.exit(1)
    unittest.main(verbosity=2)
