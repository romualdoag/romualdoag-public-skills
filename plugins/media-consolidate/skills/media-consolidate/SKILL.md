---
name: media-consolidate
description: Consolidate several photo/video dumps (Google Takeout, Apple Photos exports, old backups, phone dumps) into one deduplicated, correctly dated library by running the sibling skills in a fixed order with a user checkpoint before every stage. Use when the user wants to merge or consolidate libraries. Plan, dry-run token, apply, full reverse undo; deletes exact copies or confirmed supported-network stamps only after an explicit user choice and dry-run token (quarantine is the reversible option). Refuses `*.photoslibrary` bundles by path name alone (no tool contact) and gives the export steps. Optional declutter stage is opt-in (`--with-declutter`), runs after sensitive and before convert, skipped by default.
license: MIT
compatibility: Any agent that can run shell commands. Requires python3 (3.9+); each stage additionally needs its sibling skill installed (the combined doctor reports exactly what is missing). macOS and Linux; native Windows runs the Python flow with `py -I` (the combined doctor and the bash installer/prerequisite scripts need bash: use WSL/Git Bash or follow `references/quickstart-windows.md`).
metadata:
  author: romualdoag
  version: "2.0.16"
  repository: https://github.com/romualdoag/romualdoag-public-skills
---

# Media consolidate (scan, dry-run, apply, undo)

One entry point that turns several photo/video dumps into one library
`DEST/YYYY/YYYY-MM-DD_HHMMSS.ext`, by running the sibling skills in a fixed
order with a user checkpoint between every stage.

```
0 intake  ->  1 repair (diagnose + batch fix)  ->  2 dedup (+social-stamp)  ->  3 organize  ->  4 sensitive
optional 5 declutter (--with-declutter only; after sensitive)  ->  6 convert
```

`media-consolidate` is a **thin state machine**: it has **no media logic of
its own** - no hashing for similarity, no date reading, no decoding, no
classification, no conversion. Every media decision is made by a sibling
script called through `subprocess` (argument list, never `shell=True`). It
**never auto-applies** (each mutation needs the confirmation token that only
the stage's own dry-run prints), **never deletes on its own** (exact copies or
confirmed supported-network stamps are deleted only when the user explicitly
chooses delete and confirms the dry-run token; quarantine is reversible), and the only
files it writes itself are its state folder plus, in copy mode, the verified
copies of the sources.

Stage contracts, fingerprints, undo order and the test plan live in the skill:
`references/decisions.md` (user decisions, do not re-ask). Per-stage details: [references/stages.md](references/stages.md).

> **STOP - `*.photoslibrary` in the request:** if the user names a path ending in
> `.photoslibrary` (or inside one), run NO tool at all before refusing - no Bash,
> Read, Glob, Grep, ls, stat, find, not even on its parent folder or to confirm it
> exists. Refuse from the path text alone, give the export steps (golden rule 6),
> and ask for an exported folder.

## Golden rules

1. **Sources are read-only** (copy mode) or a disposable copy the user confirmed (in-place mode, the default); stages only touch the work area, `STATE` and `DEST`.
2. **Work directly on the given folders by default** (`--work-mode in-place` or alias `move`: the given folders are changed); `--work-mode copy` first makes SHA-256-verified copies into `WORK/` and never touches the sources again; intake exists only in copy mode (in-place `scan`/`dry-run`/`rescan`/`apply intake` are no-ops, exit 0, stage stays skipped).
3. **Plan -> dry-run -> explicit yes -> apply.** Silence or a vague/unsure answer ("ok I guess", "pode ser", "faz o que achar melhor") is never a yes, even after a
   dry-run summary/token was shown: do not run `apply`/`--confirm`; re-ask for an explicit yes in the user's language saying what it authorizes: (1) the stage, action and which files/counts, (2) that sources and everything else stay untouched, and (3) how the stage is undone (the stage's sibling skill `undo.py` — media-convert/media-dedup/media-organize/media-sensitive — with the state journal).
   Include this authorization in every reply to a vague answer, even when you must also ask for
   missing details (STATE, sources, destination, dry-run token) - never reply only with questions
   and never defer the yes question to a later turn; end THIS reply with the exact line (in the
   user's language): "Nothing has been applied. Do you authorize this scope? Reply yes or no." 
   A user-quoted token is not approval; only your own dry-run's token binds (first 8 hex of SHA-256(plan bytes + dry-run bytes + stage name)).
4. **Never invent data.** Uncertain files go to a review list for the user.
5. **Undo is strictly reverse**: convert -> declutter (optional) -> sensitive -> organize -> dedup -> repair (also restores `_social_stamp/` via `social_undo.py` (sibling skill media-dedup)), stopping at the first refused stage; an item whose original backup was released is skipped (it stays converted, with renamed sidecars back at their old names) and never blocks the earlier stages; organize returns a released converted file under the target extension (`<orig>.mp4`); sensitive undo is refused while convert is applied; repair is last and its journal removes only the `*_fixed.*` files it created.
6. **Refuse `*.photoslibrary` from the path name alone** anywhere (source, reference, work, dest): refuse BEFORE any tool runs - never locate, list, stat, glob, grep, read or search for the bundle or its parent folder (no Read/Glob/Grep/Bash at all; the path text is enough), give the export steps (Photos > File > Export > Export Unmodified Originals with Export IPTC as XMP, or `osxphotos export`), propose nothing inside it; also refuse stale plans, changed inputs (exit 5) and token mismatches (exit 6).
7. **Prerequisite check first**: on macOS/Linux/WSL/Git Bash run `bash scripts/check_prereqs.sh --json` before asking for paths; native Windows without bash follows `references/quickstart-windows.md` (manual `py --version`, `ffmpeg -version`, `exiftool -ver` check), show what is missing and the install plan, ask before any install;
   after `init`, `consolidate.py doctor --state STATE` merges the sibling reports (one install plan, one yes), except the sensitive models/venv (own consent at that stage). A doctor without bash fails closed (`doctor_ran: false`, `required_ok: false`, exit 1) — never treat it as verified.

## Workflow (in the user's language: first reply, then one question at a time)

Run commands from this skill's folder (the one containing `scripts/`). On macOS/Linux use `python3 -I ...`; on native Windows PowerShell use `py -I ...` with `\` separators.

0. **First reply (mandatory, before any question):** if the user names a `.photoslibrary` path (or one inside it), refuse
   from the path text alone per golden rule 6 (no Read/Glob/Grep/Bash contact with the bundle or its folder, no prerequisite
   check first) and ask for an exported folder; stop there. Otherwise start EVERY run with the pipeline sentence (in the user's language, whatever the
   prompt language): "I'll run the media-consolidate pipeline: intake -> repair -> dedup -> organize ->
   sensitive -> declutter (optional) -> convert, with a dry-run and your explicit yes before every stage." Do not skip this sentence.
   Then run `bash scripts/check_prereqs.sh --json` FIRST (native Windows without bash: the manual check in `references/quickstart-windows.md`), report what is ok or missing (the install plan), ask before any install,
   and ask the first missing detail (one question at a time).
1. **Sources**: which folders / Takeout zips / Apple exports; label each.
   Refuse `*.photoslibrary` with the export instructions.
   **Takeout trash folder** (asked once): exclude (default) or include `Takeout/Google Fotos/Lixeira` / `Google Photos/Trash`? Record with `--takeout-trash exclude|include`; `report` shows excluded counts per trash. System/recycle/snapshot folders (`#recycle`, `@Recycle`, `#snapshot`, `@Recently-Snapshot`, `$RECYCLE.BIN`, `System Volume Information`, `lost+found`) are always skipped case-insensitively by every walk and archive intake, and counted in the intake/repair summary.
2. **Destination**: new folder or an existing library (existing becomes a
   dedup `--reference`; it never loses a file). Same disk as the work area?
3. **State folder + work area** (default `STATE/work/`) and work mode in plain words: mover (default, `--work-mode move`/`in-place`: the given folders are changed, no extra space) or copiar (`--work-mode copy`: verified copies into WORK, sources stay read-only). Zip/tgz sources require `--work-mode copy` (init refuses them in move/in-place mode, exit 2); in copy mode archives are extracted one at a time and you may delete each archive the dry-run/apply tells you to.
4. **Time zone** for UTC sources (ask; default the local zone).
5. **Extra reference folders** (curated libraries that must never lose a file).
6. **Backup**: is there another copy of the sources? (Asked once.)
7. **Stages**: all (default) or which to skip (organize cannot be skipped;
   convert skips `_revisar/` until dates are resolved). Optional declutter is OFF by default: ask once; enable with `--with-declutter` (runs after sensitive, before convert); it may be skipped per run with `skip --reason`.
8. **Init, then combined doctor**: `consolidate.py init ...` with those answers;
   `consolidate.py doctor --state STATE` - one merged report plus install plan,
   ask once before any `--install --yes`.
9. Then per stage, in order:

```bash
consolidate.py init --state STATE --source PATH[=LABEL] ... --dest DEST [--tz TZ] \
  [--work DIR] [--work-mode copy|in-place|move] [--max-new-bytes SIZE] \
  [--reference DIR ...] [--min-age MIN] [--takeout-trash exclude|include] [--skip STAGE ...] [--with-declutter] [--skills-dir DIR ...]
consolidate.py doctor --state STATE [--json] [--install --yes [--all]]   # merge sibling doctors, ask once
consolidate.py status --state STATE            # stages, next action
consolidate.py next --state STATE
consolidate.py scan --state STATE STAGE [stage options] [--quiet]
# show the sibling report (report.html / review.csv); ask the stage questions
consolidate.py dry-run --state STATE STAGE [stage options] [--quiet]  # prints CONFIRM TOKEN (recomputed from the live plan/diagnose + dry-run at apply; a hand edit refuses, exit 6)
# pre-apply forecast from the sibling plan.json (disk forecast):
python3 -I scripts/space_plan.py plans/NN-stage/plan.json [--mode copy|move] [--disposition rename|move|quarantine --dest DEST] [--quarantine DIR] [--backup-dir DIR] [--output replace|beside]
# -> per-volume need vs free (+1 GiB margin); exit 0 fits, 7 short, 2 usage; counts only
# ASK "Apply now?" - only an explicit yes counts
consolidate.py apply --state STATE STAGE --confirm TOKEN [--quiet]
# intake only: consolidate.py apply --state STATE intake --confirm TOKEN [--jobs N] [--quiet]
# convert only: dry-run/apply convert --max-new-bytes SIZE (explicit batch, own token); --accept-growth, --skip-growth-risk, --hwaccel, --gpu-jobs, --hybrid-route and --jobs are forwarded to media-convert
# sensitive scan only: --gpu-provider and --hwaccel are forwarded to media-sensitive's scan (apply.py decodes nothing)
# (archive intake: repeat apply with the same token for the next archive)
# (--jobs: intake list/copy N threads, default 1; convert scan probes N files, default CPU count capped at 8, dry-run/apply convert converts N items; outputs byte-identical for any N)
consolidate.py report --state STATE            # final counts, journals, cleanup hints
```

Before asking the apply question for dedup, print the full social-stamp `confirmed` file list from the dry-run verbatim, one path per line with its folder prefix (e.g. `Importadas/clip_a.mp4`), in the reply itself — even when the dry-run output was pasted by the user and you still plan your own dry-run. Never abbreviate or summarize the list (no "clip_a through clip_d", no count alone) and never replace it with the token: every one of the N full paths must appear, one path per line, in THIS reply before the yes question (or read it from `plans/02-dedup/dryrun.txt` if stdout was truncated) and, when exact/social deletion is chosen, the full permanent-deletion list and warning; a yes given before the user saw which files would change is not a yes. Pass `--dedup-exact-action delete|quarantine|skip` and `--social-action delete|quarantine|skip` on the dedup dry-run (defaults without an explicit answer: exact quarantines, stamps skip); deletion needs the user's explicit choice. When the user reviewed `social_review.csv` (or a labels.csv with `path,label`) and approved rows, pass `--social-labels FILE` on `dry-run dedup`: only `approve` rows move (reviewed `likely` rows included), action is forced to quarantine (delete refused), and the labels file is bound to the token; list those approved rows before the yes question too. Rows already handled by dedup appear as `[already handled by dedup]` (not refused) with an overlap count; if the dry-run prints `WARNING: N duplicate group(s) would leave no copy in the library`, show that warning before the yes.

Stage questions: intake - copy into the work area? repair - N broken files + M informational (benign decoder noise; repair-list.csv only, findings show 1-3 decoder lines; valid INCOMPATIBLE_CODEC files go to transcode-list.csv for convert): repair now in batch (media-repair repair_batch plan -> dry-run -> apply: creates `*_fixed.*` beside originals, keeps only verified OK, lists unrepairable/manual rows with reason; replacement is a separate opt-in, backups under `STATE/repair-backups/<rel>`, outside every root; report shows fixed/failed/manual counts) or continue as-is? dedup - walk a sample of groups in `report.html`; keepers OK? any folder as reference? Quote the ACTIONABLE related count from the dedup summary/dry-run (`related actionable ...`, excluding bursts/retakes) and the series count - never the raw related pair count; related pairs are review-only and never move (the owner may re-scan with `--related-detail series` to collapse series rows in `report.csv`). Also ask about metadata: the plan lists `metadata hints` (date/GPS/people/description the keeper lacks) and a separate `date conflicts` list; offer `--merge-metadata` on `dry-run dedup` to union people/GPS/description and the earliest plausible date into `<keeper>.xmp` (opt-in, journaled, byte-identical undo). If the user wants another member kept for a group, pass `--keeper-overrides FILE` (or `--keeper-override OLD=NEW`) on `dry-run dedup` - the override file is bound to the confirm token (editing it after the dry-run refuses the old token) and `plan.json` is never hand-edited. On a large library mention `--no-thumbs` at scan time to skip report thumbnails (phase 8).
social-stamp (dedup sub-step) - after showing the full dry-run list of the N `confirmed` stamps and `social_review.csv`: delete them permanently (default answer, cannot be undone), quarantine to `_social_stamp/` with undo, or skip; M `likely` only ever listed (never moved or deleted by the pipeline unless the user approved rows in `--social-labels` labels.csv, which quarantines only; `--no-social` opts out)? organize - if scan/dry-run printed `WARNING: organize skipped N file(s) as still changing` (min-age), show that count and the `wait until` time and say those files are NOT in the plan: ask whether to wait/re-scan or continue without them; then review list -> `recover_dates.py` (sibling skill media-organize) -> approve dates (overrides) -> re-scan -> apply? convert - show the dry-run growth forecast/risk before apply (per-source-codec output estimate in GiB with range and expected >2x growth-guard rejections) and ask: accept the recorded defaults (replace, AAC, keep interlaced, warn on low quality), accept growth (`--accept-growth`), skip the items that would grow (`--skip-growth-risk`), or skip the convert stage (`skip --reason`)? If a usable GPU exists, offer `--hwaccel hybrid` (CPU `--jobs` + GPU `--gpu-jobs` pools from one queue; `--hybrid-route large` sends >=1080p/100 MiB to GPU) and state the trade-off: GPU items encode faster but can be larger (NVENC median 2.4x vs CPU ~2.0x) and quality mapping stays PROVISIONAL; without a usable GPU it runs CPU-only. scan runs --jobs N (default CPU count capped at 8, 1 = serial) - for a large library say the worker count and ETA from the scan.
sensitive - model download consent (AGPL disclosed), disposition (rename pre-selected), tiers.
declutter (optional, after sensitive and before convert) - review `review.csv` labels keep/junk with `review_ui.py` (sibling skill media-declutter); dry-run/apply with `--declutter-labels FILE` (quarantine to `_declutter/` default; delete is an explicit choice with the full list + token, never preselected; skip allowed).
10. **Final report**: counts per stage (dedup includes the social-stamp sub-step counts; repair shows fixed/failed/manual counts, also in `--shareable`; optional declutter counts when enabled), where journals are, what can be undone, `space_used` (bytes/files for `_duplicados/`, convert backup, working area and how to free each with the explicit `release` commands), what the user may delete by hand later (`WORK`, `_social_stamp`, `STATE/repair-backups`, `DEST/_declutter` when declutter ran), and which files were permanently deleted at the user's request (if any; otherwise say nothing was deleted).

## Reference

```bash
consolidate.py skip --state STATE STAGE --reason TEXT   # organize cannot be skipped
consolidate.py accept --state STATE STAGE   # after apply exit 3: record decision to continue
consolidate.py rescan --state STATE STAGE [stage options] [--quiet]
consolidate.py undo --state STATE --to STAGE [--dry-run] [--confirm TOKEN] [--quiet]
# bare `undo --to STAGE` dry-runs (default); only `--confirm` mutates; undo order is convert -> declutter (optional) -> sensitive -> organize -> dedup -> repair; sensitive undo refused while convert is applied; repair is undone last (removes only its `*_fixed.*` outputs).
consolidate.py release --state STATE --what convert-backup|duplicates [--include-warned] [--dry-run] [--confirm TOKEN]
# explicit release (dry-run/token, SHA-checked, never automatic) through the convert/dedup
# releases; dedup keeper follows organize/convert journals; released items stay and undo skips them.
# The token binds the sibling journal SHA-256s: a journal changed or deleted
# since the dry-run is refused (exit 6) before any change. A 0-item convert
# apply writes no journal (nothing to revert); legacy pending_undo records
# without journal SHAs cannot confirm (re-run the dry-run).
# Repair-first: rescan dedup/organize/sensitive/convert with
# --exclude-list <absolute path from the report> to hold broken files out
# (explicit; the report prints the count + hint). One --state-file is
# namespaced per stage (<stem>-<stage><ext>).
consolidate.py report --state STATE [--shareable]
consolidate.py status --state STATE [--json] [--shareable]  # shareable: counts only
python3 -I scripts/space_plan.py PLAN_JSON [...]  # disk forecast, exit 0/7/2
bash scripts/check_prereqs.sh --json   # this skill needs python3 only
```

`--quiet` silences stderr progress (children inherit `MEDIA_QUIET`); tokens and
dry-run text are unaffected. Exit codes: 0 ok, 1 sibling failed, 2 usage, 3 sibling partial refusal,
4 missing/incompatible sibling, 5 stale, 6 token mismatch / missing approval,
7 not enough space, 8 locked, 130 interrupted (Ctrl+C: journals flushed,
re-run the same command to resume). The plugin-layout discovery (Claude Code
marketplace cache, verified: one folder per plugin, each versioned,
newest first) - `--skills-dir` is the documented fallback when no sibling
is found.

## Exit codes

Every CLI in this skill exits with one of these codes. The set is validated
by the repo consistency check against the code, so a stale code set is caught (meanings stay prose).
The disk forecast only uses 0, 7 and 2.

| Code | Meaning | Read next |
|---|---|---|
| 0 | ok | the status JSON and the per-stage plan files |
| 1 | sibling failed | the stage stderr tail plus its dry-run log, then re-run that stage |
| 2 | usage error (bad flags, paths or state) | the command help text |
| 3 | sibling partial refusal (some groups refused) | the sibling summary.txt: some groups refused, nothing of them moved |
| 4 | missing or incompatible sibling skill | the combined doctor JSON report |
| 5 | stale (inputs or plan changed since the recorded step) | re-run scan for that stage |
| 6 | token mismatch or missing approval (the plan changed after the dry run) | re-run dry-run and confirm the fresh token |
| 7 | not enough space (needs free bytes plus a 1 GiB margin) | the space forecast output |
| 8 | locked (another run holds the state lock) | wait for the other run, then retry |
| 130 | interrupted (journals flushed; re-run the same command to resume) | re-run the same command |

Decide the next step from the machine-readable files, never from the raw
library: the status JSON, the combined doctor JSON report, each stage
`plan.json` with its `summary.txt`, the repair `repair-list.csv` / `transcode-list.csv`, the
`dryrun.txt` logs and the final shareable report. Shareable outputs carry
counts only, never file names.
