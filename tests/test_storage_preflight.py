#!/usr/bin/env python3
"""Shared storage preflight tests (#526).

Synthetic files only. Uses the SPACE_PLAN_TEST_FREE / SPACE_PLAN_TEST_VOLUMES
seams to simulate free space and separate volumes without big files.
Covers: copy fits, only move fits, nothing fits, source/target on different
volumes (move is not a solution), unknown free space (never fits), missing
paths using the nearest existing parent, archive index uncompressed size,
zip/tgz handling, cloud placeholders counted separately, metadata-only
(no hashing/content reads), 1 GiB margin, text/JSON counts+bytes only
(no file names). Run: python3 -I tests/test_storage_preflight.py
Called from tests/test_medialib_real.py -> check_repo.py in CI.
"""
import json
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SHARED = os.path.join(ROOT, "shared")
sys.path.insert(0, SHARED)
import medialib as ml  # noqa: E402

GIB = ml.STORAGE_GIB


def _check(fail, name, cond, detail=""):
    if not cond:
        fail("%s: %s" % (name, detail) if detail else name)


def _env(free=None, volumes=None):
    env = dict(os.environ)
    env.pop("SPACE_PLAN_TEST_FREE", None)
    env.pop("SPACE_PLAN_TEST_VOLUMES", None)
    if free is not None:
        env["SPACE_PLAN_TEST_FREE"] = str(free)
    if volumes is not None:
        env["SPACE_PLAN_TEST_VOLUMES"] = json.dumps(volumes)
    return env


def storage_preflight_checks(fail, tmp):
    src = os.path.join(tmp, "src")
    dst = os.path.join(tmp, "dst")
    os.makedirs(src)
    os.makedirs(dst)
    f1 = os.path.join(src, "hidden_name_a.jpg")
    f2 = os.path.join(src, "hidden_name_b.jpg")
    with open(f1, "wb") as fh:
        fh.write(b"a" * 600)
    with open(f2, "wb") as fh:
        fh.write(b"b" * 400)

    old = os.environ.copy()
    try:
        # copy fits
        os.environ.update(_env(free=GIB + 5000))
        os.environ.pop("SPACE_PLAN_TEST_VOLUMES", None)
        r = ml.storage_preflight([f1, f2], dest=dst, mode="copy")
        _check(fail, "preflight: copy fits verdict", r["verdict"] == "fits" and r["fits"],
               repr(r["verdict"]))
        _check(fail, "preflight: per-volume source bytes/files",
               r["source_bytes"] == 1000 and r["source_files"] == 2,
               "%r/%r" % (r["source_bytes"], r["source_files"]))
        _check(fail, "preflight: per-volume need copy/move/replace",
               r["volumes"][0]["need_copy"] == 1000
               and r["volumes"][0]["need_move"] == 0
               and r["volumes"][0]["need_replace"] == 1000,
               repr(r["volumes"][0]))
        _check(fail, "preflight: per-volume free bytes/status and verdict",
               r["volumes"][0]["free_bytes"] == GIB + 5000
               and r["volumes"][0]["free_status"] == "known"
               and r["volumes"][0]["verdict"] == "fits"
               and r["volumes"][0]["missing_bytes"] == 0,
               repr(r["volumes"][0]))
        _check(fail, "preflight: 1 GiB margin enforced (need+margin <= free)",
               r["margin_bytes"] == GIB and r["missing_bytes"] == 0)

        # only move fits: free is above margin but below copy need + margin
        os.environ.update(_env(free=GIB + 100))
        r = ml.storage_preflight([f1, f2], dest=dst, mode="copy")
        _check(fail, "preflight: only-move verdict when copy does not fit",
               r["verdict"] == "only-move" and r["fits"] is False,
               repr((r["verdict"], r["fits"])))
        _check(fail, "preflight: only-move reports missing bytes for copy",
               r["missing_bytes"] == 900, repr(r["missing_bytes"]))
        _check(fail, "preflight: only-move per-volume verdict",
               r["volumes"][0]["verdict"] == "only-move"
               and r["volumes"][0]["need_move"] == 0
               and r["modes"]["move"]["fits"] is True)

        # nothing fits (even the 1 GiB margin for a 0-byte move fails)
        os.environ.update(_env(free=GIB - 1))
        r = ml.storage_preflight([f1, f2], dest=dst, mode="copy")
        _check(fail, "preflight: none verdict when neither copy nor move fits",
               r["verdict"] == "none" and r["volumes"][0]["verdict"] == "none",
               repr((r["verdict"], r["volumes"][0]["verdict"])))
        _check(fail, "preflight: none reports bytes missing",
               r["missing_bytes"] == 1001, repr(r["missing_bytes"]))

        # source and target on different volumes: move charges the target too
        os.environ.update(_env(free=GIB + 100,
                               volumes=[[src, "vol-src"], [dst, "vol-dst"]]))
        r = ml.storage_preflight([f1, f2], dest=dst, mode="copy")
        _check(fail, "preflight: different volumes detected",
               r["cross_volume"] is True, repr(r["cross_volume"]))
        _check(fail, "preflight: cross-volume move needs source size on target",
               r["needs"]["copy"] == 1000 and r["needs"]["move"] == 1000
               and r["verdict"] == "none",
               repr((r["needs"], r["verdict"])))
        _check(fail, "preflight: cross-volume note says move is not a solution",
               any("different volumes" in n and "move does not save space" in n
                   for n in r["notes"]), repr(r["notes"]))
        _check(fail, "preflight: cross-volume target volume only charged",
               any(v["volume"] == "vol-dst" and v["need_move"] == 1000
                   for v in r["volumes"]), repr(r["volumes"]))
        os.environ.update(_env(free=GIB + 5000,
                               volumes=[[src, "vol-src"], [dst, "vol-dst"]]))
        r = ml.storage_preflight([f1, f2], dest=dst, mode="copy")
        _check(fail, "preflight: cross-volume copy fits when target has room",
               r["verdict"] == "fits" and r["cross_volume"] is True)
        _check(fail, "preflight: move_saves_bytes is zero across volumes",
               r["move_saves_bytes"] == 0, repr(r["move_saves_bytes"]))

        # unknown free space is never fits
        os.environ.pop("SPACE_PLAN_TEST_VOLUMES", None)
        os.environ.update(_env(free="unknown"))
        r = ml.storage_preflight([f1, f2], dest=dst, mode="copy")
        _check(fail, "preflight: unknown free never fits",
               r["verdict"] == "none" and r["fits"] is False
               and r["missing_bytes"] is None,
               repr((r["verdict"], r["fits"], r["missing_bytes"])))
        _check(fail, "preflight: unknown free reported per volume",
               r["volumes"][0]["free_bytes"] is None
               and r["volumes"][0]["free_status"] == "unknown"
               and any("unknown" in n for n in r["notes"]), repr(r["volumes"][0]))

        # reading free space failing (network share) is unknown, not 0/fits
        os.environ.pop("SPACE_PLAN_TEST_FREE", None)
        real_usage = ml.shutil.disk_usage

        def boom(path):
            raise OSError("unreadable share")
        ml.shutil.disk_usage = boom
        try:
            r = ml.storage_preflight([f1, f2], dest=dst, mode="copy")
        finally:
            ml.shutil.disk_usage = real_usage
        _check(fail, "preflight: disk_usage OSError -> unknown -> never fits",
               r["verdict"] == "none" and r["volumes"][0]["free_status"] == "unknown",
               repr((r["verdict"], r["volumes"][0]["free_status"])))

        # paths that do not exist yet use the nearest existing parent
        os.environ.update(_env(free=GIB + 5000))
        new_dst = os.path.join(dst, "not", "created", "yet")
        r = ml.storage_preflight([f1], dest=new_dst, mode="copy")
        _check(fail, "preflight: nonexistent destination uses nearest existing parent",
               r["verdict"] == "fits" and r["volumes"][0]["free_bytes"] == GIB + 5000
               and r["volumes"][0]["need_copy"] == 600,
               repr(r["volumes"][0]))

        # metadata only: no hashing/opening file content
        real_sha = ml.sha256_file
        ml.sha256_file = lambda p: (_ for _ in ()).throw(AssertionError("hashed"))
        try:
            r = ml.storage_preflight([src], dest=dst, mode="copy")
        finally:
            ml.sha256_file = real_sha
        _check(fail, "preflight: metadata only (never hashes)",
               r["source_bytes"] == 1000 and r["source_files"] == 2,
               repr((r["source_bytes"], r["source_files"])))

        # cloud placeholders counted separately (and counted in the request)
        real_ph = ml.is_placeholder
        ml.is_placeholder = lambda path, st=None: os.path.basename(path) == "hidden_name_b.jpg"
        try:
            r = ml.storage_preflight([src], dest=dst, mode="copy")
        finally:
            ml.is_placeholder = real_ph
        _check(fail, "preflight: cloud placeholders counted separately",
               r["source_bytes"] == 600 and r["source_files"] == 1
               and r["placeholder_bytes"] == 400 and r["placeholder_files"] == 1
               and r["volumes"][0]["placeholder_bytes"] == 400
               and any("placeholder" in n for n in r["notes"]),
               repr((r["source_bytes"], r["source_files"], r["placeholder_bytes"])))

        # zip / tgz: uncompressed size from the archive index
        zpath = os.path.join(tmp, "pack.zip")
        with zipfile.ZipFile(zpath, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("a.bin", b"A" * 5000)
            zf.writestr("b.bin", b"B" * 3000)
        tpath = os.path.join(tmp, "pack.tgz")
        with tarfile.open(tpath, "w:gz") as tf:
            for name, blob in (("c.bin", b"C" * 4000), ("d.bin", b"D" * 1000)):
                info = tarfile.TarInfo(name)
                info.size = len(blob)
                import io
                tf.addfile(info, io.BytesIO(blob))
        zsize = os.path.getsize(zpath)
        tsize = os.path.getsize(tpath)
        r = ml.storage_preflight([zpath], dest=dst, mode="copy")
        _check(fail, "preflight: zip uses uncompressed index size",
               r["source_bytes"] == 8000 and r["source_files"] == 2
               and r["source_bytes"] > zsize, repr((r["source_bytes"], zsize)))
        r = ml.storage_preflight([tpath], dest=dst, mode="copy")
        _check(fail, "preflight: tgz uses uncompressed index size",
               r["source_bytes"] == 5000 and r["source_files"] == 2
               and r["source_bytes"] > tsize, repr((r["source_bytes"], tsize)))

        # replace keeps originals in backup: new space = estimated outputs
        os.environ.update(_env(free=GIB + 1500))
        r = ml.storage_preflight([{"path": f1, "size": 600, "output_bytes": 400}],
                                 dest=dst, backup=dst, mode="replace")
        _check(fail, "preflight: replace charges estimated outputs, not originals",
               r["needs"]["replace"] == 400 and r["verdict"] == "fits",
               repr((r["needs"], r["verdict"])))
        _check(fail, "preflight: replace note explains backup/no space freed",
               any("replace" in n and "backup" in n and "does not free space" in n
                   for n in r["notes"]), repr(r["notes"]))
        # backup on another drive: that drive also gets the originals
        backup2 = os.path.join(tmp, "backup2")
        os.makedirs(backup2)
        os.environ.update(_env(free=GIB + 1500,
                               volumes=[[src, "vol-src"], [dst, "vol-src"],
                                        [backup2, "vol-backup"]]))
        r = ml.storage_preflight([{"path": f1, "size": 600, "output_bytes": 400}],
                                 dest=dst, backup=backup2, mode="replace")
        _check(fail, "preflight: replace backup on another volume charges originals there",
               r["needs"]["replace"] == 1000
               and any(v["volume"] == "vol-backup" and v["need_replace"] == 600
                       for v in r["volumes"]), repr((r["needs"], r["volumes"])))

        # text and JSON output: counts/bytes only, no file names
        os.environ.update(_env(free=GIB + 5000))
        r = ml.storage_preflight([src], dest=dst, mode="copy")
        text = ml.storage_format_report(r)
        blob = json.dumps(r, sort_keys=True)
        _check(fail, "preflight: text and JSON never name files",
               all(name not in text and name not in blob
                   for name in ("hidden_name_a.jpg", "hidden_name_b.jpg", src, dst)),
               text[:300])
        _check(fail, "preflight: text shows copy and move costs",
               "copy needs" in text and "move needs" in text and "verdict:" in text)
        json.loads(blob)  # serialisable

        # CLI text and --json
        env = _env(free=GIB + 5000)
        p = subprocess.run([sys.executable, "-I", os.path.join(SHARED, "medialib.py"),
                            "storage-preflight", src, "--dest", dst, "--json"],
                           capture_output=True, text=True, env=env)
        _check(fail, "preflight CLI --json returns a parseable report",
               p.returncode == 0 and json.loads(p.stdout)["verdict"] == "fits",
               p.stderr[-300:])
        p2 = subprocess.run([sys.executable, "-I", os.path.join(SHARED, "medialib.py"),
                             "storage-preflight", src, "--dest", dst],
                            capture_output=True, text=True, env=env)
        _check(fail, "preflight CLI text is counts/bytes only",
               p2.returncode == 0 and "copy needs" in p2.stdout
               and "hidden_name_a.jpg" not in p2.stdout, p2.stderr[-300:])
        # CLI margin override shows only-move with tiny free
        p3 = subprocess.run([sys.executable, "-I", os.path.join(SHARED, "medialib.py"),
                             "storage-preflight", src, "--dest", dst,
                             "--margin-bytes", "1",
                             "--mode", "copy"],
                            capture_output=True, text=True,
                            env=_env(free=100))
        _check(fail, "preflight CLI reports only-move with short space",
               p3.returncode == 0 and "verdict: only-move" in p3.stdout,
               p3.stdout[-300:] + p3.stderr[-200:])
    finally:
        os.environ.clear()
        os.environ.update(old)


def run_all():
    failures = []
    tmp = tempfile.mkdtemp(prefix="storage-preflight-")
    try:
        storage_preflight_checks(failures.append, tmp)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    return failures


if __name__ == "__main__":
    bad = run_all()
    if bad:
        for msg in bad:
            print("FAIL: " + msg)
        print("test_storage_preflight: %d failure(s)" % len(bad))
        sys.exit(1)
    print("test_storage_preflight: all checks passed")
