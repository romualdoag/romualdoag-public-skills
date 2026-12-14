# CI (tests workflow)

Fast path on PRs, full scope on `main` (#168).

## What runs when

| Event | Scope |
|---|---|
| PR, only `plugins/<p>/…` changed | `detect` → `repo-check`, then one `linux` job per affected plugin (ubuntu) + `windows-native` filtered to those plugins, in parallel. `macos` / `windows` (bash) are skipped. |
| PR, only `*.md` changed (outside `plugins/`) | `detect` → `repo-check` → `ci-gate`. No suite jobs. |
| PR touching `shared/`, `tests/` (non-md), `.github/` (non-md), `install.sh`, or anything else; or PR with the **`ci-full`** label | Full scope: every plugin on `linux` (ubuntu), `macos`, `windows` (bash) and `windows-native`. |
| Push to `main` / `wip/**`, or manual dispatch (default) | Full scope, as before. Dispatch accepts `plugins: "media-repair"` for a targeted manual run (lean OS set). |
| Manual dispatch with `full_matrix: true` | Full scope on the whole distro matrix (debian, fedora, arch, alpine, opensuse refusal) — for releases (R01). |

`repo-check` (`python3 -I tests/check_repo.py`, no toolchain) is fail-before:
suite jobs wait for it. `ci-gate` aggregates all jobs into one stable check name
for branch protection; it tolerates legitimately skipped jobs (lean PRs).

Adding/removing the `ci-full` label re-runs the workflow (`labeled` trigger)
and recomputes the scope.

## Mapping (single source of truth)

`tests/ci/detect-plugins.sh`: changed files (args or stdin, one per line) →
`ALL`, a space-separated plugin list, or empty (docs-only). `tests/ci/detect.sh`
applies the event/label/dispatch rules and exports `plugins` (JSON), `full`
and `images` via `GITHUB_OUTPUT`. `tests/ci/run.sh` honors `CI_PLUGINS`
(unset/`all` = full run, as before); the repo consistency check always runs.

Local reproduction:

```bash
git diff --name-only origin/main...HEAD | bash tests/ci/detect-plugins.sh
bash tests/ci/detect-plugins.sh plugins/media-repair/README.md shared/medialib.py
python3 -I tests/check_repo.py
```

## Timings (PR event, wall clock)

Before: full scope ran sequentially per OS (3 samples, docs-only PRs that still
ran everything):

| Run | Scope | Wall |
|---|---|---|
| #49121846169 (dedup docs audit) | full (old workflow) | 34m15s |
| #49121106985 (convert docs audit) | full (old workflow) | 40m13s |
| #49120339377 (consolidate docs audit) | full (old workflow) | 41m01s |
| avg before | | **≈38.5 min** |

After (this PR, #170 — new workflow; full scope because the PR itself touches CI files):

| Run | Scope | Wall |
|---|---|---|
| #49177439979 (cold caches + macOS queue) | full, 6 plugins × 4 OS in parallel | 41m13s |
| #49177439979 rerun 1 (warm) | full | 24m46s |
| #49177439979 rerun 2 | full, +1 Windows flake retried* | ~57m (infra) |
| #49177439979 rerun 3 (warm) | full | 20m08s |
| avg (3 clean full runs: 41m13s, 24m46s, 20m08s) | | **≈29 min** |
| #49177548395 (dispatch `plugins=media-repair`) | lean: 1 plugin, ubuntu + filtered win-native | **2m38s** |

\* Rerun 2 hit `test_sigint_is_clean_and_resumable` on Windows
(`PermissionError: WinError 5` in `multiprocessing.spawn` during the SIGINT-kill
window) — a Windows spawn timing flake in the dedup suite, unrelated to this
change (same job green in the other attempts; passed on job retry with no code
change).

Takeaway: full-scope wall is macOS-runner-bound in both eras (queue + the
~20 min dedup suite), but ubuntu/windows suites no longer stack
(ubuntu 24→~17 min, windows 40→~20 min on warm caches). The real win is the
common case: single-plugin PRs skip macos/windows entirely and finish in
minutes (2m38s measured) instead of ~38 min.
