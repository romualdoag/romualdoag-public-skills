#!/usr/bin/env python3
"""DEDUP-MANIFEST-VANISH (#482): a media member, sidecar or Live partner that
vanishes/unreadable during the manifest phase must not abort the scan.

Fail-before: scan.py's manifest loop called os.stat/sha256_cached without
OSError handling, so the run died with FileNotFoundError after phases 1-7/8
leaving only units.jsonl (no plan.json/report.*/summary.txt).  Now the run
exits 0, reports the path in skipped, drops every group/related pair that
references it, and never leaves a group path out of the manifest.
Run: python3 -I plugins/media-dedup/tests/test_manifest_vanished.py
"""
import base64
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPTS = os.path.normpath(os.path.join(HERE, os.pardir, "skills", "media-dedup", "scripts"))
FF = ["ffmpeg", "-nostdin", "-hide_banner", "-v", "error", "-y"]
HAVE = bool(shutil.which("ffmpeg") and shutil.which("ffprobe") and shutil.which("exiftool"))
PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAusB9Y9Zl1sAAAAASUVORK5CYII=")
XML = b'<x:xmpmeta xmlns:x="adobe:ns:meta/"><rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#"></rdf:RDF></x:xmpmeta>'

HOOK = r'''
import os, sys
scripts, lib, out, target = sys.argv[1:5]
sys.path.insert(0, scripts)
import scan
import medialib as ml
orig = ml.sha256_cached
fired = []

def hook(cache, path, versions=None, min_age_s=0):
    if not fired:
        fired.append(path)
        try:
            os.unlink(target)
        except OSError:
            pass
    return orig(cache, path, versions, min_age_s)

ml.sha256_cached = hook
sys.argv = ["scan.py", lib, "--out", out, "--min-age", "0", "--cache", "",
            "--jobs", "1", "--exact-only"]
scan._main()
'''


def write(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as fh:
        fh.write(data)


def run_scan(lib, out, target=None):
    env = dict(os.environ)
    env["XDG_CACHE_HOME"] = os.path.join(os.path.dirname(out), "xdg")
    if target is None:
        cmd = [sys.executable, "-I", os.path.join(SCRIPTS, "scan.py"), lib,
               "--out", out, "--min-age", "0", "--cache", "", "--jobs", "1",
               "--exact-only"]
        return subprocess.run(cmd, capture_output=True, text=True, env=env, timeout=300)
    cmd = [sys.executable, "-I", "-c", HOOK, SCRIPTS, lib, out, target]
    return subprocess.run(cmd, capture_output=True, text=True, env=env, timeout=300)


def plan_paths(plan):
    paths = set()
    for g in plan.get("groups", []):
        for m in g["members"]:
            paths.add(m["path"])
            paths.update(m.get("sidecars", []))
            paths.update(m.get("live", []))
    for r in plan.get("related", []):
        paths.add(r["a"])
        paths.add(r["b"])
    return paths


@unittest.skipUnless(HAVE, "needs ffmpeg + ffprobe + exiftool")
class ManifestVanish(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="dedup_manifest_vanish_")
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)

    def load(self, out):
        with open(os.path.join(out, "plan.json"), encoding="utf-8") as fh:
            return json.load(fh)

    def check_vanish(self, lib, target, name):
        base_out = os.path.join(self.tmp, name + "-base")
        r0 = run_scan(lib, base_out)
        self.assertEqual(r0.returncode, 0, r0.stdout + r0.stderr[-2000:])
        plan0 = self.load(base_out)
        self.assertIn(target, plan_paths(plan0),
                      "baseline fixture must plan the target path %s" % target)
        out = os.path.join(self.tmp, name + "-out")
        r = run_scan(lib, out, target)
        self.assertEqual(r.returncode, 0,
                         "scan aborted on vanished file:\n%s\n%s" % (r.stdout, r.stderr[-3000:]))
        self.assertNotIn("Traceback", r.stdout + r.stderr)
        for fname in ("plan.json", "report.csv", "report.html", "summary.txt"):
            self.assertTrue(os.path.isfile(os.path.join(out, fname)),
                            "missing %s after manifest vanish" % fname)
        plan = self.load(out)
        skipped = {s["path"]: s["reason"] for s in plan.get("skipped", [])}
        self.assertIn(target, skipped, "vanished path not in skipped: %r" % plan.get("skipped"))
        self.assertIn("manifest", skipped.get(target, "").lower())
        self.assertNotIn(target, plan_paths(plan),
                         "vanished path still referenced by a group/related pair")
        for g in plan.get("groups", []):
            for m in g["members"]:
                for p in [m["path"]] + list(m.get("sidecars", [])) + list(m.get("live", [])):
                    self.assertIn(p, plan["manifest"],
                                  "group path %s has no manifest entry" % p)
        with open(os.path.join(out, "summary.txt"), encoding="utf-8") as fh:
            summary = fh.read()
        self.assertIn("vanished during manifest", summary)

    def test_media_member_vanishes(self):
        lib = os.path.join(self.tmp, "lib-media")
        write(os.path.join(lib, "a.png"), PNG)
        write(os.path.join(lib, "b.png"), PNG)
        self.check_vanish(lib, os.path.join(lib, "b.png"), "media")

    def test_sidecar_vanishes(self):
        lib = os.path.join(self.tmp, "lib-side")
        write(os.path.join(lib, "a.png"), PNG)
        write(os.path.join(lib, "b.png"), PNG)
        xmp = os.path.join(lib, "a.png.xmp")
        write(xmp, XML)
        self.check_vanish(lib, xmp, "sidecar")

    def test_live_partner_vanishes(self):
        lib = os.path.join(self.tmp, "lib-live")
        os.makedirs(lib)
        still = os.path.join(self.tmp, "src.jpg")
        subprocess.run(FF + ["-f", "lavfi", "-i", "testsrc2=size=64x48", "-frames:v", "1",
                             "-q:v", "2", still], check=True)
        video = os.path.join(self.tmp, "src.mp4")
        subprocess.run(FF + ["-f", "lavfi", "-i", "color=c=blue:size=64x48:rate=10",
                             "-t", "2", "-c:v", "libx264", "-preset", "ultrafast",
                             "-pix_fmt", "yuv420p", "-an", video], check=True)
        for stem in ("A", "B"):
            shutil.copyfile(still, os.path.join(lib, stem + ".jpg"))
            shutil.copyfile(video, os.path.join(lib, stem + ".mp4"))
        self.check_vanish(lib, os.path.join(lib, "B.mp4"), "live")


if __name__ == "__main__":
    unittest.main(verbosity=2)
