#!/usr/bin/env python3
"""Batch repair driver for media files diagnosed by scripts/diagnose.py.

Usage:
    python3 -I repair_batch.py plan --diagnose FILE [--out repair-plan.json]
    python3 -I repair_batch.py dry-run --plan repair-plan.json [--out dryrun.txt]
    python3 -I repair_batch.py apply --plan repair-plan.json --confirm TOKEN
                                   [--dryrun FILE] [--journal FILE] [--jobs N]
    python3 -I repair_batch.py undo JOURNAL [--dry-run] [--jobs N]
    python3 -I repair_batch.py replace --plan repair-plan.json --journal FILE
                                   [--dry-run | --confirm TOKEN]
                                   [--backup-dir DIR] [--out FILE]

`plan` reads a diagnose.jsonl produced by scripts/scan.py (or the consolidate
repair stage) and picks the least invasive documented recipe per broken file:
container remux (-c copy), targeted audio/video/image re-encode, PNG CRC
rewrite, WAV header rewrite, or a lossless JPEG trailing-padding trim.  Healthy
files (OK), skipped rows and INCOMPATIBLE_CODEC (convert stage) never enter the
plan.  Files that cannot be repaired locally (MISSING_INDEX without untrunc and
a reference clip, NOT_MEDIA/HEIC with a destroyed header, ZEROED, unsupported
truncated containers) are listed as `manual` with the reason and are never
attempted.

Safety model (same as the other media stages):
  - every repair writes a NEW `<stem>_fixed.<ext>` beside the original; the
    original is never opened for writing, hashed before and after;
  - `apply` needs the confirmation token printed by `dry-run` (first 8 hex of
    SHA-256(plan bytes + dry-run bytes + b"repair")); a missing/other token or
    an edited plan after the dry-run exits 6, changed inputs/plan stale exits 5;
  - every output is re-diagnosed with diagnose.py --full and only VERDICT: OK
    is kept; failures are removed and journaled (`failed`); manual rows are
    journaled (`manual`) without touching the file;
  - the journal is appended with flush + fsync in plan order and rewritten
    atomically at the end, so it is byte-identical for --jobs 1 and N and
    resumable after a kill; Ctrl+C exits 130;
  - `undo` deletes only `_fixed` files the journal created whose SHA-256 still
    matches; a modified file is refused, never deleted; nothing else is ever
    removed;
  - `replace` is a separate opt-in step with its own dry-run/token: each
    verified pair goes through replace_original.py with --keep-mtime and
    --move-fixed, and under media-consolidate the backup goes to
    STATE/repair-backups/<rel> (outside every source/work/dest root);
  - metadata is restored with `exiftool -tagsFromFile ... -o` (never
    `-overwrite_original`); JPEG re-encodes keep `-noautorotate`;
  - any path inside a *.photoslibrary bundle is refused before touching it.

Exit codes: 0 ok, 1 refused/failed, 2 usage error, 3 some recipe failed
(output removed and journaled), 5 stale plan/inputs, 6 token mismatch or
missing approval, 130 interrupted (journal kept; re-run to resume).
Python 3.9+ standard library only; subprocess argument lists only (no shell).
"""
import concurrent.futures as cf
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import medialib as ml  # noqa: E402

STAGE = "repair"
TOOL = "media-repair"
PLAN_SCHEMA = 1
PLAN_NAME = "repair-plan.json"
DRYRUN_NAME = "dryrun.txt"
JOURNAL_NAME = "journal.jsonl"
REPLACE_DRYRUN_NAME = "replace-dryrun.txt"
DIAG = os.path.join(HERE, "diagnose.py")
PNG_FIX = os.path.join(HERE, "png_fix_crc.py")
REPLACE = os.path.join(HERE, "replace_original.py")

EXIT_OK, EXIT_REFUSED, EXIT_USAGE, EXIT_PARTIAL = 0, 1, 2, 3
EXIT_STALE, EXIT_TOKEN = 5, 6

MP4_EXTS = {"mp4", "m4v", "mov", "3gp", "3g2", "m4a"}
REMUX_EXTS = MP4_EXTS | {"mkv", "webm", "avi"}
AUDIO_EXTS = {"mp3", "wav", "flac", "ogg", "m4a"}
IMAGE_EXTS = {"jpg", "jpeg", "png"}
HEALTHY_VERDICTS = {"OK", "SKIPPED", "INCOMPATIBLE_CODEC"}
AUDIO_DECODER_TAGS = {
    "aac", "aac_at", "aac_fixed", "ac3", "eac3", "alac", "dca", "truehd",
    "flac", "mp3", "mp3adu", "mp3adufloat", "mp3float", "mp3on4",
    "mp3on4float", "opus", "libopus", "vorbis", "libvorbis", "wmav1", "wmav2",
}
RECIPE_MANUAL = "manual"
RECIPE_PNG_FIX = "png_fix_crc"
RECIPE_WAV = "wav_header"
RECIPE_REMUX = "remux"
RECIPE_AUDIO = "reencode_audio"
RECIPE_VIDEO = "reencode_video"
RECIPE_JPEG = "reencode_jpeg"
RECIPE_PNG = "reencode_png"
RECIPE_TRIM_JPEG = "trim_jpeg"


# ---------------------------------------------------------------- helpers
def die(msg, code=EXIT_REFUSED):
    sys.stderr.write(str(msg) + "\n")
    sys.exit(code)


def die_usage(msg):
    sys.stderr.write(str(msg) + "\n")
    sys.exit(EXIT_USAGE)


def die_stale(msg):
    sys.stderr.write(str(msg) + "\n")
    sys.exit(EXIT_STALE)


def die_token(msg):
    sys.stderr.write(str(msg) + "\n")
    sys.exit(EXIT_TOKEN)


def sha256_bytes(data):
    return hashlib.sha256(data).hexdigest()


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _json_bytes(obj):
    return (json.dumps(obj, indent=2, sort_keys=True, ensure_ascii=False) + "\n").encode("utf-8")


def _journal_line(rec):
    return json.dumps(rec, sort_keys=True, ensure_ascii=False) + "\n"


def atomic_write(path, data):
    tmp = path + ".tmp"
    with open(tmp, "wb") as fh:
        fh.write(data)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, path)


def _ext(path):
    return os.path.splitext(path)[1].lower().lstrip(".")


def _sniff_ext(rec, path):
    sig = rec.get("signature")
    if isinstance(sig, str) and sig:
        return sig.lower()
    ext = _ext(path)
    if ext in ("jpg", "jpe"):
        return "jpeg"
    return ext


def _scrub(line, paths=()):
    """Scrub volatile ffmpeg addresses and file paths for deterministic journals."""
    line = re.sub(r"0[xX](?!ADDR\b)[0-9a-fA-F]+", "0xADDR", line)
    line = re.sub(r"(\[[^\s\[\]@]+ @ )(?:0[xX])?[0-9a-fA-F]{4,}(?![0-9a-fA-F])",
                  r"\g<1>0xADDR", line)
    for p in paths:
        if not p:
            continue
        for form in (p, os.path.abspath(p)):
            if form:
                line = line.replace(form, "FILE")
    return line


def _detail_from_stderr(text, paths=()):
    lines = []
    for raw in (text or "").splitlines():
        line = _scrub(raw.strip(), paths)[:300]
        if line and line not in lines:
            lines.append(line)
        if len(lines) >= 3:
            break
    return " | ".join(lines)[:600]


def _run(cmd, timeout=3600, track=None, untrack=None, abort=None):
    """Run an argv list (never a shell); returns (rc, stdout, stderr)."""
    try:
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                text=True, encoding="utf-8", errors="replace",
                                stdin=subprocess.DEVNULL)
    except OSError as exc:
        return 127, "", str(exc)
    if track is not None:
        track(proc)
    try:
        if abort is not None and abort.is_set():
            try:
                proc.kill()
            except OSError:
                pass
        try:
            out, err = proc.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            try:
                proc.kill()
            except OSError:
                pass
            out, err = proc.communicate()
            return 124, out or "", (err or "") + "\ntimeout after %ss" % timeout
        return proc.returncode, out or "", err or ""
    finally:
        if untrack is not None:
            untrack(proc)


def _ffprobe_streams(path):
    rc, out, _err = _run(["ffprobe", "-v", "error", "-show_streams", "-show_format",
                          "-of", "json", path], timeout=120)
    if rc != 0:
        return [], {}
    try:
        data = json.loads(out) if out.strip() else {}
    except ValueError:
        return [], {}
    return data.get("streams") or [], data.get("format") or {}


def _stream_kind(s):
    return str(s.get("codec_type") or "")


def _audio_stream(streams):
    for s in streams:
        if _stream_kind(s) == "audio":
            return s
    return None


def _video_stream(streams):
    for s in streams:
        if _stream_kind(s) == "video" and s.get("disposition", {}).get("attached_pic") != 1:
            return s
    return None


def _audio_bitrate(sample_rate, channels):
    """Compatible AAC bitrate for the source audio layout (keeps low rates small)."""
    try:
        rate = int(sample_rate or 0)
    except (TypeError, ValueError):
        rate = 0
    try:
        ch = int(channels or 0)
    except (TypeError, ValueError):
        ch = 0
    if ch <= 1 and 0 < rate <= 8000:
        return "32k"
    if ch <= 1:
        return "64k"
    if 0 < rate <= 22050:
        return "96k"
    return "128k"


def _lines_audio_only(lines):
    tags = []
    for line in lines or []:
        m = re.match(r"^\[([^\]\s]+) @ 0xADDR\]", line or "")
        if not m:
            continue
        tag = m.group(1)
        if "/" in tag:
            tag = tag.rsplit("/", 1)[1]
        if tag.startswith("dec:"):
            tag = tag[4:]
        if tag:
            tags.append(tag)
    audio = [t for t in tags if t in AUDIO_DECODER_TAGS or t.startswith("pcm_")]
    other = [t for t in tags if t and t not in AUDIO_DECODER_TAGS
             and not t.startswith("pcm_")]
    return bool(audio) and not other


def _jpeg_marker_info(path):
    """Cheap marker scan: (has_soi, last_eoi, trailing_len, trailing_is_padding)."""
    try:
        size = os.path.getsize(path)
        with open(path, "rb") as fh:
            head = fh.read(2)
            if head != b"\xff\xd8":
                return False, -1, 0, False
            fh.seek(0)
            data = fh.read()
    except OSError:
        return False, -1, 0, False
    eoi = data.rfind(b"\xff\xd9")
    if eoi < 0:
        return True, -1, 0, False
    tail = data[eoi + 2:]
    n = len(tail)
    if n <= 0:
        return True, eoi, 0, False
    if len(set(tail)) == 1:
        return True, eoi, n, True
    zeros = tail.count(0)
    return True, eoi, n, (zeros * 100 >= n * 99)


# ---------------------------------------------------------------- plan
def _manual_item(path, sha, st, rec, reason, sig):
    return {
        "path": os.path.abspath(path),
        "sha256": sha,
        "size": st.st_size,
        "mtime_ns": st.st_mtime_ns,
        "verdict": rec.get("verdict"),
        "signature": sig,
        "recipe": RECIPE_MANUAL,
        "manual": True,
        "lossless": False,
        "output": _output_name(path),
        "reason": reason,
        "params": {},
    }


def _output_name(path):
    stem, ext = os.path.splitext(path)
    return stem + "_fixed" + ext


def choose_recipe(rec, path, streams=None):
    """Return (recipe, manual, lossless, reason, params) for one diagnose record.

    Uses the fields diagnose.py already captured (verdict, decode_lines,
    decode_audio_only, decode_class, trailing_padding_bytes, streams) so the
    planner never decodes a file a second time.  A JPEG flagged TRUNCATED is
    re-checked with a cheap EOI marker scan: a complete image followed only by
    padding is trimmed losslessly instead of re-encoded.
    """
    verdict = rec.get("verdict")
    sig = _sniff_ext(rec, path)
    ext = _ext(path)
    streams = streams if streams is not None else (rec.get("streams") or [])
    audio = _audio_stream(streams)
    video = _video_stream(streams)
    has_video = video is not None
    params = {}
    findings = rec.get("findings")
    ftext = " ".join(findings) if isinstance(findings, list) else str(findings or "")
    if "missing mandatory atoms" in ftext.lower() or "broken header" in ftext.lower():
        if sig in ("heic", "heif", "avif") or ext in ("heic", "heif", "avif"):
            return (RECIPE_MANUAL, True, False,
                    "restore from backup: HEIC/HEIF missing mandatory atoms "
                    "(broken header); no local repair", {})

    if verdict == "NOT_MEDIA":
        if sig in ("heic", "heif", "avif") or ext in ("heic", "heif", "avif"):
            return (RECIPE_MANUAL, True, False,
                    "restore from backup: HEIC/HEIF header destroyed "
                    "(missing mandatory atoms); no local repair", {})
        return (RECIPE_MANUAL, True, False,
                "restore from backup: not media or header destroyed "
                "(ffprobe found no stream)", {})
    if verdict == "ZEROED":
        return (RECIPE_MANUAL, True, False,
                "restore from backup: data is not in this copy (zeroed)", {})
    if verdict == "ERROR":
        return (RECIPE_MANUAL, True, False,
                "diagnosis failed (ERROR); re-run scan", {})
    if verdict == "MISSING_INDEX":
        return (RECIPE_MANUAL, True, False,
                "needs untrunc + a healthy reference clip from the same device "
                "(manual; not attempted)", {})
    if verdict == "TRUNCATED":
        if sig in ("jpeg", "jpg") or ext in ("jpg", "jpeg", "jpe"):
            has_soi, eoi, trailing, padded = _jpeg_marker_info(path)
            if has_soi and eoi >= 0 and padded:
                return (RECIPE_TRIM_JPEG, False, True,
                        "complete JPEG with trailing padding after EOI; lossless trim", {})
            if has_soi and eoi >= 0 and trailing == 0:
                return ("skip", False, False,
                        "JPEG has a final EOI and no trailing padding; not broken", {})
            return (RECIPE_JPEG, False, False,
                    "JPEG cut short (no final EOI); re-encode what decodes (-noautorotate)", {})
        if sig == "png" or ext == "png":
            return (RECIPE_PNG, False, False,
                    "PNG truncated; re-encode what decodes", {})
        if sig == "wav" or ext == "wav":
            return (RECIPE_WAV, False, True,
                    "WAV truncated/header wrong; rewrite container header (-c copy)", {})
        if audio is None and video is None:
            return (RECIPE_MANUAL, True, False,
                    "restore from backup: no readable audio/video stream in the "
                    "truncated file (header/index destroyed)", {})
        if sig == "mp4" or ext in MP4_EXTS:
            if audio is not None and not has_video:
                return _audio_params(audio, "truncated audio MP4; remux -c copy",
                                     has_video)
            return (RECIPE_REMUX, False, True,
                    "truncated MP4/MOV container; remux readable part (-c copy)", {})
        if sig in ("matroska", "avi") or ext in ("mkv", "webm", "avi"):
            return (RECIPE_REMUX, False, True,
                    "truncated %s container; remux readable part (-c copy)" % sig, {})
        if sig in ("mp3", "flac", "ogg") or ext in ("mp3", "flac", "ogg"):
            return _audio_params(audio, "truncated audio; re-encode only the audio",
                                 has_video)
        if sig in ("heic", "heif", "avif") or ext in ("heic", "heif", "avif"):
            return (RECIPE_MANUAL, True, False,
                    "restore from backup: truncated HEIC/HEIF has no safe batch recipe", {})
        return (RECIPE_MANUAL, True, False,
                "restore from backup: truncated %s has no safe batch recipe"
                % (sig or ext or "file"), {})
    if verdict == "BAD_HEADER":
        if sig == "png" or ext == "png" or rec.get("png_errors"):
            return (RECIPE_PNG_FIX, False, True,
                    "PNG chunk CRC mismatch; recompute checksums with png_fix_crc.py", {})
        if sig == "wav" or ext == "wav":
            return (RECIPE_WAV, False, True,
                    "WAV RIFF header size wrong; rewrite header (-c copy)", {})
        if sig in ("jpeg", "jpg") or ext in ("jpg", "jpeg", "jpe"):
            return (RECIPE_JPEG, False, False,
                    "JPEG header/bitstream bad; re-encode what decodes (-noautorotate)", {})
        return (RECIPE_MANUAL, True, False,
                "restore from backup: bad header on %s has no safe batch recipe"
                % (sig or ext or "file"), {})
    if verdict == "DECODE_ERRORS":
        audio_only = bool(rec.get("decode_audio_only"))
        if not audio_only:
            lines = rec.get("decode_errors_sample") or rec.get("decode_lines") or []
            audio_only = _lines_audio_only(lines)
        if audio_only:
            return _audio_params(audio, "audio stream fails decode; copy video and "
                                          "re-encode only the audio (preserve rate/channels)",
                                 has_video)
        if sig in ("jpeg", "jpg") or ext in ("jpg", "jpeg", "jpe"):
            return (RECIPE_JPEG, False, False,
                    "JPEG decode errors; re-encode what decodes (-noautorotate)", {})
        if sig == "png" or ext == "png":
            return (RECIPE_PNG, False, False,
                    "PNG decode errors; re-encode what decodes", {})
        if not has_video and (audio is not None or ext in AUDIO_EXTS):
            return _audio_params(audio, "audio decode errors; re-encode only the audio",
                                 has_video)
        return (RECIPE_VIDEO, False, False,
                "video/bitstream decode errors; targeted re-encode (libx264 + AAC)", {})
    return (RECIPE_MANUAL, True, False,
            "restore from backup: unsupported verdict %r" % (verdict,), {})


def _audio_params(audio, reason, has_video=False):
    params = {"has_video": bool(has_video)}
    if audio:
        sr = audio.get("sample_rate")
        ch = audio.get("channels")
        params["sample_rate"] = int(sr) if sr not in (None, "") else None
        params["channels"] = int(ch) if ch not in (None, "") else None
    params["bitrate"] = _audio_bitrate(params.get("sample_rate"), params.get("channels"))
    return (RECIPE_AUDIO, False, False, reason, params)


def cmd_plan(args):
    opts = _parse_opts(args, {"--diagnose": True, "--out": True})
    diag_path = opts.get("--diagnose")
    if not diag_path or not os.path.isfile(diag_path):
        die_usage("plan: --diagnose FILE is required (a diagnose.jsonl)")
    diag_path = os.path.abspath(diag_path)
    out = os.path.abspath(opts.get("--out") or os.path.join(os.path.dirname(diag_path), PLAN_NAME))
    ml.refuse_if_photos_library(diag_path, out, what="diagnose/plan")
    with open(diag_path, "rb") as fh:
        diag_bytes = fh.read()
    rows = []
    for line in diag_bytes.decode("utf-8", "replace").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            rec = json.loads(line)
        except ValueError:
            continue
        if isinstance(rec, dict) and rec.get("path"):
            rows.append(rec)
    rows.sort(key=lambda r: os.path.abspath(r["path"]))
    items, skipped = [], {}
    for rec in rows:
        path = os.path.abspath(rec["path"])
        verdict = rec.get("verdict")
        if verdict in HEALTHY_VERDICTS:
            skipped[verdict] = skipped.get(verdict, 0) + 1
            continue
        ml.refuse_if_photos_library(path, what="source file")
        if not os.path.isfile(path):
            skipped["missing"] = skipped.get("missing", 0) + 1
            continue
        try:
            st = os.stat(path)
            sha = sha256_file(path)
        except OSError:
            skipped["unreadable"] = skipped.get("unreadable", 0) + 1
            continue
        streams = rec.get("streams")
        if not isinstance(streams, list) or not streams:
            streams, _fmt = _ffprobe_streams(path)
        recipe, manual, lossless, reason, params = choose_recipe(rec, path, streams)
        if recipe == "skip":
            skipped["not_broken"] = skipped.get("not_broken", 0) + 1
            continue
        sig = _sniff_ext(rec, path)
        item = {
            "path": path,
            "sha256": sha,
            "size": st.st_size,
            "mtime_ns": st.st_mtime_ns,
            "verdict": verdict,
            "signature": sig,
            "recipe": recipe,
            "manual": bool(manual),
            "lossless": bool(lossless),
            "output": _output_name(path),
            "reason": reason,
            "params": params,
        }
        items.append(item)
    plan = {
        "tool": TOOL,
        "schema": PLAN_SCHEMA,
        "kind": "repair-plan",
        "stage": STAGE,
        "diagnose_path": diag_path,
        "diagnose_sha256": sha256_bytes(diag_bytes),
        "items": items,
        "skipped": skipped,
    }
    data = _json_bytes(plan)
    atomic_write(out, data)
    counts = {}
    for it in items:
        counts[it["recipe"]] = counts.get(it["recipe"], 0) + 1
    summary = ", ".join("%s=%d" % (k, counts[k]) for k in sorted(counts)) or "none"
    print("repair plan: %d file(s) planned (%s), %d skipped -> %s"
          % (len(items), summary, sum(skipped.values()), out))


# ---------------------------------------------------------------- validation
def load_plan(path):
    ml.refuse_if_photos_library(path, what="plan")
    try:
        with open(path, "rb") as fh:
            raw = fh.read()
        plan = json.loads(raw.decode("utf-8"))
    except (OSError, ValueError) as exc:
        die_usage("cannot read plan %s: %s" % (path, exc))
    if not isinstance(plan, dict) or plan.get("kind") != "repair-plan" \
            or plan.get("schema") != PLAN_SCHEMA:
        die_usage("unsupported repair plan %s (need kind=repair-plan schema=%d)"
                  % (path, PLAN_SCHEMA))
    return plan, raw


def plan_stale_reason(plan):
    """None when the plan still matches diagnose.jsonl and every source file."""
    diag_path = plan.get("diagnose_path")
    want = plan.get("diagnose_sha256")
    if isinstance(diag_path, str) and diag_path:
        try:
            with open(diag_path, "rb") as fh:
                got = sha256_bytes(fh.read())
        except OSError:
            return "diagnose.jsonl is missing: %s" % diag_path
        if want and got != want:
            return "diagnose.jsonl changed since the plan (sha %s -> %s)" % (want, got)
    for it in plan.get("items") or []:
        path = it.get("path")
        if not isinstance(path, str) or not path:
            return "plan item without path"
        try:
            st = os.stat(path)
        except OSError:
            return "source file is missing: %s" % path
        if st.st_size != it.get("size"):
            return "source file size changed: %s" % path
        if st.st_mtime_ns != it.get("mtime_ns"):
            return "source file mtime changed: %s" % path
        try:
            sha = sha256_file(path)
        except OSError:
            return "source file is unreadable: %s" % path
        if it.get("sha256") and sha != it.get("sha256"):
            return "source file content changed: %s" % path
    return None


def _plan_token(plan_bytes, dry_bytes):
    return sha256_bytes(plan_bytes + dry_bytes + STAGE.encode())[:8]


# ---------------------------------------------------------------- dry-run
def cmd_dryrun(args):
    opts = _parse_opts(args, {"--plan": True, "--out": True})
    plan_path = opts.get("--plan")
    if not plan_path or not os.path.isfile(plan_path):
        die_usage("dry-run: --plan FILE is required")
    plan_path = os.path.abspath(plan_path)
    plan, plan_bytes = load_plan(plan_path)
    out = os.path.abspath(opts.get("--out") or
                          os.path.join(os.path.dirname(plan_path), DRYRUN_NAME))
    ml.refuse_if_photos_library(out, what="dry-run output")
    stale = plan_stale_reason(plan)
    if stale:
        die_stale("dry-run: plan is stale (%s); re-run plan" % stale)
    items = plan.get("items") or []
    counts, manual_reasons = {}, {}
    total_bytes = 0
    for it in items:
        rec = it.get("recipe") or RECIPE_MANUAL
        counts[rec] = counts.get(rec, 0) + 1
        if rec == RECIPE_MANUAL:
            reason = it.get("reason") or "manual"
            manual_reasons[reason] = manual_reasons.get(reason, 0) + 1
        else:
            try:
                total_bytes += int(it.get("size") or 0)
            except (TypeError, ValueError):
                pass
    lines = ["repair batch dry-run",
             "plan: %s" % os.path.basename(plan_path),
             "plan_sha256: %s" % sha256_bytes(plan_bytes),
             "files: %d" % len(items)]
    for k in sorted(counts):
        lines.append("recipe %s: %d" % (k, counts[k]))
    for k in sorted(manual_reasons):
        lines.append("manual %s: %d" % (k, manual_reasons[k]))
    lines.append("outputs: %d new file(s), forecast %d bytes (upper bound: source sizes)"
                 % (len(items) - counts.get(RECIPE_MANUAL, 0), total_bytes))
    # disk forecast: outputs are new files beside the originals
    volumes = {}
    for it in items:
        if (it.get("recipe") or RECIPE_MANUAL) == RECIPE_MANUAL:
            continue
        folder = os.path.dirname(it.get("path") or ".")
        vol = ml.storage_volume(folder)
        key = vol.get("key")
        entry = volumes.setdefault(key, {"anchor": vol.get("anchor"), "bytes": 0,
                                         "sample": vol.get("sample")})
        entry["bytes"] += int(it.get("size") or 0)
    for key in sorted(volumes, key=lambda x: str(volumes[x]["anchor"])):
        v = volumes[key]
        free = ml.storage_free_bytes(v["sample"]) if v.get("sample") else None
        lines.append("disk %s: need %d bytes, free %s"
                     % (v.get("anchor"), v["bytes"],
                        "unknown" if free is None else str(free)))
    report = "\n".join(lines) + "\n"
    dry_bytes = report.encode("utf-8")
    atomic_write(out, dry_bytes)
    token = _plan_token(plan_bytes, dry_bytes)
    sys.stdout.write(report)
    print("CONFIRM TOKEN: %s" % token)


# ---------------------------------------------------------------- recipes
def _base_ffmpeg(inp, out):
    return ["ffmpeg", "-nostdin", "-hide_banner", "-v", "error", "-n",
            "-err_detect", "ignore_err", "-i", inp]


def _recipe_argv(item):
    recipe = item.get("recipe")
    src, out = item["path"], item["output"]
    ext = _ext(out)
    if recipe == RECIPE_PNG_FIX:
        return [sys.executable, "-I", PNG_FIX, src, out]
    if recipe == RECIPE_TRIM_JPEG:
        return None  # handled in-process (lossless copy)
    if recipe == RECIPE_REMUX:
        cmd = ["ffmpeg", "-nostdin", "-hide_banner", "-v", "error", "-n",
               "-err_detect", "ignore_err"]
        if ext in MP4_EXTS:
            cmd += ["-fflags", "+genpts+discardcorrupt", "-i", src,
                    "-map", "0", "-c", "copy", "-movflags", "+faststart",
                    "-map_metadata", "0", out]
        elif ext == "avi":
            cmd += ["-fflags", "+genpts", "-i", src, "-map", "0", "-c", "copy", out]
        else:
            cmd += ["-fflags", "+genpts+discardcorrupt", "-i", src,
                    "-map", "0", "-c", "copy", "-map_metadata", "0", out]
        return cmd
    if recipe == RECIPE_WAV:
        cmd = _base_ffmpeg(src, out)
        cmd += ["-map", "0", "-c", "copy", out]
        return cmd
    if recipe == RECIPE_AUDIO:
        params = item.get("params") or {}
        cmd = ["ffmpeg", "-nostdin", "-hide_banner", "-v", "error", "-n",
               "-err_detect", "ignore_err", "-i", src]
        if _item_has_video(item):
            cmd += ["-map", "0:v:0"]
        cmd += ["-map", "0:a:0", "-c:v", "copy", "-c:a", "aac",
                "-b:a", str(params.get("bitrate") or "128k")]
        if params.get("sample_rate"):
            cmd += ["-ar", str(params["sample_rate"])]
        if params.get("channels"):
            cmd += ["-ac", str(params["channels"])]
        cmd += ["-af", "aresample=async=1"]
        if ext in MP4_EXTS:
            cmd += ["-movflags", "+faststart"]
        cmd += ["-map_metadata", "0", out]
        return cmd
    if recipe == RECIPE_VIDEO:
        cmd = ["ffmpeg", "-nostdin", "-hide_banner", "-v", "error", "-n",
               "-err_detect", "ignore_err", "-fflags", "+discardcorrupt", "-i", src,
               "-map", "0:v?", "-map", "0:a?",
               "-c:v", "libx264", "-crf", "18", "-preset", "medium",
               "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "192k"]
        if ext in MP4_EXTS:
            cmd += ["-movflags", "+faststart"]
        cmd += ["-map_metadata", "0", out]
        return cmd
    if recipe in (RECIPE_JPEG, RECIPE_PNG):
        cmd = ["ffmpeg", "-nostdin", "-hide_banner", "-v", "error", "-n",
               "-err_detect", "ignore_err"]
        if recipe == RECIPE_JPEG:
            cmd += ["-noautorotate"]
        cmd += ["-i", src, "-frames:v", "1", "-update", "1"]
        if recipe == RECIPE_JPEG:
            cmd += ["-q:v", "2"]
        cmd += [out]
        return cmd
    return None


def _item_has_video(item):
    params = item.get("params") or {}
    if "has_video" in params:
        return bool(params.get("has_video"))
    return item.get("signature") not in ("mp3", "flac", "ogg", "wav") and \
        _ext(item["path"]) not in ("mp3", "flac", "ogg", "wav")


def _restore_metadata(src, out):
    """Copy metadata with exiftool -tagsFromFile ... -o (never overwrite)."""
    if not shutil.which("exiftool"):
        return False
    stem, ext = os.path.splitext(out)
    tmp = stem + ".meta" + ext
    try:
        if os.path.exists(tmp):
            os.remove(tmp)
        rc, _o, _e = _run(["exiftool", "-tagsFromFile", src, "-all:all", "-o", tmp, out],
                          timeout=300)
        if rc == 0 and os.path.isfile(tmp):
            os.replace(tmp, out)
            return True
    except OSError:
        pass
    try:
        if os.path.exists(tmp):
            os.remove(tmp)
    except OSError:
        pass
    return False


def _stream_signature(streams):
    out = []
    for s in streams:
        if s.get("disposition", {}).get("attached_pic") == 1:
            continue
        out.append({
            "type": _stream_kind(s),
            "codec": s.get("codec_name"),
            "width": s.get("width"),
            "height": s.get("height"),
            "sample_rate": s.get("sample_rate"),
            "channels": s.get("channels"),
        })
    return sorted(out, key=lambda x: (x["type"], str(x["codec"])))


def _decoded_md5(path):
    rc, out, _err = _run(["ffmpeg", "-nostdin", "-hide_banner", "-v", "error",
                          "-i", path, "-f", "md5", "-"], timeout=1800)
    if rc != 0:
        return None
    line = (out or "").strip().splitlines()
    return line[-1] if line else None


def _duration(streams, fmt, kind):
    for s in streams:
        if _stream_kind(s) == kind:
            try:
                return float(s.get("duration"))
            except (TypeError, ValueError):
                pass
    try:
        return float(fmt.get("duration"))
    except (TypeError, ValueError):
        return None


def _video_identity(streams):
    v = _video_stream(streams)
    if not v:
        return None
    return {
        "codec": v.get("codec_name"),
        "width": v.get("width"),
        "height": v.get("height"),
        "nb_frames": v.get("nb_frames"),
        "duration": v.get("duration"),
    }


def _lossless_check(recipe, src, out, orig_rec):
    """Return (ok, detail, audio_delta_s, duration_delta_s)."""
    orig_streams, orig_fmt = _ffprobe_streams(src)
    fixed_streams, fixed_fmt = _ffprobe_streams(out)
    audio_delta = None
    dur_delta = None
    try:
        od = _duration(orig_streams, orig_fmt, "audio")
        fd = _duration(fixed_streams, fixed_fmt, "audio")
        if od is not None and fd is not None:
            audio_delta = round(fd - od, 6)
        odf = float(orig_fmt.get("duration")) if orig_fmt.get("duration") else None
        fdf = float(fixed_fmt.get("duration")) if fixed_fmt.get("duration") else None
        if odf is not None and fdf is not None:
            dur_delta = round(fdf - odf, 6)
    except (TypeError, ValueError):
        pass
    if recipe == RECIPE_TRIM_JPEG:
        try:
            with open(src, "rb") as fh:
                raw = fh.read()
            eoi = raw.rfind(b"\xff\xd9")
            with open(out, "rb") as fh:
                fixed = fh.read()
            if eoi >= 0 and fixed == raw[:eoi + 2]:
                return True, None, None, None
        except OSError:
            pass
        return False, "trim_jpeg output is not the original prefix through EOI", None, None
    if recipe in (RECIPE_PNG_FIX, RECIPE_WAV):
        a, b = _decoded_md5(src), _decoded_md5(out)
        if a and b and a == b:
            return True, None, audio_delta, dur_delta
        return False, "lossless recipe changed decoded pixels/audio", audio_delta, dur_delta
    if recipe == RECIPE_REMUX:
        a, b = _stream_signature(orig_streams), _stream_signature(fixed_streams)
        if a != b:
            return False, "remux changed stream codecs/layout", audio_delta, dur_delta
        return True, None, audio_delta, dur_delta
    if recipe == RECIPE_AUDIO:
        ov = _video_identity(orig_streams)
        fv = _video_identity(fixed_streams)
        if ov != fv:
            return False, "reencode_audio changed the copied video stream", audio_delta, dur_delta
        return True, None, audio_delta, dur_delta
    return True, None, audio_delta, dur_delta


def _diagnose_output(path):
    rc, out, err = _run([sys.executable, "-I", DIAG, path, "--json", "--full"],
                        timeout=7200)
    if rc == 0 and out.strip():
        try:
            rec = json.loads(out)
            if isinstance(rec, dict):
                return rec
        except ValueError:
            pass
    return {"verdict": "ERROR",
            "explanation": ("diagnose.py failed: " + (err or out or "no output")[-300:])}


def _temp_output(out):
    folder = os.path.dirname(out)
    stem, ext = os.path.splitext(os.path.basename(out))
    return os.path.join(folder, "." + stem + ".repair-batch.part" + ext)


def run_item(item, abort=None, track=None, untrack=None, slow_s=None):
    """Run one plan item; returns a deterministic journal record (no time).

    The recipe writes to a hidden temp beside the final output; the main
    thread renames it into place when it commits the journal line, so a kill
    never leaves a final `_fixed` file that the journal does not know about.
    """
    src = item["path"]
    out = item["output"]
    recipe = item.get("recipe")
    base = {
        "op": "repair",
        "source": src,
        "source_sha256": item.get("sha256"),
        "verdict": item.get("verdict"),
        "recipe": recipe,
        "output": None,
        "output_sha256": None,
        "output_size": None,
        "status": "failed",
        "reason": None,
    }
    if item.get("manual") or recipe == RECIPE_MANUAL:
        base["status"] = "manual"
        base["reason"] = item.get("reason") or "manual: restore from backup"
        return base
    if abort is not None and abort.is_set():
        return None
    if os.path.exists(out):
        base["reason"] = "output already exists: %s" % out
        return base
    temp = _temp_output(out)
    try:
        if os.path.lexists(temp):
            if os.path.islink(temp) or not os.path.isfile(temp):
                base["reason"] = "temp output path is not a regular file: %s" % temp
                return base
            os.remove(temp)
    except OSError as exc:
        base["reason"] = "cannot clear stale temp %s: %s" % (temp, exc)
        return base
    if slow_s:
        time.sleep(slow_s)
    if recipe == RECIPE_TRIM_JPEG:
        try:
            with open(src, "rb") as fh:
                raw = fh.read()
            eoi = raw.rfind(b"\xff\xd9")
            if eoi < 0:
                base["reason"] = "no EOI marker for trim_jpeg"
                return base
            with open(temp, "xb") as fh:
                fh.write(raw[:eoi + 2])
            rc, stdout, stderr = 0, "", ""
        except OSError as exc:
            base["reason"] = "trim_jpeg failed: %s" % exc
            return base
    else:
        argv = _recipe_argv(dict(item, output=temp))
        if not argv:
            base["reason"] = "no recipe command for %r" % recipe
            return base
        try:
            rc, stdout, stderr = _run(argv, timeout=7200, track=track,
                                      untrack=untrack, abort=abort)
        except Exception as exc:  # noqa: BLE001 - one bad item must not kill the batch
            rc, stdout, stderr = 1, "", str(exc)
        if rc != 0:
            try:
                if os.path.exists(temp):
                    os.remove(temp)
            except OSError:
                pass
            base["reason"] = _detail_from_stderr(stderr or stdout, [src, out, temp])
            return base
    # metadata restore (new file through -o, never -overwrite_original)
    if recipe in (RECIPE_JPEG, RECIPE_PNG, RECIPE_VIDEO, RECIPE_AUDIO):
        _restore_metadata(src, temp)
    # lossless comparison when the recipe claims to preserve the source stream
    # (reencode_audio copies the video stream unchanged; its audio delta is
    # reported even though the audio itself is re-encoded)
    lossless_ok, lossless_detail, audio_delta, dur_delta = (True, None, None, None)
    if item.get("lossless") or recipe == RECIPE_AUDIO:
        lossless_ok, lossless_detail, audio_delta, dur_delta = _lossless_check(
            recipe, src, temp, item)
    if not lossless_ok:
        try:
            os.remove(temp)
        except OSError:
            pass
        base["reason"] = "lossless check failed: %s" % lossless_detail
        return base
    # only keep outputs that diagnose as OK (full decode)
    diag = _diagnose_output(temp)
    if diag.get("verdict") != "OK":
        try:
            os.remove(temp)
        except OSError:
            pass
        base["reason"] = "verification failed: VERDICT %s - %s" % (
            diag.get("verdict"), str(diag.get("explanation") or "")[:300])
        return base
    # the original must be byte-identical before and after the recipe
    try:
        after_sha = sha256_file(src)
    except OSError:
        after_sha = None
    if item.get("sha256") and after_sha != item.get("sha256"):
        try:
            os.remove(temp)
        except OSError:
            pass
        base["reason"] = "original changed during repair (sha %s -> %s)" % (
            item.get("sha256"), after_sha)
        return base
    try:
        out_sha = sha256_file(temp)
        out_size = os.path.getsize(temp)
    except OSError as exc:
        base["reason"] = "cannot hash output: %s" % exc
        return base
    base.update({
        "status": "created",
        "output": out,
        "output_sha256": out_sha,
        "output_size": out_size,
        "audio_delta_s": audio_delta,
        "duration_delta_s": dur_delta,
        "reason": item.get("reason"),
        "_temp": temp,
    })
    return base


# ---------------------------------------------------------------- apply
def _load_journal(path):
    """Latest record per source path; also returns all raw lines."""
    latest, order = {}, []
    try:
        with open(path, encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    rec = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(rec, dict):
                    continue
                if rec.get("op") in ("repair", "undo") and rec.get("source"):
                    latest[rec["source"]] = rec
                order.append(rec)
    except OSError:
        pass
    return latest, order


def _record_reusable(rec, item):
    """A journaled terminal record that can be kept as-is on resume."""
    if not rec:
        return False
    status = rec.get("status")
    if rec.get("op") == "repair" and status in ("manual", "failed"):
        return True
    if rec.get("op") == "repair" and status == "created":
        out = rec.get("output")
        if not out or not os.path.isfile(out):
            return False
        try:
            return sha256_file(out) == rec.get("output_sha256")
        except OSError:
            return False
    return False


def _journal_counts(records):
    """Counts fixed/failed/manual from the latest repair record per source."""
    latest = {}
    for rec in records:
        if rec.get("op") == "repair" and rec.get("source"):
            latest[rec["source"]] = rec
        elif rec.get("op") == "undo" and rec.get("status") == "undone" and rec.get("source"):
            cur = latest.get(rec["source"])
            if cur is not None and cur.get("output") == rec.get("output"):
                latest.pop(rec["source"], None)
    fixed = sum(1 for r in latest.values() if r.get("status") == "created")
    failed = sum(1 for r in latest.values() if r.get("status") == "failed")
    manual = sum(1 for r in latest.values() if r.get("status") == "manual")
    return {"fixed": fixed, "failed": failed, "manual": manual}


def _env_int(name):
    try:
        return int(os.environ.get(name, "") or -1)
    except ValueError:
        return -1


def _env_float(name):
    try:
        val = float(os.environ.get(name, "") or 0)
    except ValueError:
        return None
    return val if val > 0 else None


def _commit_record(jf, rec):
    """Write one journal line (flush+fsync), then move the temp output in place.

    The created line is journaled BEFORE the temp is renamed to its final
    `_fixed` name: a crash between the two leaves a journaled created line
    whose output is missing (resume reruns it), never an orphan `_fixed` file
    the journal does not know about. A rename failure appends a failed line.
    """
    if not isinstance(rec, dict):
        return rec
    temp = rec.pop("_temp", None)
    jf.write(_journal_line(rec))
    jf.flush()
    os.fsync(jf.fileno())
    if rec.get("status") == "created" and temp:
        try:
            os.replace(temp, rec["output"])
        except OSError as exc:
            try:
                if os.path.exists(temp):
                    os.remove(temp)
            except OSError:
                pass
            failed = dict(rec)
            failed.update({"status": "failed", "output": None,
                           "output_sha256": None, "output_size": None,
                           "reason": "could not move output into place: %s" % exc})
            jf.write(_journal_line(failed))
            jf.flush()
            os.fsync(jf.fileno())
            return failed
    return rec


def cmd_apply(args):
    opts = _parse_opts(args, {"--plan": True, "--confirm": True, "--dryrun": True,
                              "--journal": True, "--jobs": True})
    plan_path = opts.get("--plan")
    if not plan_path or not os.path.isfile(plan_path):
        die_usage("apply: --plan FILE is required")
    token = opts.get("--confirm")
    if not token:
        die_token("apply: --confirm TOKEN is required (only an explicit yes applies)")
    plan_path = os.path.abspath(plan_path)
    plan, plan_bytes = load_plan(plan_path)
    dry_path = os.path.abspath(opts.get("--dryrun") or
                               os.path.join(os.path.dirname(plan_path), DRYRUN_NAME))
    journal_path = os.path.abspath(opts.get("--journal") or
                                   os.path.join(os.path.dirname(plan_path), JOURNAL_NAME))
    ml.refuse_if_photos_library(dry_path, journal_path, what="dry-run/journal")
    try:
        with open(dry_path, "rb") as fh:
            dry_bytes = fh.read()
    except OSError:
        die_token("apply: dry-run output is missing (%s); run dry-run first" % dry_path)
    want = _plan_token(plan_bytes, dry_bytes)
    if token != want:
        die_token("apply: token does not match the current plan + dry-run "
                  "(re-run dry-run after any change); refusing")
    stale = plan_stale_reason(plan)
    if stale:
        die_stale("apply: plan is stale (%s); re-run plan and dry-run" % stale)
    try:
        jobs = int(opts.get("--jobs") or 4)
    except ValueError:
        die_usage("--jobs takes an integer >= 1")
    if jobs < 1:
        die_usage("--jobs must be >= 1 (1 = serial)")
    for it in plan.get("items") or []:
        ml.refuse_if_photos_library(it.get("path"), it.get("output"), what="plan item")
    os.makedirs(os.path.dirname(journal_path), exist_ok=True)
    prev, _prev_all = _load_journal(journal_path)
    items = list(plan.get("items") or [])
    results = {}
    to_run = []
    for idx, it in enumerate(items):
        rec = prev.get(it["path"])
        if _record_reusable(rec, it):
            results[idx] = rec
        elif it.get("manual") or it.get("recipe") == RECIPE_MANUAL:
            results[idx] = run_item(it)
        else:
            to_run.append(idx)
    # deterministic parallel run: workers only compute; main commits in plan order
    crash_after = _env_int("REPAIR_BATCH_TEST_CRASH_AFTER")
    slow_s = _env_float("REPAIR_BATCH_TEST_SLOW_S")
    abort = threading.Event()
    running = {}
    rlock = threading.Lock()

    def track(proc):
        with rlock:
            running[id(proc)] = proc

    def untrack(proc):
        with rlock:
            running.pop(id(proc), None)

    def kill_running():
        with rlock:
            procs = list(running.values())
        for proc in procs:
            try:
                proc.kill()
            except OSError:
                pass

    def worker(item):
        if abort.is_set():
            return None
        return run_item(item, abort=abort, track=track, untrack=untrack, slow_s=slow_s)

    fut_by_idx = {}
    pool = None
    try:
        with open(journal_path, "a", encoding="utf-8", errors="backslashreplace") as jf:
            committed = 0
            next_idx = 0
            if to_run:
                pool = cf.ThreadPoolExecutor(max_workers=jobs,
                                             thread_name_prefix="repair-batch")
                # window: keep memory bounded on large plans
                window = max(1, jobs * 2)
                submit_pos = 0
                while next_idx < len(items):
                    while submit_pos < len(to_run) and len(fut_by_idx) < window:
                        idx = to_run[submit_pos]
                        fut_by_idx[idx] = pool.submit(worker, items[idx])
                        submit_pos += 1
                    if next_idx in results:
                        rec = results[next_idx]
                    elif next_idx in fut_by_idx:
                        rec = fut_by_idx.pop(next_idx).result()
                    else:
                        # a future for this idx was not submitted yet (window)
                        idx = to_run[submit_pos]
                        fut_by_idx[idx] = pool.submit(worker, items[idx])
                        submit_pos += 1
                        rec = fut_by_idx.pop(idx).result()
                    if rec is None:
                        next_idx += 1
                        continue
                    rec = _commit_record(jf, rec)
                    results[next_idx] = rec
                    committed += 1
                    next_idx += 1
                    if crash_after >= 0 and committed > crash_after:
                        os._exit(137)  # test-only simulated SIGKILL
            else:
                for idx in range(len(items)):
                    rec = results.get(idx)
                    if rec is None:
                        rec = run_item(items[idx])
                    rec = _commit_record(jf, rec)
                    results[idx] = rec
                    committed += 1
                    if crash_after >= 0 and committed > crash_after:
                        os._exit(137)
            jf.flush()
            os.fsync(jf.fileno())
    except KeyboardInterrupt:
        abort.set()
        if pool is not None:
            try:
                pool.shutdown(wait=False, cancel_futures=True)
            except Exception:
                pass
            pool = None
        for fut in list(fut_by_idx.values()):
            fut.cancel()
        kill_running()
        sys.stderr.write("repair batch interrupted: journal kept at %s; "
                         "re-run the same command to resume\n" % journal_path)
        try:
            sys.stdout.flush()
            sys.stderr.flush()
        except (OSError, ValueError):
            pass
        os._exit(130)
    finally:
        if pool is not None:
            if sys.exc_info()[1] is not None:
                abort.set()
                try:
                    pool.shutdown(wait=False, cancel_futures=True)
                except Exception:
                    pass
                kill_running()
            else:
                pool.shutdown(wait=True)
    # final journal rewrite in plan order (byte-identical after resume/any jobs)
    final = []
    for idx, it in enumerate(items):
        rec = results.get(idx)
        if rec is None:
            continue
        final.append(rec)
    data = "".join(_journal_line(r) for r in final).encode("utf-8")
    atomic_write(journal_path, data)
    counts = _journal_counts(final)
    print("repair batch: %d file(s) processed: %d fixed, %d failed, %d manual"
          % (len(final), counts["fixed"], counts["failed"], counts["manual"]))
    if counts["failed"]:
        sys.exit(EXIT_PARTIAL)


# ---------------------------------------------------------------- undo
def cmd_undo(args):
    opts = _parse_opts(args, {"--journal": True, "--dry-run": False, "--jobs": True},
                       positional_min=0, positional_max=1)
    if opts.get("--journal"):
        journal = os.path.abspath(opts["--journal"])
    elif opts["_pos"]:
        journal = os.path.abspath(opts["_pos"][0])
    else:
        die_usage("undo: JOURNAL is required")
    dry = bool(opts.get("--dry-run"))
    ml.refuse_if_photos_library(journal, what="journal")
    try:
        with open(journal, encoding="utf-8") as fh:
            records = []
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    rec = json.loads(line)
                except ValueError:
                    continue
                if isinstance(rec, dict):
                    records.append(rec)
    except OSError as exc:
        die_usage("undo: cannot read journal %s: %s" % (journal, exc))
    live = {}
    for rec in records:
        if rec.get("op") == "repair" and rec.get("status") == "created" and rec.get("output"):
            live[rec["output"]] = rec
        elif rec.get("op") == "undo" and rec.get("status") == "undone" and rec.get("output"):
            live.pop(rec["output"], None)
    refused = 0
    removed = 0
    for out in reversed(list(live.keys())):
        rec = live[out]
        ml.refuse_if_photos_library(out, rec.get("source"), what="journal output")
        want = rec.get("output_sha256")
        if not os.path.lexists(out):
            if dry:
                print("would skip (already gone): %s" % out)
            else:
                with open(journal, "a", encoding="utf-8", errors="backslashreplace") as jf:
                    jf.write(_journal_line({"op": "undo", "source": rec.get("source"),
                                            "output": out, "output_sha256": want,
                                            "status": "undone", "reason": "already gone"}))
            continue
        try:
            st = os.lstat(out)
        except OSError as exc:
            print("refused (cannot stat): %s (%s)" % (out, exc), file=sys.stderr)
            refused += 1
            continue
        if os.path.islink(out) or not os.path.isfile(out):
            print("refused (not a regular file created by the journal): %s" % out,
                  file=sys.stderr)
            refused += 1
            continue
        try:
            got = sha256_file(out)
        except OSError as exc:
            print("refused (cannot hash): %s (%s)" % (out, exc), file=sys.stderr)
            refused += 1
            continue
        if want and got != want:
            print("refused (modified since the repair; kept): %s" % out, file=sys.stderr)
            refused += 1
            continue
        if dry:
            print("would remove: %s" % out)
            removed += 1
            continue
        try:
            os.remove(out)
        except OSError as exc:
            print("refused (cannot remove): %s (%s)" % (out, exc), file=sys.stderr)
            refused += 1
            continue
        removed += 1
        with open(journal, "a", encoding="utf-8", errors="backslashreplace") as jf:
            jf.write(_journal_line({"op": "undo", "source": rec.get("source"),
                                    "output": out, "output_sha256": want,
                                    "status": "undone"}))
            jf.flush()
            os.fsync(jf.fileno())
    if dry:
        print("repair undo dry-run: %d file(s) would be removed, %d refused"
              % (removed, refused))
    else:
        print("repair undo: %d file(s) removed, %d refused" % (removed, refused))
    if refused:
        sys.exit(EXIT_REFUSED)


# ---------------------------------------------------------------- replace
def _consolidate_backup_dir(src):
    """STATE/repair-backups/<rel> when MEDIA_CONSOLIDATE_STATE names a state."""
    state_dir = os.environ.get(ml.CONSOLIDATE_STATE_ENV)
    if not state_dir:
        return None
    state_dir = os.path.abspath(state_dir)
    root = os.path.join(state_dir, "repair-backups")
    try:
        with open(os.path.join(state_dir, "consolidate.json"), encoding="utf-8") as fh:
            cfg = (json.load(fh) or {}).get("config") or {}
    except (OSError, ValueError, AttributeError, TypeError):
        return root
    base = None
    if cfg.get("work_mode") == "copy" and cfg.get("work"):
        base = os.path.realpath(os.path.abspath(cfg["work"]))
    else:
        for s in cfg.get("sources") or []:
            if isinstance(s, dict) and isinstance(s.get("path"), str):
                if ml.path_inside(src, s["path"]):
                    base = os.path.realpath(os.path.abspath(s["path"]))
                    break
    parts = []
    if base is not None and ml.path_inside(src, base):
        rel_dir = os.path.dirname(os.path.relpath(os.path.realpath(src), base))
        parts = [x for x in rel_dir.split(os.sep) if x and x != "."]
    return os.path.join(root, *parts) if parts else root


def _replace_pairs(plan, journal_path):
    """[(item, journal_created_record)] verified against plan and disk."""
    _latest, records = _load_journal(journal_path)
    created = {}
    for rec in records:
        if rec.get("op") == "repair" and rec.get("status") == "created" and rec.get("output"):
            created[rec["source"]] = rec
        elif rec.get("op") == "undo" and rec.get("status") == "undone" and rec.get("source"):
            created.pop(rec["source"], None)
    pairs, problems = [], []
    for it in plan.get("items") or []:
        src = it.get("path")
        rec = created.get(src)
        if not rec:
            continue
        fixed = rec.get("output")
        if not fixed or not os.path.isfile(fixed):
            problems.append("fixed file missing for %s" % src)
            continue
        if not os.path.isfile(src):
            problems.append("original missing for %s" % src)
            continue
        if sha256_file(fixed) != rec.get("output_sha256"):
            problems.append("fixed file changed since apply: %s" % fixed)
            continue
        if it.get("sha256") and sha256_file(src) != it.get("sha256"):
            problems.append("original changed since plan: %s" % src)
            continue
        pairs.append((it, rec))
    return pairs, problems


def _replace_token(plan_bytes, journal_bytes, dry_bytes):
    return sha256_bytes(plan_bytes + journal_bytes + dry_bytes + b"repair-replace")[:8]


def cmd_replace(args):
    opts = _parse_opts(args, {"--plan": True, "--journal": True, "--confirm": True,
                              "--backup-dir": True, "--out": True, "--dry-run": False})
    plan_path = opts.get("--plan")
    journal_path = opts.get("--journal")
    if not plan_path or not journal_path or not os.path.isfile(plan_path):
        die_usage("replace: --plan FILE --journal FILE are required")
    plan_path = os.path.abspath(plan_path)
    journal_path = os.path.abspath(journal_path)
    if not os.path.isfile(journal_path):
        die_usage("replace: journal not found: %s" % journal_path)
    plan, plan_bytes = load_plan(plan_path)
    ml.refuse_if_photos_library(journal_path, what="journal")
    out = os.path.abspath(opts.get("--out") or
                          os.path.join(os.path.dirname(plan_path), REPLACE_DRYRUN_NAME))
    ml.refuse_if_photos_library(out, what="replace dry-run output")
    with open(journal_path, "rb") as fh:
        journal_bytes = fh.read()
    pairs, problems = _replace_pairs(plan, journal_path)
    for it, _rec in pairs:
        ml.refuse_if_photos_library(it.get("path"), it.get("output"), what="replace pair")
    if problems:
        die("replace: refused before any change:\n  " + "\n  ".join(problems))
    if not pairs:
        print("replace: no verified repair pairs to replace")
        return
    bdir = opts.get("--backup-dir")
    if bdir:
        bdir = os.path.abspath(bdir)
        ml.refuse_if_photos_library(bdir, what="--backup-dir")
    dry = bool(opts.get("--dry-run")) or not opts.get("--confirm")
    if dry:
        lines = ["repair replace dry-run",
                 "plan_sha256: %s" % sha256_bytes(plan_bytes),
                 "journal_sha256: %s" % sha256_bytes(journal_bytes),
                 "pairs: %d" % len(pairs)]
        for it, rec in pairs:
            lines.append("replace %s <- %s (sha256=%s)"
                         % (it["path"], rec["output"], it["sha256"]))
            bd = bdir or _consolidate_backup_dir(it["path"])
            cmd = [sys.executable, "-I", REPLACE, it["path"], rec["output"],
                   "--expect-sha256", it["sha256"], "--keep-mtime", "--move-fixed",
                   "--dry-run"]
            if bd:
                cmd += ["--backup-dir", bd]
            rc, so, se = _run(cmd, timeout=600)
            if rc != 0:
                die("replace dry-run refused %s: %s" % (it["path"], (se or so)[-300:]))
        report = "\n".join(lines) + "\n"
        dry_bytes = report.encode("utf-8")
        atomic_write(out, dry_bytes)
        token = _replace_token(plan_bytes, journal_bytes, dry_bytes)
        sys.stdout.write(report)
        print("CONFIRM TOKEN: %s" % token)
        return
    token = opts.get("--confirm")
    try:
        with open(out, "rb") as fh:
            dry_bytes = fh.read()
    except OSError:
        die_token("replace: dry-run output is missing (%s); run replace --dry-run first" % out)
    want = _replace_token(plan_bytes, journal_bytes, dry_bytes)
    if token != want:
        die_token("replace: token does not match the current plan/journal/dry-run; refusing")
    for it, rec in pairs:
        bd = bdir or _consolidate_backup_dir(it["path"])
        cmd = [sys.executable, "-I", REPLACE, it["path"], rec["output"],
               "--expect-sha256", it["sha256"], "--keep-mtime", "--move-fixed"]
        if bd:
            cmd += ["--backup-dir", bd]
        rc, so, se = _run(cmd, timeout=3600)
        if rc != 0:
            die("replace refused %s: %s" % (it["path"], (se or so)[-500:]))
        record = {}
        for line in (so or "").splitlines():
            line = line.strip()
            if line.startswith("{"):
                try:
                    record = json.loads(line)
                    break
                except ValueError:
                    continue
        with open(journal_path, "a", encoding="utf-8", errors="backslashreplace") as jf:
            jf.write(_journal_line({
                "op": "replace",
                "source": it["path"],
                "source_sha256": it["sha256"],
                "output": rec["output"],
                "output_sha256": rec.get("output_sha256"),
                "backup": record.get("backup"),
                "status": "replaced",
            }))
            jf.flush()
            os.fsync(jf.fileno())
    print("replace: %d file(s) replaced (backups in the replace log)" % len(pairs))


# ---------------------------------------------------------------- CLI
def _parse_opts(argv, spec, positional_min=0, positional_max=0):
    """Strict option parser (no abbreviations, unknown options exit 2)."""
    opts, pos = {"_pos": []}, []
    i = 0
    while i < len(argv):
        a = argv[i]
        if a.startswith("--"):
            name = a.split("=", 1)[0]
            if name not in spec:
                die_usage("unknown option: %s" % a)
            if spec[name]:
                if "=" in a:
                    opts[name] = a.split("=", 1)[1]
                    i += 1
                else:
                    if i + 1 >= len(argv):
                        die_usage("%s needs a value" % a)
                    opts[name] = argv[i + 1]
                    i += 2
            else:
                opts[name] = True
                i += 1
        else:
            pos.append(a)
            i += 1
    if len(pos) < positional_min or len(pos) > positional_max:
        die_usage("unexpected argument(s): %s" % " ".join(pos))
    opts["_pos"] = pos
    return opts


def main(argv=None):
    ml.fix_stdio()
    raw = list(sys.argv[1:] if argv is None else argv)
    if raw and raw[0] == "--replace":  # documented opt-in alias for `replace`
        raw = ["replace"] + raw[1:]
    if not raw or raw[0] in ("-h", "--help"):
        print(__doc__)
        return EXIT_OK
    cmd, rest = raw[0], raw[1:]
    if cmd == "plan":
        cmd_plan(rest)
    elif cmd == "dry-run":
        cmd_dryrun(rest)
    elif cmd == "apply":
        cmd_apply(rest)
    elif cmd == "undo":
        cmd_undo(rest)
    elif cmd == "replace":
        cmd_replace(rest)
    else:
        die_usage("unknown command: %s\n%s" % (cmd, __doc__))
    return EXIT_OK


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.stderr.write("interrupted: progress kept; re-run the same command to resume\n")
        try:
            sys.stderr.flush()
        except OSError:
            pass
        os._exit(130)
