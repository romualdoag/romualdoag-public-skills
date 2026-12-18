# ROADMAP - path to R01 (updated 2026-12-18, main d140358)

Cards are GitHub issues (board https://github.com/users/romualdoag/projects/1); IDs below = issue
titles. Nothing in flight at hand-off; every item below is open on GitHub.
Release decision (2026-12-18): **core first** - media-repair, media-dedup, media-organize and
media-convert in R01 (#60); media-sensitive and media-consolidate in the second release R02 (#378).

All six skills are implemented in main (P02 merged, evals suites and their free `check.sh` gate in
CI, shared cache/incremental/resume done). What remains is the release path below.

## 1. Code/CI blockers on main - all block R01 (#60)
1. #369 dedup keeper revert (back to D01) + encoder-independent `EXIF-rotated` fixture - lane dedup.
2. #370 `.gitattributes` + CRLF-safe doctor - lane shared.
3. #380 `medialib.tzinfo('UTC')` without tzdata - lane shared.
4. #381 shared-cache test needs an ffmpeg guard (openSUSE `check_repo.py`) - lane shared.
5. #379 repair kill proof without system `ps` (fedora/alpine) - lane cross-cutting.
6. #383 convert C-WAL3 test assumes orphan output on macOS - lane convert.
7. #352 dedup video/grouping performance (re-scoped 2026-12-18) - lane dedup.

## 2. Release evidence and docs - also block R01 (#60)
1. #375 docs state refresh (HANDOFF, AGENTS platform policy, DECISIONS, ROADMAP/BACKLOG).
2. #372 eval grader parity (common cases across the 6 skills) -> #373 full core eval run on the
   final main (haiku + sonnet, environment and cost recorded).
3. #376 DEVLOG P15 core (>= 10 real loops with URL + licence per core skill; missing rows for
   #334 and #363).
4. #377 security review (gatekeeper) of repair, dedup, organize and convert, after #369/#370.
5. #374 core packaging: version, CHANGELOG, tag/Release, author/icon in `plugin.json`, README
   status and platform support.

## 3. Close R01 (#60)
- Per core skill: plugin suite + `claude plugin validate` + privacy grep + DEVLOG >= 10 loops +
  README pt-BR + security review APPROVE.
- `python3 -I tests/check_repo.py`, `python3 tools/sync_shared.py --check`, and
  `gh workflow run tests -f full_matrix=true` green on the release commit (linux distros,
  macos, windows Git Bash, windows-native pwsh).
- Tag/Release is created only at the closing of #60.

## 4. Second release - R02 (#378): media-sensitive + media-consolidate
- Depends on #60 (core released).
- #371 doctor `probe_ffmpeg_min` accepts git/snapshot ffmpeg builds (blocks R02).
- #382 consolidate alpine job (`test_win_native` stderr + ffmpeg/exiftool coverage).
- #40 P03 real-library audit: decide whether it blocks R02.
- Security review of sensitive + consolidate and the same checklist as #60 (evals full run,
  DEVLOG loops, README, validate).

## Post-release (not blockers)
- #354 macOS videotoolbox CRF mapping calibration; #353 Windows nvenc CRF mapping calibration.
- #57 A03 convert real-library audit; #40 P03 if not pulled into R02.
