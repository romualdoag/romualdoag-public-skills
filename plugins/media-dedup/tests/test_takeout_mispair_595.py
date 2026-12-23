#!/usr/bin/env python3
"""DEDUP-TAKEOUT-MISPAIR (#595): shared Takeout pairing verification for dedup.

Fail-before coverage:
  1. shared helpers (family key, instant match at whole/half-hour offsets,
     verify_takeout_pairings) repair shuffled counters, trust a family with
     >= 95% agreement over >= 5 camera-dated files, untrust shared families
     without camera evidence, and count unclaimed JSONs;
  2. dedup end-to-end: a duplicate group whose sidecars are untrusted JSONs
     gets no sidecar_score/date/GPS/people from them, no metadata hints or
     conflicts from them, and the JSONs are detached from the plan members
     (so --merge-metadata cannot copy their GPS/people into the keeper).

Run: python3 -I plugins/media-dedup/tests/test_takeout_mispair_595.py
"""
import datetime as dt
import json
import os
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
SCRIPTS = os.path.join(ROOT, "skills", "media-dedup", "scripts")
sys.path.insert(0, SCRIPTS)
import medialib as ml  # noqa: E402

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


def ts_utc(text):
    d = dt.datetime.strptime(text, "%Y-%m-%d %H:%M:%S").replace(tzinfo=dt.timezone.utc)
    return str(int(d.timestamp()))


def wjson(path, when, title, people=None, gps=None):
    data = {"title": title, "photoTakenTime": {"timestamp": ts_utc(when)}}
    if people:
        data["people"] = [{"name": n} for n in people]
    if gps:
        data["geoData"] = {"latitude": gps[0], "longitude": gps[1]}
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(data, fh)


def shared_helpers():
    check(ml.takeout_family_key("IMG(1).JPG") == "img.jpg"
          and ml.takeout_family_key("IMG.jpg.supplemental-metadata(2).json") == "img.jpg"
          and ml.takeout_family_key("IMG.jpg") == "img.jpg",
          "family key unifies counter / supplemental-metadata / case spellings")
    cam = dt.datetime(2020, 1, 1, 12, 0, 0)
    check(ml.takeout_instant_matches(cam, dt.datetime(2020, 1, 1, 15, 0, 0)),
          "instant match accepts a whole-hour offset")
    check(ml.takeout_instant_matches(cam, dt.datetime(2020, 1, 1, 17, 30, 0)),
          "instant match accepts a half-hour offset")
    check(not ml.takeout_instant_matches(cam, dt.datetime(2020, 1, 1, 15, 0, 2)),
          "instant match rejects a 2 s gap")
    check(ml.takeout_times_agree(cam, dt.datetime(2020, 1, 1, 23, 0, 0)) is True
          and ml.takeout_times_agree(cam, dt.datetime(2020, 1, 2, 3, 0, 0)) is False,
          "agreement tolerance is 14 h")

    tmp = os.path.realpath(tempfile.mkdtemp(prefix="dedup-mispair-unit-"))
    try:
        d = os.path.join(tmp, "album")
        os.makedirs(d)
        # shuffled counters + one file without a camera date
        wjson(os.path.join(d, "IMG.jpg.supplemental-metadata(1).json"),
              "2020-01-02 15:00:00", "IMG(2).jpg")
        wjson(os.path.join(d, "IMG.jpg.supplemental-metadata(2).json"),
              "2020-01-01 15:00:00", "IMG(1).jpg")
        wjson(os.path.join(d, "IMG.jpg.supplemental-metadata(3).json"),
              "2020-01-03 15:00:00", "IMG(3).jpg")
        m1, m2, m3 = (os.path.join(d, n) for n in ("IMG(1).jpg", "IMG(2).jpg", "IMG(3).jpg"))
        units = [
            {"path": m1, "sidecars": [os.path.join(d, "IMG.jpg.supplemental-metadata(1).json")],
             "takeout": os.path.join(d, "IMG.jpg.supplemental-metadata(1).json")},
            {"path": m2, "sidecars": [os.path.join(d, "IMG.jpg.supplemental-metadata(2).json")],
             "takeout": os.path.join(d, "IMG.jpg.supplemental-metadata(2).json")},
            {"path": m3, "sidecars": [os.path.join(d, "IMG.jpg.supplemental-metadata(3).json")],
             "takeout": os.path.join(d, "IMG.jpg.supplemental-metadata(3).json")},
        ]
        meta = {
            os.path.abspath(m1): {"ExifIFD:DateTimeOriginal": "2020:01:01 12:00:00"},
            os.path.abspath(m2): {"ExifIFD:DateTimeOriginal": "2020:01:02 12:00:00"},
            os.path.abspath(m3): {},
        }
        fj = {d: [p for p in (u["takeout"] for u in units)]}
        st = ml.verify_takeout_pairings(units, meta, fj, organize=False)
        check(st["repaired"] == 2 and st["untrusted"] == 1 and st["unclaimed_json"] == 1,
              "shared verify repairs shuffled counters and untrusts the no-camera file",
              str(st))
        check(os.path.basename(units[0]["takeout"] or "").endswith("(2).json")
              and os.path.basename(units[1]["takeout"] or "").endswith("(1).json"),
              "shared verify swaps the two JSON pairings")
        check(units[2]["takeout"] is None
              and not any(s.lower().endswith(".json") for s in units[2]["sidecars"]),
              "untrusted JSON is detached from the unit")
        check(units[2]["takeout_verdict"]["status"] == "untrusted"
              and units[2]["takeout_flags"][0].startswith("uncorroborated:"),
              "untrusted verdict carries a review reason", str(units[2]))

        # trusted family: >= 5 camera-dated files agree >= 95% -> the file
        # without a camera date keeps its counter-paired JSON.
        d2 = os.path.join(tmp, "good")
        os.makedirs(d2)
        good_units, good_meta, good_jsons = [], {}, []
        for n in range(1, 7):
            media = os.path.join(d2, "G(%d).jpg" % n)
            js = os.path.join(d2, "G.jpg.supplemental-metadata(%d).json" % n)
            wjson(js, "2020-02-%02d 15:00:00" % n, "G(%d).jpg" % n)
            good_jsons.append(js)
            good_units.append({"path": media, "sidecars": [js], "takeout": js})
            if n <= 5:
                good_meta[os.path.abspath(media)] = {
                    "ExifIFD:DateTimeOriginal": "2020:02:%02d 12:00:00" % n}
        st2 = ml.verify_takeout_pairings(good_units, good_meta, {d2: good_jsons},
                                         organize=False)
        check(st2["verified"] == 6 and st2["untrusted"] == 0,
              "trusted family keeps the JSON of its no-camera file", str(st2))
        check(good_units[5]["takeout"] == good_jsons[5]
              and good_units[5]["takeout_verdict"]["status"] == "verified",
              "no-camera file in a >= 95% family stays verified")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def dedup_e2e():
    tmp = os.path.realpath(tempfile.mkdtemp(prefix="dedup-mispair-e2e-"))
    os.environ["XDG_CACHE_HOME"] = os.path.join(tmp, "xdg")
    try:
        lib = os.path.join(tmp, "lib")
        folder = os.path.join(lib, "album")
        os.makedirs(folder)
        p1 = os.path.join(folder, "A(1).jpg")
        r = sh(FF + ["-f", "lavfi", "-i", "color=red:size=64x48", "-frames:v", "1", p1])
        assert r.returncode == 0, r.stderr
        p2 = os.path.join(folder, "A(2).jpg")
        shutil.copy2(p1, p2)  # byte-identical duplicate
        old = 1_600_000_000
        os.utime(p1, (old, old))
        os.utime(p2, (old, old))
        # no EXIF camera date on either: the family is shared (2 media + 2
        # JSONs) and has no camera-dated sample to judge it -> untrusted.
        wjson(os.path.join(folder, "A.jpg.supplemental-metadata(1).json"),
              "2020-01-01 15:00:00", "A(1).jpg", people=["Alice"], gps=(10.0, 20.0))
        wjson(os.path.join(folder, "A.jpg.supplemental-metadata(2).json"),
              "2020-01-02 15:00:00", "A(2).jpg", people=["Bob"], gps=(30.0, 40.0))
        out = os.path.join(tmp, "out")
        cache = os.path.join(tmp, "cache.sqlite3")
        r = sh([sys.executable, "-I", os.path.join(SCRIPTS, "scan.py"), lib,
                "--out", out, "--min-age", "0", "--cache", cache,
                "--exact-only", "--no-thumbs"])
        check(r.returncode == 0, "dedup scan exits 0", r.stderr[-1200:])
        if r.returncode != 0:
            return
        plan = json.load(open(os.path.join(out, "plan.json"), encoding="utf-8"))
        tv = plan.get("takeout_verification") or {}
        check(tv.get("untrusted") == 2 and tv.get("unclaimed_json") == 2,
              "dedup reports untrusted/unclaimed JSONs", str(tv))
        check(len(plan.get("groups") or []) == 1, "duplicate group planned",
              str(plan.get("groups")))
        for g in plan.get("groups") or []:
            check(g.get("metadata_hints") == [] and g.get("metadata_conflicts") == [],
                  "no metadata hints/conflicts from untrusted JSONs", str(g.get("metadata_hints")))
            for mbr in g["members"]:
                check(not any(s.lower().endswith(".json") for s in (mbr.get("sidecars") or [])),
                      "untrusted JSON detached from plan member", str(mbr.get("sidecars")))
        summary = open(os.path.join(out, "summary.txt"), encoding="utf-8").read()
        check("2 untrusted" in summary and "2 unclaimed json" in summary,
              "dedup summary reports untrusted and unclaimed counts", summary)

        # The merge planner reads member sidecars from the plan: with the JSONs
        # detached it has nothing to copy (no GPS/people from an untrusted sidecar).
        sys.path.insert(0, SCRIPTS)
        import apply as dedup_apply  # noqa: E402
        for g in plan.get("groups") or []:
            ops, notes = dedup_apply.plan_merge(g, {})
            check("gps" not in ops and "people" not in ops,
                  "merge planner copies no GPS/people from untrusted JSONs",
                  str((ops, notes)))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def main():
    for tool in ("ffmpeg", "ffprobe", "exiftool"):
        if not shutil.which(tool):
            print("FAIL: %s not found" % tool)
            return 1
    shared_helpers()
    dedup_e2e()
    print("test_takeout_mispair_595: %s"
          % ("ALL PASSED" if not FAILED else "%d FAILURES" % len(FAILED)))
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
