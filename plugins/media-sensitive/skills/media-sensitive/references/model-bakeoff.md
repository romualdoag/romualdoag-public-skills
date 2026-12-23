# Second-opinion model bakeoff (#612)

Goal: find a second opinion less correlated with the detector on beach/pool
images to reduce false positives, without losing recall. Candidates come from
model cards; published accuracies use private sets and are not comparable, and
none publishes a family-photo false-positive rate. **Label-dependent columns
are PENDING owner labels** — no review-rate number is fabricated here.

## How measurements were made

- Host: Linux x86_64 (Intel Core i7-7700T, 8 threads), Python 3.13.5,
  onnxruntime 1.32.0 (CPUExecutionProvider only; no GPU provider available on
  this host), numpy 2.5.3, 2026-12-23.
- Fixtures: 6 synthetic benign images generated with ffmpeg (solid black,
  solid white, skin-tone solid, skin-tone gradient, test pattern, noise);
  no user media, no explicit images.
- Runner: `scripts/bakeoff.py --model NAME --repeat 5 --json` (batch 1,
  warmup excluded, `preprocess_ms` = ffmpeg decode + normalize, `infer_ms` =
  `session.run`, `total_ms` = both). Values below are medians over 30 runs
  (6 fixtures x 5); single-host numbers, not a cross-machine benchmark.
- Weights were downloaded from the pinned Hugging Face commit; the LFS oid
  equals the SHA-256 in `scripts/bakeoff_models.json` and the size matches.
- Preprocessing comes from the upstream configs; the runner uses the skill's
  ffmpeg bilinear exact resize for entries without a filter spec, and an exact
  numpy Catmull–Rom resize for entries that declare `"resize_filter":
  "catmullrom"` (Marqo, per its conversion manifest; #623). The upstream timm
  config for Marqo instead specifies bicubic centre crop `crop_pct=1.0`, and
  the model card example uses Pillow bicubic, so score parity with upstream
  PyTorch was **not** validated. `--resize-filter bilinear|catmullrom` can
  compare the two paths; the synthetic-fixture parity measurement and limits
  are in [tiebreak-models.md](tiebreak-models.md#marqo-preprocessing-parity-623).
  Raw synthetic scores are listed in the JSON report only as a sanity signal,
  not as a quality metric.

## Candidate table

| Candidate | Licence | ONNX size | SHA-256 (pinned) | CPU infer median (ms/img) | CPU total median (ms/img) | GPU | Review rate at equal recall | Status |
|---|---|---|---|---|---|---|---|---|
| **AdamCodd vit-base int8** (current default) | Apache-2.0 | 88,500,985 B | `432763a6…6a7404` | 304.4 | 391.4 | not measured here | baseline | shipped default; not changed |
| Marqo nsfw-image-detection-384 ONNX (KanariKanaru conversion) | Apache-2.0 | 22,450,633 B | `e9350e57…1c24d2` | 51.9 | 140.7 | not measured (no GPU here) | **PENDING owner labels** | experimental, downloadable, hash-pinned |
| OwenElliott image-safety-classifier-s ONNX | MIT (Apache-2.0 SwiftFormer backbone) | 23,701,765 B | `fef443ed…6f017e7` | 18.5 | 103.7 | not measured (no GPU here) | **PENDING owner labels** | experimental, downloadable, hash-pinned |
| OwenElliott image-safety-classifier-m ONNX | MIT (Apache-2.0 SwiftFormer backbone) | 46,308,944 B | `ddef8084…b3aee7` | not measured | not measured | not measured | **PENDING owner labels** | pinned in registry; larger variant not in the card's 13-24 MB range |
| Falconsai nsfw_image_detection ONNX int8 (onnx-community) | Apache-2.0 (base; community ONNX licence field empty, confirm) | 87,333,629 B | `bdc94149…03920` | 123.5 | 206.4 | not measured (no GPU here) | **PENDING owner labels** | experimental, downloadable, hash-pinned |
| Freepik nsfw_image_detector | MIT | no ONNX (172,725,672 B safetensors) | `024a9d48…daa7ab` | not runnable | not runnable | — | **PENDING owner labels** | no ONNX published; not evaluated |
| NudeNet 640m | AGPL-3.0 (same caveats as 320n) | ~104 MB reported | no verified pin | not measured | not measured | — | **PENDING owner labels** | borderline items only; no hash/official anonymous URL; not downloadable/evaluated |
| Optional small local VLM | undecided | — | — | — | — | — | — | planned re-rank of `review` only, **never auto-clear**; not implemented/evaluated |

CPU load time (ms) in the same run: AdamCodd int8 277.9, Marqo 148.1,
OwenElliott-s 151.2, Falconsai int8 278.7. GPU column is pending: this host
exposes only `AzureExecutionProvider`/`CPUExecutionProvider`; the runner
accepts `--provider cuda|dml|coreml`, refuses when the provider is unavailable
and never reports a CPU fallback as GPU. Re-run on a GPU machine with the same
command to fill that column.

## Recommendation

**Keep AdamCodd vit-base int8 as the default second opinion; do not adopt a
candidate yet.** The permissive candidates (Marqo, OwenElliott-s) are smaller
and faster on CPU and hash-pinned, but with **no owner labels** there is no
evidence about review rate at equal recall on beach/pool images — the exact
question this card exists to answer. The raw synthetic scores also show why
labels matter: some candidates score benign skin-tone/gradient fixtures high
(e.g. Marqo skin-tone gradient 0.66, black 0.36) and others score them mid
(OwenElliott ~0.38-0.48); none of that is a false-positive rate without owner
labels.

Next owner step (uses the #611 harness):

1. Label a review sample plus a random safe sample with
   `scripts/eval_review.py --sample-safe ...` and the review UI.
2. Score those local images with a candidate:
   `python3 -I scripts/bakeoff.py --model marqo-nsfw-384-onnx --score-paths sample-paths.txt --scores-out candidate-scores.csv`
   (or `owenelliott-safety-s-onnx`; `falconsai-nsfw-int8-onnx`). The scores
   CSV stays local (`path,score`).
3. Compare at equal recall with the harness:
   `python3 -I scripts/eval_review.py --plan OUT/plan.json --labels labels.csv --second-scores candidate-scores.csv --recall-floor 0.95`.
4. Adopt only if the harness shows a lower review rate at the same recall
   floor without new misses; then add the model as an explicit opt-in with its
   hash-pinned entry (and confirm the community ONNX conversion licence for
   Falconsai). Until then the scan uses the single default second opinion.

## latentdivergence/nsfw-detector-384-int8 (#627): REJECTED (not adopted)

Checked the model card, provenance and base model on 2026-12-23 (Hugging
Face API + README; **not downloaded or run** — desk check, no download
consent):

- Repo `latentdivergence/nsfw-detector-384-int8`, commit
  `fdfca4fcc67b9c840e1355ceca46efba4ae78f43`, Apache-2.0 tag, one artifact
  `model.onnx` (7,954,361 B, LFS SHA-256
  `c1dbe5e907691155cf2bc58658a9cfa8e2f00cc70d7c79692c925e31f1dcf2d5`), no
  LICENSE file in the repo (tag only). 0 downloads / 0 likes at consult time.
- Model card and HF tags declare `base_model:
  Marqo/nsfw-image-detection-384` (quantized); the card says it is a
  weight-only int8 build (MatMulNBits block 128, 22.5 MB -> 8.0 MB) "used as
  the output safety classifier in Latent Studio", claims ~0.007 agreement
  with the fp32 graph and quotes clothed/summer-dress/swimwear/bikini p(nsfw)
  of 0.055-0.096. Those are single-author, unverified claims with no dataset,
  protocol, independent benchmark or owner labels.
- It is a **quantized re-export of the same base model already wired as the
  #621/#623 extra pass** (`marqo-nsfw-384-onnx`, Apache-2.0, 22.5 MB, pinned
  hash, measured in the table above). Adding it would give a second vote
  correlated with the existing Marqo pass, not the architecturally different
  opinion the #621 funnel design asks for, and there is no accuracy evidence
  on family media (beach/pool is the known failure mode).

**Decision: REJECT for now.** No registry entry and no `tiebreak.py` pass were
added; the #621 extra-pass model stays `marqo-nsfw-384-onnx`. Revisit only if
the owner consents to download it and supplies #611 labels showing the int8
variant keeps Marqo's separation on swimwear/beach at the smaller size; even
then compare its scores directly against the pinned Marqo artifact on the
same frames (or quantize the pinned Marqo weights in-house) before trusting
an unvetted third-party quantization.

## Download and registry

`scripts/bakeoff_models.json` is the experimental registry (not read by
`scan.py` or `fetch_models.py` defaults). Every ready entry pins a Hugging Face
commit URL, SHA-256 and size; `fetch_models.py` verifies them and refuses
mismatches. Download only after showing the user the licence/size and getting
consent:

```bash
python3 -I scripts/fetch_models.py --manifest scripts/bakeoff_models.json \
    --only marqo-nsfw-384-onnx --yes
python3 -I scripts/fetch_models.py --manifest scripts/bakeoff_models.json \
    --only owenelliott-safety-s-onnx --yes
python3 -I scripts/fetch_models.py --manifest scripts/bakeoff_models.json \
    --only falconsai-nsfw-int8-onnx --yes
```

`bakeoff.py --list` shows the registry and cache-independent metadata;
`bakeoff.py --onnx PATH --pin SHA256 --preprocess JSON` runs any local ONNX
with an explicit pin and preprocessing. Exit codes: 0 ok, 1 refused/failed
(missing/invalid model, bad pin, provider unavailable), 2 usage.

The runner is the experimental option: it never changes the scan default,
never auto-clears anything, and stores no labels. Freepik stays `no-onnx`,
NudeNet 640m stays `planned` (AGPL-3.0, borderline only), and the optional VLM
stays planned for `review` re-ranking only, never auto-clear.

## Using a candidate as an opt-in extra pass (#621/#623)

`marqo-nsfw-384-onnx` is wired as the first extra review pass through
`scripts/tiebreak.py` (one model per run, `review` units only, own resumable
journal, advisory buckets, quorum rule across multiple models). The default
scan and its single AdamCodd second opinion are untouched. See
[tiebreak-models.md](tiebreak-models.md) for the flags, outputs, quorum,
preprocessing parity and what was not validated:

```bash
python3 -I scripts/fetch_models.py --manifest scripts/bakeoff_models.json \
    --only marqo-nsfw-384-onnx --yes   # only after user consent (licence/size shown)
python3 -I scripts/tiebreak.py --out OUT --tiebreak-model marqo-nsfw-384-onnx
```
