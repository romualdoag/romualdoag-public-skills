# BACKLOG - multi-agent plan

How to use: pick a card whose `deps` are done and whose `lane` is free, set `status: doing (agent, date)`,
work on branch `task/<ID>-<slug>` (own worktree), meet the DoD + AGENTS.md "Before committing",
open a PR, have `media-gatekeeper` review, then set `status: done (PR #)`.
Cards in the SAME lane touch the same files -> run them sequentially. Different lanes -> parallel.

Tiers: **S** = Haiku 5.5 (`media-chores`), **M** = Sonnet 5.5 (`media-implementer` / `media-researcher`),
**L** = Opus 5.5 (`media-architect` / `media-auditor` / `media-gatekeeper`).

Blocking user inputs (ask in pt-BR, record answers in HANDOFF.md "Decisions"):
- ~~U1 sample library location~~ - ANSWERED 2026-12-09, path in the private handoff (never in this repo)
- ~~U2 media-sensitive open decisions~~ - ANSWERED 2026-12-09, see HANDOFF section 8

## Lanes and order
```
shared : T01 -> T02 -> T03 -> T04                        (everything else syncs after T01)
dedup  : D01 -> D02 -> D03 -> D04 -> D05 -> D06 -> D07
convert: C01 -> C02 -> C03 -> C04 -> C05
sensitive: S01 (research, parallel now) -> S02 -> S03 -> S04 -> S05 -> S06
organize: O01 -> O03 -> O02
audits : A01 (after D04 + U1), A02 (after O01 + U1), A03 (after C04 + U1)
release: R01 per skill (after its last card)
```

## shared lane
**T01 - canonical shared files + sync + consistency test** - tier S - deps: none - status: done (PR #1)
files: `shared/medialib.py`, `shared/check_prereqs.sh`, `tools/sync_shared.py`, `tests/check_repo.py`, copies in plugins
DoD: `python3 tools/sync_shared.py` copies shared files into every skill that lists them in
`shared/targets.json`; `python3 -I tests/check_repo.py` fails if copies differ, if a SKILL.md
name != folder or description > 1024 chars, if marketplace.json and README table disagree.
Canonical medialib = media-organize's current copy; canonical doctor = current wip version.

**T02 - doctor fixes** - tier M - deps: T01 - status: done (PR #5)
files: `shared/check_prereqs.sh`, `plugins/*/skills/*/scripts/requirements.tsv`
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
pacman stops at "2 providers for jack" even with --noconfirm in CI; name the provider explicitly
(e.g. add `pipewire-jack` or `jack2` to the pacman ffmpeg package list) and add a DOCTOR_PM=pacman test.
DoD: archlinux:latest CI job green.

**T05 - doctor: onnxruntime wheel per Python version** - tier M - deps: T04
Python 3.15 (default here) has no onnxruntime wheel; doctor must detect this and suggest a compatible
interpreter (e.g. system 3.9 / brew python@3.12) + a venv, instead of "3.11+: latest".

## dedup lane (branch wip/media-dedup has scan.py/simlib.py/doctor)
**D01 - keeper ranking + determinism** - tier L (spec) then M - deps: T01 - status: done (PR #2)
files: `plugins/media-dedup/skills/media-dedup/scripts/scan.py`
DoD: rank = reference > pixels > bit depth > camera original (not re-encoded) > codec class
(lossless/original codec before re-encode) > bitrate only within the same codec > Live Photo >
metadata richness > older capture > path (lexicographic) - no "first found"; same input order
-> same plan bytes (test runs scan twice).

**D02 - verification thoroughness** - tier L - deps: D01 - status: doing - note: calibrate.py on synthetic patterns gives worst SAME max_tile 19.42 > 10 - investigate first
files: `simlib.py`, `scan.py`, `tests/calibrate.py`
DoD: images compared at up to 512 px; videos verified at all informative points (10..90 %) with
time alignment (native frame rate window + exact instant, already in wip) and decoded-audio
comparison when both have audio; thresholds re-calibrated (`tests/calibrate.py` on synthetic +
real photos, results summarised without names in DEVLOG).

**D03 - apply.py / undo.py** - tier M - deps: D01
files: `scripts/apply.py`, `scripts/undo.py`
DoD: moves non-keepers WITH sidecars and Live Photo partner to `QUARANTINE/<relative path>`
(default `_duplicados/` next to each root), never reference files, SHA-256 verified, journal +
mapping.csv, refuses stale plans (size/mtime) and `*.photoslibrary`, idempotent, undo restores.

**D04 - synthetic test suite** - tier M - deps: D03
files: `plugins/media-dedup/tests/run_tests.py`
DoD: fixtures: exact copy, re-encode, resize, HEIC vs JPEG, EXIF-rotated, VP9 re-encode of video,
time-shifted video, trimmed video (related only), burst pair (related only), crop, B&W, brightness,
local edit (related only), Live Photo pair, sidecars, reference folder; apply/undo round trip.

**D05 - docs** - tier M (SKILL.md, references) + S (README, marketplace, plugin.json) - deps: D04
DoD: SKILL.md workflow (plan, review report.html, apply, undo), references/thresholds.md,
references/keeper.md; README pt-BR; plugin registered and validated.

**D06 - 10+ improvement loops** - tier M (researcher + implementer pairs) - deps: D05
Confront with: Czkawka/similario (MIT), vid_dup_finder_lib, vPDQ/PDQ (BSD), imagededup
(Apache), Video Duplicate Finder (AGPL: ideas only), dupeGuru, fclones, Immich & Apple Photos
keeper rules, PhotoSweeper UX. One DEVLOG row + one test per loop.

**D07 - metadata merge (opt-in)** - tier L spec, M impl - deps: D06
DoD: when a non-keeper has capture date/GPS the keeper lacks, `apply.py --merge-metadata` writes
them to the keeper's XMP sidecar (never into the media file), journaled and undoable.

## convert lane (design in HANDOFF section 4)
**C01 - spec** - tier L - deps: T01 - status: done (PR #7; user decisions in HANDOFF section 8). Output: `plugins/media-convert/SPEC.md` with decision table
(keep / remux / re-encode / never touch), profiles, metadata-parity allowlist, HDR rules.
**C02 - probe + decision engine (read-only plan)** - tier M - deps: C01 - status: done (PR #11). **C03** status: done (PR #14; follow-ups: L-tier review of parity allowlist, interlaced HEVC field order, --extract-bitmap-subs, apple_playable gate, fixtures #6/#7/#11/#17).
**C03 - converter with metadata parity gate** - tier M - deps: C02. FAIL if exiftool diff loses
non-allowlisted tags; keep rotation, file dates, Apple Keys; temp file + verify + atomic replace via
backup (reuse media-repair `replace_original.py` logic).
**C04 - quality report** - tier M - deps: C03. SSIM/VMAF on sampled segments as warnings.
**C05 - tests, docs, 10+ loops** - tier M/S - deps: C04. Confront: HandBrake presets, Tdarr,
Unmanic, FileFlows, ffmpeg wiki recipes.

## sensitive lane (plan in HANDOFF section 7)
**S01 - model spike (research only)** - tier M researcher + L review - deps: none - status: done (PR #4)
DoD: comparison of local classifiers (licence, size, ONNX availability, CPU speed, reported
accuracy, bias notes), weight hashes and download URLs; recommendation. No code in plugins/.
**S02** status: done (PR #8; second opinion = AdamCodd ViT, LAION conversion deferred). **S03** status: done (PR #10). **S03b** status: done (PR #12). **S02b** real-model validation: done (PR #13).
**S04 design (architect):** calibrate on the USER's sample library read-only (no downloaded explicit datasets: CSAM contamination risk); scan -> blurred report + labelling CSV the user fills -> tune thresholds from labels; agents never view the images. **S02..S05** - U2 answered (HANDOFF section 8): scan (read-only, blurred report), apply (dispositions), calibrate with
mocked classifier + synthetic edge cases, docs (privacy/ethics), 10+ loops.

**S03b - capture date in sensitive scan** - tier M - deps: S03
scan.py records each unit's capture date using the same source priority as media-organize
(XMP sidecar > Takeout JSON > EXIF DateTimeOriginal > QuickTime keys > filename), via medialib or a
shared helper, so `apply.py --disposition move` files units under the right `YYYY/` instead of `sem-data/`.
Also: move_file should not rely on os.rename for no-overwrite (use os.link + unlink or O_EXCL tmp).

**S06 - agent-assisted tie-break (opt-in)** - tier L spec, M impl - deps: S03
For files in `review` where the two local models DISAGREE, `scan.py --export-review` writes a few
low-res frames (e.g. 384 px, the hit frames + neighbours) to a temp dir plus `review_queue.json`;
SKILL.md tells the host agent (Claude Code, Hermes with its configured model, Codex...) to look at
them with its own vision and write `agent_verdicts.json` (schema: file, verdict
adult|not_adult|abstain, confidence, model id). The skill never calls an API itself.
Safety: OFF by default; if the host model is remote, the agent must show the user which provider
receives the frames and get explicit consent per run (local models such as Ollama: one consent);
verdicts are a third, logged opinion: they can move review -> sensitive-suggested or
safe-suggested, never apply anything without the user; `abstain`/refusal keeps `review`.
If any frame raises a possible-minor concern, the agent stops and follows ethics-limits.md.
Temp frames are deleted after verdicts. Tests with a fake verdicts file.

## organize lane
**O01 - integrate dedup + doctor** - tier M - deps: T02, D03
DoD: `recover_dates.py --search` accepts a media-dedup plan.json to reuse matches; SKILL.md
pipeline order dedup -> organize documented in both skills.
**O03 - preserve `.nsfw` marker** - tier M - deps: O01 - status: done (PR #15; `_sensivel/_quarentena/` always skipped) - DoD: scan/apply keep
`<name>.nsfw.<ext>` (and on sidecars/Live partner) when renaming; test added.

**O02 - locale folders + Takeout real-export checks** - tier M - deps: O01, user Takeout available.

## audits (read-only on user data, need U1)
**A01 dedup audit** - tier L - deps: D04, U1: full scan, sample >= 20 groups and >= 20 related
pairs visually, measure files/GB/time, list FP/FN -> new cards.
**A02 organize audit** - tier L - deps: O01, U1. **A03 convert audit** - tier L - deps: C04, U1.

## cross-cutting
**X01 Photos-library guard in code** - tier M - files: media-repair `replace_original.py` and every
mutating script - DoD: refuses paths inside `*.photoslibrary`, test added.
**X02 client matrix** - tier S - test `install.sh` targets and `npx skills add` (if allowed),
verify Gemini CLI path, identify "Muse" with the user.
**R01 release gate** - tier L (`media-gatekeeper`) - per skill before merge to main.
