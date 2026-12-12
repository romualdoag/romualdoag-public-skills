# DECISIONS - every user / architect decision (do not re-ask)

Source of truth for decisions. HANDOFF.md holds current state; git log holds history.
Format: decision - date - where implemented.

## Global
- Correctness over speed; thorough checks by default - 2026-12-09.
- User media read-only during development; never touch `*.photoslibrary` (X01 code guard) - 2026-12-09.
- Plan -> review -> apply -> undo; never delete by default - 2026-12-09.
- Orchestrator merges reviewed PRs and launches next cards autonomously; pauses when the user says so - 2026-12-09.
- Sample library location (U1): private handoff only, never in repo - 2026-12-09.

## media-organize
- Names `YYYY-MM-DD_HHMMSS.ext`, `_NNNN` only on same-second collision; folders `YYYY/` only.
- Date priority (date-sources.md): sidecar XMP > Takeout (own json) > EXIF DTO+SubSec > Keys:CreationDate >
  embedded CreateDate > QuickTime (UTC->local) > filename > GPS > folder. Re-encoded-only dates ->
  `uncorroborated` -> review.
- One vote per clock ORIGIN (sidecar, camera, device-utc, cloud, filename, gps); copies are `dependent` (O07).
- File's own offset first (OffsetTimeOriginal > Digitized > OffsetTime > Keys > in-file XMP), then GPS-derived,
  then `--tz` (O07). `Z` offset: REVISED 2026-12-11 after A02c (#52): iOS writes `Z` for local offset +00:00, so `Z` = +00:00 local; GPS time disagreeing with the photo time by whole hours -> review, never silent (O16 #97; O12's shift caused 377 silent 3 h errors).
- Takeout photoTakenTime: real UTC if file has an offset; wall clock stored as UTC if EXIF without offset;
  neither matches -> review (O07). Best guess stays on the camera clock (O13).
- Google download names `YYYYMMDD_HHMMSS_HEX8` (any prefix/suffix/copy marker) are UTC, never device-local
  evidence (O05, O14).
- U3 WhatsApp `IMG/VID-YYYYMMDD-WAnnnn`: EXIF time equal to the counter read as **HHMM** (only), :00 s = invented ->
  `YYYY-MM-DD_000000_NNNN`, ordered by counter, flag `wa_invented_time`, year folder (O09; HHMM-only 2026-12-10, O10).
  Filename date is the anchor; nothing silently leaves that day (O10). Extended 2026-12-11 (architect, from A02c): WhatsApp videos whose QuickTime HH:MM is the counter with `:04` s are invented too (O18 #99); files renamed by Takeout without the WA counter but with `Software=WhatsApp`, `:00` s and no camera Make get the same placeholder + flag, counter taken from a same-SHA WA-named copy when present (O19 #100).
- Unit = one capture: join only with positive evidence (Live ID, RAW+JPEG <= 1 s, edited variant, sidecar);
  Live video may start up to 4 s before the still (O06, O15).
- `.nsfw` marker preserved; `_sensivel/` skipped unless `--include-sensitive`; `_sensivel/_quarentena/` always skipped (O03).
- `--min-age` (default 10 min) and cloud placeholders skip the WHOLE unit.

## media-dedup
- Keeper ranking: reference > pixels > bit depth > camera original > codec class > bitrate (only when the whole
  group shares the codec) > Live Photo > metadata richness > older capture > path (D01).
- Images compared at 512 px with exact two-stage decode; video: every informative point 10-90 % at one common
  offset (+-1 frame); decoded audio compared; thresholds in references/thresholds.md (D02).
- Apply moves non-keepers + sidecars + Live partner to `_duplicados/<rel>`; plan schema 2 has a SHA-256 manifest;
  stale/changed groups refused whole (D03). Pipeline order: dedup BEFORE organize.

## media-convert (C01 + user)
- D1 output replace; original -> `media-convert-backup/<same tree>`, never deleted.
- D2 AC-3/E-AC-3 -> AAC 256k/512k. D3 interlaced kept (bwdif opt-in); interlaced -> HEVC refused (V6).
- D4 quality metrics below threshold apply + WARN, **including severe floors** (user 2026-12-10); structural
  and metadata-parity failures block.
- Never touch: Live motion (N4, ContentIdentifier) and **probable Live motion without ContentIdentifier**
  (N4b: <= 4.5 s video + same-stem still or motion-photo marker; user 2026-12-10, C07), Dolby Vision, spatial,
  > 61 fps, Apple data tracks, reference folders, photoslibrary, placeholders.
- Default profile H.264 High CRF 18 slow + AAC in MP4; HEVC Main10 hvc1 for HDR/10-bit; never upscale/tone-map silently.

## media-sensitive (U2 + architect + user)
- Disposition always asked; pre-selected = rename `<stem>.nsfw.<ext>`; folder `_sensivel/YYYY/`; quarantine
  `_sensivel/_quarentena/`; purge only `--yes --confirm TOKEN`. No 0700 (inherit permissions).
- Balanced thresholds; video = scene changes + 20 points; second opinion ON; medium blur.
- Models: NudeNet 320n (AGPL disclosed, hash pinned) + AdamCodd ViT int8 (LAION head conversion deferred);
  `sensitive` only when both agree. Weights never in repo; isolated venv per Python version (T05).
- **Live Photo units and HEIC/HEIF files are never analysed** (user 2026-12-10, S09, fail-closed).
- Calibration (S04) on the user's own library with blurred report + user labels; never download NSFW datasets
  (CSAM risk); agents never view the images.
- S06 agent-vision tie-break: opt-in, consent per run, remote provider named, minor concern -> stop.

## media-consolidate (user 2026-12-10)
- Name `media-consolidate`; runs repair -> dedup -> organize -> sensitive -> convert with a user checkpoint
  between stages; no media logic of its own; resumable; full reverse undo (P01-P03).
- P-U1 (2026-12-10): NO working-area copy by default - stages work directly on the given folders (user says they
  are already a copy); every stage still plan -> dry-run -> confirm -> apply with undo. Copy mode stays an option.
- P-U2: repair diagnose decodes the WHOLE video. P-U3: sensitive stage is in the default flow, asks before installing
  the venv / downloading models, skippable. P-U4: convert skips `_revisar/` until the user resolves those dates.
