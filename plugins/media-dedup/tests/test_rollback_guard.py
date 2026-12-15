#!/usr/bin/env python3
"""ROLLBACK-GUARD tests (#226). Synthetic bytes only, hand-written plans (no ffmpeg needed).

- a rollback that raises is contained: the run keeps going, the remaining
  units are still processed and mapping.csv is still written;
- a crash between the move and the journal write is recovered (origin gone +
  expected quarantine target exists with plan-matching bytes = done), while a
  foreign file at the expected path is never trusted;
- the same containment holds for undo.

Each test FAILS on the pre-#226 code (verified with a sabotage run) and
passes on the fixed code. Run: python3 -I plugins/media-dedup/tests/test_rollback_guard.py
"""
import hashlib
import io
import json
import os
import shutil
import sys
import tempfile
import unittest
from contextlib import redirect_stdout

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPTS = os.path.join(os.path.dirname(HERE), "skills", "media-dedup", "scripts")
sys.path.insert(0, SCRIPTS)
import apply  # noqa: E402
import undo  # noqa: E402


def digest(p):
    with open(p, "rb") as f:
        return hashlib.sha256(f.read()).hexdigest()


def write_bytes(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f:
        f.write(data)


class RollbackGuardTests(unittest.TestCase):
    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp(prefix="dedup_rbguard_"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.root = os.path.join(self.tmp, "lib")
        self.out = os.path.join(self.tmp, "out")
        os.makedirs(self.out)
        self._real_move = apply.move_file

    # ---------------------------------------------------------------- fixtures
    def member(self, path, root, keeper=False, sidecars=()):
        return {"path": path, "keep": keeper, "keeper": keeper, "reference": False,
                "sidecars": list(sidecars), "live": [], "root": root}

    def write_plan(self, groups):
        manifest = {}
        for g in groups:
            for m in g["members"]:
                for p in [m["path"]] + list(m["sidecars"]) + list(m["live"]):
                    st = os.stat(p)
                    manifest[p] = {"sha256": digest(p), "size": st.st_size,
                                   "mtime_ns": st.st_mtime_ns}
        plan = {"schema": 2, "manifest": manifest, "groups": groups,
                "roots": [self.root], "reference": []}
        plan_path = os.path.join(self.out, "plan.json")
        with open(plan_path, "w", encoding="utf-8") as fh:
            json.dump(plan, fh)
        return plan_path

    def lib_two_groups(self, with_sidecar=True):
        """Two exact groups; the second loser optionally carries a sidecar (a 2-file unit)."""
        k1 = os.path.join(self.root, "keep1.jpg")
        d1 = os.path.join(self.root, "dup1.jpg")
        k2 = os.path.join(self.root, "keep2.jpg")
        d2 = os.path.join(self.root, "dup2.jpg")
        write_bytes(k1, b"keeper-one-bytes")
        write_bytes(d1, b"loser-one-bytes!")
        write_bytes(k2, b"keeper-two-bytes")
        write_bytes(d2, b"loser-two-bytes!")
        side = []
        if with_sidecar:
            sc = d2 + ".xmp"
            write_bytes(sc, b"<x/>")
            side = [sc]
        g0 = {"tier": "exact", "keeper": k1,
              "members": [self.member(k1, self.root, True), self.member(d1, self.root)]}
        g1 = {"tier": "exact", "keeper": k2,
              "members": [self.member(k2, self.root, True),
                           self.member(d2, self.root, sidecars=side)]}
        return self.write_plan([g0, g1]), (k1, d1, k2, d2, side)

    def run_main(self, mod, args):
        buf = io.StringIO()
        ret = "raised"
        try:
            with redirect_stdout(buf):
                ret = mod.main(args)
        except Exception as e:  # noqa: BLE001 - old code lets the rollback escape main()
            ret = "raised:%r" % (e,)
        return ret, buf.getvalue()

    def journal_records(self):
        jp = os.path.join(self.out, "journal.jsonl")
        if not os.path.exists(jp):
            return []
        return apply.read_journal(jp)

    # ------------------------------------------------------------------ tests
    def test_apply_rollback_failure_is_contained(self):
        plan_path, (_k1, d1, _k2, d2, side) = self.lib_two_groups()
        q2 = os.path.join(self.root, "_duplicados", "dup2.jpg")
        fwd_fail, back_fail = side[0], d2  # forward dies on the sidecar, rollback of dup2 dies too

        def flaky(src, dst, _digest):
            if src == fwd_fail:
                raise RuntimeError("injected forward failure")
            if src == q2:
                raise RuntimeError("injected rollback failure")
            return self._real_move(src, dst, _digest)

        apply.move_file = flaky
        try:
            ret, out = self.run_main(apply, [plan_path, "--apply"])
        finally:
            apply.move_file = self._real_move
        self.assertEqual(ret, 3, out)
        self.assertIn("ROLLBACK FAILED", out)
        # group 0 still applied and journaled; the mapping still written
        self.assertTrue(os.path.isfile(os.path.join(self.root, "_duplicados", "dup1.jpg")))
        self.assertTrue(any(r.get("src") == d1 for r in self.journal_records()), out)
        mapping = os.path.join(self.out, "mapping.csv")
        self.assertTrue(os.path.isfile(mapping))
        self.assertIn(d1, open(mapping, encoding="utf-8").read())

    def test_crash_between_move_and_journal_is_recovered(self):
        plan_path, (_k1, d1, _k2, _d2, _side) = self.lib_two_groups(with_sidecar=False)
        q1 = os.path.join(self.root, "_duplicados", "dup1.jpg")
        os.makedirs(os.path.dirname(q1), exist_ok=True)
        os.rename(d1, q1)  # the crashed first run: moved, but never journaled
        ret, out = self.run_main(apply, [plan_path, "--apply"])
        self.assertEqual(ret, 0, out)
        self.assertIn("1 group(s)", out)  # only the intact group runs; the crashed file counts as done
        self.assertTrue(os.path.isfile(q1))  # recovered as done, left in quarantine
        self.assertFalse(os.path.exists(d1))
        self.assertEqual([r.get("src") for r in self.journal_records()],
                         [os.path.join(self.root, "dup2.jpg")])

    def test_crash_recovery_never_trusts_foreign_content(self):
        plan_path, (_k1, d1, _k2, _d2, _side) = self.lib_two_groups(with_sidecar=False)
        q1 = os.path.join(self.root, "_duplicados", "dup1.jpg")
        os.makedirs(os.path.dirname(q1), exist_ok=True)
        os.rename(d1, q1)
        with open(q1, "wb") as fh:  # someone else's bytes at the expected path
            fh.write(b"foreign content, not the loser")
        ret, out = self.run_main(apply, [plan_path, "--apply"])
        self.assertEqual(ret, 3, out)
        self.assertIn("missing since the scan", out)
        self.assertEqual(open(q1, "rb").read(), b"foreign content, not the loser")
        self.assertFalse(os.path.exists(d1))  # the missing origin stays missing, nothing moved

    def test_undo_rollback_failure_is_contained(self):
        plan_path, (_k1, d1, _k2, d2, side) = self.lib_two_groups()
        ret, out = self.run_main(apply, [plan_path, "--apply"])
        self.assertEqual(ret, 0, out)
        qd = os.path.join(self.root, "_duplicados")
        qsc = os.path.join(qd, os.path.basename(side[0]))

        def flaky(src, dst, _digest):
            if src == qsc:
                raise RuntimeError("injected restore failure")
            if dst == os.path.join(qd, "dup2.jpg"):
                raise RuntimeError("injected rollback failure")
            return self._real_move(src, dst, _digest)

        apply.move_file = flaky
        try:
            ret, out = self.run_main(undo, [os.path.join(self.out, "journal.jsonl")])
        finally:
            apply.move_file = self._real_move
        self.assertEqual(ret, 1, out)
        self.assertIn("ROLLBACK FAILED", out)
        # the other unit was still restored, and the mapping rewritten
        self.assertTrue(os.path.isfile(d1))
        self.assertTrue(os.path.isfile(os.path.join(self.out, "mapping.csv")))
        self.assertTrue(os.path.isfile(d2) or os.path.isfile(os.path.join(qd, "dup2.jpg")))


if __name__ == "__main__":
    unittest.main(verbosity=2)
