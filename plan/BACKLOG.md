# BACKLOG - MOVED to GitHub Issues + Project (updated 2026-12-18)

**Do not add or update cards in this file.** Work items live in GitHub:
- Board: https://github.com/users/romualdoag/projects/1 (columns Todo / In Progress / Done)
- Issues: https://github.com/romualdoag/romualdoag-public-skills/issues (labels `tier:S|M|L`, `lane:<lane>`)

Each issue is self-contained: Goal, Why/evidence, Read first, Files, Approach, Definition of Done, Constraints,
Deps/tier. Read it with `gh issue view <N>` (if the Projects-classic GraphQL field fails:
`gh api repos/{owner}/{repo}/issues/<N>`); open the PR with `Closes #<N>`; move the card on the board
(`gh project item-edit`) instead of editing files. New work = new issue (same template, no personal data).
Finished cards up to 2026-12-10 are in git history of this file (`git log -p plan/BACKLOG.md`) and in each plugin's DEVLOG.

## Open cards on 2026-12-18 (snapshot; ordered path in plan/ROADMAP.md)
GitHub is still the source of truth. Release decision 2026-12-18: core first (R01 #60), then
media-sensitive + media-consolidate (R02 #378).

| Issue | Card | Tier | Lane | Gate |
|---|---|---|---|---|
| #369 | DEDUP-KEEPER-REVERT-367: revert keeper orientation rule, fix EXIF-rotated fixture | tier:M | dedup | blocks R01 |
| #370 | REPO-EOL: `.gitattributes`, CRLF in `.sh`/`.tsv`, doctor `\r` | tier:M | shared | blocks R01 |
| #372 | EVALS-GRADER-PARITY: common eval graders across the 6 skills | tier:M | cross-cutting | blocks R01 |
| #373 | EVALS-CORE-FULL-RUN: full core evals on final main (haiku + sonnet) | tier:M | audits | blocks R01 |
| #374 | RELEASE-CORE-PACKAGING: version, CHANGELOG, tag/Release, author/icon, README status | tier:M | cross-cutting | blocks R01 |
| #375 | DOCS-STATE-REFRESH: HANDOFF, AGENTS rule 6, DECISIONS, ROADMAP/BACKLOG | tier:L | cross-cutting | blocks R01 |
| #376 | DEVLOG-P15-CORE: loops with URL + licence; missing DEVLOG rows #334/#363 | tier:M | cross-cutting | blocks R01 |
| #377 | SECURITY-REVIEW-CORE: gatekeeper review of the 4 core skills | tier:L | audits | blocks R01 |
| #379 | CI-REPAIR-PS: kill proof avoids system `ps` (fedora/alpine) | tier:M | cross-cutting | blocks R01 |
| #380 | TZ-UTC-NO-TZDATA: UTC/offset without tzdata in shared medialib | tier:M | shared | blocks R01 |
| #381 | CI-SHARED-CACHE-FFMPEG: ffmpeg guard in `test_shared_cache.py` | tier:S | shared | blocks R01 |
| #383 | CI-CONVERT-WAL3-MACOS: deterministic C-WAL3 test on macOS | tier:M | convert | blocks R01 |
| #352 | DEDUP-VIDEO-PERF: video comparison + grouping performance | tier:M | dedup | blocks R01 |
| #60 | R01: core release gate (repair, dedup, organize, convert) | tier:L | cross-cutting | release |
| #371 | DOCTOR-FFMPEG-GITVER: accept git/snapshot ffmpeg builds | tier:M | shared | blocks R02 |
| #382 | CI-CONSOLIDATE-ALPINE: `test_win_native` stderr + alpine coverage | tier:M | consolidate | blocks R02 |
| #378 | R02: second release gate (sensitive + consolidate) | tier:L | cross-cutting | after R01 |
| #40 | P03: consolidate real-library audit | tier:L | consolidate | R02 decision |
| #57 | A03: convert real-library audit | tier:L | audits | post-release |
| #353 | HW-CALIB-WIN-NVENC: CRF->cq calibration on Windows | tier:L | audits | post-release |
| #354 | HW-CALIB-MAC-VT: CRF->q:v calibration on macOS | tier:L | audits | post-release |

## Card ID -> issue (as migrated 2026-12-10; all closed by 2026-12-18 except #40, #57, #60)
| Card | Issue | Title | Tier | Lane |
|---|---|---|---|---|
| X05 | #38 | medialib.tag(): explicit group order | tier:M | shared |
| P02 | #39 | implementation | tier:M | consolidate |
| P03 | #40 | audit on the real library | tier:L | consolidate |
| D12 | #41 | dedup performance without losing thoroughness | tier:M | dedup |
| D06 | #42 | 10+ improvement loops | tier:M | dedup |
| D07 | #43 | metadata merge (opt-in) | tier:L | dedup |
| D10 | #44 | tiled HEIC + EXIF + thumbs parity | tier:M | dedup |
| C05 | #45 | tests, docs, 10+ loops | tier:M | convert |
| S04 | #46 | calibration on user labels | tier:L | sensitive |
| S05 | #47 | docs + 10+ loops | tier:M | sensitive |
| S08 | #48 | media-sensitive: group by capture | tier:M | sensitive |
| S06 | #49 | agent-assisted tie-break (opt-in) | tier:L | sensitive |
| S07 | #50 | dense sampling + quant drift | tier:M | sensitive |
| O01 | #51 | integrate dedup + doctor | tier:M | organize |
| A02 | #52 | organize real-library audit re-run (measure O10-O15) | tier:L | audits |
| O08 | #53 | scan performance + summary privacy | tier:M | organize |
| O02 | #54 | locale folders + Takeout real-export checks | tier:M | organize |
| O04 | #55 | Apple Photos osxphotos guide | tier:S | organize |
| A01 | #56 | dedup audit | tier:L | audits |
| A03 | #57 | convert real-library audit | tier:L | audits |
| X03 | #58 | shared cache + whole-group skip | tier:M | cross-cutting |
| X06 | #59 | migrate backlog to GitHub Issues + Project (user approved 2026-12-10) | tier:M | cross-cutting |
| R01 | #60 | release gate | tier:L | cross-cutting |
| G1 | #61 | organize plan.json has no schema key | tier:M | organize |
| G2 | #62 | convert scan default excludes | tier:M | convert |
| G3 | #63 | organize apply defaults to dry-run | tier:M | organize |
| G4 | #64 | pair Takeout Live motion without ContentIdentifier in organize | tier:M | organize |
| G5 | #65 | shared exclude list for repair-first files | tier:M | shared |
| D13 | #70 | 'same' tier must not chain or merge template documents (CRITICAL) | tier:L | dedup |
| D14 | #71 | Takeout JSON matcher across parts and counter suffixes | tier:M | dedup |
| D15 | #72 | keeper policy for identical copies across sources | tier:L | dedup |
| D16 | #73 | Live-partner pairing guard in dedup | tier:M | dedup |
| D17 | #74 | video frame-mean near-misses (calibration) | tier:L | dedup |
| D18 | #75 | related-pairs report ordering/UX | tier:M | dedup |
