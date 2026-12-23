# Local review evaluation and calibration (#611)

The scan sends roughly one in seven items to `review` (1,196 of 8,078 units in the
owner's partial library run) and nobody measured how many of those are false
positives or how many sensitive items are missed. This page describes the local
harness and the calibration framework that make both numbers measurable in one
command. Nothing here uploads labels or changes the shipped thresholds on its
own: **collecting labels and recalibrating is an owner step**.

## 1. Collect a local label sample

Labels stay in a local CSV on the owner's machine; the harness never touches the
network and prints only aggregate counts/metrics (no paths).

1. Label a sample of `review` items: use the local review UI
   (`scripts/review_app.py review.csv --out labels.csv`) or fill a spreadsheet
   with the same header. A `review.csv` row already carries the scores.
2. Create a blank template for a **random sample of `safe` items** from the same
   scan output:

   ```bash
   python3 -I scripts/eval_review.py --plan OUT/plan.json --sample-safe 100 \
       --sample-out labels-safe.csv --seed 7
   ```

   `--sample-review 100 --sample-out labels-review.csv` does the same for
   `review` units if the owner prefers a fresh sample instead of `review.csv`.
   The template header is the review UI protocol:
   `path,label,max_detector,max_second_opinion,evidence,tier`; leave `label`
   blank until the owner votes `sensitive` or `not_sensitive`. Blank rows are
   counted as `unlabelled` and skipped.
3. Combine or keep the two files; pass one `--labels` file to the harness (it
   accepts any labels CSV with `path` and `label` columns).

The `tier` column (or the plan unit's stored tier) is the sampling stratum:
with a `review` sample plus a random `safe` sample the raw sample rate is not
the library rate, so the report also prints a stratified estimate weighted by
the plan's tier counts. The weighted miss/recall only covers the sampled
strata; sensitives in unsampled strata are not counted.

## 2. One command: review rate and misses

```bash
python3 -I scripts/eval_review.py --plan OUT/plan.json --labels labels.csv
python3 -I scripts/eval_review.py --plan OUT/plan.json --labels labels.csv --json
```

The command replays the **stored** per-frame scores from `plan.json`
(`det_core`, `det_body`, `det_covered`, `second`; no media decoding, no model
calls) through the current tier rules or a candidate config, joins the owner's
labels by path, and reports:

| Metric | Meaning |
|---|---|
| `recall` | sensitive labels predicted `review` or `sensitive` / all sensitive labels |
| `miss_rate` | sensitive labels predicted `safe` / all sensitive labels |
| `review_rate` | all labelled items predicted `review` / labelled items |
| `flagged_rate` | predicted `review` + `sensitive` / labelled items (human workload) |
| `precision` | sensitive labels flagged / all flagged labels |
| `tp/fp/fn/tn` | confusion counts (unweighted sample) |
| weighted block | stratified estimate over the sampled `tier` strata using plan counts |

The report also prints **review rate at a fixed recall floor** (default 0.95):
the unified 0.30 cutoff (cut + corroboration + lone-second bar) is swept on
these labels and the eligible cutoff with the lowest flagged rate is shown
(ties prefer the lowest review rate, then the highest cutoff). `--sweep-corroboration`
prints the full table. `--list-missed` is the only opt-in that prints local
paths of missed sensitive labels (never in JSON). Exit codes: 0 ok, 1 refused/
failed (bad data, unmatched labels), 2 usage.

`--second-scores FILE` (header `path,score`) replaces the stored second opinion
for the same replay; this is the bridge for a bakeoff candidate
(`scripts/bakeoff.py --model NAME --score-paths ... --scores-out ...`). The
override applies the candidate's unit-level score to every frame of that unit,
which is exact for images and an approximation for videos; document it when
quoting results.

## 3. Calibration framework (`scripts/calibration.py`)

The framework is pure stdlib and keeps the shipped thresholds as the default
config (`DEFAULT_CONFIG` equals `tiers.BASE` + `SECOND_CUT`; parity with
`tiers.frame_tier`/`unit_tier` is pinned on the 114 owner-labelled points and a
boundary grid by the plugin test suite, outside the installed skill).

Config structure (JSON; partial configs are merged over the defaults):

- `second.temperature`: temperature scaling for the stored second probability,
  applied as `sigmoid(logit(p) / T)` before every second bar. `T=1` is identity,
  `T>1` softens toward 0.5, `T<1` sharpens. `fit_temperature` minimises binary
  NLL on `(second, sensitive)` pairs; the fit is **in-sample** (reported as
  `temperature_fit`), never proof of held-out improvement. The report always
  includes the in-sample fit; `--emit-config FILE --apply-temperature` writes it
  into a candidate file.
- `detector` per-class thresholds: `core` (exposed genitalia/anus/female breast)
  is the strong class and may trigger `review` alone; `body` (exposed buttocks)
  and `covered` (covered genitalia/breast) are **weak classes and never trigger
  alone** — `validate_config` refuses `alone: true` on them, and replay only
  counts them when the second opinion corroborates. `covered.review` defaults
  to `null` (never flags alone or with corroboration, matching the shipped
  rule); a candidate may set a threshold while keeping `alone: false`.
- `second.cut` (S-TIE2 cut), `second.corroborate` (weak-class corroboration) and
  `second.review` (lone-second review) default to 0.30; `config_with_cutoff`
  moves all three together so the unified 0.30 bar is retuned as one knob.
  `second.sensitive` (0.50) and `second.strong` (0.30) are the sensitive-rule
  second bars; `detector.core` carries `review` 0.65 / `sensitive` 0.60 /
  `strong` 0.85 / `corroborate` 0.50.

Candidate workflow (owner, after labels exist):

```bash
# evaluate the defaults and the best cutoff at the recall floor
python3 -I scripts/eval_review.py --plan OUT/plan.json --labels labels.csv --json
# evaluate an explicit candidate config or a single knob
python3 -I scripts/eval_review.py --plan OUT/plan.json --labels labels.csv \
    --config candidate.json --recall-floor 0.95 --sweep-corroboration
# write a candidate config (does not edit tiers.py or any default)
python3 -I scripts/eval_review.py --plan OUT/plan.json --labels labels.csv \
    --cutoff 0.25 --emit-config candidate.json
```

**No owner labels are stored in this repository.** The harness is exercised
with synthetic test labels in the plugin test suite; the current defaults
(0.30 cutoff, temperature 1.0, current per-class bars) stay unchanged. Any
threshold change must come with owner labels and a harness output justifying it
(review rate at the chosen recall floor vs the current defaults); that change
is a separate decision, not made by this code.

## 4. Limits

- The harness replays stored scores; it cannot recover per-class NudeNet scores
  beyond the three stored groups (`det_core`/`det_body`/`det_covered`) and the
  `top` class name. Per-class thresholds therefore operate on those groups.
- If a labels CSV has no matching plan unit, the command refuses (exit 1)
  instead of silently computing partial metrics.
- Temperature scaling is fit in-sample; stratified weighting only covers
  sampled strata; a candidate second score applied per unit is exact for images
  and an approximation for videos.
- Labels are local private data: keep the CSV and candidate configs outside the
  repository, never upload them, and share only aggregate metrics.
