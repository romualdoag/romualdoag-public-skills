#!/usr/bin/env python3
"""Benchmark for CONV-HYBRID (#598): CPU-only vs hybrid on a mixed fixture.

Builds a synthetic mixed library (small + large clips), scans it twice and
runs media-convert apply CPU-only (`--hwaccel off --jobs N`) and hybrid
(`--hwaccel hybrid --jobs N --gpu-jobs N`), reporting wall time, total output
bytes, per-item journal backends and the speed/size differences as JSON.

On a machine with a usable GPU the real backend is used. Without one (CI), pass
`--simulate-gpu` to generate a fake ffmpeg that reports nvenc and maps its
encode to a faster/larger libx264 setting (veryfast CRF 20), so the scheduler
gain and the size difference are still measurable end-to-end. POSIX only for
the simulated wrapper.

Usage: python3 -I plugins/media-convert/tests/bench_hybrid.py [--work DIR]
       [--small 2] [--large 2] [--seconds 1] [--jobs 2] [--simulate-gpu]
"""
import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
SCRIPTS = os.path.join(ROOT, "skills", "media-convert", "scripts")
FF = ["ffmpeg", "-nostdin", "-hide_banner", "-v", "error", "-y"]

WRAPPER = r'''#!/usr/bin/env python3
import os, subprocess, sys
REAL = os.environ.get("FAKE_REAL_FFMPEG", "ffmpeg")
args = sys.argv[1:]
if args[:2] == ["-hide_banner", "-hwaccels"]:
    print("Hardware acceleration methods:")
    print("cuda")
    print("vaapi")
    sys.exit(0)
if args[:2] == ["-hide_banner", "-encoders"]:
    p = subprocess.run([REAL] + args, capture_output=True, text=True, errors="replace")
    out = p.stdout
    if "h264_nvenc" not in out:
        out += " V....D h264_nvenc               NVIDIA NVENC H.264 encoder\n"
    if "hevc_nvenc" not in out:
        out += " V....D hevc_nvenc               NVIDIA NVENC hevc encoder\n"
    sys.stdout.write(out); sys.stderr.write(p.stderr); sys.exit(p.returncode)
if "-c:v" in args and ("h264_nvenc" in args or "hevc_nvenc" in args):
    out = []
    i = 0
    while i < len(args):
        a = args[i]
        if a == "-c:v" and i + 1 < len(args) and args[i+1] in ("h264_nvenc", "hevc_nvenc"):
            enc = args[i+1]
            out += ["-c:v", "libx264" if enc == "h264_nvenc" else "libx265",
                    "-preset", "veryfast", "-crf", "20"]
            i += 2
            while i < len(args) and args[i] in ("-preset", "-tune", "-rc", "-cq", "-b:v"):
                i += 2
            continue
        out.append(a); i += 1
    args = out
sys.exit(subprocess.call([REAL] + args))
'''


def sh(cmd, env=None):
    return subprocess.run(cmd, capture_output=True, text=True, env=env)


def make_clip(path, size, seconds, seed):
    r = sh(FF + ["-f", "lavfi", "-i", "testsrc2=size=%s:rate=10:duration=%g" % (size, seconds),
                 "-c:v", "mpeg4", "-q:v", "5", "-pix_fmt", "yuv420p",
                 "-vf", "hue=h=%d" % seed, path])
    if r.returncode != 0:
        raise RuntimeError("fixture ffmpeg failed: " + r.stderr)
    old = time.time() - 3600
    os.utime(path, (old, old))


def main(argv=None):
    ap = argparse.ArgumentParser(description="CPU vs hybrid convert benchmark")
    ap.add_argument("--work")
    ap.add_argument("--small", type=int, default=2)
    ap.add_argument("--large", type=int, default=2)
    ap.add_argument("--seconds", type=float, default=1.0)
    ap.add_argument("--jobs", type=int, default=2)
    ap.add_argument("--simulate-gpu", action="store_true")
    a = ap.parse_args(argv)
    if a.simulate_gpu and os.name == "nt":
        print("--simulate-gpu uses a POSIX wrapper script (not Windows)", file=sys.stderr)
        return 2
    work = os.path.realpath(a.work or tempfile.mkdtemp(prefix="bench-hybrid-"))
    os.makedirs(work, exist_ok=True)
    os.environ["XDG_CACHE_HOME"] = os.path.join(work, "xdg")
    cache = os.path.join(work, "cache.sqlite3")
    lib = os.path.join(work, "lib")
    os.makedirs(lib, exist_ok=True)
    seed = 0
    for i in range(a.small):
        make_clip(os.path.join(lib, "small%02d.mp4" % i), "320x240", a.seconds, seed)
        seed += 40
    for i in range(a.large):
        make_clip(os.path.join(lib, "large%02d.mp4" % i), "1280x720", a.seconds, seed)
        seed += 40
    ffmpeg_extra = []
    if a.simulate_gpu:
        wrap = os.path.join(work, "fake_ffmpeg.py")
        with open(wrap, "w", encoding="utf-8") as fh:
            fh.write(WRAPPER)
        os.chmod(wrap, 0o755)
        ffmpeg_extra = ["--ffmpeg", wrap]

    def prepare(tag):
        ld = os.path.join(work, "lib-" + tag)
        if os.path.exists(ld):
            shutil.rmtree(ld)
        shutil.copytree(lib, ld)
        pd = os.path.join(work, "plan-" + tag)
        if os.path.exists(pd):
            shutil.rmtree(pd)
        r = sh([sys.executable, "-I", os.path.join(SCRIPTS, "scan.py"), ld, "--out", pd,
                "--min-age", "0", "--cache", cache])
        if r.returncode != 0:
            raise RuntimeError("scan failed: " + r.stderr[-800:])
        return ld, pd

    def run(tag, extra):
        ld, pd = prepare(tag)
        t0 = time.monotonic()
        r = sh([sys.executable, "-I", os.path.join(SCRIPTS, "apply.py"), pd, "--apply",
                "--progress", "off"] + ffmpeg_extra + extra)
        elapsed = time.monotonic() - t0
        recs = []
        jp = os.path.join(pd, "journal.jsonl")
        if os.path.exists(jp):
            with open(jp, encoding="utf-8") as fh:
                recs = [json.loads(ln) for ln in fh if ln.strip()]
        done = [x for x in recs if x.get("status") == "done"]
        total = sum(int(x.get("out_size") or 0) for x in done)
        return {"returncode": r.returncode, "seconds": round(elapsed, 3),
                "output_bytes": total, "items": len(done),
                "hwaccel": [x.get("hwaccel") for x in done],
                "stderr": (r.stderr or "")[-400:]}

    cpu = run("cpu", ["--hwaccel", "off", "--jobs", str(a.jobs)])
    hybrid = run("hybrid", ["--hwaccel", "hybrid", "--jobs", str(a.jobs),
                            "--gpu-jobs", str(a.jobs)])
    res = {"simulated_gpu": bool(a.simulate_gpu),
           "fixture": {"small": a.small, "large": a.large, "seconds": a.seconds},
           "jobs": a.jobs, "cpu": cpu, "hybrid": hybrid}
    if cpu["seconds"] > 0:
        res["speedup"] = round(cpu["seconds"] / hybrid["seconds"], 2)
    if cpu["output_bytes"]:
        res["size_ratio_hybrid_vs_cpu"] = round(
            hybrid["output_bytes"] / float(cpu["output_bytes"]), 3)
    print(json.dumps(res, indent=1, sort_keys=True))
    if a.work is None:
        shutil.rmtree(work, ignore_errors=True)
    return 0 if (cpu["returncode"] == 0 and hybrid["returncode"] == 0) else 1


if __name__ == "__main__":
    sys.exit(main())
