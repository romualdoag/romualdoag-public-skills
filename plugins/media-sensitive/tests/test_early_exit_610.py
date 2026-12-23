#!/usr/bin/env python3
"""SENS-EARLY-EXIT (#610): stop sampling a video once its tier is sensitive.

Fail-before: the old scan classified every sampled frame even when the unit
tier was already `sensitive` (a single very strong frame or two hits >= 1 s
apart), and ran the detector even when the second opinion was below 0.30
(frame_tier is already `safe`). Tiers must stay identical to a full pass.

Run: python3 -I plugins/media-sensitive/tests/test_early_exit_610.py
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
PLUGIN = os.path.dirname(HERE)
SCRIPTS = os.path.join(PLUGIN, "skills", "media-sensitive", "scripts")
SCAN = os.path.join(SCRIPTS, "scan.py")
sys.path.insert(0, SCRIPTS)
import classify as cl  # noqa: E402
import frames as fr  # noqa: E402
import scan as sc  # noqa: E402
import tiers  # noqa: E402

FF = ["ffmpeg", "-nostdin", "-hide_banner", "-v", "error", "-y"]
FAILED = []


def check(msg, cond, detail=""):
    if cond:
        print("ok   %s" % msg)
    else:
        FAILED.append(msg)
        print("FAIL %s %s" % (msg, detail))


def sh(cmd):
    return subprocess.run(cmd, capture_output=True, text=True)


def old(path, minutes=60):
    import time
    t = time.time() - minutes * 60
    os.utime(path, (t, t))


def vid(path, dur=3, src=None):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    src = src or "testsrc2=size=96x64:rate=5:duration=%d" % dur
    r = sh(FF + ["-f", "lavfi", "-i", src, "-c:v", "libx264", "-pix_fmt", "yuv420p", path])
    assert r.returncode == 0, r.stderr
    old(path)


def write_json(path, data):
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(data, fh)
    return path


def plan_of(out):
    with open(os.path.join(out, "plan.json"), encoding="utf-8") as fh:
        return json.load(fh)


def tier_of(plan, base):
    for u in plan["units"]:
        if any(os.path.basename(f["path"]) == base for f in u["files"]):
            return u["tier"]
    return None


def full_sample_times(path, even=20):
    dur = fr.probe_duration(path)
    base = fr.even_points(dur, even)
    scene = fr.scene_times(path, 0.3)
    return fr.merge_sample_times(base, scene, dur), base


def oracle_tier(path, spec, even=20):
    """Independent full-pass oracle: every sampled frame scored, no early exit."""
    times, _base = full_sample_times(path, even)
    th = tiers.thresholds()
    rows = []
    default = spec.get("default", {})
    frames = spec.get("frames", {})
    for idx, t in enumerate(times):
        rec = dict(default)
        rec.update(frames.get(str(idx), {}))
        row = {"t": t, "det_core": rec.get("det_core", 0.0), "det_body": 0.0,
               "det_covered": 0.0, "second": rec.get("second")}
        row["tier"] = tiers.frame_tier(row, th)
        rows.append(row)
    return tiers.unit_tier(rows, th, True)[0], times


def fake_backend_checks():
    """Detector is skipped only when second < 0.30; a high second alone still
    reaches review (the second model is never gated on the detector)."""
    def mk():
        rb = cl.RealBackend.__new__(cl.RealBackend)
        rb.sec = object()
        rb.pre = {"size": 8, "mean": [0.0, 0.0, 0.0], "std": [1.0, 1.0, 1.0],
                  "nsfw_index": 1}
        return rb

    calls = {"det": 0, "sec": 0}
    rb = mk()
    rb._second_batch = lambda pngs: [0.05] * len(pngs)

    def boom(pngs):
        calls["det"] += 1
        raise AssertionError("detector must be skipped when second < 0.30")

    rb._detect_batch = boom
    try:
        res = rb.classify_batch([("k", 0, "a"), ("k", 1, "b")])
        low_ok = (len(res) == 2 and calls["det"] == 0
                  and all(r["second"] == 0.05 and r["det_core"] == 0.0
                          and tiers.frame_tier(r, tiers.thresholds()) == "safe" for r in res))
    except Exception as exc:  # noqa: BLE001
        res, low_ok = None, False
        print("detail: %s" % exc)
    check("610 detector skip: batch skips detector when second < 0.30 (frame_tier safe)",
          low_ok, str(res))

    rb = mk()
    rb._second = lambda png: 0.05
    rb._detect = boom
    try:
        res = rb.classify("k", 0, "a")
        low_one = res["second"] == 0.05 and res["det_core"] == 0.0 \
            and tiers.frame_tier(res, tiers.thresholds()) == "safe"
    except Exception as exc:  # noqa: BLE001
        res, low_one = None, False
        print("detail: %s" % exc)
    check("610 detector skip: single-frame classify skips detector when second < 0.30",
          low_one, str(res))

    rb = mk()
    calls["det"] = 0
    rb._second_batch = lambda pngs: [0.9] * len(pngs)
    rb._detect_batch = lambda pngs: (calls.__setitem__("det", calls["det"] + 1)
                                     or [cl.summarize({}) for _ in pngs])
    res = rb.classify_batch([("k", 0, "a")])[0]
    check("610 detector skip: second >= 0.30 runs the detector and a high second alone is review",
          calls["det"] == 1 and res["second"] == 0.9
          and tiers.frame_tier(res, tiers.thresholds()) == "review", str(res))

    rb = mk()
    calls["det"] = 0
    rb._second_raw_batch = lambda raws: [0.02] * len(raws)
    rb._detect_raw_batch = boom
    try:
        res = rb.classify_raw_batch([("k", 0, None, {"det": "d", "sec": "s"})])
        raw_low = calls["det"] == 0 and res[0]["second"] == 0.02 and res[0]["det_core"] == 0.0
    except Exception as exc:  # noqa: BLE001
        res, raw_low = None, False
        print("detail: %s" % exc)
    check("610 detector skip: raw video batch skips the detector when second < 0.30",
          raw_low, str(res))

    rb = mk()
    calls["det"] = 0
    rb._second_raw_batch = lambda raws: [0.8] * len(raws)
    rb._detect_raw_batch = lambda raws: (calls.__setitem__("det", calls["det"] + 1)
                                         or [cl.summarize({}) for _ in raws])
    res = rb.classify_raw_batch([("k", 0, None, {"det": "d", "sec": "s"})])[0]
    check("610 detector skip: raw video high second still runs detector (not gated the other way)",
          calls["det"] == 1 and res["second"] == 0.8
          and tiers.frame_tier(res, tiers.thresholds()) == "review", str(res))


def helper_checks():
    cfi = getattr(fr, "coarse_fine_indices", None)
    check("610 helper: coarse_fine_indices exists and puts the base grid before scene extras",
          callable(cfi) and cfi([1.0, 3.0], [1.0, 2.0, 3.0, 4.0]) == ([0, 2], [1, 3]))
    chunks_fn = getattr(sc, "_early_chunks", None)
    chunks = list(chunks_fn(list(range(20)), 32)) if callable(chunks_fn) else None
    check("610 helper: early chunks probe 4 then grow geometrically (4, 8, 8)",
          chunks == [list(range(0, 4)), list(range(4, 12)), list(range(12, 20))],
          str(chunks))


def main():
    helper_checks()
    fake_backend_checks()
    tmp = os.path.realpath(tempfile.mkdtemp(prefix="sensitive-610-"))
    try:
        lib = os.path.join(tmp, "lib")
        vid(os.path.join(lib, "early_strong.mp4"), dur=4,
            src="testsrc2=size=96x64:rate=30:duration=4")
        vid(os.path.join(lib, "two_far.mp4"), dur=4,
            src="testsrc2=size=96x64:rate=30:duration=4")
        vid(os.path.join(lib, "two_close.mp4"), dur=4,
            src="testsrc2=size=96x64:rate=30:duration=4")
        vid(os.path.join(lib, "weak.mp4"), dur=4,
            src="testsrc2=size=96x64:rate=30:duration=4")
        vid(os.path.join(lib, "safe.mp4"), dur=4,
            src="testsrc2=size=96x64:rate=30:duration=4")
        scenes = os.path.join(lib, "scenes.mp4")
        r = sh(FF + ["-filter_complex",
                     "color=c=red:s=96x64:r=5:d=12[a];color=c=blue:s=96x64:r=5:d=12[b];"
                     "color=c=yellow:s=96x64:r=5:d=6[c];[a][b][c]concat=n=3:v=1:a=0[o]",
                     "-map", "[o]", "-c:v", "libx264", "-pix_fmt", "yuv420p", scenes])
        assert r.returncode == 0, r.stderr
        old(scenes)

        specs = {
            "early_strong.mp4": {"default": {"det_core": 0.01, "second": 0.01},
                                 "frames": {"3": {"det_core": 0.9, "second": 0.9}}},
            "two_far.mp4": {"default": {"det_core": 0.01, "second": 0.01},
                            "frames": {"3": {"det_core": 0.7, "second": 0.6},
                                       "10": {"det_core": 0.7, "second": 0.6}}},
            "two_close.mp4": {"default": {"det_core": 0.01, "second": 0.01},
                              "frames": {"3": {"det_core": 0.7, "second": 0.6},
                                         "5": {"det_core": 0.7, "second": 0.6}}},
            "weak.mp4": {"default": {"det_core": 0.01, "second": 0.01},
                         "frames": {"3": {"det_core": 0.7, "second": 0.6}}},
            "safe.mp4": {"default": {"det_core": 0.01, "second": 0.01}},
            "scenes.mp4": {"default": {"det_core": 0.01, "second": 0.01}},
        }
        log = os.path.join(tmp, "calls.jsonl")
        mock = write_json(os.path.join(tmp, "mock.json"),
                          {"call_log": log, "files": specs})
        out = os.path.join(tmp, "out")
        r = sh([sys.executable, "-I", SCAN, lib, "--out", out, "--min-age", "0",
                "--cache", "", "--mock", mock, "--progress", "off", "--even-points", "20"])
        check("610 scan runs on the early-exit fixtures", r.returncode == 0, r.stderr[-500:])
        if r.returncode != 0:
            return 1
        plan = plan_of(out)
        tiers_got = {base: tier_of(plan, base) for base in specs}
        check("610 tiers: early strong hit -> sensitive",
              tiers_got["early_strong.mp4"] == "sensitive", str(tiers_got))
        check("610 tiers: two hits >= 1 s apart -> sensitive",
              tiers_got["two_far.mp4"] == "sensitive", str(tiers_got))
        check("610 tiers: two hits < 1 s apart -> review",
              tiers_got["two_close.mp4"] == "review", str(tiers_got))
        check("610 tiers: one weak hit -> review",
              tiers_got["weak.mp4"] == "review", str(tiers_got))
        check("610 tiers: safe clip stays safe", tiers_got["safe.mp4"] == "safe")
        # Same tiers as an independent full pass (no early exit) on every fixture.
        for base, spec in specs.items():
            want, _times = oracle_tier(os.path.join(lib, base), spec, 20)
            check("610 parity: %s tier equals the full-pass oracle (%s)" % (base, want),
                  tiers_got[base] == want, "got %s want %s" % (tiers_got[base], want))

        calls = []
        with open(log, encoding="utf-8") as fh:
            for line in fh:
                if line.strip():
                    calls.append(json.loads(line))
        by_key = {}
        for c in calls:
            by_key.setdefault(c["key"], []).append(c["idx"])
        times_early, _ = full_sample_times(os.path.join(lib, "early_strong.mp4"))
        check("610 early exit: strong hit at frame 3 stops after the 4-frame probe",
              len(by_key.get("early_strong.mp4", [])) == 4
              and len(by_key.get("early_strong.mp4", [])) < len(times_early),
              "calls=%s sampled=%d" % (by_key.get("early_strong.mp4"), len(times_early)))
        times_far, _ = full_sample_times(os.path.join(lib, "two_far.mp4"))
        check("610 early exit: two-hit video stops before the remaining frames",
              len(by_key.get("two_far.mp4", [])) < len(times_far)
              and len(by_key.get("two_far.mp4", [])) == 12,
              "calls=%s sampled=%d" % (by_key.get("two_far.mp4"), len(times_far)))
        times_close, _ = full_sample_times(os.path.join(lib, "two_close.mp4"))
        check("610 early exit: non-sensitive videos still score every frame",
              len(by_key.get("two_close.mp4", [])) == len(times_close)
              and len(by_key.get("weak.mp4", [])) == len(full_sample_times(os.path.join(lib, "weak.mp4"))[0])
              and len(by_key.get("safe.mp4", [])) == len(full_sample_times(os.path.join(lib, "safe.mp4"))[0]),
              "two_close=%d/%d" % (len(by_key.get("two_close.mp4", [])), len(times_close)))
        # coarse-to-fine: coarse grid indices first, scene extras last (safe clip
        # scores all frames, so the call order is visible).
        times_sc, base_sc = full_sample_times(scenes)
        cfi = getattr(fr, "coarse_fine_indices", None)
        coarse, fine = cfi(base_sc, times_sc) if callable(cfi) else ([], [])
        got_order = by_key.get("scenes.mp4", [])
        check("610 coarse-to-fine: scene-change extras are processed after the coarse grid",
              callable(cfi) and len(fine) >= 1 and len(got_order) == len(times_sc)
              and got_order == coarse + fine and got_order != sorted(got_order),
              "order=%s coarse=%d fine=%d" % (got_order[:5], len(coarse), len(fine)))
        early_unit = [u for u in plan["units"]
                      if any(os.path.basename(f["path"]) == "early_strong.mp4" for f in u["files"])][0]
        check("610 docs/plan: early exit is recorded in the unit notes and hit count differs",
              early_unit["n_frames"] == 4 and early_unit["n_hit_frames"] == 1
              and any("early exit" in n for n in early_unit["notes"]),
              str(early_unit.get("notes")))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    # docs pin (fail-before: no early-exit documentation on old code)
    thresholds = open(os.path.join(PLUGIN, "skills", "media-sensitive", "references",
                                   "thresholds.md"), encoding="utf-8").read()
    devlog = open(os.path.join(PLUGIN, "DEVLOG.md"), encoding="utf-8").read()
    check("610 docs: thresholds.md documents early exit and hit-count/thumbnail differences",
          "early exit" in thresholds.lower() and "thumbnail" in thresholds.lower()
          and "hit" in thresholds.lower())
    check("610 docs: DEVLOG logs SENS-EARLY-EXIT (#610)",
          "SENS-EARLY-EXIT" in devlog and "#610" in devlog)
    if FAILED:
        print("\n%d failure(s)" % len(FAILED))
        return 1
    print("\nall checks passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
