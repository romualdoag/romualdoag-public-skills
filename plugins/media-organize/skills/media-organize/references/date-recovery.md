# Recovering wrong or missing dates

Typical cases:
- **Re-encoded by a service.** Google Photos/iCloud web downloads re-encode
  videos (VP9, handler "ISO Media file produced by Google Inc."), drop the
  original metadata and sometimes keep or invent a single wrong date
  (1972, 1983 on phone videos; UUID file names).
- **UTC vs local mix-ups.** Hours off by the timezone offset.
- **Camera clock never set.** 2000-01-01, 2010-01-01...
- **Messengers.** WhatsApp strips EXIF; the name has the receive date only.

`recover_dates.py PLAN_DIR` gathers evidence for every review item and writes
`recovery.csv` (suggested date, confidence, evidence). Sources, strongest first:

| Evidence | How | Confidence |
|---|---|---|
| Same content in another library | `--search DIR...`: identical bytes, or same duration + aspect + matching frames for videos (the other copy's date is resolved with the same rules); `--search DEDUP_PLAN.json`: a `media-dedup` plan.json (schema 2, other schemas are refused) whose group members' capture dates are used as evidence — entries changed since the dedup scan (size/mtime/sha256) are skipped, a sibling deleted/moved since the dedup scan is stale (skipped and counted, never `dto` evidence), members that disagree are reported as a conflict, a sibling that still exists is re-resolved with the same rules (raw `dto` is only a medium fallback) | `exact`: high; `same`: medium (visual match, verify — never `related`) |
| Date printed in the picture | OCR (`ffmpeg` with the `ocr` filter - Homebrew `ffmpeg-full`) on the first seconds of videos / on images; dd/mm/yyyy and yyyy-mm-dd | medium |
| Name | Unix timestamps (`RPReplay_Final…`), camera patterns | medium |
| Neighbours | date range of good files in the same source folder/album | hint only |
| Visual | `--sheets`: 6-frame contact sheet per item for the agent/user to recognise the event (season, place, people, devices); each review row gets its own deterministic file (`<row>_<basename>.jpg`), so equal basenames never collide | user-confirmed |
| Plausibility | earliest year the format allows (see date-sources.md) | rules out only |

Also worth asking the user for: the Google Takeout of the account (the json
has `photoTakenTime`), the phone's original camera roll, other backups. Run
`media-dedup` across libraries: it finds the original copy of re-encoded files.

## GoPro clock-reset clusters

GoPro cameras record a factory-default date until their clock is set; the reset
clock keeps running across several days. Default days and the following 7 days
for GoPro files (Make/Model/handler/firmware tag or `GOPR*`/`GH*`/`GX*`/`GS*`
name - the name survives Takeout re-encodes even when the camera Make is gone)
are rejected and the clips go to `_revisar/`. The scan groups suspects into
reset-session clusters (`plan.json` `clusters`, `clusters.csv`; a cluster is
one decision, clips of the same model within the reset window), keeping their
original order and clock intervals.

`recover_dates.py PLAN_DIR` with clusters:
- `--trip-window START:END` (YYYY-MM-DD dates) or `--reference-photos DIR...`
  (trustworthy dated photos; writes `reference_photos.csv`, optional `--sheets`
  thumbnails) bound the day. A single-day window proposes that day with
  `day_confidence=medium`; a multi-day window proposes no day (`none`) until
  the sheets are compared and the user picks `--cluster-day C1=YYYY-MM-DD`.
- The per-cluster offset is synthetic by default: first clip at 12:00 on the
  proposed day, real clock intervals preserved (`time_confidence=synthetic`,
  time of day is NOT known). When the start time was measured against
  GPS-dated phone photos, pass `--cluster-time C1=HH:MM[:SS]`
  (`time_confidence=high`). Confidence for day and time is reported
  separately in `cluster_recovery.csv`; nothing is guessed silently.
- `--overrides FILE` writes the proposal file (`path,approved_datetime,
  proposed_datetime,cluster_id,day_confidence,time_confidence,offset_seconds,
  evidence`; original path and planned DEST path rows). `approved_datetime`
  stays EMPTY: after review copy `proposed_datetime` into it and pass the file
  to `scan.py --overrides`. Applying that plan writes a persisted XMP sidecar
  beside the organised copy (journaled, undone with it; labelled
  `media-organize approved override`, so its user-approved date wins on rescan
  even inside a GoPro reset window), so a later rescan of DEST keeps the
  corrected date instead of reverting to the reset default.

## Approving

The agent proposes; the user decides. Put approved dates into a CSV:
```
path,approved_datetime
/full/path/VID.mp4,2023-11-14 19:13:20
/full/path/IMG-20200315-WA0031.jpg,2020-03-15
```
and re-run `scan.py ... --overrides overrides.csv`. Organized copies of an
overridden date get a persisted XMP sidecar (when they had no XMP sidecar), so
a later rescan of DEST keeps the corrected date without the overrides file. `recovery.csv` has an empty
`approved_datetime` column so it can be filled in and passed directly.

Do not write recovered dates into the media files themselves. If the user wants
the date persisted, write it into the XMP sidecar of the **organised copy**
(`exiftool -XMP-photoshop:DateCreated=... FILE.xmp`), never into originals.
(That covers day-to-day tools that read sidecars; to take the date back into
Apple Photos, stamp the copy's own EXIF instead - see
[apple-photos.md](apple-photos.md), "Re-import caveats".)
