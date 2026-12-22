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
    with open(os.path.join(d, "requirements.tsv"), "w", encoding="utf-8", newline="\n") as fh:
        fh.write(HEADER)
        for name, level, check, purpose, pk, url, note in rows:
            fh.write("\t".join([name, level, check, purpose] + pk + [url, note]) + "\n")
    return os.path.join(d, "check_prereqs.sh")


def run(script, args, env_extra=None, path=None, stdin=""):
    env = dict(os.environ)
    for var in ("DOCTOR_PM", "DOCTOR_DRYRUN", "DOCTOR_DISTRO", "DOCTOR_HAS_FUSION",
                "DOCTOR_PACMAN_JACK2", "DOCTOR_PACMAN_PIPEWIRE", "DOCTOR_UNAME",
                "DOCTOR_PERL_DIRS", "LOCALAPPDATA"):
        env.pop(var, None)
    if path is not None:
        env["PATH"] = path
    env.update(env_extra or {})
    # Invoke via cwd + ./basename: BASH_SOURCE then carries no drive letter
    # or backslashes, so the script's dirname()/HERE resolution works on
    # every shell (Git Bash on Windows mangles `C:\...` argv paths).
    script_dir, script_base = os.path.split(os.path.abspath(script))
    p = subprocess.run([BASH, "./" + script_base] + args, env=env, input=stdin,
                       capture_output=True, text=True, timeout=120, cwd=script_dir)
    return p.returncode, p.stdout, p.stderr


def tool_dir(tmp, names):
    """A PATH holding only `names` (so python3/rpm/zypper/... are absent).

    POSIX: symlinks. Windows: `#!/bin/sh` shims (`exec <real tool>`) with the
    execute bit set from inside MSYS. Symlinks/copies/hardlinks of PE binaries
    do not execute reliably from a restricted PATH under Git Bash (even
    `dirname` misbehaves, which blanked HERE and hid the fixture TSV), while
    shims reuse the mechanism tests/ci/windows.sh proves for python3.
    """
    d = os.path.join(tmp, "bin")
    os.makedirs(d, exist_ok=True)
    for n in names:
        src = shutil.which(n)
        if not src or os.path.exists(os.path.join(d, n)):
            continue
        if os.name == "nt":
            with open(os.path.join(d, n), "w", encoding="utf-8", newline="\n") as fh:
                fh.write('#!/bin/sh\n')
                fh.write('exec "%s" "$@"\n' % src.replace(os.sep, "/"))
        else:
            os.symlink(src, os.path.join(d, n))
    if os.name == "nt":
        # Native chmod only clears the readonly flag: the execute bit Git Bash
        # checks must come from chmod inside MSYS.
        subprocess.run([BASH, "-c", 'chmod +x "$1"/*', "_", d.replace(os.sep, "/")],
                       capture_output=True, timeout=60)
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


def check_missing_requirements(fail, tmp):
    """#461: the doctor must fail closed when requirements.tsv is missing or
    unreadable (fail-before read zero rows and exited 0 with 'required tools ok')."""
    base = os.path.join(tmp, "noreq")
    d = os.path.join(base, "scripts")
    os.makedirs(d)
    script = os.path.join(d, "check_prereqs.sh")
    shutil.copy(DOCTOR, script)
    env = {"DOCTOR_PM": "none", "DOCTOR_DRYRUN": "1"}
    for args in ([], ["--json"], ["--print-install"], ["--install", "--yes"]):
        label = " ".join(args) or "table"
        rc, out, err = run(script, args, env)
        if rc != 2:
            fail("doctor[missing tsv/%s]: expected exit 2, got rc=%s out=%r err=%r"
                 % (label, rc, out[:200], err[-300:]))
            continue
        if "requirements.tsv" not in err:
            fail("doctor[missing tsv/%s]: stderr must name requirements.tsv: %r"
                 % (label, err[-300:]))
        if "required tools ok" in out or '"required_ok":true' in out.replace(" ", ""):
            fail("doctor[missing tsv/%s]: stdout must not claim success: %r"
                 % (label, out[:200]))
    rc, out, err = run(script, ["--help"])
    if rc != 0 or "Amazon Linux is refused" not in out \
            or "missing/unreadable requirements.tsv" not in out:
        fail("doctor[missing tsv/--help]: help must print the whole header and exit 0: "
             "rc=%s out=%r err=%r" % (rc, out[-300:], err[-300:]))
    if os.name == "nt" or (hasattr(os, "geteuid") and os.geteuid() == 0):
        print("test_doctor: SKIP unreadable requirements.tsv (platform/root)")
        return
    script2 = make_fixture(os.path.join(tmp, "unreadable"))
    req = os.path.join(os.path.dirname(script2), "requirements.tsv")
    os.chmod(req, 0)
    try:
        for args in ([], ["--json"]):
            label = " ".join(args) or "table"
            rc, out, err = run(script2, args, env)
            if rc != 2 or "requirements.tsv" not in err \
                    or "required tools ok" in out \
                    or '"required_ok":true' in out.replace(" ", ""):
                fail("doctor[unreadable tsv/%s]: must exit 2 naming requirements.tsv: "
                     "rc=%s out=%r err=%r" % (label, rc, out[:200], err[-300:]))
    finally:
        os.chmod(req, 0o644)


def check_tz_requirements(fail):
    """#380/#417: every skill exposing --tz declares a tzdata row with a
    ZoneInfo capability check and per-distro package columns. The level is
    NOT forced to required: skills that do not need IANA zones on their
    default path must not block native Windows without tzdata (doctor reports
    required tools with no package via manual_steps instead). The python3 row
    must never depend on tzdata either (it made organize fail without it)."""
    files = sorted(glob.glob(os.path.join(ROOT, "plugins", "*", "skills", "*", "scripts", "requirements.tsv")))
    for req in files:
        sdir = os.path.dirname(req)
        uses_tz = False
        for py in glob.glob(os.path.join(sdir, "*.py")):
            if os.path.basename(py) == "medialib.py":
                continue
            try:
                with open(py, encoding="utf-8") as fh:
                    body = fh.read()
            except OSError:
                continue
            if '"--tz"' in body or "'--tz'" in body:
                uses_tz = True
                break
        if not uses_tz:
            continue
        rows = {}
        with open(req, encoding="utf-8") as fh:
            for line in fh:
                if not line.strip() or line.startswith("#"):
                    continue
                cols = line.rstrip("\n").split("\t")
                if len(cols) == 13:
                    rows[cols[0]] = cols
        skill = os.path.basename(os.path.dirname(sdir))
        row = rows.get("tzdata")
        if row is None:
            fail("doctor: %s uses --tz but requirements.tsv has no tzdata row" % skill)
            continue
        if row[1] not in ("required", "recommended", "optional"):
            fail("doctor: %s tzdata row level must be required/recommended/optional, got %r"
                 % (skill, row[1]))
        if "command -v" not in row[2] or "ZoneInfo" not in row[2] \
                or "America/Sao_Paulo" not in row[2]:
            fail("doctor: %s tzdata check lacks the ZoneInfo capability probe: %r"
                 % (skill, row[2]))
        for idx, pm in ((5, "apt"), (6, "dnf"), (7, "pacman"), (8, "zypper"), (9, "apk")):
            if row[idx] not in ("tzdata", "timezone"):
                fail("doctor: %s tzdata %s package is %r" % (skill, pm, row[idx]))
        py = rows.get("python3")
        if py is not None:
            if "zoneinfo" in py[2].lower():
                fail("doctor: %s python3 check must not depend on tzdata: %r" % (skill, py[2]))
            for idx, pm in ((5, "brew"), (6, "apt"), (7, "dnf"), (8, "pacman"),
                            (9, "zypper"), (10, "apk"), (11, "winget")):
                if re.search(r"\btzdata\b|\btimezone\b", py[idx]):
                    fail("doctor: %s python3 %s package must not pull tzdata: %r"
                         % (skill, pm, py[idx]))


def check_simulations(fail, tmp):
    script = make_fixture(tmp)
    tools = tool_dir(tmp, BASIC_TOOLS + ["bash"])
    rc, out, err = run(script, ["--print-install"], {"DOCTOR_PM": "brew"})
    if rc != 1 or "brew install" not in out:
        fail("doctor[fixture-sanity]: full-PATH run must show install lines: rc=%s out=%r err=%r"
             % (rc, out, err[-500:]))
        return
    for pm, prefix in PM_PREFIX.items():
        base_env = {"DOCTOR_PM": pm}
        if pm == "dnf":
            # the fixture host is rarely Fedora: pin the distro so the Fedora
            # assertions below are deterministic on every OS (EL/unknown have
            # their own cases further down).
            base_env["DOCTOR_DISTRO"] = "fedora "
        rc, out, err = run(script, ["--print-install"], base_env, path=tools)
        lines = [ln for ln in out.splitlines() if ln.strip()]
        install = [ln for ln in lines if re.search(prefix, ln)]
        if rc != 1 or not install:
            fail("doctor[%s]: --print-install rc=%s out=%r err=%r" % (pm, rc, out, err[-300:]))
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
        rc, out, err = run(script, ["--json"], dict(base_env), path=tools)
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
    rc, out, err = run(script, ["--print-install", "--all"], {"DOCTOR_PM": "apt"}, path=tools)
    if "mediainfo" not in out:
        fail("doctor[apt]: --print-install --all lacks optional mediainfo: out=%r err=%r" % (out, err[-300:]))
    rc, out, _ = run(script, ["--print-install"], {"DOCTOR_PM": "apt"}, path=tools)
    if "mediainfo" in out:
        fail("doctor[apt]: required-only plan must not contain optional mediainfo")
    # winget: one id per command, non-interactive (CI has no TTY for source agreements)
    rc, out, err = run(script, ["--print-install"], {"DOCTOR_PM": "winget"}, path=tools)
    if out.count("winget install -e --id") != 2 or "Gyan" in out and "ffmpeg" in out:
        fail("doctor[winget]: expected one winget command per package: out=%r err=%r" % (out, err[-300:]))
    for cmd in [ln for ln in out.splitlines() if "winget install" in ln]:
        for flag in ("--accept-source-agreements", "--accept-package-agreements"):
            if flag not in cmd:
                fail("doctor[winget]: %r lacks non-interactive %s" % (cmd, flag))


def check_dnf_distro(fail, tmp):
    """RPM Fusion step is picked by distro, not just pm (#241): Fedora gets the
    Fedora URL, RHEL clones the EL URL, anything else refuses with a manual step."""
    script = make_fixture(os.path.join(tmp, "distro"))
    tools = tool_dir(tmp, BASIC_TOOLS + ["bash"])

    def plan(distro, extra=None):
        env = {"DOCTOR_PM": "dnf", "DOCTOR_DISTRO": distro}
        env.update(extra or {})
        rc, out, err = run(script, ["--print-install"], env, path=tools)
        return rc, out, err

    rc, out, _ = plan("fedora ")
    if "rpmfusion-free-release-$(rpm -E %fedora)" not in out.replace("\\", "") \
            or "/free/fedora/" not in out or "/free/el/" in out:
        fail("doctor[dnf/fedora]: expected the Fedora RPM Fusion URL: %r" % out)
    for distro in ("rocky rhel centos fedora", "almalinux rhel centos fedora",
                   "centos rhel fedora", "rhel fedora"):
        rc, out, _ = plan(distro)
        if "/free/el/" not in out or "/free/fedora/" in out or "%rhel" not in out:
            fail("doctor[dnf/%s]: expected the EL RPM Fusion URL: %r" % (distro.split()[0], out))
    for distro in ("amzn ", "amzn centos rhel fedora", "amzn fedora"):
        # Amazon Linux (#297): ID_LIKE mimics centos/rhel/fedora but `rpm -E
        # %rhel` is empty there, so both the Fedora and the EL release URLs
        # 404 - the plan must refuse instead of prescribing either one.
        rc, out, _ = plan(distro)
        if "/free/el/" in out or "/free/fedora/" in out \
                or "rpmfusion-free-release-" in out:
            fail("doctor[dnf/%s]: Amazon Linux must not get a Fedora/EL RPM "
                 "Fusion URL: %r" % (distro.split()[0], out))
        if rc != 1 or "RPM Fusion" not in out:
            fail("doctor[dnf/%s]: Amazon Linux must refuse naming RPM Fusion: "
                 "rc=%s out=%r" % (distro.split()[0], rc, out))
    rc, out, err = plan("customos ")
    if rc != 1 or "RPM Fusion" not in out:
        fail("doctor[dnf/unknown]: expected refusal naming RPM Fusion: rc=%s out=%r err=%r"
             % (rc, out, err[-300:]))
    # --json mirrors the plan: EL in prerequisite_steps, unknown blocks the install
    rc, out, _ = run(script, ["--json"],
                     {"DOCTOR_PM": "dnf", "DOCTOR_DISTRO": "rocky rhel centos fedora"}, path=tools)
    try:
        data = json.loads(out)
    except ValueError as e:
        fail("doctor[dnf/el]: --json invalid (%s)" % e)
        return
    if not any("rpmfusion" in s and "/free/el/" in s for s in data.get("prerequisite_steps", [])):
        fail("doctor[dnf/el]: prerequisite_steps lacks the EL RPM Fusion step: %r"
             % data.get("prerequisite_steps"))
    if data.get("install_blocked"):
        fail("doctor[dnf/el]: install must not be blocked: %r" % data.get("install_blocked"))
    rc, out, _ = run(script, ["--json"],
                     {"DOCTOR_PM": "dnf", "DOCTOR_DISTRO": "customos "}, path=tools)
    try:
        data = json.loads(out)
    except ValueError as e:
        fail("doctor[dnf/unknown]: --json invalid (%s)" % e)
        return
    if not data.get("install_blocked") or "RPM Fusion" not in data.get("install_blocked", ""):
        fail("doctor[dnf/unknown]: install_blocked must name RPM Fusion: %r" % data)
    rc, out, _ = run(script, ["--json"],
                     {"DOCTOR_PM": "dnf", "DOCTOR_DISTRO": "amzn fedora"}, path=tools)
    try:
        amzn = json.loads(out)
    except ValueError as e:
        fail("doctor[dnf/amzn]: --json invalid (%s)" % e)
        return
    if not amzn.get("install_blocked") or "RPM Fusion" not in amzn.get("install_blocked", ""):
        fail("doctor[dnf/amzn]: install_blocked must name RPM Fusion: %r" % amzn)
    if any("rpmfusion" in s and ("/free/el/" in s or "/free/fedora/" in s)
           for s in amzn.get("prerequisite_steps", [])):
        fail("doctor[dnf/amzn]: prerequisite_steps must not prescribe a "
             "Fedora/EL URL: %r" % amzn.get("prerequisite_steps"))
    # RPM Fusion already installed: no prerequisite step at all
    rc, out, _ = plan("rocky rhel centos fedora", {"DOCTOR_HAS_FUSION": "1"})
    if "rpmfusion" in out.lower():
        fail("doctor[dnf/fusion-present]: no RPM Fusion step expected: %r" % out)


def check_jack_matrix(fail, tmp):
    """pacman jack branches for already-installed providers (#241, was: only the
    neither-installed branch was ever simulated)."""
    script = make_fixture(os.path.join(tmp, "jack"))
    tools = tool_dir(tmp, BASIC_TOOLS + ["bash"])

    def install_line(jack2, pipewire):
        env = {"DOCTOR_PM": "pacman",
               "DOCTOR_PACMAN_JACK2": jack2, "DOCTOR_PACMAN_PIPEWIRE": pipewire}
        rc, out, _ = run(script, ["--print-install"], env, path=tools)
        lines = [ln for ln in out.splitlines() if re.search(PM_PREFIX["pacman"], ln)]
        return rc, (lines[-1] if lines else "")

    rc, line = install_line("1", "0")  # jack2 kept
    if "jack2" not in line.split() or "pipewire-jack" in line.split():
        fail("doctor[pacman/jack2-only]: expected jack2 without pipewire-jack: %r" % line)
    rc, line = install_line("0", "1")  # pipewire already there: no extra provider
    if "jack2" in line.split() or "pipewire-jack" in line.split():
        fail("doctor[pacman/pipewire-only]: no jack provider must be appended: %r" % line)
    rc, line = install_line("1", "1")  # both: nothing to add
    if "jack2" in line.split() or "pipewire-jack" in line.split():
        fail("doctor[pacman/both]: no jack provider must be appended: %r" % line)


def check_bootstrap_static(fail):
    """tests/ci/bootstrap.sh must never partial-upgrade (#241: pacman -Sy without -u)."""
    path = os.path.join(ROOT, "tests", "ci", "bootstrap.sh")
    try:
        with open(path, encoding="utf-8") as fh:
            text = fh.read()
    except OSError as e:
        fail("doctor: cannot read tests/ci/bootstrap.sh: %s" % e)
        return
    for ln, line in enumerate(text.splitlines(), 1):
        code = line.split("#", 1)[0]
        if "pacman" not in code:
            continue
        for tok in code.split():
            if tok.startswith("--") or not tok.startswith("-"):
                continue
            flags = tok[1:]
            if "S" in flags and "y" in flags and "u" not in flags:
                fail("doctor: tests/ci/bootstrap.sh:%d partial upgrade (%s lacks -u): %s"
                     % (ln, tok, line.strip()))


def check_install_behaviour(fail, tmp):
    script = make_fixture(os.path.join(tmp, "inst"))
    tools = tool_dir(tmp, BASIC_TOOLS + ["bash"])
    # dnf: plan shows RPM Fusion step 1, install step 2; dry run executes nothing
    rc, out, err = run(script, ["--install", "--yes"],
                       {"DOCTOR_PM": "dnf", "DOCTOR_DISTRO": "fedora ", "DOCTOR_DRYRUN": "1"}, path=tools)
    if rc != 0 or "1. " not in out or "rpmfusion" not in out.split("2. ")[0] or "--allowerasing" not in out:
        fail("doctor[dnf]: --install plan must list RPM Fusion first: rc=%s out=%r err=%r" % (rc, out, err[-300:]))
    # dnf on an unknown distro: refuse instead of prescribing a 404 Fedora URL
    rc, out, err = run(script, ["--install", "--yes"],
                       {"DOCTOR_PM": "dnf", "DOCTOR_DISTRO": "customos ", "DOCTOR_DRYRUN": "1"}, path=tools)
    if rc != 1 or "REFUSING" not in out or "RPM Fusion" not in out or "dry-run" in out:
        fail("doctor[dnf/unknown]: --install must refuse: rc=%s out=%r err=%r" % (rc, out, err[-300:]))
    # zypper without Packman: refuse, install nothing
    rc, out, err = run(script, ["--install", "--yes"], {"DOCTOR_PM": "zypper", "DOCTOR_DRYRUN": "1"}, path=tools)
    if rc != 1 or "REFUSING" not in out or "Packman" not in out or "dry-run" in out:
        fail("doctor[zypper]: --install must refuse until Packman is present: rc=%s out=%r err=%r" % (rc, out, err[-300:]))
    # Homebrew missing: refuse, print the installer but never run it
    rc, out, err = run(script, ["--install", "--yes"], {"DOCTOR_PM": "brew-missing", "DOCTOR_DRYRUN": "1"}, path=tools)
    if rc != 1 or "REFUSING" not in out or "install.sh" not in out or "dry-run" in out:
        fail("doctor[brew-missing]: must print Homebrew installer and refuse: rc=%s out=%r err=%r" % (rc, out, err[-300:]))
    rc, out, err = run(script, ["--print-install"], {"DOCTOR_PM": "brew-missing"}, path=tools)
    if "Homebrew/install" not in out or "brew install" not in out:
        fail("doctor[brew-missing]: --print-install must show installer then brew install: out=%r err=%r" % (out, err[-300:]))
    # no --yes and no stdin answer: cancelled, nothing run
    rc, out, err = run(script, ["--install"], {"DOCTOR_PM": "apt"}, path=tools, stdin="")
    if rc != 1 or "cancelled" not in out:
        fail("doctor[apt]: --install without confirmation must cancel: rc=%s out=%r err=%r" % (rc, out, err[-300:]))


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


def fake_python(tmp, minor):
    """An executable that answers the doctor's version query like Python 3.<minor> (nothing is installed)."""
    d = os.path.join(tmp, "fakepy%d" % minor)
    os.makedirs(d, exist_ok=True)
    f = os.path.join(d, "python3.%d" % minor)
    with open(f, "w", newline="\n") as fh:  # LF even on Windows: the kernel parses #! lines
        fh.write("#!/bin/sh\necho 3.%d\n" % minor)
    os.chmod(f, 0o755)
    if os.name == "nt":
        # native chmod only clears the readonly flag: the execute ACE Git Bash
        # checks ([ -x ], shebang exec) must come from chmod inside MSYS.
        subprocess.run([BASH, "-c", 'chmod +x "$1"', "_", f.replace(os.sep, "/")],
                       capture_output=True, timeout=60)
    return f


def check_onnx_python(fail, tmp):
    """onnxruntime row: per-version wheel rule, compatible interpreters, venv recipe (all simulated)."""
    script = os.path.join(ROOT, "plugins", "media-sensitive", "skills", "media-sensitive", "scripts", "check_prereqs.sh")
    cache = os.path.join(tmp, "cache")
    # forward slashes: recipe strings (%q-quoted) stay identical on every OS
    fscache = cache.replace(os.sep, "/")
    fakes = {m: fake_python(tmp, m).replace(os.sep, "/") for m in (9, 10, 13, 15)}
    venv = os.path.join(cache, "media-sensitive", "venv")
    fvenv = fscache + "/media-sensitive/venv"

    def doctor(pyver, cands, args=("--json",)):
        env = {"DOCTOR_PYVER": pyver, "DOCTOR_PY_CANDIDATES": " ".join(cands), "XDG_CACHE_HOME": fscache,
               "DOCTOR_PM": "brew", "DOCTOR_UNAME": "Linux", "MEDIA_SENSITIVE_PYTHON": ""}
        rc, out, _ = run(script, list(args), env)
        return out

    def notes_of(out):
        return "\n".join(json.loads(out)["notes"])

    # (default version, candidates, expected interpreter, expected pin)
    cases = [
        ("3.9", [], "python3", "1.19.2"),
        ("3.10", [], "python3", "1.23.2"),
        ("3.15", [fakes[9], fakes[13]], fakes[13], "1.32.0"),     # no wheel: best compatible interpreter
        ("3.15", [fakes[9], fakes[15]], fakes[9], "1.19.2"),      # 3.15 candidate is not compatible
        ("3.15", [fakes[10]], fakes[10], "1.23.2"),
    ]
    for pyver, cands, py, pin in cases:
        out = doctor(pyver, cands)
        n = notes_of(out)
        want = "%s -m venv %s && %s/bin/pip install numpy onnxruntime==%s" % (py, fvenv, fvenv, pin)
        if want not in n:
            fail("onnx py%s %r: recipe %r missing in notes: %s" % (pyver, cands, want, n))
        if "3.11+: latest" in n:
            fail("onnx py%s: stale '3.11+: latest' hint" % pyver)
        if pyver == "3.15":
            if "no onnxruntime wheel" not in n or "compatible interpreters found" not in n:
                fail("onnx py3.15: wheel/compatible-interpreter hint missing: %s" % n)
            if fakes[15] in n.split("compatible interpreters found:")[1].split("\n")[0]:
                fail("onnx py3.15: incompatible interpreter listed as compatible")
        data = json.loads(out)
        if "MEDIA_SENSITIVE_PYTHON" not in n or want.replace("\\", "") not in data["install_all"]:
            fail("onnx py%s: install_all lacks the venv step or notes lack MEDIA_SENSITIVE_PYTHON" % pyver)
        if "venv" in data["install_required"]:
            fail("onnx py%s: venv must not be part of install_required" % pyver)
    # nothing compatible at all -> no recipe, explicit instruction
    out = doctor("3.15", [fakes[15]])
    n = notes_of(out)
    if "no compatible interpreter" not in n or "-m venv" in n or "-m venv" in json.loads(out)["install_all"]:
        fail("onnx py3.15 without alternatives: expected 'no compatible interpreter' and no recipe: %s" % n)
    # the venv step is a plan only: DRYRUN executes nothing and creates no venv
    rc, out, _ = run(script, ["--install", "--all"], {"DOCTOR_PYVER": "3.9", "DOCTOR_PM": "brew", "DOCTOR_DRYRUN": "1",
                                                     "XDG_CACHE_HOME": cache, "MEDIA_SENSITIVE_PYTHON": ""})
    if "-m venv" not in out or "dry-run: nothing executed" not in out or os.path.exists(venv):
        fail("onnx --install --all dry-run: venv step missing or something was created: %r" % out[-300:])


def check_windows_venv(fail, tmp):
    """Windows (DOCTOR_UNAME=MINGW*): the onnx venv recipe must use Scripts/, not bin/."""
    script = os.path.join(ROOT, "plugins", "media-sensitive", "skills", "media-sensitive", "scripts", "check_prereqs.sh")
    cache = os.path.join(tmp, "wincache")
    # forward slashes: recipe strings (%q-quoted) stay identical on every OS
    fscache = cache.replace(os.sep, "/")
    fakes = {m: fake_python(tmp, m).replace(os.sep, "/") for m in (9, 13)}
    fvenv = fscache + "/media-sensitive/venv"

    def notes_of(out):
        return "\n".join(json.loads(out)["notes"])

    env = {"DOCTOR_PYVER": "3.15", "DOCTOR_PY_CANDIDATES": " ".join([fakes[9], fakes[13]]),
           "XDG_CACHE_HOME": fscache, "DOCTOR_PM": "winget", "MEDIA_SENSITIVE_PYTHON": "",
           "DOCTOR_UNAME": "MINGW64_NT-10.0-26100"}
    rc, out, _ = run(script, ["--json"], env)
    n = notes_of(out)
    want = "%s -m venv %s && %s/Scripts/pip install numpy onnxruntime==1.32.0" % (fakes[13], fvenv, fvenv)
    if want not in n:
        fail("onnx windows: expected a Scripts/ venv recipe, got: %s" % n)
    if "/bin/pip install" in n or "/bin/python" in n:
        fail("onnx windows: venv recipe must not use bin/ on Windows: %s" % n)
    # POSIX control: the same inputs under a Linux uname keep bin/
    env2 = dict(env, DOCTOR_UNAME="Linux")
    n2 = notes_of(run(script, ["--json"], env2)[1])
    if "/bin/pip install" not in n2:
        fail("onnx posix: venv recipe must still use bin/: %s" % n2)


def cloned_skill_with_missing_tzdata(tmp, plugin):
    """Copy a real skill's doctor + requirements.tsv, with the tzdata check forced
    to fail (the native-Windows state: Python has no system IANA database)."""
    src = os.path.join(ROOT, "plugins", plugin, "skills", plugin, "scripts")
    d = os.path.join(tmp, plugin + "-tzmissing")
    os.makedirs(d, exist_ok=True)
    shutil.copy(os.path.join(src, "check_prereqs.sh"), os.path.join(d, "check_prereqs.sh"))
    out = []
    with open(os.path.join(src, "requirements.tsv"), encoding="utf-8") as fh:
        for line in fh.read().splitlines():
            if line.startswith("#") or not line.strip():
                out.append(line)
                continue
            cols = line.split("\t")
            if len(cols) == 13:
                if cols[0] == "tzdata":
                    cols[2] = "command -v zz-no-such-tzdata-417"
                elif cols[1] == "required":
                    # isolate tzdata: the repo-check job has no toolchain and
                    # this test is about the doctor's tzdata level/manual step
                    cols[2] = "command -v bash >/dev/null 2>&1"
                line = "\t".join(cols)
            out.append(line)
    with open(os.path.join(d, "requirements.tsv"), "w", encoding="utf-8", newline="\n") as fh:
        fh.write("\n".join(out) + "\n")
    return os.path.join(d, "check_prereqs.sh")


def check_tzdata_win_doctor(fail, tmp):
    """#417: native Windows without tzdata. A required row with no package for
    winget must produce actionable manual_steps (from note/url); convert and
    organize (tzdata recommended) must stay required_ok=true."""
    rows = [("tzdata", "required", "command -v zz-no-such-tzdata-417",
             "time zone database for IANA --tz names", ["-"] * 7,
             "https://example.invalid/tzdata",
             "Windows: pip install tzdata (win-setup.ps1 does it)")]
    script = make_fixture(os.path.join(tmp, "tzwin"), rows)
    tools = tool_dir(tmp, BASIC_TOOLS + ["bash"])
    rc, out, err = run(script, ["--json"], {"DOCTOR_PM": "winget"}, path=tools)
    try:
        data = json.loads(out)
    except ValueError as e:
        fail("doctor[winget/tzdata]: --json invalid (%s): %r" % (e, out[:200]))
        return
    if rc != 1 or data.get("required_ok") is not False:
        fail("doctor[winget/tzdata]: expected required_ok=false rc=1, got rc=%s %r" % (rc, data))
    steps = data.get("manual_steps")
    if not isinstance(steps, list) or not steps:
        fail("doctor[winget/tzdata]: missing required tool with no winget package must produce "
             "manual_steps: %r" % data)
    else:
        joined = "\n".join(steps)
        if "pip install tzdata" not in joined or "https://example.invalid/tzdata" not in joined:
            fail("doctor[winget/tzdata]: manual_steps must carry the row note/url: %r" % steps)
    rc, out, err = run(script, ["--print-install"], {"DOCTOR_PM": "winget"}, path=tools)
    if "pip install tzdata" not in out:
        fail("doctor[winget/tzdata]: --print-install must show the manual step: %r" % out)
    for plugin in ("media-convert", "media-organize"):
        script = cloned_skill_with_missing_tzdata(tmp, plugin)
        rc, out, err = run(script, ["--json"],
                           {"DOCTOR_PM": "winget", "DOCTOR_UNAME": "MINGW64_NT-10.0-26100"})
        try:
            data = json.loads(out)
        except ValueError as e:
            fail("doctor[%s]: --json invalid (%s): %r" % (plugin, e, out[:200]))
            continue
        if data.get("required_ok") is not True:
            missing = [t.get("name") for t in data.get("tools", [])
                       if t.get("level") == "required" and t.get("status") == "missing"]
            fail("doctor[%s]: required_ok must stay true without tzdata on Windows/winget "
                 "(missing required: %r)" % (plugin, missing))
        tz = [t for t in data.get("tools", []) if t.get("name") == "tzdata"]
        if not tz or tz[0].get("level") != "recommended" or tz[0].get("status") != "missing":
            fail("doctor[%s]: tzdata must be a missing recommended row: %r" % (plugin, tz))
    # #380/#382 stay fixed: required tzdata rows still install on alpine.
    for plugin in ("media-sensitive", "media-consolidate"):
        script = cloned_skill_with_missing_tzdata(tmp, plugin)
        rc, out, err = run(script, ["--json"], {"DOCTOR_PM": "apk"})
        try:
            data = json.loads(out)
        except ValueError as e:
            fail("doctor[%s/apk]: --json invalid (%s): %r" % (plugin, e, out[:200]))
            continue
        plan = data.get("install_required", "")
        if data.get("required_ok") is not False or not re.search(r"apk add .*\btzdata\b", plan):
            fail("doctor[%s/apk]: required tzdata must still be installed via apk: required_ok=%r "
                 "install_required=%r" % (plugin, data.get("required_ok"), plan))


def check_required_has_action(fail, tmp):
    """#417: required_ok=false must never come with both install_required and
    manual_steps empty (a dead end for the agent)."""
    rows = [("zz-nopkg", "required", "command -v zz-no-such-nopkg-417",
             "no package for any manager", ["-"] * 7,
             "https://example.invalid/nopkg", "manual: install zz-nopkg yourself")]
    script = make_fixture(os.path.join(tmp, "action"), rows)
    tools = tool_dir(tmp, BASIC_TOOLS + ["bash"])
    for pm in ("brew", "brew-missing", "apt", "dnf", "pacman", "zypper", "apk", "winget", "none"):
        env = {"DOCTOR_PM": pm}
        if pm == "dnf":
            env["DOCTOR_DISTRO"] = "fedora "
        rc, out, err = run(script, ["--json"], env, path=tools)
        try:
            data = json.loads(out)
        except ValueError as e:
            fail("doctor[%s]: --json invalid (%s): %r" % (pm, e, out[:200]))
            continue
        if data.get("required_ok") is not False:
            fail("doctor[%s]: expected required_ok=false for the missing required row: %r" % (pm, data))
            continue
        if not data.get("install_required") and not data.get("manual_steps"):
            fail("doctor[%s]: required_ok=false with empty install_required and manual_steps: %r"
                 % (pm, data))


def check_hw_note_cr(fail, tmp):
    """#417: Windows ffmpeg CRLF output must not leak a raw \\r into the
    sensitive doctor 'hw decode methods visible to ffmpeg' note."""
    script = os.path.join(ROOT, "plugins", "media-sensitive", "skills", "media-sensitive",
                          "scripts", "check_prereqs.sh")
    base = os.path.join(tmp, "hwcrlf")
    tools = tool_dir(base, BASIC_TOOLS + ["bash", "tail"])
    fake = os.path.join(tools, "ffmpeg")
    with open(fake, "w", encoding="utf-8", newline="\n") as fh:
        fh.write("#!/bin/sh\n"
                 "case \" $* \" in\n"
                 "  *\" -hwaccels \"*) printf 'Hardware acceleration methods:\\r\\ncuda\\r\\nd3d11va\\r\\n' ;;\n"
                 "  *) printf 'ffmpeg version 7.0\\r\\n' ;;\n"
                 "esac\n")
    os.chmod(fake, 0o755)
    if os.name == "nt":
        subprocess.run([BASH, "-c", 'chmod +x "$1"', "_", fake.replace(os.sep, "/")],
                       capture_output=True, timeout=60)
    rc, out, err = run(script, ["--json"],
                       {"DOCTOR_PM": "winget", "DOCTOR_UNAME": "MINGW64_NT-10.0-26100"},
                       path=tools)
    try:
        data = json.loads(out)
    except ValueError as e:
        fail("sensitive hw note: --json invalid (%s): %r" % (e, out[:200]))
        return
    notes = data.get("notes", [])
    hw = [n for n in notes if n.startswith("hw decode methods visible to ffmpeg")]
    if not hw:
        fail("sensitive hw note: missing with fake ffmpeg: notes=%r" % notes)
        return
    if any("\r" in n for n in notes) or "\\r" in out:
        fail("sensitive hw note: raw CR from ffmpeg output leaked into JSON: %r" % hw)
    if "cuda" not in hw[0] or "d3d11va" not in hw[0]:
        fail("sensitive hw note: methods missing: %r" % hw[0])


def check_find_rect_probe(fail, tmp):
    """#542: doctor checks ffmpeg find_rect (GPL-only filter) with a probe."""
    rows = [("ffmpeg-find_rect", "recommended",
             "command -v ffmpeg >/dev/null 2>&1 && probe_find_rect",
             "social wordmark search", ["ffmpeg"] * 7,
             "https://example.invalid/ffmpeg", "never required; falls back")]
    script = make_fixture(os.path.join(tmp, "findrect"), rows)
    tools = tool_dir(tmp, BASIC_TOOLS + ["bash"])
    fake = os.path.join(tools, "ffmpeg")
    try:
        for present in (True, False):
            line = (" ... find_rect         V->V       Find a user specified object."
                    if present else
                    " ... scale              V->V       Scale the input video.")
            with open(fake, "w", encoding="utf-8", newline="\n") as fh:
                fh.write("#!/bin/sh\n"
                         "if [ \"$1\" = \"-hide_banner\" ] && [ \"$2\" = \"-filters\" ]; then\n"
                         "  echo \"%s\"\n"
                         "  exit 0\n"
                         "fi\n"
                         "echo \"ffmpeg version fake\"\n"
                         "exit 0\n" % line)
            if os.name == "nt":
                subprocess.run([BASH, "-c", 'chmod +x "$1"', "_",
                                fake.replace(os.sep, "/")],
                               capture_output=True, timeout=60)
            else:
                os.chmod(fake, 0o755)
            rc, out, _ = run(script, ["--json"], {"DOCTOR_PM": "none"}, path=tools)
            try:
                data = json.loads(out)
            except ValueError as exc:
                fail("doctor[find_rect %s]: --json invalid (%s): %r"
                     % (present, exc, out[:200]))
                continue
            row = next((t for t in data.get("tools", [])
                        if t.get("name") == "ffmpeg-find_rect"), {})
            want = "ok" if present else "missing"
            if row.get("status") != want:
                fail("doctor[find_rect present=%s]: expected status %s, got %r "
                     "(rc=%s)" % (present, want, row, rc))
    finally:
        try:
            os.unlink(fake)
        except OSError:
            pass


def _stub_tool(path, body):
    """Executable sh script stub (chmod via MSYS on Windows so Git Bash sees +x)."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write("#!/bin/sh\n" + body + "\n")
    os.chmod(path, 0o755)
    if os.name == "nt":
        subprocess.run([BASH, "-c", 'chmod +x "$1"', "_", path.replace(os.sep, "/")],
                       capture_output=True, timeout=60)


def check_windows_winget_path(fail, tmp):
    """#570: Git Bash right after `winget install` must see ffmpeg/ffprobe/exiftool.

    winget writes PATH to the registry (never the running shell) and WinGet\\Links
    has no ffmpeg/exiftool alias; the shared doctor must append the winget
    package/portable dirs and the User+Machine registry PATH, export PATH to its
    probes, and print the exact `export PATH=...` line. Linux/macOS unchanged.
    """
    rows = [
        ("ffmpeg", "required", "command -v ffmpeg >/dev/null 2>&1 && ffmpeg -version",
         "video", ["ffmpeg"] * 7, "https://example.invalid/ff", "-"),
        ("ffprobe", "required", "command -v ffprobe >/dev/null 2>&1 && ffprobe -version",
         "probe", ["ffmpeg"] * 7, "https://example.invalid/ff", "-"),
        ("exiftool", "required", "command -v exiftool >/dev/null 2>&1 && exiftool -ver",
         "exif", ["exiftool"] * 7, "https://example.invalid/ex", "-"),
    ]
    base = os.path.join(tmp, "winpath")
    script = make_fixture(base, rows)
    tools = tool_dir(base, BASIC_TOOLS + ["bash"])
    lad = os.path.join(base, "localappdata")
    lad_env = lad.replace(os.sep, "/")
    ffbin = os.path.join(lad, "Microsoft", "WinGet", "Packages",
                         "Gyan.FFmpeg_Microsoft.Winget.Source_8wekyb3d8bbwe",
                         "ffmpeg-9.1-full_build", "bin")
    exdir = os.path.join(lad, "Programs", "ExifTool")
    links = os.path.join(lad, "Microsoft", "WinGet", "Links")
    _stub_tool(os.path.join(ffbin, "ffmpeg"), "echo 'ffmpeg version 9.1-full_build'")
    _stub_tool(os.path.join(ffbin, "ffprobe"), "echo 'ffprobe version 9.1-full_build'")
    _stub_tool(os.path.join(exdir, "exiftool"), "echo '13.69'")
    _stub_tool(os.path.join(links, "ffmpeg"), "echo 'ffmpeg version 9.1-full_build'")
    _stub_tool(os.path.join(links, "ffprobe"), "echo 'ffprobe version 9.1-full_build'")
    _stub_tool(os.path.join(links, "exiftool"), "echo '13.69'")

    def run_json(env, path=tools):
        rc, out, err = run(script, ["--json"], env, path=path)
        try:
            return rc, json.loads(out), err
        except ValueError as e:
            fail("doctor[winpath]: --json invalid (%s): %r" % (e, out[:200]))
            return rc, None, err

    # 1) winget package dir + Programs\ExifTool (fake LOCALAPPDATA, MINGW hook)
    rc, data, err = run_json({"DOCTOR_PM": "winget", "DOCTOR_UNAME": "MINGW64_NT-10.0",
                              "LOCALAPPDATA": lad_env})
    if data is None:
        return
    statuses = {t["name"]: t["status"] for t in data["tools"]}
    if rc != 0 or data.get("required_ok") is not True \
            or any(statuses.get(n) != "ok" for n in ("ffmpeg", "ffprobe", "exiftool")):
        fail("doctor[winpath]: winget dirs must make tools ok on MINGW (rc=%s %r err=%r)"
             % (rc, statuses, err[-300:]))
    notes = "\n".join(data.get("notes", []))
    def posix_expected(p):
        q = p.replace(os.sep, "/")
        if len(q) > 1 and q[1] == ":" and q[0].isalpha():
            q = "/" + q[0].lower() + q[2:]
        return q
    if "export PATH=" not in notes or posix_expected(ffbin) not in notes \
            or posix_expected(exdir) not in notes:
        fail("doctor[winpath]: notes must print the export PATH line with the added dirs: %r"
             % notes)

    # 2) WinGet\Links dir alone is enough
    only = os.path.join(base, "only-links")
    _stub_tool(os.path.join(only, "Microsoft", "WinGet", "Links", "ffmpeg"),
               "echo 'ffmpeg version 9.1-full_build'")
    _stub_tool(os.path.join(only, "Microsoft", "WinGet", "Links", "ffprobe"),
               "echo 'ffprobe version 9.1-full_build'")
    _stub_tool(os.path.join(only, "Microsoft", "WinGet", "Links", "exiftool"),
               "echo '13.69'")
    rc, data, err = run_json({"DOCTOR_PM": "winget", "DOCTOR_UNAME": "MINGW64_NT-10.0",
                              "LOCALAPPDATA": only.replace(os.sep, "/")})
    if data is None:
        return
    statuses = {t["name"]: t["status"] for t in data["tools"]}
    if rc != 0 or data.get("required_ok") is not True \
            or any(statuses.get(n) != "ok" for n in ("ffmpeg", "ffprobe", "exiftool")):
        fail("doctor[winpath/links]: WinGet/Links dir must be probed (rc=%s %r)" % (rc, statuses))

    # 3) User+Machine Path read once from the registry (fake powershell)
    regbin = os.path.join(base, "registry-bin")
    _stub_tool(os.path.join(regbin, "ffmpeg"), "echo 'ffmpeg version 9.1-full_build'")
    _stub_tool(os.path.join(regbin, "ffprobe"), "echo 'ffprobe version 9.1-full_build'")
    _stub_tool(os.path.join(regbin, "exiftool"), "echo '13.69'")
    tools_ps = tool_dir(os.path.join(base, "with-ps"), BASIC_TOOLS + ["bash"])
    _stub_tool(os.path.join(tools_ps, "powershell"),
               "printf '%%s\\n' '%s;%s'" % (regbin.replace(os.sep, "/"),
                                           "/nonexistent-winpath-entry"))
    rc, data, err = run_json({"DOCTOR_PM": "winget", "DOCTOR_UNAME": "MINGW64_NT-10.0"},
                             path=tools_ps)
    if data is None:
        return
    statuses = {t["name"]: t["status"] for t in data["tools"]}
    if rc != 0 or data.get("required_ok") is not True \
            or any(statuses.get(n) != "ok" for n in ("ffmpeg", "ffprobe", "exiftool")):
        fail("doctor[winpath/registry]: User/Machine Path must be merged (rc=%s %r err=%r)"
             % (rc, statuses, err[-300:]))

    # 4) Linux/macOS control: same fake LOCALAPPDATA must NOT be probed
    rc, data, err = run_json({"DOCTOR_PM": "winget", "DOCTOR_UNAME": "Linux",
                              "LOCALAPPDATA": lad_env})
    if data is None:
        return
    statuses = {t["name"]: t["status"] for t in data["tools"]}
    if rc != 1 or data.get("required_ok") is not False \
            or any(statuses.get(n) != "missing" for n in ("ffmpeg", "ffprobe", "exiftool")):
        fail("doctor[winpath/linux]: non-Windows must keep PATH untouched (rc=%s %r)"
             % (rc, statuses))
    if any("export PATH=" in n for n in data.get("notes", [])):
        fail("doctor[winpath/linux]: non-Windows must not emit the Windows PATH note")


def check_arch_perl_path(fail, tmp):
    """#584: Arch perl dirs are Linux-only and must not shadow the winpath stubs.

    On archlinux:latest /usr/bin/vendor_perl holds the real exiftool; appending
    it unconditionally put it ahead of the synthetic winpath stub, so the
    DOCTOR_UNAME=MINGW64 winpath tests reported exiftool missing. Guard the
    block with os=Linux; DOCTOR_PERL_DIRS simulates the Arch dirs without root:
    MINGW64 and Darwin ignore them, Linux still appends them.
    """
    rows = [
        ("exiftool", "required", "command -v exiftool >/dev/null 2>&1 && exiftool -ver",
         "exif", ["exiftool"] * 7, "https://example.invalid/ex", "-"),
    ]
    base = os.path.join(tmp, "archperl")
    script = make_fixture(base, rows)
    tools = tool_dir(base, BASIC_TOOLS + ["bash"])
    shadow = os.path.join(base, "vendor_perl")
    _stub_tool(os.path.join(shadow, "exiftool"),
               "echo 'SHADOW-PERL-EXIFTOOL' >&2; exit 1")
    good = os.path.join(base, "site_perl")
    _stub_tool(os.path.join(good, "exiftool"), "echo '13.68'")
    lad = os.path.join(base, "localappdata")
    _stub_tool(os.path.join(lad, "Programs", "ExifTool", "exiftool"), "echo '13.69'")

    def to_posix(p):
        # MSYS PATH entries cannot carry a drive-letter colon (see win_to_posix).
        q = p.replace(os.sep, "/")
        if os.name == "nt" and len(q) > 1 and q[1] == ":" and q[0].isalpha():
            q = "/" + q[0].lower() + q[2:]
        return q

    def run_json(env):
        rc, out, err = run(script, ["--json"], env, path=tools)
        try:
            return rc, json.loads(out), err
        except ValueError as e:
            fail("doctor[archperl]: --json invalid (%s): %r" % (e, out[:200]))
            return rc, None, err

    def row_of(data):
        return next((t for t in data.get("tools", []) if t.get("name") == "exiftool"), {})

    # 1) MINGW64 + fake Arch perl dir + winpath stub appended after it: stub wins.
    rc, data, err = run_json({"DOCTOR_PM": "winget", "DOCTOR_UNAME": "MINGW64_NT-10.0",
                              "LOCALAPPDATA": lad.replace(os.sep, "/"),
                              "DOCTOR_PERL_DIRS": to_posix(shadow)})
    if data is None:
        return
    row = row_of(data)
    if rc != 0 or data.get("required_ok") is not True or row.get("status") != "ok" \
            or row.get("version") != "13.69":
        fail("doctor[archperl/mingw]: Linux perl dirs must not shadow the MINGW winpath stub "
             "(rc=%s %r err=%r)" % (rc, row, err[-300:]))

    # 2) Linux still appends the perl dirs (real Arch behavior unchanged).
    rc, data, err = run_json({"DOCTOR_PM": "pacman", "DOCTOR_UNAME": "Linux",
                              "DOCTOR_PERL_DIRS": to_posix(good + " "
                                                           + os.path.join(base, "core_perl"))})
    if data is None:
        return
    row = row_of(data)
    if rc != 0 or data.get("required_ok") is not True or row.get("status") != "ok" \
            or row.get("version") != "13.68":
        fail("doctor[archperl/linux]: Linux must still append the perl dirs (rc=%s %r err=%r)"
             % (rc, row, err[-300:]))

    # 3) Darwin (non-Linux) ignores the perl dirs.
    rc, data, err = run_json({"DOCTOR_PM": "brew", "DOCTOR_UNAME": "Darwin",
                              "DOCTOR_PERL_DIRS": to_posix(good)})
    if data is None:
        return
    row = row_of(data)
    if rc != 1 or data.get("required_ok") is not False or row.get("status") != "missing":
        fail("doctor[archperl/darwin]: non-Linux must ignore the perl dirs (rc=%s %r err=%r)"
             % (rc, row, err[-300:]))


def run_all():
    failures = []
    tmp = tempfile.mkdtemp(prefix="doctor-test-")
    try:
        check_tsv_static(failures.append)
        check_missing_requirements(failures.append, tmp)
        check_tz_requirements(failures.append)
        check_bootstrap_static(failures.append)
        check_simulations(failures.append, tmp)
        check_dnf_distro(failures.append, tmp)
        check_jack_matrix(failures.append, tmp)
        check_install_behaviour(failures.append, tmp)
        check_no_python(failures.append, tmp)
        check_real_skills(failures.append, tmp)
        check_onnx_python(failures.append, tmp)
        check_windows_venv(failures.append, tmp)
        check_tzdata_win_doctor(failures.append, tmp)
        check_required_has_action(failures.append, tmp)
        check_hw_note_cr(failures.append, tmp)
        check_find_rect_probe(failures.append, tmp)
        check_windows_winget_path(failures.append, tmp)
        check_arch_perl_path(failures.append, tmp)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    return failures


if __name__ == "__main__":
    fl = run_all()
    for m in fl:
        print("FAIL: " + m)
    print("test_doctor: %s" % ("%d failure(s)" % len(fl) if fl else "all checks passed"))
    sys.exit(1 if fl else 0)
