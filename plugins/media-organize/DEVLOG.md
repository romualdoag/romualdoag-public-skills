# DEVLOG - media-organize

Improvement loops: each one confronts the skill with an existing project,
finds a gap, implements it and adds a test (`tests/run_tests.py`).
Research notes behind the sources are summarised in the plugin README.

| # | Confronted with | Gap found | Change | Test |
|---|---|---|---|---|
| 0a | Real Apple Photos export (sample, read-only) | VP9 codec floor marked genuine 2009 GoPro clips as impossible - the codec dates the **re-encode**, not the capture | codec floors only for camera-native files; `is_transcoded()` (Google/WhatsApp/ffmpeg handlers) | sample: 2009 clips organised |
| 0b | Real sample | portrait 1080x1920 videos dated 2008/2010 slipped through | portrait full-HD floor 2011 vs landscape 2005; `uncorroborated` flag | sample: 9 to review |
| 0c | Real sample: `RPReplay_Final1700000000.mp4` | Unix timestamps in names ignored; 15-year conflict silently accepted | Unix-time pattern; `conflict` (> 1 day) sends to review | synthetic RPReplay |
| 0d | Real sample: two copies of one video with XMP 3 h apart | UTC/local mix-ups invisible | whole-hour conflict detection; per-pattern filename timezones (Google download / Pixel = UTC) | GOPR/Google/VID cases |
| 0e | Real sample (Android phone) | Apple Photos read a phone's local QuickTime time as UTC | "device wrote local time" + consensus of 2 sources over the sidecar | `VID_20140612_101530` |
| 1 | GooglePhotosTakeoutHelper / Neo `json_metadata_matcher` | only part of Takeout's sidecar naming handled; risk of borrowing a related photo's json | bracket swap `image(1).jpg`->`image.jpg(1).json`, `.supplemental-metadata`, truncation, NFC names, Pixel `.MP.jpg`; heuristic (`-edited`) matches deliberately NOT used (Neo issue #139) | L1 (4 checks) |
| 2 | GPTH `guess_extractor` | missing patterns; loose regex could read random digits as dates | explicit pattern list with digit anchors and range-checked months/hours | L2 |
| 3 | GPTH Neo `_isInvalidOrSentinel` + research inferences | 1900/1901 sentinels, camera clock resets, no GPS cross-check | sentinels, clock-reset days with Make, GPS time as a candidate | L3 |
| 4 | sortphotos / ExifTool SubSec / research Q5 | order inside one second ignored Pixel ms and name counters | order key: subsec, Pixel ms, burst, RunTime, numeric counter, name, hash | L4 |
| 5 | wa-date-restore | WhatsApp files (date only) always sent to review | `--accept-date-only` -> `_000000`, ordered by WA counter | L5 |
| 6 | kdeldycke `rename-with-dates` (APFS note) | in-place runs: a file collided with itself; case-only renames fail on APFS | self-collision ignored; case-only rename through a temporary name | L6 |
| 7 | photo-archive-kit (`organize-photos`) | journal not human-friendly | `mapping.csv` (old, new, SHA-256) after apply | L7 |
| 8 | Research pitfalls (iCloud "Optimize Storage") | reading a placeholder triggers a download / fails | dataless (`SF_DATALESS`) and sparse stubs skipped with a reason | L8 |
| 9 | Phockup / Apple export conventions | `IMG_O1234.AAE` and edited renders `IMG_E1234` split from originals | AAE O-name pairing; edited render -> `<name>_edit.ext` | L9 |
| 10 | osxphotos sidecars | `IMG_1234.JPG.xmp` and offset-less `xmp:CreateDate` | double-extension sidecars keep their style (`.jpg.xmp`) | L10 |
| 11 | ExifTool `-P` / Elodie | file dates must survive the copy | verified (copy2); `--set-file-date` optional | L11 |
| 12 | User context: iCloud syncing, multi-day Takeout | half-synced files and split zip parts | `--min-age` (default 10 min) applied to whole groups; warning for Takeout media without json | L12 (3 checks) |
| 13 | media-sensitive (U2 decision 3): `.nsfw` rename marker and `_sensivel/` folder | organize would drop the marker, mis-parse filename dates and mix segregated files into `DEST/YYYY` | marker kept on every unit member, ignored by date/sequence/collision logic; `_sensivel/` skipped unless `--include-sensitive`, then `DEST/_sensivel/YYYY/` | O03 (12 checks in run_tests.py) |
| 14 | Photos-library guard in code (X01) | only `scan.py` checked, case-sensitively; `apply.py`/`undo.py` would write into or delete from a bundle if a plan/journal pointed there | one shared helper `medialib.refuse_if_photos_library` (as given, absolute and symlink-resolved, case-insensitive) checks every source, destination and journal path before anything is touched; scan/recover_dates skip bundles case-insensitively | `tests/test_photos_guard.py` (synthetic `X.photoslibrary`: source, destination, symlink into it, mixed case; asserts REFUSED + sha256/mtime of every fixture unchanged; mutation-checked) |
| 15 | Real-library audit A02 (O05): Google download-name variants | `N_<google>`, `Copy of N_<google>`, `<google>(2)` missed the end-anchored UTC pattern, fell to the camera-local one; QuickTime raw == name then meant "device wrote local time" and consensus overrode correct XMP/Takeout (~9.5% of groups shifted by the tz offset) | Google core matched anywhere in the stem (start/`_`/space ... end/`(n)`), always UTC; never device-local evidence; name derived from QuickTime raw is not a second consensus vote | `run_tests.py` O05 (5 variants x 2 time zones with XMP at the local time, no-XMP run, unit negatives for IMG_/VID_/PXL_/WhatsApp/Unix); fails on the old code |

Corrections made to the tests themselves: two expected UTC->local values were
computed wrongly by hand (the code was right) - fixed after checking with
`datetime.fromtimestamp`.
