# Delete defaults, quarantine and release (permanent)

Permanent deletion is the **default answer of the question** for two narrow cases, and only
after the full list was shown and the user gave an explicit answer with the dry-run token:

- **`exact` tier (byte-identical copies, same SHA-256)** via
  `apply.py --exact-action delete`. The CLI default without an explicit choice stays
  `quarantine`; `--exact-action skip` leaves exact copies alone. Every other tier keeps the
  old behaviour: `same` always goes to `_duplicados/` (permanent removal only through
  `--release-quarantine --include-same`); `related` is listed only and never moved.
- **Confirmed TikTok/Kwai stamps** via `social_apply.py --action delete` (supported networks
  only; `likely`, experimental/name-only entries, editor marks and other networks are never
  deleted). Without an explicit answer the social action is `skip`; `--action quarantine`
  moves to `_social_stamp/` with undo.

## Exact copies (apply.py)

```bash
python3 -I scripts/apply.py PLAN_DIR/plan.json --exact-action delete          # dry run + token
python3 -I scripts/apply.py PLAN_DIR/plan.json --exact-action delete --apply --confirm TOKEN
```

- `--apply --exact-action delete` **without** the token from the dry run (or with `--yes`
  alone) stays a dry run (exit 2); a wrong token refuses with exit 1.
- The dry run prints count, total size, every loser with its keeper location (scanned root
  or reference folder), `PERMANENT DELETION` and a token bound to the SHA-256 of every loser
  **and** keeper (plus sidecars/Live members).
- Before any unlink both loser and keeper are re-hashed (SHA-256 matching the plan and a
  byte-by-byte compare). One changed file, a missing/changed keeper, or a keeper outside
  the scanned roots/reference folders refuses the whole batch; nothing is deleted.
- Hard links and any path alias are never deleted (deleting one frees nothing and can break
  the other path); files must be regular files, never symlinks/junctions and never inside a
  Photos library or a reference folder (a keeper may live in a reference folder, named in the
  list).
- Sidecars (`.xmp`, `.aae`, Takeout `.json`) are deleted with the loser **only** when they
  are byte-identical to the keeper's equivalent sidecar (same type). A loser sidecar with
  extra metadata makes that unit quarantine instead and is listed (run `--merge-metadata`
  first if the user wants to keep it). A Live Photo pair is deleted only when both members
  are exact copies of the keeper pair; otherwise the unit quarantines.
- Every deletion is journaled (`deleting` then `deleted`) with path, size, SHA-256, keeper
  path/SHA-256 and sidecars; `undo.py` reports these files as "deleted at the user's request,
  cannot be restored" and carries on restoring quarantined units/stages.
- Final report: `N exact copies deleted (X MiB), M quarantined (same), K related listed`.

## Social stamps (social_apply.py)

```bash
python3 -I scripts/social_apply.py SOCIAL_PLAN/social_plan.json --action delete
python3 -I scripts/social_apply.py SOCIAL_PLAN/social_plan.json --action delete --apply --confirm TOKEN
```

Only `confirmed` rows of supported networks (TikTok and Kwai) are eligible; sidecars are
deleted with the video and listed. The dry run shows count, size, the full list and the token;
any changed file refuses the whole batch and nothing is deleted. Deletions are journaled with
path, size, SHA-256, network and score; `social_undo.py` reports them as deleted at the user's
request and continues restoring quarantined units. `--action quarantine` (with `--only
labels.csv` or `--allow-unreviewed` after showing the list) keeps today's reversible move to
`_social_stamp/`.

## Quarantine and `--release-quarantine`

`apply.py --apply` (without `--exact-action delete`) still moves non-keepers to `_duplicados/`
(or `--quarantine DIR`) and `undo.py` puts them back. That quarantine is reversible and needs
no extra space on the same volume (hard link or no-overwrite rename; a cross-volume
quarantine copies one file at a time and checks free space first, refusing with zero changes
if it does not fit).

Freeing the space of files already sitting in `_duplicados/` (and `same` groups) remains a
separate, permanent command:

```bash
python3 -I scripts/apply.py --release-quarantine --journal PLAN_DIR/journal.jsonl
# dry run: lists eligible files and prints a token (nothing is deleted)
python3 -I scripts/apply.py --release-quarantine --journal PLAN_DIR/journal.jsonl \
    --yes --confirm TOKEN [--include-same | --tiers exact,same] [--only PATH] \
    [--keeper-map FILE]
```

- Default is a dry run; nothing is deleted without `--yes --confirm TOKEN` (a wrong or
  missing token exits 1 and deletes nothing).
- Only `exact` groups are eligible by default; `same` needs `--include-same` or
  `--tiers exact,same` explicitly.
- Only files recorded in the journal are candidates; stray files are never touched.
- Each file must still match its journaled SHA-256, its keeper must still exist and match
  the planned SHA-256, and its path must be inside the quarantine folder; otherwise the run
  refuses with exit 1 and releases nothing. `--keeper-map FILE` lets a sibling orchestrator
  (consolidate) pass `{original_keeper: current_path}` after organize/convert moved or
  converted the keeper; an entry `{path: null, reason: ...}` refuses that keeper (for a
  converted keeper whose original backup was released, the duplicate is the last copy).
- Each release is journaled (`releasing`) before unlink and (`released`) after; `undo.py`
  then reports those files as cannot be restored and still restores the unreleased ones.
- `--only PATH` restricts the run to one journaled source or quarantine path; a path not in
  the journal is refused.
