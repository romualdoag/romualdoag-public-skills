#!/usr/bin/env python3
"""End-to-end test of the media-repair skill.

For every damage type it:
  1. builds a synthetic sample with ffmpeg (no personal media involved),
  2. damages it in a known way,
  3. runs scripts/diagnose.py and checks the VERDICT,
  4. applies the fix documented in references/*.md,
  5. runs diagnose.py again and expects OK.

Usage:  [UNTRUNC=/path/to/untrunc] python3 -I tests/run_tests.py [WORKDIR]
WORKDIR defaults to a fresh temporary directory. Nothing outside it is written.
"""
import json
import os
import random
import shutil
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DIAG = os.path.join(ROOT, "skills", "media-repair", "scripts", "diagnose.py")
FF = ["ffmpeg", "-nostdin", "-hide_banner", "-v", "error", "-y"]
SRC_AV = ["-f", "lavfi", "-i", "testsrc2=size=320x240:rate=30:duration=4",
          "-f", "lavfi", "-i", "sine=frequency=440:duration=4"]


def sh(cmd):
    p = subprocess.run(cmd, capture_output=True, text=True)
    if p.returncode != 0:
        raise RuntimeError(f"{' '.join(cmd)}\n{p.stderr}")
    return p


def diagnose(path):
    p = subprocess.run([sys.executable, "-I", DIAG, path, "--json"],
                       capture_output=True, text=True)
    return json.loads(p.stdout)


def cut(src, dst, frac):
    data = open(src, "rb").read()
    open(dst, "wb").write(data[: int(len(data) * frac)])


def scribble(src, dst, start_frac, n, seed=7):
    data = bytearray(open(src, "rb").read())
    rnd = random.Random(seed)
    base = int(len(data) * start_frac)
    for i in range(n):
        data[base + i * 97] = rnd.randrange(256)
    open(dst, "wb").write(bytes(data))


# ------------------------------------------------------------ fixtures
def fx_ok(w):
    p = f"{w}/ok.mp4"
    sh(FF + SRC_AV + ["-c:v", "libx264", "-c:a", "aac", "-movflags", "+faststart", p])
    return p


def fx_vp9(w):
    p = f"{w}/vp9_in_mp4.mp4"
    sh(FF + SRC_AV + ["-c:v", "libvpx-vp9", "-b:v", "300k", "-c:a", "aac", p])
    return p


def fx_missing_index(w):
    full = f"{w}/_moov_at_end.mp4"
    sh(FF + SRC_AV + ["-c:v", "libx264", "-c:a", "aac", full])  # moov written last
    p = f"{w}/missing_index.mp4"
    cut(full, p, 0.7)
    return p


def fx_truncated_mp4(w):
    full = f"{w}/_faststart.mp4"
    sh(FF + SRC_AV + ["-c:v", "libx264", "-c:a", "aac", "-movflags", "+faststart", full])
    p = f"{w}/truncated.mp4"
    cut(full, p, 0.6)
    return p


def fx_decode_errors(w):
    full = f"{w}/_ts.mp4"
    sh(FF + SRC_AV + ["-c:v", "libx264", "-g", "30", "-c:a", "aac", "-movflags", "+faststart", full])
    p = f"{w}/decode_errors.mp4"
    scribble(full, p, 0.35, 400)
    return p


def fx_zeroed(w):
    p = f"{w}/zeroed.mp4"
    open(p, "wb").write(b"\0" * 300_000)
    return p


def fx_truncated_jpg(w):
    full = f"{w}/_full.jpg"
    sh(FF + ["-f", "lavfi", "-i", "testsrc2=size=1280x720", "-frames:v", "1", "-q:v", "2", full])
    p = f"{w}/truncated.jpg"
    cut(full, p, 0.6)
    return p


def fx_bad_png(w):
    full = f"{w}/_full.png"
    sh(FF + ["-f", "lavfi", "-i", "testsrc2=size=640x480", "-frames:v", "1", full])
    data = bytearray(open(full, "rb").read())
    i = data.find(b"IDAT")
    crc_pos = i + 4 + int.from_bytes(data[i - 4:i], "big")  # last 4 bytes of IDAT = CRC
    data[crc_pos] ^= 0xFF
    p = f"{w}/bad_crc.png"
    open(p, "wb").write(bytes(data))
    return p


def fx_bad_wav(w):
    full = f"{w}/_full.wav"
    sh(FF + ["-f", "lavfi", "-i", "sine=frequency=440:duration=3", full])
    data = bytearray(open(full, "rb").read())
    data[4:8] = (0x7FFFFFF0).to_bytes(4, "little")  # bogus RIFF size
    p = f"{w}/bad_header.wav"
    open(p, "wb").write(bytes(data))
    return p


def fx_truncated_mp3(w):
    full = f"{w}/_full.mp3"
    sh(FF + ["-f", "lavfi", "-i", "sine=frequency=440:duration=5", "-c:a", "libmp3lame", full])
    data = bytearray(open(full, "rb").read())
    rnd, base = random.Random(3), len(data) // 2
    for i in range(4096):  # a 4 KiB block of garbage, like a bad sector
        data[base + i] = rnd.randrange(256)
    p = f"{w}/damaged.mp3"
    open(p, "wb").write(bytes(data))
    return p


def fix_png_crc(src, dst):
    sh([sys.executable, "-I", os.path.join(os.path.dirname(DIAG), "png_fix_crc.py"), src, dst])


def fx_mislabeled(w):
    full = f"{w}/_real.png"
    sh(FF + ["-f", "lavfi", "-i", "testsrc2=size=320x240", "-frames:v", "1", full])
    p = f"{w}/mislabeled.jpg"
    shutil.copy(full, p)
    return p


# ------------------------------------------------------------ fixes (mirror references/*.md)
def fix_incompatible(src, dst):
    sh(FF + ["-i", src, "-map", "0", "-c:v", "libx264", "-crf", "18", "-pix_fmt", "yuv420p",
             "-c:a", "copy", "-movflags", "+faststart", "-map_metadata", "0", dst])


def fix_remux(src, dst):
    sh(FF + ["-err_detect", "ignore_err", "-fflags", "+genpts+discardcorrupt", "-i", src,
             "-map", "0", "-c", "copy", "-movflags", "+faststart", dst])


def fix_reencode(src, dst):
    sh(FF + ["-err_detect", "ignore_err", "-fflags", "+discardcorrupt", "-i", src,
             "-map", "0:v?", "-map", "0:a?", "-c:v", "libx264", "-crf", "18", "-pix_fmt", "yuv420p",
             "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", dst])


def fix_image(src, dst):
    sh(FF + ["-err_detect", "ignore_err", "-i", src, "-frames:v", "1", "-update", "1", dst])


def fix_audio_reencode(src, dst):
    sh(FF + ["-err_detect", "ignore_err", "-i", src, "-map", "0:a", "-c:a", "libmp3lame",
             "-q:a", "2", dst])


def fix_rename(src, dst):
    shutil.copy(src, dst)


CASES = [
    # name, fixture, expected verdict, fix, output name
    ("healthy file", fx_ok, "OK", None, None),
    ("VP9 inside MP4 (proof case)", fx_vp9, "INCOMPATIBLE_CODEC", fix_incompatible, "vp9_fixed.mp4"),
    ("interrupted recording, no moov", fx_missing_index, "MISSING_INDEX", "untrunc", None),
    ("MP4 cut short, moov at start", fx_truncated_mp4, "TRUNCATED", fix_remux, "truncated_fixed.mp4"),
    ("bit rot inside mdat", fx_decode_errors, "DECODE_ERRORS", fix_reencode, "decode_errors_fixed.mp4"),
    ("all-zero file", fx_zeroed, "ZEROED", None, None),
    ("JPEG cut short", fx_truncated_jpg, "TRUNCATED", fix_image, "truncated_fixed.jpg"),
    ("PNG with bad CRC", fx_bad_png, "BAD_HEADER", fix_png_crc, "bad_crc_fixed.png"),
    ("WAV with wrong RIFF size", fx_bad_wav, "BAD_HEADER", fix_remux, "bad_header_fixed.wav"),
    ("MP3 with damaged frames", fx_truncated_mp3, "DECODE_ERRORS", fix_audio_reencode, "damaged_fixed.mp3"),
    ("PNG saved as .jpg", fx_mislabeled, "OK", fix_rename, "mislabeled_fixed.png"),
]


def test_replace(w):
    """replace_original.py: gates, backup, atomic swap, mtime."""
    import hashlib
    rep = os.path.join(os.path.dirname(DIAG), "replace_original.py")
    h = lambda p: hashlib.sha256(open(p, "rb").read()).hexdigest()
    run = lambda *a: subprocess.run([sys.executable, "-I", rep, *a], capture_output=True, text=True)
    d = os.path.join(w, "replace")
    os.makedirs(d, exist_ok=True)
    # `?` is a glob char (quoting probe) but illegal in Windows names; `[1]` is both there.
    tricky = "clip with spaces?.mp4" if os.name != "nt" else "clip with spaces[1].mp4"
    orig = os.path.join(d, tricky)
    shutil.copy(fx_vp9(w), orig)
    os.utime(orig, (1_600_000_000, 1_600_000_000))
    fixed = os.path.join(w, "replace_fixed.mp4")
    fix_incompatible(orig, fixed)
    h0 = h(orig)
    results = []

    r = run(orig, fixed, "--expect-sha256", "0" * 64)
    results.append(("wrong hash is refused", r.returncode != 0 and h(orig) == h0))
    bad = fx_decode_errors(w)
    r = run(orig, bad, "--expect-sha256", h0)
    results.append(("unverified repair is refused", r.returncode != 0 and h(orig) == h0))
    r = run(orig, fixed, "--expect-sha256", h0, "--dry-run")
    results.append(("dry run changes nothing", r.returncode == 0 and h(orig) == h0))
    r = run(orig, fixed, "--expect-sha256", h0, "--keep-mtime")
    info = json.loads(r.stdout.splitlines()[0]) if r.returncode == 0 else {}
    backup = info.get("backup") or ""
    results.append(("replaced with verified backup",
                    r.returncode == 0 and h(orig) == h(fixed) and os.path.isfile(backup)
                    and h(backup) == h0 and int(os.stat(orig).st_mtime) == 1_600_000_000
                    and os.path.isfile(os.path.join(d, "media-repair-backup", "replace-log.jsonl"))
                    and diagnose(orig)["verdict"] == "OK"))
    orig2 = os.path.join(d, "second.mp4")
    shutil.copy(fx_vp9(w), orig2)
    r = run(orig2, fixed, "--expect-sha256", h(orig2), "--no-backup")
    results.append(("--no-backup replaces without backup",
                    r.returncode == 0 and h(orig2) == h(fixed)
                    and not any("second.mp4" in f for f in os.listdir(os.path.join(d, "media-repair-backup")))))
    leftovers = [f for f in os.listdir(d) if f.startswith(".media-repair-")]
    results.append(("no temp files left behind", not leftovers))
    return results


def main():
    w = sys.argv[1] if len(sys.argv) > 1 else tempfile.mkdtemp(prefix="media-repair-tests-")
    os.makedirs(w, exist_ok=True)
    if os.listdir(w):  # never reuse leftovers from a previous run
        w = tempfile.mkdtemp(prefix="run-", dir=w)
    print(f"workdir: {w}\n")
    fails = 0
    for name, fx, expect, fix, out in CASES:
        try:
            src = fx(w)
            d = diagnose(src)
            got = d["verdict"]
            line = f"{name:34s} expect {expect:18s} got {got:18s}"
            if got != expect:
                print(f"FAIL  {line}  findings={d['findings']}")
                fails += 1
                continue
            if fix is None:
                print(f"PASS  {line}  (nothing to repair)")
                continue
            if fix == "untrunc":
                untrunc = os.environ.get("UNTRUNC") or shutil.which("untrunc")
                if untrunc:
                    ref = fx_ok(w)
                    sh([untrunc, "-s", ref, src])
                    import glob  # untrunc names it X_fixed.mp4, or X_fixed-s1.mp4 with -s
                    fixed = sorted(glob.glob(glob.escape(src) + "_fixed*.mp4"))[-1]
                    v = diagnose(fixed)["verdict"]
                    if v == "DECODE_ERRORS":  # video.md#missing-index step 5
                        fix_reencode(fixed, os.path.join(w, "missing_index_fixed.mp4"))
                        v = "untrunc+reencode -> " + diagnose(os.path.join(w, "missing_index_fixed.mp4"))["verdict"]
                    ok = v.endswith("OK")
                    fails += not ok
                    print(f"{'PASS' if ok else 'FAIL'}  {line}  untrunc -> {v}")
                else:
                    print(f"SKIP  {line}  repair needs untrunc (not installed)")
                continue
            dst = os.path.join(w, out)
            fix(src, dst)
            after = diagnose(dst)
            ok = after["verdict"] == "OK"
            fails += not ok
            print(f"{'PASS' if ok else 'FAIL'}  {line}  after fix -> {after['verdict']}"
                  + ("" if ok else f" {after['findings']} {after.get('decode_errors_sample')}"))
        except Exception as e:  # noqa: BLE001
            fails += 1
            print(f"ERROR {name}: {e}")
    print()
    for name, ok in test_replace(w):
        fails += not ok
        print(f"{'PASS' if ok else 'FAIL'}  replace_original: {name}")
    guard = subprocess.run([sys.executable, "-I", os.path.join(ROOT, "tests", "test_photos_guard.py")],
                           capture_output=True, text=True)
    print(guard.stdout, end="")
    fails += guard.returncode != 0
    print(f"\n{fails} failure(s)")
    sys.exit(1 if fails else 0)


if __name__ == "__main__":
    main()
