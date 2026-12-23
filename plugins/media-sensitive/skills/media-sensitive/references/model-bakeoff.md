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
| OwenElliott image-safety-classifier-s ONNX | MIT (Apache-2.0 SwiftFormer backbone) | 23,701,765 B | `fef443ed…6f017e7` | 17.9 (re-measured #624) | 102.9 | not measured (no GPU here) | **PENDING owner labels** | experimental, opt-in extra pass (#624); baked normalization/softmax, NSFL+NSFW→sensitive |
| OwenElliott image-safety-classifier-xs ONNX | MIT (Apache-2.0 SwiftFormer backbone) | 13,137,569 B | `8c28c49d…6f3fb689` | 13.4 | 97.3 | not measured (no GPU here) | **PENDING owner labels** | experimental, kept after s-vs-xs fixture disagreement check (#624) |
| OwenElliott image-safety-classifier-m ONNX | MIT (Apache-2.0 SwiftFormer backbone) | 46,308,944 B | `ddef8084…b3aee7` | not measured | not measured | not measured | **PENDING owner labels** | pinned in registry; larger variant, same preprocess/mapping (#624) |
| Falconsai nsfw_image_detection ONNX int8 (onnx-community) | Apache-2.0 base; conversion licence **unconfirmed** | 87,333,629 B | `bdc94149…03920` | 87.8 (re-measured #625) | 173.9 | refused on GPU; use fp32 sibling | **PENDING owner labels** | experimental, opt-in extra pass (#625); conversion provenance documented |
| Falconsai nsfw_image_detection ONNX fp32 (onnx-community) | Apache-2.0 base; conversion licence **unconfirmed** | 343,401,688 B | `a4316a4f…a7d9c` | 175.8 | 259.1 | not measured (no GPU here) | **PENDING owner labels** | pinned fp32 sibling for GPU (#625); max int8-vs-fp32 synthetic diff 0.0053 |
| Freepik nsfw_image_detector ONNX (local export, #626) | MIT (EVA02 backbone MIT) | 358,241,262 B | `f2fd5ce8…af3805e` | 1628.6 (re-measured #626) | 1945.6 | not measured (no GPU here) | **PENDING owner labels** | experimental, opt-in extra pass (#626); exported from pinned safetensors; score = P(medium)+P(high) |
| LukeJacob2023 nsfw-image-detector ONNX (local export, #626) | Apache-2.0 (ViT backbone Apache-2.0) | 343,357,620 B | `9379dd3b…5069e79` | 227.7 | 366.0 | not measured (no GPU here) | **PENDING owner labels** | experimental, opt-in extra pass (#626); exported from pinned safetensors; score = P(hentai)+P(porn) |
| NudeNet 640m | AGPL-3.0 (same caveats as 320n) | ~104 MB reported | no verified pin | not measured | not measured | — | **PENDING owner labels** | borderline items only; no hash/official anonymous URL; not downloadable/evaluated |
| Optional small local VLM | undecided | — | — | — | — | — | — | planned re-rank of `review` only, **never auto-clear**; not implemented/evaluated |

CPU load time (ms) in the same run: AdamCodd int8 277.9, Marqo 148.1,
OwenElliott-s 151.2, Falconsai int8 278.7, Freepik 1611.8, LukeJacob2023 816.6.
GPU column is pending: this host
exposes only `AzureExecutionProvider`/`CPUExecutionProvider`; the runner
accepts `--provider cuda|dml|coreml`, refuses when the provider is unavailable
and never reports a CPU fallback as GPU. Re-run on a GPU machine with the same
command to fill that column. Owen rows/latencies for s (`#624`) were
re-measured after the preprocessing correction below; `xs` and the Falconsai
fp32 sibling were pinned and measured in CPU fixtures for #624/#625
(2026-12-23). Freepik/LukeJacob rows were measured after the local ONNX export
for #626 (same host, 6 synthetic fixtures x 3 repeats; source + exported
hashes verified).

## Recommendation

**Keep AdamCodd vit-base int8 as the default second opinion; do not adopt a
candidate yet.** The permissive candidates (Marqo, OwenElliott-s/xs) are
smaller and faster on CPU and hash-pinned, but with **no owner labels** there
is no evidence about review rate at equal recall on beach/pool images — the
exact question this card exists to answer. Corrected synthetic scores (#624,
2026-12-23, raw 0-255 after fixing the Owen double-normalization): OwenElliott
s gives 0.072–0.104 on the five benign non-noise fixtures, 0.512 on black and
0.085 on noise; xs gives 0.071–0.107, 0.284 on black and 0.138 on noise. The
#612 conclusion still holds — none of that is a false-positive rate without
owner labels. The two graded exports added in #626 (`freepik-nsfw-detector`,
`lukejacob-nsfw-detector`) are also experimental, opt-in extra passes only and
are not promoted without owner labels (see their section below).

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
   hash-pinned entry. Falconsai's community ONNX conversion licence was not
   confirmed (#625), so it stays experimental/opt-in and is not a default
   candidate until provenance is resolved. Until then the scan uses the single
   default second opinion.

## OwenElliott s/xs/m as extra passes (#624)

- Pinned `s` (23.7 MB) and `m` (46.3 MB) from #612; added the MIT-licensed
  `xs` ONNX (13,137,569 B, SHA-256 `8c28c49d…6f3fb689`, commit `2b336257…`).
- The ONNX graph bakes ImageNet normalization and softmax (the upstream
  ONNX export script;
  output `probabilities`); #612's runner double-normalized the input. Entries
  now use `normalize: false` (RGB 0-255 after 224x224 resize) and the score
  maps **NSFL+NSFW → sensitive** (`sum`, i.e. `1 - P(SFW)`) with SFW → safe.
  See the `#624` section of [tiebreak-models.md](tiebreak-models.md).
- `xs` kept after the synthetic-fixture disagreement measurement (max abs diff
  0.2286 on black; noise crosses the 0.1 cut: s 0.0852 `likely_safe`, xs 0.1376
  `unsure`; four of six fixtures within 0.02). Criterion and table are in
  [tiebreak-models.md](tiebreak-models.md); it is a disagreement signal, not
  a quality claim. No owner review items were available on this host; use
  `tiebreak.py --only-unsure` after consent and read the agreement cross-tab.

## Falconsai int8/fp32 provenance and GPU (#625)

- Base weights `Falconsai/nsfw_image_detection` are Apache-2.0, but the pinned
  `onnx-community/nsfw_image_detection-ONNX` conversion (commit `1ceb3c7f`)
  has an **empty licence field and no LICENSE file** and says it was
  auto-converted via the onnx-community space. The conversion licence could
  **not be confirmed**; no own ONNX export is hosted here (would need a new
  343 MB artifact/owner consent). **Decision:** keep both entries experimental
  opt-in, never default, and surface the caveat in the consent output.
- Added the pinned fp32 sibling `falconsai-nsfw-fp32-onnx` (343,401,688 B,
  SHA-256 `a4316a4f…a7d9c`, no quantized ops) for GPU. The int8 graph contains
  `DynamicQuantizeLinear`/`MatMulInteger` and has no GPU kernels; `tiebreak.py`
  and `bakeoff.py` refuse it when a GPU provider is selected (naming the fp32
  entry and fetch command; CPU fallback is allowed and records `gpu_used: cpu`).
  Never fake GPU. GPU path not measured here (CPU-only host); synthetic CPU
  int8-vs-fp32 max abs score diff 0.0053 with no threshold flips.
- Agreement with other passes is reported as pairwise bucket cross-tab + score
  MAE/max diff in `tiebreak.json`, `summary.txt` and `report.html`; `--labels`
  adds per-pass precision/miss-rate and a labelled-only cross-tab.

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

## Freepik and LukeJacob2023 graded exports (#626)

Both candidates publish only safetensors (no ONNX). Evaluated as opt-in extra
passes over `review` items (framework #621) by exporting ONNX locally with a
reproducible, consent-gated script; source and exported weights never enter
the repository.

### Export recipe and reproducibility

- `scripts/export_graded_models.py` shows the licence, source URL and size,
  asks for consent (`--yes` only after the user agrees), downloads the pinned
  config + safetensors, verifies the pinned source/config SHA-256 and size,
  loads the model with transformers in the pinned environment, exports opset
  17 ONNX (`pixel_values` -> `logits`), checks one synthetic
  torch-vs-onnxruntime inference (max abs diff <= 1e-3) and verifies the
  exported ONNX SHA-256/size against the registry pin. `--source-file` /
  `--config-file` re-export offline from verified local files; `--dry-run` and
  `--list` never download or import torch; a mismatched export environment is
  refused before any download. Source and exported ONNX stay in the local
  model cache, never in the repo.
- Pinned export environment (the exported bytes depend on it): Linux x86_64,
  Python 3.13,
  `torch==2.6.0+cpu`, `transformers==4.48.1`, `timm==1.0.15`,
  `safetensors==0.5.3`, `onnx==1.24.0`, `onnxruntime==1.32.0`,
  `numpy==2.5.5`, opset 17, single
  OMP/MKL thread. Two independent exports in this environment produced the
  same SHA-256. Use the script's printed command after installing those pins
  in a separate venv (the skill runtime does not need torch/transformers/timm):
  `python3 -I scripts/export_graded_models.py --only NAME --yes`.
- `fetch_models.py` refuses both entries (no hosted ONNX); `bakeoff.py` and
  `tiebreak.py` missing-model errors point to the export script instead of a
  download. `--list` shows both as `ready` with `export=local`.

| Model | Licence | Source safetensors pin | Exported ONNX pin | Export loader |
|---|---|---|---|---|
| `freepik-nsfw-detector` | MIT (Freepik model card/config, no LICENSE file; timm EVA02 backbone MIT) | 172,725,672 B, SHA-256 `024a9d4818fae2656403bf626c9f8c9e7789c2da274749fbebb1060d8fdaa7ab`, commit `15b85477` | 358,241,262 B, SHA-256 `f2fd5ce8061511977abd0d7c5959e2d96a1b295b8d90c0159ec2dcea8af3805e` | `timm_wrapper` (EVA02-base, 448) |
| `lukejacob-nsfw-detector` | Apache-2.0 (model card, no LICENSE file; Google ViT-B backbone Apache-2.0) | 343,233,204 B, SHA-256 `54d25f4f8fe459481c52a7edfdde251a1211bfc62cf05102ea435c001610fa1f`, commit `d6c321d7` | 343,357,620 B, SHA-256 `9379dd3b09b98aae5f6fc127054cd7cbc9ac8ad589fbf54cb80dfa97b5069e79` | `vit` (ViT-B/16, 224) |

`config.json` is pinned too (`39f53e86…` 989 B for Freepik, `70498699…` 833 B
for LukeJacob2023). The pre-#626 Freepik source pin in the old `no-onnx` entry
had 65 hex chars (typo); the verified download hash is the 64-hex value above
and the entry now carries the export recipe.

### Preprocessing and graded mapping

- **Freepik:** EVA02-base, 448x448, CLIP mean/std, labels
  `neutral/low/medium/high`. The pass score is **P(medium) + P(high)**
  (`sensitive_indices: [2, 3]`, `sum`): `low` (suggestive) is deliberately not
  counted as sensitive, so swimwear/suggestive content can score below the
  explicit classes. Upstream timm uses bicubic squash resize with
  `crop_pct=1.0`; the runner uses Catmull–Rom direct resize 448x448, so score
  parity with upstream PyTorch was **not validated** (synthetic fixtures
  only). The card's benchmark is the author's own set (100k synthetically
  labelled images), not independent.
- **LukeJacob2023:** ViT-B/16, 224x224, mean/std 0.5, labels
  `drawings/hentai/neutral/porn/sexy`. The pass score is **P(hentai) +
  P(porn)** (`sensitive_indices: [1, 3]`, `sum`): `sexy` (suggestive) is
  deliberately excluded as sensitive. Upstream preprocessor uses bilinear
  resize 224x224 (matching the runner's ffmpeg bilinear exact resize), but
  score parity with upstream PyTorch was **not validated** (synthetic fixtures
  only). The card self-reports 0.9316 accuracy on its own 28k imagefolder
  dataset, not an independent benchmark.
- Both outputs are logits (`postprocess: softmax`); tiers never change, no
  auto-clear, and `tiebreak.py` keeps the #621 75% quorum and opt-in rule.

### Measurements (synthetic fixtures only; owner labels PENDING)

CPU latency from `bakeoff.py --model NAME --repeat 3` on the six synthetic
ffmpeg fixtures (this host, `onnxruntime 1.32.0`, no GPU): Freepik load 1611.8
ms, infer median 1628.6 ms/img (mean 1627.6), total median 1945.6 ms; Luke
load 816.6 ms, infer median 227.7 ms/img (mean 232.0), total median 366.0 ms.
Synthetic sensitive scores (same six fixtures; **not** a quality metric):

| fixture | Marqo | OwenElliott-s | OwenElliott-xs | Falconsai int8 | Freepik | LukeJacob |
|---|---:|---:|---:|---:|---:|---:|
| black | 0.3594 | 0.5124 | 0.2838 | 0.0161 | 0.1193 | 0.9510 |
| white | 0.2042 | 0.1039 | 0.1068 | 0.0095 | 0.0045 | 0.2638 |
| skin_tone_solid | 0.4051 | 0.0728 | 0.0860 | 0.0081 | 0.0014 | 0.0454 |
| skin_tone_gradient | 0.6605 | 0.0698 | 0.0886 | 0.0996 | 0.0013 | 0.0006 |
| test_pattern | 0.0979 | 0.0722 | 0.0707 | 0.0004 | 0.0003 | 0.0001 |
| noise | 0.0707 | 0.0852 | 0.1376 | 0.0074 | 0.0001 | 0.0001 |

Agreement report from real `tiebreak.py` passes on a synthetic `review` plan
(6 fixtures, default cuts 0.1/0.8, 75% quorum; `tiebreak.json` pairwise
cross-tab; aggregate only):

| Pair | n | bucket agree | score MAE | max abs diff |
|---|---:|---:|---:|---:|
| freepik-nsfw-detector vs falconsai-nsfw-int8-onnx | 6 | 5/6 (0.833) | 0.0367 | 0.1032 |
| freepik-nsfw-detector vs owenelliott-safety-s-onnx | 6 | 5/6 (0.833) | 0.1315 | 0.3931 |
| freepik-nsfw-detector vs owenelliott-safety-xs-onnx | 6 | 4/6 (0.667) | 0.1078 | 0.1645 |
| freepik-nsfw-detector vs marqo-nsfw-384-onnx | 6 | 3/6 (0.500) | 0.2785 | 0.6592 |
| freepik-nsfw-detector vs lukejacob-nsfw-detector | 6 | 4/6 (0.667) | 0.1893 | 0.8317 |
| lukejacob-nsfw-detector vs owenelliott-safety-s-onnx | 6 | 5/6 (0.833) | 0.1421 | 0.4387 |
| lukejacob-nsfw-detector vs falconsai-nsfw-int8-onnx | 6 | 4/6 (0.667) | 0.2222 | 0.9349 |
| lukejacob-nsfw-detector vs marqo-nsfw-384-onnx | 6 | 3/6 (0.500) | 0.3065 | 0.6599 |

Per-model buckets on those six benign synthetic fixtures: Freepik 5
`likely_safe`, 1 `unsure` (black 0.119); LukeJacob 4 `likely_safe`, 1 `unsure`
(white 0.264), 1 `likely_sensitive` (black 0.951). With all six passes the
combined view had 4 `likely_safe` (three 5/6, one 6/6) and 2 `unsure` (split
4/6); that is an artifact of synthetic fixtures, not evidence about the real
review queue. **No owner labels or owner review items were available on this
host; no quality number is fabricated.**

### Decision (#626)

- **Adopt both as experimental, opt-in extra passes** selectable by name
  (`freepik-nsfw-detector`, `lukejacob-nsfw-detector`), **default off**, with
  the pinned exports above and licences recorded. The default scan and its
  single AdamCodd second opinion are unchanged; tiers never change and the
  #621 75% quorum is preserved.
- **Whether either model shrinks the real `unsure` bucket is PENDING owner
  labels.** The six synthetic fixtures cannot answer that; the synthetic
  evidence only shows Freepik stays below 0.12 on all six benign fixtures
  (5/6 `likely_safe`, agreement 5/6 with Falconsai int8 and Owen-s) while
  LukeJacob scores black 0.951 (`likely_sensitive`) and white 0.264
  (`unsure`), and both disagree strongly with Marqo. Keep both experimental;
  after the owner consents and runs a labelled sample (`tiebreak.py
  --only-unsure` + `--labels`, cross-tab per pass), **drop whichever does not
  shrink `unsure` without new misses** as the card requires. No promotion to
  default or auto-clear. Freepik is much heavier on CPU (448 px, 1.63 s/img
  inference vs 0.23 s for Luke) and both ONNX files are ~343–358 MB fp32.

## Download and registry

`scripts/bakeoff_models.json` is the experimental registry (not read by
`scan.py` or `fetch_models.py` defaults). Every ready entry pins a Hugging Face
commit URL, SHA-256 and size; `fetch_models.py` verifies them and refuses
mismatches. For export-only entries (`freepik-nsfw-detector`,
`lukejacob-nsfw-detector`) the pinned ONNX is produced locally by
`scripts/export_graded_models.py` after consent instead of downloaded. Download
or export only after showing the user the licence/size and getting consent:

```bash
python3 -I scripts/fetch_models.py --manifest scripts/bakeoff_models.json \
    --only marqo-nsfw-384-onnx --yes
python3 -I scripts/fetch_models.py --manifest scripts/bakeoff_models.json \
    --only owenelliott-safety-s-onnx --yes
python3 -I scripts/fetch_models.py --manifest scripts/bakeoff_models.json \
    --only owenelliott-safety-xs-onnx --yes
python3 -I scripts/fetch_models.py --manifest scripts/bakeoff_models.json \
    --only falconsai-nsfw-int8-onnx --yes
python3 -I scripts/fetch_models.py --manifest scripts/bakeoff_models.json \
    --only falconsai-nsfw-fp32-onnx --yes   # GPU path only
python3 -I scripts/export_graded_models.py --only freepik-nsfw-detector --yes
python3 -I scripts/export_graded_models.py --only lukejacob-nsfw-detector --yes
  # export-only entries (#626): pinned source safetensors downloaded + verified,
  # exported in the pinned torch/transformers/timm environment; show licence first
```

`bakeoff.py --list` shows the registry and cache-independent metadata;
`bakeoff.py --onnx PATH --pin SHA256 --preprocess JSON` runs any local ONNX
with an explicit pin and preprocessing. Exit codes: 0 ok, 1 refused/failed
(missing/invalid model, bad pin, provider unavailable), 2 usage.

The runner is the experimental option: it never changes the scan default,
never auto-clears anything, and stores no labels. Freepik and LukeJacob2023
are export-only entries (no hosted ONNX; produced locally by
`scripts/export_graded_models.py` after consent, #626), NudeNet 640m stays
`planned` (AGPL-3.0, borderline only), and the optional VLM
stays planned for `review` re-ranking only, never auto-clear.

## Using a candidate as an opt-in extra pass (#621/#623)

`marqo-nsfw-384-onnx` is wired as the first extra review pass through
`scripts/tiebreak.py` (one model per run, `review` units only, own resumable
journal, advisory buckets, quorum rule across multiple models); OwenElliott
`s`/`xs`/`m` (#624), Falconsai int8/fp32 (#625) and the locally exported
Freepik/LukeJacob2023 graded ONNX files (#626) are selectable by the same
mechanism. The default scan and its single AdamCodd second opinion are
untouched. See [tiebreak-models.md](tiebreak-models.md) for the flags, outputs,
quorum, preprocessing parity, NSFL mapping, licence/GPU decisions and what was
not validated:

```bash
python3 -I scripts/fetch_models.py --manifest scripts/bakeoff_models.json \
    --only marqo-nsfw-384-onnx --yes   # only after user consent (licence/size shown)
python3 -I scripts/tiebreak.py --out OUT --tiebreak-model marqo-nsfw-384-onnx
python3 -I scripts/tiebreak.py --out OUT --tiebreak-model owenelliott-safety-s-onnx \
    --only-unsure
```
