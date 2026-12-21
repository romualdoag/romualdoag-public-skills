# P03-AUDIT-40 — media-consolidate audit on random samples of the real library

Date: 2026-12-20 (America/Sao_Paulo). Card: #40 (P03, tier L, lane consolidate,
post-release). Report only: no code change in this PR and no user media touched.
Base when compiled: `origin/main` `c8aa4c7`. Audited runs: `main` `c17a000`
(native Windows) and `main` `55853a4` (macOS).

**Status of the card:** closed by owner decision (2026-12-20): the final audit
will run on the **whole library**, not on a random sample. This report keeps the
two random-sample runs as aggregate release-gate evidence. The PR body uses
`Refs #40` (the issue is already closed by the owner), not `Closes #40`.
Everything below is counts only; no file names, paths, file dates or places.

## 1. Objective

Validate media-consolidate end to end on real data with a random sample, with
the source read-only and the sample copied to a scratch folder: per-stage
counts, times and review sizes, full-undo verification (every original content
back in its original place with the same SHA-256), and conversion of the
findings into issues.

## 2. Method

- The owner ran both audits; every stage ran with apply, then a full undo.
- Sample drawn at random from the real library, **copied** to a private scratch
  folder outside the repo; the source folder was only read. The macOS scratch
  folder was deleted after the run.
- Only aggregate counts were posted in the issue comments; no names or paths.
- **Run 1 (native Windows, 2026-12-20 15:26 UTC, `main` `c17a000`):** 360 media
  files (235 images, 125 videos, including 12 planted exact copies) plus 244
  JSON, about 390 MB, files up to 25 MB. All stages ran with apply, then a full
  undo.
- **Run 2 (macOS, 2026-12-20 20:46 UTC, `main` `55853a4`):** new random sample:
  348 Takeout media (up to 25 MB) + 12 planted copies + JSON, 592 files, 554 MB.
  Default (in-place) mode; repeat after the #527/#533 fixes; sensitive skipped
  (needs models and owner consent).

## 3. Run 1 — native Windows, `main` `c17a000`

| stage | scan | result |
|---|---|---|
| repair | 321 s | 238 OK, 122 incompatible codec, 0 corrupted |
| dedup | about 36 s, plus the social-stamp sub-step (not timed in this run; 400 s in a later run, #541) | 12 of 12 planted exact copies found; 1 more group with the same content; 7 related pairs, review only |
| organize | 2 s | 346 of 347 groups dated, 1 for review; 475 operations |
| sensitive | 438 s | 337 analysed, 9 excluded by rule, 0 confirmed, 45 for review |
| convert | 191 s scan + 823 s apply | 117 planned: 67 converted, 50 rejected (41 larger than the source, 9 header version) |
| undo | 5 s | sensitive, organize and dedup undone; **convert skipped** |

Outcome: **no content loss** — all 592 distinct original contents were still on
disk at the end. The undo did **not** return the sample to its starting state:
67 videos stayed converted, with the originals only in the backup (cause: #533,
undo skips a convert stage with rejected items and exits 0).

Issues found: #533 and #527 (both blockers for v1.0.0 at the time), #534, #535.

## 4. Run 2 — macOS, `main` `55853a4` (repeat after #527 and #533)

| stage | scan | apply | result |
|---|---|---|---|
| intake | - | - | skipped automatically in in-place mode (#527 OK) |
| repair | 17 s | 0 s | 261 OK, 96 incompatible codec, 3 decode errors |
| dedup | 78 s | 0 s | 13 groups (12 exact = the 12 planted + 1 same content), 13 for quarantine; 6 related pairs, review only; social: 80 `likely` (PR #548 reduces this) |
| organize | 1 s | 0 s | 397 operations |
| convert | 32 s | 603 s | 85 items: 32 converted, **53 rejected** (43 would grow beyond the limit; 10 by metadata: #550); exit 3 + `accept` |
| undo down to repair | - | - | convert, organize and dedup undone, exit 0 |

Outcome: **expected result reached** — all 592 files returned to the original
place with identical SHA-256 and the destination was empty. Undo with rejected
items in convert no longer blocks (#533 OK).

New issues found: #550, #551, #552.

Not tested in this run: space release (#546, PR #549 open at the time),
sensitive, files over 25 MB and zip.

## 5. Findings and issue status

Issues opened from the two runs (all closed and their fixes merged on `main` as
of `c8aa4c7`):

| Issue | Finding | Fix PR |
|---|---|---|
| #527 | intake scan in the default (in-place) mode crashes on apply and blocks later stages | #537 |
| #533 | undo skips a convert stage with rejected items, exits 0 and leaves videos converted (67 of 117 in run 1) | #540 |
| #534 | repair stage runs one file at a time (31 s instead of 289 s is possible with 12 jobs) | #540 |
| #535 | good conversions rejected because of the MP4 header version (9 rejected in run 1) | #539 |
| #550 | Takeout phone videos always rejected in convert (make/model lost, location doubled; 10 rejected in run 2) | #557 |
| #551 | report marks fully applied stages as `partial` | #556 |
| #552 | HANDOFF outdated; the R02 gate evidence needs to be redone on the release commit | #554 |

Also referenced by the runs (closed on `main`):

| Issue | Note | Fix PR |
|---|---|---|
| #541 | social-stamp sub-step serial and noisy (80 `likely` in run 2; timing note in run 1) | #548 |
| #546 | space release not exercised by either run | #549 |

Related post-run fixes on the same undo/release path (not from these two runs):
#553 (undo after a convert-backup release) fixed in PR #559; #561
(portable path comparison in the #553 test) merged after it.

Post-fix context recorded in HANDOFF §3 (no per-stage counts in #40 comments, so
not tabulated above): a Windows sample of 604 files on `main` `c66fa75`
plus #539 + #540 finished every stage, full undo exited 0 and every path and
SHA-256 was identical; dedup scan took 439 s, mostly the social sub-step (#541).

## 6. Undo verification

- **Run 1:** no content lost (all 592 distinct original contents on disk at the
  end), but the undo did not restore the starting state: 67 converted videos
  stayed converted with the originals only in the backup. Sensitive, organize
  and dedup were undone; convert was skipped (exit 0) — #533.
- **Run 2 (after #533):** full undo down to repair exited 0; convert, organize
  and dedup were undone; all 592 files were back at the original place with
  identical SHA-256 and the destination folder was empty. This is the expected
  "every hash back in its original place" result stated after run 1.
- Sensitive undo was exercised only in run 1 (run 2 skipped sensitive). Release
  steps (#546) and the post-release undo path (#553) were not part of the runs.

## 7. Limitations

- One random sample per run, not the whole library (owner decision 2026-12-20:
  the final audit will run on the whole library).
- Only small files: up to 25 MB; no archives (zip/tar); no files over 25 MB.
- Stage times for sensitive and convert in run 1 shared the machine with another
  job (timings are not clean).
- Review verdicts (45 in run 1) and dates were not checked by eye.
- Run 2 skipped sensitive (needs models and owner consent); sensitive ran only
  in run 1, on the code before the #527/#533 fixes.
- Neither run covered space release (#546), files over 25 MB or zip.
- The two runs in the #40 comments are on `main` `c17a000` and `main` `55853a4`;
  #550/#551/#552/#553/#561 merged after them (an additional Windows sample
  recorded in HANDOFF §3 passed a full undo). Those fixes are covered by tests,
  not by a new real-library sample in #40. Per HANDOFF, the release gate still
  asks for a repeat on the exact release commit with sensitive included and the
  release/undo steps verified; the final audit is now the whole-library run
  decided by the owner.
- This report adds no new measurement; every number comes from the issue #40
  comments listed in §9.

## 8. Definition of Done of #40

| DoD item | Evidence |
|---|---|
| per-stage counts (files, GB, time, review sizes) posted as a comment, no names/paths | issue #40 comments of 2026-12-20 15:26 UTC and 20:46 UTC; this report |
| list of issues found -> new issues | #527 #533 #534 #535 #550 #551 #552 opened; all closed with fixes merged |
| tests of every touched plugin pass (new behaviour fails on old code) | no code changed in this PR; media-consolidate suite green (see PR evidence) |
| `tests/check_repo.py` and `tools/sync_shared.py --check` | green (see PR evidence) |
| privacy grep empty | empty (see PR evidence) |
| DEVLOG row in the plugin (source/gap/change/test) | `plugins/media-consolidate/DEVLOG.md` row `P03-AUDIT-40` |
| PR body has `Closes #40`; CI green | card closed by owner decision (2026-12-20, final audit = whole library); PR uses `Refs #40`; CI green |

## 9. Sources

- Issue #40 and comments: https://github.com/romualdoag/romualdoag-public-skills/issues/40
  (2026-12-20 15:26 UTC Windows run; 2026-12-20 20:46 UTC macOS repeat; owner
  decision comment closing the card).
- Related issues/PRs on the same repository: #527, #533, #534, #535, #550, #551,
  #552, #541, #546, #553, #561.
- `HANDOFF.md` §3 (audit evidence) and §4 (next steps / release gate);
  `plan/research/R02-RELEASE-GATE-378.md` (gate evidence).
