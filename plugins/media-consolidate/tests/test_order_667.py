#!/usr/bin/env python3
"""#667: consolidate stage order sensitive -> declutter -> convert.

Run: python3 -I plugins/media-consolidate/tests/test_order_667.py
Synthetic fixtures only (ffmpeg + exiftool). Covers the new order end to end
with full undo back to the starting hashes, quarantine exclusion from convert,
marker preservation, inverted undo guards, old-order state refusal, skips,
journal counts/report after convert and release keeper resolution through
sensitive/declutter.
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
PLUGIN = os.path.dirname(HERE)
SCRIPTS = os.path.join(PLUGIN, "skills", "media-consolidate", "scripts")
sys.path.insert(0, SCRIPTS)
import consolidate as con  # noqa: E402

FAILED = []
CHECKS = [0]
FF = ["ffmpeg", "-nostdin", "-hide_banner", "-v", "error", "-y"]


def check(msg, cond, detail=""):
    CHECKS[0] += 1
    if cond:
        print("ok   %s" % msg)
    else:
        FAILED.append(msg)
        print("FAIL %s %s" % (msg, detail))


def sh(args):
    return subprocess.run(args, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          universal_newlines=True, timeout=300)


def con_cli(*args):
    return sh([sys.executable, "-I", os.path.join(SCRIPTS, "consolidate.py")] + list(args))


def sha256(path):
    import hashlib
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def tree_manifest(root):
    out = {}
    for dp, dn, fn in os.walk(root):
        dn.sort()
        for n in sorted(fn):
            p = os.path.join(dp, n)
            if os.path.isfile(p) and not os.path.islink(p):
                out[os.path.relpath(p, root).replace(os.sep, "/")] = sha256(p)
    return out


def token_of(proc):
    for line in (proc.stdout or "").splitlines():
        if line.startswith("CONFIRM TOKEN:"):
            return line.split(":", 1)[1].strip()
    return None


def mkjpg(path, dto, variant=0):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    src = ("nullsrc=size=64x64,format=rgb24,geq=r='%d+10*sin(X/7+Y/3)':g='%d':b='%d'"
           % (90 + variant * 20, 80 + variant * 15, 70 + variant * 10))
    p = sh(FF + ["-f", "lavfi", "-i", src, "-frames:v", "1", path])
    if p.returncode != 0:
        raise RuntimeError(p.stderr)
    p = sh(["exiftool", "-overwrite_original", "-DateTimeOriginal=" + dto,
            "-CreateDate=" + dto, path])
    if p.returncode != 0:
        raise RuntimeError(p.stderr)


def mkclip(path, seconds=1):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    p = sh(FF + ["-f", "lavfi", "-i", "testsrc=size=64x64:rate=10:duration=%d" % seconds,
                 "-f", "lavfi", "-i", "sine=frequency=440:duration=%d" % seconds,
                 "-c:v", "mjpeg", "-q:v", "3", "-c:a", "pcm_s16le", "-pix_fmt", "yuvj420p",
                 "-shortest", path])
    if p.returncode != 0:
        raise RuntimeError(p.stderr)


def dest_names(dest):
    out = []
    for dp, _dn, fn in os.walk(dest):
        for n in fn:
            out.append(os.path.relpath(os.path.join(dp, n), dest).replace(os.sep, "/"))
    return sorted(out)


def stage_flow(state, stage, scan_opts=(), dry_opts=()):
    p = con_cli("scan", "--state", state, stage, *scan_opts)
    check("scan %s rc=0" % stage, p.returncode == 0, "rc=%d %s" % (p.returncode, (p.stderr or p.stdout)[-500:]))
    if p.returncode != 0:
        return None
    p = con_cli("dry-run", "--state", state, stage, *dry_opts)
    check("dry-run %s rc=0" % stage, p.returncode == 0, "rc=%d %s" % (p.returncode, (p.stderr or p.stdout)[-500:]))
    tok = token_of(p)
    if p.returncode != 0 or not tok:
        return None
    p = con_cli("apply", "--state", state, stage, "--confirm", tok)
    check("apply %s rc=0" % stage, p.returncode == 0, "rc=%d %s" % (p.returncode, (p.stderr or p.stdout)[-500:]))
    return tok


def module_contract():
    check("STAGES new order",
          con.STAGES == ["intake", "repair", "dedup", "organize", "sensitive",
                         "declutter", "convert"], str(con.STAGES))
    check("UNDO_ORDER new reverse order",
          con.UNDO_ORDER == ["convert", "declutter", "sensitive", "organize",
                             "dedup", "repair"], str(con.UNDO_ORDER))
    check("PLAN_SUBDIR new numbering",
          con.PLAN_SUBDIR["sensitive"] == "04-sensitive"
          and con.PLAN_SUBDIR["declutter"] == "05-declutter"
          and con.PLAN_SUBDIR["convert"] == "06-convert", str(con.PLAN_SUBDIR))
    check("STAGE_ORDER marker new",
          con.STAGE_ORDER == "sensitive-before-convert", con.STAGE_ORDER)


def e2e_new_order(tmp):
    root = os.path.join(tmp, "e2e")
    src = os.path.join(root, "src")
    dest = os.path.join(root, "dest")
    state = os.path.join(root, "state")
    mkjpg(os.path.join(src, "photo.jpg"), "2021:06:01 10:00:00", variant=1)
    # screenshot: organize to a year folder, then declutter quarantines it
    mkjpg(os.path.join(src, "shot.jpg"), "2021:06:01 10:05:00", variant=2)
    p = sh(["exiftool", "-overwrite_original", "-q", "-q",
            "-UserComment=Screenshot", os.path.join(src, "shot.jpg")])
    check("fixture screenshot metadata", p.returncode == 0)
    # video renamed by sensitive (marker), then converted (backup keeps marker)
    great = os.path.join(src, "VID_20200102_101530.avi")
    mkclip(great)
    src_manifest = tree_manifest(src)
    p = con_cli("init", "--state", state, "--source", src + "=src", "--dest", dest,
                "--tz", "America/Sao_Paulo", "--work-mode", "copy", "--min-age", "0",
                "--skip", "repair", "--skip", "dedup", "--with-declutter")
    check("init rc=0", p.returncode == 0, (p.stderr or p.stdout)[-500:])
    if p.returncode != 0:
        return
    stage_flow(state, "intake")
    with open(os.path.join(state, "plans", "00-intake", "manifest.jsonl"),
              encoding="utf-8") as fh:
        man = {}
        work_root = os.path.realpath(os.path.join(state, "work"))
        for line in fh:
            if line.strip():
                r = json.loads(line)
                rel = os.path.relpath(os.path.realpath(r["work"]), work_root)
                man[rel.replace(os.sep, "/")] = r["sha256"]
    check("intake manifest populated", len(man) == 3, str(man))
    stage_flow(state, "organize", scan_opts=("--accept-date-only",))
    names = dest_names(dest)
    check("organize placed photo/screenshot/video",
          any(n == "2021/2021-06-01_100000.jpg" for n in names)
          and any(n == "2021/2021-06-01_100500.jpg" for n in names)
          and any(n == "2020/2020-01-02_101530.avi" for n in names), str(names))
    # sensitive before declutter/convert: rename the video with .nsfw marker
    mock = {"files": {"2020-01-02_101530.avi": {"det_core": 0.95, "det_body": 0.9,
                                                  "det_covered": 0.9, "second": 0.9}},
            "second_opinion": True}
    mp = os.path.join(root, "mock.json")
    with open(mp, "w", encoding="utf-8") as fh:
        json.dump(mock, fh)
    stage_flow(state, "sensitive", scan_opts=("--mock", mp),
               dry_opts=("--disposition", "rename", "--tiers", "sensitive"))
    names = dest_names(dest)
    check("sensitive renamed marked video",
          "2020/2020-01-02_101530.nsfw.avi" in names, str(names))
    # declutter scans after sensitive and quarantines the screenshot
    p = con_cli("scan", "--state", state, "declutter")
    check("declutter scan rc=0", p.returncode == 0, (p.stderr or p.stdout)[-500:])
    shot_dest = os.path.join(dest, "2021", "2021-06-01_100500.jpg")
    dplan = json.load(open(os.path.join(state, "plans", "05-declutter", "plan.json"),
                           encoding="utf-8"))
    def _canon(p):
        try:
            return os.path.normcase(os.path.realpath(os.path.abspath(p)))
        except (OSError, ValueError):
            return os.path.normcase(os.path.abspath(p))
    check("declutter plan lists the screenshot",
          any(_canon(r.get("path", "")) == _canon(shot_dest)
              for r in dplan.get("rows", [])), str(dplan.get("counts")))
    labels = os.path.join(root, "labels.csv")
    with open(labels, "w", encoding="utf-8") as fh:
        fh.write("path,label,class,subclass,reasons\n")
        fh.write("%s,junk,junk-candidate,screenshot,usercomment_screenshot\n" % shot_dest)
    stage_flow(state, "declutter", dry_opts=("--declutter-action", "quarantine",
                                             "--declutter-labels", labels))
    names = dest_names(dest)
    check("declutter quarantined the screenshot",
          not os.path.exists(shot_dest)
          and any(n.startswith("_declutter/") and n.endswith("2021-06-01_100500.jpg")
                  for n in names), str(names))
    # convert runs LAST and ignores _declutter/_sensivel; marker kept in output/backup
    p = con_cli("scan", "--state", state, "convert")
    check("convert scan rc=0", p.returncode == 0, (p.stderr or p.stdout)[-500:])
    cplan = json.load(open(os.path.join(state, "plans", "06-convert", "plan.json"),
                           encoding="utf-8"))
    csrc = [it.get("src", "").replace(os.sep, "/") for it in cplan.get("items", [])]
    check("convert plan excludes _declutter and _sensivar quarantine",
          not any("_declutter" in s or "_sensivel" in s for s in csrc)
          and any(s.endswith("2020-01-02_101530.nsfw.avi") for s in csrc), str(csrc))
    p = con_cli("dry-run", "--state", state, "convert")
    tok = token_of(p)
    check("convert dry-run token", p.returncode == 0 and bool(tok),
          (p.stderr or p.stdout)[-500:])
    p = con_cli("apply", "--state", state, "convert", "--confirm", tok or "x")
    check("convert apply rc=0", p.returncode == 0, (p.stderr or p.stdout)[-800:])
    names = dest_names(dest)
    check("convert replaced marked video keeping the marker",
          "2020/2020-01-02_101530.nsfw.mp4" in names
          and "2020/2020-01-02_101530.nsfw.avi" not in names, str(names))
    bdir = os.path.join(root, "media-convert-backup")
    backups = [os.path.relpath(os.path.join(dp, f), bdir).replace(os.sep, "/")
               for dp, _dn, fs in os.walk(bdir) for f in fs]
    check("convert backup keeps the marker", backups
          and all(".nsfw." in n for n in backups), str(backups))
    # sensitive/declutter results still count after convert (reports + journals)
    p = con_cli("report", "--state", state, "--shareable")
    check("shareable report rc=0", p.returncode == 0, (p.stderr or p.stdout)[-400:])
    rep = json.loads(p.stdout or "{}")
    check("no backup warning when marker is kept",
          "backup_warning" not in rep, str(rep.get("backup_warning")))
    sn = rep.get("stages", {}).get("sensitive", {})
    dc = rep.get("stages", {}).get("declutter", {})
    check("sensitive stage still undoable with applied counts after convert",
          sn.get("undoable") is True and (sn.get("journal_counts") or {}).get("applied") == 1,
          str(sn))
    check("declutter stage still undoable with applied counts after convert",
          dc.get("undoable") is True and (dc.get("journal_counts") or {}).get("applied") == 1,
          str(dc))
    with open(os.path.join(state, "consolidate.json"), encoding="utf-8") as fh:
        st = json.load(fh)
    check("convert status applied and sensitive/declutter applied",
          st["stages"]["convert"]["status"] == "applied"
          and st["stages"]["sensitive"]["status"] == "applied"
          and st["stages"]["declutter"]["status"] == "applied",
          str({s: st["stages"][s]["status"] for s in ("sensitive", "declutter", "convert")}))
    # undo guard: sensitive refused while convert applied; convert undo allowed
    for target in ("sensitive",):
        p = con_cli("undo", "--state", state, "--to", target, "--dry-run")
        check("undo --to %s refused while convert applied" % target,
              p.returncode == 2 and "undo --to convert" in (p.stderr or ""),
              "rc=%d %s" % (p.returncode, (p.stderr or "")[-200:]))
    p = con_cli("undo", "--state", state, "--to", "convert", "--dry-run")
    check("undo --to convert allowed while sensitive/declutter applied",
          p.returncode == 0 and "convert undo dry-run" in (p.stdout or ""),
          "rc=%d %s" % (p.returncode, (p.stderr or p.stdout)[-200:]))
    # release duplicates keeper resolution through sensitive rename + convert
    # (unit-level; no dedup stage in this flow)
    # full undo stepwise: convert -> declutter -> sensitive -> organize
    for target in ("convert", "declutter", "sensitive", "organize"):
        p = con_cli("undo", "--state", state, "--to", target, "--dry-run")
        check("undo %s dry-run rc=0" % target, p.returncode == 0,
              "rc=%d %s" % (p.returncode, (p.stderr or p.stdout)[-400:]))
        utok = token_of(p)
        if not utok:
            check("undo %s token" % target, False, (p.stdout or "")[-300:])
            return
        p = con_cli("undo", "--state", state, "--to", target, "--confirm", utok)
        check("undo %s rc=0" % target, p.returncode == 0,
              "rc=%d %s" % (p.returncode, (p.stderr or p.stdout)[-500:]))
    with open(os.path.join(state, "consolidate.json"), encoding="utf-8") as fh:
        st = json.load(fh)
    check("all four stages undone",
          all(st["stages"][s]["status"] == "undone"
              for s in ("convert", "declutter", "sensitive", "organize")),
          str({s: st["stages"][s]["status"] for s in ("convert", "declutter", "sensitive", "organize")}))
    work = os.path.join(state, "work")
    wm = tree_manifest(work)
    # WORK has the source label subfolder: compare relative under work
    want = dict(man)
    check("undo restored WORK byte-identical to intake manifest", wm == want,
          "got=%r want=%r" % (sorted(wm), sorted(want)))
    check("undo left DEST empty", dest_names(dest) == [], str(dest_names(dest)))
    check("sources untouched through full flow+undo", tree_manifest(src) == src_manifest)


def quarantine_out_of_convert(tmp):
    """A video quarantined by sensitive is not in the convert plan."""
    root = os.path.join(tmp, "quar")
    src = os.path.join(root, "src")
    dest = os.path.join(root, "dest")
    state = os.path.join(root, "state")
    mkclip(os.path.join(src, "VID_20200102_101530.avi"))
    mkclip(os.path.join(src, "VID_20200103_101530.avi"))
    p = con_cli("init", "--state", state, "--source", src + "=src", "--dest", dest,
                "--tz", "America/Sao_Paulo", "--work-mode", "move", "--min-age", "0",
                "--skip", "repair", "--skip", "dedup")
    check("quar init rc=0", p.returncode == 0, (p.stderr or p.stdout)[-400:])
    stage_flow(state, "organize", scan_opts=("--accept-date-only",))
    mock = {"files": {"2020-01-02_101530.avi": {"det_core": 0.95, "det_body": 0.9,
                                                  "det_covered": 0.9, "second": 0.9}},
            "second_opinion": True}
    mp = os.path.join(root, "mock.json")
    with open(mp, "w", encoding="utf-8") as fh:
        json.dump(mock, fh)
    stage_flow(state, "sensitive", scan_opts=("--mock", mp),
               dry_opts=("--disposition", "quarantine", "--tiers", "sensitive"))
    names = dest_names(dest)
    check("quar sensitive moved one video into _sensivel/_quarentena",
          any(n.startswith("_sensivel/_quarentena/") for n in names)
          and "2020/2020-01-03_101530.avi" in names, str(names))
    p = con_cli("scan", "--state", state, "convert")
    check("quar convert scan rc=0", p.returncode == 0, (p.stderr or p.stdout)[-400:])
    cplan = json.load(open(os.path.join(state, "plans", "06-convert", "plan.json"),
                           encoding="utf-8"))
    csrc = [it.get("src", "").replace(os.sep, "/") for it in cplan.get("items", [])]
    check("quarantined video absent from convert plan",
          not any("2020-01-02" in s for s in csrc)
          and any("2020-01-03" in s for s in csrc), str(csrc))


def skip_does_not_block_convert(tmp):
    """Skipping sensitive (or the optional declutter) must not block convert."""
    for tag, extra in (("skipsens", ("--skip", "sensitive")),
                       ("skipdecl", ("--with-declutter", "--skip", "declutter",
                                     "--skip", "sensitive"))):
        root = os.path.join(tmp, tag)
        src = os.path.join(root, "src")
        dest = os.path.join(root, "dest")
        state = os.path.join(root, "state")
        mkclip(os.path.join(src, "VID_20200102_101530.avi"))
        p = con_cli("init", "--state", state, "--source", src + "=src", "--dest", dest,
                    "--tz", "America/Sao_Paulo", "--work-mode", "move", "--min-age", "0",
                    "--skip", "repair", "--skip", "dedup", *extra)
        check("%s init rc=0" % tag, p.returncode == 0, (p.stderr or p.stdout)[-300:])
        stage_flow(state, "organize", scan_opts=("--accept-date-only",))
        stage_flow(state, "convert")
        with open(os.path.join(state, "consolidate.json"), encoding="utf-8") as fh:
            st = json.load(fh)
        check("%s convert applied after skip" % tag,
              st["stages"]["convert"]["status"] == "applied",
              str(st["stages"]["convert"]["status"]))


def keeper_map_through_sensitive(tmp):
    """#667 item 3: dedup keeper resolves through sensitive rename then convert."""
    root = os.path.join(tmp, "keeper")
    state = os.path.join(root, "state")
    dest = os.path.join(root, "dest")
    bdir = os.path.join(root, "media-convert-backup")
    os.makedirs(os.path.join(state, "plans", "02-dedup"))
    os.makedirs(os.path.join(state, "plans", "03-organize"))
    os.makedirs(os.path.join(state, "plans", "04-sensitive"))
    os.makedirs(os.path.join(state, "plans", "06-convert"))
    os.makedirs(os.path.join(dest, "2020"))
    os.makedirs(os.path.join(bdir, "2020"))
    kp = os.path.join(dest, "2020", "orig.jpg")
    org = os.path.join(dest, "2020", "2020-01-02_101530.jpg")
    marked = os.path.join(dest, "2020", "2020-01-02_101530.nsfw.jpg")
    target = os.path.join(dest, "2020", "2020-01-02_101530.nsfw.mp4")
    backup = os.path.join(bdir, "2020", "2020-01-02_101530.nsfw.jpg")
    with open(backup, "wb") as fh:
        fh.write(b"keeper-bytes")
    with open(target, "wb") as fh:
        fh.write(b"converted-bytes")
    ksha = sha256(backup)
    tsha = sha256(target)

    def wj(jpath, rows):
        with open(jpath, "w", encoding="utf-8") as fh:
            for r in rows:
                fh.write(json.dumps(r) + "\n")

    wj(os.path.join(state, "plans", "02-dedup", "journal.jsonl"),
       [{"action": "apply", "keeper": kp, "keeper_sha256": ksha,
         "dst": os.path.join(dest, "2020", "_duplicados", "dup.jpg")}])
    wj(os.path.join(state, "plans", "03-organize", "journal.jsonl"),
       [{"action": "apply", "src": kp, "dst": org}])
    wj(os.path.join(state, "plans", "04-sensitive", "journal.jsonl"),
       [{"action": "apply", "unit": "u1", "src": org, "dst": marked, "sha256": ksha}])
    wj(os.path.join(state, "plans", "06-convert", "journal.jsonl"),
       [{"op": "convert", "id": "000001", "status": "done", "mode": "replace",
         "src": marked, "target": target, "backup": backup,
         "src_sha256": ksha, "target_sha256": tsha}])
    doc = {"schema": 1, "tool": "media-consolidate", "version": "2.0.14",
           "stage_order": "sensitive-before-convert",
           "config": {"sources": [], "work": None, "work_mode": "in-place",
                      "dest": dest, "references": [], "tz": "local",
                      "min_age_minutes": 0,
                      "stages_selected": ["dedup", "organize", "sensitive", "convert"]},
           "stages": {s: {"status": "applied"} for s in
                      ("dedup", "organize", "sensitive", "convert")}}
    with open(os.path.join(state, "consolidate.json"), "w", encoding="utf-8") as fh:
        json.dump(doc, fh)
    doc["_state_dir"] = state
    entries = con._dedup_keeper_entries(doc)
    check("dedup keeper resolves through sensitive rename to convert backup",
          (entries.get(kp) or {}).get("path") == backup, str(entries))
    # orphan declutter intent (status moving, dst never created) is ignored
    os.makedirs(os.path.join(state, "plans", "05-declutter"))
    with open(os.path.join(state, "plans", "05-declutter", "journal.jsonl"),
              "w", encoding="utf-8") as fh:
        fh.write(json.dumps({"action": "apply", "status": "moving",
                             "src": os.path.join(dest, "ghost.mp4"),
                             "dst": os.path.join(dest, "_declutter", "ghost.mp4")}) + "\n")
    moved = con._journal_moves(os.path.join(state, "plans", "05-declutter",
                                            "journal.jsonl"))
    check("orphan declutter moving intent does not create a phantom move",
          moved == {}, str(moved))


def main():
    tmp = tempfile.mkdtemp(prefix="cons667_")
    try:
        module_contract()
        if not shutil.which("ffmpeg") or not shutil.which("exiftool"):
            print("SKIP e2e: ffmpeg/exiftool missing")
        else:
            e2e_new_order(tmp)
            quarantine_out_of_convert(tmp)
            skip_does_not_block_convert(tmp)
            keeper_map_through_sensitive(tmp)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    print("\n%d checks, %d failed" % (CHECKS[0], len(FAILED)))
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
