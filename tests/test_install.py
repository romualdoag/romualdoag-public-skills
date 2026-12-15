#!/usr/bin/env python3
"""Installer tests (install.sh). Called from tests/check_repo.py; also runnable alone:
    python3 -I tests/test_install.py        (exit 0 = pass)

Every run uses a temporary HOME (and temporary cwd / --dir); XDG_*/HERMES_HOME are unset or
pointed inside the temp tree. Nothing is ever installed into a real home folder.
Python 3.9+ standard library only.
"""
import glob
import os
import shutil
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
INSTALL = os.path.join(ROOT, "install.sh")
SKILLS = sorted(os.path.basename(os.path.dirname(p)) for p in
                glob.glob(os.path.join(ROOT, "plugins", "*", "skills", "*", "SKILL.md")))
BACKUP_REL = ".local/share/romualdoag-public-skills/backups"

# agent -> (user-level folder relative to HOME, project-level folder relative to cwd)
def _sh(p):
    """Native path -> Git-Bash spelling (/c/...) for argv/env of POSIX scripts.

    install.sh's norm() treats anything not starting with `/` as relative, so
    a native `C:\\...` --dir would land inside the cwd; the MSYS spelling keeps
    it absolute. Identity on POSIX.
    """
    fwd = p.replace(os.sep, "/")
    if len(fwd) >= 2 and fwd[1] == ":" and fwd[0].isalpha():
        return "/" + fwd[0].lower() + fwd[2:]
    return fwd


AGENTS = {
    "claude": (".claude/skills", ".claude/skills"),
    "codex": (".agents/skills", ".agents/skills"),
    "agents": (".agents/skills", ".agents/skills"),
    "opencode": (".config/opencode/skills", ".opencode/skills"),
    "hermes": (".hermes/skills", ".hermes/skills"),
    "gemini": (".gemini/skills", ".gemini/skills"),
}


def skill_files(base):
    """Relative paths of every SKILL.md below base (sorted, '/' separators)."""
    out = []
    for dp, _dn, fn in os.walk(base):
        if "SKILL.md" in fn:
            out.append(os.path.relpath(os.path.join(dp, "SKILL.md"), base).replace(os.sep, "/"))
    return sorted(out)


def expected(folder):
    return sorted(os.path.join(folder, s, "SKILL.md").replace(os.sep, "/") for s in SKILLS)


def all_entries(base):
    out = []
    for dp, dn, fn in os.walk(base):
        out += [os.path.join(dp, x) for x in fn + dn]
    return sorted(out)


class Env:
    def __init__(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp(prefix="install-test-"))
        self.home = os.path.join(self.tmp, "home")
        self.cwd = os.path.join(self.tmp, "proj")
        os.makedirs(self.home)
        os.makedirs(self.cwd)

    def run(self, *args, extra_env=None):
        # MSYS `ln -s` must create native symlinks (or fail loudly): the
        # default fallback can silently produce non-links. POSIX ignores MSYS.
        os.environ.setdefault("MSYS", "winsymlinks:nativestrict")
        # --dir values go to a POSIX script: pass the Git-Bash spelling so a
        # native `C:\...` path stays absolute (install.sh norm() treats any
        # non-`/` path as relative). Reads below still use the native path:
        # both spellings address the same directory.
        fixed = []
        want_path = False
        for a in args:
            if want_path:
                a = _sh(a)
                want_path = False
            if a == "--dir":
                want_path = True
            fixed.append(a)
        args = fixed
        env = {k: v for k, v in os.environ.items()
               if k not in ("XDG_CONFIG_HOME", "XDG_DATA_HOME", "HERMES_HOME")}
        env["HOME"] = self.home
        env.update(extra_env or {})
        # explicit bash path: a bare "bash" lets Windows resolve System32\bash.exe
        # (the WSL launcher) before PATH, running install.sh under the wrong shell.
        bash = shutil.which("bash") or "bash"
        p = subprocess.run([bash, INSTALL] + list(args), cwd=self.cwd, env=env,
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True)
        return p.returncode, p.stdout, p.stderr

    def backups(self):
        return skill_files(os.path.join(self.home, BACKUP_REL))

    def close(self):
        shutil.rmtree(self.tmp, ignore_errors=True)


def run_all():
    failures = []

    def check(cond, msg):
        if not cond:
            failures.append("install: " + msg)

    if not SKILLS:
        return ["install: no skills found"]

    # 1. user-level and project-level target of every agent; --dir is the ONLY target
    for agent, (user_rel, proj_rel) in sorted(AGENTS.items()):
        e = Env()
        try:
            rc, out, err = e.run("--agent", agent)
            check(rc == 0, "--agent %s exit %s: %s" % (agent, rc, err))
            check(skill_files(e.home) == expected(user_rel),
                  "--agent %s landed in %s, expected %s" % (agent, skill_files(e.home), user_rel))
            check(skill_files(e.cwd) == [], "--agent %s wrote into cwd" % agent)
        finally:
            e.close()
        e = Env()
        try:
            rc, out, err = e.run("--agent", agent, "--project")
            check(rc == 0, "--agent %s --project exit %s: %s" % (agent, rc, err))
            check(skill_files(e.cwd) == expected(proj_rel),
                  "--agent %s --project landed in %s" % (agent, skill_files(e.cwd)))
            check(skill_files(e.home) == [], "--agent %s --project wrote into HOME" % agent)
        finally:
            e.close()
        e = Env()
        try:
            d = os.path.join(e.tmp, "custom")
            rc, out, err = e.run("--agent", agent, "--dir", d)
            check(rc == 0, "--agent %s --dir exit %s: %s" % (agent, rc, err))
            check(skill_files(d) == sorted("%s/SKILL.md" % s for s in SKILLS),
                  "--agent %s --dir: wrong content in --dir: %s" % (agent, skill_files(d)))
            check(not os.listdir(e.home), "--agent %s --dir also wrote into HOME: %s"
                  % (agent, os.listdir(e.home)))
            check(skill_files(e.cwd) == [], "--agent %s --dir also wrote into cwd" % agent)
            e.run("--agent", agent, "--project", "--dir", d, "--force")
            check(skill_files(e.cwd) == [], "--agent %s --project --dir also wrote into the project" % agent)
            check([f for f in skill_files(e.home) if not f.startswith(BACKUP_REL)] == [],
                  "--agent %s --project --dir also wrote into HOME" % agent)
        finally:
            e.close()

    # 2. env overrides stay inside the temp tree; --dir alone; --agent all stays in HOME
    e = Env()
    try:
        cfg = os.path.join(e.tmp, "cfg")
        hh = os.path.join(e.tmp, "hh")
        e.run("--agent", "opencode", extra_env={"XDG_CONFIG_HOME": _sh(cfg)})
        e.run("--agent", "hermes", extra_env={"HERMES_HOME": _sh(hh)})
        check(skill_files(cfg) == expected("opencode/skills"), "XDG_CONFIG_HOME not honoured")
        check(skill_files(hh) == expected("skills"), "HERMES_HOME not honoured")
        check(skill_files(e.home) == [], "env overrides also wrote into HOME")
        d = os.path.join(e.tmp, "only")
        rc, _o, _e = e.run("--dir", d)
        check(rc == 0 and len(skill_files(d)) == len(SKILLS), "--dir alone failed")
        check(not os.listdir(e.home), "--dir alone wrote into HOME")
        rc, _o, err = e.run("--agent", "all", "--dry-run")
        check(rc == 0, "--agent all --dry-run failed: " + err)
        check(not os.listdir(e.home), "--agent all --dry-run wrote into HOME")
    finally:
        e.close()

    # 3. dry-run writes nothing, every output line is prefixed (install, force, uninstall)
    e = Env()
    try:
        d = os.path.join(e.tmp, "dry")
        rc, out, err = e.run("--agent", "claude", "--dry-run")
        check(rc == 0 and not os.listdir(e.home), "dry-run install wrote or failed")
        lines = [l for l in out.splitlines() if l.strip()]
        check(lines and all(l.lstrip().startswith("[dry-run]") for l in lines),
              "dry-run install lines without prefix: %s" % [l for l in lines if "[dry-run]" not in l])
        e.run("--dir", d)
        before = all_entries(d)
        for extra in (["--force"], ["--uninstall"], ["--force", "--link"]):
            rc, out, err = e.run("--dir", d, "--dry-run", *extra)
            check(rc == 0, "dry-run %s exit %s" % (extra, rc))
            lines = [l for l in out.splitlines() if l.strip()]
            check(any("removed" in l or "old copy" in l for l in lines),
                  "dry-run %s printed no removed/old copy line: %s" % (extra, out))
            for l in lines:
                check(l.lstrip().startswith("[dry-run]") or "[dry-run]" in l,
                      "dry-run %s line missing prefix: %s" % (extra, l))
            check(all_entries(d) == before, "dry-run %s changed the target" % extra)
            check(e.backups() == [], "dry-run %s created backups" % extra)
        check(not os.path.exists(os.path.join(e.home, BACKUP_REL)), "dry-run created the backup folder")
    finally:
        e.close()

    # 4. unknown --skill / --agent / option exit non-zero and write nothing
    e = Env()
    try:
        d = os.path.join(e.tmp, "x")
        for args in (["--skill", "nope"], ["--skill", "nope", "--dry-run"], ["--skill", "nope", "--uninstall"]):
            rc, out, err = e.run("--dir", d, *args)
            check(rc != 0, "unknown skill %s exit 0" % args)
            check(not os.path.exists(d), "unknown skill %s still wrote" % args)
        rc, _o, _e = e.run("--agent", "nope", "--dir", d)
        check(rc != 0, "unknown agent with --dir exit 0")
        rc, _o, _e = e.run("--bogus")
        check(rc != 0, "unknown option exit 0")
        rc, _o, _e = e.run("--dir", d, "--skill", SKILLS[0])
        check(rc == 0 and len(skill_files(d)) == 1, "--skill <valid> did not install exactly one skill")
    finally:
        e.close()

    # 5. --dir is normalized before de-duplication
    e = Env()
    try:
        d = os.path.join(e.tmp, "norm")
        os.makedirs(d)
        rc, out, err = e.run("--dir", d, "--dir", d + "/", "--dir", d + "/./", "--dir", d + "//sub/..")
        check(rc == 0 and "done: %d install(s)" % len(SKILLS) in out,
              "equivalent --dir spellings were not de-duplicated: " + out)
        check("exists" not in out, "equivalent --dir spellings collided: " + out)
        rc, _o, _e = e.run("--dir", "rel-dir")
        check(rc == 0 and len(skill_files(os.path.join(e.cwd, "rel-dir"))) == len(SKILLS),
              "relative --dir not resolved against cwd")
    finally:
        e.close()

    # 5b. --dir de-duplication is exact, not substring (#241): a target whose text
    #     is a space-prefix of another target is still a different target
    e = Env()
    try:
        a = os.path.join(e.tmp, "foo / bar")
        b = os.path.join(e.tmp, "foo")
        rc, out, err = e.run("--dir", a, "--dir", b, "--dry-run")
        check(rc == 0, "space-prefix --dir pair failed: " + (err[-500:] if err else out[-500:]))
        check("done: %d install(s)" % (2 * len(SKILLS)) in out,
              "substring de-dup dropped a --dir target (want %d installs): %s"
              % (2 * len(SKILLS), out[-500:]))
        check(skill_files(e.home) == [] and skill_files(e.cwd) == [],
              "space-prefix dry-run wrote outside --dir")
    finally:
        e.close()

    # 6. exists without --force; --uninstall moves to backup (outside the skills folder)
    e = Env()
    try:
        d = os.path.join(e.tmp, "bk")
        e.run("--dir", d)
        rc, out, _e = e.run("--dir", d)
        check(rc == 0 and out.count("exists") == len(SKILLS) and "done: 0 install" in out,
              "re-install without --force did not report 'exists'")
        rc, out, _e = e.run("--dir", d, "--uninstall")
        check(rc == 0 and skill_files(d) == [], "--uninstall left skills behind")
        check(len(e.backups()) == len(SKILLS), "--uninstall did not move skills to backup: %s" % e.backups())
        rc, out, _e = e.run("--dir", d, "--uninstall")
        check(rc == 0 and len(e.backups()) == len(SKILLS), "uninstall of nothing changed backups")
    finally:
        e.close()

    # 7. backup names never collide (same second, same folder, repeated --force/--uninstall,
    #    and two folders whose flattened names are identical)
    e = Env()
    try:
        d = os.path.join(e.tmp, "col")
        e.run("--dir", d)
        for _ in range(3):
            rc, _o, err = e.run("--dir", d, "--force")
            check(rc == 0, "--force failed: " + err)
        rc, _o, err = e.run("--dir", d, "--uninstall")
        check(rc == 0, "uninstall after force failed: " + err)
        check(len(e.backups()) == 4 * len(SKILLS),
              "backups collided/lost: %d != %d" % (len(e.backups()), 4 * len(SKILLS)))
        a, b = os.path.join(e.tmp, "a_b"), os.path.join(e.tmp, "a", "b")
        e.run("--dir", a, "--dir", b)
        rc, _o, err = e.run("--dir", a, "--dir", b, "--uninstall", "--skill", SKILLS[0])
        check(rc == 0 and len(e.backups()) == 4 * len(SKILLS) + 2,
              "flattened-name collision lost a backup: %d" % len(e.backups()))
        # symlink install, then replace it
        lk = os.path.join(e.tmp, "lnk")
        try:
            probe = os.path.join(e.tmp, "symlink-probe-target")
            open(probe, "w").write("x")
            os.symlink(probe, os.path.join(e.tmp, "symlink-probe-link"))
            os.unlink(os.path.join(e.tmp, "symlink-probe-link"))
            can_symlink = True
        except OSError:
            can_symlink = False
            print("SKIP --link checks (no symlink privilege here)")
        if not can_symlink:
            return failures
        rc, out, err = e.run("--dir", lk, "--link")
        got = {s: (os.path.islink(os.path.join(lk, s)),
                   os.path.isdir(os.path.join(lk, s)),
                   os.path.isfile(os.path.join(lk, s)))
               for s in SKILLS}
        check(all(v[0] for v in got.values()),
              "--link did not create symlinks: rc=%s err=%r entries=%r" % (rc, err[-500:], got))
        rc, _o, err = e.run("--dir", lk, "--force")
        check(rc == 0 and not any(os.path.islink(os.path.join(lk, s)) for s in SKILLS),
              "--force over symlinks failed")
    finally:
        e.close()

    return failures


if __name__ == "__main__":
    fails = run_all()
    for f in fails:
        print("FAIL: " + f)
    print("test_install: %d failure(s)" % len(fails) if fails else "test_install: all passed")
    sys.exit(1 if fails else 0)
