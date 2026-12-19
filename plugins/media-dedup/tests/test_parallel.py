#!/usr/bin/env python3
"""Parallel-scan tests (card D12). Synthetic media only, generated with ffmpeg in a temp
dir; nothing outside the temp dir is touched.

Run: python3 -I plugins/media-dedup/tests/test_parallel.py

Covers the D12 performance work without changing a single verdict:
1. --workers 1 vs --workers N produce byte-identical plan.json (minus `created` and
   the recorded `scan_options.workers`: provenance, not verdicts).
2. A rerun with the same --cache gives the identical plan and reports verdict-cache
   hits (the persistent `v` table that lets a killed run resume) - for images AND videos.
3. summary.txt carries per-phase timings and worker/verdict-cache lines.
4. A 40-file / 780-pair streaming run crosses VERIFY_CHUNK mid-loop and stays identical
   across workers and resume (chunking/batching boundaries).
5. Related pairs (cached compare AND gated) and a failed decode (None) are covered:
   the None verdict is reported but never stored, so it is retried, not replayed.
6. Unit tests for the review fixes: verdict-version coupling, per-task error isolation
   with pool recreation, throttled progress, incremental exact-phase commits.
7. D-PAR (#166): --jobs is the canonical flag (--workers is a deprecated alias
   of the same setting); --jobs 1 vs --jobs 4 give byte-identical plans with
   keeper-ordered groups and risk-ordered related pairs; a conflicting alias
   pair and --jobs 0 are rejected.
8. D-PROG progress phases (card #126): fixed numbered stderr phases 1-8 with 0 %
   and 100 % always and ETA with ~ (exact_only skips 4-6, keeping numbering);
   plans byte-identical, stdout clean.

(2) and (3) FAIL on the pre-D12 code (no `v` table / no such summary lines),
and (1) exercises the process-pool paths on the new code.
"""
import contextlib
import io
import json
import os
import random
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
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


def plasma(k, size="320x240"):
    a, b, c = 11 + 7 * k, 9 + 5 * k, 61 + 13 * k
    return (f"nullsrc=size={size},format=rgb24,geq="
            f"r='128+127*sin(X/{a}+Y/{c}+sin(Y/{b})*3)':"
            f"g='128+127*sin(X/{b + 13}-Y/{a + 17}+sin(X/{c})*2)':"
            f"b='128+127*sin((X+Y)/{a + b}+sin(X*Y/{c * 900})*4)'")


SPEECH = ("anoisesrc=d=3:c=pink:a=0.5:seed=3,volume='0.1+0.9*abs(sin(2*PI*0.37*t))"
          "*abs(sin(2*PI*3.3*t))':eval=frame,lowpass=f=3400")


def _boom_task(t):
    """Top-level raiser for the pool-isolation test (must be picklable)."""
    if t == "bad":
        raise RuntimeError("worker died on this file")
    return "ok:" + t


class ScanCase(unittest.TestCase):
    """scan() as a subprocess + plan loading with provenance normalisation."""

    lib = ""  # set by subclasses (fixture library root)

    def scan(self, workers, out, cache=None, thumbs=False, flag="--workers"):
        args = [sys.executable, "-I", os.path.join(SCRIPTS, "scan.py"), self.lib, "--out", out,
                "--min-age", "0", flag, str(workers)]
        if not thumbs:
            args += ["--no-thumbs"]
        if cache:
            args += ["--cache", cache]
        return run(args)

    def load(self, out):
        with open(os.path.join(out, "plan.json")) as f:
            plan = json.load(f)
        created = plan.pop("created", None)
        workers = plan.get("scan_options", {}).pop("workers", None)
        with open(os.path.join(out, "summary.txt")) as f:
            summary = f.read()
        return plan, summary, created, workers

    def assertPlansEqual(self, p1, p2):
        self.assertEqual(json.dumps(p1, sort_keys=True), json.dumps(p2, sort_keys=True),
                         "plans differ (beyond created/workers provenance)")

    def summary_counts(self, summary):
        """(img_pairs, img_new, img_hit, vid_pairs, vid_new, vid_hit, aud_new)."""
        pairs = [ln for ln in summary.splitlines() if ln.startswith("pairs compared:")][0]
        img_pairs = int(pairs.split()[2])
        vid_pairs = int(pairs.split()[5])
        img_new = int(pairs.split("tile verifications computed")[1].split(",")[0])
        vid_new = int(pairs.split("video verifications computed")[1].split(",")[0])
        aud_new = int(pairs.split("audio fingerprints decoded")[1].split(")")[0])
        hits = [ln for ln in summary.splitlines() if ln.startswith("verdict cache:")][0]
        img_hit, vid_hit = int(hits.split()[2]), int(hits.split()[5])
        return img_pairs, img_new, img_hit, vid_pairs, vid_new, vid_hit, aud_new


class ParallelScan(ScanCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = os.path.realpath(tempfile.mkdtemp(prefix="dedup_parallel_"))
        lib = cls.lib = os.path.join(cls.tmp, "lib")
        os.makedirs(lib)
        ff("-f", "lavfi", "-i", plasma(1), "-frames:v", "1", "-q:v", "2", os.path.join(lib, "a.jpg"))
        shutil.copy2(os.path.join(lib, "a.jpg"), os.path.join(lib, "b.jpg"))                       # exact copy
        ff("-i", os.path.join(lib, "a.jpg"), "-vf", "scale=160:120", "-frames:v", "1",
           "-q:v", "3", os.path.join(lib, "c.jpg"))                                    # resize = same
        ff("-f", "lavfi", "-i", plasma(9), "-frames:v", "1", "-q:v", "2", os.path.join(lib, "d.jpg"))
        ff("-f", "lavfi", "-i", "testsrc2=size=320x240:rate=30",
           "-f", "lavfi", "-i", SPEECH, "-t", "3",
           "-c:v", "libx264", "-crf", "14", "-pix_fmt", "yuv420p",
           "-c:a", "aac", "-b:a", "128k", "-shortest", os.path.join(lib, "v1.mp4"))
        ff("-i", os.path.join(lib, "v1.mp4"), "-c:v", "libx264", "-crf", "23", "-pix_fmt", "yuv420p",
           "-c:a", "aac", "-b:a", "128k", os.path.join(lib, "v2.mp4"))                  # re-encode = same
        for dd, _, fs in os.walk(cls.tmp):
            for f in fs:
                os.utime(os.path.join(dd, f), (STAMP, STAMP))

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def test_workers_1_vs_n_identical(self):
        o1, on = os.path.join(self.tmp, "o1"), os.path.join(self.tmp, "on")
        r = self.scan(1, o1)
        self.assertEqual(r.returncode, 0, "workers 1 scan failed:\n" + r.stderr[-2000:])
        r = self.scan(3, on)
        self.assertEqual(r.returncode, 0, "workers 3 scan failed:\n" + r.stderr[-2000:])
        p1, s1, _, w1 = self.load(o1)
        pn, sn, _, wn = self.load(on)
        self.assertEqual(w1, 1)
        self.assertEqual(wn, 3)
        self.assertPlansEqual(p1, pn)
        groups = {(g["tier"], g["keeper"]) for g in p1["groups"]}
        self.assertTrue(any(g["tier"] == "same" for g in p1["groups"]), "expected a same group")

    def test_jobs_1_vs_4_identical_and_groups_ordered(self):
        # D-PAR (#166): --jobs is the canonical flag; --jobs 1 vs --jobs 4 give
        # byte-identical plans with groups ordered by keeper and related pairs
        # risk-ordered, whatever the worker count.
        o1, on = os.path.join(self.tmp, "j1"), os.path.join(self.tmp, "j4")
        r = self.scan(1, o1, flag="--jobs")
        self.assertEqual(r.returncode, 0, "jobs 1 scan failed:\n" + r.stderr[-2000:])
        r = self.scan(4, on, flag="--jobs")
        self.assertEqual(r.returncode, 0, "jobs 4 scan failed:\n" + r.stderr[-2000:])
        p1, _, _, w1 = self.load(o1)
        pn, _, _, wn = self.load(on)
        self.assertEqual(w1, 1)
        self.assertEqual(wn, 4)
        self.assertPlansEqual(p1, pn)
        keepers = [g["keeper"] for g in p1["groups"]]
        self.assertEqual(keepers, sorted(keepers, key=os.path.normpath),
                         "groups must be ordered by keeper (deterministic for any --jobs N)")
        risks = [(x["risk"], x["a"], x["b"]) for x in p1["related"]]
        self.assertEqual(risks, sorted(risks, key=lambda t: (-t[0], t[1], t[2])),
                         "related pairs must be risk-ordered (deterministic for any --jobs N)")

    def test_verdict_cache_resume(self):
        out1, out2 = os.path.join(self.tmp, "r1"), os.path.join(self.tmp, "r2")
        cache = os.path.join(self.tmp, "warm.sqlite")
        r = self.scan(3, out1, cache)
        self.assertEqual(r.returncode, 0, "first scan failed:\n" + r.stderr[-2000:])
        p1, _, _, _ = self.load(out1)
        r = self.scan(3, out2, cache)
        self.assertEqual(r.returncode, 0, "resume scan failed:\n" + r.stderr[-2000:])
        p2, s2, _, _ = self.load(out2)
        self.assertPlansEqual(p1, p2)
        # warm hits: tile AND video verdicts come from the cache, none recomputed
        self.assertIn("verdict cache:", s2)
        img_pairs, img_new, img_hit, vid_pairs, vid_new, vid_hit, _ = self.summary_counts(s2)
        self.assertGreater(img_pairs, 0, "expected image pairs compared")
        self.assertGreater(img_hit, 0, "resume run should report image verdict-cache hits")
        self.assertEqual(img_new, 0, "resume run recomputed tile verifications")
        self.assertGreater(vid_pairs, 0, "expected video pairs compared")
        self.assertGreater(vid_hit, 0, "resume run should report video verdict-cache hits")
        self.assertEqual(vid_new, 0, "resume run recomputed video verifications")

    def test_eager_and_lazy_scans_are_output_identical(self):
        # #352 equivalence harness: MEDIA_DEDUP_EAGER=1 forces the pre-optimization
        # eager candidate measurement and serial report thumbnails. The plan,
        # report.csv, report.html and every thumbnail file must be identical to
        # the optimized run (plan modulo `created`, whose key is provenance).
        out_n, out_e = os.path.join(self.tmp, "lazy_full"), os.path.join(self.tmp, "eager_full")
        for out in (out_n, out_e):
            shutil.rmtree(out, ignore_errors=True)
        base = [sys.executable, "-I", os.path.join(SCRIPTS, "scan.py"), self.lib,
                "--out", None, "--min-age", "0", "--jobs", "3", "--cache", ""]
        clean_env = {k: v for k, v in os.environ.items() if k != "MEDIA_DEDUP_EAGER"}
        for out, env in ((out_n, {}), (out_e, {"MEDIA_DEDUP_EAGER": "1"})):
            args = [out if x is None else x for x in base]
            r = run(args, env=dict(clean_env, **env))
            self.assertEqual(r.returncode, 0,
                             f"scan failed (env={env}):" + r.stderr[-2000:])
        pn, _, _, _ = self.load(out_n)
        pe, _, _, _ = self.load(out_e)
        self.assertPlansEqual(pn, pe)
        for name in ("report.csv", "report.html"):
            with open(os.path.join(out_n, name), "rb") as fh:
                a = fh.read()
            with open(os.path.join(out_e, name), "rb") as fh:
                b = fh.read()
            self.assertEqual(a, b, f"{name} differs between eager and lazy scans")
        self.assertTrue(os.path.isdir(os.path.join(out_n, "thumbs")))
        names_n = sorted(os.listdir(os.path.join(out_n, "thumbs")))
        names_e = sorted(os.listdir(os.path.join(out_e, "thumbs")))
        self.assertEqual(names_n, names_e)
        self.assertTrue(names_n, "expected report thumbnails for groups")
        for name in names_n:
            with open(os.path.join(out_n, "thumbs", name), "rb") as fh:
                a = fh.read()
            with open(os.path.join(out_e, "thumbs", name), "rb") as fh:
                b = fh.read()
            self.assertEqual(a, b, f"thumbnail {name} differs")

    def test_summary_reports_phases(self):
        out = os.path.join(self.tmp, "s")
        r = self.scan(2, out)
        self.assertEqual(r.returncode, 0, "scan failed:\n" + r.stderr[-2000:])
        _, s, _, _ = self.load(out)
        self.assertIn("phase timings (s):", s)
        self.assertIn("workers: 2", s)
        self.assertIn("pairs compared:", s)
        self.assertIn("verdict cache:", s)


class RelatedAndDecodeFailure(ScanCase):
    """Related pairs (cached compare + gates) and a failed decode (None): the None
    verdict is reported as related but never stored, so the next run retries it."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = os.path.realpath(tempfile.mkdtemp(prefix="dedup_review_"))
        lib = cls.lib = os.path.join(cls.tmp, "lib")
        os.makedirs(lib)
        ff("-f", "lavfi", "-i", plasma(4, "640x480"), "-frames:v", "1",
           "-q:v", "2", os.path.join(lib, "a.jpg"))
        shutil.copy2(os.path.join(lib, "a.jpg"), os.path.join(lib, "b.jpg"))                       # exact copy
        ff("-i", os.path.join(lib, "a.jpg"), "-vf", "eq=brightness=0.25", "-frames:v", "1",
           "-q:v", "2", os.path.join(lib, "bright.jpg"))                               # related (tiles differ)
        with open(os.path.join(lib, "a.jpg"), "rb") as f:
            head = f.read(700)                                             # dims survive, decode fails
        with open(os.path.join(lib, "trunc.jpg"), "wb") as f:
            f.write(head)
        for dd, _, fs in os.walk(cls.tmp):
            for f in fs:
                os.utime(os.path.join(dd, f), (STAMP, STAMP))
        # seed the truncated file's fingerprint with a.jpg's, so the pair reaches
        # the tile comparison (unguessable without the seed: its own decode fails)
        sys.path.insert(0, SCRIPTS)
        import simlib as sl
        from scan import Cache
        h = sl.image_hashes(os.path.join(lib, "a.jpg"))
        st = os.stat(os.path.join(lib, "trunc.jpg"))
        cache = cls.cache = os.path.join(cls.tmp, "seed.sqlite")
        c = Cache(cache)
        c.put({"path": os.path.join(lib, "trunc.jpg"), "size": st.st_size, "mtime": st.st_mtime},
              "feat", {"img": list(h)})
        c.commit()

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def null_rows(self):
        db = sqlite3.connect(self.cache)
        try:
            return sum(1 for (v,) in db.execute("SELECT value FROM v").fetchall()
                       if v is None or json.loads(v) is None)
        finally:
            db.close()

    def test_related_and_none_verdicts(self):
        out = os.path.join(self.tmp, "o1")
        r = self.scan(3, out, self.cache)
        self.assertEqual(r.returncode, 0, "scan failed:\n" + r.stderr[-2000:])
        p, _, _, _ = self.load(out)
        groups = {(g["tier"], os.path.basename(g["keeper"])) for g in p["groups"]}
        self.assertIn(("exact", "a.jpg"), groups)
        rel = {(os.path.basename(x["a"]), os.path.basename(x["b"])) for x in p["related"]}
        Buc = os.path.basename
        why = {(Buc(x["a"]), Buc(x["b"])): x["why"] for x in p["related"]}
        self.assertIn(("a.jpg", "bright.jpg"), rel)
        self.assertIn("tile(s) differ", why[("a.jpg", "bright.jpg")])
        self.assertIn(("a.jpg", "trunc.jpg"), rel)
        self.assertIn("similar picture", why[("a.jpg", "trunc.jpg")])
        # the failed decode is reported, never stored
        self.assertEqual(self.null_rows(), 0, "a failed decode (None) was cached")

    def test_none_is_retried_not_replayed(self):
        self.scan(3, os.path.join(self.tmp, "o1"), self.cache)
        r = self.scan(3, os.path.join(self.tmp, "o2"), self.cache)
        self.assertEqual(r.returncode, 0, "resume scan failed:\n" + r.stderr[-2000:])
        p1, _, _, _ = self.load(os.path.join(self.tmp, "o1"))
        p2, s2, _, _ = self.load(os.path.join(self.tmp, "o2"))
        self.assertPlansEqual(p1, p2)
        self.assertEqual(self.null_rows(), 0, "a failed decode (None) was cached on rerun")

    def test_report_lists_related(self):
        out = os.path.join(self.tmp, "rep")
        r = self.scan(1, out, thumbs=True)
        self.assertEqual(r.returncode, 0, "scan failed:\n" + r.stderr[-2000:])
        with open(os.path.join(out, "report.csv"), newline="", encoding="utf-8") as f:
            rows = list(f)
        self.assertTrue(any(",related,review," in r and "bright.jpg" in r for r in rows),
                        "report.csv should list the related bright pair:\n" + "".join(rows[-4:]))
        self.assertTrue(os.path.exists(os.path.join(out, "report.html")))


class MultiBatchImages(ScanCase):
    """40 near-identical files = 780 candidate pairs, crossing VERIFY_CHUNK (512)
    mid-loop: streaming, batching and resume stay byte-identical.

    Same content at slightly different sizes (aspect drift 0.05 %, inside the 2 %
    gate) and qualities: distinct bytes (40 exact classes) but identical pHashes,
    so every pair reaches the tile comparison: two bounded batches."""

    N = 40

    @classmethod
    def setUpClass(cls):
        cls.tmp = os.path.realpath(tempfile.mkdtemp(prefix="dedup_multibatch_"))
        lib = cls.lib = os.path.join(cls.tmp, "lib")
        os.makedirs(lib)
        ff("-f", "lavfi", "-i", plasma(4, "640x480"), "-frames:v", "1",
           "-q:v", "8", os.path.join(cls.tmp, "base.jpg"))
        for n in range(cls.N):
            w, h = 640 + n, 480 + 3 * n // 4
            ff("-i", os.path.join(cls.tmp, "base.jpg"), "-vf", f"scale={w}:{h}",
               "-frames:v", "1", "-q:v", str(2 + 2 * (n % 20)),
               lib + f"/v{n:02d}.jpg")
        for dd, _, fs in os.walk(cls.tmp):
            for f in fs:
                os.utime(os.path.join(dd, f), (STAMP, STAMP))

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def test_multibatch_identical_and_resume(self):
        cache = os.path.join(self.tmp, "warm.sqlite")
        r = self.scan(1, os.path.join(self.tmp, "o1"), cache)
        self.assertEqual(r.returncode, 0, "workers 1 scan failed:\n" + r.stderr[-2000:])
        r = self.scan(3, os.path.join(self.tmp, "o3"), cache)
        self.assertEqual(r.returncode, 0, "workers 3 scan failed:\n" + r.stderr[-2000:])
        p1, s1, _, _ = self.load(os.path.join(self.tmp, "o1"))
        p3, s3, _, _ = self.load(os.path.join(self.tmp, "o3"))
        self.assertPlansEqual(p1, p3)
        img_pairs, img_new, _, _, _, _, _ = self.summary_counts(s1)
        self.assertEqual(img_pairs, self.N * (self.N - 1) // 2,
                         "streaming should visit every pair exactly once")
        self.assertGreater(img_new, 512, "expected more than one VERIFY_CHUNK batch")
        r = self.scan(3, os.path.join(self.tmp, "o3r"), cache)
        self.assertEqual(r.returncode, 0, "resume scan failed:\n" + r.stderr[-2000:])
        pr, sr, _, _ = self.load(os.path.join(self.tmp, "o3r"))
        self.assertPlansEqual(p1, pr)
        _, img_new_r, img_hit_r, _, _, _, _ = self.summary_counts(sr)
        self.assertEqual(img_new_r, 0, "resume recomputed verifications")
        self.assertGreater(img_hit_r, 0, "resume should report verdict-cache hits")


class ReviewUnits(unittest.TestCase):
    """Unit tests for the D12 review fixes (no subprocess; scan imported in-process)."""

    @classmethod
    def setUpClass(cls):
        sys.path.insert(0, SCRIPTS)
        import scan as _scan
        cls.scan = _scan

    def test_verdict_version_coupled(self):
        sc = self.scan
        self.assertIn(str(sc.CACHE_VERSION), sc.VERDICT_VERSION)
        for const in (sc.sl.SAME_PHASH, sc.sl.LOCAL_MAX, sc.sl.INFORMATIVE_STD):
            self.assertIn(str(const), sc.VERDICT_VERSION,
                          "VERDICT_VERSION must change when a verdict threshold changes")

    def test_vkey_stable_and_order_independent(self):
        sc = self.scan
        a = {"path": "/tmp/a:b/c.jpg", "size": 10, "mtime": 1.5}
        b = {"path": "/tmp/d.jpg", "size": 20, "mtime": 2.5}
        self.assertEqual(sc.Cache.vkey("img", a, b), sc.Cache.vkey("img", b, a))
        # a naive ":".join key is ambiguous when paths hold colons; the JSON tuple is not
        other = ({"path": "/tmp/a", "size": 1, "mtime": 1.5},
                 {"path": "b/c.jpg:/tmp/d.jpg", "size": 20, "mtime": 2.5})
        self.assertNotEqual(sc.Cache.vkey("img", a, b), sc.Cache.vkey("img", *other))

    def test_map_isolates_task_errors_and_pool_survives(self):
        sc = self.scan
        pool = sc._Pool(2)
        try:
            res = pool.map(_boom_task, ["a", "bad", "c"])
            self.assertEqual(res[0], "ok:a")
            self.assertIs(res[1], sc._FAILED)
            self.assertEqual(res[2], "ok:c")
            # the pool is still usable: one bad file did not discard the batch
            # nor kill the pool
            self.assertEqual(pool.map(_boom_task, ["d"]), ["ok:d"])
        finally:
            pool.shutdown()

    def test_progress_throttled_without_total(self):
        # X-PROG: the shared ml.progress helper (scan.py has no local copy).
        ml = self.scan.ml
        state = {}
        buf = io.StringIO()
        out = io.StringIO()
        with contextlib.redirect_stderr(buf), contextlib.redirect_stdout(out):
            for i in range(1, 6):
                ml.progress("media-dedup: video pairs", i, state=state)
        lines = [ln for ln in buf.getvalue().splitlines()
                 if ln.startswith("media-dedup: video pairs")]
        self.assertLessEqual(len(lines), 2, "streaming progress must throttle, not print per chunk")
        self.assertEqual(out.getvalue(), "", "progress must never touch stdout")
        buf = io.StringIO()
        with contextlib.redirect_stderr(buf):
            ml.progress("media-dedup: video pairs", 7, 7, state=state)
        self.assertIn("media-dedup: video pairs: 7/7", buf.getvalue())
        # one-shot (no state) always prints; quiet env silences everything
        buf = io.StringIO()
        with contextlib.redirect_stderr(buf):
            ml.progress("media-dedup: video pairs", 3, 9)
        self.assertIn("media-dedup: video pairs: 3/9", buf.getvalue())
        buf = io.StringIO()
        with contextlib.redirect_stderr(buf):
            os.environ["MEDIA_QUIET"] = "1"
            try:
                ml.progress("media-dedup: video pairs", 7, 7, state={})
            finally:
                del os.environ["MEDIA_QUIET"]
        self.assertEqual(buf.getvalue(), "", "MEDIA_QUIET silences progress")

    def test_failed_decode_is_related_and_uncached(self):
        sc = self.scan
        a = {"path": "a", "w": 10, "h": 10, "pixels": 100, "kind": "image",
             "transcoded": False, "make": "", "dto": "", "subsec": "",
             "feat": {"img": [12345]}}
        b = dict(a, path="b")
        v, why = sc._image_after_compare(a, b, 0, None)
        self.assertEqual(v, "related")
        self.assertIn("similar picture", why)

    def test_exact_commits_incrementally(self):
        """Fail-before for the single-commit exact phase: with a slow hasher, rows
        must already be committed while hashing is still running."""
        sc = self.scan
        tmp = os.path.realpath(tempfile.mkdtemp(prefix="dedup_exactcommit_"))
        self.addCleanup(shutil.rmtree, tmp, True)
        lib = os.path.join(tmp, "lib")
        os.makedirs(lib)
        rnd = random.Random(7)
        for k in range(12):
            size = 200000 + k * 1000
            head = rnd.randbytes(65536)
            tail = rnd.randbytes(65536)
            for j in (0, 1):
                mid = rnd.randbytes(size - 131072)
                with open(os.path.join(lib, f"f{k:02d}_{j}.jpg"), "wb") as f:
                    f.write(head + mid + tail)
        for dd, _, fs in os.walk(lib):
            for f in fs:
                # aged: the shared cache never stores young (still syncing)
                # files, so the commit under test must be observable
                os.utime(os.path.join(dd, f), (STAMP, STAMP))
        out = os.path.join(tmp, "o1")
        cache = os.path.join(tmp, "c.sqlite")
        started = threading.Event()
        orig = sc.sha256

        def slow(path, partial=False):
            if not partial:
                started.set()
                time.sleep(0.3)
            return orig(path, partial)

        sc.sha256 = slow
        self.addCleanup(setattr, sc, "sha256", orig)
        argv = ["scan.py", lib, "--out", out, "--min-age", "0",
                "--exact-only", "--workers", "1", "--cache", cache]
        t = threading.Thread(target=self._run_main, args=(argv,))
        t.start()
        try:
            self.assertTrue(started.wait(timeout=60), "full hashing never started")
            time.sleep(2.0)
            db = sqlite3.connect(cache, timeout=30)
            try:
                n = db.execute("SELECT COUNT(*) FROM media_cache WHERE key='sha256'").fetchone()[0]
            finally:
                db.close()
            # all pairs share their partial hash but differ in full bytes: with a
            # per-size-group commit several full hashes are already stored; with a
            # single end-of-phase commit nothing would be stored yet
            self.assertGreater(n, 0, "exact phase did not commit incrementally")
        finally:
            t.join(timeout=150)
        self.assertFalse(t.is_alive(), "scan thread hung")

    def _run_main(self, argv):
        sc = self.scan
        old = sys.argv
        sys.argv = argv
        try:
            sc.main()
        finally:
            sys.argv = old


class ProgressPhases(ScanCase):
    """D-PROG: fixed numbered phases on stderr, 0 % and 100 % always, ETA with ~.

    Fails on the pre-D-PROG scan.py, which prints only the unnumbered
    fingerprints/image-buckets/video-pairs lines and nothing for walk, build,
    gate, exact, groups, manifest or thumbs. Plans stay byte-identical and
    stdout carries no progress.
    """

    @classmethod
    def setUpClass(cls):
        cls.tmp = os.path.realpath(tempfile.mkdtemp(prefix="dedup_progress_"))
        lib = cls.lib = os.path.join(cls.tmp, "lib")
        os.makedirs(lib)
        ff("-f", "lavfi", "-i", plasma(1), "-frames:v", "1", "-q:v", "2",
           os.path.join(lib, "a.jpg"))
        shutil.copy2(os.path.join(lib, "a.jpg"), os.path.join(lib, "b.jpg"))   # exact copy
        ff("-i", os.path.join(lib, "a.jpg"), "-vf", "scale=160:120", "-frames:v", "1",
           "-q:v", "3", os.path.join(lib, "c.jpg"))                            # resize = same
        for dd, _, fs in os.walk(cls.tmp):
            for f in fs:
                os.utime(os.path.join(dd, f), (STAMP, STAMP))

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def full_scan(self, out, *args):
        cmd = [sys.executable, "-I", os.path.join(SCRIPTS, "scan.py"), self.lib,
               "--out", out, "--min-age", "0", "--workers", "2"] + list(args)
        return run(cmd)

    def test_all_phases_present(self):
        out = os.path.join(self.tmp, "full")
        r = self.full_scan(out)
        self.assertEqual(r.returncode, 0, "scan failed:\n" + r.stderr[-2000:])
        for phase in ("1/8", "2/8", "3/8", "4/8", "5/8", "6/8", "7/8", "8/8"):
            self.assertIn(f"[dedup {phase}]", r.stderr,
                          f"phase {phase} printed nothing")

    def test_zero_and_hundred_per_phase(self):
        out = os.path.join(self.tmp, "edges")
        r = self.full_scan(out)
        self.assertEqual(r.returncode, 0, "scan failed:\n" + r.stderr[-2000:])
        for phase in ("1/8", "2/8", "3/8", "4/8", "5/8", "6/8", "7/8", "8/8"):
            lines = [ln for ln in r.stderr.splitlines()
                     if ln.startswith(f"[dedup {phase}]")]
            self.assertTrue(any("(0%" in ln for ln in lines),
                            f"phase {phase} never opened at 0%:\n" + "\n".join(lines))
            self.assertTrue(any("(100%" in ln for ln in lines),
                            f"phase {phase} never closed at 100%:\n" + "\n".join(lines))

    def test_exact_only_keeps_numbering(self):
        out = os.path.join(self.tmp, "exactonly")
        r = self.full_scan(out, "--exact-only", "--no-thumbs")
        self.assertEqual(r.returncode, 0, "scan failed:\n" + r.stderr[-2000:])
        for phase in ("1/8", "2/8", "3/8", "7/8"):
            self.assertIn(f"[dedup {phase}]", r.stderr,
                          f"phase {phase} printed nothing")
        for phase in ("4/8", "5/8", "6/8"):
            self.assertNotIn(f"[dedup {phase}]", r.stderr,
                             f"exact-only must skip phase {phase} and keep numbering")

    def test_stdout_and_plan_untouched(self):
        out = os.path.join(self.tmp, "clean")
        r = self.full_scan(out, "--no-thumbs")
        self.assertEqual(r.returncode, 0, "scan failed:\n" + r.stderr[-2000:])
        self.assertNotIn("[dedup", r.stdout, "progress must never go to stdout")
        p, _, _, _ = self.load(out)
        self.assertEqual(set(p.keys()),
                         {"roots", "schema", "manifest", "scan_options",
                          "tool_versions", "reference", "groups", "related",
                          "aliases", "skipped", "files"},
                         "plan.json gained/lost top-level keys (load pops created)")
        self.assertEqual(set(p["scan_options"].keys()),
                         {"exact_only", "min_age_min", "min_size_bytes", "quarantine",
                          "exclude_list", "exclude_list_unmatched"},
                         "scan_options keys changed (workers is popped by load)")

    def test_format_helpers(self):
        sys.path.insert(0, SCRIPTS)
        import scan as sc
        self.assertEqual(sc._fmt_dur(0), "0s")
        self.assertEqual(sc._fmt_dur(41), "41s")
        self.assertEqual(sc._fmt_dur(130), "2m10s")
        self.assertEqual(sc._fmt_dur(3690), "1h01m")
        buf = io.StringIO()
        with contextlib.redirect_stderr(buf):
            sc._progress("zz-probe-known", 5, 10, phase="9/9",
                         t0=time.monotonic() - 60, force=True)
        line = buf.getvalue().strip()
        self.assertIn("[dedup 9/9] zz-probe-known 5/10 (50%", line)
        self.assertIn("ETA ~", line, "ETA must carry ~ (warm cache oscillates)")
        buf = io.StringIO()
        with contextlib.redirect_stderr(buf):
            sc._progress("zz-probe-stream", 20, phase="9/9",
                         t0=time.monotonic() - 10, force=True)
        self.assertIn("~2/s", buf.getvalue(),
                      "streaming phases without total show done + rate")


class JobsFlag(unittest.TestCase):
    """D-PAR (#166): --jobs is the canonical parallelism flag (empty library, no
    media decode involved, so these run in seconds)."""

    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp(prefix="dedup_jobsflag_"))
        self.lib = os.path.join(self.tmp, "lib")
        os.makedirs(self.lib)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def try_scan(self, *extra):
        out = os.path.join(self.tmp, "o")
        shutil.rmtree(out, ignore_errors=True)
        cache = os.path.join(self.tmp, "cache.sqlite3")  # P7: never the real cache
        args = [sys.executable, "-I", os.path.join(SCRIPTS, "scan.py"),
                self.lib, "--out", out, "--cache", cache,
                "--min-age", "0", "--no-thumbs"] + list(extra)
        return run(args), out

    def test_alias_agrees(self):
        r, out = self.try_scan("--jobs", "2", "--workers", "2")
        self.assertEqual(r.returncode, 0, "agreeing --jobs/--workers failed:\n" + r.stderr[-2000:])
        with open(os.path.join(out, "plan.json")) as f:
            plan = json.load(f)
        self.assertEqual(plan["scan_options"]["workers"], 2)

    def test_conflicting_alias_rejected(self):
        r, _ = self.try_scan("--jobs", "2", "--workers", "3")
        self.assertNotEqual(r.returncode, 0, "conflicting --jobs/--workers must fail")
        self.assertIn("--jobs and --workers disagree", r.stderr)

    def test_zero_jobs_rejected(self):
        r, _ = self.try_scan("--jobs", "0")
        self.assertNotEqual(r.returncode, 0, "--jobs 0 must fail")
        self.assertIn("--jobs/--workers must be >= 1", r.stderr)

    def test_parse_args_maps_jobs(self):
        sys.path.insert(0, SCRIPTS)
        try:
            import scan as sc
        finally:
            sys.path.remove(SCRIPTS)
        out = os.path.join(self.tmp, "o2")
        a = sc.parse_args([self.lib, "--out", out, "--jobs", "3"])
        self.assertEqual(a["workers"], 3)
        a = sc.parse_args([self.lib, "--out", out, "--workers", "2"])
        self.assertEqual(a["workers"], 2)


if __name__ == "__main__":
    for tool in ("ffmpeg", "ffprobe", "exiftool"):
        if not shutil.which(tool):
            print(f"FAIL: {tool} not found")
            sys.exit(1)
    unittest.main(verbosity=2)
