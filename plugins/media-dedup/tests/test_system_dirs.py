#!/usr/bin/env python3
"""#646 SYSTEM-DIRS for media-dedup (scan.py, social_scan.py, apply.py).

Fail-before: the old scan/social walk listed `#recycle`, `@Recycle`, `#snapshot`
and `$RECYCLE.BIN` as library media; a recycle copy could win the keeper tie
break (path sorts before letters) and exact-delete removed the library copy.
Run: python3 -I plugins/media-dedup/tests/test_system_dirs.py
"""
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
PLUGIN = os.path.dirname(HERE)
SCRIPTS = os.path.join(PLUGIN, "skills", "media-dedup", "scripts")
sys.path.insert(0, SCRIPTS)
import apply as ap  # noqa: E402
import medialib as ml  # noqa: E402

FF = ["ffmpeg", "-nostdin", "-hide_banner", "-v", "error", "-y"]
FAILED = []
SYSTEM_DIRS = ("#recycle", "@Recycle", "#snapshot", "@Recently-Snapshot",
               "$RECYCLE.BIN", "System Volume Information", "lost+found")
SYSTEM_REASON = getattr(ml, "SYSTEM_DIR_REASON",
                        "system/recycle/snapshot folder (never library media)")
IS_SYSTEM = getattr(ml, "is_system_dir_name", lambda name: False)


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


def jpg(path, color="red"):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    p = sh(FF + ["-f", "lavfi", "-i", "color=c=%s:s=64x48" % color,
                 "-frames:v", "1", path])
    assert p.returncode == 0, p.stderr


def mp4(path):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    p = sh(FF + ["-f", "lavfi", "-i", "testsrc2=size=64x48:rate=5:duration=1",
                 "-c:v", "libx264", "-pix_fmt", "yuv420p", path])
    assert p.returncode == 0, p.stderr


def has_system_part(path):
    return any(part.lower() in {n.lower() for n in SYSTEM_DIRS}
               for part in str(path).replace("\\", "/").split("/"))


def main():
    tmp = os.path.realpath(tempfile.mkdtemp(prefix="dedup-646-"))
    env = {"XDG_CACHE_HOME": os.path.join(tmp, "xdg")}
    try:
        # 1. shared helper: all seven names, case-insensitive, exact only
        for name in SYSTEM_DIRS:
            for variant in (name, name.upper(), name.lower()):
                check(IS_SYSTEM(variant),
                      "system dir %r detected case-insensitively" % variant)
                check(not IS_SYSTEM(name + "-old"),
                      "look-alike %s-old stays scanned" % name)
        check(not IS_SYSTEM("#recycle-old"), "#recycle-old is not system")
        if hasattr(ml, "system_dir_hit"):
            check(ml.system_dir_hit("/a/#snapshot/b/x.jpg") == "#snapshot",
                  "system_dir_hit finds a nested component")

        # 2. dedup scan skips every system folder, keeps look-alikes
        root = os.path.join(tmp, "lib")
        keep = os.path.join(root, "normal", "keep.jpg")
        jpg(keep, "red")
        for i, name in enumerate(SYSTEM_DIRS):
            jpg(os.path.join(root, name, "copy%d.jpg" % i), "blue")
        jpg(os.path.join(root, "nested", "#recycle", "nested.jpg"), "green")
        lookalike = os.path.join(root, "#recycle-old", "look.jpg")
        jpg(lookalike, "yellow")
        # identical bytes in the recycle copy: old tie-break picked #recycle
        shutil.copyfile(keep, os.path.join(root, "#recycle", "keep.jpg"))

        cache = os.path.join(tmp, "cache.sqlite")
        out = os.path.join(tmp, "out")
        r = sh([sys.executable, "-I", os.path.join(SCRIPTS, "scan.py"), root,
                "--out", out, "--min-age", "0", "--exact-only", "--no-thumbs",
                "--cache", ""], env)
        check(r.returncode == 0, "dedup scan exits 0", r.stderr[-800:])
        with open(os.path.join(out, "plan.json"), encoding="utf-8") as fh:
            plan = json.load(fh)
        files = set(plan.get("files") or {})
        check(os.path.abspath(keep) in files and os.path.abspath(lookalike) in files,
              "normal file and look-alike are scanned", str(sorted(files)))
        check(not any(has_system_part(p) for p in files),
              "no system folder file in plan files", str(sorted(files)))
        check(not any(has_system_part(p) for p in (plan.get("manifest") or {})),
              "no system folder file in manifest")
        members = [m.get("path") for g in plan.get("groups") or []
                   for m in g.get("members") or []]
        check(not any(has_system_part(p) for p in members),
              "no system folder file in groups", str(members))
        skipped = plan.get("skipped") or []
        check(skipped and all(has_system_part(s.get("path", "")) for s in skipped),
              "skipped entries are the pruned system folders", repr(skipped))
        sd = plan.get("system_dirs") or {}
        check(sd.get("folders") == len(SYSTEM_DIRS) + 1
              and sd.get("files") == len(SYSTEM_DIRS) + 2,
              "plan reports 8 skipped system folders / 9 media files", repr(sd))
        check(sum(1 for s in skipped if s.get("reason") == SYSTEM_REASON)
              == len(SYSTEM_DIRS) + 1,
              "plan skipped records every system folder with the shared reason",
              repr(skipped))
        summary = open(os.path.join(out, "summary.txt"), encoding="utf-8").read()
        check("system folders skipped: 8 folder(s), 9 media file(s)" in summary,
              "summary reports skipped system counts", summary[-400:])

        # 3. social_scan also skips system folders
        sroot = os.path.join(tmp, "social")
        clip = os.path.join(tmp, "clip.mp4")
        mp4(clip)
        with open(clip, "rb") as fh:
            data = fh.read()
        normal = os.path.join(sroot, "tiktok_normal.mp4")
        os.makedirs(os.path.dirname(normal), exist_ok=True)
        with open(normal, "wb") as fh:
            fh.write(data)
        for name in ("#recycle", "@Recycle", "#snapshot", "@Recently-Snapshot",
                     "$RECYCLE.BIN", "System Volume Information", "lost+found"):
            p = os.path.join(sroot, name, "tiktok_%s.mp4" % name.replace("#", "h")
                             .replace("@", "a").replace("$", "s").replace(" ", "_"))
            os.makedirs(os.path.dirname(p), exist_ok=True)
            with open(p, "wb") as fh:
                fh.write(data)
            os.utime(p, (1_600_000_000, 1_600_000_000))
        os.utime(normal, (1_600_000_000, 1_600_000_000))
        sout = os.path.join(tmp, "sout")
        r = sh([sys.executable, "-I", os.path.join(SCRIPTS, "social_scan.py"),
                sroot, "--out", sout, "--min-age", "0", "--no-pixel",
                "--ocr", "off", "--cache", ""], env)
        check(r.returncode == 0, "social_scan exits 0", r.stderr[-800:])
        with open(os.path.join(sout, "social_plan.json"), encoding="utf-8") as fh:
            splan = json.load(fh)
        spaths = [f["path"] for f in splan.get("files") or []]
        check(os.path.abspath(normal) in spaths,
              "social normal video scanned", str(spaths))
        check(not any(has_system_part(p) for p in spaths),
              "social plan has no system folder file", str(spaths))
        ssd = splan.get("system_dirs") or {}
        check(ssd.get("folders") == len(SYSTEM_DIRS) and ssd.get("files") == len(SYSTEM_DIRS),
              "social plan reports 7 skipped system folders / 7 videos", repr(ssd))
        ssum = open(os.path.join(sout, "summary.txt"), encoding="utf-8").read()
        check("system folders skipped: 7 folder(s), 7 media file(s)" in ssum,
              "social summary reports skipped system counts", ssum[-500:])

        # 4. a plan with the recycle copy as keeper never deletes the library copy
        plan_path = os.path.join(tmp, "crafted-plan.json")
        recycle = os.path.join(root, "#recycle", "keep.jpg")
        with open(keep, "rb") as fh:
            raw = fh.read()
        sha = hashlib.sha256(raw).hexdigest()
        st = os.stat(keep)
        member = lambda p, keeper: {
            "path": p, "keeper": keeper, "keep": False, "reference": False,
            "sidecars": [], "live": [], "root": root, "size": st.st_size,
            "mtime": st.st_mtime, "w": 64, "h": 48, "tier": "exact"}
        crafted = {
            "schema": 2, "roots": [root], "reference": [], "aliases": [],
            "manifest": {
                keep: {"size": st.st_size, "mtime_ns": st.st_mtime_ns, "sha256": sha},
                recycle: {"size": st.st_size, "mtime_ns": os.stat(recycle).st_mtime_ns,
                          "sha256": sha},
            },
            "groups": [{
                "tier": "exact", "keeper": recycle,
                "members": [dict(member(recycle, True), keep=True),
                            member(keep, False)],
            }],
        }
        with open(plan_path, "w", encoding="utf-8") as fh:
            json.dump(crafted, fh)
        with open(plan_path, encoding="utf-8") as fh:
            loaded = json.load(fh)
        units, _fallback, problems = ap.exact_delete_units(loaded, [])
        check(not units and any("system/recycle/snapshot" in p for p in problems),
              "exact_delete_units refuses a keeper inside a system folder",
              repr((units, problems)))
        if hasattr(ap, "preflight_exact_deletes"):
            g = loaded["groups"][0]
            unit = {"loser": g["members"][1], "keeper": g["members"][0],
                    "files": [("media", keep)],
                    "keeper_files": [("media", recycle)]}
            pf = ap.preflight_exact_deletes([unit], loaded, [])
            check(any("system/recycle/snapshot" in p for p in pf),
                  "preflight_exact_deletes refuses a system-folder keeper", repr(pf))
        if hasattr(ap, "system_dir_below_roots"):
            check(ap.system_dir_below_roots(recycle, [root]) == "#recycle",
                  "keeper below the scan root in #recycle is refused")
            snap_root = os.path.join(tmp, "#snapshot", "Fotos", "2019")
            check(ap.system_dir_below_roots(os.path.join(snap_root, "a.jpg"),
                                            [snap_root]) is None,
                  "an explicit scan root inside a system folder is not refused")
        r = sh([sys.executable, "-I", os.path.join(SCRIPTS, "apply.py"),
                plan_path, "--exact-action", "delete", "--dry-run"], env)
        check(r.returncode == 3 and "REFUSED" in r.stdout
              and "system/recycle/snapshot" in r.stdout,
              "apply dry-run refuses the stale recycle-keeper plan",
              "rc=%s %s" % (r.returncode, (r.stdout + r.stderr)[-500:]))
        check(os.path.isfile(keep),
              "library copy still exists after the refused plan")
        r = sh([sys.executable, "-I", os.path.join(SCRIPTS, "apply.py"),
                plan_path, "--dry-run"], env)
        check(r.returncode == 3 and "REFUSED" in r.stdout
              and "system/recycle/snapshot" in r.stdout,
              "quarantine dry-run also refuses a system-folder keeper",
              "rc=%s %s" % (r.returncode, (r.stdout + r.stderr)[-500:]))
        check(os.path.isfile(keep) and os.path.isfile(recycle),
              "refused quarantine plan leaves both copies in place")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    if FAILED:
        print("\n%d failure(s)" % len(FAILED))
        return 1
    print("\nall checks passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
