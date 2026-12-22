#!/usr/bin/env python3
"""#593 CONS-MIN-AGE-SKIP for media-organize: fail-before tests.

Contract under test (synthetic files only, temp dirs, temp cache):
1. A freshly touched file skipped by --min-age is listed in
   PLAN_DIR/skipped_recent.txt and plan.json skipped_recent, and summary.txt
   carries a WARNING with the wait time left (counts only, no filenames).
2. apply.py dry-run prints the same warning (no filenames).
3. Re-scanning after the window rewrites skipped_recent.txt with no stale rows.
4. A sidecar written by an earlier pipeline stage (--pipeline-written) is
   exempt from --min-age: its whole capture unit is planned, not skipped.

Run: python3 -I plugins/media-organize/tests/test_min_age_skip.py
"""
import csv
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
PLUGIN = os.path.dirname(HERE)
SCRIPTS = os.path.join(PLUGIN, "skills", "media-organize", "scripts")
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


def jpg(path, dto):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    r = sh(FF + ["-f", "lavfi", "-i", "color=red:size=64x48", "-frames:v", "1", path])
    assert r.returncode == 0, r.stderr
    r = sh(["exiftool", "-q", "-overwrite_original",
            "-DateTimeOriginal=%s" % dto, path])
    assert r.returncode == 0, r.stderr


def xmp(path, iso):
    with open(path, "w", encoding="utf-8") as fh:
        fh.write('<x:xmpmeta xmlns:x="adobe:ns:meta/"><rdf:RDF '
                 'xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">'
                 '<rdf:Description rdf:about="" '
                 'xmlns:photoshop="http://ns.adobe.com/photoshop/1.0/">'
                 '<photoshop:DateCreated>%s</photoshop:DateCreated>'
                 '</rdf:Description></rdf:RDF></x:xmpmeta>' % iso)


def old_mtime(path, ago=3600):
    t = time.time() - ago
    os.utime(path, (t, t))


def scan(lib, dest, out, extra=()):
    return sh([sys.executable, "-I", os.path.join(SCRIPTS, "scan.py"), lib,
               "--dest", dest, "--out", out, "--tz", "UTC",
               "--min-age", "10", "--cache", ""] + list(extra))


def plan_of(out):
    path = os.path.join(out, "plan.json")
    if not os.path.isfile(path):
        return {}
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def recent_rows(out):
    path = os.path.join(out, "skipped_recent.txt")
    if not os.path.isfile(path):
        return []
    with open(path, encoding="utf-8", newline="") as fh:
        return list(csv.reader(fh, delimiter="\t"))


def main():
    tmp = os.path.realpath(tempfile.mkdtemp(prefix="organize-593-"))
    os.environ["XDG_CACHE_HOME"] = os.path.join(tmp, "xdg-cache")  # P7
    try:
        lib = os.path.join(tmp, "lib")
        dest = os.path.join(tmp, "dest")
        old = os.path.join(lib, "old_593.jpg")
        fresh = os.path.join(lib, "fresh_recent_593.jpg")
        jpg(old, "2020:01:02 10:00:00")
        old_mtime(old)
        jpg(fresh, "2021:02:03 11:00:00")  # mtime is now
        out = os.path.join(tmp, "out")
        r = scan(lib, dest, out)
        check(r.returncode == 0, "scan exits 0", r.stderr[-500:])
        plan = plan_of(out)
        ops = {os.path.abspath(o["src"]) for o in plan.get("operations") or []}
        check(os.path.abspath(old) in ops and os.path.abspath(fresh) not in ops,
              "old file planned, freshly touched file skipped", str(ops))
        check(plan.get("min_age") == 10.0, "plan records min_age",
              repr(plan.get("min_age")))
        recent = plan.get("skipped_recent") or []
        check(len(recent) == 1 and recent[0].get("path") == os.path.abspath(fresh)
              and recent[0].get("wait_until"),
              "plan.json skipped_recent lists the fresh path + wait_until",
              repr(recent))
        rows = recent_rows(out)
        check(rows and rows[0] == ["path", "mtime", "wait_until"]
              and any(row[0] == os.path.abspath(fresh) for row in rows[1:]),
              "skipped_recent.txt lists the skipped path", repr(rows))
        summary = open(os.path.join(out, "summary.txt"), encoding="utf-8").read()
        warn = [ln for ln in summary.splitlines() if ln.startswith("WARNING:")]
        check(any("still changing" in ln and "wait until" in ln
                  and "1 file(s)" in ln and "skipped_recent.txt" in ln
                  and ("left" in ln or "elapsed" in ln) for ln in warn),
              "summary.txt has WARNING with count + wait time", summary[-600:])
        check(os.path.basename(fresh) not in summary,
              "summary.txt keeps counts only (no filename)")
        check("WARNING:" in r.stdout and "still changing" in r.stdout,
              "scan stdout carries the WARNING")

        # apply.py dry-run also surfaces the warning (counts only)
        pa = sh([sys.executable, "-I", os.path.join(SCRIPTS, "apply.py"),
                 os.path.join(out, "plan.json"), "--mode", "move"])
        check(pa.returncode == 0, "apply dry-run exits 0", pa.stderr[-400:])
        check("WARNING:" in pa.stdout and "still changing" in pa.stdout
              and "wait until" in pa.stdout and "skipped_recent.txt" in pa.stdout,
              "apply dry-run prints the min-age WARNING", pa.stdout[-500:])
        check(os.path.basename(fresh) not in pa.stdout,
              "apply dry-run warning has no filename")

        # after the window: re-scan rewrites the file, no stale rows/warning
        old_mtime(fresh)
        r2 = scan(lib, dest, out)
        check(r2.returncode == 0, "rescan exits 0", r2.stderr[-400:])
        plan2 = plan_of(out)
        check(not plan2.get("skipped_recent"),
              "rescan plan has no skipped_recent", repr(plan2.get("skipped_recent")))
        rows2 = recent_rows(out)
        check(len(rows2) == 1 and all(os.path.abspath(fresh) != row[0]
                                      for row in rows2[1:]),
              "rescan clears stale skipped_recent rows", repr(rows2))
        summary2 = open(os.path.join(out, "summary.txt"), encoding="utf-8").read()
        check("WARNING:" not in summary2,
              "rescan summary has no min-age WARNING", summary2[-500:])

        # pipeline-written exemption: fresh XMP written by dedup --merge-metadata
        lib2 = os.path.join(tmp, "lib2")
        dest2 = os.path.join(tmp, "dest2")
        keeper = os.path.join(lib2, "keeper_593.jpg")
        side = os.path.join(lib2, "keeper_593.xmp")
        jpg(keeper, "2019:05:06 07:08:09")
        old_mtime(keeper)
        xmp(side, "2019-05-06T07:08:09-03:00")  # fresh sidecar (mtime now)
        out_skip = os.path.join(tmp, "out-skip")
        r = scan(lib2, dest2, out_skip)
        check(r.returncode == 0, "scan fresh sidecar exits 0", r.stderr[-400:])
        plan_skip = plan_of(out_skip)
        check(not plan_skip.get("operations"),
              "fresh sidecar holds back its whole unit without exemption",
              repr(plan_skip.get("operations")))
        check(len(plan_skip.get("skipped_recent") or []) == 2,
              "whole unit is listed in skipped_recent",
              repr(plan_skip.get("skipped_recent")))

        pw = os.path.join(tmp, "pipeline_written.txt")
        with open(pw, "w", encoding="utf-8") as fh:
            fh.write("# written by dedup --merge-metadata\n%s\n" % side)
        out_ex = os.path.join(tmp, "out-exempt")
        r = scan(lib2, dest2, out_ex, ["--pipeline-written", pw])
        check(r.returncode == 0, "scan with --pipeline-written exits 0",
              r.stderr[-400:])
        plan_ex = plan_of(out_ex)
        ops_ex = {os.path.abspath(o["src"]) for o in plan_ex.get("operations") or []}
        check(os.path.abspath(keeper) in ops_ex and os.path.abspath(side) in ops_ex,
              "pipeline-written sidecar + its unit are planned", str(ops_ex))
        check(not plan_ex.get("skipped_recent"),
              "exempt sidecar produces no skipped_recent",
              repr(plan_ex.get("skipped_recent")))
        pw_info = plan_ex.get("pipeline_written") or {}
        check(pw_info.get("exempted") == 1,
              "plan records pipeline_written exempted=1", repr(pw_info))
        summary_ex = ""
        sum_path = os.path.join(out_ex, "summary.txt")
        if os.path.isfile(sum_path):
            summary_ex = open(sum_path, encoding="utf-8").read()
        check("pipeline-written files exempt from --min-age: 1" in summary_ex,
              "summary notes the pipeline-written exemption", summary_ex[-500:])

        # fresh media written by the pipeline (e.g. repair *_fixed.*) too
        lib3 = os.path.join(tmp, "lib3")
        dest3 = os.path.join(tmp, "dest3")
        fixed = os.path.join(lib3, "clip_fixed.jpg")
        jpg(fixed, "2018:08:08 08:08:08")  # fresh mtime
        pw3 = os.path.join(tmp, "pw3.txt")
        with open(pw3, "w", encoding="utf-8") as fh:
            fh.write(fixed + "\n")
        r = scan(lib3, dest3, os.path.join(tmp, "out3"), ["--pipeline-written", pw3])
        check(r.returncode == 0, "scan pipeline-written media exits 0", r.stderr[-400:])
        ops3 = {os.path.abspath(o["src"]) for o in plan_of(os.path.join(tmp, "out3"))
                .get("operations") or []}
        check(os.path.abspath(fixed) in ops3,
              "pipeline-written fresh media is planned", str(ops3))

        # missing list is refused, never silently ignored
        r = scan(lib2, dest2, os.path.join(tmp, "out-missing"),
                 ["--pipeline-written", os.path.join(tmp, "no-such-list.txt")])
        check(r.returncode != 0 and "pipeline-written not found" in (r.stderr + r.stdout),
              "missing --pipeline-written list is refused", r.stderr[-300:])
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    if FAILED:
        print("\n%d failure(s)" % len(FAILED))
        return 1
    print("\nall checks passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
