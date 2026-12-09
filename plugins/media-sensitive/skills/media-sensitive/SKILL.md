---
name: media-sensitive
description: Flag photos and videos that may contain adult sexual content so the owner can review them before sharing, exporting or re-importing a library. Local and read-only - no uploads, no network during the scan. A nudity detector plus a second-opinion classifier must AGREE before a file is called sensitive; anything uncertain goes to a review list. Report thumbnails are blurred. Handles HEIC, Live Photos, sidecars and videos (scene changes plus 20 evenly spaced frames). Use when the user wants to find, review or separate sensitive/NSFW/adult media in a personal library. This version only scans and reports; applying a disposition (rename with .nsfw marker, _sensivel/ folder, quarantine) and undo come in a later step.
license: MIT
compatibility: Any agent that can run shell commands. Requires python3 (3.9+), ffmpeg/ffprobe and exiftool; numpy + onnxruntime (recommended) and one-time verified model downloads for the real scan. scripts/check_prereqs.sh checks them.
metadata:
  author: romualdoag
  version: "0.1.0"
  repository: https://github.com/romualdoag/romualdoag-public-skills
---

# Media sensitive (scan)

Screening aid, not a verdict. Read `references/ethics-limits.md` before the first scan and
`references/privacy.md` before downloading models. The user decides everything; the scan only
reads files and writes a report to a folder OUTSIDE the library.

## Golden rules
1. Read-only: never writes inside the scanned folders; refuses `*.photoslibrary`; skips cloud
   placeholders and files modified in the last 10 minutes (`--min-age`).
2. Never guess: without onnxruntime/numpy and verified models the scan stops and prints the fix.
3. `sensitive` only when both models agree; one model alone, or any doubt, is `review`.
4. Blurred thumbnails by default. `--no-blur` only if the user explicitly asks (it warns).
5. If you ever suspect sexual content involving a child: STOP, do not copy, share or keep
   investigating; follow `references/ethics-limits.md` (report to local authorities).

## Workflow
1. **Doctor** - `bash scripts/check_prereqs.sh --json`. Show the user `install_required` /
   `install_all` and ask before `--install --yes`. onnxruntime + numpy are pip packages: show the
   hint in the note (Python 3.9: onnxruntime==1.19.2, 3.10: 1.23.2, 3.11+: latest) and ask.
2. **Models** - `python3 scripts/fetch_models.py` shows sizes and licences (NudeNet is AGPL-3.0 /
   unclear upstream) and asks before downloading into the user cache, verifying SHA-256. Use
   `--yes` only after the user agreed; `--offline` never uses the network.
3. **Scan** - `python3 scripts/scan.py ROOT... --out OUTDIR` (OUTDIR outside ROOT). Options:
   `--sensitive-at`, `--review-at`, `--min-age`, `--no-second-opinion` (nothing can then be
   `sensitive`), `--no-blur`. Outputs: `plan.json`, `report.csv`, `report.html`, `summary.txt`,
   `review.csv`, `thumbs/`.
4. **Review** - open `report.html` with the user (blurred previews), go through `review.csv`,
   state the limits (false positives on art, beach, babies, medical; misses on drawings and short
   events in long videos).
5. **Apply (not available yet)** - a later step will ask the user for a disposition: rename with a
   `.nsfw` marker before the extension (pre-selected default), move to `_sensivel/`, or stage in
   quarantine; always with journal, SHA-256 verification and undo. Never delete.

## Tiers and thresholds
See `references/thresholds.md` (provisional, calibrated later). Video: `sensitive` needs two hit
frames at least 1 s apart or one very strong frame; a lone weak hit becomes `review`.

## Files
`scripts/scan.py`, `fetch_models.py`, `classify.py`, `frames.py`, `tiers.py`, `models.json`,
`check_prereqs.sh`, `medialib.py` (shared copy); tests in `tests/run_tests.py`.
