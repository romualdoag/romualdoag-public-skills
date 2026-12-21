# Image playbooks

## JPEG

Symptoms: lower part grey/green, "file is damaged", thumbnail OK but full image not.

- `TRUNCATED` (no `FFD9` end marker): the bottom of the picture is missing.
  Re-encode what decodes - the missing area becomes grey:
  ```bash
  ffmpeg -nostdin -err_detect ignore_err -i IN.jpg -frames:v 1 -update 1 -q:v 2 OUT.jpg
  ```
  Often the camera embedded a full-size or large preview in the EXIF block.
  Extract it - it may be complete even when the main image is not:
  ```bash
  exiftool -b -PreviewImage IN.jpg > OUT_preview.jpg
  exiftool -b -JpgFromRaw  IN.jpg > OUT_fromraw.jpg   # some cameras
  exiftool -b -ThumbnailImage IN.jpg > OUT_thumb.jpg
  ```
  (delete an empty output file if the tag does not exist)
- `DECODE_ERRORS`: same ffmpeg command; colour shifts after the damaged
  point usually cannot be fully undone. The first decoder lines are stored in
  `decode_lines`.
- `[mjpeg @ ...] overread N` with exit 0 and SOI (`FFD8`) at the start plus EOI
  (`FFD9`) at the end is informational, not damage (phone JPEGs with embedded
  extra images): the verdict stays `OK` and the line is kept in `decode_lines` /
  `decode_warnings`.
- `jpeginfo -c FILE` is a good second opinion. **Never** use `jpeginfo -d`
  (deletes files).

Copy metadata back: `exiftool -tagsFromFile IN.jpg -all:all -o OUT_meta.jpg OUT.jpg`.

## PNG

- `BAD_HEADER` with "PNG chunk CRC mismatch": recompute checksums (writes a new file):
  ```bash
  python3 -I scripts/png_fix_crc.py IN.png OUT.png
  python3 -I scripts/diagnose.py OUT.png
  ```
  If it now decodes with errors, the chunk data itself is damaged - re-encode
  what decodes: `ffmpeg -nostdin -err_detect ignore_err -i OUT.png -frames:v 1 -update 1 OUT2.png`.
- `TRUNCATED`: the same re-encode recovers the top rows.

## HEIC / HEIF (iPhone)

Diagnose reports `OK` or `DECODE_ERRORS` for these ISO-BMFF stills (never
`MISSING_INDEX` and no extension-mismatch/`untrunc` advice). An alphamerge
"Input frame sizes do not match" failure (auxiliary alpha layer differs by a
pixel) is a probe artifact: `diagnose.py` retries the still with `-map 0:v:0`
and keeps the lines as informational. Usually `OK` but unsupported on
Windows/Android/web. Convert:
```bash
sips -s format jpeg IN.heic --out OUT.jpg           # macOS built-in
# or: ffmpeg -nostdin -i IN.heic -frames:v 1 OUT.jpg           (recent ffmpeg)
```

## RAW (CR2/NEF/ARW/DNG...)

If the RAW does not open, extract the embedded JPEG preview:
`exiftool -b -JpgFromRaw IN.CR2 > OUT.jpg` (or `-PreviewImage`).

## Wrong extension

`finding: extension .jpg does not match content (png)` -> copy the file with
the right extension. Very common with WhatsApp/Telegram exports and web downloads.
