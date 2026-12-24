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
import tarfile
import tempfile
import time
import types
import unicodedata
import unittest
import zipfile
from contextlib import redirect_stdout
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPTS = os.path.join(os.path.dirname(HERE), "skills", "media-consolidate", "scripts")
CONSOLIDATE_PY = os.path.join(SCRIPTS, "consolidate.py")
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
                 "stage_order": con.STAGE_ORDER,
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
                     "  version: \"1.0.0\"\n---\n")
        for name in ("scan.py", "apply.py", "undo.py"):
            with open(os.path.join(sdir, name), "w", encoding="utf-8") as fh:
                fh.write("import sys\nprint('stub convert %s ok')\n" % name)
        state_dir = os.path.join(base, "state")
        pdir = os.path.join(state_dir, "plans", "06-convert")
        os.makedirs(pdir)
        plan = {"version": 1, "tool_versions": {"python": "stub"},
                "roots": [], "references": [], "settings": {}, "items": []}
        with open(os.path.join(pdir, "plan.json"), "w", encoding="utf-8") as fh:
            json.dump(plan, fh)
        state = {"schema": 1, "tool": "media-consolidate", "version": "0.1.0",
                 "stage_order": con.STAGE_ORDER,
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
        pdir = os.path.join(state_dir, "plans", "06-convert")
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

    def _unique(self, tag):
        return os.path.join(self.tmp, "%s-%d" % (tag, len(os.listdir(self.tmp))))

    def _repair_scan(self, tag, content=b"v" * 100, journal_fn=None,
                     on_diag=None):
        """Run do_scan_repair on one synthetic file with a mocked dialect.

        Returns path/st/calls/journal records/tools/state so tests can drive
        the real scan, reuse and finalize paths on old and new code without
        ffmpeg or exiftool.
        """
        base = self._unique(tag)
        os.makedirs(base)
        src = os.path.join(base, "src")
        os.makedirs(src)
        path = os.path.join(src, "clip.mp4")
        with open(path, "wb") as fh:
            fh.write(content)
        st = os.stat(path)
        state_dir = os.path.join(base, "state")
        pdir = os.path.join(state_dir, "plans", "01-repair")
        os.makedirs(pdir)
        out_path = os.path.join(pdir, "diagnose.jsonl")
        tools = {"ffmpeg": "f", "ffprobe": "p", "diagnose": "d" * 16}
        if journal_fn is not None:
            with open(out_path, "w", encoding="utf-8") as fh:
                for rec in journal_fn(path, st, tools):
                    fh.write(json.dumps(rec) + "\n")
        state = {"_state_dir": state_dir,
                 "config": {"sources": [{"label": "S", "path": src}],
                            "work": None, "work_mode": "in-place",
                            "dest": os.path.join(base, "dest"),
                            "references": [], "tz": "local",
                            "min_age_minutes": 0, "skills_dirs": [],
                            "stages_selected": ["repair"]},
                 "stages": {}}
        diag = os.path.join(base, "diagnose.py")
        with open(diag, "w", encoding="utf-8") as fh:
            fh.write("print('{}')\n")
        calls = []

        def fake_run(st_obj, stage, argv, log_note=""):
            calls.append(list(argv))
            if on_diag is not None:
                on_diag(path, st)
            return types.SimpleNamespace(
                returncode=0,
                stdout='{"verdict": "OK", "explanation": "ok"}',
                stderr="")

        with mock.patch.object(con, "sibling_script", return_value=diag), \
                mock.patch.object(con, "pick_python", return_value=sys.executable), \
                mock.patch.object(con, "_repair_tools", create=True,
                                  return_value=dict(tools)), \
                mock.patch.object(con, "run_sibling", side_effect=fake_run), \
                mock.patch.object(con, "input_fingerprint", return_value="fp"), \
                mock.patch.object(con, "tool_versions", return_value={"python": "x"}):
            con.do_scan_repair(state)
        records = []
        with open(out_path, encoding="utf-8") as fh:
            for line in fh:
                if line.strip():
                    records.append(json.loads(line))
        return {"base": base, "path": path, "st": st, "calls": calls,
                "records": records, "tools": tools, "state": state,
                "state_dir": state_dir, "out_path": out_path}

    def test_init_default_tz_local(self):
        """init without --tz stores the local zone, never a fixed city."""
        base = self._unique("tz")
        os.makedirs(base)
        src = os.path.join(base, "src")
        os.makedirs(src)
        state_dir = os.path.join(base, "state")
        args = argparse.Namespace(
            state=state_dir, source=[src], dest=os.path.join(base, "dest"),
            tz=None, work=None, work_mode="in-place", reference=[],
            min_age=None, skip=["repair", "dedup", "sensitive", "convert"],
            skills_dir=[])
        with mock.patch.object(con, "find_skill", return_value="/fake/skill"), \
                mock.patch.object(con, "read_frontmatter",
                                  return_value=("media-organize", "1.0.0")), \
                mock.patch.object(con, "tool_versions",
                                  return_value={"python": "x"}):
            con.cmd_init(args)
        with open(os.path.join(state_dir, "consolidate.json"),
                  encoding="utf-8") as fh:
            state = json.load(fh)
        self.assertEqual(state["config"]["tz"], "local")
        # a legacy config without tz also falls back to local for scans
        legacy = dict(state)
        legacy["config"] = dict(state["config"])
        legacy["config"].pop("tz", None)
        legacy["_state_dir"] = state_dir
        with mock.patch.object(con, "sibling_script", return_value="/fake/scan.py"), \
                mock.patch.object(con, "pick_python", return_value=sys.executable):
            argv = con.sibling_scan_argv(legacy, "organize", [])
        self.assertEqual(argv[argv.index("--tz") + 1], "local")
        neg = dict(state)
        neg["config"] = dict(state["config"])
        neg["config"]["tz"] = "-03:00"
        neg["_state_dir"] = state_dir
        with mock.patch.object(con, "sibling_script", return_value="/fake/scan.py"), \
                mock.patch.object(con, "pick_python", return_value=sys.executable):
            # organize has its own parser (two-token --tz works there);
            # sensitive uses argparse and must receive --tz=VALUE
            argv = con.sibling_scan_argv(neg, "organize", [])
            self.assertEqual(argv[argv.index("--tz") + 1], "-03:00")
            argv = con.sibling_scan_argv(neg, "sensitive", [])
            self.assertIn("--tz=-03:00", argv)
            self.assertNotIn("--tz", argv)
        # an explicit unknown zone is still a usage error
        bad = argparse.Namespace(
            state=os.path.join(base, "state-bad"), source=[src],
            dest=os.path.join(base, "dest-bad"), tz="No/Such_Zone",
            work=None, work_mode="in-place", reference=[], min_age=None,
            skip=["repair", "dedup", "sensitive", "convert"], skills_dir=[])
        with self.assertRaises(SystemExit) as ctx:
            con.cmd_init(bad)
        self.assertEqual(ctx.exception.code, 2)

    def test_apply_partial_refusal_exits_3(self):
        """apply with sibling refusals saves state and exits 3, not 0."""
        base = self._unique("partial")
        os.makedirs(base)
        src = os.path.join(base, "src")
        os.makedirs(src)
        dest = os.path.join(base, "dest")
        os.makedirs(dest)
        state_dir = os.path.join(base, "state")
        pdir = os.path.join(state_dir, "plans", "03-organize")
        os.makedirs(pdir)
        with open(os.path.join(pdir, "plan.json"), "w", encoding="utf-8") as fh:
            fh.write("{}")
        with open(os.path.join(pdir, "dryrun.txt"), "w", encoding="utf-8") as fh:
            fh.write("dry\n")
        with open(os.path.join(pdir, "plan.json"), "rb") as fh:
            pbytes = fh.read()
        with open(os.path.join(pdir, "dryrun.txt"), "rb") as fh:
            dbytes = fh.read()
        token = hashlib.sha256(pbytes + dbytes + b"organize").hexdigest()[:8]
        state = {"schema": 1, "tool": "media-consolidate", "version": "0.1.0",
                 "stage_order": con.STAGE_ORDER,
                 "created": "never", "updated": "never",
                 "config": {"sources": [{"label": "S", "path": src}],
                            "work": None, "work_mode": "in-place",
                            "dest": dest, "dest_existed": False,
                            "references": [], "tz": "local",
                            "min_age_minutes": 0,
                            "stages_selected": ["organize"], "skills_dirs": []},
                 "siblings": {}, "tool_versions": {},
                 "stages": {
                     "intake": {"status": "skipped"},
                     "repair": {"status": "skipped"},
                     "dedup": {"status": "skipped"},
                     "organize": {
                         "status": "dry-run",
                         "dry_run": {"at": "never", "token": token,
                                     "output": "plans/03-organize/dryrun.txt"},
                         "dry_run_argv": [sys.executable, "-c",
                                          "import sys; sys.exit(3)"]},
                     "sensitive": {"status": "todo"},
                     "convert": {"status": "todo"}}}
        with open(os.path.join(state_dir, "consolidate.json"), "w",
                  encoding="utf-8") as fh:
            json.dump(state, fh)
        proc = subprocess.run(
            [sys.executable, "-I", CONSOLIDATE_PY, "apply", "--state",
             state_dir, "organize", "--confirm", token],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            universal_newlines=True, timeout=120)
        self.assertEqual(proc.returncode, 3,
                         "apply with refusals must exit 3 (stdout=%r stderr=%r)"
                         % (proc.stdout[-300:], proc.stderr[-300:]))
        with open(os.path.join(state_dir, "consolidate.json"),
                  encoding="utf-8") as fh:
            saved = json.load(fh)
        rec = saved["stages"]["organize"]
        self.assertEqual(rec["status"], "applied-with-refusals")
        self.assertEqual(rec["apply"]["exit"], 3)
        self.assertIn("applied with refusals", proc.stdout)

    def test_repair_hash_before_diagnose(self):
        """P6: the journal hash is taken at stat time, before diagnose runs.

        A same-size rewrite during the diagnosis with the mtime restored
        must not pair the verdict with the rewritten content's hash.
        """
        old_sha = hashlib.sha256(b"v" * 100).hexdigest()
        new_sha = hashlib.sha256(b"w" * 100).hexdigest()

        def rewrite(path, st):
            with open(path, "wb") as fh:
                fh.write(b"w" * 100)
            os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns))

        out = self._repair_scan("hash", content=b"v" * 100, on_diag=rewrite)
        self.assertEqual(len(out["calls"]), 1)
        self.assertEqual(len(out["records"]), 1)
        self.assertEqual(out["records"][0].get("sha256"), old_sha,
                         "journal must keep the pre-diagnose content hash "
                         "(got the post-diagnose hash %s)" % new_sha)
        loaded = con._load_repair_journal(out["out_path"])
        entry = loaded[out["path"]]
        self.assertFalse(
            con._repair_reusable_entry(entry, out["st"], out["tools"],
                                       out["path"]),
            "a rewritten file must not reuse the journaled verdict")

    def test_repair_reuse_identity(self):
        """Resume reuses a line only on full identity: size+mtime+ctime+sha+tools+mode (P6).

        Behavioural fail-before: each case runs do_scan_repair with a
        matching path/stat and checks whether the sibling diagnose was
        invoked; the pre-fix code silently reused stale-tools/mode/legacy/
        no-hash/forged-content lines instead of re-diagnosing.
        """
        tools = {"ffmpeg": "f", "ffprobe": "p", "diagnose": "d" * 16}
        old_sha = hashlib.sha256(b"v" * 100).hexdigest()
        new_sha = hashlib.sha256(b"w" * 100).hexdigest()

        def base_line(path, st, over=None, drop=()):
            rec = {"path": path, "size": st.st_size,
                   "mtime": st.st_mtime_ns,
                   "ctime": getattr(st, "st_ctime_ns", 0),
                   "sha256": old_sha, "mode": "full",
                   "tools": dict(tools), "verdict": "OK", "findings": ""}
            if over:
                rec.update(over)
            for key in drop:
                rec.pop(key, None)
            return rec

        def run_case(tag, over=None, drop=()):
            def journal(path, st, tls):
                return [base_line(path, st, over, drop)]
            return self._repair_scan(tag, journal_fn=journal)

        # full identity match: reused, no diagnose spawn
        out = run_case("reuse-good")
        self.assertEqual(out["calls"], [], "a full identity match must be reused")
        # decoder changed since the line was recorded: re-diagnose
        out = run_case("reuse-tools", over={"tools": {
            "ffmpeg": "OLD", "ffprobe": "p", "diagnose": "d" * 16}})
        self.assertEqual(len(out["calls"]), 1,
                         "a stale-tools line must be re-diagnosed")
        # flags changed since the line was recorded: re-diagnose
        out = run_case("reuse-mode", over={"mode": "fast"})
        self.assertEqual(len(out["calls"]), 1,
                         "a stale-mode line must be re-diagnosed")
        # pre-#293 line (no tools/mode recorded): re-diagnosed once
        out = run_case("reuse-legacy", drop=("tools", "mode"))
        self.assertEqual(len(out["calls"]), 1,
                         "a legacy line without tools/mode must be re-diagnosed")
        # ctime-less pre-HARDEN2 line: never reused
        out = run_case("reuse-noctime", drop=("ctime",))
        self.assertEqual(len(out["calls"]), 1,
                         "a line without ctime must be re-diagnosed")
        # line without a hash while one is now known: re-diagnosed once
        out = run_case("reuse-nosha", drop=("sha256",))
        self.assertEqual(len(out["calls"]), 1,
                         "a line without sha256 must be re-diagnosed")
        # same-size rewrite restoring mtime (new ctime): re-diagnosed
        def bumped(path, st, tls):
            rec = base_line(path, st)
            rec["ctime"] = (rec["ctime"] or 0) + 1
            return [rec]
        out = self._repair_scan("reuse-ctime", journal_fn=bumped)
        self.assertEqual(len(out["calls"]), 1,
                         "a ctime mismatch must be re-diagnosed")
        # Windows-style stale reuse: same size, restored mtime AND a ctime
        # that matches (creation time never changes there). Stat-only logic
        # would reuse the forged line; the content hash refuses it.
        out = run_case("reuse-forged", over={"sha256": new_sha})
        self.assertEqual(len(out["calls"]), 1,
                         "forged same-stat content must be re-diagnosed (%s)"
                         % new_sha[:8])
        # transient ERROR never reused even on a full identity match
        out = run_case("reuse-error", over={"verdict": "ERROR"})
        self.assertEqual(len(out["calls"]), 1,
                         "a transient ERROR verdict must be re-diagnosed")

    def test_finalize_writes_record_dicts(self):
        """do_scan_repair finalize persists record dicts, never bare hashes.

        Regression: the sha256 insert (#304) shifted the loaded tuple and the
        finalize step read [3] — diagnose.jsonl filled with bare hashes and
        the verdict count crashed with AttributeError ('str' has no 'get').
        This runs the real do_scan_repair finalize instead of only loading
        the journal, so a wrong slot is caught by the scan itself.
        """
        out = self._repair_scan("finalize", content=b"f" * 64)
        self.assertEqual(len(out["calls"]), 1)
        self.assertEqual(len(out["records"]), 1)
        persisted = out["records"][0]
        self.assertIsInstance(persisted, dict,
                              "diagnose.jsonl lines must be record dicts")
        self.assertEqual(persisted.get("verdict"), "OK")
        self.assertEqual(persisted.get("path"), out["path"])
        self.assertEqual(persisted.get("sha256"),
                         hashlib.sha256(b"f" * 64).hexdigest())
        self.assertEqual(out["state"]["stages"]["repair"]["scan"]["counts"],
                         {"OK": 1})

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
                       "stage_order": con.STAGE_ORDER,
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


class ConsFixes(unittest.TestCase):
    """Fail-before gates for CONS-ARCHIVE-MTIME, CONS-PARTIAL-REFUSAL-DEADEND,
    CONS-UNDO-FAILED-SKIPPED and CONS-DEDUP-SPACE-INPLACE (#475-#478)."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = os.path.realpath(tempfile.mkdtemp(prefix="con_consfix_"))

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def _unique(self, tag):
        return os.path.join(self.tmp, "%s-%d" % (tag, time.time_ns()))

    def _run_con(self, *args, env=None):
        e = dict(os.environ)
        e.pop("CONSOLIDATE_TEST_CRASH_AFTER", None)
        e.pop("CONSOLIDATE_TEST_INTERRUPT_AFTER", None)
        if env:
            e.update(env)
        return subprocess.run(
            [sys.executable, "-I", CONSOLIDATE_PY] + list(args),
            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            universal_newlines=True, timeout=180, env=e)

    @staticmethod
    def _token(proc):
        for line in (proc.stdout or "").splitlines():
            if line.startswith("CONFIRM TOKEN:"):
                return line.split(":", 1)[1].strip()
        return None

    def _set_script(self, skills, skill, name, code):
        _write(os.path.join(skills, skill, "scripts", name), code)

    def _skills(self, base):
        """Stub sibling skills (works without ffmpeg/exiftool on any OS)."""
        skills = os.path.join(base, "stub-skills")
        versions = {"media-dedup": "1.0.0", "media-organize": "1.0.0",
                    "media-sensitive": "1.0.0", "media-convert": "1.0.0"}
        scripts = {
            "media-dedup": ["scan.py", "apply.py", "undo.py"],
            "media-organize": ["scan.py", "apply.py", "undo.py", "recover_dates.py"],
            "media-sensitive": ["fetch_models.py", "scan.py", "apply.py",
                                "undo.py", "exclusion.py"],
            "media-convert": ["scan.py", "apply.py", "undo.py"],
        }
        for skill, names in scripts.items():
            sdir = os.path.join(skills, skill, "scripts")
            os.makedirs(sdir, exist_ok=True)
            _write(os.path.join(skills, skill, "SKILL.md"),
                   "---\nname: %s\ndescription: stub sibling for tests\n"
                   "metadata:\n  version: \"%s\"\n---\n" % (skill, versions[skill]))
            for name in names:
                _write(os.path.join(sdir, name),
                       "import sys\nprint('stub %s %s ok')\n" % (skill, name))
        org_scan = ("import json, os, sys\n"
                    "a = sys.argv\n"
                    "out = a[a.index('--out') + 1]\n"
                    "os.makedirs(out, exist_ok=True)\n"
                    "json.dump({'schema': 1, 'tool': 'media-organize', "
                    "'dest': '', 'operations': []}, "
                    "open(os.path.join(out, 'plan.json'), 'w'))\n"
                    "open(os.path.join(out, 'summary.txt'), 'w').write('stub organize\\n')\n"
                    "print('stub organize scan ok')\n")
        self._set_script(skills, "media-organize", "scan.py", org_scan)
        return skills

    def _init_inplace(self, state, src, dest, skills, tag=""):
        return self._run_con(
            "init", "--state", state, "--source", src, "--dest", dest,
            "--tz", "local", "--work-mode", "in-place", "--skills-dir", skills,
            "--skip", "repair", "--skip", "sensitive", "--skip", "convert")

    # ------------------------------------------------- #475 CONS-ARCHIVE-MTIME
    def test_archive_intake_preserves_mtime(self):
        if con.ml is None:
            self.skipTest("vendored medialib missing")
        base = self._unique("arcmtime")
        os.makedirs(base)
        skills = self._skills(base)
        scan_code = '''\
import json, os, sys
a = list(sys.argv[1:])
out = a[a.index("--out") + 1]
min_age = 0.0
if "--min-age" in a:
    min_age = float(a[a.index("--min-age") + 1])
roots = [x for x in a if os.path.isdir(x)]
sys.path.insert(0, %r)
import medialib as ml
young = 0
checked = 0
for r in roots:
    for dp, dn, fn in os.walk(r):
        for f in sorted(fn):
            p = os.path.join(dp, f)
            checked += 1
            if ml.unit_skip_reason([p], min_age_s=min_age * 60) is not None:
                young += 1
os.makedirs(out, exist_ok=True)
json.dump({"schema": 2, "tool": "media-dedup", "manifest": {}, "groups": [],
           "version": "0.1.0", "age_skipped": young, "age_checked": checked},
          open(os.path.join(out, "plan.json"), "w"))
open(os.path.join(out, "summary.txt"), "w").write("stub dedup\\n")
print("stub dedup scan ok age_skipped=%%d" %% young)
''' % SCRIPTS
        self._set_script(skills, "media-dedup", "scan.py", scan_code)
        zpath = os.path.join(base, "takeout.zip")
        with zipfile.ZipFile(zpath, "w") as zf:
            zi = zipfile.ZipInfo("old_zip.jpg", date_time=(2020, 1, 2, 3, 4, 4))
            zi.external_attr = 0o600 << 16
            zf.writestr(zi, b"zip-bytes")
        tpath = os.path.join(base, "takeout.tar")
        ti = tarfile.TarInfo("old_tar.jpg")
        ti.size = len(b"tar-bytes")
        ti.mtime = 1577945044
        with tarfile.open(tpath, "w") as tf:
            tf.addfile(ti, io.BytesIO(b"tar-bytes"))
        state = os.path.join(base, "state")
        dest = os.path.join(base, "dest")
        work = os.path.join(base, "work")
        p = self._run_con(
            "init", "--state", state,
            "--source", zpath + "=zipsrc", "--source", tpath + "=tarsrc",
            "--dest", dest, "--work", work, "--work-mode", "copy",
            "--tz", "local", "--skills-dir", skills,
            "--skip", "repair", "--skip", "sensitive", "--skip", "convert")
        self.assertEqual(p.returncode, 0, p.stderr[-800:])
        p = self._run_con("scan", "--state", state, "intake")
        self.assertEqual(p.returncode, 0, p.stderr[-800:])
        p = self._run_con("dry-run", "--state", state, "intake")
        tok = self._token(p)
        self.assertTrue(tok, p.stderr[-800:])
        p = self._run_con("apply", "--state", state, "intake", "--confirm", tok)
        self.assertEqual(p.returncode, 0, p.stderr[-800:])
        # #525: archives are extracted one at a time; continue with the same token
        for _try in range(5):
            with open(os.path.join(state, "consolidate.json"), encoding="utf-8") as fh:
                _st = json.load(fh)["stages"]["intake"]["status"]
            if _st == "applied":
                break
            p = self._run_con("apply", "--state", state, "intake", "--confirm", tok)
            self.assertEqual(p.returncode, 0, p.stderr[-800:])
        with open(os.path.join(state, "plans", "00-intake", "plan.json"),
                  encoding="utf-8") as fh:
            plan = json.load(fh)
        self.assertEqual(len(plan["items"]), 2)
        for item in plan["items"]:
            wp = os.path.join(work, item["rel"])
            self.assertTrue(os.path.isfile(wp), wp)
            self.assertEqual(
                os.stat(wp).st_mtime_ns, item["mtime_ns"],
                "archive member %s did not keep the planned mtime" % item["rel"])
            self.assertIsNone(
                con.ml.unit_skip_reason([wp], min_age_s=600),
                "WORK file still reads as young after intake: %s" % item["rel"])
        p = self._run_con("scan", "--state", state, "dedup")
        self.assertEqual(p.returncode, 0, p.stderr[-800:])
        with open(os.path.join(state, "plans", "02-dedup", "plan.json"),
                  encoding="utf-8") as fh:
            dplan = json.load(fh)
        self.assertEqual(dplan.get("age_checked"), 2)
        self.assertEqual(dplan.get("age_skipped"), 0,
                         "dedup scan skipped freshly extracted members by age")

    # ------------------------------------------- #476 CONS-PARTIAL-REFUSAL-DEADEND
    def _partial_dedup(self, skills):
        scan_code = '''\
import json, os, sys
a = list(sys.argv[1:])
out = a[a.index("--out") + 1]
roots = [x for x in a if os.path.isdir(x)]
root = roots[0] if roots else ""
os.makedirs(out, exist_ok=True)
json.dump({"schema": 2, "tool": "media-dedup", "manifest": {}, "groups": [],
           "version": "0.1.0", "root": root},
          open(os.path.join(out, "plan.json"), "w"))
open(os.path.join(out, "summary.txt"), "w").write("stub dedup\\n")
print("stub dedup scan ok")
'''
        apply_code = '''\
import json, os, shutil, sys
plan = sys.argv[1]
apply = "--apply" in sys.argv
root = json.load(open(plan)).get("root", "")
src = os.path.join(root, "b.jpg")
dst = os.path.join(root, "_duplicados", "b.jpg")
if not apply:
    print("[dry-run] quarantine b.jpg -> _duplicados/b.jpg")
    sys.exit(0)
if os.path.exists(src):
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    shutil.move(src, dst)
    with open(os.path.join(os.path.dirname(plan), "journal.jsonl"), "a") as fh:
        fh.write(json.dumps({"action": "apply", "src": src, "dst": dst}) + "\\n")
print("1 moved, 1 refused")
sys.exit(3)
'''
        undo_code = '''\
import json, os, shutil, sys
journal = sys.argv[1]
dry = "--dry-run" in sys.argv
recs = []
if os.path.exists(journal):
    recs = [json.loads(l) for l in open(journal) if l.strip()]
if dry:
    print("would restore %d file(s)" % len(recs))
    sys.exit(0)
for r in recs:
    if os.path.exists(r["dst"]):
        os.makedirs(os.path.dirname(r["src"]), exist_ok=True)
        shutil.move(r["dst"], r["src"])
print("restored %d file(s)" % len(recs))
'''
        self._set_script(skills, "media-dedup", "scan.py", scan_code)
        self._set_script(skills, "media-dedup", "apply.py", apply_code)
        self._set_script(skills, "media-dedup", "undo.py", undo_code)

    def _partial_setup(self, tag):
        base = self._unique(tag)
        os.makedirs(base)
        src = os.path.join(base, "src")
        os.makedirs(src)
        _write(os.path.join(src, "a.jpg"), "a")
        _write(os.path.join(src, "b.jpg"), "b")
        dest = os.path.join(base, "dest")
        skills = self._skills(base)
        self._partial_dedup(skills)
        state = os.path.join(base, "state")
        p = self._init_inplace(state, src, dest, skills)
        self.assertEqual(p.returncode, 0, p.stderr[-800:])
        p = self._run_con("scan", "--state", state, "dedup")
        self.assertEqual(p.returncode, 0, p.stderr[-800:])
        p = self._run_con("dry-run", "--state", state, "dedup")
        tok = self._token(p)
        self.assertTrue(tok, p.stderr[-800:])
        p = self._run_con("apply", "--state", state, "dedup", "--confirm", tok)
        self.assertEqual(p.returncode, 3,
                         "partial apply must exit 3: %s%s"
                         % (p.stdout[-300:], p.stderr[-300:]))
        return {"base": base, "src": src, "dest": dest, "state": state,
                "tok": tok, "moved": os.path.join(src, "_duplicados", "b.jpg")}

    def test_partial_refusal_recovery(self):
        info = self._partial_setup("partial")
        state, src, tok = info["state"], info["src"], info["tok"]
        self.assertTrue(os.path.isfile(info["moved"]))
        p = self._run_con("next", "--state", state)
        self.assertEqual(p.returncode, 0, p.stderr[-300:])
        nxt = p.stdout.strip()
        self.assertIn("accept", nxt.lower(),
                      "next must ask for the refusal decision, got %r" % nxt)
        self.assertNotIn("scan organize", nxt)
        p = self._run_con("scan", "--state", state, "organize")
        self.assertEqual(p.returncode, 0, p.stderr[-500:])
        p = self._run_con("dry-run", "--state", state, "organize")
        otok = self._token(p)
        self.assertTrue(otok, p.stderr[-500:])
        p = self._run_con("apply", "--state", state, "organize", "--confirm", otok)
        self.assertEqual(p.returncode, 6,
                         "next stage must stay refused before accept (rc=%d)" % p.returncode)
        p = self._run_con("apply", "--state", state, "dedup", "--confirm", tok)
        self.assertNotEqual(p.returncode, 5,
                            "retry of the same partial apply token went stale")
        self.assertEqual(p.returncode, 3, p.stderr[-300:])
        p = self._run_con("accept", "--state", state, "dedup")
        self.assertEqual(p.returncode, 0, p.stderr[-500:])
        with open(os.path.join(state, "consolidate.json"), encoding="utf-8") as fh:
            rec = json.load(fh)["stages"]["dedup"]
        self.assertTrue(any(d.get("question") == "partial_refusals"
                            and d.get("answer") == "continue"
                            for d in rec.get("decisions", [])))
        p = self._run_con("apply", "--state", state, "organize", "--confirm", otok)
        self.assertEqual(p.returncode, 0, p.stderr[-800:])
        # skip after a partial refusal must keep the undo coverage
        info2 = self._partial_setup("partialskip")
        state2, src2 = info2["state"], info2["src"]
        p = self._run_con("skip", "--state", state2, "dedup", "--reason", "test skip")
        self.assertEqual(p.returncode, 0, p.stderr[-500:])
        p = self._run_con("undo", "--state", state2, "--to", "dedup", "--dry-run")
        self.assertEqual(p.returncode, 0, p.stderr[-500:])
        utok = self._token(p)
        self.assertTrue(utok,
                        "undo dry-run after skip printed no token: %s" % p.stdout[-300:])
        p = self._run_con("undo", "--state", state2, "--to", "dedup", "--confirm", utok)
        self.assertEqual(p.returncode, 0, p.stderr[-500:])
        self.assertTrue(os.path.isfile(os.path.join(src2, "b.jpg")))
        self.assertFalse(os.path.exists(os.path.join(src2, "_duplicados", "b.jpg")))

    def test_partial_refusal_sensitive_accept(self):
        """#667: partial refusal on sensitive blocks convert until accepted."""
        base = self._unique("partialsens")
        os.makedirs(base)
        dest = os.path.join(base, "dest")
        os.makedirs(dest)
        state_dir = os.path.join(base, "state")
        pdir = os.path.join(state_dir, "plans", "04-sensitive")
        os.makedirs(pdir)
        plan = {"schema": 1, "tool": "media-sensitive", "units": []}
        with open(os.path.join(pdir, "plan.json"), "w", encoding="utf-8") as fh:
            json.dump(plan, fh)
        with open(os.path.join(pdir, "dryrun.txt"), "w", encoding="utf-8") as fh:
            fh.write("dry\n")
        with open(os.path.join(pdir, "plan.json"), "rb") as fh:
            pbytes = fh.read()
        with open(os.path.join(pdir, "dryrun.txt"), "rb") as fh:
            dbytes = fh.read()
        token = hashlib.sha256(pbytes + dbytes + b"sensitive").hexdigest()[:8]
        state = {
            "schema": 1, "tool": "media-consolidate", "version": "0.1.0",
            "stage_order": con.STAGE_ORDER,
            "created": "never", "updated": "never",
            "config": {"sources": [{"label": "S", "path": dest, "kind": "folder"}],
                       "work": None, "work_mode": "in-place", "dest": dest,
                       "references": [], "tz": "local", "min_age_minutes": 0,
                       "skills_dirs": [], "stages_selected": ["sensitive", "convert"]},
            "siblings": {}, "tool_versions": {},
            "stages": {
                "intake": {"status": "skipped"}, "repair": {"status": "skipped"},
                "dedup": {"status": "skipped"}, "organize": {"status": "skipped"},
                "sensitive": {
                    "status": "dry-run",
                    "dry_run": {"at": "never", "token": token,
                                "output": "plans/04-sensitive/dryrun.txt"},
                    "dry_run_argv": [sys.executable, "-c",
                                     "import sys; sys.exit(3)"]},
                "convert": {"status": "todo"}}}
        with open(os.path.join(state_dir, "consolidate.json"), "w",
                  encoding="utf-8") as fh:
            json.dump(state, fh)
        p = self._run_con("apply", "--state", state_dir, "sensitive",
                          "--confirm", token)
        self.assertEqual(p.returncode, 3, p.stderr[-500:])
        with open(os.path.join(state_dir, "consolidate.json"), encoding="utf-8") as fh:
            saved = json.load(fh)
        self.assertEqual(saved["stages"]["sensitive"]["status"],
                         "applied-with-refusals")
        self.assertFalse(con.prev_stages_ok(saved, "convert")[0])
        p = self._run_con("next", "--state", state_dir)
        self.assertIn("accept", p.stdout.lower())
        self.assertNotIn("scan convert", p.stdout)
        p = self._run_con("accept", "--state", state_dir, "sensitive")
        self.assertEqual(p.returncode, 0, p.stderr[-500:])
        with open(os.path.join(state_dir, "consolidate.json"), encoding="utf-8") as fh:
            saved = json.load(fh)
        self.assertTrue(any(d.get("question") == "partial_refusals"
                            and d.get("answer") == "continue"
                            for d in saved["stages"]["sensitive"].get("decisions", [])))
        self.assertTrue(con.prev_stages_ok(saved, "convert")[0])

    # ------------------------------------------- #478 CONS-DEDUP-SPACE-INPLACE
    def test_dedup_space_inplace_uses_source_volume(self):
        base = self._unique("space478")
        os.makedirs(base)
        src = os.path.join(base, "src")
        dest = os.path.join(base, "dest")
        os.makedirs(src)
        os.makedirs(dest)
        with open(os.path.join(src, "clip.jpg"), "wb") as fh:
            fh.write(b"x" * 1000)
        state = {
            "_state_dir": os.path.join(base, "state"),
            "config": {"sources": [{"label": "S", "path": src, "kind": "folder"}],
                       "work": None, "work_mode": "in-place", "dest": dest},
            "stages": {}}
        real_stat = os.stat

        def _fake(p, *a, **k):
            ap = os.path.abspath(str(p))
            if ap == dest or ap.startswith(dest + os.sep):
                r = real_stat(p)
                ns = types.SimpleNamespace(
                    **{n: getattr(r, n) for n in dir(r) if n.startswith("st_")})
                ns.st_dev = 222
                return ns
            if ap == src or ap.startswith(src + os.sep):
                r = real_stat(p)
                ns = types.SimpleNamespace(
                    **{n: getattr(r, n) for n in dir(r) if n.startswith("st_")})
                ns.st_dev = 111
                return ns
            return real_stat(p, *a, **k)

        with mock.patch.object(con.os, "stat", side_effect=_fake):
            self.assertEqual(
                con.estimate_bytes(state, "dedup"), 0,
                "in-place dedup quarantine is <root>/_duplicados (same volume, "
                "rename, 0 bytes); estimated the whole source size instead")
        calls = []
        with mock.patch.object(con.os, "stat", side_effect=_fake), \
                mock.patch.object(con, "free_bytes",
                                  side_effect=lambda p: calls.append(p) or 0):
            con.check_space(state, "dedup")
        self.assertFalse(
            any(os.path.abspath(p) == dest or
                os.path.abspath(p).startswith(dest + os.sep) for p in calls),
            "check_space queried the DEST volume for an in-place dedup apply: %r"
            % (calls,))

    def test_dedup_space_inplace_cli_apply_not_exit_7(self):
        def _alt_volume(base):
            try:
                base_dev = os.stat(base).st_dev
            except OSError:
                return None
            cands = ["/dev/shm",
                     os.path.dirname(os.path.abspath(os.path.expanduser("~"))),
                     "/tmp"]
            for cand in cands:
                if not os.path.isdir(cand) or not os.access(cand, os.W_OK):
                    continue
                try:
                    if os.stat(cand).st_dev != base_dev:
                        return cand
                except OSError:
                    pass
            return None

        base = self._unique("spacecli")
        os.makedirs(base)
        alt = _alt_volume(base)
        if alt:
            alt_dir = tempfile.mkdtemp(prefix="con_space_alt_", dir=alt)
            self.addCleanup(shutil.rmtree, alt_dir, True)
            src = os.path.join(alt_dir, "src")
        else:
            src = os.path.join(base, "src")
        os.makedirs(src)
        with open(os.path.join(src, "clip.jpg"), "wb") as fh:
            fh.write(b"x" * 1000)
        dest = os.path.join(base, "dest")
        skills = self._skills(base)
        self._set_script(
            skills, "media-dedup", "scan.py",
            "import json, os, sys\n"
            "a = sys.argv\nout = a[a.index('--out') + 1]\n"
            "os.makedirs(out, exist_ok=True)\n"
            "json.dump({'schema': 2, 'tool': 'media-dedup', 'manifest': {}, "
            "'groups': [], 'version': '0.1.0'}, open(os.path.join(out, 'plan.json'), 'w'))\n"
            "open(os.path.join(out, 'summary.txt'), 'w').write('stub\\n')\n"
            "print('stub dedup scan ok')\n")
        self._set_script(
            skills, "media-dedup", "apply.py",
            "import os, sys\n"
            "plan = sys.argv[1]\n"
            "if '--apply' in sys.argv:\n"
            "    open(os.path.join(os.path.dirname(plan), 'journal.jsonl'), 'a').write("
            "'{\"action\": \"apply\"}\\n')\n"
            "print('stub dedup apply ok')\n")
        state = os.path.join(base, "state")
        p = self._init_inplace(state, src, dest, skills)
        self.assertEqual(p.returncode, 0, p.stderr[-800:])
        p = self._run_con("scan", "--state", state, "dedup")
        self.assertEqual(p.returncode, 0, p.stderr[-800:])
        p = self._run_con("dry-run", "--state", state, "dedup")
        tok = self._token(p)
        self.assertTrue(tok, p.stderr[-800:])
        if alt:
            p = self._run_con("apply", "--state", state, "dedup", "--confirm", tok,
                              env={"CONSOLIDATE_TEST_STATVFS_FREE": "0"})
            self.assertEqual(
                p.returncode, 0,
                "in-place dedup apply failed with low DEST free space (rc=%d): %s"
                % (p.returncode, p.stderr[-500:]))
        else:
            # portable fallback: same CLI entry point with a mocked source/dest
            # device split (no second real volume on this runner)
            real_stat = os.stat

            def _fake(p, *a, **k):
                ap = os.path.abspath(str(p))
                if ap == src or ap.startswith(src + os.sep):
                    r = real_stat(p)
                    ns = types.SimpleNamespace(
                        **{n: getattr(r, n) for n in dir(r) if n.startswith("st_")})
                    ns.st_dev = 111
                    return ns
                if ap == dest or ap.startswith(dest + os.sep):
                    r = real_stat(p)
                    ns = types.SimpleNamespace(
                        **{n: getattr(r, n) for n in dir(r) if n.startswith("st_")})
                    ns.st_dev = 222
                    return ns
                return real_stat(p, *a, **k)

            with mock.patch.dict(os.environ,
                                 {"CONSOLIDATE_TEST_STATVFS_FREE": "0"}):
                with mock.patch.object(con.os, "stat", side_effect=_fake):
                    try:
                        rc = con.main(["apply", "--state", state, "dedup",
                                       "--confirm", tok])
                    except SystemExit as exc:
                        rc = exc.code
            self.assertEqual(
                rc, 0,
                "in-place dedup apply failed with low DEST free space (rc=%r)" % rc)


class ConsPartialUndo(unittest.TestCase):
    """Fail-before gates for #533 (journal-based undo, partial convert) and
    #534 (repair scan parallel journal identity). Stdlib only."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = os.path.realpath(tempfile.mkdtemp(prefix="con_partial533_"))

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def _unique(self, tag):
        return os.path.join(self.tmp, "%s-%d" % (tag, time.time_ns()))

    def _run_con(self, *args):
        return subprocess.run(
            [sys.executable, "-I", CONSOLIDATE_PY] + list(args),
            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            universal_newlines=True, timeout=180)

    @staticmethod
    def _token(proc):
        for line in (proc.stdout or "").splitlines():
            if line.startswith("CONFIRM TOKEN:"):
                return line.split(":", 1)[1].strip()
        return None

    def _write_state(self, base, stages, extra_cfg=None):
        state_dir = os.path.join(base, "state")
        os.makedirs(state_dir, exist_ok=True)
        cfg = {"sources": [], "work": os.path.join(base, "work"),
               "work_mode": "in-place", "dest": os.path.join(base, "dest"),
               "references": [], "tz": "America/Sao_Paulo",
               "min_age_minutes": 0, "skills_dirs": [],
               "stages_selected": list(con.STAGES)}
        if extra_cfg:
            cfg.update(extra_cfg)
        state = {"schema": 1, "tool": "media-consolidate", "version": "1.0.0",
                 "created": "never", "updated": "never", "config": cfg,
                 "stage_order": con.STAGE_ORDER,
                 "siblings": {}, "tool_versions": {}, "stages": stages}
        with open(os.path.join(state_dir, "consolidate.json"), "w",
                  encoding="utf-8") as fh:
            json.dump(state, fh, indent=2, sort_keys=True)
        return state_dir

    def _stub_undo_skill(self, base, skill):
        skills = os.path.join(base, "stub-skills")
        sdir = os.path.join(skills, skill, "scripts")
        os.makedirs(sdir, exist_ok=True)
        _write(os.path.join(skills, skill, "SKILL.md"),
               "---\nname: %s\ndescription: stub\nmetadata:\n  version: \"1.0.0\"\n---\n" % skill)
        for name in con.NEEDED_SCRIPTS[skill]:
            code = ("import os, sys\n"
                    "if os.path.basename(__file__) == 'undo.py':\n"
                    "    j = sys.argv[1]\n"
                    "    open(os.path.join(os.path.dirname(j), 'undo-ran'), 'w').write('ok')\n"
                    "print('stub %s ok')\n" % skill)
            _write(os.path.join(sdir, name), code)
        return skills

    def _journal(self, state_dir, stage, lines):
        sub = con.PLAN_SUBDIR[stage]
        pdir = os.path.join(state_dir, "plans", sub)
        os.makedirs(pdir, exist_ok=True)
        with open(os.path.join(pdir, "journal.jsonl"), "w", encoding="utf-8") as fh:
            for rec in lines:
                fh.write(json.dumps(rec) + "\n")
        return pdir

    def test_failed_stage_with_journal_is_undo_target(self):
        for stage in ("dedup", "organize", "sensitive"):
            base = self._unique("failed-" + stage)
            os.makedirs(base)
            skills = self._stub_undo_skill(base, con.STAGE_SKILL[stage])
            stages = {s: {"status": "skipped"} for s in con.STAGES}
            stages[stage] = {"status": "failed", "apply": {"exit": 1}}
            state_dir = self._write_state(base, stages, {"skills_dirs": [skills]})
            src, dst = os.path.join(base, "src.jpg"), os.path.join(base, "dst.jpg")
            rec = {"action": "apply", "unit": "u1", "src": src, "dst": dst,
                   "sha256": "0" * 64, "mode": "move"}
            pdir = self._journal(state_dir, stage, [rec])
            p = self._run_con("undo", "--state", state_dir, "--to", stage)
            tok = self._token(p)
            self.assertTrue(tok, "%s failed stage not offered for undo: %s"
                            % (stage, (p.stdout + p.stderr)[-500:]))
            p = self._run_con("undo", "--state", state_dir, "--to", stage,
                              "--confirm", tok)
            self.assertEqual(p.returncode, 0, p.stderr[-500:])
            self.assertTrue(os.path.isfile(os.path.join(pdir, "undo-ran")),
                            "%s undo did not run for failed partial stage" % stage)
            with open(os.path.join(state_dir, "consolidate.json"),
                      encoding="utf-8") as fh:
                st = json.load(fh)["stages"][stage]
            self.assertEqual(st["status"], "undone")

    def test_scan_refuses_partial_failed_journal(self):
        base = self._unique("scan-refuse")
        os.makedirs(base)
        skills = os.path.join(base, "stub-skills")
        sdir = os.path.join(skills, "media-convert", "scripts")
        os.makedirs(sdir)
        _write(os.path.join(skills, "media-convert", "SKILL.md"),
               "---\nname: media-convert\ndescription: stub\nmetadata:\n  version: \"1.0.0\"\n---\n")
        _write(os.path.join(sdir, "scan.py"),
               "import json, os, sys\n"
               "# N4b marker for capability probe\n"
               "a = sys.argv\n"
               "out = a[a.index('--out') + 1]\n"
               "os.makedirs(out, exist_ok=True)\n"
               "json.dump({'version': 1, 'tool_versions': {}, 'items': []}, "
               "open(os.path.join(out, 'plan.json'), 'w'))\n")
        dest = os.path.join(base, "dest", "2020")
        os.makedirs(dest)
        _write(os.path.join(dest, "clip.avi"), "x")
        stages = {s: {"status": "skipped"} for s in con.STAGES}
        stages["convert"] = {"status": "failed", "apply": {"exit": 1}}
        state_dir = self._write_state(base, stages, {"skills_dirs": [skills]})
        pdir = self._journal(state_dir, "convert", [{
            "op": "convert", "id": "000001", "status": "done",
            "src": os.path.join(dest, "clip.avi"),
            "target": os.path.join(dest, "clip.mp4")}])
        jpath = os.path.join(pdir, "journal.jsonl")
        with open(jpath, "rb") as fh:
            before = fh.read()
        p = self._run_con("scan", "--state", state_dir, "convert")
        self.assertNotEqual(p.returncode, 0, "scan allowed over partial journal")
        self.assertIn("partial applied work", p.stderr)
        with open(os.path.join(state_dir, "consolidate.json"),
                  encoding="utf-8") as fh:
            st = json.load(fh)["stages"]["convert"]
        self.assertEqual(st["status"], "failed")
        with open(jpath, "rb") as fh:
            self.assertEqual(fh.read(), before)
        self.assertTrue(con.stage_undoable(
            con.load_state(state_dir) | {"_state_dir": state_dir}, "convert"))

    def test_convert_partial_nongrowth_is_applied_with_refusals(self):
        base = self._unique("convpartial")
        os.makedirs(base)
        dest = os.path.join(base, "dest", "2020")
        os.makedirs(dest)
        _write(os.path.join(dest, "clip.avi"), "x")
        pdir = os.path.join(base, "state", "plans", "06-convert")
        os.makedirs(pdir)
        with open(os.path.join(pdir, "plan.json"), "w", encoding="utf-8") as fh:
            json.dump({"version": 1, "tool_versions": {}, "items": []}, fh)
        with open(os.path.join(pdir, "dryrun.txt"), "w", encoding="utf-8") as fh:
            fh.write("dry\n")
        with open(os.path.join(pdir, "plan.json"), "rb") as fh:
            pb = fh.read()
        with open(os.path.join(pdir, "dryrun.txt"), "rb") as fh:
            db = fh.read()
        token = hashlib.sha256(pb + db + b"convert").hexdigest()[:8]
        journal = os.path.join(pdir, "journal.jsonl")
        code = (
            "import json, sys\n"
            "jp = %r\n"
            "with open(jp, 'w') as fh:\n"
            "    fh.write(json.dumps({'op':'convert','id':'1','status':'done','src':'a','target':'b'}) + '\\n')\n"
            "    fh.write(json.dumps({'op':'convert','id':'2','status':'rejected','src':'c','target':'d',"
            "'failures':['structural check failed']}) + '\\n')\n"
            "print('summary: done=1, rejected=1')\n"
            "sys.exit(1)\n" % journal)
        stages = {s: {"status": "skipped"} for s in con.STAGES}
        stages["convert"] = {
            "status": "dry-run",
            "scan": {"at": "never", "counts": {"done": 0}},
            "dry_run": {"at": "never", "token": token,
                        "output": "plans/06-convert/dryrun.txt"},
            "dry_run_argv": [sys.executable, "-c", code]}
        state_dir = self._write_state(base, stages)
        p = self._run_con("apply", "--state", state_dir, "convert", "--confirm", token)
        self.assertEqual(p.returncode, 3, (p.stdout + p.stderr)[-600:])
        with open(os.path.join(state_dir, "consolidate.json"), encoding="utf-8") as fh:
            rec = json.load(fh)["stages"]["convert"]
        self.assertEqual(rec["status"], "applied-with-refusals")
        self.assertEqual(rec["apply"].get("counts"), {"done": 1, "rejected": 1})

    def test_convert_undo_recovers_moved_output(self):
        """#533 fix 5: convert undo restores from backup when organize moved the output."""
        undo_py = os.path.join(os.path.dirname(os.path.dirname(HERE)),
                               "media-convert", "skills", "media-convert",
                               "scripts", "undo.py")
        base = self._unique("recover-moved")
        os.makedirs(base)
        work = os.path.join(base, "work")
        dest = os.path.join(base, "dest")
        backup_dir = os.path.join(base, "backup")
        os.makedirs(work)
        os.makedirs(dest)
        os.makedirs(backup_dir)
        orig_bytes, conv_bytes = b"original-bytes", b"converted-bytes"
        orig_sha = hashlib.sha256(orig_bytes).hexdigest()
        conv_sha = hashlib.sha256(conv_bytes).hexdigest()
        # replace-mode .mp4: converted bytes were moved by organize undo to WORK
        final_src = os.path.join(work, "clip.mp4")
        target = os.path.join(dest, "clip.mp4")
        backup = os.path.join(backup_dir, "clip.mp4")
        with open(final_src, "wb") as fh:
            fh.write(conv_bytes)
        with open(backup, "wb") as fh:
            fh.write(orig_bytes)
        pdir = os.path.join(base, "state", "plans", "06-convert")
        os.makedirs(pdir)
        rec = {"op": "convert", "id": "000001", "status": "done",
               "mode": "replace", "src": target, "target": target,
               "backup": backup, "src_sha256": orig_sha,
               "backup_sha256": orig_sha, "target_sha256": conv_sha,
               "sidecars": [], "subtitle_sidecars": []}
        with open(os.path.join(pdir, "journal.jsonl"), "w", encoding="utf-8") as fh:
            fh.write(json.dumps(rec) + "\n")
        rmap = os.path.join(pdir, "undo-recovery.json")
        with open(rmap, "w", encoding="utf-8") as fh:
            json.dump({"version": 1, "items": {"000001": {
                "final_src": final_src, "moved_output": final_src,
                "target": target}}}, fh)
        p = subprocess.run([sys.executable, "-I", undo_py, pdir,
                            "--recover-map", rmap],
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                           universal_newlines=True, timeout=60)
        self.assertEqual(p.returncode, 0, (p.stdout + p.stderr)[-500:])
        with open(final_src, "rb") as fh:
            self.assertEqual(fh.read(), orig_bytes,
                             "recovered original bytes at pre-organize path")
        self.assertFalse(os.path.exists(target))
        self.assertFalse(os.path.exists(backup))
        # tampered moved output is refused and kept
        base2 = self._unique("recover-bad")
        os.makedirs(base2)
        final_src2 = os.path.join(base2, "work", "clip.mp4")
        target2 = os.path.join(base2, "dest", "clip.mp4")
        backup2 = os.path.join(base2, "backup", "clip.mp4")
        for d in (os.path.dirname(final_src2), os.path.dirname(target2),
                  os.path.dirname(backup2)):
            os.makedirs(d, exist_ok=True)
        with open(final_src2, "wb") as fh:
            fh.write(b"user-edited")
        with open(backup2, "wb") as fh:
            fh.write(orig_bytes)
        pdir2 = os.path.join(base2, "state", "plans", "06-convert")
        os.makedirs(pdir2)
        rec2 = dict(rec, src=target2, target=target2, backup=backup2)
        with open(os.path.join(pdir2, "journal.jsonl"), "w", encoding="utf-8") as fh:
            fh.write(json.dumps(rec2) + "\n")
        rmap2 = os.path.join(pdir2, "undo-recovery.json")
        with open(rmap2, "w", encoding="utf-8") as fh:
            json.dump({"version": 1, "items": {"000001": {
                "final_src": final_src2, "moved_output": final_src2,
                "target": target2}}}, fh)
        p = subprocess.run([sys.executable, "-I", undo_py, pdir2,
                            "--recover-map", rmap2],
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                           universal_newlines=True, timeout=60)
        self.assertNotEqual(p.returncode, 0, "changed output must be refused")
        with open(final_src2, "rb") as fh:
            self.assertEqual(fh.read(), b"user-edited",
                             "changed file must be kept untouched")
        self.assertTrue(os.path.exists(backup2))

    def test_failed_after_committing_with_backup_is_undo_work(self):
        """Review of #533: a `failed` record after a `committing` intention
        that left the original parked in its backup must count as undo work."""
        base = self._unique("failed-evidence")
        os.makedirs(base)
        state_dir = self._write_state(base, {"convert": {"status": "applied"}})
        pdir = con.plan_dir({"config": {"dest": os.path.join(base, "dest")},
                             "_state_dir": state_dir}, "convert")
        os.makedirs(pdir, exist_ok=True)
        backup = os.path.join(base, "backup-orig.bin")
        with open(backup, "wb") as fh:
            fh.write(b"ORIGINAL")
        src_path = os.path.join(base, "src.avi")
        with open(src_path, "wb") as fh:  # intact original: no src evidence
            fh.write(b"ORIGINAL")
        rec = {"op": "convert", "id": "000001",
               "src": src_path,
               "target": os.path.join(base, "out.mp4"), "backup": backup,
               "status": "committing"}
        failed = dict(rec, status="failed", failures=["boom"])
        with open(os.path.join(pdir, "journal.jsonl"), "w", encoding="utf-8") as fh:
            fh.write(json.dumps(rec) + "\n" + json.dumps(failed) + "\n")
        with open(os.path.join(state_dir, "consolidate.json"), encoding="utf-8") as fh:
            state = json.load(fh)
        state["_state_dir"] = state_dir
        info = con.stage_journal_info(state, "convert")
        self.assertTrue(info["has_work"],
                        "failed after committing with backup evidence must be work: %r" % info)
        os.remove(backup)
        info2 = con.stage_journal_info(state, "convert")
        self.assertFalse(info2["has_work"],
                         "failed without evidence must not be work: %r" % info2)

    def test_repair_parallel_journal_identity(self):
        base = self._unique("repair-par")
        os.makedirs(base)
        src = os.path.join(base, "src")
        os.makedirs(src)
        for i in range(4):
            _write(os.path.join(src, "clip%d.mp4" % i), "x" * (20 + i))
        skills = os.path.join(base, "stub-skills")
        sdir = os.path.join(skills, "media-repair", "scripts")
        os.makedirs(sdir)
        _write(os.path.join(skills, "media-repair", "SKILL.md"),
               "---\nname: media-repair\ndescription: stub\nmetadata:\n  version: \"1.0.0\"\n---\n")
        _write(os.path.join(sdir, "diagnose.py"),
               "import json, os, sys, time\n"
               "time.sleep(0.005)\n"
               "print(json.dumps({'verdict': 'OK', 'explanation': os.path.basename(sys.argv[1])}))\n")
        state_dir = os.path.join(base, "state")
        os.makedirs(state_dir)
        state = {"_state_dir": state_dir,
                 "config": {"sources": [{"label": "S", "path": src}],
                            "work": None, "work_mode": "in-place",
                            "dest": os.path.join(base, "dest"), "references": [],
                            "tz": "local", "min_age_minutes": 0,
                            "skills_dirs": [skills],
                            "stages_selected": ["repair"]},
                 "stages": {}}
        try:
            con.do_scan_repair(state, jobs=1)
        except TypeError:
            self.fail("old do_scan_repair has no jobs parameter (#534 requires parallel)")
        jl = os.path.join(state_dir, "plans", "01-repair", "diagnose.jsonl")
        with open(jl, "rb") as fh:
            ref = fh.read()
        self.assertEqual(len([x for x in ref.splitlines() if x.strip()]), 4)
        os.remove(jl)
        con.do_scan_repair(state, jobs=4)
        with open(jl, "rb") as fh:
            self.assertEqual(fh.read(), ref,
                             "diagnose.jsonl must be byte-identical for 1 vs 4 jobs")


if __name__ == "__main__":
    unittest.main(verbosity=2)
