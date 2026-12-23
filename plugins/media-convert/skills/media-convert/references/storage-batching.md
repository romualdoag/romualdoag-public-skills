# Batching and backup release (small disk)

On a disk that cannot hold originals and converted files together, convert a batch, review
it, release that batch's backup originals, then convert the next batch. Convert and release
are **never** combined in one command: the review between them is the safety net, because
re-encoding loses quality that cannot be recovered.

## Budgeted run

```bash
python3 -I scripts/apply.py PLAN_DIR --apply --max-new-bytes SIZE
```

Stops cleanly between items once this run has added SIZE bytes of converted outputs (no
encode temp left behind). Re-running the same command continues from the plan; done/kept
items are skipped. `--max-new-bytes` forces serial conversion (one item at a time). A dry
run lists every candidate and ignores the budget.

## Release backups (separate permanent step)

```bash
python3 -I scripts/apply.py --release-backup PLAN_DIR
# dry run: lists eligible backups and prints a token (nothing deleted)
python3 -I scripts/apply.py --release-backup PLAN_DIR --yes --confirm TOKEN \
    [--allow-warned] [--only ID,...]
```

An original is released only when the journal says `done`, the converted target exists with
its journaled SHA-256, the backup still matches the source SHA-256, and the item has no
quality, parity or structure warning (`size_grew`/`remux_grew` are reported as information;
`--allow-warned`/`--include-warned` overrides the warning skip for the items it names).
Skipped warning groups are counted with their reason. Only backups recorded
in the journal are candidates; stray files are never touched. A wrong/missing token or any
refusal exits nonzero and releases nothing. Each release is journaled (`releasing`) before
the backup is unlinked and (`released`) after, so a kill during release leaves a state the
journal explains and the converted file intact. A released item is a known final state:
`undo.py` skips it (it stays converted, saying `1 item was released and stays converted`,
not counted in the item total), renames its renamed sidecars back to the pre-convert
names, and restores the unreleased ones without blocking earlier stages.

## Forecast

`summary.txt`/`report.html` and `media-consolidate`'s `space_plan.py` forecast:

- backup on the same volume: sum of estimated outputs (growth forecast by source codec, #597; an
  estimate with a range, not a guarantee) + the biggest temp file;
- backup on another volume: the originals on the backup volume (+ biggest temp on target);
- space after release: backups deleted, converted outputs remain (net target usage estimate with
  a range; never a bare "frees space");
- the preflight also prints both numbers explicitly: backups kept until release and the
  converted output estimate after release (range and expected growth-guard rejections; actual
  output growth is only known after apply).
