# Quality report (card C04)

What `apply.py` measures after the structural checks and before the commit. Code: `scripts/quality.py`.
Policy source: `scripts/quality.py` and user decision D4 (`decisions.md`).

## What is compared

| Item class | Check |
|---|---|
| re-encode | SSIM and PSNR over **every frame** (ffmpeg built-in `ssim` and `psnr` filters), VMAF when ffmpeg has libvmaf |
| remux | no SSIM (the video is a copy): SHA-256 of the decoded video of source and output must be equal; copied audio streams are compared packet by packet (`-c copy -f hash`). A difference is `fail` (bit-exactness lost) |

* Both inputs use `-noautorotate`, so a rotated source is compared unrotated on both sides.
* The reference goes through the same deterministic chain as the encode (`apply.video_chain()`: bwdif if planned,
  pad to even size, range-preserving scale, per-field chroma conversion for interlaced, `format=`), so the metric
  measures encode loss only. Interlaced sources stay interlaced (D3) and are compared frame for frame.
* Frames are paired by decode index (`settb=1/1000,setpts=N*1000` on both sides), not by timestamp. The structural
  checks already prove frame count and PTS digest equal; with timestamps a one-tick rounding difference would pair
  the neighbouring frame. Variable frame rate is therefore aligned. A run that compared a different number of frames
  than the output has is reported as a WARN.
* `--quality-sample N` (opt-in) compares N segments of 10 s (input-side `-ss`/`-t` on both inputs). Default is full
  length. Items already `done` in the journal are skipped on a rerun, so a long run resumes at item granularity.
* VMAF: `libvmaf` model `vmaf_v0.6.1` (`vmaf_4k_v0.6.1` for height >= 2160), with the distorted file as the first
  input. For HDR sources VMAF is informational only (the model was trained on SDR). Point
  `MEDIA_CONVERT_FFMPEG` at an ffmpeg that has libvmaf (for example ffmpeg-full) to enable it. Without libvmaf the
  result is recorded as `skipped (no libvmaf)`; that is not a warning.
* PSNR of identical frames is infinite; per-frame values are capped at 100 dB so means stay finite.
  "1 % low" is the lower nearest-rank 1st percentile of the per-frame values.

## Thresholds (PROVISIONAL - calibrated in audit A03 on real files)

| Metric | WARN below | Severe floor below |
|---|---|---|
| SSIM mean | 0.985 | 0.95 |
| PSNR-Y mean | 40 dB | 32 dB |
| PSNR-Y 1 % low | 34 dB | 25 dB |
| VMAF mean (SDR) | 93 | none |
| VMAF 1 % low (SDR) | 85 | none |

They live in the plan settings (`thresholds`). They are policy, not perception science: there is no primary source
for "VMAF >= 95 is transparent" (Netflix describes about 6 VMAF points as one just-noticeable difference), so VMAF
never reaches a severe floor. Synthetic test patterns say nothing about these thresholds; the tests assert the
pipeline only.

## What a result means (D4)

* below a WARN threshold: the item **is applied**, the journal record carries `warnings: ["quality warning: ..."]`,
  `verdicts.quality = "warn"`, and the row in `quality.csv` and the end-of-run summary list it. The original is in
  the backup folder and `undo.py` restores it.
* below a severe floor: same as WARN while `quality_warning_policy` is `warn` (the default), marked `SEVERE`; with any
  other policy value the item is rejected. Exception (#531): a hardware encode (`--hwaccel`) below the severe floor is
  discarded and retried on the CPU, whose result is then judged by the same thresholds (a SEVERE hardware result is
  never applied under the `warn` policy).
* a metric that cannot be computed (ffmpeg error, frame-count mismatch, non-finite value): `warn` with the reason,
  never `ok`.
* structural failures (decode errors, duration/frame/timestamp mismatch, metadata parity) still reject the item; metrics
  are not computed for an item the earlier checks already rejected.

## Where the numbers go

* journal `metrics` of the item (`ssim_mean`, `ssim_min`, `ssim_p1`, `psnr_y_*`, `vmaf*`, `frames`,
  `sampled_segments`, remux hashes), plus `verdicts.quality`;
* `PLAN_DIR/quality.csv`, rebuilt from the journal after every run;
* `PLAN_DIR/metrics/<id>.frames.csv.gz` with the per-frame SSIM, PSNR-Y and VMAF;
* the `quality (...)` section of the apply summary.

## Size growth (rule E1)

A re-encode whose output is larger than the source is applied with the `size_grew` warning up to 2.0x the source size;
above 2.0x it is rejected unless `--accept-growth` is given.
