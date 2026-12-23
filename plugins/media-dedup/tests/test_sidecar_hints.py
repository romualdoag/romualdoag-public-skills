#!/usr/bin/env python3
"""Sidecar hint content comparison tests (issue #589).

Hints must fire only when a duplicate really holds metadata the keeper lacks:
Takeout JSON sidecars compare description/favorited/people/geoData/photoTakenTime
(people as a set, coordinates rounded); XMP sidecars compare ratings, labels,
regions and keywords. Unknown sidecar types and unreadable files keep the
conservative warning.

Run: python3 -I plugins/media-dedup/tests/test_sidecar_hints.py
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
import unittest.mock as mock

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPTS = os.path.join(os.path.dirname(HERE), "skills", "media-dedup", "scripts")
sys.path.insert(0, SCRIPTS)
import scan  # noqa: E402

FF = ["ffmpeg", "-nostdin", "-v", "error", "-y"]
HAVE_TOOLS = bool(shutil.which("ffmpeg") and shutil.which("exiftool"))


def member(path, sidecars, keeper=False, **kw):
    m = {"path": path, "keeper": keeper, "sidecars": list(sidecars)}
    m.update(kw)
    return m


def xmp_text(rating=None, label=None, keywords=(), names=()):
    parts = ["<x:xmpmeta xmlns:x='adobe:ns:meta/'><rdf:RDF xmlns:rdf='r'>"
             "<rdf:Description>"]
    if rating is not None:
        parts.append(f"<xmp:Rating>{rating}</xmp:Rating>")
    if label is not None:
        parts.append(f"<xmp:Label>{label}</xmp:Label>")
    if keywords:
        parts.append("<dc:subject><rdf:Bag>"
                     + "".join(f"<rdf:li>{k}</rdf:li>" for k in keywords)
                     + "</rdf:Bag></dc:subject>")
    if names:
        parts.append("<mwg-rs:RegionList><rdf:Bag>"
                     + "".join("<rdf:li rdf:parseType='Resource'>"
                               f"<mwg-rs:Name>{n}</mwg-rs:Name></rdf:li>"
                               for n in names)
                     + "</rdf:Bag></mwg-rs:RegionList>")
    parts.append("</rdf:Description></rdf:RDF></x:xmpmeta>")
    return "".join(parts)


class Tmp(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="dedup_sidecar_")
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)

    def p(self, *parts):
        return os.path.join(self.tmp, *parts)

    def write(self, rel, text):
        path = self.p(rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(text)
        return path

    def json_sc(self, rel, data):
        return self.write(rel, json.dumps(data))

    def pair(self, keeper_sidecars, loser_sidecars, **keeper_kw):
        keeper = member(self.p("a", "keep.jpg"), keeper_sidecars, keeper=True, **keeper_kw)
        loser = member(self.p("z", "lose.jpg"), loser_sidecars)
        return keeper, loser


class JsonContentHints(Tmp):
    def test_equivalent_json_sidecars_under_different_names_no_hint(self):
        base = {"title": "a.jpg", "description": "  ", "favorited": False,
                "people": [{"name": "Alice"}, {"name": "Bob"}],
                "geoData": {"latitude": 10.12344, "longitude": 20.65444},
                "photoTakenTime": {"timestamp": "1600000000"}}
        a = self.json_sc("a/keep.jpg.json", dict(base, title="keep.jpg"))
        b = self.json_sc("z/lose.jpg.json", {
            "title": "lose.jpg", "description": "",
            "favorited": False,
            "people": [{"name": "Bob"}, {"name": "Alice"}],
            "geoData": {"latitude": 10.12341, "longitude": 20.65441},
            "photoTakenTime": {"timestamp": 1600000000},
        })
        keeper, loser = self.pair([a], [b])
        self.assertEqual(scan.sidecar_hints(keeper, [keeper, loser]), [])

    def test_extra_person_gps_description_hints_name_the_field(self):
        plain = {"title": "keep.jpg", "people": [],
                 "geoData": {"latitude": 0.0, "longitude": 0.0},
                 "photoTakenTime": {"timestamp": "1600000000"}}
        cases = [
            ("people", {"people": [{"name": "Extra Person"}]}),
            ("GPS", {"geoData": {"latitude": 10.5, "longitude": 20.5}}),
            ("description", {"description": "a note only the loser has"}),
        ]
        for field, extra in cases:
            with self.subTest(field=field):
                a = self.json_sc(f"{field}/a/keep.jpg.json", plain)
                b = self.json_sc(f"{field}/z/lose.jpg.json", dict(plain, **extra))
                keeper, loser = self.pair([a], [b])
                hints = scan.sidecar_hints(keeper, [keeper, loser])
                self.assertEqual(len(hints), 1, hints)
                self.assertIn(field, hints[0])
                self.assertIn(b, hints[0])

    def test_multiple_extra_fields_are_one_hint_listing_them(self):
        plain = {"title": "keep.jpg", "people": [],
                 "geoData": {"latitude": 0.0, "longitude": 0.0}}
        rich = {"title": "lose.jpg", "people": [{"name": "Alice"}],
                "geoData": {"latitude": 10.5, "longitude": 20.5},
                "description": "note"}
        a = self.json_sc("a/keep.jpg.json", plain)
        b = self.json_sc("z/lose.jpg.json", rich)
        keeper, loser = self.pair([a], [b])
        hints = scan.sidecar_hints(keeper, [keeper, loser])
        self.assertEqual(len(hints), 1, hints)
        for field in ("people", "GPS", "description"):
            self.assertIn(field, hints[0])

    def test_unreadable_sidecar_keeps_conservative_hint(self):
        bad = self.write("z/lose.jpg.json", '{"title": ')
        keeper, loser = self.pair([], [bad])
        hints = scan.sidecar_hints(keeper, [keeper, loser])
        self.assertEqual(len(hints), 1, hints)
        self.assertIn("the keeper lacks", hints[0])
        self.assertIn(bad, hints[0])

    def test_unreadable_loser_sidecar_when_keeper_has_same_type_keeps_hint(self):
        a = self.json_sc("a/keep.jpg.json", {"title": "keep.jpg"})
        bad = self.write("z/lose.jpg.json", "not json")
        keeper, loser = self.pair([a], [bad])
        hints = scan.sidecar_hints(keeper, [keeper, loser])
        self.assertEqual(len(hints), 1, hints)

    def test_missing_sidecar_keeps_conservative_hint(self):
        keeper, loser = self.pair([], [self.p("z", "missing.xmp")])
        hints = scan.sidecar_hints(keeper, [keeper, loser])
        self.assertEqual(len(hints), 1, hints)

    def test_unknown_sidecar_type_keeps_conservative_warning(self):
        aae = self.write("z/lose.jpg.aae",
                         "<plist><dict><key>faces</key><array/></dict></plist>")
        keeper, loser = self.pair([], [aae])
        hints = scan.sidecar_hints(keeper, [keeper, loser])
        self.assertEqual(len(hints), 1, hints)
        self.assertIn("ratings/labels may live there", hints[0])
        self.assertIn(aae, hints[0])

        keeper_aae = self.write("a/keep.jpg.aae", "<plist/>")
        keeper2, loser2 = self.pair([keeper_aae], [aae])
        self.assertEqual(len(scan.sidecar_hints(keeper2, [keeper2, loser2])), 1)

    def test_conflicting_date_is_recorded_not_hinted(self):
        a = self.json_sc("a/keep.jpg.json", {
            "title": "keep.jpg",
            "people": [{"name": "Alice"}],
            "photoTakenTime": {"timestamp": "1600000000"}})
        b = self.json_sc("z/lose.jpg.json", {
            "title": "lose.jpg",
            "people": [{"name": "Alice"}],
            "photoTakenTime": {"timestamp": "1700000000"}})
        keeper, loser = self.pair([a], [b])
        hints, conflicts = scan.sidecar_review(keeper, [keeper, loser])
        self.assertEqual(hints, [])
        self.assertEqual(len(conflicts), 1, conflicts)
        self.assertIn("capture date", conflicts[0])
        self.assertIn(self.p("z", "lose.jpg"), conflicts[0])

    def test_conflicting_gps_and_description_are_recorded(self):
        a = self.json_sc("a/keep.jpg.json", {
            "title": "keep.jpg", "description": "keeper note",
            "geoData": {"latitude": 1.0, "longitude": 2.0}})
        b = self.json_sc("z/lose.jpg.json", {
            "title": "lose.jpg", "description": "other note",
            "geoData": {"latitude": 3.0, "longitude": 4.0}})
        keeper, loser = self.pair([a], [b])
        hints, conflicts = scan.sidecar_review(keeper, [keeper, loser])
        self.assertEqual(hints, [])
        self.assertTrue(any("description" in c for c in conflicts), conflicts)
        self.assertTrue(any("GPS" in c for c in conflicts), conflicts)

    def test_favorited_extra_is_hinted(self):
        a = self.json_sc("a/keep.jpg.json", {"title": "keep.jpg", "favorited": False})
        b = self.json_sc("z/lose.jpg.json", {"title": "lose.jpg", "favorited": True})
        keeper, loser = self.pair([a], [b])
        hints = scan.sidecar_hints(keeper, [keeper, loser])
        self.assertEqual(len(hints), 1, hints)
        self.assertIn("favorited", hints[0])

    def test_placeholder_sidecar_is_not_read(self):
        sc = self.json_sc("z/lose.jpg.json", {"title": "lose.jpg",
                                              "description": "x"})
        keeper, loser = self.pair([], [sc])

        class FakeWin:
            st_blocks = 8
            st_flags = 0
            st_file_attributes = 0x00400000  # RECALL_ON_DATA_ACCESS
            st_size = 100

        real_stat = os.stat
        target = os.path.realpath(sc)

        def fake_stat(path, *a, **k):
            if os.path.realpath(path) == target:
                return FakeWin()
            return real_stat(path, *a, **k)

        real_open = open
        opened = []

        def spy_open(path, *a, **k):
            if os.path.realpath(str(path)) == target:
                opened.append(str(path))
            return real_open(path, *a, **k)

        with mock.patch.object(os, "stat", side_effect=fake_stat), \
                mock.patch("builtins.open", side_effect=spy_open):
            hints = scan.sidecar_hints(keeper, [keeper, loser])
        self.assertEqual(opened, [], "a placeholder sidecar must never be opened")
        self.assertEqual(len(hints), 1, hints)
        self.assertIn("the keeper lacks", hints[0])


class XmpContentHints(Tmp):
    def test_equivalent_xmp_content_no_hint(self):
        a = self.write("a/keep.jpg.xmp", xmp_text(4, "Red", ["trip", "beach"],
                                                  ["Alice"]))
        b = self.write("z/lose.jpg.xmp", xmp_text(4, "Red", ["beach", "trip"],
                                                  ["Alice"]))
        keeper, loser = self.pair([a], [b])
        self.assertEqual(scan.sidecar_hints(keeper, [keeper, loser]), [])

    def test_extra_xmp_fields_are_hinted_by_name(self):
        cases = [
            ("label", xmp_text(4, "Red"), xmp_text(4, "Blue")),
            ("keywords", xmp_text(4, "Red", ["trip"]),
             xmp_text(4, "Red", ["trip", "beach"])),
            ("regions", xmp_text(4, "Red"),
             xmp_text(4, "Red", names=["Alice"])),
        ]
        for field, keep_text, lose_text in cases:
            with self.subTest(field=field):
                a = self.write(f"{field}/a/keep.jpg.xmp", keep_text)
                b = self.write(f"{field}/z/lose.jpg.xmp", lose_text)
                keeper, loser = self.pair([a], [b])
                hints = scan.sidecar_hints(keeper, [keeper, loser])
                self.assertEqual(len(hints), 1, hints)
                self.assertIn(field, hints[0])

    def test_extra_rating_is_missing_when_keeper_has_none(self):
        a = self.write("a/keep.jpg.xmp", xmp_text(None, "Red"))
        b = self.write("z/lose.jpg.xmp", xmp_text(5, "Red"))
        keeper, loser = self.pair([a], [b])
        hints = scan.sidecar_hints(keeper, [keeper, loser])
        self.assertEqual(len(hints), 1, hints)
        self.assertIn("rating", hints[0])

    def test_conflicting_rating_recorded_not_hinted(self):
        a = self.write("a/keep.jpg.xmp", xmp_text(4, "Red"))
        b = self.write("z/lose.jpg.xmp", xmp_text(5, "Red"))
        keeper, loser = self.pair([a], [b])
        hints, conflicts = scan.sidecar_review(keeper, [keeper, loser])
        self.assertEqual(hints, [])
        self.assertEqual(len(conflicts), 1, conflicts)
        self.assertIn("rating", conflicts[0])


@unittest.skipUnless(HAVE_TOOLS, "needs ffmpeg + exiftool")
class EndToEnd(unittest.TestCase):
    """Plan-level fixture: verdicts/keeper unchanged, hints only for real extras."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="dedup_sidecar_e2e_")
        self.lib = os.path.join(self.tmp, "lib")
        os.makedirs(self.lib)
        self.n = 0
        self.master = os.path.join(self.tmp, "master.jpg")
        subprocess.run(FF + ["-f", "lavfi", "-i",
                             "color=c=0x3366aa:s=320x240:d=1", "-frames:v", "1",
                             self.master], check=True)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def pair(self, keep_json, lose_json):
        for d in ("a", "z"):
            os.makedirs(os.path.join(self.lib, d), exist_ok=True)
        keep = os.path.join(self.lib, "a", "keep.jpg")
        lose = os.path.join(self.lib, "z", "lose.jpg")
        shutil.copyfile(self.master, keep)
        shutil.copyfile(self.master, lose)
        for media, data in ((keep, keep_json), (lose, lose_json)):
            with open(media + ".json", "w", encoding="utf-8") as fh:
                json.dump(data, fh)
        return keep, lose

    def scan(self):
        self.n += 1
        out = os.path.join(self.tmp, f"out{self.n}")
        subprocess.run([sys.executable, "-I", os.path.join(SCRIPTS, "scan.py"),
                        self.lib, "--out", out, "--min-age", "0", "--no-thumbs",
                        "--reference", os.path.join(self.lib, "a")],
                       check=True, capture_output=True, text=True)
        with open(os.path.join(out, "plan.json"), encoding="utf-8") as fh:
            plan = json.load(fh)
        with open(os.path.join(out, "summary.txt"), encoding="utf-8") as fh:
            summary = fh.read()
        return plan, summary

    def test_equivalent_json_sidecars_no_hint_and_keeper_unchanged(self):
        base = {"people": [{"name": "Alice"}],
                "geoData": {"latitude": 10.12344, "longitude": 20.65444},
                "photoTakenTime": {"timestamp": "1600000000"},
                "description": "holiday"}
        keep, lose = self.pair(dict(base, title="keep.jpg"),
                               dict(base, title="lose.jpg",
                                    people=[{"name": "Alice"}],
                                    geoData={"latitude": 10.12341,
                                             "longitude": 20.65441}))
        plan, summary = self.scan()
        self.assertEqual(len(plan["groups"]), 1)
        g = plan["groups"][0]
        self.assertEqual(g["tier"], "exact")
        self.assertEqual(g["keeper"], keep)
        self.assertEqual(g["metadata_hints"], [])
        self.assertEqual(g["metadata_conflicts"], [])
        self.assertIn("metadata hints (keeper lacks date/GPS/people tags a duplicate has): "
                      "0 (people 0, GPS 0, date 0, description 0)", summary)
        self.assertIn("metadata conflicts (duplicate has a different value for a field "
                      "the keeper has): 0", summary)

    def test_extra_fields_each_one_hint_naming_field(self):
        base = {"title": "keep.jpg", "people": [],
                "geoData": {"latitude": 0.0, "longitude": 0.0}}
        cases = [
            ("people", {"people": [{"name": "Extra Person"}]}),
            ("GPS", {"geoData": {"latitude": 10.5, "longitude": 20.5}}),
            ("description", {"description": "only the loser has this"}),
        ]
        for field, extra in cases:
            with self.subTest(field=field):
                self.tearDown()
                self.setUp()
                self.pair(base, dict(base, title="lose.jpg", **extra))
                plan, summary = self.scan()
                g = plan["groups"][0]
                self.assertEqual(len(g["metadata_hints"]), 1, g["metadata_hints"])
                self.assertIn(field, g["metadata_hints"][0])
                self.assertIn(f"{field} 1", summary)

    def test_conflicting_date_counted_separately(self):
        base = {"title": "keep.jpg", "people": [{"name": "Alice"}]}
        self.pair(dict(base, photoTakenTime={"timestamp": "1600000000"}),
                  dict(base, title="lose.jpg",
                       photoTakenTime={"timestamp": "1700000000"}))
        plan, summary = self.scan()
        g = plan["groups"][0]
        self.assertEqual(g["metadata_hints"], [])
        self.assertEqual(len(g["metadata_conflicts"]), 1, g["metadata_conflicts"])
        self.assertIn("capture date", g["metadata_conflicts"][0])
        self.assertIn("metadata conflicts (duplicate has a different value for a field "
                      "the keeper has): 1", summary)


if __name__ == "__main__":
    unittest.main(verbosity=2)
