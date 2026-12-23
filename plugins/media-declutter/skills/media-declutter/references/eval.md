# Local evaluation and calibration (DECLUTTER-EVAL #636)

`declutter_eval.py` measures the read-only scan against the owner's labels.
It is local-only, standard library + ffmpeg (perceptual hash for the split),
stdlib/plan labels are never uploaded, and the shareable summary carries
counts only (P12). Thresholds stay **uncalibrated** until owner labels exist.

## 1. Private inventory for sampling

The scan lists only `review` and `junk-candidate` rows; keepers are counts
only. To sample keepers (needed for the false-flag rate), ask the scan for the
private inventory:

```bash
python3 -I scripts/declutter_scan.py LIBRARY --out PLAN_DIR --min-age 10 \
    --cache "" --eval-inventory /path/outside/library/inventory.csv
```

- `--eval-inventory FILE` is optional and **off by default**; without it the
  scan outputs are unchanged. The file must be outside every scanned root and
  outside any Photos library. An existing inventory file is refused unless
  `--force-inventory` is passed (so a re-run cannot silently replace it).
- It contains one row per analysed unit (including `keep`):
  `path,class,subclass,reasons,origin,capture_date,size_bytes,kind`.
- Live Photo units, `_sensivel/`/`.nsfw.` units, placeholders, fresh and
  unreadable units are still never analysed or listed, so they are absent from
  the inventory too.
- **Private**: it carries local paths; never paste it into a shared report.
  The counts-only `summary.txt`/`report.html` stay shareable.

## 2. Sample a label template (uniform OR targeted, never mixed)

```bash
python3 -I scripts/declutter_eval.py --inventory inventory.csv \
    --sample-uniform 100 --sample-out sample.csv --seed 7
python3 -I scripts/declutter_eval.py --inventory inventory.csv \
    --sample-targeted 40 --stratum origin=whatsapp --stratum class=keep \
    --sample-out strand.csv --seed 7
```

- `--sample-uniform N` draws N units from the whole analysed universe.
- `--sample-targeted N --stratum FIELD=VALUE` draws N per named stratum
  (`origin`, `class`, `subclass` or `kind`, repeatable). It is for targeted
  subclasses (for example messenger keepers or one junk subclass); targeted
  rows are not a library-rate sample.
- The two sampling modes are **never mixed**: passing both, or `--stratum`
  with `--sample-uniform`, is a usage error (exit 2). The template is
  deterministic for a seed. An existing `--sample-out` file is **never
  overwritten by default** (labels are precious); pass `--force` explicitly to
  replace it.
- Header is the `review_ui.py` `declutter` profile protocol:
  `path,label,class,subclass,reasons`; `label` is blank and nothing is
  preselected. Label with the review UI (votes are `keep` or `junk`):

```bash
python3 -I scripts/review_ui.py --profile declutter sample.csv --out labels.csv
```

The `class`/`subclass`/`reasons` columns are copied from the scan. If an owner
fills `subclass` for a missed junk row (scan class `keep`), the per-subclass
recall can attribute it; otherwise missed rows land in `unknown`.

## 3. Evaluate

```bash
python3 -I scripts/declutter_eval.py --inventory inventory.csv \
    --labels labels.csv --seed 7 --test-fraction 0.3 \
    --summary summary.txt --out report.json
python3 -I scripts/declutter_eval.py --inventory inventory.csv \
    --labels labels.csv --seed 7 --json
```

`--plan PLAN_DIR/plan.json` is refused with a clear error (exit 1): a scan
plan holds candidate rows only (no keepers), so false-flag rates and junk
recall would be degenerate (every candidate is already flagged) and uniform
sampling would not cover keepers. Always pass the private inventory from
`declutter_scan.py --eval-inventory`. `--labels` rows must all match the
inventory (exit 1 otherwise); duplicate paths in labels are refused (no
double counting / too-narrow intervals); blank labels are counted as
unlabelled.

Metrics (Wilson 95% two-sided interval on every proportion; `n=0` shows n/a):

- **Primary: false-flag rate on keeper messenger-received units** - owner
  `keep` rows with `origin=whatsapp` predicted `review`/`junk-candidate`.
- **False-flag rate on all keepers** - all owner `keep` rows predicted
  `review`/`junk-candidate`.
- **Junk recall** - owner `junk` rows predicted `review`/`junk-candidate`,
  and **junk precision** among flagged rows.
- **Precision/recall per predicted class** (`keep`, `review`,
  `junk-candidate`): precision is for the class itself (keep precision =
  owner `keep` among predicted `keep`; flagged classes use owner `junk` as
  positive), recall is one-vs-rest for that class, and `owner_junk_rate` is
  always reported so the keep row is never shown inverted.
- **Recall per junk subclass** - owner `junk` rows grouped by the subclass
  column (`screenshot`, `card/meme`, `ad`, ...); owner-junk rate per predicted
  subclass is also reported. **Caveat:** `review_ui.py` copies the predicted
  subclass onto flagged rows, so subclass recall is optimistic/circular for
  missed junk until the owner fills `subclass` for missed rows; owner junk
  rows with no subclass land in `unknown`. The report carries this caveat
  explicitly.

### Sample-size note (bound under 1%)

With zero false flags in n keepers, the exact one-sided 95% upper bound is
`1 - 0.05^(1/n)`: it first drops below 1% at **n = 299 (~300 keepers)**. The
common rule of three gives `3/n` = 1% at 300. The two-sided Wilson upper bound
at 0/n is `z^2 / (n + z^2)` and needs about **n = 381** for the same 1% bound.
Single-rater labels remain one source of error; `--stratum` samples are not
weighted to the library rate.

## 4. Train/test split by near-duplicate group

`declutter_phash.py` computes a 64-bit difference hash (ffmpeg 9x8 grayscale)
plus mean luma and clusters items whose Hamming distance is within
`--phash-threshold` (default 8) and luma within `--luma-tolerance` (24).
Placeholders are never read (P1). Unreadable/unhashed items are placed
together in **one** fail-closed unhashed group (so identical unreadable items
can never land on opposite sides of the split); the report shows the count as
`unhashed grouped`. The seed deterministically shuffles whole groups into
train/test
(`--test-fraction`, default 0.3); `group_integrity` must be true (no group
crosses the split). If only one near-duplicate group exists (or
`--test-fraction 0`), the test split is empty and the report prints an
explicit SPLIT WARNING instead of silently omitting held-out rows. The report
shows all, train and test metrics; use test
numbers when choosing thresholds. Grouping is only for the split: **a label is
never propagated across a near-duplicate group**.

## 5. Privacy and exit codes

- Private on the owner's machine: inventory, labels, plan, `--scores-out` and
  `--list-false-flags` / `--list-missed` output (local paths, stdout only).
- Shareable: `summary.txt` (counts/categories only) and the aggregate JSON
  report (no paths or names).
- Exit codes: 0 ok, 1 refused/failed (bad data, unmatched labels), 2 usage.
- Tests use synthetic fixtures only; the plugin test suite covers seeded
  sampling, label join, Wilson bounds, split integrity, privacy and exits.
