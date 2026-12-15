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

After (#170 live; PR events, wall clock):

| Run | Scope | Wall |
|---|---|---|
| #49552330664 (CTRL-C-POOLS PR) | lean: 3 plugins (ubuntu) + windows-native | ~7 min |
| #49534635922 (PLACEHOLDER-SIDE PR) | full PR scope (all plugins x OS) | ~30 min |
