# Social-stamp model bakeoff (opt-in, read-only)

`social_bakeoff.py` is the experimental harness for #630: it asks extra local
models for an opinion **only** on uncertain social-stamp rows (`likely`,
`experimental`, name-only) from an existing `social_plan.json`. It never runs
on `confirmed` rows, never changes a tier, never moves a file and never
writes inside a scanned root. The validated template path stays the shipped
default; **no candidate is integrated into `social_scan.py`**.

## Usage

```bash
python3 -I scripts/social_bakeoff.py --list
python3 -I scripts/social_bakeoff.py --plan SOCIAL_PLAN \
    --models tesseract-local-ocr --out /path/outside/library/social-bakeoff
```

- `--plan` is an existing `social_plan.json` or its directory. Only rows with
  `tier` `likely`/`experimental` are scored; `confirmed` rows are counted as
  skipped and never demoted.
- `--models NAME[,NAME]` is **required** (opt-in); with no model flag the CLI
  exits 2 and writes nothing. `--out` must be outside every scanned root and
  every Photos library (default: `PLAN/social_bakeoff`).
- Frames are decoded read-only with the same 5 frame times, 360 px width,
  min(R,G,B) plane and catalog corner regions as `social_stamp`; all four
  corners are cropped for OCR.
- One resumable journal per model (`bakeoff-<model>.jsonl`, append + fsync;
  hashed item keys only, truncated trailing line tolerated). `--no-resume`
  rescores everything. A journal lets a killed run continue.
- Reports are aggregate counts only (`social_bakeoff.json` and
  `social_bakeoff.txt`, no paths or file names); the plan and library stay
  byte-identical.

## Registry and quorum

`social_bakeoff_models.json` records each candidate's licence, pinned commit
URL + LFS SHA-256 + size, preprocess notes, status and disclosure. Weight
files are **never** in the repo and are never downloaded by this harness or
CI. Only `ready` entries with an implemented backend can run; planned,
needs-export, no-ONNX, unlicensed and AGPL isolated-only entries are refused
before anything is created. `tesseract-local-ocr` is the local baseline
(system tesseract, no download); all other entries are for a future consented
evaluation.

Multi-model buckets follow the owner's rule: a bucket needs
`ceil(0.75 * N)` votes among the N models that scored the item
(`likely_stamp` / `likely_clean`); otherwise it is `split`. With a single
model the bucket is `single` and **never claims a quorum**. Buckets are
advisory: they never change a tier or auto-clear/move anything; moving items
remains an explicit user decision.

## Synthetic-fixture result and decision (#630)

Full method, candidate panorama, table and limits are in the repository
research note for #630. Short version (2026-12-23, synthetic 10-clip set,
CPU-only host):

- Default scan: 1 `confirmed`, 8 `likely`, 1 left out.
- Tesseract local baseline: scored the 8 `likely` rows (confirmed skipped,
  demoted 0); 4/8 voted clean (2 metadata-only, 2 beach/pool), 2/2
  single-frame positives voted stamp, but **2/2 overlay-text negatives voted
  stamp** (a burned caption mentioning TikTok/Instagram in a corner crop) —
  the main false-positive risk; median ~3.8 s/item CPU, no GPU measured.
- Candidate weights were **not downloaded** (no consent): PP-OCRv5 ONNX
  (Apache-2.0, 21.4 MB) is the first candidate to measure with a det+rec
  runner and owner labels; YOLO `.pt` candidates have export/licence caveats
  (Ultralytics AGPL, corzent research-only), ayan4m1 ONNX is AGPL isolated
  evaluation only, pddlyp has no licence and is rejected; SigLIP2/DINOv2 have
  no official ONNX; OWLv2 ONNX is large and has no runner yet.
- **Decision: no integration.** Default templates stay; harness stays
  opt-in/advisory; label-dependent columns are **pending (owner)** and never
  fabricated. Plugin tests use mock models (no download in CI) and synthetic
  fixtures.
