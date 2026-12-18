#!/usr/bin/env python3
"""Calibrate the "same content" thresholds (images, video frames, audio).

Usage:
  python3 -I tests/calibrate.py [MEDIA ...] [--work DIR] [--no-video]
  python3 -I tests/calibrate.py --sample-from LIBRARY [--images 30] [--videos 10]
                                [--seed 1] [--min-age 10] [--max-video-s 20] --work DIR

Without MEDIA/--sample-from it uses synthetic ffmpeg sources plus synthetic text documents
(receipts from one template with changed digits, card D13; rendered by tests/textimg.py). With --sample-from it
picks a random sample of photos/videos from LIBRARY (read-only: files are copied with
the stdlib into --work, which must be outside LIBRARY; files modified in the last
--min-age minutes are skipped because a sync may still be writing them). Output never
shows file names or paths of the sample ("image #k", "video #k").

For each source it builds variants that MUST count as the same content (re-encodes,
resizes, 4:2:0 JPEG, HEIC, EXIF rotation; video re-encodes, VP9/Opus incl. a second
VP9 generation, scaling, a shift
of a few frames, audio re-encode and gain) and variants that must NOT (crop, B&W,
brightness, contrast, local edits, burst neighbour, real rotation; edited middle,
replaced/muted/overlaid/stripped audio) and prints every measurement, the verdict and,
per DIFF variant, which criterion rejects it and by what margin.
Variants are written only to the work directory.
"""
import math
import os
import random
import shutil
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "skills", "media-dedup", "scripts"))
import simlib as sl  # noqa: E402
import medialib as ml  # noqa: E402

FF = ["ffmpeg", "-nostdin", "-v", "error", "-y"]
IMG_EXT = {".jpg", ".jpeg", ".heic", ".heif", ".png", ".tif", ".tiff", ".dng", ".webp"}
VID_EXT = {".mov", ".mp4", ".m4v", ".3gp", ".avi", ".mkv", ".mts"}

IMG_SAME = ["original", "recompress_q12", "half_size", "small_480", "png_copy", "jpeg_420", "heic", "exif_rotated"]
IMG_DIFF = ["crop_5pct", "black_white", "brightness_6pct", "local_edit", "burst_next", "rotated_pixels"]
# LIMIT: edits at or below the noise floor of legitimate conversions (HEIC/JPEG, resize).
# Measured and printed with margins, but not counted as WRONG: rejecting them reliably
# would also reject true duplicates. Documented in references/thresholds.md.
IMG_LIMIT = ["crop_2pct", "brightness_3pct", "contrast_8pct", "small_local_edit",
             # D13 review: very low-quality re-encodes of a high-detail picture can exceed the
             # local-detail veto (safe miss -> related); measured, not counted
             "heavy_q16", "heavy_q15_pad1", "heavy_q20_plus1px", "heavy_q31"]


def expect_img(name):
    return "same" if name in IMG_SAME else "limit" if name in IMG_LIMIT else "diff"
VID_SAME = ["h264_crf28", "vp9_opus", "vp9_gen2", "vp9_xcode", "half_scale", "shift_2_frames", "audio_mp3", "audio_gain_4db"]
VID_DIFF = ["middle_edit_1s", "edit_at_40pct", "brightness_6pct", "black_white", "audio_replaced", "audio_muted_1s", "audio_overlay_6db",
            "audio_stripped"]
# a second soundtrack mixed 12 dB under the original: envelope-based audio comparison
# cannot always separate it from a low-bitrate re-encode (measured, not counted as WRONG)
VID_LIMIT = ["audio_overlay_12db"]


def expect_vid(name):
    return "same" if name in VID_SAME else "limit" if name in VID_LIMIT else "diff"


def run(args):
    subprocess.run(FF + args, check=True)


# ------------------------------------------------------------------ images
def make_images(src, w):
    """Variants are built from a lossless master PNG of the displayed picture: ffmpeg
    cannot add -vf to the filtergraph it builds for tiled (iPhone) HEIC. The untouched
    file is the "original" variant, so the camera decode path stays under test."""
    v = {"original": src}
    master = os.path.join(w, "master.png")
    run(["-i", src, "-frames:v", "1", master])
    src = master

    def ff(name, args, ext="jpg"):
        out = os.path.join(w, f"{name}.{ext}")
        run(["-i", src] + args + [out])
        v[name] = out
    ff("ref", ["-q:v", "2"])
    ff("recompress_q12", ["-q:v", "12"])
    ff("half_size", ["-vf", "scale=iw/2:-2", "-q:v", "3"])
    ff("small_480", ["-vf", "scale=480:-2", "-q:v", "4"])
    ff("png_copy", [], "png")
    ff("jpeg_420", ["-pix_fmt", "yuvj420p", "-q:v", "3"])
    if shutil.which("sips"):
        out = os.path.join(w, "heic.heic")
        subprocess.run(["sips", "-s", "format", "heic", v["png_copy"], "--out", out], capture_output=True)
        if os.path.exists(out):
            v["heic"] = out
    ff("crop_5pct", ["-vf", "crop=iw*0.95:ih*0.95", "-q:v", "2"])
    ff("crop_2pct", ["-vf", "crop=iw*0.98:ih*0.98", "-q:v", "2"])
    ff("black_white", ["-vf", "hue=s=0", "-q:v", "2"])
    ff("brightness_6pct", ["-vf", "eq=brightness=0.06", "-q:v", "2"])
    ff("brightness_3pct", ["-vf", "eq=brightness=0.03", "-q:v", "2"])
    ff("contrast_8pct", ["-vf", "eq=contrast=1.08", "-q:v", "2"])
    ff("local_edit", ["-vf", "drawbox=x=iw*0.4:y=ih*0.4:w=iw*0.12:h=ih*0.12:color=red:t=fill", "-q:v", "2"])
    # ~0.25 % of the picture painted in a neutral grey (a removed blemish / small object)
    ff("small_local_edit", ["-vf", "drawbox=x=iw*0.3:y=ih*0.6:w=iw*0.05:h=ih*0.05:color=gray:t=fill",
                            "-q:v", "2"])
    # burst neighbour: camera moved ~1.5 % between shots (shifted framing, same size)
    ff("burst_next", ["-vf", "crop=iw*0.985:ih*0.985:iw*0.015:ih*0.0,scale=iw/0.985:ih/0.985", "-q:v", "2"])
    ff("rotated_pixels", ["-vf", "transpose=1", "-q:v", "2"])
    ff("heavy_q16", ["-q:v", "16"])
    ff("heavy_q15_pad1", ["-vf", "pad=iw+1:ih+1:0:0:white", "-q:v", "15"])
    ff("heavy_q20_plus1px", ["-vf", "scale=iw+1:ih+1", "-q:v", "20"])
    ff("heavy_q31", ["-q:v", "31"])
    pre = os.path.join(w, "prerot.jpg")
    run(["-i", src, "-vf", "transpose=2", "-q:v", "2", pre])
    if shutil.which("exiftool"):
        subprocess.run(["exiftool", "-q", "-overwrite_original", "-n", "-Orientation=6", pre], check=True)
        v["exif_rotated"] = pre
    return v


def dims(path):
    """Displayed (oriented) size: decode one frame at native size, read the header."""
    p = subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-i", path, "-frames:v", "1", "-c:v", "rawvideo",
                        "-pix_fmt", "gray", "-f", "nut", "-"], capture_output=True)
    q = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=width,height", "-of", "csv=p=0",
                        "-i", "-"], input=p.stdout, capture_output=True)
    w, h = q.stdout.decode().strip().split(",")[:2]
    return int(w), int(h)


def chroma(path, d):
    """Mean colourfulness (max - min of R, G, B per pixel, 0..255) at a small size."""
    w = 64
    h = max(2, int(round(w * d[1] / d[0])))
    px = sl.decode(path, w, h, "rgb24")
    if not px:
        return None
    return sum(max(px[i:i + 3]) - min(px[i:i + 3]) for i in range(0, len(px), 3)) / (w * h)


MONO_CHROMA = 4.0   # below this the source is (nearly) black and white: a B&W copy is the same


def criteria_img(ph, c, local):
    """value / threshold per criterion (> 1 rejects)."""
    return {"phash": ph / sl.SAME_PHASH if sl.SAME_PHASH else 0.0,
            "max_tile": c["max_tile"] / sl.SAME_MAX_TILE, "mean": c["mean"] / sl.SAME_MEAN,
            "bias": c["bias"] / sl.SAME_BIAS, "local": local / sl.LOCAL_MAX}


def measure_img(ref, rd, rh, name, path, exp, stats, kind="img"):
    """One variant: every criterion measured (the local-detail value too, even when the tiles
    already reject), printed, and added to stats."""
    h = sl.image_hashes(path)
    pd = dims(path)
    c = sl.compare_frames(ref, path, rd, pd)
    loc = sl.local_detail(ref, path, rd, pd)
    if not c or not h or loc is None:
        print(f"{name:18s} decode failed")
        return
    ph = sl.ham(rh[0], h[0])
    same = c["same"] and ph <= sl.SAME_PHASH
    ok = same == (exp == "same")
    tag = ("OK" if ok else "WRONG") if exp != "limit" else ("rejected" if not same else "passes")
    print(f"{name:18s} {exp:6s} {ph:5d} {c['max_tile']:8.2f} {c['mean']:6.2f} {c['bias']:6.2f} "
          f"{loc[0]:7.2f} {c['size']:>9s} {loc[1]:>9s} {tag}")
    stats.setdefault((kind, exp, name), []).append((criteria_img(ph, c, loc[0]), ok,
                                                    {"phash": ph, "max_tile": c["max_tile"],
                                                     "mean": c["mean"], "bias": c["bias"],
                                                     "local": round(loc[0], 2)}))


def calibrate_images(sources, work, label, stats):
    for k, src in enumerate(sources, 1):
        w = os.path.join(work, f"img{k:03d}")
        os.makedirs(w, exist_ok=True)
        try:
            v = make_images(src, w)
        except subprocess.CalledProcessError:
            print(f"\n== {label} #{k}: could not build variants, skipped")
            continue
        ref = v["ref"]
        rh = sl.image_hashes(ref)
        rd = dims(ref)
        chr_ = chroma(ref, rd)
        print(f"\n== {label} #{k} ({rd[0]}x{rd[1]}, chroma {chr_:.1f})")
        print(f"{'variant':18s} {'expect':6s} {'phash':>5s} {'maxTile':>8s} {'mean':>6s} {'bias':>6s} "
              f"{'local':>7s} {'size':>9s} {'native':>9s} verdict")
        for name, path in v.items():
            if name == "ref":
                continue
            exp = expect_img(name)
            if name == "black_white" and chr_ is not None and chr_ < MONO_CHROMA:
                print(f"{name:18s} n/a    (source already nearly monochrome, chroma {chr_:.1f})")
                continue
            measure_img(ref, rd, rh, name, path, exp, stats)


# ------------------------------------------------------------------ text documents (card D13)
# Same-template documents (receipts) whose digits differ must NOT be same; the identical
# document re-saved (re-encoded, resized, +-1 px, 1-px crop/pad) must stay same. Sources are
# rendered by textimg.py (5x7 bitmap font drawn at `scale` px per font pixel: 3 -> 21-px glyphs
# with 3-px strokes, like phone-screenshot body text; 2 -> 14-px small print; 1 -> 7-px glyphs).
TXT_SAME = ["q12", "jpeg_420", "half", "whatsapp_066", "plus1px", "minus1px", "plus1w_q4",
            "plus1_lanczos", "pad1", "sips_plus1"]
# Re-saves the 512-px TILE/BIAS check (unchanged by D13) already rejects on some of these
# sources: a top-left 1-px crop shifts the 8x8 tiles (max tile 15-25), q20 / HEIC of 7-px text
# shift a tile's tone (bias 3.06 / 3.31), bilinear +1 px + q5 of small print (max tile 11.3).
# Safe misses, measured and printed (their local detail is printed too), not counted.
TXT_TILE_LIMIT = ["crop1_topleft", "q20", "heic", "plus1_bilinear_q5"]
TXT_FIELDS = {"amount": dict(amount="$ 1,284.60", total="$ 1,297.50"), "date": dict(date="04/02/2001 14:05"),
              "id": dict(id="TX 4417 2093 8811"), "fee": dict(fee="$ 12.80"), "fee_6": dict(fee="$ 12.60"),
              "card": dict(card="**** 5528")}
TXT_SCALES = (3, 2, 1)


def expect_txt(name, scale):
    """SAME variants must pass. Changed digits at full size / +1 px must fail for scale >= 2;
    compared at half size (the smaller copy is half) and at scale 1 they are LIMIT (strokes of
    <= 1.5 px: below what a 1-px alignment tolerance can separate) - measured, not counted."""
    if name in TXT_TILE_LIMIT:
        return "limit"
    if name in TXT_SAME:
        return "same"
    if scale == 1 or name.endswith("_half"):
        return "limit"
    return "diff"


def calibrate_text(work, stats):
    sys.path.insert(0, HERE)
    import textimg as ti
    for scale in TXT_SCALES:
        w = os.path.join(work, f"txt{scale}")
        os.makedirs(w, exist_ok=True)
        W, H = 600, 900
        src = ti.receipt(os.path.join(w, "src.png"), W, H, scale)
        ref = ti.derive(src, os.path.join(w, "ref.jpg"), ffargs=("-q:v", "2"))
        v = {}
        faint_pairs = {}

        def dv(name, ext, *vf, ffargs=()):
            v[name] = ti.derive(src, os.path.join(w, f"{name}.{ext}"), *vf, ffargs=ffargs)
        dv("q12", "jpg", ffargs=("-q:v", "12"))
        dv("q20", "jpg", ffargs=("-q:v", "20"))
        dv("jpeg_420", "jpg", ffargs=("-pix_fmt", "yuvj420p", "-q:v", "3"))
        if shutil.which("sips"):
            out = os.path.join(w, "heic.heic")
            subprocess.run(["sips", "-s", "format", "heic", src, "--out", out], capture_output=True)
            if os.path.exists(out):
                v["heic"] = out
            out = os.path.join(w, "sips_plus1.png")
            subprocess.run(["sips", "-Z", str(max(W, H) + 1), src, "--out", out], capture_output=True)
            if os.path.exists(out):
                v["sips_plus1"] = out
        dv("half", "jpg", "scale=iw/2:-2", ffargs=("-q:v", "3"))
        dv("whatsapp_066", "jpg", "scale=iw*0.66:-2", ffargs=("-q:v", "6"))
        dv("plus1px", "png", f"scale={W + 1}:{H + 1}")
        dv("minus1px", "png", f"scale={W - 1}:{H - 1}")
        dv("plus1w_q4", "jpg", f"scale={W + 1}:{H}", ffargs=("-q:v", "4"))
        dv("plus1_lanczos", "png", f"scale={W + 1}:{H + 1}:flags=lanczos")
        dv("plus1_bilinear_q5", "jpg", f"scale={W + 1}:{H + 1}:flags=bilinear", ffargs=("-q:v", "5"))
        dv("crop1_topleft", "png", "crop=iw-1:ih-1:1:1")
        dv("pad1", "png", "pad=iw+1:ih+1:0:0:white")
        if scale == 3:   # KNOWN_RISK: faint ink (contrast below ~40 luma levels) - LIMIT
            for k in (50, 40, 35, 25):
                fa = ti.receipt_faint(os.path.join(w, f"faint{k}.png"), k, W, H, scale)
                fb = ti.receipt_faint(os.path.join(w, f"faint{k}_amount.png"), k, W, H, scale,
                                      amount="$ 1,284.60", total="$ 1,297.50")
                faint_pairs[f"faint_ink_{k}"] = (fa, fb)
        for field, ch in TXT_FIELDS.items():
            p = ti.receipt(os.path.join(w, f"src_{field}.png"), W, H, scale, **ch)
            v[f"{field}_q5"] = ti.derive(p, os.path.join(w, f"{field}_q5.jpg"), ffargs=("-q:v", "5"))
            v[f"{field}_plus1"] = ti.derive(p, os.path.join(w, f"{field}_plus1.jpg"), f"scale={W + 1}:{H + 1}",
                                            ffargs=("-q:v", "4"))
            v[f"{field}_half"] = ti.derive(p, os.path.join(w, f"{field}_half.jpg"), "scale=iw/2:-2",
                                           ffargs=("-q:v", "3"))
        rh, rd = sl.image_hashes(ref), dims(ref)
        print(f"\n== text document, font scale {scale} ({W}x{H})")
        print(f"{'variant':18s} {'expect':6s} {'phash':>5s} {'maxTile':>8s} {'mean':>6s} {'bias':>6s} "
              f"{'local':>7s} {'size':>9s} {'native':>9s} verdict")
        for name, path in v.items():
            measure_img(ref, rd, rh, name, path, expect_txt(name, scale), stats, kind=f"txt{scale}")
        for name, (fa, fb) in faint_pairs.items():
            measure_img(fa, dims(fa), sl.image_hashes(fa), name, fb, "limit", stats, kind=f"txt{scale}")


# ------------------------------------------------------------------ videos
def has_encoder(name):
    p = subprocess.run(["ffmpeg", "-hide_banner", "-encoders"], capture_output=True, text=True)
    return f" {name} " in p.stdout


def probe_duration(path):
    p = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", path],
                       capture_output=True, text=True)
    try:
        return float(p.stdout.strip())
    except ValueError:
        return 0.0


def make_videos(src, w, max_s, other_audio):
    """Reference = high-quality H.264/AAC of the first max_s seconds; variants from it."""
    v = {}
    ref = os.path.join(w, "ref.mp4")
    has_a = sl.has_audio_stream(src)
    if has_a:   # a silent track counts as no sound: audio variants would be meaningless
        sa = sl.decode_audio(src)
        has_a = bool(sa) and sl.audible(sl.audio_features(sa[:int(max_s * sl.AUDIO_RATE)]))
    run(["-i", src, "-t", f"{max_s:.3f}", "-map", "0:v:0"] + (["-map", "0:a:0"] if has_a else [])
        + ["-c:v", "libx264", "-crf", "12", "-preset", "medium", "-pix_fmt", "yuv420p"]
        + (["-c:a", "aac", "-b:a", "256k"] if has_a else []) + [ref])
    v["ref"] = ref
    d = probe_duration(ref)

    def ff(name, args, inputs=()):
        out = os.path.join(w, f"{name}.{'webm' if name == 'vp9_opus' else 'mp4'}")
        extra = []
        for i in inputs:
            extra += ["-i", i]
        run(["-i", ref] + extra + args + [out])
        v[name] = out
    acopy = ["-c:a", "copy"] if has_a else []
    ff("h264_crf28", ["-c:v", "libx264", "-crf", "28", "-pix_fmt", "yuv420p"]
       + (["-c:a", "aac", "-b:a", "96k"] if has_a else []))
    if has_encoder("libvpx-vp9"):
        ff("vp9_opus", ["-c:v", "libvpx-vp9", "-crf", "40", "-b:v", "0", "-row-mt", "1"]
           + (["-c:a", "libopus", "-b:a", "64k"] if has_a else []))
        # D17: second VP9 generation (re-encode of the VP9 copy, Takeout-of-Takeout
        # shape). Two same-master VP9 encodes are pixel-identical (mean 0.0 on all
        # 3 clips) but NOT byte-identical: the Matroska muxer writes a fresh UID /
        # encoder string per file, so only the chained generation is informative.
        # Audio is re-encoded to Opus like the real shape (measured: Opus-of-Opus
        # still compares same, ncc 0.99 / level dev 1.6 dB - copying would hide it).
        gen2 = os.path.join(w, "vp9_gen2.webm")
        run(["-i", v["vp9_opus"], "-c:v", "libvpx-vp9", "-crf", "40", "-b:v", "0", "-row-mt", "1"]
            + (["-c:a", "libopus", "-b:a", "64k"] if has_a else []) + [gen2])
        v["vp9_gen2"] = gen2
        # D17: cross-encoder SAME (the Apple-vs-Takeout shape: H.264 CRF 28 copy
        # re-encoded to VP9). Tracks the A01 near-miss gap: real cross-master pairs
        # reach mean 4.1-5.8, synthetic chains stay well under 4 (measured ~0.9).
        xcode = os.path.join(w, "vp9_xcode.webm")
        run(["-i", v["h264_crf28"], "-c:v", "libvpx-vp9", "-crf", "40", "-b:v", "0", "-row-mt", "1"]
            + (["-c:a", "libopus", "-b:a", "64k"] if has_a else []) + [xcode])
        v["vp9_xcode"] = xcode
    ff("half_scale", ["-vf", "scale=trunc(iw/4)*2:trunc(ih/4)*2", "-c:v", "libx264", "-crf", "20",
                      "-pix_fmt", "yuv420p"] + acopy)
    # starts 2 frames later (re-upload cut): content shifted, duration 0.07 s shorter
    shift = 2 / 30.0
    run(["-ss", f"{shift:.4f}", "-i", ref, "-c:v", "libx264", "-crf", "18", "-pix_fmt", "yuv420p"]
        + (["-c:a", "aac", "-b:a", "192k"] if has_a else []) + [os.path.join(w, "shift_2_frames.mp4")])
    v["shift_2_frames"] = os.path.join(w, "shift_2_frames.mp4")
    edit = "drawbox=x=iw*0.2:y=ih*0.2:w=iw*0.6:h=ih*0.6:color=black:t=fill"
    m0, m1 = d * 0.5 - 0.5, d * 0.5 + 0.5
    ff("middle_edit_1s", ["-vf", f"{edit}:enable='between(t,{m0:.3f},{m1:.3f})'", "-c:v", "libx264",
                          "-crf", "14", "-pix_fmt", "yuv420p"] + acopy)
    ff("brightness_6pct", ["-vf", "eq=brightness=0.06", "-c:v", "libx264", "-crf", "14", "-pix_fmt", "yuv420p"]
       + acopy)
    ff("black_white", ["-vf", "hue=s=0", "-c:v", "libx264", "-crf", "14", "-pix_fmt", "yuv420p"] + acopy)
    e0 = d * 0.4 - 0.3
    ff("edit_at_40pct", ["-vf", f"{edit}:enable='between(t,{e0:.3f},{e0 + 0.6:.3f})'", "-c:v", "libx264",
                         "-crf", "14", "-pix_fmt", "yuv420p"] + acopy)
    if has_a:
        ff("audio_mp3", ["-c:v", "copy", "-c:a", "libmp3lame", "-b:a", "128k", "-ar", "44100"])
        ff("audio_gain_4db", ["-c:v", "copy", "-af", "volume=4dB", "-c:a", "aac", "-b:a", "192k"])
        ff("audio_replaced", ["-map", "0:v:0", "-map", "1:a:0", "-c:v", "copy", "-c:a", "aac", "-shortest"],
           [other_audio])
        ff("audio_muted_1s", ["-c:v", "copy", "-af", f"volume=0:enable='between(t,{m0:.3f},{m1:.3f})'",
                              "-c:a", "aac", "-b:a", "192k"])
        for db in (6, 12):
            ff(f"audio_overlay_{db}db", ["-filter_complex", f"[1:a]volume=-{db}dB[o];[0:a][o]amix=inputs=2:"
                                         "duration=first:normalize=0[a]", "-map", "0:v:0", "-map", "[a]",
                                         "-c:v", "copy", "-c:a", "aac", "-b:a", "192k"], [other_audio])
        ff("audio_stripped", ["-c:v", "copy", "-an"])
    return v, d


def synthetic_other_audio(work, seconds):
    """Speech-like modulated noise with its own rhythm - 'another soundtrack'."""
    out = os.path.join(work, "other_audio.wav")
    if not os.path.exists(out):
        run(["-f", "lavfi", "-i", f"anoisesrc=d={seconds}:c=pink:a=0.4:seed=7", "-af",
             "volume='0.15+0.85*abs(sin(2*PI*0.83*t))*abs(sin(2*PI*2.9*t))':eval=frame,lowpass=f=3000",
             "-ar", "48000", "-ac", "2", out])
    return out


def frame_points(ref, var, dr, dv):
    """The scanner's own verification (simlib.verify_video_frames), every point measured
    without early exit. Returns (ok, why, [(fraction, verdict)]) or None."""
    ok, why, det = sl.verify_video_frames(ref, var, dims(ref), dims(var), dr, dv, all_points=True)
    return (ok, why, det) if det else None


def calibrate_videos(sources, work, label, stats, max_s):
    other = synthetic_other_audio(work, int(max_s) + 5)
    for k, src in enumerate(sources, 1):
        w = os.path.join(work, f"vid{k:03d}")
        os.makedirs(w, exist_ok=True)
        try:
            v, d = make_videos(src, w, max_s, other)
        except subprocess.CalledProcessError:
            print(f"\n== {label} #{k}: could not build variants, skipped")
            continue
        ref = v["ref"]
        ra = sl.decode_audio(ref) if sl.has_audio_stream(ref) else None
        fa = sl.audio_features(ra) if ra else None
        fa = fa if fa and sl.audible(fa) else None
        rd = dims(ref)
        chr_ = chroma(ref, rd)
        print(f"\n== {label} #{k} ({rd[0]}x{rd[1]}, {d:.1f}s, audio {'yes' if fa else 'no'}, "
              f"{len(sl.verify_points(d))} points, chroma {chr_:.1f})")
        print(f"{'variant':16s} {'expect':6s} {'worstTile':>9s} {'worstMean':>9s} {'wBias':>6s} {'failPts':>7s} "
              f"{'ncc':>6s} {'minWin':>6s} {'spec':>6s} {'lvlDb':>6s} {'silMis':>6s} verdict")
        for name, path in v.items():
            if name == "ref":
                continue
            if name == "black_white" and chr_ is not None and chr_ < MONO_CHROMA:
                print(f"{name:16s} n/a    (source already nearly monochrome, chroma {chr_:.1f})")
                continue
            dv = probe_duration(path)
            res = frame_points(ref, path, d, dv)
            if res is None:
                print(f"{name:16s} decode failed")
                continue
            frames_ok, _, pts = res
            big = 999.0   # no frame at the common offset
            worst_t = max(big if c["max_tile"] is None else c["max_tile"] for _, c in pts)
            worst_m = max(big if c["mean"] is None else c["mean"] for _, c in pts)
            worst_b = max(big if c["bias"] is None else c["bias"] for _, c in pts)
            fails = sum(not c["same"] for _, c in pts)
            vb = sl.decode_audio(path) if sl.has_audio_stream(path) else None
            fb = sl.audio_features(vb) if vb else None
            fb = fb if fb and sl.audible(fb) else None
            ac = None
            if fa is None and fb is None:
                audio_ok = True
            elif (fa is None) != (fb is None):
                audio_ok = False
            else:
                ac = sl.compare_audio(fa, fb)
                audio_ok = ac["same"]
            same = frames_ok and audio_ok
            exp = expect_vid(name)
            ok = same == (exp == "same")
            tag = ("OK" if ok else "WRONG") if exp != "limit" else ("rejected" if not same else "passes")

            def fmt(x):
                return f"{x:6.3f}" if isinstance(x, float) else f"{'-' if x is None else x:>6}"
            print(f"{name:16s} {exp:6s} {worst_t:9.2f} {worst_m:9.2f} {worst_b:6.2f} {fails:7d} "
                  f"{fmt(ac and ac['ncc'])} {fmt(ac and ac['min_window_ncc'])} {fmt(ac and ac['spectral'])} "
                  f"{fmt(ac and ac['level_dev_db'])} "
                  f"{fmt(ac and ac['silence_mismatch'])} {tag}"
                  + ("" if ac or fa is None and fb is None else "  (sound in one copy only)"))
            stats.setdefault(("vid", exp, name), []).append(
                ({"max_tile": worst_t / sl.VIDEO_MAX_TILE, "mean": worst_m / sl.VIDEO_MEAN,
                  "bias": worst_b / sl.VIDEO_BIAS}, ok,
                 {"max_tile": worst_t, "mean": worst_m, "bias": worst_b, "failing_points": fails, "audio": ac,
                  "one_silent": (fa is None) != (fb is None)}))


# ------------------------------------------------------------------ summary
def summary(stats):
    print("\n================ SUMMARY")
    print(f"thresholds: image/frame max_tile <= {sl.SAME_MAX_TILE}, mean <= {sl.SAME_MEAN}, "
          f"bias <= {sl.SAME_BIAS}, pHash <= {sl.SAME_PHASH} @ long side <= {sl.COMPARE_CAP} px; "
          f"still images: local detail <= {sl.LOCAL_MAX} @ native size (tol {sl.LOCAL_TOL} + "
          f"{sl.LOCAL_RANGE_K} x range, {sl.LOCAL_BLOCK}-px blocks) "
          f"(and <= half the smaller file); video frames max_tile <= {sl.VIDEO_MAX_TILE}, mean <= "
          f"{sl.VIDEO_MEAN}, bias <= {sl.VIDEO_BIAS} at one common offset +-{sl.ALIGN_TOL_FRAMES:g} frame; audio ncc >= {sl.AUDIO_SAME_NCC}, window ncc >= "
          f"{sl.AUDIO_SAME_WIN_NCC}, spectral <= {sl.AUDIO_SAME_SPEC}, level dev <= {sl.AUDIO_SAME_LEVEL_DB} dB, "
          f"silence mismatch <= {sl.AUDIO_SAME_SILENCE}")
    print("ratio = value / threshold of the decisive criterion: SAME needs every ratio <= 1 "
          "(worst shown), DIFF needs one ratio > 1 (weakest shown)")
    wrong = 0
    for (kind, exp, name), rows in sorted(stats.items()):
        if exp != "limit":
            wrong += sum(not ok for _, ok, _ in rows)
        vals = [r[2] for r in rows]
        keys = [k for k in ("phash", "max_tile", "mean", "bias", "local") if k in vals[0]]
        ratios = sorted(max(c.values()) for c, _, _ in rows)
        if exp == "same":
            line = ", ".join(f"worst {k} {max(v[k] for v in vals):.2f}" for k in keys)
            line += f"; worst ratio x{ratios[-1]:.2f}"
        else:
            line = ", ".join(f"closest {k} {min(v[k] for v in vals):.2f}" for k in keys)
            line += f"; weakest {'frame ' if kind == 'vid' else ''}ratio x{ratios[0]:.2f}"
            if exp == "limit":
                line += f"; passes as same {sum(r <= 1 for r in ratios)}/{len(ratios)}"
        if kind == "vid":
            acs = [v["audio"] for v in vals if v.get("audio")]
            if acs:
                lo = exp == "same"   # SAME: report the lowest correlation / highest deviation
                nccs = [x["ncc"] for x in acs if x["ncc"] is not None]
                wins = [x["min_window_ncc"] for x in acs if x["min_window_ncc"] is not None]
                pick = min if lo else max
                rev = max if lo else min
                line += (f"; audio ncc {pick(nccs) if nccs else '-'}, min-window {pick(wins) if wins else '-'}, "
                         f"spectral {rev(x['spectral'] for x in acs)}, level-dev {rev(x['level_dev_db'] for x in acs)} dB, "
                         f"silence-mismatch {rev(x['silence_mismatch'] for x in acs)}")
            if any(v.get("one_silent") for v in vals):
                line += "; sound in one copy only"
            fails = [v["failing_points"] for v in vals]
            line += f"; failing points {min(fails)}..{max(fails)}"
        bad = sum(not ok for _, ok, _ in rows) if exp != "limit" else 0
        print(f"{kind} {exp:5s} {name:18s} n={len(rows):3d} wrong={bad} | {line}")
    print(f"\nWRONG verdicts (SAME/DIFF, LIMIT excluded): {wrong}")
    return wrong


# ------------------------------------------------------------------ sampling
def sample_library(lib, work, n_img, n_vid, seed, min_age):
    """Random read-only sample: list files, skip recently modified ones, copy into work."""
    now = time.time()
    imgs, vids = [], []
    for d, dirs, fs in os.walk(lib):
        dirs[:] = sorted(x for x in dirs if not x.startswith(".") and not x.endswith(".photoslibrary"))
        for f in sorted(fs):
            if f.startswith("."):
                continue
            p = os.path.join(d, f)
            e = os.path.splitext(f)[1].lower()
            try:
                st = os.stat(p)
            except OSError:
                continue
            if now - st.st_mtime < min_age * 60 or st.st_size == 0 or ml.is_placeholder(p, st):
                # shared gate (#227): sparseness, macOS dataless flag and Windows
                # Cloud Files attributes alike - never sample a placeholder
                continue
            (imgs if e in IMG_EXT else vids if e in VID_EXT else []).append(p)
    rnd = random.Random(seed)
    rnd.shuffle(imgs)
    rnd.shuffle(vids)
    dst = os.path.join(work, "sample")
    os.makedirs(dst, exist_ok=True)
    out_i, out_v = [], []
    for lst, n, out, tag in ((imgs, n_img, out_i, "i"), (vids, n_vid, out_v, "v")):
        for p in lst:
            if len(out) >= n:
                break
            q = os.path.join(dst, f"{tag}{len(out):03d}{os.path.splitext(p)[1].lower()}")
            try:
                shutil.copyfile(p, q)
            except OSError:
                try:
                    os.remove(q)
                except OSError:
                    pass
                continue
            if tag == "v" and probe_duration(q) < 4.0:   # too short to test a middle edit
                os.remove(q)
                continue
            out.append(q)
    print(f"sample: {len(out_i)} images, {len(out_v)} videos (seed {seed}, skipped files modified "
          f"< {min_age:g} min ago)")
    return out_i, out_v


def main():
    args = sys.argv[1:]
    opt = {"--work": None, "--sample-from": None, "--images": "30", "--videos": "10", "--seed": "1",
           "--min-age": "10", "--max-video-s": "20"}
    flags = {"--no-video": False}
    rest = []
    i = 0
    while i < len(args):
        if args[i] in opt:
            opt[args[i]] = args[i + 1]
            i += 2
        elif args[i] in flags:
            flags[args[i]] = True
            i += 1
        else:
            rest.append(args[i])
            i += 1
    work = opt["--work"] or tempfile.mkdtemp(prefix="dedup-cal-")
    os.makedirs(work, exist_ok=True)
    max_s = float(opt["--max-video-s"])
    stats = {}
    if opt["--sample-from"]:
        lib = os.path.realpath(opt["--sample-from"])
        if os.path.realpath(work).startswith(lib + os.sep):
            sys.exit("--work must be outside the sampled library (the library is read-only)")
        imgs, vids = sample_library(lib, work, int(opt["--images"]), int(opt["--videos"]),
                                    int(opt["--seed"]), float(opt["--min-age"]))
        calibrate_images(imgs, work, "real image", stats)
        if not flags["--no-video"]:
            calibrate_videos(vids, work, "real video", stats, max_s)
    elif rest:
        calibrate_images([p for p in rest if os.path.splitext(p)[1].lower() not in VID_EXT], work, "image", stats)
        if not flags["--no-video"]:
            calibrate_videos([p for p in rest if os.path.splitext(p)[1].lower() in VID_EXT], work, "video",
                             stats, max_s)
    else:
        srcs = []
        for name, lav in (("mandel", "mandelbrot=size=1600x1200:start_scale=2.5"),
                          ("testsrc", "testsrc2=size=1600x1200"),
                          # explicit colours and end points: `seed` alone still gave a different
                          # picture per run (and a burst verdict that flipped between runs)
                          ("gradients", "gradients=size=1600x1200:c0=0x2050a0:c1=0xe0a060:c2=0x40c080:"
                                        "c3=0xf0f0e0:nb_colors=4:x0=100:y0=50:x1=1500:y1=1150:seed=1")):
            out = os.path.join(work, f"src_{name}.png")
            run(["-f", "lavfi", "-i", lav, "-frames:v", "1", out])
            srcs.append(out)
        calibrate_images(srcs, work, "synthetic image", stats)
        calibrate_text(work, stats)
        if not flags["--no-video"]:
            vsrc = []
            speech = ("anoisesrc=d=12:c=pink:a=0.5:seed=3,volume='0.1+0.9*abs(sin(2*PI*0.37*t))"
                      "*abs(sin(2*PI*3.3*t))':eval=frame,lowpass=f=3400")
            room = ("anoisesrc=d=12:c=pink:a=0.5:seed=3,volume='if(lt(mod(t,2.5),1.0),0.03,0.1+0.9*"
                    "abs(sin(2*PI*0.37*t))*abs(sin(2*PI*3.3*t)))':eval=frame,lowpass=f=3400")
            # near-static clip (still picture + sensor-like noise): a per-point free time search
            # found unedited frames next to a 1-s edit on such a real clip
            still = os.path.join(work, "still.png")
            run(["-f", "lavfi", "-i", "mandelbrot=size=960x540:start_scale=2.5", "-frames:v", "1", still])
            for name, vin in (("testsrc", ["-f", "lavfi", "-i", "testsrc2=size=1280x720:rate=30"]),
                              ("mandel", ["-f", "lavfi", "-i", "mandelbrot=size=960x540:rate=30"]),
                              ("static", ["-loop", "1", "-framerate", "30", "-i", still])):
                out = os.path.join(work, f"vsrc_{name}.mp4")
                vf = ["-vf", "noise=alls=4:allf=t"] if name == "static" else []
                # the static clip gets speech with pauses over a room-noise floor near -50 dBFS
                aud = speech if name != "static" else room
                run(vin + ["-f", "lavfi", "-i", aud, "-t", "12"] + vf + ["-c:v", "libx264",
                     "-crf", "10", "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "256k", "-shortest", out])
                vsrc.append(out)
            calibrate_videos(vsrc, work, "synthetic video", stats, max_s)
    wrong = summary(stats)
    sys.exit(1 if wrong else 0)


if __name__ == "__main__":
    main()
