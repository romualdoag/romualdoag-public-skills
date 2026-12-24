# Batch repair driver (`scripts/repair_batch.py`)

`repair_batch.py` is the batch path from a `diagnose.jsonl` (from
`scripts/scan.py` or media-consolidate's repair stage) to verified
`<stem>_fixed.<ext>` copies, with the same safety model as the other stages:
plan -> dry-run -> explicit yes + token -> apply -> journal -> undo. Standard
library only; every subprocess uses an argument list (never a shell).

```bash
python3 -I scripts/repair_batch.py plan --diagnose plans/01-repair/diagnose.jsonl \
        [--out repair-plan.json]
python3 -I scripts/repair_batch.py dry-run --plan repair-plan.json [--out dryrun.txt]
python3 -I scripts/repair_batch.py apply --plan repair-plan.json --confirm TOKEN \
        [--dryrun dryrun.txt] [--journal journal.jsonl] [--jobs N]
python3 -I scripts/repair_batch.py undo journal.jsonl [--dry-run]
python3 -I scripts/repair_batch.py replace --plan repair-plan.json --journal journal.jsonl \
        [--dry-run | --confirm TOKEN] [--backup-dir DIR] [--out replace-dryrun.txt]
```

## Plan (`plan`)

Reads each line of `diagnose.jsonl`; healthy rows (`OK`), `SKIPPED` and
`INCOMPATIBLE_CODEC` (convert stage) never enter the plan. Recipe selection
uses the fields `diagnose.py` already recorded (`verdict`, `signature`,
`streams`, `decode_lines`, `decode_audio_only`, `decode_classes`,
`trailing_padding_bytes`) so no file is decoded a second time.

| Verdict / situation | Recipe | Action |
|---|---|---|
| `TRUNCATED` MP4/MOV/MKV/AVI | `remux` | `-c copy` readable part (`-fflags +genpts+discardcorrupt`, `+faststart`) |
| `TRUNCATED` JPEG | `reencode_jpeg` | re-encode what decodes with `-noautorotate`; a complete JPEG with trailing padding after EOI is trimmed losslessly (`trim_jpeg`) instead of re-encoded |
| `TRUNCATED` PNG | `reencode_png` | re-encode top rows |
| `TRUNCATED` WAV / `BAD_HEADER` WAV | `wav_header` | rewrite the RIFF/data header (`-c copy`) |
| `BAD_HEADER` PNG (CRC mismatch) | `png_fix_crc` | `scripts/png_fix_crc.py IN OUT` |
| `DECODE_ERRORS`, audio stream only (`decode_audio_only` or audio decoder lines) | `reencode_audio` | copy the video (`-c:v copy`), re-encode only audio with AAC at the source sample rate/channels (`-ar`, `-ac`, `-af aresample=async=1`, compatible `-b:a`), `-movflags +faststart -map_metadata 0`; journal reports the exact audio duration delta and the copied video stream is compared (codec/resolution/frame count/duration) |
| `DECODE_ERRORS` video/bitstream | `reencode_video` | targeted libx264 CRF 18 yuv420p + AAC 192k |
| `DECODE_ERRORS` JPEG/PNG | `reencode_jpeg` / `reencode_png` | re-encode what decodes (`-noautorotate` for JPEG) |
| `DECODE_ERRORS` audio-only file (MP3/FLAC/OGG/M4A) | `reencode_audio` | re-encode only the audio |
| `MISSING_INDEX` | `manual` | needs `untrunc` + a healthy reference clip from the same device (never attempted automatically) |
| `NOT_MEDIA`, HEIC/HEIF `missing mandatory atoms` / broken header, `ZEROED`, unsupported truncated container | `manual` | `restore from backup: ...` with the reason; no output is created |

The planner also re-checks a `TRUNCATED` JPEG with a cheap marker scan (SOI,
last EOI, tail): a complete image followed only by padding is trimmed
losslessly; an EOI at the very end means the row is not broken and is skipped.

`repair-plan.json` is deterministic (`sort_keys=True`, items sorted by source
path). Each item carries `path`, `sha256`, `size`, `mtime_ns`, `verdict`,
`signature`, `recipe`, `manual`, `lossless`, `output`
(`<stem>_fixed.<ext>` beside the original), `reason` and `params` (for
`reencode_audio`: `sample_rate`, `channels`, `bitrate`, `has_video`). The
plan also records `diagnose_path` and `diagnose_sha256` for staleness checks.

## Dry-run (`dry-run`)

Refuses a stale plan (source/diagnose changed, exit 5), prints counts per
recipe and per manual reason, the disk forecast (outputs are new files; need
is bounded by the source sizes, free bytes per volume) and the confirmation
token: first 8 hex of `SHA-256(plan bytes + dry-run bytes + b"repair")`. The
report is written to `dryrun.txt` (the token is printed, not stored in it).

## Apply (`apply`)

Requires `--confirm TOKEN` from the matching dry-run (missing/wrong token or a
plan edited after the dry-run exits 6; a stale plan exits 5). Before touching
anything it re-verifies `diagnose.jsonl` and every source file's size, mtime
and SHA-256 against the plan. Recipes run with `--jobs N` (default 4; `1` is
serial); workers write a hidden temp beside the output and the main thread
commits in plan order (journal append + flush + fsync, then rename to
`<stem>_fixed.<ext>`), so the journal is byte-identical for any N and
resumable after a kill. Ctrl+C exits 130 with the journal kept.

Every output is checked before it is kept:
- `diagnose.py --full --json` must return `VERDICT: OK`;
- lossless recipes (`remux`, `wav_header`, `png_fix_crc`, `trim_jpeg`) compare
  the decoded pixels/audio MD5 (or the byte prefix for `trim_jpeg`) and stream
  codecs/layout; `reencode_audio` compares the copied video stream identity;
- the original is re-hashed after the recipe (never opened for writing).

Failures remove the output and are journaled as `failed`; manual rows are
journaled as `manual` without touching the file; successes are `created`
(output path, SHA-256, size, audio/duration deltas). A run with at least one
`failed` row exits 3 after writing the journal. Metadata is restored with
`exiftool -tagsFromFile IN -all:all -o TMP OUT` (never `-overwrite_original`);
JPEG re-encodes keep `-noautorotate` so copying `Orientation` is safe.

The journal (`journal.jsonl` by default) is rewritten atomically in plan
order at the end, so a resumed run is byte-identical to a full run.

## Undo (`undo`)

Reads the journal, keeps the latest `created` output per file, and deletes
only those files whose SHA-256 still equals the journaled `output_sha256` and
that are regular files (not symlinks) outside any `*.photoslibrary`. A
modified output is refused (exit 1, kept), a missing output is refused too
(exit 1; it may be offline/renamed, so the record stays armed with no `undo`
line and a later run retries), and anything the journal did not create is
never touched. `--dry-run` prints what
would be removed without changing anything. Successful removals append an
`undo` line (running undo twice is a no-op).

## Replace (`replace`, opt-in)

Replacement is a separate step with its own dry-run and token
(`SHA-256(plan bytes + journal bytes + replace dry-run bytes + b"repair-replace")[:8]`).
Only verified pairs are accepted: journal `created` output still matching its
SHA-256 and source still matching the plan SHA-256. Each pair goes through
`scripts/replace_original.py ORIGINAL FIXED --expect-sha256 H --keep-mtime
--move-fixed` (dry-run first, then for real). Under media-consolidate
(`MEDIA_CONSOLIDATE_STATE` set) or with `--backup-dir`, the backup goes to
`STATE/repair-backups/<rel>` (outside every source/work/dest root);
`replace-log.jsonl` in the backup folder records the absolute backup path.
The original's name/extension is kept and the replacement can be undone by
renaming the `<stamp>__<name>` backup back.

## Safety and exit codes

- Every path (diagnose, plan, journal, outputs, backup dir) is refused inside
  a `*.photoslibrary` bundle via the shared `medialib` guard.
- Originals are only read; only `<stem>_fixed.<ext>` files are created.
- Exit codes: 0 ok, 1 refused/failed, 2 usage, 3 some recipe failed (output
  removed and journaled), 5 stale plan/inputs, 6 token mismatch or missing
  approval, 130 interrupted.

## media-consolidate integration

`scan repair` writes `diagnose.jsonl`, then `repair_batch.py plan` writes
`plans/01-repair/repair-plan.json`. `dry-run repair` calls
`repair_batch.py dry-run` (token binds `repair-plan.json` + `dryrun.txt` +
`"repair"`). `apply repair` calls `repair_batch.py apply` with the same token,
journals `plans/01-repair/journal.jsonl`, maps exit 3 to
`applied-with-refusals`, and `report` shows `fixed` / `failed` / `manual`
counts (also in `--shareable`, counts only). Global undo runs repair last
(`sensitive -> convert -> organize -> dedup -> repair`) and calls
`repair_batch.py undo`; replacement remains an explicit opt-in step.
