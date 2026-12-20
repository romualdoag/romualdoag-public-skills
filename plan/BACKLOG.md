# BACKLOG - MOVED to GitHub Issues + Project (updated 2026-12-20)

**Do not add or update cards in this file.** Work items live in GitHub:
- Board: https://github.com/users/romualdoag/projects/1 (columns Todo / In Progress / Done)
- Issues: https://github.com/romualdoag/romualdoag-public-skills/issues (labels `tier:S|M|L`, `lane:<lane>`)

Each issue is self-contained: Goal, Why/evidence, Read first, Files, Approach, Definition of Done, Constraints,
Deps/tier. Read it with `gh issue view <N>` (if the Projects-classic GraphQL field fails:
`gh api repos/{owner}/{repo}/issues/<N>`); open the PR with `Closes #<N>`; move the card on the board
(`gh project item-edit`) instead of editing files. New work = new issue (same template, no personal data).
Finished cards up to 2026-12-10 are in git history of this file (`git log -p plan/BACKLOG.md`) and in each plugin's DEVLOG.

## Open cards on 2026-12-20 (snapshot; ordered path in plan/ROADMAP.md)
GitHub is still the source of truth (`gh issue list --state open`, main `ec53304` at this
snapshot). R01 (#60) is approved and closed by #420 (gate report on a98e678). #418 is closed
(#425); #503-#506 close in this docs PR. Open work: R02 gate #378 for owner decisions,
release scope #449, the owner's audits/calibrations #40/#57/#353/#354, review-loop findings
#491-#502 and performance cards #507-#510.

| Issue | Card | Tier | Lane | Gate/Status |
|---|---|---|---|---|
| #378 | R02: second release gate (sensitive + consolidate) | tier:L | cross-cutting | next release; technical gates green #451/#454; owner decisions |
| #449 | RELEASE-SCOPE: v1.0.0 scope (core four vs six) | tier:M | cross-cutting | owner decision |
| #40 | P03: consolidate real-library audit | tier:L | consolidate | owner; R02 decision |
| #57 | A03: convert real-library audit | tier:L | audits | owner; post-release |
| #353 | HW-CALIB-WIN-NVENC: CRF->cq on Windows | tier:L | audits | owner; post-release |
| #354 | HW-CALIB-MAC-VT: CRF->q:v on macOS | tier:L | audits | owner; post-release |
| #491 | EVALS-TRIGGER-PARITY | tier:M | audits | review loop |
| #492 | SEC-R02-08: consolidate intake fixed temp | tier:M | consolidate | review loop |
| #493 | SEC-R02-07: sensitive undo tmp ownership | tier:S | sensitive | review loop |
| #494 | EVALS-PLIB-GREP | tier:M | audits | review loop |
| #495 | SEC-R02-09: consolidate doctor without bash | tier:S | consolidate | review loop |
| #496 | EVALS-PARE-STOP | tier:S | audits | review loop |
| #497 | SEC-R02-10: sensitive win-setup docs | tier:S | sensitive | review loop |
| #498 | EVALS-CHECK-SH: prefixes and pt-BR prompt | tier:S | audits | review loop |
| #499 | CI-LABEL-UNLABEL | tier:S | cross-cutting | review loop |
| #500 | CI-DETECT-FAIL-OPEN | tier:S | cross-cutting | review loop |
| #501 | DEDUP-SIGINT-FLAKE | tier:M | dedup | review loop |
| #502 | LAUNCHER-TESTS-UNWIRED | tier:S | cross-cutting | review loop |
| #503 | SENS-README-DRIFT | tier:S | sensitive | closing (this docs PR) |
| #504 | DECISIONS-D01: keeper ranking criteria | tier:S | cross-cutting | closing (this docs PR) |
| #505 | DOCS-STATE-STALE: HANDOFF/ROADMAP/BACKLOG | tier:M | cross-cutting | closing (this docs PR) |
| #506 | PLAN-DOCS-STALE: RISKS/SKILL-EVALS-SPEC | tier:S | cross-cutting | closing (this docs PR) |
| #507 | DEDUP-RELATED-EXPANSION | tier:M | dedup | review loop |
| #508 | CONVERT-SCAN-SIBLINGS | tier:M | convert | review loop |
| #509 | TAKEOUT-MATCHER-REBUILD | tier:M | cross-cutting | review loop |
| #510 | CONS-INTAKE-REHASH | tier:S | consolidate | review loop |

**Post-backlog phase (owner order 2026-12-19):** with open work at zero outside owner/device
cards, keep a continuous loop of code review (real bugs/risks -> issue + PR) and reference
research (equivalent projects/tools/patterns) to make the application as good as possible; the
loop stops only when the owner says so.

## Card ID -> issue (as migrated 2026-12-10; all closed by 2026-12-19 except #40 and #57)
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
