#!/usr/bin/env python3
"""#577 TAKEOUT-TRASH-ALBUM for media-consolidate.

Fail-before: init had no --takeout-trash question/config, intake/repair walked
the Takeout trash like media, report had no takeout_trash counts, sibling scans
got no --include-takeout-trash, and the changed-inputs warning carried no
counts/top folders.
Run: python3 -I plugins/media-consolidate/tests/test_takeout_trash.py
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


def check(cond, msg, detail=""):
    if cond:
        print("ok   %s" % msg)
    else:
        FAILED.append(msg)
        print("FAIL %s %s" % (msg, detail))


def sh(cmd, env=None):
    e = dict(os.environ)
    e["XDG_CACHE_HOME"] = os.environ.get("XDG_CACHE_HOME", "")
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


def token_of(proc):
    for line in (proc.stdout or "").splitlines():
        if line.startswith("CONFIRM TOKEN:"):
            return line.split(":", 1)[1].strip()
    return None


def main():
    tmp = os.path.realpath(tempfile.mkdtemp(prefix="consolidate-577-"))
    xdg = os.path.join(tmp, "xdg")
    env = {"XDG_CACHE_HOME": xdg}
    try:
        src = os.path.join(tmp, "src")
        keep = os.path.join(src, "Takeout", "Google Fotos", "Album", "keep.jpg")
        nested = os.path.join(src, "Takeout", "Google Fotos", "Album", "Nested",
                              "Lixeira", "nested.jpg")
        deleted = os.path.join(src, "Takeout", "Google Fotos", "Lixeira", "deleted.jpg")
        old = os.path.join(src, "Takeout", "Google Fotos", "Trash", "old.jpg")
        outside = os.path.join(src, "Lixeira", "outside.jpg")
        for p, color in ((keep, "red"), (nested, "white"), (deleted, "blue"),
                         (old, "green"), (outside, "yellow")):
            jpg(p, color)
        with open(deleted + ".json", "w", encoding="utf-8") as fh:
            fh.write("{}\n")

        ml = con_mod.ml
        base = os.path.join(tmp, "Takeout", "Google Fotos")
        for name in ("Trash", "Bin", "Lixeira", "Papelera", "Corbeille",
                     "Papierkorb", "Cestino"):
            check(ml.is_takeout_trash_dir(os.path.join(base, name)),
                  "locale trash folder %s detected" % name)
        check(ml.is_takeout_trash_dir(os.path.join(tmp, "Takeout", "Google Photos", "Bin")),
              "Google Photos root locale trash detected")
        check(not ml.is_takeout_trash_dir(os.path.join(tmp, "Lixeira")),
              "Lixeira outside a Takeout root is not trash")
        check(not ml.is_takeout_trash_dir(os.path.join(src, "Takeout", "Google Fotos",
                                                       "Album", "Nested", "Lixeira")),
              "nested Lixeira is not top-level Takeout trash")

        wf = [r.replace(os.sep, "/") for r, _s, _m in con_mod.walk_files([src])]
        check("Takeout/Google Fotos/Lixeira/deleted.jpg" not in wf
              and "Takeout/Google Fotos/Trash/old.jpg" not in wf,
              "walk_files excludes Takeout trash by default", str(wf))
        check("Lixeira/outside.jpg" in wf
              and "Takeout/Google Fotos/Album/Nested/Lixeira/nested.jpg" in wf,
              "walk_files keeps outside/nested Lixeira", str(wf))
        wf_inc = [r.replace(os.sep, "/")
                  for r, _s, _m in con_mod.walk_files([src], include_takeout_trash=True)]
        check("Takeout/Google Fotos/Lixeira/deleted.jpg" in wf_inc,
              "walk_files include flag keeps Takeout trash", str(wf_inc))
        td = []
        mf = con_mod.media_files([src], include_takeout_trash=False, trash_dirs=td)
        mf_rel = [os.path.relpath(p, src).replace(os.sep, "/") for p in mf]
        check("Takeout/Google Fotos/Lixeira/deleted.jpg" not in mf_rel
              and "Lixeira/outside.jpg" in mf_rel,
              "media_files excludes Takeout trash by default", str(mf_rel))
        check(len(td) == 2 and sum(d["files"] for d in td) == 2,
              "media_files records 2 trash folders / 2 media files", repr(td))
        cfg = {"sources": [{"path": src, "label": "src"}], "min_age_minutes": 0}
        items, _sk = con_mod.intake_items(cfg)
        rels = [i["rel"].replace(os.sep, "/") for i in items]
        check(not any("Google Fotos/Lixeira/" in r or "Google Fotos/Trash/" in r
                      for r in rels), "intake_items excludes Takeout trash", str(rels))
        cfg_inc = dict(cfg, takeout_trash="include")
        items_inc, _sk = con_mod.intake_items(cfg_inc)
        rels_inc = [i["rel"].replace(os.sep, "/") for i in items_inc]
        check(any("Google Fotos/Lixeira/deleted.jpg" in r for r in rels_inc)
              and any("Google Fotos/Trash/old.jpg" in r for r in rels_inc),
              "intake_items includes Takeout trash with config include", str(rels_inc))

        # Takeout zip members: top-level Lixeira excluded, nested Lixeira kept
        zpath = os.path.join(tmp, "takeout-577.zip")
        with zipfile.ZipFile(zpath, "w") as zf:
            zf.write(keep, "Takeout/Google Fotos/Album/a.jpg")
            zf.write(nested, "Takeout/Google Fotos/Album/Nested/Lixeira/nested.jpg")
            zf.write(deleted, "Takeout/Google Fotos/Lixeira/z.jpg")
        ztd = []
        zitems, _zsk = con_mod._list_source_items(zpath, "tzip", "archive", 0,
                                                  time.time(), False, ztd)
        zrels = [i["rel"].replace(os.sep, "/") for i in zitems]
        check(not any("Google Fotos/Lixeira/" in r for r in zrels)
              and any("Nested/Lixeira/nested.jpg" in r for r in zrels),
              "zip intake excludes top-level Takeout Lixeira, keeps nested", str(zrels))
        check(len(ztd) == 1 and ztd[0]["files"] == 1,
              "zip intake records the trash folder count", repr(ztd))
        ztd_inc = []
        zitems_inc, _zsk = con_mod._list_source_items(zpath, "tzip", "archive", 0,
                                                      time.time(), True, ztd_inc)
        zrels_inc = [i["rel"].replace(os.sep, "/") for i in zitems_inc]
        check(any("Google Fotos/Lixeira/z.jpg" in r for r in zrels_inc)
              and ztd_inc and ztd_inc[0]["files"] == 1,
              "zip intake includes Takeout Lixeira with include", str(zrels_inc))

        # copy-mode default: exclude
        state = os.path.join(tmp, "state")
        dest = os.path.join(tmp, "dest")
        work = os.path.join(tmp, "work")
        r = con("init", "--state", state, "--source", src, "--dest", dest,
                "--work", work, "--work-mode", "copy", "--min-age", "0",
                "--skip", "repair", "--skip", "dedup", "--skip", "convert",
                "--skip", "sensitive", env=env)
        check(r.returncode == 0, "init default exits 0", r.stderr[-800:])
        st = json.load(open(os.path.join(state, "consolidate.json"), encoding="utf-8"))
        check(st["config"].get("takeout_trash") == "exclude",
              "init records default takeout_trash=exclude", repr(st["config"].get("takeout_trash")))
        r = con("scan", "--state", state, "intake", env=env)
        check(r.returncode == 0, "scan intake exits 0", r.stderr[-800:])
        pdir = os.path.join(state, "plans", "00-intake")
        plan = json.load(open(os.path.join(pdir, "plan.json"), encoding="utf-8"))
        prels = [i["rel"].replace(os.sep, "/") for i in plan["items"]]
        check(not any("Google Fotos/Lixeira/" in p or "Google Fotos/Trash/" in p
                      for p in prels), "intake plan excludes Takeout trash", str(prels))
        check(any(p.endswith("Lixeira/outside.jpg") for p in prels),
              "intake plan keeps Lixeira outside Takeout", str(prels))
        tt = plan.get("takeout_trash") or {}
        check(tt.get("folders") == 2 and tt.get("files") == 2
              and tt.get("included") is False,
              "intake plan records trash folders/files", repr(tt))
        summary = open(os.path.join(pdir, "summary.txt"), encoding="utf-8").read()
        check("takeout trash: 2 folder(s), 2 media file(s) excluded" in summary,
              "intake summary mentions excluded trash", summary[-400:])
        r = con("dry-run", "--state", state, "intake", env=env)
        tok = token_of(r)
        check(r.returncode == 0 and tok, "dry-run intake token", r.stdout[-400:] + r.stderr[-400:])
        if tok:
            r = con("apply", "--state", state, "intake", "--confirm", tok, env=env)
            check(r.returncode == 0, "apply intake exits 0", r.stderr[-800:])
        wroot = os.path.join(work, "src")
        check(not os.path.exists(os.path.join(wroot, "Takeout", "Google Fotos", "Lixeira"))
              and not os.path.exists(os.path.join(wroot, "Takeout", "Google Fotos", "Trash")),
              "apply intake never copies Takeout trash")
        check(os.path.isfile(os.path.join(wroot, "Lixeira", "outside.jpg"))
              and os.path.isfile(os.path.join(wroot, "Takeout", "Google Fotos", "Album",
                                              "Nested", "Lixeira", "nested.jpg")),
              "apply intake copies outside/nested Lixeira")

        r = con("report", "--state", state, env=env)
        check(r.returncode == 0, "report exits 0", r.stderr[-800:])
        rep = json.loads(r.stdout)
        rtt = rep.get("takeout_trash") or {}
        check(rtt.get("mode") == "exclude" and rtt.get("excluded") is True
              and rtt.get("folders") == 2 and rtt.get("files") == 2,
              "report shows excluded trash totals", repr(rtt))
        names = sorted(d.get("name") for d in rtt.get("dirs") or [])
        check(names == ["Lixeira", "Trash"]
              and sorted(d.get("files") for d in rtt.get("dirs") or []) == [1, 1],
              "report shows counts per trash folder", repr(rtt.get("dirs")))
        r = con("report", "--state", state, "--shareable", env=env)
        check(r.returncode == 0, "shareable report exits 0", r.stderr[-800:])
        srep = json.loads(r.stdout)
        stt = srep.get("trash") or {}
        check(stt.get("folders") == 2 and stt.get("files") == 2
              and str(src) not in r.stdout and "Lixeira" not in r.stdout
              and "takeout" not in r.stdout.lower(),
              "shareable report keeps counts only (no trash names/paths)", repr(stt))

        # include mode: config recorded, intake includes, sibling argv forwards flag
        state_inc = os.path.join(tmp, "state-inc")
        dest_inc = os.path.join(tmp, "dest-inc")
        work_inc = os.path.join(tmp, "work-inc")
        r = con("init", "--state", state_inc, "--source", src, "--dest", dest_inc,
                "--work", work_inc, "--work-mode", "copy", "--min-age", "0",
                "--takeout-trash", "include", "--skip", "repair", "--skip", "dedup",
                "--skip", "convert", "--skip", "sensitive", env=env)
        check(r.returncode == 0, "init include exits 0", r.stderr[-800:])
        st_inc = json.load(open(os.path.join(state_inc, "consolidate.json"), encoding="utf-8"))
        check(st_inc["config"].get("takeout_trash") == "include",
              "init records takeout_trash=include")
        r = con("scan", "--state", state_inc, "intake", env=env)
        check(r.returncode == 0, "include scan intake exits 0", r.stderr[-800:])
        plan_inc = json.load(open(os.path.join(state_inc, "plans", "00-intake", "plan.json"),
                                  encoding="utf-8"))
        prels_inc = [i["rel"].replace(os.sep, "/") for i in plan_inc["items"]]
        check(any("Google Fotos/Lixeira/deleted.jpg" in p for p in prels_inc)
              and any("Google Fotos/Trash/old.jpg" in p for p in prels_inc),
              "include intake plan keeps Takeout trash", str(prels_inc))
        tt_inc = plan_inc.get("takeout_trash") or {}
        check(tt_inc.get("included") is True and tt_inc.get("files") == 2,
              "include intake plan records included trash", repr(tt_inc))
        st_inc["_state_dir"] = state_inc
        for stage in ("dedup", "organize", "sensitive", "convert"):
            argv = con_mod.sibling_scan_argv(st_inc, stage, [])
            check("--include-takeout-trash" in argv,
                  "include sibling argv forwards flag for %s" % stage, str(argv))
        sargv = con_mod.sibling_social_scan_argv(st_inc, [])
        check("--include-takeout-trash" in sargv,
              "include social scan argv forwards flag", str(sargv))
        st_def = json.load(open(os.path.join(state, "consolidate.json"), encoding="utf-8"))
        st_def["_state_dir"] = state
        for stage in ("dedup", "organize", "sensitive", "convert"):
            argv = con_mod.sibling_scan_argv(st_def, stage, [])
            check("--include-takeout-trash" not in argv,
                  "default sibling argv omits flag for %s" % stage, str(argv))
        check("--include-takeout-trash" not in con_mod.sibling_social_scan_argv(st_def, []),
              "default social scan argv omits flag")

        # related smaller: changed-inputs warning counts + top folders
        det = os.path.join(tmp, "detail")
        droot = os.path.join(det, "src")
        dkeep = os.path.join(droot, "Takeout", "Google Fotos", "Album", "keep.jpg")
        dmod = os.path.join(droot, "Takeout", "Google Fotos", "Album", "modify.jpg")
        drem = os.path.join(droot, "Takeout", "Google Fotos", "Album", "remove.jpg")
        dtrash = os.path.join(droot, "Takeout", "Google Fotos", "Lixeira", "deleted.jpg")
        for p, color in ((dkeep, "red"), (dmod, "blue"), (drem, "green"),
                         (dtrash, "white")):
            jpg(p, color)
        dstate = os.path.join(det, "state")
        rp = os.path.join(dstate, "plans", "01-repair")
        os.makedirs(rp)
        recs = []
        for p in (dkeep, dmod, drem, dtrash):
            st = os.stat(p)
            recs.append({"path": p, "size": st.st_size, "mtime": st.st_mtime_ns,
                         "verdict": "OK"})
        with open(os.path.join(rp, "diagnose.jsonl"), "w", encoding="utf-8") as fh:
            for rec in recs:
                fh.write(json.dumps(rec) + "\n")
        os.remove(dtrash)
        os.remove(drem)
        with open(dmod, "ab") as fh:
            fh.write(b"x")
        jpg(os.path.join(droot, "Takeout", "Google Fotos", "Album", "added.jpg"), "yellow")
        dstate_obj = {"_state_dir": dstate, "stages": {},
                      "config": {"sources": [{"path": droot, "label": "src"}],
                                 "work_mode": "in-place", "work": None,
                                 "dest": os.path.join(det, "dest"),
                                 "takeout_trash": "exclude", "references": []}}
        detail = con_mod.inputs_changed_detail(dstate_obj, "dedup", "repair")
        check(detail is not None and "2 removed, 1 added, 1 modified" in detail,
              "changed-inputs detail counts removed/added/modified", repr(detail))
        check(detail and "Album=3" in detail and "Google Fotos/Lixeira=1" in detail,
              "changed-inputs detail lists top folders", repr(detail))
        warn = con_mod.inputs_changed_warning(dstate_obj, "dedup", "repair")
        check("inputs changed since repair applied" in warn
              and "2 removed, 1 added, 1 modified" in warn
              and "top folders:" in warn,
              "warning message carries counts and top folders", repr(warn))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    if FAILED:
        print("\n%d failure(s)" % len(FAILED))
        return 1
    print("\nall checks passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
