# HANDOFF - START HERE (state as of 2026-12-10)

Any agent/model: read this file, then `AGENTS.md` (contract), `plan/DECISIONS.md` (every user
decision, do not re-ask), `plan/ROADMAP.md` (order). **Work items (cards) live in GitHub, not in files:**
board https://github.com/users/romualdoag/projects/1 , issues https://github.com/romualdoag/romualdoag-public-skills/issues
(`gh issue view <N>`; PR with `Closes #<N>`). `plan/BACKLOG.md` is only a pointer + ID->issue map. The user writes in
Brazilian Portuguese: answer in pt-BR. Code, comments, SKILL.md, plan files: English.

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
- macOS AND Linux; requirements fixed by each skill's doctor (`check_prereqs.sh --json`), install only after asking.
- Works in Claude Code, Codex, opencode, Hermes, Gemini CLI (`install.sh --agent ...`).
- >= 10 improvement loops per skill confronted with existing projects, logged in `DEVLOG.md`.
- Repo contains only synthetic examples: no personal names, dates, places, paths. Run the privacy grep.
- Be autonomous on the workflow (review, merge, launch next card); when the user says "wait", finish
  running work only. Ask only for user-owned decisions (installs, real-library actions, product choices).

## 2. Status per skill (main unless noted)
| Skill | State | Tests | What is missing (cards) |
|---|---|---|---|
| media-repair | released | `run_tests.py` pass | R01 gate; DEVLOG missing |
| media-organize | scan/apply/undo, O03 O05 O06 O07 O09 O15 merged | `run_tests.py` pass | O10-O14 (PR in flight, see §4), O01, O02, O08, O04, A02 re-run, loops, R01 |
| media-dedup | **branch `wip/media-dedup`** (not in main): scan/apply/undo, D01-D05 + D11 merged there | 182 checks pass, CI green | A01 audit (in flight), D06 loops, D07, D10, X05; then merge wip -> main |
| media-convert | scan/apply/undo, parity gate, quality report (C01-C04, C06) | 377 checks pass | C07 (in flight), C05 docs/loops, A03 audit, R01 |
| media-sensitive | scan/apply/undo, real models validated on benign input, Live/HEIC excluded (S09) | 129 pass | S04 calibration (needs user labelling), S05, S06, S07, S08, R01 |
| media-consolidate | planned orchestrator (user request) | - | P01 spec (in flight), P02, P03 |

Shared infra (main): `shared/` canonical `medialib.py`, `check_prereqs.sh`, `apple_playable.swift`
synced by `tools/sync_shared.py` per `shared/targets.json`; `tests/check_repo.py` (consistency, doctor,
installer tests); GitHub Actions matrix: debian, ubuntu, fedora(+RPM Fusion), archlinux, alpine,
opensuse (asserts doctor refusal without Packman), macos.

## 3. Real-library evidence (counts only; details private)
- Sample library: path in `~/media-skills-handoff-private.md` (NOT in repo). ~124k files / 139 GB:
  flat Apple export with XMP + Takeout parts 3 and 4 (pt-BR), ~9.6 GB byte-identical duplicates.
- A02 organize baseline -> A02b after O05-O07: wrong+silent in 39 hand samples 12 -> 0; ok 87.5% -> 90.9%;
  review 12.5% -> 9.2%; mixed-capture groups 54% -> 0. Remaining issues = cards O10-O15 (O15 merged).
- D02 dedup calibration: 30 real photos + 10 clips, 0 wrong verdicts with final thresholds (one HEIC safely
  "related"). Thresholds + margins in `plugins/media-dedup/skills/media-dedup/references/thresholds.md`.
- Private audit notes live only on the user's machine (scratchpad `audit-A02/`, `audit-A01/`); never copy
  names/paths from them into the repo.

## 4. In flight at hand-off (check `gh pr list` and the board's In Progress column first)
If a PR is open: review it (privacy grep, CI green, DoD), merge, move its issue to Done.
- `task/O10-O14-date-fixes` - one PR, one commit per card (WhatsApp anchoring incl. user decision "HHMM only",
  UTC filename patterns, `Z` offset, ambiguous Takeout best guess, Google name residue).
- `task/C07-live-no-ci` - rule N4b: short video + same-stem still is never converted even without ContentIdentifier.
- `task/P01-consolidate-spec` - `media-consolidate` SPEC (orchestrator) + open user decisions.
- A01 dedup real-library audit (read-only, no PR; produces counts + proposed cards).
Stale remote branches of merged PRs may remain (`task/O15-*`, `task/S09-*`, `task/plan-*`): safe to delete.

## 5. How to work (multi-agent protocol, learned in practice)
- One card = one branch `task/<ID>-<slug>` = one git worktree = one PR. Cards in the same lane touch the
  same files: run them sequentially (several medialib date cards -> one agent, one commit per card).
- Tiers: S = Haiku (mechanical), M = Sonnet (implement a specified card), L = Opus (spec, calibration,
  real-data audits, security review). In Claude Code the `.claude/agents/*` role files exist, but when they
  are not offered as agent types use a general-purpose agent with `model` set and paste the role rules.
- Every agent prompt must say: read AGENTS.md + the card; DoD = tests + `python3 -I tests/check_repo.py`
  + `python3 tools/sync_shared.py --check` + privacy grep + DEVLOG row + PR + `gh pr checks --watch` green;
  never merge; never edit plan/; never use `git stash` (shared across worktrees); never touch user media.
- Gatekeeper (orchestrator) before merge: privacy grep on `gh pr diff`, look at any added delete/move/exec
  code, CI green (do not merge while CI is pending), then `gh pr merge N --squash --delete-branch`, update card.
- New cards with a measurable real-library target must say how to measure it (re-run A01/A02/A03).
- Gotchas seen: the session cwd can reset to $HOME (worktree creation then fails - `cd` into the repo);
  rate limits/network drops stop agents (resume with SendMessage, work is saved); agents may leave
  long-running shells (check `ps` for stuck processes); "flaky" CI was a real exiftool-version bug (D11) -
  always find the root cause; Debian ships exiftool 13.25 (text-only durations), ubuntu ffmpeg 8.0.1
  cannot decode its own libopus.
- Dev Mac: default python3 is 3.15 (no onnxruntime wheel; media-sensitive venv uses /usr/bin/python3 3.9);
  `ffmpeg-full` (keg-only, `/opt/homebrew/opt/ffmpeg-full/bin/ffmpeg`, select with `MEDIA_CONVERT_FFMPEG`)
  has zscale/libvmaf/ocr; libplacebo needs Vulkan (failed). Model weights are in the user cache.

## 6. Commands
```bash
python3 -I plugins/<name>/tests/run_tests.py      # synthetic tests
python3 -I tests/check_repo.py                    # repo consistency + doctor + installer tests
python3 tools/sync_shared.py [--check]            # after editing shared/*
bash plugins/<name>/skills/<name>/scripts/check_prereqs.sh --json
claude plugin validate plugins/<name> && claude plugin validate .
git diff --cached | grep -inE '/Users/|/home/[a-z]|@gmail|Backup Fotos|Documents/'   # must be empty
```

History of earlier sessions is in git log and in each plugin's `DEVLOG.md`.
