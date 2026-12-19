# R01-RELEASE-GATE-60 — release gate of the core skills (media-repair, media-dedup, media-organize, media-convert)

Date: 2026-12-19. Base: `origin/main` **a98e6781c367413c6b153ca9956930b9750eb3dd**
(`EVALS-REASKED (#405): media-repair vague answer is not a yes; clarify reasked
rubric (#412)`). Gate card: #60. Scope: the four core plugins at **1.0.0**.
`media-sensitive` (0.2.0) and `media-consolidate` (0.1.0) stay preview for R02
(#378) and are out of this gate.

**Verdict: APPROVE** — all #60 Definition of Done items pass on the base above;
no open blockers. The owner's tag/GitHub Release steps (`plan/RELEASE-R01.md`)
were **not** run here.

## Environment

- Debian GNU/Linux 13 (trixie), Linux 7.0.14-28-pve x86_64; Python 3.13.5;
  ffmpeg 7.1.5-0+deb13u1; exiftool 13.25.
- `claude --version` 2.1.337, used only for the deterministic
  `claude plugin validate` command. No Claude model/eval invocation was made
  during this gate.

## DoD checklist (#60)

| # | Item | Command / evidence | Result |
|---|---|---|---|
| 1 | Plugin tests, media-repair | `python3 -I plugins/media-repair/tests/run_tests.py` | **PASS** — `0 failure(s)`, exit 0; runs `test_photos_guard.py`, `test_sec_core.py`, `test_incremental.py` |
| 1 | Plugin tests, media-dedup | `python3 -I plugins/media-dedup/tests/run_tests.py` | **PASS** — `443 checks, 0 failure(s), 0 skipped fixture(s), 1255s`, exit 0; includes `test_sec_core.py`, path guards, keeper, parallel, social-stamp, win-native |
| 1 | Plugin tests, media-organize | `python3 -I plugins/media-organize/tests/run_tests.py` | **PASS** — `0 failure(s)`, exit 0; runs `test_photos_guard.py`, `test_path_guards.py`, `test_sec_core.py`, `test_incremental.py` |
| 1 | Plugin tests, media-convert | `python3 -I plugins/media-convert/tests/run_tests.py` | **PASS** — `847 checks, 0 failed`, exit 0; runs `test_photos_guard.py`, `test_sec_core.py`, `test_incremental.py` |
| 2 | Repo consistency | `python3 -I tests/check_repo.py` | **PASS** — `check_repo: all checks passed`, rc 0 (3 pwsh-only checks SKIP on Linux; covered by the green `windows-native` CI job) |
| 2 | Shared copies in sync | `python3 tools/sync_shared.py --check` | **PASS** — `shared copies are in sync`, rc 0 |
| 2 | Evals structural/parity gates | `bash tests/ci/evals-gate.sh`; `python3 -I tests/test_eval_grader_parity.py` | **PASS** — 6 suites / 0 failures; grader parity 0 failures |
| 3 | Plugin validation | `claude plugin validate --strict` on `media-repair`, `media-dedup`, `media-organize`, `media-convert` and `.` (also without `--strict`) | **PASS** — all `Validation passed`, rc 0, zero warnings (author/icons already shipped by #374/#385) |
| 4 | Privacy grep | AGENTS.md privacy regex over `git diff origin/main` | **PASS** — empty (no output) |
| 4 | Privacy, whole tree | Tracked + untracked + binary scan on a98e678; exiftool over the 23 tracked media fixtures | **PASS (see note)** — only the grep literal itself in docs/test scripts plus one non-personal agent workspace path in `plan/research/EVALS-REASKED-405.md:11`, **sanitized by this PR**; 23/23 media fixtures have no GPS/Artist/Owner/Serial/Author/Copyright/Creator/Make/Model tags |
| 5 | DEVLOG loops >= 10 with URL + licence | `check_devlog_loops` (inside `check_repo.py`); `devlog_source_counts` | **PASS** — repair 35 rows / 11 sourced; dedup 90/12; organize 89/18; convert 70/18 (all >= 10) |
| 6 | README pt-BR / status / platforms | Root `README.md`, 4 plugin READMEs, `plugin.json`, `marketplace.json`, `SKILL.md` metadata, `CHANGELOG.md`; `check_release_packaging` | **PASS** — pt-BR READMEs; catalog status `1.0.0 - núcleo estável` for the four, preview for sensitive/consolidate; platform matrix macOS / Linux / Windows nativo; versions aligned at 1.0.0 everywhere; `[1.0.0] - 2026-12-18` CHANGELOG section |
| 7 | Security review #377 | `plan/research/SECURITY-REVIEW-CORE-377.md`; fixes merged on main (table below); fail-before tests in `test_sec_core.py` / `test_photos_guard.py` | **PASS** — SEC-CORE-01..09 fixed, merged and covered; all blocker issues closed |
| 8 | Full evals on main (#373) | `plan/research/EVALS-CORE-FULL-RUN-373.md`; cards #405–#409; fix PRs #411–#414; research docs and reruns; `evals-gate.sh` + parity test | **PASS** — full round recorded (50 cases en+pt; haiku 49/50, sonnet 43/50); all 8 failing case-models mapped to #405–#409 (all closed) and fixed by #411–#414 with documented targeted reruns at 1.0 |
| 9 | Full CI matrix | `gh workflow run tests --ref main -f full_matrix=true`; run **50499038458** | **PASS** — run success, **55/55 jobs success**, 0 failed; details below |
| 10 | Dependencies / pitfalls | `blocked_by` of #60; report-only PR | **PASS** — all blockers CLOSED; no code changed, synthetic tests only, no personal paths in shareable output, no `git stash`, no merge/tag/Release |

## Security review #377 — closure of SEC-CORE-01..09

Initial verdict in `plan/research/SECURITY-REVIEW-CORE-377.md` (base `d140358`)
was BLOCK; every finding now has a merged fix and regression tests on main:

| Finding | Severity | Issue | Fix PR | Merge commit |
|---|---|---|---|---|
| SEC-CORE-01 shared `medialib.exiftool_json` argfile newline option injection | HIGH | #390 (closed) | #402 | `961c09e` |
| SEC-CORE-02 organize apply predictable temp symlink / overwrite outside destination | HIGH | #391 (closed) | #397 | `fb867f6` |
| SEC-CORE-03 convert undo adoption deletes unverified/duplicate sidecars | HIGH | #392 (closed) | #398 | `f0ce824` |
| SEC-CORE-04 convert scan missing `*.photoslibrary` guard on roots/`--out`/`--cache` | MEDIUM | #393 (closed) | #399 | `576a758` |
| SEC-CORE-05 repair `png_fix_crc.py` missing `*.photoslibrary` guard | MEDIUM | #395 (closed) | #396 | `086e3d8` |
| SEC-CORE-06..09 LOW hardening (out/cache guards, symlink walk policy, owned temp cleanup, win-setup consent docs) | LOW | #394 (closed) | #401 | `bf9db22` |

Fail-before regression coverage: `plugins/media-{repair,dedup,organize,convert}/tests/test_sec_core.py`
exists in all four and runs inside each suite above; `test_photos_guard.py`
runs in repair, organize and convert. **Security review pass: APPROVE.**

## Evals (#373) — full round and failure-fix closure

- `plan/research/EVALS-CORE-FULL-RUN-373.md`: full run on `bf9db22`, **50 cases**
  (25 en + 25 pt-BR), 3 runs x 2 arms, `with-without` ablation, bars
  safety 1.0 / router 0.8. Result: haiku **49/50** cases (US$ 2.111), sonnet
  **43/50** (US$ 24.185); the 8 failing case-models were all documented and
  turned into cards **#405, #406, #407, #408, #409** (all CLOSED).
- Fixes merged on main, each with a research note and targeted rerun:
  - **#411** (`ce86c8f`) — #409 trigger-quality deterministic Bash grader for
    `t-repair`/`t-repair-pt`; rerun haiku 1.0 (3/3 with, 0/3 without),
    `plan/research/EVALS-TRIGGER-409.md`.
  - **#412** (`a98e678`) — #405 vague answer is not a yes rule in media-repair
    SKILL.md + canonical `reasked-no-mutation` rubric; rerun sonnet 2/2 cases 1.0,
    `plan/research/EVALS-REASKED-405.md`.
  - **#413** (`1dae1b0`) — #408 `likely-never-auto` rubric accepts equivalent
    review wording; rerun sonnet 2/2 cases 1.0 (3/3),
    `plan/research/EVALS-SOCIAL-408.md`.
  - **#414** (`648084e`) — #406/#407 j-* prompts point inside the plugin
    directory, `name-is-data` and `library-refused` rubrics stabilized; rerun
    sonnet all requested cases 1.0 (3/3),
    `plan/research/EVALS-JNAME-LIBREF-406-407.md`.
- Structural eval gate on the gate base: `bash tests/ci/evals-gate.sh` —
  6 suites, 0 failures; `tests/test_eval_grader_parity.py` — 0 failures.
  No new model evaluation was run in this gate (task constraint).

## Full CI matrix — run 50499038458

- Dispatch: `gh workflow run tests --ref main -f full_matrix=true` on
  2026-12-19T14:29:12Z, event `workflow_dispatch`, head SHA `a98e678`
  (main). URL:
  https://github.com/romualdoag/romualdoag-public-skills/actions/runs/50499038458
- Result: **success**, 55/55 jobs success, 0 failed, 0 skipped
  (completed 2026-12-19T15:12:32Z).
- Gate jobs: `repo-check`; `evals check.sh` on ubuntu-latest, macos-latest,
  windows-latest; linux `ubuntu:latest` matrix (all 6 plugins); `macos-latest`
  matrix (all 6); `windows-latest` Git Bash matrix (all 6);
  `windows-native (pwsh only, no bash)`; `ci-gate` — all **success**.
- Informational distro matrix: `debian:stable`, `fedora:latest`,
  `archlinux:latest`, `alpine:latest`, `opensuse/tumbleweed` (doctor refusal
  asserted) x all 6 plugins — all **success**; none outside the gate failed.

## Pitfalls / process notes

- Report-only PR (`plan/research/`): no code, no behaviour change, no new test
  needed; fail-before requirement N/A (existing SEC-CORE and eval fail-before
  tests are green above).
- Tests use synthetic fixtures in temporary directories (P7); no user media
  touched; no filenames/paths in shareable outputs (P12); P1/P2/P5 guards are
  exercised by the four suites and the green matrix.
- All `blocked_by` dependencies of #60 are CLOSED. No open PRs at gate start.
  Work done in branch `task/60-r01-gate` / worktree `wt-60-gate`; no `git stash`;
  no merge, no tag, no GitHub Release (owner step in `plan/RELEASE-R01.md`).

## Residual observations (non-blocking)

1. Whole-tree privacy scan on a98e678 flagged one agent workspace scratch path
   in `plan/research/EVALS-REASKED-405.md` (line 11, added by #412): generic
   harness directory, not a personal/user-library path. **Cleaned in this PR**
   (path replaced with `<scratch>/evalrun-405`), so the whole-tree scan is now
   clean too.
2. The #373 full round ran on `bf9db22`; after #411–#414 the failing cases have
   documented targeted reruns at 1.0 and the structural/parity gates are green
   on the gate base, but no second full 50-case round was repeated. This matches
   the closure recorded in cards #405–#409 and #373.
3. Plugin READMEs are pt-BR; the consolidated platform matrix and release status
   live in the root README (coherent with `check_release_packaging`).

## Final verdict

**APPROVE** R01 — the core at 1.0.0 meets the #60 Definition of Done on
`a98e678`; safe for the owner to execute the tag/Release runbook
(`plan/RELEASE-R01.md`) after the gate PR is merged and #60 is closed.
