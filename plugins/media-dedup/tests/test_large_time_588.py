#!/usr/bin/env python3
"""#588 DEDUP-LARGE-LIBRARY-TIME fail-before tests.

Covers:
1. Phase 5/6 print the candidate pair count before starting and phase 6 uses
   ONE monotonic counter (no separate 'video verify N/N' line); phase 8 thumbs
   progress carries a total.
2. Phase 4 progress/ETA counts only uncached units on a resume: the total is
   the number of missing fingerprints, never all units (the old code showed
   cached items as done and reported a near-zero ETA while work remained).
3. The fast exact frame gate used by the phase 6 index is equivalent to the
   reference related_video predicate (same verdicts).

Run: python3 -I plugins/media-dedup/tests/test_large_time_588.py
"""
import contextlib
import io
import json
import os
import random
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPTS = os.path.join(os.path.dirname(HERE), "skills", "media-dedup", "scripts")
sys.path.insert(0, SCRIPTS)
import scan  # noqa: E402

FF = ["ffmpeg", "-nostdin", "-hide_banner", "-v", "error", "-y"]
HAVE = bool(shutil.which("ffmpeg") and shutil.which("ffprobe") and shutil.which("exiftool"))


def run(cmd, **kw):
    return subprocess.run(cmd, capture_output=True, text=True, **kw)


def ff(*args):
    r = run(FF + list(args))
    if r.returncode != 0:
        raise RuntimeError("ffmpeg failed: " + " ".join(args) + "\n" + r.stderr[-500:])


def plasma(k, size="320x240"):
    a, b, c = 11 + 7 * k, 9 + 5 * k, 61 + 13 * k
    return (f"nullsrc=size={size},format=rgb24,geq="
            f"r='128+127*sin(X/{a}+Y/{c}+sin(Y/{b})*3)':"
            f"g='128+127*sin(X/{b + 13}-Y/{a + 17}+sin(X/{c})*2)':"
            f"b='128+127*sin((X+Y)/{a + b}+sin(X*Y/{c * 900})*4)'")


def make_image(path, k=1, size="320x240", q="2"):
    ff("-f", "lavfi", "-i", plasma(k, size), "-frames:v", "1", "-q:v", q, path)


def make_video(path, src, seconds, crf="14"):
    ff("-f", "lavfi", "-i", src, "-f", "lavfi", "-i",
       f"anoisesrc=d={seconds}:c=pink:a=0.5:seed=3",
       "-t", str(seconds), "-c:v", "libx264", "-crf", crf, "-pix_fmt", "yuv420p",
       "-c:a", "aac", "-b:a", "128k", "-shortest", path)


class GateEquivalence(unittest.TestCase):
    def test_fast_frame_gate_matches_reference(self):
        self.assertTrue(callable(getattr(scan, "_frames_hit_at_least", None)),
                        "fast exact frame gate is missing (#588)")
        rng = random.Random(588)
        for _ in range(200):
            n = rng.randint(2, 9)
            fa = [rng.getrandbits(64) for _ in range(n)]
            fb = [rng.getrandbits(64) for _ in range(rng.randint(2, 9))]
            # sometimes plant a near match (within 8 bits) to exercise hits
            if rng.random() < 0.5:
                x = fa[0]
                flip = sum(1 << b for b in rng.sample(range(64), rng.randint(0, 8)))
                fb[0] = x ^ flip
            for limit in (8, 10):
                need = scan._hits_needed(len(fa))
                ref_hits = sum(1 for x in fa if any(scan.sl.ham(x, y) <= limit for y in fb))
                ref = ref_hits / len(fa) >= 0.6
                got = scan._frames_hit_at_least(fa, fb, limit, need)
                self.assertEqual(got, ref, (fa, fb, limit, need))


@unittest.skipUnless(HAVE, "needs ffmpeg + ffprobe + exiftool")
class ProgressAndCandidates(unittest.TestCase):
    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp(prefix="dedup_588_"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.lib = os.path.join(self.tmp, "lib")
        os.makedirs(self.lib)
        # images: exact copy, re-encode, half resize (3 exact-class reps in buckets)
        base = os.path.join(self.lib, "img_base.jpg")
        make_image(base, 1)
        shutil.copy2(base, os.path.join(self.lib, "img_copy.jpg"))
        ff("-i", base, "-frames:v", "1", "-q:v", "12", os.path.join(self.lib, "img_q12.jpg"))
        ff("-i", base, "-vf", "scale=160:120", "-frames:v", "1", "-q:v", "3",
           os.path.join(self.lib, "img_half.jpg"))
        # videos: same aspect; base, re-encode (same), trim (related), distractor
        vsrc = "testsrc2=size=160x90:rate=10"
        make_video(os.path.join(self.lib, "v_base.mp4"), vsrc, 4)
        ff("-i", os.path.join(self.lib, "v_base.mp4"), "-c:v", "libx264", "-crf", "24",
           "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "128k",
           os.path.join(self.lib, "v_re.mp4"))
        ff("-i", os.path.join(self.lib, "v_base.mp4"), "-t", "2", "-c:v", "libx264", "-crf", "14",
           "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "128k",
           os.path.join(self.lib, "v_trim.mp4"))
        make_video(os.path.join(self.lib, "v_other.mp4"), vsrc, 7, crf="20")
        for d, _, fs in os.walk(self.lib):
            for f in fs:
                os.utime(os.path.join(d, f), (1_600_000_000, 1_600_000_000))

    def scan(self, out, *extra):
        return run([sys.executable, "-I", os.path.join(SCRIPTS, "scan.py"), self.lib,
                    "--out", out, "--min-age", "0", "--jobs", "2", "--cache", "", *extra])

    def test_candidates_single_phase6_counter_and_phase8_total(self):
        out = os.path.join(self.tmp, "out")
        r = self.scan(out)
        self.assertEqual(r.returncode, 0, r.stderr[-2000:])
        err = r.stderr
        self.assertRegex(err, r"image candidates: \d+ pair\(s\) in \d+ bucket\(s\)")
        m6 = re.search(r"video candidates: (\d+) pair\(s\) in (\d+) bucket\(s\)", err)
        self.assertTrue(m6, "phase 6 candidate pair count not printed before work:\n" + err[-1000:])
        vcand = int(m6.group(1))
        # candidate lines come before their phase openers
        self.assertLess(err.index("image candidates:"), err.index("[dedup 5/8]"))
        self.assertLess(err.index("video candidates:"), err.index("[dedup 6/8]"))
        # phase 5 denominator is the candidate pair work, not the bucket count
        m5 = re.search(r"image candidates: (\d+) pair", err)
        p5 = re.findall(r"\[dedup 5/8\] image buckets (\d+)/(\d+) \(", err)
        self.assertTrue(p5, "phase 5 progress missing")
        self.assertEqual(int(p5[0][1]), int(m5.group(1)),
                         "phase 5 progress is not weighted by pair count")
        # phase 6: one monotonic counter, no 'video verify' sub-counter
        p6 = re.findall(r"\[dedup 6/8\] video pairs (\d+)/(\d+) \(", err)
        self.assertTrue(p6, "phase 6 counter missing")
        self.assertNotIn("video verify", err)
        vals = [int(a) for a, _ in p6]
        self.assertEqual(vals, sorted(vals), "phase 6 counter is not monotonic")
        self.assertEqual({int(b) for _, b in p6}, {vcand})
        self.assertEqual(vals[0], 0)
        self.assertEqual(vals[-1], vcand)
        # phase 8: total shown on every thumbs line
        p8 = re.findall(r"\[dedup 8/8\] thumbs (\d+)/(\d+) \(", err)
        self.assertTrue(p8, "phase 8 thumbs progress has no total:\n" +
                        "\n".join(l for l in err.splitlines() if "[dedup 8/8]" in l))
        vals8 = [int(a) for a, _ in p8]
        total8 = int(p8[0][1])
        self.assertGreater(total8, 0)
        self.assertEqual(vals8, sorted(vals8))
        self.assertEqual(vals8[-1], total8)

    def test_resume_phase4_total_is_uncached_only(self):
        lib = os.path.join(self.tmp, "resume_lib")
        os.makedirs(lib)
        for i in range(3):
            pth = os.path.join(lib, f"old{i}.jpg")
            make_image(pth, 10 + i)
            os.utime(pth, (1_600_000_000, 1_600_000_000))
        cache = os.path.join(self.tmp, "cache.sqlite")
        warm = run([sys.executable, "-I", os.path.join(SCRIPTS, "scan.py"), lib,
                    "--out", os.path.join(self.tmp, "warm"), "--min-age", "0",
                    "--no-thumbs", "--jobs", "2", "--cache", cache])
        self.assertEqual(warm.returncode, 0, warm.stderr[-1000:])
        for i in range(2):
            pth = os.path.join(lib, f"new{i}.jpg")
            make_image(pth, 20 + i)
            os.utime(pth, (1_600_000_000, 1_600_000_000))
        log = os.path.join(self.tmp, "prog.jsonl")
        wrapper = os.path.join(self.tmp, "wrap.py")
        with open(wrapper, "w", encoding="utf-8") as fh:
            fh.write(r'''
import json, sys
scripts, lib, out, cache, log = sys.argv[1:]
sys.path.insert(0, scripts)
import scan as sc
orig = sc._progress
def wrapped(msg, done, total=None, phase=None, t0=None, force=False):
    if phase == "4/8" and msg == "fingerprints":
        with open(log, "a") as f:
            f.write(json.dumps([done, total]) + "\n")
    return orig(msg, done, total, phase, t0, force)
sc._progress = wrapped
sys.argv = ["scan.py", lib, "--out", out, "--min-age", "0", "--no-thumbs",
            "--jobs", "2", "--cache", cache]
sc.main()
''')
        res = run([sys.executable, "-I", wrapper, SCRIPTS, lib,
                   os.path.join(self.tmp, "resumed"), cache, log])
        self.assertEqual(res.returncode, 0, res.stderr[-2000:])
        with open(log, encoding="utf-8") as fh:
            calls = [json.loads(ln) for ln in fh if ln.strip()]
        self.assertTrue(calls, "phase 4 progress never called")
        # Only the 2 uncached units count: the old code reported total=5 and
        # started with done=3 (cached), producing ETA ~0 while work remained.
        self.assertEqual(calls[0], [0, 2], calls)
        self.assertEqual({total for _, total in calls}, {2}, calls)
        self.assertEqual(calls[-1][0], 2, calls)
        self.assertTrue(any(0 < done < 2 for done, _ in calls) or len(calls) >= 2,
                        "progress did not advance over uncached work")


if __name__ == "__main__":
    unittest.main(verbosity=2)
