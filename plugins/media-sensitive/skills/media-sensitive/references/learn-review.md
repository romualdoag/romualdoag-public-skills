# Learned review re-ranking and near-duplicates (opt-in, #613)

Labelling some review items can shrink or reorder the rest of the queue, and
rescoring needs no re-decoding. Everything on this page is **opt-in and local**:
without the flags the scan, the review UI and the evaluation harness behave
exactly as before. The learned head only **re-ranks** the review queue; it never
auto-clears an item, never changes a tier or a label, and never copies a `safe`
verdict to a near-duplicate.

## 1. Local sensitive cache

`scripts/learn_review.py` stores score-derived feature embeddings (and, when a
future embedder puts an `embedding` list on plan units, that embedding) keyed
by **content SHA-256 + embedding version + model version**:

- default file: `$XDG_CACHE_HOME/media-sensitive/review-learn-cache.json`
  (macOS user cache / `%LOCALAPPDATA%` on native Windows), written atomically
  with `0600` permissions where the OS supports them;
- entries hold only the content hash, versions, the embedding vector and the
  summary scores — no file paths, no labels, no media bytes;
- local only, never the network; treat the cache as sensitive data like
  `labels.csv` and keep it out of repositories and sync folders.

Commands:

```bash
# build/refresh the cache from stored plan scores (no re-decode)
python3 -I scripts/learn_review.py --plan OUT/plan.json --build-cache
# clear the scores/embeddings cache (alias: --delete-embeddings)
python3 -I scripts/learn_review.py --purge-cache
python3 -I scripts/learn_review.py --delete-embeddings --cache FILE
```

`--cache FILE` overrides the default path. Purging deletes the cache file and
reports how many entries were removed; it does not touch `labels.csv` or any
media. A corrupted cache is refused (fail closed) instead of silently reused.

## 2. Training a small logistic-regression head

The trainer uses the owner's local `labels.csv` (the `review_app.py` format:
`path,label,max_detector,max_second_opinion,evidence,tier`) joined to the plan
units by path, and reads embeddings from the cache. The default embedding is a
deterministic 10-value score vector (detector, second opinion, product,
divergence, threshold flags, coarse evidence flags, video flag), so no media
decode or model download is needed. Plan units may instead carry an explicit
`embedding` list plus `embedding_version` for a future embedder (the card
names SigLIP2 ONNX as a candidate, but it is not bundled and no new dependency
is added here).

```bash
python3 -I scripts/learn_review.py --plan OUT/plan.json --labels labels.csv \
    --train --model-out learn-model.json --cache ~/review-learn-cache.json
```

The fit is pure standard-library IRLS/Newton with:

- standardised features and an L2 penalty on the coefficients (default
  `--l2 1.0`, never the intercept) so few positives cannot fit an unbounded
  separating hyperplane;
- balanced class weights (each class carries the same total weight) to keep
  the few sensitive labels influential without letting them dominate;
- a refusal (exit 1) when labels are unmatched, there is only one class, or
  the embedding versions are mixed.

The model JSON is also local sensitive data (`0600` where supported). Delete
it with the cache when it is no longer needed.

## 3. Re-ranking the review queue (never auto-clear)

`review_app.py` and the shared `review_ui.py --profile sensitive` accept
opt-in flags; with none of them the page, queue order and JSON are unchanged:

```bash
python3 -I scripts/review_app.py review.csv --out labels.csv \
    --learn-model learn-model.json [--learn-plan OUT/plan.json]
python3 -I scripts/review_ui.py --profile sensitive review.csv --out labels.csv \
    --learn-model learn-model.json [--learn-plan OUT/plan.json]
```

- `--learn-model FILE` orders unlabelled items by the model probability
  (highest first), falling back to the usual uncertainty order when an item
  cannot be scored. Queue items gain `learn_score`; tiers, labels and files are
  untouched. No item is ever auto-cleared or marked `safe` by the model.
- `--learn-plan OUT/plan.json` joins items to plan units by path so cached
  content hashes/embeddings are available (optional for the default score
  embedding; needed for an explicit embedder).
- `--learn-near-dup` adds advisory near-duplicate groups; see below.

## 4. Near-duplicate groups for one-click review

`--learn-near-dup` computes exact content-hash groups plus stdlib 64-bit
perceptual hashes (pHash: 32x32 DCT-II 8x8 median; dHash: 9x8 gradient;
PDQ-style grouping, not Meta's PDQ implementation). PNG/PPM decode in pure
Python; other images/video first frames use the local `ffmpeg` when available.
A group joins items whose content SHA-256 matches or whose pHash **or** dHash
Hamming distance is at most `--learn-dup-distance` (default 8, range 0..64).
Items that cannot be decoded still group by exact content hash.

The UI shows the groups at `/api/dup_groups` (loopback + Host/CSRF gates like
the other endpoints) with an explicit "grupo explícito" vote
(`/api/vote_dup_group`). That action is the owner clicking to label the group;
nothing propagates automatically, and voting one item never labels its
near-duplicate. Grouping is advisory ordering/review only.

## 5. Measuring queue reduction at equal recall

The #611 harness reports the learned re-rank on the same local labels:

```bash
python3 -I scripts/eval_review.py --plan OUT/plan.json --labels labels.csv \
    --learn-model learn-model.json --recall-floor 0.95 --json
```

When `--learn-model` is given, the report gains a `learn_review` block:
queue scope is the labelled items replayed as `review`; baseline order is the
review UI uncertainty order; learned order is the model probability order
(ties fall back to baseline). `calibration.queue_reduction` cuts each order at
the smallest prefix reaching the recall floor and reports `baseline.k`,
`learned.k`, `queue_reduction` (items saved) and `queue_reduction_rate`.
`verdicts_unchanged` is always true, `auto_clear` and
`copies_safe_verdicts` are always false. Without the flag the JSON report is
unchanged (no `learn_review` key).

On synthetic fixtures (synthetic labels in the plugin tests; no owner data),
the trainer learns the planted score pattern and the learned order reaches the
same recall with a smaller prefix than the baseline order: in the 10-item
fixture (4 sensitive, 6 not_sensitive), recall floor 0.95 needs a 10-item
prefix in the baseline uncertainty order vs 4 items in the learned order
(6 items saved, 60%). These fixtures only demonstrate the plumbing; real
labels and a held-out evaluation remain the owner's decision, and the shipped
thresholds are never changed by this code.

## 6. Limits

- The default embedding is derived from stored scores; it cannot recover
  information the detector/second opinion did not record. A real image
  embedder (e.g. SigLIP2 ONNX) is a future candidate and would need its own
  dependency/size consent and cache version bump.
- In-sample fixture metrics are not proof of held-out improvement; validate on
  the owner's labels before relying on a model.
- Perceptual grouping is degenerate on flat/uniform images (all share a
  uniform hash); exact content-hash grouping still separates different files.
- Re-ranking changes only presentation order. Applying dispositions still uses
  the unchanged tiers and the owner's `labels.csv`.
