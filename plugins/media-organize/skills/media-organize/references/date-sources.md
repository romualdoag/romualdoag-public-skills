# Date sources, timezones and validation

All names use the **local wall-clock time of capture**. UTC sources are
converted with the **file's own offset** when it has one, else a reliable
GPS-derived offset, else `--tz` (IANA zone, DST-aware via `zoneinfo`) - see
"Offsets" below. The default `local` resolves the system IANA zone (TZ,
/etc/localtime or /etc/timezone) so DST applies to every date; only when no
zone name exists (native Windows without tzdata) it falls back to the current
fixed UTC offset.

| # | Source | Tag / origin | Timezone | Confidence |
|---|---|---|---|---|
| 1 | XMP sidecar | `photoshop:DateCreated`, `exif:DateTimeOriginal`, `xmp:CreateDate` (Apple Photos export, osxphotos, Lightroom) | local (+offset) - reflects dates the user adjusted | high |
| 2 | Google Takeout json | `photoTakenTime.timestamp` (own sidecar only) | depends on the file's offset - see "Takeout semantics" | high |
| 3 | EXIF | `DateTimeOriginal` + `SubSecTimeOriginal` (+`OffsetTimeOriginal`) | local | high |
| 4 | Apple QuickTime | `Keys:CreationDate` (`com.apple.quicktime.creationdate`) | local + offset | high |
| 5 | Embedded CreateDate | `ExifIFD:CreateDate`, `XMP-xmp:CreateDate` (stills) | local | medium |
| 6 | QuickTime CreateDate | `QuickTime:CreateDate` (videos) | UTC by spec -> local (file offset > `--tz`); **local** when it equals a *local-time* camera filename time (many Android phones) - never a UTC pattern (Google, Pixel, Unix) | medium |
| 7 | Filename | see below | per pattern | medium/low |
| 7b | GPS | `GPSDateStamp`+`GPSTimeStamp` | UTC -> local (file offset > `--tz`) | medium |
| 8 | Folder | Apple "Moments" `Lisboa, 3 de junho de 2015`, `May 9, 2013` | date only | low |

File-system times (mtime/birthtime) are **never** used: copies, syncs and
downloads reset them.

## Filename patterns (first match wins)

| Pattern | Example | Time zone |
|---|---|---|
| Google Photos download | `20090105_120000_ABCDEF12.mp4`; also `3_...`, `Copy of 3_...`, `Copy of Copy of 3_...`, `...ABCDEF12(2)`, `...ABCDEF12(1)(2)`, `...ABCDEF12.1`, with or without `.nsfw` | UTC |
| Pixel | `PXL_20230812_005706479.jpg` (ms used for ordering) | UTC |
| WhatsApp | `IMG-20200315-WA0031.jpg` | date only (receiving phone), counter orders the day |
| Unix timestamp | `RPReplay_Final1700000000.mp4` (iOS screen recording), `1700000000.mp4` | UTC |
| Camera/phone | `IMG_20190509_154733.jpg`, `VID_20140612_101530.mp4`, `Screenshot_20190919-053857.jpg`, `BURST20190216172030` | local |
| Separated | `2012-11-02 23.58.26.mp4` (Dropbox), `signal-2020-10-26-163832.jpg`, `2016_01_30_11_49_15.mp4` | local |
| Separated with "at" | `2020-01-02 at 14.03.22.jpg` (macOS screenshots) | local |
| Date only | `holiday 2019-07-04.jpg` | date only |

The Google core is matched anywhere in the stem, bounded by start/`_`/space before (but not
a letter+`_` such as `IMG_`) and by the end of the stem after, where any run of `(n)` / ` (n)`
counters and `.N` suffixes may follow (`(1)(2)`, `.1`, `(1).1`). A Google-shaped name is **always UTC**,
is never evidence that "the device wrote local time" in the QuickTime CreateDate (the name was
derived from that very value), and is not a separate consensus vote when the QuickTime raw time
equals it (same origin = one vote); an XMP/Takeout date therefore wins over them.

The same holds for **every UTC pattern** (Google download, Pixel `PXL_`, Unix timestamp):
when the QuickTime raw time equals the name read as UTC, the device wrote UTC (as the
QuickTime spec says) and the name came from that clock. The raw value is converted
UTC -> local like any QuickTime time, the name is compared with it **after** the same
conversion, and it joins the `device-utc` origin as a dependent copy (one vote).
"Device wrote local time" needs a local-time pattern (`VID_YYYYMMDD_hhmmss`, Dropbox...).
Before O11 an `RPReplay_Final<unix>` or `PXL_` video whose raw time equalled its name was read
as device-local, shifted by the zone offset and sent to tz review.

Digits are anchored, so `IMG_1234`, `DSC_12345678` are not dates.

## Validation

Rejected candidates (the next source is used, the reason is recorded):
- empty / `0000:00:00`, year < 1901, `1900/1901-01-01`, `1904-01-01`
  (QuickTime zero), `1970-01-01 00:00:00`, `2036-01-01 23:59:59` (ExifTool sentinel);
- more than 2 days in the future;
- camera clock-reset days: 2000/2001/2002/2009/2010/2013/2015-01-01 (2009-01-01..09) when a camera Make is present; for GoPro files (Make/Model/handler/firmware tag or `GOPR*`/`GH*`/`GX*`/`GS*` name, which survives Takeout re-encodes) the default day PLUS the next 7 days (Jan 1..8) is rejected as the reset clock keeps running (multi-day reset sessions, e.g. 2009-01-03..08). A real clip with a correct clock outside that window is dated normally; GoPro reset suspects go to `_revisar/` and are grouped into reset-session clusters (`plan.json` `clusters`, `clusters.csv`; same model within the reset window);
- older than the format allows: portrait full-HD video < 2011, landscape
  full-HD video < 2005, camera EXIF < 1995, HEIC < 2015; codec floors (VP9/HEVC
  2013, AV1 2018) **only for camera-native files** - a VP9 made by Google from a
  2009 GoPro clip is still a 2009 clip.

Flags that send a file to review:
- `conflict`: another medium/high source differs by > 1 day, by a whole number
  of hours (1-14 h: a UTC/local mix-up), or by a quarter-hour-shaped gap that is not
  a whole number of hours (O21: e.g. 10 h 15 min from a stale GPS-derived offset -
  never chosen silently);
- `uncorroborated`: re-encoded by a service (Google/WhatsApp/ffmpeg handler),
  no camera data and no date in the name - the only date may have been invented
  during re-encoding.

Informational only: an XMP sidecar date that differs from the embedded EXIF
(the user adjusted it in Photos - the sidecar wins).

## WhatsApp invented time (`wa_invented_time`)

WhatsApp names media `IMG-YYYYMMDD-WAnnnn` / `VID-...` and writes an EXIF
`DateTimeOriginal` whose HH:MM is its own counter with `:00` seconds (WA0012 -> 00:12).
WhatsApp videos write the same counter into `QuickTime:CreateDate` with `:04` seconds,
in local time (O18). Only the day is real. A candidate (EXIF/CreateDate/Keys, XMP sidecar, Takeout, QuickTime)
is **invented** when ALL hold: the name is WhatsApp-shaped (`IMG|VID`, 4-digit counter,
`.nsfw`, ` (n)` and `Copy of` variants included); its date equals the filename date;
seconds == 0 (no sub-seconds) - or seconds == 4 for video files (the QuickTime `:04`
form, local time, never UTC-converted); and (HH, MM) is the counter digits read as HHMM
(`WA0130` -> 01:30; needs HH < 24, MM < 60). Anything else is a real time and behaves as
before. The "minutes since midnight" reading (`WA0075` -> 01:15) is **not** used (user
decision 2026-12-10: the timeline keeps the HHMM pattern only), so `WA0075` at 01:15:00 is a
real time.

Invented candidates are dropped before choosing; if another origin gives a time (sidecar,
Takeout, QuickTime, a non-pattern EXIF) it wins as usual, no flag. If nothing else is left,
the filename day is used: status `ok`, name `YYYY-MM-DD_000000_NNNN` (the `_NNNN` is always
written, ordered by WA counter then name), year folder, flag `wa_invented_time`.
`000000` is a documented placeholder, not a capture time. Files with no EXIF time keep the
old date-only behaviour (`_revisar`, or `--accept-date-only`).

### Takeout-renamed WhatsApp files (counter lost, O19)

Google Takeout renames some WhatsApp images to `<date>(<n>).jpg` (e.g.
`2020-01-02(1).jpg`): the WA counter is gone from the name, but the file keeps
`Software=WhatsApp`, an invented `:00` capture time and no camera `Make`. The day is
right, the time is invented. Such a file (no WA counter in the name, a date-only name
with no clock, `Software` saying WhatsApp, no `Make`) gets the same U3 treatment: an
in-file `:00` capture time with no sub-seconds on the filename day is dropped
(`device-utc` QuickTime times too); a real time from another origin wins as usual,
else the filename day is kept as `YYYY-MM-DD_000000_NNNN`, status
`ok`, flag `wa_invented_time`, year folder, ordered by name (the counter is unknown).
Timestamped names (`YYYY-MM-DD hh.mm.ss`, Pixel/PXL, Google download, organised
`YYYY-MM-DD_HHMMSS`) carry their own clock and are never WA-renamed. The filename day
is the anchor exactly as for WA-counter names (see below): a whole-hour-shifted
sidecar/Takeout copy of the invented time is dropped with it (even across midnight),
and a date off the filename day goes to review with the anchor conflict.
A real camera photo (`:00` seconds with a `Make`, or no WhatsApp `Software`) is untouched.
When dedup keeps the Takeout-renamed copy instead of the same-SHA WhatsApp-named one, the
placeholder survives with it: the keeper policy prefers the WA-named copy's metadata
(see the media-dedup track, D15).

## WhatsApp anchoring (filename day)

WhatsApp strips the sender's metadata; the name date is the day the receiving phone saved
the file, so for `IMG|VID|AUD|PTT|STK-YYYYMMDD-WAnnnn` names **the filename day is the anchor**.

Evidence (A02b real-library re-audit, counts only): 2,978 WhatsApp files had an XMP sidecar
exactly 1 h away from the in-file time, all in one Nov-Feb DST season (an export re-reading the
WhatsApp time with another DST rule), and 10 sidecars just before midnight moved the date to
the previous day silently. A non-pattern WhatsApp EXIF time is kept as a real time (it is not
declared invented), but a sidecar derived from it is not a second clock.

Rules, in order:
1. **Shifted copy.** A sidecar or Takeout value that equals an in-file camera-clock time
   (EXIF `DateTimeOriginal`, Keys, embedded `CreateDate` - or the invented QuickTime
   `:04`/`:00` value, which anchors copies of itself before being dropped) shifted by
   a whole number of hours
   (1-14 h, identical mm:ss) is a copy of it: origin `camera`, never an independent vote. The
   in-file value must exist; a sidecar is never declared a copy on its own. A Takeout value
   whose meaning is ambiguous (see "Takeout semantics") is tried with both readings.
2. **Copy of an invented time** (the in-file value is the WA counter, see above): the copy is
   invented too and is dropped -> `YYYY-MM-DD_000000_NNNN`, flag `wa_invented_time`, ok.
3. **±1 h copy of a real time, both on the filename day:** the sidecar keeps its priority
   (its time is used) and the 1 h difference is **not** a `conflict` (the candidate note
   records the shift; no flag, so the file is not listed in `review.csv`). The settlement
   covers every camera-origin tag carrying the same clock value (O20: `DateTimeOriginal`,
   Keys and embedded `CreateDate` with the same time - up to 2 min skew, one clock
   read twice - do not conflict with the copy either). An ambiguous
   Takeout value settled this way stays unchosen (the in-file time is used) and its
   "ambiguous" conflict is not raised. This settles the DST-season class; the order inside
   the day can move by 1 h, the day cannot. **Only exactly 1 h**: a 2-14 h shift of a real
   time is the classic UTC/local mix-up and stays a `conflict: timezone?` review.
4. **Anchor guard:** if the chosen date is not the filename day (a copy across midnight, an
   unrelated sidecar time the evening before, a sidecar > 1 day away that the user may have
   adjusted on purpose), the file goes to review with
   `conflict: WhatsApp name day YYYY-MM-DD is the anchor, ...` (`(N days away)` when > 1 day).
   The best guess shown in `review.csv` stays on the filename day: the highest-priority valid
   candidate on that day, else the filename day itself. No date off the filename day is ever
   output silently.

## Origins: one vote per clock

Sources that were written from the same clock (or copied from one another) are
**one** piece of evidence, however many tags carry them. Every candidate gets an
`origin`; consensus counts **distinct origins**, never tags.

| Origin | Candidates | Why they are one vote |
|---|---|---|
| `sidecar` | XMP sidecar next to the file | written by Apple Photos/Lightroom/osxphotos, may hold a user adjustment |
| `camera` | EXIF `DateTimeOriginal`, embedded `CreateDate` (EXIF or XMP **inside** the file), Apple `Keys:CreationDate` | the camera/phone wall clock, written at capture in several tags |
| `device-utc` | `QuickTime:CreateDate` (either reading: UTC or device-local) | the device clock stored in the movie header |
| `cloud` | Takeout `photoTakenTime` **that differs** from every in-file time | Google's own value (a date edited in Google Photos) |
| `filename` | camera/app names (`IMG_YYYYMMDD_hhmmss`, `VID_...`, Dropbox, Pixel, Unix) | written by the app as a separate record |
| `gps` | `GPSDateStamp`+`GPSTimeStamp` | satellite time, independent of the device clock |

Derived copies are **not** a vote of their own (`dependent`): they join the origin
they were copied from and are never chosen while that origin has a valid candidate.
- A Google download name whose time equals the QuickTime raw value (Google derived
  the name from it) -> `device-utc`.
- A Takeout `photoTakenTime` that, read with its semantics below, equals the
  **camera clock** (Google copied it from the file) -> `camera`, dependent: the
  in-file candidate is chosen (it also carries sub-seconds).
  A Takeout value equal to the QuickTime header time is the same `device-utc`
  origin (counted once) but keeps its priority and stays chosen (a re-encoded
  video with its own Takeout json is not "uncorroborated").
- GPS converted with an offset derived from GPS itself -> `camera` (it equals the
  camera clock by construction).

**Keys vs QuickTime (#676):** `Keys:CreationDate` carries the Apple capture clock
and an explicit offset. When it exists with an offset and `QuickTime:CreateDate`
disagrees by more than 2 min and the gap is not a whole/quarter-hour UTC/local
offset (e.g. a re-encode/share timestamp ~30 h later, identical across all
Track/Media dates), `Keys:CreationDate` wins; QuickTime and any filename matching
that re-encode time cannot outvote it by consensus. The conflict is recorded
(`resolved: Keys:CreationDate preferred over QuickTime CreateDate ...`) and
counted in `summary.txt` as `date conflicts resolved: N (keys vs quicktime)`.
Whole-hour/quarter-hour gaps keep the existing `conflict: timezone?` review.

**Consensus:** when >= 2 independent **origins** agree (±2 min) against the
first-priority source, and more origins agree with them than with it, they win
(e.g. Apple Photos interpreted a phone's local QuickTime time as UTC and wrote an
XMP 3 h off; QuickTime device-local + camera filename agree). The file is organised
and listed in `review.csv` as "corrected by consensus". EXIF `DateTimeOriginal` +
`CreateDate` (+ in-file XMP) are one origin, so they can **not** outvote a sidecar:
the sidecar stays, and the difference is flagged (tz-shaped -> `conflict`, review;
> 1 day -> informational "adjusted by the user").

Guard: a group made only of UTC values converted with the **assumed** `--tz` (no
file offset) never overrides a local-clock source when the difference is
tz-shaped (whole quarter hour, <= 14 h) - that is a trip abroad, not proof. It
is flagged as `conflict` instead.

**O23 (issue #138): a solitary date-only filename never beats a minute-level
consensus.** When >= 2 independent **sources** (EXIF, embedded, Takeout,
QuickTime, GPS) agree to the minute (±60 s) against a solitary date-only
filename, the consensus wins with status `ok`, even when the filename is the
WhatsApp / Takeout-renamed anchor. The classic origin-count misses EXIF ==
embedded == Takeout (one camera clock + Google's copy of it) against a
mass-forwarded filename date (e.g. `2025-05-11` in thousands of
Takeout-renamed WhatsApp files, confirmed wrong by the user); sources are
counted here, not origins. A GPS time derived from itself never counts
(equal by construction); a user-adjusted sidecar that disagrees keeps the
file in review. A filename date seen in bulk in this batch (>= 100 files,
`scan.py` counts date-only filename dates and passes them as
`filename_date_counts`) is itself a threat: the correction also applies with
no WhatsApp/Takeout anchor and no filename chosen, and the flag gains
`filename date YYYY-MM-DD appears N times in this batch (mass-duplicated
forwarding date?) - downweighted`. Single-source disagreements (e.g. one
EXIF off the filename day, O19) stay review on the filename day.

## Offsets

UTC sources (Takeout when it is real UTC, QuickTime `CreateDate` read as UTC, GPS,
UTC filename patterns) are converted with the first offset found:

1. **The file's own offset** (exact for that capture, so travel photos keep the
   local time of the place): `OffsetTimeOriginal` > `OffsetTimeDigitized` >
   `OffsetTime` (describes `ModifyDate`, last because an editor may have rewritten
   it) > the offset in Apple `Keys:CreationDate` > the offset of an XMP date
   inside the file. Accepted: `±HH:MM`/`±HHMM`, multiple of 15 min, <= 14 h, and `Z`
   (= `+00:00`, see below).
   The XMP **sidecar** offset is never used (Apple Photos writes the library zone
   there, and its value may itself be a UTC/local mix-up).
2. **GPS-derived offset**, only when the file has no offset: camera clock
   (`DateTimeOriginal`, itself valid - not a sentinel, clock reset or below the
   format floor) minus GPS UTC, accepted when it is within ±90 s of a whole quarter
   hour and <= 14 h. A derived offset of 0 is accepted only when `--tz` is UTC at
   that moment (otherwise the camera clock may simply be kept on UTC). It is the
   offset of the camera clock, so converted UTC sources land on the same wall clock
   as the EXIF time that names the file. GPS itself then becomes `dependent`.
   O21: a stale GPS stamp can still be quarter-hour-close and yield a bogus offset
   (seen: -02:15 with Takeout 10 h 15 min from the camera clock). The derived offset
   is corroborated with Takeout and QuickTime when present: it must map at least one
   reading onto the camera clock (real-UTC conversion) or a raw value must equal the
   camera clock (wall-clock/device-local reading). Otherwise it is ignored (`--tz`
   instead) with `conflict: GPS-derived offset ... disagrees with Takeout/QuickTime
   (stale GPS stamp?) - ignored`.
3. **`--tz`** (IANA zone, DST-aware). Values converted this way are marked
   "assumed tz" and cannot win a tz-shaped consensus (guard above).

### `OffsetTimeOriginal` = `Z` (offset +00:00 local, O16)

A literal `Z` in an `OffsetTime*` tag (`Original` > `Digitized` > `OffsetTime`, same order as
every offset) is the offset **+00:00**, exactly like a written `+00:00`: iOS writes `Z` when the
local zone is UTC+0 (London/Lisbon in winter). The camera time is already local and is used as
is; UTC sources (GPS, Takeout real UTC, QuickTime UTC) are converted with +00:00.

Evidence (A02c, #52, counts only): 377 units / 434 files with `Z`, all one phone model that
writes ordinary non-zero offsets elsewhere; the 324 geotagged ones are in a UTC+0 region in
winter with GPS UTC == `DateTimeOriginal`. O12 had read `Z` as "camera clock on UTC" and
shifted them all by the assumed `--tz` offset, status ok, no flag - 377 silent 3 h errors.

Guard (never silent): when the offset came from a `Z` tag and the camera clock
(`DateTimeOriginal`, valid) minus GPS UTC (valid) is a whole quarter hour != 0, <= 14 h
(±90 s) - evidence that the clock is not +00:00 local after all (a camera kept on UTC, a wrong
`Z`) - the file goes to review with
`conflict: timezone? OffsetTimeOriginal is "Z" (+00:00 local), but camera clock minus GPS UTC = +HH:MM ...`.
The best guess stays on the camera clock. Quarter hours are included (not only whole hours) so
+05:30-style zones are caught too. A written `+00:00` has no special guard (the generic
`timezone?` cross-check against the GPS candidate still applies to both).
- `exiftool` print-converts `Z` to `+00:00` when writing; the raw `Z` is read and written with
  `-n` / `#=` (test fixtures use `-OffsetTimeOriginal#=Z`).
- A trailing `Z` inside `Keys:CreationDate` or an in-file XMP date is read as offset 0 by
  `parse_dt` - consistent with the rule above.

The offset used and where it came from is written in each candidate's `note`.

## Takeout semantics (`photoTakenTime`)

Google writes `photoTakenTime` as a Unix timestamp, but what it means depends on
the file:

| File | Meaning | Local time used |
|---|---|---|
| has an offset (rule 1 or 2 above) | real UTC | `timestamp` + that offset |
| camera clock (EXIF/Keys/embedded CreateDate, or a QuickTime device-local time) **without** offset | Google stored the **wall clock as if it were UTC** (the A02 audit: ~91% of such pairs exactly the library offset apart) - or real UTC when Google knew the zone | the reading that equals the camera clock: wall clock first, then UTC + `--tz` |
| no camera clock (PNG, WhatsApp, videos with only `QuickTime:CreateDate`) | real UTC | `timestamp` + `--tz` (or the file offset) |

When the file has a camera clock but no offset and **neither** reading equals it,
the meaning cannot be known: the file goes to review with
`conflict: Takeout photoTakenTime is ambiguous ...` (both readings listed). The Takeout
value is marked `ambiguous`: it is never chosen while a camera-clock candidate is valid
and never votes in a consensus, so the **best guess stays on the camera clock** (shown in
`review.csv`), not on a reading nobody can confirm.

Travel? When camera clock minus `photoTakenTime` is an exact quarter hour (e.g. +04:00,
-08:00) the camera may have been set to the local time abroad while Google stored real UTC.
That is **not** accepted as `ok`, even with JSON/EXIF geo: the zone of a coordinate cannot
be checked without a time-zone database (stdlib only), and the same difference also fits a
camera left on another zone. The implied offset is appended to the flag
(`camera clock - photoTakenTime = +04:00 (a trip abroad? not verifiable)`) so the user can
approve it quickly. Never guess.

## Takeout title collisions (#676)

The Takeout `title` field is a display/file name, not a capture id: unrelated
photos can share it (e.g. both titled `2025-05-10.jpg`). Two units with the same
folded Takeout title (same folder/album scope) and different EXIF
`DateTimeOriginal` dates stay separate units; each keeps its own EXIF+JSON date
(a file whose own EXIF DateTimeOriginal and own JSON agree never inherits a
title sibling's date, and title collisions cannot override per-file evidence).
They carry a `title collision: Takeout title shared by N units ...` flag,
appear in `review.csv`, and are counted in `summary.txt` as
`title collisions split: N`.

## Sidecar pairing verification (#595)

A Takeout JSON is only trusted when it plausibly belongs to the file. With a camera date
(EXIF `DateTimeOriginal` or Apple `Keys:CreationDate`), the paired `photoTakenTime` must
agree within 14 h (a UTC/local offset can be up to 14 h, so a larger gap is a
contradiction). On a contradiction the same folder's same-base-name sidecars are searched
for one matching the camera instant within 1 s at a whole/half-hour offset; a unique match
re-pairs the sidecar and is reported as re-paired. Same-base-name families (counter
variants) are judged from their camera-dated files: without a camera date, counter pairing
is only trusted when at least 5 camera-dated files agree >= 95%; otherwise the JSON is
detached (untrusted, unclaimed) and the file goes to review with an `uncorroborated:` flag
instead of being dated by it. An untrusted JSON is never read for GPS/people either.
Summary reports verified / re-paired / untrusted / unclaimed JSON counts; `plan.json`
carries `takeout_verification` and each group's `takeout_verdict`.

## Order inside one second

sub-seconds (EXIF SubSec or Pixel ms) > Apple BurstUUID > Apple RunTime >
counter in the original name (`IMG_1234`, `WA0007`) > original name > path hash.
Only groups that collide get `_0001`, `_0002`... A name already in the
destination counts as the first of its second; new files continue after it.
