# Embedding/text bakeoff for cards, memes and ads (DECLUTTER-MODEL #640)

Research note and operator guide. Status 2026-12-23: **no candidate weight
was downloaded or measured in this run** (download consent was not given).
Metadata was verified with the public Hugging Face API/commit tree only.
Columns that need weights or owner labels are marked PENDING and are never
fabricated. **Decision: no integration into the scan; keep v1 metadata-only.**

## Candidates (pins verified from the Hugging Face API on 2026-12-23)

| Candidate | Licence | Verified size | Pinned SHA-256 | Pinned commit | Card-reported CPU latency (NOT measured here) | Status |
|---|---|---|---|---|---|---|
| CLIP ViT-B/32 vision int8 (Xenova) | MIT; upstream OpenAI card says any deployed use is out of scope | 88,648,877 B (88.6 MB) | `0ab0c1b3…ab9bd93` | `6b7c5237` | ~40 ms (card only) | pinned, experimental, not downloaded |
| SigLIP2 base patch16-224 vision int8 (onnx-community) | Apache-2.0 | 94,553,333 B (94.6 MB) | `0dd31785…8795e70` | `dedd1e35` | ~216 ms (card only) | pinned, experimental, not downloaded |
| PP-OCRv5 mobile det ONNX (PaddlePaddle) | Apache-2.0 | 4,826,518 B (4.8 MB) | `a4319856…7b6e61d` | `e6f4fa85` | ~142 ms (card only) | pinned, text-area feature only, not downloaded |

Rejected from the card: MobileCLIP (`apple/MobileCLIP-S4` and siblings) -
Apple AML research-only licence; public meme classifiers - no clear
permissive licence and/or no ONNX export that can be hash-pinned. Exact URLs,
sizes, hashes and preprocess specs live in `scripts/declutter_bakeoff_models.json`.
The CLIP entry uses the int8 export (`vision_model_int8.onnx`); the close
`vision_model_quantized.onnx` sibling was not selected. CLIP carries the
upstream model-card caveat that deployed use is out of scope; any use here is
local, experimental and opt-in.

## Approach

1. **Zero-shot cold start** with precomputed text vectors for
   `keep / meme / card / ad / other`. Vectors are NOT stored in the repo and
   are never invented: supply them with `--vectors FILE` from the matching
   text encoder on the owner's machine (5 labels, same dimension, L2
   normalised). The runner computes cosine similarity, a softmax over the
   labels (scale 20 default) and `junk_score = P(meme)+P(card)+P(ad)`.
   `junk_score` **only sorts**; it never writes a label or moves anything.
2. **Pad-to-square test**: CLIP's center crop cuts headlines off tall cards.
   The runner supports `--fit center_crop|pad_square|stretch` (`--pad-square`
   is a shortcut). Pad-to-square letterboxes the full frame before the 224 px
   resize; center crop scales-to-cover and crops the middle. Both paths are
   implemented with ffmpeg and tested on a synthetic tall card fixture.
3. **Three ranking modes compared** on the same labelled rows:
   - `cues`: existing scan class order (`junk-candidate` 1.0, `review` 0.5,
     `keep` 0.0);
   - `zero_shot`: embedding `junk_score`;
   - `zero_shot+text_ratio`: weighted average of the embedding `junk_score`
     and the PP-OCRv5 text-area ratio (fraction of the detector probability
     map above threshold; `--alpha`, default 0.5).
   Ranking metrics: ROC AUC, recall at keeper false-flag rate <=1%, and the
   keeper false-flag rate needed for 95% junk recall. No threshold is chosen
   or shipped by this runner.
4. **Never propagate a label across a perceptual-hash group**: scores are
   computed per item; `--phash` only reports group counts as a diagnostic.
   A near-duplicate pair with different text/embedding evidence keeps two
   independent scores and two independent labels.

## Measurements

- Public metadata (verified via API, no weight download): sizes, SHA-256 and
  commit hashes in the table above; model-card licences.
- **Model latency, peak RAM, and quality on synthetic or owner-labelled
  images: PENDING** - weights were not downloaded (no consent). The card
  latencies above are quoted from the card, not measured on this host; do not
  treat them as benchmark results.
- Mock tests exercise the runner end-to-end without downloads, numpy or
  onnxruntime (synthetic vectors/embeddings/text ratios, ffmpeg tall-card
  fixture, scoring math, ranking metrics, privacy, exit codes).
- Owner-label columns (false-flag rate on keepers, junk recall, comparison
  against cues) are **PENDING (owner)** using the #636 harness.

## Preprocessing notes and limits

- CLIP preprocess follows the Xenova `preprocessor_config.json`: 224 px
  shortest edge + center crop, CLIP mean/std, bicubic. `--pad-square` changes
  the fit to full-frame letterbox for the tall-card test (centred pad; images
  are converted to RGB before pad/crop so odd-dimension 4:2:0 JPEGs work).
- SigLIP2 follows `preprocessor_config.json` (224x224, mean/std 0.5, bilinear);
  the runner stretches to 224x224 as an approximation because the config has
  no crop field. Parity with upstream PyTorch is not validated.
- PP-OCRv5 detection normally resizes with PaddleOCR's `DetResizeForTest`
  (dynamic, multiple of 32). The runner uses a fixed 736 px pad-square
  approximation and threshold 0.3; the text-area ratio is rescaled by the
  non-padding content fraction so letterbox bars do not dilute tall cards.
  It is a text-area feature only, not OCR text, and its parity is unverified
  until weights are downloaded and compared. No OCR text is stored or printed
  (P12).
- The embedding output is selected by output name (prefers `image_embeds` /
  projected embedding over `last_hidden_state`); if no preferred name exists
  the runner fails instead of silently pooling the wrong tensor, and
  `--embedding-output NAME` selects an explicit output.
- One placeholder/missing/undecodable item is counted as `skipped_items` with
  an aggregate `skipped_by_reason` breakdown and never aborts the whole
  report; if every item is skipped the run exits 1.
- Weight files never live in the repo or CI. Downloads are refused unless
  pinned by SHA-256/size and the owner sees licence/size and consents.
- `declutter_scan.py` never imports this module; with the option off, scan
  outputs are unchanged and no model dependency is needed.

## Go / no-go

**NO-GO for integrating embeddings into the scan now.** The v1 scan stays
metadata-only and free of ONNX/numpy dependencies. Reasons: no downloaded
weights (latency/accuracy unmeasured here), no owner labels for the
false-flag/junk-recall trade-off, and CLIP's upstream deployment caveat.
First candidate for a future consented evaluation: **CLIP ViT-B/32 int8 with
pad-to-square and precomputed zero-shot vectors**; second: SigLIP2 int8;
PP-OCRv5 det only as the text-area feature. A future go requires #636 labels
showing lower false-flag rate on keepers at equal junk recall with no new
misses; only then would an explicit opt-in scan flag be considered. Until
then this remains an experimental local harness.

## Usage

```bash
# list candidates and rejected entries (no network, no weights)
python3 -I scripts/declutter_bakeoff.py --list
# show cache state / verify a downloaded pinned file
python3 -I scripts/declutter_fetch_models.py --list
# after the licence/size is shown and the owner agrees:
python3 -I scripts/declutter_fetch_models.py --manifest scripts/declutter_bakeoff_models.json \
    --only clip-vit-b32-vision-int8 --yes
# mock run (CI-safe: no download, no numpy/onnxruntime):
python3 -I scripts/declutter_bakeoff.py --mock mock.json --vectors vectors.json \
    --labels labels.csv --json
# real run once weights and vectors exist (isolated venv recommended):
python3 -I scripts/declutter_bakeoff.py --model clip-vit-b32-vision-int8 \
    --vectors vectors.json --labels labels.csv --pad-square \
    --scores-out scores.csv --out report.json
```

Isolated venv (opt-in, after consent; keep numpy/onnxruntime out of system
Python):

```bash
python3 -m venv "$XDG_CACHE_HOME/media-declutter/venv"
"$XDG_CACHE_HOME/media-declutter/venv/bin/pip" install numpy onnxruntime==1.32.0
"$XDG_CACHE_HOME/media-declutter/venv/bin/python" -I scripts/declutter_bakeoff.py \
    --list
```

Exit codes: 0 ok, 1 refused/failed (bad data, uncached model, missing
numpy/onnxruntime), 2 usage. Reports are aggregate counts/numbers only;
`--scores-out` is a private local CSV with `path` and score columns and no
label column.
