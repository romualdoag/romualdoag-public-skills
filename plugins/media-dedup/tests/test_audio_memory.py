#!/usr/bin/env python3
"""DEDUP-AUDIO-MEM (#479): audio_features memory is O(1) in the track length.

Fail-before: the old implementation kept three n+1 Python prefix-sum lists
(and their int objects), so a 10-minute 8 kHz mono tone peaked at hundreds of
MB (15 min measured ~1.1 GB).  These checks run the feature pass in a child
process and assert the peak stays under 150 MB, including two concurrent
tasks; the parity checks compare env/zcr/hfr with the old prefix sums (short
arrays) and with an independent per-frame reference (long tone).
Run: python3 -I plugins/media-dedup/tests/test_audio_memory.py
"""
import array
import json
import math
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPTS = os.path.normpath(os.path.join(HERE, os.pardir, "skills", "media-dedup", "scripts"))

HELPER = r'''
import array, json, math, os, sys, time

scripts = sys.argv[1]
mode = sys.argv[2] if len(sys.argv) > 2 else "peak"
sys.path.insert(0, scripts)
import simlib as sl

def peak_mb():
    try:
        import resource
        r = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        return r / (1024.0 if sys.platform.startswith("linux") else 1048576.0)
    except Exception:
        return None

def ref_per_frame(samples):
    n = len(samples)
    fl = sl.AUDIO_FRAME
    env, zcr, hfr = [], [], []
    for i in range(0, n - fl + 1, sl.AUDIO_HOP):
        seg = samples[i:i + fl]
        e = sum(x * x for x in seg)
        rms = math.sqrt(e / fl) / 32768.0
        env.append(20 * math.log10(max(rms, 1e-5)))
        z = 0
        d = 0
        prev = seg[0]
        for x in seg[1:]:
            if (x >= 0) != (prev >= 0):
                z += 1
            dd = x - prev
            d += dd * dd
            prev = x
        zcr.append(z / (fl - 1))
        hfr.append(d / (4.0 * e) if e > 0 else 0.0)
    return {"env": env, "zcr": zcr, "hfr": hfr}

# 10 minutes at 8 kHz mono (the card's "10-15 min" lower bound).
base = array.array("h", (int(12000 * math.sin(2 * math.pi * i / 20)) for i in range(8000)))
samples = base * 600
t0 = time.time()
pk = peak_mb()
if pk is None:
    import tracemalloc
    tracemalloc.start()
    f = sl.audio_features(samples)
    _cur, traced = tracemalloc.get_traced_memory()
    peak = traced / 1e6
else:
    f = sl.audio_features(samples)
    peak = peak_mb()
out = {"peak_mb": round(peak, 2), "frames": len(f["env"]),
       "seconds": round(time.time() - t0, 2)}
if mode == "parity":
    ref = ref_per_frame(samples)
    out["parity_long"] = (f == ref)
    out["parity_len"] = [len(f["env"]), len(f["zcr"]), len(f["hfr"])]
print(json.dumps(out))
'''


def run_helper(mode="peak", timeout=600):
    return subprocess.run([sys.executable, "-I", "-c", HELPER, SCRIPTS, mode],
                          capture_output=True, text=True, timeout=timeout)


def ref_prefix(samples):
    """The old prefix implementation (issue #479 reference) kept verbatim."""
    n = len(samples)
    sq, dq, zc = [0] * (n + 1), [0] * (n + 1), [0] * (n + 1)
    prev = samples[0] if n else 0
    for i in range(n):
        x = samples[i]
        sq[i + 1] = sq[i] + x * x
        d = x - prev
        dq[i + 1] = dq[i] + d * d
        zc[i + 1] = zc[i] + ((x >= 0) != (prev >= 0))
        prev = x
    env, zcr, hfr = [], [], []
    fl = 160
    for i in range(0, n - fl + 1, 40):
        e = sq[i + fl] - sq[i]
        rms = math.sqrt(e / fl) / 32768.0
        env.append(20 * math.log10(max(rms, 1e-5)))
        zcr.append((zc[i + fl] - zc[i + 1]) / (fl - 1))
        d = dq[i + fl] - dq[i + 1]
        hfr.append(d / (4.0 * e) if e > 0 else 0.0)
    return {"env": env, "zcr": zcr, "hfr": hfr}


class AudioMemory(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        sys.path.insert(0, SCRIPTS)
        import simlib as sl
        cls.sl = sl

    def test_short_arrays_match_old_prefix_sums(self):
        import random
        rnd = random.Random(479)
        for n in (0, 1, 39, 40, 159, 160, 161, 200, 399, 400, 401, 777):
            a = array.array("h", (rnd.randrange(-32768, 32768) for _ in range(n)))
            self.assertEqual(self.sl.audio_features(a), ref_prefix(a), "len %d" % n)
        for pat in ([0] * 500,
                    [32767 if i % 2 else -32768 for i in range(900)],
                    [100] * 333):
            a = array.array("h", pat)
            self.assertEqual(self.sl.audio_features(a), ref_prefix(a))

    def test_long_tone_memory_bounded_and_parity(self):
        r = run_helper("parity", timeout=900)
        self.assertEqual(r.returncode, 0, r.stderr[-2000:])
        data = json.loads(r.stdout.strip().splitlines()[-1])
        self.assertEqual(data["frames"], 119997)
        self.assertLess(data["peak_mb"], 150.0,
                        "10-min audio_features peak RSS/traced %.1f MB >= 150 MB"
                        % data["peak_mb"])
        self.assertTrue(data["parity_long"], "long-tone env/zcr/hfr differ from per-frame reference")

    def test_two_concurrent_tasks_stay_bounded(self):
        cmd = [sys.executable, "-I", "-c", HELPER, SCRIPTS, "peak"]
        procs = [subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                  text=True) for _ in range(2)]
        outs = [p.communicate(timeout=900) for p in procs]
        for p, (out, err) in zip(procs, outs):
            self.assertEqual(p.returncode, 0, err[-2000:])
            data = json.loads(out.strip().splitlines()[-1])
            self.assertEqual(data["frames"], 119997)
            self.assertLess(data["peak_mb"], 150.0,
                            "concurrent task peak %.1f MB >= 150 MB" % data["peak_mb"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
