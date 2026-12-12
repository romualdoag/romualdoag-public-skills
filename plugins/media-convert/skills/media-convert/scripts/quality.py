#!/usr/bin/env python3
"""Visual quality metrics of one converted file (SPEC section 5.2, card C04). Standard library + ffmpeg only.

Called by apply.py `quality_hook()` after the structural checks and before the commit.

Re-encode: SSIM and PSNR (ffmpeg built-in filters) over EVERY frame, plus VMAF when ffmpeg has libvmaf.
  * Both inputs get `-noautorotate`; the reference goes through the SAME deterministic transforms as the
    encode (bwdif, pad, range-preserving scale, format), so the metric measures encode loss only.
  * Frames are paired by decode index (`settb,setpts=N*1000` on both sides: one second per frame, so the null muxer never sees equal DTS), not by timestamp: the structural
    checks already proved the frame count equal and the PTS digest equal within one tick, and pairing by
    index cannot be broken by a one-tick rounding difference (framesync would pair the neighbour frame).
    A frame-count mismatch in the metric run is itself reported (WARN), never ignored.
  * Interlaced sources stay interlaced (D3): frames are compared as stored, with the same per-field chroma
    conversion the encode used.
Remux: no SSIM (the video is a copy). The decoded video (and the packets of every copied audio stream) are hashed in
source and output; the hashes must be equal.

Result: {'status': 'ok'|'warn'|'fail', 'metrics': {...}, 'messages': [...]}.
  * Below a WARN threshold -> 'warn' (D4: the item is applied and the warning is reported).
  * Below a FAIL floor -> 'warn' too while settings['quality_warning_policy'] == 'warn' (D4), marked
    SEVERE in the message; 'fail' (blocks) with any other policy.
  * A metric that could not be computed -> 'warn' with the reason. Never 'ok'.
  * No libvmaf -> VMAF is recorded as 'skipped (no libvmaf)'; this is not a warning.
Thresholds are PROVISIONAL (settings['thresholds'], SPEC 5.2); audit A03 calibrates them on real files.
"""
import csv
import gzip
import json
import math
import os
import re
import shutil
import subprocess
import tempfile

SEGMENT_S = 10.0
PSNR_CAP = 100.0  # identical frames give psnr inf; cap so means stay finite and comparable
_VMAF_CACHE = {}


def _run(cmd, cwd=None):
    return subprocess.run(cmd, capture_output=True, text=True, errors="replace", stdin=subprocess.DEVNULL, cwd=cwd)


def has_libvmaf(ffmpeg):
    if ffmpeg not in _VMAF_CACHE:
        p = _run([ffmpeg, "-hide_banner", "-filters"])
        _VMAF_CACHE[ffmpeg] = p.returncode == 0 and re.search(r"\blibvmaf\b", p.stdout) is not None
    return _VMAF_CACHE[ffmpeg]


# --------------------------------------------------------------------------- statistics
def percentile_low(vals, pct=1.0):
    """The value below which pct % of the frames lie (lower nearest rank): the '1 % low' frame."""
    s = sorted(vals)
    k = max(0, int(math.ceil(len(s) * pct / 100.0)) - 1)
    return s[k]


def summarize(vals):
    return {"mean": sum(vals) / len(vals), "min": min(vals), "p1": percentile_low(vals)}


def parse_ssim_log(path):
    out = []
    with open(path, encoding="utf-8", errors="replace") as fh:
        for line in fh:
            m = re.search(r"\bAll:(\S+)", line)
            if m:
                out.append(float(m.group(1)))
    return out


def parse_psnr_log(path):
    out = []
    with open(path, encoding="utf-8", errors="replace") as fh:
        for line in fh:
            m = re.search(r"\bpsnr_y:(\S+)", line)
            if m:
                v = float(m.group(1))
                out.append(PSNR_CAP if math.isinf(v) and v > 0 else min(v, PSNR_CAP))
    return out


def parse_vmaf_json(path):
    with open(path, encoding="utf-8") as fh:
        j = json.load(fh)
    return [float(f["metrics"]["vmaf"]) for f in j["frames"]]


def _finite(vals):
    return bool(vals) and all(math.isfinite(v) for v in vals)


# --------------------------------------------------------------------------- thresholds
def evaluate(metrics, thresholds, hdr, policy):
    """-> (status, messages). Pure function: tests call it directly. See the module docstring."""
    msgs, floor = [], False
    rows = [("ssim_mean", "SSIM mean"), ("psnr_y_mean", "PSNR-Y mean"), ("psnr_y_p1", "PSNR-Y 1% low")]
    keymap = {"ssim_mean": "ssim_mean", "psnr_y_mean": "psnr_mean", "psnr_y_p1": "psnr_p1",
              "vmaf_mean": "vmaf_mean", "vmaf_p1": "vmaf_p1"}
    if not hdr:  # HDR: VMAF was trained on SDR, so it is informational only
        rows += [("vmaf_mean", "VMAF mean"), ("vmaf_p1", "VMAF 1% low")]
    for key, label in rows:
        v = metrics.get(key)
        t = thresholds.get(keymap[key]) or {}
        if v is None or not isinstance(v, (int, float)):
            continue
        if t.get("fail") is not None and v < t["fail"]:
            floor = True
            msgs.append("SEVERE: %s %.4g is below the floor %s (broken pipeline, misalignment or wrong colour range?)"
                        % (label, v, t["fail"]))
        elif t.get("warn") is not None and v < t["warn"]:
            msgs.append("%s %.4g is below %s" % (label, v, t["warn"]))
    if not msgs:
        return "ok", []
    return ("fail" if floor and policy != "warn" else "warn"), msgs


# --------------------------------------------------------------------------- the metric run
def _segments(duration, n):
    """n segment start offsets (seconds) spread over the file; None = whole file."""
    if not n or not duration or n * SEGMENT_S >= duration:
        return [None]
    gap = (duration - n * SEGMENT_S) / (n + 1)
    return [gap + i * (gap + SEGMENT_S) for i in range(n)]


def _graph(ref_filters, pix, tail):
    d = "[0:v:0]settb=1/1000,setpts=N*1000,format=%s[d]" % pix
    r = "[1:v:0]%s,settb=1/1000,setpts=N*1000,format=%s[r]" % (ref_filters, pix)
    return ";".join([d, r, tail])


def _ffmpeg_cmd(ffmpeg, dist, ref, graph, ss, outlabel):
    cmd = [ffmpeg, "-nostdin", "-hide_banner", "-v", "error"]
    for path in (dist, ref):
        cmd += ["-noautorotate"]
        if ss is not None:
            cmd += ["-ss", "%.3f" % ss, "-t", "%.3f" % SEGMENT_S]
        cmd += ["-i", path]
    return cmd + ["-filter_complex", graph, "-map", outlabel, "-fps_mode", "passthrough", "-an", "-f", "null", "-"]


def _stderr_tail(p):
    lines = [x for x in p.stderr.strip().splitlines() if x.strip()]
    return lines[-1][:200] if lines else "no output"


def measure(ffmpeg, dist, ref, ref_filters, pix, duration, sample, want_vmaf, height, workdir):
    """Run ssim+psnr (and libvmaf) and return ({'ssim': [...], 'psnr_y': [...], 'vmaf': [...]|None}, errors)."""
    ssim, psnr, vmaf, errors = [], [], [], []
    segs = _segments(duration, sample)
    model = "vmaf_4k_v0.6.1" if height >= 2160 else "vmaf_v0.6.1"
    for k, ss in enumerate(segs):
        # one graph for ssim + psnr: ssim passes the distorted video through, psnr consumes it
        graph = _graph(ref_filters, pix, "[r]split[r1][r2];[d][r1]ssim=stats_file=ssim.log[x];[x][r2]psnr=stats_file=psnr.log[o]")
        for f in ("ssim.log", "psnr.log", "vmaf.json"):
            if os.path.exists(os.path.join(workdir, f)):
                os.remove(os.path.join(workdir, f))
        p = _run(_ffmpeg_cmd(ffmpeg, dist, ref, graph, ss, "[o]"), cwd=workdir)
        if p.returncode != 0 or p.stderr.strip():
            errors.append("ssim/psnr run failed: " + _stderr_tail(p))
            break
        try:
            ssim += parse_ssim_log(os.path.join(workdir, "ssim.log"))
            psnr += parse_psnr_log(os.path.join(workdir, "psnr.log"))
        except (OSError, ValueError) as e:
            errors.append("ssim/psnr log unreadable: %r" % (e,))
            break
        if want_vmaf:
            tail = ("[d][r]libvmaf=model=version=%s:feature=name=psnr|name=float_ssim:n_threads=%d:"
                    "log_fmt=json:log_path=vmaf.json[o]" % (model, os.cpu_count() or 1))
            p = _run(_ffmpeg_cmd(ffmpeg, dist, ref, _graph(ref_filters, pix, tail), ss, "[o]"), cwd=workdir)
            if p.returncode != 0 or p.stderr.strip():
                vmaf = None
                errors.append("vmaf run failed: " + _stderr_tail(p))
                want_vmaf = False
            else:
                try:
                    vmaf += parse_vmaf_json(os.path.join(workdir, "vmaf.json"))
                except (OSError, ValueError, KeyError) as e:
                    vmaf = None
                    errors.append("vmaf log unreadable: %r" % (e,))
                    want_vmaf = False
    return {"ssim": ssim, "psnr_y": psnr, "vmaf": vmaf or None}, errors


def _write_frames(path, data):
    n = len(data["ssim"])
    with gzip.open(path, "wt", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["frame", "ssim_all", "psnr_y"] + (["vmaf"] if data.get("vmaf") else []))
        for i in range(n):
            row = [i, "%.6f" % data["ssim"][i], "%.4f" % data["psnr_y"][i] if i < len(data["psnr_y"]) else ""]
            if data.get("vmaf"):
                row.append("%.4f" % data["vmaf"][i] if i < len(data["vmaf"]) else "")
            w.writerow(row)


# --------------------------------------------------------------------------- remux: stream hashes
def stream_hash(ffmpeg, path, map_arg, copy=False, bsf=None):
    """sha256 of the stream. Video: DECODED frames (independent of container and Annex B/length-prefixed framing).
    Copied audio: the PACKETS (`-c copy`), because decoding differs between containers by encoder priming/edit lists.
    bsf: 'aac_adtstoasc' turns ADTS packets (MPEG-TS/ADTS sources) into the raw AAC an MP4 holds."""
    cmd = [ffmpeg, "-nostdin", "-hide_banner", "-v", "error", "-noautorotate", "-i", path, "-map", map_arg,
           "-fps_mode", "passthrough"]
    if copy:
        cmd += ["-c", "copy"] + (["-bsf:a", bsf] if bsf else [])
    p = _run(cmd + ["-f", "hash", "-hash", "sha256", "-"])
    m = re.search(r"SHA256=([0-9a-f]{64})", p.stdout)
    if p.returncode != 0 or p.stderr.strip() or not m:
        return None, _stderr_tail(p)
    return m.group(1), None


def remux_check(ffmpeg, src, tmp, copied_audio):
    """-> (status, metrics, messages). copied_audio = indexes (within the audio streams) that were stream-copied."""
    metrics, msgs, bad, failed = {}, [], False, False
    pairs = [("video", "0:v:0")] + [("audio%d" % i, "0:a:%d" % i) for i in copied_audio]
    for name, m in pairs:
        cp = name != "video"
        a, ea = stream_hash(ffmpeg, src, m, cp)
        b, eb = stream_hash(ffmpeg, tmp, m, cp)
        if cp and a and b and a != b:
            a2, _e = stream_hash(ffmpeg, src, m, True, "aac_adtstoasc")
            a = a2 or a
        if a is None or b is None:
            failed = True
            msgs.append("stream hash of %s could not be computed: %s" % (name, ea or eb))
            continue
        metrics["remux_%s_sha256" % name] = b
        if a != b:
            bad = True
            msgs.append("%s stream is not bit-identical to the source (decoded hash differs)" % name)
    metrics["remux_bit_exact"] = (not bad) and (not failed)
    status = "fail" if bad else "warn" if failed else "ok"
    return status, metrics, msgs


# --------------------------------------------------------------------------- entry point
def run(item, src, tmp, src_probe, out_probe, settings, logs_dir, *, ffmpeg="ffmpeg", ref_filters="null", pix="yuv420p",
        copied_audio=(), sample=0, expected_frames=None, hdr=False, duration=None, height=0, libvmaf=None,
        plan_dir=None):
    metrics = {"thresholds_provisional": True}
    policy = settings.get("quality_warning_policy", "warn")
    if item["class"] == "remux":
        status, m, msgs = remux_check(ffmpeg, src, tmp, copied_audio)
        metrics.update(m)
        return {"status": status, "metrics": metrics, "messages": msgs}

    want_vmaf = has_libvmaf(ffmpeg) if libvmaf is None else bool(libvmaf)
    work = tempfile.mkdtemp(prefix="mcv-q-")
    try:
        data, errors = measure(ffmpeg, tmp, src, ref_filters, pix, duration, sample, want_vmaf, height, work)
    finally:
        shutil.rmtree(work, ignore_errors=True)
    msgs = []
    ssim, psnr, vmaf = data["ssim"], data["psnr_y"], data["vmaf"]
    n = len(ssim)
    metrics["frames"] = n
    metrics["sampled_segments"] = sample if (sample and _segments(duration, sample) != [None]) else 0
    if not errors:
        if not n or len(psnr) != n:
            errors.append("SSIM/PSNR frame counts differ or are empty (%d vs %d)" % (n, len(psnr)))
        elif not (_finite(ssim) and _finite(psnr)):
            errors.append("SSIM/PSNR produced non-finite values")
        elif expected_frames is not None and not metrics["sampled_segments"] and n != expected_frames:
            errors.append("metric run compared %d frames but the output has %d" % (n, expected_frames))
    if errors:
        metrics["error"] = "; ".join(errors)
        return {"status": "warn", "metrics": metrics,
                "messages": ["quality metrics NOT computed: " + "; ".join(errors)]}
    s, p = summarize(ssim), summarize(psnr)
    metrics.update({"ssim_mean": round(s["mean"], 6), "ssim_min": round(s["min"], 6), "ssim_p1": round(s["p1"], 6),
                    "psnr_y_mean": round(p["mean"], 3), "psnr_y_min": round(p["min"], 3), "psnr_y_p1": round(p["p1"], 3)})
    if not want_vmaf:
        metrics["vmaf"] = "skipped (no libvmaf)"
    elif vmaf is None or len(vmaf) != n or not _finite(vmaf):
        metrics["vmaf"] = "failed"
        return {"status": "warn", "metrics": metrics, "messages": ["VMAF could not be computed: " + (
            "; ".join(errors) or "frame count mismatch or non-finite values")] + evaluate(metrics, settings.get("thresholds") or {}, hdr, policy)[1]}
    else:
        v = summarize(vmaf)
        metrics.update({"vmaf_mean": round(v["mean"], 3), "vmaf_hmean": round(len(vmaf) / sum(1.0 / max(x, 1e-9) for x in vmaf), 3),
                        "vmaf_min": round(v["min"], 3), "vmaf_p1": round(v["p1"], 3), "vmaf_model": "4k" if height >= 2160 else "hd"})
        if hdr:
            metrics["vmaf_informational"] = "HDR source: VMAF model was trained on SDR, not thresholded"
    if plan_dir:
        try:
            mdir = os.path.join(plan_dir, "metrics")
            os.makedirs(mdir, exist_ok=True)
            _write_frames(os.path.join(mdir, item["id"] + ".frames.csv.gz"),
                          {"ssim": ssim, "psnr_y": psnr, "vmaf": vmaf})
            metrics["frames_file"] = "metrics/%s.frames.csv.gz" % item["id"]
        except OSError as e:
            msgs.append("per-frame metrics file not written: %s" % e)
    status, tmsgs = evaluate(metrics, settings.get("thresholds") or {}, hdr, policy)
    msgs += tmsgs
    if status == "ok" and msgs:
        status = "warn"
    return {"status": status, "metrics": metrics, "messages": msgs}
