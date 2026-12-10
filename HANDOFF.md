# HANDOFF - state and remaining work (2026-12-09)

Read this first (any agent/model). Goal: portable Agent Skills to consolidate and organise
several personal photo/video libraries (Apple Photos exports with .xmp, iCloud, Google Takeout,
old backups). The user speaks Brazilian Portuguese.

## Rules agreed with the user (do not re-ask)
- Correct results matter more than runtime/hardware. Do not optimise at the cost of accuracy.
- Development phase: sample libraries are READ-ONLY. Never alter them.
- Plan -> review -> apply -> undo. Never overwrite/delete. Never touch *.photoslibrary.
- Names: local capture time `YYYY-MM-DD_HHMMSS.ext`; `_0001..` ONLY on same-second collision.
  Folders by year only (`YYYY/`).
- Duplicates (100% same content): keep highest definition, losers to quarantine with undo.
- Conversion must keep ALL original metadata.
- Suspicious dates: gather evidence, user approves; never auto-apply.
- Must run on macOS AND Linux; missing requirements must be trivial for an agent to fix.
- Must work in Claude Code, Codex, opencode, Hermes, etc. (open SKILL.md format).
- At least 10 improvement loops per skill, confronted with similar projects; keep a DEVLOG.md.
- Publish only synthetic examples: no personal names, dates, places or paths in the repo.
- Commits: GitHub noreply e-mail (already set in repo config).

## Status
| Skill | State |
|---|---|
| media-repair | released on main, tests pass (`tests/run_tests.py`, UNTRUNC=~/src/untrunc/untrunc) |
| media-organize | released on main, 12 loops, 46 checks pass |
| media-dedup | WIP (branch wip/media-dedup): scan.py + simlib.py + medialib.py; D01 keeper, D02 verification (512-px photos, all video points at one offset, decoded audio; references/thresholds.md) |
| media-convert | not started |

Dev layout: `plugins/<name>/{.claude-plugin,skills/<name>/{SKILL.md,scripts,references},tests}`;
add to `.claude-plugin/marketplace.json` + README table; `claude plugin validate plugins/<name>`;
`install.sh` discovers skills automatically.

## 1. Requirements doctor (WIP, branch)
New `scripts/check_prereqs.sh` + `scripts/requirements.tsv` (table/--json/--print-install/
--install [--all] [--yes]; brew, apt, dnf, pacman, zypper, apk, winget; `DOCTOR_PM=` to simulate).
Same script copied into media-repair, media-organize, media-dedup.
TODO:
- test on real Linux (container/VM: Debian, Fedora, Alpine); only simulated on macOS so far
- check commands must start with `command -v` or fail properly (pipes gave false "ok")
- `heic-decode` check is too weak (matches mov,mp4); test by really decoding a HEIC
- --json: `notes` is a newline string, should be a list; check output without python3
- SKILL.md/prerequisites.md of repair still mention old flags (--video/--image...) -> update;
  add "run --json, show install command, ask, run --install --yes" to every SKILL.md
- add test that `scripts/check_prereqs.sh` and `medialib.py` copies are identical across skills

## 2. media-dedup
Done: exact (size->partial->SHA-256); pHash/dHash (stdlib, ffmpeg decode, handles EXIF rotation
and tiled HEIC with `-s`, not `-vf`); 8x8 RGB tile verification (max<=10, mean<=4); videos:
duration +-1% + frame pHash set + time-aligned verification (compare_aligned); burst guard;
keeper ranking; reference folders; Live Photo/sidecar units; plan.json, report.csv/html; cache.
Audit on a real library (~2.6k units): run 1 found 111 groups, 391 related pairs.
Visual check: grouped video pair was truly the same; "related: frame differs" pairs were also the
SAME video shifted in time -> led to compare_aligned (run 2 results not yet audited).
TODO:
- audit run 2: sample groups AND related pairs visually (contact sheets); look for false positives
- re-run tests/calibrate.py: SAME_PHASH defined but verify it is enough; calibration showed
  brightness +6% / small crops can pass tiles on low-detail images (synthetic gradients/testsrc),
  and HEIC of synthetic content reached max tile 19 (> 10): calibrate on more real photos
- compare at higher resolution (cap 256 -> 512+) since speed is not a concern; more video frames,
  verify >= 5 moments; compare audio (decoded hash) for videos
- keeper "tie (first found)" must be deterministic; "higher bitrate" is wrong across codecs
  (VP9 re-encode vs H.264 original): rank not-transcoded and codec before bitrate
- clips with differing content but same first seconds; WhatsApp resends; trimmed copies
- scripts to write: apply.py (move losers to _duplicados/ with sidecars, journal, verify sha,
  never move reference files, refuse stale plan), undo.py, tests/run_tests.py, SKILL.md,
  references, README, DEVLOG, plugin.json; optional metadata merge into keeper (opt-in)
- 10+ loops vs Czkawka, Video Duplicate Finder (AGPL: ideas only), vPDQ, imagededup,
  similario, Apple Photos/Immich keeper rules

## 3. media-organize follow-ups
- re-audit on the bigger library (read-only): scan.py with --min-age; check the review list
- folder dates / "Moments" in other locales; Takeout not yet tested on a real export
- use media-dedup results as `--search` input for recover_dates.py

## 4. media-convert (design agreed)
H.264 High 8-bit + AAC MP4 (CRF 18, preset slow) default; HEVC Main10 hvc1 optional for 4K/HDR;
never re-encode compatible files; remux when only container/tag; do not touch Live Photo, Dolby
Vision, spatial, slow-mo; keep original if output bigger and original was compatible.
Metadata: `-map_metadata 0 -movflags use_metadata_tags`, then exiftool `-tagsFromFile` (exclude
junk Keys:MajorBrand/MinorVersion/CompatibleBrands), keep rotation (`-noautorotate`), file dates;
FAIL if metadata diff (exiftool -j -G1 -a -n) loses anything unexpected. VMAF/SSIM as warning.
HDR->SDR needs zscale (macOS: `brew install ffmpeg-full`, installed, tested OK; keg-only path
/opt/homebrew/opt/ffmpeg-full/bin; libplacebo needs Vulkan, failed). Backup + atomic replace
(reuse media-repair replace_original.py).

## 5. Other open items
- Photos library guard in media-repair replace_original.py (documented, not enforced)
- guide: Apple Photos export -> fix -> re-import (osxphotos)
- `npx skills add` never tested; Gemini CLI path unverified; "Muse" client unidentified
