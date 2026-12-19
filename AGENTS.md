# AGENTS.md - working on romualdoag-public-skills

Contract for ANY coding agent (Claude Code, Codex, opencode, Cursor, Gemini CLI, Hermes...).
Read this, then `HANDOFF.md` (state). Tasks are GitHub issues on the board
https://github.com/users/romualdoag/projects/1 . Pick ONE Todo issue whose deps are done, move it to
In Progress, read it with `gh issue view <N>`, meet its Definition of Done, open a PR with `Closes #<N>`.
Never track status in repo files (`plan/BACKLOG.md` is only a pointer).
Before starting, check the issue's native dependencies ("Blocked by" in the sidebar, or
`gh api repos/romualdoag/romualdoag-public-skills/issues/<N>/dependencies/blocked_by -q '.[].number'`):
never start an issue whose blockers are open, and never run two issues of the same `lane:` (same files) in parallel.
Before coding AND before reviewing, read `plan/PITFALLS.md` (mistakes already made here, IDs P1-P17);
the PR template asks which pitfalls apply and how they are covered. The user writes in Brazilian
Portuguese; answer them in pt-BR. Code, comments and SKILL.md are in English.

## What this repo is
Portable Agent Skills (open `SKILL.md` format) to consolidate personal photo/video
libraries: `media-repair`, `media-organize`, `media-dedup`, `media-convert`,
`media-sensitive`. One plugin per skill in `plugins/<name>/`.

## Non-negotiable rules
1. **Correctness over speed.** Never trade accuracy for runtime; thorough checks by default.
2. **User media is read-only during development.** Never write, rename or delete anything in a
   user library. Never touch `*.photoslibrary`. Mutating scripts are tested on synthetic files only.
3. **Plan -> review -> apply -> undo.** Scripts that change files need a reviewed plan, refuse
   stale plans, never overwrite, journal every operation, verify by SHA-256, support undo.
4. **Never invent data** (dates, duplicates, labels). Uncertain -> review list for the user.
5. **Privacy.** The repo is public: only synthetic fixtures/examples. No personal names, dates,
   places, paths or media. Run the privacy grep in "Before committing".
6. **Portability.** Python 3.9+ standard library + ffmpeg/ffprobe + exiftool. No pip deps
   unless a skill states otherwise (media-sensitive may need ONNX Runtime: `recommended`).
   Supported platforms: **macOS, Linux and native Windows** for the core skills
   (media-repair, media-dedup, media-organize, media-convert); media-sensitive and
   media-consolidate are the second release and document the native-Windows path in their
   SKILL.md/references (the combined consolidate doctor needs bash). WSL is supported, not
   required. CI enforces this: `linux` distros (debian/ubuntu/fedora/archlinux/alpine,
   openSUSE refusal asserted), `macos`, `windows` (Git Bash) and `windows-native` (pwsh only,
   no bash).
   On native Windows, media-organize, media-convert and media-sensitive ship `win-setup.ps1`
   (pinned portable ffmpeg/exiftool + tzdata); media-dedup and media-repair do not. For those
   two, the user installs the tools with the winget ids from `requirements.tsv`
   (`winget install -e --id Gyan.FFmpeg` for ffmpeg/ffprobe + libx264, `winget install -e --id
   OliverBetz.ExifTool` for exiftool, optional tools from repair's
   `references/prerequisites.md`) **or** runs media-organize's `win-setup.ps1` to get the same
   pinned portable tools; run every script from the skill folder with `py -I`. The doctor
   (`check_prereqs.sh`) needs bash (Git Bash/WSL), so on a PowerShell-only box verify with
   `ffmpeg -version`, `exiftool -ver` and `py --version` instead.
7. **Requirements are fixed by the doctor**, never ad hoc: `bash scripts/check_prereqs.sh --json`,
   show the user `install_required`/`install_all`, ask, then `--install --yes`.
8. **Every skill has >= 10 improvement loops** confronted with existing projects, logged in
   `plugins/<name>/DEVLOG.md` (project, gap, change, test).

## Layout
```
plugins/<name>/.claude-plugin/plugin.json
plugins/<name>/skills/<name>/SKILL.md, scripts/, references/
plugins/<name>/tests/run_tests.py          # synthetic fixtures, exit 0 = pass
plugins/<name>/DEVLOG.md, README.md (pt-BR), LICENSE
.claude-plugin/marketplace.json            # list every plugin
shared/                                    # canonical copies of shared files (task T01)
install.sh                                 # copies skills into any client
```
Shared files (`medialib.py`, `check_prereqs.sh`, `apple_playable.swift`) are copied into each skill so every skill
folder stays self-contained. Edit the canonical copy, then sync (see T01).

## Commands
```bash
python3 -I plugins/<name>/tests/run_tests.py            # tests (synthetic only)
bash plugins/<name>/skills/<name>/scripts/check_prereqs.sh [--json]
claude plugin validate plugins/<name> && claude plugin validate .
./install.sh --agent <client> --dry-run
```

## Before committing (Definition of Done for every task)
- tests of the touched plugin pass; new behaviour has a test
- `claude plugin validate` passes (when a plugin changed)
- privacy grep is empty:
  `git diff --cached | grep -inE '/Users/|/home/[a-z]|@gmail|Backup Fotos|Documents/'`
- DEVLOG/README/HANDOFF updated if behaviour or status changed
- commit message explains why; ends with the agent attribution line required by your client
- work on a branch `task/<ID>-<slug>`; open a PR; never push to `main` directly
  (exception: docs-only plan updates by the architect)

## Model tiers (cost-aware routing)
| Tier | Use for | Claude | Other clients (equivalent class) |
|---|---|---|---|
| S - cheap/fast | mechanical edits, syncing copies, catalogs, running tests and reporting, translations, privacy grep | Haiku 5.5 (`haiku`) | small/fast model |
| M - balanced | implementing a specified card, writing tests, research notes, DEVLOG loops, docs | Sonnet 5.5 (`sonnet`) | mid model |
| L - strongest | specs/design, threshold calibration, audits on real data (incl. visual), security/privacy review, merge decisions | Opus 5.5 (`opus`) | top reasoning model |

Escalate a task one tier up if it fails its DoD twice. Never let tier S change thresholds,
algorithms, safety rules or anything in "Non-negotiable rules".
Claude Code role agents with these tiers live in `.claude/agents/`.
