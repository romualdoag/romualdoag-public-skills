"""Metadata parity gate (SPEC section 4). Pure functions plus the allowlist loader.

`meta_parity(src_meta, out_meta, ctx)` diffs two `exiftool -j -G1 -a -n` dicts and returns a
list of failure strings (empty = PASS). `stream_parity(src_probe, out_probe, ctx)` checks the
things exiftool cannot see (stream counts, languages, chapters, rotation, colour...).
Verdict policy: any failure is FAIL; there is no warn level for metadata.
"""
import fnmatch
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ALLOWLIST = os.path.join(os.path.dirname(HERE), "references", "parity-allowlist.tsv")

ZERO_DATE = "0000:00:00 00:00:00"
FILE_DATE_KEYS = {"System:FileModifyDate", "System:FileCreateDate"}
# For a source that is NOT in the QuickTime family (AVI, MKV, MPEG...) only these groups are compared
# by tag name: they hold user metadata that exiftool -tagsFromFile carries. Everything else
# (RIFF/Matroska/MPEG container fields, File:*, TrackN of a foreign container) describes the old
# container; its content tags are checked through ffprobe format/stream tags in stream_parity().
USER_GROUPS = ("Keys", "UserData", "ItemList", "XMP", "IFD0", "ExifIFD", "GPS", "IPTC", "ICC_Profile",
               "MakerNotes", "Photoshop", "Composite")
USER_SYSTEM_TAGS = {"System:FileModifyDate", "System:FileCreateDate", "System:FilePermissions"}
FOREIGN_COMPOSITE_OK = ("Composite:GPS", "Composite:Rotation")
# hdlr names muxers write by themselves: ffmpeg mhlr "VideoHandler" /
# "SoundHandler" / "SubtitleHandler" (ffprobe `tags.handler_name`; verified
# against ffmpeg 8.x MOV output) and the dhlr data-reference handler
# "DataHandler" (exiftool reports both per track and its -j output keeps only
# one, so either may surface as TrackN:HandlerDescription), Android
# "VideoHandle", Apple "Core Media Video", "Apple Video Media Handler",
# GoPro "GoPro AVC"... Anything else may be a user track name; an unknown
# muxer default fails closed (item rejected, nothing is lost) and is then
# added here with its source.
# Exact names only: a bare `handler?$` suffix would launder any user track
# name ending in "handler" (e.g. a commentary track literally called
# "Director handler") - parity must not swallow it as a muxer default.
HANDLER_DEFAULT = re.compile(r"(?i)^(videohandler|soundhandler|subtitlehandler|datahandler|video handler|sound handler|"
                             r"videohandle|soundhandle|core media \w+|apple video media handler|"
                             r"gopro (avc|hevc|h\.?265|aac|tcd|met|sos))$")


def load_allowlist(path=ALLOWLIST):
    rows = []
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            if not line.strip() or line.startswith("#"):
                continue
            parts = line.rstrip("\n").split("\t")
            rows.append((parts[0], parts[1], parts[2] if len(parts) > 2 else ""))
    return rows


def normalise(meta):
    """Rename TrackN groups to Track_<handler>_<index within that handler type>."""
    handlers = {}
    for k, v in meta.items():
        m = re.fullmatch(r"(Track\d+):HandlerType", k)
        if m:
            handlers[m.group(1)] = str(v)
    for k in meta:
        m = re.match(r"(Track\d+):", k)
        if m and m.group(1) not in handlers:
            handlers[m.group(1)] = "unk"
    order = {}
    names = {}
    for g in sorted(handlers, key=lambda x: int(x[5:])):
        h = handlers[g]
        order[h] = order.get(h, -1) + 1
        names[g] = "Track_%s_%d" % (re.sub(r"\W", "", h), order[h])
    out = {}
    for k, v in meta.items():
        m = re.match(r"(Track\d+):(.*)", k)
        out[names[m.group(1)] + ":" + m.group(2) if m else k] = v
    return out


def _num(x):
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


def values_equal(a, b, key=""):
    if key in FILE_DATE_KEYS and isinstance(a, str) and isinstance(b, str):
        return re.sub(r"\.\d+", "", a) == re.sub(r"\.\d+", "", b)
    if isinstance(a, list) and isinstance(b, list):
        return len(a) == len(b) and all(values_equal(x, y) for x, y in zip(a, b))
    if a == b:
        return True
    na, nb = _num(a), _num(b)
    if na is not None and nb is not None and not isinstance(a, str) and not isinstance(b, str):
        return abs(na - nb) <= 1e-6 * max(1.0, abs(na), abs(nb))
    return str(a) == str(b)


def _handler_of(group):
    m = re.match(r"Track_([a-z]+)_\d+", group)
    return m.group(1) if m else ""


def condition_ok(cond, key, sval, oval, ctx):
    """True when the difference of this source tag is allowed by the allowlist condition."""
    group = key.split(":", 1)[0]
    if "|" in cond:
        return any(condition_ok(c, key, sval, oval, ctx) for c in cond.split("|"))
    if cond == "always":
        return True
    if cond == "container_changed":
        return bool(ctx.get("container_changed"))
    if cond == "zero_date":
        # a zero (unset) source date may only become zero or the source's OWN movie date: never an invented
        # date such as the conversion time
        if str(sval) != ZERO_DATE:
            return False
        movie = str(ctx.get("src_create_date") or ZERO_DATE)
        return oval is None or str(oval) in (ZERO_DATE, movie)
    if cond == "handler_default":
        # hdlr names written by muxers ("VideoHandler", "Core Media Video", "SoundHandle"...). A user-chosen
        # track name in hdlr (anything else) must survive.
        return sval in (None, "") or bool(HANDLER_DEFAULT.search(str(sval)))
    if cond == "duration":
        a, b = _num(sval), _num(oval)
        return a is not None and b is not None and abs(a - b) <= ctx.get("duration_tol", 0.1)
    if cond == "transcoded":
        h = _handler_of(group)
        return bool((h == "vide" and ctx.get("video_transcoded")) or (h == "soun" and ctx.get("audio_transcoded")))
    if cond == "meta_box":
        # movie-level `meta` box: iTunes list (hdlr mdir/appl) vs Keys (hdlr mdta). Only the box FORMAT may change;
        # every tag inside is compared by name (ItemList:*, Keys:*).
        if key.endswith(":HandlerType"):
            return sval in ("mdir", "mdta") and oval in ("mdir", "mdta", None)
        return sval in ("appl", "", None)
    if cond == "retagged":
        return _handler_of(group) == "vide" and bool(ctx.get("video_retagged"))
    if cond == "lavf":
        return str(sval).startswith("Lavf")
    if cond == "und_language":
        return sval in (32767, "32767", "", "und", None)
    if cond == "padded":
        return bool(ctx.get("padded"))
    if cond == "linux_only":
        return sys.platform != "darwin"
    return False


# Allowlisted differences that are worth logging as journal information (#671). Path/layout/statistic
# rows are deliberately excluded: they differ on every conversion and would add noise (and source
# paths) for no audit value. The XMP writer stamp is the only row logged today.
JOURNAL_ALLOWED_TAGS = {"XMP-x:XMPToolkit"}


def _log_value(v, limit=200):
    """Cap a journaled old/new string so a crafted tag value cannot bloat the journal."""
    return v[:limit] if isinstance(v, str) and len(v) > limit else v


def meta_parity(src_meta, out_meta, ctx, allowlist=None, allowed_changes=None):
    """Return (failures, info). ctx keys: container_changed, duration_tol, video_transcoded,
    audio_transcoded, src_foreign (source container is not QuickTime family).
    When `allowed_changes` is a list, a differing allowlisted tag named in JOURNAL_ALLOWED_TAGS is
    appended to it as {"tag": key, "old": source value, "new": output value} (journal information,
    never a failure)."""
    allow = allowlist if allowlist is not None else load_allowlist()
    s, o = normalise(src_meta), normalise(out_meta)
    ctx = dict(ctx, src_create_date=src_meta.get("QuickTime:CreateDate"))
    fails, added = [], []
    for key in sorted(s):
        group = key.split(":", 1)[0]
        if ctx.get("src_foreign"):
            keep = (key in USER_SYSTEM_TAGS or key.startswith(FOREIGN_COMPOSITE_OK)
                    or (group.startswith(USER_GROUPS) and group != "Composite"))
            if not keep:
                continue
        rows = [r for r in allow if fnmatch.fnmatchcase(key, r[0])]
        if any(condition_ok(r[1], key, s[key], o.get(key), ctx) for r in rows):
            if (allowed_changes is not None and key in JOURNAL_ALLOWED_TAGS
                    and (key not in o or not values_equal(s[key], o[key], key))):
                allowed_changes.append({"tag": key, "old": _log_value(s[key]), "new": _log_value(o.get(key))})
            continue
        if key not in o:
            fails.append("tag lost: %s = %r" % (key, s[key]))
        elif not values_equal(s[key], o[key], key):
            fails.append("tag changed: %s: %r -> %r" % (key, s[key], o[key]))
    for key in sorted(set(o) - set(s)):
        added.append(key)
    return fails, added


# --------------------------------------------------------------------------- stream parity
def _streams(probe, kind):
    return [x for x in probe.get("streams", []) if x.get("codec_type") == kind]


def rotation_of(stream):
    for sd in stream.get("side_data_list", []) or []:
        if "rotation" in sd:
            return int(round(float(sd["rotation"]))) % 360
    return 0


def _disp(s):
    d = s.get("disposition") or {}
    return (d.get("default", 0), d.get("forced", 0))


FORMAT_TAG_IGNORE = {"major_brand", "minor_version", "compatible_brands", "encoder", "duration",
                     "creation_time"}


def _tc(probe):
    out = set()
    for s in probe.get("streams", []):
        t = (s.get("tags") or {}).get("timecode")
        if t:
            out.add(t)
    return out


INTERLACED = {"tt", "bb", "tb", "bt"}


def frame_flag_failures(want_fo, flags):
    """The stream-level field_order is only a container tag (libx265 output is tagged `tb` although every frame
    is progressive), so a re-encode is also checked on the decoded frames: interlaced_frame and
    top_field_first of the first frames must match the planned field order."""
    if not flags:
        return ["field order: could not read output frames"]
    if want_fo in INTERLACED:
        if not all(i for i, _t in flags):
            return ["field order: source is interlaced (%s) but output frames are progressive" % want_fo]
        if want_fo in ("tt", "bb") and any(bool(t) != (want_fo == "tt") for _i, t in flags):
            return ["field order: output frames are %s, source is %s" % (
                "bottom-first" if want_fo == "tt" else "top-first", want_fo)]
        return []
    if any(i for i, _t in flags):
        return ["field order: source is progressive but output frames are flagged interlaced"]
    return []


def _frac(x):
    try:
        if "/" in str(x):
            a, b = str(x).split("/")
            return float(a) / float(b)
        return float(x)
    except (ValueError, ZeroDivisionError):
        return None


MASTERING_UNITS = {"red_x": 50000, "red_y": 50000, "green_x": 50000, "green_y": 50000, "blue_x": 50000,
                   "blue_y": 50000, "white_point_x": 50000, "white_point_y": 50000,
                   "max_luminance": 10000, "min_luminance": 10000}


def hdr_failures(src_sd, out_sd):
    """HDR10 static metadata (first-frame side data) must survive: mastering display compared in the units
    the HEVC/AVC SEI stores (chromaticity x 50000, luminance x 10000), content light level exactly."""
    f = []
    md, mo = src_sd.get("Mastering display metadata"), out_sd.get("Mastering display metadata")
    if md:
        if not mo:
            f.append("HDR mastering display metadata lost")
        else:
            for k, unit in sorted(MASTERING_UNITS.items()):
                a, b = _frac(md.get(k)), _frac(mo.get(k))
                if a is None and b is None:
                    continue
                if a is None or b is None or round(a * unit) != round(b * unit):
                    f.append("HDR mastering display %s %s -> %s" % (k, md.get(k), mo.get(k)))
    cd, co = src_sd.get("Content light level metadata"), out_sd.get("Content light level metadata")
    if cd:
        if not co:
            f.append("HDR content light level metadata lost")
        else:
            for k in ("max_content", "max_average"):
                if str(cd.get(k)) != str(co.get(k)):
                    f.append("HDR content light level %s %s -> %s" % (k, cd.get(k), co.get(k)))
    return f


def stream_parity(src, out, ctx):
    """ctx: bwdif (bool), expected_pix_fmts (set), padded (bool), drop_bitmap_subs + bitmap (codec set),
    out_frame_flags ([(interlaced, tff)] of the output, re-encodes), src_hdr/out_hdr (first-frame HDR side data)."""
    f = []
    # counts per type
    for kind in ("video", "audio", "subtitle"):
        sn = len(_streams(src, kind))
        if kind == "video":
            sn = 1
        if kind == "subtitle" and ctx.get("drop_bitmap_subs"):
            sn = len([x for x in _streams(src, "subtitle") if x.get("codec_name") not in ctx.get("bitmap", ())])
        on = len(_streams(out, kind))
        if sn != on:
            f.append("%s stream count %d -> %d" % (kind, sn, on))
    s_tmcd = [x for x in _streams(src, "data") if x.get("codec_tag_string") == "tmcd"]
    o_data = _streams(out, "data")
    if any(x.get("codec_tag_string") != "tmcd" for x in o_data) or len(o_data) < len(s_tmcd):
        f.append("data streams %d tmcd -> %d (%s)" % (len(s_tmcd), len(o_data),
                 ",".join(x.get("codec_tag_string", "?") for x in o_data)))
    if not _tc(src) <= _tc(out):
        f.append("timecode lost: %s -> %s" % (sorted(_tc(src)), sorted(_tc(out))))
    # video
    sv = next((x for x in _streams(src, "video") if not (x.get("disposition") or {}).get("attached_pic")), None)
    ov = next(iter(_streams(out, "video")), None)
    if sv and ov:
        w, h = int(sv["width"]), int(sv["height"])
        if ctx.get("padded"):
            w, h = w + w % 2, h + h % 2
        if (int(ov["width"]), int(ov["height"])) != (w, h):
            f.append("video size %sx%s -> %sx%s" % (sv["width"], sv["height"], ov["width"], ov["height"]))
        if sv.get("sample_aspect_ratio") not in (None, "0:1") and sv.get("sample_aspect_ratio") != ov.get("sample_aspect_ratio"):
            f.append("SAR %s -> %s" % (sv.get("sample_aspect_ratio"), ov.get("sample_aspect_ratio")))
        if rotation_of(sv) != rotation_of(ov):
            f.append("rotation %s -> %s" % (rotation_of(sv), rotation_of(ov)))
        for k in ("color_primaries", "color_transfer", "color_space", "color_range"):
            sval = sv.get(k)
            if sval and sval != "unknown":
                oval = ov.get(k)
                same_range = k == "color_range" and (({sval, oval} <= {"pc", "jpeg", "full"})
                                                     or (sval == "tv" and oval in (None, "unknown", "tv", "mpeg")))
                if sval != oval and not same_range:
                    f.append("%s %s -> %s" % (k, sval, oval))
        want_fo = "progressive" if ctx.get("bwdif") else (sv.get("field_order") or "progressive")
        got_fo = ov.get("field_order") or "progressive"
        if want_fo in ("unknown", "progressive") and got_fo in ("unknown", "progressive"):
            pass
        elif want_fo != got_fo:
            f.append("field_order %s -> %s" % (sv.get("field_order"), ov.get("field_order")))
        if "out_frame_flags" in ctx:
            f += frame_flag_failures(want_fo, ctx["out_frame_flags"])
        if "src_hdr" in ctx:
            f += hdr_failures(ctx["src_hdr"], ctx.get("out_hdr") or {})
        if ctx.get("expected_pix_fmts") and ov.get("pix_fmt") not in ctx["expected_pix_fmts"]:
            f.append("pix_fmt %s not in %s" % (ov.get("pix_fmt"), sorted(ctx["expected_pix_fmts"])))
    # audio / subtitles
    for kind in ("audio", "subtitle"):
        ss, os_ = _streams(src, kind), _streams(out, kind)
        if kind == "subtitle" and ctx.get("drop_bitmap_subs"):
            ss = [x for x in ss if x.get("codec_name") not in ctx.get("bitmap", ())]
        for i, (a, b) in enumerate(zip(ss, os_)):
            at, bt = a.get("tags") or {}, b.get("tags") or {}
            if (at.get("language") or "und") != (bt.get("language") or "und"):
                f.append("%s %d language %s -> %s" % (kind, i, at.get("language"), bt.get("language")))
            if at.get("title") and at.get("title") != bt.get("title"):
                f.append("%s %d title %r -> %r" % (kind, i, at.get("title"), bt.get("title")))
            da, db = _disp(a), _disp(b)
            if (da[0] and not db[0]) or da[1] != db[1]:  # the muxer may MARK a first track default; never lose one
                f.append("%s %d disposition default/forced %s -> %s" % (kind, i, _disp(a), _disp(b)))
            if kind == "audio":
                for k in ("channels", "sample_rate"):
                    if str(a.get(k)) != str(b.get(k)):
                        f.append("audio %d %s %s -> %s" % (i, k, a.get(k), b.get(k)))
                if a.get("channel_layout") and a.get("channel_layout") != b.get("channel_layout"):
                    f.append("audio %d channel_layout %s -> %s" % (i, a.get("channel_layout"), b.get("channel_layout")))
    # chapters
    sc, oc = src.get("chapters", []), out.get("chapters", [])
    if len(sc) != len(oc):
        f.append("chapter count %d -> %d" % (len(sc), len(oc)))
    else:
        for i, (a, b) in enumerate(zip(sc, oc)):
            for k in ("start_time", "end_time"):
                if abs(float(a.get(k, 0)) - float(b.get(k, 0))) > 0.001:
                    f.append("chapter %d %s %s -> %s" % (i, k, a.get(k), b.get(k)))
            if (a.get("tags") or {}).get("title") != (b.get("tags") or {}).get("title"):
                f.append("chapter %d title changed" % i)
    # format tags (content tags of foreign containers travel here)
    st = {k.lower(): v for k, v in ((src.get("format") or {}).get("tags") or {}).items()}
    ot = {k.lower(): v for k, v in ((out.get("format") or {}).get("tags") or {}).items()}
    for k, v in sorted(st.items()):
        if k in FORMAT_TAG_IGNORE:
            if k == "creation_time" and k not in ot:
                f.append("format tag lost: creation_time")
            continue
        if k not in ot:
            f.append("format tag lost: %s" % k)
        elif ot[k] != v:
            f.append("format tag changed: %s: %r -> %r" % (k, v, ot[k]))
    return f
