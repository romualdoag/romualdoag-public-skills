#!/usr/bin/env python3
"""#574 REPAIR-BATCH-APPLY: synthetic end-to-end tests for repair_batch.py.

Every fixture is generated with ffmpeg in a temp dir; no real media is used.
Run: python3 -I plugins/media-repair/tests/test_repair_batch.py
"""
import hashlib
import json
import os
import random
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPTS = os.path.join(os.path.dirname(HERE), "skills", "media-repair", "scripts")
RB = os.path.join(SCRIPTS, "repair_batch.py")
DIAG = os.path.join(SCRIPTS, "diagnose.py")
FF = ["ffmpeg", "-nostdin", "-hide_banner", "-v", "error", "-y"]
FAILS = []
CHECKS = 0


def check(cond, msg):
    global CHECKS
    CHECKS += 1
    print("%s  %s" % ("ok  " if cond else "FAIL", msg))
    if not cond:
        FAILS.append(msg)


def sh(cmd, env=None):
    e = dict(os.environ)
    if env:
        e.update(env)
    return subprocess.run(cmd, capture_output=True, text=True, env=e)


def rb(*args, env=None):
    return sh([sys.executable, "-I", RB] + list(args), env=env)


def diag(path, full=True):
    cmd = [sys.executable, "-I", DIAG, path, "--json"]
    if full:
        cmd.append("--full")
    p = sh(cmd)
    try:
        return json.loads(p.stdout)
    except ValueError:
        return {"verdict": "ERROR", "findings": p.stdout + p.stderr}


def sha(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def token_of(stdout):
    for line in (stdout or "").splitlines():
        if line.startswith("CONFIRM TOKEN:"):
            return line.split(":", 1)[1].strip()
    return None


def make_fixtures(w):
    d = tempfile.mkdtemp(prefix="fx-", dir=w)
    build = tempfile.mkdtemp(prefix="build-", dir=w)
    src_av = ["-f", "lavfi", "-i", "testsrc2=size=320x240:rate=30:duration=4",
              "-f", "lavfi", "-i", "sine=frequency=440:duration=4"]
    full = os.path.join(build, "full.mp4")
    p = sh(FF + src_av + ["-c:v", "libx264", "-c:a", "aac",
                          "-movflags", "+faststart", full])
    assert p.returncode == 0, p.stderr
    data = open(full, "rb").read()
    trunc = os.path.join(d, "trunc.mp4")
    open(trunc, "wb").write(data[:int(len(data) * 0.6)])
    # MP4 with mdat but no moov (missing index): healthy recording cut early
    full2 = os.path.join(build, "full2.mp4")
    p = sh(FF + src_av + ["-c:v", "libx264", "-c:a", "aac", full2])
    assert p.returncode == 0, p.stderr
    broken = os.path.join(d, "broken.mp4")
    open(broken, "wb").write(open(full2, "rb").read()[:300])
    # healthy control
    ok = os.path.join(d, "healthy.mp4")
    shutil.copy(full, ok)
    # truncated JPEG
    fullj = os.path.join(build, "full.jpg")
    p = sh(FF + ["-f", "lavfi", "-i", "testsrc2=size=640x480", "-frames:v", "1",
                 "-q:v", "2", fullj])
    assert p.returncode == 0, p.stderr
    jd = open(fullj, "rb").read()
    truncj = os.path.join(d, "trunc.jpg")
    open(truncj, "wb").write(jd[:int(len(jd) * 0.6)])
    # JPEG complete with trailing padding (post-#576 diagnose says OK; a stale
    # TRUNCATED row must make the planner trim losslessly, not re-encode)
    padj = os.path.join(d, "padded.jpg")
    open(padj, "wb").write(jd + b"\x00" * 4096)
    # PNG with bad CRC
    fullp = os.path.join(build, "full.png")
    p = sh(FF + ["-f", "lavfi", "-i", "testsrc2=size=320x240", "-frames:v", "1", fullp])
    assert p.returncode == 0, p.stderr
    pd = bytearray(open(fullp, "rb").read())
    i = pd.find(b"IDAT")
    crc_pos = i + 4 + int.from_bytes(pd[i - 4:i], "big")
    pd[crc_pos] ^= 0xFF
    badpng = os.path.join(d, "bad.png")
    open(badpng, "wb").write(bytes(pd))
    # PNG whose chunk data is damaged too: png_fix_crc output still not OK
    pd2 = bytearray(open(fullp, "rb").read())
    i2 = pd2.find(b"IDAT")
    pd2[i2 + 8] ^= 0xFF
    crc2 = i2 + 4 + int.from_bytes(pd2[i2 - 4:i2], "big")
    pd2[crc2] ^= 0xFF
    badpng2 = os.path.join(build, "bad_data.png")
    open(badpng2, "wb").write(bytes(pd2))
    # WAV with bogus RIFF size
    fullw = os.path.join(build, "full.wav")
    p = sh(FF + ["-f", "lavfi", "-i", "sine=frequency=440:duration=3", fullw])
    assert p.returncode == 0, p.stderr
    wd = bytearray(open(fullw, "rb").read())
    wd[4:8] = (0x7FFFFFF0).to_bytes(4, "little")
    badwav = os.path.join(d, "bad.wav")
    open(badwav, "wb").write(bytes(wd))
    # MP4 H.264 + AAC 8 kHz mono with damaged audio packets only (the real
    # field case: TNS/Invalid data in the AAC stream, video clean)
    abad = os.path.join(d, "audio_bad.mp4")
    p = sh(FF + ["-f", "lavfi", "-i", "testsrc2=size=320x240:rate=30:duration=4",
                 "-f", "lavfi", "-i", "sine=frequency=440:duration=4:sample_rate=8000",
                 "-c:v", "libx264", "-c:a", "aac", "-b:a", "32k", "-ar", "8000",
                 "-ac", "1", "-movflags", "+faststart", abad])
    assert p.returncode == 0, p.stderr
    pr = sh(["ffprobe", "-v", "error", "-select_streams", "a:0",
             "-show_entries", "packet=pos,size", "-of", "json", abad])
    packets = json.loads(pr.stdout).get("packets") or []
    raw = bytearray(open(abad, "rb").read())
    for pk in packets[2:12]:
        pos = int(pk["pos"])
        size = int(pk["size"])
        for j in range(pos, min(pos + size, len(raw))):
            raw[j] ^= 0x5A
    open(abad, "wb").write(bytes(raw))
    # fake HEIC with destroyed header (missing mandatory atoms -> NOT_MEDIA)
    heic = os.path.join(d, "bad.heic")
    open(heic, "wb").write(b"\x00\x00\x00\x18ftypheic\x00\x00\x00\x00mif1heic" + b"\x00" * 64)
    return {"dir": d, "trunc": trunc, "broken": broken, "healthy": ok,
            "truncj": truncj, "padded": padj, "badpng": badpng,
            "badpng2": badpng2, "badwav": badwav, "audio": abad, "heic": heic}


def write_diagnose_jsonl(fx, path):
    rows = []
    for name in sorted(os.listdir(fx["dir"])):
        p = os.path.join(fx["dir"], name)
        rec = diag(p)
        rec["path"] = os.path.abspath(p)
        rows.append(rec)
    # add the padded JPEG with a stale TRUNCATED row (pre-#576 diagnose) to
    # exercise the planner's "is it really broken?" EOI check
    padded_rec = diag(fx["padded"])
    padded_rec["path"] = os.path.abspath(fx["padded"])
    padded_rec["verdict"] = "TRUNCATED"
    padded_rec["findings"] = ["JPEG has no end-of-image marker (FFD9) - stale row"]
    rows.append(padded_rec)
    rows.sort(key=lambda r: r["path"])
    with open(path, "w", encoding="utf-8") as fh:
        for r in rows:
            fh.write(json.dumps(r) + "\n")


def test_plan_and_apply(w):
    fx = make_fixtures(w)
    diag_path = os.path.join(fx["dir"], "diagnose.jsonl")
    write_diagnose_jsonl(fx, diag_path)
    plan_path = os.path.join(w, "repair-plan.json")
    p = rb("plan", "--diagnose", diag_path, "--out", plan_path)
    check(p.returncode == 0, "plan exits 0 (rc=%d: %s)" % (p.returncode, p.stderr[-300:]))
    plan = json.load(open(plan_path, encoding="utf-8"))
    by = {os.path.basename(it["path"]): it for it in plan["items"]}
    check("healthy.mp4" not in by, "healthy file does not enter the plan")
    check(by.get("trunc.mp4", {}).get("recipe") == "remux",
          "truncated MP4 picks remux (got %r)" % by.get("trunc.mp4", {}).get("recipe"))
    check(by.get("broken.mp4", {}).get("recipe") == "manual"
          and by.get("broken.mp4", {}).get("manual") is True
          and "untrunc" in by.get("broken.mp4", {}).get("reason", ""),
          "MP4 without moov is manual (untrunc + reference), not attempted")
    check(by.get("trunc.jpg", {}).get("recipe") == "reencode_jpeg",
          "truncated JPEG picks reencode_jpeg")
    check(by.get("padded.jpg", {}).get("recipe") == "trim_jpeg"
          and by.get("padded.jpg", {}).get("lossless") is True,
          "padded JPEG with stale TRUNCATED row picks lossless trim_jpeg")
    check(by.get("bad.png", {}).get("recipe") == "png_fix_crc",
          "PNG bad CRC picks png_fix_crc")
    check(by.get("bad.wav", {}).get("recipe") == "wav_header",
          "WAV bad header picks wav_header")
    check(by.get("bad.heic", {}).get("recipe") == "manual"
          and "restore from backup" in by.get("bad.heic", {}).get("reason", ""),
          "destroyed HEIC is manual: restore from backup")
    ab = by.get("audio_bad.mp4", {})
    check(ab.get("recipe") == "reencode_audio"
          and ab.get("params", {}).get("sample_rate") == 8000
          and ab.get("params", {}).get("channels") == 1
          and ab.get("params", {}).get("bitrate") == "32k",
          "audio-only decode error picks reencode_audio preserving 8kHz mono (%r)" % ab)
    check(by.get("trunc.mp4", {}).get("output", "").endswith("trunc_fixed.mp4"),
          "plan output name is <stem>_fixed.<ext>")
    check(all(it.get("sha256") and it.get("verdict") and it.get("recipe")
              for it in plan["items"]), "every plan item carries path/sha256/verdict/recipe")
    # originals hashed before apply
    before = {it["path"]: sha(it["path"]) for it in plan["items"]}
    dry_path = os.path.join(w, "dryrun.txt")
    p = rb("dry-run", "--plan", plan_path, "--out", dry_path)
    check(p.returncode == 0, "dry-run exits 0")
    tok = token_of(p.stdout)
    check(bool(tok), "dry-run prints CONFIRM TOKEN")
    check("recipe remux: 1" in p.stdout and "manual" in p.stdout
          and "disk " in p.stdout, "dry-run prints recipe counts and disk forecast")
    journal = os.path.join(w, "journal.jsonl")
    # apply without token / wrong token
    p = rb("apply", "--plan", plan_path, "--dryrun", dry_path, "--journal", journal)
    check(p.returncode == 6, "apply without token exits 6 (rc=%d)" % p.returncode)
    p = rb("apply", "--plan", plan_path, "--confirm", "00000000",
           "--dryrun", dry_path, "--journal", journal)
    check(p.returncode == 6, "apply with wrong token exits 6 (rc=%d)" % p.returncode)
    # edited plan after dry-run -> exit 6
    edited = plan_path + ".edited"
    data = open(plan_path, "rb").read()
    open(edited, "wb").write(data.replace(b'"manual": true', b'"manual": true ', 1))
    p = rb("apply", "--plan", edited, "--confirm", tok,
           "--dryrun", dry_path, "--journal", journal)
    check(p.returncode == 6, "edited plan after dry-run exits 6 (rc=%d)" % p.returncode)
    os.remove(edited)
    # stale plan: change a source file -> exit 5
    victim = fx["trunc"]
    old_bytes = open(victim, "rb").read()
    open(victim, "wb").write(old_bytes + b"\x00")
    p = rb("dry-run", "--plan", plan_path, "--out", dry_path)
    check(p.returncode == 5, "dry-run with stale plan exits 5 (rc=%d)" % p.returncode)
    open(victim, "wb").write(old_bytes)
    # regenerate the plan after restoring the source (fresh size/mtime)
    p = rb("plan", "--diagnose", diag_path, "--out", plan_path)
    check(p.returncode == 0, "plan regenerated after restoring the source")
    p = rb("dry-run", "--plan", plan_path, "--out", dry_path)
    check(p.returncode == 0, "dry-run fresh again after restoring source")
    tok = token_of(p.stdout)
    p = rb("apply", "--plan", plan_path, "--confirm", tok,
           "--dryrun", dry_path, "--journal", journal, "--jobs", "4")
    check(p.returncode == 0, "apply exits 0 with only manual rows + fixed (rc=%d: %s)"
          % (p.returncode, p.stdout + p.stderr))
    check("fixed" in p.stdout and "manual" in p.stdout,
          "apply prints fixed/manual counts (%r)" % p.stdout.strip())
    # originals unchanged
    check(all(sha(path) == h for path, h in before.items()),
          "every original is byte-identical after apply")
    # created outputs diagnose OK
    for name in ("trunc.mp4", "trunc.jpg", "bad.png", "bad.wav", "audio_bad.mp4",
                 "padded.jpg"):
        fixed = os.path.join(fx["dir"], os.path.splitext(name)[0] + "_fixed" +
                             os.path.splitext(name)[1])
        check(os.path.isfile(fixed), "created %s" % os.path.basename(fixed))
        if os.path.isfile(fixed):
            check(diag(fixed)["verdict"] == "OK",
                  "%s diagnoses OK" % os.path.basename(fixed))
    check(not os.path.exists(os.path.join(fx["dir"], "broken_fixed.mp4")),
          "manual row created no output")
    check(not os.path.exists(os.path.join(fx["dir"], "bad.heic_fixed.heic")),
          "unrepairable HEIC created no output")
    # lossless trim kept the prefix through EOI
    padded_fixed = os.path.join(fx["dir"], "padded_fixed.jpg")
    raw = open(fx["padded"], "rb").read()
    check(open(padded_fixed, "rb").read() == raw[:raw.rfind(b"\xff\xd9") + 2],
          "trim_jpeg output is the original prefix through the last EOI")
    # journal contents + audio delta exact
    recs = [json.loads(x) for x in open(journal, encoding="utf-8") if x.strip()]
    jby = {os.path.basename(r["source"]): r for r in recs}
    check(jby.get("broken.mp4", {}).get("status") == "manual",
          "journal records manual entry for missing index")
    check(jby.get("bad.heic", {}).get("status") == "manual",
          "journal records manual entry for destroyed HEIC")
    arec = jby.get("audio_bad.mp4", {})
    check(arec.get("status") == "created" and arec.get("audio_delta_s") is not None,
          "reencode_audio journal reports exact audio duration delta (%r)" % arec)
    # check delta equals ffprobe fixed - original
    def adur(path):
        pr = sh(["ffprobe", "-v", "error", "-select_streams", "a:0",
                 "-show_entries", "stream=duration", "-of", "json", path])
        return float(json.loads(pr.stdout)["streams"][0]["duration"])
    want_delta = round(adur(os.path.join(fx["dir"], "audio_bad_fixed.mp4")) -
                       adur(fx["audio"]), 6)
    check(arec.get("audio_delta_s") == want_delta,
          "audio delta matches ffprobe (%r vs %r)" % (arec.get("audio_delta_s"), want_delta))
    # video stream copied identically
    def vinfo(path):
        pr = sh(["ffprobe", "-v", "error", "-select_streams", "v:0",
                 "-show_entries", "stream=codec_name,width,height,nb_frames,duration",
                 "-of", "json", path])
        return json.loads(pr.stdout)["streams"][0]
    check(vinfo(fx["audio"]) == vinfo(os.path.join(fx["dir"], "audio_bad_fixed.mp4")),
          "reencode_audio kept the video stream identical (frame count/duration)")
    # undo: modified output refused, unmodified removed, stray untouched
    modified = os.path.join(fx["dir"], "bad_fixed.png")
    with open(modified, "ab") as fh:
        fh.write(b"edited")
    stray = os.path.join(fx["dir"], "stray_fixed.png")
    open(stray, "wb").write(b"not created by the journal")
    p = rb("undo", journal, "--dry-run")
    check(p.returncode == 1 and "refused" in (p.stdout + p.stderr),
          "undo dry-run reports the modified output (rc=%d)" % p.returncode)
    check(os.path.isfile(modified), "undo dry-run changes nothing")
    p = rb("undo", journal)
    check(p.returncode == 1, "undo with a modified output exits 1 (rc=%d)" % p.returncode)
    check(os.path.isfile(modified), "undo refused to delete the modified output")
    check(os.path.isfile(stray), "undo never deletes a file it did not create")
    check(not os.path.exists(os.path.join(fx["dir"], "trunc_fixed.mp4")),
          "undo removed an unmodified created output")
    check(all(sha(path) == h for path, h in before.items()),
          "undo leaves every original byte-identical")
    return fx, plan_path, dry_path


def test_failure_journal(w):
    fx = make_fixtures(w)
    # only the PNG with damaged chunk data: png_fix_crc output still not OK
    d = os.path.join(w, "fail")
    os.makedirs(d)
    src = os.path.join(d, "bad_data.png")
    shutil.copy(fx["badpng2"], src)
    rec = diag(src)
    rec["path"] = os.path.abspath(src)
    diag_path = os.path.join(d, "diagnose.jsonl")
    open(diag_path, "w", encoding="utf-8").write(json.dumps(rec) + "\n")
    plan_path = os.path.join(d, "repair-plan.json")
    p = rb("plan", "--diagnose", diag_path, "--out", plan_path)
    check(p.returncode == 0, "failure fixture plan exits 0")
    plan = json.load(open(plan_path, encoding="utf-8"))
    check(plan["items"][0]["recipe"] == "png_fix_crc",
          "damaged-data PNG still plans png_fix_crc")
    dry = os.path.join(d, "dryrun.txt")
    tok = token_of(rb("dry-run", "--plan", plan_path, "--out", dry).stdout)
    journal = os.path.join(d, "journal.jsonl")
    h0 = sha(src)
    p = rb("apply", "--plan", plan_path, "--confirm", tok, "--dryrun", dry,
           "--journal", journal)
    check(p.returncode == 3, "failed recipe exits 3 (rc=%d)" % p.returncode)
    check(sha(src) == h0, "failed recipe leaves original unchanged")
    check(not os.path.exists(os.path.join(d, "bad_data_fixed.png")),
          "failed output was removed")
    recs = [json.loads(x) for x in open(journal, encoding="utf-8") if x.strip()]
    check(len(recs) == 1 and recs[0]["status"] == "failed"
          and "failed" in (recs[0].get("reason") or ""),
          "journal records the failure reason")


def test_parallel_and_resume(w):
    fx = make_fixtures(w)
    diag_path = os.path.join(fx["dir"], "diagnose.jsonl")
    write_diagnose_jsonl(fx, diag_path)
    plan_path = os.path.join(w, "repair-plan.json")
    rb("plan", "--diagnose", diag_path, "--out", plan_path)
    dry = os.path.join(w, "dryrun.txt")
    tok = token_of(rb("dry-run", "--plan", plan_path, "--out", dry).stdout)
    journal = os.path.join(w, "journal.jsonl")

    def clean():
        if os.path.exists(journal):
            os.remove(journal)
        for name in os.listdir(fx["dir"]):
            if "_fixed." in name:
                os.remove(os.path.join(fx["dir"], name))

    clean()
    p = rb("apply", "--plan", plan_path, "--confirm", tok, "--dryrun", dry,
           "--journal", journal, "--jobs", "1")
    check(p.returncode == 0, "jobs=1 apply rc=%d" % p.returncode)
    ref = open(journal, "rb").read()
    clean()
    p = rb("apply", "--plan", plan_path, "--confirm", tok, "--dryrun", dry,
           "--journal", journal, "--jobs", "4")
    check(p.returncode == 0, "jobs=4 apply rc=%d" % p.returncode)
    check(open(journal, "rb").read() == ref,
          "journal is byte-identical for --jobs 1 and 4")
    # kill + resume with 4 jobs
    clean()
    p = rb("apply", "--plan", plan_path, "--confirm", tok, "--dryrun", dry,
           "--journal", journal, "--jobs", "4",
           env={"REPAIR_BATCH_TEST_CRASH_AFTER": "1",
                "REPAIR_BATCH_TEST_SLOW_S": "0.05"})
    check(p.returncode not in (0,), "kill seam stopped apply (rc=%d)" % p.returncode)
    partial = [x for x in open(journal, encoding="utf-8") if x.strip()]
    check(1 <= len(partial) < 6, "partial journal kept completed lines (%d)" % len(partial))
    p = rb("apply", "--plan", plan_path, "--confirm", tok, "--dryrun", dry,
           "--journal", journal, "--jobs", "4")
    check(p.returncode == 0, "resume after kill rc=%d: %s" % (p.returncode, p.stderr[-300:]))
    check(open(journal, "rb").read() == ref,
          "resumed journal is byte-identical to the full run")
    # failed job count: an edited output on disk is not reused and not overwritten
    # (covered by undo test); here check --jobs validation
    p = rb("apply", "--plan", plan_path, "--confirm", tok, "--dryrun", dry,
           "--journal", journal, "--jobs", "0")
    check(p.returncode == 2, "--jobs 0 is a usage error (rc=%d)" % p.returncode)


def test_photoslibrary_guard(w):
    fx = make_fixtures(w)
    root = os.path.join(w, "guard")
    bundle = os.path.join(root, "Pics.photoslibrary", "originals")
    os.makedirs(bundle)
    media = os.path.join(bundle, "a.mp4")
    shutil.copy(fx["healthy"], media)
    h0 = sha(media)
    rec = diag(media)
    rec["path"] = media
    rec["verdict"] = "TRUNCATED"
    diag_path = os.path.join(root, "diagnose.jsonl")
    open(diag_path, "w", encoding="utf-8").write(json.dumps(rec) + "\n")
    p = rb("plan", "--diagnose", diag_path, "--out", os.path.join(root, "plan.json"))
    check(p.returncode == 1 and "Photos library" in (p.stdout + p.stderr),
          "plan refuses a source inside *.photoslibrary (rc=%d)" % p.returncode)
    check(sha(media) == h0, "photoslibrary fixture untouched")
    # undo refuses a journal whose output is inside the bundle
    journal = os.path.join(root, "journal.jsonl")
    open(journal, "w", encoding="utf-8").write(json.dumps({
        "op": "repair", "source": media, "source_sha256": h0,
        "status": "created", "output": os.path.join(bundle, "a_fixed.mp4"),
        "output_sha256": "0" * 64}) + "\n")
    p = rb("undo", journal)
    check(p.returncode == 1 and "Photos library" in (p.stdout + p.stderr),
          "undo refuses an output inside *.photoslibrary (rc=%d)" % p.returncode)
    check(not os.path.exists(os.path.join(bundle, "a_fixed.mp4")),
          "photoslibrary undo created nothing")
    # crafted plan pointing inside bundle: apply refuses before running
    plan_path = os.path.join(root, "crafted-plan.json")
    dry = os.path.join(root, "crafted-dryrun.txt")
    plan = {"tool": "media-repair", "schema": 1, "kind": "repair-plan",
            "stage": "repair", "diagnose_path": diag_path,
            "diagnose_sha256": sha(diag_path),
            "items": [{"path": media, "sha256": h0, "size": os.path.getsize(media),
                       "mtime_ns": os.stat(media).st_mtime_ns,
                       "verdict": "TRUNCATED", "signature": "mp4",
                       "recipe": "remux", "manual": False, "lossless": True,
                       "output": os.path.join(bundle, "a_fixed.mp4"),
                       "reason": "x", "params": {}}],
            "skipped": {}}
    pbytes = (json.dumps(plan, indent=2, sort_keys=True, ensure_ascii=False) + "\n").encode()
    open(plan_path, "wb").write(pbytes)
    open(dry, "wb").write(b"dry\n")
    tok = hashlib.sha256(pbytes + b"dry\n" + b"repair").hexdigest()[:8]
    p = rb("apply", "--plan", plan_path, "--confirm", tok, "--dryrun", dry,
           "--journal", os.path.join(root, "j2.jsonl"))
    check(p.returncode == 1 and "Photos library" in (p.stdout + p.stderr),
          "apply refuses a crafted plan item inside *.photoslibrary (rc=%d)" % p.returncode)


def test_replace(w):
    fx = make_fixtures(w)
    d = os.path.join(w, "rep")
    os.makedirs(d)
    src = os.path.join(d, "bad.png")
    shutil.copy(fx["badpng"], src)
    rec = diag(src)
    rec["path"] = os.path.abspath(src)
    diag_path = os.path.join(d, "diagnose.jsonl")
    open(diag_path, "w", encoding="utf-8").write(json.dumps(rec) + "\n")
    plan_path = os.path.join(d, "repair-plan.json")
    rb("plan", "--diagnose", diag_path, "--out", plan_path)
    dry = os.path.join(d, "dryrun.txt")
    tok = token_of(rb("dry-run", "--plan", plan_path, "--out", dry).stdout)
    journal = os.path.join(d, "journal.jsonl")
    p = rb("apply", "--plan", plan_path, "--confirm", tok, "--dryrun", dry,
           "--journal", journal)
    check(p.returncode == 0, "replace fixture apply rc=%d" % p.returncode)
    h0 = sha(src)
    fixed = os.path.join(d, "bad_fixed.png")
    hf = sha(fixed)
    state = os.path.join(w, "state")
    os.makedirs(state)
    with open(os.path.join(state, "consolidate.json"), "w", encoding="utf-8") as fh:
        json.dump({"config": {"sources": [{"label": "s", "path": d}],
                              "work": None, "work_mode": "in-place",
                              "dest": os.path.join(w, "dest")}}, fh)
    env = {"MEDIA_CONSOLIDATE_STATE": state}
    p = rb("replace", "--plan", plan_path, "--journal", journal, "--dry-run", env=env)
    check(p.returncode == 0, "replace dry-run rc=%d: %s" % (p.returncode, p.stderr[-300:]))
    rtok = token_of(p.stdout)
    check(bool(rtok) and sha(src) == h0 and os.path.isfile(fixed),
          "replace dry-run changes nothing and prints its own token")
    p = rb("replace", "--plan", plan_path, "--journal", journal,
           "--confirm", "00000000", env=env)
    check(p.returncode == 6, "replace wrong token exits 6 (rc=%d)" % p.returncode)
    p = rb("replace", "--plan", plan_path, "--journal", journal,
           "--confirm", rtok, env=env)
    check(p.returncode == 0, "replace confirm rc=%d: %s" % (p.returncode, p.stderr[-300:]))
    check(sha(src) == hf, "replace swapped the verified repair in place")
    check(not os.path.exists(fixed), "--move-fixed removed the _fixed file")
    check(diag(src)["verdict"] == "OK", "replaced original diagnoses OK")
    # backup under STATE/repair-backups, outside the source tree, logged absolute
    bdir = os.path.join(state, "repair-backups")
    backups = []
    for dp, _dn, fn in os.walk(bdir):
        for n in fn:
            if n.endswith(".png"):
                backups.append(os.path.join(dp, n))
    check(len(backups) == 1 and sha(backups[0]) == h0,
          "backup kept outside the tree under STATE/repair-backups (%r)" % backups)
    logf = os.path.join(bdir, "replace-log.jsonl")
    logged = json.loads(open(logf, encoding="utf-8").read().splitlines()[-1]) if os.path.isfile(logf) else {}
    check(bool(logged.get("backup")) and os.path.isabs(logged["backup"]),
          "replace log records the absolute backup path")


def test_undo_offline_654(w):
    """#654: a missing output folder is offline, not 'already undone'."""
    d = os.path.join(w, "undo654")
    srcdir, outdir = os.path.join(d, "src"), os.path.join(d, "out")
    os.makedirs(srcdir)
    os.makedirs(outdir)
    orig = os.path.join(srcdir, "a.mp4")
    fixed = os.path.join(outdir, "a_fixed.mp4")
    open(orig, "wb").write(b"ORIGINAL-BYTES")
    open(fixed, "wb").write(b"FIXED-REPAIR-BYTES")
    journal = os.path.join(d, "journal.jsonl")
    line = json.dumps({"op": "repair", "source": orig, "source_sha256": sha(orig),
                       "status": "created", "output": fixed,
                       "output_sha256": sha(fixed)}) + "\n"
    open(journal, "w", encoding="utf-8").write(line)
    before = open(journal, "rb").read()
    off = outdir + ".offline"
    os.rename(outdir, off)
    p = rb("undo", journal)
    check(p.returncode == 1,
          "repair undo with the output folder offline exits 1 (rc=%d)" % p.returncode)
    check("output missing" in (p.stdout + p.stderr),
          "offline undo names the missing output")
    check(open(journal, "rb").read() == before,
          "offline undo leaves the journal armed (no undo record)")
    check(open(os.path.join(off, "a_fixed.mp4"), "rb").read() == b"FIXED-REPAIR-BYTES",
          "offline undo leaves the output untouched")
    os.rename(off, outdir)
    p = rb("undo", journal)
    recs = [json.loads(x) for x in open(journal, encoding="utf-8") if x.strip()]
    check(p.returncode == 0 and not os.path.exists(fixed),
          "online undo after offline removes the verified output (rc=%d)" % p.returncode)
    check(open(orig, "rb").read() == b"ORIGINAL-BYTES",
          "online undo leaves the original byte-identical")
    check(any(r.get("op") == "undo" and r.get("output") == fixed
              and r.get("status") == "undone" and not r.get("reason") for r in recs),
          "online undo journals the completed revert")
    # a foreign file at the output is left alone and the record stays armed
    d2 = os.path.join(w, "undo654f")
    os.makedirs(d2)
    orig2 = os.path.join(d2, "a.mp4")
    fixed2 = os.path.join(d2, "a_fixed.mp4")
    open(orig2, "wb").write(b"ORIGINAL2")
    open(fixed2, "wb").write(b"FIXED2")
    want2 = sha(fixed2)
    open(fixed2, "wb").write(b"USER-EDIT")
    journal2 = os.path.join(d2, "journal.jsonl")
    line2 = json.dumps({"op": "repair", "source": orig2, "source_sha256": sha(orig2),
                        "status": "created", "output": fixed2,
                        "output_sha256": want2}) + "\n"
    open(journal2, "w", encoding="utf-8").write(line2)
    p = rb("undo", journal2)
    check(p.returncode == 1 and open(fixed2, "rb").read() == b"USER-EDIT",
          "foreign file at the output is left alone (rc=%d)" % p.returncode)
    check(open(journal2, encoding="utf-8").read() == line2,
          "foreign output keeps the journal record armed")


def main():
    w = tempfile.mkdtemp(prefix="repair-batch-tests-")
    try:
        test_plan_and_apply(w)
        test_failure_journal(w)
        test_parallel_and_resume(w)
        test_photoslibrary_guard(w)
        test_replace(w)
        test_undo_offline_654(w)
    finally:
        shutil.rmtree(w, ignore_errors=True)
    print("\nchecks: %d, failures: %d" % (CHECKS, len(FAILS)))
    if FAILS:
        for f in FAILS:
            print("FAIL:", f)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
