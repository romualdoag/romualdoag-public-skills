# HANDOFF - START HERE (state as of 2026-12-20, main ec53304)

Any agent/model: read this file, then `AGENTS.md` (contract), `plan/DECISIONS.md` (every user
decision, do not re-ask), `plan/ROADMAP.md` (path to R02 and post-backlog), `plan/PITFALLS.md` (mistakes already
made - P1-P18). **Work items (cards) live in GitHub, not in files:** board
https://github.com/users/romualdoag/projects/1 , issues
https://github.com/romualdoag/romualdoag-public-skills/issues (`gh issue view <N>`; if the
Projects-classic GraphQL field fails, use `gh api repos/{owner}/{repo}/issues/<N>`; PR with
`Closes #<N>`). `plan/BACKLOG.md` is only a pointer + snapshot map. The user writes in
Brazilian Portuguese: answer in pt-BR. Code, comments, SKILL.md and plan files: English.

Goal: portable Agent Skills (open `SKILL.md` format) that consolidate several personal photo/video
libraries (Apple Photos exports with `.xmp`, iCloud, Google Takeout, old backups) into one
deduplicated, correctly dated, screened and standardised library. Repo is PUBLIC:
github.com/romualdoag/romualdoag-public-skills.

## 1. Rules agreed with the user (do not re-ask)
- Correct results matter more than runtime/hardware. Thorough checks by default; speed only opt-in.
- User media is READ-ONLY during development. Never write, rename or delete inside a user library.
  Never touch `*.photoslibrary` (enforced in code since X01).
- Plan -> review -> apply -> undo. Never overwrite, never delete by default; journal + SHA-256.
- Never invent data (dates, duplicates, labels). Uncertain -> review list for the user.
- Names `YYYY-MM-DD_HHMMSS.ext` (local capture time), `_NNNN` only on same-second collision; folders `YYYY/`.
- Duplicates: keep the best version, losers to `_duplicados/` quarantine with undo, never deleted.
- Conversion keeps ALL original metadata; Live Photo motion files are never converted.
- Portability (decided 2026-12-18): **macOS, Linux and native Windows for the core** (media-repair,
  media-dedup, media-organize, media-convert); media-sensitive and media-consolidate are the second
  release and keep the native-Windows flow documented (consolidate's combined doctor needs bash).
  WSL is supported, not required. Requirements fixed by each skill's doctor
  (`check_prereqs.sh --json`), install only after asking. On native Windows, media-organize/
  media-convert/media-sensitive ship `win-setup.ps1`; media-dedup and media-repair do not, so
  install with `winget install -e --id Gyan.FFmpeg` + `winget install -e --id OliverBetz.ExifTool`
  (or use media-organize's `win-setup.ps1` pinned portable tools) and run `py -I` from the skill
  folder; `check_prereqs.sh` needs bash (Git Bash/WSL), otherwise verify with `ffmpeg -version`
  and `exiftool -ver`.
- Works in Claude Code, Codex, opencode, Hermes, Gemini CLI (`install.sh --agent ...`).
- ">= 10 improvement loops per skill confronted with existing projects, logged in `DEVLOG.md`"
  (release gate measures real loops with URL + licence; enforced by `check_repo`, #376).
- Repo contains only synthetic examples: no personal names, dates, places, paths. Run the privacy grep.
- Be autonomous on the workflow (review, merge, launch next card); when the user says "wait", finish
  running work only. Ask only for user-owned decisions (installs, real-library actions, product choices).
- After the open backlog is zero outside owner/device cards, keep a continuous loop of code review
  (real bugs/risks -> issue + PR) and reference research (equivalent projects/tools/patterns) to
  improve the application; the loop stops only when the owner says so (owner order 2026-12-19).

## 2. Status per skill (main ec53304, 2026-12-20)
All six skills are implemented in main (no skill is branch-only any more); all six
`plugin.json`/`marketplace.json`/SKILL metadata versions are **1.0.0** since #427/#440. Release
decision (2026-12-18): **core first** - media-repair, media-dedup, media-organize, media-convert
under R01 (#60); media-sensitive + media-consolidate in the second release under R02 (#378).
R01 is approved: #60 closed by #420 after the gate report on a98e678 (full CI matrix run
50499038458: 55/55 jobs green; security review #377 APPROVE; all code/CI/evidence cards #352,
#369-#383, #405-#417, #419 closed). Main ec53304 carries 23 commits after bc3a578: post-gate
fixes #421-#424, R02 packaging #427/#440, security review #430/#441 and fixes #434-#439
(#442/#443), the R02 gate report #451 + addendum #454 (technical gates green; full matrix
55/55 on 1df0534), and the review fix batches #455-#490 (repair #486, convert #487, organize
#484, consolidate #485, sensitive #483, shared #488, dedup #489/#490). Tag/Release v1.0.0
remains the owner's step: #449 (v1.0.0 scope: four core vs all six) and R02 gate #378 are
still open owner decisions (`plan/RELEASE-R01.md`, `plan/RELEASE-R02.md`).

| Skill | State | Tests | What is missing (open issues) |
|---|---|---|---|
| media-repair | implemented: diagnose/replace/undo, incremental, review UI, exit codes; core 1.0.0 | `run_tests.py` + `test_incremental.py`, `test_photos_guard.py`, `test_sec_core.py`, `test_win_native.py`; gate #60 suite green (0 failures); full_matrix a98e678 green | no skill-specific bug open; shared evals/CI review cards #491-#502 |
| media-organize | implemented: scan/apply/undo, O01-O15, G1/G3/G4, incremental, review UI, iCloud Windows, `win-setup.ps1`; core 1.0.0 | `run_tests.py` + `test_incremental.py`, `test_journal_compact.py`, `test_path_guards.py`, `test_photos_guard.py`, `test_sec_core.py`; gate #60 suite green (0 failures); full_matrix a98e678 green | #491 (eval trigger parity) |
| media-dedup | implemented: scan/apply/undo, D01 keeper (#367 upright-orientation rule reverted by #369/#389), thresholds, social-stamp, cache/journal guards, path-alias dedup (#415/#424: junction/share/subst/bind mount/hard link count once), lazy video verification perf (#352); core 1.0.0 | `run_tests.py` + `test_*.py` (incl. `test_keeper`, `test_parallel`, `test_social_stamp`, `test_win_native`, `test_path_alias`, `test_sec_core`); gate #60 suite green (443 checks at a98e678); full_matrix a98e678 green | #491 (eval trigger parity), #494/#496/#498 (evals gates), #501 (SIGINT flake), #507 (related expansion) |
| media-convert | implemented: scan/apply/undo, parity, quality report, WAL2/WAL3, hwaccel, `win-setup.ps1`; core 1.0.0 | `run_tests.py` + `test_incremental.py`, `test_photos_guard.py`, `test_sec_core.py`, `test_win_native.py`; gate #60 suite green (847 checks at a98e678); full_matrix a98e678 green | #57 (A03 real-library audit), #353 (win nvenc calib), #354 (mac videotoolbox calib) - post-release owner cards; #508 (sibling scan) |
| media-sensitive | implemented (1.0.0): scan/apply/undo, tie-break opt-in, `review_app`, dense sampling, jobs/resume, pinned models; second release (R02) | `run_tests.py` (645 passed at R02 gate #451) + `test_real_models.py`, `test_incremental.py`, `test_photos_guard.py`; full_matrix a98e678 green | #378 (R02), #491 (eval trigger parity), #493 (SEC-R02-07 undo tmp), #496/#498 (evals gates), #497 (SEC-R02-10 win-setup docs) |
| media-consolidate | implemented (P02, 1.0.0): init/doctor/scan/dry-run/apply/undo, `space_plan.py`, six stages; second release (R02) | `run_tests.py` (501 checks at R02 gate #451) + `test_harden2.py`, `test_incremental.py`, `test_win_native.py`; full_matrix a98e678 green | #378 (R02), #40 (P03 real-library audit), #491 (eval trigger parity), #492 (SEC-R02-08 intake temp), #495 (SEC-R02-09 doctor), #498 (evals check.sh), #510 (intake rehash) |

Shared infra (main): `shared/` canonical `medialib.py`, `review_ui.py`, `check_prereqs.sh`,
`apple_playable.swift` synced by `tools/sync_shared.py` per `shared/targets.json`;
`.gitattributes` (LF default; fixture media binary; `.bat`/`.cmd` CRLF) added by #386;
`tests/check_repo.py` (consistency, doctor, installer, skill/eval gates); evals suites for all
6 skills under `plugins/<name>/evals/` with the free `check.sh` gate on 3 OS in CI and the manual
model workflow `.github/workflows/evals.yml` (E-U1: local, on demand; full core round recorded in
`plan/research/EVALS-CORE-FULL-RUN-373.md`, failing cases #405-#409 fixed by #411-#414, generic
reasked rubric #416/#421). GitHub Actions matrix:
linux distros (debian, ubuntu, fedora, archlinux, alpine, opensuse refusal asserted), macos,
windows (Git Bash, full scope on main) and windows-native (pwsh only, no bash); full matrix on
a98e678 (run 50499038458) and latest on 1df0534 (#454 addendum, run 50550506906) was 55/55 green.

## 3. Real-library evidence (counts only; details private)
- Sample library: path in `~/media-skills-handoff-private.md` (NOT in repo). ~124k files / 139 GB:
  flat Apple export with XMP + Takeout parts 3 and 4 (pt-BR), ~9.6 GB byte-identical duplicates.
- A02 organize baseline -> A02b after O05-O07: wrong+silent in 39 hand samples 12 -> 0; ok 87.5% -> 90.9%;
  review 12.5% -> 9.2%; mixed-capture groups 54% -> 0. Remaining findings were cards O10-O15 (all closed).
- D02 dedup calibration: 30 real photos + 10 clips, 0 wrong verdicts with final thresholds (one HEIC safely
  "related"). Thresholds + margins in `plugins/media-dedup/skills/media-dedup/references/thresholds.md`.
- #351 dedup veto re-run (Windows 11 native, 20 cores, read-only, aggregate only): 24041 files ->
  10404 units (4720 images, 5684 videos); full scan 8h05 (videos 76%, groups 21%, images phase
  26.5 s). Phase 1 in-library pairs: 7 `related` by veto only = 6 true duplicates on re-saved text
  screenshots (4.7% of 127) + 1 correct local edit; Phase 2 on 140 real originals (seed 351): 0
  duplicates lost. `LOCAL_MAX=3` / `LOCAL_TOL=32` kept; see `plan/research/CALIB-FOLLOWUP-299.md` §1.
- Private audit notes live only on the user's machine; never copy names/paths from them into the repo.

## 4. In flight at hand-off (2026-12-20)
Check `gh pr list` and the board's In Progress column first; if a PR is open, review it (privacy
grep, CI green, DoD), merge, move its issue to Done.
- No open PR at this hand-off; this docs refresh closes #503-#506. #418 is closed (#425).
- Open cards (`gh issue list --state open`, 2026-12-20, main ec53304): #378 (R02 release gate;
  technical gates green #451/#454, open for owner decisions), #449 (owner: v1.0.0 scope,
  four core vs all six), owner/audit #40/#57/#353/#354; review-loop findings #491-#502
  (#491 eval trigger parity, #492/#493/#495/#497 SEC-R02 findings, #494/#496/#498 eval gates,
  #499/#500 CI workflow, #501 dedup SIGINT flake, #502 launcher tests unwired); performance
  cards #507-#510 (#507 dedup related expansion, #508 convert sibling scan, #509 Takeout
  matcher rebuild, #510 consolidate intake rehash).
- Next: owner decisions on #449, #378 and #40; R01 tag/Release v1.0.0 remains the owner's step
  in `plan/RELEASE-R01.md` (scope conflict tracked in #449) and R02 tag/Release in
  `plan/RELEASE-R02.md` once #378 closes. After the backlog is zero outside owner/device cards,
  the owner's order of 2026-12-19 is a continuous loop of code review (real bugs/risks -> issue
  + PR) and reference research (equivalent projects/tools/patterns) to improve the application.
- Stale remote branches/worktrees of merged PRs may remain: safe to delete only your own.

## 5. How to work (multi-agent protocol, learned in practice)
- One card = one branch `task/<ID>-<slug>` = one git worktree = one PR. Cards in the same lane touch the
  same files: run them sequentially (several medialib date cards -> one agent, one commit per card).
- Tiers: S = Haiku (mechanical), M = Sonnet (implement a specified card), L = Opus (spec, calibration,
  real-data audits, security review). In Claude Code the `.claude/agents/*` role files exist, but when they
  are not offered as agent types use a general-purpose agent with `model` set and paste the role rules.
- Every agent prompt must say: read AGENTS.md + the card; DoD = tests + `python3 -I tests/check_repo.py`
  + `python3 tools/sync_shared.py --check` + privacy grep + DEVLOG row + PR + `gh pr checks --watch` green;
  never merge; never edit plan/ (except docs-only architect cards); never use `git stash`
  (shared across worktrees); never touch user media.
- Gatekeeper (orchestrator) before merge: privacy grep on `gh pr diff`, look at any added delete/move/exec
  code, CI green (do not merge while CI is pending), then `gh pr merge N --squash --delete-branch`, update card.
- New cards with a measurable real-library target must say how to measure it (re-run A01/A02/A03 or the
  calibration protocol). A card that blocks release must name the release gate it blocks.
- Gotchas seen:
  - the session cwd can reset to $HOME (worktree creation then fails - `cd` into the repo);
  - rate limits/network drops stop agents (resume with SendMessage, work is saved); agents may leave
    long-running shells (check `ps` for stuck processes); "flaky" CI was a real exiftool-version bug
    (D11) - always find the root cause;
  - Debian ships exiftool 13.25 (text-only durations), ubuntu ffmpeg 8.0.1 cannot decode its own libopus;
    GitHub Actions container pulls can fail on Docker Hub rate limit (429) - rerun, not code;
  - **evals sandbox (bwrap):** local `claude plugin eval` needs a working bubblewrap sandbox plus
    `socat` (`bwrap`/`socat` installed user-level, outside the repo). Without it every Bash call dies
    with a bwrap/proc mount error and all cases look failed; check the sandbox first and record the
    environment (SO, `claude` version, sandbox ok). E-U1: evals run locally on demand via the
    `claude` CLI login (no `ANTHROPIC_API_KEY`), US$ 2 hard cap per invocation; the workflow is
    dispatch-only and runs model jobs on ubuntu-latest (free `check.sh` gate runs on 3 OS). The
    full core round on main is recorded in `plan/research/EVALS-CORE-FULL-RUN-373.md` (50
    cases; haiku 49/50, sonnet 43/50); failing cases #405-#409 were fixed by #411-#414 with
    targeted reruns, and the reasked rubric was made generic in #416/#421. Owner rule: claude
    models only as reviewer/spot-check, never to code or run evals;
  - **ffmpeg git/snapshot builds:** `probe_ffmpeg_min` in `shared/check_prereqs.sh` now tests the
    `scale` filter capability `force_divisible_by` instead of parsing `N.N`; any build exposing
    the option passes (fixed by #371/#386), builds without it fail, and `N.N` is
    only kept for the human message. Synced to all six copies; `check_repo` exercises a fake
    ffmpeg;
  - **Line endings / CRLF:** `.gitattributes` exists since #370/#386: LF default for text, fixture
    media binary, `.bat`/`.cmd` CRLF. The doctor strips the trailing CR from `requirements.tsv`,
    and `check_repo` fails when a tracked `.sh`/`.tsv`/`.py` has CRLF in the index or the doctor
    JSON leaks `\r`; re-clone or renormalize a Windows checkout made before this if
    `git ls-files --eol` shows CRLF;
  - Dev Mac: default python3 is 3.15 (no onnxruntime wheel; media-sensitive venv uses /usr/bin/python3 3.9);
    `ffmpeg-full` (keg-only, `/opt/homebrew/opt/ffmpeg-full/bin/ffmpeg`, select with `MEDIA_CONVERT_FFMPEG`)
    has zscale/libvmaf/ocr; libplacebo needs Vulkan (failed). Model weights are in the user cache;
  - `gh issue view <N>` may fail on the deprecated Projects-classic GraphQL field; use
    `gh api repos/{owner}/{repo}/issues/<N>` for the body.

## 6. Commands
```bash
python3 -I plugins/<name>/tests/run_tests.py      # synthetic tests (dedup full suite ~20-30 min; fast slices in README)
python3 -I tests/check_repo.py                    # repo consistency + doctor + installer + skill/eval gates
python3 tools/sync_shared.py [--check]            # after editing shared/*
bash plugins/<name>/skills/<name>/scripts/check_prereqs.sh --json
claude plugin validate plugins/<name> && claude plugin validate .
bash tests/ci/evals-gate.sh                       # free structural eval gate (all 6 suites)
bash tests/ci/run.sh                              # CI body locally (doctor --install --yes --all + suites)
gh workflow run tests -f full_matrix=true         # R01 full distro matrix (required for the release gate)
# privacy grep from AGENTS.md "Before committing" - must be empty
```

History of earlier sessions is in git log and in each plugin's `DEVLOG.md`.
