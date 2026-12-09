# Decision table (implemented in scripts/convlib.py, `decide()`)

First match wins, top to bottom. Source of truth: plugins/media-convert/SPEC.md section 1.

| Id | Class | Predicate (short) |
|---|---|---|
| N1 | never | a path component ends with `.photoslibrary` (reported once, never descended) |
| N2 | never | under a `--reference` folder |
| N3 | never | cloud placeholder / size 0, or modified less than `--min-age` ago |
| N4 | never | `ContentIdentifier` and (still with same stem or same identifier, or duration <= 4 s, or `mebx` track) |
| N5 | never | Dolby Vision configuration record |
| N6 | never | `view_ids_available` (non-empty), Stereo 3D side data, or a `vexu` tag (best effort, unverified on real files) |
| N7 | never | avg frame rate > 61 |
| N8 | never | `ContentIdentifier` present (not N4) |
| R1 | repair-first | probe fails, no video, or full decode writes to stderr |
| K1 | keep | video, tag, container and all audio/subtitles already compliant |
| V1 | review | lossless/mezzanine master (waive: `--allow-lossy-from-master`) |
| V2 | review | data stream other than `tmcd`, attachment, extra video/cover art, unknown subtitle codec (waive: `--drop-data-streams`) |
| V3 | review | bitmap subtitles (waive: `--extract-bitmap-subs`) |
| V4 | review | HDR10+ and the video would be re-encoded (waive: `--drop-hdr10plus`) |
| V5 | review | target name exists on disk or two sources map to it |
| M1 | remux | video already standard; container, tag, audio or subtitle change only |
| E1 | reencode | everything else; HDR/10-bit forces `hevc` |
| E2 | reencode | K1 + `--recompress`, source not HEVC (evaluated where K1 would match) |

Implementation notes beyond the spec text: V2 also covers subtitle codecs that are neither text nor bitmap,
extra video streams and cover art, because `-map 0:v:0` would drop them silently. `blocked: libx265 missing`
turns an HEVC-profile item into `review` (rule id kept). Hashes, PTS digest and VFR are computed only for
items that will be written (remux/reencode).
