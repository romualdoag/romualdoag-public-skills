# Privacy

- The scan is local. `scan.py` and `classify.py` never open a network connection. The only
  network use is `fetch_models.py`, run once, after the user agrees, and `--offline` disables it.
- No upload, no telemetry, no cloud API. Frames and raw model tensors are decoded by ffmpeg into a
  temporary folder under the OS temp directory (`tempfile.gettempdir()`, i.e. `$TMPDIR`/`/tmp` on
  Linux and macOS, `%TEMP%` on Windows) named `media-sensitive-*`; it holds unblurred working
  frames/tensors (never copies of the originals) and is deleted at the end of the run, including on
  Ctrl+C. Raw video tensors are removed per frame as soon as they are scored.
  Each work folder carries a small `.owner.json` marker (owner PID + start time + token). If the
  process is force-killed (SIGKILL/TerminateProcess), its `finally` cannot run and the folder can be
  left behind in the temp directory: the next scan's startup removes stale `media-sensitive-*`
  folders whose owner PID is gone, but never touches a live concurrent scan, another user's folder,
  a symlink, or any folder without a valid marker. To clean leftovers by hand, delete the
  `media-sensitive-*` folders in your temp directory after closing all scans.
- Model weights are never in this repository. They live in the user cache
  (`$XDG_CACHE_HOME/media-sensitive/models`, `~/Library/Caches/...` on macOS, or
  `%LOCALAPPDATA%/media-sensitive/models` on native Windows; `$XDG_CACHE_HOME` wins when set, on
  every platform, Windows included) and are checked against a pinned SHA-256 on every load.
- Nothing is written inside the scanned folders. Reports go to `--out`. `plan.json`, `report.csv`
  and `review.csv` contain full paths of flagged files; `report.html` and `thumbs/` contain
  blurred previews (medium blur). Treat the whole output folder as private; do not sync or share it.
- The shared content cache (`--cache FILE`, default `$XDG_CACHE_HOME/media-tools/` or the
  macOS user cache) keeps file paths with sizes and SHA-256 hashes plus the
  exiftool tag rows already read for exclusion/grouping (S-RESUME2 #202: keyed
  by file stat + exiftool version, so an upgrade re-reads; files younger than
  `--min-age` are read but never stored) - never media bytes or model scores.
  It is pruned of missing/stale entries on every scan.
  `--cache ""` disables it; deleting `shared-cache.sqlite3*` wipes it.
- `--no-blur` writes recognisable thumbnails: use only if the user asks, and delete them afterwards.
- No face recognition, no age estimation, no identity, no gender features: FACE_* detector classes
  are discarded and never reported.
- Local review evaluation and calibration (#611): the owner's `labels.csv`, the
  candidate config JSON and the `eval_review.py` report stay on the local machine.
  `eval_review.py` and `calibration.py` never open a network connection; stdout/JSON
  carry aggregate counts and metrics only (no paths, no per-item labels; `--list-missed`
  is the only opt-in that prints local paths, to stdout only). The bakeoff runner
  (`bakeoff.py`) reads local ONNX files and synthetic fixtures and never uploads
  anything; candidate weights are downloaded only through `fetch_models.py` with the
  usual licence/size consent and SHA-256 pin (the experimental registry
  `scripts/bakeoff_models.json` is not part of the default scan). `--second-scores`
  and the candidate scores CSV are local files as well.
- Learned review re-ranking (#613, opt-in): the local cache
  (`scripts/learn_review.py`, default `$XDG_CACHE_HOME/media-sensitive/review-learn-cache.json`,
  0600 where supported) holds score/embedding entries keyed by content SHA-256 +
  embedding version + model version - no paths, no labels, no media bytes - and is
  treated as sensitive data (local only, never network). Delete it with
  `learn_review.py --purge-cache` / `--delete-embeddings`; the trained model JSON is
  also local sensitive data. Re-ranking never auto-clears and never copies a `safe`
  verdict to a near-duplicate; near-duplicate groups are advisory only. Details:
  `references/learn-review.md`.

## Licence disclosure (shown before download)
The NudeNet 320n detector weights: upstream metadata says MIT, the shipped LICENSE is AGPL-3.0, and the
weights derive from AGPL-3.0 YOLOv8, so the licence status is unclear. This project neither
bundles nor redistributes them; they run locally for the owner only. Legal confirmation is the
user's. The second-opinion model (AdamCodd ViT) is Apache-2.0.
