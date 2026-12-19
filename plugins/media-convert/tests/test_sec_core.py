#!/usr/bin/env python3
"""SEC-CORE-HARDENING (#394) for media-convert: SEC-CORE-08/09.

Fail-before: the old undo sweep deleted any file matching the fixed
`.<stem>.mcv-<id>.tmp.*` suffix and could not sweep a journal-recorded unique
temp; the old SKILL omitted the ask-first gate and -VerifyOnly -Hwaccel.
Run: python3 -I plugins/media-convert/tests/test_sec_core.py
"""
import hashlib
import json
import os
import stat
import subprocess
import sys
import tempfile
import unittest.mock as mock

HERE = os.path.dirname(os.path.abspath(__file__))
PLUGIN = os.path.dirname(HERE)
SCRIPTS = os.path.join(PLUGIN, "skills", "media-convert", "scripts")
SKILL = os.path.join(PLUGIN, "skills", "media-convert", "SKILL.md")
FAILS = []
IO_REPARSE_TAG_MOUNT_POINT = 0xA0000003


class FakeStat:
    def __init__(self, **kw):
        self.__dict__.update(kw)


def fake_lstat_for(target, fake):
    """Patch os.lstat only for `target` (normalised abspath), real for the rest."""
    target = os.path.normcase(os.path.abspath(target))
    real = os.lstat

    def fake_lstat(path, *a, **k):
        try:
            key = os.path.normcase(os.path.abspath(os.fspath(path)))
        except TypeError:
            key = None
        if key == target:
            return fake
        return real(path, *a, **k)
    return mock.patch.object(os, "lstat", side_effect=fake_lstat)


def check(cond, msg):
    print("%s  %s" % ("ok  " if cond else "FAIL", msg))
    if not cond:
        FAILS.append(msg)


def run(script, *args, xdg=None):
    env = dict(os.environ)
    if xdg:
        env["XDG_CACHE_HOME"] = xdg
    p = subprocess.run([sys.executable, "-I", os.path.join(SCRIPTS, script)] + list(args),
                       capture_output=True, text=True, env=env)
    return p.returncode, p.stdout + p.stderr


def undo_case(tmp, rec, name):
    pd = os.path.join(tmp, name)
    os.makedirs(pd)
    with open(os.path.join(pd, "journal.jsonl"), "w", encoding="utf-8") as fh:
        fh.write(json.dumps(rec) + "\n")
    return run("undo.py", pd, "--jobs", "1", xdg=os.path.join(tmp, "xdg"))


def walk_reparse_loop_policy():
    """DEDUP-PATH-ALIAS (#415): convert's shared walk prunes junction dirs,
    loop/bind repeated identities and refuses a junction root (fake lstat is
    cross-platform; old walk only checked os.path.islink)."""
    sys.path.insert(0, SCRIPTS)
    import scan as cscan
    with tempfile.TemporaryDirectory(prefix="alias415-conv-") as tmp:
        root = os.path.join(tmp, "src")
        junc = os.path.join(root, "junc")
        os.makedirs(junc)
        with open(os.path.join(root, "ok.mp4"), "wb") as fh:
            fh.write(b"ok")
        with open(os.path.join(junc, "hidden.mp4"), "wb") as fh:
            fh.write(b"hidden")
        fake = FakeStat(st_mode=stat.S_IFDIR | 0o755, st_reparse_tag=IO_REPARSE_TAG_MOUNT_POINT,
                        st_dev=1, st_ino=2, st_nlink=1, st_size=0, st_mtime=0)
        with fake_lstat_for(junc, fake):
            listed = [p for _i, _r, k, p in cscan.walk([root], None) if k == "file"]
        check(any(p.endswith("ok.mp4") for p in listed),
              "PATH-ALIAS convert walk still yields regular videos")
        check(not any("hidden.mp4" in p or "junc" in p for p in listed),
              "PATH-ALIAS convert walk prunes a junction directory")

        root2 = os.path.join(tmp, "src2")
        loop = os.path.join(root2, "loop")
        os.makedirs(loop)
        with open(os.path.join(root2, "ok2.mp4"), "wb") as fh:
            fh.write(b"ok2")
        with open(os.path.join(loop, "inner.mp4"), "wb") as fh:
            fh.write(b"inner")
        real = os.lstat(root2)
        fake_loop = FakeStat(st_mode=stat.S_IFDIR | 0o755, st_reparse_tag=0,
                             st_dev=real.st_dev, st_ino=real.st_ino, st_nlink=1,
                             st_size=0, st_mtime=0)
        with fake_lstat_for(loop, fake_loop):
            listed2 = [p for _i, _r, k, p in cscan.walk([root2], None) if k == "file"]
        check(not any("inner.mp4" in p or "loop" in p for p in listed2),
              "PATH-ALIAS convert walk prunes a repeated directory identity")

        fake_root = FakeStat(st_mode=stat.S_IFDIR | 0o755,
                             st_reparse_tag=IO_REPARSE_TAG_MOUNT_POINT,
                             st_dev=1, st_ino=2, st_nlink=1, st_size=0, st_mtime=0)
        raised = False
        with fake_lstat_for(root, fake_root):
            try:
                list(cscan.walk([root], None))
            except SystemExit as e:
                raised = "junction" in str(e.code).lower()
        check(raised, "PATH-ALIAS convert walk refuses a junction scan root")


def main():
    sys.path.insert(0, SCRIPTS)
    import convio as io_
    with tempfile.TemporaryDirectory(prefix="sec394-convert-08-") as tmp:
        walk_reparse_loop_policy()
        lib = os.path.join(tmp, "lib")
        os.makedirs(lib)
        target = os.path.join(lib, "clip.mp4")
        plan = {"roots": [lib]}
        item = {"id": "c1", "root": 0, "target": "clip.mp4", "subtitle_sidecars": []}
        a = io_.new_item_tmp_info(plan, item)
        b = io_.new_item_tmp_info(plan, item)
        old_name = os.path.join(lib, ".clip.mcv-c1.tmp.mp4")
        check(a["tmp"] != b["tmp"] and a["tmp"] != old_name
              and os.path.basename(a["tmp"]).startswith(".clip.mcv-c1-")
              and os.path.basename(a["tmp"]).endswith(".tmp.mp4"),
              "SEC-CORE-08 convert allocates unique tokenized temp names, not the fixed suffix")
        legacy = old_name
        with open(legacy, "wb") as fh:
            fh.write(b"user-legacy-sentinel")
        rec_legacy = {"op": "convert", "id": "c1", "src": os.path.join(lib, "clip.mov"),
                      "target": target, "rule": "E1", "class": "reencode", "mode": "beside",
                      "tool_versions": {}, "backup": None, "backup_root": None,
                      "status": "committing", "src_sha256": "0" * 64,
                      "subtitle_sidecars": [], "sidecar_paths": [], "tmp": legacy}
        check(io_.owned_tmp_paths(rec_legacy) == [],
              "SEC-CORE-08 convert owned_tmp_paths rejects the legacy fixed suffix even if recorded")

        src = os.path.join(lib, "clip.mov")
        original = b"original-bytes-" * 50
        with open(src, "wb") as fh:
            fh.write(original)
        sha = hashlib.sha256(original).hexdigest()
        base = {"op": "convert", "id": "c1", "src": src, "target": target,
                "rule": "E1", "class": "reencode", "mode": "beside",
                "tool_versions": {}, "backup": None, "backup_root": None,
                "status": "committing", "src_sha256": sha,
                "subtitle_sidecars": [], "sidecar_paths": []}
        rc, text = undo_case(tmp, dict(base), "legacy-case")
        check(rc == 0 and os.path.isfile(legacy)
              and open(legacy, "rb").read() == b"user-legacy-sentinel",
              "SEC-CORE-08 convert undo never deletes a pre-existing legacy-suffix file (rc=%s): %s"
              % (rc, text[-200:]))
        owned = os.path.join(lib, ".clip.mcv-c1-0123456789abcdef.tmp.mp4")
        with open(owned, "wb") as fh:
            fh.write(b"our-interrupted-temp")
        rc, text = undo_case(tmp, dict(base, tmp=owned), "owned-case")
        check(rc == 0 and not os.path.lexists(owned) and os.path.isfile(src)
              and open(src, "rb").read() == original,
              "SEC-CORE-08 convert undo sweeps its journal-recorded unique owned temp (rc=%s): %s"
              % (rc, text[-200:]))

        # sidecar temps: owned recorded regular files are swept; legacy suffix is not
        item_s = {"id": "m1", "root": 0, "target": "clip.mp4",
                  "subtitle_sidecars": [{"name": "clip.por.mks", "stream_indices": [1]}]}
        info_s = io_.new_item_tmp_info(plan, item_s)
        side_real = info_s["sidecar_tmps"][0]
        with open(side_real, "wb") as fh:
            fh.write(b"side-temp")
        side_legacy = os.path.join(lib, ".clip.mcv-m1-0.tmp.mks")
        with open(side_legacy, "wb") as fh:
            fh.write(b"side-legacy")
        rec_s = {"op": "convert", "id": "m1", "src": src, "target": target,
                 "status": "committing", "mode": "replace", "sidecar_paths":
                 [os.path.join(lib, "clip.por.mks")], "tmp": info_s["tmp"],
                 "sidecar_tmps": [side_real]}
        got = io_.owned_tmp_paths(rec_s)
        check(got == [side_real] and side_legacy not in got,
              "SEC-CORE-08 convert sidecar temp ownership: recorded unique temp only")

        text = open(SKILL, encoding="utf-8").read()
        check("win-setup.ps1 -VerifyOnly -Hwaccel" in text
              and "ask the user first" in text.lower()
              and "non-`-VerifyOnly`" in text,
              "SEC-CORE-09 convert SKILL uses -VerifyOnly -Hwaccel and asks first before provisioning")
    print("%d failure(s)" % len(FAILS))
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
