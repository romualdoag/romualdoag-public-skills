#!/usr/bin/env python3
"""Doctor tests (shared/check_prereqs.sh). Called from tests/check_repo.py; also runnable alone:
    python3 -I tests/test_doctor.py        (exit 0 = pass)

Everything is simulated: DOCTOR_PM selects a package manager, a synthetic requirements.tsv with
tools that cannot exist is used, and --install only ever runs with DOCTOR_DRYRUN=1 (or is refused
before executing anything). Nothing is installed.
Python 3.9+ standard library only.
"""
import glob
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DOCTOR = os.path.join(ROOT, "shared", "check_prereqs.sh")
BASH = shutil.which("bash") or "/bin/bash"

HEADER = "# name\tlevel\tcheck\tpurpose\tbrew\tapt\tdnf\tpacman\tzypper\tapk\twinget\turl\tnote\n"
SYN_ROWS = [
    # name, level, check, purpose, then 7 package columns, url, note
    ("zz-ffmpeg", "required", "command -v zz-no-such-bin-1", 'needs "quotes" and \\ backslash',
     ["ffmpeg"] * 7, "https://example.invalid/ff", 'note with "quotes", a \\ backslash and a\ttab'),
    ("zz-exif", "required", "command -v zz-no-such-bin-2", "exif",
     ["exiftool", "libimage-exiftool-perl", "perl-Image-ExifTool", "perl-image-exiftool",
      "exiftool", "exiftool", "OliverBetz.ExifTool"], "https://example.invalid/ex", "-"),
    ("zz-opt", "optional", "command -v zz-no-such-bin-3", "opt",
     ["mediainfo"] * 7, "https://example.invalid/mi", "-"),
]
PM_PREFIX = {
    "brew": r"^brew install ",
    "apt": r"^(sudo )?apt-get install -y ",
    "dnf": r"^(sudo )?dnf install -y ",
    "pacman": r"^(sudo )?pacman -S --needed --noconfirm ",
    "zypper": r"^(sudo )?zypper install -y ",
    "apk": r"^(sudo )?apk add ",
}


def make_fixture(tmp, rows=SYN_ROWS):
    d = os.path.join(tmp, "scripts")
    os.makedirs(d, exist_ok=True)
    shutil.copy(DOCTOR, os.path.join(d, "check_prereqs.sh"))
    with open(os.path.join(d, "requirements.tsv"), "w", encoding="utf-8") as fh:
        fh.write(HEADER)
        for name, level, check, purpose, pk, url, note in rows:
            fh.write("\t".join([name, level, check, purpose] + pk + [url, note]) + "\n")
    return os.path.join(d, "check_prereqs.sh")


def run(script, args, env_extra=None, path=None, stdin=""):
    env = dict(os.environ)
    env.pop("DOCTOR_PM", None)
    env.pop("DOCTOR_DRYRUN", None)
    if path is not None:
        env["PATH"] = path
    env.update(env_extra or {})
    p = subprocess.run([BASH, script] + args, env=env, input=stdin, capture_output=True, text=True, timeout=120)
    return p.returncode, p.stdout, p.stderr


def tool_dir(tmp, names):
    """A PATH holding only symlinks to `names` (so python3/rpm/zypper/... are absent)."""
    d = os.path.join(tmp, "bin")
    os.makedirs(d, exist_ok=True)
    for n in names:
        src = shutil.which(n)
        if src and not os.path.exists(os.path.join(d, n)):
            os.symlink(src, os.path.join(d, n))
    return d


BASIC_TOOLS = ["uname", "id", "tr", "awk", "sed", "head", "cut", "cat", "grep", "rm", "mktemp", "dirname", "printf"]


def check_tsv_static(fail):
    """Every check in every requirements.tsv starts with `command -v <bin>`."""
    files = sorted(glob.glob(os.path.join(ROOT, "plugins", "*", "skills", "*", "scripts", "requirements.tsv")))
    if not files:
        fail("doctor: no requirements.tsv found")
    for f in files:
        with open(f, encoding="utf-8") as fh:
            for ln, line in enumerate(fh, 1):
                if not line.strip() or line.startswith("#"):
                    continue
                cols = line.rstrip("\n").split("\t")
                if len(cols) != 13:
                    fail("doctor: %s:%d has %d columns (want 13)" % (os.path.relpath(f, ROOT), ln, len(cols)))
                    continue
                if not re.match(r"^command -v [A-Za-z0-9_.+-]+( |$)", cols[2]):
                    fail("doctor: %s:%d check for %s must start with `command -v <bin>`: %r"
                         % (os.path.relpath(f, ROOT), ln, cols[0], cols[2]))


def check_simulations(fail, tmp):
    script = make_fixture(tmp)
    tools = tool_dir(tmp, BASIC_TOOLS + ["bash"])
    for pm, prefix in PM_PREFIX.items():
        rc, out, err = run(script, ["--print-install"], {"DOCTOR_PM": pm}, path=tools)
        lines = [ln for ln in out.splitlines() if ln.strip()]
        install = [ln for ln in lines if re.search(prefix, ln)]
        if rc != 1 or not install:
            fail("doctor[%s]: --print-install rc=%s out=%r" % (pm, rc, out))
            continue
        if pm == "zypper":
            if not any("packman" in ln.lower() and "addrepo" in ln for ln in lines):
                fail("doctor[zypper]: Packman step missing from --print-install: %r" % out)
            if lines.index(next(l for l in lines if "addrepo" in l)) > lines.index(install[-1]):
                fail("doctor[zypper]: Packman step must come before the install command")
        if pm == "dnf":
            fusion = [i for i, ln in enumerate(lines) if "rpmfusion-free-release" in ln]
            inst = [i for i, ln in enumerate(lines) if re.search(r"dnf install -y --allowerasing .*\bffmpeg\b", ln)]
            if not fusion or not inst or fusion[0] > inst[0]:
                fail("doctor[dnf]: RPM Fusion step must come before ffmpeg install: %r" % out)
        else:
            if "ffmpeg" not in install[-1].split():
                fail("doctor[%s]: ffmpeg missing in %r" % (pm, install[-1]))
        if pm == "pacman" and not any(p in install[-1].split() for p in ("pipewire-jack", "jack2")):
            fail("doctor[pacman]: ffmpeg install must name a jack provider explicitly: %r" % install[-1])
        # --json: valid, notes is a list, same plan
        rc, out, err = run(script, ["--json"], {"DOCTOR_PM": pm}, path=tools)
        try:
            data = json.loads(out)
        except ValueError as e:
            fail("doctor[%s]: --json is not valid JSON (%s): %r" % (pm, e, out[:200]))
            continue
        if not isinstance(data.get("notes"), list) or len(data["notes"]) < 1:
            fail("doctor[%s]: notes must be a non-empty list: %r" % (pm, data.get("notes")))
        elif not any('"quotes"' in n and "\\" in n and "\t" in n for n in data["notes"]):
            fail("doctor[%s]: special characters in notes not preserved: %r" % (pm, data["notes"]))
        if data.get("package_manager") != pm or data.get("required_ok") is not False:
            fail("doctor[%s]: bad package_manager/required_ok in JSON" % pm)
        if not re.search(prefix, data.get("install_required", "")):
            fail("doctor[%s]: install_required %r" % (pm, data.get("install_required")))
        if pm == "dnf":
            if not any("rpmfusion" in s for s in data.get("prerequisite_steps", [])):
                fail("doctor[dnf]: prerequisite_steps lacks RPM Fusion")
        if pm == "zypper":
            if not data.get("install_blocked") or not data.get("manual_steps"):
                fail("doctor[zypper]: install_blocked/manual_steps must be set without Packman")
        elif data.get("install_blocked"):
            fail("doctor[%s]: unexpected install_blocked %r" % (pm, data["install_blocked"]))
        for key in ("prerequisite_steps", "manual_steps"):
            if not isinstance(data.get(key), list):
                fail("doctor[%s]: %s must be a list" % (pm, key))
    # --all adds optional packages
    rc, out, _ = run(script, ["--print-install", "--all"], {"DOCTOR_PM": "apt"}, path=tools)
    if "mediainfo" not in out:
        fail("doctor[apt]: --print-install --all lacks optional mediainfo: %r" % out)
    rc, out, _ = run(script, ["--print-install"], {"DOCTOR_PM": "apt"}, path=tools)
    if "mediainfo" in out:
        fail("doctor[apt]: required-only plan must not contain optional mediainfo")
    # winget: one id per command
    rc, out, _ = run(script, ["--print-install"], {"DOCTOR_PM": "winget"}, path=tools)
    if out.count("winget install -e --id") != 2 or "Gyan" in out and "ffmpeg" in out:
        fail("doctor[winget]: expected one winget command per package: %r" % out)


def check_install_behaviour(fail, tmp):
    script = make_fixture(os.path.join(tmp, "inst"))
    tools = tool_dir(tmp, BASIC_TOOLS + ["bash"])
    # dnf: plan shows RPM Fusion step 1, install step 2; dry run executes nothing
    rc, out, _ = run(script, ["--install", "--yes"], {"DOCTOR_PM": "dnf", "DOCTOR_DRYRUN": "1"}, path=tools)
    if rc != 0 or "1. " not in out or "rpmfusion" not in out.split("2. ")[0] or "--allowerasing" not in out:
        fail("doctor[dnf]: --install plan must list RPM Fusion first: rc=%s %r" % (rc, out))
    # zypper without Packman: refuse, install nothing
    rc, out, _ = run(script, ["--install", "--yes"], {"DOCTOR_PM": "zypper", "DOCTOR_DRYRUN": "1"}, path=tools)
    if rc != 1 or "REFUSING" not in out or "Packman" not in out or "dry-run" in out:
        fail("doctor[zypper]: --install must refuse until Packman is present: rc=%s %r" % (rc, out))
    # Homebrew missing: refuse, print the installer but never run it
    rc, out, _ = run(script, ["--install", "--yes"], {"DOCTOR_PM": "brew-missing", "DOCTOR_DRYRUN": "1"}, path=tools)
    if rc != 1 or "REFUSING" not in out or "install.sh" not in out or "dry-run" in out:
        fail("doctor[brew-missing]: must print Homebrew installer and refuse: rc=%s %r" % (rc, out))
    rc, out, _ = run(script, ["--print-install"], {"DOCTOR_PM": "brew-missing"}, path=tools)
    if "Homebrew/install" not in out or "brew install" not in out:
        fail("doctor[brew-missing]: --print-install must show installer then brew install: %r" % out)
    # no --yes and no stdin answer: cancelled, nothing run
    rc, out, _ = run(script, ["--install"], {"DOCTOR_PM": "apt"}, path=tools, stdin="")
    if rc != 1 or "cancelled" not in out:
        fail("doctor[apt]: --install without confirmation must cancel: rc=%s %r" % (rc, out))


def check_no_python(fail, tmp):
    """Valid JSON even without python3 on PATH (pure-bash escaping)."""
    script = make_fixture(os.path.join(tmp, "nopy"))
    tools = tool_dir(os.path.join(tmp, "nopy"), BASIC_TOOLS + ["bash"])
    if os.path.exists(os.path.join(tools, "python3")):
        fail("doctor: test setup error, python3 on the restricted PATH")
    rc, out, _ = run(script, ["--json"], {"DOCTOR_PM": "apt"}, path=tools)
    try:
        json.loads(out)
    except ValueError as e:
        fail("doctor: --json without python3 is not valid JSON (%s): %r" % (e, out[:200]))


def check_real_skills(fail, tmp):
    """Real requirements.tsv of each skill: JSON valid; heic-decode present; probe leaves no temp files."""
    for f in sorted(glob.glob(os.path.join(ROOT, "plugins", "*", "skills", "*", "scripts", "check_prereqs.sh"))):
        t = tempfile.mkdtemp(dir=tmp)
        rc, out, _ = run(f, ["--json"], {"TMPDIR": t})
        try:
            data = json.loads(out)
        except ValueError as e:
            fail("doctor: %s --json invalid (%s)" % (os.path.relpath(f, ROOT), e))
            continue
        if not isinstance(data["notes"], list):
            fail("doctor: %s notes is not a list" % os.path.relpath(f, ROOT))
        heic = [x for x in data["tools"] if x["name"] == "heic-decode"]
        if len(heic) != 1 or heic[0]["status"] not in ("ok", "missing", "unknown"):
            fail("doctor: %s lacks a valid heic-decode row" % os.path.relpath(f, ROOT))
        left = [n for n in os.listdir(t) if n.startswith("doctor-heic")]
        if left:
            fail("doctor: %s heic probe left temp files: %r" % (os.path.relpath(f, ROOT), left))


def run_all():
    failures = []
    tmp = tempfile.mkdtemp(prefix="doctor-test-")
    try:
        check_tsv_static(failures.append)
        check_simulations(failures.append, tmp)
        check_install_behaviour(failures.append, tmp)
        check_no_python(failures.append, tmp)
        check_real_skills(failures.append, tmp)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    return failures


if __name__ == "__main__":
    fl = run_all()
    for m in fl:
        print("FAIL: " + m)
    print("test_doctor: %s" % ("%d failure(s)" % len(fl) if fl else "all checks passed"))
    sys.exit(1 if fl else 0)
