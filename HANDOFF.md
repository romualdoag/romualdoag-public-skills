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
| media-dedup | WIP (branch wip/media-dedup): scan.py + simlib.py + medialib.py only |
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

## 6. Cross-cutting improvements (deep research, plan-only)
- Requirements doctor: fix the 5 TODOs in §1 (real-Linux test matrix incl.
  Debian/Fedora/Alpine; `command -v` guard for every check; real HEIC decode
  test instead of demuxer grep; `--json` `notes` as a list; output without
  python3), then add `tests/check_shared.py`: `check_prereqs.sh` and
  `medialib.py` byte-identical across skills, `requirements.tsv` schema check,
  marketplace.json + README table sync check.
- Safety everywhere: Photos-library guard enforced in code (every mutating
  script refuses inside `*.photoslibrary`, not just documented); stale-plan
  refusal (plan hash + mtime); deterministic output (sorted walk, fixed key
  order in plan.json, documented tie-breaks); shared cache format
  (sqlite: path, size, mtime, sha, tool versions) so dedup/organize/sensitive
  reuse hashes instead of re-reading terabytes.
- Scale baseline: record files/GB/wall-time per skill run in each DEVLOG
  (sample library is ~7k files / ~17 GB and still syncing, so every scan keeps
  `--min-age` whole-group skip + cloud-placeholder skip).
- Publish hygiene: synthetic fixtures only; `security-audit` before any new
  skill code is published; keep the 10+-loops + DEVLOG rule per skill.
- Client matrix: test `npx skills add`, verify Gemini CLI skill path, identify
  the "Muse" client entry before claiming support.

## 7. New skill: media-sensitive (adult-content flagging) — development plan
Goal: flag files that may contain adult sexual content so the user can review
and quarantine them BEFORE sharing, exporting or re-importing a library.
Read-only scan first; quarantine only after approval; undo always available.
Local-only: no uploads, no network calls during scan (`--offline` fails closed
if weights are missing). Never deletes. No face recognition, no age
estimation, no identity.

- Model (spike first, then pin): default candidate is an ONNX nudity detector
  (YOLO-style, exposed-vs-covered classes with boxes and scores, CPU via
  ONNX Runtime) for explainable per-region evidence; optional second opinion
  from a CLIP-embedding safety classifier for drawings/memes edge cases.
  Weights are downloaded once with hash pinning into the user cache, never
  bundled in the repo. Confront with: NudeNet-family, OpenNSFW2-family,
  LAION CLIP-based safety classifier, nsfwjs, on-device ideas only from
  Apple Sensitive Content Warning / Android SafetyCore, restricted-content
  handling in Immich/Google Photos (ideas only).
- Design (mirrors the other skills): `scan.py` decodes via ffmpeg (handles
  HEIC/tiled grids, video frames at several fractions of duration, Live Photo
  units via medialib) and aggregates per-file scores (max + mean, exposed vs
  suggestive); tiers `sensitive` / `review` / `safe` with tunable thresholds
  (`--sensitive-at`, `--review-at`); outputs `plan.json`, `report.csv`,
  `report.html` (BLURRED thumbnails by default; unblurred only behind an
  explicit flag with a warning), `summary.txt`, `review.csv`.
  `apply.py` executes the disposition the user chose after review: (a) move to
  a dedicated adult folder inside the organized tree (`DEST/_privado/YYYY/...`,
  year structure preserved, excluded from sharing/export by default);
  (b) keep in place but rename with a documented marker the organize skill
  recognizes and preserves; (c) remove — staged as quarantine first
  (reversible via undo), permanent deletion only as a separate explicit step
  with double confirmation, never the default. Every mode runs with sidecars,
  journal, sha verification, stale-plan refusal, never from reference folders;
  `undo.py` restores. Reuses the `check_prereqs.sh` +
  `requirements.tsv` + `medialib.py` pattern (ML packages are
  `recommended`, base scan still runs and reports them missing).
- Calibration (`tests/calibrate.py`): thresholds tuned on downloaded public
  test sets at test time (never committed) plus committed synthetic edge
  cases that must land in `review`, never `sensitive` (swimwear/underwear,
  beach, baby, medical, art, skin-tone gradients across tones to catch bias,
  memes/drawings). Pipeline tests use a mocked classifier so they run
  offline; the real-model test skips gracefully without weights.
- Docs: `SKILL.md` + `references/thresholds.md`, `references/privacy.md`,
  `references/ethics-limits.md` (plain-language accuracy limits, false
  positives/negatives, and: if suspected child sexual content appears — stop,
  do not copy/share/investigate, report to local authorities), integration
  order (run after dedup, before sharing/export/convert; organize warns on
  unreviewed sensitive). 10+ loops + DEVLOG, synthetic-only proof.
- Open decisions for the user: default disposition (dedicated adult folder vs
  rename-marker vs quarantine-for-removal); quarantine folder name (`_privado/`
  vs `_sensivel/`); rename marker format (must stay organize-compatible);
  default thresholds (strict vs balanced); video frame count vs speed;
  second-opinion classifier yes/no; report blur strength; `0700` quarantine
  default yes/no.

## 8. Decisions recorded (plan-only, no installs)
- Improved the plan (sections 6-7) without installing anything; committed and
  pushed this HANDOFF update only. No skill code, weights or library files
  touched. Next: user answers the open decisions in §7, then work starts on
  the `media-dedup` TODOs (§2) before any new-skill code.
- Disposition rule (§7): after review the skill always asks what to do with
  the flagged files — dedicated adult folder in the organized tree,
  rename-with-marker, or remove (staged: quarantine first, permanent delete
  only explicit + double-confirmed, never default).

- **U2 answered (2026-12-09) - media-sensitive decisions:**
  1. Pre-selected disposition after review: **rename with marker** (the skill
     still always asks; folder and quarantine remain available).
  2. Dedicated/quarantine folder name: **`_sensivel/`**.
  3. Rename marker: **`.nsfw` before the extension**
     (`2021-05-01_120000_0001.nsfw.jpg`). media-organize must recognise and
     preserve it (sequence/collision logic ignores the marker; sidecars and
     Live Photo partner get the same marker).
  4. Default thresholds: **balanced** (uncertain -> `review`, never `sensitive`).
  5. Video sampling: **scene changes + 20 evenly spaced points**.
  6. Second-opinion CLIP classifier: **yes, on by default**.
  7. Report thumbnails: **medium blur** (unblurred only behind explicit flag).
  8. `0700` on `_sensivel/`: **no** - inherit parent permissions.

- **S01 architect decisions (2026-12-09, PR #4, plan/research/S01-sensitive-models.md):**
  primary = NudeNet 320n ONNX (sha256 pinned, run with own numpy+onnxruntime code);
  second opinion = CLIP ViT-B/32 ONNX + LAION head, converted LOCALLY on the user's
  machine (no hosting by us); fallback second opinion = AdamCodd ViT int8. Weights are
  never bundled; the AGPL-3.0 licence of NudeNet is disclosed in SKILL.md/privacy.md
  and shown before download. `sensitive` requires both models to agree; either alone
  -> `review`; second opinion missing -> no `sensitive` tier, only `review`. Video tier =
  max frame tier, `sensitive` needs >= 2 hit frames or one very strong frame (replaces
  "max + mean" in section 7). Python 3.9 gets onnxruntime 1.19.2 (doctor pins per version).

- **media-convert decisions (2026-12-09, spec PR #7):** D1 output = replace + original moved to
  `media-convert-backup/` (same tree, never deleted); D2 AC-3/E-AC-3 -> AAC 256k/512k;
  D3 interlaced MPEG-2/DV = KEEP interlaced (no deinterlace by default; bwdif only opt-in);
  D4 quality metrics below threshold = apply and WARN only (structural failures - decode errors,
  duration/frame/timestamp mismatch, metadata parity - still block, per SPEC section 5).

- **media-sensitive scope (user, 2026-12-10):** Live Photo units (still + motion) and HEIC/HEIF files are NEVER
  analysed by media-sensitive: scan skips them before decoding (no frames, no thumbnails, no model input), lists them
  as `excluded (user rule: Live Photo/HEIC)` with a count in summary, and apply never touches them. Card S09.

- **User decisions (2026-12-10):** C04 severe quality floors stay WARN only (conversion is kept; original in backup).
  O09 WhatsApp counter: HHMM reading only (minutes-since-midnight reading removed; applied in the O10 commit).

## 9. Session 2026-12-09 (late) - dedup audit + multi-agent framework
- Dedup run 2 (time-aligned check, ~3.2k units, ~11 min) found 100 groups / 614 related vs run 1's
  111 / 391: 49 pairs run 1 had grouped were lost. Cause: the alignment window sampled at 10 fps
  and skipped the exact counterpart frame. Fixed on `wip/media-dedup` (native-rate window + exact
  instant; synthetic re-encode/shift/unrelated checks pass). Needs a re-run + visual audit (card A01).
- Visual audit so far: a grouped pair was truly identical; "related: frame differs" pairs were
  the same video shifted in time (false negatives) - addressed by the alignment.
- The sample library was moved away from ~/Documents by the user; audits wait for its new path (U1).
- Multi-agent framework added: `AGENTS.md` (contract for any client), `CLAUDE.md` (imports it),
  `.claude/agents/` (6 roles with fixed models: opus = architect/auditor/gatekeeper,
  sonnet = implementer/researcher, haiku = chores), `plan/BACKLOG.md` (cards with tier, lane,
  deps, files, DoD). Start with T01 (shared lane), D01 (dedup) and S01 (research) in parallel.
