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


SCAN = os.path.join(os.path.dirname(DIAG), "scan.py")
DOCTOR = os.path.join(os.path.dirname(DIAG), "check_prereqs.sh")


def diagnose_fast(path):
    p = subprocess.run([sys.executable, "-I", DIAG, path, "--json", "--fast"],
                       capture_output=True, text=True)
    if p.returncode != 0:
        raise RuntimeError(f"diagnose --fast failed for {path}:\n{p.stderr}")
    return json.loads(p.stdout)


def run_scan(*args, env=None):
    import os as _os
    e = dict(_os.environ)
    if env:
        e.update(env)
    return subprocess.run([sys.executable, "-I", SCAN, *args],
                          capture_output=True, text=True, env=e)


def scan_records(out):
    recs = {}
    with open(os.path.join(out, "diagnose.jsonl"), encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if line:
                r = json.loads(line)
                recs[r["path"]] = r
    return recs


def scan_stats(out):
    with open(os.path.join(out, "stats.json"), encoding="utf-8") as fh:
        return json.load(fh)


def backdate(path, age_s=120):
    t = __import__("time").time() - age_s
    os.utime(path, (t, t))


def test_fast_parity(w):
    """--fast must not change any verdict on the 11 synthetic cases (R-PROG #129).

    Fails on the pre-#129 code: diagnose.py ignores the unknown --fast flag, so the
    fast_path marker is absent (the fast path is proven real, not a no-op, by the
    decode_skipped check on healthy still images)."""
    results = []
    cases = list(enumerate(CASES))
    for i, (name, fx, expect, _fix, _out) in cases:
        d = os.path.join(w, f"parity-{i}")
        os.makedirs(d, exist_ok=True)
        try:
            src = fx(d)
            full = diagnose(src)
            fast = diagnose_fast(src)
            ok = full["verdict"] == fast["verdict"] == expect and fast.get("fast_path") is True
            results.append((f"fast parity: {name}" + ("" if ok else
                             f" (full={full['verdict']} fast={fast['verdict']} expect={expect} "
                             f"fast_path={fast.get('fast_path')})"), ok))
        except Exception as e:  # noqa: BLE001
            results.append((f"fast parity: {name} ({e})", False))
    # healthy still images: fast mode must skip the decode and still say OK
    try:
        d = os.path.join(w, "parity-stills")
        os.makedirs(d, exist_ok=True)
        stills = {
            "healthy JPEG": ["-f", "lavfi", "-i", "testsrc2=size=640x480", "-frames:v", "1",
                             "-q:v", "2"],
            "healthy PNG": ["-f", "lavfi", "-i", "testsrc2=size=320x240", "-frames:v", "1"],
        }
        skipped_any = False
        for name, args in stills.items():
            leaf = "still.jpg" if "JPEG" in name else "still.png"
            p = os.path.join(d, leaf)
            if not os.path.isfile(p):
                sh(FF + args + [p])
            full = diagnose(p)
            fast = diagnose_fast(p)
            ok = full["verdict"] == fast["verdict"] == "OK" and fast.get("fast_path") is True
            skipped_any = skipped_any or fast.get("decode_skipped") is True
            results.append((f"fast parity: {name}" + ("" if ok else
                             f" (full={full['verdict']} fast={fast['verdict']})"), ok))
        results.append(("fast path: decode skipped for at least one healthy still image",
                        skipped_any))
    except Exception as e:  # noqa: BLE001
        results.append((f"fast parity: healthy stills ({e})", False))
    return results


def test_scrub_addrs():
    """diagnose._scrub: Windows MSVC %p has no 0x prefix (`[h264 @ 000001EF…]`).

    Journals must be byte-identical across processes (resume, --jobs N), so
    every address form must converge to 0xADDR. Pure unit test: no ffmpeg.
    Fails on the pre-fix _scrub (bare-hex passes through -> windows-latest
    `byte-identical` failures, PR #151)."""
    import importlib.util as _ilu
    spec = _ilu.spec_from_file_location("media_repair_diagnose", DIAG)
    mod = _ilu.module_from_spec(spec)
    spec.loader.exec_module(mod)
    scrub = mod._scrub
    results = []
    results.append(("scrub: glibc 0x address normalized",
                    scrub("[h264 @ 0x55a3f2c1e340] Invalid NAL unit size (3120 > 2955).")
                    == "[h264 @ 0xADDR] Invalid NAL unit size (3120 > 2955)."))
    results.append(("scrub: windows bare-hex address normalized",
                    scrub("[h264 @ 000001ef0211e140] Invalid NAL unit size (3120 > 2955).")
                    == "[h264 @ 0xADDR] Invalid NAL unit size (3120 > 2955)."))
    results.append(("scrub: windows uppercase address normalized",
                    scrub("[mjpeg @ 0000023A4F5E1230] overread 8")
                    == "[mjpeg @ 0xADDR] overread 8"))
    a = scrub("[mjpeg @ 000001ef0211e140] overread 8")
    b = scrub("[mjpeg @ 00000ABCDEF12345] overread 8")
    c = scrub("[mjpeg @ 0x6029f6526840] overread 8")
    results.append(("scrub: cross-process addresses converge", a == b == c == "[mjpeg @ 0xADDR] overread 8"))
    line = scrub("[h264 @ 000001ef0211e140] Invalid NAL unit size (3120 > 2955).")
    results.append(("scrub: sizes preserved",
                    "3120" in line and "2955" in line and "000001ef" not in line))
    results.append(("scrub: idempotent", scrub(line) == line))
    return results


def _scan_fixtures(w, tag):
    """Small synthetic library for the scan tests: healthy clip, truncated photo, zeroed file."""
    import shutil as _shutil
    src = os.path.join(w, f"scanlib-{tag}")
    os.makedirs(src, exist_ok=True)
    build = os.path.join(w, f"scanbuild-{tag}")
    os.makedirs(build, exist_ok=True)
    _shutil.copy(fx_ok(build), os.path.join(src, "keep.mp4"))
    _shutil.copy(fx_truncated_jpg(build), os.path.join(src, "cut.jpg"))
    _shutil.copy(fx_zeroed(build), os.path.join(src, "empty.mp4"))
    for p in sorted(os.listdir(src)):
        backdate(os.path.join(src, p))
    return src


def test_scan_resume(w):
    """scan.py resume: the 2nd run keeps lines whose (size, mtime) still match (R-PROG #129).

    Fails on the pre-#129 code: there is no scan.py, so lines are lost by definition
    (the issue's `open(diagnose.jsonl, "w")` + `continue` pattern drops them)."""
    results = []
    try:
        src = _scan_fixtures(w, "resume")
        out = os.path.join(w, "scanout-resume")
        r1 = run_scan(src, "--out", out, "--jobs", "1", "--min-age", "0",
                      "--cache", os.path.join(w, "cache-resume.sqlite3"))
        ok = r1.returncode == 0
        results.append(("scan: first run exits 0", ok))
        if not ok:
            return results
        recs1 = scan_records(out)
        results.append(("scan: 3 lines in diagnose.jsonl", len(recs1) == 3))
        # change exactly one file (new size + new mtime)
        changed = os.path.join(src, "cut.jpg")
        with open(changed, "ab") as fh:
            fh.write(b"\x00" * 1000)
        backdate(changed, age_s=30)
        r2 = run_scan(src, "--out", out, "--jobs", "1", "--min-age", "0",
                      "--cache", os.path.join(w, "cache-resume.sqlite3"))
        results.append(("scan: second run exits 0", r2.returncode == 0))
        recs2 = scan_records(out)
        results.append(("scan: resume keeps all 3 lines (no line loss)", len(recs2) == 3))
        same = [p for p in recs1 if p in recs2 and recs1[p] == recs2[p]]
        results.append(("scan: unchanged files keep identical records", len(same) == 2))
        st = scan_stats(out)
        results.append(("scan: 2nd run re-diagnosed only the changed file",
                        st.get("diagnosed") == 1 and st.get("reused") == 2))
        results.append(("scan: progress on stderr with counter and ETA",
                        "repair scan [3/3]" in r2.stderr and "ETA" in r2.stderr))
        v = {r["verdict"] for r in recs2.values()}
        results.append(("scan: verdicts preserved (OK/TRUNCATED/ZEROED)", v == {"OK", "TRUNCATED", "ZEROED"}))
    except Exception as e:  # noqa: BLE001
        results.append((f"scan: resume ({e})", False))
    return [(n, ok) for n, ok, *_ in results]


def test_scan_interrupt_resume(w):
    """scan.py X-RESUME #147 (fail-before): SIGKILL mid-scan, resume -> byte-identical journal."""
    results = []
    try:
        src = _scan_fixtures(w, "interrupt")
        out = os.path.join(w, "scanout-interrupt")
        # --no-cache isolates the journal mechanism under test (no shared-cache help)
        nocache = ["--no-cache"]
        r1 = run_scan(src, "--out", out, "--jobs", "1", "--min-age", "0", *nocache)
        results.append(("scan: reference run exits 0", r1.returncode == 0))
        if r1.returncode != 0:
            return results
        jl = os.path.join(out, "diagnose.jsonl")
        with open(jl, "rb") as fh:
            ref = fh.read()
        n_ref = len([l for l in ref.splitlines() if l.strip()])
        results.append(("scan: reference journal has 3 lines", n_ref == 3))
        with open(os.path.join(out, "repair-list.csv"), "rb") as fh:
            ref_csv = fh.read()
        os.remove(jl)
        r2 = run_scan(src, "--out", out, "--jobs", "1", "--min-age", "0",
                      *nocache, env={"REPAIR_TEST_CRASH_AFTER": "1"})
        results.append(("scan: crashed mid-scan (rc=%d)" % r2.returncode, r2.returncode != 0))
        if not os.path.isfile(jl):
            results.append(("scan: journal kept after kill", False))
            return results
        with open(jl, "rb") as fh:
            partial = [l for l in fh.read().splitlines() if l.strip()]
        results.append(("scan: journal partial at kill (%d of %d)" % (len(partial), n_ref),
                        0 < len(partial) < n_ref))
        r3 = run_scan(src, "--out", out, "--jobs", "1", "--min-age", "0", *nocache)
        results.append(("scan: resume exits 0", r3.returncode == 0))
        with open(jl, "rb") as fh:
            results.append(("scan: resumed journal byte-identical to the full run",
                            fh.read() == ref))
        with open(os.path.join(out, "repair-list.csv"), "rb") as fh:
            results.append(("scan: resumed repair-list.csv byte-identical",
                            fh.read() == ref_csv))
        st = scan_stats(out)
        results.append(("scan: resume reused the killed run's unit",
                        st.get("reused") == len(partial) and st.get("diagnosed") == n_ref - len(partial)))
    except Exception as e:  # noqa: BLE001
        results.append((f"scan: interrupt resume ({e})", False))
    return [(n, ok) for n, ok, *_ in results]


def test_scan_ctrlc_resume(w):
    """scan.py X-RESUME #147: Ctrl+C mid-scan -> exit 130, no traceback, resume byte-identical."""
    results = []
    try:
        src = _scan_fixtures(w, "ctrlc")
        out = os.path.join(w, "scanout-ctrlc")
        # --no-cache isolates the journal mechanism under test (no shared-cache help)
        nocache = ["--no-cache"]
        r1 = run_scan(src, "--out", out, "--jobs", "1", "--min-age", "0", *nocache)
        results.append(("scan: reference run exits 0", r1.returncode == 0))
        if r1.returncode != 0:
            return results
        jl = os.path.join(out, "diagnose.jsonl")
        with open(jl, "rb") as fh:
            ref = fh.read()
        os.remove(jl)
        r2 = run_scan(src, "--out", out, "--jobs", "1", "--min-age", "0",
                      *nocache, env={"REPAIR_TEST_INTERRUPT_AFTER": "0"})
        results.append(("scan: Ctrl+C exits 130 (rc=%d)" % r2.returncode, r2.returncode == 130))
        results.append(("scan: no traceback on Ctrl+C", "Traceback" not in (r2.stderr or "")))
        results.append(("scan: resume hint on Ctrl+C", "resume" in (r2.stderr or "").lower()))
        r3 = run_scan(src, "--out", out, "--jobs", "1", "--min-age", "0", *nocache)
        results.append(("scan: resume after Ctrl+C exits 0", r3.returncode == 0))
        with open(jl, "rb") as fh:
            results.append(("scan: resumed journal byte-identical to the full run",
                            fh.read() == ref))
    except Exception as e:  # noqa: BLE001
        results.append((f"scan: ctrlc resume ({e})", False))
    return [(n, ok) for n, ok, *_ in results]


def _proc_cmdlines():
    """Portable process listing for the CTRL-C tests (#379).

    Returns ([(pid, cmdline)], None) or (None, reason). Linux reads
    /proc/<pid>/cmdline (no procps needed: fedora minimal has no `ps`, busybox
    `ps` does not accept -eo); macOS uses `ps -eo pid,command`; other
    platforms report why listing is unavailable so the caller can SKIP.
    """
    if sys.platform.startswith("linux") and os.path.isdir("/proc"):
        try:
            names = os.listdir("/proc")
        except OSError as exc:
            return None, "cannot read /proc: %s" % exc
        out = []
        for name in names:
            if not name.isdigit():
                continue
            try:
                with open("/proc/%s/cmdline" % name, "rb") as fh:
                    raw = fh.read()
            except OSError:
                continue
            if raw:
                out.append((int(name), raw.replace(b"\0", b" ").decode("utf-8", "replace")))
        return out, None
    if sys.platform == "darwin":
        try:
            ps = subprocess.run(["ps", "-eo", "pid,command"],
                                capture_output=True, text=True, timeout=10)
        except Exception as exc:  # noqa: BLE001
            return None, "ps failed: %s" % exc
        if ps.returncode != 0:
            return None, "ps exit %d: %s" % (ps.returncode, (ps.stderr or "").strip()[:200])
        out = []
        for line in ps.stdout.splitlines():
            parts = line.strip().split(None, 1)
            if len(parts) == 2 and parts[0].isdigit():
                out.append((int(parts[0]), parts[1]))
        return out, None
    return None, "no process listing available on %s" % (sys.platform,)


def test_scan_ctrlc_pool_fast(w):
    """scan.py CTRL-C-POOLS #239: real SIGINT with slow pool workers exits 130 in < 2 s.

    Fail-before: on the old code the `with ThreadPoolExecutor` __exit__ waits
    for every queued slow future, so a SIGINT mid-pool takes ~SLOW_S to exit
    (the InterruptAfter seams alone never catch this: they fire in the drain,
    with the pool already joined). Behavioural per P13: no new function is
    asserted, only exit code + elapsed + journal consistency. POSIX-only
    (os.killpg/start_new_session): skipped on native Windows, where the same
    shutdown path (pool created outside the with-block, cancel + no-wait
    shutdown) is exercised by the sibling in-process resume tests.
    Process listing is portable (#379): /proc/<pid>/cmdline on Linux, `ps`
    only on macOS; when listing is impossible the check is an explicit SKIP.
    """
    import signal as _signal
    import time as _time
    results = []
    if sys.platform == "win32":  # os.killpg/start_new_session are POSIX-only
        results.append(("scan: pool-fast SIGINT skipped on native Windows (POSIX-only)", True))
        return [(n, ok) for n, ok, *_ in results]
    try:
        src = _scan_fixtures(w, "ctrlc-pool")
        out = os.path.join(w, "scanout-ctrlc-pool")
        nocache = ["--no-cache"]
        slow = {"REPAIR_TEST_SLOW_S": "25"}
        # reference: full run WITHOUT the slow seam, plain timing sanity.
        r1 = run_scan(src, "--out", out, "--jobs", "1", "--min-age", "0", *nocache)
        results.append(("scan: pool-fast reference run exits 0", r1.returncode == 0))
        if r1.returncode != 0:
            return [(n, ok) for n, ok, *_ in results]
        with open(os.path.join(out, "diagnose.jsonl"), "rb") as fh:
            ref = fh.read()
        n_ref = len([l for l in ref.splitlines() if l.strip()])
        import shutil as _shutil
        _shutil.rmtree(out, ignore_errors=True)
        # warm the tool-version probe (ffmpeg -version x2) outside the timer.
        pre = os.path.join(w, "scanout-ctrlc-pool-pre")
        r0 = run_scan(src, "--out", pre, "--jobs", "1", "--min-age", "0", *nocache)
        results.append(("scan: pool-fast warmup exits 0", r0.returncode == 0))
        _shutil.rmtree(pre, ignore_errors=True)
        env = dict(os.environ)
        env.update(slow)
        t0 = _time.monotonic()
        p = subprocess.Popen([sys.executable, "-I", SCAN, src, "--out", out,
                              "--jobs", "4", "--min-age", "0"] + nocache,
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                             text=True, env=env, start_new_session=True)
        _time.sleep(5.0)  # startup (~1-2 s) + pool window [startup, startup+25 s]
        if p.poll() is not None:
            _o, e = p.communicate()
            results.append(("scan: pool-fast child still running at SIGINT", False))
            results.append(("scan: pool-fast SIGINT detail: rc=%d %s" % (p.returncode, (e or "")[-200:]), False))
            return [(n, ok) for n, ok, *_ in results]

        # #292/#379: at SIGINT time at least one live diagnose.py child must
        # exist; the old pre-Popen sleep kept the pool busy with zero children,
        # so the "children are killed" claim was vacuous. Portable listing:
        # /proc/<pid>/cmdline on Linux (no procps needed), `ps` only on macOS,
        # never a silent [] when listing is unavailable (explicit SKIP instead).
        def _diagnose_children():
            entries, why = _proc_cmdlines()
            if entries is None:
                return None, why
            return [cmd for _pid, cmd in entries if "diagnose.py" in cmd], None

        _kids, _list_err = _diagnose_children()
        if _list_err is not None:
            results.append(("scan: pool-fast diagnose.py children alive at SIGINT SKIP (%s)" % _list_err, None))
        else:
            results.append(("scan: pool-fast diagnose.py children alive at SIGINT (%d)" % len(_kids),
                            len(_kids) >= 1))
        t_sig = _time.monotonic()
        os.killpg(p.pid, _signal.SIGINT)
        try:
            _o, e = p.communicate(timeout=60)
        except subprocess.TimeoutExpired:
            os.killpg(p.pid, _signal.SIGKILL)
            _o, e = p.communicate()
            results.append(("scan: pool-fast exits 130 in < 2 s (got TIMEOUT/kill)", False))
            return [(n, ok) for n, ok, *_ in results]
        el = _time.monotonic() - t_sig
        _ = t0
        results.append(("scan: pool-fast SIGINT exits 130 (rc=%d)" % p.returncode,
                        p.returncode == 130))
        results.append(("scan: pool-fast SIGINT exits in < 2 s (%.1fs)" % el, el < 2.0))
        results.append(("scan: no traceback on pool-fast Ctrl+C", "Traceback" not in (e or "")))
        if _list_err is not None:
            _kids_after, _list_err2 = None, _list_err
        else:
            _kids_after, _list_err2 = _diagnose_children()
        if _list_err2 is not None:
            results.append(("scan: pool-fast diagnose.py children killed SKIP (%s)" % _list_err2, None))
        else:
            results.append(("scan: pool-fast diagnose.py children killed (had %d, remain %d)" % (len(_kids), len(_kids_after)),
                            len(_kids_after) == 0))
        jl = os.path.join(out, "diagnose.jsonl")
        results.append(("scan: pool-fast journal kept (fsync, valid JSON lines)",
                        os.path.isfile(jl) and all(
                            (lambda l: not l.strip() or json.loads(l) and True)(l)
                            for l in open(jl, encoding="utf-8"))))
        # resume after the real SIGINT: byte-identical journal to the full run.
        r3 = run_scan(src, "--out", out, "--jobs", "1", "--min-age", "0", *nocache)
        results.append(("scan: resume after pool-fast Ctrl+C exits 0", r3.returncode == 0))
        with open(jl, "rb") as fh:
            results.append(("scan: resumed journal byte-identical to the full run (%d lines)" % n_ref,
                            fh.read() == ref))
    except Exception as e:  # noqa: BLE001
        results.append((f"scan: pool-fast ctrlc ({e})", False))
    return [(n, ok) for n, ok, *_ in results]


def test_daemon_pool_shutdown_joins(w):
    """_DaemonPool.shutdown(wait=True) ends the workers (#292).

    Fail-before: the old shutdown(wait=True) only did `queue.join()` and
    returned with daemon threads still blocked on get(), so `_threads` stayed
    non-empty (normal completion never joined via the wait=False call site
    either). Behavioural per P13: only the observable pool state is asserted
    (no new function), macOS + Linux + Windows (pure threads, no signals).
    """
    import importlib.util as _ilu
    results = []
    try:
        _spec = _ilu.spec_from_file_location("repair_scan_pool292", SCAN)
        _mod = _ilu.module_from_spec(_spec)
        _spec.loader.exec_module(_mod)
        _pool = _mod._daemon_pool(2, "test292")
        _futs = [_pool.submit(lambda x=x: x * x, ) for x in range(4)]
        import concurrent.futures as _cf
        _vals = sorted([f.result(timeout=10) for f in _cf.as_completed(_futs)])
        results.append(("scan: daemon pool runs tasks", _vals == [0, 1, 4, 9]))
        _pool.shutdown(wait=True)
        results.append(("scan: daemon pool shutdown(wait=True) ends threads",
                        getattr(_pool, "_threads", None) == []))
        # a one-task pool also joins (normal completion path).
        _pool2 = _mod._daemon_pool(1, "test292b")
        _f = _pool2.submit(lambda: 42)
        results.append(("scan: daemon pool single task runs", _f.result(timeout=10) == 42))
        _pool2.shutdown(wait=True)
        results.append(("scan: daemon pool single shutdown ends threads",
                        getattr(_pool2, "_threads", None) == []))
    except Exception as e:  # noqa: BLE001
        results.append((f"scan: daemon pool shutdown ({e})", False))
    return [(n, ok) for n, ok, *_ in results]


def test_scan_commit_error_pool_fast(w):
    """scan.py REPAIR-POOL-ERROR #329: a commit-loop error surfaces promptly
    instead of draining every queued diagnose.py, and the journal stays valid.

    Fail-before: the old finally called shutdown(wait=True) for every exception
    except KeyboardInterrupt, so the queued slow files were all drained before
    the error appeared (hours on a real library). Behavioural per P13: only
    exit code, elapsed time and journal contents are asserted (no new symbol).
    macOS + Linux + Windows (env seam + subprocesses, no signals).
    """
    import shutil as _shutil
    import time as _time
    results = []
    try:
        n_files = 24
        slow_s = 2.5
        src = os.path.join(w, "scanlib-poolerr")
        os.makedirs(src, exist_ok=True)
        build = os.path.join(w, "scanbuild-poolerr")
        os.makedirs(build, exist_ok=True)
        zero = fx_zeroed(build)
        for i in range(n_files):
            dst = os.path.join(src, "z%02d.mp4" % i)
            _shutil.copy(zero, dst)
            backdate(dst)
        first = os.path.abspath(os.path.join(src, "z00.mp4"))
        out = os.path.join(w, "scanout-poolerr")
        env = dict(os.environ)
        env.update({"REPAIR_TEST_SLOW_S": str(slow_s),
                    "REPAIR_TEST_FAIL_COMMIT_AFTER": "0"})
        t0 = _time.monotonic()
        p = subprocess.Popen([sys.executable, "-I", SCAN, src, "--out", out,
                              "--jobs", "4", "--min-age", "0", "--no-cache"],
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                             text=True, env=env)
        try:
            _o, e = p.communicate(timeout=25)
        except subprocess.TimeoutExpired:
            p.kill()
            p.communicate()
            results.append(("scan: commit error exits promptly (got TIMEOUT/kill)", False))
            return [(n, ok) for n, ok, *_ in results]
        el = _time.monotonic() - t0
        results.append(("scan: commit error exits non-zero (rc=%d)" % p.returncode,
                        p.returncode != 0))
        results.append(("scan: commit error traceback names the seam",
                        "REPAIR_TEST_FAIL_COMMIT_AFTER" in (e or "")))
        results.append(("scan: commit error exits in < 10 s (%.1fs)" % el, el < 10.0))
        jl = os.path.join(out, "diagnose.jsonl")
        if not os.path.isfile(jl):
            results.append(("scan: journal kept after commit error", False))
            return [(n, ok) for n, ok, *_ in results]
        with open(jl, encoding="utf-8") as fh:
            raw = [l for l in fh.read().splitlines() if l.strip()]
        try:
            recs = [json.loads(l) for l in raw]
            valid = all(isinstance(r, dict) and r.get("path") for r in recs)
        except ValueError:
            recs, valid = [], False
        results.append(("scan: journal after error has valid JSON lines", valid))
        results.append(("scan: journal holds exactly the committed prefix (1 line)",
                        len(recs) == 1 and recs[0].get("path") == first))
        r3 = run_scan(src, "--out", out, "--jobs", "4", "--min-age", "0", "--no-cache")
        results.append(("scan: resume after commit error exits 0", r3.returncode == 0))
        if r3.returncode == 0:
            recs3 = scan_records(out)
            results.append(("scan: resumed journal complete (%d lines)" % len(recs3),
                            len(recs3) == n_files))
            st = scan_stats(out)
            results.append(("scan: resume reused the committed unit",
                            st.get("reused") == 1 and st.get("diagnosed") == n_files - 1))
            ref_out = os.path.join(w, "scanout-poolerr-ref")
            rr = run_scan(src, "--out", ref_out, "--jobs", "4", "--min-age", "0",
                          "--no-cache")
            with open(jl, "rb") as fh:
                got = fh.read()
            with open(os.path.join(ref_out, "diagnose.jsonl"), "rb") as fh:
                ref = fh.read()
            results.append(("scan: resumed journal byte-identical to full run",
                            rr.returncode == 0 and got == ref))
    except Exception as e:  # noqa: BLE001
        results.append((f"scan: commit error pool ({e})", False))
    return [(n, ok) for n, ok, *_ in results]


def test_scan_mode_revalidates(w):
    """scan.py X-RESUME #147: a flag change re-processes (no stale fast verdicts); jobs don't move bytes."""
    results = []
    try:
        src = _scan_fixtures(w, "mode")
        out = os.path.join(w, "scanout-mode")
        cache = os.path.join(w, "cache-mode.sqlite3")
        r1 = run_scan(src, "--out", out, "--jobs", "1", "--min-age", "0",
                      "--cache", cache, "--fast")
        results.append(("scan: --fast run exits 0", r1.returncode == 0))
        if r1.returncode != 0:
            return results
        recs = scan_records(out)
        results.append(("scan: journal lines carry the mode",
                        all(r.get("mode") == "fast" for r in recs.values())))
        r2 = run_scan(src, "--out", out, "--jobs", "1", "--min-age", "0", "--cache", cache)
        st2 = scan_stats(out)
        results.append(("scan: flag change re-processes every file (no stale reuse)",
                        st2.get("diagnosed") == 3 and st2.get("reused") == 0))
        recs2 = scan_records(out)
        results.append(("scan: re-processed lines carry the new mode",
                        all(r.get("mode") == "default" for r in recs2.values())))
        with open(os.path.join(out, "diagnose.jsonl"), "rb") as fh:
            ref = fh.read()
        out2 = os.path.join(w, "scanout-mode-j4")
        r3 = run_scan(src, "--out", out2, "--jobs", "4", "--min-age", "0",
                      "--cache", os.path.join(w, "cache-mode-j4.sqlite3"))
        results.append(("scan: --jobs 4 run exits 0", r3.returncode == 0))
        with open(os.path.join(out2, "diagnose.jsonl"), "rb") as fh:
            results.append(("scan: --jobs 4 journal byte-identical to --jobs 1",
                            fh.read() == ref))
    except Exception as e:  # noqa: BLE001
        results.append((f"scan: mode revalidation ({e})", False))
    return [(n, ok) for n, ok, *_ in results]


def test_scan_par_ordered(w):
    """scan.py R-PAR #165 (fail-before): parallel workers commit in walk order.

    Fails on the pre-#165 code: `as_completed` commits in completion order, so a
    mid-scan kill journals whichever file finished first (a fast zeroed file),
    not the walk-first file. The ordered commit buffers completions and commits
    head-of-line first, so the crashed partial always holds the walk prefix and
    N=1 vs N=4 final journals stay byte-identical (journal + repair-list.csv).
    """
    results = []
    try:
        import shutil as _shutil
        src = os.path.join(w, "scanlib-par")
        os.makedirs(src, exist_ok=True)
        build = os.path.join(w, "scanbuild-par")
        os.makedirs(build, exist_ok=True)
        # Walk-first file is the slow one (real video decode); the rest are instant.
        _shutil.copy(fx_ok(build), os.path.join(src, "a_video.mp4"))
        for i in range(5):
            _shutil.copy(fx_zeroed(build), os.path.join(src, "z%d.mp4" % i))
        for p in sorted(os.listdir(src)):
            backdate(os.path.join(src, p))
        media_sorted = sorted(os.path.abspath(os.path.join(src, p)) for p in os.listdir(src))
        first = media_sorted[0]
        nocache = ["--no-cache"]
        out_crash = os.path.join(w, "scanout-par-crash")
        r = run_scan(src, "--out", out_crash, "--jobs", "6", "--min-age", "0", *nocache,
                     env={"REPAIR_TEST_CRASH_AFTER": "0"})
        results.append(("par: crash run dies mid-scan (rc=%d)" % r.returncode, r.returncode != 0))
        jl_crash = os.path.join(out_crash, "diagnose.jsonl")
        if not os.path.isfile(jl_crash):
            results.append(("par: partial journal kept after kill", False))
            return [(n, ok) for n, ok, *_ in results]
        with open(jl_crash, encoding="utf-8") as fh:
            partial = [json.loads(line) for line in fh if line.strip()]
        results.append(("par: partial holds exactly the 1st walk-order unit",
                        len(partial) == 1 and partial[0].get("path") == first))
        r = run_scan(src, "--out", out_crash, "--jobs", "6", "--min-age", "0", *nocache)
        results.append(("par: resume after kill exits 0", r.returncode == 0))
        if r.returncode != 0:
            return [(n, ok) for n, ok, *_ in results]
        with open(jl_crash, "rb") as fh:
            ref = fh.read()
        out1 = os.path.join(w, "scanout-par-j1")
        r1 = run_scan(src, "--out", out1, "--jobs", "1", "--min-age", "0", *nocache)
        results.append(("par: --jobs 1 run exits 0", r1.returncode == 0))
        out4 = os.path.join(w, "scanout-par-j4")
        r4 = run_scan(src, "--out", out4, "--jobs", "4", "--min-age", "0", *nocache)
        results.append(("par: --jobs 4 run exits 0", r4.returncode == 0))
        if r1.returncode != 0 or r4.returncode != 0:
            return [(n, ok) for n, ok, *_ in results]
        with open(os.path.join(out1, "diagnose.jsonl"), "rb") as fh:
            j1 = fh.read()
        with open(os.path.join(out4, "diagnose.jsonl"), "rb") as fh:
            j4 = fh.read()
        results.append(("par: --jobs 1 journal byte-identical to resumed", j1 == ref))
        results.append(("par: --jobs 4 journal byte-identical to --jobs 1", j4 == j1))
        with open(os.path.join(out1, "repair-list.csv"), "rb") as fh:
            csv1 = fh.read()
        with open(os.path.join(out4, "repair-list.csv"), "rb") as fh:
            results.append(("par: repair-list.csv byte-identical N=1 vs N=4", fh.read() == csv1))
        results.append(("par: progress counter + ETA on stderr (jobs 1)",
                        "repair scan [6/6]" in (r1.stderr or "") and "ETA" in (r1.stderr or "")))
        results.append(("par: progress counter + ETA on stderr (jobs 4)",
                        "repair scan [6/6]" in (r4.stderr or "") and "ETA" in (r4.stderr or "")))
        paths = [json.loads(line)["path"] for line in j1.splitlines() if line.strip()]
        results.append(("par: journal in walk order", paths == sorted(paths)))
    except Exception as e:  # noqa: BLE001
        results.append((f"par: ordered commit ({e})", False))
    return [(n, ok) for n, ok, *_ in results]


def test_scan_cache(w):
    """scan.py + shared cache: the 2nd run over an unchanged tree re-diagnoses 0 files."""
    results = []
    try:
        src = _scan_fixtures(w, "cache")
        out = os.path.join(w, "scanout-cache")
        cache = os.path.join(w, "cache-scan.sqlite3")
        r1 = run_scan(src, "--out", out, "--jobs", "2", "--min-age", "0", "--cache", cache)
        results.append(("scan: first run exits 0", r1.returncode == 0))
        if r1.returncode != 0:
            return results
        st1 = scan_stats(out)
        results.append(("scan: first run diagnosed 3 files", st1.get("diagnosed") == 3))
        # fresh --out, same cache: resume cannot help, the shared cache must
        out2 = os.path.join(w, "scanout-cache2")
        r2 = run_scan(src, "--out", out2, "--jobs", "2", "--min-age", "0", "--cache", cache)
        st2 = scan_stats(out2)
        results.append(("scan: second run exits 0", r2.returncode == 0))
        results.append(("scan: second run re-diagnoses 0 files (cache hits)",
                        st2.get("diagnosed") == 0 and st2.get("cache_hits") == 3))
        recs1 = scan_records(out)
        recs2 = scan_records(out2)
        same = [p for p in recs1 if p in recs2 and recs1[p].get("verdict") == recs2[p].get("verdict")
                and recs1[p].get("sha256") == recs2[p].get("sha256")]
        results.append(("scan: cached run keeps verdicts and hashes", len(same) == 3))
        results.append(("scan: cache file created", os.path.isfile(cache)))
    except Exception as e:  # noqa: BLE001
        results.append((f"scan: cache ({e})", False))
    return [(n, ok) for n, ok, *_ in results]


def test_scan_skips(w):
    """scan.py skips cloud placeholders and fresh (min-age) files before any read."""
    results = []
    try:
        src = os.path.join(w, "scanlib-skips")
        os.makedirs(src, exist_ok=True)
        import shutil as _shutil
        build = os.path.join(w, "scanbuild-skips")
        os.makedirs(build, exist_ok=True)
        _shutil.copy(fx_ok(build), os.path.join(src, "keep.mp4"))
        backdate(os.path.join(src, "keep.mp4"))
        stub = os.path.join(src, "cloud.mov")
        with open(stub, "wb") as fh:
            fh.truncate(50_000_000)  # sparse: size > 0, no blocks -> placeholder
        st = os.stat(stub)
        out = os.path.join(w, "scanout-skips")
        r = run_scan(src, "--out", out, "--jobs", "1", "--min-age", "10",
                     "--no-cache", "--fast")
        results.append(("scan: skips run exits 0", r.returncode == 0))
        if r.returncode != 0:
            return results
        recs = scan_records(out)
        stt = scan_stats(out)
        if st.st_size > 0 and getattr(st, "st_blocks", 1) == 0:
            ph = recs.get(os.path.abspath(stub), {})
            results.append(("scan: sparse stub skipped as placeholder",
                            ph.get("verdict") == "SKIPPED" and "placeholder" in ph.get("skip", "")))
            results.append(("scan: placeholder counted", stt.get("skipped_placeholder") == 1))
        else:
            print("SKIP  scan: filesystem materialises sparse files (no placeholder test)")
        fresh = os.path.join(src, "fresh.mp4")
        _shutil.copy(os.path.join(src, "keep.mp4"), fresh)  # mtime = now -> min-age
        r2 = run_scan(src, "--out", out, "--jobs", "1", "--min-age", "10", "--no-cache")
        recs2 = scan_records(out)
        fr = recs2.get(os.path.abspath(fresh), {})
        results.append(("scan: fresh file skipped by min-age",
                        fr.get("verdict") == "SKIPPED" and "min-age" in fr.get("skip", "")))
    except Exception as e:  # noqa: BLE001
        results.append((f"scan: skips ({e})", False))
    return [(n, ok) for n, ok, *_ in results]


def test_declutter_skip(w):
    """#638/#642: repair scan skip _declutter/ (and _sensivel/)."""
    results = []
    try:
        src = os.path.join(w, "scanlib-declskip")
        os.makedirs(src, exist_ok=True)
        build = os.path.join(w, "scanbuild-declskip")
        os.makedirs(build, exist_ok=True)
        base = fx_ok(build)
        for dst in (os.path.join(src, "ok.mp4"),
                    os.path.join(src, "_declutter", "junk.mp4"),
                    os.path.join(src, "_sensivel", "secret.mp4")):
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            shutil.copy(base, dst)
            backdate(dst)
        out = os.path.join(w, "scanout-declskip")
        r = run_scan(src, "--out", out, "--jobs", "1", "--min-age", "10",
                     "--no-cache", "--fast")
        results.append(("repair scan: _declutter skip run exits 0", r.returncode == 0))
        if r.returncode == 0:
            recs = scan_records(out)
            names = [os.path.relpath(p, src).replace("\\", "/") for p in recs]
            results.append(("repair scan: _declutter/_sensivel never listed",
                            any(n == "ok.mp4" for n in names)
                            and not any("_declutter" in n or "_sensivel" in n
                                        for n in names)))
    except Exception as e:  # noqa: BLE001
        results.append((f"repair scan _declutter skip ({e})", False))
    return results


def test_scan_win_placeholder(w):
    """#227: a file with Windows Cloud Files attributes is SKIPPED as a cloud
    placeholder before any read (diagnose.py never runs on it). The scan runs
    in-process with os.stat stubbed for the flagged file (attributes cannot be
    fabricated on a real file from a subprocess scan on Linux); diagnose
    invocations are recorded, so a broken gate that diagnosed the file cannot
    fake the pass. Fails on the previous scan.py (own dataless/sparse-only
    detector): the flagged file was diagnosed instead of skipped."""
    import importlib.util
    import types
    import unittest.mock as mock
    results = []
    try:
        src = os.path.join(w, "scanlib-winph")
        os.makedirs(src, exist_ok=True)
        import shutil as _shutil
        build = os.path.join(w, "scanbuild-winph")
        os.makedirs(build, exist_ok=True)
        _shutil.copy(fx_ok(build), os.path.join(src, "keep.mp4"))
        backdate(os.path.join(src, "keep.mp4"), 1200)
        cloud = os.path.join(src, "cloud.mov")
        _shutil.copy(fx_ok(build), cloud)
        backdate(cloud, 1200)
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

        spec = importlib.util.spec_from_file_location(
            "repair_scan_winph", os.path.join(os.path.dirname(SCAN), "scan.py"))
        sc = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(sc)
        diagnosed = []
        real_popen = subprocess.Popen

        def recording_popen(cmd, *a, **k):
            if isinstance(cmd, (list, tuple)):
                diagnosed.extend(c for c in cmd if isinstance(c, str)
                                 and os.path.realpath(c) in
                                 (cloud_real, os.path.realpath(os.path.join(src, "keep.mp4"))))
            return real_popen(cmd, *a, **k)

        out = os.path.join(w, "scanout-winph")
        with mock.patch("os.stat", side_effect=win_stat):
            with mock.patch.object(subprocess, "Popen", side_effect=recording_popen):
                with mock.patch.object(sys, "argv",
                                       ["scan.py", src, "--out", out, "--jobs", "1",
                                        "--min-age", "10", "--no-cache", "--fast"]):
                    sc.main()
        recs = scan_records(out)
        stt = scan_stats(out)
        ph = recs.get(os.path.abspath(cloud), {})
        results.append(("scan: Windows-flagged file skipped as placeholder",
                        ph.get("verdict") == "SKIPPED" and "placeholder" in ph.get("skip", "")))
        results.append(("scan: placeholder counted",
                        stt.get("skipped_placeholder") == 1))
        keep = recs.get(os.path.abspath(os.path.join(src, "keep.mp4")), {})
        results.append(("scan: settled file still diagnosed",
                        keep.get("verdict") == "OK"))
        results.append(("scan: diagnose never ran on the flagged file",
                        cloud_real not in [os.path.realpath(c) for c in diagnosed]
                        and os.path.realpath(os.path.join(src, "keep.mp4")) in
                        [os.path.realpath(c) for c in diagnosed]))
    except Exception as e:  # noqa: BLE001
        results.append((f"scan: Windows placeholder ({e})", False))
    return [(n, ok) for n, ok, *_ in results]


def test_argv_rejects_unknown(w):
    """diagnose.py and check_prereqs.sh reject unknown flags (DOC-AUDIT #186).

    Fails on the pre-fix code: diagnose.py silently ignored `--bogus`
    (a `--ful` typo passed with exit 0), like scan.py did before its own
    fix, and the doctor ignored any unknown option (exit 0)."""
    results = []
    try:
        src = fx_ok(w)
        for flag in ("--bogus", "--ful"):
            p = subprocess.run([sys.executable, "-I", DIAG, src, flag],
                               capture_output=True, text=True)
            results.append((f"diagnose: {flag} is rejected (exit 1)",
                            p.returncode == 1 and "unknown option" in (p.stdout + p.stderr)))
        p = subprocess.run([sys.executable, "-I", DIAG, src, "--json"],
                           capture_output=True, text=True)
        results.append(("diagnose: known flags still accepted",
                        p.returncode == 0 and json.loads(p.stdout)["verdict"] == "OK"))
        # explicit bash + forward slashes: on Windows a bare "bash" may resolve
        # to System32/bash.exe (the WSL launcher) and backslashes never survive
        # a POSIX shell (see media-convert doctor_test + test_doctor.py).
        import shutil as _shutil
        bash = _shutil.which("bash") or "bash"
        doc = DOCTOR.replace(os.sep, "/")
        p = subprocess.run([bash, doc, "--bogus"],
                           capture_output=True, text=True)
        results.append((f"doctor: unknown option exits non-zero (rc={p.returncode})",
                        p.returncode != 0 and "unknown option" in (p.stdout + p.stderr)))
        p = subprocess.run([bash, doc, "--json"],
                           capture_output=True, text=True)
        results.append((f"doctor: --json still works (rc={p.returncode})",
                        p.returncode in (0, 1) and p.stdout.strip().startswith("{")))
    except Exception as e:  # noqa: BLE001
        results.append((f"argv: rejects unknown ({e})", False))
    return [(n, ok) for n, ok, *_ in results]


def test_exit_code_contract(w):
    """SKILL exit-code contract (#330): diagnose missing the decoders exits 3
    without guessing; exercised behaviourally with an empty PATH."""
    results = []
    try:
        src = fx_ok(w)
        empty = os.path.join(w, "no-tools-bin")
        os.makedirs(empty, exist_ok=True)
        env = dict(os.environ)
        env["PATH"] = empty
        p = subprocess.run([sys.executable, "-I", DIAG, src, "--json"],
                           capture_output=True, text=True, env=env)
        results.append(("diagnose: missing ffmpeg/ffprobe exits 3",
                        p.returncode == 3
                        and "ffmpeg/ffprobe not found" in p.stderr))
    except Exception as e:  # noqa: BLE001
        results.append((f"diagnose missing decoder: {e}", False))
    return results


def test_replace_rejects_abbrev(w):
    """replace_original.py refuses abbreviated flags with exit 2 (#287).

    Fails on the pre-fix code: parse() stored any --token in opt and only
    acted on exact names, so `--dry-r` silently meant "do the real replace"
    and `--appl`-style typos were ignored instead of refused.
    """
    results = []
    try:
        rep = os.path.join(os.path.dirname(DIAG), "replace_original.py")
        args = ["ORIG", "FIXED", "--expect-sha256", "ab" * 32]
        for flag in ("--appl", "--dry-r", "--no-back", "--keep-mtim"):
            p = subprocess.run([sys.executable, "-I", rep] + args + [flag],
                               capture_output=True, text=True)
            results.append((f"replace: {flag} is refused with exit 2",
                            p.returncode == 2 and "unknown option" in (p.stdout + p.stderr),
                            (p.stdout + p.stderr)[-200:]))
        p = subprocess.run([sys.executable, "-I", rep] + args + ["--bogus"],
                           capture_output=True, text=True)
        results.append(("replace: --bogus is refused with exit 2",
                        p.returncode == 2 and "unknown option" in (p.stdout + p.stderr),
                        (p.stdout + p.stderr)[-200:]))
    except Exception as e:  # noqa: BLE001
        results.append((f"replace: rejects abbrev ({e})", False, ""))
    return [(n, ok) for n, ok, *_ in results]


def test_scan_includes_audio(w):
    """scan.py triages audio files instead of dropping them silently (DOC-AUDIT #186).

    Fails on the pre-fix code: an mp3/m4a next to a video never reached
    diagnose.py (no journal line, no SKIPPED line, no trace at all)."""
    results = []
    try:
        src = os.path.join(w, "scanlib-audio")
        os.makedirs(src, exist_ok=True)
        song = os.path.join(src, "song.mp3")
        sh(FF + ["-f", "lavfi", "-i", "sine=frequency=440:duration=1",
                 "-c:a", "libmp3lame", song])
        memo = os.path.join(src, "memo.m4a")
        sh(FF + ["-f", "lavfi", "-i", "sine=frequency=880:duration=1",
                 "-c:a", "aac", memo])
        for p in (song, memo):
            backdate(p)
        out = os.path.join(w, "scanout-audio")
        r = run_scan(src, "--out", out, "--jobs", "1", "--min-age", "0", "--no-cache")
        results.append(("scan: audio run exits 0", r.returncode == 0))
        if r.returncode != 0:
            return results
        recs = scan_records(out)
        for p in (song, memo):
            rec = recs.get(os.path.abspath(p), {})
            results.append((f"scan: {os.path.basename(p)} has a journal line",
                            bool(rec) and rec.get("verdict") not in (None, "SKIPPED")))
        st = scan_stats(out)
        results.append(("scan: audio files counted in total",
                        st.get("total") == 2 and st.get("diagnosed") == 2))
    except Exception as e:  # noqa: BLE001
        results.append((f"scan: audio ({e})", False))
    return [(n, ok) for n, ok, *_ in results]


def test_replace_from_jsonl(w):
    """replace_original.py --from-jsonl: a fresh OK line replaces; a stale sha is refused."""
    import hashlib
    results = []
    try:
        rep = os.path.join(os.path.dirname(DIAG), "replace_original.py")
        h = lambda p: hashlib.sha256(open(p, "rb").read()).hexdigest()  # noqa: E731
        d = os.path.join(w, "replace-jsonl")
        os.makedirs(d, exist_ok=True)
        # `?` is a glob char (quoting probe) but illegal in Windows names; `[1]` is both there.
        tricky = "clip with spaces?.mp4" if os.name != "nt" else "clip with spaces[1].mp4"
        orig = os.path.join(d, tricky)
        import shutil as _shutil
        build = os.path.join(w, "replacebuild-jsonl")
        os.makedirs(build, exist_ok=True)
        _shutil.copy(fx_vp9(build), orig)
        fixed = os.path.join(d, "clip_fixed.mp4")
        fix_incompatible(orig, fixed)
        backdate(fixed)
        r = run_scan(d, "--out", os.path.join(w, "scanout-jsonl"), "--jobs", "1",
                     "--min-age", "0", "--no-cache")
        results.append(("scan: fixture scan exits 0", r.returncode == 0))
        if r.returncode != 0:
            return results
        jl = os.path.join(w, "scanout-jsonl", "diagnose.jsonl")
        h0 = h(orig)
        run = lambda *a: subprocess.run([sys.executable, "-I", rep, *a],
                                        capture_output=True, text=True)
        p = run(orig, fixed, "--expect-sha256", h0, "--from-jsonl", jl, "--no-backup")
        try:
            info = json.loads(p.stdout.splitlines()[0]) if p.returncode == 0 else {}
        except (ValueError, IndexError):
            info = {}
        results.append(("replace: --from-jsonl replaces without re-decode",
                        p.returncode == 0 and h(orig) == h(fixed)
                        and info.get("verified_via", "").startswith("diagnose.jsonl")))
        # stale line: same path, wrong sha -> must refuse, original untouched
        h1 = h(orig)
        bad_lines = []
        with open(jl, encoding="utf-8") as fh:
            for line in fh:
                r_ = json.loads(line)
                if os.path.abspath(r_.get("path", "")) == os.path.abspath(fixed):
                    r_["sha256"] = "0" * 64
                bad_lines.append(json.dumps(r_))
        bad_jl = os.path.join(w, "stale.jsonl")
        open(bad_jl, "w").write("\n".join(bad_lines) + "\n")
        orig2 = os.path.join(d, "second.mp4")
        _shutil.copy(fx_vp9(build), orig2)
        p2 = run(orig2, fixed, "--expect-sha256", h(orig2), "--from-jsonl", bad_jl, "--no-backup")
        results.append(("replace: stale jsonl line is refused",
                        p2.returncode != 0 and h(orig2) != h(fixed)))
        _ = h1
    except Exception as e:  # noqa: BLE001
        results.append((f"replace: --from-jsonl ({e})", False))
    return [(n, ok) for n, ok, *_ in results]


def _gray_tiff(width, height, fill=0xFF):
    """Minimal valid uncompressed grayscale TIFF (stdlib only, byte-identical
    everywhere): header + one IFD + a single strip of `fill` bytes. Lets tests
    place real, decodable structure inside sampled windows without ffmpeg."""
    import struct as _st
    n = width * height
    ifd_off = 8
    strip_off = ifd_off + 2 + 9 * 12 + 4
    entries = [(256, 3, 1, width), (257, 3, 1, height), (258, 3, 1, 8),
               (259, 3, 1, 1), (262, 3, 1, 1), (273, 4, 1, strip_off),
               (277, 3, 1, 1), (278, 3, 1, height), (279, 4, 1, n)]
    out = bytearray(b"II*\x00" + _st.pack("<I", ifd_off))
    out += _st.pack("<H", len(entries))
    for tag, typ, cnt, val in entries:
        out += _st.pack("<HHII", tag, typ, cnt, val)
    out += _st.pack("<I", 0)
    out += bytes([fill]) * n
    assert len(out) == strip_off + n
    return bytes(out)


def test_fast_sampled_zero(w):
    """diagnose --fast on > 8 MiB stills with damage strictly outside the sampled
    windows (REPAIR-GATES #231).

    Fails on the pre-fix code, two ways: (a) the ZEROED band - a 12 MiB file
    that is 98.4% zeros with decodable structure planted inside the sampled
    windows reads 97.6% sampled, so the full pass says ZEROED (exact,
    pre-decode) while the fast pass decodes the zero strips and says OK;
    both verdicts are decoder-independent (uncompressed zeros always decode
    clean), so the divergence reproduces on every OS/toolchain. (b) the
    decode-skip path - a GIF with a zeroed region outside the sample
    (20% exact, ~2% sampled) skips the decode and says OK while the full
    pass reports DECODE_ERRORS (LZW damage; GIF has no optional checker like
    jpeginfo/pngcheck, so this shows with stock ffmpeg everywhere).
    """
    import importlib.util as _ilu
    results = []
    try:
        spec = _ilu.spec_from_file_location("media_repair_diagnose", DIAG)
        mod = _ilu.module_from_spec(spec)
        spec.loader.exec_module(mod)
        d = os.path.join(w, "fast-sampled")
        os.makedirs(d, exist_ok=True)

        def check(path, why):
            full = diagnose(path)
            fast = diagnose_fast(path)
            ok = fast["verdict"] == full["verdict"] and fast.get("fast_path") is True
            results.append(("fast sampled: %s (fast=%s full=%s)" % (why, fast["verdict"],
                            full["verdict"]), ok))
            return full, fast

        # (a) ZEROED band: 200 KiB of valid TIFF inside the samples, zeros elsewhere
        a = os.path.join(d, "gapzero.tif")
        size = 12 << 20
        island = _gray_tiff(500, 400)  # ~200 KiB of 0xFF strips + tiny header
        assert len(island) < 205 * 1024, len(island)
        buf = bytearray(size)
        buf[0:len(island)] = island
        for i in range(len(island), 200 * 1024):
            buf[i] = 0xFF
        open(a, "wb").write(bytes(buf))
        sampled_zr = mod.zero_ratio(a, size, sample=True)
        exact_zr = mod.zero_ratio(a, size, sample=False)
        results.append(("fast sampled: zeroed file exceeds the 8 MiB sample threshold",
                        size > mod._SAMPLE_TARGET))
        results.append(("fast sampled: sample below the ZEROED line (%.2f%%)" % (sampled_zr * 100),
                        sampled_zr < 0.98))
        results.append(("fast sampled: exact above it (%.2f%%)" % (exact_zr * 100),
                        exact_zr > 0.98))
        full_a, fast_a = check(a, "zeroed file: fast matches full")
        results.append(("fast sampled: full mode says ZEROED (%s)" % full_a["verdict"],
                        full_a["verdict"] == "ZEROED"))
        # (b) decode-skip path: GIF with a zeroed region outside the sample
        big = os.path.join(d, "noise.gif")
        sh(FF + ["-f", "lavfi", "-i", "nullsrc=size=640x480", "-frames:v", "60",
                 "-vf", "noise=alls=90:allf=t", big])
        size_b = os.path.getsize(big)
        results.append(("fast sampled: GIF exceeds the 8 MiB sample threshold",
                        size_b > mod._SAMPLE_TARGET))
        data = bytearray(open(big, "rb").read())
        spans = sorted(mod._sample_spans(big, size_b))
        pos = 0
        for off, n in spans:
            if off > pos:
                data[pos:off] = b"\x00" * (off - pos)
            pos = max(pos, off + n)
        if pos < size_b:
            data[pos:] = b"\x00" * (size_b - pos)
        open(big, "wb").write(bytes(data))
        results.append(("fast sampled: sample misses it (%.1f%%)"
                        % (mod.zero_ratio(big, size_b, sample=True) * 100),
                        mod.zero_ratio(big, size_b, sample=True) < 0.10))
        results.append(("fast sampled: exact sees it (%.1f%%)"
                        % (mod.zero_ratio(big, size_b, sample=False) * 100),
                        mod.zero_ratio(big, size_b, sample=False) > 0.10))
        _full_b, fast_b = check(big, "gap GIF: fast matches full")
        results.append(("fast sampled: suspect still is not decode-skipped",
                        fast_b.get("decode_skipped") is False))
    except Exception as e:  # noqa: BLE001
        results.append(("fast sampled zero (%s)" % e, False))
    return [(n, ok) for n, ok, *_ in results]


def test_replace_apple_gate(w):
    """replace_original --from-jsonl needs a line scanned under compatible flags (REPAIR-GATES #231).

    Fails on the pre-fix code: gate 1 accepts any fresh OK line, so --apple
    is silently dropped with --from-jsonl although SKILL.md step 7 promises
    it keeps applying (a non-AVFoundation repair would replace the original).
    """
    import hashlib
    results = []
    try:
        rep = os.path.join(os.path.dirname(DIAG), "replace_original.py")
        h = lambda p: hashlib.sha256(open(p, "rb").read()).hexdigest()  # noqa: E731
        d = os.path.join(w, "replace-apple")
        os.makedirs(d, exist_ok=True)
        import shutil as _shutil
        build = os.path.join(w, "replacebuild-apple")
        os.makedirs(build, exist_ok=True)
        fixed = os.path.join(d, "clip_fixed.mp4")
        _shutil.copy(fx_vp9(build), os.path.join(d, "clip.mp4"))
        fix_incompatible(os.path.join(d, "clip.mp4"), fixed)
        run = lambda *a: subprocess.run([sys.executable, "-I", rep, *a],  # noqa: E731
                                        capture_output=True, text=True)
        r = run_scan(d, "--out", os.path.join(w, "scanout-apple1"), "--jobs", "1",
                     "--min-age", "0", "--no-cache")
        results.append(("apple gate: plain scan exits 0", r.returncode == 0))
        if r.returncode != 0:
            return results
        jl1 = os.path.join(w, "scanout-apple1", "diagnose.jsonl")
        # sanity: matching flags still replace without re-decode
        orig1 = os.path.join(d, "first.mp4")
        _shutil.copy(fx_vp9(build), orig1)
        h0 = h(orig1)
        p = run(orig1, fixed, "--expect-sha256", h0, "--from-jsonl", jl1, "--no-backup")
        results.append(("apple gate: --from-jsonl replaces when flags match",
                        p.returncode == 0 and h(orig1) == h(fixed)))
        # the same journal line must NOT vouch for an --apple replace
        orig2 = os.path.join(d, "second.mp4")
        _shutil.copy(fx_vp9(build), orig2)
        h2 = h(orig2)
        p = run(orig2, fixed, "--expect-sha256", h2, "--apple",
                "--from-jsonl", jl1, "--no-backup")
        results.append(("apple gate: non---apple line refused with --apple",
                        p.returncode != 0 and h(orig2) == h2
                        and "--apple" in (p.stderr or "")))
        # a journal scanned WITH --apple vouches for an --apple replace
        r = run_scan(d, "--out", os.path.join(w, "scanout-apple2"), "--jobs", "1",
                     "--min-age", "0", "--no-cache", "--apple")
        results.append(("apple gate: --apple scan exits 0", r.returncode == 0))
        if r.returncode != 0:
            return [(n, ok) for n, ok, *_ in results]
        jl2 = os.path.join(w, "scanout-apple2", "diagnose.jsonl")
        orig3 = os.path.join(d, "third.mp4")
        _shutil.copy(fx_vp9(build), orig3)
        p = run(orig3, fixed, "--expect-sha256", h(orig3), "--apple",
                "--from-jsonl", jl2, "--no-backup")
        results.append(("apple gate: --apple line accepted with --apple",
                        p.returncode == 0 and h(orig3) == h(fixed)))
        # a hand-made modeless line vouches for nothing
        modeless = []
        with open(jl1, encoding="utf-8") as fh:
            for line in fh:
                rec = json.loads(line)
                if os.path.abspath(rec.get("path", "")) == os.path.abspath(fixed):
                    rec.pop("mode", None)
                    rec.pop("apple", None)
                modeless.append(json.dumps(rec))
        bad_jl = os.path.join(w, "modeless.jsonl")
        open(bad_jl, "w", encoding="utf-8").write("\n".join(modeless) + "\n")
        orig4 = os.path.join(d, "fourth.mp4")
        _shutil.copy(fx_vp9(build), orig4)
        h4 = h(orig4)
        p = run(orig4, fixed, "--expect-sha256", h4, "--from-jsonl", bad_jl, "--no-backup")
        results.append(("apple gate: modeless line refused",
                        p.returncode != 0 and h(orig4) == h4))
    except Exception as e:  # noqa: BLE001
        results.append(("apple gate (%s)" % e, False))
    return [(n, ok) for n, ok, *_ in results]


def test_scan_reusable_identity(w):
    """scan.py journal reuse needs file identity + tool versions (REPAIR-GATES #231).

    Fails on the pre-fix code twice: a decoder upgrade (tampered tools line)
    is reused instead of re-diagnosed, and a same-size same-mtime content
    swap keeps its stale OK verdict.
    """
    results = []
    try:
        import shutil as _shutil
        src = os.path.join(w, "scanlib-ident")
        os.makedirs(src, exist_ok=True)
        build = os.path.join(w, "scanbuild-ident")
        os.makedirs(build, exist_ok=True)
        clip = os.path.join(src, "keep.mp4")
        _shutil.copy(fx_ok(build), clip)
        out = os.path.join(w, "scanout-ident")
        nocache = ["--no-cache"]
        r1 = run_scan(src, "--out", out, "--jobs", "1", "--min-age", "0", *nocache)
        results.append(("ident: first scan exits 0", r1.returncode == 0))
        if r1.returncode != 0:
            return [(n, ok) for n, ok, *_ in results]
        st = os.stat(clip)
        rec = scan_records(out).get(os.path.abspath(clip), {})
        results.append(("ident: journal carries identity + tool versions",
                        rec.get("verdict") == "OK"
                        and rec.get("ctime_ns") == st.st_ctime_ns
                        and rec.get("ino") == st.st_ino
                        and rec.get("dev") == st.st_dev
                        and isinstance(rec.get("tools"), dict)
                        and "ffmpeg" in rec.get("tools")))
        # (a) decoder upgrade: a tampered tools line must re-diagnose
        jl = os.path.join(out, "diagnose.jsonl")
        tampered = []
        with open(jl, encoding="utf-8") as fh:
            for line in fh:
                r_ = json.loads(line)
                if isinstance(r_.get("tools"), dict):
                    r_["tools"] = dict(r_.get("tools"), ffmpeg="ffmpeg version 0.0-fake")
                tampered.append(json.dumps(r_))
        open(jl, "w", encoding="utf-8").write("\n".join(tampered) + "\n")
        r2 = run_scan(src, "--out", out, "--jobs", "1", "--min-age", "0", *nocache)
        st2 = scan_stats(out)
        results.append(("ident: decoder upgrade re-diagnoses (no stale reuse)",
                        r2.returncode == 0 and st2.get("diagnosed") == 1
                        and st2.get("reused") == 0))
        # (b) same-size same-mtime swap (delete + recreate: new inode/ctime on
        # every OS - in-place overwrite keeps both on Windows) must re-diagnose
        size, atime_ns, mtime_ns = st.st_size, st.st_atime_ns, st.st_mtime_ns
        os.remove(clip)
        with open(clip, "wb") as fh:
            fh.write(b"\x00" * size)
        os.utime(clip, ns=(atime_ns, mtime_ns))
        r3 = run_scan(src, "--out", out, "--jobs", "1", "--min-age", "0", *nocache)
        rec3 = scan_records(out).get(os.path.abspath(clip), {})
        st3 = scan_stats(out)
        results.append(("ident: same-size same-mtime swap re-diagnosed, not reused",
                        r3.returncode == 0 and st3.get("diagnosed") == 1
                        and rec3.get("verdict") == "ZEROED"))
    except Exception as e:  # noqa: BLE001
        results.append(("ident: reuse identity (%s)" % e, False))
    return [(n, ok) for n, ok, *_ in results]


def _toolbin_without(w, tool):
    """Env whose PATH has only ffmpeg/ffprobe symlinks when `tool` is installed.

    Optional diagnostic helpers (jpeginfo) add a finding to every JPEG, which
    would prevent the --fast decode skip the #458 gate test needs."""
    if os.name == "nt" or not shutil.which(tool):
        return None
    d = os.path.join(w, "toolbin-no-" + tool)
    os.makedirs(d, exist_ok=True)
    try:
        for exe in ("ffmpeg", "ffprobe"):
            src = shutil.which(exe)
            if not src:
                return None
            dst = os.path.join(d, exe)
            if not os.path.exists(dst):
                os.symlink(src, dst)
    except OSError:
        return None
    env = dict(os.environ)
    env["PATH"] = d
    return env


def test_diagnose_heic_avif(w):
    """HEIC/HEIF/AVIF stills must sniff by ftyp brand (#455).

    Fails on origin/main: sniff() returns "mp4" for any ftyp, so synthetic
    ftyp heic/avif + meta + mdat get MISSING_INDEX, an extension-mismatch
    finding and untrunc advice, and a real -brand heic sample gets the false
    extension finding."""
    import importlib.util as _ilu
    import struct as _st
    results = []
    try:
        spec = _ilu.spec_from_file_location("media_repair_diagnose_heic", DIAG)
        mod = _ilu.module_from_spec(spec)
        spec.loader.exec_module(mod)
        results.append(("heic/avif: avif is in STILL_SIGS", "avif" in mod.STILL_SIGS))
        d = os.path.join(w, "heic-avif")
        os.makedirs(d, exist_ok=True)

        def box(typ, payload=b""):
            return _st.pack(">I", len(payload) + 8) + typ + payload

        def ftyp(major, compat):
            return box(b"ftyp", major + b"\x00\x00\x00\x00" + compat)

        samples = [
            ("synth_heic.HEIC", "heic", ftyp(b"heic", b"mif1heic")),
            ("synth_heif.heif", "heic", ftyp(b"mif1", b"mif1heic")),
            ("synth_avif.avif", "avif", ftyp(b"avif", b"avifmif1miaf")),
        ]
        for leaf, want_sig, head in samples:
            p = os.path.join(d, leaf)
            open(p, "wb").write(head + box(b"meta", b"\x00" * 16)
                                + box(b"mdat", b"\x00" * 64))
            got = diagnose(p)
            findings = " | ".join(got.get("findings", []))
            steps = " | ".join(got.get("next_steps", []))
            ok = (got.get("signature") == want_sig
                  and got.get("verdict") != "MISSING_INDEX"
                  and "does not match content" not in findings
                  and "untrunc" not in steps)
            results.append(("heic/avif: %s sniff=%s verdict=%s%s" % (
                leaf, got.get("signature"), got.get("verdict"),
                "" if ok else " findings=%s steps=%s" % (findings, steps)), ok))
        for leaf, major in (("plain_isom.mp4", b"isom"), ("plain_qt.mov", b"qt  ")):
            p = os.path.join(d, leaf)
            open(p, "wb").write(ftyp(major, b"isomiso2") + box(b"mdat", b"\x00" * 64))
            got = diagnose(p)
            results.append(("heic/avif: %s without moov stays MISSING_INDEX" % leaf,
                            got.get("signature") == "mp4"
                            and got.get("verdict") == "MISSING_INDEX"))
        enc = subprocess.run(["ffmpeg", "-hide_banner", "-encoders"],
                             capture_output=True, text=True)
        if "libx265" not in (enc.stdout or ""):
            results.append(("heic/avif: real ffmpeg -brand heic (skipped: no libx265)", None))
        else:
            real = os.path.join(d, "real_heic.heic")
            sh(FF + ["-f", "lavfi", "-i", "testsrc2=size=1280x720", "-frames:v", "1",
                     "-c:v", "libx265", "-crf", "18", "-f", "mp4",
                     "-brand", "heic", real])
            got = diagnose(real)
            fast = diagnose_fast(real)
            results.append(("heic/avif: real -brand heic signature=heic verdict=OK",
                            got.get("signature") == "heic"
                            and got.get("verdict") == "OK"
                            and not any("does not match content" in f or "extension" in f
                                        for f in got.get("findings", []))))
            results.append(("heic/avif: real -brand heic fast path skips decode",
                            fast.get("signature") == "heic"
                            and fast.get("verdict") == "OK"
                            and fast.get("decode_skipped") is True))
    except Exception as e:  # noqa: BLE001
        results.append(("heic/avif (%s)" % e, False))
    return results


def test_backup_collision(w):
    """Same-second backups of same-basename originals must never collide (#456).

    Fails on origin/main: the second copy2 overwrote `<stamp>__photo.jpg`
    (one backup left holding orig-two) and both log lines named the same file."""
    import contextlib
    import datetime as _dt
    import hashlib
    import importlib.util as _ilu
    import io
    import types
    results = []
    try:
        rep = os.path.join(os.path.dirname(DIAG), "replace_original.py")
        spec = _ilu.spec_from_file_location("media_repair_replace_collision", rep)
        mod = _ilu.module_from_spec(spec)
        spec.loader.exec_module(mod)
        fixed_dt = _dt.datetime(2026, 12, 20, 0, 23, 40)

        class _FixedNow:
            def now(self, tz=None):
                return fixed_dt

        mod.datetime = types.SimpleNamespace(datetime=_FixedNow())
        stamp = "20261220-002340"
        d = os.path.join(w, "backup-collision")
        os.makedirs(d, exist_ok=True)
        fixed = os.path.join(d, "fixed.jpg")
        sh(FF + ["-f", "lavfi", "-i", "testsrc2=size=64x64", "-frames:v", "1",
                 "-q:v", "2", fixed])
        h = lambda p: hashlib.sha256(open(p, "rb").read()).hexdigest()  # noqa: E731

        def call(args):
            old = sys.argv
            sys.argv = [rep] + list(args)
            out, err = io.StringIO(), io.StringIO()
            try:
                with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                    mod.main()
                rc = 0
            except SystemExit as exc:
                rc = exc.code if isinstance(exc.code, int) else 1
            finally:
                sys.argv = old
            return rc, out.getvalue(), err.getvalue()

        bk = os.path.join(d, "bk")
        rows = []
        for idx, content in enumerate((b"orig-one", b"orig-two"), 1):
            cdir = os.path.join(d, "c%d" % idx)
            os.makedirs(cdir, exist_ok=True)
            orig = os.path.join(cdir, "photo.jpg")
            open(orig, "wb").write(content)
            rc, out, err = call([orig, fixed, "--expect-sha256", h(orig),
                                 "--backup-dir", bk])
            rec = {}
            try:
                rec = json.loads(out.splitlines()[0])
            except (ValueError, IndexError):
                pass
            rows.append((orig, content, rec.get("backup"), rc, err))
        results.append(("backup collision: both replacements succeed",
                        all(r[3] == 0 for r in rows)))
        paths = [r[2] for r in rows]
        results.append(("backup collision: two distinct backup paths",
                        all(paths) and len(set(paths)) == 2))
        results.append(("backup collision: each backup holds its own original",
                        all(r[2] and os.path.isfile(r[2])
                            and open(r[2], "rb").read() == r[1] for r in rows)))
        logp = os.path.join(bk, "replace-log.jsonl")
        lines = []
        if os.path.isfile(logp):
            with open(logp, encoding="utf-8") as fh:
                lines = [json.loads(x) for x in fh if x.strip()]
        results.append(("backup collision: log lines name different backups",
                        len(lines) == 2
                        and lines[0].get("backup") != lines[1].get("backup")
                        and all(os.path.isfile(x.get("backup") or "") for x in lines)))
        # an existing backup with the exact expected name is never modified
        bk2 = os.path.join(d, "bk2")
        os.makedirs(bk2, exist_ok=True)
        sentinel = os.path.join(bk2, stamp + "__photo.jpg")
        open(sentinel, "wb").write(b"older-backup")
        c3 = os.path.join(d, "c3")
        os.makedirs(c3, exist_ok=True)
        orig3 = os.path.join(c3, "photo.jpg")
        open(orig3, "wb").write(b"orig-three")
        rc3, out3, err3 = call([orig3, fixed, "--expect-sha256", h(orig3),
                                "--backup-dir", bk2])
        rec3 = {}
        try:
            rec3 = json.loads(out3.splitlines()[0])
        except (ValueError, IndexError):
            pass
        newb = rec3.get("backup") or ""
        results.append(("backup collision: existing backup untouched, new path chosen",
                        rc3 == 0 and newb != sentinel and os.path.isfile(newb)
                        and open(sentinel, "rb").read() == b"older-backup"
                        and open(newb, "rb").read() == b"orig-three"))
    except Exception as e:  # noqa: BLE001
        results.append(("backup collision (%s)" % e, False))
    return results


def test_nonutf8_names(w):
    """Non-UTF-8 file names must not abort scan or replace (#457).

    Fails on origin/main: journal append raises UnicodeEncodeError (scan exits
    with a traceback, no reports) and replace_original crashes after the swap,
    before the replace-log line."""
    import hashlib
    results = []
    if os.name == "nt":
        return [("non-UTF-8 names: skipped on Windows (NTFS names are Unicode)", None)]
    try:
        d = os.path.join(w, "nonutf8")
        os.makedirs(d, exist_ok=True)
        healthy = os.path.join(d, "healthy.jpg")
        sh(FF + ["-f", "lavfi", "-i", "testsrc2=size=64x64", "-frames:v", "1",
                 "-q:v", "2", healthy])
        src = os.path.join(w, "nonutf8-lib")
        os.makedirs(src, exist_ok=True)
        ok_src = os.path.join(src, "ok.jpg")
        shutil.copy(healthy, ok_src)
        raw_path = os.path.join(os.fsencode(src), b"caf\xe9.jpg")
        try:
            shutil.copy(healthy, raw_path)
        except OSError as exc:
            return [("non-UTF-8 names: skipped (filesystem rejects non-UTF-8 names: %s)"
                     % (exc.strerror or exc), None)]
        backdate(ok_src)
        backdate(os.fsdecode(raw_path))
        out = os.path.join(w, "nonutf8-out")
        cache = os.path.join(w, "nonutf8-cache.sqlite3")
        args = [os.fsdecode(src), "--out", out, "--jobs", "1", "--min-age", "0",
                "--cache", cache]
        r1 = run_scan(*args)
        results.append(("non-UTF-8: scan exits 0", r1.returncode == 0))
        if r1.returncode != 0:
            results.append(("non-UTF-8: scan stderr (%s)" % (r1.stderr or "")[-200:], False))
            return results
        jl = os.path.join(out, "diagnose.jsonl")
        recs = []
        try:
            with open(jl, encoding="utf-8") as fh:
                recs = [json.loads(x) for x in fh if x.strip()]
        except (OSError, ValueError) as exc:
            results.append(("non-UTF-8: journal parseable as UTF-8 JSON (%s)" % exc, False))
        else:
            results.append(("non-UTF-8: journal has both lines",
                            len(recs) == 2
                            and all(x.get("verdict") not in (None, "ERROR") for x in recs)))
        results.append(("non-UTF-8: surrogate path preserved in journal",
                        os.fsdecode(raw_path) in {x.get("path") for x in recs}))
        results.append(("non-UTF-8: reports written",
                        all(os.path.isfile(os.path.join(out, n)) for n in
                            ("stats.json", "summary.txt", "repair-list.csv"))))
        try:
            st1 = scan_stats(out)
            with open(jl, "rb") as fh:
                j1 = fh.read()
            with open(os.path.join(out, "repair-list.csv"), "rb") as fh:
                rl1 = fh.read()
        except Exception as exc:  # noqa: BLE001
            results.append(("non-UTF-8: read run-1 outputs (%s)" % exc, False))
            return results
        r2 = run_scan(*args)
        results.append(("non-UTF-8: second scan (resume) exits 0", r2.returncode == 0))
        st2, j2, rl2 = {}, b"", b""
        if r2.returncode == 0:
            st2 = scan_stats(out)
            with open(jl, "rb") as fh:
                j2 = fh.read()
            with open(os.path.join(out, "repair-list.csv"), "rb") as fh:
                rl2 = fh.read()
        results.append(("non-UTF-8: resume reuses both lines",
                        st1.get("diagnosed") == 2 and st2.get("reused") == 2
                        and st2.get("diagnosed") == 0))
        results.append(("non-UTF-8: resume outputs byte-identical", j1 == j2 and rl1 == rl2))
        # replace_original on a raw 0xe9 original name
        rep = os.path.join(os.path.dirname(DIAG), "replace_original.py")
        rdir = os.path.join(w, "nonutf8-replace")
        os.makedirs(rdir, exist_ok=True)
        orig_raw = os.path.join(os.fsencode(rdir), b"caf\xe9.jpg")
        orig_bytes = b"original-bytes-" + open(healthy, "rb").read()
        open(orig_raw, "wb").write(orig_bytes)
        fixed = os.path.join(rdir, "fixed.jpg")
        shutil.copy(healthy, fixed)
        p = subprocess.run([sys.executable, "-I", rep, os.fsdecode(orig_raw), fixed,
                            "--expect-sha256", hashlib.sha256(orig_bytes).hexdigest()],
                           capture_output=True, text=True, encoding="utf-8",
                           errors="replace")
        results.append(("non-UTF-8: replace exits 0 and prints REPLACED",
                        p.returncode == 0 and "REPLACED:" in (p.stdout or "")))
        logp = os.path.join(rdir, "media-repair-backup", "replace-log.jsonl")
        rec, parse_ok = {}, False
        try:
            with open(logp, encoding="utf-8") as fh:
                rec = json.loads(fh.readline())
            parse_ok = True
        except (OSError, ValueError):
            parse_ok = False
        results.append(("non-UTF-8: replace-log has one parseable line",
                        parse_ok
                        and rec.get("original") == os.path.abspath(os.fsdecode(orig_raw))))
        backup = rec.get("backup") if isinstance(rec, dict) else None
        results.append(("non-UTF-8: backup verified and original now FIXED",
                        bool(backup) and os.path.isfile(backup)
                        and open(backup, "rb").read() == orig_bytes
                        and open(orig_raw, "rb").read() == open(fixed, "rb").read()))
    except Exception as e:  # noqa: BLE001
        results.append(("non-UTF-8 names (%s)" % e, False))
    return results


def test_fast_jsonl_gate(w):
    """--from-jsonl must reject an OK line whose decode was skipped (#458).

    Fails on origin/main: jsonl_verdict accepted a fresh --fast still line
    (decode_skipped true), replacing a healthy original with a corrupt JPEG
    whose full diagnose is DECODE_ERRORS."""
    import hashlib
    results = []
    try:
        d = os.path.join(w, "fast-jsonl")
        os.makedirs(d, exist_ok=True)
        base = os.path.join(d, "base.jpg")
        sh(FF + ["-f", "lavfi", "-i", "testsrc2=size=320x240", "-frames:v", "1",
                 "-q:v", "2", base])
        data = open(base, "rb").read()
        i, sos = 2, None
        while i + 4 <= len(data):
            if data[i] != 0xFF:
                i += 1
                continue
            m = data[i + 1]
            if m in (0xD8, 0xD9, 0x01) or 0xD0 <= m <= 0xD7:
                i += 2
                continue
            seglen = int.from_bytes(data[i + 2:i + 4], "big")
            if m == 0xDA:
                sos = i + 2 + seglen
                break
            i += 2 + seglen
        env = _toolbin_without(w, "jpeginfo")

        def diag_env(path, fast):
            cmd = [sys.executable, "-I", DIAG, path, "--json"]
            if fast:
                cmd.append("--fast")
            pr = subprocess.run(cmd, capture_output=True, text=True, env=env)
            return json.loads(pr.stdout)

        bad_bytes, full = None, {}
        if sos is not None:
            for frac in (0.6, 0.55, 0.65, 0.5, 0.7):
                start = int(sos + (len(data) - 2 - sos) * frac)
                if start + 300 >= len(data) - 2:
                    continue
                cand = bytearray(data)
                for k in range(300):
                    cand[start + k] ^= 0xFF
                cp = os.path.join(d, "candidate.jpg")
                open(cp, "wb").write(cand)
                full = diag_env(cp, False)
                fast = diag_env(cp, True)
                if (full.get("verdict") == "DECODE_ERRORS"
                        and all(str(f).startswith("decoder")
                                for f in full.get("findings", []))
                        and fast.get("verdict") == "OK"
                        and fast.get("decode_skipped") is True
                        and (full.get("zero_ratio") or 0) < 0.05):
                    bad_bytes = bytes(cand)
                    break
        results.append(("fast-jsonl: built corrupt JPEG that --fast skips decoding",
                        bad_bytes is not None and full.get("verdict") == "DECODE_ERRORS"))
        if bad_bytes is None:
            return results
        scan_dir = os.path.join(w, "fast-jsonl-scan")
        os.makedirs(scan_dir, exist_ok=True)
        fixed = os.path.join(scan_dir, "photo_fixed.jpg")
        open(fixed, "wb").write(bad_bytes)
        backdate(fixed)
        out = os.path.join(w, "fast-jsonl-out")
        r = run_scan(scan_dir, "--out", out, "--jobs", "1", "--min-age", "0",
                     "--no-cache", "--fast", env=env)
        results.append(("fast-jsonl: --fast scan exits 0", r.returncode == 0))
        if r.returncode != 0:
            results.append(("fast-jsonl: scan stderr (%s)" % (r.stderr or "")[-200:], False))
            return results
        rec = scan_records(out).get(os.path.abspath(fixed), {})
        results.append(("fast-jsonl: journal has OK line with decode_skipped true",
                        rec.get("verdict") == "OK" and rec.get("decode_skipped") is True
                        and rec.get("mode") == "fast"))
        orig_dir = os.path.join(w, "fast-jsonl-replace")
        os.makedirs(orig_dir, exist_ok=True)
        orig = os.path.join(orig_dir, "photo.jpg")
        shutil.copy(base, orig)
        orig_bytes = open(orig, "rb").read()
        rep = os.path.join(os.path.dirname(DIAG), "replace_original.py")
        jl = os.path.join(out, "diagnose.jsonl")
        bk = os.path.join(w, "fast-jsonl-backup")
        p = subprocess.run([sys.executable, "-I", rep, orig, fixed,
                            "--expect-sha256", hashlib.sha256(orig_bytes).hexdigest(),
                            "--from-jsonl", jl, "--backup-dir", bk],
                           capture_output=True, text=True)
        err = (p.stderr or "").lower()
        results.append(("fast-jsonl: --from-jsonl refuses skipped decode (exit 1)",
                        p.returncode == 1 and "decode" in err and "skipped" in err))
        results.append(("fast-jsonl: refusal leaves ORIGINAL and backup untouched",
                        open(orig, "rb").read() == orig_bytes
                        and not os.path.isdir(bk)))
        # a real decoded OK line (scan without --fast) still replaces as before
        decoded_dir = os.path.join(w, "fast-jsonl-decoded")
        os.makedirs(decoded_dir, exist_ok=True)
        fixed2 = os.path.join(decoded_dir, "good_fixed.jpg")
        sh(FF + ["-f", "lavfi", "-i", "testsrc2=size=64x64", "-frames:v", "1",
                 "-q:v", "2", fixed2])
        backdate(fixed2)
        out2 = os.path.join(w, "fast-jsonl-out2")
        r2 = run_scan(decoded_dir, "--out", out2, "--jobs", "1", "--min-age", "0",
                      "--no-cache")
        rec2 = scan_records(out2).get(os.path.abspath(fixed2), {}) if r2.returncode == 0 else {}
        results.append(("fast-jsonl: default scan journals OK without decode_skipped",
                        r2.returncode == 0 and rec2.get("verdict") == "OK"
                        and "decode_skipped" not in rec2))
        if r2.returncode == 0:
            orig2 = os.path.join(decoded_dir, "orig2.jpg")
            shutil.copy(base, orig2)
            p2 = subprocess.run(
                [sys.executable, "-I", rep, orig2, fixed2,
                 "--expect-sha256", hashlib.sha256(open(orig2, "rb").read()).hexdigest(),
                 "--from-jsonl", os.path.join(out2, "diagnose.jsonl"), "--no-backup"],
                capture_output=True, text=True)
            results.append(("fast-jsonl: decoded OK line still replaces",
                            p2.returncode == 0
                            and open(orig2, "rb").read() == open(fixed2, "rb").read()))
    except Exception as e:  # noqa: BLE001
        results.append(("fast-jsonl gate (%s)" % e, False))
    return results


def test_decode_false_positive_571(w):
    """#571: only real decoder failures are DECODE_ERRORS; decode_lines stored.

    Fail-before: origin/main counts every ffmpeg stderr line as an error, so
    the null-muxer dts warning (multi-stream HEVC), the JPEG `[mjpeg] overread`
    with exit 0 and SOI/EOI, and the HEIC alphamerge probe artifact all become
    DECODE_ERRORS; no decode_lines field exists in the record.
    """
    import contextlib
    import csv
    import importlib.util as _ilu
    import io
    import struct as _st
    results = []
    d = os.path.join(w, "decode-fp-571")
    os.makedirs(d, exist_ok=True)
    try:
        spec = _ilu.spec_from_file_location("media_repair_diagnose_571", DIAG)
        mod = _ilu.module_from_spec(spec)
        spec.loader.exec_module(mod)

        # 1) multi-stream HEVC with equal consecutive dts -> only [null @] noise
        enc = subprocess.run(["ffmpeg", "-hide_banner", "-encoders"],
                             capture_output=True, text=True)
        multi = None
        if "libx265" not in (enc.stdout or ""):
            results.append(("571 hevc dts noise: skipped (no libx265)", None))
        else:
            dup = os.path.join(d, "dup_hevc.mp4")
            sh(FF + ["-f", "lavfi", "-i", "testsrc2=size=160x120:rate=10:duration=2",
                     "-vf", "setpts='if(gte(N,10),PTS-0.1/TB,PTS)'",
                     "-fps_mode", "passthrough", "-c:v", "libx265",
                     "-x265-params", "log-level=error", "-pix_fmt", "yuv420p",
                     "-tag:v", "hvc1", dup])
            multi = os.path.join(d, "multi_hevc.mp4")
            sh(FF + ["-i", dup, "-i", dup, "-i", dup, "-i", dup,
                     "-map", "0:v", "-map", "1:v", "-map", "2:v", "-map", "3:v",
                     "-c", "copy", multi])
            got = diagnose(multi)
            fast = diagnose_fast(multi)
            lines = " | ".join(got.get("decode_lines", []))
            ok = (got.get("verdict") == "OK" and fast.get("verdict") == "OK"
                  and got.get("decode_error_lines") == 0
                  and got.get("decode_benign_lines", 0) > 0
                  and "non monotonically increasing dts" in lines
                  and got.get("decode_class") == "informational")
            results.append(("571 hevc dts noise: OK informational, fast/full parity", ok))

        # 2) JPEG overread: exit 0 with SOI at start and EOI at end
        base = os.path.join(d, "base.jpg")
        sh(FF + ["-f", "lavfi", "-i", "testsrc2=size=320x240", "-frames:v", "1",
                 "-q:v", "2", base])
        raw = open(base, "rb").read()
        over = None
        for cut_n in (5, 20, 500, 1000):
            cp = os.path.join(d, "overread.jpg")
            open(cp, "wb").write(raw[:-2 - cut_n] + raw[-2:])
            pr = subprocess.run(["ffmpeg", "-nostdin", "-hide_banner", "-v", "error",
                                 "-err_detect", "crccheck+bitstream+buffer",
                                 "-i", cp, "-f", "null", "-"],
                                capture_output=True, text=True)
            err = pr.stderr or ""
            if (pr.returncode == 0 and "overread" in err
                    and "error" not in err.replace("overread", "")):
                over = cp
                break
        if over is None:
            results.append(("571 jpeg overread: skipped (ffmpeg did not emit overread)", None))
        else:
            got = diagnose(over)
            fast = diagnose_fast(over)
            lines = " | ".join(got.get("decode_lines", []))
            ok = (got.get("verdict") == "OK" and fast.get("verdict") == "OK"
                  and got.get("decode_error_lines") == 0
                  and got.get("decode_benign_lines", 0) > 0
                  and "overread" in lines
                  and "decoder noise (informational" in " | ".join(got.get("findings", [])))
            results.append(("571 jpeg overread exit0 SOI/EOI: OK informational", ok))
            trail = os.path.join(d, "overread_trailing.jpg")
            open(trail, "wb").write(raw[:-2 - 5] + raw[-2:] + b"\x00")
            real_t, benign_t, _ = mod.classify_decode_lines(
                ["[mjpeg @ 0xADDR] overread 8"], 0, "jpeg", trail)
            results.append(("571 jpeg overread without EOI at end stays DECODE_ERRORS",
                            bool(real_t) and not benign_t))
            real_r, benign_r, _ = mod.classify_decode_lines(
                ["[mjpeg @ 0xADDR] overread 8"], 1, "jpeg", over)
            results.append(("571 jpeg overread with non-zero exit stays DECODE_ERRORS",
                            bool(real_r) and not benign_r))

        # 3) HEIC alphamerge aux layer 1px off: retry with -map 0:v:0
        def box(typ, payload=b""):
            return _st.pack(">I", len(payload) + 8) + typ + payload

        heic = os.path.join(d, "aux_layer.heic")
        open(heic, "wb").write(
            box(b"ftyp", b"heic\x00\x00\x00\x00mif1heic")
            + box(b"meta", b"\x00" * 16) + box(b"mdat", b"\x00" * 64))
        probe_json = json.dumps({
            "streams": [{"index": 0, "codec_type": "video", "codec_name": "hevc",
                         "width": 2738, "height": 3650}],
            "format": {"format_name": "mov,mp4,m4a,3gp,3g2,mj2", "duration": "0.04"}})

        def run_stub(retry_err=""):
            calls = []

            def fake_run(cmd, timeout=600):
                calls.append(list(cmd))
                if cmd and cmd[0] == "ffprobe":
                    return 0, probe_json, ""
                if "-map" in cmd and "0:v:0" in cmd:
                    return 0, "", retry_err
                return 22, "", (
                    "[Parsed_alphamerge_0 @ 0x7f1234567890] Input frame sizes do not "
                    "match (2738x3650 vs 2738x3651)\nFailed to configure output pad\n")
            return fake_run, calls

        def run_main(fake_run):
            old_run, old_argv = mod.run, mod.sys.argv
            mod.run, mod.sys.argv = fake_run, ["diagnose.py", heic, "--json"]
            buf = io.StringIO()
            try:
                with contextlib.redirect_stdout(buf):
                    mod.main()
            finally:
                mod.run, mod.sys.argv = old_run, old_argv
            return json.loads(buf.getvalue())

        fake_run, calls = run_stub()
        got = run_main(fake_run)
        ok = (got.get("verdict") == "OK"
              and got.get("decode_retry") == "-map 0:v:0"
              and got.get("decode_error_lines") == 0
              and got.get("decode_benign_lines", 0) >= 1
              and "Input frame sizes do not match" in " | ".join(got.get("decode_lines", []))
              and any("-map" in c and "0:v:0" in c for c in calls))
        results.append(("571 heic alphamerge aux 1px: retried with -map 0:v:0 -> OK", ok))
        fake_run2, _ = run_stub("[hevc @ 0x7f1234567890] Could not find ref with POC 3\n")
        g2 = run_main(fake_run2)
        results.append(("571 heic alphamerge retry with real hevc error stays DECODE_ERRORS",
                        g2.get("verdict") == "DECODE_ERRORS"
                        and "Could not find ref with POC" in " | ".join(g2.get("decode_lines", []))))

        # 4) real damaged packets + damaged AAC only (audio stream, clean video)
        dmg_dir = os.path.join(d, "dmg")
        os.makedirs(dmg_dir, exist_ok=True)
        bad = fx_decode_errors(dmg_dir)
        got = diagnose(bad)
        ok = (got.get("verdict") == "DECODE_ERRORS"
              and got.get("decode_error_lines", 0) > 0
              and 1 <= len(got.get("decode_lines", [])) <= 8
              and len(got.get("decode_errors_sample", [])) <= 8
              and "-err_detect crccheck+bitstream+buffer" in got.get("explanation", "")
              and any(f.startswith("decoder: ") for f in got.get("findings", [])))
        results.append(("571 damaged packets: DECODE_ERRORS names strictness + lines", ok))

        vid = os.path.join(d, "_vid.mp4")
        sh(FF + ["-f", "lavfi", "-i", "testsrc2=size=160x120:rate=10:duration=3",
                 "-c:v", "libx264", "-pix_fmt", "yuv420p", vid])
        aud = os.path.join(d, "_aud.m4a")
        sh(FF + ["-f", "lavfi", "-i", "sine=frequency=440:duration=3",
                 "-c:a", "aac", "-b:a", "128k", aud])
        ad = bytearray(open(aud, "rb").read())
        rnd = random.Random(4)
        base_i = int(len(ad) * 0.4)
        for i in range(2000):
            ad[base_i + i * 3 % (len(ad) - base_i)] = rnd.randrange(256)
        bad_aud = os.path.join(d, "_bad.m4a")
        open(bad_aud, "wb").write(ad)
        bad_audio = os.path.join(d, "bad_audio.mp4")
        sh(FF + ["-i", vid, "-i", bad_aud, "-map", "0:v", "-map", "1:a",
                 "-c", "copy", bad_audio])
        got = diagnose(bad_audio)
        ok = (got.get("verdict") == "DECODE_ERRORS"
              and got.get("decode_audio_only") is True
              and "audio stream only" in got.get("explanation", "")
              and "-err_detect crccheck+bitstream+buffer" in got.get("explanation", "")
              and got.get("decode_error_lines", 0) > 0
              and any("aac" in l for l in got.get("decode_lines", []))
              and any("copy the video" in s for s in got.get("next_steps", [])))
        results.append(("571 damaged AAC only: DECODE_ERRORS + copy-video recipe + lines", ok))
        real, benign, classes = mod.classify_decode_lines(
            ["[aac @ 0xADDR] TNS filter order 18 is greater than maximum 12.",
             "[aist#0:0/aac @ 0xADDR] [dec:aac @ 0xADDR] Error submitting packet "
             "to decoder: Invalid data found when processing input"],
            0, "mp4", bad_audio)
        results.append(("571 AAC TNS/Invalid data lines stay real decoder errors",
                        len(real) == 2 and not benign
                        and classes.get("decoder") == 2))
        real2, _, _ = mod.classify_decode_lines(
            ["[aac @ 0xADDR] TNS filter order 18 is greater than maximum 12.",
             "Error submitting packet to decoder: Invalid data found when processing input"],
            0, "mp4", bad_audio)
        results.append(("571 audio-only class accepts untagged packet error line",
                        mod._audio_only_errors(real2) is True))

        # 5) decode_lines dedupe / max / truncate
        long_line = "[mjpeg @ 0xADDR] " + "x" * 500
        stored = mod._decode_lines_store(
            ["a", "a", "b", long_line] + ["l%d" % i for i in range(20)])
        results.append(("571 decode_lines dedupe/max/truncate",
                        len(stored) <= 8 and len(stored) == len(set(stored))
                        and stored.count("a") == 1
                        and all(len(x) <= 300 for x in stored)))

        # 6) scan journal + repair-list.csv carry decode_lines and class counts
        scan_src = os.path.join(d, "scan_src")
        os.makedirs(scan_src, exist_ok=True)
        shutil.copy(bad, os.path.join(scan_src, "decode_errors.mp4"))
        if multi:
            shutil.copy(multi, os.path.join(scan_src, "multi_hevc.mp4"))
        if over:
            shutil.copy(over, os.path.join(scan_src, "overread.jpg"))
        for leaf in os.listdir(scan_src):
            backdate(os.path.join(scan_src, leaf))
        out = os.path.join(d, "scan_out")
        r = run_scan(scan_src, "--out", out, "--jobs", "1", "--min-age", "0",
                     "--no-cache")
        ok = r.returncode == 0
        results.append(("571 scan exits 0", ok))
        if ok:
            recs = scan_records(out)
            dmg_rec = recs.get(os.path.abspath(os.path.join(scan_src, "decode_errors.mp4")), {})
            with open(os.path.join(out, "repair-list.csv"), encoding="utf-8",
                      newline="") as fh:
                rows = list(csv.DictReader(fh))
            dmg_row = next((x for x in rows if x.get("path", "").endswith(
                "decode_errors.mp4")), {})
            first_line = (dmg_rec.get("decode_lines") or [""])[0]
            results.append(("571 scan journal keeps decode_lines",
                            bool(dmg_rec.get("decode_lines"))
                            and dmg_rec.get("decode_class") == "real"))
            results.append(("571 repair-list.csv findings show decoder lines",
                            bool(first_line) and first_line in dmg_row.get("findings", "")))
            summary = open(os.path.join(out, "summary.txt"), encoding="utf-8").read()
            stats = scan_stats(out)
            classes = stats.get("classes", {})
            results.append(("571 scan summary/stats separate broken vs informational",
                            "broken (real)" in summary and "informational" in summary
                            and classes.get("broken", 0) >= 1
                            and classes.get("informational", 0) >= 1))
    except Exception as e:  # noqa: BLE001
        results.append(("decode false positive 571 (%s)" % e, False))
    return results


def _ffmpeg_md5(path):
    p = subprocess.run(["ffmpeg", "-nostdin", "-hide_banner", "-v", "error",
                        "-i", path, "-f", "md5", "-"], capture_output=True, text=True)
    if p.returncode != 0:
        raise RuntimeError("ffmpeg md5: " + p.stderr)
    return p.stdout.strip()


def _exiftool_meta(path):
    p = subprocess.run(["exiftool", "-a", "-G1", "-s", "-x", "System:all", path],
                       capture_output=True, text=True)
    if p.returncode != 0:
        raise RuntimeError("exiftool meta: " + p.stderr)
    return p.stdout


def _exiftool_dims_orient(path):
    p = subprocess.run(["exiftool", "-j", "-ImageSize", "-Orientation", path],
                       capture_output=True, text=True)
    if p.returncode != 0:
        raise RuntimeError("exiftool json: " + p.stderr)
    rec = json.loads(p.stdout)[0]
    return rec.get("ImageSize"), rec.get("Orientation")


def test_jpeg_trailing_padding_576(w):
    """#576: complete JPEG + padding after EOI is not TRUNCATED; the trim
    recipe is lossless and the re-encode recipe does not rotate twice.

    Fail-before: origin/main marks the padded JPEG TRUNCATED (or ZEROED when
    the padding dominates) from the zero-ratio/tail heuristic, and the
    documented re-encode autorotates the pixels before copying Orientation.
    """
    results = []
    d = os.path.join(w, "jpeg-pad-576")
    os.makedirs(d, exist_ok=True)
    try:
        base = os.path.join(d, "base.jpg")
        sh(FF + ["-f", "lavfi", "-i", "testsrc2=size=1920x1080", "-frames:v", "1",
                 "-q:v", "2", base])
        raw = open(base, "rb").read()
        # 1) valid JPEG + 5 MB zeros after EOI -> OK with finding, not TRUNCATED
        padded = os.path.join(d, "padded.jpg")
        open(padded, "wb").write(raw + b"\x00" * 5_000_000)
        got = diagnose(padded)
        fast = diagnose_fast(padded)
        finding = "trailing padding after EOI: 5000000 bytes"
        ok = (got.get("verdict") == "OK" and fast.get("verdict") == "OK"
              and got.get("fast_path") is False and fast.get("fast_path") is True
              and got.get("trailing_padding_bytes") == 5_000_000
              and any(f == finding for f in got.get("findings", []))
              and any(f == finding for f in fast.get("findings", []))
              and got.get("decode_error_lines") == 0
              and fast.get("decode_skipped") is False)
        results.append(("576 padded JPEG: OK + finding, fast/full parity", ok))
        # 2) stray non-zero bytes before the zero padding (real export shape)
        padded9 = os.path.join(d, "padded9.jpg")
        open(padded9, "wb").write(raw + b"123456789" + b"\x00" * 5_000_000)
        got9 = diagnose(padded9)
        ok9 = (got9.get("verdict") == "OK"
               and got9.get("trailing_padding_bytes") == 5_000_009
               and any(f == "trailing padding after EOI: 5000009 bytes"
                       for f in got9.get("findings", [])))
        results.append(("576 padded JPEG with 9 non-zero bytes: still padding", ok9))
        # 3) small JPEG + 5 MB zeros (zero ratio > 98%) is not ZEROED/TRUNCATED
        small = os.path.join(d, "small.jpg")
        sh(FF + ["-f", "lavfi", "-i", "testsrc2=size=320x240", "-frames:v", "1",
                 "-q:v", "2", small])
        padded_small = os.path.join(d, "padded_small.jpg")
        open(padded_small, "wb").write(open(small, "rb").read() + b"\x00" * 5_000_000)
        got_small = diagnose(padded_small)
        results.append(("576 tiny JPEG + 5 MB zeros: OK (not ZEROED/TRUNCATED)",
                        got_small.get("verdict") == "OK"
                        and got_small.get("trailing_padding_bytes") == 5_000_000))
        # 4) JPEG cut in the middle of the scan stays TRUNCATED
        cutp = os.path.join(d, "cut.jpg")
        open(cutp, "wb").write(raw[: int(len(raw) * 0.6)])
        got_cut = diagnose(cutp)
        results.append(("576 JPEG cut mid-scan stays TRUNCATED",
                        got_cut.get("verdict") == "TRUNCATED"))
        # 5) trim recipe (images.md): copy through last FFD9, no re-encode
        trimmed = os.path.join(d, "trimmed.jpg")
        i = raw.rfind(b"\xff\xd9")
        open(trimmed, "wb").write(raw[:i + 2])
        md5_base = _ffmpeg_md5(base)
        md5_trim = _ffmpeg_md5(trimmed)
        md5_padded = _ffmpeg_md5(padded)
        ok_trim = (os.path.getsize(trimmed) < os.path.getsize(padded)
                   and os.path.getsize(trimmed) == i + 2
                   and md5_base == md5_trim == md5_padded)
        results.append(("576 trim recipe: size smaller, decoded MD5 equal", ok_trim))
        results.append(("576 trimmed file diagnoses OK",
                        diagnose(trimmed).get("verdict") == "OK"))
        if not shutil.which("exiftool"):
            results.append(("576 trim recipe: exiftool metadata identical (skipped: no exiftool)", None))
        else:
            results.append(("576 trim recipe: exiftool metadata identical",
                            _exiftool_meta(base) == _exiftool_meta(trimmed)))
        # 6) re-encode recipe with Orientation=6: stored dims + tag match
        if not shutil.which("exiftool"):
            results.append(("576 re-encode Orientation=6 (skipped: no exiftool)", None))
        else:
            rot = os.path.join(d, "rot.jpg")
            sh(FF + ["-f", "lavfi", "-i", "testsrc2=size=320x240", "-frames:v", "1",
                     "-q:v", "2", rot])
            sh(["exiftool", "-overwrite_original", "-Orientation#=6", rot])
            orig_dims, orig_orient = _exiftool_dims_orient(rot)
            fixed = os.path.join(d, "rot_fixed.jpg")
            meta = os.path.join(d, "rot_fixed_meta.jpg")
            sh(FF + ["-err_detect", "ignore_err", "-noautorotate", "-i", rot,
                     "-frames:v", "1", "-update", "1", "-q:v", "2", fixed])
            sh(["exiftool", "-tagsFromFile", rot, "-all:all", "-o", meta, fixed])
            new_dims, new_orient = _exiftool_dims_orient(meta)
            results.append(("576 re-encode Orientation=6: stored dims + tag equal original",
                            (new_dims, new_orient) == (orig_dims, orig_orient)
                            and orig_orient == "Rotate 90 CW"))
            # fail-before: the old recipe (no -noautorotate) rotates twice
            old = os.path.join(d, "rot_old.jpg")
            old_meta = os.path.join(d, "rot_old_meta.jpg")
            sh(FF + ["-err_detect", "ignore_err", "-i", rot,
                     "-frames:v", "1", "-update", "1", "-q:v", "2", old])
            sh(["exiftool", "-tagsFromFile", rot, "-all:all", "-o", old_meta, old])
            old_dims, old_orient = _exiftool_dims_orient(old_meta)
            results.append(("576 old re-encode without -noautorotate: dims differ (double rotation)",
                            old_dims != orig_dims and old_orient == "Rotate 90 CW"))
            # --Orientation exclusion keeps the upright pixels from double-rotating
            old_no = os.path.join(d, "rot_old_noorient.jpg")
            sh(["exiftool", "-tagsFromFile", rot, "-all:all", "--Orientation",
                "-o", old_no, old])
            no_dims, no_orient = _exiftool_dims_orient(old_no)
            results.append(("576 old re-encode + --Orientation drops the tag",
                            no_orient in (None, "-") and no_dims == old_dims))
    except Exception as e:  # noqa: BLE001
        results.append(("jpeg trailing padding 576 (%s)" % e, False))
    return results


def test_repair_backup_575(w):
    """#575: replace_original --backup-dir behaviour, absolute backup in the
    log (undo from anywhere) and the one-line warning when the original sits
    under a consolidate-tracked tree and --backup-dir was not given."""
    import hashlib
    rep = os.path.join(os.path.dirname(DIAG), "replace_original.py")
    h = lambda p: hashlib.sha256(open(p, "rb").read()).hexdigest()
    d = os.path.join(w, "rb575")
    src = os.path.join(d, "lib")
    os.makedirs(src)
    orig = os.path.join(src, "a.mp4")
    shutil.copy(fx_ok(w), orig)
    orig_bytes = open(orig, "rb").read()
    fixed = os.path.join(d, "a_fixed.mp4")
    shutil.copy(fx_ok(w), fixed)
    h0 = h(orig)
    state = os.path.join(d, "state")
    os.makedirs(state)
    with open(os.path.join(state, "consolidate.json"), "w", encoding="utf-8") as fh:
        json.dump({"config": {"sources": [{"label": "lib", "path": src}],
                              "work": None, "dest": os.path.join(d, "dest")}}, fh)

    def run_env(env_extra, *args, cwd=None):
        env = dict(os.environ)
        env.update(env_extra)
        return subprocess.run([sys.executable, "-I", rep, *args],
                              capture_output=True, text=True, env=env, cwd=cwd)

    def restore():
        with open(orig, "wb") as fh:
            fh.write(orig_bytes)
        os.utime(orig, (1_600_000_000, 1_600_000_000))

    results = []
    # 1. tracked tree, no --backup-dir: one-line warning + default in-tree backup
    r = run_env({"MEDIA_CONSOLIDATE_STATE": state}, orig, fixed, "--expect-sha256", h0)
    lines = [x for x in (r.stderr or "").splitlines() if x.strip()]
    rec = json.loads(r.stdout.splitlines()[0]) if r.returncode == 0 else {}
    results.append(("575 warning when --backup-dir omitted under consolidate tree",
                    r.returncode == 0 and len(lines) == 1
                    and "media-repair-backup" in lines[0]
                    and "--backup-dir" in lines[0]))
    results.append(("575 default backup path logged absolute",
                    bool(rec.get("backup")) and os.path.isabs(rec["backup"])
                    and os.path.isfile(rec["backup"])
                    and os.path.dirname(rec["backup"]) == os.path.join(src, "media-repair-backup")))
    restore()
    # 2. relative --backup-dir from another cwd: log stores the absolute path
    other = os.path.join(d, "cwd")
    os.makedirs(other)
    r = run_env({"MEDIA_CONSOLIDATE_STATE": state}, orig, fixed,
                "--expect-sha256", h0, "--backup-dir", os.path.join("..", "rel-backups"),
                cwd=other)
    rec = json.loads(r.stdout.splitlines()[0]) if r.returncode == 0 else {}
    want_dir = os.path.abspath(os.path.join(other, "..", "rel-backups"))
    logf = os.path.join(want_dir, "replace-log.jsonl")
    logged = {}
    if os.path.isfile(logf):
        logged = json.loads(open(logf, encoding="utf-8").read().splitlines()[-1])
    results.append(("575 --backup-dir used and logged absolute",
                    r.returncode == 0 and bool(rec.get("backup"))
                    and os.path.isabs(rec["backup"])
                    and os.path.normcase(os.path.realpath(rec["backup"]))
                    == os.path.normcase(os.path.realpath(logged.get("backup", "")))
                    and os.path.isfile(logged.get("backup", ""))
                    and "warning:" not in (r.stderr or "")))
    restore()
    # 3. --no-backup: no warning, no backup
    r = run_env({"MEDIA_CONSOLIDATE_STATE": state}, orig, fixed,
                "--expect-sha256", h0, "--no-backup")
    results.append(("575 --no-backup prints no warning",
                    r.returncode == 0 and "warning:" not in (r.stderr or "")))
    restore()
    # 4. env unset: no warning (default backup still absolute)
    r = run_env({}, orig, fixed, "--expect-sha256", h0)
    rec = json.loads(r.stdout.splitlines()[0]) if r.returncode == 0 else {}
    results.append(("575 no warning outside a consolidate state",
                    r.returncode == 0 and "warning:" not in (r.stderr or "")
                    and bool(rec.get("backup")) and os.path.isabs(rec["backup"])))
    restore()
    # 5. state exists but original is outside its roots: no warning
    other_state = os.path.join(d, "state-other")
    os.makedirs(other_state)
    with open(os.path.join(other_state, "consolidate.json"), "w", encoding="utf-8") as fh:
        json.dump({"config": {"sources": [{"label": "x", "path": os.path.join(d, "elsewhere")}],
                              "work": None, "dest": os.path.join(d, "dest2")}}, fh)
    r = run_env({"MEDIA_CONSOLIDATE_STATE": other_state}, orig, fixed,
                "--expect-sha256", h0, "--no-backup")
    results.append(("575 original outside state roots prints no warning",
                    r.returncode == 0 and "warning:" not in (r.stderr or "")))
    return results


def test_replace(w):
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
    for name, ok in test_fast_parity(w):
        fails += not ok
        print(f"{'PASS' if ok else 'FAIL'}  {name}")
    print()
    for name, ok in test_scrub_addrs():
        fails += not ok
        print(f"{'PASS' if ok else 'FAIL'}  {name}")
    print()
    for name, ok in test_scan_resume(w):
        fails += not ok
        print(f"{'PASS' if ok else 'FAIL'}  {name}")
    for name, ok in test_scan_interrupt_resume(w):
        fails += not ok
        print(f"{'PASS' if ok else 'FAIL'}  {name}")
    for name, ok in test_scan_ctrlc_resume(w):
        fails += not ok
        print(f"{'PASS' if ok else 'FAIL'}  {name}")
    for name, ok in test_scan_ctrlc_pool_fast(w):
        if ok is None:
            print(f"SKIP  {name}")
        else:
            fails += not ok
            print(f"{'PASS' if ok else 'FAIL'}  {name}")
    for name, ok in test_daemon_pool_shutdown_joins(w):
        fails += not ok
        print(f"{'PASS' if ok else 'FAIL'}  {name}")
    for name, ok in test_scan_commit_error_pool_fast(w):
        fails += not ok
        print(f"{'PASS' if ok else 'FAIL'}  {name}")
    for name, ok in test_scan_mode_revalidates(w):
        fails += not ok
        print(f"{'PASS' if ok else 'FAIL'}  {name}")
    for name, ok in test_scan_par_ordered(w):
        fails += not ok
        print(f"{'PASS' if ok else 'FAIL'}  {name}")
    for name, ok in test_scan_cache(w):
        fails += not ok
        print(f"{'PASS' if ok else 'FAIL'}  {name}")
    for name, ok in test_scan_skips(w):
        fails += not ok
        print(f"{'PASS' if ok else 'FAIL'}  {name}")
    for name, ok in test_declutter_skip(w):
        fails += not ok
        print(f"{'PASS' if ok else 'FAIL'}  {name}")
    for name, ok in test_scan_win_placeholder(w):
        fails += not ok
        print(f"{'PASS' if ok else 'FAIL'}  {name}")
    for name, ok in test_argv_rejects_unknown(w):
        fails += not ok
        print(f"{'PASS' if ok else 'FAIL'}  {name}")
    for name, ok in test_exit_code_contract(w):
        fails += not ok
        print(f"{'PASS' if ok else 'FAIL'}  {name}")
    for name, ok in test_replace_rejects_abbrev(w):
        fails += not ok
        print(f"{'PASS' if ok else 'FAIL'}  {name}")
    for name, ok in test_scan_includes_audio(w):
        fails += not ok
        print(f"{'PASS' if ok else 'FAIL'}  {name}")
    for name, ok in test_replace_from_jsonl(w):
        fails += not ok
        print(f"{'PASS' if ok else 'FAIL'}  {name}")
    print()
    for name, ok in test_fast_sampled_zero(w):
        fails += not ok
        print(f"{'PASS' if ok else 'FAIL'}  {name}")
    print()
    for name, ok in test_replace_apple_gate(w):
        fails += not ok
        print(f"{'PASS' if ok else 'FAIL'}  {name}")
    print()
    for name, ok in test_scan_reusable_identity(w):
        fails += not ok
        print(f"{'PASS' if ok else 'FAIL'}  {name}")
    print()
    for name, ok in test_diagnose_heic_avif(w):
        if ok is None:
            print(f"SKIP  {name}")
        else:
            fails += not ok
            print(f"{'PASS' if ok else 'FAIL'}  {name}")
    print()
    for name, ok in test_backup_collision(w):
        fails += not ok
        print(f"{'PASS' if ok else 'FAIL'}  {name}")
    print()
    for name, ok in test_nonutf8_names(w):
        if ok is None:
            print(f"SKIP  {name}")
        else:
            fails += not ok
            print(f"{'PASS' if ok else 'FAIL'}  {name}")
    print()
    for name, ok in test_fast_jsonl_gate(w):
        fails += not ok
        print(f"{'PASS' if ok else 'FAIL'}  {name}")
    print()
    for name, ok in test_decode_false_positive_571(w):
        if ok is None:
            print(f"SKIP  {name}")
        else:
            fails += not ok
            print(f"{'PASS' if ok else 'FAIL'}  {name}")
    print()
    for name, ok in test_jpeg_trailing_padding_576(w):
        if ok is None:
            print(f"SKIP  {name}")
        else:
            fails += not ok
            print(f"{'PASS' if ok else 'FAIL'}  {name}")
    print()
    for name, ok in test_repair_backup_575(w):
        fails += not ok
        print(f"{'PASS' if ok else 'FAIL'}  replace_original: {name}")
    print()
    for name, ok in test_replace(w):
        fails += not ok
        print(f"{'PASS' if ok else 'FAIL'}  replace_original: {name}")
    guard = subprocess.run([sys.executable, "-I", os.path.join(ROOT, "tests", "test_photos_guard.py")],
                           capture_output=True, text=True)
    print(guard.stdout, end="")
    fails += guard.returncode != 0
    sec = subprocess.run([sys.executable, "-I", os.path.join(ROOT, "tests", "test_sec_core.py")],
                         capture_output=True, text=True)
    print(sec.stdout, end="")
    fails += sec.returncode != 0
    win = subprocess.run([sys.executable, "-I", os.path.join(ROOT, "tests", "test_win_native.py")],
                         capture_output=True, text=True)
    print(win.stdout, end="")
    fails += win.returncode != 0
    incr = subprocess.run([sys.executable, "-I", os.path.join(ROOT, "tests", "test_incremental.py")],
                          capture_output=True, text=True)
    print(incr.stdout, end="")
    fails += incr.returncode != 0
    storage = subprocess.run([sys.executable, "-I", os.path.join(ROOT, "tests", "test_storage.py")],
                             capture_output=True, text=True)
    print(storage.stdout, end="")
    fails += storage.returncode != 0
    sysdirs = subprocess.run([sys.executable, "-I", os.path.join(ROOT, "tests", "test_system_dirs.py")],
                             capture_output=True, text=True)
    print(sysdirs.stdout, end="")
    fails += sysdirs.returncode != 0
    trash = subprocess.run([sys.executable, "-I", os.path.join(ROOT, "tests", "test_takeout_trash.py")],
                           capture_output=True, text=True)
    print(trash.stdout, end="")
    fails += trash.returncode != 0
    batch = subprocess.run([sys.executable, "-I", os.path.join(ROOT, "tests", "test_repair_batch.py")],
                           capture_output=True, text=True)
    print(batch.stdout, end="")
    if batch.stderr:
        print(batch.stderr, end="")
    fails += batch.returncode != 0
    print(f"\n{fails} failure(s)")
    sys.exit(1 if fails else 0)


if __name__ == "__main__":
    main()
