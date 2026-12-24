# Learned re-ranking (DECLUTTER-LEARN, #643)

Opt-in local tool `declutter_learn.py` (off by default). It learns from the
owner's own `keep`/`junk` labels and **only orders** declutter candidates.
It never writes labels, never preselects, clears or moves media, and never
copies a label to a near-duplicate.

## Labels, model and cache

- Outputs (`--model-out`, `--rank-out`, explicit `--cache`) are refused
  inside a `*.photoslibrary` or inside the plan's scanned roots.
- Labels come from `review_ui.py` (`declutter` profile): `keep`/`junk` only.
  media-sensitive labels (`sensitive`, `not_sensitive`) are rejected, and the
  media-sensitive learner rejects `junk`; model files and caches carry their
  own tool marker and also reject each other.
- Features are deterministic metadata features from plan rows (class,
  subclass, kind, origin, reason tokens, date presence, log size). No pixel
  decoding or network is involved.
- The local cache is sensitive: `0600` file permissions where supported, key =
  content SHA-256 + feature-vector digest + feature version + model version
  (identical bytes with different metadata stay separate), no paths or
  labels. `--purge-cache` / `--delete-embeddings` deletes it; `--cache ""`
  disables it.
- The model JSON is written privately (`0600`) and carries
  `only_reranks`, `never_auto_clear` and `never_propagates_labels`.

## Commands

```bash
python3 -I scripts/declutter_learn.py --plan PLAN/plan.json --build-cache
python3 -I scripts/declutter_learn.py --plan PLAN/plan.json --labels labels.csv \
    --train --model-out learn-model.json
python3 -I scripts/declutter_learn.py --plan PLAN/plan.json \
    --model learn-model.json --rank --rank-out ranked.csv
python3 -I scripts/declutter_learn.py --plan PLAN/plan.json --labels labels.csv \
    --eval [--scores bakeoff-scores.csv] [--seed 7] [--test-fraction 0.3]
python3 -I scripts/declutter_learn.py --purge-cache
```

`declutter_scan.py --learn-model MODEL.json` only re-orders rows (adds
`learn_score`/`learn_rank`); without the flag output is unchanged.

## Held-out evaluation

`--eval` splits labelled rows by near-duplicate group (using
`declutter_eval.near_duplicate_split` when available, otherwise a stdlib
fallback with the same group-integrity rule), trains on the train split and
compares ordering metrics for `cues`, optional bakeoff modes (`zero_shot`,
`text_ratio`, `combined`) and the `probe` (+ `probe+text_ratio`). It reports
aggregate counts/metrics only and never changes verdicts. A vote on one item
never labels its perceptual-hash group: grouping is advisory for the split
and diagnostics only.
