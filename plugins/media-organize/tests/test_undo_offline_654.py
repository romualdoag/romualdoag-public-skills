#!/usr/bin/env python3
"""UNDO-OFFLINE (#654): undo with the library folder offline / a foreign file at
the target / pending records without verification.

Synthetic files only (no ffmpeg/exiftool needed: handcrafted plan.json).
Fail-before: the old undo.py treated a missing target as "already gone",
journaled `undo` and disarmed the journal (online undo reverted 0 files); move
mode never hashed the target; pending records carried no SHA-256, so undo moved
a foreign file to the original path.

Run: python3 -I plugins/media-organize/tests/test_undo_offline_654.py
"""
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPTS = os.path.join(ROOT, "skills", "media-organize", "scripts")
FAILED = []
CHECKS = 0


def check(cond, msg, detail=""):
    global CHECKS
    CHECKS += 1
    if cond:
        print("ok   %s" % msg)
    else:
        FAILED.append(msg)
        print("FAIL %s %s" % (msg, detail))


def run(args, env=None, ok=True):
    e = dict(os.environ)
    if env:
        e.update(env)
    p = subprocess.run([sys.executable, "-I"] + args, capture_output=True,
                       text=True, env=e)
    if ok and p.returncode != 0:
        raise RuntimeError(" ".join(args) + "\n" + p.stderr + p.stdout)
    return p


def snap(root):
    out = {}
    for dp, _dn, fn in os.walk(root):
        for name in fn:
            p = os.path.join(dp, name)
            with open(p, "rb") as fh:
                out[os.path.relpath(p, root)] = fh.read()
    return out


def recs(journal):
    if not os.path.isfile(journal):
        return []
    with open(journal, encoding="utf-8") as fh:
        return [json.loads(line) for line in fh if line.strip()]


def sha_bytes(data):
    return hashlib.sha256(data).hexdigest()


def world(root, name, files=None, subdir=None):
    """A tiny library + destination + handcrafted media-organize plan."""
    if files is None:
        files = {"a.jpg": b"AAAA-original", "a.xmp": b"<xmp>a</xmp>",
                 "b.jpg": b"BBBB-original"}
    lib = os.path.join(root, name + "-lib")
    dest = os.path.join(root, name + "-dest")
    out = os.path.join(root, name + "-out")
    base = os.path.join(lib, subdir) if subdir else lib
    os.makedirs(base)
    os.makedirs(dest)
    os.makedirs(out)
    for n, data in files.items():
        with open(os.path.join(base, n), "wb") as fh:
            fh.write(data)
    a = os.path.join(base, "a.jpg")
    ax = os.path.join(base, "a.xmp")
    b = os.path.join(base, "b.jpg")
    da = os.path.join(dest, "2020", "2020-01-01_120000.jpg")
    dax = os.path.join(dest, "2020", "2020-01-01_120000.xmp")
    db = os.path.join(dest, "2020", "2020-01-02_120000.jpg")
    ops = []
    for src, dst, group, role in ((a, da, "g0", "main"),
                                  (ax, dax, "g0", "sidecar"),
                                  (b, db, "g1", "main")):
        st = os.stat(src)
        ops.append({"group": group, "role": role, "src": src, "dst": dst,
                    "size": st.st_size, "mtime": st.st_mtime})
    plan = {"schema": 1, "tool": "media-organize", "created": "2026-01-01T00:00:00",
            "dest": dest, "sources": [lib], "operations": ops,
            "groups": [{"main": a, "date": {"datetime": "2020-01-01T12:00:00"}},
                       {"main": b, "date": {"datetime": "2020-01-02T12:00:00"}}]}
    plan_path = os.path.join(out, "plan.json")
    with open(plan_path, "w", encoding="utf-8") as fh:
        json.dump(plan, fh)
    return lib, dest, out, plan_path


def test_offline_copy(root, env):
    lib, dest, out, plan = world(root, "copy")
    before_lib, before_dest = snap(lib), snap(dest)
    r = run([os.path.join(SCRIPTS, "apply.py"), plan, "--mode", "copy",
             "--apply", "--jobs", "1"], env)
    check(r.returncode == 0, "copy apply succeeds")
    after_apply = snap(dest)
    journal = os.path.join(out, "journal.jsonl")
    off = dest + ".offline"
    os.rename(dest, off)
    r = run([os.path.join(SCRIPTS, "undo.py"), journal, "--jobs", "1"], env, ok=False)
    check(r.returncode != 0, "copy undo offline exits non-zero (#654)", r.stdout)
    check("missing" in r.stdout, "copy undo offline reports the missing root/target", r.stdout)
    check(not any(x.get("action") == "undo" for x in recs(journal)),
          "copy undo offline writes no undo record (journal stays armed)")
    check(snap(off) == after_apply, "copy undo offline leaves the destination untouched")
    check(snap(lib) == before_lib, "copy undo offline leaves the sources untouched")
    os.rename(off, dest)
    r = run([os.path.join(SCRIPTS, "undo.py"), journal, "--jobs", "1"], env)
    check(r.returncode == 0, "copy undo online after offline attempt exits 0", r.stdout)
    check(snap(dest) == before_dest and snap(lib) == before_lib,
          "copy undo offline then online restores everything")
    check(len([x for x in recs(journal) if x.get("action") == "undo"]) == 3,
          "copy undo online journals all three reverts")


def test_offline_move(root, env):
    lib, dest, out, plan = world(root, "move")
    before_lib, before_dest = snap(lib), snap(dest)
    r = run([os.path.join(SCRIPTS, "apply.py"), plan, "--mode", "move",
             "--apply", "--jobs", "1"], env)
    check(r.returncode == 0, "move apply succeeds")
    after_apply = snap(dest)
    journal = os.path.join(out, "journal.jsonl")
    off = dest + ".offline"
    os.rename(dest, off)
    r = run([os.path.join(SCRIPTS, "undo.py"), journal, "--jobs", "1"], env, ok=False)
    check(r.returncode != 0, "move undo offline exits non-zero (#654)", r.stdout)
    check("missing" in r.stdout, "move undo offline reports the missing root/target", r.stdout)
    check(not any(x.get("action") == "undo" for x in recs(journal)),
          "move undo offline writes no undo record (journal stays armed)")
    check(snap(off) == after_apply, "move undo offline leaves the destination untouched")
    check(snap(lib) == {}, "move undo offline leaves the source tree empty")
    os.rename(off, dest)
    r = run([os.path.join(SCRIPTS, "undo.py"), journal, "--jobs", "1"], env)
    check(r.returncode == 0, "move undo online after offline attempt exits 0", r.stdout)
    check(snap(dest) == before_dest and snap(lib) == before_lib,
          "move undo offline then online restores everything")


def test_missing_source_root(root, env):
    lib, dest, out, plan = world(root, "srcroot")
    before_lib = snap(lib)
    r = run([os.path.join(SCRIPTS, "apply.py"), plan, "--mode", "move",
             "--apply", "--jobs", "1"], env)
    check(r.returncode == 0, "source-root move apply succeeds")
    after_apply = snap(dest)
    journal = os.path.join(out, "journal.jsonl")
    off = lib + ".offline"
    os.rename(lib, off)
    r = run([os.path.join(SCRIPTS, "undo.py"), journal, "--jobs", "1"], env, ok=False)
    check(r.returncode != 0 and "missing" in r.stdout,
          "undo with the source root offline exits non-zero (#654)", r.stdout)
    check(not os.path.exists(lib), "source root offline: undo did not recreate the library path")
    check(snap(dest) == after_apply, "source root offline: destination untouched")
    check(not any(x.get("action") == "undo" for x in recs(journal)),
          "source root offline: journal stays armed")
    os.rename(off, lib)
    r = run([os.path.join(SCRIPTS, "undo.py"), journal, "--jobs", "1"], env)
    check(r.returncode == 0 and snap(lib) == before_lib and snap(dest) == {},
          "source root back: undo restores everything", r.stdout)


def test_foreign_file_at_target(root, env):
    lib, dest, out, plan = world(root, "foreign")
    before_lib = snap(lib)
    r = run([os.path.join(SCRIPTS, "apply.py"), plan, "--mode", "move",
             "--apply", "--jobs", "1"], env)
    check(r.returncode == 0, "foreign fixture apply succeeds")
    journal = os.path.join(out, "journal.jsonl")
    dst_a = os.path.join(dest, "2020", "2020-01-01_120000.jpg")
    src_a = os.path.join(lib, "a.jpg")
    original = before_lib["a.jpg"]
    foreign = b"FOREIGN-FILE-DO-NOT-MOVE"
    with open(dst_a, "wb") as fh:
        fh.write(foreign)
    r = run([os.path.join(SCRIPTS, "undo.py"), journal, "--jobs", "1"], env, ok=False)
    check(r.returncode != 0, "undo with a foreign file at the target exits non-zero", r.stdout)
    check("left in place" in r.stdout or "not our file" in r.stdout,
          "undo reports the foreign target as left in place", r.stdout)
    with open(dst_a, "rb") as fh:
        check(fh.read() == foreign, "foreign file at the target is untouched")
    check(not os.path.exists(src_a), "foreign target was not moved to the original path")
    check(not any(x.get("action") == "undo"
                  and os.path.abspath(x.get("dst", "")) == os.path.abspath(dst_a)
                  for x in recs(journal)), "foreign target record stays armed")
    # the real file returns: undo restores it
    with open(dst_a, "wb") as fh:
        fh.write(original)
    r = run([os.path.join(SCRIPTS, "undo.py"), journal, "--jobs", "1"], env)
    check(r.returncode == 0, "undo after the real target returns exits 0", r.stdout)
    with open(src_a, "rb") as fh:
        check(fh.read() == original, "real target restored after foreign detour")
    check(snap(dest) == {}, "destination empty after full undo")


def test_pending_hash_verification(root, env):
    # foreign file at dst + pending record carrying the original SHA-256: the
    # old code ignored the hash and moved the foreign file to src
    lib = os.path.join(root, "pend-lib")
    dest = os.path.join(root, "pend-dest")
    out = os.path.join(root, "pend-out")
    os.makedirs(lib)
    os.makedirs(os.path.join(dest, "2020"))
    os.makedirs(out)
    src = os.path.join(lib, "orig.jpg")
    dst = os.path.join(dest, "2020", "x.jpg")
    foreign = b"ANOTHER-RUN-PHOTO"
    with open(dst, "wb") as fh:
        fh.write(foreign)
    journal = os.path.join(out, "journal.jsonl")
    pend = {"action": "pending", "dir": "apply", "mode": "move", "group": "g0",
            "src": src, "dst": dst, "dest_root": dest,
            "sha256": sha_bytes(b"OUR-ORIGINAL"),
            "time": "2026-01-01T00:00:00"}
    with open(journal, "w", encoding="utf-8") as fh:
        fh.write(json.dumps(pend) + "\n")
    r = run([os.path.join(SCRIPTS, "undo.py"), journal, "--jobs", "1"], env, ok=False)
    check(r.returncode != 0, "pending with foreign dst exits non-zero (#654)", r.stdout)
    with open(dst, "rb") as fh:
        check(fh.read() == foreign, "pending undo leaves the foreign dst untouched")
    check(not os.path.exists(src), "pending undo did not move the foreign file to src")
    check(not any(x.get("action") == "undo" for x in recs(journal)),
          "pending foreign target stays armed")
    # legacy pending without a hash is never trusted to move a file
    journal2 = os.path.join(out, "journal_legacy.jsonl")
    legacy = dict(pend, sha256=None)
    del legacy["sha256"]
    with open(journal2, "w", encoding="utf-8") as fh:
        fh.write(json.dumps(legacy) + "\n")
    r = run([os.path.join(SCRIPTS, "undo.py"), journal2, "--jobs", "1"], env, ok=False)
    check(r.returncode != 0 and os.path.isfile(dst) and not os.path.exists(src),
          "legacy pending without SHA-256 is left alone", r.stdout)
    # matching hash: the interrupted move restores normally
    lib_b = os.path.join(root, "pend2-lib")
    dest_b = os.path.join(root, "pend2-dest")
    out_b = os.path.join(root, "pend2-out")
    os.makedirs(lib_b)
    os.makedirs(os.path.join(dest_b, "2020"))
    os.makedirs(out_b)
    src_b = os.path.join(lib_b, "orig.jpg")
    dst_b = os.path.join(dest_b, "2020", "x.jpg")
    ours = b"OUR-ORIGINAL"
    with open(dst_b, "wb") as fh:
        fh.write(ours)
    journal_b = os.path.join(out_b, "journal.jsonl")
    with open(journal_b, "w", encoding="utf-8") as fh:
        fh.write(json.dumps(dict(pend, src=src_b, dst=dst_b,
                                 dest_root=dest_b,
                                 sha256=sha_bytes(ours))) + "\n")
    r = run([os.path.join(SCRIPTS, "undo.py"), journal_b, "--jobs", "1"], env)
    check(r.returncode == 0, "pending with matching SHA-256 exits 0", r.stdout)
    with open(src_b, "rb") as fh:
        check(fh.read() == ours, "pending with matching SHA-256 restores the file")
    check(not os.path.exists(dst_b), "pending restore removes the dst")


def test_removed_source_folder(root, env):
    # copy undo only deletes the copy; a deleted source folder is not 'offline'
    lib, dest, out, plan = world(root, "copygone")
    before_dest = snap(dest)
    r = run([os.path.join(SCRIPTS, "apply.py"), plan, "--mode", "copy",
             "--apply", "--jobs", "1"], env)
    check(r.returncode == 0, "copygone apply succeeds")
    shutil.rmtree(lib)
    r = run([os.path.join(SCRIPTS, "undo.py"), os.path.join(out, "journal.jsonl"),
             "--jobs", "1"], env)
    check(r.returncode == 0 and snap(dest) == before_dest,
          "copy undo still reverts after the source folder is deleted", r.stdout)
    check(not os.path.exists(lib), "copy undo did not recreate the deleted source folder")
    # move undo recreates a deleted subgroup when the recorded source root exists
    lib, dest, out, plan = world(root, "movesub", subdir="album")
    before_lib = snap(lib)
    r = run([os.path.join(SCRIPTS, "apply.py"), plan, "--mode", "move",
             "--apply", "--jobs", "1"], env)
    check(r.returncode == 0, "movesub apply succeeds")
    shutil.rmtree(os.path.join(lib, "album"))
    r = run([os.path.join(SCRIPTS, "undo.py"), os.path.join(out, "journal.jsonl"),
             "--jobs", "1"], env)
    check(r.returncode == 0 and snap(lib) == before_lib and snap(dest) == {},
          "move undo recreates a deleted source subfolder", r.stdout)


def test_apply_prehash_failure_no_pending(root, env):
    if os.name == "nt" or (hasattr(os, "geteuid") and os.geteuid() == 0):
        return  # chmod cannot make a file unreadable here
    lib, dest, out, plan = world(root, "badread")
    victim = os.path.join(lib, "b.jpg")
    os.chmod(victim, 0)
    try:
        r = run([os.path.join(SCRIPTS, "apply.py"), plan, "--mode", "copy",
                 "--apply", "--jobs", "1"], env, ok=False)
        journal = os.path.join(out, "journal.jsonl")
        rs = recs(journal) if os.path.exists(journal) else []
        check(r.returncode != 0 and "cannot read source" in r.stdout,
              "apply refuses an unreadable source before mutating", r.stdout + r.stderr)
        check(not any(x.get("action") == "pending" for x in rs),
              "prehash failure leaves no pending intentions in the journal")
        check(snap(dest) == {}, "prehash failure copied nothing")
    finally:
        os.chmod(victim, 0o600)


def test_apply_pending_carries_hash(root, env):
    lib, dest, out, plan = world(root, "killhash")
    before_lib, before_dest = snap(lib), snap(dest)
    r = run([os.path.join(SCRIPTS, "apply.py"), plan, "--mode", "move",
             "--apply", "--jobs", "1"], dict(env, MEDIA_ORGANIZE_APPLY_KILL_AFTER="1"),
            ok=False)
    check(r.returncode == 1, "apply kill seam exits 1", r.stdout)
    journal = os.path.join(out, "journal.jsonl")
    rs = recs(journal)
    pend = [x for x in rs if x.get("action") == "pending"]
    check(bool(pend) and not any(x.get("action") == "apply" for x in rs),
          "killed apply leaves pending intentions only")
    want = {os.path.abspath(os.path.join(lib, n)): sha_bytes(d)
            for n, d in (("a.jpg", b"AAAA-original"),
                         ("a.xmp", b"<xmp>a</xmp>"),
                         ("b.jpg", b"BBBB-original"))}
    check(bool(pend) and all(
        x.get("sha256") == want.get(os.path.abspath(x.get("src", "")))
        for x in pend), "pending records carry the source SHA-256 (#654)",
        str([(x.get("src"), x.get("sha256")) for x in pend]))
    r = run([os.path.join(SCRIPTS, "undo.py"), journal, "--jobs", "1"], env)
    check(r.returncode == 0 and snap(lib) == before_lib and snap(dest) == before_dest,
          "undo restores a killed apply using the pending hashes", r.stdout)


def main():
    tmp = os.path.realpath(tempfile.mkdtemp(prefix="org-offline-654-"))
    env = {"XDG_CACHE_HOME": os.path.join(tmp, "xdg")}
    try:
        test_offline_copy(tmp, env)
        test_offline_move(tmp, env)
        test_missing_source_root(tmp, env)
        test_foreign_file_at_target(tmp, env)
        test_pending_hash_verification(tmp, env)
        test_removed_source_folder(tmp, env)
        test_apply_prehash_failure_no_pending(tmp, env)
        test_apply_pending_carries_hash(tmp, env)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    print("\nchecks: %d, failures: %d" % (CHECKS, len(FAILED)))
    if FAILED:
        for f in FAILED:
            print("FAIL:", f)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
