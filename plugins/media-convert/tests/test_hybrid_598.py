#!/usr/bin/env python3
"""CONV-HYBRID (#598): fail-before tests for `--hwaccel hybrid`.

Covers:
  1. CLI/helpers: hybrid is an accepted hwaccel value; --gpu-jobs/--hybrid-route
     require hybrid; routing helper sends large frames to GPU and small to CPU.
  2. Without a usable GPU: `--hwaccel hybrid` behaves exactly as CPU-only
     (all items CPU with --jobs workers, no fallback warnings, identical
     output bytes to the CPU-only run).
  3. With a simulated GPU backend (POSIX fake ffmpeg reporting nvenc):
     CPU and GPU pools both pull from the one queue; journal order == plan
     order; per-item journal `hwaccel` records the backend; `--hybrid-route
     large` sends the 1080p item to GPU and small items to CPU.
  4. Hybrid resume (FAIL_AFTER seam) and undo restore the original tree like a
     single-backend run.
  5. Benchmark on a mixed fixture (bench_hybrid.py --simulate-gpu) shows a
     speed gain and a size difference.

Run: python3 -I plugins/media-convert/tests/test_hybrid_598.py
"""
import hashlib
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
FAILED = []
POSIX = os.name != "nt"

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
            out += ["-c:v", "libx264" if enc == "h264_nvenc" else "libx265"]
            i += 2
            while i < len(args) and args[i] in ("-preset", "-tune", "-rc", "-cq", "-b:v"):
                if args[i] == "-cq":
                    out += ["-crf", args[i+1]]
                    i += 2
                else:
                    i += 2
            continue
        out.append(a); i += 1
    args = out
sys.exit(subprocess.call([REAL] + args))
'''


def check(cond, msg, detail=""):
    if cond:
        print("ok   %s" % msg)
    else:
        FAILED.append(msg)
        print("FAIL %s %s" % (msg, detail))


def sh(cmd, env=None):
    return subprocess.run(cmd, capture_output=True, text=True, env=env)


def make_clip(path, size="320x240", seconds=1.0, seed=0):
    r = sh(FF + ["-f", "lavfi", "-i", "testsrc2=size=%s:rate=10:duration=%g" % (size, seconds),
                 "-c:v", "mpeg4", "-q:v", "5", "-pix_fmt", "yuv420p",
                 "-vf", "hue=h=%d" % seed, path])
    assert r.returncode == 0, r.stderr
    old = time.time() - 3600
    os.utime(path, (old, old))


def make_lib(base, specs):
    os.makedirs(base, exist_ok=True)
    for i, (name, size, secs) in enumerate(specs):
        make_clip(os.path.join(base, name), size, secs, seed=i * 35)
    return base


def scan(lib, out, cache):
    return sh([sys.executable, "-I", os.path.join(SCRIPTS, "scan.py"), lib,
               "--out", out, "--min-age", "0", "--cache", cache])


def apply(plan_dir, *args, env=None):
    e = dict(os.environ)
    if env:
        e.update(env)
    return sh([sys.executable, "-I", os.path.join(SCRIPTS, "apply.py"), plan_dir] + list(args),
              env=e)


def undo(plan_dir, *args):
    return sh([sys.executable, "-I", os.path.join(SCRIPTS, "undo.py"), plan_dir] + list(args))


def journal(plan_dir):
    p = os.path.join(plan_dir, "journal.jsonl")
    if not os.path.exists(p):
        return []
    with open(p, encoding="utf-8") as fh:
        return [json.loads(ln) for ln in fh if ln.strip()]


def tree(base, skip=("media-convert-backup",)):
    out = {}
    for root, dirs, files in os.walk(base):
        dirs[:] = [d for d in dirs if d not in skip]
        for f in files:
            p = os.path.join(root, f)
            h = hashlib.sha256(open(p, "rb").read()).hexdigest()
            out[os.path.relpath(p, base)] = h
    return out


def cli_helpers(tmp):
    sys.path.insert(0, SCRIPTS)
    import apply as ap
    import hwaccel as hw
    check("hybrid" in hw.CHOICES and hw.resolve("hybrid", "ffmpeg") is None,
          "hwaccel: hybrid is a CLI choice and never resolves as a single backend")
    big = {"video": {"width": 1920, "height": 1080}}
    small = {"video": {"width": 640, "height": 360}, "size": 1000}
    check(ap.hybrid_route(big, "large") == "gpu" and ap.hybrid_route(small, "large") == "cpu"
          and ap.hybrid_route(big, "off") is None,
          "hybrid_route: large frames -> gpu, small -> cpu, off -> any pool")
    check(ap.hybrid_item_backend(big, "nvenc", "large") == "nvenc"
          and ap.hybrid_item_backend(small, "nvenc", "large") is None
          and ap.hybrid_item_backend(big, None, "large") is None,
          "hybrid_item_backend: GPU item gets backend, CPU item None, no GPU None")
    try:
        ap.parse_args(["PLAN", "--hwaccel", "hybrid", "--gpu-jobs", "2",
                       "--hybrid-route", "large"])
        ok = True
    except SystemExit:
        ok = False
    check(ok, "parse_args accepts --hwaccel hybrid --gpu-jobs 2 --hybrid-route large")
    try:
        ap.parse_args(["PLAN", "--gpu-jobs", "0"])
        ok = False
    except SystemExit:
        ok = True
    check(ok, "parse_args refuses --gpu-jobs 0")


def no_gpu_cpu_only(tmp):
    specs = [("a.mp4", "320x240", 1.0), ("b.mp4", "320x240", 1.0)]
    lc = make_lib(os.path.join(tmp, "lib-cpu"), specs)
    lh = make_lib(os.path.join(tmp, "lib-hyb"), specs)
    cache = os.path.join(tmp, "cache.sqlite3")
    pc, ph = os.path.join(tmp, "plan-cpu"), os.path.join(tmp, "plan-hyb")
    rc, rh = scan(lc, pc, cache), scan(lh, ph, cache)
    check(rc.returncode == 0 and rh.returncode == 0, "no-GPU fixture scans exit 0",
          (rc.stderr, rh.stderr))
    if rc.returncode != 0 or rh.returncode != 0:
        return
    bad1 = apply(pc, "--dry-run", "--gpu-jobs", "2")
    check(bad1.returncode == 2 and "--gpu-jobs requires --hwaccel hybrid" in (bad1.stderr or ""),
          "--gpu-jobs without hybrid is refused with exit 2", bad1.stderr[-300:])
    bad2 = apply(pc, "--dry-run", "--hybrid-route", "large")
    check(bad2.returncode == 2 and "--hybrid-route requires --hwaccel hybrid" in (bad2.stderr or ""),
          "--hybrid-route without hybrid is refused with exit 2", bad2.stderr[-300:])
    r1 = apply(pc, "--apply", "--hwaccel", "off", "--jobs", "1", "--progress", "off")
    r2 = apply(ph, "--apply", "--hwaccel", "hybrid", "--jobs", "1", "--gpu-jobs", "2",
               "--progress", "off", env={"MEDIA_CONVERT_HYBRID_GPU_BACKEND": "none"})
    check(r1.returncode == 0 and r2.returncode == 0, "CPU-only and no-GPU hybrid runs exit 0",
          (r1.stderr[-400:], r2.stderr[-400:]))
    check("no usable GPU backend" in (r2.stdout or ""),
          "no-GPU hybrid reports CPU-only mode", (r2.stdout or "")[-400:])
    jc = [x for x in journal(pc) if x.get("op") == "convert" and x.get("status") == "done"]
    jh = [x for x in journal(ph) if x.get("op") == "convert" and x.get("status") == "done"]
    check(len(jc) == len(jh) == 2, "both runs converted both items", (len(jc), len(jh)))
    check(all(x.get("hwaccel") == "off" for x in jh)
          and not any(str(w).startswith("hwaccel_fallback")
                      for x in jh for w in (x.get("warnings") or [])),
          "no-GPU hybrid journals CPU-only items with no fallback warnings",
          [(x.get("id"), x.get("hwaccel"), x.get("warnings")) for x in jh])
    check(tree(lc) == tree(lh), "no-GPU hybrid output tree == CPU-only output tree",
          (tree(lc), tree(lh)))


def simulated_gpu(tmp):
    if not POSIX:
        print("skip simulated GPU wrapper on native Windows")
        return
    wrap = os.path.join(tmp, "fake_ffmpeg.py")
    with open(wrap, "w", encoding="utf-8") as fh:
        fh.write(WRAPPER)
    os.chmod(wrap, 0o755)
    specs = [("v1.mp4", "320x240", 1.0), ("v2.mp4", "320x240", 1.0),
             ("v3.mp4", "320x240", 1.0), ("v4.mp4", "320x240", 1.0)]
    lib = make_lib(os.path.join(tmp, "lib-gpu"), specs)
    cache = os.path.join(tmp, "cache.sqlite3")
    pd = os.path.join(tmp, "plan-gpu")
    rs = scan(lib, pd, cache)
    check(rs.returncode == 0, "GPU fixture scan exits 0", rs.stderr[-500:])
    if rs.returncode != 0:
        return
    plan = json.load(open(os.path.join(pd, "plan.json"), encoding="utf-8"))
    want = [i["id"] for i in plan["items"] if i["class"] in ("remux", "reencode")]
    before = tree(lib)
    r = apply(pd, "--apply", "--hwaccel", "hybrid", "--jobs", "1", "--gpu-jobs", "1",
              "--ffmpeg", wrap, "--progress", "off")
    check(r.returncode == 0, "simulated-GPU hybrid run exits 0", r.stderr[-800:])
    recs = [x for x in journal(pd) if x.get("op") == "convert" and x.get("status") == "done"]
    check([x["id"] for x in recs] == want, "hybrid journal order == plan order",
          ([x["id"] for x in recs], want))
    backs = [x.get("hwaccel") for x in recs]
    check("nvenc" in backs and "off" in backs,
          "both GPU and CPU pools processed items (journal hwaccel per item)", backs)
    check(any(x.get("encoder") == "h264_nvenc" for x in recs)
          and any(x.get("encoder") == "libx264" for x in recs),
          "journal records the encoder per item",
          [(x.get("id"), x.get("encoder")) for x in recs])
    check(all(x.get("status") == "done" for x in recs), "all hybrid items done",
          [(x.get("id"), x.get("status"), x.get("failures")) for x in recs])
    # undo restores the original tree (byte-identical to a fresh fixture)
    ru = undo(pd)
    check(ru.returncode == 0, "hybrid undo exits 0", ru.stderr[-500:])
    check(tree(lib) == before, "hybrid undo restores the original tree",
          (tree(lib), before))

    # routing: a 1080p item goes to GPU, small items to CPU with --hybrid-route large
    lib2 = make_lib(os.path.join(tmp, "lib-route"),
                    [("big.mp4", "1920x1080", 0.5), ("small.mp4", "160x120", 0.5)])
    pd2 = os.path.join(tmp, "plan-route")
    rr = scan(lib2, pd2, cache)
    check(rr.returncode == 0, "route fixture scan exits 0", rr.stderr[-500:])
    if rr.returncode == 0:
        r2 = apply(pd2, "--apply", "--hwaccel", "hybrid", "--jobs", "1", "--gpu-jobs", "1",
                   "--hybrid-route", "large", "--ffmpeg", wrap, "--progress", "off")
        check(r2.returncode == 0, "routed hybrid run exits 0", r2.stderr[-800:])
        plan2 = json.load(open(os.path.join(pd2, "plan.json"), encoding="utf-8"))
        by_src = {os.path.basename(i["src"]): i["id"] for i in plan2["items"]}
        recs2 = {x["id"]: x for x in journal(pd2)
                 if x.get("op") == "convert" and x.get("status") == "done"}
        big_id, small_id = by_src.get("big.mp4"), by_src.get("small.mp4")
        check(big_id in recs2 and recs2[big_id].get("hwaccel") == "nvenc",
              "--hybrid-route large sends the 1080p item to GPU",
              str(recs2.get(big_id)))
        check(small_id in recs2 and recs2[small_id].get("hwaccel") == "off",
              "--hybrid-route large sends the small item to CPU",
              str(recs2.get(small_id)))

    # resume: a first hybrid run with --only converts a subset; a second run
    # skips the done items and finishes the rest; undo restores everything.
    lib3 = make_lib(os.path.join(tmp, "lib-resume"), specs)
    pd3 = os.path.join(tmp, "plan-resume")
    r3 = scan(lib3, pd3, cache)
    check(r3.returncode == 0, "resume fixture scan exits 0", r3.stderr[-500:])
    if r3.returncode == 0:
        before3 = tree(lib3)
        plan3 = json.load(open(os.path.join(pd3, "plan.json"), encoding="utf-8"))
        ids3 = [i["id"] for i in plan3["items"] if i["class"] in ("remux", "reencode")]
        rk = apply(pd3, "--apply", "--hwaccel", "hybrid", "--jobs", "1", "--gpu-jobs", "1",
                   "--ffmpeg", wrap, "--progress", "off", "--only", ",".join(ids3[:2]))
        check(rk.returncode == 0, "hybrid partial run exits 0", rk.stderr[-800:])
        done1 = [x for x in journal(pd3) if x.get("op") == "convert" and x.get("status") == "done"]
        check(len(done1) == 2, "hybrid partial run journaled two done items", len(done1))
        rf = apply(pd3, "--apply", "--hwaccel", "hybrid", "--jobs", "1", "--gpu-jobs", "1",
                   "--ffmpeg", wrap, "--progress", "off")
        check(rf.returncode == 0, "hybrid resume run exits 0", rf.stderr[-800:])
        done2 = [x for x in journal(pd3) if x.get("op") == "convert" and x.get("status") == "done"]
        check(len(done2) == 4 and {x["id"] for x in done2} == set(ids3),
              "hybrid resume finished all four items", (len(done2), [x["id"] for x in done2]))
        ru3 = undo(pd3)
        check(ru3.returncode == 0, "hybrid resumed run undo exits 0", ru3.stderr[-500:])
        check(tree(lib3) == before3, "hybrid resume + undo restores the original tree",
              (tree(lib3), before3))


def benchmark(tmp):
    if not POSIX:
        print("skip benchmark simulated wrapper on native Windows")
        return
    r = sh([sys.executable, "-I", os.path.join(HERE, "bench_hybrid.py"),
            "--work", os.path.join(tmp, "bench"), "--simulate-gpu",
            "--small", "2", "--large", "2", "--seconds", "1", "--jobs", "2"])
    check(r.returncode == 0, "bench_hybrid exits 0", r.stderr[-800:])
    if r.returncode != 0:
        return
    try:
        res = json.loads(r.stdout)
    except ValueError:
        check(False, "bench_hybrid prints JSON", r.stdout[-500:])
        return
    check(res["cpu"]["returncode"] == 0 and res["hybrid"]["returncode"] == 0,
          "benchmark CPU and hybrid runs exit 0", res)
    check(res.get("speedup", 0) > 1.0, "benchmark shows a hybrid speed gain", res)
    check(res.get("size_ratio_hybrid_vs_cpu") != 1.0,
          "benchmark shows a size difference", res)
    check("nvenc" in res["hybrid"]["hwaccel"] and "off" in res["hybrid"]["hwaccel"],
          "benchmark hybrid journal has GPU and CPU items", res["hybrid"]["hwaccel"])


def main():
    for tool in ("ffmpeg", "ffprobe", "exiftool"):
        if not shutil.which(tool):
            print("FAIL: %s not found" % tool)
            return 1
    tmp = os.path.realpath(tempfile.mkdtemp(prefix="conv-hybrid-"))
    os.environ["XDG_CACHE_HOME"] = os.path.join(tmp, "xdg")
    try:
        cli_helpers(tmp)
        no_gpu_cpu_only(tmp)
        simulated_gpu(tmp)
        benchmark(tmp)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    print("test_hybrid_598: %s"
          % ("ALL PASSED" if not FAILED else "%d FAILURES" % len(FAILED)))
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
