"""media-convert decision engine (SPEC section 1). Pure functions, standard library only.

`decide(probe, meta, ctx, settings)` is a pure function: it never touches the disk. Anything
that needs I/O (decode test, HDR10+ side data) arrives in `ctx`, either as a value or as a
zero-argument callable that is only called when the rule order actually reaches it.

Rules are evaluated top to bottom, FIRST MATCH WINS:
  N1..N8 (+N4b)  never touch      R1 repair-first      K1 keep
  V1..V5  review           M1 remux             E1/E2 reencode
Rule ids are written to plan.json together with a human `reason`.
"""
import collections
import hashlib
import re

# --------------------------------------------------------------------------- settings
# Defaults of the plan. The four user decisions of SPEC section 10 are FINAL (HANDOFF section 8):
#   D1 output=replace (original goes to backup_dir, never deleted)
#   D2 ac3=aac        (AC-3/E-AC-3 -> AAC)
#   D3 deinterlace=keep (bwdif only as opt-in: --deinterlace bwdif)  [differs from the SPEC proposal]
#   D4 quality_warning_policy=warn (apply and report; structural failures still block)
DEFAULT_SETTINGS = {
    "profile": "compat",
    "crf_h264": 18,
    "crf_h264_sd": 17,
    "crf_hevc": 20,
    "preset": "slow",
    "min_saving": 0.10,
    "output": "replace",
    "backup_dir": "media-convert-backup",
    "deinterlace": "keep",
    "ac3": "aac",
    "quality_warning_policy": "warn",
    "recompress": False,
    "sdr_copy": False,
    "drop_data_streams": False,
    "extract_bitmap_subs": False,
    "drop_hdr10plus": False,
    "allow_lossy_from_master": False,
    "thresholds": {
        "ssim_mean": {"warn": 0.985, "fail": 0.95},
        "psnr_mean": {"warn": 40, "fail": 32},
        "psnr_p1": {"warn": 34, "fail": 25},
        "vmaf_mean": {"warn": 93, "fail": None},
        "vmaf_p1": {"warn": 85, "fail": None},
    },
    # C-GPU (#181): opt-in hardware encoder (off|auto|nvenc|qsv|vaapi|videotoolbox).
    # CPU (libx264/libx265) is always the default and the automatic fallback.
    "hwaccel": "off",
}

CONTAINER_OK_TYPES = {"MP4", "MOV", "M4V"}
H264_PROFILES_OK = {"Constrained Baseline", "Baseline", "Main", "High"}
HEVC_PROFILES_OK = {"Main", "Main 10"}
HDR_TRANSFERS = {"smpte2084", "arib-std-b67"}
MASTER_CODECS = {"prores", "ffv1", "rawvideo", "huffyuv", "utvideo", "dnxhd", "cfhd", "v210"}
BITMAP_SUBS = {"dvd_subtitle", "hdmv_pgs_subtitle", "dvb_subtitle", "xsub"}
# bitmap codecs the Matroska muxer stores (S_VOBSUB, S_HDMV/PGS, S_DVBSUB); xsub has no Matroska codec id
MKS_BITMAP_SUBS = {"dvd_subtitle", "hdmv_pgs_subtitle", "dvb_subtitle"}
TEXT_SUBS = {"subrip", "srt", "ass", "ssa", "webvtt", "text", "subviewer", "subviewer1", "microdvd",
             "jacosub", "realtext", "sami", "stl", "vplayer", "mpl2", "pjs"}
INTERLACED = {"tt", "bb", "tb", "bt"}
ALWAYS_OK_AUDIO = {"aac", "alac", "mp3"}

Decision = collections.namedtuple(
    "Decision", "cls rule reason profile planned_changes planned_losses flags")


def _d(cls, rule, reason, profile=None, changes=None, losses=None, flags=None):
    return Decision(cls, rule, reason, profile, list(changes or []), list(losses or []),
                    list(flags or []))


# --------------------------------------------------------------------------- probe helpers
def streams(probe, kind):
    return [s for s in (probe or {}).get("streams", []) if s.get("codec_type") == kind]


def main_video(probe):
    for s in streams(probe, "video"):
        if not (s.get("disposition") or {}).get("attached_pic"):
            return s
    return None


def other_video_streams(probe):
    """Video-type streams that `-map 0:v:0` would silently drop (extra video, cover art)."""
    main = main_video(probe)
    return [s for s in streams(probe, "video") if s is not main]


def parse_rate(text):
    try:
        if "/" in str(text):
            a, b = str(text).split("/")
            return float(a) / float(b) if float(b) else 0.0
        return float(text)
    except (ValueError, TypeError):
        return 0.0


def side_types(stream):
    return [x.get("side_data_type", "") for x in stream.get("side_data_list", []) or []]


def bit_depth(v):
    try:
        b = int(v.get("bits_per_raw_sample") or 0)
        if b:
            return b
    except ValueError:
        pass
    pf = v.get("pix_fmt") or ""
    m = re.search(r"p(1[0-6])", pf)
    return int(m.group(1)) if m else 8


def is_hdr(v):
    return (v.get("color_transfer") or "") in HDR_TRANSFERS


def file_type(probe, meta):
    ft = (meta or {}).get("File:FileType")
    if ft:
        return str(ft).upper()
    brand = ((probe or {}).get("format", {}).get("tags") or {}).get("major_brand", "")
    if brand == "qt  ":
        return "MOV"
    if brand in ("isom", "mp41", "mp42"):
        return "MP4"
    if brand == "M4V ":
        return "M4V"
    return ""


def v_ok(v):
    codec, prof, pf = v.get("codec_name"), v.get("profile"), v.get("pix_fmt")
    if codec == "h264":
        ok = (prof in H264_PROFILES_OK and pf in ("yuv420p", "yuvj420p")
              and int(v.get("level") or 0) <= 52)
        return ok and not is_hdr(v)
    if codec == "hevc":
        return (prof in HEVC_PROFILES_OK and pf in ("yuv420p", "yuvj420p", "yuv420p10le")
                and (not is_hdr(v) or prof == "Main 10"))
    return False


def tag_ok(v):
    want = {"h264": "avc1", "hevc": "hvc1"}.get(v.get("codec_name"))
    return want is not None and v.get("codec_tag_string") == want


def a_ok(a, ftype, settings):
    c = a.get("codec_name", "")
    if c in ALWAYS_OK_AUDIO:
        return True
    if c.startswith("pcm_"):
        return ftype == "MOV"
    if c in ("ac3", "eac3"):
        return settings["ac3"] == "copy"
    return False


def audio_action(a, settings):
    c = a.get("codec_name", "")
    if c in ALWAYS_OK_AUDIO or (c in ("ac3", "eac3") and settings["ac3"] == "copy"):
        return "copy"
    return "aac"


def data_ok(s):
    return s.get("codec_tag_string") == "tmcd"


def uncarryable(probe):
    """Streams a rewrite cannot carry reliably: non-tmcd data, attachments, extra video,
    cover art, and subtitle codecs that are neither text nor bitmap (eia_608, teletext...)."""
    out = []
    for s in (probe or {}).get("streams", []):
        t, c = s.get("codec_type"), s.get("codec_name", "")
        if t in ("data", "attachment") and not data_ok(s):
            out.append("%s stream %s" % (t, s.get("codec_tag_string") or c or "unknown"))
        elif t == "subtitle" and c != "mov_text" and c not in TEXT_SUBS and c not in BITMAP_SUBS:
            out.append("subtitle codec %s" % c)
    for s in other_video_streams(probe):
        out.append("extra/cover video stream %s" % s.get("codec_name", "?"))
    return out


def bitmap_sidecars(probe, stem):
    """Bitmap subtitle streams grouped by language -> [{'name': '<stem>.<lang>.mks', 'stream_indices': [...],
    'subtitle_indices': [...]}] in first-appearance order (deterministic). One sidecar per language; several
    tracks of the same language share it (a .mks holds any number of tracks, in source order)."""
    groups = collections.OrderedDict()
    for n, s in enumerate(streams(probe, "subtitle")):
        if s.get("codec_name") not in BITMAP_SUBS:
            continue
        lang = re.sub(r"[^A-Za-z0-9-]", "", str((s.get("tags") or {}).get("language") or "")).lower() or "und"
        g = groups.setdefault(lang, {"name": "%s.%s.mks" % (stem, lang), "stream_indices": [],
                                     "subtitle_indices": []})
        g["stream_indices"].append(s.get("index"))
        g["subtitle_indices"].append(n)
    return list(groups.values())


def has_mebx(probe):
    return any(s.get("codec_tag_string") == "mebx" for s in streams(probe, "data"))


def is_interlaced(v):
    return (v.get("field_order") or "") in INTERLACED


def field_order_from_frames(flags):
    """flags: [(interlaced_frame, top_field_first)] of the first decoded frames. Some demuxers (AVI with DV,
    for one) leave the stream field_order `unknown` although every frame is interlaced. Returns 'tt'/'bb' when
    ALL sampled frames are interlaced with one polarity, else None (mixed or progressive: not guessed)."""
    if not flags or not all(i for i, _t in flags):
        return None
    tff = {bool(t) for _i, t in flags}
    if len(tff) != 1:
        return None
    return "tt" if tff.pop() else "bb"


def duration_of(probe, meta):
    for src in ((meta or {}).get("QuickTime:Duration"), (probe or {}).get("format", {}).get("duration")):
        try:
            if src not in (None, ""):
                return float(src)
        except (TypeError, ValueError):
            pass
    return None


def _lazy(x):
    return x() if callable(x) else x


# --------------------------------------------------------------------------- target planning
def target_profile(v, settings):
    """('compat'|'hevc', forced_reason or None) for a video that must be re-encoded."""
    if is_hdr(v):
        return "hevc", "HDR source: HEVC Main 10 is forced (never tone-mapped)"
    if bit_depth(v) > 8:
        return "hevc", "10-bit source: HEVC Main 10 is forced (never reduced to 8-bit)"
    return settings["profile"], None


def plan_video(v, profile, settings):
    ch, flags = [], []
    w, h = int(v.get("width") or 0), int(v.get("height") or 0)
    if profile == "hevc":
        ch.append("video -> hevc %s hvc1 crf %s" % ("Main 10" if bit_depth(v) > 8 or is_hdr(v) else "Main",
                                                     settings["crf_hevc"]))
    else:
        crf = settings["crf_h264_sd"] if h and h <= 576 else settings["crf_h264"]
        ch.append("video -> h264 High yuv420p avc1 crf %s" % crf)
    if w % 2 or h % 2:
        ch.append("padded %dx%d -> %dx%d" % (w, h, w + w % 2, h + h % 2))
    if is_interlaced(v):
        flags.append("interlaced")
        if settings["deinterlace"] == "bwdif":
            ch.append("deinterlace bwdif send_field (frame count x2)")
        else:
            ch.append("interlaced kept (encoded interlaced)")
    if (v.get("pix_fmt") or "").startswith("yuvj") or v.get("color_range") == "pc":
        ch.append("full range kept")
    return ch, flags


def plan_audio(probe, settings):
    ch = []
    for i, a in enumerate(streams(probe, "audio")):
        act = audio_action(a, settings)
        ch.append("audio a%d %s->%s" % (i, a.get("codec_name"), "copy" if act == "copy" else "aac"))
    return ch


def plan_subs(probe):
    ch = []
    for i, s in enumerate(streams(probe, "subtitle")):
        c = s.get("codec_name", "")
        if c in TEXT_SUBS:
            ch.append("subtitle s%d %s->mov_text (styling lost)" % (i, c))
    return ch


# --------------------------------------------------------------------------- the decision
MOTION_MAX_S = 4.5  # N4b: Live motion is ~3 s (1.5 s before + after the shot); 4.5 s allows for rounding
def decide(probe, meta, ctx, settings=None):
    """Return a Decision. See module docstring. `probe` may be None (probe failed)."""
    st = dict(DEFAULT_SETTINGS)
    st.update(settings or {})
    meta = meta or {}
    ctx = ctx or {}

    # --- never-touch rules, file-system level
    if ctx.get("photoslibrary"):
        return _d("never", "N1", "inside a *.photoslibrary package (managed by Photos.app)")
    if ctx.get("in_reference"):
        return _d("never", "N2", "inside a --reference folder (read-only by contract)")
    if ctx.get("placeholder"):
        return _d("never", "N3", "cloud placeholder or empty file (not fully local)")
    if ctx.get("min_age_s") and ctx.get("age_s") is not None and ctx["age_s"] < ctx["min_age_s"]:
        return _d("never", "N3", "modified less than %g min ago (may still be syncing)"
                  % (ctx["min_age_s"] / 60.0))

    v = main_video(probe) if probe else None
    if v is not None:
        # --- never-touch rules, content level
        cid = ctx.get("content_identifier")
        if cid is None:
            cid = _tag(meta, "ContentIdentifier")
        dur = duration_of(probe, meta)
        if cid and (_lazy(ctx.get("has_still_pair")) or (dur is not None and dur <= 4.0) or has_mebx(probe)):
            return _d("never", "N4", "Live Photo motion part (ContentIdentifier + still/short/mebx)")
        # N4b: Takeout strips ContentIdentifier from Live/motion videos, so pair by name and length
        if ((dur is not None and dur <= MOTION_MAX_S and _lazy(ctx.get("motion_still_pair")))
                or _lazy(ctx.get("motion_marker"))):
            return _d("never", "N4b", "probable Live/motion photo without ContentIdentifier")
        for s in streams(probe, "video"):
            if any("DOVI configuration record" in t for t in side_types(s)):
                return _d("never", "N5", "Dolby Vision (RPU not carried by ffmpeg)")
        if (v.get("view_ids_available") or any("Stereo 3D" in t for t in side_types(v))
                or any("vexu" in k.lower() for k in meta)):
            return _d("never", "N6", "spatial / multi-view video (best-effort detection)")
        if parse_rate(v.get("avg_frame_rate")) > 61:
            return _d("never", "N7", "high-frame-rate / slow-motion capture (> 61 fps)")
        if cid:
            return _d("never", "N8", "Apple-paired asset (ContentIdentifier present)")

    # --- repair-first
    if probe is None:
        return _d("repair-first", "R1", "ffprobe failed; see media-repair")
    if v is None:
        return _d("repair-first", "R1", "no video stream; see media-repair")
    dec = _lazy(ctx.get("decode_result"))
    if isinstance(dec, dict):
        real = dec.get("real") or []
        if real:
            return _d("repair-first", "R1", "full decode reports errors: %s" % str(real[0])[:120])
    else:
        err = _lazy(ctx.get("decode_stderr"))
        if err:
            return _d("repair-first", "R1", "full decode reports errors: %s" % err.strip().splitlines()[0][:120])

    ftype = file_type(probe, meta)
    audios, subs = streams(probe, "audio"), streams(probe, "subtitle")
    codec = v.get("codec_name", "")

    # --- keep
    all_ok = (v_ok(v) and tag_ok(v) and ftype in CONTAINER_OK_TYPES
              and all(a_ok(a, ftype, st) for a in audios)
              and all(s.get("codec_name") == "mov_text" for s in subs))
    recompress = st["recompress"] and all_ok and codec != "hevc"
    if all_ok and not recompress:
        return _d("keep", "K1", "already standard: %s %s, %s" % (codec, v.get("profile"), ftype))

    # --- review (the loss is named; flags waive it)
    planned_losses = []
    if codec in MASTER_CODECS or (codec == "h264" and v.get("profile") == "High 4:4:4 Predictive"):
        if not st["allow_lossy_from_master"]:
            return _d("review", "V1", "lossless/mezzanine master (%s); --allow-lossy-from-master to convert" % codec)
        planned_losses.append("lossy re-encode of a master (%s)" % codec)
    bad = uncarryable(probe)
    if bad:
        if not st["drop_data_streams"]:
            return _d("review", "V2", "cannot be carried: %s; --drop-data-streams to drop" % ", ".join(bad))
        planned_losses += ["dropped " + b for b in bad]
    bitmap = [s for s in subs if s.get("codec_name") in BITMAP_SUBS]
    sidecar_changes = []
    if bitmap:
        if not st["extract_bitmap_subs"]:
            return _d("review", "V3", "bitmap subtitles (%s) cannot go in MP4; --extract-bitmap-subs"
                      % bitmap[0].get("codec_name"))
        unsupported = sorted({s.get("codec_name") for s in bitmap} - MKS_BITMAP_SUBS)
        if unsupported:
            return _d("review", "V3", "bitmap subtitles (%s) cannot be copied into a Matroska .mks sidecar"
                      % ", ".join(unsupported))
        # not a loss: the tracks are copied bit-exact next to the MP4 (verified at apply time)
        for g in bitmap_sidecars(probe, "<stem>"):
            sidecar_changes.append("bitmap subtitles %s -> sidecar %s (bit-exact copy)" % (
                ",".join("s%d" % i for i in g["subtitle_indices"]), g["name"]))

    # would the video be re-encoded? (K1 failed, so only M1 decides between remux and re-encode)
    m1 = (not recompress) and v_ok(v)
    reencode = not m1
    if reencode and _lazy(ctx.get("hdr10plus")):
        if not st["drop_hdr10plus"]:
            return _d("review", "V4", "HDR10+ dynamic metadata would be lost; --drop-hdr10plus")
        planned_losses.append("HDR10+ dynamic metadata dropped")
    if reencode and is_interlaced(v) and st["deinterlace"] != "bwdif":
        prof = "hevc" if recompress else target_profile(v, st)[0]
        if prof == "hevc":
            hint = ("--deinterlace bwdif (10-bit/HDR sources must stay HEVC)" if (bit_depth(v) > 8 or is_hdr(v))
                    else "--profile compat (H.264 keeps it interlaced) or --deinterlace bwdif")
            return _d("review", "V6", "interlaced source (%s) would be re-encoded to HEVC, which ffmpeg/libx265 can "
                      "only write as progressive frames (field order lost, combing baked in); %s"
                      % (v.get("field_order"), hint))
    if ctx.get("target_collision"):
        return _d("review", "V5", "target file name already exists or two sources map to it (never overwrite)")

    flags = []
    if m1:
        ch = ["video copy (bit-exact)"] + plan_audio(probe, st) + plan_subs(probe) + sidecar_changes
        if ftype not in CONTAINER_OK_TYPES:
            ch.insert(0, "container %s -> mp4" % (ftype or "?"))
        if not tag_ok(v):
            ch.append("tag %s -> %s" % (v.get("codec_tag_string"), "hvc1" if codec == "hevc" else "avc1"))
        if is_interlaced(v):
            flags.append("interlaced")
        cls = "remux+audio" if any(a_ok(a, ftype, st) is False for a in audios) else "remux"
        return _d("remux", "M1", "video already standard (%s %s); container/tag/audio/subtitle change only%s"
                  % (codec, v.get("profile"), " (audio transcode)" if cls == "remux+audio" else ""),
                  None, ch, planned_losses, flags + (["remux+audio"] if cls == "remux+audio" else []))

    if recompress:
        prof = "hevc"
        ch, fl = plan_video(v, prof, st)
        return _d("reencode", "E2", "optional --recompress of a compliant H.264 file (size guard %.2f applies)"
                  % (1 - st["min_saving"]), prof, ch + plan_audio(probe, st) + plan_subs(probe) + sidecar_changes, planned_losses, fl)

    prof, forced = target_profile(v, st)
    ch, fl = plan_video(v, prof, st)
    why = "%s %s in %s is not playable everywhere" % (codec, v.get("profile") or "", ftype or "?")
    if forced:
        why += "; " + forced
    return _d("reencode", "E1", why.replace("  ", " "), prof,
              ch + plan_audio(probe, st) + plan_subs(probe) + sidecar_changes, planned_losses, fl)


def _tag(meta, name):
    for k, val in (meta or {}).items():
        if k.split(":", 1)[-1] == name and val not in (None, "", 0):
            return val
    return None


# --------------------------------------------------------------------------- VFR / PTS
def pts_analysis(pts_list):
    """pts_list: raw packet PTS values (stream time-base ticks). Returns
    {'vfr': bool, 'count': n, 'pts_digest': sha256 of the sorted list}.
    VFR: more than 1 % of consecutive deltas differ from the median by more than 1 tick."""
    pts = sorted(p for p in pts_list if p is not None)
    digest = hashlib.sha256("\n".join(str(p) for p in pts).encode()).hexdigest()
    deltas = [b - a for a, b in zip(pts, pts[1:])]
    vfr = False
    if deltas:
        med = sorted(deltas)[len(deltas) // 2]
        off = sum(1 for d in deltas if abs(d - med) > 1)
        vfr = off > 0.01 * len(deltas)
    return {"vfr": vfr, "count": len(pts), "pts_digest": digest}


def parse_pts_csv(text):
    out = []
    for line in text.splitlines():
        line = line.strip().split(",")[0]
        if re.fullmatch(r"-?\d+", line):
            out.append(int(line))
    return out


def fill_pts(pairs):
    """pairs: [(pts|None, dts|None)] in packet order. Some demuxers (MPEG-PS on some ffmpeg builds)
    leave the PTS of an occasional packet unset (`N/A`). Dropping it would punch a hole in the
    timeline and make a constant-frame-rate file look VFR, so an unknown PTS is estimated as
    dts + the median (pts - dts) of the packets that have both. Returns a list of ints."""
    diffs = sorted(p - d for p, d in pairs if p is not None and d is not None)
    off = diffs[len(diffs) // 2] if diffs else 0
    out = []
    for p, d in pairs:
        if p is not None:
            out.append(p)
        elif d is not None:
            out.append(d + off)
    return out


def parse_pts_dts_csv(text):
    pairs = []
    for line in text.splitlines():
        f = line.strip().split(",")
        if len(f) < 2:
            continue
        pairs.append(tuple(int(x) if re.fullmatch(r"-?\d+", x) else None for x in f[:2]))
    return fill_pts(pairs)
