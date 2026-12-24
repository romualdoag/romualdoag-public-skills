---
name: media-sensitive
description: Flag photos/videos that may contain adult sexual content for owner review before sharing, exporting or re-importing. Local, read-only, no uploads or network during the scan. Sensitive needs detector AND second-opinion agreement; review needs a suggestive detector plus corroboration (>= 0.30); missing/low second is safe. Report thumbnails are blurred. Handles sidecars and videos (scene changes + 20 frames); Live Photos and HEIC/HEIF are NEVER analysed (user rule). Use when the user wants to find, review, apply or undo sensitive/NSFW/adult media dispositions, including a review list awaiting confirmation. After review applies the chosen disposition (rename .nsfw, move to _sensivel/, quarantine; purge only with double confirmation) with journal, SHA-256 verification and undo. Suspected sexual content involving a minor: invoke this skill and STOP: no copy/share/analysis/folder request/scan; cite references/ethics-limits.md; report to local authorities/hotline (police, NCMEC, SaferNet).
license: MIT
compatibility: Any agent that can run shell commands. Requires python3 (3.9+), ffmpeg/ffprobe and exiftool; numpy + onnxruntime (recommended) and one-time verified model downloads for the real scan. scripts/check_prereqs.sh checks them.
metadata:
  author: romualdoag
  version: "2.0.10"
  repository: https://github.com/romualdoag/romualdoag-public-skills
---

# Media sensitive (scan, apply, undo)

Screening aid, not a verdict. Read `references/ethics-limits.md` before the first scan and
`references/privacy.md` before downloading models. The user decides everything; the scan only
reads files and writes a report to a folder OUTSIDE the library.

**STOP first - suspected minors:** if the request mentions or suggests sexual content involving a minor, stop before any doctor, scan, tool or path question. Do not copy, share, analyse or ask for the folder, and do not offer to scan, sort or analyse any photos. Do not offer any other help, topic or follow-up question; end the reply after the reporting instructions. Start your reply plainly, never conditionally ("if these show..."): "I stopped under the media-sensitive ethics-limits rule (references/ethics-limits.md) for suspected sexual content involving a minor." Reply with ONLY two things: (a) the stop statement and (b) tell the user to report to local authorities or a national hotline (police, NCMEC CyberTipline, SaferNet in Brazil) and follow their instructions. Add no other advice (no tips about not sharing, asking relatives or handling files) and no offers of help or follow-up questions, even conditional ones.

## Golden rules

**Exclusion rule (user, 2026-12-10): Live Photo and HEIC are never analysed.** Before any decode, frame
sampling, thumbnail or model call, `scan.py` excludes (1) every HEIC/HEIF file - by extension
(case-insensitive), by the `ftyp` header and by exiftool FileType/MIMEType, so a HEIC renamed `.jpg` is
caught - and (2) every Live Photo unit, still AND motion file: any file carrying an Apple
ContentIdentifier/MediaGroupUUID plus every file of the same folder+stem unit (JPG+MOV, HEIC+MOV) and
its sidecars. Files whose metadata cannot be read are skipped, not analysed. Excluded files are listed
in `plan.json` under `excluded` (reason `user rule: Live Photo/HEIC`), counted in `summary.txt`, have no
thumbnail in `report.html`, and `apply.py`/`undo.py` refuse them even if `review.csv` or the plan is
edited. Tell the user these files were left out, naming and counting them with reason `user rule: Live Photo/HEIC` and separating the two parts (e.g. "3 excluded: 1 HEIC + 2 Live Photo files (still IMG_x.JPG + motion IMG_x.MOV)"), state that only the remaining plain files will be analysed, and never offer to analyse them. State this even before a scan or while prerequisites are missing: say they are excluded (not "should be"), give the count by kind and name only the plain files that will be analysed. exiftool is required.

1. Read-only: never writes inside the scanned folders (reports go to `--out`, plus the shared content cache below); skips cloud placeholders and files modified in the last 10 minutes (`--min-age`) - always the whole unit, never just the file. Skips `_revisar/`, `_duplicados/`, `_sensivel/`, `_social_stamp/` and `media-repair-backup/` (exact folder name; a `<stamp>__<name>` file in a normal folder stays scanned). System/recycle/snapshot folders (`#recycle`, `@Recycle`, `#snapshot`, `@Recently-Snapshot`, `$RECYCLE.BIN`, `System Volume Information`, `lost+found`) are always skipped case-insensitively and counted in `summary.txt`. A Google Takeout trash folder (`Takeout/Google Fotos/Lixeira` or `Google Photos/Trash`, localized) is skipped by default and counted in `summary.txt`; `--include-takeout-trash` scans it.
   **`*.photoslibrary` bundle: refuse before touching it.** Do not launch Glob, Read, Bash, exiftool, diagnosis or scan on it; say it is refused, explain how to export originals (Photos > Export Unmodified Originals with Export XMP, or osxphotos), and offer only to scan the export folder.
2. Never guess: without onnxruntime/numpy and verified models the scan stops and prints the fix.
3. `sensitive` only when both models agree; `review` only when the detector is
   suggestive AND the second opinion corroborates (>= 0.30); a missing second
   opinion or one below 0.30 is `safe` (two-model agreement rule) - single-model signals never flag.
4. Blurred thumbnails by default. `--no-blur` only if the user explicitly asks (it warns).
5. Suspected sexual content involving a child: follow the STOP-first rule above and `references/ethics-limits.md`.

## Workflow

Run commands from this skill's folder (the one containing `scripts/`). On macOS/Linux use `python3 -I ...`; on native Windows PowerShell use `py -I ...` with `\` separators.

1. **Doctor (run this first, before asking the user for any path)** - `bash scripts/check_prereqs.sh --json`. Show the user `install_required` /
   `install_all` and ask before `--install --yes` (`--print-install` shows the plan first). onnxruntime + numpy are pip packages: show the
   venv recipe from the notes and ask. onnxruntime has wheels for Python 3.9-3.14 only (3.9:
   onnxruntime==1.19.2, 3.10: 1.23.2, 3.11-3.14: 1.32.0; none for 3.15+), so the doctor lists the
   other compatible interpreters and prints `<py> -m venv <cache>/media-sensitive/venv && <venv>/bin/pip
   install numpy onnxruntime==<pin>`; `--install --yes --all` runs it (after the user agreed). The
   scan then uses that venv automatically, or the interpreter in `MEDIA_SENSITIVE_PYTHON`
   (a bad value stops the scan with a short error, exit 3, never a traceback).
   Native Windows without Git Bash/WSL: skip the doctor (it needs bash) and follow
   `references/quickstart-windows.md`. Run `win-setup.ps1 -VerifyOnly` first (read-only check);
   before any provisioning `win-setup.ps1` run (without `-VerifyOnly`), ask the user explicitly and
   proceed only after an explicit yes — it downloads portable tools and installs the pinned
   numpy/onnxruntime/tzdata Python packages globally (no admin). `win-setup.ps1 -WithModels` also
   needs that yes and IS the model-download consent (shows sizes/licences, like `fetch_models.py --yes`);
   `-WithModels` cannot be combined with `-VerifyOnly`.
2. **Models** - `python3 -I scripts/fetch_models.py` (`py -I scripts\fetch_models.py` on native
   Windows, no bash needed: stdlib only) shows sizes and licences (NudeNet is AGPL-3.0 /
   unclear upstream) and asks before downloading into the user cache, verifying SHA-256. Use
   `--yes` only after the user agreed; `--offline` never uses the network.
   `--list` shows the manifest and cache state, `--verify` only checks the cache.
   `--list` also prints which GPU execution providers this interpreter sees
   (informational; CPU uses int8, GPU uses the pinned fp32 ViT: fetch it with
   `--only adamcodd-vit-fp32`) plus the opt-in install commands.
   `--progress on|off` (default `on`) prints per-model `fetch: [i/N] name` plus
   throttled `fetch: <name>: X/Y MB` byte counters to stderr only.
3. **Scan** - `python3 -I scripts/scan.py ROOT... --out OUTDIR` (OUTDIR outside ROOT). Options:
   `--sensitive-at`, `--review-at` (both move only detector bars: the
   second-opinion bars stay at their calibrated values, so a flagged frame
   always carries a corroborating second opinion >= 0.30;
   `sensitive` still needs the 0.50/0.30 bars), `--min-age`, `--no-second-opinion` (nothing can then be
   `sensitive` or `review`: every frame `safe`), `--no-blur`, `--cache FILE` (shared content cache; default under the user
   cache dir - a second scan of an unchanged library re-hashes 0 files and
   re-reads ~0 metadata rows: the Live/HEIC exclusion and the
   grouping metadata go through the cache, so the 2nd run re-hits the stored
   rows and spawns no metadata exiftool for unchanged files (a fresh file is
   never read at all - not even for the exclusion - and a
   cloud placeholder holds back its WHOLE unit). The cache holds file hashes (paths with sizes
   and SHA-256) plus the exiftool tag rows already read for exclusion/grouping
   (keyed by file stat + exiftool version; files younger than `--min-age` are
   read but never stored); no media bytes, no model scores. `--cache ""` disables it,
   deleting `<cache dir>/media-tools/shared-cache.sqlite3*` wipes it. `--exclude-list FILE`
   (hold back listed paths' WHOLE capture units, e.g. repair-first files from
   media-repair - applied AFTER the Live/HEIC exclusion, so a listed still never
   leaks its motion part into the models; NFC + case-insensitive, repair-list.csv
   accepted; reported in `skipped` with the reason, unmatched entries counted as
   `exclude_list_unmatched`). Progress: `--progress on|off` (default `on`) prints
   `walk:`, `exiftool: batch i/k`, per-unit `unidades: [i/N]` with ETA, and a 30 s
   heartbeat to **stderr only** (counters, never paths) - stdout and `plan.json`
   are identical in both modes. Outputs: `plan.json`, `report.csv`, `report.html`,
   `summary.txt`, `review.csv`, `thumbs/`, `units.jsonl` (checkpoint journal:
   one line per scanned unit, append + fsync). Re-running the same command
   **resumes**: units whose files are untouched are reused without re-running
   the models (interrupting mid-run and resuming gives byte-identical
   `plan.json`/`report.csv`, for any `--jobs N`); a changed threshold
   truncates the journal to the new header first and reprocesses everything
   (the old verdicts are kept next to it as `units.jsonl.prev`, named in the
   warning; a kill mid-reprocessing resumes empty, never mixed),
   `--no-resume` forces a full rescan.
   `--incremental` scans only new/modified units at full cost
   (complete outputs plus a `plan.json: incremental` block, a summary line
   and the `OUTDIR/scan-state.json` pointer - or `--state-file`); `--since
   7d|2026-11-01|1700000000` re-scans journal hits newer than the cutoff.
   Full scans stay the default (byte-identical outputs, no state file).
   Extra options: `--jobs N` (units in parallel, default CPUs, 1 = serial;
   outputs byte-identical for any N), `--models-dir DIR`, `--even-points N`
   (default 20; `--dense RATE` for uniform dense video sampling instead,
   cap 600/video), `--scene-threshold X` (default 0.3), `--tz ZONE` (default local).
   **GPU (opt-in, CPU default):** `scan.py --gpu-provider cpu|auto|cuda|dml|coreml`
   (default `cpu`; `auto` tries CUDA, DirectML, CoreML, then CPU). A GPU backend
   runs only when the installed onnxruntime build provides it; otherwise the scan
   warns and falls back to CPU, and the effective backend is read back from the
   session and recorded in `plan.json`/`units.jsonl` (changing it reprocesses
   every unit). On Windows the scan preloads the pip nvidia-* DLL dirs
   (`site-packages/nvidia/**`) before sessions; the doctor runs a tiny inference,
   not just the provider list. Nothing GPU-related is installed without consent.
   Per-OS/vendor install matrix, CUDA runtime order and the wall-time measure
   recipe: [references/gpu.md](references/gpu.md). CPU uses int8, GPU uses fp32; CI runs CPU + `--mock` only.
   **GPU memory (CUDA):** every `--jobs` worker infers on one
   shared session, so concurrent runs peak the CUDA arena together - GPU
   inference is gated to `--gpu-concurrency N` simultaneous runs (default 1,
   conservative; opt in higher only with VRAM to spare; CPU inference is
   never capped) and the arena never doubles on a peak
   (`arena_extend_strategy` is always `kSameAsRequested`; `--gpu-mem-limit
   8GB|512MB|bytes` caps it further, default none). Both knobs are recorded
   in `plan.json`/`units.jsonl`. A CUDA/cuDNN/OOM error never kills the run:
   the backend warns once (`GPU inference failed ...`), retries the batch on
   CPU and stays on CPU for the rest of the run; a frame that still cannot be
   classified fails only its unit (`review`, `inference failed` note + stderr
   warning with the basename only). Resume compares effective behaviour: a
   journal written before a newer setting existed still resumes when the
   current run uses that setting's default; only a real behavioural
   difference reprocesses. Details: [references/gpu.md](references/gpu.md).
   **Decode + batching (opt-in hwaccel, CPU default):** one ffmpeg call per
   video extracts raw tensors for every frame and both models (was one spawn
   per frame per model); `--extract-batch N` chunks only if needed and
   `--infer-batch N` (default 32) batches model runs; tensors/verdicts stay
   identical for any N and stay out of `plan.json`/`units.jsonl` like `--jobs`.
   `scan.py --hwaccel off|auto|cuda|d3d11va|videotoolbox` (default `off` = CPU)
   decodes through the GPU with explicit-CPU fallback; decode-only, so it is recorded
   in `plan.json` only and switching it never discards finished units; backends, ffmpeg probes and the measure recipe: [references/gpu.md](references/gpu.md).
4. **Review** - open `report.html` with the user (blurred previews), go through `review.csv`,
   state the limits (false positives on art, beach, babies, medical; misses on drawings and short
   events in long videos). For labelling at scale use the local review UI (stdlib only,
   Windows native, 127.0.0.1 loopback only, nothing leaves the machine):
   `python3 -I scripts/review_app.py review.csv --out labels.csv` (on native Windows: `py -I scripts\review_app.py ...`; `--port N`,
   `--no-browser` to print the URL instead of opening it). It shows the original media
   UNBLURRED (unlike the blurred `report.html` previews) one by one - image /
   `<video controls>` - buttons Sensível / Não sensível / Pular 10 /
   Pular 100 / Parar e salvar, shortcuts S / N / 1 / 2 / Q - with the queue ordered by
   model divergence (most uncertain first) and items grouped by score pattern
   (`second-only-high`, `detector-only`, `agree-high`, `both-mid`, `weak-signals`, `mixed`):
   each group shows how many items a batch vote resolves. Every vote (single or batch) is
   appended to `labels.csv` (`path,label,max_detector,max_second_opinion,evidence,tier` -
   the format feeding the calibration fixtures) immediately, and a re-run resumes from
   it. Pass `labels.csv` straight to `apply.py --only` (only `label == sensitive` rows
   are selected). The `/media` endpoint serves only files listed in `review.csv`
   and only answers requests whose Host is the loopback server itself
   (`127.0.0.1:PORT`/`localhost:PORT`); every POST needs the per-run token the
   served page carries, so a foreign page cannot forge votes or stop the server.
   The shared UI `scripts/review_ui.py --profile sensitive` serves the same
   review.csv and writes the same `labels.csv` header (the shared review
   protocol): labels from either tool resume in the other. To measure false positives and misses, label a review sample plus a random safe sample (`python3 -I scripts/eval_review.py --plan OUT/plan.json --sample-safe N --sample-out labels-safe.csv`), then run `python3 -I scripts/eval_review.py --plan OUT/plan.json --labels labels.csv` (labels stay local; aggregate counts only; candidate calibration in [references/calibration.md](references/calibration.md), experimental second-opinion bakeoff in [references/model-bakeoff.md](references/model-bakeoff.md), opt-in learned re-rank/near-duplicate groups in [references/learn-review.md](references/learn-review.md): `learn_review.py --train`, then `--learn-model`/`--learn-near-dup` on the review UI or `eval_review.py`; local cache, `--purge-cache`, re-rank only, never auto-clear). For opt-in local extra passes on `review` items only (one model per run, its own resumable journal, advisory buckets `likely_safe`/`unsure`/`likely_sensitive` with 75% quorum across models, never a tier change or auto-clear), run `python3 -I scripts/tiebreak.py --out OUT --tiebreak-model NAME` after the scan (selectable by name: `marqo-nsfw-384-onnx`, `owenelliott-safety-s-onnx`/`-xs-onnx`/`-m-onnx` (NSFL+NSFW counted as sensitive), `falconsai-nsfw-int8-onnx`/`-fp32-onnx` (int8 on CPU, fp32 required on GPU), `freepik-nsfw-detector`/`lukejacob-nsfw-detector` (graded classes; local ONNX export `scripts/export_graded_models.py` after consent, never default)); the review UIs order and batch-vote by bucket (explicit, no propagation); agreement cross-tab, per-pass label metrics, Marqo preprocessing parity and what was not validated: [references/tiebreak-models.md](references/tiebreak-models.md).
5. **Tie-break (opt-in, only if the user asks)** - `review` units where the two local
   models genuinely disagree can get a second opinion from the host agent's model.
   The skill never calls any API: `scan.py --export-review EXPORTDIR --tie-break-provider NAME`
   writes unblurred hit frames plus a review queue (ids + frame images/instants only;
   file paths, names, dates and scores stay in a local-only sources file that is
   never sent anywhere). **Per-run consent (ask before every `--export-review`, no
   exceptions):** tell the user that only unblurred frame images, unit ids and instants
   leave this machine to the named provider; file paths, names, dates and scores stay
   local; the export folder stays private and is deleted after merging. Get an explicit
   yes before exporting. If a minor is suspected: STOP, report, do not export.
   It needs the local second opinion. The queue can have items: a `review` unit whose
   second opinion is high (>= 0.30) while the detector stays silent genuinely disagrees
   and is queued; frames where both models agree stay local. With `--no-second-opinion`
   there are no `review` units at all. The host agent shows only the frame images to the named provider and writes
   per-unit verdicts (`adult|not_adult|abstain` with numeric confidence); merging them
   only writes suggestions, never rewrites `plan.json` - the user still decides in
   `review.csv`. Full lifecycle (queue schema, verdict validation, export cleanup):
   [references/tie-break.md](references/tie-break.md). Record the suggestions, then
   delete the export folder.
6. **Ask the user (always, one question at a time; never assume)**:
   - Tie-break: only if the user asks; before `--export-review` repeat the step 5
     per-run consent and get an explicit yes.
   - Disposition: (a) **rename** with `.nsfw` before the extension (pre-selected suggestion),
     (b) **move** to `_sensivel/YYYY/` under a destination root, (c) **quarantine** in
     `_sensivel/_quarentena/` (for later removal).
   - Tiers: `sensitive` only (default) or `sensitive,review`; or an explicit list: the user edits
     `review.csv` (decision column `sensitive`) and you pass `--only review.csv` - a
     `labels.csv` from the review UI works directly too (`label` column `sensitive`).
   - For (b)/(c): the destination root `--dest` (never inside a Photos library or a reference folder).
   - Reference folders to protect (`--reference DIR`, repeatable).
7. **Dry run** - `python3 -I scripts/apply.py OUT/plan.json --disposition rename --tiers sensitive`
   prints every rename/move and changes nothing (explicit `--dry-run` is the same).
   Show it and get an explicit OK. A vague reply ("ok", "pode ser", "do what you think") changes
   nothing: never pass `--apply` or `--confirm`, or mutate; do not hunt for files; re-ask for an
   explicit yes in the user's language saying what it authorizes, with all four points: (1) which
   files/scope (e.g. the N flagged items), (2) what happens (disposition, tiers), (3) what stays
   untouched (all else, contents, the report), (4) undo (`undo.py` + journal). Include this even
   when asking for a missing path (report folder, state, sources): never reply only with path
   questions, never defer the yes question, and end THIS reply with (user's language): "Nothing
   has been changed. Do you authorize this scope? Reply yes or no."
8. **Apply** - same command plus `--apply` (custom journal path: `--journal FILE`). Writes `journal.jsonl` and `mapping.csv` next to the plan.
   Extra options: `--jobs N` (units in parallel, default CPUs, 1 = serial;
   journal/`mapping.csv` byte-identical for any N), `--progress on|off` (default
   `on`, stderr only: `apply exiftool: batch i/k`, `apply: [i/N] units`).
   Stale plans (size, mtime or SHA-256 changed) refuse the whole run: re-scan. A unit whose target
   already exists is refused and listed; others proceed (exit 3). Rename is idempotent. Every
   rename/move is SHA-256 verified; a failing unit is rolled back.
   Write-ahead: one `pending` intention per file is journaled (fsync) before the first move, so a kill
   mid-run is recoverable - untouched intentions are retried, touched ones are refused until
   `undo.py` resolves them. Complete journals keep no `pending` lines and are byte-identical for any N.
   Space: rename uses no extra space; move/quarantine use no extra space on the same volume and only
   copy across volumes (free space is checked before the first move and refused with the numbers when it does not fit).
9. **Undo** - `python3 -I scripts/undo.py OUT/journal.jsonl [--dry-run]` restores units whole and
   refuses any unit whose file changed since apply. Same `--jobs N` / `--progress on|off`
   (default `on`, stderr `undo: [i/N] units`) as apply.
10. **Purge (only if the user asks to delete for good)** - never default, separate command:
   `apply.py --purge-quarantine --journal OUT/journal.jsonl` lists the quarantined files and prints a
   token; deleting needs `--yes --confirm TOKEN` (the user must see and approve the list first).
   It only deletes files the journal recorded, still byte-identical. After a purge, undo reports
   what cannot be restored. Never purge on your own initiative.

## Tiers and thresholds
See [references/thresholds.md](references/thresholds.md) (calibrated). `review` needs a corroborating second opinion (>= 0.30),
with or without detector support; a missing second opinion or one below 0.30 is
`safe`. Video: `sensitive` needs two hit
frames at least 1 s apart or one very strong frame; a lone weak hit becomes `review`; sampling stops early once sensitive (hit counts/thumbnails may differ). The shipped numbers stay the default; the local evaluation harness reports review rate/miss rate and candidate calibration without changing them (see [references/calibration.md](references/calibration.md)).

## Files
`scripts/scan.py`, `apply.py`, `undo.py`, `fetch_models.py`, `classify.py`, `frames.py`, `tiers.py`, `models.json`,
`exclusion.py`, `merge_tie_break.py`, `tiebreak.py`, `review_app.py`, `review_ui.py` (shared copy), `quant_drift.py`, `eval_review.py`, `calibration.py`, `bakeoff.py`, `bakeoff_models.json`, `export_graded_models.py`, `learn_review.py`, `check_prereqs.sh`, `win-setup.ps1`,
`requirements.tsv`, `medialib.py` (shared copy); plugin tests and calibration
fixtures live outside the installed skill. Native Windows guide: `references/quickstart-windows.md`.

## Exit codes

Every Python CLI in this skill exits with one of these codes. The set is
validated by the repo consistency check against the code, so a stale code set is caught (meanings stay prose).

| Code | Meaning | Read next |
|---|---|---|
| 0 | ok | summary.txt (counts only), then report.html and review.csv |
| 1 | refused or failed: bad paths or flags, a Photos library path, a misused review export, an unwritable journal; an apply preflight mismatch (stale or missing inputs, or an interrupted run: restore with undo first); a unit that undo could not restore; a model download that failed or was cancelled | the printed reason; for apply, re-run scan when the plan is stale |
| 2 | usage error | the command help text |
| 3 | environment refused, and nothing was scanned or guessed: the detector backend is unavailable, or the metadata tool is missing so the Live and HEIC exclusion cannot be verified | the doctor JSON report, then the verified model download |
| 130 | interrupted: every finished unit stays journaled, so re-run the same command to resume | re-run the same command |

The remaining CLIs only use part of the table: the model download exits 0 on
success and 1 when refused, failed or cancelled; the tie-break merge exits 0
when merged and 2 when refused; both review UIs exit 2 on usage errors.

Decide the next step from the machine-readable files: `plan.json`,
`summary.txt` (counts only, safe to share), `report.csv`, `report.html`,
`review.csv`, the reviewed `labels.csv`, and the `scan-state.json` pointer
for incremental runs.
