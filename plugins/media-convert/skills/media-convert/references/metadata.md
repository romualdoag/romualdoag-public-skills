# Metadata handling in apply.py (SPEC section 4)

Order per item: ffmpeg writes a temp MP4 in the target folder (`-map_metadata 0 -map_chapters 0`,
`-movflags +faststart+use_metadata_tags`, `-noautorotate`), then
`exiftool -tagsFromFile SRC -XMP:all -Keys:all -UserData:all -ItemList:all --Keys:MajorBrand
--Keys:MinorVersion --Keys:CompatibleBrands -FileModifyDate [-FileCreateDate on macOS]`, then the file
mode, mtime/atime (`os.utime`) and macOS birth time (`SetFile -d`, second precision) are restored.
A lossy 3GPP `loci` atom created by ffmpeg is removed when the source had none.

Parity gate (`parity.py`): every source tag (exiftool `-j -G1 -a -n`) must exist with an equal value in the
output unless a row of `parity-allowlist.tsv` allows it (pattern, condition, reason). Track groups are matched by
(handler type, index), not by TrackN. Stream checks (ffprobe): counts per type, size (+1 px if padded), SAR,
rotation, colour, field order, pix_fmt, audio channels/layout/rate/language/title, default/forced (a muxer may mark
a first track default, never lose one), chapters (+-1 ms, titles), every source format tag.

Sources outside the QuickTime family (AVI, MKV, MPEG): exiftool tags of the old container (RIFF, Matroska, MPEG,
File:*...) cannot exist in an MP4, so by name only the user-metadata groups (Keys, UserData, ItemList, XMP, EXIF,
GPS, IPTC, ICC, MakerNotes, Composite GPS/Rotation, file dates and permissions) are compared; their content tags
are carried and verified as ffprobe format tags.

Known limits: `Keys:CreationTime` and `Keys:Encoder` are added by ffmpeg (logged, allowed). On Linux the birth
time is not restored. Bitmap-subtitle sidecar extraction (`--extract-bitmap-subs`) is not implemented: such items
are refused at apply time. Interlaced HEVC re-encodes are not marked interlaced and will fail the field-order check.
