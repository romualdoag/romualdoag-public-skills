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

    def test_black_vs_white_is_not_same(self):
        # both near-uniform: "uninformative", yet they must not match
        a = make_video(self.p("black.mp4"), "color=c=black:size=640x360:rate=30", None, 4)
        b = make_video(self.p("white.mp4"), "color=c=white:size=640x360:rate=30", None, 4)
        ok, why, _ = sl.verify_video_frames(a, b, (640, 360), (640, 360), 4.0, 4.0)
        self.assertFalse(ok, why)
        ok, why, _ = sl.verify_video_frames(a, a, (640, 360), (640, 360), 4.0, 4.0)
        self.assertFalse(ok, why)        # identical, but a flat video proves nothing
        self.assertIn("informative", why)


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
