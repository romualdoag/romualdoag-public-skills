#!/usr/bin/env python3
"""CONSOLIDATE-HARDEN2 (#232): fail-before gates, one per DoD item.

Run: python3 -I plugins/media-consolidate/tests/test_harden2.py

Each test FAILS on the pre-#232 code and passes after, on any OS
(macOS + Linux + native Windows: stdlib only, no ffmpeg/exiftool,
no network). The sabotage run is `git stash`-free: the same file is
executed against the old code via `git show origin/main:<path>` in CI
review (documented in the PR), plus inline old-behaviour assertions
where the old code path is directly observable.
"""
import argparse
import hashlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unicodedata
import unittest
from contextlib import redirect_stdout
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPTS = os.path.join(os.path.dirname(HERE), "skills", "media-consolidate", "scripts")
sys.path.insert(0, SCRIPTS)
import consolidate as con  # noqa: E402
import space_plan as spmod  # noqa: E402


def _write(path, text="x"):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(text)


class Harden2(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = os.path.realpath(tempfile.mkdtemp(prefix="con_harden2_"))

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def _state(self, tag, stage, primary_name, primary_obj, dry_text="dry"):
        """Minimal state dir with a plan + dryrun.txt + recorded token."""
        base = os.path.join(self.tmp, "%s-%d" % (tag, len(os.listdir(self.tmp))))
        os.makedirs(base)
        state_dir = os.path.join(base, "state")
        sub = con.PLAN_SUBDIR[stage]
        pdir = os.path.join(state_dir, "plans", sub)
        os.makedirs(pdir)
        if primary_name.endswith(".jsonl") or primary_name.endswith(".json"):
            with open(os.path.join(pdir, primary_name), "w", encoding="utf-8") as fh:
                if isinstance(primary_obj, str):
                    fh.write(primary_obj)
                else:
                    json.dump(primary_obj, fh)
        with open(os.path.join(pdir, "dryrun.txt"), "w", encoding="utf-8") as fh:
            fh.write(dry_text)
        with open(os.path.join(pdir, primary_name), "rb") as fh:
            primary_bytes = fh.read()
        with open(os.path.join(pdir, "dryrun.txt"), "rb") as fh:
            dry_bytes = fh.read()
        token = hashlib.sha256(primary_bytes + dry_bytes + stage.encode()).hexdigest()[:8]
        state = {"schema": 1, "tool": "media-consolidate", "version": "0.1.0",
                 "created": "never", "updated": "never",
                 "config": {"sources": [], "work": os.path.join(base, "work"),
                            "work_mode": "copy", "dest": os.path.join(base, "dest"),
                            "references": [], "tz": "America/Sao_Paulo",
                            "min_age_minutes": 0, "skills_dirs": [],
                            "stages_selected": [stage]},
                 "siblings": {}, "tool_versions": {},
                 "stages": {stage: {"status": "dry-run",
                                    "dry_run": {"at": "never", "token": token,
                                                "output": "plans/%s/dryrun.txt" % sub}}}}
        with open(os.path.join(state_dir, "consolidate.json"), "w",
                  encoding="utf-8") as fh:
            json.dump(state, fh)
        state["_state_dir"] = state_dir
        return state, token, os.path.join(pdir, primary_name)

    def test_token_intake_edit_refused(self):
        """Edited plan.json after intake dry-run invalidates the token (exit 6)."""
        plan = {"tool": "media-consolidate", "stage": "intake", "version": "0.1.0",
                "items": [], "skipped": {}}
        state, token, plan_path = self._state("intake", "intake", "plan.json", plan)
        con.check_token(state, "intake", token)  # fresh: passes
        with open(plan_path, "w", encoding="utf-8") as fh:
            json.dump({"tool": "media-consolidate", "stage": "intake",
                       "version": "0.1.0", "items": [{"evil": 1}],
                       "skipped": {}}, fh)
        with self.assertRaises(SystemExit) as ctx:
            con.check_token(state, "intake", token)
        self.assertEqual(ctx.exception.code, 6)

    def test_token_repair_edit_refused(self):
        """Edited diagnose.jsonl after repair dry-run invalidates the token."""
        diag = '{"path": "a", "verdict": "OK"}\n'
        state, token, diag_path = self._state("repair", "repair", "diagnose.jsonl", diag)
        state["_state_dir"] = state["_state_dir"]
        con.check_token(state, "repair", token)  # fresh: passes
        with open(diag_path, "a", encoding="utf-8") as fh:
            fh.write('{"path": "b", "verdict": "OK"}\n')
        with self.assertRaises(SystemExit) as ctx:
            con.check_token(state, "repair", token)
        self.assertEqual(ctx.exception.code, 6)

    def test_lock_eperm_is_alive(self):
        """EPERM (another user's process, e.g. sudo) holds the lock: alive."""
        with mock.patch.object(con.os, "kill",
                               side_effect=PermissionError(1, "Operation not permitted")):
            self.assertTrue(con._pid_alive(123456789))
        with mock.patch.object(con.os, "kill",
                               side_effect=ProcessLookupError(3, "No such process")):
            self.assertFalse(con._pid_alive(123456789))
        with mock.patch.object(con.os, "kill",
                               side_effect=ValueError("bad pid")):
            self.assertFalse(con._pid_alive(-7))

    def test_label_dotdot_refused(self):
        """LABEL '..' is refused (WORK/<label> would escape the work area)."""
        src = os.path.join(self.tmp, "label-src")
        os.makedirs(src, exist_ok=True)
        with self.assertRaises(SystemExit) as ctx:
            con.parse_source_arg(src + "=..")
        self.assertEqual(ctx.exception.code, 2)
        with self.assertRaises(SystemExit):
            con.parse_source_arg(src + "=.")
        _path, label = con.parse_source_arg(src + "=a/b\\c:d")
        self.assertNotIn("/", label)
        self.assertNotIn("\\", label)
        self.assertNotIn(":", label)

    def test_label_duplicate_case_insensitive(self):
        """'Fotos' vs 'fotos' collide on case-insensitive FS: duplicate."""
        try:
            key = con._label_key
        except AttributeError:
            self.fail("old code has no case-insensitive label key: "
                      "'Fotos' vs 'fotos' pass the == check as distinct")
        self.assertEqual(key("Fotos"), key("fotos"))
        self.assertNotEqual(key("fotos"), key("videos"))

    def test_label_nfc_collision(self):
        """'Fotó' NFC vs NFD collide on APFS: one duplicate label (P11)."""
        nfc = unicodedata.normalize("NFC", "Fotó")
        nfd = unicodedata.normalize("NFD", "Fotó")
        self.assertNotEqual(nfc, nfd)  # guard: the two forms really differ
        self.assertEqual(con._label_key(nfc), con._label_key(nfd))
        self.assertEqual(con._label_key(nfc), con._label_key("FOTÓ"))

    def test_state_file_namespaced_per_stage(self):
        """One user --state-file fans out per sibling stage (pointer is single-tool)."""
        try:
            per_stage = con._per_stage_state_file
            rewrite = con._rewrite_state_file_opts
        except AttributeError:
            self.fail("old code forwards one --state-file verbatim to every "
                      "sibling: the single-tool pointer is never reused")
        self.assertEqual(per_stage("/tmp/s.json", "dedup"),
                         "/tmp/s-dedup.json")
        self.assertEqual(con._per_stage_state_file("/tmp/s.json", "organize"),
                         "/tmp/s-organize.json")
        self.assertEqual(con._per_stage_state_file("/tmp/s", "dedup"),
                         "/tmp/s-dedup.json")
        out = rewrite("dedup", ["--incremental", "--state-file",
                                "/tmp/s.json"])
        self.assertEqual(out, ["--incremental", "--state-file", "/tmp/s-dedup.json"])
        out = rewrite("dedup", ["--state-file=/tmp/s.json"])
        self.assertEqual(out, ["--state-file=/tmp/s-dedup.json"])
        out = rewrite("organize", ["--state-file", "/tmp/s.json"])
        self.assertEqual(out, ["--state-file", "/tmp/s-organize.json"])

    def _convert_empty_state(self, tag):
        """Applied convert state with a 0-item plan and no journal.jsonl."""
        base = os.path.join(self.tmp, "conv-%s" % tag)
        os.makedirs(base)
        skills = os.path.join(base, "stub-skills")
        sdir = os.path.join(skills, "media-convert", "scripts")
        os.makedirs(sdir)
        with open(os.path.join(skills, "media-convert", "SKILL.md"), "w",
                  encoding="utf-8") as fh:
            fh.write("---\nname: media-convert\ndescription: stub\nmetadata:\n"
                     "  version: \"0.1.0\"\n---\n")
        for name in ("scan.py", "apply.py", "undo.py"):
            with open(os.path.join(sdir, name), "w", encoding="utf-8") as fh:
                fh.write("import sys\nprint('stub convert %s ok')\n" % name)
        state_dir = os.path.join(base, "state")
        pdir = os.path.join(state_dir, "plans", "05-convert")
        os.makedirs(pdir)
        plan = {"version": 1, "tool_versions": {"python": "stub"},
                "roots": [], "references": [], "settings": {}, "items": []}
        with open(os.path.join(pdir, "plan.json"), "w", encoding="utf-8") as fh:
            json.dump(plan, fh)
        state = {"schema": 1, "tool": "media-consolidate", "version": "0.1.0",
                 "created": "never", "updated": "never",
                 "config": {"sources": [], "work": os.path.join(base, "work"),
                            "work_mode": "copy", "dest": os.path.join(base, "dest"),
                            "references": [], "tz": "America/Sao_Paulo",
                            "min_age_minutes": 0, "skills_dirs": [skills],
                            "stages_selected": ["convert"]},
                 "siblings": {}, "tool_versions": {},
                 "stages": {"convert": {"status": "applied"}}}
        with open(os.path.join(state_dir, "consolidate.json"), "w",
                  encoding="utf-8") as fh:
            json.dump(state, fh)
        return state_dir

    def test_undo_after_empty_convert(self):
        """Undo after a 0-item convert apply: dry-run works, confirm undoes."""
        state_dir = self._convert_empty_state("empty")
        try:
            is_empty = con._undo_stage_is_empty
        except AttributeError:
            self.fail("old code demands journal.jsonl for every applied stage: "
                      "undo after a 0-item convert apply exits 1 (blocked)")
        self.assertTrue(is_empty(con.load_state(state_dir)
                                 | {"_state_dir": state_dir}, "convert"))
        args = argparse.Namespace(state=state_dir, to="convert", dry_run=True,
                                  confirm=None, quiet=True)
        buf = io.StringIO()
        with redirect_stdout(buf):
            con.cmd_undo(args)
        self.assertIn("CONFIRM TOKEN:", buf.getvalue())
        with open(os.path.join(state_dir, "consolidate.json"), encoding="utf-8") as fh:
            pending = json.load(fh).get("pending_undo") or {}
        self.assertEqual(pending.get("journals", {}).get("convert"),
                         hashlib.sha256(b"").hexdigest())
        args = argparse.Namespace(state=state_dir, to="convert",
                                  dry_run=False, confirm=pending.get("token"),
                                  quiet=True)
        buf = io.StringIO()
        with redirect_stdout(buf):
            con.cmd_undo(args)
        self.assertIn("convert undone", buf.getvalue())

    def test_legacy_pending_undo_refused(self):
        """A pre-#211 pending_undo (token only) cannot confirm: re-dry-run."""
        state_dir = self._convert_empty_state("legacy")
        with open(os.path.join(state_dir, "consolidate.json"), encoding="utf-8") as fh:
            doc = json.load(fh)
        doc["pending_undo"] = {"to": "convert", "token": "deadbeef",
                               "at": "never"}  # no journals/targets
        with open(os.path.join(state_dir, "consolidate.json"), "w",
                  encoding="utf-8") as fh:
            json.dump(doc, fh)
        args = argparse.Namespace(state=state_dir, to="convert", dry_run=False,
                                  confirm="deadbeef", quiet=True)
        with self.assertRaises(SystemExit) as ctx:
            con.cmd_undo(args)
        self.assertEqual(ctx.exception.code, 6)

    def test_space_plan_same_volume_sums(self):
        """Same-volume replace+backup: need = backups + 2x biggest (SPEC 7.5)."""
        try:
            spmod._Need().need
        except AttributeError:
            self.fail("old peak() collapses with max() on one volume: "
                      "need reads 8000 (peak only), SPEC 7.5 wants 12000")
        need = spmod._Need()
        need.charge("/vol/bak/a", 4000)
        need.peak("/vol/dst/b", 8000)
        totals = need.need()
        self.assertEqual(len(totals), 1)
        self.assertEqual(list(totals.values())[0], 12000)
        # diff volumes stay split (backup vol + target peak): force distinct
        # keys through the volume seam instead of real paths (the scratch
        # disk is a single volume, so real dirs would share a key).
        real_vol_key = spmod._vol_key
        try:
            calls = {"n": 0}

            def fake_vol_key(path):
                calls["n"] += 1
                return ("test-vol", calls["n"] // 2)

            spmod._vol_key = fake_vol_key
            need2 = spmod._Need()
            need2.charge("/fake/a", 4000)
            need2.peak("/fake/b", 8000)
            totals2 = need2.need()
        finally:
            spmod._vol_key = real_vol_key
        self.assertEqual(len(totals2), 2)
        self.assertEqual(sorted(totals2.values()), [4000, 8000])

    def test_convert_estimate_uses_plan_items(self):
        """estimate_bytes(convert) sums planned remux/reencode items, not the DEST walk."""
        base = os.path.join(self.tmp, "estim")
        os.makedirs(os.path.join(base, "dest", "2024"))
        big = os.path.join(base, "dest", "2024", "huge.mp4")
        with open(big, "wb") as fh:
            fh.write(b"z" * 100000)
        state_dir = os.path.join(base, "state")
        pdir = os.path.join(state_dir, "plans", "05-convert")
        os.makedirs(pdir)
        plan = {"version": 1, "tool_versions": {}, "roots": [], "references": [],
                "settings": {}, "items": [
                    {"id": 1, "src": "a.mp4", "root": 0, "class": "reencode",
                     "size": 4000},
                    {"id": 2, "src": "b.mp4", "root": 0, "class": "keep",
                     "size": 50000}]}
        with open(os.path.join(pdir, "plan.json"), "w", encoding="utf-8") as fh:
            json.dump(plan, fh)
        state = {"_state_dir": state_dir,
                 "config": {"dest": os.path.join(base, "dest")},
                 "stages": {}}
        try:
            planned = con._planned_convert_sizes
        except AttributeError:
            self.fail("old estimate_bytes walks DEST (100 kB decoy counted) "
                      "instead of the SPEC 7.5 planned items (4 kB)")
        self.assertEqual(planned(state), (4000, 4000))
        self.assertEqual(con.estimate_bytes(state, "convert"),
                         4000 + 2 * 4000 + (1 << 30))

    def test_repair_reuse_identity(self):
        """Resume reuses a line only on full identity: size+mtime+ctime+tools+mode (P6).

        Fail-before: the pre-#293 code keyed reuse on (size, mtime, ctime) +
        verdict only, so a line recorded under an older decoder was silently
        kept. The inline old-behaviour check replays that old condition
        against a stale-tools line: old logic reuses it (wrong), the new
        entry predicate refuses it.
        """
        path = os.path.join(self.tmp, "clip.mp4")
        with open(path, "wb") as fh:
            fh.write(b"v" * 100)
        st = os.stat(path)
        try:
            entry = con._repair_reusable_entry
            mode = con.REPAIR_MODE
        except AttributeError:
            self.fail("old code reuses repair verdicts on (size, mtime, ctime) "
                      "only: a decoder upgrade silently keeps stale verdicts")
        tools = {"ffmpeg": "f", "ffprobe": "p", "diagnose": "d" * 16}

        def rec(**kw):
            base = {"path": path, "size": st.st_size,
                    "mtime": st.st_mtime_ns,
                    "ctime": getattr(st, "st_ctime_ns", 0),
                    "sha256": con._repair_content_sha(path, st),
                    "mode": mode, "tools": dict(tools),
                    "verdict": "OK", "findings": ""}
            base.update(kw)
            return base

        def old5(r):
            return con._RepairEntry(r["size"], r["mtime"], r["ctime"],
                                    r.get("sha256"), r)

        good = rec()
        self.assertTrue(entry(old5(good), st, tools, path))
        # decoder changed since the line was recorded: re-diagnose
        stale = rec(tools={"ffmpeg": "OLD", "ffprobe": "p",
                           "diagnose": "d" * 16})
        stale_old = old5(stale)
        self.assertFalse(entry(stale_old, st, tools, path))
        self.assertTrue(
            (stale_old[0], stale_old[1], stale_old[2]) ==
            (st.st_size, st.st_mtime_ns, getattr(st, "st_ctime_ns", 0))
            and con._repair_reusable(stale_old[4]),
            "sabotage guard: the old (size, mtime, ctime)+verdict logic must "
            "reuse the stale-tools line, or this test proves nothing")
        # flags changed since the line was recorded: re-diagnose
        other_mode = rec(mode="fast")
        self.assertFalse(entry(old5(other_mode), st, tools, path))
        # pre-#293 line (no tools/mode recorded): re-diagnosed once
        legacy = {k: good[k] for k in ("path", "size", "mtime", "ctime",
                                      "sha256", "verdict", "findings")}
        self.assertFalse(entry(old5(legacy), st, tools, path))
        # ctime-less pre-HARDEN2 line: never reused
        noctime = rec()
        del noctime["ctime"]
        self.assertFalse(entry(con._RepairEntry(
            noctime["size"], noctime["mtime"], None,
            noctime.get("sha256"), noctime), st, tools, path))
        # line without a hash while one is now known: re-diagnosed once
        nosha = rec()
        del nosha["sha256"]
        self.assertFalse(entry(con._RepairEntry(
            nosha["size"], nosha["mtime"], nosha["ctime"],
            None, nosha), st, tools, path))
        # same-size rewrite restoring mtime (new ctime): re-diagnosed
        swapped = rec(ctime=(getattr(st, "st_ctime_ns", 0) or 0) + 1)
        self.assertFalse(entry(old5(swapped), st, tools, path))
        # Windows-style stale reuse: same size, restored mtime AND a ctime
        # that matches (creation time never changes there). Stat-only logic
        # would reuse the forged line; the content hash refuses it.
        with open(path, "wb") as fh:
            fh.write(b"w" * 100)
        st2 = os.stat(path)
        forged = rec(size=st2.st_size, mtime=st2.st_mtime_ns,
                     ctime=st2.st_ctime_ns,
                     sha256=hashlib.sha256(b"v" * 100).hexdigest())
        self.assertEqual((forged["size"], forged["mtime"], forged["ctime"]),
                         (st2.st_size, st2.st_mtime_ns,
                          getattr(st2, "st_ctime_ns", 0)))
        self.assertFalse(entry(old5(forged), st2, tools, path))
        # transient ERROR never reused even on a full identity match
        err = rec(verdict="ERROR")
        self.assertFalse(entry(old5(err), st, tools, path))

    def test_finalize_writes_record_dicts(self):
        """Finalize must persist the record dict, never an identity field.

        Regression: the sha256 insert (#304) shifted the loaded tuple and the
        finalize step read [3] — diagnose.jsonl filled with bare hashes and
        the verdict count crashed with AttributeError ('str' has no 'get').
        Field access makes the shape explicit; this test pins it: whatever
        _load_repair_journal returns, .record must be the dict carrying the
        verdict, and a dumps/re-parse round-trip must stay a dict.
        """
        path = os.path.join(self.tmp, "fin.mp4")
        with open(path, "wb") as fh:
            fh.write(b"f" * 64)
        st = os.stat(path)
        line = {"path": path, "size": st.st_size, "mtime": st.st_mtime_ns,
                "ctime": getattr(st, "st_ctime_ns", 0),
                "sha256": con._repair_content_sha(path, st),
                "mode": con.REPAIR_MODE,
                "tools": {"ffmpeg": "f", "ffprobe": "p", "diagnose": "d" * 16},
                "verdict": "OK", "findings": ""}
        jl = os.path.join(self.tmp, "fin.jsonl")
        with open(jl, "w", encoding="utf-8") as fh:
            fh.write(json.dumps(line) + "\n")
        loaded = con._load_repair_journal(jl)
        self.assertIn(path, loaded)
        entry = loaded[path]
        self.assertTrue(hasattr(entry, "record"),
                        "loaded journal entries must expose .record")
        persisted = json.loads(json.dumps(entry.record, sort_keys=True))
        self.assertIsInstance(persisted, dict)
        self.assertEqual(persisted.get("verdict"), "OK")
        self.assertNotIsInstance(entry.sha256, dict)

    def test_source_stat_has_ctime(self):
        """Archive resume keys on (size, mtime_ns, ctime_ns), not (size, mtime)."""
        path = os.path.join(self.tmp, "src.zip")
        with open(path, "wb") as fh:
            fh.write(b"z" * 64)
        st = con._source_stat(path)
        self.assertEqual(len(st), 3)
        real = os.stat(path)
        self.assertEqual(st, [real.st_size, real.st_mtime_ns,
                             getattr(real, "st_ctime_ns", 0)])

    def test_repair_list_forwardable(self):
        """repair-list.csv is listable + --exclude-list reaches the siblings (G6)."""
        base = os.path.join(self.tmp, "excl")
        state_dir = os.path.join(base, "state")
        rdir = os.path.join(state_dir, "plans", "01-repair")
        os.makedirs(rdir)
        with open(os.path.join(rdir, "repair-list.csv"), "w", encoding="utf-8",
                  newline="") as fh:
            fh.write("path,verdict,findings\n/abs/broken.mp4,BROKEN,decode fails\n")
        state = {"_state_dir": state_dir,
                 "config": {"dest": os.path.join(base, "dest"), "references": [],
                            "tz": "America/Sao_Paulo", "min_age_minutes": 0,
                            "skills_dirs": [], "sources": [], "work_mode": "copy"},
                 "stages": {"repair": {"status": "applied"}}}
        # helper surfaces count + state-relative path (never contents)
        try:
            listable = con.repair_exclude_list
        except AttributeError:
            self.fail("old code has no repair-list counter: the report cannot "
                      "point the agent at an explicit --exclude-list re-scan (G6)")
        n, rel = listable(state)
        self.assertEqual(n, 1)
        # absolute: sibling scans inherit the caller's cwd, so a
        # state-relative path would resolve against the wrong directory
        self.assertTrue(os.path.isabs(rel))
        self.assertEqual(rel, os.path.join(state_dir, "plans", "01-repair",
                                           "repair-list.csv"))
        # header-only (all OK) -> nothing to forward
        with open(os.path.join(rdir, "repair-list.csv"), "w", encoding="utf-8",
                  newline="") as fh:
            fh.write("path,verdict,findings\n")
        self.assertEqual(con.repair_exclude_list(state), (0, None))
        # G6: the passthrough allowlist carries --exclude-list to the stages
        # whose scanners accept it (dedup too since #247: listed files hold
        # back whole capture units).
        for stage in ("dedup", "organize", "sensitive", "convert"):
            self.assertIn("--exclude-list", con.ALLOWLIST[stage])
            self.assertIn("--exclude-list", con.SCAN_ONLY_OPTS[stage])
        self.assertIn("--exclude-list", con.OPT_WITH_VALUE)
        self.assertIsNone(con.check_stage_opts("organize",
                                               ["--exclude-list", rel]))
        # and the report points the agent at the explicit re-scan (no auto)
        with open(os.path.join(state_dir, "consolidate.json"), "w",
                  encoding="utf-8") as fh:
            json.dump({"schema": 1, "tool": "media-consolidate", "version": "0.1.0",
                       "created": "never", "updated": "never",
                       "config": {"dest": os.path.join(base, "dest"),
                                  "references": [], "tz": "America/Sao_Paulo",
                                  "min_age_minutes": 0, "sources": [],
                                  "work": os.path.join(base, "work"),
                                  "work_mode": "copy",
                                  "skills_dirs": [], "stages_selected": []},
                       "siblings": {}, "tool_versions": {}, "stages": {}}, fh)
        with open(os.path.join(rdir, "repair-list.csv"), "w", encoding="utf-8",
                  newline="") as fh:
            fh.write("path,verdict,findings\n/abs/broken.mp4,BROKEN,x\n")
        args = argparse.Namespace(state=state_dir, shareable=False)
        buf = io.StringIO()
        with redirect_stdout(buf):
            with mock.patch.dict(os.environ, {}, clear=False):
                con.cmd_report(args)
        rep = json.loads(buf.getvalue())
        self.assertEqual(rep.get("repair_first", {}).get("count"), 1)
        self.assertIn("--exclude-list", rep.get("repair_first", {}).get("hint", ""))
        self.assertIn(os.path.join(state_dir, "plans", "01-repair",
                                   "repair-list.csv"),
                      rep.get("repair_first", {}).get("hint", ""))


if __name__ == "__main__":
    unittest.main(verbosity=2)
