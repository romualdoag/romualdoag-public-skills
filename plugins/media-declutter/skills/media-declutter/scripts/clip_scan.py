#!/usr/bin/env python3
"""Opt-in video structure/OCR feature extraction for media-declutter (#641).

Library module imported by declutter_scan.py; no CLI of its own.

One local ffmpeg pass per video extracts structure facts:
- freezedetect: frozen fraction of the clip.  A freeze still open at end of
  file prints no freeze_end; that interval is closed at the clip duration so
  a fully static clip scores 1.0 (card trap).
- scdet: scene-cut times -> cut rate (slideshow heuristic).
- cropdetect: black bars / pillarbox fraction.
Only unresolved clips (one family, not already likely) are sent to optional
local Tesseract OCR.  OCR text stays in memory: only boolean flags (CTA /
motivational / handle / broadcaster / caption) leave the parser, never text.
Speech keywords are optional and absent by default (missing speech only
removes a signal).

Cloud placeholders are never read (P1), no network, no downloads/installs.
Thresholds are uncalibrated until DECLUTTER-EVAL (#636).
"""
import hashlib
import os
import re
import shutil
import subprocess
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import medialib as ml  # noqa: E402
import clip_origin as co  # noqa: E402

VERSION = "2.0.14"
FF_BASE = ["-nostdin", "-hide_banner", "-v", "info"]
PROBE_TIMEOUT_S = 180
OCR_TIMEOUT_S = 60
OCR_MIN_CONF = 30.0
OCR_SCALE = "scale=960:-2:flags=bilinear"

_DUR_RE = re.compile(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)")
_VIDEO_DIM_RE = re.compile(r"Video:.*?(\d{2,5})x(\d{2,5})")
_FREEZE_RE = re.compile(r"lavfi\.freezedetect\.freeze_(start|end):\s*([0-9.]+)")
_SCD_RE = re.compile(r"lavfi\.scd\.time:\s*([0-9.]+)")
_CROP_RE = re.compile(r"crop=(\d+):(\d+):(-?\d+):(-?\d+)")


def rules_version():
    """Short digest of the decision/extraction rules that shape cached flags.

    Bump/change any phrase table, threshold or ffmpeg filter -> cache miss.
    """
    h = hashlib.sha1()
    parts = [
        co.VERSION,
        "|".join(co.STRONG_PHRASES),
        "|".join(co.DOWNLOADER_TOKENS),
        "|".join(co.PLATFORM_TOKENS),
        "freezedetect=n=-60dB:d=0.4,scdet=threshold=10,cropdetect=24:16:0",
        str(OCR_MIN_CONF), OCR_SCALE,
    ]
    for part in parts:
        h.update(str(part).encode("utf-8", "surrogatepass"))
        h.update(b"\0")
    return h.hexdigest()[:12]


def find_ffmpeg(env=None):
    env = os.environ if env is None else env
    override = env.get("DECLUTTER_FFMPEG")
    if override is not None:
        if override and os.path.isfile(override) and os.access(override, os.X_OK):
            return override
        return None
    return shutil.which("ffmpeg", path=env.get("PATH"))


def parse_structure_output(stderr_text, duration_hint=None):
    """Parse one ffmpeg info log into structure features (pure; testable).

    Freeze intervals left open at EOF are closed at the clip duration; a
    static clip with only freeze_start therefore yields freeze_ratio 1.0.
    """
    text = stderr_text or ""
    duration = None
    m = _DUR_RE.search(text)
    if m:
        duration = int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3))
    if (duration is None or duration <= 0) and duration_hint:
        try:
            duration = float(duration_hint)
        except (TypeError, ValueError):
            duration = None
    width = height = None
    for line in text.splitlines():
        if "Video:" in line:
            dm = _VIDEO_DIM_RE.search(line)
            if dm:
                width, height = int(dm.group(1)), int(dm.group(2))
                break
    starts, intervals = [], []
    for line in text.splitlines():
        fm = _FREEZE_RE.search(line)
        if fm:
            pos = float(fm.group(2))
            if fm.group(1) == "start":
                starts.append(pos)
            elif starts:
                intervals.append((starts.pop(0), pos))
    if starts:
        for s in starts:
            end = duration if (duration and duration > s) else s
            intervals.append((s, end))
    cuts = []
    for line in text.splitlines():
        sm = _SCD_RE.search(line)
        if sm:
            try:
                cuts.append(float(sm.group(1)))
            except ValueError:
                pass
    # merge frozen intervals
    merged = []
    for start, end in sorted(intervals):
        if end < start:
            end = start
        if merged and start <= merged[-1][1] + 1e-6:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    frozen = sum(max(0.0, e - s) for s, e in merged)
    freeze_ratio = None
    if duration and duration > 0:
        freeze_ratio = max(0.0, min(1.0, frozen / duration))
    cut_rate = None
    if duration and duration > 0:
        cut_rate = round(len(cuts) / float(duration), 4)
    bars_ratio = None
    pillarbox = False
    crop = None
    for line in text.splitlines():
        cm = _CROP_RE.search(line)
        if cm:
            crop = (int(cm.group(1)), int(cm.group(2)))
    if crop and width and height and width > 0 and height > 0:
        bw = max(0.0, 1.0 - min(1.0, crop[0] / float(width)))
        bh = max(0.0, 1.0 - min(1.0, crop[1] / float(height)))
        bars_ratio = round(max(bw, bh), 4)
        pillarbox = bars_ratio >= co.BARS_RATIO_MIN
    return {
        "duration_s": round(duration, 3) if duration else None,
        "width": width, "height": height,
        "freeze_ratio": (round(freeze_ratio, 4)
                         if freeze_ratio is not None else None),
        "freeze_seconds": round(frozen, 3),
        "cut_count": len(cuts),
        "cut_rate": cut_rate,
        "bars_ratio": bars_ratio,
        "pillarbox": bool(pillarbox),
    }


def probe_structure(path, duration_hint=None, ffmpeg=None, timeout=PROBE_TIMEOUT_S):
    """One ffmpeg pass over the video -> structure features (no OCR/speech)."""
    empty = {"probed": False, "freeze_ratio": None, "cut_rate": None,
             "pillarbox": False, "bars_ratio": None, "duration_s": None}
    try:
        if not os.path.isfile(path):
            empty["skipped"] = "missing"
            return empty
        if ml.is_placeholder(path):
            empty["skipped"] = "placeholder"
            return empty
    except OSError:
        empty["skipped"] = "stat"
        return empty
    ff = ffmpeg or find_ffmpeg()
    if not ff:
        empty["skipped"] = "ffmpeg"
        return empty
    cmd = [ff] + FF_BASE + [
        "-noautorotate", "-i", os.path.abspath(path),
        "-vf", "freezedetect=n=-60dB:d=0.4,scdet=threshold=10,cropdetect=24:16:0",
        "-an", "-f", "null", "-",
    ]
    try:
        proc = subprocess.run(cmd, stdin=subprocess.DEVNULL,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              timeout=timeout)
    except (OSError, subprocess.SubprocessError):
        empty["skipped"] = "ffmpeg_error"
        return empty
    if proc.returncode != 0:
        empty["skipped"] = "decode"
        return empty
    feats = parse_structure_output(
        proc.stderr.decode("utf-8", "replace"), duration_hint=duration_hint)
    feats["probed"] = True
    return feats


def detect_engine(env=None, timeout=10):
    """Return (engine, None) or (None, short_reason) for local Tesseract."""
    env = dict(os.environ) if env is None else dict(env)
    override = env.get("DECLUTTER_TESSERACT")
    if override is not None:
        path = override if (override and os.path.isfile(override)
                            and os.access(override, os.X_OK)) else None
    else:
        path = shutil.which("tesseract", path=env.get("PATH", ""))
    if not path:
        return None, "tesseract not found or not executable"
    try:
        proc = subprocess.run([path, "--list-langs"], stdin=subprocess.DEVNULL,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              timeout=timeout, env=env)
    except (OSError, subprocess.SubprocessError):
        return None, "tesseract probe failed"
    if proc.returncode != 0:
        return None, "tesseract probe failed (tessdata missing or unreadable)"
    out = proc.stdout.decode("utf-8", "replace")
    avail = []
    for line in out.splitlines():
        line = line.strip()
        if not line or ":" in line:
            continue
        if line not in avail:
            avail.append(line)
    usable = [l for l in avail if l != "osd"]
    if not usable:
        return None, "no OCR language data available"
    selected = [l for l in ("por", "eng") if l in usable]
    if not selected:
        selected = [usable[0]]
    return {"name": "tesseract", "path": path, "langs": selected}, None


def _tsv_text(tsv_text):
    """Reconstruct text from Tesseract TSV; the caller never persists it."""
    lines = {}
    order = []
    for line in (tsv_text or "").splitlines():
        parts = line.split("\t")
        if len(parts) < 12:
            continue
        try:
            conf = float(parts[10])
        except ValueError:
            continue
        text = parts[11].strip()
        if not text or conf < OCR_MIN_CONF:
            continue
        key = tuple(parts[1:5])
        if key not in lines:
            lines[key] = []
            order.append(key)
        lines[key].append((parts[6], text))
    out = []
    for key in order:
        try:
            ordered = sorted(lines[key], key=lambda pair: int(pair[0]))
        except ValueError:
            ordered = lines[key]
        out.append(" ".join(t for _x, t in ordered))
    return "\n".join(out)


def ocr_burned_text(path, duration_s=None, engine=None, ffmpeg=None,
                    timeout=OCR_TIMEOUT_S):
    """Extract one frame and classify burned-in text; returns flags only."""
    empty_flags = {"cta": False, "motivational": False, "handle": False,
                   "broadcaster": False, "caption": False, "strong": False}
    out = {"attempted": False, "ok": False, "flags": empty_flags}
    if engine is None:
        engine, _why = detect_engine()
    if not engine or not engine.get("path"):
        return out
    ff = ffmpeg or find_ffmpeg()
    if not ff:
        return out
    try:
        if ml.is_placeholder(path):
            return out
    except OSError:
        return out
    out["attempted"] = True
    tmpdir = tempfile.mkdtemp(prefix="declutter-video-ocr-")
    frame = os.path.join(tmpdir, "frame.png")
    try:
        t = 0.4 * float(duration_s) if duration_s and float(duration_s) > 0 else 1.0
        cmd = [ff, "-nostdin", "-hide_banner", "-v", "error", "-y",
               "-ss", "%.3f" % t, "-i", os.path.abspath(path),
               "-frames:v", "1", "-vf", OCR_SCALE, frame]
        try:
            proc = subprocess.run(cmd, stdin=subprocess.DEVNULL,
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                  timeout=timeout)
        except (OSError, subprocess.SubprocessError):
            return out
        if proc.returncode != 0 or not os.path.isfile(frame):
            return out
        cmd = [engine["path"], frame, "stdout",
               "-l", "+".join(engine.get("langs") or ["eng"]),
               "--psm", "6", "tsv"]
        try:
            proc = subprocess.run(cmd, stdin=subprocess.DEVNULL,
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                  timeout=timeout)
        except (OSError, subprocess.SubprocessError):
            return out
        if proc.returncode != 0:
            return out
        text = _tsv_text(proc.stdout.decode("utf-8", "replace"))
        out["flags"] = co.classify_burned_text(text)
        out["ok"] = True
        return out
    finally:
        try:
            shutil.rmtree(tmpdir, ignore_errors=True)
        except OSError:
            pass


def _unresolved(decision):
    """OCR only on unresolved clips: one family, not already likely."""
    if decision.get("listed") and decision.get("verdict") == "likely":
        return False
    return len(decision.get("families") or []) == 1


def extract_features(path, names=(), vetoes=(), screen_recording=False,
                     duration_hint=None, ocr_engine=None, allow_ocr=True,
                     ffmpeg=None, ocr_timeout=OCR_TIMEOUT_S):
    """Structure pass + optional OCR on unresolved clips; no text persisted."""
    feats = {"probed": False, "freeze_ratio": None, "cut_rate": None,
             "pillarbox": False, "bars_ratio": None, "duration_s": None,
             "burned_text": {"cta": False, "motivational": False,
                             "handle": False, "broadcaster": False,
                             "caption": False, "strong": False},
             "ocr_attempted": False, "ocr_ok": False}
    if vetoes or screen_recording:
        return feats
    structure = probe_structure(path, duration_hint=duration_hint, ffmpeg=ffmpeg)
    feats.update(structure)
    if not structure.get("probed"):
        return feats
    prov = co.provenance_flags(names)
    sig = {"vetoes": list(vetoes), "screen_recording": False,
           "provenance": prov, "freeze_ratio": feats.get("freeze_ratio"),
           "cut_rate": feats.get("cut_rate"), "pillarbox": feats.get("pillarbox"),
           "burned_text": feats["burned_text"], "speech_keyword": False}
    first = co.decide(sig)
    if allow_ocr and ocr_engine and _unresolved(first):
        ocr = ocr_burned_text(path, duration_s=feats.get("duration_s"),
                              engine=ocr_engine, ffmpeg=ffmpeg, timeout=ocr_timeout)
        feats["ocr_attempted"] = ocr["attempted"]
        feats["ocr_ok"] = ocr["ok"]
        feats["burned_text"] = ocr["flags"]
    return feats


def evaluate_clip(features, names=(), vetoes=(), speech_keyword=False):
    """Combine cached/extracted features + names/vetoes into clip_origin.decide."""
    features = features or {}
    sig = {
        "vetoes": list(vetoes or []),
        "screen_recording": False,
        "provenance": co.provenance_flags(names),
        "freeze_ratio": features.get("freeze_ratio"),
        "cut_rate": features.get("cut_rate"),
        "pillarbox": features.get("pillarbox"),
        "burned_text": features.get("burned_text") or {},
        "speech_keyword": bool(speech_keyword),
    }
    return co.decide(sig)