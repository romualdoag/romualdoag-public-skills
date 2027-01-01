# Decision table (implemented in scripts/convlib.py, `decide()`)

First match wins, top to bottom. Source of truth: the decision logic in `scripts/convlib.py` (`decide()`).

| Id | Class | Predicate (short) |
|---|---|---|
| N0 | never | listed in `--exclude-list FILE` (NFC + case-insensitive; repair-list.csv `path` column accepted; unmatched entries counted) |
| N1 | never | a path component ends with `.photoslibrary` (reported once, never descended) |
| N2 | never | under a `--reference` folder |
| N3 | never | cloud placeholder / size 0, or modified less than `--min-age` ago |
| N4 | never | `ContentIdentifier` and (still with same stem or same identifier, or duration <= 4 s, or `mebx` track) |
| N4b | never | no `ContentIdentifier`, but duration <= 4.5 s and a same-stem still (jpg/jpeg/jpe/heic/heif; `(n)`, ` (n)`, `Copy of ` markers must match), or a motion-photo marker (Google `MotionPhoto`/`MicroVideo` XMP, Samsung `EmbeddedVideoType`/`EmbeddedVideoFile`/`MotionPhoto_Data`, Takeout JSON key). Reason: "probable Live/motion photo without ContentIdentifier" |
| N5 | never | Dolby Vision configuration record |
| N6 | never | `view_ids_available` (non-empty), Stereo 3D side data, or a `vexu` tag (best effort, unverified on real files) |
| N7 | never | avg frame rate > 61 |
| N8 | never | `ContentIdentifier` present (not N4) |
| R1 | repair-first | probe fails, no video, or full decode writes a real decoder error to stderr (benign muxer/probe noise is informational, shared classification with media-repair #571/#674) |
| K1 | keep | video, tag, container and all audio/subtitles already compliant |
| V1 | review | lossless/mezzanine master (waive: `--allow-lossy-from-master`) |
| V2 | review | data stream other than `tmcd`, attachment, extra video/cover art, unknown subtitle codec (waive: `--drop-data-streams`) |
| V3 | review | bitmap subtitles (waive: `--extract-bitmap-subs`, copied to `<stem>.<lang>.mks`; `xsub` cannot be waived: no Matroska id) |
| V4 | review | HDR10+ and the video would be re-encoded (waive: `--drop-hdr10plus`) |
| V6 | review | interlaced source whose re-encode target is HEVC (forced 10-bit/HDR, `--profile hevc`, or E2) and no `--deinterlace bwdif` |
| V5 | review | target name, or a planned `.mks` subtitle sidecar, exists on disk, or two sources map to it |
| M1 | remux | video already standard; container, tag, audio or subtitle change only |
| E1 | reencode | everything else; HDR/10-bit forces `hevc` |
| E2 | reencode | K1 + `--recompress`, source not HEVC (evaluated where K1 would match) |

Implementation notes beyond the spec text: V2 also covers subtitle codecs that are neither text nor bitmap,
extra video streams and cover art, because `-map 0:v:0` would drop them silently. `blocked: libx265 missing`
turns an HEVC-profile item into `review` (rule id kept). Hashes, PTS digest and VFR are computed only for
items that will be written (remux/reencode).

V6 (card C06) is evaluated after V4 and before V5. Verified with a synthetic MPEG-2 top-field-first source:
every libx265 variant (`-flags +ildct+ilme`, `interlace=tff`, `field=1`, `-field_order tt`) produced
progressive frames (`interlaced_frame=0`) with only a container `tb` tag, so the field order would be lost.
Interlaced H.264 (compat, x264 MBAFF/PAFF) is correct and stays E1. When the container leaves `field_order`
`unknown` (DV in AVI), scan and apply read it from the first decoded frames (`interlaced_frame` /
`top_field_first`, all frames must agree), so such a source is never re-encoded as progressive.
