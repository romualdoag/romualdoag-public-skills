# Tie-break (opt-in host-model second opinion)

For `review` units where the two local models genuinely disagree. The skill
never calls any API: the host agent shows frame images to the named provider
and writes verdicts back; merging only writes suggestions, never rewrites
`plan.json`. The user still decides in `review.csv`.

## Export

`python3 -I scripts/scan.py ROOT... --out OUTDIR --export-review EXPORTDIR --tie-break-provider NAME`
(both flags required and non-blank; EXPORTDIR must sit outside every
scanned root, outside `--out` and outside any Photos library, and no
scanned root may sit inside EXPORTDIR).

For disagreeing `review` units only, the export writes:

- unblurred hit frames (`--review-size N`, default 384, 16..1024; smaller
  sources are never upscaled, sides stay even) under `frames/`;
- `review_queue.json` (schema 2: consent text, provider, units with ids plus
  frame images/instants only; it carries `"tool": "media-sensitive-tie-break"`);
- `review_sources.json` (local-only map of ids to file paths, capture dates,
  reasons and scores: never send this file anywhere);
- a `.tie-break-export` marker.

It needs the local second opinion. The queue can have items: since the
lone-second rule (see [thresholds.md](thresholds.md)), a frame whose second
opinion is >= 0.30 while the detector stays silent is `review`, and the two
models genuinely disagree on it, so `--export-review` queues those units.
Frames where both models agree (e.g. a moderate detector score corroborated by
the second opinion) stay local; with `--no-second-opinion` every frame is
`safe`, so there are no `review` units and the queue is empty.

Before exporting, show the per-run consent from the skill body (step 5):
only frame images, unit ids and instants leave this machine; file paths,
names, dates and scores stay local; provider named, folder private, delete
after merge. If a minor is suspected: STOP, report, do not export.

## Merge

The host agent shows only `frames/` to the named provider and writes
`agent_verdicts.json` (`adult|not_adult|abstain`, numeric confidence 0..1,
model id per unit id). Then:

`python3 -I scripts/merge_tie_break.py EXPORTDIR/review_queue.json agent_verdicts.json [--delete-export]`

writes `tie_break_suggestions.json`
(`suggest_sensitive|suggest_safe|stays_review`; `abstain` or a missing
verdict keeps `review`, and the file carries the queue digest
`queue_sha256` instead of any local path). Bad verdicts
(unknown/duplicate/unhashable ids, bad verdict, non-numeric,
unrepresentable or out-of-range confidence, empty model) are refused with
exit 2; a model that does not mention the consented provider merges with a
warning.

`--delete-export` needs the marker, refuses a symlinked `frames/`, removes
only tool-named frames (anything else in `frames/` is preserved) plus the
queue and sources files. It records the suggestions first:
`tie_break_suggestions.json` is written to a temp file (flush + fsync) and
atomically replaced, then deletes the export folder. A failed write keeps the
export intact, records nothing and refuses with exit 2; a failed cleanup keeps
the suggestions already recorded and refuses with exit 2, listing what to
remove by hand.

The export/merge lifecycle stays pinned by the plugin test suite on
hand-written queues.

For the separate **local** extra-model passes on `review` items (opt-in,
`scripts/tiebreak.py --out OUT --tiebreak-model NAME`, advisory buckets,
resumable per-model journal, quorum 75%), see
[tiebreak-models.md](tiebreak-models.md). Both are opt-in and never change
`plan.json` tiers.
