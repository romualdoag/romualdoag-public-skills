"""Small I/O helpers shared by apply.py and undo.py (journal, hashing, file times)."""
import csv
import datetime as dt
import hashlib
import json
import os
import re
import secrets
import shutil
import stat
import subprocess
import sys
import time

try:
    import fcntl as _fcntl
except ImportError:  # native Windows
    _fcntl = None
try:
    import msvcrt as _msvcrt
except ImportError:  # POSIX
    _msvcrt = None

JOURNAL = "journal.jsonl"
MAPPING = "mapping.csv"
# One shared terminal-status set: a convert record with any of these statuses
# finishes its item (intentions are compacted, rerun skips it, undo ignores it).
TERMINAL_STATUSES = ("done", "rejected", "refused", "failed", "kept")


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


# --------------------------------------------------------------------------- encode-temp ownership (SEC-CORE-08)
# Every encode temp name carries a per-run random 16-hex token and is created
# exclusively (O_EXCL). The path is journaled in the pending `committing`
# record, so undo can sweep ONLY this item's recorded, regular-file temp:
# pre-existing user files matching the old fixed suffix are never deleted.
def _stem_for(target):
    return os.path.splitext(os.path.basename(target))[0]


def new_item_tmp_info(plan, item):
    """Allocate fresh unique main/sidecar temp paths for one plan item."""
    root = plan["roots"][item["root"]]
    target = os.path.join(root, item["target"])
    folder = os.path.dirname(target)
    stem = _stem_for(target)
    for _ in range(100):
        token = secrets.token_hex(8)
        tmp = os.path.join(folder, ".%s.mcv-%s-%s.tmp.mp4" % (stem, item["id"], token))
        sides = []
        for n, g in enumerate(item.get("subtitle_sidecars") or []):
            final = os.path.join(root, g["name"])
            sides.append(os.path.join(os.path.dirname(final),
                                      ".%s.mcv-%s-%s-%d.tmp.mks" % (stem, item["id"], token, n)))
        if not any(os.path.lexists(p) for p in [tmp] + sides):
            return {"tmp": tmp, "sidecar_tmps": sides}
    raise RuntimeError("could not allocate a unique encode temp path for item %s" % item["id"])


def owned_tmp_paths(rec):
    """Existing regular-file temp paths recorded by THIS record and matching
    our unique naming scheme for its target/sidecars. Never derives a path
    from the old fixed `.mcv-<id>.tmp.*` suffix and never returns symlinks."""
    out = []
    target, rid = rec.get("target"), rec.get("id")
    if not isinstance(target, str) or not target or rid is None:
        return out
    stem = _stem_for(target)
    rid_s = re.escape(str(rid))
    stem_s = re.escape(stem)

    def ok(path, expected_dir, rx):
        if not isinstance(path, str) or not path:
            return None
        try:
            if os.path.normcase(os.path.abspath(os.path.dirname(path))) != \
                    os.path.normcase(os.path.abspath(expected_dir)):
                return None
        except (OSError, ValueError):
            return None
        if not rx.match(os.path.basename(path)):
            return None
        try:
            st = os.lstat(path)
        except OSError:
            return None
        if not stat.S_ISREG(st.st_mode) or stat.S_ISLNK(st.st_mode):
            return None
        return path

    tmp = ok(rec.get("tmp"), os.path.dirname(target),
             re.compile(r"^\.%s\.mcv-%s-[0-9a-f]{16}\.tmp\.mp4$" % (stem_s, rid_s)))
    if tmp:
        out.append(tmp)
    finals = rec.get("sidecar_paths") or []
    for n, t in enumerate(rec.get("sidecar_tmps") or []):
        if n >= len(finals) or not isinstance(finals[n], str) or not finals[n]:
            continue
        p = ok(t, os.path.dirname(finals[n]),
               re.compile(r"^\.%s\.mcv-%s-[0-9a-f]{16}-%d\.tmp\.mks$" % (stem_s, rid_s, n)))
        if p:
            out.append(p)
    return out


def now():
    return dt.datetime.now().isoformat(timespec="seconds")


# --------------------------------------------------------------------------- journal
def read_journal(plan_dir):
    p = os.path.join(plan_dir, JOURNAL)
    out = []
    if os.path.exists(p):
        with open(p, encoding="utf-8") as fh:
            for line in fh:
                if line.strip():
                    out.append(json.loads(line))
    return out


def _lock_journal(fd):
    """Cross-process exclusive lock on the journal descriptor (hybrid CPU/GPU
    worker pools share one journal and one lock). Best effort: a filesystem
    without locking support falls back to the atomic O_APPEND write."""
    try:
        if _fcntl is not None:
            _fcntl.flock(fd, _fcntl.LOCK_EX)
        elif _msvcrt is not None:
            os.lseek(fd, 0, os.SEEK_SET)
            _msvcrt.locking(fd, _msvcrt.LK_LOCK, 1)
    except OSError:
        pass


def _unlock_journal(fd):
    try:
        if _fcntl is not None:
            _fcntl.flock(fd, _fcntl.LOCK_UN)
        elif _msvcrt is not None:
            os.lseek(fd, 0, os.SEEK_SET)
            _msvcrt.locking(fd, _msvcrt.LK_UNLCK, 1)
    except OSError:
        pass


def append_journal(plan_dir, rec):
    """Append one record, durable before the caller mutates (WAL, #225).

    Crash-safe: a single os.write on an O_APPEND descriptor under one
    exclusive lock (atomic for small lines on POSIX/Windows, so pool workers
    and both hybrid pools can share the file) + fsync.
    """
    rec = dict(rec)
    rec.setdefault("time", now())
    blob = (json.dumps(rec, sort_keys=True, ensure_ascii=False) + "\n").encode("utf-8")
    fd = os.open(os.path.join(plan_dir, JOURNAL), os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o644)
    try:
        _lock_journal(fd)
        view = memoryview(blob)
        while view:
            n = os.write(fd, view)
            view = view[n:]
        os.fsync(fd)
        _unlock_journal(fd)
    finally:
        os.close(fd)


def item_state(records):
    """id -> last status ('done', 'undone', 'committing', 'rejected', ...), from the journal."""
    st = {}
    for r in records:
        if r.get("id") is None:
            continue
        if r.get("op") == "undo":
            if r.get("status") == "undone":
                st[r["id"]] = "undone"
        elif r.get("op") == "convert":
            st[r["id"]] = r.get("status")
    return st


def release_states(records):
    """id -> last release record ('releasing'|'released') of the current convert cycle.

    A later terminal convert record or an `undo` resets the state, so an item
    converted again after undo starts fresh. A `releasing` record whose backup
    is already gone means the release finished deleting and the final journal
    line was missed (kill during release); callers resolve that by checking the
    backup file.
    """
    rel = {}
    for r in records:
        rid = r.get("id")
        if r.get("op") == "release" and rid is not None:
            if r.get("status") in ("releasing", "released"):
                rel[rid] = r
        elif r.get("op") == "convert" and rid is not None and r.get("status") in TERMINAL_STATUSES:
            rel.pop(rid, None)
        elif r.get("op") == "undo" and rid is not None and r.get("status") == "undone":
            rel.pop(rid, None)
    return rel


def has_quality_warning(rec):
    """True when the record carries a quality warning (D4 WARN policy)."""
    if any(str(w).startswith("quality warning") for w in (rec.get("warnings") or [])):
        return True
    return (rec.get("verdicts") or {}).get("quality") == "warn"


def compact_covered_intentions(plan_dir):
    """Drop `committing` lines covered by a later terminal (WAL, #225).

    A complete run therefore journals exactly the terminal records in plan
    order - the pre-WAL format, byte-identical for any --jobs N. Uncovered
    intentions (interrupted items) always stay. Crash-safe: the rewrite goes
    to a temp file (flush + fsync) + atomic os.replace, so an interruption
    leaves the previous valid journal behind. Returns lines dropped (0 =
    file untouched).
    """
    path = os.path.join(plan_dir, JOURNAL)
    if not os.path.exists(path):
        return 0
    with open(path, encoding="utf-8") as fh:
        lines = fh.readlines()
    if not any('"committing"' in ln for ln in lines):
        return 0
    terms = TERMINAL_STATUSES
    indexed = [(ln, json.loads(ln)) for ln in lines if ln.strip()]
    if not indexed:
        return 0
    seen, drop = set(), set()
    for i in range(len(indexed) - 1, -1, -1):
        _ln, r = indexed[i]
        if r.get("op") == "convert" and r.get("id") is not None:
            if r.get("status") == "committing":
                if r["id"] in seen:
                    drop.add(i)
            elif r.get("status") in terms:
                seen.add(r["id"])
        elif r.get("op") == "undo" and r.get("status") == "undone" and r.get("id") is not None:
            seen.add(r["id"])
    if not drop:
        return 0
    tmp = path + ".wal-compact-tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        for i, (ln, _r) in enumerate(indexed):
            if i not in drop:
                fh.write(ln if ln.endswith("\n") else ln + "\n")
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, path)
    return len(drop)


def latest_convert_records(plan_dir):
    """The last 'convert' record of every item with a terminal status (done, rejected,
    refused, failed or kept), in journal order. Callers that only want measured items must
    filter on `verdicts` (refused/failed-before-measure/kept records carry none)."""
    last = {}
    for r in read_journal(plan_dir):
        if r.get("op") == "convert" and r.get("status") in TERMINAL_STATUSES:
            last[r["id"]] = r
    return list(last.values())


QUALITY_COLS = ["encoder", "frames", "sampled_segments", "ssim_mean", "ssim_min", "ssim_p1", "psnr_y_mean", "psnr_y_min", "psnr_y_p1",
                "vmaf", "vmaf_mean", "vmaf_hmean", "vmaf_min", "vmaf_p1", "remux_bit_exact", "frames_file", "error"]


def write_quality_csv(plan_dir):
    """quality.csv: one row per item that was measured (rebuilt from the journal, so resumed runs stay complete)."""
    rows = [r for r in latest_convert_records(plan_dir) if r.get("verdicts")]
    with open(os.path.join(plan_dir, "quality.csv"), "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["id", "src", "class", "status", "quality"] + QUALITY_COLS + ["messages"])
        for r in rows:
            m = r.get("metrics") or {}
            msgs = [x for x in (r.get("warnings") or []) if x.startswith("quality")] + \
                [x for x in (r.get("failures") or []) if x.startswith("quality")]
            w.writerow([r["id"], r["src"], r.get("class", ""), r["status"], r["verdicts"].get("quality", "")] +
                       [m.get(c, "") for c in QUALITY_COLS] + [" | ".join(msgs)])


def write_mapping(plan_dir):
    """mapping.csv: every converted (and not undone) file, old path -> new path."""
    recs = read_journal(plan_dir)
    state = item_state(recs)
    rows = [r for r in recs if r.get("op") == "convert" and r.get("status") == "done"
            and state.get(r["id"]) == "done"]
    with open(os.path.join(plan_dir, MAPPING), "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["id", "old_path", "new_path", "backup_path", "old_sha256", "new_sha256"])
        for r in rows:
            w.writerow([r["id"], r["src"], r["target"], r.get("backup") or "",
                        r["src_sha256"], r["target_sha256"]])


# --------------------------------------------------------------------------- file times
def stat_times(path):
    st = os.stat(path)
    bt = getattr(st, "st_birthtime", None)
    return {"mtime_ns": st.st_mtime_ns, "atime_ns": st.st_atime_ns,
            "birthtime_ns": int(bt * 1e9) if bt else None, "mode": st.st_mode & 0o7777}


def get_birth_second(path):
    """macOS: birth time as an integer epoch second, or None (Linux has no st_birthtime)."""
    bt = getattr(os.stat(path), "st_birthtime", None)
    return int(bt) if bt else None


def set_birthtime(path, birth_ns):
    """macOS: SetFile -d (second precision, local time). Returns 'ok' | 'skipped: ...' | 'failed: ...'.
    Linux: birth time cannot be set; reported, not failed."""
    if sys.platform != "darwin":
        return "skipped: birth time is not settable on this platform"
    if birth_ns is None:
        return "skipped: no birth time recorded"
    want = int(birth_ns // 1_000_000_000)
    if get_birth_second(path) == want:
        return "ok"
    sf = shutil.which("SetFile")
    if not sf:
        return "skipped: SetFile not found (xcode-select --install)"
    stamp = time.strftime("%m/%d/%Y %H:%M:%S", time.localtime(want))
    p = subprocess.run([sf, "-d", stamp, path], capture_output=True, text=True)
    if p.returncode != 0:
        return "failed: " + (p.stderr or "SetFile error").strip()
    return "ok" if get_birth_second(path) == want else "failed: birth time not applied"


def restore_times(path, rec):
    """Restore mtime/atime (ns), then birth time (macOS), then mtime again (setting a birth
    time can touch it). Returns a status dict."""
    atime = rec.get("atime_ns") or rec["mtime_ns"]
    os.utime(path, ns=(atime, rec["mtime_ns"]))
    birth = set_birthtime(path, rec.get("birthtime_ns"))
    os.utime(path, ns=(atime, rec["mtime_ns"]))
    return {"mtime": "ok" if os.stat(path).st_mtime_ns == rec["mtime_ns"] else "failed", "birthtime": birth}


def remove_if_empty_upto(d, stop):
    """Remove empty folder d and its empty parents, never `stop` itself or anything above."""
    d, stop = os.path.abspath(d), os.path.abspath(stop)
    while d.startswith(stop + os.sep) and os.path.isdir(d) and not os.listdir(d):
        os.rmdir(d)
        d = os.path.dirname(d)
