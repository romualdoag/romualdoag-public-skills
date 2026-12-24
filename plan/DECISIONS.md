# DECISIONS - every user / architect decision (do not re-ask)

Source of truth for decisions. HANDOFF.md holds current state; git log holds history.
Format: decision - date - where implemented.

## Global
- Correctness over speed; thorough checks by default - 2026-12-09.
- User media read-only during development; never touch `*.photoslibrary` (X01 code guard) - 2026-12-09.
- Plan -> review -> apply -> undo; never delete by default - 2026-12-09.
- Orchestrator merges reviewed PRs and launches next cards autonomously; pauses when the user says so - 2026-12-09.
- Sample library location (U1): private handoff only, never in repo - 2026-12-09.

## Release and December 2026 decisions
- Release scope: one public release, one tag `v1.0.0` with all six skills (media-repair,
  media-dedup, media-organize, media-convert, media-sensitive, media-consolidate) - 2026-12-20 -
  owner decision in #449 (option B); single runbook `plan/RELEASE-R01.md`; release gate #378
  (with #60, approved/closed by #420 on 2026-12-19, as the earlier gate).
- Release scope: core first - media-repair, media-dedup, media-organize, media-convert in R01
  (#60); media-sensitive and media-consolidate in the second release R02 (#378) - 2026-12-18 -
  **replaced** by the 2026-12-20 decision in #449 (kept as history); originally tracked in #60
  (approved/closed by #420 on 2026-12-19), #378 and #374 (packaging); HANDOFF.md and
  plan/ROADMAP.md updated by #375 and #418.
- E-U1: behavioural evals run on demand, locally via the `claude` CLI login (no
  `ANTHROPIC_API_KEY`), hard cap US$ 2 per invocation; first real round cost US$ 2.30 -
  2026-12-16 - #332/#350 (commit 2872c82), plan/SKILL-EVALS-SPEC.md §9,
  plan/research/EVALS-FIRST-RUN-332.md. E-U2 (3-OS matrix) and E-U3 (publish HTML) stay open
  with the documented defaults.
- media-dedup local-detail veto: keep `LOCAL_MAX = 3` and `LOCAL_TOL = 32`, no retune card -
  2026-12-18 - #351 (PR #368, commit d140358); measurement in
  plan/research/CALIB-FOLLOWUP-299.md §1 and references/thresholds.md.
- Revert the upright-EXIF-orientation keeper rule added in #367 and return to the D01 ranking;
  fix the `EXIF-rotated` fixture to be encoder-independent instead - 2026-12-18 - decision
  recorded in #369, implemented by PR #389 (merge d6b060c); D01 above stays authoritative.
- After the open backlog is zero outside owner/device cards, run a continuous code-review and
  reference-research loop (real findings -> issue + PR) until the owner says stop - 2026-12-19 -
  owner order; plan/ROADMAP.md section 4 and HANDOFF.md §4.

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
- GoPro factory-default reset dates (#668): default days 2000/2001/2002/2009/2010/2013/2015-01-01
  (2009-01-01..09) for any camera Make, and for GoPro files (Make/Model/handler/firmware
  tags or GOPR*/GH*/GX*/GS* names, incl. Takeout re-encodes) the default day plus the
  next 7 days (multi-day reset sessions) -> `_revisar/`, never filed by that date;
  suspects grouped in reset-session clusters (`plan.json`/`clusters.csv`);
  `recover_dates.py` proposes day + offset per cluster from a trip window or dated
  reference photos with day/time confidence reported separately (synthetic noon
  start keeping real intervals when no GPS match; no invented day on a multi-day
  window); approved overrides persist as an XMP sidecar beside the organised copy
  so a rescan of DEST does not revert the corrected date (apply/undo journaled).
- `--min-age` (default 10 min) and cloud placeholders skip the WHOLE unit.

## media-dedup
- Keeper ranking: reference > pixels > bit depth > camera original > capture date present > codec
  class > bitrate/size (only when the whole group shares the codec) > Live Photo > metadata richness >
  older capture > clean name (no Takeout/Drive `(N)` counter) > path (D01; detailed table in
  `plugins/media-dedup/skills/media-dedup/references/keeper.md`).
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
- Name `media-consolidate`; runs intake -> repair -> dedup -> organize -> sensitive -> declutter
  (optional, `--with-declutter`) -> convert with a user checkpoint between stages (owner order
  2026-12-24, #667, reverses #519: convert last so files quarantined/moved by sensitive/declutter
  are never encoded or backed up; sensitive still runs before declutter; `.nsfw` rename keeps
  its marker through convert; old `convert-before-sensitive` state refused, never reordered;
  undo strictly reverse convert -> declutter -> sensitive -> organize -> dedup -> repair, sensitive
  undo refused while convert is applied); no media logic of its own; resumable; full reverse undo
  (P01-P03).
- P-U1 (2026-12-10): NO working-area copy by default - stages work directly on the given folders (user says they
  are already a copy); every stage still plan -> dry-run -> confirm -> apply with undo. Copy mode stays an option.
- P-U2: repair diagnose decodes the WHOLE video. P-U3: sensitive stage is in the default flow, asks before installing
  the venv / downloading models, skippable. P-U4: convert skips `_revisar/` until the user resolves those dates.
- 2026-12-23: the release is **v2.0.0** from `main`, all six skills at 2.0.0, and it is the first published tag (`v1.0.0` was never created).
- 2026-12-23: every PR touching a plugin's **shipped** files (`skills/**`, `.claude-plugin/**`, `README.md`, `LICENSE`, `QUICKSTART-WINDOWS.md`) bumps the version of all six plugins + `CHANGELOG.md`; internal `DEVLOG.md`/`SPEC.md`/`tests/**`/`evals/**`/`fixture/**` do not need a bump. `tests/check_repo.py` compares against the git base (`REPO_VERSION_BASE`/`GITHUB_BASE_REF`/`origin/main`|`main`, clear SKIP without git/base) and fails a shipped change without a bump (#620); 2.0.0 is the baseline and 2.0.1 is the first bump checked by it.

## media-declutter (owner decisions 2026-12-23, #633)
- **Where it lives:** new plugin `media-declutter` (standalone first).
- **Action:** quarantine to `_declutter/` with undo is the **default**. Permanent delete is a user
  option: explicit choice, full list shown, dry-run token bound to the SHA-256s (same safeguards as
  the existing delete rules); undo reports deleted files as not restorable.
- **Live Photos:** never analysed, neither the still nor its paired video (no metadata signals, no
  pixels, not listed). When in doubt whether a unit is a Live Photo, skip it (fail-closed).
- **HEIC that is not part of a Live Photo:** metadata signals only, no pixel analysis.
- **Throwaway utility photos:** out of scope for v1.
- **Consolidate:** standalone skill first; a pipeline stage is DECLUTTER-CONSOLIDATE (#642),
  position still to be confirmed there.
- **Keep vetoes (spec):** camera make/model or exposure data, GPS, favorites; a people tag is not a
  clean veto. **Forbidden lone signals:** missing EXIF, missing camera make, missing capture date,
  WhatsApp origin, short duration, low resolution. Useful screenshots default to review/keep.
  Units flagged by media-sensitive never appear in declutter galleries. Full taxonomy and safety
  contract: `plugins/media-declutter/SPEC.md`.

## media-declutter apply/undo + consolidate (owner decisions 2026-12-23, #638/#642)
- **Apply/undo (#638):** quarantine to `_declutter/` is the default; only owner-labeled `junk`
  rows move; whole capture unit; stale/changed unit refused; journal SHA-256; undo restores
  byte-identical. Delete is never preselected: explicit `--action delete`, full list shown, token
  bound to SHA-256s and dry-run, whole unit only; refuse units with extra sidecar metadata or
  hard-link/alias files; undo reports deleted files as deleted at the user's request.
- **Consolidate position (#642, updated by #667):** the optional declutter stage runs after
  sensitive and **before convert** (it used to run last); the #667 order is
  `intake -> repair -> dedup -> organize -> sensitive -> declutter (optional) -> convert`,
  keeping sensitive before declutter so galleries never show sensitive units; it is OFF by
  default (`--with-declutter`), skippable per run, has a user checkpoint, labels/token
  binding, and strict reverse-order undo refuses undoing earlier stages while declutter is
  still applied (convert sits above it and is undone first).
