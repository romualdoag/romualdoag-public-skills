#!/usr/bin/env python3
"""Replace the problem file with its verified repair - ONLY when the user asked.

Usage:
    python3 -I replace_original.py ORIGINAL FIXED --expect-sha256 HASH
                                   [--backup-dir DIR | --no-backup]
                                   [--keep-mtime] [--apple] [--dry-run]
                                   [--from-jsonl diagnose.jsonl]

Safety gates (all must pass, otherwise nothing is touched):
  1. FIXED is re-diagnosed with diagnose.py and must give VERDICT: OK
     (with --apple, AVFoundation must also report it playable) - or, with
     --from-jsonl, a fresh diagnose.jsonl line for FIXED (same path, size,
     mtime and sha256, VERDICT: OK, scanned under compatible flags: a
     recorded scan mode, --apple coverage when --apple is passed, and from a
     scan that actually decoded the file - a --fast still line with
     decode_skipped true never vouches) is accepted instead of re-decoding.
  2. ORIGINAL must still have the SHA-256 recorded before the repair
     (--expect-sha256), so a file that changed meanwhile is never clobbered.
  3. ORIGINAL and FIXED must be different files.

Then:
  - the original is copied to a backup folder (default: "media-repair-backup"
    next to ORIGINAL) and the copy is hash-verified, unless --no-backup;
  - FIXED is copied to a temp file in ORIGINAL's folder and atomically renamed
    over ORIGINAL (same name, same folder);
  - --keep-mtime keeps the original modification time (helps galleries that
    sort by file date);
  - a JSON line describing what happened is printed and appended to
    <backup-dir>/replace-log.jsonl.

Use --no-backup only if the user explicitly said they do not want a backup.
"""
import datetime
import errno
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import medialib as ml  # noqa: E402


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def die(msg, code=1):
    print(f"REFUSED: {msg}", file=sys.stderr)
    sys.exit(code)


def _under_consolidate_state(orig):
    """True when ORIGINAL is under a tree tracked by the consolidate state named
    by MEDIA_CONSOLIDATE_STATE (sources, work or dest). Never raises."""
    state_dir = os.environ.get(ml.CONSOLIDATE_STATE_ENV)
    if not state_dir:
        return False
    try:
        with open(os.path.join(state_dir, "consolidate.json"), encoding="utf-8") as fh:
            cfg = (json.load(fh) or {}).get("config") or {}
    except (OSError, ValueError, AttributeError, TypeError):
        return False
    roots = [s.get("path") for s in (cfg.get("sources") or []) if isinstance(s, dict)]
    roots += [cfg.get("work"), cfg.get("dest")]
    for root in roots:
        if isinstance(root, str) and root:
            try:
                if ml.path_inside(orig, root):
                    return True
            except (OSError, ValueError):
                continue
    return False


# Every --flag this script accepts (#287: anything else, including an
# abbreviation like --dry-r, is refused with exit 2 instead of ignored).
_KNOWN_FLAGS = frozenset((
    "--expect-sha256", "--backup-dir", "--from-jsonl",
    "--no-backup", "--keep-mtime", "--apple", "--dry-run", "--move-fixed",
))


def parse(argv):
    pos, opt, i = [], {}, 0
    while i < len(argv):
        a = argv[i]
        if a in ("--expect-sha256", "--backup-dir", "--from-jsonl"):
            if i + 1 >= len(argv):
                die(f"{a} needs a value", 2)
            opt[a] = argv[i + 1]
            i += 2
            continue
        if a.startswith("--") and a not in _KNOWN_FLAGS:  # #287: no abbreviations
            die(f"unknown option {a}", 2)
        if a.startswith("--"):
            opt[a] = True
        else:
            pos.append(a)
        i += 1
    return pos, opt


def jsonl_verdict(path, fixed, fixed_sha, want_apple):
    """A fresh diagnose.jsonl OK line for FIXED, or (None, hint).

    Fresh means: same absolute path, same size and mtime (ns when recorded),
    same sha256 as the file on disk right now, VERDICT: OK, scanned under
    flags compatible with this run (a recorded scan mode, and AVFoundation
    coverage when --apple is passed: SKILL.md step 7 promises --apple keeps
    applying with --from-jsonl).

    hint names the closest rejected line for the error message (stale content
    vs flag mismatch), or None when no line mentions FIXED at all."""

    def _fresh(rec, st):
        if os.path.abspath(rec.get("path", "")) != fixed:
            return False
        if rec.get("verdict") != "OK" or rec.get("sha256") != fixed_sha:
            return False
        if rec.get("size") != st.st_size:
            return False
        if rec.get("mtime_ns") is not None:
            if rec.get("mtime_ns") != st.st_mtime_ns:
                return False
        elif rec.get("mtime") != st.st_mtime:
            return False
        return True

    try:
        st = os.stat(fixed)
    except OSError:
        return None, None
    hint = None
    try:
        with open(path, encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    rec = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(rec, dict):
                    continue
                if os.path.abspath(rec.get("path", "")) != fixed:
                    continue
                if not _fresh(rec, st):
                    hint = hint or "a line exists but does not vouch for THIS file"
                    continue
                if rec.get("decode_skipped") is True:
                    hint = ("a fresh OK line exists but its decode was skipped "
                            "(--fast still path); re-run scan.py without --fast "
                            "or drop --from-jsonl")
                    continue
                if rec.get("mode") not in ("fast", "full", "default"):
                    hint = ("a fresh OK line exists but carries no scan mode "
                            "(not from scripts/scan.py?); re-run scan.py first")
                    continue
                if want_apple and not rec.get("apple"):
                    hint = ("a fresh OK line exists but was scanned without --apple; "
                            "re-run scan.py with --apple (or drop --apple)")
                    continue
                return rec, None
    except OSError:
        return None, None
    return None, hint


def pick_backup_path(bdir, stamp, name, exclusive):
    """Free backup path `<stamp>__<stem>[-N]<ext>`; with exclusive=True the
    file is created with O_CREAT|O_EXCL so an existing backup is never reused
    or overwritten (two same-second replacements of same-named files)."""
    stem, ext = os.path.splitext(name)
    for n in range(10000):
        suffix = "" if n == 0 else "-%d" % n
        candidate = os.path.join(bdir, "%s__%s%s%s" % (stamp, stem, suffix, ext))
        if not exclusive:
            if not os.path.exists(candidate):
                return candidate
            continue
        try:
            fd = os.open(candidate, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o666)
        except FileExistsError:
            continue
        os.close(fd)
        return candidate
    raise RuntimeError("no free backup name for %s in %s" % (name, bdir))


def link_backup(orig, bdir, stamp, name):
    """Hard-link ORIGINAL to a fresh backup name; None if links are unsupported.

    The backup shares the original's inode (no new bytes) and keeps the
    original bytes after os.replace swaps the new file in. FileExistsError
    retries the next candidate so an existing backup is never touched; any
    filesystem that cannot hard-link (or crosses volumes) returns None so the
    caller falls back to the verified copy.
    """
    stem, ext = os.path.splitext(name)
    for n in range(10000):
        suffix = "" if n == 0 else "-%d" % n
        candidate = os.path.join(bdir, "%s__%s%s%s" % (stamp, stem, suffix, ext))
        try:
            os.link(orig, candidate)
            return candidate
        except FileExistsError:
            continue
        except OSError as exc:
            # EINVAL covers Windows "not supported" errors 1/50 (no hard links
            # on FAT/exFAT-like filesystems); winerror check is belt-and-braces.
            if (exc.errno in (errno.EPERM, errno.EXDEV, errno.ENOTSUP, errno.EOPNOTSUPP,
                              errno.EMLINK, errno.EACCES, errno.ENOSYS, errno.EINVAL)
                    or getattr(exc, "winerror", None) in (1, 50)):
                return None
            raise
    raise RuntimeError("no free backup name for %s in %s" % (name, bdir))


def main():
    ml.fix_stdio()
    pos, opt = parse(sys.argv[1:])
    if len(pos) != 2 or "--expect-sha256" not in opt:
        print(__doc__)
        sys.exit(2)
    orig, fixed = (os.path.abspath(p) for p in pos)
    # never write inside a Photos library (original, repair, backup folder), also through symlinks
    ml.refuse_if_photos_library(pos[0], orig, what="ORIGINAL")
    ml.refuse_if_photos_library(pos[1], fixed, what="FIXED")
    if opt.get("--backup-dir") and opt["--backup-dir"] is not True:
        ml.refuse_if_photos_library(opt["--backup-dir"], what="--backup-dir")
    if "--no-backup" in opt and "--backup-dir" in opt:
        die("use either --backup-dir or --no-backup", 2)
    for p in (orig, fixed):
        if not os.path.isfile(p):
            die(f"not a file: {p}", 2)
    if os.path.samefile(orig, fixed):
        die("ORIGINAL and FIXED are the same file", 2)

    # gate 1: the repair must verify
    fixed_sha_now = sha256(fixed)
    via = None
    if "--from-jsonl" in opt:
        if opt["--from-jsonl"] is True:
            die("--from-jsonl needs a file", 2)
        ml.refuse_if_photos_library(opt["--from-jsonl"], what="--from-jsonl")
        hit, hint = jsonl_verdict(opt["--from-jsonl"], fixed, fixed_sha_now,
                                 "--apple" in opt)
        if hit is None:
            die(f"no fresh VERDICT: OK line for FIXED with this sha256 in "
                f"{opt['--from-jsonl']}" + (f" ({hint})" if hint else "") +
                "; run scripts/scan.py first (or drop --from-jsonl "
                "to re-diagnose)")
        via = f"diagnose.jsonl:{os.path.basename(opt['--from-jsonl'])}"
        verdict = "OK"
    else:
        cmd = [sys.executable, "-I", os.path.join(HERE, "diagnose.py"), fixed, "--json"]
        if "--apple" in opt:
            cmd.append("--apple")
        # diagnose --json is UTF-8; error text may echo the file name: never let
        # a native Windows locale (cp1252) kill the replace.
        p = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8",
                           errors="replace")
        try:
            verdict = json.loads(p.stdout)["verdict"]
        except (json.JSONDecodeError, KeyError):
            die("could not diagnose FIXED: " + (p.stderr or p.stdout)[-300:])
        if verdict != "OK":
            die(f"FIXED is not verified (VERDICT: {verdict}); keep both files and repair further")

    # gate 2: the original must be exactly what was diagnosed
    actual = sha256(orig)
    if actual != opt["--expect-sha256"].lower():
        die(f"ORIGINAL changed since it was hashed (now {actual}); re-run the workflow")

    o_ext = os.path.splitext(orig)[1].lower()
    f_ext = os.path.splitext(fixed)[1].lower()
    if o_ext != f_ext:
        print(f"warning: keeping the original name/extension ({o_ext}) although the repair "
              f"is {f_ext}; if the extension was the problem, rename instead", file=sys.stderr)

    folder = os.path.dirname(orig)
    stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
    backup = None
    bdir = None
    dry_run = "--dry-run" in opt
    move_fixed = "--move-fixed" in opt
    if ("--no-backup" not in opt and not opt.get("--backup-dir")
            and _under_consolidate_state(orig)):
        print("warning: ORIGINAL is inside a media-consolidate tree; the default "
              "media-repair-backup/ lands inside it - pass --backup-dir "
              "STATE/repair-backups/<rel> to keep the backup outside", file=sys.stderr)
    if "--no-backup" not in opt:
        bdir = os.path.abspath(opt.get("--backup-dir") or os.path.join(folder, "media-repair-backup"))
        ml.refuse_if_photos_library(bdir, what="backup folder")
        if dry_run:
            backup = pick_backup_path(bdir, stamp, os.path.basename(orig), exclusive=False)

    st = os.stat(orig)
    # STORAGE-MOVE (#523): check free space before touching anything, with
    # numbers only (counts/bytes, never file names).
    space = ml.storage_preflight(
        [{"path": orig, "size": st.st_size}], dest=folder, backup=bdir,
        mode="replace", output_bytes=os.path.getsize(fixed))
    if space["verdict"] != "fits":
        die("not enough free space:\n" + ml.storage_format_report(space))

    record = {"time": stamp, "original": orig, "original_sha256": actual,
              "fixed": fixed, "fixed_sha256": fixed_sha_now,
              "backup": os.path.abspath(backup) if backup else None,
              "keep_mtime": bool(opt.get("--keep-mtime")), "move_fixed": move_fixed}
    if via:
        record["verified_via"] = via
    if dry_run:
        record["dry_run"] = True
        print(json.dumps(record, ensure_ascii=False))
        return

    tmp = None
    backup_created = None
    moved_from = None
    try:
        if move_fixed and ml.storage_same_volume(orig, fixed):
            # Use the verified repair file itself: no temp copy, and it does
            # not remain after the swap (same volume only).
            tmp = fixed
        else:
            # copy FIXED next to ORIGINAL first (same file system -> atomic rename)
            fd, tmp = tempfile.mkstemp(prefix=".media-repair-", suffix=o_ext, dir=folder)
            os.close(fd)
            shutil.copyfile(fixed, tmp)
            if record["fixed_sha256"] != sha256(tmp):
                die("copy of FIXED is not identical; nothing replaced")
            os.chmod(tmp, st.st_mode & 0o7777)
            if move_fixed:
                moved_from = fixed  # verified copy above; remove after the swap
        if bdir:
            os.makedirs(bdir, exist_ok=True)
            # Same volume: hard link the original to the backup (no new bytes)
            # then swap atomically; without hard links / across volumes keep
            # the verified copy.
            if ml.storage_same_volume(orig, bdir):
                backup = link_backup(orig, bdir, stamp, os.path.basename(orig))
                if backup is not None:
                    backup = os.path.abspath(backup)
                    record["backup"] = backup
                    record["backup_mode"] = "hardlink"
                    backup_created = backup
            if backup is None:
                backup = pick_backup_path(bdir, stamp, os.path.basename(orig), exclusive=True)
                backup = os.path.abspath(backup)
                record["backup"] = backup
                backup_created = backup
                try:
                    shutil.copy2(orig, backup)          # copy, verify, then replace
                    if sha256(backup) != actual:
                        die("backup verification failed; nothing replaced")
                except BaseException:
                    raise
                record["backup_mode"] = "copy"
        os.replace(tmp, orig)
        if moved_from:
            try:
                os.remove(moved_from)
            except OSError as exc:
                print("warning: repaired copy could not be removed after the swap: %s"
                      % exc, file=sys.stderr)
        tmp = None
        backup_created = None  # replacement succeeded: keep the backup
    finally:
        if tmp and tmp != fixed and os.path.exists(tmp):
            try:
                os.remove(tmp)
            except OSError:
                pass
        if backup_created and os.path.lexists(backup_created):
            try:
                os.remove(backup_created)
            except OSError:
                pass
    if opt.get("--keep-mtime"):
        os.utime(orig, (st.st_atime, st.st_mtime))

    record["replaced_sha256"] = sha256(orig)
    line = json.dumps(record, ensure_ascii=False)
    # paths go through here: pin UTF-8 so a native Windows locale (cp1252)
    # never corrupts or refuses a non-ASCII name.
    if backup:
        with open(os.path.join(os.path.dirname(backup), "replace-log.jsonl"), "a",
                  encoding="utf-8", errors="backslashreplace") as f:
            f.write(line + "\n")
    print(line)
    print(f"REPLACED: {orig}" + (f"\nBACKUP:   {backup}" if backup else "\nBACKUP:   none (--no-backup)"))


if __name__ == "__main__":
    main()
