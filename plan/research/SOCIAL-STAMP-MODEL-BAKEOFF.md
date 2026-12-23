# Social-stamp model bakeoff (#630)

Goal: find out whether local, offline models (ONNX/ML, OCR, embeddings,
YOLO) reduce the `likely` / `experimental` / name-only queue of the
media-dedup social-stamp scan **without losing any `confirmed` row**. The
validated default template path (TikTok 54/54 on draw 1 + 45/45 on draw 2;
Kwai 8 real stamps vs best non-stamp; Likee name-only) does **not** change.
Nothing here is integrated into `social_scan.py`.

**Consulted 2026-12-23. No candidate weights were downloaded or run in this
run** (no download consent); Hugging Face API and model cards were consulted
for licence/size/format. The only executed measurement is the locally
installed Tesseract OCR baseline on synthetic fixtures. Columns that depend
on the owner's labelled library are marked **PENDING (owner)** (`pendente
(dono)`) and are never fabricated.

## Method and limits

- Host: Linux x86_64, Intel Core i7-7700T (8 threads), Python 3.13.5, ffmpeg
  7.1.5, onnxruntime 1.32.0 (CPUExecutionProvider only; **no GPU provider on
  this host**), Tesseract 5.5.0 (eng traineddata 4.0 MB), 2026-12-23.
- Public metadata: Hugging Face API `/api/models/<id>` and `/tree/main`
  (commit SHA, LFS size/SHA-256, licence tag, base model) and each model card;
  read-only web/API lookup, no download.
- Synthetic fixtures (no user media; 10 clips, 4 s, 360x640, mpeg4 q5):
  - 1 confirmed: TikTok wordmark in every sampled frame (5/5), neutral name.
  - 2 uncertain positives: TikTok wordmark visible in exactly one of the 5
    sampled frames (`likely / single frame`), Kwai wordmark in one frame at
    bottom-right (`likely / single frame`), neutral names.
  - 2 metadata-only negatives: clean pixels, downloader-style names
    (`snaptik_clip.mp4`, `kwai_download.mp4`) -> `likely`, no overlay.
  - 2 overlay/text negatives: clean background with burned caption mentioning
    a network at bottom-left, a corner that the OCR crops read but the
    TikTok/Kwai template corners do not (`tiktok_caption.mp4`: "Follow on
    TikTok"; `reels_overlay.mp4`: "See Instagram").
  - 2 beach/pool negatives: synthetic beach/pool gradients, downloader-style
    names (`reels_beach.mp4`, `reels_pool.mp4`), no text.
  - 1 clip left out by the scan (`shorts_overlay.mp4`: no matching filename
    pattern, no template pixels, `no-camera-tags` alone never lists).
- Runner: `scripts/social_bakeoff.py --plan PLAN --models tesseract-local-ocr`
  with the default 5 frame times, 360 px width, min(R,G,B) plane and all four
  corner crops; binary threshold 200, 3x nearest upscale, Tesseract PSM 11/6.
  It scores only `likely` rows from `social_plan.json` (never `confirmed`),
  writes only its own journal/report outside the scanned roots, and never
  changes a tier or moves a file.
- Limits: tiny synthetic set, no real library, no owner labels; only two
  synthetic overlay-text negatives and two beach/pool negatives; Tesseract
  preprocessing was not tuned; candidate ONNX models were **not** downloaded,
  so their quality/latency are unmeasured; no GPU measurement. These numbers
  are a feasibility signal, not a precision/recall estimate on real media.

## Candidate panorama (consulted 2026-12-23)

Sizes are the actual repository file sizes (LFS) at the consulted commit.
Pinned commit URLs + SHA-256 + preprocess are in
`plugins/media-dedup/skills/media-dedup/scripts/social_bakeoff_models.json`.

| Candidate | Source / URL | Licence | Size | Input | Architecture | ONNX available | Consulted |
|---|---|---|---|---|---|---|---|
| Default wordmark templates (shipped baseline) | `social_stamps.json` + 21 PGM templates | repo MIT / SIL OFL fonts (Liberation Sans Bold, Noto Sans Bold) | 21 small PGM files | 360 px frames, 5 frames, catalog corners, min(R,G,B) | ffmpeg `find_rect` template search | n/a (shipped) | 2026-12-23 |
| Tesseract local OCR (baseline) | system tesseract 5.5.0 + `eng.traineddata` | Apache-2.0 (Tesseract OCR) | engine 51 KB + traineddata 4.0 MB (local) | corner crops, binarised/upscaled, 5 frames | Tesseract LSTM OCR | no (local binary) | 2026-12-23 |
| PP-OCRv5 mobile det ONNX | https://huggingface.co/PaddlePaddle/PP-OCRv5_mobile_det_onnx | Apache-2.0 | 4,826,518 B | RGB image, dynamic size | PP-OCRv5 mobile text detection (Paddle) | yes (official) | 2026-12-23 |
| PP-OCRv5 mobile rec ONNX | https://huggingface.co/PaddlePaddle/PP-OCRv5_mobile_rec_onnx | Apache-2.0 | 16,534,782 B | text-line crops, dynamic width | PP-OCRv5 mobile text recognition (CTC) | yes (official) | 2026-12-23 |
| beanyzoldyck/tiktok-watermark-yolo | https://huggingface.co/beanyzoldyck/tiktok-watermark-yolo | MIT tag; base `ultralytics/yolo11n` (Ultralytics AGPL-3.0 caveat) | 5,471,770 B `.pt` | 640x640 | YOLO11n single-class TikTok watermark | no (`.pt` only; needs export) | 2026-12-23 |
| corzent/yolo11x_watermark_detection | https://huggingface.co/corzent/yolo11x_watermark_detection | MIT tag; card says research/educational only; base `fancyfeast/joycaption-watermark-detection` + YOLO11x AGPL caveat | 114,434,898 B `.pt` | 1280x1280 | YOLO11x generic watermark/logo detector | no (`.pt` only) | 2026-12-23 |
| ayan4m1/Watermark-Detection-YOLO11-ONNX | https://huggingface.co/ayan4m1/Watermark-Detection-YOLO11-ONNX | **AGPL-3.0** (base Ultralytics/YOLO11) | 11,068,970 B | RGB image (transformers.js preprocessor) | YOLO11 fine-tune on `bastienp/visible-watermark-pita`; generic watermark | yes (ONNX, also fp16) | 2026-12-23 |
| pddlyp/dcd_watermark | https://huggingface.co/pddlyp/dcd_watermark | **none listed** (rejected) | — | — | — | — | 2026-12-23 |
| SigLIP2 base patch16-224 | https://huggingface.co/google/siglip2-base-patch16-224 | Apache-2.0 | 1,500,800,904 B | 224x224 RGB | SigLIP2 base vision encoder | no official ONNX (safetensors only) | 2026-12-23 |
| DINOv2 small | https://huggingface.co/facebook/dinov2-small | Apache-2.0 | 88,249,960 B | 224x224 RGB | DINOv2 ViT-S/14 embeddings | no official ONNX (safetensors/bin) | 2026-12-23 |
| OWLv2 base patch16 ensemble ONNX | https://huggingface.co/onnx-community/owlv2-base-patch16-ensemble-ONNX | Apache-2.0 (google base; onnx-community conversion) | 163,173,570 B int8 (fp16 307 MB, fp32 614 MB) | RGB image + text prompt | OWLv2 open-vocabulary detector | yes (community ONNX) | 2026-12-23 |

## Measurements on synthetic fixtures

Labels/real-library columns are **PENDING (owner)** (`pendente (dono)`):
no review rate, precision, miss rate or real-library accuracy is claimed
anywhere. "FP" below means the candidate voted `stamp` on a synthetic
negative that has no social stamp (advisory vote only; tiers unchanged).

| Candidate | Likely rows voted clean / reduction (advisory) | Confirmed demoted | FP on text/overlay negatives | FP on beach/pool negatives | CPU latency | GPU latency | Size |
|---|---|---|---|---|---|---|---|
| Default templates (scan baseline) | — (0 extra votes) | 0 of 1 | 0 confirmed (text negatives stayed `likely`) | 0 | scan 2.8 s wall for 10 clips, `--jobs 4` | not measured | 21 PGM templates (shipped) |
| Tesseract local OCR, single model | 4 of 8 `likely` rows voted clean (single, no quorum claimed) | **0 of 1** | **2 of 2** voted stamp (`tiktok_caption` -> tiktok; `reels_overlay` -> instagram_reels) | 0 of 2 | median **3.83 s/item** (mean 3.32, min 1.19, max 4.73; 5 frames x 4 corners x 2 PSM) | not measured (host CPU only) | 4.0 MB traineddata + 51 KB binary (local) |
| PP-OCRv5 mobile det+rec ONNX | not measured (no download/consent; OCR pipeline runner pending) | not run | not measured | not measured | not measured | not measured | 21.4 MB combined |
| beanyzoldyck TikTok YOLO11n | not measured (`.pt` only; export needed) | not run | not measured | not measured | not measured | not measured | 5.5 MB |
| corzent YOLO11x | not measured (`.pt` only; export needed) | not run | not measured | not measured | not measured | not measured | 114.4 MB |
| ayan4m1 YOLO11 ONNX (AGPL) | not measured (isolated evaluation only; not downloaded) | not run | not measured | not measured | not measured | not measured | 11.1 MB |
| pddlyp dcd_watermark | rejected (no licence) | — | — | — | — | — | — |
| SigLIP2 base | not measured (no official ONNX) | not run | not measured | not measured | not measured | not measured | 1.50 GB |
| DINOv2 small | not measured (no official ONNX) | not run | not measured | not measured | not measured | not measured | 88.2 MB |
| OWLv2 int8 ONNX | not measured (runner pending) | not run | not measured | not measured | not measured | not measured | 163.2 MB |
| Owner-labelled real-library columns | **PENDING (owner)** | **PENDING (owner)** | **PENDING (owner)** | **PENDING (owner)** | **PENDING (owner)** | **PENDING (owner)** | — |

What the synthetic run shows:

- The harness scored only the 8 `likely` rows of the synthetic plan; the one
  `confirmed` row was skipped (confirmed demoted = 0 by construction, never
  scored, never re-tiered).
- Tesseract resolved both single-frame positives (`clip_one_frame_tiktok`,
  `clip_one_frame_kwai`) and stayed clean on both metadata-only (~clean
  pixels) and both beach/pool negatives. But it also voted `stamp` on both
  overlay-text negatives, because a burned caption that merely mentions
  "TikTok"/"Instagram" in a corner crop looks like stamp text to OCR. With a
  single model the bucket is `single` (no quorum); even with several models,
  such text false positives are the main risk to measure on owner data.
- Tesseract is slow per uncertain item (~3.8 s CPU median) because it runs
  OCR on 20 crops (5 frames x 4 corners) trying PSM 11/6; this is opt-in and
  never part of the default scan.

## Recommendation (no integration)

**Do not integrate any candidate into `social_scan.py` now; keep the
validated default template path unchanged.** No candidate clearly wins with a
permissive licence: only the local Tesseract baseline was measured, it has
2/2 false positives on synthetic overlay-text negatives, no platform accuracy
on owner labels, and is slower; the ONNX candidates were not measured
(consent not given) and several have licence/export problems.

| Candidate | Decision | Reason |
|---|---|---|
| Default templates | **keep** (shipped default) | measured on owner's samples; unchanged |
| Tesseract local OCR | **experimental / advisory only** | already the skill's optional corroboration; synthetic FP risk on overlay text, no owner labels, slow per item |
| PP-OCRv5 mobile det+rec ONNX | **experimental** (first candidate to measure) | official Apache-2.0 ONNX, 21.4 MB, but needs a det+rec runner and owner consent + labelled sample before any claim |
| beanyzoldyck TikTok YOLO11n | **reject for integration** (isolated experiment only) | `.pt` only, base Ultralytics AGPL caveat, TikTok-only, no independent validation, 23 downloads |
| corzent YOLO11x | **reject** | 114 MB `.pt` only, card restricts to research/educational, YOLO11x AGPL caveat, generic watermark/logo |
| ayan4m1 YOLO11 ONNX | **reject for integration** (AGPL isolated evaluation only) | AGPL-3.0; generic watermark presence, not a network identity; not downloaded |
| pddlyp dcd_watermark | **reject** | no licence |
| SigLIP2 / DINOv2 | **experimental research only** | Apache-2.0 but no official ONNX (1.5 GB / 88 MB), needs export + similarity design; not ready |
| OWLv2 ONNX | **experimental research only** | 163 MB int8, needs text tokenizer/runner and owner consent |

Re-measure on the owner's labelled sample before revisiting: the registry
pins commit URLs and SHA-256s, the runner refuses non-ready models without
download, and reports stay aggregate-only with the owner's 75% quorum rule
(`ceil(0.75 * N)`; a single model never claims a quorum).

## Reproducing the harness

```bash
python3 -I plugins/media-dedup/skills/media-dedup/scripts/social_bakeoff.py --list
python3 -I plugins/media-dedup/skills/media-dedup/scripts/social_bakeoff.py \
    --plan SOCIAL_PLAN --models tesseract-local-ocr \
    --out /path/outside/library/social-bakeoff
```

Outputs in `--out`: `social_bakeoff.json` (aggregate counts only, no paths),
`social_bakeoff.txt` (counts only), `bakeoff-<model>.jsonl` (resumable journal
keyed by hashed item keys). Running without `--models` is a usage error and
changes nothing; `social_scan.py` outputs are byte-identical (no flag added,
no change to the scan). Tests use mock models (no download in CI) and
synthetic fixtures: `plugins/media-dedup/tests/test_social_bakeoff_630.py`.
