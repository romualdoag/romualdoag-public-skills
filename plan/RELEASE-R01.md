# R01 release runbook - core 1.0.0 (tag + GitHub Release)

Status: prepared by #374 (release packaging). **Do not run the tag/Release steps
until #60 (R01 release gate) is approved and closed**; #374 itself creates no tag
and no GitHub Release.

## Scope

- Release: `v1.0.0`, the **core** of the repository:
  - `media-repair` 1.0.0
  - `media-dedup` 1.0.0
  - `media-organize` 1.0.0
  - `media-convert` 1.0.0
- Not in this release: `media-sensitive` 0.2.0 and `media-consolidate` 0.1.0 stay
  **preview** (second release, R02). They keep their versions and are not
  submitted to the Claude plugin directory in R01; their icons are deferred to
  R02 (the validator's `ICON_MISSING` warning is expected and justified for
  those two preview plugins only).
- Tag scheme decision: **one annotated repo tag `v1.0.0`** pointing at the release
  commit on `main`, with one GitHub Release whose notes are the `[1.0.0]` section
  of `CHANGELOG.md`. Per-plugin tags (`media-<skill>--v1.0.0` / `claude plugin
  tag`) are not used for this first launch because all four core plugins ship
  together at the same version; revisit if a single plugin ever needs its own
  release.

## Preflight (all must pass on the exact commit being tagged)

```bash
git fetch origin
git switch main
git pull --ff-only
git rev-parse HEAD                     # record the release commit SHA

# 1. Release gate #60 approved (security review + checklist recorded in its PR)
gh issue view 60 --json state,title

# 2. Repo gates
python3 -I tests/check_repo.py
python3 tools/sync_shared.py --check

# 3. Plugin validation: zero warnings for the core and the marketplace
claude plugin validate --strict plugins/media-repair
claude plugin validate --strict plugins/media-dedup
claude plugin validate --strict plugins/media-organize
claude plugin validate --strict plugins/media-convert
claude plugin validate --strict .

# 4. Full distribution matrix required for R01 (ubuntu + macos + windows, all
#    plugins, plus distro matrix). Wait for it to finish green:
gh workflow run tests -f full_matrix=true
gh run list --workflow=tests --limit 1
gh run watch <RUN_ID>

# 5. Run the privacy grep from AGENTS.md ("Before committing") over the
#    release diff (it must print nothing; the exact pattern lives in AGENTS.md)
```

`claude plugin validate plugins/media-sensitive` and `.../media-consolidate`
still report `ICON_MISSING`; that is expected until R02 (do not submit them to
the plugin directory now). `claude plugin validate .` must stay clean.

Versions must agree before tagging: `plugin.json` = `marketplace.json` =
`SKILL.md` metadata = README status (`1.0.0` for the four core plugins;
`0.2.0` sensitive, `0.1.0` consolidate). `CHANGELOG.md` has the `## [1.0.0]`
section with the release date (if the tag is created on another day, update that
date first through a normal PR).

## Tag and GitHub Release (execute only when #60 is closing)

```bash
# 1. Extract the [1.0.0] section of CHANGELOG.md as the Release notes
NOTES=$(mktemp)
python3 - "$NOTES" <<'PY'
import re, sys
text = open("CHANGELOG.md", encoding="utf-8").read()
m = re.search(r"(?ms)^## \[1\.0\.0\].*?(?=^## \[|\Z)", text)
if not m or not m.group(0).strip():
    sys.exit("CHANGELOG.md has no [1.0.0] section")
open(sys.argv[1], "w", encoding="utf-8").write(m.group(0).strip() + "\n")
PY
test -s "$NOTES"

# 2. Annotated tag on the release commit (already on main, gates green)
git tag -a v1.0.0 -m "v1.0.0 - core release: media-repair, media-dedup, media-organize, media-convert"
git push origin v1.0.0

# 3. GitHub Release from the CHANGELOG notes
gh release create v1.0.0 \
  --title "v1.0.0 - núcleo: media-repair, media-dedup, media-organize, media-convert" \
  --notes-file "$NOTES" \
  --verify-tag
rm -f "$NOTES"
```

## Verify, then close

```bash
git ls-remote origin refs/tags/v1.0.0          # tag exists on the remote
gh release view v1.0.0                         # notes and title are correct
git tag -l v1.0.0 --format='%(objecttype) %(objectname:short) %(subject)'
```

- Confirm the Release lists the four core plugins and states that
  `media-sensitive` and `media-consolidate` are preview/out of scope.
- Close #60 and move the card to Done on the board; open/keep the R02 card for
  the second release (sensitive + consolidate, with their icons).
- Do not move `main` or re-point the tag after publishing.

## Rollback (only if the release itself is wrong)

```bash
gh release delete v1.0.0 --yes
git push origin :refs/tags/v1.0.0
git tag -d v1.0.0
```

Never rewrite `main`; if a fix is needed after publishing, release `1.0.1` from
a new commit/tag instead.
