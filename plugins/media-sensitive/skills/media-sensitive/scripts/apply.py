#!/usr/bin/env python3
"""Apply the disposition the user chose for files flagged by scan.py. Dry run by default.

Usage:
  apply.py PLAN_DIR/plan.json --disposition rename|move|quarantine [--tiers sensitive[,review]]
           [--only review.csv] [--dest DIR] [--reference DIR ...] [--journal FILE] [--apply|--dry-run]
           [--jobs N] [--progress on|off]
  apply.py --purge-quarantine --journal FILE [--yes --confirm TOKEN]

Dispositions (the agent ALWAYS asks the user first; rename is the pre-selected suggestion):
  rename      <stem>.nsfw.<ext> in place; every unit member (sidecars, Live Photo partner) gets the
              same marker. Idempotent: a name that already carries the marker is left alone.
  move        DEST/_sensivel/YYYY/<name> (YYYY from the plan's capture date, else `sem-data`);
              a unit stays together. Folder permissions are inherited (no chmod).
  quarantine  DEST/_sensivel/_quarentena/<path relative to the scanned root>; reversible.

Selection: units of the plan whose tier is in --tiers (default: sensitive only), or exactly the rows
of --only (a review.csv edited by the user: rows whose `decision` column, wherever it sits in the
header, is `sensitive`, or every row if the file has neither a decision nor a label column; or a
labels.csv written by review_app.py: rows whose `label` column is `sensitive`). `safe` units are never touched.

Safety: dry run unless --apply (explicit --dry-run is the same, mutually exclusive with --apply); refuses the whole run if a selected file changed since the scan
(missing, size, mtime or SHA-256); refuses *.photoslibrary and --reference folders; never overwrites
(a unit with a target collision is refused and listed, other units proceed); every move/rename is
verified by SHA-256 and a failing unit is rolled back; journal.jsonl + mapping.csv are written next
to the plan; undo.py reverses it.

Write-ahead journal (#225): before the first move, one `pending` intention
record per file is appended and fsync'd; the normal `apply` records follow.
A kill/Ctrl+C mid-run leaves intentions without completions - undo.py
restores those files, and a re-run refuses until they are resolved. Covered
intentions are compacted away at the end, so a complete journal is
byte-identical for any --jobs N.

Permanent deletion is a separate command: --purge-quarantine. Without --yes it only lists and prints
a confirmation token. With --yes it also needs --confirm TOKEN (or typing the token when a terminal
is attached). It only ever deletes files the journal recorded as quarantined, still byte-identical.
Exit codes: 0 ok, 1 refused (stale plan, forbidden path, bad token), 2 usage, 3 some units refused.
"""
import argparse
import csv
import datetime as dt
import errno
import hashlib
import json
import os
import re
import secrets
import shutil
import sys
from concurrent.futures import ThreadPoolExecutor

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import exclusion  # noqa: E402
import medialib as ml  # noqa: E402

MARKER = ".nsfw"
FOLDER = "_sensivel"
QUARANTINE = "_quarentena"
NO_DATE = "sem-data"
TIERS = ("sensitive", "review")
EXIFTOOL_BATCH = 100  # files per `apply exiftool: batch i/k` line (reporting only)


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def now():
    return dt.datetime.now().isoformat(timespec="seconds")


def in_photoslibrary(path):
    return ml.is_in_photos_library(path)


def is_under(path, folder):
    # PATH-P11 / SEC-R02-01: realpath + NFC + casefold via the shared helper
    # (a reference folder spelled with different case/NFD bytes, or reached
    # through a symlink, still protects its files).
    return ml.path_inside(path, folder)


def record_boundary(path):
    """'\n' when the journal ends mid-record (torn append tail from a kill).

    Writers append one JSON line per record; without this the next valid
    record glues onto the torn fragment and is skipped on every later read
    (review of #464).
    """
    try:
        if os.path.getsize(path) <= 0:
            return ""
        with open(path, "rb") as fh:
            fh.seek(-1, os.SEEK_END)
            return "" if fh.read(1) == b"\n" else "\n"
    except OSError:
        return ""


def read_journal(path, warn=True):
    """Read journal.jsonl. A torn line (killed mid-append) or non-object line
    is skipped with a count-only warning, never fatal (same policy as the scan
    journal): every complete record, including earlier `pending` intentions,
    stays usable by apply/undo/purge/mapping."""
    if not os.path.exists(path):
        return []
    recs, torn = [], 0
    with open(path, "rb") as fh:
        for raw in fh:
            if not raw.strip():
                continue
            try:
                rec = json.loads(raw.decode("utf-8"))
            except (UnicodeDecodeError, ValueError):
                torn += 1
                continue
            if not isinstance(rec, dict):
                torn += 1
                continue
            recs.append(rec)
    if torn and warn:
        sys.stderr.write("warning: ignored %d torn journal line(s); complete records kept\n"
                         % torn)
    return recs


def live_records(recs):
    """apply records not yet undone or purged (matched by dst, newest wins)."""
    state = {}
    for r in recs:
        if r.get("action") == "apply":
            state[r["dst"]] = r
        elif r.get("action") in ("undo", "purge"):
            state.pop(r["dst"], None)
    return state


def write_mapping(journal):
    status = {}
    for r in read_journal(journal):
        if r.get("action") == "apply":
            status[r["dst"]] = ("applied", r)
        elif r.get("action") == "undo" and r["dst"] in status:
            status[r["dst"]] = ("undone", status[r["dst"]][1])
        elif r.get("action") == "purge" and r["dst"] in status:
            status[r["dst"]] = ("purged", status[r["dst"]][1])
    with open(os.path.join(os.path.dirname(journal), "mapping.csv"), "w", newline="", encoding="utf-8") as mf:
        w = csv.writer(mf)
        w.writerow(["original_path", "new_path", "sha256", "disposition", "time", "status"])
        for dst, (st, r) in status.items():
            w.writerow([r["src"], dst, r["sha256"], r["disposition"], r["time"], st])


# ---- naming ---------------------------------------------------------------------------------
def mark(name):
    """Insert .nsfw before the extension; a name already marked is returned unchanged."""
    stem, ext = os.path.splitext(name)
    if ext.lower() == MARKER or stem.lower().endswith(MARKER):
        return name
    return stem + MARKER + ext


def renamed_basenames(unit_files):
    """{path: new basename}. Sidecars named after a member's FULL name (IMG.jpg.xmp, IMG.jpg.json,
    IMG.jpg.supplemental-metadata.json) follow that member's marked name so the pairing survives."""
    members = [os.path.basename(f["path"]) for f in unit_files if f["role"] != "sidecar"]
    out = {}
    for f in unit_files:
        base = os.path.basename(f["path"])
        new = None
        if f["role"] == "sidecar":
            for m in sorted(members, key=len, reverse=True):
                if base.startswith(m + "."):
                    new = mark(m) + base[len(m):]
                    break
        out[f["path"]] = new or mark(base)
    return out


def capture_year(unit):
    d = unit.get("capture_date") or unit.get("date")
    if isinstance(d, dict):
        d = d.get("datetime")
    m = re.match(r"^(\d{4})-\d{2}", d) if isinstance(d, str) else None
    return m.group(1) if m else NO_DATE


def safe_rel(rel):
    rel = os.path.normpath(rel)
    if os.path.isabs(rel) or rel == ".." or rel.startswith(".." + os.sep):
        raise ValueError("unsafe relative path in plan: %s" % rel)
    return rel


def plan_targets(unit, disposition, dest):
    """[(file record, destination path)] for one unit."""
    files = unit["files"] + unit["sidecars"]
    if disposition == "rename":
        names = renamed_basenames(files)
        return [(f, os.path.join(os.path.dirname(f["path"]), names[f["path"]])) for f in files]
    if disposition == "move":
        base = os.path.join(dest, FOLDER, capture_year(unit))
        return [(f, os.path.join(base, os.path.basename(f["path"]))) for f in files]
    base = os.path.join(dest, FOLDER, QUARANTINE)
    return [(f, os.path.join(base, safe_rel(f["rel"]))) for f in files]


# ---- file operations ------------------------------------------------------------------------
def same_device(a, d):
    return ml.storage_same_volume(a, d)


def _link_noclobber(src, dst):
    """Atomically create dst as a second name of src; fails if dst exists. Returns False when the
    filesystem cannot hard-link (caller falls back to copying). FileExistsError propagates."""
    try:
        os.link(src, dst)
        return True
    except FileExistsError:
        raise
    except OSError as exc:
        # EINVAL covers Windows "not supported" errors 1/50 (no hard links on
        # FAT/exFAT-like filesystems); the winerror check is belt-and-braces.
        if (exc.errno in (errno.EPERM, errno.EXDEV, errno.ENOTSUP, errno.EOPNOTSUPP,
                          errno.EMLINK, errno.EACCES, errno.ENOSYS, errno.EINVAL)
                or getattr(exc, "winerror", None) in (1, 50)):
            return False
        raise


def _copy_excl(src, dst):
    with open(src, "rb") as fi, open(dst, "xb") as fo:
        shutil.copyfileobj(fi, fo, 1 << 20)
        fo.flush()
        os.fsync(fo.fileno())


TMP_MID = ".media-sensitive-"
TMP_SUFFIX = ".tmp"


def make_tmp_path(dst):
    """Unique tokenized temp name beside dst (SEC-R02-07 #493: never the old
    predictable `<dst>.media-sensitive-tmp` suffix)."""
    return dst + TMP_MID + secrets.token_hex(8) + TMP_SUFFIX


def is_own_tmp_path(dst, tmp):
    """True only for our tokenized temp name in dst's own directory."""
    if not isinstance(tmp, str) or not tmp:
        return False
    dst_dir = os.path.dirname(os.path.abspath(dst))
    tmp_dir = os.path.dirname(os.path.abspath(tmp))
    if dst_dir != tmp_dir:
        return False
    prefix = os.path.basename(dst) + TMP_MID
    base = os.path.basename(tmp)
    if not (base.startswith(prefix) and base.endswith(TMP_SUFFIX)):
        return False
    return len(base) > len(prefix) + len(TMP_SUFFIX)


def move_file(src, dst, digest, tmp=None):
    """Never overwrites (atomic: os.link fails if dst exists, even if it appears mid-run); verifies
    SHA-256 at the destination before the source is removed. Raises on failure.
    `tmp`: pre-recorded tokenized temp path (the pending journal entry owns it);
    without one, a fresh unique name is generated. Creation is always O_EXCL.
    Without hard links the verified temp is renamed into place (no second full copy);
    on the same volume a real no-overwrite rename is used directly."""
    ml.refuse_if_photos_library(src, what="source")
    ml.refuse_if_photos_library(dst, what="destination")
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    if os.path.lexists(dst):
        raise RuntimeError("target exists: %s" % dst)
    try:
        if same_device(src, os.path.dirname(dst)):
            if _link_noclobber(src, dst):
                if sha256(dst) != digest:
                    os.unlink(dst)
                    raise RuntimeError("SHA-256 differs after move: %s" % dst)
                os.unlink(src)
                return
            # Same volume without hard links (exFAT): a real no-overwrite
            # rename is the move itself and costs no copy at all.
            try:
                ml.no_replace_rename(src, dst)
            except FileExistsError:
                raise RuntimeError("target exists: %s" % dst)
            except OSError:
                pass  # rename flags unsupported here: fall through to the copy path
            else:
                if sha256(dst) != digest:
                    try:
                        ml.no_replace_rename(dst, src)
                    except OSError:
                        pass
                    raise RuntimeError("SHA-256 differs after move: %s" % dst)
                return
        if tmp is None:
            tmp = make_tmp_path(dst)
        elif not is_own_tmp_path(dst, tmp):
            raise RuntimeError("temporary path is not beside the target: %s" % tmp)
        try:
            _copy_excl(src, tmp)  # 'x': never reuses a stray tmp
        except FileExistsError:
            raise RuntimeError("temporary file exists: %s" % tmp)
        placed = False
        try:
            shutil.copystat(src, tmp)
            if sha256(tmp) != digest:
                raise RuntimeError("copy verification failed: %s" % src)
            if _link_noclobber(tmp, dst):
                placed = True
                os.unlink(tmp)
            else:
                # No hard links on the destination filesystem: rename the
                # verified temp instead of copying the source a second time.
                try:
                    ml.no_replace_rename(tmp, dst)
                    placed = True
                except FileExistsError:
                    raise RuntimeError("target exists: %s" % dst)
        finally:
            if not placed and os.path.lexists(tmp):
                try:
                    os.unlink(tmp)
                except OSError:
                    pass
        if sha256(dst) != digest:
            os.unlink(dst)  # we placed it just now
            raise RuntimeError("copy verification failed: %s" % src)
        os.unlink(src)
    except FileExistsError:
        raise RuntimeError("target exists: %s" % dst)


def prune_empty(folder, stop):
    d, stop = os.path.abspath(folder), os.path.abspath(stop)
    while d.startswith(stop.rstrip(os.sep) + os.sep) and os.path.isdir(d) and not os.listdir(d):
        os.rmdir(d)
        d = os.path.dirname(d)


# ---- selection ------------------------------------------------------------------------------
def _static_problem(p, excluded):
    """The part of the exclusion check that needs no exiftool: listed paths and
    HEIC/HEIF by extension or magic bytes. Returns the problem string or None.

    The HEIC/HEIF magic-bytes read never touches a cloud placeholder: headers
    of an evicted file would trigger the download (it is refused separately
    in preflight)."""
    if p in excluded or os.path.realpath(p) in excluded:
        return "excluded by the plan (%s), never touched: %s" % (exclusion.REASON, p)
    if exclusion.ext_of(p) in exclusion.HEIF_EXT:
        return "HEIC/HEIF file (%s), never touched: %s" % (exclusion.REASON, p)
    if os.path.isfile(p) and not ml.is_placeholder(p) and exclusion.heif_by_header(p):
        return "HEIC/HEIF file (%s), never touched: %s" % (exclusion.REASON, p)
    return None


def _live_candidates(paths, excluded):
    """MEDIA_EXT files with no static problem: the only ones worth an exiftool
    ContentIdentifier/MediaGroupUUID read (S-PAR2 batch).

    Cloud placeholders are never candidates: exiftool on one would trigger
    the download (they are refused separately in preflight)."""
    out = []
    for p in paths:
        if _static_problem(p, excluded) is None and p not in excluded \
                and os.path.realpath(p) not in excluded and os.path.isfile(p) \
                and exclusion.ext_of(p) in ml.MEDIA_EXT \
                and not ml.is_placeholder(p):
            out.append(p)
    return out


def fetch_live_meta(paths, excluded, batch_progress=None):
    """One batched exiftool pass over every candidate (S-PAR2: the old per-unit
    call spawned one exiftool per unit). Returns {abspath: row}. The merged dict
    is identical to per-unit calls (keyed by abspath); batching is reporting-only.
    batch_progress(i, total) fires after each batch (stderr lives with the caller)."""
    live = _live_candidates(paths, excluded)
    if not live or not shutil.which("exiftool"):
        return {}
    extra = ["-FileType", "-MIMEType", "-ContentIdentifier", "-MediaGroupUUID"]
    out = {}
    total = (len(live) + EXIFTOOL_BATCH - 1) // EXIFTOOL_BATCH
    for i in range(total):
        out.update(ml.exiftool_json(live[i * EXIFTOOL_BATCH:(i + 1) * EXIFTOOL_BATCH], extra=extra))
        if batch_progress is not None:
            batch_progress(i + 1, total)
    return out


def excluded_problems(paths, excluded, meta=None, batch_progress=None):
    """User rule: Live Photo/HEIC files are never touched. Checks the plan's `excluded` list and,
    independently, the file itself (extension, header, ContentIdentifier) in case the plan was edited.
    `meta` is a pre-fetched fetch_live_meta() dict (one batched pass for many units); without it a
    single batched pass over `paths` runs here, so one call behaves exactly like before."""
    probs = []
    for p in paths:
        s = _static_problem(p, excluded)
        if s is not None:
            probs.append(s)
    live = _live_candidates(paths, excluded)
    if live and shutil.which("exiftool"):
        if meta is None:
            meta = fetch_live_meta(paths, excluded, batch_progress)
        for p in live:
            m = meta.get(os.path.abspath(p)) or {}
            if exclusion.heic_reason(p, m) or exclusion.content_id(m):
                probs.append("Live Photo/HEIC content (%s), never touched: %s" % (exclusion.REASON, p))
    return probs


def select_units(plan, tiers, only):
    units = plan["units"]
    excluded = exclusion.excluded_paths(plan)
    if not only:
        return [u for u in units if u["tier"] in tiers]
    with open(only, newline="", encoding="utf-8") as fh:
        rows = list(csv.reader(fh))
    if not rows or "path" not in [h.strip().lower() for h in rows[0]]:
        sys.exit("--only: the CSV needs a header with a `path` column (review.csv or labels.csv)")
    header = [h.strip().lower() for h in rows[0]]
    pi = header.index("path")
    # review.csv edited by the user: the `decision` column decides, wherever it
    # sits in the header (a comment column added after it must never turn the
    # filter off and select every row); a labels.csv written by review_app.py
    # carries a `label` column with the same values, so it is accepted directly
    # (label==sensitive == decision==sensitive). A review.csv with neither
    # column keeps the old behaviour: every row is selected.
    dec = [i for i, h in enumerate(header) if h.startswith("decision")]
    if dec:
        di = dec[-1]
        wanted = [r[pi] for r in rows[1:]
                  if r and len(r) > max(pi, di) and r[di].strip().lower() == "sensitive"]
    elif "label" in header:
        li = header.index("label")
        wanted = [r[pi] for r in rows[1:]
                  if r and len(r) > max(pi, li) and r[li].strip().lower() == "sensitive"]
    else:
        wanted = [r[pi] for r in rows[1:] if r and len(r) > pi]
    by_main = {u["files"][0]["path"]: u for u in units}
    out = []
    for p in wanted:
        if p in excluded or os.path.realpath(p) in excluded:
            print("REFUSED - %s: %s is excluded and can never be applied" % (exclusion.REASON, p))
            sys.exit(1)
        if p not in by_main:
            sys.exit("--only: not a unit of this plan: %s" % p)
        if by_main[p]["tier"] == "safe":
            sys.exit("--only: refusing a `safe` unit: %s" % p)
        out.append(by_main[p])
    return out


def preflight(unit, journal_live, refs, pending_srcs=()):
    """Problems make the whole run refuse (nothing is changed).

    `pending_srcs` are sources explained by an interrupted run (#225): their
    missing/stale state is deferred to the write-ahead triage below, which
    refuses with an undo pointer when there is mutation evidence.

    A cloud placeholder evicted between scan and apply passes the stat checks
    below (same size/mtime): it is refused BEFORE any hash, because hashing
    one would trigger the cloud download."""
    problems = []
    by_src = {r["src"]: r for r in journal_live.values()}
    for f in unit["files"] + unit["sidecars"]:
        p = f["path"]
        if in_photoslibrary(p):
            problems.append("refusing a Photos library path: %s" % p)
        for ref in refs:
            if is_under(p, ref):
                problems.append("file is inside a reference folder (never touched): %s" % p)
        if p in by_src and os.path.exists(by_src[p]["dst"]) and not os.path.exists(p):
            continue  # applied by an earlier run
        if p in pending_srcs:
            continue  # explained by an interrupted run; the WAL triage decides
        if not os.path.exists(p):
            problems.append("missing since the scan (stale plan): %s" % p)
            continue
        st = os.stat(p)
        if st.st_size != f["size"] or st.st_mtime_ns != f["mtime_ns"]:
            problems.append("size/mtime changed since the scan (stale plan): %s" % p)
        elif ml.is_placeholder(p, st):
            problems.append("cloud placeholder not downloaded (evicted between "
                            "scan and apply - re-run scan.py after hydration): %s" % p)
        elif sha256(p) != f["sha256"]:
            problems.append("content changed since the scan (stale plan): %s" % p)
    return problems


# ---- purge ----------------------------------------------------------------------------------
def purge(a):
    if not a.journal:
        sys.exit("--purge-quarantine needs --journal FILE")
    journal = os.path.abspath(a.journal)
    ml.refuse_if_photos_library(a.journal, journal, what="--journal")
    live = live_records(read_journal(journal))
    cands, notes = [], []
    for dst, r in sorted(live.items()):
        if r.get("disposition") != "quarantine":
            continue
        root = r.get("quarantine_root")
        if not root or not is_under(dst, root) or in_photoslibrary(dst):
            notes.append("not inside the journal's quarantine folder, never deleted: %s" % dst)
        elif not os.path.isfile(dst):
            notes.append("already gone: %s" % dst)
        elif ml.is_placeholder(dst):
            # hashing it to prove intactness would trigger the cloud download:
            # never deleted on the strength of an unread file.
            notes.append("cloud placeholder not downloaded, never deleted: %s" % dst)
        elif sha256(dst) != r["sha256"]:
            notes.append("changed since quarantine, never deleted: %s" % dst)
        else:
            cands.append(dst)
    token = hashlib.sha256(("purge\n" + "\n".join("%s %s" % (d, live[d]["sha256"]) for d in cands)).encode(
        "utf-8", "surrogateescape")).hexdigest()[:8]
    print("quarantined files recorded in the journal and still intact: %d" % len(cands))
    for d in cands:
        print("  " + d)
    for n in notes:
        print("  note: " + n)
    if not cands:
        print("nothing to purge")
        return 0
    print("PERMANENT DELETION - this cannot be undone. Confirmation token: %s" % token)
    if not a.yes:
        print("Not deleted. To delete, re-run with --yes --confirm %s" % token)
        return 2
    given = a.confirm
    if given is None and sys.stdin.isatty():
        given = input("Type the token to confirm: ").strip()
    if given != token:
        print("REFUSED: missing or wrong confirmation token. Nothing was deleted.")
        return 1
    with open(journal, "a", encoding="utf-8") as jf:
        jf.write(record_boundary(journal))
        for d in cands:
            os.remove(d)
            jf.write(json.dumps({"action": "purge", "dst": d, "sha256": live[d]["sha256"], "time": now()},
                                ensure_ascii=False) + "\n")
            jf.flush()
            prune_empty(os.path.dirname(d), live[d]["quarantine_root"])
    write_mapping(journal)
    print("purged %d file(s); undo can no longer restore them" % len(cands))
    return 0


# ---- parallel apply ---------------------------------------------------------------------------
def _default_jobs():
    """Worker count when --jobs is omitted: every CPU (at least 1)."""
    try:
        n = os.cpu_count() or 1
    except NotImplementedError:
        n = 1
    return max(1, n)


def emit_progress(enabled, msg):
    """One stderr progress line (counters only, never paths): stdout and the
    journal are untouched, so `--progress on` and `off` produce byte-identical
    results. MEDIA_QUIET silences it like ml.progress."""
    if enabled and not os.environ.get(ml.QUIET_ENV):
        try:
            sys.stderr.write(msg + "\n")
            sys.stderr.flush()
        except (OSError, ValueError):
            pass


def apply_unit_pairs(u, pairs, tmp_paths=None):
    """Move every file of one unit; a failure rolls the unit back. Returns
    (done_pairs, None) or (None, error). No journal writes here: the caller
    drains workers in submission order and writes the journal serially, so the
    journal (and mapping.csv) is byte-identical for any --jobs N.
    `tmp_paths`: {dst: tokenized temp path} recorded in the pending entries."""
    done = []
    try:
        for f, d in pairs:
            tmp = (tmp_paths or {}).get(d)
            if tmp is None:
                move_file(f["path"], d, f["sha256"])
            else:
                move_file(f["path"], d, f["sha256"], tmp)
            done.append((f, d))
            _kill_hit()
    except Exception as e:  # noqa: BLE001 - roll the unit back
        try:
            for f, d in reversed(done):
                move_file(d, f["path"], f["sha256"])
        except Exception as re:  # noqa: BLE001 - a failed rollback must not escape the worker
            return None, RuntimeError("failed: %s; ROLLBACK FAILED: %s "
                                      "(unit left split, fix by hand)" % (e, re))
        return None, e
    return done, None


# ---- write-ahead journal (WAL, #225) -----------------------------------------------------------
# Every mutation is preceded by a durable `pending` intention record (flush +
# fsync BEFORE the first move) and followed by the normal `apply` record. A
# kill/Ctrl+C mid-run leaves `pending` lines without `apply`: undo.py restores
# those files, and a re-run refuses until they are resolved. Once every unit
# of a run completes, covered intentions are compacted away, so a complete
# journal is byte-identical for any --jobs N (and to the pre-WAL format).
KILL_AFTER_ENV = "MEDIA_SENSITIVE_APPLY_KILL_AFTER"
_kill_moved = 0


def _kill_after():
    """Test-only seam: kill the process after N moved files. Unset/invalid = off."""
    try:
        return max(0, int(os.environ.get(KILL_AFTER_ENV) or 0))
    except ValueError:
        return 0


def _kill_hit():
    """os._exit (no cleanup, like SIGKILL) once the kill budget is spent."""
    global _kill_moved
    want = _kill_after()
    if not want:
        return
    _kill_moved += 1
    if _kill_moved >= want:
        os._exit(1)


def uncovered_pendings(recs):
    """`pending` records with no later `apply`/`undo` for the same dst (journal order)."""
    seen = set()
    out = []
    for r in reversed(recs):
        if r.get("action") in ("apply", "undo") and r.get("dst"):
            seen.add(r["dst"])
        elif r.get("action") == "pending" and r.get("dst") and r.get("dst") not in seen:
            out.append(r)
    out.reverse()
    return out


def _pending_evidence(r):
    """Why a pending intention needs undo before any re-run (None = no trace).
    Only a tokenized temp registered in the pending record counts: the old
    predictable `<dst>.media-sensitive-tmp` suffix is never asserted as ours
    (SEC-R02-07 #493)."""
    if os.path.lexists(r["dst"]):
        return "target exists: %s" % r["dst"]
    if not os.path.exists(r["src"]):
        return "source is gone: %s" % r["src"]
    tmp = r.get("tmp")
    if isinstance(tmp, str):
        if is_own_tmp_path(r["dst"], tmp) and os.path.lexists(tmp):
            return "temporary file left behind: %s" % tmp
        return None
    # Legacy pending (no recorded temp): a leftover at the old fixed suffix is
    # evidence of an interrupted run, but it is not ours to delete (it may be
    # the user's file, SEC-R02-07). Keep the pending and let the user resolve
    # it before a re-run (review of #493).
    legacy = r["dst"] + ".media-sensitive-tmp"
    if os.path.lexists(legacy):
        return "legacy temporary path present (kept, not ours to delete): %s" % legacy
    return None


def compact_covered_pendings(journal):
    """Drop `pending` lines covered by a later apply/undo for the same dst, and
    any torn or non-object line left by a kill mid-append.

    Also drops `pending` lines with no filesystem trace (#292): a unit that
    failed and rolled back cleanly leaves intentions without completions, but
    `_pending_evidence` is None (target gone, source back, no registered tmp)
    so no undo is needed and a complete journal must not keep them as unresolved.

    Crash-safe: the rewrite goes to a temp file (flush + fsync) + atomic
    os.replace, so an interruption leaves the previous valid journal behind.
    Without a dropped line the file is left byte-identical.
    Returns the number of dropped lines (0 = file untouched)."""
    if not os.path.exists(journal):
        return 0
    indexed, torn = [], 0
    with open(journal, "rb") as fh:
        raw_lines = fh.readlines()
    for raw in raw_lines:
        if not raw.strip():
            continue
        try:
            ln = raw.decode("utf-8")
            r = json.loads(ln)
        except (UnicodeDecodeError, ValueError):
            torn += 1
            continue
        if not isinstance(r, dict):
            torn += 1
            continue
        indexed.append((ln, r))
    if not indexed and not torn:
        return 0
    seen, drop = set(), set()
    for i in range(len(indexed) - 1, -1, -1):
        _ln, r = indexed[i]
        if r.get("action") == "pending":
            if r.get("dst") in seen:
                drop.add(i)
        elif r.get("action") in ("apply", "undo") and r.get("dst"):
            seen.add(r["dst"])
    # #292: clean rollbacks leave `pending` without a terminal but with no
    # filesystem trace (target gone, source back, no tmp). They are resolved
    # (nothing for undo.py to restore) so a complete journal must not keep
    # them as unresolved. Pendings with evidence (torn kill, split rollback)
    # are kept: they still need undo before any re-run.
    for i, (_ln, r) in enumerate(indexed):
        if i in drop or r.get("action") != "pending" or not r.get("dst"):
            continue
        if r.get("dst") in seen:
            continue
        try:
            if _pending_evidence(r) is None:
                drop.add(i)
        except OSError:
            pass
    if not drop and not torn:
        return 0
    tmp = journal + ".wal-compact-tmp"
    with open(tmp, "w", encoding="utf-8", newline="") as fh:
        for i, (ln, _r) in enumerate(indexed):
            if i not in drop:
                fh.write(ln if ln.endswith("\n") else ln + "\n")
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, journal)
    if torn:
        sys.stderr.write("warning: dropped %d torn journal line(s) while compacting\n" % torn)
    return len(drop) + torn


# ---- main -----------------------------------------------------------------------------------
def main(argv=None):
    ml.fix_stdio()
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter,
                                 allow_abbrev=False)  # #287
    ap.add_argument("plan", nargs="?")
    ap.add_argument("--disposition", choices=("rename", "move", "quarantine"))
    ap.add_argument("--tiers", default="sensitive")
    ap.add_argument("--only")
    ap.add_argument("--dest")
    ap.add_argument("--reference", action="append", default=[])
    ap.add_argument("--journal")
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--purge-quarantine", action="store_true")
    ap.add_argument("--yes", action="store_true")
    ap.add_argument("--confirm")
    ap.add_argument("--jobs", type=int, default=None,
                    help="apply N units in parallel (default: CPUs; 1 = serial; "
                         "journal/mapping.csv byte-identical for any N)")
    ap.add_argument("--progress", choices=("on", "off"), default="on",
                    help="stderr progress lines (default: on); stdout/journal identical either way")
    a = ap.parse_args(argv)
    if a.purge_quarantine:
        return purge(a)
    if not a.plan or not a.disposition:
        ap.error("plan and --disposition are required (ask the user which disposition to use)")
    if a.apply and a.dry_run:
        ap.error("--apply and --dry-run are mutually exclusive")
    tiers = [t.strip() for t in a.tiers.split(",") if t.strip()]
    if not tiers or any(t not in TIERS for t in tiers):
        ap.error("--tiers accepts only: sensitive, review")
    refs = [os.path.abspath(r) for r in a.reference]
    dest = os.path.abspath(a.dest) if a.dest else None
    if a.disposition in ("move", "quarantine"):
        if not dest:
            ap.error("--dest is required for move and quarantine")
        ml.refuse_if_photos_library(a.dest, dest, what="--dest")
        if any(is_under(dest, r) for r in refs):
            sys.exit("refusing --dest inside a Photos library or a reference folder: %s" % dest)

    plan_path = os.path.abspath(a.plan)
    ml.refuse_if_photos_library(a.plan, plan_path, what="--plan")
    with open(plan_path, encoding="utf-8") as fh:
        plan = json.load(fh)
    if plan.get("tool") != "media-sensitive" or plan.get("schema") != 1:
        sys.exit("not a media-sensitive plan.json (schema 1)")
    refs += [os.path.abspath(r) for r in plan.get("settings", {}).get("references", [])]
    journal = os.path.abspath(a.journal) if a.journal else os.path.join(os.path.dirname(plan_path), "journal.jsonl")
    ml.refuse_if_photos_library(a.journal, journal, what="--journal")
    recs = read_journal(journal)
    live = live_records(recs)
    for r in live.values():
        ml.refuse_if_photos_library(r["src"], r["dst"], what="journal path")
    # WAL (#225): sources explained by an interrupted run (pending intentions
    # without apply) defer their missing/stale verdict to the triage below.
    pending_srcs = {r["src"] for r in uncovered_pendings(recs)
                    if r.get("dir") == "apply"}
    units = select_units(plan, tiers, a.only)
    jobs = _default_jobs() if a.jobs is None else a.jobs
    if jobs < 1:
        ap.error("--jobs must be >= 1")
    show = a.progress == "on"

    problems = []
    excl = exclusion.excluded_paths(plan)
    # S-PAR2 batch: one exiftool pass over every selected file (the old per-unit
    # call spawned one exiftool per unit); per-unit evaluation below reuses it.
    all_paths = [f["path"] for u in units for f in u["files"] + u["sidecars"]]
    live_meta = fetch_live_meta(
        all_paths, excl,
        (lambda i, n: emit_progress(show, "media-sensitive: apply exiftool: batch %d/%d" % (i, n)))
        if show else None)
    for u in units:
        problems += excluded_problems([f["path"] for f in u["files"] + u["sidecars"]], excl, meta=live_meta)
        problems += preflight(u, live, refs, pending_srcs)
    if problems:
        print("REFUSED - nothing was changed. Re-run scan.py if the plan is stale:\n  " + "\n  ".join(problems[:30]))
        if len(problems) > 30:
            print("  ... and %d more" % (len(problems) - 30))
        return 1

    refused, todo, claimed = [], [], {}
    for u in units:
        try:
            pairs = plan_targets(u, a.disposition, dest)
        except ValueError as e:
            refused.append((u, str(e)))
            continue
        # skip files already marked / already in place, and files moved by an earlier run
        pairs = [(f, d) for f, d in pairs if f["path"] != d and os.path.exists(f["path"])]
        keys = [d.casefold() for _, d in pairs]
        why = "two members of the unit map to the same target" if len(set(keys)) != len(keys) else None
        for (f, d), k in zip(pairs, keys):
            if os.path.lexists(d):
                why = "target already exists: %s" % d
            elif k in claimed:
                why = "target also wanted by another unit (%s): %s" % (claimed[k], d)
        if why:
            refused.append((u, why))
        elif pairs:
            for k in keys:
                claimed[k] = u["files"][0]["path"]
            todo.append((u, pairs))

    if a.disposition in ("move", "quarantine") and dest and todo:
        # STORAGE-MOVE (#524): only a cross-volume destination charges bytes;
        # check free space before the first move and refuse with the numbers.
        space_report = ml.storage_preflight(
            [{"path": f["path"], "size": f.get("size") or 0, "dst": d}
             for _u, pairs in todo for f, d in pairs],
            dest=dest, mode="move")
        if space_report["cross_volume"] and not space_report["fits"]:
            print("REFUSED - not enough free space on the destination volume; "
                  "nothing was changed:")
            print(ml.storage_format_report(space_report))
            return 1

    quarantine_root = os.path.join(dest, FOLDER, QUARANTINE) if a.disposition == "quarantine" else None
    if a.apply:
        # WAL triage (#225): intentions of an interrupted run that still touch
        # this run's units block the re-run until undo.py resolves them.
        sel_srcs, sel_dsts = set(), set()
        for u in units:
            try:
                pairs_u = plan_targets(u, a.disposition, dest)
            except ValueError:
                continue  # refused below, like the todo loop
            for f, d in pairs_u:
                sel_srcs.add(f["path"])
                sel_dsts.add(d)
        for r in uncovered_pendings(recs):
            if r.get("dir") != "apply":
                continue
            if r["src"] not in sel_srcs and r["dst"] not in sel_dsts:
                continue
            why = _pending_evidence(r)
            if why:
                print("REFUSED - interrupted run left %s recorded but not completed "
                      "(kill/Ctrl+C mid-apply). Nothing was changed.\n"
                      "Restore first: python3 -I undo.py %s" % (why, journal))
                return 1
    n_units = n_files = 0
    jf = open(journal, "a", encoding="utf-8") if a.apply else None
    if jf is not None:
        jf.write(record_boundary(journal))
    try:
        if not a.apply:
            for u, pairs in todo:
                for f, d in pairs:
                    print("[dry-run] %s %s -> %s" % (a.disposition, f["path"], d))
                n_units += 1
                n_files += len(pairs)
        else:
            # WAL (#225): the intention of every file is durable (flush +
            # fsync) BEFORE the first move, in plan order, for any --jobs N.
            # #493: each intention also records the exact tokenized temp path
            # the copy path may create, so undo can clean only its own temp.
            assert jf is not None  # --apply always opens the journal above
            tmp_paths = {}
            for u, pairs in todo:
                for f, d in pairs:
                    tmp_paths[d] = make_tmp_path(d)
                    rec = {"action": "pending", "dir": "apply", "disposition": a.disposition,
                           "unit": u["id"], "role": f["role"],
                           "src": f["path"], "dst": d, "sha256": f["sha256"],
                           "size": f["size"], "tmp": tmp_paths[d], "time": now()}
                    if dest:
                        rec["dest_root"] = os.path.join(dest, FOLDER)
                    if quarantine_root:
                        rec["quarantine_root"] = quarantine_root
                    jf.write(json.dumps(rec, ensure_ascii=False) + "\n")
            jf.flush()
            os.fsync(jf.fileno())
            # S-PAR2: workers move whole units in parallel; the main thread drains
            # them in submission order and writes the journal serially, so the
            # journal (and mapping.csv) is byte-identical for any --jobs N.
            if jobs > 1 and len(todo) > 1:
                with ThreadPoolExecutor(max_workers=min(jobs, len(todo)),
                                        thread_name_prefix="apply") as ex:
                    futs = [ex.submit(apply_unit_pairs, u, pairs, tmp_paths) for u, pairs in todo]
                    ordered = [f.result() for f in futs]
            else:
                ordered = [apply_unit_pairs(u, pairs, tmp_paths) for u, pairs in todo]
            for (u, pairs), (done, err) in zip(todo, ordered):
                if err is not None:
                    refused.append((u, "failed and rolled back: %s" % err))
                    continue
                for f, d in done:
                    rec = {"action": "apply", "disposition": a.disposition, "unit": u["id"], "role": f["role"],
                           "src": f["path"], "dst": d, "sha256": f["sha256"], "size": f["size"], "time": now()}
                    if dest:
                        rec["dest_root"] = os.path.join(dest, FOLDER)
                    if quarantine_root:
                        rec["quarantine_root"] = quarantine_root
                    jf.write(json.dumps(rec, ensure_ascii=False) + "\n")
                jf.flush()
                n_units += 1
                n_files += len(done)
                emit_progress(show, "media-sensitive: apply: [%d/%d] units" % (n_units, len(todo)))
            jf.flush()
            os.fsync(jf.fileno())
    finally:
        if jf:
            jf.close()
    if a.apply:
        compact_covered_pendings(journal)
        write_mapping(journal)
    print("%s: %d unit(s), %d file(s), disposition=%s" % ("applied" if a.apply else "would apply (dry run; add --apply)",
                                                           n_units, n_files, a.disposition))
    if a.apply:
        print("journal: %s  (undo: python3 -I undo.py %s)" % (journal, journal))
    if refused:
        print("REFUSED %d unit(s):" % len(refused))
        for u, why in refused:
            print("  %s: %s" % (u["files"][0]["path"], why))
        return 3
    return 0


if __name__ == "__main__":
    sys.exit(main())
