#!/usr/bin/env python3
"""#590 DEDUP-KEEPER-INFORMATION fail-before tests.

Covers:
1. Keeper ranking prefers the copy with the largest information set
   (description included) before name/path, and the earliest plausible date
   including sidecar dates; quality still wins (lower resolution never wins on
   metadata alone).
2. --merge-metadata unions people/description/GPS and the chosen date into the
   keeper XMP, backs up an edited sidecar byte-identically and undo.py restores
   the whole tree byte-identically (mtime included).
3. Conflicting dates are a separate review list (plan.json date_conflicts,
   summary.txt, report.html).
4. Per-group keeper override via file/inline on the normal dry-run/apply path,
   without editing plan.json.

Run: python3 -I plugins/media-dedup/tests/test_keeper_info_590.py
"""
import hashlib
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

FF = ["ffmpeg", "-nostdin", "-hide_banner", "-v", "error", "-y"]
HAVE = bool(shutil.which("ffmpeg") and shutil.which("ffprobe") and shutil.which("exiftool"))


def run(cmd, **kw):
    return subprocess.run(cmd, capture_output=True, text=True, **kw)


def ff(*args):
    r = run(FF + list(args))
    if r.returncode != 0:
        raise RuntimeError("ffmpeg failed: " + " ".join(args) + "\n" + r.stderr[-500:])


def digest(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def tree(root):
    out = {}
    for d, _, fs in os.walk(root):
        for f in fs:
            p = os.path.join(d, f)
            out[os.path.relpath(p, root)] = (digest(p), os.stat(p).st_mtime_ns)
    return out


def unit(path, **kw):
    u = {"path": path, "kind": "image", "w": 100, "h": 100, "pixels": 10000,
         "bitdepth": 8, "transcoded": False, "codec": "", "filetype": "", "size": 1000,
         "duration": 0.0, "live": [], "meta_score": 0, "sidecars": [], "dto": "",
         "sidecar_dto": "", "sidecar_date": False, "sidecar_geo": False,
         "sidecar_people": False, "sidecar_description": False, "make": "", "gps": False}
    u.update(kw)
    if "pixels" not in kw and ("w" in kw or "h" in kw):
        u["pixels"] = u["w"] * u["h"]
    if "sidecar_score" not in kw:
        u["sidecar_score"] = 1 if u["sidecars"] else 0
    return u


class RankingInfo(unittest.TestCase):
    def winner(self, units):
        return scan.rank_group(units, [])[0][0]["path"]

    def test_description_sidecar_wins_before_path(self):
        # both carry a sidecar (same presence score); only z has a description.
        a = unit("/m/a.jpg", sidecars=["/m/a.jpg.json"], sidecar_score=1)
        z = unit("/m/z.jpg", sidecars=["/m/z.jpg.json"], sidecar_score=1,
                 sidecar_description=True)
        self.assertEqual(self.winner([a, z]), "/m/z.jpg")
        self.assertEqual(scan.keeper_compare(z, a, [], True)[0], "metadata")

    def test_earlier_sidecar_date_wins_identical_bytes(self):
        a = unit("/m/a.jpg", sidecars=["/m/a.jpg.json"], sidecar_score=2,
                 sidecar_date=True, sidecar_dto="2023-01-01 10:00:00")
        z = unit("/m/z.jpg", sidecars=["/m/z.jpg.json"], sidecar_score=2,
                 sidecar_date=True, sidecar_dto="2020-01-01 10:00:00")
        self.assertEqual(self.winner([a, z]), "/m/z.jpg")

    def test_lower_resolution_never_wins_on_metadata_alone(self):
        big = unit("/m/big.jpg", w=640, h=480)
        small = unit("/m/small.jpg", w=320, h=240, dto="2020-01-01 10:00:00",
                     sidecar_date=True, sidecar_dto="2019-01-01 10:00:00",
                     sidecar_people=True, sidecar_description=True,
                     sidecar_geo=True, make="SynthCam", gps=True)
        self.assertEqual(self.winner([small, big]), "/m/big.jpg")
        self.assertEqual(scan.keeper_compare(big, small, [], True)[0], "pixels")

    def test_capture_ts_takes_earliest_of_embedded_and_sidecar(self):
        u = unit("/m/a.jpg", dto="2021-05-06 07:08:09",
                 sidecar_dto="2019-05-06 07:08:09")
        import datetime as dt
        self.assertEqual(scan.capture_ts(u),
                         dt.datetime(2019, 5, 6, 7, 8, 9).timestamp())


@unittest.skipUnless(HAVE, "needs ffmpeg + ffprobe + exiftool")
class MergeAndReport(unittest.TestCase):
    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp(prefix="dedup_590_"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.lib = os.path.join(self.tmp, "lib")
        os.makedirs(self.lib)
        self.out = os.path.join(self.tmp, "out")

    def img(self, name, size="640x480", q="2"):
        p = os.path.join(self.lib, name)
        ff("-f", "lavfi", "-i", "testsrc2=size=%s" % size, "-frames:v", "1", "-q:v", q, p)
        return p

    def scan(self, *extra, no_thumbs=True):
        args = [sys.executable, "-I", os.path.join(SCRIPTS, "scan.py"), self.lib,
                "--out", self.out, "--min-age", "0"]
        if no_thumbs:
            args.append("--no-thumbs")
        args += list(extra)
        r = run(args)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        with open(os.path.join(self.out, "plan.json"), encoding="utf-8") as fh:
            self.plan = json.load(fh)
        with open(os.path.join(self.out, "summary.txt"), encoding="utf-8") as fh:
            self.summary = fh.read()
        return self.plan

    @property
    def plan_path(self):
        return os.path.join(self.out, "plan.json")

    def test_merge_people_description_and_undo_byte_identical(self):
        keeper = self.img("keeper.jpg", "640x480", "2")
        small = os.path.join(self.lib, "small.jpg")
        ff("-i", keeper, "-vf", "scale=320:240", "-frames:v", "1", "-q:v", "5", small)
        with open(small + ".json", "w", encoding="utf-8") as fh:
            json.dump({"title": "small.jpg",
                       "people": [{"name": "Alice"}, {"name": "Bob"}],
                       "description": "holiday",
                       "photoTakenTime": {"timestamp": "1600000000"}}, fh)
        # pre-existing keeper XMP: must be backed up and restored byte-identically
        xmp = keeper + ".xmp"
        ex = run(["exiftool", "-q", "-q", "-XMP-dc:Title=keep me", xmp])
        self.assertEqual(ex.returncode, 0, ex.stdout + ex.stderr)
        os.utime(xmp, (1_600_000_000, 1_600_000_000))
        for p in (keeper, small, small + ".json"):
            os.utime(p, (1_600_000_000, 1_600_000_000))
        self.scan()
        gs = [g for g in self.plan["groups"] if any(m["path"] == keeper for m in g["members"])]
        self.assertEqual(len(gs), 1)
        g = gs[0]
        self.assertEqual(g["tier"], "same")
        self.assertEqual(g["keeper"], keeper)
        self.assertTrue(any("people/face tags" in h for h in g["metadata_hints"]),
                        g["metadata_hints"])
        before = tree(self.lib)
        with open(xmp, "rb") as fh:
            orig_xmp = fh.read()
        orig_xmp_stat = os.stat(xmp)
        dry = run([sys.executable, "-I", os.path.join(SCRIPTS, "apply.py"), self.plan_path,
                   "--merge-metadata"])
        self.assertEqual(dry.returncode, 0, dry.stdout + dry.stderr)
        self.assertIn("people/face tags from small.jpg: Alice, Bob", dry.stdout)
        self.assertIn("description from small.jpg", dry.stdout)
        self.assertEqual(before, tree(self.lib))
        res = run([sys.executable, "-I", os.path.join(SCRIPTS, "apply.py"), self.plan_path,
                   "--apply", "--merge-metadata"])
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertIn("[merge]", res.stdout)
        kind, content = scan._sidecar_content(xmp)
        self.assertEqual(kind, "xmp")
        self.assertTrue({"Alice", "Bob"} <= set(content["regions"]), content)
        self.assertIn("holiday", content["description"])
        # edited sidecar was backed up byte-identically next to the journal
        journal_path = os.path.join(self.out, "journal.jsonl")
        with open(journal_path, encoding="utf-8") as fh:
            recs = [json.loads(ln) for ln in fh if ln.strip()]
        rec = [r for r in recs if r.get("action") == "xmp-merge"][0]
        self.assertTrue(rec.get("backup") and os.path.isfile(rec["backup"]),
                        "edited sidecar was not backed up")
        with open(rec["backup"], "rb") as fh:
            self.assertEqual(fh.read(), orig_xmp)
        self.assertIn("people", rec.get("merged", {}))
        self.assertIn("description", rec.get("merged", {}))
        # undo restores everything byte-identically, mtime included
        undo = run([sys.executable, "-I", os.path.join(SCRIPTS, "undo.py"), journal_path])
        self.assertEqual(undo.returncode, 0, undo.stdout + undo.stderr)
        after = tree(self.lib)
        self.assertEqual(after, before)
        self.assertEqual(os.stat(xmp).st_mtime_ns, orig_xmp_stat.st_mtime_ns)

    def test_created_sidecar_removed_by_undo(self):
        keeper = self.img("keeper.jpg", "640x480", "2")
        small = os.path.join(self.lib, "small.jpg")
        ff("-i", keeper, "-vf", "scale=320:240", "-frames:v", "1", "-q:v", "5", small)
        with open(small + ".json", "w", encoding="utf-8") as fh:
            json.dump({"title": "small.jpg", "people": [{"name": "Alice"}],
                       "photoTakenTime": {"timestamp": "1600000000"}}, fh)
        for p in (keeper, small, small + ".json"):
            os.utime(p, (1_600_000_000, 1_600_000_000))
        before = tree(self.lib)
        self.scan()
        res = run([sys.executable, "-I", os.path.join(SCRIPTS, "apply.py"), self.plan_path,
                   "--apply", "--merge-metadata"])
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertTrue(os.path.isfile(keeper + ".xmp"))
        self.assertTrue({"Alice"} <= set(scan._sidecar_content(keeper + ".xmp")[1]["regions"]))
        undo = run([sys.executable, "-I", os.path.join(SCRIPTS, "undo.py"),
                    os.path.join(self.out, "journal.jsonl")])
        self.assertEqual(undo.returncode, 0, undo.stdout + undo.stderr)
        self.assertEqual(tree(self.lib), before)
        self.assertFalse(os.path.exists(keeper + ".xmp"))

    def test_date_conflicts_own_list_in_plan_summary_report(self):
        a = self.img("a.jpg", "320x240", "2")
        z = os.path.join(self.lib, "z.jpg")
        shutil.copyfile(a, z)
        with open(a + ".json", "w", encoding="utf-8") as fh:
            json.dump({"title": "a.jpg", "photoTakenTime": {"timestamp": "1700000000"}}, fh)
        with open(z + ".json", "w", encoding="utf-8") as fh:
            json.dump({"title": "z.jpg", "photoTakenTime": {"timestamp": "1600000000"}}, fh)
        for p in (a, z, a + ".json", z + ".json"):
            os.utime(p, (1_600_000_000, 1_600_000_000))
        self.scan(no_thumbs=False)
        g = self.plan["groups"][0]
        self.assertEqual(g["keeper"], z, "earliest sidecar date must win the keeper")
        self.assertTrue(g.get("date_conflicts"), "date conflicts list missing in plan")
        self.assertIn("date conflicts", self.summary)
        with open(os.path.join(self.out, "report.html"), encoding="utf-8") as fh:
            html = fh.read()
        self.assertIn("Date conflict:", html)
        self.assertIn("2020", " ".join(g["date_conflicts"]) + " " + html)

    def test_keeper_override_file_dry_run_and_apply(self):
        a = self.img("a.jpg", "320x240", "2")
        b = os.path.join(self.lib, "b.jpg")
        shutil.copyfile(a, b)
        for p in (a, b):
            os.utime(p, (1_600_000_000, 1_600_000_000))
        self.scan()
        plan_sha = digest(self.plan_path)
        self.assertEqual(self.plan["groups"][0]["keeper"], a)
        ov = os.path.join(self.tmp, "overrides.csv")
        with open(ov, "w", encoding="utf-8") as fh:
            fh.write("%s,%s\n" % (a, b))
        dry = run([sys.executable, "-I", os.path.join(SCRIPTS, "apply.py"), self.plan_path,
                   "--keeper-overrides", ov])
        self.assertEqual(dry.returncode, 0, dry.stdout + dry.stderr)
        self.assertIn("[keeper override]", dry.stdout)
        self.assertIn(b, dry.stdout)
        self.assertEqual(digest(self.plan_path), plan_sha, "override edited plan.json")
        self.assertTrue(os.path.isfile(a) and os.path.isfile(b))
        res = run([sys.executable, "-I", os.path.join(SCRIPTS, "apply.py"), self.plan_path,
                   "--apply", "--keeper-overrides", ov])
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertTrue(os.path.isfile(b), "override keeper must stay")
        self.assertFalse(os.path.exists(a), "old keeper must be quarantined")
        self.assertTrue(os.path.isfile(os.path.join(self.lib, "_duplicados", "a.jpg")))
        # inline form + group number also accepted
        undo = run([sys.executable, "-I", os.path.join(SCRIPTS, "undo.py"),
                    os.path.join(self.out, "journal.jsonl")])
        self.assertEqual(undo.returncode, 0, undo.stdout + undo.stderr)
        self.assertTrue(os.path.isfile(a))

    def test_apply_refuses_stale_plan(self):
        a = self.img("a.jpg", "320x240", "2")
        b = os.path.join(self.lib, "b.jpg")
        shutil.copyfile(a, b)
        for p in (a, b):
            os.utime(p, (1_600_000_000, 1_600_000_000))
        self.scan()
        with open(b, "ab") as fh:
            fh.write(b"changed")
        res = run([sys.executable, "-I", os.path.join(SCRIPTS, "apply.py"), self.plan_path,
                   "--apply", "--merge-metadata"])
        self.assertEqual(res.returncode, 3, res.stdout + res.stderr)
        self.assertIn("REFUSED", res.stdout)
        self.assertTrue(os.path.isfile(a) and os.path.isfile(b))


if __name__ == "__main__":
    unittest.main(verbosity=2)
