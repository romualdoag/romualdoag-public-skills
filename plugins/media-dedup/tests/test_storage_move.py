#!/usr/bin/env python3
"""STORAGE-MOVE media-dedup (#520): no extra copies, space check, release.

Synthetic files only. Run: python3 -I plugins/media-dedup/tests/test_storage_move.py
"""
import contextlib
import errno
import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import types
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPTS = os.path.join(os.path.dirname(HERE), "skills", "media-dedup", "scripts")
sys.path.insert(0, SCRIPTS)
import apply as ap  # noqa: E402


def sha256(p):
    h = hashlib.sha256()
    with open(p, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def tree(root):
    out = {}
    for d, _, files in os.walk(root):
        for f in files:
            p = os.path.join(d, f)
            out[os.path.relpath(p, root)] = sha256(p)
    return out


def make_world(tmp, exact_pair=True, same_pair=False):
    """Craft a schema-2 plan with real files + manifest and journaled apply."""
    root = os.path.join(tmp, "lib")
    os.makedirs(root)
    files = [("e1.jpg", b"exact-keeper-bytes"), ("e2.jpg", b"exact-keeper-bytes")]
    groups = []
    if exact_pair:
        groups.append(("exact", "e1.jpg", "e2.jpg"))
    if same_pair:
        files += [("s1.jpg", b"same-keeper-bytes"), ("s2.jpg", b"same-other-bytes")]
        groups.append(("same", "s1.jpg", "s2.jpg"))
    manifest = {}
    for name, data in files:
        p = os.path.join(root, name)
        with open(p, "wb") as fh:
            fh.write(data)
        st = os.stat(p)
        manifest[p] = {"size": st.st_size, "mtime_ns": st.st_mtime_ns, "sha256": sha256(p)}
    out_groups = []
    for tier, keeper, loser in groups:
        kp, lp = os.path.join(root, keeper), os.path.join(root, loser)
        out_groups.append({
            "tier": tier, "keeper": kp,
            "members": [
                {"path": kp, "keep": True, "keeper": True, "reference": False,
                 "sidecars": [], "live": [], "root": root, "size": manifest[kp]["size"]},
                {"path": lp, "keep": False, "keeper": False, "reference": False,
                 "sidecars": [], "live": [], "root": root, "size": manifest[lp]["size"]},
            ],
        })
    out = os.path.join(tmp, "out")
    os.makedirs(out)
    plan = {"schema": 2, "roots": [root], "manifest": manifest, "groups": out_groups,
            "reference": [], "scan_options": {"quarantine": None}}
    pp = os.path.join(out, "plan.json")
    with open(pp, "w", encoding="utf-8") as fh:
        json.dump(plan, fh)
    return root, out, pp


def run_main(argv):
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        try:
            rc = ap.main(argv)
        except SystemExit as e:
            rc = e.code if isinstance(e.code, int) else 1
    return rc, buf.getvalue()


class MoveFileTests(unittest.TestCase):
    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp(prefix="dedup_sm_"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)

    def test_link_failure_same_volume_renames_without_copy(self):
        """Without hard links the same-volume move is a rename, never a full copy."""
        src = os.path.join(self.tmp, "src.bin")
        dst = os.path.join(self.tmp, "dst.bin")
        with open(src, "wb") as fh:
            fh.write(b"x" * 4096)
        copies = []

        def no_copy(a, b):
            copies.append((a, b))
            raise AssertionError("copy must not run when a rename is possible")

        with mock.patch.object(ap, "_link_noclobber", return_value=False), \
                mock.patch.object(ap, "_copy_excl", side_effect=no_copy):
            ap.move_file(src, dst, sha256(src))
        self.assertEqual(copies, [])
        self.assertFalse(os.path.exists(src))
        self.assertTrue(os.path.isfile(dst))
        self.assertEqual(os.path.getsize(dst), 4096)

    def test_rename_fallback_never_overwrites_existing_target(self):
        src = os.path.join(self.tmp, "src.bin")
        dst = os.path.join(self.tmp, "dst.bin")
        with open(src, "wb") as fh:
            fh.write(b"source")
        with open(dst, "wb") as fh:
            fh.write(b"occupied")
        with mock.patch.object(ap, "_link_noclobber", return_value=False):
            with self.assertRaises(RuntimeError):
                ap.move_file(src, dst, sha256(src))
        with open(dst, "rb") as fh:
            self.assertEqual(fh.read(), b"occupied")
        self.assertTrue(os.path.isfile(src))


class NoReplaceRenameTests(unittest.TestCase):
    """DEDUP-MAC-RENAME-SWAP (#543): macOS uses RENAME_EXCL = 0x4, never RENAME_SWAP = 0x2."""

    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp(prefix="dedup_rn_"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)

    def test_race_target_created_after_lexists_check_is_refused_without_swap(self):
        """Target created after the pre-check: must refuse, both files intact."""
        src = os.path.join(self.tmp, "src.bin")
        dst = os.path.join(self.tmp, "dst.bin")
        with open(src, "wb") as fh:
            fh.write(b"source")
        with open(dst, "wb") as fh:
            fh.write(b"occupied")
        with mock.patch.object(ap.os.path, "lexists", return_value=False):
            with self.assertRaises(FileExistsError):
                ap._rename_noclobber(src, dst)
        with open(src, "rb") as fh:
            self.assertEqual(fh.read(), b"source")
        with open(dst, "rb") as fh:
            self.assertEqual(fh.read(), b"occupied")

    @unittest.skipIf(os.name == "nt", "POSIX renamex_np path")
    def test_race_fake_darwin_swap_semantics_is_refused(self):
        """Simulate macOS renamex_np: 0x2 swaps, 0x4 refuses an existing target."""
        src = os.path.join(self.tmp, "src.bin")
        dst = os.path.join(self.tmp, "dst.bin")
        with open(src, "wb") as fh:
            fh.write(b"source")
        with open(dst, "wb") as fh:
            fh.write(b"occupied")
        state = {"errno": 0}

        def fake_renamex_np(src_b, dst_b, flags):
            s, d = os.fsdecode(src_b), os.fsdecode(dst_b)
            if flags == 0x00000002:  # RENAME_SWAP on macOS
                with open(s, "rb") as fh:
                    s_bytes = fh.read()
                with open(d, "rb") as fh:
                    d_bytes = fh.read()
                with open(s, "wb") as fh:
                    fh.write(d_bytes)
                with open(d, "wb") as fh:
                    fh.write(s_bytes)
                return 0
            if os.path.exists(d):
                state["errno"] = errno.EEXIST
                return -1
            os.rename(s, d)
            return 0

        fake_libc = types.SimpleNamespace(renamex_np=fake_renamex_np)
        with mock.patch.object(ap.os.path, "lexists", return_value=False), \
                mock.patch.object(sys, "platform", "darwin"), \
                mock.patch("ctypes.CDLL", return_value=fake_libc), \
                mock.patch("ctypes.get_errno", side_effect=lambda: state["errno"]), \
                mock.patch("ctypes.set_errno", side_effect=lambda _v: None):
            with self.assertRaises(FileExistsError):
                ap._rename_noclobber(src, dst)
        with open(src, "rb") as fh:
            self.assertEqual(fh.read(), b"source")
        with open(dst, "rb") as fh:
            self.assertEqual(fh.read(), b"occupied")

    @unittest.skipIf(os.name == "nt", "POSIX renamex_np path")
    def test_darwin_rename_uses_rename_excl_not_rename_swap(self):
        src = os.path.join(self.tmp, "src.bin")
        dst = os.path.join(self.tmp, "dst.bin")
        calls = []

        def fake_renamex_np(src_b, dst_b, flags):
            calls.append(flags)
            return 0

        fake_libc = types.SimpleNamespace(renamex_np=fake_renamex_np)
        with mock.patch.object(sys, "platform", "darwin"), \
                mock.patch("ctypes.CDLL", return_value=fake_libc):
            ap._rename_noclobber(src, dst)
        self.assertEqual(calls, [0x00000004])

    # ---- RENAME-FALLBACK #647: hard-link fallback safety --------------------
    def _force_link_fallback(self):
        """Make the renameat2/RENAME_EXCL probe fail with ENOSYS."""
        state = {"errno": 0}

        def fake_renameat2(*args):
            state["errno"] = errno.ENOSYS
            return -1

        fake_libc = types.SimpleNamespace(renameat2=fake_renameat2)
        return mock.patch.multiple(
            "ctypes", CDLL=mock.Mock(return_value=fake_libc),
            get_errno=mock.Mock(side_effect=lambda: state["errno"]),
            set_errno=mock.Mock())

    @unittest.skipIf(os.name == "nt", "POSIX hard-link fallback path")
    def test_unlink_src_removes_then_raises_keeps_dst(self):
        """unlink(src) that removes src and still raises must not unlink dst."""
        src = os.path.join(self.tmp, "src.bin")
        dst = os.path.join(self.tmp, "dst.bin")
        with open(src, "wb") as fh:
            fh.write(b"only-copy")
        real_unlink = os.unlink

        def remove_then_raise(path, *a, **kw):
            if os.path.abspath(os.fspath(path)) == os.path.abspath(src):
                real_unlink(path, *a, **kw)
                raise OSError(errno.EIO, "simulated unlink failure after removal")
            return real_unlink(path, *a, **kw)

        with self._force_link_fallback(), \
                mock.patch.object(os, "unlink", side_effect=remove_then_raise):
            with self.assertRaises(OSError):
                ap.ml.no_replace_rename(src, dst)
        self.assertFalse(os.path.exists(src))
        self.assertTrue(os.path.isfile(dst), "dst (the only remaining copy) was unlinked")
        with open(dst, "rb") as fh:
            self.assertEqual(fh.read(), b"only-copy")

    @unittest.skipIf(os.name == "nt", "POSIX hard-link fallback path")
    def test_unlink_src_failure_keeps_src_and_rolls_back_dst(self):
        """When unlink(src) fails without removing src, dst rollback still happens."""
        src = os.path.join(self.tmp, "src.bin")
        dst = os.path.join(self.tmp, "dst.bin")
        with open(src, "wb") as fh:
            fh.write(b"source")
        real_unlink = os.unlink

        def fail_without_remove(path, *a, **kw):
            if os.path.abspath(os.fspath(path)) == os.path.abspath(src):
                raise OSError(errno.EACCES, "simulated unlink failure")
            return real_unlink(path, *a, **kw)

        with self._force_link_fallback(), \
                mock.patch.object(os, "unlink", side_effect=fail_without_remove):
            with self.assertRaises(OSError):
                ap.ml.no_replace_rename(src, dst)
        self.assertTrue(os.path.isfile(src))
        self.assertFalse(os.path.exists(dst))

    def test_hardlink_fallback_success_moves_without_replace(self):
        """renameat2/RENAME_EXCL rejected: hard link + unlink still moves."""
        src = os.path.join(self.tmp, "src.bin")
        dst = os.path.join(self.tmp, "dst.bin")
        with open(src, "wb") as fh:
            fh.write(b"fallback-bytes")
        with self._force_link_fallback():
            ap.ml.no_replace_rename(src, dst)
        self.assertFalse(os.path.exists(src))
        with open(dst, "rb") as fh:
            self.assertEqual(fh.read(), b"fallback-bytes")

    @unittest.skipIf(os.name == "nt", "POSIX hard-link fallback path")
    def test_final_fallback_never_overwrites_existing_dst(self):
        """No plain os.rename fallback: a dst created in the race stays intact."""
        src = os.path.join(self.tmp, "src.bin")
        dst = os.path.join(self.tmp, "dst.bin")
        with open(src, "wb") as fh:
            fh.write(b"source")
        with open(dst, "wb") as fh:
            fh.write(b"occupied")
        with self._force_link_fallback(), \
                mock.patch.object(ap.ml.os.path, "lexists", return_value=False), \
                mock.patch.object(os, "link",
                                  side_effect=OSError(errno.EOPNOTSUPP, "links unsupported")):
            with self.assertRaises(OSError) as ctx:
                ap.ml.no_replace_rename(src, dst)
        self.assertEqual(getattr(ctx.exception, "errno", None), errno.ENOTSUP)
        with open(dst, "rb") as fh:
            self.assertEqual(fh.read(), b"occupied")
        with open(src, "rb") as fh:
            self.assertEqual(fh.read(), b"source")


class LinkFallbackErrorTests(unittest.TestCase):
    """RENAME-FALLBACK #647: Windows 'not supported' link errors fall back."""

    def test_link_noclobber_falls_back_for_einval_and_winerrors(self):
        class _WinError(OSError):
            def __init__(self, winerror):
                super().__init__(errno.EIO, "simulated Windows not-supported error")
                self.winerror = winerror

        for exc in (OSError(errno.EINVAL, "Invalid argument"),
                    _WinError(1), _WinError(50)):
            with mock.patch.object(ap.os, "link", side_effect=exc):
                self.assertFalse(ap._link_noclobber("src", "dst"),
                                 "must fall back to no-hardlinks path for %r" % (exc,))


class SpaceCheckTests(unittest.TestCase):
    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp(prefix="dedup_space_"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)

    def test_cross_volume_quarantine_that_does_not_fit_is_refused_with_zero_changes(self):
        root, out, pp = make_world(self.tmp)
        qdir = os.path.join(self.tmp, "other-volume", "q")
        before = tree(self.tmp)
        real_key = ap._volume_key

        def fake_key(path):
            if os.path.abspath(path).startswith(os.path.abspath(qdir)):
                return ("test-vol", "other")
            return real_key(path)

        with mock.patch.object(ap, "_volume_key", side_effect=fake_key), \
                mock.patch.dict(os.environ, {"SPACE_PLAN_TEST_FREE": "1"}):
            rc, text = run_main([pp, "--quarantine", qdir, "--apply"])
        self.assertNotEqual(rc, 0)
        self.assertIn("REFUSED", text)
        self.assertIn("another volume", text)
        self.assertEqual(tree(self.tmp), before)
        self.assertFalse(os.path.exists(os.path.join(out, "journal.jsonl")))
        self.assertFalse(os.path.exists(qdir))

    def test_same_volume_quarantine_ignores_free_space_check(self):
        root, out, pp = make_world(self.tmp)
        with mock.patch.dict(os.environ, {"SPACE_PLAN_TEST_FREE": "1"}):
            rc, text = run_main([pp, "--apply"])
        self.assertEqual(rc, 0, text)
        self.assertFalse(os.path.exists(os.path.join(root, "e2.jpg")))
        self.assertTrue(os.path.isfile(os.path.join(root, "_duplicados", "e2.jpg")))


class ReleaseTests(unittest.TestCase):
    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp(prefix="dedup_rel_"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)

    def token(self, text):
        m = re.search(r"Confirmation token:\s*([0-9a-f]{8})", text)
        self.assertTrue(m, text)
        return m.group(1)

    def test_release_requires_token_and_exact_default_and_undo_reports(self):
        root, out, pp = make_world(self.tmp, exact_pair=True, same_pair=True)
        rc, text = run_main([pp, "--apply"])
        self.assertEqual(rc, 0, text)
        jr = os.path.join(out, "journal.jsonl")
        q = os.path.join(root, "_duplicados")
        e2, s2 = os.path.join(q, "e2.jpg"), os.path.join(q, "s2.jpg")
        self.assertTrue(os.path.isfile(e2) and os.path.isfile(s2))

        rc, text = run_main(["--release-quarantine", "--journal", jr])
        self.assertEqual(rc, 2, text)
        tok = self.token(text)
        self.assertTrue(os.path.isfile(e2) and os.path.isfile(s2))

        rc, text = run_main(["--release-quarantine", "--journal", jr, "--yes",
                             "--confirm", "deadbeef"])
        self.assertEqual(rc, 1, text)
        self.assertIn("Nothing was released", text)
        self.assertTrue(os.path.isfile(e2) and os.path.isfile(s2))

        # default = exact only: the same-tier duplicate is kept
        rc, text = run_main(["--release-quarantine", "--journal", jr, "--yes",
                             "--confirm", tok])
        self.assertEqual(rc, 0, text)
        self.assertFalse(os.path.exists(e2))
        self.assertTrue(os.path.isfile(s2))
        self.assertTrue(os.path.isfile(os.path.join(root, "e1.jpg")))

        # same is released only when asked explicitly
        rc, text = run_main(["--release-quarantine", "--journal", jr])
        self.assertEqual(rc, 0, text)
        self.assertIn("tier same not requested", text)
        self.assertTrue(os.path.isfile(s2))

        rc, text = run_main(["--release-quarantine", "--journal", jr, "--include-same"])
        self.assertEqual(rc, 2, text)
        tok2 = self.token(text)
        rc, text = run_main(["--release-quarantine", "--journal", jr, "--include-same",
                             "--yes", "--confirm", tok2])
        self.assertEqual(rc, 0, text)
        self.assertFalse(os.path.exists(s2))

        # undo still restores the unreleased items and reports the released ones
        p = subprocess.run([sys.executable, "-I", os.path.join(SCRIPTS, "undo.py"), jr],
                           capture_output=True, text=True)
        self.assertIn("cannot be restored", p.stdout)
        self.assertIn("e2.jpg", p.stdout)
        self.assertIn("s2.jpg", p.stdout)

    def test_release_refuses_missing_or_changed_keeper(self):
        for mode in ("missing", "changed"):
            with self.subTest(mode=mode):
                sub = os.path.join(self.tmp, mode)
                os.makedirs(sub)
                root, out, pp = make_world(sub)
                rc, text = run_main([pp, "--apply"])
                self.assertEqual(rc, 0, text)
                jr = os.path.join(out, "journal.jsonl")
                keeper = os.path.join(root, "e1.jpg")
                loser = os.path.join(root, "_duplicados", "e2.jpg")
                if mode == "missing":
                    os.unlink(keeper)
                else:
                    with open(keeper, "wb") as fh:
                        fh.write(b"keeper-edited")
                rc, text = run_main(["--release-quarantine", "--journal", jr])
                self.assertNotEqual(rc, 0, text)
                self.assertIn("REFUSED", text)
                self.assertIn("keeper", text)
                self.assertTrue(os.path.isfile(loser))

    def test_release_keeper_map_follows_moved_keeper_and_refuses_unavailable(self):
        root, out, pp = make_world(self.tmp)
        rc, text = run_main([pp, "--apply"])
        self.assertEqual(rc, 0, text)
        jr = os.path.join(out, "journal.jsonl")
        keeper = os.path.join(root, "e1.jpg")
        loser = os.path.join(root, "_duplicados", "e2.jpg")
        moved = os.path.join(self.tmp, "organized", "2020", "e1.jpg")
        os.makedirs(os.path.dirname(moved))
        os.rename(keeper, moved)
        km = os.path.join(self.tmp, "keeper-map.json")
        with open(km, "w", encoding="utf-8") as fh:
            json.dump({keeper: moved}, fh)
        rc, text = run_main(["--release-quarantine", "--journal", jr,
                             "--keeper-map", km])
        self.assertEqual(rc, 2, text)
        tok = self.token(text)
        rc, text = run_main(["--release-quarantine", "--journal", jr,
                             "--keeper-map", km, "--yes", "--confirm", tok])
        self.assertEqual(rc, 0, text)
        self.assertFalse(os.path.exists(loser))
        self.assertTrue(os.path.isfile(moved))
        # unavailable keeper entry (e.g. converted + original backup released)
        sub = os.path.join(self.tmp, "unavail")
        os.makedirs(sub)
        root2, out2, pp2 = make_world(sub)
        rc, text = run_main([pp2, "--apply"])
        self.assertEqual(rc, 0, text)
        jr2 = os.path.join(out2, "journal.jsonl")
        loser2 = os.path.join(root2, "_duplicados", "e2.jpg")
        km2 = os.path.join(sub, "keeper-map.json")
        with open(km2, "w", encoding="utf-8") as fh:
            json.dump({os.path.join(root2, "e1.jpg"): {
                "path": None,
                "reason": "keeper was converted and its original backup was released: "
                          "duplicate is the last copy of the original"}}, fh)
        rc, text = run_main(["--release-quarantine", "--journal", jr2,
                             "--keeper-map", km2])
        self.assertEqual(rc, 1, text)
        self.assertIn("REFUSED", text)
        self.assertIn("last copy", text)
        self.assertTrue(os.path.isfile(loser2))

    def test_release_keeper_map_self_or_quarantine_refused(self):
        """Review of #546: keeper map pointing at the duplicate itself (or into
        the quarantine tree) must be refused and never unlink the last copy."""
        root, out, pp = make_world(self.tmp)
        rc, text = run_main([pp, "--apply"])
        self.assertEqual(rc, 0, text)
        jr = os.path.join(out, "journal.jsonl")
        keeper = os.path.join(root, "e1.jpg")
        loser = os.path.join(root, "_duplicados", "e2.jpg")
        km = os.path.join(self.tmp, "self-map.json")
        with open(km, "w", encoding="utf-8") as fh:
            json.dump({keeper: loser}, fh)
        rc, text = run_main(["--release-quarantine", "--journal", jr,
                             "--keeper-map", km])
        self.assertEqual(rc, 1, text)
        self.assertIn("REFUSED", text)
        self.assertIn("duplicate itself", text)
        self.assertTrue(os.path.isfile(loser))
        # resolved keeper inside the quarantine tree (a sibling file there)
        other = os.path.join(root, "_duplicados", "other.jpg")
        with open(other, "wb") as fh:
            fh.write(open(loser, "rb").read())
        with open(km, "w", encoding="utf-8") as fh:
            json.dump({keeper: other}, fh)
        rc, text = run_main(["--release-quarantine", "--journal", jr,
                             "--keeper-map", km])
        self.assertEqual(rc, 1, text)
        self.assertIn("quarantine tree", text)
        self.assertTrue(os.path.isfile(loser))

    def test_release_refuses_files_not_in_journal_and_keeps_stray(self):
        root, out, pp = make_world(self.tmp)
        rc, text = run_main([pp, "--apply"])
        self.assertEqual(rc, 0, text)
        jr = os.path.join(out, "journal.jsonl")
        q = os.path.join(root, "_duplicados")
        stray = os.path.join(q, "stray.jpg")
        with open(stray, "wb") as fh:
            fh.write(b"not journaled")
        rc, text = run_main(["--release-quarantine", "--journal", jr, "--only", stray])
        self.assertEqual(rc, 1, text)
        self.assertIn("not in the journal", text)
        self.assertTrue(os.path.isfile(stray))

        rc, text = run_main(["--release-quarantine", "--journal", jr])
        self.assertEqual(rc, 2, text)
        tok = self.token(text)
        rc, text = run_main(["--release-quarantine", "--journal", jr, "--yes",
                             "--confirm", tok])
        self.assertEqual(rc, 0, text)
        self.assertTrue(os.path.isfile(stray))
        self.assertFalse(os.path.exists(os.path.join(q, "e2.jpg")))


class SummarySpaceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp(prefix="dedup_sum_"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("exiftool"),
                         "needs ffmpeg + exiftool")
    def test_summary_and_report_show_space_you_can_free_by_tier(self):
        root = os.path.join(self.tmp, "lib")
        os.makedirs(root)
        a = os.path.join(root, "a.jpg")
        subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-f", "lavfi", "-i",
                        "testsrc2=size=320x240", "-frames:v", "1", "-q:v", "2", a], check=True)
        shutil.copy2(a, os.path.join(root, "a_copy.jpg"))
        b = os.path.join(root, "b.jpg")
        subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-f", "lavfi", "-i",
                        "testsrc=size=320x240", "-frames:v", "1", "-q:v", "2", b], check=True)
        small = os.path.join(root, "b_small.jpg")
        subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-i", b, "-vf",
                        "scale=160:120", "-q:v", "5", small], check=True)
        out = os.path.join(self.tmp, "out")
        r = subprocess.run([sys.executable, "-I", os.path.join(SCRIPTS, "scan.py"), root,
                            "--out", out, "--min-age", "0", "--cache", ""],
                           capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        with open(os.path.join(out, "summary.txt"), encoding="utf-8") as fh:
            summary = fh.read()
        self.assertIn("space you can free:", summary)
        m = re.search(r"space you can free: (\d+) files, [0-9.]+ GB "
                      r"\(exact: (\d+) files, [0-9.]+ GB; same: (\d+) files, [0-9.]+ GB\)",
                      summary)
        self.assertTrue(m, summary)
        self.assertGreater(int(m.group(2)), 0, summary)
        with open(os.path.join(out, "report.html"), encoding="utf-8") as fh:
            html = fh.read()
        self.assertIn("space you can free:", html)
        # tier split is exact: pure check with known counts/bytes per tier
        sys.path.insert(0, SCRIPTS)
        import scan as dedup_scan
        line = dedup_scan.space_can_free([
            {"tier": "exact", "members": [{"keep": True, "size": 9},
                                          {"keep": False, "size": 1_000_000_000}]},
            {"tier": "same", "members": [{"keep": True, "size": 9},
                                         {"keep": False, "size": 2_000_000_000}]},
        ])
        self.assertEqual(line, "space you can free: 2 files, 3.00 GB "
                               "(exact: 1 files, 1.00 GB; same: 1 files, 2.00 GB)")


if __name__ == "__main__":
    unittest.main(verbosity=2)
