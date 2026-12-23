#!/usr/bin/env python3
"""Opt-in hardware encoding for media-convert (issue #181). Standard library only.

CPU (`libx264`/`libx265`) stays the default: `--hwaccel` is opt-in, and any
hardware attempt that fails falls back to CPU automatically (the gates in
apply.py are unchanged, so a fallback output is verified exactly like a CPU one).

Backends: `nvenc` (NVIDIA), `amf` (AMD), `qsv` (Intel Quick Sync),
`vaapi` (Linux Mesa/Intel/AMD), `videotoolbox` (macOS, no driver needed).

Detection is `ffmpeg -hwaccels` + `ffmpeg -encoders` (no GPU is touched):
a backend is *available* only when its `-hwaccels` method AND its encoder for
the profile in use are both reported. `vaapi` additionally needs a
`/dev/dri/renderD*` node, because `h264_vaapi`/`hevc_vaapi` cannot encode
without a hardware device (software frames go through `hwupload`).

Quality mapping is PROVISIONAL (there is no validated CRF correspondence for
these encoders): the numbers below are starting points, and the quality gate
(`quality.py` thresholds, policy `warn`) stays the arbiter -- a hardware
encode that measures below a warn threshold is applied with a WARN exactly
like a CPU one; one below the severe floor is discarded and retried on the CPU
(#531).
"""

import os
import re
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import medialib as ml  # noqa: E402

BACKENDS = ("nvenc", "amf", "qsv", "vaapi", "videotoolbox")
OFF = "off"
AUTO = "auto"
HYBRID = "hybrid"
CHOICES = (OFF, AUTO, HYBRID) + BACKENDS

# Preference order for `auto`: discrete GPUs first, then integrated/generic.
PREFERENCE = ("nvenc", "amf", "qsv", "vaapi", "videotoolbox")

_METHOD = {"nvenc": "cuda", "qsv": "qsv", "vaapi": "vaapi",
           "videotoolbox": "videotoolbox", "amf": None}
_ENCODER = {("nvenc", "compat"): "h264_nvenc", ("nvenc", "hevc"): "hevc_nvenc",
            ("amf", "compat"): "h264_amf", ("amf", "hevc"): "hevc_amf",
            ("qsv", "compat"): "h264_qsv", ("qsv", "hevc"): "hevc_qsv",
            ("vaapi", "compat"): "h264_vaapi", ("vaapi", "hevc"): "hevc_vaapi",
            ("videotoolbox", "compat"): "h264_videotoolbox",
            ("videotoolbox", "hevc"): "hevc_videotoolbox"}


def _run(cmd):
    try:
        return subprocess.run(cmd, capture_output=True, text=True,
                              errors="replace", stdin=subprocess.DEVNULL)
    except OSError:
        return None


def hwaccels(ffmpeg):
    """Method names from `ffmpeg -hwaccels` (empty set when unreadable)."""
    p = _run([ffmpeg, "-hide_banner", "-hwaccels"])
    if p is None or p.returncode != 0:
        return set()
    return {ln.strip().split()[0] for ln in p.stdout.splitlines()
            if ln.strip() and not ln.startswith(("Hardware", " "))}


def encoders(ffmpeg):
    """Encoder names from `ffmpeg -hide_banner -encoders` (empty when unreadable)."""
    p = _run([ffmpeg, "-hide_banner", "-encoders"])
    if p is None or p.returncode != 0:
        return set()
    out = set()
    for ln in p.stdout.splitlines():
        m = re.match(r"\s*\S+\s+(\S+)\s+", ln)
        if m:
            out.add(m.group(1))
    return out


def _vaapi_device():
    try:
        nodes = sorted(f for f in os.listdir("/dev/dri")
                       if re.fullmatch(r"renderD\d+", f))
    except OSError:
        return None
    return "/dev/dri/" + nodes[0] if nodes else None


def _has_dri():
    return os.path.isdir("/dev/dri")


# In-process detection cache (#196): `available()` spawns `ffmpeg -hwaccels`
# + `ffmpeg -encoders`, and apply.py resolves the backend once per item, so an
# N-item run paid 2N spawns for an answer that cannot change mid-process (the
# plan already records per-backend detection; it only changes with the binary).
# Key is (ffmpeg, profile): entries never cross binaries, and a replaced
# binary mid-process needs clear_cache(). resolve()/describe() reuse it, so
# they spawn nothing on a cache hit.
_AVAIL_CACHE = {}


def clear_cache():
    """Drop all cached detection results (tests, or a replaced ffmpeg binary)."""
    _AVAIL_CACHE.clear()


def available(ffmpeg, profile="compat"):
    """{backend: bool} for the profile in use (`compat` or `hevc`).

    Cached per (ffmpeg, profile): repeat calls return a copy without
    spawning ffmpeg again. A failed detection (both probes unreadable) is
    never cached: a transient spawn error must not pin "nothing available"
    for the rest of the process - the next call re-probes.
    """
    key = (ffmpeg, profile)
    hit = _AVAIL_CACHE.get(key)
    if hit is not None:
        return dict(hit)
    methods, encs = hwaccels(ffmpeg), encoders(ffmpeg)
    if not methods and not encs:
        return {b: False for b in BACKENDS}
    dri = _has_dri()
    win = sys.platform == "win32"
    out = {}
    for b in BACKENDS:
        method = _METHOD[b]
        ok = _ENCODER[(b, profile)] in encs and (method is None or method in methods)
        if ok and b == "vaapi":
            ok = dri
        if ok and b == "amf":
            # The AMF encoders compile into many ffmpeg builds; without an AMD
            # GPU there is nothing to encode on (Windows: Adrenalin driver,
            # Linux: /dev/dri via amdgpu).
            ok = win or dri
        out[b] = ok
    _AVAIL_CACHE[key] = dict(out)
    return out


def resolve(requested, ffmpeg, profile="compat"):
    """requested (`off`/`auto`/backend) -> backend name or None (CPU).

    Never raises: anything unreadable means CPU. `hybrid` is a run-level mode
    handled by apply.py (it resolves the GPU backend with `resolve_hybrid`);
    resolving it directly means CPU so no single-backend caller treats it as a
    backend name.
    """
    if not requested or requested in (OFF, HYBRID):
        return None
    try:
        avail = available(ffmpeg, profile)
    except Exception:
        return None
    if requested == AUTO:
        for b in PREFERENCE:
            if avail.get(b):
                return b
        return None
    if requested in BACKENDS:
        return requested if avail.get(requested) else None
    return None


def resolve_hybrid(ffmpeg, profile="compat"):
    """GPU backend usable for a `--hwaccel hybrid` run, or None (CPU-only).

    Uses the `auto` preference order; a machine with no usable GPU backend
    returns None and apply.py then behaves exactly like a CPU-only run.
    """
    return resolve(AUTO, ffmpeg, profile)


def encoder_name(backend, profile="compat"):
    return _ENCODER.get((backend, profile))


def vt_quality(crf):
    """CRF (lower = better) -> VideoToolbox `-q:v` 1-100 (higher = better)."""
    return max(1, min(100, round(100 - crf * 1.6)))


def quality_args(backend, crf):
    """PROVISIONAL quality flags for the hardware encoder (see module docstring)."""
    if backend == "nvenc":
        return ["-preset", "p4", "-tune", "hq",
                "-rc", "vbr", "-cq", str(crf), "-b:v", "0"]
    if backend == "amf":
        return ["-usage", "transcoding", "-quality", "balanced",
                "-rc", "cqp", "-qp_i", str(crf), "-qp_p", str(crf), "-qp_b", str(crf)]
    if backend == "qsv":
        return ["-preset", "medium", "-global_quality", str(crf)]
    if backend == "vaapi":
        return ["-qp", str(crf)]
    if backend == "videotoolbox":
        return ["-q:v", str(vt_quality(crf))]
    raise ValueError("unknown hwaccel backend %r" % (backend,))


def device_args(backend):
    """Global ffmpeg args a backend needs before `-i` (vaapi device; else none)."""
    if backend == "vaapi":
        dev = _vaapi_device()
        if dev is None:
            return None
        return ["-init_hw_device", "vaapi=va:%s" % dev,
                "-filter_hw_device", "va"]
    return []


def filter_tail(backend):
    """Extra `-vf` tail so software frames reach the hardware encoder."""
    if backend == "vaapi":
        return "format=nv12,hwupload"
    return ""


def describe(ffmpeg, profile="compat"):
    """One-line status for logs/summaries (never raises)."""
    try:
        avail = available(ffmpeg, profile)
    except Exception:
        return "hwaccel: detection failed (CPU)"
    on = [b for b, ok in avail.items() if ok]
    return "hwaccel available: %s" % (", ".join(on) if on else "none (CPU)")


if __name__ == "__main__":
    ml.fix_stdio()
    ff = sys.argv[1] if len(sys.argv) > 1 else "ffmpeg"
    prof = sys.argv[2] if len(sys.argv) > 2 else "compat"
    print(describe(ff, prof))
    print("auto(%s) -> %s" % (prof, resolve(AUTO, ff, prof)))
