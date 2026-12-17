# Apple Photos: export -> fix -> re-import

Apple Photos keeps the original bytes, the edits and the album
organisation **inside** its library. `media-organize` never works there:
every script refuses any path inside a `*.photoslibrary` bundle. Refuse the
request immediately from the path alone - never list, Glob, Read or run a
command inside the bundle (or its parent) to inspect it; explain the export
paths below and ask for the exported folder instead. Export first, organise
the export, and only then decide whether anything goes back into Photos.

> Confirmed against O02 (#54, merged as #78): `summary.txt` WARNING lines
> carry counts only, never file names, and XMP/AAE sidecars with no media
> file are reported as
> `WARNING: N XMP/AAE sidecar(s) with no media file (X orphan, Y ambiguous...)`.

There are two safe export paths. Both give `scan.py` the same thing: the
original files plus XMP sidecars holding the date as shown in Photos.

## The two paths

**A. Photos.app: *File > Export > Export Unmodified Original*.**

Tick **Export IPTC as XMP**. Export originals, not edited renders: the XMP
carries the date (and title/caption/keywords) as shown in Photos, and the
scan uses it first (priority 1 in
[date-sources.md](date-sources.md)).

**B. `osxphotos export` (MIT, command line).**

Same result without clicking through albums: originals plus XMP sidecars
(`IMG_1234.JPG` + `IMG_1234.JPG.xmp`), Live Photo still + motion kept as a
pair, folder layout of your choice. See `osxphotos export --help` and the
osxphotos docs for the flags; the only requirement from this skill's side
is: original bytes + one XMP per photo, everything in regular folders.

| What | A: Export Unmodified Original + XMP | B: `osxphotos export` |
|---|---|---|
| Original bytes | yes | yes |
| Date as shown in Photos | yes, in the `.xmp` (sidecar wins over EXIF) | yes, in the `.xmp` (incl. offset-less `xmp:CreateDate`) |
| Live Photo still + motion | exported as a pair, re-linked by `ContentIdentifier` (see [grouping.md](grouping.md)) | same; osxphotos names the sidecar `name.ext.xmp`, which the scan attaches to that file |
| RAW + JPEG, bursts, AAE edits (`IMG_O1234.AAE`, `IMG_E1234.*`) | exported alongside; AAE/renders re-join by stem rules | same |
| Albums | one export per album (folders by hand) | albums can become folders in one run |
| Without the XMP | **date loss**: user-adjusted dates fall back to EXIF silently | same if XMP export is turned off |

Either path without the XMP is the failure mode: a photo retitled,
re-dated or keyworded in Photos exports with the **old** EXIF date, and
the scan has no way to know an adjustment existed. Re-export with the XMP
instead of fixing dates by hand.

## Step by step (Photos.app)

1. In Photos, select the library or album. *File > Export > Export
   Unmodified Original*, tick **Export IPTC as XMP**, export to
   `~/Pictures/photos-export/` (any regular folder, never the organise
   destination).
2. Run the scan (any shell, `--min-age 0` only for a finished export):
   ```bash
   python3 -I scripts/scan.py ~/Pictures/photos-export --dest ~/Pictures/organised \
       --out ~/Pictures/plan-photos --tz America/Sao_Paulo
   ```
3. Read `summary.txt`. A line
   `WARNING: N file(s) look like Apple Photos exports without an XMP sidecar`
   means those `IMG_/VID_` files have no `.xmp`: if they came from Photos,
   re-export that album **with** the XMP checkbox before approving the plan.
   (Heuristic by name only; camera originals named `IMG_` trigger it too -
   the wording says *look like*.)
4. Continue as usual: `review.csv` -> `recover_dates.py` -> `apply.py`
   (`--apply` only after the user approves; default is dry-run).
5. Keep the export folder until the organised tree is verified
   (`mapping.csv`, spot-checks), then archive or delete it by hand. The
   skill never deletes sources.

## Step by step (osxphotos)

1. Export originals with XMP sidecars into a regular folder
   (`osxphotos export --help` for the exact flags of your version).
2. Same scan/review/apply flow as above. `name.ext.xmp` sidecars attach to
   their file; `<stem>.xmp` / `<stem>.aae` / `IMG_O1234.AAE` attach by the
   rules in [grouping.md](grouping.md). Ambiguous sidecars are reported,
   never guessed.
3. The same WARNING applies: no XMP, no adjusted date.

## Re-import caveats

- Re-importing the organised tree into Photos **creates new items**: new
  identities, no shared albums history, faces/people and manual albums do
  not transfer. Prefer keeping the organised folder as the master and the
  old library as backup.
- Live Photos re-import as a pair only when the still + motion share the
  stem and arrive together; keep both files, do not rename one half.
- AAE edit history does not re-import as editable history; the exported
  render is a new photo. Export the edited renders too if the look matters.
- XMP sidecars do not re-import dates into Photos reliably: the file's own
  EXIF is what Photos reads back. If re-import matters, stamp the approved
  date into the EXIF of the organised **copy** itself first
  (`exiftool -overwrite_original "-EXIF:DateTimeOriginal=YYYY:MM:DD HH:MM:SS" "-EXIF:CreateDate=YYYY:MM:DD HH:MM:SS" COPY.jpg`
  only on copies, never on originals), then import. Writing the date into
  the sidecar is not enough here: that leaves the copy's EXIF (the date
  Photos reads) unchanged. (Without re-import, keep
  the date in the copy's XMP sidecar instead of touching bytes - see
  [date-recovery.md](date-recovery.md).)
- iCloud: import with sync on duplicates everything to every device.
  Import small, verify, then continue.

## Troubleshooting

| Symptom | Likely cause | Fix |
|---|---|---|
| Dates are the old camera dates, not the Photos dates | exported without XMP | re-export with *Export IPTC as XMP* / XMP export on |
| `WARNING: ... without an XMP sidecar` | same as above, or plain camera files named `IMG_` | re-export the Photos albums; ignore for real camera dumps |
| `orphan sidecar` / `ambiguous sidecar` in `ignored` | XMP names no file, or one stem covers several captures | attach by hand (grouping.md), never auto-merge; the scan also warns `WARNING: N XMP/AAE sidecar(s) with no media file (X orphan, Y ambiguous...)` (counts only, O02 #54) |
| Live still + video organised apart | Takeout stripped the `ContentIdentifier`, or copies share one ID | same-folder copies pair by core name + marker (O15); Takeout Live pairs by E1c; hand-check the rest |
| Everything lands in `_revisar/` | no usable date (re-encoded, screenshot, reset clock) | `recover_dates.py`, then `--overrides` after user approval |
