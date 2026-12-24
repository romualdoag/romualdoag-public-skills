# PIPELINE - merged Takeout + Apple Photos dump (draft for review)

Goal: take a merged `TAKEOUT/` (Google Photos) + `APPLE_EXPORT/` (Apple Photos originals + XMP) and produce `LIB/` (`YYYY/YYYY-MM-DD_HHMMSS.ext`) deduplicated, date-correct, screened, and standardized. Nothing mutates sources; every mutation is plan -> review -> apply -> undo.

Order (per `media-convert` SKILL + `media-organize` §1, updated by owner decision #667, reversing #519): `intake -> repair -> dedup -> organize -> sensitive -> declutter (optional) -> convert`. Dedup BEFORE organize when consolidating (organize SKILL §1, O01).

## 0. Sources (read-only, no tool writes inside)
- Takeout: extract ALL zip parts into ONE folder first (a photo's `.json` is often in another part). Keep `.supplemental-metadata` jsons. Scan warns on missing jsons. `photoTakenTime.timestamp` UTC -> local via `--tz`.
- Apple: never work inside `*.photoslibrary` (all skills refuse except repair `replace_original.py` - X01 to close). Export: Photos *File > Export > Export Unmodified Original* + *Export IPTC as XMP*, or `osxphotos export` (O04 guide, closed #55: step-by-step in
`plugins/media-organize/skills/media-organize/references/apple-photos.md`). XMP sidecar wins (user-adjusted date).
- Copy both dumps to a working area; keep originals untouched. Reference folders (`--reference`) hold known-good originals dedup never touches.

## 1. Repair (diagnose only)
- `media-repair diagnose.py` on both dumps; fix CRC/untrunc cases per skill. `replace_original.py` logic reused by convert backup.
- Gate: broken files are `repair-first`, never converted (convert R1) and never deduped as SAME.

## 2. Dedup scan (readonly today - D02/D03/D04 to close)
- `scan.py TAKEOUT/ APPLE_EXPORT/ --out DEDUP_PLAN/` -> `plan.json`, `report.html`, `review.csv`. Same Takeout+Apple copy = exact (size->partial->SHA-256). Re-encode/resize/HEICvsJPEG/EXIF-rotated/VP9/time-shifted = related or same per thresholds (D02: 512px target, >=5 moments, native-rate window, audio comparison pending D09).
- Review `report.html` + contact sheets (A01: >=20 groups + >=20 related, files/GB/time). Keeper = highest definition (DECISIONS D1).
- Apply (D03, not yet implemented): non-keepers -> `QUARANTINE/<rel>` (default `_duplicados/`), sidecars + Live partner together, SHA-256, journal+mapping, stale-plan refusal, idempotent, `undo.py` restores.
- Output `DEDUP_PLAN/plan.json` feeds organize `--search` (O01, not yet implemented - today only `DIR`).

## 3. Organize (scan+apply exist)
- `scan.py TAKEOUT/ APPLE_EXPORT/ --dest LIB/ --out ORG_PLAN/ --tz America/Sao_Paulo [--layout keep] [--accept-date-only] [--video-local] [--min-age 10m] [--include-sensitive]`.
- Date priority: XMP > Takeout JSON (own sidecar only) > EXIF > Apple Keys:CreationDate > embedded > QuickTime > filename > GPS > folder (Moments `Lisboa, 3 de junho de 2015`, `May 9, 2013` - O02 locales). Re-encoded-only dates -> `uncorroborated` -> `review.csv`, never auto-apply.
- `recover_dates.py ORG_PLAN/ [--search OTHER_LIBRARY] [--sheets]` (+ O01 `plan.json` search when built). User approves -> `overrides.csv` -> re-scan.
- Review `summary.txt` + `review.csv` with user. Apply `--mode copy` default (`--mode move` only with backup); `--dry-run` first; `journal.jsonl+mapping.csv`; `undo.py` restores. `.nsfw` marker preserved (O03 done); `_sensivel/` skipped unless `--include-sensitive`.
- Live libraries: `--min-age` + placeholder skip WHOLE group (organize/sensitive do; dedup/convert per-file - X03 to fix).

## 4. Sensitive screen (scan+apply exist, calibration pending S04/S07)
- `scan.py LIB/ --out SENS_PLAN/` (OUTSIDE library). fetch models with consent (AGPL NudeNet disclosure, SHA-256, `--offline` fail-closed). `sensitive` only if 2 models agree; else `review`. Blurred report default.
- Review `report.html` + `review.csv` with user; state limits (art/beach/baby/medical FP; drawings/short-events FN).
- Apply disposition user picks per run: (a) rename `.nsfw`, (b) move `_sensivel/YYYY/`, (c) quarantine `_sensivel/_quarentena/`; purge only `--yes --confirm TOKEN`. Organize keeps `.nsfw` and skips `_sensivel/` on next passes.
- S06 tie-break (review-disagree -> `--export-review` 384px + `review_queue.json` -> host vision -> `agent_verdicts.json`) is opt-in, consent per run, never auto-applies; minor concern -> STOP.

## 5. Convert standardize (scan+apply exist, quality pending C04/C06)
- `scan.py LIB/ --out CONV_PLAN/ [--reference DIR] [--min-age 10m]` -> `plan.json` bytes deterministic. Classes: N1 photoslibrary / N2 reference / N3 placeholder / N4 Live motion / N5 Dolby Vision / N6 spatial / N7 >61fps / N8 Apple ID = `never`; R1 repair-first; K1 keep; V/M/E rules per `decision-table.md`.
- Review `summary.txt` + `review.csv` + `report.html`. Defaults (HANDOFF §8): `replace` (backup never deleted), `aac`, `keep` interlaced, quality warn.
- Dry-run `apply.py CONV_PLAN/`, then `--apply`. Checks: stale plan (size/mtime/SHA + tool versions), free space 2x+1GiB, full decode, codec/tag/pix_fmt, duration 1 frame, packets/timestamps, remux bit-exact, moov-before-mdat, parity gate (allowlist - C06 L-review pending). mtime/birthtime restored (Linux birthtime skipped). `undo.py` restores only if output byte-identical.
- Quality (C04): `quality_hook` today `not_run`; after C04, SSIM/PSNR/VMAF warn, structural fail blocks. Changed extension keeps stem (`X.AVI -> X.mp4`).

## 6. Audits + release
- A01 (dedup) / A02 (organize) / A03 (convert): synth-first today (no U1 needed), real with U1 sample library. Measure files/GB/time per DEVLOG (scale baseline).
- R01 per skill: tests + `validate` + `privacy_grep.sh` + DEVLOG + marketplace/README + gatekeeper APPROVE + `security-audit` (memory requirement before public release).

## Missing to make this pipeline real (now GitHub issues)
O02 Takeout real/locales DoD; O01 plan.json search; D08 re-run post-fix; C06 parity follow-ups; S07 dense+drift; X03 shared cache + whole-group skip; P-split Ax-synth/Ax-real.
