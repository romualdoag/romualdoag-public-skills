#!/usr/bin/env python3
"""Revert what apply.py did (SPEC section 6.3), newest first, from PLAN_DIR/journal.jsonl.

Usage: python3 -I undo.py PLAN_DIR [--only ID,...] [--dry-run] [--jobs N]
       [--recover-map FILE]

`--recover-map FILE` (consolidate #533 recovery): JSON {"items": {id: {"final_src": PATH,
"moved_output": PATH}}}; restores the original from the backup to its pre-organize path when
the converted output was moved there by a sibling undo, verified by SHA-256 against the journal.

Per converted item:
  - the converted file is removed ONLY if its SHA-256 still equals `target_sha256`; otherwise the
    item is refused and reported (you changed it, nothing is lost);
  - the original is restored from the backup only if the backup still matches `backup_sha256`
    (times restored); the original path must be free (or be the converted file itself);
  - renamed sidecars are renamed back; extracted bitmap-subtitle `.mks` sidecars are removed (same SHA rule);
  - `beside` items: only the new file is removed (same SHA rule), the original was never moved.
An item interrupted while committing (an earlier run crashed in commit(); the original already
sits in media-convert-backup/) is restored hash-verified too, and refused loudly when anything
is unverifiable - it is never silently ignored.
Each success appends an `undo` line, so running undo twice is a no-op.
An owned encode temp that cannot be removed (Windows: the ffmpeg child still
holds it open) makes the item `refused` (exit 1) and leaves the intention open,
naming the file and reason; a later undo after ffmpeg exits sweeps it and
completes (exit 0).
Exit codes: 0 ok, 1 some items refused, 2 usage error.

--jobs N: verify+restore N items on threads (default 1 = serial). Items are
independent (targets are unique per plan); the journal lines are still
appended newest-first in the parent, so the journal is identical for any N
(C-PAR2 #163).

Write-ahead (#225): intentions of an interrupted apply run (`committing`
lines without a terminal) are resolved first - restored, adopted, or
reported. A restore interrupted after its last mutation but before its undo
line is adopted on retry (verified end state), so it is never reported as a
failure. Complete journals are identical for any N.
"""
import argparse
import concurrent.futures as cf
import json
import os
import secrets
import shutil
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import convio as io_  # noqa: E402
import medialib as ml  # noqa: E402


def same_dev(a, b):
    return os.stat(a).st_dev == os.stat(b).st_dev


# --------------------------------------------------------------------------- write-ahead journal (WAL, #225)
def _failed_after_committing_evidence(rec):
    """`failed` after `committing` still needs undo when the original may be
    parked in the backup or src is gone (unexpected exception after the
    mutation; review of #533)."""
    backup = rec.get("backup")
    if isinstance(backup, str) and os.path.lexists(backup):
        return True
    src = rec.get("src")
    return isinstance(src, str) and not os.path.lexists(src)


def uncovered_committing(records):
    """Last `committing` convert record per id with no later terminal
    (done/rejected/refused/kept) or undo (journal order).

    A `failed` terminal only clears the pending when there is no evidence of
    a half-done mutation (backup present / src gone)."""
    terms = io_.TERMINAL_STATUSES
    pend = {}
    for r in records:
        if r.get("op") == "convert" and r.get("id") is not None:
            if r.get("status") == "committing":
                pend[r["id"]] = r
            elif r.get("status") == "failed":
                rec = pend.get(r["id"])
                if rec is None or not _failed_after_committing_evidence(rec):
                    pend.pop(r["id"], None)
            elif r.get("status") in terms:
                pend.pop(r["id"], None)
        elif r.get("op") == "undo" and r.get("status") == "undone":
            pend.pop(r.get("id"), None)
    return list(pend.values())


def _sweep_encode_tmps(rec):
    """Remove ONLY this record's own interrupted-encode temps, proven by the
    unique 16-hex temp paths journaled in the `committing` record itself
    (SEC-CORE-08). Never derives a path from the old fixed
    `.<stem>.mcv-<id>.tmp.*` suffix, so a pre-existing user file matching
    that suffix is left untouched; recorded paths must be regular files in
    the target/sidecar folders and never symlinks.

    Returns None when every owned temp is gone (including one already
    removed before the sweep), or (path, err) for the first owned temp that
    still exists after the attempt. On Windows an ffmpeg child still holding
    the temp open makes os.remove fail; the caller must refuse and keep the
    intention open (#450) instead of journaling `undone`."""
    errors = {}
    for t in io_.owned_tmp_paths(rec):
        try:
            os.remove(t)
        except FileNotFoundError:
            continue  # already gone: success
        except OSError as e:
            errors[t] = e
    remaining = io_.owned_tmp_paths(rec)
    if not remaining:
        return None
    path = remaining[0]
    return path, errors.get(path, OSError("temporary encode file could not be removed"))


def _tmp_in_use_msg(failed):
    path, err = failed
    reason = getattr(err, "strerror", None) or str(err)
    return ("temporary encode file still in use, kept: %s (%s); "
            "wait for ffmpeg to finish and run undo again" % (path, reason))


def _output_hashes(rec):
    """Expected SHA-256 per output path, from the journal record (WAL3 #328)."""
    hashes = {}
    for p, h in rec.get("subtitle_sidecars") or []:
        if p and h:
            hashes[p] = h
    if rec.get("target") and rec.get("target_sha256"):
        hashes[rec["target"]] = rec["target_sha256"]
    return hashes


def _check_outputs(rec, paths, label="output"):
    """Verify every present output against its journaled SHA-256.

    An output with no journaled hash or a changed hash is never removed: the
    user may have edited it (WAL3 #328). Returns (ok, message).
    """
    hashes = _output_hashes(rec)
    for p in paths:
        if not p or not os.path.lexists(p):
            continue
        expected = hashes.get(p)
        if not expected:
            return False, "%s cannot be verified (no SHA-256 in the journal), kept: %s" % (label, p)
        if not os.path.isfile(p) or io_.sha256_file(p) != expected:
            return False, "%s changed since conversion, kept: %s" % (label, p)
    return True, ""


def _aside_for(target):
    """Unique parked path for a converted file that is restored over itself.

    `src == target` (replace-mode .mp4/.MP4) means the converted output sits at
    the original path; it is parked aside, the verified backup becomes the
    original, and the parked file is dropped only after the restore verifies.
    The random token keeps the parked name from colliding with an existing file.
    """
    d, name = os.path.split(target)
    for _ in range(100):
        p = os.path.join(d, ".%s.mcv-undo-%s.tmp" % (name, secrets.token_hex(8)))
        if not os.path.lexists(p):
            return p
    raise OSError("could not allocate a parked undo path for %s" % target)


def _restore_intention(rec, dry):
    """Restore one interrupted commit (worker: no prints, no journal writes).

    Returns (status, msg) with the undo_item protocol ("undone" journals one
    undo line; "noop" is silent; "refused" is reported). Verification rules:
    the backup must match the journaled src_sha256 before it becomes the
    original again; created outputs (target, planned sidecars) are removed
    only when their SHA-256 still matches the journal (WAL3 #328) and the
    original is intact or restored; unverifiable or user-changed outputs are
    kept and reported; user data is never overwritten.

    Replace mode with `src == target` (CONVERT-WAL-REPLACE-MP4 #467): the
    target path is the source itself, so its existence is not commit evidence.
    An intact source (SHA-256 == src_sha256) with no backup is the untouched
    pre-commit state; a verified backup with converted bytes at the shared
    path is the committed state (parked aside, restored, parked file dropped).
    """
    src, target, backup = rec["src"], rec["target"], rec.get("backup")
    mode = rec.get("mode", "replace")
    src_sha = rec.get("src_sha256")
    same = bool(target) and src == target
    side_paths = [p for p in (rec.get("sidecar_paths") or []) if p]
    if mode != "replace":
        if not os.path.lexists(src):
            return "refused", "original is gone, kept: %s" % (target or src)
        outs = ([target] if target else []) + side_paths
        outs = list(dict.fromkeys(outs))
        present = [p for p in outs if os.path.lexists(p)]
        ok, why = _check_outputs(rec, present)
        if not ok:
            return "refused", why
        if not present:
            # WAL3 (#328): beside counterpart of the WAL2 orphan fix - a kill
            # during the encode leaves only our .mcv-<id>.tmp file, no output
            # yet. Sweep it and resolve the intention as undone; the old noop
            # stayed silent forever and never journaled the resolution.
            if dry:
                return "dry", "would drop the orphan intention of %s" % rec["id"]
            bad = _sweep_encode_tmps(rec)
            if bad:
                return "refused", _tmp_in_use_msg(bad)
            return "undone", "interrupted before commit of %s (original untouched, nothing to remove)" % rec["id"]
        if dry:
            return "dry", "would remove %s (original untouched)" % ", ".join(present)
        for p in present:
            os.remove(p)
        # WAL3 review: a crash between link() and cleanup leaves the target
        # plus our own .mcv-<id>.tmp; sweep it now that the outputs are gone.
        bad = _sweep_encode_tmps(rec)
        if bad:
            return "refused", _tmp_in_use_msg(bad)
        return "undone", "removed %s (original untouched)" % (target or present[0])
    # replace mode: the backup is the only trustworthy copy of the original.
    if backup and os.path.isfile(backup):
        if not src_sha or io_.sha256_file(backup) != src_sha:
            return "refused", "backup changed, not restoring: " + backup
        bak_ok = True
    else:
        bak_ok = False
    src_ok = os.path.isfile(src) and src_sha and io_.sha256_file(src) == src_sha
    tgt = target and os.path.lexists(target)
    if not bak_ok and src_ok and (not tgt or same):
        # The commit never started (or fully rolled back): nothing to do.
        # WAL2 (#291): a pre-encode kill leaves exactly this state - the
        # intention journaled, src intact, no backup/target yet. Report it as
        # undone (work done: orphan intention resolved) instead of noop, so a
        # second undo pass after the pre-commit sweep no longer reports a
        # false "backup is missing" refusal with exit 1. Also sweep our own
        # interrupted-encode temps (.<stem>.mcv-<id>.tmp.mp4/.mks), which are
        # proof of an interrupted run of THIS id, never user data. WAL3
        # (#328): planned sidecars are removed only when their SHA-256 still
        # matches the journal (never a user-changed file).
        # #467: with src == target the shared path exists as the intact
        # original; it is still the untouched branch, not a missing backup.
        ok, why = _check_outputs(rec, side_paths, "subtitle sidecar")
        if not ok:
            return "refused", why
        present_side = [p for p in side_paths if os.path.lexists(p)]
        if dry:
            return "dry", "would drop the orphan intention of %s%s" % (
                rec["id"], "".join(" + " + p for p in present_side))
        for sp_ in present_side:
            os.remove(sp_)
        bad = _sweep_encode_tmps(rec)
        if bad:
            return "refused", _tmp_in_use_msg(bad)
        return "undone", "interrupted before commit of %s (original intact, nothing to restore)" % rec["id"]
    if not bak_ok:
        return "refused", "backup is missing, cannot restore: %s" % src
    if src_ok:
        # The original is intact: drop our redundant outputs (hash-verified).
        # #467: when src == target the shared path is the intact original,
        # never a redundant converted output.
        outs = ([target] if (tgt and not same) else []) + side_paths
        ok, why = _check_outputs(rec, outs)
        if not ok:
            return "refused", why
        if dry:
            return "dry", "would drop redundant outputs of %s" % src
        if tgt and not same:
            os.remove(target)
        for sp_ in side_paths:
            if os.path.lexists(sp_):
                os.remove(sp_)
        for old, new in rec.get("sidecars") or rec.get("sidecars_renamed") or []:
            d = os.path.dirname(src)
            o, n = os.path.join(d, old), os.path.join(d, new)
            if os.path.isfile(n) and not os.path.lexists(o):
                os.rename(n, o)
        if os.path.isfile(backup):
            os.remove(backup)
        bad = _sweep_encode_tmps(rec)
        if bad:
            return "refused", _tmp_in_use_msg(bad)
        return "undone", "removed redundant outputs of %s" % src
    if os.path.lexists(src) and not same:
        return "refused", "original changed since conversion, kept: %s" % src
    # The original is gone (or, for src == target, the shared path now holds
    # the converted bytes) and the backup is verified: restore it.
    outs = ([target] if tgt else []) + side_paths
    ok, why = _check_outputs(rec, outs)
    if not ok:
        return "refused", why
    if dry:
        return "dry", "would restore %s from backup" % src
    aside = None
    if tgt and src == target:
        aside = _aside_for(target)
        os.rename(target, aside)
    try:
        os.makedirs(os.path.dirname(src), exist_ok=True)
        if same_dev(os.path.dirname(backup), os.path.dirname(src)):
            os.rename(backup, src)
        else:
            shutil.copy2(backup, src)
            if io_.sha256_file(src) != src_sha:
                os.remove(src)
                raise OSError("restored copy failed verification")
            os.remove(backup)
        if io_.sha256_file(src) != src_sha:
            raise OSError("restored file does not match the original SHA-256")
    except OSError as e:
        if aside and os.path.exists(aside) and not os.path.lexists(target):
            os.rename(aside, target)
        return "refused", "restore failed, converted file kept: %s" % e
    if aside:
        os.remove(aside)
    elif tgt:
        os.remove(target)
    for sp_ in side_paths:
        if os.path.lexists(sp_):
            os.remove(sp_)
    for old, new in rec.get("sidecars") or rec.get("sidecars_renamed") or []:
        d = os.path.dirname(src)
        o, n = os.path.join(d, old), os.path.join(d, new)
        if os.path.isfile(n) and not os.path.lexists(o):
            os.rename(n, o)
    bad = _sweep_encode_tmps(rec)
    if bad:
        return "refused", _tmp_in_use_msg(bad)
    return "undone", "restored %s" % src


def _adopt_if_restored(rec, dry):
    """Adopt a restore that finished but was never journaled (WAL, #225).

    A converted file already gone while the original is intact (SHA-256
    against the done record) is the achieved end state - journaling `undone`
    for it is honest, reporting it as a failure is not. Leftover outputs of
    ours (subtitle sidecars, un-renamed sidecars) are finished first, but a
    sidecar is removed only when every present path's SHA-256 still matches
    the journal (WAL3 #328): the paths are deduplicated (both
    `subtitle_sidecars` and `sidecar_paths` name the same final `.mks`) and an
    edited or unverifiable sidecar is refused and kept, never deleted.
    Anything else is still refused. Returns None when the end state is NOT
    achieved.
    """
    src, target = rec["src"], rec["target"]
    if not (os.path.isfile(src) and rec.get("src_sha256")
            and io_.sha256_file(src) == rec["src_sha256"]):
        return None
    subs = [p for p, _h in rec.get("subtitle_sidecars") or []] + list(rec.get("sidecar_paths") or [])
    subs = list(dict.fromkeys(p for p in subs if p and os.path.lexists(p)))
    if subs:
        ok, why = _check_outputs(rec, subs, "subtitle sidecar")
        if not ok:
            return "refused", why
    d = os.path.dirname(src)
    renames = []
    for old, new in rec.get("sidecars") or rec.get("sidecars_renamed") or []:
        o, n = os.path.join(d, old), os.path.join(d, new)
        if os.path.isfile(n) and not os.path.lexists(o):
            renames.append((o, n))
    if dry:
        return "dry", "would adopt completed restore of %s%s" % (
            src, "".join(" + " + p for p in subs) if subs or renames else "")
    for p in subs:
        os.remove(p)
    for o, n in renames:
        os.rename(n, o)
    return "undone", "adopted completed restore of %s" % src


def _guarded_intention(rec, dry):
    """_restore_intention that never raises: one bad item is reported, the pass continues."""
    try:
        return _restore_intention(rec, dry)
    except Exception as e:  # noqa: BLE001 - reported by the caller
        return "refused", "restore failed: %s" % e


def _undo_recovered(rec, spec, dry):
    """Restore an original whose converted output was moved to another path.

    #533 recovery: `spec` maps the record to final_src (pre-organize path)
    and moved_output (where the converted bytes are now). Every path is
    verified by SHA-256 against the journal (original hash for the backup,
    converted hash for outputs); anything else is refused and kept.
    """
    src, target, backup = rec.get("src"), rec.get("target"), rec.get("backup")
    final = spec.get("final_src") if isinstance(spec, dict) else None
    moved = spec.get("moved_output") if isinstance(spec, dict) else None
    expected = rec.get("src_sha256")
    tsha = rec.get("target_sha256")
    if not final:
        return "refused", "recovery map entry has no final_src"
    if rec.get("mode", "replace") != "replace":
        return "refused", "recovery only applies to replace mode: %s" % rec.get("id")
    if rec.get("sidecars") or rec.get("subtitle_sidecars"):
        return "refused", "recovery with sidecar moves is manual: %s" % rec.get("id")
    if not backup or not os.path.isfile(backup):
        return "refused", "backup is missing: %s" % backup
    bsha = rec.get("backup_sha256") or expected
    if not expected or not bsha or io_.sha256_file(backup) != bsha:
        return "refused", "backup changed, not restoring: " + backup
    converted, originals, seen = [], [], set()
    for p in (final, moved, target, src):
        if not p or p in seen:
            continue
        seen.add(p)
        if not os.path.lexists(p):
            continue
        if not os.path.isfile(p) or os.path.islink(p):
            return "refused", "unexpected non-regular path, kept: " + p
        try:
            h = io_.sha256_file(p)
        except OSError as e:
            return "refused", "cannot verify, kept: %s (%s)" % (p, e)
        if h == expected:
            originals.append(p)
        elif tsha and h == tsha:
            converted.append(p)
        else:
            return "refused", "file changed since conversion, kept: " + p
    if final in originals:
        if dry:
            return "dry", "would adopt completed restore of %s" % final
        for p in converted:
            if os.path.lexists(p):
                try:
                    os.remove(p)
                except OSError:
                    pass
        try:
            os.remove(backup)
        except OSError:
            pass
        return "undone", "adopted completed restore of %s" % final
    if os.path.lexists(final) and final not in converted:
        return "refused", "original path is occupied: " + final
    if dry:
        return "dry", "would restore %s from backup (recovered moved output)" % final
    aside = None
    try:
        if final in converted:
            aside = _aside_for(final)
            os.rename(final, aside)
        os.makedirs(os.path.dirname(final), exist_ok=True)
        if same_dev(os.path.dirname(backup), os.path.dirname(final)):
            os.rename(backup, final)
        else:
            shutil.copy2(backup, final)
            if io_.sha256_file(final) != expected:
                os.remove(final)
                raise OSError("restored copy failed verification")
            os.remove(backup)
        if io_.sha256_file(final) != expected:
            raise OSError("restored file does not match the original SHA-256")
    except OSError as e:
        if aside and os.path.exists(aside) and not os.path.lexists(final):
            os.rename(aside, final)
        return "refused", "restore failed, converted file kept: %s" % e
    if aside:
        os.remove(aside)
    for p in converted:
        if p != final and os.path.lexists(p):
            try:
                os.remove(p)
            except OSError:
                pass
    if target and target not in seen and os.path.isfile(target):
        try:
            if tsha and io_.sha256_file(target) == tsha:
                os.remove(target)
        except OSError:
            pass
    return "undone", "restored %s from backup (recovered moved output)" % final


def undo_item(rec, dry, recovery=None):
    if recovery:
        return _undo_recovered(rec, recovery, dry)
    src, target, backup = rec["src"], rec["target"], rec.get("backup")
    if not os.path.isfile(target):
        adopted = _adopt_if_restored(rec, dry)
        if adopted is not None:
            return adopted
        return "refused", "converted file is gone: " + target
    if io_.sha256_file(target) != rec["target_sha256"]:
        return "refused", "converted file changed since conversion, kept: " + target
    subs = rec.get("subtitle_sidecars") or []  # [[path, sha256]] of extracted bitmap-subtitle .mks files
    for path, sha in subs:
        if not os.path.isfile(path):
            return "refused", "subtitle sidecar is gone: " + path
        if io_.sha256_file(path) != sha:
            return "refused", "subtitle sidecar changed since conversion, kept: " + path
    if rec["mode"] == "beside":
        if dry:
            return "dry", "would remove %s%s" % (target, "".join(" + " + p for p, _h in subs))
        os.remove(target)
        for path, _sha in subs:
            os.remove(path)
        return "undone", "removed %s (original untouched)" % target
    if not backup or not os.path.isfile(backup):
        return "refused", "backup is missing: %s" % backup
    if io_.sha256_file(backup) != rec["backup_sha256"]:
        return "refused", "backup changed, not restoring: " + backup
    if os.path.lexists(src) and src != target:
        return "refused", "original path is occupied: " + src
    if dry:
        return "dry", "would restore %s from backup" % src
    aside = None
    if src == target:  # same name (e.g. MP4 -> MP4): park the converted file, restore, then drop it
        aside = _aside_for(target)
        os.rename(target, aside)
    try:
        os.makedirs(os.path.dirname(src), exist_ok=True)
        if same_dev(os.path.dirname(backup), os.path.dirname(src)):
            os.rename(backup, src)
        else:
            shutil.copy2(backup, src)
            if io_.sha256_file(src) != rec["backup_sha256"]:
                os.remove(src)
                raise OSError("restored copy failed verification")
            os.remove(backup)
        if io_.sha256_file(src) != rec["src_sha256"]:
            raise OSError("restored file does not match the original SHA-256")
    except OSError as e:
        if aside and os.path.exists(aside) and not os.path.lexists(target):
            os.rename(aside, target)
        return "refused", "restore failed, converted file kept: %s" % e
    if aside:
        os.remove(aside)
    elif os.path.exists(target):
        os.remove(target)
    for path, _sha in subs:
        os.remove(path)
    for old, new in rec.get("sidecars", []):
        d = os.path.dirname(src)
        o, n = os.path.join(d, old), os.path.join(d, new)
        if os.path.isfile(n) and not os.path.lexists(o):
            os.rename(n, o)
    return "undone", "restored %s" % src


def undo_committing(rec, dry):
    """Restore what an interrupted commit left behind.

    The committing record proves apply.py reached commit(); anything restored
    here is hash-verified first. Anything unverifiable (a converted target the
    record cannot prove is ours, a changed backup) is REFUSED with an explicit
    message - never silently ignored, never deleted. Returns (status, message)
    like undo_item.
    """
    src, target, backup = rec["src"], rec["target"], rec.get("backup")
    expected = rec.get("src_sha256")
    if expected is None:
        return "refused", ("interrupted while committing (no src_sha256 in the journal record, "
                           "written by an older version); inspect by hand: %s" % rec["id"])
    subs = rec.get("subtitle_sidecars") or []  # [[path, sha256]] of extracted .mks sidecars
    for path, sha in subs:
        if os.path.isfile(path) and io_.sha256_file(path) != sha:
            return "refused", "subtitle sidecar changed since conversion, kept: " + path
    if rec.get("mode") == "beside" and not backup:
        # beside never moves the original: at most stray unverifiable outputs exist.
        stray = [p for p in [target] + [p for p, _h in subs] if os.path.lexists(p)]
        if dry:
            return "dry", "would inspect %s (interrupted commit, original untouched)" % target
        if stray:
            return "refused", ("interrupted while committing (beside); the original was never moved "
                               "but outputs exist that cannot be verified - inspect by hand: %s" % target)
        bad = _sweep_encode_tmps(rec)
        if bad:
            return "refused", _tmp_in_use_msg(bad)
        return "undone", "nothing was committed for %s (interrupted commit)" % rec["id"]
    if not backup or not os.path.isfile(backup):
        return "refused", "interrupted while committing; backup is missing: %s" % backup
    if io_.sha256_file(backup) != expected:
        return "refused", "interrupted while committing; backup changed, not restoring: " + backup
    if target != src and os.path.lexists(target):
        # placed by the crashed run, but the committing record carries no target
        # hash to prove it: restore nothing, refuse loudly instead of deleting it.
        return "refused", ("interrupted while committing; converted target exists but cannot be "
                           "verified - inspect by hand (remove it and re-run to restore): %s" % target)
    src_ok = os.path.isfile(src) and io_.sha256_file(src) == expected
    if not src_ok and os.path.lexists(src):
        # src==target holding the unverifiable converted file, or an occupant:
        # restoring would delete bytes we cannot prove are ours.
        return "refused", ("interrupted while committing; original path holds unverifiable "
                           "content - inspect by hand: %s" % src)
    if dry:
        if src_ok:
            return "dry", "would drop the redundant verified backup of %s" % src
        return "dry", "would restore %s from backup" % src
    if src_ok:
        # cross-volume crash window (backup copied, original removal pending):
        # both copies verify, so the redundant backup goes; re-run unblocked.
        os.remove(backup)
        for path, _sha in subs:
            if os.path.isfile(path):
                os.remove(path)
        bad = _sweep_encode_tmps(rec)
        if bad:
            return "refused", _tmp_in_use_msg(bad)
        return "undone", "original of %s already in place; redundant verified backup removed" % rec["id"]
    os.makedirs(os.path.dirname(src), exist_ok=True)
    try:
        if same_dev(os.path.dirname(backup), os.path.dirname(src)):
            os.rename(backup, src)
        else:
            shutil.copy2(backup, src)
            if io_.sha256_file(src) != expected:
                os.remove(src)
                raise OSError("restored copy failed verification")
            os.remove(backup)
        if io_.sha256_file(src) != expected:
            raise OSError("restored file does not match the original SHA-256")
    except OSError as e:
        return "refused", "restore of interrupted commit failed, backup kept: %s" % e
    for path, _sha in subs:
        if os.path.isfile(path):
            os.remove(path)
    bad = _sweep_encode_tmps(rec)
    if bad:
        return "refused", _tmp_in_use_msg(bad)
    return "undone", "restored %s from backup (interrupted commit)" % src


def _rename_sidecars_back(rec):
    """Undo only the sidecar renames of a released item (#553).

    The converted file stays (its original backup was permanently released),
    but the sidecars renamed with it belong back at their old names so an
    organizer undo can find and return them to the library. A sidecar that
    changed or collided is never overwritten: rename only when the old path is
    free and the renamed file exists. Idempotent.
    """
    changed = []
    d = os.path.dirname(rec.get("src") or "")
    for old, new in rec.get("sidecars") or rec.get("sidecars_renamed") or []:
        if not old or not new:
            continue
        o, n = os.path.join(d, old), os.path.join(d, new)
        if os.path.isfile(n) and not os.path.lexists(o):
            os.rename(n, o)
            changed.append([old, new])
    return changed


def main(argv=None):
    ml.fix_stdio()
    ap = argparse.ArgumentParser(allow_abbrev=False)  # #287: no --dry-r for --dry-run
    ap.add_argument("plan_dir")
    ap.add_argument("--only")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--jobs", type=int, default=1, metavar="N",
                    help="restore N items on threads (default 1 = serial); journal identical for any N")
    ap.add_argument("--recover-map", metavar="FILE",
                    help="consolidate #533 recovery: JSON map restoring moved converted outputs")
    a = ap.parse_args(sys.argv[1:] if argv is None else argv)
    recovery = {}
    if getattr(a, "recover_map", None):
        try:
            with open(a.recover_map, encoding="utf-8") as fh:
                data = json.load(fh)
            items = data.get("items") if isinstance(data, dict) else None
            if isinstance(items, dict):
                recovery = items
        except (OSError, ValueError) as e:
            ap.error("cannot read --recover-map %s: %s" % (a.recover_map, e))
    if a.jobs is None:
        a.jobs = 1
    if a.jobs < 1:
        ap.error("--jobs must be >= 1")
    plan_dir = a.plan_dir
    # SEC-CORE-04 (#393): never read/write a journal inside a Photos library.
    ml.refuse_if_photos_library(plan_dir, what="plan dir")
    if os.path.isfile(plan_dir):
        plan_dir = os.path.dirname(os.path.abspath(plan_dir))
    recs = io_.read_journal(plan_dir)
    for r in recs:
        if r.get("op") == "convert":
            ml.refuse_if_photos_library(r.get("src"), r.get("target"), r.get("backup"),
                                        *[p for p, _h in r.get("subtitle_sidecars") or []],
                                        *(r.get("sidecar_paths") or []), what="journal path")
    only = set(a.only.split(",")) if a.only else None
    # WAL (#225) pending pass first: intentions of an interrupted apply run
    # (newest first, like the normal pass). Each item is independent; success
    # journals one undo line, failure is reported and retried next time.
    ptodo = [r for r in uncovered_committing(recs) if not only or r["id"] in only]
    ptodo = list(reversed(ptodo))
    if a.jobs == 1 or not ptodo:
        pres = [_guarded_intention(r, a.dry_run) for r in ptodo]
    else:
        with cf.ThreadPoolExecutor(max_workers=min(a.jobs, len(ptodo)),
                                   thread_name_prefix="mcv-undo-wal") as ex:
            pres = list(ex.map(lambda r: _guarded_intention(r, a.dry_run), ptodo))
    refused = 0
    for rec, (status, msg) in zip(ptodo, pres):
        if status == "noop":
            continue
        print("[%s] %s: %s" % (rec["id"], status, msg))
        if status == "refused":
            refused += 1
        elif status == "undone" and not a.dry_run:
            io_.append_journal(plan_dir, {"op": "undo", "id": rec["id"], "status": "undone",
                                          "src": rec["src"], "target": rec["target"]})
    if not a.dry_run:
        for rec in [r for (r, (s, _m)) in zip(ptodo, pres) if s == "undone"]:
            if rec.get("backup") and rec.get("backup_root"):
                root = rec["backup_root"]
                # the default backup folder is removed too once empty; a user-chosen folder is kept
                stop = os.path.dirname(root) if os.path.basename(root) == "media-convert-backup" else root
                io_.remove_if_empty_upto(os.path.dirname(rec["backup"]), stop)
    recs = io_.read_journal(plan_dir)
    state = io_.item_state(recs)
    todo = [r for r in recs if r.get("op") == "convert" and r.get("status") == "done"
            and state.get(r["id"]) == "done" and (not only or r["id"] in only)]
    # items whose run was interrupted while committing (the original already sits
    # in media-convert-backup/): restored hash-verified by undo_committing, never ignored.
    committing = [r for r in recs if r.get("op") == "convert" and r.get("status") == "committing"
                  and state.get(r["id"]) == "committing" and (not only or r["id"] in only)]
    ordered = list(reversed(todo))  # newest first, like the serial loop below
    refused = 0
    rel = io_.release_states(recs)
    # Backward compatibility: older consolidate releases recorded the same
    # state in plans/04-convert/release.jsonl instead of the convert journal.
    legacy_rel = {}
    legacy_path = os.path.join(plan_dir, "release.jsonl")
    if os.path.isfile(legacy_path):
        try:
            with open(legacy_path, encoding="utf-8") as fh:
                for line in fh:
                    if not line.strip():
                        continue
                    try:
                        lr = json.loads(line)
                    except ValueError:
                        continue
                    if lr.get("op") == "release" and lr.get("id") is not None \
                            and lr.get("status") in ("releasing", "released"):
                        legacy_rel[str(lr["id"])] = lr
        except OSError:
            pass

    def _released(rec):
        """True when a release deleted this item's original backup (incl. kill during release)."""
        r = rel.get(rec.get("id")) or legacy_rel.get(str(rec.get("id")))
        if not r:
            return False
        if r.get("status") == "released":
            return True
        if r.get("status") == "releasing":
            b = rec.get("backup")
            return not (b and os.path.isfile(b))
        return False

    released_items = [r for r in ordered if _released(r)]
    ordered = [r for r in ordered if not _released(r)]
    for rec in released_items:
        print("[%s] released: original backup was released earlier; converted file stays"
              % rec["id"])
    if released_items:
        if len(released_items) == 1:
            print("1 item was released and stays converted")
        else:
            print("%d items were released and stay converted" % len(released_items))
    if not a.dry_run:
        for rec in released_items:
            changed = _rename_sidecars_back(rec)
            if changed:
                print("[%s] sidecar(s) renamed back to the pre-convert name" % rec["id"])

    def _note_undone(rec):
        io_.append_journal(plan_dir, {"op": "undo", "id": rec["id"], "status": "undone", "src": rec["src"],
                                      "target": rec["target"]})
        if rec.get("backup") and rec.get("backup_root"):
            root = rec["backup_root"]
            # the default backup folder is removed too once empty; a user-chosen folder is kept
            stop = os.path.dirname(root) if os.path.basename(root) == "media-convert-backup" else root
            io_.remove_if_empty_upto(os.path.dirname(rec["backup"]), stop)

    for rec in reversed(committing):  # oldest interrupted first; every restore is hash-verified
        status, msg = undo_committing(rec, a.dry_run)
        print("[%s] %s: %s" % (rec["id"], status, msg))
        if status == "refused":
            refused += 1
        elif status == "undone":
            _note_undone(rec)
    if a.jobs == 1 or not ordered:
        for rec in ordered:
            status, msg = undo_item(rec, a.dry_run, recovery.get(str(rec["id"])))
            print("[%s] %s: %s" % (rec["id"], status, msg))
            if status == "refused":
                refused += 1
            elif status == "undone":
                io_.append_journal(plan_dir, {"op": "undo", "id": rec["id"], "status": "undone", "src": rec["src"],
                                              "target": rec["target"]})
                if rec.get("backup") and rec.get("backup_root"):
                    root = rec["backup_root"]
                    # the default backup folder is removed too once empty; a user-chosen folder is kept
                    stop = os.path.dirname(root) if os.path.basename(root) == "media-convert-backup" else root
                    io_.remove_if_empty_upto(os.path.dirname(rec["backup"]), stop)
    else:
        # C-PAR2 #163: hashing (the slow part) runs on threads; the journal
        # and the prints still drain newest-first in the parent, so the
        # journal is identical for any --jobs.
        with cf.ThreadPoolExecutor(max_workers=min(a.jobs, len(ordered)),
                                   thread_name_prefix="mcv-undo") as ex:
            got = list(ex.map(lambda rec: undo_item(rec, a.dry_run,
                                                    recovery.get(str(rec["id"]))), ordered))
        for rec, (status, msg) in zip(ordered, got):
            print("[%s] %s: %s" % (rec["id"], status, msg))
            if status == "refused":
                refused += 1
            elif status == "undone":
                io_.append_journal(plan_dir, {"op": "undo", "id": rec["id"], "status": "undone", "src": rec["src"],
                                              "target": rec["target"]})
                if rec.get("backup") and rec.get("backup_root"):
                    root = rec["backup_root"]
                    stop = os.path.dirname(root) if os.path.basename(root) == "media-convert-backup" else root
                    io_.remove_if_empty_upto(os.path.dirname(rec["backup"]), stop)
    if not a.dry_run:
        io_.compact_covered_intentions(plan_dir)
        io_.write_mapping(plan_dir)
    print("%d item(s) %s, %d refused" % (len(ordered) + len(committing) - refused, "would be reverted" if a.dry_run else "processed", refused))
    return 1 if refused else 0


if __name__ == "__main__":
    sys.exit(main())
