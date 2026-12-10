# DEVLOG - media-convert

Improvement loops: each one confronts the skill with an existing project, finds a gap, implements
it and adds a test (`tests/run_tests.py`). The 10+ loops against HandBrake, Tdarr, Unmanic, FileFlows,
ab-av1, the ffmpeg wiki and the exiftool FAQ are card C05; this file starts with the build log.

| # | Card | What | Test |
|---|---|---|---|
| C02 | probe + decision engine | `convlib.decide()` (rules N1-N8, R1, K1, V1-V5, M1, E1, E2), `scan.py` read-only plan, deterministic `plan.json`, doctor rows. Final user decisions D1-D4 are the plan defaults. Found while testing: ffprobe reports `view_ids_available: ""` on every HEVC stream, so N6 must test for a non-empty value | mocked probe per rule id, order conflicts (#9, #20), fixtures #1-#3, #5, #7-#10, #12-#14, #18, #21-#23, determinism #24 |
| C03 | converter + undo | `apply.py` (dry-run default, stale-plan refusal, temp file O_EXCL, replace mode with backup tree, journal + mapping), `parity.py` + `parity-allowlist.tsv` (exiftool diff, stream/chapter/rotation checks), structural checks (full decode, duration, packet count, timestamps, bit-exact remux, faststart), `undo.py` (SHA-gated). Found while testing: the C02 full-decode check used `-map 0`, which cannot write subtitle streams to the null muxer, so every MKV with subtitles was wrongly `repair-first` (now maps video + audio); AAC transcodes add priming/padding so audio duration tolerance is 2 frames there; non-QuickTime sources need name-level parity only for user-metadata groups | apply/undo round trip, parity failures (XMP, Keys, damaged output), stale plan (mtime, SHA, tool version), photoslibrary/reference refusal, beside mode, E2 size guard, birth time on macOS |
| X01 | Photos-library guard in code | N1 only matched the source path; target, backup folder and `undo.py` journal paths were unchecked | shared `medialib` helper used for source, target and backup folder in `apply.py` and for every journal path in `undo.py` | `tests/test_photos_guard.py` (synthetic `X.photoslibrary`: source, destination, symlink into it, mixed case; asserts REFUSED + sha256/mtime of every fixture unchanged; mutation-checked) |
