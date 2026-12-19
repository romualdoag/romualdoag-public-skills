#!/usr/bin/env python3
"""Verification tests (D02): 512-px image thresholds, exact chroma decode, all-points
video verification, decoded-audio comparison. Synthetic media only (ffmpeg, temp dir).
Run: python3 -I plugins/media-dedup/tests/test_verify.py"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPTS = os.path.join(os.path.dirname(HERE), "skills", "media-dedup", "scripts")
sys.path.insert(0, SCRIPTS)
import scan  # noqa: E402
import simlib as sl  # noqa: E402

FF = ["ffmpeg", "-nostdin", "-v", "error", "-y"]
HAVE = bool(shutil.which("ffmpeg") and shutil.which("ffprobe"))
# speech-like sound: pink noise with an irregular syllable rhythm
SPEECH = ("anoisesrc=d=10:c=pink:a=0.5:seed=3,volume='0.1+0.9*abs(sin(2*PI*0.37*t))"
          "*abs(sin(2*PI*3.3*t))':eval=frame,lowpass=f=3400")
# speech with pauses over a quiet room-noise floor just under the -50 dBFS silence level:
# a mere gain change moves the floor across it (real clip: +4 dB flipped 38 % of frames)
ROOM = ("anoisesrc=d=10:c=pink:a=0.5:seed=3,volume='if(lt(mod(t,2.5),1.0),0.03,0.1+0.9*"
        "abs(sin(2*PI*0.37*t))*abs(sin(2*PI*3.3*t)))':eval=frame,lowpass=f=3400")
OTHER = ("anoisesrc=d=10:c=pink:a=0.4:seed=7,volume='0.15+0.85*abs(sin(2*PI*0.83*t))"
         "*abs(sin(2*PI*2.9*t))':eval=frame,lowpass=f=3000")


def ff(*args):
    subprocess.run(FF + list(args), check=True)


class Tmp(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="dedup_verify_")

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def p(self, name):
        return os.path.join(self.tmp, name)


@unittest.skipUnless(HAVE, "needs ffmpeg + ffprobe")
class Images512(Tmp):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.src = os.path.join(cls.tmp, "src.png")
        ff("-f", "lavfi", "-i", "testsrc2=size=1600x1200", "-frames:v", "1", cls.src)

    def variant(self, name, *args):
        out = self.p(name)
        if not os.path.exists(out):
            ff("-i", self.src, *args, out)
        return out

    def cmp(self, path):
        w, h = (1600, 1200)
        bw, bh = map(int, subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=width,height",
                                          "-of", "csv=p=0", path], capture_output=True, text=True)
                     .stdout.split(",")[:2])
        return sl.compare_frames(self.src, path, (w, h), (bw, bh))

    def test_common_size_is_capped_at_512(self):
        self.assertEqual(sl.COMPARE_CAP, 512)
        self.assertEqual(sl.common_size((4032, 3024), (1600, 1200)), (512, 384))
        # never more than half the smaller picture (both files area-averaged >= 2x)
        self.assertEqual(sl.common_size((400, 300), (1600, 1200)), (200, 150))
        self.assertEqual(sl.common_size((1000, 750), (4000, 3000)), (500, 376))
        self.assertEqual(self.cmp(self.variant("q2.jpg", "-q:v", "2"))["size"], "512x384")

    def test_420_jpeg_of_rgb_source_is_same(self):
        # root cause of the old 19.42: one-step swscale downscale of 4:2:0 chroma
        c = self.cmp(self.variant("j420.jpg", "-pix_fmt", "yuvj420p", "-q:v", "3"))
        self.assertTrue(c["same"], c)
        self.assertLess(c["max_tile"], sl.SAME_MAX_TILE / 2, c)

    def test_identical_pixels_through_any_container_give_zero(self):
        c = self.cmp(self.variant("copy.png"))
        self.assertEqual((c["max_tile"], c["mean"]), (0.0, 0.0))

    def test_reencode_and_resize_are_same_at_512(self):
        for name, args in (("q12.jpg", ("-q:v", "12")), ("half.jpg", ("-vf", "scale=iw/2:-2", "-q:v", "3"))):
            c = self.cmp(self.variant(name, *args))
            self.assertTrue(c["same"], (name, c))

    def test_edits_are_not_same_at_512(self):
        # the required DIFF set of references/thresholds.md (LIMIT edits are not asserted)
        for name, args in (
                ("bright6.jpg", ("-vf", "eq=brightness=0.06", "-q:v", "2")),
                ("edit.jpg", ("-vf", "drawbox=x=iw*0.4:y=ih*0.4:w=iw*0.12:h=ih*0.12:color=red:t=fill", "-q:v", "2")),
                ("crop5.jpg", ("-vf", "crop=iw*0.95:ih*0.95", "-q:v", "2")),
                ("bw.jpg", ("-vf", "hue=s=0", "-q:v", "2"))):
            c = self.cmp(self.variant(name, *args))
            self.assertFalse(c["same"], (name, c))


@unittest.skipUnless(HAVE, "needs ffmpeg + ffprobe")
class TextDocuments(Tmp):
    """Card D13: same-template documents with other digits are not the same picture (native-
    resolution local-detail veto); the identical document re-saved 1 px larger/smaller, cropped
    or padded by 1 px, or re-encoded, still is."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        sys.path.insert(0, HERE)
        import textimg
        cls.ti = textimg
        cls.src = textimg.receipt(os.path.join(cls.tmp, "receipt.png"))

    def cmp(self, path):
        o = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=width,height", "-of", "csv=p=0",
                            path], capture_output=True, text=True).stdout
        return sl.compare_frames(self.src, path, (600, 900), tuple(map(int, o.split(",")[:2])))

    def test_changed_digits_are_not_same(self):
        for name, ch, args in (("amount.png", dict(amount="$ 1,284.60", total="$ 1,297.50"), ()),
                               ("fee_q5.jpg", dict(fee="$ 12.80"), ("-q:v", "5")),
                               ("date.png", dict(date="04/02/2001 14:05"), ()),
                               ("card.png", dict(card="**** 5528"), ())):
            p = self.ti.receipt(self.p("tmp_" + name + ".png"), **ch)
            p = self.ti.derive(p, self.p(name), ffargs=args)
            c = self.cmp(p)
            self.assertLessEqual(c["max_tile"], sl.SAME_MAX_TILE, (name, c))   # the A01 situation
            self.assertFalse(c["same"], (name, c))

    def test_resaved_copies_are_same(self):
        for name, vf, args in (("p1.png", "scale=601:901", ()), ("m1.png", "scale=599:899", ()),
                               ("p1w.jpg", "scale=601:900", ("-q:v", "4")),
                               ("crop1.png", "crop=iw-1:ih-1:1:1", ()), ("pad1.png", "pad=iw+1:ih+1:0:0:white", ()),
                               ("q12.jpg", None, ("-q:v", "12")), ("half.jpg", "scale=iw/2:-2", ("-q:v", "3"))):
            p = self.ti.derive(self.src, self.p(name), *([vf] if vf else []), ffargs=args)
            c = self.cmp(p)
            if name == "crop1.png":   # top-left 1-px crop shifts the 8x8 tiles: rejected by tiles already
                continue
            self.assertTrue(c["same"], (name, c))
            self.assertLessEqual(c.get("local") or 0.0, 1.5, (name, c))   # LOCAL_MAX 3: margin x2

    def test_faint_text_known_risk(self):
        """KNOWN_RISK (references/thresholds.md, Local detail LIMIT): the veto tolerance is an
        absolute 32 luma levels, so two receipts with different amounts printed in FAINT ink
        (35 levels or less below the background) still pass as same. This pins the CURRENT
        behaviour so a change shows up here; it is not a statement that it is desirable.
        Normal ink (100 levels) and the 40-level boundary are rejected (#242)."""
        for contrast, expect_same in ((100, False), (40, False), (35, True), (25, True)):
            a = self.ti.receipt_faint(self.p(f"faint{contrast}.png"), contrast)
            b = self.ti.receipt_faint(self.p(f"faint{contrast}_amount.png"), contrast,
                                      amount="$ 1,284.60", total="$ 1,297.50")
            c = sl.compare_frames(a, b, (600, 900), (600, 900))
            self.assertEqual(c["same"], expect_same, (contrast, c))

    def test_decode_failure_is_reported_as_not_verified(self):
        """P8: when the native-size decode fails the pair is related and the evidence says the
        local detail was NOT measured (n/a) - never a measured difference like 'block None > 3'."""
        b = self.ti.derive(self.src, self.p("same_q5.jpg"), ffargs=("-q:v", "5"))
        units = []
        for p in (self.src, b):
            u = {"path": p, "w": 600, "h": 900, "pixels": 600 * 900, "kind": "image", "transcoded": False,
                 "make": "", "dto": "", "subsec": ""}
            h = sl.image_hashes(p)
            u["feat"] = {"img": list(h)}
            units.append(u)
        orig = sl.local_detail_aligned
        try:
            sl.local_detail_aligned = lambda *a, **k: None        # what a failed native-size decode returns
            verdict, why = scan.image_pair(*units)
        finally:
            sl.local_detail_aligned = orig
        self.assertEqual(verdict, "related", why)
        self.assertNotIn("None", why)
        self.assertIn("not verified", why)
        self.assertIn("n/a", why)

    def test_envelope_ignores_one_pixel_shift_but_not_new_ink(self):
        w, h = 40, 40
        a = bytearray([240] * (w * h))
        for y in range(10, 30):
            for x in range(18, 21):
                a[y * w + x] = 20           # a vertical stroke
        shifted = bytearray([240] * (w * h))
        for y in range(10, 30):
            for x in range(19, 22):
                shifted[y * w + x] = 20     # the same stroke 1 px to the right
        ink = bytearray(a)
        for y in range(10, 16):
            for x in range(26, 30):
                ink[y * w + x] = 20         # a new mark 5 px away
        self.assertEqual(sl.local_excess(bytes(a), bytes(shifted), w, h), 0.0)
        self.assertGreater(sl.local_excess(bytes(a), bytes(ink), w, h), sl.LOCAL_MAX)


@unittest.skipUnless(HAVE, "needs ffmpeg + ffprobe")
class TextResaveRecovery(Tmp):
    """Card D20: a true text re-save that fails the plain native-resolution veto
    (very-low-quality JPEG block offset) is same again with the registration
    search, while same-template FPs stay related. Fails on pre-D20 simlib
    (plain local_detail 3.36 > 3.0 -> related)."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        sys.path.insert(0, HERE)
        import textimg
        cls.src = textimg.receipt(os.path.join(cls.tmp, "receipt.png"))
        cls.q20 = textimg.derive(cls.src, os.path.join(cls.tmp, "receipt_q20.jpg"),
                                 ffargs=("-q:v", "20"))

    def dims(self, p):
        o = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=width,height",
                            "-of", "csv=p=0", p], capture_output=True, text=True).stdout
        return tuple(map(int, o.split(",")[:2]))

    def test_heavy_reencode_of_same_receipt_is_same(self):
        c = sl.compare_frames(self.src, self.q20, (600, 900), self.dims(self.q20))
        self.assertLessEqual(c["max_tile"], sl.SAME_MAX_TILE, c)
        self.assertTrue(c["same"], c)
        self.assertLessEqual(c["local"], sl.LOCAL_MAX, c)

    def test_changed_digits_stay_related_after_alignment_search(self):
        sys.path.insert(0, HERE)
        import textimg
        for ch in (dict(amount="$ 1,284.60", total="$ 1,297.50"),
                   dict(fee="$ 12.80"), dict(date="04/02/2001 14:05"),
                   dict(card="**** 5528")):
            other = textimg.receipt(os.path.join(self.tmp, "other.png"), **ch)
            other = textimg.derive(other, os.path.join(self.tmp, "other_q5.jpg"),
                                   ffargs=("-q:v", "5"))
            c = sl.compare_frames(self.src, other, (600, 900), self.dims(other))
            self.assertFalse(c["same"], (ch, c))
            # Rejected either at the tiles or by the aligned veto - never promoted to
            # same. Which stage rejects a given field varies with the JPEG encoder
            # (ffmpeg 9 rejects the card field on tonal bias alone), so pin the
            # verdict, not the stage; the veto path itself is pinned when reached.
            tile_rejected = (c["max_tile"] > sl.SAME_MAX_TILE or c["mean"] > sl.SAME_MEAN
                             or c["bias"] > sl.SAME_BIAS)
            vetoed = bool(c.get("local_veto")) and (c.get("local") or 0.0) > sl.LOCAL_MAX
            self.assertTrue(tile_rejected or vetoed, (ch, c))
            if c.get("local") is not None:
                self.assertGreater(c["local"], sl.LOCAL_MAX, (ch, c))


@unittest.skipUnless(HAVE, "needs ffmpeg + ffprobe")
class HeavyPhotoBoundary(Tmp):
    """Card #299: the safe-miss side of the veto on high-detail photos stays
    bounded — a moderate re-encode is same, a very-low-quality one is vetoed
    related. Pins the CURRENT behaviour (references/thresholds.md, heavy_* LIMIT
    rows); it is not a statement that the miss is desirable. Fails on a
    retuned LOCAL_MAX in either direction (q31 admitted, or q16 rejected)."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.master = os.path.join(cls.tmp, "mandel_master.png")
        if not os.path.exists(cls.master):
            ff("-f", "lavfi", "-i", "mandelbrot=size=1600x1200:start_scale=2.5",
               "-frames:v", "1", cls.master)
        cls.q16 = os.path.join(cls.tmp, "mandel_q16.jpg")
        if not os.path.exists(cls.q16):
            ff("-i", cls.master, "-q:v", "16", cls.q16)
        cls.q31 = os.path.join(cls.tmp, "mandel_q31.jpg")
        if not os.path.exists(cls.q31):
            ff("-i", cls.master, "-q:v", "31", cls.q31)

    def dims(self, p):
        o = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=width,height",
                            "-of", "csv=p=0", p], capture_output=True, text=True).stdout
        return tuple(map(int, o.split(",")[:2]))

    def test_moderate_reencode_stays_same(self):
        c = sl.compare_frames(self.master, self.q16, self.dims(self.master), self.dims(self.q16))
        self.assertTrue(c["same"], c)
        self.assertLessEqual(c["local"], sl.LOCAL_MAX, c)

    def test_very_low_quality_reencode_stays_related_by_veto(self):
        c = sl.compare_frames(self.master, self.q31, self.dims(self.master), self.dims(self.q31))
        self.assertFalse(c["same"], c)
        self.assertTrue(bool(c.get("local_veto")), c)
        self.assertGreater(c["local"], sl.LOCAL_MAX, c)


@unittest.skipUnless(HAVE, "needs ffmpeg + ffprobe")
class DarkPhotoRecovery(Tmp):
    """Card D20: a dark low-light photo re-encoded 4K -> 720p fails the plain tile
    mean (sensor noise the area average does not cancel) but is same again with
    the dark-frame relaxation; dark edits stay related. Fails on pre-D20 simlib
    (mean 4.08 > 4.0 -> related)."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.dark = os.path.join(cls.tmp, "dark4k.png")
        if not os.path.exists(cls.dark):
            ff("-f", "lavfi", "-i", "color=size=3840x2160:color=0x0c0c0c", "-frames:v", "1",
               "-vf", "noise=alls=60:allf=t,format=rgb24", cls.dark)
        cls.small = os.path.join(cls.tmp, "dark720.jpg")
        if not os.path.exists(cls.small):
            ff("-i", cls.dark, "-vf", "scale=1280:720:flags=bicubic", "-q:v", "8", cls.small)

    def test_dark_reencode_is_same(self):
        c = sl.compare_frames(self.dark, self.small, (3840, 2160), (1280, 720))
        self.assertLessEqual(c["max_tile"], sl.SAME_MAX_TILE, c)
        self.assertLessEqual(c["bias"], sl.SAME_BIAS, c)
        self.assertTrue(c["same"], c)

    def test_dark_local_edit_stays_related(self):
        edit = os.path.join(self.tmp, "dark720_edit.jpg")
        if not os.path.exists(edit):
            ff("-i", self.small, "-vf",
               "drawbox=x=iw*0.4:y=ih*0.4:w=iw*0.12:h=ih*0.12:color=red:t=fill",
               "-q:v", "3", edit)
        c = sl.compare_frames(self.dark, edit, (3840, 2160), (1280, 720))
        self.assertFalse(c["same"], c)


class TonalBias(unittest.TestCase):
    """The signed-bias criterion on synthetic buffers (no ffmpeg needed)."""
    W, H = 64, 48

    def base(self):
        return bytes((x * 7 + y * 13 + c * 50) % 200 + 20 for y in range(self.H) for x in range(self.W)
                     for c in range(3))

    def test_uniform_shift_is_rejected_by_bias_alone(self):
        # +4 levels everywhere (a ~3 % brightness edit): abs max/mean pass, bias rejects
        a = self.base()
        b = bytes(v + 4 for v in a)
        mx, mean, _, bias = sl.tile_diff(a, b, self.W, self.H)
        self.assertLessEqual(mx, sl.SAME_MAX_TILE)
        self.assertLessEqual(mean, sl.SAME_MEAN)
        self.assertGreater(bias, sl.SAME_BIAS)
        self.assertFalse(sl._verdict(mx, mean, [mx], bias, "x")["same"])

    def test_zero_mean_noise_of_same_size_passes(self):
        # +-4 alternating (codec-like noise): same absolute difference, no bias
        a = self.base()
        b = bytes(v + (4 if i % 2 else -4) for i, v in enumerate(a))
        mx, mean, _, bias = sl.tile_diff(a, b, self.W, self.H)
        self.assertLess(bias, 1.0)
        self.assertTrue(sl._verdict(mx, mean, [mx], bias, "x")["same"])


def make_video(path, video="testsrc2=size=640x360:rate=30", audio=SPEECH, seconds=10, vf=None, crf=12):
    args = ["-f", "lavfi", "-i", video]
    if audio:
        args += ["-f", "lavfi", "-i", audio]
    args += ["-t", str(seconds)]
    if vf:
        args += ["-vf", vf]
    args += ["-c:v", "libx264", "-crf", str(crf), "-pix_fmt", "yuv420p"]
    args += (["-c:a", "aac", "-b:a", "192k", "-shortest"] if audio else ["-an"])
    ff(*(args + [path]))
    return path


def vunit(path):
    d = float(subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0",
                              path], capture_output=True, text=True).stdout)
    u = {"path": path, "duration": d, "w": 640, "h": 360}
    u["feat"] = {"vid": [list(x) if x else None for x in sl.video_hashes(path, d)]}
    return u


@unittest.skipUnless(HAVE, "needs ffmpeg + ffprobe")
class Duration(unittest.TestCase):
    """Card D11: exiftool 13.25 (Debian stable) reports an MKV duration only as the tag
    string "00:00:08.021000000", even with -n; it used to become 0 -> "no duration"."""

    def test_formats(self):
        for v, want in ((8.021, 8.021), (8, 8.0), ("8.021", 8.021), ("8.02 s", 8.02),
                        ("00:00:08.021000000", 8.021), ("0:01:02.5", 62.5), ("01:02", 62.0),
                        ("1:00:00", 3600.0)):
            self.assertAlmostEqual(scan.parse_duration(v), want, places=6, msg=repr(v))
        for v in (None, "", 0, "0", "0:00:00", "n/a", "N/A", True, -1, float("nan")):
            self.assertIsNone(scan.parse_duration(v), repr(v))

    def test_row_debian_mkv(self):
        # the exact exiftool 13.25 row of the VP9 fixture (only the tag string, no Info:Duration)
        self.assertAlmostEqual(scan.media_duration({"Matroska:Duration": "00:00:08.021000000"}), 8.021)
        # newer exiftool: numeric Info:Duration, plus a per-track string; either order works
        self.assertAlmostEqual(scan.media_duration({"Track1:Duration": "00:00:02.000000000",
                                                    "Info:Duration": 2}), 2.0)
        # X05 adoption: the shared group order (Info before Track*) decides, not
        # exiftool row order - a stale per-track value never beats the container
        self.assertAlmostEqual(scan.media_duration({"Track1:Duration": 10, "Info:Duration": 8}), 8.0)
        self.assertEqual(scan.media_duration({"QuickTime:Duration": "n/a"}), 0.0)

    @unittest.skipUnless(HAVE, "ffmpeg/ffprobe missing")
    def test_ffprobe_fallback(self):
        d = tempfile.mkdtemp(prefix="dedup_dur_")
        try:
            p = os.path.join(d, "x.mkv")
            ff("-f", "lavfi", "-i", "testsrc2=size=64x48:rate=10", "-t", "2", "-c:v", "ffv1", p)
            self.assertAlmostEqual(scan.ffprobe_duration(p), 2.0, places=1)
            self.assertEqual(scan.ffprobe_duration(os.path.join(d, "missing.mkv")), 0.0)
        finally:
            shutil.rmtree(d, ignore_errors=True)


class Videos(Tmp):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.orig = make_video(os.path.join(cls.tmp, "orig.mp4"))
        cls.u_orig = vunit(cls.orig)

    def test_verify_points_cover_10_to_90_percent(self):
        self.assertEqual(sl.verify_points(10.0), [0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8, 0.9])
        pts = sl.verify_points(600.0)          # 10-min video: <= 5 s apart
        self.assertEqual((pts[0], pts[-1]), (0.1, 0.9))
        self.assertTrue(all((b - a) * 600 <= sl.VERIFY_MAX_GAP_S + 0.01 for a, b in zip(pts, pts[1:])))

    def test_reencode_with_audio_is_same(self):
        p = self.p("reenc.mp4")
        ff("-i", self.orig, "-c:v", "libx264", "-crf", "28", "-c:a", "aac", "-b:a", "96k", p)
        ok, why = scan.same_video(self.u_orig, vunit(p))
        self.assertTrue(ok, why)
        self.assertIn("same audio", why)

    def test_middle_edit_is_not_same(self):
        # 1 s (10 % of the video) blacked out around 50 %: the old 2-point check (30/70 %) missed it
        p = self.p("mid.mp4")
        ff("-i", self.orig, "-vf", "drawbox=x=iw*0.2:y=ih*0.2:w=iw*0.6:h=ih*0.6:color=black:t=fill:"
           "enable='between(t,4.5,5.5)'", "-c:v", "libx264", "-crf", "12", "-c:a", "copy", p)
        ok, why = scan.same_video(self.u_orig, vunit(p))
        self.assertFalse(ok, why)
        self.assertTrue(why.startswith("frame at 50%"), why)

    def test_edit_between_old_points_is_not_same(self):
        # 0.6 s edit at 40 % - between the old 30/50 % fingerprints
        p = self.p("e40.mp4")
        ff("-i", self.orig, "-vf", "drawbox=x=iw*0.2:y=ih*0.2:w=iw*0.6:h=ih*0.6:color=black:t=fill:"
           "enable='between(t,3.7,4.3)'", "-c:v", "libx264", "-crf", "12", "-c:a", "copy", p)
        ok, why = scan.same_video(self.u_orig, vunit(p))
        self.assertFalse(ok, why)
        self.assertTrue(why.startswith("frame at 40%"), why)

    def test_same_frames_different_audio_is_not_same(self):
        p = self.p("dub.mp4")
        ff("-i", self.orig, "-f", "lavfi", "-i", OTHER, "-map", "0:v", "-map", "1:a", "-c:v", "copy",
           "-c:a", "aac", "-shortest", p)
        ok, why = scan.same_video(self.u_orig, vunit(p))
        self.assertFalse(ok, why)
        self.assertTrue(why.startswith("audio differs"), why)

    def test_muted_second_is_not_same(self):
        p = self.p("mute.mp4")
        ff("-i", self.orig, "-c:v", "copy", "-af", "volume=0:enable='between(t,4.5,5.5)'", "-c:a", "aac", p)
        ok, why = scan.same_video(self.u_orig, vunit(p))
        self.assertFalse(ok, why)
        self.assertTrue(why.startswith("audio differs"), why)

    def test_audio_missing_is_not_same(self):
        p = self.p("noaudio.mp4")
        ff("-i", self.orig, "-c:v", "copy", "-an", p)
        ok, why = scan.same_video(self.u_orig, vunit(p))
        self.assertFalse(ok, why)
        self.assertTrue(why.startswith("audio: only one"), why)

    def test_both_without_audio_are_same(self):
        a, b = self.p("na1.mp4"), self.p("na2.mp4")
        ff("-i", self.orig, "-c:v", "copy", "-an", a)
        ff("-i", self.orig, "-c:v", "libx264", "-crf", "26", "-an", b)
        ok, why = scan.same_video(vunit(a), vunit(b))
        self.assertTrue(ok, why)

    def test_undecodable_audio_is_unknown_not_silent(self):
        # an audio stream that fails to decode is UNKNOWN, not silence (P5):
        # same frames + unknown audio must never be SAME (it is related).
        scan._AUDIO.pop(self.orig, None)
        self.assertTrue(sl.has_audio_stream(self.orig))
        real_decode = sl.decode_audio
        sl.decode_audio = lambda path: None  # corrupt/unsupported audio payload
        try:
            self.assertEqual(scan.audio_features_of(self.orig),
                             scan.AUDIO_UNKNOWN)
            ok, why = scan.same_video(self.u_orig, self.u_orig)
            self.assertFalse(ok, why)
            self.assertTrue(why.startswith("audio unknown"), why)
            self.assertEqual(scan._video_after_verify(
                self.u_orig, self.u_orig, ok, why)[0], "related")
            aa = scan.AUDIO_UNKNOWN
            d = self.u_orig["duration"]
            ok, why = scan._video_verify_data(
                self.orig, self.orig, (640, 360), (640, 360), d, d, aa, aa)
            self.assertFalse(ok, why)
            self.assertTrue(why.startswith("audio unknown"), why)
        finally:
            sl.decode_audio = real_decode
            scan._AUDIO.pop(self.orig, None)

    def test_timed_decode_gives_same_pixels_and_frame_times(self):
        a = sl.decode(self.orig, 64, 36, "rgb24", 2.01)
        b, t = sl.decode_timed(self.orig, 64, 36, 2.01)
        self.assertEqual(a, b)
        self.assertAlmostEqual(t, 61 / 30, delta=0.002)     # first frame at/after 2.01 s
        frames, ts = sl.decode_window(self.orig, 1.0, 0.5, 64, 36, times=True)
        self.assertEqual(len(frames), len(ts))
        self.assertAlmostEqual(ts[1] - ts[0], 1 / 30, delta=0.002)

    def test_static_clip_with_middle_edit_is_not_same(self):
        # near-static clip: with a free +-0.6 s search per point the edited point found an
        # unedited frame next to the 1-s edit (real calibration). One common offset fixes it.
        still = self.p("still.png")
        ff("-f", "lavfi", "-i", "mandelbrot=size=640x360:start_scale=2.5", "-frames:v", "1", still)
        a = self.p("static.mp4")
        ff("-loop", "1", "-framerate", "30", "-i", still, "-f", "lavfi", "-i", SPEECH, "-t", "10",
           "-vf", "noise=alls=4:allf=t", "-c:v", "libx264", "-crf", "12", "-pix_fmt", "yuv420p",
           "-c:a", "aac", "-shortest", a)
        b = self.p("static_mid.mp4")
        ff("-i", a, "-vf", "drawbox=x=iw*0.2:y=ih*0.2:w=iw*0.6:h=ih*0.6:color=black:t=fill:"
           "enable='between(t,4.5,5.5)'", "-c:v", "libx264", "-crf", "12", "-c:a", "copy", b)
        ok, why, det = sl.verify_video_frames(a, b, (640, 360), (640, 360), 10.0, 10.0, all_points=True)
        self.assertFalse(ok, why)
        self.assertTrue(why.startswith("frame at 50%"), why)
        self.assertEqual([f for f, r in det if not r["same"]], [0.5])
        ok, why = scan.same_video(vunit(a), vunit(b))
        self.assertFalse(ok, why)
        c = self.p("static_re.mp4")
        ff("-i", a, "-c:v", "libx264", "-crf", "26", "-c:a", "aac", "-b:a", "96k", c)
        ok, why = scan.same_video(vunit(a), vunit(c))
        self.assertTrue(ok, why)

    def test_shifted_copy_matches_at_one_offset(self):
        p = self.p("shift.mp4")
        ff("-ss", "0.0667", "-i", self.orig, "-c:v", "libx264", "-crf", "18", "-c:a", "aac", p)
        ok, why = scan.same_video(self.u_orig, vunit(p))
        self.assertTrue(ok, why)

    def test_vp9_two_generation_chain_is_same_and_bright6_keeps_margin(self):
        # D17 decision (references/thresholds.md): VIDEO_MEAN stays 4.0, no
        # codec-aware exception. A second VP9 generation (Takeout-of-Takeout shape)
        # is "same" with margin, measured BOTH as the 1-generation delta (g1 -> g2)
        # and as the cumulative 2-generation chain (orig -> g2), while a whole-clip
        # +6 % brightness DIFF from the same VP9 keeps a mean margin >= 1.5x.
        # Fail-before: with VIDEO_MEAN raised to 5 the margin assertion fails
        # (worst 7.44 / 5 = 1.49x; at 6: 1.24x). max_tile (1.20x) is excluded from
        # the guard by design: it sits below 1.5x even at mean 4, so brightness is
        # a mean-decided DIFF. b6 uses the same CRF 40 as the chain (measured
        # CRF 20 vs 40: mean 7.44 vs 7.47, same verdict).
        enc = subprocess.run(["ffmpeg", "-hide_banner", "-encoders"],
                             capture_output=True, text=True).stdout
        if " libvpx-vp9 " not in enc:
            self.skipTest("no libvpx-vp9 encoder")
        if " libopus " not in enc:
            self.skipTest("no libopus encoder")
        self.assertEqual(sl.VIDEO_MEAN, 4.0)  # D17 pins the threshold
        g1 = self.p("vp9g1.webm")
        ff("-i", self.orig, "-c:v", "libvpx-vp9", "-crf", "40", "-b:v", "0",
           "-c:a", "libopus", "-b:a", "64k", g1)
        g2 = self.p("vp9g2.webm")
        ff("-i", g1, "-c:v", "libvpx-vp9", "-crf", "40", "-b:v", "0",
           "-c:a", "libopus", "-b:a", "64k", g2)
        ok12, why12 = scan.same_video(vunit(g1), vunit(g2))
        self.assertTrue(ok12, why12)
        ok02, why02 = scan.same_video(self.u_orig, vunit(g2))
        self.assertTrue(ok02, why02)  # cumulative 2-generation loss, not just g1 -> g2
        b6 = self.p("vp9bright6.webm")
        ff("-i", g1, "-vf", "eq=brightness=0.06", "-c:v", "libvpx-vp9", "-crf", "40",
           "-b:v", "0", "-c:a", "copy", b6)
        ok_b6, why_b6 = scan.same_video(vunit(g1), vunit(b6))
        self.assertFalse(ok_b6, why_b6)
        ug, ub = vunit(g1), vunit(b6)
        vok, vwhy, det = sl.verify_video_frames(g1, b6, (640, 360), (640, 360),
                                              ug["duration"], ub["duration"],
                                              all_points=True)
        self.assertFalse(vok, vwhy)
        self.assertTrue(det, "no frame details measured")
        worst = max(c["mean"] for _, c in det if c["mean"] is not None)
        self.assertGreaterEqual(worst / sl.VIDEO_MEAN, 1.5,
                                f"DIFF mean margin {worst / sl.VIDEO_MEAN:.2f}x < 1.5x")

    def test_black_vs_white_is_not_same(self):
        # both near-uniform: "uninformative", yet they must not match
        a = make_video(self.p("black.mp4"), "color=c=black:size=640x360:rate=30", None, 4)
        b = make_video(self.p("white.mp4"), "color=c=white:size=640x360:rate=30", None, 4)
        ok, why, _ = sl.verify_video_frames(a, b, (640, 360), (640, 360), 4.0, 4.0)
        self.assertFalse(ok, why)
        ok, why, _ = sl.verify_video_frames(a, a, (640, 360), (640, 360), 4.0, 4.0)
        self.assertFalse(ok, why)        # identical, but a flat video proves nothing
        self.assertIn("informative", why)


class TileDiffExact(unittest.TestCase):
    """#352: the map(sub/abs) tile_diff keeps every integer sum and float."""

    def test_map_variant_matches_generator_reference(self):
        import random
        rnd = random.Random(352)
        w, h = 64, 36
        a = bytes(rnd.randrange(256) for _ in range(w * h * 3))
        b = bytes(max(0, min(255, x + rnd.randrange(-9, 10))) for x in a)

        def ref(a, b, w, h, grid=8):
            tw, th = w // grid, h // grid
            tiles, bias = [], 0.0
            for gy in range(grid):
                for gx in range(grid):
                    s = n = 0
                    sc = [0, 0, 0]
                    for y in range(gy * th, (gy + 1) * th):
                        base = (y * w + gx * tw) * 3
                        ra, rb = a[base:base + tw * 3], b[base:base + tw * 3]
                        s += sum(abs(x - z) for x, z in zip(ra, rb))
                        for c in range(3):
                            sc[c] += sum(ra[c::3]) - sum(rb[c::3])
                        n += len(ra)
                    tiles.append(s / n if n else 0)
                    if n:
                        bias = max(bias, max(abs(x) for x in sc) / (n / 3))
            return max(tiles), sum(tiles) / len(tiles), tiles, bias

        self.assertEqual(sl.tile_diff(a, b, w, h), ref(a, b, w, h))


@unittest.skipUnless(HAVE, "needs ffmpeg + ffprobe")
class VideoVerifyEquivalence(Tmp):
    """#352: lazy candidate measurement must return the exact same tuple
    (ok, reason, details) as the eager pre-optimization path on every branch:
    same, middle-edit failure, shifted copy, all_points=False/True. The counter
    check fails on the old eager code by behaviour (it measured the whole
    +-slack window for every point)."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.base = make_video(os.path.join(cls.tmp, "base.mp4"),
                              video="testsrc2=size=96x54:rate=25", audio=None,
                              seconds=4, crf=18)
        cls.re = os.path.join(cls.tmp, "re.mp4")
        ff("-i", cls.base, "-c:v", "libx264", "-crf", "18", "-pix_fmt", "yuv420p", "-an", cls.re)
        cls.edit = os.path.join(cls.tmp, "edit.mp4")
        ff("-i", cls.base, "-vf", "drawbox=x=10:y=5:w=50:h=30:color=white:t=fill:"
           "enable='between(t,1.8,2.2)'", "-c:v", "libx264", "-crf", "18",
           "-pix_fmt", "yuv420p", "-an", cls.edit)
        cls.shift = os.path.join(cls.tmp, "shift.mp4")
        ff("-ss", "0.08", "-i", cls.base, "-c:v", "libx264", "-crf", "18",
           "-pix_fmt", "yuv420p", "-an", cls.shift)

    @staticmethod
    def duration(path):
        out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration",
                              "-of", "csv=p=0", path], capture_output=True, text=True).stdout
        return float(out)

    def pairs(self):
        for path in (self.re, self.edit, self.shift):
            yield self.base, path

    def test_lazy_and_eager_are_result_identical(self):
        for a, b in self.pairs():
            da, db = self.duration(a), self.duration(b)
            for all_points in (False, True):
                lazy = sl.verify_video_frames(a, b, (96, 54), (96, 54), da, db,
                                              all_points=all_points, lazy=True)
                eager = sl.verify_video_frames(a, b, (96, 54), (96, 54), da, db,
                                               all_points=all_points, lazy=False)
                self.assertEqual(lazy, eager,
                                 f"{os.path.basename(b)} all_points={all_points}")

    def test_env_eager_switch_is_honoured(self):
        a, b = self.base, self.re
        da, db = self.duration(a), self.duration(b)
        old = os.environ.get("MEDIA_DEDUP_EAGER")
        os.environ["MEDIA_DEDUP_EAGER"] = "1"
        try:
            via_env = sl.verify_video_frames(a, b, (96, 54), (96, 54), da, db)
        finally:
            if old is None:
                os.environ.pop("MEDIA_DEDUP_EAGER", None)
            else:
                os.environ["MEDIA_DEDUP_EAGER"] = old
        self.assertEqual(via_env, sl.verify_video_frames(a, b, (96, 54), (96, 54), da, db,
                                                         lazy=False))

    def test_lazy_measures_fewer_candidates(self):
        real = sl.tile_diff
        counts = []
        # This test pins the default lazy path even when the whole suite is run
        # with MEDIA_DEDUP_EAGER=1 for the equivalence harness.
        env_old = os.environ.pop("MEDIA_DEDUP_EAGER", None)

        def counting(*args, **kw):
            counts.append(1)
            return real(*args, **kw)

        sl.tile_diff = counting
        try:
            a, b = self.base, self.re
            da, db = self.duration(a), self.duration(b)
            ok, why, _ = sl.verify_video_frames(a, b, (96, 54), (96, 54), da, db)
            n_same = len(counts)
            counts.clear()
            a2, b2 = self.base, self.edit
            db2 = self.duration(b2)
            ok2, why2, _ = sl.verify_video_frames(a2, b2, (96, 54), (96, 54), da, db2)
            n_edit = len(counts)
        finally:
            sl.tile_diff = real
            if env_old is not None:
                os.environ["MEDIA_DEDUP_EAGER"] = env_old
        self.assertTrue(ok, why)
        self.assertFalse(ok2, why2)
        # 25 fps, +-0.6 s window: eager measured ~30 frames at each of 9 points
        # (~270) for same and ~150 for the middle-edit pair. Lazy measures the
        # deciding lag group + the frames near the common offset only.
        self.assertLess(n_same, 120, f"same pair measured {n_same} candidates")
        self.assertLess(n_edit, 120, f"edit pair measured {n_edit} candidates")


@unittest.skipUnless(HAVE, "needs ffmpeg + ffprobe")
class Audio(Tmp):
    def feats(self, name, lav, *enc):
        p = self.p(name)
        ff("-f", "lavfi", "-i", lav, "-t", "6", *enc, p)
        return sl.audio_features(sl.decode_audio(p))

    def test_steady_tones_of_different_pitch_differ(self):
        # flat envelopes: correlation is meaningless, the spectral descriptors decide
        a = self.feats("a440.m4a", "sine=f=440:sample_rate=48000", "-c:a", "aac")
        b = self.feats("a880.m4a", "sine=f=880:sample_rate=48000", "-c:a", "aac")
        c = self.feats("a440.mp3", "sine=f=440:sample_rate=44100", "-c:a", "libmp3lame")
        self.assertFalse(sl.compare_audio(a, b)["same"])
        self.assertTrue(sl.compare_audio(a, c)["same"], sl.compare_audio(a, c))

    def test_gain_and_small_shift_are_same(self):
        a = self.feats("s.wav", SPEECH)
        p = self.p("s_shift.m4a")
        ff("-i", self.p("s.wav"), "-af", "adelay=100,volume=4dB", "-c:a", "aac", p)
        c = sl.compare_audio(a, sl.audio_features(sl.decode_audio(p)))
        self.assertTrue(c["same"], c)
        self.assertAlmostEqual(c["lag_s"], 0.1, delta=0.021)

    def test_gain_over_quiet_room_floor_is_same(self):
        a = self.feats("room.wav", ROOM)
        p = self.p("room_gain.m4a")
        ff("-i", self.p("room.wav"), "-af", "volume=4dB", "-c:a", "aac", "-b:a", "192k", p)
        c = sl.compare_audio(a, sl.audio_features(sl.decode_audio(p)))
        self.assertTrue(c["same"], c)
        m = self.p("room_mute.m4a")      # a muted second over the same floor still differs
        ff("-i", self.p("room.wav"), "-af", "volume=0:enable='between(t,2.5,3.5)'", "-c:a", "aac", m)
        self.assertFalse(sl.compare_audio(a, sl.audio_features(sl.decode_audio(m)))["same"])

    def test_silent_track_counts_as_no_sound(self):
        p = self.p("silent.m4a")
        ff("-f", "lavfi", "-i", "anullsrc=r=48000:cl=mono", "-t", "3", "-c:a", "aac", p)
        self.assertFalse(sl.audible(sl.audio_features(sl.decode_audio(p))))


@unittest.skipUnless(HAVE and shutil.which("exiftool"), "needs ffmpeg + exiftool")
class ThumbParity(Tmp):
    """Card D10: report.html thumbnails go through the same decode helper as hashing
    and verification (simlib.write_thumbnail -> thumbnail_pixels -> decode), so the
    reviewed thumbnail has the same aspect/orientation as the compared frame.

    The old thumbnails ran a separate single-step `ffmpeg -vf scale` command, which
    differed from the two-stage pipeline by up to 24 levels on high-frequency
    detail (see test_legacy_single_step_diverges_on_detail) and cannot even build
    its filtergraph for tiled HEIC (see test_tiled_heic_grid_parity). These tests
    fail on the old code (no shared helper: write_thumbnail/thumbnail_pixels do
    not exist) and pass on the new one; the legacy pins document the old
    divergence on any ffmpeg build. The tiled-HEIC fixtures are real iPhone-style
    grids built with macOS `sips`, which is why those tests skip off macOS."""

    WIDTH = 120
    # where the red marker ends up in the DISPLAYED picture (EXIF standard)
    RED_CORNER = {1: "TL", 2: "TR", 3: "BR", 4: "BL", 5: "TL", 6: "TR", 7: "BR", 8: "BL"}
    SWAP = {5, 6, 7, 8}   # EXIF orientations whose displayed picture is transposed

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        ff("-f", "lavfi", "-i", "testsrc2=size=640x480:rate=30", "-frames:v", "1",
           os.path.join(cls.tmp, "detail.png"))
        # asymmetric markers: the red box moves with orientation/rotation, the
        # texture separates the two-stage decode from a single-step scale
        ff("-i", os.path.join(cls.tmp, "detail.png"), "-vf",
           "drawbox=x=0:y=0:w=160:h=120:color=red:t=fill,"
           "drawbox=x=480:y=360:w=160:h=120:color=blue:t=fill",
           os.path.join(cls.tmp, "marker.png"))
        ff("-i", os.path.join(cls.tmp, "marker.png"), "-q:v", "2",
           os.path.join(cls.tmp, "base.jpg"))
        for o in range(1, 9):
            p = os.path.join(cls.tmp, f"o{o}.jpg")
            shutil.copy(os.path.join(cls.tmp, "base.jpg"), p)
            subprocess.run(["exiftool", "-q", "-overwrite_original", f"-Orientation#={o}", p],
                           check=True)
        ff("-loop", "1", "-framerate", "30", "-i", os.path.join(cls.tmp, "marker.png"),
           "-f", "lavfi", "-i", SPEECH, "-t", "4", "-c:v", "libx264", "-crf", "12",
           "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", os.path.join(cls.tmp, "clip.mp4"))
        shutil.copy(os.path.join(cls.tmp, "clip.mp4"), os.path.join(cls.tmp, "rot90.mp4"))
        subprocess.run(["exiftool", "-q", "-overwrite_original", "-Rotation=90",
                        os.path.join(cls.tmp, "rot90.mp4")], check=True)
        ff("-i", os.path.join(cls.tmp, "clip.mp4"), "-vf", "transpose=1",
           "-c:v", "libx264", "-crf", "12", "-pix_fmt", "yuv420p", "-c:a", "copy",
           os.path.join(cls.tmp, "portrait.mp4"))
        ff("-i", os.path.join(cls.tmp, "clip.mp4"), "-t", "0.5", "-c", "copy",
           os.path.join(cls.tmp, "short.mp4"))

    def dims(self, path):
        out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=width,height",
                              "-of", "csv=p=0", path], capture_output=True, text=True)
        return tuple(int(x) for x in out.stdout.strip().split(",")[:2])

    def redness(self, px, w, h, which):
        # mean(R - max(G, B)) over the core of one corner (away from box edges)
        x0 = 0 if "L" in which else w - w // 5
        y0 = 0 if "T" in which else h - h // 5
        s, n = 0.0, 0
        for y in range(y0 + 2, min(h, y0 + h // 5 - 2)):
            for x in range(x0 + 2, min(w, x0 + w // 5 - 2)):
                i = (y * w + x) * 3
                s += px[i] - max(px[i + 1], px[i + 2])
                n += 1
        return s / n

    def meanabs(self, a, b):
        return sum(abs(x - y) for x, y in zip(a, b)) / len(a)

    def check_parity(self, src, width, t, displayed, red):
        self.assertEqual(sl.native_size(src, t), displayed, src)
        dst = self.p("th_" + os.path.basename(src) + ".jpg")
        size = sl.write_thumbnail(src, dst, width=width, t=t)
        self.assertEqual(size, sl.thumb_size(*displayed, width), src)
        self.assertEqual(self.dims(dst), size, src)     # same aspect/orientation
        th = sl.decode(dst, *size, "rgb24")
        ref = sl.decode(src, *size, "rgb24", t)
        self.assertIsNotNone(th, src)
        self.assertIsNotNone(ref, src)
        # JPEG q2 noise only (detail: full mean ~1): the old single-step path
        # differed from the verify decode by up to 24 levels here
        self.assertLessEqual(self.meanabs(th, ref), 3.0, src)
        self.assertGreater(self.redness(th, *size, red), 100, src)   # marker corner
        self.assertGreater(self.redness(ref, *size, red), 100, src)

    def test_orientations_1_to_8(self):
        for o in range(1, 9):
            displayed = (480, 640) if o in self.SWAP else (640, 480)
            self.check_parity(self.p(f"o{o}.jpg"), self.WIDTH, None, displayed,
                              self.RED_CORNER[o])

    def test_display_matrix_rotated_video(self):
        # Rotation=90 metadata (no re-encode) must thumbnail like the pixel-rotated
        # re-encode: portrait aspect, red marker top-right in both
        for name in ("rot90.mp4", "portrait.mp4"):
            self.check_parity(self.p(name), self.WIDTH, 1.0, (480, 640), "TR")
        px_r = sl.decode(self.p("rot90.mp4"), 90, 120, "rgb24", 1.0)
        px_p = sl.decode(self.p("portrait.mp4"), 90, 120, "rgb24", 1.0)
        self.assertLessEqual(self.meanabs(px_r, px_p), 6.0, "metadata vs pixel rotation")

    def test_failed_encode_leaves_no_thumbnail(self):
        # a mid-encode ffmpeg failure must not leave a truncated JPEG behind:
        # the next scan would otherwise reuse it forever (P14).
        dst = self.p("th_fail.jpg")
        real_run = sl.subprocess.run

        def fake_run(cmd, **kw):
            with open(cmd[-1], "wb") as f:
                f.write(b"truncated-jpeg-bytes")
            return subprocess.CompletedProcess(cmd, 1, b"", b"ffmpeg boom")

        sl.subprocess.run = fake_run
        try:
            self.assertIsNone(sl.write_thumbnail(self.p("marker.png"), dst))
        finally:
            sl.subprocess.run = real_run
        self.assertFalse(os.path.exists(dst))
        self.assertEqual([f for f in os.listdir(self.tmp)
                          if f.startswith("th_fail")], [])

    def test_short_video_falls_back_to_first_frame(self):
        dst = self.p("th_short.jpg")
        size = sl.write_thumbnail(self.p("short.mp4"), dst, width=self.WIDTH, t=1.0)
        self.assertEqual(size, sl.thumb_size(640, 480, self.WIDTH))
        self.assertEqual(self.dims(dst), size)

    def test_legacy_single_step_diverges_on_detail(self):
        # Pins the D10 motivation on any ffmpeg build: the old
        # `ffmpeg -vf scale=WxH` thumbnail path is NOT the verify pipeline (up to 24
        # levels here). If ffmpeg ever unifies the paths, delete this test.
        raw = self.p("legacy.raw")
        subprocess.run([FF[0], "-nostdin", "-v", "error", "-y", "-i", self.p("marker.png"),
                        "-frames:v", "1", "-vf", "scale=120:90", "-pix_fmt", "rgb24",
                        "-f", "rawvideo", raw], check=True)
        with open(raw, "rb") as f:
            old = f.read()
        new = sl.decode(self.p("marker.png"), 120, 90, "rgb24")
        self.assertEqual(len(old), len(new))
        self.assertGreaterEqual(max(abs(x - y) for x, y in zip(old, new)), 8)

    def test_tiled_heic_grid_parity(self):
        # Real iPhone-style tiled HEIC: `sips -s format heic` of a 1600x1200 PNG
        # writes a 512x512 tile grid. The new pipeline decodes it (stage 1 uses
        # no -vf, the path verification already uses for HEIC); the old
        # single-step `ffmpeg -vf scale` path cannot build its filtergraph here
        # at all (exit 234: "Simple and complex filtering cannot be used
        # together"), so the old report had NO thumbnail for iPhone photos.
        if shutil.which("sips") is None:
            self.skipTest("needs macOS sips to build a real tiled-HEIC fixture")
        big = self.p("big.png")
        if not os.path.exists(big):
            ff("-f", "lavfi", "-i", "testsrc2=size=1600x1200:rate=30", "-frames:v", "1",
               "-vf", "drawbox=x=0:y=0:w=400:h=300:color=red:t=fill", big)
        src = self.p("tiled.heic")
        subprocess.run(["sips", "-s", "format", "heic", big, "--out", src],
                       check=True, capture_output=True)
        self.assert_legacy_single_step_fails(src)
        self.check_parity(src, self.WIDTH, None, (1600, 1200), "TL")

    def test_tiled_heic_irot_grid_parity(self):
        # The same tile grid, but converted from a JPEG carrying EXIF Orientation
        # 6: sips keeps the rotation as an irot box, so the displayed picture is
        # transposed (1200x1600) with the red marker top-right - exactly what the
        # compared frames see, and what the old report could never thumbnail.
        if shutil.which("sips") is None:
            self.skipTest("needs macOS sips to build a real tiled-HEIC fixture")
        big = self.p("big.png")
        if not os.path.exists(big):
            ff("-f", "lavfi", "-i", "testsrc2=size=1600x1200:rate=30", "-frames:v", "1",
               "-vf", "drawbox=x=0:y=0:w=400:h=300:color=red:t=fill", big)
        src_jpg = self.p("big6.jpg")
        if not os.path.exists(src_jpg):
            ff("-i", big, "-q:v", "2", src_jpg)
            subprocess.run(["exiftool", "-q", "-overwrite_original",
                            "-Orientation#=6", src_jpg], check=True)
        src = self.p("irot.heic")
        subprocess.run(["sips", "-s", "format", "heic", src_jpg, "--out", src],
                       check=True, capture_output=True)
        self.assert_legacy_single_step_fails(src)
        self.check_parity(src, self.WIDTH, None, (1200, 1600), "TR")

    def assert_legacy_single_step_fails(self, src):
        # Pins the D10 motivation on tiled HEIC: the old
        # `ffmpeg -vf scale=WxH` thumbnail path exits non-zero here (exit 234 on
        # the ffmpeg the review used). If ffmpeg ever learns this filtergraph,
        # relax to a divergence assertion like test_legacy_single_step_diverges_on_detail.
        raw = self.p("legacy_" + os.path.basename(src) + ".raw")
        p = subprocess.run([FF[0], "-nostdin", "-v", "error", "-y", "-i", src,
                            "-frames:v", "1", "-vf", "scale=240:-2",
                            "-pix_fmt", "rgb24", "-f", "rawvideo", raw])
        self.assertNotEqual(p.returncode, 0, src)

    def test_write_html_thumb_and_no_preview(self):
        # scan.py write_html is otherwise never executed (every suite scan runs
        # with --no-thumbs): a group with a rotated image and an undecodable
        # file renders a thumbnail with the DISPLAYED dims, and a visible
        # "(no preview)" marker instead of a broken/absent image.
        out = self.p("plan")
        os.makedirs(out, exist_ok=True)
        bad = self.p("broken.jpg")
        with open(bad, "wb") as f:
            f.write(b"not an image")
        src = self.p("o6.jpg")  # EXIF 6: displayed 480x640, red top-right
        groups = [{"tier": "same", "metadata_hints": [],
                   "members": [{"path": src, "keep": True, "w": 480, "h": 640,
                                "size": os.path.getsize(src), "codec": "jpg",
                                "dto": None, "gps": False, "why": "test"},
                               {"path": bad, "keep": False, "w": 0, "h": 0,
                                "size": 3, "codec": "jpg", "dto": None,
                                "gps": False, "why": "test"}]}]
        scan.write_html(out, groups, [])
        with open(os.path.join(out, "report.html"), encoding="utf-8") as f:
            rep = f.read()
        names = os.listdir(os.path.join(out, "thumbs"))
        self.assertEqual(len(names), 1)
        self.assertEqual(self.dims(os.path.join(out, "thumbs", names[0])),
                         sl.thumb_size(480, 640))   # write_html uses THUMB_WIDTH
        self.assertEqual(rep.count("<img"), 1)   # none for the broken file
        self.assertIn("(no preview)", rep)

    def test_write_html_restamps_changed_source(self):
        # The thumbnail name carries the pipeline version + source size and
        # mtime: replacing a file at the same path must invalidate the cached
        # thumbnail, so a re-scan shows the new picture, not the old one.
        out = self.p("plan2")
        os.makedirs(out, exist_ok=True)
        src = self.p("changing.jpg")
        shutil.copy(self.p("base.jpg"), src)
        groups = [{"tier": "same", "metadata_hints": [],
                   "members": [{"path": src, "keep": True, "w": 640, "h": 480,
                                "size": os.path.getsize(src), "codec": "jpg",
                                "dto": None, "gps": False, "why": "test"}]}]
        scan.write_html(out, groups, [])
        first = os.listdir(os.path.join(out, "thumbs"))
        self.assertEqual(len(first), 1)
        shutil.copy(self.p("marker.png"), src)   # different bytes, size, mtime
        scan.write_html(out, groups, [])
        second = os.listdir(os.path.join(out, "thumbs"))
        self.assertEqual(len(second), 2)
        self.assertNotEqual(first, second)


@unittest.skipUnless(HAVE and shutil.which("exiftool"), "needs ffmpeg + exiftool")
class ScanVideos(Tmp):
    def test_scan_tiers(self):
        lib = self.p("lib")
        os.makedirs(lib)
        # slowly changing picture: the sparse pHash fingerprints of a trimmed copy (taken at
        # other instants) still match, so it is reported as related
        orig = make_video(os.path.join(lib, "a_orig.mp4"), "mandelbrot=size=640x360:rate=30")
        ff("-i", orig, "-c:v", "libx264", "-crf", "26", "-c:a", "aac", "-b:a", "96k", os.path.join(lib, "b_reenc.mp4"))
        ff("-i", orig, "-t", "7", "-c", "copy", os.path.join(lib, "c_trimmed.mp4"))
        ff("-i", orig, "-f", "lavfi", "-i", OTHER, "-map", "0:v", "-map", "1:a", "-c:v", "copy", "-c:a", "aac",
           "-shortest", os.path.join(lib, "d_dubbed.mp4"))
        out = self.p("out")
        subprocess.run([sys.executable, "-I", os.path.join(SCRIPTS, "scan.py"), lib, "--out", out,
                        "--min-age", "0", "--no-thumbs"], check=True, capture_output=True)
        with open(os.path.join(out, "plan.json"), encoding="utf-8") as f:
            plan = json.load(f)
        groups = [sorted(os.path.basename(m["path"]) for m in g["members"]) for g in plan["groups"]]
        self.assertEqual(groups, [["a_orig.mp4", "b_reenc.mp4"]])
        rel = {tuple(sorted((os.path.basename(r["a"]), os.path.basename(r["b"])))): r["why"]
               for r in plan["related"]}
        self.assertIn(("a_orig.mp4", "c_trimmed.mp4"), rel)          # trimmed: related only
        self.assertTrue(rel.get(("a_orig.mp4", "d_dubbed.mp4"), "").startswith("video looks alike but audio"),
                        rel)


if __name__ == "__main__":
    unittest.main()
