---
name: media-sensitive
description: Flag photos and videos that may contain adult sexual content so the owner can review them before sharing, exporting or re-importing a library. Local and read-only - no uploads, no network during the scan. A nudity detector plus a second-opinion classifier must AGREE before a file is called sensitive; review needs a suggestive detector AND a corroborating second opinion (>= 0.30), so a missing/low second opinion is safe (S-TIE2 #177). Report thumbnails are blurred. Handles sidecars and videos (scene changes plus 20 evenly spaced frames); Live Photos and HEIC/HEIF files are NEVER analysed (user rule). Use when the user wants to find, review or separate sensitive/NSFW/adult media in a personal library. After review it applies the disposition the user chooses (rename with .nsfw marker, move to _sensivel/, or quarantine; permanent purge only with double confirmation) with journal, SHA-256 verification and undo.
license: MIT
compatibility: Any agent that can run shell commands. Requires python3 (3.9+), ffmpeg/ffprobe and exiftool; numpy + onnxruntime (recommended) and one-time verified model downloads for the real scan. scripts/check_prereqs.sh checks them.
metadata:
  author: romualdoag
  version: "0.2.0"
  repository: https://github.com/romualdoag/romualdoag-public-skills
---

# Media sensitive (scan, apply, undo)

Screening aid, not a verdict. Read `references/ethics-limits.md` before the first scan and
`references/privacy.md` before downloading models. The user decides everything; the scan only
reads files and writes a report to a folder OUTSIDE the library.

## Golden rules

**Exclusion rule (user, 2026-12-10): Live Photo and HEIC are never analysed.** Before any decode, frame
sampling, thumbnail or model call, `scan.py` excludes (1) every HEIC/HEIF file - by extension
(case-insensitive), by the `ftyp` header and by exiftool FileType/MIMEType, so a HEIC renamed `.jpg` is
caught - and (2) every Live Photo unit, still AND motion file: any file carrying an Apple
ContentIdentifier/MediaGroupUUID plus every file of the same folder+stem unit (JPG+MOV, HEIC+MOV) and
its sidecars. Files whose metadata cannot be read are skipped, not analysed. Excluded files are listed
in `plan.json` under `excluded` (reason `user rule: Live Photo/HEIC`), counted in `summary.txt`, have no
thumbnail in `report.html`, and `apply.py`/`undo.py` refuse them even if `review.csv` or the plan is
edited. Tell the user these files were left out; never offer to analyse them. exiftool is required.

1. Read-only: never writes inside the scanned folders (reports go to `--out`, plus the
   shared content cache below); refuses `*.photoslibrary`; skips cloud
   placeholders and files modified in the last 10 minutes (`--min-age`) - always the whole
   unit, never just the file.
2. Never guess: without onnxruntime/numpy and verified models the scan stops and prints the fix.
3. `sensitive` only when both models agree; `review` only when the detector is
   suggestive AND the second opinion corroborates (>= 0.30); a missing second
   opinion or one below 0.30 is `safe` (S-TIE2 #177) - single-model signals never flag.
4. Blurred thumbnails by default. `--no-blur` only if the user explicitly asks (it warns).
5. If you ever suspect sexual content involving a child: STOP, do not copy, share or keep
   investigating; follow `references/ethics-limits.md` (report to local authorities).

## Workflow

Run commands from this skill's folder (the one containing `scripts/`). On macOS/Linux use `python3 -I ...`; on native Windows PowerShell use `py -I ...` with `\` separators.

1. **Doctor** - `bash scripts/check_prereqs.sh --json`. Show the user `install_required` /
   `install_all` and ask before `--install --yes` (`--print-install` shows the plan first). onnxruntime + numpy are pip packages: show the
   venv recipe from the notes and ask. onnxruntime has wheels for Python 3.9-3.14 only (3.9:
   onnxruntime==1.19.2, 3.10: 1.23.2, 3.11-3.14: 1.32.0; none for 3.15+), so the doctor lists the
   other compatible interpreters and prints `<py> -m venv <cache>/media-sensitive/venv && <venv>/bin/pip
   install numpy onnxruntime==<pin>`; `--install --yes --all` runs it (after the user agreed). The
   scan then uses that venv automatically, or the interpreter in `MEDIA_SENSITIVE_PYTHON`
   (a bad value stops the scan with a short error, exit 3, never a traceback).
   Native Windows without Git Bash/WSL: skip the doctor (it needs bash) and follow
   `references/quickstart-windows.md` instead — one `win-setup.ps1` run installs the same
   numpy/onnxruntime pins (no admin); `win-setup.ps1 -WithModels` IS the model-download
   consent (shows sizes/licences, like `fetch_models.py --yes`), and
   `win-setup.ps1 -VerifyOnly` is the check (the two flags cannot be combined).
2. **Models** - `python3 -I scripts/fetch_models.py` (`py -I scripts\fetch_models.py` on native
   Windows, no bash needed: stdlib only) shows sizes and licences (NudeNet is AGPL-3.0 /
   unclear upstream) and asks before downloading into the user cache, verifying SHA-256. Use
   `--yes` only after the user agreed; `--offline` never uses the network.
   `--list` shows the manifest and cache state, `--verify` only checks the cache.
   `--list` also prints which GPU execution providers this interpreter sees
   (S-GPU #182, informational: the same hash-pinned weights run on every
   provider) plus the opt-in install commands.
   `--progress on|off` (default `on`) prints per-model `fetch: [i/N] name` plus
   throttled `fetch: <name>: X/Y MB` byte counters to stderr only.
3. **Scan** - `python3 -I scripts/scan.py ROOT... --out OUTDIR` (OUTDIR outside ROOT). Options:
   `--sensitive-at`, `--review-at` (both move only detector bars: the
   second-opinion bars stay at their calibrated values, so a flagged frame
   always carries a corroborating second opinion >= 0.30 - S-TIE2 #177 / S04
   #46; `sensitive` still needs the 0.50/0.30 bars), `--min-age`, `--no-second-opinion` (nothing can then be
   `sensitive` or `review`: every frame `safe` per S-TIE2 #177), `--no-blur`, `--cache FILE` (shared content cache; default under the user
   cache dir - a second scan of an unchanged library re-hashes 0 files and
   re-reads ~0 metadata rows (S-RESUME2 #202: the Live/HEIC exclusion and the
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
   `--incremental` (issue #205) scans only new/modified units at full cost
   (complete outputs plus a `plan.json: incremental` block, a summary line
   and the `OUTDIR/scan-state.json` pointer - or `--state-file`); `--since
   7d|2026-11-01|1700000000` re-scans journal hits newer than the cutoff.
   Full scans stay the default (byte-identical outputs, no state file).
   Extra options: `--jobs N` (units in parallel, default CPUs, 1 = serial;
   outputs byte-identical for any N), `--models-dir DIR`, `--even-points N`
   (default 20; `--dense RATE` for uniform dense video sampling instead,
   cap 600/video), `--scene-threshold X` (default 0.3), `--tz ZONE` (default local).
   **GPU (S-GPU #182, opt-in, CPU default):** `scan.py --gpu-provider NAME`
   selects the onnxruntime ExecutionProvider - `cpu` (default), `auto` (first
   available of CUDA, DirectML, CoreML, else CPU), `cuda` (NVIDIA),
   `dml`/`directml` (Windows DirectX 12), `coreml` (macOS). A GPU backend runs
   only when the installed onnxruntime build provides it; otherwise the scan
   warns on stderr and falls back to CPU. The recorded backend is read back
   from the session, never the request (a silent CPU fallback records CPU
   with a session-level warning; the two sessions disagreeing refuses the run
   instead of a split verdict). Nothing GPU-related is ever
   installed without consent: per-OS/vendor installs are
   Linux+NVIDIA: `pip install onnxruntime-gpu==PIN` into the skill venv
   (PIN = onnxruntime pin for your Python - 3.9: 1.19.2, 3.10: 1.23.2,
   3.11-3.14: 1.32.0 - plus the NVIDIA driver/CUDA runtime);
   Windows: `win-setup.ps1 -Gpu DirectML` (any DirectX 12 GPU) or
   `-Gpu CUDA` (NVIDIA) - passing `-Gpu` IS the consent. For CUDA the setup
   provisions the runtime on its own, in order (S-GPU #200, `-VerifyOnly`
   only reports): (1) the pip CUDA runtime matching onnxruntime-gpu
   1.32/CUDA 13 (`nvidia-cublas` + `nvidia-cudnn-cu13`, no login/admin) with
   the nvidia DLL dirs persisted to the user PATH, then (2) the CUDA
   toolkit via `winget install -e --id Nvidia.CUDA` (missing winget is
   reported with the fix), then (3) the manual CUDA 13 + cuDNN 9 + MSVC
   links; the gate is the DLLs actually loading (`cublasLt64_13.dll` /
   `cudnn64_9.dll` on PATH - the script diagnoses disk-vs-PATH when the EP
   stays missing with Error 126), and the run still fails clearly when no
   interpreter exposes `CUDAExecutionProvider`;
   macOS: no extra package (CoreML ships in the onnxruntime wheel).
   `check_prereqs.sh --json` reports the `gpu-*` rows and the EPs the scan
   interpreter sees; `fetch_models.py --list` shows them too. The provider is
   recorded in `plan.json`/`units.jsonl`, so changing it reprocesses every
   unit. Same weights on every provider. CI runs CPU + `--mock` only.
   To measure the gain on the user's library, run the same scan twice
   (CPU, then `--gpu-provider cuda|dml|coreml`) and compare the wall time.
   **Decode + batching (S-PERF #215, opt-in hwaccel, CPU default):** video
   frames extract in batches (`--extract-batch N`, default 8: N frames per
   ffmpeg invocation instead of 1 spawn/frame) and inference runs batched
   (`--infer-batch N`, default 32: one onnxruntime `session.run` per model
   per batch instead of per frame); frames stay byte-identical and verdicts
   identical for any N, so both stay out of `plan.json`/`units.jsonl` like
   `--jobs`. `scan.py --hwaccel off|auto|cuda|d3d11va|videotoolbox`
   (default `off` = CPU) decodes video through the GPU: `cuda` (NVIDIA,
   Linux + Windows, needs the driver), `d3d11va` (Windows, any DirectX 11
   GPU), `videotoolbox` (macOS, no driver), `auto` (first method for the OS,
   else CPU). A backend runs only when `ffmpeg -hwaccels` lists it; a runtime
   failure warns (`hwaccel_fallback: <backend> ...`) and retries the frames on
   explicit CPU (never re-resolves `auto`); scene detection applies the same
   rule once up front, and later chunks go straight to CPU after the first
   failure (no 2-spawns-per-chunk loop). Nothing is installed, no driver,
   no admin: the stock ffmpeg already reports these methods (Gyan Full on
   Windows); `check_prereqs.sh --json` reports the `hw-decode-*` rows and the
   methods this ffmpeg sees. The backend is recorded in
   `plan.json`/`units.jsonl`, so changing it reprocesses every unit. To
   measure the gain, run the same scan twice on a fixed subset (CPU, then
   `--hwaccel cuda|d3d11va|videotoolbox`) and compare the wall time; inference
   is a small fraction, so expect the CPU to drop and the GPU to rise above
   10% only when decode was the bottleneck.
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
   the format feeding the S04 calibration fixtures) immediately, and a re-run resumes from
   it. Pass `labels.csv` straight to `apply.py --only` (only `label == sensitive` rows
   are selected). The `/media` endpoint serves only files listed in `review.csv`
   and only answers requests whose Host is the loopback server itself
   (`127.0.0.1:PORT`/`localhost:PORT`); every POST needs the per-run token the
   served page carries, so a foreign page cannot forge votes or stop the server.
   The shared UI `scripts/review_ui.py --profile sensitive` serves the same
   review.csv and writes the same `labels.csv` header (the shared protocol,
   #204): labels from either tool resume in the other.
5. **Tie-break (opt-in, only if the user asks)** - `review` units where the two local
   models genuinely disagree can get a second opinion from the host agent's model:
   one model finds the frame suggestive, the other does not (units both models
   find suggestive stay local, even as `review`). The skill
   never calls any API: `scan.py --export-review EXPORTDIR --tie-break-provider NAME`
   (both required and non-blank; EXPORTDIR outside every scanned root, outside
   `--out` and outside any Photos library; no scanned root may sit inside
   EXPORTDIR either) writes size px UNBLURRED hit frames (`--review-size N`,
   default 384, 16..1024; smaller sources are never upscaled, sides stay even)
   + `review_queue.json` (schema 2, consent text, provider, units with ids +
   frame images/instants only) + `review_sources.json` (local-only map of ids
   to file paths, capture dates, reasons and scores: never send this file
   anywhere) + a `.tie-break-export` marker, for disagreeing `review` units
   only. It needs the local second opinion, and since S-TIE2 (#177) no `review`
   unit can disagree (every `review` frame already has both models suggestive),
   so the queue is empty by construction; with `--no-second-opinion` there are
   no `review` units at all (single-model signals are `safe` and stay local).
   Show the user the per-run consent (only frame images, unit ids and
   instants leave this machine; file paths, names, dates and scores stay local;
   provider named, folder private, delete after merge; if a minor is suspected:
   STOP, report, do not export). The host agent shows only `frames/` to the
   named provider and writes `agent_verdicts.json` (`adult|not_adult|abstain`,
   numeric confidence 0..1, model id per unit id). Then
   `python3 -I scripts/merge_tie_break.py EXPORTDIR/review_queue.json agent_verdicts.json [--delete-export]`
   writes `tie_break_suggestions.json` (`suggest_sensitive|suggest_safe|stays_review`;
   `abstain` or a missing verdict keeps `review`, and the file carries the queue
   digest `queue_sha256` instead of any local path) and never rewrites `plan.json`:
   verdicts only suggest, the user still decides in `review.csv`. The queue must
   carry `"tool": "media-sensitive-tie-break"`. Since S-TIE2 (#177) the queue is
   empty by construction: `review` already implies a corroborating second opinion
   (>= 0.30), so no `review` frame can disagree (detector-only frames are `safe`
   now); with `--no-second-opinion` there are no `review` units at all. The
   export/merge lifecycle stays pinned by tests on hand-written queues. Bad verdicts
   (unknown/duplicate/unhashable ids, bad verdict, non-numeric, unrepresentable
   or out-of-range confidence, empty model) are refused with exit 2; a model
   that does not mention the consented provider merges with a warning.
   `--delete-export` needs the marker, refuses a symlinked `frames/`, removes
   only tool-named frames (anything else in `frames/` is preserved) plus the
   queue and sources files, and deletes before recording: a failed cleanup
   refuses with exit 2 and records nothing. Record the suggestions, then delete
   the export folder.
6. **Ask the user (always, one question at a time; never assume)**:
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
   Show it and get an explicit OK.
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
9. **Undo** - `python3 -I scripts/undo.py OUT/journal.jsonl [--dry-run]` restores units whole and
   refuses any unit whose file changed since apply. Same `--jobs N` / `--progress on|off`
   (default `on`, stderr `undo: [i/N] units`) as apply.
10. **Purge (only if the user asks to delete for good)** - never default, separate command:
   `apply.py --purge-quarantine --journal OUT/journal.jsonl` lists the quarantined files and prints a
   token; deleting needs `--yes --confirm TOKEN` (the user must see and approve the list first).
   It only deletes files the journal recorded, still byte-identical. After a purge, undo reports
   what cannot be restored. Never purge on your own initiative.

## Tiers and thresholds
See `references/thresholds.md` (calibrated: S-TIE #141 + S-TIE2 cut #177 + ROC
calibration S04 #46). `review` needs a corroborating second opinion (>= 0.30),
with or without detector support; a missing second opinion or one below 0.30 is
`safe`. Video: `sensitive` needs two hit
frames at least 1 s apart or one very strong frame; a lone weak hit becomes `review`.

## Files
`scripts/scan.py`, `apply.py`, `undo.py`, `fetch_models.py`, `classify.py`, `frames.py`, `tiers.py`, `models.json`,
`exclusion.py`, `merge_tie_break.py`, `review_app.py`, `review_ui.py` (shared copy, #204), `quant_drift.py`, `check_prereqs.sh`, `win-setup.ps1`,
`requirements.tsv`, `medialib.py` (shared copy); plugin tests and calibration
fixtures live outside the installed skill. Native Windows guide: `references/quickstart-windows.md`.
