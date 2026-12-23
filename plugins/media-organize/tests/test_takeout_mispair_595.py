#!/usr/bin/env python3
"""ORGANIZE-TAKEOUT-MISPAIR (#595): fail-before tests on synthetic Takeout data.

A Takeout sidecar is only trusted when it plausibly belongs to the file:
  - with a camera date, the paired photoTakenTime must agree (<= 14 h); a
    contradicting pairing is repaired to the same-folder same-base-name JSON
    that matches the camera instant within 1 s at a whole/half-hour offset;
  - a same-base-name family whose camera-dated files do not agree >= 95%
    (>= 5 samples) is untrusted: files without a camera date are flagged and
    not dated from the JSON, and the JSON is detached (unclaimed, reported);
  - the summary reports re-paired / untrusted / unclaimed counts.

Run: python3 -I plugins/media-organize/tests/test_takeout_mispair_595.py
"""
import datetime as dt
import json
import os
import shutil
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPTS = os.path.join(ROOT, "skills", "media-organize", "scripts")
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


def jpg(path, color="red"):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    r = sh(FF + ["-f", "lavfi", "-i", "color=%s:size=64x48" % color,
                 "-frames:v", "1", path])
    assert r.returncode == 0, r.stderr


def exif(path, *tags):
    r = sh(["exiftool", "-q", "-overwrite_original", *tags, path])
    assert r.returncode == 0, r.stderr


def ts_utc(text):
    d = dt.datetime.strptime(text, "%Y-%m-%d %H:%M:%S").replace(tzinfo=dt.timezone.utc)
    return str(int(d.timestamp()))


def wjson(path, when, title):
    with open(path, "w", encoding="utf-8") as fh:
        json.dump({"title": title,
                   "photoTakenTime": {"timestamp": ts_utc(when)}}, fh)


def main():
    tmp = os.path.realpath(tempfile.mkdtemp(prefix="org-mispair-"))
    os.environ["XDG_CACHE_HOME"] = os.path.join(tmp, "xdg")
    try:
        lib = os.path.join(tmp, "lib")
        album = os.path.join(lib, "album")
        # shuffled counters: (1) owns JSON(2)'s time and vice versa; (3) has no
        # camera date at all, so its JSON must not date it (family rate 0/2).
        jpg(os.path.join(album, "IMG(1).jpg"), "red")
        exif(os.path.join(album, "IMG(1).jpg"), "-DateTimeOriginal=2020:01:01 12:00:00")
        jpg(os.path.join(album, "IMG(2).jpg"), "blue")
        exif(os.path.join(album, "IMG(2).jpg"), "-DateTimeOriginal=2020:01:02 12:00:00")
        jpg(os.path.join(album, "IMG(3).jpg"), "green")
        wjson(os.path.join(album, "IMG.jpg.supplemental-metadata(1).json"),
              "2020-01-02 15:00:00", "IMG(2).jpg")
        wjson(os.path.join(album, "IMG.jpg.supplemental-metadata(2).json"),
              "2020-01-01 15:00:00", "IMG(1).jpg")
        wjson(os.path.join(album, "IMG.jpg.supplemental-metadata(3).json"),
              "2020-01-03 15:00:00", "IMG(3).jpg")

        dest = os.path.join(tmp, "dest")
        out = os.path.join(tmp, "out")
        cache = os.path.join(tmp, "cache.sqlite3")
        r = sh([sys.executable, "-I", os.path.join(SCRIPTS, "scan.py"), lib,
                "--dest", dest, "--out", out, "--tz", "America/Sao_Paulo",
                "--min-age", "0", "--cache", cache])
        check(r.returncode == 0, "scan exits 0", r.stderr[-1200:])
        if r.returncode != 0:
            return 1
        plan = json.load(open(os.path.join(out, "plan.json"), encoding="utf-8"))
        tv = plan.get("takeout_verification") or {}
        check(tv.get("repaired") == 2, "two shuffled pairings re-paired", str(tv))
        check(tv.get("untrusted") == 1, "no-camera file in bad family untrusted", str(tv))
        check(tv.get("unclaimed_json") == 1, "untrusted JSON counted unclaimed", str(tv))
        check(tv.get("judged") == 2 and tv.get("agreed") == 0,
              "family agreement judged on the original pairing", str(tv))

        groups = {os.path.basename(g["main"]): g for g in plan["groups"]}
        g1, g2, g3 = groups["IMG(1).jpg"], groups["IMG(2).jpg"], groups["IMG(3).jpg"]
        check((g1["date"]["datetime"] or "").startswith("2020-01-01 12:00:00"),
              "IMG(1) dated by its own camera clock", str(g1["date"]))
        check(os.path.basename(g1["takeout"] or "").endswith("(2).json"),
              "IMG(1) re-paired to JSON(2)", str(g1["takeout"]))
        check((g2["date"]["datetime"] or "").startswith("2020-01-02 12:00:00"),
              "IMG(2) dated by its own camera clock", str(g2["date"]))
        check(os.path.basename(g2["takeout"] or "").endswith("(1).json"),
              "IMG(2) re-paired to JSON(1)", str(g2["takeout"]))
        check(g3["takeout"] is None, "IMG(3) JSON detached (not paired)", str(g3["takeout"]))
        check(g3["date"]["datetime"] is None, "IMG(3) not dated from the untrusted JSON",
              str(g3["date"]))
        check(any(f.startswith("uncorroborated:") for f in g3["date"]["flags"]),
              "IMG(3) carries the untrusted-pairing flag", str(g3["date"]["flags"]))
        check(g3["final"] is None, "IMG(3) is a review group (no final name)", str(g3))

        ops = plan["operations"]
        by_src = {os.path.basename(op["src"]): op for op in ops}
        check("_revisar" in by_src["IMG(3).jpg"]["dst"],
              "IMG(3) goes to review", str(by_src.get("IMG(3).jpg")))
        j2 = by_src.get("IMG.jpg.supplemental-metadata(2).json")
        j1 = by_src.get("IMG.jpg.supplemental-metadata(1).json")
        check(j2 is not None and os.path.basename(j2["dst"]).startswith("2020-01-01_120000"),
              "JSON(2) travels with IMG(1)", str(j2))
        check(j1 is not None and os.path.basename(j1["dst"]).startswith("2020-01-02_120000"),
              "JSON(1) travels with IMG(2)", str(j1))
        check("IMG.jpg.supplemental-metadata(3).json" not in by_src,
              "untrusted JSON(3) is not moved with the file")
        ign = {os.path.basename(x["path"]): x["reason"] for x in plan["ignored"]}
        check(any(k.endswith("(3).json") and v.startswith("untrusted Takeout json")
                  for k, v in ign.items()),
              "untrusted JSON(3) listed as ignored with reason", str(ign))

        summary = open(os.path.join(out, "summary.txt"), encoding="utf-8").read()
        check("2 re-paired" in summary, "summary reports re-paired count", summary)
        check("1 untrusted" in summary, "summary reports untrusted count", summary)
        check("1 unclaimed json" in summary, "summary reports unclaimed JSONs", summary)

        # A camera-dated file whose paired JSON contradicts it and no sibling
        # matches: the JSON is ignored (never its date/GPS/people) and the file
        # goes to review with the contradiction flag.
        lib2 = os.path.join(tmp, "lib2")
        folder2 = os.path.join(lib2, "solo")
        jpg(os.path.join(folder2, "C.jpg"), "yellow")
        exif(os.path.join(folder2, "C.jpg"), "-DateTimeOriginal=2021:05:05 10:00:00")
        wjson(os.path.join(folder2, "C.jpg.supplemental-metadata.json"),
              "2021-06-06 10:00:00", "C.jpg")
        out2 = os.path.join(tmp, "out2")
        r2 = sh([sys.executable, "-I", os.path.join(SCRIPTS, "scan.py"), lib2,
                 "--dest", os.path.join(tmp, "dest2"), "--out", out2,
                 "--tz", "America/Sao_Paulo", "--min-age", "0", "--cache", cache])
        check(r2.returncode == 0, "scan2 exits 0", r2.stderr[-1200:])
        if r2.returncode == 0:
            p2 = json.load(open(os.path.join(out2, "plan.json"), encoding="utf-8"))
            g = p2["groups"][0]
            check(g["takeout"] is None
                  and (g["date"]["datetime"] or "").startswith("2021-05-05 10:00:00")
                  and g["date"]["status"] == "low-confidence",
                  "contradicted JSON ignored (camera date kept, review status)", str(g["date"]))
            check(any(f.startswith("conflict: Takeout sidecar photoTakenTime contradicts")
                      for f in g["date"]["flags"]),
                  "contradiction reason recorded", str(g["date"]["flags"]))
            op = next(x for x in p2["operations"] if os.path.basename(x["src"]) == "C.jpg")
            check("_revisar" in op["dst"], "contradicted pairing goes to review", str(op))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    print("test_takeout_mispair_595: %s"
          % ("ALL PASSED" if not FAILED else "%d FAILURES" % len(FAILED)))
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
