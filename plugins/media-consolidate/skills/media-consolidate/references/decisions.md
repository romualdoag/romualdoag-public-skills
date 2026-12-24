# Recorded user decisions (media-consolidate)

Defaults below are the user's final choices. Do not re-ask; the agent records a
different stage decision only after showing the sibling report and getting an
explicit yes.

- **P-U1 work mode**: no working-area copy by default. Stages work directly on the
  given folders (the user says they are already a copy); `--work-mode move` is an
  alias of `in-place` and the given folders are the ones changed. Every stage still
  runs plan -> dry-run -> confirm -> apply with undo. `--work-mode copy` first makes
  SHA-256-verified copies into `WORK/` and the sources are then never touched again.
  Zip/tgz sources require `--work-mode copy`; in copy mode archives are extracted
  one at a time (the skill never deletes them; it says which can be deleted).
  Intake exists only in copy mode (#527: in-place intake commands are no-ops).
- **P-U2 repair**: diagnose decodes the WHOLE video (`--json --full`), correctness first.
- **P-U3 sensitive**: the sensitive stage is in the default flow; model download and
  the venv install each ask their own consent (AGPL-3.0 disclosed for NudeNet);
  skippable per run.
- **P-U4 convert**: skips `_revisar/` until the user resolves those dates
  (opt in later with `--include-revisar`).
- **Order (#667, owner 2026-12-24; reverses #519)**: convert runs AFTER sensitive
  and declutter (intake -> repair -> dedup -> organize -> sensitive -> declutter
  (optional) -> convert), so files quarantined/moved by sensitive/declutter are
  never encoded or backed up. A `.nsfw` rename stays in the year folder and is
  converted with the marker kept in the output name and backup (expected). Useful
  results recorded by sensitive/declutter before convert still apply to the
  converted files (reports, release keeper map, journal counts). Skipping
  sensitive or declutter never blocks convert. State files with the old
  `convert-before-sensitive` order are refused with a clear message, never
  reordered midway. Undo is strictly reverse: convert -> declutter (optional) ->
  sensitive -> organize -> dedup -> repair; sensitive undo is refused while
  convert is applied.
- **Storage move (#525)**: total space forecast at init (estimate) and after each
  scan (exact), per volume: free now, peak extra, bytes that stay used at the end.
  Insufficient disk is refused before any change. Convert budgeted batches and the
  convert-backup release are explicit actions with their own token, never automatic.
- **Release flow (#546)**: the convert forecast shows both the backups kept until
  release and the converted output estimate after release. `release --what
  duplicates` and `--what convert-backup` delegate to the sibling releases; a
  duplicate is only released after the keeper is resolved through organize/convert
  and its SHA-256 matches (converted keeper via backup, target hash checked;
  released backup when it is the last copy refuses). `size_grew` is information;
  quality/parity/structure warnings need `--include-warned`. A released item is a
  known final state: undo skips it, reports what stays converted, and continues
  through the earlier stages (organize moves a kept converted file back).

Pipeline order (each stage needs the previous one done):

```
0 intake -> 1 repair (diagnose) -> 2 dedup (+social-stamp) -> 3 organize ->
4 sensitive -> 5 declutter (optional) -> 6 convert
```

`media-consolidate` is a thin state machine: no media logic of its own, never
auto-applies (each mutation needs the confirmation token the stage's own dry-run
prints), never deletes user media. The only files it writes itself are its state
folder plus, in copy mode, the verified copies of the sources.

Per-stage commands and contracts: [stages.md](stages.md).
