# ROADMAP - release order

`repair (released) -> organize (released, needs O01/O02) -> dedup (WIP, scan only) -> sensitive (scan+apply exist, needs S04 calibration) -> convert (scan+apply exist, needs C04 quality + C06 parity)`

## Now (unblocks real-library use)
- T05 doctor onnxruntime per-Python (detect 3.15 no-wheel, suggest interpreter + venv).
- D02 finish calibration (split domains: real vs synthetic) -> D03 apply/undo -> D04 suite -> D08 re-run post-fix audit.
- X01 photoslibrary guard in code (repair + every mutator).
- O01 dedup plan.json as `--search` + pipeline order in both SKILLs.

## Next (correctness gates)
- C06 parity follow-ups (L-review allowlist, HEVC field order, bitmap-subs, apple_playable gate, fixtures #6/#7/#11/#17) -> C04 quality report (SSIM/PSNR/VMAF warnings) -> A03 convert audit.
- S04 calibration on user labels (blurred report + CSV, agents never view) + int8/fp32 drift + `--dense` (S07) -> A-audits.
- O02 Takeout real + locales (Moments `Lisboa, 3 de junho`, `May 9, 2013`, `.supplemental-metadata`, 51-char truncation) + osxphotos guide (O04).

## Then (release)
- D06/C05/S05 10+ loops with stop rule (valid loop = primary source + licence + gap + change + test; counter in `check_repo.py`).
- D07 metadata merge opt-in, S06 tie-break opt-in (consent per run).
- A01/A02/A03 synth-first (no U1) then real (U1): >=20 groups / >=20 related, files/GB/time baseline.
- R01 per skill: tests + `validate` + privacy_grep.sh (staged+untracked+binary) + DEVLOG + marketplace/README + gatekeeper APPROVE + `security-audit`.
- X02 client matrix verified (remove `npx skills add` / Gemini / `Muse` claims not verified).
- X03 shared cache sqlite + whole-group skip everywhere.
