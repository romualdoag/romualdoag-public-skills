# Extra review passes (opt-in local tie-break models, #621/#623)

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

# 2) opt-in extra pass, one model per run (e.g. Marqo; fetch only after user agrees)
python3 -I scripts/fetch_models.py --manifest scripts/bakeoff_models.json \
    --only marqo-nsfw-384-onnx --yes   # only after the user agrees (shows licence/size)
python3 -I scripts/tiebreak.py --out OUT --tiebreak-model marqo-nsfw-384-onnx

# 3) optional further passes / funnel on unsure only
python3 -I scripts/tiebreak.py --out OUT --tiebreak-model owenelliott-safety-s-onnx \
    --only-unsure

# 4) optional #611 owner labels to report precision/miss rate per bucket
python3 -I scripts/tiebreak.py --out OUT --tiebreak-model marqo-nsfw-384-onnx \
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
fingerprints, combined buckets, optional label evaluation); keep it with the
report folder. `plan.json` and all tiers are untouched.

When `--labels FILE` is given (or `OUT/labels.csv` exists) the run joins the
#611 owner labels and reports per bucket: labelled/sensitive/not_sensitive
counts, `precision` (sensitive / labelled in the bucket) and `miss_rate`
(sensitive in the bucket / all labelled sensitive) — aggregate counts only,
never paths. This measures the buckets; it does not change thresholds or
labels.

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

## Models and download safeguards (#623 first pass: Marqo)

The registry is `scripts/bakeoff_models.json` (never read by `scan.py` or
`fetch_models.py` defaults). Models are selectable by registry name; every
extra pass requires a ready entry with a pinned SHA-256 and size. Weights are
never downloaded by `tiebreak.py`: if the pinned file is not cached, the run
refuses (exit 1) and prints the licence, size, disclosure and the
`fetch_models.py --manifest ... --only NAME --yes` command — ask the user and
get explicit consent first; `fetch_models.py` shows licence/size and asks
unless `--yes` is passed. `marqo-nsfw-384-onnx` is the first extra model:
Apache-2.0 (Marqo weights, KanariKanaru ONNX conversion), 22,450,633 bytes,
SHA-256 `e9350e57…1c24d2` (full pin in the registry).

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

## Limits / what is advisory

- Buckets are **advisory only**: no tier change, no auto-clear, no file move,
  no automatic apply. The #621/#623 trials compared against the default
  models' **verdicts (proxies), not human labels**; accuracy/precision claims
  need the owner's #611 labels. Use `--labels` to measure them per bucket.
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

## Tests

The plugin test suite (outside the installed skill) covers the mock seam
without weights/download/onnxruntime (CI-safe): no-flag scan output parity
(golden bytes + no tiebreak files), review-only scoring, single-model bucket,
quorum 3/4 and 4/4 closing and 2/4 split, configurable quorum, 4-model
end-to-end passes, `--only-unsure` funnel, journal resume after simulated
kill, missing-weight refusal before download, hash-pin registry checks, Marqo
preprocessing metadata/Catmull–Rom helper, label precision/miss-rate
evaluation, bucket ordering and explicit batch votes in both review UIs, and
these docs limits. Optional real-weight checks skip when the model cache is
absent.
