#!/usr/bin/env python3
"""#668: GoPro factory-default (clock reset) dates, clusters and recovery.

Run: python3 -I plugins/media-organize/tests/test_gopro_668.py
Synthetic fixtures only (ffmpeg + exiftool).
"""
import csv
import json
import os
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
PLUGIN = os.path.dirname(HERE)
SCRIPTS = os.path.join(PLUGIN, "skills", "media-organize", "scripts")
sys.path.insert(0, SCRIPTS)
import medialib as ml  # noqa: E402

FAILED = []
CHECKS = [0]
FF = ["ffmpeg", "-nostdin", "-hide_banner", "-v", "error", "-y"]


def check(msg, cond, detail=""):
    CHECKS[0] += 1
    if cond:
        print("ok   %s" % msg)
    else:
        FAILED.append(msg)
        print("FAIL %s %s" % (msg, detail))


def sh(args, ok=True):
    p = subprocess.run(args, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                       universal_newlines=True, timeout=300)
    if ok and p.returncode != 0:
        raise RuntimeError("%s failed: %s" % (args[:2], p.stderr[-400:]))
    return p


def vid(path, dto=None, make=None, model=None, extra=()):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    sh(FF + ["-f", "lavfi", "-i", "testsrc=size=64x64:rate=10:duration=1",
             "-c:v", "libx264", "-pix_fmt", "yuv420p", path])
    tags = list(extra)
    if dto:
        tags.append("-QuickTime:CreateDate=" + dto)
    if make:
        tags.append("-QuickTime:Make=" + make)
    if model:
        tags.append("-QuickTime:Model=" + model)
    if tags:
        sh(["exiftool", "-overwrite_original", "-q", "-q"] + tags + [path])


def jpg(path, dto=None):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    sh(FF + ["-f", "lavfi", "-i", "color=blue:size=48x32", "-frames:v", "1", path])
    if dto:
        sh(["exiftool", "-overwrite_original", "-q", "-q",
            "-DateTimeOriginal=" + dto, path])


def scan(lib, dest, out, extra=()):
    return sh([sys.executable, "-I", os.path.join(SCRIPTS, "scan.py"), lib,
               "--dest", dest, "--out", out, "--tz", "UTC", "--min-age", "0",
               "--cache", ""] + list(extra))


def plan_of(out):
    return json.load(open(os.path.join(out, "plan.json"), encoding="utf-8"))


def op_map(plan, lib, dest):
    return {os.path.relpath(o["src"], lib).replace(os.sep, "/"):
            os.path.relpath(o["dst"], dest).replace(os.sep, "/")
            for o in plan["operations"]}


def unit_detection():
    check("is_gopro: UserData Make", ml.is_gopro({"UserData:Make": "GoPro"}, "x.mp4"))
    check("is_gopro: handler tag",
          ml.is_gopro({"Track1:HandlerDescription": "GoPro AVC"}, "x.mp4"))
    check("is_gopro: firmware tag",
          ml.is_gopro({"UserData:FirmwareVersion": "HD5.01.01.60.00"}, "x.mp4"))
    check("is_gopro: HERO model",
          ml.is_gopro({"UserData:Model": "HERO7 Black"}, "x.mp4"))
    for name in ("GOPR0001.MP4", "GH010001.MP4", "GX010001.MP4", "GS010001.MP4",
                 "GOPR0002.nsfw.mp4", "Copy of GOPR0003 (1).MP4"):
        check("is_gopro: name %s" % name, ml.is_gopro({}, name))
    check("is_gopro: plain camera name is not GoPro",
          not ml.is_gopro({}, "IMG_0001.MP4") and not ml.is_gopro({"Make": "Canon"}, "x.jpg"))
    import datetime as dt
    for ymd in ((2000, 1, 1), (2001, 1, 1), (2002, 1, 1), (2009, 1, 3),
                (2009, 1, 8), (2010, 1, 1), (2013, 1, 1), (2015, 1, 1),
                (2013, 1, 2)):  # following day of a GoPro reset session
        check("reset default %s GoPro" % (ymd,),
              ml.is_clock_reset_date(dt.datetime(*ymd, 10, 0), {}, "GOPR0001.MP4"))
    check("reset default 2009-01-05 general camera Make",
          ml.is_clock_reset_date(dt.datetime(2009, 1, 5, 10, 0), {"Make": "Canon"}, "a.jpg"))
    check("following day for a non-GoPro camera Make is NOT reset",
          not ml.is_clock_reset_date(dt.datetime(2013, 1, 2, 10, 0), {"Make": "Canon"}, "a.jpg"))
    check("non-GoPro no-Make 2009-01-05 is NOT reset",
          not ml.is_clock_reset_date(dt.datetime(2009, 1, 5, 10, 0), {}, "a.jpg"))
    check("correct-clock GoPro dates are NOT reset",
          not ml.is_clock_reset_date(dt.datetime(2013, 6, 15, 10, 0), {}, "GOPR0001.MP4")
          and not ml.is_clock_reset_date(dt.datetime(2009, 2, 10, 10, 0), {}, "GOPR0001.MP4")
          and not ml.is_clock_reset_date(dt.datetime(2013, 1, 10, 10, 0), {}, "GOPR0001.MP4"))


def default_days_fixture(tmp):
    """One fixture per default day + multi-day session + correct-clock clips."""
    lib = os.path.join(tmp, "defaults", "lib")
    dest = os.path.join(tmp, "defaults", "dest")
    out = os.path.join(tmp, "defaults", "plan")
    cases = [
        ("2000:01:01 10:00:00", "GOPR0001.MP4", "GoPro"),
        ("2001:01:01 10:00:00", "GOPR0002.MP4", "GoPro"),
        ("2002:01:01 10:00:00", "GOPR0003.MP4", "GoPro"),
        ("2009:01:03 10:00:00", "GOPR0004.MP4", "GoPro"),
        ("2009:01:08 10:00:00", "GOPR0005.MP4", "GoPro"),
        ("2010:01:01 10:00:00", "GH010006.MP4", "GoPro"),
        ("2013:01:01 23:00:00", "GOPR0007.MP4", "GoPro"),
        ("2013:01:02 09:00:00", "GOPR0008.MP4", "GoPro"),
        # Takeout-style re-encode: no camera Make, GoPro name marker only
        ("2015:01:01 10:00:00", "GX010009.MP4", None),
    ]
    for dto, name, make in cases:
        vid(os.path.join(lib, name), dto, make=make,
            model=("HERO5 Black" if make else None))
    # correct-clock real clips from those years: must NOT be sent to _revisar
    vid(os.path.join(lib, "GOPR0090.MP4"), "2013:06:15 10:00:00", make="GoPro")
    vid(os.path.join(lib, "GOPR0091.MP4"), "2009:02:10 10:00:00", make="GoPro")
    jpg(os.path.join(lib, "plain.jpg"), "2009:01:05 10:00:00")
    p = scan(lib, dest, out)
    check("default-days scan rc=0", p.returncode == 0, p.stderr[-300:])
    plan = plan_of(out)
    m = op_map(plan, lib, dest)
    for dto, name, _make in cases:
        check("default-day fixture %s -> _revisar" % name,
              m.get(name) == "_revisar/" + name, "%s -> %r" % (name, m.get(name)))
    check("real clip 2013-06-15 organizes by its correct clock",
          m.get("GOPR0090.MP4") == "2013/2013-06-15_100000.mp4", str(m.get("GOPR0090.MP4")))
    check("real clip 2009-02-10 organizes by its correct clock",
          m.get("GOPR0091.MP4") == "2009/2009-02-10_100000.mp4", str(m.get("GOPR0091.MP4")))
    check("non-GoPro 2009-01-05 without Make is not a GoPro reset",
          m.get("plain.jpg") == "2009/2009-01-05_100000.jpg", str(m.get("plain.jpg")))
    clusters = plan.get("clusters") or []
    check("reset suspects grouped into clusters", len(clusters) == 7, str(len(clusters)))
    by_year = {}
    for c in clusters:
        by_year[c["default_date"][:4]] = c
    check("2009 multi-day session is ONE cluster with 2 clips",
          len(by_year.get("2009", {}).get("clips", [])) == 2,
          str(by_year.get("2009")))
    c2013 = by_year.get("2013", {})
    check("2013 multi-day session is ONE cluster with 2 clips and real span",
          len(c2013.get("clips", [])) == 2 and c2013.get("span_seconds", 0) > 3600
          and c2013.get("clock_start", "").startswith("2013-01-01")
          and c2013.get("clock_end", "").startswith("2013-01-02"), str(c2013))
    check("clusters.csv written with every suspect",
          os.path.isfile(os.path.join(out, "clusters.csv"))
          and len(list(csv.DictReader(open(os.path.join(out, "clusters.csv"),
                                           encoding="utf-8")))) == 9)
    check("summary reports the cluster count (no paths)",
          "GoPro clock-reset clusters: 7" in p.stdout, p.stdout[-400:])
    rev = {r["path"]: r for r in csv.DictReader(
        open(os.path.join(out, "review.csv"), encoding="utf-8"))}
    gopro_review = [r for pth, r in rev.items() if os.path.basename(pth).startswith(("GOPR", "GH", "GX"))]
    check("review flags name the reset default rejection",
          gopro_review and all("camera clock reset default date" in r["flags"]
                               or r["status"] == "ok" for r in gopro_review))
    return lib, dest, out, clusters


def recover_and_persist(tmp):
    lib = os.path.join(tmp, "rec", "lib")
    dest = os.path.join(tmp, "rec", "dest")
    out = os.path.join(tmp, "rec", "plan")
    clips = [("2013:01:01 23:00:00", "GOPR1001.MP4"),
             ("2013:01:01 23:00:30", "GOPR1002.MP4"),
             ("2013:01:01 23:05:00", "GOPR1003.MP4")]
    for dto, name in clips:
        vid(os.path.join(lib, name), dto, make="GoPro", model="HERO5 Black")
    p = scan(lib, dest, out)
    check("recover fixture scan rc=0", p.returncode == 0, p.stderr[-300:])
    plan = plan_of(out)
    check("recover fixture one 2013 cluster",
          len(plan.get("clusters") or []) == 1, str(plan.get("clusters")))
    # multi-day window: no invented day
    recdir = os.path.join(tmp, "rec")
    p = sh([sys.executable, "-I", os.path.join(SCRIPTS, "recover_dates.py"), out,
            "--tz", "UTC", "--no-ocr", "--trip-window", "2019-07-10:2019-07-12",
            "--overrides", os.path.join(recdir, "ov_multi.csv")])
    check("recover multi-day window rc=0", p.returncode == 0, p.stderr[-400:])
    rows = list(csv.DictReader(open(os.path.join(out, "cluster_recovery.csv"),
                                    encoding="utf-8")))
    check("multi-day window proposes no day (never invented)",
          len(rows) == 1 and rows[0]["proposed_day"] == ""
          and rows[0]["day_confidence"] == "none"
          and "2019-07-10..2019-07-12" in rows[0]["day_evidence"], str(rows))
    # single-day window: proposes the day + synthetic noon offset, intervals kept.
    # The chosen day is itself inside the GoPro reset window (2013-01-02): the
    # approved override must survive a rescan, not be rejected as a reset date.
    ov = os.path.join(recdir, "overrides.csv")
    p = sh([sys.executable, "-I", os.path.join(SCRIPTS, "recover_dates.py"), out,
            "--tz", "UTC", "--no-ocr", "--trip-window", "2013-01-02:2013-01-02",
            "--overrides", ov, "--sheets"])
    check("recover single-day window rc=0", p.returncode == 0, p.stderr[-400:])
    crow = list(csv.DictReader(open(os.path.join(out, "cluster_recovery.csv"),
                                    encoding="utf-8")))[0]
    check("cluster proposal: day medium, time synthetic (separate confidences)",
          crow["proposed_day"] == "2013-01-02"
          and crow["day_confidence"] == "medium"
          and crow["time_confidence"] == "synthetic", str(crow))
    check("synthetic offset keeps the real clock intervals",
          crow["first_proposed"] == "2013-01-02 12:00:00"
          and crow["last_proposed"] == "2013-01-02 12:05:00", str(crow))
    check("cluster contact sheets rendered",
          all(os.path.isfile(x) for x in crow["sheets"].split(" | ") if x)
          and len(crow["sheets"].split(" | ")) == 3, crow["sheets"])
    orows = list(csv.DictReader(open(ov, encoding="utf-8")))
    src_rows = {os.path.basename(r["path"]): r for r in orows
                if "/lib/" in r["path"].replace(os.sep, "/")}
    check("overrides file leaves approved_datetime empty for approval",
          len(src_rows) == 3 and all(r["approved_datetime"] == "" for r in orows))
    check("overrides proposes intervals per clip",
          [src_rows[n]["proposed_datetime"] for n in
           ("GOPR1001.MP4", "GOPR1002.MP4", "GOPR1003.MP4")]
          == ["2013-01-02 12:00:00", "2013-01-02 12:00:30", "2013-01-02 12:05:00"],
          str({k: v["proposed_datetime"] for k, v in src_rows.items()}))
    # user approves: copy proposed into approved_datetime, then scan --overrides
    for r in orows:
        if r["proposed_datetime"]:
            r["approved_datetime"] = r["proposed_datetime"]
    with open(ov, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(orows[0].keys()))
        w.writeheader()
        w.writerows(orows)
    out2 = os.path.join(tmp, "rec", "plan2")
    p = scan(lib, dest, out2, extra=("--overrides", ov))
    check("approved override scan rc=0", p.returncode == 0, p.stderr[-400:])
    plan2 = plan_of(out2)
    m = op_map(plan2, lib, dest)
    check("approved cluster override names every clip with relative intervals",
          m.get("GOPR1001.MP4") == "2013/2013-01-02_120000.mp4"
          and m.get("GOPR1002.MP4") == "2013/2013-01-02_120030.mp4"
          and m.get("GOPR1003.MP4") == "2013/2013-01-02_120500.mp4", str(m))
    check("override plan persists XMP sidecars beside the organised copies",
          sum(1 for o in plan2["operations"] if o["role"] == "xmp-persist") == 3,
          str([o["role"] for o in plan2["operations"]]))
    ap = sh([sys.executable, "-I", os.path.join(SCRIPTS, "apply.py"),
             os.path.join(out2, "plan.json"), "--apply", "--mode", "copy"])
    check("apply override plan rc=0", ap.returncode == 0, ap.stderr[-400:])
    for name in ("2013-01-02_120000.mp4", "2013-01-02_120000.xmp",
                 "2013-01-02_120030.mp4", "2013-01-02_120500.mp4"):
        check("DEST has %s" % name,
              os.path.isfile(os.path.join(dest, "2013", name)))
    # rescan after apply must NOT revert the corrected date
    out3 = os.path.join(tmp, "rec", "plan3")
    p = scan(dest, dest, out3)
    check("rescan DEST rc=0", p.returncode == 0, p.stderr[-400:])
    plan3 = plan_of(out3)
    gdata = {os.path.basename(g["main"]): g["date"] for g in plan3["groups"]}
    check("rescan keeps the corrected date from the persisted XMP sidecar",
          gdata.get("2013-01-02_120000.mp4", {}).get("status") == "ok"
          and gdata.get("2013-01-02_120000.mp4", {}).get("datetime", "").startswith("2013-01-02 12:00:00")
          and "sidecar" in (gdata.get("2013-01-02_120000.mp4", {}).get("source") or ""),
          str(gdata))
    check("approved override inside the reset window is not rejected on rescan",
          not any("camera clock reset" in str(c.get("rejected") or "")
                  for g in plan3["groups"] if os.path.basename(g["main"]) == "2013-01-02_120000.mp4"
                  for c in g["date"].get("candidates", []) if c.get("source", "").startswith("sidecar ")),
          str([g for g in plan3["groups"] if os.path.basename(g["main"]) == "2013-01-02_120000.mp4"]))
    rev = list(csv.DictReader(open(os.path.join(out3, "review.csv"), encoding="utf-8")))
    check("rescan sends none of the corrected clips to review/_revisar",
          not any(os.path.basename(r["path"]) in
                  ("2013-01-02_120000.mp4", "2013-01-02_120030.mp4", "2013-01-02_120500.mp4")
                  and r["status"] != "ok" for r in rev), str(rev))
    # undo removes the copies including the persisted sidecar
    un = sh([sys.executable, "-I", os.path.join(SCRIPTS, "undo.py"),
             os.path.join(out2, "journal.jsonl")])
    check("undo override apply rc=0", un.returncode == 0, un.stderr[-300:])
    left = [os.path.relpath(os.path.join(dp, f), dest).replace(os.sep, "/")
            for dp, _dn, fs in os.walk(dest) for f in fs]
    check("undo removed the copies and the persisted sidecars", left == [], str(left))


def reference_photos(tmp):
    lib = os.path.join(tmp, "ref", "lib")
    dest = os.path.join(tmp, "ref", "dest")
    out = os.path.join(tmp, "ref", "plan")
    vid(os.path.join(lib, "GOPR2001.MP4"), "2015:01:01 10:00:00", make="GoPro")
    refdir = os.path.join(tmp, "ref", "refphotos")
    jpg(os.path.join(refdir, "phone1.jpg"), "2018:05:05 09:10:11")
    jpg(os.path.join(refdir, "phone2.jpg"), "2018:05:05 18:00:00")
    jpg(os.path.join(refdir, "nodate.jpg"))
    p = scan(lib, dest, out)
    check("reference fixture scan rc=0", p.returncode == 0, p.stderr[-300:])
    ov = os.path.join(tmp, "ref", "ov.csv")
    p = sh([sys.executable, "-I", os.path.join(SCRIPTS, "recover_dates.py"), out,
            "--tz", "UTC", "--no-ocr", "--reference-photos", refdir,
            "--overrides", ov])
    check("recover --reference-photos rc=0", p.returncode == 0, p.stderr[-400:])
    rp = list(csv.DictReader(open(os.path.join(out, "reference_photos.csv"),
                                  encoding="utf-8")))
    check("reference_photos.csv lists only trustworthy dated photos",
          len(rp) == 2 and all(r["datetime"].startswith("2018-05-05") for r in rp), str(rp))
    crow = list(csv.DictReader(open(os.path.join(out, "cluster_recovery.csv"),
                                    encoding="utf-8")))[0]
    check("reference photos narrow the window to their single day",
          crow["proposed_day"] == "2018-05-05" and crow["day_confidence"] == "medium"
          and "single day" in crow["day_evidence"], str(crow))
    # --cluster-day overrides a multi-day window; --cluster-time sets start time
    p = sh([sys.executable, "-I", os.path.join(SCRIPTS, "recover_dates.py"), out,
            "--tz", "UTC", "--no-ocr", "--trip-window", "2020-01-01:2020-01-05",
            "--cluster-day", "C1=2020-01-03", "--cluster-time", "C1=12:30:00",
            "--overrides", ov])
    check("recover --cluster-day/--cluster-time rc=0", p.returncode == 0, p.stderr[-400:])
    crow = list(csv.DictReader(open(os.path.join(out, "cluster_recovery.csv"),
                                    encoding="utf-8")))[0]
    check("explicit cluster day/offset applied with honest confidence",
          crow["proposed_day"] == "2020-01-03" and crow["day_confidence"] == "high"
          and crow["time_confidence"] == "high"
          and crow["first_proposed"] == "2020-01-03 12:30:00", str(crow))


def usage_errors(tmp):
    out = os.path.join(tmp, "usage", "plan")
    os.makedirs(out, exist_ok=True)
    json.dump({"schema": 1, "tool": "media-organize", "groups": [], "operations": [],
               "sources": []}, open(os.path.join(out, "plan.json"), "w"))
    open(os.path.join(out, "review.csv"), "w").write(
        "path,status,best_guess,best_source,flags,candidates,floor_year,approved_datetime\n")
    cases = [("--trip-window", "bad"), ("--trip-window", "2020-01-05:2020-01-01"),
             ("--cluster-day", "noequals"), ("--cluster-time", "C1=bogus"),
             ("--reference-photos", os.path.join(tmp, "missing-dir"))]
    for flag, val in cases:
        p = sh([sys.executable, "-I", os.path.join(SCRIPTS, "recover_dates.py"), out,
                "--no-ocr", flag, val], ok=False)
        check("usage error %s %s exits 2" % (flag, val),
              p.returncode == 2 and "Traceback" not in (p.stdout + p.stderr),
              "rc=%d %s" % (p.returncode, p.stderr[-200:]))


def main():
    tmp = tempfile.mkdtemp(prefix="org668_")
    try:
        unit_detection()
        if shutil.which("ffmpeg") and shutil.which("exiftool"):
            default_days_fixture(tmp)
            recover_and_persist(tmp)
            reference_photos(tmp)
            usage_errors(tmp)
        else:
            print("SKIP e2e: ffmpeg/exiftool missing")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    print("\n%d checks, %d failed" % (CHECKS[0], len(FAILED)))
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
