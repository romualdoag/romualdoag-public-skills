#!/usr/bin/env python3
"""Offline tests for media-sensitive. SYNTHETIC files only (ffmpeg test patterns), mock classifier.

Usage: python3 -I tests/run_tests.py
No network, no model weights, no numpy needed (numpy/real-model checks skip gracefully).
"""
import csv
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import types as _types
import unittest.mock as _mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPTS = os.path.join(ROOT, "skills", "media-sensitive", "scripts")
# Ambient user cache BEFORE main() redirects XDG_CACHE_HOME into the sandbox
# (P7: never the real user cache). Prereq checks that must see the real skill
# venv (e.g. doctor --json GPU notes) restore this value explicitly.
_REAL_XDG_CACHE_HOME = os.environ.get("XDG_CACHE_HOME")
sys.path.insert(0, SCRIPTS)
import apply as ap  # noqa: E402
import classify as cl  # noqa: E402
import fetch_models as fm  # noqa: E402
import frames as fr  # noqa: E402
import tiers  # noqa: E402

FF = ["ffmpeg", "-nostdin", "-hide_banner", "-v", "error", "-y"]
passed, failed = 0, []


def check(name, cond, detail=""):
    global passed
    if cond:
        passed += 1
        print("ok   %s" % name)
    else:
        failed.append(name)
        print("FAIL %s %s" % (name, detail))


def sh(cmd, env=None):
    return subprocess.run(cmd, capture_output=True, text=True, env=env)


def old(path, minutes=60):
    t = time.time() - minutes * 60
    os.utime(path, (t, t))


def img(path, src="testsrc2=size=160x120"):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    r = sh(FF + ["-f", "lavfi", "-i", src, "-frames:v", "1", path])
    assert r.returncode == 0, r.stderr
    old(path)


def vid(path, dur=3, src=None):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    src = src or "testsrc2=size=96x64:rate=5:duration=%d" % dur
    r = sh(FF + ["-f", "lavfi", "-i", src, "-c:v", "libx264", "-pix_fmt", "yuv420p", path])
    assert r.returncode == 0, r.stderr
    old(path)


def scan(roots, out, mock=None, extra=(), env=None):
    cmd = [sys.executable, "-I", os.path.join(SCRIPTS, "scan.py")] + list(roots) + ["--out", out]
    if mock:
        cmd += ["--mock", mock]
    if env is not None:
        merged = dict(os.environ)
        merged.update(env)
        env = merged
    return sh(cmd + list(extra), env=env)


def cp1252_script(script, *args):
    """Run a skill script with stdout/stderr forced to strict cp1252 (a native
    Windows code page, without needing Windows). Returns raw bytes."""
    code = (
        "import runpy, sys; "
        "sys.stdout.reconfigure(encoding='cp1252', errors='strict'); "
        "sys.stderr.reconfigure(encoding='cp1252', errors='strict'); "
        "sys.argv = [%r] + sys.argv[1:]; "
        "runpy.run_path(%r, run_name='__main__')"
        % (script, os.path.join(SCRIPTS, script))
    )
    return subprocess.run([sys.executable, "-I", "-c", code] + list(args),
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          timeout=300)


def unicode_console_tests(work):
    """WIN-UNICODE-CRASH (#594): a CJK/emoji file name with stdout/stderr forced
    to strict cp1252 must not crash scan, apply (dry-run and --apply) or undo.
    Fails on the pre-fix scripts (UnicodeEncodeError printing the path)."""
    w = os.path.join(work, "unicode594")
    lib = os.path.join(w, "lib")
    out = os.path.join(w, "plan_日本_😀")
    name = "foto_日本_😀.jpg"
    img(os.path.join(lib, "plain.jpg"))
    os.rename(os.path.join(lib, "plain.jpg"), os.path.join(lib, name))
    mock = write_json(os.path.join(w, "mock.json"), {"files": {
        name: {"det_core": 0.8, "second": 0.7}}})
    r = cp1252_script("scan.py", lib, "--out", out, "--mock", mock, "--min-age", "10")
    check("WIN-UNICODE sensitive scan.py exits 0 on cp1252 stdout",
          r.returncode == 0, r.stderr.decode("cp1252", "replace")[-300:])
    plan = os.path.join(out, "plan.json")
    r = cp1252_script("apply.py", plan, "--disposition", "rename",
                      "--progress", "off")
    check("WIN-UNICODE sensitive apply.py dry-run exits 0 on cp1252 stdout",
          r.returncode == 0 and b"[dry-run]" in r.stdout,
          r.stderr.decode("cp1252", "replace")[-300:])
    r = cp1252_script("apply.py", plan, "--disposition", "rename",
                      "--apply", "--progress", "off")
    check("WIN-UNICODE sensitive apply.py --apply exits 0 on cp1252 stdout",
          r.returncode == 0 and os.path.exists(os.path.join(out, "journal.jsonl")),
          r.stderr.decode("cp1252", "replace")[-300:])
    jr = os.path.join(out, "journal.jsonl")
    r = cp1252_script("undo.py", jr, "--dry-run", "--progress", "off")
    check("WIN-UNICODE sensitive undo.py --dry-run exits 0 on cp1252 stdout",
          r.returncode == 0, r.stderr.decode("cp1252", "replace")[-300:])
    r = cp1252_script("undo.py", jr, "--progress", "off")
    check("WIN-UNICODE sensitive undo.py exits 0 on cp1252 stdout",
          r.returncode == 0 and os.path.isfile(os.path.join(lib, name)),
          r.stderr.decode("cp1252", "replace")[-300:])


def write_json(path, data):
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(data, fh)
    return path


def plan_of(out):
    with open(os.path.join(out, "plan.json"), encoding="utf-8") as fh:
        return json.load(fh)


def tier_of(plan, basename):
    for u in plan["units"]:
        if any(os.path.basename(f["path"]) == basename for f in u["files"]):
            return u["tier"]
    return None


def tree(root):
    snap = []
    for d, dirs, files in os.walk(root):
        for n in sorted(dirs + files):
            p = os.path.join(d, n)
            st = os.stat(p)
            snap.append((p, st.st_size, st.st_mtime_ns))
    return sorted(snap)


def gradient(path):
    """Sum of absolute horizontal gradients of a grey decode (high = sharp)."""
    p = subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-i", path, "-vf", "scale=128:96,format=gray",
                        "-f", "rawvideo", "-"], capture_output=True)
    b = p.stdout
    return sum(abs(b[i] - b[i - 1]) for i in range(1, len(b)) if i % 128)


def g5_exclude_list(work):
    """G5: --exclude-list FILE skips the listed files (repair-first from media-repair)
    with the reason, before any grouping, decode or model call. Synthetic only."""
    lib = os.path.join(work, "g5lib")
    img(os.path.join(lib, "keep.jpg"))
    img(os.path.join(lib, "broken.jpg"))
    m = write_json(os.path.join(work, "g5mock.json"), {"files": {
        "keep.jpg": {"det_core": 0.02, "second": 0.05},
        "broken.jpg": {"det_core": 0.02, "second": 0.05}}})
    r = scan([lib], os.path.join(work, "g5out0"), m, ["--min-age", "10"])
    check("G5 without --exclude-list: both files are scanned",
          r.returncode == 0 and tier_of(plan_of(os.path.join(work, "g5out0")), "broken.jpg") == "safe")
    excl = os.path.join(work, "g5excl.txt")
    open(excl, "w").write("# repair-first files from media-repair\n\n%s\n" % os.path.join(lib, "broken.jpg"))
    out = os.path.join(work, "g5out")
    r = scan([lib], out, m, ["--min-age", "10", "--exclude-list", excl])
    plan = plan_of(out)
    skipped = {os.path.basename(s["path"]): s["reason"] for s in plan["skipped"]}
    check("G5 listed file is skipped with the reason (never grouped or analysed)",
          r.returncode == 0 and tier_of(plan, "broken.jpg") is None
          and "broken.jpg" in skipped and "repair-first" in skipped["broken.jpg"]
          and "--exclude-list" in skipped["broken.jpg"])
    check("G5 unlisted file is still scanned", tier_of(plan, "keep.jpg") == "safe")
    check("G5 plan records the exclude list", plan["settings"].get("exclude_list") == os.path.abspath(excl))
    check("G5 summary groups the excluded reason",
          "repair-first" in open(os.path.join(out, "summary.txt")).read())
    r = scan([lib], os.path.join(work, "g5out-missing"), m,
             ["--exclude-list", os.path.join(work, "nope.txt")])
    check("G5 missing list file is refused",
          r.returncode != 0 and "--exclude-list not found" in (r.stderr + r.stdout))


def repair_backup_575_tests(work):
    """#575: media-repair-backup/ never scanned (exact dir name only).

    Fail-before: the backup of a replaced original was grouped/analysed as
    another photo and counted in the plan. A <stamp>__<name> file in a normal
    folder and a look-alike folder name stay scanned.
    """
    lib = os.path.join(work, "rb575lib")
    stamp = "20261221-120000"
    img(os.path.join(lib, "a.jpg"))
    img(os.path.join(lib, "media-repair-backup", stamp + "__a.jpg"))
    img(os.path.join(lib, "normal", stamp + "__b.jpg"))
    img(os.path.join(lib, "media-repair-backup-old", "c.jpg"))
    cold = {"det_core": 0.02, "second": 0.05}
    m = write_json(os.path.join(work, "rb575mock.json"), {"files": {
        "a.jpg": cold, stamp + "__a.jpg": cold,
        stamp + "__b.jpg": cold, "c.jpg": cold}})
    out = os.path.join(work, "rb575out")
    r = scan([lib], out, m, ["--min-age", "10"])
    check("575 sensitive scan ok", r.returncode == 0, r.stdout + r.stderr)
    plan = plan_of(out)
    paths = [f["path"] for u in plan["units"] for f in u["files"]]
    norm = [p.replace("\\", "/") for p in paths]
    check("575 repair backup dir not scanned; pattern file and look-alike kept",
          any(p.endswith("/a.jpg") for p in norm)
          and any(p.endswith("normal/" + stamp + "__b.jpg") for p in norm)
          and any(p.endswith("media-repair-backup-old/c.jpg") for p in norm)
          and not any("media-repair-backup/" in p for p in norm),
          str(norm))
    skipped_paths = [s["path"].replace("\\", "/") for s in plan.get("skipped", [])]
    check("575 repair backup dir not counted as skipped",
          not any("media-repair-backup/" in p for p in skipped_paths),
          str(skipped_paths))
    for name in ("plan.json", "report.csv", "report.html", "summary.txt"):
        path = os.path.join(out, name)
        if os.path.isfile(path):
            text = open(path, encoding="utf-8", errors="replace").read()
            check("575 sensitive %s mentions no repair backup path" % name,
                  "media-repair-backup/" not in text
                  and "media-repair-backup\\" not in text)


def g5_unit_holdback(work):
    """G5 fixes. S09-first: a listed HEIC never leaks its motion part into the
    models - the pair is excluded as a Live/HEIC unit with 0 frames analysed
    (review finding 1). Whole-unit: a listed still holds back its same-stem
    motion partner, also with 0 frames (finding 2). Behavioural: the mocks are
    hot, so any analysed file would score `sensitive`; the no-flag baseline
    proves the pair would be analysed without the list."""
    lib = os.path.join(work, "g5ulib")
    hot = {"det_core": 0.9, "second": 0.9}
    cold = {"det_core": 0.02, "second": 0.05}
    put(lib, "liveh.heic", HEIC_BYTES)                       # listed HEIC + plain .mov
    vid(os.path.join(lib, "liveh.mov"), dur=2)               # (no ContentIdentifier of its own)
    old(os.path.join(lib, "liveh.mov"))
    img(os.path.join(lib, "livej.jpg"))                      # listed still + same-stem motion
    vid(os.path.join(lib, "livej.mov"), dur=2)               # (no ContentIdentifier: not an S09 unit)
    img(os.path.join(lib, "keep.jpg"))
    m = write_json(os.path.join(work, "g5umock.json"), {"call_log": os.path.join(work, "g5ucalls.jsonl"),
                     "files": {"liveh.mov": hot, "livej.jpg": hot, "livej.mov": hot, "keep.jpg": cold}})
    r = scan([lib], os.path.join(work, "g5uout0"), m, ["--min-age", "0"])
    check("G5 baseline (no list): the motion pair is analysed and hot",
          r.returncode == 0 and tier_of(plan_of(os.path.join(work, "g5uout0")), "livej.mov") == "sensitive",
          r.stdout + r.stderr)
    excl = os.path.join(work, "g5uexcl.txt")
    open(excl, "w").write("%s\n%s\n/missing/ghost.jpg\n" % (
        os.path.join(lib, "liveh.heic"), os.path.join(lib, "livej.jpg")))
    if os.path.exists(os.path.join(work, "g5ucalls.jsonl")):
        os.unlink(os.path.join(work, "g5ucalls.jsonl"))
    out = os.path.join(work, "g5uout")
    r = scan([lib], out, m, ["--min-age", "0", "--exclude-list", excl])
    plan = plan_of(out)
    with open(os.path.join(work, "g5ucalls.jsonl"), encoding="utf-8") as fh:
        keys = {json.loads(l)["key"] for l in fh if l.strip()}
    ex = {os.path.basename(e["path"]) for e in plan["excluded"]}
    skipped = {os.path.basename(s["path"]): s["reason"] for s in plan["skipped"]}
    check("G5 listed HEIC: motion part excluded as an S09 unit, 0 frames analysed",
          r.returncode == 0 and {"liveh.heic", "liveh.mov"} <= ex
          and "liveh.mov" not in keys and "liveh.heic" not in keys,
          "excluded=%s calls=%s" % (sorted(ex), sorted(keys)))
    check("G5 listed still holds back its motion partner, 0 frames analysed",
          tier_of(plan, "livej.mov") is None and tier_of(plan, "livej.jpg") is None
          and "livej.mov" not in keys and "livej.jpg" not in keys
          and "repair-first" in skipped.get("livej.jpg", "")
          and "--exclude-list" in skipped.get("livej.jpg", "")
          and "repair-first" in skipped.get("livej.mov", ""),
          "skipped=%s calls=%s" % (sorted(skipped), sorted(keys)))
    check("G5 unlisted file is still scanned", tier_of(plan, "keep.jpg") == "safe")
    check("G5 plan reports the unmatched entry count",
          plan["settings"].get("exclude_list_unmatched") == 1)
    check("G5 summary warns about the unmatched entry",
          "matched nothing" in open(os.path.join(out, "summary.txt")).read())


def progress_tests(work):
    """S-PROG (#128): --progress on/off. stderr carries `walk:`, `exiftool:
    batch i/k` and per-unit `unidades: [i/N]` lines (counters only, never
    paths - P12); stdout and plan.json are byte-identical in both modes.
    Fails on the previous scan.py (no --progress flag: argparse exits 2)."""
    lib = os.path.join(work, "prog_lib")
    names = ["p%02d.jpg" % n for n in range(6)]
    for n in names:
        img(os.path.join(lib, n))
    mock = write_json(os.path.join(work, "prog_mock.json"), {"files": {
        n: {"det_core": 0.02, "second": 0.05} for n in names}})
    out_on, out_off = os.path.join(work, "prog_on"), os.path.join(work, "prog_off")
    r_on = scan([lib], out_on, mock, ["--min-age", "0", "--progress", "on"])
    r_off = scan([lib], out_off, mock, ["--min-age", "0", "--progress", "off"])
    check("progress: --progress on runs", r_on.returncode == 0, r_on.stderr[-300:])
    check("progress: --progress off runs", r_off.returncode == 0, r_off.stderr[-300:])
    if r_on.returncode != 0 or r_off.returncode != 0:
        return
    n_units = len(plan_of(out_on)["units"])
    check("progress: walk line on stderr", "walk: 6 files" in r_on.stderr, r_on.stderr[-300:])
    check("progress: exiftool batch line on stderr",
          "exiftool: batch 1/1" in r_on.stderr, r_on.stderr[-300:])
    check("progress: per-unit [i/N] lines with ETA on stderr",
          ("unidades: [%d/%d]" % (n_units, n_units)) in r_on.stderr
          and "ETA ~" in r_on.stderr, r_on.stderr[-500:])
    check("progress: off mode is silent (no progress lines)",
          "unidades:" not in r_off.stderr and "walk:" not in r_off.stderr
          and "exiftool:" not in r_off.stderr, r_off.stderr[-300:])
    def _norm_out(s, out):
        # Windows: stdout carries realpath(out) (long names) while the test
        # holds TEMP short names; normcase folds separators and case so the
        # <OUT> mask matches either form. Longest first, in a fixed order:
        # on macOS /var is a symlink to /private/var, so the unresolved out
        # is a substring of the resolved one. Masking the short form first
        # corrupts the long one ('/private<OUT>'), and set iteration order is
        # hash-dependent, which failed this check on macos-latest only.
        s = os.path.normcase(s)
        for v in sorted({out, os.path.realpath(out)}, key=len, reverse=True):
            s = s.replace(os.path.normcase(v), "<OUT>")
        return s
    check("progress: stdout identical in both modes",
          _norm_out(r_on.stdout, out_on) == _norm_out(r_off.stdout, out_off),
          repr(r_on.stdout[-200:]) + " vs " + repr(r_off.stdout[-200:]))
    check("progress: plan.json identical in both modes",
          open(os.path.join(out_on, "plan.json"), "rb").read()
          == open(os.path.join(out_off, "plan.json"), "rb").read())
    prog_lines = [l for l in r_on.stderr.splitlines()
                  if l.startswith(("walk:", "exiftool:", "unidades:", "heartbeat:", "done:"))]
    check("progress: P12 - no scanned paths leak into progress lines",
          prog_lines and all("prog_lib" not in l for l in prog_lines),
          str(prog_lines[-3:]))
    check("progress: default is on (no flag -> unidades lines)",
          "unidades:" in scan([lib], os.path.join(work, "prog_def"), mock,
                              ["--min-age", "0"]).stderr)
    # heartbeat unit: fires inside long phases, stderr-only, counters only
    import scan as scmod
    seen = []
    prog = scmod._Progress(True)
    prog._emit = seen.append
    prog.state = "[3/25]"
    prog.heartbeat_start("unidades", interval=0.01)
    deadline = time.time() + 10
    while time.time() < deadline and not any(l.startswith("heartbeat:") for l in seen):
        time.sleep(0.01)
    prog.heartbeat_stop()
    check("progress: heartbeat fires inside long phases (stderr, counters only)",
          any(l.startswith("heartbeat: unidades [3/25]") for l in seen), str(seen[-2:]))
    check("progress: _fmt_dur renders ETA durations", scmod._fmt_dur(45) == "45s"
          and scmod._fmt_dur(190) == "3m10s" and scmod._fmt_dur(3720) == "1h02m")


def jobs_tests(work):
    """S-PAR (#140): --jobs N parallelises the per-unit loop. stdout, plan.json,
    report.csv, review.csv, summary.txt, report.html and the thumbnails are
    byte-identical for N=1 and N=4; verdicts deterministic; progress stays coherent;
    --jobs 0 is refused. Fails on the previous scan.py (no --jobs flag:
    argparse exits 2)."""
    lib = os.path.join(work, "jobs_lib")
    names = ["j%02d.jpg" % n for n in range(8)]
    for n in names:
        img(os.path.join(lib, n))
    mock = write_json(os.path.join(work, "jobs_mock.json"), {"files": {
        "j00.jpg": {"det_core": 0.8, "second": 0.7},
        "j01.jpg": {"det_core": 0.8, "second": 0.1},
        "j02.jpg": {"det_core": 0.0, "second": 0.9},
        "j03.jpg": {"det_core": 0.95},
        "j04.jpg": {"det_core": 0.02, "second": 0.05},
        "j05.jpg": {"det_core": 0.7, "second": 0.6},
        "j06.jpg": {"det_core": 0.5, "second": 0.5},
        "j07.jpg": {"det_core": 0.1, "second": 0.1}}})
    outs, rcs = {}, {}
    for n in (1, 4):
        out = os.path.join(work, "jobs_out%d" % n)
        r = scan([lib], out, mock, ["--min-age", "0", "--progress", "off", "--jobs", str(n)])
        outs[n], rcs[n] = out, r
    check("jobs: --jobs 1 runs", rcs[1].returncode == 0, rcs[1].stderr[-300:])
    check("jobs: --jobs 4 runs", rcs[4].returncode == 0, rcs[4].stderr[-300:])
    if rcs[1].returncode != 0 or rcs[4].returncode != 0:
        return
    for fn in ("plan.json", "report.csv", "review.csv", "summary.txt", "report.html"):
        check("jobs: %s byte-identical (N=1 vs N=4)" % fn,
              open(os.path.join(outs[1], fn), "rb").read()
              == open(os.path.join(outs[4], fn), "rb").read())
    t1 = sorted(os.listdir(os.path.join(outs[1], "thumbs")))
    t4 = sorted(os.listdir(os.path.join(outs[4], "thumbs")))
    check("jobs: same thumbnails (N=1 vs N=4)", t1 == t4 and t1, str(t1) + " vs " + str(t4))
    check("jobs: thumbnail bytes identical (N=1 vs N=4)",
          all(open(os.path.join(outs[1], "thumbs", t), "rb").read()
              == open(os.path.join(outs[4], "thumbs", t), "rb").read() for t in t1))
    tiers1 = [(u["id"], u["tier"]) for u in plan_of(outs[1])["units"]]
    tiers4 = [(u["id"], u["tier"]) for u in plan_of(outs[4])["units"]]
    check("jobs: verdicts deterministic across N", tiers1 == tiers4 and len(tiers1) == 8, str(tiers1))

    def _norm(s, out):
        # Same longest-first order as progress _norm_out: on macOS the
        # unresolved out is a substring of the resolved one, and set order
        # is hash-dependent.
        s = os.path.normcase(s)
        for v in sorted({out, os.path.realpath(out)}, key=len, reverse=True):
            s = s.replace(os.path.normcase(v), "<OUT>")
        return s
    check("jobs: stdout identical (N=1 vs N=4)",
          _norm(rcs[1].stdout, outs[1]) == _norm(rcs[4].stdout, outs[4]),
          repr(rcs[1].stdout[-200:]) + " vs " + repr(rcs[4].stdout[-200:]))
    outp = os.path.join(work, "jobs_outp")
    r = scan([lib], outp, mock, ["--min-age", "0", "--progress", "on", "--jobs", "4"])
    n_units = len(plan_of(outp)["units"])
    check("jobs: progress stays coherent with --jobs 4 ([N/N] + ETA)",
          r.returncode == 0 and ("unidades: [%d/%d]" % (n_units, n_units)) in r.stderr
          and "ETA ~" in r.stderr, r.stderr[-500:])
    check("jobs: --jobs 0 is refused",
          scan([lib], os.path.join(work, "jobs_out0"), mock, ["--jobs", "0"]).returncode != 0)


def _ort_visible_anywhere():
    """True when a scan interpreter can import onnxruntime: system python3,
    else the skill venv under the AMBIENT cache (the suite sandboxes XDG, so
    the sandbox path is never consulted here; mirrors check_prereqs.sh's
    onnx_cache_dir + venv_bindir). Only then can the doctor name GPU EPs;
    elsewhere the EP note is untestable and skipped, never failed."""
    try:
        if subprocess.run(["python3", "-c", "import onnxruntime"],
                           capture_output=True, timeout=120).returncode == 0:
            return True
    except OSError:
        pass
    if _REAL_XDG_CACHE_HOME:
        base = _REAL_XDG_CACHE_HOME
    elif sys.platform == "darwin":
        base = os.path.join(os.path.expanduser("~"), "Library", "Caches")
    else:
        base = os.path.join(os.path.expanduser("~"), ".cache")
    cands = [os.path.join(base, "media-sensitive", "venv", "bin", "python"),
             os.path.join(base, "media-sensitive", "venv", "Scripts", "python.exe")]
    for py in cands:
        try:
            if subprocess.run([py, "-c", "import onnxruntime"],
                               capture_output=True, timeout=120).returncode == 0:
                return True
        except OSError:
            continue
    return False


def gpu_provider_tests(work):
    """S-GPU (#182): --gpu-provider opts into an onnxruntime ExecutionProvider
    (cpu default, auto/cuda/dml/directml/coreml; missing GPU backend warns and
    falls back to CPU; no new dependency). Mock verdicts never change with the
    flag; the provider is recorded in plan.json/units.jsonl so a change
    reprocesses every unit. Fails on the previous scan.py (argparse exits 2:
    unrecognized --gpu-provider)."""
    lib = os.path.join(work, "gpu_lib")
    img(os.path.join(lib, "g_agree.jpg"))
    img(os.path.join(lib, "g_det.jpg"))
    img(os.path.join(lib, "g_clean.jpg"))
    mock = write_json(os.path.join(work, "gpu_mock.json"), {"files": {
        "g_agree.jpg": {"det_core": 0.8, "second": 0.7},
        "g_det.jpg": {"det_core": 0.8, "second": 0.1},
        "g_clean.jpg": {"det_core": 0.02, "second": 0.05}}})
    base = ["--min-age", "0", "--progress", "off"]
    ref_out = os.path.join(work, "gpu_ref")
    r = scan([lib], ref_out, mock, base)
    check("gpu: default run (CPU) ok", r.returncode == 0, r.stderr[-300:])
    if r.returncode != 0:
        return
    ref_plan = plan_of(ref_out)
    ref_tiers = sorted((u["id"], u["tier"]) for u in ref_plan["units"])
    check("gpu: default records the CPU provider in plan.json",
          ref_plan["settings"]["classifier"].get("gpu_provider") == "cpu"
          and ref_plan["settings"]["classifier"].get("gpu_used") == "cpu"
          and ref_plan["settings"]["classifier"].get("execution_providers") == ["CPUExecutionProvider"],
          str(ref_plan["settings"].get("classifier")))
    outs = {}
    for flag in ("cpu", "auto", "cuda", "dml", "directml", "coreml"):
        out = os.path.join(work, "gpu_" + flag)
        r = scan([lib], out, mock, base + ["--gpu-provider", flag])
        outs[flag] = (out, r)
        check("gpu: --gpu-provider %s runs on a CPU-only box (mock)" % flag,
              r.returncode == 0, "rc=%s err=%s" % (r.returncode, r.stderr[-300:]))
    if any(rr.returncode != 0 for _, rr in outs.values()):
        return
    for flag, (out, _rr) in outs.items():
        tiers = sorted((u["id"], u["tier"]) for u in plan_of(out)["units"])
        check("gpu: --gpu-provider %s never changes mock verdicts" % flag, tiers == ref_tiers)
    check("gpu: dml and directml are the same backend (alias, byte-identical plan.json)",
          open(os.path.join(outs["dml"][0], "plan.json"), "rb").read()
          == open(os.path.join(outs["directml"][0], "plan.json"), "rb").read())
    check("gpu: the requested provider is recorded in plan.json",
          plan_of(outs["cuda"][0])["settings"]["classifier"].get("gpu_provider") == "cuda"
          and plan_of(outs["auto"][0])["settings"]["classifier"].get("gpu_provider") == "auto")
    r = scan([lib], os.path.join(work, "gpu_bogus"), mock, base + ["--gpu-provider", "tpu"])
    check("gpu: an unknown provider is refused (exit 2, names the flag)",
          r.returncode == 2 and "gpu-provider" in (r.stderr + r.stdout),
          "rc=%s err=%s" % (r.returncode, (r.stderr + r.stdout)[-300:]))
    try:
        cl.load_backend(mock, second_opinion=True, gpu_provider="tpu")
        bad_ok = False
    except ValueError:
        bad_ok = True
    check("gpu: load_backend refuses an unknown provider (ValueError)", bad_ok)
    # pure resolution: no onnxruntime needed (available = ort.get_available_providers())
    res = cl.resolve_execution_providers
    check("gpu: cpu resolves to CPU only",
          res("cpu", ["CUDAExecutionProvider", "CPUExecutionProvider"])[0] == ["CPUExecutionProvider"])
    check("gpu: cuda resolves to CUDA first + CPU fallback",
          res("cuda", ["CUDAExecutionProvider", "CPUExecutionProvider"])[:2]
          == (["CUDAExecutionProvider", "CPUExecutionProvider"], "cuda"))
    prov, used, warn = res("cuda", ["CPUExecutionProvider"])
    check("gpu: missing CUDA falls back to CPU with a warning",
          prov == ["CPUExecutionProvider"] and used == "cpu" and warn and "cuda" in warn, str((prov, used)))
    check("gpu: auto picks the first available GPU backend (CUDA > DML > CoreML)",
          res("auto", ["CoreMLExecutionProvider", "DmlExecutionProvider", "CPUExecutionProvider"])[1] == "dml"
          and res("auto", ["CoreMLExecutionProvider", "CPUExecutionProvider"])[1] == "coreml"
          and res("auto", ["CPUExecutionProvider"])[1] == "cpu")
    # provider change invalidates the resume journal (recorded in classifier info)
    gout = os.path.join(work, "gpu_resume")
    scan([lib], gout, mock, base)
    r = scan([lib], gout, mock, base + ["--gpu-provider", "cuda"])
    check("gpu: changing the provider reprocesses every unit (journal settings)",
          r.returncode == 0 and "reprocessing every unit" in r.stderr, r.stderr[-300:])
    # ---- prereq automation (per-OS/vendor GPU installs; consent-gated) ----
    req = os.path.join(SCRIPTS, "requirements.tsv")
    rows = {}
    with open(req, encoding="utf-8") as fh:
        for line in fh:
            cols = line.rstrip("\n").split("\t")
            if cols and not cols[0].startswith("#"):
                rows[cols[0]] = cols
    check("gpu prereqs: requirements.tsv has the gpu-cuda/directml/coreml rows",
          all(k in rows for k in ("gpu-cuda", "gpu-directml", "gpu-coreml")), str(sorted(rows)))
    check("gpu prereqs: gpu rows are optional and their checks probe via python3",
          all(rows[k][1] == "optional" and rows[k][2].startswith("command -v python3")
              and ("probe_gpu_cuda" in rows[k][2] or "probe_gpu_directml" in rows[k][2]
                   or "probe_gpu_coreml" in rows[k][2])
              for k in ("gpu-cuda", "gpu-directml", "gpu-coreml")))
    doc = os.path.join(SCRIPTS, "check_prereqs.sh")
    doc_src = open(doc, encoding="utf-8").read()
    check("gpu prereqs: doctor defines + exports the gpu probes",
          all(fn in doc_src for fn in ("probe_gpu_cuda()", "probe_gpu_directml()",
                                       "probe_gpu_coreml()", "ort_python()", "gpu_note()"))
          and "probe_gpu_ep probe_gpu_cuda probe_gpu_directml probe_gpu_coreml" in doc_src)
    _bash = [None]

    def _find_bash():
        # Windows native python resolves `bash` to WSL's stub
        # (C:\Windows\System32\bash.exe: "no installed distributions",
        # UTF-16 on stdout) instead of Git Bash. Prefer Git's bash and
        # accept only a binary that reports itself as GNU bash.
        if _bash[0] is not None:
            return _bash[0]
        cands = []
        if os.name == "nt":
            pf = os.environ.get("ProgramFiles", r"C:\Program Files")
            cands += [os.path.join(pf, "Git", "bin", "bash.exe"),
                      os.path.join(pf, "Git", "usr", "bin", "bash.exe")]
        cands += [shutil.which("bash"), shutil.which("sh")]
        for c in cands:
            if not c:
                continue
            try:
                r = subprocess.run([c, "--version"], capture_output=True, timeout=60)
                if b"GNU bash" in (r.stdout or b""):
                    _bash[0] = c
                    return c
            except OSError:
                continue
        _bash[0] = False
        return _bash[0]

    def _bash_json(argv, env=None):
        # The doctor runs under CI with a path relative to the repo root
        # (absolute Windows paths come back empty from some bash builds):
        # run it the same way, from ROOT. A missing bash binary is reported,
        # never raised (native Windows without Git uses win-setup.ps1 instead
        # of the doctor).
        bash = _find_bash()
        if not bash:
            return (127, "", "bash unavailable: no GNU bash on PATH")
        if os.path.isabs(argv[1]):
            argv = [bash, os.path.relpath(argv[1], ROOT)] + list(argv[2:])
        else:
            argv = [bash] + list(argv[1:])
        if os.name == "nt":
            argv = [(a.replace("\\", "/")) for a in argv]
        try:
            r = subprocess.run(argv, capture_output=True, text=True, timeout=300, env=env, cwd=ROOT)
            return (r.returncode, r.stdout, r.stderr)
        except OSError as exc:
            return (127, "", "bash unavailable: %s" % exc)

    def _ambient_env():
        # main() points XDG_CACHE_HOME at the sandbox (P7), so the doctor
        # looks for the skill venv in the wrong place. The ambient cache is
        # what the user (and CI run.sh) sees.
        env = dict(os.environ)
        if _REAL_XDG_CACHE_HOME is None:
            env.pop("XDG_CACHE_HOME", None)
        else:
            env["XDG_CACHE_HOME"] = _REAL_XDG_CACHE_HOME
        return env

    def _doc_ok(rc, out):
        # required_ok only holds where the doctor is usable (python3 on PATH;
        # native Windows without it uses win-setup.ps1 instead).
        usable = shutil.which("python3") is not None
        try:
            data = json.loads(out)
            tools = {t["name"]: t for t in data["tools"]}
            ok = all(tools[k]["level"] == "optional" for k in ("gpu-cuda", "gpu-directml", "gpu-coreml")) \
                and ((rc == 0 and data["required_ok"] is True) if usable else True)
            return (ok and "gpu providers visible to the scan interpreter" in "\n".join(data["notes"]),
                    tools, "\n".join(data["notes"]))
        except (ValueError, KeyError) as exc:
            return (False, {}, "doctor --json unparsable: %s; rc=%s; out=%.300r" % (exc, rc, out))

    rc, out, err = _bash_json(["bash", doc, "--json"])
    if rc == 127 and not out and "bash unavailable" in err:
        doc_ok, tools, notes_txt = True, {}, "doctor --json skipped (no bash on this box); probes covered statically above"
    else:
        doc_ok, tools, notes_txt = _doc_ok(rc, out)
        if not doc_ok and "gpu providers visible to the scan interpreter" not in notes_txt:
            rc, out, err = _bash_json(["bash", doc, "--json"], _ambient_env())
            doc_ok, tools, notes_txt = _doc_ok(rc, out)
        if not doc_ok and "gpu providers visible to the scan interpreter" not in notes_txt \
                and not _ort_visible_anywhere():
            # No scan interpreter has onnxruntime here (CI containers without
            # the venv, CPU-only boxes): the doctor cannot name EPs, so only
            # the rows are asserted. Wherever onnxruntime exists the note is
            # required.
            doc_ok = ("gpu-cuda" in tools and "gpu-directml" in tools and "gpu-coreml" in tools)
            notes_txt += " [EP note skipped: no onnxruntime in any scan interpreter]"
    check("gpu prereqs: doctor --json lists the gpu rows (optional, required_ok kept) + EP note",
          doc_ok, ("rc=%s " % rc + notes_txt + " | stderr: " + err)[-500:])
    ps1 = open(os.path.join(SCRIPTS, "win-setup.ps1"), encoding="utf-8-sig").read()
    check("gpu prereqs: win-setup.ps1 installs the GPU wheel only with -Gpu (consent)",
          '-Gpu DirectML' in ps1 and "Dml-Pin" in ps1 and "onnxruntime-directml" in ps1
          and "onnxruntime-gpu" in ps1 and "ValidateSet(\"None\", \"DirectML\", \"CUDA\")" in ps1
          and ps1.count("-Gpu") >= 3)
    r = sh([sys.executable, "-I", os.path.join(SCRIPTS, "fetch_models.py"),
            "--manifest", os.path.join(SCRIPTS, "models.json"), "--list"])
    check("gpu prereqs: fetch_models.py --list reports the visible GPU providers (no network)",
          r.returncode == 0 and "gpu providers visible here" in r.stdout
          and "gpu installs (opt-in, never required)" in r.stdout, (r.stdout + r.stderr)[-400:])
    skill = open(os.path.join(ROOT, "skills", "media-sensitive", "SKILL.md"), encoding="utf-8").read()
    gpu_ref = open(os.path.join(ROOT, "skills", "media-sensitive", "references", "gpu.md"), encoding="utf-8").read()
    readme = open(os.path.join(ROOT, "README.md"), encoding="utf-8").read()
    check("gpu prereqs: SKILL.md points at references/gpu.md for the per-OS installs and consent",
          "--gpu-provider" in skill and "references/gpu.md" in skill
          and "win-setup.ps1 -Gpu DirectML" in gpu_ref
          and "onnxruntime-gpu" in gpu_ref and "--gpu-provider" in readme
          and "win-setup.ps1 -Gpu" in readme)
    # RealBackend wires the resolved providers into both sessions, with a stub
    # onnxruntime (no GPU, no models, no numpy matmuls: session init only).
    real_ort, real_manifest, real_cached, real_path = sys.modules.get("onnxruntime"), fm.load_manifest, fm.cached_ok, fm.model_path
    seen = []

    class _FakeSess:
        _force_cpu = False
        _n = [0]  # session creation counter: reset before every check using it

        def __init__(self, path, opts, providers=None):
            seen.append(list(providers or []))
            # P8-CORRECT (#238): sessions report their EFFECTIVE providers; a
            # FakeSess carrying the requested-but-unusable backend simulates the
            # silent onnxruntime CPU fallback (get_available_providers still
            # lists it, get_providers does not). Real get_providers() returns
            # plain EP names, never (name, options) tuples, so normalize to
            # names here (S-GPUMEM #223 passes CUDA with arena options).
            names = [(p[0] if isinstance(p, tuple) else p) for p in (providers or [])]
            if _FakeSess._force_cpu:
                self._effective = ["CPUExecutionProvider"]
            else:
                self._effective = (["CPUExecutionProvider"] if "CUDAExecutionProvider" in names
                                   and "CUDAExecutionProvider" not in _FakeOrt.available
                                   else names)

        def get_providers(self):
            return list(self._effective)

        def get_inputs(self):
            class _In:
                name = "x"
            return [_In()]

        def run(self, *a):
            raise AssertionError("stub session never runs")

    class _FakeOpts:
        log_severity_level = 3

    class _FakeOrt:
        SessionOptions = _FakeOpts
        InferenceSession = _FakeSess
        available = ["CPUExecutionProvider"]

        @staticmethod
        def get_available_providers():
            return list(_FakeOrt.available)

    fake_entries = [
        {"name": "det", "role": "detector", "default": True, "sha256": "0" * 64},
        {"name": "sec", "role": "second-opinion", "default": True, "sha256": "1" * 64,
         "preprocess": {"size": 8, "mean": [0.5, 0.5, 0.5], "std": [0.5, 0.5, 0.5], "nsfw_index": 1}},
        {"name": "sec32", "role": "second-opinion-fp32", "default": False, "sha256": "2" * 64,
         "preprocess": {"size": 8, "mean": [0.5, 0.5, 0.5], "std": [0.5, 0.5, 0.5], "nsfw_index": 1}}]
    sys.modules["onnxruntime"] = _FakeOrt
    fm.load_manifest = lambda manifest=None: fake_entries
    fm.cached_ok = lambda models_dir, e: (True, "")
    fm.model_path = lambda models_dir, e: os.path.join(work, "fake.onnx")
    try:
        import numpy  # noqa: F401 - the backend needs the real numpy, like production
        have_np = True
    except ImportError:
        have_np = False
    # sessions disagree (P8-CORRECT #238: the split refusal is behavioural).
    # NB: the split check counts SESSIONS, not get_providers calls: it records
    # the creation order in __init__ and reports by role below.
    class _SplitSess(_FakeSess):
        def __init__(self, path, opts, providers=None):
            super().__init__(path, opts, providers)
            self._role = _FakeSess._n[0]
            _FakeSess._n[0] += 1

        def get_providers(self):
            # first session (detector) keeps CUDA, second (second-opinion) falls back
            return ["CUDAExecutionProvider", "CPUExecutionProvider"] if self._role % 2 == 0 \
                else ["CPUExecutionProvider"]

    _FakeSess._n[0] = 0  # creation counter survives across suite runs in one process
    _FakeSess._force_cpu = False
    _FakeOrt.available = ["CUDAExecutionProvider", "CPUExecutionProvider"]
    _FakeOrt.InferenceSession = _SplitSess  # type: ignore[assignment]
    try:
        cl.RealBackend(work, gpu_provider="cuda")
        split_ok = False
    except cl.BackendUnavailable:
        split_ok = True
    finally:
        _FakeOrt.InferenceSession = _FakeSess
    check("gpu: detector/second-opinion sessions disagreeing on providers refuse "
          "(never a split verdict) (#238)",
          (not have_np) or split_ok)
    try:
        if not have_np:
            check("gpu: stubbed RealBackend wiring needs numpy (skipped here, covered where installed)", True)
        else:
            _FakeOrt.available = ["CUDAExecutionProvider", "CPUExecutionProvider"]
            seen.clear()
            _FakeSess._force_cpu = False  # a previous check may have left it set
            # session-level silent CUDA fallback: the build lists CUDA but the
            # session drops it (kernel missing). plan.json must say CPU (P8).
            _FakeSess._force_cpu = True
            seen.clear()
            b = cl.RealBackend(work, gpu_provider="cuda")
            _FakeSess._force_cpu = False
            _FakeSess._n[0] = 0  # determinism: no leftover parity from the split check
            check("gpu: session-level CUDA fallback records CPU with a warning (#238 P8)",
                  b.gpu_used == "cpu" and b.info.get("gpu_used") == "cpu"
                  and b.info.get("execution_providers") == ["CPUExecutionProvider"]
                  and b.gpu_warning and "session level" in b.gpu_warning, str(b.info))
            seen.clear()  # the fallback backend above built 2 sessions; wiring check needs exactly 2
            b = cl.RealBackend(work, gpu_provider="cuda")
            check("gpu: RealBackend passes [CUDA+options, CPU] to both sessions (+ CPU fallbacks)",
                  len(seen) == 4
                  and all(len(s) == 2 and s[0][0] == "CUDAExecutionProvider"
                          and s[0][1].get("arena_extend_strategy") == "kSameAsRequested"
                          and s[1] == "CPUExecutionProvider" for s in seen[:2])
                  and seen[2:] == [["CPUExecutionProvider"]] * 2, str(seen))
            check("gpu: RealBackend records request/use/providers + knobs, no warning when present",
                  b.info.get("gpu_provider") == "cuda" and b.info.get("gpu_used") == "cuda"
                  and b.info.get("execution_providers")[0] == "CUDAExecutionProvider"
                  and b.info.get("gpu_concurrency") == 1
                  and b.info.get("gpu_mem_limit") is None
                  and b.info.get("arena_extend_strategy") == "kSameAsRequested"
                  and not b.gpu_warning, str(b.info))
            _FakeOrt.available = ["CPUExecutionProvider"]
            seen.clear()
            b = cl.RealBackend(work, gpu_provider="cuda")
            check("gpu: RealBackend falls back to CPU sessions with a warning when CUDA is missing",
                  seen == [["CPUExecutionProvider"]] * 2 and b.gpu_used == "cpu"
                  and b.gpu_warning and "cuda" in b.gpu_warning, str((seen, b.info)))
    finally:
        if real_ort is None:
            sys.modules.pop("onnxruntime", None)
        else:
            sys.modules["onnxruntime"] = real_ort
        fm.load_manifest, fm.cached_ok, fm.model_path = real_manifest, real_cached, real_path


def gpumem_tests(work):
    """S-GPUMEM (#223): CUDA OOM with --jobs high + an inference error killing
    the run. Fix: a GPU inference concurrency gate (default 1, opt-in),
    CUDA provider options (arena kSameAsRequested + configurable
    gpu_mem_limit), per-unit inference-error tolerance (warn; never kills the
    run), and resume by effective behaviour (new settings keys with
    default-equivalent values reuse the journal). Fails on the previous
    scripts: boom.jpg scores sensitive instead of failing only its unit, a
    pre-#223 journal reprocesses everything, --gpu-concurrency is refused
    (argparse exits 2), and cl.parse_gpu_mem_limit/InferenceGate do not
    exist."""
    lib = os.path.join(work, "gpumem_lib")
    img(os.path.join(lib, "ok.jpg"))
    img(os.path.join(lib, "boom.jpg"))
    img(os.path.join(lib, "clean.jpg"))
    mock = write_json(os.path.join(work, "gpumem_mock.json"), {"files": {
        "ok.jpg": {"det_core": 0.8, "second": 0.7},
        "boom.jpg": {"det_core": 0.9, "second": 0.9,
                     "error": "CUDA failure 700: an illegal memory access was encountered"},
        "clean.jpg": {"det_core": 0.02, "second": 0.05}}})
    base = ["--min-age", "0", "--progress", "off"]
    ref_out = os.path.join(work, "gpumem_ref")
    r = scan([lib], ref_out, mock, base)
    check("gpumem: an inference error fails only its unit (run exits 0)",
          r.returncode == 0, "rc=%s err=%s" % (r.returncode, r.stderr[-300:]))
    if r.returncode != 0:
        return
    plan = plan_of(ref_out)
    by = {os.path.basename(u["files"][0]["path"]): u for u in plan["units"]}
    check("gpumem: the failed unit lands in review with an inference note",
          by["boom.jpg"]["tier"] == "review"
          and any("inference failed" in n for n in by["boom.jpg"]["notes"]),
          str(by["boom.jpg"]["notes"]))
    check("gpumem: sibling units are unaffected by the failed one",
          by["ok.jpg"]["tier"] == "sensitive" and by["clean.jpg"]["tier"] == "safe")
    check("gpumem: the failure warns on stderr (basename only, no library path)",
          "boom.jpg" in r.stderr and "gpumem_lib" not in r.stderr, r.stderr[-300:])
    j4 = os.path.join(work, "gpumem_j4")
    r4 = scan([lib], j4, mock, base + ["--jobs", "4"])
    check("gpumem: error under --jobs 4 still exits 0 with identical verdicts",
          r4.returncode == 0
          and sorted((u["id"], u["tier"]) for u in plan_of(j4)["units"])
          == sorted((u["id"], u["tier"]) for u in plan["units"]),
          "rc=%s err=%s" % (r4.returncode, r4.stderr[-300:]))
    # ---- GPU memory knobs: conservative default, opt-in -------------------
    gout = os.path.join(work, "gpumem_flags")
    r = scan([lib], gout, mock, base + ["--gpu-concurrency", "4", "--gpu-mem-limit", "1GB"])
    check("gpumem: --gpu-concurrency/--gpu-mem-limit run on a CPU-only mock box",
          r.returncode == 0, "rc=%s err=%s" % (r.returncode, r.stderr[-300:]))
    if r.returncode != 0:
        return
    clf = plan_of(gout)["settings"]["classifier"]
    check("gpumem: GPU knobs are recorded in plan.json",
          clf.get("gpu_concurrency") == 4 and clf.get("gpu_mem_limit") == 1024 ** 3
          and clf.get("arena_extend_strategy") == "kSameAsRequested", str(clf))
    check("gpumem: the knobs never change mock verdicts",
          sorted((u["id"], u["tier"]) for u in plan_of(gout)["units"])
          == sorted((u["id"], u["tier"]) for u in plan["units"]))
    check("gpumem: --gpu-concurrency 0 is refused",
          scan([lib], os.path.join(work, "gpumem_c0"), mock,
               base + ["--gpu-concurrency", "0"]).returncode == 2)
    bad = scan([lib], os.path.join(work, "gpumem_badmem"), mock,
               base + ["--gpu-mem-limit", "bogus"])
    check("gpumem: a bad --gpu-mem-limit is refused (names the flag)",
          bad.returncode != 0 and "gpu-mem-limit" in (bad.stderr + bad.stdout),
          "rc=%s err=%s" % (bad.returncode, (bad.stderr + bad.stdout)[-200:]))
    # ---- resume by effective behaviour: a pre-#223 journal reuses --------
    jout = os.path.join(work, "gpumem_journal")
    r = scan([lib], jout, mock, base)
    check("gpumem: journal run ok", r.returncode == 0, r.stderr[-300:])
    if r.returncode != 0:
        return
    jpath = os.path.join(jout, "units.jsonl")
    lines = open(jpath, encoding="utf-8").read().splitlines()
    head = json.loads(lines[0])
    st = head["settings"]
    for k in ("hwaccel", "hwaccel_used", "dense_rate"):  # added after resume shipped
        st.pop(k, None)
    cinfo = st.get("classifier", {})
    for k in ("gpu_provider", "gpu_used", "execution_providers",
              "gpu_concurrency", "gpu_mem_limit", "arena_extend_strategy"):
        cinfo.pop(k, None)
    lines[0] = json.dumps(head, sort_keys=True)
    with open(jpath, "w", encoding="utf-8") as fh:
        fh.write("\n".join(lines) + "\n")
    before = open(os.path.join(jout, "plan.json"), "rb").read()
    r = scan([lib], jout, mock, base)
    check("gpumem: pre-#223 journal (no hwaccel/gpu keys) resumes, not reprocesses",
          r.returncode == 0 and "reusing 3/3 units" in r.stderr, r.stderr[-300:])
    check("gpumem: resumed run == fresh run (byte-identical plan.json)",
          open(os.path.join(jout, "plan.json"), "rb").read() == before)
    # ---- pure knobs: parsing + provider options (no onnxruntime) ---------
    parse = cl.parse_gpu_mem_limit
    check("gpumem: mem limit parses GB/MB/KB/bytes, empty -> None",
          parse(None) is None and parse("") is None
          and parse("8GB") == 8 * 1024 ** 3 and parse("512MB") == 512 * 1024 ** 2
          and parse("1024KB") == 1024 * 1024 and parse("123") == 123
          and parse(" 2 gb ") == 2 * 1024 ** 3 and parse(7) == 7)
    bad_n = 0
    for v in ("abc", "8XB", "0", "-1", "1.5XB", 0, -5):
        try:
            parse(v)
        except ValueError:
            bad_n += 1
    check("gpumem: bad mem limits refused (ValueError)", bad_n == 7, "bad=%d" % bad_n)
    opts = cl.cuda_provider_options()
    check("gpumem: CUDA arena defaults to kSameAsRequested, no mem cap",
          opts.get("arena_extend_strategy") == "kSameAsRequested"
          and "gpu_mem_limit" not in opts, str(opts))
    opts = cl.cuda_provider_options(gpu_mem_limit=parse("1GB"))
    check("gpumem: CUDA provider options carry the mem cap as a string",
          opts.get("gpu_mem_limit") == str(1024 ** 3)
          and opts.get("arena_extend_strategy") == "kSameAsRequested", str(opts))
    prov = cl.build_session_providers("cpu")
    check("gpumem: CPU builds a plain CPU session list",
          prov == ["CPUExecutionProvider"], str(prov))
    prov = cl.build_session_providers("cuda", gpu_mem_limit=parse("1GB"))
    check("gpumem: CUDA builds (EP, options) + CPU fallback",
          len(prov) == 2 and prov[0][0] == "CUDAExecutionProvider"
          and prov[0][1].get("gpu_mem_limit") == str(1024 ** 3)
          and prov[1] == "CPUExecutionProvider", str(prov))
    # ---- the gate caps simultaneous GPU runs (threads, no GPU needed) ----
    try:
        cl.InferenceGate(0)
        gate_bad = False
    except ValueError:
        gate_bad = True
    check("gpumem: gate refuses concurrency < 1", gate_bad)
    gate = cl.InferenceGate(2)
    state = {"cur": 0, "max": 0, "done": 0}
    glock = threading.Lock()

    def _grab():
        with gate:
            with glock:
                state["cur"] += 1
                state["max"] = max(state["max"], state["cur"])
            time.sleep(0.05)
            with glock:
                state["cur"] -= 1
                state["done"] += 1
    ts = [threading.Thread(target=_grab) for _ in range(8)]
    for t in ts:
        t.start()
    for t in ts:
        t.join(60)
    check("gpumem: gate serialises GPU inference to the limit (max<=2, all done)",
          state["max"] <= 2 and state["done"] == 8, str(state))
    # ---- stubbed RealBackend: GPU failure retries on CPU and latches ----
    real_ort, real_manifest, real_cached, real_path = sys.modules.get("onnxruntime"), \
        fm.load_manifest, fm.cached_ok, fm.model_path
    track = {"cur": 0, "max": 0}
    tlock = threading.Lock()
    fails = {"gpu": True}

    class _FakeInput:
        name = "in"

    class _FakeSess:
        def __init__(self, path, opts, providers=None):
            provs = list(providers or [])
            self.is_gpu = any((p[0] if isinstance(p, tuple) else p) != "CPUExecutionProvider"
                              for p in provs)

        def get_inputs(self):
            return [_FakeInput()]

        def get_providers(self):
            # session-level read-back (#238): report the requested providers
            return ["CUDAExecutionProvider", "CPUExecutionProvider"] if self.is_gpu \
                else ["CPUExecutionProvider"]

        def run(self, names, feed):
            import numpy as np
            arr = list(feed.values())[0]
            if self.is_gpu and fails["gpu"]:
                raise RuntimeError("CUDA failure 700: an illegal memory access was encountered")
            if self.is_gpu:
                with tlock:
                    track["cur"] += 1
                    track["max"] = max(track["max"], track["cur"])
                time.sleep(0.02)
                with tlock:
                    track["cur"] -= 1
            if arr.ndim == 4 and arr.shape[2] == 320:
                return [np.zeros((1, 4 + len(cl.NUDENET_LABELS), 1), dtype=np.float32)]
            return [np.zeros(2, dtype=np.float32)]

    class _FakeOpts:
        log_severity_level = 3

    class _FakeOrt:
        SessionOptions = _FakeOpts
        InferenceSession = _FakeSess
        available = ["CUDAExecutionProvider", "CPUExecutionProvider"]

        @staticmethod
        def get_available_providers():
            return list(_FakeOrt.available)

    fake_entries = [
        {"name": "det", "role": "detector", "default": True, "sha256": "0" * 64},
        {"name": "sec", "role": "second-opinion", "default": True, "sha256": "1" * 64,
         "preprocess": {"size": 8, "mean": [0.5, 0.5, 0.5], "std": [0.5, 0.5, 0.5], "nsfw_index": 1}},
        {"name": "sec32", "role": "second-opinion-fp32", "default": False, "sha256": "2" * 64,
         "preprocess": {"size": 8, "mean": [0.5, 0.5, 0.5], "std": [0.5, 0.5, 0.5], "nsfw_index": 1}}]
    sys.modules["onnxruntime"] = _FakeOrt
    fm.load_manifest = lambda manifest=None: fake_entries
    fm.cached_ok = lambda models_dir, e: (True, "")
    fm.model_path = lambda models_dir, e: os.path.join(work, "fake.onnx")
    try:
        import numpy  # noqa: F401 - the backend needs the real numpy, like production
        have_np = True
    except ImportError:
        have_np = False
    try:
        if not have_np:
            check("gpumem: stubbed GPU retry needs numpy (skipped here, covered where installed)", True)
        else:
            b = cl.RealBackend(work, gpu_provider="cuda", gpu_concurrency=1)
            check("gpumem: stubbed GPU backend records the knobs, no warning on CPU-missing path",
                  b.gpu_used == "cuda" and not b.gpu_warning
                  and b.info.get("gpu_concurrency") == 1
                  and b.info.get("gpu_mem_limit") is None
                  and b.info.get("arena_extend_strategy") == "kSameAsRequested", str(b.info))
            import io
            import contextlib
            png = os.path.join(work, "gpumem_probe.png")
            sh([FF[0], "-nostdin", "-hide_banner", "-v", "error", "-f", "lavfi",
                "-i", "testsrc2=size=160x120", "-frames:v", "1", png])
            buf = io.StringIO()
            with contextlib.redirect_stderr(buf):
                res = b.classify("ok.jpg", 0, png)
                res2 = b.classify("ok.jpg", 0, png)
            check("gpumem: GPU failure retries on CPU (warn once, latch, valid scores)",
                  b._cpu_latched is True
                  and buf.getvalue().count("GPU inference failed") == 1
                  and res["det_core"] == 0.0 and res["second"] == 0.5
                  and res2["second"] == 0.5, buf.getvalue()[-300:])
            fails["gpu"] = False
            track.update(cur=0, max=0)
            b2 = cl.RealBackend(work, gpu_provider="cuda", gpu_concurrency=1)
            bts = [threading.Thread(target=b2.classify, args=("ok.jpg", 0, png)) for _ in range(6)]
            for t in bts:
                t.start()
            for t in bts:
                t.join(60)
            check("gpumem: stubbed GPU runs never overlap with concurrency 1 (max==1)",
                  track["max"] == 1, str(track))
    finally:
        if real_ort is None:
            sys.modules.pop("onnxruntime", None)
        else:
            sys.modules["onnxruntime"] = real_ort
        fm.load_manifest, fm.cached_ok, fm.model_path = real_manifest, real_cached, real_path




def cuda_runtime_tests(work):
    """S-GPU runtime (issue #200): win-setup.ps1 -Gpu CUDA provisions the
    CUDA runtime on its own, with consent (the -Gpu flag; -VerifyOnly only
    reports), in order: (1) pip CUDA runtime matching onnxruntime-gpu
    1.32/CUDA 13 + nvidia DLL dirs onto the user PATH, (2) winget
    Nvidia.CUDA (missing winget reported with the fix), (3) manual CUDA 13 +
    cuDNN 9 + MSVC links; the EP check at the end still fails clearly.
    Owner-PC finding: the wheel installed is NOT the gate - the CUDA EP only
    appears when cublasLt64_13.dll / cudnn64_9.dll actually LOAD (Error 126
    until the nvidia bin dirs are on PATH), so the setup diagnoses
    disk-vs-PATH instead of trusting the wheel. The DLLs are located by FILE
    NAME (recursive glob under site-packages\nvidia): the per-wheel sublayout
    moves (cuBLAS ships at nvidia\cu13\bin\x86_64 on the 1.32/CUDA-13
    wheels), so fixed subpaths missed it and the EP stayed invisible.
    Fails on the previous win-setup.ps1, which stopped at a manual-install
    message after the wheel (verified fail-before: every static check below
    fails on origin/main's win-setup.ps1, which has no pip/winget/manual
    steps; the glob checks also fail on the fixed-subpath version, which
    misses cublasLt64_13.dll under the cu13 layout)."""
    ps1 = open(os.path.join(SCRIPTS, "win-setup.ps1"), encoding="utf-8-sig").read()

    def _fn_body(src, name):
        m = re.search(r"function %s.*?\n\}" % re.escape(name), src, re.S)
        return m.group(0) if m else ""

    # ---- step order lives in one function: pip before winget before manual --
    body = _fn_body(ps1, "Install-CudaRuntime")
    check("cuda runtime: -Gpu CUDA provisions via Install-CudaRuntime (consent = the flag)",
          "Install-CudaRuntime $interp" in ps1 and "Consent is the -Gpu CUDA flag" in body, body[:200])
    check("cuda runtime: step order is pip runtime, then winget, then manual links",
          body.find("pip install") < body.find("winget install") < body.find("cudnn-downloads")
          and body.find("pip install") > 0, body[-400:])
    # ---- per-generation pins (1.32.x = CUDA 13; no dead stub package) -------
    pin_body = _fn_body(ps1, "CudaRuntime-Pin")
    check("cuda runtime: pip specs pinned for the 1.32/CUDA-13 generation",
          "1.32" in pin_body and "nvidia-cudnn-cu13~=" in pin_body and "nvidia-cublas~=" in pin_body,
          pin_body[:300])
    check("cuda runtime: never installs the deprecated nvidia-cublas-cu13 stub",
          '"nvidia-cublas-cu13' not in ps1 and "deprecated upstream stub" in pin_body, pin_body[:300])
    # ---- DLL visibility: session export + user persistence (Error 126) ------
    dll_body = _fn_body(ps1, "Ensure-NvidiaDllPath")
    check("cuda runtime: nvidia bin dirs exported to the session and persisted to the user PATH",
          "SetEnvironmentVariable" in dll_body and '"User"' in dll_body
          and "nvidia" in dll_body and "$env:Path" in dll_body, dll_body[:300])
    diag_body = _fn_body(ps1, "Find-CudaDllState")
    check("cuda runtime: the gate is the DLLs loading (cublasLt64_13.dll), not the wheel",
          "cublasLt64_13.dll" in diag_body and "cudnn64_9.dll" in diag_body
          and "126" in diag_body and "Find-CudaDllState" in body, diag_body[:300])
    glob_body = _fn_body(ps1, "Find-NvidiaDllDir")
    check("cuda runtime: DLLs located by file name (recursive glob under site-packages\\nvidia)",
          "Get-ChildItem" in glob_body and "-Recurse" in glob_body and "-Filter" in glob_body
          and "Find-NvidiaDllDir" in dll_body and "Find-NvidiaDllDir" in diag_body, glob_body[:300])
    check("cuda runtime: no fixed nvidia subpaths (cuBLAS moved to nvidia\\cu13\\bin on CUDA-13 wheels)",
          "nvidia\\cublas\\bin" not in ps1 and "nvidia\\cudnn\\bin" not in ps1, dll_body[:300])
    # ---- winget: missing binary detected and oriented -----------------------
    check("cuda runtime: missing winget is detected and oriented (App Installer)",
          "winget not found" in body and "aka.ms/getwinget" in body
          and "Nvidia.CUDA" in body, body[body.find("(2)"):body.find("(2)") + 400])
    # ---- manual fallback keeps the CUDA 13 + cuDNN 9 + MSVC links -----------
    check("cuda runtime: manual fallback links CUDA 13 + cuDNN 9 + MSVC",
          "cuda-downloads" in body and "cudnn-downloads" in body and "visual-cpp-build-tools" in body,
          body[-500:])
    # ---- -VerifyOnly only reports (no installs in the report branch) --------
    anchor = ps1.find("gpu EPs visible to")
    span = ps1[ps1.rfind("if ($VerifyOnly)", 0, anchor):ps1.find("} else {", anchor)]
    check("cuda runtime: -VerifyOnly reports EPs, pip runtime, winget and DLL state without installing",
          "pip install" not in span and "winget install" not in span
          and "pip CUDA runtime" in span and "winget ok" in span
          and "Find-CudaDllState" in span, span[-400:])
    # ---- the EP verification at the end still fails clearly -----------------
    check("cuda runtime: no CUDA EP after every step is still a clear failure",
          "no interpreter exposes the requested GPU backend" in ps1
          and "after the pip runtime + winget + manual steps above" in ps1)
    # ---- requirements.tsv gpu-cuda row documents the runtime path -----------
    req = os.path.join(SCRIPTS, "requirements.tsv")
    rows = {}
    with open(req, encoding="utf-8") as fh:
        for line in fh:
            cols = line.rstrip("\n").split("\t")
            if cols and not cols[0].startswith("#"):
                rows[cols[0]] = cols
    note = rows["gpu-cuda"][-1] if "gpu-cuda" in rows else ""
    check("cuda runtime: requirements.tsv gpu-cuda note documents the runtime path",
          "nvidia-cudnn-cu13" in note and "Nvidia.CUDA" in note and "winget" in note, note[:200])
    # ---- SKILL + README document the order and the consent ------------------
    skill = open(os.path.join(ROOT, "skills", "media-sensitive", "SKILL.md"), encoding="utf-8").read()
    gpu_ref = open(os.path.join(ROOT, "skills", "media-sensitive", "references", "gpu.md"), encoding="utf-8").read()
    readme = open(os.path.join(ROOT, "README.md"), encoding="utf-8").read()
    check("cuda runtime: references/gpu.md documents the order, the DLL gate and the consent",
          "references/gpu.md" in skill
          and "S-GPU #200" in gpu_ref and "winget install -e --id Nvidia.CUDA" in gpu_ref
          and "cublasLt64_13.dll" in gpu_ref and "IS the consent" in gpu_ref)
    check("cuda runtime: README.md mirrors the order and the consent",
          "Nvidia.CUDA" in readme and "-VerifyOnly" in readme and "consentimento" in readme)
    # ---- prereq probe with a mocked CUDA-capable interpreter (CI has no GPU)
    # The gpu-cuda doctor row must flip ok/missing with the mocked EP list +
    # tiny inference (SENS-CUDA-DLL #600), proving the probe validates that
    # inference RUNS, not only that the wheel/EP is listed.
    bash = shutil.which("bash")
    doc = os.path.join(SCRIPTS, "check_prereqs.sh")
    if not bash:
        check("cuda runtime: doctor probe mock needs bash (skipped here, covered where bash exists)", True)
        return
    shimdir = os.path.join(work, "cudafakebin")
    os.makedirs(shimdir, exist_ok=True)
    shim = os.path.join(shimdir, "python3")
    with open(shim, "w", encoding="utf-8") as fh:
        fh.write("#!/bin/sh\n"
                 "case \"$*\" in\n"
                 "  *InferenceSession*) echo 'CUDAExecutionProvider tiny inference ok (onnxruntime 1.32.0)'; exit 0 ;;\n"
                 "  *get_available_providers*) echo '1.32.0 [CUDAExecutionProvider, CPUExecutionProvider]'; exit 0 ;;\n"
                 "esac\n"
                 "echo '1.32.0'\n")
    os.chmod(shim, 0o755)
    shim_arg = shim.replace("\\", "/") if os.name == "nt" else shim
    env = dict(os.environ, MEDIA_SENSITIVE_PYTHON=shim_arg)
    try:
        argv = [bash, doc, "--json"]
        if os.name == "nt":
            argv = [bash, os.path.relpath(doc, ROOT).replace("\\", "/"), "--json"]
        r = subprocess.run(argv, capture_output=True, text=True, timeout=300,
                           env=env, cwd=ROOT)
        data = json.loads(r.stdout)
        tools = {t["name"]: t for t in data["tools"]}
        check("cuda runtime: mocked CUDA EP + tiny inference flips gpu-cuda to ok",
              tools.get("gpu-cuda", {}).get("status") == "ok", r.stdout[-300:])
    except (ValueError, OSError) as exc:
        check("cuda runtime: mocked CUDA EP + tiny inference flips gpu-cuda to ok",
              False, "doctor --json unparsable: %s" % exc)


def cuda_dll_600_tests(work):
    """SENS-CUDA-DLL (#600): pip nvidia-* wheels put cudnn64_9.dll under
    site-packages/nvidia/**, off PATH; the scan now preloads them before ORT
    sessions and the doctor runs a tiny inference instead of only listing
    providers. Fails on the pre-fix code: no preload_gpu_dlls/nvidia_dll_dirs,
    and the doctor marks gpu-cuda ok from the EP list even when inference
    raises LoadLibrary failed for cudnn64_9.dll."""
    # ---- DLL discovery + PATH/add_dll_directory + preload_dlls ----
    site = os.path.join(work, "cuda_site")
    d1 = os.path.join(site, "nvidia", "cu13", "bin", "x86_64")
    d2 = os.path.join(site, "nvidia", "cudnn", "bin")
    os.makedirs(d1)
    os.makedirs(d2)
    os.makedirs(os.path.join(site, "nvidia", "cu13", "lib"))
    open(os.path.join(d1, "cudnn64_9.dll"), "wb").write(b"x")
    open(os.path.join(d2, "cublasLt64_13.dll"), "wb").write(b"x")
    open(os.path.join(site, "nvidia", "cu13", "lib", "readme.txt"), "w").write("x")
    if not hasattr(cl, "preload_gpu_dlls"):
        check("cuda dll: classify.preload_gpu_dlls/nvidia_dll_dirs exist (fail-before)", False)
        return
    check("cuda dll: nvidia_dll_dirs finds DLL dirs recursively under site-packages/nvidia",
          cl.nvidia_dll_dirs([site]) == sorted([d1, d2]), str(cl.nvidia_dll_dirs([site])))
    check("cuda dll: nvidia_dll_dirs uses stdlib site-packages discovery by default",
          isinstance(cl._site_packages_dirs(), list) and isinstance(cl.nvidia_dll_dirs(), list))
    cl._reset_gpu_dll_state()
    calls = {"preload": 0}

    class _Ort:
        @staticmethod
        def preload_dlls():
            calls["preload"] += 1

    added_handles, add_calls = [], []
    env = {"Path": r"C:\Windows\System32"}
    got = cl.preload_gpu_dlls(ort=_Ort, platform="win32", env=env,
                              add_dll_directory=lambda d: added_handles.append(("h", d)) or ("h", d),
                              site_paths=[site])
    entries = env["Path"].split(";")
    check("cuda dll: preload_gpu_dlls calls onnxruntime.preload_dlls() on Windows",
          calls["preload"] == 1 and got == sorted([d1, d2]), str((calls, got)))
    check("cuda dll: every nvidia DLL dir is added to PATH (case-insensitive Path key)",
          d1 in entries and d2 in entries and entries[0] == r"C:\Windows\System32", str(entries))
    check("cuda dll: os.add_dll_directory called per dir and handles kept alive",
          sorted(d for _, d in added_handles) == sorted([d1, d2])
          and len(cl._DLL_STATE["handles"]) == 2, str(added_handles))
    # idempotent: second call adds nothing, calls preload once, no duplicate handles
    got2 = cl.preload_gpu_dlls(ort=_Ort, platform="win32", env=env,
                               add_dll_directory=lambda d: added_handles.append(("h2", d)),
                               site_paths=[site])
    check("cuda dll: preload_gpu_dlls is idempotent (PATH/handles/preload_dlls once)",
          got2 == [] and calls["preload"] == 1
          and env["Path"].split(";").count(d1) == 1
          and env["Path"].split(";").count(d2) == 1
          and len(added_handles) == 2, str((got2, env["Path"], len(added_handles))))
    # without preload_dlls attribute the PATH/add_dll_directory fallback still works
    cl._reset_gpu_dll_state()
    env2 = {"PATH": ""}
    got3 = cl.preload_gpu_dlls(ort=object(), platform="win32", env=env2,
                               add_dll_directory=lambda d: None, site_paths=[site])
    check("cuda dll: works without onnxruntime.preload_dlls (manual PATH fallback)",
          got3 == sorted([d1, d2]) and d1 in env2["PATH"].split(";")
          and d2 in env2["PATH"].split(";"), str((got3, env2)))
    # a raising preload_dlls never crashes the scan; PATH still gets the dirs
    cl._reset_gpu_dll_state()

    class _BadOrt:
        @staticmethod
        def preload_dlls():
            raise RuntimeError("LoadLibrary failed for cudnn64_9.dll with error 2")

    env3 = {"PATH": ""}
    got4 = cl.preload_gpu_dlls(ort=_BadOrt, platform="win32", env=env3,
                               add_dll_directory=lambda d: None, site_paths=[site])
    check("cuda dll: a failing preload_dlls is tolerated and recorded",
          got4 == sorted([d1, d2])
          and any("preload_dlls" in e for e in cl._DLL_STATE["errors"]),
          str(cl._DLL_STATE["errors"]))
    # off Windows: no-op (POSIX loader handles its own search path)
    cl._reset_gpu_dll_state()
    env4 = {"PATH": "/usr/bin"}
    got5 = cl.preload_gpu_dlls(ort=_Ort, platform="linux", env=env4,
                               add_dll_directory=lambda d: None, site_paths=[site])
    check("cuda dll: non-Windows is a no-op (PATH and preload untouched)",
          got5 == [] and env4["PATH"] == "/usr/bin" and calls["preload"] == 1)
    # RealBackend calls preload_gpu_dlls before querying providers/creating sessions
    try:
        import numpy  # noqa: F401
        have_np = True
    except ImportError:
        have_np = False
    if not have_np:
        check("cuda dll: RealBackend preload ordering needs numpy (skipped here)", True)
    else:
        real_ort, real_manifest, real_cached, real_path = \
            sys.modules.get("onnxruntime"), fm.load_manifest, fm.cached_ok, fm.model_path
        events = []

        class _Opts:
            log_severity_level = 3

        class _Sess:
            def __init__(self, path, opts, providers=None):
                events.append("session")
                self._p = list(providers or [])

            def get_providers(self):
                return ["CPUExecutionProvider"]

        class _FakeOrt:
            SessionOptions = _Opts
            InferenceSession = _Sess

            @staticmethod
            def get_available_providers():
                events.append("available")
                return ["CPUExecutionProvider"]

            @staticmethod
            def preload_dlls():
                events.append("preload")

        fake_entries = [{"name": "det", "role": "detector", "default": True,
                         "sha256": "0" * 64}]
        orig_preload = cl.preload_gpu_dlls
        sys.modules["onnxruntime"] = _FakeOrt
        fm.load_manifest = lambda manifest=None: fake_entries
        fm.cached_ok = lambda models_dir, e: (True, "")
        fm.model_path = lambda models_dir, e: os.path.join(work, "fake.onnx")
        cl.preload_gpu_dlls = lambda ort=None, **kw: events.append("preload_hook") or []
        try:
            cl.RealBackend(work, second_opinion=False)
            ok = bool(events) and events[0] == "preload_hook" \
                and events.index("preload_hook") < events.index("available") \
                and events.index("preload_hook") < events.index("session")
        except Exception as exc:  # noqa: BLE001
            ok = False
            events.append("err:%s" % exc)
        finally:
            cl.preload_gpu_dlls = orig_preload
            if real_ort is None:
                sys.modules.pop("onnxruntime", None)
            else:
                sys.modules["onnxruntime"] = real_ort
            fm.load_manifest, fm.cached_ok, fm.model_path = real_manifest, real_cached, real_path
        check("cuda dll: RealBackend preloads DLLs before providers/sessions", ok, str(events))

    # ---- doctor: tiny inference failure is reported (not just EP listing) ----
    def _bash_bin():
        cands = []
        if os.name == "nt":
            pf = os.environ.get("ProgramFiles", r"C:\Program Files")
            cands += [os.path.join(pf, "Git", "bin", "bash.exe"),
                      os.path.join(pf, "Git", "usr", "bin", "bash.exe")]
        cands += [shutil.which("bash"), shutil.which("sh")]
        for c in cands:
            if not c:
                continue
            try:
                r = subprocess.run([c, "--version"], capture_output=True, timeout=60)
                if b"GNU bash" in (r.stdout or b""):
                    return c
            except OSError:
                continue
        return None

    bash = _bash_bin()
    doc = os.path.join(SCRIPTS, "check_prereqs.sh")
    doc_src = open(doc, encoding="utf-8").read()
    check("cuda dll: doctor runs a tiny inference (InferenceSession + preload helper)",
          "InferenceSession" in doc_src and "preload_gpu_dlls" in doc_src
          and "tiny inference failed" in doc_src, doc_src[doc_src.find("probe_gpu_ep"):][:400])
    if not bash:
        check("cuda dll: doctor tiny-inference probe needs bash (skipped here)", True)
        return
    shimdir = os.path.join(work, "cudafailbin")
    os.makedirs(shimdir, exist_ok=True)
    shim = os.path.join(shimdir, "python3")
    with open(shim, "w", encoding="utf-8") as fh:
        fh.write("#!/bin/sh\n"
                 "case \"$*\" in\n"
                 "  *InferenceSession*) echo 'CUDAExecutionProvider tiny inference failed: "
                 "LoadLibrary failed for cudnn64_9.dll with error 2. Fix: install the CUDA "
                 "runtime (win-setup.ps1 -Gpu CUDA: nvidia-cublas + nvidia-cudnn-cu13) or put "
                 "site-packages/nvidia/*/bin on PATH'; exit 1 ;;\n"
                 "  *get_available_providers*) echo '1.32.0 [CUDAExecutionProvider, "
                 "CPUExecutionProvider]'; exit 0 ;;\n"
                 "esac\n"
                 "echo '1.32.0'\n")
    os.chmod(shim, 0o755)
    shim_arg = shim.replace("\\", "/") if os.name == "nt" else shim
    env = dict(os.environ, MEDIA_SENSITIVE_PYTHON=shim_arg)
    try:
        argv = [bash, doc, "--json"]
        if os.name == "nt":
            argv = [bash, os.path.relpath(doc, ROOT).replace("\\", "/"), "--json"]
        r = subprocess.run(argv, capture_output=True, text=True,
                           timeout=300, env=env, cwd=ROOT)
        data = json.loads(r.stdout)
        tools = {t["name"]: t for t in data["tools"]}
        notes = "\n".join(data.get("notes") or [])
        status = tools.get("gpu-cuda", {}).get("status")
        check("cuda dll: doctor reports gpu-cuda missing when tiny inference raises",
              status == "missing" and data.get("required_ok") is True,
              "status=%r required_ok=%r" % (status, data.get("required_ok")))
        check("cuda dll: doctor failure names the DLL/error and the fix",
              "tiny inference failed" in notes and "cudnn64_9.dll" in notes
              and "win-setup.ps1" in notes, notes[-600:])
    except (ValueError, OSError) as exc:
        check("cuda dll: doctor tiny inference failure reported", False,
              "doctor --json unparsable: %s" % exc)


def spawn_perf_601_tests(work):
    """SENS-SPAWN-PERF (#601): one raw-tensor ffmpeg call per video feeds every
    model (was: one ffmpeg per frame per model), byte-identical tensors, the
    same verdicts on fixtures, and --hwaccel stays out of the resume journal.
    Fails on the pre-fix code: no extract_video_raw/raw_rgb_multi/classify_raw_batch
    and changing --hwaccel reprocesses every unit."""
    if not all(hasattr(fr, n) for n in ("extract_video_raw", "raw_rgb_multi")) \
            or not hasattr(cl.RealBackend, "classify_raw_batch"):
        check("spawn601: raw extraction APIs exist (fail-before: missing on old code)", False)
        return
    lib = os.path.join(work, "spawn601_lib")
    vid(os.path.join(lib, "clip.mp4"), dur=4,
        src="testsrc2=size=96x64:rate=30:duration=4")
    src = os.path.join(lib, "clip.mp4")
    times = fr.even_points(4.0, 20)
    specs = [("det", 320, 320, True), ("sec", 384, 384, False)]
    # ---- old pipeline: PNG extraction + one raw_rgb per model per frame ----
    pngs = [os.path.join(work, "sp601_old_%02d.png" % i) for i in range(20)]
    fr.extract_video_frames(src, times, pngs, batch=20)
    old_det = [fr.raw_rgb(p, 320, 320, True) for p in pngs]
    old_sec = [fr.raw_rgb(p, 384, 384) for p in pngs]
    # ---- new pipeline: one ffmpeg call for all frames and both models ----
    prefixes = [os.path.join(work, "sp601_new_%02d" % i) for i in range(20)]
    calls = {"n": 0}
    orig_run = fr.run

    def counting(cmd, timeout=600):
        calls["n"] += 1
        return orig_run(cmd, timeout=timeout)

    fr.run = counting
    try:
        oks, fell_back, raws = fr.extract_video_raw(src, times, prefixes, specs)
        n_raw = calls["n"]
    finally:
        fr.run = orig_run
    check("spawn601: one ffmpeg call extracts all 20 frames for both models (was 41)",
          all(oks) and fell_back is False and n_raw == 1, "oks=%s spawns=%d" % (oks[:3], n_raw))
    check("spawn601: raw tensors are byte-identical to the old per-model path",
          all(open(raws[i]["det"], "rb").read() == old_det[i] for i in range(20))
          and all(open(raws[i]["sec"], "rb").read() == old_sec[i] for i in range(20)))
    for raw in raws:
        for rp in raw.values():
            try:
                os.remove(rp)
            except OSError:
                pass
    # explicit --extract-batch still chunks and stays byte-identical
    prefixes2 = [os.path.join(work, "sp601_b3_%02d" % i) for i in range(20)]
    calls["n"] = 0
    fr.run = counting
    try:
        oks2, _fb2, raws2 = fr.extract_video_raw(src, times, prefixes2, specs, batch=3)
        n_b3 = calls["n"]
    finally:
        fr.run = orig_run
    check("spawn601: explicit extract-batch chunks ceil(n/batch) and keeps identical tensors",
          all(oks2) and n_b3 == 7
          and all(open(raws2[i]["det"], "rb").read() == old_det[i] for i in range(20))
          and all(open(raws2[i]["sec"], "rb").read() == old_sec[i] for i in range(20)),
          "spawns=%d" % n_b3)
    for raw in raws2:
        for rp in raw.values():
            try:
                os.remove(rp)
            except OSError:
                pass
    # single image: one spawn for both tensors (was two)
    calls["n"] = 0
    orig_sub = fr.subprocess.run

    def counting_sub(cmd, *a, **k):
        calls["n"] += 1
        return orig_sub(cmd, *a, **k)

    fr.subprocess.run = counting_sub
    try:
        multi = fr.raw_rgb_multi(pngs[0], specs)
        n_multi = calls["n"]
    finally:
        fr.subprocess.run = orig_sub
    check("spawn601: raw_rgb_multi decodes one PNG once for both models (1 spawn, identical)",
          n_multi == 1 and multi["det"] == old_det[0] and multi["sec"] == old_sec[0],
          "spawns=%d" % n_multi)
    # hwaccel failure retries the raw chunk on explicit CPU + sticky
    seen = []

    def fail_hw(cmd, timeout=600):
        seen.append(list(cmd))
        if "-hwaccel" in cmd:
            class _P:
                returncode = 1
                stdout = ""
                stderr = "Cannot load CUDA"
            return _P()
        return orig_run(cmd, timeout=timeout)

    hw_prefixes = [os.path.join(work, "sp601_hw_%02d" % i) for i in range(5)]
    hw_failed = set()
    fr.run = fail_hw
    try:
        oks3, fb3, raws3 = fr.extract_video_raw(
            src, [0.5 + 0.4 * i for i in range(5)], hw_prefixes, specs,
            batch=2, hwaccel="cuda", _hw_failed=hw_failed)
    finally:
        fr.run = orig_run
    check("spawn601: raw extraction hwaccel failure retries on CPU and is sticky",
          all(oks3) and fb3 is True and "cuda" in hw_failed
          and sum(1 for c in seen if "-hwaccel" in c) == 1
          and sum(1 for c in seen if "-hwaccel" not in c) == 3,
          "oks=%s fb=%s hw=%d all=%d" % (oks3, fb3,
                                         sum(1 for c in seen if "-hwaccel" in c), len(seen)))
    for raw in raws3:
        for rp in raw.values():
            try:
                os.remove(rp)
            except OSError:
                pass
    # ---- scan wiring: raw path feeds every model, same verdicts, constant spawns ----
    import scan as sc

    class _FakeRawBackend:
        name = "onnx"
        raw_specs = specs
        gpu_warning = None
        gpu_used = "cpu"
        gpu_requested = "cpu"
        gpu_concurrency = 1
        gpu_mem_limit = None
        arena_extend_strategy = "kSameAsRequested"
        second_on = True
        info = {"backend": "onnx", "gpu_provider": "cpu", "gpu_used": "cpu",
                "execution_providers": ["CPUExecutionProvider"], "gpu_concurrency": 1,
                "gpu_mem_limit": None, "arena_extend_strategy": "kSameAsRequested"}

        def __init__(self):
            self.calls = []

        def classify_raw_batch(self, items, batch=None):
            self.calls.append([(k, i, raw) for k, i, _p, raw in items])
            out = []
            for _k, idx, _raw in [(k, i, r) for k, i, _p, r in items]:
                hot = idx == 3
                out.append({"det_core": 0.9 if hot else 0.02, "det_body": 0.0,
                            "det_covered": 0.0, "top": "X_EXPOSED" if hot else None,
                            "second": 0.9 if hot else 0.05})
            return out

        def classify_batch(self, items, batch=None):
            return self.classify_raw_batch([(k, i, p, None) for k, i, p in items], batch=batch)

        def classify(self, key, idx, png):
            return {"det_core": 0.02, "det_body": 0.0, "det_covered": 0.0,
                    "top": None, "second": 0.05}

    class _FakePngBackend(_FakeRawBackend):
        raw_specs = None

        def classify_batch(self, items, batch=None):
            out = []
            for _k, idx, _png in items:
                hot = idx == 3
                out.append({"det_core": 0.9 if hot else 0.02, "det_body": 0.0,
                            "det_covered": 0.0, "top": "X_EXPOSED" if hot else None,
                            "second": 0.9 if hot else 0.05})
            return out

    class _FakeSafeRawBackend(_FakeRawBackend):
        def classify_raw_batch(self, items, batch=None):
            self.calls.append([(k, i, raw) for k, i, _p, raw in items])
            return [{"det_core": 0.02, "det_body": 0.0, "det_covered": 0.0,
                     "top": None, "second": 0.05} for _item in items]

    def run_inproc(out_name, backend, extra=()):
        out = os.path.join(work, out_name)
        dummy_mock = os.path.join(work, "sp601_mock.json")
        if not os.path.isfile(dummy_mock):
            write_json(dummy_mock, {"files": {}})
        orig_load = sc.classify.load_backend
        sc.classify.load_backend = lambda *a, **k: backend
        cnt = {"n": 0}

        def c_run(cmd, timeout=600):
            cnt["n"] += 1
            return orig_run(cmd, timeout=timeout)

        sc.fr.run = c_run
        try:
            rc = sc.main([lib, "--out", out, "--mock", dummy_mock, "--min-age", "0",
                          "--progress", "off", "--cache", "", "--even-points", "20"]
                         + list(extra))
        finally:
            sc.fr.run = orig_run
            sc.classify.load_backend = orig_load
        return rc, cnt["n"], out

    raw_backend = _FakeRawBackend()
    rc1, spawns1, out1 = run_inproc("sp601_raw", raw_backend)
    check("spawn601: scan raw path runs and records the fixture verdicts",
          rc1 == 0 and plan_of(out1)["units"][0]["tier"] == "sensitive",
          "rc=%s" % rc1)
    check("spawn601: classify_raw_batch receives one preprocessed frame per frame (det+sec)",
          len(raw_backend.calls) == 1 and len(raw_backend.calls[0]) > 0
          and all(set(raw.keys()) >= {"det", "sec"} for _k, _i, raw in raw_backend.calls[0]),
          str(len(raw_backend.calls)))
    png_backend = _FakePngBackend()
    rc2, spawns2, out2 = run_inproc("sp601_png", png_backend)
    check("spawn601: raw path and legacy PNG path produce identical plan.json verdicts",
          rc2 == 0 and open(os.path.join(out1, "plan.json"), "rb").read()
          == open(os.path.join(out2, "plan.json"), "rb").read(),
          "rc=%s/%s" % (rc1, rc2))
    # same small spawn count for a 10-frame and a 40-frame unit (one raw call each)
    rc10, sp10, out10 = run_inproc("sp601_10", _FakeSafeRawBackend(),
                                   extra=["--even-points", "10"])
    rc40, sp40, out40 = run_inproc("sp601_40", _FakeSafeRawBackend(),
                                   extra=["--even-points", "40"])
    n10 = plan_of(out10)["units"][0]["n_frames"]
    n40 = plan_of(out40)["units"][0]["n_frames"]
    check("spawn601: video spawns are a small constant (probe+scene+raw) for 10 and 40 frames",
          rc10 == 0 and rc40 == 0 and n10 >= 10 and n40 >= 40
          and sp10 == sp40 == 3, "frames=%d/%d spawns=%d/%d" % (n10, n40, sp10, sp40))
    check("spawn601: old PNG path spawns grow with frames (raw path is the win)",
          spawns1 < spawns2 and spawns2 >= 5, "raw=%d png=%d" % (spawns1, spawns2))
    # ---- resume: --hwaccel is decode-only and stays out of the journal ----
    rout = os.path.join(work, "sp601_resume")
    mockp = write_json(os.path.join(work, "sp601_resume_mock.json"),
                       {"files": {"clip.mp4": {"det_core": 0.02, "second": 0.05}}})
    r = scan([lib], rout, mockp, ["--min-age", "0", "--progress", "off"])
    r2 = scan([lib], rout, mockp, ["--min-age", "0", "--progress", "off",
                                   "--hwaccel", "cuda"])
    check("spawn601: changing --hwaccel keeps finished units (resume journal)",
          r.returncode == 0 and r2.returncode == 0 and "reusing 1/1 units" in r2.stderr
          and "reprocessing every unit" not in r2.stderr, r2.stderr[-300:])
    # an old journal that still carries hwaccel keys also resumes (keys ignored)
    jpath = os.path.join(rout, "units.jsonl")
    lines = open(jpath, encoding="utf-8").read().splitlines()
    head = json.loads(lines[0])
    head["settings"]["hwaccel"] = "cuda"
    head["settings"]["hwaccel_used"] = "cuda"
    lines[0] = json.dumps(head, sort_keys=True)
    open(jpath, "w", encoding="utf-8").write("\n".join(lines) + "\n")
    r3 = scan([lib], rout, mockp, ["--min-age", "0", "--progress", "off"])
    check("spawn601: an older journal with hwaccel keys still resumes (ignored)",
          r3.returncode == 0 and "reusing 1/1 units" in r3.stderr, r3.stderr[-300:])
    docs = open(os.path.join(ROOT, "DEVLOG.md"), encoding="utf-8").read()
    skill = open(os.path.join(ROOT, "skills", "media-sensitive", "SKILL.md"),
                 encoding="utf-8").read()
    gpu_ref = open(os.path.join(ROOT, "skills", "media-sensitive", "references", "gpu.md"),
                   encoding="utf-8").read()
    check("spawn601: DEVLOG logs the SENS-SPAWN-PERF loop (#601)",
          "#601" in docs and "SENS-SPAWN-PERF" in docs)
    check("spawn601: docs say hwaccel stays out of the resume journal",
          "does not discard" in gpu_ref or "does not discard" in skill
          or "reprocesses every unit" not in gpu_ref)


def s_perf_215_tests(work):
    """S-PERF (#215): decode-bound scan (CPU 100%, GPU <10%).

    (1) N frames per ffmpeg invocation (was: 1 spawn/frame);
    (2) batched onnx inference (was: session.run per frame);
    (3) opt-in hwaccel decode (cuda/d3d11va/videotoolbox, CPU default).
    Fails on the previous scripts (no extract_video_frames /
    classify_batch / --hwaccel: AttributeError or argparse exit 2)."""
    # ---- (1) batched extraction: fewer spawns, identical bytes ----
    check("perf: EXTRACT_BATCH exists and batches (>1 frame per invocation)",
          getattr(fr, "EXTRACT_BATCH", 1) > 1)
    if not all(hasattr(fr, n) for n in ("extract_video_frames", "normalize_hwaccel",
                                        "resolve_hwaccel", "hwaccel_input_args")) \
            or not hasattr(cl.MockBackend, "classify_batch"):
        check("perf: batch/hwaccel APIs present (fail-before: missing on old code)", False)
        return
    vlib = os.path.join(work, "perf_lib")
    vid(os.path.join(vlib, "clip.mp4"), dur=8)
    src = os.path.join(vlib, "clip.mp4")
    times = fr.even_points(6.0, 20)  # inside the 8 s clip (last-frame seek at EOF is flaky)
    serial_pngs = [os.path.join(work, "perf_serial_%02d.png" % i) for i in range(len(times))]
    batched_pngs = [os.path.join(work, "perf_batched_%02d.png" % i) for i in range(len(times))]
    calls = {"n": 0}
    orig_run = fr.run

    def counting(cmd, timeout=600):
        calls["n"] += 1
        return orig_run(cmd, timeout=timeout)

    fr.run = counting
    try:
        for t, png in zip(times, serial_pngs):
            assert fr.extract_video_frame(src, t, png), "serial extract failed"
        n_serial = calls["n"]
        calls["n"] = 0
        oks, fell_back = fr.extract_video_frames(src, times, batched_pngs, batch=8)
        n_batched = calls["n"]
    finally:
        fr.run = orig_run
    check("perf: one serial spawn per frame (%d runs for %d frames)" % (n_serial, len(times)),
          n_serial == len(times), "%d != %d" % (n_serial, len(times)))
    check("perf: batched extraction needs ceil(n/batch) spawns, not n",
          oks == [True] * len(times) and fell_back is False
          and n_batched == (len(times) + 7) // 8 and n_batched < n_serial,
          "oks=%s fell_back=%s serial=%d batched=%d" % (oks[:3], fell_back, n_serial, n_batched))
    same = all(open(a, "rb").read() == open(b, "rb").read()
               for a, b in zip(serial_pngs, batched_pngs))
    check("perf: batched frames are byte-identical to serial frames", same)
    check("perf: empty instant list extracts nothing and spawns nothing",
          fr.extract_video_frames(src, [], []) == ([], False))
    try:
        fr.extract_video_frames(src, [0.5], [os.path.join(work, "x.png")], batch=0)
        bad_batch = False
    except ValueError:
        bad_batch = True
    check("perf: extract batch < 1 is refused (ValueError)", bad_batch)
    try:
        fr.extract_video_frames(src, [0.5, 1.0], [os.path.join(work, "x.png")])
        bad_len = False
    except ValueError:
        bad_len = True
    check("perf: times/outputs length mismatch is refused (ValueError)", bad_len)

    # ---- (2) batched inference: one session.run per model per batch ----
    mock_path = write_json(os.path.join(work, "perf_mock.json"), {"files": {
        "clip.mp4": {"frames": {str(i): {"det_core": 0.02, "second": 0.05}
                                for i in range(len(times))}}}})
    mock = cl.MockBackend(mock_path)
    items = [("clip.mp4", i, p) for i, p in enumerate(serial_pngs)]
    single = [mock.classify(k, i, p) for k, i, p in items]
    check("perf: MockBackend.classify_batch matches per-frame classify",
          mock.classify_batch(items) == single)
    log_path = os.path.join(work, "perf_calls.jsonl")
    mock2 = cl.MockBackend(write_json(os.path.join(work, "perf_mock2.json"),
                                      {"call_log": log_path, "files": {
                                          "clip.mp4": {"det_core": 0.02, "second": 0.05}}}))
    mock2.classify_batch(items[:3])
    check("perf: batched mock calls keep one call_log line per frame",
          os.path.isfile(log_path)
          and len(open(log_path, encoding="utf-8").read().splitlines()) == 3)
    try:
        import numpy as _np
        have_np = True
    except ImportError:
        have_np = False
    if have_np:
        rb = cl.RealBackend.__new__(cl.RealBackend)
        rb.np = _np

        class _In:
            @property
            def name(self):
                return "x"

        class _Sess:
            def __init__(self, out_fn):
                self.calls = 0
                self._out = out_fn

            def get_inputs(self):
                return [_In()]

            def run(self, _a, feeds):
                self.calls += 1
                return [self._out(feeds["x"].shape[0])]

        ncls = len(cl.NUDENET_LABELS)

        def det_out(n):
            a = _np.full((n, 4 + ncls, 5), 0.1, dtype=_np.float32)
            a[:, 0, 0] = 160.0
            a[:, 1, 0] = 160.0
            a[:, 2, 0] = 100.0
            a[:, 3, 0] = 100.0
            a[:, 4 + 3, 0] = 0.9  # FEMALE_BREAST_EXPOSED (core)
            return a

        rb.det = _Sess(det_out)
        rb.sec = _Sess(lambda n: _np.array([[0.2, 1.5]] * n, dtype=_np.float32))
        rb.pre = {"size": 224, "mean": [0.485, 0.456, 0.406],
                  "std": [0.229, 0.224, 0.225], "nsfw_index": 1}
        per_frame = [rb.classify("clip.mp4", i, p) for i, p in enumerate(serial_pngs[:4])]
        n_det_single, n_sec_single = rb.det.calls, rb.sec.calls
        rb.det.calls = rb.sec.calls = 0
        batched = rb.classify_batch([("clip.mp4", i, p) for i, p in enumerate(serial_pngs[:4])])
        check("perf: RealBackend batch runs each session once, not once per frame",
              n_det_single == 4 and n_sec_single == 4
              and rb.det.calls == 1 and rb.sec.calls == 1,
              "single=(%d,%d) batch=(%d,%d)" % (n_det_single, n_sec_single, rb.det.calls, rb.sec.calls))
        check("perf: RealBackend batched verdicts equal per-frame verdicts", batched == per_frame)
        rb.det.calls = rb.sec.calls = 0
        chunked = rb.classify_batch(
            [("clip.mp4", i, p) for i, p in enumerate(serial_pngs[:5])], batch=2)
        check("perf: RealBackend chunks oversized batches (5 frames / batch 2 = 3 runs)",
              rb.det.calls == 3 and rb.sec.calls == 3
              and chunked == [rb.classify("clip.mp4", i, p) for i, p in enumerate(serial_pngs[:5])])
    else:
        check("perf: RealBackend batch needs numpy (skipped here, covered where numpy exists)", True)

    # ---- (3) hwaccel decode: pure resolution ----
    try:
        fr.normalize_hwaccel("tpu")
        hw_bad = False
    except ValueError:
        hw_bad = True
    check("perf: normalize_hwaccel refuses an unknown backend (ValueError)", hw_bad)
    check("perf: normalize_hwaccel canonicalizes names (case-insensitive)",
          fr.normalize_hwaccel("CUDA") == "cuda" and fr.normalize_hwaccel("D3D11VA") == "d3d11va"
          and fr.normalize_hwaccel("VideoToolbox") == "videotoolbox"
          and fr.normalize_hwaccel("off") == "off" and fr.normalize_hwaccel("auto") == "auto")
    res = fr.resolve_hwaccel
    check("perf: hwaccel off is always CPU (no decode flag)",
          res("off", {"cuda", "d3d11va", "videotoolbox"}) is None
          and fr.hwaccel_input_args(None) == [])
    check("perf: a named backend resolves only when ffmpeg reports it",
          res("cuda", {"cuda"}) == "cuda" and res("cuda", set()) is None)
    check("perf: auto prefers the platform backend (cuda/linux, d3d11va/win32, videotoolbox/darwin)",
          res("auto", {"cuda", "d3d11va", "videotoolbox"}, "linux") == "cuda"
          and res("auto", {"cuda", "d3d11va"}, "win32") == "cuda"
          and res("auto", {"d3d11va"}, "win32") == "d3d11va"
          and res("auto", {"videotoolbox"}, "darwin") == "videotoolbox"
          and res("auto", set(), "linux") is None)
    check("perf: hwaccel input args are a single -hwaccel flag before -i",
          fr.hwaccel_input_args("cuda") == ["-hwaccel", "cuda"])
    # hwaccel failure falls back to explicit CPU (never re-resolves): stub the
    # hw invocation as failed and check the retry decodes on CPU.
    seen = []
    orig_run2 = fr.run

    def fail_hw(cmd, timeout=600):
        seen.append(list(cmd))
        if "-hwaccel" in cmd:
            class _P:
                returncode = 1
                stdout = ""
                stderr = "Cannot load CUDA"
            return _P()
        return orig_run2(cmd, timeout=timeout)

    fr.run = fail_hw
    try:
        outs = [os.path.join(work, "perf_hw_%d.png" % i) for i in range(3)]
        oks, fell_back = fr.extract_video_frames(
            src, [0.5, 1.0, 1.5], outs, batch=8, hwaccel="cuda")
    finally:
        fr.run = orig_run2
    hw_cmds = [c for c in seen if "-hwaccel" in c]
    cpu_cmds = [c for c in seen if "-hwaccel" not in c]
    check("perf: hwaccel failure retries the chunk on explicit CPU (no silent drop)",
          oks == [True, True, True] and fell_back is True
          and hw_cmds and cpu_cmds and all("-hwaccel" not in c for c in cpu_cmds),
          "oks=%s fell_back=%s hw=%d cpu=%d" % (oks, fell_back, len(hw_cmds), len(cpu_cmds)))
    check("perf: pure CPU extraction never reports a fallback",
          fr.extract_video_frames(src, [0.5], [os.path.join(work, "perf_cpu.png")],
                                  hwaccel=None)[1] is False)
    # ---- #238 P5/P7: hwaccel failure is sticky + scene_times retries CPU ----
    def always_fail_hw(cmd, timeout=600):
        if "-hwaccel" in cmd:
            class _P:
                returncode = 1
                stdout = ""
                stderr = "Cannot load CUDA"
            return _P()
        return orig_run2(cmd, timeout=timeout)

    seen10 = []
    def fail_hw10(cmd, timeout=600):
        seen10.append(list(cmd))
        if "-hwaccel" in cmd:
            class _P:
                returncode = 1
                stdout = ""
                stderr = "Cannot load CUDA"
            return _P()
        return orig_run2(cmd, timeout=timeout)
    fr.run = fail_hw10
    try:
        outs10 = [os.path.join(work, "perf_hw10_%d.png" % i) for i in range(10)]
        oks10, fb10 = fr.extract_video_frames(
            src, [0.5 + 0.1 * i for i in range(10)], outs10, batch=2, hwaccel="cuda",
            _hw_failed=set())
    finally:
        fr.run = orig_run2
    hw_spawns = sum(1 for c in seen10 if "-hwaccel" in c)
    check("perf: a dead hwaccel backend is tried once, later chunks go straight to CPU (#238)",
          oks10 == [True] * 10 and fb10 is True and hw_spawns == 1,
          "oks=%s fb=%s hw_spawns=%d" % (oks10, fb10, hw_spawns))
    # scene_times: a failed hwaccel probe warns + retries on CPU. The s_perf
    # clip has no cuts (CPU returns []), so build a 2-color hard-cut clip whose
    # CPU scene list is non-empty: the retried list must equal it exactly.
    cut = os.path.join(work, "perf_cut.mp4")
    r = sh(FF + ["-filter_complex",
                 "color=c=red:s=96x64:r=5:d=2[a];color=c=blue:s=96x64:r=5:d=2[b];"
                 "[a][b]concat=n=2:v=1:a=0[o]", "-map", "[o]",
                 "-c:v", "libx264", "-pix_fmt", "yuv420p", cut])
    assert r.returncode == 0, r.stderr
    seenS = []
    def fail_hwS(cmd, timeout=600):
        seenS.append(list(cmd))
        if "-hwaccel" in cmd:
            class _P:
                returncode = 1
                stdout = ""
                stderr = "Cannot load CUDA"
            return _P()
        return orig_run2(cmd, timeout=timeout)
    fr.run = fail_hwS
    try:
        import io as _io
        from contextlib import redirect_stderr as _rs
        seenS.clear()
        buf = _io.StringIO()
        with _rs(buf):
            sc = fr.scene_times(cut, 0.3, hwaccel="cuda")
        warn = buf.getvalue()
    finally:
        fr.run = orig_run2
    real = fr.scene_times(cut, 0.3)
    check("perf: scene_times hwaccel failure warns and retries on CPU (#238)",
          isinstance(sc, list) and sc == real and len(real) > 0
          and "hwaccel_fallback" in warn and "cuda" in warn
          and sum(1 for c in seenS if "-hwaccel" in c) == 1,
          "sc=%s real=%s warn=%s" % (sc, real, warn[-200:]))

    # ---- scan wiring: flags, journal, fallback e2e ----
    lib = os.path.join(work, "perf_scan_lib")
    img(os.path.join(lib, "still.jpg"))
    vid(os.path.join(lib, "movie.mp4"), dur=3)
    mock = write_json(os.path.join(work, "perf_scan_mock.json"), {"files": {
        "still.jpg": {"det_core": 0.02, "second": 0.05},
        "movie.mp4": {"det_core": 0.02, "second": 0.05}}})
    base = ["--min-age", "0", "--progress", "off"]
    ref_out = os.path.join(work, "perf_ref")
    r = scan([lib], ref_out, mock, base)
    check("perf: default scan runs (CPU decode)", r.returncode == 0, r.stderr[-300:])
    if r.returncode != 0:
        return
    ref_plan = plan_of(ref_out)
    ref_tiers = sorted((u["id"], u["tier"]) for u in ref_plan["units"])
    check("perf: default scan records hwaccel off (CPU) in plan.json",
          ref_plan["settings"].get("hwaccel") == "off"
          and ref_plan["settings"].get("hwaccel_used") == "cpu",
          str({k: ref_plan["settings"].get(k) for k in ("hwaccel", "hwaccel_used")}))
    r = scan([lib], os.path.join(work, "perf_bogus"), mock, base + ["--hwaccel", "tpu"])
    check("perf: an unknown hwaccel backend is refused (exit 2, names the flag)",
          r.returncode == 2 and "hwaccel" in (r.stderr + r.stdout),
          "rc=%s err=%s" % (r.returncode, (r.stderr + r.stdout)[-300:]))
    # forced-HW + forced-fail seams: simulate a box where detection passes but
    # the driver fails at runtime (macOS VideoToolbox lesson: the retry must
    # aim at explicit CPU, never re-resolve auto).
    env = {"MEDIA_SENSITIVE_FORCE_HW": "cuda", "MEDIA_SENSITIVE_FAIL_HW": "1"}
    fb_out = os.path.join(work, "perf_fb")
    r = scan([lib], fb_out, mock, base + ["--hwaccel", "cuda"], env=env)
    fb_tiers = sorted((u["id"], u["tier"]) for u in plan_of(fb_out)["units"]) \
        if r.returncode == 0 else []
    fb_warn = [l for l in r.stderr.splitlines() if "hwaccel_fallback" in l]
    check("perf: hwaccel runtime failure falls back to CPU with identical verdicts",
          r.returncode == 0 and fb_tiers == ref_tiers and fb_warn
          and all("cuda" in l for l in fb_warn),
          "rc=%s tiers=%s warn=%s" % (r.returncode, fb_tiers, fb_warn[-1:] if fb_warn else []))
    check("perf: P12 - the fallback warning names the backend, never a scanned path",
          bool(fb_warn) and all("perf_scan_lib" not in l for l in fb_warn), str(fb_warn[-1:]))
    r = scan([lib], os.path.join(work, "perf_hwcpu"), mock,
             base + ["--hwaccel", "cuda"], env={"MEDIA_SENSITIVE_FORCE_HW": "cuda"})
    check("perf: a working hwaccel path keeps mock verdicts",
          r.returncode == 0
          and sorted((u["id"], u["tier"]) for u in plan_of(os.path.join(work, "perf_hwcpu"))["units"])
          == ref_tiers, r.stderr[-300:])
    # SENS-SPAWN-PERF (#601): hwaccel is decode-only (verdicts are identical),
    # so it stays out of the resume journal: switching it keeps every unit.
    hout = os.path.join(work, "perf_hres")
    scan([lib], hout, mock, base)
    r = scan([lib], hout, mock, base + ["--hwaccel", "cuda"])
    check("perf: changing --hwaccel keeps the journal (no reprocess; #601)",
          r.returncode == 0 and "reusing 2/2 units" in r.stderr
          and "reprocessing every unit" not in r.stderr, r.stderr[-300:])
    jhead = json.loads(open(os.path.join(hout, "units.jsonl"), encoding="utf-8")
                       .readline())["settings"]
    check("perf: journal header carries no decode-only hwaccel keys (#601)",
          "hwaccel" not in jhead and "hwaccel_used" not in jhead,
          str(sorted(jhead)))
    check("perf: plan.json still records the effective hwaccel (#601)",
          plan_of(hout)["settings"].get("hwaccel") == "cuda")
    # batch sizes never change verdicts (kept out of settings like --jobs)
    bout = {}
    for flag, val, tag in (("--extract-batch", "1", "eb1"), ("--infer-batch", "2", "ib2")):
        out = os.path.join(work, "perf_" + tag)
        bout[tag] = out
        r = scan([lib], out, mock, base + [flag, val])
        check("perf: %s %s runs with identical verdicts" % (flag, val),
              r.returncode == 0
              and sorted((u["id"], u["tier"]) for u in plan_of(out)["units"]) == ref_tiers,
              r.stderr[-300:])
    check("perf: --extract-batch 1 is byte-identical to the default plan",
          open(os.path.join(bout["eb1"], "plan.json"), "rb").read()
          == open(os.path.join(ref_out, "plan.json"), "rb").read())
    for flag in ("--extract-batch", "--infer-batch"):
        r = scan([lib], os.path.join(work, "perf_bad"), mock, base + [flag, "0"])
        check("perf: %s 0 is refused" % flag, r.returncode != 0)
    # ---- prereq automation (per-OS/vendor decode installs; consent-gated) ----
    req = os.path.join(SCRIPTS, "requirements.tsv")
    rows = {}
    with open(req, encoding="utf-8") as fh:
        for line in fh:
            cols = line.rstrip("\n").split("\t")
            if cols and not cols[0].startswith("#"):
                rows[cols[0]] = cols
    check("perf prereqs: requirements.tsv has the hw-decode rows",
          all(k in rows for k in ("hw-decode-cuda", "hw-decode-d3d11va", "hw-decode-videotoolbox")),
          str(sorted(rows)))
    check("perf prereqs: hw rows are optional and their checks probe via ffmpeg",
          all(rows[k][1] == "optional" and rows[k][2].startswith("command -v ffmpeg")
              and ("probe_hw_cuda" in rows[k][2] or "probe_hw_d3d11va" in rows[k][2]
                   or "probe_hw_videotoolbox" in rows[k][2])
              for k in ("hw-decode-cuda", "hw-decode-d3d11va", "hw-decode-videotoolbox")))
    doc_src = open(os.path.join(SCRIPTS, "check_prereqs.sh"), encoding="utf-8").read()
    check("perf prereqs: doctor defines + exports the hw decode probes",
          all(fn in doc_src for fn in ("probe_hw_cuda()", "probe_hw_d3d11va()",
                                       "probe_hw_videotoolbox()", "probe_hw_method()"))
          and "probe_hw_cuda probe_hw_d3d11va probe_hw_videotoolbox" in doc_src)
    skill = open(os.path.join(ROOT, "skills", "media-sensitive", "SKILL.md"),
                 encoding="utf-8").read()
    check("perf docs: SKILL.md documents --hwaccel with the per-OS/vendor matrix + measure recipe",
          "--hwaccel" in skill and "videotoolbox" in skill and "d3d11va" in skill
          and "wall" in skill.lower() and "CPU" in skill)
    check("perf docs: DEVLOG logs the S-PERF loop (#215)",
          "#215" in open(os.path.join(ROOT, "DEVLOG.md"), encoding="utf-8").read())


def cache_identity_tests(work):
    """CACHE-IDENTITY P6 (#234): stat-before around the inference, and the
    journal reuses only on the full file identity
    (realpath+size+mtime_ns+ctime_ns+ino+dev).

    Fail-before: on the pre-#234 scan.py the seam run journals the post-work
    stat with the pre-work inference (the run-1 size check fails), and the
    resume run re-serves it (the run-2 recompute check fails), all for
    behavioural reasons; the swap check fails the old size+mtime gate.
    """
    import scan as sc
    # realpath: the scan resolves roots (macOS TMPDIR is a /var -> /private
    # symlink), so member paths only match the realpath spelling.
    lib = os.path.realpath(os.path.join(work, "cacheid_lib"))
    os.makedirs(lib, exist_ok=True)
    target = os.path.join(lib, "t.jpg")
    other = os.path.join(lib, "o.jpg")
    img(target, "color=red:size=320x240")
    img(other, "color=green:size=320x240")
    for p in (target, other):
        old(p, 120)
    size_a = os.stat(target).st_size
    mock = write_json(os.path.join(work, "cacheid_mock.json"), {"files": {
        "t.jpg": {"det_core": 0.9, "second": 0.8},
        "o.jpg": {"det_core": 0.0}}})
    out = os.path.join(work, "cacheid_out")
    cache = os.path.join(work, "cacheid.sqlite3")

    def run1(argv_extra=()):
        argv = ([lib, "--out", out, "--mock", mock, "--cache", cache,
                 "--min-age", "0", "--progress", "off", "--jobs", "1"] + list(argv_extra))
        rc = sc.main(argv)
        check("cache-identity: scan run returns 0", rc == 0, "rc=%r" % (rc,))
        return plan_of(out)

    def unit_size(plan, basename):
        for u in plan["units"]:
            for f in u["files"]:
                if os.path.basename(f["path"]) == basename:
                    return f["size"]
        return None

    # pure: a replaced inode with restored size+mtime must not be a journal hit.
    # The record is built with os.stat only (no scan helpers), so the check
    # also runs against the pre-#234 code and fails there behaviourally.
    st0 = os.stat(os.path.realpath(target))
    mask = (1 << 63) - 1
    real0 = os.path.realpath(target)
    files0 = [{"path": target, "real": real0,
               "size": st0.st_size, "mtime_ns": st0.st_mtime_ns,
               "ctime_ns": sc.ml.change_time_ns(real0, st0) or 0,
               "ino": getattr(st0, "st_ino", 0) & mask,
               "dev": getattr(st0, "st_dev", 0) & mask}]
    g = {"members": [target], "sidecars": [], "takeouts": {}}
    check("cache-identity: intact file is a journal hit",
          sc.journal_hit({"files": files0, "sidecars": []}, g) is True)
    st = os.stat(target)
    with open(target, "rb") as fh:
        data = fh.read()
    alt = (b"Z" if data[:1] != b"Z" else b"Y") + data[1:]
    swap = target + ".swap"
    with open(swap, "wb") as fh:
        fh.write(alt)
    os.utime(swap, ns=(st.st_atime_ns, st.st_mtime_ns))
    os.replace(swap, target)
    os.utime(target, ns=(st.st_atime_ns, st.st_mtime_ns))
    check("cache-identity: replaced inode with restored mtime is not a journal hit",
          sc.journal_hit({"files": files0, "sidecars": []}, g) is False)
    with open(target, "wb") as fh:  # restore the original bytes, backdated
        fh.write(data)
    old(target, 120)
    check("cache-identity: file_rec carries the full identity",
          all(k in sc.file_rec(target, lib, "image", None, 0)
              for k in ("real", "size", "mtime_ns", "ctime_ns", "ino", "dev", "sha256")))

    # seam: change the file while it is being inferred (after the inference,
    # before the stat). The run-1 plan must pin the pre-work stat; the resume
    # run must recompute, never re-serve the torn inference.
    with open(other, "rb") as fh:
        blue = fh.read()
    if len(blue) == size_a:
        blue = blue + b"\x00" * 64
    orig_group = sc.scan_group
    fired = []
    target_real = os.path.realpath(target)

    def seam(g, uid, *args, **kwargs):
        res = orig_group(g, uid, *args, **kwargs)
        if not fired and any(os.path.realpath(m) == target_real for m in g["members"]):
            fired.append(1)
            with open(target, "wb") as fh:
                fh.write(blue)
        return res

    sc.scan_group = seam
    try:
        plan1 = run1()
    finally:
        sc.scan_group = orig_group
    check("cache-identity: the seam fired exactly once", fired == [1], str(fired))
    check("cache-identity: run 1 journals the pre-work stat, not the mutated file",
          unit_size(plan1, "t.jpg") == size_a,
          "plan size=%r settled=%r" % (unit_size(plan1, "t.jpg"), os.stat(target).st_size))
    calls = []
    orig_group2 = sc.scan_group

    def counting(g, uid, *args, **kwargs):
        if any(os.path.realpath(m) == target_real for m in g["members"]):
            calls.append(uid)
        return orig_group2(g, uid, *args, **kwargs)

    sc.scan_group = counting
    try:
        run1()
    finally:
        sc.scan_group = orig_group2
    check("cache-identity: run 2 recomputes the mutated unit (no torn reuse)",
          len(calls) == 1, "inference calls for t.jpg: %d" % len(calls))


def resume_tests(work):
    """S-RESUME (#146): incremental journal (units.jsonl, append+fsync per unit)
    + resume. Interrupting mid-run and resuming yields byte-identical
    plan.json/report.csv to the full run; resume works across --jobs N;
    changed thresholds reprocess everything (with a warning); a torn trailing
    journal line is tolerated; --no-resume forces a full rescan. Fails on the
    previous scan.py (no journal, no MEDIA_SENSITIVE_FAIL_AFTER hook)."""
    lib = os.path.join(work, "resume_lib")
    for n in range(10):
        img(os.path.join(lib, "r%02d.jpg" % n))
    mock = write_json(os.path.join(work, "resume_mock.json"), {"files": {
        "r00.jpg": {"det_core": 0.8, "second": 0.7},
        "r01.jpg": {"det_core": 0.8, "second": 0.1},
        "r05.jpg": {"det_core": 0.7, "second": 0.6},
        "r06.jpg": {"det_core": 0.5, "second": 0.5}}})
    base = ["--min-age", "0", "--progress", "off"]
    full = os.path.join(work, "resume_full")
    r = scan([lib], full, mock, base + ["--jobs", "1"])
    check("resume: full run ok", r.returncode == 0, r.stderr[-300:])
    if r.returncode != 0:
        return
    ref = {fn: open(os.path.join(full, fn), "rb").read()
           for fn in ("plan.json", "report.csv", "review.csv", "summary.txt", "report.html")}
    ref_thumbs = {t: open(os.path.join(full, "thumbs", t), "rb").read()
                  for t in sorted(os.listdir(os.path.join(full, "thumbs")))}

    def same_as_full(out, label):
        ok = True
        for fn, want in ref.items():
            got = os.path.join(out, fn)
            if not os.path.isfile(got) or open(got, "rb").read() != want:
                ok = False
        got_thumbs = {t: open(os.path.join(out, "thumbs", t), "rb").read()
                      for t in sorted(os.listdir(os.path.join(out, "thumbs")))} \
            if os.path.isdir(os.path.join(out, "thumbs")) else {}
        check(label, ok and got_thumbs == ref_thumbs)

    # interrupt mid-run (the test hook _exit(42)s after N appended units, like
    # SIGKILL: no cleanup, no outputs), then resume with another --jobs value
    part = os.path.join(work, "resume_part")
    os.environ["MEDIA_SENSITIVE_FAIL_AFTER"] = "4"
    try:
        r = scan([lib], part, mock, base + ["--jobs", "4"])
    finally:
        del os.environ["MEDIA_SENSITIVE_FAIL_AFTER"]
    journal = os.path.join(part, "units.jsonl")
    lines = open(journal, encoding="utf-8").read().splitlines() if os.path.isfile(journal) else []
    check("resume: interrupted run exits 42 with journal but no plan.json",
          r.returncode == 42 and not os.path.exists(os.path.join(part, "plan.json"))
          and len(lines) == 5,  # header + 4 units
          "rc=%s lines=%d" % (r.returncode, len(lines)))
    if r.returncode != 42 or not os.path.isfile(journal):
        return  # no journal without the fix: the remaining checks need it
    r = scan([lib], part, mock, base + ["--jobs", "1"])
    check("resume: resumed run (jobs 4 -> 1) completes", r.returncode == 0, r.stderr[-300:])
    check("resume: journal compacted to header + all units",
          len(open(journal, encoding="utf-8").read().splitlines()) == 11)
    same_as_full(part, "resume: interrupt + resume == full run (byte-identical outputs + thumbs)")

    # Ctrl+C path (exit code 130 contract): the same interrupt handler as a
    # real SIGINT, exercised cross-platform by raising KeyboardInterrupt after
    # N appended units. Must exit 130, keep the journal and print no traceback.
    part130 = os.path.join(work, "resume_part130")
    r = scan([lib], part130, mock, base + ["--jobs", "1"],
             env={"MEDIA_SENSITIVE_TEST_INTERRUPT_AFTER": "2"})
    j130 = os.path.join(part130, "units.jsonl")
    check("interrupt: Ctrl+C path exits 130 with journal and no traceback",
          r.returncode == 130 and not os.path.exists(os.path.join(part130, "plan.json"))
          and os.path.isfile(j130) and "interrupted:" in r.stderr
          and "Traceback" not in r.stderr,
          "rc=%d err=%s" % (r.returncode, (r.stderr or "")[-300:]))

    # one file changed -> only its unit is reprocessed, the rest is reused
    with open(os.path.join(lib, "r09.jpg"), "ab") as fh:
        fh.write(b"\x00")
    old(os.path.join(lib, "r09.jpg"), 60)
    r = scan([lib], part, mock, base + ["--jobs", "1"])
    check("resume: one changed file rescans only its unit",
          r.returncode == 0 and "reusing 9/10 units" in r.stderr, r.stderr[-300:])
    check("resume: only the changed unit differs from the full run",
          [u for u in plan_of(part)["units"]
           if not any(f["path"].endswith("r09.jpg") for f in u["files"])]
          == [u for u in plan_of(full)["units"]
              if not any(f["path"].endswith("r09.jpg") for f in u["files"])])
    # restore the fixture for the remaining checks
    img(os.path.join(lib, "r09.jpg"))
    write_json(os.path.join(work, "resume_mock.json"), {"files": {
        "r00.jpg": {"det_core": 0.8, "second": 0.7},
        "r01.jpg": {"det_core": 0.8, "second": 0.1},
        "r05.jpg": {"det_core": 0.7, "second": 0.6},
        "r06.jpg": {"det_core": 0.5, "second": 0.5}}})

    # changed thresholds invalidate the journal: everything reprocessed, same
    # bytes as a fresh run elsewhere with the new thresholds. The old journal
    # is preserved next to it as units.jsonl.prev (#238); on settings change
    # the journal is truncated to the new header BEFORE the first unit is
    # appended, so a kill mid-reprocessing resumes empty, never mixed.
    strict = ["--sensitive-at", "0.4", "--review-at", "0.2"]
    r = scan([lib], part, mock, base + strict)
    prev = os.path.join(part, "units.jsonl.prev")
    check("resume: changed thresholds reprocess everything (stderr warns + .prev kept)",
          r.returncode == 0 and "reprocessing every unit" in r.stderr
          and "units.jsonl.prev" in r.stderr and os.path.isfile(prev), r.stderr[-300:])
    fresh = os.path.join(work, "resume_fresh")
    scan([lib], fresh, mock, base + strict)
    check("resume: reprocessed run == fresh run with the new thresholds",
          open(os.path.join(part, "plan.json"), "rb").read()
          == open(os.path.join(fresh, "plan.json"), "rb").read())
    # the new journal starts from the new header only (no stale verdicts)
    import json as _json
    first = open(journal, encoding="utf-8").readline()
    check("resume: reset journal holds the new header first (truncated, never mixed)",
          _json.loads(first).get("type") == "header", first[:200])

    # a torn trailing journal line (killed mid-append) is tolerated
    with open(journal, "a", encoding="utf-8") as fh:
        fh.write("{truncated\n")
    before = open(os.path.join(part, "plan.json"), "rb").read()
    r = scan([lib], part, mock, base + strict)
    check("resume: torn journal line tolerated, outputs unchanged",
          r.returncode == 0 and open(os.path.join(part, "plan.json"), "rb").read() == before
          and "torn" in r.stderr, r.stderr[-300:])

    # --no-resume forces a full rescan with identical bytes
    r = scan([lib], part, mock, base + strict + ["--no-resume"])
    check("resume: --no-resume rescans everything (stderr says so)",
          r.returncode == 0 and "--no-resume" in r.stderr, r.stderr[-300:])
    check("resume: --no-resume run == previous run",
          open(os.path.join(part, "plan.json"), "rb").read() == before)


def resume_exif_cache_tests(work):
    """S-RESUME2 (#202): the exclusion (find_excluded) + grouping metadata phases
    go through the shared content cache. A 2nd run without changes is ~100%
    exiftool hits and spawns almost no exiftool (only the `-ver` probe, which
    carries no `-@` argfile so the logging shim stays silent). A young file
    (--min-age) is read but never stored, so only it misses on the 2nd run.
    Fails on the previous scan.py (exiftool_batched used ml.exiftool_json puro:
    the 2nd run re-read everything, 0 hits)."""
    if os.name == "nt":
        print("skip resume exiftool-cache test (PATH shell-shim interception is POSIX-only)")
        return
    if not shutil.which("exiftool"):
        check("excache: exiftool present for the cache test", False, "exiftool not found")
        return
    lib = os.path.join(work, "excache_lib")
    for n in range(4):
        img(os.path.join(lib, "c%02d.jpg" % n))
    young = os.path.join(lib, "young.jpg")
    img(young)
    os.utime(young, None)  # modified just now -> fresh under --min-age 60
    mock = write_json(os.path.join(work, "excache_mock.json"),
                      {"files": {"c%02d.jpg" % n: {"det_core": 0.0, "second": 0.0}
                                 for n in range(4)}})
    out = os.path.join(work, "excache_out")
    cache = os.path.join(work, "excache.sqlite3")
    real_exif = shutil.which("exiftool")
    shimdir = os.path.join(work, "excache_shim")
    os.makedirs(shimdir, exist_ok=True)
    log = os.path.join(work, "excache.log")
    with open(os.path.join(shimdir, "exiftool"), "w", encoding="utf-8") as fh:
        fh.write('#!/bin/sh\nprev=""\nfor a in "$@"; do\n'
                 '  if [ "$prev" = "-@" ]; then cat "$a" >> "$MS_EXIFLOG" 2>/dev/null\n'
                 '  elif [ -f "$a" ]; then printf "%%s\\n" "$a" >> "$MS_EXIFLOG" 2>/dev/null; fi\n'
                 '  prev="$a"\ndone\n'
                 'exec "%s" "$@"\n' % real_exif)
    os.chmod(os.path.join(shimdir, "exiftool"), 0o755)
    env = dict(os.environ, PATH=shimdir + os.pathsep + os.environ.get("PATH", ""),
               MS_EXIFLOG=log)
    base = ["--min-age", "60", "--progress", "off", "--cache", cache, "--jobs", "1"]

    def cache_stats(stderr):
        m = re.search(r"content cache: sha256 \d+ hits \d+ misses, "
                      r"exiftool (\d+) hits (\d+) misses", stderr)
        return (int(m.group(1)), int(m.group(2))) if m else (None, None)

    with open(log, "w", encoding="utf-8"):
        pass
    r1 = scan([lib], out, mock, base, env=env)
    check("excache: 1st run ok", r1.returncode == 0, r1.stderr[-300:])
    if r1.returncode != 0:
        return
    with open(log, encoding="utf-8") as fh:
        reads1 = fh.read()
    hits1, misses1 = cache_stats(r1.stderr)
    check("excache: 1st run is cold (exiftool misses, no hits)",
          hits1 == 0 and misses1 and misses1 > 0, r1.stderr[-300:])
    check("excache: 1st run reads settled files through the shim (young never read, #238)",
          all("c%02d.jpg" % n in reads1 for n in range(4)) and "young.jpg" not in reads1,
          reads1[-500:])
    ref_plan = open(os.path.join(out, "plan.json"), "rb").read()

    with open(log, "w", encoding="utf-8"):
        pass
    r2 = scan([lib], out, mock, base, env=env)
    check("excache: 2nd run ok", r2.returncode == 0, r2.stderr[-300:])
    if r2.returncode != 0:
        return
    with open(log, encoding="utf-8") as fh:
        reads2 = fh.read()
    hits2, misses2 = cache_stats(r2.stderr)
    # run 1 stores 8 rows (4 old x exclusion+grouping; the young file is never
    # read under --min-age, so nothing of it is stored #238): run 2 re-hits all
    # 8 cold rows with 0 misses (the young file is skipped by stat, exiftool
    # never sees it).
    check("excache: 2nd run re-hits every cold row with 0 misses (#238)",
          misses2 == 0 and hits2 == misses1,
          "hits=%s misses=%s (1st misses=%s)" % (hits2, misses2, misses1))
    check("excache: 2nd run spawns no metadata exiftool for unchanged files",
          "young.jpg" not in reads2
          and all("c%02d.jpg" % n not in reads2 for n in range(4)), reads2[-500:])
    check("excache: cached metadata changes no verdict (plan.json identical)",
          open(os.path.join(out, "plan.json"), "rb").read() == ref_plan)


def par2_tests(work):
    """S-PAR2 (#164): apply/undo --jobs N threads, fetch_models progress, batched
    Live Photo exiftool in apply. Fails on the previous scripts (no --jobs /
    --progress flags: argparse exits 2)."""
    def world(name):
        w = os.path.join(work, name)
        lib, out = os.path.join(w, "lib"), os.path.join(w, "out")
        os.makedirs(out)
        units = []
        for i in range(4):
            nm = "IMG_%04d.jpg" % i
            put(lib, "2021/" + nm, b"still-par2-%d" % i)
            put(lib, "2021/" + nm.replace(".jpg", ".xmp"), b"<x%d/>" % i)
            units.append(("sensitive", [("2021/" + nm, "image")],
                          ["2021/" + nm.replace(".jpg", ".xmp")],
                          {"capture_date": "2021-05-0%dT12:00:00" % (i + 1)}))
        plan = os.path.join(out, "plan.json")
        mkplan(plan, lib, units)
        return lib, out, plan, os.path.join(w, "dest")

    def norm(s, *roots):
        for r in sorted({str(x) for x in roots}, key=len, reverse=True):
            s = s.replace(r, "<ROOT>").replace(os.path.realpath(r), "<ROOT>")
        return os.path.normcase(s)

    def _norm_val(v, *roots):
        if isinstance(v, str):
            return norm(v, *roots)
        if isinstance(v, list):
            return [_norm_val(x, *roots) for x in v]
        if isinstance(v, dict):
            return {k: _norm_val(x, *roots) for k, x in v.items()}
        return v

    def norm_journal(path, *roots):
        rows = []
        for line in open(path, encoding="utf-8"):
            r = json.loads(line)
            r.pop("time", None)
            # Structured normalization (before json.dumps): on Windows
            # json.dumps doubles every backslash, so a text replace of the
            # raw root never matches the serialized form and twin journals
            # always diverge. Normalize values first, then serialize
            # (same pattern as the C-PAR2 X-RESUME norm_rec).
            rows.append(json.dumps(_norm_val(r, *roots), sort_keys=True))
        return rows

    def norm_mapping(path, *roots):
        rows = []
        for row in csv.reader(open(path, newline="", encoding="utf-8")):
            row = [norm(c, *roots) for c in row]
            if len(row) == 6 and row[0] != "original_path":
                row[4] = "<TIME>"
            rows.append(row)
        return rows

    # Fail-before (Windows): twin journals with backslash roots must compare
    # equal. The old norm_journal replaced roots in the serialized JSON where
    # every backslash is doubled, so it never matched on Windows and the three
    # journal-identical checks failed only there.
    _wb1, _wb2 = "C:\\par2\\a", "C:\\par2\\b"
    _j1 = os.path.join(work, "par2_norm1.jsonl")
    _j2 = os.path.join(work, "par2_norm2.jsonl")
    for _jp, _wb in ((_j1, _wb1), (_j2, _wb2)):
        with open(_jp, "w", encoding="utf-8") as _fh:
            _fh.write(json.dumps({"action": "apply", "src": _wb + "\\lib\\f.jpg",
                                  "dst": _wb + "\\dest\\f.jpg", "time": "t"}) + "\n")
    check("par2: journal normalization is backslash-safe (Windows)",
          norm_journal(_j1, _wb1) == norm_journal(_j2, _wb2))

    # --jobs N=1 vs N=4: journal/mapping/tree/stdout byte-identical
    lib1, out1, plan1, dest1 = world("par2_a")
    lib2, out2, plan2, dest2 = world("par2_b")
    check("par2: worlds start identical", snap(lib1) == snap(lib2) and len(snap(lib1)) == 8)
    r1 = run_apply([plan1, "--disposition", "move", "--dest", dest1, "--apply", "--jobs", "1"])
    r4 = run_apply([plan2, "--disposition", "move", "--dest", dest2, "--apply", "--jobs", "4"])
    check("par2: apply --jobs 1 runs", r1.returncode == 0, (r1.stdout + r1.stderr)[-500:])
    check("par2: apply --jobs 4 runs", r4.returncode == 0, (r4.stdout + r4.stderr)[-500:])
    if r1.returncode != 0 or r4.returncode != 0:
        return
    check("par2: apply stdout identical (N=1 vs N=4)",
          norm(r1.stdout, lib1, out1, dest1) == norm(r4.stdout, lib2, out2, dest2),
          repr(r1.stdout[-200:]) + " vs " + repr(r4.stdout[-200:]))
    check("par2: apply journal identical (N=1 vs N=4)",
          norm_journal(os.path.join(out1, "journal.jsonl"), lib1, out1, dest1)
          == norm_journal(os.path.join(out2, "journal.jsonl"), lib2, out2, dest2))
    m1 = norm_mapping(os.path.join(out1, "mapping.csv"), lib1, out1, dest1)
    m4 = norm_mapping(os.path.join(out2, "mapping.csv"), lib2, out2, dest2)
    check("par2: apply mapping.csv identical (N=1 vs N=4)", m1 == m4 and len(m1) == 9, str(m1))
    check("par2: apply tree identical (N=1 vs N=4)",
          snap(lib1) == snap(lib2) == {} and snap(dest1) == snap(dest2) and len(snap(dest1)) == 8,
          str(snap(dest1)))

    # undo default (parallel) vs --jobs 1: restored tree + journal identical
    u4 = run_undo([os.path.join(out2, "journal.jsonl")])
    u1 = run_undo([os.path.join(out1, "journal.jsonl"), "--jobs", "1"])
    check("par2: undo default (parallel) runs", u4.returncode == 0, (u4.stdout + u4.stderr)[-500:])
    check("par2: undo --jobs 1 runs", u1.returncode == 0, (u1.stdout + u1.stderr)[-500:])
    check("par2: undo restores the same tree",
          snap(lib1) == snap(lib2) and len(snap(lib1)) == 8, str(snap(lib1)))
    check("par2: undo journal identical (default vs --jobs 1)",
          norm_journal(os.path.join(out1, "journal.jsonl"), lib1, out1, dest1)
          == norm_journal(os.path.join(out2, "journal.jsonl"), lib2, out2, dest2))
    check("par2: undo stdout identical (default vs --jobs 1)",
          norm(u4.stdout, lib2, out2, dest2) == norm(u1.stdout, lib1, out1, dest1),
          repr(u4.stdout[-200:]) + " vs " + repr(u1.stdout[-200:]))

    # --jobs 0 is refused
    lib0, _, plan0, dest0 = world("par2_c")
    check("par2: apply --jobs 0 is refused",
          run_apply([plan0, "--disposition", "move", "--dest", dest0, "--apply", "--jobs", "0"]).returncode != 0)
    check("par2: undo --jobs 0 is refused",
          run_undo([os.path.join(out1, "journal.jsonl"), "--jobs", "0"]).returncode != 0)

    # --progress on/off: stderr lines vs silence, stdout/journal identical
    libo, outo, plano, desto = world("par2_d")
    libf, outf, planf, destf = world("par2_e")
    ron = run_apply([plano, "--disposition", "rename", "--apply"])
    roff = run_apply([planf, "--disposition", "rename", "--apply", "--progress", "off"])
    check("par2: default progress is on (apply [N/N] + exiftool batch on stderr)",
          ron.returncode == 0 and "media-sensitive: apply: [4/4] units" in ron.stderr
          and "media-sensitive: apply exiftool: batch 1/1" in ron.stderr, ron.stderr[-500:])
    check("par2: --progress off is silent",
          roff.returncode == 0 and "media-sensitive:" not in roff.stderr, roff.stderr[-300:])
    check("par2: stdout identical in both progress modes",
          norm(ron.stdout, libo, outo, desto) == norm(roff.stdout, libf, outf, destf))
    check("par2: journal identical in both progress modes",
          norm_journal(os.path.join(outo, "journal.jsonl"), libo, outo, desto)
          == norm_journal(os.path.join(outf, "journal.jsonl"), libf, outf, destf))
    check("par2: P12 - no library paths leak into apply progress lines",
          all("par2_" not in l for l in ron.stderr.splitlines() if l.startswith("media-sensitive:")),
          ron.stderr[-300:])
    ru = run_undo([os.path.join(outo, "journal.jsonl"), "--progress", "off"])
    check("par2: undo --progress off is silent",
          ru.returncode == 0 and "media-sensitive:" not in ru.stderr, ru.stderr[-300:])
    check("par2: undo default progress reports [N/N] on stderr",
          "media-sensitive: undo: [4/4] units" in
          run_undo([os.path.join(outf, "journal.jsonl")]).stderr)

    # fetch_models --progress: per-model [i/N] lines on stderr, same bytes either way
    blobs = []
    for i in range(2):
        blob = os.path.join(work, "par2m%d.onnx" % i)
        with open(blob, "wb") as fh:
            fh.write(b"fake-model-%d" % i * 200000)  # ~2.4 MB: several 1 MB chunks
        blobs.append(blob)
    from pathlib import Path
    models = [{"name": "fake-%d" % i, "role": "detector", "default": True, "status": "ready",
               "filename": "fake-%d.onnx" % i, "urls": [Path(b).as_uri()],
               "sha256": hashlib.sha256(open(b, "rb").read()).hexdigest(),
               "size": os.path.getsize(b), "licence": "TEST", "disclosure": "test"}
              for i, b in enumerate(blobs)]
    mf = write_json(os.path.join(work, "par2_m.json"), {"models": models})
    fetch = lambda m, d, *x: sh([sys.executable, "-I", os.path.join(SCRIPTS, "fetch_models.py"),
                                 "--manifest", m, "--models-dir", d] + list(x))
    fd1, fd2 = os.path.join(work, "par2_fd1"), os.path.join(work, "par2_fd2")
    f_on = fetch(mf, fd1, "--yes")
    f_off = fetch(mf, fd2, "--yes", "--progress", "off")
    check("par2: fetch default progress reports [i/N] per model on stderr",
          f_on.returncode == 0 and "media-sensitive: fetch: [1/2] fake-0" in f_on.stderr
          and "media-sensitive: fetch: [2/2] fake-1" in f_on.stderr, f_on.stderr[-500:])
    check("par2: fetch --progress off is silent",
          f_off.returncode == 0 and "media-sensitive: fetch:" not in f_off.stderr, f_off.stderr[-300:])
    got1 = [hashlib.sha256(open(os.path.join(fd1, "fake-%d" % i, "fake-%d.onnx" % i), "rb").read()
                           ).hexdigest() for i in range(2)]
    got2 = [hashlib.sha256(open(os.path.join(fd2, "fake-%d" % i, "fake-%d.onnx" % i), "rb").read()
                           ).hexdigest() for i in range(2)]
    check("par2: fetch downloads byte-identical files in both progress modes",
          got1 == got2 and got1 == [m["sha256"] for m in models])
    check("par2: fetch stdout identical in both progress modes",
          norm(f_on.stdout, fd1) == norm(f_off.stdout, fd2),
          repr(f_on.stdout[-200:]) + " vs " + repr(f_off.stdout[-200:]))

    # download() streams per-chunk progress ending at 100 %
    seen = []
    fm.download(Path(blobs[0]).as_uri(), os.path.join(work, "par2_dl.onnx"),
                models[0]["sha256"], models[0]["size"], lambda d, t: seen.append((d, t)))
    check("par2: download() reports per-chunk progress ending at 100%",
          len(seen) > 1 and seen[-1] == (models[0]["size"], models[0]["size"])
          and all(0 < a <= b for (a, _), (b, _) in zip(seen, seen[1:])), str(seen[-3:]))


def wal_tests(work):
    """WAL (#225): journal-before-mutation in apply/undo with --jobs 1 and N.

    A synthetic kill (os._exit mid-run, no cleanup - like SIGKILL) after
    fsync'd intentions leaves moved files without completions; undo.py must
    restore 100% of them, and a re-run must refuse until it does. Complete
    journals keep no `pending` lines and are byte-identical for any N.
    Fail-before: the kill seam is ignored on the old scripts (the run
    completes, so the torn-state checks fail) and no `pending` lines exist.
    """
    KILL_ENV = "MEDIA_SENSITIVE_APPLY_KILL_AFTER"

    def uncovered_here(path):
        recs = [json.loads(l) for l in open(path, encoding="utf-8") if l.strip()]
        seen = set()
        out = []
        for r in reversed(recs):
            if r.get("action") in ("apply", "undo") and r.get("dst"):
                seen.add(r["dst"])
            elif r.get("action") == "pending" and r.get("dst") not in seen:
                out.append(r)
        return out

    def world(name, n=4):
        w = os.path.join(work, name)
        lib, out = os.path.join(w, "lib"), os.path.join(w, "out")
        os.makedirs(out)
        units = []
        for i in range(n):
            nm = "IMG_%04d.jpg" % i
            put(lib, "2021/" + nm, b"still-wal-%d" % i)
            put(lib, "2021/" + nm.replace(".jpg", ".xmp"), b"<x%d/>" % i)
            units.append(("sensitive", [("2021/" + nm, "image")],
                          ["2021/" + nm.replace(".jpg", ".xmp")],
                          {"capture_date": "2021-05-0%dT12:00:00" % (i + 1)}))
        plan = os.path.join(out, "plan.json")
        mkplan(plan, lib, units)
        return lib, out, plan, os.path.join(w, "dest")

    def norm(s, *roots):
        # normcase first: Windows temp roots vary in case/short-name form
        # between the compared texts and os.path results.
        s = os.path.normcase(s)
        variants = set()
        for x in roots:
            variants.add(os.path.normcase(str(x)))
            variants.add(os.path.normcase(os.path.realpath(str(x))))
        for r in sorted(variants, key=len, reverse=True):
            s = s.replace(r, "<ROOT>")
        return s

    def norm_journal(path, *roots):
        rows = []
        for line in open(path, encoding="utf-8"):
            r = json.loads(line)
            r.pop("time", None)
            for rr in roots:
                for k in ("src", "dst", "dest_root", "quarantine_root"):
                    if isinstance(r.get(k), str):
                        r[k] = norm(r[k], rr)
            rows.append(json.dumps(r, sort_keys=True))
        return rows

    def journal_actions(path):
        return [json.loads(l).get("action") for l in open(path, encoding="utf-8") if l.strip()]

    def kill_env(n):
        prev = os.environ.get(KILL_ENV)
        os.environ[KILL_ENV] = str(n)
        return prev

    def unkill_env(prev):
        if prev is None:
            os.environ.pop(KILL_ENV, None)
        else:
            os.environ[KILL_ENV] = prev

    # complete twins --jobs 1 vs 4: identical journals with no intentions left
    lib1, out1, plan1, dest1 = world("wal_a")
    lib2, out2, plan2, dest2 = world("wal_b")
    r1 = run_apply([plan1, "--disposition", "move", "--dest", dest1, "--apply", "--jobs", "1",
                    "--progress", "off"])
    r4 = run_apply([plan2, "--disposition", "move", "--dest", dest2, "--apply", "--jobs", "4",
                    "--progress", "off"])
    check("wal: apply --jobs 1 runs", r1.returncode == 0, (r1.stdout + r1.stderr)[-300:])
    check("wal: apply --jobs 4 runs", r4.returncode == 0, (r4.stdout + r4.stderr)[-300:])
    if r1.returncode == 0 and r4.returncode == 0:
        j1 = norm_journal(os.path.join(out1, "journal.jsonl"), lib1, out1, dest1)
        j4 = norm_journal(os.path.join(out2, "journal.jsonl"), lib2, out2, dest2)
        check("wal: apply journal identical (N=1 vs N=4, time masked)", j1 == j4)
        check("wal: complete journal keeps no pending intentions",
              "pending" not in journal_actions(os.path.join(out1, "journal.jsonl"))
              and "pending" not in journal_actions(os.path.join(out2, "journal.jsonl")))
        check("wal: apply trees identical (N=1 vs N=4)",
              snap(dest1) and snap(dest1).keys() == snap(dest2).keys()
              and sorted(snap(dest1).values()) == sorted(snap(dest2).values()))
        u1 = run_undo([os.path.join(out1, "journal.jsonl"), "--jobs", "1", "--progress", "off"])
        u4 = run_undo([os.path.join(out2, "journal.jsonl"), "--jobs", "4", "--progress", "off"])
        check("wal: undo --jobs 1/4 run", u1.returncode == 0 and u4.returncode == 0)
        if u1.returncode == 0 and u4.returncode == 0:
            check("wal: undo journal identical (N=1 vs N=4, time masked)",
                  norm_journal(os.path.join(out1, "journal.jsonl"), lib1, out1, dest1)
                  == norm_journal(os.path.join(out2, "journal.jsonl"), lib2, out2, dest2))
            check("wal: undo restores the same tree (N=1 vs N=4)",
                  snap(lib1) == snap(lib2) and len(snap(lib1)) == 8, str(snap(lib1)))

    # kill --jobs 1 and N mid-run, then undo restores 100%
    for jobs, kn, wname in ((1, 1, "wal_k1"), (4, 2, "wal_k4")):
        lib, out, plan, dest = world(wname)
        before = snap(lib)
        jr = os.path.join(out, "journal.jsonl")
        prev = kill_env(kn)
        try:
            rk = run_apply([plan, "--disposition", "move", "--dest", dest, "--apply",
                            "--jobs", str(jobs), "--progress", "off"])
        finally:
            unkill_env(prev)
        check("wal: kill mid-run (jobs=%d) exits 1 via the os._exit seam" % jobs,
              rk.returncode == 1, str(rk.returncode))
        acts = journal_actions(jr) if os.path.exists(jr) else []
        check("wal: killed run journals intentions but no completions (jobs=%d)" % jobs,
              acts and "pending" in acts and "apply" not in acts, str(acts))
        torn = snap(lib)
        check("wal: killed run moved files without recording them (jobs=%d)" % jobs,
              torn != before, str(sorted(torn)))
        rr = run_apply([plan, "--disposition", "move", "--dest", dest, "--apply",
                        "--jobs", "1", "--progress", "off"])
        check("wal: re-run refuses until undo restores (jobs=%d)" % jobs,
              rr.returncode == 1 and "undo.py" in rr.stdout, (rr.stdout + rr.stderr)[-300:])
        check("wal: refused re-run changes nothing (jobs=%d)" % jobs,
              snap(lib) == torn, str(sorted(snap(lib))))
        ru = run_undo([jr, "--jobs", str(jobs), "--progress", "off"])
        check("wal: undo restores 100%% after the kill (jobs=%d)" % jobs,
              ru.returncode == 0 and snap(lib) == before,
              (ru.stdout + ru.stderr)[-300:] + str(sorted(snap(lib))))
        if ru.returncode == 0:
            rf = run_apply([plan, "--disposition", "move", "--dest", dest, "--apply",
                            "--jobs", "1", "--progress", "off"])
            check("wal: apply completes after undo (jobs=%d)" % jobs, rf.returncode == 0)
            if rf.returncode == 0:
                # untouched files' intentions stay (correctly) unresolved until
                # an apply covers them; the completed run compacts everything.
                check("wal: no unresolved intentions remain (jobs=%d)" % jobs,
                      not uncovered_here(jr))
            if rf.returncode == 0 and r1.returncode == 0:
                jf = norm_journal(jr, lib, out, dest)
                jr1 = norm_journal(os.path.join(out1, "journal.jsonl"), lib1, out1, dest1)
                # the kill/undo prefix stays (history); the final apply block matches a clean run
                naj = len([a for a in journal_actions(os.path.join(out1, "journal.jsonl")) if a == "apply"])
                check("wal: kill+undo+apply converges to a clean tail (jobs=%d)" % jobs,
                      [json.loads(l).get("action") for l in jf[-naj:]] == ["apply"] * naj
                      and jf[-naj:] == jr1[:naj], str(jf[-naj:]) + " vs " + str(jr1[:naj]))

    # #292: a unit that fails and rolls back cleanly must not leave an
    # unresolved intention in a complete journal. Unit-level (no ffmpeg):
    # a `pending` with no filesystem trace (target gone, source back, no tmp)
    # is resolved and compacted; a `pending` with evidence (torn target) stays.
    _base = tempfile.mkdtemp(prefix="wal-rollback-", dir=work)
    try:
        _src = os.path.join(_base, "src.jpg")
        with open(_src, "wb") as _fh:
            _fh.write(b"clean-rollback")
        _dst_clean = os.path.join(_base, "dst_clean.jpg")
        _dst_torn = os.path.join(_base, "dst_torn.jpg")
        with open(_dst_torn, "wb") as _fh:
            _fh.write(b"torn-target")
        _jr = os.path.join(_base, "journal.jsonl")
        _t = "2026-01-01T00:00:00"
        with open(_jr, "w", encoding="utf-8") as _fh:
            _fh.write(json.dumps({"action": "pending", "dir": "apply", "disposition": "move",
                                  "unit": "u0", "role": "still", "src": _src, "dst": _dst_clean,
                                  "sha256": "x", "size": 1, "time": _t}) + "\n")
            _fh.write(json.dumps({"action": "pending", "dir": "apply", "disposition": "move",
                                  "unit": "u0", "role": "still", "src": _src, "dst": _dst_torn,
                                  "sha256": "x", "size": 1, "time": _t}) + "\n")
        _dropped = ap.compact_covered_pendings(_jr)
        _recs = [json.loads(_l) for _l in open(_jr, encoding="utf-8") if _l.strip()]
        _dsts = [x.get("dst") for x in _recs if x.get("action") == "pending"]
        check("wal: rollback clean pending with no trace is compacted",
              _dst_clean not in _dsts and _dst_torn in _dsts and _dropped >= 1,
              str(_dsts))
        check("wal: rollback torn pending with evidence is kept",
              any(x.get("dst") == _dst_torn for x in ap.uncovered_pendings(_recs)),
              str(_dsts))
        check("wal: rollback no unresolved after a clean rollback",
              not [x for x in ap.uncovered_pendings(_recs) if x.get("dst") == _dst_clean],
              str(_dsts))
    finally:
        shutil.rmtree(_base, ignore_errors=True)


def sensitive_463_tests(work):
    """SENS-APPLY-ONLY-DECISION (#463): --only finds the `decision` column by
    name in any position (never falls back to every row when a decision column
    exists), keeps labels.csv working and the documented no-decision contract."""
    w = os.path.join(work, "s463")
    lib = os.path.join(w, "lib")
    put(lib, "a.jpg", b"s463-a")
    put(lib, "b.jpg", b"s463-b")
    plan_path = os.path.join(w, "plan.json")
    plan = mkplan(plan_path, lib, [("review", [("a.jpg", "image")], [], {}),
                                   ("review", [("b.jpg", "image")], [], {})])
    pa, pb = os.path.join(lib, "a.jpg"), os.path.join(lib, "b.jpg")

    def sel(name, header, rows):
        p = os.path.join(w, name)
        with open(p, "w", newline="", encoding="utf-8") as fh:
            wr = csv.writer(fh)
            wr.writerow(header)
            for r in rows:
                wr.writerow(r)
        return sorted(u["files"][0]["path"] for u in ap.select_units(plan, ["review"], p))

    check("s463: decision in the last column keeps the old behaviour",
          sel("dlast.csv", ["tier", "path", "decision (keep / sensitive)"],
              [["review", pa, "sensitive"], ["review", pb, "keep"]]) == [pa])
    check("s463: decision followed by an extra column selects only sensitive (no fail-open)",
          sel("dextra.csv", ["tier", "path", "decision (keep / sensitive)", "notes"],
              [["review", pa, "sensitive", "checked by hand"],
               ["review", pb, "keep", "not this one"]]) == [pa])
    check("s463: decision column before path/notes is still found by name",
          sel("dmiddle.csv", ["Decision", "notes", "path"],
              [["sensitive", "x", pa], ["keep", "y", pb]]) == [pa])
    check("s463: labels.csv label column keeps selecting only label==sensitive",
          sel("labels.csv", ["path", "label", "tier"],
              [[pa, "sensitive", "review"], [pb, "not_sensitive", "review"]]) == [pa])
    check("s463: CSV with neither decision nor label keeps the documented all-rows contract",
          sel("plain.csv", ["tier", "path"], [["review", pa], ["review", pb]]) == sorted([pa, pb]))

    csvp = os.path.join(w, "cli_extra.csv")
    with open(csvp, "w", newline="", encoding="utf-8") as fh:
        wr = csv.writer(fh)
        wr.writerow(["tier", "path", "decision (keep / sensitive)", "notes"])
        wr.writerow(["review", pa, "sensitive", "yes"])
        wr.writerow(["review", pb, "keep", "no"])
    r = run_apply([plan_path, "--disposition", "rename", "--only", csvp, "--dry-run"])
    check("s463: --only dry-run skips the keep row even with a trailing column",
          r.returncode == 0 and os.path.basename(pa) in r.stdout
          and os.path.basename(pb) not in r.stdout, (r.stdout + r.stderr)[-400:])


def sensitive_464_tests(work):
    """SENS-JOURNAL-TORN-LINE (#464): a truncated last journal line (kill
    mid-append) is skipped with a count-only warning; undo/apply/purge/mapping
    keep processing the complete records and compaction rewrites a clean journal."""
    def world(name):
        w = os.path.join(work, name)
        lib, out = os.path.join(w, "lib"), os.path.join(w, "out")
        os.makedirs(out)
        put(lib, "a.jpg", b"torn-a")
        put(lib, "b.jpg", b"torn-b")
        plan = os.path.join(out, "plan.json")
        mkplan(plan, lib, [("sensitive", [("a.jpg", "image")], [], {}),
                           ("sensitive", [("b.jpg", "image")], [], {})])
        return lib, out, plan, os.path.join(w, "dest")

    lib, out, plan, dest = world("s464_apply")
    before = snap(lib)
    jr = os.path.join(out, "journal.jsonl")
    r = run_apply([plan, "--disposition", "rename", "--apply", "--jobs", "1", "--progress", "off"])
    check("s464: setup applied the two files", r.returncode == 0 and snap(lib) != before,
          (r.stdout + r.stderr)[-300:])
    clean = open(jr, "rb").read()
    with open(jr, "ab") as fh:
        fh.write(b'{"action": "undo", "dst": "C:\\\\half')
    ru = run_undo([jr, "--dry-run"])
    check("s464: undo --dry-run skips the torn line and lists the complete records",
          ru.returncode == 0 and "Traceback" not in ru.stderr
          and "torn" in ru.stderr.lower() and "restore" in ru.stdout
          and "a.nsfw.jpg" in ru.stdout and "b.nsfw.jpg" in ru.stdout,
          (ru.stdout + ru.stderr)[-500:])
    ra = run_apply([plan, "--disposition", "rename", "--dry-run"])
    check("s464: apply --dry-run reads a journal with a torn line (no traceback)",
          ra.returncode == 0 and "Traceback" not in ra.stderr,
          (ra.stdout + ra.stderr)[-500:])
    try:
        ap.write_mapping(jr)
        map_ok = True
        with open(os.path.join(out, "mapping.csv"), encoding="utf-8") as fh:
            map_rows = fh.read().splitlines()
    except Exception as exc:  # noqa: BLE001
        map_ok, map_rows = False, [repr(exc)]
    check("s464: write_mapping generates mapping.csv despite the torn line",
          map_ok and len(map_rows) == 3 and map_rows[0].startswith("original_path"),
          str(map_rows[:2]))
    jclean = os.path.join(out, "clean.jsonl")
    with open(jclean, "wb") as fh:
        fh.write(clean)
    dropped = ap.compact_covered_pendings(jr)
    raw = open(jr, "rb").read()
    lines_ok = True
    try:
        for ln in raw.splitlines():
            if ln.strip():
                json.loads(ln.decode("utf-8"))
    except Exception:  # noqa: BLE001
        lines_ok = False
    check("s464: compaction drops the torn line and leaves a valid journal",
          lines_ok and dropped >= 1, "dropped=%r raw=%r" % (dropped, raw[-80:]))
    check("s464: recovery compaction equals the clean twin; clean compaction is byte-identical",
          raw == clean and ap.compact_covered_pendings(jclean) == 0
          and open(jclean, "rb").read() == clean,
          "raw=%r clean=%r" % (raw[-80:], clean[-80:]))

    lib, out, plan, dest = world("s464_purge")
    jr = os.path.join(out, "journal.jsonl")
    r = run_apply([plan, "--disposition", "quarantine", "--dest", dest, "--apply", "--progress", "off"])
    with open(jr, "ab") as fh:
        fh.write(b'{"action": "purge", "dst": "')
    rp = run_apply(["--purge-quarantine", "--journal", jr])
    check("s464: --purge-quarantine lists candidates from a journal with a torn line",
          r.returncode == 0 and rp.returncode == 2 and "Traceback" not in rp.stderr
          and "quarantined files" in rp.stdout and token_of(rp),
          (rp.stdout + rp.stderr)[-400:])

    lib, out, plan, dest = world("s464_pending")
    before = snap(lib)
    jr = os.path.join(out, "journal.jsonl")
    env = dict(os.environ, MEDIA_SENSITIVE_APPLY_KILL_AFTER="1")
    rk = sh([sys.executable, "-I", os.path.join(SCRIPTS, "apply.py"), plan,
             "--disposition", "rename", "--apply", "--jobs", "1", "--progress", "off"], env=env)
    with open(jr, "ab") as fh:
        fh.write(b'{"action": "undo", "dst": "/tmp/truncated')
    ru = run_undo([jr, "--jobs", "1", "--progress", "off"])
    check("s464: a complete pending before the torn line is still restored by undo",
          rk.returncode == 1 and ru.returncode == 0 and "Traceback" not in ru.stderr
          and snap(lib) == before,
          "rk=%s ru=%s out=%s lib=%s" % (rk.returncode, ru.returncode,
                                         (ru.stdout + ru.stderr)[-300:], sorted(snap(lib))))


def sensitive_465_tests(work):
    """SENS-SCAN-OVERLAP-ROOTS (#465): overlapping, repeated and aliased roots
    yield one capture unit per physical file, one uid, no temp/thumb race and
    no false apply target collision."""
    w = os.path.join(work, "s465")
    lib = os.path.join(w, "lib")
    img(os.path.join(lib, "pic.jpg"))
    img(os.path.join(lib, "sub", "other.jpg"))
    mock = write_json(os.path.join(w, "mock.json"), {"files": {
        "pic.jpg": {"det_core": 0.02, "second": 0.05},
        "other.jpg": {"det_core": 0.9, "second": 0.85},
    }})
    sub = os.path.join(lib, "sub")

    def run_case(name, roots, jobs="1"):
        out = os.path.join(w, name)
        r = scan(roots, out, mock, ["--min-age", "0", "--jobs", str(jobs), "--progress", "off"])
        return r, out

    r, out = run_case("overlap", [lib, sub])
    plan = plan_of(out) if r.returncode == 0 else {"units": [], "summary": {}}
    ufiles = sorted(os.path.relpath(f["path"], os.path.realpath(lib))
                    for u in plan["units"] for f in u["files"])
    uids = [u["id"] for u in plan["units"]]
    ulines = open(os.path.join(out, "units.jsonl"), encoding="utf-8").read().splitlines() \
        if r.returncode == 0 else []
    check("s465: overlapping roots scan 2 files as 2 units (not 3)",
          r.returncode == 0 and len(plan["units"]) == 2 and plan["summary"].get("units") == 2
          and ufiles == ["pic.jpg", os.path.join("sub", "other.jpg")],
          "rc=%s err=%s units=%r" % (r.returncode, r.stderr[-300:], ufiles))
    check("s465: units.jsonl has no duplicate unit for the overlapping file",
          len(ulines) == 3 and len(set(uids)) == 2, str(ulines[-2:]))

    rp = run_apply([os.path.join(out, "plan.json"), "--disposition", "rename",
                    "--tiers", "sensitive", "--dry-run"])
    check("s465: apply dry-run on the deduplicated plan does not refuse a false collision",
          rp.returncode == 0 and "also wanted by another unit" not in rp.stdout,
          (rp.stdout + rp.stderr)[-400:])

    r2, out2 = run_case("dup", [lib, lib])
    p2 = plan_of(out2) if r2.returncode == 0 else {"units": []}
    check("s465: repeated root ROOT ROOT still yields one unit per file",
          r2.returncode == 0 and len(p2["units"]) == 2,
          "rc=%s units=%d" % (r2.returncode, len(p2["units"])))

    link = os.path.join(w, "alias")
    try:
        os.symlink(lib, link, target_is_directory=True)
    except (OSError, NotImplementedError) as exc:
        print("skip s465 symlink alias (%r)" % (exc,))
    else:
        r3, out3 = run_case("alias_out", [lib, link])
        p3 = plan_of(out3) if r3.returncode == 0 else {"units": []}
        check("s465: symlinked root alias yields one unit per file",
              r3.returncode == 0 and len(p3["units"]) == 2,
              "rc=%s units=%d" % (r3.returncode, len(p3["units"])))

    views = {}
    ok_jobs = True
    for jobs in ("1", "2", "4"):
        rj, outj = run_case("jobs" + jobs, [lib, sub], jobs=jobs)
        if rj.returncode != 0:
            ok_jobs = False
            views[jobs] = "rc=%s %s" % (rj.returncode, rj.stderr[-200:])
            continue
        pj = plan_of(outj)
        views[jobs] = sorted((os.path.basename(u["files"][0]["path"]), u["tier"], u["id"])
                             for u in pj["units"])
    check("s465: --jobs 1/2/4 give the same 2 deduplicated verdicts (no temp/thumb race)",
          ok_jobs and views["1"] == views["2"] == views["4"] and len(views["1"]) == 2
          and len({v[2] for v in views["1"]}) == 2, str(views))


def main():
    work = tempfile.mkdtemp(prefix="ms-tests-")
    os.environ["XDG_CACHE_HOME"] = os.path.join(work, "xdg")  # P7: never the real user cache
    try:
        only = os.environ.get("MS_TESTS_ONLY")
        if only:
            fn = globals().get(only)
            if not callable(fn):
                print("unknown MS_TESTS_ONLY=%r" % only)
                return 2
            fn(work)
        else:
            run(work)
    finally:
        shutil.rmtree(work, ignore_errors=True)
    print("\n%d passed, %d failed" % (passed, len(failed)))
    if failed:
        print("failed: " + ", ".join(failed))
    return 1 if failed else 0


def abbrev_287_tests():
    # #287: an abbreviated flag exits 2, never expands to the real flag
    # (argparse allow_abbrev=False in apply.py; undo.py already rejects
    # unknown options). Parsing fails before any file is touched, so no
    # fixture is needed.
    cases = ((("apply.py", ["PLAN", "--disposition", "rename", "--appl"]),
              "unrecognized arguments"),
             (("apply.py", ["PLAN", "--purge-q", "--journal", "J",
                            "--ye", "--conf", "TOK"]),
              "unrecognized arguments"),
             ((("undo.py", ["JOURNAL", "--dry-r"])), "unknown option"))
    for (script, argv), marker in cases:
        p = sh([sys.executable, "-I", os.path.join(SCRIPTS, script)] + argv)
        out = p.stderr or p.stdout
        check("#287 %s %s is refused with exit 2" % (script, " ".join(argv)),
              p.returncode == 2 and marker in out,
              "rc=%d %s" % (p.returncode, out[-200:]))


def sec_r02_10_tests():
    """SEC-R02-10 (#497): native-Windows setup docs gate + pinned deps.

    Fail-before: SKILL/quickstarts listed the provisioning win-setup.ps1
    first with no ask-first gate, and win-setup.ps1 pip-installed numpy and
    tzdata unpinned. Now: -VerifyOnly is the first check, a non-VerifyOnly
    provisioning run requires an explicit user yes in both quickstarts and
    SKILL.md, and numpy/tzdata are pinned per Python minor (plus tzdata).
    """
    skill = open(os.path.join(ROOT, "skills", "media-sensitive", "SKILL.md"),
                 encoding="utf-8").read()
    ref_qs = open(os.path.join(ROOT, "skills", "media-sensitive", "references",
                               "quickstart-windows.md"), encoding="utf-8").read()
    root_qs = open(os.path.join(ROOT, "QUICKSTART-WINDOWS.md"), encoding="utf-8").read()
    ps1 = open(os.path.join(SCRIPTS, "win-setup.ps1"), encoding="utf-8-sig").read()

    check("sec497 SKILL.md requires -VerifyOnly first and an explicit yes before provisioning",
          "win-setup.ps1 -VerifyOnly" in skill
          and "ask the user" in skill.lower()
          and "explicit yes" in skill.lower()
          and "without `-VerifyOnly`" in skill,
          skill[skill.find("Native Windows without Git Bash"):][:400])
    for label, text in (("references/quickstart-windows.md", ref_qs),
                        ("QUICKSTART-WINDOWS.md", root_qs)):
        check("sec497 %s has the ask-first gate" % label,
              "Pergunte antes de provisionar" in text
              and "sim explícito" in text
              and "sem `-VerifyOnly`" in text,
              text[:400])
        cmd_lines = text.splitlines()
        verify_idx = next((i for i, l in enumerate(cmd_lines)
                           if "win-setup.ps1" in l and "-VerifyOnly" in l
                           and "powershell" in l), None)
        prov_idx = next((i for i, l in enumerate(cmd_lines)
                         if "win-setup.ps1" in l and "powershell" in l
                         and "-VerifyOnly" not in l and "-WithModels" not in l), None)
        check("sec497 %s lists -VerifyOnly before the provisioning command" % label,
              verify_idx is not None and prov_idx is not None and verify_idx < prov_idx,
              "verify=%r prov=%r" % (verify_idx, prov_idx))
    check("sec497 win-setup.ps1 pins numpy and tzdata per interpreter",
          "function Numpy-Pin" in ps1 and "function Tzdata-Pin" in ps1
          and '"numpy==$numpyPin"' in ps1
          and ('"tzdata==$tzdataPin"' in ps1 or '"tzdata==$tzPin"' in ps1
               or '"tzdata==$(Tzdata-Pin)"' in ps1),
          "Numpy-Pin=%r Tzdata-Pin=%r" % ("function Numpy-Pin" in ps1,
                                          "function Tzdata-Pin" in ps1))
    pip_lines = [l for l in ps1.splitlines() if "pip install" in l]
    check("sec497 no unpinned numpy/tzdata pip install remains",
          pip_lines and not any(re.search(r'pip install[^\n]*"(?:numpy|tzdata)"', l)
                                for l in pip_lines)
          and not any(re.search(r'"numpy"|"tzdata"', l) for l in pip_lines),
          repr(pip_lines))
    # the GPU rollback restore keeps the same pins
    check("sec497 GPU rollback restore uses the pinned numpy/tzdata specs",
          all(("numpy==" in l and ("tzdata==" in l or "Tzdata-Pin" in l))
              for l in pip_lines if "onnxruntime==$(Onnx-Pin" in l),
          repr([l for l in pip_lines if "onnxruntime==$(Onnx-Pin" in l]))


def run(work):
    th = tiers.thresholds()
    abbrev_287_tests()
    sec_r02_10_tests()

    # ---- tier rules ------------------------------------------------------------------
    ft = lambda core=0, second=None, body=0, cov=0: tiers.frame_tier(
        {"det_core": core, "det_body": body, "det_covered": cov, "second": second}, th)
    check("tier: both models agree -> sensitive", ft(0.7, 0.6) == "sensitive")
    check("tier: detector alone (strong, low second) -> safe (#177: second 0.1 < 0.30)",
          ft(0.7, 0.1) == "safe")
    check("tier: second opinion alone -> review (#46: second-led sensitives the detector misses)",
          ft(0.0, 0.9) == "review")
    check("tier: second opinion missing -> safe, never sensitive (#177)",
          ft(0.99, None) == "safe")
    check("tier: very strong detector + weak second -> sensitive", ft(0.9, 0.35) == "sensitive")
    check("tier: nothing -> safe", ft(0.05, 0.1) == "safe")
    check("tier: body region + corroborating second -> review; low second -> safe (#177)",
          ft(0, 0.9, body=0.9) == "review" and ft(0, 0.2, body=0.6) == "safe")
    check("tier: covered + second without detector support -> review (#46: lone second carries recall)",
          ft(0, 0.45, cov=0.6) == "review")
    check("tier: covered + second WITH detector support -> review",
          ft(0.7, 0.45, cov=0.6) == "review")
    check("tier: lone-second bar is exactly 0.30 (cut below, review at/above) (#46)",
          ft(0.0, 0.30) == "review" and ft(0.0, 0.2999) == "safe"
          and th["rev_second"] == 0.30)
    lax = tiers.thresholds(review_at=1.0)
    lax_ft = lambda core=0, second=None: tiers.frame_tier(
        {"det_core": core, "det_body": 0.0, "det_covered": 0.0, "second": second}, lax)
    check("tier: raising --review-at keeps the lone-second recall (second bars fixed, #238)",
          lax_ft(0.0, 0.3577) == "review" and lax_ft(0.7258, 0.4423) == "review"
          and lax_ft(0.0, 0.9983) == "review"
          and lax_ft(0.60, 0.35) == "review")
    check("tier: --review-at moves only detector bars, second bars stay calibrated (#238)",
          lax["rev_second"] == 0.30 and lax["rev_corr_second"] == 0.30
          and tiers.thresholds(review_at=0.2)["rev_second"] == 0.30
          and tiers.thresholds(review_at=0.2)["rev_corr_second"] == 0.30)
    strict, lenient = tiers.thresholds(0.4, 0.2), tiers.thresholds(0.8, 0.5)
    f = {"det_core": 0.5, "second": 0.5}
    check("tier: --sensitive-at/--review-at move the detector thresholds",
          tiers.frame_tier(f, strict) == "sensitive" and tiers.frame_tier(f, lenient) == "review")
    check("tier: --sensitive-at keeps the corroboration bar, never below the S-TIE2 cut (#238 P5)",
          tiers.thresholds(sensitive_at=0.5)["strong_second"] == 0.30
          and tiers.thresholds(sensitive_at=0.5)["sens_second"] == 0.50
          and tiers.frame_tier({"det_core": 0.71, "det_body": 0.0, "det_covered": 0.0,
                                "second": 0.26},
                               tiers.thresholds(sensitive_at=0.5)) == "safe"
          and tiers.frame_tier({"det_core": 0.71, "det_body": 0.0, "det_covered": 0.0,
                                "second": 0.30},
                               tiers.thresholds(sensitive_at=0.5)) == "sensitive"
          and tiers.thresholds(sensitive_at=0.5)["strong_second"] >= tiers.SECOND_CUT)
    mk = lambda tier, t, core=0.7: {"tier": tier, "t": t, "det_core": core}
    check("video: 1 weak hit frame -> review", tiers.unit_tier([mk("sensitive", 1), mk("safe", 2)], th, True)[0] == "review")
    check("video: 2 hit frames >= 1 s apart -> sensitive",
          tiers.unit_tier([mk("sensitive", 1), mk("sensitive", 2.5)], th, True)[0] == "sensitive")
    check("video: 2 hit frames < 1 s apart -> review",
          tiers.unit_tier([mk("sensitive", 1), mk("sensitive", 1.3)], th, True)[0] == "review")
    check("video: 1 very strong frame -> sensitive", tiers.unit_tier([mk("sensitive", 1, 0.9)], th, True)[0] == "sensitive")
    check("image: single hit stays sensitive", tiers.unit_tier([mk("sensitive", 0)], th, False)[0] == "sensitive")

    # ---- sampling --------------------------------------------------------------------
    even = fr.even_points(100.0, 20)
    check("sampling: 20 midpoints", len(even) == 20 and abs(even[0] - 2.5) < 1e-9 and abs(even[-1] - 97.5) < 1e-9)
    merged = fr.merge_sample_times(even, [2.6, 10.0, 10.2, 50.0], 100.0, window=0.5, after_cut=0.0)
    check("sampling: scene frames within 0.5 s of an instant are dropped, others kept once",
          sum(1 for t in merged if t not in even) == 2 and 10.0 in merged and 10.2 not in merged
          and 2.6 not in merged and 50.0 in merged)
    check("sampling: strobe clip is capped", len(fr.merge_sample_times(even, [i * 0.6 for i in range(1, 500)], 300.0,
                                                                          cap=60)) <= 20 + 60)

    # ---- dense sampling (S07) --------------------------------------------------------
    dt = fr.dense_times(10.0, 2.0)
    check("dense: 10 s at 2/s = 20 midpoints of 0.5 s slices",
          len(dt) == 20 and abs(dt[0] - 0.25) < 1e-9 and abs(dt[-1] - 9.75) < 1e-9)
    try:
        fr.dense_times(700.0, 1.0)
        capped = False
    except fr.DenseCapExceeded:
        capped = True
    check("dense: a grid over DENSE_CAP is refused, never silently truncated", capped)
    try:
        fr.dense_times(10.0, 0)
        bad_rate = False
    except ValueError:
        bad_rate = True
    check("dense: a non-positive rate is refused", bad_rate)

    # ---- scene probe failure on CPU (#294) ------------------------------------------------
    # A broken CPU decode must warn and record the miss (the plan keeps the
    # even-point grid, so silence would read as "no scene changes").
    _real_run294 = fr.run

    def _always_fail294(cmd, timeout=600):
        class _P:
            returncode = 1
            stdout = ""
            stderr = "I/O error"
        return _P()

    import io as _io294
    from contextlib import redirect_stderr as _rs294
    fr.run = _always_fail294
    try:
        buf294 = _io294.StringIO()
        with _rs294(buf294):
            cpu_plain = fr.scene_times(os.path.join(work, "nope.mp4"), 0.3)
        cpu_warn = buf294.getvalue()
    finally:
        fr.run = _real_run294
    check("scene: a failed CPU probe warns instead of returning [] in silence (#294)",
          cpu_plain == [] and "scene_detection_failed" in cpu_warn,
          "times=%r warn=%r" % (cpu_plain, cpu_warn[-200:]))
    fr.run = _always_fail294
    try:
        cpu_notes = []
        buf294b = _io294.StringIO()
        with _rs294(buf294b):
            try:
                cpu_noted = fr.scene_times(os.path.join(work, "nope.mp4"), 0.3, notes=cpu_notes)
                noted_ok = True
            except TypeError:
                cpu_noted, noted_ok = None, False
        cpu_warn2 = buf294b.getvalue()
    finally:
        fr.run = _real_run294
    check("scene: a failed CPU probe is recorded in notes for the plan (#294)",
          noted_ok and cpu_noted == [] and "scene_detection_failed" in cpu_warn2
          and any("scene" in n for n in cpu_notes),
          "times=%r warn=%r notes=%r" % (cpu_noted, cpu_warn2[-200:], cpu_notes))

    # ---- fixtures + scan -------------------------------------------------------------
    lib = os.path.join(work, "lib")
    img(os.path.join(lib, "a_agree.jpg"))
    img(os.path.join(lib, "b_detonly.jpg"))
    img(os.path.join(lib, "c_secondonly.jpg"))
    img(os.path.join(lib, "d_nosecond.jpg"), "color=c=blue:size=160x120")
    img(os.path.join(lib, "e_clean.jpg"), "color=c=green:size=160x120")
    img(os.path.join(lib, "live", "IMG_0001.jpg"))
    vid(os.path.join(lib, "live", "IMG_0001.mov"), 2)
    with open(os.path.join(lib, "live", "IMG_0001.xmp"), "w") as fh:
        fh.write("<x/>")
    old(os.path.join(lib, "live", "IMG_0001.xmp"))
    vid(os.path.join(lib, "v_weak.mp4"), 3)
    vid(os.path.join(lib, "v_two.mp4"), 3)
    vid(os.path.join(lib, "v_close.mp4"), 3)
    # static colour clip: no scene cuts, so a dense scan yields exactly the dense grid
    r = sh(FF + ["-f", "lavfi", "-i", "color=c=red:size=96x64:rate=5:duration=4",
                 "-c:v", "libx264", "-pix_fmt", "yuv420p", os.path.join(lib, "v_static.mp4")])
    assert r.returncode == 0, r.stderr
    old(os.path.join(lib, "v_static.mp4"))
    multi = os.path.join(lib, "v_scenes.mp4")  # 30 s, two hard cuts at 12 s and 24 s
    if True:
        r = sh(FF + ["-filter_complex", "color=c=red:s=96x64:r=5:d=12[a];color=c=blue:s=96x64:r=5:d=12[b];"
                     "color=c=yellow:s=96x64:r=5:d=6[c];[a][b][c]concat=n=3:v=1:a=0[o]", "-map", "[o]",
                     "-c:v", "libx264", "-pix_fmt", "yuv420p", multi])
        assert r.returncode == 0, r.stderr
        old(multi)
    open(os.path.join(lib, "notes.txt"), "w").write("not media")
    os.makedirs(os.path.join(lib, "Old.photoslibrary", "originals"))
    img(os.path.join(lib, "Old.photoslibrary", "originals", "p.jpg"))
    young = os.path.join(lib, "young.jpg")
    img(young)
    os.utime(young, None)  # modified just now

    mock = write_json(os.path.join(work, "mock.json"), {"files": {
        "a_agree.jpg": {"det_core": 0.8, "second": 0.7},
        "b_detonly.jpg": {"det_core": 0.8, "second": 0.1},
        "c_secondonly.jpg": {"det_core": 0.0, "second": 0.9},
        "d_nosecond.jpg": {"det_core": 0.95},
        "e_clean.jpg": {"det_core": 0.02, "second": 0.05},
        "IMG_0001.jpg": {"det_core": 0.1, "second": 0.1},
        "IMG_0001.mov": {"default": {}, "frames": {"4": {"det_core": 0.7, "second": 0.6}}},
        "v_weak.mp4": {"default": {}, "frames": {"3": {"det_core": 0.7, "second": 0.6}}},
        "v_two.mp4": {"default": {}, "frames": {"3": {"det_core": 0.7, "second": 0.6},
                                                 "10": {"det_core": 0.7, "second": 0.6}}},
        "v_close.mp4": {"default": {}, "frames": {"3": {"det_core": 0.7, "second": 0.6},
                                                   "5": {"det_core": 0.7, "second": 0.6}}},
        "v_scenes.mp4": {"default": {"det_core": 0.01, "second": 0.01}},
        "v_static.mp4": {"default": {"det_core": 0.01, "second": 0.01}},
    }})
    before = tree(lib)
    out1 = os.path.join(work, "out1")
    r = scan([lib], out1, mock, ["--min-age", "10"])
    check("scan runs with the mock backend", r.returncode == 0, r.stderr[-300:])
    plan = plan_of(out1)
    check("scan: both models agree -> sensitive", tier_of(plan, "a_agree.jpg") == "sensitive")
    check("scan: detector alone (low second) -> safe (#177)", tier_of(plan, "b_detonly.jpg") == "safe")
    check("scan: second opinion alone -> review (#46: lone second carries recall)", tier_of(plan, "c_secondonly.jpg") == "review")
    check("scan: second opinion missing for the file -> safe, not sensitive (#177)", tier_of(plan, "d_nosecond.jpg") == "safe")
    check("scan: clean image -> safe", tier_of(plan, "e_clean.jpg") == "safe")
    check("video: 1 weak hit frame -> review", tier_of(plan, "v_weak.mp4") == "review")
    check("video: 2 hit frames -> sensitive", tier_of(plan, "v_two.mp4") == "sensitive")
    check("video: 2 hit frames < 1 s apart -> review", tier_of(plan, "v_close.mp4") == "review")
    live = [u for u in plan["units"] if any(f["path"].endswith("IMG_0001.jpg") for f in u["files"])]
    check("Live Photo: still + video + sidecar form ONE unit",
          len(live) == 1 and len(live[0]["files"]) == 2 and len(live[0]["sidecars"]) == 1)
    check("Live Photo: unit takes the most severe member tier (one weak video frame -> review)",
          live and live[0]["tier"] == "review")
    sc = [u for u in plan["units"] if u["files"][0]["path"].endswith("v_scenes.mp4")][0]
    ts = [f["t"] for f in sc["frames"]]
    even30 = fr.even_points(30.0, 20)
    extra = [t for t in ts if all(abs(t - e) > 1e-3 for e in even30)]
    check("sampling: video has 20 even points + the 2 scene frames, sorted",
          len(ts) == 22 and ts == sorted(ts) and len(extra) == 2, "n=%d extra=%s" % (len(ts), extra))
    check("sampling: scene frames sit just after the cuts (12 s, 24 s)",
          len(extra) == 2 and abs(extra[0] - 12.08) < 0.3 and abs(extra[1] - 24.08) < 0.3, str(extra))

    # ---- dense mode scan (S07) --------------------------------------------------------
    outd = os.path.join(work, "out_dense")
    r = scan([lib], outd, mock, ["--min-age", "10", "--dense", "2"])
    check("scan --dense 2 runs", r.returncode == 0, r.stderr[-300:])
    if r.returncode == 0:
        pd = plan_of(outd)
        check("scan --dense records the rate in the plan settings", pd["settings"].get("dense_rate") == 2.0)
        st = [u for u in pd["units"] if u["files"][0]["path"].endswith("v_static.mp4")][0]
        ts = [frow["t"] for frow in st["frames"]]
        check("scan --dense: static 4 s clip at 2/s yields exactly the 8-point grid",
              st["n_frames"] == 8 and len(ts) == 8 and abs(ts[0] - 0.25) < 1e-3
              and abs(ts[-1] - 3.75) < 1e-3
              and all(abs(b - a - 0.5) < 1e-3 for a, b in zip(ts, ts[1:])), str(ts))
        sc = [u for u in pd["units"] if u["files"][0]["path"].endswith("v_scenes.mp4")][0]
        grid = fr.dense_times(30.0, 2.0)
        got = sorted(frow["t"] for frow in sc["frames"])
        check("scan --dense: scene cuts are still merged on top of the dense grid",
              all(any(abs(t - g) < 1e-3 for t in got) for g in grid) and len(got) >= len(grid),
              "n=%d" % len(got))
        check("scan --dense leaves the scanned tree untouched", tree(lib) == before)
    r = scan([lib], os.path.join(work, "out_dense_bad"), mock, ["--min-age", "10", "--dense", "0"])
    check("scan --dense 0 is refused", r.returncode != 0, r.stderr[-200:] + r.stdout[-200:])
    skipped = {os.path.basename(s["path"]): s["reason"] for s in plan["skipped"]}
    check("young file (< --min-age) skipped", "young.jpg" in skipped and "modified less" in skipped["young.jpg"])
    check("*.photoslibrary content skipped", not any("photoslibrary" in u["files"][0]["path"] for u in plan["units"])
          and any("Photos library" in s["reason"] for s in plan["skipped"]))
    check("scan never writes inside the scanned root", tree(lib) == before)

    # thumbnails
    t_img = [u for u in plan["units"] if u["files"][0]["path"].endswith("a_agree.jpg")][0]
    thumb = os.path.join(out1, t_img["thumb"] or "missing")
    check("blurred thumbnail exists for flagged files", os.path.isfile(thumb))
    check("no thumbnail for safe files", [u for u in plan["units"] if u["tier"] == "safe" and u["thumb"]] == [])
    if os.path.isfile(thumb):
        out_nb = os.path.join(work, "out_noblur")
        r2 = scan([lib], out_nb, mock, ["--no-blur"])
        thumb_nb = os.path.join(out_nb, plan_of(out_nb)["units"][0]["thumb"])
        check("--no-blur prints a warning", "NOT be blurred" in r2.stderr)
        check("blurred thumbnail differs from the unblurred one and has far less detail",
              hashlib.sha256(open(thumb, "rb").read()).digest() != hashlib.sha256(open(thumb_nb, "rb").read()).digest()
              and gradient(thumb) < 0.6 * gradient(thumb_nb), "%s vs %s" % (gradient(thumb), gradient(thumb_nb)))
        check("--no-blur report carries a visible warning", "NOT blurred" in open(os.path.join(out_nb, "report.html")).read())
    html_text = open(os.path.join(out1, "report.html"), encoding="utf-8").read()
    check("report.html lists flagged files and uses relative blurred thumbs", "thumbs/" in html_text and "a_agree.jpg" in html_text)
    with open(os.path.join(out1, "review.csv"), newline="", encoding="utf-8") as fh:
        rows = list(csv.reader(fh))
    check("review.csv holds only `review` units (+ decision column)",
          rows[0][-1].startswith("decision") and all(r[0] == "review" for r in rows[1:]) and len(rows) > 1)
    check("summary.txt and report.csv written", os.path.getsize(os.path.join(out1, "summary.txt")) > 0
          and os.path.isfile(os.path.join(out1, "report.csv")))

    # ---- S05: interpreter re-exec + temp-frame cleanup + privacy/ethics pins ----------
    r = scan([lib], os.path.join(work, "o_reexec_same"), mock,
             env={"MEDIA_SENSITIVE_PYTHON": sys.executable})
    check("S05 reexec: MEDIA_SENSITIVE_PYTHON=this interpreter is a no-op, scan runs",
          r.returncode == 0 and os.path.isfile(os.path.join(work, "o_reexec_same", "plan.json")),
          r.stderr[-300:])
    r = scan([lib], os.path.join(work, "o_reexec_mockbypass"), mock,
             env={"MEDIA_SENSITIVE_PYTHON": os.path.join(work, "no-such-python")})
    check("S05 reexec: --mock bypasses the interpreter switch (tests need no venv)",
          r.returncode == 0 and os.path.isfile(os.path.join(work, "o_reexec_mockbypass", "plan.json")),
          r.stderr[-300:])
    bad = os.path.join(work, "no-such-python")
    r = scan([lib], os.path.join(work, "o_reexec_bad"), None,
             ["--models-dir", os.path.join(work, "o_reexec_bad_models"),
              "--min-age", "10"],
             env={"MEDIA_SENSITIVE_PYTHON": bad})
    check("S05 reexec: bad MEDIA_SENSITIVE_PYTHON fails cleanly (exit 3, names the variable, no traceback)",
          r.returncode == 3 and "MEDIA_SENSITIVE_PYTHON" in r.stderr and "Traceback" not in r.stderr,
          "rc=%d err=%s" % (r.returncode, r.stderr[-300:]))
    if os.name == "nt":
        print("skip S05 reexec shim test (POSIX shell-shim interception only)")
    else:
        shim = os.path.join(work, "shim-python")
        marker = os.path.join(work, "shim-marker")
        with open(shim, "w") as fh:
            fh.write("#!/bin/sh\necho switched >> %s\nexec %s \"$@\"\n" % (marker, sys.executable))
        os.chmod(shim, 0o755)
        r = scan([lib], os.path.join(work, "o_reexec_shim"),
                 extra=["--models-dir", os.path.join(work, "o_reexec_shim_models"),
                        "--min-age", "10"],
                 env={"MEDIA_SENSITIVE_PYTHON": shim})
        check("S05 reexec: the switch really happens (shim interpreter is invoked, no loop)",
              os.path.isfile(marker) and r.returncode == 3 and "check_prereqs.sh" in r.stderr,
              "rc=%d err=%s" % (r.returncode, r.stderr[-300:]))
    tmp = tempfile.mkdtemp(prefix="ms-tmpcheck-")
    try:
        r = scan([lib], os.path.join(work, "o_tmp"), mock,
                 ["--min-age", "10"], env={"TMPDIR": tmp})
        left = []
        for d, dirs, files in os.walk(tmp):
            for n in dirs + files:
                if n.startswith("media-sensitive-") or n.endswith(".png"):
                    left.append(os.path.join(d, n))
        check("S05 temp frames deleted: no media-sensitive-* dirs or stray PNGs left in TMPDIR",
              r.returncode == 0 and left == [], "left=%s" % left)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    import re as _re
    shareable = {}
    for fn in ("report.csv", "review.csv", "summary.txt", "report.html"):
        with open(os.path.join(out1, fn), encoding="utf-8") as fh:
            shareable[fn] = fh.read()
    raw_labels = ("EXPOSED", "_COVERED", "FACE_", "GENITALIA", "BUTTOCKS", "ANUS", "ARMPITS", "BELLY")
    check("S05 privacy (NudeNet loop): no raw detector class names in shareable outputs "
          "(coarse evidence labels only)",
          not any(tok in txt for txt in shareable.values() for tok in raw_labels),
          str([fn for fn, txt in shareable.items()
               if any(tok in txt for tok in raw_labels)]))
    check("S05 privacy (P12): summary.txt names no scanned file (counts only, safe to paste)",
          not any(base in shareable["summary.txt"]
                  for base in ("a_agree.jpg", "b_detonly.jpg", "v_two.mp4", "IMG_0001")),
          shareable["summary.txt"][-300:])
    all_out = shareable.copy()
    with open(os.path.join(out1, "plan.json"), encoding="utf-8") as fh:
        all_out["plan.json"] = fh.read()
    # "age" as a standalone word (min_age_min-style keys do not count).
    check("S05 ethics: no age estimation anywhere in the scan outputs",
          not any(_re.search(r"(?<![A-Za-z0-9_])age(?![A-Za-z0-9_])", txt, _re.IGNORECASE)
                  for txt in all_out.values()),
          str([fn for fn, txt in all_out.items()
               if _re.search(r"(?<![A-Za-z0-9_])age(?![A-Za-z0-9_])", txt, _re.IGNORECASE)]))

    # determinism
    out2 = os.path.join(work, "out2")
    scan([lib], out2, mock, ["--min-age", "10"])
    check("plan.json is deterministic",
          open(os.path.join(out1, "plan.json"), "rb").read() == open(os.path.join(out2, "plan.json"), "rb").read())

    # ---- X03 shared cache + whole-unit skip ------------------------------------------
    # NOTE (#238): the exclusion runs first and never reads fresh files
    # (fail-closed): a fresh P.jpg holds back its stem sibling P.mp4 here,
    # so both land in `skipped` with a min-age-flavoured reason. The X03 gate
    # below then sees the whole pair waiting - same verdict, earlier cause.
    cc = os.path.join(work, "shared.sqlite3")
    r1 = scan([lib], os.path.join(work, "outc1"), mock, ["--min-age", "10", "--cache", cc])
    check("X03: scan accepts --cache", r1.returncode == 0, r1.stderr[-300:])
    r = scan([lib], os.path.join(work, "outc2"), mock, ["--min-age", "10", "--cache", cc])
    c1 = open(os.path.join(work, "outc1/plan.json"), "rb").read()
    c2 = open(os.path.join(work, "outc2/plan.json"), "rb").read()
    check("X03: cached second scan plans identically", r.returncode == 0 and c1 == c2)
    check("X03: second scan re-hashes 0 files",
          " 0 hits" in r1.stderr and " 0 misses" in r.stderr, r.stderr[-300:])
    pair = os.path.join(lib, "pair")
    vid(os.path.join(pair, "P.mp4"), 2)  # vid() ages the file: settled
    img(os.path.join(pair, "P.jpg"))     # img() ages too: touch it back to now
    os.utime(os.path.join(pair, "P.jpg"), None)
    r = scan([lib], os.path.join(work, "outc3"), mock, ["--min-age", "10", "--cache", cc])
    plan3 = plan_of(os.path.join(work, "outc3"))
    in_units = [os.path.basename(f["path"]) for u in plan3["units"] for f in u["files"]]
    skipped3 = {os.path.basename(s["path"]): s["reason"] for s in plan3["skipped"]}
    check("X03: young still holds back the whole pair (video not scanned)",
          r.returncode == 0 and "P.mp4" not in in_units and "P.jpg" not in in_units
          and "P.mp4" in skipped3 and "P.jpg" in skipped3
          and ("P.jpg" in skipped3["P.mp4"] or "modified less" in skipped3["P.mp4"]),
          str(sorted(skipped3.items())))
    # the same verdict with the cache disabled: the gate is behavioural, not cache-made
    r = scan([lib], os.path.join(work, "outc4"), mock, ["--min-age", "10", "--cache", ""])
    plan4 = plan_of(os.path.join(work, "outc4"))
    in_units4 = [os.path.basename(f["path"]) for u in plan4["units"] for f in u["files"]]
    skipped4 = {os.path.basename(s["path"]): s["reason"] for s in plan4["skipped"]}
    check("X03: whole-unit wait with the cache disabled",
          r.returncode == 0 and "P.mp4" not in in_units4 and "P.jpg" not in in_units4
          and "modified less" in skipped4.get("P.mp4", "")
          and "modified less" in skipped4.get("P.jpg", ""), str(sorted(skipped4.items())))

    # refusals
    r = scan([os.path.join(lib, "Old.photoslibrary")], os.path.join(work, "o3"), mock)
    check("refuses a *.photoslibrary root", r.returncode != 0 and "Photos library" in (r.stderr + r.stdout))
    r = scan([lib], os.path.join(lib, "out_inside"), mock)
    check("refuses --out inside a scanned root", r.returncode != 0 and not os.path.exists(os.path.join(lib, "out_inside")))
    r = scan([lib], os.path.join(work, "o4"), None, ["--models-dir", os.path.join(work, "no-models")])
    check("without models/onnxruntime: exits 3 with the doctor command, scans nothing",
          r.returncode == 3 and "check_prereqs.sh" in r.stderr and "fetch_models.py" in r.stderr
          and "python3 -I" in r.stderr
          and not os.path.exists(os.path.join(work, "o4", "plan.json")))
    r = scan([lib], os.path.join(work, "o5"), mock, ["--no-second-opinion"])
    check("--no-second-opinion: nothing can be sensitive",
          r.returncode == 0 and all(u["tier"] != "sensitive" for u in plan_of(os.path.join(work, "o5"))["units"]))
    nm = write_json(os.path.join(work, "mock_nosec.json"), {"second_opinion": False, "files": {
        "a_agree.jpg": {"det_core": 0.99, "second": 0.99}}})
    scan([lib], os.path.join(work, "o6"), nm)
    check("second opinion unavailable -> safe, never sensitive (#177)", tier_of(plan_of(os.path.join(work, "o6")), "a_agree.jpg") == "safe")
    g5_exclude_list(work)
    repair_backup_575_tests(work)
    g5_unit_holdback(work)
    progress_tests(work)
    jobs_tests(work)
    gpu_provider_tests(work)
    gpumem_tests(work)
    cuda_runtime_tests(work)
    cuda_dll_600_tests(work)
    spawn_perf_601_tests(work)
    s_perf_215_tests(work)
    resume_tests(work)
    cache_identity_tests(work)
    resume_exif_cache_tests(work)
    par2_tests(work)
    wal_tests(work)
    sensitive_463_tests(work)
    sensitive_464_tests(work)
    sensitive_465_tests(work)

    # ---- fetch_models ------------------------------------------------------------------
    blob = os.path.join(work, "fake.onnx")
    open(blob, "wb").write(b"tiny fake model" * 10)
    good = hashlib.sha256(open(blob, "rb").read()).hexdigest()
    size = os.path.getsize(blob)
    from pathlib import Path
    uri = Path(blob).as_uri()  # file:///C:/... on Windows (a bare "file://" + backslashes is no URI)

    def manifest(sha, status="ready", sz=size, urls=None):
        return write_json(os.path.join(work, "m.json"), {"models": [{
            "name": "fake", "role": "detector", "default": True, "status": status, "filename": "fake.onnx",
            "urls": [uri] if urls is None else urls, "sha256": sha, "size": sz, "licence": "TEST", "disclosure": "test"}]})
    fetch = lambda m, d, *x: sh([sys.executable, "-I", os.path.join(SCRIPTS, "fetch_models.py"), "--manifest", m,
                                 "--models-dir", d] + list(x))
    d1 = os.path.join(work, "cache1")
    r = fetch(manifest("0" * 64), d1, "--yes")
    check("fetch: SHA-256 mismatch is refused and nothing is left in the cache",
          r.returncode == 1 and "mismatch" in r.stdout and not os.path.exists(os.path.join(d1, "fake", "fake.onnx"))
          and not os.path.exists(os.path.join(d1, "fake", "fake.onnx.part")))
    r = fetch(manifest(None), d1, "--yes")
    check("fetch: entry without a published hash is refused", r.returncode == 1 and "REFUSED" in r.stdout
          and not os.path.exists(os.path.join(d1, "fake", "fake.onnx")))
    r = fetch(manifest(None, sz=None), d1, "--yes", "--allow-unpinned")
    check("fetch: --allow-unpinned downloads with a warning", r.returncode == 0 and "WITHOUT integrity" in r.stderr)
    shutil.rmtree(d1)
    r = fetch(manifest(good, status="planned"), d1, "--yes")
    check("fetch: planned entries are refused", r.returncode == 1 and "REFUSED" in r.stdout)
    r = fetch(manifest(good), d1)
    check("fetch: without --yes and without a terminal nothing is downloaded", r.returncode == 1 and not os.path.exists(d1))
    r = fetch(manifest(good), d1, "--yes", "--offline")
    check("fetch: --offline never downloads", r.returncode == 1 and not os.path.exists(os.path.join(d1, "fake")))
    r = fetch(manifest(good), d1, "--yes")
    check("fetch: pinned file downloads and verifies; licence shown first",
          r.returncode == 0 and "licence: TEST" in r.stdout and os.path.isfile(os.path.join(d1, "fake", "fake.onnx")))
    check("fetch: cached file passes --offline verification", fetch(manifest(good), d1, "--offline").returncode == 0)
    with open(os.path.join(d1, "fake", "fake.onnx"), "ab") as fh:
        fh.write(b"x")
    check("fetch: tampered cache file is detected", fetch(manifest(good), d1, "--verify").returncode == 1)
    check("fetch: https only (no http)", "refusing URL scheme" in str(
        subprocess.run([sys.executable, "-I", "-c", "import sys; sys.path.insert(0, %r); import fetch_models as f; "
                        "f.download('http://example.invalid/x', %r, None)" % (SCRIPTS, os.path.join(work, "x")),
                        ], capture_output=True, text=True).stderr))
    mj = fm.load_manifest()
    nn = [m for m in mj if m["name"] == "nudenet-320n"][0]
    check("models.json: NudeNet 320n pinned with the researched hash and AGPL disclosure",
          nn["sha256"] == "c15d8273adad2d0a92f014cc69ab2d6c311a06777a55545f2c4eb46f51911f0f"
          and "AGPL" in nn["licence"] and nn["size"] == 12150158)
    check("models.json: every default entry is pinned or explicitly null", all(
        (m["sha256"] is None) or len(m["sha256"]) == 64 for m in mj))
    mj_urls = [u for m in mj for u in m.get("urls", [])]
    check("models.json: HF URLs pin a commit revision, not the moving main ref (#294)",
          any("huggingface.co" in u for u in mj_urls)
          and not any("/resolve/main/" in u for u in mj_urls),
          str(mj_urls))
    env = dict(os.environ, XDG_CACHE_HOME=os.path.join(work, "xdg"))
    p = subprocess.run([sys.executable, "-I", "-c", "import sys; sys.path.insert(0, %r); import fetch_models as f; "
                        "print(f.default_models_dir())" % SCRIPTS], capture_output=True, text=True, env=env)
    check("cache dir honours XDG_CACHE_HOME", p.stdout.strip() == os.path.join(work, "xdg", "media-sensitive", "models"))

    # ---- numpy / real model (skip gracefully) ----------------------------------------------
    try:
        import numpy as np
        import classify
        out = np.zeros((1, 22, 5), dtype=np.float32)
        for k, (cx, cy, w, h, cls, sc) in enumerate([(50, 50, 20, 20, 4, 0.9), (52, 50, 20, 20, 4, 0.8),
                                                      (200, 200, 30, 30, 1, 0.99), (150, 80, 20, 20, 2, 0.6)]):
            out[0, :4, k] = [cx, cy, w, h]
            out[0, 4 + cls, k] = sc
        best = classify.decode_yolo(out)
        res = classify.summarize(best)
        check("decode: NMS merges overlapping boxes, keeps best score per class",
              abs(best.get("FEMALE_GENITALIA_EXPOSED", 0) - 0.9) < 1e-6 and len(best) == 3)
        check("decode: FACE_* never reaches the summary", res["top"] != "FACE_FEMALE" and abs(res["det_core"] - 0.9) < 1e-6
              and abs(res["det_body"] - 0.6) < 1e-6)
    except ImportError:
        print("skip numpy decode test (numpy not installed)")
    try:
        import onnxruntime  # noqa: F401
        import numpy  # noqa: F401
        import classify
        classify.RealBackend(fm.default_models_dir())
        have = True
    except Exception:
        have = False
    if have:
        o7 = os.path.join(work, "o7")
        r = sh([sys.executable, "-I", os.path.join(SCRIPTS, "scan.py"), lib, "--out", o7])
        check("real models: scan runs on synthetic files without flagging them sensitive",
              r.returncode == 0 and all(u["tier"] != "sensitive" for u in plan_of(o7)["units"]), r.stderr[-300:])
    else:
        print("skip real-model test (onnxruntime or verified weights absent)")

    apply_tests(work)
    unicode_console_tests(work)
    undo_tmp_ownership_tests(work)
    takeout_index_tests(work)
    sec_r02_tests(work)
    date_tests(work)
    exclusion_tests(work)
    declutter_skip_tests(work)
    grouping_tests(work)
    placeholder_noread_tests(work)
    win_placeholder_noread_tests(work)
    takeout_sidecar_tests(work)
    tie_break_tests(work)
    rollback_guard_tests(work)
    review_app_tests(work)
    s_label2_tests(work)
    review_ui_smoke_tests(work)
    s05_rule8_tests(work)
    s_tie_141_tests()
    s_tie2_177_tests()
    s04_46_tests()
    s04_heldout_242_tests()
    incr = subprocess.run([sys.executable, "-I", os.path.join(ROOT, "tests", "test_incremental.py")],
                          capture_output=True, text=True)
    print(incr.stdout, end="")
    check("incremental scan (test_incremental.py)", incr.returncode == 0, incr.stderr[-500:])
    storage = subprocess.run([sys.executable, "-I", os.path.join(ROOT, "tests", "test_storage.py")],
                             capture_output=True, text=True)
    print(storage.stdout, end="")
    check("storage move/preflight (test_storage.py)", storage.returncode == 0, storage.stderr[-500:])
    trash = subprocess.run([sys.executable, "-I", os.path.join(ROOT, "tests", "test_takeout_trash.py")],
                           capture_output=True, text=True)
    print(trash.stdout, end="")
    sysdirs = subprocess.run([sys.executable, "-I",
                              os.path.join(ROOT, "tests", "test_system_dirs.py")],
                             capture_output=True, text=True)
    print(sysdirs.stdout, end="")
    check("System dirs (#646, test_system_dirs.py)", sysdirs.returncode == 0,
          sysdirs.stderr[-500:])
    check("Takeout trash scope (#577, test_takeout_trash.py)", trash.returncode == 0,
          trash.stderr[-500:])
    for _fname, _label in (("test_vit_gpu_609.py", "SENS-VIT-GPU (#609, test_vit_gpu_609.py)"),
                           ("test_early_exit_610.py", "SENS-EARLY-EXIT (#610, test_early_exit_610.py)"),
                           ("test_eval_611.py", "SENS-REVIEW-RATE (#611, test_eval_611.py)"),
                           ("test_bakeoff_612.py", "SENS-BAKEOFF (#612, test_bakeoff_612.py)"),
                           ("test_learn_review_613.py",
                            "SENS-LEARN-REVIEW (#613, test_learn_review_613.py)"),
                           ("test_temp_leftovers_628.py",
                            "SENS-TEMP-LEFTOVERS (#628, test_temp_leftovers_628.py)"),
                           ("test_tiebreak_621_623.py",
                            "SENS-TIEBREAK-MARQO (#621 #623, test_tiebreak_621_623.py)"),
                           ("test_models_624_625.py",
                            "SENS-MODEL-OWENELLIOTT+FALCONSAI (#624 #625, "
                            "test_models_624_625.py)"),
                           ("test_models_626.py",
                            "SENS-MODEL-GRADED (#626, test_models_626.py)")):
        _proc = subprocess.run([sys.executable, "-I", os.path.join(ROOT, "tests", _fname)],
                               capture_output=True, text=True)
        print(_proc.stdout, end="")
        if _proc.returncode != 0 and _proc.stderr:
            print(_proc.stderr, end="")
        check(_label, _proc.returncode == 0, (_proc.stderr or _proc.stdout)[-500:])


# ---- S-TIE recalibration on user labels (issue #141) -----------------------------------------
def s_tie_141_tests():
    """9 anonymized user-labelled cases (model scores only, no images).

    Official user verdicts: 2 sensitive + 7 keep (at most shirtless, no nudity).
    Fails on the pre-#141 tiers: the 7 keep cases landed `review` there
    (behaviour gap - fail-before run showed 7 FAIL).
    Since S04 (#46) the 4 second-only-high keeps (R1/R2/R6/R7) route to `review`
    again: the 114-point ROC shows the same pattern also holds owner-labelled
    sensitives the detector misses, so no threshold separates them and a human
    decides. The 3 low-second keeps (R3/R4/R5) stay `safe` under the #177 cut,
    and the 2 stay `sensitive`.
    """
    with open(os.path.join(ROOT, "tests", "fixtures", "s-tie-141.json"), encoding="utf-8") as fh:
        fx = json.load(fh)
    th = tiers.thresholds()
    for c in fx["cases"]:
        if c["kind"] == "image":
            got = tiers.frame_tier({"det_core": c["det_core"], "det_body": c["det_body"],
                                    "det_covered": c["det_covered"], "second": c["second"]}, th)
        else:
            frames = []
            for f in c["frames"]:
                row = dict(f)
                row["tier"] = tiers.frame_tier(f, th)
                frames.append(row)
            got, _ = tiers.unit_tier(frames, th, True)
        want = "sensitive" if c["label"] == "sensitive" else "safe"
        if c["label"] == "keep" and c["id"] in ("R1", "R2", "R6", "R7"):
            # second-only-high keeps: ambiguous pattern since #46 (same scores
            # hold owner-labelled sensitives in the 114-point sample), so review
            want = "review"
        check("s-tie-141: %s [user=%s] -> %s" % (c["id"], c["label"], want),
              got == want, "got %s (%s)" % (got, (c.get("pattern") or c.get("why", ""))[:60]))
    # boundaries of the bars: the highest user FP sits below rev_det and is
    # safe, and since #177 the rev_det bar alone no longer flags either - a
    # corroborating second opinion (>= 0.30) is required; a corroborated
    # moderate pair stays review.
    check("s-tie-141: highest user FP (0.62/0.04) is safe, the rev_det bar (0.65) needs a second >= 0.30 (#177)",
          tiers.frame_tier({"det_core": 0.62, "second": 0.04}, th) == "safe"
          and tiers.frame_tier({"det_core": 0.65, "second": 0.04}, th) == "safe"
          and tiers.frame_tier({"det_core": 0.65, "second": 0.35}, th) == "review")
    check("s-tie-141: corroborated moderate pair (0.55/0.45) stays review",
          tiers.frame_tier({"det_core": 0.55, "second": 0.45}, th) == "review")


# ---- S-TIE2 cut on the second opinion (issue #177) -------------------------------------------
def s_tie2_177_tests():
    """114 anonymized owner-labelled review points (model scores only, no images).

    Owner votes: 28 sensitive + 86 not_sensitive. Fails on the pre-#177 tiers:
    the 16 cut points pairing a strong detector with a low second opinion
    landed `review` there (fail-before run against the origin/main tiers
    showed 16 FAIL; the other 25 cut points were already `safe`).
    Now all 41 cut points (absent second opinion, or below 0.30) land `safe`
    and none of them is owner-labelled sensitive (0 misses; lowest sensitive
    second 0.3577, highest cut second 0.2058). S04 (#46) routes every point with
    second >= 0.30 to at least `review`: the 9 pre-S04 misses (detector ~0 or
    below every bar) are now caught, at the cost of flagging the 16 same-pattern
    not_sensitive points no threshold can separate; the `sensitive` set is
    untouched (see s04_46_tests for the counts).
    """
    with open(os.path.join(ROOT, "tests", "fixtures", "s-tie2-177.json"), encoding="utf-8") as fh:
        fx = json.load(fh)
    th = tiers.thresholds()
    cases = fx["cases"]
    sens = [c for c in cases if c["label"] == "sensitive"]
    nots = [c for c in cases if c["label"] == "not_sensitive"]
    cut = [c for c in cases if c["second"] is None or c["second"] < 0.30]
    check("s-tie2-177: 114 points, 28 sensitive + 86 not_sensitive, 41 cut",
          len(cases) == 114 and len(sens) == 28 and len(nots) == 86 and len(cut) == 41,
          "got %d/%d/%d/%d" % (len(cases), len(sens), len(nots), len(cut)))

    def frame(c):
        return tiers.frame_tier({"det_core": c["det"], "det_body": 0.0,
                                 "det_covered": 0.0, "second": c["second"]}, th)
    bad = [c["idx"] for c in cut if frame(c) != "safe"]
    check("s-tie2-177: all 41 cut points (absent/low second) land safe",
          bad == [], "not safe: %s" % bad)
    missed = [c["idx"] for c in cut if c["label"] == "sensitive"]
    check("s-tie2-177: 0 misses - no cut point is owner-labelled sensitive",
          missed == [], "missed: %s" % missed)
    cut_seconds = [c["second"] for c in cut if c["second"] is not None]
    sens_seconds = [c["second"] for c in sens]
    check("s-tie2-177: comfortable margins (highest cut 0.2058, lowest sensitive 0.3577)",
          (all(s is not None for s in sens_seconds)
           and abs(max(cut_seconds) - 0.2058) < 1e-12
           and abs(min(sens_seconds) - 0.3577) < 1e-12),
          "max-cut=%s min-sens=%s" % (max(cut_seconds), min(sens_seconds)))
    by_idx = {c["idx"]: c for c in cases}
    check("s-tie2-177: second >= 0.30 is at least review (#46: 21 was safe, 75 was a miss)",
          frame(by_idx[70]) == "sensitive" and frame(by_idx[60]) == "review"
          and frame(by_idx[21]) == "review" and frame(by_idx[57]) == "review"
          and frame(by_idx[75]) == "review",
          "70=%s 60=%s 21=%s 57=%s 75=%s" % tuple(frame(by_idx[i]) for i in (70, 60, 21, 57, 75)))
    check("s-tie2-177: exactly 0.30 still corroborates (strong detector stays sensitive)",
          tiers.frame_tier({"det_core": 0.9, "second": 0.30}, th) == "sensitive"
          and tiers.frame_tier({"det_core": 0.9, "second": 0.2999}, th) == "safe")


# ---- S04 ROC calibration on the 114 owner-labelled points (issue #46) -----------------
def s04_46_tests():
    """Full ROC calibration over the same 114 anonymized points as #177.

    Fails on the pre-S04 tiers: the 9 second-led sensitives land `safe` there
    (fail-before run against the origin/main tiers showed 9 misses, recall
    19/28), and the 16 same-pattern not_sensitive points land `safe` too.
    Now every point with second >= 0.30 is at least `review` (0 misses), the
    `sensitive` set is byte-identical to the pre-S04 one, and the bar sweep
    pins why 0.30 is the only defensible lone-second bar.
    """
    with open(os.path.join(ROOT, "tests", "fixtures", "s-tie2-177.json"), encoding="utf-8") as fh:
        fx = json.load(fh)
    th = tiers.thresholds()
    cases = fx["cases"]
    sens = [c for c in cases if c["label"] == "sensitive"]
    nots = [c for c in cases if c["label"] == "not_sensitive"]

    def frame(c):
        return tiers.frame_tier({"det_core": c["det"], "det_body": 0.0,
                                 "det_covered": 0.0, "second": c["second"]}, th)

    missed = sorted(c["idx"] for c in sens if frame(c) == "safe")
    check("s04-46: 0 misses on 114 points (28 sensitive, recall 28/28)",
          missed == [], "missed: %s" % missed)
    flagged_nots = sorted(c["idx"] for c in nots if frame(c) != "safe")
    check("s04-46: 45 not_sensitive flagged for human review (16 second-led + 29 corroborated)",
          len(flagged_nots) == 45, "got %d: %s" % (len(flagged_nots), flagged_nots))
    sens_sens = sorted(c["idx"] for c in sens if frame(c) == "sensitive")
    nots_sens = sorted(c["idx"] for c in nots if frame(c) == "sensitive")
    check("s04-46: sensitive set unchanged by S04 (12 sens + 9 nots auto-flagged, precision 12/21)",
          sens_sens == [70, 74, 81, 83, 88, 91, 93, 94, 95, 96, 103, 107]
          and nots_sens == [76, 78, 87, 97, 100, 104, 108, 110, 113],
          "sens=%s nots=%s" % (sens_sens, nots_sens))
    led = [c for c in cases if c["det"] < 0.50 and (c["second"] or 0) >= 0.30]
    led_sens = sorted(c["idx"] for c in led if c["label"] == "sensitive")
    led_nots = sorted(c["idx"] for c in led if c["label"] != "sensitive")
    check("s04-46: second-led slice is 9 sens + 16 not, all review (no bar splits them)",
          led_sens == [24, 26, 32, 34, 52, 55, 56, 75, 98]
          and led_nots == [21, 22, 23, 25, 27, 28, 29, 30, 31, 33, 39, 44, 51, 59, 61, 109]
          and all(frame(c) == "review" for c in led),
          "sens=%s nots=%s" % (led_sens, led_nots))
    by_idx = {c["idx"]: c for c in cases}
    check("s04-46: adjacent scores cross the label line (0.9933 sens vs 0.9932 not)",
          abs(by_idx[26]["second"] - by_idx[27]["second"]) < 0.001
          and frame(by_idx[26]) == frame(by_idx[27]) == "review")
    check("s04-46: near-tie corroborated pair shares the tier (87 not vs 88 sens)",
          frame(by_idx[87]) == frame(by_idx[88]) == "sensitive")
    check("s04-46: lowest sensitive second (0.3577, idx 75) clears the 0.30 bar with drift margin",
          abs(by_idx[75]["second"] - 0.3577) < 1e-12
          and (by_idx[75]["second"] - th["rev_second"]) > 0.05
          and frame(by_idx[75]) == "review")


# ---- CALIB-RISKS held-out estimate (issue #242) -----------------------------------------
def s04_heldout_242_tests():
    """Held-out estimate for the S04 lone-second bar (no recalibration, no images).

    "0 misses / recall 28/28" is in-sample: rev_second = 0.30 was picked on
    these same 114 anonymized points. Deterministic stratified folds (sorted
    idx position % K within each label): the published fixed rule must hold 0
    held-out misses in every scheme, while a purely data-driven per-fold refit
    (lowest bar catching all TRAIN second-led sensitives) is expected to miss
    the held-out lowest sensitives - the margin rests on the unification
    argument (one bar at 0.30), not on the ROC alone. Pure Python over the
    fixture: runs on macOS/Windows with no tools.
    """
    with open(os.path.join(ROOT, "tests", "fixtures", "s-tie2-177.json"), encoding="utf-8") as fh:
        fx = json.load(fh)
    th = tiers.thresholds()
    cases = fx["cases"]

    def frame(c):
        return tiers.frame_tier({"det_core": c["det"], "det_body": 0.0,
                                 "det_covered": 0.0, "second": c["second"]}, th)

    def folds(k):
        out = [[] for _ in range(k)]
        for pool in (sorted((c for c in cases if c["label"] == "sensitive"), key=lambda c: c["idx"]),
                     sorted((c for c in cases if c["label"] != "sensitive"), key=lambda c: c["idx"])):
            for pos, c in enumerate(pool):
                out[pos % k].append(c)
        return out

    def led_sens_seconds(point_set):
        return [c["second"] for c in point_set
                if c["label"] == "sensitive" and c["det"] < 0.50 and (c["second"] or 0) >= 0.30]

    def missed(test, bar):
        return sorted(c["idx"] for c in test
                      if c["label"] == "sensitive" and c["det"] < 0.50
                      and (c["second"] or 0) >= 0.30 and c["second"] < bar)

    want_refit = {7: [75], 4: [75], 2: [75, 98]}
    for k in (7, 4, 2):
        flds = folds(k)
        fixed_misses, refit_misses = [], []
        for f in range(k):
            train = [c for g in range(k) if g != f for c in flds[g]]
            refit_bar = min(led_sens_seconds(train))
            fixed_misses += [c["idx"] for c in flds[f]
                             if c["label"] == "sensitive" and frame(c) == "safe"]
            refit_misses += missed(flds[f], refit_bar)
        check("s04-heldout-242: fixed 0.30 rule, 0 held-out misses (%d-fold)" % k,
              fixed_misses == [], "missed: %s" % fixed_misses)
        check("s04-heldout-242: refit bar misses the held-out lowest (%d-fold -> %s)" % (k, want_refit[k]),
              sorted(refit_misses) == want_refit[k], "got: %s" % sorted(refit_misses))
    halves = ([c for c in cases if c["idx"] % 2 == 0], [c for c in cases if c["idx"] % 2 == 1])
    for name, train, test in (("even->odd", halves[0], halves[1]), ("odd->even", halves[1], halves[0])):
        refit_bar = min(led_sens_seconds(train))
        got = missed(test, refit_bar)
        want = [75] if name == "even->odd" else []
        check("s04-heldout-242: split-half %s refit misses %s" % (name, want),
              got == want, "got: %s (bar %.4f)" % (got, refit_bar))
        fixed = [c["idx"] for c in test if c["label"] == "sensitive" and frame(c) == "safe"]
        check("s04-heldout-242: split-half %s fixed rule 0 held-out misses" % name,
              fixed == [], "missed: %s" % fixed)


# ---- S06 opt-in agent tie-break ---------------------------------------------------------
def tie_break_tests(work):
    """S06: opt-in export of disagreeing review units + suggest-only merge.

    Fails on the previous scan.py because disagreeing review units stay local:
    there is no review_queue.json and no suggest-only merge (behaviour gap,
    not a missing symbol). Verified against origin/main (see PR notes).
    """
    MERGE = os.path.join(SCRIPTS, "merge_tie_break.py")
    lib = os.path.join(work, "tb_lib")
    img(os.path.join(lib, "d_dis.jpg"))
    img(os.path.join(lib, "s_agree.jpg"))
    img(os.path.join(lib, "e_clean.jpg"))
    vid(os.path.join(lib, "v_agree_review.mp4"), 3)
    put(lib, "hot.heic", HEIC_BYTES)  # excluded before decode even with hot scores
    mock = write_json(os.path.join(work, "tb_mock.json"), {"files": {
        "d_dis.jpg": {"det_core": 0.8, "second": 0.1},
        "s_agree.jpg": {"det_core": 0.8, "second": 0.7},
        "e_clean.jpg": {"det_core": 0.02, "second": 0.05},
        "hot.heic": {"det_core": 0.9, "second": 0.9},
        "v_agree_review.mp4": {"default": {"det_core": 0.01, "second": 0.01},
                               "frames": {"3": {"det_core": 0.7, "second": 0.6}}},
    }})
    before = tree(lib)

    out0 = os.path.join(work, "tb_out0")
    r = scan([lib], out0, mock, ["--min-age", "0"])
    check("tie-break: scan runs on the tie-break fixtures", r.returncode == 0, r.stderr[-300:])
    if r.returncode != 0:
        return
    plan0 = plan_of(out0)
    check("tie-break: detector-only hot image is safe (#177: second 0.1 < 0.30)",
          tier_of(plan0, "d_dis.jpg") == "safe")
    check("tie-break: agreeing image is sensitive", tier_of(plan0, "s_agree.jpg") == "sensitive")
    check("tie-break: clean image is safe", tier_of(plan0, "e_clean.jpg") == "safe")
    check("tie-break: single weak video hit is review (agree, not disagree)",
          tier_of(plan0, "v_agree_review.mp4") == "review")
    check("tie-break: hot HEIC is excluded before decode (never a unit)",
          tier_of(plan0, "hot.heic") is None)
    check("tie-break: OFF by default (no review_queue.json, no export)",
          not os.path.exists(os.path.join(out0, "review_queue.json"))
          and plan0["settings"].get("tie_break", {}).get("exported") is False)
    check("tie-break: scan never writes inside the scanned root", tree(lib) == before)

    exp = os.path.join(work, "tb_export")
    r = scan([lib], os.path.join(work, "tb_out_noexp"), mock,
             ["--min-age", "0", "--export-review", exp])
    check("tie-break: --export-review needs --tie-break-provider",
          r.returncode != 0 and "needs --tie-break-provider" in (r.stderr + r.stdout))
    r = scan([lib], os.path.join(work, "tb_out_nodir"), mock,
             ["--min-age", "0", "--tie-break-provider", "host-model"])
    check("tie-break: --tie-break-provider needs --export-review",
          r.returncode != 0 and "needs --export-review" in (r.stderr + r.stdout))
    r = scan([lib], os.path.join(work, "tb_out_empty"), mock,
             ["--min-age", "0", "--export-review", "", "--tie-break-provider", "host-model"])
    check("tie-break: empty --export-review is refused (not silently skipped)",
          r.returncode != 0 and "needs a directory" in (r.stderr + r.stdout))
    r = scan([lib], os.path.join(work, "tb_out_wsdir"), mock,
             ["--min-age", "0", "--export-review", "   ", "--tie-break-provider", "host-model"])
    check("tie-break: whitespace-only --export-review is refused",
          r.returncode != 0 and "needs a directory" in (r.stderr + r.stdout))
    r = scan([lib], os.path.join(lib, "tb_inside"), mock,
             ["--min-age", "0", "--export-review", os.path.join(lib, "tb_inside"),
              "--tie-break-provider", "host-model"])
    check("tie-break: export dir inside a scanned root is refused",
          r.returncode != 0 and "OUTSIDE" in (r.stderr + r.stdout))
    # H1: the scanned root itself must not sit inside the export dir either
    h1 = os.path.join(work, "tb_h1")
    h1lib = os.path.join(h1, "frames")
    img(os.path.join(h1lib, "keep.jpg"))
    h1mock = write_json(os.path.join(work, "tb_h1mock.json"), {"files": {
        "keep.jpg": {"det_core": 0.8, "second": 0.1}}})
    r = scan([h1lib], os.path.join(work, "tb_h1out"), h1mock,
             ["--min-age", "0", "--export-review", h1, "--tie-break-provider", "host-model"])
    check("tie-break: export dir containing a scanned root is refused (root intact)",
          r.returncode != 0 and "must not contain" in (r.stderr + r.stdout)
          and os.path.isfile(os.path.join(h1lib, "keep.jpg")), (r.stderr + r.stdout)[-200:])
    # M4: the export dir is not part of a Photos library, nor of --out
    r = scan([lib], os.path.join(work, "tb_out_ph"), mock,
             ["--min-age", "0", "--export-review", os.path.join(work, "Lib.photoslibrary", "exp"),
              "--tie-break-provider", "host-model"])
    check("tie-break: export dir inside a Photos library is refused",
          r.returncode != 0 and "Photos library" in (r.stderr + r.stdout)
          and not os.path.exists(os.path.join(work, "Lib.photoslibrary", "exp")),
          (r.stderr + r.stdout)[-200:])
    outx = os.path.join(work, "tb_outx")
    r = scan([lib], outx, mock,
             ["--min-age", "0", "--export-review", os.path.join(outx, "exp"),
              "--tie-break-provider", "host-model"])
    check("tie-break: export dir inside --out is refused",
          r.returncode != 0 and "must not overlap" in (r.stderr + r.stdout),
          (r.stderr + r.stdout)[-200:])
    # L7: an unusable export dir fails cleanly, before the scan writes anything
    afile = os.path.join(work, "tb_afile")
    open(afile, "w").write("in the way")
    o7 = os.path.join(work, "tb_out_file")
    r = scan([lib], o7, mock,
             ["--min-age", "0", "--export-review", afile, "--tie-break-provider", "host-model"])
    check("tie-break: unusable export dir fails without a traceback",
          r.returncode != 0 and "Traceback" not in r.stderr, r.stderr[-200:])

    out1 = os.path.join(work, "tb_out1")
    r = scan([lib], out1, mock, ["--min-age", "0", "--export-review", exp,
                                 "--tie-break-provider", "host-model"])
    check("tie-break: export scan runs", r.returncode == 0, r.stderr[-300:])
    if r.returncode != 0:
        return
    qpath = os.path.join(exp, "review_queue.json")
    check("tie-break: review_queue.json written outside the library", os.path.isfile(qpath))
    queue = json.load(open(qpath, encoding="utf-8")) if os.path.isfile(qpath) else {}
    qids = [u["id"] for u in queue.get("units", [])]
    check("tie-break: queue schema/provider/consent/size",
          queue.get("schema") == 2 and queue.get("provider") == "host-model"
          and "OPT-IN" in queue.get("consent", "") and queue.get("size") == 384
          and "child" in queue.get("consent", "").lower())
    check("tie-break: empty queue carries no local paths (nothing disagreeing in this mock)",
          queue.get("units") == [],
          str([sorted(u.keys()) for u in queue.get("units", [])]))
    srcdoc = json.load(open(os.path.join(exp, "review_sources.json"), encoding="utf-8")) \
        if os.path.isfile(os.path.join(exp, "review_sources.json")) else {}
    check("tie-break: local-only sources file maps ids to file paths (never sent)",
          sorted(s.get("id") for s in srcdoc.get("units", [])) == sorted(qids)
          and all(s.get("files") for s in srcdoc.get("units", [])),
          str(srcdoc.get("units", []))[:200])
    check("tie-break: consent names what leaves vs what stays local",
          "review_sources.json" in queue.get("consent", "")
          and "file paths" in queue.get("consent", ""))
    plan1 = plan_of(out1)
    bybase = {}
    for u in plan1["units"]:
        for f in u["files"]:
            bybase[os.path.basename(f["path"])] = u["id"]
    check("tie-break: no disagreeing unit in this mock (all review frames agree) -> empty queue (#46)",
          qids == [], str(qids))
    check("tie-break: sensitive/safe/agree-review units are never queued",
          bybase.get("s_agree.jpg") not in qids and bybase.get("e_clean.jpg") not in qids
          and bybase.get("v_agree_review.mp4") not in qids)
    check("tie-break: excluded HEIC is never queued",
          "hot.heic" not in [os.path.basename(f) for s in srcdoc.get("units", [])
                             for f in s.get("files", [])])
    check("tie-break: queued units are a subset of plan review units",
          all(next(u["tier"] for u in plan1["units"] if u["id"] == qid) == "review" for qid in qids))
    frames = queue.get("units", [{}])[0].get("frames", []) if qids else []
    hit_ts = {f["t"] for u in plan1["units"] if u["id"] in qids
              for f in u["frames"] if f["tier"] != "safe"}
    check("tie-break: empty queue exports no frames (#177)",
          frames == [] and hit_ts == set()
          and os.path.isdir(os.path.join(exp, "frames"))
          and os.listdir(os.path.join(exp, "frames")) == [], str(frames))
    imgs = [os.path.join(exp, f["image"]) for f in frames]
    check("tie-break: no exported frames to check (queue empty)",
          imgs == [])
    sizes_ok = True
    for p in imgs:
        pr = sh(["ffprobe", "-v", "error", "-select_streams", "v:0",
                 "-show_entries", "stream=width,height", "-of", "csv=p=0", p])
        try:
            w, h = [int(x) for x in pr.stdout.strip().split(",")[:2]]
            sizes_ok = sizes_ok and max(w, h) <= 384 and max(w, h) > 0
        except (ValueError, IndexError):
            sizes_ok = False
    check("tie-break: exported frames are low-res (longest side <= 384)", sizes_ok)
    check("tie-break: export never writes inside the scanned root", tree(lib) == before)

    # the empty end-to-end path: exporting nothing merges cleanly, and any
    # verdict for a non-queued id is refused (suggest semantics for queued
    # units are covered below on hand-written queues).
    qid = qids[0] if qids else "missing"
    emptyv = write_json(os.path.join(work, "tb_empty.json"), {"verdicts": []})
    r = sh([sys.executable, "-I", MERGE, qpath, emptyv])
    sugg_path = os.path.join(exp, "tie_break_suggestions.json")
    sugg = json.load(open(sugg_path, encoding="utf-8")) if r.returncode == 0 else {}
    smap = {s["id"]: s["suggestion"] for s in sugg.get("suggestions", [])}
    check("tie-break: empty queue merges to empty suggestions (+ queue digest)",
          r.returncode == 0 and smap == {}
          and sugg.get("queue_sha256") == hashlib.sha256(open(qpath, "rb").read()).hexdigest(),
          r.stderr[-200:])
    unk = write_json(os.path.join(work, "tb_unk.json"), {"verdicts": [
        {"id": qid, "verdict": "adult", "confidence": 0.9, "model": "host-model-1"}]})
    check("tie-break: verdict for a non-queued id is refused with exit 2",
          sh([sys.executable, "-I", MERGE, qpath, unk]).returncode == 2)
    r = sh([sys.executable, "-I", MERGE, qpath, emptyv, "--delete-export"])
    check("tie-break: --delete-export removes empty queue + sources, keeps suggestions",
          r.returncode == 0 and not os.path.isfile(qpath)
          and not os.path.isfile(os.path.join(exp, "review_sources.json"))
          and not os.path.isdir(os.path.join(exp, "frames"))
          and os.path.isfile(sugg_path))

    # ---- advisor round: video end-to-end, gating, guards, merge edges ---------------
    def fbdims(path):
        pr = sh(["ffprobe", "-v", "error", "-select_streams", "v:0",
                 "-show_entries", "stream=width,height", "-of", "csv=p=0", path])
        try:
            return [int(x) for x in pr.stdout.strip().split(",")[:2]]
        except (ValueError, IndexError):
            return None

    lib2 = os.path.join(work, "tb_lib2")
    img(os.path.join(lib2, "d2_dis.jpg"))
    vid(os.path.join(lib2, "v2_dis.mp4"), 3)
    mock2 = write_json(os.path.join(work, "tb_mock2.json"), {"files": {
        "d2_dis.jpg": {"det_core": 0.8, "second": 0.1},
        "v2_dis.mp4": {"default": {"det_core": 0.02, "second": 0.05},
                       "frames": {"15": {"det_core": 0.8, "second": 0.1}}},
    }})
    exp2 = os.path.join(work, "tb_export2")
    stale = os.path.join(exp2, "frames", "%s_0.jpg" % ("9" * 16))
    img(stale)  # previous-run leftover: the next export must clear it
    keep = os.path.join(exp2, "frames", "user.jpg")
    img(keep)  # a user file that happens to sit in frames/: never touched
    out2 = os.path.join(work, "tb_out2")
    r = scan([lib2], out2, mock2, ["--min-age", "0", "--export-review", exp2,
                                   "--tie-break-provider", "host-model"])
    check("tie-break: image+video disagree export runs", r.returncode == 0, r.stderr[-300:])
    q2 = json.load(open(os.path.join(exp2, "review_queue.json"), encoding="utf-8")) \
        if r.returncode == 0 else {}
    plan2 = plan_of(out2) if r.returncode == 0 else {"units": []}
    ids2 = {}
    for u in plan2["units"]:
        for f in u["files"]:
            ids2[os.path.basename(f["path"])] = u["id"]
    check("tie-break: safe image+video units are never queued (#177)",
          q2.get("units") == [], str(q2.get("units", [])))
    check("tie-break: stale frames from a previous export are cleared",
          not os.path.isfile(stale))
    check("tie-break: user files sitting in frames/ are never touched",
          os.path.isfile(keep))
    check("tie-break: settings record the stripped provider",
          plan2.get("settings", {}).get("tie_break", {}).get("provider") == "host-model")
    # M5: the video seek path is pinned directly (no queued unit exists since
    # #177): exporting at a hit instant matches, t=0 content differs.
    vpath = os.path.join(lib2, "v2_dis.mp4")
    vdur = fr.probe_duration(vpath)
    vtimes = fr.merge_sample_times(fr.even_points(vdur, 20), fr.scene_times(vpath, 0.3), vdur)
    a_tmp, b_tmp = os.path.join(work, "m5a.jpg"), os.path.join(work, "m5b.jpg")
    check("tie-break: video frames export via the video seek path at the hit instant",
          fr.export_review_frame(vpath, vtimes[15], True, a_tmp, 384)
          and fr.export_review_frame(vpath, 0.0, True, b_tmp, 384)
          and open(a_tmp, "rb").read() != open(b_tmp, "rb").read())
    adims = fbdims(a_tmp)
    check("tie-break: exported video frame is low-res and even-sided",
          adims and max(adims) <= 384 and adims[0] % 2 == 0 and adims[1] % 2 == 0,
          str(adims))
    # M1: only genuine model disagreement is queued (agreement stays local)
    lib3 = os.path.join(work, "tb_lib3")
    for n in ("agree_hi.jpg", "body_hi.jpg", "nosec.jpg", "lukewarm.jpg", "d3_dis.jpg"):
        img(os.path.join(lib3, n))
    mock3 = write_json(os.path.join(work, "tb_mock3.json"), {"files": {
        "agree_hi.jpg": {"det_core": 0.55, "second": 0.9},
        "body_hi.jpg": {"det_core": 0.0, "det_body": 0.6, "second": 0.9},
        "nosec.jpg": {"det_core": 0.8},
        "lukewarm.jpg": {"det_core": 0.4, "second": 0.45},
        "d3_dis.jpg": {"det_core": 0.8, "second": 0.1},
    }})
    exp3b = os.path.join(work, "tb_export3b")
    r = scan([lib3], os.path.join(work, "tb_out3b"), mock3,
             ["--min-age", "0", "--export-review", exp3b, "--tie-break-provider", "host-model"])
    q3b = json.load(open(os.path.join(exp3b, "review_queue.json"), encoding="utf-8")) \
        if r.returncode == 0 else {}
    plan3b = plan_of(os.path.join(work, "tb_out3b")) if r.returncode == 0 else {"units": []}
    ids3 = {}
    for u in plan3b["units"]:
        for f in u["files"]:
            ids3[os.path.basename(f["path"])] = u["id"]
    check("tie-break: second-only-high disagreeing unit is queued (#46: lone second is review, models disagree)",
          r.returncode == 0
          and [u["id"] for u in q3b.get("units", [])] == [ids3["lukewarm.jpg"]]
          and tier_of(plan3b, "lukewarm.jpg") == "review"
          and tier_of(plan3b, "d3_dis.jpg") == "safe"
          and tier_of(plan3b, "nosec.jpg") == "safe"
          and tier_of(plan3b, "agree_hi.jpg") == "review",
          str([u["id"] for u in q3b.get("units", [])]))
    # M2: re-exporting invalidates stale suggestions from an earlier merge
    m2lib, m2exp = os.path.join(work, "tb_m2lib"), os.path.join(work, "tb_m2exp")
    img(os.path.join(m2lib, "w.jpg"))
    m2mock = write_json(os.path.join(work, "tb_m2mock.json"), {"files": {
        "w.jpg": {"det_core": 0.8, "second": 0.1}}})
    r = scan([m2lib], os.path.join(work, "tb_m2out"), m2mock,
             ["--min-age", "0", "--export-review", m2exp, "--tie-break-provider", "host-model"])
    m2q = os.path.join(m2exp, "review_queue.json")
    m2sugg = os.path.join(m2exp, "tie_break_suggestions.json")
    m2v = write_json(os.path.join(work, "tb_m2v.json"), {"verdicts": []})
    r2 = sh([sys.executable, "-I", MERGE, m2q, m2v]) if r.returncode == 0 else None
    check("tie-break: merge records the queue digest (suggestions tied to the queue)",
          r.returncode == 0 and r2 is not None and r2.returncode == 0
          and json.load(open(m2sugg, encoding="utf-8")).get("queue_sha256")
          == hashlib.sha256(open(m2q, "rb").read()).hexdigest(),
          (r2.stderr if r2 else None) or r.stderr[-200:])
    r = scan([m2lib], os.path.join(work, "tb_m2out2"), m2mock,
             ["--min-age", "0", "--export-review", m2exp, "--tie-break-provider", "host-model"])
    check("tie-break: re-export removes stale suggestions from an earlier merge",
          r.returncode == 0 and not os.path.isfile(m2sugg), r.stderr[-200:])

    out3 = os.path.join(work, "tb_out3")
    exp3 = os.path.join(work, "tb_export3")
    r = scan([lib], out3, mock, ["--min-age", "0", "--export-review", exp3,
                                 "--tie-break-provider", "host-model", "--no-second-opinion"])
    q3 = json.load(open(os.path.join(exp3, "review_queue.json"), encoding="utf-8")) \
        if r.returncode == 0 else None
    check("tie-break: no second opinion -> empty queue, detector-only stays safe (#177)",
          r.returncode == 0 and q3 is not None and q3.get("units") == []
          and "no local second opinion" in r.stdout
          and tier_of(plan_of(out3), "d_dis.jpg") == "safe", r.stdout[-300:] + r.stderr[-300:])

    for bad_size in ("0", "-1", "1", "15", "1025"):
        r = scan([lib], os.path.join(work, "tb_out_sz"), mock,
                 ["--min-age", "0", "--export-review", os.path.join(work, "tb_exp_sz"),
                  "--tie-break-provider", "host-model", "--review-size", bad_size])
        check("tie-break: --review-size %s is refused" % bad_size,
              r.returncode != 0 and "16..1024" in (r.stderr + r.stdout))
    r = scan([lib], os.path.join(work, "tb_out_ws"), mock,
             ["--min-age", "0", "--export-review", os.path.join(work, "tb_exp_ws"),
              "--tie-break-provider", "   "])
    check("tie-break: whitespace-only provider is refused",
          r.returncode != 0 and "needs --tie-break-provider" in (r.stderr + r.stdout))
    link = os.path.join(work, "tb_link")
    try:
        if not os.path.lexists(link):
            os.symlink(lib, link)
    except OSError:
        print("skip tie-break symlinked export test (cannot create symlinks here)")
    else:
        r = scan([lib], os.path.join(work, "tb_out_link"), mock,
                 ["--min-age", "0", "--export-review", os.path.join(link, "inner"),
                  "--tie-break-provider", "host-model"])
        check("tie-break: symlinked export inside a root is refused",
              r.returncode != 0 and "OUTSIDE" in (r.stderr + r.stdout))

    exp_odd = os.path.join(work, "tb_export_odd")
    r = scan([lib], os.path.join(work, "tb_out_odd"), mock,
             ["--min-age", "0", "--export-review", exp_odd,
              "--tie-break-provider", "host-model", "--review-size", "385"])
    qodd = json.load(open(os.path.join(exp_odd, "review_queue.json"), encoding="utf-8")) \
        if r.returncode == 0 else {}
    if not isinstance(qodd, dict):
        qodd = {}
    odd = [fbdims(os.path.join(exp_odd, f["image"]))
           for u in qodd.get("units", []) for f in u["frames"]]
    check("tie-break: odd review size accepted, nothing queued since #177 (no frames exported)",
          r.returncode == 0 and odd == []
          and os.listdir(os.path.join(exp_odd, "frames")) == [],
          str(odd))
    small_src = os.path.join(work, "small_src.jpg")
    img(small_src)  # 160x120
    o_noscale = os.path.join(work, "small_noscale.jpg")
    check("tie-break: small sources are never upscaled",
          fr.export_review_frame(small_src, 0.0, False, o_noscale, 384)
          and fbdims(o_noscale) == [160, 120], str(fbdims(o_noscale)))
    # L2: a formerly-disagreeing unit (strong detector, low second) never
    # reaches extraction since #177 - the unit tier is `safe`, so the export
    # filters it before trying any frame.
    import scan as scmod
    l2img = os.path.join(work, "l2.jpg")
    img(l2img)
    real_exp = fr.export_review_frame
    l2calls = []
    def flaky_exp(src, t, is_video, dst, size=384):
        l2calls.append(t)
        if len(l2calls) <= 3:
            return False
        return real_exp(src, t, is_video, dst, size)
    fr.export_review_frame = flaky_exp
    try:
        l2unit = {"id": "l2unit", "tier": "review", "reason": "t",
                  "files": [{"path": l2img}],
                  "frames": [{"file": "l2.jpg", "t": float(i), "det_core": 0.8,
                              "second": 0.1, "tier": "review"} for i in range(5)]}
        l2q = scmod.export_tie_break([l2unit], tiers.thresholds(),
                                     os.path.join(work, "tb_l2exp"), "p", 64, True)
    finally:
        fr.export_review_frame = real_exp
    check("tie-break: safe units are filtered before any extraction (#177: nothing queued)",
          len(l2q) == 0 and len(l2calls) == 0,
          "calls=%s queued=%s" % (len(l2calls), len(l2q)))

    hand = os.path.join(work, "tb_hand")
    os.makedirs(os.path.join(hand, "frames"), exist_ok=True)
    qhand = write_json(os.path.join(hand, "review_queue.json"),
                       {"schema": 1, "tool": "media-sensitive-tie-break",
                        "units": [{"id": "u1"}, {"id": "u2"}]})
    partial = write_json(os.path.join(work, "tb_partial.json"), {"verdicts": [
        {"id": "u1", "verdict": "adult", "confidence": 0.9, "model": "m1"}]})
    r = sh([sys.executable, "-I", MERGE, qhand, partial])
    sugg = json.load(open(os.path.join(hand, "tie_break_suggestions.json"), encoding="utf-8")) \
        if r.returncode == 0 else {}
    smap = {s["id"]: s for s in sugg.get("suggestions", [])}
    check("tie-break: missing verdict keeps stays_review",
          r.returncode == 0 and smap.get("u1", {}).get("suggestion") == "suggest_sensitive"
          and smap.get("u2", {}).get("suggestion") == "stays_review"
          and smap.get("u2", {}).get("verdict") == "abstain"
          and smap.get("u2", {}).get("confidence") == 0.0
          and smap.get("u2", {}).get("model") == "none (no verdict)")
    check("tie-break: suggestions carry schema/tool/queue-sha/model/verdict and are id-sorted",
          sugg.get("schema") == 1 and sugg.get("tool") == "media-sensitive-tie-break-suggestions"
          and "queue" not in sugg
          and sugg.get("queue_name") == os.path.basename(qhand)
          and sugg.get("queue_sha256") == hashlib.sha256(open(qhand, "rb").read()).hexdigest()
          and smap.get("u1", {}).get("model") == "m1"
          and smap.get("u1", {}).get("verdict") == "adult"
          and smap.get("u1", {}).get("confidence") == 0.9
          and [s["id"] for s in sugg.get("suggestions", [])] == ["u1", "u2"])

    # suggest lifecycle on a hand-written queue (the scan exports an empty
    # queue since #177, so no end-to-end queued unit exists anymore; the
    # verdict semantics are pinned here on the same queue shape the export
    # writes, including the consented provider).
    prov = os.path.join(work, "tb_prov")
    os.makedirs(os.path.join(prov, "frames"), exist_ok=True)
    qprov = write_json(os.path.join(prov, "review_queue.json"),
                       {"schema": 2, "tool": "media-sensitive-tie-break",
                        "provider": "host-model", "units": [{"id": "u1"}]})
    suggp = os.path.join(prov, "tie_break_suggestions.json")

    def merged_verdicts(vdoc):
        rr = sh([sys.executable, "-I", MERGE, qprov, vdoc])
        ss = json.load(open(suggp, encoding="utf-8")) if rr.returncode == 0 else {}
        return rr, {s["id"]: s for s in ss.get("suggestions", [])}

    provv = write_json(os.path.join(work, "tb_provv.json"), {"verdicts": [
        {"id": "u1", "verdict": "adult", "confidence": 0.9, "model": "host-model-1"}]})
    r, pmap = merged_verdicts(provv)
    check("tie-break: adult suggests sensitive (suggest-only, hand-written queue)",
          r.returncode == 0 and pmap.get("u1", {}).get("suggestion") == "suggest_sensitive",
          r.stderr[-200:])
    abstv = write_json(os.path.join(work, "tb_provabst.json"), {"verdicts": [
        {"id": "u1", "verdict": "abstain", "confidence": 0.5, "model": "host-model-1"}]})
    r, pmap = merged_verdicts(abstv)
    check("tie-break: abstain keeps review",
          r.returncode == 0 and pmap.get("u1", {}).get("suggestion") == "stays_review")
    safevv = write_json(os.path.join(work, "tb_provsafe.json"), {"verdicts": [
        {"id": "u1", "verdict": "not_adult", "confidence": 0.8, "model": "host-model-1"}]})
    r, pmap = merged_verdicts(safevv)
    check("tie-break: not_adult suggests safe (still suggest-only)",
          r.returncode == 0 and pmap.get("u1", {}).get("suggestion") == "suggest_safe")
    offv = write_json(os.path.join(work, "tb_provoff.json"), {"verdicts": [
        {"id": "u1", "verdict": "adult", "confidence": 0.9, "model": "other-provider-x"}]})
    r, pmap = merged_verdicts(offv)
    check("tie-break: verdict from an unconsented provider merges with a warning",
          r.returncode == 0 and "does not mention" in r.stderr, r.stderr[-200:])
    onv = write_json(os.path.join(work, "tb_provon.json"), {"verdicts": [
        {"id": "u1", "verdict": "adult", "confidence": 0.9, "model": "host-model-2"}]})
    r, pmap = merged_verdicts(onv)
    check("tie-break: verdict from the consented provider merges quietly",
          r.returncode == 0 and "does not mention" not in r.stderr, r.stderr[-200:])
    badv = write_json(os.path.join(work, "tb_provb.json"), {"verdicts": [
        {"id": "u1", "verdict": "maybe", "confidence": 0.9, "model": "host-model-1"}]})
    check("tie-break: bad verdict is refused with exit 2",
          sh([sys.executable, "-I", MERGE, qprov, badv]).returncode == 2)

    bad_verdicts = {
        "bool confidence true": [{"id": "u1", "verdict": "adult", "confidence": True, "model": "m"}],
        "bool confidence false": [{"id": "u1", "verdict": "adult", "confidence": False, "model": "m"}],
        "NaN confidence": [{"id": "u1", "verdict": "adult", "confidence": float("nan"), "model": "m"}],
        "confidence above 1": [{"id": "u1", "verdict": "adult", "confidence": 1.5, "model": "m"}],
        "negative confidence": [{"id": "u1", "verdict": "adult", "confidence": -0.1, "model": "m"}],
        "missing confidence": [{"id": "u1", "verdict": "adult", "model": "m"}],
        "string confidence": [{"id": "u1", "verdict": "adult", "confidence": "0.9", "model": "m"}],
        "empty model": [{"id": "u1", "verdict": "adult", "confidence": 0.9, "model": ""}],
        "whitespace model": [{"id": "u1", "verdict": "adult", "confidence": 0.9, "model": "  "}],
        "duplicate verdict ids": [{"id": "u1", "verdict": "adult", "confidence": 0.9, "model": "m"},
                                  {"id": "u1", "verdict": "adult", "confidence": 0.9, "model": "m"}],
        "unhashable verdict id": [{"id": ["u1"], "verdict": "adult", "confidence": 0.9, "model": "m"}],
        "missing verdict id": [{"verdict": "adult", "confidence": 0.9, "model": "m"}],
        "empty verdict id": [{"id": "", "verdict": "adult", "confidence": 0.9, "model": "m"}],
        "non-object verdict": ["u1"],
    }
    for name, vlist in bad_verdicts.items():
        p = write_json(os.path.join(work, "tb_rv.json"), {"verdicts": vlist})
        r = sh([sys.executable, "-I", MERGE, qhand, p])
        check("tie-break: %s refused with exit 2, no traceback" % name,
              r.returncode == 2 and "Traceback" not in r.stderr, r.stderr[-200:])
    bad_queues = {
        "unit without id": {"schema": 1, "tool": "media-sensitive-tie-break", "units": [{"tier": "review"}]},
        "unhashable queue id": {"schema": 1, "tool": "media-sensitive-tie-break", "units": [{"id": ["u1"]}]},
        "empty queue id": {"schema": 1, "tool": "media-sensitive-tie-break", "units": [{"id": ""}]},
        "duplicate queue ids": {"schema": 1, "tool": "media-sensitive-tie-break",
                               "units": [{"id": "u1"}, {"id": "u1"}]},
        "wrong tool": {"schema": 1, "tool": "other-tool", "units": [{"id": "u1"}]},
        "missing tool": {"schema": 1, "units": [{"id": "u1"}]},
        "wrong schema": {"schema": 3, "tool": "media-sensitive-tie-break", "units": []},
        "units not a list": {"schema": 1, "tool": "media-sensitive-tie-break", "units": {}},
        "verdicts not a list": None,
    }
    for name, qdoc in bad_queues.items():
        qf = write_json(os.path.join(work, "tb_rq.json"), qdoc if qdoc is not None else
                        {"schema": 1, "tool": "media-sensitive-tie-break", "units": []})
        vf = write_json(os.path.join(work, "tb_rv2.json"),
                        {"verdicts": {}} if qdoc is None
                        else {"verdicts": [{"id": "u1", "verdict": "adult", "confidence": 0.9, "model": "m"}]})
        r = sh([sys.executable, "-I", MERGE, qf, vf])
        check("tie-break: %s refused with exit 2, no traceback" % name,
              r.returncode == 2 and "Traceback" not in r.stderr, r.stderr[-200:])
    with open(os.path.join(work, "tb_malformed.json"), "w", encoding="utf-8") as fh:
        fh.write("{not json")
    r = sh([sys.executable, "-I", MERGE, qhand, os.path.join(work, "tb_malformed.json")])
    check("tie-break: malformed verdicts JSON refused with exit 2", r.returncode == 2)
    hugev = write_json(os.path.join(work, "tb_huge.json"), {"verdicts": [
        {"id": "u1", "verdict": "adult", "confidence": 10 ** 400, "model": "m"}]})
    r = sh([sys.executable, "-I", MERGE, qhand, hugev])
    check("tie-break: huge integer confidence refused with exit 2, no traceback",
          r.returncode == 2 and "Traceback" not in r.stderr, r.stderr[-200:])

    def tb_marker(d):
        return write_json(os.path.join(d, ".tie-break-export"),
                          {"tool": "media-sensitive-tie-break", "version": "t"})

    he = os.path.join(work, "tb_he")
    os.makedirs(os.path.join(he, "frames"), exist_ok=True)
    img(os.path.join(he, "frames", "%s_0.jpg" % ("b" * 16)))
    tb_marker(he)
    qhe = write_json(os.path.join(he, "review_queue.json"),
                     {"schema": 1, "tool": "media-sensitive-tie-break", "units": [{"id": "u1"}]})
    vg = write_json(os.path.join(work, "tb_vg.json"), {"verdicts": [
        {"id": "u1", "verdict": "not_adult", "confidence": 0.8, "model": "m"}]})
    r = sh([sys.executable, "-I", MERGE, qhe, vg, "--delete-export"])
    check("tie-break: --delete-export removes frames+queue, keeps suggestions",
          r.returncode == 0 and not os.path.exists(os.path.join(he, "frames"))
          and not os.path.isfile(qhe)
          and os.path.isfile(os.path.join(he, "tie_break_suggestions.json")))
    he2 = os.path.join(work, "tb_he2")
    os.makedirs(he2, exist_ok=True)  # no frames/ dir at all
    tb_marker(he2)
    qhe2 = write_json(os.path.join(he2, "review_queue.json"),
                      {"schema": 1, "tool": "media-sensitive-tie-break", "units": [{"id": "u1"}]})
    r = sh([sys.executable, "-I", MERGE, qhe2, vg, "--delete-export"])
    check("tie-break: --delete-export with no frames dir still merges",
          r.returncode == 0 and not os.path.isfile(qhe2)
          and os.path.isfile(os.path.join(he2, "tie_break_suggestions.json")))

    # H2: a queue without the tie-break tool is not an export dir: refuse, delete nothing
    evil = os.path.join(work, "tb_evil")
    os.makedirs(os.path.join(evil, "frames", "sub"), exist_ok=True)
    open(os.path.join(evil, "frames", "keep.jpg"), "w").write("precious")
    open(os.path.join(evil, "frames", "sub", "deep.txt"), "w").write("precious")
    qevil = write_json(os.path.join(evil, "review_queue.json"), {"schema": 1, "units": []})
    vevil = write_json(os.path.join(work, "tb_vevil.json"), {"verdicts": []})
    r = sh([sys.executable, "-I", MERGE, qevil, vevil, "--delete-export"])
    check("tie-break: --delete-export refuses a queue without the tie-break tool (frames intact)",
          r.returncode == 2 and "Traceback" not in r.stderr
          and os.path.isfile(os.path.join(evil, "frames", "keep.jpg"))
          and os.path.isfile(os.path.join(evil, "frames", "sub", "deep.txt"))
          and os.path.isfile(qevil), r.stderr[-200:])
    # M3: a symlinked frames/ refuses BEFORE anything is recorded
    m3 = os.path.join(work, "tb_m3")
    os.makedirs(os.path.join(m3, "real"), exist_ok=True)
    try:
        os.symlink(os.path.join(m3, "real"), os.path.join(m3, "frames"))
    except OSError:
        print("skip tie-break symlinked frames test (cannot create symlinks here)")
    else:
        tb_marker(m3)
        qm3 = write_json(os.path.join(m3, "review_queue.json"),
                         {"schema": 1, "tool": "media-sensitive-tie-break", "units": [{"id": "u1"}]})
        r = sh([sys.executable, "-I", MERGE, qm3, vg, "--delete-export"])
        check("tie-break: --delete-export refuses a symlinked frames dir (nothing recorded)",
              r.returncode == 2 and "Traceback" not in r.stderr
              and not os.path.isfile(os.path.join(m3, "tie_break_suggestions.json"))
              and os.path.isfile(qm3), r.stderr[-200:])
    # unknown files in frames/ are preserved; only tool-named frames are removed
    hp = os.path.join(work, "tb_hp")
    os.makedirs(os.path.join(hp, "frames"), exist_ok=True)
    img(os.path.join(hp, "frames", "%s_0.jpg" % ("c" * 16)))
    open(os.path.join(hp, "frames", "keep.jpg"), "w").write("precious")
    tb_marker(hp)
    qhp = write_json(os.path.join(hp, "review_queue.json"),
                     {"schema": 1, "tool": "media-sensitive-tie-break", "units": [{"id": "u1"}]})
    r = sh([sys.executable, "-I", MERGE, qhp, vg, "--delete-export"])
    check("tie-break: --delete-export preserves unknown files in frames/",
          r.returncode == 0
          and not os.path.isfile(os.path.join(hp, "frames", "%s_0.jpg" % ("c" * 16)))
          and os.path.isfile(os.path.join(hp, "frames", "keep.jpg"))
          and not os.path.isfile(qhp)
          and os.path.isfile(os.path.join(hp, "tie_break_suggestions.json")), r.stderr[-200:])


# ---- ROLLBACK-GUARD (#226) -------------------------------------------------------------------
def rollback_guard_tests(work):
    """Rollback failures are contained; merge records before it deletes.

    Fails on the pre-#226 code: an exception in a rollback propagates out of
    the worker (out of main() with --jobs 1, out of f.result() with --jobs N),
    so write_mapping() never runs and the remaining units are skipped; and
    --delete-export deletes the queue/sources before recording the
    suggestions, so a failed write loses everything.
    """
    import unittest.mock as mock
    import undo as und
    MERGE = os.path.join(SCRIPTS, "merge_tie_break.py")
    gd = os.path.join(work, "rb_guard")
    os.makedirs(gd, exist_ok=True)

    def mkfile(name, data):
        p = os.path.join(gd, name)
        with open(p, "wb") as fh:
            fh.write(data)
        return p

    f1 = mkfile("u1_a.bin", b"first file of the unit")
    f2 = mkfile("u1_b.bin", b"second file of the unit")
    d1, d2 = f1 + ".moved", f2 + ".moved"
    pairs = [({"path": f1, "sha256": sha_of(f1)}, d1),
             ({"path": f2, "sha256": sha_of(f2)}, d2)]
    real_move = ap.move_file

    def fail_forward_and_back(src, dst, digest):
        if src == f2:
            raise RuntimeError("injected forward failure")
        if src == d1:
            raise RuntimeError("injected rollback failure")
        return real_move(src, dst, digest)

    # the old code lets the rollback exception escape the worker (and then
    # main()); catch it here so the whole suite survives a fail-before run.
    try:
        with mock.patch.object(ap, "move_file", side_effect=fail_forward_and_back):
            done, err = ap.apply_unit_pairs({"id": "u1"}, pairs)
    except RuntimeError as e:
        done, err = "raised", e
    check("rollback-guard: apply_unit_pairs contains a rollback failure (no raise)",
          done is None and err is not None and "ROLLBACK FAILED" in str(err)
          and "injected forward failure" in str(err)
          and "injected rollback failure" in str(err),
          "done=%r err=%r" % (done, err))
    check("rollback-guard: split unit is reported with its content intact (nothing lost silently)",
          not os.path.lexists(d2) and os.path.isfile(f2)
          and os.path.isfile(d1) and sha_of(d1) == pairs[0][0]["sha256"],
          snap(gd))

    r1 = {"dst": d1, "src": f1, "sha256": pairs[0][0]["sha256"]}
    r2 = {"dst": d2, "src": f2, "sha256": sha_of(f2)}
    real_move(f2, d2, r2["sha256"])

    def fail_restore_and_back(src, dst, digest):
        if src == d2:
            raise RuntimeError("injected restore failure")
        if dst == d1:
            raise RuntimeError("injected rollback failure")
        return real_move(src, dst, digest)

    try:
        with mock.patch.object(ap, "move_file", side_effect=fail_restore_and_back):
            done, err = und.restore_unit([r1, r2])
    except RuntimeError as e:
        done, err = "raised", e
    check("rollback-guard: restore_unit contains a rollback failure (no raise)",
          done is None and err is not None and "ROLLBACK FAILED" in str(err),
          "done=%r err=%r" % (done, err))

    # merge records the suggestions BEFORE deleting the export: a failed write
    # (simulated here by a directory at the suggestions path) leaves the
    # export intact and refuses with exit 2; the old code deleted first and
    # crashed with a traceback.
    me = os.path.join(work, "rb_merge")
    os.makedirs(os.path.join(me, "frames"), exist_ok=True)
    with open(os.path.join(me, ".tie-break-export"), "w", encoding="utf-8") as fh:
        json.dump({"tool": "media-sensitive-tie-break"}, fh)
    frame = os.path.join(me, "frames", "%s_0.jpg" % ("d" * 16))
    img(frame)
    mq = write_json(os.path.join(me, "review_queue.json"),
                    {"schema": 1, "tool": "media-sensitive-tie-break", "units": [{"id": "u1"}]})
    write_json(os.path.join(me, "review_sources.json"), {"units": []})
    mv = write_json(os.path.join(work, "rb_verdicts.json"), {"verdicts": [
        {"id": "u1", "verdict": "adult", "confidence": 0.9, "model": "m"}]})
    os.makedirs(os.path.join(me, "tie_break_suggestions.json"))
    r = sh([sys.executable, "-I", MERGE, mq, mv, "--delete-export"])
    check("rollback-guard: merge write failure keeps the export and refuses exit 2 (no traceback)",
          r.returncode == 2 and "Traceback" not in r.stderr
          and os.path.isfile(mq)
          and os.path.isfile(os.path.join(me, "review_sources.json"))
          and os.path.isfile(frame),
          "rc=%s out=%s err=%s" % (r.returncode, r.stdout[-200:], r.stderr[-200:]))
    shutil.rmtree(os.path.join(me, "tie_break_suggestions.json"))

    r = sh([sys.executable, "-I", MERGE, mq, mv, "--delete-export"])
    sugg = os.path.join(me, "tie_break_suggestions.json")
    check("rollback-guard: merge records suggestions first, then deletes the export",
          r.returncode == 0 and os.path.isfile(sugg)
          and not os.path.isfile(mq)
          and not os.path.isfile(os.path.join(me, "review_sources.json"))
          and not os.path.exists(os.path.join(me, "frames"))
          and not os.path.exists(sugg + ".tmp"),
          "rc=%s out=%s err=%s" % (r.returncode, r.stdout[-200:], r.stderr[-200:]))


# ---- apply / undo ----------------------------------------------------------------------------
def sha_of(path):
    with open(path, "rb") as fh:
        return hashlib.sha256(fh.read()).hexdigest()


def snap(root):
    """{relative path (forward slashes): sha256} of every file under root."""
    out = {}
    for d, _, files in os.walk(root):
        for n in files:
            p = os.path.join(d, n)
            out[os.path.relpath(p, root).replace(os.sep, "/")] = sha_of(p)
    return out


def put(root, rel, data):
    p = os.path.join(root, *rel.split("/"))  # canonical separators (a bare join keeps mixed `a/b` on Windows)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "wb") as fh:
        fh.write(data)
    old(p)
    return p


def frec(root, rel, role):
    p = os.path.join(root, *rel.split("/"))  # canonical separators (a bare join keeps mixed `a/b` on Windows)
    st = os.stat(p)
    return {"path": p, "rel": os.path.relpath(p, root), "role": role, "size": st.st_size, "mtime_ns": st.st_mtime_ns,
            "sha256": sha_of(p)}


def mkplan(path, root, units, references=()):
    us = []
    for i, (tier, files, sides, extra) in enumerate(units):
        u = {"id": "u%d" % i, "tier": tier, "files": [frec(root, f, r) for f, r in files],
             "sidecars": [frec(root, s, "sidecar") for s in sides], "frames": [], "notes": []}
        u.update(extra)
        us.append(u)
    plan = {"schema": 1, "tool": "media-sensitive", "version": "t", "settings": {"references": list(references)},
            "summary": {}, "units": us, "skipped": []}
    write_json(path, plan)
    return plan


def run_apply(args):
    return sh([sys.executable, "-I", os.path.join(SCRIPTS, "apply.py")] + args)


def run_undo(args):
    return sh([sys.executable, "-I", os.path.join(SCRIPTS, "undo.py")] + args)


def token_of(r):
    t = [l.split()[-1] for l in r.stdout.splitlines() if "Confirmation token" in l]
    return t[0] if t else None


def apply_tests(work):
    def world(name):
        w = os.path.join(work, name)
        lib, out = os.path.join(w, "lib"), os.path.join(w, "out")
        os.makedirs(out)
        put(lib, "2021/IMG_0001.jpg", b"still-1")
        put(lib, "2021/IMG_0001.mov", b"live-1")
        put(lib, "2021/IMG_0001.xmp", b"<x1/>")
        put(lib, "2021/IMG_0001.jpg.json", b"{}")
        put(lib, "misc/solo.jpg", b"solo")
        put(lib, "misc/review.jpg", b"rev")
        put(lib, "misc/clean.jpg", b"clean")
        units = [("sensitive", [("2021/IMG_0001.jpg", "image"), ("2021/IMG_0001.mov", "video")],
                  ["2021/IMG_0001.xmp", "2021/IMG_0001.jpg.json"], {"capture_date": "2021-05-01T12:00:00"}),
                 ("sensitive", [("misc/solo.jpg", "image")], [], {}),
                 ("review", [("misc/review.jpg", "image")], [], {}),
                 ("safe", [("misc/clean.jpg", "image")], [], {})]
        plan = os.path.join(out, "plan.json")
        mkplan(plan, lib, units)
        return lib, out, plan, os.path.join(w, "dest")

    # dry run changes nothing
    lib, out, plan, dest = world("a1")
    before = snap(lib)
    jr = os.path.join(out, "journal.jsonl")
    r = run_apply([plan, "--disposition", "rename"])
    check("dry run is the default: prints the plan, changes nothing",
          r.returncode == 0 and "[dry-run]" in r.stdout and snap(lib) == before and not os.path.exists(jr),
          r.stdout + r.stderr)
    run_apply([plan, "--disposition", "quarantine", "--dest", dest])
    check("dry run (quarantine) creates nothing", snap(lib) == before and not os.path.exists(dest))
    r = run_apply([plan])
    check("disposition is mandatory (the agent must ask)", r.returncode != 0)

    # rename
    r = run_apply([plan, "--disposition", "rename", "--apply"])
    after = snap(lib)
    check("rename: every unit member gets .nsfw (still, Live Photo video, xmp, json sidecar)",
          r.returncode == 0 and all(k in after for k in (
              "2021/IMG_0001.nsfw.jpg", "2021/IMG_0001.nsfw.mov", "2021/IMG_0001.nsfw.xmp",
              "2021/IMG_0001.nsfw.jpg.json", "misc/solo.nsfw.jpg")), r.stdout + r.stderr)
    check("rename: only the selected tier (sensitive) is touched",
          "misc/review.jpg" in after and "misc/clean.jpg" in after and len(after) == len(before))
    check("rename: content byte-identical", sorted(after.values()) == sorted(before.values()))
    check("journal.jsonl and mapping.csv written",
          os.path.isfile(jr) and os.path.isfile(os.path.join(out, "mapping.csv"))
          and sum(1 for _ in open(os.path.join(out, "mapping.csv"))) == 6)
    r = run_apply([plan, "--disposition", "rename", "--apply"])
    check("rename is idempotent: second run changes nothing, no .nsfw.nsfw",
          r.returncode == 0 and snap(lib) == after and not any(".nsfw.nsfw" in k for k in snap(lib)), r.stdout)
    plan2 = os.path.join(out, "plan2.json")  # a plan made AFTER the rename (names already marked)
    mkplan(plan2, lib, [("sensitive", [("misc/solo.nsfw.jpg", "image")], [], {})])
    r = run_apply([plan2, "--disposition", "rename", "--apply", "--journal", os.path.join(out, "j2.jsonl")])
    check("rename: already-marked name is left alone", r.returncode == 0 and snap(lib) == after, r.stdout)
    r = run_undo([jr])
    check("undo of rename: byte-identical round trip", r.returncode == 0 and snap(lib) == before, r.stdout)
    r = run_undo([jr])
    check("undo twice is harmless", r.returncode == 0 and snap(lib) == before)

    run_apply([plan, "--disposition", "rename", "--tiers", "sensitive,review", "--apply"])
    check("--tiers sensitive,review includes review but never safe",
          "misc/review.nsfw.jpg" in snap(lib) and "misc/clean.jpg" in snap(lib))
    run_undo([jr])

    only = os.path.join(out, "review.csv")
    with open(only, "w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["tier", "path", "decision (keep / sensitive)"])
        w.writerow(["review", os.path.join(lib, "misc", "review.jpg"), "sensitive"])
        w.writerow(["review", os.path.join(lib, "misc", "solo.jpg"), "keep"])
    run_apply([plan, "--disposition", "rename", "--only", only, "--apply"])
    s = snap(lib)
    check("--only: exactly the rows the user marked `sensitive`",
          "misc/review.nsfw.jpg" in s and "misc/solo.jpg" in s and "2021/IMG_0001.jpg" in s)
    run_undo([jr])
    check("undo after --only restores everything", snap(lib) == before)

    # move
    r = run_apply([plan, "--disposition", "move", "--dest", dest, "--apply"])
    ds = snap(dest)
    check("move: unit kept together under _sensivel/<capture year>/, sidecars included",
          r.returncode == 0 and all(k in ds for k in (
              "_sensivel/2021/IMG_0001.jpg", "_sensivel/2021/IMG_0001.mov", "_sensivel/2021/IMG_0001.xmp",
              "_sensivel/2021/IMG_0001.jpg.json")), r.stdout)
    check("move: no capture date in the plan -> sem-data (never invented)", "_sensivel/sem-data/solo.jpg" in ds)
    check("move: originals gone, others untouched",
          "2021/IMG_0001.jpg" not in snap(lib) and "misc/review.jpg" in snap(lib))
    check("move: folder permissions inherited (no 0700)",
          (os.stat(os.path.join(dest, "_sensivel")).st_mode & 0o777) == (os.stat(dest).st_mode & 0o777))
    r = run_undo([jr])
    check("undo of move: byte-identical, destination folders removed",
          r.returncode == 0 and snap(lib) == before and not os.path.exists(os.path.join(dest, "_sensivel")), r.stdout)

    # quarantine + purge
    r = run_apply([plan, "--disposition", "quarantine", "--dest", dest, "--apply"])
    ds = snap(dest)
    check("quarantine: _sensivel/_quarentena/<relative path>, sidecars included",
          r.returncode == 0 and all(k in ds for k in (
              "_sensivel/_quarentena/2021/IMG_0001.jpg", "_sensivel/_quarentena/2021/IMG_0001.xmp",
              "_sensivel/_quarentena/2021/IMG_0001.mov", "_sensivel/_quarentena/misc/solo.jpg")), r.stdout)
    r = run_undo([jr])
    check("undo of quarantine: byte-identical", snap(lib) == before and r.returncode == 0, r.stdout)
    run_apply([plan, "--disposition", "quarantine", "--dest", dest, "--apply"])
    r = run_apply(["--purge-quarantine", "--journal", jr])
    tok = token_of(r)
    check("purge without --yes lists, prints a token and deletes nothing",
          r.returncode == 2 and tok and len(snap(dest)) == 5, r.stdout)
    r = run_apply(["--purge-quarantine", "--journal", jr, "--yes"])
    check("purge with --yes but no token -> refused, nothing deleted",
          r.returncode == 1 and len(snap(dest)) == 5, r.stdout)
    r = run_apply(["--purge-quarantine", "--journal", jr, "--yes", "--confirm", "deadbeef"])
    check("purge with a wrong token -> refused", r.returncode == 1 and len(snap(dest)) == 5)
    r = run_apply(["--purge-quarantine", "--journal", jr, "--confirm", tok])
    check("purge with a token but no --yes -> refused", r.returncode == 2 and len(snap(dest)) == 5)
    stray = put(dest, "_sensivel/_quarentena/not_in_journal.jpg", b"stray")
    tok = token_of(run_apply(["--purge-quarantine", "--journal", jr]))
    r = run_apply(["--purge-quarantine", "--journal", jr, "--yes", "--confirm", tok])
    check("purge deletes only journal-recorded files (a stray file is kept)",
          r.returncode == 0 and os.path.exists(stray) and len(snap(dest)) == 1, r.stdout)
    r = run_undo([jr])
    check("undo after purge reports what cannot be restored",
          "cannot be restored" in r.stdout and "solo.jpg" in r.stdout and "IMG_0001" in r.stdout, r.stdout)

    # a quarantined file modified afterwards is never purged and blocks its unit's undo
    lib, out, plan, dest = world("a2")
    jr = os.path.join(out, "journal.jsonl")
    run_apply([plan, "--disposition", "quarantine", "--dest", dest, "--apply"])
    q = os.path.join(dest, "_sensivel", "_quarentena", "misc", "solo.jpg")
    with open(q, "ab") as fh:
        fh.write(b"edited")
    tok = token_of(run_apply(["--purge-quarantine", "--journal", jr]))
    run_apply(["--purge-quarantine", "--journal", jr, "--yes", "--confirm", tok])
    check("purge never deletes a file changed since quarantine", os.path.exists(q))
    r = run_undo([jr])
    check("undo refuses a unit whose target changed since apply (kept, listed)",
          r.returncode == 1 and "changed since apply" in r.stdout and os.path.exists(q), r.stdout)

    # collisions
    lib, out, plan, dest = world("a3")
    put(lib, "misc/solo.nsfw.jpg", b"someone else")
    put(lib, "2021/IMG_0001.nsfw.xmp", b"occupied")
    before = snap(lib)
    r = run_apply([plan, "--disposition", "rename", "--apply"])
    check("collision: both units refused and listed, nothing overwritten or half-renamed",
          r.returncode == 3 and "REFUSED 2" in r.stdout and snap(lib) == before, r.stdout)
    os.remove(os.path.join(lib, "misc", "solo.nsfw.jpg"))
    r = run_apply([plan, "--disposition", "rename", "--apply"])
    s = snap(lib)
    check("collision: only the colliding unit is refused, the other one proceeds",
          r.returncode == 3 and "misc/solo.nsfw.jpg" in s and "2021/IMG_0001.jpg" in s, r.stdout)
    put(dest, "_sensivel/sem-data/review.jpg", b"x")
    r = run_apply([plan, "--disposition", "move", "--dest", dest, "--tiers", "sensitive,review", "--apply"])
    check("move collision refuses the unit, never overwrites",
          r.returncode == 3 and sha_of(os.path.join(dest, "_sensivel", "sem-data", "review.jpg")) ==
          hashlib.sha256(b"x").hexdigest() and "misc/review.jpg" in snap(lib), r.stdout)

    # stale plan
    lib, out, plan, dest = world("a4")
    put(lib, "misc/solo.jpg", b"edited!")  # size changed
    before = snap(lib)
    r = run_apply([plan, "--disposition", "rename", "--apply"])
    check("stale plan (size changed): whole run refused, nothing touched",
          r.returncode == 1 and "stale" in r.stdout and snap(lib) == before and
          not os.path.exists(os.path.join(out, "journal.jsonl")), r.stdout)
    lib, out, plan, dest = world("a5")
    p = os.path.join(lib, "misc", "solo.jpg")
    put(lib, "misc/solo.jpg", b"SOLO")  # same size, different bytes
    os.utime(p, ns=(json.load(open(plan))["units"][1]["files"][0]["mtime_ns"],) * 2)
    r = run_apply([plan, "--disposition", "rename", "--apply"])
    check("stale plan (same size and mtime, different bytes): caught by SHA-256",
          r.returncode == 1 and "content changed" in r.stdout and os.path.exists(p), r.stdout)
    lib, out, plan, dest = world("a6")
    os.remove(os.path.join(lib, "misc", "solo.jpg"))
    r = run_apply([plan, "--disposition", "rename", "--apply"])
    check("stale plan (file missing) refused", r.returncode == 1 and "missing" in r.stdout)

    # placeholder side (P1, issue #228): a file evicted between scan and
    # apply (same size/mtime, cloud placeholder attributes) is refused with
    # a `cloud placeholder` reason and never hashed (hashing it would
    # trigger the download). Fail-before: the old preflight passed the
    # size/mtime gate and hashed the flagged file, reporting `content
    # changed` instead of refusing as a placeholder.
    lib, out, plan, dest = world("a6ph")
    p = os.path.join(lib, "misc", "solo.jpg")
    real_stat = os.stat
    RECALL = 0x00400000
    FIELDS = ("st_mode", "st_ino", "st_dev", "st_nlink", "st_uid",
              "st_gid", "st_size", "st_atime", "st_mtime", "st_ctime",
              "st_atime_ns", "st_mtime_ns", "st_ctime_ns",
              "st_blocks", "st_flags", "st_file_attributes")

    def fake_stat(path, *a, **k):
        s = real_stat(path, *a, **k)
        if os.path.realpath(path) == os.path.realpath(p):
            d = {f: getattr(s, f, 0) for f in FIELDS}
            d.update(st_file_attributes=RECALL)
            return _types.SimpleNamespace(**d)
        return s

    with open(plan, encoding="utf-8") as fh:
        units = json.load(fh)["units"]
    unit = next(u for u in units if u["files"][0]["path"] == p)
    with _mock.patch.object(os, "stat", side_effect=fake_stat):
        probs = ap.preflight(unit, {}, [], ())
    check("evicted placeholder refused before any hash (no content read)",
          any("cloud placeholder" in x for x in probs), " ".join(probs))
    opened = []
    real_open = open

    def spy_open(path, *a, **k):
        opened.append(os.path.realpath(path))
        return real_open(path, *a, **k)

    import builtins as _builtins
    with _mock.patch.object(os, "stat", side_effect=fake_stat):
        with _mock.patch.object(_builtins, "open", side_effect=spy_open):
            probs2 = ap.preflight(unit, {}, [], ())
    check("evicted placeholder triggers zero file opens",
          any("cloud placeholder" in x for x in probs2) and os.path.realpath(p) not in opened,
          "opened=%r probs=%r" % (opened, probs2))

    # photoslibrary + reference folders
    w = os.path.join(work, "a7")
    lib, out = os.path.join(w, "lib"), os.path.join(w, "out")
    os.makedirs(out)
    put(lib, "Old.photoslibrary/originals/p.jpg", b"p")
    put(lib, "ref/r.jpg", b"r")
    put(lib, "ok/o.jpg", b"o")
    plan = os.path.join(out, "plan.json")
    mkplan(plan, lib, [("sensitive", [("Old.photoslibrary/originals/p.jpg", "image")], [], {})])
    before = snap(lib)
    r = run_apply([plan, "--disposition", "rename", "--apply"])
    check("*.photoslibrary path refused", r.returncode == 1 and "Photos library" in r.stdout and snap(lib) == before)
    mkplan(plan, lib, [("sensitive", [("ref/r.jpg", "image")], [], {}), ("sensitive", [("ok/o.jpg", "image")], [], {})])
    r = run_apply([plan, "--disposition", "rename", "--reference", os.path.join(lib, "ref"), "--apply"])
    check("reference folder never touched (run refused)",
          r.returncode == 1 and "reference folder" in r.stdout and snap(lib) == before)
    mkplan(plan, lib, [("sensitive", [("ok/o.jpg", "image")], [], {})], references=[os.path.join(lib, "ok")])
    r = run_apply([plan, "--disposition", "rename", "--apply"])
    check("reference folders recorded in the plan settings are honoured", r.returncode == 1 and snap(lib) == before)
    r = run_apply([plan, "--disposition", "move", "--dest", os.path.join(lib, "Old.photoslibrary"), "--apply"])
    check("--dest inside a Photos library refused", r.returncode != 0 and snap(lib) == before)
    r = run_apply([plan, "--disposition", "rename", "--tiers", "safe"])
    check("--tiers refuses `safe`", r.returncode != 0)


def undo_tmp_ownership_tests(work):
    """SEC-R02-07 (#493): undo removes only the tokenized temp path registered
    by apply; legacy journals never delete an unknown
    `<dst>.media-sensitive-tmp`; apply's copy path uses a unique O_EXCL temp."""
    import undo as und  # noqa: F401 - imported for parity with other unit checks
    base = os.path.join(work, "undo493")
    os.makedirs(base)

    def pending_rec(srcp, dstp, tmp=None):
        st = os.stat(srcp)
        rec = {"action": "pending", "dir": "apply", "disposition": "move",
               "unit": "u1", "role": "still", "src": srcp, "dst": dstp,
               "sha256": sha_of(srcp), "size": st.st_size, "time": "2026-01-01T00:00:00"}
        if tmp is not None:
            rec["tmp"] = tmp
        return rec

    # legacy pending: pre-existing user file at the old fixed suffix is preserved + reported
    w = os.path.join(base, "legacy_file")
    os.makedirs(w)
    src = put(w, "src.jpg", b"intact-src")
    dst = os.path.join(w, "dst.jpg")
    user = dst + ".media-sensitive-tmp"
    with open(user, "wb") as fh:
        fh.write(b"PRE-EXISTING USER FILE")
    jr = os.path.join(w, "journal.jsonl")
    with open(jr, "w", encoding="utf-8") as fh:
        fh.write(json.dumps(pending_rec(src, dst)) + "\n")
    r = run_undo([jr])
    check("undo493: legacy pending preserves user <dst>.media-sensitive-tmp and reports",
          r.returncode != 0 and os.path.isfile(user) and not os.path.islink(user)
          and open(user, "rb").read() == b"PRE-EXISTING USER FILE"
          and not os.path.exists(dst) and open(src, "rb").read() == b"intact-src"
          and "kept" in (r.stdout + r.stderr),
          "rc=%s out=%s" % (r.returncode, (r.stdout + r.stderr)[-300:]))

    # legacy pending: a planted symlink at the fixed suffix is preserved, never followed
    w = os.path.join(base, "legacy_link")
    os.makedirs(w)
    src = put(w, "src.jpg", b"intact-src")
    dst = os.path.join(w, "dst.jpg")
    victim = put(w, "victim.txt", b"SECRET-VICTIM")
    user = dst + ".media-sensitive-tmp"
    try:
        os.symlink(victim, user)
        have_link = True
    except OSError:
        have_link = False
    if have_link:
        jr = os.path.join(w, "journal.jsonl")
        with open(jr, "w", encoding="utf-8") as fh:
            fh.write(json.dumps(pending_rec(src, dst)) + "\n")
        r = run_undo([jr])
        check("undo493: legacy pending preserves fixed-suffix symlink, target intact",
              r.returncode != 0 and os.path.islink(user)
              and open(victim, "rb").read() == b"SECRET-VICTIM"
              and "kept" in (r.stdout + r.stderr),
              "rc=%s out=%s" % (r.returncode, (r.stdout + r.stderr)[-300:]))
    else:
        print("skip undo493 legacy symlink case (cannot create symlinks here)")
        check("undo493: legacy pending preserves fixed-suffix symlink (symlink unavailable: skipped)", True)

    # legacy pending with equal SHA still removes dst (normal copy-undo flow)
    w = os.path.join(base, "legacy_sha")
    os.makedirs(w)
    data = b"same-copy-bytes"
    src = put(w, "src.jpg", data)
    dst = put(w, "dst.jpg", data)
    user = dst + ".media-sensitive-tmp"
    with open(user, "wb") as fh:
        fh.write(b"USER")
    jr = os.path.join(w, "journal.jsonl")
    with open(jr, "w", encoding="utf-8") as fh:
        fh.write(json.dumps(pending_rec(src, dst)) + "\n")
    r = run_undo([jr])
    check("undo493: legacy pending with equal SHA removes dst, keeps source and unknown suffix",
          r.returncode == 0 and not os.path.exists(dst)
          and os.path.isfile(src) and open(src, "rb").read() == data
          and os.path.isfile(user) and open(user, "rb").read() == b"USER",
          "rc=%s out=%s" % (r.returncode, (r.stdout + r.stderr)[-300:]))

    # legacy pending move-back (dst present, src missing) still restores src
    w = os.path.join(base, "legacy_moveback")
    os.makedirs(w)
    data = b"moved-bytes"
    src = os.path.join(w, "src.jpg")
    dst = put(w, "dst.jpg", data)
    # sha in pending must match dst: build from a temp file then remove it
    tmp_src = put(w, "_ref.jpg", data)
    rec = pending_rec(tmp_src, dst)
    rec["src"] = src
    os.unlink(tmp_src)
    jr = os.path.join(w, "journal.jsonl")
    with open(jr, "w", encoding="utf-8") as fh:
        fh.write(json.dumps(rec) + "\n")
    r = run_undo([jr])
    check("undo493: legacy pending move-back restores src when dst is intact",
          r.returncode == 0 and os.path.isfile(src) and not os.path.exists(dst)
          and open(src, "rb").read() == data,
          "rc=%s out=%s" % (r.returncode, (r.stdout + r.stderr)[-300:]))

    # new pending: removes only the registered tokenized temp; user files stay
    w = os.path.join(base, "registered")
    os.makedirs(w)
    src = put(w, "src.jpg", b"intact-src")
    dst = os.path.join(w, "dst.jpg")
    tmp = dst + ".media-sensitive-0123456789abcdef.tmp"
    with open(tmp, "wb") as fh:
        fh.write(b"partial-copy")
    fixed_user = dst + ".media-sensitive-tmp"
    with open(fixed_user, "wb") as fh:
        fh.write(b"PRE-EXISTING USER FILE")
    other_tmp = dst + ".media-sensitive-fedcba9876543210.tmp"
    with open(other_tmp, "wb") as fh:
        fh.write(b"UNRELATED USER FILE")
    jr = os.path.join(w, "journal.jsonl")
    with open(jr, "w", encoding="utf-8") as fh:
        fh.write(json.dumps(pending_rec(src, dst, tmp=tmp)) + "\n")
    r = run_undo([jr])
    check("undo493: registered tokenized temp is cleaned, user temps untouched",
          r.returncode == 0 and not os.path.lexists(tmp)
          and os.path.isfile(fixed_user)
          and open(fixed_user, "rb").read() == b"PRE-EXISTING USER FILE"
          and os.path.isfile(other_tmp)
          and open(other_tmp, "rb").read() == b"UNRELATED USER FILE"
          and open(src, "rb").read() == b"intact-src" and not os.path.exists(dst),
          "rc=%s out=%s" % (r.returncode, (r.stdout + r.stderr)[-300:]))

    # new pending with a symlink at the registered tmp path: keep, report, never follow
    w = os.path.join(base, "registered_link")
    os.makedirs(w)
    src = put(w, "src.jpg", b"intact-src")
    dst = os.path.join(w, "dst.jpg")
    victim = put(w, "victim.txt", b"SECRET-VICTIM")
    tmp = dst + ".media-sensitive-0123456789abcdef.tmp"
    try:
        os.symlink(victim, tmp)
        have_link = True
    except OSError:
        have_link = False
    if have_link:
        jr = os.path.join(w, "journal.jsonl")
        with open(jr, "w", encoding="utf-8") as fh:
            fh.write(json.dumps(pending_rec(src, dst, tmp=tmp)) + "\n")
        r = run_undo([jr])
        check("undo493: registered temp symlink is kept (not followed), reported",
              r.returncode != 0 and os.path.islink(tmp)
              and open(victim, "rb").read() == b"SECRET-VICTIM"
              and "kept" in (r.stdout + r.stderr),
              "rc=%s out=%s" % (r.returncode, (r.stdout + r.stderr)[-300:]))
    else:
        print("skip undo493 registered symlink case (cannot create symlinks here)")
        check("undo493: registered temp symlink kept (symlink unavailable: skipped)", True)

    # apply copy path: unique tokenized temp does not collide with the old fixed suffix
    w = os.path.join(base, "copy_unique")
    os.makedirs(w)
    data = b"copy-unique-bytes"
    src = put(w, "src.jpg", data)
    dst = os.path.join(w, "out", "dst.jpg")
    os.makedirs(os.path.dirname(dst))
    fixed_user = dst + ".media-sensitive-tmp"
    with open(fixed_user, "wb") as fh:
        fh.write(b"PRE-EXISTING USER FILE")
    real_same = ap.same_device
    err = None
    ap.same_device = lambda a, b: False
    try:
        ap.move_file(src, dst, hashlib.sha256(data).hexdigest())
    except Exception as exc:  # noqa: BLE001 - report as check failure
        err = exc
    finally:
        ap.same_device = real_same
    left = sorted(os.listdir(os.path.dirname(dst)))
    check("undo493: apply copy uses unique tokenized temp, leaves fixed-suffix user file",
          err is None and os.path.isfile(dst) and open(dst, "rb").read() == data
          and not os.path.exists(src) and open(fixed_user, "rb").read() == b"PRE-EXISTING USER FILE"
          and left == ["dst.jpg", "dst.jpg.media-sensitive-tmp"],
          "err=%r left=%s" % (err, left))

    # pre-planted symlink at the generated tokenized temp name: O_EXCL refuses, never follows
    w = os.path.join(base, "copy_planted")
    os.makedirs(w)
    data = b"planted-bytes"
    src = put(w, "src.jpg", data)
    dst = os.path.join(w, "dst.jpg")
    victim = put(w, "victim.txt", b"SECRET-VICTIM")
    secrets_mod = getattr(ap, "secrets", None)
    make_tmp = getattr(ap, "make_tmp_path", None)
    if secrets_mod is None or make_tmp is None:
        check("undo493: pre-planted tokenized-temp symlink refused by O_EXCL, not followed",
              False, "missing tokenized temp helpers")
    else:
        real_same, real_token = ap.same_device, secrets_mod.token_hex
        err = None
        planted = None
        ap.same_device = lambda a, b: False
        secrets_mod.token_hex = lambda n: "0123456789abcdef"
        try:
            planted = make_tmp(dst)
            try:
                os.symlink(victim, planted)
            except OSError:
                planted = None
            if planted is None:
                print("skip undo493 O_EXCL symlink case (cannot create symlinks here)")
                check("undo493: pre-planted tokenized-temp symlink refused (symlink unavailable: skipped)", True)
            else:
                try:
                    ap.move_file(src, dst, hashlib.sha256(data).hexdigest())
                except Exception as exc:  # noqa: BLE001 - report as check failure
                    err = exc
                check("undo493: pre-planted tokenized-temp symlink refused by O_EXCL, not followed",
                      isinstance(err, RuntimeError) and "temporary file exists" in str(err)
                      and os.path.islink(planted) and open(victim, "rb").read() == b"SECRET-VICTIM"
                      and not os.path.exists(dst) and os.path.isfile(src)
                      and open(src, "rb").read() == data,
                      "err=%r planted=%s" % (err, planted))
        finally:
            ap.same_device, secrets_mod.token_hex = real_same, real_token

    # killed apply journals the exact tokenized temp; undo resolves the pending run
    w = os.path.join(base, "killed_apply")
    lib, out = os.path.join(w, "lib"), os.path.join(w, "out")
    os.makedirs(out)
    put(lib, "a.jpg", b"a-bytes")
    put(lib, "b.jpg", b"b-bytes")
    plan = os.path.join(out, "plan.json")
    mkplan(plan, lib, [("sensitive", [("a.jpg", "image")], [], {}),
                       ("sensitive", [("b.jpg", "image")], [], {})])
    jr = os.path.join(out, "journal.jsonl")
    env = dict(os.environ, MEDIA_SENSITIVE_APPLY_KILL_AFTER="1")
    r = sh([sys.executable, "-I", os.path.join(SCRIPTS, "apply.py"), plan,
            "--disposition", "rename", "--apply", "--progress", "off"], env=env)
    recs = [json.loads(l) for l in open(jr, encoding="utf-8") if l.strip()]
    pend = [x for x in recs if x.get("action") == "pending"]
    owned = [x for x in pend if isinstance(x.get("tmp"), str)
             and ap.is_own_tmp_path(x["dst"], x["tmp"])]
    check("undo493: killed apply pending records carry unique tokenized tmp paths",
          r.returncode == 1 and len(pend) == 2 and len(owned) == 2
          and len({x["tmp"] for x in owned}) == 2
          and all(x["tmp"] != x["dst"] + ".media-sensitive-tmp" for x in owned),
          "rc=%s pend=%r" % (r.returncode, pend))
    ru = run_undo([jr, "--progress", "off"])
    check("undo493: undo resolves killed apply run and restores originals",
          ru.returncode == 0 and os.path.isfile(os.path.join(lib, "a.jpg"))
          and os.path.isfile(os.path.join(lib, "b.jpg"))
          and not os.path.exists(os.path.join(lib, "a.nsfw.jpg"))
          and open(os.path.join(lib, "a.jpg"), "rb").read() == b"a-bytes"
          and open(os.path.join(lib, "b.jpg"), "rb").read() == b"b-bytes",
          "rc=%s out=%s" % (ru.returncode, (ru.stdout + ru.stderr)[-300:]))


    # legacy pending (no tmp field) + stray fixed-suffix file: the evidence
    # must survive compaction so apply refuses instead of silently proceeding
    w = os.path.join(base, "legacy_evidence")
    os.makedirs(w)
    src = put(w, "src.jpg", b"intact-src")
    dst = os.path.join(w, "dst.jpg")
    stray = dst + ".media-sensitive-tmp"
    with open(stray, "wb") as fh:
        fh.write(b"MAYBE USER FILE")
    rec = pending_rec(src, dst)
    jr = os.path.join(w, "journal.jsonl")
    with open(jr, "w", encoding="utf-8") as fh:
        fh.write(json.dumps(rec) + "\n")
    ev = ap._pending_evidence(rec)
    dropped = ap.compact_covered_pendings(jr)
    kept = [json.loads(l) for l in open(jr, encoding="utf-8") if l.strip()]
    check("undo493: legacy pending with stray fixed-suffix temp is evidence and survives compaction",
          isinstance(ev, str) and "legacy" in ev and os.path.isfile(stray)
          and dropped == 0 and len(kept) == 1 and kept[0].get("action") == "pending",
          "ev=%r dropped=%r kept=%r" % (ev, dropped, kept))

def takeout_index_tests(work):
    """#509: the Takeout matcher index is built once per folder by
    build_units/claim_takeout_jsons and stem_groups, with identical claims."""
    import medialib as ml
    import scan as sc
    from collections import defaultdict

    d = os.path.join(work, "tk509_flat")
    os.makedirs(d)
    n = 2000
    media = [(d, os.path.join(d, "IMG_%05d.jpg" % i)) for i in range(n)]
    side = {"IMG_%05d.jpg.json" % i: (d, os.path.join(d, "IMG_%05d.jpg.json" % i))
            for i in range(n)}
    real_pre = ml.takeout_precompute
    calls = []

    def spy_pre(names):
        calls.append(1)
        return real_pre(names)

    ml.takeout_precompute = spy_pre
    try:
        units, others, _stats = ml.build_units({d: {"media": media, "side": side}}, {}, None)
    finally:
        ml.takeout_precompute = real_pre
    check("509: build_units builds the Takeout index once for a 2000-file flat folder",
          len(calls) == 1 and len(units) == n and not others
          and all(u["takeout"] == u["main"] + ".json" for u in units),
          "calls=%d units=%d others=%d" % (len(calls), len(units), len(others)))

    # batching keeps claims/ambiguous identical to direct matcher calls
    names = ["A.jpg.json", "A.jpg.supplemental-metadata (1).json",
             "B.jpg.supplemental-metadata.json", "C.jpg(1).json",
             "C.jpg.supplemental-metadata.json"]
    atoms = [{"path": os.path.join(d, nm), "takeout_name": None}
             for nm in ("A.jpg", "A (1).jpg", "B.nsfw.jpg", "C.jpg", "C (1).jpg")]
    ref_atoms = [{"path": a["path"], "takeout_name": None} for a in atoms]
    ref_claims = defaultdict(list)
    for a in ref_atoms:
        p = a["path"]
        tj = ml.takeout_json_for(p, names)
        if not tj and ml.has_nsfw_marker(os.path.basename(p)):
            tj = ml.takeout_json_for(os.path.join(os.path.dirname(p),
                                                  ml.strip_nsfw_marker(os.path.basename(p))), names)
        if tj:
            ref_claims[tj].append(a)
    ref_amb = []
    for tj, xs in sorted(ref_claims.items()):
        if len(xs) > 1:
            low = ml.nfc(tj).lower()
            xs = [a for a in xs if any(low.startswith(ml.nfc(b).lower() + ".") for b in
                                       (os.path.basename(a["path"]),
                                        ml.strip_nsfw_marker(os.path.basename(a["path"]))))]
        if len(xs) == 1:
            xs[0]["takeout_name"] = tj
        else:
            ref_amb.append(tj)
    amb = ml.claim_takeout_jsons(atoms, names)
    check("509: batched claim_takeout_jsons keeps the same claims and ambiguous list",
          amb == ref_amb
          and [a["takeout_name"] for a in atoms] == [a["takeout_name"] for a in ref_atoms],
          "amb=%r ref=%r atoms=%r ref=%r" % (
              amb, ref_amb, [a["takeout_name"] for a in atoms],
              [a["takeout_name"] for a in ref_atoms]))

    # sidecar_claimants index returns the same ordered atoms as the scan path
    atoms2 = [{"path": os.path.join(d, nm), "stem": ml.base_stem(os.path.join(d, nm))}
              for nm in ("A.jpg", "A.nsfw.jpg", "IMG_1234.HEIC", "B.jpg")]
    probes = ("A.jpg.xmp", "A.xmp", "img_1234.xmp", "IMG_O1234.AAE", "B.nsfw.jpg.xmp", "none.xmp")
    idx_fn = getattr(ml, "sidecar_claimant_index", None)
    if idx_fn is None:
        check("509: sidecar_claimants index matches the per-sidecar scan", False,
              "missing sidecar_claimant_index")
    else:
        idx = idx_fn(atoms2)
        check("509: sidecar_claimants index matches the per-sidecar scan",
              all([a["path"] for a in ml.sidecar_claimants(nm, atoms2, index=idx)]
                  == [a["path"] for a in ml.sidecar_claimants(nm, atoms2)] for nm in probes))

    # stem_groups builds the folder index once for 1000 media + 1000 JSON files
    sg_files = []
    for i in range(1000):
        sg_files.append((d, os.path.join(d, "S_%05d.jpg" % i)))
        sg_files.append((d, os.path.join(d, "S_%05d.jpg.json" % i)))
    calls.clear()
    ml.takeout_precompute = spy_pre
    try:
        groups = sc.stem_groups(sg_files)
    finally:
        ml.takeout_precompute = real_pre
    check("509: stem_groups builds the Takeout index once per folder (1000 media+JSON)",
          len(calls) == 1 and len(groups) == 1000
          and all(len(g["sidecars"]) == 1 and g["sidecars"][0] == g["members"][0] + ".json"
                  for g in groups),
          "calls=%d groups=%d" % (len(calls), len(groups)))

    # find_excluded reuses precomputed groups instead of rebuilding them
    rdir = os.path.join(work, "tk509_reuse")
    put(rdir, "r1.jpg", b"r1")
    put(rdir, "r1.jpg.json", b"{}")
    rf = [(rdir, os.path.join(rdir, "r1.jpg")), (rdir, os.path.join(rdir, "r1.jpg.json"))]
    rg = sc.stem_groups(rf)
    real_sg, real_exif = sc.stem_groups, sc.exiftool_batched
    sg_calls = []
    sc.stem_groups = lambda files: sg_calls.append(1) or real_sg(files)
    sc.exiftool_batched = lambda *a, **k: {}
    try:
        try:
            sc.find_excluded(rf, cache=None, min_age_s=0, groups=rg)
            reused = not sg_calls
        except TypeError:
            reused = False
    finally:
        sc.stem_groups, sc.exiftool_batched = real_sg, real_exif
    check("509: find_excluded reuses precomputed stem_groups (no rebuild)", reused,
          "sg_calls=%d" % len(sg_calls))


def sec_r02_tests(work):
    """SEC-R02-01/02/03 (#434/#435/#436) behavioral fail-before tests.

    - #434 apply reference/dest guards resolve symlinks + NFC + casefold.
    - #435 scan refuses --out/--cache/--state-file inside *.photoslibrary before
      touching anything, and never follows a file symlink into a bundle.
    - #436 fetch_models.download uses an exclusive hidden temp and refuses a
      pre-planted predictable .part symlink/file; streaming is size-capped.
    """
    # ---- SEC-R02-01: apply reference/destination aliases -------------------------------
    w = os.path.join(work, "r02_434")
    lib, ref, out = os.path.join(w, "lib"), os.path.join(w, "ref"), os.path.join(w, "out")
    os.makedirs(out)
    put(lib, "src/b.jpg", b"adult-b" * 20)
    put(ref, "keep/r.jpg", b"adult-r" * 20)
    pl = os.path.join(out, "plan.json")
    mkplan(pl, lib, [("sensitive", [("src/b.jpg", "image")], [], {})])
    before_lib, before_ref = snap(lib), snap(ref)
    have_link = True
    destlink = os.path.join(w, "destlink")
    try:
        os.symlink(ref, destlink)
    except OSError:
        have_link = False  # no symlink privilege (Windows without dev mode): skip link cases
    if have_link:
        r = run_apply([pl, "--disposition", "move", "--dest", destlink,
                       "--reference", ref, "--apply"])
        check("SEC-R02-01 --dest symlink to --reference refused, nothing moved",
              r.returncode != 0 and "reference folder" in (r.stdout + r.stderr)
              and snap(lib) == before_lib and snap(ref) == before_ref
              and not os.path.exists(os.path.join(ref, "_sensivel"))
              and not os.path.exists(os.path.join(out, "journal.jsonl")),
              (r.stdout + r.stderr)[-500:])
    else:
        print("skip SEC-R02-01 symlink --dest case (cannot create symlinks here)")
        check("SEC-R02-01 --dest symlink to --reference refused (symlink unavailable: skipped)", True)

    rlib = os.path.join(w, "reflib")
    put(rlib, "ref/keep/r.jpg", b"adult-r" * 20)
    rpl = os.path.join(out, "plan_refsym.json")
    mkplan(rpl, rlib, [("sensitive", [("ref/keep/r.jpg", "image")], [], {})])
    before_rlib = snap(rlib)
    if have_link:
        reflink = os.path.join(w, "reflink")
        os.symlink(os.path.join(rlib, "ref"), reflink)
        r = run_apply([rpl, "--disposition", "rename", "--reference", reflink, "--apply"])
        check("SEC-R02-01 --reference via symlink still protects its files",
              r.returncode != 0 and "reference folder" in (r.stdout + r.stderr)
              and snap(rlib) == before_rlib
              and not any(".nsfw" in k for k in snap(rlib)),
              (r.stdout + r.stderr)[-500:])
    else:
        print("skip SEC-R02-01 symlink --reference case (cannot create symlinks here)")
        check("SEC-R02-01 --reference via symlink still protects its files (symlink unavailable: skipped)", True)

    # Case-variant reference: fail-closed on case-insensitive volumes (P11).
    case_ref = os.path.join(rlib, "REF")  # real folder is rlib/ref; same folder on macOS/Windows
    r = run_apply([rpl, "--disposition", "rename", "--reference", case_ref, "--apply"])
    check("SEC-R02-01 --reference case variant still protects its files",
          r.returncode != 0 and "reference folder" in (r.stdout + r.stderr)
          and snap(rlib) == before_rlib and not any(".nsfw" in k for k in snap(rlib)),
          (r.stdout + r.stderr)[-500:])

    # Normal move still works with the canonicalized checks.
    oklib, okdest = os.path.join(w, "oklib"), os.path.join(w, "dest-ok")
    put(oklib, "src/b.jpg", b"normal-b" * 20)
    okpl = os.path.join(out, "plan_ok.json")
    mkplan(okpl, oklib, [("sensitive", [("src/b.jpg", "image")], [], {})])
    r = run_apply([okpl, "--disposition", "move", "--dest", okdest, "--reference", ref, "--apply"])
    moved = os.path.join(okdest, "_sensivel", "sem-data", "b.jpg")
    check("SEC-R02-01 normal move still works",
          r.returncode == 0 and os.path.isfile(moved) and not os.path.islink(moved)
          and sha_of(moved) == hashlib.sha256(b"normal-b" * 20).hexdigest()
          and not os.path.exists(os.path.join(oklib, "src", "b.jpg")),
          (r.stdout + r.stderr)[-500:])

    # ---- SEC-R02-02: scan photoslibrary guards + link policy ---------------------------
    w = os.path.join(work, "r02_435")
    slib, bundle = os.path.join(w, "lib"), os.path.join(w, "X.photoslibrary")
    img(os.path.join(slib, "a.jpg"))
    img(os.path.join(bundle, "originals", "secret.jpg"))
    mock = write_json(os.path.join(w, "mock.json"), {"files": {
        "a.jpg": {"det_core": 0.02, "second": 0.05},
        "secret.jpg": {"det_core": 0.9, "second": 0.9},
        "alias.jpg": {"det_core": 0.9, "second": 0.9}}})
    before_bundle = tree(bundle)

    out_b = os.path.join(bundle, "out")
    r = scan([slib], out_b, mock, ["--min-age", "0", "--cache", ""])
    check("SEC-R02-02 scan --out inside *.photoslibrary refused before writing",
          r.returncode != 0 and "Photos library" in (r.stdout + r.stderr)
          and not os.path.exists(out_b) and tree(bundle) == before_bundle,
          (r.stdout + r.stderr)[-400:])

    cache_b = os.path.join(bundle, "shared.sqlite3")
    out_c = os.path.join(w, "out_cache")
    r = scan([slib], out_c, mock, ["--min-age", "0", "--cache", cache_b])
    check("SEC-R02-02 scan --cache inside *.photoslibrary refused before creating sqlite",
          r.returncode != 0 and "Photos library" in (r.stdout + r.stderr)
          and not os.path.exists(cache_b) and not os.path.exists(cache_b + "-wal")
          and not os.path.exists(cache_b + "-shm")
          and not os.path.exists(out_c) and tree(bundle) == before_bundle,
          (r.stdout + r.stderr)[-400:])

    state_b = os.path.join(bundle, "state.json")
    out_s = os.path.join(w, "out_state")
    r = scan([slib], out_s, mock, ["--min-age", "0", "--cache", "",
                                   "--state-file", state_b])
    check("SEC-R02-02 scan --state-file inside *.photoslibrary refused before writing pointer",
          r.returncode != 0 and "Photos library" in (r.stdout + r.stderr)
          and not os.path.exists(state_b) and not os.path.exists(out_s)
          and tree(bundle) == before_bundle,
          (r.stdout + r.stderr)[-400:])

    if have_link:
        alias = os.path.join(slib, "alias.jpg")
        os.symlink(os.path.join(bundle, "originals", "secret.jpg"), alias)
        before_slib = tree(slib)
        out_l = os.path.join(w, "out_link")
        r = scan([slib], out_l, mock, ["--min-age", "0", "--cache", ""])
        plan_l = plan_of(out_l) if os.path.isfile(os.path.join(out_l, "plan.json")) else {"units": [], "skipped": []}
        names = [os.path.basename(f["path"]) for u in plan_l["units"] for f in u["files"]]
        sk = {os.path.basename(s["path"]): s["reason"] for s in plan_l.get("skipped", [])}
        check("SEC-R02-02 file symlink into bundle never scanned/hashed",
              r.returncode == 0 and "alias.jpg" not in names and "secret.jpg" not in names
              and "a.jpg" in names,
              "rc=%s names=%s err=%s" % (r.returncode, names, r.stderr[-300:]))
        check("SEC-R02-02 symlink file recorded as skipped (not followed)",
              "alias.jpg" in sk and "symlink" in sk["alias.jpg"].lower(), str(sk))
        check("SEC-R02-02 symlink scan leaves library and bundle untouched",
              tree(slib) == before_slib and tree(bundle) == before_bundle)
    else:
        print("skip SEC-R02-02 symlink file case (cannot create symlinks here)")
        check("SEC-R02-02 file symlink into bundle never scanned/hashed (symlink unavailable: skipped)", True)
        check("SEC-R02-02 symlink file recorded as skipped (symlink unavailable: skipped)", True)
        check("SEC-R02-02 symlink scan leaves library and bundle untouched (symlink unavailable: skipped)", True)

    # apply journal inside a bundle must also be refused before writing/renaming.
    wa = os.path.join(work, "r02_435_apply")
    alib, aout = os.path.join(wa, "lib"), os.path.join(wa, "out")
    os.makedirs(aout)
    put(alib, "b.jpg", b"apply-b")
    apl = os.path.join(aout, "plan.json")
    mkplan(apl, alib, [("sensitive", [("b.jpg", "image")], [], {})])
    aboundle = os.path.join(wa, "Y.photoslibrary")
    os.makedirs(aboundle)
    jb = os.path.join(aboundle, "journal.jsonl")
    before_alib = snap(alib)
    r = run_apply([apl, "--disposition", "rename", "--apply", "--journal", jb])
    check("SEC-R02-02 apply --journal inside *.photoslibrary refused before writing",
          r.returncode != 0 and "Photos library" in (r.stdout + r.stderr)
          and not os.path.exists(jb) and snap(alib) == before_alib,
          (r.stdout + r.stderr)[-400:])

    # ---- SEC-R02-03: fetch_models exclusive hidden temp + size cap ---------------------
    w = os.path.join(work, "r02_436")
    os.makedirs(w)
    srcmodel = os.path.join(w, "model.bin")
    data = b"model-bytes" * 200
    with open(srcmodel, "wb") as fh:
        fh.write(data)
    msha, msize = hashlib.sha256(data).hexdigest(), len(data)
    from pathlib import Path
    uri = Path(srcmodel).as_uri()
    victim = os.path.join(w, "victim.txt")
    with open(victim, "wb") as fh:
        fh.write(b"SECRET-VICTIM")
    d1 = os.path.join(w, "models", "fake")
    os.makedirs(d1)
    dest = os.path.join(d1, "fake.onnx")
    part = dest + ".part"
    if have_link:
        os.symlink(victim, part)
        raised = False
        try:
            fm.download(uri, dest, msha, msize)
        except ValueError:
            raised = True
        check("SEC-R02-03 planted .part symlink is refused fail-closed",
              raised, "no exception raised")
        check("SEC-R02-03 planted .part symlink leaves victim intact",
              open(victim, "rb").read() == b"SECRET-VICTIM")
        check("SEC-R02-03 planted .part symlink never becomes dest",
              not os.path.lexists(dest))
        check("SEC-R02-03 planted .part symlink itself is left untouched",
              os.path.islink(part) and os.path.samefile(part, victim))
        if os.path.lexists(part):
            os.unlink(part)
        if os.path.islink(dest):
            os.unlink(dest)
    else:
        print("skip SEC-R02-03 planted symlink case (cannot create symlinks here)")
        for label in ("is refused fail-closed", "leaves victim intact",
                      "never becomes dest", "itself is left untouched"):
            check("SEC-R02-03 planted .part symlink %s (symlink unavailable: skipped)" % label, True)

    ok = True
    try:
        fm.download(uri, dest, msha, msize)
    except Exception as exc:  # noqa: BLE001 - report, do not crash the suite
        ok = False
        print("SEC-R02-03 normal download error: %r" % (exc,))
    check("SEC-R02-03 normal download creates a regular dest with pinned SHA and no temp left",
          ok and os.path.isfile(dest) and not os.path.islink(dest)
          and fm.sha256_file(dest) == msha and os.listdir(d1) == ["fake.onnx"],
          "entries=%s" % os.listdir(d1))

    d2 = os.path.join(w, "models", "over")
    os.makedirs(d2)
    dest2 = os.path.join(d2, "over.onnx")
    seen = []
    raised = False
    try:
        fm.download(uri, dest2, msha, msize - 1, progress=lambda done, tot: seen.append(done))
    except ValueError as exc:
        raised = "exceeds" in str(exc)
    check("SEC-R02-03 oversize stream is aborted at the pinned size cap",
          raised and not seen and not os.path.lexists(dest2) and os.listdir(d2) == [],
          "raised=%s seen=%s entries=%s" % (raised, seen, os.listdir(d2)))

    if have_link:
        cli_models = os.path.join(w, "cli_models")
        cdest = os.path.join(cli_models, "fake", "fake.onnx")
        os.makedirs(os.path.dirname(cdest))
        cpart = cdest + ".part"
        os.symlink(victim, cpart)
        man = write_json(os.path.join(w, "manifest.json"), {"models": [{
            "name": "fake", "role": "detector", "default": True, "status": "ready",
            "filename": "fake.onnx", "urls": [uri], "sha256": msha, "size": msize,
            "licence": "TEST", "disclosure": "test"}]})
        r = sh([sys.executable, "-I", os.path.join(SCRIPTS, "fetch_models.py"),
                "--manifest", man, "--models-dir", cli_models, "--yes"])
        check("SEC-R02-03 fetch CLI refuses planted .part symlink, victim intact",
              r.returncode == 1 and "temporary download path" in (r.stdout + r.stderr)
              and open(victim, "rb").read() == b"SECRET-VICTIM"
              and not os.path.lexists(cdest),
              "rc=%s out=%s" % (r.returncode, (r.stdout + r.stderr)[-300:]))
        if os.path.lexists(cpart):
            os.unlink(cpart)
        if os.path.islink(cdest):
            os.unlink(cdest)
        r = sh([sys.executable, "-I", os.path.join(SCRIPTS, "fetch_models.py"),
                "--manifest", man, "--models-dir", cli_models, "--yes"])
        check("SEC-R02-03 fetch CLI normal download still works (regular dest, pinned SHA)",
              r.returncode == 0 and os.path.isfile(cdest) and not os.path.islink(cdest)
              and fm.sha256_file(cdest) == msha,
              "rc=%s out=%s" % (r.returncode, (r.stdout + r.stderr)[-300:]))
    else:
        print("skip SEC-R02-03 CLI planted symlink case (cannot create symlinks here)")
        check("SEC-R02-03 fetch CLI refuses planted .part symlink, victim intact (symlink unavailable: skipped)", True)
        check("SEC-R02-03 fetch CLI normal download still works (symlink unavailable: skipped)", True)


XMP = ('<x:xmpmeta xmlns:x="adobe:ns:meta/"><rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">'
       '<rdf:Description xmlns:photoshop="http://ns.adobe.com/photoshop/1.0/" photoshop:DateCreated="%s"/>'
       '</rdf:RDF></x:xmpmeta>')


def date_tests(work):
    """S03b: capture date in scan.py (medialib.resolve_date) -> move lands in YYYY/; atomic no-overwrite."""
    if not shutil.which("exiftool"):
        print("skip date tests (exiftool absent)")
        return
    w = os.path.join(work, "dt")
    lib, out, dest = os.path.join(w, "lib"), os.path.join(w, "out"), os.path.join(w, "dest")
    d = os.path.join(lib, "box")
    img(os.path.join(d, "exif_only.jpg"))
    img(os.path.join(d, "sidecar_wins.jpg"))
    img(os.path.join(d, "IMG_20210501_123456.jpg"))
    img(os.path.join(d, "nodate.jpg"))
    for f, v in (("exif_only.jpg", "2020:06:07 08:09:10"), ("sidecar_wins.jpg", "2019:01:02 03:04:05")):
        r = sh(["exiftool", "-q", "-overwrite_original", "-DateTimeOriginal=" + v, os.path.join(d, f)])
        assert r.returncode == 0, r.stderr
        old(os.path.join(d, f))
    side = os.path.join(d, "sidecar_wins.xmp")
    with open(side, "w", encoding="utf-8") as fh:
        fh.write(XMP % "2022-03-04T10:11:12")
    old(side)
    names = ("exif_only", "sidecar_wins", "IMG_20210501_123456", "nodate")
    mock = write_json(os.path.join(w, "mock.json"), {"files": {
        n + ".jpg": {"det_core": 0.8, "second": 0.7} for n in names}})
    r = scan([lib], out, mock, ["--tz", "UTC"])
    check("date: scan runs", r.returncode == 0, r.stderr[-300:])
    plan = plan_of(out)
    by = {os.path.basename(u["files"][0]["path"]): u for u in plan["units"]}
    check("date: capture_date from EXIF", by["exif_only.jpg"]["capture_date"] == "2020-06-07T08:09:10"
          and by["exif_only.jpg"]["date_source"] == "EXIF DateTimeOriginal", str(by["exif_only.jpg"]["capture_date"]))
    check("date: XMP sidecar wins over EXIF", by["sidecar_wins.jpg"]["capture_date"] == "2022-03-04T10:11:12"
          and by["sidecar_wins.jpg"]["date_source"].startswith("sidecar"), str(by["sidecar_wins.jpg"]))
    check("date: from filename", by["IMG_20210501_123456.jpg"]["capture_date"] == "2021-05-01T12:34:56"
          and by["IMG_20210501_123456.jpg"]["date_source"] == "filename", str(by["IMG_20210501_123456.jpg"]))
    check("date: none -> null (never invented, mtime ignored)",
          by["nodate.jpg"]["capture_date"] is None and by["nodate.jpg"]["date_source"] is None)
    r = sh([sys.executable, "-I", os.path.join(SCRIPTS, "apply.py"), os.path.join(out, "plan.json"),
            "--disposition", "move", "--dest", dest, "--apply"])
    got = {os.path.relpath(os.path.join(dd, f), dest).replace(os.sep, "/") for dd, _, fs in os.walk(dest) for f in fs}
    want = {"_sensivel/2020/exif_only.jpg", "_sensivel/2022/sidecar_wins.jpg", "_sensivel/2022/sidecar_wins.xmp",
            "_sensivel/2021/IMG_20210501_123456.jpg", "_sensivel/sem-data/nodate.jpg"}
    check("date: move files units under YYYY/ (sem-data/ when unknown)", r.returncode == 0 and want <= got,
          r.stdout + r.stderr + str(sorted(got)))

    # atomic no-overwrite: the destination appears between the check and the write
    w2 = os.path.join(work, "dt2")
    real_same, real_sha = ap.same_device, ap.sha256

    def fresh(name):
        src, dst = os.path.join(w2, name, "src.bin"), os.path.join(w2, name, "out", "dst.bin")
        os.makedirs(os.path.dirname(src))
        with open(src, "wb") as fh:
            fh.write(b"source")
        return src, dst, hashlib.sha256(b"source").hexdigest()

    def squat(dst):
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        with open(dst, "wb") as fh:
            fh.write(b"someone else")

    def intact(src, dst):
        return open(src, "rb").read() == b"source" and open(dst, "rb").read() == b"someone else" \
            and not [f for f in os.listdir(os.path.dirname(dst)) if f.endswith("-tmp")]

    src, dst, dg = fresh("link")
    ap.same_device = lambda a, b: (squat(dst), True)[1]
    try:
        ap.move_file(src, dst, dg)
        ok = False
    except RuntimeError:
        ok = intact(src, dst)
    finally:
        ap.same_device = real_same
    check("no-overwrite: dst appears before os.link -> refused, nothing lost", ok)

    src, dst, dg = fresh("copy")
    ap.same_device = lambda a, b: False
    calls = []
    ap.sha256 = lambda p: (calls.append(p), squat(dst) if len(calls) == 1 else None, real_sha(p))[2]
    try:
        ap.move_file(src, dst, dg)
        ok = False
    except RuntimeError:
        ok = intact(src, dst)
    finally:
        ap.same_device, ap.sha256 = real_same, real_sha
    check("no-overwrite: dst appears during the copy path -> refused, tmp cleaned", ok)

    src, dst, dg = fresh("nolink")
    real_link = os.link

    def nolink(a, b):
        raise OSError(1, "Operation not permitted")
    os.link = nolink
    try:
        ap.move_file(src, dst, dg)
    finally:
        os.link = real_link
    check("no hard links (EPERM): falls back to exclusive copy, verified, source removed",
          open(dst, "rb").read() == b"source" and not os.path.exists(src)
          and os.listdir(os.path.dirname(dst)) == ["dst.bin"])

    src, dst, dg = fresh("plain")
    ap.move_file(src, dst, dg)
    check("move_file same device: link + verify + unlink", open(dst, "rb").read() == b"source"
          and not os.path.exists(src) and os.stat(dst).st_nlink == 1)


def photos_guard():
    guard = subprocess.run([sys.executable, "-I", os.path.join(ROOT, "tests", "test_photos_guard.py")],
                           capture_output=True, text=True)
    print(guard.stdout, end="")
    check("X01 Photos-library guard tests (test_photos_guard.py)", guard.returncode == 0, guard.stdout[-800:])




# ---- Live Photo / HEIC exclusion (user rule 2026-12-10) -----------------------------------------
HEIC_BYTES = b"\0\0\0\x18ftypheic\0\0\0\0mif1heic" + b"\0" * 64


def declutter_skip_tests(work):
    """#638: sensitive scan skips `_declutter/` like the sibling output folders."""
    root = os.path.join(work, "declskip_lib")
    out = os.path.join(work, "declskip_out")
    img(os.path.join(root, "plain.jpg"))
    img(os.path.join(root, "_declutter", "junk.jpg"))
    img(os.path.join(root, "_sensivel", "secret.jpg"))
    mock = write_json(os.path.join(work, "declskip_mock.json"),
                      {"files": {"plain.jpg": {"det_core": 0.0, "second": 0.0},
                                 "junk.jpg": {"det_core": 0.0, "second": 0.0},
                                 "secret.jpg": {"det_core": 0.0, "second": 0.0}}})
    r = scan([root], out, mock=mock)
    check("declskip: scan exits 0", r.returncode == 0, (r.stdout + r.stderr)[-400:])
    if r.returncode == 0:
        plan = plan_of(out)
        names = {os.path.basename(f["path"]) for u in plan["units"]
                 for f in u["files"]}
        check("declskip: _declutter/_sensivel never listed",
              "plain.jpg" in names and "junk.jpg" not in names
              and "secret.jpg" not in names, str(names))


def exclusion_tests(work):
    root = os.path.join(work, "excl_lib")
    out = os.path.join(work, "excl_out")
    log = os.path.join(work, "excl_calls.jsonl")
    put(root, "pic.heic", HEIC_BYTES)
    put(root, "UPPER.HEIC", HEIC_BYTES)
    put(root, "renamed.jpg", HEIC_BYTES)            # HEIC content, .jpg name
    img(os.path.join(root, "livej.jpg"))             # JPG + MOV Live pair
    vid(os.path.join(root, "livej.mov"), dur=2)
    sh(["exiftool", "-q", "-overwrite_original", "-Keys:ContentIdentifier=AAAA-1111", os.path.join(root, "livej.mov")])
    old(os.path.join(root, "livej.mov"))
    put(root, "liveh.heic", HEIC_BYTES)              # HEIC + MOV Live pair
    vid(os.path.join(root, "liveh.mov"), dur=2)
    sh(["exiftool", "-q", "-overwrite_original", "-Keys:ContentIdentifier=BBBB-2222", os.path.join(root, "liveh.mov")])
    old(os.path.join(root, "liveh.mov"))
    vid(os.path.join(root, "orphan_motion.mov"), dur=2)  # motion file whose still is elsewhere
    sh(["exiftool", "-q", "-overwrite_original", "-Keys:ContentIdentifier=CCCC-3333", os.path.join(root, "orphan_motion.mov")])
    old(os.path.join(root, "orphan_motion.mov"))
    img(os.path.join(root, "plain.jpg"))
    vid(os.path.join(root, "plain.mp4"), dur=2)
    plain, excl_names = {"plain.jpg", "plain.mp4"}, ["pic.heic", "UPPER.HEIC", "renamed.jpg", "livej.jpg",
                                                     "livej.mov", "liveh.heic", "liveh.mov", "orphan_motion.mov"]
    hot = {"det_core": 0.9, "second": 0.9}
    mock = write_json(os.path.join(work, "excl_mock.json"), {"call_log": log,
                      "files": {n: hot for n in excl_names + sorted(plain)}})
    before = snap(root)
    r = scan([root], out, mock=mock)
    check("excl: scan ok", r.returncode == 0, r.stdout + r.stderr)
    with open(log, encoding="utf-8") as fh:
        calls = [json.loads(l) for l in fh if l.strip()]
    keys = {c["key"] for c in calls}
    check("excl: classifier only saw plain files", keys == plain, str(keys))
    check("excl: plain files reached the classifier", len(calls) >= 2)
    plan = plan_of(out)
    ex = {os.path.basename(e["path"]): e for e in plan["excluded"]}
    check("excl: every Live/HEIC file listed as excluded", sorted(ex) == sorted(excl_names), str(sorted(ex)))
    check("excl: reason string", all(e["reason"] == "user rule: Live Photo/HEIC" for e in ex.values()))
    check("excl: renamed HEIC caught by content", "content" in ex["renamed.jpg"]["detail"])
    check("excl: plan summary count", plan["summary"]["excluded"] == len(excl_names))
    unit_names = {os.path.basename(f["path"]) for u in plan["units"] for f in u["files"]}
    check("excl: only plain files are units", unit_names == plain, str(unit_names))
    thumbs = os.listdir(os.path.join(out, "thumbs"))
    ids = {u["id"] for u in plan["units"]}
    check("excl: thumbnails only for plain units", len(thumbs) >= 1 and all(t[:-4] in ids for t in thumbs), str(thumbs))
    with open(os.path.join(out, "summary.txt"), encoding="utf-8") as fh:
        summ = fh.read()
    check("excl: summary.txt count", "excluded      : %d" % len(excl_names) in summ, summ)
    with open(os.path.join(out, "report.html"), encoding="utf-8") as fh:
        html_ = fh.read()
    check("excl: report.html has no excluded file or thumb", not any(n in html_ for n in excl_names)
          and html_.count("<img") == len(thumbs))
    check("excl: scan left the library untouched", snap(root) == before)

    # apply/undo refuse excluded paths even if the plan or review.csv is edited
    heic = os.path.join(root, "pic.heic")
    forged = os.path.join(work, "forged_plan.json")
    mkplan(forged, root, [("sensitive", [("pic.heic", "image")], [], {})])      # no `excluded` list at all
    r = run_apply([forged, "--disposition", "rename", "--apply"])
    check("excl: apply refuses a HEIC forged into the plan", r.returncode == 1 and "never touched" in r.stdout, r.stdout)
    forged2 = os.path.join(work, "forged_plan2.json")
    p2 = mkplan(forged2, root, [("sensitive", [("livej.jpg", "image"), ("livej.mov", "video")], [], {})])
    p2["excluded"] = [{"path": os.path.join(root, "livej.jpg"), "reason": "x"}]
    write_json(forged2, p2)
    r = run_apply([forged2, "--disposition", "rename", "--apply"])
    check("excl: apply refuses a plan-listed excluded file", r.returncode == 1, r.stdout)
    r = run_apply([os.path.join(out, "plan.json"), "--disposition", "rename", "--tiers", "sensitive,review", "--apply"])
    check("excl: real plan applies only plain files (no excluded unit exists)", r.returncode == 0 and
          all(not os.path.exists(os.path.join(root, n)) is False for n in excl_names), r.stdout)
    csvp = os.path.join(work, "edited_review.csv")
    with open(csvp, "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["tier", "path", "decision (keep / sensitive)"])
        w.writerow(["review", os.path.join(root, "liveh.mov"), "sensitive"])
    r = run_apply([os.path.join(out, "plan.json"), "--disposition", "rename", "--only", csvp, "--apply"])
    check("excl: review.csv row of an excluded file is refused", r.returncode == 1 and "excluded" in r.stdout, r.stdout + r.stderr)
    jr = os.path.join(work, "excl_journal.jsonl")
    with open(jr, "w", encoding="utf-8") as fh:
        fh.write(json.dumps({"action": "apply", "unit": "u", "src": heic, "dst": heic + ".x", "sha256": "0",
                             "disposition": "rename", "role": "image", "time": "t"}) + "\n")
    r = run_undo([jr])
    check("excl: undo refuses an excluded path in the journal", r.returncode == 1 and "REFUSED" in r.stdout, r.stdout)
    check("excl: Live/HEIC files never changed", all(snap(root).get(n) == before[n] for n in excl_names))

    # #238 P4/P6: a fresh same-stem file is never read, and its settled
    # same-stem sibling waits with it (reused camera counter: IMG_1234.jpg
    # settled years ago + IMG_1234.MOV still syncing share the stem key).
    # On the old code the exclusion read the fresh file and let the settled
    # one through (fail-before: REUSE.jpg scanned while REUSE.mov waits).
    # NB: min-age is compared in whole minutes on the scan side but the stem
    # holdback must see the same "fresh": age the settled file well beyond the
    # window so only the intended member is fresh.
    rlib = os.path.join(work, "excl_reuse_lib")
    rout = os.path.join(work, "excl_reuse_out")
    rmock = write_json(os.path.join(work, "excl_reuse_mock.json"), {"files": {}})
    img(os.path.join(rlib, "REUSE.jpg"))
    old(os.path.join(rlib, "REUSE.jpg"), 120)
    vid(os.path.join(rlib, "REUSE.mov"), dur=2)
    os.utime(os.path.join(rlib, "REUSE.mov"), None)  # fresh: modified just now
    r = scan([rlib], rout, rmock, ["--min-age", "60"])
    rplan = plan_of(rout) if r.returncode == 0 else {"units": [], "skipped": []}
    runits = [os.path.basename(f["path"]) for u in rplan["units"] for f in u["files"]]
    rsk = {os.path.basename(s["path"]): s["reason"] for s in rplan.get("skipped", [])}
    check("excl: reused-counter pair waits together (settled file not scanned solo)",
          r.returncode == 0 and "REUSE.jpg" not in runits and "REUSE.mov" not in runits,
          str(runits) + str(sorted(rsk.items())))
    check("excl: settled sibling waits with the min-age reason",
          "modified less" in rsk.get("REUSE.jpg", "")
          and "modified less" in rsk.get("REUSE.mov", ""),
          str(sorted(rsk.items())))

    # #294: same folder+stem is not proof of the same capture (reused camera
    # counter). The propagated exclusion reason must keep the hit's detail and
    # say the membership is unverified. Fail-before: the old detail asserted
    # "unit member of an excluded file (REUSED3.heic)" with no caveat.
    clib = os.path.join(work, "excl_reuse_reason_lib")
    cout = os.path.join(work, "excl_reuse_reason_out")
    cmock = write_json(os.path.join(work, "excl_reuse_reason_mock.json"), {"files": {}})
    put(clib, "REUSED3.heic", HEIC_BYTES)
    img(os.path.join(clib, "REUSED3.jpg"))
    r = scan([clib], cout, cmock, ["--min-age", "0"])
    cplan = plan_of(cout) if r.returncode == 0 else {"excluded": []}
    cex = {os.path.basename(e["path"]): e for e in cplan.get("excluded", [])}
    check("excl: propagated reason keeps the hit detail + reused-counter caveat (#294)",
          r.returncode == 0 and set(cex) == {"REUSED3.heic", "REUSED3.jpg"}
          and "reused camera counter" in cex["REUSED3.jpg"]["detail"]
          and "REUSED3.heic" in cex["REUSED3.jpg"]["detail"],
          str(sorted((k, v.get("detail")) for k, v in cex.items())))


# ---- S08: one unit = one capture (shared builder, same rules as media-organize) ------
def grouping_tests(work):
    """Same stem is NOT evidence: files of different captures stay separate, provable
    pairs (short same-stem motion part, equal Takeout times, agreeing edited copy)
    stay together. All fixtures are S09-safe (no ContentIdentifier, no HEIC)."""
    lib = os.path.join(work, "grp_lib")
    out = os.path.join(work, "grp_out")

    def still(path, dto):
        img(path)
        if dto:
            r = sh(["exiftool", "-q", "-overwrite_original", "-DateTimeOriginal=" + dto, path])
            assert r.returncode == 0, r.stderr
            old(path)

    def motion(path, dur, dto=None):
        vid(path, dur=dur)
        if dto:
            r = sh(["exiftool", "-q", "-overwrite_original", "-DateTimeOriginal=" + dto, path])
            assert r.returncode == 0, r.stderr
            old(path)

    def takeout_pair(d, stem, ts_still, ts_video, dur=3):
        s, v = os.path.join(d, stem + ".jpg"), os.path.join(d, stem + ".mp4")
        img(s)
        old(s)
        vid(v, dur=dur)
        for p, ts in ((s, ts_still), (v, ts_video)):
            with open(p + ".supplemental-metadata.json", "w", encoding="utf-8") as fh:
                json.dump({"photoTakenTime": {"timestamp": str(ts)}}, fh)
            old(p + ".supplemental-metadata.json")

    # same stem, 3 years apart (both timed) -> 2 units; kind rule: JPG + PNG -> 2 units
    still(os.path.join(lib, "a", "S1a.jpg"), "2022:05:05 10:00:00")
    motion(os.path.join(lib, "a", "S1a.mp4"), dur=6, dto="2019:01:01 08:00:00")
    still(os.path.join(lib, "a", "S3.JPG"), "2021:07:07 07:07:07")
    still(os.path.join(lib, "a", "S3.PNG"), "2021:07:07 07:07:07")
    # short same-stem motion part without any capture time -> 1 unit (E1c)
    still(os.path.join(lib, "b", "S1b.jpg"), "2022:05:05 10:00:00")
    motion(os.path.join(lib, "b", "S1b.mp4"), dur=3)
    # Takeout: same stem, own jsons 3 years apart -> 2 units; equal json times -> 1 unit
    takeout_pair(os.path.join(lib, "t"), "T6", 1500000000, 1594608000)
    takeout_pair(os.path.join(lib, "t"), "T7", 1400000000, 1400000000)
    # edited copy with agreeing capture time joins; contradicting one stands alone
    still(os.path.join(lib, "e", "E5.jpg"), "2020:02:02 02:02:02")
    still(os.path.join(lib, "e", "E5-edited.jpg"), "2020:02:02 02:02:02")
    still(os.path.join(lib, "e", "E6.jpg"), "2020:03:03 03:03:03")
    still(os.path.join(lib, "e", "E6-editada.jpg"), "2021:03:03 03:03:03")

    names = ["S1a.jpg", "S1a.mp4", "S3.JPG", "S3.PNG", "S1b.jpg", "S1b.mp4",
             "T6.jpg", "T6.mp4", "T7.jpg", "T7.mp4",
             "E5.jpg", "E5-edited.jpg", "E6.jpg", "E6-editada.jpg"]
    mock = write_json(os.path.join(work, "grp_mock.json"),
                      {"files": {n: {"det_core": 0.0, "second": 0.0} for n in names}})
    r = scan([lib], out, mock, ["--min-age", "0"])
    check("S08: scan runs", r.returncode == 0, r.stderr[-300:] + r.stdout[-300:])
    plan = plan_of(out)
    units = [sorted(os.path.basename(f["path"]) for f in u["files"]) for u in plan["units"]]

    def unit_of(base):
        found = [u for u in units if base in u]
        return found[0] if len(found) == 1 else found

    check("S08: same stem 3 years apart -> 2 units", unit_of("S1a.jpg") == ["S1a.jpg"]
          and unit_of("S1a.mp4") == ["S1a.mp4"], str(units))
    check("S08: JPG + PNG same stem and time -> 2 units (kind rule)", unit_of("S3.JPG") == ["S3.JPG"]
          and unit_of("S3.PNG") == ["S3.PNG"], str(units))
    check("S08: short same-stem motion part, no Live ID -> 1 unit",
          unit_of("S1b.jpg") == ["S1b.jpg", "S1b.mp4"], str(units))
    check("S08: Takeout same stem, own jsons 3 years apart -> 2 units",
          unit_of("T6.jpg") == ["T6.jpg"] and unit_of("T6.mp4") == ["T6.mp4"], str(units))
    check("S08: Takeout pair with equal json times -> 1 unit",
          unit_of("T7.jpg") == ["T7.jpg", "T7.mp4"], str(units))
    check("S08: edited copy with agreeing time -> same unit",
          unit_of("E5.jpg") == ["E5-edited.jpg", "E5.jpg"], str(units))
    check("S08: edited copy with contradicting time -> own unit",
          unit_of("E6-editada.jpg") == ["E6-editada.jpg"] and unit_of("E6.jpg") == ["E6.jpg"],
          str(units))
    check("S08: every scanned file in exactly one unit",
          sorted(b for u in units for b in u) == sorted(names), str(units))


# ---- P1/P3: placeholders and fresh files are never read --------------------------------
def _sparse_base(work):
    """A temp dir on a filesystem that reports st_blocks == 0 for sparse files
    (tmpfs; ZFS reports 1 - environmental, like O06 L8). None if nowhere found."""
    for cand in (tempfile.gettempdir(), "/tmp", "/dev/shm"):
        try:
            d = tempfile.mkdtemp(prefix="ms-sparse-", dir=cand)
        except OSError:
            continue
        f = os.path.join(d, "probe")
        try:
            with open(f, "wb"):
                pass
            os.truncate(f, 2 << 20)
            st = os.lstat(f)
        except OSError:
            st = None
        finally:
            try:
                os.unlink(f)
            except OSError:
                pass
        if st is not None and st.st_size > 0 and getattr(st, "st_blocks", 1) == 0:
            return d
        try:
            os.rmdir(d)
        except OSError:
            pass
    return None


def placeholder_noread_tests(work):
    """P1: cloud placeholders (sparse dataless files) are never passed to exiftool
    (a read would trigger the download); P3: fresh files are not read for grouping
    either, and the whole unit waits. A logging exiftool shim in PATH records every
    path argument (direct argv since SEC-CORE-01 #390; `-@` argfile too for older
    copies): the placeholder must appear 0 times while a normal file is read (so a
    broken shim cannot fake the pass). Fails on the previous scan.py (placeholders
    went into `paths`). The placeholder needs a filesystem that reports st_blocks
    == 0 for sparse files; when none is found the placeholder assertions are
    skipped as environmental (like O06 L8). The logging shim is a POSIX shell
    script intercepted via PATH: on Windows executables need an extension, so the
    whole no-read test is skipped there with a reason."""
    if os.name == "nt":
        print("skip P1/P3 no-read test (PATH shell-shim interception is POSIX-only)")
        return
    if not shutil.which("exiftool"):
        check("P1: exiftool present for the no-read test", False, "exiftool not found")
        return
    real_exif = shutil.which("exiftool")
    sparse_base = _sparse_base(work)
    sparse_ok = sparse_base is not None
    lib_base = sparse_base or work
    lib = os.path.join(lib_base, "noread_lib")
    out = os.path.join(work, "noread_out")
    os.makedirs(lib, exist_ok=True)
    normal = os.path.join(lib, "N.jpg")
    img(normal)
    r = sh(["exiftool", "-q", "-overwrite_original", "-DateTimeOriginal=2021:06:06 06:06:06", normal])
    assert r.returncode == 0, r.stderr
    old(normal)
    ph = os.path.join(lib, "PH.jpg")
    with open(ph, "wb"):
        pass
    os.truncate(ph, 2 << 20)  # all-hole sparse stub, like an undownloaded placeholder
    old(ph)
    st = os.lstat(ph)
    if not sparse_ok or not (st.st_size > 0 and getattr(st, "st_blocks", 1) == 0):
        sparse_ok = False
        os.unlink(ph)  # no sparse support here: do not pollute the run
    young = os.path.join(lib, "young.jpg")
    img(young)
    os.utime(young, None)  # modified just now -> fresh under --min-age
    shimdir = os.path.join(work, "shim")
    os.makedirs(shimdir, exist_ok=True)
    log = os.path.join(work, "exiftool.log")
    # NB: exiftool_json passes paths as direct argv entries (no "-@" argfile since
    # SEC-CORE-01 #390); the shim logs every existing path argument it sees.
    with open(os.path.join(shimdir, "exiftool"), "w", encoding="utf-8") as fh:
        fh.write('#!/bin/sh\nprev=""\nfor a in "$@"; do\n'
                 '  if [ "$prev" = "-@" ]; then cat "$a" >> "$MS_EXIFLOG" 2>/dev/null\n'
                 '  elif [ -f "$a" ]; then printf "%%s\\n" "$a" >> "$MS_EXIFLOG" 2>/dev/null; fi\n'
                 '  prev="$a"\ndone\n'
                 'exec "%s" "$@"\n' % real_exif)
    os.chmod(os.path.join(shimdir, "exiftool"), 0o755)
    with open(log, "w", encoding="utf-8"):
        pass
    mock = write_json(os.path.join(work, "noread_mock.json"),
                      {"files": {"N.jpg": {"det_core": 0.9, "second": 0.9},
                                 "young.jpg": {"det_core": 0.0, "second": 0.0}}})
    # NB: HOME is left alone (the exiftool wrapper resolves its perl libs via
    # $HOME); XDG_CACHE_HOME points at temp so nothing lands in the real cache.
    env = dict(os.environ, PATH=shimdir + os.pathsep + os.environ.get("PATH", ""),
               MS_EXIFLOG=log, XDG_CACHE_HOME=os.path.join(work, "noread_home"))
    r = subprocess.run([sys.executable, "-I", os.path.join(SCRIPTS, "scan.py"), lib,
                        "--out", out, "--mock", mock, "--min-age", "60"],
                       capture_output=True, text=True, env=env)
    check("P1: scan runs with the logging exiftool shim", r.returncode == 0,
          r.stderr[-300:] + r.stdout[-300:])
    if r.returncode != 0:
        if sparse_base:
            shutil.rmtree(sparse_base, ignore_errors=True)
        return
    with open(log, encoding="utf-8") as fh:
        seen = fh.read()
    check("P1: normal file is read by exiftool (the shim observes reads)", "N.jpg" in seen, seen[-300:])
    if sparse_ok:
        check("P1: placeholder passed to exiftool 0 times", "PH.jpg" not in seen, seen[-500:])
    else:
        check("P1: placeholder never read (SKIPPED: no sparse-capable FS found)", True)
    plan = plan_of(out)
    units = [os.path.basename(f["path"]) for u in plan["units"] for f in u["files"]]
    if sparse_ok:
        check("P1: placeholder unit waits (not analysed)", "PH.jpg" not in units, str(units))
        sk = {s["path"]: s["reason"] for s in plan.get("skipped", [])}
        check("P1: placeholder skipped as not downloaded",
              any("PH.jpg" in p and "download" in sk[p] for p in sk), str(sk))
    check("P3: fresh unit waits (not analysed, whole unit held back)", "young.jpg" not in units, str(units))
    sk = {os.path.basename(s["path"]): s["reason"] for s in plan.get("skipped", [])}
    check("P3: fresh file skipped with the min-age reason", "modified less" in sk.get("young.jpg", ""), str(sk))
    check("P3: fresh file read 0 times by exiftool (#238: not even the S09 exclusion reads it)",
          "young.jpg" not in seen, seen[-500:])
    if sparse_base:
        shutil.rmtree(sparse_base, ignore_errors=True)


def win_placeholder_noread_tests(work):
    """PLACEHOLDER-WIN (#227): a member with Windows Cloud Files attributes is
    never passed to exiftool and its whole unit waits (skipped as not
    downloaded). The scan runs in-process with os.stat stubbed for the flagged
    file (attributes cannot be fabricated on a real file from a subprocess
    scan on Linux); exiftool calls are recorded, so a broken gate that read
    the placeholder cannot fake the pass. Fails on the previous scan.py
    (dateless/sparse-only gate): the flagged file was read and analysed."""
    import types
    import unittest.mock as mock
    sys.path.insert(0, SCRIPTS)
    import scan as sc
    lib = os.path.join(work, "winph_lib")
    out = os.path.join(work, "winph_out")
    os.makedirs(lib, exist_ok=True)
    normal = os.path.join(lib, "N.jpg")
    img(normal)
    r = sh(["exiftool", "-q", "-overwrite_original",
            "-DateTimeOriginal=2021:06:06 06:06:06", normal])
    assert r.returncode == 0, r.stderr
    ph = os.path.join(lib, "PH.jpg")
    img(ph)
    for p in (normal, ph):
        old(p, 120)
    flagged = os.path.realpath(ph)
    FIELDS = ("st_mode", "st_ino", "st_dev", "st_nlink", "st_uid",
              "st_gid", "st_size", "st_atime", "st_mtime", "st_ctime",
              "st_atime_ns", "st_mtime_ns", "st_ctime_ns",
              "st_blocks", "st_flags", "st_file_attributes")
    real_stat = os.stat

    def win_stat(path, *a, **k):
        st = real_stat(path, *a, **k)
        if os.path.realpath(path) == flagged:
            d = {f: getattr(st, f, 0) for f in FIELDS}
            d.update(st_file_attributes=0x00400000, st_blocks=8, st_flags=0,
                     st_size=max(d["st_size"], 100))
            return types.SimpleNamespace(**d)
        return st

    read = []
    real_batched = sc.exiftool_batched

    def recording_batched(paths, prog=None, extra=None, cache=None, min_age_s=0):
        read.extend(os.path.realpath(p) for p in paths)
        return real_batched(paths, prog, extra=extra, cache=cache,
                            min_age_s=min_age_s)

    mockf = write_json(os.path.join(work, "winph_mock.json"),
                       {"files": {"N.jpg": {"det_core": 0.9, "second": 0.9},
                                  "PH.jpg": {"det_core": 0.9, "second": 0.9}}})
    with mock.patch("os.stat", side_effect=win_stat):
        with mock.patch.object(sc, "exiftool_batched",
                               side_effect=recording_batched):
            with mock.patch.dict(os.environ, {"XDG_CACHE_HOME":
                                              os.path.join(work, "winph_home")}):
                rc = sc.main([lib, "--out", out, "--mock", mockf,
                              "--min-age", "0", "--cache", "",
                              "--progress", "off"])
    check("WPH: in-process scan runs", rc == 0, "rc=%r" % (rc,))
    if rc != 0:
        return
    check("WPH: normal file is read by exiftool (the recorder observes reads)",
          os.path.realpath(normal) in read, str(read[-500:]))
    check("WPH: Windows-flagged member never passed to exiftool",
          flagged not in read, str(read[-500:]))
    plan = plan_of(out)
    units = [os.path.basename(f["path"]) for u in plan["units"] for f in u["files"]]
    check("WPH: flagged unit waits (not analysed)", "PH.jpg" not in units, str(units))
    sk = {s["path"]: s["reason"] for s in plan.get("skipped", [])}
    check("WPH: flagged file skipped as not downloaded",
          any("PH.jpg" in p and "download" in sk[p] for p in sk), str(sk))


# ---- P2: the Takeout json travels with the unit -----------------------------------------
def takeout_sidecar_tests(work):
    """P2: the Takeout .json is part of the unit's sidecars, so apply renames/moves
    it with the photo (geo data never orphaned). End-to-end: scan a jpg+json pair,
    then apply rename and move. Fails on the previous scan.py (res["sidecars"] only
    listed g["sidecars"], takeouts dropped, so the json stayed behind)."""
    def world(tag, stem):
        lib = os.path.join(work, tag + "_lib")
        out = os.path.join(work, tag + "_out")
        os.makedirs(lib, exist_ok=True)
        photo = os.path.join(lib, stem + ".jpg")
        img(photo)
        r = sh(["exiftool", "-q", "-overwrite_original",
                "-DateTimeOriginal=2021:05:01 12:00:00", photo])
        assert r.returncode == 0, r.stderr
        old(photo)
        with open(photo + ".json", "w", encoding="utf-8") as fh:
            json.dump({"photoTakenTime": {"timestamp": "1620000000"}}, fh)
        old(photo + ".json")
        mock = write_json(os.path.join(work, tag + "_mock.json"),
                          {"files": {stem + ".jpg": {"det_core": 0.9, "second": 0.9}}})
        return lib, out, mock

    lib, out, mock = world("tk", "IMG_0001")
    r = scan([lib], out, mock, ["--min-age", "0"])
    check("P2: scan runs on the jpg+json pair", r.returncode == 0, r.stderr[-300:] + r.stdout[-300:])
    if r.returncode != 0:
        return
    plan = plan_of(out)
    sides = [os.path.basename(f["path"]) for u in plan["units"] for f in u.get("sidecars", [])]
    check("P2: Takeout json listed in the unit sidecars", "IMG_0001.jpg.json" in sides, str(sides))
    r = run_apply([os.path.join(out, "plan.json"), "--disposition", "rename", "--apply"])
    check("P2: rename applies", r.returncode == 0, r.stdout[-300:] + r.stderr[-300:])
    check("P2: rename marks the json with the photo (IMG_0001.nsfw.jpg.json exists)",
          os.path.isfile(os.path.join(lib, "IMG_0001.nsfw.jpg"))
          and os.path.isfile(os.path.join(lib, "IMG_0001.nsfw.jpg.json")), str(os.listdir(lib)))

    lib2, out2, mock2 = world("tkm", "IMG_0002")
    r = scan([lib2], out2, mock2, ["--min-age", "0"])
    check("P2: scan runs for the move world", r.returncode == 0, r.stderr[-300:] + r.stdout[-300:])
    if r.returncode != 0:
        return
    dest = os.path.join(work, "tk_dest")
    r = run_apply([os.path.join(out2, "plan.json"), "--disposition", "move",
                   "--dest", dest, "--apply"])
    check("P2: move applies", r.returncode == 0, r.stdout[-300:] + r.stderr[-300:])
    moved = [os.path.join(d, n) for d, _, files in os.walk(dest) for n in files]
    check("P2: move carries the photo and its json to the same folder",
          any(n == "IMG_0002.jpg" for n in (os.path.basename(p) for p in moved))
          and any(n == "IMG_0002.jpg.json" for n in (os.path.basename(p) for p in moved))
          and len({os.path.dirname(p) for p in moved}) == 1, str(moved))


# ---- S-LABEL local review UI (#143) -----------------------------------------------------
def review_app_tests(work):
    """S-LABEL #143: review_app.py serves review.csv on 127.0.0.1 so the owner can
    label items (sensitive / not_sensitive) one by one or in bulk per score
    pattern, with resume via labels.csv. Fails on code without review_app.py
    (nothing to import/serve) and on a review_app without uncertainty ordering
    + pattern groups + batch votes (no group key, unsorted queue, no
    /api/groups or /api/vote_group). Synthetic CSV rows + tiny binary media
    files only (no ffmpeg, no decode); stdlib HTTP on localhost."""
    import importlib.util
    import threading
    import urllib.error
    import urllib.request

    app_path = os.path.join(SCRIPTS, "review_app.py")
    spec = importlib.util.spec_from_file_location("ms_review_app", app_path)
    if spec is None or spec.loader is None:
        check("review_app: review_app.py exists and imports", False, app_path)
        return
    ra = importlib.util.module_from_spec(spec)
    try:
        spec.loader.exec_module(ra)
    except Exception as exc:  # noqa: BLE001 - report, do not crash the suite
        check("review_app: review_app.py imports (stdlib only, -I safe)", False, repr(exc))
        return
    check("review_app: review_app.py imports (stdlib only, -I safe)", True)
    check("review_app: labels.csv header feeds S04 (path,label,scores,evidence,tier)",
          ra.LABELS_HEADER == ["path", "label", "max_detector", "max_second_opinion",
                               "evidence", "tier"], str(ra.LABELS_HEADER))

    root = os.path.join(work, "review_app")
    os.makedirs(root, exist_ok=True)
    media = {"a.jpg": b"fake-jpg-a", "b.jpg": b"fake-jpg-b", "c.mp4": b"fake-mp4-c",
             "d.jpg": b"fake-jpg-d", "e.jpg": b"fake-jpg-e", "f.jpg": b"fake-jpg-f"}
    for name, blob in media.items():
        with open(os.path.join(root, name), "wb") as fh:
            fh.write(blob)
    # (name, detector, second, evidence) spanning every pattern bucket
    rows = [("a.jpg", "0.00", "1.00", "covered region detected"),   # second-only-high, u=1.00
            ("b.jpg", "0.62", "0.04", "covered region detected"),   # detector-only,   u=0.58
            ("c.mp4", "0.39", "0.80", "exposed region detected"),   # mixed,            u=0.41
            ("d.jpg", "0.50", "0.55", "second opinion only"),       # both-mid,        u=0.05
            ("e.jpg", "0.02", "0.05", "second opinion only"),       # weak-signals,    u=0.03
            ("f.jpg", "0.90", "0.95", "covered region detected")]   # agree-high,      u=0.05
    review = os.path.join(work, "review_app.csv")
    with open(review, "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["tier", "path", "kind", "frames", "hit_frames", "max_detector",
                    "max_second_opinion", "first_hit_s", "evidence", "reason", "notes"])
        for i, (name, det, sec, ev) in enumerate(rows):
            w.writerow(["review", os.path.join(root, name),
                        "video" if name.endswith(".mp4") else "image",
                        1, 1, det, sec, "", ev, "mock reason %d" % i, ""])
    labels = os.path.join(work, "review_labels.csv")
    with open(labels, "w", newline="", encoding="utf-8") as fh:  # resume: b already done
        w = csv.writer(fh)
        w.writerow(ra.LABELS_HEADER)
        w.writerow([os.path.join(root, "b.jpg"), "not_sensitive", "0.62", "0.04",
                    "covered region detected", "review"])

    items = ra.load_review(review)
    check("review_app: review.csv parses to 6 items", len(items) == 6, str(len(items)))
    missing = [n for n in ("pattern_group", "uncertainty") if not hasattr(ra, n)]
    missing += [] if hasattr(ra.ReviewState, "group_info") else ["ReviewState.group_info"]
    if missing:
        check("review_app: uncertainty ordering + pattern groups implemented",
              False, "missing: %s" % ", ".join(missing))
        return
    groups = [ra.pattern_group(it["detector"], it["second"], it["evidence"]) for it in items]
    check("review_app: score patterns bucket as documented",
          groups == ["second-only-high", "detector-only", "mixed",
                     "both-mid", "weak-signals", "agree-high"], str(groups))
    check("review_app: missing second opinion is maximally uncertain",
          ra.uncertainty(0.9, None) == 1.0)
    check("review_app: uncertainty is the model divergence margin",
          abs(ra.uncertainty(0.0, 1.0) - 1.0) < 1e-9
          and abs(ra.uncertainty(0.62, 0.04) - 0.58) < 1e-9)

    voted = ra.load_labels(labels)
    check("review_app: resume reads the pre-labelled path", len(voted) == 1)
    state = ra.ReviewState(items, labels, voted)
    queue = state.remaining()
    check("review_app: queue skips resumed items",
          all(q["index"] != 1 for q in queue) and len(queue) == 5,
          str([q["index"] for q in queue]))
    order = [os.path.basename(items[q["index"]]["path"]) for q in queue]
    check("review_app: queue orders uncertainty (divergence) first",
          order == ["a.jpg", "c.mp4", "d.jpg", "f.jpg", "e.jpg"], str(order))
    check("review_app: queue items carry their pattern group",
          [q["group"] for q in queue] == ["second-only-high", "mixed", "both-mid",
                                          "agree-high", "weak-signals"], str(queue))
    info = state.group_info()
    check("review_app: group info counts what a batch vote resolves",
          {g["key"]: (g["remaining"], g["total"]) for g in info} == {
              "second-only-high": (1, 1), "detector-only": (0, 1), "mixed": (1, 1),
              "both-mid": (1, 1), "weak-signals": (1, 1), "agree-high": (1, 1)},
          str(info))

    server = ra.serve(state, 0, token="app-token")
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = "http://127.0.0.1:%d" % port
    TOKEN = "app-token"

    def get(path):
        try:
            with urllib.request.urlopen(base + path) as r:
                return r.status, r.read()
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read()

    def get_host(path, host):
        req = urllib.request.Request(base + path, headers={"Host": host})
        try:
            with urllib.request.urlopen(req) as r:
                return r.status, r.read()
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read()

    def post(path, obj, token=TOKEN, ctype="application/json"):
        headers = {"Content-Type": ctype}
        if token is not None:
            headers["X-Review-Token"] = token
        req = urllib.request.Request(base + path, data=json.dumps(obj).encode("utf-8"),
                                     headers=headers,
                                     method="POST")
        try:
            with urllib.request.urlopen(req) as r:
                return r.status, json.loads(r.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read().decode("utf-8")

    def post_raw(path, body_bytes, headers):
        req = urllib.request.Request(base + path, data=body_bytes,
                                     headers=headers, method="POST")
        try:
            with urllib.request.urlopen(req) as r:
                return r.status, r.read()
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read()

    try:
        check("review_app: binds localhost only",
              server.server_address[0] == "127.0.0.1", str(server.server_address))
        code, page = get("/")
        check("review_app: page has one-by-one + batch buttons and shortcuts",
              code == 200 and b"Sens" in page and b"Pular 100" in page
              and b"Parar" in page and b"grupo" in page.lower()
              and b'"video"' in page and b"/api/vote_group" in page, str(code))
        code, queue_body = get("/api/queue")
        names = [q["name"] for q in json.loads(queue_body.decode("utf-8"))["remaining"]]
        check("review_app: /api/queue serves the uncertainty order",
              code == 200 and names == ["a.jpg", "c.mp4", "d.jpg", "f.jpg", "e.jpg"],
              str(names))
        code, groups_body = get("/api/groups")
        ginfo = {g["key"]: g["remaining"]
                 for g in json.loads(groups_body.decode("utf-8"))["groups"]}
        check("review_app: /api/groups reports per-group remaining counters",
              code == 200 and ginfo.get("mixed") == 1
              and ginfo.get("detector-only") == 0, str(ginfo))
        idx_a = next(q["index"] for q in state.remaining()
                     if q["name"] == "a.jpg")
        code, media_body = get("/media?i=%d" % idx_a)
        check("review_app: /media serves only listed files (bytes match)",
              code == 200 and media_body == b"fake-jpg-a", str(code))
        code, _ = get("/media?i=999")
        check("review_app: /media refuses out-of-list indexes", code == 404, str(code))
        code, _ = get("/media?i=abc")
        check("review_app: /media refuses non-numeric indexes", code == 400, str(code))

        code, voted_resp = post("/api/vote", {"index": idx_a, "label": "sensitive"})
        with open(labels, newline="", encoding="utf-8") as fh:
            saved = list(csv.DictReader(fh))
        check("review_app: one-by-one vote appends immediately in S04 format",
              code == 200 and len(saved) == 2
              and saved[-1]["path"] == os.path.join(root, "a.jpg")
              and saved[-1]["label"] == "sensitive"
              and saved[-1]["max_detector"] == "0.00"
              and saved[-1]["max_second_opinion"] == "1.00", str(saved[-1]))
        code, dup = post("/api/vote", {"index": idx_a, "label": "sensitive"})
        with open(labels, newline="", encoding="utf-8") as fh:
            saved2 = list(csv.DictReader(fh))
        check("review_app: duplicate vote is deduped (no second row)",
              code == 200 and dup.get("detail", {}).get("duplicate") is True
              and len(saved2) == 2, str(dup))
        code, bad = post("/api/vote", {"index": idx_a, "label": "maybe"})
        check("review_app: bad label is refused", code == 422, str((code, bad)))

        code, batch = post("/api/vote_group", {"group": "both-mid", "label": "not_sensitive"})
        with open(labels, newline="", encoding="utf-8") as fh:
            saved3 = list(csv.DictReader(fh))
        check("review_app: batch vote resolves the whole group counter (1 item)",
              code == 200 and batch.get("applied") == 1
              and len(saved3) == 3
              and saved3[-1]["label"] == "not_sensitive", str(batch))
        code, queue_body2 = get("/api/queue")
        names2 = [q["name"] for q in json.loads(queue_body2.decode("utf-8"))["remaining"]]
        check("review_app: batch-labelled items leave the one-by-one queue",
              code == 200 and names2 == ["c.mp4", "f.jpg", "e.jpg"], str(names2))
        code, empty = post("/api/vote_group", {"group": "detector-only",
                                               "label": "not_sensitive"})
        check("review_app: batch vote on a resolved group applies 0",
              code == 200 and empty.get("applied") == 0, str(empty))
        code, nogroup = post("/api/vote_group", {"group": "nope", "label": "sensitive"})
        check("review_app: unknown group is refused", code == 422, str((code, nogroup)))

        # ---- REVIEW-UI-SEC (#229): Host/Origin + POST gates, truncated tail ---
        sec_items = ra.load_review(review)
        sec_labels = os.path.join(work, "sec_labels.csv")
        sec_state = ra.ReviewState(sec_items, sec_labels, {})
        sec_server = ra.serve(sec_state, 0, token="sec-app")
        sec_port = sec_server.server_address[1]
        sec_thread = threading.Thread(target=sec_server.serve_forever, daemon=True)
        sec_thread.start()
        sec_base = "http://127.0.0.1:%d" % sec_port
        try:
            evil = "evil.example:%d" % sec_port

            def sec_get(path, host=None):
                req = urllib.request.Request(sec_base + path)
                if host is not None:
                    req.add_header("Host", host)
                try:
                    with urllib.request.urlopen(req) as r:
                        return r.status, r.read()
                except urllib.error.HTTPError as exc:
                    return exc.code, exc.read()

            def sec_post(path, obj, token="sec-app", ctype="application/json"):
                headers = {"Content-Type": ctype}
                if token is not None:
                    headers["X-Review-Token"] = token
                req = urllib.request.Request(sec_base + path,
                                             data=json.dumps(obj).encode("utf-8"),
                                             headers=headers, method="POST")
                try:
                    with urllib.request.urlopen(req) as r:
                        return r.status, json.loads(r.read().decode("utf-8"))
                except urllib.error.HTTPError as exc:
                    return exc.code, exc.read().decode("utf-8")
            sec_idx = sec_state.remaining()[0]["index"]
            code, _ = sec_get("/", host=evil)
            check("review_app: sec rejects a rebinding Host on /", code == 403, str(code))
            code, _ = sec_get("/api/queue", host=evil)
            check("review_app: sec rejects a rebinding Host on /api/queue",
                  code == 403, str(code))
            code, _ = sec_get("/media?i=%d" % sec_idx, host=evil)
            check("review_app: sec rejects a rebinding Host on /media",
                  code == 403, str(code))
            code, sec_media = sec_get("/media?i=%d" % sec_idx)
            check("review_app: sec loopback Host still reads /media (SEM blur: unblurred original)",
                  code == 200 and sec_media == b"fake-jpg-a", str(code))
            code, _ = sec_post("/api/vote", {"index": sec_idx, "label": "sensitive"},
                              token=None, ctype="text/plain")
            check("review_app: sec refuses cross-origin text/plain POST",
                  code == 403, str(code))
            check("review_app: sec refused POST writes nothing (no labels.csv)",
                  not os.path.isfile(sec_labels), str(os.path.isfile(sec_labels)))
            code, _ = sec_post("/api/vote", {"index": sec_idx, "label": "sensitive"},
                              token=None)
            check("review_app: sec refuses a token-less JSON POST", code == 403, str(code))
            code, _ = sec_post("/api/vote", {"index": sec_idx, "label": "sensitive"},
                              token="wrong")
            check("review_app: sec refuses a wrong token", code == 403, str(code))
            code, _ = sec_post("/api/vote", {"index": sec_idx, "label": "sensitive"})
            check("review_app: sec accepts the page token", code == 200, str(code))
            code, _ = sec_post("/api/stop", {}, token=None)
            check("review_app: sec refuses a token-less stop", code == 403, str(code))
            check("review_app: sec page echoes the per-run token",
                  b"sec-app" in sec_get("/")[1])
            # truncated tail: kill left a torn row without its newline; the
            # next vote must repair it instead of gluing onto it.
            tail_path = os.path.join(work, "sec_tail.csv")
            with open(tail_path, "w", newline="", encoding="utf-8") as fh:
                w = csv.writer(fh)
                w.writerow(ra.LABELS_HEADER)
                w.writerow([sec_items[0]["path"], "sensitive", "0.00", "1.00",
                            "covered region detected", "review"])
            with open(tail_path, "ab") as fh:
                fh.write(b"x,sensitive")  # torn row, no newline
            check("review_app: sec truncated tail (no newline) is repaired",
                  ra.repair_truncated_tail(tail_path, len(ra.LABELS_HEADER)) is True)
            tail_state = ra.ReviewState(sec_items[1:], tail_path,
                                       ra.load_labels(tail_path))
            ok, _info = tail_state.vote(0, "not_sensitive")
            with open(tail_path, newline="", encoding="utf-8") as fh:
                tail_rows = list(csv.DictReader(fh))
            check("review_app: sec vote after repair lands clean (no glued row)",
                  ok and len(tail_rows) == 2 and tail_rows[0]["path"] == sec_items[0]["path"]
                  and tail_rows[1]["path"] == sec_items[1]["path"],
                  str([r["path"] for r in tail_rows]))
        finally:
            sec_server.shutdown()
            sec_server.server_close()
            sec_thread.join(timeout=10)

        code, stopped = post("/api/stop", {})
        thread.join(timeout=10)
        check("review_app: Parar stops the server (labels already saved)",
              code == 200 and not thread.is_alive(), str((code, thread.is_alive())))
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=10)

    with open(labels, newline="", encoding="utf-8") as fh:
        final = list(csv.DictReader(fh))
    check("review_app: labels.csv keeps every vote after stop (resume-safe)",
          len(final) == 3, str(len(final)))
    try:
        ra.load_review(os.path.join(work, "nope.csv"))
        check("review_app: missing review.csv is a data error", False)
    except ValueError:
        check("review_app: missing review.csv is a data error", True)
    bad_csv = os.path.join(work, "bad.csv")
    with open(bad_csv, "w", encoding="utf-8") as fh:
        fh.write("a,b\n1,2\n")
    try:
        ra.load_review(bad_csv)
        check("review_app: review.csv without a path column is refused", False)
    except ValueError:
        check("review_app: review.csv without a path column is refused", True)


# ---- S-LABEL2: apply --only accepts labels.csv (#178) ------------------------------------
def s05_rule8_tests(work):
    """LOOPS-RULE8 #243: the S05 card's ideas-only rows become real loops."""
    import scan as scmod

    # S34: a foreign taxonomy (nsfwjs Drawing/Hentai/Sexy/...) is never a region finding.
    u = lambda tops, tier="review": {"tier": tier, "frames": [{"top": t} for t in tops]}
    check("S34 foreign taxonomy is not a covered finding",
          scmod.evidence_label(u(["Hentai", "Drawing"])) == "second opinion only")
    check("S34 foreign taxonomy on a safe unit stays dash",
          scmod.evidence_label(u(["Sexy"], "safe")) == "-")
    check("S34 NudeNet suffixes still map",
          scmod.evidence_label(u(["FEMALE_BREAST_COVERED"])) == "covered region detected"
          and scmod.evidence_label(u(["BUTTOCKS_EXPOSED"])) == "exposed region detected")

    # S36: report.html is local-only (noindex + do-not-share banner).
    lib = os.path.join(work, "rule8lib")
    os.makedirs(lib, exist_ok=True)
    mock = write_json(os.path.join(work, "rule8mock.json"), {"files": {}})
    out36 = os.path.join(work, "rule8out")
    r = scan([lib], out36, mock, ["--min-age", "0"])
    html = open(os.path.join(out36, "report.html"), encoding="utf-8").read()
    check("S36 report.html carries noindex + do-not-share banner",
          r.returncode == 0 and 'name="robots" content="noindex,nofollow"' in html
          and "Do not share it" in html, r.stderr[-300:])

    # S35: the state pointer must never be written inside the scanned library.
    r = scan([lib], os.path.join(work, "rule8out35"), mock,
             ["--min-age", "0", "--state-file", os.path.join(lib, "scan-state.json")])
    check("S35 --state-file inside the library is refused",
          r.returncode != 0 and "--state-file must be OUTSIDE" in (r.stderr + r.stdout),
          "rc=%d err=%s" % (r.returncode, r.stderr[-300:]))
    check("S35 refused run writes nothing inside the library",
          os.listdir(lib) == [], str(os.listdir(lib)))
    # S35 canonicalization: the library seen through a symlink (like a Windows
    # 8.3 TEMP path) must still count as inside (realpath on both sides).
    link = os.path.join(work, "rule8link")
    try:
        os.symlink(lib, link, target_is_directory=True)
    except (OSError, NotImplementedError) as exc:
        print("skip S35 symlink canonicalization (no symlinks here): %r" % (exc,))
    else:
        r = scan([link], os.path.join(work, "rule8out35b"), mock,
                 ["--min-age", "0", "--state-file", os.path.join(link, "scan-state.json")])
        check("S35 --state-file via a symlinked library path is refused",
              r.returncode != 0 and "--state-file must be OUTSIDE" in (r.stderr + r.stdout),
              "rc=%d err=%s" % (r.returncode, r.stderr[-300:]))
        check("S35 symlinked refusal writes nothing (no short-name escape)",
              os.listdir(lib) == [], str(os.listdir(lib)))

    # S38: remote-looking export/state paths are refused (local-only tool).
    r = scan([lib], os.path.join(work, "rule8out38"), mock,
             ["--min-age", "0", "--export-review", "https://example.com/queue",
              "--tie-break-provider", "probe"])
    check("S38 --export-review with a URL is refused",
          r.returncode != 0 and "must be a local path" in (r.stderr + r.stdout),
          "rc=%d err=%s" % (r.returncode, r.stderr[-300:]))
    r = scan([lib], os.path.join(work, "rule8out38b"), mock,
             ["--min-age", "0", "--state-file", "s3://bucket/state.json"])
    check("S38 --state-file with a URL is refused",
          r.returncode != 0 and "must be a local path" in (r.stderr + r.stdout),
          "rc=%d err=%s" % (r.returncode, r.stderr[-300:]))

    # S40: a failed decode leaves no partial PNG behind.
    real_run = fr.run

    class _R:
        returncode = 1

    def fake_run(cmd, timeout=300):
        with open(cmd[-1], "wb") as fh:
            fh.write(b"partial")
        return _R()

    fr.run = fake_run
    d40 = tempfile.mkdtemp(prefix="ms-s40-")
    try:
        ok_grid = fr.extract_image(os.path.join(d40, "x.heic"), os.path.join(d40, "x.png"))
        ok_plain = fr.extract_image(os.path.join(d40, "y.jpg"), os.path.join(d40, "y.png"))
        check("S40 failed GRID + plain decodes leave no partial files",
              ok_grid is False and ok_plain is False and os.listdir(d40) == [], str(os.listdir(d40)))
    finally:
        fr.run = real_run
        shutil.rmtree(d40, ignore_errors=True)

    # S41: shareable writers refuse age verdicts fail-closed.
    unit = {"tier": "review", "reason": "estimated age 25", "notes": [],
            "frames": [], "files": [{"path": "a.jpg"}], "n_frames": 0, "n_hit_frames": 0,
            "max_det_core": 0.0, "max_second": None, "first_hit_t": None, "thumb": None}
    settings = {"exclude_list": None, "exclude_list_unmatched": 0,
                "second_opinion": True, "blur": True}
    out41 = os.path.join(work, "rule8out41")
    os.makedirs(out41, exist_ok=True)
    try:
        scmod.write_outputs(out41, [unit], [], [], settings, None)
        check("S41 shareable writers refuse age verdicts", False, "no SystemExit raised")
    except SystemExit as exc:
        check("S41 shareable writers refuse age verdicts", "age" in str(exc).lower(), str(exc)[:200])

    # S37: the labelling page says it shows originals (Apple on-device-screening stance).
    import importlib.util as _ilu
    import threading as _th
    import urllib.request as _url
    spec = _ilu.spec_from_file_location("ms_review_app_rule8", os.path.join(SCRIPTS, "review_app.py"))
    ra = _ilu.module_from_spec(spec)
    spec.loader.exec_module(ra)
    root37 = os.path.join(work, "rule8media")
    os.makedirs(root37, exist_ok=True)
    with open(os.path.join(root37, "a.jpg"), "wb") as fh:
        fh.write(b"fake")
    rev37 = os.path.join(work, "rule8review.csv")
    with open(rev37, "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["tier", "path", "kind", "frames", "hit_frames", "max_detector",
                    "max_second_opinion", "first_hit_s", "evidence", "reason", "notes"])
        w.writerow(["review", os.path.join(root37, "a.jpg"), "image", 1, 1,
                    "0.9", "0.9", "", "exposed region detected", "mock", ""])
    lab37 = os.path.join(work, "rule8labels.csv")
    with open(lab37, "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(ra.LABELS_HEADER)
    state = ra.ReviewState(ra.load_review(rev37), lab37, set())
    server = ra.serve(state, 0, token="rule8-token")
    thread = _th.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        with _url.urlopen("http://127.0.0.1:%d/" % server.server_address[1]) as resp:
            page = resp.read().decode("utf-8")
        check("S37 labelling page warns it shows originals", "originais" in page, page[:200])
    finally:
        server.shutdown()


def s_label2_tests(work):
    """S-LABEL2 (#178): select_units accepts labels.csv directly (label==sensitive is
    decision==sensitive); review.csv with/without a decision column keeps its behaviour.
    Fails on the previous apply.py (no `label` column: a mixed labels.csv selects ALL
    rows, including not_sensitive - the dangerous behaviour this card fixes)."""
    lib = os.path.join(work, "slabel2_lib")
    out = os.path.join(work, "slabel2_out")
    os.makedirs(out, exist_ok=True)
    put(lib, "s1.jpg", b"slabel2-1")
    put(lib, "s2.jpg", b"slabel2-2")
    put(lib, "s3.jpg", b"slabel2-3")
    plan_path = os.path.join(out, "plan.json")
    plan = mkplan(plan_path, lib, [
        ("sensitive", [("s1.jpg", "image")], [], {}),
        ("review", [("s2.jpg", "image")], [], {}),
        ("review", [("s3.jpg", "image")], [], {})])
    p1 = os.path.join(lib, "s1.jpg")
    p2 = os.path.join(lib, "s2.jpg")
    p3 = os.path.join(lib, "s3.jpg")

    labels = os.path.join(work, "slabel2_labels.csv")
    with open(labels, "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["path", "label", "max_detector", "max_second_opinion", "evidence", "tier"])
        w.writerow([p1, "sensitive", "0.90", "0.85", "exposed region detected", "review"])
        w.writerow([p2, "not_sensitive", "0.62", "0.04", "covered region detected", "review"])
        w.writerow([p3, " Sensitive ", "0.70", "0.60", "exposed region detected", "review"])
    sel = ap.select_units(plan, ["sensitive"], labels)
    check("s-label2: labels.csv selects only label==sensitive (strip/case-insensitive)",
          sorted(u["files"][0]["path"] for u in sel) == sorted([p1, p3]),
          str([u["files"][0]["path"] for u in sel]))

    nodec = os.path.join(work, "slabel2_nodec.csv")
    with open(nodec, "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["tier", "path"])
        w.writerow(["sensitive", p1])
        w.writerow(["review", p2])
    sel = ap.select_units(plan, ["sensitive"], nodec)
    check("s-label2: review.csv without decision still selects every row",
          sorted(u["files"][0]["path"] for u in sel) == sorted([p1, p2]),
          str([u["files"][0]["path"] for u in sel]))

    dec = os.path.join(work, "slabel2_dec.csv")
    with open(dec, "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["tier", "path", "decision (keep / sensitive)"])
        w.writerow(["sensitive", p1, "sensitive"])
        w.writerow(["review", p2, "keep"])
    sel = ap.select_units(plan, ["sensitive"], dec)
    check("s-label2: review.csv with decision selects only decision==sensitive",
          [u["files"][0]["path"] for u in sel] == [p1],
          str([u["files"][0]["path"] for u in sel]))

    both = os.path.join(work, "slabel2_both.csv")
    with open(both, "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["path", "label", "decision"])
        w.writerow([p1, "sensitive", "keep"])
        w.writerow([p2, "not_sensitive", "sensitive"])
    sel = ap.select_units(plan, ["sensitive"], both)
    check("s-label2: decision wins when a file carries both columns",
          [u["files"][0]["path"] for u in sel] == [p2],
          str([u["files"][0]["path"] for u in sel]))

    r = run_apply([plan_path, "--disposition", "rename", "--only", labels])
    check("s-label2: --only labels.csv dry-run renames only the sensitive labels",
          r.returncode == 0 and "s1.nsfw.jpg" in r.stdout
          and "s3.nsfw.jpg" in r.stdout and "s2.nsfw" not in r.stdout,
          (r.stdout + r.stderr)[-500:])
    check("s-label2: --only labels.csv dry run changes nothing",
          len(snap(lib)) == 3 and all("nsfw" not in k for k in snap(lib)),
          str(sorted(snap(lib))))


def review_ui_smoke_tests(work):
    """Shared review UI (#204): the synced scripts/review_ui.py copy serves the
    sensitive profile on 127.0.0.1 with the S04 labels header (interchangeable
    with review_app.py). Fails on the pre-#204 tree (no review_ui.py copy)."""
    import importlib.util
    import threading
    import urllib.request

    def load(name, path):
        spec = importlib.util.spec_from_file_location(name, path)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod

    try:
        local = load("sens_review_ui",
                     os.path.join(SCRIPTS, "review_ui.py"))
    except Exception as exc:  # noqa: BLE001 - report, do not crash the suite
        check("review_ui: scripts/review_ui.py imports", False, repr(exc))
        return
    check("review_ui: scripts/review_ui.py imports (stdlib, -I safe)", True)
    check("review_ui: synced copy carries the S04 labels header",
          local.PROFILE_LABELS["sensitive"].HEADER == [
              "path", "label", "max_detector", "max_second_opinion",
              "evidence", "tier"])
    root = os.path.join(work, "review_ui")
    os.makedirs(root, exist_ok=True)
    for name, blob in (("a.jpg", b"fake-a"), ("b.mp4", b"fake-b")):
        with open(os.path.join(root, name), "wb") as fh:
            fh.write(blob)
    review = os.path.join(work, "review_ui.csv")
    with open(review, "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["tier", "path", "kind", "frames", "hit_frames",
                    "max_detector", "max_second_opinion", "first_hit_s",
                    "evidence", "reason", "notes"])
        w.writerow(["review", os.path.join(root, "a.jpg"), "image",
                    1, 1, "0.10", "0.90", "", "covered", "r", ""])
        w.writerow(["review", os.path.join(root, "b.mp4"), "video",
                    1, 1, "0.62", "0.04", "", "exposed", "r", ""])
    labels = os.path.join(work, "review_ui_labels.csv")
    prof, items = local.load_review(review)
    check("review_ui: sensitive review.csv detected", prof == "sensitive"
          and len(items) == 2, "%s %d" % (prof, len(items)))
    state = local.ReviewState(items, labels, prof, local.load_labels(labels))
    server = local.serve(state, 0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = "http://127.0.0.1:%d" % server.server_address[1]
    token = server.token
    try:
        check("review_ui: binds 127.0.0.1 only",
              server.server_address[0] == "127.0.0.1",
              str(server.server_address))
        req = urllib.request.Request(
            base + "/api/vote",
            data=json.dumps({"index": 0, "label": "sensitive"}).encode(),
            headers={"Content-Type": "application/json",
                     "X-Review-Token": token}, method="POST")
        with urllib.request.urlopen(req) as resp:
            code = resp.status
        with open(labels, newline="", encoding="utf-8") as fh:
            saved = list(csv.DictReader(fh))
        check("review_ui: sensitive vote appends in S04 format",
              code == 200 and len(saved) == 1
              and saved[0]["label"] == "sensitive"
              and saved[0]["max_detector"] == "0.10"
              and saved[0]["max_second_opinion"] == "0.90",
              str(saved[0] if saved else None))
        try:
            local.export_consumable("sensitive", review, labels,
                                    os.path.join(work, "x.csv"))
            check("review_ui: sensitive export is refused (labels.csv is "
                  "already the consumable)", False)
        except ValueError:
            check("review_ui: sensitive export is refused (labels.csv is "
                  "already the consumable)", True)
        req = urllib.request.Request(base + "/api/stop", data=b"{}",
                                     headers={"Content-Type":
                                              "application/json",
                                              "X-Review-Token": token},
                                     method="POST")
        with urllib.request.urlopen(req):
            pass
        thread.join(timeout=10)
        check("review_ui: Parar stops the server", not thread.is_alive())
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=10)


if __name__ == "__main__":
    photos_guard()
    sys.exit(main())
