#!/usr/bin/env python3
"""apply.py / undo.py tests (D03). Synthetic media only (ffmpeg, temp dir); nothing outside the temp dir
is touched. Run: python3 -I plugins/media-dedup/tests/test_apply.py"""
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
FF = ["ffmpeg", "-nostdin", "-v", "error", "-y"]
HAVE = bool(shutil.which("ffmpeg") and shutil.which("ffprobe") and shutil.which("exiftool"))


def ff(*args):
    subprocess.run(FF + list(args), check=True)


def run(script, *args):
    return subprocess.run([sys.executable, "-I", os.path.join(SCRIPTS, script)] + list(args),
                          capture_output=True, text=True)


def digest(p):
    with open(p, "rb") as f:
        return hashlib.sha256(f.read()).hexdigest()


def tree(root):
    """{relative path: (sha256, mtime_ns)} of every file under root."""
    out = {}
    for d, _, fs in os.walk(root):
        for f in fs:
            p = os.path.join(d, f)
            out[os.path.relpath(p, root)] = (digest(p), os.stat(p).st_mtime_ns)
    return out


@unittest.skipUnless(HAVE, "needs ffmpeg + ffprobe + exiftool")
class ApplyTests(unittest.TestCase):
    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp(prefix="dedup_apply_"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.root = os.path.join(self.tmp, "lib")
        os.makedirs(self.root)
        r = self.root
        ff("-f", "lavfi", "-i", "testsrc2=size=1280x960", "-frames:v", "1", "-q:v", "2", os.path.join(r, "a.jpg"))
        shutil.copy2(os.path.join(r, "a.jpg"), os.path.join(r, "a_copy.jpg"))                      # exact copy
        ff("-i", os.path.join(r, "a.jpg"), "-vf", "scale=640:480", "-q:v", "5", os.path.join(r, "a_small.jpg"))  # re-encode
        ff("-f", "lavfi", "-i", "testsrc2=size=320x240:d=1", "-pix_fmt", "yuv420p", os.path.join(r, "a_small.mov"))  # Live partner
        with open(os.path.join(r, "a_small.jpg.xmp"), "w") as f:
            f.write("<x/>")
        ff("-f", "lavfi", "-i", "testsrc2=size=1280x960", "-vf", "eq=brightness=0.2", "-frames:v", "1",
           "-q:v", "2", os.path.join(r, "b.jpg"))                                       # similar, not the same
        self.out = os.path.join(self.tmp, "out")

    def scan(self, *extra, roots=None):
        res = run("scan.py", *(roots or [self.root]), "--out", self.out, "--min-age", "0", "--no-thumbs", *extra)
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        with open(os.path.join(self.out, "plan.json")) as f:
            self.plan = json.load(f)
        return self.plan

    @property
    def plan_path(self):
        return os.path.join(self.out, "plan.json")

    def group(self):
        gs = [g for g in self.plan["groups"] if any(m["path"].endswith("a.jpg") for m in g["members"])]
        self.assertEqual(len(gs), 1)
        return gs[0]

    def roles(self):
        """(keeper path, the other full-size copy's path) of the a/a_copy group."""
        k = self.group()["keeper"]
        other = [p for p in (os.path.join(self.root, "a.jpg"), os.path.join(self.root, "a_copy.jpg")) if p != k]
        self.assertEqual(len(other), 1)
        return k, other[0]

    def q(self, name):
        return os.path.join(self.root, "_duplicados", name)

    # ---------------------------------------------------------------- main behaviour
    def test_dry_run_changes_nothing(self):
        self.scan()
        before = tree(self.tmp)
        res = run("apply.py", self.plan_path)
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertIn("[dry-run]", res.stdout)
        res2 = run("apply.py", self.plan_path, "--dry-run")
        self.assertEqual(res2.returncode, 0)
        self.assertEqual(before, tree(self.tmp))

    def test_apply_quarantines_nonkeepers_with_sidecars_and_live_and_undo_roundtrips(self):
        self.scan()
        g = self.group()
        keeper, dup = self.roles()
        kn, dn = os.path.basename(keeper), os.path.basename(dup)
        before = tree(self.tmp)
        keeper_before = before[os.path.join("lib", kn)]
        related_before = before[os.path.join("lib", "b.jpg")]
        res = run("apply.py", self.plan_path, "--apply")
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        for n in (dn, "a_small.jpg", "a_small.jpg.xmp", "a_small.mov"):
            self.assertTrue(os.path.isfile(self.q(n)), n)
            self.assertFalse(os.path.exists(os.path.join(self.root, n)), n)
        after = tree(self.root)
        after_j = open(os.path.join(self.out, "journal.jsonl")).read()
        self.assertEqual(after[kn], keeper_before)           # keeper untouched
        self.assertEqual(after["b.jpg"], related_before)          # related pair untouched
        self.assertTrue(os.path.isfile(os.path.join(self.out, "journal.jsonl")))
        self.assertTrue(os.path.isfile(os.path.join(self.out, "mapping.csv")))
        # idempotent re-run
        res = run("apply.py", self.plan_path, "--apply")
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertIn("0 group(s)", res.stdout)
        self.assertEqual(after, tree(self.root))
        self.assertEqual(after_j, open(os.path.join(self.out, "journal.jsonl")).read())
        # undo restores everything byte-identically (incl. mtime) and removes the empty quarantine
        res = run("undo.py", os.path.join(self.out, "journal.jsonl"))
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        restored = tree(self.tmp)
        for k, v in before.items():
            self.assertEqual(restored[k], v, k)
        self.assertFalse(os.path.exists(os.path.join(self.root, "_duplicados")))
        # undo twice is a no-op
        self.assertEqual(run("undo.py", os.path.join(self.out, "journal.jsonl")).returncode, 0)

    def test_quarantine_override(self):
        self.scan()
        qd = os.path.join(self.tmp, "elsewhere")
        res = run("apply.py", self.plan_path, "--apply", "--quarantine", qd)
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertTrue(os.path.isfile(os.path.join(qd, os.path.basename(self.roles()[1]))))
        self.assertTrue(os.path.isfile(os.path.join(qd, "a_small.mov")))
        self.assertFalse(os.path.exists(os.path.join(self.root, "_duplicados")))

    def test_reference_keeper_is_never_moved(self):
        ref = os.path.join(self.tmp, "ref")
        os.makedirs(ref)
        shutil.copy2(os.path.join(self.root, "a.jpg"), os.path.join(ref, "master.jpg"))
        self.scan("--reference", ref, roots=[self.root])
        g = self.group()
        self.assertEqual(g["keeper"], os.path.join(ref, "master.jpg"))
        before = tree(ref)
        res = run("apply.py", self.plan_path, "--apply")
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertEqual(before, tree(ref))
        self.assertTrue(os.path.isfile(self.q("a.jpg")))              # the root's copy is the loser
        self.assertFalse(os.path.exists(os.path.join(ref, "_duplicados")))

    def test_apply_time_reference_protects_files(self):
        self.scan()
        before = tree(self.root)
        res = run("apply.py", self.plan_path, "--apply", "--reference", self.root)
        self.assertEqual(res.returncode, 3, res.stdout + res.stderr)
        self.assertEqual(before, tree(self.root))

    # ---------------------------------------------------------------- refusals
    def test_stale_plan_content_change_refuses_group(self):
        self.scan()
        p = self.roles()[1]
        st = os.stat(p)
        with open(p, "r+b") as f:                                       # same size, same mtime, new bytes
            f.seek(100)
            b = f.read(1)
            f.seek(100)
            f.write(bytes([b[0] ^ 0xFF]))
        os.utime(p, ns=(st.st_atime_ns, st.st_mtime_ns))
        before = tree(self.root)
        res = run("apply.py", self.plan_path, "--apply")
        self.assertEqual(res.returncode, 3, res.stdout + res.stderr)
        self.assertIn("content changed", res.stdout)
        self.assertEqual(before, tree(self.root))
        self.assertFalse(os.path.exists(os.path.join(self.root, "_duplicados")))

    def test_stale_plan_size_change_and_missing_refuse_group(self):
        self.scan()
        dup = self.roles()[1]
        with open(dup, "ab") as f:
            f.write(b"x")
        before = tree(self.root)
        res = run("apply.py", self.plan_path, "--apply")
        self.assertEqual(res.returncode, 3)
        self.assertIn("stale plan", res.stdout)
        self.assertEqual(before, tree(self.root))
        os.unlink(dup)
        before = tree(self.root)
        res = run("apply.py", self.plan_path, "--apply")
        self.assertEqual(res.returncode, 3)
        self.assertIn("missing since the scan", res.stdout)
        self.assertEqual(before, tree(self.root))

    def test_keeper_missing_or_changed_refuses_group(self):
        self.scan()
        keeper = self.roles()[0]
        before = tree(self.root)
        with open(keeper, "ab") as f:
            f.write(b"x")
        changed = tree(self.root)
        res = run("apply.py", self.plan_path, "--apply")
        self.assertEqual(res.returncode, 3, res.stdout)
        self.assertIn("stale plan", res.stdout)
        self.assertEqual(changed, tree(self.root))
        os.unlink(keeper)
        gone = tree(self.root)
        res = run("apply.py", self.plan_path, "--apply")
        self.assertEqual(res.returncode, 3, res.stdout)
        self.assertEqual(gone, tree(self.root))
        self.assertNotEqual(before, gone)

    def test_photoslibrary_is_refused(self):
        self.scan()
        lib = os.path.join(self.tmp, "X.photoslibrary", "q")
        res = run("apply.py", self.plan_path, "--apply", "--quarantine", lib)
        self.assertEqual(res.returncode, 1, res.stdout + res.stderr)
        self.assertFalse(os.path.exists(lib))
        # a plan whose files live inside a Photos library is refused too
        with open(self.plan_path) as f:
            plan = json.load(f)
        new_root = os.path.join(self.tmp, "Y.photoslibrary", "originals")
        def _rewrite(o):
            if isinstance(o, str):
                return o.replace(self.root, new_root)
            if isinstance(o, list):
                return [_rewrite(x) for x in o]
            if isinstance(o, dict):
                return {k: _rewrite(v) for k, v in o.items()}
            return o
        bad = os.path.join(self.tmp, "bad")
        os.makedirs(bad)
        with open(os.path.join(bad, "plan.json"), "w") as f:
            json.dump(_rewrite(plan), f)
        res = run("apply.py", os.path.join(bad, "plan.json"), "--apply")
        self.assertEqual(res.returncode, 1, res.stdout + res.stderr)
        self.assertIn("REFUSED", res.stderr)
        self.assertFalse(os.path.exists(os.path.join(bad, "journal.jsonl")))

    def test_existing_target_is_never_overwritten(self):
        self.scan()
        dup = self.roles()[1]
        dn = os.path.basename(dup)
        os.makedirs(os.path.join(self.root, "_duplicados"))
        with open(self.q(dn), "w") as f:
            f.write("occupied")
        res = run("apply.py", self.plan_path, "--apply")
        self.assertEqual(res.returncode, 3, res.stdout)
        self.assertEqual(open(self.q(dn)).read(), "occupied")
        self.assertTrue(os.path.isfile(dup))
        self.assertTrue(os.path.isfile(os.path.join(self.root, "a_small.jpg")))   # whole group refused

    def test_undo_refuses_missing_quarantined_file(self):
        self.scan()
        self.assertEqual(run("apply.py", self.plan_path, "--apply").returncode, 0)
        dn = os.path.basename(self.roles()[1])
        os.unlink(self.q(dn))
        res = run("undo.py", os.path.join(self.out, "journal.jsonl"))
        self.assertEqual(res.returncode, 1, res.stdout)
        self.assertIn("missing:", res.stdout)
        self.assertFalse(os.path.exists(os.path.join(self.root, dn)))

    def test_undo_refuses_occupied_original_path(self):
        self.scan()
        self.assertEqual(run("apply.py", self.plan_path, "--apply").returncode, 0)
        other = self.roles()[1]
        with open(other, "w") as f:
            f.write("new occupant")
        res = run("undo.py", os.path.join(self.out, "journal.jsonl"))
        self.assertEqual(res.returncode, 1, res.stdout)
        self.assertIn("original path is occupied", res.stdout)
        self.assertTrue(os.path.isfile(self.q(os.path.basename(other))))

    def test_undo_refuses_changed_quarantined_file(self):
        self.scan()
        self.assertEqual(run("apply.py", self.plan_path, "--apply").returncode, 0)
        dn = os.path.basename(self.roles()[1])
        with open(self.q(dn), "ab") as f:
            f.write(b"edited")
        res = run("undo.py", os.path.join(self.out, "journal.jsonl"))
        self.assertEqual(res.returncode, 1, res.stdout)
        self.assertIn("changed since apply", res.stdout)
        self.assertTrue(os.path.isfile(self.q(dn)))
        self.assertFalse(os.path.exists(os.path.join(self.root, dn)))

    # ---------------------------------------------------------------- placeholder side (P1, issue #228)
    def test_apply_refuses_evicted_placeholder_without_hashing(self):
        """A loser evicted between scan and apply (same size/mtime, cloud
        placeholder attributes) is refused with a `cloud placeholder` reason
        and never hashed (hashing it would trigger the download).

        Fail-before: on the old check_file the size/mtime gate passes and
        sha256() opens the file (proven by the sabotage run: the old code
        hashed the flagged file and reported `content changed` instead of
        refusing as a placeholder).

        NOTE: the refusal is proven hermetically through check_file (a
        subprocess apply.py cannot see the parent's stubbed os.stat, so a
        subprocess run would hash the real file and succeed)."""
        import types
        import unittest.mock as mock
        self.scan()
        dup = self.roles()[1]
        real_stat = os.stat
        RECALL = 0x00400000
        FIELDS = ("st_mode", "st_ino", "st_dev", "st_nlink", "st_uid",
                  "st_gid", "st_size", "st_atime", "st_mtime", "st_ctime",
                  "st_atime_ns", "st_mtime_ns", "st_ctime_ns",
                  "st_blocks", "st_flags", "st_file_attributes")

        def fake_stat(path, *a, **k):
            s = real_stat(path, *a, **k)
            if os.path.realpath(path) == os.path.realpath(dup):
                d = {f: getattr(s, f, 0) for f in FIELDS}
                d.update(st_file_attributes=RECALL)
                return types.SimpleNamespace(**d)
            return s

        sys.path.insert(0, SCRIPTS)
        import apply as ap
        import importlib
        importlib.reload(ap)
        before = tree(self.root)
        with open(self.plan_path) as fh:
            manifest = json.load(fh)["manifest"]
        with mock.patch.object(os, "stat", side_effect=fake_stat):
            why = ap.check_file(dup, manifest)
        self.assertIn("cloud placeholder", why or "")
        # the refusal happens BEFORE any hash: no content read at all
        opened = []
        real_open = open

        def spy_open(p, *a, **k):
            opened.append(os.path.realpath(p))
            return real_open(p, *a, **k)

        import builtins
        with mock.patch.object(os, "stat", side_effect=fake_stat):
            with mock.patch.object(builtins, "open", side_effect=spy_open):
                why2 = ap.check_file(dup, manifest)
        self.assertIn("cloud placeholder", why2 or "")
        self.assertNotIn(os.path.realpath(dup), opened)
        self.assertEqual(before, tree(self.root))


if __name__ == "__main__":
    unittest.main(verbosity=2)
