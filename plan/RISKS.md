# RISKS - residual program risks (updated 2026-12-20, main ec53304)

## P0 - safety / privacy / data loss
- R1 CSAM: never download NSFW datasets; S04 calibrates on the user's own library with user labels;
  S06 tie-break is implemented (`merge_tie_break.py`, `scan.py --export-review`) with per-run
  consent, unblurred frames only to the named provider, local-only paths/scores, export cleanup
  after recording suggestions, and minor concern -> STOP (`ethics-limits.md`).
- R3 Silent metadata loss in convert: allowlist L-reviewed and protected-key test added (C06); remaining:
  EXIF/GPS blocks inside old AVIs cannot be written to MP4 (items rejected, not lost); real-file parity only
  proven on synthetic fixtures until A03 (#57, open owner card).
- R4 Sensitive thresholds are calibrated on the owner's 114 labels (S04 #46, `references/thresholds.md`);
  int8 vs fp32 drift was measured max 0.0083 on benign synthetic inputs (S07, `quant_drift.py`, bound
  0.05); residual: calibration comes from one library and positive behaviour is not tested with explicit
  images by design.
- R6 Supply chain: NudeNet licence AGPL-3.0 (disclosed, bytes pinned by SHA-256, never redistributed);
  residual: `win-setup.ps1` pip-installs numpy/tzdata without pins (SEC-R02-10, #497, LOW).
- R12 Shared medialib is used by all six skills (`shared/targets.json`): every date/grouping change must
  keep all plugin suites green (DoD enforces it); `medialib.tag()` picks the first matching key in
  exiftool order (X05).

## P1 - correctness / scale
- R7 Dedup: edits falling between two check points (max 5 s apart) are not seen by the pixel check; audio
  window-NCC margin tight (0.880 vs 0.826 at 0.85); featureless bursts without EXIF can pass as same;
  +3 % brightness / small patches pass as same on some real photos (thresholds.md).
- R8 Whole-unit skip is implemented in organize/sensitive, and dedup/convert hold the whole capture unit
  on skip/apply (each `SKILL.md`); residual: a missed sidecar/metadata edge still needs a new fixture.
- R9 Shared content cache (`shared/medialib.py` `SharedCache`/`default_cache_path`; `--cache` is on by
  default in every skill) avoids re-hashing unchanged files across skills; residual: cache keys must
  keep covering file identity and tool versions (P6), `--cache ""` disables it.
- R10 Scale: organize scan of 124k files = 10.5 min on an idle machine; dedup full scan measured 8h05 on
  the 24k-file sample before #352, while the 310-video synthetic profile dropped 515 s -> 318 s (warm
  cache 3 s); VMAF full length is slow (use `--quality-sample` only if the user accepts sampling).
- R11 Release: gate #60 is approved/closed (#60/#420; security review #377 APPROVE; full matrix
  55/55 on a98e678) and #378's last technical refresh is green (report #451 + addendum #454,
  full matrix 55/55 on 1df0534; security review #430/#441, blocking SEC-R02-01..06 fixed);
  residual: #378 (v1.0.0 release gate, all six skills per #449) and #40 remain owner decisions,
  low SEC-R02-07..10 findings are fixed (#492/#493/#495/#497), and `npx skills add`/Muse are
  unverified.
