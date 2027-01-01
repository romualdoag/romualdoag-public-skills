# media-convert - specification (card C01; implemented in C02-C05, C06-C07, G2, G5, X03, C-PAR, C-PAR2, C-PROG, X-RESUME)

Status: implemented (cards C02-C05, C06-C07, G2, G5, X03, C-PAR, C-PAR2, C-PROG, X-RESUME). Owner: `media-architect` (tier L).
Design baseline: HANDOFF.md section 4 (agreed with the user, not re-opened here).

Goal: bring a personal video library to one widely playable standard **without visible
quality loss**, **without losing any original metadata**, slowly and verifiably, on macOS
and Linux with ffmpeg/ffprobe/exiftool only. "Not touching a file" is always a valid,
often the best, outcome.

Pipeline position (documented in SKILL.md of C05; canonical order in `plan/DECISIONS.md`):
`media-repair -> media-dedup -> media-organize -> media-convert -> media-sensitive`.
Convert runs last, so dedup compares camera originals and organize has already fixed the
final file names. A changed extension keeps the stem: `2019-05-01_120000.AVI` becomes
`2019-05-01_120000.mp4`.

Conventions: `probe` means `ffprobe -v error -show_format -show_streams -show_chapters
-of json` (plus extra probes named where used). `meta` means `exiftool -j -G1 -a -n`.
Rules are evaluated **top to bottom and the first match wins**. Every rule id below
(`N1`, `K2`, ...) is written into `plan.json` as `rule`, together with a human `reason`.

---

## 1. Decision table

### 1.1 Classes

| Class | What happens | Writes? |
|---|---|---|
| `never` | not touched, listed in the report with the reason | no |
| `keep` | already compliant; nothing to gain | no |
| `remux` | container/tag change, video copied bit-exact (`-c:v copy`); audio copied, or transcoded only when §2.5 requires it (`remux+audio`) | yes |
| `reencode` | video re-encoded with a quality-based profile (§2) | yes |
| `review` | conversion possible only with a loss that the user must accept (a flag names the loss) or a case the spec refuses to guess; skipped by default | no |
| `repair-first` | probe fails or full decode reports a real decoder error (benign muxer noise is informational, #571/#674); points to media-repair | no |

### 1.2 Compliance predicates (used by the rules)

**V_OK (video compliant)**, from the first video stream that is not `attached_pic`:
- `codec_name == "h264"` and `profile in {"Constrained Baseline","Baseline","Main","High"}`
  and `pix_fmt in {"yuv420p","yuvj420p"}` and `level <= 52`, **or**
- `codec_name == "hevc"` and `profile in {"Main","Main 10"}` and
  `pix_fmt in {"yuv420p","yuvj420p","yuv420p10le"}`.
- Additionally, HDR (`color_transfer in {"smpte2084","arib-std-b67"}`) is V_OK **only** for
  HEVC Main 10. H.264 with an HDR transfer is not V_OK.

**TAG_OK**: H.264 has `codec_tag_string == "avc1"`, HEVC has `codec_tag_string == "hvc1"`.
`hev1`, `avc3` and similar tags are not TAG_OK. Apple: "use 'avc1', 'hvc1', or 'dvh1' rather
than 'avc3', 'hev1', or 'dvhe'" [A1].

**CONT_OK**: exiftool `File:FileType in {"MP4","MOV","M4V"}`. ffprobe's `format_name`
(`mov,mp4,m4a,3gp,3g2,mj2`) cannot tell MOV and MP4 apart, so always read FileType, or
`format.tags.major_brand` as a fallback (`qt  ` = MOV; `isom`, `mp41`, `mp42`, `M4V ` = MP4).
MOV is accepted as compliant on purpose. iPhone MOVs carry Apple-only tracks and Keys that
must not be rewritten for no gain, and MOV and MP4 gave identical metadata in the local test
(research note Q4).

**A_OK (audio stream compliant)**: `codec_name in {"aac","alac","mp3"}`, or
`codec_name` starting with `pcm_` **inside MOV only**. `ac3`/`eac3` follow open decision D2
(proposed default: not A_OK, so they become AAC).

**S_OK (subtitle compliant)**: `codec_name == "mov_text"`.

**DATA_OK (data stream harmless)**: `codec_tag_string == "tmcd"` (timecode). Any other
`codec_type in {"data","attachment"}` stream (`mebx` timed metadata, `gpmd` GoPro telemetry,
`rtmd`, `djmd`, fonts, unknown) is **not** carried reliably through a rewrite.

**VFR**: read every video packet's PTS with `ffprobe -select_streams v:0 -show_entries
packet=pts -of csv=p=0`. The stream is VFR if more than 1 % of the consecutive PTS deltas
differ from the median delta by more than one time-base tick. `r_frame_rate !=
avg_frame_rate` is only a hint and must not be used alone. The full PTS list is stored as a
SHA-256 (`pts_digest`) and a count, and the converter compares them afterwards (§5.1).

**Interlaced**: `field_order in {"tt","bb","tb","bt"}`. `progressive` counts as progressive. When the
container reports `unknown` (DV in AVI), the first 12 decoded frames decide: all `interlaced_frame=1` with one
`top_field_first` value gives `tt`/`bb`; anything else stays progressive (card C06).

**HDR kind**: `smpte2084` = PQ/HDR10, `arib-std-b67` = HLG. HDR10+ is present when the first
frame's `side_data_list` holds `HDR Dynamic Metadata SMPTE2094-40 (HDR10+)`. Read it with
`ffprobe -select_streams v:0 -read_intervals %+#1 -show_frames -show_entries
frame=side_data_list -of json`; the same probe returns `Mastering display metadata` and
`Content light level metadata`.

### 1.3 Rules (first match wins)

| Id | Predicate | Class | Why |
|---|---|---|---|
| N0 | file is listed in `--exclude-list FILE` (NFC + case-insensitive; a CSV with a `path` column, e.g. repair-list.csv from media-repair, is accepted; unmatched entries are counted as `exclude_list_unmatched`) | never | listed files (e.g. repair-first from media-repair) are skipped before any probe, decode or plan touches them; the whole relevant capture unit is held (P2): the walk yields only VIDEO_EXT files, so the video entry pulls its listed stills in and the still becomes an N0 item too (a bare listed still never vanishes; the unlisted video itself gets no plan item - held out, not a separate N4b item) |
| N1 | any path component ends with `.photoslibrary` (case-insensitive); the walker does not even descend | never | AGENTS.md rule 2: Photos libraries are managed by Photos.app |
| N2 | file is under a `--reference DIR` | never | reference folders are read-only by contract (same as media-dedup) |
| N3 | cloud placeholder (macOS `st_flags & SF_DATALESS`, or size 0) or modified less than `--min-age` ago | never | not fully local, or still syncing; same rule as media-organize |
| N4 | **Live Photo motion part**: `Keys:ContentIdentifier` present **and** (a still with the same stem in the same folder, paired by `medialib` as a Live Photo unit, **or** `QuickTime:Duration <= 4.0` s **or** a `mebx` data track exists) | never | re-encoding or even remuxing drops the still-image-time timed-metadata track that Photos needs for pairing [E5]. These files are always H.264/HEVC from Apple, so there is nothing to gain (see note below) |
| N4b | **Probable Live/motion photo without ContentIdentifier** (card C07; evaluated right after N4, before N5-N8 and every keep/remux/re-encode rule): `duration <= 4.5` s **and** a still (`jpg/jpeg/jpe/heic/heif`, case-insensitive) with the same stem in the same folder, **or** a motion-photo marker (any duration). Stem match ignores case and treats the Takeout duplicate markers as part of the name: `IMG_1(1).mp4` pairs with `IMG_1(1).jpg` and `IMG_1 (1).jpg` (` (n)` equals `(n)`), `Copy of IMG_1.mp4` with `Copy of IMG_1.jpeg`; `IMG_1.mp4` does **not** pair with `IMG_1(1).jpg`. Markers (exiftool tag base name, value not 0/empty, read from the video itself and from every same-stem still): Google `XMP-GCamera:MotionPhoto`, `MotionPhotoVersion`, `MicroVideo`, `MicroVideoVersion`, `MicroVideoOffset`, Container directory item semantic `MotionPhoto`; Samsung `EmbeddedVideoType`, `EmbeddedVideoFile`, `MotionPhoto_Data` (trailer). Also a Takeout JSON of the video or of its still whose text contains `MotionPhoto` or `MicroVideo` (best effort: Takeout JSON has no documented motion field) | never | Google Takeout exports the motion part of a Live Photo as a plain MP4 and strips `Keys:ContentIdentifier`, so N4 cannot see it; converting it would break the pairing with the still. Reason text: "probable Live/motion photo without ContentIdentifier". `apply.py` refuses any item whose rule starts with `N` and, as a second line of defence for a forged plan, re-checks the same-stem N4b evidence on disk (short + still, or a motion marker at any duration - the marker alone decides, no still needed) |
| N5 | any video stream has side data `DOVI configuration record` | never | ffmpeg cannot carry the Dolby Vision RPU through a re-encode; the result would be plain HLG, silently [research Q4] |
| N6 | spatial / multi-view: the stream reports `view_ids_available` or `Stereo 3D` side data, or exiftool shows a `vexu`/stereo box | never | normal HEVC encoders keep only one eye. Detection is best-effort (UNVERIFIED on real files), and N8 also catches these files because they carry Apple data tracks |
| N7 | `avg_frame_rate > 61` (high-frame-rate / slow-motion capture) | never | slow-motion ramps live in Apple timed metadata; capture files are already HEVC/H.264 |
| N8 | `Keys:ContentIdentifier` present (not caught by N4) | never | Apple-paired asset; keep the identity intact |
| R1 | probe fails, there is no video stream, or the full decode (`ffmpeg -v error -err_detect crccheck+bitstream+buffer -i SRC -map 0:v -map 0:a? -f null -`) writes a real decoder error to stderr. Shared classification with media-repair (#571/#674): muxer/probe-only noise (null-muxer non-monotonic dts, alphamerge, mjpeg overread with exit 0 and intact markers) is benign and recorded on the item as `decode_warnings` + an informational flag, never `repair-first` | repair-first | never convert a broken file; media-repair diagnoses it |
| K1 | V_OK and TAG_OK and CONT_OK and every audio stream is A_OK and every subtitle is S_OK (data streams of any kind allowed) | keep | already the standard. A missing `faststart` alone is **not** a reason to rewrite: the gain is near zero and every rewrite risks metadata |
| V1 | lossless or mezzanine source: `codec_name in {"prores","ffv1","rawvideo","huffyuv","utvideo","dnxhd","cfhd","v210"}`, or `h264` with `profile == "High 4:4:4 Predictive"` | review | a deliberate master; turning it into a lossy file is the user's call (`--allow-lossy-from-master`) |
| V2 | a data stream that is not DATA_OK (`mebx`, `gpmd`, unknown) or an attachment, and the class would otherwise be remux/reencode | review | it cannot be carried; dropping it needs `--drop-data-streams` (the loss is listed per file) |
| V3 | bitmap subtitles (`dvd_subtitle`, `hdmv_pgs_subtitle`, `dvb_subtitle`, `xsub`) | review | MP4 cannot hold them; `--extract-bitmap-subs` writes them to a `<stem>.<lang>.mks` sidecar (one per language, bit-exact copy verified per packet, journaled, undone; see references/metadata.md). `xsub` has no Matroska codec id and stays V3 |
| V4 | HDR10+ dynamic metadata present and the video would be re-encoded | review | dynamic metadata would be lost (`--drop-hdr10plus`) |
| V6 | (card C06; evaluated after V4, before V5) the source is interlaced, it would be re-encoded, the target profile is `hevc` (forced 10-bit/HDR, `--profile hevc`, or E2) and `--deinterlace bwdif` is not set | review | ffmpeg/libx265 can only write progressive frames: every tested variant (`-flags +ildct+ilme`, `interlace=tff`, `field=1`, `-field_order tt`) gave `interlaced_frame=0` and only a container `tb` tag, so the field order would be lost. The reason names `--profile compat` (8-bit) or `--deinterlace bwdif` |
| V5 | the target file name, or a planned `.mks` subtitle sidecar, already exists (extension change), or two sources map to the same target | review | never overwrite (AGENTS.md rule 3) |
| M1 | V_OK, but not TAG_OK, or not CONT_OK (`matroska`, `mpegts`/`.mts`/`.m2ts`, `avi`, `flv`, `3gp` holding H.264/HEVC), or some audio stream is not A_OK, or some subtitle is a text format other than `mov_text` (`subrip`, `ass`, `webvtt`, `text`) | remux | the video bitstream is already standard; only the box or tag changes, so quality is untouched. Interlaced H.264 (AVCHD 1080i) is remuxed, not re-encoded, and flagged `interlaced` in the report |
| E1 | everything else with a decodable video stream: `mpeg2video`, `mpeg1video`, `mpeg4` (Part 2, Xvid/DivX), `msmpeg4v*`, `wmv1/2/3`, `vc1`, `mjpeg`, `dvvideo`, `h263`, `flv1`, `vp8`, `vp9`, `av1`, `theora`, `svq1/3`, `cinepak`, `indeo*`, H.264 High 10 / 4:2:2 / level > 5.2, HEVC Rext (4:2:2 / 4:4:4), H.264 with HDR transfer | reencode | not playable everywhere; a visually lossless re-encode is the only way to the standard |
| E2 | K1 matched, the user passed `--recompress` (opt-in space saving with `--profile hevc`), and the source is not HEVC | reencode | optional; subject to the size guard (§3). Never applied by default |

Notes:
- **Live Photo opt-in is deliberately not offered in v1.** The brief allowed an opt-in, but
  every ffmpeg path loses the still-image-time track. The parity gate (§4) would then FAIL
  every such file, and since Apple only writes H.264/HEVC + AAC/PCM, a Live Photo motion part
  is always K1-compliant anyway. If a non-compliant Live Photo ever appears, it is listed
  under N4 with `needs: manual`. The same holds for N4b.
- An HEVC source is **never** re-encoded to H.264 (downgrade plus size growth). An HDR or
  10-bit source is **never** encoded to 8-bit H.264 (that would be a silent tone-map). See
  §2.2.
- A file that both N- and E-rules would match is `never`. Order matters, and the C02 tests
  pin it.

---

## 2. Target profiles

### 2.1 Choice of standard (agreed design, HANDOFF section 4)

| Profile | Video | Audio | Container | When |
|---|---|---|---|---|
| `compat` (**default**) | H.264 High, 8-bit `yuv420p`, `avc1` | AAC-LC | MP4, `+faststart` | every E1 source that is SDR and 8-bit |
| `hevc` (opt-in `--profile hevc`; **forced** for 10-bit/HDR sources) | HEVC Main (8-bit source) / Main 10 (10-bit or HDR source), `hvc1` | AAC-LC | MP4, `+faststart` | 4K or space saving; always for HDR/10-bit |

Why H.264 by default:
- It is the only codec that plays natively everywhere in scope, with no extension, flag or
  hardware condition: iPhone/Photos, Android, Windows Films & TV, every browser, smart TVs,
  Plex/Jellyfin direct play.
- HandBrake's general presets are H.264 + AAC in MP4 [H1].
- Android guarantees an H.264 decoder on every version [D1].
- Apple asks for High Profile [A1].

Why HEVC is opt-in:
- It saves about 25-50 % at 1080p and above [F2].
- Windows needs a store extension.
- Chrome and Firefox depend on a hardware decoder [C1].

Why not AV1:
- Safari support is "Partial" [C2].
- Windows needs an extension.
- Android guarantees the decoder only from Android 10, and the encoder only from 14 [D1].

AV1 may be added later as an explicit `archive` profile. It is never the library standard
in 2026.

### 2.2 Video encode (quality-based, never bitrate-based)

Common rules:
- `-noautorotate` on every input. Without it, ffmpeg bakes the rotation into the pixels
  and drops the display matrix (tested; research note Q4).
- `-map 0:v:0 -map 0:a? -map 0:s? -map_metadata 0 -map_chapters 0`.
- `-fps_mode passthrough`. Never `-r`: frame timing, VFR included, is kept as-is.
- No scaling, ever. The source SAR passes through.
- Odd width or height with 4:2:0 output: `pad=ceil(iw/2)*2:ceil(ih/2)*2` adds one black
  line or column. Nothing is cropped or resampled, and the plan reports it as `padded`.
- Colour: pass the source's `-color_primaries -color_trc -colorspace -color_range`
  explicitly when they are tagged. **Never invent tags** for untagged sources (players apply
  the same default to the same resolution).
- Full-range sources (`yuvj420p`/`color_range pc`, typical for MJPEG): keep full range
  with `-vf scale=in_range=pc:out_range=pc,format=yuv420p -color_range pc`. No range
  squeeze.
- `-movflags +faststart+use_metadata_tags` (`use_metadata_tags` carries the Apple Keys
  [E4]).
- `-nostdin -hide_banner`. Keep stderr in `PLAN_DIR/logs/<id>.ffmpeg.log`.

**compat (libx264)**: `-c:v libx264 -preset slow -crf 18 -pix_fmt yuv420p -tag:v avc1`.
- Use CRF 17 when `height <= 576` (SD/DV/MPEG-2 sources, where grain and noise are
  common).
- `-profile:v` is omitted (the wiki advice). `yuv420p` already keeps the stream at or
  below High, and x264 picks the level.
- Basis: CRF 17-18 is "visually lossless or nearly so", and "use the slowest preset you
  have patience for" [F1].
- `--preset slower|veryslow` is allowed (smaller output at about the same quality).
  `placebo` is refused (no gain [F1]).

**hevc (libx265)**:
`-c:v libx265 -preset slow -crf 20 -tag:v hvc1 -pix_fmt yuv420p|yuv420p10le` with
`-x265-params` carrying colour and HDR:
- `colorprim=<src>:transfer=<src>:colormatrix=<src>:range=<limited|full>`.
- PQ (HDR10) adds
  `hdr10=1:repeat-headers=1:master-display=G(x,y)B(x,y)R(x,y)WP(x,y)L(max,min):max-cll=<MaxCLL>,<MaxFALL>`.
  The values are converted from the first frame's `Mastering display metadata` /
  `Content light level metadata` side data (units: chromaticity × 50000, luminance ×
  10000).
- HLG only needs `transfer=arib-std-b67` (plus the bt2020 primaries and matrix copied from
  the source).
- `-tag:v hvc1` is mandatory [F2][A1].

CRF 20 for x265 is inferred from "x265 CRF 28 ≈ x264 CRF 23" [F2] and is **policy**,
calibrated in A03.

**HDR rules**:
- HDR metadata is always kept: transfer, primaries, matrix, mastering display and CLL.
- HDR is **never** silently tone-mapped.
- An HDR source is never K1-rewritten (HEVC Main 10 HDR is already V_OK).
- If HDR must be re-encoded (for example H.264 High 10 HLG from a camera), the profile is
  forced to `hevc` Main 10.

**SDR copy (explicit only, PLANNED — not implemented yet)**: the `--sdr-copy` flag is
accepted and recorded in the plan settings, but no code path produces the copy yet, so the
flag currently has no effect. The design, when implemented: `--sdr-copy` writes an
**additional** file `<stem>.sdr.mp4`
next to the source and never replaces the HDR file. It uses zscale
(`zscale=t=linear:npl=100,format=gbrpf32le,zscale=p=bt709,tonemap=tonemap=hable:desat=0,zscale=t=bt709:m=bt709:r=tv,format=yuv420p`)
[R1] with the compat profile. It is refused with a doctor hint when the selected ffmpeg
lacks `zscale`. The HLG tone-map quality is known to be mediocre [research Q4]; the report
says so.

**Interlaced sources that need a re-encode** (MPEG-2 and DV camcorder):
- Proposed default (open decision D3): `bwdif=mode=send_field:parity=auto:deint=interlaced`
  turns 50i into 50p and 60i into 60p.
- Motion keeps its full temporal resolution. Apple recommends "deinterlace 30i content to
  60p" [A1].
- The frame count doubles. That is a **planned** change, and the frame-count check (§5.1)
  expects ×2.
- Alternative: keep the stream interlaced with `-flags +ildct+ilme` (x264 MBAFF).

**Hardware encoders** (`h264_nvenc`, `hevc_nvenc`, `h264_amf`, `h264_qsv`, `h264_vaapi`,
`h264_videotoolbox` and HEVC pairs): opt-in since C-GPU (#181) via scan/apply
`--hwaccel off|auto|hybrid|nvenc|amf|qsv|vaapi|videotoolbox` (CPU `off` is the default).
`hybrid` (#598) runs CPU (`--jobs`) and GPU (`--gpu-jobs`) worker pools from one shared
queue/journal/lock with optional `--hybrid-route large` (>=1920x1080 or >=100 MiB to GPU),
same gates/fallback and per-item `hwaccel` in the journal; without a usable GPU it runs CPU-only.
Auto-detection reads `ffmpeg -hwaccels` + `ffmpeg -encoders` (no GPU touched);
any hardware failure falls back to CPU automatically and is journaled as a
`hwaccel_fallback` warning — including a hardware encode below the severe
quality floor (#531), which is retried on the CPU even under the `warn` policy —
the gates are unchanged. The quality mapping is
PROVISIONAL (no validated CRF correspondence; see `references/hwaccel.md`),
so `quality.py` stays the arbiter. Remux and interlaced-kept sources stay CPU.
Install matrix per OS/vendor (GPU drivers are manual, never auto-installed):
`references/hwaccel.md`, doctor rows `hw-*` in `requirements.tsv`, and
`scripts/win-setup.ps1 -Hwaccel` on native Windows.

### 2.3 Frame rate, resolution, aspect

- Frame rate is kept, including VFR (packet PTS parity, §5.1).
- Resolution is never upscaled or downscaled, by default or by any flag in v1.
- SAR/DAR and the display matrix (rotation) are kept.

### 2.4 Containers and extension

- Output is always MP4. In replace mode a source whose extension is already `.mp4`
  (case-insensitive, e.g. `.MP4`) keeps its own name; other sources get a lowercase
  `.mp4` extension. Beside mode never takes the source's own name (§6.2).
- A source in MOV/M4V that reaches remux or re-encode becomes `.mp4` (an MOV that needs
  work never holds Apple-only tracks, because N4-N8 and V2 caught those first).

### 2.5 Audio

| Source audio | Action |
|---|---|
| `aac`, `alac`, `mp3` | copy |
| `pcm_*` in a file that is remuxed/re-encoded to MP4 | AAC (MP4 PCM support in players is poor) |
| `ac3`, `eac3` | open decision D2 (decided: AAC). With `--ac3 copy`, copy |
| anything else (`mp2`, `wmav2`, `amr_nb`, `opus`, `vorbis`, `adpcm_*`, `dts`, `flac`, ...) | AAC |
| no audio | nothing; the output must also have none |

- AAC encoder: ffmpeg native `aac`, `-b:a` 128k for mono, 256k for stereo, 384k for 3-5 channels
  and 512k for 5.1+.
  The channel layout and sample rate are kept, and AAC-LC 5.1 is supported by Android [D1].
- 256k stereo is deliberately above HandBrake's default (transparency over size).
- All audio streams are mapped, in source order, with their `language` and `title` tags and
  `disposition` (default/forced) kept.

### 2.6 Subtitles, chapters, data, attachments

- Text subtitles go to `-c:s mov_text`. Styling (ASS) is lost; that is a planned,
  reported change, not a review.
- Bitmap subtitles: see V3.
- Chapters: `-map_chapters 0`. Count, start times and titles must match.
- Data streams: only `tmcd` is carried. ffmpeg recreates it from the `timecode` metadata,
  and parity compares the `timecode` tag. Everything else: see V2.
- Attachments (MKV fonts, cover art) are dropped only with `--drop-data-streams`.

---

## 3. Size guard

| Case | Rule |
|---|---|
| `remux` | no guard. If out/src > 1.05, raise WARN `remux_grew` (unexpected; check the logs) |
| `reencode` via E2 (`--recompress`, optional) | **apply only if `out_size <= 0.90 × src_size`**; otherwise discard the output and record `kept: size_guard` |
| `reencode` via E1 (necessary) | the output is the point. If the ratio is > 1.0, raise WARN `size_grew`. If the ratio is > 2.0, reject it (status `rejected`) unless `--accept-growth` is given; `--skip-growth-risk` skips items whose forecast range may exceed 2.0x before encoding |

Why 0.90: a re-encode always costs a little quality. Below a 10 % saving the trade is not
worth it, and HandBrake warns that low RF can give "output larger than the input" [H2].
The number is policy, tunable with `--min-saving 0.10`, and recorded in plan.json.

### 3.1 Growth forecast (scan and dry-run)

`scan.py` records `plan.growth_forecast` (per source codec and target profile point factor, low/high range, estimated
output bytes, net range and expected >2.0x rejections; factors/limits in `references/quality.md`).
`summary.txt`/`report.html` print the per-codec estimate, the net target range labelled as an
estimate (never a bare "frees space") and the growth-guard rejection risk; `apply.py --dry-run`
prints the same block before apply. When the compat forecast rejection share is high (>20%) and a
`--profile hevc` forecast would lower it, the summary/report/dry-run add a `tip: --profile hevc
(Apple-native) forecasts ~X.Xx, ~N rejections` line with the trade-off (less universal outside
Apple devices/older players); the line is omitted when already `hevc` or risk is low, and the
default stays `compat`. `--accept-growth` applies items above 2.0x instead of rejecting
them; `--skip-growth-risk` skips E1 items whose forecast range may exceed 2.0x before encoding
(they stay untouched and pending; conflicts with `--accept-growth`, exit 2). `--hwaccel` other than
`off` scales the forecast by 1.2 (NVENC field median 2.4x vs CPU ~2.0x).

---

## 4. Metadata parity

### 4.1 Commands (tested locally on a synthetic MOV; see the C01 test note at the end)

```sh
# 0) snapshots (scan time; again after step 3)
exiftool -j -G1 -a -n -api LargeFileSupport=1 "$SRC" > src.meta.json
ffprobe -v error -show_format -show_streams -show_chapters -of json "$SRC" > src.probe.json

# 1) ffmpeg (profile flags from section 2) writes "$TMP" (same folder as the final file)
ffmpeg -nostdin -noautorotate -i "$SRC" -map 0:v:0 -map '0:a?' -map '0:s?' \
  -map_metadata 0 -map_chapters 0 ...profile... -fps_mode passthrough \
  -movflags +faststart+use_metadata_tags "$TMP"

# 2) copy what ffmpeg cannot carry (XMP, UserData, ItemList, remaining Keys) + file dates
exiftool -q -api LargeFileSupport=1 -api QuickTimeUTC -overwrite_original \
  -tagsFromFile "$SRC" -XMP:all -Keys:all -UserData:all -ItemList:all \
  --Keys:MajorBrand --Keys:MinorVersion --Keys:CompatibleBrands \
  -FileModifyDate [-FileCreateDate   # macOS only, needs SetFile] \
  "$TMP"

# 2b) only if SRC has no UserData:LocationInformation but TMP has one
#     (ffmpeg converts (c)xyz into a lossy 3GPP 'loci' atom: altitude 0, 5 decimals)
exiftool -q -overwrite_original -P -UserData:LocationInformation= "$TMP"

# 3) verify (section 4.3), then rename (section 6), then restore times again (section 4.5)
```

- The `--Keys:MajorBrand/MinorVersion/CompatibleBrands` exclusions stop exiftool from
  writing junk Keys copies of the brand atoms (seen with `-All:All`, research note Q4).
- Why not `-All:All`: it writes those junk Keys.
- Why not just `-map_metadata`: ffmpeg drops XMP, `(c)xyz` and file dates, and plain
  `-c copy` zeroes CreateDate [E2][E4].

References: exiftool `-tagsFromFile` [E1], FAQ on file dates [E2], QuickTime tags [E3].

### 4.2 What parity compares

1. **Tags.** `meta` of SRC versus TMP. Every tag in SRC must exist in TMP with an equal
   value unless an allowlist row matches. Tags added in TMP are only logged, unless they are
   listed as forbidden additions (none in v1). The allowlisted `XMP-x:XMPToolkit` writer-stamp
   difference is logged in the journal as information (`tags_allowed`, old and new value), never a
   failure.
2. **Track groups.** These are matched by `(HandlerType, index within that handler type)`,
   not by `TrackN`, because track numbers shift when streams are reordered.
3. **Streams (ffprobe, exiftool cannot see these).**
   - Counts per `codec_type` must be equal, minus only the drops the user allowed by flag
     (listed in the plan).
   - Per video: width, height, SAR, display-matrix rotation (`side_data rotation`),
     `color_*`, `field_order` (unless bwdif is planned) and `pix_fmt` (must equal the
     profile target).
   - Per audio: channels, `channel_layout`, `sample_rate`, `tags.language`, `tags.title`,
     `disposition`.
   - Per subtitle: language and count.
   - Chapters: count, start/end (±1 ms) and titles.
   - `format.tags`: every source key present, except those in the allowlist.
4. **Rotation**: compare ffprobe rotation with ffprobe and exiftool `Composite:Rotation`
   with exiftool. The conventions differ: on the same synthetic file ffprobe reported 90
   and exiftool reported 270.

### 4.3 Allowlist (tags allowed to differ)

> Card C06 (L review) tightened this seed: `always` rows that can hold user content now have value or
> operation conditions, zero dates may only take the source's own CreateDate, and two `meta` box rows were
> added. The current rows and the reason for each are in `references/metadata.md`; the table below is the
> C01 seed, kept for history.

Kept as data in `references/parity-allowlist.tsv`
(`pattern  kind  condition  reason`). The C01 seed, every row observed in the local diff:

| Pattern | Kind | Condition |
|---|---|---|
| `SourceFile`, `System:FileName`, `System:Directory`, `System:FileSize`, `System:FileAccessDate`, `System:FileInodeChangeDate` | changed | always |
| `File:FileType`, `File:FileTypeExtension`, `File:MIMEType` | changed | container changed |
| `QuickTime:MajorBrand`, `QuickTime:MinorVersion`, `QuickTime:CompatibleBrands`, `QuickTime:MediaDataOffset`, `QuickTime:MediaDataSize`, `QuickTime:TimeScale`, `QuickTime:MovieHeaderVersion` | changed | always |
| `QuickTime:ModifyDate`, `Track*:TrackCreateDate`, `Track*:TrackModifyDate`, `Track*:MediaCreateDate`, `Track*:MediaModifyDate` | changed | **only if the source value is `0000:00:00 00:00:00`** (ffmpeg fills them from mvhd). A real source date must match |
| `QuickTime:Duration`, `Track*:TrackDuration`, `Track*:MediaDuration` | changed | within 1 video frame + 1 audio frame |
| `Composite:AvgBitrate`, `Track*:AverageBitrate`, `Track*:MaxBitrate`, `Track*:BufferSize` | changed/added | always |
| `Track*:VendorID`, `Track*:HandlerClass`, `Track*:HandlerVendorID`, `Track*:HandlerDescription`, `Track*:LayoutFlags`, `Track*:PurchaseFileFormat`, `Track*:GraphicsMode`, `Track*:OpColor`, `Track*:TrackHeaderVersion`, `Track*:MediaHeaderVersion` | changed/removed | always |
| `Track*:MediaLanguageCode` | changed | only `32767`/empty → `und` |
| `Track*:CompressorID`, `Track*:CompressorName`, `Track*:BitDepth`, `Track*:AudioFormat`, `Track*:AudioBitsPerSample`, `Track*:VideoFieldOrder` | changed | re-encode or audio transcode of that track (or planned deinterlace) |
| `Keys:Encoder`, `Keys:CreationTime`, `Keys:Location`, `Keys:Location-eng`, `UserData:Encoder`, `ItemList:Encoder` | added | always |
| `UserData:SoftwareVersion` | changed | only when the source value starts with `Lavf` |
| `System:FileCreateDate` | changed | Linux only (birth time cannot be set) |

**Must match (never allowlisted), checked explicitly so the C03 test names them:**
- every `Keys:*` from the source (Make, Model, Software, CreationDate with its time zone,
  GPSCoordinates, ContentIdentifier, ...);
- every `XMP-*:*` except the exact writer stamp `XMP-x:XMPToolkit` (#671: ExifTool rewrites its
  version when re-serializing the packet; source dates, description, title and any other XMP tag
  still must match);
- every `UserData:*` except `Encoder`, and `SoftwareVersion` when it starts with `Lavf`;
- every `ItemList:*`;
- `QuickTime:CreateDate` when the source value is non-zero;
- `Composite:Rotation`;
- `Composite:GPS*`;
- `System:FileModifyDate`;
- `System:FileCreateDate` (macOS);
- `System:FilePermissions`.

**Verdict.** **FAIL** if any non-allowlisted tag is missing or changed, or any stream
check fails. A FAIL discards TMP and leaves the source untouched. There is no "warn" level
for metadata.

### 4.4 Live Photo identifiers

Live Photo motion parts are `never` (N4), so their `Keys:ContentIdentifier` and the still's
`MakerNotes:ContentIdentifier` stay equal by construction. Any other file that carries
`Keys:ContentIdentifier` is N8. Parity still lists `Keys:ContentIdentifier` explicitly as
must-match, in case a future rule lets such a file through.

### 4.5 File dates

- Record at scan time: `st_mtime_ns`, `st_atime_ns`, and on macOS `st_birthtime`.
- After the final rename:
  - set atime and mtime with `os.utime(path, ns=(atime_ns, mtime_ns))`;
  - on macOS, set birth time with `SetFile -d "MM/DD/YYYY HH:MM:SS" path`, read back with
    `GetFileInfo -d`, compared to the second.
- On Linux birth time is not settable; that is reported, not failed.
- File mode is copied with `shutil.copymode`.
- The backup copy (§6) keeps all times too (`shutil.copy2`, plus SetFile on macOS).

---

## 5. Quality verification

### 5.1 Structural checks (always, every written file; **FAIL** on any)

- Full decode of TMP: `ffmpeg -v error -err_detect crccheck+bitstream+buffer -i TMP -map 0:v -map 0:a? -f null -`;
  the stderr classification is shared with media-repair (`medialib.classify_decode_lines`): only
  real decoder errors fail, benign muxer/probe noise (null-muxer non-monotonic dts, ...) passes.
  (Subtitle streams are excluded: they cannot be written to the null muxer, so mapping them
  would wrongly fail every file with subtitles.)
- `codec_name`, `profile`, `codec_tag_string`, `pix_fmt` and `color_*` equal the profile
  target.
- Duration delta ≤ 1 frame (video) and ≤ 1 audio frame per audio stream.
- Video packet count equals the source's. With a planned bwdif deinterlace it must be
  exactly 2× the source.
- VFR or not, the PTS digest must match after rescaling to the output time base (±1 tick
  per packet). With `remux`, the video packet sizes digest must match too (proof of a
  bit-exact copy).
- The stream and metadata parity of §4 passes.
- `moov` comes before `mdat` (top-level box walk); this must hold after exiftool too
  (verified locally).
- macOS with `swift` available: `apple_playable.swift TMP` (shared with media-repair through
  `shared/`) must exit 0 with `isPlayable: true`, no `error`, and every video/audio track playable.
  If `swift` is missing, or on Linux, this check is reported as `skipped (<reason>)`, not passed.
- Re-encode: the first decoded frames' `interlaced_frame`/`top_field_first` match the planned field
  order (the stream tag alone is not trusted). HDR: first-frame mastering display and content light
  level equal in SEI units (card C06).

### 5.2 Visual metrics (re-encode only; remux is bit-exact and skips them)

- **Full length by default.** Every frame is compared: the user prefers thoroughness, and
  time is not a constraint. `--quality-sample N` (N segments of 10 s, input-side `-ss`/`-t`
  on both inputs) exists only for an explicit user request. This **supersedes** the
  "sampled segments" wording of card C04 in BACKLOG.md.
- Both inputs get `-noautorotate`. The reference goes through the **same** deterministic
  transforms as the encode (pad, bwdif, range-preserving format conversion to the output
  pix_fmt), so the metric measures encode loss, not planned changes.
  `settb=1/1000,setpts=N*1000` on both sides: frames are paired by decode index (one second
  apart, so the null muxer never sees equal DTS), because pairing by timestamp is fragile
  (a one-tick rounding difference pairs the neighbouring frame) [V2].
- Always computed (built-in filters):
  `[d][r]ssim=stats_file=ssim.log` and `[d][r]psnr=stats_file=psnr.log` [R1], from which
  mean, minimum and 1st percentile are taken.
- When libvmaf is present:
  `libvmaf=model=version=vmaf_v0.6.1:feature=name=psnr|name=float_ssim:n_threads=<cpu>:log_fmt=json:log_path=vmaf.json`
  with the distorted file as the **first** input [V1]. Use `vmaf_4k_v0.6.1` when
  height ≥ 2160. Report mean, harmonic mean, minimum and 1 % low.
  - For HDR sources VMAF is **informational only**: the model was trained on SDR.

Thresholds (policy, user decision D4 in `plan/DECISIONS.md`: WARN applies the item and reports;
severe floors apply too while `quality_warning_policy` is `warn`, except a hardware encode below a
severe floor, which is retried on the CPU per `references/hwaccel.md` (#531); calibrated in A03 on real
files; the plan records the values used). See `references/quality.md` for the current table:

| Metric | WARN below | Severe floor below |
|---|---|---|
| SSIM All, mean | < 0.985 | < 0.95 |
| PSNR-Y, mean | < 40 dB | < 32 dB |
| PSNR-Y, 1 % low frame | < 34 dB | < 25 dB |
| VMAF mean (SDR only) | < 93 | (none) |
| VMAF 1 % low (SDR only) | < 85 | (none) |

- The FAIL floors catch broken pipelines (misalignment, wrong range or matrix), not taste.
- About 6 VMAF points ≈ 1 JND [V3].
- No primary source backs "VMAF ≥ 95 = transparent", so VMAF never FAILs.
- The research note's synthetic `testsrc2` scored VMAF 76 at CRF 18. Synthetic patterns are
  not evidence of quality, so the C04 tests assert only the pipeline, never the thresholds.

---

## 6. Safety flow

### 6.1 scan (read-only)

`scan.py` walks the roots (sorted, NFC-normalised comparison keys, raw on-disk names
kept for filesystem access, no symlink following) and runs the §1
rules per file. It writes:
- `PLAN_DIR/plan.json`;
- `report.csv`;
- `report.html` (class counts, per-file reason, planned losses, estimated work, a `quality`
  section with the D4 thresholds from the plan settings, and a per-item `quality` column that
  reads `n/a (class X)` for never-touch classes and `pending (measured at apply time)` for
  convertible items; apply re-renders it with the final status of every item — `KEPT`
  (e.g. `KEPT: size_guard: ...`), `REJECTED` / `REFUSED` / `FAILED` with reasons,
  `not run` for items the run skipped — see §5.2);
- `summary.txt` (includes the provisional quality thresholds and the per-codec growth forecast);
- `review.csv`.

Stderr progress (`--progress on`, default) prints phase counters (`[scan 3/4 probe] i/N`) with an
approximate ETA (`ETA ~Xs/~XmYYs/~XhYYm`) computed from elapsed time; it stays out of stdout and
every output file, so `--progress off` is byte-identical.

`plan.json` (keys sorted, deterministic; the same input gives the same bytes apart from
`created`):
```json
{"version": 1, "created": "...", "tool_versions": {"ffmpeg": "...", "ffprobe": "...", "exiftool": "...", "libx265": true, "libvmaf": true},
 "settings": {"profile": "compat", "crf_h264": 18, "crf_h264_sd": 17, "crf_hevc": 20, "preset": "slow",
              "min_saving": 0.10, "output": "replace", "backup_dir": "media-convert-backup", "deinterlace": "keep", "ac3": "aac", "thresholds": {...}},
 "items": [{"id": "000001", "src": "rel/path.AVI", "root": 0, "size": 123, "mtime_ns": 0, "birthtime": 0, "sha256": "...",
            "class": "reencode", "rule": "E1", "reason": "mpeg4 Part 2 in AVI", "target": "rel/path.mp4",
            "profile": "compat", "video": {...ffprobe summary...}, "vfr": false, "pts_digest": "...",
            "planned_changes": ["audio mp3->copy", "padded 1px"], "planned_losses": [], "sidecars_renamed": []}]}
```

### 6.2 apply (only after the user reviewed the plan)

`apply.py PLAN_DIR/plan.json [--only ID,...] [--output replace|beside] [--backup-dir DIR]`
`[--accept-growth] [--skip-growth-risk] [--quality-sample N] [--dry-run] [--limit N] [--ffmpeg PATH] [--ffprobe PATH] [--progress on|off] [--jobs N] [--hwaccel off|auto|hybrid|nvenc|amf|qsv|vaapi|videotoolbox] [--gpu-jobs N] [--hybrid-route off|large]`. Per item, in order
(`--jobs N` converts N items in parallel processes; the journal, stdout and
report files are still written in plan order, so every output is identical for
any N; the in-process test seams apply only to `--jobs 1`):

1. **Stale-plan refusal.**
   - Re-stat: size and `mtime_ns` must equal the plan.
   - Re-hash: SHA-256 must equal the plan (thorough by default).
   - The tool versions must equal `tool_versions`. A different ffmpeg means a new scan.
   - Refuse any path inside `*.photoslibrary` or a reference root.
2. **Free space.** At least 2 × source size plus 1 GiB must be free on the target volume.
3. Encode or remux to a hidden temp file in the **target folder** (same filesystem, so the
   rename is atomic): `.<stem>.mcv-<id>-<token>.tmp.mp4` (per-run 16-hex token, created
   exclusively; the unique path is journaled in the pending record so undo sweeps only ours).
   The encoder child is tied to its parent (Windows Job Object with kill-on-close; the pool
   worker kills its active child before the parent-death watchdog exits; Linux serial children
   get `PR_SET_PDEATHSIG`), so a killed `apply.py` or worker does not leave ffmpeg running.
4. Run §4 metadata restore, §5.1 structural checks, §5.2 metrics and the §3 size guard.
   A structural/parity FAIL, a metric FAIL, or a WARN while the plan's
   `quality_warning_policy` is not `warn`: delete the temp file, journal `status:
   rejected`, and leave the source untouched. (Default policy `warn`: WARN applies the
   item and is reported — decision D4, see §5.2.)
5. **Write-ahead (§225).** Before any placement, append one `committing` intention
   line per runnable item (fsync), in plan order, for any `--jobs N`; right before
   commit, the record is refreshed (fsync) with the verified hashes of what is about
   to be placed (`target_sha256`, `subtitle_sidecars`), so an interrupted commit's
   outputs can be verified later even if an orphan worker finishes it after a kill
   (§328). A kill/Ctrl+C mid-run leaves intentions without terminals: untouched ones
   are retried under the old intention, touched ones are refused until `undo.py`
   restores them (see 6.3).
6. **Commit.** The default output mode is decision D1 (`replace`, decided).
   - `replace` (decided default):
     - Move SRC to `BACKUP/<relative path>` (default `media-convert-backup/` next to each
       root, same volume, so it is a `rename`).
     - Across volumes: `copy2`, SHA-256 verify, then unlink. The original is never deleted
       before a verified copy exists.
     - Then `os.replace(TMP, TARGET)`. `TARGET` must not exist unless it is SRC's own
       path, which was just moved away.
   - `beside`:
     - `os.rename(TMP, TARGET)` next to the source; the source stays.
     - If TARGET would equal SRC (an MP4 re-encode), the name becomes `<stem>.conv.mp4`.
   - **Never overwrite** a file the plan did not name. **Never delete originals by
     default.** The backup folder is only ever emptied by the user.
7. Restore file dates and mode (§4.5). SHA-256 the final file.
8. **Sidecars.**
   - Sidecars named `<full name>.<ext>` (`X.AVI.xmp`, `X.AVI.json`) are renamed to
     `X.mp4.<ext>` in `replace` mode, journaled.
   - Sidecars named `<stem>.<ext>` (`X.xmp`, `X.AAE`) stay as they are; the stem is
     unchanged.
9. **Journal.** Append the terminal line to `PLAN_DIR/journal.jsonl` (fsync):
   - id, op;
   - src, src_sha256;
   - backup, backup_sha256;
   - target, target_sha256;
   - times, metrics, verdicts, tool versions, timestamp.
   - Also update `mapping.csv` (old path → new path).
   - Covered `committing` lines are compacted away at the end, so a complete
     journal holds exactly the terminal records in plan order, identical for
     any N.
10. Resumable: items with a `done` journal line are skipped. `--jobs N` parallelizes
   items (processes, default 1 = serial) and stays out of the plan settings, so
   resume works across N (x264 and x265 themselves are already multithreaded).

### 6.3 undo

`undo.py PLAN_DIR [--only ID,...] [--dry-run] [--jobs N]` walks the journal in reverse
(newest first; `--jobs N` restores on threads but still appends the journal
newest-first, so the journal is identical for any N). Unresolved `committing`
intentions (§225) are resolved first, newest first:
- A pre-commit kill (source intact, no backup/target yet, only the `committing`
  intention journaled): reported as `undone` (orphan intention resolved, exit 0),
  and the record's own journaled unique interrupted-encode temps (regular files
  only; never pre-existing fixed-suffix files or symlinks) are swept - never user
  files - in `replace` and `beside`. A second undo pass is a
  silent no-op, never a false `backup is missing` refusal.
- An owned temp that still exists after the sweep (Windows: ffmpeg still holds the
  file open) makes the item `refused` (exit 1), keeps the intention open, and names
  the file and the reason ("still in use; wait for ffmpeg to finish and run undo
  again"); a later undo after ffmpeg exits sweeps it and completes (exit 0). A temp
  that is already gone still counts as success.
- Nothing else untouched: no-op.
- Touched: the verified backup restores the original (SHA-256 against the
  journaled `src_sha256`); created outputs are removed. Unverifiable states
  are refused and reported, never touched. Planned sidecars are removed only when
  their journaled hash matches.
- The converted file is removed **only if** its SHA-256 still equals `target_sha256`.
  Otherwise the item is refused and reported: the user changed it, and nothing is lost.
- The original is restored from the backup (SHA-256 verified, times restored).
- Renamed sidecars are renamed back.
- `beside` items: the new file is removed under the same SHA rule (`target_sha256`
  from the prepared intention, or refused when unverifiable/changed).
- Each undo appends `undone` to the journal, so running undo twice is a no-op.

---

## 7. Doctor and CLI sketch

### 7.1 `requirements.tsv` rows (same 13-column format as media-repair; every check starts with `command -v`, per T02)

The ffmpeg binary is selected by `MEDIA_CONVERT_FFMPEG` / `MEDIA_CONVERT_FFPROBE` (env) or
`--ffmpeg PATH` / `--ffprobe PATH`, defaulting to `ffmpeg`/`ffprobe` on PATH. The doctor
checks **the selected** binary. On macOS, `zscale` lives in the keg-only `ffmpeg-full`
(`$(brew --prefix)/opt/ffmpeg-full/bin/ffmpeg`), and SKILL.md tells the agent to export
`MEDIA_CONVERT_FFMPEG` to it when the user wants `--sdr-copy`.

```
# name	level	check	purpose	brew	apt	dnf	pacman	zypper	apk	winget	url	note
python3	required	command -v python3 >/dev/null && python3 -c 'import sys; assert sys.version_info>=(3,9)'	runs the scripts (stdlib only)	python	python3	python3	python	python3	python3	Python.Python.3.12	https://www.python.org/downloads/	-
ffmpeg	required	command -v "${MEDIA_CONVERT_FFMPEG:-ffmpeg}" >/dev/null && "${MEDIA_CONVERT_FFMPEG:-ffmpeg}" -hide_banner -version	remux, re-encode, decode test, SSIM/PSNR	ffmpeg	ffmpeg	ffmpeg	ffmpeg	ffmpeg	ffmpeg	Gyan.FFmpeg	https://ffmpeg.org/download.html	Fedora: RPM Fusion ffmpeg (ffmpeg-free lacks libx264/libx265); openSUSE: Packman
ffprobe	required	command -v "${MEDIA_CONVERT_FFPROBE:-ffprobe}" >/dev/null && "${MEDIA_CONVERT_FFPROBE:-ffprobe}" -version	stream inspection, PTS digest	ffmpeg	ffmpeg	ffmpeg	ffmpeg	ffmpeg	ffmpeg	Gyan.FFmpeg	https://ffmpeg.org/download.html	-
libx264	required	command -v "${MEDIA_CONVERT_FFMPEG:-ffmpeg}" >/dev/null && "${MEDIA_CONVERT_FFMPEG:-ffmpeg}" -hide_banner -encoders 2>/dev/null | grep -q ' libx264 '	default compat profile	ffmpeg	ffmpeg	ffmpeg	ffmpeg	ffmpeg	ffmpeg	Gyan.FFmpeg	https://trac.ffmpeg.org/wiki/Encode/H.264	-
exiftool	required	command -v exiftool >/dev/null && exiftool -ver	metadata copy + parity gate (mandatory here)	exiftool	libimage-exiftool-perl	perl-Image-ExifTool	perl-image-exiftool	exiftool	exiftool	OliverBetz.ExifTool	https://exiftool.org/	-
libx265	recommended	command -v "${MEDIA_CONVERT_FFMPEG:-ffmpeg}" >/dev/null && "${MEDIA_CONVERT_FFMPEG:-ffmpeg}" -hide_banner -encoders 2>/dev/null | grep -q ' libx265 '	hevc profile; REQUIRED for 10-bit/HDR sources (scan marks them blocked without it)	ffmpeg	ffmpeg	ffmpeg	ffmpeg	ffmpeg	ffmpeg	Gyan.FFmpeg	https://trac.ffmpeg.org/wiki/Encode/H.265	-
libvmaf	recommended	command -v "${MEDIA_CONVERT_FFMPEG:-ffmpeg}" >/dev/null && "${MEDIA_CONVERT_FFMPEG:-ffmpeg}" -hide_banner -filters 2>/dev/null | grep -q ' libvmaf '	VMAF quality report (SSIM/PSNR work without it)	ffmpeg	ffmpeg	ffmpeg	ffmpeg	ffmpeg	ffmpeg	Gyan.FFmpeg	https://github.com/Netflix/vmaf	verify per distro in T03 CI
zscale	optional	command -v "${MEDIA_CONVERT_FFMPEG:-ffmpeg}" >/dev/null && "${MEDIA_CONVERT_FFMPEG:-ffmpeg}" -hide_banner -filters 2>/dev/null | grep -q ' zscale '	only for --sdr-copy (HDR->SDR tone-map)	ffmpeg-full	ffmpeg	ffmpeg	ffmpeg	ffmpeg	ffmpeg	Gyan.FFmpeg	https://ffmpeg.org/ffmpeg-filters.html#zscale	macOS: brew install ffmpeg-full (keg-only) and export MEDIA_CONVERT_FFMPEG=$(brew --prefix)/opt/ffmpeg-full/bin/ffmpeg
setfile	recommended	[ "$(uname)" != Darwin ] || command -v SetFile >/dev/null	macOS only: restore file birth time; N/A on Linux	-	-	-	-	-	-	-	https://developer.apple.com/xcode/resources/	macOS: xcode-select --install
swift	optional	[ "$(uname)" != Darwin ] || command -v swift >/dev/null	macOS only: AVFoundation playability gate	-	-	-	-	-	-	-	https://developer.apple.com/xcode/resources/	macOS: xcode-select --install
```

### 7.2 CLI sketch

```
scan.py ROOT [ROOT...] --out PLAN_DIR
        [--reference DIR]... [--min-age 10m] [--cache FILE] [--profile compat|hevc] [--recompress]
        [--crf N] [--preset slow|slower|veryslow] [--min-saving 0.10]
        [--deinterlace keep|bwdif] [--ac3 aac|copy] [--sdr-copy]
        [--drop-data-streams] [--extract-bitmap-subs] [--drop-hdr10plus] [--allow-lossy-from-master]
        [--output replace|beside] [--backup-dir NAME] [--include-excluded] [--include-takeout-trash] [--exclude-list FILE]
        [--ffmpeg PATH] [--ffprobe PATH] [--tz Area/City] [--progress on|off] [--jobs N]
        -> plan.json, report.csv, report.html, review.csv, summary.txt   (read-only)

apply.py PLAN_DIR/plan.json [--output replace|beside] [--backup-dir DIR] [--only ID,...]
        [--accept-growth] [--skip-growth-risk] [--quality-sample N] [--limit N] [--dry-run] [--apply]
        [--ffmpeg PATH] [--ffprobe PATH] [--progress on|off] [--jobs N]
        -> journal.jsonl, mapping.csv, logs/, metrics/<id>.{ssim,psnr,vmaf}

undo.py PLAN_DIR [--only ID,...] [--dry-run] [--jobs N]

With `--jobs N` (CTRL-C-POOLS #239) the scan probe pool is created outside
the `with` block and torn down with cancel + no-wait shutdown on Ctrl+C
(never joining queued futures), so SIGINT --jobs 4 exits 130 in < 2 s with
the journal kept + resumable; `MEDIA_CONVERT_SCAN_TEST_SLOW_S` (seconds) is
the test-only per-probe sleep for that prompt-exit test.
The scan progress counter includes an ETA (`[scan 3/4 probe] 12/128 ETA ~1m40s`)
from elapsed time; it is stderr-only and `--progress off` silences it.
```

Loss-accepting flags are recorded in plan.json at scan time; apply cannot add new losses.
Exit codes: 0 ok, 1 some items failed or were rejected (reported), 2 usage error or refused
plan.

---

## 8. Test matrix (synthetic only; generated by `tests/run_tests.py` into a temp dir)

**Base recipe.** Each fixture starts from
`ffmpeg -f lavfi -i testsrc2=s=WxH:r=R:d=3 -f lavfi -i sine=d=3`, plus the flags in the
table.

**Metadata.**
- Set with `exiftool` using obviously fake values: `Keys:Make=TestMake`,
  `Keys:GPSCoordinates="10.5, 20.25, 30"`, `Keys:CreationDate="2001:02:03 04:05:06+01:00"`,
  `XMP-dc:Description=synthetic`.
- Set mtime with `touch -t 200102030405`.
- Rotation via `ffmpeg -display_rotation 90 -i X -c copy` (tested).

**Pure decision-engine tests.** Fixtures that ffmpeg cannot synthesise use **mocked probe
JSON**. The C02 engine is a pure function `decide(probe, meta, context) -> (class, rule,
reason)`.

| # | Fixture | Generated how | Expected |
|---|---|---|---|
| 1 | H.264 High MOV, AAC, rot 90, Keys+XMP | libx264 + `-display_rotation 90` + exiftool | K1 keep, untouched (SHA equal) |
| 2 | same as 1 but MPEG-4 Part 2 video | `-c:v mpeg4` in MOV + rotation | E1; output keeps 640x360 + rotation 90, all Keys/XMP; parity PASS |
| 3 | VFR H.264 in MKV | `settb=1/1000,setpts='if(lt(N,30),N*33,990+(N-30)*66)'` + `-fps_mode passthrough` | M1 remux; PTS digest equal; packet-size digest equal |
| 4 | VFR MPEG-4 Part 2 | same timing with `-c:v mpeg4` | E1; PTS digest equal after re-encode |
| 5 | HEVC Main10 HLG MP4 hvc1 | libx265 `yuv420p10le`, `colorprim=bt2020:transfer=arib-std-b67:colormatrix=bt2020nc`, `-tag:v hvc1` | K1 keep |
| 6 | HDR10 H.264 High 10 | libx264 `yuv420p10le` + smpte2084 tags (via `-color_trc`) | E1 forced `hevc` Main10; transfer/primaries kept; never H.264 8-bit |
| 7 | HEVC HDR10 with mastering display, hev1 | libx265 `hdr10=1:master-display=...:max-cll=1000,400` `-tag:v hev1` | M1 remux to hvc1; side data identical |
| 8 | Live Photo pair | MOV 3 s HEVC + `Keys:ContentIdentifier` + same-stem JPEG | N4 never |
| 9 | Live-like MOV with ContentIdentifier but MPEG-4 Part 2 | as 8, `-c:v mpeg4` | N4 never (rule order beats E1) |
| 10 | MPEG-2 interlaced 720x576 in `.mpg`, mp2 audio | `-c:v mpeg2video -flags +ilme+ildct -top 1 -c:a mp2` | E1 compat CRF 17; bwdif → 50p; frame count ×2; AAC |
| 11 | DV in AVI | `-c:v dvvideo -s 720x480 -pix_fmt yuv411p -c:a pcm_s16le` (+ `setsar=10/11,setfield=bff -flags +ildct`) | E1; PCM → AAC; SAR kept; stays interlaced `bb` (field order read from frames, chroma scaled per field) |
| 12 | MJPEG full range, odd size 641x361, AVI | `-c:v mjpeg -pix_fmt yuvj420p -s 641x361` | E1; pad to 642x362, range pc kept |
| 13 | already HEVC hvc1 MP4, AAC | libx265 Main | K1 keep |
| 14 | audio-less H.264 MKV | `-an` | M1 remux; output has 0 audio streams |
| 15 | multi-audio MKV (2 tracks, `language=por`/`eng`, second AC-3) + SRT subtitle | `-map` x3, `-c:a:1 ac3`, `-c:s srt` | M1 remux+audio; 2 AAC/copy tracks with languages; mov_text |
| 16 | H.264 MKV with timecode | `-timecode 01:00:00:00` | M1; `timecode` tag equal |
| 17 | VP9 + Opus WebM | `-c:v libvpx-vp9 -c:a libopus` (skip if encoder missing) | E1 compat |
| 18 | ProRes MOV | `-c:v prores_ks` | V1 review |
| 19 | already-compliant H.264 with `--recompress --profile hevc` at tiny bitrate | libx264 `-crf 40` | E2; size guard → `kept: size_guard` |
| 20 | mocked probes | DOVI side data / `view_ids_available` / 240 fps / `mebx` track / PGS subs / HDR10+ side data | N5 / N6 / N7 / V2 / V3 / V4 |
| 21 | safety | stale plan (touch after scan), target collision `X.AVI` + `X.mp4`, path inside `x.photoslibrary/`, reference folder | refused / V5 / N1 / N2 |
| 22 | parity negative | after the encode, strip `XMP-dc:Description` from TMP via a test hook | FAIL, source untouched |
| 23 | round trip | apply replace + undo; apply beside + undo; sidecar `X.AVI.xmp` | SHA of everything back to scan state; times equal |
| 24 | determinism | scan twice | identical plan bytes (except `created`) |

---

## 9. Card breakdown (refines C02-C05 in `plan/ROADMAP.md` and GitHub issues; historical — cards merged)

All cards run in the `convert` lane, sequentially, on branches `task/C0x-<slug>`. Shared
files come from `shared/` via `tools/sync_shared.py`: `media-convert` is listed in
`shared/targets.json` for `medialib.py`, `check_prereqs.sh` and `apple_playable.swift`.

**C02 - probe + decision engine (read-only plan)** - tier M - deps: C01, T01
- Files:
  - `plugins/media-convert/.claude-plugin/plugin.json`
  - `skills/media-convert/scripts/{scan.py, convlib.py, requirements.tsv, medialib.py(copy), check_prereqs.sh(copy)}`
  - `tests/run_tests.py` (decision part)
  - `shared/targets.json`
- DoD:
  - `convlib.decide()` implements §1 exactly, as a pure function.
  - Mocked-probe tests cover every rule id (N0-N8, R1, K1, V1-V6, M1, E1, E2) and the order
    conflicts (#9, #20).
  - Real fixtures #1, #3, #5, #8, #13, #14 classify correctly.
  - VFR detection and PTS digest work.
  - plan.json schema as in §6.1, deterministic (#24).
  - report.html, report.csv and review.csv are produced.
  - The doctor passes with the §7.1 rows.
  - `check_repo.py` and `claude plugin validate` pass (the plugin is registered in
    marketplace.json and the README table).

**C03 - converter with metadata parity gate** - tier M (parity allowlist reviewed by L)
- deps: C02
- Files:
  - `scripts/{apply.py, undo.py, parity.py}`
  - `references/parity-allowlist.tsv`
  - `references/metadata.md`
  - tests
- Reuse the logic of media-repair `replace_original.py` (backup, hash, atomic rename); do
  not import across plugins.
- DoD:
  - §2 profiles, §3 size guard, §4 restore and parity, §5.1 structural checks, and the §6.2
    and §6.3 flow are implemented.
  - Fixtures #2, #4, #6, #7, #10-#12, #15-#17, #19, #21-#23 pass.
  - On macOS a test checks birth time via `GetFileInfo`; on Linux it is skipped with a
    reason.

**C04 - quality report** - tier M - deps: C03
- Files: `scripts/quality.py`, `apply.py` hook, `references/quality.md`, tests.
- DoD:
  - Full-length SSIM and PSNR always run, VMAF when available; `--quality-sample` is
    opt-in.
  - The thresholds table from §5.2 lives in plan settings.
  - WARN applies the item and is reported (decision D4); FAIL always blocks.
  - The HDR VMAF result is marked informational.
  - Metrics are written to `metrics/` and summarised in report.html.
  - Tests assert that the pipeline runs (identical input → SSIM 1.0 and PSNR inf/≥ 60 dB;
    a deliberately broken colour matrix → FAIL). They do not assert perceptual thresholds.
  - The macOS `apple_playable.swift` gate is copied and wired in.

**C05 - docs, tests, 10+ loops** - tier M (docs, loops) + S (README pt-BR, marketplace) -
deps: C04
- Files: `SKILL.md`, `references/{decision-table.md, metadata.md, quality.md}`, `README.md`
  (pt-BR), `DEVLOG.md`, `LICENSE`.
- DoD:
  - SKILL.md workflow: doctor `--json` → show the install command → ask →
    `--install --yes` → scan → user reviews report.html → apply → undo.
  - SKILL.md states the pipeline order (top of this spec).
  - DEVLOG has ≥ 10 loops confronted with HandBrake presets, Tdarr, Unmanic, FileFlows,
    ab-av1 (VMAF-targeted CRF), the ffmpeg wiki recipes and the exiftool FAQ, each with one
    test.
  - Full suite green on macOS; Linux in T03 CI.

**A03 convert audit** (unchanged: deps C04, U1) also calibrates CRF and the §5.2
thresholds on real files (read-only copies only) and confirms that Photos and Google Photos
read the restored Keys GPS/date from an MP4 (research gap).

---

## 10. Open decisions for the user (pt-BR, ready to ask; HISTORICAL — all decided, see `plan/DECISIONS.md`)

Finals (do not re-ask): **D1** replace (original goes to `media-convert-backup/`, never
deleted); **D2** AC-3/E-AC-3 become AAC (`--ac3 copy` keeps them); **D3** interlaced kept
(`--deinterlace bwdif` opt-in; interlaced → HEVC refused, rule V6); **D4** quality
warnings apply and report (`quality_warning_policy: warn`, structural/parity FAILs block).

- **D1 - Saída padrão.** Ao converter, você prefere (a) **substituir**: o original vai para
  a pasta de backup `media-convert-backup/`, com a mesma estrutura de pastas, nunca apagado;
  ou (b) **gravar ao lado**: o arquivo novo fica junto do original e os dois permanecem?
  *Proposta: (a).*
- **D2 - Áudio AC-3/E-AC-3 (câmeras AVCHD, DVDs).** Converter para AAC 256k/512k, que toca
  em tudo, inclusive navegadores (perda inaudível)? Ou copiar o AC-3 sem mexer, que não toca
  em alguns navegadores e apps? *Proposta: converter para AAC.*
- **D3 - Vídeo entrelaçado antigo (MPEG-2/DV de filmadora).** Desentrelaçar para 50p/60p
  (bwdif, movimento suave, recomendado pela Apple)? Ou manter entrelaçado, que é mais fiel ao
  original mas pode mostrar "pente" em telas modernas? *Proposta: desentrelaçar.*
- **D4 - Avisos de qualidade (SSIM/PSNR/VMAF abaixo do limite).** Bloquear o arquivo até
  você aprovar, ou aplicar e só avisar no relatório? *Proposta: bloquear até aprovar.*

Decided by the architect (not asked):
- default profile H.264 / CRF 18 slow (HANDOFF section 4);
- HEVC forced for HDR/10-bit;
- size guard 0.90 for optional recompress only;
- full-length metrics;
- no Live Photo opt-in in v1;
- no hardware encoders in v1.

---

## 11. Local verification done for this spec (C01)

On macOS with ffmpeg 9.1 and exiftool 13.66, using a synthetic 640x360 H.264 MOV with a
90° display matrix, Keys (Make, Model, ContentIdentifier, CreationDate with time zone,
GPSCoordinates), XMP, a non-zero `QuickTime:CreateDate` and an old mtime:
- The §4.1 recipe was re-encoded to MP4 with step 2 applied.
- The resulting diff contained **only** rows covered by the §4.3 allowlist.
- No `Keys:MajorBrand` junk appeared.
- XMP, all Keys, rotation 90, file mtime and macOS birth time were restored.
- `moov` stayed before `mdat` after exiftool (`ftyp, moov, free, uuid, mdat`).
- ffprobe reports rotation 90 where exiftool's `Composite:Rotation` reports 270 for the
  same file (§4.2.4).

Not verified here (moved to A03 or C03): real iPhone, Android and camcorder files; Linux
`FileCreateDate` behaviour; the HDR10 x265-params round trip.

---

## Sources

- [A1] Apple, HLS Authoring Specification for Apple Devices (H.264 High, `hvc1` over `hev1`,
  HDR10/HLG/DV, deinterlace 30i→60p): https://developer.apple.com/documentation/http-live-streaming/hls-authoring-specification-for-apple-devices
- [A2] Apple, Incorporating HDR video with Dolby Vision (iPhone DV 8.4 / HLG base):
  https://developer.apple.com/av-foundation/Incorporating-HDR-video-with-Dolby-Vision-into-your-apps.pdf
- [F1] FFmpeg wiki, H.264 (CRF 17-18 visually lossless, presets, yuv420p, faststart): https://trac.ffmpeg.org/wiki/Encode/H.264
- [F2] FFmpeg wiki, H.265 (CRF equivalence, `-tag:v hvc1`, 25-50 % savings): https://trac.ffmpeg.org/wiki/Encode/H.265
- [H1] HandBrake official presets (H.264+AAC MP4 general presets; HEVC for 4K): https://handbrake.fr/docs/en/latest/technical/official-presets.html
- [H2] HandBrake, constant quality vs average bit rate (RF guidance, output larger than input): https://handbrake.fr/docs/en/latest/technical/video-cq-vs-abr.html
- [D1] Android supported media formats (H.264 everywhere, HEVC/AV1 baselines, AAC 5.1, HLG): https://developer.android.com/media/platform/supported-formats
- [C1] caniuse HEVC: https://caniuse.com/hevc · [C2] caniuse AV1: https://caniuse.com/av1
- [E1] ExifTool application documentation (`-tagsFromFile`, `--TAG` exclusion, `-api`): https://exiftool.org/exiftool_pod.html
- [E2] ExifTool FAQ (copying all metadata, FileModifyDate/FileCreateDate, `-P`, macOS setfile): https://exiftool.org/faq.html
- [E3] ExifTool QuickTime tags (Keys, ItemList/UserData preference, QuickTimeUTC, GPS precision): https://exiftool.org/TagNames/QuickTime.html
- [E4] ffmpeg-trac #4209 (iOS metadata not copied to MP4; `use_metadata_tags`): https://lists.ffmpeg.org/pipermail/ffmpeg-trac/2018-December/046719.html
- [E5] ExifTool forum, Live Photo ContentIdentifier / pairing: https://exiftool.org/forum/index.php?msg=80686
- [R1] FFmpeg filters documentation (`ssim`, `psnr`, `bwdif`, `zscale`, `tonemap`, `libvmaf`): https://ffmpeg.org/ffmpeg-filters.html
- [V1] FFmpeg libvmaf filter (distorted first, models, features, n_subsample): https://ffmpeg.org/ffmpeg-filters.html#libvmaf
- [V2] Netflix VMAF, ffmpeg usage (timestamp sync, `setpts=PTS-STARTPTS`): https://github.com/Netflix/vmaf/blob/master/resource/doc/ffmpeg.md
- [V3] Streaming Learning Center, JND and VMAF (~6 points): https://streaminglearningcenter.com/blogs/finding-the-just-noticeable-difference-with-netflix-vmaf.html
- Dolby Vision RPU not carried by ffmpeg re-encode: https://ffmpeg.org/pipermail/ffmpeg-devel/2023-September/315034.html
