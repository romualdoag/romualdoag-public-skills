# Image playbooks

## JPEG

Symptoms: lower part grey/green, "file is damaged", thumbnail OK but full image not.

- `TRUNCATED` (no `FFD9` end marker): the bottom of the picture is missing.
  Re-encode what decodes - the missing area becomes grey:
  ```bash
  ffmpeg -nostdin -err_detect ignore_err -noautorotate -i IN.jpg -frames:v 1 -update 1 -q:v 2 OUT.jpg
  ```
  `-noautorotate` keeps the stored pixels in the original orientation (see
  "Copy metadata back" below). Often the camera embedded a full-size or large
  preview in the EXIF block. Extract it - it may be complete even when the
  main image is not:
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

Copy metadata back (keep `-noautorotate` in the re-encode so the stored pixels
are still in the original orientation, then copying `Orientation` is safe):
```bash
exiftool -tagsFromFile IN.jpg -all:all -o OUT_meta.jpg OUT.jpg
```
Without `-noautorotate`, ffmpeg applies the EXIF rotation to the pixels and
then `-tagsFromFile ... -all:all` copies `Orientation` again - viewers rotate
the picture a second time. In that case exclude the tag:
```bash
exiftool -tagsFromFile IN.jpg -all:all --Orientation -o OUT_meta.jpg OUT.jpg
```

## Trailing data after EOI

Symptom: `diagnose.py` reports `OK` with `finding: trailing padding after EOI:
N bytes` - a complete JPEG followed by zero/fill padding (common in phone and
cloud-photo exports). The image data is complete; only the tail is padding.
Cut the file right after the last `FFD9` (lossless, no re-encode):
```bash
python3 -I -c '
import sys
src, dst = sys.argv[1], sys.argv[2]
data = open(src, "rb").read()
i = data.rfind(b"\xff\xd9")
if i < 0:
    raise SystemExit("no EOI marker")
open(dst, "wb").write(data[:i + 2])
' IN.jpg OUT_trimmed.jpg
```
(or `head -c N IN.jpg > OUT_trimmed.jpg`, where `N` is the last EOI offset
plus 2). Verify - decoded pixels and metadata must be identical and the file
smaller:
```bash
python3 -I scripts/diagnose.py OUT_trimmed.jpg --full      # VERDICT: OK
ffmpeg -nostdin -v error -i IN.jpg -f md5 -                # decoded-pixel MD5
ffmpeg -nostdin -v error -i OUT_trimmed.jpg -f md5 -
exiftool -a -G1 -s -x System:all IN.jpg > IN.exif.txt
exiftool -a -G1 -s -x System:all OUT_trimmed.jpg > OUT.exif.txt
diff IN.exif.txt OUT.exif.txt                              # no output = equal
```
Re-encode is only for files that really lost image data (no EOI / decode
errors); never re-encode a complete JPEG just to remove trailing padding.
`scripts/repair_batch.py` trims such padding losslessly (`trim_jpeg`) and
re-encodes cut JPEGs with `-noautorotate` ([batch.md](batch.md)).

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
