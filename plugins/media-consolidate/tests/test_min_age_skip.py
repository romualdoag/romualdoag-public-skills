#!/usr/bin/env python3
"""#593 CONS-MIN-AGE-SKIP for media-consolidate: fail-before tests.

Covers:
1. A freshly touched file skipped by organize's --min-age is surfaced as a
   WARNING (counts + wait time) on `scan organize` and `dry-run organize`
   stdout, in the organize summary.txt and dryrun.txt, and recorded in state.
2. A sidecar written by an earlier pipeline stage (dedup --merge-metadata)
   is exempt from organize's --min-age: the keeper + XMP are planned, not
   skipped, and the consolidate state records the exemption.
3. pipeline_written_paths() only exempts files still byte-identical to their
   journal record (hand-edited sidecar / undone output are not exempt).

Run: python3 -I plugins/media-consolidate/tests/test_min_age_skip.py
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
PLUGIN = os.path.dirname(HERE)
SCRIPTS = os.path.join(PLUGIN, "skills", "media-consolidate", "scripts")
CON = os.path.join(SCRIPTS, "consolidate.py")
sys.path.insert(0, SCRIPTS)
import consolidate as con_mod  # noqa: E402

FF = ["ffmpeg", "-nostdin", "-hide_banner", "-v", "error", "-y"]
FAILED = []


def check(cond, msg, detail=""):
    if cond:
        print("ok   %s" % msg)
    else:
        FAILED.append(msg)
        print("FAIL %s %s" % (msg, detail))


def run(args, env=None):
    e = dict(os.environ)
    if env:
        e.update(env)
    return subprocess.run(args, capture_output=True, text=True, timeout=1200, env=e)


def con(*args, env=None):
    return run([sys.executable, "-I", CON] + list(args), env=env)


def ffmpeg(*args):
    p = run(FF + list(args))
    if p.returncode != 0:
        raise RuntimeError("ffmpeg failed: %s" % (p.stderr or "")[-400:])


def exif(*args):
    p = run(["exiftool", "-q", "-q", "-overwrite_original"] + list(args))
    if p.returncode != 0:
        raise RuntimeError("exiftool failed: %s" % (p.stdout + p.stderr)[-400:])


def jpg(path, dto):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    ffmpeg("-f", "lavfi", "-i", "testsrc=size=64x64:rate=1:duration=1",
           "-frames:v", "1", path)
    exif("-DateTimeOriginal=%s" % dto, "-CreateDate=%s" % dto, path)


def old_mtime(path, ago=3600):
    t = time.time() - ago
    os.utime(path, (t, t))


def token_of(proc):
    for line in (proc.stdout or "").splitlines():
        if line.startswith("CONFIRM TOKEN:"):
            return line.split(":", 1)[1].strip()
    return None


def read_state(state):
    with open(os.path.join(state, "consolidate.json"), encoding="utf-8") as fh:
        return json.load(fh)


def pw_paths(state):
    fn = getattr(con_mod, "pipeline_written_paths", None)
    return fn(state) if callable(fn) else []


def part_warning(base, xdg):
    root = os.path.join(base, "593-warn")
    src, dest, state = os.path.join(root, "src"), os.path.join(root, "dest"), \
        os.path.join(root, "state")
    old = os.path.join(src, "old_593.jpg")
    fresh = os.path.join(src, "fresh_593.jpg")
    jpg(old, "2020:01:02 10:00:00")
    old_mtime(old)
    jpg(fresh, "2021:02:03 11:00:00")  # fresh mtime
    p = con("init", "--state", state, "--source", src, "--dest", dest,
            "--tz", "America/Sao_Paulo", "--work-mode", "in-place",
            "--min-age", "10", "--skip", "repair", "--skip", "dedup",
            "--skip", "sensitive", "--skip", "convert", env={"XDG_CACHE_HOME": xdg})
    check(p.returncode == 0, "warn: init exits 0", p.stderr[-400:])
    if p.returncode != 0:
        return

    p = con("scan", "--state", state, "organize", env={"XDG_CACHE_HOME": xdg})
    check(p.returncode == 0, "warn: scan organize exits 0", p.stderr[-400:])
    out = p.stdout or ""
    check("WARNING:" in out and "still changing" in out and "wait until" in out
          and "1 file(s)" in out and "skipped_recent.txt" in out,
          "warn: scan organize stdout surfaces the min-age WARNING", out[-700:])
    check(os.path.basename(fresh) not in out,
          "warn: scan warning keeps counts only (no filename)")
    pdir = os.path.join(state, "plans", "03-organize")
    plan = json.load(open(os.path.join(pdir, "plan.json"), encoding="utf-8"))
    recent = plan.get("skipped_recent") or []
    ops = {os.path.abspath(o["src"]) for o in plan.get("operations") or []}
    check(len(recent) == 1 and recent[0].get("path") == os.path.abspath(fresh)
          and os.path.abspath(old) in ops and os.path.abspath(fresh) not in ops,
          "warn: organize plan lists the fresh skip and plans the old file",
          repr((recent, ops)))
    sr = os.path.join(pdir, "skipped_recent.txt")
    check(os.path.isfile(sr) and os.path.abspath(fresh) in
          open(sr, encoding="utf-8").read(),
          "warn: skipped_recent.txt lists the fresh path")
    summary = open(os.path.join(pdir, "summary.txt"), encoding="utf-8").read()
    check("WARNING:" in summary and "still changing" in summary
          and "wait until" in summary,
          "warn: organize summary.txt carries the WARNING", summary[-500:])
    st = read_state(state)
    rs = (st["stages"]["organize"].get("scan") or {}).get("recent_skipped") or {}
    check(rs.get("count") == 1 and rs.get("wait_until"),
          "warn: state scan records recent_skipped count + wait_until", repr(rs))

    p = con("dry-run", "--state", state, "organize", env={"XDG_CACHE_HOME": xdg})
    check(p.returncode == 0, "warn: dry-run organize exits 0", p.stderr[-400:])
    out = p.stdout or ""
    check("WARNING:" in out and "still changing" in out and "wait until" in out
          and "1 file(s)" in out,
          "warn: dry-run organize stdout surfaces the WARNING", out[-700:])
    check(os.path.basename(fresh) not in out,
          "warn: dry-run warning keeps counts only (no filename)")
    check(bool(token_of(p)), "warn: dry-run organize printed a CONFIRM TOKEN")
    dry = open(os.path.join(pdir, "dryrun.txt"), encoding="utf-8").read()
    check("WARNING:" in dry and "still changing" in dry,
          "warn: dryrun.txt keeps the WARNING", dry[-500:])
    st = read_state(state)
    rd = (st["stages"]["organize"].get("dry_run") or {}).get("recent_skipped") or {}
    check(rd.get("count") == 1, "warn: state dry_run records recent_skipped",
          repr(rd))


def part_pipeline_written(base, xdg):
    root = os.path.join(base, "593-merge")
    src, dest, state = os.path.join(root, "src"), os.path.join(root, "dest"), \
        os.path.join(root, "state")
    os.makedirs(src, exist_ok=True)
    keeper = os.path.join(src, "keeper_593.jpg")
    small = os.path.join(src, "small_593.jpg")
    # big keeper without GPS + smaller re-encode with GPS/date: dedup same tier,
    # --merge-metadata writes keeper_593.jpg.xmp (the sidecar under test).
    ffmpeg("-f", "lavfi", "-i", "testsrc2=size=1280x960", "-frames:v", "1",
           "-q:v", "2", keeper)
    ffmpeg("-i", keeper, "-vf", "scale=640:480", "-frames:v", "1", "-q:v", "5", small)
    exif("-DateTimeOriginal=2001:02:03 04:05:06", keeper)
    exif("-DateTimeOriginal=2001:02:03 04:05:06",
         "-GPSLatitude=10.5", "-GPSLatitudeRef=N",
         "-GPSLongitude=20.5", "-GPSLongitudeRef=E", small)
    old_mtime(keeper)
    old_mtime(small)
    p = con("init", "--state", state, "--source", src, "--dest", dest,
            "--tz", "America/Sao_Paulo", "--work-mode", "in-place",
            "--min-age", "10", "--skip", "repair", "--skip", "sensitive",
            "--skip", "convert", env={"XDG_CACHE_HOME": xdg})
    check(p.returncode == 0, "merge: init exits 0", p.stderr[-500:])
    if p.returncode != 0:
        return

    p = con("scan", "--state", state, "dedup", "--no-social",
            env={"XDG_CACHE_HOME": xdg})
    check(p.returncode == 0, "merge: scan dedup exits 0", p.stderr[-500:])
    p = con("dry-run", "--state", state, "dedup", "--merge-metadata",
            env={"XDG_CACHE_HOME": xdg})
    check(p.returncode == 0, "merge: dry-run dedup --merge-metadata exits 0",
          p.stderr[-500:])
    dedup_dry_path = os.path.join(state, "plans", "02-dedup", "dryrun.txt")
    dedup_dry = (open(dedup_dry_path, encoding="utf-8").read()
                 if os.path.isfile(dedup_dry_path) else "")
    check("merge metadata into" in dedup_dry,
          "merge: dedup dry-run plans the keeper XMP", dedup_dry[-500:])
    tok = token_of(p)
    check(bool(tok), "merge: dedup dry-run printed a token")
    p = con("apply", "--state", state, "dedup", "--confirm", tok or "missing",
            env={"XDG_CACHE_HOME": xdg})
    check(p.returncode == 0, "merge: apply dedup exits 0", p.stderr[-500:])
    xmp = keeper + ".xmp"
    check(os.path.isfile(xmp), "merge: dedup wrote keeper_593.jpg.xmp")
    jpath = os.path.join(state, "plans", "02-dedup", "journal.jsonl")
    journal = open(jpath, encoding="utf-8").read() if os.path.isfile(jpath) else ""
    jrecs = [json.loads(x) for x in journal.splitlines() if x.strip()]
    check(any(r.get("action") == "xmp-merge"
              and os.path.normcase(r.get("xmp", "")) == os.path.normcase(xmp)
              for r in jrecs),
          "merge: dedup journal records the xmp-merge path", journal[-400:])
    check(os.path.isfile(xmp)
          and abs(os.stat(xmp).st_mtime - time.time()) < 300,
          "merge: sidecar mtime is fresh (within the min-age window)")

    # helper reads the live journal + SHA-256 of the sidecar
    pw = pw_paths({"_state_dir": state})
    check(os.path.abspath(xmp) in pw,
          "merge: pipeline_written_paths includes the fresh XMP", repr(pw))

    # organize scan right after dedup: min-age 10 must not skip the sidecar/unit
    p = con("scan", "--state", state, "organize", "--accept-date-only",
            env={"XDG_CACHE_HOME": xdg})
    check(p.returncode == 0, "merge: scan organize exits 0", p.stderr[-500:])
    out = p.stdout or ""
    check("WARNING: organize skipped" not in out,
          "merge: organize scan has no min-age WARNING", out[-600:])
    pdir = os.path.join(state, "plans", "03-organize")
    plan = json.load(open(os.path.join(pdir, "plan.json"), encoding="utf-8"))
    srcs = {os.path.abspath(o["src"]) for o in plan.get("operations") or []}
    check(os.path.abspath(keeper) in srcs and os.path.abspath(xmp) in srcs,
          "merge: organize plans keeper + pipeline-written XMP", str(srcs))
    check(not plan.get("skipped_recent"),
          "merge: organize plan has no skipped_recent",
          repr(plan.get("skipped_recent")))
    summary = open(os.path.join(pdir, "summary.txt"), encoding="utf-8").read()
    check("WARNING:" not in summary,
          "merge: organize summary has no min-age WARNING", summary[-500:])
    pwlist = os.path.join(pdir, "pipeline_written.txt")
    check(os.path.isfile(pwlist) and os.path.abspath(xmp) in
          open(pwlist, encoding="utf-8").read(),
          "merge: consolidate passed pipeline_written.txt to organize")
    st = read_state(state)
    rec = st["stages"]["organize"].get("scan") or {}
    check(rec.get("pipeline_written") == 1 and not rec.get("recent_skipped"),
          "merge: state records pipeline_written=1 and no recent_skipped",
          repr(rec))

    # dry-run organize stays warning-free and tokenized
    p = con("dry-run", "--state", state, "organize", env={"XDG_CACHE_HOME": xdg})
    check(p.returncode == 0, "merge: dry-run organize exits 0", p.stderr[-500:])
    check("WARNING: organize skipped" not in (p.stdout or ""),
          "merge: dry-run organize has no min-age WARNING", (p.stdout or "")[-500:])
    check(bool(token_of(p)), "merge: dry-run organize printed a token")

    # a hand-edited sidecar is no longer byte-identical -> not exempt
    if os.path.isfile(xmp):
        with open(xmp, "ab") as fh:
            fh.write(b"\n<!-- edited -->\n")
        pw2 = pw_paths({"_state_dir": state})
        check(os.path.abspath(xmp) not in pw2,
              "merge: modified XMP is not exempt from min-age", repr(pw2))
    else:
        check(False, "merge: modified XMP is not exempt from min-age (no XMP)")


def part_repair_journal(base):
    root = os.path.join(base, "593-repair")
    state = os.path.join(root, "state")
    pdir = os.path.join(state, "plans", "01-repair")
    os.makedirs(pdir, exist_ok=True)
    out = os.path.join(root, "src", "clip_fixed.jpg")
    os.makedirs(os.path.dirname(out), exist_ok=True)
    with open(out, "wb") as fh:
        fh.write(b"fixed-bytes")
    import hashlib
    sha = hashlib.sha256(b"fixed-bytes").hexdigest()
    jpath = os.path.join(pdir, "journal.jsonl")
    with open(jpath, "w", encoding="utf-8") as fh:
        fh.write(json.dumps({"op": "repair", "status": "created",
                             "output": out, "output_sha256": sha}) + "\n")
    got = pw_paths({"_state_dir": state})
    check(os.path.abspath(out) in got,
          "repair: pipeline_written_paths includes live _fixed output", repr(got))
    with open(out, "ab") as fh:
        fh.write(b"changed")
    got2 = pw_paths({"_state_dir": state})
    check(os.path.abspath(out) not in got2,
          "repair: modified _fixed output is not exempt", repr(got2))
    with open(jpath, "a", encoding="utf-8") as fh:
        fh.write(json.dumps({"op": "undo", "status": "undone",
                             "output": out}) + "\n")
    got3 = pw_paths({"_state_dir": state})
    check(os.path.abspath(out) not in got3,
          "repair: undone output is not exempt", repr(got3))


def main():
    if shutil.which("ffmpeg") is None or shutil.which("exiftool") is None:
        print("SKIP: ffmpeg/exiftool not installed")
        return 0
    tmp = os.path.realpath(tempfile.mkdtemp(prefix="consolidate-593-"))
    xdg = os.path.join(tmp, "xdg-cache")
    os.environ["XDG_CACHE_HOME"] = xdg
    try:
        part_warning(tmp, xdg)
        part_pipeline_written(tmp, xdg)
        part_repair_journal(tmp)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    if FAILED:
        print("\n%d failure(s)" % len(FAILED))
        return 1
    print("\nall checks passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
