# Taxonomy, keep vetoes and safety contract (operator summary)

Full contract: the plugin's specification at the repository root (outside this
skill folder). This file is the short operator view bundled with the skill.

## Classes

| Class | Meaning | Listed? |
|---|---|---|
| `keep` | Keep veto or no low-value signal. | no (count only) |
| `review` | Possible low-value content that may be useful; never junk by itself. | yes |
| `junk-candidate` | Positive low-value evidence; still only a candidate for the owner. | yes |

Subclasses: `chat`, `screenshot`, `card/meme`, `ad`, `forwarded video`,
`screen recording`. Metadata emits `screenshot` (marker) and
`screen_recording` (shared filename tokens). With opt-in `--ocr`, `chat`
keywords/shape emit `junk-candidate`/`chat` only for a marker-based screenshot
(unless a useful-name hint keeps it `review`); pixel-only rows stay `review`,
and `keep_suggested`/`review`/`screenshot_other` become `review`. A per-file
OCR failure demotes a marked `junk-candidate` to `review` (`ocr_failed`).
With opt-in `--pixels`, unmarked screenshot-like frames add `review` rows
(reason `pixel_screenshot*`), never `junk-candidate` by themselves. HEIC/HEIF
not part of a Live Photo and Live Photo units are never pixel-probed or
OCR'd.

## Keep vetoes (override candidates, never listed)

- camera make/model (`Make`/`Model`);
- exposure data (`ExposureTime`/`FNumber`);
- GPS (EXIF/XMP or Takeout `geoData`);
- favorites (Takeout `favorited` or XMP `Rating >= 4`).

A people tag is **not** a keep veto.

## Forbidden lone signals

Missing EXIF, missing camera make, missing capture date, WhatsApp origin
(`Software=WhatsApp`, `-WAnnnn` name/title), short duration and low
resolution never classify a row alone. WhatsApp is stored as `origin` for
grouping only.

## Useful screenshots

Bookings, receipts, statements, screenshots of old photos and video calls
default to `review`/`keep`. A useful-name hint downgrades a marked screenshot
to `review`; opt-in OCR splits receipts/bookings/travel (`keep_suggested`) and
ambiguous text (`review`) from chats, and no match becomes `screenshot_other`,
not junk. Live Photo units and HEIC/HEIF files not part of a Live Photo are
never pixel-probed or OCR'd; only category ids and numeric features are
persisted, never OCR text.

## Safety

- Scan is read-only, writes only to the plan folder outside the roots.
- Whole capture units move/skip together; placeholders are never read.
- Live Photo units are never analysed or listed (fail-closed; when in doubt
  skip): shared `ContentIdentifier`/`MediaGroupUUID`, same-folder same-stem
  still+video, or a probable motion part.
- HEIC/HEIF not part of a Live Photo: metadata only, no pixels in v1.
- Media-sensitive flags win: `_sensivel/` and `.nsfw.` units are excluded.
- Thresholds are uncalibrated; counts-only `summary.txt`/`report.html` carry
  no paths or names.
