# Grouping: one unit = one capture

`scan.py` renames every file of a **unit** to the same base name
(`YYYY-MM-DD_HHMMSS`). A unit must therefore hold exactly one capture: the
photo/video itself plus the files that are provably *the same moment* (Live
Photo motion part, RAW of a JPEG, edited render) and the sidecars that describe
them. Sharing a file name is NOT evidence: camera counters restart
(`IMG_1234.HEIC` of one year + unrelated `IMG_1234.MP4` of another), screenshots
(`IMG_1234.PNG`) reuse the counter of photos, and Takeout folders mix both.

**Ambiguity -> separate units, never merge.** A file left alone is still
organised by its own date; a file merged into the wrong unit silently takes a
date that is wrong by days or years.

## Building blocks

1. **Atom** = one media file + the sidecars it owns. Grouping first reads the
   metadata of every media file (exiftool, read-only), then pairs atoms. Atoms
   are linked by typed edges; each atom has **at most one edge of each type**,
   so units can never chain (max: RAW + still + Live video + edited renders).
2. **Capture time for grouping** ("evidence time") - only sources written at
   capture, never names or folders (two files with the same stem have the same
   name-derived date by construction, so it proves nothing):
   EXIF `DateTimeOriginal`, Apple `Keys:CreationDate`, embedded `CreateDate`
   (stills), the file's **own** Takeout `photoTakenTime`. QuickTime
   `CreateDate` is NOT used (UTC or local depending on the device: a `--tz`
   mismatch would split true pairs or join false ones). Sentinels/bad dates
   are ignored. XMP sidecars are not used here (they are user-adjusted and are
   assigned only after units exist).
   Two files are compared **like with like**: Takeout json vs Takeout json when
   both have one (both UTC - `--tz` and travel do not matter), else camera clock
   vs camera clock (DTO / `Keys:CreationDate`), else the camera clock vs the
   Takeout time converted with `--tz`. (A HEIC shot abroad carries the local
   clock there; its MP4 often has only the json: comparing those two would
   split a true pair by the travel offset.)
3. **Live ID** = Apple `ContentIdentifier` (still: MakerNotes; video:
   `Keys:ContentIdentifier`) or `MediaGroupUUID`.

## Edges (positive evidence)

| # | Edge | Joins when | Tolerance |
|---|---|---|---|
| E1 | **Live Photo** still (`jpg/jpeg/heic/heif`) <-> video (`mov/mp4`), same folder | (a) both have a Live ID and they are **equal**: exactly these two files carry it in the folder (any stem), or, for same-folder copies, one still and one video with the same core name and copy marker (see below); or (b) same stem, at most one side has a Live ID, and both evidence times agree | (a) times must not contradict: unknown on one side, video from 6 s before to 2 s after the still (O22), or a whole quarter-hour offset <= 14 h (+-2 s; UTC/local mix-up). (b) <= 2 s, no offset allowance |
| E1c | **Takeout Live Photo** still (`jpg/jpeg/heic/heif`) <-> short video (`mov/mp4`), same stem, same folder | neither side has a Live ID, the video is short (<= 4.5 s, the same evidence `media-convert` rule N4b uses: Takeout strips the ID and the clocks disagree), each side has exactly one candidate of this type, and the known evidence times do not contradict | unknown on either side is fine; <= 2 s, or a whole quarter-hour offset <= 14 h (UTC/local mix-up). Far-apart times (years, not hours) stay separate |
| E2 | **RAW + rendition** (`dng/cr2/...` <-> `jpg/jpeg/heic/heif/tif/tiff`) | same stem, both have an evidence time | <= 1 s (same shutter, same clock) |
| E3 | **Apple edited render** `IMG_E1234.*` -> original `IMG_1234.*` of the same kind (still -> still, video -> video) | the name matches and the times do not contradict (unknown on one side is fine: Apple renders often lose EXIF) | <= 2 s |
| E4 | **Edited copy** `<stem>-edited`, `-editado`, `-editada` (+ optional `(n)`) -> original `<stem>.*` of the same kind | the name matches AND the copy has its own evidence time that agrees (Takeout copies can be unrelated re-uploads; no time -> separate, review) | <= 2 s |

Pairing is **mutual and unique**: an edge is accepted only if each side has
exactly one candidate of that type. Two candidates (two videos with the same
stem and time, two stills with one Live ID, a duplicate copy) -> no edge.
A Live ID shared by two stills with no matching video, or an ambiguous
name match, links nothing.

**Live window (O15, widened by O22).** Apple records ~1.5 s of video before and ~1.5 s after the
shutter, so the motion part's start time is normally *before* the still's time;
Takeout json times have 1 s resolution and the two clocks are rounded
independently. A02c showed real equal-ID pairs starting 5 s before the still, so
with an equal Live ID the video may start up to **6 s before** the still
(1.5 s + rounding + clock slack, with margin) and up to
2 s after it; a 7 s gap is two captures. The after-side stays tight because
nothing in the recording model puts the video start after the shutter.

**Short motion without a Live ID (G4).** Google Takeout strips the
`ContentIdentifier` from Live/motion videos, and the remaining clocks often
disagree (Takeout json vs camera clock, or no time at all on the video), so E1b
cannot fire. `media-convert` already treats such a file as a probable Live
motion part (rule N4b: <= 4.5 s video + same-stem still); organize pairs them the
same way (E1c) so the unit keeps one name and convert/sensitive see the same
pair. Both sides must be ID-free (a video that still carries an ID pairs only
via E1a, never by stem alone), the duration must be known and <= 4.5 s, the
pair must be unique - two stills for one short video, or a second candidate of
any type on either side, link nothing - and the known evidence times must not
contradict (unknown on either side is fine; otherwise <= 2 s or a whole
quarter-hour offset <= 14 h, the UTC/local mix-up allowance E1a already uses).
A 3-year gap is two captures, not clock slop: it stays separate.

**Same-folder copies (O15).** When 3-4 files share one Live ID
(`IMG_1.HEIC`, `IMG_1(1).HEIC`, `IMG_1.MP4`, `IMG_1(1).MP4`), the name decides:
the copy key is the stem without a trailing `(n)` / ` (n)` counter and without
a `Copy of` prefix, plus the copy marker (counter n, or "copy"). A still and a
video pair only when both core and marker are equal and each is the single
candidate for the other (times must still not contradict). Leftovers stay
single units (2 stills + 1 video -> 1 pair + 1 single); no name match ->
all separate. A unit never holds more than one still + one video.
nothing. There is no transitive merge: edges link single files, never groups.

**Across Takeout parts (O02).** A real export arrives as several `Takeout *`
zips whose `<service>/<album>/` folders repeat in every part (`Takeout/Google
Fotos/Beach` in part 1 and in part 2). Folders below the first `Takeout*`
component whose (export root, relative path) pair matches are *sibling parts*:
the export root is the folder that CONTAINS the `Takeout*` folder, so two
different exports with the same album name never match. Only real Takeout root
names count (`Takeout`, `Takeout (n)`, `Takeout-n`, `Takeout N` with 1-3 digits
as macOS Archive Utility writes `Takeout 2`, `Takeout 3` - a 4-digit `Takeout 2019`
is a user folder, never a part; the `Takeout*` folder itself without a service
child below it is not a part either), only below the scan root.
A photo's `.json`, its Live partner or its `-edited/-editado/-editada` copy is
matched there when the own folder has none. Only exact own-name json forms
travel across parts (`name.ext.json`, `name.ext.supplemental-metadata.json`,
with the `(n)` counter / bracket-swap forms) - never the `stem.json`
heuristic, never truncation, never a json already ambiguous in its own folder.
Matching is two-pass over the whole key group: a candidate attaches only when
the file has exactly one candidate AND that json has exactly one claimant
(in-folder claims count); otherwise nobody attaches and the file is counted in
the summary ambiguous line (counts, never names). The album key never merges
anything on its own. Live still+video pairs follow
E1a (equal Live ID, times not contradicting) or E1c (no Live ID either side,
short video, known times not contradicting), exactly one still and one video
per stem; edited copies follow E4 with the same time rule, join the original's
unit and never date it - the unit date stays the original's. Anything left
without a json is warned about (counts, never filenames) instead of guessed.

Separate units, always:
- Takeout JSONs sharing one `title` whose files have different EXIF
  `DateTimeOriginal` dates (title collision, #676): each keeps its own
  EXIF+JSON date and a `title collision` flag; `title collisions split: N` in
  the summary;
- same stem + different Live IDs;
- same stem + evidence times beyond tolerance (or missing on either side, unless E1a/E1c/E3);
- same stem + different media kinds without a Live ID / RAW relation
  (HEIC/JPG + PNG screenshot, JPG + HEIC copy, MOV + MP4);
- a candidate that is not unique.

## Sidecars

| Sidecar | Owner |
|---|---|
| Takeout json | exactly the file it names (`medialib.takeout_json_for`, own-name strategies only). A json claimed by several files: the one whose full name (with extension) it carries; otherwise nobody (reported as ambiguous). Every json keeps its own file's extension in the new name: `<final>.mp4.json`, `<final>_edit.jpg.json`. |
| `name.ext.xmp` (osxphotos) | that file |
| `<stem>.xmp`, `<stem>.aae`, Apple `IMG_O1234.aae` | all atoms with that stem; if they ended in ONE unit -> that unit; else the single still (image) among them; else nobody (reported as ambiguous, never guessed) |

A sidecar that names no file is reported as `orphan sidecar` (as before);
an unattached `.xmp`/`.aae` is also counted in the summary `WARNING` (counts only).
The album-level `metadados.json` / `metadata.json` Takeout writes next to the
media describes the album, not a photo: it is listed in `ignored` as album
metadata, never as an orphan sidecar, and no date is read from it.
Nothing assigned is ever dropped: every scanned file appears exactly once in the
plan (operation or `ignored` with a reason).

## Unit date and names

- Main file: non-RAW still, then RAW, then video (then path).
- The unit date is resolved from the main file with the unit's XMP and the main
  file's own Takeout json (falls back to a partner's json only inside a unit,
  i.e. after the partner proved the same capture).
- Members: `<final>.<ext>`; edited renders/copies: `<final>_edit.<ext>`; each
  sidecar follows its owner (`<final>.xmp`, `<final>.jpg.xmp`, `<final>_edit.aae`).
- `--min-age` holds back the whole final unit if any of its files is fresh.

`media-sensitive` groups by capture with the same shared builder in its own
`scan.py` (S08), after the S09 Live/HEIC exclusion (which stays stem-based and
fail-closed).
