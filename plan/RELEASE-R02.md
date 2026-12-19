# R02 release runbook - media-sensitive + media-consolidate 1.0.0 (tag + GitHub Release)

Status: prepared by #427 (release packaging). **Do not run the tag/Release steps
until #378 (R02 release gate) is approved and closed**; #427 itself creates no tag
and no GitHub Release.

## Scope

- Release: the second launch (R02):
  - `media-sensitive` 1.0.0
  - `media-consolidate` 1.0.0
- Version assumption: #427 was implemented with the proposed **1.0.0 for both
  plugins** (SemVer) recorded in #378/#427. The owner decides the final
  version/tag when closing #378. If the owner changes the version at closure,
  update `plugin.json`, `marketplace.json`, `SKILL.md` metadata, the README rows,
  `CHANGELOG.md`, the script `VERSION` constants and `tests/check_repo.py`
  expectations in a PR before tagging.
- Tag scheme: **owner decision at #378 closure**. Do not reuse the R01 tag
  `v1.0.0`; if both plugins stay at 1.0.0, use a distinct R02 tag (for example
  `v1.0.0-r02`) or per-plugin tags, and record the chosen tag here before
  running the commands below. `<TAG_R02>` is a placeholder.
- Icons are in place for both plugins (`.claude-plugin/icon.png`, synthetic
  512x512 PNG), so `claude plugin validate --strict` reports zero warnings for
  them and for the marketplace root.

## Preflight (all must pass on the exact commit being tagged)

```bash
git fetch origin
git switch main
git pull --ff-only
git rev-parse HEAD                     # record the release commit SHA

# 1. Release gate #378 approved (checklist + security review #430 recorded in its PR)
gh issue view 378 --json state,title

# 2. Repo gates
python3 -I tests/check_repo.py
python3 tools/sync_shared.py --check

# 3. Plugin validation: zero warnings for the two plugins and the marketplace
claude plugin validate --strict plugins/media-sensitive
claude plugin validate --strict plugins/media-consolidate
claude plugin validate --strict .

# 4. Plugin suites
python3 -I plugins/media-sensitive/tests/run_tests.py
python3 -I plugins/media-consolidate/tests/run_tests.py

# 5. Full distribution matrix required for R02 (ubuntu + macos + windows, all
#    plugins, plus distro matrix). Wait for it to finish green:
gh workflow run tests -f full_matrix=true
gh run list --workflow=tests --limit 1
gh run watch <RUN_ID>

# 6. Run the privacy grep from AGENTS.md ("Before committing") over the
#    release diff (it must print nothing; the exact pattern lives in AGENTS.md)
```

Versions must agree before tagging: `plugin.json` = `marketplace.json` =
`SKILL.md` metadata = `README.md` catalog row = script `VERSION` constant =
`1.0.0` for both plugins. `CHANGELOG.md` has the `## [1.0.0]` section with the
`### Segundo lançamento (R02)` subsection and the release date (if the tag is
created on another day, update that date first through a normal PR).

## Tag and GitHub Release (execute only when #378 is closing)

```bash
# 0. Owner confirms the R02 tag at #378 closure (do not reuse v1.0.0).
TAG_R02="<TAG_R02>"

# 1. Extract the R02 subsection of CHANGELOG.md as the Release notes
NOTES=$(mktemp)
python3 - "$NOTES" <<'PY'
import re, sys
text = open("CHANGELOG.md", encoding="utf-8").read()
m = re.search(r"(?ms)^### Segundo lançamento \(R02\).*?(?=^### |^## \[|\Z)", text)
if not m or not m.group(0).strip():
    sys.exit("CHANGELOG.md has no '### Segundo lançamento (R02)' subsection")
open(sys.argv[1], "w", encoding="utf-8").write(m.group(0).strip() + "\n")
PY
test -s "$NOTES"

# 2. Annotated tag on the release commit (already on main, gates green)
git tag -a "$TAG_R02" -m "$TAG_R02 - R02 release: media-sensitive, media-consolidate"
git push origin "$TAG_R02"

# 3. GitHub Release from the CHANGELOG notes
gh release create "$TAG_R02" \
  --title "$TAG_R02 - media-sensitive e media-consolidate 1.0.0" \
  --notes-file "$NOTES" \
  --verify-tag
rm -f "$NOTES"
```

## Verify, then close

```bash
git ls-remote origin "refs/tags/$TAG_R02"      # tag exists on the remote
gh release view "$TAG_R02"                     # notes and title are correct
git tag -l "$TAG_R02" --format='%(objecttype) %(objectname:short) %(subject)'
```

- Confirm the Release lists `media-sensitive` and `media-consolidate` 1.0.0 and
  states that the four core plugins were released in R01.
- Close #378 and move the R02 card to Done on the board.
- Do not move `main` or re-point the tag after publishing.

## Rollback (only if the release itself is wrong)

```bash
gh release delete "$TAG_R02" --yes
git push origin ":refs/tags/$TAG_R02"
git tag -d "$TAG_R02"
```

Never rewrite `main`; if a fix is needed after publishing, release `1.0.1` from
a new commit/tag instead.
