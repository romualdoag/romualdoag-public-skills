# DEVLOG - media-convert

Improvement loops: each one confronts the skill with an existing project, finds a gap, implements
it and adds a test (`tests/run_tests.py`). The 10+ loops against HandBrake, Tdarr, Unmanic, FileFlows,
ab-av1, the ffmpeg wiki and the exiftool FAQ are card C05; this file starts with the build log.

| # | Card | What | Test |
|---|---|---|---|
| C02 | probe + decision engine | `convlib.decide()` (rules N1-N8, R1, K1, V1-V5, M1, E1, E2), `scan.py` read-only plan, deterministic `plan.json`, doctor rows. Final user decisions D1-D4 are the plan defaults. Found while testing: ffprobe reports `view_ids_available: ""` on every HEVC stream, so N6 must test for a non-empty value | mocked probe per rule id, order conflicts (#9, #20), fixtures #1-#3, #5, #7-#10, #12-#14, #18, #21-#23, determinism #24 |
