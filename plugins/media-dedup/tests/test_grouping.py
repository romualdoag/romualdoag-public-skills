#!/usr/bin/env python3
"""Card D13 (audit A01): the 'same' tier must not chain and must not merge same-template
documents. Runs scan.py end to end on small SYNTHETIC libraries in a temp dir (the
shared cache pointed there too via XDG_CACHE_HOME) and asserts on plan.json.

- chain A~B~C with A != C: no group holds both A and C, whichever file is the keeper, and the
  file left out is listed as related;
- a receipt from the same template with other digits (amount/fee) is related, not same;
- the identical text image re-saved 1 px larger stays same.
Run: python3 -I plugins/media-dedup/tests/test_grouping.py"""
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
sys.path.insert(0, HERE)
import simlib as sl  # noqa: E402
import textimg as ti  # noqa: E402

HAVE = all(shutil.which(t) for t in ("ffmpeg", "ffprobe", "exiftool"))
FF = ["ffmpeg", "-nostdin", "-v", "error", "-y"]
STAMP = 1_600_000_000


def ff(*args):
    subprocess.run(FF + list(args) + [], check=True)


def scan(tmp, lib, ref=None):
    out = os.path.join(tmp, "out")
    shutil.rmtree(out, ignore_errors=True)
    for base in [lib] + ([ref] if ref else []):
        for d, _, fs in os.walk(base):
            for f in fs:
                os.utime(os.path.join(d, f), (STAMP, STAMP))
    # P7: the shared cache goes to the temp dir via XDG_CACHE_HOME. HOME is left
    # alone: some exiftool installs resolve their helpers via $HOME.
    env = dict(os.environ, XDG_CACHE_HOME=os.path.join(tmp, "xdg"))
    cmd = [sys.executable, "-I", os.path.join(SCRIPTS, "scan.py"), lib, "--out", out, "--min-age", "0",
           "--no-thumbs", "--workers", "2"]
    if ref:
        cmd += ["--reference", ref]
    r = subprocess.run(cmd, capture_output=True, text=True, env=env)
    if r.returncode != 0:
        raise AssertionError("scan.py failed: " + r.stdout[-500:] + r.stderr[-1500:])
    with open(os.path.join(out, "plan.json")) as f:
        return json.load(f)


def groups_of(plan):
    return [sorted(os.path.basename(m["path"]) for m in g["members"]) for g in plan["groups"]]


def related_pairs(plan):
    return {frozenset((os.path.basename(r["a"]), os.path.basename(r["b"]))): r["why"] for r in plan["related"]}


def dims(p):
    o = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
                        "stream=width,height", "-of", "csv=p=0", p], capture_output=True, text=True).stdout
    return tuple(int(x) for x in o.strip().splitlines()[0].split(",")[:2])


def verdict(a, b):
    return sl.compare_frames(a, b, dims(a), dims(b))


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp(prefix="dedup_group_"))
        self.lib = os.path.join(self.tmp, "lib")
        self.ref = os.path.join(self.tmp, "ref")
        os.makedirs(self.lib)
        os.makedirs(self.ref)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)


@unittest.skipUnless(HAVE, "needs ffmpeg + ffprobe + exiftool")
class Chain(Base):
    """A (original), B = A + 2 levels, C = A + 4 levels, all lossless PNG. A~B and B~C pass every
    check (uniform tonal shift 2 <= SAME_BIAS 3); A~C does not (shift 4 > 3). Transitive grouping
    (union-find) put all three in one group and quarantined two of them."""

    def build(self, a_dir, b_dir, c_dir):
        src = os.path.join(self.tmp, "src.png")
        ff("-f", "lavfi", "-i", "testsrc2=size=960x720", "-frames:v", "1", src)
        paths = {}
        for name, d, k in (("chain_a.png", a_dir, 0), ("chain_b.png", b_dir, 2), ("chain_c.png", c_dir, 4)):
            p = os.path.join(d, name)
            ff("-i", src, "-vf", f"lutrgb=r=val+{k}:g=val+{k}:b=val+{k}", "-frames:v", "1", p)
            paths[name[6]] = p
        ab, bc, ac = (verdict(paths["a"], paths["b"]), verdict(paths["b"], paths["c"]),
                      verdict(paths["a"], paths["c"]))
        print(f"\nchain: A~B {ab}\n       B~C {bc}\n       A~C {ac}")
        # precondition of the fixture (not the behaviour under test): it really is a chain
        self.assertTrue(ab["same"] and bc["same"] and not ac["same"], (ab, bc, ac))
        return paths

    def assert_no_chain(self, plan, keeper):
        gs = groups_of(plan)
        print("groups:", gs)
        for g in gs:
            self.assertFalse("chain_a.png" in g and "chain_c.png" in g, f"A and C grouped as same: {gs}")
        g = [g for g in plan["groups"] if os.path.basename(g["keeper"]) == keeper]
        self.assertEqual(len(g), 1, gs)
        self.assertEqual(len(g[0]["members"]), 2, gs)
        out = ({"chain_a.png", "chain_b.png", "chain_c.png"} -
               {os.path.basename(m["path"]) for m in g[0]["members"]}).pop()
        rel = related_pairs(plan)
        # the file left out of the group is not silently dropped: it is listed against the group
        self.assertTrue(any(out in k for k in rel), (out, rel))
        for m in g[0]["members"]:
            if not m["keeper"]:   # the loser's evidence is its DIRECT check against the keeper
                self.assertEqual(len(m["evidence"]), 1)
                self.assertIn("pHash", m["evidence"][0])

    def test_middle_keeper(self):
        # B (in the middle of the chain) is the keeper: a star around B alone would hold A and C
        self.build(self.lib, self.ref, self.lib)
        self.assert_no_chain(scan(self.tmp, self.lib, self.ref), "chain_b.png")

    def test_end_keeper(self):
        # A is the keeper: C is the same as B only, so C must not join A's group through B
        self.build(self.ref, self.lib, self.lib)
        plan = scan(self.tmp, self.lib, self.ref)
        self.assert_no_chain(plan, "chain_a.png")
        g = [g for g in groups_of(plan) if "chain_a.png" in g][0]
        self.assertEqual(g, ["chain_a.png", "chain_b.png"])


@unittest.skipUnless(HAVE, "needs ffmpeg + ffprobe + exiftool")
class TemplateDocuments(Base):
    """Same receipt template, other digits: identical at 512 px / 8x8 tiles (the A01 false
    positive), different at native resolution. And the identical receipt re-saved 1 px larger:
    a plain native-resolution difference reaches 22-42 there (A01), the envelope check does not."""

    def test_changed_digits_are_related_and_plus_one_px_is_same(self):
        d = self.lib
        r = ti.receipt(os.path.join(d, "receipt.png"))
        ti.derive(r, os.path.join(d, "receipt_resaved_601x901.png"), "scale=601:901")
        ti.receipt(os.path.join(d, "receipt_amount.png"), amount="$ 1,284.60", total="$ 1,297.50")
        fee = ti.receipt(os.path.join(self.tmp, "fee.png"), fee="$ 12.80")
        ti.derive(fee, os.path.join(d, "receipt_fee_q5.jpg"), ffargs=("-q:v", "5"))
        for n in ("receipt_resaved_601x901.png", "receipt_amount.png", "receipt_fee_q5.jpg"):
            c = verdict(r, os.path.join(d, n))
            h = sl.ham(sl.image_hashes(r)[0], sl.image_hashes(os.path.join(d, n))[0])
            print(f"\n{n}: pHash {h} {c}")
            # the 512-px tile check alone calls every one of them the same (the A01 situation)
            self.assertLessEqual(h, sl.SAME_PHASH)
            self.assertLessEqual(c["max_tile"], sl.SAME_MAX_TILE)
            self.assertLessEqual(c["mean"], sl.SAME_MEAN)
            self.assertLessEqual(c["bias"], sl.SAME_BIAS)
        plan = scan(self.tmp, d)
        gs = groups_of(plan)
        print("groups:", gs)
        self.assertEqual(gs, [["receipt.png", "receipt_resaved_601x901.png"]])
        rel = related_pairs(plan)
        for n in ("receipt_amount.png", "receipt_fee_q5.jpg"):
            why = rel.get(frozenset(("receipt.png", n)))
            self.assertIsNotNone(why, (n, rel))
            self.assertIn("local detail", why)


if __name__ == "__main__":
    unittest.main(verbosity=2)
