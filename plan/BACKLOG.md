# BACKLOG - multi-agent plan (v3, 2026-12-10)

Start with HANDOFF.md (state, protocol, in-flight PRs). Every card below is self-contained: read its
`context:` pointers before coding. Real-library numbers are counts only; private notes stay outside the repo.

How to use: pick a card whose `deps` are done and whose `lane` is free, set `status: doing (agent, date)`,
work on branch `task/<ID>-<slug>` (own worktree), meet the DoD + AGENTS.md "Before committing",
open a PR, have `media-gatekeeper` review, then set `status: done (PR #)`.
Cards in the SAME lane touch the same files -> run them sequentially. Different lanes -> parallel.

Status vocabulary: `todo | doing (agent, date) | done (PR #)`. Every card MUST have one.
`files:` MUST be exact paths (no `plugins/*`). DoD MUST be falsifiable (command + expected).

Tiers: **S** = Haiku 5.5 (`media-chores`), **M** = Sonnet 5.5 (`media-implementer` / `media-researcher`),
**L** = Opus 5.5 (`media-architect` / `media-auditor` / `media-gatekeeper`).

Blocking user inputs (ask in pt-BR, record answers in DECISIONS.md):
- ~~U1 sample library location~~ - ANSWERED 2026-12-09, path in the private handoff (never in this repo)
- ~~U2 media-sensitive open decisions~~ - ANSWERED 2026-12-09, see DECISIONS.md

Decisions -> `plan/DECISIONS.md`. Risks -> `plan/RISKS.md`. Order -> `plan/ROADMAP.md`.
Merged Takeout+Apple pipeline -> `plan/PIPELINE-takeout-apple.md`. Research template -> `plan/research/TEMPLATE.md`.

## Lanes and order
```
done   : O10-O14, P01, T01-T05, X01, X02, X04, D01-D05, D09(by D02), D11, C01-C04, C06, S01-S03b, S09, O03, O05-O07, O09, O15
shared : X05 -> X03
dedup  : [A01 findings] -> D10 -> merge wip/media-dedup into main -> D06 -> D07
convert: A03 -> C05
sensitive: S08 -> S04 (user labels) -> S07 -> S05 -> S06
organize: A02 re-run (measure O10-O15)  -> O08 -> O01 -> O02 -> O04
consolidate: P01 -> [user decisions] -> P02 (needs dedup in main) -> P03
release: R01 per skill (after its last card + X03)
```

## shared lane
**T01 - canonical shared files + sync + consistency test** - tier S - deps: none - status: done (PR #1)
files: `shared/medialib.py`, `shared/check_prereqs.sh`, `tools/sync_shared.py`, `tests/check_repo.py`, copies in plugins
DoD: `python3 tools/sync_shared.py` copies shared files into every skill that lists them in
`shared/targets.json`; `python3 -I tests/check_repo.py` fails if copies differ, if a SKILL.md
name != folder or description > 1024 chars, if marketplace.json and README table disagree.

**T02 - doctor fixes** - tier M - deps: T01 - status: done (PR #5)
files: `shared/check_prereqs.sh`, `plugins/*/skills/*/scripts/requirements.tsv` (enumerated in targets.json)
DoD: every check starts with `command -v` (or is a real capability test); `heic-decode` decodes a
tiny generated HEIF; `--json` `notes` is a list and valid JSON without python3; `--print-install`
correct for brew/apt/dnf/pacman/zypper/apk (DOCTOR_PM simulation test in tests/check_repo.py);
SKILL.md of every skill tells the agent: run `--json`, show install command, ask, `--install --yes`.

**T03 - Linux CI matrix** - tier M - deps: T02 - status: done (PR #6; archlinux job red -> T04)
files: `.github/workflows/tests.yml`, `tests/ci/*.sh`
DoD: GitHub Actions runs doctor `--install --yes --all` then all plugin tests in containers
`debian:stable`, `ubuntu:latest`, `fedora:latest` (+RPM Fusion), `archlinux`, `alpine:latest`,
and on `macos-latest`; badge in README. Failures become cards, not skips.

**T04 - doctor on Arch: pacman provider prompt** - tier M - deps: T03 - status: done (PR #9)
files: `shared/check_prereqs.sh`, `tests/test_doctor.py`
DoD: archlinux:latest CI job green (provider named explicitly, DOCTOR_PM=pacman test).

**T05 - doctor: onnxruntime wheel per Python version** - tier M - deps: T04 - status: done (PR #21; scan.py interpreter re-exec has no automated test yet -> S05)
files: `shared/check_prereqs.sh`, `plugins/media-sensitive/skills/media-sensitive/scripts/requirements.tsv`, `tests/test_doctor.py`
DoD: on py3.15 (no wheel) doctor prints compatible interpreter + venv hint instead of `3.11+: latest`; matrix test py3.9/3.10/3.15 passes. Note: `thresholds.md` hint `3.11+: latest` is wrong for 3.15.

**X05 - medialib.tag(): explicit group order** - tier M - deps: none - status: todo
`tag()` returns the first key ending in the name in exiftool's key order, so text-vs-numeric variants differ by exiftool
version (D11: Debian 13.25 only emits text `Matroska:Duration`). Give callers an explicit group priority + typed parse
(number / "N s" / "[H:]MM:SS.f"); test with rows captured from exiftool 13.25 and 13.6x.

## consolidate lane (orchestrator skill, user request 2026-12-10)
**P01 - media-consolidate spec** - tier L - deps: none - status: done (PR #36, plugins/media-consolidate/SPEC.md; user decisions P-U1..U4 in DECISIONS.md - SPEC section 11 defaulted P-U1 to copy: P02 must follow DECISIONS)
New skill `media-consolidate`: one entry point that runs repair -> dedup -> organize -> sensitive -> convert
(order from plan/PIPELINE-takeout-apple.md) with a USER CHECKPOINT between stages (each stage = scan -> show
summary/report -> ask -> apply; never auto-applies). Spec: `plugins/media-consolidate/SPEC.md` - stage contracts
(inputs/outputs of each skill's plan.json/journal), resumable state file (`consolidate.json`: stage, plan paths,
journals, decisions), skip/re-run a stage, sibling-skill discovery (installed side by side in any client; refuse with
install hint if missing), doctor aggregation (one combined `--json`), global safety (sources read-only, working area,
`*.photoslibrary`, --min-age, free space), full undo order (reverse stages), what the agent asks the user per stage.
**P02 - implementation** - tier M - deps: P01, D06 merge of media-dedup to main - status: todo
`scripts/consolidate.py` (state machine, no media logic of its own - only calls sibling scripts), SKILL.md, tests with
a synthetic Takeout+Apple dump end to end (each stage applied + full undo round trip), README pt-BR, registration.
**P-gaps from the P01 spec (file as cards / issues):**
- G1 organize plan.json has no schema key (add `schema: 1`, check in consolidate).
- G2 convert scan has no skip list for `_sensivel/`, `_duplicados/`, `media-convert-backup/` (add default excludes).
- G3 organize apply.py applies by default (make `--dry-run` default + `--apply`, like the other skills; update docs/tests).
- G4 Takeout Live motion without ContentIdentifier not paired by organize gets a different name -> N4b/S09 lose the pairing (fixture in P02; fix in organize pairing).
- G5 no exclude list for `repair-first` files across skills (shared `--exclude-list FILE`).
**P03 - audit on the real library** - tier L - deps: P02, A01-A03 - status: todo

## dedup lane (branch wip/media-dedup has scan.py/simlib.py only; nothing in main yet)
**D01 - keeper ranking + determinism** - tier L (spec) then M - deps: T01 - status: done (PR #2)
files: `plugins/media-dedup/skills/media-dedup/scripts/scan.py`
DoD: rank = reference > pixels > bit depth > camera original (not re-encoded) > codec class
(lossless/original codec before re-encode) > bitrate only within the same codec > Live Photo >
metadata richness > older capture > path (lexicographic) - no "first found"; same input order
-> same plan bytes (test runs scan twice).

**D02 - verification thoroughness** - tier L - deps: D01 - status: done (PR #23 -> wip; open risks in references/thresholds.md: audio window-NCC margin tight, edits between check points, featureless bursts)
files: `plugins/media-dedup/skills/media-dedup/scripts/simlib.py`, `plugins/media-dedup/skills/media-dedup/scripts/scan.py`, `plugins/media-dedup/tests/calibrate.py`
DoD: images compared at up to 512 px; videos verified at all informative points (10..90 %) with
time alignment (native frame rate window + exact instant, already in wip) and decoded-audio
comparison when both have audio; thresholds re-calibrated SEPARATELY on synthetic vs real photos
(synthetic must never loosen real thresholds; worst SAME synthetic 19.42 recorded); results summarised without names in DEVLOG.
Note: open anomaly `worst SAME max_tile 19.42 > 10` on synthetic - investigate before closing.

**D03 - apply.py / undo.py** - tier M - deps: D02 - status: done (PR #25; plan schema 2 with sha manifest; group-level refusals)
files: `plugins/media-dedup/skills/media-dedup/scripts/apply.py`, `plugins/media-dedup/skills/media-dedup/scripts/undo.py`
DoD: moves non-keepers WITH sidecars and Live Photo partner to `QUARANTINE/<relative path>`
(default `_duplicados/` next to each root), never reference files, SHA-256 verified, journal +
mapping.csv, refuses stale plans (size/mtime/sha) and `*.photoslibrary`, idempotent, undo restores.

**D04 - synthetic test suite** - tier M - deps: D03 - status: done (PR #27; 178 checks, 21 cases)
files: `plugins/media-dedup/tests/run_tests.py`
DoD: fixtures: exact copy, re-encode, resize, HEIC vs JPEG, EXIF-rotated, VP9 re-encode of video,
time-shifted video, trimmed video (related only), burst pair (related only), crop, B&W, brightness,
local edit (related only), WhatsApp resend, same-first-seconds-different-content, Live Photo pair, sidecars, reference folder; apply/undo round trip.

**D05 - docs** - tier M (SKILL.md, references) + S (README, marketplace, plugin.json) - deps: D04 - status: done (PR #29)
files: `plugins/media-dedup/skills/media-dedup/SKILL.md`, `plugins/media-dedup/skills/media-dedup/references/thresholds.md`, `plugins/media-dedup/skills/media-dedup/references/keeper.md`, `plugins/media-dedup/README.md`
DoD: SKILL.md workflow (plan, review report.html, apply, undo), references/thresholds.md,
references/keeper.md; README pt-BR; plugin registered and validated (`claude plugin validate`).

**D11 - VP9 re-encode flips same->different on debian CI (flaky)** - tier L - deps: D04 - status: done (PR #31; root cause: exiftool 13.25 text-only Matroska:Duration -> duration 0; deterministic fixtures + repeat check)
Same ffmpeg 7.1.6 passed on PR #27 and failed on PR #29 (VP9 fixture: expected same, got different). Find whether the
fixture encode is nondeterministic (libvpx threads/row-mt) or the verdict sits on a threshold edge; a real re-encode must
never be borderline. Fix the root cause (deterministic fixture AND margin report), add a repeat-N test.

**D12 - dedup performance without losing thoroughness** - tier M (L review) - deps: A01 - status: todo
files: `plugins/media-dedup/skills/media-dedup/scripts/scan.py`, `simlib.py`, tests
context: A01 full scan of ~124k files took ~13 h; a 9k-file sub-scan > 1 h. Hash phase uses a ThreadPoolExecutor,
so ffmpeg runs in parallel but the pure-Python DCT/pHash and tile/audio math are GIL-bound (one core); the
verification phase (same_video / image verify per candidate pair) is fully sequential.
DoD: ProcessPoolExecutor (spawn-safe) for hashing AND for verifying candidate pairs; deterministic merge order
(plan bytes identical to the sequential run - test); persistent cache reused across runs (skip unchanged files by
size+mtime+sha); report per-phase timings in summary; no threshold/algorithm change; measure speed-up on a
synthetic 2k-file library and on A01's sub-scan.
Same idea later for organize (exiftool batching already parallel?) and sensitive/convert per-file loops (X03).

**D06 - 10+ improvement loops** - tier M (researcher + implementer pairs) - deps: D05 - status: todo
files: `plugins/media-dedup/DEVLOG.md`, `plugins/media-dedup/tests/run_tests.py`
DoD: valid loop = primary source + licence + gap + change + test (counter in check_repo.py); confront with: Czkawka/similario (MIT), vid_dup_finder_lib, vPDQ/PDQ (BSD), imagededup
(Apache), Video Duplicate Finder (AGPL: ideas only), dupeGuru, fclones, Immich & Apple Photos
keeper rules, PhotoSweeper UX. Lane closes at 10 valid loops.

**D07 - metadata merge (opt-in)** - tier L spec, M impl - deps: D06 - status: todo
files: `plugins/media-dedup/skills/media-dedup/scripts/apply.py`, `plugins/media-dedup/skills/media-dedup/scripts/undo.py`
DoD: when a non-keeper has capture date/GPS the keeper lacks, `apply.py --merge-metadata` writes
them to the keeper's XMP sidecar (never into the media file), journaled and undoable.

**D08 - re-run post-fix + audit run2** - tier M - deps: D02 - status: superseded by A01 (real-library audit on the fixed code)
files: `plugins/media-dedup/tests/calibrate.py`, `plugins/media-dedup/DEVLOG.md`
DoD: re-run with fixed binary (native-rate window) on same sample library, publish delta vs run1 (111 vs 100 groups, 49 lost pairs explained), contact sheets for >=20 groups + >=20 related, FP/FN -> new cards. Unblocks A01.

**D09 - video coverage + decoded audio** - tier M - deps: D02 - status: done by D02 (PR #23: all points 10-90 %, decoded audio; blind spot documented in thresholds.md)
files: `plugins/media-dedup/skills/media-dedup/scripts/simlib.py`
DoD: `trimmed/shifted/VP9/H264` suite passes; `related` never promoted to `same`; audio hash compared when both have audio; short-event-in-long-video blind spot measured.

**D10 - tiled HEIC + EXIF + thumbs parity** - tier M - deps: D02 - status: todo
context: D02 replaced the verify decode with a two-stage RGB48 decode (simlib.py); check the THUMBNAIL path in report.html uses the same decode and orientation (EXIF 1-8, display matrix).
files: `plugins/media-dedup/skills/media-dedup/scripts/simlib.py`, `plugins/media-dedup/skills/media-dedup/scripts/scan.py`
DoD: same decode path for hash/verify/thumb (tiled HEIC iPhone + EXIF 1-8 + rotation matrix render identically in plan and report.html).

## convert lane (design in SPEC.md + DECISIONS.md)
**C01 - spec** - tier L - deps: T01 - status: done (PR #7). Output: `plugins/media-convert/SPEC.md` with decision table (keep / remux / re-encode / never touch), profiles, metadata-parity allowlist, HDR rules.
**C02 - probe + decision engine (read-only plan)** - tier M - deps: C01 - status: done (PR #11).
files: `plugins/media-convert/skills/media-convert/scripts/scan.py`, `plugins/media-convert/skills/media-convert/scripts/convlib.py`

**C03 - converter with metadata parity gate** - tier M - deps: C02 - status: done (PR #14, with follow-ups moved to C06)
files: `plugins/media-convert/skills/media-convert/scripts/apply.py`, `plugins/media-convert/skills/media-convert/scripts/undo.py`, `plugins/media-convert/skills/media-convert/scripts/parity.py`
DoD (as built): FAIL if exiftool diff loses non-allowlisted tags; keep rotation, file dates, Apple Keys; temp file + verify + atomic replace via backup (reuse media-repair `replace_original.py` logic).

**C06 - parity follow-ups (from C03)** - tier L review + M impl - deps: C03 - status: done (PR #22; interlaced->HEVC refused as V6; ubuntu ffmpeg 8.0.1 cannot decode own libopus -> #17 skipped there)
files: `plugins/media-convert/skills/media-convert/references/parity-allowlist.tsv`, `plugins/media-convert/skills/media-convert/scripts/apply.py`, `plugins/media-convert/skills/media-convert/scripts/parity.py`
DoD: L-tier review of allowlist (shrink `always`), `field_order` HEVC interlaced, `--extract-bitmap-subs` implemented or removed, `apple_playable` gate (swift or skip with reason), fixtures #6/#7/#11/#17 green, GPS/Keys from AVI/MKV covered, rotation 90/270 fixed.

**C07 - Live Photo protection without ContentIdentifier (user request 2026-12-10)** - tier M - deps: C06 - status: done (PR #37; Samsung tag names unverified on real files)
New never-touch rule N4b: a video <= 4.0 s (allow 4.5 s for rounding) with a same-stem still (jpg/jpeg/heic/heif, incl.
Takeout `(n)`/`Copy of` variants) in the same folder, OR whose Takeout JSON/metadata marks it as a motion photo, is never
remuxed/re-encoded even when Keys:ContentIdentifier was stripped (Google Takeout exports Live motion as MP4). DoD:
fixtures MP4 3 s + same-stem JPG without CI -> never; 3 s MP4 alone -> normal rules; 10 s MP4 + same-stem JPG -> normal.

**C04 - quality report** - tier M - deps: C06 - status: done (PR #26; left for C05: README pt-BR, report.html quality section, broken-colour-matrix test; severe floors WARN per D4)
files: `plugins/media-convert/skills/media-convert/scripts/apply.py` (`quality_hook`), `plugins/media-convert/skills/media-convert/references/quality.md`
DoD: SSIM/PSNR/VMAF as warnings (thresholds with primary source, `~6 VMAF ~= 1 JND` replaced); `quality_hook` returns ok/warn/fail (not `not_run`); sampled-segments rule superseded by SPEC §5.2 full-length default + `--quality-sample` + resume; E1 `size_grew` WARN / >2.0 review + `--accept-growth` tested.

**C05 - tests, docs, 10+ loops** - tier M/S - deps: C04 - status: todo
files: `plugins/media-convert/tests/run_tests.py`, `plugins/media-convert/skills/media-convert/references/profiles.md`, `plugins/media-convert/skills/media-convert/references/decision-table.md`, `plugins/media-convert/DEVLOG.md`
DoD: confront HandBrake presets, Tdarr, Unmanic, FileFlows, ffmpeg wiki; valid-loop rule as D06; README pt-BR; docs `profiles/decision-table/hdr` complete.

## sensitive lane (plan in HANDOFF §7 + DECISIONS.md; research S01 done)
**S01 - model spike (research only)** - tier M researcher + L review - deps: none - status: done (PR #4)
files: `plan/research/S01-sensitive-models.md`
DoD: comparison of local classifiers (licence, size, ONNX availability, CPU speed, reported
accuracy, bias notes), weight hashes and download URLs; recommendation (NudeNet 320n + CLIP B/32 + AdamCodd fallback). No code in plugins/.

**S02 - scan pipeline + models** - tier M - deps: S01 - status: done (PR #8; second opinion = AdamCodd ViT, LAION conversion deferred)
files: `plugins/media-sensitive/skills/media-sensitive/scripts/scan.py`, `plugins/media-sensitive/skills/media-sensitive/scripts/frames.py`, `plugins/media-sensitive/skills/media-sensitive/scripts/classify.py`, `plugins/media-sensitive/skills/media-sensitive/scripts/models.json`
**S03 - apply dispositions + undo + purge** - tier M - deps: S02 - status: done (PR #10)
files: `plugins/media-sensitive/skills/media-sensitive/scripts/apply.py`, `plugins/media-sensitive/skills/media-sensitive/scripts/undo.py`
**S03b - capture date in sensitive scan** - tier M - deps: S03 - status: done (PR #12)
files: `plugins/media-sensitive/skills/media-sensitive/scripts/scan.py`
DoD: records capture date with organize priority (XMP > Takeout JSON > EXIF > QuickTime > filename) via medialib/shared helper; `apply.py --disposition move` files under `YYYY/`; `move_file` uses link+unlink or O_EXCL (no `os.rename` overwrite).
**S02b - real-model validation (benign only)** - tier M - deps: S03 - status: done (PR #13)
files: `plugins/media-sensitive/tests/run_tests.py`
DoD (as built): 37 checks with mocked classifier + synthetic edge cases; NOT verified: positives, int8 drift, real photos, HEIC (skips without weights).

**S04 - calibration on user labels** - tier L - deps: S02b - status: todo
files: `plugins/media-sensitive/skills/media-sensitive/references/thresholds.md`, `plugins/media-sensitive/tests/run_tests.py`
DoD: scan (read-only, blurred report) -> user-filled labelling CSV -> tune `det_core/det_body/clip` from ROC by skin-tone/scenario (replace provisional 0.60/0.85/0.50/0.30); agents never view images; no downloaded NSFW datasets (CSAM rule); 2-frames rule justified by curve, not constant.

**S05 - docs + 10+ loops** - tier M/S - deps: S04 - status: todo
files: `plugins/media-sensitive/skills/media-sensitive/references/privacy.md`, `plugins/media-sensitive/skills/media-sensitive/references/ethics-limits.md`, `plugins/media-sensitive/DEVLOG.md`
DoD: privacy/ethics enforced by tests (stop-and-report path, blurred default, no age estimation, temp-frame deletion); 10 valid loops; README pt-BR.

**S08 - media-sensitive: group by capture** - tier M - deps: O06, O15 - status: todo
files: `shared/medialib.py` (move the O06/O15 unit builder from organize scan.py), `plugins/media-organize/skills/media-organize/scripts/scan.py`, `plugins/media-sensitive/skills/media-sensitive/scripts/scan.py`, both tests
context: references/grouping.md in media-organize; S09 exclusion must still run before grouping/decoding.
media-sensitive scan.py has its own stem grouping with the weakness fixed by O06 in organize; move the O06
capture-unit builder into shared/medialib.py (or reuse it) so sensitive dispositions never drag an unrelated
same-stem file along. DoD: O06 grouping fixtures pass in media-sensitive too.

**S09 - never analyse Live Photo / HEIC (user rule 2026-12-10)** - tier M - deps: none - status: done (PR #34; fail-closed exclusion before any decode)
scan.py excludes every Live Photo unit (still + motion, by ContentIdentifier or pairing) and every HEIC/HEIF file
before any decode/model/thumbnail; reported as excluded with counts; apply/undo refuse them; SKILL.md + README state
the rule. DoD: fixtures (HEIC, JPG+MOV Live pair, HEIC Live pair, plain JPG/MP4) -> only plain files analysed;
mock classifier never receives excluded frames (assert call log).

**S06 - agent-assisted tie-break (opt-in)** - tier L spec, M impl - deps: S04 - status: todo
files: `plugins/media-sensitive/skills/media-sensitive/scripts/scan.py` (`--export-review`), `plugins/media-sensitive/skills/media-sensitive/SKILL.md`
DoD: `--export-review` writes 384px hit frames + `review_queue.json`; host vision writes `agent_verdicts.json` (adult|not_adult|abstain + confidence + model id); OFF by default; remote-model consent per run; verdicts only suggest, never apply; `abstain`/refusal keeps `review`; minor concern -> STOP per ethics-limits; temp deleted; test with fake verdicts file.

**S07 - dense sampling + quant drift** - tier M - deps: S04 - status: todo
files: `plugins/media-sensitive/skills/media-sensitive/scripts/frames.py`, `plugins/media-sensitive/skills/media-sensitive/scripts/classify.py`
DoD: `scan --dense N/s` with documented cap; fp32 vs fp16 vs int8 cosine/parity (1e-4 on synthetic embeddings) measured; pad-to-square vs centre-crop tested; CoreML EP stays off by default.

## organize lane
**O01 - integrate dedup + doctor** - tier M - deps: T02, D03 - status: todo
files: `plugins/media-organize/skills/media-organize/scripts/recover_dates.py`, `plugins/media-organize/skills/media-organize/SKILL.md`
DoD: `recover_dates.py --search` accepts a media-dedup plan.json to reuse matches (today only DIR); SKILL.md pipeline order dedup -> organize documented in both skills.

**A02 baseline (2026-12-09, real library, read-only):** 124k files / 139 GB scanned in 10.5 min, 540 MB peak,
no crash; 87.5% ok / 11.5% low / 1% undated; `_revisar` 12.5%; `--min-age` whole-group skip verified on real data.
39 hand-checked samples: 12 wrong AND silent -> cards O05-O08 below (counts only; private notes outside repo).
Re-run A02 after O05+O06+O07 and compare.

**O05 - Google download name variants** - tier M - deps: none - status: done (PR #24; real-library DoD metrics pending A02 re-run)
`N_YYYYMMDD_HHMMSS_HEX8`, `Copy of N_...`, `..._HEX8(n)` fall to the generic local-time pattern -> ~9.5% of
groups silently shifted by the tz offset (also override correct XMP/Takeout via consensus). Match the Google
pattern anywhere in the stem (+ optional `(n)`) as UTC; never use it as "device wrote local time" evidence.
files: `shared/medialib.py` (+sync), organize tests. DoD: 3 fixtures above plan to XMP/UTC->local; A02 re-run:
0 Google-shaped names with source device-local; same-SHA date disagreement < 1% (baseline 11.8%).

**O06 - group by capture, not by stem** - tier L spec, M impl - deps: none - status: done (PR #28; references/grouping.md; real-library metric pending A02 re-run)
54% of multi-file groups mix different captures (reused camera counters HEIC+MP4, HEIC/JPG+PNG; Live-ID chaining
after stem grouping). Same stem + different Live ID -> separate groups; no transitive Live-ID merge; each file keeps
its own Takeout JSON. files: organize `scan.py`, tests. DoD: fixtures plan separately, 0 orphan JSON; A02 re-run 0 mixed groups.

**O07 - consensus independence + OffsetTimeOriginal + Takeout semantics** - tier L spec, M impl - deps: O05 - status: done (PR #30; real-library metric pending A02 re-run)
Same-origin sources = one vote (EXIF DTO/CreateDate/XMP-in-file; QuickTime raw/name-derived); apply
OffsetTimeOriginal to UTC sources; EXIF without offset -> Takeout photoTakenTime is wall clock stored as UTC.
files: `shared/medialib.py`, `references/date-sources.md`, tests. DoD: travel-offset, wall-clock-as-UTC and
DTO+CreateDate-vs-XMP fixtures; A02 re-run: tz-conflict reviews -60%, no new silent shifts.

**O08 - scan performance + summary privacy** - tier M - deps: O10-O14 merged - status: todo
files: `plugins/media-organize/skills/media-organize/scripts/scan.py`, tests
Also: remove the whole-group `g not in review` membership test (A02b: still quadratic), mask real filenames in summary WARNING lines, time an idle-machine run (A02b timing was under contention).
Three quadratic list-membership checks (one ~55 s at 124k). Use id sets. DoD: synthetic 60k groups / 20k young
files phase < 2 s; plan byte-identical.

**O02 update (from A02):** this export has no truncated JSON names; instead JSONs/Live partners live in the OTHER
Takeout part (20.7%): match across `Takeout */<service>/<album>/` or warn with counts; recognise
`-editada/-edited/-editado` (suggest original's date only); album `metadados.json` is not an orphan sidecar;
warn on XMP without media; summary must not print real filenames in its WARNING lines.
**U3 answered 2026-12-09:** WhatsApp images whose EXIF time = WA counter -> name `YYYY-MM-DD_000000_NNNN` (order by WA counter), flag "invented time" in the report, stays in the year folder (not `_revisar`). Card O09 (tier M, deps O05): done (PR #32). User 2026-12-10: HHMM reading ONLY (minutes-since-midnight removed in the O10 commit).

**A02b re-audit (2026-12-10, after O05-O07, before O09):** wrong+silent in the 39 baseline samples 12 -> 0; ok 87.5% -> 90.9%;
_revisar 12.5% -> 9.2%; consensus overrides 10,925 -> 84; mixed-capture units 54% -> 0; Google device-local 5,749 -> 21.
Targets: O05 NOT met (21 variants left), O06 met, O07 NOT met (tz reviews -36%: 2,978 are one WhatsApp 1 h class;
11 newly silent same-SHA pairs). New cards O10-O15 below. Re-run A02 after them.

**O10 - WhatsApp date anchoring** - tier L - deps: O09 - status: done (PR #35; real metric pending A02 re-run)
WhatsApp filename date is the anchor (its EXIF time is invented, not a clock): a sidecar > 1 day from it -> review;
no best guess may fall off the filename day (midnight-crossing sidecars moved 10 to the previous day silently); settle the
1 h sidecar/EXIF DST-season class (2,978 reviews) using the filename date. DoD: fixtures midnight, DST 1 h, >1 day;
A02 re-run: 0 silent swaps, the 11 same-SHA pairs no longer silent.
**O11 - UTC filename patterns are never device-local** - tier M - deps: none - status: done (PR #35; real metric pending A02 re-run)
Unix-timestamp (and PXL) names: compare QuickTime raw with the name AFTER UTC conversion; `device_local` needs a
non-UTC pattern. DoD: Unix + PXL fixtures (fail on current code); 18 real units no longer reviewed for this.
**O12 - OffsetTimeOriginal "Z"** - tier M - deps: none - status: done (PR #35; real metric pending A02 re-run)
"Z" = camera clock is UTC -> convert to local (GPS-derived offset, else --tz); never parse as +00:00 local (would turn
328 visible reviews into silent 3 h shifts). DoD: exiftool fixture with Z + GPS.
**O13 - best guess for ambiguous Takeout** - tier M - deps: none - status: done (PR #35; real metric pending A02 re-run)
Best guess stays on the camera clock; decide (spec) whether an exact quarter-hour diff with JSON geo is travel -> ok.
DoD: +4 h and -8 h fixtures; 41 real units no longer misleading.
**O14 - Google name variants residue** - tier M - deps: none - status: done (PR #35; real metric pending A02 re-run)
Double counters `(n)(m)` and `.N` suffix. DoD: added to O05 fixtures; 0 Google-shaped device-local.
**O15 - Live pairing tolerance + same-folder copies** - tier M - deps: none - status: done (PR #33; real metric pending A02 re-run)
Equal Live ID: accept video starting up to ~4 s before the still; when copies share an ID, pair one still with one video
by name/counter. DoD: 151 over-split pairs -> ~0, mixed captures stay 0. (scan.py pair_atoms, grouping.md)
O08 (perf) also: drop the whole-group `g not in review` membership test; mask real filenames in summary WARNING lines.

**O03 - preserve `.nsfw` marker** - tier M - deps: O01 - status: done (PR #15; exception: built before O01, re-verify on O01 merge; `_sensivel/_quarentena/` always skipped)
files: `plugins/media-organize/skills/media-organize/scripts/scan.py`, `plugins/media-organize/skills/media-organize/scripts/apply.py`
DoD: scan/apply keep `<name>.nsfw.<ext>` (and on sidecars/Live partner) when renaming; test added (12 checks).

**O02 - locale folders + Takeout real-export checks** - tier M - deps: O01 - status: todo
files: `plugins/media-organize/skills/media-organize/scripts/scan.py`, `plugins/media-organize/tests/run_tests.py`
DoD (updated by A02): JSON / Live partner found in the OTHER Takeout part by album-relative path (`Takeout */Google Fotos/<album>/`), or a summary warning with counts; `-editada/-edited/-editado` copies suggest the original's date only; album `metadados.json` is not an orphan sidecar; warning on XMP without media; summary WARNING lines never print real filenames; locale folder names (pt-BR/en Moments style) parsed only as weak evidence. All with fixtures. Real-library check: A02 re-run counts (20.7 % of Takeout media had their JSON in the other part).

**O04 - Apple Photos osxphotos guide** - tier S - deps: O02 - status: todo
files: `plugins/media-organize/skills/media-organize/references/apple-photos.md`
DoD: export -> fix -> re-import guide (Export Unmodified Original + XMP vs `osxphotos export`), with XMP-loss test.

## audits (read-only on user data)
**A00 synth audit (no U1)** - tier M - status: obsolete (every skill now has a synthetic end-to-end suite in CI)
files: per-skill `tests/run_tests.py`
DoD: fixtures-only gate that unblocks lanes without the sample library.
**A01 dedup audit** - tier L - deps: D05 - status: doing (2026-12-10, read-only; outputs scratchpad audit-A01, results -> new D-cards)
files: `DEDUP_PLAN/report.html` (user library, read-only)
DoD: full scan, sample >= 20 groups and >= 20 related pairs visually, measure files/GB/time, list FP/FN -> new cards.
**A03 must also count** Takeout/Apple short MP4/MOV motion parts that lost Keys:ContentIdentifier (same-stem still present) and confirm N4/N4b classify them never-touch.
**A02 organize audit** - tier L - deps: none - status: baseline + A02b done (see notes above); next re-run after O10-O14
DoD: re-run on current main, compare with A02b table (silent-wrong samples, ok %, review %, Google device-local, same-SHA disagreement, mixed-capture units, Live over-split 151), propose cards. Reuse the analysis scripts in the private audit folder.
**A03 convert audit** - tier L - deps: C07 - status: todo
DoD: as A01 for CRF 18/20, GPS/Keys in Photos/Google Photos, FileCreateDate Linux, HDR10 round-trip.

## cross-cutting
**X01 Photos-library guard in code** - tier M - deps: none - status: done (PR #20)
files: `plugins/media-repair/skills/media-repair/scripts/replace_original.py`, every `scripts/apply.py`
DoD: refuses paths inside `*.photoslibrary`, test injects path and verifies REFUSED + nothing touched.
**X02 client matrix** - tier S - deps: T01 - status: done (PR #18)
files: `install.sh`, `README.md`
DoD: table client -> folder -> verify command -> result; README claims only verified; `npx skills add` / Gemini path / `Muse` resolved or marked unverified.
**X03 shared cache + whole-group skip** - tier M - deps: T01 - status: todo
files: `shared/medialib.py` (cache `sqlite(path,size,mtime,sha,tool_versions)`), `plugins/*/skills/*/scripts/scan.py`
DoD: dedup/organize/sensitive/convert reuse hashes; `--min-age`/placeholder skips whole Live Photo/sidecar unit (partial-group test fails if split).
**X04 installer + install-docs correctness (6-agent validation 2026-12-09)** - tier S/M - deps: T01 - status: done (PR #19; Cursor/Copilot paths still to verify against their docs)
files: `install.sh`, `README.md`, `plugins/*/.claude-plugin/plugin.json`, `.claude-plugin/marketplace.json`
DoD: README versions match plugin.json (sensitive 0.2.0, convert apply/undo exist); every plugin README has install line `/plugin install <name> --marketplace romualdoag/romualdoag-public-skills`; `--dir` table lists Cursor (`.cursor/skills/`, `~/.cursor/skills/`) + VSCode Copilot (`.github/skills/`, `~/.copilot/skills/`), `Muse` marked unverified; codex/agents same-folder note + no legacy `~/.codex/skills` by default; `detect codex` unified with `~/.agents`; dry-run prefixes `[dry-run]` on `removed`/`old copy`; `--skill` unknown errors exit != 0; `--dir` normalized before dedup; backup timestamp collision-proof; `--uninstall` documented as move-to-backup with purge path; manual `cp -R` warns about silent merge (prefer `--force`); Gemini/`npx` stay `unverified` until functional test (X02). From X02: BUG `--agent X --dir D` also writes into X's home folder - `--dir` must be the only target; `$HERMES_HOME` unverified; optional `hermes:project` -> `<project>/.hermes/skills/`.
**X06 - migrate backlog to GitHub Issues + Project (user approved 2026-12-10)** - tier M - deps: in-flight PRs merged - status: todo
Every open card -> one public Issue (title `<ID> - <title>`, body = context/files/DoD, labels `tier:S|M|L`,
`lane:<lane>`, `status` via Project column); Project board columns Todo / In progress / In review / Done.
Then: delete plan/BACKLOG.md (keep DECISIONS/RISKS/ROADMAP/SPECs/research in repo), HANDOFF + AGENTS point to the
board, agents use `gh issue view N` and PRs say `Closes #N`; never edit status files. Privacy: issue text must pass
the same grep (no names/paths/real data). Needs `gh auth refresh -s project` by the user (Projects v2 scope).

**R01 release gate** - tier L (`media-gatekeeper`) - deps: last card of each skill + X01 + X03 + X04 - status: todo
files: per skill `tests/run_tests.py`, `.claude-plugin/marketplace.json`, `README.md`
DoD per skill: tests green + `claude plugin validate` (where applicable) + privacy grep (staged+untracked+binary) empty + DEVLOG/README/HANDOFF updated + gatekeeper APPROVE recorded in PR + `security-audit` pass (required before public release).
