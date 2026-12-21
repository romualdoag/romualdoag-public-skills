#!/usr/bin/env python3
"""media-dedup SOCIAL-STAMP (issue #263): detect platform watermarks on videos.

SYNTHETIC media only, generated with ffmpeg (+ exiftool for tags) in a temp
dir; nothing outside the temp dir is touched. HOME/XDG point at the temp dir
so no real cache is written (P7).

Covers, end to end on fixtures:
  fixed corner stamp + downloader filename  -> confirmed (platform named)
  stamp that moves corners mid-video         -> confirmed (movement signature)
  dark end-card + centered block             -> confirmed (outro signature)
  clean video, downloader filename only      -> likely (filename never confirms)
  editor-style persistent mark, neutral file -> likely, never confirmed
  camera-tagged neutral file                 -> not listed at all
plus scan -> review.csv -> labels.csv -> apply -> quarantine -> undo, stale
plan refusal (video and sidecar manifest), and idempotent re-apply.

Usage: python3 -I plugins/media-dedup/tests/test_social_stamp.py
"""
import copy
import csv
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPTS = os.path.normpath(os.path.join(HERE, os.pardir, "skills", "media-dedup", "scripts"))
REFS = os.path.normpath(os.path.join(HERE, os.pardir, "skills", "media-dedup", "references"))
STAMP_TEMPLATES = os.path.join(REFS, "stamp_templates")
FF = ["ffmpeg", "-nostdin", "-hide_banner", "-v", "error", "-y"]

# The real $HOME before setUpClass points HOME at the temp dir (P7: nothing
# may be written to the real home/cache). Only exiftool/scan subprocesses get
# it back: on machines where exiftool is a $HOME-resolving wrapper they need
# the real HOME to run at all; neither reads nor writes anything under it
# (the scan writes only to --out, exiftool only reads the fixtures).
REAL_HOME = os.environ.get("HOME", os.path.expanduser("~"))


def test_env():
    env = dict(os.environ)
    env["HOME"] = REAL_HOME
    return env

sys.path.insert(0, SCRIPTS)
import social_stamp as stamp  # noqa: E402


def run(cmd, **kw):
    return subprocess.run(cmd, capture_output=True, text=True, **kw)


def sidecar_meta(path):
    st = os.stat(path)
    with open(path, "rb") as fh:
        digest = hashlib.sha256(fh.read()).hexdigest()
    return {"path": os.path.abspath(path), "size": st.st_size,
            "mtime_ns": st.st_mtime_ns, "sha256": digest}


def ff(*args):
    r = run(list(FF) + list(args))
    assert r.returncode == 0, "ffmpeg failed: %s\n%s" % (args, r.stderr[-2000:])
    return r


def have_tools():
    return shutil.which("ffmpeg") and shutil.which("ffprobe")


def blank_ppm(path, w, h, box=None):
    """Transparent-ish overlay stand-in: black PPM, optional white box with
    black inner border (bright pixels with dark neighbours, like burned text
    with a shadow). box = (x, y, w, h) in pixels."""
    px = bytearray([0, 0, 0] * w * h)
    if box:
        bx, by, bw, bh = box
        for y in range(by, min(by + bh, h)):
            for x in range(bx, min(bx + bw, w)):
                edge = x < bx + 2 or y < by + 2 or x >= bx + bw - 2 or y >= by + bh - 2
                v = 0 if edge else 255
                i = (y * w + x) * 3
                px[i] = px[i + 1] = px[i + 2] = v
    with open(path, "wb") as fh:
        fh.write(("P6\n%d %d\n255\n" % (w, h)).encode("ascii"))
        fh.write(bytes(px))


def plasma_base(path, size="360x640", dur=4, seed="7"):
    ff("-f", "lavfi", "-i",
       "nullsrc=size=%s,format=rgb24,geq=r='128+127*sin(X/%s+Y/61)':"
       "g='128+127*sin(X/23-Y/29)':b='128+127*sin((X+Y)/41)'" % (size, seed),
       "-t", str(dur), "-pix_fmt", "yuv420p", "-c:v", "mpeg4", "-q:v", "5", path)


def burn(path_out, src, overlays):
    """overlays: [(ppm, x, y, t_from, t_to)] via chained overlay filters."""
    cmd = ["-i", src]
    for ppm, _, _, _, _ in overlays:
        cmd += ["-i", ppm]
    vf = "[0:v]format=yuv420p[bg]"
    for i, (_, x, y, ta, tb) in enumerate(overlays):
        vf += (";[bg][%d:v]overlay=x=%d:y=%d:enable='between(t,%g,%g)'[bg]"
               % (i + 1, x, y, ta, tb))
    cmd += ["-filter_complex", vf, "-map", "[bg]", "-t",
            run(["ffprobe", "-v", "error", "-show_entries", "format=duration",
                 "-of", "csv=p=0", src],
                ).stdout.strip() or "4",
            "-pix_fmt", "yuv420p", "-c:v", "mpeg4", "-q:v", "5", path_out]
    ff(*cmd)


def template_dims(name):
    """(width, height) of a committed wordmark PGM template."""
    with open(os.path.join(STAMP_TEMPLATES, name), "rb") as fh:
        head = fh.read(120)
    ws = b" \t\r\n\v\f"
    parts, pos = [], 2
    while len(parts) < 2:
        while head[pos] in ws:
            pos += 1
        end = pos
        while head[end] not in ws:
            end += 1
        parts.append(int(head[pos:end]))
        pos = end
    return parts[0], parts[1]


def _write_halo(template_name, out_path, radius=2):
    """Dark outline mask (black around the white glyphs, white = transparent)."""
    with open(os.path.join(STAMP_TEMPLATES, template_name), "rb") as fh:
        raw = fh.read()
    ws = b" \t\r\n\v\f"
    parts, pos = [], 2
    while len(parts) < 3:
        while raw[pos] in ws:
            pos += 1
        end = pos
        while raw[end] not in ws:
            end += 1
        parts.append(int(raw[pos:end]))
        pos = end
    w, h = parts[0], parts[1]
    # Exactly one separator byte after maxval; pixel bytes may equal whitespace.
    if pos < len(raw) and raw[pos] in ws:
        if raw[pos] == 13 and pos + 1 < len(raw) and raw[pos + 1] == 10:
            pos += 2
        else:
            pos += 1
    px = raw[pos:pos + w * h]
    glyph = [[px[y * w + x] > 20 for x in range(w)] for y in range(h)]
    halo = [[False] * w for _ in range(h)]
    for y in range(h):
        for x in range(w):
            if not glyph[y][x]:
                continue
            for dy in range(-radius, radius + 1):
                for dx in range(-radius, radius + 1):
                    if dx * dx + dy * dy > radius * radius:
                        continue
                    yy, xx = y + dy, x + dx
                    if 0 <= yy < h and 0 <= xx < w:
                        halo[yy][xx] = True
    out = bytearray()
    for y in range(h):
        for x in range(w):
            out.append(0 if halo[y][x] else 255)
    with open(out_path, "wb") as fh:
        fh.write(b"P5\n%d %d\n255\n" % (w, h))
        fh.write(bytes(out))


def burn_word(path_out, src, overlays):
    """Burn committed wordmark PGM templates with a dark outline overlay.

    overlays: [(template_name, x, y, t_from, t_to, alpha)]; the PGM's near-
    black background is keyed out and a 2 px dark halo (derived from the
    glyph mask) sits under the white wordmark, mimicking the real stamp's
    outline/shadow. No system font needed.
    """
    dur = run(["ffprobe", "-v", "error", "-show_entries", "format=duration",
               "-of", "csv=p=0", src]).stdout.strip() or "4"
    halos = {}
    for name, *_rest in overlays:
        if name not in halos:
            hp = os.path.join(os.path.dirname(os.path.abspath(path_out)),
                              ".halo_" + name)
            _write_halo(name, hp)
            halos[name] = hp
    cmd = ["-i", src]
    inputs = []  # (kind, input_index)
    n_inputs = 1
    for i, (name, _x, _y, _ta, _tb, _alpha) in enumerate(overlays):
        cmd += ["-loop", "1", "-framerate", "25", "-i", halos[name]]
        inputs.append(("halo", n_inputs))
        n_inputs += 1
        cmd += ["-loop", "1", "-framerate", "25", "-i",
                os.path.join(STAMP_TEMPLATES, name)]
        inputs.append(("text", n_inputs))
        n_inputs += 1
    parts = ["[0:v]format=yuv420p[bg]"]
    cur = "[bg]"
    idx = 0
    for i, (name, x, y, ta, tb, alpha) in enumerate(overlays):
        for kind in ("halo", "text"):
            kind, inp = inputs[idx]
            idx += 1
            key = "white:0.05" if kind == "halo" else "black:0.1"
            chain = "[%d:v]format=rgba,colorkey=%s" % (inp, key)
            if alpha < 0.999:
                chain += ",colorchannelmixer=aa=%g" % alpha
            chain += "[w%d]" % idx
            parts.append(chain)
            nxt = "[v%d]" % idx
            parts.append("%s[w%d]overlay=x=%d:y=%d:enable='between(t,%g,%g)'"
                         ":shortest=1%s" % (cur, idx, x, y, ta, tb, nxt))
            cur = nxt
    cmd += ["-filter_complex", ";".join(parts), "-map", cur, "-t", dur,
            "-pix_fmt", "yuv420p", "-c:v", "mpeg4", "-q:v", "5", path_out]
    ff(*cmd)


def neutral_base(path, size="360x640", dur=5, src="testsrc2"):
    """Video without camera tags or encoder tag (no independent metadata)."""
    if src == "testsrc2":
        lavfi = "testsrc2=s=%s:d=%s:r=25" % (size, dur)
    else:
        lavfi = "color=c=%s:s=%s:d=%s:r=25" % (src, size, dur)
    ff("-f", "lavfi", "-i", lavfi, "-pix_fmt", "yuv420p", "-c:v", "mpeg4",
       "-q:v", "5", "-fflags", "+bitexact", "-flags", "+bitexact", path)


def make_text_clip(path_out, src, text, workdir, x=12, y=12, font_size=16):
    """Negative fixture with a burned word in a common bold font (or None)."""
    font = find_font()
    if not font:
        return False
    local_font = os.path.join(workdir, "negfont.ttf")
    if not os.path.isfile(local_font):
        shutil.copyfile(font, local_font)
    vf = ("drawtext=fontfile=negfont.ttf:text='%s':fontsize=%d:"
          "fontcolor=white:borderw=1:bordercolor=black:x=%d:y=%d"
          % (text, font_size, x, y))
    r = run(FF + ["-i", src, "-vf", vf, "-pix_fmt", "yuv420p",
                  "-c:v", "mpeg4", "-q:v", "5", path_out], cwd=workdir)
    return r.returncode == 0


def find_font():
    for p in (
            os.environ.get("MEDIA_TEST_FONT", ""),
            "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
            "/usr/share/fonts/dejavu/DejaVuSans-Bold.ttf",
            "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
            "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
            "/Library/Fonts/Arial Bold.ttf",
            "C:/Windows/Fonts/arialbd.ttf"):
        if p and os.path.isfile(p):
            return p
    return None


class CatalogTest(unittest.TestCase):
    def test_catalog_loads_and_has_no_logo_images(self):
        path = os.path.join(REFS, "social_stamps.json")
        cat = stamp.load_catalog(path)
        self.assertGreaterEqual(cat["version"], 1)
        self.assertGreaterEqual(len(cat["stamps"]), 10)
        names = {s["platform"] for s in cat["stamps"]}
        for want in ("tiktok", "instagram_reels", "youtube_shorts", "capcut",
                     "screen_recording"):
            self.assertIn(want, names)
        # text/geometric descriptions + wordmark PGMs only: no PNG blobs/logos
        raw = open(path, "rb").read()
        self.assertNotIn(b"\x89PNG", raw)
        self.assertNotIn(b"data:image", raw)
        for s in cat["stamps"]:
            self.assertNotIn("logo_png", s)
            self.assertNotIn("template_png", s)
        capcut = next(s for s in cat["stamps"] if s["platform"] == "capcut")
        self.assertEqual(capcut.get("class"), "editor_watermark")
        self.assertNotIn("capcut", stamp.verified_platforms(cat))
        screen = next(s for s in cat["stamps"] if s["platform"] == "screen_recording")
        self.assertEqual(screen.get("class"), "screen_recording")
        # per-network status: TikTok and Kwai supported (owner revalidation on
        # two draws), Likee name-only (4 likely rows, 0 real), others name-only
        by = {s["platform"]: s for s in cat["stamps"]}
        self.assertEqual(by["tiktok"]["status"], "supported")
        self.assertEqual(by["kwai"]["status"], "supported")
        self.assertEqual(by["likee"]["status"], "name-only")
        self.assertEqual(by["tiktok"]["cut"], 0.46)
        self.assertEqual(by["tiktok"]["likely_cut"], 0.50)
        self.assertEqual(by["kwai"]["cut"], 0.38)
        self.assertEqual(by["kwai"]["likely_cut"], 0.43)
        self.assertEqual(by["tiktok"]["template_font"], "Liberation Sans Bold")
        self.assertEqual(by["kwai"]["template_font"], "Noto Sans Bold")
        self.assertIn("bottom-right", by["kwai"]["position"])
        self.assertIs(by["kwai"]["moves"], True)
        for name in ("instagram_reels", "youtube_shorts", "facebook_reels",
                     "douyin", "kuaishou", "snapchat", "likee", "capcut",
                     "screen_recording"):
            self.assertEqual(by[name]["status"], "name-only", name)
        self.assertIn("PowerDirector", by["kinemaster|inshot|vn|vivavideo|youcut"]["texts"])
        self.assertEqual(stamp.supported_platforms(cat), ["tiktok", "kwai"])
        self.assertEqual(stamp.experimental_platforms(cat), [])
        self.assertIn("likee", stamp.name_only_platforms(cat))
        self.assertIn("instagram_reels", stamp.name_only_platforms(cat))
        # templates are PGM data rendered from open fonts; several widths/network
        specs = stamp.template_specs(cat)
        plats = {}
        for sp in specs:
            self.assertEqual(sp["status"], "supported")
            plats.setdefault(sp["platform"], []).append(sp)
            raw_tpl = open(sp["path"], "rb").read(2)
            self.assertEqual(raw_tpl, b"P5")
            self.assertRegex(os.path.basename(sp["path"]), r"\.pgm$")
            w, h = stamp.pgm_dims(sp["path"])
            self.assertEqual((w, h), (sp["w"], sp["h"]))
        self.assertEqual(sorted(plats), ["kwai", "tiktok"])
        self.assertEqual(sorted(sp["w"] for sp in plats["tiktok"]),
                         [28, 32, 36, 40, 46, 52, 58, 64, 72, 79, 86])
        self.assertEqual(sorted(sp["w"] for sp in plats["kwai"]),
                         [32, 39, 45, 52, 58, 64, 69, 74, 80, 88])
        for p in ("tiktok", "kwai"):
            for sp in plats[p]:
                self.assertEqual(sp["w"], stamp.pgm_dims(sp["path"])[0])
        self.assertEqual(sorted(os.listdir(STAMP_TEMPLATES)),
                         sorted(os.path.basename(sp["path"]) for sp in specs))
        self.assertTrue(os.path.isdir(STAMP_TEMPLATES))


class SignalsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cat = stamp.load_catalog(os.path.join(REFS, "social_stamps.json"))

    def test_filename_hints_name_platforms(self):
        hits = stamp.filename_signals("snaptik_TikTok-Download.mp4", self.cat)
        self.assertTrue(any(p == "tiktok" for p, _ in hits))
        hits = stamp.filename_signals("IMG_20240101_120000.mp4", self.cat)
        self.assertEqual(hits, [])

    def test_metadata_only_is_likely(self):
        tier, plat, why, ev = stamp.decide({
            "pixel_hits": [], "corners": [], "end_card": False,
            "filename": [("tiktok", "snaptik")],
            "encoder": ["Lavf"], "app_res": True, "no_camera": True,
            "ocr_platform": None})
        self.assertEqual(tier, "likely")

    def test_no_camera_alone_never_lists(self):
        # #541: no-camera-tags is normal in a Takeout export and no longer
        # makes a video a candidate or a likely row.
        tier, plat, why, ev = stamp.decide({
            "pixel_hits": [], "corners": [], "end_card": False,
            "filename": [], "encoder": [], "app_res": False,
            "no_camera": True, "ocr_platform": None})
        self.assertEqual(tier, "none")

    def test_app_resolution_alone_never_lists(self):
        tier, plat, why, ev = stamp.decide({
            "pixel_hits": [], "corners": [], "end_card": False,
            "filename": [], "encoder": [], "app_res": True,
            "no_camera": True, "ocr_platform": None})
        self.assertEqual(tier, "none")

    def test_encoder_signal_lists_but_generic_lavf_does_not(self):
        tier, plat, why, ev = stamp.decide({
            "pixel_hits": [], "corners": [], "end_card": False,
            "filename": [], "encoder": ["ByteDance"], "app_res": False,
            "no_camera": True, "ocr_platform": None})
        self.assertEqual(tier, "likely")
        tier, plat, why, ev = stamp.decide({
            "pixel_hits": [], "corners": [], "end_card": False,
            "filename": [], "encoder": ["Lavf"], "app_res": False,
            "no_camera": True, "ocr_platform": None,
            "weak_encoder": ["Lavf"]})
        self.assertEqual(tier, "none")

    def test_editor_mark_never_confirmed(self):
        tier, plat, why, ev = stamp.decide({
            "pixel_hits": [0.5, 2.5], "corners": ["bottom-right", "bottom-right"],
            "end_card": False, "filename": [], "encoder": [], "app_res": False,
            "no_camera": True, "ocr_platform": None})
        self.assertEqual(tier, "likely")
        self.assertIn("editor", (why + " " + " ".join(ev)).lower())

    def test_editor_and_screen_recording_labels_never_confirm(self):
        classes = {"capcut": "editor_watermark",
                   "screen_recording": "screen_recording"}
        tier, plat, why, ev = stamp.decide({
            "pixel_hits": [], "corners": [], "end_card": False,
            "filename": [("capcut", "(?i)capcut")], "encoder": [],
            "app_res": False, "no_camera": True, "ocr_platform": None,
            "classes": classes})
        self.assertEqual((tier, plat), ("likely", "editor-mark"))
        tier, plat, why, ev = stamp.decide({
            "pixel_hits": [], "corners": [], "end_card": False,
            "filename": [("screen_recording", "(?i)screen[ _-]?record")],
            "encoder": [], "app_res": False, "no_camera": True,
            "ocr_platform": None, "classes": classes})
        self.assertEqual((tier, plat), ("likely", "screen-recording"))
        # even a perfect wordmark cannot turn an editor/screen label into confirmed
        wm = {"verdict": "confirmed", "best": 0.05, "second": 0.05,
              "cut": 0.5, "likely_cut": 0.58, "frames": 5,
              "frames_at_cut": 5, "hit_corners": ["top-left"] * 5,
              "status": "supported"}
        tier, plat, why, ev = stamp.decide({
            "wordmarks": {"tiktok": wm},
            "filename": [("screen_recording", "(?i)rpreplay")], "encoder": [],
            "app_res": False, "no_camera": True, "ocr_platform": None,
            "classes": classes})
        self.assertEqual((tier, plat), ("likely", "screen-recording"))

    def test_moving_stamp_confirms(self):
        tier, plat, why, ev = stamp.decide({
            "pixel_hits": [0.5, 2.5], "corners": ["top-left", "bottom-right"],
            "end_card": False, "filename": [("tiktok", "snaptik")],
            "encoder": [], "app_res": True, "no_camera": True,
            "ocr_platform": None,
            "verified_platforms": ["tiktok"]})
        self.assertEqual(tier, "confirmed")

    def test_persistent_stamp_with_platform_confirms(self):
        tier, plat, why, ev = stamp.decide({
            "pixel_hits": [0.5, 2.5], "corners": ["top-left", "top-left"],
            "end_card": False, "filename": [("tiktok", "snaptik")],
            "encoder": [], "app_res": True, "no_camera": True,
            "ocr_platform": None})
        self.assertEqual(tier, "confirmed")
        self.assertEqual(plat, "tiktok")


class OcrHandleTest(unittest.TestCase):
    """Issue #289: any @handle/e-mail in the OCR text named the first catalog
    platform with `@<user>` in its texts (usually tiktok), so a credit/caption
    on the author's own video confirmed. A bare handle is corroboration at
    most: without a literal platform token the match stays unknown and caps
    at likely. Fail-before: on the old code these confirm."""

    @classmethod
    def setUpClass(cls):
        cls.cat = stamp.load_catalog(os.path.join(REFS, "social_stamps.json"))

    def decide_for_ocr(self, text):
        sig = {"pixel_hits": [0.5, 2.5], "corners": ["top-left", "top-left"],
               "end_card": False, "filename": [], "encoder": [],
               "app_res": False, "no_camera": True,
               "ocr_platform": stamp.ocr_match(text, self.cat)}
        return stamp.decide(sig)

    def test_handle_alone_names_no_platform(self):
        self.assertIn(stamp.ocr_match("fala comigo @joao_123", self.cat),
                      (None, "unknown"))

    def test_email_names_no_platform(self):
        self.assertIn(stamp.ocr_match("contato foo@example.com", self.cat),
                      (None, "unknown"))

    def test_handle_with_persistent_pixel_is_likely(self):
        tier, plat, why, ev = self.decide_for_ocr("fala comigo @joao_123")
        self.assertEqual(tier, "likely")

    def test_email_with_persistent_pixel_is_likely(self):
        tier, plat, why, ev = self.decide_for_ocr("contato foo@example.com")
        self.assertEqual(tier, "likely")

    def test_literal_platform_token_still_names_it(self):
        self.assertEqual(stamp.ocr_match("TikTok @john", self.cat), "tiktok")


class VerifiedPlatformTest(unittest.TestCase):
    """Issue #289: catalog entries with `unverified` status confirmed, and a
    movement signature confirmed with platform `unknown`, although the catalog
    note and summary.txt promise a read-only audit before either can confirm.
    Fail-before: on the old code the likely-assertions below confirm."""

    @classmethod
    def setUpClass(cls):
        cls.cat = stamp.load_catalog(os.path.join(REFS, "social_stamps.json"))
        # Platforms the catalog marks supported (rule 4): derived here from the
        # catalog data with plain dict access, so this also runs on the old
        # code (which ignores the unknown `verified_platforms` sig key and
        # confirms - the fail-before behaviour).
        cls.verified = sorted(
            s["platform"] for s in cls.cat.get("stamps", [])
            if s.get("status") == "supported"
            and s.get("class") != "editor_watermark")

    def decide(self, **kw):
        sig = {"pixel_hits": [0.5, 2.5], "corners": ["top-left", "top-left"],
               "end_card": False, "filename": [], "encoder": [],
               "app_res": True, "no_camera": True, "ocr_platform": None,
               "verified_platforms": list(self.verified)}
        sig.update(kw)
        return stamp.decide(sig)

    def test_unverified_filename_platform_is_likely(self):
        tier, plat, why, ev = self.decide(filename=[("instagram_reels", "(?i)instagram")])
        self.assertEqual(tier, "likely")
        self.assertEqual(plat, "instagram_reels")  # still named for the reviewer

    def test_unverified_ocr_platform_is_likely(self):
        tier, plat, why, ev = self.decide(
            filename=[("instagram_reels", "(?i)instagram")],
            ocr_platform=stamp.ocr_match("Instagram @maria", self.cat))
        self.assertEqual(tier, "likely")

    def test_unverified_end_card_is_likely(self):
        tier, plat, why, ev = self.decide(
            filename=[("instagram_reels", "(?i)instagram")],
            pixel_hits=[], corners=[], end_card=True)
        self.assertEqual(tier, "likely")

    def test_verified_filename_platform_still_confirms(self):
        tier, plat, why, ev = self.decide(filename=[("tiktok", "snaptik")])
        self.assertEqual(tier, "confirmed")
        self.assertEqual(plat, "tiktok")

    def test_moving_verified_platform_confirms(self):
        tier, plat, why, ev = self.decide(
            filename=[("tiktok", "snaptik")],
            pixel_hits=[0.5, 2.5], corners=["top-left", "bottom-right"])
        self.assertEqual(tier, "confirmed")

    def test_moving_unknown_platform_is_likely(self):
        tier, plat, why, ev = self.decide(
            pixel_hits=[0.5, 2.5], corners=["top-left", "bottom-right"])
        self.assertEqual(tier, "likely")

    def test_capcut_editor_end_card_never_confirms(self):
        # Issue #327: CapCut is an editor watermark, not a network platform;
        # its template outro must never confirm a video the user edited.
        tier, plat, why, ev = self.decide(
            filename=[("capcut", "(?i)capcut")], end_card=True,
            pixel_hits=[], corners=[])
        self.assertEqual(tier, "likely")


class WordmarkDecisionTest(unittest.TestCase):
    """#542: wordmark verdicts from template scores (lower is better)."""

    @classmethod
    def setUpClass(cls):
        cls.cat = stamp.load_catalog(os.path.join(REFS, "social_stamps.json"))

    def raw(self, scores, corners=None):
        return {"tiktok": {"scores": scores, "times": [0, 1, 2, 3, 4],
                           "corners": corners or ["top-left"] * len(scores)}}

    def test_two_frames_at_cut_confirms(self):
        ev = stamp.evaluate_wordmarks(self.raw([0.10, 0.12, 0.70, 0.80, 0.90]), self.cat)
        self.assertEqual(ev["tiktok"]["verdict"], "confirmed")
        tier, plat, why, evidence = stamp.decide({
            "wordmarks": ev, "filename": [], "encoder": [], "app_res": False,
            "no_camera": True, "ocr_platform": None})
        self.assertEqual((tier, plat), ("confirmed", "tiktok"))
        self.assertTrue(any("wordmark:tiktok" in e for e in evidence))

    def test_one_lucky_frame_is_likely(self):
        ev = stamp.evaluate_wordmarks(self.raw([0.10, 0.75, 0.80, 0.85, 0.90]), self.cat)
        self.assertEqual(ev["tiktok"]["verdict"], "likely")
        tier, plat, why, evidence = stamp.decide({
            "wordmarks": ev, "filename": [], "encoder": [], "app_res": False,
            "no_camera": True, "ocr_platform": None})
        self.assertEqual(tier, "likely")
        self.assertTrue(any("single-frame" in e for e in evidence))

    def test_uncertain_band_is_likely_not_confirmed(self):
        # TikTok cut 0.46 / likely_cut 0.50: 0.47-0.50 is the uncertain band
        ev = stamp.evaluate_wordmarks(self.raw([0.47, 0.48, 0.49, 0.50, 0.51]), self.cat)
        self.assertEqual(ev["tiktok"]["verdict"], "likely")
        tier, plat, why, evidence = stamp.decide({
            "wordmarks": ev, "filename": [], "encoder": [], "app_res": False,
            "no_camera": True, "ocr_platform": None})
        self.assertEqual(tier, "likely")
        self.assertTrue(any("uncertain-band" in e for e in evidence))

    def test_above_likely_cut_is_not_listed(self):
        ev = stamp.evaluate_wordmarks(self.raw([0.51, 0.52, 0.53, 0.54, 0.55]), self.cat)
        self.assertEqual(ev["tiktok"]["verdict"], "none")
        tier, plat, why, evidence = stamp.decide({
            "wordmarks": ev, "filename": [], "encoder": [], "app_res": False,
            "no_camera": True, "ocr_platform": None})
        self.assertEqual(tier, "none")

    def kwai_raw(self, scores):
        return {"kwai": {"scores": scores, "times": [0, 1, 2, 3, 4],
                         "corners": ["bottom-right"] * 5}}

    def test_kwai_supported_with_cut(self):
        # Owner revalidation: Kwai is supported with cut 0.38 / likely 0.43.
        self.assertEqual(stamp.stamp_for(self.cat, "kwai")["status"], "supported")
        ev = stamp.evaluate_wordmarks(
            self.kwai_raw([0.20, 0.22, 0.70, 0.75, 0.80]), self.cat)
        self.assertEqual(ev["kwai"]["verdict"], "confirmed")
        self.assertEqual(ev["kwai"]["cut"], 0.38)
        self.assertEqual(ev["kwai"]["likely_cut"], 0.43)
        tier, plat, why, evidence = stamp.decide({
            "wordmarks": ev, "filename": [], "encoder": [], "app_res": False,
            "no_camera": True, "ocr_platform": None})
        self.assertEqual((tier, plat), ("confirmed", "kwai"))
        ev = stamp.evaluate_wordmarks(
            self.kwai_raw([0.39, 0.40, 0.70, 0.75, 0.80]), self.cat)
        self.assertEqual(ev["kwai"]["verdict"], "likely")
        ev = stamp.evaluate_wordmarks(
            self.kwai_raw([0.44, 0.45, 0.70, 0.75, 0.80]), self.cat)
        self.assertEqual(ev["kwai"]["verdict"], "none")

    def test_likee_is_name_only_never_listed(self):
        # No real samples (4 likely rows, 0 real in the new draw): Likee has
        # no templates and never confirms/lists from pixels.
        like = stamp.stamp_for(self.cat, "likee")
        self.assertEqual(like["status"], "name-only")
        self.assertNotIn("templates", like)
        raw = {"likee": {"scores": [0.10, 0.11, 0.12, 0.13, 0.14],
                         "times": [0, 1, 2, 3, 4],
                         "corners": ["top-left"] * 5}}
        self.assertEqual(stamp.evaluate_wordmarks(raw, self.cat), {})
        tier, plat, why, evidence = stamp.decide({
            "wordmarks": {}, "filename": [], "encoder": [], "app_res": False,
            "no_camera": True, "ocr_platform": None})
        self.assertEqual(tier, "none")

    def test_experimental_generic_still_likely_only(self):
        # The experimental code path stays covered for a future entry.
        cat = copy.deepcopy(self.cat)
        stamp.stamp_for(cat, "likee")["status"] = "experimental"
        raw = {"likee": {"scores": [0.10, 0.11, 0.12, 0.13, 0.14],
                         "times": [0, 1, 2, 3, 4],
                         "corners": ["top-left"] * 5}}
        ev = stamp.evaluate_wordmarks(raw, cat)
        self.assertEqual(ev["likee"]["verdict"], "likely")
        tier, plat, why, evidence = stamp.decide({
            "wordmarks": ev, "filename": [], "encoder": [], "app_res": False,
            "no_camera": True, "ocr_platform": None})
        self.assertEqual((tier, plat), ("likely", "likee"))
        self.assertIn("experimental", why)

    def test_corner_change_and_filename_are_shown(self):
        raw = self.raw([0.10, 0.11, 0.12, 0.13, 0.14],
                       ["top-left", "top-left", "bottom-right",
                        "bottom-right", "bottom-right"])
        ev = stamp.evaluate_wordmarks(raw, self.cat)
        tier, plat, why, evidence = stamp.decide({
            "wordmarks": ev, "filename": [("tiktok", "(?i)snaptik")],
            "encoder": [], "app_res": False, "no_camera": True,
            "ocr_platform": None})
        self.assertEqual((tier, plat), ("confirmed", "tiktok"))
        joined = "; ".join(evidence) + " " + why
        self.assertIn("corner-changes", joined)
        self.assertIn("filename-corroborates:tiktok", joined)
        self.assertIn("corroborated", joined)

    def test_templates_exist_and_find_rect_log_parser(self):
        # The ffmpeg find_rect log line shape the parser relies on.
        m = stamp._FIND_RECT_LINE.search(
            "[find_rect@tiktok_1_top_left @ 0x1234] Found at n=2 "
            "pts_time=1.250000 x=12 y=12 with score=0.123456")
        self.assertIsNotNone(m)
        self.assertEqual(m.group(1), "tiktok_1_top_left")
        self.assertEqual(m.group(2), "2")
        self.assertEqual(m.group(6), "0.123456")

    def test_find_rect_retries_crashed_ffmpeg(self):
        """ffmpeg 8.0.x can SIGSEGV in the many-branch find_rect graph."""
        if not have_tools() or not stamp.find_rect_available():
            self.skipTest("ffmpeg find_rect missing")
        cat = stamp.load_catalog(os.path.join(REFS, "social_stamps.json"))
        specs = [s for s in stamp.template_specs(cat)
                 if s["platform"] == "tiktok"][:1]
        calls = []

        class R(object):
            def __init__(self, rc, err=""):
                self.returncode = rc
                self.stdout = ""
                self.stderr = err

        def fake_run(cmd, **kw):
            calls.append(cmd)
            if len(calls) < 3:  # first two attempts crash like ffmpeg 8.0.1
                return R(-11, "segfault")
            lines = "".join(
                "[find_rect@%s @ 0x1] Found at n=0 pts_time=0.400000 "
                "x=12 y=12 with score=0.050000\n"
                % stamp._branch_name("tiktok", 0, c) for c in specs[0]["corners"])
            return R(0, lines)

        with mock.patch.object(stamp.subprocess, "run", side_effect=fake_run):
            raw = stamp.search_wordmarks("dummy.mp4", cat, 360, 640, 5, specs=specs)
        self.assertEqual(len(calls), 3)
        self.assertEqual(raw["tiktok"]["scores"][0], 0.05)

    def test_ci_ffmpeg_has_find_rect(self):
        """DoD: find_rect checked on the CI ffmpeg of Linux, macOS, Windows."""
        if not have_tools():
            self.skipTest("ffmpeg missing")
        if not (os.environ.get("CI") or os.environ.get("MEDIA_REQUIRE_FIND_RECT")):
            self.skipTest("set CI or MEDIA_REQUIRE_FIND_RECT=1 to require find_rect")
        self.assertTrue(stamp.find_rect_available(),
                        "CI ffmpeg lacks the GPL find_rect filter (required for "
                        "the social wordmark search on CI)")


class TriggerTextTest(unittest.TestCase):
    def test_description_fires_on_stamp_requests(self):
        # Issue #290: agent routing keys off the description - a request like
        # "tira os vídeos baixados do TikTok" must match it. Fail-before: the
        # pre-#290 description names WhatsApp/Google re-encodes but no
        # watermark/re-download wording, so none of these match.
        path = os.path.join(HERE, os.pardir, "skills", "media-dedup", "SKILL.md")
        with open(os.path.normpath(path), encoding="utf-8") as fh:
            text = fh.read()
        desc = text.split("description:", 1)[1].splitlines()[0].lower()
        for want in ("tiktok", "marca d", "selo", "download", "reels"):
            self.assertIn(want, desc, "description lacks trigger word %r" % want)


class ApplyUnreviewedTest(unittest.TestCase):
    """Issue #289: without --only, --apply moved every confirmed row with no
    reviewed labels. Now --apply refuses unreviewed rows: re-run with
    --only labels.csv, or pass --allow-unreviewed explicitly."""

    def setUp(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location(
            "social_apply_unrev",
            os.path.join(SCRIPTS, "social_apply.py"))
        self.mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.mod)
        self.tmp = tempfile.mkdtemp(prefix="social-apply-unrev-")
        self.src = os.path.join(self.tmp, "clip.mp4")
        with open(self.src, "wb") as fh:
            fh.write(b"2" * 65536)
        st = os.stat(self.src)
        import hashlib as _hl
        self.plan_path = os.path.join(self.tmp, "social_plan.json")
        with open(self.plan_path, "w", encoding="utf-8") as fh:
            json.dump({"version": 1, "roots": [self.tmp], "files": [{
                "path": self.src, "size": st.st_size,
                "mtime_ns": st.st_mtime_ns,
                "sha256": _hl.sha256(b"2" * 65536).hexdigest(),
                "tier": "confirmed", "platform": "tiktok",
                "action": "quarantine", "reason": "r", "evidence": "e",
                "sidecars": []}]}, fh)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_apply_without_only_refuses_unreviewed(self):
        rc = self.mod.main([self.plan_path, "--action", "quarantine", "--quarantine",
                            os.path.join(self.tmp, "q"),
                            "--journal", os.path.join(self.tmp, "j.jsonl"),
                            "--apply"])
        self.assertEqual(rc, 1)
        self.assertTrue(os.path.isfile(self.src))  # nothing moved

    def test_allow_unreviewed_moves_confirmed(self):
        rc = self.mod.main([self.plan_path, "--action", "quarantine", "--quarantine",
                            os.path.join(self.tmp, "q"),
                            "--journal", os.path.join(self.tmp, "j.jsonl"),
                            "--apply", "--allow-unreviewed"])
        self.assertEqual(rc, 0)
        self.assertFalse(os.path.exists(self.src))
        self.assertTrue(os.path.isfile(
            os.path.join(self.tmp, "q", "clip.mp4")))


class ApplyPlaceholderTest(unittest.TestCase):
    """Issue #289 (P1): social_apply hashed before checking for cloud
    placeholders (evicted between scan and apply), triggering the download.
    Fail-before: on the old code the source is hashed (no refusal) and the
    evicted sidecar is hashed instead of refusing the whole unit."""

    def load_mod(self, name):
        import importlib.util
        spec = importlib.util.spec_from_file_location(
            name, os.path.join(SCRIPTS, "social_apply.py"))
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod

    def test_evicted_source_refused_without_hash(self):
        mod = self.load_mod("social_apply_ph_src")
        tmp = tempfile.mkdtemp(prefix="social-apply-ph-")
        try:
            src = os.path.join(tmp, "clip.mp4")
            data = b"1" * 65536
            with open(src, "wb") as fh:
                fh.write(data)
            st = os.stat(src)
            import hashlib as _hl
            real_is_ph, real_sha = mod.ml.is_placeholder, mod.ap.sha256
            hashed = []
            mod.ml.is_placeholder = lambda p, st=None: True
            mod.ap.sha256 = lambda p: (hashed.append(p), real_sha(p))[1]
            try:
                why = mod.stale_reason(src, st.st_size, st.st_mtime_ns,
                                       _hl.sha256(data).hexdigest())
            finally:
                mod.ml.is_placeholder = real_is_ph
                mod.ap.sha256 = real_sha
            self.assertIsNotNone(why)
            self.assertIn("placeholder", why.lower())
            self.assertEqual(hashed, [])
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_evicted_sidecar_refuses_whole_without_hash(self):
        mod = self.load_mod("social_apply_ph_side")
        tmp = tempfile.mkdtemp(prefix="social-apply-phside-")
        try:
            src = os.path.join(tmp, "clip.mp4")
            with open(src, "wb") as fh:
                fh.write(b"3" * 65536)
            xmp = src + ".xmp"
            with open(xmp, "w") as fh:
                fh.write("<xmp/>")
            st = os.stat(src)
            import hashlib as _hl
            plan = {"version": 1, "roots": [tmp], "files": [{
                "path": src, "size": st.st_size, "mtime_ns": st.st_mtime_ns,
                "sha256": _hl.sha256(b"3" * 65536).hexdigest(),
                "tier": "confirmed", "platform": "tiktok", "action": "quarantine",
                "reason": "r", "evidence": "e", "sidecars": [sidecar_meta(xmp)]}]}
            plan_path = os.path.join(tmp, "social_plan.json")
            with open(plan_path, "w", encoding="utf-8") as fh:
                json.dump(plan, fh)
            labels = os.path.join(tmp, "labels.csv")
            with open(labels, "w", newline="", encoding="utf-8") as fh:
                w = csv.writer(fh)
                w.writerow(["path", "label"])
                w.writerow([src, "approve"])
            real_is_ph, real_sha = mod.ml.is_placeholder, mod.ap.sha256
            hashed = []
            mod.ml.is_placeholder = (
                lambda p, st=None: os.path.abspath(p) == os.path.abspath(xmp))
            mod.ap.sha256 = lambda p: (hashed.append(p), real_sha(p))[1]
            try:
                rc = mod.main([plan_path, "--only", labels, "--action", "quarantine",
                               "--quarantine", os.path.join(tmp, "q"),
                               "--journal", os.path.join(tmp, "j.jsonl"),
                               "--apply"])
            finally:
                mod.ml.is_placeholder = real_is_ph
                mod.ap.sha256 = real_sha
            self.assertEqual(rc, 3)
            self.assertTrue(os.path.isfile(src))  # nothing of the unit moved
            self.assertTrue(os.path.isfile(xmp))
            self.assertNotIn(os.path.abspath(xmp), [os.path.abspath(p) for p in hashed])
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


class SiblingSkipTest(unittest.TestCase):
    """Behavioural replacement for the old string-grep (#289: grepping
    "_social_stamp" in scan.py sources proves nothing about behaviour).
    Every sibling scan's walk() never yields files under the social-stamp
    quarantine dir, on any OS (plain files only: no symlinks)."""

    SKILLS = ("media-dedup", "media-organize", "media-sensitive",
              "media-convert")

    @classmethod
    def setUpClass(cls):
        import importlib.util
        cls.tmp = tempfile.mkdtemp(prefix="social-sibskip-")
        cls.lib = os.path.join(cls.tmp, "lib")
        os.makedirs(os.path.join(cls.lib, "_social_stamp"))
        for name in ("keep.mp4", os.path.join("_social_stamp", "q.mp4")):
            with open(os.path.join(cls.lib, name), "wb") as fh:
                fh.write(b"0" * 4096)
        plugins = os.path.normpath(os.path.join(HERE, os.pardir, os.pardir))
        cls.mods = {}
        for skill in cls.SKILLS:
            path = os.path.join(plugins, skill, "skills", skill,
                                "scripts", "scan.py")
            modname = "sibskip_%s_scan" % skill.replace("-", "_")
            spec = importlib.util.spec_from_file_location(modname, path)
            mod = importlib.util.module_from_spec(spec)
            sys.modules[modname] = mod
            spec.loader.exec_module(mod)
            cls.mods[skill] = mod

    @classmethod
    def tearDownClass(cls):
        for name in [n for n in sys.modules if n.startswith("sibskip_")]:
            del sys.modules[name]
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def listed_paths(self, skill):
        mod = self.mods[skill]
        if skill == "media-dedup":
            files, _skipped = mod.walk([self.lib])
            return [p for _root, p, _sz, _mt in files]
        if skill == "media-organize":
            return [p for _root, p in mod.walk([self.lib])]
        if skill == "media-sensitive":
            skipped = []
            return [p for _root, p in mod.walk([self.lib], skipped)]
        if skill == "media-convert":
            return [p for (_i, _r, _k, p)
                    in mod.walk([self.lib], "media-convert-backup")]
        raise AssertionError(skill)

    def test_quarantine_dir_skipped_everywhere(self):
        for skill in self.SKILLS:
            with self.subTest(skill=skill):
                got = self.listed_paths(skill)
                self.assertTrue(any(p.endswith("keep.mp4") for p in got),
                                "%s walk listed nothing" % skill)
                bad = [p for p in got if "_social_stamp" in p.split(os.sep)]
                self.assertEqual(bad, [])


def _can_symlink():
    """Whether this machine lets us create symlinks (Windows needs dev mode)."""
    try:
        with tempfile.TemporaryDirectory(prefix="symlink-probe-") as d:
            src = os.path.join(d, "s")
            with open(src, "w") as fh:
                fh.write("x")
            os.symlink(src, os.path.join(d, "l"))
        return True
    except OSError:
        return False


HAVE_SYMLINK = _can_symlink()


class WalkGuardsTest(unittest.TestCase):
    @unittest.skipUnless(HAVE_SYMLINK, "needs symlink privilege")
    def test_walk_guards(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location(
            "social_scan", os.path.join(SCRIPTS, "social_scan.py"))
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        tmp = tempfile.mkdtemp(prefix="social-walk-")

        def blob(path, size=8192):
            with open(path, "w") as fh:
                fh.write("x" * size)

        try:
            lib = os.path.join(tmp, "lib")
            os.makedirs(os.path.join(lib, "_social_stamp"))
            blob(os.path.join(lib, "plain.mp4"))
            blob(os.path.join(lib, "_social_stamp", "old.mp4"))  # default dir: silent skip
            os.makedirs(os.path.join(lib, "custom_q"))
            blob(os.path.join(lib, "custom_q", "old2.mp4"))  # custom dir: recorded once
            os.makedirs(os.path.join(lib, "Lib.photoslibrary"))
            blob(os.path.join(lib, "Lib.photoslibrary", "a.mp4"))
            os.makedirs(os.path.join(tmp, "real"))
            blob(os.path.join(tmp, "real", "v.mp4"))
            os.symlink(os.path.join(tmp, "real"), os.path.join(lib, "linked"))
            os.makedirs(os.path.join(tmp, "ref"))
            blob(os.path.join(tmp, "ref", "r.mp4"))
            got = list(mod.walk_videos([lib], os.path.join(lib, "custom_q"), 0,
                                       [os.path.join(tmp, "ref")]))
            by_base = {}
            for p, r in got:
                by_base.setdefault(os.path.basename(p), []).append(r)
            self.assertEqual(by_base.get("plain.mp4"), [None])
            self.assertNotIn("old.mp4", by_base)  # default quarantine: silent skip
            self.assertTrue(any("inside --quarantine" in (r or "")
                                for r in by_base.get("custom_q", [])))
            self.assertNotIn("old2.mp4", by_base)  # pruned with its dir
            self.assertTrue(any("Photos library" in (r or "")
                                for r in by_base.get("Lib.photoslibrary", [])))
            self.assertNotIn("a.mp4", by_base)
            self.assertTrue(any("symlink" in (r or "").lower()
                                for r in by_base.get("linked", [])))
            self.assertNotIn("v.mp4", by_base)  # behind the pruned symlink
            got2 = list(mod.walk_videos([os.path.join(tmp, "ref")], None, 0,
                                        [os.path.join(tmp, "ref")]))
            self.assertTrue(got2, "reference walk must report, not vanish")
            self.assertTrue(all(r is not None for _, r in got2),
                            "reference files are reported, never listed: %r" % got2)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


class SocialWalkLinkPolicyTest(unittest.TestCase):
    """DEDUP-SOCIAL-WALK-JUNCTION (#481): social_scan.walk_videos follows the
    shared medialib link policy: Windows junctions/mount points are pruned
    (root and subfolder), and a directory alias/loop is visited once."""

    IO_REPARSE_TAG_MOUNT_POINT = 0xA0000003

    class FakeStat:
        def __init__(self, **kw):
            self.__dict__.update(kw)

    def fake_lstat_for(self, target, fake):
        from unittest import mock
        target = os.path.normcase(os.path.abspath(target))
        real = os.lstat

        def fake_lstat(path, *a, **k):
            try:
                key = os.path.normcase(os.path.abspath(os.fspath(path)))
            except TypeError:
                key = None
            if key == target:
                return fake
            return real(path, *a, **k)

        return mock.patch.object(os, "lstat", side_effect=fake_lstat)

    def load_mod(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location(
            "social_scan_links", os.path.join(SCRIPTS, "social_scan.py"))
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod

    def blob(self, path, size=8192):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as fh:
            fh.write("x" * size)

    def test_fake_junction_root_not_descended(self):
        mod = self.load_mod()
        tmp = tempfile.mkdtemp(prefix="social-jroot-")
        try:
            lib = os.path.join(tmp, "lib")
            self.blob(os.path.join(lib, "clip.mp4"))
            fake = self.FakeStat(st_mode=0o040755, st_reparse_tag=self.IO_REPARSE_TAG_MOUNT_POINT,
                                 st_dev=1, st_ino=2, st_nlink=1, st_size=0, st_mtime=0)
            with self.fake_lstat_for(lib, fake):
                got = list(mod.walk_videos([lib], None, 0))
            self.assertFalse(any(r is None for _p, r in got),
                             "junction root was descended into: %r" % got)
            self.assertTrue(any(p == lib and "junction" in (r or "").lower()
                                for p, r in got),
                            "junction root must be reported: %r" % got)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_fake_junction_subfolder_pruned_and_reported(self):
        mod = self.load_mod()
        tmp = tempfile.mkdtemp(prefix="social-jsub-")
        try:
            lib = os.path.join(tmp, "lib")
            self.blob(os.path.join(lib, "ok.mp4"))
            junc = os.path.join(lib, "junc")
            self.blob(os.path.join(junc, "hidden.mp4"))
            fake = self.FakeStat(st_mode=0o040755, st_reparse_tag=self.IO_REPARSE_TAG_MOUNT_POINT,
                                 st_dev=1, st_ino=2, st_nlink=1, st_size=0, st_mtime=0)
            with self.fake_lstat_for(junc, fake):
                got = list(mod.walk_videos([lib], None, 0))
            self.assertEqual([os.path.basename(p) for p, r in got if r is None], ["ok.mp4"])
            self.assertFalse(any("hidden.mp4" in p for p, _r in got),
                             "file behind junction was listed: %r" % got)
            self.assertTrue(any(p == junc and "junction" in (r or "").lower()
                                for p, r in got),
                            "junction folder must be reported: %r" % got)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_fake_directory_identity_loop_visited_once(self):
        mod = self.load_mod()
        tmp = tempfile.mkdtemp(prefix="social-loop-")
        try:
            lib = os.path.join(tmp, "lib")
            loop = os.path.join(lib, "loop")
            self.blob(os.path.join(lib, "ok.mp4"))
            self.blob(os.path.join(loop, "dup.mp4"))
            real = os.lstat(lib)
            fake = self.FakeStat(st_mode=0o040755, st_reparse_tag=0,
                                 st_dev=real.st_dev, st_ino=real.st_ino, st_nlink=1,
                                 st_size=0, st_mtime=0)
            with self.fake_lstat_for(loop, fake):
                got = list(mod.walk_videos([lib], None, 0))
            listed = [os.path.basename(p) for p, r in got if r is None]
            self.assertEqual(listed, ["ok.mp4"], "loop/alias duplicated videos: %r" % got)
            self.assertTrue(any(p == loop and "loop or alias" in (r or "").lower()
                                for p, r in got),
                            "loop/alias directory must be reported: %r" % got)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


class SocialWalkMinAgeTest(unittest.TestCase):
    """MATRIX-378: min_age_s <= 0 disables the age gate even when a file's
    mtime is ahead of the clock (Windows mtime/time() skew made a fresh
    min_age_s=0 walk report 'still syncing'). Positive ages still gate."""

    def load_mod(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location(
            "social_scan_min_age", os.path.join(SCRIPTS, "social_scan.py"))
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod

    def blob(self, path, size=8192):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as fh:
            fh.write("x" * size)

    def test_zero_min_age_ignores_future_mtime(self):
        mod = self.load_mod()
        tmp = tempfile.mkdtemp(prefix="social-minage-")
        try:
            lib = os.path.join(tmp, "lib")
            path = os.path.join(lib, "ok.mp4")
            self.blob(path)
            future = time.time() + 3600
            os.utime(path, (future, future))
            got = list(mod.walk_videos([lib], None, 0))
            listed = [os.path.basename(p) for p, r in got if r is None]
            self.assertEqual(listed, ["ok.mp4"],
                             "min_age_s=0 must ignore mtime: %r" % got)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_positive_min_age_still_gates_future_and_young_files(self):
        mod = self.load_mod()
        tmp = tempfile.mkdtemp(prefix="social-minage-pos-")
        try:
            lib = os.path.join(tmp, "lib")
            future = os.path.join(lib, "future.mp4")
            young = os.path.join(lib, "young.mp4")
            old = os.path.join(lib, "old.mp4")
            for path in (future, young, old):
                self.blob(path)
            now = time.time()
            os.utime(future, (now + 3600, now + 3600))
            os.utime(young, (now - 30, now - 30))
            os.utime(old, (now - 7200, now - 7200))
            got = list(mod.walk_videos([lib], None, 60))
            by_base = {os.path.basename(p): r for p, r in got}
            self.assertIsNone(by_base.get("old.mp4"),
                              "aged video must be listed: %r" % got)
            self.assertIn("still syncing", by_base.get("young.mp4") or "",
                          "young video must be gated: %r" % got)
            self.assertIn("still syncing", by_base.get("future.mp4") or "",
                          "future mtime at positive min_age must be gated: %r" % got)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


@unittest.skipUnless(sys.platform == "win32", "native Windows junction cases")
class SocialWindowsJunctionTest(unittest.TestCase):
    def mklink_junction(self, link, target):
        os.makedirs(os.path.dirname(link), exist_ok=True)
        r = subprocess.run('cmd /c mklink /J "%s" "%s"' % (link, target),
                           capture_output=True, text=True)
        if r.returncode != 0:
            self.skipTest("mklink /J unavailable: %s" % (r.stderr or r.stdout).strip()[-120:])

    def blob(self, path, size=8192):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as fh:
            fh.write("x" * size)

    def test_native_junction_root_sub_and_loop(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location(
            "social_scan_wj", os.path.join(SCRIPTS, "social_scan.py"))
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        tmp = tempfile.mkdtemp(prefix="social-wj-")
        try:
            lib = os.path.join(tmp, "lib")
            self.blob(os.path.join(lib, "ok.mp4"))
            alias = os.path.join(tmp, "alias-root")
            self.mklink_junction(alias, lib)
            got = list(mod.walk_videos([alias], None, 0))
            self.assertFalse(any(r is None for _p, r in got),
                             "native junction root was descended into: %r" % got)
            self.assertTrue(any("junction" in (r or "").lower() for _p, r in got))
            sub = os.path.join(lib, "sub")
            self.blob(os.path.join(sub, "nested.mp4"))
            loop = os.path.join(lib, "loop")
            self.mklink_junction(loop, lib)
            got2 = list(mod.walk_videos([lib], None, 0))
            listed = [p for p, r in got2 if r is None]
            # A real subfolder is walked once; the loop junction is pruned,
            # so only the two real files show up (no repeats through loop).
            self.assertEqual(sorted(os.path.basename(p) for p in listed),
                             ["nested.mp4", "ok.mp4"],
                             "junction sub/loop leaked videos: %r" % got2)
            self.assertTrue(any(p == loop and "junction" in (r or "").lower()
                                for p, r in got2))
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


class ApplyGuardsTest(unittest.TestCase):
    def test_vanished_sidecar_refuses_whole(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location(
            "social_apply", os.path.join(SCRIPTS, "social_apply.py"))
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        tmp = tempfile.mkdtemp(prefix="social-apply-")
        try:
            src = os.path.join(tmp, "clip.mp4")
            with open(src, "wb") as fh:
                fh.write(b"0" * 65536)
            xmp = src + ".xmp"
            with open(xmp, "w") as fh:
                fh.write("<xmp/>")
            st = os.stat(src)
            import hashlib as _hl
            plan = {"version": 1, "roots": [tmp], "files": [{
                "path": src, "size": st.st_size, "mtime_ns": st.st_mtime_ns,
                "sha256": _hl.sha256(b"0" * 65536).hexdigest(),
                "tier": "confirmed", "platform": "tiktok", "action": "quarantine",
                "reason": "r", "evidence": "e", "sidecars": [sidecar_meta(xmp)]}]}
            plan_path = os.path.join(tmp, "social_plan.json")
            with open(plan_path, "w", encoding="utf-8") as fh:
                json.dump(plan, fh)
            os.unlink(xmp)  # sidecar vanishes after the scan
            rc = mod.main([plan_path, "--action", "quarantine", "--quarantine",
                           os.path.join(tmp, "q"),
                           "--journal", os.path.join(tmp, "journal.jsonl"),
                           "--apply", "--allow-unreviewed"])
            self.assertEqual(rc, 3)
            self.assertTrue(os.path.isfile(src))  # nothing of the unit moved
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


@unittest.skipUnless(have_tools(), "ffmpeg/ffprobe missing")
class EndToEndTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="social-stamp-")
        os.environ["HOME"] = cls.tmp
        os.environ["XDG_CACHE_HOME"] = os.path.join(cls.tmp, "cache")
        cls.lib = os.path.join(cls.tmp, "lib")
        os.makedirs(cls.lib)
        W, H = 360, 640
        base = os.path.join(cls.tmp, "base.mp4")
        plasma_base(base, size="%dx%d" % (W, H), dur=5)
        tw, th = template_dims("tiktok_58.pgm")
        # fixed wordmark top-left, downloader filename -> confirmed tiktok
        burn_word(os.path.join(cls.lib, "snaptik_funny.mp4"), base,
                  [("tiktok_58.pgm", 12, 12, 0, 5, 1.0)])
        # moving wordmark: top-left first half, bottom-right second half ->
        # confirmed tiktok from the pixels (corner-changes shown)
        br_x, br_y = W - tw - 12, H - th - 12
        burn_word(os.path.join(cls.lib, "clip_moving.mp4"), base,
                  [("tiktok_58.pgm", 12, 12, 0, 2.5, 1.0),
                   ("tiktok_58.pgm", br_x, br_y, 2.5, 5, 1.0)])
        # Kwai wordmark, neutral filename -> confirmed kwai from the pixels
        kw, kh = template_dims("kwai_58.pgm")
        burn_word(os.path.join(cls.lib, "clip_alpha.mp4"), base,
                  [("kwai_58.pgm", 12, 12, 0, 5, 1.0)])
        # dark end-card with centered block, capcut-ish filename -> editor label
        black = os.path.join(cls.tmp, "black.mp4")
        ff("-f", "lavfi", "-i", "color=black:size=%dx%d:duration=2:rate=25" % (W, H),
           "-pix_fmt", "yuv420p", "-c:v", "mpeg4", "-q:v", "5", black)
        blk_ov = os.path.join(cls.tmp, "blk.ppm")
        blank_ppm(blk_ov, 140, 40, box=(0, 0, 140, 40))
        first = os.path.join(cls.tmp, "first.mp4")
        ff("-i", base, "-t", "3", "-pix_fmt", "yuv420p",
           "-c:v", "mpeg4", "-q:v", "5", first)
        end = os.path.join(cls.tmp, "end.mp4")
        burn(end, black, [(blk_ov, 110, 300, 0, 2)])
        ff("-i", first, "-i", end, "-filter_complex", "[0:v][1:v]concat=n=2:v=1:a=0",
           "-pix_fmt", "yuv420p", "-c:v", "mpeg4", "-q:v", "5",
           os.path.join(cls.lib, "capcut_template_export.mp4"))
        # clean video, downloader filename only (metadata-level signal)
        ff("-i", base, "-pix_fmt", "yuv420p", "-c:v", "mpeg4", "-q:v", "5",
           os.path.join(cls.lib, "ssstik_clean.mp4"))
        # editor mark with a downloader-editor filename -> editor-mark, likely
        ed = os.path.join(cls.lib, "capcut_my_edit.mp4")
        small = os.path.join(cls.tmp, "small.ppm")
        blank_ppm(small, 90, 18, box=(0, 0, 90, 18))
        burn(ed, base, [(small, 258, 612, 0, 5)])
        if shutil.which("exiftool"):
            r = run(["exiftool", "-overwrite_original", "-q", "-q",
                     "-Make=TestCamera", "-Model=TestCam 1", ed], env=test_env())
            assert r.returncode == 0, "exiftool fixture write failed: %s" % r.stderr[-500:]
        # screen recording of a story: separate label, never confirmed
        burn(os.path.join(cls.lib, "Screen_Recording_story.mp4"), base, [])
        # camera original: camera tags, neutral name, no downloader encoder tag
        cam = os.path.join(cls.lib, "MVI_1234.mp4")
        ff("-f", "lavfi", "-i",
           "gradients=s=640x480:c0=0x404040:c1=0x808080:d=3:r=25",
           "-pix_fmt", "yuv420p", "-c:v", "mpeg4", "-q:v", "5",
           "-fflags", "+bitexact", "-flags", "+bitexact", cam)
        if shutil.which("exiftool"):
            r = run(["exiftool", "-overwrite_original", "-q", "-q",
                     "-Make=TestCamera", "-Model=TestCam 1", cam], env=test_env())
            assert r.returncode == 0, "exiftool fixture write failed: %s" % r.stderr[-500:]
        # plain video: no camera tags, no stamp, no independent signal (#541)
        neutral_base(os.path.join(cls.lib, "plain_no_tags.mp4"),
                     size="%dx%d" % (W, H), dur=3)
        cls.out = os.path.join(cls.tmp, "plan")
        r = run([sys.executable, "-I", os.path.join(SCRIPTS, "social_scan.py"),
                 cls.lib, "--out", cls.out, "--min-age", "0", "--ocr", "off"],
                env=test_env())
        assert r.returncode == 0, "social_scan failed:\n%s\n%s" % (r.stdout, r.stderr[-3000:])
        with open(os.path.join(cls.out, "social_review.csv"), newline="",
                  encoding="utf-8") as fh:
            rows = list(csv.DictReader(fh))
        cls.rows = {os.path.basename(r["path"]): r for r in rows}
        with open(os.path.join(cls.out, "social_plan.json"), encoding="utf-8") as fh:
            cls.plan = json.load(fh)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def test_tiers(self):
        self.assertEqual(self.rows["snaptik_funny.mp4"]["tier"], "confirmed")
        self.assertEqual(self.rows["snaptik_funny.mp4"]["group"], "tiktok")
        # moving TikTok wordmark: confirmed with the right network (#542)
        self.assertEqual(self.rows["clip_moving.mp4"]["tier"], "confirmed")
        self.assertEqual(self.rows["clip_moving.mp4"]["group"], "tiktok")
        self.assertIn("corner-changes", self.rows["clip_moving.mp4"]["evidence"])
        # Kwai wordmark on a neutral filename: supported -> confirmed kwai
        self.assertIn("clip_alpha.mp4", self.rows)
        self.assertEqual(self.rows["clip_alpha.mp4"]["tier"], "confirmed")
        self.assertEqual(self.rows["clip_alpha.mp4"]["group"], "kwai")
        self.assertEqual(self.rows["capcut_template_export.mp4"]["tier"], "likely")
        self.assertEqual(self.rows["capcut_template_export.mp4"]["group"], "editor-mark")
        self.assertEqual(self.rows["ssstik_clean.mp4"]["tier"], "likely")
        self.assertEqual(self.rows["capcut_my_edit.mp4"]["tier"], "likely")
        self.assertEqual(self.rows["capcut_my_edit.mp4"]["group"], "editor-mark")
        self.assertEqual(self.rows["Screen_Recording_story.mp4"]["tier"], "likely")
        self.assertEqual(self.rows["Screen_Recording_story.mp4"]["group"],
                         "screen-recording")
        self.assertNotIn("MVI_1234.mp4", self.rows)
        self.assertNotIn("plain_no_tags.mp4", self.rows)
        # #541: the no-tags-only neutral clip is reported as left out, not hidden
        self.assertGreaterEqual(self.plan["stats"]["left_out_no_camera_only"], 1)

    def test_summary_per_network_and_supported(self):
        with open(os.path.join(self.out, "summary.txt"), encoding="utf-8") as fh:
            summary = fh.read()
        self.assertIn("per network", summary)
        self.assertIn("tiktok 3", summary)
        self.assertIn("kwai 1", summary)
        self.assertIn("supported      : kwai, tiktok", summary)
        self.assertIn("experimental   : (none)", summary)
        self.assertIn("name-only", summary)
        self.assertIn("left out", summary)

    def test_review_protocol_columns(self):
        with open(os.path.join(self.out, "social_review.csv"), newline="",
                  encoding="utf-8") as fh:
            header = next(csv.reader(fh))
        self.assertEqual(header[:2], ["path", "label"])
        for col in ("group", "tier", "action", "reason", "evidence"):
            self.assertIn(col, header)
        sys.path.insert(0, os.path.normpath(os.path.join(HERE, os.pardir, os.pardir, "shared")))
        import review_ui
        self.assertEqual(review_ui.detect_profile(header), "dedup")

    def test_apply_quarantine_and_undo(self):
        plan = os.path.join(self.out, "social_plan.json")
        labels = os.path.join(self.out, "labels.csv")
        with open(os.path.join(self.out, "social_review.csv"), newline="",
                  encoding="utf-8") as fh:
            header = next(csv.reader(fh))
            review = [dict(zip(header, r)) for r in csv.reader(fh)]
        with open(labels, "w", newline="", encoding="utf-8") as fh:
            w = csv.writer(fh)
            w.writerow(header)
            for r in review:
                if r["tier"] == "confirmed":
                    r["label"] = "approve"
                else:
                    r["label"] = "reject"
                w.writerow([r.get(c, "") for c in header])
        q = os.path.join(self.tmp, "q")
        r = run([sys.executable, "-I", os.path.join(SCRIPTS, "social_apply.py"),
                 plan, "--only", labels, "--action", "quarantine", "--quarantine", q, "--apply"])
        self.assertEqual(r.returncode, 0, "apply failed:\n%s\n%s" % (r.stdout, r.stderr[-2000:]))
        self.assertFalse(os.path.exists(os.path.join(self.lib, "snaptik_funny.mp4")))
        self.assertTrue(os.path.isfile(os.path.join(q, "snaptik_funny.mp4")))
        self.assertTrue(os.path.exists(os.path.join(self.lib, "ssstik_clean.mp4")))
        # idempotent re-run
        r = run([sys.executable, "-I", os.path.join(SCRIPTS, "social_apply.py"),
                 plan, "--only", labels, "--action", "quarantine", "--quarantine", q, "--apply"])
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        # undo restores
        r = run([sys.executable, "-I", os.path.join(SCRIPTS, "social_undo.py"),
                 os.path.join(self.out, "journal.jsonl")])
        self.assertEqual(r.returncode, 0, "undo failed:\n%s\n%s" % (r.stdout, r.stderr[-2000:]))
        self.assertTrue(os.path.isfile(os.path.join(self.lib, "snaptik_funny.mp4")))

    def test_stale_plan_refused(self):
        plan = os.path.join(self.out, "social_plan.json")
        labels = os.path.join(self.out, "labels2.csv")
        with open(os.path.join(self.out, "social_review.csv"), newline="",
                  encoding="utf-8") as fh:
            header = next(csv.reader(fh))
            review = [dict(zip(header, r)) for r in csv.reader(fh)]
        with open(labels, "w", newline="", encoding="utf-8") as fh:
            w = csv.writer(fh)
            w.writerow(header)
            for r in review:
                r["label"] = "approve" if r["tier"] == "confirmed" else "reject"
                w.writerow([r.get(c, "") for c in header])
        victim = os.path.join(self.lib, "snaptik_funny.mp4")
        with open(victim, "ab") as fh:
            fh.write(b"\x00" * 64)
        q = os.path.join(self.tmp, "q2")
        r = run([sys.executable, "-I", os.path.join(SCRIPTS, "social_apply.py"),
                 plan, "--only", labels, "--action", "quarantine", "--quarantine", q, "--apply"])
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("stale", (r.stdout + r.stderr).lower())


@unittest.skipUnless(have_tools(), "ffmpeg/ffprobe missing")
class WordmarkDoDTest(unittest.TestCase):
    """#542 DoD: synthetic wordmarks (both corners, moving, bright/dark/busy,
    semi-transparent, small/large) confirm the right network; captions,
    signs, other words, @handle only and plain no-tags clips stay unlisted."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="social-dod-")
        old_home, old_xdg = os.environ.get("HOME"), os.environ.get("XDG_CACHE_HOME")
        os.environ["HOME"] = cls.tmp
        os.environ["XDG_CACHE_HOME"] = os.path.join(cls.tmp, "cache")
        cls.lib = os.path.join(cls.tmp, "lib")
        os.makedirs(cls.lib)
        W, H = 360, 640
        busy = os.path.join(cls.tmp, "busy.mp4")
        plasma_base(busy, size="%dx%d" % (W, H), dur=5)
        dark = os.path.join(cls.tmp, "dark.mp4")
        ff("-f", "lavfi", "-i",
           "gradients=s=%dx%d:c0=0x101010:c1=0x383838:d=5:r=25" % (W, H),
           "-pix_fmt", "yuv420p", "-c:v", "mpeg4", "-q:v", "5", dark)
        bright = os.path.join(cls.tmp, "bright.mp4")
        ff("-f", "lavfi", "-i",
           "gradients=s=%dx%d:c0=0x909090:c1=0xb8b8b8:d=5:r=25" % (W, H),
           "-pix_fmt", "yuv420p", "-c:v", "mpeg4", "-q:v", "5", bright)
        tw, th = template_dims("tiktok_58.pgm")
        kw, kh = template_dims("kwai_58.pgm")
        brx, bry = W - tw - 12, H - th - 12
        burn_word(os.path.join(cls.lib, "tl_busy.mp4"), busy,
                  [("tiktok_58.pgm", 12, 12, 0, 5, 1.0)])
        burn_word(os.path.join(cls.lib, "br_busy.mp4"), busy,
                  [("tiktok_58.pgm", brx, bry, 0, 5, 1.0)])
        burn_word(os.path.join(cls.lib, "tl_bright.mp4"), bright,
                  [("tiktok_58.pgm", 12, 12, 0, 5, 1.0)])
        burn_word(os.path.join(cls.lib, "tl_dark.mp4"), dark,
                  [("tiktok_58.pgm", 12, 12, 0, 5, 1.0)])
        burn_word(os.path.join(cls.lib, "semi_busy.mp4"), busy,
                  [("tiktok_58.pgm", 12, 12, 0, 5, 0.55)])
        burn_word(os.path.join(cls.lib, "small_busy.mp4"), busy,
                  [("tiktok_32.pgm", 12, 12, 0, 5, 1.0)])
        burn_word(os.path.join(cls.lib, "large_busy.mp4"), busy,
                  [("tiktok_86.pgm", 12, 12, 0, 5, 1.0)])
        burn_word(os.path.join(cls.lib, "moving_busy.mp4"), busy,
                  [("tiktok_58.pgm", 12, 12, 0, 2.5, 1.0),
                   ("tiktok_58.pgm", brx, bry, 2.5, 5, 1.0)])
        burn_word(os.path.join(cls.lib, "clip_gamma.mp4"), dark,
                  [("kwai_58.pgm", 12, 12, 0, 5, 1.0)])
        # Kwai white word on yellow, bottom-right (min(R,G,B) keeps white
        # visible on yellow; corner added from the real sample)
        yellow = os.path.join(cls.tmp, "yellow.mp4")
        ff("-f", "lavfi", "-i",
           "gradients=s=%dx%d:c0=0xffe400:c1=0xfff010:d=5:r=25" % (W, H),
           "-pix_fmt", "yuv420p", "-c:v", "mpeg4", "-q:v", "5", yellow)
        burn_word(os.path.join(cls.lib, "kwai_yellow.mp4"), yellow,
                  [("kwai_58.pgm", W - kw - 12, H - kh - 12, 0, 5, 1.0)])
        # Hard case kept from the real-CI failure: same white Kwai word on a
        # LIGHT yellow (low contrast in luma); must stay listed (likely or
        # confirmed), never silently disappear.
        light_yellow = os.path.join(cls.tmp, "light_yellow.mp4")
        ff("-f", "lavfi", "-i",
           "gradients=s=%dx%d:c0=0xffe810:c1=0xffd040:d=5:r=25" % (W, H),
           "-pix_fmt", "yuv420p", "-c:v", "mpeg4", "-q:v", "5", light_yellow)
        burn_word(os.path.join(cls.lib, "kwai_yellow_light.mp4"), light_yellow,
                  [("kwai_58.pgm", W - kw - 12, H - kh - 12, 0, 5, 1.0)])
        # Small TikTok (~30 px wide at 360) in a near-square frame, bottom-right
        ns_h = 357
        nearsq = os.path.join(cls.tmp, "nearsq.mp4")
        ff("-f", "lavfi", "-i",
           "gradients=s=%dx%d:c0=0x202020:c1=0x606060:d=5:r=25" % (W, ns_h),
           "-pix_fmt", "yuv420p", "-c:v", "mpeg4", "-q:v", "5", nearsq)
        tws, ths = template_dims("tiktok_32.pgm")
        burn_word(os.path.join(cls.lib, "tiktok_small_nearsquare.mp4"), nearsq,
                  [("tiktok_32.pgm", W - tws - 12, ns_h - ths - 12, 0, 5, 1.0)])
        # negatives: caption box, sign bar, plain no-tags clip
        cap = os.path.join(cls.tmp, "cap.ppm")
        blank_ppm(cap, 120, 22, box=(0, 0, 120, 22))
        burn(os.path.join(cls.lib, "caption_box.mp4"), busy, [(cap, 12, 12, 0, 5)])
        sign = os.path.join(cls.tmp, "sign.ppm")
        blank_ppm(sign, 160, 16, box=(0, 0, 160, 16))
        burn(os.path.join(cls.lib, "sign_bar.mp4"), busy, [(sign, 12, 120, 0, 5)])
        neutral_base(os.path.join(cls.lib, "plain_no_tags.mp4"),
                     size="%dx%d" % (W, H), dur=3)
        cls.font_word = make_text_clip(
            os.path.join(cls.lib, "other_word.mp4"), busy, "NEWS", cls.tmp)
        cls.font_handle = make_text_clip(
            os.path.join(cls.lib, "handle_only.mp4"), busy,
            "@joao_123", cls.tmp, font_size=14)
        cls.out = os.path.join(cls.tmp, "plan")
        r = run([sys.executable, "-I", os.path.join(SCRIPTS, "social_scan.py"),
                 cls.lib, "--out", cls.out, "--min-age", "0", "--ocr", "off",
                 "--jobs", "4"], env=test_env())
        assert r.returncode == 0, "social_scan failed:\n%s\n%s" % (r.stdout, r.stderr[-3000:])
        with open(os.path.join(cls.out, "social_review.csv"), newline="",
                  encoding="utf-8") as fh:
            rows = list(csv.DictReader(fh))
        cls.rows = {os.path.basename(x["path"]): x for x in rows}
        with open(os.path.join(cls.out, "social_plan.json"), encoding="utf-8") as fh:
            cls.plan = json.load(fh)
        if old_home is None:
            os.environ.pop("HOME", None)
        else:
            os.environ["HOME"] = old_home
        if old_xdg is None:
            os.environ.pop("XDG_CACHE_HOME", None)
        else:
            os.environ["XDG_CACHE_HOME"] = old_xdg

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def positive_score(self, name, platform):
        """Print best/second/cut and require a margin under the cut."""
        row = self.rows[name]
        m = re.search(r"wordmark:(\w+) frames=\d+/\d+ best=([\d.]+) "
                      r"second=([\d.]+) cut=([\d.]+)", row["evidence"])
        self.assertIsNotNone(m, "no numeric wordmark score in %r" % row)
        self.assertEqual(m.group(1), platform)
        best, second, cut = (float(m.group(2)), float(m.group(3)),
                             float(m.group(4)))
        margin = cut - second
        print("score %-28s best=%.4f second=%.4f cut=%.2f margin=%.4f"
              % (name, best, second, cut, margin))
        self.assertGreaterEqual(margin, 0.05,
                                "%s margin %.4f under cut %.2f is too thin"
                                % (name, margin, cut))

    def test_positive_wordmarks_confirmed_right_network(self):
        for name in ("tl_busy.mp4", "br_busy.mp4", "tl_bright.mp4",
                     "tl_dark.mp4", "semi_busy.mp4", "small_busy.mp4",
                     "large_busy.mp4", "moving_busy.mp4",
                     "tiktok_small_nearsquare.mp4"):
            with self.subTest(name=name):
                self.assertIn(name, sorted(self.rows))
                self.assertEqual(self.rows[name]["tier"], "confirmed")
                self.assertEqual(self.rows[name]["group"], "tiktok")
                self.positive_score(name, "tiktok")
        for name in ("clip_gamma.mp4", "kwai_yellow.mp4"):
            with self.subTest(name=name):
                self.assertIn(name, sorted(self.rows))
                self.assertEqual(self.rows[name]["tier"], "confirmed")
                self.assertEqual(self.rows[name]["group"], "kwai")
                self.positive_score(name, "kwai")
        self.assertIn("moving_busy.mp4", sorted(self.rows))
        self.assertIn("corner-changes", self.rows["moving_busy.mp4"]["evidence"])

    def test_small_tiktok_and_yellow_kwai_corners(self):
        cat = stamp.load_catalog(os.path.join(REFS, "social_stamps.json"))
        specs = stamp.template_specs(cat)
        raw = stamp.search_wordmarks(
            os.path.join(self.lib, "tiktok_small_nearsquare.mp4"),
            cat, 360, 357, 5, specs=specs)
        self.assertLessEqual(raw["tiktok"]["scores"][0], 0.46 - 0.05)
        self.assertEqual(raw["tiktok"]["corners"][0], "bottom-right")
        raw = stamp.search_wordmarks(
            os.path.join(self.lib, "kwai_yellow.mp4"),
            cat, 360, 640, 5, specs=specs)
        # white-on-yellow works via min(R,G,B) and the bottom-right corner
        self.assertLessEqual(raw["kwai"]["scores"][0], 0.38 - 0.05)
        self.assertEqual(raw["kwai"]["corners"][0], "bottom-right")

    def test_hard_light_yellow_kwai_still_listed(self):
        # Owner's failed fixture kept as a hard case: light yellow can land
        # in likely or confirmed on some builds, but must never vanish.
        name = "kwai_yellow_light.mp4"
        self.assertIn(name, sorted(self.rows))
        row = self.rows[name]
        self.assertEqual(row["group"], "kwai")
        self.assertIn(row["tier"], ("likely", "confirmed"))
        self.assertIn("wordmark:kwai", row["evidence"] + row["reason"])
        print("hard-case %s tier=%s %s" % (name, row["tier"], row["evidence"]))

    def test_negatives_not_listed(self):
        for name in ("caption_box.mp4", "sign_bar.mp4", "plain_no_tags.mp4"):
            with self.subTest(name=name):
                self.assertNotIn(name, self.rows)
        if self.font_word:
            self.assertNotIn("other_word.mp4", self.rows)
        else:
            print("SKIP other_word fixture (no common bold font on this machine)")
        if self.font_handle:
            self.assertNotIn("handle_only.mp4", self.rows)
        else:
            print("SKIP handle_only fixture (no common bold font on this machine)")
        self.assertGreaterEqual(self.plan["stats"]["left_out_no_camera_only"], 1)


@unittest.skipUnless(have_tools(), "ffmpeg/ffprobe missing")
class JobsNoiseCacheTest(unittest.TestCase):
    """#541: --jobs N gives byte-identical outputs; no-camera-tags alone is not
    listed and its count is reported; cache/exiftool and probe are reused."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="social-jobs-")
        cls.lib = os.path.join(cls.tmp, "lib")
        os.makedirs(cls.lib)
        base = os.path.join(cls.tmp, "base.mp4")
        plasma_base(base, size="360x640", dur=5)
        tw, th = template_dims("tiktok_58.pgm")
        burn_word(os.path.join(cls.lib, "stamp_a.mp4"), base,
                  [("tiktok_58.pgm", 12, 12, 0, 5, 1.0)])
        burn_word(os.path.join(cls.lib, "stamp_b.mp4"), base,
                  [("tiktok_58.pgm", 360 - tw - 12, 640 - th - 12, 0, 5, 1.0)])
        neutral_base(os.path.join(cls.lib, "neutral_a.mp4"),
                     size="360x640", dur=3)
        neutral_base(os.path.join(cls.lib, "neutral_b.mp4"),
                     size="360x640", dur=3)
        old = time.time() - 3600
        for name in os.listdir(cls.lib):
            p = os.path.join(cls.lib, name)
            if os.path.isfile(p):
                os.utime(p, (old, old))

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def scan(self, jobs, out, cache):
        env = dict(test_env())
        env["HOME"] = self.tmp
        env["XDG_CACHE_HOME"] = os.path.join(self.tmp, "xdg")
        return run([sys.executable, "-I", os.path.join(SCRIPTS, "social_scan.py"),
                    self.lib, "--out", out, "--min-age", "0", "--ocr", "off",
                    "--jobs", str(jobs), "--cache", cache], env=env)

    def test_jobs_1_vs_4_identical_and_progress_time(self):
        cache = os.path.join(self.tmp, "c.sqlite")
        o1, o4 = os.path.join(self.tmp, "p1"), os.path.join(self.tmp, "p4")
        r1 = self.scan(1, o1, cache)
        self.assertEqual(r1.returncode, 0, r1.stderr[-2000:])
        self.assertIn("social-stamp:", r1.stderr)
        self.assertIn("elapsed", r1.stderr)
        r4 = self.scan(4, o4, cache)
        self.assertEqual(r4.returncode, 0, r4.stderr[-2000:])
        for name in ("social_review.csv", "summary.txt"):
            with open(os.path.join(o1, name), "rb") as fh:
                a = fh.read()
            with open(os.path.join(o4, name), "rb") as fh:
                b = fh.read()
            self.assertEqual(a, b, name)
        plans = []
        for out in (o1, o4):
            with open(os.path.join(out, "social_plan.json"), encoding="utf-8") as fh:
                d = json.load(fh)
            d.pop("created", None)
            plans.append(json.dumps(d, sort_keys=True))
        self.assertEqual(plans[0], plans[1])
        # second run reuses the shared cache rows written by the first
        self.assertIn("exiftool", r4.stderr)
        self.assertRegex(r4.stderr, r"exiftool [1-9][0-9]* hits 0 misses")
        # neutral clips (no camera tags, no independent signal) not listed
        with open(os.path.join(o1, "social_review.csv"), newline="",
                  encoding="utf-8") as fh:
            names = [os.path.basename(r["path"]) for r in csv.DictReader(fh)]
        self.assertNotIn("neutral_a.mp4", names)
        self.assertNotIn("neutral_b.mp4", names)
        with open(os.path.join(o1, "summary.txt"), encoding="utf-8") as fh:
            summary = fh.read()
        self.assertIn("left out     : 2", summary)
        with open(os.path.join(o1, "social_plan.json"), encoding="utf-8") as fh:
            plan = json.load(fh)
        self.assertEqual(plan["stats"]["left_out_no_camera_only"], 2)

    def test_jobs_validation(self):
        for bad in ("0", "banana"):
            r = run([sys.executable, "-I", os.path.join(SCRIPTS, "social_scan.py"),
                     self.lib, "--out", os.path.join(self.tmp, "pbad"),
                     "--jobs", bad])
            self.assertNotEqual(r.returncode, 0)
            self.assertIn("--jobs", r.stdout + r.stderr)


@unittest.skipUnless(have_tools(), "ffmpeg/ffprobe missing")
class FallbackAndNoTesseractTest(unittest.TestCase):
    """#542 DoD: works without tesseract; behaviour with find_rect absent is
    tested and clearly reported (fallback never confirms)."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="social-fb-")
        cls.lib = os.path.join(cls.tmp, "lib")
        os.makedirs(cls.lib)
        base = os.path.join(cls.tmp, "base.mp4")
        plasma_base(base, size="360x640", dur=4)
        burn_word(os.path.join(cls.lib, "snaptik_clip.mp4"), base,
                  [("tiktok_58.pgm", 12, 12, 0, 4, 1.0)])

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def scan(self, out, extra_env):
        env = dict(test_env())
        env["HOME"] = self.tmp
        env["XDG_CACHE_HOME"] = os.path.join(self.tmp, "xdg")
        env.update(extra_env)
        return run([sys.executable, "-I", os.path.join(SCRIPTS, "social_scan.py"),
                    self.lib, "--out", out, "--min-age", "0", "--ocr", "off",
                    "--jobs", "1"], env=env)

    def test_works_with_tesseract_absent(self):
        out = os.path.join(self.tmp, "p-notess")
        r = self.scan(out, {"MEDIA_DEDUP_NO_TESSERACT": "1"})
        self.assertEqual(r.returncode, 0, r.stderr[-2000:])
        with open(os.path.join(out, "social_plan.json"), encoding="utf-8") as fh:
            plan = json.load(fh)
        files = {os.path.basename(f["path"]): f for f in plan["files"]}
        self.assertEqual(files["snaptik_clip.mp4"]["tier"], "confirmed")
        self.assertEqual(files["snaptik_clip.mp4"]["platform"], "tiktok")
        self.assertEqual(plan["tool_versions"]["tesseract"], "missing")
        with open(os.path.join(out, "summary.txt"), encoding="utf-8") as fh:
            self.assertIn("tesseract not installed", fh.read())

    def test_find_rect_absent_falls_back_and_never_confirms(self):
        out = os.path.join(self.tmp, "p-norect")
        r = self.scan(out, {"MEDIA_DEDUP_NO_FIND_RECT": "1"})
        self.assertEqual(r.returncode, 0, r.stderr[-2000:])
        with open(os.path.join(out, "social_plan.json"), encoding="utf-8") as fh:
            plan = json.load(fh)
        self.assertEqual(plan["tool_versions"]["ffmpeg-find_rect"], "missing")
        self.assertEqual(plan["options"]["detection"], "shape-fallback")
        for f in plan["files"]:
            self.assertNotEqual(f["tier"], "confirmed")
            self.assertIn(f["tier"], ("likely",))
        with open(os.path.join(out, "summary.txt"), encoding="utf-8") as fh:
            summary = fh.read()
        self.assertIn("find_rect", summary)
        self.assertIn("ffmpeg-find_rect", summary)
        self.assertIn("likely at most", summary)


class ProbeCacheTest(unittest.TestCase):
    """#541: fallback probe data is stored/reused in the shared cache."""
    def test_probe_cached_between_calls(self):
        if not have_tools():
            self.skipTest("ffmpeg/ffprobe missing")
        import importlib.util
        spec = importlib.util.spec_from_file_location(
            "social_scan_probe", os.path.join(SCRIPTS, "social_scan.py"))
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        tmp = tempfile.mkdtemp(prefix="social-probe-")
        try:
            clip = os.path.join(tmp, "c.mp4")
            ff("-f", "lavfi", "-i", "testsrc2=s=160x120:d=1:r=10",
               "-pix_fmt", "yuv420p", "-c:v", "mpeg4", "-q:v", "5",
               "-fflags", "+bitexact", "-flags", "+bitexact", clip)
            old = time.time() - 3600
            os.utime(clip, (old, old))
            cache = mod.ml.SharedCache(os.path.join(tmp, "cache.sqlite"))
            calls = []
            real = mod.ffprobe_info
            mod.ffprobe_info = lambda p: (calls.append(p), real(p))[1]
            try:
                v = {"probe": mod.PROBE_VERSION}
                got1 = mod.probe_info_cached(clip, {}, cache, 0, v)
                self.assertEqual(len(calls), 1)
                self.assertEqual(cache.hits("probe"), 0)
                cache.commit()
                got2 = mod.probe_info_cached(clip, {}, cache, 0, v)
                self.assertEqual(len(calls), 1)
                self.assertGreaterEqual(cache.hits("probe"), 1)
                self.assertEqual(got1[0], got2[0])
                self.assertEqual(got1[1], got2[1])
            finally:
                mod.ffprobe_info = real
                cache.close()
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


@unittest.skipUnless(have_tools(), "ffmpeg/ffprobe missing")
class SidecarStaleTest(unittest.TestCase):
    """Issue #327: sidecars carry size/mtime/SHA in the plan and a sidecar
    changed after the scan refuses the whole unit (never compared with its
    own current state)."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="social-sidecar-")
        old_home, old_xdg = os.environ.get("HOME"), os.environ.get("XDG_CACHE_HOME")
        os.environ["HOME"] = cls.tmp
        os.environ["XDG_CACHE_HOME"] = os.path.join(cls.tmp, "cache")
        cls.lib = os.path.join(cls.tmp, "lib")
        os.makedirs(cls.lib)
        base = os.path.join(cls.tmp, "base.mp4")
        plasma_base(base, size="360x640", dur=3)
        cls.src = os.path.join(cls.lib, "snaptik_sidecar.mp4")
        burn_word(cls.src, base, [("tiktok_58.pgm", 12, 12, 0, 3, 1.0)])
        cls.side = os.path.join(cls.lib, "snaptik_sidecar.xmp")
        with open(cls.side, "wb") as fh:
            fh.write(b"<xmp>aaaa</xmp>")
        cls.out = os.path.join(cls.tmp, "plan")
        r = run([sys.executable, "-I", os.path.join(SCRIPTS, "social_scan.py"),
                 cls.lib, "--out", cls.out, "--min-age", "0", "--ocr", "off"],
                env=test_env())
        assert r.returncode == 0, "social_scan failed:\n%s\n%s" % (
            r.stdout, r.stderr[-3000:])
        # restore env for other test classes in the process
        if old_home is None:
            os.environ.pop("HOME", None)
        else:
            os.environ["HOME"] = old_home
        if old_xdg is None:
            os.environ.pop("XDG_CACHE_HOME", None)
        else:
            os.environ["XDG_CACHE_HOME"] = old_xdg

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def load_plan(self):
        with open(os.path.join(self.out, "social_plan.json"), encoding="utf-8") as fh:
            return json.load(fh)

    def test_sidecar_manifest_in_plan(self):
        plan = self.load_plan()
        entry = next(f for f in plan["files"]
                     if os.path.abspath(f["path"]) == os.path.abspath(self.src))
        self.assertIsInstance(entry["sidecars"], list)
        self.assertEqual(len(entry["sidecars"]), 1)
        sc = entry["sidecars"][0]
        self.assertIsInstance(sc, dict)
        self.assertEqual(os.path.abspath(sc["path"]), os.path.abspath(self.side))
        actual = sidecar_meta(self.side)
        for key in ("size", "mtime_ns", "sha256"):
            self.assertEqual(sc[key], actual[key])

    def test_changed_sidecar_refused_whole(self):
        plan_path = os.path.join(self.out, "social_plan.json")
        st = os.stat(self.side)
        original = open(self.side, "rb").read()
        changed = b"<xmp>bbbb</xmp>"
        self.assertEqual(len(changed), len(original))
        q = os.path.join(self.tmp, "q-sidecar")
        try:
            with open(self.side, "wb") as fh:
                fh.write(changed)
            os.utime(self.side, ns=(st.st_atime_ns, st.st_mtime_ns))
            r = run([sys.executable, "-I", os.path.join(SCRIPTS, "social_apply.py"),
                     plan_path, "--action", "quarantine", "--quarantine", q,
                     "--journal", os.path.join(self.tmp, "j-sidecar.jsonl"),
                     "--apply", "--allow-unreviewed"], env=test_env())
            out = (r.stdout + r.stderr).lower()
            self.assertEqual(r.returncode, 3, r.stdout + r.stderr)
            self.assertIn("content changed since the scan", out)
            self.assertTrue(os.path.isfile(self.src))
            self.assertTrue(os.path.isfile(self.side))
            self.assertFalse(os.path.exists(os.path.join(q, "snaptik_sidecar.mp4")))
        finally:
            with open(self.side, "wb") as fh:
                fh.write(original)
            os.utime(self.side, ns=(st.st_atime_ns, st.st_mtime_ns))


@unittest.skipUnless(have_tools(), "ffmpeg/ffprobe missing")
class ExcludeListTest(unittest.TestCase):
    def test_exclude_list_holds_files_out(self):
        # Issue #290: the consolidate repair-first flow forwards --exclude-list
        # to the social scan too. A listed file is held out (never listed) and
        # a list entry matching nothing is reported, never silently ignored.
        tmp = tempfile.mkdtemp(prefix="social-excl-")
        old_home, old_xdg = os.environ.get("HOME"), os.environ.get("XDG_CACHE_HOME")
        os.environ["HOME"] = tmp  # P7: never touch the real home/cache
        os.environ["XDG_CACHE_HOME"] = os.path.join(tmp, "cache")
        try:
            lib = os.path.join(tmp, "lib")
            os.makedirs(lib)
            dl = os.path.join(lib, "snaptik_holdout.mp4")
            ff("-f", "lavfi", "-i",
               "gradients=s=320x240:c0=0x404040:c1=0x808080:d=2:r=25",
               "-pix_fmt", "yuv420p", "-c:v", "mpeg4", "-q:v", "5", dl)
            plain = os.path.join(lib, "plain.mp4")
            ff("-f", "lavfi", "-i",
               "gradients=s=320x240:c0=0x404040:c1=0x808080:d=2:r=25",
               "-pix_fmt", "yuv420p", "-c:v", "mpeg4", "-q:v", "5", plain)
            lst = os.path.join(tmp, "excl.txt")
            with open(lst, "w", encoding="utf-8") as fh:
                fh.write(dl + "\n")
                fh.write("missing/never-there.mp4\n")
            out = os.path.join(tmp, "plan")
            r = run([sys.executable, "-I", os.path.join(SCRIPTS, "social_scan.py"),
                     lib, "--out", out, "--min-age", "0", "--ocr", "off",
                     "--exclude-list", lst], env=test_env())
            self.assertEqual(
                r.returncode, 0, "social_scan failed:\n%s\n%s" % (r.stdout, r.stderr[-2000:]))
            with open(os.path.join(out, "social_plan.json"), encoding="utf-8") as fh:
                plan = json.load(fh)
            self.assertEqual(plan["options"]["exclude_list"], os.path.abspath(lst))
            self.assertEqual(len(plan["options"]["exclude_list_unmatched"]), 1)
            paths = [f["path"] for f in plan["files"]]
            self.assertNotIn(dl, [os.path.abspath(p) for p in paths])
            self.assertNotIn(os.path.basename(dl),
                             [os.path.basename(p) for p in paths])
        finally:
            if old_home is None:
                os.environ.pop("HOME", None)
            else:
                os.environ["HOME"] = old_home
            if old_xdg is None:
                os.environ.pop("XDG_CACHE_HOME", None)
            else:
                os.environ["XDG_CACHE_HOME"] = old_xdg
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    unittest.main(verbosity=2)
