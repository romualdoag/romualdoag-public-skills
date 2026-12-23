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

## Draft PRs (owner rule, 2026-12-23)

Every job in `tests.yml` is guarded with
`github.event_name != 'pull_request' || github.event.pull_request.draft == false`
(including `detect`, `repo-check`, `evals-check` and the `ci-gate` aggregator), and
`types:` includes `ready_for_review`. Opening or pushing to a **draft** PR still
records a workflow event but every job is skipped: no runner, container, toolchain or
check consumes time. Clicking **Ready for review** fires `ready_for_review` and runs
the normal lean/full scope; label changes and pushes to a ready PR retrigger as
before. Policy: while a batch of draft PRs is developed in parallel, at most one PR
is promoted to ready at a time (the one waiting for CI + merge), so merge conflicts
are resolved before the next promotion. `evals.yml` has no pull_request trigger
(manual dispatch only) and needs no guard.

`repo-check` (`python3 -I tests/check_repo.py`, no toolchain) is fail-before:
suite jobs wait for it. It also runs `tools/launcher/test_launcher.py`
(`check_launcher`, G1-G6 consent/dry-run/log/purge/offline checks), so the
launcher is gated on every PR and in `tests/ci/run.sh` as well. `ci-gate`
aggregates all jobs into one stable check name for branch protection; it
tolerates legitimately skipped jobs (lean PRs).

## Evals structural gate (#312)

Every PR and push runs `evals-check` on `ubuntu-latest`, `macos-latest` and
`windows-latest`: `tests/ci/evals-gate.sh` executes all
`plugins/*/evals/check.sh` (frontmatter, en+pt-BR pairing, grader shapes,
privacy grep) and exits non-zero if any suite fails, if a suite has an
`evals/` directory without `check.sh`, or if no suite is found. A failure is a
red PR and is aggregated by `ci-gate`. The model runs in `evals.yml` stay
manual (`workflow_dispatch`) and are not a PR gate.

Windows: `check.sh` is bash (macOS bash 3.2 compatible), so on `windows-latest`
it runs under **Git Bash** (the runner's `bash`). The `windows-native` job is
pwsh-only by design and has no native PowerShell port of `check.sh`; it does
not run this gate. That is the documented Windows-native gap — it is covered
by `evals-check` on Windows via Git Bash, never skipped silently.

`tests/check_repo.py check_evals_ci_gate` guards the wiring (matrix + runner
path), proves the runner fails on a broken synthetic suite and runs the real
six suites; locally run `bash tests/ci/evals-gate.sh`.

Adding/removing the `ci-full` label re-runs the workflow (`labeled`/`unlabeled`
triggers) and recomputes the scope. `tests/ci/detect.sh` validates both PR
commits and runs `git diff` without swallowing errors: an unresolvable commit,
shallow checkout or failed diff fails the `detect` job (fail-closed) instead of
turning into a docs-only `plugins=[]` run; a legitimate empty/docs-only diff
still takes the fast path.

## Concurrency (#544)

PR, `wip/**` and manual runs keep one group per ref (`tests-<ref>-latest`) and
`cancel-in-progress` stays on for them, so a new push cancels the stale run of
the same PR/branch. Pushes to `main` are never cancelled: `cancel-in-progress`
is `false` on `main` and the group adds the commit SHA
(`tests-<ref>-<sha>`), so two quick merges each get their own full matrix run
(including macOS and Windows) that runs to completion instead of cancelling
the previous one. `evals.yml` is dispatch-only with `cancel-in-progress: false`
and is unaffected. Before a release gate, require one completed green full
run on the exact commit being tagged. `tests/check_repo.py`
(`check_ci_main_concurrency`) guards the workflow wiring, rejects the old
`tests-${{ github.ref }}` + `cancel-in-progress: true` block, and requires this
section to stay in the docs.

## Shipped version bump check (#620)

`repo-check` runs `tests/check_repo.py`, which fails when a plugin's shipped
files changed since the git base without a bump of the plugin version.
**Shipped** (what a user installs/reads with the plugin): `plugins/<p>/skills/**`,
`plugins/<p>/.claude-plugin/**` (plugin.json + icon), `plugins/<p>/README.md`,
`LICENSE` and `QUICKSTART-WINDOWS.md`. **Internal** (never installed as skill
logic, no bump needed): `DEVLOG.md`, `SPEC.md`, `tests/**`, `evals/**`,
`fixture/**`. All six plugins share one release version and
`check_release_packaging`/`check_install_docs` keep `plugin.json`,
`marketplace.json`, `SKILL.md` metadata, script `VERSION` constants, README
status and `CHANGELOG.md` in sync. `2.0.0` is the released baseline; `2.0.1` is
the first bump checked by this rule.

Base resolution: `REPO_VERSION_BASE` (explicit ref/commit; an invalid value
fails loudly), else `GITHUB_BASE_REF` (`origin/<ref>` then `<ref>`), else
`origin/main`, `main`, `origin/master`, `master`; compared via
`git merge-base HEAD <base>`. Without git or a resolvable base the check prints
a clear `SKIP: version bump check: ...` and does not fail (source tarballs and
repos without a remote still work). `repo-check` checks out with
`fetch-depth: 0` and passes the PR base SHA through `REPO_VERSION_BASE`, so PRs
enforce the rule; locally use
`REPO_VERSION_BASE=origin/main python3 -I tests/check_repo.py`. Synthetic git
repos in temp dirs (`tests/test_version_bump.py`) cover shipped change without
bump -> fail, bumped -> pass, internal docs only -> pass, no git -> clear skip.

To update an installed plugin after a merged bump: `git pull`, then
`./install.sh --agent <client> --skill <skill> --force` (or `--agent all
--force`); in Claude Code use `/plugin` to update marketplace + plugin (CLI:
`claude plugin marketplace update romualdoag-public-skills` and
`claude plugin update <plugin>@romualdoag-public-skills`) and restart the
client. Claude Code only replaces installed files when the plugin version
changes (see README "Como atualizar").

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
