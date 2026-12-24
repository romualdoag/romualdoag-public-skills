#!/usr/bin/env python3
"""Synthetic tests for media-declutter (DECLUTTER-SCAN-CORE #635).

Run: python3 -I plugins/media-declutter/tests/run_tests.py
No network, no real user files; fixtures are generated in a temp dir with
ffmpeg/exiftool. HOME/XDG_CACHE_HOME are redirected into the temp dir (P7).
"""
import csv
import hashlib
import json
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import time
import zlib

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPTS = os.path.join(ROOT, "skills", "media-declutter", "scripts")
SCANNER = os.path.join(SCRIPTS, "declutter_scan.py")
sys.path.insert(0, SCRIPTS)
import medialib as ml  # noqa: E402
import declutter_scan as dsmod  # noqa: E402
import pixels as pxmod  # noqa: E402
import review_ui as ru  # noqa: E402
import textclass as tcmod  # noqa: E402

FF = ["ffmpeg", "-nostdin", "-hide_banner", "-v", "error", "-y"]
passed = 0
failed = []


def check(name, cond, detail=""):
    global passed
    if cond:
        passed += 1
        print("ok   %s" % name)
    else:
        failed.append(name)
        print("FAIL %s %s" % (name, detail))


def sh(cmd, cwd=None):
    return subprocess.run(cmd, capture_output=True, text=True, cwd=cwd)


def old(path, minutes=90):
    t = time.time() - minutes * 60
    os.utime(path, (t, t))


def img(path, color="red"):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    r = sh(FF + ["-f", "lavfi", "-i", "color=%s:size=32x24" % color,
                 "-frames:v", "1", path])
    assert r.returncode == 0, r.stderr
    old(path)


def vid(path, dur=1):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    r = sh(FF + ["-f", "lavfi", "-i",
                 "testsrc2=size=64x48:rate=5:duration=%d" % dur,
                 "-c:v", "libx264", "-pix_fmt", "yuv420p", path])
    assert r.returncode == 0, r.stderr
    old(path)


def exif(path, *args):
    r = sh(["exiftool", "-overwrite_original", "-q", "-q"] + list(args) + [path])
    assert r.returncode == 0, r.stderr
    old(path)


def sha_tree(root):
    out = {}
    for dp, dns, fns in os.walk(root):
        dns.sort()
        for fn in sorted(fns):
            p = os.path.join(dp, fn)
            with open(p, "rb") as fh:
                out[os.path.relpath(p, root)] = hashlib.sha256(fh.read()).hexdigest()
    return out


def _sparse_base(work):
    """A temp dir on a filesystem reporting st_blocks == 0 for sparse files."""
    for cand in (tempfile.gettempdir(), "/tmp", "/dev/shm"):
        try:
            d = tempfile.mkdtemp(prefix="md-sparse-", dir=cand)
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


def scan_env(work, extra=None):
    home = os.path.join(work, "home")
    cache = os.path.join(work, "cache")
    os.makedirs(home, exist_ok=True)
    os.makedirs(cache, exist_ok=True)
    env = dict(os.environ)
    env["HOME"] = home
    env["XDG_CACHE_HOME"] = cache
    env["USERPROFILE"] = home
    if extra:
        env.update(extra)
    return env


def run_scan(root, out, work, extra=(), env_extra=None):
    roots = root if isinstance(root, (list, tuple)) else [root]
    cmd = [sys.executable, "-I", SCANNER] + list(roots) + ["--out", out,
           "--cache", "", "--min-age", "0"] + list(extra)
    return subprocess.run(cmd, capture_output=True, text=True, timeout=180,
                          env=scan_env(work, env_extra))


def out_text(out):
    parts = []
    for name in ("plan.json", "review.csv", "report.html", "summary.txt"):
        p = os.path.join(out, name)
        if os.path.isfile(p):
            with open(p, "r", encoding="utf-8", errors="replace") as fh:
                parts.append(fh.read())
    return "\n".join(parts)


def load_plan(out):
    with open(os.path.join(out, "plan.json"), encoding="utf-8") as fh:
        return json.load(fh)


def rows_by_base(out):
    plan = load_plan(out)
    return {os.path.basename(r["path"]): r for r in plan["rows"]}


def test_live_pair_absent_from_every_output(work):
    """DoD: Live Photo pair with and without ContentIdentifier never listed."""
    lib = os.path.join(work, "lib_live")
    img(os.path.join(lib, "with_cid", "IMG_1001.JPG"), "red")
    vid(os.path.join(lib, "with_cid", "IMG_1001.MOV"), 1)
    exif(os.path.join(lib, "with_cid", "IMG_1001.MOV"),
         "-Keys:ContentIdentifier=LIVE-CID-0001")
    img(os.path.join(lib, "no_cid", "IMG_2002.JPG"), "green")
    vid(os.path.join(lib, "no_cid", "IMG_2002.MOV"), 1)
    # a lone video carrying a Live ID is also fail-closed
    vid(os.path.join(lib, "lone", "IMG_3003.MOV"), 1)
    exif(os.path.join(lib, "lone", "IMG_3003.MOV"),
         "-Keys:ContentIdentifier=LIVE-CID-0002")
    out = os.path.join(work, "out_live")
    r = run_scan(lib, out, work)
    check("live: scan exits 0", r.returncode == 0, r.stderr[-500:])
    text = out_text(out)
    leaked = [n for n in ("IMG_1001", "IMG_2002", "IMG_3003",
                          "with_cid", "no_cid", "lone") if n in text]
    check("live: pair with/without CID and lone CID video absent from every output",
          not leaked, str(leaked))
    plan = load_plan(out)
    check("live: skipped_live_photo counted without listing names",
          plan["counts"]["skipped_live_photo"] >= 2
          and not plan["rows"], str(plan["counts"]))
    check("live: summary counts only (no live names)",
          "skipped live photo" in open(os.path.join(out, "summary.txt"),
                                       encoding="utf-8").read())


def test_markers_vetoes_signals(work):
    """DoD: EXIF/XMP UserComment screenshots listed; camera/plain/WA not."""
    lib = os.path.join(work, "lib_markers")
    img(os.path.join(lib, "exif_shot", "image_a.png"), "red")
    exif(os.path.join(lib, "exif_shot", "image_a.png"),
         "-UserComment=Screenshot")
    img(os.path.join(lib, "xmp_shot", "image_b.png"), "blue")
    exif(os.path.join(lib, "xmp_shot", "image_b.png"),
         "-XMP-exif:UserComment=Screenshot")
    img(os.path.join(lib, "plain", "image_c.png"), "green")
    img(os.path.join(lib, "camera", "cam.jpg"), "yellow")
    exif(os.path.join(lib, "camera", "cam.jpg"),
         "-Make=Canon", "-Model=Canon EOS", "-ExposureTime=1/125",
         "-FNumber=2.8")
    img(os.path.join(lib, "veto_marker", "cam_mark.png"), "purple")
    exif(os.path.join(lib, "veto_marker", "cam_mark.png"),
         "-Make=Canon", "-UserComment=Screenshot")
    img(os.path.join(lib, "gps_marker", "gps_mark.png"), "orange")
    exif(os.path.join(lib, "gps_marker", "gps_mark.png"),
         "-GPSLatitude=10", "-GPSLongitude=20", "-UserComment=Screenshot")
    img(os.path.join(lib, "fav_marker", "fav_mark.png"), "pink")
    exif(os.path.join(lib, "fav_marker", "fav_mark.png"),
         "-UserComment=Screenshot")
    with open(os.path.join(lib, "fav_marker", "fav_mark.png.xmp"), "w",
              encoding="utf-8") as fh:
        fh.write("<x:xmpmeta><rdf:Description xmp:Rating=\"5\"/>"
                 "</x:xmpmeta>\n")
    old(os.path.join(lib, "fav_marker", "fav_mark.png.xmp"))
    img(os.path.join(lib, "useful", "comprovante_123.png"), "cyan")
    exif(os.path.join(lib, "useful", "comprovante_123.png"),
         "-UserComment=Screenshot")
    img(os.path.join(lib, "people", "people_marker.png"), "magenta")
    exif(os.path.join(lib, "people", "people_marker.png"),
         "-UserComment=Screenshot")
    with open(os.path.join(lib, "people", "people_marker.png.json"), "w",
              encoding="utf-8") as fh:
        json.dump({"title": "people_marker.png",
                   "photoTakenTime": {"timestamp": "1704164645"},
                   "favorited": False, "people": ["Person A"],
                   "geoData": {"latitude": 0.0, "longitude": 0.0}}, fh)
    old(os.path.join(lib, "people", "people_marker.png.json"))
    img(os.path.join(lib, "wa", "IMG-20240102-WA0001.jpg"), "gray")
    img(os.path.join(lib, "wa_marker", "IMG-20240103-WA0002.png"), "white")
    exif(os.path.join(lib, "wa_marker", "IMG-20240103-WA0002.png"),
         "-UserComment=Screenshot")
    vid(os.path.join(lib, "rec", "RPReplay_Final1700000000.mp4"), 1)
    out = os.path.join(work, "out_markers")
    r = run_scan(lib, out, work)
    check("markers: scan exits 0", r.returncode == 0, r.stderr[-800:])
    rows = rows_by_base(out)
    a = rows.get("image_a.png")
    b = rows.get("image_b.png")
    check("marker: EXIF UserComment screenshot listed as junk-candidate/screenshot",
          a is not None and a["class"] == "junk-candidate"
          and a["subclass"] == "screenshot"
          and "usercomment_screenshot" in a["reasons"], str(a))
    check("marker: XMP UserComment screenshot listed as junk-candidate/screenshot",
          b is not None and b["class"] == "junk-candidate"
          and b["subclass"] == "screenshot", str(b))
    check("marker: plain PNG without marker is not listed by metadata",
          "image_c.png" not in rows, str(list(rows)))
    check("marker: camera photo is not listed", "cam.jpg" not in rows, str(list(rows)))
    check("veto: camera make/model overrides screenshot marker",
          "cam_mark.png" not in rows, str(rows.get("cam_mark.png")))
    check("veto: GPS overrides screenshot marker",
          "gps_mark.png" not in rows, str(rows.get("gps_mark.png")))
    check("veto: favorites XMP Rating=5 overrides screenshot marker",
          "fav_mark.png" not in rows, str(rows.get("fav_mark.png")))
    u = rows.get("comprovante_123.png")
    check("useful: useful-name hint downgrades marker to review",
          u is not None and u["class"] == "review"
          and any("useful_name_hint" in x for x in u["reasons"]), str(u))
    p = rows.get("people_marker.png")
    check("people tag: not a keep veto (still listed as candidate)",
          p is not None and p["class"] == "junk-candidate"
          and p["origin"] != "whatsapp", str(p))
    check("forbidden lone signal: WhatsApp-named photo without EXIF not listed",
          "IMG-20240102-WA0001.jpg" not in rows, str(list(rows)))
    w = rows.get("IMG-20240103-WA0002.png")
    check("origin: WhatsApp stored on a real candidate, not a lone signal",
          w is not None and w["origin"] == "whatsapp"
          and w["class"] == "junk-candidate", str(w))
    rec = rows.get("RPReplay_Final1700000000.mp4")
    check("screen recording: review + subclass + shared token reason",
          rec is not None and rec["class"] == "review"
          and rec["subclass"] == "screen_recording"
          and any(x.startswith("screen_recording_name:rpreplay")
                  for x in rec["reasons"]), str(rec))
    plan = load_plan(out)
    check("counts: classes and skipped counters present",
          set(("keep", "review", "junk-candidate", "skipped_placeholder",
               "skipped_live_photo", "skipped_sensitive")) <= set(plan["counts"]),
          str(plan["counts"]))
    check("privacy: summary + report carry no paths or names",
          all(n not in open(os.path.join(out, "summary.txt"), encoding="utf-8").read()
              and n not in open(os.path.join(out, "report.html"), encoding="utf-8").read()
              for n in ("image_a", "comprovante_123", "RPReplay", "cam_mark")),
          "leak in counts-only report")
    check("review.csv has no label column (nothing preselected)",
          "label" not in next(csv.reader(open(os.path.join(out, "review.csv"),
                                              encoding="utf-8"))),
          open(os.path.join(out, "review.csv"), encoding="utf-8").read()[:200])


def test_unit_grouping_sensitive_and_hashes(work):
    """Whole capture unit, media-sensitive exclusion, read-only tree hashes."""
    lib = os.path.join(work, "lib_unit")
    img(os.path.join(lib, "unit", "IMG_4000.png"), "red")
    exif(os.path.join(lib, "unit", "IMG_4000.png"), "-UserComment=Screenshot")
    xmp = os.path.join(lib, "unit", "IMG_4000.png.xmp")
    with open(xmp, "w", encoding="utf-8") as fh:
        fh.write("<x:xmpmeta><rdf:Description xmp:Label=\"Blue\"/>"
                 "</x:xmpmeta>\n")
    old(xmp)
    img(os.path.join(lib, "nsfw", "IMG_5000.nsfw.png"), "blue")
    exif(os.path.join(lib, "nsfw", "IMG_5000.nsfw.png"), "-UserComment=Screenshot")
    img(os.path.join(lib, "sensdir", "_sensivel", "IMG_6000.png"), "green")
    exif(os.path.join(lib, "sensdir", "_sensivel", "IMG_6000.png"),
         "-UserComment=Screenshot")
    before = sha_tree(lib)
    out = os.path.join(work, "out_unit")
    r = run_scan(lib, out, work)
    check("unit: scan exits 0", r.returncode == 0, r.stderr[-500:])
    after = sha_tree(lib)
    check("read-only: scanned tree hashes unchanged", before == after,
          "%d vs %d" % (len(before), len(after)))
    plan = load_plan(out)
    rows = rows_by_base(out)
    row = rows.get("IMG_4000.png")
    check("grouping: sidecar travels with the capture unit row",
          row is not None and len(row["members"]) == 1
          and len(row["sidecars"]) == 1
          and os.path.basename(row["sidecars"][0]) == "IMG_4000.png.xmp",
          str(row))
    check("sensitive: .nsfw marked unit never listed",
          "IMG_5000.nsfw.png" not in rows
          and plan["counts"]["skipped_sensitive"] >= 1,
          str(plan["counts"]))
    text = out_text(out)
    check("sensitive: _sensivel folder unit absent from every output",
          "IMG_6000" not in text and "_sensivel" not in text, "sensitive leak")


def test_organize_journal_recovers_names_and_dates(work):
    """media-organize journal recovers original name/date for organized files."""
    lib = os.path.join(work, "lib_journal")
    p = os.path.join(lib, "2024", "2024-01-02_030405.png")
    img(p, "red")
    exif(p, "-UserComment=Screenshot")
    journal = os.path.join(work, "journal.jsonl")
    orig = os.path.join(work, "orig", "comprovante_20240102_030405.png")
    with open(journal, "w", encoding="utf-8") as fh:
        fh.write(json.dumps({"action": "apply", "mode": "move",
                             "src": orig, "dst": p,
                             "sha256": "0" * 64,
                             "time": "2024-02-01T10:00:00"}) + "\n")
    out = os.path.join(work, "out_journal")
    r = run_scan(lib, out, work, extra=["--organize-journal", journal])
    check("journal: scan exits 0", r.returncode == 0, r.stderr[-500:])
    row = rows_by_base(out).get("2024-01-02_030405.png")
    check("journal: original name recovered",
          row is not None and row["original_name"]
          == "comprovante_20240102_030405.png", str(row))
    check("journal: useful hint from original name downgrades to review",
          row is not None and row["class"] == "review"
          and any("useful_name_hint" in x for x in row["reasons"]), str(row))
    check("journal: capture date recovered from original filename",
          row is not None and row["capture_date"] == "2024-01-02 03:04:05",
          str(row))


def test_placeholder_never_read_no_ffmpeg(work):
    """P1: placeholder 0 reads (exiftool/ffmpeg wrappers); v1 never calls ffmpeg."""
    sparse_base = _sparse_base(work)
    lib = os.path.join(sparse_base or work, "lib_ph")
    os.makedirs(lib, exist_ok=True)
    ph = os.path.join(lib, "PH.jpg")
    with open(ph, "wb"):
        pass
    os.truncate(ph, 2 << 20)  # sparse all-hole stub, like an undownloaded placeholder
    old(ph)
    ok = os.path.join(lib, "ok_marker.png")
    img(ok, "blue")
    exif(ok, "-UserComment=Screenshot")
    if not ml.is_placeholder(ph):
        check("placeholder: skipped (no sparse-capable filesystem here)", True)
        return
    wrap = os.path.join(work, "wrap")
    os.makedirs(wrap, exist_ok=True)
    log_exif = os.path.join(work, "exiftool.log")
    log_ff = os.path.join(work, "ffmpeg.log")
    real_exif = shutil.which("exiftool")
    real_ff = shutil.which("ffmpeg")
    for name, real, log in (("exiftool", real_exif, log_exif),
                            ("ffmpeg", real_ff, log_ff)):
        script = os.path.join(wrap, name)
        with open(script, "w", encoding="utf-8", newline="\n") as fh:
            fh.write("#!/bin/sh\n")
            fh.write('printf "%%s\\n" "$@" >> "$%s"\n'
                     % ("EXIFT_LOG" if name == "exiftool" else "FF_LOG"))
            fh.write('exec "%s" "$@"\n' % real)
        os.chmod(script, 0o755)
    env = {
        "PATH": wrap + os.pathsep + os.environ.get("PATH", ""),
        "EXIFT_LOG": log_exif, "FF_LOG": log_ff,
    }
    out = os.path.join(work, "out_ph")
    r = run_scan(lib, out, work, extra=["--min-age", "0"], env_extra=env)
    check("placeholder: scan exits 0", r.returncode == 0, r.stderr[-800:])
    ex_log = open(log_exif, encoding="utf-8").read() if os.path.isfile(log_exif) else ""
    ff_log = open(log_ff, encoding="utf-8").read() if os.path.isfile(log_ff) else ""
    check("placeholder: exiftool was invoked for the normal file (control)",
          "ok_marker.png" in ex_log, ex_log[:300])
    check("placeholder: placeholder path passed to exiftool 0 times (P1)",
          "PH.jpg" not in ex_log, ex_log[-400:])
    check("v1 no pixels: ffmpeg never invoked", ff_log.strip() == "", ff_log[:300])
    check("no fast2: exiftool never called with -fast2", "-fast2" not in ex_log,
          ex_log[-300:])
    text = out_text(out)
    check("placeholder: never listed, tree untouched",
          "PH.jpg" not in text and "ok_marker.png" in text, "placeholder leak")
    plan = load_plan(out)
    check("placeholder: whole unit counted as skipped placeholder",
          plan["counts"]["skipped_placeholder"] >= 1, str(plan["counts"]))
    check("exif tags: shared list untouched, extras are declutter-only",
          "UserComment" not in " ".join(ml.EXIF_TAGS)
          and all(t in plan["exif_tags"] for t in
                  ("-UserComment", "-ExposureTime", "-FNumber")),
          str(plan["exif_tags"]))
    if sparse_base:
        shutil.rmtree(sparse_base, ignore_errors=True)


def test_review_ui_profile_and_shared_tokens(work):
    """review_ui declutter profile works on the real review.csv; tokens shared."""
    lib = os.path.join(work, "lib_ui")
    img(os.path.join(lib, "shot.png"), "red")
    exif(os.path.join(lib, "shot.png"), "-UserComment=Screenshot")
    out = os.path.join(work, "out_ui")
    r = run_scan(lib, out, work)
    check("ui: scan exits 0", r.returncode == 0, r.stderr[-300:])
    prof, items = ru.load_review(os.path.join(out, "review.csv"))
    check("ui: review.csv auto-detects declutter profile",
          prof == "declutter" and len(items) == 1, "%s %d" % (prof, len(items)))
    check("ui: labels are keep/junk",
          ru.PROFILE_LABELS["declutter"].LABELS == ("keep", "junk"),
          str(ru.PROFILE_LABELS["declutter"].LABELS))
    check("ui: batch group combines class, origin and month/day burst",
          ru.group_of("declutter", items[0]) == "junk-candidate|unknown|sem-data",
          ru.group_of("declutter", items[0]))
    dedup_scripts = os.path.join(os.path.dirname(ROOT), "media-dedup",
                                 "skills", "media-dedup", "scripts")
    if os.path.isfile(os.path.join(dedup_scripts, "social_stamp.py")):
        sys.path.insert(0, dedup_scripts)
        import social_stamp as stamp
        check("tokens: social_stamp reuses shared screen-recording tokens",
              all(stamp.PLATFORM_TOKENS.get(t) == "screen_recording"
                  for t in ml.SCREEN_RECORDING_NAME_TOKENS),
              str(ml.SCREEN_RECORDING_NAME_TOKENS))
        check("tokens: shared helper matches screen-recording names",
              ml.screen_recording_name_token("Screen_Recording_1.mp4")
              == "screen_record"
              and ml.screen_recording_name_token("holiday.mp4") is None,
              str(ml.screen_recording_name_token("Screen_Recording_1.mp4")))
    src = open(SCANNER, encoding="utf-8").read()
    check("privacy: scanner has no network egress tokens",
          not any(tok in src for tok in ("urllib", "socket", "http://", "https://",
                                         "requests.")),
          "network token in declutter_scan.py")


def test_links_out_photoslibrary_and_edited_size(work):
    """Haiku findings: file links skipped, link root/out-library refused, size once."""
    outside = os.path.join(work, "outside_target", "outside_shot.png")
    img(outside, "red")
    exif(outside, "-UserComment=Screenshot")
    lib = os.path.join(work, "lib_links")
    img(os.path.join(lib, "ok_marker.png"), "blue")
    exif(os.path.join(lib, "ok_marker.png"), "-UserComment=Screenshot")
    link_ok = True
    try:
        os.symlink(outside, os.path.join(lib, "link_shot.png"))
    except (OSError, NotImplementedError):
        link_ok = False
    out = os.path.join(work, "out_links")
    r = run_scan(lib, out, work)
    check("links: scan exits 0", r.returncode == 0, r.stderr[-500:])
    if link_ok:
        rows = rows_by_base(out)
        check("links: symlinked media file not followed/read",
              "link_shot.png" not in rows
              and "outside_shot.png" not in rows
              and load_plan(out)["counts"]["skipped_link"] >= 1,
              str(rows.keys()))
        check("links: symlink target name absent from every output",
              "link_shot" not in out_text(out)
              and "outside_shot" not in out_text(out), "symlink leak")
        linkroot = os.path.join(work, "root_link_dir")
        os.symlink(lib, linkroot)
        out2 = os.path.join(work, "out_linkroot")
        r1 = run_scan(linkroot, out2, work)
        check("links: symlinked scan root refused with exit 1",
              r1.returncode == 1 and "REFUSED" in r1.stderr,
              "%s %s" % (r1.returncode, r1.stderr[-300:]))
    else:
        check("links: skipped (symlink unavailable)", True)
        check("links: symlink root skipped (symlink unavailable)", True)
        check("links: symlink outputs skipped (symlink unavailable)", True)
    out_lib = os.path.join(work, "Fake.photoslibrary", "plan")
    r_lib = run_scan(lib, out_lib, work)
    check("photoslibrary: --out inside *.photoslibrary refused (exit 1)",
          r_lib.returncode == 1 and "REFUSED" in r_lib.stderr
          and not os.path.exists(out_lib),
          "%s %s" % (r_lib.returncode, r_lib.stderr[-300:]))
    # edited variant must be counted once in size_bytes
    lib_e = os.path.join(work, "lib_edited")
    orig = os.path.join(lib_e, "IMG_7000.JPG")
    img(orig, "green")
    exif(orig, "-UserComment=Screenshot",
         "-DateTimeOriginal=2024:05:06 07:08:09")
    edited = os.path.join(lib_e, "IMG_7000-edited.JPG")
    shutil.copyfile(orig, edited)
    exif(edited, "-DateTimeOriginal=2024:05:06 07:08:09")
    out_e = os.path.join(work, "out_edited")
    r_e = run_scan(lib_e, out_e, work)
    check("edited: scan exits 0", r_e.returncode == 0, r_e.stderr[-300:])
    row = rows_by_base(out_e).get("IMG_7000.JPG")
    expected = os.path.getsize(orig) + os.path.getsize(edited)
    check("edited: unit row groups edited variant and size counts it once",
          row is not None and len(row["members"]) == 2
          and row["size_bytes"] == expected,
          str(row))


def test_overlap_missing_meta_crossdir_live_and_dates(work):
    """Haiku r2 findings: duplicate roots, fail-closed metadata, split Live, dates."""
    # 1. overlapping/nested roots must not duplicate rows/counts
    lib_o = os.path.join(work, "lib_overlap")
    img(os.path.join(lib_o, "sub", "shot1.png"), "red")
    exif(os.path.join(lib_o, "sub", "shot1.png"), "-UserComment=Screenshot")
    img(os.path.join(lib_o, "sub", "shot2.png"), "blue")
    exif(os.path.join(lib_o, "sub", "shot2.png"), "-UserComment=Screenshot")
    out_o = os.path.join(work, "out_overlap")
    r_o = run_scan([lib_o, os.path.join(lib_o, "sub")], out_o, work)
    check("overlap: scan exits 0", r_o.returncode == 0, r_o.stderr[-500:])
    plan_o = load_plan(out_o)
    check("overlap: nested roots produce one row per physical file",
          len(plan_o["rows"]) == 2 and plan_o["counts"]["units_total"] == 2
          and plan_o["counts"]["junk-candidate"] == 2,
          str((len(plan_o["rows"]), plan_o["counts"])))
    # 2. missing metadata fails closed (cannot verify keep vetoes)
    lib_m = os.path.join(work, "lib_nometa")
    img(os.path.join(lib_m, "shot.png"), "green")
    exif(os.path.join(lib_m, "shot.png"), "-UserComment=Screenshot")
    shim = os.path.join(work, "shim_empty")
    os.makedirs(shim, exist_ok=True)
    if os.name != "nt":
        with open(os.path.join(shim, "exiftool"), "w", encoding="utf-8",
                  newline="\n") as fh:
            fh.write("#!/bin/sh\nprintf '[]\\n'\n")
        os.chmod(os.path.join(shim, "exiftool"), 0o755)
        out_m = os.path.join(work, "out_nometa")
        r_m = run_scan(lib_m, out_m, work,
                       env_extra={"PATH": shim + os.pathsep + os.environ.get("PATH", "")})
        plan_m = load_plan(out_m) if r_m.returncode == 0 else {}
        check("metadata missing: unit skipped fail-closed, no row",
              r_m.returncode == 0 and not plan_m.get("rows")
              and plan_m.get("counts", {}).get("skipped_metadata", 0) >= 1,
              "%s %s" % (r_m.returncode, plan_m.get("counts")))
    else:
        check("metadata missing: skipped (POSIX shell shim only)", True)
    # 3. a same-stem video in a skipped folder still makes the still Live
    lib_c = os.path.join(work, "lib_cross_live")
    img(os.path.join(lib_c, "2023", "IMG_8000.JPG"), "red")
    exif(os.path.join(lib_c, "2023", "IMG_8000.JPG"), "-UserComment=Screenshot")
    vid(os.path.join(lib_c, "_duplicados", "IMG_8000.MOV"), 1)
    out_c = os.path.join(work, "out_cross_live")
    r_c = run_scan(lib_c, out_c, work)
    plan_c = load_plan(out_c)
    text_c = out_text(out_c)
    check("live fail-closed: same-stem video in skipped folder hides the still",
          r_c.returncode == 0 and not plan_c.get("rows")
          and plan_c["counts"]["skipped_live_photo"] >= 1
          and "IMG_8000" not in text_c,
          str(plan_c.get("counts")) + " " + r_c.stderr[-300:])
    # 4. capture_date is consistent (no UTC Z mixed into local EXIF dates)
    lib_d = os.path.join(work, "lib_dates")
    p_d = os.path.join(lib_d, "shot_takeout.png")
    img(p_d, "yellow")
    exif(p_d, "-UserComment=Screenshot")
    with open(os.path.join(lib_d, "shot_takeout.png.json"), "w",
              encoding="utf-8") as fh:
        json.dump({"title": "shot_takeout.png",
                   "photoTakenTime": {"timestamp": "1704164645"}}, fh)
    old(os.path.join(lib_d, "shot_takeout.png.json"))
    out_d = os.path.join(work, "out_dates")
    r_d = run_scan(lib_d, out_d, work)
    row_d = rows_by_base(out_d).get("shot_takeout.png")
    check("dates: Takeout-only time is not mixed into capture_date with a Z",
          r_d.returncode == 0 and row_d is not None
          and row_d["capture_date"] == "",
          str(row_d))


def test_usage_refusals_and_exit_codes(work):
    """Exit codes 0/1/2 are all produced and asserted (docs table contract)."""
    lib = os.path.join(work, "lib_exit")
    img(os.path.join(lib, "plain.png"), "red")
    out = os.path.join(work, "out_exit")
    r0 = run_scan(lib, out, work)
    check("exit 0: ok scan", r0.returncode == 0, r0.stderr[-300:])
    r2 = subprocess.run([sys.executable, "-I", SCANNER, lib],
                        capture_output=True, text=True, timeout=60,
                        env=scan_env(work))
    check("exit 2: missing --out is a usage error", r2.returncode == 2,
          str(r2.returncode))
    r2b = subprocess.run([sys.executable, "-I", SCANNER, lib, "--out", out,
                          "--no-such-flag"],
                         capture_output=True, text=True, timeout=60,
                         env=scan_env(work))
    check("exit 2: unknown flag is a usage error", r2b.returncode == 2,
          str(r2b.returncode))
    r1 = subprocess.run([sys.executable, "-I", SCANNER,
                         os.path.join(work, "no-such-root"),
                         "--out", out],
                        capture_output=True, text=True, timeout=60,
                        env=scan_env(work))
    check("exit 1: missing root is refused", r1.returncode == 1,
          str(r1.returncode))
    inside = os.path.join(lib, "plan_inside")
    r1b = run_scan(lib, inside, work)
    check("exit 1: --out inside scanned root is refused",
          r1b.returncode == 1 and not os.path.exists(inside),
          "%s exists=%s" % (r1b.returncode, os.path.exists(inside)))
    rhelp = subprocess.run([sys.executable, "-I", SCANNER, "--help"],
                           capture_output=True, text=True, timeout=60,
                           env=scan_env(work))
    check("help exits 0", rhelp.returncode == 0, str(rhelp.returncode))


# ---------------------------------------------------------------- OCR / pixels (#637 #639)
def _png_chunk(tag, data):
    body = struct.pack(">I", len(data)) + tag + data
    return body + struct.pack(">I", zlib.crc32(tag + data) & 0xffffffff)


def _png_write(path, rows):
    h = len(rows)
    w = len(rows[0]) // 3
    raw = b"".join(b"\x00" + bytes(r) for r in rows)
    blob = (b"\x89PNG\r\n\x1a\n"
            + _png_chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
            + _png_chunk(b"IDAT", zlib.compress(raw, 9))
            + _png_chunk(b"IEND", b""))
    with open(path, "wb") as fh:
        fh.write(blob)
    old(path)


def _solid(w, h, color):
    return [bytearray(bytes(color) * w) for _ in range(h)]


def _rect(rows, x0, y0, x1, y1, color):
    w = len(rows[0]) // 3
    x0 = max(0, x0)
    x1 = min(w, x1)
    y0 = max(0, y0)
    y1 = min(len(rows), y1)
    for y in range(y0, y1):
        for x in range(x0, x1):
            rows[y][3 * x:3 * x + 3] = bytes(color)


def _rows_grad(w, h, fn):
    rows = []
    for y in range(h):
        row = bytearray(w * 3)
        for x in range(w):
            c = fn(x, y, w, h)
            row[3 * x] = max(0, min(255, int(c[0])))
            row[3 * x + 1] = max(0, min(255, int(c[1])))
            row[3 * x + 2] = max(0, min(255, int(c[2])))
        rows.append(row)
    return rows


def _make_pixel_fixtures(lib, names=None):
    """Deterministic synthetic pixel fixtures (no user media, no network)."""
    os.makedirs(lib, exist_ok=True)
    want = set(names) if names else {
        "chat_layout.png", "flat_ui_page.png", "night_photo.png",
        "smooth_selfie.png", "video_call_screenshot.png",
        "screenshot_of_photo.png", "photo_sky_trees.png",
        "photo_warm_texture.png", "landscape_flat.png",
    }
    w, h = 360, 800
    if "chat_layout.png" in want:
        rows = _solid(w, h, (242, 242, 246))
        _rect(rows, 0, 0, w, int(h * 0.05), (28, 36, 54))
        _rect(rows, 16, 10, 80, 20, (230, 230, 235))
        _rect(rows, 280, 10, 340, 20, (230, 230, 235))
        for f in (0.14, 0.34, 0.54, 0.74):
            y0 = int(h * f)
            y1 = y0 + int(h * 0.08)
            _rect(rows, 24, y0, 210, y1, (70, 130, 240))
            for k in range(2):
                _rect(rows, 38, y0 + 14 + k * 18,
                      min(196, 38 + 110 + k * 20), y0 + 22 + k * 18,
                      (235, 240, 255))
        for f in (0.25, 0.45, 0.65, 0.85):
            y0 = int(h * f)
            y1 = y0 + int(h * 0.07)
            _rect(rows, 150, y0, 336, y1, (80, 200, 120))
            for k in range(2):
                _rect(rows, 164, y0 + 14 + k * 16,
                      min(322, 164 + 120 + k * 10), y0 + 22 + k * 16,
                      (235, 255, 240))
        _png_write(os.path.join(lib, "chat_layout.png"), rows)
    if "flat_ui_page.png" in want:
        rows = _solid(w, h, (250, 250, 252))
        _rect(rows, 0, 0, w, int(h * 0.09), (45, 85, 190))
        _rect(rows, 16, int(h * 0.025), 120, int(h * 0.045), (240, 240, 250))
        for i in range(5):
            y0 = int(h * (0.14 + i * 0.14))
            y1 = y0 + int(h * 0.10)
            _rect(rows, 20, y0, w - 20, y1, (225, 230, 240))
            _rect(rows, 36, y0 + 16, w - 120, y0 + 30, (90, 95, 110))
            _rect(rows, 36, y0 + 44, w - 180, y0 + 56, (140, 145, 160))
            _rect(rows, w - 70, y0 + 20, w - 40, y1 - 20, (60, 120, 220))
        _rect(rows, 0, h - int(h * 0.06), w, h, (235, 235, 240))
        for x0 in (40, 160, 280):
            _rect(rows, x0, h - int(h * 0.045), x0 + 60,
                  h - int(h * 0.025), (90, 95, 110))
        _png_write(os.path.join(lib, "flat_ui_page.png"), rows)
    if "night_photo.png" in want:
        import random
        rnd = random.Random(637)
        rows = _rows_grad(w, h, lambda x, y, ww, hh: (
            6 + 18 * y / hh + rnd.uniform(-1.5, 1.5),
            8 + 20 * y / hh + rnd.uniform(-1.5, 1.5),
            18 + 30 * y / hh + rnd.uniform(-1.5, 1.5)))
        _png_write(os.path.join(lib, "night_photo.png"), rows)
    if "smooth_selfie.png" in want:
        import math
        cx, cy = w * 0.5, h * 0.43

        def selfie(x, y, ww, hh):
            dx = (x - cx) / (ww * 0.36)
            dy = (y - cy) / (hh * 0.32)
            d = dx * dx + dy * dy
            if d <= 1:
                t = max(0.0, min(1.0, d))
                return (200 - 65 * t, 150 - 45 * t, 120 - 35 * t)
            t = min(1.0, math.sqrt((x - ww / 2) ** 2 + (y - hh / 2) ** 2)
                    / max(ww, hh) * 1.4)
            return (40 + 30 * t, 55 + 35 * t, 75 + 40 * t)
        _png_write(os.path.join(lib, "smooth_selfie.png"),
                   _rows_grad(w, h, selfie))
    if "video_call_screenshot.png" in want:
        rows = _solid(w, h, (18, 20, 24))
        _rect(rows, 0, 0, w, int(h * 0.06), (10, 12, 18))
        _rect(rows, 16, 12, 70, 24, (220, 220, 225))
        _rect(rows, w - 70, 12, w - 16, 24, (220, 220, 225))
        for i in range(2):
            for j in range(3):
                x0 = 16 + i * (w // 2 - 8)
                x1 = x0 + w // 2 - 24
                y0 = int(h * 0.10) + j * int(h * 0.24)
                y1 = y0 + int(h * 0.21)
                for y in range(y0, y1):
                    for x in range(x0, x1):
                        rx = (x - x0) / max(1, x1 - x0)
                        ry = (y - y0) / max(1, y1 - y0)
                        rows[y][3 * x:3 * x + 3] = bytes((
                            int(60 + 110 * rx), int(80 + 80 * ry),
                            int(100 + 90 * (1 - rx))))
                _rect(rows, x0, y1 - 18, x0 + 70, y1 - 6, (245, 245, 245))
        _rect(rows, 0, h - int(h * 0.10), w, h, (8, 10, 14))
        for i, x0 in enumerate((40, 120, 200, 280)):
            _rect(rows, x0, h - int(h * 0.07), x0 + 36,
                  h - int(h * 0.025),
                  (230, 230, 235) if i != 1 else (210, 60, 60))
        _png_write(os.path.join(lib, "video_call_screenshot.png"), rows)
    if "screenshot_of_photo.png" in want:
        import random
        rnd = random.Random(639)
        rows = _solid(w, h, (0, 0, 0))
        _rect(rows, 12, 10, 160, 24, (230, 230, 235))
        _rect(rows, w - 70, 10, w - 12, 24, (230, 230, 235))
        py0, py1 = int(h * 0.14), int(h * 0.78)
        for y in range(py0, py1):
            for x in range(12, w - 12):
                n = rnd.randint(-6, 6)
                rows[y][3 * x:3 * x + 3] = bytes((
                    max(0, min(255, int(40 + 180 * x / w) + n)),
                    max(0, min(255, int(50 + 120 * y / h) + n)),
                    max(0, min(255, int(90 + 90 * (x + y) / (w + h)) + n))))
        for x0 in (40, 140, 240):
            _rect(rows, x0, h - int(h * 0.07), x0 + 36,
                  h - int(h * 0.03), (230, 230, 235))
        _png_write(os.path.join(lib, "screenshot_of_photo.png"), rows)
    if "photo_sky_trees.png" in want:
        import random
        rnd = random.Random(55)
        rows = _rows_grad(w, h, lambda x, y, ww, hh: (
            110 + 60 * y / hh + rnd.uniform(-8, 8),
            140 + 50 * y / hh + rnd.uniform(-8, 8),
            190 + 40 * y / hh + rnd.uniform(-8, 8)))
        for _ in range(60):
            x0 = rnd.randint(0, w - 40)
            y0 = rnd.randint(int(h * 0.55), h - 20)
            _rect(rows, x0, y0, x0 + 30, y0 + 20,
                  (20 + rnd.randint(0, 30), 70 + rnd.randint(0, 40),
                   25 + rnd.randint(0, 20)))
        _png_write(os.path.join(lib, "photo_sky_trees.png"), rows)
    if "photo_warm_texture.png" in want:
        import random
        rnd = random.Random(56)
        rows = _rows_grad(w, h, lambda x, y, ww, hh: (
            200 - 40 * y / hh + rnd.uniform(-4, 4),
            120 - 30 * y / hh + rnd.uniform(-4, 4),
            60 + 20 * x / ww + rnd.uniform(-4, 4)))
        _png_write(os.path.join(lib, "photo_warm_texture.png"), rows)
    if "landscape_flat.png" in want:
        lw, lh = 800, 360
        rows = _solid(lw, lh, (250, 250, 252))
        _rect(rows, 0, 0, lw, 70, (45, 85, 190))
        for i in range(3):
            y0 = 100 + i * 80
            _rect(rows, 30, y0, lw - 30, y0 + 55, (225, 230, 240))
            _rect(rows, 50, y0 + 12, lw - 220, y0 + 26, (90, 95, 110))
            _rect(rows, lw - 160, y0 + 14, lw - 60, y0 + 42, (60, 120, 220))
        _png_write(os.path.join(lib, "landscape_flat.png"), rows)


_GLYPHS = {
    " ": ["00000"] * 7,
    "Z": ["11111", "00001", "00010", "00100", "01000", "10000", "11111"],
    "M": ["10001", "11011", "10101", "10101", "10001", "10001", "10001"],
    "A": ["01110", "10001", "10001", "11111", "10001", "10001", "10001"],
    "R": ["11110", "10001", "10001", "11110", "10100", "10010", "10001"],
    "K": ["10001", "10010", "10100", "11000", "10100", "10010", "10001"],
    "E": ["11111", "10000", "10000", "11110", "10000", "10000", "11111"],
    "6": ["00110", "01000", "10000", "11110", "10001", "10001", "01110"],
    "3": ["11111", "00010", "00100", "00010", "00001", "10001", "01110"],
    "7": ["11111", "00001", "00010", "00100", "01000", "01000", "01000"],
}


def _render_marker_png(path, text):
    """Render a marker string into a deterministic PNG (5x7 glyph pixels)."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    w, h = 360, 240
    rows = _solid(w, h, (255, 255, 255))
    scale = 4
    x = 20
    y = 80
    for ch in text:
        glyph = _GLYPHS.get(ch, _GLYPHS[" "])
        for gy, bits in enumerate(glyph):
            for gx, bit in enumerate(bits):
                if bit == "1":
                    _rect(rows, x + gx * scale, y + gy * scale,
                          x + (gx + 1) * scale, y + (gy + 1) * scale,
                          (0, 0, 0))
        x += 6 * scale
    _png_write(path, rows)


_FAKE_OCR_SRC = """#!__PY__
import json, os, sys
if "--list-langs" in sys.argv:
    sys.stdout.write("List of available languages (2):\\npor\\neng\\n")
    sys.exit(0)
img = sys.argv[1] if len(sys.argv) > 1 else ""
log = os.environ.get("FAKE_OCR_LOG")
if log:
    with open(log, "a", encoding="utf-8") as fh:
        fh.write(os.path.basename(img) + "\\n")
if os.environ.get("FAKE_OCR_FAIL") == "1":
    sys.exit(1)
mp = os.environ.get("FAKE_OCR_MAP")
data = {}
if mp and os.path.isfile(mp):
    try:
        with open(mp, encoding="utf-8") as fh:
            data = json.load(fh)
    except ValueError:
        data = {}
entry = data.get(os.path.basename(img)) or {"lines": []}
W = int(entry.get("w", 640))
H = int(entry.get("h", 480))
lines = entry.get("lines") or []
out = ["level\\tpage_num\\tblock_num\\tpar_num\\tline_num\\tword_num\\tleft\\ttop\\twidth\\theight\\tconf\\ttext",
       "1\\t1\\t0\\t0\\t0\\t0\\t0\\t0\\t%d\\t%d\\t-1\\t" % (W, H)]
n = max(1, len(lines))
for i, text in enumerate(lines, 1):
    top = int(H * (0.08 + 0.6 * i / max(n, 1)))
    left = int(W * 0.05)
    width = int(W * 0.8)
    height = max(1, int(H * 0.06))
    out.append("5\\t1\\t1\\t1\\t%d\\t1\\t%d\\t%d\\t%d\\t%d\\t90.0\\t%s"
               % (i, left, top, width, height, text))
sys.stdout.write("\\n".join(out) + "\\n")
"""


def _make_ocr_shim(work):
    path = os.path.join(work, "fake_tesseract")
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(_FAKE_OCR_SRC.replace("__PY__", sys.executable))
    os.chmod(path, 0o755)
    return path


def _stable_out(out):
    plan = load_plan(out)
    plan.pop("created", None)
    report = open(os.path.join(out, "report.html"), encoding="utf-8").read()
    report = re.sub(r"Gerado em [^<]+\.", "Gerado em TS.", report)
    return (plan, open(os.path.join(out, "review.csv"), encoding="utf-8").read(),
            open(os.path.join(out, "summary.txt"), encoding="utf-8").read(),
            report)


def test_textclass_unit_and_engine(work):
    """#637: keyword/shape classes stay in memory; ratio feature; engine probe."""
    cases = [
        ("COMPROVANTE DE PAGAMENTO PIX\nVALOR 42,00", "keep_suggested"),
        ("Receipt total 42 USD\nBooking reference ABC", "keep_suggested"),
        ("TRANSFERENCIA PIX", "keep_suggested"),
        ("10:21 oi\n10:22 tudo bem\n10:23 blz", "chat"),
        ("10:21\n10:22\n10:23\ndigitando...", "chat"),
        ("typing...\nlast seen today", "chat"),
        ("10:21\n10:22\n10:23\nCOMPROVANTE PIX 42", "review"),
        ("settings display brightness", "screenshot_other"),
    ]
    for text, want in cases:
        got = tcmod.classify_text(text)["category"]
        check("ocr textclass: %r -> %s" % (text.split("\n")[0][:18], want),
              got == want, got)
    tsv = ("level\tpage_num\tblock_num\tpar_num\tline_num\tword_num\tleft\ttop\t"
           "width\theight\tconf\ttext\n"
           "1\t1\t0\t0\t0\t0\t0\t0\t1000\t1000\t-1\t\n"
           "5\t1\t1\t1\t1\t1\t100\t100\t500\t200\t92.0\tCOMPROVANTE\n")
    res = tcmod.classify_tsv(tsv)
    check("ocr tsv: text-area ratio computed, only category/ratio returned",
          res["category"] == "keep_suggested"
          and abs(res["text_area_ratio"] - 0.1) < 0.001
          and set(res) == {"category", "text_area_ratio"}, str(res))
    eng, why = tcmod.detect_engine({"PATH": "",
                                    "DECLUTTER_TESSERACT": os.path.join(work, "nope")})
    check("ocr engine: explicit missing binary reported honestly",
          eng is None and isinstance(why, str) and why, str((eng, why)))
    check("heic: never ocr/pixel eligible",
          not tcmod.is_ocr_eligible_path("x.heic")
          and not tcmod.is_ocr_eligible_path("x.HEIF")
          and not pxmod.is_pixel_eligible_path("x.heic")
          and dsmod._unit_ocr_eligible(
              {"members": [os.path.join(work, "a.heic")]}) is False
          and dsmod._unit_pixel_eligible(
              {"members": [os.path.join(work, "a.heic")]}) is False)
    srcs = [open(p, encoding="utf-8").read() for p in (
        os.path.join(SCRIPTS, "textclass.py"),
        os.path.join(SCRIPTS, "pixels.py"), SCANNER)]
    check("privacy/network: new modules have no egress tokens or shell=True",
          all(not any(tok in s for tok in ("urllib", "socket", "http://",
                                           "https://", "requests.", "shell=True"))
              for s in srcs), "network/shell token in ocr/pixels/scanner")
    if os.name != "nt":
        shim = _make_ocr_shim(work)
        eng, why = tcmod.detect_engine({
            "PATH": os.environ.get("PATH", ""),
            "DECLUTTER_TESSERACT": shim})
        check("ocr engine: shim probe selects por+eng languages",
              eng is not None and eng.get("langs") == ["por", "eng"],
              str((eng, why)))
        map_path = os.path.join(work, "unit_ocr_map.json")
        with open(map_path, "w", encoding="utf-8") as fh:
            json.dump({"unit_chat.png": {
                "w": 1000, "h": 1000,
                "lines": ["10:21", "10:22", "10:23"]}}, fh)
        unit_img = os.path.join(work, "unit_chat.png")
        img(unit_img, "white")
        saved = os.environ.get("FAKE_OCR_MAP")
        os.environ["FAKE_OCR_MAP"] = map_path
        try:
            got = tcmod.classify_image(unit_img, engine=eng)
        finally:
            if saved is None:
                os.environ.pop("FAKE_OCR_MAP", None)
            else:
                os.environ["FAKE_OCR_MAP"] = saved
        check("ocr image: shim classification returns category + ratio only",
              got is not None and got["category"] == "chat"
              and got["text_area_ratio"] > 0
              and set(got) == {"category", "text_area_ratio"}, str(got))
    else:
        check("ocr engine: shim probe skipped (POSIX shebang only)", True)
        check("ocr image: shim classification skipped (POSIX only)", True)


def test_ocr_scan_categories_and_marker_privacy(work):
    """#637 DoD: receipt in chat -> review; marker string never persisted."""
    if os.name == "nt":
        check("ocr scan: skipped (POSIX shim unavailable)", True)
        return
    shim = _make_ocr_shim(work)
    lib = os.path.join(work, "lib_ocr")
    entries = {
        "receipt_chat.png": ["10:21", "10:22", "10:23", "COMPROVANTE PIX 42"],
        "chat_only.png": ["10:21", "10:22", "10:23", "digitando"],
        "receipt_only.png": ["COMPROVANTE DE PAGAMENTO", "VALOR 42"],
        "other_only.png": ["settings", "display", "brightness"],
        "comprovante_10.png": ["10:21", "10:22", "10:23"],
    }
    mapping = {}
    for name, lines in entries.items():
        p = os.path.join(lib, name)
        img(p, "red")
        exif(p, "-UserComment=Screenshot")
        mapping[name] = {"w": 640, "h": 480, "lines": lines}
    map_path = os.path.join(work, "ocr_map.json")
    with open(map_path, "w", encoding="utf-8") as fh:
        json.dump(mapping, fh)
    log_path = os.path.join(work, "ocr_invoked.log")
    env = {"DECLUTTER_TESSERACT": shim, "FAKE_OCR_MAP": map_path,
           "FAKE_OCR_LOG": log_path}
    out = os.path.join(work, "out_ocr")
    r = run_scan(lib, out, work, extra=["--ocr"], env_extra=env)
    check("ocr scan: exits 0", r.returncode == 0, r.stderr[-500:])
    rows = rows_by_base(out)
    rc = rows.get("receipt_chat.png")
    check("ocr DoD: receipt inside a chat gives review",
          rc is not None and rc["class"] == "review"
          and rc["subclass"] == "chat"
          and "ocr_review" in rc["reasons"]
          and rc.get("ocr_class") == "review"
          and (rc.get("features") or {}).get("text_area_ratio", 0) > 0, str(rc))
    co = rows.get("chat_only.png")
    check("ocr: chat-only marked screenshot -> junk-candidate/chat",
          co is not None and co["class"] == "junk-candidate"
          and co["subclass"] == "chat" and "ocr_chat" in co["reasons"], str(co))
    ro = rows.get("receipt_only.png")
    check("ocr: receipt -> review keep_suggested, never junk",
          ro is not None and ro["class"] == "review"
          and ro["subclass"] == "screenshot"
          and "ocr_keep_suggested" in ro["reasons"], str(ro))
    oo = rows.get("other_only.png")
    check("ocr: no match -> screenshot_other review, not junk",
          oo is not None and oo["class"] == "review"
          and oo["subclass"] == "screenshot"
          and "ocr_screenshot_other" in oo["reasons"], str(oo))
    uc = rows.get("comprovante_10.png")
    check("ocr: useful name hint + chat stays review (never junk)",
          uc is not None and uc["class"] == "review"
          and uc["subclass"] == "chat"
          and any(x.startswith("useful_name_hint:") for x in uc["reasons"])
          and "ocr_chat" in uc["reasons"], str(uc))
    plan = load_plan(out)
    check("ocr metrics: analyzed + category counters in plan/counts",
          plan["counts"].get("ocr_analyzed") == 5
          and plan["counts"].get("ocr_review") == 1
          and plan["counts"].get("ocr_chat") == 2
          and plan["counts"].get("ocr_keep_suggested") == 1
          and plan["counts"].get("ocr_screenshot_other") == 1,
          str({k: v for k, v in plan["counts"].items() if k.startswith("ocr_")}))
    text = out_text(out)
    check("ocr privacy: category ids only, no OCR text persisted",
          "COMPROVANTE DE PAGAMENTO" not in text
          and "digitando" not in text and "brightness" not in text
          and "ocr_analyzed" in text, "OCR text leaked to output")
    check("ocr reports: counts-only summary/report mention OCR counters",
          "OCR categories" in open(os.path.join(out, "summary.txt"),
                                   encoding="utf-8").read()
          and "OCR:" in open(os.path.join(out, "report.html"),
                             encoding="utf-8").read()
          and all(n not in open(os.path.join(out, "summary.txt"),
                                encoding="utf-8").read()
                  and n not in open(os.path.join(out, "report.html"),
                                    encoding="utf-8").read()
                  for n in entries), "OCR report leaked names")

    # Marker string rendered in an image must never appear in output/cache/log.
    lib2 = os.path.join(work, "lib_ocr_marker")
    marker_png = os.path.join(lib2, "render_marker.png")
    _render_marker_png(marker_png, "ZZMARKER637")
    exif(marker_png, "-UserComment=Screenshot")
    mapping2 = {"render_marker.png": {
        "w": 360, "h": 240,
        "lines": ["ZZMARKER637", "comprovante pix"]}}
    map2 = os.path.join(work, "ocr_map2.json")
    with open(map2, "w", encoding="utf-8") as fh:
        json.dump(mapping2, fh)
    log2 = os.path.join(work, "ocr_marker.log")
    cache_file = os.path.join(work, "ocr_cache.sqlite")
    out2 = os.path.join(work, "out_ocr_marker")
    env2 = {"DECLUTTER_TESSERACT": shim, "FAKE_OCR_MAP": map2,
            "FAKE_OCR_LOG": log2}
    r2 = run_scan(lib2, out2, work,
                  extra=["--ocr", "--cache", cache_file], env_extra=env2)
    check("ocr marker: scan exits 0 and shim was invoked",
          r2.returncode == 0 and os.path.isfile(log2)
          and "render_marker.png" in open(log2, encoding="utf-8").read(),
          r2.stderr[-300:])
    marker = "ZZMARKER637"
    leak = marker in out_text(out2) or marker in (r2.stdout + r2.stderr)
    if os.path.isfile(cache_file):
        leak = leak or marker in open(cache_file, "rb").read().decode("latin-1")
    check("ocr marker: rendered marker string absent from output/cache/log",
          not leak, "marker string leaked")


def test_missing_engine_ffmpeg_parity(work):
    """#637/#639 DoD: missing engine/tool -> one warning, exit 0, same output."""
    lib = os.path.join(work, "lib_parity")
    img(os.path.join(lib, "shot.png"), "red")
    exif(os.path.join(lib, "shot.png"), "-UserComment=Screenshot")
    img(os.path.join(lib, "plain.png"), "blue")
    out_def = os.path.join(work, "out_parity_def")
    r0 = run_scan(lib, out_def, work)
    check("parity: default scan exits 0", r0.returncode == 0, r0.stderr[-300:])
    out_ocr = os.path.join(work, "out_parity_ocr")
    r1 = run_scan(lib, out_ocr, work, extra=["--ocr"],
                  env_extra={"DECLUTTER_TESSERACT": os.path.join(work, "no-tess")})
    check("parity: --ocr missing engine exits 0 with one warning",
          r1.returncode == 0
          and r1.stderr.count("OCR requested but unavailable") == 1,
          "%s %r" % (r1.returncode, r1.stderr[-300:]))
    check("parity: no-engine run output identical to flag off",
          _stable_out(out_def) == _stable_out(out_ocr),
          "output differs when OCR engine is missing")
    p_ocr = load_plan(out_ocr)
    check("parity: missing engine leaves options/counts unchanged",
          "ocr" not in p_ocr["options"]
          and not any(k.startswith("ocr_") for k in p_ocr["counts"]),
          str(p_ocr["options"]))
    out_px = os.path.join(work, "out_parity_px")
    r2 = run_scan(lib, out_px, work, extra=["--pixels"],
                  env_extra={"DECLUTTER_FFMPEG": os.path.join(work, "no-ffmpeg")})
    check("parity: --pixels missing ffmpeg exits 0 with one warning",
          r2.returncode == 0
          and r2.stderr.count("pixel probing requested but ffmpeg unavailable") == 1,
          "%s %r" % (r2.returncode, r2.stderr[-300:]))
    check("parity: missing ffmpeg output identical to flag off",
          _stable_out(out_def) == _stable_out(out_px),
          "output differs when ffmpeg is missing")
    p_px = load_plan(out_px)
    check("parity: missing ffmpeg leaves options/counts unchanged",
          "pixels" not in p_px["options"]
          and not any(k.startswith("pixel_") for k in p_px["counts"]),
          str(p_px["options"]))
    check("parity: default rows have no OCR/pixel fields",
          all("features" not in row and "ocr_class" not in row
              for row in load_plan(out_def)["rows"]),
          "default output grew opt-in fields")


def _wrap_tool_logs(work, tag):
    """Logging exiftool/ffmpeg wrappers in PATH (POSIX; no user media)."""
    wrap = os.path.join(work, "wrap_" + tag)
    os.makedirs(wrap, exist_ok=True)
    log_exif = os.path.join(work, "exif_%s.log" % tag)
    log_ff = os.path.join(work, "ff_%s.log" % tag)
    real_exif = shutil.which("exiftool")
    real_ff = shutil.which("ffmpeg")
    for name, real, log in (("exiftool", real_exif, log_exif),
                            ("ffmpeg", real_ff, log_ff)):
        script = os.path.join(wrap, name)
        with open(script, "w", encoding="utf-8", newline="\n") as fh:
            fh.write("#!/bin/sh\n")
            fh.write('printf "%%s\\n" "$@" >> "$%s"\n'
                     % ("EXIFT_LOG" if name == "exiftool" else "FF_LOG"))
            fh.write('exec "%s" "$@"\n' % real)
        os.chmod(script, 0o755)
    return {
        "PATH": wrap + os.pathsep + os.environ.get("PATH", ""),
        "EXIFT_LOG": log_exif, "FF_LOG": log_ff,
    }, log_exif, log_ff


def test_pixels_scan_fixtures_review_only(work):
    """#639 DoD: synthetic fixtures flagged as review only; photos not flagged."""
    lib = os.path.join(work, "lib_px")
    _make_pixel_fixtures(lib)
    out = os.path.join(work, "out_px")
    r = run_scan(lib, out, work, extra=["--pixels"])
    check("pixels: scan exits 0", r.returncode == 0, r.stderr[-800:])
    rows = rows_by_base(out)
    positives = ("chat_layout.png", "flat_ui_page.png",
                 "video_call_screenshot.png", "screenshot_of_photo.png")
    negatives = ("night_photo.png", "smooth_selfie.png",
                 "photo_sky_trees.png", "photo_warm_texture.png")
    for name in positives:
        row = rows.get(name)
        check("pixels: %s -> review screenshot with pixel reason" % name,
              row is not None and row["class"] == "review"
              and row["subclass"] == "screenshot"
              and "pixel_screenshot" in row["reasons"]
              and isinstance((row.get("features") or {}).get("top8_coverage"),
                             (int, float)), str(row))
    for name in negatives:
        check("pixels: %s not flagged (dark/smooth/photo)" % name,
              name not in rows, str(rows.get(name)))
    check("pixels: landscape flat screen skipped by portrait aspect >= 1.95",
          "landscape_flat.png" not in rows
          and "landscape_flat.png" not in out_text(out), "landscape flagged")
    plan = load_plan(out)
    c = plan["counts"]
    check("pixels metrics: probed/flagged counters and no junk rows",
          c.get("pixel_probed") == 8 and c.get("pixel_flagged") == 4
          and c.get("review") == 4 and c.get("junk-candidate") == 0
          and c.get("keep_no_signal") == 5 and c.get("units_total") == 9,
          str(c))
    check("pixels: tier only adds review rows (never junk by itself)",
          all(row["class"] == "review" for row in plan["rows"])
          and all("pixel_screenshot" in row["reasons"]
                  for row in plan["rows"]), str([r["class"] for r in plan["rows"]]))
    check("pixels: review.csv header unchanged, no label column",
          next(csv.reader(open(os.path.join(out, "review.csv"),
                               encoding="utf-8"))) == [
              "path", "class", "subclass", "reasons", "origin",
              "capture_date", "size_bytes"],
          open(os.path.join(out, "review.csv"), encoding="utf-8").read()[:200])
    summary = open(os.path.join(out, "summary.txt"), encoding="utf-8").read()
    report = open(os.path.join(out, "report.html"), encoding="utf-8").read()
    check("pixels reports: counts-only (no paths/names), metrics present",
          all(n not in summary and n not in report
              for n in positives + negatives + ("landscape_flat",))
          and "pixel probes" in summary and "pixels:" in report,
          "pixel report leaked names or lacks metrics")

    # Learned screen sizes from marker-confirmed files (no hard-coded table).
    lib2 = os.path.join(work, "lib_px_learned")
    _make_pixel_fixtures(lib2, names=["chat_layout.png"])
    chat = os.path.join(lib2, "chat_layout.png")
    ref = os.path.join(lib2, "ref_marked.png")
    shutil.copyfile(chat, ref)
    old(ref)
    exif(ref, "-UserComment=Screenshot")
    out2 = os.path.join(work, "out_px_learned")
    r2 = run_scan(lib2, out2, work, extra=["--pixels"])
    rows2 = rows_by_base(out2)
    refrow = rows2.get("ref_marked.png")
    chatrow = rows2.get("chat_layout.png")
    check("pixels learned: marker-confirmed dims become a learned screen size",
          r2.returncode == 0 and refrow is not None
          and refrow["class"] == "junk-candidate"
          and chatrow is not None
          and chatrow.get("features", {}).get("learned_screen_size") is True
          and "pixel_learned_screen_size" in chatrow["reasons"]
          and load_plan(out2)["counts"].get("pixel_learned_sizes") == 1
          and load_plan(out2)["counts"].get(
              "pixel_learned_screen_size_matches") == 1,
          str((refrow, chatrow, load_plan(out2)["counts"])))
    px_src = open(os.path.join(SCRIPTS, "pixels.py"), encoding="utf-8").read()
    check("pixels: no hard-coded resolution table",
          not any(tok in px_src for tok in
                  ("1080", "2400", "1920", "1170", "1284", "2778", "2340")),
          "hard-coded resolution in pixels.py")
    check("pixels: EXIF orientation swaps dims for aspect and learned sizes",
          dsmod._first_image_dims([{"ImageWidth": 4000, "ImageHeight": 3000,
                                    "Orientation": 6}]) == (3000, 4000)
          and dsmod._first_image_dims([{"ImageWidth": 4000, "ImageHeight": 3000,
                                        "Orientation": "Horizontal (normal)"}])
          == (4000, 3000), "orientation ignored")


def test_flags_heic_live_placeholder_safety(work):
    """HEIC metadata-only, Live untouched, placeholder 0 reads with flags on."""
    # Real HEIC (if ffmpeg has libx265) must not be pixel-probed.
    lib = os.path.join(work, "lib_flags")
    _make_pixel_fixtures(lib, names=["flat_ui_page.png"])
    heic_path = os.path.join(lib, "screen.heic")
    r_enc = sh(["ffmpeg", "-nostdin", "-hide_banner", "-v", "error", "-y",
                "-f", "lavfi", "-i", "color=white:size=360x800",
                "-frames:v", "1", "-c:v", "libx265",
                "-x265-params", "log-level=error", "-pix_fmt", "yuv420p",
                "-f", "mp4", "-brand", "heic", heic_path])
    heic_ok = r_enc.returncode == 0 and os.path.isfile(heic_path)
    if heic_ok:
        old(heic_path)
    if os.name != "nt":
        env, log_exif, log_ff = _wrap_tool_logs(work, "flags")
        shim = _make_ocr_shim(work)
        log_ocr = os.path.join(work, "ocr_flags.log")
        map_empty = os.path.join(work, "ocr_map_empty.json")
        with open(map_empty, "w", encoding="utf-8") as fh:
            json.dump({}, fh)
        env.update({"DECLUTTER_TESSERACT": shim, "FAKE_OCR_MAP": map_empty,
                    "FAKE_OCR_LOG": log_ocr})
        out = os.path.join(work, "out_flags")
        r = run_scan(lib, out, work, extra=["--pixels", "--ocr"],
                     env_extra=env)
        check("flags: HEIC + normal scan exits 0", r.returncode == 0,
              r.stderr[-500:])
        ff_log = open(log_ff, encoding="utf-8").read() if os.path.isfile(log_ff) else ""
        ocr_log = open(log_ocr, encoding="utf-8").read() if os.path.isfile(log_ocr) else ""
        rows = rows_by_base(out)
        c = load_plan(out)["counts"]
        if heic_ok:
            check("heic: never pixel-probed with --pixels (metadata-only)",
                  "screen.heic" not in ff_log and "screen.heic" not in rows
                  and c.get("pixel_probed") == 1,
                  "%s %s" % (c.get("pixel_probed"), ff_log[-200:]))
        else:
            check("heic: ffmpeg lacks libx265 encoder; eligibility covered by unit check", True)
        check("flags: unmarked image probed once, OCR refines pixel screenshot row",
              rows.get("flat_ui_page.png") is not None
              and rows["flat_ui_page.png"]["class"] == "review"
              and "ocr_screenshot_other" in rows["flat_ui_page.png"]["reasons"]
              and "flat_ui_page.png" in ff_log
              and "flat_ui_page.png" in ocr_log
              and "screen.heic" not in ocr_log
              and c.get("ocr_analyzed") == 1,
              "%s %s %s" % (c.get("ocr_analyzed"), ocr_log, rows))
    else:
        check("flags: heic wrapper checks skipped (POSIX wrapper only)", True)
        check("flags: unmarked probe/OCR checks skipped (POSIX only)", True)

    # Live Photo pair is never OCR'd or pixel-probed, even with both flags.
    lib_live = os.path.join(work, "lib_flags_live")
    img(os.path.join(lib_live, "IMG_9001.JPG"), "red")
    exif(os.path.join(lib_live, "IMG_9001.JPG"), "-UserComment=Screenshot")
    vid(os.path.join(lib_live, "IMG_9001.MOV"), 1)
    exif(os.path.join(lib_live, "IMG_9001.MOV"),
         "-Keys:ContentIdentifier=LIVE-FLAGS-1")
    if os.name != "nt":
        env2, _le, log_ff2 = _wrap_tool_logs(work, "live")
        shim2 = _make_ocr_shim(work)
        log_o2 = os.path.join(work, "ocr_live.log")
        env2.update({"DECLUTTER_TESSERACT": shim2, "FAKE_OCR_LOG": log_o2,
                     "FAKE_OCR_MAP": map_empty})
        out_l = os.path.join(work, "out_flags_live")
        rl = run_scan(lib_live, out_l, work, extra=["--pixels", "--ocr"],
                      env_extra=env2)
        txt = out_text(out_l)
        ff2 = open(log_ff2, encoding="utf-8").read() if os.path.isfile(log_ff2) else ""
        ocr2 = open(log_o2, encoding="utf-8").read() if os.path.isfile(log_o2) else ""
        cl = load_plan(out_l)["counts"]
        check("flags: Live Photo absent and never OCR/pixel-probed",
              rl.returncode == 0 and "IMG_9001" not in txt
              and cl.get("skipped_live_photo", 0) >= 1
              and cl.get("pixel_probed") == 0 and cl.get("ocr_analyzed") == 0
              and ff2.strip() == "" and ocr2.strip() == "",
              "%s %r %r" % (cl, ff2[:200], ocr2[:200]))
    else:
        check("flags: Live Photo flags check skipped (POSIX wrapper only)", True)

    # P1: placeholder never read by exiftool/ffmpeg even with --pixels --ocr.
    sparse_base = _sparse_base(work)
    if sparse_base and os.name != "nt":
        lib_ph = os.path.join(sparse_base, "lib_flags_ph")
        os.makedirs(lib_ph, exist_ok=True)
        ph = os.path.join(lib_ph, "PH.jpg")
        with open(ph, "wb"):
            pass
        os.truncate(ph, 2 << 20)
        old(ph)
        _make_pixel_fixtures(lib_ph, names=["flat_ui_page.png"])
        env3, log_e3, log_f3 = _wrap_tool_logs(work, "ph")
        out3 = os.path.join(work, "out_flags_ph")
        r3 = run_scan(lib_ph, out3, work, extra=["--pixels"], env_extra=env3)
        el = open(log_e3, encoding="utf-8").read() if os.path.isfile(log_e3) else ""
        fl = open(log_f3, encoding="utf-8").read() if os.path.isfile(log_f3) else ""
        check("pixels P1: placeholder never passed to exiftool/ffmpeg",
              r3.returncode == 0 and ml.is_placeholder(ph)
              and "PH.jpg" not in el and "PH.jpg" not in fl
              and "flat_ui_page.png" in fl
              and load_plan(out3)["counts"].get("pixel_probed") == 1,
              "%s %r %r" % (r3.returncode, el[-200:], fl[-200:]))
        shutil.rmtree(sparse_base, ignore_errors=True)
    else:
        check("pixels P1: placeholder check skipped (no sparse fs/POSIX)", True)


def test_ocr_failure_and_pixel_chat_stay_review(work):
    """Haiku review: OCR failure demotes to review; pixel-only chat stays review."""
    if os.name == "nt":
        check("ocr failure/pixel chat: skipped (POSIX shim unavailable)", True)
        return
    shim = _make_ocr_shim(work)
    map_empty = os.path.join(work, "ocr_fail_map.json")
    with open(map_empty, "w", encoding="utf-8") as fh:
        json.dump({}, fh)
    lib = os.path.join(work, "lib_ocr_fail")
    p = os.path.join(lib, "receipt_shot.png")
    img(p, "red")
    exif(p, "-UserComment=Screenshot")
    out = os.path.join(work, "out_ocr_fail")
    r = run_scan(lib, out, work, extra=["--ocr"], env_extra={
        "DECLUTTER_TESSERACT": shim, "FAKE_OCR_MAP": map_empty,
        "FAKE_OCR_FAIL": "1"})
    rows = rows_by_base(out)
    row = rows.get("receipt_shot.png")
    c = load_plan(out)["counts"]
    check("ocr failure: marked screenshot demoted to review with ocr_failed",
          r.returncode == 0 and row is not None
          and row["class"] == "review"
          and "ocr_failed" in row["reasons"]
          and c.get("ocr_failed") == 1 and c.get("ocr_analyzed") == 0,
          "%s %s" % (row, c))
    lib2 = os.path.join(work, "lib_px_ocr_chat")
    _make_pixel_fixtures(lib2, names=["chat_layout.png"])
    map_chat = os.path.join(work, "ocr_px_chat_map.json")
    with open(map_chat, "w", encoding="utf-8") as fh:
        json.dump({"chat_layout.png": {
            "w": 360, "h": 800,
            "lines": ["10:21", "10:22", "10:23", "digitando"]}}, fh)
    out2 = os.path.join(work, "out_px_ocr_chat")
    r2 = run_scan(lib2, out2, work, extra=["--pixels", "--ocr"],
                  env_extra={"DECLUTTER_TESSERACT": shim,
                             "FAKE_OCR_MAP": map_chat})
    rows2 = rows_by_base(out2)
    chat = rows2.get("chat_layout.png")
    check("pixel-only chat + OCR stays review (never junk-candidate)",
          r2.returncode == 0 and chat is not None
          and chat["class"] == "review"
          and chat["subclass"] == "chat"
          and "pixel_screenshot" in chat["reasons"]
          and "ocr_chat" in chat["reasons"]
          and load_plan(out2)["counts"].get("junk-candidate") == 0,
          str(chat))


def test_real_ocr_engine_optional(work):
    """Real local engine smoke test when available (honest skip otherwise)."""
    eng, why = tcmod.detect_engine()
    if not eng:
        check("real ocr: skipped (engine unavailable: %s)" % str(why)[:60], True)
        return
    lib = os.path.join(work, "lib_real_ocr")
    p = os.path.join(lib, "marker.png")
    _render_marker_png(p, "ZZMARKER637")
    exif(p, "-UserComment=Screenshot")
    out = os.path.join(work, "out_real_ocr")
    r = run_scan(lib, out, work, extra=["--ocr"])
    check("real ocr: scan exits 0", r.returncode == 0, r.stderr[-500:])
    txt = out_text(out)
    plan = load_plan(out)
    ok = "ZZMARKER637" not in txt and "ZZMARKER637" not in (r.stdout + r.stderr)
    for row in plan["rows"]:
        if row.get("ocr_class"):
            ok = ok and row["ocr_class"] in tcmod.CATEGORIES
            ok = ok and isinstance((row.get("features") or {}).get(
                "text_area_ratio"), (int, float))
    check("real ocr: marker string absent from all outputs", ok,
          "marker leaked or OCR fields malformed")
    check("real ocr: engine name/langs recorded when active",
          plan["options"].get("ocr") is True
          and plan["options"].get("ocr_engine") == "tesseract"
          and isinstance(plan["options"].get("ocr_langs"), list),
          str(plan["options"]))


def run_all():
    work = tempfile.mkdtemp(prefix="media-declutter-tests-")
    try:
        test_live_pair_absent_from_every_output(work)
        test_markers_vetoes_signals(work)
        test_unit_grouping_sensitive_and_hashes(work)
        test_organize_journal_recovers_names_and_dates(work)
        test_placeholder_never_read_no_ffmpeg(work)
        test_review_ui_profile_and_shared_tokens(work)
        test_links_out_photoslibrary_and_edited_size(work)
        test_overlap_missing_meta_crossdir_live_and_dates(work)
        test_usage_refusals_and_exit_codes(work)
        test_textclass_unit_and_engine(work)
        test_ocr_scan_categories_and_marker_privacy(work)
        test_missing_engine_ffmpeg_parity(work)
        test_pixels_scan_fixtures_review_only(work)
        test_flags_heic_live_placeholder_safety(work)
        test_ocr_failure_and_pixel_chat_stay_review(work)
        test_real_ocr_engine_optional(work)
        for _fname, _label in (
                ("test_eval_636.py", "DECLUTTER-EVAL (#636, test_eval_636.py)"),
                ("test_bakeoff_640.py",
                 "DECLUTTER-MODEL (#640, test_bakeoff_640.py)"),
                ("test_apply_638.py",
                 "DECLUTTER-REVIEW-APPLY (#638, test_apply_638.py)"),
                ("test_video_641.py", "DECLUTTER-VIDEO (#641, test_video_641.py)"),
                ("test_learn_643.py", "DECLUTTER-LEARN (#643, test_learn_643.py)")):
            _proc = subprocess.run(
                [sys.executable, "-I", os.path.join(ROOT, "tests", _fname)],
                capture_output=True, text=True, timeout=600)
            print(_proc.stdout, end="")
            if _proc.returncode != 0 and _proc.stderr:
                print(_proc.stderr, end="")
            check(_label, _proc.returncode == 0,
                  (_proc.stderr or _proc.stdout)[-500:])
    finally:
        shutil.rmtree(work, ignore_errors=True)
    print("\n%d checks, %d failed" % (passed + len(failed), len(failed)))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(run_all())
