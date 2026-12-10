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
| 5 | Codec class | higher | "lower codec class" |
| 6 | Bitrate (video) or file size (image) - **only when all members share one codec** | higher | "lower bitrate" / "smaller file" |
| 7 | Live Photo pair present | yes | "no Live Photo pair" |
| 8 | Metadata richness (capture date, GPS, camera make, ... + a sidecar) | richer | "less metadata" |
| 9 | Capture date | older (a missing date loses) | "later or missing capture date" |
| 10 | Path, lexicographic | first | "path sorts later (final tie-break)" |

Codec class: PNG / TIFF / RAW (DNG, CR2, CR3, NEF, ARW, ...) = 3; HEIC / HEIF / JPEG = 2;
other images = 1. Video: ProRes / FFV1 / other lossless = 3; HEVC or H.264 that was not
transcoded = 2; anything else, or transcoded = 1.

A file under a reference folder always stays where it is, even when it is not the ranked
keeper: it is shown as "reference folder - never moved".

## Examples

1. **Original vs WhatsApp copy.** A 4032x3024 camera JPEG vs a 1600x1200 copy: the copy loses
   at step 2 ("fewer pixels 1600x1200 < 4032x3024").
2. **Same pixels, one re-encoded by a service.** Two 1920x1080 videos, one tagged by a
   transcoder: it loses at step 4.
3. **Lossless vs lossy.** A PNG export and a JPEG with equal pixels: the PNG (class 3) wins at
   step 5.
4. **HEIC vs JPEG, same pixels.** Both class 2 but different codecs, so step 6 is skipped (a
   JPEG's size is not comparable with a HEIC's); metadata (8), older capture date (9), then
   path (10) decide.
5. **Two H.264 camera originals, same pixels.** One codec in the whole group, so the higher
   bitrate wins at step 6.
6. **Exact copies** in two folders: everything ties until metadata/date; usually the path
   decides (step 10). Harmless, the bytes are identical.
7. **Reference.** The import folder holds a 4032x3024 original and the reference library a
   2048x1536 copy: the reference file stays and the larger original is quarantined. If the
   user prefers the larger file, do not pass that folder as `--reference`.

## Limits

- Step 6 is group-level on purpose: a pairwise bitrate rule is not transitive and made the
  keeper depend on order.
- Metadata is not merged into the keeper. When a duplicate has a capture date or GPS the
  keeper lacks, the plan lists it under `metadata hints` for the user to handle.
- "Camera original" relies on encoder tags; a stripped file cannot be told from an original.
