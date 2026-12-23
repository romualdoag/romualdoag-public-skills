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
import shutil
import subprocess
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPTS = os.path.join(ROOT, "skills", "media-declutter", "scripts")
SCANNER = os.path.join(SCRIPTS, "declutter_scan.py")
sys.path.insert(0, SCRIPTS)
import medialib as ml  # noqa: E402
import review_ui as ru  # noqa: E402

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
    check("ui: batch group is class",
          ru.group_of("declutter", items[0]) == "junk-candidate",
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
        for _fname, _label in (
                ("test_eval_636.py", "DECLUTTER-EVAL (#636, test_eval_636.py)"),
                ("test_bakeoff_640.py",
                 "DECLUTTER-MODEL (#640, test_bakeoff_640.py)")):
            _proc = subprocess.run(
                [sys.executable, "-I", os.path.join(ROOT, "tests", _fname)],
                capture_output=True, text=True)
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
