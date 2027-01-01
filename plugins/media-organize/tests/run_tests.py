#!/usr/bin/env python3
"""End-to-end tests for media-organize with SYNTHETIC files only.

Usage: python3 -I tests/run_tests.py [WORKDIR]
Builds a fake library (ffmpeg test patterns + exiftool-written metadata),
runs scan.py, checks every planned name, then apply/undo in copy and move mode.
"""
import csv
import hashlib
import json
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import time
import unicodedata

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPTS = os.path.join(ROOT, "skills", "media-organize", "scripts")
FF = ["ffmpeg", "-nostdin", "-hide_banner", "-v", "error", "-y"]
TZ = "America/Sao_Paulo"


def sh(cmd, ok=True):
    p = subprocess.run(cmd, capture_output=True, text=True)
    if ok and p.returncode != 0:
        raise RuntimeError(" ".join(cmd) + "\n" + p.stderr + p.stdout)
    return p


def jpg(path, color="red"):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    sh(FF + ["-f", "lavfi", "-i", f"color={color}:size=64x48", "-frames:v", "1", path])


def vid(path, size="320x240", dur=1):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    sh(FF + ["-f", "lavfi", "-i", f"testsrc2=size={size}:duration={dur}", "-c:v", "libx264",
             "-pix_fmt", "yuv420p", path])


def exif(path, *tags):
    sh(["exiftool", "-q", "-overwrite_original", *tags, path])


def xmp_sidecar(path, iso):
    open(path, "w").write(
        '<x:xmpmeta xmlns:x="adobe:ns:meta/"><rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">'
        '<rdf:Description rdf:about="" xmlns:photoshop="http://ns.adobe.com/photoshop/1.0/">'
        f'<photoshop:DateCreated>{iso}</photoshop:DateCreated></rdf:Description></rdf:RDF></x:xmpmeta>')


def apple_still(path, cid, dto=None, color="red"):
    """Synthetic Live Photo still: a JPEG with a minimal Apple MakerNotes block holding
    ContentIdentifier (tag 0x0011), the Live ID real HEIC/JPG stills carry."""
    jpg(path, color)
    raw = cid.encode() + b"\0"
    mn = (b"Apple iOS\0\x00\x01MM" + struct.pack(">H", 1)
          + struct.pack(">HHII", 0x0011, 2, len(raw), 32) + struct.pack(">I", 0) + raw)
    mnf = path + ".mn.tmp"
    with open(mnf, "wb") as f:
        f.write(mn)
    exif(path, "-Make=Apple", "-Model=iPhone", f"-MakerNotes<={mnf}",
         *([f"-DateTimeOriginal={dto}"] if dto else []))
    os.unlink(mnf)
    got = sh(["exiftool", "-s3", "-ContentIdentifier", path]).stdout.strip()
    assert got == cid, f"fixture: ContentIdentifier not written to {path} ({got!r})"


def raw_file(path, dto):
    """Synthetic RAW: a TIFF (DNG is TIFF-based) named .DNG with DateTimeOriginal."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tif = path + ".tmp.tif"
    sh(FF + ["-f", "lavfi", "-i", "color=gray:size=64x48", "-frames:v", "1", tif])
    os.replace(tif, path)
    exif(path, f"-DateTimeOriginal={dto}")
    got = sh(["exiftool", "-s3", "-DateTimeOriginal", path]).stdout.strip()
    assert got == dto, f"fixture: DateTimeOriginal not written to {path} ({got!r})"


def live_video(path, cid=None, created=None):
    """Synthetic Live Photo motion part: Keys:ContentIdentifier + Keys:CreationDate (local+offset)."""
    vid(path)
    tags = ([f"-Keys:ContentIdentifier={cid}"] if cid else []) + \
        ([f"-Keys:CreationDate={created}"] if created else [])
    if tags:
        exif(path, *tags)
    if cid:
        got = sh(["exiftool", "-s3", "-ContentIdentifier", path]).stdout.strip()
        assert got == cid, f"fixture: ContentIdentifier not written to {path} ({got!r})"


def build(lib):
    # 1-2: burst, same second, sub-seconds decide the order (named reversed on purpose)
    jpg(f"{lib}/cam/B.jpg", "blue"); exif(f"{lib}/cam/B.jpg", "-DateTimeOriginal=2020:01:02 10:00:00", "-SubSecTimeOriginal=50")
    jpg(f"{lib}/cam/A.jpg", "green"); exif(f"{lib}/cam/A.jpg", "-DateTimeOriginal=2020:01:02 10:00:00", "-SubSecTimeOriginal=20")
    # 3: unique second, no suffix; extension normalised to lower case
    jpg(f"{lib}/cam/C.JPG"); exif(f"{lib}/cam/C.JPG", "-DateTimeOriginal=2020:01:02 10:00:05")
    # 4: Apple Photos export - XMP sidecar wins over EXIF, sidecar travels
    jpg(f"{lib}/export/IMG_0001.JPG"); exif(f"{lib}/export/IMG_0001.JPG", "-DateTimeOriginal=2019:05:05 05:05:05")
    xmp_sidecar(f"{lib}/export/IMG_0001.xmp", "2019-05-06T07:08:09-03:00")
    # 5: Live Photo: still + MOV with the same Live ID (O06: a shared stem alone is no evidence)
    apple_still(f"{lib}/live/IMG_0100.JPG", "00000000-0000-0000-0000-000000000100", "2021:03:04 12:00:00")
    live_video(f"{lib}/live/IMG_0100.MOV", "00000000-0000-0000-0000-000000000100", "2021:03:04 12:00:00-03:00")
    # 6: video with QuickTime CreateDate in UTC; Jan 2009 Sao Paulo had DST (-02:00)
    # (plain name: GOPR* with a reset-window day is a GoPro suspect since #668)
    vid(f"{lib}/vid/cam2009.mp4"); exif(f"{lib}/vid/cam2009.mp4", "-QuickTime:CreateDate=2009:01:03 10:04:39")
    # 7: Google Photos download name is UTC
    vid(f"{lib}/g/20090105_120000_ABCDEF12.mp4"); exif(f"{lib}/g/20090105_120000_ABCDEF12.mp4", "-QuickTime:CreateDate=2009:01:05 12:00:00")
    # 8: phone wrote LOCAL time into QuickTime (equals camera filename) - no UTC shift
    vid(f"{lib}/phone/VID_20140612_101530.mp4"); exif(f"{lib}/phone/VID_20140612_101530.mp4", "-QuickTime:CreateDate=2014:06:12 10:15:30")
    xmp_sidecar(f"{lib}/phone/VID_20140612_101530.xmp", "2014-06-12T07:15:30-03:00")  # wrong (treated as UTC)
    # 9: iOS screen recording with Unix time in name vs invented 2007 date -> conflict/review
    vid(f"{lib}/rec/RPReplay_Final1700000000.mp4", "180x320"); exif(f"{lib}/rec/RPReplay_Final1700000000.mp4", "-QuickTime:CreateDate=2007:10:02 14:00:32", "-QuickTime:HandlerDescription=ISO Media file produced by Google Inc.")
    # 10: impossible date for a portrait full-HD video -> suspicious/review
    vid(f"{lib}/old/00000000-1111-2222-3333-444444444444.mp4", "1080x1920"); exif(f"{lib}/old/00000000-1111-2222-3333-444444444444.mp4", "-QuickTime:CreateDate=1972:10:15 15:32:20")
    # 11: Google Takeout with truncated json name and (1) placement
    long = "a_very_long_file_name_from_google_photos_takeout"
    jpg(f"{lib}/takeout/{long}(1).jpg")
    json.dump({"photoTakenTime": {"timestamp": "1600000000"}},
              open(f"{lib}/takeout/{long}.jpg.supplemental-met(1).json", "w"))
    # 12: no date at all -> review
    jpg(f"{lib}/misc/scan.png")
    # 13: WhatsApp (date only) -> review unless approved
    jpg(f"{lib}/wa/IMG-20200315-WA0031.jpg")
    # 14: same second as an existing bare name in the destination
    jpg(f"{lib}/cam/D.jpg"); exif(f"{lib}/cam/D.jpg", "-DateTimeOriginal=2018:08:08 08:08:08")


def run_scan(lib, dest, out, extra=()):
    p = sh([sys.executable, "-I", f"{SCRIPTS}/scan.py", lib, "--dest", dest, "--out", out,
            "--tz", TZ, "--min-age", "0", *extra])
    return json.load(open(f"{out}/plan.json")), p.stdout


def tree(d):
    return sorted(os.path.relpath(os.path.join(r, f), d) for r, _, fs in os.walk(d) for f in fs)


def _rel(path, base):
    """Plan-relative path with forward slashes (Windows relpath uses backslashes).

    Every plan-derived key compared against a `/`-literal in this suite goes
    through here. On POSIX it is the identity function."""
    return os.path.relpath(path, base).replace(os.sep, "/")


def _sparse_unsupported_reason():
    if os.name == "nt":
        return ("Windows has no st_blocks: the sparse stub is undetectable there "
                "(real Windows placeholders are covered by the st_file_attributes "
                "check instead, see ICLOUD-WIN)")
    return "this FS allocates blocks on truncate"


def x03_tests(w):
    """X03 (#58): shared metadata cache + a placeholder holds back its WHOLE unit."""
    r = {}
    lib = f"{w}/xlib"
    # Live pair: dated still + same-stem video placeholder (never read: no metadata)
    jpg(f"{lib}/pair/IMG_9000.JPG")
    exif(f"{lib}/pair/IMG_9000.JPG", "-DateTimeOriginal=2022:06:06 06:06:06")
    stub = f"{lib}/pair/IMG_9000.MOV"
    os.makedirs(os.path.dirname(stub), exist_ok=True)
    open(stub, "wb").close()
    os.truncate(stub, 5_000_000)
    if getattr(os.stat(stub), "st_blocks", 1) == 0:
        p = sh([sys.executable, "-I", f"{SCRIPTS}/scan.py", lib, "--dest", f"{w}/xdest",
                "--out", f"{w}/xplan", "--tz", TZ, "--min-age", "0"], ok=False)
        plan = json.load(open(f"{w}/xplan/plan.json"))
        ops = {_rel(o["src"], lib) for o in plan["operations"]}
        ign = {_rel(i["path"], lib) for i in plan["ignored"]}
        r["X03 placeholder video holds back the whole Live pair"] = (
            p.returncode == 0 and not ops and {"pair/IMG_9000.JPG", "pair/IMG_9000.MOV"} <= ign)
        r["X03 placeholder reason names the whole unit"] = (
            any("whole unit" in i["reason"] for i in plan["ignored"]))
    else:
        print("SKIP X03 placeholder pair (%s)" % _sparse_unsupported_reason())
        r["X03 placeholder video holds back the whole Live pair (FS allocates: skipped)"] = True
        r["X03 placeholder reason names the whole unit (FS allocates: skipped)"] = True
    # the shared cache: a second scan of the unchanged library re-reads nothing
    clib = f"{w}/xclib"
    jpg(f"{clib}/A.jpg")
    exif(f"{clib}/A.jpg", "-DateTimeOriginal=2020:01:02 10:00:00")
    t_old = time.time() - 3600  # settled: young files are read but never stored
    os.utime(f"{clib}/A.jpg", (t_old, t_old))
    cc = f"{w}/xcache.sqlite3"
    outs = []
    for i in ("xc1", "xc2"):
        outs.append(sh([sys.executable, "-I", f"{SCRIPTS}/scan.py", clib, "--dest", f"{w}/xcdest",
                        "--out", f"{w}/{i}", "--tz", TZ, "--min-age", "0",
                        "--cache", cc]).stderr)
    p1 = json.load(open(f"{w}/xc1/plan.json"))
    p2 = json.load(open(f"{w}/xc2/plan.json"))
    r["X03 cached second scan plans identically"] = (
        p1["operations"] == p2["operations"] and p1["ignored"] == p2["ignored"])
    r["X03 second scan re-reads 0 files from the cache"] = (
        " 0 hits" in outs[0] and " 0 misses" in outs[1])
    # P6: two scans in parallel share one cache file - both succeed, same plan
    cc2 = f"{w}/xcache2.sqlite3"
    procs = [subprocess.Popen([sys.executable, "-I", f"{SCRIPTS}/scan.py", clib,
                               "--dest", f"{w}/xcdest", "--out", f"{w}/xp{i}",
                               "--tz", TZ, "--min-age", "0", "--cache", cc2],
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
             for i in (1, 2)]
    for p in procs:
        p.wait()
    q1 = json.load(open(f"{w}/xp1/plan.json")) if procs[0].returncode == 0 else None
    q2 = json.load(open(f"{w}/xp2/plan.json")) if procs[1].returncode == 0 else None
    r["X03 two scans in parallel share one cache file"] = (
        [p.returncode for p in procs] == [0, 0] and q1 is not None
        and q1["operations"] == q2["operations"] and q1["ignored"] == q2["ignored"])
    # whole-unit gate with the cache disabled: same verdict, and summary.txt
    # counts placeholders only (not the settled members held back with them)
    if getattr(os.stat(stub), "st_blocks", 1) == 0:
        pnc = sh([sys.executable, "-I", f"{SCRIPTS}/scan.py", lib, "--dest", f"{w}/xdestnc",
                  "--out", f"{w}/xplannc", "--tz", TZ, "--min-age", "0", "--cache", ""],
                 ok=False)
        nplan = json.load(open(f"{w}/xplannc/plan.json"))
        nops = {_rel(o["src"], lib) for o in nplan["operations"]}
        summary = open(f"{w}/xplannc/summary.txt").read()
        r["X03 whole-unit wait with the cache disabled"] = (
            pnc.returncode == 0 and not nops
            and any("whole unit" in i["reason"] for i in nplan["ignored"]))
        r["X03 summary counts placeholders, not held-back members"] = (
            "skipped: 1 cloud placeholder(s)" in summary)
    else:
        r["X03 whole-unit wait with the cache disabled (FS allocates: skipped)"] = True
        r["X03 summary counts placeholders, not held-back members (FS allocates: skipped)"] = True
    return r


def dryrun_default_tests(w):
    """G3: apply.py is dry-run unless --apply (same guard as the other siblings)."""
    r = {}
    lib, dest = f"{w}/g3lib", f"{w}/g3dest"
    jpg(f"{lib}/A.jpg"); exif(f"{lib}/A.jpg", "-DateTimeOriginal=2020:01:02 10:00:00")
    jpg(f"{lib}/B.jpg"); exif(f"{lib}/B.jpg", "-DateTimeOriginal=2020:01:02 10:00:05")
    run_scan(lib, dest, f"{w}/g3plan")
    want = {"A.jpg": "2020/2020-01-02_100000.jpg", "B.jpg": "2020/2020-01-02_100005.jpg"}
    # bare apply prints the plan but writes nothing: no files, no journal, no mapping
    p = sh([sys.executable, "-I", f"{SCRIPTS}/apply.py", f"{w}/g3plan/plan.json", "--mode", "copy"])
    out = p.stdout.replace(os.sep, "/")  # apply prints native paths; want uses '/'
    libf, destf = lib.replace(os.sep, "/"), dest.replace(os.sep, "/")
    r["G3 bare apply changes nothing (dry-run default)"] = (
        (not os.path.exists(dest) or tree(dest) == [])
        and not os.path.exists(f"{w}/g3plan/journal.jsonl")
        and not os.path.exists(f"{w}/g3plan/mapping.csv")
        and "dry run; add --apply" in out
        and all(f"[dry-run] copy {libf}/{s} -> {destf}/{d}" in out for s, d in want.items()))
    # explicit --dry-run is the same default
    p = sh([sys.executable, "-I", f"{SCRIPTS}/apply.py", f"{w}/g3plan/plan.json", "--dry-run"])
    r["G3 explicit --dry-run writes nothing"] = (
        (not os.path.exists(dest) or tree(dest) == [])
        and not os.path.exists(f"{w}/g3plan/journal.jsonl")
        and "dry run; add --apply" in p.stdout)
    # --apply and --dry-run together are refused, nothing written
    p = sh([sys.executable, "-I", f"{SCRIPTS}/apply.py", f"{w}/g3plan/plan.json",
            "--apply", "--dry-run"], ok=False)
    r["G3 --apply with --dry-run is refused"] = (
        p.returncode != 0 and "mutually exclusive" in (p.stderr + p.stdout)
        and (not os.path.exists(dest) or tree(dest) == []))
    # --apply executes: files land, journal + mapping are written
    p = sh([sys.executable, "-I", f"{SCRIPTS}/apply.py", f"{w}/g3plan/plan.json",
            "--mode", "copy", "--apply"])
    r["G3 --apply executes the plan"] = (
        (os.path.exists(dest) and sorted(k.replace(os.sep, "/") for k in tree(dest)) == sorted(want.values()))
        and os.path.exists(f"{w}/g3plan/journal.jsonl")
        and os.path.exists(f"{w}/g3plan/mapping.csv")
        and "applied:" in p.stdout and "2 file(s)" in p.stdout)
    return r


def sec_core_02_tests(w):
    """SEC-CORE-02 (#391): apply never follows/overwrites a pre-planted temp.

    The copy path's temp name `<dst>.media-organize-tmp` is predictable; it
    must be created exclusively (O_EXCL) and written only via that file
    descriptor, never with copy2/open("wb") on the existing path. Regression:
    a symlink planted at the temp name pointing to a victim outside dest and
    a pre-existing user file there are both refused without touching them,
    and dst is never created. Fails on the pre-fix apply.py (victim bytes
    overwritten, dst becomes the planted symlink).
    """
    import importlib.util
    r = {}
    lib = f"{w}/s2lib"
    jpg(f"{lib}/P.jpg")
    exif(f"{lib}/P.jpg", "-DateTimeOriginal=2020:01:02 10:00:03")

    def fresh(tag):
        out, dest = f"{w}/s2plan_{tag}", f"{w}/s2dest_{tag}"
        plan, _ = run_scan(lib, dest, out)
        op = plan["operations"][0]
        return out, dest, os.path.abspath(op["src"]), os.path.abspath(op["dst"])

    def apply_copy(out):
        return sh([sys.executable, "-I", f"{SCRIPTS}/apply.py", f"{out}/plan.json",
                   "--mode", "copy", "--apply"], ok=False)

    # A) pre-planted symlink at the temp name -> victim outside dest
    out, dest, src, dst = fresh("link")
    tmp = dst + ".media-organize-tmp"
    victim = f"{w}/s2victim.txt"
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    with open(victim, "wb") as fh:
        fh.write(b"SECRET-VICTIM")
    have_link = True
    try:
        os.symlink(victim, tmp)
    except OSError:
        have_link = False  # no symlink privilege (Windows without dev mode)
    if have_link:
        p = apply_copy(out)
        r["SEC-CORE-02 legacy temp symlink is ignored (apply succeeds, unique temp)"] = (
            p.returncode == 0 and "applied: 1 group(s), 1 file(s)" in p.stdout)
        r["SEC-CORE-02 planted temp symlink leaves victim outside dest untouched"] = (
            open(victim, "rb").read() == b"SECRET-VICTIM")
        r["SEC-CORE-02 planted temp symlink never becomes dst"] = (
            os.path.isfile(dst) and not os.path.islink(dst)
            and open(dst, "rb").read() == open(src, "rb").read())
        r["SEC-CORE-02 planted temp symlink itself is left untouched"] = (
            os.path.islink(tmp) and os.path.samefile(tmp, victim))
    else:
        print("SKIP SEC-CORE-02 planted symlink (%s)" % "cannot create symlinks here")
        for name in ("legacy temp symlink is ignored (apply succeeds, unique temp)",
                     "leaves victim outside dest untouched",
                     "never becomes dst", "itself is left untouched"):
            r["SEC-CORE-02 planted temp symlink %s (symlink unavailable: skipped)" % name] = True

    # B) pre-existing ordinary user file at the temp name is never overwritten
    out_b, _dest_b, _src_b, dst_b = fresh("file")
    tmp_b = dst_b + ".media-organize-tmp"
    os.makedirs(os.path.dirname(dst_b), exist_ok=True)
    with open(tmp_b, "wb") as fh:
        fh.write(b"USER-FILE-AT-TMP")
    p = apply_copy(out_b)
    r["SEC-CORE-02 pre-existing legacy temp file is ignored (apply succeeds)"] = (
        p.returncode == 0 and "applied: 1 group(s), 1 file(s)" in p.stdout)
    r["SEC-CORE-02 pre-existing legacy temp file is untouched"] = (
        os.path.lexists(tmp_b) and open(tmp_b, "rb").read() == b"USER-FILE-AT-TMP"
        and os.path.isfile(dst_b) and not os.path.islink(dst_b))

    # C) direct do_op guard (defense in depth if preflight is bypassed)
    spec = importlib.util.spec_from_file_location("s2_apply", f"{SCRIPTS}/apply.py")
    assert spec is not None and spec.loader is not None
    amod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(amod)
    d2 = f"{w}/s2direct/2020/2020-01-02_100003.jpg"
    os.makedirs(os.path.dirname(d2), exist_ok=True)
    victim2 = f"{w}/s2victim2.txt"
    with open(victim2, "wb") as fh:
        fh.write(b"SECRET-VICTIM-2")
    tmp2 = d2 + ".media-organize-tmp"
    if have_link:
        os.symlink(victim2, tmp2)
        try:
            amod.do_op({"src": src, "dst": d2}, "copy")
            message = ""
        except RuntimeError as e:
            message = str(e)
        r["SEC-CORE-02 do_op ignores a planted legacy symlink and copies via unique temp"] = (
            message == "" and open(victim2, "rb").read() == b"SECRET-VICTIM-2"
            and os.path.isfile(d2) and not os.path.islink(d2)
            and os.path.islink(tmp2))
    else:
        r["SEC-CORE-02 do_op ignores a planted legacy symlink (symlink unavailable: skipped)"] = True

    # D) positive control: normal copy still works, no temp left, mtime preserved
    out_d, _dest_d, src_d, dst_d = fresh("ok")
    p = sh([sys.executable, "-I", f"{SCRIPTS}/apply.py", f"{out_d}/plan.json",
            "--mode", "copy", "--apply"])
    r["SEC-CORE-02 normal copy works and leaves no temp behind"] = (
        os.path.isfile(dst_d) and not os.path.islink(dst_d)
        and open(dst_d, "rb").read() == open(src_d, "rb").read()
        and os.path.exists(src_d)
        and not os.path.lexists(dst_d + ".media-organize-tmp")
        and "applied: 1 group(s), 1 file(s)" in p.stdout)
    r["SEC-CORE-02 normal copy preserves the source mtime"] = (
        abs(os.stat(src_d).st_mtime - os.stat(dst_d).st_mtime) < 1)
    return r


def abbrev_287_tests():
    """#287: an abbreviated flag exits 2, never silently ignored.

    apply.py/undo.py use exact matching (no argparse abbreviations); an
    unknown --option is refused before any file is touched, so the DoD
    probes (--appl, --ye-style, --dry-r) need no fixture.
    """
    r = {}
    for script, argv in (("apply.py", ["PLAN.json", "--appl"]),
                         ("undo.py", ["JOURNAL.jsonl", "--dry-r"])):
        p = sh([sys.executable, "-I", f"{SCRIPTS}/{script}"] + argv, ok=False)
        r[f"#287 {script} {' '.join(argv[1:])} is refused with exit 2"] = (
            p.returncode == 2 and "unknown option" in (p.stderr + p.stdout))
    # full flags still parse: unknown-option refusal only fires on --flags
    # the script does not know
    p = sh([sys.executable, "-I", f"{SCRIPTS}/apply.py",
            "PLAN.json", "--mode", "link"], ok=False)
    r["#287 full flags still reach their own validation"] = (
        p.returncode != 0 and "--mode must be copy or move" in (p.stderr + p.stdout))
    return r


def oprogress_tests(w):
    """O-PROG (#125): incremental stderr progress in scan/apply/recover_dates/undo.

    Small runs stay silent; MEDIA_ORGANIZE_PROGRESS=1 forces the lines (large
    runs with 200+ items always report). Progress never touches stdout or the
    written files (contract), and lines carry counts only (privacy). Fails on
    the pre-#125 scripts: forced runs then emit no `[scan ...` lines.
    """
    r = {}
    prev = os.environ.get("MEDIA_ORGANIZE_PROGRESS")
    os.environ.pop("MEDIA_ORGANIZE_PROGRESS", None)
    try:
        lib = f"{w}/oplib"
        for name, dto in (("P1.jpg", "2020:01:01 10:00:00"), ("P2.jpg", "2020:01:02 10:00:00"),
                          ("P3.jpg", "2020:01:03 10:00:00")):
            jpg(f"{lib}/{name}")
            exif(f"{lib}/{name}", f"-DateTimeOriginal={dto}")
        dest, out = f"{w}/opdest", f"{w}/oplan"
        ps = sh([sys.executable, "-I", f"{SCRIPTS}/scan.py", lib, "--dest", dest, "--out", out,
                 "--tz", TZ, "--min-age", "0", "--cache", ""])
        plan_s = json.load(open(f"{out}/plan.json"))
        summary_s = open(f"{out}/summary.txt").read()
        os.environ["MEDIA_ORGANIZE_PROGRESS"] = "1"
        pf = sh([sys.executable, "-I", f"{SCRIPTS}/scan.py", lib, "--dest", dest, "--out", out,
                 "--tz", TZ, "--min-age", "0", "--cache", ""])
        plan_f = json.load(open(f"{out}/plan.json"))
        summary_f = open(f"{out}/summary.txt").read()
        os.environ.pop("MEDIA_ORGANIZE_PROGRESS", None)
        plan_s.pop("created", None)
        plan_f.pop("created", None)
        r["O-PROG scan stdout is byte-identical with progress on"] = pf.stdout == ps.stdout
        r["O-PROG scan plan.json is identical with progress on"] = plan_s == plan_f
        r["O-PROG scan summary.txt is identical with progress on"] = summary_s == summary_f
        phases = ["1/6 walk", "2/6 exiftool", "3/6 units", "4/6 dates", "5/6 names", "6/6 write"]
        r["O-PROG scan reports every phase on stderr"] = all(p in pf.stderr for p in phases)
        r["O-PROG scan emits 0% and 100%"] = ("[scan 2/6 exiftool 0/3]" in pf.stderr
                                              and "[scan 2/6 exiftool 3/3]" in pf.stderr
                                              and "[scan 4/6 dates 0/3]" in pf.stderr
                                              and "[scan 4/6 dates 3/3]" in pf.stderr)
        r["O-PROG small silent scan emits no progress lines"] = not any(
            ln.startswith("[scan ") for ln in ps.stderr.splitlines())
        prog_lines = [ln for ln in pf.stderr.splitlines() if ln.startswith("[")]
        r["O-PROG progress lines carry no file names"] = (
            bool(prog_lines) and not any(".jpg" in ln or "oplib" in ln for ln in prog_lines))
        # apply: dry-run forced vs silent (same loop, same GB math, as --apply)
        pa_s = sh([sys.executable, "-I", f"{SCRIPTS}/apply.py", f"{out}/plan.json", "--mode", "copy"])
        os.environ["MEDIA_ORGANIZE_PROGRESS"] = "1"
        pa_f = sh([sys.executable, "-I", f"{SCRIPTS}/apply.py", f"{out}/plan.json", "--mode", "copy"])
        os.environ.pop("MEDIA_ORGANIZE_PROGRESS", None)
        r["O-PROG apply stdout is byte-identical with progress on"] = pa_f.stdout == pa_s.stdout
        r["O-PROG apply reports preflight + copy with GB on stderr"] = (
            "[apply 1/2 preflight 0/3]" in pa_f.stderr and "[apply 1/2 preflight 3/3]" in pa_f.stderr
            and "[apply 2/2 copy 0/3]" in pa_f.stderr and "[apply 2/2 copy 3/3]" in pa_f.stderr
            and "GB" in pa_f.stderr)
        r["O-PROG small silent apply emits no progress lines"] = not any(
            ln.startswith("[apply ") for ln in pa_s.stderr.splitlines())
        # undo: real apply first, then --dry-run forced vs silent (journal untouched)
        sh([sys.executable, "-I", f"{SCRIPTS}/apply.py", f"{out}/plan.json",
            "--mode", "copy", "--apply"])
        pu_s = sh([sys.executable, "-I", f"{SCRIPTS}/undo.py", f"{out}/journal.jsonl", "--dry-run"])
        os.environ["MEDIA_ORGANIZE_PROGRESS"] = "1"
        pu_f = sh([sys.executable, "-I", f"{SCRIPTS}/undo.py", f"{out}/journal.jsonl", "--dry-run"])
        os.environ.pop("MEDIA_ORGANIZE_PROGRESS", None)
        r["O-PROG undo stdout is byte-identical with progress on"] = pu_f.stdout == pu_s.stdout
        r["O-PROG undo reports 1/1 with 0% and 100%"] = (
            "[undo 1/1 0/3]" in pu_f.stderr and "[undo 1/1 3/3]" in pu_f.stderr)
        r["O-PROG small silent undo emits no progress lines"] = not any(
            ln.startswith("[undo ") for ln in pu_s.stderr.splitlines())
        # recover_dates: one dated + one undated file -> review row; --no-ocr
        rlib = f"{w}/oprlib"
        jpg(f"{rlib}/dated.jpg")
        exif(f"{rlib}/dated.jpg", "-DateTimeOriginal=2021:05:05 05:05:05")
        jpg(f"{rlib}/mystery.jpg")
        rout = f"{w}/roplan"
        sh([sys.executable, "-I", f"{SCRIPTS}/scan.py", rlib, "--dest", f"{w}/ropdest",
            "--out", rout, "--tz", TZ, "--min-age", "0", "--cache", ""])
        pr_s = sh([sys.executable, "-I", f"{SCRIPTS}/recover_dates.py", rout,
                   "--tz", TZ, "--no-ocr"])
        rec_s = open(f"{rout}/recovery.csv").read()
        os.environ["MEDIA_ORGANIZE_PROGRESS"] = "1"
        pr_f = sh([sys.executable, "-I", f"{SCRIPTS}/recover_dates.py", rout,
                   "--tz", TZ, "--no-ocr"])
        os.environ.pop("MEDIA_ORGANIZE_PROGRESS", None)
        rec_f = open(f"{rout}/recovery.csv").read()
        r["O-PROG recover stdout is byte-identical with progress on"] = pr_f.stdout == pr_s.stdout
        r["O-PROG recover recovery.csv is identical with progress on"] = rec_s == rec_f
        r["O-PROG recover reports match 0% and 100%"] = (
            "[recover 2/4 match 0/1]" in pr_f.stderr and "[recover 2/4 match 1/1]" in pr_f.stderr)
        r["O-PROG small silent recover emits no progress lines"] = not any(
            ln.startswith("[recover ") for ln in pr_s.stderr.splitlines())
    finally:
        if prev is None:
            os.environ.pop("MEDIA_ORGANIZE_PROGRESS", None)
        else:
            os.environ["MEDIA_ORGANIZE_PROGRESS"] = prev
    return r


def opar_tests(w):
    """O-PAR (#162): --jobs threads in apply/recover_dates/undo + heartbeats.

    journal.jsonl/mapping.csv/dest (apply), restored tree + journal (undo)
    and recovery.csv (recover) are identical for N=1 vs N=4 - wall-clock
    `time` stamps masked, they differ between any two runs. Progress stays
    coherent with --jobs 4; --jobs 0 is refused; the heartbeat ticks while a
    slow step runs and stays silent otherwise. Fails on the pre-#162 scripts:
    --jobs is silently ignored there (exit 0, usage lacks --jobs, no tick).
    """
    import importlib.util
    import re
    r = {}

    def mask_time(s):
        s = re.sub(r'"time": "\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}"', '"time": "T"', s)
        return re.sub(r",\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}$", ",T", s, flags=re.M)

    def mask_w(s):
        s = os.path.normcase(s)
        for v in sorted({w, os.path.realpath(w)}, key=len, reverse=True):
            s = s.replace(os.path.normcase(v), "<W>")
        return s

    def dest_state(dest):
        out = {}
        for rel in tree(dest):
            with open(os.path.join(dest, rel), "rb") as f:
                out[rel] = f.read()
        return out

    lib1 = f"{w}/oparlib"
    for n, dto in enumerate(("2020:01:02 10:00:00", "2020:01:02 10:00:05",
                             "2020:01:03 11:00:00", "2021:05:05 05:05:05",
                             "2021:06:06 06:06:06", "2022:02:02 02:02:02")):
        jpg(f"{lib1}/P{n}.jpg")
        exif(f"{lib1}/P{n}.jpg", f"-DateTimeOriginal={dto}")
    jpg(f"{lib1}/mystery1.jpg")
    jpg(f"{lib1}/mystery2.jpg")
    pristine = dest_state(lib1)
    # search library: a byte-identical copy of mystery1 under a dated name
    # (exercises the sugg exiftool + resolve_date path in the row workers)
    os.makedirs(f"{w}/oparsearch", exist_ok=True)
    shutil.copy(f"{lib1}/mystery1.jpg", f"{w}/oparsearch/20200102_100000.jpg")
    # minimal dedup plan (schema 2): a real dated sibling for mystery2
    # (exercises the plan_files branch: sib chunks + sib resolve loop; a
    # ghost path would be stale, never dto evidence - P5)
    jpg(f"{w}/oparsearch/ghost.jpg", "blue")
    exif(f"{w}/oparsearch/ghost.jpg", "-DateTimeOriginal=2020:01:02 10:00:00")
    dplan = {"schema": 2, "tool": "media-dedup", "roots": [f"{w}/oparsearch"],
             "files": {}, "manifest": {},
             "groups": [{"tier": "exact", "members": [
                 {"path": f"{lib1}/mystery2.jpg", "dto": ""},
                 {"path": f"{w}/oparsearch/ghost.jpg", "dto": "2020-01-02 10:00:00"}]}]}
    json.dump(dplan, open(f"{w}/opardedup.json", "w"))
    out, dest = f"{w}/oparout", f"{w}/opardest"
    sh([sys.executable, "-I", f"{SCRIPTS}/scan.py", lib1, "--dest", dest,
        "--out", out, "--tz", TZ, "--min-age", "0", "--cache", ""])
    # apply N=1 vs N=4: same plan + same dest, state reset between runs, so
    # journal/mapping/dest/stdout are byte-identical but the wall-clock
    # `time` stamps (masked: they differ between any two runs).
    ra = {}
    snaps = {}
    for n in (1, 4):
        ra[n] = sh([sys.executable, "-I", f"{SCRIPTS}/apply.py",
                    f"{out}/plan.json", "--mode", "copy", "--apply",
                    "--jobs", str(n)])
        snaps[n] = (mask_time(open(f"{out}/journal.jsonl").read()),
                    mask_time(open(f"{out}/mapping.csv").read()),
                    dest_state(dest), mask_w(ra[n].stdout))
        if n == 1:
            shutil.rmtree(dest, ignore_errors=True)
            os.remove(f"{out}/journal.jsonl")
            os.remove(f"{out}/mapping.csv")
    r["O-PAR apply --jobs 1 and 4 run"] = all(p.returncode == 0 for p in ra.values())
    if all(p.returncode == 0 for p in ra.values()):
        r["O-PAR apply journal identical (N=1 vs N=4, time masked)"] = snaps[1][0] == snaps[4][0]
        r["O-PAR apply mapping.csv identical (N=1 vs N=4, time masked)"] = snaps[1][1] == snaps[4][1]
        r["O-PAR apply dest trees identical (N=1 vs N=4)"] = snaps[1][2] == snaps[4][2] and snaps[1][2]
        r["O-PAR apply stdout identical (N=1 vs N=4)"] = snaps[1][3] == snaps[4][3]
        # idempotent re-run with threads: nothing left to do
        p = sh([sys.executable, "-I", f"{SCRIPTS}/apply.py", f"{out}/plan.json",
                "--apply", "--jobs", "4"])
        r["O-PAR apply stays idempotent with --jobs 4"] = "applied: 0 group" in p.stdout
    # progress stays coherent with --jobs 4 (forced on; dry-runs: no writes).
    # Runs BEFORE the real undos below: afterwards todo is empty (0/0 silent).
    prev = os.environ.get("MEDIA_ORGANIZE_PROGRESS")
    os.environ["MEDIA_ORGANIZE_PROGRESS"] = "1"
    try:
        pa = sh([sys.executable, "-I", f"{SCRIPTS}/apply.py", f"{out}/plan.json",
                 "--mode", "copy", "--jobs", "4"])
        pu = sh([sys.executable, "-I", f"{SCRIPTS}/undo.py", f"{out}/journal.jsonl",
                 "--dry-run", "--jobs", "4"])
        pr = sh([sys.executable, "-I", f"{SCRIPTS}/recover_dates.py", out,
                 "--tz", TZ, "--no-ocr", "--jobs", "4"])
    finally:
        if prev is None:
            os.environ.pop("MEDIA_ORGANIZE_PROGRESS", None)
        else:
            os.environ["MEDIA_ORGANIZE_PROGRESS"] = prev
    r["O-PAR progress coherent with --jobs 4 (apply)"] = (
        "[apply 1/2 preflight 0/8]" in pa.stderr and "[apply 1/2 preflight 8/8]" in pa.stderr
        and "[apply 2/2 copy 0/8]" in pa.stderr and "[apply 2/2 copy 8/8]" in pa.stderr)
    r["O-PAR progress coherent with --jobs 4 (undo)"] = (
        "[undo 1/1 0/8]" in pu.stderr and "[undo 1/1 8/8]" in pu.stderr)
    r["O-PAR progress coherent with --jobs 4 (recover)"] = (
        "[recover 2/4 match 0/2]" in pr.stderr and "[recover 2/4 match 2/2]" in pr.stderr)
    # undo N=1 vs N=4: the journal is fresh (applies only) for each run - a
    # full undo consumes it, so re-apply on a fresh journal between runs.
    ru = {}
    usnaps = {}
    for n in (1, 4):
        ru[n] = sh([sys.executable, "-I", f"{SCRIPTS}/undo.py",
                    f"{out}/journal.jsonl", "--jobs", str(n)])
        usnaps[n] = (mask_time(open(f"{out}/journal.jsonl").read()),
                     mask_w(ru[n].stdout), dest_state(lib1), tree(dest))
        if n == 1:
            os.remove(f"{out}/journal.jsonl")
            sh([sys.executable, "-I", f"{SCRIPTS}/apply.py", f"{out}/plan.json",
                "--mode", "copy", "--apply", "--jobs", "1"])
    r["O-PAR undo --jobs 1 and 4 run"] = all(p.returncode == 0 for p in ru.values())
    if all(p.returncode == 0 for p in ru.values()):
        r["O-PAR undo restores identical trees (N=1 vs N=4)"] = \
            usnaps[1][2] == pristine and usnaps[4][2] == pristine
        r["O-PAR undo empties the dest"] = usnaps[1][3] == [] and usnaps[4][3] == []
        r["O-PAR undo journal identical (N=1 vs N=4, time masked)"] = usnaps[1][0] == usnaps[4][0]
        r["O-PAR undo stdout identical (N=1 vs N=4)"] = usnaps[1][1] == usnaps[4][1]
    # recover N=1 vs N=4 (search lib + dedup plan exercise every branch):
    # same out dir twice, so recovery.csv is byte-identical, no mask.
    rr = {}
    csnaps = {}
    for n in (1, 4):
        rr[n] = sh([sys.executable, "-I", f"{SCRIPTS}/recover_dates.py", out,
                    "--search", f"{w}/oparsearch", f"{w}/opardedup.json",
                    "--tz", TZ, "--no-ocr", "--jobs", str(n)])
        csnaps[n] = (open(f"{out}/recovery.csv").read(), mask_w(rr[n].stdout))
    r["O-PAR recover --jobs 1 and 4 run"] = all(p.returncode == 0 for p in rr.values())
    if all(p.returncode == 0 for p in rr.values()):
        r["O-PAR recover recovery.csv byte-identical (N=1 vs N=4)"] = \
            csnaps[1][0] == csnaps[4][0] and len(csnaps[4][0].splitlines()) == 3
        r["O-PAR recover stdout identical (N=1 vs N=4)"] = csnaps[1][1] == csnaps[4][1]
        r["O-PAR recover found the search-lib copy"] = "identical copy" in csnaps[4][0]
        r["O-PAR recover used the dedup sibling"] = "dedup group member" in csnaps[4][0]
    # --jobs 0 / missing value refused everywhere
    for script, argv in (("apply.py", [f"{out}/plan.json", "--apply"]),
                         ("undo.py", [f"{out}/journal.jsonl", "--dry-run"]),
                         ("recover_dates.py", [out, "--no-ocr"])):
        p = sh([sys.executable, "-I", f"{SCRIPTS}/{script}", *argv, "--jobs", "0"], ok=False)
        r[f"O-PAR {script} --jobs 0 is refused"] = p.returncode != 0
        p = sh([sys.executable, "-I", f"{SCRIPTS}/{script}", *argv, "--jobs"], ok=False)
        r[f"O-PAR {script} --jobs without a value is refused"] = p.returncode != 0
    # usage documents --jobs (fail-before: the old usage has no --jobs)
    for script in ("apply.py", "undo.py", "recover_dates.py"):
        r[f"O-PAR {script} usage documents --jobs"] = \
            "--jobs" in open(os.path.join(SCRIPTS, script)).read()
    # heartbeat: unit + end to end on the scan exiftool chunk
    spec = importlib.util.spec_from_file_location("opar_apply", f"{SCRIPTS}/apply.py")
    amod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(amod)
    import io
    import time as _time
    prev_p, prev_h = os.environ.get("MEDIA_ORGANIZE_PROGRESS"), \
        os.environ.get("MEDIA_ORGANIZE_HEARTBEAT_S")
    try:
        os.environ["MEDIA_ORGANIZE_PROGRESS"] = "1"
        buf = io.StringIO()
        from contextlib import redirect_stderr
        with redirect_stderr(buf):
            with amod._Heartbeat("test hb", 300, interval_s=0.05):
                _time.sleep(0.25)
        r["O-PAR heartbeat ticks while a slow step runs"] = "still working" in buf.getvalue()
        os.environ.pop("MEDIA_ORGANIZE_PROGRESS", None)
        buf = io.StringIO()
        with redirect_stderr(buf):
            with amod._Heartbeat("test hb", 3):
                _time.sleep(0.1)
        r["O-PAR heartbeat stays silent on small silent runs"] = buf.getvalue() == ""
        os.environ["MEDIA_ORGANIZE_PROGRESS"] = "1"
        os.environ["MEDIA_ORGANIZE_HEARTBEAT_S"] = "0.01"
        ph = sh([sys.executable, "-I", f"{SCRIPTS}/scan.py", lib1, "--dest",
                 f"{w}/oparhbdest", "--out", f"{w}/oparhb", "--tz", TZ,
                 "--min-age", "0", "--cache", ""])
    finally:
        if prev_p is None:
            os.environ.pop("MEDIA_ORGANIZE_PROGRESS", None)
        else:
            os.environ["MEDIA_ORGANIZE_PROGRESS"] = prev_p
        if prev_h is None:
            os.environ.pop("MEDIA_ORGANIZE_HEARTBEAT_S", None)
        else:
            os.environ["MEDIA_ORGANIZE_HEARTBEAT_S"] = prev_h
    r["O-PAR scan heartbeat ticks inside the exiftool chunk"] = (
        ph.returncode == 0 and "still working" in ph.stderr)
    return r


def owal_tests(w):
    """WAL (#225): journal-before-mutation in apply/undo with --jobs 1 and N.

    A synthetic kill (os._exit mid-run, no cleanup - like SIGKILL) after
    fsync'd intentions leaves copied/moved files without completions; undo.py
    must restore 100% of them (copies removed, moves moved back, temp files
    cleaned), and a re-run must refuse until it does. Complete journals keep
    no `pending` lines and are byte-identical for any N. Fail-before: the kill
    seam is ignored on the old scripts (the run completes, so the torn-state
    checks fail) and no `pending` lines exist.
    """
    import re
    r = {}
    KILL_ENV = "MEDIA_ORGANIZE_APPLY_KILL_AFTER"

    def norm_rec(r_, *roots):
        # Object-level (after json.loads): the journal file doubles
        # backslashes (JSON escaping), so text-level replacement can never
        # match an absolute Windows path. normcase handles the case/
        # short-name variance of Windows temp roots.
        r_ = dict(r_)
        r_.pop("time", None)
        variants = set()
        for x in roots:
            variants.add(os.path.normcase(str(x)))
            variants.add(os.path.normcase(os.path.realpath(str(x))))
        for k in ("src", "dst", "dest_root", "src_root"):
            if isinstance(r_.get(k), str):
                v = os.path.normcase(r_[k])
                for w_ in sorted(variants, key=len, reverse=True):
                    v = v.replace(w_, "<W>")
                r_[k] = v
        return json.dumps(r_, sort_keys=True)

    def norm_journal(path, *roots):
        return [norm_rec(json.loads(l), *roots)
                for l in open(path, encoding="utf-8") if l.strip()]

    def snap_state(d):
        out = {}
        for rel in tree(d):
            with open(os.path.join(d, rel), "rb") as f:
                out[rel] = f.read()
        return out

    def world(name, n=6):
        lib = f"{w}/{name}lib"
        for i in range(n):
            jpg(f"{lib}/P{i}.jpg")
            exif(f"{lib}/P{i}.jpg", f"-DateTimeOriginal=2020:01:0{(i % 5) + 1} 10:00:0{i % 10}")
        out, dest = f"{w}/{name}out", f"{w}/{name}dest"
        plan, _ = run_scan(lib, dest, out)
        return lib, out, plan, dest

    def actions(path):
        return [json.loads(l).get("action") for l in open(path, encoding="utf-8") if l.strip()]

    def uncovered(path):
        recs = [json.loads(l) for l in open(path, encoding="utf-8") if l.strip()]
        seen = set()
        out = []
        for rec in reversed(recs):
            if rec.get("action") in ("apply", "undo") and rec.get("dst"):
                seen.add(rec["dst"])
            elif rec.get("action") == "pending" and rec.get("dst") not in seen:
                out.append(rec)
        return out

    def kill(n):
        prev = os.environ.get(KILL_ENV)
        os.environ[KILL_ENV] = str(n)
        return prev

    def unkill(prev):
        if prev is None:
            os.environ.pop(KILL_ENV, None)
        else:
            os.environ[KILL_ENV] = prev

    # complete twins --jobs 1 vs 4 (copy mode): identical journals, no intentions left
    lib1, out1, _p1, dest1 = world("owal_a")
    lib2, out2, _p2, dest2 = world("owal_b")
    ra1 = sh([sys.executable, "-I", f"{SCRIPTS}/apply.py", f"{out1}/plan.json",
              "--mode", "copy", "--apply", "--jobs", "1"])
    ra4 = sh([sys.executable, "-I", f"{SCRIPTS}/apply.py", f"{out2}/plan.json",
              "--mode", "copy", "--apply", "--jobs", "4"])
    r["OWAL apply --jobs 1 and 4 run"] = ra1.returncode == 0 and ra4.returncode == 0
    if ra1.returncode == 0 and ra4.returncode == 0:
        j1 = norm_journal(f"{out1}/journal.jsonl", lib1, out1, dest1)
        j4 = norm_journal(f"{out2}/journal.jsonl", lib2, out2, dest2)
        r["OWAL apply journal identical (N=1 vs N=4, time masked)"] = j1 == j4 and bool(j1)
        r["OWAL complete journal keeps no pending intentions"] = \
            "pending" not in actions(f"{out1}/journal.jsonl") \
            and "pending" not in actions(f"{out2}/journal.jsonl")
        r["OWAL apply dest trees identical (N=1 vs N=4)"] = \
            snap_state(dest1) == snap_state(dest2) and snap_state(dest1)
        ru1 = sh([sys.executable, "-I", f"{SCRIPTS}/undo.py", f"{out1}/journal.jsonl", "--jobs", "1"])
        ru4 = sh([sys.executable, "-I", f"{SCRIPTS}/undo.py", f"{out2}/journal.jsonl", "--jobs", "4"])
        r["OWAL undo --jobs 1 and 4 run"] = ru1.returncode == 0 and ru4.returncode == 0
        if ru1.returncode == 0 and ru4.returncode == 0:
            r["OWAL undo restores identical trees (N=1 vs N=4)"] = \
                snap_state(lib1) == snap_state(lib2) and tree(dest1) == [] and tree(dest2) == []
            r["OWAL undo journal identical (N=1 vs N=4, time masked)"] = \
                norm_journal(f"{out1}/journal.jsonl", lib1, out1, dest1) == \
                norm_journal(f"{out2}/journal.jsonl", lib2, out2, dest2)

    # kill mid-run (copy + move), then undo restores 100%
    for jobs, kn, wname, mode in ((1, 2, "owal_k1", "copy"), (4, 2, "owal_k4", "move")):
        lib, out, _p, dest = world(wname)
        before_lib, before_dest = snap_state(lib), snap_state(dest)
        jr = f"{out}/journal.jsonl"
        prev = kill(kn)
        try:
            rk = sh([sys.executable, "-I", f"{SCRIPTS}/apply.py", f"{out}/plan.json",
                     "--mode", mode, "--apply", "--jobs", str(jobs)], ok=False)
        finally:
            unkill(prev)
        r[f"OWAL kill mid-run (jobs={jobs}, {mode}) exits 1 via the os._exit seam"] = rk.returncode == 1
        acts = actions(jr) if os.path.exists(jr) else []
        r[f"OWAL killed run journals intentions but no completions (jobs={jobs}, {mode})"] = \
            acts and "pending" in acts and "apply" not in acts
        torn_lib, torn_dest = snap_state(lib), snap_state(dest)
        r[f"OWAL killed run mutates without recording (jobs={jobs}, {mode})"] = \
            (torn_lib, torn_dest) != (before_lib, before_dest)
        rr = sh([sys.executable, "-I", f"{SCRIPTS}/apply.py", f"{out}/plan.json",
                 "--mode", mode, "--apply", "--jobs", "1"], ok=False)
        r[f"OWAL re-run refuses until undo restores (jobs={jobs}, {mode})"] = \
            rr.returncode != 0 and "undo.py" in rr.stdout
        r[f"OWAL refused re-run changes nothing (jobs={jobs}, {mode})"] = \
            (snap_state(lib), snap_state(dest)) == (torn_lib, torn_dest)
        ru = sh([sys.executable, "-I", f"{SCRIPTS}/undo.py", jr, "--jobs", str(jobs)], ok=False)
        r[f"OWAL undo restores 100% after the kill (jobs={jobs}, {mode})"] = \
            ru.returncode == 0 and snap_state(lib) == before_lib \
            and snap_state(dest) == before_dest
        if ru.returncode == 0:
            rf = sh([sys.executable, "-I", f"{SCRIPTS}/apply.py", f"{out}/plan.json",
                     "--mode", mode, "--apply", "--jobs", "1"], ok=False)
            r[f"OWAL apply completes after undo (jobs={jobs}, {mode})"] = rf.returncode == 0
            if rf.returncode == 0:
                r[f"OWAL no unresolved intentions remain (jobs={jobs}, {mode})"] = not uncovered(jr)
                # the kill/undo prefix stays (history); the apply tail matches a clean twin
                _clib, clean, _cp, _cdest = world("owal_c%d" % jobs)
                sh([sys.executable, "-I", f"{SCRIPTS}/apply.py", f"{clean}/plan.json",
                    "--mode", mode, "--apply", "--jobs", "1"])
                tail = norm_journal(jr, lib, out, dest)
                want = norm_journal(f"{clean}/journal.jsonl", _clib, clean, _cdest)
                naj = len(want)
                got = [json.loads(l).get("action") for l in tail[-naj:]]
                r[f"OWAL kill+undo+apply converges to a clean tail (jobs={jobs}, {mode})"] = \
                    got == ["apply"] * naj and tail[-naj:] == want
    # #292: a group that fails and rolls back cleanly must not leave an
    # unresolved intention in a complete journal. Unit-level (no ffmpeg):
    # a `pending` with no filesystem trace (target gone, source back, no tmp)
    # is resolved and compacted; a `pending` with evidence (torn target) stays.
    base = tempfile.mkdtemp(prefix="owal-rollback-", dir=w)
    try:
        import importlib.util as _ilu
        _spec = _ilu.spec_from_file_location("org_apply_compact292", os.path.join(SCRIPTS, "apply.py"))
        _ap = _ilu.module_from_spec(_spec)
        _spec.loader.exec_module(_ap)
        _src = os.path.join(base, "src.jpg")
        with open(_src, "wb") as _fh:
            _fh.write(b"clean-rollback")
        _dst_clean = os.path.join(base, "dst_clean.jpg")
        _dst_torn = os.path.join(base, "dst_torn.jpg")
        with open(_dst_torn, "wb") as _fh:
            _fh.write(b"torn-target")
        _jr = os.path.join(base, "journal.jsonl")
        _t = "2026-01-01T00:00:00"
        with open(_jr, "w", encoding="utf-8") as _fh:
            _fh.write(json.dumps({"action": "pending", "dir": "apply", "mode": "copy",
                                  "group": "g1", "src": _src, "dst": _dst_clean,
                                  "dest_root": base, "time": _t}) + "\n")
            _fh.write(json.dumps({"action": "pending", "dir": "apply", "mode": "copy",
                                  "group": "g1", "src": _src, "dst": _dst_torn,
                                  "dest_root": base, "time": _t}) + "\n")
        _dropped = _ap.compact_covered_pendings(_jr)
        _recs = [json.loads(_l) for _l in open(_jr, encoding="utf-8") if _l.strip()]
        _dsts = [x.get("dst") for x in _recs if x.get("action") == "pending"]
        r["OWAL rollback: clean pending with no trace is compacted"] = \
            _dst_clean not in _dsts and _dst_torn in _dsts and _dropped >= 1
        r["OWAL rollback: torn pending with evidence is kept"] = \
            any(x.get("dst") == _dst_torn for x in _ap.uncovered_pendings(_recs))
        r["OWAL rollback: no unresolved after a clean rollback"] = \
            not [x for x in _ap.uncovered_pendings(_recs) if x.get("dst") == _dst_clean]
    finally:
        shutil.rmtree(base, ignore_errors=True)
    return r


def xres_tests(w):
    """X-RESUME (#147): interromper-e-retomar == run completo byte-idêntico.

    units.jsonl (header + append+fsync por unidade) + resume automático +
    Ctrl+C limpo. Fails on the pre-#147 scan: there the fault-injection hook
    is ignored (rc 0, no units.jsonl), so the checks below fail.
    """
    r = {}
    prev = os.environ.get("MEDIA_ORGANIZE_FAIL_AFTER_UNITS")
    try:
        lib = f"{w}/xrlib"
        for name, dto in (("R1.jpg", "2021:01:05 10:00:01"), ("R2.jpg", "2021:02:05 10:00:02"),
                          ("R3.jpg", "2021:03:05 10:00:03"), ("R4.jpg", "2021:04:05 10:00:04"),
                          ("R5.jpg", "2021:05:05 10:00:05")):
            jpg(f"{lib}/{name}")
            exif(f"{lib}/{name}", f"-DateTimeOriginal={dto}")
        jpg(f"{lib}/undated.jpg")
        args = [sys.executable, "-I", f"{SCRIPTS}/scan.py", lib, "--dest", f"{w}/xrdest",
                "--tz", TZ, "--min-age", "0", "--cache", ""]
        p_full = sh(args + ["--out", f"{w}/xrfull"])
        os.environ["MEDIA_ORGANIZE_FAIL_AFTER_UNITS"] = "2"
        try:
            p_kill = sh(args + ["--out", f"{w}/xrres"], ok=False)
        finally:
            os.environ.pop("MEDIA_ORGANIZE_FAIL_AFTER_UNITS", None)
        r["X-RESUME interrupted scan exits 130"] = p_kill.returncode == 130
        r["X-RESUME interrupted scan hints at resume on stderr"] = \
            "re-run the same command to resume" in p_kill.stderr
        r["X-RESUME interrupted scan writes no plan.json"] = \
            not os.path.exists(f"{w}/xrres/plan.json")
        jlines = [ln for ln in open(f"{w}/xrres/units.jsonl", encoding="utf-8")
                  .read().splitlines() if ln.strip()]
        r["X-RESUME journal keeps header + resolved units"] = (
            len(jlines) == 3 and json.loads(jlines[0]).get("type") == "x-resume-header")
        p_res = sh(args + ["--out", f"{w}/xrres"])
        r["X-RESUME resumed scan exits 0"] = p_res.returncode == 0
        r["X-RESUME resume reuses journaled units"] = \
            "2 journaled unit(s) loaded" in p_res.stderr and "2/6 units reused" in p_res.stderr
        for name in ("plan.csv", "review.csv", "summary.txt"):
            a = open(f"{w}/xrfull/{name}", "rb").read()
            b = open(f"{w}/xrres/{name}", "rb").read()
            r[f"X-RESUME {name} byte-identical after resume"] = a == b
        pf = json.load(open(f"{w}/xrfull/plan.json"))
        pr = json.load(open(f"{w}/xrres/plan.json"))
        pf.pop("created", None)
        pr.pop("created", None)
        r["X-RESUME plan.json identical after resume"] = pf == pr
        # stdout carries the out dir (os.sep-dependent: '/' vs '\'), so compare
        # the summary prefix and only assert the trailer line exists in both.
        full_sum = p_full.stdout.split("\nplan written to")[0]
        res_sum = p_res.stdout.split("\nplan written to")[0]
        r["X-RESUME stdout identical after resume"] = (
            full_sum == res_sum
            and "\nplan written to" in p_full.stdout and "\nplan written to" in p_res.stdout)
        compact = [json.loads(ln) for ln in
                   open(f"{w}/xrres/units.jsonl", encoding="utf-8").read().splitlines() if ln.strip()]
        r["X-RESUME journal compacted at the end (header + 6, no dupes)"] = (
            len(compact) == 7 and compact[0].get("type") == "x-resume-header"
            and len({e.get("main") for e in compact[1:]}) == 6)
    finally:
        if prev is None:
            os.environ.pop("MEDIA_ORGANIZE_FAIL_AFTER_UNITS", None)
        else:
            os.environ["MEDIA_ORGANIZE_FAIL_AFTER_UNITS"] = prev
    return r


def nsfw_tests(w):
    """O03: the `.nsfw` marker (media-sensitive) survives organising; `_sensivel/` handling."""
    r = {}
    lib, dest = f"{w}/nlib", f"{w}/ndest"
    ts = ("-DateTimeOriginal=%s",)

    def mk(path, when):
        jpg(path); exif(path, f"-DateTimeOriginal={when}")

    mk(f"{lib}/a/P1.nsfw.jpg", "2022:02:02 02:02:02")
    # Live Photo (same Live ID): only the video is marked
    apple_still(f"{lib}/a/IMG_0200.JPG", "00000000-0000-0000-0000-000000000200", "2021:03:04 12:00:00")
    live_video(f"{lib}/a/IMG_0200.nsfw.MOV", "00000000-0000-0000-0000-000000000200")
    xmp_sidecar(f"{lib}/a/IMG_0200.xmp", "2021-03-04T12:00:00")  # unmarked sidecar joins the unit
    jpg(f"{lib}/t/T1.nsfw.jpg")                                    # Takeout json named after the marked file
    json.dump({"photoTakenTime": {"timestamp": "1600000000"}}, open(f"{lib}/t/T1.nsfw.jpg.json", "w"))
    jpg(f"{lib}/t/T2.nsfw.jpg")                                    # json NOT marked, media marked
    json.dump({"photoTakenTime": {"timestamp": "1500000000"}}, open(f"{lib}/t/T2.jpg.json", "w"))
    mk(f"{lib}/c/X.jpg", "2023:03:03 03:03:03")                    # same second, one marked
    mk(f"{lib}/c/Y.nsfw.jpg", "2023:03:03 03:03:03")
    mk(f"{lib}/c2/Z.jpg", "2024:04:04 04:04:04")                   # existing marked name in dest
    mk(f"{dest}/2024/2024-04-04_040404.nsfw.jpg", "2024:04:04 04:04:04")
    vid(f"{lib}/f/20090105_120000_ABCDEF12.nsfw.mp4")
    exif(f"{lib}/f/20090105_120000_ABCDEF12.nsfw.mp4", "-QuickTime:CreateDate=2009:01:05 12:00:00")
    mk(f"{lib}/s/ok.jpg", "2021:01:01 01:01:01")
    mk(f"{lib}/s/_sensivel/S1.jpg", "2021:01:01 01:01:01")
    mk(f"{lib}/s/_sensivel/_quarentena/Q.jpg", "2021:01:02 01:01:01")
    jpg(f"{lib}/s/_sensivel/nodate.png")
    before = tree(lib)

    plan, out = run_scan(lib, dest, f"{w}/nplan")
    m = {_rel(o["src"], lib): _rel(o["dst"], dest) for o in plan["operations"]}
    r["O03 marker kept on a single file"] = m.get("a/P1.nsfw.jpg") == "2022/2022-02-02_020202.nsfw.jpg"
    r["O03 unit propagation (Live partner + unmarked sidecar)"] = (
        m.get("a/IMG_0200.JPG") == "2021/2021-03-04_120000.nsfw.jpg"
        and m.get("a/IMG_0200.nsfw.MOV") == "2021/2021-03-04_120000.nsfw.mov"
        and m.get("a/IMG_0200.xmp") == "2021/2021-03-04_120000.nsfw.xmp")
    r["O03 Takeout json follows the marked name"] = (
        m.get("t/T1.nsfw.jpg") == "2020/2020-09-13_092640.nsfw.jpg"
        and m.get("t/T1.nsfw.jpg.json") == "2020/2020-09-13_092640.nsfw.jpg.json")
    t2 = m.get("t/T2.nsfw.jpg", "")
    r["O03 unmarked Takeout json gets the unit marker"] = (
        t2.endswith(".nsfw.jpg") and m.get("t/T2.jpg.json") == t2 + ".json")
    r["O03 sequence ignores the marker (X before Y by unmarked name)"] = (
        m.get("c/X.jpg") == "2023/2023-03-03_030303_0001.jpg"
        and m.get("c/Y.nsfw.jpg") == "2023/2023-03-03_030303_0002.nsfw.jpg")
    r["O03 existing marked name in dest counts as taken"] = (
        m.get("c2/Z.jpg") == "2024/2024-04-04_040404_0002.jpg")
    r["O03 filename date parsed with marker"] = (
        m.get("f/20090105_120000_ABCDEF12.nsfw.mp4") == "2009/2009-01-05_100000.nsfw.mp4")
    r["O03 _sensivel skipped by default and reported"] = (
        m.get("s/ok.jpg") == "2021/2021-01-01_010101.jpg"
        and not any(k.startswith("s/_sensivel") for k in m) and "_sensivel" in out)

    plan2, _ = run_scan(lib, dest, f"{w}/nplan2", ["--include-sensitive"])
    m2 = {_rel(o["src"], lib): _rel(o["dst"], dest) for o in plan2["operations"]}
    r["O03 --include-sensitive segregates into DEST/_sensivel/YYYY"] = (
        m2.get("s/_sensivel/S1.jpg") == "_sensivel/2021/2021-01-01_010101.jpg"
        and m2.get("s/ok.jpg") == "2021/2021-01-01_010101.jpg"
        and m2.get("s/_sensivel/nodate.png") == "_sensivel/_revisar/nodate.png")
    r["O03 _quarentena never touched"] = not any("_quarentena" in k for k in m2)

    sh([sys.executable, "-I", f"{SCRIPTS}/apply.py", f"{w}/nplan2/plan.json", "--mode", "move", "--apply"])
    r["O03 apply move writes marked names"] = os.path.exists(f"{dest}/2022/2022-02-02_020202.nsfw.jpg") \
        and os.path.exists(f"{dest}/_sensivel/2021/2021-01-01_010101.jpg")
    sh([sys.executable, "-I", f"{SCRIPTS}/undo.py", f"{w}/nplan2/journal.jsonl"])
    r["O03 undo restores exact original names"] = tree(lib) == before
    return r


def google_tests(w):
    """O05: Google download-name variants are UTC, never 'device wrote local time', never a 2nd vote."""
    r = {}
    core = "20090105_120000_ABCDEF12"
    names = {"prefix": f"3_{core}", "copy": f"Copy of 3_{core}", "copy2": f"Copy of Copy of 3_{core}",
             "paren": f"{core}(2)", "nsfw": f"3_{core}.nsfw",
             "dbl": f"{core}(1)(2)", "dotn": f"{core}.1"}  # O14 residue
    for tz, xmp, want in ((TZ, "2009-01-05T10:00:00-02:00", "2009/2009-01-05_100000"),
                          ("Asia/Kolkata", "2009-01-05T17:30:00+05:30", "2009/2009-01-05_173000")):
        lib, dest = f"{w}/glib_{tz[:4]}", f"{w}/gdest_{tz[:4]}"
        for k, stem in names.items():
            p = f"{lib}/{k}/{stem}.mp4"
            vid(p); exif(p, "-QuickTime:CreateDate=2009:01:05 12:00:00")  # raw UTC == name time
            xmp_sidecar(f"{lib}/{k}/{stem.replace('.nsfw', '')}.xmp", xmp)
        sh([sys.executable, "-I", f"{SCRIPTS}/scan.py", lib, "--dest", dest, "--out", f"{w}/gplan_{tz[:4]}",
            "--tz", tz, "--min-age", "0"])
        plan = json.load(open(f"{w}/gplan_{tz[:4]}/plan.json"))
        mains = {os.path.basename(os.path.dirname(g["main"])): g for g in plan["groups"]}
        ops = {_rel(o["src"], lib): _rel(o["dst"], dest) for o in plan["operations"]}
        for k, stem in names.items():
            g = mains[k]["date"]
            r[f"O05 {k} [{tz[:4]}] plans to XMP/UTC->local, ok, no device-local"] = (
                g["status"] == "ok" and os.path.splitext(ops[f"{k}/{stem}.mp4"])[0].startswith(want)
                and g["source"].startswith("sidecar") and not g["flags"]
                and not any("device wrote local" in c["source"] for c in g["candidates"]))
    # no XMP: the UTC name + QuickTime raw agree -> UTC converted, still not device-local
    lib = f"{w}/glib_nox"
    p = f"{lib}/Copy of 3_{core}.mp4"
    vid(p); exif(p, "-QuickTime:CreateDate=2009:01:05 12:00:00")
    plan, _ = run_scan(lib, f"{w}/gdest_nox", f"{w}/gplan_nox")
    g = plan["groups"][0]["date"]
    r["O05 no XMP: UTC->local, not device-local"] = (
        g["datetime"] == "2009-01-05 10:00:00" and g["status"] == "ok"
        and not any("device wrote local" in c["source"] for c in g["candidates"]))
    return r


def google_unit_tests():
    """O05 negative tests on the shared filename logic (no ffmpeg needed)."""
    sys.path.insert(0, os.path.join(SCRIPTS))
    import medialib as ml
    r = {}
    note = ml.GOOGLE_NAME_NOTE
    core = "20090105_120000_ABCDEF12"
    ok = all((x := ml.date_from_filename(n)) and x[3] == note and str(x[0]) == "2009-01-05 12:00:00"
             for n in (f"{core}.mp4", f"3_{core}.mp4", f"Copy of 3_{core}.mp4", f"Copy of Copy of 3_{core}.mp4",
                       f"{core}(2).mp4", f"{core} (2).mp4", f"3_{core}.nsfw.mp4", f"{core}(12).nsfw.mp4"))
    r["O05 unit: Google variants recognised"] = ok
    r["O14 unit: (n)(m) double counters and .N suffix recognised as Google/UTC"] = all(
        (x := ml.date_from_filename(n)) and x[3] == note and str(x[0]) == "2009-01-05 12:00:00"
        for n in (f"{core}(1)(2).mp4", f"{core} (1)(2).mp4", f"{core}.1.mp4", f"{core}.12.mp4",
                  f"3_{core}(1).1.mp4", f"Copy of {core}.2(1).nsfw.mp4"))
    x = ml.date_from_filename(f"3_{core}.mp4", ml.tzinfo("America/Sao_Paulo"))
    r["O05 unit: converted as UTC"] = str(x[0]) == "2009-01-05 10:00:00"
    notgoogle = {
        f"IMG_{core}.mp4": "camera", "IMG_20190509_154733.jpg": "camera", "VID_20140612_101530.mp4": "camera",
        f"x{core}.mp4": "camera", f"{core}_x.mp4": "camera", "20090105_120000_ABCDEF1234.mp4": "camera",
        "20090105_120000.mp4": "camera", "Screenshot_20190919-053857.jpg": "camera",
        f"{core}(1)x.mp4": "camera", f"{core}.1x.mp4": "camera", f"IMG_{core}(1)(2).mp4": "camera"}
    r["O05 unit: other patterns not captured by Google rule"] = all(
        (y := ml.date_from_filename(n)) and y[3] != note and "local" in y[3] for n in notgoogle)
    y = ml.date_from_filename("PXL_20230812_005706479.jpg")
    r["O05 unit: PXL still Pixel/UTC"] = y[3].startswith("Google Pixel") and y[4] == "479"
    y = ml.date_from_filename("IMG-20200315-WA0031.jpg")
    r["O05 unit: WhatsApp unchanged"] = y[1] is False and y[4] == "0031"
    y = ml.date_from_filename("RPReplay_Final1700000000.mp4")
    r["O05 unit: Unix timestamp unchanged"] = y[3].startswith("Unix timestamp")
    # camera-local QuickTime stays device-local (regression guard for the unchanged logic)
    meta = {"QuickTime:CreateDate": "2014:06:12 10:15:30"}
    d = ml.resolve_date("/x/VID_20140612_101530.mp4", meta, None, None, ml.tzinfo("America/Sao_Paulo"))
    r["O05 unit: camera-local video still device-local"] = (
        any("device wrote local" in c["source"] for c in d["candidates"])
        and str(d["datetime"]) == "2014-06-12 10:15:30")
    return r


def _ts(iso_utc):
    """'2021-07-01 09:00:00' (UTC) -> Unix timestamp string, computed, never by hand."""
    import calendar
    import datetime as dt
    return str(calendar.timegm(dt.datetime.fromisoformat(iso_utc).timetuple()))


def consensus_unit_tests():
    """O07 on resolve_date directly: origins (one vote per clock), file offsets, Takeout meaning.
    Keys are the exact `exiftool -j -G1 -n` names (the e2e test proves them on real files)."""
    sys.path.insert(0, os.path.join(SCRIPTS))
    import datetime as dt
    import medialib as ml
    tz = ml.tzinfo(TZ)  # 2021: Sao Paulo has no DST, -03:00
    utc = dt.datetime.fromisoformat
    r = {}

    def res(name, meta, side=None, tko=None):
        return ml.resolve_date(f"/x/{name}", meta, side, tko, tz)

    def clean(d, when, src_prefix):
        return (str(d["datetime"]) == when and d["status"] == "ok" and not d["flags"]
                and d["source"].startswith(src_prefix))

    # travel photo: OffsetTimeOriginal +01:00, Takeout and GPS are real UTC
    trip = {"ExifIFD:DateTimeOriginal": "2021:07:01 10:00:00", "ExifIFD:OffsetTimeOriginal": "+01:00",
            "GPS:GPSDateStamp": "2021:07:01", "GPS:GPSTimeStamp": "09:00:00"}
    d = res("a.jpg", trip, tko=utc("2021-07-01 09:00:00"))
    r["O07 unit: travel offset +01:00 -> EXIF local time, Takeout/GPS agree, ok"] = clean(
        d, "2021-07-01 10:00:00", "EXIF DateTimeOriginal")
    # EXIF without offset: Takeout holds the wall clock stored as if UTC
    wall = {"ExifIFD:DateTimeOriginal": "2021:07:01 10:00:00"}
    d = res("b.jpg", wall, tko=utc("2021-07-01 10:00:00"))
    r["O07 unit: no offset, Takeout = wall clock as UTC -> EXIF wins, no conflict"] = clean(
        d, "2021-07-01 10:00:00", "EXIF DateTimeOriginal")
    d = res("b.jpg", wall, tko=utc("2021-07-01 13:00:00"))
    r["O07 unit: no offset, Takeout = real UTC (--tz) -> EXIF wins, no conflict"] = clean(
        d, "2021-07-01 10:00:00", "EXIF DateTimeOriginal")
    d = res("b.jpg", wall, tko=utc("2021-07-01 10:20:00"))
    r["O07 unit: no offset, Takeout matches neither reading -> ambiguous review"] = (
        d["status"] == "low-confidence" and any("Takeout photoTakenTime is ambiguous" in f for f in d["flags"]))
    # Takeout of a file WITHOUT camera clock stays real UTC -> --tz (fixture #11 / L1 behaviour)
    d = res("c.png", {}, tko=utc("2021-07-01 13:00:00"))
    r["O07 unit: no camera clock -> Takeout is UTC via --tz"] = clean(
        d, "2021-07-01 10:00:00", "takeout photoTakenTime")
    # re-encoded video whose Takeout equals the QuickTime header: same origin, Takeout stays chosen
    d = res("clip.mp4", {"QuickTime:CreateDate": "2021:07:01 13:00:00",
                         "QuickTime:HandlerDescription": "ISO Media file produced by Google Inc."},
            tko=utc("2021-07-01 13:00:00"))
    r["O07 unit: Google video + own Takeout = QuickTime -> Takeout chosen, ok (not uncorroborated)"] = clean(
        d, "2021-07-01 10:00:00", "takeout photoTakenTime")
    # DTO + CreateDate (+ in-file XMP) are ONE origin: they cannot outvote a sidecar
    cam = {"ExifIFD:DateTimeOriginal": "2021:07:01 10:00:00", "ExifIFD:CreateDate": "2021:07:01 10:00:00",
           "XMP-xmp:CreateDate": "2021:07:01 10:00:00"}
    for label, side in (("3 h", "2021-07-01T07:00:00-03:00"), ("2 days", "2021-07-03T10:00:00-03:00")):
        d = res("d.jpg", cam, {"XMP-photoshop:DateCreated": side})
        r[f"O07 unit: DTO+CreateDate+XMP-in-file cannot outvote a sidecar ({label})"] = (
            d["source"].startswith("sidecar") and str(d["datetime"]) == side[:19].replace("T", " ")
            and not any("consensus" in f for f in d["flags"]))
    # QuickTime UTC + the file's own offset tag
    d = res("e.mp4", {"QuickTime:CreateDate": "2021:07:01 08:00:00", "ExifIFD:OffsetTimeOriginal": "+02:00"})
    r["O07 unit: QuickTime UTC + OffsetTimeOriginal +02:00 -> correct local"] = clean(
        d, "2021-07-01 10:00:00", "QuickTime CreateDate (UTC)")
    d = res("f.mov", {"QuickTime:CreateDate": "2021:07:01 08:00:00", "Keys:CreationDate": "2021:07:01 10:00:00+02:00"})
    r["O07 unit: QuickTime UTC + Keys offset agree, no tz conflict"] = clean(
        d, "2021-07-01 10:00:00", "QuickTime Keys:CreationDate")
    # GPS-derived offset (no offset tag): converts Takeout; GPS itself is not a 2nd vote
    g = {"ExifIFD:DateTimeOriginal": "2021:07:01 10:00:00",
         "GPS:GPSDateStamp": "2021:07:01", "GPS:GPSTimeStamp": "08:00:00"}
    d = res("g.jpg", g, tko=utc("2021-07-01 08:00:00"))
    gps = next(c for c in d["candidates"] if c["source"].startswith("GPS"))
    r["O07 unit: GPS-derived offset converts Takeout; GPS dependent"] = clean(
        d, "2021-07-01 10:00:00", "EXIF DateTimeOriginal") and gps.get("dependent") is True
    # guard: two UTC origins converted with the ASSUMED --tz never silently override the camera clock
    gd = {"ExifIFD:DateTimeOriginal": "2021:07:01 10:00:00", "ExifIFD:CreateDate": "2021:07:01 10:00:00",
          "GPS:GPSDateStamp": "2021:07:01", "GPS:GPSTimeStamp": "08:02:00"}  # stale fix: unreliable
    d = res("PXL_20210701_080030000.jpg", gd)
    r["O07 unit: assumed-tz UTC pair cannot override camera clock (review instead)"] = (
        d["source"] == "EXIF DateTimeOriginal" and str(d["datetime"]) == "2021-07-01 10:00:00"
        and d["status"] == "low-confidence" and not any("consensus" in f for f in d["flags"]))
    # offsets: malformed/blank never used
    r["O07 unit: parse_offset"] = (ml.parse_offset("+01:00") == 60 and ml.parse_offset("-0330") == -210
                                   and ml.parse_offset("   :  ") is None and ml.parse_offset("+15:00") is None
                                   and ml.parse_offset("+01:07") is None and ml.parse_offset(None) is None)
    return r


def consensus_tests(w):
    """O07 end to end: tags written by exiftool, read by scan.py (proves the real tag names)."""
    r = {}
    lib = f"{w}/olib"
    jpg(f"{lib}/trip/T.jpg")
    exif(f"{lib}/trip/T.jpg", "-DateTimeOriginal=2021:07:01 10:00:00", "-OffsetTimeOriginal=+01:00",
         "-GPSDateStamp=2021:07:01", "-GPSTimeStamp=09:00:00")
    json.dump({"photoTakenTime": {"timestamp": _ts("2021-07-01 09:00:00")}}, open(f"{lib}/trip/T.jpg.json", "w"))
    jpg(f"{lib}/wall/W.jpg")
    exif(f"{lib}/wall/W.jpg", "-DateTimeOriginal=2021:08:01 10:00:00")
    json.dump({"photoTakenTime": {"timestamp": _ts("2021-08-01 10:00:00")}}, open(f"{lib}/wall/W.jpg.json", "w"))
    jpg(f"{lib}/side/S.jpg")
    exif(f"{lib}/side/S.jpg", "-DateTimeOriginal=2021:09:01 10:00:00", "-CreateDate=2021:09:01 10:00:00",
         "-XMP-xmp:CreateDate=2021:09:01 10:00:00")
    xmp_sidecar(f"{lib}/side/S.xmp", "2021-09-03T10:00:00-03:00")
    vid(f"{lib}/mov/V.mp4")
    exif(f"{lib}/mov/V.mp4", "-QuickTime:CreateDate=2021:10:01 08:00:00", "-Keys:CreationDate=2021:10:01 10:00:00+02:00")
    plan, _ = run_scan(lib, f"{w}/odest", f"{w}/oplan")
    ops = {_rel(o["src"], lib): _rel(o["dst"], f"{w}/odest") for o in plan["operations"]}
    dates = {_rel(g["main"], lib): g["date"] for g in plan["groups"]}
    r["O07 e2e: travel +01:00 + Takeout UTC -> EXIF local, ok"] = (
        ops.get("trip/T.jpg") == "2021/2021-07-01_100000.jpg" and not dates["trip/T.jpg"]["flags"])
    r["O07 e2e: wall-clock-as-UTC Takeout -> EXIF, ok"] = (
        ops.get("wall/W.jpg") == "2021/2021-08-01_100000.jpg" and not dates["wall/W.jpg"]["flags"])
    r["O07 e2e: DTO+CreateDate+XMP-in-file do not outvote the sidecar"] = (
        ops.get("side/S.jpg") == "2021/2021-09-03_100000.jpg"
        and not any("consensus" in f for f in dates["side/S.jpg"]["flags"]))
    r["O07 e2e: QuickTime UTC + Keys offset -> local, no conflict"] = (
        ops.get("mov/V.mp4") == "2021/2021-10-01_100000.mp4" and not dates["mov/V.mp4"]["flags"])
    return r


def o21_gps_and_quarter_hour_tests(w):
    """O21: a chosen date a non-whole-hour quarter-hour gap (<= 14 h) from the camera
    clock is flagged, never silent; a GPS-derived offset contradicting Takeout is
    ignored (stale GPS stamp)."""
    r = {}
    lib, dest = f"{w}/o21lib", f"{w}/o21dest"
    # A: chosen Takeout 10 h 15 min from the camera clock (real file offset, so the
    # Takeout meaning is real UTC and it wins) -> conflict, review.
    jpg(f"{lib}/a/G.jpg")
    exif(f"{lib}/a/G.jpg", "-DateTimeOriginal=2020:01:02 12:00:00", "-OffsetTimeOriginal=-03:00")
    json.dump({"photoTakenTime": {"timestamp": _ts("2020-01-03 01:15:00")}},
              open(f"{lib}/a/G.jpg.json", "w"))
    # B: stale GPS (-02:15) contradicting Takeout (real UTC, true -03:00) -> GPS offset
    # ignored; Takeout converts with --tz onto the camera clock, best guess stays there.
    jpg(f"{lib}/b/H.jpg")
    exif(f"{lib}/b/H.jpg", "-DateTimeOriginal=2020:01:02 12:00:00",
         "-GPSDateStamp=2020:01:02", "-GPSTimeStamp=14:15:00")
    json.dump({"photoTakenTime": {"timestamp": _ts("2020-01-02 15:00:00")}},
              open(f"{lib}/b/H.jpg.json", "w"))
    plan, _ = run_scan(lib, dest, f"{w}/o21plan")
    ops = {_rel(o["src"], lib): _rel(o["dst"], dest)
           for o in plan["operations"]}
    dates = {_rel(g["main"], lib): g["date"] for g in plan["groups"]}
    rev = {_rel(row["path"], lib): row
           for row in csv.DictReader(open(f"{w}/o21plan/review.csv"))}
    da = dates["a/G.jpg"]
    r["O21 chosen value 10 h 15 min from the camera clock -> flagged/review"] = (
        ops.get("a/G.jpg", "").startswith("_revisar/")
        and da["status"] == "low-confidence"
        and any("10 h 15 min" in f for f in da["flags"]))
    db = dates["b/H.jpg"]
    r["O21 GPS-derived offset contradicting Takeout -> GPS offset ignored"] = (
        any("GPS-derived" in f and "ignored" in f for f in db["flags"])
        and rev["b/H.jpg"]["best_guess"] == "2020-01-02 12:00:00"
        and db["source"] == "EXIF DateTimeOriginal")
    return r


def wa_tests(w):
    """O09: WhatsApp invented EXIF time (HH:MM == WA counter, :00) -> YYYY-MM-DD_000000_NNNN."""
    import datetime as dt
    import importlib.util
    spec = importlib.util.spec_from_file_location("ml_wa", f"{SCRIPTS}/medialib.py")
    ml = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(ml)
    D = dt.datetime
    r = {}
    r["O09 unit: WA0012 -> 00:12, WA1530 -> 15:30 (HHMM)"] = (
        ml.wa_invented("IMG-20200315-WA0012.jpg", D(2020, 3, 15, 0, 12, 0))
        and ml.wa_invented("IMG-20200315-WA1530.jpg", D(2020, 3, 15, 15, 30, 0)))
    # user decision 2026-12-10: only the HHMM reading; "minutes since midnight" is a real time
    r["O10 unit: WA0075 with 01:15:00 is NOT invented (minutes form dropped)"] = not (
        ml.wa_invented("IMG-20200315-WA0075.jpg", D(2020, 3, 15, 1, 15, 0))
        or ml.wa_invented("IMG-20200315-WA0090.jpg", D(2020, 3, 15, 1, 30, 0)))
    r["O09 unit: seconds / other day / other minute / invalid clock / non-WA name -> not invented"] = not (
        ml.wa_invented("IMG-20200315-WA0012.jpg", D(2020, 3, 15, 0, 12, 1))
        or ml.wa_invented("IMG-20200315-WA0012.jpg", D(2020, 3, 16, 0, 12, 0))
        or ml.wa_invented("IMG-20200315-WA0012.jpg", D(2020, 3, 15, 0, 13, 0))
        or ml.wa_invented("IMG-20200315-WA9999.jpg", D(2020, 3, 15, 23, 59, 0))
        or ml.wa_invented("IMG_20200315_001200.jpg", D(2020, 3, 15, 0, 12, 0)))
    lib, dest = f"{w}/walib", f"{w}/wadest"
    fx = {  # name -> DateTimeOriginal
        "a/IMG-20200315-WA0012.jpg": "2020:03:15 00:12:00",
        "b/IMG-20200316-WA0030.jpg": "2020:03:16 00:30:00",
        "b/IMG-20200316-WA0005.jpg": "2020:03:16 00:05:00",
        "b/IMG-20200316-WA0101.jpg": "2020:03:16 01:01:00",
        "c/IMG-20200317-WA0012.jpg": "2020:03:17 14:22:31",  # real time, not the pattern
        "d/IMG-20200318-WA0012.jpg": "2020:03:18 00:12:00",  # + sidecar with a real time
        "e/IMG-20200319-WA0007 (1).jpg": "2020:03:19 00:07:00",
        "e/IMG-20200319-WA0008.nsfw.jpg": "2020:03:19 00:08:00",
        "e/Copy of IMG-20200319-WA0009.jpg": "2020:03:19 00:09:00",
        "f/IMG-20200320-WA0012.jpg": "2020:03:21 00:12:00",  # EXIF day differs from the name
    }
    for n, t in fx.items():
        jpg(f"{lib}/{n}")
        exif(f"{lib}/{n}", f"-DateTimeOriginal={t}")
    xmp_sidecar(f"{lib}/d/IMG-20200318-WA0012.xmp", "2020-03-18T09:41:07-03:00")
    # sub-seconds make a pattern time real (invented needs no sub-seconds)
    jpg(f"{lib}/g/IMG-20200321-WA0012.jpg")
    exif(f"{lib}/g/IMG-20200321-WA0012.jpg", "-DateTimeOriginal=2020:03:21 00:12:00",
         "-SubSecTimeOriginal=50")
    vid(f"{lib}/v/VID-20200322-WA0021.mp4")
    exif(f"{lib}/v/VID-20200322-WA0021.mp4", "-Keys:CreationDate=2020:03:22 00:21:00-03:00")
    vid(f"{lib}/v/VID-20200323-WA0022.mp4")  # no time at all
    plan, out = run_scan(lib, dest, f"{w}/waplan")
    ops = {_rel(o["src"], lib): _rel(o["dst"], dest) for o in plan["operations"]}
    dates = {_rel(g["main"], lib): g["date"] for g in plan["groups"]}

    def inv(k):
        return dates[k]["flags"] == ["wa_invented_time"] and dates[k]["wa_invented_time"]
    k = "a/IMG-20200315-WA0012.jpg"
    r["O09 pattern image -> 2020-03-15_000000_0001, flag, year folder, status ok"] = (
        ops[k] == "2020/2020-03-15_000000_0001.jpg" and inv(k) and dates[k]["status"] == "ok")
    r["O09 three WA images of one day ordered by counter"] = (
        ops["b/IMG-20200316-WA0005.jpg"] == "2020/2020-03-16_000000_0001.jpg"
        and ops["b/IMG-20200316-WA0030.jpg"] == "2020/2020-03-16_000000_0002.jpg"
        and ops["b/IMG-20200316-WA0101.jpg"] == "2020/2020-03-16_000000_0003.jpg")
    k = "c/IMG-20200317-WA0012.jpg"
    r["O09 real (non-pattern) EXIF time: unchanged behaviour, no flag"] = (
        ops[k] == "2020/2020-03-17_142231.jpg" and not dates[k]["flags"])
    k = "d/IMG-20200318-WA0012.jpg"
    r["O09 XMP sidecar with a real time wins, no flag"] = (
        ops[k] == "2020/2020-03-18_094107.jpg" and not dates[k]["flags"])
    k = "g/IMG-20200321-WA0012.jpg"
    r["O09 pattern time with SubSecTimeOriginal is real, never a placeholder"] = (
        ops[k] == "2020/2020-03-21_001200.jpg" and "wa_invented_time" not in dates[k]["flags"])
    r["O09 ' (1)', .nsfw and 'Copy of' variants"] = (
        ops["e/IMG-20200319-WA0007 (1).jpg"] == "2020/2020-03-19_000000_0001.jpg"
        and ops["e/IMG-20200319-WA0008.nsfw.jpg"] == "2020/2020-03-19_000000_0002.nsfw.jpg"
        and ops["e/Copy of IMG-20200319-WA0009.jpg"] == "2020/2020-03-19_000000_0003.jpg"
        and inv("e/IMG-20200319-WA0007 (1).jpg") and inv("e/IMG-20200319-WA0008.nsfw.jpg")
        and inv("e/Copy of IMG-20200319-WA0009.jpg"))
    r["O09 pattern time on another day than the name is not 'invented'"] = (
        "wa_invented_time" not in dates["f/IMG-20200320-WA0012.jpg"]["flags"])
    k = "v/VID-20200322-WA0021.mp4"
    r["O09 VID- variant: Keys:CreationDate equal to the pattern -> day only, flagged"] = (
        ops[k] == "2020/2020-03-22_000000_0001.mp4" and inv(k))
    k = "v/VID-20200323-WA0022.mp4"
    r["O09 VID- with no EXIF time: not flagged (date-only review as before)"] = (
        ops[k].startswith("_revisar") and not dates[k]["flags"])
    summ = open(f"{w}/waplan/summary.txt").read()
    plan_csv = open(f"{w}/waplan/plan.csv").read()
    r["O09 summary count + plan.csv invented_time column"] = (
        "WhatsApp invented time" in summ and "invented_time" in plan_csv.splitlines()[0]
        and "wa_invented_time" in plan_csv)
    r["O09 flagged files are not in review.csv"] = \
        "IMG-20200315-WA0012" not in open(f"{w}/waplan/review.csv").read()
    before = tree(lib)
    sh([sys.executable, "-I", f"{SCRIPTS}/apply.py", f"{w}/waplan/plan.json", "--mode", "move", "--apply"])
    r["O09 apply moved files to the planned names"] = os.path.exists(f"{dest}/2020/2020-03-15_000000_0001.jpg")
    sh([sys.executable, "-I", f"{SCRIPTS}/undo.py", f"{w}/waplan/journal.jsonl"])
    r["O09 undo restores every original path"] = tree(lib) == before
    return r


def o18_wa_video_tests(w):
    """O18: WhatsApp videos invent time as QuickTime HH:MM == counter with :04 seconds
    (local time) -> YYYY-MM-DD_000000_NNNN, ok, flag wa_invented_time, no anchor review.
    Other seconds values are unchanged."""
    import datetime as dt
    import importlib.util
    spec = importlib.util.spec_from_file_location("ml_o18", f"{SCRIPTS}/medialib.py")
    ml = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(ml)
    D = dt.datetime
    r = {}
    r["O18 unit: video :04 with counter HH:MM is invented"] = bool(
        ml.wa_invented("VID-20200315-WA0031.mp4", D(2020, 3, 15, 0, 31, 4))
        and ml.wa_invented("VID-20200315-WA0031.mov", D(2020, 3, 15, 0, 31, 4)))
    r["O18 unit: photo :04 is NOT invented, :05 never is"] = not (
        ml.wa_invented("IMG-20200315-WA0031.jpg", D(2020, 3, 15, 0, 31, 4))
        or ml.wa_invented("VID-20200315-WA0031.mp4", D(2020, 3, 15, 0, 31, 5))
        or ml.wa_invented("VID-20200315-WA0031.mp4", D(2020, 3, 15, 0, 31, 0, 1)))
    r["O18 unit: sub-seconds make a pattern time real"] = (
        not ml.wa_invented("VID-20200315-WA0031.mp4", D(2020, 3, 15, 0, 31, 4), "50")
        and not ml.wa_invented("VID-20200315-WA0031.mp4", D(2020, 3, 15, 0, 31, 4), "500000")
        and not ml.wa_invented("IMG-20200315-WA0012.jpg", D(2020, 3, 15, 0, 12, 0), "20")
        and ml.wa_invented("VID-20200315-WA0031.mp4", D(2020, 3, 15, 0, 31, 4), "")
        and ml.wa_invented("VID-20200315-WA0031.mp4", D(2020, 3, 15, 0, 31, 4), "000"))
    lib, dest = f"{w}/o18lib", f"{w}/o18dest"
    vid(f"{lib}/v/VID-20200315-WA0031.mp4")
    exif(f"{lib}/v/VID-20200315-WA0031.mp4", "-QuickTime:CreateDate=2020:03:15 00:31:04")
    vid(f"{lib}/v/VID-20200315-WA0032.mp4")
    exif(f"{lib}/v/VID-20200315-WA0032.mp4", "-QuickTime:CreateDate=2020:03:15 00:32:05")
    # HIGH: whole-hour-shifted copies of the invented :04 time (O10 rule 2)
    vid(f"{lib}/v/VID-20200315-WA0033.mp4")
    exif(f"{lib}/v/VID-20200315-WA0033.mp4", "-QuickTime:CreateDate=2020:03:15 00:33:04")
    xmp_sidecar(f"{lib}/v/VID-20200315-WA0033.xmp", "2020-03-15T01:33:04-03:00")
    vid(f"{lib}/v/VID-20200315-WA0034.mp4")
    exif(f"{lib}/v/VID-20200315-WA0034.mp4", "-QuickTime:CreateDate=2020:03:15 00:34:04")
    json.dump({"photoTakenTime": {"timestamp": _ts("2020-03-15 04:34:04")}},
              open(f"{lib}/v/VID-20200315-WA0034.mp4.json", "w"))
    # a real non-pattern in-file time wins over the invented :04 value, no flag
    vid(f"{lib}/v/VID-20200315-WA0035.mp4")
    exif(f"{lib}/v/VID-20200315-WA0035.mp4", "-QuickTime:CreateDate=2020:03:15 00:35:04",
         "-Keys:CreationDate=2020:03:15 14:22:31-03:00")
    # MEDIUM: sub-seconds make a pattern time real (docs: invented needs no sub-seconds)
    vid(f"{lib}/v/VID-20200315-WA0036.mp4")
    exif(f"{lib}/v/VID-20200315-WA0036.mp4", "-Keys:CreationDate=2020:03:15 00:36:04.5-03:00")
    # LOW: the :00 counter form on video is invented too (wa_qt_local covers seconds == 0)
    vid(f"{lib}/v/VID-20200315-WA0037.mp4")
    exif(f"{lib}/v/VID-20200315-WA0037.mp4", "-QuickTime:CreateDate=2020:03:15 00:37:00")
    plan, _ = run_scan(lib, dest, f"{w}/o18plan")
    ops = {_rel(o["src"], lib): _rel(o["dst"], dest)
           for o in plan["operations"]}
    dates = {_rel(g["main"], lib): g["date"] for g in plan["groups"]}
    rev = {_rel(row["path"], lib)
           for row in csv.DictReader(open(f"{w}/o18plan/review.csv"))}
    k = "v/VID-20200315-WA0031.mp4"
    r["O18 WA video :04 -> placeholder, ok, flagged, no anchor review"] = (
        ops.get(k) == "2020/2020-03-15_000000_0001.mp4"
        and dates[k]["status"] == "ok"
        and dates[k]["flags"] == ["wa_invented_time"]
        and dates[k].get("wa_invented_time") is True
        and k not in rev)
    k2 = "v/VID-20200315-WA0032.mp4"
    r["O18 other seconds (:05) unchanged, never a placeholder"] = (
        "wa_invented_time" not in dates[k2]["flags"]
        and not ops.get(k2, "").endswith("_000000_0001.mp4"))
    k = "v/VID-20200315-WA0033.mp4"
    r["O18 +1 h sidecar copy of the invented :04 time is dropped -> placeholder, ok"] = (
        ops.get(k) == "2020/2020-03-15_000000_0002.mp4"
        and dates[k]["flags"] == ["wa_invented_time"] and dates[k]["status"] == "ok"
        and k not in rev)
    k = "v/VID-20200315-WA0034.mp4"
    r["O18 +1 h Takeout copy of the invented :04 time is dropped -> placeholder, ok"] = (
        ops.get(k) == "2020/2020-03-15_000000_0003.mp4"
        and dates[k]["flags"] == ["wa_invented_time"] and dates[k]["status"] == "ok"
        and k not in rev)
    k = "v/VID-20200315-WA0035.mp4"
    r["O18 real Keys time wins over the invented :04 value, no flag"] = (
        ops.get(k) == "2020/2020-03-15_142231.mp4"
        and dates[k]["status"] == "ok" and not dates[k]["flags"]
        and dates[k].get("wa_invented_time") is not True)
    k = "v/VID-20200315-WA0036.mp4"
    r["O18 pattern time with sub-seconds is real, never a placeholder"] = (
        ops.get(k) == "2020/2020-03-15_003604.mp4"
        and "wa_invented_time" not in dates[k]["flags"])
    k = "v/VID-20200315-WA0037.mp4"
    r["O18 video :00 counter form is invented too -> placeholder, ok, flagged"] = (
        ops.get(k) == "2020/2020-03-15_000000_0004.mp4"
        and dates[k]["flags"] == ["wa_invented_time"] and dates[k]["status"] == "ok"
        and k not in rev)
    return r


def o19_takeout_renamed_wa_tests(w):
    """O19: Takeout-renamed WhatsApp files (`<date>(<n>).jpg`, counter lost) with
    Software=WhatsApp, :00, no Make -> YYYY-MM-DD_000000_NNNN + flag, never ok
    with the invented time. A real camera photo with :00 and a Make is untouched."""
    import datetime as dt
    import importlib.util
    spec = importlib.util.spec_from_file_location("ml_o19", f"{SCRIPTS}/medialib.py")
    ml = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(ml)
    r = {}
    r["O19 unit: WA-renamed profile detected"] = bool(
        ml.wa_takeout_renamed("2020-01-02(1).jpg", {"Software": "WhatsApp"}))
    r["O19 unit: .nsfw marker does not hide the WA-renamed profile"] = bool(
        ml.wa_takeout_renamed("2020-01-02(1).nsfw.jpg", {"Software": "WhatsApp"}))
    r["O19 unit: Make / non-WA software / WA counter / dateless never match"] = not (
        ml.wa_takeout_renamed("2020-01-02(1).jpg", {"Software": "WhatsApp", "Make": "Canon"})
        or ml.wa_takeout_renamed("2020-01-02(1).jpg", {"Software": "Adobe"})
        or ml.wa_takeout_renamed("IMG-20200315-WA0031.jpg", {"Software": "WhatsApp"})
        or ml.wa_takeout_renamed("photo.jpg", {"Software": "WhatsApp"}))
    r["O19 unit: timestamped names are not WA-renamed (they carry a clock)"] = not (
        ml.wa_takeout_renamed("2020-01-02_12-34-00.jpg", {"Software": "WhatsApp"})
        or ml.wa_takeout_renamed("PXL_20200102_153400.jpg", {"Software": "WhatsApp"})
        or ml.wa_takeout_renamed("20200102_123400_ABCDEF12.jpg", {"Software": "WhatsApp"})
        or ml.wa_takeout_renamed("2020-01-02_000000_0001.jpg", {"Software": "WhatsApp"}))
    lib, dest = f"{w}/o19lib", f"{w}/o19dest"
    jpg(f"{lib}/t/2020-01-02(1).jpg")
    exif(f"{lib}/t/2020-01-02(1).jpg", "-Software=WhatsApp", "-DateTimeOriginal=2020:01:02 12:34:00")
    jpg(f"{lib}/t/2020-01-02(2).jpg")
    exif(f"{lib}/t/2020-01-02(2).jpg", "-Software=WhatsApp", "-Make=Canon",
         "-DateTimeOriginal=2020:01:02 13:34:00")
    # shifted copies of the invented time are copies, not clocks (fail without the fix)
    jpg(f"{lib}/s/2020-02-03(1).jpg")
    exif(f"{lib}/s/2020-02-03(1).jpg", "-Software=WhatsApp", "-DateTimeOriginal=2020:02:03 12:34:00")
    xmp_sidecar(f"{lib}/s/2020-02-03(1).xmp", "2020-02-03T13:34:00-03:00")
    jpg(f"{lib}/m/2020-02-04(1).jpg")
    exif(f"{lib}/m/2020-02-04(1).jpg", "-Software=WhatsApp", "-DateTimeOriginal=2020:02:04 00:12:00")
    xmp_sidecar(f"{lib}/m/2020-02-04(1).xmp", "2020-02-03T23:12:00-03:00")
    jpg(f"{lib}/a/2020-02-05(1).jpg")
    exif(f"{lib}/a/2020-02-05(1).jpg", "-Software=WhatsApp", "-DateTimeOriginal=2020:02:05 12:34:00")
    json.dump({"photoTakenTime": {"timestamp": _ts("2020-02-05 13:34:00")}},
              open(f"{lib}/a/2020-02-05(1).jpg.json", "w"))
    # a real time from another origin wins, no invented flag (guard, passes both)
    jpg(f"{lib}/r/2020-02-06(1).jpg")
    exif(f"{lib}/r/2020-02-06(1).jpg", "-Software=WhatsApp", "-DateTimeOriginal=2020:02:06 12:34:00")
    xmp_sidecar(f"{lib}/r/2020-02-06(1).xmp", "2020-02-06T14:22:31-03:00")
    # negatives: the rule only drops :00 without sub-seconds on the filename day
    jpg(f"{lib}/n/2020-02-07(1).jpg")
    exif(f"{lib}/n/2020-02-07(1).jpg", "-Software=WhatsApp", "-DateTimeOriginal=2020:02:07 12:34:56")
    jpg(f"{lib}/b/2020-02-08(1).jpg")
    exif(f"{lib}/b/2020-02-08(1).jpg", "-Software=WhatsApp", "-DateTimeOriginal=2020:02:08 12:34:00",
         "-SubSecTimeOriginal=123")
    jpg(f"{lib}/d/2020-02-09(1).jpg")
    exif(f"{lib}/d/2020-02-09(1).jpg", "-Software=WhatsApp", "-DateTimeOriginal=2020:02:12 12:34:00")
    # a timestamped filename carries its own clock: EXIF :00 stays (fail without the fix)
    jpg(f"{lib}/c/2020-02-10_12-34-00.jpg")
    exif(f"{lib}/c/2020-02-10_12-34-00.jpg", "-Software=WhatsApp", "-DateTimeOriginal=2020:02:10 12:34:00")
    # device-utc (video QuickTime CreateDate) :00 on the day is invented too
    vid(f"{lib}/v/2020-02-11(1).mov")
    exif(f"{lib}/v/2020-02-11(1).mov", "-Software=WhatsApp", "-QuickTime:CreateDate=2020:02:11 12:34:00")
    # the .nsfw marker does not change the date
    jpg(f"{lib}/w/2020-02-12(1).nsfw.jpg")
    exif(f"{lib}/w/2020-02-12(1).nsfw.jpg", "-Software=WhatsApp", "-DateTimeOriginal=2020:02:12 12:34:00")
    plan, _ = run_scan(lib, dest, f"{w}/o19plan")
    ops = {_rel(o["src"], lib): _rel(o["dst"], dest)
           for o in plan["operations"]}
    dates = {_rel(g["main"], lib): g["date"] for g in plan["groups"]}
    rev = {_rel(row["path"], lib): row
           for row in csv.DictReader(open(f"{w}/o19plan/review.csv"))}
    k = "t/2020-01-02(1).jpg"
    r["O19 Takeout-renamed WA time -> placeholder + flag, never ok with 12:34"] = (
        ops.get(k) == "2020/2020-01-02_000000_0001.jpg"
        and dates[k]["status"] == "ok"
        and dates[k]["flags"] == ["wa_invented_time"]
        and dates[k].get("wa_invented_time") is True)
    k2 = "t/2020-01-02(2).jpg"
    r["O19 real camera photo with :00 and a Make is untouched"] = (
        ops.get(k2) == "2020/2020-01-02_133400.jpg"
        and "wa_invented_time" not in dates[k2]["flags"])
    k = "s/2020-02-03(1).jpg"
    r["O19 +1 h sidecar copy of the invented time -> placeholder + flag"] = (
        ops.get(k) == "2020/2020-02-03_000000_0001.jpg"
        and dates[k]["status"] == "ok"
        and dates[k]["flags"] == ["wa_invented_time"])
    k = "m/2020-02-04(1).jpg"
    r["O19 midnight-crossing sidecar copy of the invented time -> filename day placeholder"] = (
        ops.get(k) == "2020/2020-02-04_000000_0001.jpg"
        and dates[k]["flags"] == ["wa_invented_time"])
    k = "a/2020-02-05(1).jpg"
    r["O19 Takeout copy of the invented time -> placeholder, ok (no ambiguous conflict)"] = (
        ops.get(k) == "2020/2020-02-05_000000_0001.jpg"
        and dates[k]["status"] == "ok"
        and dates[k]["flags"] == ["wa_invented_time"])
    k = "r/2020-02-06(1).jpg"
    r["O19 real sidecar time wins over the invented one, no flag"] = (
        ops.get(k) == "2020/2020-02-06_142231.jpg"
        and dates[k]["status"] == "ok"
        and "wa_invented_time" not in dates[k]["flags"]
        and dates[k]["source"].startswith("sidecar"))
    k = "n/2020-02-07(1).jpg"
    r["O19 non-:00 EXIF is a real time, kept"] = (
        ops.get(k) == "2020/2020-02-07_123456.jpg"
        and "wa_invented_time" not in dates[k]["flags"])
    k = "b/2020-02-08(1).jpg"
    r["O19 EXIF with sub-seconds is a real time, kept"] = (
        ops.get(k) == "2020/2020-02-08_123400.jpg"
        and "wa_invented_time" not in dates[k]["flags"])
    k = "d/2020-02-09(1).jpg"
    r["O19 EXIF off the filename day -> review, best guess on the filename day"] = (
        ops.get(k, "").startswith("_revisar/")
        and dates[k]["status"] == "low-confidence"
        and any(f.startswith("conflict: WhatsApp name day 2020-02-09") for f in dates[k]["flags"])
        and "wa_invented_time" not in dates[k]["flags"]
        and rev[k]["best_guess"].startswith("2020-02-09"))
    k = "c/2020-02-10_12-34-00.jpg"
    r["O19 timestamped filename keeps its :00 EXIF (not WA-renamed)"] = (
        ops.get(k) == "2020/2020-02-10_123400.jpg"
        and dates[k]["source"] == "EXIF DateTimeOriginal"
        and "wa_invented_time" not in dates[k]["flags"])
    k = "v/2020-02-11(1).mov"
    r["O19 device-utc :00 on the day is invented too -> placeholder + flag"] = (
        ops.get(k) == "2020/2020-02-11_000000_0001.mov"
        and dates[k]["flags"] == ["wa_invented_time"])
    k = "w/2020-02-12(1).nsfw.jpg"
    r["O19 .nsfw marker keeps the placeholder + flag"] = (
        ops.get(k) == "2020/2020-02-12_000000_0001.nsfw.jpg"
        and dates[k]["flags"] == ["wa_invented_time"])
    return r


def o23_consensus_vs_filename_tests(w):
    """O23 (#138): >=2 independent sources agreeing to the minute beat a solitary
    date-only filename, even when the filename is the WhatsApp/Takeout-renamed
    anchor. A filename date seen in bulk (>=100 files) loses weight (counted in
    scan.py): bulk alone triggers the correction even with no anchor.
    Fail-before: triple EXIF == embedded == Takeout vs 2025-05-11
    gave filename/low-confidence; now ok on the consensus date."""
    import datetime as dt
    import importlib.util
    spec = importlib.util.spec_from_file_location("ml_o23", f"{SCRIPTS}/medialib.py")
    ml = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(ml)
    tz = ml.tzinfo(TZ)
    utc = dt.datetime.fromisoformat
    r = {}
    triple = {"ExifIFD:DateTimeOriginal": "2019:12:31 00:57:00",
              "ExifIFD:CreateDate": "2019:12:31 00:57:00",
              "Software": "WhatsApp"}
    tko = utc("2019-12-31 00:57:00")
    d = ml.resolve_date("/x/2025-05-11(1).jpg", triple, None, tko, tz)
    r["O23 unit: triple EXIF == embedded == Takeout beats solitary filename (ok)"] = (
        str(d["datetime"]) == "2019-12-31 00:57:00" and d["status"] == "ok"
        and "takeout photoTakenTime" in d["source"] and "EXIF DateTimeOriginal" in d["source"]
        and any("corrected by consensus" in f for f in d["flags"])
        and not any(f.startswith("conflict: WhatsApp name day") for f in d["flags"]))
    d = ml.resolve_date("/x/2025-05-11(1).jpg", triple, None, tko, tz,
                        filename_date_counts={"2025-05-11": 8905})
    r["O23 unit: mass-duplicated filename date is flagged downweighted"] = (
        str(d["datetime"]) == "2019-12-31 00:57:00" and d["status"] == "ok"
        and any("downweighted" in f for f in d["flags"]))
    # mass alone triggers the correction: no WhatsApp/Takeout anchor and the
    # chosen date is not the filename, but the date-only filename is bulk
    # (fail-before: the old code computed `mass` but never used it, so no
    # correction and no flag here).
    d = ml.resolve_date("/x/2025-05-11.jpg",
                        {"ExifIFD:DateTimeOriginal": "2019:12:31 00:57:00",
                         "ExifIFD:CreateDate": "2019:12:31 00:57:00"},
                        None, tko, tz, filename_date_counts={"2025-05-11": 500})
    r["O23 unit: mass-duplicated filename loses with no anchor"] = (
        str(d["datetime"]) == "2019-12-31 00:57:00" and d["status"] == "ok"
        and "EXIF DateTimeOriginal" in d["source"]
        and "embedded CreateDate" in d["source"]
        and any("corrected by consensus" in f for f in d["flags"])
        and any("downweighted" in f for f in d["flags"]))
    d = ml.resolve_date("/x/2025-05-11.jpg",
                        {"ExifIFD:DateTimeOriginal": "2019:12:31 00:57:00",
                         "ExifIFD:CreateDate": "2019:12:31 00:57:00"},
                        None, tko, tz)
    r["O23 unit: same file without bulk count keeps the EXIF date silently"] = (
        str(d["datetime"]) == "2019-12-31 00:57:00" and d["status"] == "ok"
        and not any("corrected by consensus" in f for f in d["flags"]))
    # solitary filename divergent from consensus keeps losing: single EXIF off
    # the filename day stays review on the filename day (O19 guard, no regression)
    d = ml.resolve_date("/x/2020-02-09(1).jpg",
                        {"ExifIFD:DateTimeOriginal": "2020:02:12 12:34:00",
                         "Software": "WhatsApp"}, None, None, tz)
    r["O23 unit: single EXIF off the filename day stays review (no regression)"] = (
        str(d["datetime"]) == "2020-02-09 00:00:00" and d["status"] == "low-confidence"
        and any(f.startswith("conflict: WhatsApp name day 2020-02-09") for f in d["flags"]))
    # e2e: real exiftool-written files (proves tag names) through scan.py
    lib, dest = f"{w}/o23lib", f"{w}/o23dest"
    jpg(f"{lib}/t/2025-05-11(1).jpg")
    exif(f"{lib}/t/2025-05-11(1).jpg", "-Software=WhatsApp",
         "-DateTimeOriginal=2019:12:31 00:57:00", "-CreateDate=2019:12:31 00:57:00")
    json.dump({"photoTakenTime": {"timestamp": _ts("2019-12-31 00:57:00")}},
              open(f"{lib}/t/2025-05-11(1).jpg.json", "w"))
    # single-source guard stays review (no regression vs O19)
    jpg(f"{lib}/s/2020-02-09(1).jpg")
    exif(f"{lib}/s/2020-02-09(1).jpg", "-Software=WhatsApp",
         "-DateTimeOriginal=2020:02:12 12:34:00")
    plan, _ = run_scan(lib, dest, f"{w}/o23plan")
    ops = {_rel(o["src"], lib): _rel(o["dst"], dest) for o in plan["operations"]}
    dates = {_rel(g["main"], lib): g["date"] for g in plan["groups"]}
    rev = {_rel(row["path"], lib): row
           for row in csv.DictReader(open(f"{w}/o23plan/review.csv"))}
    k = "t/2025-05-11(1).jpg"
    r["O23 e2e: triple agreement vs mass filename -> 2019 date, ok, not in review"] = (
        ops.get(k) == "2019/2019-12-31_005700.jpg" and dates[k]["status"] == "ok"
        and "EXIF DateTimeOriginal" in dates[k]["source"]
        and any("corrected by consensus" in f for f in dates[k]["flags"])
        and (k not in rev or rev[k]["best_guess"].startswith("2019-12-31 00:57")))
    k = "s/2020-02-09(1).jpg"
    r["O23 e2e: single EXIF off day stays review on filename day"] = (
        ops.get(k, "").startswith("_revisar/") and dates[k]["status"] == "low-confidence"
        and rev[k]["best_guess"].startswith("2020-02-09"))
    return r


def wa_anchor_tests(w):
    """O10: the WhatsApp filename day is the anchor; whole-hour-shifted sidecars are copies."""
    r = {}
    lib, dest = f"{w}/wanc", f"{w}/wancdest"
    fx = {  # name -> (DateTimeOriginal or None, XMP sidecar or None)
        # sidecar = invented EXIF - 1 h, crosses midnight (silently the day before on the old code)
        "m/IMG-20200401-WA0012.jpg": ("2020:04:01 00:12:00", "2020-03-31T23:12:00-03:00"),
        # sidecar = invented EXIF + 1 h on the same day (silent 16:30 on the old code)
        "h/IMG-20200402-WA1530.jpg": ("2020:04:02 15:30:00", "2020-04-02T16:30:00-03:00"),
        # real EXIF + its 1 h DST-shifted copy in the sidecar, same day: settled, sidecar time
        "d/IMG-20200403-WA0007.jpg": ("2020:04:03 14:22:31", "2020-04-03T15:22:31-03:00"),
        # real EXIF just after midnight, its shifted copy the day before: review, guess on the day
        "x/IMG-20200404-WA0008.jpg": ("2020:04:04 00:20:31", "2020-04-03T23:20:31-03:00"),
        # sidecar > 1 day from the filename day, nothing else: review, guess = filename day
        "f/IMG-20200405-WA0009.jpg": (None, "2020-03-28T09:41:07-03:00"),
        # unrelated sidecar time the evening before: never silent
        "e/IMG-20200406-WA0010.jpg": (None, "2020-04-05T23:47:13-03:00"),
        # guard: a 3 h shift of a real time is the UTC/local mix-up, not the DST class -> review
        "g/IMG-20200407-WA0011.jpg": ("2020:04:07 14:22:31", "2020-04-07T17:22:31-03:00"),
        # Takeout json instead of a sidecar (no offset: the value matches neither reading)
        "t/IMG-20200408-WA0012.jpg": ("2020:04:08 00:12:00", None),  # Takeout = invented + 2 h as UTC
        "u/IMG-20200409-WA0013.jpg": ("2020:04:09 14:22:31", None),  # Takeout = real + 1 h (UTC reading)
    }
    tko = {"t/IMG-20200408-WA0012.jpg": "2020-04-08 02:12:00", "u/IMG-20200409-WA0013.jpg": "2020-04-09 18:22:31"}
    for n, (t, side) in fx.items():
        jpg(f"{lib}/{n}")
        if t:
            exif(f"{lib}/{n}", f"-DateTimeOriginal={t}")
        if side:
            xmp_sidecar(f"{lib}/{os.path.splitext(n)[0]}.xmp", side)
        if n in tko:
            json.dump({"photoTakenTime": {"timestamp": _ts(tko[n])}}, open(f"{lib}/{n}.json", "w"))
    plan, _ = run_scan(lib, dest, f"{w}/wancplan")
    ops = {_rel(o["src"], lib): _rel(o["dst"], dest) for o in plan["operations"]}
    dates = {_rel(g["main"], lib): g["date"] for g in plan["groups"]}
    rev = {_rel(row["path"], lib): row
           for row in csv.DictReader(open(f"{w}/wancplan/review.csv"))}

    def review_on_day(k, day, src_prefix):
        d = dates[k]
        return (ops[k].startswith("_revisar/") and d["status"] == "low-confidence"
                and any(f.startswith("conflict: WhatsApp name day") for f in d["flags"])
                and str(d["datetime"]).startswith(day) and rev[k]["best_guess"].startswith(day)
                and rev[k]["best_source"].startswith(src_prefix))
    k = "m/IMG-20200401-WA0012.jpg"
    r["O10 midnight: shifted copy of the invented time is dropped -> filename day placeholder"] = (
        ops[k] == "2020/2020-04-01_000000_0001.jpg" and dates[k]["flags"] == ["wa_invented_time"])
    k = "h/IMG-20200402-WA1530.jpg"
    r["O10 +1 h copy of the invented time is dropped -> filename day placeholder"] = (
        ops[k] == "2020/2020-04-02_000000_0001.jpg" and dates[k]["flags"] == ["wa_invented_time"])
    k = "d/IMG-20200403-WA0007.jpg"
    r["O10 DST 1 h class: real EXIF + shifted sidecar on the filename day -> sidecar time, ok"] = (
        ops[k] == "2020/2020-04-03_152231.jpg" and dates[k]["status"] == "ok" and not dates[k]["flags"]
        and dates[k]["source"].startswith("sidecar"))
    r["O10 midnight-crossing copy of a real time -> review, best guess on the filename day"] = \
        review_on_day("x/IMG-20200404-WA0008.jpg", "2020-04-04 00:20:31", "EXIF")
    r["O10 sidecar > 1 day from the filename day -> review, guess = filename day"] = \
        review_on_day("f/IMG-20200405-WA0009.jpg", "2020-04-05", "filename") and \
        "days away" in " ".join(dates["f/IMG-20200405-WA0009.jpg"]["flags"])
    r["O10 unrelated sidecar the evening before -> review, never silent"] = \
        review_on_day("e/IMG-20200406-WA0010.jpg", "2020-04-06", "filename")
    k = "g/IMG-20200407-WA0011.jpg"
    r["O10 guard: 3 h shifted sidecar of a real time stays a tz conflict (review)"] = (
        ops[k].startswith("_revisar/") and any(f.startswith("conflict: timezone?") for f in dates[k]["flags"]))
    k = "t/IMG-20200408-WA0012.jpg"
    r["O10 Takeout shifted copy of the invented time -> placeholder, ok (no ambiguous conflict)"] = (
        ops[k] == "2020/2020-04-08_000000_0001.jpg" and dates[k]["flags"] == ["wa_invented_time"])
    k = "u/IMG-20200409-WA0013.jpg"
    r["O10 Takeout 1 h copy of a real time on the filename day -> ok, EXIF time"] = (
        ops[k] == "2020/2020-04-09_142231.jpg" and dates[k]["status"] == "ok" and not dates[k]["flags"])
    return r


def o20_copy_rule_all_camera_tags_tests(w):
    """O20: the O10 rule-3 copy settlement covers every camera-origin tag, not only
    DateTimeOriginal. A sidecar +1 h from both DateTimeOriginal and embedded
    CreateDate (same value) -> sidecar time, ok, no tz-conflict flag. The
    settlement tolerates a small skew between the camera tags (same clock read
    twice, +-2 min, as elsewhere); larger shifts stay conflicts."""
    r = {}
    lib, dest = f"{w}/o20lib", f"{w}/o20dest"
    jpg(f"{lib}/c/IMG-20200403-WA0007.jpg")
    exif(f"{lib}/c/IMG-20200403-WA0007.jpg", "-DateTimeOriginal=2020:04:03 14:22:31",
         "-CreateDate=2020:04:03 14:22:31")
    xmp_sidecar(f"{lib}/c/IMG-20200403-WA0007.xmp", "2020-04-03T15:22:31-03:00")
    # 1 s skew between the two camera tags: same clock, still settled
    jpg(f"{lib}/s/IMG-20200403-WA0008.jpg")
    exif(f"{lib}/s/IMG-20200403-WA0008.jpg", "-DateTimeOriginal=2020:04:03 10:05:06",
         "-CreateDate=2020:04:03 10:05:07")
    xmp_sidecar(f"{lib}/s/IMG-20200403-WA0008.xmp", "2020-04-03T11:05:06-03:00")
    # QuickTime Keys:CreationDate carries the same clock (video): settled too
    vid(f"{lib}/k/VID-20200403-WA0009.mp4")
    exif(f"{lib}/k/VID-20200403-WA0009.mp4", "-DateTimeOriginal=2020:04:03 09:08:07",
         "-Keys:CreationDate=2020:04:03 09:08:07-03:00")
    xmp_sidecar(f"{lib}/k/VID-20200403-WA0009.xmp", "2020-04-03T10:08:07-03:00")
    # ambiguous Takeout +1 h copy (UTC reading) alongside both camera tags
    jpg(f"{lib}/t/IMG-20200403-WA0010.jpg")
    exif(f"{lib}/t/IMG-20200403-WA0010.jpg", "-DateTimeOriginal=2020:04:03 16:40:00",
         "-CreateDate=2020:04:03 16:40:00")
    json.dump({"photoTakenTime": {"timestamp": _ts("2020-04-03 20:40:00")}},
              open(f"{lib}/t/IMG-20200403-WA0010.jpg.json", "w"))
    # guard: CreateDate on a different clock still conflicts
    jpg(f"{lib}/n1/IMG-20200403-WA0011.jpg")
    exif(f"{lib}/n1/IMG-20200403-WA0011.jpg", "-DateTimeOriginal=2020:04:03 08:00:00",
         "-CreateDate=2020:04:03 10:00:00")
    xmp_sidecar(f"{lib}/n1/IMG-20200403-WA0011.xmp", "2020-04-03T09:00:00-03:00")
    # guard: a 2 h shift of a real time is the UTC/local mix-up, not the DST class
    jpg(f"{lib}/n2/IMG-20200403-WA0012.jpg")
    exif(f"{lib}/n2/IMG-20200403-WA0012.jpg", "-DateTimeOriginal=2020:04:03 07:30:00",
         "-CreateDate=2020:04:03 07:30:00")
    xmp_sidecar(f"{lib}/n2/IMG-20200403-WA0012.xmp", "2020-04-03T09:30:00-03:00")
    plan, _ = run_scan(lib, dest, f"{w}/o20plan")
    ops = {_rel(o["src"], lib): _rel(o["dst"], dest)
           for o in plan["operations"]}
    dates = {_rel(g["main"], lib): g["date"] for g in plan["groups"]}
    rev = {_rel(row["path"], lib)
           for row in csv.DictReader(open(f"{w}/o20plan/review.csv"))}
    k = "c/IMG-20200403-WA0007.jpg"
    r["O20 sidecar +1 h from DTO and CreateDate -> no tz conflict"] = (
        ops.get(k) == "2020/2020-04-03_152231.jpg"
        and dates[k]["status"] == "ok" and not dates[k]["flags"]
        and dates[k]["source"].startswith("sidecar")
        and k not in rev)
    k = "s/IMG-20200403-WA0008.jpg"
    r["O20 1 s skew between DTO and CreateDate -> still settled, no tz conflict"] = (
        ops.get(k) == "2020/2020-04-03_110506.jpg"
        and dates[k]["status"] == "ok" and not dates[k]["flags"]
        and dates[k]["source"].startswith("sidecar")
        and k not in rev)
    k = "k/VID-20200403-WA0009.mp4"
    r["O20 Keys:CreationDate with the same clock -> settled, no tz conflict"] = (
        ops.get(k) == "2020/2020-04-03_100807.mp4"
        and dates[k]["status"] == "ok" and not dates[k]["flags"]
        and dates[k]["source"].startswith("sidecar")
        and k not in rev)
    k = "t/IMG-20200403-WA0010.jpg"
    r["O20 ambiguous Takeout +1 h copy with both camera tags -> EXIF time, ok"] = (
        ops.get(k) == "2020/2020-04-03_164000.jpg"
        and dates[k]["status"] == "ok" and not dates[k]["flags"]
        and dates[k]["source"].startswith("EXIF")
        and k not in rev)
    k = "n1/IMG-20200403-WA0011.jpg"
    r["O20 guard: CreateDate on a different clock still raises a tz conflict"] = (
        ops.get(k, "").startswith("_revisar/")
        and any(f.startswith("conflict: timezone?") for f in dates[k]["flags"]))
    k = "n2/IMG-20200403-WA0012.jpg"
    r["O20 guard: 2 h shift with both camera tags stays a tz conflict"] = (
        ops.get(k, "").startswith("_revisar/")
        and any(f.startswith("conflict: timezone?") for f in dates[k]["flags"]))
    return r


def utc_name_tests(w):
    """O11: Unix-timestamp and Pixel names are UTC; a QuickTime raw time equal to them is UTC too."""
    r = {}
    lib, dest = f"{w}/ulib", f"{w}/udest"
    fx = {"u/RPReplay_Final1700000000.mp4": "2023:11:14 22:13:20",  # raw == Unix name (UTC)
          "u/1700100000.mp4": "2023:11:16 02:00:00",
          "p/PXL_20230812_005706479.mp4": "2023:08:12 00:57:06"}  # raw == Pixel name (UTC)
    for n, t in fx.items():
        vid(f"{lib}/{n}"); exif(f"{lib}/{n}", f"-QuickTime:CreateDate={t}")
    plan, _ = run_scan(lib, dest, f"{w}/uplan")
    ops = {_rel(o["src"], lib): _rel(o["dst"], dest) for o in plan["operations"]}
    dates = {_rel(g["main"], lib): g["date"] for g in plan["groups"]}

    def utc_ok(k, want):
        d = dates[k]
        fn = next(c for c in d["candidates"] if c["source"] == "filename")
        return (ops[k] == want and d["status"] == "ok" and not d["flags"]
                and not any("device wrote local" in c["source"] for c in d["candidates"])
                and fn.get("dependent") is True and fn["origin"] == "device-utc")
    r["O11 RPReplay Unix name == QuickTime raw -> UTC->local, ok, one vote"] = utc_ok(
        "u/RPReplay_Final1700000000.mp4", "2023/2023-11-14_191320.mp4")
    r["O11 bare Unix name == QuickTime raw -> UTC->local, ok"] = utc_ok(
        "u/1700100000.mp4", "2023/2023-11-15_230000.mp4")
    r["O11 PXL video name == QuickTime raw -> UTC->local, ok"] = utc_ok(
        "p/PXL_20230812_005706479.mp4", "2023/2023-08-11_215706.mp4")
    return r


def apple_tests(w):
    """O04: an Apple Photos export without its XMP loses the adjusted date; the scan warns."""
    r = {}
    lib, dest = f"{w}/applelib", f"{w}/appledest"
    # same EXIF on both; only one ships the XMP with the adjusted date
    jpg(f"{lib}/with/IMG_0401.JPG")
    exif(f"{lib}/with/IMG_0401.JPG", "-DateTimeOriginal=2019:05:05 05:05:05")
    xmp_sidecar(f"{lib}/with/IMG_0401.xmp", "2019-05-06T07:08:09-03:00")
    jpg(f"{lib}/without/IMG_0402.JPG")
    exif(f"{lib}/without/IMG_0402.JPG", "-DateTimeOriginal=2019:05:05 05:05:05")
    # osxphotos form: name.ext.xmp attaches to that file (distinct dates: no dedup suffix)
    jpg(f"{lib}/osx/IMG_0403.JPG")
    exif(f"{lib}/osx/IMG_0403.JPG", "-DateTimeOriginal=2019:05:07 05:05:05")
    xmp_sidecar(f"{lib}/osx/IMG_0403.JPG.xmp", "2019-05-08T07:08:09-03:00")
    # uppercase .XMP attaches too
    jpg(f"{lib}/upper/IMG_0404.JPG")
    exif(f"{lib}/upper/IMG_0404.JPG", "-DateTimeOriginal=2019:05:09 05:05:05")
    xmp_sidecar(f"{lib}/upper/IMG_0404.XMP", "2019-05-10T07:08:09-03:00")
    # remaining APPLE_EXPORT_RE variants without XMP still warn: edited render,
    # IMG_O name, video (Keys:CreationDate carries its local time)
    jpg(f"{lib}/erender/IMG_E0405.JPG")
    exif(f"{lib}/erender/IMG_E0405.JPG", "-DateTimeOriginal=2019:05:11 05:05:05")
    jpg(f"{lib}/oflag/IMG_O0409.JPG")
    exif(f"{lib}/oflag/IMG_O0409.JPG", "-DateTimeOriginal=2019:05:13 05:05:05")
    live_video(f"{lib}/clip/VID_0406.MP4", created="2019:05:12 05:05:05-03:00")
    # a non-Apple name without XMP never warns
    jpg(f"{lib}/plain/DSC_0001.JPG")
    exif(f"{lib}/plain/DSC_0001.JPG", "-DateTimeOriginal=2019:05:14 05:05:05")
    plan, out = run_scan(lib, dest, f"{w}/appleplan")
    ops = {_rel(o["src"], lib): _rel(o["dst"], dest) for o in plan["operations"]}
    dates = {_rel(g["main"], lib): g["date"] for g in plan["groups"]}
    warns = [ln for ln in out.splitlines() if ln.startswith("WARNING")]
    r["O04 XMP sidecar wins over EXIF (adjusted date kept)"] = (
        ops.get("with/IMG_0401.JPG") == "2019/2019-05-06_070809.jpg")
    r["O04 without XMP the EXIF date is used (adjustment lost)"] = (
        ops.get("without/IMG_0402.JPG") == "2019/2019-05-05_050505.jpg"
        and dates["without/IMG_0402.JPG"]["status"] == "ok")
    r["O04 loss demo: same EXIF, different organised date with/without XMP"] = (
        ops.get("with/IMG_0401.JPG") != ops.get("without/IMG_0402.JPG"))
    r["O04 osxphotos name.ext.xmp attaches (adjusted date kept)"] = (
        ops.get("osx/IMG_0403.JPG") == "2019/2019-05-08_070809.jpg"
        and dates["osx/IMG_0403.JPG"]["source"].startswith("sidecar XMP"))
    r["O04 uppercase .XMP attaches (adjusted date kept)"] = (
        ops.get("upper/IMG_0404.JPG") == "2019/2019-05-10_070809.jpg")
    r["O04 IMG_E render without XMP warns, EXIF date used"] = (
        ops.get("erender/IMG_E0405.JPG") == "2019/2019-05-11_050505.jpg")
    r["O04 IMG_O name without XMP warns, EXIF date used"] = (
        ops.get("oflag/IMG_O0409.JPG") == "2019/2019-05-13_050505.jpg")
    r["O04 VID_ video without XMP warns, own clock used"] = (
        ops.get("clip/VID_0406.MP4") == "2019/2019-05-12_050505.mp4")
    r["O04 non-Apple name without XMP is organised, never warned"] = (
        ops.get("plain/DSC_0001.JPG") == "2019/2019-05-14_050505.jpg")
    r["O04 summary warns about the Apple exports without XMP"] = (
        "look like Apple Photos exports without an XMP sidecar" in out
        and "4 file(s)" in out)
    r["O04 warning carries a count, never a file name"] = (
        bool([ln for ln in warns if "look like Apple" in ln])
        and not any(nm in ln for ln in warns
                    for nm in ("IMG_0401", "IMG_0402", "IMG_0403", "IMG_0404",
                                "IMG_E0405", "VID_0406", "IMG_O0409", "DSC_0001")))
    # zero-warning case: every IMG_/VID_ ships its XMP -> no Apple line at all
    zlib, zdest = f"{w}/appleoklib", f"{w}/appleokdest"
    jpg(f"{zlib}/IMG_0410.JPG")
    exif(f"{zlib}/IMG_0410.JPG", "-DateTimeOriginal=2019:05:05 05:05:05")
    xmp_sidecar(f"{zlib}/IMG_0410.xmp", "2019-05-06T07:08:09-03:00")
    _, zout = run_scan(zlib, zdest, f"{w}/appleokplan")
    r["O04 no warning when every Apple export ships its XMP"] = (
        "look like Apple Photos exports" not in zout)
    return r


def apple_guide_tests():
    """O04: the re-import guide must stamp EXIF on the organised copy, never the sidecar."""
    r = {}
    guide = open(os.path.join(
        ROOT, "skills", "media-organize", "references", "apple-photos.md")).read()
    reimport = guide.split("## Re-import caveats")[1].split("## Troubleshooting")[0]
    r["O04 guide re-import stamps the media copy's EXIF, not FILE.xmp"] = (
        "EXIF:DateTimeOriginal" in reimport and "FILE.xmp" not in reimport)
    return r


def docs_audit_tests():
    """Docs-vs-code audit: every CLI flag exists in the docs and vice-versa.

    Fail-before: on the pre-audit docs QUICKSTART documents `--mode link`
    (which apply.py refuses), SKILL omits --no-resume/--limit/--no-ocr and
    DEVLOG has no O23/X-RESUME rows, so these checks fail there.
    """
    import re
    r = {}
    skill = open(os.path.join(
        ROOT, "skills", "media-organize", "SKILL.md")).read()
    quick = open(os.path.join(ROOT, "QUICKSTART-WINDOWS.md")).read()
    readme = open(os.path.join(ROOT, "README.md")).read()
    devlog = open(os.path.join(ROOT, "DEVLOG.md")).read()
    scripts = os.path.join(ROOT, "skills", "media-organize", "scripts")
    code = {f: open(os.path.join(scripts, f)).read()
            for f in ("scan.py", "apply.py", "undo.py", "recover_dates.py",
                      "review_ui.py")}
    # Audit matrix: the real CLI surface of each script (verified against
    # parse_args/main above; comments mentioning tools/sync_shared.py --check
    # or pip --user are not flags of these scripts).
    cli = {"scan.py": ["dest", "out", "tz", "video-local", "overrides",
                       "layout", "accept-date-only", "min-age",
                       "include-sensitive", "cache", "exclude-list",
                       "pipeline-written",
                       "no-resume", "incremental", "since", "state-file",
                       "include-takeout-trash"],
           "apply.py": ["mode", "apply", "dry-run", "set-file-date", "limit", "jobs"],
           "undo.py": ["dry-run", "jobs", "kept-map"],
           "recover_dates.py": ["search", "tz", "no-ocr", "sheets", "jobs",
                               "trip-window", "reference-photos", "cluster-day",
                               "cluster-time", "overrides"],
           "review_ui.py": ["out", "profile", "export", "force", "port", "no-browser"]}
    for f, want in cli.items():
        for opt in want:
            assert re.search(r'"--%s"' % opt, code[f]), \
                "audit matrix stale: --%s not in %s" % (opt, f)
    code_flags = set(sum(cli.values(), []))
    # --flags SKILL/QUICKSTART may name that belong to sibling tools, not to
    # the .py CLIs: the doctor (check_prereqs.sh), pip, repo tooling.
    sibling_flags = {"json", "print-install", "install", "yes", "all",
                     "user", "check", "merge-metadata"}

    def flags(src):
        return set(re.findall(r"--([a-z0-9][a-z0-9-]*)", src))
    # --mode takes copy|move only (apply.py refuses anything else); link must
    # never be documented as a mode.
    r["docs never promise --mode link (apply only accepts copy|move)"] = (
        "--mode link" not in skill and "--mode link" not in quick)
    p = sh([sys.executable, "-I", os.path.join(scripts, "apply.py"),
            os.path.join(ROOT, "tests", "run_tests.py"), "--mode", "link"],
           ok=False)
    r["apply refuses --mode link"] = (
        p.returncode != 0 and "--mode must be copy or move" in (p.stderr + p.stdout))
    doc_flags = flags(skill) | flags(quick)
    # every real CLI flag is documented in SKILL.md ...
    for f in sorted(code_flags):
        r[f"SKILL documents --{f}"] = f"--{f}" in skill
    r["SKILL documents the units.jsonl resume journal"] = "units.jsonl" in skill
    # ... and every --flag named in the docs really exists in code
    # (or belongs to a sibling tool named right there).
    for f in sorted(doc_flags):
        r[f"documented --{f} exists in code"] = (
            f in code_flags or f in sibling_flags)
    # DEVLOG covers the latest behaviour changes.
    r["DEVLOG covers O23 (consensus vs date-only filename)"] = (
        "O23" in devlog and "#138" in devlog)
    r["DEVLOG covers X-RESUME (scan units.jsonl resume)"] = (
        "units.jsonl" in devlog and "#147" in devlog)
    # #183: QUICKSTART told pip to install tzdata with --user, but the
    # documented command is `py -I` and isolated mode ignores user
    # site-packages (win-setup.ps1 installs tzdata globally).
    r["QUICKSTART never tells pip install --user for tzdata (py -I ignores user site)"] = (
        re.search(r"pip\s+install\s+--user", quick) is None)
    # #183: README froze suite counts that drift every loop.
    r["README carries no frozen suite counts"] = (
        "18 casos" not in readme and "12 ciclos" not in readme)
    # #183: DEVLOG loop numbers were duplicated/out of order (29-33, 42).
    tags = re.findall(r"(?m)^\| (\d+[a-z]?) \|", devlog)
    r["DEVLOG loop numbers are unique"] = (
        len(tags) > 50 and len(tags) == len(set(tags)))
    # #183: DEVLOG had no row for the win-setup BR mirror (PR #124).
    r["DEVLOG covers the win-setup BR mirror (#124)"] = (
        "#124" in devlog and "sinalbr" in devlog)
    return r


def z_offset_tests(w):
    """O16 (revises O12): OffsetTimeOriginal "Z" = offset +00:00 local (iOS writes it when the local
    zone is UTC+0), never a UTC camera clock to shift with --tz. GPS UTC disagreeing with the camera
    clock by a whole hour != 0 -> review with a "Z" reason, never silent.
    exiftool turns "Z" into "+00:00" when it print-converts, so the raw value is written with `#=`."""
    r = {}
    lib, dest = f"{w}/zlib", f"{w}/zdest"
    jpg(f"{lib}/g/Z.jpg")  # iPhone in a UTC+0 zone: GPS UTC == camera clock (--tz Sao Paulo is -03:00)
    exif(f"{lib}/g/Z.jpg", "-Make=Apple", "-Model=iPhone", "-DateTimeOriginal=2021:07:01 13:00:00",
         "-OffsetTimeOriginal#=Z", "-GPSDateStamp=2021:07:01", "-GPSTimeStamp=13:00:00")
    jpg(f"{lib}/n/Z.jpg")
    exif(f"{lib}/n/Z.jpg", "-DateTimeOriginal=2021:07:02 13:00:00", "-OffsetTimeOriginal#=Z")
    jpg(f"{lib}/t/Z.jpg")
    exif(f"{lib}/t/Z.jpg", "-DateTimeOriginal=2021:07:03 13:00:00", "-CreateDate=2021:07:03 13:00:00",
         "-OffsetTimeOriginal#=Z")
    json.dump({"photoTakenTime": {"timestamp": _ts("2021-07-03 13:00:00")}}, open(f"{lib}/t/Z.jpg.json", "w"))
    jpg(f"{lib}/x/Z.jpg")  # "Z" but GPS UTC 3 h later than the camera clock: not +00:00 local
    exif(f"{lib}/x/Z.jpg", "-Make=Apple", "-DateTimeOriginal=2021:07:05 13:00:00", "-OffsetTimeOriginal#=Z",
         "-GPSDateStamp=2021:07:05", "-GPSTimeStamp=16:00:00")
    jpg(f"{lib}/u/P.jpg")  # a written +00:00 is a real offset (London/Lisbon winter): kept as local
    exif(f"{lib}/u/P.jpg", "-DateTimeOriginal=2021:07:04 13:00:00", "-OffsetTimeOriginal=+00:00",
         "-GPSDateStamp=2021:07:04", "-GPSTimeStamp=13:00:00")
    raw = [sh(["exiftool", "-s3", "-n", "-OffsetTimeOriginal", f"{lib}/{k}/Z.jpg"]).stdout.strip() for k in "gx"]
    plan, _ = run_scan(lib, dest, f"{w}/zplan")
    ops = {_rel(o["src"], lib): _rel(o["dst"], dest) for o in plan["operations"]}
    dates = {_rel(g["main"], lib): g["date"] for g in plan["groups"]}
    rev = {_rel(row["path"], lib): row for row in csv.DictReader(open(f"{w}/zplan/review.csv"))}

    def ok(k, want):
        return ops.get(k) == want and dates[k]["status"] == "ok" and not dates[k]["flags"]
    r["O16 fixtures really carry OffsetTimeOriginal 'Z'"] = raw == ["Z", "Z"]
    r["O16 Z + GPS == photo time + Apple: local time unchanged, ok, no flag"] = ok(
        "g/Z.jpg", "2021/2021-07-01_130000.jpg") and dates["g/Z.jpg"]["source"] == "EXIF DateTimeOriginal"
    r["O16 Z without GPS: time unchanged, ok"] = ok("n/Z.jpg", "2021/2021-07-02_130000.jpg")
    r["O16 Z + CreateDate + Takeout real UTC (+00:00): one local time, ok"] = ok(
        "t/Z.jpg", "2021/2021-07-03_130000.jpg")
    dx = dates["x/Z.jpg"]
    r["O16 Z + GPS 3 h apart: review with the Z reason, best guess = camera clock"] = (
        ops["x/Z.jpg"].startswith("_revisar/") and dx["status"] == "low-confidence"
        and str(dx["datetime"]) == "2021-07-05 13:00:00"
        and rev["x/Z.jpg"]["best_guess"] == "2021-07-05 13:00:00"
        and any('"Z"' in f and "-03:00" in f for f in dx["flags"]))
    r["O16 written +00:00 stays a real offset (local 13:00), no Z flag"] = ok(
        "u/P.jpg", "2021/2021-07-04_130000.jpg")
    return r


def ambiguous_takeout_tests(w):
    """O13: an ambiguous Takeout photoTakenTime never becomes the best guess: the camera clock does."""
    r = {}
    lib, dest = f"{w}/alib", f"{w}/adest"
    # 2021, Sao Paulo -03:00; camera 10:00 without offset. Takeout 06:00 (+4 h) and 18:00 (-8 h):
    # neither the wall-clock (06:00/18:00) nor the UTC reading (03:00/15:00) equals 10:00.
    for k, tko in (("p4", "2021-07-01 06:00:00"), ("m8", "2021-07-01 18:00:00")):
        jpg(f"{lib}/{k}/A.jpg")
        exif(f"{lib}/{k}/A.jpg", "-DateTimeOriginal=2021:07:01 10:00:00", "-GPSLatitude=10", "-GPSLatitudeRef=N",
             "-GPSLongitude=20", "-GPSLongitudeRef=E")
        json.dump({"photoTakenTime": {"timestamp": _ts(tko)},
                   "geoData": {"latitude": 10.0, "longitude": 20.0}}, open(f"{lib}/{k}/A.jpg.json", "w"))
    plan, _ = run_scan(lib, dest, f"{w}/aplan")
    ops = {_rel(o["src"], lib): _rel(o["dst"], dest) for o in plan["operations"]}
    dates = {_rel(g["main"], lib): g["date"] for g in plan["groups"]}
    rev = {_rel(row["path"], lib): row for row in csv.DictReader(open(f"{w}/aplan/review.csv"))}
    for k, implied in (("p4", "+04:00"), ("m8", "-08:00")):
        d = dates[f"{k}/A.jpg"]
        r[f"O13 ambiguous Takeout {implied}: review, best guess = camera clock 10:00, offset in flag"] = (
            ops[f"{k}/A.jpg"].startswith("_revisar/") and d["status"] == "low-confidence"
            and str(d["datetime"]) == "2021-07-01 10:00:00" and d["source"] == "EXIF DateTimeOriginal"
            and rev[f"{k}/A.jpg"]["best_guess"] == "2021-07-01 10:00:00"
            and any("ambiguous" in f and implied in f for f in d["flags"]))
    return r


def x05_tag_tests():
    """X05: medialib.tag() resolves bare names through an explicit group order with a
    typed parse, so the same file gives identical values on exiftool 13.25 (text-only
    `Matroska:Duration`) and 13.6x (also numeric `Info:Duration`). Fixture rows are
    hand-written JSON modelled on a real `exiftool -j -G1 -n` capture (13.25, verified
    during development: MKV `Matroska:Duration` text, `Track1:ImageWidth/Height`
    numbers; MP4 `QuickTime:Duration` number, `Composite:Rotation`, zero-date
    `QuickTime:CreateDate`). Fails on the previous medialib.py (no groups/kind, HMS
    text unparsable: checked via a sabotage run against `git show HEAD:...`)."""
    sys.path.insert(0, os.path.join(SCRIPTS))
    import medialib as ml
    r = {}
    # 13.25-style MKV row: duration ONLY as HMS text.
    mkv1325 = {"SourceFile": "clip.mkv", "Matroska:Duration": "00:00:02.000000000",
               "Track1:ImageWidth": 320, "Track1:ImageHeight": 240,
               "Track1:TrackCreateDate": "2021:07:01 10:00:00"}
    # 13.6x-style row for the same file: extra numeric key, different key order.
    mkv136x = {"SourceFile": "clip.mkv", "ExifTool:ExifToolVersion": 13.61,
               "Composite:ImageSize": "320x240", "Track1:ImageHeight": 240,
               "Info:Duration": 2, "Track1:ImageWidth": 320,
               "Matroska:Duration": "00:00:02.000000000",
               "Track1:TrackCreateDate": "2021:07:01 10:00:00"}
    # MP4 rows: zero-date QuickTime:CreateDate (sentinel, skipped), rotation.
    mp41325 = {"SourceFile": "clip.mp4", "QuickTime:CreateDate": "0000:00:00 00:00:00",
               "Keys:CreationDate": "2021:07:01 10:00:00+02:00",
               "QuickTime:Duration": 2, "Track1:ImageWidth": 640,
               "Track1:ImageHeight": 480, "Composite:Rotation": 90}
    mp4136x = {"SourceFile": "clip.mp4", "Composite:Rotation": 90,
               "Track1:ImageHeight": 480, "Info:Duration": 2.0,
               "Keys:CreationDate": "2021:07:01 10:00:00+02:00",
               "Track1:ImageWidth": 640, "QuickTime:Duration": 2,
               "QuickTime:CreateDate": "0000:00:00 00:00:00",
               "File:ImageWidth": 640, "Composite:ImageSize": "640x480"}
    vals = lambda m: (ml.tag(m, "Duration", kind="duration"),
                      ml.tag(m, "CreationDate", kind="datetime") or ml.tag(m, "TrackCreateDate", kind="datetime"),
                      ml.tag(m, "ImageWidth", kind="num"),
                      ml.tag(m, "ImageHeight", kind="num"),
                      ml.tag(m, "Rotation", kind="num"))
    r["X05 unit: Duration/CreateDate/ImageWidth/Height/Rotation identical 13.25 vs 13.6x"] = (
        vals(mkv1325) == vals(mkv136x) == (2.0, (ml.parse_dt("2021:07:01 10:00:00")[0], None, ""), 320, 240, None)
        and vals(mp41325) == vals(mp4136x)
        == (2.0, (ml.parse_dt("2021:07:01 10:00:00+02:00")[0], 120, ""), 640, 480, 90))
    rev = lambda m: dict(reversed(list(m.items())))
    r["X05 unit: identical values under reversed key order"] = (
        vals(rev(mkv1325)) == vals(mkv1325) and vals(rev(mkv136x)) == vals(mkv136x)
        and vals(rev(mp41325)) == vals(mp41325) and vals(rev(mp4136x)) == vals(mp4136x))
    r["X05 unit: group priority (Info over Matroska text)"] = (
        ml.tag(mkv136x, "Duration") == 2 and ml.tag(mkv1325, "Duration") == "00:00:02.000000000"
        and ml.tag(mkv136x, "Duration", groups=("Matroska",)) == "00:00:02.000000000")
    r["X05 unit: zero-date sentinel skipped, Keys:CreationDate wins"] = (
        ml.tag(mp41325, "CreationDate") == "2021:07:01 10:00:00+02:00")
    r["X05 unit: Track* wildcard prefers Track1, sorted"] = (
        ml.tag({"Track2:MediaCreateDate": "2021:07:02 10:00:00",
                "Track1:MediaCreateDate": "2021:07:01 10:00:00"}, "MediaCreateDate")
        == "2021:07:01 10:00:00")
    r["X05 unit: ml.video_duration_s parses 13.25 HMS text"] = (
        ml.video_duration_s(mkv1325) == 2.0 and ml.video_duration_s(mkv136x) == 2.0
        and ml.video_duration_s({}) is None and ml.video_duration_s({"Info:Duration": 0}) is None)
    r["X05 unit: parse_duration numbers, N s, HMS, rejects"] = (
        ml.parse_duration(8.021) == 8.021 and ml.parse_duration("8.02 s") == 8.02
        and ml.parse_duration("00:00:08.021000000") == 8.021 and ml.parse_duration("1:02:03") == 3723.0
        and all(ml.parse_duration(v) is None for v in ("x", "", 0, -3, "00:00:00", None, True, float("nan"))))
    r["X05 unit: kind num/str/datetime, unparsable falls through"] = (
        ml.tag(mkv1325, "ImageWidth", kind="num") == 320
        and ml.tag(mkv1325, "ImageWidth", kind="str") == "320"
        and ml.tag(mkv1325, "TrackCreateDate", kind="datetime")[0].isoformat(sep=" ") == "2021-07-01 10:00:00"
        and ml.tag({"Matroska:Duration": "junk", "Duration": "1.5"}, "Duration", kind="duration") == 1.5)
    legacy = {"MakerNotes:ContentIdentifier": "LIVE-1", "DateTimeOriginal": "2020:05:06 07:08:09"}
    r["X05 unit: legacy signature unchanged, exotic groups still found"] = (
        ml.tag(legacy, "ExifIFD:DateTimeOriginal", "DateTimeOriginal") == "2020:05:06 07:08:09"
        and ml.tag({"Foo:Make": "Bar"}, "Make") == "Bar"
        and ml.tag(legacy, "ContentIdentifier") == "LIVE-1")
    try:
        ml.tag({}, "Duration", kind="bogus")
        bad_kind = False
    except ValueError:
        bad_kind = True
    r["X05 unit: unknown kind raises ValueError"] = bad_kind
    return r


def grouping_tests(w):
    """O06: a unit is one capture (references/grouping.md), not one file stem.
    Each fixture is built so that only the rule under test can separate/join it."""
    r = {}
    lib, dest = f"{w}/glib", f"{w}/gdest"
    # same stem, times 1 s apart (the time rule alone would join) but DIFFERENT Live IDs
    apple_still(f"{lib}/a/IMG_1000.JPG", "00000000-0000-0000-0000-00000000000A", "2022:05:05 10:00:00")
    live_video(f"{lib}/a/IMG_1000.MP4", "00000000-0000-0000-0000-00000000000B", "2022:05:05 10:00:01-03:00")
    # same stem and SAME Live ID, but 3 years apart (only time separates them)
    apple_still(f"{lib}/b/IMG_2000.JPG", "00000000-0000-0000-0000-00000000000C", "2019:01:01 08:00:00")
    live_video(f"{lib}/b/IMG_2000.MOV", "00000000-0000-0000-0000-00000000000C", "2022:01:01 08:00:00-03:00")
    # JPG + PNG screenshot, same stem and even the same time (only the media kind separates)
    jpg(f"{lib}/c/IMG_3000.JPG"); exif(f"{lib}/c/IMG_3000.JPG", "-DateTimeOriginal=2021:07:07 07:07:07")
    jpg(f"{lib}/c/IMG_3000.PNG"); exif(f"{lib}/c/IMG_3000.PNG", "-DateTimeOriginal=2021:07:07 07:07:07")
    # true Live pair
    apple_still(f"{lib}/d/IMG_4000.JPG", "00000000-0000-0000-0000-00000000000D", "2021:08:08 08:08:08")
    live_video(f"{lib}/d/IMG_4000.MOV", "00000000-0000-0000-0000-00000000000D", "2021:08:08 08:08:08-03:00")
    # edited copy: agreeing capture time (different file time) joins; contradicting one does not
    jpg(f"{lib}/e/IMG_5000.jpg"); exif(f"{lib}/e/IMG_5000.jpg", "-DateTimeOriginal=2020:02:02 02:02:02")
    jpg(f"{lib}/e/IMG_5000-edited.jpg", "yellow")
    exif(f"{lib}/e/IMG_5000-edited.jpg", "-DateTimeOriginal=2020:02:02 02:02:02")
    os.utime(f"{lib}/e/IMG_5000-edited.jpg", (1_600_000_000, 1_600_000_000))
    jpg(f"{lib}/e/IMG_5001.jpg"); exif(f"{lib}/e/IMG_5001.jpg", "-DateTimeOriginal=2020:03:03 03:03:03")
    jpg(f"{lib}/e/IMG_5001-editada.jpg", "yellow")
    exif(f"{lib}/e/IMG_5001-editada.jpg", "-DateTimeOriginal=2021:03:03 03:03:03")
    # Takeout: same stem, each file with its OWN json 3 years apart -> 2 units, 0 orphan json;
    # Takeout Live pair without Live IDs but equal json times -> 1 unit, both jsons travel
    for name, ts in (("IMG_6000.jpg", 1500000000), ("IMG_6000.mp4", 1594608000),
                     ("IMG_6100.jpg", 1400000000), ("IMG_6100.mp4", 1400000000)):
        (vid if name.endswith(".mp4") else jpg)(f"{lib}/t/{name}")
        with open(f"{lib}/t/{name}.supplemental-metadata.json", "w") as f:
            json.dump({"photoTakenTime": {"timestamp": str(ts)}}, f)
    # Takeout Live pair shot abroad: still DTO = local clock there (UTC+1), MP4 has only its json.
    # Same UTC instant; comparing DTO with json->--tz would see 4 h and split the pair
    jpg(f"{lib}/t/IMG_6200.jpg"); exif(f"{lib}/t/IMG_6200.jpg", "-DateTimeOriginal=2017:07:14 03:40:00")
    vid(f"{lib}/t/IMG_6200.mp4")
    for name in ("IMG_6200.jpg", "IMG_6200.mp4"):
        with open(f"{lib}/t/{name}.supplemental-metadata.json", "w") as f:
            json.dump({"photoTakenTime": {"timestamp": "1500000000"}}, f)
    # RAW + JPEG of one shutter (same second) -> 1 unit; RAW 1 year off the JPEG -> 2 units
    for stem, raw_dto in (("IMG_8000", "2016:04:04 04:04:04"), ("IMG_8001", "2017:04:04 04:04:04")):
        raw_file(f"{lib}/r/{stem}.DNG", raw_dto)
        jpg(f"{lib}/r/{stem}.JPG"); exif(f"{lib}/r/{stem}.JPG", "-DateTimeOriginal=2016:04:04 04:04:04")
    # chaining: old stem grouping + Live-ID linking of ANOTHER stem merged these 5 files
    apple_still(f"{lib}/g/IMG_7000.JPG", "00000000-0000-0000-0000-00000000000E", "2018:06:06 06:06:06")
    live_video(f"{lib}/g/IMG_7000.MOV", "00000000-0000-0000-0000-00000000000E", "2018:06:06 06:06:06-03:00")
    jpg(f"{lib}/g/IMG_7000.PNG")
    live_video(f"{lib}/g/IMG_7000.MP4", "00000000-0000-0000-0000-00000000000F", "2020:09:09 09:09:09-03:00")
    apple_still(f"{lib}/g/IMG_7999.JPG", "00000000-0000-0000-0000-00000000000F", "2020:09:09 09:09:09")
    xmp_sidecar(f"{lib}/g/IMG_7000.xmp", "2018-06-06T06:06:06-03:00")  # stem names 2 separate stills
    # O15: equal Live ID, video starts 3.5 s / 6 s BEFORE the still, or 3 s AFTER it
    for stem, vt in (("IMG_9100", "2022:05:05 10:00:00.5"), ("IMG_9101", "2022:05:05 09:59:58"),
                     ("IMG_9102", "2022:05:05 10:00:07")):
        n = stem[-2:]
        apple_still(f"{lib}/l/{stem}.JPG",
                    f"00000000-0000-0000-0000-0000000015{n}", "2022:05:05 10:00:04")
        live_video(f"{lib}/l/{stem}.MOV", f"00000000-0000-0000-0000-0000000015{n}", vt + "-03:00")
    # O15: same-folder copies share one ID: 2 stills + 2 videos with (1) counters
    for nm, c in (("IMG_9200", "red"), ("IMG_9200(1)", "blue")):
        apple_still(f"{lib}/l/{nm}.JPG", "00000000-0000-0000-0000-000000001520", "2022:06:06 10:00:00", c)
        live_video(f"{lib}/l/{nm}.MOV", "00000000-0000-0000-0000-000000001520", "2022:06:06 10:00:00-03:00")
    # O15: 2 stills + 1 video with one ID -> the video pairs by name, the other still stays single
    for nm in ("IMG_9300", "IMG_9300 (1)"):
        apple_still(f"{lib}/l/{nm}.JPG", "00000000-0000-0000-0000-000000001530", "2022:07:07 10:00:00")
    live_video(f"{lib}/l/IMG_9300.MOV", "00000000-0000-0000-0000-000000001530", "2022:07:07 10:00:00-03:00")
    # O15: ambiguous names (2 stills + 1 video, none matches) -> all separate
    for nm in ("IMG_9400", "IMG_9401"):
        apple_still(f"{lib}/l/{nm}.JPG", "00000000-0000-0000-0000-000000001540", "2022:08:08 10:00:00")
    live_video(f"{lib}/l/IMG_9402.MOV", "00000000-0000-0000-0000-000000001540", "2022:08:08 10:00:00-03:00")
    before = tree(lib)

    plan, _ = run_scan(lib, dest, f"{w}/gplan")
    m = {_rel(o["src"], lib): _rel(o["dst"], dest) for o in plan["operations"]}
    units = [sorted(_rel(p, lib) for p in g["members"] + g.get("edited", [])) for g in plan["groups"]]
    ign = {_rel(i["path"], lib): i["reason"] for i in plan["ignored"]}

    def unit_of(rel):
        return next((u for u in units if rel in u), None)
    r["O06 same stem + different Live IDs -> 2 units"] = (
        unit_of("a/IMG_1000.JPG") == ["a/IMG_1000.JPG"] and unit_of("a/IMG_1000.MP4") == ["a/IMG_1000.MP4"]
        and m.get("a/IMG_1000.MP4") == "2022/2022-05-05_100001.mp4")
    r["O06 same stem 3 years apart -> 2 units, own dates"] = (
        unit_of("b/IMG_2000.JPG") == ["b/IMG_2000.JPG"]
        and m.get("b/IMG_2000.JPG") == "2019/2019-01-01_080000.jpg"
        and m.get("b/IMG_2000.MOV") == "2022/2022-01-01_080000.mov")
    r["O06 JPG + PNG same stem -> 2 units"] = (
        unit_of("c/IMG_3000.JPG") == ["c/IMG_3000.JPG"] and unit_of("c/IMG_3000.PNG") == ["c/IMG_3000.PNG"])
    r["O06 true Live pair -> 1 unit"] = (
        unit_of("d/IMG_4000.JPG") == ["d/IMG_4000.JPG", "d/IMG_4000.MOV"]
        and m.get("d/IMG_4000.MOV") == "2021/2021-08-08_080808.mov")
    r["O06 edited copy (agreeing time) -> same unit as _edit"] = (
        unit_of("e/IMG_5000.jpg") == ["e/IMG_5000-edited.jpg", "e/IMG_5000.jpg"]
        and m.get("e/IMG_5000-edited.jpg") == "2020/2020-02-02_020202_edit.jpg")
    r["O06 edited copy with contradicting time -> own unit"] = (
        unit_of("e/IMG_5001-editada.jpg") == ["e/IMG_5001-editada.jpg"]
        and m.get("e/IMG_5001-editada.jpg") == "2021/2021-03-03_030303.jpg")
    r["O06 each file keeps its own Takeout json (0 orphan json)"] = (
        not any(k.endswith(".json") for k in ign)
        and unit_of("t/IMG_6000.jpg") == ["t/IMG_6000.jpg"]
        and m.get("t/IMG_6000.jpg.supplemental-metadata.json") == "2017/2017-07-13_234000.jpg.json"
        and m.get("t/IMG_6000.mp4") == "2020/2020-07-12_234000.mp4"
        and m.get("t/IMG_6000.mp4.supplemental-metadata.json") == "2020/2020-07-12_234000.mp4.json")
    r["O06 Takeout Live pair (equal json times) -> 1 unit, both jsons travel"] = (
        unit_of("t/IMG_6100.jpg") == ["t/IMG_6100.jpg", "t/IMG_6100.mp4"]
        and m.get("t/IMG_6100.jpg.supplemental-metadata.json") == "2014/2014-05-13_135320.jpg.json"
        and m.get("t/IMG_6100.mp4.supplemental-metadata.json") == "2014/2014-05-13_135320.mp4.json")
    r["O06 Takeout Live pair abroad (json vs json, not DTO vs json) -> 1 unit"] = (
        unit_of("t/IMG_6200.jpg") == ["t/IMG_6200.jpg", "t/IMG_6200.mp4"])
    r["O06 RAW + JPEG same second -> 1 unit"] = (
        unit_of("r/IMG_8000.JPG") == ["r/IMG_8000.DNG", "r/IMG_8000.JPG"]
        and m.get("r/IMG_8000.DNG") == "2016/2016-04-04_040404_0001.dng"   # shares the second with
        and m.get("r/IMG_8000.JPG") == "2016/2016-04-04_040404_0001.jpg")  # IMG_8001.JPG (_0002)
    r["O06 RAW + JPEG 1 year apart -> 2 units"] = (
        unit_of("r/IMG_8001.JPG") == ["r/IMG_8001.JPG"]
        and m.get("r/IMG_8001.DNG") == "2017/2017-04-04_040404.dng")
    gunits = sorted(u for u in units if u[0].startswith("g/"))
    r["O06 no Live-ID chaining (exact split, max 2 media per unit)"] = (
        max(len(u) for u in gunits) <= 2
        and gunits == [["g/IMG_7000.JPG", "g/IMG_7000.MOV"], ["g/IMG_7000.MP4", "g/IMG_7999.JPG"],
                       ["g/IMG_7000.PNG"]])
    r["O06 stem XMP of 2 separate stills -> reported, never guessed"] = (
        "g/IMG_7000.xmp" not in m and "ambiguous sidecar" in ign.get("g/IMG_7000.xmp", ""))
    lu = sorted(u for u in units if u[0].startswith("l/"))
    r["O15 video 3.5 s before the still (equal Live ID) -> 1 unit"] = (
        unit_of("l/IMG_9100.JPG") == ["l/IMG_9100.JPG", "l/IMG_9100.MOV"])
    r["O15 video 6 s before the still -> 1 unit (O22: the window is 6 s)"] = (
        unit_of("l/IMG_9101.JPG") == ["l/IMG_9101.JPG", "l/IMG_9101.MOV"])
    r["O15 video 3 s AFTER the still -> 2 units (after-side stays tight)"] = (
        unit_of("l/IMG_9102.JPG") == ["l/IMG_9102.JPG"] and unit_of("l/IMG_9102.MOV") == ["l/IMG_9102.MOV"])
    r["O15 2 stills + 2 videos, (1) counters -> 2 correct pairs"] = (
        unit_of("l/IMG_9200.JPG") == ["l/IMG_9200.JPG", "l/IMG_9200.MOV"]
        and unit_of("l/IMG_9200(1).JPG") == ["l/IMG_9200(1).JPG", "l/IMG_9200(1).MOV"])
    r["O15 2 stills + 1 video -> 1 pair (by name) + 1 single"] = (
        unit_of("l/IMG_9300.JPG") == ["l/IMG_9300.JPG", "l/IMG_9300.MOV"]
        and unit_of("l/IMG_9300 (1).JPG") == ["l/IMG_9300 (1).JPG"])
    r["O15 ambiguous names -> all separate"] = all(
        unit_of(f"l/{n}") == [f"l/{n}"] for n in ("IMG_9400.JPG", "IMG_9401.JPG", "IMG_9402.MOV"))
    r["O15 max 1 still + 1 video per unit"] = all(len(u) <= 2 for u in lu)
    srcs = [_rel(o["src"], lib) for o in plan["operations"]] + list(ign)
    r["O06 every scanned file planned exactly once"] = (
        sorted(srcs) == sorted(p.replace(os.sep, "/") for p in before))

    sh([sys.executable, "-I", f"{SCRIPTS}/apply.py", f"{w}/gplan/plan.json", "--mode", "move", "--apply"])
    moved = not os.path.exists(f"{lib}/t/IMG_6000.mp4.supplemental-metadata.json")
    sh([sys.executable, "-I", f"{SCRIPTS}/undo.py", f"{w}/gplan/journal.jsonl"])
    r["O06 apply move + undo round trip unchanged"] = moved and tree(lib) == before and not tree(dest)
    if not all(r.values()):
        print("       O06 units:", units, "\n       O06 ignored:", ign)
    return r


def o22_at_names_and_live_window_tests(w):
    """O22: `<date> at HH.MM.SS` names keep their time (macOS screenshots); an equal-
    Live-ID video 5 s before the still pairs (the window is 6 s), a 7 s gap stays split."""
    r = {}
    lib, dest = f"{w}/o22lib", f"{w}/o22dest"
    jpg(f"{lib}/n/2020-01-02 at 14.03.22.jpg")
    jpg(f"{lib}/n/2020-01-02 at 25.00.00.jpg")  # invalid hour: date only, review
    apple_still(f"{lib}/m/IMG_9500.JPG", "00000000-0000-0000-0000-000000002200", "2022:05:05 10:00:04")
    live_video(f"{lib}/m/IMG_9500.MOV", "00000000-0000-0000-0000-000000002200", "2022:05:05 09:59:59-03:00")
    apple_still(f"{lib}/m/IMG_9501.JPG", "00000000-0000-0000-0000-000000002201", "2022:05:05 10:00:04")
    live_video(f"{lib}/m/IMG_9501.MOV", "00000000-0000-0000-0000-000000002201", "2022:05:05 09:59:57-03:00")

    plan, _ = run_scan(lib, dest, f"{w}/o22plan")
    m = {_rel(o["src"], lib): _rel(o["dst"], dest)
         for o in plan["operations"]}
    units = [sorted(_rel(p, lib) for p in g["members"] + g.get("edited", []))
             for g in plan["groups"]]

    def unit_of(rel):
        return next((u for u in units if rel in u), None)

    def same_base(a, b):
        return os.path.splitext(m.get(a, ""))[0] == os.path.splitext(m.get(b, ""))[0] != ""

    r["O22 '<date> at HH.MM.SS' name keeps its time"] = (
        m.get("n/2020-01-02 at 14.03.22.jpg") == "2020/2020-01-02_140322.jpg")
    r["O22 invalid hour in 'at' name stays date-only (review)"] = (
        m.get("n/2020-01-02 at 25.00.00.jpg", "").startswith("_revisar/"))
    r["O22 Live video 5 s before the still (equal ID) -> 1 unit, same final name"] = (
        unit_of("m/IMG_9500.JPG") == ["m/IMG_9500.JPG", "m/IMG_9500.MOV"]
        and same_base("m/IMG_9500.JPG", "m/IMG_9500.MOV"))
    r["O22 Live video 7 s before the still -> 2 units"] = (
        unit_of("m/IMG_9501.JPG") == ["m/IMG_9501.JPG"]
        and unit_of("m/IMG_9501.MOV") == ["m/IMG_9501.MOV"])
    return r


def g4_tests(w):
    """G4: a Takeout Live motion MP4 without ContentIdentifier pairs with its
    still (E1c, references/grouping.md): short (<= 4.5 s, the convert N4b
    evidence), same stem, no Live ID on either side, unique candidate."""
    r = {}
    lib, dest = f"{w}/hlib", f"{w}/hdest"
    # no Live ID anywhere and the video carries no capture time: E1b cannot fire
    jpg(f"{lib}/h/IMG_9500.jpg"); exif(f"{lib}/h/IMG_9500.jpg", "-DateTimeOriginal=2021:09:09 09:09:09")
    vid(f"{lib}/h/IMG_9500.mp4", dur=3)
    # same stem but a long video: not a motion part, stays separate
    jpg(f"{lib}/h/IMG_9501.jpg"); exif(f"{lib}/h/IMG_9501.jpg", "-DateTimeOriginal=2021:09:09 10:10:10")
    vid(f"{lib}/h/IMG_9501.mp4", dur=6)
    # two stills for one short video: ambiguous, nothing pairs
    jpg(f"{lib}/h/IMG_9502.JPG"); exif(f"{lib}/h/IMG_9502.JPG", "-DateTimeOriginal=2021:09:09 11:11:11")
    jpg(f"{lib}/h/IMG_9502.jpeg"); exif(f"{lib}/h/IMG_9502.jpeg", "-DateTimeOriginal=2021:09:09 11:11:11")
    vid(f"{lib}/h/IMG_9502.mp4", dur=3)
    # Takeout jsons 1 h apart (E1b misses by far) + short video: E1c pairs
    jpg(f"{lib}/k/IMG_9600.jpg")
    json.dump({"photoTakenTime": {"timestamp": "1500000000"}},
              open(f"{lib}/k/IMG_9600.jpg.supplemental-metadata.json", "w"))
    vid(f"{lib}/k/IMG_9600.mp4", dur=3)
    json.dump({"photoTakenTime": {"timestamp": "1500003600"}},
              open(f"{lib}/k/IMG_9600.mp4.supplemental-metadata.json", "w"))

    plan, _ = run_scan(lib, dest, f"{w}/hplan")
    m = {_rel(o["src"], lib): _rel(o["dst"], dest) for o in plan["operations"]}
    units = [sorted(_rel(p, lib) for p in g["members"] + g.get("edited", [])) for g in plan["groups"]]

    def unit_of(rel):
        return next((u for u in units if rel in u), None)

    def same_base(a, b):
        return os.path.splitext(m.get(a, ""))[0] == os.path.splitext(m.get(b, ""))[0] != ""

    r["G4 short motion without Live ID -> 1 unit, same final name"] = (
        unit_of("h/IMG_9500.jpg") == ["h/IMG_9500.jpg", "h/IMG_9500.mp4"]
        and m.get("h/IMG_9500.jpg") == "2021/2021-09-09_090909.jpg"
        and same_base("h/IMG_9500.jpg", "h/IMG_9500.mp4"))
    r["G4 long video same stem -> 2 units"] = (
        unit_of("h/IMG_9501.jpg") == ["h/IMG_9501.jpg"]
        and unit_of("h/IMG_9501.mp4") == ["h/IMG_9501.mp4"]
        and m.get("h/IMG_9501.mp4") == "_revisar/IMG_9501.mp4")
    r["G4 two stills + one short video -> all separate"] = all(
        unit_of(f"h/{n}") == [f"h/{n}"] for n in ("IMG_9502.JPG", "IMG_9502.jpeg", "IMG_9502.mp4"))
    r["G4 Takeout jsons 1 h apart + short video -> 1 unit, same final name"] = (
        unit_of("k/IMG_9600.jpg") == ["k/IMG_9600.jpg", "k/IMG_9600.mp4"]
        and same_base("k/IMG_9600.jpg", "k/IMG_9600.mp4"))
    return r


def o08_unit_tests():
    """O08: scan performance - set membership instead of quadratic list scans.

    review_csv_rows: 60k groups must select the review.csv rows in < 2 s
    (the old `g not in review` compared dicts, O(planned x review)).
    partition_by_freshness: 20k young files must split waiting/ready in < 2 s.
    Both are checked byte-identical against the naive selection on a sample.
    """
    import time as _time
    sys.path.insert(0, SCRIPTS)
    import scan as _scan
    r = {}
    rows_fn = getattr(_scan, "review_csv_rows", None)
    part_fn = getattr(_scan, "partition_by_freshness", None)
    r["O08 review_csv_rows helper exists (set-based, not quadratic)"] = callable(rows_fn)
    r["O08 partition_by_freshness helper exists (set-based)"] = callable(part_fn)
    if not callable(rows_fn) or not callable(part_fn):
        return r  # old code: nothing below can pass
    inv = _scan.ml.WA_INVENTED_FLAG

    def fake_group(i, flags=(), n_members=1):
        members = [f"/lib/g/img_{i:05d}_{j}.jpg" for j in range(n_members)]
        return {"main": members[0], "members": members, "edited": [], "sidecars": [],
                "takeouts": {}, "dir": "/lib/g",
                "date": {"flags": list(flags), "status": "ok", "datetime": None,
                         "source": "filename", "confidence": "low", "candidates": [],
                         "floor_year": ""}}

    # correctness on a sample: identical rows (order + membership) to the naive scan
    small = [fake_group(i, ["tz conflict"] if i % 7 == 0 else [inv] if i % 13 == 0 else [])
             for i in range(300)]
    small_review = small[::11]
    ref = small_review + [g for g in small if g not in small_review
                          and [f for f in g["date"]["flags"] if f != inv]]
    got = rows_fn(small, small_review)
    r["O08 review rows match the naive selection (order + membership)"] = (
        [g["main"] for g in got] == [g["main"] for g in ref])
    fresh_small = {os.path.abspath(f"/lib/g/img_{i:05d}_0.jpg") for i in range(0, 300, 3)}
    wref = [g for g in small
            if fresh_small & {os.path.abspath(p) for p in _scan.ml.unit_files(g)}]
    rref = [g for g in small
            if not (fresh_small & {os.path.abspath(p) for p in _scan.ml.unit_files(g)})]
    wgot, rgot = part_fn(small, fresh_small)
    r["O08 waiting/ready split matches the naive filter"] = (
        [g["main"] for g in wgot] == [g["main"] for g in wref]
        and [g["main"] for g in rgot] == [g["main"] for g in rref])
    # member paths are normalised like the scan's abspath sets (symlinked
    # mounts, `..` segments): fail-before, the old helper intersected the raw
    # member paths and missed the unit, so nothing waited.
    odd = [fake_group(i, n_members=1) for i in range(3)]
    for g in odd:
        g["members"] = [g["members"][0].replace("/lib/g/", "/lib/g/../g/")]
    fresh_abs = {os.path.abspath(f"/lib/g/img_{i:05d}_0.jpg") for i in range(2)}
    wgot2, rgot2 = part_fn(odd, fresh_abs)
    r["O08 partition_by_freshness normalises member paths (abspath)"] = (
        [g["main"] for g in wgot2] == [f"/lib/g/img_{i:05d}_0.jpg" for i in range(2)]
        and [g["main"] for g in rgot2] == ["/lib/g/img_00002_0.jpg"])

    # timing on synthetic scale (idle run; exiftool-free, fabricated units)
    planned = [fake_group(i, ["tz conflict"] if i % 7 == 0 else [inv] if i % 13 == 0 else [],
                          n_members=2 if i % 5 == 0 else 1)
               for i in range(60000)]
    review = planned[::11]
    t0 = _time.perf_counter()
    rows = rows_fn(planned, review)
    dt = _time.perf_counter() - t0
    print(f"      O08 timing: review_csv_rows(60k groups) = {dt:.3f} s, rows={len(rows)}")
    review_ids = {id(g) for g in review}
    expect = len(review) + sum(1 for g in planned if id(g) not in review_ids
                               and [f for f in g["date"]["flags"] if f != inv])
    r[f"O08 60k groups review phase < 2 s ({dt:.2f} s), rows identical ({len(rows)})"] = (
        dt < 2.0 and len(rows) == expect
        and all(rows[i] is review[i] for i in range(len(review))))
    groups = [fake_group(i, n_members=2) for i in range(25000)]
    fresh = {os.path.abspath(f"/lib/g/img_{i:05d}_{i % 2}.jpg") for i in range(20000)}
    t0 = _time.perf_counter()
    waiting, ready = part_fn(groups, fresh)
    dt2 = _time.perf_counter() - t0
    print(f"      O08 timing: partition_by_freshness(20k young files) = {dt2:.3f} s, "
          f"waiting={len(waiting)}")
    r[f"O08 20k young files waiting phase < 2 s ({dt2:.2f} s)"] = (
        dt2 < 2.0 and len(waiting) == 20000 and len(ready) == 5000
        and all(fresh & {os.path.abspath(p) for p in _scan.ml.unit_files(g)}
                for g in waiting)
        and not any(fresh & {os.path.abspath(p) for p in _scan.ml.unit_files(g)}
                    for g in ready))
    return r


def o08_summary_tests(w):
    """O08: summary.txt carries counts + category, never input filenames
    (it is pasted into PRs; the affected files stay in plan.json/plan.csv)."""
    r = {}
    lib, dest = f"{w}/libO08", f"{w}/destO08"
    for t in ("t1", "t2", "t3"):
        jpg(f"{lib}/{t}/o08covered.jpg")
        json.dump({"photoTakenTime": {"timestamp": "1600000000"}},
                  open(f"{lib}/{t}/o08covered.jpg.supplemental-metadata.json", "w"))
    for t in ("t1", "t2"):  # t3 fully covered: old code counted it as affected, new code must not
        jpg(f"{lib}/{t}/o08exposed.jpg")
    run_scan(lib, dest, f"{w}/planO08")
    summ = open(f"{w}/planO08/summary.txt").read()
    r["O08 WARNING counts missing Takeout json"] = (
        "WARNING" in summ and "2 file(s)" in summ and "extract ALL Takeout zip parts" in summ)
    r["O08 WARNING folder count covers only folders with json-less files"] = (
        "(2 folder(s) affected)" in summ)
    r["O08 summary.txt holds no input filename"] = (
        "o08exposed" not in summ and "o08covered" not in summ)
    plan, out = run_scan(lib, dest, f"{w}/planO08keep", ["--layout", "keep"])
    summk = open(f"{w}/planO08keep/summary.txt").read()
    r["O08 keep layout prints target-folder count, not album names"] = (
        "target folders: 4 (see plan.csv)" in summk
        and "o08exposed" not in summk and "t1" not in summk.split("target folders:")[1])
    return r


def takeout_parts_tests(w):
    """O02: real Takeout exports split across `Takeout *` part folders.
    JSON / Live partner found in the OTHER part by export root + album path
    (two exports with the same album name never match); ambiguous candidates
    (json in two parts, two photos for one json, json ambiguous at home) attach
    to nobody and are counted; across parts only exact own-name json forms
    travel; every scanned file appears exactly once; an undated `-edited` copy
    suggests the original's date; `metadados.json` is not an orphan sidecar;
    XMP without media is warned; summary WARNING lines never print real
    filenames; locale (pt-BR/en Moments) folder names are only weak evidence."""
    r = {}
    lib, dest = f"{w}/tklib", f"{w}/tkdest"
    A = f"{lib}/parts/Takeout/Google Fotos/AlbumA"
    B = f"{lib}/parts/Takeout (1)/Google Fotos/AlbumA"
    C = f"{lib}/parts/Takeout/Google Fotos/AlbumB"
    D = f"{lib}/parts/Takeout (2)/Google Fotos/AlbumB"
    E = f"{lib}/parts/Takeout/Google Fotos/AlbumC"
    F = f"{lib}/parts/Takeout (1)/Google Fotos/AlbumC"
    for d in (A, B, C, D, E, F):
        os.makedirs(d, exist_ok=True)
    # media in one part, its Takeout json in the sibling part (wall clock as UTC)
    jpg(f"{A}/IMG_A.jpg")
    exif(f"{A}/IMG_A.jpg", "-DateTimeOriginal=2020:01:02 03:04:05")
    json.dump({"photoTakenTime": {"timestamp": _ts("2020-01-02 03:04:05")}},
              open(f"{B}/IMG_A.jpg.json", "w"))
    open(f"{A}/metadados.json", "w").write('{"title": "AlbumA"}')
    open(f"{C}/metadata.json", "w").write('{"title": "AlbumB"}')
    xmp_sidecar(f"{B}/stray.xmp", "2020-01-01T00:00:00-03:00")  # names no media file
    jpg(f"{A}/lonely.jpg")
    exif(f"{A}/lonely.jpg", "-DateTimeOriginal=2019:02:02 02:02:02")
    # Live Photo split across parts: still here, short motion part there
    jpg(f"{C}/IMG_B.jpg")
    exif(f"{C}/IMG_B.jpg", "-DateTimeOriginal=2021:06:06 06:06:06")
    vid(f"{D}/IMG_B.mp4")
    # edited copy in the sibling part: joins the original, dated by the original only
    jpg(f"{E}/IMG_C.jpg")
    exif(f"{E}/IMG_C.jpg", "-DateTimeOriginal=2021:05:05 05:05:05")
    jpg(f"{F}/IMG_C-edited.jpg", "yellow")
    exif(f"{F}/IMG_C-edited.jpg", "-DateTimeOriginal=2021:05:05 05:05:05")
    jpg(f"{E}/IMG_D.jpg")
    exif(f"{E}/IMG_D.jpg", "-DateTimeOriginal=2022:07:07 07:07:07")
    jpg(f"{F}/IMG_D-editado.jpg", "yellow")
    exif(f"{F}/IMG_D-editado.jpg", "-DateTimeOriginal=2022:07:07 07:07:07")
    # space counter: `-editada (1)` is the edited copy of an `X (1)` original
    S = f"{lib}/same"
    jpg(f"{S}/IMG_E (1).jpg")
    exif(f"{S}/IMG_E (1).jpg", "-DateTimeOriginal=2022:08:08 08:08:08")
    jpg(f"{S}/IMG_E-editada (1).jpg", "yellow")
    exif(f"{S}/IMG_E-editada (1).jpg", "-DateTimeOriginal=2022:08:08 08:08:08")
    # B1/B2: a SECOND export (accB) with Google's default album name - its json and
    # its motion part must never attach to the other export's (accA) files, while
    # the json still matches the photo of its OWN export in the sibling part
    A1 = f"{lib}/accA/Takeout/Google Fotos/Photos from 2019"
    B1 = f"{lib}/accB/Takeout/Google Fotos/Photos from 2019"
    B1b = f"{lib}/accB/Takeout (1)/Google Fotos/Photos from 2019"
    for d in (A1, B1, B1b):
        os.makedirs(d, exist_ok=True)
    jpg(f"{A1}/IMG_0001.jpg")
    jpg(f"{B1}/IMG_0001.jpg")
    json.dump({"photoTakenTime": {"timestamp": _ts("2019-03-03 09:00:00")}},
              open(f"{B1b}/IMG_0001.jpg.json", "w"))
    jpg(f"{A1}/IMG_0002.jpg")
    vid(f"{B1b}/IMG_0002.mp4")
    # B3: one photo with its json in TWO sibling parts -> ambiguous, attaches to neither
    ONE, ONE1, ONE2 = (f"{lib}/one/Takeout/Google Fotos/Alb",
                       f"{lib}/one/Takeout (1)/Google Fotos/Alb",
                       f"{lib}/one/Takeout (2)/Google Fotos/Alb")
    for d in (ONE, ONE1, ONE2):
        os.makedirs(d, exist_ok=True)
    jpg(f"{ONE}/IMG_X.jpg")
    json.dump({"photoTakenTime": {"timestamp": _ts("2018-05-05 05:05:05")}},
              open(f"{ONE1}/IMG_X.jpg.json", "w"))
    json.dump({"photoTakenTime": {"timestamp": _ts("2017-04-04 04:04:04")}},
              open(f"{ONE2}/IMG_X.jpg.json", "w"))
    # B3b: two photos in different parts racing for ONE json -> attaches to neither
    MC, MC1, MC2 = (f"{lib}/mc/Takeout/Alb", f"{lib}/mc/Takeout (1)/Alb",
                    f"{lib}/mc/Takeout (2)/Alb")
    for d in (MC, MC1, MC2):
        os.makedirs(d, exist_ok=True)
    jpg(f"{MC}/IMG_W.jpg")
    jpg(f"{MC1}/IMG_W.jpg")
    json.dump({"photoTakenTime": {"timestamp": _ts("2016-06-06 06:06:06")}},
              open(f"{MC2}/IMG_W.jpg.json", "w"))
    # B4/B5: a json ambiguous in its own folder (claimed by the .jpg AND the .mp4
    # via the stem.json form) is never re-claimed across parts - and across parts
    # only exact own-name forms travel, never the stem.json heuristic
    TW, TW1 = f"{lib}/two/Takeout/Google Fotos/Alb", f"{lib}/two/Takeout (1)/Google Fotos/Alb"
    for d in (TW, TW1):
        os.makedirs(d, exist_ok=True)
    jpg(f"{TW1}/IMG_Y.jpg")
    vid(f"{TW1}/IMG_Y.mp4", dur=6)
    json.dump({"photoTakenTime": {"timestamp": _ts("2016-06-06 06:06:06")}},
              open(f"{TW1}/IMG_Y.json", "w"))
    jpg(f"{TW}/IMG_Y.png")
    # the exact supplemental-metadata.json form still travels across parts
    SUP, SUP1 = f"{lib}/sup/Takeout/Google Fotos/Alb", f"{lib}/sup/Takeout (1)/Google Fotos/Alb"
    for d in (SUP, SUP1):
        os.makedirs(d, exist_ok=True)
    jpg(f"{SUP}/IMG_S.jpg")
    json.dump({"photoTakenTime": {"timestamp": _ts("2020-04-04 04:04:04")}},
              open(f"{SUP1}/IMG_S.jpg.supplemental-metadata.json", "w"))
    # undated -edited copy (sibling part): stays separate, suggests the original's date
    ED, ED1 = f"{lib}/ed/Takeout/Google Fotos/Alb", f"{lib}/ed/Takeout (1)/Google Fotos/Alb"
    for d in (ED, ED1):
        os.makedirs(d, exist_ok=True)
    jpg(f"{ED}/IMG_P.jpg")
    exif(f"{ED}/IMG_P.jpg", "-DateTimeOriginal=2021:09:09 09:09:09")
    jpg(f"{ED1}/IMG_P-edited.jpg")
    # locale folder names: pt-BR and en Moments styles
    jpg(f"{lib}/loc/Viagem Lisboa, 3 de junho de 2015/F.jpg")
    exif(f"{lib}/loc/Viagem Lisboa, 3 de junho de 2015/F.jpg",
         "-DateTimeOriginal=2020:06:06 06:06:06")
    jpg(f"{lib}/loc2/May 9, 2013/G.jpg")
    # pt-BR locale folder WITHOUT exif: the folder date is weak evidence only
    jpg(f"{lib}/loc3/Viagem Olinda, 7 de abril de 2018/H.jpg")

    plan, out = run_scan(lib, dest, f"{w}/tkplan")
    m = {_rel(o["src"], lib): _rel(o["dst"], dest)
         for o in plan["operations"]}
    units = [sorted(_rel(p, lib) for p in g["members"] + g.get("edited", []))
             for g in plan["groups"]]
    ign = {_rel(i["path"], lib): i["reason"] for i in plan["ignored"]}
    groups = {_rel(g["main"], lib): g for g in plan["groups"]}
    rev = {_rel(row["path"], lib): row
           for row in csv.DictReader(open(f"{w}/tkplan/review.csv"))}
    warns = [ln for ln in out.splitlines() if ln.startswith("WARNING")]
    names = ("IMG_A.jpg", "IMG_A.jpg.json", "metadados.json", "metadata.json", "stray.xmp",
             "lonely.jpg", "IMG_B.jpg", "IMG_B.mp4", "IMG_C-edited.jpg",
             "IMG_D-editado.jpg", "IMG_E-editada (1).jpg", "IMG_0001.jpg",
             "IMG_0001.jpg.json", "IMG_0002.jpg", "IMG_0002.mp4", "IMG_X.jpg",
             "IMG_X.jpg.json", "IMG_W.jpg", "IMG_W.jpg.json", "IMG_Y.jpg", "IMG_Y.mp4",
             "IMG_Y.json", "IMG_Y.png", "IMG_S.jpg", "IMG_S.jpg.supplemental-metadata.json",
             "IMG_P.jpg", "IMG_P-edited.jpg", "H.jpg", "Photos from 2019")

    def unit_of(rel):
        return next((u for u in units if rel in u), None)

    def same_base(a, b):
        return os.path.splitext(m.get(a, ""))[0] == os.path.splitext(m.get(b, ""))[0] != ""

    gA = groups.get("parts/Takeout/Google Fotos/AlbumA/IMG_A.jpg", {})
    r["O02 json in the sibling part is matched by album path"] = (
        "Takeout (1)" in (gA.get("takeout") or "")
        and m.get("parts/Takeout (1)/Google Fotos/AlbumA/IMG_A.jpg.json")
        == "2020/2020-01-02_030405.jpg.json"
        and m.get("parts/Takeout/Google Fotos/AlbumA/IMG_A.jpg")
        == "2020/2020-01-02_030405.jpg")
    r["O02 Live partner in the sibling part -> 1 unit, same final name"] = (
        unit_of("parts/Takeout/Google Fotos/AlbumB/IMG_B.jpg")
        == unit_of("parts/Takeout (2)/Google Fotos/AlbumB/IMG_B.mp4")
        and same_base("parts/Takeout/Google Fotos/AlbumB/IMG_B.jpg",
                      "parts/Takeout (2)/Google Fotos/AlbumB/IMG_B.mp4"))
    gC = groups.get("parts/Takeout/Google Fotos/AlbumC/IMG_C.jpg", {})
    r["O02 -edited copy in the sibling part joins, dated by the original only"] = (
        unit_of("parts/Takeout (1)/Google Fotos/AlbumC/IMG_C-edited.jpg")
        == sorted(["parts/Takeout/Google Fotos/AlbumC/IMG_C.jpg",
                   "parts/Takeout (1)/Google Fotos/AlbumC/IMG_C-edited.jpg"])
        and m.get("parts/Takeout (1)/Google Fotos/AlbumC/IMG_C-edited.jpg")
        == "2021/2021-05-05_050505_edit.jpg"
        and str(gC.get("date", {}).get("datetime")) == "2021-05-05 05:05:05")
    gD = groups.get("parts/Takeout/Google Fotos/AlbumC/IMG_D.jpg", {})
    r["O02 -editado copy in the sibling part joins, dated by the original only"] = (
        unit_of("parts/Takeout (1)/Google Fotos/AlbumC/IMG_D-editado.jpg")
        == sorted(["parts/Takeout/Google Fotos/AlbumC/IMG_D.jpg",
                   "parts/Takeout (1)/Google Fotos/AlbumC/IMG_D-editado.jpg"])
        and m.get("parts/Takeout (1)/Google Fotos/AlbumC/IMG_D-editado.jpg")
        == "2022/2022-07-07_070707_edit.jpg"
        and str(gD.get("date", {}).get("datetime")) == "2022-07-07 07:07:07")
    r["O02 -editada (1) copy (space counter) joins its (1) original"] = (
        unit_of("same/IMG_E-editada (1).jpg")
        == sorted(["same/IMG_E (1).jpg", "same/IMG_E-editada (1).jpg"])
        and m.get("same/IMG_E-editada (1).jpg") == "2022/2022-08-08_080808_edit.jpg")
    r["O02 album metadados.json is not an orphan sidecar"] = (
        "album metadata" in ign.get("parts/Takeout/Google Fotos/AlbumA/metadados.json", "")
        and "orphan sidecar" not in ign.get("parts/Takeout/Google Fotos/AlbumA/metadados.json", "")
        and "album metadata" in ign.get("parts/Takeout/Google Fotos/AlbumB/metadata.json", ""))
    r["O02 XMP without media is warned (counts), file stays in ignored"] = (
        "orphan sidecar" in ign.get("parts/Takeout (1)/Google Fotos/AlbumA/stray.xmp", "")
        and any("XMP/AAE" in ln for ln in warns)
        and not any("stray.xmp" in ln for ln in warns))
    r["O02 missing json warns with counts (L12 text kept)"] = (
        "extract ALL Takeout zip parts" in out
        and m.get("parts/Takeout/Google Fotos/AlbumA/lonely.jpg")
        == "2019/2019-02-02_020202.jpg")
    r["O02 WARNING lines never print real filenames"] = (
        bool(warns) and not any("(e.g." in ln for ln in warns)
        and not any(nm in ln for ln in warns for nm in names))
    r["O02 sibling-part matches are counted in the summary"] = (
        "Takeout sibling parts matched by album path: 3 json(s), 1 Live partner(s), "
        "2 edited file(s) joined with the original" in out)
    gA1 = groups.get("accA/Takeout/Google Fotos/Photos from 2019/IMG_0001.jpg", {})
    gB1 = groups.get("accB/Takeout/Google Fotos/Photos from 2019/IMG_0001.jpg", {})
    r["O02 json from ANOTHER export never attaches (B1)"] = (
        not gA1.get("takeout")
        and "accA/Takeout/Google Fotos/Photos from 2019/IMG_0001.jpg" in rev
        and str(gB1.get("date", {}).get("datetime")) == "2019-03-03 06:00:00"
        and "Takeout (1)" in (gB1.get("takeout") or "")
        and m.get("accB/Takeout/Google Fotos/Photos from 2019/IMG_0001.jpg")
        == "2019/2019-03-03_060000.jpg")
    r["O02 Live partner from ANOTHER export never merges (B2)"] = (
        unit_of("accA/Takeout/Google Fotos/Photos from 2019/IMG_0002.jpg")
        != unit_of("accB/Takeout (1)/Google Fotos/Photos from 2019/IMG_0002.mp4"))
    gX = groups.get("one/Takeout/Google Fotos/Alb/IMG_X.jpg", {})
    r["O02 json in TWO sibling parts attaches to neither (B3)"] = (
        not gX.get("takeout")
        and "one/Takeout/Google Fotos/Alb/IMG_X.jpg" in rev
        and "orphan sidecar" in ign.get("one/Takeout (1)/Google Fotos/Alb/IMG_X.jpg.json", "")
        and "orphan sidecar" in ign.get("one/Takeout (2)/Google Fotos/Alb/IMG_X.jpg.json", ""))
    r["O02 two photos racing for ONE json attach to neither (B3)"] = (
        not groups.get("mc/Takeout/Alb/IMG_W.jpg", {}).get("takeout")
        and not groups.get("mc/Takeout (1)/Alb/IMG_W.jpg", {}).get("takeout")
        and "orphan sidecar" in ign.get("mc/Takeout (2)/Alb/IMG_W.jpg.json", ""))
    r["O02 ambiguous cross-part matches are counted, never named (B3)"] = (
        "Takeout sibling parts ambiguous: 3 file(s) with several candidates left "
        "unmatched (counts only)" in out
        and not any(nm in ln for ln in out.splitlines() if "mbiguous" in ln for nm in names))
    gY = groups.get("two/Takeout/Google Fotos/Alb/IMG_Y.png", {})
    r["O02 json ambiguous at home is never re-claimed across parts (B4/B5)"] = (
        not gY.get("takeout")
        and ign.get("two/Takeout (1)/Google Fotos/Alb/IMG_Y.json", "")
        == "ambiguous Takeout json: several files claim it - attach it by hand"
        and not any(o["src"].endswith("two/Takeout (1)/Google Fotos/Alb/IMG_Y.json")
                    for o in plan["operations"]))
    gS = groups.get("sup/Takeout/Google Fotos/Alb/IMG_S.jpg", {})
    r["O02 exact supplemental-metadata.json still travels across parts"] = (
        "Takeout (1)" in (gS.get("takeout") or "")
        and str(gS.get("date", {}).get("datetime")) == "2020-04-04 01:04:04"
        and m.get("sup/Takeout/Google Fotos/Alb/IMG_S.jpg") == "2020/2020-04-04_010404.jpg")
    allp = [os.path.relpath(o["src"], lib) for o in plan["operations"]] + \
        [os.path.relpath(i["path"], lib) for i in plan["ignored"]]
    r["O02 every scanned file appears exactly once in the plan"] = (
        len(allp) == len(set(allp)) and sorted(allp) == sorted(tree(lib)))
    rP = rev.get("ed/Takeout (1)/Google Fotos/Alb/IMG_P-edited.jpg", {})
    r["O02 undated -edited copy suggests the original's date"] = (
        rP.get("best_guess") == "2021-09-09 09:09:09"
        and rP.get("best_source") == "original of edited copy (suggestion)"
        and unit_of("ed/Takeout (1)/Google Fotos/Alb/IMG_P-edited.jpg")
        != unit_of("ed/Takeout/Google Fotos/Alb/IMG_P.jpg"))
    dF = groups.get("loc/Viagem Lisboa, 3 de junho de 2015/F.jpg", {}).get("date", {})
    r["O02 locale folder never overrides real evidence (pt-BR Moments)"] = (
        m.get("loc/Viagem Lisboa, 3 de junho de 2015/F.jpg") == "2020/2020-06-06_060606.jpg"
        and dF.get("source") == "EXIF DateTimeOriginal"
        and not any("folder" in f for f in dF.get("flags", [])))
    dG = groups.get("loc2/May 9, 2013/G.jpg", {}).get("date", {})
    r["O02 locale folder is only weak evidence (en Moments, date-only)"] = (
        m.get("loc2/May 9, 2013/G.jpg") == "_revisar/G.jpg"
        and dG.get("source") == "folder name" and dG.get("status") == "low-confidence"
        and rev.get("loc2/May 9, 2013/G.jpg", {}).get("best_guess") == "2013-05-09 00:00:00")
    dH = groups.get("loc3/Viagem Olinda, 7 de abril de 2018/H.jpg", {}).get("date", {})
    r["O02 pt-BR locale folder without EXIF is only weak evidence"] = (
        m.get("loc3/Viagem Olinda, 7 de abril de 2018/H.jpg") == "_revisar/H.jpg"
        and dH.get("source") == "folder name" and dH.get("status") == "low-confidence"
        and rev.get("loc3/Viagem Olinda, 7 de abril de 2018/H.jpg", {}).get("best_guess")
        == "2018-04-07 00:00:00")
    return r


def o17_takeout_n_tests(w):
    """O17: macOS Archive Utility parts `Takeout`, `Takeout 2` / `Takeout 3`
    match by album path (both directions); `Takeout 10` / `Takeout 999`
    match but `Takeout 1000` (user folder) never does; Live partners and
    `-edited` copies join across `Takeout 2` / `Takeout 3`; a `Takeout*`
    folder itself (no service child) never matches (P4, both directions);
    the no-json WARNING tells users to extract parts beside each other."""
    r = {}
    lib, dest = f"{w}/o17lib", f"{w}/o17dest"

    def wj(path, obj):
        with open(path, "w") as f:
            json.dump(obj, f)

    A = f"{lib}/parts/Takeout 2/Google Fotos/AlbumN"
    B = f"{lib}/parts/Takeout 3/Google Fotos/AlbumN"
    T0 = f"{lib}/parts/Takeout/Google Fotos/AlbumN"
    for d in (A, B, T0):
        os.makedirs(d, exist_ok=True)
    # media in Takeout 2, its Takeout json in the sibling Takeout 3 (wall clock as UTC)
    jpg(f"{A}/IMG_N.jpg")
    exif(f"{A}/IMG_N.jpg", "-DateTimeOriginal=2020:01:02 03:04:05")
    wj(f"{B}/IMG_N.jpg.json", {"photoTakenTime": {"timestamp": _ts("2020-01-02 03:04:05")}})
    # unnumbered part 1 (`Takeout`, as macOS names the first archive) <-> `Takeout 2`
    jpg(f"{T0}/IMG_T.jpg")
    exif(f"{T0}/IMG_T.jpg", "-DateTimeOriginal=2020:01:03 03:04:05")
    wj(f"{A}/IMG_T.jpg.json", {"photoTakenTime": {"timestamp": _ts("2020-01-03 03:04:05")}})
    jpg(f"{A}/IMG_T2.jpg")
    exif(f"{A}/IMG_T2.jpg", "-DateTimeOriginal=2020:01:04 03:04:05")
    wj(f"{T0}/IMG_T2.jpg.json", {"photoTakenTime": {"timestamp": _ts("2020-01-04 03:04:05")}})
    # Live still in Takeout 2, short motion part in Takeout 3 (same pattern as O02 C/D)
    jpg(f"{A}/IMG_L.jpg")
    exif(f"{A}/IMG_L.jpg", "-DateTimeOriginal=2021:06:06 06:06:06")
    vid(f"{B}/IMG_L.mp4")
    # -edited copy in the sibling part: joins the original, dated by the original only
    jpg(f"{A}/IMG_E.jpg")
    exif(f"{A}/IMG_E.jpg", "-DateTimeOriginal=2021:05:05 05:05:05")
    jpg(f"{B}/IMG_E-edited.jpg", "yellow")
    exif(f"{B}/IMG_E-edited.jpg", "-DateTimeOriginal=2021:05:05 05:05:05")
    # user folder Takeout 2019: same album name, must never match the real part
    U = f"{lib}/parts/Takeout 2019/Google Fotos/AlbumN"
    os.makedirs(U, exist_ok=True)
    jpg(f"{U}/IMG_U.jpg")
    exif(f"{U}/IMG_U.jpg", "-DateTimeOriginal=2021:02:03 04:05:06")
    wj(f"{A}/IMG_U.jpg.json", {"photoTakenTime": {"timestamp": _ts("2021-02-03 04:05:06")}})
    # ... and the reverse direction: media in the real part, json in the user folder
    jpg(f"{A}/IMG_V.jpg")
    exif(f"{A}/IMG_V.jpg", "-DateTimeOriginal=2023:04:05 06:07:08")
    wj(f"{U}/IMG_V.jpg.json", {"photoTakenTime": {"timestamp": _ts("2023-04-05 06:07:08")}})
    # 2-3 digit parts match; a 4-digit `Takeout 1000` is a user folder, never a part
    D10 = f"{lib}/bnd/Takeout 10/Google Fotos/AlbumB"
    D999 = f"{lib}/bnd/Takeout 999/Google Fotos/AlbumB"
    D1000 = f"{lib}/bnd/Takeout 1000/Google Fotos/AlbumB"
    for d in (D10, D999, D1000):
        os.makedirs(d, exist_ok=True)
    jpg(f"{D10}/IMG_B.jpg")
    exif(f"{D10}/IMG_B.jpg", "-DateTimeOriginal=2022:01:02 03:04:05")
    wj(f"{D999}/IMG_B.jpg.json", {"photoTakenTime": {"timestamp": _ts("2022-01-02 03:04:05")}})
    jpg(f"{D10}/IMG_C.jpg")
    exif(f"{D10}/IMG_C.jpg", "-DateTimeOriginal=2022:02:03 04:05:06")
    wj(f"{D1000}/IMG_C.jpg.json", {"photoTakenTime": {"timestamp": _ts("2022-02-03 04:05:06")}})
    jpg(f"{D1000}/IMG_D.jpg")
    exif(f"{D1000}/IMG_D.jpg", "-DateTimeOriginal=2022:04:05 06:07:08")
    wj(f"{D10}/IMG_D.jpg.json", {"photoTakenTime": {"timestamp": _ts("2022-04-05 06:07:08")}})
    # Takeout* folder itself (no service child below it): never a part, both directions
    S2 = f"{lib}/loose/Takeout 2"
    S3 = f"{lib}/loose/Takeout 3"
    for d in (S2, S3):
        os.makedirs(d, exist_ok=True)
    jpg(f"{S2}/IMG_Q.jpg")
    exif(f"{S2}/IMG_Q.jpg", "-DateTimeOriginal=2022:03:04 05:06:07")
    wj(f"{S3}/IMG_Q.jpg.json", {"photoTakenTime": {"timestamp": _ts("2022-03-04 05:06:07")}})
    jpg(f"{S3}/IMG_R.jpg")
    exif(f"{S3}/IMG_R.jpg", "-DateTimeOriginal=2022:05:06 07:08:09")
    wj(f"{S2}/IMG_R.jpg.json", {"photoTakenTime": {"timestamp": _ts("2022-05-06 07:08:09")}})
    # one file with no json anywhere in a Takeout tree triggers the WARNING below
    jpg(f"{A}/IMG_W.jpg")
    exif(f"{A}/IMG_W.jpg", "-DateTimeOriginal=2024:06:07 08:09:10")

    plan, out = run_scan(lib, dest, f"{w}/o17plan")
    groups = {_rel(g["main"], lib): g for g in plan["groups"]}
    m = {_rel(o["src"], lib): _rel(o["dst"], dest)
         for o in plan["operations"]}
    units = [sorted(_rel(p, lib) for p in g["members"] + g.get("edited", []))
             for g in plan["groups"]]

    def unit_of(rel):
        return next((u for u in units if rel in u), None)

    gN = groups.get("parts/Takeout 2/Google Fotos/AlbumN/IMG_N.jpg", {})
    r["O17 Takeout 2/3 siblings with a service child match"] = (
        "Takeout 3" in (gN.get("takeout") or "")
        and m.get("parts/Takeout 2/Google Fotos/AlbumN/IMG_N.jpg")
        == "2020/2020-01-02_030405.jpg"
        and m.get("parts/Takeout 3/Google Fotos/AlbumN/IMG_N.jpg.json")
        == "2020/2020-01-02_030405.jpg.json")
    gT = groups.get("parts/Takeout/Google Fotos/AlbumN/IMG_T.jpg", {})
    gT2 = groups.get("parts/Takeout 2/Google Fotos/AlbumN/IMG_T2.jpg", {})
    r["O17 unnumbered Takeout (part 1) matches Takeout 2, both directions"] = (
        "Takeout 2" in (gT.get("takeout") or "")
        and m.get("parts/Takeout/Google Fotos/AlbumN/IMG_T.jpg")
        == "2020/2020-01-03_030405.jpg"
        and "Takeout" in (gT2.get("takeout") or "")
        and m.get("parts/Takeout/Google Fotos/AlbumN/IMG_T2.jpg.json")
        == "2020/2020-01-04_030405.jpg.json")
    gB = groups.get("bnd/Takeout 10/Google Fotos/AlbumB/IMG_B.jpg", {})
    gC = groups.get("bnd/Takeout 10/Google Fotos/AlbumB/IMG_C.jpg", {})
    gD = groups.get("bnd/Takeout 1000/Google Fotos/AlbumB/IMG_D.jpg", {})
    r["O17 Takeout 10/999 match; Takeout 1000 never a part"] = (
        "Takeout 999" in (gB.get("takeout") or "")
        and m.get("bnd/Takeout 999/Google Fotos/AlbumB/IMG_B.jpg.json")
        == "2022/2022-01-02_030405.jpg.json"
        and not gC.get("takeout")
        and m.get("bnd/Takeout 10/Google Fotos/AlbumB/IMG_C.jpg")
        == "2022/2022-02-03_040506.jpg"
        and not gD.get("takeout")
        and m.get("bnd/Takeout 1000/Google Fotos/AlbumB/IMG_D.jpg")
        == "2022/2022-04-05_060708.jpg")
    r["O17 Live partner across Takeout 2/3 joins into 1 unit"] = (
        unit_of("parts/Takeout 2/Google Fotos/AlbumN/IMG_L.jpg")
        == unit_of("parts/Takeout 3/Google Fotos/AlbumN/IMG_L.mp4")
        and os.path.splitext(m.get("parts/Takeout 2/Google Fotos/AlbumN/IMG_L.jpg", ""))[0]
        == os.path.splitext(m.get("parts/Takeout 3/Google Fotos/AlbumN/IMG_L.mp4", ""))[0] != "")
    gE = groups.get("parts/Takeout 2/Google Fotos/AlbumN/IMG_E.jpg", {})
    r["O17 -edited copy across Takeout 2/3 joins, dated by the original"] = (
        unit_of("parts/Takeout 3/Google Fotos/AlbumN/IMG_E-edited.jpg")
        == sorted(["parts/Takeout 2/Google Fotos/AlbumN/IMG_E.jpg",
                   "parts/Takeout 3/Google Fotos/AlbumN/IMG_E-edited.jpg"])
        and m.get("parts/Takeout 3/Google Fotos/AlbumN/IMG_E-edited.jpg")
        == "2021/2021-05-05_050505_edit.jpg"
        and str(gE.get("date", {}).get("datetime")) == "2021-05-05 05:05:05")
    gU = groups.get("parts/Takeout 2019/Google Fotos/AlbumN/IMG_U.jpg", {})
    gV = groups.get("parts/Takeout 2/Google Fotos/AlbumN/IMG_V.jpg", {})
    r["O17 Takeout 2019 user folder never matches (P4, both directions)"] = (
        not gU.get("takeout")
        and m.get("parts/Takeout 2019/Google Fotos/AlbumN/IMG_U.jpg")
        == "2021/2021-02-03_040506.jpg"
        and not gV.get("takeout")
        and m.get("parts/Takeout 2/Google Fotos/AlbumN/IMG_V.jpg")
        == "2023/2023-04-05_060708.jpg")
    gQ = groups.get("loose/Takeout 2/IMG_Q.jpg", {})
    gR = groups.get("loose/Takeout 3/IMG_R.jpg", {})
    r["O17 Takeout* folder itself never matches (no service child, P4, both directions)"] = (
        not gQ.get("takeout")
        and m.get("loose/Takeout 2/IMG_Q.jpg") == "2022/2022-03-04_050607.jpg"
        and not gR.get("takeout")
        and m.get("loose/Takeout 3/IMG_R.jpg") == "2022/2022-05-06_070809.jpg")
    r["O17 no-json WARNING tells users to extract parts beside each other"] = (
        "beside each other" in out
        and "sibling `Takeout *` folders" in out
        and m.get("parts/Takeout 2/Google Fotos/AlbumN/IMG_W.jpg")
        == "2024/2024-06-07_080910.jpg")
    return r


def g5_tests(w):
    """G5: --exclude-list FILE skips the listed files (repair-first from
    media-repair). The listed file is reported in plan.json `ignored` with the
    reason, counted in summary.txt, and never planned or dated. A missing list
    file is refused. Comments and blank lines in the list are ignored."""
    r = {}
    lib, dest = f"{w}/g5lib", f"{w}/g5dest"
    jpg(f"{lib}/keep.jpg"); exif(f"{lib}/keep.jpg", "-DateTimeOriginal=2021:05:05 05:05:05")
    jpg(f"{lib}/broken.jpg"); exif(f"{lib}/broken.jpg", "-DateTimeOriginal=2021:05:05 05:05:06")
    plain, _ = run_scan(lib, dest, f"{w}/g5plan0")
    m0 = {_rel(o["src"], lib) for o in plain["operations"]}
    excl = f"{w}/g5excl.txt"
    open(excl, "w").write("# repair-first files from media-repair\n\n" + f"{lib}/broken.jpg\n")
    plan, out = run_scan(lib, dest, f"{w}/g5plan", ["--exclude-list", excl])
    m = {_rel(o["src"], lib) for o in plan["operations"]}
    ign = {_rel(i["path"], lib): i["reason"] for i in plan["ignored"]}
    p = sh([sys.executable, "-I", f"{SCRIPTS}/scan.py", lib, "--dest", dest, "--out", f"{w}/g5plan_missing",
            "--tz", TZ, "--min-age", "0", "--exclude-list", f"{w}/no-such-list.txt"], ok=False)
    r["G5 without --exclude-list both files are planned"] = {"keep.jpg", "broken.jpg"} <= m0
    r["G5 listed file is not planned"] = "broken.jpg" not in m and "keep.jpg" in m
    r["G5 listed file reported in ignored with the reason"] = (
        "broken.jpg" in ign and "repair-first" in ign["broken.jpg"] and "--exclude-list" in ign["broken.jpg"])
    r["G5 plan.json records the exclude list"] = plan.get("exclude_list") == os.path.abspath(excl)
    r["G5 summary counts the excluded file"] = "excluded: 1 file(s) via --exclude-list" in out
    r["G5 missing list file is refused"] = (p.returncode != 0
                                            and "--exclude-list not found" in (p.stderr + p.stdout))
    return r


def g5_unit_exclusion(w):
    """G5 fixes: a listed file holds back its WHOLE capture unit (Live partner +
    XMP sidecar travel with the listed still); matching is NFC + case-insensitive;
    a repair-list.csv `path` column is accepted; entries matching nothing are
    reported. Behavioural: the no-flag baseline proves every fixture file would
    be planned without the list, so the with-list assertions fail on behaviour
    (not on flag rejection) when the holdback regresses."""
    r = {}
    lib, dest = f"{w}/g5u_lib", f"{w}/g5u_dest"
    cid = "00000000-0000-0000-0000-0000000009A4"
    apple_still(f"{lib}/IMG_0004.jpg", cid, "2021:05:05 05:05:06")
    live_video(f"{lib}/IMG_0004.mov", cid, "2021:05:05 05:05:06-03:00")
    xmp_sidecar(f"{lib}/IMG_0004.xmp", "2021-05-05T05:05:06-03:00")
    jpg(f"{lib}/keep.jpg"); exif(f"{lib}/keep.jpg", "-DateTimeOriginal=2021:05:05 05:05:05")
    nfd = unicodedata.normalize("NFD", "café.jpg")
    nfc = unicodedata.normalize("NFC", "café.jpg")
    assert nfd != nfc
    if os.name == "nt":
        # Windows: NFD names do not survive the trip to CLI tools (ffmpeg/exiftool
        # argv encoding mangles the combining mark), so the NFD fixture and its
        # assertions are skipped; NFC/case coverage below still runs.
        print("SKIP G5 NFD filename (CLI argv encoding mangles NFD on Windows)")
        nfd = None
    else:
        jpg(f"{lib}/{nfd}"); exif(f"{lib}/{nfd}", "-DateTimeOriginal=2021:05:05 05:05:07")
    jpg(f"{lib}/case.jpg"); exif(f"{lib}/case.jpg", "-DateTimeOriginal=2021:05:05 05:05:08")
    plain, _ = run_scan(lib, dest, f"{w}/g5u_plan0")
    m0 = {os.path.basename(o["src"]) for o in plain["operations"]}
    unit = {"IMG_0004.jpg", "IMG_0004.mov", "IMG_0004.xmp"}
    r["G5 baseline (no list) plans the Live unit with its sidecar"] = unit <= m0
    r["G5 baseline (no list) plans the NFC/case fixtures"] = \
        ({"case.jpg", "keep.jpg"} if nfd is None else {os.path.basename(nfd), "case.jpg", "keep.jpg"}) <= m0
    excl = f"{w}/g5u_excl.txt"
    excl_lines = [f"{lib}/IMG_0004.jpg", f"{lib}/CASE.JPG"]
    if nfd is not None:
        excl_lines.insert(1, os.path.join(lib, nfc))
    open(excl, "w").write("# repair-first files from media-repair\n\n" + "\n".join(excl_lines) + "\n/missing/ghost.jpg\n")
    plan, out = run_scan(lib, dest, f"{w}/g5u_plan", ["--exclude-list", excl])
    m = {os.path.basename(o["src"]) for o in plan["operations"]}
    ign = {_rel(i["path"], lib): i["reason"] for i in plan["ignored"]}
    r["G5 listed still holds back its whole unit (still + motion + XMP)"] = \
        not (unit & m) and unit <= {os.path.basename(p) for p in ign}
    r["G5 every held-back unit file keeps the reason"] = all(
        "repair-first" in ign[p] and "--exclude-list" in ign[p]
        for p in ign if os.path.basename(p) in unit)
    if nfd is None:
        r["G5 NFC list entry matches the NFD file on disk (no NFD file on Windows: skipped)"] = True
    else:
        r["G5 NFC list entry matches the NFD file on disk"] = \
            nfd in ign and "repair-first" in ign[nfd]
    r["G5 matching is case-insensitive"] = \
        "case.jpg" in ign and "repair-first" in ign["case.jpg"]
    r["G5 unlisted file is still planned"] = "keep.jpg" in m
    r["G5 summary counts every held-back file"] = \
        ("excluded: %d file(s) via --exclude-list" % (5 if nfd is not None else 4)) in out
    r["G5 plan reports the unmatched entry count"] = plan.get("exclude_list_unmatched") == 1
    r["G5 summary warns about the unmatched entry"] = "matched nothing" in out
    csvp = f"{w}/g5u_repair.csv"
    open(csvp, "w").write("path,verdict,findings\n%s,R1,decode errors\n" % f"{lib}/keep.jpg")
    plan2, _ = run_scan(lib, dest, f"{w}/g5u_plancsv", ["--exclude-list", csvp])
    m2 = {os.path.basename(o["src"]) for o in plan2["operations"]}
    r["G5 repair-list.csv path column is accepted as an exclude list"] = \
        "keep.jpg" not in m2 and plan2.get("exclude_list_unmatched") == 0
    return r


def repair_backup_tests(w):
    """#575: media-repair-backup/ is never scanned (exact dir name only).

    Fail-before: the old walker planned the backup of a replaced original as
    another photo (renamed/dated into YYYY or _revisar). A <stamp>__<name>
    file in a normal folder and a look-alike folder name stay scanned.
    """
    r = {}
    lib = f"{w}/rb575lib"
    dest = f"{w}/rb575dest"
    out = f"{w}/rb575plan"
    stamp = "20261221-120000"
    jpg(f"{lib}/a.jpg", "red")
    exif(f"{lib}/a.jpg", "-DateTimeOriginal=2020:01:02 10:00:00")
    jpg(f"{lib}/media-repair-backup/{stamp}__a.jpg", "red")
    open(f"{lib}/media-repair-backup/replace-log.jsonl", "w").write("{}\n")
    jpg(f"{lib}/normal/{stamp}__b.jpg", "blue")
    exif(f"{lib}/normal/{stamp}__b.jpg", "-DateTimeOriginal=2020:01:03 10:00:00")
    jpg(f"{lib}/media-repair-backup-old/c.jpg", "green")
    exif(f"{lib}/media-repair-backup-old/c.jpg", "-DateTimeOriginal=2020:01:04 10:00:00")
    plan, _out = run_scan(lib, dest, out)
    ops = {_rel(o["src"], lib) for o in plan["operations"]}
    r["575 repair backup dir is not planned"] = (
        "a.jpg" in ops
        and f"normal/{stamp}__b.jpg" in ops
        and "media-repair-backup-old/c.jpg" in ops
        and not any("media-repair-backup/" in k for k in ops)
    )
    texts = ""
    for name in sorted(os.listdir(out)):
        p = os.path.join(out, name)
        if os.path.isfile(p):
            texts += open(p, encoding="utf-8", errors="replace").read()
    r["575 repair backup dir is absent from plan outputs"] = (
        "media-repair-backup/" not in texts and "media-repair-backup\\" not in texts)
    return r


def review_ui_tests(w):
    """Shared review UI (#204): the synced scripts/review_ui.py copy serves the
    organize profile (datas) on 127.0.0.1 and exports overrides.csv. Fails on
    the pre-#204 tree (no review_ui.py copy to import)."""
    import importlib.util
    import threading
    import urllib.request
    r = {}

    def load(name, path):
        spec = importlib.util.spec_from_file_location(name, path)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod

    try:
        local = load("org_review_ui",
                     os.path.join(SCRIPTS, "review_ui.py"))
        repo = os.path.dirname(os.path.dirname(ROOT))  # plugins/<p> -> repo
        canon = load("org_review_ui_canon",
                     os.path.join(repo, "shared", "review_ui.py"))
    except Exception as exc:  # noqa: BLE001 - report, do not crash the suite
        return {"review-ui: scripts/review_ui.py imports": False}
    r["review-ui: synced copy matches shared/review_ui.py"] = (
        local.VERSION == canon.VERSION
        and local.PROFILE_LABELS["organize"].HEADER
        == canon.PROFILE_LABELS["organize"].HEADER)
    root = os.path.join(w, "review_ui")
    os.makedirs(root, exist_ok=True)
    for name in ("p1.jpg", "p2.jpg"):
        with open(os.path.join(root, name), "wb") as fh:
            fh.write(b"fake-" + name.encode())
    review = os.path.join(w, "org_review_ui.csv")
    with open(review, "w", newline="", encoding="utf-8") as fh:
        wr = csv.writer(fh)
        wr.writerow(["path", "status", "best_guess", "best_source", "flags",
                     "candidates", "floor_year", "approved_datetime"])
        wr.writerow([os.path.join(root, "p1.jpg"), "suspicious",
                     "2021:05:06 07:08:09", "exif", "flagx",
                     "exif=2021:05:06 07:08:09", "2021", ""])
        wr.writerow([os.path.join(root, "p2.jpg"), "undated", "", "none",
                     "", "", "", ""])
    labels = os.path.join(w, "org_review_ui_labels.csv")
    try:
        prof, items = local.load_review(review)
        r["review-ui: organize review.csv detected with 2 items"] = (
            prof == "organize" and len(items) == 2)
        state = local.ReviewState(items, labels, prof, local.load_labels(labels))
        server = local.serve(state, 0)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        base = "http://127.0.0.1:%d" % server.server_address[1]
        token = server.token
        try:
            r["review-ui: binds 127.0.0.1 only"] = \
                server.server_address[0] == "127.0.0.1"
            req = urllib.request.Request(
                base + "/api/vote",
                data=json.dumps({"index": 0, "label": "approve"}).encode(),
                headers={"Content-Type": "application/json",
                         "X-Review-Token": token}, method="POST")
            with urllib.request.urlopen(req) as resp:
                voted_ok = resp.status == 200
            r["review-ui: approve vote appends to labels.csv"] = (
                voted_ok and os.path.isfile(labels))
            n, _hints = local.export_consumable("organize", review, labels,
                                                os.path.join(w, "ovr.csv"))
            with open(os.path.join(w, "ovr.csv"), newline="",
                      encoding="utf-8") as fh:
                rows = list(csv.DictReader(fh))
            r["review-ui: export writes overrides.csv for approved dates"] = (
                n == 1 and rows[0]["approved_datetime"] == "2021:05:06 07:08:09")
            req = urllib.request.Request(base + "/api/stop", data=b"{}",
                                         headers={"Content-Type":
                                                  "application/json",
                                                  "X-Review-Token": token},
                                         method="POST")
            with urllib.request.urlopen(req):
                pass
            thread.join(timeout=10)
            r["review-ui: Parar stops the server"] = not thread.is_alive()
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=10)
    except Exception as exc:  # noqa: BLE001
        r["review-ui: serve + vote + export round-trip (%r)" % (exc,)] = False
    return r


def icloud_win_tests(w):
    """ICLOUD-WIN (#209): iCloud Photos intake is first-class on native Windows.

    The real iCloud for Windows layout is one flat folder
    (`.../Pictures/iCloud Photos/Photos/`) holding the original
    `IMG_1234.HEIC/.JPG` stills, their same-stem Live `.MOV` partners, `.AAE`
    sidecars and `IMG_E1234` edited renders. Two gaps closed here:

    1. Windows Cloud Files placeholders carry neither the macOS dataless flag
       nor sparse blocks (Windows has no st_blocks), so a dataless/sparse-only
       gate would let the scan read the placeholder - triggering the download
       (or failing). The shared `ml.is_placeholder` honours `st_file_attributes`
       (RECALL_ON_DATA_ACCESS/OFFLINE, #209 moved into shared/medialib.py by
       #227); a flagged file holds back its WHOLE unit, unread.
    2. Parity fixtures + docs: the flat iCloud folder pairs Live still+video by
       equal ContentIdentifier, attaches AAE, joins IMG_E renders and keeps
       far-apart same-stem files separate.

    Fail-before: the RECALL/OFFLINE unit checks fail on the previous
    shared/medialib.py (no st_file_attributes branch); the scan-level wiring
    and e2e below fail on any scan that stops consulting the shared helper.
    The pairing e2e checks are parity guards: they pass before and after
    (same rules as Apple exports), pinning the behaviour on the iCloud
    folder shape. The placeholder e2e runs through the sparse-stub L8 check
    on POSIX; on Windows the attribute checks above are the gate (Windows
    file attributes cannot be fabricated from a subprocess scan on Linux,
    so the scan runs in-process with os.stat stubbed).
    """
    import importlib.util
    import types
    import unittest.mock as mock
    sys.path.insert(0, SCRIPTS)
    spec = importlib.util.spec_from_file_location(
        "org_scan_icloud", os.path.join(SCRIPTS, "scan.py"))
    sc = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(sc)
    r = {}
    RECALL, OFFLINE = 0x00400000, 0x00001000

    def fake_stat(**kw):
        base = {"st_size": 100, "st_mtime": 1_000_000}
        base.update(kw)
        return types.SimpleNamespace(**base)

    # unit: the shared gate fires on the Windows attributes (fails on the
    # previous shared/medialib.py, which only knew the dataless flag and
    # sparse stubs - both absent on Windows).
    r["ICLOUD-WIN unit: RECALL_ON_DATA_ACCESS is a placeholder"] = (
        sc.ml.is_placeholder("no-such-file-icloud.jpg",
                             fake_stat(st_file_attributes=RECALL)))
    r["ICLOUD-WIN unit: OFFLINE is a placeholder"] = (
        sc.ml.is_placeholder("no-such-file-icloud.jpg",
                             fake_stat(st_file_attributes=OFFLINE)))
    r["ICLOUD-WIN unit: RECALL|OFFLINE is a placeholder"] = (
        sc.ml.is_placeholder("no-such-file-icloud.jpg",
                             fake_stat(st_file_attributes=RECALL | OFFLINE)))
    r["ICLOUD-WIN unit: hydrated/normal file is not a placeholder"] = (
        not sc.ml.is_placeholder("no-such-file-icloud.jpg",
                                 fake_stat(st_file_attributes=0x80))
        and not sc.ml.is_placeholder("no-such-file-icloud.jpg",
                                     fake_stat(st_file_attributes=0x20))
        and not sc.ml.is_placeholder("no-such-file-icloud.jpg", fake_stat())
        and not sc.ml.is_placeholder("no-such-file-icloud.jpg",
                                     fake_stat(st_file_attributes=0)))
    # wiring: scan.py consults the shared helper (stat is stubbed, so this
    # runs on any OS; fails on any scan that stops delegating to it).
    with mock.patch("os.stat", return_value=fake_stat(st_file_attributes=RECALL)):
        wired = sc.is_placeholder(os.path.join(w, "no-such-file-icloud.jpg"))
    r["ICLOUD-WIN unit: is_placeholder holds a Windows placeholder back"] = wired is True
    with mock.patch("os.stat", return_value=fake_stat(st_file_attributes=0x80)):
        hydrated = sc.is_placeholder(os.path.join(w, "no-such-file-icloud.jpg"))
    r["ICLOUD-WIN unit: is_placeholder lets a hydrated file through"] = hydrated is False
    # e2e (#227): a member flagged with Windows Cloud Files attributes holds
    # back its WHOLE unit without any read. The scan runs in-process with
    # os.stat stubbed for the flagged file (attributes cannot be fabricated
    # on a real file from a subprocess scan on Linux); exiftool calls are
    # recorded, so a broken gate that read the placeholder cannot fake the
    # pass. Fails on any scan whose placeholder branch skips the shared
    # helper (the flagged MOV would be read and planned).
    wlib, wdest, wout = f"{w}/icloudwin", f"{w}/icloudwindest", f"{w}/planIcloudWin"
    os.makedirs(f"{wlib}/Photos", exist_ok=True)
    jpg(f"{wlib}/Photos/IMG_5000.JPG")
    exif(f"{wlib}/Photos/IMG_5000.JPG", "-DateTimeOriginal=2022:07:08 09:10:11")
    flagged_mov = os.path.realpath(f"{wlib}/Photos/IMG_5000.MOV")
    vid(flagged_mov)
    STAT_FIELDS = ("st_mode", "st_ino", "st_dev", "st_nlink", "st_uid",
                   "st_gid", "st_size", "st_atime", "st_mtime", "st_ctime",
                   "st_atime_ns", "st_mtime_ns", "st_ctime_ns",
                   "st_blocks", "st_flags", "st_file_attributes")
    real_stat = os.stat

    def win_stat(path, *a, **k):
        st = real_stat(path, *a, **k)
        if os.path.realpath(path) == flagged_mov:
            d = {f: getattr(st, f, 0) for f in STAT_FIELDS}
            d.update(st_file_attributes=RECALL, st_blocks=8, st_flags=0,
                     st_size=max(d["st_size"], 100))
            return types.SimpleNamespace(**d)
        return st

    read_paths = []
    real_exif = sc.ml.exiftool_json_cached

    def recording_exif(cache, paths, **kw):
        read_paths.extend(os.path.realpath(p) for p in paths)
        return real_exif(cache, paths, **kw)

    with mock.patch("os.stat", side_effect=win_stat):
        with mock.patch.object(sc.ml, "exiftool_json_cached",
                               side_effect=recording_exif):
            with mock.patch.object(sys, "argv",
                                   ["scan.py", wlib, "--dest", wdest,
                                    "--out", wout, "--tz", TZ, "--min-age",
                                    "0", "--cache", ""]):
                sc.main()
    win_plan = json.load(open(os.path.join(wout, "plan.json")))
    win_ops = {_rel(o["src"], wlib) for o in win_plan["operations"]}
    win_ign = {_rel(i["path"], wlib): i["reason"] for i in win_plan["ignored"]}
    r["ICLOUD-WIN e2e: Windows-flagged MOV plans nothing"] = win_ops == set()
    r["ICLOUD-WIN e2e: flagged unit waits whole (still + MOV ignored)"] = (
        {"Photos/IMG_5000.JPG", "Photos/IMG_5000.MOV"} <= set(win_ign)
        and all("whole unit" in (win_ign[p] or "")
                for p in ("Photos/IMG_5000.JPG", "Photos/IMG_5000.MOV")))
    r["ICLOUD-WIN e2e: flagged MOV never passed to exiftool"] = (
        flagged_mov not in read_paths)
    r["ICLOUD-WIN e2e: the settled still is read (recorder observes reads)"] = (
        os.path.realpath(f"{wlib}/Photos/IMG_5000.JPG") in read_paths)
    # e2e: flat iCloud for Windows folder shape.
    lib, dest = f"{w}/icloudlib", f"{w}/iclouddest"
    ph = f"{lib}/iCloud Photos/Photos"  # the real default has a space in it
    os.makedirs(ph, exist_ok=True)
    cid = "11111111-2222-3333-4444-555555555555"
    apple_still(f"{ph}/IMG_4100.JPG", cid, "2022:04:05 06:07:08")
    live_video(f"{ph}/IMG_4100.MOV", cid, "2022:04:05 06:07:08-03:00")
    open(f"{ph}/IMG_4100.AAE", "w").write("<plist/>")
    jpg(f"{ph}/IMG_4101.JPG")
    exif(f"{ph}/IMG_4101.JPG", "-DateTimeOriginal=2022:04:05 06:07:09")
    jpg(f"{ph}/IMG_E4101.JPG", "yellow")  # edited render, EXIF-less: joins by name
    jpg(f"{ph}/IMG_4200.JPG")
    exif(f"{ph}/IMG_4200.JPG", "-DateTimeOriginal=2021:05:06 07:08:09")
    # same stem, 3 y apart, no Live ID either side, but the video carries its
    # own Keys:CreationDate (as real iCloud originals do): the known times
    # contradict, so this is two captures, not a Live pair (E1c needs the
    # known times to agree or be unknown).
    live_video(f"{ph}/IMG_4200.MP4", None, "2018:05:06 07:08:09-03:00")
    plan, _ = run_scan(lib, dest, f"{w}/planIcloud")
    m = {_rel(o["src"], lib): _rel(o["dst"], dest) for o in plan["operations"]}
    base = "iCloud Photos/Photos"
    r["ICLOUD-WIN e2e: Live still+video share one name"] = (
        m.get(f"{base}/IMG_4100.JPG") == "2022/2022-04-05_060708.jpg"
        and m.get(f"{base}/IMG_4100.MOV") == "2022/2022-04-05_060708.mov")
    r["ICLOUD-WIN e2e: AAE travels with its unit"] = (
        m.get(f"{base}/IMG_4100.AAE") == "2022/2022-04-05_060708.aae")
    r["ICLOUD-WIN e2e: IMG_E render joins its original"] = (
        m.get(f"{base}/IMG_E4101.JPG") == "2022/2022-04-05_060709_edit.jpg"
        and m.get(f"{base}/IMG_4101.JPG") == "2022/2022-04-05_060709.jpg")
    r["ICLOUD-WIN e2e: far-apart same stem stays two units"] = (
        m.get(f"{base}/IMG_4200.JPG") == "2021/2021-05-06_070809.jpg"
        and m.get(f"{base}/IMG_4200.MP4") == "2018/2018-05-06_070809.mp4")
    return r


def cp1252_script(script, *args):
    """Run a skill script with stdout/stderr forced to strict cp1252 (a native
    Windows code page, without needing Windows). Returns raw bytes."""
    code = (
        "import runpy, sys; "
        "sys.stdout.reconfigure(encoding='cp1252', errors='strict'); "
        "sys.stderr.reconfigure(encoding='cp1252', errors='strict'); "
        "sys.argv = [%r] + sys.argv[1:]; "
        "runpy.run_path(%r, run_name='__main__')"
        % (os.path.basename(script), os.path.join(SCRIPTS, script))
    )
    return subprocess.run([sys.executable, "-I", "-c", code] + list(args),
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          timeout=300)


def unicode_console_tests(w):
    """WIN-UNICODE-CRASH (#594): a CJK/emoji file name with stdout/stderr forced
    to strict cp1252 must not kill scan, apply (dry-run and --apply) or undo.
    Fails on the pre-fix scripts (UnicodeEncodeError printing the path)."""
    r = {}
    lib, dest = f"{w}/unilib", f"{w}/unidest"
    out = f"{w}/uniplan_日本_😀"
    jpg(f"{lib}/plain.jpg")
    exif(f"{lib}/plain.jpg", "-DateTimeOriginal=2020:01:02 10:00:00")
    name = "foto_日本_😀.jpg"
    os.rename(f"{lib}/plain.jpg", f"{lib}/{name}")
    p = cp1252_script("scan.py", lib, "--dest", dest, "--out", out,
                      "--tz", TZ, "--min-age", "0", "--cache", "")
    r["WIN-UNICODE scan.py exits 0 on cp1252 stdout (CJK/emoji name)"] = (
        p.returncode == 0)
    if p.returncode != 0:
        print("scan cp1252 stderr:", p.stderr.decode("cp1252", "replace")[-500:])
    plan = json.load(open(f"{out}/plan.json", encoding="utf-8"))
    r["WIN-UNICODE scan.py plans the CJK/emoji file"] = bool(plan["operations"])
    p = cp1252_script("apply.py", f"{out}/plan.json", "--mode", "copy")
    r["WIN-UNICODE apply.py dry-run exits 0 on cp1252 stdout"] = (
        p.returncode == 0
        and "[dry-run]" in p.stdout.decode("cp1252", "replace"))
    p = cp1252_script("apply.py", f"{out}/plan.json", "--mode", "copy", "--apply")
    r["WIN-UNICODE apply.py --apply exits 0 on cp1252 stdout"] = (
        p.returncode == 0 and os.path.isfile(f"{out}/journal.jsonl"))
    p = cp1252_script("undo.py", f"{out}/journal.jsonl", "--dry-run")
    r["WIN-UNICODE undo.py --dry-run exits 0 on cp1252 stdout"] = (
        p.returncode == 0)
    p = cp1252_script("undo.py", f"{out}/journal.jsonl")
    r["WIN-UNICODE undo.py exits 0 on cp1252 stdout"] = (
        p.returncode == 0
        and not any(n.endswith(".jpg") for n in tree(dest)))
    return r


def windows_native_tests():
    """Native Windows without Git Bash/WSL: `--out` on another drive than
    `--src` (library on D:, plan on C:) must not crash scan.py.
    os.path.commonpath raises ValueError across drives there; the guard must
    read it as "outside". Fails on the old inline check (uncaught ValueError /
    no helper)."""
    import importlib.util
    import unittest.mock as mock
    sys.path.insert(0, SCRIPTS)
    spec = importlib.util.spec_from_file_location(
        "org_scan_win_native", os.path.join(SCRIPTS, "scan.py"))
    sc = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(sc)
    r = {}
    # Real absolute paths on THIS os (abspath yields backslashes + drive on
    # Windows, where commonpath normalizes the same way - unlike posix
    # spellings like "/lib", which never come out of abspath there).
    base = tempfile.mkdtemp(prefix="win-native-guard-")
    try:
        src = os.path.abspath(os.path.join(base, "lib"))
        inside = os.path.abspath(os.path.join(src, "plan"))
        beside = os.path.abspath(os.path.join(base, "plans"))
        r["WIN-NATIVE unit: --out inside --src is still refused"] = \
            sc.out_inside_src(src, inside)
        r["WIN-NATIVE unit: --out next to --src is accepted"] = \
            not sc.out_inside_src(src, beside)
    finally:
        shutil.rmtree(base, ignore_errors=True)
    with mock.patch("os.path.commonpath",
                     side_effect=ValueError("Paths don't have the same drive")):
        try:
            cross = sc.out_inside_src("D:\\Fotos", "C:\\plan")
        except ValueError:
            cross = "crashed"
    r["WIN-NATIVE unit: src/out on different drives -> outside, no crash"] = \
        cross is False
    return r


def dedup_search_tests(w):
    """O01: recover_dates.py --search accepts a media-dedup plan.json (schema 2).

    Fixture: an undated file (suspect) + a dedup group member with a good date;
    the member's capture date must show up as a suggestion in recovery.csv.
    Fails on the old code: it walked the .json path as a folder, found nothing,
    and reported confidence 'none'.
    """
    r = {}
    lib6 = f"{w}/lib6"
    suspect = f"{lib6}/suspect.jpg"
    good = f"{lib6}/good/IMG_good.jpg"
    jpg(suspect, "red")  # no EXIF at all -> undated -> review
    jpg(good, "blue")
    exif(good, "-DateTimeOriginal=2021:06:07 08:09:10")
    before = tree(lib6)
    run_scan(lib6, f"{w}/dest6", f"{w}/plan6")
    rev = list(csv.DictReader(open(f"{w}/plan6/review.csv", encoding="utf-8")))
    r["O01 suspect is in review.csv"] = any(x["path"] == os.path.abspath(suspect) for x in rev)
    # synthetic dedup plan.json (schema 2, only the keys recover_dates reads)
    dplan = {"created": "2026-01-01T00:00:00", "roots": [lib6], "schema": 2, "manifest": {},
             "reference": None,
             "groups": [{"tier": "exact", "keeper": os.path.abspath(good), "members": [
                 {"path": os.path.abspath(good), "keep": True, "keeper": True,
                  "dto": "2021-06-07 08:09:10"},
                 {"path": os.path.abspath(suspect), "keep": False, "keeper": False, "dto": ""}],
                 "metadata_hints": []}],
             "related": [], "skipped": [], "files": {}}
    os.makedirs(f"{w}/dedup_plan", exist_ok=True)
    json.dump(dplan, open(f"{w}/dedup_plan/plan.json", "w"))
    # without --search: nothing suggests a date
    sh([sys.executable, "-I", f"{SCRIPTS}/recover_dates.py", f"{w}/plan6",
        "--tz", TZ, "--no-ocr"])
    rec0 = {x["path"]: x for x in csv.DictReader(open(f"{w}/plan6/recovery.csv", encoding="utf-8"))}
    r["O01 no suggestion without --search"] = rec0[os.path.abspath(suspect)]["confidence"] == "none"
    # with the dedup plan: the member's date is suggested (never applied)
    sh([sys.executable, "-I", f"{SCRIPTS}/recover_dates.py", f"{w}/plan6",
        "--tz", TZ, "--no-ocr", "--search", f"{w}/dedup_plan/plan.json"])
    rec = {x["path"]: x for x in csv.DictReader(open(f"{w}/plan6/recovery.csv", encoding="utf-8"))}
    row = rec.get(os.path.abspath(suspect), {})
    r["O01 dedup member date suggested"] = row.get("suggested_datetime", "").startswith("2021-06-07 08:09:10")
    r["O01 suggestion is high confidence"] = row.get("confidence") == "high"
    r["O01 evidence names the dedup member"] = ("dedup group member" in row.get("evidence", "")
                                                and "IMG_good.jpg" in row.get("evidence", ""))
    r["O01 nothing auto-applied"] = tree(lib6) == before and row.get("approved_datetime", "") == ""
    # a bogus --search .json is refused instead of silently ignored
    p = sh([sys.executable, "-I", f"{SCRIPTS}/recover_dates.py", f"{w}/plan6",
            "--search", f"{w}/dedup_plan/missing.json"], ok=False)
    r["O01 missing plan.json is refused"] = p.returncode != 0
    return r


def file_sha(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def write_dedup_plan(path, lib, groups, roots=None, schema=2):
    """Synthetic media-dedup plan.json (schema 2) with real files/manifest records.

    Every member path that exists on disk gets its current size+mtime recorded
    in `files` and size+mtime_ns+sha256 in `manifest`, like the real scan.py;
    `schema=None` writes a plan without a schema key.
    """
    files, manifest = {}, {}
    for g in groups:
        for m in g.get("members", []):
            p = m.get("path", "")
            if p and os.path.exists(p):
                st = os.stat(p)
                files.setdefault(p, [st.st_size, st.st_mtime])
                manifest.setdefault(p, {"size": st.st_size, "mtime_ns": st.st_mtime_ns,
                                        "sha256": file_sha(p)})
    dplan = {"created": "2026-01-01T00:00:00", "roots": roots if roots is not None else [lib],
             "schema": schema, "manifest": manifest, "reference": None,
             "groups": groups, "related": [], "skipped": [], "files": files}
    if schema is None:
        del dplan["schema"]
    os.makedirs(os.path.dirname(path), exist_ok=True)
    json.dump(dplan, open(path, "w"))
    return dplan


def run_recover(plan_dir, *search, ok=True):
    p = sh([sys.executable, "-I", f"{SCRIPTS}/recover_dates.py", plan_dir,
            "--tz", TZ, "--no-ocr", *(("--search", *search) if search else [])], ok=ok)
    rec = {}
    rp = os.path.join(plan_dir, "recovery.csv")
    if os.path.exists(rp):
        rec = {x["path"]: x for x in csv.DictReader(open(rp, encoding="utf-8"))}
    return p, rec


def dedup_fixes_tests(w):
    """O01 review fixes: stale plans, tier confidence, re-resolved dates, match warnings.

    Each fixture fails on the old code for a behavioural reason (old code
    trusted the raw dto at high confidence, ignored files/manifest, and said
    nothing when nothing matched): stale or deleted siblings were still suggested
    (dto fallback at medium), `same`
    and `related` suggested at high, the dto won over the sibling's real EXIF
    date, the first member won over disagreeing members, and foreign plans and
    missing/wrong schemas passed silently.
    """
    r = {}

    def group(tier, keeper, *members):
        ms = [{"path": keeper, "keep": True, "keeper": True, "dto": members[0][1]}]
        ms += [{"path": p, "keep": False, "keeper": False, "dto": d} for p, d in members[1:]]
        return {"tier": tier, "keeper": keeper, "members": ms, "metadata_hints": []}

    # --- F1: a sibling changed since the dedup scan is skipped and counted ---
    lib = f"{w}/lib7stale"
    suspect, good = f"{lib}/suspect.jpg", f"{lib}/good/IMG_good.jpg"
    jpg(suspect, "red"); jpg(good, "blue")
    exif(good, "-DateTimeOriginal=2021:06:07 08:09:10")
    run_scan(lib, f"{w}/dest7stale", f"{w}/plan7stale")
    ag, asu = os.path.abspath(good), os.path.abspath(suspect)
    write_dedup_plan(f"{w}/dp7stale/plan.json", lib, [group("exact", ag, (ag, "2021-06-07 08:09:10"),
                                                             (asu, ""))])
    open(good, "wb").write(os.urandom(2048))  # sabotage: replaced after the dedup scan
    p, rec = run_recover(f"{w}/plan7stale", f"{w}/dp7stale/plan.json")
    row = rec.get(asu, {})
    r["O01 stale sibling is skipped, not suggested"] = \
        row.get("confidence") == "none" and row.get("suggested_datetime", "") == ""
    r["O01 stale entries are counted on stderr"] = \
        "1 stale dedup entries ignored - re-run media-dedup scan" in p.stderr
    r["O01 matched review items are reported"] = "matched 1 of 1 review items" in p.stderr

    # --- F1b: same size + same mtime, different bytes: only sha256 catches it ---
    lib = f"{w}/lib7sha"
    suspect, good = f"{lib}/suspect.jpg", f"{lib}/good/IMG_good.jpg"
    jpg(suspect, "red"); jpg(good, "blue")
    exif(good, "-DateTimeOriginal=2021:06:07 08:09:10")
    run_scan(lib, f"{w}/dest7sha", f"{w}/plan7sha")
    ag, asu = os.path.abspath(good), os.path.abspath(suspect)
    write_dedup_plan(f"{w}/dp7sha/plan.json", lib, [group("exact", ag, (ag, "2021-06-07 08:09:10"),
                                                          (asu, ""))])
    st = os.stat(good)
    open(good, "wb").write(b"\x00" * st.st_size)  # same size, garbage content
    os.utime(good, ns=(st.st_atime_ns, st.st_mtime_ns))  # same mtime back
    p, rec = run_recover(f"{w}/plan7sha", f"{w}/dp7sha/plan.json")
    row = rec.get(asu, {})
    r["O01 sha256 catches same-size same-mtime rewrite"] = \
        row.get("confidence") == "none" and "stale dedup entries ignored" in p.stderr

    # --- F2: `same` is medium (visual match), `related` is never evidence ---
    lib = f"{w}/lib7tier"
    suspect, good = f"{lib}/suspect.jpg", f"{lib}/good/IMG_good.jpg"
    jpg(suspect, "red"); jpg(good, "blue")
    exif(good, "-DateTimeOriginal=2021:06:07 08:09:10")
    run_scan(lib, f"{w}/dest7tier", f"{w}/plan7tier")
    ag, asu = os.path.abspath(good), os.path.abspath(suspect)
    write_dedup_plan(f"{w}/dp7same/plan.json", lib, [group("same", ag, (ag, "2021-06-07 08:09:10"),
                                                             (asu, ""))])
    _, rec = run_recover(f"{w}/plan7tier", f"{w}/dp7same/plan.json")
    row = rec.get(asu, {})
    r["O01 same tier suggests at medium"] = row.get("confidence") == "medium" \
        and row.get("suggested_datetime", "").startswith("2021-06-07 08:09:10")
    r["O01 same tier evidence says visual match, verify"] = \
        "visual match, verify" in row.get("evidence", "")
    write_dedup_plan(f"{w}/dp7rel/plan.json", lib, [group("related", ag, (ag, "2021-06-07 08:09:10"),
                                                              (asu, ""))])
    _, rec = run_recover(f"{w}/plan7tier", f"{w}/dp7rel/plan.json")
    r["O01 related tier is never suggested"] = rec.get(asu, {}).get("confidence") == "none"

    # --- F3a: the sibling's real EXIF date wins over a wrong dto ---
    lib = f"{w}/lib7re"
    suspect, good = f"{lib}/suspect.jpg", f"{lib}/good/IMG_good.jpg"
    jpg(suspect, "red"); jpg(good, "blue")
    exif(good, "-DateTimeOriginal=2022:02:02 02:02:02")
    run_scan(lib, f"{w}/dest7re", f"{w}/plan7re")
    ag, asu = os.path.abspath(good), os.path.abspath(suspect)
    write_dedup_plan(f"{w}/dp7re/plan.json", lib, [group("exact", ag, (ag, "2020-01-01 00:00:00"),
                                                           (asu, ""))])
    _, rec = run_recover(f"{w}/plan7re", f"{w}/dp7re/plan.json")
    row = rec.get(asu, {})
    r["O01 sibling EXIF date wins over dto"] = \
        row.get("suggested_datetime", "").startswith("2022-02-02 02:02:02")
    r["O01 re-resolved exact stays high"] = row.get("confidence") == "high"

    # --- F3b: sibling gone from disk: stale, never dto evidence (P5) ---
    lib = f"{w}/lib7dto"
    suspect = f"{lib}/suspect.jpg"
    jpg(suspect, "red")
    run_scan(lib, f"{w}/dest7dto", f"{w}/plan7dto")
    asu = os.path.abspath(suspect)
    gone = os.path.abspath(f"{lib}/gone/IMG_gone.jpg")  # never created
    write_dedup_plan(f"{w}/dp7dto/plan.json", lib, [group("exact", gone, (gone, "2021-06-07 08:09:10"),
                                                               (asu, ""))])
    p, rec = run_recover(f"{w}/plan7dto", f"{w}/dp7dto/plan.json")
    row = rec.get(asu, {})
    r["O01 missing sibling is skipped, never dto evidence"] = \
        row.get("confidence") == "none" and row.get("suggested_datetime", "") == ""
    r["O01 missing sibling is counted as stale"] = \
        "1 stale dedup entries ignored - re-run media-dedup scan" in p.stderr

    # --- F3c: members that disagree by > 2 s are a conflict, not the first ---
    lib = f"{w}/lib7conf"
    suspect = f"{lib}/suspect.jpg"
    g1, g2 = f"{lib}/g1/IMG_1.jpg", f"{lib}/g2/IMG_2.jpg"
    jpg(suspect, "red"); jpg(g1, "blue"); jpg(g2, "green")
    exif(g1, "-DateTimeOriginal=2021:01:01 00:00:00")
    exif(g2, "-DateTimeOriginal=2021:01:01 00:00:10")
    run_scan(lib, f"{w}/dest7conf", f"{w}/plan7conf")
    asu, a1, a2 = os.path.abspath(suspect), os.path.abspath(g1), os.path.abspath(g2)
    write_dedup_plan(f"{w}/dp7conf/plan.json", lib,
                     [{"tier": "exact", "keeper": a1, "members": [
                         {"path": a1, "keep": True, "keeper": True, "dto": "2021-01-01 00:00:00"},
                         {"path": a2, "keep": False, "keeper": False, "dto": "2021-01-01 00:00:10"},
                         {"path": asu, "keep": False, "keeper": False, "dto": ""}],
                       "metadata_hints": []}])
    _, rec = run_recover(f"{w}/plan7conf", f"{w}/dp7conf/plan.json")
    row = rec.get(asu, {})
    r["O01 disagreeing members are a conflict, not a suggestion"] = \
        row.get("confidence") == "none" and "conflict" in row.get("evidence", "")

    # --- F4a: a plan from another library matches nothing and warns ---
    lib = f"{w}/lib7zero"
    suspect = f"{lib}/suspect.jpg"
    jpg(suspect, "red")
    run_scan(lib, f"{w}/dest7zero", f"{w}/plan7zero")
    asu = os.path.abspath(suspect)
    write_dedup_plan(f"{w}/dp7zero/plan.json", f"{w}/otherlib",
                     [group("exact", f"{w}/otherlib/keep.jpg",
                            (f"{w}/otherlib/keep.jpg", "2021-06-07 08:09:10"),
                            (f"{w}/otherlib/suspect.jpg", ""))],
                     roots=[f"{w}/otherlib"])
    p, rec = run_recover(f"{w}/plan7zero", f"{w}/dp7zero/plan.json")
    r["O01 zero matches are reported"] = "matched 0 of 1 review items" in p.stderr
    r["O01 zero matches warn"] = "warning" in p.stderr and "another library" in p.stderr
    r["O01 foreign roots warn"] = "do not overlap" in p.stderr
    r["O01 foreign plan suggests nothing"] = rec.get(asu, {}).get("confidence") == "none"

    # --- F4b: plans without schema 2 are refused ---
    lib = f"{w}/lib7schema"
    suspect, good = f"{lib}/suspect.jpg", f"{lib}/good/IMG_good.jpg"
    jpg(suspect, "red"); jpg(good, "blue")
    exif(good, "-DateTimeOriginal=2021:06:07 08:09:10")
    run_scan(lib, f"{w}/dest7schema", f"{w}/plan7schema")
    ag, asu = os.path.abspath(good), os.path.abspath(suspect)
    g = [group("exact", ag, (ag, "2021-06-07 08:09:10"), (asu, ""))]
    write_dedup_plan(f"{w}/dp7noschema/plan.json", lib, g, schema=None)
    p, _ = run_recover(f"{w}/plan7schema", f"{w}/dp7noschema/plan.json", ok=False)
    r["O01 plan without schema is refused"] = p.returncode != 0 and "refusing" in p.stderr
    write_dedup_plan(f"{w}/dp7future/plan.json", lib, g, schema=999)
    p, _ = run_recover(f"{w}/plan7schema", f"{w}/dp7future/plan.json", ok=False)
    r["O01 plan with unknown schema is refused"] = p.returncode != 0 and "refusing" in p.stderr

    # --- F4c: symlinked mounts match via realpath ---
    lib = f"{w}/lib7link"
    suspect, good = f"{lib}/suspect.jpg", f"{lib}/good/IMG_good.jpg"
    jpg(suspect, "red"); jpg(good, "blue")
    exif(good, "-DateTimeOriginal=2021:06:07 08:09:10")
    run_scan(lib, f"{w}/dest7link", f"{w}/plan7link")
    link = f"{w}/linklib"
    if os.path.islink(link) or os.path.exists(link):
        os.unlink(link)
    try:
        os.symlink(lib, link)
    except OSError:
        r["O01 symlinked plan paths still match (no symlink privilege: skipped)"] = True
        print("SKIP O01 symlinked plan paths (cannot create symlinks here)")
        return r
    lg, lsu = os.path.abspath(f"{link}/good/IMG_good.jpg"), os.path.abspath(f"{link}/suspect.jpg")
    write_dedup_plan(f"{w}/dp7link/plan.json", link, [group("exact", lg, (lg, "2021-06-07 08:09:10"),
                                                                (lsu, ""))],
                     roots=[link])
    p, rec = run_recover(f"{w}/plan7link", f"{w}/dp7link/plan.json")
    row = rec.get(os.path.abspath(suspect), {})
    r["O01 symlinked plan paths still match"] = \
        row.get("suggested_datetime", "").startswith("2021-06-07 08:09:10")
    return r


def redone_471_tests(w):
    """#471: apply -> undo -> apply re-applies (done_dst is last-wins)."""
    r = {}
    for mode in ("copy", "move"):
        lib, dest, out = f"{w}/r471_{mode}lib", f"{w}/r471_{mode}dest", f"{w}/r471_{mode}out"
        for i, dto in enumerate(("2020:01:02 10:00:00", "2020:01:03 10:00:05")):
            p = f"{lib}/P{i}.jpg"
            jpg(p)
            exif(p, f"-DateTimeOriginal={dto}")
        plan, _ = run_scan(lib, dest, out)
        n = len(plan["operations"])
        p1 = sh([sys.executable, "-I", f"{SCRIPTS}/apply.py", f"{out}/plan.json",
                 "--mode", mode, "--apply"])
        p2 = sh([sys.executable, "-I", f"{SCRIPTS}/apply.py", f"{out}/plan.json",
                 "--mode", mode, "--apply"])
        ru = sh([sys.executable, "-I", f"{SCRIPTS}/undo.py", f"{out}/journal.jsonl"])
        dest_after_undo = tree(dest)
        p3 = sh([sys.executable, "-I", f"{SCRIPTS}/apply.py", f"{out}/plan.json",
                 "--mode", mode, "--apply"], ok=False)
        want = sorted(_rel(o["dst"], dest) for o in plan["operations"])
        got = sorted(k.replace(os.sep, "/") for k in tree(dest))
        r[f"471 {mode} first apply applies files"] = (
            n == 2 and p1.returncode == 0 and f"applied: {n} group(s), {n} file(s)" in p1.stdout)
        r[f"471 {mode} second apply without undo is a no-op"] = (
            p2.returncode == 0 and "applied: 0 group(s), 0 file(s)" in p2.stdout)
        r[f"471 {mode} undo reverts files"] = (ru.returncode == 0 and dest_after_undo == [])
        r[f"471 {mode} apply after undo reapplies every file"] = (
            p3.returncode == 0 and f"applied: {n} group(s), {n} file(s)" in p3.stdout
            and got == want)
        if mode == "move":
            r["471 move reapply leaves originals moved out"] = all(
                not os.path.exists(o["src"]) for o in plan["operations"])
        mp = open(f"{out}/mapping.csv", encoding="utf-8").read().splitlines()
        r[f"471 {mode} mapping.csv matches the re-applied files"] = (
            len(mp) == n + 1 and all(_rel(o["dst"], dest) in open(
                f"{out}/mapping.csv", encoding="utf-8").read().replace(os.sep, "/")
                for o in plan["operations"]))
    return r


def undo_wal_472_tests(w):
    """#472: undo WAL before mutation, converged rerun, gone disarmed, mode-aware state."""
    import importlib.util as _ilu
    r = {}

    def armed_dsts(recs):
        armed = {}
        for rec in recs:
            if rec.get("action") == "apply" and rec.get("dst"):
                armed[rec["dst"]] = rec
            elif rec.get("action") == "undo" and rec.get("dst") in armed:
                del armed[rec["dst"]]
        return armed

    spec = _ilu.spec_from_file_location("u472_apply", os.path.join(SCRIPTS, "apply.py"))
    assert spec is not None and spec.loader is not None
    ap = _ilu.module_from_spec(spec)
    spec.loader.exec_module(ap)
    spec_u = _ilu.spec_from_file_location("u472_undo", os.path.join(SCRIPTS, "undo.py"))
    assert spec_u is not None and spec_u.loader is not None
    um = _ilu.module_from_spec(spec_u)
    spec_u.loader.exec_module(um)

    lib, dest, out = f"{w}/u472lib", f"{w}/u472dest", f"{w}/u472out"
    for i, dto in enumerate(("2021:02:03 10:00:00", "2021:02:04 10:00:05")):
        p = f"{lib}/P{i}.jpg"
        jpg(p)
        exif(p, f"-DateTimeOriginal={dto}")
    plan, _ = run_scan(lib, dest, out)
    n = len(plan["operations"])
    before_lib = tree(lib)
    sh([sys.executable, "-I", f"{SCRIPTS}/apply.py", f"{out}/plan.json",
        "--mode", "copy", "--apply"])
    jr = f"{out}/journal.jsonl"
    # kill right after the first revert mutation: intentions must already be fsync'd
    prev = os.environ.get("MEDIA_ORGANIZE_UNDO_KILL_AFTER")
    os.environ["MEDIA_ORGANIZE_UNDO_KILL_AFTER"] = "1"
    try:
        rk = sh([sys.executable, "-I", f"{SCRIPTS}/undo.py", jr, "--jobs", "1"], ok=False)
    finally:
        if prev is None:
            os.environ.pop("MEDIA_ORGANIZE_UNDO_KILL_AFTER", None)
        else:
            os.environ["MEDIA_ORGANIZE_UNDO_KILL_AFTER"] = prev
    after_kill = [json.loads(x) for x in open(jr, encoding="utf-8") if x.strip()]
    pend = [x for x in after_kill if x.get("action") == "pending" and x.get("dir") == "undo"]
    r["472 undo kill seam exits 1"] = rk.returncode == 1
    r["472 killed undo left pending dir=undo fsync'd for every op"] = len(pend) == n
    r["472 killed undo mutated before any completion line"] = (
        len(tree(dest)) == n - 1 and not any(x.get("action") == "undo" for x in after_kill))
    # rerun converges: everything reverted, no pending, no armed dst
    ru = sh([sys.executable, "-I", f"{SCRIPTS}/undo.py", jr, "--jobs", "1"])
    final = [json.loads(x) for x in open(jr, encoding="utf-8") if x.strip()]
    r["472 rerun undo exits 0 and restores everything"] = (
        ru.returncode == 0 and tree(dest) == [] and tree(lib) == before_lib)
    r["472 rerun leaves no uncovered pending"] = (
        not ap.uncovered_pendings(final)
        and not any(x.get("action") == "pending" for x in final))
    r["472 rerun leaves no armed dst"] = armed_dsts(final) == {}
    rf = sh([sys.executable, "-I", f"{SCRIPTS}/apply.py", f"{out}/plan.json",
             "--mode", "copy", "--apply"])
    r["472 apply after recovered undo works"] = (
        rf.returncode == 0 and f"applied: {n} group(s), {n} file(s)" in rf.stdout)

    # missing target: keeps the record armed and exits non-zero (#654); after
    # the file is back (library online) undo reverts it and disarms the record
    lib2, dest2, out2 = f"{w}/u472glib", f"{w}/u472gdest", f"{w}/u472gout"
    jpg(f"{lib2}/G.jpg")
    exif(f"{lib2}/G.jpg", "-DateTimeOriginal=2021:03:04 05:06:07")
    plan2, _ = run_scan(lib2, dest2, out2)
    sh([sys.executable, "-I", f"{SCRIPTS}/apply.py", f"{out2}/plan.json",
        "--mode", "copy", "--apply"])
    dst2 = plan2["operations"][0]["dst"]
    srt2 = plan2["operations"][0]["src"]
    os.remove(dst2)
    ru2 = sh([sys.executable, "-I", f"{SCRIPTS}/undo.py", f"{out2}/journal.jsonl"], ok=False)
    recs2 = [json.loads(x) for x in open(f"{out2}/journal.jsonl", encoding="utf-8") if x.strip()]
    r["472 missing dst keeps record armed and exits non-zero"] = (
        ru2.returncode != 0 and "missing" in ru2.stdout
        and not any(x.get("action") == "undo" and x.get("dst") == dst2 for x in recs2)
        and dst2 in armed_dsts(recs2))
    with open(srt2, "rb") as fh:
        data2 = fh.read()
    with open(dst2, "wb") as fh:
        fh.write(data2)
    ru3 = sh([sys.executable, "-I", f"{SCRIPTS}/undo.py", f"{out2}/journal.jsonl"])
    recs3 = [json.loads(x) for x in open(f"{out2}/journal.jsonl", encoding="utf-8") if x.strip()]
    r["472 undo after target is back reverts and disarms"] = (
        ru3.returncode == 0 and not os.path.exists(dst2)
        and any(x.get("action") == "undo" and x.get("dst") == dst2 for x in recs3)
        and armed_dsts(recs3) == {})
    rf2 = sh([sys.executable, "-I", f"{SCRIPTS}/apply.py", f"{out2}/plan.json",
              "--mode", "copy", "--apply"])
    r["472 apply works after missing-target undo"] = (
        rf2.returncode == 0 and "applied: 1 group(s), 1 file(s)" in rf2.stdout
        and os.path.isfile(dst2))

    # unit: pending dir=undo in copy mode with dst+src present is remove-dst
    base = f"{w}/u472unit"
    os.makedirs(base, exist_ok=True)
    usrc, udst = f"{base}/src.jpg", f"{base}/dst.jpg"
    with open(usrc, "wb") as fh:
        fh.write(b"copy-bytes")
    with open(udst, "wb") as fh:
        fh.write(b"copy-bytes")
    urec = {"action": "pending", "dir": "undo", "mode": "copy", "src": usrc,
            "dst": udst, "dest_root": base, "sha256": hashlib.sha256(b"copy-bytes").hexdigest()}
    op, _note = um._pending_state(urec)
    r["472 _pending_state copy undo with dst+src present returns remove-dst"] = op == "remove-dst"
    with open(udst, "wb") as fh:
        fh.write(b"changed")
    op2, _note2 = um._pending_state(urec)
    r["472 _pending_state copy undo keeps a changed dst"] = op2 == "impossible"

    # unit: compact drops a later no-trace pending even when an earlier apply exists
    cbase = f"{w}/u472compact"
    os.makedirs(cbase, exist_ok=True)
    csrc, cdst = f"{cbase}/src.jpg", f"{cbase}/dst.jpg"
    with open(csrc, "wb") as fh:
        fh.write(b"compact-bytes")
    cjr = f"{cbase}/journal.jsonl"
    with open(cjr, "w", encoding="utf-8") as fh:
        fh.write(json.dumps({"action": "apply", "mode": "copy", "src": csrc,
                             "dst": cdst, "dest_root": cbase, "sha256": "x",
                             "time": "2026-01-01T00:00:00"}) + "\n")
        fh.write(json.dumps({"action": "pending", "dir": "undo", "mode": "copy",
                             "src": csrc, "dst": cdst, "dest_root": cbase,
                             "time": "2026-01-01T00:00:01"}) + "\n")
    dropped = ap.compact_covered_pendings(cjr)
    crecs = [json.loads(x) for x in open(cjr, encoding="utf-8") if x.strip()]
    r["472 compact drops later no-trace pending after an earlier apply"] = (
        dropped >= 1 and not any(x.get("action") == "pending" for x in crecs))
    return r


def sheets_collision_473_tests(w):
    """#473: --sheets gives every review row its own contact sheet."""
    r = {}
    lib = f"{w}/s473lib"
    colors = {"libA": "red", "libB": "blue", "libC": "green"}
    for sub, color in colors.items():
        jpg(f"{lib}/{sub}/IMG_0001.png", color)
    run_scan(lib, f"{w}/s473dest", f"{w}/s473plan")
    sh([sys.executable, "-I", f"{SCRIPTS}/recover_dates.py", f"{w}/s473plan",
        "--tz", TZ, "--no-ocr", "--sheets"])
    rec = list(csv.DictReader(open(f"{w}/s473plan/recovery.csv", encoding="utf-8")))
    sheets = [x["sheet"] for x in rec]
    r["473 --sheets renders one distinct sheet per review row"] = (
        len(rec) == 3 and len(sheets) == 3 and len(set(sheets)) == 3
        and all(s and os.path.isfile(s) for s in sheets))
    bases = [os.path.basename(s) for s in sheets]
    r["473 sheet names are unique case-insensitively and keep the basename"] = (
        len({b.lower() for b in bases}) == 3 and all(b.endswith("IMG_0001.png.jpg") for b in bases))
    if shutil.which("ffmpeg"):
        def rgb1(path):
            pp = subprocess.run(["ffmpeg", "-v", "error", "-i", path, "-vf", "scale=1:1",
                                 "-f", "rawvideo", "-pix_fmt", "rgb24", "-"],
                                capture_output=True)
            return pp.stdout[:3]
        okc = True
        for row in rec:
            norm = row["path"].replace(os.sep, "/")
            key = next((k for k in colors if f"/{k}/" in norm), "")
            rgb = rgb1(row["sheet"]) if row["sheet"] else b""
            if len(rgb) != 3:
                okc = False
            elif key == "libA":
                okc = okc and rgb[0] > 140 and rgb[1] < 100 and rgb[2] < 100
            elif key == "libB":
                okc = okc and rgb[2] > 140 and rgb[0] < 100 and rgb[1] < 100
            else:
                okc = okc and key == "libC" and rgb[1] > 80 and rgb[0] < 100 and rgb[2] < 100
        r["473 each sheet shows its own item (colour match)"] = okc
    else:
        r["473 each sheet shows its own item (ffmpeg absent: colour check skipped)"] = True
    return r


def cli_usage_474_tests(w):
    """#474: bad flags/values exit 2 with a stderr message and no traceback."""
    r = {}
    lib, dest, plan_dir = f"{w}/c474lib", f"{w}/c474dest", f"{w}/c474plan"
    jpg(f"{lib}/undated.jpg")
    run_scan(lib, dest, plan_dir)
    plan_json = f"{plan_dir}/plan.json"
    journal = f"{w}/c474journal.jsonl"
    open(journal, "w", encoding="utf-8").close()
    cases = [
        ("recover --bogus", ["recover_dates.py", plan_dir, "--bogus"], "unknown option"),
        ("recover --noocr", ["recover_dates.py", plan_dir, "--noocr"], "unknown option"),
        ("recover --sheet", ["recover_dates.py", plan_dir, "--sheet"], "unknown option"),
        ("recover --tz missing", ["recover_dates.py", plan_dir, "--tz"],
         "--tz needs a timezone name"),
        ("recover --search missing", ["recover_dates.py", plan_dir, "--search"],
         "--search needs at least one"),
        ("recover --jobs abc", ["recover_dates.py", plan_dir, "--jobs", "abc"],
         "--jobs needs an integer"),
        ("recover --jobs 0", ["recover_dates.py", plan_dir, "--jobs", "0"],
         "--jobs must be >= 1"),
        ("recover --tz invalid", ["recover_dates.py", plan_dir, "--tz", "Not/AZone"], ""),
        ("scan --bogus", ["scan.py", lib, "--dest", dest, "--out", f"{w}/c474o2",
                          "--bogus"], "unknown option"),
        ("scan --min-age abc", ["scan.py", lib, "--dest", dest, "--out", f"{w}/c474o3",
                                "--min-age", "abc"], "--min-age needs a number"),
        ("scan --tz missing", ["scan.py", lib, "--dest", dest, "--out", f"{w}/c474o4",
                               "--tz"], "--tz needs a value"),
        ("scan --tz invalid", ["scan.py", lib, "--dest", dest, "--out", f"{w}/c474o5",
                               "--tz", "Not/AZone"], ""),
        ("scan --layout foo", ["scan.py", lib, "--dest", dest, "--out", f"{w}/c474o6",
                               "--layout", "foo"], "--layout must be year or keep"),
        ("apply --limit abc", ["apply.py", plan_json, "--limit", "abc"],
         "--limit needs an integer"),
        ("apply --limit missing", ["apply.py", plan_json, "--limit"],
         "--limit needs a value"),
        ("apply --mode foo", ["apply.py", plan_json, "--mode", "foo"],
         "--mode must be copy or move"),
        ("apply --mode missing", ["apply.py", plan_json, "--mode"],
         "--mode needs a value"),
        ("apply --jobs abc", ["apply.py", plan_json, "--jobs", "abc"],
         "--jobs needs an integer"),
        ("apply --jobs 0", ["apply.py", plan_json, "--jobs", "0"],
         "--jobs must be >= 1"),
        ("apply --bogus", ["apply.py", plan_json, "--bogus"], "unknown option"),
        ("undo --jobs 0", ["undo.py", journal, "--jobs", "0"], "--jobs must be >= 1"),
        ("undo --jobs abc", ["undo.py", journal, "--jobs", "abc"],
         "--jobs needs an integer"),
        ("undo --jobs missing", ["undo.py", journal, "--jobs"], "--jobs needs an integer"),
        ("undo --bogus", ["undo.py", journal, "--bogus"], "unknown option"),
    ]
    for label, argv, want in cases:
        p = sh([sys.executable, "-I", f"{SCRIPTS}/{argv[0]}"] + argv[1:], ok=False)
        combined = p.stdout + p.stderr
        r[f"474 {label} exits 2 without traceback"] = (
            p.returncode == 2 and "Traceback" not in combined
            and (not want or want in p.stderr))
    # valid flags keep working
    pr = sh([sys.executable, "-I", f"{SCRIPTS}/recover_dates.py", plan_dir,
             "--tz", TZ, "--no-ocr", "--jobs", "1"])
    pa = sh([sys.executable, "-I", f"{SCRIPTS}/apply.py", plan_json,
             "--mode", "copy", "--limit", "1", "--jobs", "1"])
    pu = sh([sys.executable, "-I", f"{SCRIPTS}/undo.py", journal,
             "--dry-run", "--jobs", "1"])
    r["474 valid flags still work (recover/apply/undo)"] = (
        pr.returncode == 0 and pa.returncode == 0 and pu.returncode == 0)
    return r


def declutter_skip_tests():
    """#638: organize scan never lists anything inside `_declutter/` (or `_sensivel/`)."""
    tmp = tempfile.mkdtemp(prefix="org_declskip_")
    ok = False
    try:
        lib = os.path.join(tmp, "lib")
        dest = os.path.join(tmp, "dest")
        os.makedirs(dest)
        jpg(os.path.join(lib, "ok.jpg"))
        exif(os.path.join(lib, "ok.jpg"), "-DateTimeOriginal=2020:01:02 03:04:05")
        os.makedirs(os.path.join(lib, "_declutter"), exist_ok=True)
        jpg(os.path.join(lib, "_declutter", "junk.jpg"))
        exif(os.path.join(lib, "_declutter", "junk.jpg"),
             "-DateTimeOriginal=2020:01:02 03:04:05")
        os.makedirs(os.path.join(lib, "_sensivel"), exist_ok=True)
        jpg(os.path.join(lib, "_sensivel", "secret.jpg"))
        exif(os.path.join(lib, "_sensivel", "secret.jpg"),
             "-DateTimeOriginal=2020:01:02 03:04:05")
        plan, _out = run_scan(lib, dest, os.path.join(tmp, "plan"))
        srcs = [o.get("src", "").replace("\\", "/") for o in plan.get("operations", [])]
        ok = True
        if not (any(s.endswith("ok.jpg") for s in srcs)
                and not any("/_declutter/" in s or "/_sensivel/" in s for s in srcs)):
            ok = False
            print(f"FAIL  organize skip: _declutter/_sensivel leaked into plan: {srcs}")
        else:
            print("PASS  organize skip: _declutter/_sensivel never listed")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    return ok


def date_priority_676_tests(w):
    """#676: Keys:CreationDate beats QuickTime/Track on re-encoded iPhone videos;
    Takeout title collisions never override per-file EXIF+JSON evidence."""
    r = {}
    # unit: Keys (with offset) vs QuickTime/CreateDate 29.7 h apart -> Keys kept
    sys.path.insert(0, SCRIPTS)
    import medialib as _ml
    tz = _ml.tzinfo(TZ)
    d = _ml.resolve_date("clip.mp4", {
        "Keys:CreationDate": "2025:09:18 10:07:34-04:00",
        "QuickTime:CreateDate": "2025:09:19 19:46:52",
        "Track1:MediaCreateDate": "2025:09:19 19:46:52"}, {}, None, tz, True)
    r["676 unit: Keys wins over QuickTime CreateDate (non whole-hour gap)"] = (
        str(d["datetime"]) == "2025-09-18 10:07:34"
        and d["source"] == "QuickTime Keys:CreationDate" and d["status"] == "ok"
        and any(f.startswith(_ml.KEYS_QT_RESOLVED_PREFIX) for f in d["flags"]))
    # unit: whole-hour (UTC/local) gap still goes to review, unchanged policy
    d2 = _ml.resolve_date("clip.mp4", {
        "Keys:CreationDate": "2025:09:18 10:07:34-04:00",
        "QuickTime:CreateDate": "2025:09:18 15:07:34"}, {}, None, tz, True)
    r["676 unit: whole-hour Keys vs QuickTime gap stays a tz conflict"] = (
        str(d2["datetime"]) == "2025-09-18 10:07:34" and d2["status"] == "low-confidence"
        and not any(f.startswith(_ml.KEYS_QT_RESOLVED_PREFIX) for f in d2["flags"]))
    # EXIF DTO sharing the Keys clock is protected too: consensus cannot pick
    # QuickTime/Track over the camera clock when Keys disagrees non-tz.
    d3 = _ml.resolve_date("clip.mp4", {
        "ExifIFD:DateTimeOriginal": "2025:09:18 10:07:34",
        "Keys:CreationDate": "2025:09:18 10:07:34-04:00",
        "QuickTime:CreateDate": "2025:09:19 19:46:52"}, {}, None, tz, True)
    r["676 unit: EXIF DTO + Keys clock beats QuickTime (no consensus override)"] = (
        str(d3["datetime"]) == "2025-09-18 10:07:34"
        and d3["source"] in ("EXIF DateTimeOriginal", "QuickTime Keys:CreationDate")
        and any(f.startswith(_ml.KEYS_QT_RESOLVED_PREFIX) for f in d3["flags"])
        and not any("corrected by consensus" in f for f in d3["flags"]))

    lib, dest = f"{w}/dp676lib", f"{w}/dp676dest"
    # video fixture: Keys 2025-09-18 10:07:34-04:00 vs all QuickTime/Track dates 2025-09-19 19:46:52
    vid(f"{lib}/v/apple_clip.mp4")
    exif(f"{lib}/v/apple_clip.mp4",
         "-Keys:CreationDate=2025:09:18 10:07:34-04:00",
         "-QuickTime:CreateDate=2025:09:19 19:46:52",
         "-Track1:TrackCreateDate=2025:09:19 19:46:52",
         "-Track1:TrackModifyDate=2025:09:19 19:46:52",
         "-Track1:MediaCreateDate=2025:09:19 19:46:52",
         "-Track1:MediaModifyDate=2025:09:19 19:46:52")
    # two JPEGs sharing one Takeout title, different EXIF and own JSON (both agree per file)
    for name, dto, jts in (("2025-05-10.jpg", "2025:02:10 11:02:36", "2025-02-10 14:02:36"),
                           ("2025-05-10(1).jpg", "2025:05:09 16:11:38", "2025-05-09 19:11:38")):
        jpg(f"{lib}/t/{name}")
        exif(f"{lib}/t/{name}", f"-DateTimeOriginal={dto}", "-OffsetTimeOriginal=-03:00")
        with open(f"{lib}/t/{name}.json", "w") as fh:
            json.dump({"title": "2025-05-10.jpg",
                       "photoTakenTime": {"timestamp": _ts(jts)}}, fh)
    out = f"{w}/dp676plan"
    plan, _stdout = run_scan(lib, dest, out)
    ops = {_rel(o["src"], lib): _rel(o["dst"], dest) for o in plan["operations"]}
    dates = {_rel(g["main"], lib): g["date"] for g in plan["groups"]}
    r["676 e2e: MP4 named from Keys:CreationDate (never QuickTime)"] = (
        ops.get("v/apple_clip.mp4") == "2025/2025-09-18_100734.mp4"
        and str(dates["v/apple_clip.mp4"]["datetime"]).startswith("2025-09-18 10:07:34")
        and any(f.startswith(_ml.KEYS_QT_RESOLVED_PREFIX)
                for f in dates["v/apple_clip.mp4"]["flags"]))
    r["676 e2e: two title-colliding JPEGs keep their own dates"] = (
        ops.get("t/2025-05-10.jpg") == "2025/2025-02-10_110236.jpg"
        and ops.get("t/2025-05-10(1).jpg") == "2025/2025-05-09_161138.jpg"
        and dates["t/2025-05-10.jpg"]["status"] == "ok"
        and dates["t/2025-05-10(1).jpg"]["status"] == "ok"
        and dates["t/2025-05-10.jpg"]["source"] == "EXIF DateTimeOriginal"
        and dates["t/2025-05-10(1).jpg"]["source"] == "EXIF DateTimeOriginal")
    summ = open(f"{out}/summary.txt", encoding="utf-8").read()
    r["676 summary: date conflicts resolved: 1 (keys vs quicktime)"] = (
        "date conflicts resolved: 1 (keys vs quicktime)" in summ)
    r["676 summary: title collisions split: 1"] = ("title collisions split: 1" in summ)
    r["676 title collision flag recorded on both units"] = (
        all(any(str(f).startswith(_ml.TITLE_COLLISION_PREFIX) for f in dates[k]["flags"])
            for k in ("t/2025-05-10.jpg", "t/2025-05-10(1).jpg")))
    rev = open(f"{out}/review.csv", encoding="utf-8").read()
    r["676 resolved conflict + title collision visible in review.csv"] = (
        "resolved: Keys:CreationDate preferred over QuickTime CreateDate" in rev
        and "title collision: Takeout title shared" in rev)
    # a title sibling without EXIF is flagged too (never dated from the shared title)
    lib3, dest3, out3 = f"{w}/dp676lib3", f"{w}/dp676dest3", f"{w}/dp676plan3"
    jpg(f"{lib3}/a.jpg")
    exif(f"{lib3}/a.jpg", "-DateTimeOriginal=2025:02:10 11:02:36", "-OffsetTimeOriginal=-03:00")
    with open(f"{lib3}/a.jpg.json", "w") as fh:
        json.dump({"title": "shared.jpg",
                   "photoTakenTime": {"timestamp": _ts("2025-02-10 14:02:36")}}, fh)
    jpg(f"{lib3}/b.jpg")  # no EXIF at all
    with open(f"{lib3}/b.jpg.json", "w") as fh:
        json.dump({"title": "shared.jpg",
                   "photoTakenTime": {"timestamp": _ts("2025-05-09 19:11:38")}}, fh)
    plan3, _o3 = run_scan(lib3, dest3, out3)
    d3map = {_rel(g["main"], lib3): g["date"] for g in plan3["groups"]}
    r["676 title collision: no-EXIF sibling is flagged, not dated silently"] = (
        all(any(str(f).startswith(_ml.TITLE_COLLISION_PREFIX)
                for f in d3map[k]["flags"]) for k in ("a.jpg", "b.jpg"))
        and "title collisions split: 1" in open(f"{out3}/summary.txt", encoding="utf-8").read())
    return r


def main():
    w = sys.argv[1] if len(sys.argv) > 1 else tempfile.mkdtemp(prefix="media-organize-tests-")
    os.makedirs(w, exist_ok=True)
    os.environ["XDG_CACHE_HOME"] = os.path.join(w, "xdg-cache")  # P7: never the real user cache
    if os.listdir(w):
        w = tempfile.mkdtemp(prefix="run-", dir=w)
    lib, dest = f"{w}/lib", f"{w}/dest"
    build(lib)
    os.makedirs(f"{dest}/2018")
    jpg(f"{dest}/2018/2018-08-08_080808.jpg", "white")  # pre-existing bare name
    plan, out = run_scan(lib, dest, f"{w}/plan")
    m = {_rel(o["src"], lib): _rel(o["dst"], dest) for o in plan["operations"]}
    long = "a_very_long_file_name_from_google_photos_takeout"
    expect = {
        "cam/A.jpg": "2020/2020-01-02_100000_0001.jpg",
        "cam/B.jpg": "2020/2020-01-02_100000_0002.jpg",
        "cam/C.JPG": "2020/2020-01-02_100005.jpg",
        "export/IMG_0001.JPG": "2019/2019-05-06_070809.jpg",
        "export/IMG_0001.xmp": "2019/2019-05-06_070809.xmp",
        "live/IMG_0100.JPG": "2021/2021-03-04_120000.jpg",
        "live/IMG_0100.MOV": "2021/2021-03-04_120000.mov",
        "vid/cam2009.mp4": "2009/2009-01-03_080439.mp4",
        "g/20090105_120000_ABCDEF12.mp4": "2009/2009-01-05_100000.mp4",
        "phone/VID_20140612_101530.mp4": "2014/2014-06-12_101530.mp4",
        "phone/VID_20140612_101530.xmp": "2014/2014-06-12_101530.xmp",
        "rec/RPReplay_Final1700000000.mp4": "_revisar/RPReplay_Final1700000000.mp4",
        "old/00000000-1111-2222-3333-444444444444.mp4": "_revisar/00000000-1111-2222-3333-444444444444.mp4",
        f"takeout/{long}(1).jpg": "2020/2020-09-13_092640.jpg",
        f"takeout/{long}.jpg.supplemental-met(1).json": "2020/2020-09-13_092640.jpg.json",
        "misc/scan.png": "_revisar/scan.png",
        "wa/IMG-20200315-WA0031.jpg": "_revisar/IMG-20200315-WA0031.jpg",
        "cam/D.jpg": "2018/2018-08-08_080808_0002.jpg",
    }
    fails = 0
    for src, want in expect.items():
        got = m.get(src)
        ok = got == want
        fails += not ok
        print(f"{'PASS' if ok else 'FAIL'}  {src:52s} -> {got}" + ("" if ok else f"   (expected {want})"))

    # overrides: the user approves dates for review items
    ov = f"{w}/overrides.csv"
    open(ov, "w").write("path,approved_datetime\n"
                        f"{lib}/rec/RPReplay_Final1700000000.mp4,2023-11-14 19:13:20\n"
                        f"{lib}/wa/IMG-20200315-WA0031.jpg,2020-03-15\n")
    plan2, _ = run_scan(lib, dest, f"{w}/plan2", ["--overrides", ov])
    m2 = {_rel(o["src"], lib): _rel(o["dst"], dest) for o in plan2["operations"]}
    for src, want in {"rec/RPReplay_Final1700000000.mp4": "2023/2023-11-14_191320.mp4",
                      "wa/IMG-20200315-WA0031.jpg": "2020/2020-03-15_000000.jpg"}.items():
        ok = m2.get(src) == want
        fails += not ok
        print(f"{'PASS' if ok else 'FAIL'}  override {src:43s} -> {m2.get(src)}")

    # refuse Photos library
    p = sh([sys.executable, "-I", f"{SCRIPTS}/scan.py", f"{w}/Photos Library.photoslibrary",
            "--dest", dest, "--out", f"{w}/p3"], ok=False)
    ok = p.returncode != 0 and "Photos library" in (p.stderr + p.stdout)
    fails += not ok
    print(f"{'PASS' if ok else 'FAIL'}  refuses to scan inside a .photoslibrary")

    # apply (copy) + undo
    before_src, before_dest = tree(lib), tree(dest)
    sh([sys.executable, "-I", f"{SCRIPTS}/apply.py", f"{w}/plan/plan.json", "--mode", "copy", "--apply"])
    after = tree(dest)
    after_names = {k.replace(os.sep, "/") for k in after}  # `/`-literals below match on every OS
    ok = tree(lib) == before_src and all(v in after_names for v in expect.values())
    fails += not ok
    print(f"{'PASS' if ok else 'FAIL'}  apply --mode copy: originals untouched, {len(after)} files in dest")
    p = sh([sys.executable, "-I", f"{SCRIPTS}/apply.py", f"{w}/plan/plan.json", "--apply"])
    ok = "applied: 0 group" in p.stdout
    fails += not ok
    print(f"{'PASS' if ok else 'FAIL'}  apply is idempotent (second run does nothing)")
    sh([sys.executable, "-I", f"{SCRIPTS}/undo.py", f"{w}/plan/journal.jsonl"])
    ok = tree(dest) == before_dest and os.path.isdir(dest)
    fails += not ok
    print(f"{'PASS' if ok else 'FAIL'}  undo (copy): destination back to its original state")

    # apply (move) + undo
    plan3, _ = run_scan(lib, dest, f"{w}/plan3")
    sh([sys.executable, "-I", f"{SCRIPTS}/apply.py", f"{w}/plan3/plan.json", "--mode", "move",
        "--set-file-date", "--apply"])
    moved_ok = not os.path.exists(f"{lib}/cam/A.jpg") and os.path.exists(f"{dest}/2020/2020-01-02_100000_0001.jpg")
    import datetime as dt
    t = os.stat(f"{dest}/2020/2020-01-02_100000_0001.jpg").st_mtime
    date_ok = dt.datetime.fromtimestamp(t).strftime("%Y-%m-%d %H:%M:%S") == "2020-01-02 10:00:00"
    sh([sys.executable, "-I", f"{SCRIPTS}/undo.py", f"{w}/plan3/journal.jsonl"])
    ok = moved_ok and date_ok and tree(lib) == before_src and tree(dest) == before_dest
    fails += not ok
    print(f"{'PASS' if ok else 'FAIL'}  apply --mode move (+file date) and undo restore everything")

    # stale plan is refused
    plan4, _ = run_scan(lib, dest, f"{w}/plan4")
    with open(f"{lib}/cam/C.JPG", "ab") as f:
        f.write(b"x")
    p = sh([sys.executable, "-I", f"{SCRIPTS}/apply.py", f"{w}/plan4/plan.json", "--apply"], ok=False)
    ok = p.returncode != 0 and "changed since scan" in p.stdout and tree(dest) == before_dest
    fails += not ok
    print(f"{'PASS' if ok else 'FAIL'}  apply refuses a stale plan (source changed)")

    # G1: plan.json carries schema 1 + tool; apply refuses missing/unknown schema
    planS, _ = run_scan(lib, dest, f"{w}/plan_schema")
    ok = planS.get("schema") == 1 and planS.get("tool") == "media-organize"
    fails += not ok
    print(f"{'PASS' if ok else 'FAIL'}  scan writes schema 1 + tool into plan.json")
    import copy as _copy
    noschema = _copy.deepcopy(planS)
    noschema.pop("schema", None)
    noschema.pop("tool", None)
    json.dump(noschema, open(f"{w}/plan_schema/plan_noschema.json", "w"))
    p = sh([sys.executable, "-I", f"{SCRIPTS}/apply.py",
            f"{w}/plan_schema/plan_noschema.json"], ok=False)
    ok = p.returncode != 0 and "schema" in (p.stderr + p.stdout) \
        and "scan.py" in (p.stderr + p.stdout) and tree(dest) == before_dest
    fails += not ok
    print(f"{'PASS' if ok else 'FAIL'}  apply refuses a plan without a schema key")
    future = _copy.deepcopy(planS)
    future["schema"] = 999
    json.dump(future, open(f"{w}/plan_schema/plan_future.json", "w"))
    p = sh([sys.executable, "-I", f"{SCRIPTS}/apply.py",
            f"{w}/plan_schema/plan_future.json"], ok=False)
    ok = p.returncode != 0 and "999" in (p.stderr + p.stdout) \
        and "update media-organize" in (p.stderr + p.stdout) and tree(dest) == before_dest
    fails += not ok
    print(f"{'PASS' if ok else 'FAIL'}  apply refuses a plan with an unknown schema")

    # ---------------- improvement loops (see DEVLOG.md) ----------------
    lib2, dest2 = f"{w}/lib2", f"{w}/dest2"
    # L1 Takeout bracket swap + an -edited copy must NOT borrow the original's json date
    jpg(f"{lib2}/t/image(1).jpg"); json.dump({"photoTakenTime": {"timestamp": "1500000000"}}, open(f"{lib2}/t/image.jpg(1).json", "w"))
    jpg(f"{lib2}/t/IMG_1234.jpg"); json.dump({"photoTakenTime": {"timestamp": "1400000000"}}, open(f"{lib2}/t/IMG_1234.jpg.supplemental-metadata.json", "w"))
    jpg(f"{lib2}/t/IMG_1234-edited.jpg")
    # L2 Dropbox-style name, plain counter name without metadata
    jpg(f"{lib2}/n/2012-11-02 23.58.26.jpg"); jpg(f"{lib2}/n/IMG_5555.JPG")
    # L3 camera clock reset (2000-01-01) with GPS time available; 1900 sentinel
    jpg(f"{lib2}/c/reset.jpg"); exif(f"{lib2}/c/reset.jpg", "-Make=Canon", "-DateTimeOriginal=2000:01:01 00:03:10",
                                     "-GPSDateStamp=2015:06:01", "-GPSTimeStamp=15:00:00")
    jpg(f"{lib2}/c/sentinel.jpg"); exif(f"{lib2}/c/sentinel.jpg", "-DateTimeOriginal=1900:01:01 00:00:00")
    # L4 Pixel milliseconds decide the order inside one second (names sort the other way)
    jpg(f"{lib2}/p/PXL_20230812_005706900.jpg"); jpg(f"{lib2}/p/PXL_20230812_005706100.jpg")
    # L5 WhatsApp same day, accepted with --accept-date-only, ordered by WA counter
    jpg(f"{lib2}/wa/IMG-20200315-WA0031.jpg"); jpg(f"{lib2}/wa/IMG-20200315-WA0002.jpg")
    # L9 Apple edited render + AAE travel with the original
    jpg(f"{lib2}/e/IMG_0200.JPG"); exif(f"{lib2}/e/IMG_0200.JPG", "-DateTimeOriginal=2022:02:02 02:02:02")
    jpg(f"{lib2}/e/IMG_E0200.JPG", "yellow"); open(f"{lib2}/e/IMG_O0200.AAE", "w").write("<plist/>")
    # L10 osxphotos sidecar IMG_0300.JPG.xmp with xmp:CreateDate without offset
    jpg(f"{lib2}/o/IMG_0300.JPG")
    open(f"{lib2}/o/IMG_0300.JPG.xmp", "w").write(
        '<x:xmpmeta xmlns:x="adobe:ns:meta/"><rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">'
        '<rdf:Description rdf:about="" xmlns:xmp="http://ns.adobe.com/xap/1.0/">'
        '<xmp:CreateDate>2017-07-07T07:07:07</xmp:CreateDate></rdf:Description></rdf:RDF></x:xmpmeta>')
    # L8 sparse stub (stands in for an iCloud placeholder) must be skipped, never read.
    # Needs a filesystem that reports holes as 0 blocks; without sparse-block reporting
    # (some filesystems allocate on truncate) the stub is dropped and L8 is skipped
    # instead of failing. On Windows there is no st_blocks at all: Windows Cloud
    # Files placeholders are covered instead by the st_file_attributes check in
    # scan.py is_placeholder (ICLOUD-WIN unit tests, #209).
    os.makedirs(f"{lib2}/cloud", exist_ok=True)
    l8_stub = f"{lib2}/cloud/IMG_9999.HEIC"
    with open(l8_stub, "wb") as f:
        f.truncate(5_000_000)
    l8_supported = getattr(os.stat(l8_stub), "st_blocks", 1) == 0
    if not l8_supported:
        print("SKIP L8 cloud placeholder (%s)" % _sparse_unsupported_reason())
        os.unlink(l8_stub)
    planA, _ = run_scan(lib2, dest2, f"{w}/planA", ["--accept-date-only"])
    mA = {_rel(o["src"], lib2): _rel(o["dst"], dest2) for o in planA["operations"]}
    ign = {_rel(i["path"], lib2): i["reason"] for i in planA["ignored"]}
    loops = {
        "L1 takeout bracket swap": mA.get("t/image(1).jpg") == "2017/2017-07-13_234000.jpg",
        "L1 bracket-swapped json travels": mA.get("t/image.jpg(1).json") == "2017/2017-07-13_234000.jpg.json",
        "L1 own json": mA.get("t/IMG_1234.jpg") == "2014/2014-05-13_135320.jpg",
        "L1 -edited copy does not borrow json": mA.get("t/IMG_1234-edited.jpg") == "_revisar/IMG_1234-edited.jpg",
        "L2 Dropbox name": mA.get("n/2012-11-02 23.58.26.jpg") == "2012/2012-11-02_235826.jpg",
        "L2 IMG_5555 is not a date": mA.get("n/IMG_5555.JPG") == "_revisar/IMG_5555.JPG",
        "L3 clock reset -> GPS time": mA.get("c/reset.jpg") == "2015/2015-06-01_120000.jpg",
        "L3 1900 sentinel -> review": mA.get("c/sentinel.jpg") == "_revisar/sentinel.jpg",
        "L4 PXL ms order (100 first)": mA.get("p/PXL_20230812_005706100.jpg") == "2023/2023-08-11_215706_0001.jpg"
                                       and mA.get("p/PXL_20230812_005706900.jpg") == "2023/2023-08-11_215706_0002.jpg",
        "L5 WhatsApp by counter": mA.get("wa/IMG-20200315-WA0002.jpg") == "2020/2020-03-15_000000_0001.jpg"
                                  and mA.get("wa/IMG-20200315-WA0031.jpg") == "2020/2020-03-15_000000_0002.jpg",
        "L9 edited render": mA.get("e/IMG_E0200.JPG") == "2022/2022-02-02_020202_edit.jpg",
        "L9 AAE travels": mA.get("e/IMG_O0200.AAE") == "2022/2022-02-02_020202.aae",
        "L10 osxphotos .JPG.xmp": mA.get("o/IMG_0300.JPG") == "2017/2017-07-07_070707.jpg"
                                  and mA.get("o/IMG_0300.JPG.xmp") == "2017/2017-07-07_070707.jpg.xmp",
        "L8 cloud placeholder skipped" + ("" if l8_supported else " (no sparse-block reporting: skipped)"):
            ("cloud/IMG_9999.HEIC" in ign and "cloud/IMG_9999.HEIC" not in mA) if l8_supported else True,
    }
    # L7 mapping.csv, L11 file dates preserved in copy mode
    sh([sys.executable, "-I", f"{SCRIPTS}/apply.py", f"{w}/planA/plan.json", "--apply"])
    src_t = os.stat(f"{lib2}/e/IMG_0200.JPG").st_mtime
    dst_t = os.stat(f"{dest2}/2022/2022-02-02_020202.jpg").st_mtime
    mp = open(f"{w}/planA/mapping.csv").read()
    loops["L7 mapping.csv with hashes"] = "IMG_0200.JPG" in mp and len(mp.splitlines()) == len(planA["operations"]) + 1
    loops["L11 file date preserved"] = abs(src_t - dst_t) < 1
    # L6 in-place: dest == source, names only change case -> no self-collision, move works
    lib3 = f"{w}/lib3"
    jpg(f"{lib3}/2024/2024-01-01_000000.JPG"); exif(f"{lib3}/2024/2024-01-01_000000.JPG", "-DateTimeOriginal=2024:01:01 00:00:00")
    planB, _ = run_scan(lib3, lib3, f"{w}/planB")
    opsB = [(_rel(o["src"], lib3), _rel(o["dst"], lib3)) for o in planB["operations"]]
    sh([sys.executable, "-I", f"{SCRIPTS}/apply.py", f"{w}/planB/plan.json", "--mode", "move", "--apply"])
    loops["L6 in-place case-only rename"] = opsB == [("2024/2024-01-01_000000.JPG", "2024/2024-01-01_000000.jpg")] \
        and os.listdir(f"{lib3}/2024") == ["2024-01-01_000000.jpg"]
    # L12 files still arriving (iCloud sync / Takeout extraction) are skipped by default
    lib4 = f"{w}/lib4"
    jpg(f"{lib4}/new.jpg"); exif(f"{lib4}/new.jpg", "-DateTimeOriginal=2024:05:05 05:05:05")
    p = sh([sys.executable, "-I", f"{SCRIPTS}/scan.py", lib4, "--dest", f"{w}/d4", "--out", f"{w}/plan4b"])
    p4 = json.load(open(f"{w}/plan4b/plan.json"))
    loops["L12 fresh files skipped (--min-age)"] = not p4["operations"] and "still syncing" in p4["ignored"][0]["reason"]
    # L12 old photo whose sidecar is still arriving: the whole group waits
    lib5 = f"{w}/lib5"
    jpg(f"{lib5}/IMG_0500.JPG"); exif(f"{lib5}/IMG_0500.JPG", "-DateTimeOriginal=2011:01:01 01:01:01")
    os.utime(f"{lib5}/IMG_0500.JPG", (1_300_000_000, 1_300_000_000))
    xmp_sidecar(f"{lib5}/IMG_0500.xmp", "2012-02-02T02:02:02-03:00")  # fresh
    sh([sys.executable, "-I", f"{SCRIPTS}/scan.py", lib5, "--dest", f"{w}/d5", "--out", f"{w}/plan5"])
    p5 = json.load(open(f"{w}/plan5/plan.json"))
    loops["L12 group waits for its fresh sidecar"] = not p5["operations"] and len(p5["ignored"]) == 2
    # L12 Takeout folder with a media file whose json is in another (missing) zip part
    jpg(f"{lib2}/t/IMG_7777.jpg")
    _, outA2 = run_scan(lib2, dest2 + "x", f"{w}/planA2")
    loops["L12 warns about missing Takeout json"] = "extract ALL Takeout zip parts" in outA2
    loops.update(sec_core_02_tests(w))
    loops.update(dedup_search_tests(w))
    loops.update(dedup_fixes_tests(w))
    loops.update(nsfw_tests(w))
    loops.update(dryrun_default_tests(w))
    loops.update(abbrev_287_tests())
    loops.update(google_unit_tests())
    loops.update(google_tests(w))
    loops.update(grouping_tests(w))
    loops.update(o22_at_names_and_live_window_tests(w))
    loops.update(g4_tests(w))
    loops.update(g5_tests(w))
    loops.update(g5_unit_exclusion(w))
    loops.update(wa_tests(w))
    loops.update(o18_wa_video_tests(w))
    loops.update(o19_takeout_renamed_wa_tests(w))
    loops.update(o23_consensus_vs_filename_tests(w))
    loops.update(wa_anchor_tests(w))
    loops.update(o20_copy_rule_all_camera_tags_tests(w))
    loops.update(utc_name_tests(w))
    loops.update(apple_tests(w))
    loops.update(apple_guide_tests())
    loops.update(docs_audit_tests())
    loops.update(z_offset_tests(w))
    loops.update(ambiguous_takeout_tests(w))
    loops.update(consensus_unit_tests())
    loops.update(consensus_tests(w))
    loops.update(o21_gps_and_quarter_hour_tests(w))
    loops.update(windows_native_tests())
    loops.update(unicode_console_tests(w))
    loops.update(icloud_win_tests(w))
    loops.update(x05_tag_tests())
    loops.update(o08_unit_tests())
    loops.update(o08_summary_tests(w))
    loops.update(takeout_parts_tests(w))
    loops.update(o17_takeout_n_tests(w))
    loops.update(x03_tests(w))
    loops.update(oprogress_tests(w))
    loops.update(opar_tests(w))
    loops.update(owal_tests(w))
    loops.update(redone_471_tests(w))
    loops.update(undo_wal_472_tests(w))
    loops.update(sheets_collision_473_tests(w))
    loops.update(cli_usage_474_tests(w))
    loops.update(xres_tests(w))
    loops.update(repair_backup_tests(w))
    loops.update(date_priority_676_tests(w))
    loops.update(review_ui_tests(w))
    for name, ok in loops.items():
        fails += not ok
        print(f"{'PASS' if ok else 'FAIL'}  {name}")
    if not all(loops.values()):
        for k, v in sorted(mA.items()):
            print("      ", k, "->", v)
        print("       ignored:", ign, "\n       in-place ops:", opsB)

    guard = subprocess.run([sys.executable, "-I", os.path.join(ROOT, "tests", "test_photos_guard.py")],
                           capture_output=True, text=True)
    print(guard.stdout, end="")
    fails += guard.returncode != 0
    incr = subprocess.run([sys.executable, "-I", os.path.join(ROOT, "tests", "test_incremental.py")],
                          capture_output=True, text=True)
    print(incr.stdout, end="")
    fails += incr.returncode != 0
    pguards = subprocess.run([sys.executable, "-I", os.path.join(ROOT, "tests", "test_path_guards.py")],
                             capture_output=True, text=True)
    print(pguards.stdout, end="")
    fails += pguards.returncode != 0
    jcompact = subprocess.run([sys.executable, "-I", os.path.join(ROOT, "tests", "test_journal_compact.py")],
                              capture_output=True, text=True)
    print(jcompact.stdout, end="")
    fails += jcompact.returncode != 0
    sec = subprocess.run([sys.executable, "-I", os.path.join(ROOT, "tests", "test_sec_core.py")],
                         capture_output=True, text=True)
    print(sec.stdout, end="")
    fails += sec.returncode != 0
    storage = subprocess.run([sys.executable, "-I", os.path.join(ROOT, "tests", "test_storage.py")],
                             capture_output=True, text=True)
    print(storage.stdout, end="")
    fails += storage.returncode != 0
    trash = subprocess.run([sys.executable, "-I", os.path.join(ROOT, "tests", "test_takeout_trash.py")],
                           capture_output=True, text=True)
    print(trash.stdout, end="")
    fails += trash.returncode != 0
    sysdirs = subprocess.run([sys.executable, "-I",
                              os.path.join(ROOT, "tests", "test_system_dirs.py")],
                             capture_output=True, text=True)
    print(sysdirs.stdout, end="")
    fails += sysdirs.returncode != 0
    minskip = subprocess.run([sys.executable, "-I",
                              os.path.join(ROOT, "tests", "test_min_age_skip.py")],
                             capture_output=True, text=True)
    print(minskip.stdout, end="")
    fails += minskip.returncode != 0
    fails += not declutter_skip_tests()
    mispair = subprocess.run([sys.executable, "-I",
                              os.path.join(ROOT, "tests", "test_takeout_mispair_595.py")],
                             capture_output=True, text=True)
    print(mispair.stdout, end="")
    if mispair.returncode != 0:
        print(mispair.stderr, end="")
    fails += mispair.returncode != 0
    offline = subprocess.run([sys.executable, "-I",
                              os.path.join(ROOT, "tests", "test_undo_offline_654.py")],
                             capture_output=True, text=True)
    print(offline.stdout, end="")
    if offline.returncode != 0:
        print(offline.stderr, end="")
    fails += offline.returncode != 0
    gopro = subprocess.run([sys.executable, "-I",
                            os.path.join(ROOT, "tests", "test_gopro_668.py")],
                           capture_output=True, text=True)
    print(gopro.stdout, end="")
    if gopro.returncode != 0:
        print(gopro.stderr, end="")
    fails += gopro.returncode != 0
    print(f"\n{fails} failure(s)   workdir: {w}")
    sys.exit(1 if fails else 0)


if __name__ == "__main__":
    main()
