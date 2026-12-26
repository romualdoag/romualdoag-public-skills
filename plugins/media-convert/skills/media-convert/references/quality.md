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

### Growth forecast (scan / dry-run)

Re-encoding VP9/AV1/HEVC (and other incompatible codecs) to H.264 at CRF 18/17 preset slow often
produces a larger file than the source. `scan.py` records `plan.growth_forecast` and prints an
estimate by source codec (GiB range + expected rejection count for the >2.0x guard) in
`summary.txt`/`report.html`; `apply.py --dry-run` prints the same block before apply.

Factors are keyed by **(source codec, target profile)**: the item's target profile (`compat` /
H.264, `hevc` / libx265, including forced HEVC for HDR/10-bit sources) selects the row, so a
`--profile hevc` scan reports HEVC-specific growth instead of the H.264 factors (#670).

**compat profile (H.264, unchanged from #597):**

| Source codec | Point | Range | Share > 2x |
|---|---|---|---|
| vp9 | 2.0x | 1.3-3.1x | 58% |
| av1 | 1.7x | 1.2-2.6x | 25% |
| hevc | 1.6x | 1.1-2.6x | 25% |
| vp8 | 2.2x | 1.4-4.0x | 50% |
| mpeg2video | 1.0x | 0.5-2.0x | 5% |
| mpeg4 | 0.7x | 0.3-1.5x | 0% |
| other/unknown | 1.0x | 0.5-2.0x | 5% |

**hevc profile (H.265, libx265 preset slow CRF 20, #670):**

| Source codec | Point | Range | Share > 2x |
|---|---|---|---|
| vp9 | 1.8x | 1.1-2.7x | 51% |
| av1 | 1.6x | 1.1-2.4x | 23% |
| other codecs | compat row | compat row | compat row |

Only VP9 and AV1 were measured for the HEVC target; other source codecs (vp8, hevc, mpeg2video,
mpeg4, unknown) keep the compat row as a conservative fallback until measured. In a mixed plan
(for example compat plus a forced-HEVC 10-bit/HDR source) the non-default target profile is
reported with a `codec@hevc` key so both rows stay distinct.

Method and limits: the compat table is the #597 calibration — measured on synthetic fixtures
(testsrc2/mandelbrot/life/cellauto, 640x360 and 1280x720, 5 s) and anchored on a field sample of
15,136 VP9 Takeout files (CPU preset slow: median ~2.0x, 23/40 rejected by the >2.0x guard,
2.0-3.1x; NVENC median 2.4x, 9/16 >2x). The HEVC rows were calibrated on the same synthetic
suite with the local toolchain (ffmpeg 7.1.5-0+deb13u1, libvpx-vp9, SVT-AV1 2.3.0, libx264,
libx265): sources encoded VP9 CRF 38 (deadline good, cpu-used 4) / AV1 CRF 38 (preset 8), then
re-encoded to compat (x264 preset slow CRF 17 at height <= 576, CRF 18 otherwise) and HEVC (x265
preset slow CRF 20, 8-bit yuv420p). The paired HEVC/H.264 output ratio over the 8 samples per
source codec had median 0.88 for VP9 (range 0.65-1.00) and 0.94 for AV1 (range 0.63-1.04); the
HEVC point, range and rejection share are the compat row scaled by those medians (a first-order
estimate — the field VP9 sample was not re-encoded with libx265, and absolute synthetic medians
are dominated by high-bitrate master patterns). Hardware encode (`--hwaccel` other than `off`)
multiplies the point and high end by 1.2 for both profiles. The estimate is not a guarantee:
source bitrate, grain and content dominate (synthetic gradients reached 5.6x, mpeg4 low-bitrate
sources shrank to 0.3-0.7x). Remux and E2 (`--recompress`) are estimated at source size.

When a compat plan's forecast rejection share is high (>20%) and the HEVC forecast would lower
it, `summary.txt`, `report.html` and `apply.py --dry-run` add a suggestion line such as
`tip: --profile hevc (Apple-native) forecasts ~1.8x, ~N rejections`, with the trade-off stated
(less universal outside Apple devices/older players; the HEVC CRF quality policy is unchanged;
the line marks the 5 s synthetic calibration as low confidence). The line is omitted when the
plan is already `hevc` or when the compat risk is low; the default stays `compat`. The formatted
line is stored in `plan.growth_forecast.hevc_tip.line` by the scan, so `consolidate` and
`space_plan.py` (sibling skill media-consolidate) print the exact same text; older compat plans
without `hevc_tip` print no tip in any tool. Pre-#670 `hevc`/mixed plans are recomputed by
media-convert when loaded (`ensure_growth_forecast`), while consolidate/space_plan keep reading
the stored forecast until the convert stage is re-scanned. A hevc-profile summary notes any
source codec that has no HEVC calibration and fell back to the compat row.

`--accept-growth` applies items above 2.0x instead of rejecting them; `--skip-growth-risk`
skips items whose forecast range may exceed 2.0x before encoding (they stay untouched and pending).

