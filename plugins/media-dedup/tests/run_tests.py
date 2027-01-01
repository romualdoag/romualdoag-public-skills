#!/usr/bin/env python3
"""media-dedup test suite (card D04). SYNTHETIC media only, generated with ffmpeg/exiftool in a
temp dir; nothing outside the temp dir is touched.

Usage: python3 -I plugins/media-dedup/tests/run_tests.py

Part 1: the unit-test modules (test_keeper, test_verify, test_apply, test_grouping,
        test_d06_loops, test_live_guard, test_merge, test_related_report, test_parallel,
        test_win_native, test_resume, test_cross_root, test_cache_identity,
        test_social_stamp, test_audio_memory, test_video_passes,
        test_manifest_vanished), each in its own process.
Part 2: an end-to-end library with one folder per case. scan.py classifies every pair as
        same (one duplicate group), related (review list, never moved) or different (neither), and
        picks a keeper; the suite asserts both, case by case.
Part 3: apply.py / undo.py on that library: only non-keepers move, every other file stays
        byte-identical, undo restores the whole tree (SHA-256 + mtime) and a second undo is a no-op.

KNOWN_RISK marks a case that references/thresholds.md documents as an open risk (an edit at the
noise floor of HEIC/JPEG conversion). The assertion pins the CURRENT behaviour so a threshold or
algorithm change shows up here; it is not a statement that the behaviour is desirable.

A fixture is skipped ONLY when this ffmpeg build lacks the encoder it needs. The reason is printed
and counted; nothing is skipped silently. Dependent pairs are then not asserted.
"""
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPTS = os.path.join(os.path.dirname(HERE), "skills", "media-dedup", "scripts")
FF = ["ffmpeg", "-nostdin", "-hide_banner", "-v", "error", "-y"]
STAMP = 1_600_000_000          # every fixture gets this mtime: ties are broken by the keeper rule, not by creation order

FAILS = []
SKIPS = []
CHECKS = 0
RESULTS = []                   # (case, expected, observed, keeper) for the final table


def check(cond, msg):
    global CHECKS
    CHECKS += 1
    if not cond:
        FAILS.append(msg)
        print("FAIL:", msg)


def skip(what, why):
    SKIPS.append((what, why))
    print(f"SKIP: {what}: {why}")


def run(cmd, **kw):
    return subprocess.run(cmd, capture_output=True, text=True, **kw)


def abbrev_287_tests():
    # #287: an abbreviated flag exits 2, never expands to the real flag
    # (argparse allow_abbrev=False in apply.py/social_apply.py; undo.py and
    # social_undo.py already reject unknown options). Parsing fails before
    # any file is touched, so no fixture is needed.
    for script, argv, marker in (("apply.py", ["PLAN", "--appl"],
                                              "unrecognized arguments"),
                                ("social_apply.py", ["PLAN", "--appl"],
                                 "unrecognized arguments"),
                                ("undo.py", ["JOURNAL", "--dry-r"],
                                 "unknown option"),
                                ("social_undo.py", ["JOURNAL", "--dry-r"],
                                 "unknown option")):
        p = run([sys.executable, "-I", os.path.join(SCRIPTS, script)] + argv)
        out = p.stderr or p.stdout
        check(p.returncode == 2 and marker in out,
              "#287 %s %s is refused with exit 2 (got %d): %s"
              % (script, " ".join(argv), p.returncode, out[-200:]))


# Every fixture is encoded single-threaded and bit-exact, so the same ffmpeg build writes the
# same bytes on every run and every runner: x264/libvpx output depends on the thread count
# (runners differ in cores), and the Matroska/MP4 muxers write a random UID / encoder string
# otherwise (card D11). Applied as output options, just before the output path.
DETERMINISTIC = ["-threads", "1", "-fflags", "+bitexact", "-flags", "+bitexact"]


def ff(*args):
    args = list(args)
    r = run(FF + args[:-1] + DETERMINISTIC + args[-1:])
    if r.returncode != 0:
        raise RuntimeError("ffmpeg failed: " + " ".join(args) + "\n" + r.stderr)


def exif(*args):
    r = run(["exiftool", "-overwrite_original", "-q", "-q"] + list(args))
    if r.returncode != 0:
        raise RuntimeError("exiftool failed: " + " ".join(args) + "\n" + r.stdout + r.stderr)


_ENC = None


def encoders():
    global _ENC
    if _ENC is None:
        out = run(["ffmpeg", "-hide_banner", "-encoders"]).stdout
        _ENC = {ln.split()[1] for ln in out.splitlines() if len(ln.split()) > 1 and ln.startswith(" V") or
                ln.startswith(" A")}
        _ENC |= {ln.split()[1] for ln in out.splitlines() if len(ln.split()) > 1}
    return _ENC


def sha(p):
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def tree(root):
    """{relative path: (sha256, mtime_ns)} of every file under root."""
    out = {}
    for d, _, fs in os.walk(root):
        for f in fs:
            p = os.path.join(d, f)
            out[os.path.relpath(p, root)] = (sha(p), os.stat(p).st_mtime_ns)
    return out


# ------------------------------------------------------------------ Part 1: existing unit tests
def part1():
    for mod in ("test_keeper.py", "test_verify.py", "test_apply.py", "test_grouping.py",
                "test_d06_loops.py", "test_live_guard.py", "test_merge.py", "test_related_report.py",
                "test_related_classes.py", "test_related_volume.py",
                "test_parallel.py", "test_win_native.py", "test_resume.py", "test_incremental.py",
                "test_cross_root.py", "test_rollback_guard.py", "test_path_guards.py",
                "test_sec_core.py", "test_path_alias.py", "test_calibrate.py",
                "test_cache_identity.py", "test_social_stamp.py",
                "test_social_bakeoff_630.py",
                "test_audio_memory.py", "test_video_passes.py",
                "test_manifest_vanished.py", "test_storage_move.py",
                "test_delete_defaults.py", "test_repair_backup.py",
                "test_takeout_trash.py", "test_system_dirs.py",
                "test_social_android_634.py", "test_sidecar_hints.py",
                "test_large_time_588.py", "test_keeper_info_590.py",
                "test_takeout_mispair_595.py", "test_same_capture_675.py"):
        r = run([sys.executable, "-I", os.path.join(HERE, mod)])
        tail = (r.stdout + r.stderr).strip().splitlines()[-3:]
        # full output on failure (CI-only failures are undebuggable from a tail)
        detail = "" if r.returncode == 0 else "\n" + (r.stdout + r.stderr).strip()[-6000:]
        check(r.returncode == 0, f"{mod} failed:\n" + "\n".join(tail) + detail)
        print(f"{mod}: {'ok' if r.returncode == 0 else 'FAILED'}  ({tail[-1] if tail else ''})")


# ------------------------------------------------------------------ Part 2: fixture library
def plasma(k):
    """A deterministic, detailed, colourful synthetic picture; k picks the frequencies."""
    a, b, c = 11 + 7 * k, 9 + 5 * k, 61 + 13 * k
    return (f"nullsrc=size=1280x960,format=rgb24,geq="
            f"r='128+127*sin(X/{a}+Y/{c}+sin(Y/{b})*3)':"
            f"g='128+127*sin(X/{b + 13}-Y/{a + 17}+sin(X/{c})*2)':"
            f"b='128+127*sin((X+Y)/{a + b}+sin(X*Y/{c * 900})*4)'")


def photo(path, k, *vf, q="2"):
    """JPEG of plasma k (optionally filtered), written with the mjpeg encoder."""
    args = ["-f", "lavfi", "-i", plasma(k), "-frames:v", "1"]
    if vf:
        args += ["-vf", ",".join(vf)]
    ff(*(args + ["-q:v", q, path]))


def derive(src, dst, *vf, q="2"):
    args = ["-i", src]
    if vf:
        args += ["-vf", ",".join(vf)]
    ff(*(args + ["-frames:v", "1", "-q:v", q, dst]))


SPEECH = ("anoisesrc=d=8:c=pink:a=0.5:seed=3,volume='0.1+0.9*abs(sin(2*PI*0.37*t))"
          "*abs(sin(2*PI*3.3*t))':eval=frame,lowpass=f=3400")
OTHER = ("anoisesrc=d=8:c=pink:a=0.4:seed=7,volume='0.15+0.85*abs(sin(2*PI*0.83*t))"
         "*abs(sin(2*PI*2.9*t))':eval=frame,lowpass=f=3000")


# VP9 re-encode fixture: libvpx fixed to one deterministic configuration (no row/tile
# multithreading, fixed deadline and speed) - card D11.
VP9_ARGS = ["-c:v", "libvpx-vp9", "-crf", "36", "-b:v", "0", "-deadline", "good", "-cpu-used", "4",
            "-row-mt", "0", "-tile-columns", "0", "-frame-parallel", "0"]


def video(path, src="testsrc2=size=480x270:rate=30", audio=SPEECH, seconds=8, vf=None, ss=None, crf="14"):
    args = []
    if ss:
        args += ["-ss", str(ss)]
    args += ["-f", "lavfi", "-i", src, "-f", "lavfi", "-i", audio, "-t", str(seconds)]
    if vf:
        args += ["-vf", vf]
    ff(*(args + ["-c:v", "libx264", "-crf", crf, "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "128k",
                 "-shortest", path]))


def build(lib, ref):
    """Create every fixture. Returns CASES: list of dicts
    {id, a, b, expect ('same'|'related'|'different'), keeper (basename of the expected keeper or None),
     risk (None or text), note}. Relative paths are inside `lib` (or `ref`)."""
    cases = []
    enc = encoders()

    def folder(n):
        d = os.path.join(lib, n)
        os.makedirs(d)
        return d

    def case(cid, a, b, expect, keeper=None, risk=None, root=None):
        cases.append({"id": cid, "a": a, "b": b, "expect": expect, "keeper": keeper, "risk": risk,
                      "root": root or lib})

    # ---- photos --------------------------------------------------------------------------
    d = folder("exact")
    photo(os.path.join(d, "orig.jpg"), 1)
    shutil.copy2(os.path.join(d, "orig.jpg"), os.path.join(d, "orig_copy.jpg"))
    case("exact copy", os.path.join(d, "orig.jpg"), os.path.join(d, "orig_copy.jpg"), "same", "orig.jpg")

    d = folder("reencode")
    photo(os.path.join(d, "orig.jpg"), 2)
    derive(os.path.join(d, "orig.jpg"), os.path.join(d, "orig_q12.jpg"), q="12")
    with open(os.path.join(d, "orig_q12.jpg.xmp"), "w") as f:
        f.write("<x:xmpmeta xmlns:x='adobe:ns:meta/'/>")          # sidecar of the loser: must travel with it
    case("re-encode (JPEG q12)", os.path.join(d, "orig.jpg"), os.path.join(d, "orig_q12.jpg"), "same", "orig.jpg")

    d = folder("resize")
    photo(os.path.join(d, "orig.jpg"), 3)
    derive(os.path.join(d, "orig.jpg"), os.path.join(d, "half.jpg"), "scale=640:480", q="3")
    case("resize (half)", os.path.join(d, "orig.jpg"), os.path.join(d, "half.jpg"), "same", "orig.jpg")

    d = folder("heic")
    photo(os.path.join(d, "orig.jpg"), 4)
    if "libx265" in enc:
        ff("-i", os.path.join(d, "orig.jpg"), "-frames:v", "1", "-c:v", "libx265", "-crf", "12",
           "-x265-params", "log-level=error", "-pix_fmt", "yuv420p", "-f", "mp4", "-brand", "heic",
           os.path.join(d, "orig.heic"))
        case("HEIC vs JPEG", os.path.join(d, "orig.jpg"), os.path.join(d, "orig.heic"), "same", "orig.heic",
             risk="KNOWN_RISK tonal bias of a smooth HEIC can exceed 3 and make it related (references/thresholds.md); "
                  "on this detailed fixture it is same, and the HEIC is the keeper (current keeper rule)")
    else:
        skip("HEIC vs JPEG", "this ffmpeg has no libx265 encoder (cannot write a HEIC)")

    d = folder("rotated")
    photo(os.path.join(d, "upright.jpg"), 5)
    # #369: explicit lower quality (q=12) on the re-encode makes the upright file
    # larger BY CONSTRUCTION (~2x); D01 then picks it on the size proxy, so the
    # expected keeper no longer depends on the encoder build's JPEG size drift
    # (q=2 vs q=2 was only ~2.5 % larger on POSIX and flipped on native Windows).
    derive(os.path.join(d, "upright.jpg"), os.path.join(d, "sideways.jpg"), "transpose=2", q="12")      # pixels turned 90 deg ccw ...
    exif("-Orientation#=6", os.path.join(d, "sideways.jpg"))                       # ... tag says: show rotated 90 cw
    case("EXIF-rotated", os.path.join(d, "upright.jpg"), os.path.join(d, "sideways.jpg"), "same", "upright.jpg")

    d = folder("whatsapp")
    photo(os.path.join(d, "IMG_0001.jpg"), 6)
    exif("-Make=SynthCam", "-Model=Fixture 1", "-DateTimeOriginal=2001:02:03 04:05:06",
         "-GPSLatitude=10.5", "-GPSLatitudeRef=N", "-GPSLongitude=20.5", "-GPSLongitudeRef=E", os.path.join(d, "IMG_0001.jpg"))
    ff("-i", os.path.join(d, "IMG_0001.jpg"), "-vf", "scale=800:600", "-map_metadata", "-1", "-frames:v", "1",
       "-q:v", "6", os.path.join(d, "IMG-20010203-WA0001.jpg"))
    case("WhatsApp resend (scaled, no EXIF)", os.path.join(d, "IMG_0001.jpg"), os.path.join(d, "IMG-20010203-WA0001.jpg"), "same",
         "IMG_0001.jpg")

    d = folder("burst")
    photo(os.path.join(d, "b1.jpg"), 7)
    derive(os.path.join(d, "b1.jpg"), os.path.join(d, "b2.jpg"), "crop=iw-20:ih-12:20:12,pad=iw+20:ih+12:0:0", q="2")   # next frame of a burst
    for n, sub in (("b1", "100"), ("b2", "400")):
        exif("-Make=SynthCam", "-Model=Fixture 1", "-DateTimeOriginal=2001:02:03 04:05:06",
             f"-SubSecTimeOriginal={sub}", f"{d}/{n}.jpg")
    case("burst pair (EXIF times differ)", os.path.join(d, "b1.jpg"), os.path.join(d, "b2.jpg"), "related")

    d = folder("crop")
    photo(os.path.join(d, "orig.jpg"), 8)
    derive(os.path.join(d, "orig.jpg"), os.path.join(d, "crop5.jpg"), "crop=iw*0.9:ih*0.9")                       # 5 % off every side
    case("crop 5 %", os.path.join(d, "orig.jpg"), os.path.join(d, "crop5.jpg"), "related")

    d = folder("bw")
    photo(os.path.join(d, "orig.jpg"), 9)
    derive(os.path.join(d, "orig.jpg"), os.path.join(d, "bw.jpg"), "hue=s=0")
    case("black & white", os.path.join(d, "orig.jpg"), os.path.join(d, "bw.jpg"), "related")

    d = folder("bright")
    photo(os.path.join(d, "orig.jpg"), 10)
    derive(os.path.join(d, "orig.jpg"), os.path.join(d, "plus6.jpg"), "eq=brightness=0.06")
    derive(os.path.join(d, "orig.jpg"), os.path.join(d, "plus3.jpg"), "eq=brightness=0.03")
    case("brightness +6 %", os.path.join(d, "orig.jpg"), os.path.join(d, "plus6.jpg"), "related")
    case("brightness +3 %", os.path.join(d, "orig.jpg"), os.path.join(d, "plus3.jpg"), "related",
         risk="KNOWN_RISK +3 % passes as same on 2/30 real photos (references/thresholds.md)")

    d = folder("localedit")
    photo(os.path.join(d, "orig.jpg"), 11)
    derive(os.path.join(d, "orig.jpg"), os.path.join(d, "edit.jpg"), "drawbox=x=iw*0.3:y=ih*0.3:w=iw*0.35:h=ih*0.35:color=white:t=fill")
    case("local edit (12 % box)", os.path.join(d, "orig.jpg"), os.path.join(d, "edit.jpg"), "related")

    d = folder("patch")
    photo(os.path.join(d, "orig.jpg"), 12)
    derive(os.path.join(d, "orig.jpg"), os.path.join(d, "patch.jpg"), "drawbox=x=iw*0.45:y=ih*0.45:w=iw*0.05:h=ih*0.05:color=gray:t=fill")
    case("small grey patch (0.25 %)", os.path.join(d, "orig.jpg"), os.path.join(d, "patch.jpg"), "related",
         risk="KNOWN_RISK a 0.25 % grey patch passes as same on 4/30 real photos (references/thresholds.md)")

    d = folder("unrelated")
    photo(os.path.join(d, "x.jpg"), 13)
    ff("-f", "lavfi", "-i", "mandelbrot=size=1280x960:start_scale=2.5", "-frames:v", "1", "-q:v", "2", os.path.join(d, "y.jpg"))
    case("different pictures", os.path.join(d, "x.jpg"), os.path.join(d, "y.jpg"), "different")

    # ---- card D13: same-template documents and chained matches -------------------------------
    sys.path.insert(0, HERE)
    import textimg as ti
    d = folder("template")
    ti.receipt(os.path.join(d, "receipt.png"))
    ti.receipt(os.path.join(d, "receipt_other_amount.png"), amount="$ 1,284.60", total="$ 1,297.50")
    ti.derive(os.path.join(d, "receipt.png"), os.path.join(d, "receipt_601x901.png"), "scale=601:901")
    # paired with the keeper of the re-save group (receipt.png itself is a loser there and moves)
    case("same template, other amount (D13)", os.path.join(d, "receipt_601x901.png"), os.path.join(d, "receipt_other_amount.png"),
         "related")
    case("text image re-saved +1 px (D13)", os.path.join(d, "receipt.png"), os.path.join(d, "receipt_601x901.png"), "same",
         "receipt_601x901.png")
    d = folder("chain")
    # A lives in the reference folder, so A is the keeper whatever the PNG sizes are (the
    # middle-keeper case is in test_grouping.py)
    ff("-f", "lavfi", "-i", "testsrc2=size=960x720", "-frames:v", "1", os.path.join(ref, "chain_a.png"))
    for n, k in (("b", 2), ("c", 4)):     # uniform +2 / +4 levels: A~B and B~C same, A~C not
        ff("-i", os.path.join(ref, "chain_a.png"), "-vf", f"lutrgb=r=val+{k}:g=val+{k}:b=val+{k}", "-frames:v", "1",
           d + f"/chain_{n}.png")
    case("chain A~B~C, A != C: never one group (D13)", os.path.join(ref, "chain_a.png"), os.path.join(d, "chain_c.png"), "related",
         root=ref)

    # ---- Live Photo: still + same-stem mov, in two folders (second is a re-encoded copy) -----
    d = folder("live_a")
    photo(os.path.join(d, "IMG_7001.jpg"), 15)
    if "libx264" in enc:
        video(os.path.join(d, "IMG_7001.mov"), seconds=2, audio="anullsrc=r=44100:cl=mono")
        d2 = folder("live_b")
        derive(os.path.join(d, "IMG_7001.jpg"), os.path.join(d2, "IMG_7001.jpg"), q="14")
        video(os.path.join(d2, "IMG_7001.mov"), seconds=2, audio="anullsrc=r=44100:cl=mono")
        case("Live Photo pair (still + mov)", os.path.join(d, "IMG_7001.jpg"), os.path.join(d2, "IMG_7001.jpg"), "same",
             "live_a/IMG_7001.jpg")
    else:
        skip("Live Photo pair", "this ffmpeg has no libx264 encoder")

    # ---- D16 Live-partner guard: duration + uniqueness (+ Live ID) -------------------------
    # Same-stem videos that are not motion parts must stay units of their own:
    # a 10 s video never attaches, a 3 s one does, two stills + one video attach
    # to neither, and a one-sided ContentIdentifier never pairs. Exact copies give
    # every still a duplicate group so extra_checks can read its live list.
    d = folder("live_guard")
    if "libx264" in enc:
        lsrc = "testsrc2=size=320x240:rate=15"
        photo(os.path.join(d, "LG_LONG.jpg"), 21)
        video(os.path.join(d, "LG_LONG.mp4"), src=lsrc, audio="anullsrc=r=44100:cl=mono", seconds=10)
        shutil.copy2(os.path.join(d, "LG_LONG.jpg"), os.path.join(d, "LG_LONG_COPY.jpg"))
        photo(os.path.join(d, "LG_SHORT.jpg"), 22)
        video(os.path.join(d, "LG_SHORT.mp4"), src=lsrc, seconds=3)
        shutil.copy2(os.path.join(d, "LG_SHORT.jpg"), os.path.join(d, "LG_SHORT_COPY.jpg"))
        photo(os.path.join(d, "LG_AMBIG.JPG"), 23)
        photo(os.path.join(d, "LG_AMBIG.jpeg"), 24)
        video(os.path.join(d, "LG_AMBIG.mp4"), src=lsrc, audio=OTHER, seconds=3)
        shutil.copy2(os.path.join(d, "LG_AMBIG.JPG"), os.path.join(d, "LG_AMBIG_COPY.jpg"))
        shutil.copy2(os.path.join(d, "LG_AMBIG.jpeg"), os.path.join(d, "LG_AMBIG_C2.jpg"))
        photo(os.path.join(d, "LG_CID.jpg"), 25)
        video(os.path.join(d, "LG_CID.mp4"), src=lsrc, audio="anullsrc=r=44100:cl=mono", seconds=3)
        exif("-QuickTime:ContentIdentifier=LG-ONLY-VIDEO-SIDE", os.path.join(d, "LG_CID.mp4"))
        shutil.copy2(os.path.join(d, "LG_CID.jpg"), os.path.join(d, "LG_CID_COPY.jpg"))
        # Sidecars of a rejected video: the still keeps its stem-level edits
        # (LG_LONG.xmp/.aae, H1/P4); the split video unit carries only its own
        # file-level sidecars ({video}.xmp + its Takeout JSON).
        with open(os.path.join(d, "LG_LONG.xmp"), "w") as f:
            f.write("<x:xmpmeta xmlns:x='adobe:ns:meta/'/>")
        with open(os.path.join(d, "LG_LONG.aae"), "w") as f:
            f.write("aae placeholder")
        with open(os.path.join(d, "LG_LONG.jpg.xmp"), "w") as f:
            f.write("<x:xmpmeta xmlns:x='adobe:ns:meta/'/>")
        with open(os.path.join(d, "LG_LONG.mp4.xmp"), "w") as f:
            f.write("<x:xmpmeta xmlns:x='adobe:ns:meta/'/>")
        with open(os.path.join(d, "LG_LONG.mp4.supplemental-metadata.json"), "w") as f:
            json.dump({"photoTakenTime": {"timestamp": "1600000000"}}, f)
        shutil.copy2(os.path.join(d, "LG_LONG.mp4"), os.path.join(d, "LG_LONG_COPY.mp4"))
    else:
        skip("D16 Live-partner guard", "this ffmpeg has no libx264 encoder")

    # ---- reference folder: master lives in ref/, its copy in lib/ ----------------------------
    d = folder("refcase")
    photo(os.path.join(ref, "master.jpg"), 16)
    shutil.copy2(os.path.join(ref, "master.jpg"), os.path.join(d, "master_copy.jpg"))
    derive(os.path.join(ref, "master.jpg"), os.path.join(d, "master_q10.jpg"), q="10")
    case("reference folder (exact + re-encode)", os.path.join(ref, "master.jpg"), os.path.join(d, "master_copy.jpg"), "same",
         "master.jpg", root=ref)
    case("reference folder (re-encode)", os.path.join(ref, "master.jpg"), os.path.join(d, "master_q10.jpg"), "same", "master.jpg",
         root=ref)

    # ---- videos ---------------------------------------------------------------------------
    if "libx264" not in enc:
        for n in ("exact video", "VP9 re-encode", "time-shifted video", "trimmed video",
                  "same first seconds, different content"):
            skip(n, "this ffmpeg has no libx264 encoder")
        return cases
    d = folder("video")
    vsrc = "mandelbrot=size=480x270:rate=30"
    video(os.path.join(d, "clip.mp4"), src=vsrc)
    if "libvpx-vp9" in enc:
        ff("-i", os.path.join(d, "clip.mp4"), *VP9_ARGS, "-c:a", "aac", "-b:a", "128k", os.path.join(d, "clip_vp9.mkv"))
        case("VP9 re-encode of video", os.path.join(d, "clip.mp4"), os.path.join(d, "clip_vp9.mkv"), "same", "clip.mp4")
    else:
        skip("VP9 re-encode of video", "this ffmpeg has no libvpx-vp9 encoder")
    ff("-ss", "0.0667", "-i", os.path.join(d, "clip.mp4"), "-c:v", "libx264", "-crf", "18", "-pix_fmt", "yuv420p",
       "-c:a", "aac", "-b:a", "128k", os.path.join(d, "clip_shift.mp4"))
    case("time-shifted video (2 frames)", os.path.join(d, "clip.mp4"), os.path.join(d, "clip_shift.mp4"), "same", "clip.mp4")
    ff("-i", os.path.join(d, "clip.mp4"), "-t", "4.5", "-c:v", "libx264", "-crf", "14", "-pix_fmt", "yuv420p",
       "-c:a", "aac", "-b:a", "128k", os.path.join(d, "clip_trim.mp4"))
    case("trimmed video (first 4.5 s)", os.path.join(d, "clip.mp4"), os.path.join(d, "clip_trim.mp4"), "related")

    d = folder("videoprefix")
    # identical first 3 s (same source, same audio), different last 5 s: not the same recording
    ff("-f", "lavfi", "-i", "testsrc2=size=480x270:rate=30", "-f", "lavfi", "-i", SPEECH, "-t", "8",
       "-c:v", "libx264", "-crf", "14", "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "128k", os.path.join(d, "p1.mp4"))
    ff("-f", "lavfi", "-i", "testsrc2=size=480x270:rate=30", "-f", "lavfi", "-i", SPEECH, "-t", "8",
       "-vf", "drawbox=x=0:y=0:w=iw:h=ih:color=red@0.9:t=fill:enable='gte(t,3)',"
              "hue=h=90:enable='gte(t,3)'", "-c:v", "libx264", "-crf", "14", "-pix_fmt", "yuv420p",
       "-c:a", "aac", "-b:a", "128k", os.path.join(d, "p2.mp4"))
    case("same first seconds, different content", os.path.join(d, "p1.mp4"), os.path.join(d, "p2.mp4"), "related")
    return cases


def classify(plan):
    """({path: group index}, {frozenset(a, b)} related pairs, {group index: keeper path})."""
    gidx, keepers = {}, {}
    for n, g in enumerate(plan["groups"]):
        keepers[n] = g["keeper"]
        for m in g["members"]:
            gidx[m["path"]] = n
    rel = {frozenset((r["a"], r["b"])) for r in plan["related"]}
    return gidx, rel, keepers


def observe(c, gidx, rel, keepers):
    a, b = c["a"], c["b"]
    if a in gidx and b in gidx and gidx[a] == gidx[b]:
        return "same", keepers[gidx[a]]
    if frozenset((a, b)) in rel:
        return "related", None
    return "different", None


def part2_and_3():
    tmp = os.path.realpath(tempfile.mkdtemp(prefix="dedup_suite_"))
    try:
        lib, ref, out = os.path.join(tmp, "lib"), os.path.join(tmp, "ref"), os.path.join(tmp, "out")
        os.makedirs(lib)
        os.makedirs(ref)
        cases = build(lib, ref)
        # fixed mtime on everything so only the keeper rule decides ties
        for base in (lib, ref):
            for dd, _, fs in os.walk(base):
                for f in fs:
                    os.utime(os.path.join(dd, f), (STAMP, STAMP))
        before = tree(tmp)

        r = run([sys.executable, "-I", os.path.join(SCRIPTS, "scan.py"), lib, "--reference", ref, "--out", out,
                 "--min-age", "0", "--no-thumbs", "--workers", "2"])
        check(r.returncode == 0, "scan.py failed: " + r.stdout[-300:] + r.stderr[-600:])
        if r.returncode != 0:
            return
        check(tree(lib) == {k[4:]: v for k, v in before.items() if k.startswith("lib" + os.sep)} and
              tree(ref) == {k[4:]: v for k, v in before.items() if k.startswith("ref" + os.sep)},
              "scan changed the library")
        with open(os.path.join(out, "plan.json")) as f:
            plan = json.load(f)
        gidx, rel, keepers = classify(plan)

        print(f"\n{'case':44} {'expected':10} {'observed':10} keeper")
        for c in cases:
            got, keeper = observe(c, gidx, rel, keepers)
            kn = os.path.relpath(keeper, c["root"]) if keeper and c["keeper"] else (
                os.path.basename(keeper) if keeper else "-")
            tag = " [KNOWN_RISK]" if c["risk"] else ""
            print(f"{c['id']:44} {c['expect']:10} {got:10} {kn}{tag}")
            RESULTS.append((c["id"], c["expect"], got, kn))
            check(got == c["expect"], f"{c['id']}: expected {c['expect']}, got {got}" +
                  (f"  ({c['risk']})" if c["risk"] else ""))
            if c["keeper"] and c["expect"] == "same" and got == "same":
                want = c["keeper"].replace("/", os.sep)
                check(keeper.endswith(os.sep + want) or os.path.basename(keeper) == want,
                      f"{c['id']}: keeper should be {want}, got {os.path.relpath(keeper, tmp)}")

        extra_checks(tmp, lib, ref, plan, cases)
        for c in cases:
            if c["id"] == "VP9 re-encode of video":
                repeat_check(c["a"], c["b"])

        # ---- Part 3: apply / undo --------------------------------------------------------
        planp = os.path.join(out, "plan.json")
        mid = tree(tmp)
        r = run([sys.executable, "-I", os.path.join(SCRIPTS, "apply.py"), planp])
        check(r.returncode == 0 and "[dry-run]" in r.stdout, "apply.py dry-run: " + r.stdout[-300:] + r.stderr[-300:])
        check({k: v for k, v in tree(tmp).items() if not k.startswith("out")} ==
              {k: v for k, v in mid.items() if not k.startswith("out")}, "dry-run changed files")

        losers = [m["path"] for g in plan["groups"] for m in g["members"] if not m["keep"]]
        keepers_all = [g["keeper"] for g in plan["groups"]]
        companions = [s for g in plan["groups"] for m in g["members"] if not m["keep"]
                      for s in list(m["sidecars"]) + list(m["live"])]
        check(len(losers) >= 8, f"expected many losers, got {len(losers)}")
        before_lib = tree(lib)
        before_ref = tree(ref)
        r = run([sys.executable, "-I", os.path.join(SCRIPTS, "apply.py"), planp, "--apply"])
        check(r.returncode == 0, "apply.py --apply failed: " + r.stdout[-400:] + r.stderr[-400:])
        for p in losers + companions:
            check(not os.path.exists(p), f"loser still in place: {os.path.relpath(p, tmp)}")
            q = os.path.join(lib, "_duplicados", os.path.relpath(p, lib)) if p.startswith(lib + os.sep) else None
            check(q is not None and os.path.isfile(q), f"loser not quarantined: {os.path.relpath(p, tmp)}")
        after_lib = tree(lib)
        for k, v in before_lib.items():
            if os.path.join(lib, k) in losers + companions:
                continue
            check(after_lib.get(k) == v, f"untouched file changed by apply: {k}")
        check(tree(ref) == before_ref, "reference folder was modified by apply")
        for p in keepers_all:
            check(os.path.isfile(p), f"keeper missing after apply: {os.path.relpath(p, tmp)}")
        # a related pair and a "different" pair are never moved
        for c in cases:
            if c["expect"] in ("related", "different"):
                for p in (c["a"], c["b"]):
                    check(os.path.isfile(p), f"{c['id']}: file moved although {c['expect']}: {os.path.relpath(p, tmp)}")
        applied = tree(lib)
        r = run([sys.executable, "-I", os.path.join(SCRIPTS, "apply.py"), planp, "--apply"])
        check(r.returncode == 0 and "0 group(s)" in r.stdout, "second apply is not a no-op: " + r.stdout[-200:])
        check(tree(lib) == applied, "second apply changed files")

        r = run([sys.executable, "-I", os.path.join(SCRIPTS, "undo.py"), os.path.join(out, "journal.jsonl")])
        check(r.returncode == 0, "undo.py failed: " + r.stdout[-400:] + r.stderr[-400:])
        restored = tree(tmp)
        for k, v in before.items():
            check(restored.get(k) == v, f"undo did not restore byte-identical (sha+mtime): {k}")
        check(not os.path.exists(os.path.join(lib, "_duplicados")), "empty quarantine folder left after undo")
        check(not [k for k in restored if k not in before and not k.startswith("out" + os.sep)],
              "undo left extra files in the library")
        check(run([sys.executable, "-I", os.path.join(SCRIPTS, "undo.py"), os.path.join(out, "journal.jsonl")]).returncode == 0,
              "second undo should be a no-op")
        check({k: v for k, v in tree(tmp).items() if not k.startswith("out" + os.sep)} ==
              {k: v for k, v in restored.items() if not k.startswith("out" + os.sep)}, "second undo changed files")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def extra_checks(tmp, lib, ref, plan, cases):
    """Plan-level assertions beyond the pair table."""
    by_path = {m["path"]: m for g in plan["groups"] for m in g["members"]}
    # sidecar travels with its (loser) unit
    q12 = os.path.join(lib, "reencode", "orig_q12.jpg")
    check(by_path[q12]["sidecars"] == [q12 + ".xmp"], "sidecar of the re-encoded loser not in the plan")
    # reference folder: members under ref are never moved, and are always the keeper of their group
    refm = [m for m in by_path.values() if m["path"].startswith(ref + os.sep)]
    check(refm and all(m["keep"] and m["reference"] for m in refm), "reference files must be keep+reference")
    # Live Photo: the still is the unit, its mov is a companion (no separate video unit)
    live = [m for m in by_path.values() if m["path"].endswith("IMG_7001.jpg")]
    if live:
        check(len(live) == 2 and all(len(m["live"]) == 1 and m["live"][0].endswith("IMG_7001.mov") for m in live),
              "Live Photo mov should travel with its still")
        check(not any(p.endswith(".mov") for p in by_path), "Live Photo mov must not be a unit of its own")
    # every group member reports a reason; exact tier only for byte-identical files
    exact = [g for g in plan["groups"] if g["tier"] == "exact"]
    check(len(exact) >= 1 and any(m["path"].endswith("orig_copy.jpg") for g in exact for m in g["members"]),
          "exact copy should be tier exact")
    check(all(m["reason"] for g in plan["groups"] for m in g["members"]), "a member has no keeper reason")
    # D16 Live-partner guard: duration + uniqueness (+ Live ID). Every guard still has
    # an exact copy, so it is a group member (live list visible); an attached video is
    # no unit (absent from plan files), a rejected one is (present).
    lg = os.path.join(lib, "live_guard")
    # M4: the stills always exist (photo() needs no encoder), so their absence
    # is a failure, not a skip. Video assertions stay encoder-gated: without
    # libx264 the videos were never created (fixture section skips them).
    check((os.path.join(lg, "LG_LONG.jpg")) in plan["files"],
          "D16: guard still LG_LONG.jpg must be a unit (fixture always created)")
    check((os.path.join(lg, "LG_SHORT.jpg")) in plan["files"],
          "D16: guard still LG_SHORT.jpg must be a unit (fixture always created)")
    if (os.path.join(lg, "LG_LONG.jpg")) in plan["files"] and (os.path.join(lg, "LG_CID.mp4")) in plan["files"]:
        live_of = lambda p: (by_path.get(p) or {}).get("live")
        check(os.path.join(lg, "LG_LONG.mp4") in plan["files"],
              "D16: 10 s same-stem video must be a unit of its own (not a Live partner)")
        check(live_of(os.path.join(lg, "LG_LONG.jpg")) == [],
              "D16: still must not attach a 10 s same-stem video")
        check(live_of(os.path.join(lg, "LG_SHORT.jpg")) == [os.path.join(lg, "LG_SHORT.mp4")],
              "D16: 3 s same-stem video must attach to its still")
        check(os.path.join(lg, "LG_SHORT.mp4") not in plan["files"],
              "D16: attached motion part must not be a unit of its own")
        check(os.path.join(lg, "LG_AMBIG.mp4") in plan["files"],
              "D16: video with two same-stem stills must be a unit of its own")
        check(live_of(os.path.join(lg, "LG_AMBIG.JPG")) == [] and live_of(os.path.join(lg, "LG_AMBIG.jpeg")) == [],
              "D16: two same-stem stills must attach the video to neither")
        check(os.path.join(lg, "LG_CID.mp4") in plan["files"],
              "D16: short video with a one-sided Live ID must be a unit of its own")
        check(live_of(os.path.join(lg, "LG_CID.jpg")) == [],
              "D16: still must not pair with a video whose Live ID it does not share")
        # D16 split sidecars: the still keeps its stem-level edits, the split
        # video carries only its file-level sidecars - never owned twice.
        g_vid = [g for g in plan["groups"]
                 if {m["path"] for m in g["members"]} >= {os.path.join(lg, "LG_LONG.mp4"), os.path.join(lg, "LG_LONG_COPY.mp4")}]
        check(len(g_vid) == 1, "D16: the split 10 s video and its copy must group together")
        if g_vid:
            m_orig = [m for m in g_vid[0]["members"] if m["path"] == os.path.join(lg, "LG_LONG.mp4")][0]
            check(sorted(os.path.basename(p) for p in m_orig["sidecars"]) ==
                  ["LG_LONG.mp4.supplemental-metadata.json", "LG_LONG.mp4.xmp"],
                  "D16: rejected video must own only its file-level sidecars, got %r" % (m_orig["sidecars"],))
            m_copy = [m for m in g_vid[0]["members"] if m["path"] == os.path.join(lg, "LG_LONG_COPY.mp4")][0]
            check(m_copy["sidecars"] == [],
                  "D16: the video copy must not own the other video's sidecars")
            still_sc = sorted(os.path.basename(p) for p in by_path[os.path.join(lg, "LG_LONG.jpg")]["sidecars"])
            check(still_sc == ["LG_LONG.aae", "LG_LONG.jpg.xmp", "LG_LONG.xmp"],
                  "D16: still must keep its own edits after the split, got %r" % (still_sc,))


REPEAT_N = 5
REPEAT_MAX_RATIO = 0.75   # a true re-encode must not be borderline: worst value/threshold ratio


def _pair_measure(scan, sl, ml, a, b):
    """Everything same_video() decides on, for one pair, from scratch (no cache): metadata,
    pHash fingerprints computed on 2 threads like scan.py, per-point pixel metrics, audio."""
    import concurrent.futures as cf
    meta = ml.exiftool_json([a, b])
    units = []
    for p in (a, b):
        u = {"path": p, "root": os.path.dirname(p), "size": os.path.getsize(p), "kind": "video",
             "sidecars": [], "live": []}
        scan.describe(u, meta)
        units.append(u)
    with cf.ThreadPoolExecutor(2) as ex:
        for u, vh in zip(units, ex.map(lambda u: sl.video_hashes(u["path"], u["duration"]), units)):
            u["feat"] = {"vid": [list(x) if x else None for x in vh]}
    A, B = units
    scan._AUDIO.clear()
    ok, why = scan.same_video(A, B)
    _, _, det = sl.verify_video_frames(a, b, (A["w"], A["h"]), (B["w"], B["h"]), A["duration"],
                                       B["duration"], all_points=True)
    fa, fb = scan.audio_of(A), scan.audio_of(B)
    return {"same": ok, "why": why, "durations": [A["duration"], B["duration"]],
            "phash": [A["feat"]["vid"], B["feat"]["vid"]],
            "points": [[f, r.get("max_tile"), r.get("mean"), r.get("bias"), r.get("lag")] for f, r in det],
            "audio": sl.compare_audio(fa, fb) if fa and fb else None}


def repeat_check(a, b):
    """Card D11: the VP9 re-encode pair, measured REPEAT_N times from scratch, must give the
    identical verdict and identical metrics (scan determinism), and a clear margin."""
    sys.path.insert(0, SCRIPTS)
    import medialib as ml
    import scan
    import simlib as sl
    runs = [_pair_measure(scan, sl, ml, a, b) for _ in range(REPEAT_N)]
    r0 = runs[0]
    same = all(json.dumps(r, sort_keys=True) == json.dumps(r0, sort_keys=True) for r in runs)
    check(same, f"VP9 pair: {REPEAT_N} repeated measurements differ (scan is nondeterministic)")
    check(r0["same"], f"VP9 pair: not same in the repeat check: {r0['why']}")
    worst = max([max(p[1] / sl.VIDEO_MAX_TILE, p[2] / sl.VIDEO_MEAN, p[3] / sl.VIDEO_BIAS)
                 for p in r0["points"] if p[1] is not None] or [9.9])
    au = r0["audio"] or {}
    print(f"\nVP9 fixture sha256 {sha(a)[:16]} / {sha(b)[:16]}")
    print(f"VP9 repeat x{REPEAT_N}: identical={same} same={r0['same']} durations={r0['durations']} "
          f"worst frame ratio {worst:.2f} (max tile {max(p[1] for p in r0['points'] if p[1] is not None)}, "
          f"mean {max(p[2] for p in r0['points'] if p[2] is not None)}, "
          f"bias {max(p[3] for p in r0['points'] if p[3] is not None)}); audio ncc {au.get('ncc')} "
          f"min window {au.get('min_window_ncc')} level dev {au.get('level_dev_db')}")
    check(worst <= REPEAT_MAX_RATIO, f"VP9 pair is borderline: worst frame ratio {worst:.2f} > {REPEAT_MAX_RATIO}")
    check(au.get("ncc") is not None and au["ncc"] >= sl.AUDIO_SAME_NCC + 0.03 and
          au.get("min_window_ncc") is not None and au["min_window_ncc"] >= sl.AUDIO_SAME_WIN_NCC + 0.05,
          f"VP9 pair audio is borderline: {au}")


# ------------------------------------------------------------------ Part 4: Takeout JSON across parts (D14)
def takeout_cross_part_tests():
    """D14: Takeout .json matcher across sibling parts + counter spellings (dedup side).

    Units attach their sidecar even when it lives in the sibling Takeout part at the same
    album-relative path, or carries a counter in the other spelling; the sidecar `title`
    field is the fallback; a json belonging to another file is never attached (P4); the
    json decides the keeper of an exact group. Every check below FAILS on the old code
    (verified: the old matcher never looks outside the media's own folder and folds no
    space counters); the two `stays orphan` guards pass there too (regression guards).
    """
    sys.path.insert(0, SCRIPTS)
    import medialib as ml
    import scan
    # direct matcher behaviour: space-counter spellings the old matcher misses
    check(ml.takeout_json_for("IMG_S (1).jpg", ["IMG_S.jpg.supplemental-metadata (1).json"])
          == "IMG_S.jpg.supplemental-metadata (1).json", "D14 space-counter sidecar not matched")
    check(ml.takeout_json_for("IMG_S(1).jpg", ["IMG_S.jpg.supplemental-metadata (1).json"])
          == "IMG_S.jpg.supplemental-metadata (1).json", "D14 space-counter sidecar (other spelling) not matched")
    check(ml.takeout_json_for("IMG_A.jpg", ["IMG_B.jpg.supplemental-metadata.json"]) is None,
          "D14 matcher attached another file's json")
    check(ml.takeout_title_matches("IMG_T.jpg", "IMG_T.jpg")
          and not ml.takeout_title_matches("IMG_T.jpg", "IMG_U.jpg"),
          "D14 title fallback does not name the file")
    # review round: real-name parens are not counters, folding only unifies (digits)
    check(ml.takeout_json_for("Photo (2023).jpg", ["Photo (2023).jpg.supplemental-met.json"])
          == "Photo (2023).jpg.supplemental-met.json",
          "D14 truncated sidecar keeps real-name (2023) parens")
    check(ml.takeout_json_for("DUP(1).jpg", ["DUP.jpg.supplemental-met.json"]) is None,
          "D14 DUP(1).jpg does not steal DUP.jpg's truncated sidecar")
    check(not ml.takeout_title_matches("Trip (Paris).jpg", "Trip(Paris).jpg"),
          "D14 Trip (Paris) vs Trip(Paris) stay distinct")
    check(ml.takeout_title_matches("img_s (1).JPG", "IMG_S(1).jpg")
          and ml.takeout_title_matches("CAF\u00c9 (1).jpg", "CAFE\u0301(1).jpg"),
          "D14 title match unifies counter space, case, NFC")
    # review round: one json, several claimants -> the carrier of the full name, else nobody
    check(ml.takeout_resolve_claims({"X.jpg.supplemental-metadata.json": ["a/X.jpg", "a/X(1).jpg"]})
          == {"a/X.jpg": "X.jpg.supplemental-metadata.json"},
          "D14 shared json goes to the carrier of the full name")
    check(ml.takeout_resolve_claims({"X.jpg.supplemental-metadata.json": ["a/X(1).jpg", "a/X(2).jpg"]})
          == {}, "D14 shared json with no name carrier attaches to nobody")

    tmp = os.path.realpath(tempfile.mkdtemp(prefix="dedup_takeout_"))
    try:
        # review round: the key is the path below the NEAREST Takeout* folder, () at the root
        kb1 = ml.takeout_album_key(os.path.join(tmp, "TakeoutBackup", "Takeout", "Google Fotos", "Album"))
        kb2 = ml.takeout_album_key(os.path.join(tmp, "TakeoutBackup", "Takeout (1)", "Google Fotos", "Album"))
        check(kb1 == kb2 == ("google fotos", "album"),
              f"D14 outer takeout* ancestor cannot split parts (got {kb1} vs {kb2})")
        check(ml.takeout_album_key(os.path.join(tmp, "Takeout")) == (),
              "D14 Takeout root shares the () key")
        check(ml.takeout_album_key(os.path.join(tmp, "plain")) is None,
              "D14 non-Takeout folders stay out of cross-part matching")
        lib, out = os.path.join(tmp, "lib"), os.path.join(tmp, "out")
        partA = os.path.join(lib, "Takeout", "Google Fotos")
        partB = os.path.join(lib, "Takeout (1)", "Google Fotos")
        partB2 = os.path.join(lib, "Takeout (2)", "Google Fotos")

        def tjson(path, title, ts="1000000000"):
            with open(path, "w", encoding="utf-8") as f:
                json.dump({"title": title, "photoTakenTime": {"timestamp": ts}}, f)

        os.makedirs(os.path.join(partA, "AlbumA"))
        photo(os.path.join(partA, "AlbumA", "IMG_A.jpg"), 21)
        os.makedirs(os.path.join(partB, "AlbumA"))
        tjson(os.path.join(partB, "AlbumA", "IMG_A.jpg.supplemental-metadata.json"), "IMG_A.jpg")

        os.makedirs(os.path.join(partA, "AlbumC"))
        photo(os.path.join(partA, "AlbumC", "IMG_C(1).jpg"), 22)
        os.makedirs(os.path.join(partB, "AlbumC"))
        tjson(os.path.join(partB, "AlbumC", "IMG_C.jpg.supplemental-metadata(1).json"), "IMG_C(1).jpg")

        os.makedirs(os.path.join(partA, "AlbumT"))
        photo(os.path.join(partA, "AlbumT", "IMG_T.jpg"), 23)
        os.makedirs(os.path.join(partB, "AlbumT"))
        tjson(os.path.join(partB, "AlbumT", "cut-past-recognition.json"), "IMG_T.jpg")

        os.makedirs(os.path.join(partA, "AlbumD"))
        photo(os.path.join(partA, "AlbumD", "DUP(1).jpg"), 24)
        os.makedirs(os.path.join(partB, "AlbumD"))
        tjson(os.path.join(partB, "AlbumD", "DUP.jpg.supplemental-metadata.json"), "DUP.jpg")

        os.makedirs(os.path.join(partA, "AlbumM"))
        photo(os.path.join(partA, "AlbumM", "AMB.jpg"), 25)
        os.makedirs(os.path.join(partB, "AlbumM"))
        os.makedirs(os.path.join(partB2, "AlbumM"))
        tjson(os.path.join(partB, "AlbumM", "AMB.jpg.supplemental-metadata.json"), "AMB.jpg", "1000000000")
        tjson(os.path.join(partB2, "AlbumM", "AMB.jpg.supplemental-metadata.json"), "AMB.jpg", "1222222222")

        os.makedirs(os.path.join(partA, "AlbumI"))
        photo(os.path.join(partA, "AlbumI", "ID.jpg"), 26)
        os.makedirs(os.path.join(partB, "AlbumI"))
        os.makedirs(os.path.join(partB2, "AlbumI"))
        tjson(os.path.join(partB, "AlbumI", "ID.jpg.supplemental-metadata.json"), "ID.jpg", "1000000000")
        tjson(os.path.join(partB2, "AlbumI", "ID.jpg.supplemental-metadata.json"), "ID.jpg", "1000000000")

        os.makedirs(os.path.join(lib, "plain"))
        photo(os.path.join(lib, "plain", "IMG_S (1).jpg"), 27)
        tjson(os.path.join(lib, "plain", "IMG_S.jpg.supplemental-metadata (1).json"), "IMG_S (1).jpg")

        os.makedirs(os.path.join(partA, "AlbumK"))
        photo(os.path.join(partA, "AlbumK", "K.jpg"), 28)
        os.makedirs(os.path.join(partA, "AlbumJ"))
        shutil.copy2(os.path.join(partA, "AlbumK", "K.jpg"), os.path.join(partA, "AlbumJ", "J.jpg"))
        os.makedirs(os.path.join(partB, "AlbumK"))
        tjson(os.path.join(partB, "AlbumK", "K.jpg.supplemental-metadata.json"), "K.jpg")

        # both exact copies carry their own cross-part json (same timestamp):
        # keeper falls through to the path, the loser still takes its json along
        os.makedirs(os.path.join(partA, "AlbumL"))
        photo(os.path.join(partA, "AlbumL", "L.jpg"), 29)
        os.makedirs(os.path.join(partA, "AlbumN"))
        shutil.copy2(os.path.join(partA, "AlbumL", "L.jpg"), os.path.join(partA, "AlbumN", "N.jpg"))
        os.makedirs(os.path.join(partB, "AlbumL"))
        os.makedirs(os.path.join(partB, "AlbumN"))
        tjson(os.path.join(partB, "AlbumL", "L.jpg.supplemental-metadata.json"), "L.jpg", "1000000000")
        tjson(os.path.join(partB, "AlbumN", "N.jpg.supplemental-metadata.json"), "N.jpg", "1000000000")

        # review round: own-folder `title` fallback (Takeout and non-Takeout alike)
        os.makedirs(os.path.join(partA, "AlbumO"))
        photo(os.path.join(partA, "AlbumO", "OWN.jpg"), 30)
        tjson(os.path.join(partA, "AlbumO", "cut-past-recognition.json"), "OWN.jpg")

        os.makedirs(os.path.join(lib, "plain2"))
        photo(os.path.join(lib, "plain2", "IMG_Q.jpg"), 31)
        tjson(os.path.join(lib, "plain2", "cut-past-recognition.json"), "IMG_Q.jpg")
        # non-Takeout folders stay isolated across directories
        photo(os.path.join(lib, "plain2", "OTHER.jpg"), 32)
        tjson(os.path.join(lib, "plain", "OTHER.jpg.supplemental-metadata.json"), "OTHER.jpg")
        ph_dir = os.path.join(lib, "plain2")

        # review round: an outer ancestor merely starting with `takeout` cannot split parts
        nestA = os.path.join(lib, "TakeoutBackup", "Takeout", "Google Fotos")
        nestB = os.path.join(lib, "TakeoutBackup", "Takeout (1)", "Google Fotos")
        os.makedirs(os.path.join(nestA, "AlbumB"))
        photo(os.path.join(nestA, "AlbumB", "B.jpg"), 33)
        os.makedirs(os.path.join(nestB, "AlbumB"))
        tjson(os.path.join(nestB, "AlbumB", "B.jpg.supplemental-metadata.json"), "B.jpg")

        # review round: files directly under the Takeout root share the () key
        photo(os.path.join(lib, "Takeout", "ROOT.jpg"), 34)
        tjson(os.path.join(lib, "Takeout (1)", "ROOT.jpg.supplemental-metadata.json"), "ROOT.jpg")

        # review round: truncated sidecar whose stem ends in real-name parens
        longstem = "A very long photo name from the trip of the year 1999 (2023)"
        os.makedirs(os.path.join(partA, "AlbumY"))
        photo(os.path.join(partA, "AlbumY", longstem + ".jpg"), 35)
        tjson(os.path.join(partA, "AlbumY", longstem + ".jpg.supplemental-met.json"), longstem + ".jpg")

        # review round: an exact filename match beats a conflicting `title` twin
        os.makedirs(os.path.join(partA, "AlbumW"))
        photo(os.path.join(partA, "AlbumW", "W.jpg"), 36)
        os.makedirs(os.path.join(partB, "AlbumW"))
        os.makedirs(os.path.join(partB2, "AlbumW"))
        tjson(os.path.join(partB, "AlbumW", "W.jpg.supplemental-metadata.json"), "W.jpg", "1000000000")
        tjson(os.path.join(partB2, "AlbumW", "cut-past-recognition.json"), "W.jpg", "1333333333")

        # PLACEHOLDER-SIDE (#228): claim phases never read a cloud placeholder.
        # A `title` sidecar that is a placeholder reports None (like an
        # unreadable sidecar), so the needy unit keeps no takeout instead of
        # triggering the download; identical-content arbitration between two
        # placeholder JSONs reports ambiguity (False) instead of hashing them.
        # Fail-before: the old claim code opened + hashed the flagged JSONs
        # (proven by the sabotage run: old title_of returned the title and
        # old _same_bytes returned True over the flagged pair).
        import types as _t
        import unittest.mock as _m

        def ph_bin(path, k=60):
            with open(path, "wb") as f:
                f.write(bytes(((k + i) % 251 for i in range(k))))

        ph_bin(os.path.join(ph_dir, "V.jpg"), 60)
        with open(os.path.join(ph_dir, "PH.jpg.supplemental-metadata.json"), "w",
                   encoding="utf-8") as _fj:
            import json as _jj
            _jj.dump({"title": "V.jpg", "photoTakenTime": {"timestamp": "1000000000"}}, _fj)
        flagged_ph = {os.path.realpath(os.path.join(ph_dir, "PH.jpg.supplemental-metadata.json"))}
        RECALL = 0x00400000
        FIELDS = ("st_mode", "st_ino", "st_dev", "st_nlink", "st_uid",
                  "st_gid", "st_size", "st_atime", "st_mtime", "st_ctime",
                  "st_atime_ns", "st_mtime_ns", "st_ctime_ns",
                  "st_blocks", "st_flags", "st_file_attributes")
        real_stat = os.stat

        def fake_ph_stat(path, *a, **k):
            s = real_stat(path, *a, **k)
            if os.path.realpath(path) in flagged_ph:
                d = {f: getattr(s, f, 0) for f in FIELDS}
                d.update(st_file_attributes=RECALL)
                return _t.SimpleNamespace(**d)
            return s

        opened = []
        real_open = open
        import builtins as _b

        def spy_open(path, *a, **k):
            try:
                if isinstance(path, (str, os.PathLike)) and \
                        os.path.realpath(path) in flagged_ph:
                    opened.append(os.path.realpath(path))
            except OSError:
                pass
            return real_open(path, *a, **k)

        with _m.patch.object(os, "stat", side_effect=fake_ph_stat):
            with _m.patch.object(_b, "open", side_effect=spy_open):
                check(ml.read_takeout_title(
                    os.path.join(ph_dir, "PH.jpg.supplemental-metadata.json")) is None,
                    "R2 placeholder: title_of a placeholder JSON reports None")
                check(scan._same_bytes(
                    [os.path.join(ph_dir, "PH.jpg.supplemental-metadata.json"),
                     os.path.join(ph_dir, "PH.jpg.supplemental-metadata.json")]) is False,
                    "R2 placeholder: _same_bytes over a placeholder reports ambiguity")
                check(ml.read_takeout_time(
                    os.path.join(ph_dir, "PH.jpg.supplemental-metadata.json")) is None,
                    "R2 placeholder: takeout time of a placeholder reports None")
        check(not opened,
              f"R2 placeholder: claim readers opened no placeholder JSON (opened={opened})")

        for base in (lib,):
            for dd, _, fs in os.walk(base):
                for f in fs:
                    os.utime(os.path.join(dd, f), (STAMP, STAMP))

        files = []
        for d, _, fs in os.walk(lib):
            for f in sorted(fs):
                p = os.path.join(d, f)
                st = os.stat(p)
                files.append((lib, p, st.st_size, float(st.st_mtime)))
        units, _tq = scan.build_units(files)
        got = {os.path.relpath(u["path"], lib).replace(os.sep, "/"): sorted(
                   os.path.relpath(s, lib).replace(os.sep, "/") for s in u["sidecars"])
               for u in units}
        exp = {
            "Takeout/Google Fotos/AlbumA/IMG_A.jpg":
                ["Takeout (1)/Google Fotos/AlbumA/IMG_A.jpg.supplemental-metadata.json"],
            "Takeout/Google Fotos/AlbumC/IMG_C(1).jpg":
                ["Takeout (1)/Google Fotos/AlbumC/IMG_C.jpg.supplemental-metadata(1).json"],
            "Takeout/Google Fotos/AlbumT/IMG_T.jpg":
                ["Takeout (1)/Google Fotos/AlbumT/cut-past-recognition.json"],
            "Takeout/Google Fotos/AlbumD/DUP(1).jpg": [],
            "Takeout/Google Fotos/AlbumM/AMB.jpg": [],
            "Takeout/Google Fotos/AlbumI/ID.jpg":
                ["Takeout (1)/Google Fotos/AlbumI/ID.jpg.supplemental-metadata.json",
                 "Takeout (2)/Google Fotos/AlbumI/ID.jpg.supplemental-metadata.json"],
            "plain/IMG_S (1).jpg": ["plain/IMG_S.jpg.supplemental-metadata (1).json"],
            "Takeout/Google Fotos/AlbumK/K.jpg":
                ["Takeout (1)/Google Fotos/AlbumK/K.jpg.supplemental-metadata.json"],
            "Takeout/Google Fotos/AlbumJ/J.jpg": [],
            "Takeout/Google Fotos/AlbumL/L.jpg":
                ["Takeout (1)/Google Fotos/AlbumL/L.jpg.supplemental-metadata.json"],
            "Takeout/Google Fotos/AlbumN/N.jpg":
                ["Takeout (1)/Google Fotos/AlbumN/N.jpg.supplemental-metadata.json"],
            "Takeout/Google Fotos/AlbumO/OWN.jpg":
                ["Takeout/Google Fotos/AlbumO/cut-past-recognition.json"],
            "plain2/IMG_Q.jpg": ["plain2/cut-past-recognition.json"],
            "plain2/OTHER.jpg": [],
            "TakeoutBackup/Takeout/Google Fotos/AlbumB/B.jpg":
                ["TakeoutBackup/Takeout (1)/Google Fotos/AlbumB/B.jpg.supplemental-metadata.json"],
            "Takeout/ROOT.jpg": ["Takeout (1)/ROOT.jpg.supplemental-metadata.json"],
            "Takeout/Google Fotos/AlbumY/" + longstem + ".jpg":
                ["Takeout/Google Fotos/AlbumY/" + longstem + ".jpg.supplemental-met.json"],
            "Takeout/Google Fotos/AlbumW/W.jpg":
                ["Takeout (1)/Google Fotos/AlbumW/W.jpg.supplemental-metadata.json"],
        }
        for rel, want in sorted(exp.items()):
            check(got.get(rel) == want, f"D14 sidecars of {rel}: got {got.get(rel)}, want {want}")
        # the conflicting `title` twin stays unclaimed once the exact match wins
        taken = [s for u in units for s in u["sidecars"]]
        check(os.path.join(partB2, "AlbumW", "cut-past-recognition.json") not in taken,
              f"D14 conflicting title twin attached: {taken}")

        # end to end: the cross-part json decides the keeper of the exact K/J group
        # (J has none, K keeps); the L/N group shows the other side (both carry one:
        # keeper falls through to the path, the loser takes its json along to
        # quarantine). Both jsons travel in the plan manifest; undo restores all.
        r = run([sys.executable, "-I", os.path.join(SCRIPTS, "scan.py"), lib, "--out", out,
                 "--min-age", "0", "--no-thumbs", "--workers", "2"])
        check(r.returncode == 0, "D14 scan.py failed: " + r.stdout[-300:] + r.stderr[-600:])
        if r.returncode != 0:
            return
        with open(os.path.join(out, "plan.json"), encoding="utf-8") as f:
            plan = json.load(f)
        kjpg = next((m for g in plan["groups"] for m in g["members"]
                     if m["path"].endswith(os.path.join("AlbumK", "K.jpg"))), None)
        check(kjpg is not None, "D14 K.jpg is in no duplicate group")
        if kjpg is not None:
            grp = next(g for g in plan["groups"] if any(m["path"] == kjpg["path"] for m in g["members"]))
            check(grp["keeper"].endswith(os.path.join("AlbumK", "K.jpg")),
                  f"D14 keeper should be the copy with the Takeout json, got {grp['keeper']}")
            check(kjpg["sidecars"] == [os.path.join(partB, "AlbumK", "K.jpg.supplemental-metadata.json")],
                  f"D14 K.jpg sidecars in plan: {kjpg['sidecars']}")
            check(os.path.join(partB, "AlbumK", "K.jpg.supplemental-metadata.json") in plan["manifest"],
                  "D14 cross-part json missing from the plan manifest")
        mjpg = next((m for g in plan["groups"] for m in g["members"]
                     if m["path"].endswith(os.path.join("AlbumN", "N.jpg"))), None)
        check(mjpg is not None, "D14 N.jpg is in no duplicate group")
        if mjpg is not None:
            grp = next(g for g in plan["groups"] if any(m["path"] == mjpg["path"] for m in g["members"]))
            check(grp["keeper"].endswith(os.path.join("AlbumL", "L.jpg")),
                  f"D14 keeper should fall through to the path when both carry a json, got {grp['keeper']}")
            check(mjpg["sidecars"] == [os.path.join(partB, "AlbumN", "N.jpg.supplemental-metadata.json")],
                  f"D14 N.jpg sidecars in plan: {mjpg['sidecars']}")
        r = run([sys.executable, "-I", os.path.join(SCRIPTS, "apply.py"), os.path.join(out, "plan.json"), "--apply"])
        check(r.returncode == 0, "D14 apply.py --apply failed: " + r.stdout[-400:] + r.stderr[-400:])
        # keeper K.jpg and its cross-part json stay in place; bare loser J.jpg is quarantined
        check(os.path.isfile(os.path.join(partA, "AlbumK", "K.jpg"))
              and os.path.isfile(os.path.join(partB, "AlbumK", "K.jpg.supplemental-metadata.json")),
              "D14 keeper K.jpg or its cross-part json was moved")
        check(os.path.isfile(os.path.join(lib, "_duplicados", "Takeout", "Google Fotos", "AlbumJ", "J.jpg")),
              "D14 loser J.jpg not quarantined")
        # loser N.jpg takes its cross-part json along to quarantine, verified by SHA-256
        check(os.path.isfile(os.path.join(lib, "_duplicados", "Takeout", "Google Fotos", "AlbumN", "N.jpg")),
              "D14 loser N.jpg not quarantined")
        check(os.path.isfile(os.path.join(lib, "_duplicados", "Takeout (1)", "Google Fotos", "AlbumN", "N.jpg.supplemental-metadata.json")),
              "D14 cross-part json not quarantined with its loser")
        r = run([sys.executable, "-I", os.path.join(SCRIPTS, "undo.py"), os.path.join(out, "journal.jsonl")])
        check(r.returncode == 0, "D14 undo.py failed: " + r.stdout[-400:] + r.stderr[-400:])
        check(os.path.isfile(os.path.join(partA, "AlbumN", "N.jpg"))
              and os.path.isfile(os.path.join(partB, "AlbumN", "N.jpg.supplemental-metadata.json")),
              "D14 undo did not restore the loser and its cross-part json")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# ------------------------------------------------------------------ Part 4b: Takeout matcher round 2 (PR #95 review)
def takeout_round2_tests():
    """Regression tests for the round-2 review findings (all reproduced before fixing).

    H1: a `X.jpg.supplemental-metadata(1).json` sidecar belongs to `X(1).jpg`;
        the `title` fallback must not hand it to `X.jpg`, in the same folder or
        across parts (one sidecar -> one file, GPTH Neo #139).
    H2: a truncated sidecar cut before the counter keeps no counter: `X(1).jpg`
        must not match `X.jpg`'s cut sidecar.
    M1: only a real `Takeout` / `Takeout (N)` export root counts: an album called
        `Takeout pizza` and a `takeout-old` folder stay out of cross-part matching.
    M2: a literal Windows ` (N)` name (`IMG (2).jpg`) is not a Takeout counter and
        must not match Takeout's `IMG(2).jpg` sidecar (a wrong date is worse
        than none).
    M4: a filename match in a sibling part beats an own-folder `title` fallback.
    L1: unreadable sidecars never crash the scan (deep nesting) and huge JSON
        files are not parsed.
    L2: P4 skips are surfaced (build_units reports cross-part attach/ambiguous).
    L3: byte-identical sidecar copies in several parts are all claimed and travel
        with their unit.
    L4: both counter spellings stay visible to the matcher (no folded twin hides
        the other).
    """
    sys.path.insert(0, SCRIPTS)
    import medialib as ml
    import scan

    def wbin(path, k=100):
        with open(path, "wb") as f:
            f.write(bytes(((k + i) % 251 for i in range(k))))

    def wjson(path, title, ts="1000000000"):
        with open(path, "w", encoding="utf-8") as f:
            json.dump({"title": title, "photoTakenTime": {"timestamp": ts}}, f)

    def units_of(lib):
        files = []
        for d, _, fs in os.walk(lib):
            for f in sorted(fs):
                p = os.path.join(d, f)
                st = os.stat(p)
                files.append((lib, p, st.st_size, float(st.st_mtime)))
        r = scan.build_units(files)
        if isinstance(r, tuple):  # post-fix: (units, stats)
            return r
        return r, {}

    # H1: the counter carrier wins the shared sidecar
    check(ml.takeout_resolve_claims(
        {"X.jpg.supplemental-metadata(1).json": ["a/X(1).jpg", "a/X.jpg"]})
        == {"a/X(1).jpg": "X.jpg.supplemental-metadata(1).json"},
        "R2 H1 duplicate sidecar goes to its (1) carrier, not the bare original")

    # H1 same-folder end to end: title twin must not steal the dup's sidecar
    tmp = os.path.realpath(tempfile.mkdtemp(prefix="dedup_r2_"))
    try:
        d = os.path.join(tmp, "lib", "Takeout", "AlbumH")
        os.makedirs(d)
        wbin(os.path.join(d, "X.jpg"), 100)
        wbin(os.path.join(d, "X(1).jpg"), 101)
        wjson(os.path.join(d, "X.jpg.supplemental-metadata(1).json"), "X.jpg")
        units, _st = units_of(os.path.join(tmp, "lib"))
        got = {os.path.basename(u["path"]): sorted(os.path.basename(s) for s in u["sidecars"])
               for u in units}
        check(got.get("X(1).jpg") == ["X.jpg.supplemental-metadata(1).json"]
              and got.get("X.jpg") == [],
              f"R2 H1 same-folder title fallback keeps the dup sidecar (got {got})")

        # H1b cross-part: one sidecar is never attached to two units
        lib = os.path.join(tmp, "lib2")
        os.makedirs(os.path.join(lib, "Takeout", "Album"))
        os.makedirs(os.path.join(lib, "Takeout (1)", "Album"))
        wbin(os.path.join(lib, "Takeout", "Album", "X.jpg"), 102)
        wbin(os.path.join(lib, "Takeout", "Album", "X(1).jpg"), 103)
        wjson(os.path.join(lib, "Takeout (1)", "Album", "X.jpg.supplemental-metadata(1).json"), "X.jpg")
        units, _st = units_of(lib)
        takes = sorted(u.get("takeout") or "" for u in units)
        check(len([t for t in takes if t]) <= 1
              and not any(u["path"].endswith("X.jpg") and u.get("takeout") for u in units),
              f"R2 H1 one sidecar attaches to at most one unit (got {takes})")

        # H2: long-name truncation keeps the counter requirement
        lstem = "H" * 55
        cut = lstem[:46] + ".json"
        check(ml.takeout_json_for(lstem + ".jpg", [cut]) == cut,
              "R2 H2 bare file still matches its own cut sidecar")
        check(ml.takeout_json_for(lstem + "(1).jpg", [cut]) is None,
              "R2 H2 counter file must not match the bare file's cut sidecar")

        # M1: albums and folders merely starting with `takeout` stay out
        check(ml.takeout_album_key(os.path.join(tmp, "Takeout", "Google Fotos", "Takeout pizza"))
              == ("google fotos", "takeout pizza"),
              "R2 M1 album named `Takeout pizza` is an album, not the export root")
        check(ml.takeout_album_key(os.path.join(tmp, "takeout-old", "plain")) is None,
              "R2 M1 takeout-old is not a Takeout tree")
        check(ml.takeout_album_key(os.path.join(tmp, "Takeout (12)", "Google Fotos")) == ("google fotos",),
              "R2 M1 Takeout (N) roots still match")

        # M2: literal Windows ` (N)` names are not Takeout counters
        check(ml.takeout_json_for("IMG (2).jpg", ["IMG.jpg.supplemental-metadata(2).json"]) is None,
              "R2 M2 literal `IMG (2).jpg` must not take IMG(2).jpg's sidecar")
        check(ml.takeout_json_for("IMG_S (1).jpg", ["IMG_S.jpg.supplemental-metadata (1).json"])
              == "IMG_S.jpg.supplemental-metadata (1).json",
              "R2 M2 same-spacing counter sidecar still matches")

        # M4: cross-part filename match beats own-folder title fallback
        lib4 = os.path.join(tmp, "lib4")
        os.makedirs(os.path.join(lib4, "Takeout", "AlbumW"))
        os.makedirs(os.path.join(lib4, "Takeout (1)", "AlbumW"))
        wbin(os.path.join(lib4, "Takeout", "AlbumW", "W.jpg"), 104)
        wjson(os.path.join(lib4, "Takeout", "AlbumW", "cut-past-recognition.json"), "W.jpg", "1333333333")
        wjson(os.path.join(lib4, "Takeout (1)", "AlbumW", "W.jpg.supplemental-metadata.json"), "W.jpg")
        units, _st = units_of(lib4)
        w = next(u for u in units if u["path"].endswith("W.jpg"))
        check((w.get("takeout") or "").endswith(os.path.join(
            "Takeout (1)", "AlbumW", "W.jpg.supplemental-metadata.json")),
              f"R2 M4 exact cross-part match beats local title twin (got {w.get('takeout')})")
        taken = [s for u in units for s in u["sidecars"]]
        check(os.path.join(lib4, "Takeout", "AlbumW", "cut-past-recognition.json") not in taken,
              "R2 M4 losing local title twin stays unclaimed")

        # L2 + P4: two different-byte name matches in sibling parts attach nothing
        # and the skip is reported instead of silently dropped
        libq = os.path.join(tmp, "libq")
        for sub in ("Takeout/AlbumQ", "Takeout (1)/AlbumQ", "Takeout (2)/AlbumQ"):
            os.makedirs(os.path.join(libq, sub))
        wbin(os.path.join(libq, "Takeout", "AlbumQ", "Q.jpg"), 105)
        wjson(os.path.join(libq, "Takeout (1)", "AlbumQ", "Q.jpg.supplemental-metadata.json"), "Q.jpg", "1000000000")
        wjson(os.path.join(libq, "Takeout (2)", "AlbumQ", "Q.jpg.supplemental-metadata.json"), "Q.jpg", "1222222222")
        units, stats = units_of(libq)
        q = next(u for u in units if u["path"].endswith("Q.jpg"))
        check(q.get("takeout") is None and q["sidecars"] == [],
              f"R2 P4 conflicting cross-part sidecars attach nothing (got {q.get('takeout')})")
        check(stats.get("cross_ambiguous", 0) >= 1,
              f"R2 L2 P4 skips are reported, not dropped (got {stats})")

        # L3: byte-identical copies in every part are all claimed and travel along
        libi = os.path.join(tmp, "libi")
        for sub in ("Takeout/AlbumI", "Takeout (1)/AlbumI", "Takeout (2)/AlbumI"):
            os.makedirs(os.path.join(libi, sub))
        wbin(os.path.join(libi, "Takeout", "AlbumI", "ID.jpg"), 106)
        wjson(os.path.join(libi, "Takeout (1)", "AlbumI", "ID.jpg.supplemental-metadata.json"), "ID.jpg")
        wjson(os.path.join(libi, "Takeout (2)", "AlbumI", "ID.jpg.supplemental-metadata.json"), "ID.jpg")
        units, _st = units_of(libi)
        unit = next(u for u in units if u["path"].endswith("ID.jpg"))
        check(sorted(os.path.relpath(s, libi).replace(os.sep, "/") for s in unit["sidecars"]) ==
              ["Takeout (1)/AlbumI/ID.jpg.supplemental-metadata.json",
               "Takeout (2)/AlbumI/ID.jpg.supplemental-metadata.json"],
              f"R2 L3 identical copies all travel with the unit (got {unit['sidecars']})")

        # L1: hostile sidecars never crash the scan and huge files are not parsed
        deep = os.path.join(tmp, "deep.json")
        with open(deep, "w", encoding="utf-8") as f:
            f.write("[" * 20000 + "]" * 20000)
        check(ml.read_takeout_title(deep) is None,
              "R2 L1 deeply nested JSON must not raise")
        big = os.path.join(tmp, "big.json")
        with open(big, "w", encoding="utf-8") as f:
            f.write('{"title": "' + "B" * (2 * 1024 * 1024) + '"}')
        try:
            check(ml.read_takeout_title(big) is None,
                  "R2 L1 oversized JSON is skipped, not fully parsed")
        except MemoryError:
            check(False, "R2 L1 oversized JSON is skipped, not fully parsed (MemoryError)")

        # L4: both counter spellings stay visible (no folded twin hides the other)
        pre = ml.takeout_precompute(["X.jpg.supplemental-metadata (1).json",
                                     "X.jpg.supplemental-metadata(1).json"])
        check(sum(len(v) for v in pre[1].values()) == 2,
              "R2 L4 folded index keeps both counter spellings")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# ------------------------------------------------------------------ Part 4c: whole-unit skip + shared cache (#88)
def part4_unit_skip():
    """X03 follow-up (#88): a Live pair with one young member is skipped WHOLE -
    the still is not hashed, grouped or moved - and a second scan of the
    unchanged library re-hashes 0 files. Fails on the pre-#88 scan, where the
    still was grouped with byte-identical copies while its .mov waited alone."""
    if "libx264" not in encoders():
        skip("whole-unit skip (Live pair)", "this ffmpeg has no libx264 encoder")
        return
    tmp = os.path.realpath(tempfile.mkdtemp(prefix="dedup_unitskip_"))
    try:
        lib, out = os.path.join(tmp, "lib"), os.path.join(tmp, "out")
        os.makedirs(lib)
        photo(os.path.join(lib, "still.jpg"), 21)
        shutil.copy2(os.path.join(lib, "still.jpg"), os.path.join(lib, "still_copy.jpg"))
        photo(os.path.join(lib, "IMG_8001.jpg"), 21)  # byte-identical still, but Live-paired
        video(os.path.join(lib, "IMG_8001.mov"), seconds=2, audio="anullsrc=r=44100:cl=mono")
        for p in (os.path.join(lib, "still.jpg"), os.path.join(lib, "still_copy.jpg"), os.path.join(lib, "IMG_8001.jpg")):
            os.utime(p, (STAMP, STAMP))
        # the .mov keeps its fresh mtime: the young member of the Live unit

        def scan1():
            return run([sys.executable, "-I", os.path.join(SCRIPTS, "scan.py"), lib, "--out", out,
                        "--min-age", "10", "--no-thumbs", "--workers", "2"])

        r = scan1()
        check(r.returncode == 0, "unit-skip scan.py failed: " + r.stdout[-300:] + r.stderr[-600:])
        if r.returncode != 0:
            return
        with open(os.path.join(out, "plan.json")) as f:
            plan = json.load(f)
        skipped = {s["path"]: s["reason"] for s in plan["skipped"]}
        reason = skipped.get(os.path.join(lib, "IMG_8001.jpg"), "")
        check("IMG_8001.mov" in reason and "unit" in reason,
              f"Live still not skipped whole (reason: {reason!r})")
        grouped = [m["path"] for g in plan["groups"] for m in g["members"]]
        check(os.path.join(lib, "IMG_8001.jpg") not in grouped and os.path.join(lib, "IMG_8001.mov") not in grouped,
              "young Live pair leaked into a duplicate group")
        dup = [g for g in plan["groups"]
               if {m["path"] for m in g["members"]} == {os.path.join(lib, "still.jpg"), os.path.join(lib, "still_copy.jpg")}]
        check(len(dup) == 1 and dup[0]["tier"] == "exact",
              "the ageing duplicate pair should still group exact")
        misses1 = [int(n) for n in re.findall(r"(\d+) misses", r.stderr)]
        check(sum(misses1) > 0, f"first scan should hash (misses: {misses1})")
        check(os.path.isfile(os.environ["XDG_CACHE_HOME"] + "/media-tools/shared-cache.sqlite3"),
              "shared cache not written to the temp XDG_CACHE_HOME")
        check(not os.path.exists(os.path.join(out, "cache.sqlite")),
              "per-plan cache.sqlite should be gone (shared cache now)")

        r = scan1()
        check(r.returncode == 0, "re-scan failed: " + r.stderr[-600:])
        misses2 = [int(n) for n in re.findall(r"(\d+) misses", r.stderr)]
        check(misses2 and sum(misses2) == 0,
              f"second scan of the unchanged library re-hashed (misses: {misses2})")
        with open(os.path.join(out, "plan.json")) as f:
            plan2 = json.load(f)
        plan.pop("created", None)
        plan2.pop("created", None)
        check(plan == plan2, "re-scan plan differs (minus created)")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# ------------------------------------------------------------------ Part 5: shared-cache edges + unit gate (#106 round)
def part5_cache_edges():
    """Advisor-round edges for #88, no ffmpeg needed: a young sidecar holds back
    its still, sparse stubs read as placeholders, same-size restored-mtime edits
    invalidate via ctime, racy/min-age files are read but never stored, a disabled
    cache is a quiet miss, prune drops stale-version/missing rows (scoped by roots,
    including roots=["/"]), an unwritable path degrades quietly, concurrent
    degradation never raises, fresh caches are 0600/0700, exiftool rows are stable
    with and without cache, symlink rows are independent dicts, sha256 rows stay
    unversioned (shared cross-skill), and an orphan-only scan exercises the
    per-file skipped loop with --cache ""."""
    sys.path.insert(0, SCRIPTS)
    import medialib as ml
    tmp = os.path.realpath(tempfile.mkdtemp(prefix="dedup_cacheedges_"))
    try:
        old = 1_600_000_000
        now = time.time()
        still = os.path.join(tmp, "IMG_9001.jpg")
        open(still, "wb").write(b"\xff\xd8" + b"0" * 5000)
        side = os.path.join(tmp, "IMG_9001.xmp")
        open(side, "wb").write(b"<xmp/>")
        for p in (still, side):
            os.utime(p, (old, old))
        check(ml.unit_skip_reason([still, side], now, 600) is None,
              "aged unit should not wait")
        os.utime(side, (now, now))
        reason = ml.unit_skip_reason([still, side], now, 600)
        check(reason is not None and "unit" in reason and "IMG_9001.xmp" in reason,
              f"young sidecar should hold back the whole unit (reason: {reason!r})")
        stub = os.path.join(tmp, "cloud.jpg")
        open(stub, "wb").write(b"tiny")
        os.utime(stub, (old, old))

        class FakeStub:
            st_size = 1 << 20
            st_blocks = 0
            st_flags = 0

        check(ml.is_placeholder(stub, FakeStub()), "sparse stub not detected as cloud placeholder")
        import unittest.mock as mock
        real_stat = os.stat

        def fake_stat(p, *a, **k):
            if os.path.realpath(p) == os.path.realpath(stub):
                return FakeStub()
            return real_stat(p, *a, **k)

        with mock.patch.object(os, "stat", side_effect=fake_stat):
            r = ml.unit_skip_reason([stub], now, 0)
        check(r is not None and "placeholder" in r,
              f"placeholder should gate the unit ({r!r})")

        # PLACEHOLDER-WIN (#227): Windows Cloud Files attributes gate the unit
        # on any OS (no st_blocks on Windows, so the sparse branch cannot fire
        # there). Fails on the previous shared/medialib.py.
        class FakeWin:
            st_size = 1 << 20
            st_blocks = 8
            st_flags = 0
            st_file_attributes = 0x00400000  # RECALL_ON_DATA_ACCESS

        class FakeWinOff:
            st_size = 1 << 20
            st_blocks = 8
            st_flags = 0
            st_file_attributes = 0x00001000  # OFFLINE

        class FakeHydrated:
            st_size = 1 << 20
            st_blocks = 8
            st_flags = 0
            st_file_attributes = 0x80  # plain ARCHIVE

        check(ml.is_placeholder(stub, FakeWin()),
              "RECALL_ON_DATA_ACCESS not detected as cloud placeholder")
        check(ml.is_placeholder(stub, FakeWinOff()),
              "OFFLINE not detected as cloud placeholder")
        check(not ml.is_placeholder(stub, FakeHydrated()),
              "hydrated file wrongly detected as cloud placeholder")

        def fake_win_stat(p, *a, **k):
            if os.path.realpath(p) == os.path.realpath(stub):
                return FakeWin()
            return real_stat(p, *a, **k)

        with mock.patch.object(os, "stat", side_effect=fake_win_stat):
            rw = ml.unit_skip_reason([still, stub], now, 0)
        check(rw is not None and "placeholder" in rw and "unit" in rw,
              f"Windows-flagged member should hold back the whole unit ({rw!r})")

        cpath = os.path.join(tmp, "cache", "shared-cache.sqlite3")
        c = ml.SharedCache(cpath)
        f = os.path.join(tmp, "doc.bin")
        open(f, "wb").write(b"A" * 1000)
        os.utime(f, (old, old))
        h = ml.sha256_cached(c, f)
        check(c.get(f, "sha256") == h, "sha256 not cached")
        real = os.path.realpath(f)
        stored_ctime = c.db.execute("SELECT ctime_ns FROM media_cache WHERE path=?",
                                    (real,)).fetchone()[0]
        if os.name == "nt":
            # Windows st_ctime is the birth time, not the change time: rewriting the
            # file never moves it, so the setup loop below cannot terminate there.
            skip("ctime invalidation", "Windows st_ctime is birthtime")
        else:
            i = 0
            while os.stat(f).st_ctime_ns == stored_ctime and i < 500:
                with open(f, "r+b") as fh:
                    fh.write(bytes([(i + 66) % 256]) * 1000)
                os.utime(f, (old, old))
                i += 1
            check(os.stat(f).st_ctime_ns != stored_ctime, "test setup: clock never advanced")
            check(c.get(f, "sha256") is None,
                  "same-size restored-mtime edit must invalidate via ctime")
        fresh = os.path.join(tmp, "fresh.bin")
        open(fresh, "wb").write(b"F" * 100)
        st0 = os.stat(fresh)
        check(c.put(fresh, "k", "v", None) is False, "racy file must not be stored")
        check(c.put(fresh, "k", "v", None, 3600) is False,
              "min-age file must not be stored")
        dis = ml.SharedCache(None)
        check(dis.get(f, "sha256") is None and dis.put(f, "k", "v", None) is False,
              "disabled cache must miss/no-store")
        check(dis.prune([tmp]) == 0, "disabled prune must be 0")
        dis.commit()
        dis.close()
        with c.lock:
            c.db.execute("INSERT OR REPLACE INTO media_cache VALUES (?,?,?,?,?,?,?,?,?)",
                         (real, 1, 2, 3, 4, 5, '{"other": 1}', "stalekey", '"v"'))
            c.db.commit()
        missing = os.path.join(tmp, "gone.bin")
        open(missing, "wb").write(b"m")
        os.utime(missing, (old, old))
        c.put(missing, "k", "v", None)
        c.commit()
        os.remove(missing)
        outside = os.path.realpath(tempfile.mkdtemp(prefix="dedup_outside_"))
        out_missing = os.path.join(outside, "gone2.bin")
        open(out_missing, "wb").write(b"m")
        os.utime(out_missing, (old, old))
        c.put(out_missing, "k", "v", None)
        c.commit()
        os.remove(out_missing)
        out_keep = os.path.join(outside, "keep.bin")
        open(out_keep, "wb").write(b"m")
        os.utime(out_keep, (old, old))
        c.put(out_keep, "k", "v", None)
        c.commit()
        check(c.prune([tmp]) == 2, "prune should drop the stale-version + missing rows")
        check(c.get(out_keep, "k") == "v", "prune must not touch paths outside roots")
        # "/" is only the whole machine on POSIX: on Windows the checkout (D:)
        # and Temp (C:) live on different drives, so sweep the tmp filesystem root.
        fsroot = os.path.splitdrive(os.path.realpath(tmp))[0] + os.sep
        check(c.prune([fsroot]) == 1, "roots=[filesystem root] must sweep every missing path")
        blocker = os.path.join(tmp, "not-a-dir")
        open(blocker, "wb").write(b"x")  # a file, not a dir: fails on every OS
        bad = ml.SharedCache(os.path.join(blocker, "x.sqlite3"))
        check(bad.degraded and bad.get(f, "k") is None and bad.put(f, "k", "v", None) is False,
              "unwritable cache must degrade quietly")
        bad.commit()
        bad.close()
        check(bad.prune([tmp]) == 0, "degraded prune must be 0")
        c2 = ml.SharedCache(os.path.join(tmp, "race.sqlite3"))
        open(fresh, "ab").write(b"1")
        os.utime(fresh, (old, old))
        st0 = os.stat(fresh)
        c2.put(fresh, "sha256", "v", None)
        c2.commit()
        real_lock = c2.lock

        class FlakyLock:
            def __enter__(self):
                if c2.db is not None:
                    c2.db.close()
                    c2.db = None
                return real_lock.__enter__()

            def __exit__(self, *a):
                return real_lock.__exit__(*a)

        c2.lock = FlakyLock()
        try:
            check(c2.get(fresh, "sha256") is None, "degrade mid-get must be a miss")
            check(c2.put_if_unchanged(fresh, "sha256", "v", None, st0) is False,
                  "degrade mid-put must refuse")
            c2.commit()
            c2.close()
        except AttributeError as e:
            check(False, f"concurrent degrade raised AttributeError: {e}")
        finally:
            c2.lock = real_lock
        import stat as statmod
        if os.name == "nt":
            # Windows chmod is a read-only-flag toggle: no 0600/0700 permission bits exist.
            skip("cache file/dir modes", "Windows has no POSIX permission bits")
        else:
            check(statmod.S_IMODE(os.stat(cpath).st_mode) == 0o600,
                  "cache file must be 0600, got %s" % oct(statmod.S_IMODE(os.stat(cpath).st_mode)))
            check(statmod.S_IMODE(os.stat(os.path.dirname(cpath)).st_mode) == 0o700,
                  "cache dir must be 0700")
        import subprocess as sp
        calls = []
        orig_run = sp.run

        def boom(*a, **k):
            calls.append(1)
            raise OSError("no exiftool")

        ml._EXIFTOOL_VERSION = None
        ml._EXIFTOOL_PROBED = False
        sp.run = boom
        try:
            check(ml.exiftool_version() is None, "missing exiftool must read as None")
            ml.exiftool_version()
            ml.exiftool_version()
        finally:
            sp.run = orig_run
            ml._EXIFTOOL_VERSION = None
            ml._EXIFTOOL_PROBED = False
        check(len(calls) == 1, f"missing exiftool re-spawned {len(calls)}x, want 1")
        real_reader = ml.exiftool_json

        def fake(paths, extra=None):
            return {os.path.abspath(p): {"Make": "X", "System:FileAccessDate": "t",
                                         "System:FileInodeChangeDate": "t"} for p in paths}

        ml.exiftool_json = fake
        try:
            row = ml.exiftool_json_cached(None, [f])[os.path.abspath(f)]
            check("System:FileAccessDate" not in row and "System:FileInodeChangeDate" not in row,
                  "cache=None must strip volatile tags too")
            link = os.path.join(tmp, "link.bin")
            try:
                os.symlink(f, link)
            except OSError:
                link = None
            if link is None:
                skip("symlink rows", "cannot create symlinks here")
            else:
                seeded = ml.SharedCache(os.path.join(tmp, "sym.sqlite3"))
                out = ml.exiftool_json_cached(seeded, [f, link], versions={"t": 1})
                a1, a2 = os.path.abspath(f), os.path.abspath(link)
                check(out[a1] == out[a2] and out[a1] is not out[a2],
                      "symlink rows must be equal but independent dicts")
                out[a1]["Make"] = "MUT"
                check(out[a2]["Make"] == "X", "mutating one symlink row leaked into the other")
                check("System:FileAccessDate" not in out[a2], "cached rows must be stable")
                seeded.close()
        finally:
            ml.exiftool_json = real_reader
        check(ml.sha256_cached(c, f) is not None, "cross-skill sha256 read failed")
        hits_before = c.hits("sha256")
        ml.sha256_cached(c, f)
        check(c.hits("sha256") == hits_before + 1, "unversioned sha256 must hit across callers")
        c.commit()
        import sqlite3
        rows = sqlite3.connect(cpath).execute(
            "SELECT versions FROM media_cache WHERE key='sha256'").fetchall()
        check(rows and all(json.loads(v[0]) == {"_shared_cache": 1} for v in rows),
              f"sha256 rows must be unversioned, got {rows}")
        c.close()
        lib, out = os.path.join(tmp, "lib"), os.path.join(tmp, "out")
        os.makedirs(lib)
        open(os.path.join(lib, "notes.txt"), "w").write("hello")
        os.utime(os.path.join(lib, "notes.txt"), (old, old))
        young_txt = os.path.join(lib, "syncing.txt")
        open(young_txt, "w").write("sync")
        r = run([sys.executable, "-I", os.path.join(SCRIPTS, "scan.py"), lib, "--out", out,
                 "--min-age", "10", "--no-thumbs", "--cache", ""])
        check(r.returncode == 0, "orphan-only scan with --cache '' failed: " + r.stderr[-400:])
        if r.returncode == 0:
            plan = json.load(open(os.path.join(out, "plan.json")))
            sk = {s["path"]: s["reason"] for s in plan["skipped"]}
            check(young_txt in sk and "sync" in sk[young_txt],
                  f"young orphan must be skipped as syncing ({sk})")
            check(os.path.join(lib, "notes.txt") not in sk, "aged orphan must not be skipped")
            check("skipped: 1" in open(os.path.join(out, "summary.txt")).read(), "summary skipped count wrong")
        shutil.rmtree(outside, ignore_errors=True)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def part5b_windows_placeholder_e2e():
    """DEDUP-SAFETY2 (DoD #227 per skill): end-to-end scan with a Windows
    Cloud-Files placeholder member - the whole capture unit (still + sidecar)
    waits instead of hashing, the evicted sidecar is never opened (a read
    would trigger the download), and the unrelated aged pair still groups
    exact. Fails on the pre-#227 scan, where the placeholder was hashed and
    grouped instead of holding its whole unit back."""
    import contextlib
    import io
    import unittest.mock as mock
    sys.path.insert(0, SCRIPTS)
    import scan as sc
    tmp = os.path.realpath(tempfile.mkdtemp(prefix="dedup_winph_"))
    try:
        lib, out = os.path.join(tmp, "lib"), os.path.join(tmp, "out")
        os.makedirs(lib)
        photo(os.path.join(lib, "still.jpg"), 21)
        shutil.copy2(os.path.join(lib, "still.jpg"),
                     os.path.join(lib, "still_copy.jpg"))
        photo(os.path.join(lib, "IMG_8001.jpg"), 22)
        xmp = os.path.join(lib, "IMG_8001.jpg.xmp")
        open(xmp, "w").write("<x:xmpmeta><rdf:Description>"
                             "<xmp:CreateDate>2021:05:06 07:08:09</xmp:CreateDate>"
                             "</rdf:Description></x:xmpmeta>")
        for p in (os.path.join(lib, "still.jpg"),
                  os.path.join(lib, "still_copy.jpg"),
                  os.path.join(lib, "IMG_8001.jpg"), xmp):
            os.utime(p, (STAMP, STAMP))
        target = os.path.realpath(xmp)

        class FakeWin:
            st_blocks = 8
            st_flags = 0
            st_file_attributes = 0x00400000  # RECALL_ON_DATA_ACCESS

        real_stat = os.stat
        size = real_stat(target).st_size

        def fake_stat(path, *a, **k):
            if os.path.realpath(path) == target:
                st = FakeWin()
                st.st_size = size
                return st
            return real_stat(path, *a, **k)

        real_open = open
        opened = []

        def spy_open(path, *a, **k):
            if os.path.realpath(str(path)) == target:
                opened.append(str(path))
            return real_open(path, *a, **k)

        argv = ["scan.py", lib, "--out", out, "--min-age", "10",
                "--no-thumbs", "--workers", "1", "--cache", ""]
        old = sys.argv
        sys.argv = argv
        try:
            with mock.patch.object(os, "stat", side_effect=fake_stat), \
                    mock.patch("builtins.open", side_effect=spy_open), \
                    contextlib.redirect_stdout(io.StringIO()), \
                    contextlib.redirect_stderr(io.StringIO()):
                sc.main()
        except SystemExit as exc:
            check(False, f"windows-placeholder e2e scan exited {exc!r}")
            return
        finally:
            sys.argv = old
        with open(os.path.join(out, "plan.json")) as f:
            plan = json.load(f)
        grouped = {m["path"] for g in plan["groups"] for m in g["members"]}
        pair = {os.path.join(lib, "still.jpg"), os.path.join(lib, "still_copy.jpg")}
        check(pair <= grouped,
              "the unrelated aged pair must still group exact")
        check(os.path.join(lib, "IMG_8001.jpg") not in grouped,
              "the Windows-flagged member leaked into a duplicate group")
        skipped = {s["path"]: s["reason"] for s in plan["skipped"]}
        reason = skipped.get(os.path.join(lib, "IMG_8001.jpg"), "")
        check("placeholder" in reason and "unit" in reason,
              f"evicted still must wait whole with its sidecar (reason: {reason!r})")
        check(opened == [],
              f"the evicted sidecar must never be opened (a read would download it): {opened!r}")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def part6_exclude_list():
    """G5/247: --exclude-list FILE holds back whole capture units (#247 dead-end).

    A user rejecting a group in the review UI exports keep.csv; re-scanning with
    it must hold those files' WHOLE units (still + Live video + sidecars) out of
    the plan instead of leaving the agent with no safe path. A repair-list.csv
    `path` column is accepted too; missing lists are refused; unmatched entries
    are reported, never silent. Fails behaviourally without whole-unit
    holdback (#331): the list below names a unit's SIDECAR (and its Live
    video), not its main still, so a scan that only matches/skips the main
    path leaves the still planned and counts 1 file instead of 3; the
    assertions below (unit held back whole, reason, summary count, keep.csv
    dissolves the group) fail for content reasons.
    """
    if "libx264" not in encoders():
        skip("exclude-list (whole-unit holdback)", "this ffmpeg has no libx264 encoder")
        return
    tmp = os.path.realpath(tempfile.mkdtemp(prefix="dedup_excl_"))
    try:
        lib = os.path.join(tmp, "lib")
        os.makedirs(lib)
        a = os.path.join(lib, "a.jpg")
        photo(a, 5)
        acopy = os.path.join(lib, "a_copy.jpg")
        shutil.copy2(a, acopy)
        u = os.path.join(lib, "u.jpg")
        photo(u, 6)
        uxmp = os.path.join(lib, "u.jpg.xmp")
        open(uxmp, "w").write("<x:xmpmeta xmlns:x='adobe:ns:meta/'/>")
        umov = os.path.join(lib, "u.mov")
        video(umov, seconds=2)
        for p in (a, acopy, u, uxmp, umov):
            os.utime(p, (STAMP, STAMP))

        def scan(out, *extra):
            return run([sys.executable, "-I", os.path.join(SCRIPTS, "scan.py"), lib,
                        "--out", out, "--min-age", "10", "--no-thumbs",
                        "--workers", "2", "--cache", ""] + list(extra))

        def grouped(plan):
            out = set()
            for g in plan["groups"]:
                for m in g["members"]:
                    out.add(m["path"])
                    out.update(m.get("sidecars", []))
                    out.update(m.get("live", []))
            return out

        r = scan(os.path.join(tmp, "out0"))
        check(r.returncode == 0, "exclude-list baseline scan.py failed: " + r.stderr[-600:])
        if r.returncode != 0:
            return
        plan0 = json.load(open(os.path.join(tmp, "out0", "plan.json")))
        pair = {a, acopy}
        check(pair <= grouped(plan0), "baseline (no list) must group the byte-copy pair")
        check(u not in {s["path"] for s in plan0["skipped"]},
              "baseline (no list) must not skip the unlisted unit")

        excl = os.path.join(tmp, "excl.txt")
        open(excl, "w").write("# repair-first files from media-repair\n\n" + u + "\n")
        r = scan(os.path.join(tmp, "out1"), "--exclude-list", excl)
        check(r.returncode == 0,
              "scan with --exclude-list failed: " + (r.stdout[-300:] + r.stderr[-600:]))
        if r.returncode != 0:
            return
        plan1 = json.load(open(os.path.join(tmp, "out1", "plan.json")))
        g1 = grouped(plan1)
        sk1 = {s["path"]: s["reason"] for s in plan1["skipped"]}
        check(pair <= g1, "listed unit held back but the unlisted pair must still group")
        check(not ({u, umov, uxmp} & g1),
              "listed still leaked into a group (unit not held back whole)")
        check("repair-first" in sk1.get(u, "") and "--exclude-list" in sk1.get(u, ""),
              f"listed still must be skipped with the reason ({sk1.get(u, '')!r})")
        check("excluded: 3 file(s) via --exclude-list" in
              open(os.path.join(tmp, "out1", "summary.txt")).read(),
              "summary must count every held-back unit file")
        check(plan1["scan_options"].get("exclude_list") == os.path.abspath(excl),
              "plan.json must record the exclude list")
        check(plan1["scan_options"].get("exclude_list_unmatched") == 0,
              "plan.json must report zero unmatched entries")

        open(excl, "a").write("/missing/ghost.jpg\n")
        r = scan(os.path.join(tmp, "out2"), "--exclude-list", excl)
        check(r.returncode == 0, "scan with an unmatched entry failed: " + r.stderr[-600:])
        if r.returncode == 0:
            plan2 = json.load(open(os.path.join(tmp, "out2", "plan.json")))
            check(plan2["scan_options"].get("exclude_list_unmatched") == 1,
                  "plan.json must report the unmatched entry count")
            check("matched nothing" in (r.stdout + open(os.path.join(tmp, "out2", "summary.txt")).read()),
                  "summary must warn about the unmatched entry")

        keep = os.path.join(tmp, "keep.csv")
        open(keep, "w").write("path,action,decision\n%s,quarantine,reject\n" % acopy)
        r = scan(os.path.join(tmp, "out3"), "--exclude-list", keep)
        check(r.returncode == 0, "keep.csv re-scan failed: " + r.stderr[-600:])
        if r.returncode == 0:
            plan3 = json.load(open(os.path.join(tmp, "out3", "plan.json")))
            check(plan3["groups"] == [],
                  "rejected keep.csv row must dissolve its group on re-scan (the #247 flow)")
            check(a not in {s["path"] for s in plan3["skipped"]},
                  "the kept file must stay plannable after the rejected copy is held back")

        excl_case = os.path.join(tmp, "excl_case.txt")
        open(excl_case, "w").write(os.path.join(lib, "U.JPG") + "\n")
        r = scan(os.path.join(tmp, "out4"), "--exclude-list", excl_case)
        check(r.returncode == 0, "case-variant list scan failed: " + r.stderr[-600:])
        if r.returncode == 0:
            plan4 = json.load(open(os.path.join(tmp, "out4", "plan.json")))
            check(not ({u, umov, uxmp} & grouped(plan4)),
                  "matching must be case-insensitive (P11)")
            check(pair <= grouped(plan4), "unlisted pair must still group (case-variant list)")

        # #331: the list names a NON-main member (sidecar, then Live video):
        # whole-unit holdback must still skip the still + Live + sidecar (3
        # files). A scan that only matches/skips the main path keeps u.jpg
        # plannable and reports 1 excluded file -> these checks fail.
        for tag, listed_member in (("sidecar", uxmp), ("live", umov)):
            excl_m = os.path.join(tmp, "excl_%s.txt" % tag)
            open(excl_m, "w").write(listed_member + "\n")
            out_m = os.path.join(tmp, "out6_" + tag)
            r = scan(out_m, "--exclude-list", excl_m)
            check(r.returncode == 0, "list of the unit %s failed: %s"
                  % (tag, r.stderr[-600:]))
            if r.returncode != 0:
                continue
            plan_m = json.load(open(os.path.join(out_m, "plan.json")))
            sk_m = {s["path"]: s["reason"] for s in plan_m["skipped"]}
            check(not ({u, umov, uxmp} & grouped(plan_m)),
                  "listing the %s must hold the whole unit back from the plan (%s)"
                  % (tag, sorted({u, umov, uxmp} & grouped(plan_m))))
            check(u not in plan_m.get("files", {}),
                  "listing the %s must drop the unit's still from plan files "
                  "(still planned: %r)" % (tag, u in plan_m.get("files", {})))
            check("repair-first" in sk_m.get(u, "")
                  and "--exclude-list" in sk_m.get(u, ""),
                  "listing the %s must skip the unit's still with the exclusion "
                  "reason too (%r)" % (tag, sk_m.get(u, "")))
            check("excluded: 3 file(s) via --exclude-list" in
                  open(os.path.join(out_m, "summary.txt")).read(),
                  "listing the %s must count all 3 unit files as excluded" % tag)
            check(plan_m["scan_options"].get("exclude_list_unmatched") == 0,
                  "list of the unit %s must match (unmatched=%r)"
                  % (tag, plan_m["scan_options"].get("exclude_list_unmatched")))

        r = scan(os.path.join(tmp, "out5"), "--exclude-list", os.path.join(tmp, "no-such-list.txt"))
        check(r.returncode != 0 and "--exclude-list not found" in (r.stdout + r.stderr),
              "a missing exclude list must be refused, not silently ignored")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def declutter_skip_tests():
    """#638: dedup scan and social_scan never list anything inside `_declutter/`."""
    tmp = os.path.realpath(tempfile.mkdtemp(prefix="dedup_declskip_"))
    try:
        lib = os.path.join(tmp, "lib")
        os.makedirs(lib, exist_ok=True)
        ok = os.path.join(lib, "ok.jpg")
        photo(ok, 3)
        os.makedirs(os.path.join(lib, "_declutter", "sub"), exist_ok=True)
        photo(os.path.join(lib, "_declutter", "junk.jpg"), 4)
        photo(os.path.join(lib, "_declutter", "sub", "junk2.jpg"), 5)
        shutil.copy2(ok, os.path.join(lib, "_declutter", "ok_copy.jpg"))
        for p in (ok, os.path.join(lib, "_declutter", "junk.jpg"),
                  os.path.join(lib, "_declutter", "sub", "junk2.jpg"),
                  os.path.join(lib, "_declutter", "ok_copy.jpg")):
            os.utime(p, (STAMP, STAMP))
        out = os.path.join(tmp, "out")
        r = run([sys.executable, "-I", os.path.join(SCRIPTS, "scan.py"), lib,
                 "--out", out, "--min-age", "0", "--no-thumbs", "--workers", "1",
                 "--cache", ""])
        check("dedup skip: scan exits 0" + (" (%s)" % r.stderr[-300:] if r.returncode else ""),
              r.returncode == 0)
        if r.returncode == 0:
            plan = json.load(open(os.path.join(out, "plan.json")))
            paths = []
            for g in plan.get("groups", []):
                for m in g.get("members", []):
                    paths.append(m.get("path", ""))
                    paths.extend(m.get("sidecars", []))
                    paths.extend(m.get("live", []))
            paths.extend(s.get("path", "") for s in plan.get("skipped", []))
            check("dedup skip: nothing under _declutter listed " + str(paths),
                  not any(os.sep + "_declutter" + os.sep in p.replace("/", os.sep)
                          for p in paths))
        # social_scan also skips _declutter/
        vlib = os.path.join(tmp, "vlib")
        os.makedirs(os.path.join(vlib, "_declutter"), exist_ok=True)
        video(os.path.join(vlib, "_declutter", "clip.mp4"), seconds=1,
              audio="anullsrc=r=44100:cl=mono")
        sout = os.path.join(tmp, "sout")
        r2 = run([sys.executable, "-I", os.path.join(SCRIPTS, "social_scan.py"),
                  vlib, "--out", sout, "--min-age", "0", "--no-pixel", "--cache", ""])
        check("social skip: scan exits 0" + (" (%s)" % r2.stderr[-300:] if r2.returncode else ""),
              r2.returncode == 0)
        if r2.returncode == 0:
            sp = json.load(open(os.path.join(sout, "social_plan.json")))
            files = [f.get("path", "") for f in sp.get("files", [])]
            check("social skip: nothing under _declutter listed " + str(files),
                  not any("_declutter" in p.replace("\\", "/") for p in files))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def main():
    for tool in ("ffmpeg", "ffprobe", "exiftool"):
        if not shutil.which(tool):
            print(f"FAIL: {tool} not found (run the doctor: scripts/check_prereqs.sh)")
            return 1
    # P7: the scan's default cache lives under the user cache dir - point it at a
    # temp dir for the whole suite (inherited by every scan/test subprocess), so
    # no test ever writes to the real user cache. NOTE: HOME is left alone - the
    # exiftool wrapper on this machine resolves its perl script via $HOME.
    tmp = os.path.realpath(tempfile.mkdtemp(prefix="dedup_suite_xdg_"))
    os.environ["XDG_CACHE_HOME"] = os.path.join(tmp, "xdg")
    try:
        t0 = time.time()
        abbrev_287_tests()
        part1()
        part2_and_3()
        takeout_cross_part_tests()
        takeout_round2_tests()
        part4_unit_skip()
        part5_cache_edges()
        part5b_windows_placeholder_e2e()
        part6_exclude_list()
        declutter_skip_tests()
        print(f"\n{CHECKS} checks, {len(FAILS)} failure(s), {len(SKIPS)} skipped fixture(s), {time.time() - t0:.0f}s")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    for what, why in SKIPS:
        print(f"  skipped: {what}: {why}")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
