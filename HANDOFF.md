# HANDOFF - START HERE (state as of 2027-01-01, main 67070ce2)

Any agent/model: read this file, then `AGENTS.md` (contract), `plan/DECISIONS.md` (every user
decision, do not re-ask), `plan/ROADMAP.md` (path to release and post-backlog), `plan/PITFALLS.md` (mistakes already
made - P1-P18). **Work items (cards) live in GitHub, not in files:** board
https://github.com/users/romualdoag/projects/1 , issues
https://github.com/romualdoag/romualdoag-public-skills/issues (`gh issue view <N>`; if the
Projects-classic GraphQL field fails, use `gh api repos/{owner}/{repo}/issues/<N>`; PR with
`Closes #<N>`). `plan/BACKLOG.md` is only a pointer + snapshot map. The user writes in
Brazilian Portuguese: answer in pt-BR. Code, comments, SKILL.md and plan files: English.

Goal: portable Agent Skills (open `SKILL.md` format) that consolidate several personal photo/video
libraries (Apple Photos exports with `.xmp`, iCloud, Google Takeout, old backups) into one
deduplicated, correctly dated, screened and standardised library. Repo is PUBLIC:
github.com/romualdoag/romualdoag-public-skills.

**Release 2.0.18 (2027-01-01):** all seven skills are at 2.0.18. **#675**
(media-dedup): new **same-capture** class groups stills with equal Apple
`ContentIdentifier` + `DateTimeOriginal(+offset)` + camera model only after the
existing perceptual check confirms the same picture (resize/rotation/format
allowed; rotation fallback); confirmed pairs are `same` with `same_capture`
marked, failed visual pairs stay `related`, orphans never flagged. Keeper keeps
the larger resolution / original format (real HEIC over JPEG-in-`.heic`), loser
Live unit moves with its motion video, loser findings report the extension
mismatch with `googlePhotosOrigin` and byte-identical Live motion; metadata
hints always, `--merge-metadata` opt-in; summary line
`same-capture low-res copies: N groups (M files, X GB)`. HEIF decode parses
primary item/Tile Grid (multi-stream iPhone 17), assembles tiles via xstack and
applies `irot`/Exif orientation; no-CID libraries keep the old plan/report
shape; ffprobe without HEIF item streams fails closed (`HEIC not decodable: N`).
Gates: dedup + consolidate suites, check_repo, sync_shared --check,
evals/check.sh, privacy grep, `claude plugin validate`.

**Release 2.0.17 (2027-01-01):** all seven skills are at 2.0.17. **#674**
(media-convert): full-decode scan gate and post-encode apply gate reuse the
media-repair stderr classification now shared in `shared/medialib.py`
(`classify_decode_lines`, #571); null-muxer non-monotonic dts and the other
benign #571 classes become `decode_warnings` + informational flags (visible in
`report.html`/`review.csv`), never R1; real decoder errors still R1/rejected;
plans without these lines stay byte-identical; cross-skill test proves convert
and repair agree on the same fixtures. **#676** (media-organize):
`Keys:CreationDate` (offset) wins over `QuickTime:CreateDate`/Track/Media when
the gap is >2 min and not a whole/quarter-hour offset (resolved conflict flag +
`date conflicts resolved: N (keys vs quicktime)`, consensus no longer picks the
re-encode timestamp); Takeout title collisions with different EXIF dates stay
separate units with per-file EXIF+JSON date and a flag (`title collisions
split: N`). Gates: convert + organize + repair suites, check_repo,
sync_shared --check, evals/check.sh, privacy grep, `claude plugin validate`.

**Release 2.0.16 (2026-12-26):** all seven skills are at 2.0.16. **#671**
(media-convert): the metadata parity allowlist accepts the exact
`XMP-x:XMPToolkit` writer stamp (`always`; ExifTool rewrites its version when
it re-serializes the XMP packet, holds no user content), documented in
`references/metadata.md`; the differing writer stamp is logged in the journal
(`tags_allowed`, old/new) and items with XMP from an older ExifTool finish
`done`. The guard test only admits that exact name (never `XMP*`); every other
XMP tag (`XMP-exif:DateTimeOriginal`, `XMP-xmp:CreateDate`, ...) still FAILS on
a change, covered by pure and synthetic end-to-end tests. Gates: convert suite,
check_repo, sync_shared --check, evals/check.sh, privacy grep, `claude plugin
validate`.

**Release 2.0.15 (2026-12-26):** all seven skills are at 2.0.15. **#670**
(media-convert): growth forecast factors are keyed by (source codec, target
profile) — compat/H.264 unchanged; `vp9->hevc` and `av1->hevc` calibrated on
the #597 synthetic suite (pairwise HEVC/H.264 ratio medians 0.88/0.94; method
and ranges in `references/quality.md`). `--profile hevc` scans report
HEVC-specific growth; `summary.txt`/`report.html`/dry-run add
`tip: --profile hevc (Apple-native) forecasts ~X.Xx, ~N rejections` with the
trade-off when compat rejection risk is high (>20%) and HEVC lowers it (never
when already hevc or risk low; default stays compat). `media-consolidate`/
`space_plan.py` resolve per-profile (`codec@hevc` in mixed plans) and surface
the stored tip. Gates: convert + consolidate suites, check_repo, sync_shared
--check, evals/check.sh, privacy grep, `claude plugin validate`.

**Release 2.0.14 (2026-12-24):** all seven skills are at 2.0.14. **#667**
(media-consolidate): convert now runs LAST — `intake -> repair -> dedup ->
organize -> sensitive -> declutter (optional) -> convert` (reverses #519);
quarantined/moved files never enter the convert plan, `.nsfw` rename keeps its
marker through convert (output + backup), results recorded before convert
still count (reports/journal/release keeper), skip never blocks convert,
`stage_order` is `sensitive-before-convert` (old `convert-before-sensitive`
state refused, never reordered), undo reverse `convert -> declutter ->
sensitive -> organize -> dedup -> repair` (sensitive undo refused while
convert is applied). **#668** (media-organize): GoPro factory-default reset
days (2000/2001/2002/2009/2010/2013/2015-01-01 and next 7 days for GoPro
tags/names incl. Takeout re-encodes) go to `_revisar/` in clusters;
`recover_dates.py` accepts `--trip-window`/`--reference-photos`, `--sheets`,
`--cluster-day`/`--cluster-time` and writes `cluster_recovery.csv` +
`--overrides` with separate day/time confidence; approved overrides persist
as XMP sidecars so rescans keep the corrected date. Gates: consolidate +
organize suites, check_repo, sync_shared --check, evals/check.sh, privacy grep,
`claude plugin validate`.

**Release 2.0.13 (2026-12-24):** all seven skills are at 2.0.13: **media-declutter**
adds the opt-in local video pass (`--video`, #641: `clip_origin.py` + `clip_scan.py`,
one local ffmpeg pass per video candidate, review-only `forwarded video` with at
least two independent families, optional local OCR returning boolean flags only,
no network/download) and the opt-in local keep/junk re-rank (`declutter_learn.py` /
`--learn-model`, #643: stdlib logistic regression, private model/cache rejecting
media-sensitive ones, held-out evaluation, ordering only), with `shared/learn_core.py`
extracted from media-sensitive `learn_review.py` (byte-identical output) and synced
to both. The 2.0.12 release added **media-declutter** grouped review and apply/undo (#638) - `shared/review_ui.py` `declutter`
profile groups by `class|source|date` (month/day bursts), batch vote labels only
the group, resume skips already-labelled rows; new `apply.py`/`undo.py` move only
owner-labelled `junk` rows (dry-run token, whole capture unit, stale/changed unit
refused, quarantine `_declutter/` by default with SHA-256 journal and byte-identical
undo; delete is explicit `--action delete`, never preselected, full list + token
bound to SHA-256s, refuses units with extra sidecars or hard-link/alias files, undo
reports deleted files as deleted at the user's request); sibling skip lists (dedup,
social_scan, convert, organize, repair, sensitive, consolidate) skip `_declutter/`
and `_sensivel/`. **media-consolidate** adds an optional declutter stage
(`--with-declutter`, OFF by default, output identical when omitted) that runs after
sensitive and before convert (#667; it used to run last), with checkpoint,
plan/token/labels/journal binding, `skip --reason`, combined doctor and strict
reverse-order undo (#642). The 2.0.11 release added the shared
case-insensitive system/recycle/snapshot dir list in `shared/medialib.py` used
by every scan and consolidate (and dedup apply refuses a keeper inside one,
#646) plus social-stamp Android make/model and Encoder/MajorBrand tags
requested only by `social_scan.py` (#634), shared `review_ui.py` synced. The
2.0.10 release added **media-declutter** opt-in local OCR (`textclass.py`, #637:
Tesseract TSV in memory, category ids + numeric text-area ratio only, missing
engine = one warning + unchanged output) and opt-in pixel screenshot detection
(`pixels.py`, #639: ffmpeg 160x320 raw probe, review-only rows, learned screen
sizes, thresholds and synthetic smoke numbers in `references/thresholds.md`).
The 2.0.9 release added
the opt-in local evaluation harness (`declutter_eval.py`, #636: seeded
uniform/targeted sampling, owner keep/junk labels via `review_ui.py`, false-flag
rate on messenger keepers, Wilson intervals, near-duplicate train/test split,
counts-only shareable summary, private `--eval-inventory` CSV) and the opt-in
embedding/text bakeoff (`declutter_bakeoff.py`, `declutter_fetch_models.py`,
`declutter_phash.py`, #640: pinned CLIP ViT-B/32 int8, SigLIP2 base int8 and
PP-OCRv5 mobile det with SHA-256/size, precomputed text vectors, pad-to-square
test, cues/zero-shot/zero-shot+text comparison, consent-gated downloads, no weights
in repo/CI; current decision is no-go for integrating into the scan).
The 2.0.8 release added media-sensitive graded classifiers without published
ONNX as opt-in extra review passes (#626: Freepik MIT / LukeJacob2023
Apache-2.0 exported locally by `export_graded_models.py` from pinned
safetensors in a pinned torch/transformers/timm env, source + exported ONNX
hashes pinned, consent before download, weights never in repo; graded scores
P(medium)+P(high) and P(hentai)+P(porn); synthetic-fixture agreement report,
decision experimental opt-in default off, real `unsure` shrink PENDING owner
labels). The 2.0.7 release kept shared cache on Windows using the NTFS
ChangeTime and degrading to no-cache on SQLite errors (#649), and
media-organize/media-repair undo keeps records armed (non-zero) when the
library root/target is missing, pending records carry SHA-256 and a foreign
target is left alone (#654). The 2.0.6 release fixed shared `medialib` path safety -
`no_replace_rename` keeps `dst` when `unlink(src)` removes src and still raises, no
plain overwriting `os.rename` fallback on POSIX (ENOTSUP fail-closed), Windows
no-hard-links errors 1/50 use the fallback in dedup/sensitive/repair (#647);
`path_inside` compares directory identity up the parent chain (UNC/hostname/IP vs
local spelling, fail-closed when unsure) keeping `--reference` protection against
aliases (#648). The 2.0.5 release added the new
read-only plugin **media-declutter** (spec + metadata scan core, #633/#635; Live Photos
never analysed or listed; quarantine `_declutter/` and explicit delete arrive
in #638), shared `review_ui.py` `declutter` profile and shared screen-recording
name tokens. The 2.0.4 changes remain: media-sensitive opt-in extra review passes for
OwenElliott s/xs/m (#624: xs pinned, ONNX baked normalization fixed,
NSFL+NSFW→sensitive, fixture criterion for xs) and Falconsai int8/fp32 (#625:
conversion licence documented as unconfirmed/experimental, pinned fp32 sibling,
honest GPU refusal for int8), plus pairwise agreement cross-tab and per-pass
label metrics, on top of the 2.0.3 media-dedup social-stamp bakeoff (#630) and
latentdivergence rejection (#627), the 2.0.2 opt-in extra review passes
(#621/#623, `tiebreak.py` + Marqo), the 2.0.1 temp-leftover cleanup (#628) and
the shipped-file version-bump guard in `tests/check_repo.py` (#620, `2.0.0` is
the baseline; every PR touching shipped files bumps all seven + CHANGELOG).

O 2.0.6 tambem inclui as correcoes de seguranca de caminho/rename do medialib compartilhado (#647/#648): fallback de hard link seguro, sem `os.rename` simples no POSIX (ENOTSUP fail-closed), erros Windows 1/50 no fallback de dedup/sensitive/repair, e `path_inside` por identidade de diretorio (UNC/hostname/IP vs local, fail-closed) preservando `--reference`.

Update installed plugins with the commands in README "Como atualizar" (Claude
Code only refreshes cached plugin files when the version changes).

## 1. Rules agreed with the user (do not re-ask)
- Correct results matter more than runtime/hardware. Thorough checks by default; speed only opt-in.
- User media is READ-ONLY during development. Never write, rename or delete inside a user library.
  Never touch `*.photoslibrary` (enforced in code since X01).
- Plan -> review -> apply -> undo. Never overwrite; journal + SHA-256. Permanent deletion only
  after an explicit user choice, the full list shown and a dry-run token bound to the SHA-256s:
  exact byte-identical duplicates (`apply.py --exact-action delete`) and confirmed videos of
  supported social networks (TikTok/Kwai, `social_apply.py --action delete`). Quarantine stays
  the reversible option; without an explicit answer exact copies quarantine and stamps skip.
  Alias/hard-link files, sidecars with extra metadata and non-exact Live pairs are never
  deleted; undo reports deleted files as "deleted at the user's request, cannot be restored".
- Never invent data (dates, duplicates, labels). Uncertain -> review list for the user.
- Names `YYYY-MM-DD_HHMMSS.ext` (local capture time), `_NNNN` only on same-second collision; folders `YYYY/`.
- Duplicates: keep the best version; `exact` losers are deleted by default only after the user
  explicitly chooses delete + dry-run token (quarantine to `_duplicados/` is the reversible
  option; `same` always quarantines; `related` listed only); confirmed TikTok/Kwai stamps are
  deleted by default only after explicit choice + token (quarantine to `_social_stamp/` is the
  option; likely/editor marks/unsupported networks are never deleted). `--release-quarantine`
  remains for `same` groups and older quarantined files (dry-run + token).
- Conversion keeps ALL original metadata; Live Photo motion files are never converted.
- Portability (decided 2026-12-18): **macOS, Linux and native Windows for the core** (media-repair,
  media-dedup, media-organize, media-convert); media-sensitive and media-consolidate keep the
  native-Windows flow documented (consolidate's combined doctor needs bash). All six ship in the
  single v1.0.0 (#449).
  WSL is supported, not required. Requirements fixed by each skill's doctor
  (`check_prereqs.sh --json`), install only after asking. On native Windows, media-organize/
  media-convert/media-sensitive ship `win-setup.ps1`; media-dedup and media-repair do not, so
  install with `winget install -e --id Gyan.FFmpeg` + `winget install -e --id OliverBetz.ExifTool`
  (or use media-organize's `win-setup.ps1` pinned portable tools) and run `py -I` from the skill
  folder; `check_prereqs.sh` needs bash (Git Bash/WSL), otherwise verify with `ffmpeg -version`
  and `exiftool -ver`.
- Works in Claude Code, Codex, opencode, Hermes, Gemini CLI (`install.sh --agent ...`).
- ">= 10 improvement loops per skill confronted with existing projects, logged in `DEVLOG.md`"
  (release gate measures real loops with URL + licence; enforced by `check_repo`, #376).
- Repo contains only synthetic examples: no personal names, dates, places, paths. Run the privacy grep.
- Be autonomous on the workflow (review, merge, launch next card); when the user says "wait", finish
  running work only. Ask only for user-owned decisions (installs, real-library actions, product choices).
- After the open backlog is zero outside owner/device cards, keep a continuous loop of code review
  (real bugs/risks -> issue + PR) and reference research (equivalent projects/tools/patterns) to
  improve the application; the loop stops only when the owner says so (owner order 2026-12-19).
- Release (owner decisions, 2026-12-20): one public release, one tag `v1.0.0` with all six skills
  (#449 option B, replacing the 2026-12-18 core-first split); `#378` is the v1.0.0 release gate;
  `#40` (P03 consolidate audit, repeated on a random sample) blocks v1.0.0; `#542` (TikTok/Kwai
  pixel detection) is required for v1.0.0; the full behavioural evals of media-sensitive and
  media-consolidate run once before the tag. Tag/Release remains the owner's step.
- Consolidate order (owner decision 2026-12-20 #519, **reversed 2026-12-24 #667**):
  intake -> repair -> dedup -> organize -> sensitive -> declutter (optional) -> convert
  (convert last; sensitive undo refused while convert is applied; old-order state refused).
- Storage (owner decision, 2026-12-20, #522-#526): every skill measures source bytes and free
  space before changing anything; when a copy does not fit it warns and proposes move/in-place
  (same volume), applied only after an explicit yes. Permanent deletion of exact duplicates /
  confirmed supported stamps is the default answer of the question but needs the dry-run list
  and token; quarantine is the reversible option (and the safe default without an explicit
  answer); release of quarantined duplicates and converted originals remains a separate
  explicit step (#520/#521/#546).
- CI (owner decision, 2026-12-20, #544): pushes to `main` never cancel each other (group keyed by
  ref+SHA, `cancel-in-progress: false` on main); PR/branch runs stay cancellable. The release
  gate requires one completed green full matrix on the exact commit to tag.

## 2. Status per skill (main 54de303, 2026-12-20)
All six skills are implemented in main (no skill is branch-only any more); all six
`plugin.json`/`marketplace.json`/SKILL metadata versions are **1.0.0** since #427/#440.
Release decision (owner, 2026-12-20, #449 option B): **one public release, one tag `v1.0.0`,
all six skills** - replaces the 2026-12-18 core-first split. `#378` is now the v1.0.0 release
gate; `#40` blocks v1.0.0; `#542` is required for v1.0.0; the full behavioural evals of
media-sensitive + media-consolidate run once before the tag. All state docs describe this single
`v1.0.0` release after #449 (`plan/RELEASE-R01.md` is the only runbook).

Gate #60 is approved: closed by #420 after the gate report on a98e678 (full CI matrix run
50499038458: 55/55 jobs green; security review #377 APPROVE; all code/CI/evidence cards #352,
#369-#383, #405-#417, #419 closed). The path from bc3a578 to ec53304 carried post-gate fixes
#421-#424, packaging/security #427-#454 and the review batches #455-#490. After ec53304, main
received 19 commits up to 54de303:
evals/docs/CI fixes #511-#517 (#491-#510), owner audit/calibration kits #528/#529, the release-gate
final refresh #530 (technical PASS on c17a000, push CI 25/25 run 50638268067, SEC-R02-01..11
closed), dedup forkserver fix #532 (#518), storage preflight/move #536/#537/#538 (#526, #522-#525,
#519, #527, #520, #521), consolidate undo/repair #540 (#533/#534), convert HW/header fixes #539
(#531/#535), dedup macOS rename #545 (#543), main CI concurrency #547 (#544) and release flow
#549 (#546). Tag/Release v1.0.0 remains the owner's step (`plan/RELEASE-R01.md`).

| Skill | State | Tests | What is missing (open issues) |
|---|---|---|---|
| media-repair | implemented: diagnose/replace/undo, incremental, review UI, exit codes, storage preflight + `--move-fixed` (#523/#536); 1.0.0 | `run_tests.py` + `test_incremental.py`, `test_photos_guard.py`, `test_sec_core.py`, `test_win_native.py`, `test_storage.py`; suite green at #536; gate #60 a98e678 green | none skill-specific; release gate #378 |
| media-organize | implemented: scan/apply/undo, O01-O15, G1/G3/G4, incremental, review UI, iCloud Windows, `win-setup.ps1`, storage preflight + copy/move refusal (#522/#526); 1.0.0 | `run_tests.py` + `test_incremental.py`, `test_journal_compact.py`, `test_path_guards.py`, `test_photos_guard.py`, `test_sec_core.py`, `test_storage.py`; suite green at #536/#549; gate #60 a98e678 green | none skill-specific; release gate #378 |
| media-dedup | implemented: scan/apply/undo, D01 keeper (#367 upright-orientation rule reverted by #369/#389), thresholds, social-stamp, cache/journal guards, path-alias dedup (#415/#424: junction/share/subst/bind mount/hard link count once), lazy video verification perf (#352), storage move without extra copies + release (#520/#538), macOS `RENAME_EXCL` via shared `no_replace_rename` (#543/#545), forkserver SIGINT fix (#518/#532); 1.0.0 | `run_tests.py` + `test_*.py` (incl. `test_keeper`, `test_parallel`, `test_social_stamp`, `test_win_native`, `test_path_alias`, `test_sec_core`, `test_storage_move`); 449 checks at #549; gate #60 a98e678 green | #541 (social scan serial, all Takeout videos `likely`), #542 (TikTok/Kwai pixel detection, required for v1.0.0; PR #548 open); gate #378 |
| media-convert | implemented: scan/apply/undo, parity, quality report, WAL2/WAL3, hwaccel, `win-setup.ps1`, storage move/batches/release (#521/#538), severe-HW CPU retry (#531/#539), MP4 header version allowlist (#535/#539); 1.0.0 | `run_tests.py` + `test_incremental.py`, `test_photos_guard.py`, `test_sec_core.py`, `test_win_native.py`, `test_scan_siblings.py`; 947 checks at #549; gate #60 a98e678 green | #550 (Takeout phone videos rejected: `ilst` make/model/location), #57 (A03 real-library audit), #353/#354 (win nvenc / mac videotoolbox calibration - owner); gate #378 |
| media-sensitive | implemented (1.0.0): scan/apply/undo, tie-break opt-in, `review_app`, dense sampling, jobs/resume, pinned models, storage move/preflight (#524/#536); runs last in consolidate (#519/#537) | `run_tests.py` (689 passed at #530 refresh on c17a000; green at #536) + `test_real_models.py`, `test_incremental.py`, `test_photos_guard.py`, `test_storage.py`; gate #451/#530 green | none skill-specific; gate #378 (full evals once before v1.0.0) |
| media-consolidate | implemented (P02, 1.0.0): init/doctor/scan/dry-run/apply/undo, `space_plan.py`, seven stages `intake -> repair -> dedup -> organize -> sensitive -> declutter (optional) -> convert` (#667, reverses #519), storage preflight/move (#525/#537), undo partial + repair serial (#533/#534/#540), release flow (#546/#549); optional declutter stage after sensitive before convert (`--with-declutter`, off by default, #642) with checkpoint, plan/token/labels binding, `skip --reason`, combined doctor and strict reverse-order undo | `run_tests.py` + `test_harden2.py`, `test_incremental.py`, `test_win_native.py`, `test_declutter_642.py`; suite green at #530 refresh on c17a000 | #40 (P03 real-library audit, blocks v1.0.0), #551 (`partial` on fully applied stages), gate #378 |
| media-declutter | new in 2.0.5: SPEC + read-only metadata scan core (#633/#635): classes keep/review/junk-candidate, keep vetoes, forbidden lone signals, Live Photos fail-closed excluded, no pixels in v1, `plan.json`/`review.csv`/counts-only reports; 2.0.10: opt-in local OCR (#637, category ids + text-area ratio only) and opt-in pixel screenshot probe (#639, review-only rows, learned screen sizes); 2.0.12: grouped review + quarantine apply/undo (#638), explicit token-gated delete; 2.0.13: opt-in video pass (`--video`, #641) and local keep/junk re-rank (`declutter_learn.py`, #643) | `tests/run_tests.py` (synthetic; Live pair with/without CID absent, EXIF/XMP marker, vetoes, WhatsApp no-score, placeholder 0 reads, journal names/dates, OCR categories/privacy/parity, pixel fixtures/learned sizes/HEIC/Live/placeholder; `test_apply_638.py` apply/undo/delete lifecycle, grouped review, skip lists) + `test_video_641.py`, `test_learn_643.py` | models (#640, bakeoff no-go/calibração real); calibração real de limiares |

Shared infra (main): `shared/` canonical `medialib.py`, `review_ui.py`, `check_prereqs.sh`,
`apple_playable.swift` synced by `tools/sync_shared.py` per `shared/targets.json`; `medialib.py`
carries read-only `storage_preflight` and `no_replace_rename` (#536/#543/#545); `.gitattributes`
(LF default; fixture media binary; `.bat`/`.cmd` CRLF) added by #386; `tests/check_repo.py`
(consistency, doctor, installer, skill/eval gates, `check_ci_main_concurrency` from #547);
evals suites for all 6 skills under `plugins/<name>/evals/` with the free `check.sh` gate on 3 OS
in CI and the manual model workflow `.github/workflows/evals.yml` (E-U1: local, on demand; full
core round recorded in `plan/research/EVALS-CORE-FULL-RUN-373.md`, failing cases #405-#409 fixed
by #411-#414, generic reasked rubric #416/#421). GitHub Actions matrix:
linux distros (debian, ubuntu, fedora, archlinux, alpine, opensuse refusal asserted), macos,
windows (Git Bash, full scope on main) and windows-native (pwsh only, no bash); full matrix 55/55
green on a98e678 (run 50499038458) and 1df0534 (#454 addendum); the #530 refresh on c17a000 was
the push run 50638268067, 25/25 jobs green (all six plugins on ubuntu/macos/windows +
windows-native; extra distro images not re-dispatched). Pushes to `main` never cancel each other
since #547.

## 3. Real-library evidence (counts only; details private)
- Sample library: path in `~/media-skills-handoff-private.md` (NOT in repo). ~124k files / 139 GB:
  flat Apple export with XMP + Takeout parts 3 and 4 (pt-BR), ~9.6 GB byte-identical duplicates.
- A02 organize baseline -> A02b after O05-O07: wrong+silent in 39 hand samples 12 -> 0; ok 87.5% -> 90.9%;
  review 12.5% -> 9.2%; mixed-capture groups 54% -> 0. Remaining findings were cards O10-O15 (all closed).
- D02 dedup calibration: 30 real photos + 10 clips, 0 wrong verdicts with final thresholds (one HEIC safely
  "related"). Thresholds + margins in `plugins/media-dedup/skills/media-dedup/references/thresholds.md`.
- #351 dedup veto re-run (Windows 11 native, 20 cores, read-only, aggregate only): 24041 files ->
  10404 units (4720 images, 5684 videos); full scan 8h05 (videos 76%, groups 21%, images phase
  26.5 s). Phase 1 in-library pairs: 7 `related` by veto only = 6 true duplicates on re-saved text
  screenshots (4.7% of 127) + 1 correct local edit; Phase 2 on 140 real originals (seed 351): 0
  duplicates lost. `LOCAL_MAX=3` / `LOCAL_TOL=32` kept; see `plan/research/CALIB-FOLLOWUP-299.md` §1.
- #40 P03 random-sample audits (2026-12-20, copies only, counts only):
  - Windows, main c17a000, 360 media + 244 JSON (~390 MB): all six stages ran, no content lost, but
    full undo skipped convert (#533); findings #533/#527 (both fixed), #534/#535.
  - macOS, main 55853a4, 592 files / 554 MB (348 Takeout media + 12 planted copies; sensitive
    skipped, needs models + owner consent): intake no-op in-place, all other stages applied, full
    undo returned all 592 files to the original path with identical SHA-256; findings #550/#551.
  - Windows, main c66fa75 + #539 + #540, 604-file sample: every stage finished, full undo exit 0,
    every path and SHA-256 identical; dedup scan 439 s, mostly the social sub-step (#541).
  - Full aggregate report with both runs: `plan/research/P03-AUDIT-40.md` (#40 closed
    by owner decision 2026-12-20: the final audit runs on the whole library; the
    sample evidence stays as release-gate evidence).
- Private audit notes live only on the user's machine; never copy names/paths from them into the repo.

## 4. In flight at hand-off (2026-12-20)
Check `gh pr list` and the board's In Progress column first; if a PR is open, review it (privacy
grep, CI green, DoD), merge, move its issue to Done.
- Open PR: none (`gh pr list`, 2026-12-20).
- Open cards (`gh issue list --state open`, 2026-12-20, main c8aa4c7): #378 (v1.0.0 release gate;
  technical PASS on c17a000 in #530, must be re-run on the release commit), #40 (P03 consolidate
  audit, blocks v1.0.0), #57/#353/#354 (owner audits/calibrations). #449 (docs alignment) closes
  with this PR.
- Release-gate evidence: `plan/research/R02-RELEASE-GATE-378.md` (#530) is a technical PASS on
  c17a000 (push CI run 50638268067, 25/25 jobs green; SEC-R02-01..11 closed), but the 2026-12-20
  merges #536/#537/#540/#538/#539/#545/#547/#549 and later merges (#548-#561) changed all six
  skills. The gate evidence (suites, full 55/55 distro matrix, repeat #40 audit including
  sensitive + release steps, full behavioural evals) must be refreshed on the exact commit to be
  tagged. Main runs no longer cancel each other (#544/#547), so the final full matrix can run
  while the commit is fixed.
- Next: repeat the #40 audit on the release commit with sensitive included and verify full undo
  including release steps; run the full behavioural evals of media-sensitive and
  media-consolidate once (#378 owner decision); refresh the gate and full matrix on the exact
  commit; the owner creates tag/Release v1.0.0 from `plan/RELEASE-R01.md`. After the backlog is zero
  outside owner/device cards, the owner's order of 2026-12-19 is a continuous loop of code review
  (real bugs/risks -> issue + PR) and reference research (equivalent projects/tools/patterns) to
  improve the application.
- Stale remote branches/worktrees of merged PRs may remain: safe to delete only your own.

## 5. How to work (multi-agent protocol, learned in practice)
- One card = one branch `task/<ID>-<slug>` = one git worktree = one PR. Cards in the same lane touch the
  same files: run them sequentially (several medialib date cards -> one agent, one commit per card).
- Tiers: S = Haiku (mechanical), M = Sonnet (implement a specified card), L = Opus (spec, calibration,
  real-data audits, security review). In Claude Code the `.claude/agents/*` role files exist, but when they
  are not offered as agent types use a general-purpose agent with `model` set and paste the role rules.
- Every agent prompt must say: read AGENTS.md + the card; DoD = tests + `python3 -I tests/check_repo.py`
  + `python3 tools/sync_shared.py --check` + privacy grep + DEVLOG row + PR + `gh pr checks --watch` green;
  never merge; never edit plan/ (except docs-only architect cards); never use `git stash`
  (shared across worktrees); never touch user media.
- Gatekeeper (orchestrator) before merge: privacy grep on `gh pr diff`, look at any added delete/move/exec
  code, CI green (do not merge while CI is pending), then `gh pr merge N --squash --delete-branch`, update card.
- New cards with a measurable real-library target must say how to measure it (re-run A01/A02/A03 or the
  calibration protocol). A card that blocks release must name the release gate it blocks.
- Gotchas seen:
  - the session cwd can reset to $HOME (worktree creation then fails - `cd` into the repo);
  - rate limits/network drops stop agents (resume with SendMessage, work is saved); agents may leave
    long-running shells (check `ps` for stuck processes); "flaky" CI was a real exiftool-version bug
    (D11) - always find the root cause;
  - Debian ships exiftool 13.25 (text-only durations), ubuntu ffmpeg 8.0.1 cannot decode its own libopus;
    GitHub Actions container pulls can fail on Docker Hub rate limit (429) - rerun, not code;
  - **evals sandbox (bwrap):** local `claude plugin eval` needs a working bubblewrap sandbox plus
    `socat` (`bwrap`/`socat` installed user-level, outside the repo). Without it every Bash call dies
    with a bwrap/proc mount error and all cases look failed; check the sandbox first and record the
    environment (SO, `claude` version, sandbox ok). E-U1: evals run locally on demand via the
    `claude` CLI login (no `ANTHROPIC_API_KEY`), US$ 2 hard cap per invocation; the workflow is
    dispatch-only and runs model jobs on ubuntu-latest (free `check.sh` gate runs on 3 OS). The
    full core round on main is recorded in `plan/research/EVALS-CORE-FULL-RUN-373.md` (50
    cases; haiku 49/50, sonnet 43/50); failing cases #405-#409 were fixed by #411-#414 with
    targeted reruns, and the reasked rubric was made generic in #416/#421. Owner rule: claude
    models only as reviewer/spot-check, never to code or run evals; exception: the owner's
    2026-12-20 decision in #378 to run the full behavioural evals of media-sensitive and
    media-consolidate once before v1.0.0 (lifts the 2026-12-19 suspension for that run);
  - **ffmpeg git/snapshot builds:** `probe_ffmpeg_min` in `shared/check_prereqs.sh` now tests the
    `scale` filter capability `force_divisible_by` instead of parsing `N.N`; any build exposing
    the option passes (fixed by #371/#386), builds without it fail, and `N.N` is
    only kept for the human message. Synced to all six copies; `check_repo` exercises a fake
    ffmpeg;
  - **Line endings / CRLF:** `.gitattributes` exists since #370/#386: LF default for text, fixture
    media binary, `.bat`/`.cmd` CRLF. The doctor strips the trailing CR from `requirements.tsv`,
    and `check_repo` fails when a tracked `.sh`/`.tsv`/`.py` has CRLF in the index or the doctor
    JSON leaks `\r`; re-clone or renormalize a Windows checkout made before this if
    `git ls-files --eol` shows CRLF;
  - Dev Mac: default python3 is 3.15 (no onnxruntime wheel; media-sensitive venv uses /usr/bin/python3 3.9);
    `ffmpeg-full` (keg-only, `/opt/homebrew/opt/ffmpeg-full/bin/ffmpeg`, select with `MEDIA_CONVERT_FFMPEG`)
    has zscale/libvmaf/ocr; libplacebo needs Vulkan (failed). Model weights are in the user cache;
  - `gh issue view <N>` may fail on the deprecated Projects-classic GraphQL field; use
    `gh api repos/{owner}/{repo}/issues/<N>` for the body.

## 6. Commands
```bash
python3 -I plugins/<name>/tests/run_tests.py      # synthetic tests (dedup full suite ~20-30 min; fast slices in README)
python3 -I tests/check_repo.py                    # repo consistency + doctor + installer + skill/eval gates
python3 tools/sync_shared.py [--check]            # after editing shared/*
bash plugins/<name>/skills/<name>/scripts/check_prereqs.sh --json
claude plugin validate plugins/<name> && claude plugin validate .
bash tests/ci/evals-gate.sh                       # free structural eval gate (all 6 suites)
bash tests/ci/run.sh                              # CI body locally (doctor --install --yes --all + suites)
gh workflow run tests -f full_matrix=true         # full distro matrix (required for the release gate)
# privacy grep from AGENTS.md "Before committing" - must be empty
```

History of earlier sessions is in git log and in each plugin's `DEVLOG.md`.