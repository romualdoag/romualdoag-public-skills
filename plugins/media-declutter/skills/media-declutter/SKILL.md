---
name: media-declutter
description: Read-only scan that lists low-value photo/video candidates (screenshots, screen recordings, and future chat/card/ad/forwarded-video classes) from metadata, with optional opt-in local OCR (category ids only, no text stored) and opt-in pixel screenshot probe adding review-only rows. Never moves, quarantines or deletes anything; nothing is preselected. Live Photo units are never analysed or listed (fail-closed), HEIC not part of a Live Photo is metadata only, and reports share counts only. Use to screen a library before any cleanup.
license: MIT
compatibility: Any agent that can run shell commands. Requires python3 (3.9+) and exiftool; ffmpeg is optional (needed only for the opt-in pixel probe) and local Tesseract OCR is optional (opt-in). macOS, Linux and native Windows with `py -I`.
metadata:
  author: romualdoag
  version: "2.0.9"
  repository: https://github.com/romualdoag/romualdoag-public-skills
---

# Media declutter (read-only scan)

Find low-value content worth reviewing - screenshots, screen recordings and,
in later tiers, chats, cards/memes, ads and forwarded videos - **without**
moving, quarantining or deleting anything. The default scan is metadata-only:
it reads metadata and sidecars, never decodes pixels and never uses ffmpeg.
Opt-in, off by default: local OCR (`--ocr`) and a pixel probe (`--pixels`).
Every row is a candidate; nothing is preselected and thresholds are uncalibrated.

## Golden rules

1. **Scans are read-only.** The scanner writes only to the plan folder, which
   must be outside every scanned root. Apply/quarantine is a later card.
2. **Live Photos are never analysed or listed.** Neither the still nor its
   paired video: no metadata, no OCR, no pixels, absent from every output.
   When in doubt whether a unit is a Live Photo, skip it (fail-closed).
3. **HEIC/HEIF that is not part of a Live Photo:** metadata signals only;
   never OCR'd or pixel-probed.
4. **Keep vetoes win:** camera make/model or exposure data, GPS, favorites.
   A people tag is not a clean veto. Missing EXIF, missing camera make,
   missing capture date, WhatsApp origin, short duration and low resolution
   are never signals on their own.
5. **Useful screenshots default to review/keep** (bookings, receipts,
   statements, a screenshot of an old photo, a video call).
6. **Media-sensitive wins:** units flagged by media-sensitive (`_sensivel/`,
   `.nsfw.` marker) never appear in declutter galleries.
7. **Cloud placeholders are never read** (`ml.is_placeholder` before any
   read); a placeholder, fresh or unreadable member holds back its whole unit.
8. **Privacy:** `summary.txt` and `report.html` carry counts only, no paths or
   names; never paste `plan.json`/`review.csv` paths into public reports.
9. **Opt-in passes never install, download or use the network.** OCR text stays in memory; only category ids and numeric features are persisted.

## Workflow

Run commands from this skill's folder (the one containing `scripts/`). On
macOS/Linux use `python3 -I ...`; on native Windows PowerShell use `py -I ...` with `\` separators.

### 0. Prerequisites
```bash
bash scripts/check_prereqs.sh --json
```
Show what is ok or missing and the install plan; ask before installing
anything (`bash scripts/check_prereqs.sh --install --yes`). Installing
Tesseract or downloading language data (`por`/`eng` tessdata_fast) is
optional for OCR and needs the owner's explicit consent first; `--pixels`
needs ffmpeg only if the owner enables it.

### 1. Ask the user
- Which library folders to scan and where to write the plan folder (keep it outside the library).
- Whether to reuse a media-organize journal for original names/dates (`--organize-journal`) and whether to include Takeout trash (default: no).
- Whether to enable opt-in local OCR (`--ocr`), opt-in pixel screenshot detection (`--pixels`), both, or neither. Confirm the owner agrees before installing/downloading any OCR tool or language data; keep the default metadata-only scan when unsure.

### 2. Scan (read-only)
```bash
python3 -I scripts/declutter_scan.py ROOT [ROOT ...] --out PLAN_DIR \
    [--min-age MIN] [--cache FILE] [--ocr] [--pixels] \
    [--organize-journal JOURNAL.jsonl ...] [--include-takeout-trash] \
    [--eval-inventory PRIVATE_INVENTORY.csv]
```
Defaults: `--min-age 10`, shared cache in the user cache dir (`--cache ""`
disables it), `--organize-journal` journal/mapping/plan folder, and
`--eval-inventory` PRIVATE local CSV outside the library (off by default;
never share it); `--ocr` and `--pixels` are off. If an opt-in tool is missing
(no Tesseract/tessdata, no ffmpeg), the scan prints one warning, exits 0 and
writes output identical to the flag being off. Engine decision and limits:
[references/ocr-engines.md](references/ocr-engines.md).

### 3. Review
Read `summary.txt` (counts only), then `report.html` (counts only) and
`review.csv` (`path,class,subclass,reasons,origin,capture_date,size_bytes`).
Labels are `keep`/`junk` through the shared review UI (`review_ui.py`,
`declutter` profile). Show counts and classes; never publish paths or names.

Outputs in `PLAN_DIR`:
- `plan.json` - candidates (one row per capture unit), counts, options and
  the extra exiftool tags used; opt-in rows may carry `ocr_class` (category
  id only) and numeric `features` (text-area ratio / pixel features).
- `review.csv` - candidate rows; no `label` column, nothing preselected.
- `report.html`, `summary.txt` - counts only, safe to share.

Nothing moves or is deleted. Quarantine to `_declutter/` and explicit delete
are separate later cards and always require the owner's review first.

### 4. Optional calibration and bakeoff (owner, local)

`python3 -I scripts/declutter_eval.py` evaluates owner labels
([references/eval.md](references/eval.md)); `python3 -I scripts/declutter_bakeoff.py --list` is
opt-in (ask before downloads; no-go; [references/model-bakeoff.md](references/model-bakeoff.md)).

## Classification (uncalibrated)

- `keep`: keep veto or no positive signal (not listed).
- `review`: screen recordings (`screen_recording_name:*`), marked screenshots with a useful-name hint (`useful_name_hint:*`), OCR `keep_suggested`, `review` (both chat and useful terms) and `screenshot_other`, and pixel screenshot rows (`pixel_screenshot*`, review-only).
- `junk-candidate`: screenshot marker `UserComment` containing `Screenshot` (EXIF or XMP), subclass `screenshot`; only OCR chat shape (`ocr_chat`, several `HH:MM` lines or presence/typing strings) moves a marked screenshot to subclass `chat` unless a useful-name hint keeps it `review`; pixel-only rows stay `review`, and a per-file OCR failure demotes a marked candidate to `review` (`ocr_failed`).
- `reasons` is a `;`-separated list of stable tokens on every row.

See [references/taxonomy.md](references/taxonomy.md) for classes, vetoes and
subclasses, [references/thresholds.md](references/thresholds.md) for
uncalibrated OCR/pixel thresholds and synthetic smoke numbers (real
calibration is a separate card), and
[references/ocr-engines.md](references/ocr-engines.md) for the engine choice.

## Exit codes

Every CLI in this skill exits with one of these codes. The set is validated
by the repo consistency check against the code, so a stale code set is caught
(meanings stay prose).

| Code | Meaning | Read next |
|---|---|---|
| 0 | ok: scan wrote the plan, review list and counts-only reports | summary.txt (counts only), then report.html and plan.json |
| 1 | refused or error: a Photos library, a scan root inside the output folder, a missing root or a missing exiftool | the printed reason, then plan.json |
| 2 | usage error: bad flags or an unreadable journal path | the command help text |
