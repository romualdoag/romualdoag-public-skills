#!/usr/bin/env python3
"""media-convert scan sibling/index regressions (#508).

Fail-before: a flat folder of N empty .mp4 files made scan.py call
same_stem_stills() (os.listdir + sort) once per entry and probe_one() call
ml.is_excluded for every file even with an empty exclude set. The per-folder
index built once turns both into O(1) per folder / zero exclude-list work;
outputs stay byte-identical for --jobs 1 vs --jobs 4 with real siblings
(same-stem still, .xmp, Takeout JSON).

Run: python3 -I plugins/media-convert/tests/test_scan_siblings.py
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPTS = os.path.join(ROOT, "skills", "media-convert", "scripts")
sys.path.insert(0, SCRIPTS)
import scan as sc  # noqa: E402

FF = ["ffmpeg", "-nostdin", "-hide_banner", "-v", "error", "-y"]
FAILED = []


def check(cond, msg, detail=""):
    if cond:
        print("ok   %s" % msg)
    else:
        FAILED.append(msg)
        print("FAIL %s %s" % (msg, detail))


def sh(cmd):
    return subprocess.run(cmd, capture_output=True, text=True)


def old(path):
    t = time.time() - 3600
    os.utime(path, (t, t))


def counted_scan(lib, out):
    """Run scan.main in-process counting os.listdir(lib) and ml.is_excluded."""
    listed = []
    is_excl = [0]
    real_listdir = os.listdir
    real_is_excluded = sc.ml.is_excluded
    import contextlib
    import io

    def listdir(path="."):
        try:
            if os.path.abspath(path).rstrip(os.sep) == os.path.abspath(lib).rstrip(os.sep):
                listed.append(path)
        except (TypeError, ValueError):
            pass
        return real_listdir(path)

    def is_excluded(path, exclude_set):
        is_excl[0] += 1
        return real_is_excluded(path, exclude_set)

    os.listdir = listdir
    sc.ml.is_excluded = is_excluded
    try:
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            rc = sc.main([lib, "--out", out, "--min-age", "0", "--cache", "",
                          "--progress", "off"])
    finally:
        os.listdir = real_listdir
        sc.ml.is_excluded = real_is_excluded
    return rc, listed, is_excl[0]


def test_flat_folder_lists_once_and_skips_exclude_with_empty_set():
    tmp = tempfile.mkdtemp(prefix="mconv_sib_count_")
    try:
        lib = os.path.join(tmp, "src")
        os.makedirs(lib)
        n = 64
        for i in range(n):
            open(os.path.join(lib, "clip_%03d.mp4" % i), "wb").close()
        out = os.path.join(tmp, "out")
        rc, listed, is_excl = counted_scan(lib, out)
        check(rc == 0, "flat 64-empty scan exits 0 (rc=%r)" % (rc,))
        check(len(listed) <= 1,
              "scan must list the flat folder once per run, got %d os.listdir calls" % len(listed),
              str(listed[:5]))
        check(is_excl == 0,
              "empty exclude-list must not evaluate is_excluded/unit_members (got %d calls)" % is_excl)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def make_media(path, extra=None):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    r = sh(FF + ["-f", "lavfi", "-i", "testsrc2=size=160x120:rate=5:duration=2",
                 "-c:v", "mpeg4", "-q:v", "2"] + list(extra or []) + [path])
    if r.returncode != 0:
        raise RuntimeError(r.stderr)
    old(path)


def test_outputs_byte_identical_jobs_1_vs_4_with_siblings():
    tmp = tempfile.mkdtemp(prefix="mconv_sib_jobs_")
    try:
        lib = os.path.join(tmp, "src")
        os.makedirs(lib)
        vid = os.path.join(lib, "clip.mov")
        make_media(vid)
        still = os.path.join(lib, "clip.jpg")
        r = sh(FF + ["-f", "lavfi", "-i", "color=red:size=160x120", "-frames:v", "1", still])
        check(r.returncode == 0, "fixture still created", r.stderr)
        old(still)
        for name, body in (("clip.mov.xmp", "<x:xmpmeta/>"),
                           ("clip.mov.supplemental-metadata.json",
                            '{"photoTakenTime": {"timestamp": "1500000000"}}')):
            p = os.path.join(lib, name)
            with open(p, "w", encoding="utf-8") as fh:
                fh.write(body)
            old(p)
        make_media(os.path.join(lib, "other.mov"))
        outs = {}
        for jobs in (1, 4):
            out = os.path.join(tmp, "out%d" % jobs)
            r = sh([sys.executable, "-I", os.path.join(SCRIPTS, "scan.py"), lib,
                    "--out", out, "--min-age", "0", "--cache", "", "--jobs", str(jobs)])
            check(r.returncode == 0, "--jobs %d scan exits 0" % jobs, r.stderr[-1000:])
            outs[jobs] = (out, r.stdout)
        p1 = json.load(open(os.path.join(outs[1][0], "plan.json"), encoding="utf-8"))
        p4 = json.load(open(os.path.join(outs[4][0], "plan.json"), encoding="utf-8"))
        p1.pop("created", None)
        p4.pop("created", None)
        check(json.dumps(p1, sort_keys=True) == json.dumps(p4, sort_keys=True),
              "plan.json identical for --jobs 1 vs 4 (minus created)")
        for fn in ("report.csv", "review.csv", "summary.txt", "report.html", "units.jsonl"):
            a = open(os.path.join(outs[1][0], fn), "rb").read()
            b = open(os.path.join(outs[4][0], fn), "rb").read()
            check(a == b, "%s byte-identical for --jobs 1 vs 4" % fn)
        check(outs[1][1] == outs[4][1], "stdout identical for --jobs 1 vs 4")
        items = {os.path.basename(i["src"]): (i["class"], i["rule"]) for i in p1["items"]}
        check(items.get("clip.mov") == ("never", "N4b"),
              "same-stem still + short video stays N4b (%r)" % (items.get("clip.mov"),))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    for tool in ("ffmpeg", "ffprobe", "exiftool"):
        if not shutil.which(tool):
            sys.exit("missing tool: " + tool)
    test_flat_folder_lists_once_and_skips_exclude_with_empty_set()
    test_outputs_byte_identical_jobs_1_vs_4_with_siblings()
    print("%d failure(s)" % len(FAILED))
    sys.exit(1 if FAILED else 0)
