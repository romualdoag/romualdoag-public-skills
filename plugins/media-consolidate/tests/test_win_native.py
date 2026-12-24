#!/usr/bin/env python3
"""Native-Windows holes in media-consolidate (no Git Bash/WSL): fail-before gates.

Run: python3 -I plugins/media-consolidate/tests/test_win_native.py.

Each test FAILS on the pre-fix code and passes after, on any OS.

Covers: _pid_alive (os.kill(pid, 0) is a POSIX existence probe - on native
Windows it is NOT a probe, so the lock used a read-only handle there instead),
doctor without bash (no traceback when Git Bash/WSL is absent: the skill is
recorded, not crashed), run_sibling with a missing binary (FileNotFoundError
is an OSError, not a SubprocessError: journal rc=1 instead of a traceback),
and _fix_stdio (no console crash on CJK paths).

CONSOLIDATE-HARDEN (#206): reference inside *.photoslibrary refused at init
(SPEC 7.3), MEDIA_SKILLS_DIR honored (SPEC 5.1), WORK labels never carry
path separators (native Windows makedirs), doctor --install needs --yes
(consent before any install), and a stub stages 0-5 end to end with spaces
in every path (subprocess argv list only, never shell; fetch_models.py is
never invoked - model downloads need their own consent).

SIBLING-DISCOVERY (#252): the marketplace plugin-cache layout (one folder
per plugin, each versioned) is probed, newest version first; siblings found
without --skills-dir. Unit and synthetic-cache tests fail on the pre-#252
code (which only had the shared-root shape).

UNDO-GLOBAL (#211): bare undo dry-runs by default; the token binds the
sibling journal SHA-256s, so a journal changed or deleted since the
dry-run is refused.
"""
import argparse
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import redirect_stdout
from unittest import mock


HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPTS = os.path.join(os.path.dirname(HERE), "skills", "media-consolidate", "scripts")
sys.path.insert(0, SCRIPTS)
import consolidate as con
import space_plan as spmod


class WinNative(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = os.path.realpath(tempfile.mkdtemp(prefix="con_winnative_"))

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def test_pid_alive_self_and_dead(self):
        """a live pid is alive; a reaped child is not (both OSes, no tools).

        The child sleeps: on Windows there is no zombie state, so an instantly
        exiting child would already read as dead (exit code set) by the time
        the probe runs - a race, not a signal.
        """
        proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
        try:
            self.assertTrue(con._pid_alive(proc.pid))
        finally:
            proc.kill()
            proc.wait()
        self.assertFalse(con._pid_alive(proc.pid))
        self.assertTrue(con._pid_alive(os.getpid()))

    def test_acquire_lock_replaces_stale(self):
        """REGRESSION GATE (passes before and after on POSIX): a lock file
        pointing at a dead pid is replaced, not held forever. On native
        Windows CI this exercises the fixed _pid_alive path end to end."""
        state_dir = os.path.join(self.tmp, "stale-state")
        os.makedirs(state_dir)
        with open(os.path.join(state_dir, "consolidate.json"), "w", encoding="utf-8") as fh:
            json.dump({"config": {}}, fh)
        proc = subprocess.Popen([sys.executable, "-c", "pass"])
        proc.wait()
        with open(con.lock_path(state_dir), "w", encoding="utf-8") as fh:
            json.dump({"pid": proc.pid, "host": "test", "started": "never"}, fh)
        info = con.acquire_lock(state_dir)
        try:
            self.assertEqual(info["pid"], os.getpid())
        finally:
            con.release_lock(state_dir, info)
        self.assertFalse(os.path.exists(con.lock_path(state_dir)))

    def _doctor_state(self):
        state_dir = os.path.join(self.tmp, "doc-state-%d" % time.time_ns())
        os.makedirs(state_dir)
        skill_dir = os.path.join(state_dir, "media-repair")
        os.makedirs(os.path.join(skill_dir, "scripts"))
        with open(os.path.join(skill_dir, "scripts", "check_prereqs.sh"), "w",
                  encoding="utf-8") as fh:
            fh.write("#!/bin/sh\necho '{}'\n")
        with open(os.path.join(state_dir, "consolidate.json"), "w", encoding="utf-8") as fh:
            json.dump({"stage_order": con.STAGE_ORDER,
                       "config": {"stages_selected": ["repair"],
                                  "skills_dirs": [state_dir]},
                       "stages": {}}, fh)
        return state_dir

    def test_doctor_without_bash(self):
        """no bash on the box: fail closed with a note, never required_ok=true."""
        state_dir = self._doctor_state()
        args = argparse.Namespace(state=state_dir, install=False, yes=False,
                                  all=False, json=True)
        import io
        from contextlib import redirect_stdout
        buf = io.StringIO()
        code = None
        with mock.patch.object(con, "BASH", "/nonexistent-bash-xyz"):
            with redirect_stdout(buf):
                try:
                    con.cmd_doctor(args)
                except SystemExit as e:
                    code = e.code
        self.assertEqual(code, 1, "missing bash must exit nonzero (got %r)" % (code,))
        doc = json.loads(buf.getvalue())
        self.assertIs(doc.get("required_ok"), False)
        self.assertIs(doc.get("doctor_ran"), False)
        self.assertTrue(any(s.get("skill") == "media-repair"
                            for s in doc.get("stages_skipped", [])))
        notes = doc["by_skill"]["media-repair"]["notes"]
        self.assertTrue(any("doctor could not run" in n for n in notes),
                        "missing-bash note not recorded: %r" % notes)

    def test_run_sibling_missing_binary(self):
        """a missing sibling binary journals rc=1 instead of raising."""
        state_dir = os.path.join(self.tmp, "sib-state")
        os.makedirs(state_dir, exist_ok=True)
        state = {"_state_dir": state_dir}
        proc = con.run_sibling(state, "repair", ["/nonexistent-binary-xyz", "--x"])
        self.assertEqual(proc.returncode, 1)
        # the failure is journaled, never a traceback: Windows reports
        # "[WinError 2] ..." without the file name, POSIX includes it.
        self.assertTrue(proc.stderr.strip(), "sibling failure left no trace")
        self.assertTrue("Traceback" not in proc.stderr)

    def test_fix_stdio_survives_cp1252_console(self):
        """eprint of a mixed path to a strict cp1252 stderr must not raise.

        fix_stdio keeps the platform encoding (Latin bytes stay Latin, only
        the unencodable run becomes ASCII escapes), so the child is read back
        with that same encoding - exactly what a cp1252 parent (or console)
        sees on native Windows.
        """
        code = ("import sys; sys.path.insert(0, %r); "
                "sys.stderr.reconfigure(encoding='cp1252', errors='strict'); "
                "import consolidate as con; con._fix_stdio(); "
                "con.eprint('a\u00e7\u00e3o \u65e5\u672c\u306e\u5199\u771f.jpg -> ok')" % SCRIPTS)
        r = subprocess.run([sys.executable, "-I", "-c", code],
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                           timeout=120)
        self.assertEqual(r.returncode, 0,
                         "eprint to cp1252 stderr raised")
        err = r.stderr.decode("cp1252")
        self.assertIn("a\u00e7\u00e3o", err)
        self.assertIn("\\u", err)

    def test_reference_inside_photoslibrary_refused(self):
        """SPEC 7.3: a reference inside *.photoslibrary is refused at init."""
        src = os.path.join(self.tmp, "ref-src")
        os.makedirs(src, exist_ok=True)
        with open(os.path.join(src, "a.txt"), "w", encoding="utf-8") as fh:
            fh.write("hi\n")
        ref = os.path.join(self.tmp, "ref-lib.photoslibrary", "ref")
        os.makedirs(ref, exist_ok=True)
        with open(os.path.join(ref, "k.txt"), "w", encoding="utf-8") as fh:
            fh.write("x\n")
        state = os.path.join(self.tmp, "ref-state")
        dest = os.path.join(self.tmp, "ref-dest")
        code = ("import sys; sys.path.insert(0, %r); "
                "import consolidate as con; "
                "sys.argv=['consolidate.py','init','--state',%r,'--source',%r,"
                "'--dest',%r,'--tz','America/Sao_Paulo','--work-mode','copy',"
                "'--min-age','0','--reference',%r,"
                "'--skip','repair','--skip','dedup',"
                "'--skip','sensitive','--skip','convert']; "
                "con.main()" % (SCRIPTS, state, src, dest, ref))
        r = subprocess.run([sys.executable, "-I", "-c", code],
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                           timeout=120)
        self.assertEqual(r.returncode, 2,
                         "reference inside photoslibrary must exit 2")
        out = (r.stdout.decode("utf-8", "replace")
               + r.stderr.decode("utf-8", "replace"))
        self.assertIn("Photos library", out)

    def test_media_skills_dir_env_honored(self):
        """SPEC 5.1: MEDIA_SKILLS_DIR dirs are searched after --skills-dir."""
        cands = con.candidate_skill_dirs(
            "media-dedup", [os.path.join(self.tmp, "explicit")])
        self.assertTrue(any(c.endswith(os.path.join("explicit", "media-dedup"))
                            for c in cands))
        with mock.patch.dict(os.environ,
                             {"MEDIA_SKILLS_DIR": os.pathsep.join(
                                 [os.path.join(self.tmp, "envA"),
                                  os.path.join(self.tmp, "envB")])}):
            cands = con.candidate_skill_dirs("media-dedup", [])
        self.assertIn(os.path.join(self.tmp, "envA", "media-dedup"), cands)
        self.assertIn(os.path.join(self.tmp, "envB", "media-dedup"), cands)

    def test_marketplace_cache_newest_version_first(self):
        """SPEC 5.1 (#252): the versioned marketplace cache is probed, newest first.

        Fail-before: on the pre-#252 code the versioned cache
        (<cache>/<marketplace>/<skill>/<version>/skills/<skill>) produced no
        candidate and a second installed version never won over the first;
        the repair-only stub below found nothing.
        """
        cache = os.path.join(self.tmp, "mkt-%d" % time.time_ns(),
                             "plugins", "cache", "mkt")
        stubs = {}
        for version in ("0.1.0", "0.2.0"):
            sib = os.path.join(cache, "media-dedup", version,
                               "skills", "media-dedup")
            self._stub_skill(os.path.join(cache, "media-dedup", version),
                             "media-dedup", skills_subdir="skills")
            stubs[version] = sib
        own = os.path.join(cache, "media-consolidate", "0.1.0",
                           "skills", "media-consolidate")
        os.makedirs(os.path.join(own, "scripts"), exist_ok=True)
        cands = con._marketplace_cache_dirs(own, "media-dedup")
        self.assertEqual(cands, [stubs["0.2.0"], stubs["0.1.0"]])
        self.assertLess(con._version_sort_key("0.1.0"),
                        con._version_sort_key("0.2.0"))
        self.assertLess(con._version_sort_key("0.2.0"),
                        con._version_sort_key("0.10.0"))

    def test_marketplace_cache_synthetic_e2e(self):
        """SPEC 5.1 (#252): siblings are found in a synthetic plugin cache.

        Fail-before: on the pre-#252 code this init exited 4 (the cache
        shape was UNVERIFIED); after the fix it exits 0 with no --skills-dir.
        Portable: stdlib + stub skills only, runs on macOS, Linux and
        native Windows.
        """
        tag = "mkt-%d" % time.time_ns()
        cache = os.path.join(self.tmp, "cache-" + tag,
                             "plugins", "cache", "mkt")
        for skill in ("media-dedup", "media-organize",
                      "media-sensitive", "media-convert"):
            self._stub_skill(os.path.join(cache, skill, "0.1.0"),
                             skill, skills_subdir="skills")
        own_scripts = os.path.join(cache, "media-consolidate", "0.1.0",
                                   "skills", "media-consolidate", "scripts")
        os.makedirs(own_scripts, exist_ok=True)
        for name in ("consolidate.py", "medialib.py", "space_plan.py"):
            shutil.copy(os.path.join(SCRIPTS, name),
                        os.path.join(own_scripts, name))
        src = os.path.join(self.tmp, "cache-src-" + tag)
        os.makedirs(src)
        with open(os.path.join(src, "a.txt"), "w", encoding="utf-8") as fh:
            fh.write("x\n")
        state = os.path.join(self.tmp, "cache-state-" + tag)
        dest = os.path.join(self.tmp, "cache-dest-" + tag)
        env = dict(os.environ)
        env.pop("MEDIA_SKILLS_DIR", None)
        r = subprocess.run(
            [sys.executable, "-I",
             os.path.join(own_scripts, "consolidate.py"),
             "init", "--state", state, "--source", src, "--dest", dest,
             "--tz", "America/Sao_Paulo", "--work-mode", "copy",
             "--min-age", "0", "--skip", "repair"],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            timeout=300, env=env)
        self.assertEqual(r.returncode, 0,
                         "init in the marketplace cache: %s"
                         % (r.stderr.decode()[-800:]))

    def test_marketplace_cache_legacy_plugins_layout(self):
        """SPEC 5.1: <cache>/plugins/<own>/skills/<own> finds the sibling beside it.

        Fail-before: the pre-#293 code went three dirname() up from the skill
        folder, so the legacy candidate landed at <cache>/<sib>/skills/<sib>
        (outside the shared <cache>/plugins root) and nothing was found.
        Portable: stdlib only, runs on macOS, Linux and native Windows.
        """
        cache = os.path.join(self.tmp, "legacy-%d" % time.time_ns(),
                             "plugins")
        sib = os.path.join(cache, "media-dedup", "skills", "media-dedup")
        os.makedirs(os.path.join(sib, "scripts"))
        with open(os.path.join(sib, "SKILL.md"), "w",
                  encoding="utf-8") as fh:
            fh.write("---\nname: media-dedup\ndescription: stub\nmetadata:\n"
                     '  version: "1.0.0"\n---\n')
        own = os.path.join(cache, "media-consolidate", "skills",
                           "media-consolidate")
        os.makedirs(own)
        cands = con._marketplace_cache_dirs(own, "media-dedup")
        self.assertIn(sib, cands)

    def test_install_sh_layout_siblings_found(self):
        """SPEC 5.1 (#252 DoD b): the install.sh per-client layout resolves siblings.

        install.sh copies every skill as <client-skills>/<skill>/ (SKILL.md +
        scripts directly inside - the same shape for every --agent client), so
        init from an installed copy must find the siblings with no
        --skills-dir and no MEDIA_SKILLS_DIR. Portable: stdlib + stub skills
        only, runs on macOS, Linux and native Windows (the shell itself is
        pinned per agent by tests/test_install.py).
        """
        tag = "inst-%d" % time.time_ns()
        installed = os.path.join(self.tmp, "client skills " + tag)
        for skill in ("media-dedup", "media-organize",
                      "media-sensitive", "media-convert"):
            self._stub_skill(installed, skill)
        own_scripts = os.path.join(installed, "media-consolidate", "scripts")
        os.makedirs(own_scripts, exist_ok=True)
        for name in ("consolidate.py", "medialib.py", "space_plan.py"):
            shutil.copy(os.path.join(SCRIPTS, name),
                        os.path.join(own_scripts, name))
        src = os.path.join(self.tmp, "inst-src-" + tag)
        os.makedirs(src)
        with open(os.path.join(src, "a.txt"), "w", encoding="utf-8") as fh:
            fh.write("x\n")
        state = os.path.join(self.tmp, "inst-state-" + tag)
        dest = os.path.join(self.tmp, "inst-dest-" + tag)
        env = dict(os.environ)
        env.pop("MEDIA_SKILLS_DIR", None)
        r = subprocess.run(
            [sys.executable, "-I",
             os.path.join(own_scripts, "consolidate.py"),
             "init", "--state", state, "--source", src, "--dest", dest,
             "--tz", "America/Sao_Paulo", "--work-mode", "copy",
             "--min-age", "0", "--skip", "repair"],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            timeout=300, env=env)
        self.assertEqual(r.returncode, 0,
                         "init from the install.sh layout: %s"
                         % (r.stderr.decode()[-800:]))

    def test_install_sh_covers_every_client(self):
        """install.sh target_dir() defines a user-level dir for every KNOWN agent.

        DoD (b) pin: a client in KNOWN without a user target (or a target
        without a KNOWN entry) silently breaks `./install.sh --agent
        <client>`; the install behaviour itself is covered per agent by
        tests/test_install.py. Portable: plain text parsing, no shell.
        """
        root = os.path.dirname(os.path.dirname(os.path.dirname(HERE)))
        with open(os.path.join(root, "install.sh"), encoding="utf-8") as fh:
            text = fh.read()
        known = []
        targets = set()
        for line in text.splitlines():
            stripped = line.strip()
            if stripped.startswith("KNOWN="):
                known = stripped.split('"')[1].split()
            if ":user)" in stripped and "echo" in stripped:
                targets.add(stripped.split(":user)")[0].split()[-1])
        self.assertTrue(known, "KNOWN agents not parsed from install.sh")
        self.assertEqual(set(known), targets)

    def test_label_sanitizes_windows_separators(self):
        """WORK labels never carry path separators (native Windows makedirs)."""
        _path, label = con.parse_source_arg(
            os.path.join(self.tmp, "nope-missing") + "=a/b\\c:d")
        self.assertNotIn("/", label)
        self.assertNotIn("\\", label)
        self.assertNotIn(":", label)

    def test_photos_hit_case_insensitive(self):
        base = os.path.join(self.tmp, "Lib.PHOTOSLIBRARY", "originals")
        os.makedirs(base, exist_ok=True)
        self.assertTrue(con.photos_hit(base))
        self.assertFalse(con.photos_hit(self.tmp))

    def test_doctor_install_needs_yes(self):
        """Combined doctor install without --yes refuses before any consent."""
        state_dir = self._doctor_state()
        code = ("import sys; sys.path.insert(0, %r); "
                "import consolidate as con; "
                "sys.argv=['consolidate.py','doctor','--state',%r,"
                "'--install']; con.main()" % (SCRIPTS, state_dir))
        r = subprocess.run([sys.executable, "-I", "-c", code],
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                           timeout=120)
        self.assertEqual(r.returncode, 2)

    def _stub_skill(self, root, skill, skills_subdir=None):
        # skills_subdir="skills" builds the marketplace-cache inner shape:
        # <root>/<version>/skills/<skill>/ (root already ends at <skill>).
        base = os.path.join(root, skills_subdir) if skills_subdir else root
        sk = os.path.join(base, skill)
        scripts = os.path.join(sk, "scripts")
        os.makedirs(scripts, exist_ok=True)
        ver = "1.0.0"
        with open(os.path.join(sk, "SKILL.md"), "w", encoding="utf-8") as fh:
            fh.write("---\nname: %s\ndescription: stub\nmetadata:\n"
                     "  version: \"%s\"\n---\n" % (skill, ver))
        if skill == "media-dedup":
            scan = ("import json,os,sys\n"
                    "a=sys.argv[1:]\n"
                    "out=a[a.index('--out')+1]\n"
                    "os.makedirs(out,exist_ok=True)\n"
                    "json.dump({'schema':2,'tool':'media-dedup',"
                    "'manifest':[],'groups':[]},"
                    "open(os.path.join(out,'plan.json'),'w'))\n"
                    "open(os.path.join(out,'summary.txt'),'w').write('stub ok\\n')\n"
                    "print('stub scanned: '+out)\n")
        elif skill == "media-convert":
            # N4b capability probe text lives in the real scan.py; the stub
            # carries the same marker so the adapter accepts it.
            scan = ("import json,os,sys\n"
                    "# probable Live motion (N4b marker for the adapter probe)\n"
                    "a=sys.argv[1:]\n"
                    "out=a[a.index('--out')+1]\n"
                    "os.makedirs(out,exist_ok=True)\n"
                    "json.dump({'version':1,"
                    "'tool_versions':{'python':'stub'}},"
                    "open(os.path.join(out,'plan.json'),'w'))\n"
                    "open(os.path.join(out,'summary.txt'),'w').write('stub ok\\n')\n"
                    "print('stub scanned: '+out)\n")
        elif skill == "media-organize":
            scan = ("import json,os,sys\n"
                    "a=sys.argv[1:]\n"
                    "out=a[a.index('--out')+1]\n"
                    "os.makedirs(out,exist_ok=True)\n"
                    "json.dump({'schema':1,'tool':'media-organize'},"
                    "open(os.path.join(out,'plan.json'),'w'))\n"
                    "open(os.path.join(out,'summary.txt'),'w').write('stub ok\\n')\n"
                    "print('stub scanned: '+out)\n")
        else:  # media-sensitive
            scan = ("import json,os,sys\n"
                    "a=sys.argv[1:]\n"
                    "out=a[a.index('--out')+1]\n"
                    "os.makedirs(out,exist_ok=True)\n"
                    "json.dump({'schema':1,'tool':'media-sensitive'},"
                    "open(os.path.join(out,'plan.json'),'w'))\n"
                    "open(os.path.join(out,'summary.txt'),'w').write('stub ok\\n')\n"
                    "print('stub scanned: '+out)\n")
        if skill == "media-sensitive":
            with open(os.path.join(scripts, "exclusion.py"), "w",
                      encoding="utf-8") as fh:
                fh.write("# S09 exclusion marker stub\n")
        with open(os.path.join(scripts, "scan.py"), "w",
                  encoding="utf-8") as fh:
            fh.write("#!/usr/bin/env python3\n" + scan)
        with open(os.path.join(scripts, "apply.py"), "w",
                  encoding="utf-8") as fh:
            fh.write("#!/usr/bin/env python3\nimport sys\n"
                     "print('stub apply ok')\n")
        with open(os.path.join(scripts, "undo.py"), "w",
                  encoding="utf-8") as fh:
            fh.write("#!/usr/bin/env python3\nprint('stub undo ok')\n")
        for extra in ({"media-organize": ["recover_dates.py"],
                       "media-sensitive": ["fetch_models.py"]}.get(skill, [])):
            with open(os.path.join(scripts, extra), "w",
                      encoding="utf-8") as fh:
                fh.write("# stub\n")

    def test_spaces_stub_e2e_no_fetch_models(self):
        """Stages 0-5 with spaces in every path, subprocess only, no consent.

        Intake is real (verified copies with spaces); dedup/organize/
        sensitive/convert run as stub siblings through sys.executable -I
        (argv list, never shell). fetch_models.py is never invoked: model
        downloads need their own consent at the sensitive stage.
        """
        tag = "sp ace-%d" % time.time_ns()
        src = os.path.join(self.tmp, "My Source " + tag)
        os.makedirs(os.path.join(src, "sub dir"))
        with open(os.path.join(src, "sub dir", "pic 1.txt"), "w",
                  encoding="utf-8") as fh:
            fh.write("pic\n")
        with open(os.path.join(src, "top file.txt"), "w",
                  encoding="utf-8") as fh:
            fh.write("top\n")
        skills = os.path.join(self.tmp, "My Skills " + tag)
        for skill in ("media-dedup", "media-organize",
                      "media-sensitive", "media-convert"):
            self._stub_skill(skills, skill)
        state = os.path.join(self.tmp, "My State " + tag)
        dest = os.path.join(self.tmp, "My Dest " + tag)
        env = dict(os.environ)
        env.pop("MEDIA_SKILLS_DIR", None)
        base = [sys.executable, "-I",
                os.path.join(SCRIPTS, "consolidate.py")]
        r = subprocess.run(base + ["init", "--state", state,
                                   "--source", src, "--dest", dest,
                                   "--tz", "America/Sao_Paulo",
                                   "--work-mode", "copy", "--min-age", "0",
                                   "--skip", "repair",
                                   "--skills-dir", skills],
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                           timeout=300, env=env)
        self.assertEqual(r.returncode, 0, r.stderr.decode()[-500:])
        for stage in ("intake", "dedup", "organize", "sensitive", "convert"):
            extra = []
            if stage == "convert":
                # the stub organize apply creates no DEST content; plant one
                # year folder so the convert adapter has roots to scan.
                ydir = os.path.join(dest, "2023")
                os.makedirs(ydir, exist_ok=True)
                with open(os.path.join(ydir, "stub.txt"), "w",
                          encoding="utf-8") as fh:
                    fh.write("stub\n")
            if stage == "sensitive":
                mock_path = os.path.join(self.tmp, "m.json")
                with open(mock_path, "w", encoding="utf-8") as fh:
                    fh.write("{}")
                extra = ["--mock", mock_path]
            r = subprocess.run(base + ["scan", "--state", state, stage]
                               + extra, stdout=subprocess.PIPE,
                               stderr=subprocess.PIPE, timeout=300, env=env)
            self.assertEqual(r.returncode, 0,
                             "scan %s: %s" % (stage, r.stderr.decode()[-500:]))
            dry = (["--disposition", "rename", "--tiers", "sensitive"]
                   if stage == "sensitive" else [])
            r = subprocess.run(base + ["dry-run", "--state", state, stage]
                               + dry,
                               stdout=subprocess.PIPE,
                               stderr=subprocess.PIPE, timeout=300, env=env)
            self.assertEqual(r.returncode, 0, "dry-run %s" % stage)
            tok = None
            for line in r.stdout.decode().splitlines():
                if line.startswith("CONFIRM TOKEN:"):
                    tok = line.split(":")[1].strip()
            self.assertTrue(tok, "dry-run %s printed a token" % stage)
            r = subprocess.run(base + ["apply", "--state", state, stage,
                                       "--confirm", tok],
                               stdout=subprocess.PIPE,
                               stderr=subprocess.PIPE, timeout=300, env=env)
            self.assertEqual(r.returncode, 0,
                             "apply %s: %s" % (stage, r.stderr.decode()[-500:]))
        with open(os.path.join(state, "log", "consolidate.log"),
                  encoding="utf-8") as fh:
            log = fh.read()
        self.assertNotIn("fetch_models", log)
        self.assertNotIn("Traceback", log)


class UndoGlobal(unittest.TestCase):
    """UNDO-GLOBAL #211: reverse undo from journals, SHA-bound, dry-run default.
    Portable (stdlib + stub skills only): runs on macOS, Linux and native
    Windows. Each test fails on the pre-fix code:
    - bare `undo --to STAGE` exited 2 instead of dry-running;
    - the token bound only sibling stdout, so a journal edited after the
      dry-run still applied with the old token.
    """

    STUB_VERSIONS = {
        "media-dedup": "1.0.0",
        "media-organize": "1.0.0",
        "media-sensitive": "1.0.0",
        "media-convert": "1.0.0",
    }
    STUB_SCRIPTS = {
        "media-dedup": ["scan.py", "apply.py", "undo.py"],
        "media-organize": ["scan.py", "apply.py", "undo.py", "recover_dates.py"],
        "media-sensitive": ["fetch_models.py", "scan.py", "apply.py", "undo.py"],
        "media-convert": ["scan.py", "apply.py", "undo.py"],
    }

    @classmethod
    def setUpClass(cls):
        cls.tmp = os.path.realpath(tempfile.mkdtemp(prefix="con_undo211_"))

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def _stub_skills(self, base):
        skills = os.path.join(base, "stub-skills")
        for skill, scripts in self.STUB_SCRIPTS.items():
            sdir = os.path.join(skills, skill, "scripts")
            os.makedirs(sdir, exist_ok=True)
            with open(os.path.join(skills, skill, "SKILL.md"), "w",
                      encoding="utf-8") as fh:
                fh.write("---\nname: %s\ndescription: stub\nmetadata:\n  version: \"%s\"\n---\n"
                         % (skill, self.STUB_VERSIONS[skill]))
            for script in scripts:
                with open(os.path.join(sdir, script), "w", encoding="utf-8") as fh:
                    if script == "undo.py":
                        fh.write("import sys\nprint('stub %s undo ok')\n" % skill)
                    else:
                        fh.write("print('stub %s %s ok')\n" % (skill, script))
        return skills

    def _undo_state(self, tag, stages=("dedup", "organize")):
        base = os.path.join(self.tmp, "undo211-%s-%d" % (tag, time.time_ns()))
        os.makedirs(base)
        skills = self._stub_skills(base)
        state_dir = os.path.join(base, "state")
        os.makedirs(state_dir)
        state = {
            "schema": 1, "tool": "media-consolidate", "version": "0.1.0",
            "stage_order": con.STAGE_ORDER,
            "created": "never", "updated": "never",
            "config": {"sources": [], "work": os.path.join(base, "work"),
                       "work_mode": "copy", "dest": os.path.join(base, "dest"),
                       "references": [], "tz": "America/Sao_Paulo",
                       "min_age_minutes": 0, "skills_dirs": [skills],
                       "stages_selected": list(stages)},
            "siblings": {}, "tool_versions": {},
            "stages": {s: {"status": "applied"} for s in stages},
        }
        for stage, sub in (("dedup", "02-dedup"), ("organize", "03-organize"),
                           ("convert", "06-convert"), ("sensitive", "04-sensitive")):
            pdir = os.path.join(state_dir, "plans", sub)
            os.makedirs(pdir, exist_ok=True)
            if stage in stages:
                with open(os.path.join(pdir, "journal.jsonl"), "w",
                          encoding="utf-8") as fh:
                    fh.write('{"op": "apply", "id": "%s-1"}\n' % stage)
        with open(os.path.join(state_dir, "consolidate.json"), "w",
                  encoding="utf-8") as fh:
            json.dump(state, fh, indent=2, sort_keys=True)
        return state_dir

    def _args(self, state_dir, to, dry_run=False, confirm=None):
        return argparse.Namespace(state=state_dir, to=to, dry_run=dry_run,
                                  confirm=confirm, quiet=True)

    def _pending(self, state_dir):
        with open(os.path.join(state_dir, "consolidate.json"),
                  encoding="utf-8") as fh:
            return json.load(fh).get("pending_undo") or {}

    def test_bare_undo_dry_runs_by_default(self):
        """No flags: prints the dry-run + token, stores journal SHAs, changes nothing."""
        state_dir = self._undo_state("bare")
        import io
        from contextlib import redirect_stdout
        buf = io.StringIO()
        with redirect_stdout(buf):
            con.cmd_undo(self._args(state_dir, "dedup"))
        out = buf.getvalue()
        self.assertIn("CONFIRM TOKEN:", out)
        self.assertIn("undo dry-run", out)
        pending = self._pending(state_dir)
        self.assertEqual(pending.get("to"), "dedup")
        self.assertTrue(pending.get("token"))
        # the token binds the journal bytes, not just sibling stdout
        self.assertEqual(set(pending.get("journals") or {}), {"dedup", "organize"})
        self.assertEqual(pending.get("targets"), ["organize", "dedup"])
        with open(os.path.join(state_dir, "consolidate.json"),
                  encoding="utf-8") as fh:
            st = json.load(fh)["stages"]
        self.assertEqual(st["dedup"]["status"], "applied")
        self.assertEqual(st["organize"]["status"], "applied")

    def test_changed_journal_invalidates_token(self):
        """A journal edit between dry-run and confirm -> exit 6, nothing undone."""
        state_dir = self._undo_state("sha")
        import io
        from contextlib import redirect_stdout
        with redirect_stdout(io.StringIO()):
            con.cmd_undo(self._args(state_dir, "dedup", dry_run=True))
        token = self._pending(state_dir)["token"]
        journal = os.path.join(state_dir, "plans", "02-dedup", "journal.jsonl")
        with open(journal, "a", encoding="utf-8") as fh:
            fh.write('{"op": "external-edit"}\n')
        with self.assertRaises(SystemExit) as ctx:
            con.cmd_undo(self._args(state_dir, "dedup", confirm=token))
        self.assertEqual(ctx.exception.code, 6)
        with open(os.path.join(state_dir, "consolidate.json"),
                  encoding="utf-8") as fh:
            st = json.load(fh)["stages"]
        self.assertEqual(st["dedup"]["status"], "applied")
        self.assertEqual(st["organize"]["status"], "applied")

    def test_missing_journal_refused_before_change(self):
        """A deleted journal fails the dry-run fast (exit 1), no traceback."""
        state_dir = self._undo_state("missing")
        os.remove(os.path.join(state_dir, "plans", "03-organize", "journal.jsonl"))
        import io
        from contextlib import redirect_stderr, redirect_stdout
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            with self.assertRaises(SystemExit) as ctx:
                con.cmd_undo(self._args(state_dir, "dedup", dry_run=True))
        self.assertEqual(ctx.exception.code, 1)
        self.assertIn("journal missing", err.getvalue())
        self.assertNotIn("Traceback", err.getvalue())


    def _script_dir(self, state_dir, skill):
        with open(os.path.join(state_dir, "consolidate.json"),
                  encoding="utf-8") as fh:
            skills = json.load(fh)["config"]["skills_dirs"][0]
        return os.path.join(skills, skill, "scripts")

    def _write_undo_failer(self, state_dir, skill, name, marker_name):
        sdir = self._script_dir(state_dir, skill)
        marker = os.path.join(sdir, marker_name)
        with open(marker, "w", encoding="utf-8") as fh:
            fh.write("fail\n")
        with open(os.path.join(sdir, name), "w", encoding="utf-8") as fh:
            fh.write(
                "import os, sys\n"
                "base = os.path.dirname(os.path.abspath(__file__))\n"
                "marker = os.path.join(base, %r)\n"
                "if '--dry-run' in sys.argv:\n"
                "    print('stub %s undo dry ok')\n"
                "    sys.exit(0)\n"
                "if os.path.exists(marker):\n"
                "    sys.stderr.write('stub %s undo refused\\n')\n"
                "    sys.exit(1)\n"
                "print('stub %s undo ok')\n" % (marker_name, skill, skill, skill))
        return marker

    def test_undo_failure_stays_in_reverse_order(self):
        """#477: a failed undo keeps the stage applied and blocks broader undo."""
        state_dir = self._undo_state("undo-fail", stages=("organize", "convert"))
        marker = self._write_undo_failer(state_dir, "media-convert",
                                         "undo.py", "fail.marker")
        import io
        from contextlib import redirect_stdout, redirect_stderr
        buf = io.StringIO()
        with redirect_stdout(buf):
            con.cmd_undo(self._args(state_dir, "organize", dry_run=True))
        token = self._pending(state_dir)["token"]
        with redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit) as ctx:
                con.cmd_undo(self._args(state_dir, "organize", confirm=token))
        self.assertEqual(ctx.exception.code, 3)
        with open(os.path.join(state_dir, "consolidate.json"),
                  encoding="utf-8") as fh:
            st = json.load(fh)["stages"]
        self.assertEqual(st["convert"]["status"], "applied",
                         "a failed undo must keep the stage applied, not failed")
        self.assertEqual(st["convert"]["undo"]["exit"], 1)
        self.assertEqual(st["organize"]["status"], "applied")
        # broader undo is refused while the failed stage is still applied
        with redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit) as ctx:
                with redirect_stdout(io.StringIO()):
                    con.cmd_undo(self._args(state_dir, "organize", dry_run=True))
        self.assertNotEqual(ctx.exception.code, 0)
        # narrower retry targets convert first
        buf = io.StringIO()
        with redirect_stdout(buf):
            con.cmd_undo(self._args(state_dir, "convert", dry_run=True))
        self.assertIn("convert undo dry-run", buf.getvalue())
        token_c = self._pending(state_dir)["token"]
        with redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit) as ctx:
                con.cmd_undo(self._args(state_dir, "convert", confirm=token_c))
        self.assertEqual(ctx.exception.code, 3)
        os.remove(marker)
        buf = io.StringIO()
        with redirect_stdout(buf):
            con.cmd_undo(self._args(state_dir, "convert", dry_run=True))
        token_c = self._pending(state_dir)["token"]
        with redirect_stdout(io.StringIO()):
            con.cmd_undo(self._args(state_dir, "convert", confirm=token_c))
        with open(os.path.join(state_dir, "consolidate.json"),
                  encoding="utf-8") as fh:
            st = json.load(fh)["stages"]
        self.assertEqual(st["convert"]["status"], "undone")
        # once convert is undone, undo --to organize lists only organize
        buf = io.StringIO()
        with redirect_stdout(buf):
            con.cmd_undo(self._args(state_dir, "organize", dry_run=True))
        out = buf.getvalue()
        self.assertIn("organize undo dry-run", out)
        self.assertNotIn("convert undo dry-run", out)
        token_o = self._pending(state_dir)["token"]
        with redirect_stdout(io.StringIO()):
            con.cmd_undo(self._args(state_dir, "organize", confirm=token_o))
        with open(os.path.join(state_dir, "consolidate.json"),
                  encoding="utf-8") as fh:
            st = json.load(fh)["stages"]
        self.assertEqual(st["organize"]["status"], "undone")

    def test_undo_failure_mid_chain_social_stamp(self):
        """#477: social-stamp undo failing after convert/sensitive are undone."""
        state_dir = self._undo_state(
            "undo-fail-social",
            stages=("dedup", "organize", "sensitive", "convert"))
        social_dir = os.path.join(state_dir, "plans", "02-dedup", "social")
        os.makedirs(social_dir, exist_ok=True)
        with open(os.path.join(social_dir, "journal.jsonl"), "w",
                  encoding="utf-8") as fh:
            fh.write('{"action": "apply", "src": "a", "dst": "b"}\n')
        marker = self._write_undo_failer(
            state_dir, "media-dedup", "social_undo.py", "social.fail")
        import io
        from contextlib import redirect_stdout, redirect_stderr
        with redirect_stdout(io.StringIO()):
            con.cmd_undo(self._args(state_dir, "dedup", dry_run=True))
        token = self._pending(state_dir)["token"]
        with redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit) as ctx:
                con.cmd_undo(self._args(state_dir, "dedup", confirm=token))
        self.assertEqual(ctx.exception.code, 3)
        with open(os.path.join(state_dir, "consolidate.json"),
                  encoding="utf-8") as fh:
            st = json.load(fh)["stages"]
        self.assertEqual(st["convert"]["status"], "undone")
        self.assertEqual(st["sensitive"]["status"], "undone")
        self.assertEqual(st["organize"]["status"], "undone")
        self.assertEqual(st["dedup"]["status"], "applied",
                         "a failed dedup social undo must keep dedup applied")
        self.assertEqual(st["dedup"]["undo"]["exit"], 1)
        # retry dedup: only dedup remains applied
        os.remove(marker)
        buf = io.StringIO()
        with redirect_stdout(buf):
            con.cmd_undo(self._args(state_dir, "dedup", dry_run=True))
        out = buf.getvalue()
        self.assertIn("dedup (social-stamp) undo dry-run", out)
        self.assertIn("dedup undo dry-run", out)
        for other in ("convert undo dry-run", "sensitive undo dry-run",
                      "organize undo dry-run"):
            self.assertNotIn(other, out)
        token2 = self._pending(state_dir)["token"]
        with redirect_stdout(io.StringIO()):
            con.cmd_undo(self._args(state_dir, "dedup", confirm=token2))
        with open(os.path.join(state_dir, "consolidate.json"),
                  encoding="utf-8") as fh:
            st = json.load(fh)["stages"]
        self.assertEqual(st["dedup"]["status"], "undone")


class SpacePlanNative(unittest.TestCase):
    """SPACE-PLAN #207: the plan.json forecast is stdlib-only (macOS + Windows).

    No exiftool/ffmpeg, no POSIX-only calls: paths with spaces and native
    separators forecast the same on every OS.
    """

    @classmethod
    def setUpClass(cls):
        cls.tmp = os.path.realpath(tempfile.mkdtemp(prefix="spaceplan_native_"))

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def _organize_plan(self, name="foto 1.jpg", size=2048):
        srcdir = os.path.join(self.tmp, "origens com espaco")
        dstdir = os.path.join(self.tmp, "destino com espaco")
        os.makedirs(srcdir, exist_ok=True)
        os.makedirs(dstdir, exist_ok=True)
        src = os.path.join(srcdir, name)
        with open(src, "wb") as fh:
            fh.write(b"q" * size)
        plan = {"schema": 1, "tool": "media-organize", "dest": dstdir,
                "operations": [{"group": src, "role": "main", "src": src,
                                "dst": os.path.join(dstdir, name),
                                "size": size, "mtime": 0}]}
        path = os.path.join(self.tmp, "plan.json")
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(plan, fh)
        return path, name

    def test_copy_ok_without_filenames(self):
        path, name = self._organize_plan()
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = spmod.main([path, "--mode", "copy"])
        self.assertEqual(rc, 0)
        out = buf.getvalue()
        self.assertIn("OK", out)
        self.assertIn("GiB", out)
        self.assertNotIn(name, out)

    def test_short_exit_7(self):
        path, _ = self._organize_plan()
        buf = io.StringIO()
        with mock.patch.dict(os.environ, {"SPACE_PLAN_TEST_FREE": "1"}):
            with redirect_stdout(buf):
                rc = spmod.main([path, "--mode", "copy"])
        self.assertEqual(rc, 7)
        self.assertIn("SHORT", buf.getvalue())

    def test_unknown_plan_exit_2(self):
        bad = os.path.join(self.tmp, "bad.json")
        with open(bad, "w", encoding="utf-8") as fh:
            json.dump({"nope": True}, fh)
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = spmod.main([bad])
        self.assertEqual(rc, 2)


if __name__ == "__main__":
    unittest.main(verbosity=2)
