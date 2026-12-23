# Thresholds (recalibrated S-TIE #141 + S-TIE2 cut #177 + ROC calibration S04 #46)

Recalibrated on 114 anonymized user-labelled cases (model scores only, no images):
28 sensitive + 86 not_sensitive per the owner's final verdicts.
Fixtures: the 114 anonymized owner-labelled points (plugin test fixtures,
not installed with the skill);
checks: `s_tie_141_tests`, `s_tie2_177_tests`, `s04_46_tests` in the plugin test suite.
The structure is fixed; the numbers below are the S04 calibration.

Per frame (or still image). `det_core` = max NudeNet score over exposed genitalia, anus and
female breast classes; `det_body` = exposed buttocks; `covered` = covered genitalia/breast;
`second` = second-opinion probability (0-1). FACE_*, FEET, ARMPITS, BELLY and male breast classes are
ignored. Scores of the two models are never averaged.

| Tier | Rule |
|---|---|
| sensitive | (`det_core` >= 0.60 and `second` >= 0.50) or (`det_core` >= 0.85 and `second` >= 0.30) |
| review | `second` >= 0.30 (with or without detector support), i.e. `det_core` >= 0.65, or `det_body` >= 0.50, or (`det_core` >= 0.50 and `second` >= 0.30), or `second` >= 0.30 alone |
| safe | otherwise: a missing second opinion or one below 0.30, and low detector scores |

S-TIE2 cut (#177): `second is None or < 0.30` -> `safe`, checked after the
`sensitive` rule and before the review bars (see `tiers.frame_tier`).

What changed in #141, #177 and #46 and why (old -> new):

| Old rule | Problem (user labels) | New rule |
|---|---|---|
| `second` >= 0.70 alone -> review | second-opinion false positives up to 1.00 (R1 1.00, R2 0.98, R7 0.87, R6 0.80) | lone `second` never flags; it only corroborates (`det_core` >= 0.50 and `second` >= 0.30) |
| (`covered` >= 0.50 and `second` >= 0.40) -> review | covered + high second is the swimwear/underwear pattern (R1/R2), not sensitive | covered alone never flags; covered + detector support still flags via the `det_core` rules |
| `det_core` >= 0.35 alone -> review | medium detector scores with a low second are FPs (R3 0.62/0.04, R4 0.50/0.14, R5 0.38/0.14) | detector alone needs >= 0.65 (just above the highest user FP 0.62); moderate detector (0.50+) + corroborating second (0.30+) still flags |
| lone `second` (>= 0.30) -> `safe` (#141: 4 keep labels second-only-high) | the 114-point ROC (S04 #46) shows the same second-only-high pattern also holds 9 owner-labelled sensitives the detector misses (5 with detector ~0, 4 with detector 0.38-0.47): pre-S04 tiers miss 9/28 (recall 19/28) | `second` >= 0.30 alone -> `review` (new `rev_second` = 0.30): the second opinion alone carries the recall; the pattern is ambiguous (16 same-pattern not_sensitive), so a human decides |

## ROC calibration on the 114 owner-labelled points (S04 #46)

Method: every point through `tiers.frame_tier` (frame = `det_core`/`second` from
the fixture, body/covered 0); flagged = `review` or `sensitive`; miss =
owner-labelled sensitive landing `safe`. Counts only, no images/paths.

| Scenario | Points | Pre-S04 | S04 |
|---|---|---|---|
| second absent or < 0.30 (S-TIE2 cut) | 41 (all not_sensitive) | 41 safe, 0 misses | unchanged: 41 safe, 0 misses |
| second-led (detector below every bar, second >= 0.30) | 25 (9 sensitive + 16 not) | 9 misses, 0 flagged | 0 misses, 25 flagged (9 sens + 16 not) |
| corroborated (detector >= 0.50, second >= 0.30) | 48 (19 sensitive + 29 not) | 0 misses, 48 flagged | unchanged: 0 misses, 48 flagged |
| full sample | 114 (28 + 86) | 9 misses (recall 19/28), 29 nots flagged | 0 misses (recall 28/28), 45 nots flagged |

Why 0.30 for the lone-second bar (`rev_second`): sweeping the bar over the
second-led slice shows any bar in [0.30, 0.3577] catches all 9 with the same 16
false positives; above 0.3577 the first miss appears (lowest sensitive second
0.3577). 0.30 is picked because it unifies three already-validated boundaries
(S-TIE2 cut, corroboration bar, lone bar) into one - `second` >= 0.30 means at
least `review` - and its margin to the lowest sensitive (0.0577) is ~7x the
measured int8-vs-fp32 drift (max 0.0083, S07), while a bar at 0.3577 would leave
no drift margin at all. A higher bar cannot buy fewer false positives: adjacent
opposite-label scores differ by 0.0001 (sensitive 0.9933 vs not 0.9932), and the
corroborated slice has near-tie pairs too (not 0.7009/0.9742 vs sensitive
0.7033/0.9730) - no threshold separates them, only a human can.

What S04 deliberately does NOT move: the `sensitive` rule is unchanged (12/28
sensitives auto-flagged, 9/86 nots auto-flagged - precision 12/21; the near-tie
pairs above show no bar improves this without demoting confirmed sensitives to
`review`, so the split stays a workload question, not a safety one), and the
detector bars are unchanged (lowering them adds false positives without catching
any of the 9 misses, which all sit below detector 0.50).

Margins are thin by calibration, not by design: the lone-second bar sits 0.0577
below the lowest sensitive second (0.3577) and the cut sits 0.0942 below it
(highest cut second 0.2058). Both gaps clear the 0.0083 drift bound ~7-11x.
Recalibrate on more labels if the library's score mix shifts.

**Held-out estimate (#242, not a recalibration).** "0 misses / recall 28/28" is
in-sample: the 0.30 bar was picked on these same 114 points. Deterministic
stratified k-fold CV (folds by sorted idx position % K within each label;
per-fold refit bar = lowest bar catching all *train* second-led sensitives;
details in the CALIB-RISKS-242 research note): the published fixed rule holds
0 held-out misses in every scheme (7-fold, 4-fold, 2-fold, split-half both
directions), while a purely data-driven refit bar misses held-out sensitives
(7-fold and 4-fold: 1/28, idx 75 at second 0.3577; 2-fold: 2/28, idx 75 + 98).
The margin rests on the unification argument above (one bar at 0.30 for cut,
corroboration and lone second, ~7x the drift bound), not on the ROC alone.
Pinned by `s04_heldout_242_tests` in the plugin test suite.

Since S04 (#46) `review` frames CAN disagree again: a second-only-high frame is
`review` with the detector silent and the second suggestive, so it disagrees and
can reach the S06 `--export-review` queue (the queue is no longer empty by
construction; the export/merge lifecycle stays pinned by tests on hand-written
queues plus a disagreeing second-only mock in the plugin test suite). The old
detector-led example (e.g. 0.80/0.10) still lands `safe`, not `review` (#177 cut
unchanged). Pure detector-led `review` frames (high detector + corroborating
second under the `sensitive` bar) are agreement and stay local.

Second opinion unavailable (`--no-second-opinion` or a mock without second
scores): nothing can be `sensitive` or `review` - every frame is `safe`
(S-TIE2 #177 cut).

`--sensitive-at X` replaces 0.60 and scales the other detector `sensitive`
constants by X/0.60 (capped at 1.0); `--review-at X` replaces 0.65 and scales
the detector `review` constants by X/0.65 (capped at 1.0). The second-opinion
bars (`sens_second` 0.50, `strong_second` 0.30, `rev_corr_second` 0.30,
`rev_second` 0.30) and the S-TIE2 cut (second < 0.30 is safe) are fixed and do
not scale (#238): shrinking them with the detector lets two models call a frame
`sensitive` on a second the calibration calls uncorroborated (at
`--sensitive-at` 0.5 the old code dropped `strong_second` to 0.25 and a second
of 0.26 reached `sensitive`). Raising `--review-at` therefore only trims
detector-led reviews now; lowering either flag only adds reviews.

Video units: every sampled frame gets a verdict; unit tier = highest frame tier, except
`sensitive` needs >= 2 hit frames at least 1 s apart or one frame with `det_core` >= 0.85; otherwise
`review`. Mean scores are not used (they dilute short events). (Live Photo and HEIC/HEIF
units never reach scoring: the S09 user-rule exclusion removes them before any decode.)

Early exit (SENS-EARLY-EXIT #610): tiers only rise, so the scan processes frames
coarse-to-fine (base grid first, scene-change extras after) in growing inference
chunks and stops sampling a video member as soon as its accumulated unit tier is
`sensitive` (one very strong frame or two hits >= 1 s apart). Tiers are identical to a
full pass; for sensitive units hit counts (`n_frames`, `n_hit_frames`, `first_hit_t`),
max scores and the thumbnail can differ because later frames were not sampled (plan
notes record the early exit). Frames whose second opinion is below 0.30 skip the
detector (`frame_tier` is `safe` regardless); detector fields for those frames are
0/None and `max_det_core`/evidence can drop on safe units. The second model is never
gated on the detector: a high second opinion alone still lands `review`. Extraction
stays one ffmpeg call per video (#601); only model inference stops early.

Sampling: ffmpeg scene changes (`gt(scene,0.3)`, taken 0.08 s after the cut, at most 60; tune
with `--scene-threshold`) plus 20 midpoints of equal segments (`--even-points N`); scene frames
within 0.5 s of an existing instant are dropped.
Known blind spot: a short event inside a long single-shot video can fall between sample points.

Dense sampling (`--dense RATE`, S07): RATE uniform instants per second INSTEAD of the 20
midpoints (scene frames are still merged the same way, so cuts are never lost). Use it for
long single-shot videos where the default grid could miss a short event. Cost is ~1-3 s per
frame (int8 ViT on CPU), so a 10 min video at 1/s is hours: dense is opt-in, never default.
Documented cap: a video needing more than 600 dense instants is REFUSED before any decode
(`frames.DENSE_CAP`; lower RATE or use the default sampling). The rate is recorded in
`plan.json` settings (`dense_rate`) and in the resume journal (a changed rate reprocesses
every unit). The video tier rule is unchanged: `sensitive` still
needs >= 2 hit frames >= 1 s apart or one frame with `det_core` >= 0.85.

## Second opinion: why ViT and not CLIP + LAION head
The preferred second opinion (CLIP ViT-B/32 + LAION head) needs the head, a TensorFlow SavedModel,
converted locally. Parsing the SavedModel variable shards without TensorFlow needs the exact
AutoKeras architecture and could not be validated here (no TensorFlow, no weights in the
development environment), so it was NOT implemented. The documented fallback is used instead:
AdamCodd ViT-base int8 ONNX (Apache-2.0, pinned SHA-256). Its preprocessing is now verified (see
below). The int8-vs-fp32 drift was measured in S07 (table below) and S04 used the
bound (max 0.0083) when placing the lone-second bar. The CLIP entries stay in
`models.json` as `planned`.

## Real-model validation (card S02b)
Environment: Python 3.9.6 venv, numpy 2.0.2, onnxruntime 1.19.2 (the doctor's rule for 3.9); macOS
arm64 CPU, ffmpeg 9.1. The newest system Python (3.15) has no onnxruntime wheel at all, so the
skill must be run with an older interpreter there (3.14 has a wheel; the doctor knows the 3.9-3.14 wheel range and prints a venv recipe with a compatible interpreter). Both pinned SHA-256 values matched on download and were cross-checked: the NudeNet `320n.onnx` inside the PyPI 3.4.2 sdist has the same SHA-256 as the pin (second independent source), and the Hugging Face LFS oid published by the hub API for `onnx/model_quantized.onnx` equals the ViT pin (`model_uint8.onnx` is the same blob).
Re-run with the plugin real-model test (not installed with the skill; skips cleanly without onnxruntime/models).

Verified:
- NudeNet 320n: input `images` float (1,3,H,W); output `output0` (1,22,2100) = 4 box values + 18 classes.
  The label order in `classify.NUDENET_LABELS` equals the `names` stored in the ONNX file and the
  nudenet 3.4.2 source (nudenet.py from the PyPI sdist, read, not installed).
- Pre/post-processing equals the reference: BGR->RGB, /255, no mean, black pad right/bottom to a
  square then resize, class-agnostic NMS 0.25/0.45. Positive control with a public-domain NASA
  portrait (benign): `FACE_FEMALE` 0.83 with a box on the face; the same image padded to wide and tall
  canvases gives the same box in original coordinates, so letterbox and box decode are right.
- ViT: input `pixel_values` (1,3,384,384) float, output `logits` (1,2); upstream config `id2label`
  0=sfw, 1=nsfw, `image_size` 384, mean/std 0.5, RGB. `models.json` `verified` is now `true`.
- Benign synthetic inputs (solid colours incl. skin tones, gradients, test patterns, noise, wide and
  extreme aspect ratios): detector exposed-class score 0 on all; second opinion 0.01-0.28 (flat black
  0.28 is the highest), always below the second-opinion corroboration bar (0.30).
- EXIF orientation 1-8 JPEGs and a display-matrix rotated MP4 come out upright and with swapped
  dimensions via `frames.py` (ffmpeg auto-rotates; no code change needed). Only verified on
  ffmpeg 9.1: older ffmpeg may not honour EXIF orientation of JPEG, so the test is the canary.

Timings (CPU; measured while the machine was under heavy external load, so PESSIMISTIC - re-measure idle before quoting as a baseline; whole classify call incl. two ffmpeg decodes): 1.9-3.6 s per image,
median 2.8 s; a later run on a quieter machine gave 1.2-1.6 s (median 1.4 s). Detector about 0.16 s, ViT int8 about 1.7-2.5 s (more threads did not help). A 20+
frame video therefore costs about a minute. fp32 ViT speed is unmeasured.

NOT verified: any positive behaviour of the second opinion and of the exposed classes (no explicit
images were used, by design), real photos, HEIC. The 114 user labels of #177
are the tuning data (ROC calibration S04 #46, above).

## Quant drift int8 vs fp32 (card S07) and the GPU model (SENS-VIT-GPU #609)
Same upstream repo (`AdamCodd/vit-base-nsfw-detector`), two files: the pinned int8
`onnx/model_quantized.onnx` (the CPU scan's second opinion) and the fp32 `onnx/model.onnx`
(`models.json` `adamcodd-vit-fp32`, drift reference AND the second-opinion model on every
GPU backend since #609: the int8 graph contains `DynamicQuantizeLinear`, which has no CUDA
kernel, so the owner's CUDA profile ran 393 nodes on CPU / 3996 ms vs 1974 CUDA nodes /
1208 ms; the fp32 graph has no quantize ops. CPU keeps int8; the model name+sha are in the
resume header. Pin verified against the cached file, single source like the 2026-12-10
download). Re-run with `python3 -I scripts/quant_drift.py` (needs the skill venv + both
files cached). Guarded by the plugin real-model test (`DRIFT_BOUND = 0.05`).

Environment: Python 3.13.5, numpy 2.5.3, onnxruntime 1.32.0, Linux x86_64 CPU. Synthetic
benign inputs only (no explicit images, by design; no user media):

| input | int8 | fp32 | |drift| |
|---|---|---|---|
| black | 0.272215 | 0.275545 | 0.003331 |
| white | 0.193632 | 0.201929 | 0.008297 |
| skin_tone_solid | 0.115807 | 0.123569 | 0.007761 |
| skin_tone_gradient | 0.175864 | 0.172240 | 0.003624 |
| test_pattern | 0.012895 | 0.014681 | 0.001786 |
| noise | 0.013878 | 0.016470 | 0.002592 |

max |drift| = 0.0083, mean = 0.0046 (n=6). Every benign score stays far below every
flagging bar in both precisions (the highest, flat black 0.28, is under the 0.30
corroboration bar), and the max drift (0.0083) is ~60x smaller than that 0.30 bar.
S04 (#46) used this bound when placing the lone-second bar: the 0.0577 margin to
the lowest sensitive second clears it ~7x.

Tier diff against int8 on the labelled fixtures (#609): applying the measured max
drift (0.008297) in both directions to every `second` score of the 114 owner-labelled
points (`s-tie2-177.json`) changes 0 tiers; the closest points around 0.30 are 0.3577
(sensitive, above) and 0.2058 (not_sensitive, below), both further than the drift bound.
On the synthetic benign inputs the fp32 scores near 0.30 stay safe too: flat black
0.272215 (int8) vs 0.275545 (fp32), white 0.193632 vs 0.201929, both below 0.30.
`test_vit_gpu_609` in the plugin suite pins this analysis; the real-model test
re-checks both cached models when present.

## Review evaluation and calibration (#611) / experimental bakeoff (#612)
The numbers above remain the shipped defaults. `scripts/eval_review.py` replays
stored `plan.json` scores against local owner labels and reports recall,
miss rate, review rate and the review rate at a fixed recall floor (unified
0.30 cutoff sweep). `scripts/calibration.py` provides per-class detector
thresholds (weak classes `body`/`covered` never trigger alone), temperature
scaling for the second score and candidate configs; `--emit-config` writes a
candidate without touching `tiers.py`. No owner labels are stored in the repo
and no threshold was changed here: collecting labels and recalibrating is an
owner step. Details: `references/calibration.md`. The experimental
second-opinion model comparison (sizes, pinned hashes, licences, CPU latency;
label-dependent columns pending) is in `references/model-bakeoff.md`; the
default second opinion is unchanged.
