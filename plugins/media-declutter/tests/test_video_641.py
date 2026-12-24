#!/usr/bin/env python3
"""Synthetic tests for DECLUTTER-VIDEO (#641).

Run: python3 -I plugins/media-declutter/tests/test_video_641.py
No network, no real user files; fixtures are generated in a temp dir with
ffmpeg/exiftool.  HOME/XDG_CACHE_HOME are redirected into the temp dir (P7).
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
PLUGIN = os.path.dirname(HERE)
SCRIPTS = os.path.join(PLUGIN, "skills", "media-declutter", "scripts")
SCANNER = os.path.join(SCRIPTS, "declutter_scan.py")
sys.path.insert(0, SCRIPTS)
import clip_origin as co  # noqa: E402
import clip_scan as cs  # noqa: E402
import declutter_learn as dl  # noqa: E402
import medialib as ml  # noqa: E402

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


def exif(path, *args):
    r = sh(["exiftool", "-overwrite_original", "-q", "-q"] + list(args) + [path])
    assert r.returncode == 0, r.stderr
    old(path)


def img(path, color="red"):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    r = sh(FF + ["-f", "lavfi", "-i", "color=%s:size=32x24" % color,
                 "-frames:v", "1", path])
    assert r.returncode == 0, r.stderr
    old(path)


def static_video(path, dur=3, color="blue", tone=True):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    cmd = FF + ["-f", "lavfi", "-i",
                "color=c=%s:size=160x120:rate=5:duration=%d" % (color, dur)]
    if tone:
        cmd += ["-f", "lavfi", "-i", "sine=frequency=440:duration=%d" % dur,
                "-c:a", "aac", "-shortest"]
    cmd += ["-c:v", "libx264", "-pix_fmt", "yuv420p", path]
    r = sh(cmd)
    assert r.returncode == 0, r.stderr
    old(path)


def moving_video(path, dur=3, size="64x48"):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    r = sh(FF + ["-f", "lavfi", "-i",
                 "testsrc2=size=%s:rate=5:duration=%d" % (size, dur),
                 "-c:v", "libx264", "-pix_fmt", "yuv420p", path])
    assert r.returncode == 0, r.stderr
    old(path)


def pillar_video(path, dur=3):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    r = sh(FF + ["-f", "lavfi", "-i",
                 "testsrc2=size=64x120:rate=5:duration=%d" % dur,
                 "-vf", "pad=160:120:(ow-iw)/2:0:black",
                 "-c:v", "libx264", "-pix_fmt", "yuv420p", path])
    assert r.returncode == 0, r.stderr
    old(path)


def slideshow_video(path, dur_each=1):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    colors = ("black", "white", "red", "green")
    cmd = FF[:]
    for c in colors:
        cmd += ["-f", "lavfi", "-i",
                "color=c=%s:size=64x48:rate=5:duration=%d" % (c, dur_each)]
    cmd += ["-filter_complex",
            "[0:v][1:v][2:v][3:v]concat=n=4:v=1:a=0",
            "-c:v", "libx264", "-pix_fmt", "yuv420p", path]
    r = sh(cmd)
    assert r.returncode == 0, r.stderr
    old(path)


def rotated_video(path):
    base = path + ".base.mp4"
    moving_video(base, 1, size="320x180")
    r = sh(FF + ["-display_rotation", "90", "-i", base, "-c", "copy", path])
    try:
        os.unlink(base)
    except OSError:
        pass
    if r.returncode != 0:
        return False
    old(path)
    return True


def noisy_video(path, dur=3):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    r = sh(FF + ["-f", "lavfi", "-i",
                 "color=c=gray:size=160x120:rate=5:duration=%d" % dur,
                 "-vf", "noise=alls=10:allf=t", "-c:v", "libx264",
                 "-pix_fmt", "yuv420p", path])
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
    cmd = [sys.executable, "-I", SCANNER] + list(roots) + [
        "--out", out, "--cache", "", "--min-age", "0"] + list(extra)
    return subprocess.run(cmd, capture_output=True, text=True, timeout=240,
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
    return {os.path.basename(r["path"]): r for r in load_plan(out)["rows"]}


def _stable_out(out):
    plan = load_plan(out)
    plan.pop("created", None)
    summary = open(os.path.join(out, "summary.txt"), encoding="utf-8").read()
    report = open(os.path.join(out, "report.html"), encoding="utf-8").read()
    import re
    report = re.sub(r"Gerado em [^<]+\.", "Gerado em TS.", report)
    return plan, open(os.path.join(out, "review.csv"), encoding="utf-8").read(), \
        summary, report


FAKE_TESS = r'''#!__PY__
import json, os, sys
if "--list-langs" in sys.argv:
    sys.stdout.write("List of available languages (2):\neng\npor\n")
    sys.exit(0)
log = os.environ.get("FAKE_CLIP_OCR_LOG")
if log:
    with open(log, "a", encoding="utf-8") as fh:
        fh.write("invoked\n")
texts = json.loads(os.environ.get("FAKE_CLIP_OCR_TEXTS", "[]"))
count_path = os.environ.get("FAKE_CLIP_OCR_COUNT")
idx = 0
if count_path and os.path.isfile(count_path):
    try:
        idx = int(open(count_path, encoding="utf-8").read().strip() or "0")
    except ValueError:
        idx = 0
if count_path:
    with open(count_path, "w", encoding="utf-8") as fh:
        fh.write(str(idx + 1))
text = texts[idx] if idx < len(texts) else ""
lines = [ln for ln in text.split("\n") if ln]
out = ["level\tpage_num\tblock_num\tpar_num\tline_num\tword_num\tleft\ttop\twidth\theight\tconf\ttext",
       "1\t1\t0\t0\t0\t0\t0\t0\t1000\t1000\t-1\t"]
for i, ln in enumerate(lines, 1):
    out.append("5\t1\t1\t1\t%d\t1\t100\t%d\t800\t60\t90.0\t%s"
               % (i, 100 + 80 * i, ln))
sys.stdout.write("\n".join(out) + "\n")
'''

FAKE_FF = r'''#!/bin/sh
if [ -n "$FAKE_FF_LOG" ]; then
  printf "%s\n" "$@" >> "$FAKE_FF_LOG"
fi
exec "__REAL_FF__" "$@"
'''


def make_ocr_shim(work, name="fake_tess"):
    if os.name == "nt":
        # Windows cannot execute a shebang script directly: write the Python
        # shim plus a .cmd launcher (the OS runs .cmd batch files natively).
        py = os.path.join(work, name + ".py")
        with open(py, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(FAKE_TESS.replace("__PY__", sys.executable))
        cmd = os.path.join(work, name + ".cmd")
        with open(cmd, "w", encoding="utf-8", newline="\r\n") as fh:
            fh.write('@echo off\r\n"%s" "%s" %%*\r\n' % (sys.executable, py))
        return cmd
    path = os.path.join(work, name)
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(FAKE_TESS.replace("__PY__", sys.executable))
    os.chmod(path, 0o755)
    return path


def make_ff_wrapper(work, name="ffwrap"):
    real = shutil.which("ffmpeg")
    if os.name == "nt":
        cmd = os.path.join(work, name + ".cmd")
        with open(cmd, "w", encoding="utf-8", newline="\r\n") as fh:
            fh.write('@echo off\r\n'
                     'if defined FAKE_FF_LOG echo(%*>>"%FAKE_FF_LOG%"\r\n'
                     f'"{real}" %*\r\n')
        return cmd
    path = os.path.join(work, name)
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(FAKE_FF.replace("__REAL_FF__", real))
    os.chmod(path, 0o755)
    return path


def test_clip_origin_rules():
    keep = co.decide({"vetoes": ["veto_camera"], "freeze_ratio": 1.0,
                      "downloader": True, "burned_text": {"cta": True}})
    check("origin: veto always wins", keep["class"] == "keep"
          and not keep["listed"], str(keep))
    sep = co.decide({"screen_recording": True, "freeze_ratio": 1.0})
    check("origin: screen recording is a separate class", sep["listed"]
          and sep["subclass"] == "screen_recording", str(sep))
    one = co.decide({"freeze_ratio": 1.0, "burned_text": {}})
    check("origin: one family is never listed", not one["listed"]
          and one["families"] == ["structure"], str(one))
    two = co.decide({"freeze_ratio": 1.0, "downloader": False,
                     "burned_text": {"caption": True}})
    check("origin: two families without strong cue is review, not likely",
          two["listed"] and two["class"] == "review"
          and two["verdict"] == "review" and "video_review" in two["reasons"],
          str(two))
    likely = co.decide({"freeze_ratio": 1.0, "downloader": True})
    check("origin: downloader strong cue + structure -> likely",
          likely["listed"] and likely["verdict"] == "likely"
          and "video_likely" in likely["reasons"], str(likely))
    wa = co.provenance_flags(["IMG-20260101-WA0001.mp4"])
    check("origin: WhatsApp name is not provenance/downloader",
          not wa["downloader"] and not wa["platform"] and not wa["strong"],
          str(wa))
    dl = co.provenance_flags(["snaptik_7345.mp4"])
    check("origin: downloader file name is a strong provenance cue",
          dl["downloader"] and dl["strong"], str(dl))
    fast = co.decide({"downloader": True, "burned_text": {},
                      "freeze_ratio": 0.0})
    check("origin: one family strong cue alone still not listed",
          not fast["listed"], str(fast))
    speech = co.decide({"burned_text": {"caption": True},
                        "speech_keyword": True})
    check("origin: optional speech keyword can be a second family",
          speech["listed"] and speech["verdict"] == "review"
          and "speech" in speech["families"], str(speech))
    no_speech = co.decide({"burned_text": {"caption": True},
                           "speech_keyword": False})
    check("origin: missing speech only removes the signal",
          not no_speech["listed"], str(no_speech))
    cta = co.classify_burned_text("SHARE THIS VIDEO")
    mot = co.classify_burned_text("NUNCA DESISTA")
    date = co.classify_burned_text("2026-01-01 12:00")
    cap = co.classify_burned_text("my summer trip")
    check("text: multi-word CTA phrase is a strong cue",
          cta["strong"] and cta["cta"], str(cta))
    check("text: multi-word motivational phrase is a strong cue",
          mot["strong"] and mot["motivational"], str(mot))
    check("text: date-only overlay is ignored (not a caption family)",
          not any(date.values()), str(date))
    check("text: plain caption is weak burned text (not strong)",
          cap["caption"] and not cap["strong"], str(cap))
    sign = co.classify_burned_text("EXIT ONLY")
    book = co.classify_burned_text("Dom Casmurro")
    check("text: generic two-word signage/book title is not a caption family",
          not any(sign.values()) and not any(book.values()),
          str((sign, book)))
    for name in ("Hadlpine_trip.mp4", "IMG_9dlp.MOV"):
        bad = co.provenance_flags([name])
        check("origin: downloader token needs word boundary (%s)" % name,
              not bad["downloader"] and not bad["strong"], str(bad))
    good = co.provenance_flags(["yt-dlp_clip.mp4"])
    check("origin: yt-dlp still matches as downloader", good["downloader"], str(good))
    static_sign = co.decide({"freeze_ratio": 0.95, "burned_text": sign})
    check("origin: static clip + generic two-word OCR text not listed",
          not static_sign["listed"], str(static_sign))
    tsv = ("level\tpage_num\tblock_num\tpar_num\tline_num\tword_num\tleft\ttop\t"
           "width\theight\tconf\ttext\n"
           "1\t1\t0\t0\t0\t0\t0\t0\t1000\t1000\t-1\t\n"
           "5\t1\t1\t1\t1\t1\t100\t100\t400\t60\t92.0\tSHARE\n"
           "5\t1\t1\t1\t1\t2\t520\t100\t400\t60\t88.0\tTHIS\n"
           "5\t1\t1\t1\t1\t3\t940\t100\t400\t60\t10.0\tLOWCONF\n")
    check("ocr tsv: real TSV lines reconstructed (low conf dropped)",
          cs._tsv_text(tsv) == "SHARE THIS", repr(cs._tsv_text(tsv)))
    v1 = cs.rules_version()
    orig = co.STRONG_PHRASES
    co.STRONG_PHRASES = tuple(orig) + ("new phrase for test",)
    try:
        v2 = cs.rules_version()
    finally:
        co.STRONG_PHRASES = orig
    check("cache: rule changes bump the video cache version",
          isinstance(v1, str) and len(v1) >= 8 and v1 != v2, str((v1, v2)))
    return True


def test_static_without_freeze_end_and_scan_positive(work):
    # DoD: static clip without freeze_end gives freeze ratio 1.0
    lib_f = os.path.join(work, "lib_static")
    p = os.path.join(lib_f, "static.mp4")
    static_video(p, 3)
    log = "Duration: 00:00:03.00\n[freezedetect] lavfi.freezedetect.freeze_start: 0\n"
    parsed = cs.parse_structure_output(log)
    check("probe: freeze_start without freeze_end at EOF -> ratio 1.0",
          parsed["freeze_ratio"] == 1.0, str(parsed))
    real = cs.probe_structure(p)
    check("probe: real static clip yields freeze_ratio 1.0",
          real.get("probed") and real.get("freeze_ratio") == 1.0, str(real))

    # Positive + negative fixtures in one scan with the fake OCR sequence.
    lib = os.path.join(work, "lib_video")
    static_video(os.path.join(lib, "a_static_cta.mp4"), 3)
    pillar_video(os.path.join(lib, "b_pillar_motiv.mp4"), 3)
    moving_video(os.path.join(lib, "c_moving_own.mp4"), 3)
    moving_video(os.path.join(lib, "d_wa_name.mp4"), 3)
    # rename to WhatsApp-looking name without changing origin trait
    os.rename(os.path.join(lib, "d_wa_name.mp4"),
              os.path.join(lib, "d_IMG-20260102-WA0003.mp4"))
    old(os.path.join(lib, "d_IMG-20260102-WA0003.mp4"))
    static_video(os.path.join(lib, "e_android_static.mp4"), 3)
    exif(os.path.join(lib, "e_android_static.mp4"),
         "-Make=Google", "-Model=Pixel 7")
    img(os.path.join(lib, "f_live_cta.JPG"), "red")
    static_video(os.path.join(lib, "f_live_cta.MOV"), 3)
    slideshow_video(os.path.join(lib, "g_slideshow_title.mp4"))
    noisy_video(os.path.join(lib, "h_noisy_tripod.mp4"), 3)

    shim = make_ocr_shim(work)
    ffwrap = make_ff_wrapper(work)
    ff_log = os.path.join(work, "ff_video.log")
    ocr_count = os.path.join(work, "ocr_count.txt")
    ocr_log = os.path.join(work, "ocr_video.log")
    env = {
        "DECLUTTER_TESSERACT": shim,
        "FAKE_CLIP_OCR_TEXTS": json.dumps(
            ["SHARE THIS VIDEO", "NUNCA DESISTA", "My Vacation 2024"]),
        "FAKE_CLIP_OCR_COUNT": ocr_count,
        "FAKE_CLIP_OCR_LOG": ocr_log,
        "DECLUTTER_FFMPEG": ffwrap,
        "FAKE_FF_LOG": ff_log,
    }
    before = sha_tree(lib)
    out = os.path.join(work, "out_video")
    r = run_scan(lib, out, work, extra=["--video"], env_extra=env)
    check("video scan: exits 0", r.returncode == 0, r.stderr[-800:])
    check("read-only: video scan leaves tree hashes unchanged",
          sha_tree(lib) == before)
    rows = rows_by_base(out)
    a = rows.get("a_static_cta.mp4")
    check("video DoD: still image + tone + CTA text listed likely",
          a is not None and a["class"] == "review"
          and a["subclass"] == "forwarded video"
          and "video_likely" in a["reasons"]
          and any(x.startswith("video_structure_") for x in a["reasons"])
          and any(x.startswith("video_text_") for x in a["reasons"]), str(a))
    b = rows.get("b_pillar_motiv.mp4")
    check("video DoD: pillarbox + motivational caption listed likely",
          b is not None and b["class"] == "review"
          and "video_likely" in b["reasons"]
          and "video_structure_bars" in b["reasons"], str(b))
    check("video DoD: own moving clip/captions not listed",
          "c_moving_own.mp4" not in rows, str(list(rows)))
    check("video DoD: untagged WhatsApp-named messenger clip not listed",
          "d_IMG-20260102-WA0003.mp4" not in rows, str(list(rows)))
    check("video DoD: Android-tagged static clip vetoed (not listed)",
          "e_android_static.mp4" not in rows, str(rows.get("e_android_static.mp4")))
    g = rows.get("g_slideshow_title.mp4")
    check("video DoD: own slideshow with title not listed as likely",
          g is None or ("video_likely" not in g["reasons"]), str(g))
    h = rows.get("h_noisy_tripod.mp4")
    check("video DoD: noisy tripod shot not listed as likely",
          h is None or ("video_likely" not in h["reasons"]), str(h))
    plan = load_plan(out)
    check("video scan: options/counters record opt-in run",
          plan["options"].get("video") is True
          and plan["counts"].get("video_listed", 0) >= 2
          and plan["counts"].get("video_likely", 0) >= 2
          and plan["counts"].get("video_probed", 0) >= 1,
          str(plan["counts"]))
    check("video scan: summary/report counts-only mention video counters",
          "video listed" in open(os.path.join(out, "summary.txt"),
                                 encoding="utf-8").read()
          and "video listado" in open(os.path.join(out, "report.html"),
                                      encoding="utf-8").read())
    check("video privacy: OCR phrases never persisted, no text in outputs",
          all(tok not in out_text(out) for tok in
              ("SHARE THIS VIDEO", "NUNCA DESISTA", "My Vacation"))
          and "forwarded video" in out_text(out),
          "OCR text leaked")
    # Live pair / vetoed Android: ffmpeg never called on those files.
    ff_text = open(ff_log, encoding="utf-8").read() if os.path.isfile(ff_log) else ""
    check("video safety: Live pair and Android vetoed clip never ffmpeg-probed",
          "f_live_cta" not in ff_text and "e_android_static" not in ff_text,
          ff_text[-500:])
    check("video safety: Live pair absent from every output",
          "f_live_cta" not in out_text(out), "Live leak")
    # Missing OCR only removes signals.
    lib_m = os.path.join(work, "lib_video_noocr")
    static_video(os.path.join(lib_m, "a_static_cta.mp4"), 3)
    out_m = os.path.join(work, "out_video_noocr")
    r_m = run_scan(lib_m, out_m, work, extra=["--video"],
                   env_extra={"DECLUTTER_TESSERACT": os.path.join(work, "nope")})
    check("video missing OCR: exits 0, warning, row not listed",
          r_m.returncode == 0 and "OCR unavailable" in r_m.stderr
          and not load_plan(out_m)["rows"]
          and load_plan(out_m)["counts"].get("video_ocr_analyzed") == 0
          and load_plan(out_m)["counts"].get("video_probed") == 1,
          "%s %s" % (r_m.returncode, r_m.stderr[-300:]))
    # Flag off changes nothing and never calls ffmpeg.
    ff_log2 = os.path.join(work, "ff_off.log")
    out_off = os.path.join(work, "out_video_off")
    r_off = run_scan(lib_m, out_off, work,
                     env_extra={"DECLUTTER_FFMPEG": ffwrap,
                                "FAKE_FF_LOG": ff_log2,
                                "DECLUTTER_TESSERACT": shim})
    off_text = open(ff_log2, encoding="utf-8").read() if os.path.isfile(ff_log2) else ""
    plan_off = load_plan(out_off)
    check("video flag off: no ffmpeg call, no video option/counters, clip not listed",
          r_off.returncode == 0 and off_text.strip() == ""
          and "video" not in plan_off["options"]
          and not any(k.startswith("video_") for k in plan_off["counts"])
          and not plan_off["rows"],
          "%s %s" % (off_text[:200], plan_off["counts"]))
    # Missing ffmpeg with --video behaves as flag off (one warning, same output).
    out_nf = os.path.join(work, "out_video_noff")
    r_nf = run_scan(lib_m, out_nf, work, extra=["--video"],
                    env_extra={"DECLUTTER_FFMPEG": os.path.join(work, "no-ffmpeg"),
                               "DECLUTTER_TESSERACT": shim})
    check("video missing ffmpeg: exits 0, warning, output same as flag off",
          r_nf.returncode == 0 and "ffmpeg unavailable" in r_nf.stderr
          and _stable_out(out_nf) == _stable_out(out_off),
          r_nf.stderr[-300:])


def test_video_cache_and_placeholder(work):
    lib = os.path.join(work, "lib_vcache")
    p = os.path.join(lib, "a_static_cta.mp4")
    static_video(p, 3)
    shim = make_ocr_shim(work, "fake_tess2")
    ffwrap = make_ff_wrapper(work, "ffwrap2")
    cache_file = os.path.join(work, "video-cache.sqlite3")
    out1 = os.path.join(work, "out_vcache1")
    log1 = os.path.join(work, "ff_cache1.log")
    r1 = run_scan(lib, out1, work,
                  extra=["--video", "--cache", cache_file],
                  env_extra={"DECLUTTER_TESSERACT": shim,
                             "FAKE_CLIP_OCR_TEXTS": json.dumps(["SHARE THIS VIDEO"]),
                             "FAKE_CLIP_OCR_COUNT": os.path.join(work, "c1.txt"),
                             "DECLUTTER_FFMPEG": ffwrap,
                             "FAKE_FF_LOG": log1})
    check("video cache: first run exits 0 and lists likely",
          r1.returncode == 0 and any(
              r["path"].endswith("a_static_cta.mp4")
              and "video_likely" in r["reasons"]
              for r in load_plan(out1)["rows"]), r1.stderr[-300:])
    out2 = os.path.join(work, "out_vcache2")
    log2 = os.path.join(work, "ff_cache2.log")
    r2 = run_scan(lib, out2, work,
                  extra=["--video", "--cache", cache_file],
                  env_extra={"DECLUTTER_TESSERACT": shim,
                             "FAKE_CLIP_OCR_TEXTS": json.dumps([]),
                             "FAKE_CLIP_OCR_COUNT": os.path.join(work, "c2.txt"),
                             "DECLUTTER_FFMPEG": ffwrap,
                             "FAKE_FF_LOG": log2})
    log2_text = open(log2, encoding="utf-8").read() if os.path.isfile(log2) else ""
    check("video cache: second run reuses cached features (no ffmpeg/OCR) "
          "and still lists likely",
          r2.returncode == 0 and log2_text.strip() == ""
          and any("video_likely" in r["reasons"]
                  for r in load_plan(out2)["rows"]),
          "%s %s" % (log2_text[:200], r2.stderr[-200:]))
    # Privacy: shared cache holds no OCR text or paths? It may hold paths by
    # design (shared cache key); OCR text must never be present.
    if os.path.isfile(cache_file):
        raw = open(cache_file, "rb").read()
        check("video cache: OCR text never stored in cache",
              b"SHARE THIS VIDEO" not in raw, "OCR text in cache")


def test_transient_probe_failure_is_retried(work):
    lib = os.path.join(work, "lib_retry")
    p = os.path.join(lib, "a_static_cta.mp4")
    static_video(p, 3)
    shim = make_ocr_shim(work, "fake_tess_retry")
    real_ff = shutil.which("ffmpeg")
    fail_mark = os.path.join(work, "failed_once.marker")
    if os.name == "nt":
        wrapper = os.path.join(work, "ff_fail_once.cmd")
        with open(wrapper, "w", encoding="utf-8", newline="\r\n") as fh:
            fh.write('@echo off\r\n'
                     f'if not exist "{fail_mark}" (echo x>"{fail_mark}" & exit /b 1)\r\n'
                     f'"{real_ff}" %*\r\n')
    else:
        wrapper = os.path.join(work, "ff_fail_once")
        with open(wrapper, "w", encoding="utf-8", newline="\n") as fh:
            fh.write("#!/bin/sh\n")
            fh.write('if [ ! -f "%s" ]; then touch "%s"; exit 1; fi\n'
                     % (fail_mark, fail_mark))
            fh.write('exec "%s" "$@"\n' % real_ff)
        os.chmod(wrapper, 0o755)
    cache_file = os.path.join(work, "retry-cache.sqlite3")
    env = {
        "DECLUTTER_TESSERACT": shim,
        "FAKE_CLIP_OCR_TEXTS": json.dumps(["SHARE THIS VIDEO"]),
        "FAKE_CLIP_OCR_COUNT": os.path.join(work, "retry_count.txt"),
        "DECLUTTER_FFMPEG": wrapper,
    }
    out1 = os.path.join(work, "out_retry1")
    r1 = run_scan(lib, out1, work, extra=["--video", "--cache", cache_file],
                  env_extra=env)
    out2 = os.path.join(work, "out_retry2")
    r2 = run_scan(lib, out2, work, extra=["--video", "--cache", cache_file],
                  env_extra=env)
    check("video cache: transient probe failure is not cached and is retried",
          r1.returncode == 0 and not load_plan(out1)["rows"]
          and r2.returncode == 0
          and any("video_likely" in r["reasons"]
                  for r in load_plan(out2)["rows"]),
          "%s %s" % (r1.returncode, r2.returncode))


def test_video_cache_names_history(work):
    lib = os.path.join(work, "lib_names")
    p = os.path.join(lib, "clip.mp4")
    static_video(p, 3)
    journal = os.path.join(work, "names_journal.jsonl")
    orig = os.path.join(work, "orig", "snaptik_clip.mp4")
    with open(journal, "w", encoding="utf-8") as fh:
        fh.write(json.dumps({"action": "apply", "mode": "move",
                             "src": orig, "dst": p, "sha256": "0" * 64,
                             "time": "2024-02-01T10:00:00"}) + "\n")
    shim = make_ocr_shim(work, "fake_tess_names")
    cache_file = os.path.join(work, "names-cache.sqlite3")
    base_env = {
        "DECLUTTER_TESSERACT": shim,
        "FAKE_CLIP_OCR_TEXTS": json.dumps(["SHARE THIS VIDEO"]),
        "FAKE_CLIP_OCR_COUNT": os.path.join(work, "names_count.txt"),
    }
    out1 = os.path.join(work, "out_names1")
    r1 = run_scan(lib, out1, work,
                  extra=["--video", "--cache", cache_file,
                         "--organize-journal", journal],
                  env_extra=base_env)
    p1 = load_plan(out1)
    out2 = os.path.join(work, "out_names2")
    r2 = run_scan(lib, out2, work,
                  extra=["--video", "--cache", cache_file],
                  env_extra=base_env)
    p2 = load_plan(out2)
    check("video cache: provenance names are part of the cache key "
          "(journal vs no-journal same as cold)",
          r1.returncode == 0 and r2.returncode == 0
          and any("video_likely" in r["reasons"] for r in p1["rows"])
          and p1["counts"].get("video_ocr_analyzed") == 0
          and any("video_likely" in r["reasons"] for r in p2["rows"])
          and p2["counts"].get("video_ocr_analyzed") == 1,
          "%s %s" % (p1["counts"], p2["counts"]))


def test_rotated_video_not_pillarbox(work):
    lib = os.path.join(work, "lib_rot")
    p = os.path.join(lib, "portrait_phone.mp4")
    if not rotated_video(p):
        check("rotated: fixture skipped (ffmpeg lacks -display_rotation)", True)
        return
    feats = cs.probe_structure(p)
    feats["burned_text"] = co.classify_burned_text("SUMMER TRIP TODAY")
    decision = cs.evaluate_clip(feats, names=["IMG_0001.MP4"])
    check("rotated: portrait phone video is not misread as black bars",
          feats.get("probed") and not feats.get("pillarbox")
          and not decision.get("listed")
          and "video_structure_bars" not in decision.get("reasons", []),
          str((feats, decision)))


def test_video_and_learn_model_combo(work):
    lib = os.path.join(work, "lib_combo")
    static_video(os.path.join(lib, "a_static_cta.mp4"), 3)
    moving_video(os.path.join(lib, "b_moving.mp4"), 3)
    shim = make_ocr_shim(work, "fake_tess_combo")
    out = os.path.join(work, "out_combo")
    env = {
        "DECLUTTER_TESSERACT": shim,
        "FAKE_CLIP_OCR_TEXTS": json.dumps(["SHARE THIS VIDEO"]),
        "FAKE_CLIP_OCR_COUNT": os.path.join(work, "combo_count.txt"),
    }
    model = {
        "schema": 1, "version": "2.0.6", "tool": dl.TOOL,
        "model_version": dl.MODEL_VERSION,
        "embedding_version": dl.EMBEDDING_VERSION,
        "feature_names": list(dl.FEATURE_NAMES),
        "feature_dim": len(dl.FEATURE_NAMES),
        "mean": [0.0] * len(dl.FEATURE_NAMES),
        "scale": [1.0] * len(dl.FEATURE_NAMES),
        "coef": [0.0] * 12 + [5.0], "intercept": -1.0,
        "l2": 1.0, "balanced": True, "n": 10, "positives": 2, "negatives": 8,
        "only_reranks": True, "never_auto_clear": True,
        "never_propagates_labels": True,
    }
    mp = os.path.join(work, "combo_model.json")
    dl.save_model(mp, model)
    r = run_scan(lib, out, work, extra=["--video", "--learn-model", mp],
                 env_extra=env)
    plan = load_plan(out)
    check("combo: --video + --learn-model works (video row re-ranked only)",
          r.returncode == 0 and len(plan["rows"]) == 1
          and "video_likely" in plan["rows"][0]["reasons"]
          and plan["rows"][0].get("learn_rank") == 1
          and plan["options"].get("video") is True
          and plan["options"].get("learn_model")
          and plan["counts"].get("video_listed") == 1
          and plan["counts"].get("learn_reranked") == 1,
          r.stderr[-300:])


def test_no_network_tokens():
    srcs = []
    for name in ("clip_origin.py", "clip_scan.py", "declutter_scan.py"):
        srcs.append(open(os.path.join(SCRIPTS, name), encoding="utf-8").read())
    bad = ("urllib", "socket", "http://", "https://", "requests.", "shell=True")
    check("video privacy: new modules have no network egress tokens",
          all(not any(tok in s for tok in bad) for s in srcs),
          "network token in video modules")


def run_all():
    work = tempfile.mkdtemp(prefix="media-declutter-video641-")
    try:
        test_clip_origin_rules()
        test_static_without_freeze_end_and_scan_positive(work)
        test_video_cache_and_placeholder(work)
        test_transient_probe_failure_is_retried(work)
        test_video_cache_names_history(work)
        test_rotated_video_not_pillarbox(work)
        test_video_and_learn_model_combo(work)
        test_no_network_tokens()
    finally:
        shutil.rmtree(work, ignore_errors=True)
    print("\n%d checks, %d failed" % (passed + len(failed), len(failed)))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(run_all())