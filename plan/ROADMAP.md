# ROADMAP - order of work (updated 2026-12-10)

Cards are GitHub issues (board https://github.com/users/romualdoag/projects/1); IDs below = issue titles.
Nothing in flight at hand-off (2026-12-10).

Release order: repair (released) -> organize -> dedup -> convert -> sensitive -> consolidate.

## Next (correctness on the real library) - do first, in this order
1. Dedup safety: #70 (same-tier false positives, CRITICAL) before ANY real dedup apply; then #41 performance, #71 JSON matcher, #72 keeper policy, #73 Live guard.
2. Organize: re-run A02 (measure O10-O15 targets) -> O08 perf + filename masking -> O01 dedup plan as `--search`
   -> O02 Takeout split parts / edited copies / orphan XMP -> O04 osxphotos guide.
3. Dedup: fix A01 findings -> D10 (tiled HEIC/thumb parity) -> X05 -> merge `wip/media-dedup` into main
   (needs check_repo/CI green on main) -> D06 10+ loops -> D07 metadata merge (opt-in).
4. Convert: A03 real-library audit (incl. count of Live motion MP4 without ContentIdentifier, N4/N4b) ->
   calibrate quality thresholds -> C05 docs + 10+ loops.
5. Sensitive: S08 (group by capture via shared builder) -> S04 calibration with user labels (user must review a
   blurred report) -> S07 dense sampling + drift -> S05 docs + loops -> S06 opt-in tie-break.
6. Consolidate: P01 decisions from the user -> P02 implementation (after dedup is in main) -> P03 audit.

## Then (release)
- X03 shared cache + whole-unit skip everywhere.
- R01 per skill: tests + validate + privacy grep + DEVLOG loops >= 10 + README/marketplace + gatekeeper +
  security review; X02 leftovers (Muse, npx) stay marked unverified unless tested.
