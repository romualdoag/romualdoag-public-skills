# Metadata handling in apply.py (implemented in `scripts/parity.py`)

Order per item: ffmpeg writes a temp MP4 in the target folder (`-map_metadata 0 -map_chapters 0`,
`-movflags +faststart+use_metadata_tags`, `-noautorotate`), then
`exiftool -tagsFromFile SRC -XMP:all -Keys:all -UserData:all -ItemList:all --Keys:MajorBrand
--Keys:MinorVersion --Keys:CompatibleBrands -FileModifyDate [-FileCreateDate on macOS]`, then the file
mode, mtime/atime (`os.utime`) and macOS birth time (`SetFile -d`, second precision) are restored.
A lossy 3GPP `loci` atom created by ffmpeg is removed when the source had none.

QuickTime `ilst` (c) atoms of the source (`©xyz`, `©mak`, `©mod`, ...) are kept byte-for-byte: after the
exiftool pass, `_sync_ilst_items` replaces/inserts the source boxes in `moov/udta/meta/ilst` and fixes the
enclosing box sizes plus `stco`/`co64` chunk offsets when `moov` precedes `mdat`. When the source carries
make/model/location only as those atoms (no mdta `Keys` counterpart), `build_cmd` tells ffmpeg to skip its
own `make`/`model`/`location` metadata copy, so no coarser `Keys:Location` or second `loci` is written next
to the preserved `©xyz`. Parity stays strict: a really different location or make is still rejected.

Parity gate (`parity.py`): every source tag (exiftool `-j -G1 -a -n`) must exist with an equal value in the
output unless a row of `parity-allowlist.tsv` allows it (pattern, condition, reason). Track groups are matched by
(handler type, index), not by TrackN. Stream checks (ffprobe): counts per type, size (+1 px if padded), SAR,
rotation, colour, field order (stream tag AND the first decoded frames of a re-encode), HDR10 mastering display and
content light level (first-frame side data, compared in SEI units), pix_fmt, audio channels/layout/rate/language/
title, default/forced (a muxer may mark a first track default, never lose one), chapters (+-1 ms, titles), every
source format tag.

Sources outside the QuickTime family (AVI, MKV, MPEG): exiftool tags of the old container (RIFF, Matroska, MPEG,
File:*...) cannot exist in an MP4, so by name only the user-metadata groups (Keys, UserData, ItemList, XMP, EXIF,
GPS, IPTC, ICC, MakerNotes, Composite GPS/Rotation, file dates and permissions) are compared; their content tags
are carried and verified as ffprobe format tags. Tested (card C06): MKV `title`, `comment`, `location` (GPS) and
`creation_time`, AVI INFO `title`, `comment`, `artist` arrive as MP4 format tags; a stripped `location` rejects the
item. EXIF/GPS blocks inside old camera AVIs cannot be written to an MP4 by exiftool, so such a file FAILS parity
(rejected, original untouched) rather than losing them silently.

## Allowlist review (card C06, tier L)

Principle: a tag may differ only when it is (a) a file-system or byte-layout fact, (b) a statistic or field the
muxer/encoder writes by itself with no user-authored content, whose user-visible meaning is verified elsewhere by a
stream check, or (c) changed by a planned operation named in the plan (container change, re-encode, padding,
retag). `always` is reserved for (a) and for (b) fields that never hold user content. Anything that can carry user
metadata - dates, GPS, rotation, Apple Keys (including `ContentIdentifier` / Live Photo pairing), camera make and
model, XMP user tags, title / description / keywords, track names, chapters, languages - is never allowlisted.
The single named exception is the exact `XMP-x:XMPToolkit` writer stamp (#671): it records which ExifTool/library
version serialized the XMP packet, not user content, and ExifTool rewrites it with its own version whenever it
re-serializes the packet (`-tagsFromFile -XMP:all` on every conversion). No `XMP*` pattern is allowed: the allowlist
guard test rejects any other XMP row or wildcard and keeps every XMP user tag (dates, description, title, GPS...)
strictly compared, so a changed `XMP-exif:DateTimeOriginal` or `XMP-xmp:CreateDate` still fails parity.
The plugin test suite (not installed with the skill) asserts that no row fnmatches a list of such protected keys. Two row families
touch dates and languages on purpose, and only for an UNSET source value: `zero_date` (source date
`0000:00:00 00:00:00` -> zero or the source's own CreateDate) and `und_language` (`32767`/empty -> `und`). A real
source date or language must match; `c06_pure` and the C03 parity tests assert both (`por` -> `und` FAILS, a
changed non-zero track date FAILS even after a re-encode).

Changes in C06 (before -> after):

| Row | Before | After | Why |
|---|---|---|---|
| `Track*:HandlerDescription` | always | `handler_default` | the hdlr name can be a user track name; only exact muxer defaults (`VideoHandler`/`SoundHandler`/`SubtitleHandler`/`DataHandler`, `VideoHandle`/`SoundHandle`, `Core Media ...`, `Apple Video Media Handler`, `GoPro AVC`...) may change - a user name merely ending in "handler" is not a default (fails closed). An unknown default fails closed (rejected) |
| `Track*:HandlerClass`, `Track*:HandlerVendorID` | always | `container_changed` | QuickTime-only hdlr fields (`mhlr`/`dhlr`, `appl`); an MP4 has none |
| `Track*:VendorID`, `Track*:LayoutFlags`, `Track*:PurchaseFileFormat` | always | `container_changed\|transcoded` | QuickTime sample-description fields; they change only with the container or a rewrite of that track |
| `Track*:AudioChannelTypes`, `AudioChannelBitmap`, `NumChannelDescriptions` | (missing: failed on Linux CI) | `container_changed\|transcoded` | same `chan` atom as LayoutFlags under older exiftool names |
| zero-date rows (`QuickTime:ModifyDate`, `Track*:Track/Media Create/ModifyDate`) | source zero -> anything | source zero -> zero or the source's own `QuickTime:CreateDate` | never accept an invented date (conversion time) |
| `Track*:CompressorID` | transcoded | `transcoded\|retagged` | `hev1`->`hvc1` / `avc3`->`avc1` remux (fixture #7) changes the fourcc on purpose |
| `QuickTime:HandlerType`, `QuickTime:HandlerVendorID` (movie `meta` box) | (failed) | `meta_box` | iTunes list (`mdir`) vs Keys (`mdta`) box format; only those values, every tag inside is compared by name |

Every row and its reason:

| Pattern | Condition | Reason |
|---|---|---|
| `SourceFile`, `System:FileName`, `System:Directory` | always | path of the inspected file / temp name; not metadata |
| `System:FileSize`, `System:FileAccessDate`, `System:FileInodeChangeDate` | always | properties of the new file; access and inode times change on every read/write |
| `File:FileType`, `File:FileTypeExtension`, `File:MIMEType` | container_changed | MOV/AVI/MKV -> MP4 |
| `QuickTime:MajorBrand`, `MinorVersion`, `CompatibleBrands` | always | `ftyp` brands written by the muxer |
| `QuickTime:MediaDataOffset`, `MediaDataSize` | always | byte layout (faststart, new stream sizes) |
| `QuickTime:TimeScale` | always | movie time scale picked by the muxer; timing is verified packet by packet (PTS check) |
| `QuickTime:MovieHeaderVersion` | always | `mvhd` version (32/64-bit times), no user content; ffmpeg's `mov_mdhd_mvhd_tkhd_version()` writes 1 once the duration reaches `INT32_MAX` ticks in the header's timescale, so the same values can be v0 in the source and v1 in the output. Dates and durations are still compared by their own tags |
| `Track*:TrackHeaderVersion` | always | `tkhd` version (32/64-bit times), same INT32_MAX tick rule; dates and durations still compared |
| `QuickTime:HandlerType`, `QuickTime:HandlerVendorID` | meta_box | movie `meta` box format, see above |
| `QuickTime:ModifyDate`, `Track*:TrackCreateDate`, `TrackModifyDate`, `MediaCreateDate`, `MediaModifyDate` | zero_date | only an unset (zero) source date; it may become zero or the source movie's own CreateDate |
| `QuickTime:Duration`, `Track*:TrackDuration`, `Track*:MediaDuration`, `Composite:Duration` | duration | within 1 video frame + 1 audio frame (AAC priming); the structural check is stricter per stream |
| `Composite:AvgBitrate`, `Track*:AverageBitrate`, `MaxBitrate`, `BufferSize` | always | derived bit-rate statistics |
| `Track*:VendorID` | container_changed\|transcoded | sample-description vendor of the writing muxer/encoder |
| `Track*:HandlerClass`, `Track*:HandlerVendorID` | container_changed | QuickTime-only hdlr fields |
| `Track*:HandlerDescription` | handler_default | muxer default hdlr names only |
| `Track*:LayoutFlags`, `Track*:AudioChannelTypes`, `Track*:AudioChannelBitmap`, `Track*:NumChannelDescriptions` | container_changed\|transcoded | QuickTime `chan` atom fields (names differ between exiftool versions: CI with exiftool 13.25/13.50 reported the last three for an ffmpeg-written MOV with mp2 audio); the channel layout is checked by ffprobe |
| `Track*:PurchaseFileFormat` | container_changed\|transcoded | QuickTime sound-description fourcc |
| `Track*:GraphicsMode`, `Track*:OpColor` | always | `vmhd` rendering hint (copy mode), no user content |
| `Track*:MediaHeaderVersion` | always | `mdhd` version (32/64-bit times), no user content; same INT32_MAX tick rule as the movie/track header version |
| `Track*:MediaLanguageCode` | und_language | only `32767`/empty -> `und`; a real language must match (and ffprobe checks stream languages) |
| `Track*:CompressorID` | transcoded\|retagged | codec fourcc of a re-encoded track, or the planned hev1->hvc1 / avc3->avc1 retag |
| `Track*:CompressorName`, `Track*:BitDepth` | transcoded | encoder name / sample depth of a re-encoded track (pix_fmt checked by ffprobe) |
| `Track*:AudioFormat`, `Track*:AudioBitsPerSample` | transcoded | codec fourcc / sample size of a transcoded audio track |
| `Track*:VideoFieldOrder` | transcoded | `fiel` atom of a re-encoded track; safe only because field order is checked on the stream AND on decoded frames |
| `UserData:SoftwareVersion` | lavf | only when the source value starts with `Lavf` (ffmpeg's own stamp) |
| `XMP-x:XMPToolkit` | always | XMP writer stamp: ExifTool rewrites it with its own version when it re-serializes the packet; holds no user content |
| `System:FileCreateDate` | linux_only | birth time cannot be set on Linux (reported) |
| `Composite:ImageSize`, `Composite:Megapixels`, `Track*:ImageWidth/Height`, `Track*:SourceImageWidth/Height` | padded | planned 1 px padding to an even size (stream parity checks the exact size) |

Output-only tags (`Keys:Encoder`, `Keys:CreationTime`, `Keys:Location`, `UserData:Encoder`...) are logged in the
journal (`tags_added`), never a failure: they add information and lose none. A differing `XMP-x:XMPToolkit` writer
stamp is also logged as information in the journal (`tags_allowed`: a list of `{"tag", "old", "new"}` entries,
old ExifTool version -> installed ExifTool version); path/layout statistics are not logged to avoid noise.

## Bitmap subtitles (`--extract-bitmap-subs`, rule V3 waived)

MP4 cannot hold DVD/PGS/DVB bitmap subtitles. With the flag, scan plans one Matroska sidecar per language,
`<stem>.<lang>.mks` next to the MP4 (`und` when untagged; several tracks of one language share the file, in source
order). A planned sidecar name that already exists is V5. At apply time the tracks are copied with
`ffmpeg -copyts -map 0:<i> -c copy -default_mode passthrough` and explicit dispositions, then verified per track:
codec, language, title, default/forced, packet count, packet sizes and timestamps (Matroska stores milliseconds, so a
timestamp may move by < 1 ms). The sidecar gets the original's mtime, is placed with never-overwrite semantics before
the original is moved, is journaled with its SHA-256 (`subtitle_sidecars`) and is removed by `undo.py` under the same
SHA rule as the MP4. `xsub` has no Matroska codec id and stays V3.

## Playability gate (macOS)

`scripts/apple_playable.swift` (each skill carries its own copy) asks AVFoundation about the temp file. PASS
needs exit 0, valid JSON, `isPlayable` true, no error and every video/audio track playable; anything else rejects
the item (original untouched). On Linux or without `swift` the journal says `skipped (<reason>)`, never PASS.

## Known limits

`Keys:CreationTime` and `Keys:Encoder` are added by ffmpeg (logged, allowed). On Linux the birth time is not
restored. Interlaced sources are never re-encoded to HEVC (rule V6): libx265 through ffmpeg writes progressive
frames. A remuxed `hvc1` stream keeps whatever parameter sets the source carried in-band (an `hev1` source may
repeat VPS/SPS/PPS in the samples, which `hvc1` discourages); ffmpeg does not strip them, and on macOS the
AVFoundation gate is the backstop.
