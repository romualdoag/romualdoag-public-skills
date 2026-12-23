#!/usr/bin/env python3
"""#646 SYSTEM-DIRS for media-consolidate.

Fail-before: walk_files/media_files/intake_items/_snapshot_media and archive
intake listed files inside `#recycle`, `@Recycle`, `#snapshot` and
`$RECYCLE.BIN` folders.
Run: python3 -I plugins/media-consolidate/tests/test_system_dirs.py
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
PLUGIN = os.path.dirname(HERE)
SCRIPTS = os.path.join(PLUGIN, "skills", "media-consolidate", "scripts")
CON = os.path.join(SCRIPTS, "consolidate.py")
sys.path.insert(0, SCRIPTS)
import consolidate as con_mod  # noqa: E402

FF = ["ffmpeg", "-nostdin", "-hide_banner", "-v", "error", "-y"]
FAILED = []
SYSTEM_DIRS = ("#recycle", "@Recycle", "#snapshot", "@Recently-Snapshot",
               "$RECYCLE.BIN", "System Volume Information", "lost+found")


def check(cond, msg, detail=""):
    if cond:
        print("ok   %s" % msg)
    else:
        FAILED.append(msg)
        print("FAIL %s %s" % (msg, detail))


def sh(cmd, env=None):
    e = dict(os.environ)
    if env:
        e.update(env)
    return subprocess.run(cmd, capture_output=True, text=True, env=e)


def con(*args, env=None):
    return sh([sys.executable, "-I", CON] + list(args), env=env)


def jpg(path, color="red"):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    p = sh(FF + ["-f", "lavfi", "-i", "color=c=%s:s=64x48" % color,
                 "-frames:v", "1", path])
    assert p.returncode == 0, p.stderr


def has_system_part(path):
    low = {n.lower() for n in SYSTEM_DIRS}
    return any(part.lower() in low
               for part in str(path).replace("\\", "/").split("/"))


def main():
    tmp = os.path.realpath(tempfile.mkdtemp(prefix="consolidate-646-"))
    env = {"XDG_CACHE_HOME": os.path.join(tmp, "xdg")}
    try:
        src = os.path.join(tmp, "src")
        keep = os.path.join(src, "normal", "keep.jpg")
        jpg(keep, "red")
        for i, name in enumerate(SYSTEM_DIRS):
            jpg(os.path.join(src, name, "copy%d.jpg" % i), "blue")
        jpg(os.path.join(src, "nested", "#recycle", "nested.jpg"), "green")
        lookalike = os.path.join(src, "#recycle-old", "look.jpg")
        jpg(lookalike, "yellow")

        check(con_mod._is_system_dir_name("#recycle")
              and not con_mod._is_system_dir_name("#recycle-old")
              and con_mod._is_system_member("Takeout/Google Fotos/#recycle/a.jpg"),
              "consolidate system-dir fallback matches the shared list")
        wf = [r.replace(os.sep, "/") for r, _s, _m in con_mod.walk_files([src])]
        check("normal/keep.jpg" in wf and "#recycle-old/look.jpg" in wf,
              "walk_files keeps normal and look-alike", str(wf))
        check(not any(has_system_part(r) for r in wf),
              "walk_files excludes system folders", str(wf))
        sd = []
        mf = con_mod.media_files([src])
        mf_rel = [os.path.relpath(p, src).replace(os.sep, "/") for p in mf]
        check(not any(has_system_part(r) for r in mf_rel),
              "media_files excludes system folders", str(mf_rel))
        if hasattr(con_mod.ml, "system_dir_info"):
            mf2 = con_mod.media_files([src], system_dirs=sd)
            info = con_mod.ml.system_dir_info(sd)
            check(not any(has_system_part(os.path.relpath(p, src)) for p in mf2)
                  and info["folders"] == len(SYSTEM_DIRS) + 1
                  and info["files"] == len(SYSTEM_DIRS) + 1,
                  "media_files records 8 system folders / 8 files", repr(info))
        snap = con_mod._snapshot_media([src])
        check(not any(has_system_part(k) for k in snap),
              "_snapshot_media excludes system folders", str(sorted(snap)))
        cfg = {"sources": [{"path": src, "label": "src"}], "min_age_minutes": 0}
        items, _sk = con_mod.intake_items(cfg)
        rels = [i["rel"].replace(os.sep, "/") for i in items]
        check(any(r.endswith("normal/keep.jpg") for r in rels)
              and any("#recycle-old/look.jpg" in r for r in rels)
              and not any(has_system_part(r) for r in rels),
              "intake_items excludes system folders, keeps look-alike", str(rels))

        zpath = os.path.join(tmp, "takeout-646.zip")
        with zipfile.ZipFile(zpath, "w") as zf:
            zf.write(keep, "Takeout/Google Fotos/Album/keep.jpg")
            zf.write(keep, "Takeout/Google Fotos/#recycle/old.jpg")
            zf.write(keep, "Takeout/Google Fotos/System Volume Information/sv.jpg")
        zitems, _zsk = con_mod._list_source_items(zpath, "zip", "archive", 0,
                                                  time.time(), False)
        zrels = [i["rel"].replace(os.sep, "/") for i in zitems]
        check(any(r.endswith("Album/keep.jpg") for r in zrels)
              and not any(has_system_part(r) for r in zrels),
              "zip intake skips system-folder members", str(zrels))

        state = os.path.join(tmp, "state")
        dest = os.path.join(tmp, "dest")
        work = os.path.join(tmp, "work")
        r = con("init", "--state", state, "--source", src, "--dest", dest,
                "--work", work, "--work-mode", "copy", "--min-age", "0",
                "--skip", "repair", "--skip", "dedup", "--skip", "convert",
                "--skip", "sensitive", env=env)
        check(r.returncode == 0, "init exits 0", r.stderr[-800:])
        r = con("scan", "--state", state, "intake", env=env)
        check(r.returncode == 0, "scan intake exits 0", r.stderr[-800:])
        pdir = os.path.join(state, "plans", "00-intake")
        with open(os.path.join(pdir, "plan.json"), encoding="utf-8") as fh:
            plan = json.load(fh)
        prels = [i["rel"].replace(os.sep, "/") for i in plan["items"]]
        check(not any(has_system_part(p) for p in prels),
              "intake plan excludes system folders", str(prels))
        psd = plan.get("system_dirs") or {}
        check(psd.get("folders") == len(SYSTEM_DIRS) + 1
              and psd.get("files") == len(SYSTEM_DIRS) + 1,
              "intake plan records 8 skipped system folders / 8 files", repr(psd))
        summary = open(os.path.join(pdir, "summary.txt"), encoding="utf-8").read()
        check("system folders skipped: 8 folder(s), 8 media file(s)" in summary,
              "intake summary reports skipped system counts", summary[-400:])
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    if FAILED:
        print("\n%d failure(s)" % len(FAILED))
        return 1
    print("\nall checks passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
