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
import csv
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPTS = os.path.normpath(os.path.join(HERE, os.pardir, "skills", "media-dedup", "scripts"))
REFS = os.path.normpath(os.path.join(HERE, os.pardir, "skills", "media-dedup", "references"))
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


class CatalogTest(unittest.TestCase):
    def test_catalog_loads_and_has_no_logo_images(self):
        path = os.path.join(REFS, "social_stamps.json")
        cat = stamp.load_catalog(path)
        self.assertGreaterEqual(cat["version"], 1)
        self.assertGreaterEqual(len(cat["stamps"]), 10)
        names = {s["platform"] for s in cat["stamps"]}
        for want in ("tiktok", "instagram_reels", "youtube_shorts", "capcut"):
            self.assertIn(want, names)
        # text/geometric descriptions only: no image blobs or logo binaries
        raw = open(path, "rb").read()
        self.assertNotIn(b"\x89PNG", raw)
        self.assertNotIn(b"data:image", raw)
        for s in cat["stamps"]:
            self.assertNotIn("logo_png", s)
            self.assertNotIn("template_png", s)
        capcut = next(s for s in cat["stamps"] if s["platform"] == "capcut")
        self.assertEqual(capcut.get("class"), "editor_watermark")
        self.assertNotIn("capcut", stamp.verified_platforms(cat))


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

    def test_editor_mark_never_confirmed(self):
        tier, plat, why, ev = stamp.decide({
            "pixel_hits": [0.5, 2.5], "corners": ["bottom-right", "bottom-right"],
            "end_card": False, "filename": [], "encoder": [], "app_res": False,
            "no_camera": True, "ocr_platform": None})
        self.assertEqual(tier, "likely")
        self.assertIn("editor", (why + " " + " ".join(ev)).lower())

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
        # Platforms the catalog marks audited (rule 4): derived here from the
        # catalog data with plain dict access, so this also runs on the old
        # code (which ignores the unknown `verified_platforms` sig key and
        # confirms - the fail-before behaviour).
        cls.verified = sorted(
            s["platform"] for s in cls.cat.get("stamps", [])
            if str(s.get("status", "")).startswith("verified")
            and s.get("class") != "editor_watermark")

    def decide(self, **kw):
        sig = {"pixel_hits": [0.5, 2.5], "corners": ["top-left", "top-left"],
               "end_card": False, "filename": [], "encoder": [],
               "app_res": True, "no_camera": True, "ocr_platform": None,
               "verified_platforms": list(self.verified)}
        sig.update(kw)
        return stamp.decide(sig)

    def test_unverified_filename_platform_is_likely(self):
        tier, plat, why, ev = self.decide(filename=[("kwai", "(?i)kwai")])
        self.assertEqual(tier, "likely")
        self.assertEqual(plat, "kwai")  # still named for the reviewer

    def test_unverified_ocr_platform_is_likely(self):
        tier, plat, why, ev = self.decide(
            filename=[("kwai", "(?i)kwai")],
            ocr_platform=stamp.ocr_match("Kwai @maria", self.cat))
        self.assertEqual(tier, "likely")

    def test_unverified_end_card_is_likely(self):
        tier, plat, why, ev = self.decide(
            filename=[("kwai", "(?i)kwai")],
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
        rc = self.mod.main([self.plan_path, "--quarantine",
                            os.path.join(self.tmp, "q"),
                            "--journal", os.path.join(self.tmp, "j.jsonl"),
                            "--apply"])
        self.assertEqual(rc, 1)
        self.assertTrue(os.path.isfile(self.src))  # nothing moved

    def test_allow_unreviewed_moves_confirmed(self):
        rc = self.mod.main([self.plan_path, "--quarantine",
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
                rc = mod.main([plan_path, "--only", labels, "--quarantine",
                               os.path.join(tmp, "q"),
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
            rc = mod.main([plan_path, "--quarantine", os.path.join(tmp, "q"),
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
        # fixed stamp top-left, downloader filename
        ov = os.path.join(cls.tmp, "ov.ppm")
        blank_ppm(ov, 120, 30, box=(0, 0, 120, 30))
        burn(os.path.join(cls.lib, "snaptik_funny.mp4"), base, [(ov, 12, 12, 0, 5)])
        # moving stamp: top-left first half, bottom-right second half
        burn(os.path.join(cls.lib, "clip_moving.mp4"), base,
             [(ov, 12, 12, 0, 2.5), (ov, 228, 598, 2.5, 5)])
        # dark end-card with centered block, capcut-ish filename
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
        # editor-style mark, neutral file with camera tags (pixel only)
        ed = os.path.join(cls.lib, "my_edit_final.mp4")
        small = os.path.join(cls.tmp, "small.ppm")
        blank_ppm(small, 90, 18, box=(0, 0, 90, 18))
        burn(ed, base, [(small, 258, 612, 0, 5)])
        if shutil.which("exiftool"):
            r = run(["exiftool", "-overwrite_original", "-q", "-q",
                     "-Make=TestCamera", "-Model=TestCam 1", ed], env=test_env())
            assert r.returncode == 0, "exiftool fixture write failed: %s" % r.stderr[-500:]
        # camera original: camera tags, neutral name, no downloader encoder tag
        cam = os.path.join(cls.lib, "MVI_1234.mp4")
        ff("-f", "lavfi", "-i", "color=gray:size=640x480:duration=3:rate=25",
           "-pix_fmt", "yuv420p", "-c:v", "mpeg4", "-q:v", "5",
           "-fflags", "+bitexact", "-flags", "+bitexact", cam)
        if shutil.which("exiftool"):
            r = run(["exiftool", "-overwrite_original", "-q", "-q",
                     "-Make=TestCamera", "-Model=TestCam 1", cam], env=test_env())
            assert r.returncode == 0, "exiftool fixture write failed: %s" % r.stderr[-500:]
        cls.out = os.path.join(cls.tmp, "plan")
        r = run([sys.executable, "-I", os.path.join(SCRIPTS, "social_scan.py"),
                 cls.lib, "--out", cls.out, "--min-age", "0"], env=test_env())
        assert r.returncode == 0, "social_scan failed:\n%s\n%s" % (r.stdout, r.stderr[-3000:])
        with open(os.path.join(cls.out, "social_review.csv"), newline="",
                  encoding="utf-8") as fh:
            rows = list(csv.DictReader(fh))
        cls.rows = {os.path.basename(r["path"]): r for r in rows}

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def test_tiers(self):
        self.assertEqual(self.rows["snaptik_funny.mp4"]["tier"], "confirmed")
        self.assertEqual(self.rows["snaptik_funny.mp4"]["group"], "tiktok")
        # moving stamp, neutral filename, no verified platform: movement alone
        # never confirms (#289: burned captions move too)
        self.assertEqual(self.rows["clip_moving.mp4"]["tier"], "likely")
        self.assertEqual(self.rows["capcut_template_export.mp4"]["tier"], "likely")
        self.assertEqual(self.rows["ssstik_clean.mp4"]["tier"], "likely")
        self.assertEqual(self.rows["my_edit_final.mp4"]["tier"], "likely")
        self.assertNotIn("MVI_1234.mp4", self.rows)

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
                 plan, "--only", labels, "--quarantine", q, "--apply"])
        self.assertEqual(r.returncode, 0, "apply failed:\n%s\n%s" % (r.stdout, r.stderr[-2000:]))
        self.assertFalse(os.path.exists(os.path.join(self.lib, "snaptik_funny.mp4")))
        self.assertTrue(os.path.isfile(os.path.join(q, "snaptik_funny.mp4")))
        self.assertTrue(os.path.exists(os.path.join(self.lib, "ssstik_clean.mp4")))
        # idempotent re-run
        r = run([sys.executable, "-I", os.path.join(SCRIPTS, "social_apply.py"),
                 plan, "--only", labels, "--quarantine", q, "--apply"])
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
                 plan, "--only", labels, "--quarantine", q, "--apply"])
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("stale", (r.stdout + r.stderr).lower())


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
        plasma_base(base, size="320x240", dur=3)
        ov = os.path.join(cls.tmp, "ov.ppm")
        blank_ppm(ov, 100, 24, box=(0, 0, 100, 24))
        cls.src = os.path.join(cls.lib, "snaptik_sidecar.mp4")
        burn(cls.src, base, [(ov, 10, 10, 0, 3)])
        cls.side = os.path.join(cls.lib, "snaptik_sidecar.xmp")
        with open(cls.side, "wb") as fh:
            fh.write(b"<xmp>aaaa</xmp>")
        cls.out = os.path.join(cls.tmp, "plan")
        r = run([sys.executable, "-I", os.path.join(SCRIPTS, "social_scan.py"),
                 cls.lib, "--out", cls.out, "--min-age", "0"], env=test_env())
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
                     plan_path, "--quarantine", q,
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
            ff("-f", "lavfi", "-i", "color=gray:size=320x240:duration=2:rate=25",
               "-pix_fmt", "yuv420p", "-c:v", "mpeg4", "-q:v", "5", dl)
            plain = os.path.join(lib, "plain.mp4")
            ff("-f", "lavfi", "-i", "color=gray:size=320x240:duration=2:rate=25",
               "-pix_fmt", "yuv420p", "-c:v", "mpeg4", "-q:v", "5", plain)
            lst = os.path.join(tmp, "excl.txt")
            with open(lst, "w", encoding="utf-8") as fh:
                fh.write(dl + "\n")
                fh.write("missing/never-there.mp4\n")
            out = os.path.join(tmp, "plan")
            r = run([sys.executable, "-I", os.path.join(SCRIPTS, "social_scan.py"),
                     lib, "--out", out, "--min-age", "0",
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
