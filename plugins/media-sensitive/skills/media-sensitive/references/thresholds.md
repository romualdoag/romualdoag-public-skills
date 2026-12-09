# Thresholds (PROVISIONAL - calibrated in card S04)

Nothing here has been tuned on data. Numbers come from plan/research/S01-sensitive-models.md
section 4 and are starting points only. The structure is fixed; the numbers will move.

Per frame (or still image). `det_core` = max NudeNet score over exposed genitalia, anus and
female breast classes; `det_body` = exposed buttocks; `covered` = covered genitalia/breast;
`second` = second-opinion probability (0-1). FACE_*, FEET, ARMPITS, BELLY and male breast classes are
ignored. Scores of the two models are never averaged.

| Tier | Rule |
|---|---|
| sensitive | (`det_core` >= 0.60 and `second` >= 0.50) or (`det_core` >= 0.85 and `second` >= 0.30) |
| review | `det_core` >= 0.35, or `det_body` >= 0.50, or `second` >= 0.70, or (`covered` >= 0.50 and `second` >= 0.40) |
| safe | otherwise |

Second opinion unavailable: nothing can be `sensitive`; the review rules that need only the
detector still apply.

`--sensitive-at X` replaces 0.60 and scales the other `sensitive` constants by X/0.60;
`--review-at X` replaces 0.35 and scales the `review` constants by X/0.35 (capped at 1.0).

Video and Live Photo units: every sampled frame gets a verdict; unit tier = highest frame tier, except
`sensitive` needs >= 2 hit frames at least 1 s apart or one frame with `det_core` >= 0.85; otherwise
`review`. Mean scores are not used (they dilute short events).

Sampling: ffmpeg scene changes (`gt(scene,0.3)`, taken 0.08 s after the cut, at most 60) plus 20
midpoints of equal segments; scene frames within 0.5 s of an existing instant are dropped.
Known blind spot: a short event inside a long single-shot video can fall between sample points.

## Second opinion: why ViT and not CLIP + LAION head
The preferred second opinion (CLIP ViT-B/32 + LAION head) needs the head, a TensorFlow SavedModel,
converted locally. Parsing the SavedModel variable shards without TensorFlow needs the exact
AutoKeras architecture and could not be validated here (no TensorFlow, no weights in the
development environment), so it was NOT implemented. The documented fallback is used instead:
AdamCodd ViT-base int8 ONNX (Apache-2.0, pinned SHA-256). Its preprocessing (384 px, mean/std 0.5,
label order) is `"verified": false` in `models.json` and the int8-vs-fp32 drift is unmeasured; S04 must
verify both before the thresholds mean anything. The CLIP entries stay in `models.json` as
`planned`.
