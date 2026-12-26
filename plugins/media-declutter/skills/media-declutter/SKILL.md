---
name: media-declutter
description: Read-only scan that lists low-value photo/video candidates (screenshots, screen recordings, future chat/card/ad/forwarded-video classes) from metadata, with optional opt-in local OCR (category ids only, no text stored), opt-in pixel screenshot probe adding review-only rows, and opt-in local video structure/OCR signals (review rows only, two independent families); plus grouped review, quarantine to _declutter/ with undo, explicit token-gated delete and opt-in local keep/junk re-ranking (ordering only). Nothing is preselected; Live Photos are never analysed or listed (fail-closed); media-sensitive units are excluded; HEIC not part of a Live Photo is metadata only; reports carry counts only.
license: MIT
compatibility: Any agent that can run shell commands. Requires python3 (3.9+) and exiftool; ffmpeg is optional (needed only for the opt-in video/pixel probes) and local Tesseract OCR is optional (opt-in). macOS, Linux and native Windows with `py -I`.
metadata:
  author: romualdoag
  version: "2.0.15"
  repository: https://github.com/romualdoag/romualdoag-public-skills
---

# Media declutter (scan, review, apply, undo)

Find low-value content worth reviewing - screenshots, screen recordings and,
in later tiers, chats, cards/memes, ads and forwarded/motivational/ad/meme
video candidates - **without** touching media until owner review. Default scan
is metadata-only (no pixels, no ffmpeg); local OCR (`--ocr`), pixel probe
(`--pixels`), video pass (`--video`: one local ffmpeg pass per video
candidate, optional local OCR on unresolved clips) and `--learn-model`
(reorder rows from local keep/junk labels) are opt-in and off. Every row is a
candidate; nothing is preselected, thresholds uncalibrated.

## Golden rules

1. **Scan is read-only:** it writes only to the plan folder, outside every scanned root. Only `apply.py` moves/deletes, and only owner-approved (`junk`) rows after explicit review.
2. **Live Photos are never analysed or listed** (neither still nor paired video, no metadata/OCR/pixels); when in doubt, skip the whole unit (fail-closed).
3. **HEIC/HEIF not part of a Live Photo:** metadata only; never OCR'd or pixel-probed.
4. **Keep vetoes win:** camera make/model or exposure, GPS, favorites. A people tag is not a veto. Missing EXIF/make/date, WhatsApp origin, short duration and low resolution are never signals on their own.
5. **Useful screenshots default to review/keep** (bookings, receipts, statements, an old photo, a video call).
6. **Media-sensitive wins:** `_sensivel/` and `.nsfw.` units never appear in galleries; Live Photo exclusion runs first.
7. **Cloud placeholders are never read** (`ml.is_placeholder` before any read); a placeholder, fresh or unreadable member holds back its whole capture unit.
8. **Whole capture unit:** media members + sidecars + Takeout JSON move/skip together; stale or changed units are refused whole; never overwrite.
9. **Quarantine is the default** (`_declutter/`, SHA-256 journal, undo byte-identical). Delete is never preselected: explicit action, full list, token bound to the SHA-256s, whole units only, never units with extra sidecar metadata or hard-link/alias files; undo reports deleted files as deleted at the user's request, not restorable.
10. **Privacy:** `summary.txt` and `report.html` carry counts only; never paste `plan.json`/`review.csv` paths into public reports.
11. **Opt-in passes never install, download or use the network.** OCR text stays in memory; only category ids, boolean video flags and numeric features are persisted.

## Workflow

Run commands from this skill's folder (the one containing `scripts/`). On macOS/Linux use `python3 -I ...`; on native Windows PowerShell use `py -I ...` with `\` separators.

### 0. Prerequisites
```bash
bash scripts/check_prereqs.sh --json
```
Show what is ok or missing and the install plan; ask before installing anything (`bash scripts/check_prereqs.sh --install --yes`). Installing Tesseract or downloading language data (`por`/`eng` tessdata_fast) is optional for OCR and needs the owner's explicit consent first; `--pixels`/`--video` need ffmpeg only if the owner enables them.

### 1. Ask the user
- Library folders to scan and where to write the plan folder (outside them).
- Whether an organize journal should recover original names/dates (`--organize-journal`); whether Takeout trash is included (default: skip).
- Whether to enable opt-in local OCR (`--ocr`), opt-in pixel screenshot detection (`--pixels`), video pass (`--video`, local ffmpeg, optional OCR) and/or a local learn model (`--learn-model`); all default off. Confirm consent before installing/downloading any OCR tool or language data; keep metadata-only when unsure.

### 2. Scan (read-only)
```bash
python3 -I scripts/declutter_scan.py ROOT [ROOT ...] --out PLAN_DIR \
    [--min-age MIN] [--cache FILE] [--ocr] [--pixels] [--video] [--learn-model MODEL.json] \
    [--organize-journal JOURNAL.jsonl ...] [--include-takeout-trash] \
    [--eval-inventory PRIVATE_INVENTORY.csv]
```
Defaults: `--min-age 10`, shared cache in the user cache dir (`--cache ""` disables it); `--organize-journal` accepts a media-organize `journal.jsonl`, `mapping.csv` or plan folder, repeatable, and `--eval-inventory` PRIVATE local CSV outside the library (off by default; never share it); `--ocr`, `--pixels`, `--video` and `--learn-model` are off. If an opt-in tool is missing (no Tesseract/tessdata, no ffmpeg), the scan prints one warning, exits 0 and writes output identical to the flag being off. Engine decision and limits: [references/ocr-engines.md](references/ocr-engines.md); video signals: [references/video.md](references/video.md).

Outputs in `PLAN_DIR`:
- `plan.json` - candidates (one row per capture unit), counts, options and the extra exiftool tags used; opt-in rows may carry `ocr_class` (category id only), boolean video flags and numeric `features` (text-area ratio / pixel features).
- `review.csv` - candidate rows (`path,class,subclass,reasons,origin,capture_date,size_bytes`); no `label` column, nothing preselected.
- `report.html`, `summary.txt` - counts only, safe to share.

### 3. Review (grouped)
Read `summary.txt`, `report.html` and `review.csv`. Open the shared review UI (`review_ui.py`, `declutter` profile):
```bash
python3 -I scripts/review_ui.py PLAN_DIR/review.csv --out labels.csv
```
Groups combine class, origin and month/day burst (`class|origin|YYYY-MM-DD`); a batch vote labels only that group and resume skips already-labelled rows. Labels are `keep`/`junk`; show counts and classes, never publish paths/names.

### 4. Apply (quarantine default, only approved junk)
```bash
python3 -I scripts/apply.py PLAN_DIR/plan.json --only labels.csv \
    [--quarantine DIR] [--reference DIR ...] [--journal FILE] [--dry-run|--apply] \
    [--confirm TOKEN]
```
Only `junk` rows move; `keep` rows and runs without `--only` move nothing. Whole units go to `<root>/_declutter/<rel>`; the dry-run prints the list and a token, `--apply --confirm TOKEN` is required, stale/changed units are refused. Restore byte-identical: `python3 -I scripts/undo.py PLAN_DIR/journal.jsonl [--dry-run]`.

### 5. Delete (explicit option, never preselected)
`--action delete` prints the full permanent-deletion list and a token bound to every file's SHA-256; `--apply --confirm TOKEN` deletes whole units only. Refused: units with extra sidecar metadata, hard-link/alias files, links, placeholders, `_sensivel/`/`.nsfw.` units. `undo.py` reports deleted files as deleted at the user's request, cannot be restored.

### 6. Optional calibration, learning and bakeoff (owner, local)

`python3 -I scripts/declutter_eval.py` evaluates owner labels ([references/eval.md](references/eval.md)); `python3 -I scripts/declutter_bakeoff.py --list` is opt-in (ask before downloads; no-go; [references/model-bakeoff.md](references/model-bakeoff.md)); `python3 -I scripts/declutter_learn.py` trains, re-ranks and evaluates from local keep/junk labels (ordering only; [references/learn.md](references/learn.md)).

## Classification (uncalibrated)

- `keep`: keep veto or no positive signal (not listed).
- `review`: screen recordings (`screen_recording_name:*`), marked screenshots with a useful-name hint (`useful_name_hint:*`), OCR `keep_suggested`, `review` (both chat and useful terms) and `screenshot_other`, pixel screenshot rows (`pixel_screenshot*`, review-only), and opt-in `--video` forwarded-video rows (at least two independent families; `video_likely` needs a strong cue; never `junk-candidate`; missing OCR/speech only removes signals).
- `junk-candidate`: screenshot marker `UserComment` containing `Screenshot` (EXIF or XMP), subclass `screenshot`; only OCR chat shape (`ocr_chat`, several `HH:MM` lines or presence/typing strings) moves a marked screenshot to subclass `chat` unless a useful-name hint keeps it `review`; pixel-only rows stay `review`, and a per-file OCR failure demotes a marked candidate to `review` (`ocr_failed`).
- `reasons` is a `;`-separated list of stable tokens on every row.

See [references/taxonomy.md](references/taxonomy.md) for classes, vetoes and subclasses, [references/thresholds.md](references/thresholds.md) for uncalibrated OCR/pixel thresholds and synthetic smoke numbers (real calibration is a separate card), and [references/ocr-engines.md](references/ocr-engines.md) for the engine choice.

## Exit codes

Every CLI exits with one of these codes; the repo consistency check validates the set against the code (meanings stay prose).

| Code | Meaning | Read next |
|---|---|---|
| 0 | ok: plan/review written, labels saved or apply/undo completed | summary.txt (counts only), report.html and plan.json |
| 1 | refused or error: bad plan, Photos library, forbidden path, missing exiftool or wrong token | the printed reason, then plan.json |
| 2 | usage error: bad flags or an unreadable journal/labels path | the command help text |
| 3 | partial refusal: some selected unit(s) refused, others applied or listed | plan.json and the printed REFUSED lines |
