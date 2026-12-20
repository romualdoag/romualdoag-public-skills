#!/usr/bin/env python3
"""Launcher for the media skills (issue #210).

Builds and runs the exact commands documented in each skill's SKILL.md
(scan / review / apply / undo) so the operator never hand-types long PATHs
and flags. Native Windows (and macOS/Linux) with standard library only,
no network, explicit consent for anything destructive, and a log file per run.

Docs: tools/launcher/README.md (pt-BR). Commands reproduced 1:1 from:
  plugins/media-organize/skills/media-organize/SKILL.md
  plugins/media-convert/skills/media-convert/SKILL.md
  plugins/media-sensitive/skills/media-sensitive/SKILL.md
  plugins/media-repair/skills/media-repair/SKILL.md
plus QUICKSTART-WINDOWS.md (win-setup.ps1 -VerifyOnly) for the Windows doctor.

Safety gates (all enforced here, before any subprocess starts):
  G1 dry-run default: every apply builder produces the dry form unless
     apply=True is passed explicitly.
  G2 consent: destructive commands (--apply, replace or undo without
     --dry-run, purge with --yes) only run with consent == CONSENT_TOKEN
     ("APLICAR"), or the purge token itself.
  G3 dry-run first: apply_with_gates() always runs the dry form first and
     only proceeds to --apply when it exits 0.
  G4 logs: every execution writes a log (command, cwd, output, exit code).
     An unwritable log dir refuses the run BEFORE anything spawns.
  G5 outside roots: OUT/PLAN dirs inside a scanned root are refused
     (scan.py would refuse them too).
  G6 offline: this module imports no network library (pinned by tests).

Python 3.9+ standard library only.
"""
import argparse
import datetime
import os
import shlex
import subprocess
import sys
import time

CONSENT_TOKEN = "APLICAR"

SKILLS = ("media-repair", "media-organize", "media-convert", "media-sensitive")

# media-sensitive documents bare `python3 scripts/...` (the scan picks the
# venv interpreter itself); every other skill documents `python3 -I ...`.
BARE_PYTHON = ("media-sensitive",)


class Refused(Exception):
    """A safety gate refused the operation; nothing was executed."""


def repo_root():
    return os.path.dirname(os.path.dirname(os.path.dirname(
        os.path.abspath(__file__))))


def scripts_dir(skill):
    return os.path.join(skill_dir(skill), "scripts")


def skill_dir(skill):
    return os.path.join(repo_root(), "plugins", skill, "skills", skill)


def python_prefix(skill):
    if skill in BARE_PYTHON:
        return [sys.executable]
    return [sys.executable, "-I"]


def referenced_scripts():
    """(skill, script) pairs builders can emit; all must exist in the repo."""
    return [
        ("media-organize", "scan.py"),
        ("media-organize", "recover_dates.py"),
        ("media-organize", "apply.py"),
        ("media-organize", "undo.py"),
        ("media-convert", "scan.py"),
        ("media-convert", "apply.py"),
        ("media-convert", "undo.py"),
        ("media-sensitive", "scan.py"),
        ("media-sensitive", "apply.py"),
        ("media-sensitive", "undo.py"),
        ("media-sensitive", "fetch_models.py"),
        ("media-repair", "diagnose.py"),
        ("media-repair", "replace_original.py"),
    ]


# ---------------------------------------------------------------- builders

def b_doctor(skill, platform=None):
    """Prerequisite check. Returns (argv, note). None argv = no native form."""
    plat = platform or sys.platform
    scripts = scripts_dir(skill)
    if plat == "win32":
        setup = os.path.join(scripts, "win-setup.ps1")
        if os.path.isfile(setup):
            return (["powershell", "-ExecutionPolicy", "Bypass",
                     "-File", setup, "-VerifyOnly"],
                    "QUICKSTART-WINDOWS.md: native check, no Git Bash/admin.")
        return (None,
                "%s has no win-setup.ps1; verify ffmpeg/exiftool manually or "
                "run scripts/check_prereqs.sh under Git Bash." % skill)
    return (["bash", "scripts/check_prereqs.sh", "--json"],
            "SKILL.md step 0 (run with cwd=%s)." % skill_dir(skill))


def b_organize_scan(srcs, dest, out, tz, layout=None, accept_date_only=False,
                    video_local=False, min_age=None, overrides=None,
                    include_sensitive=False):
    argv = python_prefix("media-organize") + ["scripts/scan.py"] + list(srcs)
    argv += ["--dest", dest, "--out", out, "--tz", tz]
    if layout:
        argv += ["--layout", layout]
    if accept_date_only:
        argv += ["--accept-date-only"]
    if video_local:
        argv += ["--video-local"]
    if min_age:
        argv += ["--min-age", str(min_age)]
    if overrides:
        argv += ["--overrides", overrides]
    if include_sensitive:
        argv += ["--include-sensitive"]
    return argv


def b_organize_recover(plan_dir, tz, search=(), sheets=False):
    argv = (python_prefix("media-organize")
            + ["scripts/recover_dates.py", plan_dir, "--tz", tz])
    for entry in search:
        argv += ["--search", entry]
    if sheets:
        argv += ["--sheets"]
    return argv


def b_organize_apply(plan_json, mode="copy", set_file_date=False, limit=None,
                     jobs=None, apply=False, dry_run=False):
    if apply and dry_run:
        raise Refused("--apply and --dry-run together are refused")
    argv = (python_prefix("media-organize")
            + ["scripts/apply.py", plan_json, "--mode", mode])
    if set_file_date:
        argv += ["--set-file-date"]
    if limit is not None:
        argv += ["--limit", str(limit)]
    if jobs is not None:
        argv += ["--jobs", str(jobs)]
    if apply:
        argv += ["--apply"]
    elif dry_run:
        argv += ["--dry-run"]
    return argv


def b_organize_undo(journal, dry_run=False, jobs=None):
    argv = python_prefix("media-organize") + ["scripts/undo.py", journal]
    if dry_run:
        argv += ["--dry-run"]
    if jobs is not None:
        argv += ["--jobs", str(jobs)]
    return argv


def b_convert_scan(roots, out, reference=(), min_age=None, profile=None,
                   recompress=False, output=None, backup_dir=None,
                   deinterlace=None, ac3=None, drop_data_streams=False,
                   extract_bitmap_subs=False, include_excluded=False,
                   exclude_list=None, drop_hdr10plus=False,
                   allow_lossy_from_master=False, hwaccel=None,
                   ffmpeg=None, ffprobe=None, tz=None, cache=None,
                   jobs=None):
    argv = python_prefix("media-convert") + ["scripts/scan.py"] + list(roots)
    argv += ["--out", out]
    for ref in reference:
        argv += ["--reference", ref]
    if min_age:
        argv += ["--min-age", str(min_age)]
    if cache is not None:
        argv += ["--cache", cache]
    if jobs is not None:
        argv += ["--jobs", str(jobs)]
    if profile:
        argv += ["--profile", profile]
    if recompress:
        argv += ["--recompress"]
    if output:
        argv += ["--output", output]
    if backup_dir:
        argv += ["--backup-dir", backup_dir]
    if deinterlace:
        argv += ["--deinterlace", deinterlace]
    if ac3:
        argv += ["--ac3", ac3]
    if drop_data_streams:
        argv += ["--drop-data-streams"]
    if extract_bitmap_subs:
        argv += ["--extract-bitmap-subs"]
    if include_excluded:
        argv += ["--include-excluded"]
    if exclude_list:
        argv += ["--exclude-list", exclude_list]
    if drop_hdr10plus:
        argv += ["--drop-hdr10plus"]
    if allow_lossy_from_master:
        argv += ["--allow-lossy-from-master"]
    if hwaccel:
        argv += ["--hwaccel", hwaccel]
    if ffmpeg:
        argv += ["--ffmpeg", ffmpeg]
    if ffprobe:
        argv += ["--ffprobe", ffprobe]
    if tz:
        argv += ["--tz", tz]
    return argv


def b_convert_apply(plan, only=None, limit=None, output=None, backup_dir=None,
                    accept_growth=False, quality_sample=None, hwaccel=None,
                    ffmpeg=None, ffprobe=None, apply=False, dry_run=False):
    if apply and dry_run:
        raise Refused("--apply and --dry-run together are refused")
    argv = python_prefix("media-convert") + ["scripts/apply.py", plan]
    if only:
        argv += ["--only", only]
    if limit is not None:
        argv += ["--limit", str(limit)]
    if output:
        argv += ["--output", output]
    if backup_dir:
        argv += ["--backup-dir", backup_dir]
    if accept_growth:
        argv += ["--accept-growth"]
    if quality_sample is not None:
        argv += ["--quality-sample", str(quality_sample)]
    if hwaccel:
        argv += ["--hwaccel", hwaccel]
    if ffmpeg:
        argv += ["--ffmpeg", ffmpeg]
    if ffprobe:
        argv += ["--ffprobe", ffprobe]
    if apply:
        argv += ["--apply"]
    elif dry_run:
        argv += ["--dry-run"]
    return argv


def b_convert_undo(plan_dir, only=None, dry_run=False, jobs=None):
    argv = python_prefix("media-convert") + ["scripts/undo.py", plan_dir]
    if dry_run:
        argv += ["--dry-run"]
    if only:
        argv += ["--only", only]
    if jobs is not None:
        argv += ["--jobs", str(jobs)]
    return argv


def b_sensitive_scan(roots, out, min_age=None, sensitive_at=None,
                     review_at=None, no_second_opinion=False, no_blur=False,
                     even_points=None, models_dir=None, tz=None):
    argv = python_prefix("media-sensitive") + ["scripts/scan.py"] + list(roots)
    argv += ["--out", out]
    if min_age:
        argv += ["--min-age", str(min_age)]
    if sensitive_at is not None:
        argv += ["--sensitive-at", str(sensitive_at)]
    if review_at is not None:
        argv += ["--review-at", str(review_at)]
    if no_second_opinion:
        argv += ["--no-second-opinion"]
    if no_blur:
        argv += ["--no-blur"]
    if even_points is not None:
        argv += ["--even-points", str(even_points)]
    if models_dir:
        argv += ["--models-dir", models_dir]
    if tz:
        argv += ["--tz", tz]
    return argv


def b_sensitive_apply(plan, disposition="rename", tiers="sensitive", only=None,
                      dest=None, reference=(), journal=None,
                      apply=False, dry_run=False):
    if apply and dry_run:
        raise Refused("--apply and --dry-run together are refused")
    argv = (python_prefix("media-sensitive")
            + ["scripts/apply.py", plan,
               "--disposition", disposition, "--tiers", tiers])
    if only:
        argv += ["--only", only]
    if dest:
        argv += ["--dest", dest]
    for ref in reference:
        argv += ["--reference", ref]
    if journal:
        argv += ["--journal", journal]
    if apply:
        argv += ["--apply"]
    elif dry_run:
        argv += ["--dry-run"]
    return argv


def b_sensitive_undo(journal, dry_run=False):
    argv = python_prefix("media-sensitive") + ["scripts/undo.py", journal]
    if dry_run:
        argv += ["--dry-run"]
    return argv


def b_sensitive_purge(journal, yes=False, confirm=None):
    argv = (python_prefix("media-sensitive")
            + ["scripts/apply.py", "--purge-quarantine",
               "--journal", journal])
    if yes or confirm is not None:
        if not (yes and confirm):
            raise Refused("purge needs --yes AND --confirm TOKEN together")
        argv += ["--yes", "--confirm", confirm]
    return argv


def b_repair_diagnose(path, apple=False, full=False, json=False):
    argv = python_prefix("media-repair") + ["scripts/diagnose.py", path]
    if apple:
        argv += ["--apple"]
    if full:
        argv += ["--full"]
    if json:
        argv += ["--json"]
    return argv


def b_repair_replace(original, fixed, expect_sha256, apple=False,
                     keep_mtime=False, backup_dir=None, no_backup=False,
                     dry_run=True):
    if backup_dir and no_backup:
        raise Refused("--backup-dir and --no-backup together are refused")
    if expect_sha256 == "HASH-DO-PASSO-1":
        raise Refused("paste the real --expect-sha256 hash from the diagnose "
                      "step; the placeholder never matches a file")
    argv = (python_prefix("media-repair")
            + ["scripts/replace_original.py", original, fixed,
               "--expect-sha256", expect_sha256])
    if apple:
        argv += ["--apple"]
    if keep_mtime:
        argv += ["--keep-mtime"]
    if backup_dir:
        argv += ["--backup-dir", backup_dir]
    if no_backup:
        argv += ["--no-backup"]
    if dry_run:
        argv += ["--dry-run"]
    return argv


def b_repair_metadata(copy_path, fixed_path, out_path):
    # Direct exiftool call, SKILL.md step 5 (`-o` writes a NEW file).
    return ["exiftool", "-tagsFromFile", copy_path, "-all:all",
            "-o", out_path, fixed_path]


# ------------------------------------------------------------------ runner

def preview(argv):
    if os.name == "nt":
        return subprocess.list2cmdline([str(a) for a in argv])
    return shlex.join(str(a) for a in argv)


def _flag_root(tok):
    """Flag name without any =value (abbrev #287 matches on the name)."""
    return str(tok).split("=", 1)[0]


def has_flag(argv, *names):
    """Exact or unambiguous-prefix match (#287: argparse allow_abbrev).

    A token counts when it is the full flag or a prefix of it
    (``--appl`` for ``--apply``). A longer token (``--apply2``) never
    counts: it is not a prefix of anything, and the scripts reject it.
    """
    for part in argv:
        root = _flag_root(part)
        if root == "--" or not root.startswith("--"):
            continue
        for name in names:
            if root == name or name.startswith(root):
                return True
    return False


def _flag_value(argv, name):
    """Value of --name (exact or prefix): ``--name VAL`` or ``--name=VAL``."""
    for i, part in enumerate(argv):
        root = _flag_root(part)
        if root == name or (root != "--" and root.startswith("--") and name.startswith(root)):
            if "=" in str(part):
                return str(part).split("=", 1)[1]
            if i + 1 < len(argv):
                return str(argv[i + 1])
            return None
    return None


def is_destructive(argv):
    # The script is argv[2] with "-I" and argv[1] for bare-python skills
    # (media-sensitive); find it by shape instead of position.
    script = ""
    for part in argv:
        name = os.path.basename(str(part))
        if name.endswith(".py"):
            script = name
            break
    if has_flag(argv, "--apply"):
        return True
    if script == "replace_original.py" and "--dry-run" not in argv:
        return True
    if script == "undo.py" and "--dry-run" not in argv:
        return True
    if has_flag(argv, "--purge-quarantine") and has_flag(argv, "--yes"):
        return True
    return False


# Flags that must never arrive through the GUI "Extra flags (verbatim)"
# box: each of them escalates a read-only/dry command into a write.
EXTRA_BANNED = ("--apply", "--yes", "--confirm", "--purge-quarantine",
                "--no-backup")


def sanitize_extra(extra):
    """Split GUI extra flags, refusing anything that escalates to a write.

    Returns the extra argv items ([]) for blank input. Raises Refused
    when the text carries a destructive flag -- it must come from the
    wizard's own Apply/purge controls, under consent, never verbatim.
    """
    text = (extra or "").strip()
    if not text:
        return []
    parts = shlex.split(text)
    for tok in parts:
        root = _flag_root(tok)
        for banned in EXTRA_BANNED:
            if root == banned or (root != "--" and root.startswith("--")
                                  and banned.startswith(root)):
                raise Refused("extra flags must not carry %r; use the "
                              "wizard's own Apply/purge controls" % banned)
    return parts


def with_extra(argv, extra):
    """Append sanitized GUI extra flags to a builder argv."""
    return list(argv) + sanitize_extra(extra)


def check_expect_sha256(token):
    """Validate the GUI --expect-sha256 field (never the placeholder)."""
    token = (token or "").strip()
    if not token or token == "HASH-DO-PASSO-1":
        raise Refused("paste the --expect-sha256 hash printed by the "
                      "diagnose step into the hash field")
    if len(token) != 64 or any(
            c not in "0123456789abcdefABCDEF" for c in token):
        raise Refused("--expect-sha256 must be the 64-hex SHA-256 printed "
                      "by the diagnose step, got %r" % token)
    return token


def check_outside_roots(roots, out):
    """Refuse an OUT/PLAN dir inside a scanned root (scan.py refuses too)."""
    canon = os.path.normcase(os.path.realpath(out))
    for root in roots:
        base = os.path.normcase(os.path.realpath(root))
        if canon == base or canon.startswith(base + os.sep):
            raise Refused("OUT %r is inside scanned root %r; "
                          "pick a folder outside every root" % (out, root))


def _spawn(argv, cwd):
    proc = subprocess.run([str(a) for a in argv], cwd=cwd,
                          capture_output=True, text=True)
    return proc.returncode, proc.stdout, proc.stderr


def _execute(argv, cwd, log_dir, op):
    try:
        os.makedirs(log_dir, exist_ok=True)
    except OSError as exc:
        raise Refused("cannot create log dir %r: %s" % (log_dir, exc))
    stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    base = os.path.join(log_dir, "launcher-%s-%s-%d" % (stamp, op, os.getpid()))
    # Windows datetime.now() can repeat for back-to-back calls (coarse
    # clock). Exclusive create + a suffix keeps one log per run and never
    # overwrites an existing log (G4).
    fh = None
    path = base + ".log"
    for n in range(1, 1000):
        path = base + (".log" if n == 1 else "-%d.log" % n)
        try:
            fh = open(path, "x", encoding="utf-8")
            break
        except FileExistsError:
            continue
        except OSError as exc:
            raise Refused("cannot write log %r: %s" % (path, exc))
    if fh is None:
        raise Refused("cannot allocate a unique log name in %r" % log_dir)
    started = time.time()
    with fh:
        fh.write("launcher log\nop: %s\nwhen: %s\ncwd: %s\nargv: %s\n\n"
                 % (op, stamp, cwd, preview(argv)))
        fh.flush()
        try:
            rc, out, err = _spawn(argv, cwd)
        except OSError as exc:
            fh.write("spawn failed: %s\n\nexit-code: 127\n" % exc)
            return path, 127
        if out:
            fh.write("--- stdout ---\n%s\n" % out)
        if err:
            fh.write("--- stderr ---\n%s\n" % err)
        fh.write("\nexit-code: %d\nelapsed-s: %.1f\n" % (rc, time.time() - started))
    return path, rc


def run(argv, cwd, log_dir=None, consent=None, op="run"):
    """Run one command with gates. Returns (log_path, exit_code)."""
    if has_flag(argv, "--purge-quarantine") and has_flag(argv, "--yes"):
        token = _flag_value(argv, "--confirm")
        if token is None:
            raise Refused("purge needs --confirm TOKEN")
        if consent != token:
            raise Refused("purge needs consent == the printed TOKEN "
                          "(run the listing first, then confirm it)")
    elif is_destructive(argv) and consent != CONSENT_TOKEN:
        raise Refused("destructive command needs --consent %s "
                      "(run the dry-run first)" % CONSENT_TOKEN)
    if log_dir is None:
        log_dir = os.path.join(os.getcwd(), "launcher-logs")
    return _execute(argv, cwd, log_dir, op)


def apply_with_gates(dry_argv, apply_argv, cwd, log_dir=None, consent=None,
                     op="apply"):
    """G3: dry-run first (must exit 0), then --apply.

    Returns (dry_log, apply_log, apply_exit_code).
    """
    if consent != CONSENT_TOKEN:
        raise Refused("apply needs --consent %s after you reviewed the "
                      "dry-run" % CONSENT_TOKEN)
    if has_flag(dry_argv, "--apply"):
        raise Refused("dry-run argv must never carry --apply; refusing "
                      "to execute it as a dry-run")
    if log_dir is None:
        log_dir = os.path.join(os.getcwd(), "launcher-logs")
    dry_log, rc = _execute(dry_argv, cwd, log_dir, op + "-dryrun")
    if rc != 0:
        raise Refused("dry-run failed (rc=%d, see %s); --apply blocked"
                      % (rc, dry_log))
    apply_log, apply_rc = _execute(apply_argv, cwd, log_dir, op)
    return dry_log, apply_log, apply_rc


# ---------------------------------------------------------------------- CLI

def _add_common(op):
    op.add_argument("--run", action="store_true",
                    help="execute (default: only print the command)")
    op.add_argument("--consent", default=None,
                    help="explicit consent token (APLICAR, or the purge token)")
    op.add_argument("--log-dir", default=None)
    op.add_argument("--cwd", default=None,
                    help="skill scripts/ dir (default: from --skill repo)")


def build_parser():
    ap = argparse.ArgumentParser(
        prog="launcher",
        description="Mount and run the documented skill commands "
                    "(preview by default; --run executes with consent + logs).",
        allow_abbrev=False)  # #287: --appl must not parse as --apply
    ap.add_argument("--gui", action="store_true", help="open the wizard window")
    sub = ap.add_subparsers(dest="cmd")

    p = sub.add_parser("doctor", help="prerequisite check for a skill")
    p.add_argument("--skill", required=True, choices=SKILLS)
    _add_common(p)

    p = sub.add_parser("o-scan", help="media-organize: read-only plan")
    p.add_argument("src", nargs="+")
    p.add_argument("--dest", required=True)
    p.add_argument("--out", required=True)
    p.add_argument("--tz", default="America/Sao_Paulo")
    p.add_argument("--layout", default=None)
    p.add_argument("--accept-date-only", action="store_true")
    p.add_argument("--video-local", action="store_true")
    p.add_argument("--min-age", default=None)
    p.add_argument("--overrides", default=None)
    p.add_argument("--include-sensitive", action="store_true")
    _add_common(p)

    p = sub.add_parser("o-recover", help="media-organize: date recovery hints")
    p.add_argument("plan")
    p.add_argument("--tz", default="America/Sao_Paulo")
    p.add_argument("--search", action="append", default=[])
    p.add_argument("--sheets", action="store_true")
    _add_common(p)

    p = sub.add_parser("o-apply", help="media-organize: dry-run, or --apply")
    p.add_argument("plan")
    p.add_argument("--mode", default="copy", choices=("copy", "move"))
    p.add_argument("--set-file-date", action="store_true")
    p.add_argument("--limit", default=None)
    p.add_argument("--apply", action="store_true")
    _add_common(p)

    p = sub.add_parser("o-undo", help="media-organize: revert an apply")
    p.add_argument("journal")
    p.add_argument("--dry-run", action="store_true")
    _add_common(p)

    p = sub.add_parser("c-scan", help="media-convert: read-only plan")
    p.add_argument("root", nargs="+")
    p.add_argument("--out", required=True)
    p.add_argument("--reference", action="append", default=[])
    p.add_argument("--min-age", default=None)
    p.add_argument("--cache", default=None)
    p.add_argument("--jobs", default=None)
    p.add_argument("--exclude-list", default=None)
    p.add_argument("--hwaccel", default=None,
                   choices=("off", "auto", "nvenc", "amf", "qsv", "vaapi",
                           "videotoolbox"))
    p.add_argument("--profile", default=None, choices=("compat", "hevc"))
    p.add_argument("--ac3", default=None, choices=("aac", "copy"))
    p.add_argument("--deinterlace", default=None, choices=("keep", "bwdif"))
    p.add_argument("--output", default=None, choices=("replace", "beside"))
    p.add_argument("--recompress", action="store_true")
    p.add_argument("--include-excluded", action="store_true")
    p.add_argument("--tz", default=None)
    _add_common(p)

    p = sub.add_parser("c-apply", help="media-convert: dry-run, or --apply")
    p.add_argument("plan")
    p.add_argument("--only", default=None)
    p.add_argument("--limit", default=None)
    p.add_argument("--apply", action="store_true")
    _add_common(p)

    p = sub.add_parser("c-undo", help="media-convert: restore originals")
    p.add_argument("plan")
    p.add_argument("--only", default=None)
    p.add_argument("--dry-run", action="store_true")
    _add_common(p)

    p = sub.add_parser("s-scan", help="media-sensitive: read-only report")
    p.add_argument("root", nargs="+")
    p.add_argument("--out", required=True)
    p.add_argument("--min-age", default=None)
    p.add_argument("--sensitive-at", default=None)
    p.add_argument("--review-at", default=None)
    p.add_argument("--no-second-opinion", action="store_true")
    p.add_argument("--no-blur", action="store_true")
    p.add_argument("--tz", default=None)
    _add_common(p)

    p = sub.add_parser("s-models",
                       help="show the model-download command (needs network; "
                            "the launcher never runs it)")
    _add_common(p)

    p = sub.add_parser("s-apply", help="media-sensitive: dry-run, or --apply")
    p.add_argument("plan")
    p.add_argument("--disposition", default="rename",
                   choices=("rename", "move", "quarantine"))
    p.add_argument("--tiers", default="sensitive")
    p.add_argument("--only", default=None)
    p.add_argument("--dest", default=None)
    p.add_argument("--reference", action="append", default=[])
    p.add_argument("--apply", action="store_true")
    _add_common(p)

    p = sub.add_parser("s-undo", help="media-sensitive: revert an apply")
    p.add_argument("journal")
    p.add_argument("--dry-run", action="store_true")
    _add_common(p)

    p = sub.add_parser("s-purge",
                       help="list quarantined files, or delete with the token")
    p.add_argument("--journal", required=True)
    p.add_argument("--confirm", default=None)
    _add_common(p)

    p = sub.add_parser("r-diagnose", help="media-repair: read-only triage")
    p.add_argument("path")
    p.add_argument("--apple", action="store_true")
    p.add_argument("--full", action="store_true")
    p.add_argument("--json", action="store_true")
    _add_common(p)

    p = sub.add_parser("r-replace",
                       help="media-repair: swap in the verified fix "
                            "(--run alone = --dry-run; --apply executes)")
    p.add_argument("original")
    p.add_argument("fixed")
    p.add_argument("--expect-sha256", required=True)
    p.add_argument("--apple", action="store_true")
    p.add_argument("--keep-mtime", action="store_true")
    p.add_argument("--backup-dir", default=None)
    p.add_argument("--no-backup", action="store_true")
    p.add_argument("--apply", action="store_true")
    _add_common(p)

    p = sub.add_parser("r-metadata", help="media-repair: restore tags to a NEW file")
    p.add_argument("copy")
    p.add_argument("fixed")
    p.add_argument("out")
    _add_common(p)

    for _sp in sub.choices.values():  # #287: no abbreviations in subcommands
        _sp.allow_abbrev = False
    return ap


def _resolve(args, skill):
    cwd = args.cwd or skill_dir(skill)
    log_dir = args.log_dir or os.path.join(os.getcwd(), "launcher-logs")
    return cwd, log_dir


def main(argv=None):
    args = build_parser().parse_args(argv)
    if args.gui or args.cmd is None:
        run_gui()
        return 0
    cmd = args.cmd
    show = lambda a: print("command:\n  %s" % preview(a))  # noqa: E731

    if cmd == "doctor":
        argv, note = b_doctor(args.skill)
        print(note)
        if argv is None:
            return 2
        show(argv)
        if args.run:
            cwd, log_dir = _resolve(args, args.skill)
            path, rc = run(argv, cwd, log_dir, op="doctor")
            print("log: %s" % path)
            return rc
        return 0

    if cmd == "o-scan":
        check_outside_roots(args.src, args.out)
        argv = b_organize_scan(args.src, args.dest, args.out, args.tz,
                               layout=args.layout,
                               accept_date_only=args.accept_date_only,
                               video_local=args.video_local,
                               min_age=args.min_age, overrides=args.overrides,
                               include_sensitive=args.include_sensitive)
        show(argv)
        if args.run:
            cwd, log_dir = _resolve(args, "media-organize")
            path, rc = run(argv, cwd, log_dir, op="o-scan")
            print("log: %s" % path)
            return rc
        return 0

    if cmd == "o-recover":
        argv = b_organize_recover(args.plan, args.tz, search=args.search,
                                  sheets=args.sheets)
        show(argv)
        if args.run:
            cwd, log_dir = _resolve(args, "media-organize")
            path, rc = run(argv, cwd, log_dir, op="o-recover")
            print("log: %s" % path)
            return rc
        return 0

    if cmd == "o-apply":
        plan = args.plan
        if not plan.endswith("plan.json"):
            plan = os.path.join(plan, "plan.json")
        dry = b_organize_apply(plan, mode=args.mode,
                               set_file_date=args.set_file_date,
                               limit=args.limit)
        if not args.apply:
            show(dry)
            if args.run:
                cwd, log_dir = _resolve(args, "media-organize")
                path, rc = run(dry, cwd, log_dir, op="o-apply-dryrun")
                print("log: %s" % path)
                return rc
            else:
                print("dry-run (nothing is written). Add --apply --run "
                      "--consent APLICAR to execute after reviewing it.")
            return 0
        exe = b_organize_apply(plan, mode=args.mode,
                               set_file_date=args.set_file_date,
                               limit=args.limit, apply=True)
        show(exe)
        if not args.run:
            print("preview only. Add --run --consent APLICAR to execute "
                  "(dry-run runs first).")
            return 0
        cwd, log_dir = _resolve(args, "media-organize")
        dry_log, apply_log, apply_rc = apply_with_gates(
            dry, exe, cwd, log_dir, consent=args.consent, op="o-apply")
        print("dry-run log: %s\napply log: %s" % (dry_log, apply_log))
        return apply_rc

    if cmd == "o-undo":
        argv = b_organize_undo(args.journal, dry_run=args.dry_run)
        show(argv)
        if args.run:
            cwd, log_dir = _resolve(args, "media-organize")
            path, rc = run(argv, cwd, log_dir, consent=args.consent,
                           op="o-undo")
            print("log: %s" % path)
            return rc
        return 0

    if cmd == "c-scan":
        check_outside_roots(args.root, args.out)
        argv = b_convert_scan(args.root, args.out, reference=args.reference,
                              min_age=args.min_age, profile=args.profile,
                              ac3=args.ac3, deinterlace=args.deinterlace,
                              output=args.output, recompress=args.recompress,
                              include_excluded=args.include_excluded,
                              exclude_list=args.exclude_list,
                              hwaccel=args.hwaccel, cache=args.cache,
                              jobs=args.jobs, tz=args.tz)
        show(argv)
        if args.run:
            cwd, log_dir = _resolve(args, "media-convert")
            path, rc = run(argv, cwd, log_dir, op="c-scan")
            print("log: %s" % path)
            return rc
        return 0

    if cmd == "c-apply":
        dry = b_convert_apply(args.plan, only=args.only, limit=args.limit)
        if not args.apply:
            show(dry)
            if args.run:
                cwd, log_dir = _resolve(args, "media-convert")
                path, rc = run(dry, cwd, log_dir, op="c-apply-dryrun")
                print("log: %s" % path)
                return rc
            else:
                print("dry-run (nothing is written). Add --apply --run "
                      "--consent APLICAR to execute after reviewing it.")
            return 0
        exe = b_convert_apply(args.plan, only=args.only, limit=args.limit,
                              apply=True)
        show(exe)
        if not args.run:
            print("preview only. Add --run --consent APLICAR to execute "
                  "(dry-run runs first).")
            return 0
        cwd, log_dir = _resolve(args, "media-convert")
        dry_log, apply_log, apply_rc = apply_with_gates(
            dry, exe, cwd, log_dir, consent=args.consent, op="c-apply")
        print("dry-run log: %s\napply log: %s" % (dry_log, apply_log))
        return apply_rc

    if cmd == "c-undo":
        argv = b_convert_undo(args.plan, only=args.only, dry_run=args.dry_run)
        show(argv)
        if args.run:
            cwd, log_dir = _resolve(args, "media-convert")
            path, rc = run(argv, cwd, log_dir, consent=args.consent,
                           op="c-undo")
            print("log: %s" % path)
            return rc
        return 0

    if cmd == "s-scan":
        check_outside_roots(args.root, args.out)
        argv = b_sensitive_scan(args.root, args.out, min_age=args.min_age,
                                sensitive_at=args.sensitive_at,
                                review_at=args.review_at,
                                no_second_opinion=args.no_second_opinion,
                                no_blur=args.no_blur, tz=args.tz)
        show(argv)
        if args.run:
            cwd, log_dir = _resolve(args, "media-sensitive")
            path, rc = run(argv, cwd, log_dir, op="s-scan")
            print("log: %s" % path)
            return rc
        return 0

    if cmd == "s-models":
        argv = python_prefix("media-sensitive") + ["scripts/fetch_models.py"]
        show(argv)
        print("The launcher never runs this: downloading models needs the "
              "network. Run it yourself after reading "
              "references/privacy.md, then re-scan.")
        return 0

    if cmd == "s-apply":
        dry = b_sensitive_apply(args.plan, disposition=args.disposition,
                                tiers=args.tiers, only=args.only,
                                dest=args.dest, reference=args.reference)
        if not args.apply:
            show(dry)
            if args.run:
                cwd, log_dir = _resolve(args, "media-sensitive")
                path, rc = run(dry, cwd, log_dir, op="s-apply-dryrun")
                print("log: %s" % path)
                return rc
            else:
                print("dry-run (nothing is written). Add --apply --run "
                      "--consent APLICAR to execute after reviewing it.")
            return 0
        exe = b_sensitive_apply(args.plan, disposition=args.disposition,
                                tiers=args.tiers, only=args.only,
                                dest=args.dest, reference=args.reference,
                                apply=True)
        show(exe)
        if not args.run:
            print("preview only. Add --run --consent APLICAR to execute "
                  "(dry-run runs first).")
            return 0
        cwd, log_dir = _resolve(args, "media-sensitive")
        dry_log, apply_log, apply_rc = apply_with_gates(
            dry, exe, cwd, log_dir, consent=args.consent, op="s-apply")
        print("dry-run log: %s\napply log: %s" % (dry_log, apply_log))
        return apply_rc

    if cmd == "s-undo":
        argv = b_sensitive_undo(args.journal, dry_run=args.dry_run)
        show(argv)
        if args.run:
            cwd, log_dir = _resolve(args, "media-sensitive")
            path, rc = run(argv, cwd, log_dir, consent=args.consent,
                           op="s-undo")
            print("log: %s" % path)
            return rc
        return 0

    if cmd == "s-purge":
        if args.confirm is None:
            argv = b_sensitive_purge(args.journal)
            show(argv)
            if args.run:
                cwd, log_dir = _resolve(args, "media-sensitive")
                path, rc = run(argv, cwd, log_dir, op="s-purge-list")
                print("log: %s" % path)
                print("That run only LISTED the files and printed a TOKEN. "
                      "To delete, re-run with --confirm TOKEN --run "
                      "--consent TOKEN.")
                return rc
            return 0
        argv = b_sensitive_purge(args.journal, yes=True, confirm=args.confirm)
        show(argv)
        if not args.run:
            print("preview only. Add --run --consent TOKEN to delete.")
            return 0
        cwd, log_dir = _resolve(args, "media-sensitive")
        path, rc = run(argv, cwd, log_dir, consent=args.consent,
                       op="s-purge")
        print("log: %s" % path)
        return rc

    if cmd == "r-diagnose":
        argv = b_repair_diagnose(args.path, apple=args.apple, full=args.full,
                                 json=args.json)
        show(argv)
        if args.run:
            cwd, log_dir = _resolve(args, "media-repair")
            path, rc = run(argv, cwd, log_dir, op="r-diagnose")
            print("log: %s" % path)
            return rc
        return 0

    if cmd == "r-replace":
        dry = b_repair_replace(args.original, args.fixed,
                               args.expect_sha256, apple=args.apple,
                               keep_mtime=args.keep_mtime,
                               backup_dir=args.backup_dir,
                               no_backup=args.no_backup, dry_run=True)
        if not args.apply:
            show(dry)
            if args.run:
                cwd, log_dir = _resolve(args, "media-repair")
                path, rc = run(dry, cwd, log_dir, op="r-replace-dryrun")
                print("log: %s" % path)
                return rc
            else:
                print("dry-run (nothing is replaced). Add --apply --run "
                      "--consent APLICAR to execute.")
            return 0
        exe = b_repair_replace(args.original, args.fixed,
                               args.expect_sha256, apple=args.apple,
                               keep_mtime=args.keep_mtime,
                               backup_dir=args.backup_dir,
                               no_backup=args.no_backup, dry_run=False)
        show(exe)
        if not args.run:
            print("preview only. Add --run --consent APLICAR to execute.")
            return 0
        cwd, log_dir = _resolve(args, "media-repair")
        dry_log, apply_log, apply_rc = apply_with_gates(
            dry, exe, cwd, log_dir, consent=args.consent, op="r-replace")
        print("dry-run log: %s\nreplace log: %s" % (dry_log, apply_log))
        return apply_rc

    if cmd == "r-metadata":
        argv = b_repair_metadata(args.copy, args.fixed, args.out)
        show(argv)
        if args.run:
            cwd, log_dir = _resolve(args, "media-repair")
            path, rc = run(argv, cwd, log_dir, op="r-metadata")
            print("log: %s" % path)
            return rc
        return 0

    raise Refused("unknown command %r" % (cmd,))


# ---------------------------------------------------------------------- GUI

def run_gui():
    """Tkinter wizard (lazy import: CLI and tests never need a display)."""
    import tkinter as tk
    from tkinter import ttk

    win = tk.Tk()
    win.title("Media skills launcher (issue #210)")
    win.geometry("760x620")

    fields = {}

    def row(label, default="", width=70):
        ttk.Label(win, text=label).pack(anchor="w", padx=10)
        var = tk.StringVar(value=default)
        ttk.Entry(win, textvariable=var, width=width).pack(
            fill="x", padx=10)
        fields[label] = var
        return var

    ttk.Label(win, text="Skill").pack(anchor="w", padx=10)
    skill = tk.StringVar(value="media-organize")
    ttk.OptionMenu(win, skill, "media-organize", *SKILLS).pack(
        anchor="w", padx=10)

    ttk.Label(win, text="Operation").pack(anchor="w", padx=10)
    ops = ("scan", "recover", "apply-dryrun", "undo", "diagnose", "replace",
           "doctor", "purge-list")
    operation = tk.StringVar(value="scan")
    ttk.OptionMenu(win, operation, "scan", *ops).pack(anchor="w", padx=10)

    row("Paths (one per line: sources/roots, or file)", "")
    row("--dest / plan-or-journal / fixed", "")
    row("--out / original", "")
    row("--tz", "America/Sao_Paulo")
    row("Mode / disposition", "copy")
    row("--expect-sha256 (hash from the diagnose step)", "")
    row("Extra flags (verbatim)", "")
    consent_var = row("Consent (type APLICAR to enable Apply)", "")

    preview_box = tk.Text(win, height=6, wrap="word")
    preview_box.pack(fill="both", padx=10, pady=6, expand=False)
    log_box = tk.Text(win, height=10, wrap="word")
    log_box.pack(fill="both", padx=10, pady=6, expand=True)

    def lines(label):
        return [l for l in fields[label].get().splitlines() if l.strip()]

    def current(want_apply):
        sk = skill.get()
        op = operation.get()
        paths = lines("Paths (one per line: sources/roots, or file)")
        second = fields["--dest / plan-or-journal / fixed"].get().strip()
        third = fields["--out / original"].get().strip()
        tz = fields["--tz"].get().strip() or "America/Sao_Paulo"
        mode = fields["Mode / disposition"].get().strip() or "copy"
        if op == "doctor":
            argv, note = b_doctor(sk)
            return argv, note, skill_dir(sk)
        if sk == "media-organize":
            if op == "scan":
                check_outside_roots(paths, third)
                return (b_organize_scan(paths, second, third, tz),
                        "", skill_dir(sk))
            if op == "recover":
                return (b_organize_recover(paths[0], tz), "",
                        skill_dir(sk))
            if op == "apply-dryrun":
                return (b_organize_apply(second, mode=mode, apply=want_apply),
                        "", skill_dir(sk))
            if op == "undo":
                return (b_organize_undo(second), "", skill_dir(sk))
        if sk == "media-convert":
            if op == "scan":
                check_outside_roots(paths, third)
                return (b_convert_scan(paths, third), "", skill_dir(sk))
            if op == "apply-dryrun":
                return (b_convert_apply(second, apply=want_apply),
                        "", skill_dir(sk))
            if op == "undo":
                return (b_convert_undo(second), "", skill_dir(sk))
        if sk == "media-sensitive":
            if op == "scan":
                check_outside_roots(paths, third)
                return (b_sensitive_scan(paths, third, tz=tz), "",
                        skill_dir(sk))
            if op == "apply-dryrun":
                return (b_sensitive_apply(second, disposition=mode,
                                         apply=want_apply), "",
                        skill_dir(sk))
            if op == "undo":
                return (b_sensitive_undo(second), "", skill_dir(sk))
            if op == "purge-list":
                return (b_sensitive_purge(second), "", skill_dir(sk))
        if sk == "media-repair":
            if op == "diagnose":
                return (b_repair_diagnose(paths[0]), "", skill_dir(sk))
            if op == "replace":
                expect = check_expect_sha256(fields[
                    "--expect-sha256 (hash from the diagnose step)"].get())
                return (b_repair_replace(third, second, expect,
                                        dry_run=not want_apply), "",
                        skill_dir(sk))
        raise Refused("operation %r is not mapped for %s" % (op, sk))

    def show_preview():
        preview_box.delete("1.0", "end")
        try:
            argv, note, _cwd = current(False)
            argv = with_extra(argv, fields["Extra flags (verbatim)"].get())
            preview_box.insert("end", (note + "\n" if note else "")
                               + (preview(argv) if argv else "(no native form)"))
        except Refused as exc:
            preview_box.insert("end", "REFUSED: %s" % exc)

    def execute(want_apply):
        log_box.delete("1.0", "end")
        try:
            argv, _note, cwd = current(want_apply)
            argv = with_extra(argv, fields["Extra flags (verbatim)"].get())
            if argv is None:
                raise Refused("no native form for this skill on Windows")
            log_dir = os.path.join(os.getcwd(), "launcher-logs")
            if want_apply or is_destructive(argv):
                if consent_var.get().strip() != CONSENT_TOKEN:
                    raise Refused("type APLICAR in the consent box first")
                if not want_apply:
                    path, rc = run(argv, cwd, log_dir,
                                   consent=consent_var.get().strip(), op="gui")
                    log_box.insert("end", "log: %s (exit %d)\n" % (path, rc))
                    return
                dry = with_extra(current(False)[0],
                                 fields["Extra flags (verbatim)"].get())
                dry_log, apply_log, apply_rc = apply_with_gates(
                    dry, argv, cwd, log_dir,
                    consent=consent_var.get().strip(), op="gui")
                log_box.insert("end", "dry-run log: %s\napply log: %s\n"
                                      "apply exit: %d\n"
                               % (dry_log, apply_log, apply_rc))
            else:
                path, rc = run(argv, cwd, log_dir, op="gui")
                log_box.insert("end", "log: %s (exit %d)\n" % (path, rc))
        except Refused as exc:
            log_box.insert("end", "REFUSED: %s\n" % exc)

    bar = ttk.Frame(win)
    bar.pack(fill="x", padx=10, pady=4)
    ttk.Button(bar, text="Preview", command=show_preview).pack(side="left")
    ttk.Button(bar, text="Run", command=lambda: execute(False)).pack(
        side="left", padx=6)
    ttk.Button(bar, text="Dry-run + Apply", command=lambda: execute(True)).pack(
        side="left")

    win.mainloop()


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Refused as exc:
        print("REFUSED: %s" % exc, file=sys.stderr)
        sys.exit(2)
