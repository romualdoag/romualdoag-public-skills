#!/usr/bin/env python3
"""D12 benchmark: synthetic N-file library, scan --workers 1 vs --workers N (cold),
plus a warm rerun. Prints wall times, speed-up and verdict-cache hits; asserts the
cold plans are byte-identical (minus `created`).

Usage: python3 -I plugins/media-dedup/tests/bench_dedup.py [--files 2000] [--work DIR]

Synthetic media only (ffmpeg in a temp dir); nothing outside the temp dir is touched.
Not part of run_tests.py (timing, not pass/fail): numbers go to the DEVLOG row.
"""
import concurrent.futures as cf
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPTS = os.path.join(os.path.dirname(HERE), "skills", "media-dedup", "scripts")
FF = ["ffmpeg", "-nostdin", "-hide_banner", "-v", "error", "-y"]
STAMP = 1_600_000_000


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


def speech(seed, seconds):
    return (f"anoisesrc=d={seconds}:c=pink:a=0.5:seed={seed},"
            f"volume='0.1+0.9*abs(sin(2*PI*0.37*t))*abs(sin(2*PI*3.3*t))':eval=frame,lowpass=f=3400")


def mandel(k):
    return (f"mandelbrot=size=320x240:rate=30:start_scale={0.3 + 0.07 * (k % 12)}:"
            f"start_x={-0.7 + 0.05 * (k % 7)}:start_y={0.2 + 0.03 * (k % 5)}")


def build(lib, n_files):
    """Mostly images (orig + exact copy + re-encode + half resize), a few videos
    (orig + crf re-encode + exact copy + trimmed related). Returns file count."""
    phase_a, phase_b, copies = [], [], []
    nv = 10 if n_files >= 2000 else max(1, (n_files // 4) // 4)
    ni = n_files - 4 * nv
    nb = max(1, ni // 4)
    for k in range(nb):
        d = os.path.join(lib, f"img{k:04d}")
        os.makedirs(d, exist_ok=True)
        o, cp, q, h = (f"{d}/orig.jpg", f"{d}/copy.jpg", f"{d}/q.jpg", f"{d}/half.jpg")
        phase_a.append(("-f", "lavfi", "-i", plasma(k), "-frames:v", "1", "-q:v", "2", o))
        copies.append((o, cp))
        phase_b.append(("-i", o, "-frames:v", "1", "-q:v", "12", q))
        phase_b.append(("-i", o, "-vf", "scale=160:120", "-frames:v", "1", "-q:v", "3", h))
    for k in range(nv):
        d = os.path.join(lib, f"vid{k:04d}")
        os.makedirs(d, exist_ok=True)
        o = f"{d}/clip.mp4"
        phase_a.append(("-f", "lavfi", "-i", mandel(k), "-f", "lavfi", "-i", speech(k, 6),
                        "-t", "6", "-c:v", "libx264", "-crf", "14", "-pix_fmt", "yuv420p",
                        "-c:a", "aac", "-b:a", "128k", "-shortest", o))
        copies.append((o, f"{d}/copy.mp4"))
        phase_b.append(("-i", o, "-c:v", "libx264", "-crf", "23", "-pix_fmt", "yuv420p",
                        "-c:a", "aac", "-b:a", "128k", f"{d}/re.mp4"))
        phase_b.append(("-i", o, "-t", "3.4", "-c:v", "libx264", "-crf", "14",
                        "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "128k",
                        f"{d}/trim.mp4"))

    t0 = time.time()
    with cf.ThreadPoolExecutor(max_workers=os.cpu_count() or 4) as ex:
        done = 0
        for _ in ex.map(lambda a: ff(*a), phase_a):
            done += 1
            if done % 500 == 0:
                print(f"generated {done}/{len(phase_a) + len(phase_b)} ...", file=sys.stderr)
        for _ in ex.map(lambda a: ff(*a), phase_b):
            done += 1
            if done % 500 == 0:
                print(f"generated {done}/{len(phase_a) + len(phase_b)} ...", file=sys.stderr)
    for src, dst in copies:
        shutil.copy2(src, dst)
    for dd, _, fs in os.walk(lib):
        for f in fs:
            os.utime(os.path.join(dd, f), (STAMP, STAMP))
    n = sum(len(fs) for _, _, fs in os.walk(lib) for fs in [fs])
    print(f"library: {n} files in {time.time() - t0:.0f}s", file=sys.stderr)
    return n


def scan(lib, out, workers, cache=None):
    args = [sys.executable, "-I", SCRIPTS + "/scan.py", lib, "--out", out,
            "--min-age", "0", "--no-thumbs", "--workers", str(workers)]
    if cache:
        args += ["--cache", cache]
    t0 = time.time()
    r = run(args)
    dt = time.time() - t0
    if r.returncode != 0:
        raise RuntimeError(f"scan workers={workers} failed:\n" + r.stderr[-2000:])
    with open(os.path.join(out, "plan.json")) as f:
        plan = json.load(f)
    plan.pop("created", None)
    # provenance, not verdicts: the plan records which worker count produced it
    plan.get("scan_options", {}).pop("workers", None)
    return json.dumps(plan, sort_keys=True), dt


def main():
    n_files = int(sys.argv[sys.argv.index("--files") + 1]) if "--files" in sys.argv else 2000
    work = sys.argv[sys.argv.index("--work") + 1] if "--work" in sys.argv else None
    tmp = os.path.realpath(work or tempfile.mkdtemp(prefix="dedup_bench_"))
    keep = bool(work)
    try:
        lib = os.path.join(tmp, "lib")
        os.makedirs(lib, exist_ok=True)
        n = build(lib, n_files)
        workers_n = os.cpu_count() or 4
        p1, t1 = scan(lib, os.path.join(tmp, "o1"), 1)
        pn, tn = scan(lib, os.path.join(tmp, f"o{workers_n}"), workers_n)
        assert p1 == pn, "COLD PLANS DIFFER between --workers 1 and --workers N"
        pw, tw = scan(lib, os.path.join(tmp, "ow"), workers_n,
                       cache=os.path.join(tmp, f"o{workers_n}", "cache.sqlite"))
        assert pw == pn, "WARM PLAN DIFFERS"
        res = {"files": n, "workers_1_s": round(t1, 1), f"workers_{workers_n}_s": round(tn, 1),
               "warm_s": round(tw, 1), "speedup_cold": round(t1 / tn, 2) if tn else None,
               "plans_identical": True}
        print(json.dumps(res, indent=1))
        with open(os.path.join(tmp, "bench.json"), "w") as f:
            json.dump(res, f, indent=1)
    finally:
        if not keep:
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    main()
