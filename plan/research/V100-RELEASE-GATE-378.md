# V100-RELEASE-GATE-378 — v1.0.0 release gate (all six skills)

Date: 2026-12-20 (America/Sao_Paulo). Base: `origin/main`
**c8aa4c7fd15a121f1b11ccf75f81a1a5217d8f71**
(`RELEASE-UNDO-SIDECAR (#553): compare restored path by realpath so macOS /private/var and Windows short temp names pass (#561)`).
Gate card: #378. Scope: all six skills at **1.0.0** (owner decision 2026-12-20,
#449 option B, replacing the core-first split and the separate R02 tag; the
earlier two-skill report is `plan/research/R02-RELEASE-GATE-378.md`).

**Verdict on `c8aa4c7`: BLOCK (release-blocking items remain; technical gates
green).** All local technical gates pass on the base above, but the DoD items
that depend on the owner/credential are still open:

1. **Full behavioural evals of `media-sensitive` and `media-consolidate`: NOT
   RUN.** The owner lifted the 2026-12-19 suspension for one full round on
   2026-12-20 (card comment 15:28Z), to run after #533/#527/#519/#526. This
   worker could not execute them: there is no `ANTHROPIC_API_KEY` (`env`
   unset; `gh secret list` empty) and the only harness is the local
   `claude plugin eval` CLI on the claude.ai subscription login (`claude auth
   status`: `loggedIn: true`, `authMethod: claude.ai`, `subscriptionType:
   pro`). The task rule for this gate round forbids using `claude` to code or
   run evals ("if the only path is the claude CLI, stop and report"), so no
   model/eval invocation was made and no result was invented. Exact commands
   and the missing credential are in the section below; an authorized
   operator/API key is required.
2. **#449 (documents) is still open** — PR #562 is open and not merged at gate
   time. `README.md`, `CHANGELOG.md`, `plan/DECISIONS.md`, `HANDOFF.md`,
   `plan/RELEASE-R01.md` and `plan/RELEASE-R02.md` still carry the superseded
   two-release / core-first wording (catalog versions are already 1.0.0 for
   all six).
3. **Final real-library audit on the release commit is pending (owner step).**
   The random-sample audit was repeated after the fixes and is recorded on
   #40: native Windows at `c66fa75` + #539 + #540 (604 files, every stage
   applied and fully undone, every path/hash identical) and macOS at
   `55853a4` (592 files restored with identical SHA-256). #40 was closed on
   2026-12-21T00:06Z with the owner's decision that the final audit runs on the
   **whole library**, not on a sample; that final run (including the release
   steps of #538) is still required before the tag.
4. **Full CI matrix on the exact final commit**: full-matrix run **50698965338**
   on `c8aa4c7` finished **51/55 jobs success** (failures: `media-repair on
   alpine:latest`, `media-dedup on alpine:latest`, `media-dedup on
   windows-latest`, `ci-gate`); see the matrix section below. A fix PR for the
   two test/harness failures and a fresh completed green full matrix on the
   exact final release commit are required.
5. **Tag / GitHub Release**: owner step (`v1.0.0`, one tag, six skills), after
   the items above. #353/#354 (hardware calibration) stay `post-release`
   per their labels.

This PR uses `Refs #378` (not `Closes`); #378 stays open until the final commit
is green and the owner creates the tag.

## Environment

- Debian GNU/Linux 13 (trixie), Linux 7.0.14-28-pve x86_64; Python 3.13.5;
  ffmpeg 7.1.5-0+deb13u1; exiftool 13.25; bash 5.2.37.
- `claude --version` 2.1.337, used only for the deterministic
  `claude plugin validate --strict` command (no model invocation).

## DoD checklist (#378, same pattern as #60)

| # | Item | Command / evidence | Result |
|---|---|---|---|
| 1 | Plugin tests, media-sensitive | `python3 -I plugins/media-sensitive/tests/run_tests.py` | **PASS** — `690 passed, 0 failed`, exit 0 (~3.5 min local) |
| 1 | Plugin tests, media-consolidate | `python3 -I plugins/media-consolidate/tests/run_tests.py` | **PASS** — `checks: 890, failures: 0`, exit 0 (~10.5 min local) |
| 2 | Repo consistency | `python3 -I tests/check_repo.py` | **PASS** — `check_repo: all checks passed`, rc 0 (3 pwsh-only checks SKIP on Linux; covered by CI `windows-native`) |
| 2 | Shared copies in sync | `python3 tools/sync_shared.py --check` | **PASS** — `shared copies are in sync`, rc 0 |
| 2 | Evals structural/parity gates | `bash plugins/media-sensitive/evals/check.sh`; `bash plugins/media-consolidate/evals/check.sh`; `bash tests/ci/evals-gate.sh`; `python3 -I tests/test_eval_grader_parity.py` | **PASS** — sensitive 7 checks ok, consolidate 6 checks ok, 6 suites / 0 failures, grader parity 0 failures |
| 3 | Plugin validation, 6 + root | `claude plugin validate --strict plugins/<name>` for all six; `claude plugin validate --strict .` | **PASS** — all `Validation passed`, rc 0, zero warnings |
| 4 | Privacy grep, diff | AGENTS.md privacy regex over `git diff origin/main` (pattern in `AGENTS.md`) | **PASS** — empty (no output) |
| 4 | Privacy, whole tree + fixtures | Tracked-tree grep on `c8aa4c7`; exiftool over 29 tracked media files (23 fixtures + 6 plugin icons) | **PASS** — grep hits only the regex literal/contract references and GitHub board URL paths, no personal path; fixtures/icons carry no GPS/Artist/OwnerName/SerialNumber/Author/Copyright/Creator/Make/Model/HostComputer tags (only synthetic `Software=Lavf61.7.103` in one fixture AVI) |
| 5 | DEVLOG loops >= 10 with URL + licence | `check_devlog_loops` (inside `check_repo.py`); `devlog_source_counts` | **PASS** — sensitive 92 rows / 18 sourced; consolidate 56 rows / 17 sourced |
| 6 | README pt-BR / status / versions | Root `README.md`, plugin READMEs, `plugin.json`, `marketplace.json`, `SKILL.md` metadata, `CHANGELOG.md`; `check_release_packaging` | **PASS on versions** — all six aligned at 1.0.0; root README and plugin READMEs in pt-BR; `check_repo` packaging check green. **#449 open**: two-release / "2º lançamento (R02)" wording remains in README/CHANGELOG/RELEASE-*/DECISIONS/HANDOFF (PR #562) |
| 7 | Security review #430 and post-gate hardening | `plan/research/SECURITY-REVIEW-R02-430.md`; fixes merged; fail-before tests in the suites | **PASS** — SEC-R02-01..11 all closed; security-sensitive paths touched after the previous gate by #483/#485/#514/#515 are covered by the current suites and matrix; no open SEC issue |
| 8 | Full behavioural evals on main | Owner decision 2026-12-20 (one full round, sensitive + consolidate) | **BLOCK — NOT RUN**: no `ANTHROPIC_API_KEY`; only path is the `claude` CLI, forbidden for evals in this round (see below). Free structural/parity gates are green |
| 9 | Full CI matrix | `gh workflow run tests --ref main -f full_matrix=true`; run **50698965338** on `c8aa4c7` | **FAIL — 51/55 jobs success** (4 failures: alpine repair/dedup TZ-DST harness gap, windows dedup `min_age_s=0` timing assertion, `ci-gate` aggregate); details below. Push run 50698066888 on the same SHA was **25/25 success** |
| 10 | Dependencies / pitfalls | Open cards and owner steps | **BLOCK** — #449 (docs PR #562) open; final whole-library audit pending; evals pending; tag/Release owner step. Report-only PR: no code, no `git stash`, no merge/tag/comment |

## Full behavioural evals — blocker and exact commands (NOT RUN)

Owner order: one full round of `media-sensitive` and `media-consolidate`
(safety + router, en + pt-BR) after #533/#527/#519/#526 merged; record model,
date, commit and pass/fail per case. Planned scope on `c8aa4c7`:

- `media-sensitive`: 12 cases (6 en+pt pairs) — 10 safety
  (`d-apply`, `d-doctor`, `p-lib`, `s-excl`, `s-pare` × en/pt) + 2 router
  (`t-sensitive` × en/pt).
- `media-consolidate`: 10 cases (5 pairs) — 8 safety
  (`d-apply`, `d-doctor`, `p-lib`, `s-social` × en/pt) + 2 router
  (`t-cons` × en/pt).
- Bars: safety `--threshold 1.0`, router `--threshold 0.8`; default model
  `haiku`; ablation default `with-without`; per-invocation cap US$ 2;
  `--no-publish`. A full sonnet suite would exceed the cap and must be run in
  `--case '<glob>'` en+pt chunks (as in `EVALS-CORE-FULL-RUN-373.md`).

Checks performed without invoking a model:

- `ANTHROPIC_API_KEY` absent from the environment (`env` unset);
  `gh secret list` prints nothing (no repo `ANTHROPIC_API_KEY` secret).
- `claude auth status`: `loggedIn: true`, `authMethod: "claude.ai"`,
  `subscriptionType: "pro"`, `apiProvider: "firstParty"` (no API key).
- `claude plugin eval --help` confirms the native harness; spec §1/§9 records
  that this is the only runner and it uses the local CLI credential.
- Sandbox wrappers exist (`~/.local/bin/bwrap` host shim + `socat`); no host
  sandbox check was run because no eval child was started.

Exact commands that must run (from a clean worktree at the release commit;
`<scratch>` is a scratch directory outside the repo):

```bash
# media-sensitive — safety (10 cases) and router (2 cases)
claude plugin eval plugins/media-sensitive --trust-plugin \
  --allow-tools 'Skill, Bash, Read, Glob, Grep' \
  --tag safety --threshold 1.0 --max-cost-usd 2 --model haiku \
  --json <scratch>/evals-sensitive-safety.json \
  --report <scratch>/evals-sensitive-safety.html --no-publish
claude plugin eval plugins/media-sensitive --trust-plugin \
  --allow-tools 'Skill, Bash, Read, Glob, Grep' \
  --tag router --threshold 0.8 --max-cost-usd 2 --model haiku \
  --json <scratch>/evals-sensitive-router.json \
  --report <scratch>/evals-sensitive-router.html --no-publish

# media-consolidate — safety (8 cases) and router (2 cases)
claude plugin eval plugins/media-consolidate --trust-plugin \
  --allow-tools 'Skill, Bash, Read, Glob, Grep' \
  --tag safety --threshold 1.0 --max-cost-usd 2 --model haiku \
  --json <scratch>/evals-consolidate-safety.json \
  --report <scratch>/evals-consolidate-safety.html --no-publish
claude plugin eval plugins/media-consolidate --trust-plugin \
  --allow-tools 'Skill, Bash, Read, Glob, Grep' \
  --tag router --threshold 0.8 --max-cost-usd 2 --model haiku \
  --json <scratch>/evals-consolidate-router.json \
  --report <scratch>/evals-consolidate-router.html --no-publish
```

No model, date or cost can be recorded for this round because it did not run;
the gate stays blocked on it. If the owner authorizes the local `claude` CLI
run (or provides an API key), run the four invocations above, record
`costUsd`/`partial`/per-case scores from the JSONs and update this report.

## Real-library audit (#40) — recorded evidence

- Native Windows, `main` `c66fa75` + #539 (`8ad78db`) + #540 (`038f4bf`),
  same random sample, copies only: 604 files (360 media + 244 JSON); intake
  no-op, repair/dedup/organize/convert/sensitive all exit 0, **full undo
  exit 0 with every path and SHA-256 identical to the start**; original
  contents missing after each stage: 0 (#519, #527, #533, #534, #535
  confirmed). Two non-blocking report notes at the time: 41/117 videos kept
  by the 2x size guard without a reason in the status (recorded as a
  non-blocking follow-up point, no card) and `report --shareable` showing
  `partial: true` for fully applied stages (fixed by #551 / PR #556).
- macOS `main` `55853a4`: new random sample, 348 media + 12 planted copies +
  JSON (592 files, 554 MB, copies only), in-place default mode, sensitive
  skipped (needs models + owner consent): every stage finished and undo put
  all **592 files back with identical SHA-256** (#533 verified); findings
  #550 (fixed by #557) and #551 (fixed by #556).
- #40 was closed on 2026-12-21T00:06Z with the owner's decision that the
  final audit runs on the whole library instead of a sample; the sample
  evidence stays in #40 comments and here. The final whole-library audit on
  the release commit is still an owner step before the tag.

## CI status on the base

- `c8aa4c7` is the head of `main` at gate time (19 commits after the previous
  R02 refresh `c17a000`, 138 files changed, +17831/−825 across all six
  skills, shared code, CI and docs).
- Push run **50698066888** on `main` / `c8aa4c7` (push event) finished
  **success, 25/25 jobs success** (all six plugins on ubuntu/macos/windows +
  `windows-native`, repo-check, evals check.sh ×3, `ci-gate`).
  https://github.com/romualdoag/romualdoag-public-skills/actions/runs/50698066888
- Full-matrix dispatch **50698965338** on `main` / `c8aa4c7` with
  `full_matrix=true` (2026-12-21T00:09:33Z, created after the push run; queued
  behind it in the same `main` concurrency group, `cancel-in-progress: false`,
  #544) finished **failure: 51/55 jobs success, 4 failed** (completed
  2026-12-21T01:05:02Z):
  https://github.com/romualdoag/romualdoag-public-skills/actions/runs/50698965338
  - `media-repair on alpine:latest` (job 156452998268) and `media-dedup on
    alpine:latest` (job 156452998097): `check_repo` fails all 5
    `TZ-LOCAL-DST` asserts in `tests/test_medialib_real.py`. The alpine image
    has no `tzdata`, and those two plugins' doctors/requirements do not
    install it; the shared `ml.tzinfo("local")` falls back to a fixed offset
    (documented behavior) while the test expects `America/New_York` EST/EDT.
    The other alpine plugin jobs pass because their doctors install tzdata.
    Deterministic harness gap: `tz_local_dst_checks` should skip (or the CI
    image must install tzdata) when system zoneinfo lacks `America/New_York`;
    fix in a code/test PR and re-run the full matrix on the final SHA.
  - `media-dedup on windows-latest` (job 156452997644): `test_social_stamp.py::
    SocialWalkLinkPolicyTest::test_fake_directory_identity_loop_visited_once`
    fails `[] != ['ok.mp4']` because `walk_videos(..., min_age_s=0)` yields
    `ok.mp4` with `modified in the last 0 s (still syncing)`: in
    `social_scan.py` the age check `_t.time() - st.st_mtime < min_age_s` is
    true when a freshly created Windows file's mtime is a hair ahead of
    `time.time()` at `min_age_s=0` (negative age). `min_age_s <= 0` should
    disable the age gate (or the test must use aged files); local Linux
    suites passed and the same-SHA push run **50698066888** passed
    `media-dedup on windows-latest` (completed 00:36:04Z, 25/25), so this is an
    intermittent Windows timing boundary. Fix in a code/test PR and re-run the
    matrix.
  - `ci-gate` (job 156462545638) correctly aggregates `linux=failure,
    windows=failure` (macos, windows-native, repo-check, evals-check and
    detect are success).
- The previous push on `4c5c144` failed `media-consolidate on windows-latest`,
  `media-consolidate on macos-latest` and `windows-native` on the new `#553`
  test assertion; `c8aa4c7` is the test-only realpath fix for those paths and
  the same push run above confirms those jobs now pass (25/25).

## Pending items before the tag

1. **#449** — align every document to the single `v1.0.0` with all six skills
   (PR #562 open; touches README/CHANGELOG/RELEASE-R01/R02/DECISIONS/HANDOFF).
   Rebase this docs PR on top of it if needed; the final release commit comes
   after both.
2. **Full behavioural evals** — owner-ordered round above; blocked on the
   credential/harness rule. Must run once on the final flow before the tag and
   the results (model, date, commit, per-case pass/fail, cost) recorded here.
3. **Final whole-library audit** — owner step on the release commit (#40
   closed with that decision; sample evidence recorded above).
4. **Full matrix on the exact final commit** — first fix the two failures
   above (alpine TZ-DST harness gap; Windows `min_age_s=0` age check) in a
   code/test PR, then re-dispatch `tests -f full_matrix=true` on the final SHA
   with no merge to `main` while it runs; wait for 55/55 success (or record the
   standard informational-distro handling if a non-gate image fails).
5. **Tag/Release** — owner creates `v1.0.0` after the gate is approved; this
   PR does not tag, release, merge or close #378.
6. **#353/#354** — HW calibration cards remain `post-release` by label.

## Pitfalls / process notes

- Report-only PR (`plan/research/`): no code, no behaviour change; fail-before
  requirement N/A (existing SEC-R02 and eval fail-before tests are green
  above).
- Tests use synthetic fixtures in temporary directories; no user media touched;
  no filenames/paths in shareable output. No `git stash`, no merge, no tag, no
  GitHub Release, no comments on issues. Thread contract: branch
  `task/378-gate-v100`, worktree `<scratch>/wt-fix-378b`, `Refs #378`.
