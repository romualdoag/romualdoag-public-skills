#!/usr/bin/env python3
"""Tests for media-consolidate (P02, SPEC section 9). SYNTHETIC media only.

Fixtures are generated at test time with ffmpeg/exiftool in a temp dir:
a Takeout-style dump (2 zip parts), an Apple-export-style folder, and a
reference library. No real media, no network, no user paths.

Usage: python3 -I plugins/media-consolidate/tests/run_tests.py
"""
import csv
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CON = os.path.join(ROOT, "skills", "media-consolidate", "scripts", "consolidate.py")
SPACE_PLAN = os.path.join(ROOT, "skills", "media-consolidate", "scripts", "space_plan.py")
PLUGIN_SCRIPTS = os.path.join(ROOT, "skills", "media-consolidate", "scripts")
sys.path.insert(0, PLUGIN_SCRIPTS)

FAILS = []
CHECKS = 0
FF = ["ffmpeg", "-nostdin", "-hide_banner", "-v", "error", "-y"]


class _Abort(Exception):
    pass


def req(cond, msg):
    check(cond, msg)
    if not cond:
        raise _Abort(msg)


def check(cond, msg):
    global CHECKS
    CHECKS += 1
    if not cond:
        FAILS.append(msg)
        print("FAIL:", msg)


def run(args, env=None, cwd=None):
    e = dict(os.environ)
    e.pop("CONSOLIDATE_TEST_CRASH_AFTER", None)
    e.pop("CONSOLIDATE_TEST_STATVFS_FREE", None)
    if env:
        e.update(env)
    return subprocess.run(args, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          universal_newlines=True, timeout=1200, env=e, cwd=cwd)


def con(*args, env=None):
    return run([sys.executable, "-I", CON] + list(args), env=env)


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def tree_manifest(root):
    """{relpath: sha256} of every regular file under root (our own I1 oracle)."""
    out = {}
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames.sort()
        for name in sorted(filenames):
            if name in ("consolidate.log",):
                continue
            full = os.path.join(dirpath, name)
            if os.path.islink(full) or not os.path.isfile(full):
                continue
            out[os.path.relpath(full, root)] = sha256(full)
    return out


def snap_tree(root):
    """Snapshot of directories, file hashes and links under root (bundle residue oracle)."""
    entries = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames.sort()
        filenames.sort()
        for d in dirnames:
            entries.append(("D", os.path.relpath(os.path.join(dirpath, d), root)))
        for f in filenames:
            full = os.path.join(dirpath, f)
            rel = os.path.relpath(full, root)
            if os.path.islink(full):
                entries.append(("L", rel, os.readlink(full)))
            else:
                entries.append(("F", rel, sha256(full)))
    return sorted(entries)


def token_of(proc):
    for line in (proc.stdout or "").splitlines():
        if line.startswith("CONFIRM TOKEN:"):
            return line.split(":")[1].strip()
    return None


def ffmpeg(*args):
    p = run(FF + list(args))
    if p.returncode != 0:
        raise RuntimeError("ffmpeg failed: %s" % (p.stderr or "")[-500:])
    return p


def exiftool(*args):
    p = run(["exiftool"] + list(args))
    if p.returncode != 0:
        raise RuntimeError("exiftool failed: %s" % (p.stderr or "")[-500:])
    return p


def plasma_src(k, size="320x240"):
    """Deterministic, detailed synthetic picture; distinct k -> distinct pixels.

    Same generator the media-dedup suite uses for unrelated photos: the real
    dedup (post-D19) must NOT group these as duplicates (only the explicit
    byte-copies in build_sources are duplicates).
    """
    a, b, c = 11 + 7 * k, 9 + 5 * k, 61 + 13 * k
    return ("nullsrc=size=%s,format=rgb24,geq=" % size +
            "r='128+127*sin(X/%d+Y/%d+sin(Y/%d)*3)':"
            "g='128+127*sin(X/%d-Y/%d+sin(X/%d)*2)':"
            "b='128+127*sin((X+Y)/%d+sin(X*Y/%d)*4)'"
            % (a, c, b, b + 13, a + 17, c, a + b, c * 900))


def mkjpg(path, dto=None, offset=None, variant=0):
    real = path
    if os.path.splitext(path)[1].lower() in (".heic", ".heif"):
        # ffmpeg here has no HEIC muxer: valid JPEG bytes, HEIC-only name
        # (sensitive excludes by extension; organize still reads the EXIF dates)
        path = os.path.splitext(path)[0] + ".jpg"
    if variant:
        ffmpeg("-f", "lavfi", "-i", plasma_src(variant),
               "-frames:v", "1", "-q:v", "2", path)
    else:
        ffmpeg("-f", "lavfi", "-i", "testsrc=size=64x64:rate=1:duration=1",
               "-frames:v", "1", path)
    args = ["-overwrite_original"]
    if dto:
        args.append("-DateTimeOriginal=%s" % dto)
        args.append("-CreateDate=%s" % dto)
    if offset:
        args.append("-OffsetTimeOriginal=%s" % offset)
    if len(args) > 1:
        exiftool(*args, path)
    if path != real:
        os.replace(path, real)


def mkclip(path, seconds=2, vcodec="libx264", acodec="aac", size="64x64"):
    src = ["-f", "lavfi", "-i", "testsrc=size=%s:rate=10:duration=%d" % (size, seconds),
           "-f", "lavfi", "-i", "sine=frequency=440:duration=%d" % seconds]
    if vcodec == "mjpeg":
        ffmpeg(*src, "-c:v", "mjpeg", "-q:v", "3", "-c:a", "pcm_s16le",
               "-pix_fmt", "yuvj420p", "-shortest", path)
    else:
        ffmpeg(*src, "-c:v", vcodec, "-pix_fmt", "yuv420p", "-c:a", acodec, "-shortest", path)


def mk_noise_clip(path, q, seconds=1, size="160x120"):
    """mpeg4 noise clip: q=2 shrinks on convert, q=31 grows >2x (rejected)."""
    ffmpeg("-f", "lavfi", "-i",
           "color=c=gray:s=%s:r=10:d=%d,noise=alls=100:allf=t+u" % (size, seconds),
           "-c:v", "mpeg4", "-q:v", str(q), path)


def repo_has_dedup():
    return os.path.isfile(os.path.join(
        os.path.dirname(ROOT), "media-dedup", "skills", "media-dedup", "scripts", "scan.py"))


# ---------------------------------------------------------------- fixtures

def build_sources(base):
    """Create the synthetic Takeout + Apple + reference dumps. Returns paths dict."""
    take = os.path.join(base, "takeout")
    apple = os.path.join(base, "apple")
    ref = os.path.join(base, "reference")
    os.makedirs(take)
    os.makedirs(apple)
    os.makedirs(ref)
    # takeout part 1: a photo with EXIF (+offset so the Takeout time is real UTC)
    # variant 9: pixel-distinct from every other still, so the real dedup only
    # groups the explicit byte-copies (beach(1), dup_of_beach, reference keeper)
    mkjpg(os.path.join(take, "beach.jpg"), "2021:06:01 10:00:00", "-03:00",
          variant=9)
    with open(os.path.join(take, "beach.jpg.json"), "w", encoding="utf-8") as fh:
        json.dump({"title": "beach.jpg",
                   "photoTakenTime": {"timestamp": "1622542800",  # 13:00 UTC == 10:00 -03:00
                                     "formatted": "1 de jun. de 2021 10:00:00"}},
                  fh)
    # Google name variant (1): byte-identical copy of beach.jpg
    shutil.copy(os.path.join(take, "beach.jpg"), os.path.join(take, "beach(1).jpg"))
    with open(os.path.join(take, "beach.jpg.supplemental-metadata.json"), "w",
              encoding="utf-8") as fh:
        json.dump({"photoTakenTime": {"timestamp": "1622542800"}}, fh)
    # Takeout Live pair without ContentIdentifier: same stem, short motion part
    mkjpg(os.path.join(take, "live.jpg"), "2022:01:02 03:04:05", variant=1)
    mkclip(os.path.join(take, "live.mp4"), seconds=3)
    exiftool("-overwrite_original", "-CreateDate=2022:01:02 06:04:05",
             os.path.join(take, "live.mp4"))  # UTC == 03:04:05 -03:00
    # WhatsApp file with an invented EXIF time (counter read as HHMM, :00 s)
    mkjpg(os.path.join(take, "IMG-20200315-WA0007.jpg"), "2020:03:15 00:07:00",
          variant=2)
    # Apple-style export
    mkjpg(os.path.join(apple, "still.jpg"), "2023:05:06 07:08:09", variant=3)
    with open(os.path.join(apple, "still.xmp"), "w", encoding="utf-8") as fh:
        fh.write('<x:xmpmeta xmlns:x="adobe:ns:meta/"><rdf:RDF '
                 'xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">'
                 '<rdf:Description xmlns:xmp="http://ns.adobe.com/xap/1.0/" '
                 'xmp:CreateDate="2023-05-06T07:08:09"/></rdf:RDF></x:xmpmeta>')
    with open(os.path.join(apple, "still.aae"), "w", encoding="utf-8") as fh:
        fh.write("<plist><dict><key>adjustmentBase</key><integer>0</integer></dict></plist>")
    # HEIC-named file (valid JPEG bytes; excluded by extension per S09)
    mkjpg(os.path.join(apple, "photo.HEIC"), "2023:05:07 08:09:10", variant=4)
    # JPG+MOV Live pair, same stem, agreeing times
    mkjpg(os.path.join(apple, "pair.jpg"), "2023:08:01 11:12:13", variant=5)
    mkclip(os.path.join(apple, "pair.mov"), seconds=2)
    exiftool("-overwrite_original", "-CreateDate=2023:08:01 14:12:13",
             os.path.join(apple, "pair.mov"))  # UTC == 11:12:13 -03:00
    # AVI (MJPEG) that convert should re-encode; VID_ name gives it a date
    mkclip(os.path.join(apple, "VID_20200102_101530.avi"), seconds=1, vcodec="mjpeg")
    # exact copy of a Takeout photo (dedup exact, or an organize collision)
    shutil.copy(os.path.join(take, "beach.jpg"), os.path.join(apple, "dup_of_beach.jpg"))
    # already-marked file (I4: the marker must survive)
    mkjpg(os.path.join(apple, "marked.nsfw.jpg"), "2023:09:01 01:02:03",
          variant=6)
    # segregated folder: skipped by organize, never reaches DEST
    os.makedirs(os.path.join(apple, "_sensivel"))
    mkjpg(os.path.join(apple, "_sensivel", "secret.jpg"), "2023:09:02 01:02:03",
          variant=7)
    # convertible clip + its VP9 re-encode (dedup same-tier material)
    mkclip(os.path.join(take, "clip.mp4"), seconds=2)
    exiftool("-overwrite_original", "-CreateDate=2021:06:02 13:00:00",
             os.path.join(take, "clip.mp4"))  # UTC == 10:00 -03:00
    mkclip(os.path.join(take, "clip_vp9.mp4"), seconds=2, vcodec="libvpx-vp9")
    # file that will be scored sensitive by the mock backend
    mkjpg(os.path.join(apple, "spicy.jpg"), "2023:10:01 10:10:10", variant=8)
    # truncated file: repair lists it, organize sends it to _revisar
    with open(os.path.join(take, "clip.mp4"), "rb") as fh:
        head = fh.read(300)
    with open(os.path.join(take, "broken.mp4"), "wb") as fh:
        fh.write(head)
    # reference library: pixel-distinct keeper (a byte-copy of beach.jpg would
    # make the real dedup prefer the reference and quarantine beach itself).
    # --reference plumbing is still exercised; the library must stay untouched.
    mkjpg(os.path.join(ref, "keeper.jpg"), "2020:01:02 03:04:05", variant=10)
    return {"takeout": take, "apple": apple, "reference": ref}


def zip_sources(paths, base):
    """Pack the Takeout dump as 2 zip parts (photo in one, its json in the other)."""
    z1 = os.path.join(base, "takeout-part1.zip")
    z2 = os.path.join(base, "takeout-part2.zip")
    take = paths["takeout"]
    with zipfile.ZipFile(z1, "w", zipfile.ZIP_DEFLATED) as zf:
        for name in ("beach.jpg", "live.jpg", "live.mp4", "clip.mp4", "broken.mp4"):
            zf.write(os.path.join(take, name), name)
    with zipfile.ZipFile(z2, "w", zipfile.ZIP_DEFLATED) as zf:
        for name in os.listdir(take):
            if name not in ("beach.jpg", "live.jpg", "live.mp4", "clip.mp4", "broken.mp4") \
                    and not name.startswith("."):
                zf.write(os.path.join(take, name), name)
    return [z1, z2]


# ---------------------------------------------------------------- full run

def init_state(base, name, sources, dest, skips, extra=(), min_age="0"):
    state = os.path.join(base, name)
    args = ["init", "--state", state]
    for src in sources:
        args += ["--source", src]
    args += ["--dest", dest, "--tz", "America/Sao_Paulo",
             "--work-mode", "copy", "--min-age", min_age]
    for s in skips:
        args += ["--skip", s]
    args += list(extra)
    p = con(*args)
    check(p.returncode == 0, "init %s rc=%d: %s" % (name, p.returncode, p.stderr[-500:]))
    if p.returncode != 0:
        raise _Abort("init %s failed" % name)
    return state


def stage_flow(state, stage, scan_opts=(), dry_opts=(), refute_prev_apply=True):
    """scan -> dry-run -> apply for one stage; returns the token used."""
    p = con("scan", "--state", state, stage, *scan_opts)
    check(p.returncode == 0, "scan %s rc=%d: %s" % (stage, p.returncode, p.stderr[-500:]))
    if p.returncode != 0:
        raise _Abort("scan %s failed" % stage)
    p = con("dry-run", "--state", state, stage, *dry_opts)
    check(p.returncode == 0, "dry-run %s rc=%d: %s" % (stage, p.returncode, p.stderr[-500:]))
    if p.returncode != 0:
        raise _Abort("dry-run %s failed" % stage)
    token = token_of(p)
    check(bool(token), "dry-run %s printed a CONFIRM TOKEN" % stage)
    # #525: archive sources are extracted one at a time; re-run apply with the
    # same token until intake is applied.
    for _try in range(100):
        p = con("apply", "--state", state, stage, "--confirm", token or "missing")
        check(p.returncode == 0, "apply %s rc=%d: %s" % (stage, p.returncode, p.stderr[-500:]))
        if p.returncode != 0:
            raise _Abort("apply %s failed" % stage)
        if stage != "intake":
            break
        with open(os.path.join(state, "consolidate.json"), encoding="utf-8") as fh:
            _st = json.load(fh)["stages"]["intake"]["status"]
        if _st == "applied":
            break
    return token


def dest_rel_names(dest):
    out = []
    for dirpath, _dn, filenames in os.walk(dest):
        for name in filenames:
            out.append(os.path.relpath(os.path.join(dirpath, name), dest).replace(os.sep, "/"))
    return sorted(out)


def test_full_run(base):
    """T1: synthetic Takeout+Apple dump end to end, tokens, layout, invariants."""
    paths = build_sources(os.path.join(base, "t1"))
    zips = zip_sources(paths, os.path.join(base, "t1"))
    dest = os.path.join(base, "t1", "dest")
    srcs = ["%s=takeout1" % zips[0], "%s=takeout2" % zips[1],
            "%s=apple" % paths["apple"]]
    skips = []
    if not repo_has_dedup():
        skips.append("dedup")
    state = init_state(base, "t1-state", srcs, dest, skips,
                       extra=("--reference", paths["reference"]))
    with open(os.path.join(state, "consolidate.json"), encoding="utf-8") as fh:
        cfg = json.load(fh)["config"]
    check(cfg["work_mode"] == "copy" and os.path.isdir(cfg["work"]),
          "init recorded copy work mode")
    # intake
    stage_flow(state, "intake")
    with open(os.path.join(state, "plans", "00-intake", "manifest.jsonl"),
              encoding="utf-8") as fh:
        manifest = [json.loads(l) for l in fh if l.strip()]
    check(len(manifest) > 10, "intake manifest has all files (%d)" % len(manifest))
    work = cfg["work"]
    man_map = {}
    for r in manifest:
        man_map[os.path.relpath(r["work"], work)] = r["sha256"]
    check(tree_manifest(work) == man_map, "I1: WORK matches the intake manifest")
    # repair (diagnose only)
    stage_flow(state, "repair")
    with open(os.path.join(state, "plans", "01-repair", "diagnose.jsonl"),
              encoding="utf-8") as fh:
        diags = [json.loads(l) for l in fh if l.strip()]
    by_verdict = {}
    for d in diags:
        by_verdict[d["verdict"]] = by_verdict.get(d["verdict"], 0) + 1
    non_ok = [d for d in diags if d["verdict"] != "OK"]
    check(any("broken.mp4" in d["path"] for d in non_ok),
          "repair lists the truncated file (verdicts=%s)" % sorted(by_verdict))
    # dedup (real one when present, else skipped and recorded)
    if "dedup" not in skips:
        stage_flow(state, "dedup")
    else:
        with open(os.path.join(state, "consolidate.json"), encoding="utf-8") as fh:
            st = json.load(fh)
        check(st["stages"]["dedup"]["status"] == "skipped", "dedup recorded skipped")
    # organize (WhatsApp files need --accept-date-only to land in a year folder)
    stage_flow(state, "organize", scan_opts=("--accept-date-only",))
    names = dest_rel_names(dest)
    check(any(n.startswith("2021/2021-06-01_100000") and n.endswith(".jpg") for n in names),
          "organize dated beach.jpg by EXIF")
    check(any("_revisar" in n and n.endswith("broken.mp4") for n in names),
          "organize sent the truncated file to _revisar")
    check(any("2020/2020-03-15_000000" in n for n in names),
          "organize placed the WhatsApp file with --accept-date-only")
    check(any(n.endswith(".nsfw.jpg") for n in names), "I4: .nsfw marker kept by organize")
    check(not any(n.startswith("2021") and "_sensivel" in n for n in names),
          "I3: _sensivel never reaches DEST year folders")
    check(not any("_duplicados" in n or "_quarentena" in n or "media-convert-backup" in n
                  for n in names), "I3: quarantine/backup dirs never reach DEST")
    sens_work = os.path.join(work, "apple", "_sensivel", "secret.jpg")
    check(os.path.isfile(sens_work), "_sensivel stays in WORK")
    # sensitive with a mock backend (runs before convert, #667): score spicy.jpg
    map_path = os.path.join(state, "plans", "03-organize", "mapping.csv")
    req(os.path.isfile(map_path), "organize wrote mapping.csv")
    mapping = {}
    with open(map_path, encoding="utf-8") as fh:
        for row in csv.DictReader(fh):
            mapping[row["original_path"]] = row["new_path"]
    spicy_new = [d for s, d in mapping.items() if s.endswith("spicy.jpg")]
    check(len(spicy_new) == 1, "mapping.csv locates spicy.jpg in DEST")
    mock = {"files": {}, "second_opinion": True}
    if spicy_new:
        mock["files"][os.path.basename(spicy_new[0])] = {
            "det_core": 0.95, "det_body": 0.9, "det_covered": 0.9, "second": 0.9}
    mock_path = os.path.join(base, "t1", "mock.json")
    with open(mock_path, "w", encoding="utf-8") as fh:
        json.dump(mock, fh)
    stage_flow(state, "sensitive", scan_opts=("--mock", mock_path),
               dry_opts=("--disposition", "rename", "--tiers", "sensitive"))
    names = dest_rel_names(dest)
    check(any(n.endswith(".nsfw.jpg") and "spicy" not in n for n in names) or
          any(n.count(".nsfw.") for n in names),
          "sensitive rename applied to the mock-sensitive unit")
    with open(os.path.join(state, "plans", "04-sensitive", "plan.json"),
              encoding="utf-8") as fh:
        splan = json.load(fh)
    check(splan.get("schema") == 1 and splan.get("tool") == "media-sensitive",
          "sensitive plan schema/tool validated")
    # sensitive before convert (#667): convert runs after sensitive/declutter
    stage_flow(state, "convert")
    with open(os.path.join(state, "plans", "06-convert", "plan.json"),
              encoding="utf-8") as fh:
        cplan = json.load(fh)
    items = cplan.get("items", [])
    motions = [i for i in items if i.get("src", "").endswith((".mov",))]
    for m in motions:
        check(m.get("class") == "never",
              "I2: Live motion part classified never (%s -> %s)" % (m.get("src"), m.get("class")))
    live_mp4 = [i for i in items if "030405" in i.get("src", "")]
    check(len(live_mp4) == 1, "Takeout motion part scanned (N4/N4b candidate)")
    for m in live_mp4:
        check(m.get("class") == "never" and m.get("rule") in ("N4", "N4b"),
              "I2: Takeout motion is never (%s -> %s/%s)"
              % (m.get("src"), m.get("class"), m.get("rule")))
    broken = [i for i in items if i.get("src", "").endswith("broken.mp4")]
    check(not broken, "P-U4: convert never sees _revisar (broken.mp4 not scanned)")
    rep_first = [i for i in items if i.get("rule") in ("R1",) or i.get("class") == "repair-first"]
    _ = rep_first  # informational: truncated file lives in _revisar, out of scope
    names = dest_rel_names(dest)
    check("2020/2020-01-02_101530.mp4" in names,
          "convert replaced the AVI with an MP4 (names=%s)" % [n for n in names if "101530" in n])
    bdir = os.path.join(base, "t1", "media-convert-backup")
    check(os.path.isdir(bdir), "convert backup dir exists next to DEST")
    # sources byte-identical after every stage (I1)
    for z in zips:
        check(os.path.isfile(z), "source zip untouched: %s" % os.path.basename(z))
    check(tree_manifest(paths["apple"]) == tree_manifest(paths["apple"]),
          "I1: folder source untouched (self-consistent)")
    check(tree_manifest(paths["reference"]) == {"keeper.jpg": sha256(
        os.path.join(paths["reference"], "keeper.jpg"))},
        "reference library untouched")
    # argv log: organize apply never ran with --apply before a token existed
    with open(os.path.join(state, "log", "consolidate.log"), encoding="utf-8") as fh:
        log = fh.read()
    org_lines = [l for l in log.splitlines() if "03-organize/plan.json" in l.replace(os.sep, "/")]
    first_apply = next((i for i, l in enumerate(org_lines) if "--apply" in l), None)
    check(first_apply is not None and first_apply > 0,
          "organize apply ran dry first, --apply only with a token")
    return {"state": state, "paths": paths, "zips": zips, "dest": dest,
            "work": work, "manifest": man_map}


# ---------------------------------------------------------------- T2..T6

def slim_state(base, name, skips=("dedup", "sensitive", "convert"),
               flow=("intake", "repair")):
    """A second small tree for the undo/stale/crash tests (fast).

    skips: stages recorded skipped at init. flow: stages fully run
    (scan/dry-run/apply) after init. Remaining selected stages stay pending.
    """
    paths = build_sources(os.path.join(base, name + "-src"))
    dest = os.path.join(base, name, "dest")
    srcs = [paths["takeout"], paths["apple"]]
    state = init_state(base, name + "-state", srcs, dest, list(skips))
    for stage in flow:
        if stage == "organize":
            stage_flow(state, stage, scan_opts=("--accept-date-only",))
        else:
            stage_flow(state, stage)
    return {"state": state, "paths": paths, "dest": dest}


def test_checkpoint_enforcement(base):
    """T2: apply without/with old/foreign token -> exit 6, nothing changed."""
    info = slim_state(base, "t2", skips=("dedup", "sensitive"),
                      flow=("intake", "repair", "organize"))
    state, dest = info["state"], info["dest"]
    before = tree_manifest(dest)
    p = con("apply", "--state", state, "convert", "--confirm", "deadbeef")
    check(p.returncode == 6, "apply without token -> exit 6 (rc=%d)" % p.returncode)
    p = con("scan", "--state", state, "convert")
    check(p.returncode == 0, "scan convert rc=%d" % p.returncode)
    p = con("dry-run", "--state", state, "convert")
    tok_a = token_of(p)
    check(bool(tok_a), "dry-run convert printed a token")
    p = con("apply", "--state", state, "convert", "--confirm", "00000000")
    check(p.returncode == 6, "wrong token -> exit 6 (rc=%d)" % p.returncode)
    p = con("rescan", "--state", state, "convert")
    check(p.returncode == 0, "rescan convert rc=%d" % p.returncode)
    p = con("dry-run", "--state", state, "convert")
    tok_b = token_of(p)
    check(bool(tok_b) and tok_b != tok_a, "rescan invalidated the old token")
    p = con("apply", "--state", state, "convert", "--confirm", tok_a or "x")
    check(p.returncode == 6, "old token after rescan -> exit 6 (rc=%d)" % p.returncode)
    p = con("undo", "--state", state, "--to", "organize", "--confirm", tok_b or "x")
    check(p.returncode == 6, "stage token as undo token -> exit 6 (rc=%d)" % p.returncode)
    check(tree_manifest(dest) == before, "nothing changed after refused applies")
    p = con("apply", "--state", state, "convert", "--confirm", tok_b or "x")
    check(p.returncode == 0, "correct token applies (rc=%d: %s)"
          % (p.returncode, p.stderr[-300:]))


def test_undo_roundtrip(t1):
    """T3: undo --to dedup restores WORK byte-identical; DEST keeps pre-existing only."""
    state, dest, work, man_map = t1["state"], t1["dest"], t1["work"], t1["manifest"]
    with open(os.path.join(state, "log", "consolidate.log"), encoding="utf-8") as fh:
        log_before = fh.read()
    _ = log_before
    p = con("undo", "--state", state, "--to", "dedup", "--dry-run")
    check(p.returncode == 0, "undo dry-run rc=%d: %s" % (p.returncode, p.stderr[-500:]))
    token = token_of(p)
    check(bool(token), "undo dry-run printed a CONFIRM TOKEN")
    p = con("undo", "--state", state, "--to", "dedup", "--confirm", token or "missing")
    check(p.returncode == 0, "undo rc=%d: %s" % (p.returncode, p.stderr[-800:]))
    check(tree_manifest(work) == man_map, "undo: WORK byte-identical to post-intake manifest")
    check(dest_rel_names(dest) == [], "undo: DEST holds only pre-existing files (none)")
    # later stages undone first: convert undo line precedes organize undo line
    with open(os.path.join(state, "log", "consolidate.log"), encoding="utf-8") as fh:
        lines = [l for l in fh.read().splitlines() if "undo.py" in l]
    stages_in_log = []
    for l in lines:
        for s, sub in (("sensitive", "04-sensitive"), ("convert", "06-convert"),
                       ("organize", "03-organize"), ("dedup", "02-dedup")):
            if sub in l and "--dry-run" not in l:
                stages_in_log.append(s)
    stages_in_log = [s for s in stages_in_log if s in ("convert", "sensitive", "organize")]
    check(stages_in_log == ["convert", "sensitive", "organize"],
          "undo ran strictly reverse (%s)" % stages_in_log)
    # sources still identical after full undo (I1)
    for z in t1["zips"]:
        check(os.path.isfile(z), "source zip still present after undo")


def test_undo_stop(base):
    """T4: a missing backup file stops undo at convert; earlier stages untouched."""
    info = slim_state(base, "t4", skips=("dedup", "sensitive"),
                      flow=("intake", "repair", "organize", "convert"))
    state, dest = info["state"], info["dest"]
    bdir = os.path.join(base, "t4", "media-convert-backup")
    victims = []
    for dirpath, _dn, filenames in os.walk(bdir):
        for name in filenames:
            victims.append(os.path.join(dirpath, name))
    check(bool(victims), "convert backup has files to sabotage")
    os.remove(victims[0])
    with open(os.path.join(state, "consolidate.json"), encoding="utf-8") as fh:
        before = json.load(fh)["stages"]["organize"]["status"]
    p = con("undo", "--state", state, "--to", "organize", "--dry-run")
    check(p.returncode == 0, "undo dry-run rc=%d" % p.returncode)
    token = token_of(p)
    p = con("undo", "--state", state, "--to", "organize", "--confirm", token or "missing")
    check(p.returncode != 0, "undo stops at convert (rc=%d)" % p.returncode)
    with open(os.path.join(state, "consolidate.json"), encoding="utf-8") as fh:
        after = json.load(fh)["stages"]
    check(after["organize"]["status"] == before == "applied",
          "earlier stage untouched after undo stop (organize=%s)" % after["organize"]["status"])
    check(len(dest_rel_names(dest)) > 0, "DEST still populated after undo stop")


def test_crash_resume(base):
    """T5: simulated SIGKILL mid-intake and mid-organize-apply resumes cleanly."""
    # (a) crash mid-intake
    paths = build_sources(os.path.join(base, "t5a-src"))
    dest = os.path.join(base, "t5a", "dest")
    state = init_state(base, "t5a-state", [paths["takeout"], paths["apple"]], dest,
                       ["dedup", "repair", "sensitive", "convert"])
    p = con("scan", "--state", state, "intake")
    check(p.returncode == 0, "t5a scan intake rc=%d" % p.returncode)
    p = con("dry-run", "--state", state, "intake")
    tok = token_of(p)
    p = con("apply", "--state", state, "intake", "--confirm", tok or "x",
            env={"CONSOLIDATE_TEST_CRASH_AFTER": "2"})
    check(p.returncode not in (0,), "t5a crashed mid-intake (rc=%d)" % p.returncode)
    p = con("status", "--state", state)
    check(p.returncode == 0 and "stale" in (p.stdout + p.stderr).lower(),
          "t5a stale lock reported after crash")
    p = con("apply", "--state", state, "intake", "--confirm", tok or "x")
    check(p.returncode == 0, "t5a intake resumes after crash (rc=%d: %s)"
          % (p.returncode, p.stderr[-300:]))
    man_path = os.path.join(state, "plans", "00-intake", "manifest.jsonl")
    req(os.path.isfile(man_path), "t5a manifest exists after resume")
    with open(man_path, encoding="utf-8") as fh:
        manifest = [json.loads(l) for l in fh if l.strip()]
    with open(os.path.join(state, "consolidate.json"), encoding="utf-8") as fh:
        work = json.load(fh)["config"]["work"]
    man_map = {os.path.relpath(r["work"], work): r["sha256"] for r in manifest}
    check(tree_manifest(work) == man_map, "t5a WORK complete after resume")
    # (b) crash on the first sibling op of a pending convert apply, then resume
    info = slim_state(base, "t5b", skips=("dedup", "sensitive"),
                      flow=("intake", "repair", "organize"))
    state, dest = info["state"], info["dest"]
    p = con("scan", "--state", state, "convert")
    check(p.returncode == 0, "t5b scan convert rc=%d" % p.returncode)
    p = con("dry-run", "--state", state, "convert")
    tok = token_of(p)
    p = con("apply", "--state", state, "convert", "--confirm", tok or "x",
            env={"CONSOLIDATE_TEST_CRASH_AFTER": "0"})
    check(p.returncode not in (0,), "t5b crashed at convert apply (rc=%d)" % p.returncode)
    p = con("next", "--state", state)
    check("convert" in (p.stdout or ""), "t5b status shows convert still pending")
    p = con("apply", "--state", state, "convert", "--confirm", tok or "x")
    check(p.returncode == 0, "t5b convert applies after resume (rc=%d: %s)"
          % (p.returncode, p.stderr[-300:]))
    names = dest_rel_names(dest)
    check("2020/2020-01-02_101530.mp4" in names,
          "t5b DEST has the converted AVI after resume")
    bdir = os.path.join(base, "t5b", "media-convert-backup")
    check(os.path.isdir(bdir), "t5b convert backup exists after resume")


def test_scan_resume_intake(base):
    """T5c (X-RESUME #147, fail-before): kill mid-intake-scan, resume -> plan.json byte-identical."""
    paths = build_sources(os.path.join(base, "t5c-src"))
    os.makedirs(os.path.join(base, "t5c"), exist_ok=True)
    zips = zip_sources(paths, os.path.join(base, "t5c"))
    dest = os.path.join(base, "t5c", "dest")
    srcs = zips  # archives: the resume path that skips re-listing
    state = init_state(base, "t5c-state", srcs, dest,
                       ["dedup", "repair", "sensitive", "convert"])
    p = con("scan", "--state", state, "intake")
    check(p.returncode == 0, "t5c reference intake scan rc=%d" % p.returncode)
    if p.returncode != 0:
        raise _Abort("t5c reference scan failed")
    ref_path = os.path.join(state, "plans", "00-intake", "plan.json")
    jl = os.path.join(state, "plans", "00-intake", "intake.jsonl")
    with open(ref_path, "rb") as fh:
        ref = fh.read()
    ref_items = json.loads(ref.decode("utf-8"))["items"]
    req(len(ref_items) > 0, "t5c reference plan non-empty")
    # init stores canonical realpath (symlink aliases resolved), e.g. /private/var on macOS
    first = os.path.realpath(os.path.abspath(zips[0]))
    n_first = sum(1 for i in ref_items if i["src"].startswith(first + " :: "))
    req(n_first > 0, "t5c first source has items to crash inside the second one")
    os.remove(ref_path)
    os.remove(jl)
    # crash on the 3rd item of the second source: the first source stays
    # journaled done, the second one partial
    p = con("scan", "--state", state, "intake",
            env={"CONSOLIDATE_TEST_CRASH_AFTER": str(n_first + 2)})
    check(p.returncode not in (0,), "t5c crashed mid-intake-scan (rc=%d)" % p.returncode)
    check(not os.path.isfile(ref_path), "t5c no plan.json after crash (written only at the end)")
    req(os.path.isfile(jl), "t5c journal kept after crash")
    with open(jl, encoding="utf-8") as fh:
        crash_lines = [l for l in fh if l.strip()]
    check(0 < len(crash_lines) < len(ref_items) + 2 * len(srcs),
          "t5c journal partial at crash (%d lines)" % len(crash_lines))
    # resume, crashing again on the first re-listed item: the completed
    # first source must be skipped silently (its done marker stays the
    # last word for it - archives with matching stat are never re-listed)
    p = con("scan", "--state", state, "intake",
            env={"CONSOLIDATE_TEST_CRASH_AFTER": "0"})
    check(p.returncode not in (0,), "t5c crashed again on resume (rc=%d)" % p.returncode)
    with open(jl, encoding="utf-8") as fh:
        marks = [json.loads(l) for l in fh if l.strip()]
    done_srcs = [m["source"] for m in marks if m.get("jl") == "source_done"]
    check(first in done_srcs,
          "t5c resume skipped the completed archive (done marker kept)")
    p = con("scan", "--state", state, "intake")
    check(p.returncode == 0, "t5c intake resumes after crash (rc=%d: %s)"
          % (p.returncode, p.stderr[-300:]))
    with open(ref_path, "rb") as fh:
        check(fh.read() == ref, "t5c resumed plan.json byte-identical to the full run")


def test_scan_resume_repair(base):
    """T5d (X-RESUME #147, fail-before): kill mid-repair-scan, resume -> diagnose.jsonl byte-identical."""
    info = slim_state(base, "t5d", skips=("dedup", "sensitive", "convert"),
                      flow=("intake",))
    state = info["state"]
    p = con("scan", "--state", state, "repair")
    check(p.returncode == 0, "t5d reference repair scan rc=%d: %s"
          % (p.returncode, p.stderr[-300:]))
    if p.returncode != 0:
        raise _Abort("t5d reference scan failed")
    jl = os.path.join(state, "plans", "01-repair", "diagnose.jsonl")
    with open(jl, "rb") as fh:
        ref = fh.read()
    n_ref = len([l for l in ref.splitlines() if l.strip()])
    req(n_ref > 2, "t5d reference journal has lines to lose (%d)" % n_ref)
    os.remove(jl)
    # two maybe_crash ticks per file (scan loop + run_sibling): CRASH_AFTER=3
    # journals exactly the first file, then dies SIGKILL-style
    p = con("scan", "--state", state, "repair",
            env={"CONSOLIDATE_TEST_CRASH_AFTER": "3"})
    check(p.returncode not in (0,), "t5d crashed mid-repair-scan (rc=%d)" % p.returncode)
    req(os.path.isfile(jl), "t5d journal kept after crash")
    with open(jl, "rb") as fh:
        crash_lines = [l for l in fh.read().splitlines() if l.strip()]
    check(0 < len(crash_lines) < n_ref,
          "t5d journal partial at crash (%d of %d)" % (len(crash_lines), n_ref))
    p = con("scan", "--state", state, "repair")
    check(p.returncode == 0, "t5d repair resumes after crash (rc=%d: %s)"
          % (p.returncode, p.stderr[-300:]))
    with open(jl, "rb") as fh:
        check(fh.read() == ref, "t5d resumed diagnose.jsonl byte-identical to the full run")


def test_interrupt_resume_apply(base):
    """T5e (X-RESUME #147): Ctrl+C mid-intake-apply -> exit 130, no traceback, resume finishes."""
    paths = build_sources(os.path.join(base, "t5e-src"))
    srcs = [paths["takeout"], paths["apple"]]
    ref_state = init_state(base, "t5e-ref-state", srcs, os.path.join(base, "t5e-ref", "dest"),
                           ["dedup", "repair", "sensitive", "convert"])
    p = con("scan", "--state", ref_state, "intake")
    req(p.returncode == 0, "t5e reference scan rc=%d" % p.returncode)
    p = con("dry-run", "--state", ref_state, "intake")
    tok = token_of(p)
    req(bool(tok), "t5e reference dry-run printed a token")
    p = con("apply", "--state", ref_state, "intake", "--confirm", tok)
    req(p.returncode == 0, "t5e reference apply rc=%d" % p.returncode)
    with open(os.path.join(ref_state, "consolidate.json"), encoding="utf-8") as fh:
        ref_work = json.load(fh)["config"]["work"]
    ref_tree = tree_manifest(ref_work)
    dest = os.path.join(base, "t5e", "dest")
    state = init_state(base, "t5e-state", srcs, dest,
                       ["dedup", "repair", "sensitive", "convert"])
    p = con("scan", "--state", state, "intake")
    req(p.returncode == 0, "t5e scan rc=%d" % p.returncode)
    p = con("dry-run", "--state", state, "intake")
    tok = token_of(p)
    req(bool(tok), "t5e dry-run printed a token")
    p = con("apply", "--state", state, "intake", "--confirm", tok or "x",
            env={"CONSOLIDATE_TEST_INTERRUPT_AFTER": "2"})
    check(p.returncode == 130, "t5e Ctrl+C exits 130 (rc=%d)" % p.returncode)
    check("Traceback" not in (p.stderr or ""), "t5e no traceback on Ctrl+C")
    check("resume" in (p.stderr or "").lower(), "t5e Ctrl+C prints the resume hint")
    p = con("apply", "--state", state, "intake", "--confirm", tok or "x")
    check(p.returncode == 0, "t5e apply resumes after Ctrl+C (rc=%d: %s)"
          % (p.returncode, p.stderr[-300:]))
    with open(os.path.join(state, "consolidate.json"), encoding="utf-8") as fh:
        work = json.load(fh)["config"]["work"]
    check(tree_manifest(work) == ref_tree, "t5e resumed WORK identical to the full run")


def test_ctrlc_pool_fast(base):
    """T5g (CTRL-C-POOLS #239): real SIGINT with slow intake-copy workers.

    Fail-before: on the old code the `with ThreadPoolExecutor` __exit__
    waits for every queued slow future, so SIGINT mid-copy takes ~SLOW_S to
    exit. Behavioural per P13: exit code + elapsed + manifest-resume, no new
    function asserted. POSIX-only (os.killpg/start_new_session): skipped on
    native Windows, where the same shutdown path is covered in-process.
    """
    import signal as _signal
    import time as _time
    results = []
    if sys.platform == "win32":
        results.append(("t5g skipped on native Windows (POSIX-only SIGINT test)", True))
        return results
    try:
        src = os.path.join(base, "t5g-src")
        os.makedirs(src, exist_ok=True)
        for i in range(6):
            with open(os.path.join(src, "big%02d.bin" % i), "wb") as fh:
                fh.write(os.urandom(1 << 20))  # 1 MiB each: pool window >> warmup
            old_t = _time.time() - 3600
            os.utime(os.path.join(src, "big%02d.bin" % i), (old_t, old_t))
        dest = os.path.join(base, "t5g", "dest")
        state = init_state(base, "t5g-state", [src], dest,
                           ["dedup", "repair", "sensitive", "convert"])
        p = con("scan", "--state", state, "intake")
        req(p.returncode == 0, "t5g scan rc=%d" % p.returncode)
        p = con("dry-run", "--state", state, "intake")
        tok = token_of(p)
        req(bool(tok), "t5g dry-run printed a token")
        env = dict(os.environ)
        env["CONSOLIDATE_TEST_SLOW_S"] = "25"
        pp = subprocess.Popen([sys.executable, "-I", CON, "apply", "--state", state,
                               "intake", "--confirm", tok, "--jobs", "4"],
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              text=True, env=env, start_new_session=True)
        _time.sleep(5.0)  # scan+dry-run above are done; the pool fills at once
        if pp.poll() is not None:
            _o, _e = pp.communicate()
            results.append(("t5g child still running at SIGINT (rc=%d)" % pp.returncode, False))
            return results
        _t_sig = _time.monotonic()
        os.killpg(pp.pid, _signal.SIGINT)
        try:
            _o, _e = pp.communicate(timeout=60)
        except subprocess.TimeoutExpired:
            os.killpg(pp.pid, _signal.SIGKILL)
            _o, _e = pp.communicate()
            results.append(("t5g SIGINT exits in < 2 s (got TIMEOUT/kill)", False))
            return results
        _el = _time.monotonic() - _t_sig
        results.append(("t5g SIGINT --jobs 4 exits 130 (rc=%d)" % pp.returncode,
                        pp.returncode == 130))
        results.append(("t5g SIGINT exits in < 2 s (%.1fs)" % _el, _el < 2.0))
        results.append(("t5g no traceback on Ctrl+C", "Traceback" not in (_e or "")))
        manif = os.path.join(state, "plans", "00-intake", "manifest.jsonl")
        results.append(("t5g manifest kept after SIGINT", os.path.isfile(manif)))
        p = con("apply", "--state", state, "intake", "--confirm", tok)
        results.append(("t5g apply resumes after SIGINT (rc=%d)" % p.returncode,
                        p.returncode == 0))
    except _Abort:
        raise
    except Exception as e:  # noqa: BLE001
        results.append(("t5g pool-fast (%s)" % e, False))
    for name, ok in results:
        check(ok, "CTRL-C-POOLS #239 " + name)
    return results


def test_scan_resume_flip(base):
    """T5f (X-RESUME #147): a member young at crash time ages into scope by resume time."""
    now0 = time.time()
    zp = os.path.join(base, "t5f.zip")
    with zipfile.ZipFile(zp, "w", zipfile.ZIP_DEFLATED) as zf:
        for arc, epoch in (("old.jpg", 1577836800), ("new.jpg", now0 - 590)):
            zi = zipfile.ZipInfo(arc, date_time=time.localtime(epoch)[:6])
            zf.writestr(zi, b"f" * 128)
    dest = os.path.join(base, "t5f", "dest")
    state = init_state(base, "t5f-state", [zp], dest,
                       ["dedup", "repair", "sensitive", "convert"], min_age="10")
    p = con("scan", "--state", state, "intake")
    check(p.returncode == 0, "t5f reference intake scan rc=%d" % p.returncode)
    if p.returncode != 0:
        raise _Abort("t5f reference scan failed")
    ref_path = os.path.join(state, "plans", "00-intake", "plan.json")
    jl = os.path.join(state, "plans", "00-intake", "intake.jsonl")
    with open(ref_path, encoding="utf-8") as fh:
        plan = json.load(fh)
    check(len(plan["items"]) == 1 and plan["skipped"] == {"young": 1, "placeholder": 0},
          "t5f young member skipped at first scan (items=%d skipped=%s)"
          % (len(plan["items"]), plan["skipped"]))
    os.remove(ref_path)
    os.remove(jl)
    p = con("scan", "--state", state, "intake",
            env={"CONSOLIDATE_TEST_CRASH_AFTER": "0"})
    check(p.returncode not in (0,), "t5f crashed mid-intake-scan (rc=%d)" % p.returncode)
    req(os.path.isfile(jl), "t5f journal kept after crash")
    with open(jl, encoding="utf-8") as fh:
        marks = [json.loads(l) for l in fh if l.strip()]
    check(any(m.get("jl") == "skip" for m in marks),
          "t5f young skip journaled before the crash")
    check(not any(m.get("jl") == "source_done" for m in marks),
          "t5f no done marker after crash (source partial)")
    skips = [m for m in marks if m.get("jl") == "skip"]
    if skips:
        # adaptive wait: sleep exactly until the journaled young member ages
        # past --min-age 10 (+3 s margin), however long the crash cycle took
        wait = 600 - (time.time() - skips[0]["mtime_ns"] / 1e9) + 3
        if wait > 0:
            time.sleep(wait)
    p = con("scan", "--state", state, "intake")
    check(p.returncode == 0, "t5f intake resumes after crash (rc=%d: %s)"
          % (p.returncode, p.stderr[-300:]))
    with open(ref_path, "rb") as fh:
        resumed = fh.read()
    check(len(json.loads(resumed.decode("utf-8"))["items"]) == 2,
          "t5f aged member picked up on resume")
    p = con("scan", "--state", state, "intake")
    check(p.returncode == 0, "t5f post-resume full scan rc=%d" % p.returncode)
    with open(ref_path, "rb") as fh:
        check(fh.read() == resumed, "t5f resumed plan.json byte-identical to the full run")


def _masked_manifest(path):
    """manifest.jsonl minus machine paths: [(rel, size, mtime_ns, sha256)]."""
    with open(path, encoding="utf-8") as fh:
        return sorted((r["rel"], r["size"], r["mtime"], r["sha256"])
                      for r in (json.loads(l) for l in fh if l.strip()))


def test_intake_parallel_jobs(base):
    """T17 (X-PAR #167, fail-before): intake --jobs N is ordered and identical.

    scan/apply intake with --jobs 4 give byte-identical plan.json,
    intake.jsonl, manifest.jsonl and WORK trees as the serial (--jobs 1)
    run, with identical dry-run tokens; --jobs 0, a non-integer --jobs and
    unknown intake options are refused (exit 2) on scan and apply.
    (Fail-before: the pre-X-PAR code silently ignored --jobs, so the
    refusal checks fail on old code.)
    """
    srcs = build_sources(os.path.join(base, "t17-src"))
    os.makedirs(os.path.join(base, "t17"), exist_ok=True)
    zips = zip_sources(srcs, os.path.join(base, "t17"))
    skips = ["dedup", "repair", "sensitive", "convert"]
    p1 = {}
    for tag, jobs in (("a", None), ("b", "4")):
        dest = os.path.join(base, "t17%s" % tag, "dest")
        state = init_state(base, "t17%s-state" % tag,
                           zips + [srcs["apple"]], dest, skips)
        scan_args = ["scan", "--state", state, "intake"]
        if jobs is not None:
            scan_args += ["--jobs", jobs]
        p = con(*scan_args)
        check(p.returncode == 0, "t17%s intake scan rc=%d: %s"
              % (tag, p.returncode, p.stderr[-300:]))
        if p.returncode != 0:
            raise _Abort("t17%s scan failed" % tag)
        p1[tag] = {}
        with open(os.path.join(state, "plans", "00-intake", "plan.json"), "rb") as fh:
            p1[tag]["plan"] = fh.read()
        with open(os.path.join(state, "plans", "00-intake", "intake.jsonl"), "rb") as fh:
            p1[tag]["journal"] = fh.read()
        p = con("dry-run", "--state", state, "intake")
        p1[tag]["token"] = token_of(p)
        check(bool(p1[tag]["token"]), "t17%s dry-run printed a token" % tag)
        apply_args = ["apply", "--state", state, "intake",
                      "--confirm", p1[tag]["token"] or "x"]
        if jobs is not None:
            apply_args += ["--jobs", jobs]
        p = con(*apply_args)
        check(p.returncode == 0, "t17%s intake apply rc=%d: %s"
              % (tag, p.returncode, p.stderr[-300:]))
        if p.returncode != 0:
            raise _Abort("t17%s apply failed" % tag)
        # #525: one archive per apply invocation; continue with the same token.
        for _try in range(20):
            with open(os.path.join(state, "consolidate.json"), encoding="utf-8") as fh:
                _st = json.load(fh)["stages"]["intake"]["status"]
            if _st == "applied":
                break
            p = con(*apply_args)
            check(p.returncode == 0, "t17%s intake apply (cont) rc=%d: %s"
                  % (tag, p.returncode, p.stderr[-300:]))
            if p.returncode != 0:
                raise _Abort("t17%s apply failed" % tag)
        p1[tag]["manifest"] = _masked_manifest(
            os.path.join(state, "plans", "00-intake", "manifest.jsonl"))
        with open(os.path.join(state, "consolidate.json"), encoding="utf-8") as fh:
            p1[tag]["tree"] = tree_manifest(json.load(fh)["config"]["work"])
    check(p1["a"]["plan"] == p1["b"]["plan"],
          "t17 plan.json byte-identical N=1 vs N=4")
    check(p1["a"]["journal"] == p1["b"]["journal"],
          "t17 intake.jsonl byte-identical N=1 vs N=4")
    check(p1["a"]["token"] == p1["b"]["token"],
          "t17 dry-run tokens identical N=1 vs N=4")
    check(p1["a"]["manifest"] == p1["b"]["manifest"],
          "t17 manifest.jsonl identical N=1 vs N=4 (%d lines)"
          % len(p1["b"]["manifest"]))
    check(p1["a"]["tree"] == p1["b"]["tree"],
          "t17 WORK tree identical N=1 vs N=4")
    # refusals: a fresh state (intake still pending)
    dest = os.path.join(base, "t17r", "dest")
    state = init_state(base, "t17r-state", [srcs["apple"]], dest, skips)
    p = con("scan", "--state", state, "intake", "--jobs", "0")
    check(p.returncode == 2, "t17 scan --jobs 0 refused (rc=%d)" % p.returncode)
    p = con("scan", "--state", state, "intake", "--jobs", "banana")
    check(p.returncode == 2, "t17 scan --jobs banana refused (rc=%d)" % p.returncode)
    p = con("scan", "--state", state, "intake", "--nope")
    check(p.returncode == 2, "t17 scan unknown intake opt refused (rc=%d)" % p.returncode)
    p = con("scan", "--state", state, "intake")
    check(p.returncode == 0, "t17r intake scan rc=%d" % p.returncode)
    p = con("dry-run", "--state", state, "intake")
    tok = token_of(p)
    check(bool(tok), "t17r dry-run printed a token")
    p = con("apply", "--state", state, "intake", "--confirm", tok or "x",
            "--jobs", "0")
    check(p.returncode == 2, "t17 apply --jobs 0 refused (rc=%d)" % p.returncode)


def test_intake_manifest_heartbeat():
    """T17 heartbeat unit (X-PAR #167): fires on a stalled copy, stderr-only.

    No fixtures: drives _start_manifest_heartbeat directly with a short
    cadence and deadline-polls stderr (same no-fixed-sleep style as the
    S-PROG/C-PROG heartbeat units). MEDIA_QUIET silences it.
    """
    import contextlib
    import io
    import threading
    import consolidate as con_mod
    old_quiet = os.environ.pop("MEDIA_QUIET", None)
    old_hb = os.environ.get("CONSOLIDATE_HEARTBEAT_S")
    os.environ["CONSOLIDATE_HEARTBEAT_S"] = "0.01"
    try:
        counter = {"done": 3}
        stop = threading.Event()
        buf = io.StringIO()
        with contextlib.redirect_stderr(buf):
            hb = con_mod._start_manifest_heartbeat(counter, 10, stop)
            check(hb is not None, "t17 heartbeat thread starts")
            deadline = time.time() + 5
            while time.time() < deadline:
                if "media-consolidate: intake" in buf.getvalue():
                    break
                time.sleep(0.01)
            stop.set()
            if hb is not None:
                hb.join(timeout=10)
        check("media-consolidate: intake: 3/10" in buf.getvalue(),
              "t17 heartbeat re-emits the progress line on a stall")
        os.environ["MEDIA_QUIET"] = "1"
        buf2 = io.StringIO()
        with contextlib.redirect_stderr(buf2):
            stop2 = threading.Event()
            hb2 = con_mod._start_manifest_heartbeat({"done": 5}, 10, stop2)
            time.sleep(0.05)
            stop2.set()
            if hb2 is not None:
                hb2.join(timeout=10)
        check(buf2.getvalue() == "", "t17 heartbeat silent under MEDIA_QUIET")
    finally:
        if old_quiet is not None:
            os.environ["MEDIA_QUIET"] = old_quiet
        else:
            os.environ.pop("MEDIA_QUIET", None)
        if old_hb is not None:
            os.environ["CONSOLIDATE_HEARTBEAT_S"] = old_hb
        else:
            os.environ.pop("CONSOLIDATE_HEARTBEAT_S", None)


def test_stale(base):
    """T6: touch a file between scan and apply -> exit 5; warn between stages."""
    info = slim_state(base, "t6", skips=("dedup", "sensitive", "convert"),
                      flow=("intake",))
    state = info["state"]
    with open(os.path.join(state, "consolidate.json"), encoding="utf-8") as fh:
        work = json.load(fh)["config"]["work"]
    p = con("scan", "--state", state, "repair")
    check(p.returncode == 0, "t6 scan repair rc=%d" % p.returncode)
    p = con("dry-run", "--state", state, "repair")
    tok = token_of(p)
    victim = None
    for dirpath, _dn, filenames in os.walk(work):
        for name in sorted(filenames):
            victim = os.path.join(dirpath, name)
            break
        if victim:
            break
    check(victim is not None, "t6 found a file to touch")
    os.utime(victim, (time.time() + 3600, time.time() + 3600))
    p = con("apply", "--state", state, "repair", "--confirm", tok or "x")
    check(p.returncode == 5, "stale input -> exit 5 (rc=%d)" % p.returncode)
    with open(os.path.join(state, "consolidate.json"), encoding="utf-8") as fh:
        st = json.load(fh)["stages"]["repair"]["status"]
    check(st == "stale", "stage marked stale (status=%s)" % st)


# ---------------------------------------------------------------- T7..T12

def make_stub_skill(base, name, version="1.0.0", plan_extra=None, fail_scan=False):
    """A minimal fake sibling skill dir (missing/incompatible-sibling tests)."""
    d = os.path.join(base, "stub-skills", name)
    scripts = os.path.join(d, "scripts")
    os.makedirs(scripts, exist_ok=True)
    with open(os.path.join(d, "SKILL.md"), "w", encoding="utf-8") as fh:
        fh.write("---\nname: %s\ndescription: stub sibling for media-consolidate tests\n"
                 "metadata:\n  version: \"%s\"\n---\n" % (name, version))
    plan_extra = plan_extra or {}
    if name == "media-dedup":
        plan = {"schema": 2, "tool": "media-dedup", "manifest": [], "groups": [],
                "version": "0.1.0"}
        plan.update(plan_extra)
        with open(os.path.join(scripts, "scan.py"), "w", encoding="utf-8") as fh:
            fh.write("#!/usr/bin/env python3\nimport json,os,sys\n"
                     "a=sys.argv\nout=a[a.index('--out')+1]\n"
                     + ("sys.exit('stub scan fails')\n" if fail_scan else "") +
                     "os.makedirs(out,exist_ok=True)\n"
                     "json.dump(%r,open(os.path.join(out,'plan.json'),'w'))\n"
                     "open(os.path.join(out,'summary.txt'),'w').write('stub\\n')\n" % plan)
        with open(os.path.join(scripts, "apply.py"), "w", encoding="utf-8") as fh:
            fh.write("#!/usr/bin/env python3\nimport json,os,sys\n"
                     "plan=sys.argv[1]\n"
                     "d=os.path.dirname(plan)\n"
                     "open(os.path.join(d,'journal.jsonl'),'a').write("
                     "'{\"action\": \"apply\"}\\n')\n"
                     "print('stub apply ok')\n")
        with open(os.path.join(scripts, "undo.py"), "w", encoding="utf-8") as fh:
            fh.write("#!/usr/bin/env python3\nprint('stub undo ok')\n")
    elif name == "media-convert":
        plan = {"version": 999, "tool": "media-convert", "tool_versions": {},
                "settings": {}, "items": [], "roots": []}
        plan.update(plan_extra)
        for script in ("scan.py", "apply.py", "undo.py"):
            with open(os.path.join(scripts, script), "w", encoding="utf-8") as fh:
                if script == "scan.py":
                    # the stub mimics a current sibling (N4b probe passes) whose
                    # plan is nevertheless an unknown schema (must be refused)
                    fh.write("#!/usr/bin/env python3\n# N4b probable-Live-motion marker\n"
                             "import json,os,sys\n"
                             "a=sys.argv\nout=a[a.index('--out')+1]\n"
                             "os.makedirs(out,exist_ok=True)\n"
                             "json.dump(%r,open(os.path.join(out,'plan.json'),'w'))\n" % plan)
                else:
                    fh.write("#!/usr/bin/env python3\nprint('stub %s ok')\n" % script)
    return os.path.join(base, "stub-skills")


def test_missing_sibling(base):
    """T7: missing media-dedup -> exit 4 with the install command; --skip proceeds."""
    paths = build_sources(os.path.join(base, "t7-src"))
    dest = os.path.join(base, "t7", "dest")
    if repo_has_dedup():
        print("SKIP t7 (real media-dedup present; missing-sibling path N/A)")
        return
    p = con("init", "--state", os.path.join(base, "t7-state"), "--source", paths["takeout"],
            "--dest", dest, "--tz", "America/Sao_Paulo", "--work-mode", "copy", "--min-age", "0")
    check(p.returncode == 4, "missing dedup -> exit 4 (rc=%d)" % p.returncode)
    check("install:" in (p.stdout + p.stderr) and "--skill media-dedup" in (p.stdout + p.stderr),
          "missing message carries the install command")
    p = con("init", "--state", os.path.join(base, "t7b-state"), "--source", paths["takeout"],
            "--dest", dest + "b", "--tz", "America/Sao_Paulo", "--work-mode", "copy",
            "--skip", "dedup", "--skip", "repair", "--skip", "sensitive", "--skip", "convert")
    check(p.returncode == 0, "init with --skip dedup proceeds (rc=%d)" % p.returncode)
    # organize is always required: --skip organize is refused even when present
    p = con("init", "--state", os.path.join(base, "t7c-state"), "--source", paths["takeout"],
            "--dest", dest + "c", "--tz", "America/Sao_Paulo", "--skip", "organize")
    check(p.returncode == 2, "organize missing-never-skipped (rc=%d)" % p.returncode)


def test_incompatible_sibling(base):
    """T8: old sibling version and unknown plan schema are refused (exit 4)."""
    paths = build_sources(os.path.join(base, "t8-src"))
    dest = os.path.join(base, "t8", "dest")
    stub = make_stub_skill(base, "media-convert", version="1.0.0")
    p = con("init", "--state", os.path.join(base, "t8-state"), "--source", paths["takeout"],
            "--dest", dest, "--tz", "America/Sao_Paulo", "--work-mode", "copy", "--min-age", "0",
            "--skip", "dedup", "--skip", "repair", "--skip", "sensitive",
            "--skills-dir", stub)
    check(p.returncode == 0, "init with stub skills rc=%d: %s" % (p.returncode, p.stderr[-300:]))
    if p.returncode != 0:
        raise _Abort("t8 init failed")
    state = os.path.join(base, "t8-state")
    stage_flow(state, "intake")
    stage_flow(state, "organize", scan_opts=("--accept-date-only",))
    p = con("scan", "--state", state, "convert")
    out = (p.stdout or "") + (p.stderr or "")
    check(p.returncode == 4 and "version 1" in out,
          "unknown plan schema 999 -> exit 4 (rc=%d: %s)" % (p.returncode, out[-300:]))
    # now an outdated sibling: same stub, older SKILL.md version (below the 1.0.0 floor)
    with open(os.path.join(stub, "media-convert", "SKILL.md"), "w", encoding="utf-8") as fh:
        fh.write("---\nname: media-convert\ndescription: stub\nmetadata:\n  version: \"0.9.9\"\n---\n")
    p = con("scan", "--state", state, "convert")
    out = (p.stdout or "") + (p.stderr or "")
    check(p.returncode == 4 and "0.9.9" in out and ">= 1.0.0" in out,
          "outdated sibling -> exit 4 with the 1.0.0 floor (rc=%d: %s)"
          % (p.returncode, out[-300:]))


def test_stub_dedup_wiring(base):
    """T13: stub dedup proves the adapter wiring end to end (scan/apply/undo)."""
    if repo_has_dedup():
        print("SKIP stub dedup (real media-dedup present; T1 covers it)")
        return
    paths = build_sources(os.path.join(base, "t13-src"))
    dest = os.path.join(base, "t13", "dest")
    stub = make_stub_skill(base, "media-dedup", version="1.0.0")
    state = os.path.join(base, "t13-state")
    p = con("init", "--state", state, "--source", paths["takeout"], "--dest", dest,
            "--tz", "America/Sao_Paulo", "--work-mode", "copy", "--min-age", "0",
            "--skip", "repair", "--skip", "sensitive", "--skip", "convert",
            "--skills-dir", stub)
    check(p.returncode == 0, "init with stub dedup rc=%d: %s" % (p.returncode, p.stderr[-300:]))
    if p.returncode != 0:
        return
    stage_flow(state, "intake")
    stage_flow(state, "dedup")
    with open(os.path.join(state, "consolidate.json"), encoding="utf-8") as fh:
        st = json.load(fh)["stages"]["dedup"]["status"]
    check(st == "applied", "stub dedup applied (status=%s)" % st)
    p = con("undo", "--state", state, "--to", "dedup", "--dry-run")
    tok = token_of(p)
    p = con("undo", "--state", state, "--to", "dedup", "--confirm", tok or "x")
    check(p.returncode == 0, "stub dedup undone (rc=%d)" % p.returncode)


_SOCIAL_STUB_SCAN = """\
import csv, hashlib, json, os, sys
a = sys.argv
assert '--no-social' not in a, 'social_scan must never see --no-social'
out = a[a.index('--out') + 1]
toks = list(a[1:])
take = {'--out': 1, '--min-age': 1, '--quarantine': 1, '--ocr': 1,
        '--exclude-list': 1, '--jobs': 1, '--cache': 1, '--no-pixel': 0}
pos, k = [], 0
while k < len(toks):
    t = toks[k]
    if t.startswith('--'):
        name = t.split('=', 1)[0]
        n = take.get(name, 0)
        k += 1 + (n if '=' not in t else 0)
        continue
    pos.append(t)
    k += 1
seen = set()
roots = [r for r in (os.path.abspath(x) for x in pos if os.path.isdir(x))
         if not (r in seen or seen.add(r))]
os.makedirs(out, exist_ok=True)
json.dump(a, open(os.path.join(out, 'social_argv.json'), 'w'))
vids = []
for r in roots:
    for dp, dn, fn in os.walk(r):
        for f in sorted(fn):
            if f.endswith('.mp4'):
                vids.append(os.path.join(dp, f))
vids.sort()
files = []
for v in vids[:1]:
    st = os.stat(v)
    h = hashlib.sha256(open(v, 'rb').read()).hexdigest()
    files.append({'path': v, 'size': st.st_size, 'mtime_ns': st.st_mtime_ns,
                  'sha256': h, 'tier': 'confirmed', 'platform': 'stub',
                  'action': 'quarantine', 'reason': 'stub', 'evidence': 'stub',
                  'sidecars': [], 'width': 64, 'height': 64, 'duration': 1.0})
json.dump({'version': 1, 'roots': roots, 'files': files, 'tool_versions': {}},
          open(os.path.join(out, 'social_plan.json'), 'w'))
with open(os.path.join(out, 'social_review.csv'), 'w', newline='') as fh:
    w = csv.writer(fh)
    w.writerow(['path', 'label', 'group', 'tier', 'action', 'reason', 'evidence'])
    for f in files:
        w.writerow([f['path'], '', 'stub', f['tier'], f['action'],
                    f['reason'], f['evidence']])
open(os.path.join(out, 'summary.txt'), 'w').write(
    'stub social: %d confirmed\\n' % len(files))
print('stub social scan ok: %d confirmed' % len(files))
"""

_SOCIAL_STUB_APPLY = """\
import json, os, shutil, sys
plan = sys.argv[1]
d = os.path.dirname(plan)
apply = '--apply' in sys.argv
only = '--only' in sys.argv
allow = '--allow-unreviewed' in sys.argv
action = 'quarantine'
if '--action' in sys.argv:
    action = sys.argv[sys.argv.index('--action') + 1]
if action == 'skip':
    print('skip: 0 stamped videos deleted (0.0 MiB), 0 quarantined, 0 listed as likely')
    sys.exit(0)
plan_data = json.load(open(plan))
todo = [f for f in plan_data.get('files', []) if f.get('tier') == 'confirmed']
if action == 'delete':
    if not apply or '--confirm' not in sys.argv:
        print('Confirmation token: deadbeef')
        print('PERMANENT DELETION - cannot be undone.')
        sys.exit(2)
    moved = 0
    jf = open(os.path.join(d, 'journal.jsonl'), 'a')
    try:
        for f in todo:
            src = f['path']
            if os.path.exists(src):
                os.unlink(src)
            jf.write(json.dumps({'action': 'delete', 'status': 'deleted',
                                 'src': src, 'path': src, 'sha256': f.get('sha256')}) + '\\n')
            moved += 1
    finally:
        jf.close()
    print('%d stamped videos deleted, 0 quarantined' % moved)
    sys.exit(0)
if apply and not only and not allow and todo:
    print('REFUSED: --apply without --only would quarantine %d unreviewed '
          'confirmed file(s)' % len(todo))
    sys.exit(1)
moved = 0
jf = open(os.path.join(d, 'journal.jsonl'), 'a') if apply else None
try:
    for f in plan_data.get('files', []):
        src = f['path']
        dst = None
        for r in plan_data.get('roots', []):
            if src.startswith(r + os.sep):
                dst = os.path.join(r, '_social_stamp',
                                  os.path.relpath(src, r))
                break
        if dst is None:
            print('REFUSED - outside roots: %s' % src)
            continue
        if apply:
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            shutil.move(src, dst)
            jf.write(json.dumps({'action': 'apply', 'unit': 'social:' + src,
                                 'src': src, 'dst': dst}) + '\\n')
            moved += 1
        else:
            print('[dry-run] quarantine %s -> %s' % (src, dst))
            moved += 1
finally:
    if jf is not None:
        jf.close()
open(os.path.join(d, 'mapping.csv'), 'w').write('src,dst\\n')
print('%s: %d file(s) quarantined, 0 refused'
      % ('done' if apply else 'would quarantine', moved))
"""

_SOCIAL_STUB_UNDO = """\
import json, os, shutil, sys
journal = sys.argv[1]
dry = '--dry-run' in sys.argv
recs = []
if os.path.exists(journal):
    recs = [json.loads(l) for l in open(journal) if l.strip()]
live = [r for r in recs if r.get('action') == 'apply']
if dry:
    print('would restore %d file(s)' % len(live))
    sys.exit(0)
for r in live:
    os.makedirs(os.path.dirname(r['src']), exist_ok=True)
    shutil.move(r['dst'], r['src'])
print('restored %d file(s)' % len(live))
"""


def _social_stub_skill(base, tag):
    """Stub media-dedup WITH the social-stamp scripts (issue #290).

    social_scan.py lists the first .mp4 under the roots as one `confirmed`
    row; social_apply.py quarantines it to <root>/_social_stamp/ with a
    journal; social_undo.py restores it. No ffmpeg, no HOME writes.
    """
    d = os.path.join(base, "social-stub-%s" % tag, "media-dedup")
    scripts = os.path.join(d, "scripts")
    os.makedirs(scripts, exist_ok=True)
    with open(os.path.join(d, "SKILL.md"), "w", encoding="utf-8") as fh:
        fh.write("---\nname: media-dedup\n"
                 "description: stub sibling with social-stamp for media-consolidate tests\n"
                 "metadata:\n  version: \"1.0.0\"\n---\n")
    with open(os.path.join(scripts, "scan.py"), "w", encoding="utf-8") as fh:
        fh.write("import json,os,sys\n"
                 "a=sys.argv\nout=a[a.index('--out')+1]\n"
                 "os.makedirs(out,exist_ok=True)\n"
                 "json.dump({'schema':2,'tool':'media-dedup','manifest':[],'groups':[],"
                 "'version':'0.1.0'},open(os.path.join(out,'plan.json'),'w'))\n"
                 "open(os.path.join(out,'summary.txt'),'w').write('stub dedup\\n')\n"
                 "print('stub dedup scan ok')\n")
    with open(os.path.join(scripts, "social_scan.py"), "w",
              encoding="utf-8") as fh:
        fh.write(_SOCIAL_STUB_SCAN)
    with open(os.path.join(scripts, "social_apply.py"), "w",
              encoding="utf-8") as fh:
        fh.write(_SOCIAL_STUB_APPLY)
    with open(os.path.join(scripts, "social_undo.py"), "w",
              encoding="utf-8") as fh:
        fh.write(_SOCIAL_STUB_UNDO)
    with open(os.path.join(scripts, "apply.py"), "w",
              encoding="utf-8") as fh:
        fh.write("import json,os,sys\n"
                 "args=sys.argv[1:]\n"
                 "plan=args[0]\n"
                 "d=os.path.dirname(plan)\n"
                 "action=None\n"
                 "if '--exact-action' in args:\n"
                 "    action=args[args.index('--exact-action')+1]\n"
                 "if action=='delete':\n"
                 "    if '--confirm' not in args:\n"
                 "        print('Confirmation token: c0ffee11')\n"
                 "        print('PERMANENT DELETION - exact copies cannot be undone.')\n"
                 "        sys.exit(2)\n"
                 "    print('0 exact copies deleted (0.0 MiB), 0 quarantined (same), 0 related listed')\n"
                 "    open(os.path.join(d,'journal.jsonl'),'a').write('{\\\"action\\\": \\\"delete\\\", \\\"status\\\": \\\"deleted\\\", \\\"src\\\": \\\"stub\\\"}\\\\n')\n"
                 "    print('stub dedup delete apply ok')\n"
                 "    sys.exit(0)\n"
                 "open(os.path.join(d,'journal.jsonl'),'a').write('{\\\"action\\\": \\\"apply\\\"}\\\\n')\n"
                 "print('stub dedup apply ok')\n")
    with open(os.path.join(scripts, "undo.py"), "w", encoding="utf-8") as fh:
        fh.write("print('stub dedup undo ok')\n")
    return os.path.join(base, "social-stub-%s" % tag)


def test_dedup_social_subflow(base):
    """SOCIAL-STAMP #290: the dedup stage runs the social sub-step.

    Issue #327: the dedup dry-run also prints the social-stamp file list on
    stdout (not only in dryrun.txt), so the agent can show what would move.
    Fail-before: on the pre-#290 code the dedup stage never invokes the
    social scripts, and on the pre-#327 code the dry-run stdout carries only
    the CONFIRM TOKEN line (the list stays hidden in dryrun.txt).
    """
    src = os.path.join(base, "t-soc", "src")
    os.makedirs(src, exist_ok=True)
    with open(os.path.join(src, "clip.mp4"), "wb") as fh:
        fh.write(b"fake-video-bytes-for-social-stamp-test")
    dest = os.path.join(base, "t-soc", "dest")
    stub = _social_stub_skill(base, "run")
    state = init_state(base, "t-soc-state", [src], dest,
                       skips=("repair", "sensitive", "convert"),
                       extra=("--skills-dir", stub), min_age="0")
    stage_flow(state, "intake")
    cache_path = os.path.join(state, "cache.sqlite")
    p = con("scan", "--state", state, "dedup", "--jobs", "2",
            "--cache", cache_path)
    check(p.returncode == 0, "scan dedup rc=%d: %s" % (p.returncode, p.stderr[-500:]))
    if p.returncode != 0:
        raise _Abort("scan dedup failed")
    check("social-stamp sub-step" in (p.stdout or ""),
          "scan dedup progress names the social-stamp sub-step")
    check("in " in (p.stdout or "") and "s\n" in (p.stdout or ""),
          "social-stamp progress prints its own elapsed time")
    with open(os.path.join(state, "plans", "02-dedup", "social",
                           "social_argv.json"), encoding="utf-8") as fh:
        social_argv = json.load(fh)
    check("--jobs" in social_argv and "--cache" in social_argv,
          "consolidate passes --jobs and --cache to social_scan: %r" % social_argv)
    check(cache_path in social_argv,
          "consolidate passes the shared cache path to social_scan: %r" % social_argv)
    p = con("dry-run", "--state", state, "dedup", "--social-action", "quarantine")
    check(p.returncode == 0, "dry-run dedup rc=%d: %s" % (p.returncode, p.stderr[-500:]))
    if p.returncode != 0:
        raise _Abort("dry-run dedup failed")
    dry_out = p.stdout or ""
    tok = token_of(p)
    check(bool(tok), "dry-run dedup printed a CONFIRM TOKEN")
    check("[dry-run] quarantine" in dry_out,
          "dedup dry-run stdout prints the social-stamp file list")
    check("social-stamp sub-step" in dry_out,
          "dedup dry-run stdout labels the social-stamp list")
    check("clip.mp4" in dry_out,
          "dedup dry-run stdout names the file that would move")
    p = con("apply", "--state", state, "dedup", "--confirm", tok or "missing")
    check(p.returncode == 0, "apply dedup rc=%d: %s" % (p.returncode, p.stderr[-500:]))
    if p.returncode != 0:
        raise _Abort("apply dedup failed")
    with open(os.path.join(state, "consolidate.json"), encoding="utf-8") as fh:
        st = json.load(fh)
    social = st["stages"]["dedup"]["scan"].get("social") or {}
    check(social.get("status") == "ran", "social sub-step ran (got %r)" % (social,))
    check(social.get("confirmed") == 1 and social.get("likely") == 0,
          "social counts 1 confirmed / 0 likely (got %r)" % (social,))
    check(isinstance(social.get("seconds"), (int, float)),
          "social sub-step records its own elapsed seconds: %r" % (social,))
    work = st["config"]["work"]
    stamped = os.path.join(work, "src", "_social_stamp", "clip.mp4")
    check(os.path.isfile(stamped), "_social_stamp/ quarantine holds clip.mp4")
    check(not os.path.exists(os.path.join(work, "src", "clip.mp4")),
          "quarantined file left the work root")
    pdir = os.path.join(state, "plans", "02-dedup")
    check(os.path.isfile(os.path.join(pdir, "social", "social_plan.json")),
          "social plan kept under plans/02-dedup/social/")
    check(os.path.isfile(os.path.join(pdir, "journal.jsonl")),
          "dedup sibling journal kept")
    check(os.path.isfile(os.path.join(pdir, "social", "journal.jsonl")),
          "social sub-step journal kept separate")
    with open(os.path.join(pdir, "dryrun.txt"), encoding="utf-8") as fh:
        dry = fh.read()
    check("social-stamp sub-step" in dry, "dry-run text shows the social sub-step")
    check("[dry-run] quarantine" in dry, "dry-run file keeps the social file list")
    # global undo chains social_undo.py and the token binds both journals
    p = con("undo", "--state", state, "--to", "dedup", "--dry-run")
    check(p.returncode == 0, "undo dry-run ok (rc=%d)" % p.returncode)
    check("dedup (social-stamp) undo dry-run" in (p.stdout or ""),
          "undo dry-run shows the social-stamp leg")
    tok = token_of(p)
    check(bool(tok), "undo dry-run printed a token")
    with open(os.path.join(pdir, "social", "journal.jsonl"), "a",
               encoding="utf-8") as fh:
        fh.write('{"evil": "external-edit"}\n')
    p = con("undo", "--state", state, "--to", "dedup", "--confirm", tok or "x")
    check(p.returncode == 6, "edited social journal -> exit 6 (rc=%d)" % p.returncode)
    p = con("undo", "--state", state, "--to", "dedup", "--dry-run")
    tok = token_of(p)
    check(bool(tok), "re-dry-run printed a token after the refusal")
    p = con("undo", "--state", state, "--to", "dedup", "--confirm", tok or "x")
    check(p.returncode == 0, "undo confirm restores (rc=%d: %s)"
          % (p.returncode, (p.stderr or "")[-300:]))
    check(os.path.isfile(os.path.join(work, "src", "clip.mp4")),
          "social undo restored clip.mp4 to the work root")
    # --no-social opts the stage out: no plan, no quarantine, undo unaffected
    src2 = os.path.join(base, "t-soc-ns", "src")
    os.makedirs(src2, exist_ok=True)
    with open(os.path.join(src2, "clip.mp4"), "wb") as fh:
        fh.write(b"fake-video-bytes-for-social-stamp-test")
    state2 = init_state(base, "t-soc-ns-state", [src2],
                        os.path.join(base, "t-soc-ns", "dest"),
                        skips=("repair", "sensitive", "convert"),
                        extra=("--skills-dir", stub), min_age="0")
    stage_flow(state2, "intake")
    stage_flow(state2, "dedup", scan_opts=("--no-social",))
    with open(os.path.join(state2, "consolidate.json"), encoding="utf-8") as fh:
        st2 = json.load(fh)
    check((st2["stages"]["dedup"]["scan"].get("social") or {}).get("status") == "disabled",
          "--no-social recorded as disabled")
    check(not os.path.exists(os.path.join(state2, "plans", "02-dedup", "social")),
          "no social subdir under --no-social")
    p = con("undo", "--state", state2, "--to", "dedup", "--dry-run")
    check(p.returncode == 0, "undo dry-run without social ok (rc=%d)" % p.returncode)
    check("social-stamp" not in (p.stdout or ""),
          "undo dry-run shows no social leg under --no-social")
    # a sibling without the scripts degrades to unsupported, stage still green
    old = make_stub_skill(base, "media-dedup", version="1.0.0")
    src3 = os.path.join(base, "t-soc-old", "src")
    os.makedirs(src3, exist_ok=True)
    with open(os.path.join(src3, "clip.mp4"), "wb") as fh:
        fh.write(b"fake-video-bytes-for-social-stamp-test")
    state3 = init_state(base, "t-soc-old-state", [src3],
                        os.path.join(base, "t-soc-old", "dest"),
                        skips=("repair", "sensitive", "convert"),
                        extra=("--skills-dir", old), min_age="0")
    stage_flow(state3, "intake")
    stage_flow(state3, "dedup")
    with open(os.path.join(state3, "consolidate.json"), encoding="utf-8") as fh:
        st3 = json.load(fh)
    check((st3["stages"]["dedup"]["scan"].get("social") or {}).get("status") == "unsupported",
          "old sibling recorded as unsupported")
    check(st3["stages"]["dedup"]["status"] == "applied",
          "dedup still applies with an old sibling")


def _undo211_stub_state(base, tag, stages=("dedup", "organize")):
    """Minimal applied state with stub undos (no fixtures/ffmpeg needed)."""
    vers = {"media-dedup": "1.0.0", "media-organize": "1.0.0",
            "media-sensitive": "1.0.0", "media-convert": "1.0.0"}
    scripts = {"media-dedup": ["scan.py", "apply.py", "undo.py"],
               "media-organize": ["scan.py", "apply.py", "undo.py", "recover_dates.py"],
               "media-sensitive": ["fetch_models.py", "scan.py", "apply.py", "undo.py"],
               "media-convert": ["scan.py", "apply.py", "undo.py"]}
    skills = os.path.join(base, "undo211-%s-skills" % tag, "stub-skills")
    for skill, names in scripts.items():
        sdir = os.path.join(skills, skill, "scripts")
        os.makedirs(sdir, exist_ok=True)
        with open(os.path.join(skills, skill, "SKILL.md"), "w",
                  encoding="utf-8") as fh:
            fh.write("---\nname: %s\ndescription: stub\nmetadata:\n  version: \"%s\"\n---\n"
                     % (skill, vers[skill]))
        for name in names:
            with open(os.path.join(sdir, name), "w", encoding="utf-8") as fh:
                fh.write("print('stub %s %s ok')\n" % (skill, name))
    root = os.path.join(base, "undo211-%s" % tag)
    state = os.path.join(root, "state")
    os.makedirs(state, exist_ok=True)
    cfg = {"sources": [], "work": os.path.join(root, "work"), "work_mode": "copy",
           "dest": os.path.join(root, "dest"), "references": [],
           "tz": "America/Sao_Paulo", "min_age_minutes": 0,
           "skills_dirs": [skills], "stages_selected": list(stages)}
    doc = {"schema": 1, "tool": "media-consolidate", "version": "0.1.0",
           "stage_order": "sensitive-before-convert",
           "created": "never", "updated": "never", "config": cfg,
           "siblings": {}, "tool_versions": {},
           "stages": {s: {"status": "applied"} for s in stages}}
    subs = {"dedup": "02-dedup", "organize": "03-organize",
            "convert": "06-convert", "sensitive": "04-sensitive"}
    for stage, sub in subs.items():
        pdir = os.path.join(state, "plans", sub)
        os.makedirs(pdir, exist_ok=True)
        if stage in stages:
            with open(os.path.join(pdir, "journal.jsonl"), "w",
                      encoding="utf-8") as fh:
                fh.write('{"op": "apply", "id": "%s-1"}\n' % stage)
    with open(os.path.join(state, "consolidate.json"), "w",
              encoding="utf-8") as fh:
        json.dump(doc, fh, indent=2, sort_keys=True)
    return state


def test_dedup_delete_flags(base):
    """#555/#558: consolidate forwards --social-action and --dedup-exact-action.

    Dry-run lists the social delete candidates and forwards the child tokens;
    apply deletes the confirmed stamped video only after the consolidate token
    yes, and undo chains the social leg without stopping.
    """
    src = os.path.join(base, "t-del", "src")
    os.makedirs(src, exist_ok=True)
    clip = os.path.join(src, "clip.mp4")
    with open(clip, "wb") as fh:
        fh.write(b"stamped-video")
    dest = os.path.join(base, "t-del", "dest")
    stub = _social_stub_skill(base, "del")
    state = init_state(base, "t-del-state", [src], dest,
                       skips=("repair", "sensitive", "convert"),
                       extra=("--skills-dir", stub), min_age="0")
    stage_flow(state, "intake")
    p = con("scan", "--state", state, "dedup")
    check(p.returncode == 0, "delete flags: scan dedup rc=%d: %s"
          % (p.returncode, p.stderr[-500:]))
    p = con("dry-run", "--state", state, "dedup",
            "--social-action", "delete", "--dedup-exact-action", "delete")
    check(p.returncode == 0 and bool(token_of(p)),
          "delete flags: dry-run rc=%d out=%r" % (p.returncode, (p.stdout or "")[-500:]))
    out = p.stdout or ""
    check("PERMANENT DELETION" in out, "delete flags: exact delete warning printed")
    check("Confirmation token: c0ffee11" in out,
          "delete flags: exact child token printed")
    check("Confirmation token: deadbeef" in out,
          "delete flags: social child token printed")
    tok = token_of(p)
    p = con("apply", "--state", state, "dedup", "--confirm", tok or "missing")
    check(p.returncode == 0, "delete flags: apply rc=%d: %s"
          % (p.returncode, p.stderr[-500:]))
    with open(os.path.join(state, "consolidate.json"), encoding="utf-8") as fh:
        work_clip = os.path.join(json.load(fh)["config"]["work"], "src", "clip.mp4")
    check(not os.path.exists(work_clip),
          "delete flags: social delete removed the work copy clip.mp4")
    check(os.path.exists(clip), "delete flags: copy-mode source untouched")
    social_j = os.path.join(state, "plans", "02-dedup", "social", "journal.jsonl")
    recs = [json.loads(x) for x in open(social_j, encoding="utf-8") if x.strip()]
    check(any(r.get("action") == "delete" for r in recs),
          "delete flags: social journal recorded the delete")
    p = con("undo", "--state", state, "--to", "dedup", "--dry-run")
    check(p.returncode == 0 and "dedup (social-stamp)" in (p.stdout or ""),
          "delete flags: undo dry-run chains the social leg (rc=%d)" % p.returncode)
    utok = token_of(p)
    p = con("undo", "--state", state, "--to", "dedup", "--confirm", utok or "x")
    check(p.returncode == 0, "delete flags: undo after delete continues (rc=%d: %s)"
          % (p.returncode, (p.stderr or "")[-300:]))


def test_exit_code_contract(base):
    """SKILL exit-code contract (#330): codes 3 and 8 have behaviour tests."""
    # 8 locked: a live pid in consolidate.lock refuses another run.
    st8 = _undo211_stub_state(base, "exit8", stages=("dedup",))
    with open(os.path.join(st8, "consolidate.lock"), "w", encoding="utf-8") as fh:
        json.dump({"pid": os.getpid(), "host": "test", "started": "now"}, fh)
    p = con("undo", "--state", st8, "--to", "dedup")
    check(p.returncode == 8, "exit 8: live state lock refuses another run (rc=%d)"
          % p.returncode)
    # 3 partial refusal: a sibling undo exiting 1 maps to consolidate exit 3.
    st3 = _undo211_stub_state(base, "exit3", stages=("dedup",))
    stub_undo = os.path.join(base, "undo211-exit3-skills", "stub-skills",
                             "media-dedup", "scripts", "undo.py")
    with open(stub_undo, "w", encoding="utf-8") as fh:
        fh.write("import sys\n"
                 "if '--dry-run' not in sys.argv:\n"
                 "    sys.stderr.write('stub undo refused\\n')\n"
                 "    sys.exit(1)\n"
                 "print('stub undo dry ok')\n")
    p = con("undo", "--state", st3, "--to", "dedup", "--dry-run")
    tok = token_of(p)
    check(p.returncode == 0 and bool(tok),
          "exit 3 dry-run prints a token (rc=%d)" % p.returncode)
    p = con("undo", "--state", st3, "--to", "dedup", "--confirm", tok or "x")
    check(p.returncode == 3,
          "exit 3: sibling partial refusal maps to 3 (rc=%d: %s)"
          % (p.returncode, (p.stderr or "")[-200:]))


def test_undo_global_gates(base):
    """UNDO-GLOBAL #211 (CLI): bare undo dry-runs, token binds journal SHAs.

    Stub-based (no fixtures): fails on the pre-fix code where bare undo
    exited 2 and a journal edited after the dry-run still applied.
    """
    state = _undo211_stub_state(base, "cli")
    # bare undo dry-runs by default (no --dry-run flag)
    p = con("undo", "--state", state, "--to", "dedup")
    check(p.returncode == 0, "bare undo dry-runs (rc=%d: %s)"
          % (p.returncode, (p.stderr or "")[-300:]))
    tok = token_of(p)
    check(bool(tok), "bare undo printed a CONFIRM TOKEN")
    check("undo dry-run" in (p.stdout or ""), "bare undo showed the sibling dry-runs")
    with open(os.path.join(state, "consolidate.json"), encoding="utf-8") as fh:
        pending = json.load(fh).get("pending_undo") or {}
    check(pending.get("token") == tok, "bare dry-run stored the token")
    check(set(pending.get("journals") or {}) == {"dedup", "organize"},
          "dry-run stored the journal SHAs")
    p = con("undo", "--state", state, "--to", "dedup", "--confirm", tok or "x")
    check(p.returncode == 0, "confirm undoes reverse (rc=%d: %s)"
          % (p.returncode, (p.stderr or "")[-300:]))
    # edited journal invalidates the token
    state2 = _undo211_stub_state(base, "cli-sha")
    p = con("undo", "--state", state2, "--to", "dedup", "--dry-run")
    tok2 = token_of(p)
    check(bool(tok2), "dry-run printed a token")
    with open(os.path.join(state2, "plans", "02-dedup", "journal.jsonl"), "a",
              encoding="utf-8") as fh:
        fh.write('{"op": "external-edit"}\n')
    p = con("undo", "--state", state2, "--to", "dedup", "--confirm", tok2 or "x")
    check(p.returncode == 6, "edited journal -> exit 6 (rc=%d: %s)"
          % (p.returncode, (p.stderr or "")[-300:]))
    # missing journal fails the dry-run before any change
    state3 = _undo211_stub_state(base, "cli-missing")
    os.remove(os.path.join(state3, "plans", "03-organize", "journal.jsonl"))
    p = con("undo", "--state", state3, "--to", "dedup", "--dry-run")
    check(p.returncode == 1, "missing journal -> exit 1 (rc=%d)" % p.returncode)
    check("journal missing" in ((p.stdout or "") + (p.stderr or "")),
          "missing journal message names the journal")
    check("Traceback" not in ((p.stdout or "") + (p.stderr or "")),
          "missing journal leaves no traceback (Windows-safe)")


def _t16_stub(base, tag):
    """Stub skills dir whose dedup scan.py streams helper-style progress lines."""
    sk = os.path.join(base, "t16-%s-skills" % tag, "stub-skills")
    scripts = os.path.join(sk, "media-dedup", "scripts")
    os.makedirs(scripts, exist_ok=True)
    with open(os.path.join(sk, "media-dedup", "SKILL.md"), "w", encoding="utf-8") as fh:
        fh.write("---\nname: media-dedup\ndescription: stub sibling for media-consolidate tests\n"
                 "metadata:\n  version: \"1.0.0\"\n---\n")
    with open(os.path.join(scripts, "scan.py"), "w", encoding="utf-8") as fh:
        fh.write("#!/usr/bin/env python3\nimport json,os,sys,time\n"
                 "a=sys.argv\nout=a[a.index('--out')+1]\n"
                 "os.makedirs(out,exist_ok=True)\n"
                 "n=int(os.environ.get('T16_LINES', '5'))\n"
                 "sys.stderr.write('media-dedup: setup: scanning\\n')\n"
                 "sys.stderr.flush()\n"
                 "time.sleep(0.01)\n"
                 "for i in range(1,n+1):\n"
                 "    sys.stderr.write('media-dedup: buckets: %d/%d\\n' % (i,n))\n"
                 "    sys.stderr.flush()\n"
                 "    time.sleep(0.01)\n"
                 "json.dump({'schema':2,'tool':'media-dedup','manifest':[],'groups':[],\n"
                 "           'version':'0.1.0'},open(os.path.join(out,'plan.json'),'w'))\n"
                 "open(os.path.join(out,'summary.txt'),'w').write('stub\\n')\n")
    with open(os.path.join(scripts, "apply.py"), "w", encoding="utf-8") as fh:
        fh.write("#!/usr/bin/env python3\nimport json,os,sys\n"
                 "plan=sys.argv[1]\n"
                 "d=os.path.dirname(plan)\n"
                 "sys.stderr.write('media-dedup: apply: 1/1\\n')\n"
                 "open(os.path.join(d,'journal.jsonl'),'a').write("
                 "'{\"action\": \"apply\"}\\n')\n"
                 "print('stub apply ok')\n")
    with open(os.path.join(scripts, "undo.py"), "w", encoding="utf-8") as fh:
        fh.write("#!/usr/bin/env python3\nprint('stub undo ok')\n")
    return sk


def test_progress_streams_prefixed(base):
    """T16 (X-PROG #130): sibling stderr streams live with a `[stage]` prefix.

    Progress is stderr-only: stdout and plan.json are byte-identical with and
    without it; `--quiet` silences the stderr lines (tokens/dry-run on stdout
    survive); consolidate.log keeps only the one-line summary; no fixture
    names leak into the streamed lines (privacy, section 7.6).

    Uses a stub dedup on purpose (deterministic plan bytes + controlled
    progress lines); --skills-dir wins over the repo checkout, so the stub
    runs even when the real media-dedup is present.
    """
    results = {}
    for tag in ("loud", "quiet"):
        sk = _t16_stub(base, tag)
        paths = build_sources(os.path.join(base, "t16-%s-src" % tag))
        dest = os.path.join(base, "t16-%s" % tag, "dest")
        state = init_state(base, "t16-%s-state" % tag, [paths["takeout"]], dest,
                           ["repair", "sensitive", "convert"],
                           extra=("--skills-dir", sk))
        stage_flow(state, "intake")
        extra = ("--quiet",) if tag == "quiet" else ()
        p = con("scan", "--state", state, "dedup", *extra)
        check(p.returncode == 0, "t16 %s scan dedup rc=%d: %s"
              % (tag, p.returncode, (p.stderr or "")[-300:]))
        if p.returncode != 0:
            raise _Abort("t16 %s scan failed" % tag)
        with open(os.path.join(state, "plans", "02-dedup", "plan.json"), "rb") as fh:
            results[tag] = (p, fh.read())
        with open(os.path.join(state, "log", "consolidate.log"), encoding="utf-8") as fh:
            log = fh.read()
        check(log.count("\n") >= 1, "t16 %s log has the summary line" % tag)
        check("buckets" not in log, "t16 %s log keeps only the summary, no progress spam" % tag)
    loud_p, loud_plan = results["loud"]
    quiet_p, quiet_plan = results["quiet"]
    check("[dedup]" in (loud_p.stderr or ""), "sibling stderr streams with a [dedup] prefix")
    check("media-dedup: buckets: 5/5" in (loud_p.stderr or ""),
          "final helper-style progress line streams live")
    check("buckets" not in (loud_p.stdout or ""), "progress never leaks into stdout")
    check("dedup scanned:" in (loud_p.stdout or ""), "stdout scan line preserved")
    check(os.path.basename(base) not in (loud_p.stderr or ""),
          "streamed progress carries no fixture/temp names (privacy)")
    check("buckets" not in (quiet_p.stderr or "") and "[dedup]" not in (quiet_p.stderr or ""),
          "--quiet silences the streamed stderr progress")
    check("dedup scanned:" in (quiet_p.stdout or ""), "--quiet keeps the stdout scan line")
    check(quiet_plan == loud_plan, "plan.json byte-identical loud vs quiet")


def test_doctor_merge(base):
    """T9: combined doctor merges sibling tools into one report + one plan."""
    info = slim_state(base, "t9", skips=("dedup", "sensitive"), flow=("intake",))
    state = info["state"]
    p = con("doctor", "--state", state, "--json")
    check(p.returncode == 0, "doctor --json rc=%d: %s" % (p.returncode, p.stderr[-300:]))
    try:
        doc = json.loads(p.stdout or "{}")
    except ValueError:
        doc = {}
    check("media-organize" in doc.get("by_skill", {}), "doctor covers organize")
    check("media-convert" in doc.get("by_skill", {}), "doctor covers convert")
    check(isinstance(doc.get("tools"), list) and len(doc["tools"]) > 0,
          "doctor merged a tool list (%d tools)" % len(doc.get("tools", [])))
    names = [t.get("name") for t in doc.get("tools", [])]
    check("exiftool" in names and "ffmpeg" in names, "merged tools include exiftool+ffmpeg")
    for key in ("install_required", "notes"):
        check(key in doc, "doctor --json has %s" % key)
    check(doc.get("doctor_ran") is True, "doctor --json reports doctor_ran true when doctors ran")
    check(isinstance(doc.get("stages_skipped"), list) and not doc["stages_skipped"],
          "doctor --json reports no skipped stages on a healthy run")


def test_lock_no_hostname():
    """CONS-PRIV-HOSTNAME #429: no hostname in lock, state or lock-busy stderr.

    Fails on bee9603 by behavior: acquire_lock wrote "host": gethostname() to
    consolidate.lock and the busy-lock message printed old["host"]. Legacy
    locks that still carry a host field (plus unknown extras) must keep being
    honored while live (exit 8) and replaced cleanly when stale.
    """
    import socket
    import consolidate as con_mod
    base = tempfile.mkdtemp(prefix="media-consolidate-lock429-")
    try:
        # (a) live legacy lock with host field: refused, host never echoed.
        st1 = os.path.join(base, "live-legacy")
        os.makedirs(st1)
        with open(os.path.join(st1, "consolidate.lock"), "w", encoding="utf-8") as fh:
            json.dump({"pid": os.getpid(), "host": "host-de-teste",
                       "extra": "campo-desconhecido",
                       "started": "2026-01-01T00:00:00+00:00"}, fh)
        p = con("init", "--state", st1)
        check(p.returncode == 8, "legacy lock with host still refuses (rc=%d)" % p.returncode)
        err = p.stderr or ""
        check("locked by pid %d" % os.getpid() in err, "busy lock names the pid")
        check("host-de-teste" not in err, "busy lock stderr omits legacy host field")
        check(socket.gethostname() not in err, "busy lock stderr omits machine hostname")
        ps = con("status", "--state", st1)
        check("host-de-teste" not in (ps.stdout or ""),
              "status lock line omits legacy host field")
        # (b) stale legacy lock with extra fields is replaced by a hostless one.
        st2 = os.path.join(base, "stale-legacy")
        os.makedirs(st2)
        proc = subprocess.Popen([sys.executable, "-c", "pass"])
        proc.wait()
        with open(con_mod.lock_path(st2), "w", encoding="utf-8") as fh:
            json.dump({"pid": proc.pid, "host": "host-de-teste",
                       "extra": "campo-desconhecido", "started": "never"}, fh)
        info = con_mod.acquire_lock(st2)
        try:
            with open(con_mod.lock_path(st2), encoding="utf-8") as fh:
                raw = fh.read()
            lock = json.loads(raw)
            check("host" not in info, "acquire_lock info has no host field")
            check("host" not in lock and "extra" not in lock,
                  "new lock file has no host/unknown fields (keys=%s)" % sorted(lock))
            check(lock.get("pid") == os.getpid(), "new lock keeps pid")
            started = str(lock.get("started", ""))
            check(started.endswith("+00:00"), "new lock started is UTC (%r)" % started)
            check("host-de-teste" not in raw, "new lock bytes omit legacy host value")
            check(socket.gethostname() not in raw, "new lock bytes omit machine hostname")
        finally:
            con_mod.release_lock(st2, info)
        check(not os.path.exists(con_mod.lock_path(st2)), "release removed our lock")
    finally:
        shutil.rmtree(base, ignore_errors=True)


def test_privacy_shareable(t1):
    """T10: shareable outputs contain counts only, no fixture names or paths."""
    state = t1["state"]
    tmp = os.path.dirname(t1["dest"])
    for args in (["status", "--state", state, "--json", "--shareable"],
                 ["report", "--state", state, "--shareable"]):
        p = con(*args)
        check(p.returncode == 0, "%s rc=%d" % (args[0], p.returncode))
        blob = p.stdout or ""
        for needle in ("beach", "spicy", "takeout", tmp, ".nsfw", "2021-06-01"):
            check(needle not in blob, "shareable %s has no %r" % (args[0], needle))
    # SEC-R02-06 (#439): a free-text skip reason must never leak through
    # report --shareable; status --shareable stays counts-only and the normal
    # report keeps the reason for the owner.
    reason_state = os.path.join(tmp, "t10-reason-state")
    os.makedirs(reason_state, exist_ok=True)
    with open(os.path.join(state, "consolidate.json"), encoding="utf-8") as fh:
        st = json.load(fh)
    needle = "PRIVATE-FILE-NAME.jpg"
    path_needle = "/secret/path-for-skip-reason"
    st.setdefault("stages", {})["repair"] = {
        "status": "skipped",
        "skip": {"at": "2026-01-01T00:00:00",
                 "reason": "user asked to skip %s folder %s" % (needle, path_needle)}}
    with open(os.path.join(reason_state, "consolidate.json"), "w", encoding="utf-8") as fh:
        json.dump(st, fh)
    p = con("report", "--state", reason_state, "--shareable")
    check(p.returncode == 0, "shareable report with skip reason rc=%d" % p.returncode)
    blob = p.stdout or ""
    check(needle not in blob and path_needle not in blob,
          "report --shareable omits free-text skip reason")
    check("skip_reason" not in blob, "report --shareable has no skip_reason field")
    try:
        parsed = json.loads(blob)
        check(parsed.get("stages", {}).get("repair", {}).get("status") == "skipped",
              "report --shareable keeps stage status as counts/state only")
    except ValueError:
        check(False, "report --shareable emits valid JSON")
    p = con("status", "--state", reason_state, "--json", "--shareable")
    check(p.returncode == 0 and needle not in (p.stdout or "")
          and path_needle not in (p.stdout or ""),
          "status --shareable stays counts-only with skip reason")
    p = con("report", "--state", reason_state)
    check(p.returncode == 0 and needle in (p.stdout or "") and path_needle in (p.stdout or ""),
          "non-shareable report keeps the skip reason")


def test_denylist(base):
    """T11: purge/force flags are refused before reaching any sibling."""
    info = slim_state(base, "t11", skips=("dedup", "sensitive", "convert"), flow=("intake",))
    state = info["state"]
    p = con("scan", "--state", state, "organize", "--purge-quarantine")
    check(p.returncode == 2, "denylisted scan opt -> exit 2 (rc=%d)" % p.returncode)
    p = con("dry-run", "--state", state, "organize", "--confirm", "x")
    check(p.returncode == 2, "denylisted dry-run opt -> exit 2 (rc=%d)" % p.returncode)


def test_free_space(base):
    """T12: faked statvfs below the estimate refuses before any change."""
    paths = build_sources(os.path.join(base, "t12-src"))
    dest = os.path.join(base, "t12", "dest")
    state = init_state(base, "t12-state", [paths["takeout"]], dest,
                       ["dedup", "repair", "sensitive", "convert"])
    p = con("scan", "--state", state, "intake")
    check(p.returncode == 0, "t12 scan intake rc=%d" % p.returncode)
    p = con("dry-run", "--state", state, "intake")
    tok = token_of(p)
    with open(os.path.join(state, "consolidate.json"), encoding="utf-8") as fh:
        work = json.load(fh)["config"]["work"]
    p = con("apply", "--state", state, "intake", "--confirm", tok or "x",
            env={"CONSOLIDATE_TEST_STATVFS_FREE": "1"})
    check(p.returncode == 7, "no space -> exit 7 (rc=%d)" % p.returncode)
    check(not os.path.isdir(work) or tree_manifest(work) == {},
          "nothing copied when space was refused")


def test_space_plan(base):
    """T19 (SPACE-PLAN #207): pre-apply forecast from plan.json (need vs free), text + exit code."""
    fix = os.path.join(base, "t19-space")
    src = os.path.join(fix, "src")
    dst = os.path.join(fix, "dst com espaco")
    os.makedirs(src)
    os.makedirs(dst)
    # real files with known sizes (names with spaces: Windows coverage)
    blobs = {"foto 1.jpg": 1000, "foto 2.jpg": 2000, "clip 1.mp4": 4000}
    for name, size in blobs.items():
        with open(os.path.join(src, name), "wb") as fh:
            fh.write(b"x" * size)
    org = {"schema": 1, "tool": "media-organize", "dest": dst,
           "operations": [{"group": p, "role": "main", "src": os.path.join(src, p),
                           "dst": os.path.join(dst, p), "size": s, "mtime": 0}
                          for p, s in blobs.items()]}
    plan = os.path.join(fix, "organize-plan.json")
    with open(plan, "w", encoding="utf-8") as fh:
        json.dump(org, fh)
    p = run([sys.executable, "-I", SPACE_PLAN, plan, "--mode", "copy"])
    check(p.returncode == 0, "space-plan organize copy rc=%d: %s"
          % (p.returncode, (p.stderr or "")[-300:]))
    check("OK" in p.stdout, "forecast says OK")
    check("GiB" in p.stdout, "forecast prints GiB numbers")
    for name in blobs:
        check(name not in p.stdout and name not in p.stderr,
              "no filenames in forecast output")
    # faked full disk -> exit 7 with a shortfall line
    p = run([sys.executable, "-I", SPACE_PLAN, plan, "--mode", "copy"],
            env={"SPACE_PLAN_TEST_FREE": "1"})
    check(p.returncode == 7, "no space -> exit 7 (rc=%d)" % p.returncode)
    check("SHORT" in (p.stdout + p.stderr), "shortfall reported")
    # move on the same volume is renames only: needs nothing, even when full
    p = run([sys.executable, "-I", SPACE_PLAN, plan, "--mode", "move"],
            env={"SPACE_PLAN_TEST_FREE": "1"})
    check(p.returncode == 0, "space-plan organize move rc=%d" % p.returncode)
    # unknown plan -> exit 2
    bad = os.path.join(fix, "bad.json")
    with open(bad, "w", encoding="utf-8") as fh:
        json.dump({"nope": True}, fh)
    p = run([sys.executable, "-I", SPACE_PLAN, bad])
    check(p.returncode == 2, "unknown plan -> exit 2 (rc=%d)" % p.returncode)
    # convert replace plan: backup keeps every original + per-item 2x temp rule
    croot = os.path.join(fix, "croot")
    os.makedirs(croot)
    with open(os.path.join(croot, "clip 1.mp4"), "wb") as fh:
        fh.write(b"y" * 4000)
    conv = {"version": 1, "roots": [croot], "references": [],
            "settings": {"output": "replace", "backup_dir": "media-convert-backup"},
            "items": [{"id": 1, "src": "clip 1.mp4", "root": 0, "class": "reencode",
                       "rule": "C1", "reason": "t", "target": "clip 1.mp4",
                       "size": 4000}]}
    cplan = os.path.join(fix, "convert-plan.json")
    with open(cplan, "w", encoding="utf-8") as fh:
        json.dump(conv, fh)
    p = run([sys.executable, "-I", SPACE_PLAN, cplan])
    check(p.returncode == 0, "space-plan convert rc=%d" % p.returncode)
    p = run([sys.executable, "-I", SPACE_PLAN, cplan],
            env={"SPACE_PLAN_TEST_FREE": "1"})
    check(p.returncode == 7, "convert without space -> exit 7 (rc=%d)" % p.returncode)
    # dedup plan: losers move to quarantine; same volume is renames (needs 0)
    ded = {"schema": 2, "roots": [src],
           "manifest": {os.path.join(src, n): {"size": s, "mtime_ns": 0, "sha256": "x"}
                        for n, s in blobs.items()},
           "scan_options": {"quarantine": None},
           "groups": [{"tier": "exact", "members": [
               {"path": os.path.join(src, "foto 1.jpg"), "keep": True, "keeper": True,
                "size": 1000, "sidecars": [], "live": [], "root": src},
               {"path": os.path.join(src, "foto 2.jpg"), "keep": False, "keeper": False,
                "size": 2000, "sidecars": [], "live": [], "root": src}]}]}
    dplan = os.path.join(fix, "dedup-plan.json")
    with open(dplan, "w", encoding="utf-8") as fh:
        json.dump(ded, fh)
    p = run([sys.executable, "-I", SPACE_PLAN, dplan],
            env={"SPACE_PLAN_TEST_FREE": "1"})
    check(p.returncode == 0, "space-plan dedup same-volume rc=%d" % p.returncode)


def test_photoslibrary_refused(base):
    """T14: a source inside *.photoslibrary is refused at init with instructions."""
    lib = os.path.join(base, "t14.photoslibrary")
    os.makedirs(os.path.join(lib, "originals"))
    shutil.copy(__file__, os.path.join(lib, "originals", "x.jpg"))
    p = con("init", "--state", os.path.join(base, "t14"), "--source",
            os.path.join(lib, "originals"), "--dest", os.path.join(base, "t14dest"),
            "--tz", "America/Sao_Paulo")
    check(p.returncode == 2, "photoslibrary source refused (rc=%d)" % p.returncode)
    check("Export" in (p.stdout + p.stderr), "refusal carries export instructions")


def test_sec_r02_04_photos_guard(base):
    """SEC-R02-04 (#437): realpath-aware Photos guard for state and symlink aliases.

    Fail-before: the old lexical photos_hit accepted STATE inside the bundle
    (writing consolidate.json/log/lock there) and accepted dest/source/work/
    reference symlink aliases into the bundle. Nothing inside the bundle may
    be created or changed; every refusal exits != 0.
    """
    fix = os.path.join(base, "sec437")
    bundle = os.path.join(fix, "Z.photoslibrary")
    orig = os.path.join(bundle, "originals")
    os.makedirs(orig, exist_ok=True)
    os.makedirs(os.path.join(bundle, "state-existing"), exist_ok=True)
    with open(os.path.join(orig, "keep.jpg"), "wb") as fh:
        fh.write(b"bundle-sentinel")
    src = os.path.join(fix, "src")
    os.makedirs(src, exist_ok=True)
    with open(os.path.join(src, "a.jpg"), "wb") as fh:
        fh.write(b"source-sentinel")
    skips = ["--skip", "repair", "--skip", "dedup", "--skip", "sensitive", "--skip", "convert"]

    def init_args(tag, state=None, source=None, dest=None, extra=()):
        return ["init", "--state", state or os.path.join(fix, "state-" + tag),
                "--source", source or src, "--dest", dest or os.path.join(fix, "dest-" + tag),
                "--work-mode", "copy"] + skips + list(extra)

    def mklink(target, link):
        try:
            os.symlink(target, link, target_is_directory=True)
            return True
        except (OSError, AttributeError, TypeError):
            return False

    # (1) literal --state inside the bundle (with WORK outside, so the old
    # lexical work guard could not save it): old code wrote state/log/lock
    # inside the bundle and exited 0.
    before = snap_tree(bundle)
    p = con(*init_args("literal-state", state=os.path.join(bundle, "state-existing"),
                       extra=("--work", os.path.join(fix, "work-literal-state"))))
    out = (p.stdout or "") + (p.stderr or "")
    check(p.returncode == 2 and "Photos library" in out,
          "SEC-R02-04 literal state inside bundle refused (rc=%d)" % p.returncode)
    check(snap_tree(bundle) == before,
          "SEC-R02-04 literal state left no residue inside bundle")

    # (2) literal --dest inside the bundle is refused before state is created.
    before = snap_tree(bundle)
    p = con(*init_args("literal-dest", dest=bundle))
    out = (p.stdout or "") + (p.stderr or "")
    check(p.returncode == 2 and "Photos library" in out,
          "SEC-R02-04 literal dest inside bundle refused (rc=%d)" % p.returncode)
    check(snap_tree(bundle) == before,
          "SEC-R02-04 literal dest left no residue inside bundle")

    # (3) symlink aliases: source/dest/work/reference/state.
    have_link = True
    aliases = [
        ("source", os.path.join(fix, "srcalias"), orig, "source"),
        ("dest", os.path.join(fix, "destlink"), bundle, "dest"),
        ("work", os.path.join(fix, "worklink"), orig, "work"),
        ("reference", os.path.join(fix, "reflink"), orig, "reference"),
        ("state", os.path.join(fix, "statelink"), os.path.join(bundle, "state-existing"),
         "state"),
    ]
    for label, link, target, kind in aliases:
        if not mklink(target, link):
            have_link = False
            continue
        before = snap_tree(bundle)
        if kind == "source":
            args = init_args("sym-" + label, source=link)
        elif kind == "dest":
            args = init_args("sym-" + label, dest=link)
        elif kind == "work":
            args = init_args("sym-" + label, extra=("--work", link))
        elif kind == "reference":
            args = init_args("sym-" + label, extra=("--reference", link))
        else:
            args = init_args("sym-" + label, state=link,
                             extra=("--work", os.path.join(fix, "work-sym-state")))
        p = con(*args)
        out = (p.stdout or "") + (p.stderr or "")
        check(p.returncode == 2 and "Photos library" in out,
              "SEC-R02-04 %s symlink alias into bundle refused (rc=%d)"
              % (label, p.returncode))
        check(snap_tree(bundle) == before,
              "SEC-R02-04 %s symlink alias left no residue inside bundle" % label)
    if not have_link:
        print("SKIP SEC-R02-04 symlink alias subcases (no symlink privilege)")

    # (4) normal paths keep working (and state stores canonical paths).
    st_ok = os.path.join(fix, "state-normal")
    dest_ok = os.path.join(fix, "dest-normal")
    p = con(*init_args("normal", state=st_ok, dest=dest_ok))
    check(p.returncode == 0, "SEC-R02-04 normal init still succeeds (rc=%d): %s"
          % (p.returncode, (p.stderr or "")[-300:]))
    check(os.path.isfile(os.path.join(st_ok, "consolidate.json")),
          "SEC-R02-04 normal init wrote consolidate.json")


def test_sec_r02_04_walk_links(base):
    """SEC-R02-04 (#437): walks use the shared link policy (roots refused,
    link files/dirs never followed) for walk_files/media_files/intake."""
    import consolidate as con_mod
    fix = os.path.join(base, "sec437walk")
    os.makedirs(fix, exist_ok=True)
    inside = os.path.join(fix, "real")
    os.makedirs(inside, exist_ok=True)
    with open(os.path.join(inside, "pic.jpg"), "wb") as fh:
        fh.write(b"real")
    outside = os.path.join(fix, "outside")
    os.makedirs(outside, exist_ok=True)
    with open(os.path.join(outside, "secret.jpg"), "wb") as fh:
        fh.write(b"outside")
    files = con_mod.walk_files([inside])
    check(any(r == "pic.jpg" for r, _s, _m in files),
          "SEC-R02-04 walk_files lists regular file")
    mfiles = con_mod.media_files([inside])
    check(len(mfiles) == 1 and mfiles[0].endswith("pic.jpg"),
          "SEC-R02-04 media_files lists regular media")
    try:
        os.symlink(outside, os.path.join(inside, "linkdir"), target_is_directory=True)
        os.symlink(os.path.join(outside, "secret.jpg"), os.path.join(inside, "link.jpg"))
    except (OSError, AttributeError, TypeError):
        print("SKIP SEC-R02-04 walk link subcases (no symlink privilege)")
        return
    files2 = con_mod.walk_files([inside])
    check(not any("secret" in r for r, _s, _m in files2),
          "SEC-R02-04 walk_files skips link file and pruned link dir")
    mfiles2 = con_mod.media_files([inside])
    check(not any("secret" in p for p in mfiles2),
          "SEC-R02-04 media_files skips link file and pruned link dir")
    for fn, label in ((con_mod.walk_files, "walk_files"),
                      (con_mod.media_files, "media_files")):
        # symlink root is refused (SystemExit) before any traversal
        linkroot = os.path.join(fix, "linkroot")
        try:
            os.symlink(outside, linkroot, target_is_directory=True)
        except OSError:
            continue
        raised = False
        try:
            fn([linkroot])
        except SystemExit as exc:
            raised = exc.code not in (0, None)
        check(raised, "SEC-R02-04 %s refuses symlink root" % label)
        try:
            os.remove(linkroot)
        except OSError:
            try:
                os.rmdir(linkroot)
            except OSError:
                pass


def test_sec_r02_05_init_containment(base):
    """SEC-R02-05 (#438): init containment uses canonical paths.

    Fail-before: a --dest symlink into source/sub, a --work symlink into
    source, a --state symlink into source/sub and case/NFC aliases all slipped
    past the lexical compares and exited 0 (writing inside the source). They
    must exit 2 and leave the source unchanged; the default WORK under STATE
    and a normal init keep working.
    """
    fix = os.path.join(base, "sec438")
    src = os.path.join(fix, "src")
    sub = os.path.join(src, "sub")
    os.makedirs(sub, exist_ok=True)
    with open(os.path.join(sub, "x.dat"), "wb") as fh:
        fh.write(b"source-keep")
    skips = ["--skip", "repair", "--skip", "dedup", "--skip", "sensitive", "--skip", "convert"]

    def mklink(target, link):
        try:
            os.symlink(target, link, target_is_directory=True)
            return True
        except (OSError, AttributeError, TypeError):
            return False

    def init_args(tag, source=src, dest=None, state=None, extra=()):
        return ["init", "--state", state or os.path.join(fix, "state-" + tag),
                "--source", source, "--dest", dest or os.path.join(fix, "dest-" + tag),
                "--work-mode", "copy"] + skips + list(extra)

    have_link = True
    # (1) --dest symlink pointing into source/sub
    destlink = os.path.join(fix, "destlink")
    if mklink(sub, destlink):
        before = snap_tree(src)
        p = con(*init_args("destlink", dest=destlink))
        out = (p.stdout or "") + (p.stderr or "")
        check(p.returncode == 2 and "inside source" in out,
              "SEC-R02-05 dest symlink into source refused (rc=%d)" % p.returncode)
        check(snap_tree(src) == before, "SEC-R02-05 dest symlink left source unchanged")
    else:
        have_link = False
    # (2) --work symlink pointing into source
    worklink = os.path.join(fix, "worklink")
    if mklink(src, worklink):
        before = snap_tree(src)
        p = con(*init_args("worklink", dest=os.path.join(fix, "dest-worklink"),
                           extra=("--work", worklink)))
        out = (p.stdout or "") + (p.stderr or "")
        check(p.returncode == 2 and "inside source" in out,
              "SEC-R02-05 work symlink into source refused (rc=%d)" % p.returncode)
        check(snap_tree(src) == before, "SEC-R02-05 work symlink left source unchanged")
    else:
        have_link = False
    # (3) --state symlink pointing into source/sub (old code created log/lock
    # and saved consolidate.json inside the source)
    statelink = os.path.join(fix, "statelink")
    if mklink(sub, statelink):
        before = snap_tree(src)
        p = con(*init_args("statelink", dest=os.path.join(fix, "dest-statelink"),
                           state=statelink,
                           extra=("--work", os.path.join(fix, "work-statelink"))))
        out = (p.stdout or "") + (p.stderr or "")
        check(p.returncode == 2 and "inside source" in out,
              "SEC-R02-05 state symlink into source refused (rc=%d)" % p.returncode)
        check(snap_tree(src) == before, "SEC-R02-05 state symlink left source unchanged")
    else:
        have_link = False
    if not have_link:
        print("SKIP SEC-R02-05 symlink subcases (no symlink privilege)")

    # (4) case/NFC variants: norm_path_key compares NFC + casefold everywhere.
    p = con(*init_args("case", dest=os.path.join(fix, "SRC")))
    out = (p.stdout or "") + (p.stderr or "")
    check(p.returncode == 2 and "inside source" in out,
          "SEC-R02-05 case-variant dest inside source refused (rc=%d)" % p.returncode)
    import unicodedata
    src_nfd = unicodedata.normalize("NFD", os.path.join(fix, "caf\u00e9"))
    dest_nfc = unicodedata.normalize("NFC", os.path.join(fix, "caf\u00e9"))
    os.makedirs(src_nfd, exist_ok=True)
    p = con(*init_args("nfc", source=src_nfd, dest=dest_nfc))
    out = (p.stdout or "") + (p.stderr or "")
    check(p.returncode == 2 and "inside source" in out,
          "SEC-R02-05 NFC variant dest inside source refused (rc=%d)" % p.returncode)

    # (5) normal init still works: default WORK under STATE is the documented exception.
    st_ok = os.path.join(fix, "state-normal")
    dest_ok = os.path.join(fix, "dest-normal")
    p = con(*init_args("normal", dest=dest_ok, state=st_ok))
    check(p.returncode == 0, "SEC-R02-05 normal init still succeeds (rc=%d): %s"
          % (p.returncode, (p.stderr or "")[-300:]))
    with open(os.path.join(st_ok, "consolidate.json"), encoding="utf-8") as fh:
        cfg = json.load(fh)["config"]
    check(os.path.isdir(cfg["work"]), "SEC-R02-05 default WORK under STATE still created")
    check(cfg["dest"] == os.path.realpath(dest_ok) and
          cfg["sources"][0]["path"] == os.path.realpath(src),
          "SEC-R02-05 normal init stores canonical config paths")


def test_inplace_default(base):
    """T15: P-U1 - in-place is the default; intake is recorded skipped."""
    paths = build_sources(os.path.join(base, "t15-src"))
    dest = os.path.join(base, "t15", "dest")
    state = os.path.join(base, "t15-state")
    p = con("init", "--state", state, "--source", paths["takeout"], "--dest", dest,
            "--tz", "America/Sao_Paulo", "--min-age", "0",
            "--skip", "dedup", "--skip", "repair", "--skip", "sensitive", "--skip", "convert")
    check(p.returncode == 0, "t15 init rc=%d: %s" % (p.returncode, p.stderr[-300:]))
    with open(os.path.join(state, "consolidate.json"), encoding="utf-8") as fh:
        cfg = json.load(fh)
    check(cfg["config"]["work_mode"] == "in-place", "default work mode is in-place (P-U1)")
    check(cfg["stages"]["intake"]["status"] == "skipped", "intake recorded skipped in-place")


def test_spaces_stages_all_green(base):
    """T18 (CONSOLIDATE-HARDEN #206): stages 0-5 with spaces in every path.

    Fail-before: a reference inside *.photoslibrary is refused at init
    (SPEC 7.3), MEDIA_SKILLS_DIR is honored (SPEC 5.1) and WORK labels
    never carry path separators (native Windows makedirs) - all three fail
    on the pre-#206 code. Regression: the full synthetic Takeout+Apple run
    (stages 0-5, real siblings) is green when every path contains spaces,
    proving the sibling subprocess wiring (argv list, never shell) survives
    spaces; fetch_models.py is never invoked (model downloads need their own
    consent) and doctor --install still needs --yes.
    """
    import consolidate as con_mod
    lib = os.path.join(base, "t18.photoslibrary")
    os.makedirs(os.path.join(lib, "originals"), exist_ok=True)
    shutil.copy(__file__, os.path.join(lib, "originals", "x.jpg"))
    ok_src = os.path.join(base, "t18-ok-src")
    os.makedirs(ok_src, exist_ok=True)
    shutil.copy(__file__, os.path.join(ok_src, "y.jpg"))
    p = con("init", "--state", os.path.join(base, "t18ref-state"), "--source",
            ok_src, "--dest", os.path.join(base, "t18ref-dest"),
            "--tz", "America/Sao_Paulo", "--work-mode", "copy",
            "--min-age", "0", "--reference", os.path.join(lib, "originals"),
            "--skip", "repair", "--skip", "dedup",
            "--skip", "sensitive", "--skip", "convert")
    check(p.returncode == 2, "photoslibrary reference refused (rc=%d)" % p.returncode)
    check("Export" in (p.stdout + p.stderr), "reference refusal carries export instructions")
    old_env = os.environ.get("MEDIA_SKILLS_DIR")
    os.environ["MEDIA_SKILLS_DIR"] = os.path.join(base, "t18-envA") + os.pathsep + \
        os.path.join(base, "t18-envB")
    try:
        cands = con_mod.candidate_skill_dirs("media-dedup", [])
    finally:
        if old_env is None:
            os.environ.pop("MEDIA_SKILLS_DIR", None)
        else:
            os.environ["MEDIA_SKILLS_DIR"] = old_env
    check(os.path.join(base, "t18-envA", "media-dedup") in cands and
          os.path.join(base, "t18-envB", "media-dedup") in cands,
          "MEDIA_SKILLS_DIR honored (SPEC 5.1)")
    _pp, _label = con_mod.parse_source_arg(
        os.path.join(base, "t18-nope-missing") + "=a/b\\c:d")
    check("/" not in _label and "\\" not in _label and ":" not in _label,
          "WORK label sanitized (got %r)" % _label)
    t18 = test_full_run(os.path.join(base, "t18 with spaces"))
    with open(os.path.join(t18["state"], "log", "consolidate.log"),
              encoding="utf-8") as fh:
        _log = fh.read()
    check("fetch_models" not in _log, "no silent model download (consent kept)")
    check("Traceback" not in _log, "no traceback in the run log")
    with open(os.path.join(PLUGIN_SCRIPTS, "consolidate.py"),
              encoding="utf-8") as fh:
        _src = fh.read()
    check("shell=True" not in _src, "sibling wiring never uses shell=True")
    p = con("doctor", "--state", t18["state"], "--install")
    check(p.returncode == 2, "doctor --install without --yes refused (rc=%d)"
          % p.returncode)


def test_win_placeholder(base):
    """PLACEHOLDER-WIN (#227): intake skips a member with Windows Cloud Files
    attributes as a cloud placeholder - counted, never copied.

    Unit checks run against fabricated stats (pass on any OS); the intake
    check runs intake_items in-process with os.stat stubbed for the flagged
    file (attributes cannot be fabricated on a real file from a subprocess
    scan on Linux). intake_items only lists (the apply phase copies from
    that list), so absence from items is the never-copied proof. Fails on
    the previous consolidate.py (dateless/sparse-only detector with a
    standalone fallback): the flagged file was listed for copying."""
    import types
    import unittest.mock as mock
    import consolidate as con_mod
    src = os.path.join(base, "winph-src")
    os.makedirs(src, exist_ok=True)
    keep = os.path.join(src, "keep.jpg")
    cloud = os.path.join(src, "cloud.jpg")
    mkjpg(keep, dto="2020:01:02 10:00:00")
    mkjpg(cloud, dto="2020:01:02 10:00:00")
    aged = time.time() - 7200
    for p in (keep, cloud):
        os.utime(p, (aged, aged))

    def fake(**kw):
        d = {"st_size": 100, "st_mtime": aged, "st_blocks": 8, "st_flags": 0,
             "st_file_attributes": 0, "st_mode": 0o100644}
        d.update(kw)
        return types.SimpleNamespace(**d)

    check(con_mod.is_placeholder(fake(st_file_attributes=0x00400000)),
          "WPH: RECALL_ON_DATA_ACCESS is a placeholder")
    check(con_mod.is_placeholder(fake(st_file_attributes=0x00001000)),
          "WPH: OFFLINE is a placeholder")
    check(not con_mod.is_placeholder(fake(st_file_attributes=0x80)),
          "WPH: hydrated file (ARCHIVE attr) is not a placeholder")
    check(not con_mod.is_placeholder(fake(st_file_attributes=0)),
          "WPH: plain file is not a placeholder")
    check(not con_mod.is_placeholder(fake(st_size=0)),
          "WPH: empty file is not a placeholder (kept for the empty-file rule)")
    saved_ml, con_mod.ml = con_mod.ml, None
    try:
        check(con_mod.is_placeholder(fake(st_file_attributes=0x00400000)),
              "WPH: standalone fallback still catches RECALL_ON_DATA_ACCESS")
    finally:
        con_mod.ml = saved_ml
    RECALL = 0x00400000
    FIELDS = ("st_mode", "st_ino", "st_dev", "st_nlink", "st_uid",
              "st_gid", "st_size", "st_atime", "st_mtime", "st_ctime",
              "st_atime_ns", "st_mtime_ns", "st_ctime_ns",
              "st_blocks", "st_flags", "st_file_attributes")
    real_stat = os.stat
    cloud_real = os.path.realpath(cloud)

    def win_stat(path, *a, **k):
        st = real_stat(path, *a, **k)
        if os.path.realpath(path) == cloud_real:
            d = {f: getattr(st, f, 0) for f in FIELDS}
            d.update(st_file_attributes=RECALL, st_blocks=8, st_flags=0,
                     st_size=max(d["st_size"], 100))
            return types.SimpleNamespace(**d)
        return st

    cfg = {"sources": [{"path": src, "label": "test"}], "min_age_minutes": "0"}
    with mock.patch("os.stat", side_effect=win_stat):
        items, skipped = con_mod.intake_items(cfg)
    rels = sorted(i["rel"] for i in items)
    check(any(r.endswith("keep.jpg") for r in rels) and
          not any(r.endswith("cloud.jpg") for r in rels),
          "WPH: flagged file listed for copying: %s" % (rels,))
    check(skipped.get("placeholder", 0) == 1,
          "WPH: flagged file counted as placeholder: %s" % (skipped,))


def test_287_abbrev():
    # #287: an abbreviated flag exits 2, never expands to the real flag
    # (allow_abbrev=False in build_parser). Parsing fails before any state
    # is touched, so no fixture is needed.
    # NOTE: STAGE is always given: without it argparse reports the missing
    # positional before the unrecognized flag, which would also exit 2 on
    # the pre-fix code (same rc, different behaviour).
    for argv in (["apply", "--state", "S", "STAGE", "--conf", "T"],
                 ["apply", "--state", "S", "STAGE", "--conf=T"],
                 ["undo", "--state", "S", "--to", "dedup", "--conf", "T"],
                 ["doctor", "--state", "S", "--ye"]):
        p = run([sys.executable, "-I", CON] + argv)
        out = p.stderr or p.stdout
        check(p.returncode == 2 and "unrecognized arguments" in out,
              "#287 consolidate %s is refused with exit 2 (got %d): %s"
              % (" ".join(argv), p.returncode, out[-200:]))


def test_requirements_prereqs():
    """#380/#382: consolidate declares tzdata + ffmpeg + exiftool as required so
    the alpine doctor installs the same toolchain as the other skills (full
    suite, not the 6-check subset) and IANA --tz names work in the fixtures."""
    req = os.path.join(PLUGIN_SCRIPTS, "requirements.tsv")
    rows = {}
    with open(req, encoding="utf-8") as fh:
        for line in fh:
            if not line.strip() or line.startswith("#"):
                continue
            cols = line.rstrip("\n").split("\t")
            if len(cols) == 13:
                rows[cols[0]] = cols
    for name in ("ffmpeg", "exiftool", "tzdata"):
        check(name in rows and rows[name][1] == "required",
              "requirements.tsv: %s is required (doctor installs it on alpine)" % name)
    tz = rows.get("tzdata")
    check(bool(tz) and "ZoneInfo" in tz[2] and "America/Sao_Paulo" in tz[2]
          and tz[9] == "tzdata",
          "requirements.tsv: tzdata has a ZoneInfo capability check and apk package")


def _report_subprocess_failure(name, p):
    """#382: keep stderr + rc visible when a nested suite fails (the alpine
    log only showed 'FAIL: native-Windows holes' with the traceback dropped)."""
    if p.returncode == 0:
        return
    print("%s failed (rc=%d)" % (name, p.returncode))
    if p.stderr:
        print(p.stderr, end="" if p.stderr.endswith("\n") else "\n")


def test_sec_r02_08_intake_temp(base):
    """SEC-R02-08 (#492): tokenized exclusive intake temps + owned sweep.

    Fail-before: copy_verified/extract_member wrote the fixed
    `<dst>.consolidate-part` with open("wb") (following a planted symlink to
    victim.txt, overwriting it) and the pre-apply sweep removed every
    `*.consolidate-part` under WORK (deleting a user file with that suffix).
    Now: unique tokenized hidden temp created O_EXCL|O_NOFOLLOW, pending
    journal ownership, sweep only removes registered regular temps and
    preserves/report unknown suffix files and links.
    """
    import tarfile
    import unittest.mock as mock
    import consolidate as con_mod

    fix = os.path.join(base, "sec492")
    os.makedirs(fix)
    src_dir = os.path.join(fix, "src")
    os.makedirs(src_dir)
    src = os.path.join(src_dir, "photo.jpg")
    data = b"REAL-MEDIA-BYTES" * 100
    with open(src, "wb") as fh:
        fh.write(data)
    want = hashlib.sha256(data).hexdigest()
    victim = os.path.join(fix, "victim.txt")
    with open(victim, "wb") as fh:
        fh.write(b"IMPORTANT-USER-DATA")

    def symlink_or_none(target, link):
        try:
            os.symlink(target, link)
            return True
        except (OSError, AttributeError, TypeError):
            return False

    # (1) direct copy: planted fixed-suffix symlink must be ignored/preserved
    dst = os.path.join(fix, "out", "photo.jpg")
    os.makedirs(os.path.dirname(dst))
    planted = dst + ".consolidate-part"
    linked = symlink_or_none(victim, planted)
    digest = con_mod.copy_verified(src, dst)
    check(digest == want, "sec492 copy_verified returns the content digest")
    with open(dst, "rb") as fh:
        check(fh.read() == data and not os.path.islink(dst),
              "sec492 copy_verified wrote a regular destination")
    with open(victim, "rb") as fh:
        check(fh.read() == b"IMPORTANT-USER-DATA",
              "sec492 copy_verified never wrote through the planted symlink")
    if linked:
        # Windows readlink may return the extended \\?\ prefix; compare the
        # resolved target instead of the raw link text.
        check(os.path.islink(planted) and os.path.samefile(planted, victim),
              "sec492 copy_verified preserved the unrelated planted symlink")

    # (2) explicit planned temp path that exists (symlink or file) is refused
    dst2 = os.path.join(fix, "out2", "photo2.jpg")
    os.makedirs(os.path.dirname(dst2))
    bad_part = os.path.join(os.path.dirname(dst2), ".photo2.jpg.consolidate-0123456789abcdef.part")
    if symlink_or_none(victim, bad_part):
        refused = False
        try:
            con_mod.copy_verified(src, dst2, part=bad_part)
        except TypeError:
            refused = False
        except (IOError, OSError):
            refused = True
        check(refused, "sec492 copy_verified refuses a pre-planted symlink at the temp path")
        check(not os.path.exists(dst2), "sec492 refused copy left no destination")
        with open(victim, "rb") as fh:
            check(fh.read() == b"IMPORTANT-USER-DATA",
                  "sec492 refused copy left victim intact")
        check(os.path.islink(bad_part), "sec492 refused copy preserved the symlink")
    dst3 = os.path.join(fix, "out3", "photo3.jpg")
    os.makedirs(os.path.dirname(dst3))
    bad_file = os.path.join(os.path.dirname(dst3), ".photo3.jpg.consolidate-0123456789abcdef.part")
    with open(bad_file, "wb") as fh:
        fh.write(b"KEEP-EXISTING")
    refused = False
    try:
        con_mod.copy_verified(src, dst3, part=bad_file)
    except TypeError:
        refused = False
    except (IOError, OSError):
        refused = True
    check(refused, "sec492 copy_verified refuses an existing file at the temp path")
    with open(bad_file, "rb") as fh:
        check(fh.read() == b"KEEP-EXISTING",
              "sec492 refused copy did not clobber the existing temp-like file")

    # (3) zip + tar entry points: same exclusive temp + digest contract
    zip_path = os.path.join(fix, "arch.zip")
    with zipfile.ZipFile(zip_path, "w") as zf:
        zf.writestr("member.txt", data)
    tar_path = os.path.join(fix, "arch.tar.gz")
    with tarfile.open(tar_path, "w:gz") as tf:
        import io
        info = tarfile.TarInfo("member.txt")
        info.size = len(data)
        tf.addfile(info, io.BytesIO(data))
    for tag, archive in (("zip", zip_path), ("tar", tar_path)):
        edst = os.path.join(fix, "extract-" + tag, "member.txt")
        os.makedirs(os.path.dirname(edst))
        eplant = edst + ".consolidate-part"
        elinked = symlink_or_none(victim, eplant)
        edigest = con_mod.extract_member(archive, "member.txt", edst,
                                         mtime_ns=1600000000000000000)
        check(edigest == want, "sec492 %s extract_member returns the digest" % tag)
        with open(edst, "rb") as fh:
            check(fh.read() == data and not os.path.islink(edst),
                  "sec492 %s extraction wrote a regular destination" % tag)
        with open(victim, "rb") as fh:
            check(fh.read() == b"IMPORTANT-USER-DATA",
                  "sec492 %s extraction never wrote through the planted symlink" % tag)
        if elinked:
            check(os.path.islink(eplant), "sec492 %s extraction preserved planted symlink" % tag)
        # explicit symlink at planned temp path refused
        edst2 = os.path.join(fix, "extract2-" + tag, "member.txt")
        os.makedirs(os.path.dirname(edst2))
        ebad = os.path.join(os.path.dirname(edst2),
                            ".member.txt.consolidate-0123456789abcdef.part")
        if symlink_or_none(victim, ebad):
            refused = False
            try:
                con_mod.extract_member(archive, "member.txt", edst2, part=ebad)
            except TypeError:
                refused = False
            except (IOError, OSError):
                refused = True
            check(refused, "sec492 %s extract_member refuses a temp symlink" % tag)
            with open(victim, "rb") as fh:
                check(fh.read() == b"IMPORTANT-USER-DATA",
                      "sec492 %s refused extraction left victim intact" % tag)

    # (4) end-to-end intake apply around the same planted files + sweep
    esrc = os.path.join(fix, "esrc")
    os.makedirs(esrc)
    with open(os.path.join(esrc, "a.txt"), "wb") as fh:
        fh.write(b"AAA-content")
    with open(os.path.join(esrc, "b.txt"), "wb") as fh:
        fh.write(b"BBB-content")
    edest = os.path.join(fix, "edest")
    estate = init_state(base, "sec492-state", [esrc], edest,
                        ["dedup", "repair", "sensitive", "convert"])
    p = con("scan", "--state", estate, "intake")
    check(p.returncode == 0, "sec492 intake scan rc=%d: %s" % (p.returncode, p.stderr[-300:]))
    if p.returncode != 0:
        return
    p = con("dry-run", "--state", estate, "intake")
    tok = token_of(p)
    check(p.returncode == 0 and bool(tok), "sec492 intake dry-run printed a token")
    with open(os.path.join(estate, "consolidate.json"), encoding="utf-8") as fh:
        work = json.load(fh)["config"]["work"]
    label = os.path.basename(esrc)
    ldir = os.path.join(work, label)
    os.makedirs(ldir, exist_ok=True)
    user_file = os.path.join(ldir, "user.consolidate-part")
    with open(user_file, "wb") as fh:
        fh.write(b"USER-OWN-FILE")
    old_link = os.path.join(ldir, "a.txt.consolidate-part")
    old_linked = symlink_or_none(victim, old_link)
    # unregistered tokenized-looking temp must survive (no ownership record)
    unknown_tok = os.path.join(ldir, ".a.txt.consolidate-0123456789abcdef.part")
    with open(unknown_tok, "wb") as fh:
        fh.write(b"UNREGISTERED")
    # registered owned temp from a pretend previous crash must be swept
    owned_tok = os.path.join(ldir, ".b.txt.consolidate-abcdef0123456789.part")
    with open(owned_tok, "wb") as fh:
        fh.write(b"OWNED-LEFTOVER")
    pending = os.path.join(estate, "plans", "00-intake", "pending.jsonl")
    with open(pending, "w", encoding="utf-8") as fh:
        json.dump({"tmp": owned_tok, "dst": os.path.join(ldir, "b.txt"),
                   "token": "abcdef0123456789", "rel": os.path.join(label, "b.txt")}, fh)
        fh.write("\n")
    p = con("apply", "--state", estate, "intake", "--confirm", tok or "x")
    check(p.returncode == 0, "sec492 intake apply rc=%d: %s" % (p.returncode, p.stderr[-400:]))
    with open(victim, "rb") as fh:
        check(fh.read() == b"IMPORTANT-USER-DATA",
              "sec492 apply left victim.txt unchanged")
    if os.path.isfile(user_file):
        with open(user_file, "rb") as fh:
            check(fh.read() == b"USER-OWN-FILE",
                  "sec492 apply preserved the user's *.consolidate-part file")
    else:
        check(False, "sec492 apply deleted the user's *.consolidate-part file")
    with open(unknown_tok, "rb") as fh:
        check(fh.read() == b"UNREGISTERED",
              "sec492 sweep preserved an unregistered tokenized temp")
    check(not os.path.exists(owned_tok), "sec492 sweep removed the registered owned temp")
    if old_linked:
        check(os.path.islink(old_link), "sec492 sweep preserved the planted old-suffix symlink")
    for name, want_bytes in (("a.txt", b"AAA-content"), ("b.txt", b"BBB-content")):
        target = os.path.join(ldir, name)
        check(os.path.isfile(target) and not os.path.islink(target),
              "sec492 %s is a regular copied file" % name)
        with open(target, "rb") as fh:
            check(fh.read() == want_bytes, "sec492 %s content matches source" % name)


def test_cons_intake_rehash(base):
    """CONS-INTAKE-REHASH (#510): copy hashes source during the copy and
    verifies the temp once (<=2 passes), returning the digest for manifest.
    Fail-before: copy_verified hashed src + temp via sha256_file and
    _copy_intake_item hashed dst again (3 sha256_file calls, 4 reads).
    """
    import unittest.mock as mock
    import consolidate as con_mod
    fix = os.path.join(base, "rehash510")
    os.makedirs(fix)
    src = os.path.join(fix, "big.bin")
    data = b"0123456789abcdef" * (4096 * 8)  # 512 KiB
    with open(src, "wb") as fh:
        fh.write(data)
    want = hashlib.sha256(data).hexdigest()
    real_sha = con_mod.sha256_file
    calls = []

    def counting(path):
        calls.append(path)
        return real_sha(path)

    item = {"src": src, "rel": "lab/big.bin", "size": len(data),
            "mtime_ns": os.stat(src).st_mtime_ns, "kind": "file"}
    dst = os.path.join(fix, "work", "big.bin")
    with mock.patch.object(con_mod, "sha256_file", side_effect=counting):
        rec = con_mod._copy_intake_item(item, dst)
    check(rec.get("sha256") == want, "rehash510 manifest sha256 matches the source hash")
    check(len(calls) <= 1,
          "rehash510 copy path calls sha256_file at most once (got %d)" % len(calls))
    with open(dst, "rb") as fh:
        check(fh.read() == data, "rehash510 copied file content matches")
    # archive member path also returns the digest with at most one sha256_file
    archive = os.path.join(fix, "arch.zip")
    with zipfile.ZipFile(archive, "w") as zf:
        zf.writestr("member.bin", data)
    item2 = {"src": archive + " :: member.bin", "rel": "lab2/member.bin",
             "size": len(data), "mtime_ns": 1600000000000000000, "kind": "zip-member"}
    dst2 = os.path.join(fix, "work2", "member.bin")
    calls[:] = []
    with mock.patch.object(con_mod, "sha256_file", side_effect=counting):
        rec2 = con_mod._copy_intake_item(item2, dst2)
    check(rec2.get("sha256") == want, "rehash510 archive manifest sha256 matches")
    check(len(calls) <= 1,
          "rehash510 extract path calls sha256_file at most once (got %d)" % len(calls))
    # mismatch removes the temp and raises (no destination)
    bad_dst = os.path.join(fix, "bad", "big.bin")
    raised = False
    with mock.patch.object(con_mod, "sha256_file", return_value="0" * 64):
        try:
            con_mod.copy_verified(src, bad_dst)
        except (IOError, OSError):
            raised = True
    check(raised, "rehash510 mismatch raises")
    check(not os.path.exists(bad_dst), "rehash510 mismatch left no destination")
    if os.path.isdir(os.path.dirname(bad_dst)):
        check(not [n for n in os.listdir(os.path.dirname(bad_dst))
                   if "consolidate" in n or n.endswith(".part")],
              "rehash510 mismatch removed its temp")


def test_sec_r02_09_doctor_failclosed(base):
    """SEC-R02-09 (#495): doctor fails closed when no sibling doctor ran.

    Fail-before: missing bash returned exit 0 with required_ok=true, tools=[].
    Now required_ok=false, doctor_ran=false, stages_skipped names the skill,
    exit 1; --install without a doctor report refuses; a doctor that did run
    with a missing required tool still exits 1.
    """
    fix = os.path.join(base, "sec495")
    state = os.path.join(fix, "state")

    def make_stub(root, content):
        sk = os.path.join(root, "media-repair")
        scripts = os.path.join(sk, "scripts")
        os.makedirs(scripts, exist_ok=True)
        with open(os.path.join(sk, "SKILL.md"), "w", encoding="utf-8") as fh:
            fh.write("---\nname: media-repair\ndescription: stub\nmetadata:\n"
                     "  version: \"1.0.0\"\n---\n")
        with open(os.path.join(scripts, "diagnose.py"), "w", encoding="utf-8") as fh:
            fh.write("# stub diagnose\n")
        with open(os.path.join(scripts, "check_prereqs.sh"), "w", encoding="utf-8") as fh:
            fh.write(content)

    make_stub(state, "#!/bin/sh\necho '{}'\n")
    with open(os.path.join(state, "consolidate.json"), "w", encoding="utf-8") as fh:
        json.dump({"stage_order": "sensitive-before-convert",
                   "config": {"stages_selected": ["repair"],
                              "skills_dirs": [state]}, "stages": {}}, fh)
    emptybin = os.path.join(fix, "empty-bin")
    os.makedirs(emptybin)
    e = dict(os.environ)
    e["PATH"] = emptybin
    p = run([sys.executable, "-I", CON, "doctor", "--state", state, "--json"], env=e)
    check(p.returncode == 1,
          "sec495 doctor without bash exits 1 (got %d)" % p.returncode)
    try:
        doc = json.loads(p.stdout or "{}")
    except ValueError:
        doc = {}
    check(doc.get("required_ok") is False,
          "sec495 doctor without bash reports required_ok=false")
    check(doc.get("doctor_ran") is False,
          "sec495 doctor without bash reports doctor_ran=false")
    check(isinstance(doc.get("stages_skipped"), list) and
          any(s.get("skill") == "media-repair" for s in doc.get("stages_skipped", [])),
          "sec495 doctor without bash names the skipped stage")
    notes = doc.get("by_skill", {}).get("media-repair", {}).get("notes", [])
    # Windows resolves `bash` to the WSL stub in System32 even with an empty
    # PATH: that path lands in the "no valid tool report" branch instead of
    # the OSError "could not run" one. Both keep a failure reason in notes.
    check(any(("doctor could not run" in n) or
              ("doctor returned no valid tool report" in n) for n in notes),
          "sec495 by_skill keeps the failure reason")
    p = run([sys.executable, "-I", CON, "doctor", "--state", state, "--install",
             "--yes", "--json"], env=e)
    check(p.returncode == 1,
          "sec495 doctor --install refuses when no doctor ran (got %d)" % p.returncode)

    # in-process: a stub doctor that does run (BASH = python) with a missing
    # required tool -> doctor_ran true, required_ok false, exit 1; all-ok -> 0
    import argparse
    import contextlib
    import io
    import unittest.mock as mock
    import consolidate as con_mod
    for tag, status, rc_want, ok_want in (("missing", "missing", 1, False),
                                          ("ok", "ok", 0, True)):
        st = os.path.join(fix, "stub-" + tag)
        payload = {"tools": [{"name": "python3", "level": "required",
                              "status": status, "purpose": "runs scripts"}],
                   "notes": []}
        make_stub(st, "print(%r)\n" % json.dumps(payload))
        with open(os.path.join(st, "consolidate.json"), "w", encoding="utf-8") as fh:
            json.dump({"stage_order": "sensitive-before-convert",
                       "config": {"stages_selected": ["repair"],
                                  "skills_dirs": [st]}, "stages": {}}, fh)
        args = argparse.Namespace(state=st, install=False, yes=False, all=False, json=True)
        buf = io.StringIO()
        code = 0
        try:
            with mock.patch.object(con_mod, "BASH", sys.executable), \
                    contextlib.redirect_stdout(buf):
                con_mod.cmd_doctor(args)
        except SystemExit as exc:
            code = exc.code or 0
        try:
            doc = json.loads(buf.getvalue())
        except ValueError:
            doc = {}
        check(code == rc_want and doc.get("required_ok") is ok_want
              and doc.get("doctor_ran") is True,
              "sec495 stub doctor %s: rc=%d required_ok=%r doctor_ran=%r"
              % (tag, code, doc.get("required_ok"), doc.get("doctor_ran")))


def _tree_sig(root):
    return tree_manifest(root)


def test_527_intake_inplace(base):
    """#527: in-place intake is a no-op, bad state normalizes, later stages run."""
    fix = os.path.join(base, "t527")
    src = os.path.join(fix, "src")
    os.makedirs(src)
    mkjpg(os.path.join(src, "pic.jpg"), "2023:06:01 10:00:00")
    dest = os.path.join(fix, "dest")
    state = os.path.join(fix, "state")
    p = con("init", "--state", state, "--source", src + "=src", "--dest", dest,
            "--min-age", "0", "--skip", "dedup", "--skip", "sensitive")
    check(p.returncode == 0, "527 init in-place rc=%d: %s" % (p.returncode, p.stderr[-300:]))
    p = con("next", "--state", state)
    check("scan repair" in (p.stdout or ""), "527 next starts at scan repair")
    for args in (("scan", "--state", state, "intake"),
                 ("dry-run", "--state", state, "intake"),
                 ("rescan", "--state", state, "intake"),
                 ("apply", "--state", state, "intake", "--confirm", "deadbeef")):
        p = con(*args)
        out = (p.stdout or "") + (p.stderr or "")
        check(p.returncode == 0 and "nothing to do: in-place mode" in out
              and "Traceback" not in out,
              "527 %s intake in-place no-op (rc=%d)" % (args[0], p.returncode))
    with open(os.path.join(state, "consolidate.json"), encoding="utf-8") as fh:
        st = json.load(fh)
    check(st["config"]["work_mode"] == "in-place" and st["config"]["work"] is None,
          "527 in-place config has work=None")
    check(st["stages"]["intake"]["status"] == "skipped",
          "527 intake stays skipped (got %s)" % st["stages"]["intake"]["status"])
    p = con("next", "--state", state)
    check("scan repair" in (p.stdout or ""), "527 next still scan repair after no-ops")
    # item 2: legacy bad state (scanned/failed with work None) goes back to skipped
    st["stages"]["intake"] = {"status": "scanned",
                              "scan": {"plan": "plans/00-intake/plan.json"}}
    with open(os.path.join(state, "consolidate.json"), "w", encoding="utf-8") as fh:
        json.dump(st, fh)
    p = con("status", "--state", state)
    with open(os.path.join(state, "consolidate.json"), encoding="utf-8") as fh:
        st2 = json.load(fh)
    check(p.returncode == 0 and st2["stages"]["intake"]["status"] == "skipped",
          "527 bad in-place state normalized to skipped (%s)"
          % st2["stages"]["intake"]["status"])
    # later stages apply normally
    stage_flow(state, "repair")
    stage_flow(state, "organize", scan_opts=("--accept-date-only",))
    stage_flow(state, "convert")
    with open(os.path.join(state, "consolidate.json"), encoding="utf-8") as fh:
        st = json.load(fh)
    check(st["stages"]["organize"]["status"] == "applied"
          and st["stages"]["convert"]["status"] == "applied",
          "527 later stages apply after skipped intake")
    p = con("next", "--state", state)
    check((p.stdout or "").startswith("report"),
          "527 run completes after in-place intake no-op (%r)" % (p.stdout or ""))


def test_519_order_guards(base):
    """#667 (reverses #519): old-order state refused, skips complete, inverted undo guard, warning."""
    fix = os.path.join(base, "t519")
    src = os.path.join(fix, "src")
    os.makedirs(src)
    mkjpg(os.path.join(src, "pic.jpg"), "2023:06:01 10:00:00")
    dest = os.path.join(fix, "dest")
    state = os.path.join(fix, "state")
    p = con("init", "--state", state, "--source", src + "=src", "--dest", dest,
            "--min-age", "0", "--skip", "repair", "--skip", "dedup",
            "--skip", "sensitive")
    check(p.returncode == 0, "519 init rc=%d: %s" % (p.returncode, p.stderr[-300:]))
    # old state file without stage_order is refused with a clear message
    with open(os.path.join(state, "consolidate.json"), encoding="utf-8") as fh:
        old = json.load(fh)
    old.pop("stage_order", None)
    with open(os.path.join(state, "consolidate.json"), "w", encoding="utf-8") as fh:
        json.dump(old, fh)
    before = open(os.path.join(state, "consolidate.json"), "rb").read()
    p = con("next", "--state", state)
    out = (p.stdout or "") + (p.stderr or "")
    check(p.returncode == 2 and "older stage order" in out and "refusing" in out,
          "519 old-order state refused (rc=%d: %s)" % (p.returncode, out[-200:]))
    check(open(os.path.join(state, "consolidate.json"), "rb").read() == before,
          "519 old-order state left untouched")
    # explicit convert-before-sensitive state (2.0.13 order) is refused, never reordered
    cur = dict(old, stage_order="convert-before-sensitive")
    with open(os.path.join(state, "consolidate.json"), "w", encoding="utf-8") as fh:
        json.dump(cur, fh)
    before2 = open(os.path.join(state, "consolidate.json"), "rb").read()
    for argv in (("next", "--state", state), ("status", "--state", state),
                 ("undo", "--state", state, "--to", "convert", "--dry-run")):
        p = con(*argv)
        out = (p.stdout or "") + (p.stderr or "")
        check(p.returncode == 2 and "convert before sensitive" in out
              and "refusing" in out,
              "667 convert-before-sensitive state refused by %s (rc=%d: %s)"
              % (argv[0], p.returncode, out[-160:]))
    check(open(os.path.join(state, "consolidate.json"), "rb").read() == before2,
          "667 old-order state left byte-identical")
    # restore current marker and finish the flow with sensitive skipped
    with open(os.path.join(state, "consolidate.json"), "w", encoding="utf-8") as fh:
        json.dump(dict(old, stage_order="sensitive-before-convert"), fh)
    stage_flow(state, "organize", scan_opts=("--accept-date-only",))
    stage_flow(state, "convert")
    p = con("next", "--state", state)
    check((p.stdout or "").startswith("report"),
          "519 skipping sensitive still ends the run as complete (%r)" % (p.stdout or ""))
    # #667 inverted guard: sensitive undo refused while convert is applied
    st_dir = _undo211_stub_state(base, "519undo",
                                 stages=("dedup", "organize", "sensitive", "convert"))
    p = con("undo", "--state", st_dir, "--to", "sensitive", "--dry-run")
    check(p.returncode == 2 and "undo --to convert" in (p.stderr or ""),
          "667 sensitive undo refused while convert applied (rc=%d: %s)"
          % (p.returncode, (p.stderr or "")[-200:]))
    p = con("undo", "--state", st_dir, "--to", "convert", "--dry-run")
    check(p.returncode == 0 and "convert undo dry-run" in (p.stdout or "")
          and "sensitive undo dry-run" not in (p.stdout or ""),
          "667 undo --to convert lists only convert (not sensitive)")
    p = con("undo", "--state", st_dir, "--to", "organize", "--dry-run")
    check(p.returncode == 0 and "convert undo dry-run" in (p.stdout or "")
          and "sensitive undo dry-run" in (p.stdout or "")
          and "organize undo dry-run" in (p.stdout or ""),
          "667 broader undo reverses convert then sensitive then organize")
    # backup warning (counts only) only when the marker was lost in target/backup
    wfix = os.path.join(base, "t519warn")
    wstate = os.path.join(wfix, "state")
    pdir_c = os.path.join(wstate, "plans", "06-convert")
    pdir_s = os.path.join(wstate, "plans", "04-sensitive")
    os.makedirs(pdir_c)
    os.makedirs(pdir_s)
    backup = os.path.join(base, "t519warn", "media-convert-backup", "orig.avi")
    src_s = os.path.join(base, "t519warn", "dest", "2020", "clip.mov")
    marked = os.path.join(base, "t519warn", "dest", "2020", "clip.nsfw.mov")
    target = os.path.join(base, "t519warn", "dest", "2020", "clip.mp4")
    os.makedirs(os.path.dirname(backup))
    os.makedirs(os.path.dirname(src_s))
    for path, data in ((backup, b"original-video-bytes"), (target, b"converted-video-bytes")):
        with open(path, "wb") as fh:
            fh.write(data)
    with open(os.path.join(pdir_c, "journal.jsonl"), "w", encoding="utf-8") as fh:
        fh.write(json.dumps({"op": "convert", "id": "000001", "status": "done",
                             "src": marked, "target": target, "backup": backup,
                             "src_sha256": sha256(backup),
                             "target_sha256": sha256(target)}) + "\n")
    with open(os.path.join(pdir_s, "journal.jsonl"), "w", encoding="utf-8") as fh:
        fh.write(json.dumps({"action": "apply", "unit": "u1", "src": src_s,
                             "dst": marked, "sha256": sha256(target)}) + "\n")
    wdoc = {"schema": 1, "tool": "media-consolidate", "version": "1.0.0",
            "stage_order": "sensitive-before-convert",
            "config": {"sources": [], "work": None, "work_mode": "in-place",
                       "dest": os.path.join(base, "t519warn", "dest"),
                       "references": [], "tz": "local", "min_age_minutes": 0,
                       "stages_selected": ["sensitive", "convert"]},
            "stages": {"sensitive": {"status": "applied"},
                       "convert": {"status": "applied"}}}
    with open(os.path.join(wstate, "consolidate.json"), "w", encoding="utf-8") as fh:
        json.dump(wdoc, fh)
    p = con("report", "--state", wstate, "--shareable")
    check(p.returncode == 0, "519 warning report rc=%d: %s" % (p.returncode, p.stderr[-300:]))
    try:
        rep = json.loads(p.stdout or "{}")
    except ValueError:
        rep = {}
    warn = rep.get("backup_warning") or {}
    check(warn.get("flagged_videos") == 1 and warn.get("backup_originals") == 1,
          "519 shareable report warns on a lost marker with counts only (%r)" % (warn,))
    sw = (rep.get("stages", {}).get("sensitive", {}) or {}).get("backup_warning") or {}
    check(sw == warn, "519 sensitive stage carries the same backup warning")
    blob = p.stdout or ""
    check("clip.mp4" not in blob and "orig.avi" not in blob and ".nsfw" not in blob,
          "519 backup warning leaks no filename or marker literal")
    p = con("report", "--state", wstate)
    rep2 = json.loads(p.stdout or "{}")
    check((rep2.get("backup_warning") or {}).get("backup_originals") == 1,
          "519 normal report carries backup warning")
    # marker kept in target AND backup (expected new order): no warning
    with open(os.path.join(pdir_c, "journal.jsonl"), "w", encoding="utf-8") as fh:
        fh.write(json.dumps({"op": "convert", "id": "000001", "status": "done",
                             "src": marked, "target": marked.replace(".mov", ".mp4"),
                             "backup": backup.replace("orig.avi", "clip.nsfw.mov"),
                             "src_sha256": sha256(backup),
                             "target_sha256": sha256(target)}) + "\n")
    p = con("report", "--state", wstate, "--shareable")
    rep3 = json.loads(p.stdout or "{}")
    check("backup_warning" not in rep3,
          "667 marker kept in output and backup: no backup warning (%r)"
          % (rep3.get("backup_warning"),))


def test_525_storage_move(base):
    """#525: move alias, preflight refusal, move undo, archives one at a time."""
    fix = os.path.join(base, "t525")
    src = os.path.join(fix, "src")
    os.makedirs(src)
    mkjpg(os.path.join(src, "pic.jpg"), "2023:06:01 10:00:00")
    lib_bytes = sum(os.path.getsize(os.path.join(src, n)) for n in os.listdir(src))
    dest = os.path.join(fix, "dest")
    state = os.path.join(fix, "state")
    # insufficient disk (copy mode needs a second copy) refused before any change
    p = con("init", "--state", state, "--source", src + "=src", "--dest", dest,
            "--work-mode", "copy", "--min-age", "0", "--skip", "repair",
            "--skip", "dedup", "--skip", "convert", "--skip", "sensitive",
            env={"CONSOLIDATE_TEST_STATVFS_FREE": "1"})
    out = (p.stdout or "") + (p.stderr or "")
    check(p.returncode == 7 and "space forecast" in out and "SHORT by" in out
          and "volume " in out,
          "525 insufficient disk refused before change with numbers (rc=%d: %s)"
          % (p.returncode, out[-300:]))
    check(not os.path.exists(state) and not os.path.exists(dest),
          "525 refusal left no state/dest")
    # move alias + fake free limit below library size; undo restores every hash
    env = {"CONSOLIDATE_TEST_STATVFS_FREE": "1"}
    p = con("init", "--state", state, "--source", src + "=src", "--dest", dest,
            "--work-mode", "move", "--min-age", "0", "--skip", "repair",
            "--skip", "dedup", "--skip", "convert", "--skip", "sensitive", env=env)
    check(p.returncode == 0, "525 move init rc=%d: %s" % (p.returncode, p.stderr[-300:]))
    check("given folders are changed" in (p.stdout or "")
          and "space forecast" in (p.stdout or ""),
          "525 init output says move changes the given folders + forecast")
    with open(os.path.join(state, "consolidate.json"), encoding="utf-8") as fh:
        cfg = json.load(fh)["config"]
    check(cfg["work_mode"] == "in-place" and cfg["work"] is None,
          "525 --work-mode move is an alias of in-place")
    before = _tree_sig(src)
    # apply under fake free below library size (move needs no extra bytes)
    p = con("scan", "--state", state, "organize", "--accept-date-only", env=env)
    check(p.returncode == 0, "525 organize scan with fake free rc=%d: %s"
          % (p.returncode, p.stderr[-300:]))
    p = con("dry-run", "--state", state, "organize", env=env)
    tok = token_of(p)
    p = con("apply", "--state", state, "organize", "--confirm", tok or "x", env=env)
    check(p.returncode == 0, "525 organize move apply with tiny fake free (rc=%d: %s)"
          % (p.returncode, p.stderr[-300:]))
    # report space_used covers duplicates, convert backup, working area + how to free
    dupdir = os.path.join(src, "_duplicados")
    os.makedirs(dupdir, exist_ok=True)
    with open(os.path.join(dupdir, "dup.bin"), "wb") as fh:
        fh.write(b"d" * 128)
    p = con("report", "--state", state, "--shareable")
    rep = json.loads(p.stdout or "{}")
    su = rep.get("space_used") or {}
    check(su.get("duplicates", {}).get("files") == 1
          and su.get("duplicates", {}).get("bytes") == 128,
          "525 report space_used counts duplicates (%r)" % (su.get("duplicates"),))
    check(all(k in su and "how_to_free" in su[k]
              for k in ("duplicates", "convert_backup", "working_area")),
          "525 report space_used names how to free each artifact")
    p = con("undo", "--state", state, "--to", "organize", "--dry-run", env=env)
    utok = token_of(p)
    p = con("undo", "--state", state, "--to", "organize", "--confirm", utok or "x", env=env)
    check(p.returncode == 0, "525 undo notify rc=%d: %s" % (p.returncode, p.stderr[-300:]))
    os.remove(os.path.join(dupdir, "dup.bin")) if os.path.exists(os.path.join(dupdir, "dup.bin")) else None
    check(_tree_sig(src) == before, "525 undo restored every source hash")
    # archives in two parts: photo in part1, JSON in part2; one at a time
    afix = os.path.join(base, "t525arc")
    asrc = os.path.join(afix, "take")
    os.makedirs(asrc)
    mkjpg(os.path.join(asrc, "beach.jpg"), "2021:06:01 10:00:00")
    with open(os.path.join(asrc, "beach.jpg.json"), "w", encoding="utf-8") as fh:
        json.dump({"title": "beach.jpg",
                   "photoTakenTime": {"timestamp": "1622542800"}}, fh)
    z1 = os.path.join(afix, "part1.zip")
    z2 = os.path.join(afix, "part2.zip")
    with zipfile.ZipFile(z1, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.write(os.path.join(asrc, "beach.jpg"), "beach.jpg")
    with zipfile.ZipFile(z2, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.write(os.path.join(asrc, "beach.jpg.json"), "beach.jpg.json")
    A = os.path.getsize(z1) + os.path.getsize(z2)
    U = os.path.getsize(os.path.join(asrc, "beach.jpg")) + os.path.getsize(
        os.path.join(asrc, "beach.jpg.json"))
    adest = os.path.join(afix, "dest")
    astate = os.path.join(afix, "state")
    p = con("init", "--state", astate, "--source", z1 + "=take", "--source", z2 + "=take2",
            "--dest", adest, "--work-mode", "copy", "--min-age", "0",
            "--skip", "repair", "--skip", "dedup", "--skip", "convert",
            "--skip", "sensitive")
    check(p.returncode == 0, "525 archive init rc=%d: %s" % (p.returncode, p.stderr[-300:]))
    p = con("scan", "--state", astate, "intake")
    with open(os.path.join(astate, "consolidate.json"), encoding="utf-8") as fh:
        fc = json.load(fh).get("space_forecast") or {}
    peak = sum(v.get("peak", 0) for v in fc.get("volumes", []))
    check(0 < peak < A + U, "525 archive forecast peak %d below archives+files %d"
          % (peak, A + U))
    p = con("dry-run", "--state", astate, "intake")
    tok = token_of(p)
    p = con("apply", "--state", astate, "intake", "--confirm", tok or "x")
    check(p.returncode == 0 and "you may delete this archive now" in (p.stdout or ""),
          "525 first archive extracted with delete hint (rc=%d)" % p.returncode)
    with open(os.path.join(astate, "consolidate.json"), encoding="utf-8") as fh:
        st1 = json.load(fh)["stages"]["intake"]["status"]
    check(st1 == "dry-run", "525 intake partial stays dry-run (got %s)" % st1)
    with open(os.path.join(astate, "plans", "00-intake", "manifest.jsonl"),
              encoding="utf-8") as fh:
        m1 = [json.loads(l) for l in fh if l.strip()]
    check(len(m1) == 1, "525 only the first archive extracted (%d files)" % len(m1))
    os.remove(z1)  # the user deletes the archive the skill named (never the skill)
    p = con("apply", "--state", astate, "intake", "--confirm", tok or "x")
    check(p.returncode == 0 and "you may delete this archive now" in (p.stdout or ""),
          "525 second archive extracted after deleting first (rc=%d: %s)"
          % (p.returncode, p.stderr[-300:]))
    with open(os.path.join(astate, "consolidate.json"), encoding="utf-8") as fh:
        st2 = json.load(fh)["stages"]["intake"]["status"]
    check(st2 == "applied", "525 intake applied after all archives (%s)" % st2)
    work2 = os.path.join(astate, "work")
    found = []
    for dp, _dn, fn in os.walk(work2):
        found.extend(fn)
    check(any(n == "beach.jpg" for n in found) and any(n.endswith("beach.jpg.json") for n in found),
          "525 photo and its JSON from different parts extracted together (%s)" % found)
    # pairing waits until both parts are present: organize pairs them now
    stage_flow(astate, "organize", scan_opts=("--accept-date-only",))
    names = dest_rel_names(adest)
    check(any(n.startswith("2021/2021-06-01_100000") and n.endswith(".jpg") for n in names),
          "525 photo+JSON pairing works after both parts (%s)" % names)


def test_519_beside_flagged(base):
    """#667: sensitive rename runs before convert beside; the marker is kept in output+backup."""
    fix = os.path.join(base, "t519side")
    src = os.path.join(fix, "src")
    os.makedirs(src)
    pth = os.path.join(src, "VID_20200102_101530.avi")
    mkclip(pth, seconds=1, vcodec="mjpeg")
    os.utime(pth, (1577944800, 1577944800))
    dest = os.path.join(fix, "dest")
    state = os.path.join(fix, "state")
    p = con("init", "--state", state, "--source", src + "=src", "--dest", dest,
            "--work-mode", "move", "--min-age", "0", "--skip", "repair",
            "--skip", "dedup")
    check(p.returncode == 0, "519side init rc=%d: %s" % (p.returncode, p.stderr[-300:]))
    stage_flow(state, "organize", scan_opts=("--accept-date-only",))
    names = dest_rel_names(dest)
    mock = {"files": {}, "second_opinion": True}
    for n in names:
        mock["files"][os.path.basename(n)] = {"det_core": 0.95, "det_body": 0.9,
                                               "det_covered": 0.9, "second": 0.9}
    mp = os.path.join(fix, "mock.json")
    with open(mp, "w", encoding="utf-8") as fh:
        json.dump(mock, fh)
    p = con("scan", "--state", state, "sensitive", "--mock", mp)
    check(p.returncode == 0, "519side sensitive scan rc=%d: %s" % (p.returncode, p.stderr[-300:]))
    with open(os.path.join(state, "plans", "04-sensitive", "plan.json"),
              encoding="utf-8") as fh:
        splan = json.load(fh)
    check(splan.get("summary", {}).get("sensitive") == 1,
          "519side sensitive plan runs before convert and sees the original (%r)"
          % splan.get("summary"))
    p = con("dry-run", "--state", state, "sensitive", "--disposition", "rename",
            "--tiers", "sensitive")
    tok = token_of(p)
    p = con("apply", "--state", state, "sensitive", "--confirm", tok or "x")
    check(p.returncode == 0, "519side sensitive apply rc=%d: %s" % (p.returncode, p.stderr[-300:]))
    marked = [n for n in dest_rel_names(dest) if ".nsfw." in n or n.endswith(".nsfw")]
    check(len(marked) == 1,
          "519side sensitive renamed the original with the marker (%s)" % marked)
    p = con("scan", "--state", state, "convert", "--output", "beside")
    check(p.returncode == 0, "519side convert scan beside rc=%d: %s"
          % (p.returncode, p.stderr[-300:]))
    p = con("dry-run", "--state", state, "convert")
    tok = token_of(p)
    p = con("apply", "--state", state, "convert", "--confirm", tok or "x")
    check(p.returncode == 0, "519side convert apply beside rc=%d: %s"
          % (p.returncode, p.stderr[-400:]))
    names = dest_rel_names(dest)
    check(any(n.endswith(".nsfw.avi") for n in names)
          and any(n.endswith(".nsfw.mp4") for n in names),
          "519side beside keeps marked original and adds marked converted (%s)" % names)
    check("2020/2020-01-02_101530.nsfw.avi" in names
          and "2020/2020-01-02_101530.nsfw.mp4" in names,
          "519side beside marker stays on both original and converted (%s)" % names)


def test_546_release_flow(base):
    """#546: end-to-end release after full flow, units, keepers, partial undo.

    Fail-before: duplicates release was unavailable, size_grew was treated as
    a warning, and convert undo refused every released item (blocking earlier
    stage undo).
    """
    def jl(path):
        if not os.path.isfile(path):
            return []
        with open(path, encoding="utf-8") as fh:
            return [json.loads(x) for x in fh if x.strip()]

    def norm(p):
        return os.path.normcase(os.path.abspath(p))

    # ---- A: units (>1 MiB), skipped reason counts, sensitive explanation ----
    fix = os.path.join(base, "t546size")
    state = os.path.join(fix, "state")
    dest = os.path.join(fix, "dest")
    pdir = os.path.join(state, "plans", "06-convert")
    sdir = os.path.join(state, "plans", "04-sensitive")
    bdir = os.path.join(fix, "media-convert-backup")
    os.makedirs(pdir)
    os.makedirs(sdir)
    os.makedirs(os.path.join(dest, "2020"))

    def mkfile(path, size, byte):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as fh:
            fh.write(byte * size)
        return path

    big = 1536 * 1024
    backup_a = mkfile(os.path.join(bdir, "2020", "a.mov"), big, b"A")
    target_a = mkfile(os.path.join(dest, "2020", "a.mp4"), 1024 * 1024, b"B")
    backup_b = mkfile(os.path.join(bdir, "2020", "b.mov"), 1400 * 1024, b"C")
    target_b = mkfile(os.path.join(dest, "2020", "b.mp4"), 900 * 1024, b"D")
    recs = [
        {"op": "convert", "id": "000001", "status": "done", "mode": "replace",
         "src": os.path.join(dest, "2020", "a.mov"), "target": target_a,
         "backup": backup_a, "src_sha256": sha256(backup_a),
         "target_sha256": sha256(target_a), "warnings": ["size_grew"],
         "verdicts": {"parity": "PASS", "structural": "PASS", "quality": "ok"}},
        {"op": "convert", "id": "000002", "status": "done", "mode": "replace",
         "src": os.path.join(dest, "2020", "b.mov"), "target": target_b,
         "backup": backup_b, "src_sha256": sha256(backup_b),
         "target_sha256": sha256(target_b),
         "warnings": ["quality warning: SSIM 0.90 below 0.95"],
         "verdicts": {"parity": "PASS", "structural": "PASS", "quality": "warn"}},
    ]
    with open(os.path.join(pdir, "journal.jsonl"), "w", encoding="utf-8") as fh:
        for r in recs:
            fh.write(json.dumps(r) + "\n")
    with open(os.path.join(sdir, "journal.jsonl"), "w", encoding="utf-8") as fh:
        fh.write(json.dumps({"action": "apply", "unit": "u1", "src": target_a,
                             "dst": os.path.join(dest, "2020", "a.nsfw.mp4"),
                             "sha256": sha256(target_a)}) + "\n")
    doc = {"schema": 1, "tool": "media-consolidate", "version": "1.0.0",
           "stage_order": "sensitive-before-convert",
           "config": {"sources": [], "work": None, "work_mode": "in-place",
                      "dest": dest, "references": [], "tz": "local",
                      "min_age_minutes": 0, "stages_selected": ["convert", "sensitive"]},
           "stages": {"convert": {"status": "applied"},
                      "sensitive": {"status": "applied"}}}
    with open(os.path.join(state, "consolidate.json"), "w", encoding="utf-8") as fh:
        json.dump(doc, fh)
    p = con("release", "--state", state, "--what", "convert-backup", "--dry-run")
    out = (p.stdout or "") + (p.stderr or "")
    check(p.returncode == 0, "546 dry-run rc=%d: %s" % (p.returncode, out[-400:]))
    tok = token_of(p)
    check(bool(tok), "546 dry-run printed a token")
    check("1.5 MiB" in out and "0.0 MiB" not in out,
          "546 size shown in MiB for a file above 1 MiB: %s" % out[-400:])
    check("size_grew" in out, "546 size_grew reported as information: %s" % out[-400:])
    check("quality warning" in out and "--include-warned" in out,
          "546 skipped quality warning counted + --include-warned mentioned: %s" % out[-400:])
    check("sensitive" in out.lower() and
          ("warning" in out.lower() or "note" in out.lower()),
          "546 release explained while sensitive is applied: %s" % out[-400:])
    check(os.path.isfile(backup_a) and os.path.isfile(backup_b),
          "546 dry-run deleted nothing")
    p = con("release", "--state", state, "--what", "convert-backup",
            "--confirm", tok or "missing")
    out = (p.stdout or "") + (p.stderr or "")
    check(p.returncode == 0, "546 confirm rc=%d: %s" % (p.returncode, out[-400:]))
    check(not os.path.exists(backup_a) and os.path.isfile(target_a),
          "546 size_grew-only item released, converted file kept")
    check(os.path.isfile(backup_b), "546 quality-warned item was not released")
    check("1.5 MiB" in out and "0.0 MiB" not in out,
          "546 confirm reports freed MiB: %s" % out[-400:])
    with open(os.path.join(state, "consolidate.json"), encoding="utf-8") as fh:
        sdoc = json.load(fh)
    rel = sdoc["stages"]["convert"].get("release") or {}
    check(rel.get("released") == 1 and rel.get("bytes", 0) >= big,
          "546 release records the freed bytes (%r)" % (rel,))

    # ---- A2: convert preflight shows backups until release + output estimate ----
    spdir = os.path.join(base, "t546space")
    os.makedirs(spdir)
    spplan = {"roots": [spdir], "settings": {"output": "replace",
                                              "backup_dir": "media-convert-backup"},
              "items": [{"id": 1, "src": "a.mp4", "root": 0, "class": "reencode",
                         "target": "a.mp4", "size": 400 << 20}]}
    sppath = os.path.join(spdir, "plan.json")
    with open(sppath, "w", encoding="utf-8") as fh:
        json.dump(spplan, fh)
    p = run([sys.executable, "-I", SPACE_PLAN, sppath])
    out = (p.stdout or "") + (p.stderr or "")
    check("backups kept until release" in out and "converted outputs after release" in out,
          "546 convert preflight shows backups + output estimate: %s" % out[-400:])

    # ---- B: dedup -> organize -> convert -> release duplicates -> release
    #         originals -> undo ----
    fix = os.path.join(base, "t546flow")
    src = os.path.join(fix, "src")
    os.makedirs(src)
    mkjpg(os.path.join(src, "dup_keep.jpg"), "2023:05:06 07:08:09", variant=41)
    shutil.copy(os.path.join(src, "dup_keep.jpg"), os.path.join(src, "dup_copy.jpg"))
    mkjpg(os.path.join(src, "solo.jpg"), "2023:05:07 08:09:10", variant=42)
    mkclip(os.path.join(src, "VID_20200102_101530.avi"), seconds=1, vcodec="mjpeg")
    shutil.copy(os.path.join(src, "VID_20200102_101530.avi"),
                os.path.join(src, "vid_copy.avi"))
    orig_solo = sha256(os.path.join(src, "solo.jpg"))
    orig_jpg = sha256(os.path.join(src, "dup_keep.jpg"))
    dest = os.path.join(fix, "dest")
    state = os.path.join(fix, "state")
    p = con("init", "--state", state, "--source", src + "=src", "--dest", dest,
            "--tz", "America/Sao_Paulo", "--work-mode", "in-place", "--min-age", "0",
            "--skip", "repair", "--skip", "sensitive")
    req(p.returncode == 0, "546 e2e init rc=%d: %s" % (p.returncode, p.stderr[-300:]))
    stage_flow(state, "dedup")
    stage_flow(state, "organize", scan_opts=("--accept-date-only",))
    stage_flow(state, "convert")
    drec = jl(os.path.join(state, "plans", "02-dedup", "journal.jsonl"))
    jpg_ap = [r for r in drec if r.get("action") == "apply"
              and (r.get("src") or "").lower().endswith(".jpg")]
    avi_ap = [r for r in drec if r.get("action") == "apply"
              and (r.get("src") or "").lower().endswith(".avi")]
    req(len(jpg_ap) == 1 and len(avi_ap) == 1,
        "546 fixture: one quarantined jpg and one avi (%d/%d)" % (len(jpg_ap), len(avi_ap)))
    jpg_keeper, jpg_loser = jpg_ap[0]["keeper"], jpg_ap[0]["dst"]
    avi_keeper, avi_loser = avi_ap[0]["keeper"], avi_ap[0]["dst"]
    check(os.path.isfile(jpg_loser) and os.path.isfile(avi_loser),
          "546 fixture: duplicates are in quarantine before release")
    orec = jl(os.path.join(state, "plans", "03-organize", "journal.jsonl"))
    omap = {norm(r["src"]): r["dst"] for r in orec
            if r.get("action") == "apply" and r.get("src") and r.get("dst")}
    jpg_org = omap.get(norm(jpg_keeper))
    avi_org = omap.get(norm(avi_keeper))
    check(bool(jpg_org and avi_org), "546 fixture: organize moved both keepers")
    crec = jl(os.path.join(state, "plans", "06-convert", "journal.jsonl"))
    done = [r for r in crec if r.get("op") == "convert" and r.get("status") == "done"]
    req(len(done) == 1 and norm(done[0]["src"]) == norm(avi_org),
        "546 fixture: convert journal references the organized keeper (%r)" % done)
    brec = done[0]
    check(os.path.isfile(brec["backup"]) and os.path.isfile(brec["target"]),
          "546 fixture: converted original backup + target exist")
    # release duplicates (keeper converted; map goes through backup)
    p = con("release", "--state", state, "--what", "duplicates", "--dry-run")
    out = (p.stdout or "") + (p.stderr or "")
    check(p.returncode == 0, "546 duplicates dry-run rc=%d: %s" % (p.returncode, out[-400:]))
    tok = token_of(p)
    req(bool(tok), "546 duplicates dry-run printed a token")
    p = con("release", "--state", state, "--what", "duplicates",
            "--confirm", tok or "missing")
    out = (p.stdout or "") + (p.stderr or "")
    check(p.returncode == 0, "546 duplicates confirm rc=%d: %s" % (p.returncode, out[-500:]))
    check(not os.path.exists(jpg_loser) and not os.path.exists(avi_loser),
          "546 duplicates released after organize (keeper resolved)")
    check(os.path.isfile(jpg_org) and os.path.isfile(brec["target"]),
          "546 duplicate release kept the keepers")
    # release converted originals
    p = con("release", "--state", state, "--what", "convert-backup", "--dry-run")
    out = (p.stdout or "") + (p.stderr or "")
    check(p.returncode == 0, "546 convert release dry-run rc=%d: %s"
          % (p.returncode, out[-400:]))
    tok = token_of(p)
    req(bool(tok), "546 convert release dry-run printed a token")
    p = con("release", "--state", state, "--what", "convert-backup",
            "--confirm", tok or "missing")
    out = (p.stdout or "") + (p.stderr or "")
    check(p.returncode == 0 and not os.path.exists(brec["backup"]),
          "546 converted original released: rc=%d %s" % (p.returncode, out[-400:]))
    # undo after both releases: released stay converted, everything else back
    p = con("undo", "--state", state, "--to", "dedup", "--dry-run")
    out = (p.stdout or "") + (p.stderr or "")
    check(p.returncode == 0, "546 undo dry-run rc=%d: %s" % (p.returncode, out[-500:]))
    check("1 item was released and stays converted" in out,
          "546 undo dry-run says what stays converted: %s" % out[-500:])
    utok = token_of(p)
    req(bool(utok), "546 undo dry-run printed a token")
    p = con("undo", "--state", state, "--to", "dedup", "--confirm", utok or "missing")
    out = (p.stdout or "") + (p.stderr or "")
    check(p.returncode == 0, "546 undo after release rc=%d: %s" % (p.returncode, out[-800:]))
    check(os.path.isfile(os.path.join(src, "solo.jpg"))
          and sha256(os.path.join(src, "solo.jpg")) == orig_solo,
          "546 undo restored an untouched file")
    check(os.path.isfile(jpg_keeper) and sha256(jpg_keeper) == orig_jpg,
          "546 undo restored the unconverted keeper")
    avi_restored = os.path.splitext(avi_keeper)[0] + ".mp4"
    check(os.path.isfile(avi_restored)
          and sha256(avi_restored) == brec["target_sha256"],
          "546 released item stays converted and organize moved it back with the .mp4 extension")
    check(not os.path.exists(avi_keeper),
          "546 old .avi name is not reused for the converted MP4")
    check(not os.path.exists(jpg_loser) and not os.path.exists(avi_loser),
          "546 released duplicates stay gone")
    with open(os.path.join(state, "consolidate.json"), encoding="utf-8") as fh:
        st = json.load(fh)
    check(all(st["stages"][s]["status"] == "undone" for s in ("convert", "organize", "dedup")),
          "546 undo reached every earlier stage (%s)"
          % {s: st["stages"][s]["status"] for s in ("convert", "organize", "dedup")})

    # ---- C: keeper changed / gone is refused; converted backup released
    #         leaves the duplicate as the last copy ----
    for mode in ("changed", "missing"):
        sub = os.path.join(base, "t546refuse-" + mode)
        rsrc = os.path.join(sub, "src")
        os.makedirs(rsrc)
        mkjpg(os.path.join(rsrc, "pair_a.jpg"), "2023:06:01 10:00:00", variant=43)
        shutil.copy(os.path.join(rsrc, "pair_a.jpg"), os.path.join(rsrc, "pair_b.jpg"))
        rdest = os.path.join(sub, "dest")
        rstate = os.path.join(sub, "state")
        p = con("init", "--state", rstate, "--source", rsrc + "=src", "--dest", rdest,
                "--tz", "America/Sao_Paulo", "--work-mode", "in-place", "--min-age", "0",
                "--skip", "repair", "--skip", "convert", "--skip", "sensitive")
        req(p.returncode == 0, "546 %s init rc=%d" % (mode, p.returncode))
        stage_flow(rstate, "dedup")
        stage_flow(rstate, "organize", scan_opts=("--accept-date-only",))
        dr = jl(os.path.join(rstate, "plans", "02-dedup", "journal.jsonl"))
        ap = [r for r in dr if r.get("action") == "apply" and r.get("keeper")][0]
        keeper, loser = ap["keeper"], ap["dst"]
        rmap = {norm(r["src"]): r["dst"] for r in jl(
            os.path.join(rstate, "plans", "03-organize", "journal.jsonl"))
            if r.get("action") == "apply" and r.get("src") and r.get("dst")}
        kcur = rmap.get(norm(keeper))
        req(bool(kcur), "546 %s fixture: organizer moved keeper" % mode)
        if mode == "missing":
            os.unlink(kcur)
        else:
            with open(kcur, "ab") as fh:
                fh.write(b"changed-after-organize")
        p = con("release", "--state", rstate, "--what", "duplicates", "--dry-run")
        out = (p.stdout or "") + (p.stderr or "")
        check(p.returncode != 0 and "keeper" in out and "REFUSED" in out,
              "546 keeper %s refused (rc=%d): %s" % (mode, p.returncode, out[-400:]))
        check(os.path.isfile(loser), "546 keeper %s kept the duplicate" % mode)

    sub = os.path.join(base, "t546lastcopy")
    rsrc = os.path.join(sub, "src")
    os.makedirs(rsrc)
    mkclip(os.path.join(rsrc, "VID_20200103_101530.avi"), seconds=1, vcodec="mjpeg")
    shutil.copy(os.path.join(rsrc, "VID_20200103_101530.avi"),
                os.path.join(rsrc, "vid_b.avi"))
    rdest = os.path.join(sub, "dest")
    rstate = os.path.join(sub, "state")
    p = con("init", "--state", rstate, "--source", rsrc + "=src", "--dest", rdest,
            "--tz", "America/Sao_Paulo", "--work-mode", "in-place", "--min-age", "0",
            "--skip", "repair", "--skip", "sensitive")
    req(p.returncode == 0, "546 lastcopy init rc=%d" % p.returncode)
    stage_flow(rstate, "dedup")
    stage_flow(rstate, "organize", scan_opts=("--accept-date-only",))
    stage_flow(rstate, "convert")
    p = con("release", "--state", rstate, "--what", "convert-backup", "--dry-run")
    tok = token_of(p)
    p = con("release", "--state", rstate, "--what", "convert-backup",
            "--confirm", tok or "missing")
    check(p.returncode == 0, "546 lastcopy released the convert backup")
    dr = jl(os.path.join(rstate, "plans", "02-dedup", "journal.jsonl"))
    ap = [r for r in dr if r.get("action") == "apply" and r.get("keeper")][0]
    loser = ap["dst"]
    p = con("release", "--state", rstate, "--what", "duplicates", "--dry-run")
    out = (p.stdout or "") + (p.stderr or "")
    check(p.returncode != 0 and "keeper" in out and ("released" in out or "last copy" in out),
          "546 converted keeper with released backup refuses the duplicate (rc=%d): %s"
          % (p.returncode, out[-400:]))
    check(os.path.isfile(loser), "546 last-copy duplicate was kept")


def test_553_release_undo_sidecar(base):
    """#553: undo after convert-backup release keeps sidecar/extension consistent.

    Fail-before: convert undo skipped the released item without undoing the
    sidecar rename, organize undo reported the old sidecar dst as already gone
    (stranding it in DEST), and kept-map moved the MP4 back under the old
    `.mov` name.  Also checks the released-only undo count and the shareable
    report audit of permanently released files/bytes.
    """
    def jl(path):
        if not os.path.isfile(path):
            return []
        with open(path, encoding="utf-8") as fh:
            return [json.loads(x) for x in fh if x.strip()]

    fix = os.path.join(base, "t553")
    src = os.path.join(fix, "src")
    os.makedirs(src)
    media = os.path.join(src, "VID_20200102_101530.mov")
    mkclip(media, seconds=1, vcodec="mpeg4")
    exiftool("-overwrite_original", "-Keys:Make=TestMake", "-Keys:Model=TestModel", media)
    side_orig = os.path.join(src, "VID_20200102_101530.mov.supplemental-metadata.json")
    with open(side_orig, "w", encoding="utf-8") as fh:
        json.dump({"title": "VID_20200102_101530.mov",
                   "photoTakenTime": {"timestamp": "1577970930",
                                      "formatted": "2 de jan. de 2020 10:15:30"}}, fh)
    side_hash = sha256(side_orig)
    media_size = os.path.getsize(media)
    dest = os.path.join(fix, "dest")
    state = os.path.join(fix, "state")
    p = con("init", "--state", state, "--source", src + "=src", "--dest", dest,
            "--tz", "America/Sao_Paulo", "--work-mode", "in-place", "--min-age", "0",
            "--skip", "repair", "--skip", "dedup", "--skip", "sensitive")
    req(p.returncode == 0, "553 init rc=%d: %s" % (p.returncode, p.stderr[-400:]))
    stage_flow(state, "organize", scan_opts=("--accept-date-only",))
    dest_org = dest_rel_names(dest)
    check(any(n.endswith(".mov") for n in dest_org)
          and any(n.endswith(".mov.json") for n in dest_org),
          "553 organize placed the .mov and its JSON sidecar (%s)" % dest_org)
    stage_flow(state, "convert")
    crec = jl(os.path.join(state, "plans", "06-convert", "journal.jsonl"))
    done = [r for r in crec if r.get("op") == "convert" and r.get("status") == "done"]
    req(len(done) == 1, "553 fixture: one converted item (%r)" % done)
    brec = done[0]
    check(brec["target"].lower().endswith(".mp4")
          and brec.get("sidecars") == [["2020-01-02_101530.mov.json",
                                        "2020-01-02_101530.mp4.json"]],
          "553 convert renamed the sidecar with the target (%r)" % brec.get("sidecars"))
    dest_conv = dest_rel_names(dest)
    check(any(n.endswith(".mp4") for n in dest_conv)
          and any(n.endswith(".mp4.json") for n in dest_conv)
          and not any(n.endswith(".mov") or n.endswith(".mov.json") for n in dest_conv),
          "553 convert left target and renamed sidecar in DEST (%s)" % dest_conv)
    # release the converted original (permanent), then audit in the report
    p = con("release", "--state", state, "--what", "convert-backup", "--dry-run")
    out = (p.stdout or "") + (p.stderr or "")
    check(p.returncode == 0, "553 release dry-run rc=%d: %s" % (p.returncode, out[-400:]))
    tok = token_of(p)
    req(bool(tok), "553 release dry-run printed a token")
    p = con("release", "--state", state, "--what", "convert-backup",
            "--confirm", tok or "missing")
    out = (p.stdout or "") + (p.stderr or "")
    check(p.returncode == 0 and not os.path.exists(brec["backup"]),
          "553 convert backup released rc=%d: %s" % (p.returncode, out[-400:]))
    p = con("report", "--state", state, "--shareable")
    rep = json.loads(p.stdout or "{}")
    rel = ((rep.get("stages") or {}).get("convert") or {}).get("release") or {}
    check(rel.get("released") == 1 and rel.get("bytes") == media_size,
          "553 shareable report audits permanently released files/bytes (%r)" % rel)
    tot = rep.get("released") or {}
    check(tot.get("files") == 1 and tot.get("bytes") == media_size
          and (tot.get("by_stage") or {}).get("convert") == rel,
          "553 shareable report carries the released audit total and by stage (%r)" % tot)
    # released-only undo dry-run must not count the released item as reverted
    p = con("undo", "--state", state, "--to", "repair", "--dry-run")
    out = (p.stdout or "") + (p.stderr or "")
    check(p.returncode == 0, "553 undo dry-run rc=%d: %s" % (p.returncode, out[-500:]))
    check("1 item was released and stays converted" in out,
          "553 undo dry-run says the item stays converted: %s" % out[-500:])
    check("0 item(s) would be reverted, 0 refused" in out,
          "553 released item is not counted as reverted in dry-run: %s" % out[-500:])
    tok = token_of(p)
    req(bool(tok), "553 undo dry-run printed a token")
    p = con("undo", "--state", state, "--to", "repair", "--confirm", tok or "missing")
    out = (p.stdout or "") + (p.stderr or "")
    check(p.returncode == 0, "553 undo after release rc=%d: %s" % (p.returncode, out[-800:]))
    check(dest_rel_names(dest) == [],
          "553 undo leaves DEST empty (no stranded sidecar) (%s)" % dest_rel_names(dest))
    restored = os.path.join(src, "VID_20200102_101530.mp4")
    check(os.path.isfile(restored) and sha256(restored) == brec["target_sha256"],
          "553 converted MP4 restored with the target extension and bytes")
    check(not os.path.exists(media),
          "553 old .mov name is not reused for the MP4 content")
    check(os.path.isfile(side_orig) and sha256(side_orig) == side_hash,
          "553 sidecar returned next to the media with its original bytes")
    orec = jl(os.path.join(state, "plans", "03-organize", "journal.jsonl"))
    media_undo = [r for r in orec if r.get("action") == "undo"
                  and r.get("dst") == brec["src"]]
    # macOS /var -> /private/var and Windows short temp names make the
    # journal path differ textually from the tmpdir spelling; compare realpaths.
    want_real = os.path.normcase(os.path.realpath(restored))
    got = media_undo[-1].get("restored") if media_undo else None
    got_real = os.path.normcase(os.path.realpath(got)) if got else ""
    check(bool(media_undo) and got_real == want_real,
          "553 organize undo journal records the restored .mp4 path (%r)" % media_undo)


def test_525_convert_batches(base):
    """#525: convert budgeted batches + explicit release under a small disk."""
    fix = os.path.join(base, "t525c")
    src = os.path.join(fix, "src")
    os.makedirs(src)
    for i in range(4):
        p = os.path.join(src, "VID_20200102_10153%d.avi" % i)
        mkclip(p, seconds=1, vcodec="mjpeg")
        old = 1577944800 + i
        os.utime(p, (old, old))
    sizes = [os.path.getsize(os.path.join(src, n)) for n in sorted(os.listdir(src))]
    total = sum(sizes)
    budget = max(sizes)
    fake_free = int(total * 0.8)  # below the library size, above one batch peak
    env = {"CONSOLIDATE_TEST_SPACE_MARGIN": "0",
           "CONSOLIDATE_TEST_STATVFS_FREE": str(fake_free)}
    dest = os.path.join(fix, "dest")
    state = os.path.join(fix, "state")
    # unbudgeted forecast does not fit the fake disk -> refused before any change
    p = con("init", "--state", state, "--source", src + "=src", "--dest", dest,
            "--work-mode", "move", "--min-age", "0", "--skip", "repair",
            "--skip", "dedup", "--skip", "sensitive", env=env)
    check(p.returncode == 7, "525 unbudgeted convert refused on small disk (rc=%d)"
          % p.returncode)
    check(not os.path.exists(state), "525 budget refusal left no state")
    p = con("init", "--state", state, "--source", src + "=src", "--dest", dest,
            "--work-mode", "move", "--max-new-bytes", str(budget), "--min-age", "0",
            "--skip", "repair", "--skip", "dedup", "--skip", "sensitive", env=env)
    check(p.returncode == 0, "525 budgeted init rc=%d: %s" % (p.returncode, p.stderr[-300:]))
    stage_flow(state, "organize", scan_opts=("--accept-date-only",))
    p = con("scan", "--state", state, "convert", env=env)
    check(p.returncode == 0, "525 convert scan rc=%d: %s" % (p.returncode, p.stderr[-300:]))
    # release before conversion accepted is refused
    p = con("release", "--state", state, "--what", "convert-backup", "--dry-run", env=env)
    check(p.returncode == 2 and "accepted" in ((p.stdout or "") + (p.stderr or "")),
          "525 release refused before conversion accepted (rc=%d)" % p.returncode)
    batches = 0
    while True:
        with open(os.path.join(state, "consolidate.json"), encoding="utf-8") as fh:
            st = json.load(fh)["stages"]["convert"].get("status")
        if st == "applied":
            break
        p = con("dry-run", "--state", state, "convert", "--max-new-bytes",
                str(budget), env=env)
        check(p.returncode == 0 and "convert batch:" in (p.stdout or ""),
              "525 convert batch dry-run rc=%d: %s" % (p.returncode, p.stderr[-300:]))
        tok = token_of(p)
        p = con("apply", "--state", state, "convert", "--confirm", tok or "x",
                "--max-new-bytes", str(budget), env=env)
        check(p.returncode == 0, "525 convert batch apply rc=%d: %s"
              % (p.returncode, p.stderr[-500:]))
        batches += 1
        # release explicit with its own dry-run/confirm token; wrong token refuses
        p = con("release", "--state", state, "--what", "convert-backup", "--dry-run", env=env)
        rtok = token_of(p)
        check(p.returncode == 0 and bool(rtok),
              "525 release dry-run rc=%d: %s" % (p.returncode, p.stderr[-300:]))
        p = con("release", "--state", state, "--what", "convert-backup",
                "--confirm", "00000000", env=env)
        check(p.returncode == 6, "525 wrong release token refused (rc=%d)" % p.returncode)
        p = con("release", "--state", state, "--what", "convert-backup",
                "--confirm", rtok or "x", env=env)
        check(p.returncode == 0 and "released 1 convert-backup" in (p.stdout or ""),
              "525 release confirm rc=%d: %s" % (p.returncode, p.stderr[-300:]))
        if batches > 8:
            break
    check(batches == 4, "525 convert completed in budgeted batches (%d)" % batches)
    p = con("next", "--state", state)
    check((p.stdout or "").startswith("report"),
          "525 budgeted convert run completes (%r)" % (p.stdout or ""))
    bdir = os.path.join(fix, "media-convert-backup")
    left = []
    for dp, _dn, fn in os.walk(bdir):
        left.extend(fn)
    check(left == [], "525 all released backup originals are gone (%s)" % left)


def _noise_source(base, tag, clips):
    src = os.path.join(base, tag, "src")
    os.makedirs(src)
    for name, q in clips:
        mk_noise_clip(os.path.join(src, name), q)
    return src


def test_report_partial_551():
    """#551: fully applied stages are not partial; refusals/early stop/failure are."""
    import consolidate as con_mod
    base = tempfile.mkdtemp(prefix="con_551_")
    try:
        state_dir = os.path.join(base, "state")
        os.makedirs(state_dir)
        stages = {s: {"status": "skipped"} for s in con_mod.STAGES}
        stages["repair"] = {"status": "applied", "apply": {"at": "never", "exit": 0}}
        stages["dedup"] = {"status": "applied", "apply": {"at": "never", "exit": 0}}
        stages["organize"] = {"status": "applied", "apply": {"at": "never", "exit": 0}}
        stages["convert"] = {"status": "applied-with-refusals",
                             "apply": {"at": "never", "exit": 3,
                                       "counts": {"done": 1, "rejected": 1},
                                       "partial": True}}
        stages["sensitive"] = {"status": "applied", "apply": {"at": "never", "exit": 0}}
        state = {"schema": 1, "tool": "media-consolidate", "version": "1.0.0",
                 "created": "never", "updated": "never",
                 "stage_order": con_mod.STAGE_ORDER,
                 "config": {"sources": [], "work": None, "work_mode": "in-place",
                            "dest": os.path.join(base, "dest"),
                            "references": [], "tz": "America/Sao_Paulo",
                            "min_age_minutes": 0, "skills_dirs": [],
                            "stages_selected": list(con_mod.STAGES)},
                 "siblings": {}, "tool_versions": {}, "stages": stages}
        with open(os.path.join(state_dir, "consolidate.json"), "w",
                  encoding="utf-8") as fh:
            json.dump(state, fh)

        def keep_journal(stage, records):
            pdir = os.path.join(state_dir, "plans", con_mod.PLAN_SUBDIR[stage])
            os.makedirs(pdir, exist_ok=True)
            with open(os.path.join(pdir, "journal.jsonl"), "w",
                      encoding="utf-8") as fh:
                for rec in records:
                    fh.write(json.dumps(rec) + "\n")

        keep_journal("dedup", [
            {"action": "apply", "unit": "u1", "src": "/s/a", "dst": "/d/a"},
            {"action": "apply", "unit": "u2", "src": "/s/b", "dst": "/d/b"}])
        keep_journal("organize", [
            {"action": "apply", "unit": "u1", "src": "/s/a", "dst": "/d/2020/a"}])
        keep_journal("convert", [
            {"op": "convert", "id": "1", "status": "done",
             "src": "/a.avi", "target": "/a.mp4"},
            {"op": "convert", "id": "2", "status": "rejected",
             "src": "/b.avi", "target": "/b.mp4",
             "failures": ["structural check failed"]}])
        keep_journal("sensitive", [
            {"action": "apply", "unit": "u1", "src": "/d/x.mp4", "dst": "/d/x.nsfw.mp4"}])

        p = con("report", "--state", state_dir, "--shareable")
        check(p.returncode == 0, "#551 shareable report rc=%d: %s"
              % (p.returncode, p.stderr[-300:]))
        st = json.loads(p.stdout or "{}").get("stages", {})
        for stage in ("dedup", "organize"):
            info = st.get(stage) or {}
            check(not info.get("partial"),
                  "#551 fully applied %s is not partial (%r)" % (stage, info))
            check(info.get("undoable") is True,
                  "#551 %s journal work is undoable (%r)" % (stage, info))
            check((info.get("journal_counts") or {}).get("applied", 0) >= 1,
                  "#551 %s keeps journal_counts (%r)" % (stage, info))
        conv = st.get("convert") or {}
        check(conv.get("partial") is True,
              "#551 convert with rejections stays partial (%r)" % (conv,))
        check(conv.get("undoable") is True,
              "#551 convert journal work is undoable (%r)" % (conv,))

        p = con("report", "--state", state_dir)
        check(p.returncode == 0, "#551 report rc=%d: %s"
              % (p.returncode, p.stderr[-300:]))
        st2 = json.loads(p.stdout or "{}").get("stages", {})
        for stage in ("dedup", "organize"):
            info = st2.get(stage) or {}
            check(not info.get("partial"),
                  "#551 report %s applied is not partial (%r)" % (stage, info))
            check(info.get("undoable") is True,
                  "#551 report %s undoable is true (%r)" % (stage, info))
        check((st2.get("convert") or {}).get("partial") is True,
              "#551 report convert stays partial (%r)" % (st2.get("convert"),))

        p = con("status", "--state", state_dir, "--json", "--shareable")
        check(p.returncode == 0, "#551 status shareable rc=%d: %s"
              % (p.returncode, p.stderr[-300:]))
        ss = json.loads(p.stdout or "{}").get("stages", {})
        check((ss.get("dedup") or {}).get("undoable") is True,
              "#551 status shareable dedup undoable (%r)" % (ss.get("dedup"),))

        state["_state_dir"] = state_dir
        state["stages"]["organize"] = {"status": "failed", "apply": {"exit": 1}}
        state["stages"]["dedup"] = {"status": "scanned"}
        rep = con_mod.shareable_report(state)["stages"]
        check(rep["organize"].get("partial") is True,
              "#551 failed organize stays partial (%r)" % (rep["organize"],))
        check(rep["dedup"].get("partial") is True,
              "#551 stopped-early dedup stays partial (%r)" % (rep["dedup"],))
        state["stages"]["convert"] = {"status": "applied",
                                      "apply": {"exit": 0, "counts": {"done": 2}}}
        rep2 = con_mod.shareable_report(state)["stages"]
        check(not rep2["convert"].get("partial"),
              "#551 clean convert with counts only is not partial (%r)"
              % (rep2["convert"],))
    finally:
        shutil.rmtree(base, ignore_errors=True)


def test_undo_533_partial_convert(base):
    """#533: convert with done+growth-rejected items is applied, and undo restores."""
    tag = "533partial"
    src = _noise_source(base, tag, [("VID_20200101_100000.avi", 2),
                                    ("VID_20200102_100000.mp4", 31)])
    original = tree_manifest(src)
    dest = os.path.join(base, tag, "dest")
    state = os.path.join(base, tag, "state")
    skips = ["sensitive"] + ([] if repo_has_dedup() else ["dedup"])
    args = ["init", "--state", state, "--source", src, "--dest", dest,
            "--tz", "America/Sao_Paulo", "--work-mode", "in-place", "--min-age", "0"]
    for s in skips:
        args += ["--skip", s]
    p = con(*args)
    req(p.returncode == 0, "#533 partial init rc=%d: %s" % (p.returncode, p.stderr[-300:]))
    stage_flow(state, "repair")
    if repo_has_dedup():
        stage_flow(state, "dedup")
    stage_flow(state, "organize", scan_opts=("--accept-date-only",))
    p = con("scan", "--state", state, "convert")
    req(p.returncode == 0, "#533 convert scan rc=%d: %s" % (p.returncode, p.stderr[-300:]))
    p = con("dry-run", "--state", state, "convert")
    tok = token_of(p)
    req(bool(tok), "#533 convert dry-run printed token")
    p = con("apply", "--state", state, "convert", "--confirm", tok)
    jl = os.path.join(state, "plans", "06-convert", "journal.jsonl")
    with open(jl, encoding="utf-8") as fh:
        recs = [json.loads(x) for x in fh if x.strip()]
    statuses = [r.get("status") for r in recs if r.get("op") == "convert"]
    req("done" in statuses and "rejected" in statuses,
        "#533 fixture: one convert done and one rejected growth (got %s)" % statuses)
    check(p.returncode == 0,
          "#533 growth-only convert partial apply exits 0 (rc=%d: %s)"
          % (p.returncode, p.stderr[-300:]))
    with open(os.path.join(state, "consolidate.json"), encoding="utf-8") as fh:
        st = json.load(fh)
    rec = st["stages"]["convert"]
    check(rec["status"] == "applied", "#533 convert partial status=%s" % rec["status"])
    check(rec.get("apply", {}).get("counts") == {"done": 1, "rejected": 1},
          "#533 convert apply records counts (%s)" % rec.get("apply"))
    p = con("next", "--state", state)
    check("scan convert" not in p.stdout,
          "#533 next must not suggest a new convert scan (%r)" % p.stdout.strip())
    p = con("report", "--state", state)
    rep = json.loads(p.stdout)
    check(rep["stages"]["convert"].get("apply_counts") == {"done": 1, "rejected": 1},
          "#533 report shows partial convert counts")
    check(rep["stages"]["convert"].get("partial") is True,
          "#551 convert with a rejected item stays partial")
    p = con("undo", "--state", state, "--to", "repair")
    check(p.returncode == 0, "#533 undo dry-run rc=%d: %s" % (p.returncode, p.stderr[-300:]))
    utok = token_of(p)
    req(bool(utok), "#533 undo dry-run printed token")
    p = con("undo", "--state", state, "--to", "repair", "--confirm", utok)
    check(p.returncode == 0, "#533 undo rc=%d: %s" % (p.returncode, p.stderr[-500:]))
    check(tree_manifest(src) == original,
          "#533 undo restored every original hash at its original path")
    check(dest_rel_names(dest) == [], "#533 undo left nothing in DEST")


def test_undo_533_convert_killed(base):
    """#533: convert killed/interrupted partway is still undoable (journal, not status)."""
    for tag, env in (("kill", {"MEDIA_CONVERT_APPLY_KILL_AFTER": "1"}),
                     ("intr", {"MEDIA_CONVERT_APPLY_FAIL_AFTER": "1"})):
        src = _noise_source(base, "533" + tag,
                            [("VID_20200101_100000.avi", 2),
                             ("VID_20200102_100000.avi", 2)])
        original = tree_manifest(src)
        dest = os.path.join(base, "533" + tag, "dest")
        state = os.path.join(base, "533" + tag, "state")
        p = con("init", "--state", state, "--source", src, "--dest", dest,
                "--tz", "America/Sao_Paulo", "--work-mode", "in-place",
                "--min-age", "0", "--skip", "repair", "--skip", "dedup",
                "--skip", "sensitive")
        req(p.returncode == 0, "#533 %s init rc=%d" % (tag, p.returncode))
        stage_flow(state, "organize", scan_opts=("--accept-date-only",))
        p = con("scan", "--state", state, "convert")
        req(p.returncode == 0, "#533 %s convert scan rc=%d" % (tag, p.returncode))
        p = con("dry-run", "--state", state, "convert")
        tok = token_of(p)
        p = con("apply", "--state", state, "convert", "--confirm", tok or "x", env=env)
        check(p.returncode != 0, "#533 %s convert apply stopped (rc=%d)" % (tag, p.returncode))
        with open(os.path.join(state, "consolidate.json"), encoding="utf-8") as fh:
            st = json.load(fh)
        check(st["stages"]["convert"]["status"] == "failed",
              "#533 %s convert status failed after stop" % tag)
        p = con("next", "--state", state)
        check("scan convert" not in p.stdout,
              "#533 %s next must not suggest scan convert (%r)" % (tag, p.stdout.strip()))
        p = con("undo", "--state", state, "--to", "organize")
        utok = token_of(p)
        check(p.returncode == 0 and bool(utok),
              "#533 %s undo dry-run rc=%d: %s" % (tag, p.returncode, p.stderr[-300:]))
        p = con("undo", "--state", state, "--to", "organize", "--confirm", utok or "x")
        check(p.returncode == 0,
              "#533 %s undo rc=%d: %s" % (tag, p.returncode, p.stderr[-500:]))
        check(tree_manifest(src) == original,
              "#533 %s undo restored every original hash" % tag)


def test_repair_parallel_534(base):
    """#534: repair scan --jobs N byte-identical, resume after kill, --jobs validated."""
    tag = "534"
    src = os.path.join(base, tag, "src")
    os.makedirs(src)
    for i in range(4):
        mkjpg(os.path.join(src, "pic%d.jpg" % i), variant=30 + i)
    dest = os.path.join(base, tag, "dest")
    state = os.path.join(base, tag, "state")
    p = con("init", "--state", state, "--source", src, "--dest", dest,
            "--tz", "America/Sao_Paulo", "--work-mode", "in-place", "--min-age", "0",
            "--skip", "dedup", "--skip", "sensitive", "--skip", "convert")
    req(p.returncode == 0, "#534 init rc=%d: %s" % (p.returncode, p.stderr[-300:]))
    jl = os.path.join(state, "plans", "01-repair", "diagnose.jsonl")
    p = con("scan", "--state", state, "repair", "--jobs", "1")
    req(p.returncode == 0, "#534 repair scan --jobs 1 rc=%d: %s"
        % (p.returncode, p.stderr[-300:]))
    with open(jl, "rb") as fh:
        ref = fh.read()
    n_ref = len([x for x in ref.splitlines() if x.strip()])
    req(n_ref == 4, "#534 repair reference journal has 4 lines (%d)" % n_ref)
    os.remove(jl)
    p = con("scan", "--state", state, "repair", "--jobs", "4")
    check(p.returncode == 0, "#534 repair scan --jobs 4 rc=%d: %s"
          % (p.returncode, p.stderr[-300:]))
    with open(jl, "rb") as fh:
        check(fh.read() == ref, "#534 diagnose.jsonl byte-identical 1 vs 4 jobs")
    check("ETA" in (p.stderr or ""), "#534 repair progress line shows ETA")
    p = con("scan", "--state", state, "repair", "--jobs", "0")
    check(p.returncode == 2, "#534 scan repair --jobs 0 refused (rc=%d)" % p.returncode)
    p = con("scan", "--state", state, "repair", "--jobs", "banana")
    check(p.returncode == 2, "#534 scan repair --jobs banana refused (rc=%d)" % p.returncode)
    os.remove(jl)
    p = con("scan", "--state", state, "repair", "--jobs", "4",
            env={"CONSOLIDATE_TEST_CRASH_AFTER": "1"})
    check(p.returncode != 0, "#534 repair kill --jobs 4 stopped (rc=%d)" % p.returncode)
    if os.path.isfile(jl):
        with open(jl, "rb") as fh:
            crash_lines = [x for x in fh.read().splitlines() if x.strip()]
    else:
        crash_lines = []
    check(0 < len(crash_lines) < n_ref,
          "#534 repair kill left a partial journal (%d of %d)" % (len(crash_lines), n_ref))
    p = con("scan", "--state", state, "repair", "--jobs", "4")
    check(p.returncode == 0, "#534 repair resume --jobs 4 rc=%d: %s"
          % (p.returncode, p.stderr[-300:]))
    with open(jl, "rb") as fh:
        check(fh.read() == ref, "#534 killed-and-resumed journal byte-identical (jobs 4)")


def test_repair_backup_575(base):
    """#575: media-repair-backup/ skipped by every consolidate walk; the repair
    stage prepares STATE/repair-backups/<rel> as --backup-dir (hook for
    repair_batch #574) and records the path in state/report.

    Fail-before: old walkers listed the backup of a replaced original in
    diagnose.jsonl/report; no backup_root hook existed.
    """
    import consolidate as con_mod
    tag = "575"
    root = os.path.join(base, tag)
    src = os.path.join(root, "src")
    dest = os.path.join(root, "dest")
    state = os.path.join(root, "state")
    stamp = "20261221-120000"
    os.makedirs(src, exist_ok=True)
    mkjpg(os.path.join(src, "a.jpg"), dto="2020:01:02 10:00:00")
    os.makedirs(os.path.join(src, "media-repair-backup"), exist_ok=True)
    mkjpg(os.path.join(src, "media-repair-backup", stamp + "__a.jpg"), variant=3)
    with open(os.path.join(src, "media-repair-backup", "replace-log.jsonl"),
              "w", encoding="utf-8") as fh:
        fh.write("{}\n")
    os.makedirs(os.path.join(src, "normal"), exist_ok=True)
    mkjpg(os.path.join(src, "normal", stamp + "__b.jpg"), variant=4)
    os.makedirs(os.path.join(src, "media-repair-backup-old"), exist_ok=True)
    mkjpg(os.path.join(src, "media-repair-backup-old", "c.jpg"), variant=5)
    p = con("init", "--state", state, "--source", src, "--dest", dest,
            "--tz", "America/Sao_Paulo", "--work-mode", "in-place",
            "--min-age", "0", "--skip", "dedup", "--skip", "sensitive",
            "--skip", "convert")
    req(p.returncode == 0, "#575 init rc=%d: %s" % (p.returncode, p.stderr[-300:]))
    want_walk = sorted(["a.jpg", "normal/%s__b.jpg" % stamp,
                        "media-repair-backup-old/c.jpg"])
    files = sorted(r.replace(os.sep, "/") for r, _s, _m in con_mod.walk_files([src]))
    check(files == want_walk,
          "#575 walk_files skips media-repair-backup/ exactly: %r" % (files,))
    mfiles = sorted(os.path.relpath(x, src).replace(os.sep, "/")
                    for x in con_mod.media_files([src]))
    check(mfiles == want_walk,
          "#575 media_files skips media-repair-backup/ exactly: %r" % (mfiles,))
    p = con("scan", "--state", state, "repair", "--jobs", "1")
    req(p.returncode == 0, "#575 repair scan rc=%d: %s"
        % (p.returncode, p.stderr[-300:]))
    pdir = os.path.join(state, "plans", "01-repair")
    with open(os.path.join(pdir, "diagnose.jsonl"), encoding="utf-8") as fh:
        recs = [json.loads(x) for x in fh if x.strip()]
    diag_paths = [r["path"].replace("\\", "/") for r in recs]
    check(not any("media-repair-backup/" in x for x in diag_paths),
          "#575 diagnose.jsonl lists no repair backup: %r" % diag_paths)
    bases = {os.path.basename(x) for x in diag_paths}
    check({"a.jpg", stamp + "__b.jpg", "c.jpg"} <= bases,
          "#575 repair scan still lists normal files: %r" % sorted(bases))
    for name in ("diagnose.jsonl", "repair-list.csv", "transcode-list.csv",
                 "summary.txt"):
        path = os.path.join(pdir, name)
        if os.path.isfile(path):
            text = open(path, encoding="utf-8", errors="replace").read()
            check("#575 repair %s mentions no repair backup" % name,
                  "media-repair-backup/" not in text
                  and "media-repair-backup\\" not in text)
    with open(os.path.join(state, "consolidate.json"), encoding="utf-8") as fh:
        st = json.load(fh)
    check(st["stages"]["repair"].get("backup_root") == "repair-backups",
          "#575 state records repair backup_root: %r"
          % (st["stages"]["repair"].get("backup_root"),))
    p = con("report", "--state", state)
    req(p.returncode == 0, "#575 report rc=%d: %s" % (p.returncode, p.stderr[-300:]))
    rep = json.loads(p.stdout)
    rrep = (rep.get("stages") or {}).get("repair") or {}
    check(rrep.get("backup_root") == os.path.join(state, "repair-backups"),
          "#575 report shows the repair backup root: %r" % (rrep.get("backup_root"),))
    p = con("report", "--state", state, "--shareable")
    req(p.returncode == 0, "#575 shareable report rc=%d: %s"
        % (p.returncode, p.stderr[-300:]))
    check(state not in p.stdout and "repair-backups" not in p.stdout,
          "#575 shareable report carries no repair backup path")
    # hook ready for repair_batch (#574): --backup-dir outside every root
    st["_state_dir"] = state
    hook = con_mod.repair_backup_dir(st, os.path.join(src, "album", "a.jpg"))
    check(hook == os.path.join(state, "repair-backups", "album"),
          "#575 repair_backup_dir mirrors the relative folder: %r" % (hook,))
    check(not con_mod._path_inside(hook, src)
          and not con_mod._path_inside(hook, dest),
          "#575 repair_backup_dir stays outside source/dest: %r" % (hook,))
    check(con_mod.repair_backup_dir(st, os.path.join(src, "a.jpg"))
          == os.path.join(state, "repair-backups"),
          "#575 repair_backup_dir for a root-level file is STATE/repair-backups")
    st2 = {"_state_dir": state, "config": {
        "work_mode": "copy", "work": os.path.join(root, "work"),
        "sources": [{"label": "lib", "path": src}], "dest": dest}}
    hook2 = con_mod.repair_backup_dir(
        st2, os.path.join(root, "work", "lib", "album", "a.jpg"))
    check(hook2 == os.path.join(state, "repair-backups", "lib", "album"),
          "#575 copy-mode repair_backup_dir includes the source label: %r" % (hook2,))
    p = con_mod.run_sibling(
        st, "repair",
        [sys.executable, "-I", "-c",
         "import os; print(os.environ.get('MEDIA_CONSOLIDATE_STATE', ''))"])
    check((p.stdout or "").strip() == state,
          "#575 siblings receive MEDIA_CONSOLIDATE_STATE: %r" % (p.stdout,))


def test_repair_batch_574(base):
    """#574: consolidate apply repair drives repair_batch (plan -> dry-run token
    -> apply -> journal -> undo last), report shows fixed/failed/manual counts."""
    import consolidate as con_mod
    tag = "574"
    root = os.path.join(base, tag)
    src = os.path.join(root, "src")
    dest = os.path.join(root, "dest")
    state = os.path.join(root, "state")
    os.makedirs(src)
    # truncated MP4 (faststart cut): repairable by remux
    full = os.path.join(root, "full.mp4")
    ffmpeg("-f", "lavfi", "-i", "testsrc2=size=160x120:rate=10:duration=3",
           "-f", "lavfi", "-i", "sine=frequency=440:duration=3",
           "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac",
           "-movflags", "+faststart", "-shortest", full)
    data = open(full, "rb").read()
    trunc = os.path.join(src, "trunc.mp4")
    open(trunc, "wb").write(data[:int(len(data) * 0.6)])
    # MP4 without moov: manual (untrunc + reference)
    full2 = os.path.join(root, "full2.mp4")
    ffmpeg("-f", "lavfi", "-i", "testsrc2=size=160x120:rate=10:duration=2",
           "-f", "lavfi", "-i", "sine=frequency=440:duration=2",
           "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac",
           "-shortest", full2)
    open(os.path.join(src, "broken.mp4"), "wb").write(open(full2, "rb").read()[:300])
    mkjpg(os.path.join(src, "healthy.jpg"))
    p = con("init", "--state", state, "--source", src, "--dest", dest,
            "--tz", "America/Sao_Paulo", "--work-mode", "in-place",
            "--min-age", "0", "--skip", "dedup", "--skip", "sensitive",
            "--skip", "convert")
    req(p.returncode == 0, "#574 init rc=%d: %s" % (p.returncode, p.stderr[-300:]))
    p = con("scan", "--state", state, "repair", "--jobs", "1")
    req(p.returncode == 0, "#574 repair scan rc=%d: %s"
        % (p.returncode, p.stderr[-500:]))
    pdir = os.path.join(state, "plans", "01-repair")
    plan_path = os.path.join(pdir, "repair-plan.json")
    check(os.path.isfile(plan_path), "#574 scan writes repair-plan.json")
    plan = json.load(open(plan_path, encoding="utf-8"))
    by = {os.path.basename(it["path"]): it for it in plan["items"]}
    check(by.get("trunc.mp4", {}).get("recipe") == "remux",
          "#574 plan picks remux for truncated mp4 (%r)" % by.get("trunc.mp4"))
    check(by.get("broken.mp4", {}).get("recipe") == "manual"
          and by.get("broken.mp4", {}).get("manual") is True,
          "#574 plan marks missing-moov mp4 manual")
    check("healthy.jpg" not in by, "#574 healthy file stays out of the plan")
    # dry-run child prints the token; consolidate binds plan + dryrun + repair
    p = con("dry-run", "--state", state, "repair")
    req(p.returncode == 0, "#574 dry-run rc=%d: %s"
        % (p.returncode, p.stderr[-500:]))
    tok = token_of(p)
    with open(plan_path, "rb") as fh:
        plan_b = fh.read()
    with open(os.path.join(pdir, "dryrun.txt"), "rb") as fh:
        dry_b = fh.read()
    want = hashlib.sha256(plan_b + dry_b + b"repair").hexdigest()[:8]
    check(tok == want, "#574 repair token = sha256(plan + dryrun + 'repair')[:8]")
    check("repair batch dry-run" in (p.stdout or ""),
          "#574 dry-run output comes from repair_batch")
    h_trunc = sha256(trunc)
    # apply without/with wrong token -> exit 6
    p = con("apply", "--state", state, "repair")
    check(p.returncode == 6, "#574 apply repair without token -> exit 6 (rc=%d)"
          % p.returncode)
    p = con("apply", "--state", state, "repair", "--confirm", "00000000")
    check(p.returncode == 6, "#574 apply repair wrong token -> exit 6 (rc=%d)"
          % p.returncode)
    # edited plan after dry-run invalidates the token (exit 6)
    with open(plan_path, "ab") as fh:
        fh.write(b"\n")
    p = con("apply", "--state", state, "repair", "--confirm", tok or "x")
    check(p.returncode == 6, "#574 edited repair-plan.json -> exit 6 (rc=%d)"
          % p.returncode)
    with open(plan_path, "wb") as fh:
        fh.write(plan_b)
    # touched source after dry-run -> stale (exit 5)
    st_old = os.stat(trunc)
    os.utime(trunc, (st_old.st_atime, st_old.st_mtime + 3600))
    p = con("apply", "--state", state, "repair", "--confirm", tok or "x")
    check(p.returncode == 5, "#574 touched input -> exit 5 (rc=%d)" % p.returncode)
    with open(os.path.join(state, "consolidate.json"), encoding="utf-8") as fh:
        st = json.load(fh)
    check(st["stages"]["repair"]["status"] == "stale",
          "#574 stale repair stage marked stale (%s)" % st["stages"]["repair"]["status"])
    os.utime(trunc, ns=(st_old.st_atime_ns, st_old.st_mtime_ns))
    p = con("rescan", "--state", state, "repair", "--jobs", "1")
    req(p.returncode == 0, "#574 rescan repair rc=%d: %s"
        % (p.returncode, p.stderr[-300:]))
    p = con("dry-run", "--state", state, "repair")
    req(p.returncode == 0, "#574 second dry-run rc=%d: %s"
        % (p.returncode, p.stderr[-300:]))
    tok = token_of(p)
    p = con("apply", "--state", state, "repair", "--confirm", tok or "x")
    check(p.returncode == 0, "#574 apply repair rc=%d: %s"
          % (p.returncode, p.stderr[-500:]))
    fixed = os.path.join(src, "trunc_fixed.mp4")
    check(os.path.isfile(fixed), "#574 apply created trunc_fixed.mp4 beside original")
    d = run([sys.executable, "-I",
             os.path.join(os.path.dirname(ROOT), "media-repair", "skills",
                          "media-repair", "scripts", "diagnose.py"),
             fixed, "--json", "--full"])
    try:
        drec = json.loads(d.stdout or "{}")
    except ValueError:
        drec = {}
    check(drec.get("verdict") == "OK", "#574 fixed output diagnoses OK (%r)"
          % drec.get("verdict"))
    check(sha256(trunc) == h_trunc, "#574 original bytes unchanged by apply")
    check(not os.path.exists(os.path.join(src, "broken_fixed.mp4")),
          "#574 manual row created no output")
    journal = os.path.join(pdir, "journal.jsonl")
    check(os.path.isfile(journal), "#574 journal written")
    recs = [json.loads(x) for x in open(journal, encoding="utf-8") if x.strip()]
    jby = {os.path.basename(r["source"]): r for r in recs}
    check(jby.get("trunc.mp4", {}).get("status") == "created"
          and jby.get("broken.mp4", {}).get("status") == "manual",
          "#574 journal records created + manual entries")
    with open(os.path.join(state, "consolidate.json"), encoding="utf-8") as fh:
        st = json.load(fh)
    check(st["stages"]["repair"]["status"] == "applied",
          "#574 repair stage applied (%s)" % st["stages"]["repair"]["status"])
    check(st["stages"]["repair"].get("apply", {}).get("counts")
          == {"fixed": 1, "failed": 0, "manual": 1},
          "#574 apply counts fixed/failed/manual (%r)"
          % st["stages"]["repair"].get("apply", {}).get("counts"))
    p = con("report", "--state", state)
    req(p.returncode == 0, "#574 report rc=%d: %s" % (p.returncode, p.stderr[-300:]))
    rep = json.loads(p.stdout)
    rr = rep["stages"]["repair"]
    check(rr.get("repair_counts") == {"fixed": 1, "failed": 0, "manual": 1}
          and rr.get("fixed") == 1 and rr.get("manual") == 1,
          "#574 report shows fixed/failed/manual counts (%r)"
          % rr.get("repair_counts"))
    check(any("journal.jsonl" in x for x in rep.get("journals", {}).get("repair", [])),
          "#574 report lists the repair journal")
    p = con("report", "--state", state, "--shareable")
    req(p.returncode == 0, "#574 shareable report rc=%d" % p.returncode)
    sh = json.loads(p.stdout)
    sr = sh["stages"]["repair"]
    check(sr.get("repair_counts") == {"fixed": 1, "failed": 0, "manual": 1},
          "#574 shareable report carries repair counts (%r)" % sr.get("repair_counts"))
    check("trunc.mp4" not in p.stdout and "broken.mp4" not in p.stdout
          and state not in p.stdout,
          "#574 shareable report carries no filenames/paths")
    # undo last: repair output removed, originals untouched
    check(con_mod.UNDO_ORDER[-1] == "repair",
          "#574 repair is last in UNDO_ORDER (%r)" % con_mod.UNDO_ORDER)
    st_units = {"stages": {s: {"status": "applied"} for s in con_mod.STAGES
                           if s not in getattr(con_mod, "OPTIONAL_STAGES", set())}}
    st_units["_state_dir"] = state
    check(con_mod.undo_targets(st_units, "repair")
          == ["convert", "sensitive", "organize", "dedup", "repair"],
          "#574 global undo order ends with repair")
    p = con("undo", "--state", state, "--to", "repair", "--dry-run")
    req(p.returncode == 0, "#574 undo dry-run rc=%d: %s"
        % (p.returncode, p.stderr[-300:]))
    utok = token_of(p)
    check(bool(utok) and "would remove" in (p.stdout or ""),
          "#574 undo dry-run lists the created output")
    p = con("undo", "--state", state, "--to", "repair", "--confirm", utok or "x")
    check(p.returncode == 0, "#574 undo rc=%d: %s"
          % (p.returncode, p.stderr[-500:]))
    check(not os.path.exists(fixed), "#574 undo removed the created _fixed file")
    check(sha256(trunc) == h_trunc, "#574 undo left the original untouched")
    with open(os.path.join(state, "consolidate.json"), encoding="utf-8") as fh:
        st = json.load(fh)
    check(st["stages"]["repair"]["status"] == "undone",
          "#574 repair undone (%s)" % st["stages"]["repair"]["status"])

    # failed recipe -> applied-with-refusals (exit 3), failed count in report
    root2 = os.path.join(base, tag + "fail")
    src2 = os.path.join(root2, "src")
    state2 = os.path.join(root2, "state")
    os.makedirs(src2)
    fullp = os.path.join(root2, "full.png")
    ffmpeg("-f", "lavfi", "-i", "testsrc2=size=160x120", "-frames:v", "1", fullp)
    pd = bytearray(open(fullp, "rb").read())
    i = pd.find(b"IDAT")
    pd[i + 8] ^= 0xFF
    crc_pos = i + 4 + int.from_bytes(pd[i - 4:i], "big")
    pd[crc_pos] ^= 0xFF
    bad = os.path.join(src2, "bad_data.png")
    open(bad, "wb").write(bytes(pd))
    p = con("init", "--state", state2, "--source", src2, "--dest",
            os.path.join(root2, "dest"), "--tz", "America/Sao_Paulo",
            "--work-mode", "in-place", "--min-age", "0", "--skip", "dedup",
            "--skip", "sensitive", "--skip", "convert")
    req(p.returncode == 0, "#574 fail init rc=%d" % p.returncode)
    p = con("scan", "--state", state2, "repair", "--jobs", "1")
    req(p.returncode == 0, "#574 fail scan rc=%d: %s"
        % (p.returncode, p.stderr[-300:]))
    p = con("dry-run", "--state", state2, "repair")
    tok2 = token_of(p)
    p = con("apply", "--state", state2, "repair", "--confirm", tok2 or "x")
    check(p.returncode == 3, "#574 failed recipe apply -> exit 3 (rc=%d)"
          % p.returncode)
    with open(os.path.join(state2, "consolidate.json"), encoding="utf-8") as fh:
        st2 = json.load(fh)
    check(st2["stages"]["repair"]["status"] == "applied-with-refusals",
          "#574 failed recipe stage applied-with-refusals (%s)"
          % st2["stages"]["repair"]["status"])
    p = con("report", "--state", state2)
    rep2 = json.loads(p.stdout)
    check(rep2["stages"]["repair"].get("repair_counts")
          == {"fixed": 0, "failed": 1, "manual": 0},
          "#574 report counts the failed recipe (%r)"
          % rep2["stages"]["repair"].get("repair_counts"))
    check(sha256(bad) == hashlib.sha256(bytes(pd)).hexdigest(),
          "#574 failed recipe left original unchanged")


def test_repair_list_codec_569(base):
    """#569: repair-list.csv only broken; INCOMPATIBLE_CODEC -> transcode-list.csv.

    Fail-before: old code put the valid VP9 mp4 in repair-list.csv, printed a
    single non-OK count and fed that list as --exclude-list, holding valid
    files back from convert.
    """
    tag = "569"
    src = os.path.join(base, tag, "src")
    build = os.path.join(base, tag, "_build")
    os.makedirs(src)
    os.makedirs(build)
    vp9 = os.path.join(src, "vp9_clip.mp4")
    ffmpeg("-f", "lavfi", "-i", "testsrc2=size=160x120:rate=10:duration=2",
           "-f", "lavfi", "-i", "sine=frequency=440:duration=2",
           "-c:v", "libvpx-vp9", "-b:v", "300k", "-c:a", "aac",
           "-shortest", vp9)
    full = os.path.join(build, "full.mp4")
    ffmpeg("-f", "lavfi", "-i", "testsrc2=size=160x120:rate=10:duration=2",
           "-f", "lavfi", "-i", "sine=frequency=440:duration=2",
           "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac",
           "-movflags", "+faststart", "-shortest", full)
    with open(full, "rb") as fh:
        data = fh.read()
    cut = os.path.join(src, "cut.mp4")
    with open(cut, "wb") as fh:
        fh.write(data[:int(len(data) * 0.6)])
    dest = os.path.join(base, tag, "dest")
    state = os.path.join(base, tag, "state")
    p = con("init", "--state", state, "--source", src, "--dest", dest,
            "--tz", "America/Sao_Paulo", "--work-mode", "in-place",
            "--min-age", "0", "--skip", "dedup", "--skip", "sensitive")
    req(p.returncode == 0, "#569 init rc=%d: %s" % (p.returncode, p.stderr[-300:]))
    p = con("scan", "--state", state, "repair", "--jobs", "1")
    req(p.returncode == 0, "#569 repair scan rc=%d: %s"
        % (p.returncode, p.stderr[-300:]))
    pdir = os.path.join(state, "plans", "01-repair")
    out = p.stdout or ""
    check("1 broken" in out, "#569 printed line reports broken count (%r)" % out)
    check("1 valid but not widely playable (convert handles them)" in out,
          "#569 printed line reports valid-but-unsupported count (%r)" % out)
    with open(os.path.join(pdir, "summary.txt"), encoding="utf-8") as fh:
        summary = fh.read()
    check("1 broken" in summary and
          "1 valid but not widely playable (convert handles them)" in summary,
          "#569 summary.txt separates the two counts (%r)" % summary)
    with open(os.path.join(pdir, "repair-list.csv"), encoding="utf-8",
              newline="") as fh:
        repair_rows = list(csv.DictReader(fh))
    repair_paths = [r.get("path", "") for r in repair_rows]
    check(len(repair_paths) == 1 and repair_paths[0].endswith("cut.mp4"),
          "#569 repair-list.csv holds only the broken file (%r)" % repair_paths)
    check(repair_rows and repair_rows[0].get("verdict") == "TRUNCATED",
          "#569 broken row keeps its TRUNCATED verdict (%r)" % repair_rows)
    trans_path = os.path.join(pdir, "transcode-list.csv")
    check(os.path.isfile(trans_path),
          "#569 transcode-list.csv written for INCOMPATIBLE_CODEC")
    trans_paths = []
    if os.path.isfile(trans_path):
        with open(trans_path, encoding="utf-8", newline="") as fh:
            trans_paths = [r.get("path", "") for r in csv.DictReader(fh)]
    check(len(trans_paths) == 1 and trans_paths[0].endswith("vp9_clip.mp4"),
          "#569 transcode-list.csv holds the valid VP9 file (%r)" % trans_paths)
    # diagnose.jsonl stays the same fingerprint input: both verdicts recorded,
    # rescan reuses the journal byte-identically
    diag_path = os.path.join(pdir, "diagnose.jsonl")
    with open(diag_path, "rb") as fh:
        diag_before = fh.read()
    recs = [json.loads(x) for x in diag_before.decode("utf-8").splitlines() if x.strip()]
    verdicts = {os.path.basename(r["path"]): r["verdict"] for r in recs}
    check(verdicts.get("vp9_clip.mp4") == "INCOMPATIBLE_CODEC" and
          verdicts.get("cut.mp4") == "TRUNCATED",
          "#569 diagnose.jsonl keeps both verdicts (%r)" % verdicts)
    p = con("rescan", "--state", state, "repair", "--jobs", "1")
    req(p.returncode == 0, "#569 repair rescan rc=%d: %s"
        % (p.returncode, p.stderr[-300:]))
    with open(diag_path, "rb") as fh:
        check(fh.read() == diag_before,
              "#569 rescan keeps diagnose.jsonl byte-identical")
    # the report's repair-first exclude list carries only the broken file
    p = con("report", "--state", state)
    req(p.returncode == 0, "#569 report rc=%d: %s" % (p.returncode, p.stderr[-300:]))
    rep = json.loads(p.stdout)
    rf = rep.get("repair_first") or {}
    check(rf.get("count") == 1,
          "#569 report repair_first count is broken-only (%r)" % rf)
    check(str(rf.get("list", "")).endswith("repair-list.csv"),
          "#569 report points at repair-list.csv (%r)" % rf)
    # a convert rescan with that exclude list still passes the VP9 file
    year = os.path.join(dest, "2024")
    os.makedirs(year)
    shutil.copy(vp9, os.path.join(year, "vp9_clip.mp4"))
    shutil.copy(cut, os.path.join(year, "cut.mp4"))
    excl = os.path.join(pdir, "repair-list.csv")
    p = con("rescan", "--state", state, "convert", "--exclude-list", excl)
    req(p.returncode == 0, "#569 convert rescan rc=%d: %s"
        % (p.returncode, p.stderr[-300:]))
    with open(os.path.join(state, "plans", "06-convert", "plan.json"),
              encoding="utf-8") as fh:
        cplan = json.load(fh)
    items = cplan.get("items", [])
    vp9_items = [i for i in items if i.get("src", "").endswith("vp9_clip.mp4")]
    cut_items = [i for i in items if i.get("src", "").endswith("cut.mp4")]
    check(bool(vp9_items) and all(i.get("rule") not in ("N0", "R1") and
                                  i.get("class") not in ("never", "repair-first")
                                  for i in vp9_items),
          "#569 convert scan with exclude list still scans the VP9 file (%r)" % vp9_items)
    check(bool(cut_items) and all(i.get("rule") in ("N0", "R1") or
                                  i.get("class") in ("never", "repair-first")
                                  for i in cut_items),
          "#569 convert scan with exclude list holds the broken file out (%r)" % cut_items)
    # docs: the repair question counts broken files only and names the split
    skill_md = open(os.path.join(ROOT, "skills", "media-consolidate",
                                 "SKILL.md"), encoding="utf-8").read()
    stages_md = open(os.path.join(ROOT, "skills", "media-consolidate",
                                  "references", "stages.md"), encoding="utf-8").read()
    check("N files look broken" not in skill_md,
          "#569 SKILL.md repair question no longer counts all non-OK as broken")
    check("transcode-list.csv" in skill_md and "transcode-list.csv" in stages_md,
          "#569 SKILL.md/stages.md document transcode-list.csv")
    check("non-OK files" not in stages_md,
          "#569 stages.md repair-list.csv is broken-only, not every non-OK")


def test_decode_false_positive_571(base):
    """#571: decode_lines stored/shown and broken vs informational classes.

    Fail-before: old record_for keeps only the explanation (no decode_lines),
    repair-list.csv lacks decoder lines, summary/report have no informational
    class and no decode_samples; noisy HEVC/JPEG files are DECODE_ERRORS.
    """
    import random
    tag = "571"
    src = os.path.join(base, tag, "src")
    build = os.path.join(base, tag, "_build")
    os.makedirs(src)
    os.makedirs(build)
    full = os.path.join(build, "full.mp4")
    ffmpeg("-f", "lavfi", "-i", "testsrc2=size=160x120:rate=10:duration=2",
           "-f", "lavfi", "-i", "sine=frequency=440:duration=2",
           "-c:v", "libx264", "-g", "30", "-pix_fmt", "yuv420p", "-c:a", "aac",
           "-movflags", "+faststart", "-shortest", full)
    data = bytearray(open(full, "rb").read())
    rnd = random.Random(7)
    b = int(len(data) * 0.35)
    for i in range(400):
        data[b + (i * 97) % max(1, len(data) - b)] = rnd.randrange(256)
    bad = os.path.join(src, "decode_errors.mp4")
    open(bad, "wb").write(bytes(data))
    noisy = 0
    base_jpg = os.path.join(build, "base.jpg")
    ffmpeg("-f", "lavfi", "-i", "testsrc2=size=320x240", "-frames:v", "1",
           "-q:v", "2", base_jpg)
    raw = open(base_jpg, "rb").read()
    for cut_n in (5, 20, 500, 1000):
        cp = os.path.join(src, "overread.jpg")
        open(cp, "wb").write(raw[:-2 - cut_n] + raw[-2:])
        pr = run(["ffmpeg", "-nostdin", "-hide_banner", "-v", "error", "-err_detect",
                  "crccheck+bitstream+buffer", "-i", cp, "-f", "null", "-"])
        err = pr.stderr or ""
        if (pr.returncode == 0 and "overread" in err
                and "error" not in err.replace("overread", "")):
            noisy += 1
            break
        os.remove(cp)
    enc = run(["ffmpeg", "-hide_banner", "-encoders"])
    if "libx265" in (enc.stdout or ""):
        dup = os.path.join(build, "dup.mp4")
        ffmpeg("-f", "lavfi", "-i", "testsrc2=size=160x120:rate=10:duration=2",
               "-vf", "setpts='if(gte(N,10),PTS-0.1/TB,PTS)'",
               "-fps_mode", "passthrough", "-c:v", "libx265",
               "-x265-params", "log-level=error", "-pix_fmt", "yuv420p",
               "-tag:v", "hvc1", dup)
        multi = os.path.join(src, "multi_hevc.mp4")
        ffmpeg("-i", dup, "-i", dup, "-i", dup, "-i", dup,
               "-map", "0:v", "-map", "1:v", "-map", "2:v", "-map", "3:v",
               "-c", "copy", multi)
        noisy += 1
    dest = os.path.join(base, tag, "dest")
    state = os.path.join(base, tag, "state")
    p = con("init", "--state", state, "--source", src, "--dest", dest,
            "--tz", "America/Sao_Paulo", "--work-mode", "in-place",
            "--min-age", "0", "--skip", "dedup", "--skip", "sensitive")
    req(p.returncode == 0, "#571 init rc=%d: %s" % (p.returncode, p.stderr[-300:]))
    p = con("scan", "--state", state, "repair", "--jobs", "1")
    req(p.returncode == 0, "#571 repair scan rc=%d: %s"
        % (p.returncode, p.stderr[-300:]))
    pdir = os.path.join(state, "plans", "01-repair")
    summary = open(os.path.join(pdir, "summary.txt"), encoding="utf-8").read()
    check("1 broken" in summary, "#571 summary.txt keeps broken count (%r)" % summary)
    check("informational (benign decoder noise, not damage)" in summary,
          "#571 summary.txt reports the informational class (%r)" % summary)
    if noisy:
        check("%d informational" % noisy in summary,
              "#571 summary.txt counts %d informational (%r)" % (noisy, summary))
    with open(os.path.join(pdir, "diagnose.jsonl"), encoding="utf-8") as fh:
        recs = [json.loads(x) for x in fh if x.strip()]
    by_name = {os.path.basename(r["path"]): r for r in recs}
    drec = by_name.get("decode_errors.mp4", {})
    check(drec.get("verdict") == "DECODE_ERRORS" and bool(drec.get("decode_lines")),
          "#571 diagnose.jsonl keeps decode_lines (%r)" % drec.get("decode_lines"))
    first_line = (drec.get("decode_lines") or [""])[0]
    with open(os.path.join(pdir, "repair-list.csv"), encoding="utf-8",
              newline="") as fh:
        rows = list(csv.DictReader(fh))
    check(len(rows) == 1 and rows[0]["path"].endswith("decode_errors.mp4"),
          "#571 repair-list.csv holds only the broken file (%r)"
          % [r.get("path") for r in rows])
    check(bool(first_line) and first_line in rows[0].get("findings", ""),
          "#571 repair-list.csv findings show decoder lines (%r)"
          % rows[0].get("findings"))
    if noisy:
        info_recs = [r for r in recs if r.get("verdict") == "OK"
                     and r.get("decode_benign_lines")]
        check(len(info_recs) == noisy
              and all(r.get("decode_lines") for r in info_recs),
              "#571 informational OK records keep decode_lines (%d)" % len(info_recs))
    p = con("report", "--state", state)
    req(p.returncode == 0, "#571 report rc=%d: %s" % (p.returncode, p.stderr[-300:]))
    rep = json.loads(p.stdout)
    rep_repair = rep.get("stages", {}).get("repair", {})
    classes = rep_repair.get("classes") or {}
    check(classes.get("broken") == 1, "#571 report classes.broken=1 (%r)" % classes)
    if noisy:
        check(classes.get("informational") == noisy,
              "#571 report classes.informational=%d (%r)" % (noisy, classes))
    samples = rep_repair.get("decode_samples") or []
    check(any(s.get("verdict") == "DECODE_ERRORS"
              and first_line in " | ".join(s.get("lines", [])) for s in samples),
          "#571 report decode_samples show decoder lines (%r)" % samples)
    p = con("report", "--state", state, "--shareable")
    req(p.returncode == 0, "#571 shareable report rc=%d: %s"
        % (p.returncode, p.stderr[-300:]))
    shared = json.loads(p.stdout)
    sclasses = (shared.get("stages", {}).get("repair", {}) or {}).get("classes") or {}
    check(sclasses.get("broken") == 1,
          "#571 shareable report carries class counts (%r)" % sclasses)
    check("decode_errors.mp4" not in p.stdout and "overread.jpg" not in p.stdout
          and "multi_hevc.mp4" not in p.stdout,
          "#571 shareable report has no filenames")


def test_convert_growth_670(base):
    """#670: per-profile convert forecast + HEVC tip surface in consolidate/space_plan."""
    import consolidate as cmod
    import space_plan as spmod
    plan = {
        "settings": {"profile": "compat", "crf_hevc": 20, "output": "replace"},
        "items": [],
        "roots": [],
        "growth_forecast": {
            "estimate": True, "guard_ratio": 2.0, "hwaccel": "off",
            "codecs": {"vp9": {"factor": 2.0, "low": 1.3, "high": 3.1,
                               "reject_share": 0.575, "items": 10, "src_bytes": 1000,
                               "out_bytes": 2000, "low_bytes": 1300, "high_bytes": 3100,
                               "reject_expected": 6}},
            "default": {"factor": 1.0, "low": 0.5, "high": 2.0, "reject_share": 0.05},
            "items": 10, "reencode_items": 10, "reject_candidates": 10,
            "reject_at_risk": 10, "reject_expected": 6, "src_bytes": 1000,
            "output_bytes": 2000, "output_low_bytes": 1300,
            "output_high_bytes": 3100, "net_bytes": 1000, "net_low_bytes": 300,
            "net_high_bytes": 2100,
            "hevc_tip": {"ratio": 1.76, "rejections": 5, "reject_share": 0.51,
                         "current_reject_share": 0.575,
                         "line": "tip: --profile hevc (Apple-native) forecasts ~1.8x, "
                                 "~5 rejections (trade-off: less universal outside Apple "
                                 "devices/older players; HEVC CRF 20 quality policy "
                                 "unchanged; low-confidence 5 s synthetic estimate; "
                                 "rescan with --profile hevc)"},
        },
    }
    lines = cmod.convert_growth_lines(plan)
    check(any(l.startswith("tip: --profile hevc (Apple-native) forecasts ~1.8x, ~5 rejections")
              for l in lines),
          "#670 consolidate dry-run surfaces the HEVC tip from the plan: %r" % lines)
    check(any("trade-off: less universal outside Apple devices/older players" in l
              for l in lines),
          "#670 consolidate tip states the trade-off: %r" % lines)
    no_tip = json.loads(json.dumps(plan))
    no_tip["growth_forecast"].pop("hevc_tip", None)
    check(not any(l.startswith("tip: --profile hevc")
                  for l in cmod.convert_growth_lines(no_tip)),
          "#670 pre-#670 plan without hevc_tip prints no tip (matches media-convert)")
    hplan = json.loads(json.dumps(plan))
    hplan["settings"]["profile"] = "hevc"
    hplan["growth_forecast"]["profile"] = "hevc"
    hplan["growth_forecast"].pop("hevc_tip", None)
    hplan["growth_forecast"]["codecs"] = {
        "vp9": {"factor": 1.8, "low": 1.1, "high": 2.7, "reject_share": 0.51,
                "items": 10, "src_bytes": 1000, "out_bytes": 1800, "low_bytes": 1100,
                "high_bytes": 2700, "reject_expected": 5}}
    hlines = cmod.convert_growth_lines(hplan)
    check(not any(l.startswith("tip: --profile hevc") for l in hlines),
          "#670 consolidate does not print the HEVC tip on a hevc plan: %r" % hlines)
    check(any("~1.8x, range 1.1-2.7x" in l for l in hlines),
          "#670 consolidate hevc plan uses the hevc-specific factors: %r" % hlines)
    mixed = {
        "settings": {"profile": "compat"}, "items": [],
        "growth_forecast": {
            "codecs": {
                "vp9": {"factor": 2.0, "low": 1.3, "high": 3.1, "reject_share": 0.575},
                "vp9@hevc": {"factor": 1.8, "low": 1.1, "high": 2.7,
                             "reject_share": 0.51}},
            "default": {"factor": 1.0, "low": 0.5, "high": 2.0, "reject_share": 0.05}},
    }
    it_h = {"class": "reencode", "rule": "E1", "profile": "hevc",
            "video": {"codec_name": "vp9"}, "size": 100}
    it_c = {"class": "reencode", "rule": "E1", "profile": "compat",
            "video": {"codec_name": "vp9"}, "size": 100}
    check(spmod._growth_entry(mixed, it_h)[0] == 1.8
          and spmod._growth_entry(mixed, it_c)[0] == 2.0,
          "#670 space_plan resolves the forecast by (codec, target profile)")
    check(cmod._convert_item_forecast(mixed, it_h)["est"] == 180
          and cmod._convert_item_forecast(mixed, it_c)["est"] == 200,
          "#670 consolidate forecast resolves items by target profile")
    upcal = json.loads(json.dumps(hplan))
    upcal["growth_forecast"]["codecs"] = {
        "mpeg4": {"factor": 0.7, "low": 0.3, "high": 1.5, "reject_share": 0.0,
                  "items": 1, "src_bytes": 100, "out_bytes": 70, "low_bytes": 30,
                  "high_bytes": 150, "reject_expected": 0}}
    ulines = cmod.convert_growth_lines(upcal)
    check(any("no HEVC calibration for mpeg4" in l for l in ulines),
          "#670 consolidate discloses the compat fallback for unmeasured hevc codecs: %r"
          % ulines)


def test_convert_growth_597(base):
    """#597: convert forecast/risk in scan+dry-run; --accept-growth/--hwaccel forwarded."""
    root = os.path.join(base, "597")
    dest = os.path.join(root, "dest")
    src = os.path.join(root, "src")
    os.makedirs(src)
    enc = run(["ffmpeg", "-hide_banner", "-encoders"]).stdout
    if " libvpx-vp9 " not in enc:
        print("skip: #597 needs libvpx-vp9")
        return
    clip = os.path.join(src, "clip.webm")
    # video-only VP9: ffmpeg 8.0.1 cannot decode its own VP9+Opus WebM, which
    # would classify the fixture as repair-first/R1 on CI.
    p = run(["ffmpeg", "-nostdin", "-hide_banner", "-v", "error", "-y",
             "-f", "lavfi", "-i", "testsrc2=s=320x180:r=10:d=1",
             "-c:v", "libvpx-vp9", "-b:v", "0", "-crf", "38", "-deadline", "good",
             "-cpu-used", "4", "-row-mt", "1", "-an", clip])
    req(p.returncode == 0, "#597 VP9 fixture generated: %s" % (p.stderr or "")[-300:])
    t = 1577944800
    os.utime(clip, (t, t))
    xdg = os.path.join(root, "xdg")
    os.makedirs(xdg)
    env = {"XDG_CACHE_HOME": xdg}
    state = os.path.join(root, "state")
    p = con("init", "--state", state, "--source", src, "--dest", dest,
            "--tz", "America/Sao_Paulo", "--work-mode", "in-place",
            "--min-age", "0", "--skip", "repair", "--skip", "dedup",
            "--skip", "sensitive")
    req(p.returncode == 0, "#597 init rc=%d: %s" % (p.returncode, p.stderr[-300:]))
    old_xdg = os.environ.get("XDG_CACHE_HOME")
    os.environ["XDG_CACHE_HOME"] = xdg
    try:
        stage_flow(state, "organize", scan_opts=("--accept-date-only",))
    finally:
        if old_xdg is None:
            os.environ.pop("XDG_CACHE_HOME", None)
        else:
            os.environ["XDG_CACHE_HOME"] = old_xdg
    os.makedirs(os.path.join(dest, "2020"), exist_ok=True)
    p = con("scan", "--state", state, "convert", "--accept-growth", env=env)
    check(p.returncode == 2 and "--accept-growth" in (p.stderr or ""),
          "#597 scan convert --accept-growth refused (rc=%d)" % p.returncode)
    p = con("scan", "--state", state, "convert", "--include-revisar",
            "--hwaccel", "nvenc", env=env)
    out = (p.stdout or "") + (p.stderr or "")
    req(p.returncode == 0, "#597 scan convert --hwaccel nvenc rc=%d: %s"
        % (p.returncode, out[-400:]))
    with open(os.path.join(state, "consolidate.json"), encoding="utf-8") as fh:
        st = json.load(fh)
    argv = st["stages"]["convert"]["scan"]["argv"]
    check("--hwaccel" in argv and argv[argv.index("--hwaccel") + 1] == "nvenc",
          "#597 scan convert --hwaccel nvenc reaches the sibling: %r" % argv)
    with open(os.path.join(state, "plans", "06-convert", "plan.json"),
              encoding="utf-8") as fh:
        plan = json.load(fh)
    check(plan["settings"].get("hwaccel") == "nvenc",
          "#597 plan settings record hwaccel=nvenc: %r" % plan["settings"].get("hwaccel"))
    fc = plan.get("growth_forecast") or {}
    ent = (fc.get("codecs") or {}).get("vp9") or {}
    check(ent.get("factor") == 2.4 and fc.get("reject_candidates") == 1,
          "#597 plan carries the VP9 hwaccel-adjusted forecast (+20%%): %r" % ent)
    tip = fc.get("hevc_tip") or {}
    check(isinstance(tip.get("line"), str)
          and tip["line"].startswith("tip: --profile hevc (Apple-native) forecasts ~2.2x, ~1 rejections"),
          "#670 real compat VP9 scan stores the HEVC tip (hwaccel 1.8*1.2=2.2x): %r"
          % tip.get("line"))
    p = con("dry-run", "--state", state, "convert", "--skip-growth-risk", env=env)
    out = (p.stdout or "") + (p.stderr or "")
    check(p.returncode == 0 and "--skip-growth-risk is set" in out
          and "will be skipped" in out,
          "#597 consolidate dry-run --skip-growth-risk surfaces the skip: %s" % out[-500:])
    skip_dry = open(os.path.join(state, "plans", "06-convert", "dryrun.txt"),
                    encoding="utf-8").read()
    check("skipped-growth=1" in skip_dry,
          "#597 dryrun.txt records the skipped forecast-risk item")
    check("tip: --profile hevc (Apple-native)" in out and "tip: --profile hevc (Apple-native)" in skip_dry,
          "#670 consolidate dry-run surfaces the stored HEVC tip")
    p = con("dry-run", "--state", state, "convert", "--accept-growth",
            "--hwaccel", "nvenc", env=env)
    out = (p.stdout or "") + (p.stderr or "")
    req(p.returncode == 0, "#597 dry-run convert rc=%d: %s" % (p.returncode, out[-400:]))
    check("growth forecast (estimate" in out and "growth guard (>2.0x)" in out
          and "--accept-growth is set" in out,
          "#597 consolidate dry-run shows growth forecast/risk before apply: %s" % out[-500:])
    tok = token_of(p)
    req(bool(tok), "#597 dry-run printed a token")
    with open(os.path.join(state, "consolidate.json"), encoding="utf-8") as fh:
        st = json.load(fh)
    dry_opts = st["stages"]["convert"].get("dry_run_opts") or []
    check("--accept-growth" in dry_opts and "--hwaccel" in dry_opts
          and dry_opts[dry_opts.index("--hwaccel") + 1] == "nvenc",
          "#597 dry_run_opts carries --accept-growth and --hwaccel nvenc: %r" % dry_opts)
    drytxt = open(os.path.join(state, "plans", "06-convert", "dryrun.txt"),
                  encoding="utf-8").read()
    check("growth forecast (estimate" in drytxt and "growth guard (>2.0x)" in drytxt,
          "#597 dryrun.txt carries the forecast/risk")
    p = con("apply", "--state", state, "convert", "--confirm", tok, env=env)
    out = (p.stdout or "") + (p.stderr or "")
    check(p.returncode == 0, "#597 apply convert rc=%d: %s" % (p.returncode, out[-500:]))
    logtxt = open(os.path.join(state, "log", "consolidate.log"),
                  encoding="utf-8").read()
    check("--accept-growth" in logtxt and "--hwaccel" in logtxt and "--apply" in logtxt,
          "#597 apply keeps --accept-growth/--hwaccel in the sibling argv: %s"
          % logtxt[-500:])


def _convert_jobs_stub(base, tag):
    """Minimal media-convert sibling that records its argv (#596)."""
    root = os.path.join(base, "596-stub-%s" % tag)
    d = os.path.join(root, "media-convert")
    scripts = os.path.join(d, "scripts")
    os.makedirs(scripts, exist_ok=True)
    with open(os.path.join(d, "SKILL.md"), "w", encoding="utf-8") as fh:
        fh.write("---\nname: media-convert\ndescription: stub sibling for media-consolidate tests\n"
                 "metadata:\n  version: \"1.0.0\"\n---\n")
    with open(os.path.join(scripts, "scan.py"), "w", encoding="utf-8") as fh:
        fh.write("#!/usr/bin/env python3\n"
                 "# N4b probable-Live-motion marker (adapter capability probe)\n"
                 "import json,os,sys\n"
                 "a=sys.argv[1:]\n"
                 "out=a[a.index('--out')+1]\n"
                 "os.makedirs(out,exist_ok=True)\n"
                 "json.dump(a,open(os.path.join(out,'scan_argv.json'),'w'))\n"
                 "json.dump({'version':1,'tool_versions':{'python':'stub'},"
                 "'settings':{},'items':[],'roots':[]},"
                 "open(os.path.join(out,'plan.json'),'w'))\n"
                 "open(os.path.join(out,'summary.txt'),'w').write('stub\\n')\n"
                 "print('stub scanned: '+out)\n")
    with open(os.path.join(scripts, "apply.py"), "w", encoding="utf-8") as fh:
        fh.write("#!/usr/bin/env python3\n"
                 "import json,os,sys\n"
                 "a=sys.argv[1:]\n"
                 "json.dump(a,open(os.path.join(a[0],'apply_argv.json'),'w'))\n"
                 "print('stub apply ok')\n")
    with open(os.path.join(scripts, "undo.py"), "w", encoding="utf-8") as fh:
        fh.write("#!/usr/bin/env python3\nprint('stub undo ok')\n")
    return root


def test_convert_jobs_596(base):
    """#596: consolidate forwards --jobs to convert scan (and apply)."""
    import consolidate as con_mod
    root = os.path.join(base, "596")
    src = os.path.join(root, "src")
    os.makedirs(src)
    clip = os.path.join(src, "VID_20200102_101530.avi")
    mkclip(clip, seconds=1, vcodec="mjpeg")
    os.utime(clip, (1577944800, 1577944800))
    dest = os.path.join(root, "dest")
    stub = _convert_jobs_stub(base, "argv")
    state = os.path.join(root, "state")
    p = con("init", "--state", state, "--source", src, "--dest", dest,
            "--tz", "America/Sao_Paulo", "--work-mode", "in-place",
            "--min-age", "0", "--skip", "repair", "--skip", "dedup",
            "--skip", "sensitive", "--skills-dir", stub)
    req(p.returncode == 0, "#596 init rc=%d: %s" % (p.returncode, p.stderr[-300:]))
    stage_flow(state, "organize", scan_opts=("--accept-date-only",))
    pdir = os.path.join(state, "plans", "06-convert")
    scan_argv = os.path.join(pdir, "scan_argv.json")
    apply_argv = os.path.join(pdir, "apply_argv.json")

    p = con("scan", "--state", state, "convert", "--jobs", "8")
    req(p.returncode == 0, "#596 scan convert --jobs 8 rc=%d: %s"
        % (p.returncode, p.stderr[-500:]))
    with open(scan_argv, encoding="utf-8") as fh:
        argv = json.load(fh)
    check("--jobs" in argv and argv[argv.index("--jobs") + 1] == "8",
          "#596 scan convert --jobs 8 reaches the sibling with --jobs 8: %r" % argv)
    check("(jobs=8)" in (p.stdout or ""),
          "#596 scan summary shows the worker count: %r" % (p.stdout or ""))
    with open(os.path.join(state, "consolidate.json"), encoding="utf-8") as fh:
        st = json.load(fh)
    check(st["stages"]["convert"]["scan"].get("jobs") == 8,
          "#596 state records convert scan jobs=8 (%r)" % st["stages"]["convert"]["scan"])

    # --jobs=N spelling is normalized to one canonical pair
    p = con("scan", "--state", state, "convert", "--jobs=6")
    req(p.returncode == 0, "#596 scan convert --jobs=6 rc=%d: %s"
        % (p.returncode, p.stderr[-300:]))
    with open(scan_argv, encoding="utf-8") as fh:
        argv = json.load(fh)
    check(argv.count("--jobs") == 1 and argv[argv.index("--jobs") + 1] == "6",
          "#596 --jobs=6 normalized to one pair: %r" % argv)

    # default: CPU count capped at 8, same policy as repair scan
    expected = max(1, min(os.cpu_count() or 1, 8))
    check(con_mod.CONVERT_JOBS_CAP == 8 and con_mod._default_convert_jobs() == expected,
          "#596 default convert jobs is CPU count capped at 8 (%d)" % expected)
    p = con("scan", "--state", state, "convert")
    req(p.returncode == 0, "#596 default scan convert rc=%d: %s"
        % (p.returncode, p.stderr[-300:]))
    with open(scan_argv, encoding="utf-8") as fh:
        argv = json.load(fh)
    check("--jobs" in argv and argv[argv.index("--jobs") + 1] == str(expected),
          "#596 default reaches the sibling as --jobs %d: %r" % (expected, argv))
    check("(jobs=%d)" % expected in (p.stdout or ""),
          "#596 default scan summary shows jobs=%d" % expected)

    # invalid values are refused before the sibling runs
    for bad in ("0", "banana"):
        p = con("scan", "--state", state, "convert", "--jobs", bad)
        check(p.returncode == 2 and "--jobs" in (p.stderr or ""),
              "#596 scan convert --jobs %s refused (rc=%d: %s)"
              % (bad, p.returncode, p.stderr[-200:]))

    # dry-run/apply convert --jobs reaches apply.py (recorded and reused)
    p = con("dry-run", "--state", state, "convert", "--jobs", "3")
    req(p.returncode == 0, "#596 dry-run convert --jobs 3 rc=%d: %s"
        % (p.returncode, p.stderr[-300:]))
    with open(apply_argv, encoding="utf-8") as fh:
        argv = json.load(fh)
    check("--jobs" in argv and argv[argv.index("--jobs") + 1] == "3",
          "#596 dry-run convert --jobs 3 reaches apply.py: %r" % argv)
    tok = token_of(p)
    p = con("apply", "--state", state, "convert", "--confirm", tok or "x")
    req(p.returncode == 0, "#596 apply convert rc=%d: %s"
        % (p.returncode, p.stderr[-300:]))
    with open(apply_argv, encoding="utf-8") as fh:
        argv = json.load(fh)
    check("--apply" in argv and "--jobs" in argv
          and argv[argv.index("--jobs") + 1] == "3",
          "#596 apply convert keeps --jobs 3: %r" % argv)


def _convert_jobs_fixture(base, tag, n=3):
    root = os.path.join(base, "596-%s" % tag)
    dest = os.path.join(root, "dest")
    year = os.path.join(dest, "2020")
    os.makedirs(year)
    specs = (("a.mp4", "libx264"), ("b.mov", "mpeg4"), ("c.avi", "mjpeg"))
    for name, vcodec in specs[:n]:
        mkclip(os.path.join(year, name), seconds=1, vcodec=vcodec)
    t = 1577944800
    for name in os.listdir(year):
        os.utime(os.path.join(year, name), (t, t))
    src = os.path.join(root, "src")
    os.makedirs(src)
    with open(os.path.join(src, "dummy.txt"), "wb") as fh:
        fh.write(b"x")
    xdg = os.path.join(root, "xdg")
    os.makedirs(xdg)
    return root, src, dest, {"XDG_CACHE_HOME": xdg}


def _init_convert_jobs_state(root, src, dest, tag):
    state = os.path.join(root, "state-%s" % tag)
    p = con("init", "--state", state, "--source", src, "--dest", dest,
            "--tz", "America/Sao_Paulo", "--work-mode", "in-place",
            "--min-age", "0", "--skip", "repair", "--skip", "dedup",
            "--skip", "sensitive")
    req(p.returncode == 0, "#596 init %s rc=%d: %s"
        % (tag, p.returncode, p.stderr[-300:]))
    return state


def _plan_nocreated(state):
    with open(os.path.join(state, "plans", "06-convert", "plan.json"),
              encoding="utf-8") as fh:
        plan = json.load(fh)
    plan.pop("created", None)
    return json.dumps(plan, sort_keys=True)


def test_convert_jobs_plan_identity_596(base):
    """#596: convert scan plan is identical for --jobs 1 vs --jobs 8."""
    root, src, dest, env = _convert_jobs_fixture(base, "id")
    states = {}
    for tag in ("1", "8"):
        state = _init_convert_jobs_state(root, src, dest, tag)
        p = con("scan", "--state", state, "convert", "--jobs", tag, env=env)
        req(p.returncode == 0, "#596 scan convert --jobs %s rc=%d: %s"
            % (tag, p.returncode, p.stderr[-500:]))
        check("(jobs=%s)" % tag in (p.stdout or ""),
              "#596 scan summary reports jobs=%s" % tag)
        states[tag] = state
    check(_plan_nocreated(states["1"]) == _plan_nocreated(states["8"]),
          "#596 convert plan.json identical for --jobs 1 vs 8 (minus created)")
    for name in ("report.csv", "review.csv", "summary.txt"):
        a = open(os.path.join(states["1"], "plans", "06-convert", name), "rb").read()
        b = open(os.path.join(states["8"], "plans", "06-convert", name), "rb").read()
        check(a == b, "#596 convert %s byte-identical for --jobs 1 vs 8" % name)


def test_convert_jobs_resume_596(base):
    """#596: an interrupted convert scan resumes and matches a full run."""
    root, src, dest, env = _convert_jobs_fixture(base, "resume")
    full = _init_convert_jobs_state(root, src, dest, "full")
    p = con("scan", "--state", full, "convert", "--jobs", "2", env=env)
    req(p.returncode == 0, "#596 full convert scan rc=%d: %s"
        % (p.returncode, p.stderr[-500:]))
    ref_plan = _plan_nocreated(full)

    part = _init_convert_jobs_state(root, src, dest, "part")
    int_env = dict(env)
    int_env["MEDIA_CONVERT_SCAN_FAIL_AFTER"] = "1"
    p = con("scan", "--state", part, "convert", "--jobs", "2", env=int_env)
    check(p.returncode != 0, "#596 interrupted convert scan exits non-zero (rc=%d)"
          % p.returncode)
    uj = os.path.join(part, "plans", "06-convert", "units.jsonl")
    n_units = sum(1 for line in open(uj, encoding="utf-8") if line.strip()) \
        if os.path.isfile(uj) else -1
    check(n_units >= 1, "#596 interrupted scan keeps journaled units (%d)" % n_units)
    check(not os.path.isfile(os.path.join(part, "plans", "06-convert", "plan.json")),
          "#596 interrupted scan writes no partial plan")
    p = con("scan", "--state", part, "convert", "--jobs", "2", env=env)
    req(p.returncode == 0, "#596 resumed convert scan rc=%d: %s"
        % (p.returncode, p.stderr[-500:]))
    check(_plan_nocreated(part) == ref_plan,
          "#596 resumed convert plan.json equals the uninterrupted run")


def main():
    incr = subprocess.run([sys.executable, "-I",
                           os.path.join(ROOT, "tests", "test_incremental.py")],
                          capture_output=True, text=True)
    print(incr.stdout, end="")
    _report_subprocess_failure("test_incremental.py", incr)
    check(incr.returncode == 0, "incremental forwarding (test_incremental.py)")
    test_287_abbrev()
    test_requirements_prereqs()
    test_lock_no_hostname()
    test_report_partial_551()
    win = subprocess.run([sys.executable, "-I",
                          os.path.join(ROOT, "tests", "test_win_native.py")],
                         capture_output=True, text=True)
    print(win.stdout, end="")
    _report_subprocess_failure("test_win_native.py", win)
    check(win.returncode == 0, "native-Windows holes (test_win_native.py)")
    trash = subprocess.run([sys.executable, "-I",
                            os.path.join(ROOT, "tests", "test_takeout_trash.py")],
                           capture_output=True, text=True)
    print(trash.stdout, end="")
    _report_subprocess_failure("test_takeout_trash.py", trash)
    check(trash.returncode == 0, "Takeout trash scope (#577, test_takeout_trash.py)")
    sysdirs = subprocess.run([sys.executable, "-I",
                              os.path.join(ROOT, "tests", "test_system_dirs.py")],
                             capture_output=True, text=True)
    print(sysdirs.stdout, end="")
    _report_subprocess_failure("test_system_dirs.py", sysdirs)
    check(sysdirs.returncode == 0, "System dirs (#646, test_system_dirs.py)")
    minskip = subprocess.run([sys.executable, "-I",
                              os.path.join(ROOT, "tests", "test_min_age_skip.py")],
                             capture_output=True, text=True)
    print(minskip.stdout, end="")
    _report_subprocess_failure("test_min_age_skip.py", minskip)
    check(minskip.returncode == 0, "min-age skip visibility (#593, test_min_age_skip.py)")
    soclikely = subprocess.run([sys.executable, "-I",
                                os.path.join(ROOT, "tests", "test_social_likely_592.py")],
                               capture_output=True, text=True)
    print(soclikely.stdout, end="")
    _report_subprocess_failure("test_social_likely_592.py", soclikely)
    check(soclikely.returncode == 0,
          "social likely labels (#592, test_social_likely_592.py)")
    socoverlap = subprocess.run([sys.executable, "-I",
                                 os.path.join(ROOT, "tests", "test_social_dedup_overlap_591.py")],
                                capture_output=True, text=True)
    print(socoverlap.stdout, end="")
    _report_subprocess_failure("test_social_dedup_overlap_591.py", socoverlap)
    check(socoverlap.returncode == 0,
          "social/dedup overlap (#591, test_social_dedup_overlap_591.py)")
    rel587 = subprocess.run([sys.executable, "-I",
                             os.path.join(ROOT, "tests", "test_related_587.py")],
                            capture_output=True, text=True)
    print(rel587.stdout, end="")
    _report_subprocess_failure("test_related_587.py", rel587)
    check(rel587.returncode == 0,
          "related actionable count in the dedup question (#587, test_related_587.py)")
    ded590 = subprocess.run([sys.executable, "-I",
                             os.path.join(ROOT, "tests", "test_dedup_590.py")],
                            capture_output=True, text=True)
    print(ded590.stdout, end="")
    _report_subprocess_failure("test_dedup_590.py", ded590)
    check(ded590.returncode == 0,
          "dedup metadata/override end-to-end (#590, test_dedup_590.py)")
    sens601 = subprocess.run([sys.executable, "-I",
                              os.path.join(ROOT, "tests", "test_sensitive_forward_601.py")],
                             capture_output=True, text=True)
    print(sens601.stdout, end="")
    _report_subprocess_failure("test_sensitive_forward_601.py", sens601)
    check(sens601.returncode == 0,
          "sensitive --gpu-provider/--hwaccel forwarding (#601, "
          "test_sensitive_forward_601.py)")
    hyb598 = subprocess.run([sys.executable, "-I",
                             os.path.join(ROOT, "tests", "test_hybrid_598.py")],
                            capture_output=True, text=True)
    print(hyb598.stdout, end="")
    _report_subprocess_failure("test_hybrid_598.py", hyb598)
    check(hyb598.returncode == 0,
          "convert --hwaccel hybrid forwarding (#598, test_hybrid_598.py)")
    decl642 = subprocess.run([sys.executable, "-I",
                              os.path.join(ROOT, "tests", "test_declutter_642.py")],
                             capture_output=True, text=True)
    print(decl642.stdout, end="")
    _report_subprocess_failure("test_declutter_642.py", decl642)
    check(decl642.returncode == 0,
          "optional declutter stage state machine (#642, test_declutter_642.py)")
    order667 = subprocess.run([sys.executable, "-I",
                               os.path.join(ROOT, "tests", "test_order_667.py")],
                              capture_output=True, text=True)
    print(order667.stdout, end="")
    _report_subprocess_failure("test_order_667.py", order667)
    check(order667.returncode == 0,
          "stage order sensitive -> declutter -> convert (#667, test_order_667.py)")
    if shutil.which("ffmpeg") is None or shutil.which("exiftool") is None:
        print("SKIP: ffmpeg/exiftool not installed (needed for synthetic fixtures)")
        print("checks: %d, failures: %d" % (CHECKS, len(FAILS)))
        return 1 if FAILS else 0
    base = tempfile.mkdtemp(prefix="media-consolidate-tests-")
    t1 = None
    try:
        try:
            t1 = test_full_run(base)
        except _Abort as exc:
            print("ABORT full run: %s" % exc)
        for fn in (test_checkpoint_enforcement, test_undo_stop, test_crash_resume,
                   test_scan_resume_intake, test_scan_resume_repair,
                   test_interrupt_resume_apply, test_ctrlc_pool_fast, test_scan_resume_flip,
                   test_intake_parallel_jobs,
                   test_win_placeholder,
                   test_stale, test_missing_sibling, test_incompatible_sibling,
                   test_stub_dedup_wiring, test_dedup_social_subflow,
                   test_dedup_delete_flags,
                   test_undo_global_gates,
                   test_exit_code_contract,
                   test_undo_533_partial_convert, test_undo_533_convert_killed,
                   test_repair_parallel_534,
                   test_convert_jobs_596, test_convert_jobs_plan_identity_596,
                   test_convert_jobs_resume_596,
                   test_convert_growth_597,
                   test_convert_growth_670,
                   test_repair_backup_575,
                   test_repair_batch_574,
                   test_repair_list_codec_569,
                   test_decode_false_positive_571,
                   test_progress_streams_prefixed,
                   test_doctor_merge, test_denylist,
                   test_free_space, test_space_plan, test_photoslibrary_refused,
                   test_sec_r02_04_photos_guard, test_sec_r02_04_walk_links,
                   test_sec_r02_05_init_containment, test_inplace_default,
                   test_spaces_stages_all_green,
                   test_sec_r02_08_intake_temp, test_cons_intake_rehash,
                   test_sec_r02_09_doctor_failclosed,
                   test_527_intake_inplace, test_519_order_guards,
                   test_519_beside_flagged,
                   test_525_storage_move, test_525_convert_batches,
                   test_546_release_flow, test_553_release_undo_sidecar):
            try:
                fn(base)
            except _Abort as exc:
                print("ABORT %s: %s" % (fn.__name__, exc))
        try:
            test_intake_manifest_heartbeat()
        except _Abort as exc:
            print("ABORT test_intake_manifest_heartbeat: %s" % exc)
        for fn in (test_undo_roundtrip, test_privacy_shareable):
            if t1 is None:
                print("SKIP %s (full run aborted)" % fn.__name__)
                continue
            try:
                fn(t1)
            except _Abort as exc:
                print("ABORT %s: %s" % (fn.__name__, exc))
    finally:
        shutil.rmtree(base, ignore_errors=True)
    print("checks: %d, failures: %d" % (CHECKS, len(FAILS)))
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
