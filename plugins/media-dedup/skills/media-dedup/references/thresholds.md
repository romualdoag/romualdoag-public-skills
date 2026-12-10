# "Same content" thresholds

In plain words: a pair is moved only when it is **exact** (identical bytes) or **same** (the
same picture/video after re-encoding, resizing, format conversion or EXIF rotation). Anything
that looks alike but fails a check - bursts, crops, brightness/colour edits, local edits,
trimmed or re-dubbed videos - is **related** and is only listed. The thresholds below were
measured to keep wrong "same" matches out; a miss is safe, a wrong match is not. Ranking of
the copy to keep: [keeper.md](keeper.md).

Two files are **same** only when every check below passes. Otherwise a pair that looks
alike is reported as **related**, and related pairs are never moved. The numbers come from
`tests/calibrate.py`. Synthetic and real sources were calibrated **separately**, and
synthetic results never loosen a threshold that real photos support.

How to read the margins:
- `ratio = value / threshold` for the deciding criterion.
- A SAME variant needs every ratio <= 1, and the worst one is listed.
- A DIFF variant needs at least one ratio > 1, and the weakest one is listed.
- A LIMIT variant is an edit at or below the noise of legitimate conversions. It is
  measured and listed, but never counted as wrong.

Sources:
- **Synthetic:** 3 still images (mandelbrot, testsrc2, and a 4-colour gradient with fixed
  colours and end points). 3
  clips of 12 s with speech-like audio: moving testsrc2, moving mandelbrot, and a
  near-static still with sensor-like noise. The static clip's audio has pauses over a
  room-noise floor near -50 dBFS.
- **Real:** a random sample (seed 1) of 30 photos and 10 videos, copied read-only from a
  personal library. The library path is given only on the command line. Files modified in
  the last 10 minutes are skipped. Videos use their first 20 s. No names, dates, places or
  paths are recorded.

Re-run:
```bash
python3 -I tests/calibrate.py --work /tmp/cal-syn
python3 -I tests/calibrate.py --sample-from LIBRARY --images 30 --videos 10 --work /tmp/cal-real
```

## Decoding (why the old synthetic worst SAME was 19.42)

The old decoder used one `ffmpeg -s WxH` run, which converted and downscaled 4:2:0 YUV in a
single swscale step. In that step the chroma plane is not area-averaged like luma. So a
4:2:0 file, such as a camera JPEG or HEIC, differed from a 4:4:4/RGB copy of the **same**
picture on saturated high-frequency colour (testsrc2):
- the HEIC copy reached max tile 19.42;
- a plain 4:2:0 JPEG of the same PNG reached 18.6.

Tiled HEIC also took a different scaling path. Raising the threshold would have hidden a
decoder error, so the decoder was fixed instead. `simlib` now decodes in two stages:
1. Native-size RGB48 with full chroma interpolation.
2. An RGB area average down to the comparison size.

Identical pixels now give 0 through any container.

| synthetic SAME | before | after |
|---|---|---|
| HEIC of testsrc2 (max tile) | 19.42 | 1.73 |
| 4:2:0 JPEG of testsrc2 (max tile) | 18.6 | 3.43 |
| worst SAME of all image variants (max tile) | 19.42 | 2.62 |

## Photos

The comparison size has the smaller picture's aspect, a long side <= **512 px**, and at
most half the smaller picture. Both files are therefore area-averaged at least 2x, so the
resampler a copy was made with cancels out. The picture is split into an 8x8 tile grid,
compared in RGB 0..255.

| criterion | threshold | SAME worst: real (30) | SAME worst: synthetic (3) | DIFF closest: real | DIFF closest: synthetic |
|---|---|---|---|---|---|
| pHash distance | <= 6 | 2 | 4 | rotated 28 | rotated 28 |
| max tile (mean abs diff of the worst tile) | <= 10 | 6.21 (HEIC) | 2.62 (HEIC) | crop 5 % 18.47, burst 12.18 | crop 5 % 7.35 |
| mean over tiles | <= 4 | 2.76 (HEIC) | 1.56 (HEIC) | B&W 1.93 * | B&W 30.98 |
| tonal bias (max signed channel mean of a tile) | <= 3 | 3.00 (HEIC, 1 of 30 just over) | 2.91 (HEIC of the smooth gradient) | +6 % brightness 4.87, B&W 10.59 | burst on the gradient 5.02, +6 % 12.00 |

\* An edit is rejected by the first criterion that exceeds its threshold. The "closest"
value of one criterion can therefore be below its threshold when another criterion
rejects that variant.

Weakest DIFF ratio per real variant:

| variant | weakest ratio |
|---|---|
| +6 % brightness | x1.62 |
| burst neighbour | x2.59 |
| crop 5 % | x3.00 |
| B&W | x3.53 |
| rotated pixels | x8.52 |
| local edit (12 % box) | x20.47 |

Two real photos were already monochrome (chroma 0.0 and 1.1), so B&W was "n/a" for them.

Worst SAME ratio per real variant:

| variant | worst ratio |
|---|---|
| EXIF-rotated | x0.33 |
| 4:2:0 JPEG | x0.33 |
| recompress q12 | x0.50 |
| half size | x0.52 |
| 480 px | x0.54 |
| PNG | x0.59 |
| original camera file vs re-encode (incl. tiled HEIC) | x0.72 |
| HEIC (macOS `sips`) | x1.00 |

**Tonal bias stays at 3, by decision.**
- It is the only criterion that rejects some +6 % brightness edits on real photos (x1.62),
  and the burst neighbour of the smooth synthetic gradient (x1.67).
- Raising it to admit the one HEIC conversion at 3.00 would also admit more LIMIT edits.
- The cost of keeping 3 is a safe miss: a HEIC copy of a very smooth picture can be
  reported as related instead of same. It is never moved.
- The HEIC colour tags (BT.601, full range, no ICC) match the JPEG, so the bias comes from
  the codec, not from a colour-matrix error.

LIMIT on real photos (measured, not decided). These pass as "same" in N of 30:

| edit | passes as same |
|---|---|
| +3 % brightness | 2/30 |
| contrast +8 % | 1/30 |
| crop 2 % | 0/30 |
| grey patch of 0.25 % of the picture | 4/30 |

They are at the noise floor of HEIC/JPEG conversion. Separating them reliably would also
split true duplicates.

## Videos

Pixel verification runs at **every** point 10 %, 20 % ... 90 %. Points are added so that no
two are more than 5 s apart.

**One common time offset:**
1. For each point, every frame of the other copy within +-0.6 s is measured. Frame times
   come from the decoder, so variable frame rate is handled.
2. The point votes for the lag of its matching frame closest to 0.
3. The offset is the **median** vote of the informative points.
4. Every point must match at that offset, +-1 frame.

Why one offset: the earlier per-point free search let a near-static real clip with a 1-s
edit in the middle pass as "same". The edited point found an unedited frame 0.55 s away.

Further rules:
- Uninformative (near-uniform, luma std < 5) points must also match, so black vs white
  fails.
- At least 3 points must be informative.

Video-frame thresholds:

| criterion | threshold | SAME worst: real (10) | SAME worst: synthetic (3) | DIFF closest: real | DIFF closest: synthetic |
|---|---|---|---|---|---|
| max tile | <= 10 | 4.70 | 9.53 (H.264 CRF 28 of moving mandelbrot) | +6 % brightness 14.05 | +6 % brightness 13.57 |
| mean | <= 4 | 2.79 | 2.71 | B&W 7.28, +6 % 13.46 | +6 % brightness 7.80 |
| tonal bias | <= 8 (photos: 3) | 5.43 (VP9 CRF 40, 192x368 clip) | 2.57 | +6 % brightness 14.19 | +6 % brightness 14.00 |

Variants:
- SAME: H.264 CRF 28, VP9 CRF 40 + Opus, half scale, a copy cut 2 frames later.
- DIFF: whole-clip +6 % brightness, whole-clip B&W, a 1-s edit at 50 %, a 0.6-s edit at
  40 %.

Results, all at one common offset:
- Real (10 clips): 0 wrong. Worst SAME ratio: x0.70 (H.264 CRF 28), x0.68 (VP9), x0.48
  (half scale), x0.34 (2-frame cut). Weakest DIFF ratio: x3.37 (+6 % brightness), x4.32
  (B&W), x19.1 (1-s edit at 50 %), x19.3 (0.6-s edit at 40 %).
- In every clip, both edits failed at exactly the one edited point. That includes the
  near-static clip that the free per-point search had let through.
- Synthetic (3 clips): 0 wrong. Worst SAME ratio x0.95 (max tile 9.53 on the extremely
  detailed mandelbrot). Weakest DIFF ratio x1.95 (+6 % brightness, by the mean).
- The synthetic 9.53 is not used to loosen max tile. Real clips reach only 4.70.

**Why video bias is 8 and photo bias is 3.** With bias <= 3, real phone clips failed:
- H.264 CRF 28: 3.33 and 3.09 in an earlier run;
- VP9 CRF 40 of a 192x368 clip: 5.43, at 4 of 9 points.

On small frames, lossy video codecs shift whole tiles. The tonal DIFF variants stay far
above 8, and they also fail the mean.

**Not covered.** An edit shorter than the gap between points that does not touch a point
is not seen by the pixel check. With 9 points on a 20-s clip the gap is 2 s; on long videos
it is at most 5 s. The audio check may still catch it.

## Audio

The audio is decoded to mono 8 kHz PCM, then:
1. A 20-ms RMS envelope is computed every 5 ms.
2. The lag is searched within +-0.6 s.
3. At that lag, the copies are compared on:
   - global envelope NCC;
   - NCC of every informative 2-s window;
   - spectral descriptors (zero-crossing rate, high-frequency ratio) for stationary sound;
   - level deviation after removing the overall gain;
   - silence agreement.

Silence agreement is gain-matched and uses a **10 dB hysteresis**. A frame counts as a
mismatch only if it is silent (< -50 dBFS) in one copy and > -40 dBFS in the other.
Without the hysteresis, a quiet room floor near -50 dBFS flipped under a mere +4 dB gain
change: 38 % of the frames of a real clip.

Combination rules:
- Sound in both copies: compared.
- Sound in only one copy: **not same**. It is reported as related (muted, stripped or
  dubbed).
- Neither copy has sound: the frames decide.

| criterion | threshold | SAME worst: real (8 with sound) | SAME worst: synthetic (3) | DIFF closest: real | DIFF closest: synthetic |
|---|---|---|---|---|---|
| envelope NCC | >= 0.94 | 0.9938 | 0.9731 | overlay -6 dB 0.8753 | overlay -6 dB 0.9212 |
| min 2-s window NCC | >= 0.85 | 0.880 (2-frame cut) | 0.9644 | muted 1 s 0.826 ** | overlay -6 dB 0.9111 |
| spectral distance | <= 0.08 | 0.0056 | 0.0104 | replaced 0.0114 * | replaced 0.0171 * |
| level deviation (dB, 95th pct) | <= 4 | 1.47 | 3.91 | overlay -6 dB 0.47 * | overlay -6 dB 5.87 |
| silence mismatch | <= 0.10 | 0.0014 | 0.0025 | muted 0.0 * | 0.0 * |

\* rejected by another criterion.

\*\* The muted second fell on an already quiet passage of that clip. Only the window
correlation separates it (x1.03).

Per-variant results:
- Replaced and stripped audio: all rejected, on real (8/8) and synthetic (3/3).
- Muted 1 s and overlay -6 dB: all rejected (8/8 real, 3/3 synthetic).
- MP3 re-encode and +4 dB gain: all same.
- LIMIT: a second soundtrack mixed 12 dB under the original. On real clips it is
  rejected 8/8 by the envelope NCC (closest 0.9275); on synthetic speech it passes 3/3.
  An envelope-based comparison cannot always tell it from a low-bitrate re-encode.
