# ROADMAP - R01 closed; path to R02 and post-backlog (updated 2026-12-20, main ec53304)

Cards are GitHub issues (board https://github.com/users/romualdoag/projects/1); IDs below = issue
titles. Open cards on 2026-12-20 (`gh issue list --state open`): R02 gate #378, release scope
#449 (owner), the owner's audits/calibrations #40/#57/#353/#354, review-loop findings #491-#502
and performance cards #507-#510; this docs PR closes #503-#506. Release decision (2026-12-18):
**core first** - media-repair, media-dedup, media-organize and media-convert in R01 (#60, approved
and closed); media-sensitive and media-consolidate in the second release R02 (#378).

All six skills are implemented in main (evals suites and their free `check.sh` gate in CI, shared
cache/incremental/resume done); all six `plugin.json`/`marketplace.json`/SKILL metadata versions
are **1.0.0** since #427/#440 (whether the single `v1.0.0` tag covers the four core or all six is
the owner decision in #449).

## 1. R01 (#60) - CLOSED: core 1.0.0 approved
- Gate report: `plan/research/R01-RELEASE-GATE-60.md` (#420, base `a98e678`) - **APPROVE**;
  security review #377 **APPROVE** (SEC-CORE-01..09 fixed by #396/#397/#398/#399/#401/#402);
  full CI matrix run 50499038458 on `a98e678`: **55/55 jobs green**.
- All code/CI/evidence cards closed: #352, #369-#383, #405-#417, #419; #418 closed by #425
  (docs final; evals fixes #411-#414 and the generic reasked rubric #416/#421).
- Post-gate fixes on main: #421-#424 on `bc3a578`, then R02 packaging/security/fixes #426-#490
  up to `ec53304` (see `HANDOFF.md` §2).
- Tag/Release `v1.0.0` is the owner's step in `plan/RELEASE-R01.md` (not created by agents);
  preflight requires a fresh full matrix on the exact release commit; #449 tracks the scope
  reconciliation (four core vs all six) before tagging.

## 2. Next release - R02 (#378): media-sensitive + media-consolidate
- Depends on R01 (done). Open cards in this scope: #378 (R02 gate; gate report #451 + addendum
  #454 record technical gates green including full matrix 55/55 on `1df0534`; stays open for
  owner decisions) and #40 (P03 consolidate real-library audit; the owner decides whether it
  blocks R02). #449 (owner decision on the single `v1.0.0` tag scope) affects the release
  story and `plan/RELEASE-R01.md`/`RELEASE-R02.md`.
- Same gate checklist as #60: per-skill plugin suite + `claude plugin validate` + privacy grep +
  DEVLOG >= 10 loops with URL+licence + README pt-BR + security review APPROVE of sensitive and
  consolidate; `check_repo.py`, `sync_shared.py --check` and full CI matrix green on the release
  commit; full evals for the two R02 plugins (packaging, icons and 1.0.0 versions done by #427).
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
  The loop is active: open findings #491-#502 and performance cards #507-#510.
- The loop stops only when the owner says so; claude models only as reviewer/spot-check, never to
  code or run evals.
