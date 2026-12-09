# DEVLOG - media-sensitive

Improvement loops: each confronts the skill with an existing project, finds a gap, changes the code
and adds a test (`tests/run_tests.py`). Target: >= 10 loops; this card (S02) logs the first ones.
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

Open items for later cards: HEIC grid decode and ContentIdentifier Live Photo linking are implemented
but untested with real files; image EXIF rotation is not applied explicitly; no resumable cache or
`--dense` mode yet; label order and ViT preprocessing need real-weight confirmation (S04).
