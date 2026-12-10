# Date sources, timezones and validation

All names use the **local wall-clock time of capture**. UTC sources are
converted with `--tz` (IANA zone, DST-aware via `zoneinfo`).

| # | Source | Tag / origin | Timezone | Confidence |
|---|---|---|---|---|
| 1 | XMP sidecar | `photoshop:DateCreated`, `exif:DateTimeOriginal`, `xmp:CreateDate` (Apple Photos export, osxphotos, Lightroom) | local (+offset) - reflects dates the user adjusted | high |
| 2 | Google Takeout json | `photoTakenTime.timestamp` (own sidecar only) | UTC -> local | high |
| 3 | EXIF | `DateTimeOriginal` + `SubSecTimeOriginal` (+`OffsetTimeOriginal`) | local | high |
| 4 | Apple QuickTime | `Keys:CreationDate` (`com.apple.quicktime.creationdate`) | local + offset | high |
| 5 | Embedded CreateDate | `ExifIFD:CreateDate`, `XMP-xmp:CreateDate` (stills) | local | medium |
| 6 | QuickTime CreateDate | `QuickTime:CreateDate` (videos) | UTC by spec -> local; **local** when it equals a *camera* (non-Google) filename time (many Android phones) | medium |
| 7 | Filename | see below | per pattern | medium/low |
| 7b | GPS | `GPSDateStamp`+`GPSTimeStamp` | UTC -> local | medium |
| 8 | Folder | Apple "Moments" `Lisboa, 3 de junho de 2015`, `May 9, 2013` | date only | low |

File-system times (mtime/birthtime) are **never** used: copies, syncs and
downloads reset them.

## Filename patterns (first match wins)

| Pattern | Example | Time zone |
|---|---|---|
| Google Photos download | `20090105_120000_ABCDEF12.mp4`; also `3_...`, `Copy of 3_...`, `Copy of Copy of 3_...`, `...ABCDEF12(2)`, with or without `.nsfw` | UTC |
| Pixel | `PXL_20230812_005706479.jpg` (ms used for ordering) | UTC |
| WhatsApp | `IMG-20200315-WA0031.jpg` | date only (receiving phone), counter orders the day |
| Unix timestamp | `RPReplay_Final1700000000.mp4` (iOS screen recording), `1700000000.mp4` | UTC |
| Camera/phone | `IMG_20190509_154733.jpg`, `VID_20140612_101530.mp4`, `Screenshot_20190919-053857.jpg`, `BURST20190216172030` | local |
| Separated | `2012-11-02 23.58.26.mp4` (Dropbox), `signal-2020-10-26-163832.jpg`, `2016_01_30_11_49_15.mp4` | local |
| Date only | `holiday 2019-07-04.jpg` | date only |

The Google core is matched anywhere in the stem, bounded by start/`_`/space before and
end/`(n)` after (not after a letter+`_` such as `IMG_`). A Google-shaped name is **always UTC**,
is never evidence that "the device wrote local time" in the QuickTime CreateDate (the name was
derived from that very value), and is not a separate consensus vote when the QuickTime raw time
equals it (same origin = one vote); an XMP/Takeout date therefore wins over them.

Digits are anchored, so `IMG_1234`, `DSC_12345678` are not dates.

## Validation

Rejected candidates (the next source is used, the reason is recorded):
- empty / `0000:00:00`, year < 1901, `1900/1901-01-01`, `1904-01-01`
  (QuickTime zero), `1970-01-01 00:00:00`, `2036-01-01 23:59:59` (ExifTool sentinel);
- more than 2 days in the future;
- camera clock-reset days (2000/2001/2002/2010/2015-01-01) when a camera Make is present;
- older than the format allows: portrait full-HD video < 2011, landscape
  full-HD video < 2005, camera EXIF < 1995, HEIC < 2015; codec floors (VP9/HEVC
  2013, AV1 2018) **only for camera-native files** - a VP9 made by Google from a
  2009 GoPro clip is still a 2009 clip.

Flags that send a file to review:
- `conflict`: another medium/high source differs by > 1 day, or by a whole number
  of hours (1-14 h: a UTC/local mix-up);
- `uncorroborated`: re-encoded by a service (Google/WhatsApp/ffmpeg handler),
  no camera data and no date in the name - the only date may have been invented
  during re-encoding.

Informational only: an XMP sidecar date that differs from the embedded EXIF
(the user adjusted it in Photos - the sidecar wins).

**Consensus:** when two independent sources agree (±2 min) against the
first-priority one, they win (e.g. Apple Photos interpreted a phone's local
QuickTime time as UTC and wrote an XMP 3 h off; QuickTime + filename agree).
The file is organised and listed in `review.csv` as "corrected by consensus".

## Order inside one second

sub-seconds (EXIF SubSec or Pixel ms) > Apple BurstUUID > Apple RunTime >
counter in the original name (`IMG_1234`, `WA0007`) > original name > path hash.
Only groups that collide get `_0001`, `_0002`... A name already in the
destination counts as the first of its second; new files continue after it.
