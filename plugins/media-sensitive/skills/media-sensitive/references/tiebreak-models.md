# Extra review passes (opt-in local tie-break models, #621/#623/#624/#625)

`scripts/tiebreak.py` adds **opt-in extra opinions** on `review` units only.
It is separate from the remote host-agent tie-break export (`references/tie-break.md`,
`--export-review` / `merge_tie_break.py`): this page is local ONNX inference,
no network, no API, no upload.

The first pass is unchanged: `scan.py` still runs the two default models over
the whole library. Without running `tiebreak.py`, every scan output is
byte-identical to the previous release (no extra columns, files or keys).

## Owner's design rules (#621)

1. **First pass unchanged:** the two default models run over the whole library.
2. **Extra passes are opt-in, one model per run, `review` only:** `tiebreak.py`
   reads `OUT/plan.json`, scores only units whose tier is `review` (never
   `sensitive` or `safe`) and reuses the stored frame times/scores from the
   first pass (the most suspicious N frames, default 5).
3. **Each pass is its own run with its own journal:** `OUT/tiebreak-<model>.jsonl`
   (one line per unit, append + fsync) resumes: already-scored units with the
   same frames/file identity are reused, killed runs continue, `--no-resume`
   forces a full pass. A changed plan/file identity invalidates that unit.
4. **A later pass can start from the previous pass's unsure items:**
   `--only-unsure` scores only `review` units the earlier passes left `unsure`
   (or never scored). Units already decided by an earlier model keep their
   single-model vote because the funnel pass does not score them.
5. **Every pass keeps its scores:** `OUT/tiebreak.json` stores per-pass per-unit
   scores and frame details; `report.csv`, `review.csv` and `report.html` show
   the combined bucket, score, agreement and per-model scores so agreement is
   visible.
6. **A pass only scores and groups:** it never changes a tier, never
   auto-clears, never moves a file, never writes inside the scanned folders.
   Moving an item to `sensitive` stays the owner's explicit decision in
   `review.csv` / `labels.csv` and `apply.py`.
7. **Quorum (`--tiebreak-quorum`, default 0.75):** with N models that scored an
   item, a bucket only closes with `ceil(0.75 * N)` votes: 3 of 4 or 4 of 4
   close, 2 of 4 is a split -> `unsure`; 3 models require unanimity (3/3),
   2 models require 2/2. With **one** model the bucket is that model's opinion
   and the agreement says `single` (no quorum is pretended).

## Usage

```bash
# 1) normal first pass (unchanged)
python3 -I scripts/scan.py ROOT --out OUT

# 2) opt-in extra pass, one model per run (fetch only after the user agrees)
python3 -I scripts/fetch_models.py --manifest scripts/bakeoff_models.json \
    --only marqo-nsfw-384-onnx --yes   # only after consent (shows licence/size)
python3 -I scripts/tiebreak.py --out OUT --tiebreak-model marqo-nsfw-384-onnx

# 3) OwenElliott extra passes (#624): s, xs or m; funnel on unsure only
python3 -I scripts/fetch_models.py --manifest scripts/bakeoff_models.json \
    --only owenelliott-safety-s-onnx --yes
python3 -I scripts/tiebreak.py --out OUT --tiebreak-model owenelliott-safety-s-onnx \
    --only-unsure
python3 -I scripts/tiebreak.py --out OUT --tiebreak-model owenelliott-safety-xs-onnx

# 4) Falconsai (#625): int8 on CPU; fp32 on GPU (int8 is refused on GPU)
python3 -I scripts/fetch_models.py --manifest scripts/bakeoff_models.json \
    --only falconsai-nsfw-int8-onnx --yes
python3 -I scripts/tiebreak.py --out OUT --tiebreak-model falconsai-nsfw-int8-onnx
python3 -I scripts/fetch_models.py --manifest scripts/bakeoff_models.json \
    --only falconsai-nsfw-fp32-onnx --yes
python3 -I scripts/tiebreak.py --out OUT --tiebreak-model falconsai-nsfw-fp32-onnx \
    --gpu-provider cuda

# 5) graded exports (#626): no hosted ONNX; export locally after user agreement
python3 -I scripts/export_graded_models.py --only freepik-nsfw-detector --yes
python3 -I scripts/export_graded_models.py --only lukejacob-nsfw-detector --yes
python3 -I scripts/tiebreak.py --out OUT --tiebreak-model freepik-nsfw-detector
python3 -I scripts/tiebreak.py --out OUT --tiebreak-model lukejacob-nsfw-detector \
    --only-unsure

# 6) optional #611 owner labels to report precision/miss rate per bucket/pass
python3 -I scripts/tiebreak.py --out OUT --tiebreak-model owenelliott-safety-s-onnx \
    --labels labels.csv

# review UI orders/groups by bucket and offers explicit bucket batch votes
python3 -I scripts/review_app.py OUT/review.csv --out labels.csv
python3 -I scripts/review_ui.py --profile sensitive OUT/review.csv --out labels.csv
```

(`--help` lists all flags; `--gpu-provider cpu|auto|cuda|dml|coreml` follows the
same onnxruntime provider rules and CUDA arena knobs as `scan.py`; batching is
used when the ONNX graph allows it — Marqo's graph fixes batch size 1, so it
runs one frame per `session.run`.)

## Outputs (only after a pass ran)

`report.csv` and `review.csv` gain columns:

| Column | Meaning |
|---|---|
| `tiebreak_bucket` | `likely_sensitive`, `unsure` or `likely_safe` (combined) |
| `tiebreak_score` | max score across the pass(es) that scored the item (per-unit max over its chosen frames) |
| `tiebreak_agreement` | `single`, `quorum k/N`, `split k/N` or `unscored` |
| `tiebreak_scores` | `model=score;...` for every model with a score |

`report.html` adds the bucket/score/agreement line per `review` card and an
advisory banner; `summary.txt` adds counts and the quorum/model note. Bucket
cutoffs default to `score < 0.1` = `likely_safe`, `score >= 0.8` =
`likely_sensitive`, in between = `unsure` (`--tiebreak-safe-at`,
`--tiebreak-sensitive-at`). Unscored units (no stored frames, extraction or
inference failure) stay `unsure` with an empty score and are counted as
`unscored`. `tiebreak.json` is the local state (per-pass scores, frames,
fingerprints, combined buckets, pairwise agreement, optional label evaluation);
keep it with the report folder. `plan.json` and all tiers are untouched.

When `--labels FILE` is given (or `OUT/labels.csv` exists) the run joins the
#611 owner labels and reports per bucket: labelled/sensitive/not_sensitive
counts, `precision` (sensitive / labelled in the bucket) and `miss_rate`
(sensitive in the bucket / all labelled sensitive) — aggregate counts only,
never paths. It also reports the same per-bucket metrics **for every pass
model** under `evaluation.passes` and a labelled-only pairwise cross-tab under
`evaluation.agreement_labelled`, so each candidate can be compared on the
owner's labels. This measures the buckets; it does not change thresholds or
labels.

### Agreement cross-tab (#624/#625)

After every pass, `tiebreak.json` gains an `agreement` block with one entry per
model pair (`passA|passB`, models sorted) over `review` units scored by both:
`n`, `agree`, `agree_rate`, full 3x3 `crosstab` of buckets
(`likely_sensitive`/`unsure`/`likely_safe`), `score_mae` and
`max_abs_score_diff`. The same line appears in `summary.txt` and in the
`report.html` banner as `Agreement A vs B: n=..., buckets agree k/n (...);
score MAE ..., max abs diff ...; cross-tab ...` (counts only, never paths).
`--labels` additionally adds `agreement_labelled` restricted to labelled units
and per-pass precision/miss-rate lines (`labels pass NAME: ...`).

## Review UI buckets

`review_app.py` and `review_ui.py --profile sensitive` read `tiebreak_bucket`
and `review.csv`/`labels.csv` format is unchanged. When set:
- the queue orders by bucket (`likely_sensitive`, `unsure`, `likely_safe`)
  then the usual uncertainty/learn order;
- `/api/buckets` serves per-bucket totals/remaining and `/api/vote_bucket`
  (POST, JSON + per-run token) applies an **explicit** owner batch vote to
  that bucket only — nothing is automatic and nothing propagates to another
  bucket or item; each row is appended to `labels.csv` immediately;
- without tiebreak columns the page, endpoints' effect and queue order are
  unchanged.

## Models and download safeguards (#621/#623/#624/#625)

The registry is `scripts/bakeoff_models.json` (never read by `scan.py` or
`fetch_models.py` defaults). Models are selectable by registry name; every
extra pass requires a ready entry with a pinned SHA-256 and size. Weights are
never downloaded by `tiebreak.py`: if the pinned file is not cached, the run
refuses (exit 1) and prints the licence, size, disclosure and the
`fetch_models.py --manifest ... --only NAME --yes` command — ask the user and
get explicit consent first; `fetch_models.py` shows licence/size and asks
unless `--yes` is passed.

| Registry name | Licence | Size | SHA-256 (start…end) | Role / notes |
|---|---|---|---|---|
| `marqo-nsfw-384-onnx` | Apache-2.0 (Marqo weights, KanariKanaru ONNX) | 22,450,633 B | `e9350e57…1c24d2` | first extra model (#623); exact Catmull–Rom 384 px |
| `owenelliott-safety-s-onnx` | MIT (SwiftFormer backbone Apache-2.0) | 23,701,765 B | `fef443ed…6f017e7` | SwiftFormer-s, 224 px, NSFL/NSFW/SFW (#624) |
| `owenelliott-safety-xs-onnx` | MIT (SwiftFormer backbone Apache-2.0) | 13,137,569 B | `8c28c49d…6f3fb689` | SwiftFormer-xs smaller variant, kept after fixture disagreement check (#624) |
| `owenelliott-safety-m-onnx` | MIT (SwiftFormer backbone Apache-2.0) | 46,308,944 B | `ddef8084…b3aee7` | larger variant, same preprocessing/mapping (#624) |
| `falconsai-nsfw-int8-onnx` | Apache-2.0 base; conversion licence **unconfirmed** | 87,333,629 B | `bdc94149…03920` | int8 ViT CPU; refused on selected GPU (`gpu_entry` -> fp32) (#625) |
| `falconsai-nsfw-fp32-onnx` | Apache-2.0 base; conversion licence **unconfirmed** | 343,401,688 B | `a4316a4f…a7d9c` | pinned fp32 sibling for GPU (#625) |
| `freepik-nsfw-detector` | MIT (EVA02 backbone MIT) | 358,241,262 B (exported) | `f2fd5ce8…af3805e` | export-only: local ONNX from pinned safetensors (#626); score = P(medium)+P(high) |
| `lukejacob-nsfw-detector` | Apache-2.0 (ViT backbone Apache-2.0) | 343,357,620 B (exported) | `9379dd3b…5069e79` | export-only: local ONNX from pinned safetensors (#626); score = P(hentai)+P(porn) |

### Marqo preprocessing parity (#623)

The conversion `manifest.json` specifies direct 384×384 resize with the
**Catmull–Rom** filter (`resize_exact/catmullrom`, mean/std 0.5, NCHW, label 0
= NSFW). The historical runner used ffmpeg's bilinear exact resize
(`scale=384:384:flags=bilinear`). This change implements the Catmull–Rom path
for entries carrying `"resize_filter": "catmullrom"`:

- Keys cubic (a = -0.5), pixel-centre mapping, separable resize in numpy;
  kernel support widens by `max(1, src/dst)` when downscaling (antialias) and
  weights are renormalised at borders so flat images stay flat.
- Video frames are extracted native-size with ONE ffmpeg call per video (the
  #601 batching rule); still images are decoded once; the resize/normalise
  happens in numpy. Bilinear entries keep the ffmpeg bilinear path.
- `bakeoff.py --resize-filter bilinear|catmullrom` compares both paths on the
  same synthetic fixtures. Measured on this host (2026-12-23, Marqo pinned
  weights, 6 synthetic fixtures, 1 run each): pixel-level mean abs diff up to
  8.0/255 on noise, ~0.3/255 on testsrc2, ~0.04/255 on a gradient; score
  (`NSFW`) diff catmullrom minus bilinear: noise +0.00455, testsrc2 +0.00208,
  gradient -0.00063, flat fixtures 0.000; max abs score diff 0.00455;
  CPU preprocess median 198 ms vs 89 ms per image. These fixtures are
  synthetic and one host only — not a quality claim.

**Not validated:** the conversion's `manifest` filter is not the same as the
upstream timm `config.json` (bicubic, centre crop `crop_pct=1.0`) and the
model card example uses Pillow bicubic; their outputs can differ on non-square
images. We did not have the upstream PyTorch reference or owner-labelled real
media here, so **score parity with upstream PyTorch was NOT validated**; the
numpy Catmull–Rom implementation matches the documented kind/parameters, not a
bit-exact upstream implementation. Scores near a bucket cutoff (0.1 / 0.8)
could flip between the two filters. Other candidates in the registry have no
provider preprocessing manifest and stay on the bilinear path.

### OwenElliott image-safety-classifier s/xs/m (#624)

The three OwenElliott entries are SwiftFormer fine-tunes (a different backbone
family from the ViT AdamCodd/Falconsai/Marqo models, so errors may be less
correlated — **not measured** on owner labels yet). Weights and ONNX files are
MIT (`LICENSE` in each repo; SwiftFormer backbone Apache-2.0). `s` is the
variant named by the card; `xs` is the smaller 13.1 MB variant whose pin was
added in #624; `m` stays pinned for completeness.

**Preprocessing correction (from #612):** the shipped ONNX graph bakes
ImageNet normalization and softmax into the graph (the upstream ONNX export
script applies
`(x - mean) / std` and `softmax`; input is named `image`, output `probabilities`
of length 3). The ONNX README says to resize and pass RGB pixels in 0–255.
The #612 runner instead applied its own ImageNet normalization before feeding
the graph, double-normalizing the input (benign synthetic fixtures then scored
around 0.43–0.52). The registry now carries `"normalize": false` (feed RGB
0–255 after exact resize 224×224; `postprocess: none`) and the runner skips
`/255` + mean/std. Upstream timm uses bicubic center crop 0.95; the runner
still uses exact 224×224 resize without center crop, so **score parity with
upstream PyTorch was NOT validated** (synthetic fixtures and loader checks
only).

**NSFL mapping (decided):** labels are `["NSFL", "NSFW", "SFW"]` (order from
the model config). `NSFL` (gore) and `NSFW` map to `sensitive`; `SFW` maps to
`safe`. The sensitive score is **`P(NSFL) + P(NSFW)`** (`sensitive_indices:
[0, 1]`, `sensitive_reduce: "sum"`, i.e. `1 - P(SFW)`); `sensitive_reduce:
"max"` is also supported. That deliberately widens the safety net beyond adult
sexual content: a gore image can land in an advisory bucket, but the skill's
tiers never change and the owner decides. The graph outputs probabilities (no
softmax needed); if a multi-class logits graph were used, `postprocess:
"softmax"` runs first and the same collapse applies. Unit tests cover
`[0.6, 0.1, 0.3] -> 0.7`, SFW 0.93 -> 0.07, max, logits, and invalid indices.

**xs kept only after measuring useful disagreement with s:** synthetic
fixtures (the six `bakeoff.py` ffmpeg sources, exact 224×224 bilinear resize,
CPU, 2026-12-23) give sensitive scores:

| fixture | s | xs | xs − s |
|---|---:|---:|---:|
| black | 0.5124 | 0.2838 | −0.2286 |
| white | 0.1039 | 0.1068 | +0.0029 |
| skin_tone_solid | 0.0728 | 0.0860 | +0.0132 |
| skin_tone_gradient | 0.0698 | 0.0886 | +0.0188 |
| test_pattern | 0.0722 | 0.0707 | −0.0015 |
| noise | 0.0852 | 0.1376 | +0.0524 |

Criterion (documented before deciding): keep `xs` only if it disagrees
usefully with `s` — at least one fixture with |score diff| >= 0.05 or a bucket
flip across the 0.1/0.8 cuts. Result: black differs by 0.2286, and noise
crosses the 0.1 cut (`s` 0.0852 = `likely_safe`, `xs` 0.1376 = `unsure`);
four of six fixtures are within 0.02. So `xs` stays as an optional smaller
variant (13.1 MB vs 23.7 MB), while `s` remains the card's reference variant.
This is a disagreement/size signal, **not a quality claim**; s/xs share the
SwiftFormer family and may be correlated with each other. No owner-labelled
review items were available in this host; owner runs are the next step
(`--only-unsure` after consent) and the agreement cross-tab above reports the
result.

### Falconsai nsfw_image_detection int8/fp32 (#625)

Base weights `Falconsai/nsfw_image_detection` are Apache-2.0 (`README`
frontmatter; ViT-B/16, 224 px, labels `normal`/`nsfw`, mean/std 0.5 with
shortest-edge resize + center crop). The pinned ONNX files come from
`onnx-community/nsfw_image_detection-ONNX` at commit
`1ceb3c7fe1e9f3f2507e6df577437f23a9149fd5`; its README says it was
"automatically converted" by the `onnx-community/convert-to-onnx` space. The
conversion repo has **no `licence` field and no `LICENSE` file**, so the
conversion's own licence could **NOT be confirmed** from the source. We
considered exporting our own ONNX locally from the Apache-2.0 base, but the
repo has no hosting/consent path for a new 343 MB artifact, so no own export
is shipped. **Decision: keep both Falconsai entries experimental, opt-in,
never default, and show the base-Apache-2.0 / conversion-licence-unconfirmed
caveat in the consent message** (`fetch_models.py` prints it). Revisit if the
conversion adds a licence or an own export is hosted with owner consent; do
not adopt as a default before that. Same upstream resize/center-crop
approximation as above: exact 224×224 resize, no center crop, **score parity
with upstream PyTorch was NOT validated**.

**GPU path:** the int8 graph contains `DynamicQuantizeLinear` /
`MatMulInteger` (the same lack of CUDA kernels as #609), so a CUDA session
would leave most nodes on CPU. Never fake GPU: `tiebreak.py` and `bakeoff.py`
refuse an entry carrying `gpu_entry` when a GPU provider is actually selected,
naming the pinned fp32 sibling and its fetch command
(`falconsai-nsfw-fp32-onnx`, 343,401,688 B, SHA-256 `a4316a4f…a7d9c`, no
quantized ops). On a host with no GPU provider, `--gpu-provider cuda` falls
back to CPU as in `scan.py` and records `gpu_used: cpu` (never reports GPU);
CPU uses the smaller int8 entry. On synthetic fixtures int8 vs fp32 max abs
score difference was 0.0053 with no threshold flips (CPU only; this host
exposes only `AzureExecutionProvider`/`CPUExecutionProvider`, so the GPU path
itself was not measured here). Unit tests pin the refusal with a fake ORT and
both registry entries.

### Freepik and LukeJacob2023 graded exports (#626)

Freepik/nsfw_image_detector (MIT, EVA02-base, 4 levels neutral/low/medium/high)
and LukeJacob2023/nsfw-image-detector (Apache-2.0, ViT-B/16, 5 classes
drawings/hentai/neutral/porn/sexy) publish only safetensors. `scripts/export_graded_models.py`
(opt-in, consent-gated) downloads the pinned source config + safetensors,
verifies SHA-256/size, exports opset-17 ONNX in the pinned environment
(Linux x86_64, Python 3.13, torch 2.6.0+cpu, transformers 4.48.1, timm 1.0.15,
safetensors 0.5.3, onnx 1.24.0, onnxruntime 1.32.0, numpy 2.5.5) into the model cache and verifies
the exported ONNX pin; `--dry-run`/`--list` never download or import torch and
`--source-file`/`--config-file` allow an offline re-export. `fetch_models.py`
refuses both entries (no hosted ONNX); `bakeoff.py`/`tiebreak.py` missing-model
errors point to the exporter. Source and exported weights never enter the repo.

- **Freepik** source safetensors `024a9d4818fae2656403bf626c9f8c9e7789c2da274749fbebb1060d8fdaa7ab`
  (172,725,672 B, commit `15b85477`), exported ONNX
  `f2fd5ce8061511977abd0d7c5959e2d96a1b295b8d90c0159ec2dcea8af3805e` (358,241,262 B):
  448 px, CLIP mean/std, **score = P(medium)+P(high)** (`sensitive_indices
  [2,3]`, `sum`), so `low` (suggestive) is deliberately not sensitive. The
  runner uses Catmull–Rom direct resize (approximates upstream bicubic); parity
  with upstream PyTorch **not validated**.
- **LukeJacob2023** source safetensors
  `54d25f4f8fe459481c52a7edfdde251a1211bfc62cf05102ea435c001610fa1f`
  (343,233,204 B, commit `d6c321d7`), exported ONNX
  `9379dd3b09b98aae5f6fc127054cd7cbc9ac8ad589fbf54cb80dfa97b5069e79` (343,357,620 B):
  224 px, mean/std 0.5, **score = P(hentai)+P(porn)** (`sensitive_indices
  [1,3]`, `sum`), so `sexy` (suggestive) is deliberately not sensitive. The
  runner's bilinear exact resize matches the preprocessor size; parity with
  upstream PyTorch **not validated**.
- Both use `postprocess: softmax` (logits output), keep the #621 75% quorum,
  never change tiers and never auto-clear; both are **default off**.
- **Agreement report (synthetic only, 6 benign fixtures, no owner labels):**
  Freepik agrees 5/6 buckets with Falconsai int8 and 5/6 with Owen-s (score MAE
  0.0367 / 0.1315), 4/6 vs Owen-xs and Luke (MAE 0.1078 / 0.1893), 3/6 vs
  Marqo; Luke agrees 5/6 with Owen-s (MAE 0.1421), 4/6 with Falconsai int8 and
  Owen-xs (MAE 0.2222 / 0.1935), 3/6 with Marqo. Freepik scores ≤0.119 on all
  six benign fixtures (1 `unsure`, 5 `likely_safe`); Luke scores 0.951 on black
  (1 `likely_sensitive`) and 0.264 on white (1 `unsure`, 4 `likely_safe`). CPU
  inference medians: Freepik 1628.6 ms/img (448 px), Luke 227.7 ms/img (224 px);
  both exported ONNX ~343–358 MB fp32. Full table and decision in
  [model-bakeoff.md](model-bakeoff.md#freepik-and-lukejacob2023-graded-exports-626).
- **Decision:** adopt both as experimental, opt-in passes pending owner labels;
  whether either shrinks the real `unsure` bucket is PENDING (no owner review
  items here; no number fabricated) — drop whichever does not shrink `unsure`
  without new misses on the owner's labelled run (`--only-unsure` + `--labels`).

## Limits / what is advisory

- Buckets are **advisory only**: no tier change, no auto-clear, no file move,
  no automatic apply. The #621/#623 trials compared against the default
  models' **verdicts (proxies), not human labels**; accuracy/precision claims
  need the owner's #611 labels. Use `--labels` to measure them per bucket and
  per pass, and the agreement cross-tab to compare candidates.
- The trial (7,124 review units, Marqo max over 5 stored frames) split roughly
  30% <0.1, 37% 0.1–0.5, 13% 0.5–0.8, 20% >=0.8, 56 unscored; the owner chose
  >=0.8 as the `likely_sensitive` cut in that trial, not calibrated on human
  labels. No independent benchmark on swimwear/beach false positives was
  found; a small owner-labelled sample is still needed.
- Default bucket cuts (0.1 / 0.8) are configurable and must be recalibrated on
  labels before relying on them; the default thresholds/tiers of `scan.py`
  never change.
- Only the stored first-pass frames are scored; a unit whose video had no
  stored frames stays unscored, and early-exit frames that were not sampled in
  the first pass are not recovered.
- Frame selection is deterministic (tier, detector, body, second opinion,
  time/index) and capped at 5 frames per unit by default.
- Owen NSFL→sensitive and Owen/Falconsai synthetic measurements are not
  quality evidence; Falconsai conversion licence is unconfirmed. Freepik/Luke
  results are synthetic-fixture agreement only (no owner labels); their
  `low`/`sexy` classes are excluded from the sensitive score by design and
  upstream preprocessing parity was not validated.

## Tests

The plugin test suite (outside the installed skill) covers the mock seam
without weights/download/onnxruntime (CI-safe): no-flag scan output parity
(golden bytes + no tiebreak files), review-only scoring, single-model bucket,
quorum 3/4 and 4/4 closing and 2/4 split, configurable quorum, 4-model
end-to-end passes, `--only-unsure` funnel, journal resume after simulated
kill, missing-weight refusal before download, hash-pin registry checks, Marqo
preprocessing metadata/Catmull–Rom helper, label precision/miss-rate
evaluation, bucket ordering and explicit batch votes in both review UIs, and
these docs limits. #624/#625 add registry/pin checks for Owen s/xs/m and
Falconsai int8/fp32, the NSFL+NSFW mapping/softmax/normalize unit tests, mock
passes for the new names, pairwise agreement cross-tab + per-pass labelled
metrics, GPU refusal checks and consent refusals. #626 adds export-recipe/source
and exported-ONNX pin checks for Freepik and LukeJacob2023, graded score
mapping unit tests, exporter dry-run/consent/env/refusal checks, missing-model
export hints, mock passes with the 75% quorum (2-model split stays `unsure`,
2/3 split, 3/3 closes), agreement cross-tab and docs assertions. Optional
real-weight checks skip when the model cache is absent.
