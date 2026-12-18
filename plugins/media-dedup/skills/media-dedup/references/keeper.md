# Keeper rule

In every `exact` / `same` group exactly one file is kept; the others are quarantined (never
deleted). The choice does not depend on scan order, path length or "first found": members are
sorted by the tuple below and the first one wins. Each loser records the first criterion it
lost on (the `reason` in `plan.json`, `report.csv` and `report.html`). Output is deterministic:
same library, same result.

Order (the first difference decides; later steps only break ties):

| # | Criterion | Better | Reason text shown |
|---|---|---|---|
| 1 | Under a `--reference` folder | yes | "not under a --reference folder" |
| 2 | Pixels (width x height) | more | "fewer pixels A < B" |
| 3 | Bit depth | higher | "lower bit depth" |
| 4 | Camera original (not re-encoded by a service/tool: Google, WhatsApp, Telegram, ffmpeg/Lavf, HandBrake, YouTube in the encoder tags) | original | "re-encoded by a service/tool (not the camera original)" |
| 5 | Capture date present (embedded EXIF or a parseable sidecar timestamp) | present | "no capture date (the other copy is dated)" |
| 6 | Codec class, from the real file type (exiftool `FileType`), not the extension | higher | "lower codec class" |
| 7 | Upright EXIF orientation (no non-upright Orientation/Rotation tag) | upright | "EXIF-rotated copy (orientation/rotation tag; upright copy kept)" |
| 8 | Bitrate (video) or file size (image) - **only when all members share one codec** | higher | "lower bitrate" / "smaller file" |
| 9 | Live Photo pair present | yes | "no Live Photo pair" |
| 10 | Metadata richness (embedded date, GPS, camera make, ... + sidecar contents) | richer | "less metadata N < M" |
| 11 | Capture date | older (embedded date, else the earliest parseable sidecar timestamp; a missing date loses) | "later or missing capture date" |
| 12 | Clean file name (no Takeout/Drive `(N)` duplicate counter) | clean | "duplicate-counter suffix in the file name (Takeout/Drive copy)" |
| 13 | Path, lexicographic | first | "path sorts later (final tie-break)" |

Step 7 exists because a re-encoded JPEG of the same pixels can come out slightly larger or
smaller depending on the encoder build: an EXIF-rotated copy must not beat its upright
equivalent on the size proxy alone. When the older order already favoured the same winner
(e.g. the upright copy is also the larger file), the loser's reason keeps the historical
criterion text ("smaller file ..."), so existing POSIX plans stay byte-identical.

Codec class: PNG / TIFF / RAW (DNG, CR2, CR3, NEF, ARW, ...) = 3; HEIC / HEIF / JPEG = 2;
other images = 1. The image format is the real file type (exiftool `FileType`, i.e. the
file's magic), never the extension: a JPEG renamed to `.png` is still class 2 and never
outranks a real `.jpg` on codec grounds. Video: ProRes / FFV1 / other lossless = 3; HEVC
or H.264 that was not transcoded = 2; anything else, or transcoded = 1.

Sidecar contents count at step 9, on top of the embedded score (capture date, GPS,
camera make, model, lens). Each sidecar file adds presence (+1: the copy carries curation
someone kept), plus:

| Sidecar | +1 | +1 | +2 |
|---|---|---|---|
| Takeout `.json` | capture timestamp (`photoTakenTime`) | non-zero `geoData` (or `geoDataExif` when `geoData` is zeroed; either axis alone counts, only `0, 0` is unknown) | non-empty people/face tags (`people`, `faceRegions`, ...) |
| `.xmp` / `.aae` | parseable capture-date value (`CreateDate`, `DateCreated`, `DateTimeOriginal`; empty tags and `0000:00:00` do not count) | GPS tags with a numeric value | non-empty person/face-region tags (`PersonDisplayName`, non-empty `RegionList`, ...; prose or tool names do not count) |

So for byte-identical copies (same embedded metadata by construction) the copy with the
richest sidecar wins: dates, places and people/face tags decide instead of path order.
Unreadable or huge (> 256 KiB) sidecars only count presence; they never break the scan.

Source preference at step 11 is deliberately narrow and stable: a stem ending in a
Takeout/Drive duplicate counter (`IMG_1(1).jpg`) sorts after the clean name
(`IMG_1.jpg`), so the original name wins over a bulk re-saved duplicate. A trailing
`(YYYY)` year is part of the name, not a counter: `Photo (2023).jpg` beats its copy
`Photo (2023)(1).jpg`. Everything else falls through to the lexicographic path
(step 12), which is deterministic but carries no quality meaning.

A file under a reference folder always stays where it is, even when it is not the ranked
keeper: it is shown as "reference folder - never moved".

Curation the keeper lacks is never lost silently: the plan lists it under `metadata
hints` (GPS, capture date - embedded or from a sidecar - and people/face tags from a
loser's sidecar). Merging those values into the keeper is opt-in (see D07); here they
are only reported.

## Examples

1. **Original vs WhatsApp copy.** A 4032x3024 camera JPEG vs a 1600x1200 copy: the copy loses
   at step 2 ("fewer pixels 1600x1200 < 4032x3024").
2. **Same pixels, one re-encoded by a service.** Two 1920x1080 videos, one tagged by a
   transcoder: it loses at step 4.
3. **Dated copy vs bigger dateless copy.** A dated JPEG (smaller, lower codec class) vs a
   dateless PNG of the same picture: the PNG loses at step 5 ("no capture date (the other
   copy is dated)") - file size and codec class no longer let a bulk re-save win.
4. **HEIC vs JPEG, same pixels.** Both class 2 but different codecs, so step 7 is skipped (a
   JPEG's size is not comparable with a HEIC's); Live Photo (8), metadata (9), older
   capture date (10), then clean name (11) and path (12) decide.
5. **Two H.264 camera originals, same pixels.** One codec in the whole group, so the higher
   bitrate wins at step 7.
6. **Exact copies** in two folders: everything embedded ties, so the richest sidecar wins
   (step 9) - e.g. the copy whose Takeout JSON has people/face tags. Then the clean name
   (11) and the path (12) decide. Harmless either way, the bytes are identical.
7. **Mislabelled extension.** A JPEG renamed to `.png` vs the real `.jpg`: both report
   `FileType` JPEG, so step 6 ties and the extension lie changes nothing.
8. **Reference.** The import folder holds a 4032x3024 original and the reference library a
   2048x1536 copy: the reference file stays and the larger original is quarantined. If the
   user prefers the larger file, do not pass that folder as `--reference`.
9. **WhatsApp name vs Takeout-renamed copy (O19 #100).** Same-byte copies where one kept
   its `IMG-*-WA*.jpg` name and the other was Takeout-renamed to `<date>(N).jpg`: the
   bytes (and step 4) tie, so the `(N)` counter sorts after the clean WA name at step 11
   and the WA-named copy wins - step 11 already resolves this case. The invented `:00`
   capture time itself is still dropped at organize time (see the media-organize
   skill's date-sources reference); keeper only picks which copy survives.

## Limits

- Step 7 is group-level on purpose: a pairwise bitrate rule is not transitive and made the
  keeper depend on order.
- Metadata is not merged into the keeper. When a duplicate has a capture date, GPS or
  people/face tags the keeper lacks, the plan lists it under `metadata hints` for the user
  to handle (opt-in merge is D07).
- "Camera original" relies on encoder tags; a stripped file cannot be told from an original.
- Step 11 only recognises `(N)` counters; other bulk-copy renames still fall through to
  the path tie-break.
