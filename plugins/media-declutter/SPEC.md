# media-declutter - specification (DECLUTTER-SPEC, #633)

Status: v1 spec approved; the standalone read-only scan is implemented in #635,
with opt-in OCR (#637) and opt-in pixel screenshot detection (#639).
Language: English. The user talks to the agent in pt-BR. This file is the
authoritative contract; `skills/media-declutter/references/taxonomy.md` is the
short operator summary.

## 0. Purpose and scope

`media-declutter` finds low-value content in a photo/video library (nonsense
screenshots, chat screenshots, message cards/memes, ads, forwarded videos,
screen recordings) and puts it on a review list. It never decides for the
owner and never moves or deletes anything during a scan.

v1 is **standalone** (`#633` decision 6). A `media-consolidate` stage is a
separate card (`DECLUTTER-CONSOLIDATE`, #642); its position in the pipeline is
still to be confirmed there.

Out of scope for v1: throwaway utility photos (repairs, blurred, accidental)
(#633 decision 5); embedding models (#640); learning from labels (#643);
moving, quarantining or deleting files (#638). Opt-in local OCR (#637) and
opt-in pixel screenshot detection (#639) are implemented as extra passes in
the scan; both default off and keep the metadata-only default unchanged.

## 1. Classes and subclasses

Every output row carries `class` and a non-empty list of `reasons` (stable
machine tokens; a human-readable note is only in `report.html`).

| `class` | Meaning | Action in v1 |
|---|---|---|
| `keep` | Vetoed by a keep signal, or no positive low-value signal. Never listed in review galleries. | none |
| `review` | Possible low-value content that may be useful or needs a human look; never junk by itself. | review list only |
| `junk-candidate` | Positive evidence of low-value content; still a **candidate** for the owner's review. | review list only |

Subclasses: `chat`, `screenshot`, `card/meme`, `ad`, `forwarded video`,
`screen recording`.

Default class per subclass (uncalibrated until DECLUTTER-EVAL #636):

| Subclass | Default class | Detection tier |
|---|---|---|
| `chat` | `junk-candidate` | OCR (#637); metadata v1 sees it as `screenshot` |
| `screenshot` | `junk-candidate` when the screenshot marker is present; `review` when a useful-name hint or no safe verdict exists | metadata `UserComment` marker (#635); OCR (#637) splits useful screenshots |
| `card/meme` | `junk-candidate` | optional models (#640) |
| `ad` | `junk-candidate` | optional models (#640) / video cues (#641) |
| `forwarded video` | `review` | at least two independent signal families (#641) |
| `screen recording` | `review` | filename/container metadata (#635), reused name tokens |

`chat` is never emitted from metadata alone: without OCR a marked screenshot is
`screenshot`, not a guessed chat.

## 2. Keep vetoes

A keep veto runs before any candidate classification and overrides it: a unit
with any veto is `keep` and never appears in `plan.json` rows, `review.csv` or
`report.html` (only aggregate counts).

- **Camera make/model** (`Make` or `Model` present on any member, including
  Android make/model when later requested by the Android-tags card #634).
- **Exposure data** (`ExposureTime` or `FNumber` present).
- **GPS** (latitude/longitude in EXIF/XMP or a Takeout sidecar `geoData`).
- **Favorites** (Takeout `favorited: true`, or an XMP sidecar `Rating >= 4`).

A **people tag is not a keep veto**: it also appears on screenshots and edited
exports. It never contributes to a veto.

## 3. Forbidden lone signals

None of these may produce `review` or `junk-candidate` on its own (they are
never the sole reason; a row needs at least one positive signal from the
taxonomy):

- missing EXIF
- missing camera make
- missing capture date
- WhatsApp origin (`Software=WhatsApp`, `-WAnnnn` filename, Takeout title)
- short duration
- low resolution

WhatsApp origin is stored as row metadata (`origin=whatsapp`) for grouping and
labels only; it is never a junk signal. Missing metadata is not evidence.

## 4. Useful screenshots

Useful screenshots (bookings, receipts, statements, a screenshot of an old
photo, a video call) default to `review`/`keep`, never `junk-candidate`:

- a keep veto wins;
- a useful-name hint in the original/sidecar name (e.g. receipt, comprovante,
  booking, reserva, ingresso, ticket, statement, extrato, fatura, recibo,
  boleto, pagamento, video call/chamada) downgrades a marked screenshot to
  `review`;
- OCR (#637) classifies receipts/bookings/travel text as `keep_suggested` and
  ambiguous text as `review`; no match becomes `screenshot_other`, not junk.
  With useful-name hint plus chat OCR the row stays `review` (never junk).
  The OCR pass is opt-in (`--ocr`), local and in-memory only: only category
  ids (`ocr_*`) and the numeric `text_area_ratio` feature are persisted; no
  recognised text, no OCR cache, no network. Missing engine prints one
  warning, exits 0 and produces output identical to the flag being off. A
  per-file OCR failure demotes a marked `junk-candidate` to `review` with the
  `ocr_failed` reason token. Pixel-only rows never become `junk-candidate`
  through OCR: chat OCR on a pixel-flagged row stays `review` (subclass
  `chat`).

## 5. Safety contract

- **Scans are read-only** and write only to the plan folder, which must be
  outside every scanned root. Nothing is preselected; labels start empty.
- **Whole capture units** (still + paired video + XMP/AAE/Takeout sidecars)
  are grouped and acted on as one unit (shared rules, P2).
- **Cloud placeholders are never read** (P1): `ml.is_placeholder` runs before
  any metadata, sidecar or byte read; the whole unit waits.
- **Live Photo units are never analysed or listed**: neither the still nor the
  paired video, no metadata signals, no pixels, absent from every output. When
  in doubt whether a unit is a Live Photo the scan skips it (fail-closed):
  shared `ContentIdentifier`/`MediaGroupUUID`, a same-stem still+video pair
  (the filename-only index covers the unpruned roots, including skipped
  quarantine folders), or a probable motion part (`<= 4.5 s` video + same-stem
  still) all count as Live.
- **A unit whose metadata row could not be read is skipped (fail-closed)**:
  without the exiftool row the keep vetoes cannot be verified, so the scan
  never classifies it from filename or sidecar alone. Overlapping/nested scan
  roots are de-duplicated so one physical file yields one unit and one row.
- **HEIC/HEIF that is not part of a Live Photo**: metadata signals only, no
  pixel analysis (#633 decision 4); never OCR'd or pixel-probed.
- **Opt-in pixel screenshot detection (`--pixels`, #639)**: local ffmpeg
  decodes one 160x320 rgb24 frame and computes features in pure Python; only
  non-HEIC/HEIF image units without a metadata marker are probed, after the
  Live/sensitive/placeholder/fresh/veto filters. It only adds `review` rows
  with a reason (never raises above `review` by itself), requires portrait
  aspect (height/width >= 1.95), uses screen sizes learned from
  marker-confirmed files in the same scan (no hard-coded resolution table),
  and writes no frame/feature cache. Missing ffmpeg prints one warning, exits
  0 and produces output identical to the flag being off. Thresholds and
  synthetic smoke numbers (uncalibrated; real calibration pending #636) are in
  `skills/media-declutter/references/thresholds.md`.
- **Opt-in local OCR (`--ocr`, #637)**: Tesseract CLI + tessdata_fast
  (Apache-2.0; decision and host evidence in
  `skills/media-declutter/references/ocr-engines.md`); runs only on screenshot
  candidates (marker or pixel-flagged) and never on HEIC/HEIF, Live or video
  units; no install/download/network at scan time (installing tesseract or
  downloading language data needs explicit owner consent first).
- **Media-sensitive wins**: units flagged by `media-sensitive` never appear in
  declutter galleries: files under `_sensivel/`, `.nsfw.` marked members and
  members of a unit carrying such a marker are excluded before classification.
- **Video metadata is read without `exiftool -fast2`**: on the audit `-fast2`
  dropped make, duration, audio and dates on many MP4/MOV files.
- **Reports/logs shareable with others carry counts only**; no paths, names or
  text read from images are stored (P12). `summary.txt` and `report.html` are
  counts-only; `plan.json` and `review.csv` stay private to the owner.
- Thresholds are **uncalibrated** until DECLUTTER-EVAL (#636) measures them.

## 6. Owner decisions (recorded 2026-12-23, also in `plan/DECISIONS.md`)

1. **Where it lives:** new plugin `media-declutter`.
2. **Action:** quarantine to `_declutter/` with undo is the default. Permanent
   delete is a user option: explicit choice, full list shown, dry-run token
   bound to the SHA-256s (same safeguards as the existing delete rules); undo
   reports deleted files as not restorable.
3. **Live Photos:** never analysed, neither the still nor its paired video (no
   metadata signals, no pixels, not listed). When in doubt whether a unit is a
   Live Photo, skip it (fail-closed).
4. **HEIC that is not part of a Live Photo:** metadata signals only, no pixel
   analysis.
5. **Throwaway utility photos:** out of scope for v1.
6. **Consolidate:** standalone skill first; pipeline stage is
   DECLUTTER-CONSOLIDATE (#642), position still to be confirmed there.

## 7. v1 scan output contract (#635)

`declutter_scan.py` writes, in the chosen plan folder:

- `plan.json`: schema, options, counts (including `keep`, `review`,
  `junk-candidate`, skipped placeholders/Live/fresh/other) and one row per
  candidate unit with `path`, `members`, `class`, `subclass`, `reasons`,
  `origin`, `capture_date`, `original_name`, `size_bytes`, `kind`. With
  `--ocr` active, analyzed rows also carry `ocr_class` (category id only) and
  `features.text_area_ratio`; counts add `ocr_analyzed`, `ocr_failed` and one
  `ocr_<category>` per category, and options record `ocr`, `ocr_engine`,
  `ocr_langs`. With `--pixels` active, counts add `pixel_probed`,
  `pixel_flagged`, `pixel_learned_sizes` and
  `pixel_learned_screen_size_matches`, options record `pixels`, and rows carry
  numeric pixel `features`. Flag-off plan keeps the metadata-only shape.
- `review.csv`: `path,class,subclass,reasons,origin,capture_date,size_bytes`
  (no `label` column: nothing is preselected; the shared `review_ui.py`
  `declutter` profile writes `path,label,class,subclass,reasons` labels).
- `report.html`: counts-only summary table (no paths or names), with extra
  OCR/pixel counter rows only when those passes are active.
- `summary.txt`: counts-only text summary (no paths or names), same extra
  counter lines only when active.

Signals requested in v1: `UserComment` (EXIF and XMP), `ExposureTime`,
`FNumber` via `ml.exiftool_json_cached(..., extra=ml.EXIF_TAGS + [...])`
without changing the shared tag list; Takeout sidecar `title`/origin next to
`ml.read_takeout_time`; media-organize journals to recover original names and
dates; shared `medialib.screen_recording_name_token` name tokens (reused by
`media-dedup/social_stamp.py`, not copied).

## 8. Local evaluation contract (#636)

`declutter_eval.py` is a local-only calibration harness (stdlib + ffmpeg for
perceptual hashes; no network). It is optional and never changes the scan
defaults or thresholds.

- **Private inventory:** `declutter_scan.py --eval-inventory FILE` (off by
  default) writes a private CSV of every analysed unit, including `keep`
  (`path,class,subclass,reasons,origin,capture_date,size_bytes,kind`), outside
  every scanned root. Live Photo, sensitive, placeholder, fresh and unreadable
  units remain absent; the default outputs are unchanged and keep rows stay
  out of plan.json/review.csv/report.html/summary.txt.
- **Sampler:** deterministic from `--seed`; either uniform over the universe
  or targeted per `--stratum origin|class|subclass|kind`; the two modes are
  never mixed. Templates use the `review_ui.py` `declutter` profile header
  `path,label,class,subclass,reasons`; owner labels are `keep`/`junk`.
- **Metrics:** two-sided Wilson 95% intervals for every proportion. Primary:
  false-flag rate on keepers received from messenger (`origin=whatsapp`,
  owner `keep`, predicted `review`/`junk-candidate`); then false-flag rate on
  all keepers; then junk recall overall and per subclass (plus precision per
  class). About 300 labelled keepers with zero false flags bound the rate
  under 1% (exact one-sided 95% needs 299; Wilson two-sided needs 381).
- **Split:** train/test by near-duplicate group (dHash 9x8 + mean-luma guard,
  placeholders never read, unreadable items unique, group integrity checked).
  Grouping is for the split only; a label is never propagated across a group.
- **Privacy:** labels/inventory/plan stay private; the shareable summary and
  aggregate JSON carry counts only (P12); opt-in path listings go to stdout
  only.

## 9. Embedding/text bakeoff contract (#640)

`declutter_bakeoff.py` is an experimental, opt-in local harness. It is not
imported by `declutter_scan.py` and changes nothing when not used.

- **Candidates:** `declutter_bakeoff_models.json` pins the commit URL,
  SHA-256, size and licence of CLIP ViT-B/32 vision int8 (Xenova; MIT with the
  upstream deployment-out-of-scope caveat), SigLIP2 base vision int8
  (onnx-community; Apache-2.0) and PP-OCRv5 mobile det (PaddlePaddle;
  Apache-2.0, text-area feature only). MobileCLIP and public meme classifiers
  are recorded as rejected. Weights are never bundled; downloads require
  explicit owner consent and exact pin verification
  (`declutter_fetch_models.py`), and no network/model dependency is needed
  when the option is off.
- **Scoring:** zero-shot uses precomputed text vectors for
  `keep/meme/card/ad/other` supplied by the owner (never invented or
  bundled); `junk_score` only sorts. Modes compared: `cues`, `zero_shot`,
  `zero_shot+text_ratio`; preprocessing supports `center_crop` versus
  `pad_square` (tall cards lose headlines under center crop). Ranking metrics
  (AUC, recall at keeper FPR <=1%, FPR at 95% junk recall) never write a
  label; a label is never propagated across a perceptual-hash group.
- **Status:** research note with verified metadata, honest pending
  measurements (no weight download in this run) and a **no-go** for
  integration until owner labels/consent exist; tests are mock-only (no
  download) in CI.
