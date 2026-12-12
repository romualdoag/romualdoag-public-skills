# RISKS - open program risks (updated 2026-12-10)

## P0 - safety / privacy / data loss
- R1 CSAM: never download NSFW datasets; S04 calibrates on the user's own library with user labels; S06
  export needs per-run consent, temp frames deleted, minor concern -> STOP (ethics-limits.md). No S06 code yet.
- R3 Silent metadata loss in convert: allowlist L-reviewed and protected-key test added (C06); remaining:
  EXIF/GPS blocks inside old AVIs cannot be written to MP4 (items rejected, not lost); real-file parity only
  proven on synthetic fixtures until A03.
- R4 Sensitive thresholds provisional (benign-only validation, S02b); int8 vs fp32 drift unmeasured (S07).
- R6 Supply chain: NudeNet licence AGPL-3.0 (disclosed, bytes pinned by SHA-256, never redistributed).
- R12 Shared medialib is used by 4 skills: every date/grouping change must keep all plugin suites green
  (DoD enforces it); `medialib.tag()` picks the first matching key in exiftool order (X05).

## P1 - correctness / scale
- R7 Dedup: edits falling between two check points (max 5 s apart) are not seen by the pixel check; audio
  window-NCC margin tight (0.880 vs 0.826 at 0.85); featureless bursts without EXIF can pass as same;
  +3 % brightness / small patches pass as same on some real photos (thresholds.md).
- R8 Whole-unit skip for live-sync libraries is done in organize/sensitive; dedup/convert still per file (X03).
- R9 No shared hash cache across skills (X03): every run re-hashes the library.
- R10 Scale: organize scan of 124k files = 10.5 min on an idle machine; dedup full scan time unknown until A01;
  VMAF full length is slow (use `--quality-sample` only if the user accepts sampling).
- R11 Release: R01 checklist + security review not run for any skill yet; `npx skills add`, Muse unverified.
