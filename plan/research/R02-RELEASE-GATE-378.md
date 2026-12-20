# R02-RELEASE-GATE-378 — release gate of the second launch (media-sensitive, media-consolidate)

Date: 2026-12-19. Base: `origin/main` **81c796d9ae88b9e6b1a01349dda7986e532642c7**
(`POOL-ORPHANS-WIN (#445): workers do pool saem quando o processo pai morre (#447)`).
Gate card: #378. Scope: `media-sensitive` and `media-consolidate` at **1.0.0**
(same checklist as R01 #60; core plugins already approved in
`plan/research/R01-RELEASE-GATE-60.md`).

**Verdict at gate time (2026-12-19): BLOCK** — every R02 technical gate passes on the base above
(suites, repo gates, validation, privacy, DEVLOG, security fixes and the full
55/55 CI matrix are green), but the owner declared a new blocker on this
card while the gate was running: **#450** (`CONVERT-FFMPEG-ORPHAN`, OPEN,
media-convert: ffmpeg outlives a killed `apply.py` and `undo.py` hides the
temp it cannot remove; "recommended before v1.0.0"). The release stays
blocked until #450 is fixed/merged on main and a fresh gate + full matrix runs
on that commit. The owner's decisions still open in #40 (does P03 block?) and
#449 (single `v1.0.0` scope: core-first A vs six-together B) are also
recorded below; this PR uses `Refs #378` (not `Closes`) so #378 stays open
until the owner decides.
Full behavioural evals remain suspended by the owner's order (no Claude
model/eval invocation was made in this gate; only the free `evals/check.sh`
gate and the deterministic `claude plugin validate` CLI check ran).

**Current verdict (final refresh 2026-12-20, base `c17a000`): PASS técnico**
— all R02 technical gates are green on the current main and #450 is fixed
(#452); see the final addendum at the end. Pending owner decisions: #449
(single v1.0.0 scope), #40 (P03), full behavioural evals (suspended); #518
(dedup forkserver noise) remains open. `Refs #378` (not `Closes`).

## Environment

- Debian GNU/Linux 13 (trixie), Linux 7.0.14-28-pve x86_64; Python 3.13.5;
  ffmpeg 7.1.5-0+deb13u1; exiftool 13.25.
- `claude --version` 2.1.337, used only for the deterministic
  `claude plugin validate --strict` command (no model invocation).

## DoD checklist (#378, same pattern as #60)

| # | Item | Command / evidence | Result |
|---|---|---|---|
| 1 | Plugin tests, media-sensitive | `python3 -I plugins/media-sensitive/tests/run_tests.py` | **PASS** — `645 passed, 0 failed`, exit 0; includes `sec_r02_tests` (20 checks for SEC-R02-01..03), `test_photos_guard.py`, `test_incremental.py` |
| 1 | Plugin tests, media-consolidate | `python3 -I plugins/media-consolidate/tests/run_tests.py` | **PASS** — `checks: 501, failures: 0`, exit 0; includes `test_sec_r02_04_photos_guard`, `test_sec_r02_04_walk_links`, `test_sec_r02_05_init_containment`, `test_privacy_shareable`, `test_lock_no_hostname`, `test_harden2.py`, `test_win_native.py`, `test_doctor.py`, `test_install.py` |
| 2 | Repo consistency | `python3 -I tests/check_repo.py` | **PASS** — `check_repo: all checks passed`, rc 0 (3 pwsh-only checks SKIP on Linux; covered by the green `windows-native` CI job) |
| 2 | Shared copies in sync | `python3 tools/sync_shared.py --check` | **PASS** — `shared copies are in sync`, rc 0 |
| 2 | Evals structural/parity gates | `bash plugins/media-sensitive/evals/check.sh`; `bash plugins/media-consolidate/evals/check.sh`; `bash tests/ci/evals-gate.sh`; `python3 -I tests/test_eval_grader_parity.py` | **PASS** — sensitive 7 checks ok, consolidate 6 checks ok, 6 suites / 0 failures, grader parity 0 failures |
| 3 | Plugin validation | `claude plugin validate --strict` on `media-sensitive`, `media-consolidate` and `.` | **PASS** — all `Validation passed`, rc 0, zero warnings |
| 4 | Privacy grep | AGENTS.md privacy regex over `git diff origin/main` | **PASS** — empty (no output) |
| 4 | Privacy, whole tree | Tracked + untracked scan on 81c796d; exiftool over the media fixtures | **PASS** — only the grep literal itself in docs/check scripts (`AGENTS.md`, `plan/SKILL-EVALS-SPEC.md`, `*.evals/check.sh`, PR template); 8 tracked media fixtures (JPG/MOV/HEIC) + 2 plugin icons have no GPS/Artist/OwnerName/SerialNumber/Author/Copyright/Creator/Make/Model/Software tags |
| 5 | DEVLOG loops >= 10 with URL + licence | `check_devlog_loops` (inside `check_repo.py`); `devlog_source_counts` | **PASS** — sensitive 86 rows / 17 sourced; consolidate 45 rows / 15 sourced (both >= 10) |
| 6 | README pt-BR / status / versions | Root `README.md`, 2 plugin READMEs, `plugin.json`, `marketplace.json`, `SKILL.md` metadata, `CHANGELOG.md`; `check_release_packaging` | **PASS (state at 81c796d)** — pt-BR READMEs; catalog rows `1.0.0 - 2º lançamento (R02)`; plugin.json = marketplace = SKILL.md metadata = README = CHANGELOG = script `VERSION` constants = `1.0.0`; `[1.0.0] - 2026-12-19` CHANGELOG with `### Segundo lançamento (R02)`; icons present. **#449 is open**: `plan/RELEASE-R01.md` still describes core-only `v1.0.0` (sensitive 0.2.0 / consolidate 0.1.0 preview); the owner's A/B choice can change all of this |
| 7 | Security review #430 | `plan/research/SECURITY-REVIEW-R02-430.md`; fixes merged on main (table below); fail-before tests in `tests/run_tests.py` | **PASS** — SEC-R02-01..06 fixed, merged and covered; #429 (hostname, SEC-R02-11) fixed too; all blocker issues closed; LOW SEC-R02-07..10 remain recorded as non-blocking |
| 8 | Full evals on main | owner decision 2026-12-19 | **SUSPENDED by owner order** — no Claude haiku/sonnet model/eval run was made; free structural/parity gates are green above |
| 9 | Full CI matrix | `gh workflow run tests --ref main -f full_matrix=true`; run **50550506906** | **PASS** — run success, **55/55 jobs success**, 0 failed, 0 skipped; details below |
| 10 | Dependencies / pitfalls | `blocked_by` of #378; report-only PR | **BLOCK — owner-declared blocker #450 OPEN**; owner decisions #40 and #449 OPEN — no code changed, synthetic tests only, no personal paths in shareable output, no `git stash`, no merge/tag/Release |

## Security review #430 — closure of SEC-R02-01..06 (and #429)

Initial verdict in `plan/research/SECURITY-REVIEW-R02-430.md` (base `bee9603`)
was BLOCK. Every blocking finding now has a merged fix and fail-before
regression coverage on main:

| Finding | Severity | Issue | Fix PR | Merge commit |
|---|---|---|---|---|
| SEC-R02-01 sensitive `apply.py` lexical `is_under` / `--reference` alias | HIGH | #434 (closed) | #442 | `e6198d9` |
| SEC-R02-02 sensitive `scan.py` `--out`/`--cache`/`--state-file` inside `*.photoslibrary`; symlink walk | MEDIUM | #435 (closed) | #442 | `e6198d9` |
| SEC-R02-03 sensitive `fetch_models.py` predictable `.part` symlink overwrite | HIGH | #436 (closed) | #442 | `e6198d9` |
| SEC-R02-04 consolidate lexical `photos_hit`, STATE before Photos guard, symlink aliases | HIGH | #437 (closed) | #443 | `a6eb83f` |
| SEC-R02-05 consolidate `init` lexical containment accepts `--dest` inside source via symlink | MEDIUM | #438 (closed) | #443 | `a6eb83f` |
| SEC-R02-06 consolidate `report --shareable` leaks free-form `skip_reason` (P12) | MEDIUM | #439 (closed) | #443 | `a6eb83f` |
| SEC-R02-11 consolidate lock hostname (tracked in #429) | LOW | #429 (closed) | #432 | `6734121` |

Evidence on 81c796d:

- SEC-R02-01: `apply.py:80-84` `is_under` delegates to `ml.path_inside`
  (realpath + NFC + casefold); fail-before tests `sec_r02_tests` (#434: 4 checks).
- SEC-R02-02: `scan.py` calls `ml.refuse_if_photos_library` on `--out`
  (`:1349`), `--cache` (`:1351`), `--state-file` (`:1353`, `:1570`); `walk()`
  uses `ml.walk_dirs` + `ml.link_kind`/`lstat` (`:351-361`); fail-before (#435:
  7 checks).
- SEC-R02-03: `fetch_models.py:98-124` refuses `lexists(dest + ".part")`,
  creates a unique hidden temp with `O_CREAT|O_EXCL|O_WRONLY` (plus
  `O_NOFOLLOW`/`O_BINARY` where available) and aborts the stream past the pinned
  size; fail-before (#436: 8 checks).
- SEC-R02-04: `photos_hit` (`consolidate.py:442-447`) delegates to
  `ml.photos_library_hit`; `state`/`source`/`dest`/`work`/`reference` checked
  before any `makedirs`/lock (`:2764-2774`); walk uses `_walk_dirs` /
  `_refuse_link_root`; fail-before `test_sec_r02_04_photos_guard` +
  `test_sec_r02_04_walk_links`.
- SEC-R02-05: `_norm_path_key`/`_path_inside` (`:380-396`) used for every
  `init` containment pair (`:2818-2853`); fail-before
  `test_sec_r02_05_init_containment`.
- SEC-R02-06: `shareable_report` (`:3318-3360`) is an allowlist of status +
  counts; free-form `skip_reason` only in the non-shareable report (`:3361`);
  fail-before `test_privacy_shareable`.
- SEC-R02-11 / #429: no `gethostname` left in `consolidate.py`; lock stores only
  `pid` + `started`; `test_lock_no_hostname`; old locks with extra fields still
  parsed by pid.
- Supporting merges after #443: #448 (`9a058d1`, t5c canonical realpath compare
  in macOS/Windows) and #446/#447 (`68e73a9`, `81c796d`, repair wording and
  pool orphan exits).

### Lower-severity findings (status on 81c796d → all fixed by 2026-12-20)

| Finding | Severity | Status |
|---|---|---|
| SEC-R02-07 sensitive `undo.py` fixed-suffix temp cleanup without ownership proof | LOW | **FIXED** by #493 (PR #515) — `apply.py` uses a unique tokenized temp recorded in `pending`; `undo.py` removes only the registered regular temp (legacy fixed suffix preserved and reported) |
| SEC-R02-08 consolidate intake `*.consolidate-part` predictable temp and sweep | LOW | **FIXED** by #492 (PR #514) — hidden unique tokenized `.consolidate-<16hex>.part` (`O_EXCL`/`O_NOFOLLOW`, 0600) registered in `pending.jsonl`; pre-apply sweep removes only registered owned regular temps |
| SEC-R02-09 consolidate doctor `required_ok=true` with zero tools when bash is missing + native-Windows docs gap | LOW | **FIXED** by #495 (PR #514) — `doctor --json` fails closed (`required_ok=false`, exit 1) when the tool report is missing/empty; native-Windows path documented |
| SEC-R02-10 sensitive native-Windows setup docs omit ask-before gate; unpinned `numpy`/`tzdata` | LOW | **FIXED** by #497 (PR #514) — `SKILL.md` + quickstarts require `win-setup.ps1 -VerifyOnly` first and an explicit ask-before-yes; `Numpy-Pin`/`Tzdata-Pin` used in install and GPU rollback |
| SEC-R02-11 consolidate lock hostname | LOW | **FIXED** by #432 (`6734121`, #429 closed) — see above |

At gate time (81c796d) no issue was opened for the remaining LOW items: the
security review classified them as non-blocking hardening and the gate found no
failure. They were later fixed on main (#493/#492/#495/#497, PRs #515/#514);
see the 2026-12-20 addendum.

## Full CI matrix — run 50550506906

- Dispatch: `gh workflow run tests --ref main -f full_matrix=true` on
  2026-12-19T22:54:42Z, event `workflow_dispatch`, head SHA `81c796d`
  (main). URL:
  https://github.com/romualdoag/romualdoag-public-skills/actions/runs/50550506906
- Result: **success**, 55/55 jobs success, 0 failed, 0 skipped
  (completed 2026-12-19T23:24:42Z, ~30 min).
- Gate jobs: `repo-check`; `evals check.sh` on ubuntu-latest, macos-latest,
  windows-latest; linux `ubuntu:latest` matrix (all 6 plugins);
  `macos-latest` matrix (all 6); `windows-latest` Git Bash matrix (all 6);
  `windows-native (pwsh only, no bash)`; `ci-gate` — all **success**.
- Informational distro matrix: `debian:stable`, `fedora:latest`,
  `archlinux:latest`, `alpine:latest`, `opensuse/tumbleweed` x all 6 plugins —
  all **success**; none outside the gate failed.

## Owner-declared blocker — #450 (CONVERT-FFMPEG-ORPHAN)

- Owner comment on #378 (2026-12-19T23:07:44Z, while this gate was running):
  "New blocker: #450." Issue **#450** is OPEN (tier L, lane:convert,
  media-convert): after a killed `apply.py`, ffmpeg children keep encoding
  (`--jobs 1` and `--jobs 2`, native Windows evidence) and `undo.py`
  `_sweep_encode_tmps` ignores `OSError`, reports a clean undo and leaves
  hidden `.mcv-*.tmp.mp4` files behind; a later undo does not revisit them.
  The issue says "Recommended before v1.0.0: it is in a core skill and the
  undo message is wrong."
- The R02 suites and the 55/55 matrix on 81c796d do not exercise this
  scenario (green matrix is not proof against an untested defect, P17). No
  duplicate issue was opened by this gate: the owner already opened #450.
- To unblock: fix #450, merge on main, rerun the affected suites + full matrix
  on the new main SHA and update this report.

## Pending owner decisions / residuals

1. **#40 (P03 real-library audit)** — OPEN. #378 DoD asks the owner to decide
   whether P03 blocks this launch. Not run here (read-only audit on the owner's
   device; synthetic fixtures only in this gate).
2. **#449 (RELEASE-SCOPE)** — OPEN. Options: **A** core-first (return the two
   plugins to preview versions, tag `v1.0.0` for the core, R02 later as
   `v1.1.0`) or **B** all six together (close #378 first, rewrite the R01
   runbook to six plugins, single `v1.0.0`). At the tested SHA `81c796d`,
   `README.md`, `CHANGELOG.md`, `plugin.json`, `marketplace.json` and
   `SKILL.md` metadata are all aligned at `1.0.0` for the six skills, while
   `plan/RELEASE-R01.md` still describes core-only `v1.0.0` with sensitive
   `0.2.0` / consolidate `0.1.0` preview. Whichever option the owner picks, a
   docs/version follow-up PR is needed; nothing was changed by this gate.
3. **Full behavioural evals** — suspended by the owner's order on 2026-12-19;
   only the free structural gates (`evals/check.sh`, `evals-gate.sh`, grader
   parity) ran. No Claude model/eval invocation was made in this gate.
4. **Tag / GitHub Release** — not created; the runbook is `plan/RELEASE-R02.md`
   and the tag scheme is an owner decision at #378 closure. This PR does not
   merge itself and does not close #378 (`Refs #378`).

## Pitfalls / process notes

- Report-only PR (`plan/research/`): no code, no behaviour change, no new test
  needed; fail-before requirement N/A (existing SEC-R02 and eval fail-before
  tests are green above).
- Tests use synthetic fixtures in temporary directories (P7); no user media
  touched; no filenames/paths in shareable outputs (P12); P1/P2/P3/P5 guards
  are exercised by the two suites and the green matrix.
- No open PRs at gate start; work done in branch `task/378-r02-gate` / worktree
  `wt-378-gate`; no `git stash`; no merge, no tag, no GitHub Release, no
  comments on issues.

## Addendum 2026-12-19 (post-gate unblock)

- **#450 fixed**: #452 (`2909d5a`, `CONVERT-FFMPEG-ORPHAN`) merged on main —
  undo refuses (exit 1) while an owned encode temp is still locked (intention
  kept open; later undo removes it and exits 0), and the encoder child is tied
  to its parent (Windows Job Object kill-on-close; POSIX worker watchdog kills
  before `os._exit`; Linux serial `PR_SET_PDEATHSIG`, resolved before the
  Popen). Review fix applied: fork-safe PDEATHSIG preexec; documented gaps
  (macOS serial, SIGKILLed worker).
- **#453** (`1df0534`, test-only): `test_win_native.py::_process_table()`
  reads `/proc/<pid>/stat` first (minimal fedora/alpine images have no `ps`);
  `run_tests.py` prints the unittest stderr on failure.
- **Fresh full matrix on the new base**: `workflow_dispatch full_matrix=true`
  run **50570724692** on `1df0534` — **55/55 jobs success**. First pass had
  three non-gate failures (media-dedup on debian:stable: known flake
  `test_sigint_is_clean_and_resumable`; media-sensitive and media-organize on
  opensuse/tumbleweed: upstream `zypper` repo refresh error before any test);
  `gh run rerun --failed` finished green.
- **Verdict after addendum**: all R02 technical gates PASS on `1df0534`; the
  gate stays **pending owner decisions** #449 (v1.0.0 scope A/B), #40 (P03)
  and the suspended full behavioural evals. #378 remains open.

## Addendum 2026-12-20 (final refresh on the current main)

- **Base**: `origin/main` **c17a00084b645c119b210e29cb92dd7cbae1e4a9**
  (`EVALS-491-498: trigger-quality determinístico, Grep p-lib, STOP s-pare,
  check.sh ancorado/pt-BR (#491 #494 #496 #498) (#511)`); 16 commits after
  `1df0534` (merged PRs `#454`, `#483–#490`, `#511–#517`: review/security
  fixes, perf, evals, docs, CI; 166 files changed, +9339/−1181). There were
  no open PRs during the refresh; `#518` has no PR (remains open, see below).
- **Local gates on `c17a000`** (all green):
  - `python3 -I plugins/media-sensitive/tests/run_tests.py`: **689 passed,
    0 failed**, exit 0 (was 645; adds SEC-R02-07 `undo_tmp_ownership_tests`,
    SEC-R02-10 `sec_r02_10_tests`, Takeout matcher index checks).
  - `python3 -I plugins/media-consolidate/tests/run_tests.py`: **checks: 554,
    failures: 0**, exit 0 (was 501; adds SEC-R02-08/09 tests, intake rehash).
  - `python3 -I tests/check_repo.py`: `check_repo: all checks passed`, rc 0
    (3 pwsh-only SKIP on Linux; covered by the green `windows-native` job).
  - `python3 tools/sync_shared.py --check`: `shared copies are in sync`, rc 0.
  - Evals structural gates: `media-sensitive/evals/check.sh` 7 checks ok,
    `media-consolidate/evals/check.sh` 6 checks ok, `tests/ci/evals-gate.sh`
    `6 suites, 0 failure(s)`, `tests/test_eval_grader_parity.py`
    `0 failure(s)`.
  - `claude plugin validate --strict` on `.`, `media-sensitive` and
    `media-consolidate`: `Validation passed`, rc 0, zero warnings.
  - Privacy: `git diff origin/main` grep empty; whole-tree scan only the grep
    literal itself (`AGENTS.md`, PR template, `plan/SKILL-EVALS-SPEC.md`,
    6 × `evals/check.sh`); exiftool over 22 tracked media fixtures + 6 plugin
    icons (28 files): no GPS/Artist/OwnerName/SerialNumber/Author/Copyright/
    Creator/Make/Model/Software tags.
  - DEVLOG: sensitive 91 rows / 17 sourced; consolidate 48 / 17 (both >= 10).
  - Packaging at 1.0.0 aligned: `plugin.json`, `marketplace.json`, `SKILL.md`
    metadata, README, `CHANGELOG.md` (`[1.0.0] - 2026-12-19`). `#449` is
    still open: `plan/RELEASE-R01.md` still describes core-only `v1.0.0`
    (sensitive 0.2.0 / consolidate 0.1.0 preview) while README/catalog show
    the six skills at 1.0.0.
- **Security review #430 — all SEC-R02-01..11 closed**: 01–06 and 11/#429
  fixed earlier (table above); residual LOWs fixed on main — SEC-R02-07 by
  #493 (PR #515), SEC-R02-08 by #492, SEC-R02-09 by #495, SEC-R02-10 by #497
  (all three in PR #514); every one of those issues is CLOSED. No blocking
  finding remains.
- **CI on the final head** — push run **50638268067** on `main` / `c17a000`,
  event `push` (created 2026-12-20T14:35:33Z, completed 2026-12-20T15:03:06Z,
  ~28 min):
  https://github.com/romualdoag/romualdoag-public-skills/actions/runs/50638268067
  — **success, 25/25 jobs success**, 0 failed, 0 skipped: `detect`,
  `repo-check`, `evals check.sh` × ubuntu/macos/windows, linux `ubuntu:latest`
  × all 6 plugins, `macos-latest` × all 6, `windows-latest` (Git Bash) × all
  6, `windows-native (pwsh only, no bash)` and `ci-gate`. The last full distro
  matrix remains run **50570724692** (`55/55` on `1df0534`, addendum above);
  on `c17a000` the push run covers the whole gate scope (all six plugins on
  all three OSes + native Windows) and is green; the extra distro images
  (debian/fedora/arch/alpine/opensuse) were not re-dispatched in this refresh.
- **Known residual flake**: #518 (`DEDUP-FORKSERVER-NOISE`, OPEN) — Ctrl+C in
  `media-dedup` on Linux/Python 3.14 can print a forkserver traceback
  (`test_sigint_is_clean_and_resumable`); not hit in run 50638268067, no
  data-loss impact, fix proposal in the issue.
- **Final verdict (2026-12-20)**: **PASS técnico** on `c17a000` — R02
  technical gates (suites, repo checks, shared sync, evals structural,
  validation, privacy, DEVLOG, security, CI) are all green and `#450` is
  fixed (#452). The gate stays **pending owner decisions**: #449 (single
  v1.0.0 scope A/B), #40 (P03 real-library audit) and the full behavioural
  evals (suspended by the owner's order; no Claude model/eval run was made).
  #518 stays open as a known non-blocking flake. #378 remains open; this PR
  uses `Refs #378` (not `Closes`). No code changed, no merge/tag/Release, no
  `git stash`, no comments on issues.
