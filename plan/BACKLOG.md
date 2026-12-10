# BACKLOG - MOVED to GitHub Issues + Project (2026-12-10)

**Do not add or update cards in this file.** Work items live in GitHub:
- Board: https://github.com/users/romualdoag/projects/1 (columns Todo / In Progress / Done)
- Issues: https://github.com/romualdoag/romualdoag-public-skills/issues (labels `tier:S|M|L`, `lane:<lane>`)

Each issue is self-contained: Goal, Why/evidence, Read first, Files, Approach, Definition of Done, Constraints,
Deps/tier. Read it with `gh issue view <N>`; open the PR with `Closes #<N>`; move the card on the board
(`gh project item-edit`) instead of editing files. New work = new issue (same template, no personal data).
Finished cards up to 2026-12-10 are in git history of this file (`git log -p plan/BACKLOG.md`) and in each plugin's DEVLOG.

## Card ID -> issue (as migrated)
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
