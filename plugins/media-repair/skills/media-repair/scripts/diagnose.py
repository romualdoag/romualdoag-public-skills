#!/usr/bin/env python3
"""Read-only triage for media files that "look corrupted".

Usage:
    python3 -I diagnose.py FILE [--json] [--full] [--apple] [--fast]

Never writes to FILE. Uses only the Python standard library plus the
ffprobe/ffmpeg binaries (and, optionally, jpeginfo / pngcheck / swift).

--fast is the two-pass fast path used by scripts/scan.py: the zero check is
sampled on large files and the ffmpeg decode is skipped for still images with
clean structural checks. The sample is confirmed with an exact full read
whenever the verdict could stand on it alone (still images that would skip
the decode, or any file whose sample already looks suspicious). Videos,
audio and suspect files still decode fully, so the verdict is unchanged
(tests/run_tests.py asserts parity, including a sampled-branch case).

Prints a human summary ending in one line:
    VERDICT: <CODE> - <short explanation>
and, with --json, a machine-readable object instead.

Verdict codes (see references/*.md for the matching playbook):
    OK                 decodes cleanly, nothing to fix
    INCOMPATIBLE_CODEC file is valid, but the player (Apple/QuickTime/Photos,
                       Windows Films & TV, browsers...) does not support a codec
    MISSING_INDEX      MP4/MOV with media data but no 'moov' atom (recording
                       interrupted) -> needs untrunc + a healthy reference file
    TRUNCATED          file ends early (container sizes / offsets point past EOF)
    DECODE_ERRORS      container is fine, bitstream has damaged packets
    BAD_HEADER         header fields wrong (e.g. WAV/RIFF size), payload intact
    ZEROED             file is (almost) all zero bytes -> nothing to repair here,
                       recover from the original medium/backups instead
    NOT_MEDIA          unknown signature / ffprobe cannot identify the file
"""
import json
import os
import platform
import re
import shutil
import struct
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import medialib as ml  # noqa: E402

APPLE_VIDEO_OK = {"h264", "hevc", "prores", "mjpeg", "mpeg4", "h263", "svq3"}
APPLE_AUDIO_OK = {"aac", "mp3", "alac", "ac3", "eac3", "pcm_s16le", "pcm_s16be",
                  "pcm_s24le", "pcm_s24be", "pcm_s32le", "pcm_f32le", "pcm_u8",
                  "pcm_mulaw", "pcm_alaw", "flac", "opus", "amr_nb", "amr_wb"}
# opus/flac play in recent macOS only inside some containers; treat as warning-free.

MP4_CONTAINERS = ("mov", "mp4", "m4a", "3gp", "3g2", "mj2")

# --fast (two-pass triage): files up to this size are still read fully for the
# zero check; larger files are sampled (first/last 2 MiB + spread windows).
# Sampling can miss a zeroed region outside the sample, so --fast confirms
# exactly (full read) whenever the verdict could stand on the sample alone:
# still images that would skip the decode, or any file whose sample already
# looks suspicious. Videos, audio and suspect files still decode fully, so
# the verdict is unchanged (tests/run_tests.py asserts parity, including a
# > 8 MiB case with zeros strictly outside the sample).
_SAMPLE_TARGET = 8 << 20
# A zero ratio above this means "not a clean file": --fast confirms a sampled
# ratio with an exact full read, and still images lose the decode skip (a
# zeroed region below the 30% finding threshold still breaks real decodes -
# REPAIR-GATES #231: 20% zeros in a GIF decoded with errors, but the sampled
# 2% skipped the decode and said OK). Healthy files sit below (small
# synthetics reach ~4%; real photos ~1%), so the extra work only happens for
# genuinely suspicious files.
_ZERO_SUSPECT = 0.05
# Signatures whose damage classes are all caught by structural checks (EOI
# marker, chunk CRCs, RIFF size), so --fast may skip the ffmpeg decode when no
# finding was recorded. Video always decodes (temporal damage is the common
# case) and so does audio (cheap, and bit damage is only visible in decode).
STILL_SIGS = {"jpeg", "png", "gif", "tiff", "heic", "avif", "webp", "bmp"}


def run(cmd, timeout=600):
    try:
        # ffprobe -of json emits UTF-8 and ffmpeg errors may echo file names:
        # pin the decode so a native Windows locale (cp1252) never kills triage.
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout,
                           encoding="utf-8", errors="replace")
        return p.returncode, p.stdout, p.stderr
    except FileNotFoundError:
        return 127, "", f"{cmd[0]}: not installed"
    except subprocess.TimeoutExpired:
        return 124, "", f"{cmd[0]}: timeout after {timeout}s"


def sniff(head):
    if head[4:8] == b"ftyp":
        # ISO BMFF stills (HEIF/HEIC/AVIF) are also ftyp boxes but have no moov
        # atom: classify by major + compatible brands before the MP4 default,
        # or every iPhone/Android photo takes the MISSING_INDEX path.
        brands = {head[8:12]}
        for off in range(16, min(len(head), 64) - 3, 4):
            brands.add(head[off:off + 4])
        if brands & {b"avif", b"avis"}:
            return "avif"
        if brands & {b"heic", b"heix", b"hevc", b"hevx", b"mif1", b"msf1"}:
            return "heic"
        return "mp4"
    if head[4:8] in (b"moov", b"mdat", b"wide", b"free", b"skip"):
        return "mp4"
    if head[:3] == b"\xff\xd8\xff":
        return "jpeg"
    if head[:8] == b"\x89PNG\r\n\x1a\n":
        return "png"
    if head[:4] == b"RIFF" and head[8:12] == b"WAVE":
        return "wav"
    if head[:4] == b"RIFF" and head[8:12] == b"AVI ":
        return "avi"
    if head[:4] == b"\x1a\x45\xdf\xa3":
        return "matroska"
    if head[:3] == b"ID3" or (len(head) > 1 and head[0] == 0xFF and head[1] & 0xE0 == 0xE0):
        return "mp3"
    if head[:4] in (b"fLaC",):
        return "flac"
    if head[:4] == b"OggS":
        return "ogg"
    if head[:4] in (b"GIF8",):
        return "gif"
    if head[:4] in (b"II*\x00", b"MM\x00*"):
        return "tiff"  # also most camera RAW formats
    return None


# ---------------------------------------------------------------- MP4 / MOV
def mp4_atoms(path, size):
    """Walk top-level atoms. Returns (atoms, problems)."""
    atoms, problems = [], []
    with open(path, "rb") as f:
        pos = 0
        while pos + 8 <= size:
            f.seek(pos)
            hdr = f.read(16)
            sz, typ = struct.unpack(">I4s", hdr[:8])
            hlen = 8
            if sz == 1:
                sz = struct.unpack(">Q", hdr[8:16])[0]
                hlen = 16
            elif sz == 0:
                sz = size - pos
            name = typ.decode("latin-1")
            if sz < hlen or not re.fullmatch(r"[\x20-\x7e]{4}", name):
                problems.append(f"invalid atom header at offset {pos} ({name!r}, size {sz})")
                break
            atoms.append({"type": name, "offset": pos, "size": sz})
            if pos + sz > size:
                problems.append(f"atom '{name}' at {pos} declares {sz} bytes but only "
                                f"{size - pos} remain (file cut short by {pos + sz - size} bytes)")
                break
            pos += sz
    return atoms, problems


def mp4_max_chunk_offset(path, moov):
    """Largest stco/co64 entry inside moov (cheap truncation check)."""
    with open(path, "rb") as f:
        f.seek(moov["offset"])
        data = f.read(min(moov["size"], 64 * 1024 * 1024))
    best = 0
    for m in re.finditer(rb"(stco|co64)", data):
        i = m.start()
        try:
            n = struct.unpack(">I", data[i + 8:i + 12])[0]
            wide = data[i:i + 4] == b"co64"
            step = 8 if wide else 4
            if n > 10_000_000 or i + 12 + n * step > len(data):
                continue
            fmt = ">Q" if wide else ">I"
            for k in range(n):
                v = struct.unpack(fmt, data[i + 12 + k * step:i + 12 + (k + 1) * step])[0]
                best = max(best, v)
        except struct.error:
            continue
    return best


# ---------------------------------------------------------------- helpers
def png_crc_errors(path):
    import zlib
    data = open(path, "rb").read()
    pos, bad = 8, []
    while pos + 12 <= len(data):
        length, ctype = struct.unpack(">I4s", data[pos:pos + 8])
        end = pos + 12 + length
        if end > len(data):
            break
        crc = zlib.crc32(data[pos + 4:pos + 8 + length]) & 0xFFFFFFFF
        if struct.unpack(">I", data[end - 4:end])[0] != crc:
            bad.append(f"{ctype.decode('latin-1')}@{pos}")
        pos = end
        if ctype == b"IEND":
            break
    return bad


def _sample_spans(path, size):
    """Byte spans the sampled (fast) zero check reads: first/last 2 MiB plus
    four spread 1 MiB windows. Exposed so tests can place damage strictly
    outside the sample (REPAIR-GATES #231)."""
    spans = [(0, 2 << 20), (max(0, size - (2 << 20)), min(size, 2 << 20))]
    span = size - 4 * (1 << 20)
    for k in range(4):
        off = (1 << 20) + (span * (k + 1)) // 5
        spans.append((off, min(1 << 20, size - off)))
    return spans


def zero_ratio(path, size, sample=False):
    if size == 0:
        return 1.0
    if not sample or size <= _SAMPLE_TARGET:
        zeros = 0
        with open(path, "rb") as f:
            while True:
                b = f.read(1 << 20)
                if not b:
                    break
                zeros += b.count(0)
        return zeros / size
    # sampled: first/last 2 MiB + spread 1 MiB windows (fast path for large files)
    spans = _sample_spans(path, size)
    zeros, total = 0, 0
    with open(path, "rb") as f:
        for off, n in spans:
            if n <= 0:
                continue
            f.seek(off)
            left = n
            while left > 0:
                b = f.read(min(left, 1 << 20))
                if not b:
                    break
                zeros += b.count(0)
                total += len(b)
                left -= len(b)
    return zeros / total if total else 1.0


def ffprobe(path):
    rc, out, err = run(["ffprobe", "-v", "error", "-show_format", "-show_streams",
                        "-of", "json", path], timeout=120)
    try:
        data = json.loads(out) if out.strip() else {}
    except json.JSONDecodeError:
        data = {}
    return rc, data, err.strip()


def decode_test(path, full):
    # strict error detection: without it, e.g. the MP3 decoder conceals damage silently
    cmd = ["ffmpeg", "-nostdin", "-hide_banner", "-v", "error",
           "-err_detect", "crccheck+bitstream+buffer", "-i", path]
    if not full:
        cmd += ["-t", "600"]  # first 10 minutes is plenty for triage
    cmd += ["-f", "null", "-"]
    rc, _, err = run(cmd, timeout=3600)
    lines = [_scrub(l) for l in err.splitlines() if l.strip()]
    return rc, lines


def _scrub(line):
    """Replace volatile ffmpeg tokens (decoder context addresses) with a placeholder.

    Journals (scan.py diagnose.jsonl) must be byte-identical across runs,
    so raw `[mjpeg @ 0x...]` pointers can never be stored. Called on every
    stored decoder/ffprobe line. glibc printf %p yields `0x...`, but Windows
    MSVC printf %p has no 0x prefix (`[h264 @ 000001EF0211E140]`): both
    normalize to 0xADDR so resume/--jobs journals match on every OS.
    Idempotent: already-scrubbed 0xADDR is left alone.
    """
    line = re.sub(r"0[xX](?!ADDR\b)[0-9a-fA-F]+", "0xADDR", line)
    return re.sub(r"(\[[^\s\[\]@]+ @ )(?:0[xX])?[0-9a-fA-F]{4,}(?![0-9a-fA-F])",
                  r"\g<1>0xADDR", line)


def apple_playable(path):
    """macOS only: ask AVFoundation directly. Returns dict or None."""
    if platform.system() != "Darwin" or not shutil.which("swift"):
        return None
    here = os.path.dirname(os.path.abspath(__file__))
    src = os.path.join(here, "apple_playable.swift")
    if not os.path.exists(src):
        return None
    rc, out, err = run(["swift", src, path], timeout=300)
    try:
        return json.loads(out.strip().splitlines()[-1])
    except (json.JSONDecodeError, IndexError):
        return {"error": (err or out).strip()[-300:]}


def _fix_stdio():
    # same as medialib.fix_stdio(): never crash printing a non-ASCII path on a
    # native Windows console.
    for _s in (sys.stdout, sys.stderr):
        _rec = getattr(_s, "reconfigure", None)
        if _rec is not None:
            try:
                _rec(errors="backslashreplace")
            except Exception:
                pass


def main():
    _fix_stdio()
    # #292 test-only slow seam (subprocess-visible, Windows-safe): when the
    # scan SIGINT test sets REPAIR_TEST_SLOW_S, the child stays alive long
    # enough for the parent's `running` table to hold a live diagnose.py
    # process at SIGINT, so "the children are killed" is actually exercised
    # (the old parent-only pre-Popen sleep left zero children alive).
    try:
        _slow = float(os.environ.get("REPAIR_TEST_SLOW_S") or 0)
    except ValueError:
        _slow = 0
    if _slow > 0:
        import time as _time
        _time.sleep(_slow)
    known = {"--json", "--full", "--fast", "--apple"}
    for a in sys.argv[1:]:
        if a.startswith("--") and a not in known:
            sys.exit(f"unknown option: {a}\n{__doc__}")
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    flags = {a for a in sys.argv[1:] if a.startswith("--")}
    if len(args) != 1:
        print(__doc__)
        sys.exit(2)
    path = args[0]
    ml.refuse_if_photos_library(path, what="input file")
    if not os.path.isfile(path):
        print(f"not a file: {path}", file=sys.stderr)
        sys.exit(2)
    if not shutil.which("ffprobe") or not shutil.which("ffmpeg"):
        print("ffmpeg/ffprobe not found. Run scripts/check_prereqs.sh first.", file=sys.stderr)
        sys.exit(3)

    size = os.path.getsize(path)
    with open(path, "rb") as f:
        head = f.read(64)
    sig = sniff(head)
    r = {"file": path, "size": size, "signature": sig, "findings": [],
         "streams": [], "verdict": None, "explanation": "", "next_steps": []}
    find = r["findings"].append

    zr = zero_ratio(path, size, sample="--fast" in flags)
    if "--fast" in flags and (sig in STILL_SIGS or zr > _ZERO_SUSPECT):
        # The sample can miss a zeroed region outside it (REPAIR-GATES #231):
        # still images would skip the decode below, so the sampled ratio
        # would stand unchallenged; any other file with a suspicious sample
        # gets the exact ratio too, so the ZEROED early-return sees truth.
        zr = zero_ratio(path, size, sample=False)
    r["zero_ratio"] = round(zr, 4)
    r["fast_path"] = "--fast" in flags
    if size == 0 or zr > 0.98:
        r["verdict"], r["explanation"] = "ZEROED", (
            "file is empty or (almost) entirely zero bytes; the data is not in this copy")
        r["next_steps"] = ["look for another copy (cloud, backup, original device)",
                           "if the original card/disk still exists: image it with ddrescue, "
                           "then run PhotoRec on the image (references/recovery.md)"]
        return report(r, flags)
    if zr > 0.30 and size > 65536:
        find(f"{zr:.0%} of the bytes are zero - large zero-filled regions suggest "
             "an incomplete download/sync or overwritten sectors")

    ext = os.path.splitext(path)[1].lower().lstrip(".")
    if sig and ext and sig not in ext and not (sig == "mp4" and ext in ("mov", "m4a", "m4v", "3gp")) \
            and not (sig == "jpeg" and ext in ("jpg", "jpe")) and not (sig == "tiff" and ext in (
                "tif", "dng", "cr2", "nef", "arw", "orf", "rw2", "pef")) \
            and not (sig == "heic" and ext in ("heic", "heif")) \
            and not (sig == "avif" and ext == "avif") \
            and not (sig == "matroska" and ext in ("mkv", "webm", "mka")):
        find(f"extension .{ext} does not match content ({sig}) - renaming may be all it needs")

    # ---- container structure (MP4/MOV) -----------------------------------
    if sig == "mp4":
        atoms, problems = mp4_atoms(path, size)
        r["atoms"] = [f"{a['type']}@{a['offset']}+{a['size']}" for a in atoms]
        for p in problems:
            find(p)
        types = [a["type"] for a in atoms]
        has_mdat = "mdat" in types or any("'mdat'" in p for p in problems)
        if "moov" not in types and has_mdat:
            r["verdict"], r["explanation"] = "MISSING_INDEX", (
                "media data (mdat) is present but the index atom 'moov' is missing - "
                "typical of a recording interrupted by battery/crash/card removal")
            r["next_steps"] = [
                "get a healthy reference clip recorded by the SAME device with the SAME settings",
                "untrunc reference.mp4 broken.mp4   (writes broken.mp4_fixed.mp4)",
                "see references/video.md#missing-index"]
            return report(r, flags)
        moov = next((a for a in atoms if a["type"] == "moov"), None)
        if moov:
            mx = mp4_max_chunk_offset(path, moov)
            if mx > size:
                find(f"index points to data at byte {mx}, but file has only {size} bytes")
                r["truncated_by_index"] = True
        if problems and moov is not None:
            r["truncated_by_atoms"] = True

    # ---- ffprobe ---------------------------------------------------------
    rc, probe, perr = ffprobe(path)
    if perr:
        find("ffprobe: " + _scrub(perr.splitlines()[-1])[:300])
    streams = probe.get("streams", [])
    fmt = probe.get("format", {})
    for s in streams:
        r["streams"].append({k: s.get(k) for k in (
            "index", "codec_type", "codec_name", "codec_tag_string", "width", "height",
            "pix_fmt", "sample_rate", "channels", "duration", "nb_frames")})
    r["format"] = fmt.get("format_name")
    r["duration"] = fmt.get("duration")

    if not streams:
        if sig == "mp4":
            r["verdict"], r["explanation"] = "TRUNCATED", (
                "MP4/MOV structure is broken and no stream could be read")
            r["next_steps"] = ["try untrunc with a reference clip (references/video.md#missing-index)"]
        else:
            r["verdict"], r["explanation"] = "NOT_MEDIA", (
                "ffprobe cannot identify any stream; the header may be destroyed or this "
                "is not a media file")
            r["next_steps"] = ["check `file` / hex header (xxd FILE | head)",
                               "if it came from a card/disk, carve with PhotoRec (references/recovery.md)"]
        return report(r, flags)

    # ---- format-specific header checks ------------------------------------
    if sig == "wav":
        with open(path, "rb") as f:
            hdr = f.read(12)
        riff = struct.unpack("<I", hdr[4:8])[0]
        if riff + 8 != size:
            find(f"RIFF header says {riff + 8} bytes, file has {size}")
            r["bad_header"] = True
    if sig == "jpeg":
        with open(path, "rb") as f:
            f.seek(max(0, size - 4096))
            tail = f.read()
        if b"\xff\xd9" not in tail:
            find("JPEG has no end-of-image marker (FFD9) - file was cut short")
            r["truncated_by_atoms"] = True
        if shutil.which("jpeginfo"):
            _, out, err = run(["jpeginfo", "-c", path], timeout=60)
            find("jpeginfo: " + (out or err).strip()[-200:])
    if sig == "png":
        bad = png_crc_errors(path)
        if bad:
            find("PNG chunk CRC mismatch in: " + ", ".join(bad[:10])
                 + " - try scripts/png_fix_crc.py before anything else")
            r["png_errors"] = True
        if shutil.which("pngcheck"):
            prc, out, err = run(["pngcheck", path], timeout=60)
            if prc != 0:
                find("pngcheck: " + (out or err).strip().replace(path, "FILE")[-300:])

    # ---- full decode -----------------------------------------------------
    # --fast skips it only for clean still images (STILL_SIGS): every video,
    # every audio file and every file with a finding still decodes fully.
    # "Clean" includes the exact zero ratio (always confirmed above for stills
    # in fast mode): a zeroed region below the 30% finding threshold still
    # breaks real decodes, so a suspect still decodes too (REPAIR-GATES #231).
    skip_decode = ("--fast" in flags and sig in STILL_SIGS and not r["findings"]
                   and zr <= _ZERO_SUSPECT
                   and not any(k in r for k in ("truncated_by_atoms", "truncated_by_index",
                                                "bad_header", "png_errors")))
    if skip_decode:
        r["decode_skipped"] = True
        drc, errs = 0, []
    else:
        if "--fast" in flags:
            r["decode_skipped"] = False
        drc, errs = decode_test(path, "--full" in flags)
    r["decode_error_lines"] = len(errs)
    r["decode_errors_sample"] = errs[:8]

    # ---- compatibility --------------------------------------------------
    incompatible = []
    if sig in ("mp4",) or (r["format"] or "").startswith(MP4_CONTAINERS):
        for s in streams:
            c = s.get("codec_name")
            if s.get("codec_type") == "video" and c not in APPLE_VIDEO_OK and \
                    s.get("disposition", {}).get("attached_pic") != 1:
                incompatible.append(f"video codec '{c}'")
            if s.get("codec_type") == "audio" and c not in APPLE_AUDIO_OK:
                incompatible.append(f"audio codec '{c}'")
    if sig in ("matroska", "avi", "ogg"):
        find(f"{sig} container: QuickTime/Photos/iOS do not open it natively even when it is "
             "healthy - remux/convert to MP4 if the user needs it there")
    if "--apple" in flags:
        ap = apple_playable(path)
        r["apple_avfoundation"] = ap
        if ap and ap.get("isPlayable") is False:
            bad = [t for t in ap.get("tracks", []) if not t.get("playable")]
            what = (", ".join(f"{t.get('type')}:{t.get('fourcc')}" for t in bad) if bad else
                     f"the {sig or 'this'} container itself (no tracks exposed)")
            find("AVFoundation (QuickTime/Photos/Finder preview) says NOT playable: " + what)
            if not incompatible:
                incompatible.append(what)

    # ---- verdict ---------------------------------------------------------
    if r.get("png_errors"):
        r["verdict"], r["explanation"] = "BAD_HEADER", (
            "PNG checksum (CRC) fields do not match the data; strict decoders refuse the image")
        r["next_steps"] = ["python3 -I scripts/png_fix_crc.py IN.png OUT.png, then diagnose OUT.png "
                           "(references/images.md#png)"]
    elif r.get("truncated_by_index") or r.get("truncated_by_atoms"):
        r["verdict"], r["explanation"] = "TRUNCATED", (
            "the file ends before all of its data; the part that exists can usually be salvaged")
        r["next_steps"] = ["remux what is readable: references/video.md#truncated "
                           "(or images.md / audio.md for those types)",
                           "the missing tail cannot be recreated - look for a complete copy"]
    elif len(errs) > 0:
        r["verdict"], r["explanation"] = "DECODE_ERRORS", (
            f"container is readable but the decoder reported {len(errs)} error line(s)")
        r["next_steps"] = ["remux with error tolerance first, re-encode only if needed: "
                           "references/video.md#decode-errors (images.md / audio.md for those)"]
    elif r.get("bad_header") or r.get("png_errors"):
        r["verdict"], r["explanation"] = "BAD_HEADER", (
            "payload decodes, but header/checksum fields are wrong - strict players may refuse it")
        r["next_steps"] = ["rewrite the container/header without re-encoding: "
                           "references/audio.md#bad-header or images.md#png"]
    elif incompatible:
        r["verdict"], r["explanation"] = "INCOMPATIBLE_CODEC", (
            "the file is NOT corrupted - it decodes cleanly, but common players (QuickTime, "
            "Photos, iOS, many TVs) do not support " + ", ".join(incompatible))
        r["next_steps"] = ["play it in VLC/mpv to confirm the content is intact",
                           "or convert only the incompatible stream(s): "
                           "references/video.md#incompatible-codec"]
    else:
        r["verdict"], r["explanation"] = "OK", (
            "decodes cleanly with ffmpeg; if a specific app still refuses it, check the "
            "extension, file permissions/quarantine, or iCloud 'download pending' state")
    return report(r, flags)


def report(r, flags):
    if "--json" in flags:
        print(json.dumps(r, indent=2, ensure_ascii=False))
        return
    print(f"file:       {r['file']}")
    print(f"size:       {r['size']} bytes   zero bytes: {r.get('zero_ratio', 0):.1%}")
    print(f"signature:  {r['signature']}   container: {r.get('format')}   duration: {r.get('duration')}")
    if r.get("atoms"):
        print("atoms:      " + "  ".join(r["atoms"][:12]))
    for s in r["streams"]:
        print("stream:     " + ", ".join(f"{k}={v}" for k, v in s.items() if v is not None))
    if "decode_error_lines" in r:
        print(f"decode:     {r['decode_error_lines']} error line(s)")
        for l in r.get("decode_errors_sample", []):
            print("            " + l[:160])
    if r.get("apple_avfoundation") is not None:
        print(f"apple:      {json.dumps(r['apple_avfoundation'])}")
    for f in r["findings"]:
        print("finding:    " + f)
    for n in r["next_steps"]:
        print("next:       " + n)
    print(f"VERDICT: {r['verdict']} - {r['explanation']}")


if __name__ == "__main__":
    main()
