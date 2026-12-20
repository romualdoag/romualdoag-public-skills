Closes #

## What changed and why
<!-- one paragraph; link the issue's Definition of Done items -->

## Pitfalls checked (plan/PITFALLS.md) - mark each that applies, explain how it is covered
- [ ] P1 cloud placeholders never read
- [ ] P2 whole capture unit (skip/exclude/move never splits a unit)
- [ ] P3 user rules not bypassed (sensitive: Live/HEIC excluded first)
- [ ] P4 ambiguity attaches nothing (unique both ways, right scope)
- [ ] P5 confidence/stale plans
- [ ] P6 cache keys / change-during-read / concurrency
- [ ] P7 tests never write to the user's home/cache
- [ ] P8 reports show the final state
- [ ] P9 refactor: plan bytes identical (how proven)
- [ ] P10 code moved: fixes merged meanwhile carried along
- [ ] P11 NFC/NFD + case on paths
- [ ] P12 no filenames/album names/paths in shareable output
- [ ] P13 new tests fail on the old code because of behaviour (how checked)
- [ ] P14 derived-file caches keyed by content/version
- [ ] P15 DEVLOG loop rows complete (URL, licence, gap, change, failing test)
- [ ] P16 issue had no open blockers; no other PR in the same lane in flight
- [ ] P17 CI green is not a review (full diff + surrounding code, all suites, fail-before swaps, overlapping PR combinations)
- [ ] P18 reconcile merges never drop shipped cards (card diff reapplied onto current file; card tests + docs kept)

## Evidence
- [ ] `python3 -I plugins/<name>/tests/run_tests.py` (all touched plugins)
- [ ] `python3 -I tests/check_repo.py` and `python3 tools/sync_shared.py --check`
- [ ] privacy grep empty: `git diff origin/main | grep -inE '/Users/|/home/[a-z]|@gmail|Backup Fotos|Documents/'`
