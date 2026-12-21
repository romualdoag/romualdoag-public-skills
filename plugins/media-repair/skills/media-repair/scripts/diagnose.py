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
    DECODE_ERRORS      container is fine, bitstream has damaged packets at the
                       strict decoder check (-err_detect crccheck+bitstream+buffer)
    BAD_HEADER         header fields wrong (e.g. WAV/RIFF size), payload intact
    ZEROED             file is (almost) all zero bytes -> nothing to repair here,
                       recover from the original medium/backups instead
    NOT_MEDIA          unknown signature / ffprobe cannot identify the file

Muxer/probe-only stderr noise is not damage (REPAIR-DECODE-FP #571): the null
muxer's non-monotonic dts warnings, `[mjpeg] overread` with exit 0 and intact
SOI/EOI markers (embedded preview data), and HEIC alphamerge size mismatches
(retried with -map 0:v:0 for stills). Those lines stay in the record as
informational (`decode_warnings`/`decode_benign_lines`/`decode_class`) and the
verdict stays OK; real decoder-origin lines remain DECODE_ERRORS. The JSON
record stores `decode_lines` (up to 8 unique scrubbed lines, truncated),
`decode_error_lines`, `decode_benign_lines`, `decode_errors_sample`,
`decode_warnings`, `decode_class`, `decode_strictness`, `decode_audio_only`
and `decode_retry` when a still was re-decoded without the alpha layer.

A complete JPEG followed by zero/fill padding after its last EOI is not
TRUNCATED: the bytes through that EOI decode cleanly under the strict flags
and the tail is only padding, so the verdict is OK with a finding
`trailing padding after EOI: N bytes` (record field trailing_padding_bytes).
The file is read once for both the exact zero ratio and the last-EOI/tail
stats; a JPEG cut mid-scan still has no final EOI and stays TRUNCATED.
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

# Decoder stderr classification (REPAIR-DECODE-FP #571): only real decoder
# failures are DECODE_ERRORS. The record keeps the first lines (deduplicated,
# truncated, scrubbed) so repair-list.csv/report can be triaged without a
# second ffmpeg pass.
DECODE_LINES_MAX = 8
DECODE_LINE_CHARS = 300
DECODE_STRICTNESS = "-err_detect crccheck+bitstream+buffer"
# Muxer/probe-only noise: the null muxer complaining about equal consecutive
# dts on playable multi-stream files, ffmpeg's auto-inserted alphamerge filter
# on HEIC stills whose auxiliary layer differs by a pixel, and the mjpeg
# decoder walking embedded preview data (only benign with exit 0 and SOI/EOI).
MUXER_DTS_RE = re.compile(
    r"^\[(?:out#[^\]\s]*/)?null @ 0xADDR\] .*non monotonically increasing dts to muxer\b")
ALPHAMERGE_RE = re.compile(
    r"^\[Parsed_alphamerge_\d+ @ 0xADDR\] Input frame sizes do not match\b")
MJPEG_OVERREAD_RE = re.compile(r"^\[mjpeg @ 0xADDR\] overread \d+\b")
# Decoder tags whose errors mean only the audio stream is damaged (video
# decoded cleanly -> copy video, re-encode audio).
AUDIO_DECODERS = {
    "aac", "aac_at", "aac_fixed", "ac3", "eac3", "alac", "dca", "truehd",
    "flac", "mp3", "mp3adu", "mp3adufloat", "mp3float", "mp3on4",
    "mp3on4float", "opus", "libopus", "vorbis", "libvorbis", "wmav1", "wmav2",
}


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


def _jpeg_scan(path, size, chunk=1 << 20):
    """One sequential pass over a JPEG: (exact zero ratio, tail info).

    Tracks the last EOI (FFD9) marker and the bytes that follow it. A
    complete JPEG followed by zero/fill padding is common in phone/Takeout
    exports; reading the file once here (instead of a zero-ratio pass plus a
    second scan for the marker) keeps padded files from being read twice.
    info is None when no EOI exists, else a dict with the last EOI offset and
    the trailing byte count/zeros/all-same stats.
    """
    zeros = 0
    eoi = None
    trailing_len = 0
    trailing_zeros = 0
    trailing_all_same = True
    trailing_fill = None
    prev_ff = False
    pos = 0
    with open(path, "rb") as f:
        while True:
            buf = f.read(chunk)
            if not buf:
                break
            zeros += buf.count(0)
            last_in = buf.rfind(b"\xff\xd9")
            boundary = prev_ff and buf[:1] == b"\xd9"
            if last_in >= 0 or boundary:
                if last_in >= 0:
                    eoi = pos + last_in
                    start = last_in + 2
                else:
                    eoi = pos - 1
                    start = 1
                tail = buf[start:]
                trailing_len = len(tail)
                trailing_zeros = tail.count(0)
                trailing_all_same = not tail or tail.count(tail[:1]) == len(tail)
                trailing_fill = tail[0] if tail else None
            elif eoi is not None:
                if trailing_fill is None:
                    trailing_fill = buf[0]
                if trailing_all_same and buf.count(bytes((trailing_fill,))) != len(buf):
                    trailing_all_same = False
                trailing_len += len(buf)
                trailing_zeros += buf.count(0)
            prev_ff = buf[-1:] == b"\xff"
            pos += len(buf)
    ratio = (zeros / size) if size else 1.0
    if eoi is None:
        return ratio, None
    return ratio, {"eoi": eoi, "trailing": trailing_len,
                   "zeros": trailing_zeros, "all_same": trailing_all_same}


def _jpeg_trailing_is_padding(info):
    """True when bytes after the last EOI are zero/fill padding (not image data).

    Allows a few stray non-zero bytes at the start of the tail (real exports
    have shown 9 non-zero bytes before megabytes of zeros), so the tail is
    padding when it is one repeated fill byte or >= 99% zero bytes.
    """
    n = info.get("trailing", 0)
    if n <= 0:
        return False
    if info.get("all_same"):
        return True
    return info.get("zeros", 0) * 100 >= n * 99


def ffprobe(path):
    rc, out, err = run(["ffprobe", "-v", "error", "-show_format", "-show_streams",
                        "-of", "json", path], timeout=120)
    try:
        data = json.loads(out) if out.strip() else {}
    except json.JSONDecodeError:
        data = {}
    return rc, data, err.strip()


def decode_test(path, full, map_first=False):
    # strict error detection: without it, e.g. the MP3 decoder conceals damage silently
    cmd = ["ffmpeg", "-nostdin", "-hide_banner", "-v", "error",
           "-err_detect", "crccheck+bitstream+buffer", "-i", path]
    if not full:
        cmd += ["-t", "600"]  # first 10 minutes is plenty for triage
    if map_first:
        # HEIC/AVIF stills with an auxiliary alpha layer of a different size
        # break the auto-inserted alphamerge graph; decode only the primary
        # video stream and retry before calling it a decode error.
        cmd += ["-map", "0:v:0"]
    cmd += ["-f", "null", "-"]
    rc, _, err = run(cmd, timeout=3600)
    lines = [_scrub_decode(l, path) for l in err.splitlines() if l.strip()]
    return rc, lines


def _scrub_decode(line, path):
    """Scrub addresses and the diagnosed path (ffmpeg may echo it) for storage."""
    line = _scrub(line)
    if path:
        for p in (path, os.path.abspath(path)):
            if p:
                line = line.replace(p, "FILE")
    return line


def _decode_lines_store(lines, max_n=DECODE_LINES_MAX):
    """First max_n unique lines, each truncated (stable across runs/OS)."""
    out, seen = [], set()
    for line in lines or []:
        line = (line or "").strip()[:DECODE_LINE_CHARS]
        if not line or line in seen:
            continue
        seen.add(line)
        out.append(line)
        if len(out) >= max_n:
            break
    return out


def _line_decoder(line):
    """Decoder tag of an ffmpeg log line (`[aac @ 0xADDR]`, `[aist#0:1/aac @ ...]`)."""
    m = re.match(r"^\[([^\]\s]+) @ 0xADDR\]", line or "")
    if not m:
        return ""
    tag = m.group(1)
    if "/" in tag:
        tag = tag.rsplit("/", 1)[1]
    if tag.startswith("dec:"):
        tag = tag[4:]
    return tag


def _jpeg_markers_ok(path, sig):
    """SOI at the start and EOI at the end (JPEG); embedded JPEG for HEIC/AVIF.

    The `[mjpeg] overread` line is only informational when ffmpeg exits 0 and
    the markers prove the main image (or the embedded preview) is intact
    (REPAIR-DECODE-FP #571).
    """
    try:
        if sig == "jpeg":
            if os.path.getsize(path) < 4:
                return False
            with open(path, "rb") as f:
                if f.read(2) != b"\xff\xd8":
                    return False
                f.seek(-2, os.SEEK_END)
                return f.read(2) == b"\xff\xd9"
        seen_soi, prev = False, b""
        with open(path, "rb") as f:
            while True:
                chunk = f.read(1 << 20)
                if not chunk:
                    return False
                data = prev + chunk
                if not seen_soi:
                    i = data.find(b"\xff\xd8")
                    if i < 0:
                        prev = data[-1:]
                        continue
                    seen_soi = True
                    data = data[i + 2:]
                if b"\xff\xd9" in data:
                    return True
                prev = data[-1:]
    except OSError:
        return False


def _audio_only_errors(lines):
    """True when every tagged line is from an audio decoder (video clean)."""
    tags = [_line_decoder(l) for l in lines]
    audio = [t for t in tags if t in AUDIO_DECODERS or t.startswith("pcm_")]
    other = [t for t in tags if t and t not in AUDIO_DECODERS
             and not t.startswith("pcm_")]
    return bool(audio) and not other


def classify_decode_lines(lines, rc, sig, path):
    """Split scrubbed stderr lines into (real, benign, classes).

    Real decoder-origin lines stay errors; muxer/probe-only noise is benign.
    An overread line is benign only with exit 0 AND intact SOI/EOI markers.
    A non-zero exit with no real line is never OK (synthetic error line).
    """
    real, benign, classes = [], [], {}
    overread_ok = rc == 0 and _jpeg_markers_ok(path, sig)
    for line in lines or []:
        if MUXER_DTS_RE.search(line):
            benign.append(line)
            kind = "muxer_dts"
        elif ALPHAMERGE_RE.search(line):
            benign.append(line)
            kind = "alphamerge"
        elif MJPEG_OVERREAD_RE.search(line) and overread_ok:
            benign.append(line)
            kind = "mjpeg_overread"
        else:
            real.append(line)
            kind = "decoder"
        classes[kind] = classes.get(kind, 0) + 1
    if rc != 0 and not real:
        real = list(lines) or ["ffmpeg exited with code %s" % rc]
        classes = {"decoder": len(real)}
        benign = []
    return real, benign, {k: v for k, v in classes.items() if v}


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

    jpeg_info = None
    if sig == "jpeg":
        zr, jpeg_info = _jpeg_scan(path, size)
    else:
        zr = zero_ratio(path, size, sample="--fast" in flags)
        if "--fast" in flags and (sig in STILL_SIGS or zr > _ZERO_SUSPECT):
            # The sample can miss a zeroed region outside it (REPAIR-GATES #231):
            # still images would skip the decode below, so the sampled ratio
            # would stand unchallenged; any other file with a suspicious sample
            # gets the exact ratio too, so the ZEROED early-return sees truth.
            zr = zero_ratio(path, size, sample=False)
    r["zero_ratio"] = round(zr, 4)
    r["fast_path"] = "--fast" in flags
    jpeg_padded = bool(sig == "jpeg" and jpeg_info
                       and jpeg_info["eoi"] is not None
                       and _jpeg_trailing_is_padding(jpeg_info))
    if (size == 0 or zr > 0.98) and not jpeg_padded:
        r["verdict"], r["explanation"] = "ZEROED", (
            "file is empty or (almost) entirely zero bytes; the data is not in this copy")
        r["next_steps"] = ["look for another copy (cloud, backup, original device)",
                           "if the original card/disk still exists: image it with ddrescue, "
                           "then run PhotoRec on the image (references/recovery.md)"]
        return report(r, flags)
    if zr > 0.30 and size > 65536 and not jpeg_padded:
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
        info = jpeg_info or {"eoi": -1, "trailing": 0}
        if info["eoi"] < 0:
            find("JPEG has no end-of-image marker (FFD9) - file was cut short")
            r["truncated_by_atoms"] = True
        elif _jpeg_trailing_is_padding(info):
            # A complete JPEG followed by zero/fill padding (phone/Takeout
            # exports): the image decodes; only the tail is padding.
            n = info["trailing"]
            find(f"trailing padding after EOI: {n} bytes")
            r["trailing_padding_bytes"] = n
        elif info["trailing"] > 4094:
            # EOI exists only earlier in the file (e.g. an embedded preview)
            # and is not the end of the decodable scan: keep TRUNCATED.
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
        decode_ran = False
        drc, raw_lines, rlines, retry = 0, [], [], None
        real_errs, benign_lines, classes = [], [], {}
    else:
        if "--fast" in flags:
            r["decode_skipped"] = False
        decode_ran = True
        drc, raw_lines = decode_test(path, "--full" in flags)
        rlines, retry = [], None
        if sig in STILL_SIGS and any(ALPHAMERGE_RE.search(l) for l in raw_lines):
            # Probe artifact on HEIC stills: retry the primary video stream
            # without the auxiliary alpha layer before calling it an error.
            retry = "-map 0:v:0"
            rrc, rlines = decode_test(path, "--full" in flags, map_first=True)
            r_real, r_benign, r_classes = classify_decode_lines(
                rlines, rrc, sig, path)
            real_errs = r_real
            benign_lines = list(raw_lines) + list(r_benign)
            classes = {"alphamerge": len(raw_lines)}
            for k, v in r_classes.items():
                classes[k] = classes.get(k, 0) + v
            drc = rrc
        else:
            real_errs, benign_lines, classes = classify_decode_lines(
                raw_lines, drc, sig, path)
        if retry:
            r["decode_retry"] = retry
    all_lines = list(raw_lines) + list(rlines)
    r["decode_lines"] = _decode_lines_store(all_lines)
    r["decode_error_lines"] = len(real_errs)
    r["decode_benign_lines"] = len(benign_lines)
    r["decode_errors_sample"] = _decode_lines_store(real_errs)
    r["decode_warnings"] = _decode_lines_store(benign_lines)
    if decode_ran:
        r["decode_exit"] = drc
        r["decode_strictness"] = DECODE_STRICTNESS
        r["decode_class"] = ("real" if real_errs else
                             "informational" if benign_lines else "clean")
        r["decode_audio_only"] = bool(real_errs) and _audio_only_errors(real_errs)
        if classes:
            r["decode_classes"] = classes
    else:
        r["decode_class"] = "skipped"
    if real_errs:
        for line in r["decode_errors_sample"][:3]:
            find("decoder: " + line)
    elif benign_lines:
        for line in r["decode_warnings"][:3]:
            find("decoder noise (informational, not damage): " + line)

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
    elif r.get("decode_error_lines", 0) > 0:
        n = r["decode_error_lines"]
        expl = (f"container is readable but the decoder reported {n} error line(s) "
                f"at {DECODE_STRICTNESS}")
        if r.get("decode_audio_only"):
            expl += " (audio stream only; video decoded cleanly)"
        r["verdict"], r["explanation"] = "DECODE_ERRORS", expl
        steps = []
        if r.get("decode_audio_only"):
            steps.append("copy the video and re-encode only the audio: "
                         "ffmpeg -nostdin -err_detect ignore_err -i IN -map 0:v? -c:v copy "
                         "-map 0:a? -c:a aac -b:a 192k OUT.mp4 "
                         "(references/audio.md#decode-errors)")
        steps.append("remux with error tolerance first, re-encode only if needed: "
                     "references/video.md#decode-errors (images.md / audio.md for those)")
        r["next_steps"] = steps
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
        if r.get("trailing_padding_bytes"):
            r["next_steps"] = [
                "trailing padding is harmless; trim it losslessly if you want a smaller "
                "file: references/images.md#trailing-data-after-eoi"]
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
        extra = (f", {r['decode_benign_lines']} informational line(s)"
                 if r.get("decode_benign_lines") else "")
        print(f"decode:     {r['decode_error_lines']} error line(s){extra}")
        for l in r.get("decode_errors_sample", [])[:3]:
            print("            " + l[:160])
        if not r.get("decode_error_lines"):
            for l in r.get("decode_warnings", [])[:3]:
                print("            (info) " + l[:160])
        if r.get("decode_retry"):
            print(f"retry:      {r['decode_retry']} (still image without alpha layer)")
    if r.get("apple_avfoundation") is not None:
        print(f"apple:      {json.dumps(r['apple_avfoundation'])}")
    for f in r["findings"]:
        print("finding:    " + f)
    for n in r["next_steps"]:
        print("next:       " + n)
    print(f"VERDICT: {r['verdict']} - {r['explanation']}")


if __name__ == "__main__":
    main()
