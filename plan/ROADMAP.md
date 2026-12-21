# ROADMAP - path to v1.0.0 and post-backlog (updated 2026-12-20, main c8aa4c7)

Cards are GitHub issues (board link in `AGENTS.md`/`HANDOFF.md`); IDs below = issue titles.
Open cards on 2026-12-20 (`gh issue list --state open`): #378 (v1.0.0 release gate),
the owner's audits/calibrations #40/#57/#353/#354. Release decision (owner, 2026-12-20, #449
option B): **one public release, one tag `v1.0.0`, all six skills** (media-repair, media-dedup,
media-organize, media-convert, media-sensitive, media-consolidate); the only release runbook is
`plan/RELEASE-R01.md` (the superseded runbook file points to it).

All six skills are implemented in main (evals suites and their free `check.sh` gate in CI, shared
cache/incremental/resume done); all six `plugin.json`/`marketplace.json`/SKILL metadata versions
are **1.0.0** since #427/#440 and all six ship in the single `v1.0.0`.

## 1. Earlier gate #60 - CLOSED: approved
- Gate report: `plan/research/R01-RELEASE-GATE-60.md` (#420, base `a98e678`) - **APPROVE**;
  security review #377 **APPROVE** (SEC-CORE-01..09 fixed by #396/#397/#398/#399/#401/#402);
  full CI matrix run 50499038458 on `a98e678`: **55/55 jobs green**.
- All code/CI/evidence cards closed: #352, #369-#383, #405-#417, #419; #418 closed by #425
  (docs final; evals fixes #411-#414 and the generic reasked rubric #416/#421).
- Post-gate fixes on main: #421-#424 on `bc3a578`, then packaging/security/fixes #426-#490
  up to `ec53304` (see `HANDOFF.md` §2).
- Tag/Release `v1.0.0` is the owner's step in `plan/RELEASE-R01.md` (not created by agents);
  preflight requires a fresh full matrix on the exact release commit; #378 is the v1.0.0 release
  gate for all six skills (#449).

## 2. v1.0.0 release - #378 (all six skills)
- Depends on #60 (done). Open cards in this scope: #378 (v1.0.0 release gate; earlier gate report
  #451 + addendum #454 record technical gates green including full matrix 55/55 on `1df0534`;
  must be re-run on the exact release commit) and #40 (P03 consolidate real-library audit, blocks
  v1.0.0). #449 (single `v1.0.0` with all six skills) closes with the docs PR.
- Gate checklist: per-skill plugin suite + `claude plugin validate --strict` + privacy grep +
  DEVLOG >= 10 loops with URL+licence + README pt-BR + security review APPROVE; `check_repo.py`,
  `sync_shared.py --check` and full CI matrix green on the exact release commit; full behavioural
  evals of media-sensitive and media-consolidate once before the tag (owner decision in #378).
- #371 (ffmpeg capability probe) and #382 (consolidate alpine job) were closed by #386/#388.

## 3. Post-release / owner cards (not release blockers; #40 is listed in §2)
- #57 A03 convert real-library audit (owner, device-only, read-only).
- #353 Windows nvenc CRF->cq calibration; #354 macOS videotoolbox CRF->q:v calibration (owner,
  protocols in `plan/research/CALIB-FOLLOWUP-299.md`).
- #40 P03 consolidate real-library audit: blocks v1.0.0 (owner decision 2026-12-20).

## 4. Post-backlog (owner order 2026-12-19)
- With issues/PRs at zero outside owner/device cards, keep a continuous loop: review code for
  real bugs/risks/opportunities (open an issue with evidence, fix via PR + review) and research
  references (equivalent projects/tools/patterns) to make the application as good as possible.
  The loop is active; new findings become issues + PRs.
- The loop stops only when the owner says so; claude models only as reviewer/spot-check, never to
  code or run evals.
