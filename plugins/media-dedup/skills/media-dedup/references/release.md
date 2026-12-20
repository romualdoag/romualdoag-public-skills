# Quarantine versus release (permanent)

`apply.py --apply` never deletes: non-keepers move to `_duplicados/` (or `--quarantine DIR`)
and `undo.py` puts them back. That quarantine is reversible and needs no extra space on the
same volume (hard link or no-overwrite rename; a cross-volume quarantine copies one file at
a time and checks free space first, refusing with zero changes if it does not fit).

Freeing the space for good is a separate, permanent command:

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
