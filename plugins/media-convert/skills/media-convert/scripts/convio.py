"""Small I/O helpers shared by apply.py and undo.py (journal, hashing, file times)."""
import csv
import datetime as dt
import hashlib
import json
import os
import shutil
import subprocess
import sys
import time

JOURNAL = "journal.jsonl"
MAPPING = "mapping.csv"


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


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


def append_journal(plan_dir, rec):
    rec = dict(rec)
    rec.setdefault("time", now())
    with open(os.path.join(plan_dir, JOURNAL), "a", encoding="utf-8") as fh:
        fh.write(json.dumps(rec, sort_keys=True, ensure_ascii=False) + "\n")
        fh.flush()
        os.fsync(fh.fileno())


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


def latest_convert_records(plan_dir):
    """The last 'convert' record of every item with a terminal status (done, rejected,
    refused or failed), in journal order. Callers that only want measured items must
    filter on `verdicts` (refused/failed-before-measure records carry none)."""
    last = {}
    for r in read_journal(plan_dir):
        if r.get("op") == "convert" and r.get("status") in ("done", "rejected", "refused", "failed"):
            last[r["id"]] = r
    return list(last.values())


QUALITY_COLS = ["encoder", "frames", "sampled_segments", "ssim_mean", "ssim_min", "ssim_p1", "psnr_y_mean", "psnr_y_min", "psnr_y_p1",
                "vmaf", "vmaf_mean", "vmaf_hmean", "vmaf_min", "vmaf_p1", "remux_bit_exact", "error"]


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
