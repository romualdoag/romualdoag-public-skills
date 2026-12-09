# RISKS - program risks (from S01 §8 + audits)

## P0 - safety / privacy / data loss
- R1 CSAM: never download NSFW datasets; S06 `--export-review` must have per-run consent, temp frames deleted, `abstain` keeps `review`, minor concern -> STOP + ethics-limits.md. No test yet.
- R2 Photos library write: `media-repair replace_original.py` has no `*.photoslibrary` enforce (only documented). X01 must close before any real-library apply.
- R3 Silent metadata loss: convert parity allowlist seeded from 1 MOV, `always` too broad; `rotation 90 vs 270`, `field_order HEVC`, `GPS/Keys` from AVI/MKV, bitmap-subs `not implemented`. Needs C06 L-review.
- R4 Thresholds provisional: sensitive `0.60/0.85/0.50/0.30` validated only on solid colors + 1 benign portrait; dedup `SAME_MAX_TILE 10` fails synthetic (`19.42`) but separates reals (`<=3.3`). Never loosen real thresholds to pass synthetics.
- R5 Quant drift: `int8 vs fp32 NOT verified` (thresholds.md, models.json). Calibrate before pinning quantized model.
- R6 Supply chain: NudeNet PyPI MIT vs repo AGPL-3.0 + YOLOv8 AGPL; mirror `deepghs` self-labels Apache-2.0 (does not override upstream). Use bytes only, licence = upstream AGPL/unclear, consent prompt before download. CLIP head conversion needs TF (never in repo) - hosting decision pending (asset release vs generate-at-install).

## P1 - correctness / scale
- R7 Dedup coverage: 5 video points miss short events; no decoded-audio comparison; tiled-HEIC decode path differs between `simlib -s` and `report -vf`; VP9 vs H264 bitrate fallback decides by `path`.
- R8 Whole-group skip: `--min-age` + cloud-placeholder filter per file in dedup/convert, breaks Live Photo units. Must skip whole unit (sensitive/organize already do).
- R9 Shared cache: no shared `sqlite(path,size,mtime,sha,tool_versions)` - every run re-hashes TBs.
- R10 Scale: 7k files / 17GB syncing library; no `files/GB/wall-time` baseline per DEVLOG; VMAF full-length = overnight without `--quality-sample` + resume.
- R11 Release: R01 has no checklist; `security-audit` required before public release (memory) not in R01 DoD; client matrix (`npx skills add`, Gemini path, `Muse`) unverified but claimed in README.
