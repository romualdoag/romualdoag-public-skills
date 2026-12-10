# DEVLOG - media-sensitive

Improvement loops: each confronts the skill with an existing project, finds a gap, changes the code
and adds a test (`tests/run_tests.py`). Target: >= 10 loops; S02 logged the first ones, S03 (apply/undo) adds 8-13.
Real-model validation is pending (no onnxruntime/weights in the development environment).

| # | Confronted with | Gap found | Change | Test |
|---|---|---|---|---|
| 0 | S01 research note (NudeNet, LAION head, AdamCodd) | single score or one model would flag art/beach as `sensitive` | `sensitive` only when detector AND second opinion agree; second missing -> review only | tier rules (7 checks) |
| 1 | NudeNet reference `nudenet.py` | pip package drags OpenCV | own numpy decode + class-agnostic NMS (0.25/0.45), pad-to-square done by ffmpeg; FACE_* dropped | decode test (skips without numpy) |
| 2 | OpenNSFW2 downloader (no checksum) | weights fetched without integrity pin | `models.json` + `fetch_models.py`: SHA-256 and size verified, mismatch deleted and refused, null hash refused unless `--allow-unpinned`, https only | 9 fetch checks |
| 3 | LAION CLIP head (TF SavedModel) | no ONNX; SavedModel shards cannot be validated without TF | not implemented; AdamCodd ViT fallback wired, CLIP entries kept as `planned` (see thresholds.md) | n/a - pending S04 |
| 4 | Research section 5 (sampling) | scene frames on top of even points double count and can flood | `merge_sample_times`: evens always kept, scene frames 0.08 s after the cut, cap 60, 0.5 s dedup | dedup + 22-frame video test |
| 5 | Video glitch/blend frames | one hit frame in a video is weak evidence | `unit_tier`: >= 2 hit frames >= 1 s apart or one very strong frame, else review | 4 video checks |
| 6 | organize skill (iCloud placeholders, `--min-age`) | reading stubs triggers downloads; files mid-sync | same skip rules applied to whole groups, `*.photoslibrary` refused, `--out` inside root refused | refusal + read-only tree checks |
| 7 | Report privacy (research risk 10) | explicit class names in reports | report shows only a coarse label; blurred thumbnails (256 px, gblur 10) by default, `--no-blur` warns | blur gradient test |
| 8 | media-organize `apply.py` (journal, stale-plan refusal) | organize checks only size+mtime | apply re-hashes every selected file; same-size/same-mtime tampering is refused | stale-plan tests (size, sha, missing) |
| 9 | Sidecar naming (XMP/AAE/Takeout JSON) | `IMG.heic.json` would lose its pairing if marked as `IMG.heic.nsfw.json` | sidecars named after a member's full name follow its marked name (`IMG.nsfw.heic.json`) | unit rename test |
| 10 | Re-running an applied plan | second run could create `.nsfw.nsfw` or fail on missing sources | marker idempotent; sources applied by an earlier run (journal) are skipped | idempotency tests |
| 11 | Destructive step safety (trash-cli / git clean ideas) | delete should never be one flag away | purge is a separate command: `--yes` + token printed by the tool + journal-only + sha match | 6 purge tests |
| 12 | Partial-unit failure | half a Live Photo renamed leaves a broken pair | unit rolled back on any failure; collisions refuse the whole unit | collision tests |
| 13 | Undo after purge | silent partial restore | undo restores units whole, refuses changed targets, lists purged files as not restorable | undo tests |
| 14 | media-organize date priority (S03b) | `move` filed everything under `sem-data/` because scan recorded no date; `os.rename` can overwrite a file that appears after the existence check | scan.py records `capture_date`/`date_source` via shared `medialib.resolve_date` (only status `ok`, else null); `move_file` = `os.link` + verify + unlink (copy path: `open(tmp,"xb")` + fsync + link; no-hardlink FS: exclusive-create copy) | date tests (EXIF, XMP>EXIF, filename, none) + simulated dst-appears tests |
| 15 | Real weights (NudeNet 3.4.2 sdist, AdamCodd config.json) | label order, I/O shapes, ViT preprocessing and EXIF orientation were assumptions | all confirmed against the real ONNX files; `models.json` ViT `verified: true` (scope limited in its note); no code change needed; Python 3.15 has no onnxruntime wheel, documented | `tests/test_real_models.py` (37 checks, skips without models) |
| 16 | Photos-library guard in code (X01) | local `in_photoslibrary` ignored symlinks and `undo.py` had no check | local variant replaced by the shared `medialib` helper (same behaviour in scan/apply/undo); `move_file` and the undo journal refuse bundle paths; `--dest`/quarantine checked after symlink resolution | `tests/test_photos_guard.py` (synthetic `X.photoslibrary`: source, destination, symlink into it, mixed case; asserts REFUSED + sha256/mtime of every fixture unchanged; mutation-checked) |
| 17 | Live Photo/HEIC exclusion (S09, user rule) | HEIC and Live Photo units were decoded and scored | new `exclusion.py`; `scan.py` excludes by extension, `ftyp` header, exiftool FileType/MIMEType and ContentIdentifier/MediaGroupUUID (whole folder+stem unit) before any decode; `plan.json` `excluded`, summary count, no thumbs; `apply.py`/`undo.py` refuse excluded paths and re-check files themselves; unreadable metadata -> skipped (fail closed) | `run_tests.py` exclusion block: HEIC, HEIC renamed .jpg, JPG+MOV and HEIC+MOV Live pairs, orphan motion MOV, plain JPG/MP4; mock classifier call log proves only plain files reach it; no thumbs; apply/undo/review.csv refusals |

Open items for later cards: HEIC grid decode and ContentIdentifier Live Photo linking are implemented
but untested with real files; no resumable cache or
`--dense` mode yet; calibration on real data is S04 (label order, ViT preprocessing and EXIF rotation were verified in S02b).
