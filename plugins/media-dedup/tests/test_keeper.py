#!/usr/bin/env python3
"""Keeper-ranking tests (synthetic media generated with ffmpeg in a temp dir).
Run: python3 -I plugins/media-dedup/tests/test_keeper.py"""
import datetime as dt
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

FF = ["ffmpeg", "-nostdin", "-v", "error", "-y"]


def unit(path, **kw):
    u = {"path": path, "kind": "image", "w": 100, "h": 100, "pixels": 10000, "bitdepth": 8,
         "transcoded": False, "codec": "", "filetype": "", "size": 1000, "duration": 0.0,
         "live": [], "meta_score": 0, "sidecars": [], "dto": "",
         "sidecar_dto": "", "sidecar_date": False, "sidecar_geo": False, "sidecar_people": False}
    u.update(kw)
    if "pixels" not in kw and ("w" in kw or "h" in kw):
        u["pixels"] = u["w"] * u["h"]
    if "sidecar_score" not in kw:
        # presence-only default, like describe() for an unreadable sidecar
        u["sidecar_score"] = 1 if u["sidecars"] else 0
    return u


def winner(units, refs=()):
    return scan.rank_group(units, list(refs))[0][0]["path"]


class RankingRules(unittest.TestCase):
    def test_resolution_wins(self):
        a = unit("/m/a.jpg", w=4032, h=3024)
        b = unit("/m/b.jpg", w=1920, h=1080)
        self.assertEqual(winner([b, a]), "/m/a.jpg")
        name, why = scan.keeper_compare(a, b, [], True)
        self.assertEqual(name, "pixels")
        self.assertIn("fewer pixels 1920x1080 < 4032x3024", why)

    def test_png_beats_jpeg_same_resolution(self):
        self.assertEqual(winner([unit("/m/a.jpg", size=9999), unit("/m/b.png", size=10)]), "/m/b.png")

    def test_same_codec_bigger_bitrate_wins(self):
        a = unit("/m/a.mp4", kind="video", codec="avc1", duration=10.0, size=1_000_000)
        b = unit("/m/b.mp4", kind="video", codec="avc1", duration=10.0, size=5_000_000)
        self.assertEqual(winner([a, b]), "/m/b.mp4")
        self.assertEqual(scan.keeper_compare(b, a, [], True)[0], "bitrate/size")

    def test_different_codec_ignores_bitrate(self):
        # both class 1 (transcoded), different codecs: bitrate must not decide -> path does
        a = unit("/m/a.mp4", kind="video", codec="avc1", duration=10.0, size=1_000_000, transcoded=True)
        b = unit("/m/b.mp4", kind="video", codec="vp09", duration=10.0, size=9_000_000, transcoded=True)
        self.assertEqual(winner([b, a]), "/m/a.mp4")
        self.assertEqual(scan.keeper_compare(a, b, [], False)[0], "path")

    def test_mixed_codec_group_is_order_independent(self):
        # HEVC high, HEVC low, H.264 highest: mixed codecs -> bitrate skipped for the WHOLE
        # group, so the older-path tie-break decides; every permutation gives the same keeper.
        import itertools
        us = [unit("/m/c.mp4", kind="video", codec="hvc1", duration=10.0, size=8_000_000),
              unit("/m/b.mp4", kind="video", codec="hvc1", duration=10.0, size=1_000_000),
              unit("/m/a.mp4", kind="video", codec="avc1", duration=10.0, size=9_000_000)]
        self.assertFalse(scan.same_codec_group(us))
        results = {tuple(u["path"] for u in scan.rank_group(list(p), [])[0])
                   for p in itertools.permutations(us)}
        self.assertEqual(results, {("/m/a.mp4", "/m/b.mp4", "/m/c.mp4")})

    def test_camera_original_beats_transcoded(self):
        a = unit("/m/a.mp4", kind="video", codec="avc1", transcoded=True)
        b = unit("/m/b.mp4", kind="video", codec="avc1", transcoded=False)
        self.assertEqual(winner([a, b]), "/m/b.mp4")

    def test_reference_always_kept(self):
        ref = unit("/ref/x.jpg", w=10, h=10)
        big = unit("/other/y.jpg", w=4000, h=3000)
        self.assertEqual(winner([big, ref], ["/ref"]), "/ref/x.jpg")

    def test_live_photo_wins_on_tie(self):
        a = unit("/m/a.jpg")
        b = unit("/m/z.jpg", live=["/m/z.mov"])
        self.assertEqual(winner([a, b]), "/m/z.jpg")

    def test_older_date_then_path(self):
        a = unit("/m/a.jpg", dto="2020-01-02 10:00:00")
        b = unit("/m/b.jpg", dto="2020-01-01 10:00:00")
        c = unit("/m/c.jpg")
        self.assertEqual(winner([a, c, b]), "/m/b.jpg")
        self.assertEqual(winner([c, unit("/m/d.jpg", dto="2021-01-01 00:00:00")]), "/m/d.jpg")

    def test_full_tie_lexicographic_path_any_order(self):
        us = [unit("/m/b.jpg"), unit("/m/a.jpg"), unit("/m/c.jpg")]
        for perm in (us, us[::-1], [us[1], us[2], us[0]]):
            self.assertEqual(winner(perm), "/m/a.jpg")

    def test_dated_beats_dateless_despite_bigger_rate(self):
        # same codec: the bigger file used to win even with no capture date; a
        # capture date now outranks bitrate/size.
        a = unit("/m/a.mp4", kind="video", codec="avc1", duration=10.0, size=5_000_000)
        b = unit("/m/b.mp4", kind="video", codec="avc1", duration=10.0, size=1_000_000,
                 dto="2020-05-06 07:08:09")
        self.assertEqual(winner([a, b]), "/m/b.mp4")
        self.assertEqual(scan.keeper_compare(b, a, [], True)[0], "capture date present")

    def test_dated_jpeg_beats_dateless_png(self):
        # a capture date now outranks codec class.
        a = unit("/m/a.png", filetype="PNG", size=9999)
        b = unit("/m/b.jpg", filetype="JPEG", size=10, dto="2021-01-02 03:04:05")
        self.assertEqual(winner([a, b]), "/m/b.jpg")
        self.assertEqual(scan.keeper_compare(b, a, [], True)[0], "capture date present")

    def test_mislabelled_extension_uses_real_filetype(self):
        # same JPEG bytes, one renamed to .png: the extension must not decide.
        a = unit("/m/a.jpg", filetype="JPEG")
        b = unit("/m/z.png", filetype="JPEG")
        self.assertEqual(winner([a, b]), "/m/a.jpg")
        self.assertEqual(scan.keeper_compare(a, b, [], True)[0], "path")

    def test_real_png_still_beats_jpeg(self):
        # the fix only stops lying extensions: a real PNG still outranks a JPEG.
        a = unit("/m/a.jpg", filetype="JPEG")
        b = unit("/m/z.png", filetype="PNG")
        self.assertEqual(winner([a, b]), "/m/z.png")
        self.assertEqual(scan.keeper_compare(b, a, [], True)[0], "codec class")

    def test_people_sidecar_beats_plain_sidecar(self):
        # a Takeout JSON with people/face tags outranks a plain sidecar.
        a = unit("/m/a.jpg", meta_score=3, sidecars=["/m/a.jpg.json"], sidecar_score=1)
        b = unit("/m/z.jpg", meta_score=3, sidecars=["/m/z.jpg.json"], sidecar_score=4,
                 sidecar_people=True)
        self.assertEqual(winner([a, b]), "/m/z.jpg")
        self.assertEqual(scan.keeper_compare(b, a, [], True)[0], "metadata")

    def test_counter_suffix_loses_on_tie(self):
        # identical copies: the clean file name beats the Takeout/Drive counter copy.
        a = unit("/m/IMG_1.jpg")
        b = unit("/m/IMG_1(1).jpg")
        self.assertEqual(winner([a, b]), "/m/IMG_1.jpg")
        self.assertEqual(scan.keeper_compare(a, b, [], True)[0], "source name")

    def test_sidecar_date_beats_dateless(self):
        # a parseable sidecar timestamp counts as a capture date at step 5 too.
        a = unit("/m/a.jpg", size=9999)
        b = unit("/m/b.jpg", size=10, sidecars=["/m/b.jpg.json"], sidecar_score=2,
                 sidecar_date=True)
        self.assertEqual(winner([a, b]), "/m/b.jpg")
        self.assertEqual(scan.keeper_compare(b, a, [], True)[0], "capture date present")

    def test_sidecar_date_orders_step_ten(self):
        # step 10 (older date wins) must use the sidecar timestamp when a copy
        # has no embedded date: the sidecar-dated copy is not "dateless".
        a = unit("/m/a.jpg", sidecar_date=True,
                 sidecar_dto="2020-01-01 10:00:00")
        b = unit("/m/b.jpg", dto="2021-01-01 10:00:00")
        self.assertEqual(scan.capture_ts(a),
                         dt.datetime(2020, 1, 1, 10, 0, 0).timestamp())
        self.assertEqual(winner([b, a]), "/m/a.jpg")
        self.assertEqual(scan.keeper_compare(a, b, [], True)[0], "capture date")

    def test_older_sidecar_date_wins(self):
        a = unit("/m/a.jpg", sidecar_date=True,
                 sidecar_dto="2020-05-06 07:08:09")
        b = unit("/m/b.jpg", sidecar_date=True,
                 sidecar_dto="2019-05-06 07:08:09")
        self.assertEqual(winner([a, b]), "/m/b.jpg")

    def test_rotated_copy_does_not_beat_upright_on_size(self):
        """#366: an EXIF-rotated copy must not win just because its re-encoded
        JPEG is larger (the size proxy is encoder-build dependent). Fails on
        the old rule, where sideways (size 2000) beat upright (size 1000)."""
        upright = unit("/m/rotated/upright.jpg", size=1000, rotated=False)
        sideways = unit("/m/rotated/sideways.jpg", size=2000, rotated=True)
        self.assertEqual(winner([sideways, upright]), upright["path"])
        name, why = scan.keeper_compare(upright, sideways, [], True)
        self.assertEqual(name, "orientation")
        self.assertIn("EXIF-rotated", why)

    def test_upright_larger_keeps_historical_size_reason(self):
        """P9: when the old order already picked upright (larger file), the
        plan's loser reason stays byte-identical ("smaller file ...")."""
        upright = unit("/m/rotated/upright.jpg", size=193097, rotated=False)
        sideways = unit("/m/rotated/sideways.jpg", size=188313, rotated=True)
        self.assertEqual(winner([sideways, upright]), upright["path"])
        name, why = scan.keeper_compare(upright, sideways, [], True)
        self.assertEqual(name, "bitrate/size")
        self.assertEqual(why, "smaller file 188313 < 193097 bytes")

    def test_describe_sets_rotated_from_exif_orientation(self):
        """#366: the ranking flag comes from the same Orientation/Rotation
        check that swaps w/h; a normal/absent tag is upright."""
        side = os.path.abspath("/m/side.jpg")
        up = os.path.abspath("/m/up.jpg")
        meta = {side: {"File:ImageWidth": 960, "File:ImageHeight": 1280,
                       "IFD0:Orientation": 6, "File:FileType": "JPEG"},
                up: {"File:ImageWidth": 1280, "File:ImageHeight": 960,
                     "File:FileType": "JPEG"}}
        su = {"path": side, "sidecars": [], "live": []}
        uu = {"path": up, "sidecars": [], "live": []}
        scan.describe(su, meta)
        scan.describe(uu, meta)
        self.assertTrue(su["rotated"])
        self.assertEqual((su["w"], su["h"]), (1280, 960))
        self.assertFalse(uu["rotated"])
        self.assertEqual((uu["w"], uu["h"]), (1280, 960))


class SidecarFlags(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="keeper_flags_")
        self.n = 0

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def mk(self, suffix, content):
        self.n += 1
        p = os.path.join(self.tmp, f"s{self.n}{suffix}")
        with open(p, "w", encoding="utf-8") as f:
            f.write(content)
        return p

    def test_geo_exif_fallback_when_geo_zeroed(self):
        p = self.mk(".json", json.dumps({"title": "a.jpg",
            "geoData": {"latitude": 0.0, "longitude": 0.0},
            "geoDataExif": {"latitude": 10.5, "longitude": 20.5}}))
        score, _, has_geo, _ = scan.sidecar_flags([p])
        self.assertTrue(has_geo)
        self.assertGreaterEqual(score, 2)

    def test_equator_and_meridian_count_as_geo(self):
        for lat, lon in ((0.0, 20.5), (10.5, 0.0)):
            p = self.mk(".json", json.dumps({"geoData": {"latitude": lat, "longitude": lon}}))
            _, _, has_geo, _ = scan.sidecar_flags([p])
            self.assertTrue(has_geo, f"lat={lat} lon={lon}")

    def test_null_island_is_not_geo(self):
        p = self.mk(".json", json.dumps({"geoData": {"latitude": 0.0, "longitude": 0.0}}))
        self.assertFalse(scan.sidecar_flags([p])[2])

    def test_xmp_empty_tags_do_not_count(self):
        p = self.mk(".xmp", "<x:xmpmeta xmlns:x='adobe:ns:meta/'><rdf:RDF xmlns:rdf='x'>"
            "<rdf:Description><xmp:CreateDate/><exif:GPSLatitude/>"
            "<mwg-rs:RegionList/></rdf:Description></rdf:RDF></x:xmpmeta>")
        self.assertEqual(scan.sidecar_flags([p]), (1, False, False, False))

    def test_xmp_zero_date_does_not_count(self):
        p = self.mk(".xmp", "<x:xmpmeta><rdf:Description>"
            "<exif:DateTimeOriginal>0000:00:00 00:00:00</exif:DateTimeOriginal>"
            "</rdf:Description></x:xmpmeta>")
        self.assertFalse(scan.sidecar_flags([p])[1])

    def test_xmp_prose_and_tool_names_are_not_people(self):
        for body in ("<dc:description>people walking in the park</dc:description>",
                      "<xmp:CreatorTool>FaceTime</xmp:CreatorTool>"):
            p = self.mk(".xmp", f"<x:xmpmeta><rdf:Description>{body}</rdf:Description></x:xmpmeta>")
            self.assertFalse(scan.sidecar_flags([p])[3], body)

    def test_xmp_real_date_geo_people_count(self):
        p = self.mk(".xmp", "<x:xmpmeta><rdf:Description>"
            "<xmp:CreateDate>2021:05:06 07:08:09</xmp:CreateDate>"
            "<exif:GPSLatitude>10.5</exif:GPSLatitude>"
            "<Iptc4xmpCore:PersonInImage>Test Person</Iptc4xmpCore:PersonInImage>"
            "</rdf:Description></x:xmpmeta>")
        score, has_date, has_geo, has_people = scan.sidecar_flags([p])
        self.assertTrue(has_date and has_geo and has_people)
        self.assertEqual(score, 1 + 1 + 1 + 2)

    def test_aae_empty_faces_key_does_not_count(self):
        p = self.mk(".aae", "<?xml version='1.0'?><plist><dict>"
            "<key>faces</key><array/></dict></plist>")
        self.assertFalse(scan.sidecar_flags([p])[3])

    def test_aae_nonempty_faces_key_counts(self):
        p = self.mk(".aae", "<?xml version='1.0'?><plist><dict>"
            "<key>faces</key><array><string>Test Person</string></array></dict></plist>")
        self.assertTrue(scan.sidecar_flags([p])[3])

    def test_malformed_and_huge_sidecars_are_presence_only(self):
        bad = self.mk(".json", '{"title": ')
        self.assertEqual(scan.sidecar_flags([bad]), (1, False, False, False))
        big = self.mk(".xmp", "x" * (scan.SIDECAR_MAX_READ + 8))
        self.assertEqual(scan.sidecar_flags([big]), (1, False, False, False))

    def test_json_empty_people_values_do_not_count(self):
        for doc in ({"people": []}, {"people": [{"name": ""}]}, {"surface": ["x"]}):
            p = self.mk(".json", json.dumps(doc))
            self.assertFalse(scan.sidecar_flags([p])[3], doc)

    def test_placeholder_sidecar_time_is_never_read(self):
        # DEDUP-SAFETY2 (P1): sidecar_time must skip cloud placeholders the
        # way sidecar_flags does - opening one would trigger the download.
        # Fail-before: the old code opens the .xmp and returns its date.
        import unittest.mock as mock
        p = self.mk(".xmp", "<x:xmpmeta><rdf:Description>"
            "<xmp:CreateDate>2021:05:06 07:08:09</xmp:CreateDate>"
            "</rdf:Description></x:xmpmeta>")
        j = self.mk(".json", json.dumps({"title": "s.jpg",
            "photoTakenTime": {"timestamp": "1620288489"}}))
        for q in (p, j):
            os.utime(q, (1_600_000_000, 1_600_000_000))
        targets = {os.path.realpath(p), os.path.realpath(j)}

        class FakeWin:
            st_blocks = 8
            st_flags = 0
            st_file_attributes = 0x00400000  # RECALL_ON_DATA_ACCESS

        real_stat = os.stat
        sizes = {rp: real_stat(rp).st_size for rp in targets}

        def fake_stat(path, *a, **k):
            rp = os.path.realpath(path)
            if rp in targets:
                st = FakeWin()
                st.st_size = sizes[rp]
                return st
            return real_stat(path, *a, **k)

        real_open = open
        opened = []

        def spy_open(path, *a, **k):
            if os.path.realpath(str(path)) in targets:
                opened.append(str(path))
            return real_open(path, *a, **k)

        with mock.patch.object(os, "stat", side_effect=fake_stat), \
                mock.patch("builtins.open", side_effect=spy_open):
            self.assertIsNone(scan.sidecar_time([p, j]),
                              "a placeholder sidecar must contribute no date")
        self.assertEqual(opened, [],
                         "a placeholder sidecar must never be opened")


class CounterSuffix(unittest.TestCase):
    def test_year_parens_are_a_clean_name(self):
        self.assertFalse(scan.has_counter_suffix("/z/Photo (2023).jpg"))
        self.assertTrue(scan.has_counter_suffix("/a/Photo (2023)(1).jpg"))
        self.assertFalse(scan.has_counter_suffix("/m/IMG_1.jpg"))
        self.assertTrue(scan.has_counter_suffix("/m/IMG_1(1).jpg"))
        self.assertTrue(scan.has_counter_suffix("/m/IMG_1 (1).jpg"))

    def test_year_named_original_beats_its_counter_copy(self):
        a = unit("/a/Photo (2023)(1).jpg")
        b = unit("/z/Photo (2023).jpg")
        self.assertEqual(winner([a, b]), "/z/Photo (2023).jpg")
        self.assertEqual(scan.keeper_compare(b, a, [], True)[0], "source name")


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("exiftool"), "needs ffmpeg + exiftool")
class EndToEnd(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="keeper_test_")
        self.lib = os.path.join(self.tmp, "lib")
        os.makedirs(self.lib)
        self.n = 0

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def img(self, rel, size="640x480", q=None, root=None):
        """Synthetic picture: one 640x480 mandelbrot master, scaled/re-encoded per variant."""
        master = os.path.join(self.tmp, "master.png")
        if not os.path.exists(master):
            subprocess.run(FF + ["-f", "lavfi", "-i", "mandelbrot=size=640x480:start_scale=2.5",
                                 "-frames:v", "1", master], check=True)
        p = os.path.join(root or self.lib, *rel.split("/"))
        os.makedirs(os.path.dirname(p), exist_ok=True)
        subprocess.run(FF + ["-i", master, "-vf", "scale=" + size.replace("x", ":")]
                       + (["-q:v", str(q)] if q else []) + [p], check=True)
        return p

    def scan(self, *extra, warm=None):
        self.n += 1
        out = os.path.join(self.tmp, f"out{self.n}")
        subprocess.run([sys.executable, "-I", os.path.join(SCRIPTS, "scan.py"), self.lib, "--out", out,
                        "--min-age", "0", "--no-thumbs", *extra], check=True, capture_output=True)
        with open(os.path.join(out, "plan.json"), "rb") as f:
            raw = f.read()
        return json.loads(raw), raw, out

    def test_resolution_and_png_vs_jpeg(self):
        big = self.img("a/big.png", "640x480")
        small = self.img("b/small.png", "320x240")
        jpg = self.img("c/pic.jpg", "640x480", q=2)
        plan, _, out = self.scan()
        self.assertEqual(len(plan["groups"]), 1)
        g = plan["groups"][0]
        self.assertEqual(g["keeper"], big)
        reasons = {m["path"]: m["reason"] for m in g["members"]}
        self.assertEqual(reasons[big], "keeper")
        self.assertEqual(reasons[small], "fewer pixels 320x240 < 640x480")
        self.assertTrue(reasons[jpg].startswith("lower codec class 2 < 3"), reasons[jpg])
        with open(os.path.join(out, "report.csv"), encoding="utf-8") as f:
            self.assertIn("fewer pixels 320x240 < 640x480", f.read())

    def test_reference_kept_even_if_smaller(self):
        big = self.img("a/big.png", "640x480")
        refroot = os.path.join(self.tmp, "refroot")
        ref = self.img("small.png", "320x240", root=refroot)
        plan, _, _ = self.scan("--reference", refroot)
        g = plan["groups"][0]
        self.assertEqual(g["keeper"], ref)
        self.assertTrue(all(m["keep"] for m in g["members"] if m["path"] == ref))
        self.assertEqual(len(g["members"]), 2)
        self.assertIn(big, [m["path"] for m in g["members"]])

    def test_people_json_wins_and_hints_flag_loser_tags(self):
        # identical bytes: the copy whose Takeout JSON carries people/face tags wins.
        src = self.img("tmp/src.jpg", "640x480", q=2)
        for d in ("a", "z"):
            os.makedirs(os.path.join(self.lib, d))
            shutil.copyfile(src, os.path.join(self.lib, d, "img.jpg"))
        shutil.rmtree(os.path.join(self.lib, "tmp"))
        plain = {"title": "img.jpg", "photoTakenTime": {"timestamp": "1600000000"},
                 "geoData": {"latitude": 0.0, "longitude": 0.0}}
        rich = {"title": "img.jpg", "photoTakenTime": {"timestamp": "1600000000"},
                "geoData": {"latitude": 10.5, "longitude": 20.5},
                "people": [{"name": "Test Person"}]}
        with open(os.path.join(self.lib, "a", "img.jpg.json"), "w") as f:
            json.dump(plain, f)
        with open(os.path.join(self.lib, "z", "img.jpg.json"), "w") as f:
            json.dump(rich, f)
        plan, _, _ = self.scan()
        self.assertEqual(len(plan["groups"]), 1)
        g = plan["groups"][0]
        self.assertEqual(g["tier"], "exact")
        self.assertEqual(g["keeper"], os.path.join(self.lib, "z", "img.jpg"))
        reasons = {m["path"]: m["reason"] for m in g["members"]}
        self.assertTrue(reasons[os.path.join(self.lib, "a", "img.jpg")].startswith(
            "less metadata"), reasons)
        # the keeper holds the richer sidecar, so no date/GPS/people curation is
        # at risk; sidecar_hints may still note the loser's extra sidecar file.
        self.assertFalse(any(h.startswith(("GPS from ", "capture date from ",
                                            "people/face tags from "))
                             for h in g["metadata_hints"]), g["metadata_hints"])

    def test_loser_people_tags_are_flagged_not_silently_lost(self):
        # dated+GPS keeper vs stripped loser with a rich Takeout JSON: the keeper
        # stays, but the loser's people tags must appear in metadata_hints.
        src = self.img("tmp/src.jpg", "640x480", q=2)
        for d in ("e", "f"):
            os.makedirs(os.path.join(self.lib, d))
            shutil.copyfile(src, os.path.join(self.lib, d, "keep.jpg"))
        shutil.rmtree(os.path.join(self.lib, "tmp"))
        keeper = os.path.join(self.lib, "e", "keep.jpg")
        loser = os.path.join(self.lib, "f", "keep.jpg")
        subprocess.run(["exiftool", "-overwrite_original", "-q", "-q",
                        "-DateTimeOriginal=2020:05:06 07:08:09",
                        "-GPSLatitude=10.5", "-GPSLatitudeRef=N",
                        "-GPSLongitude=20.5", "-GPSLongitudeRef=E", keeper], check=True)
        subprocess.run(["exiftool", "-overwrite_original", "-q", "-q", "-all=", loser],
                       check=True)
        rich = {"title": "keep.jpg", "photoTakenTime": {"timestamp": "1600000000"},
                "geoData": {"latitude": 10.5, "longitude": 20.5},
                "people": [{"name": "Test Person"}]}
        with open(loser + ".json", "w") as f:
            json.dump(rich, f)
        plan, _, _ = self.scan()
        self.assertEqual(len(plan["groups"]), 1)
        g = plan["groups"][0]
        self.assertEqual(g["keeper"], keeper)
        self.assertTrue(any(h.startswith("people/face tags from ") and h.endswith("keep.jpg")
                            for h in g["metadata_hints"]), g["metadata_hints"])

    def test_mislabelled_extension_does_not_win(self):
        # same JPEG bytes under a .png name: FileType (not the extension) decides,
        # so the copies tie on codec class and the earlier path keeps.
        src = self.img("tmp/src.jpg", "640x480", q=2)
        os.makedirs(os.path.join(self.lib, "a"))
        os.makedirs(os.path.join(self.lib, "z"))
        good = os.path.join(self.lib, "a", "pic.jpg")
        bad = os.path.join(self.lib, "z", "pic.png")
        shutil.copyfile(src, good)
        shutil.copyfile(src, bad)  # JPEG bytes, .png name
        shutil.rmtree(os.path.join(self.lib, "tmp"))
        plan, _, _ = self.scan()
        self.assertEqual(len(plan["groups"]), 1)
        g = plan["groups"][0]
        self.assertEqual(g["tier"], "exact")
        self.assertEqual(g["keeper"], good)
        reasons = {m["path"]: m["reason"] for m in g["members"]}
        self.assertFalse(reasons[bad].startswith("lower codec class"), reasons)

    def test_dated_copy_beats_bigger_dateless_copy(self):
        # same picture: a dated JPEG (smaller, lower codec class) beats a dateless
        # PNG because a capture date now outranks codec class and bitrate/size.
        big = self.img("a/big.png", "640x480")
        small = self.img("z/small.jpg", "640x480", q=12)
        subprocess.run(["exiftool", "-overwrite_original", "-q", "-q",
                        "-DateTimeOriginal=2021:01:02 03:04:05", small], check=True)
        plan, _, _ = self.scan()
        self.assertEqual(len(plan["groups"]), 1)
        g = plan["groups"][0]
        self.assertEqual(g["keeper"], small)
        reasons = {m["path"]: m["reason"] for m in g["members"]}
        self.assertEqual(reasons[big], "no capture date (the other copy is dated)")

    def test_live_photo_wins_tie_then_lexicographic_and_deterministic(self):
        src = self.img("tmp/src.jpg", "640x480", q=2)
        for d in ("a", "b", "c"):
            os.makedirs(os.path.join(self.lib, d))
            shutil.copyfile(src, os.path.join(self.lib, d, "IMG_1.jpg"))
        shutil.rmtree(os.path.join(self.lib, "tmp"))
        mov = os.path.join(self.lib, "c", "IMG_1.mov")
        subprocess.run(FF + ["-f", "lavfi", "-i", "testsrc2=size=64x64:rate=5", "-t", "1", mov], check=True)
        plan, _, _ = self.scan()
        self.assertEqual(plan["groups"][0]["keeper"], os.path.join(self.lib, "c", "IMG_1.jpg"))
        os.remove(mov)
        plan1, raw1, _ = self.scan()
        self.assertEqual(plan1["groups"][0]["keeper"], os.path.join(self.lib, "a", "IMG_1.jpg"))
        # same input, twice (second run reuses the cache of its own out dir only when
        # --cache is shared): byte-identical apart from `created`
        cache = os.path.join(self.tmp, "shared.sqlite")
        _, raw2, _ = self.scan("--cache", cache)
        _, raw3, _ = self.scan("--cache", cache)
        self.assertEqual(strip_created(raw1), strip_created(raw2))
        self.assertEqual(strip_created(raw2), strip_created(raw3))


def strip_created(raw):
    d = json.loads(raw)
    d.pop("created")
    return json.dumps(d, sort_keys=True, indent=1, ensure_ascii=False)


if __name__ == "__main__":
    unittest.main()
