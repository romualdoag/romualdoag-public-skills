# Recorded user decisions (media-consolidate)

Defaults below are the user's final choices. Do not re-ask; the agent records a
different stage decision only after showing the sibling report and getting an
explicit yes.

- **P-U1 work mode**: no working-area copy by default. Stages work directly on the
  given folders (the user says they are already a copy); every stage still runs
  plan -> dry-run -> confirm -> apply with undo. `--work-mode copy` first makes
  SHA-256-verified copies into `WORK/` and the sources are then never touched again.
  Zip/tgz sources require `--work-mode copy`.
- **P-U2 repair**: diagnose decodes the WHOLE video (`--json --full`), correctness first.
- **P-U3 sensitive**: the sensitive stage is in the default flow; model download and
  the venv install each ask their own consent (AGPL-3.0 disclosed for NudeNet);
  skippable per run.
- **P-U4 convert**: skips `_revisar/` until the user resolves those dates
  (opt in later with `--include-revisar`).

Pipeline order (each stage needs the previous one done):

```
0 intake -> 1 repair (diagnose) -> 2 dedup (+social-stamp) -> 3 organize -> 4 sensitive -> 5 convert
```

`media-consolidate` is a thin state machine: no media logic of its own, never
auto-applies (each mutation needs the confirmation token the stage's own dry-run
prints), never deletes user media. The only files it writes itself are its state
folder plus, in copy mode, the verified copies of the sources.

Per-stage commands and contracts: [stages.md](stages.md).
