# DECISIONS - log (extracted from HANDOFF §8, 2026-12-09)

Single source of truth for decisions. HANDOFF.md keeps only current state; rationale lives here.

## D-dedup
- D1 keeper: bitrate compares ONLY within same codec group. Cross-codec falls back to pixels > depth > camera-original > codec class > metadata > date > path.
- D2 verification: 512px target, >=5 video moments (10-90%), native-rate window + exact instant, decoded-audio comparison when both have audio.
- Stale-plan refusal (size/mtime/sha) + `*.photoslibrary` refusal + deterministic plan bytes.

## D-convert (C01 user decisions)
- D1 output: `replace` (original -> `media-convert-backup/`, never deleted).
- D2 audio: AC-3/E-AC-3 -> AAC (copy = keep + compliant).
- D3 interlace: `keep` (bwdif opt-in, frame count x2).
- D4 quality: metrics below threshold apply + warn; structural failures still block.

## D-sensitive (U2, 8 answers 2026-12-09)
- U2.1 rename `.nsfw` pre-selected; U2.2 no 0700 (inherit perms); U2.3 keep marker through organize (`YYYY-MM-DD_HHMMSS_0001.nsfw.ext`, whole unit if any member marked); U2.4 balanced thresholds; U2.5 scene + 20 midpoints; U2.6 CLIP second-opinion default ON + AdamCodd fallback; U2.7 blur average; U2.8 quarantine never touched. `sensitive` requires 2 models to agree; video `sensitive` = >=2 hits >=1s apart or 1 very strong (>=0.85).
- S01 architect: conversion of LAION head done LOCALLY on user machine (no TF in repo); no downloaded NSFW datasets (CSAM risk) - calibrate on synthetic + user library with consent, agents never view images.

## D-organize
- Names: local capture time `YYYY-MM-DD_HHMMSS.ext`, `_0001` only on same-second collision. Folders by year only (`YYYY/`).
- Priority: XMP sidecar > Takeout `photoTakenTime` > EXIF DateTimeOriginal+SubSec > Apple Keys:CreationDate > embedded CreateDate > QuickTime CreateDate (UTC->local; local if equals camera filename) > filename > GPS > folder (Moments). Re-encoded-only dates are `uncorroborated` -> review, never auto-apply.
- `--min-age` + cloud-placeholder skip whole GROUP (Live Photo/sidecar unit), not per file. 7k files / 17GB sample library moved out of `~/Documents` (path in private handoff).
