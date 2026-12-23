# Release runbook - all six skills (tag + GitHub Release)

Current release: **v2.0.0** (owner decision, 2026-12-23): the first published tag.
`v1.0.0` was prepared (#374, #449, gate #378, closed) but never tagged. Main now
carries the **2.0.1** patch (`CHANGELOG.md` has `## [2.0.1]`); use this runbook
replacing `2.0.0` by `2.0.1` when tagging it. For a later release, replace the
version below, bump every version string and add the CHANGELOG section in a PR
first.

## Scope

- Release: `v2.0.0`, all six skills of the repository:
  - `media-repair` 2.0.0
  - `media-dedup` 2.0.0
  - `media-organize` 2.0.0
  - `media-convert` 2.0.0
  - `media-sensitive` 2.0.0
  - `media-consolidate` 2.0.0
- Tag scheme decision: **one annotated repo tag `v2.0.0`** pointing at the release
  commit on `main`, with one GitHub Release whose notes are the `[2.0.0]` section
  of `CHANGELOG.md`. Per-plugin tags (`media-<skill>--v2.0.0` / `claude plugin
  tag`) are not used because all six plugins ship together at the same version;
  revisit if a single plugin ever needs its own release.

## Preflight (all must pass on the exact commit being tagged)

```bash
git fetch origin
git switch main
git pull --ff-only
git rev-parse HEAD                     # record the release commit SHA

# 1. No open blocker
gh issue list --state open             # nothing open may block the release

# 2. Repo gates
python3 -I tests/check_repo.py
python3 tools/sync_shared.py --check

# 3. Plugin validation: zero warnings for all six plugins and the marketplace
claude plugin validate --strict plugins/media-repair
claude plugin validate --strict plugins/media-dedup
claude plugin validate --strict plugins/media-organize
claude plugin validate --strict plugins/media-convert
claude plugin validate --strict plugins/media-sensitive
claude plugin validate --strict plugins/media-consolidate
claude plugin validate --strict .

# 4. Plugin suites
python3 -I plugins/media-repair/tests/run_tests.py
python3 -I plugins/media-dedup/tests/run_tests.py
python3 -I plugins/media-organize/tests/run_tests.py
python3 -I plugins/media-convert/tests/run_tests.py
python3 -I plugins/media-sensitive/tests/run_tests.py
python3 -I plugins/media-consolidate/tests/run_tests.py

# 5. Full distribution matrix required for v2.0.0 (ubuntu + macos + windows, all
#    plugins, plus distro matrix). Wait for it to finish green:
gh workflow run tests -f full_matrix=true
gh run list --workflow=tests --limit 1
gh run watch <RUN_ID>

# 6. Run the privacy grep from AGENTS.md ("Before committing") over the
#    release diff (it must print nothing; the exact pattern lives in AGENTS.md)
```

All six plugins ship `.claude-plugin/icon.png` (square 512-2048 px PNG), so
`claude plugin validate --strict` must be clean for all six plugins and the
marketplace root.

Versions must agree before tagging: `plugin.json` = `marketplace.json` =
`SKILL.md` metadata = README status = script `VERSION` constants (when present)
= `2.0.0` for all six plugins (or the current release version). `CHANGELOG.md`
has the matching `## [<version>]` section with the release date (if the tag is
created on another day, update that date first through a normal PR).

### Version bump rule and installed-plugin updates (#620)

Every PR that changes a plugin's **shipped** files must bump the version of all
six plugins and add/update the `CHANGELOG.md` section; `tests/check_repo.py`
enforces this against the git base (`REPO_VERSION_BASE`, `GITHUB_BASE_REF` or
`origin/main`/`main`; 2.0.0 is the baseline before 2.0.1).

- **Shipped** (user installs/reads it): `plugins/<p>/skills/**`,
  `plugins/<p>/.claude-plugin/**` (plugin.json + icon), `plugins/<p>/README.md`,
  `LICENSE`, `QUICKSTART-WINDOWS.md`.
- **Internal** (no bump needed): `DEVLOG.md`, `SPEC.md`, `tests/**`, `evals/**`,
  `fixture/**`.
- **Update an installed plugin** after the bump is merged: `git pull` then
  `./install.sh --agent <client> --skill <skill> --force` (or `--agent all
  --force`); in Claude Code update marketplace + plugin via `/plugin` (CLI:
  `claude plugin marketplace update romualdoag-public-skills`,
  `claude plugin update <plugin>@romualdoag-public-skills`) and restart the
  client. Claude Code only refreshes the cached copy when the version changes
  (see README "Como atualizar").

## Tag and GitHub Release (only after every preflight step passed)

```bash
# 1. Extract the [2.0.0] section of CHANGELOG.md as the Release notes
NOTES=$(mktemp)
python3 - "$NOTES" <<'PY'
import re, sys
text = open("CHANGELOG.md", encoding="utf-8").read()
m = re.search(r"(?ms)^## \[2\.0\.0\].*?(?=^## \[|\Z)", text)
if not m or not m.group(0).strip():
    sys.exit("CHANGELOG.md has no [2.0.0] section")
open(sys.argv[1], "w", encoding="utf-8").write(m.group(0).strip() + "\n")
PY
test -s "$NOTES"

# 2. Annotated tag on the release commit (already on main, gates green)
git tag -a v2.0.0 -m "v2.0.0 - release: media-repair, media-dedup, media-organize, media-convert, media-sensitive, media-consolidate"
git push origin v2.0.0

# 3. GitHub Release from the CHANGELOG notes
gh release create v2.0.0 \
  --title "v2.0.0 - media-repair, media-dedup, media-organize, media-convert, media-sensitive, media-consolidate" \
  --notes-file "$NOTES" \
  --verify-tag
rm -f "$NOTES"
```

## Verify, then close

```bash
git ls-remote origin refs/tags/v2.0.0          # tag exists on the remote
gh release view v2.0.0                         # notes and title are correct
git tag -l v2.0.0 --format='%(objecttype) %(objectname:short) %(subject)'
```

- Confirm the Release lists all six plugins at 2.0.0 and the notes are the
  `[2.0.0]` section of `CHANGELOG.md`.
- Do not move `main` or re-point the tag after publishing.

## Rollback (only if the release itself is wrong)

```bash
gh release delete v2.0.0 --yes
git push origin :refs/tags/v2.0.0
git tag -d v2.0.0
```

Never rewrite `main`; if a fix is needed after publishing, release `2.0.1` from
a new commit/tag instead.
