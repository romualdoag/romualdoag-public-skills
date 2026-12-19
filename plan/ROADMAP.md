# ROADMAP - R01 closed; path to R02 and post-backlog (updated 2026-12-19, main bc3a578)

Cards are GitHub issues (board https://github.com/users/romualdoag/projects/1); IDs below = issue
titles. On 2026-12-19 the only open cards are R02 #378, the owner's audits/calibrations
#40/#57/#353/#354 and #418 (this final docs PR, closing); nothing else is in flight.
Release decision (2026-12-18): **core first** - media-repair, media-dedup, media-organize and
media-convert in R01 (#60, approved and closed); media-sensitive and media-consolidate in the
second release R02 (#378).

All six skills are implemented in main (evals suites and their free `check.sh` gate in CI, shared
cache/incremental/resume done); the core four are at **1.0.0**.

## 1. R01 (#60) - CLOSED: core 1.0.0 approved
- Gate report: `plan/research/R01-RELEASE-GATE-60.md` (#420, base `a98e678`) - **APPROVE**;
  security review #377 **APPROVE** (SEC-CORE-01..09 fixed by #396/#397/#398/#399/#401/#402);
  full CI matrix run 50499038458 on `a98e678`: **55/55 jobs green**.
- All code/CI/evidence cards closed: #352, #369-#383, #405-#417, #419; #418 is this final docs
  PR (evals fixes #411-#414 and the generic reasked rubric #416/#421).
- Post-gate fixes on main `bc3a578`: #421 (#416 generic reasked rubric), #422 (#419 negative
  `--tz` and `cross_root_report --out` guard), #423 (#417 Windows tzdata doctor), #424 (#415
  path-alias/junction policy). #418 is the last docs PR before the tag.
- Tag/Release `v1.0.0` is the owner's step in `plan/RELEASE-R01.md` (not created by agents);
  preflight requires a fresh full matrix on the exact release commit.

## 2. Next release - R02 (#378): media-sensitive + media-consolidate
- Depends on R01 (done). Open cards in this scope: #378 (R02 gate) and #40 (P03 consolidate
  real-library audit; the owner decides whether it blocks R02).
- Same gate checklist as #60: per-skill plugin suite + `claude plugin validate` + privacy grep +
  DEVLOG >= 10 loops with URL+licence + README pt-BR + security review APPROVE of sensitive and
  consolidate; `check_repo.py`, `sync_shared.py --check` and full CI matrix green on the release
  commit; full evals, packaging and icons for the two preview plugins (0.2.0 / 0.1.0 currently).
- #371 (ffmpeg capability probe) and #382 (consolidate alpine job) were closed by #386/#388.

## 3. Post-release / owner cards (not R01 blockers)
- #57 A03 convert real-library audit (owner, device-only, read-only).
- #353 Windows nvenc CRF->cq calibration; #354 macOS videotoolbox CRF->q:v calibration (owner,
  protocols in `plan/research/CALIB-FOLLOWUP-299.md`).
- #40 P03 consolidate real-library audit: R02 decision by the owner.

## 4. Post-backlog (owner order 2026-12-19)
- With issues/PRs at zero outside owner/device cards, keep a continuous loop: review code for
  real bugs/risks/opportunities (open an issue with evidence, fix via PR + review) and research
  references (equivalent projects/tools/patterns) to make the application as good as possible.
- The loop stops only when the owner says so; claude models only as reviewer/spot-check, never to
  code or run evals.
