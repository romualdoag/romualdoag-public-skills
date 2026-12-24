# PITFALLS - mistakes already made in this repo (read before coding AND before reviewing)

Every item below came from a real review/audit finding. Each has an ID used in issues and PR reviews.
A PR that touches the area must show (test or explanation) that it does not repeat the pitfall.

## Data safety
- **P1 Cloud placeholders.** Never read content OR metadata (exiftool, ffprobe, hashing) of a cloud
  placeholder (iCloud/OneDrive dataless file): it triggers a download. Check `ml.is_placeholder()`
  BEFORE any read. Test with a fake placeholder + a logging exiftool wrapper (0 reads). (#79)
- **P2 Whole capture unit.** Any skip, exclude, filter, min-age, cache miss or move acts on the WHOLE
  unit (still + Live video + XMP/AAE/Takeout JSON). Never plan or move part of a unit. (#79 #80 #83)
- **P3 User rules cannot be bypassed.** media-sensitive never analyses Live Photo/HEIC (S09): that
  exclusion runs FIRST; no new option (exclude lists, caches, regrouping) may run before it or skip it. (#80)
- **P4 Ambiguity attaches nothing.** Matching (Takeout JSON, Live partner, cross-part files, dedup
  members) requires a unique candidate in BOTH directions and the right scope (same export root, not
  only the same folder name). Never "first match wins". Test the 2-candidate and cross-export cases. (#78)
- **P5 Never invent or over-trust.** A suggestion's confidence must reflect known risks (dedup `same`
  tier is not `exact`, see #70); stale plans (size/mtime/sha changed) must be refused or downgraded. (#76)
- **P6 Caches.** Key = realpath + size + mtime_ns + ctime_ns + inode + tool versions; a file that changes
  while being read must not be cached; concurrent runs must not crash (short transactions, busy timeout,
  degrade to no-cache on error); cache version actually used. (#83)
- **P7 Tests never write to the user's home/cache/library.** Point HOME/XDG/cache env vars to a temp dir
  in every test. (#83 wrote 263 rows to the real cache)

## Correctness of outputs
- **P8 Reports show the final state.** A rejected/refused/failed item never shows "OK"; never-measured
  items show n/a, not "pending"; text rewritten after apply must not say "nothing was changed". (#84)
- **P9 Refactors prove byte-identical output.** Performance or code-move PRs compare plan.json/csv
  (minus `created`) old vs new on the fixture libraries and say so in the PR. (#77 #79 did this right)
- **P10 Moving code carries fixes along.** When a function moves (e.g. into shared medialib), re-apply
  every fix merged meanwhile (X05 duration fix vs S08). Rebase and re-run the other PR's tests. (#79)
- **P11 Paths on macOS.** Compare paths after `unicodedata.normalize('NFC')` and with case-insensitive
  semantics where the filesystem is; report list entries that matched nothing. (#80)
- **P12 Privacy in outputs too.** summary/report lines shareable with others never print filenames,
  album/folder names or absolute paths (counts and categories only). (#77)

## Tests and process
- **P13 Fail-before must test behaviour.** A new test must fail on the old code because of the old
  BEHAVIOUR, not because a function/flag does not exist. Use real tools when available (e.g. `sips` makes
  a real tiled HEIC on macOS; skipUnless instead of skipping). (#80 #82)
- **P14 Caches of derived files** (thumbnails, frames) are keyed by content/version, not by path only. (#82)
- **P15 DEVLOG loops are real.** Each loop row: source URL + licence + gap + change + a test that fails
  before. A README edit split into rows is not 4 loops. (#84)
- **P16 Dependencies and lanes.** Do not start an issue with open "Blocked by"; never run two issues of
  the same `lane:` in parallel; move the board card (Todo -> In Progress -> Done). (#76 #84 started blocked)
- **P17 CI green is not a review.** Reviewers read the full diff + surrounding code, run all suites,
  do fail-before swaps, and test combinations of overlapping PRs before merging.
- **P18 Reconcile merges never drop shipped cards.** A "reconcile: keep main's X files" merge that
  reapplies pre-card versions of a file silently reverts a closed card (e.g. #253 re-applied
  pre-#223 `classify.py`/`scan.py`/`run_tests.py`/SKILL.md, wiping S-GPUMEM #223/#224 from main while
  CI stayed green). Reconcile by applying the card's diff onto the current file (keep both sides'
  later changes: review_app, identity, session-level provider read-back), keep the card's tests +
  docs, and prove it: the card's suite passes and a pinned-symbols check (`tests/check_repo.py`
  closed-card API surface) fails on the reverted code. (#286)
- **P19 Declutter order and no pre-selected destructive actions.** The optional declutter stage
  runs after sensitive and before convert (`--with-declutter`, #667; it used to run last), so any
  gallery never exposes `_sensivel`/`.nsfw` units and its quarantined files are never converted;
  it is off by default and existing consolidate flows stay byte-identical when skipped.
  Quarantine (`_declutter/`) is the default; delete is never pre-selected and needs an explicit
  action plus a token bound to the SHA-256s shown in the dry-run; undo reports deletions as done
  at the user's request. Never delete units with extra sidecar metadata or hard-link/alias files.
