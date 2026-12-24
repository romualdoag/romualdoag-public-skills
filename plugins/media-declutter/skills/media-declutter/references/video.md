# Video review signals (DECLUTTER-VIDEO, #641)

Opt-in only (`declutter_scan.py --video`, off by default). It looks for
forwarded, motivational, ad and meme videos and lists them only as class
`review`, subclass `forwarded video`; it never raises a row to
`junk-candidate`, never preselects and never moves or deletes anything.

## Decision layers

1. **Keep vetoes win:** camera or Android make/model, exposure, GPS,
   favorites. A vetoed unit is never decoded.
2. **Screen recordings:** a separate class (`screen_recording`), unchanged and
   never treated as forwarded video.
3. **Weak signal families** (at least two independent families are required
   to list a clip):
   - **provenance**: downloader file names (strong cue) or social/platform
     tokens in names; WhatsApp origin alone is never provenance;
   - **structure**: static image (freeze ratio >= 0.85), slideshow cut rate or
     black bars/pillarbox (`freezedetect`, `scdet`, `cropdetect`);
   - **burned text**: local OCR flags only (a caption line of 3+ words,
     handle/URL, broadcaster phrase, or multi-word motivational / call-to-action
     phrase); generic two-word signage and date-only overlays are ignored;
   - **speech**: optional speech keywords (absent by default).
4. **`likely`** needs a strong cue in addition to two families: a downloader
   file name or a multi-word motivational / call-to-action phrase. Other
   listed clips are `review`.

Short duration, low resolution, missing metadata and WhatsApp origin are
forbidden lone signals and never list a clip. Thresholds are uncalibrated
until DECLUTTER-EVAL (#636) measures them.

## Extraction and safety

- `clip_scan.py` runs **one local ffmpeg pass per video candidate**
  (`freezedetect`, `scdet`, `cropdetect`); a freeze still open at end of file
  is closed at the clip duration, so a fully static clip has freeze ratio 1.0.
- Local Tesseract OCR runs only on unresolved clips (one signal family, not
  already `likely`); a missing engine prints one warning and only removes the
  text signal. No OCR text is persisted: only boolean flags reach the plan.
- Cloud placeholders are never read; Live Photo units, vetoed clips and
  HEIC/HEIF are never probed. No network, no downloads/installs at scan time.
- Features are cached in the shared cache keyed by file identity, feature
  version and a digest of the extracted names (journal originals/Takeout
  titles) that drive provenance/OCR, so a resumed scan does not re-decode and
  never depends on run history; failed probes/OCR are not cached (`--cache ""`
  disables).
- `summary.txt` and `report.html` carry video counters only (probed, OCR
  analysed/failed, listed, likely); `plan.json`/`review.csv` stay private.

`clip_origin.py` is the pure decision function (like `social_stamp.decide`);
it takes already extracted facts and returns stable reason tokens.
