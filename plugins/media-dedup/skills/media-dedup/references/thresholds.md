# "Same content" thresholds

In plain words: a pair is moved only when it is **exact** (identical bytes) or **same** (the
same picture/video after re-encoding, resizing, format conversion or EXIF rotation). Anything
that looks alike but fails a check - bursts, crops, brightness/colour edits, local edits,
trimmed or re-dubbed videos - is **related** and is only listed. The thresholds below were
measured to keep wrong "same" matches out; a miss is safe, a wrong match is not. Ranking of
the copy to keep: [keeper.md](keeper.md).

Two files are **same** only when every check below passes. Otherwise a pair that looks
alike is reported as **related**, and related pairs are never moved. The numbers come from
the plugin calibration suite (not installed with the skill). Synthetic and real sources were calibrated **separately**, and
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

Re-run with the calibration script from the plugin tests in the repo
(not installed with the skill).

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

## Local detail (photos, card D13)

**Why.** The 512-px / 8x8-tile check averages small text away. In the audit of a real
library, 10 of 75 image "same" groups (18 of 136 losers) were screenshots or documents from
one template (receipts, confirmations, bulletins, app menus) that differed only in amounts,
dates or IDs. A changed amount moved the worst tile by 4-6 (limit 10). A plain native-resolution
difference is not usable either: identical text images whose sizes differ by 1 px reached
22.7-42.3 per 16x16 block, the same range as the different documents (>= 24.8).

**Rule.** It runs only on still images that already passed every check above, and it can only
turn "same" into "related" (a veto).
1. Both files are decoded to luma at the **smaller file's own size** (the full detail both
   hold; area average; pictures above 16 MP are averaged down to 16 MP).
2. A pixel counts only where it lies **outside the 3x3 min..max envelope** of the other picture,
   by more than `32 + 0.5 x (envelope max - min)`. A shift of up to 1 px, or an interpolated
   value between neighbours, stays inside the envelope; ink where the other copy has no ink
   within 1 px does not. The `0.5 x range` part absorbs codec ringing next to edges. Both
   directions are checked.
3. The excess is averaged over 8x8-px blocks (overlapping by half; 2 px at each edge ignored).
4. **Largest block mean <= 3** -> still same. Above 3 -> related ("local detail differs").
   A file that cannot be decoded at its own size is not proven the same (related).

**Calibration** (plugin calibration suite, synthetic only; numbers are the largest block mean).
Text sources are receipts from one template (phone-screenshot text image, 600x900): font scale 3 =
21-px glyphs with 3-px strokes (phone-screenshot body text), scale 2 = 14-px glyphs (small
print), scale 1 = 7-px glyphs.

| set | variants | local detail | ratio to 3 |
|---|---|---|---|
| SAME photos, **D02 set only** (mandelbrot, testsrc2, gradients) | q12, half, 480 px, PNG, 4:2:0, HEIC, EXIF-rotated | worst 0.84 (q12) | x0.28 |
| SAME text, scale 1-3 | q12, 4:2:0, half, 0.66x + q6, +1 px, -1 px, +1 px width + q4, +1 px lanczos, 1-px pad, `sips` +1 px | worst 0.61 (q12, scale 1); every +-1 px variant 0.00 | x0.20 |
| SAME text, extra (LIMIT below) | q20 (very low quality), bilinear +1 px + q5 | worst 1.88 (q20, scale 3), 0.50 | x0.63 |
| DIFF text, scale 3 | amount, date, ID, fee (9->8, 9->6), card digit; at full size (q5) and +1 px | weakest 37.67 (fee 9->8, +1 px) | x12.6 |
| DIFF text, scale 2 | same fields | weakest 14.58 (fee 9->8, +1 px) | x4.86 |

So the threshold sits between a SAME worst of 1.88 (0.84 without the extreme q20 re-encode) and
a DIFF weakest of 14.58. The A01 1-px case (22.7-42.3 with a plain difference) is 0.00 here.

LIMIT (measured, not counted):
- **Changed digits compared at half size** (one copy is half the other): scale 3: rejected
  6/6 (closest: fee 9->8, 3.69, x1.23); scale 2: rejected 4/6 (date 4.16, x1.39); the two
  fee changes (9->8, 9->6) pass at 0.00 - at half size their strokes are 1 px wide.
- **Scale 1 (7-px glyphs, 1-px strokes):** changed digits rejected 7/12 at full size / +1 px
  (closest 4.00, x1.33); fee 9->8 / 9->6 pass (the changed font pixels touch unchanged ink);
  0/6 at half size. Text this small is below what a 1-px alignment tolerance can separate.
- **KNOWN_RISK - faint text (unsafe direction, not a regression: the 512-px check let these
  through before D13 too).** The tolerance is an absolute 32 luma levels, so a difference in
  ink that is only slightly darker than the background is not seen. Two receipts with
  different amounts, all text drawn N levels below the background (scale 3): N = 100 -> 38.47,
  50 -> 9.56, 40 -> 3.78 (rejected); **35 -> 0.89 and 25 -> 0.00 pass as same**. Grey secondary
  or disabled UI text, watermarks and light timestamps fall in this range. Differences only in
  **colour** (same luma) are not checked at all (luma only). Pinned as
  `test_verify.TextDocuments.test_faint_text_known_risk` (also pinned at the 40/35
  boundary since #242); the tolerance is NOT lowered, because
  that would turn more heavy re-encodes of detailed photos into misses (next item).
  Reproduction #242 (ffmpeg 7.1.5, scale 3): 37.44 / 9.31 / 3.69 rejected;
  0.89 / 0.00 pass as same - the boundary holds.
- **Very low-quality re-encodes of a high-detail photo (safe direction: related, never moved).**
  "No new miss on re-encode" holds for the D02 set (q12 and better). On the mandelbrot source
  (1600x1200, vs a q2 copy): q16 1.02, q15 + 1-px pad 2.06, q20 + 1 px 2.62 pass; **q31 4.38 is
  related**. The reviewer's run (mandelbrot 1200x900 / 2000x1500): q16 2.00, q15 + 1-px pad 2.52
  same; **q20 + 1 px 3.86 and q31 4.42 related**; this branch reproduced q20 + 1 px 3.84 / 3.39
  and q31 3.56 / 3.80 (all related). testsrc2 stays <= 1.62 and the gradient 0.00 at the same
  settings. Mechanism: high-frequency detail + heavy quantisation, the same as the open "real
  photos" risk below. Rows `heavy_*` in the plugin test helper calibrate.py (LIMIT;
  repo checkout, not installed with the skill).
- **Pre-existing tile/bias misses on text re-saves** (not caused by this rule): a top-left 1-px
  crop shifts the 8x8 tiles (max tile 15.7-24.6), q20 and HEIC of 7-px text shift a tile's tone
  (bias 3.06 / 3.31), bilinear +1 px + q5 of 14-px text reaches max tile 11.26. Their local
  detail is 0.00-1.88. Safe misses (related); tile/bias thresholds unchanged.

**Behaviour change on the photo LIMIT rows.** The veto also rejects small local edits the
tiles let through: the 0.25 % grey patch is now rejected on 3/3 synthetic photos (closest
6.36, x2.12; before D13 it passed on 4/30 real photos), and the 1.5 % burst shift / 2 % crop
of a detailed picture reach 88-164. On the smooth gradient the burst shift stays 0.00 (no
detail to compare - still caught by the tonal bias). No threshold of the tile check moved.

**Measured on real photos.** What the veto does to real files is measured: the A01
audit (recorded on issue #70, closed) found 10 of 75 image "same" groups / 18 of 136 losers
were same-template documents differing only in amounts/dates/IDs (the FPs this veto
rejects), and D20 measured 8 of 116 true duplicate pairs of that real sample staying
"related" (6 re-saved text screenshots, 2 dark low-light pairs). The at-scale re-run on
real HEIC/sensor-noise content was done in #351 (CALIB-FOLLOWUP-299 research note): on a real library 6 of
127 true image pairs stayed related by the veto, all re-saved text screenshots, 0 camera
photos; 140 real HEIC/high-ISO/JPEG originals gave 0 veto misses on their re-encodes (heavy
q31 `local` <= 2.41); the only real local edit found scored 7.66, inside the misses' range
(4.11-9.23), so LOCAL_MAX stays 3. `local detail` is printed in each same pair's evidence.

## Safe-miss recovery (card D20, issue #96)

After D13, 8 of 116 true duplicate pairs of the #70 real sample stayed related: 6
re-saved text screenshots (plain local detail 4.34-7.86, and 4.16 twice at the same size
with a sub-pixel shift) and 2 dark low-light 4K-vs-720p pairs (tile mean 4.02 vs limit
4.0, compared directly with the keeper). Raising LOCAL_MAX is not an option: a real
template FP sits at 4.03, below the true pairs. Two targeted recoveries, both still
images only, videos untouched:

1. **Registration search in the veto.** When the plain excess fails, the best of the 8
   neighbouring integer positions of the second copy is tried (early exit under the
   limit). A true re-save drops back (synthetic receipt PNG vs q20: 3.36 -> 2.16, x0.72;
   every +-1 px variant stays 0.00) while a changed digit still has no counterpart
   within 1 px anywhere (synthetic amount/fee/date/card FPs: 42.6-119.4, weakest x14.2;
   the real 4.03 invitation FP and the A01 FPs at >= 8.08 keep their distance).
   Synthetic and real FPs (template digits, faint ink >= 40, the 4.03 invitation
   pattern) all stay related.
2. **Dark-frame tile-mean relief.** When the tile mean only just misses (4.0-4.5) with
   max tile and bias inside their limits, and BOTH copies are very dark (mean luma <=
   40), the mean limit is 4.5. Synthetic analogue (dark 4K + sensor noise vs 720p q8):
   max 4.22, mean 4.08, bias 0.53 -> same. Closest dark DIFF variants stay out with
   margin: local edit mean 5.20 (x1.16), crop 8.72, B&W 8.05 (bias 10.85), +6 %
   brightness 12.28; dark +3 % still fails on bias (4.54 > 3). Normal exposures always
   use 4.0 (synthetic luma 127-230 vs dark 30).

Pinned by the plugin test suite (repo checkout, not installed with the skill):
test_verify.py `TextResaveRecovery` / `DarkPhotoRecovery` (both fail on the
pre-D20 code, pass after) and unchanged test_grouping.py / `TextDocuments` /
faint-ink KNOWN_RISK. Cost: the search runs only for pairs the plain veto already
fails (early exit on the first passing shift); the dark check decodes nothing new and
runs only for the borderline mean band.

**Cost.** One extra native-size decode of both files and a pure-Python pass over every pixel:
about 0.4 s for a 600x900 pair and 4-7 s for a 12 MP pair (about 140 MB extra memory). It runs
for every image pair that passes the tiles - inside a cluster of k near-identical copies that
is k(k-1)/2 pairs (clique grouping), so the cost is (veto per pair) x k(k-1)/2 per cluster -
**quadratic in the cluster size**. Measured (600x900 text, all same): 4 copies 2.3 s, 8 copies
10.6 s, 12 copies 26.2 s (about 0.38 s per pair); one 12 MP pair 5.2 s, 24 MP (capped at 16 MP)
7.2 s. The burst guard needs camera Make + capture date on both files, so screenshots and
documents always reach the veto. Issue #41 (D12 perf) is closed, so the remaining bounds
that keep correctness (memoised native decode/envelopes per file and size, early exit once
one block exceeds the limit, persistent pair-verdict cache; any cap must send the overflow
to related, never to same) are issue #352; the #351 re-run measured the image phase at
26.5 s of an 8 h scan (video and grouping dominate), so its scope is the owner's call. Quadratic cost re-confirmed #242 (~1 s per passing
600x900 pair, ~7 s per failing one on the test box).

A file that cannot be decoded at its own size is reported as "local detail not verified ...
n/a" (related), never as a measured difference. Edge effects: besides the 2-px border, up to
3 px at the right/bottom edge that do not fill a 4-px half-block are not measured, and pictures
under 12 px on a side return 0 (negligible).

## Grouping (card D13)

Groups are **not transitive**. A "same" pair only proposes a component; inside it, the keeper
is chosen first (keeper.md) and the other files join in keeper-rank order **only if each one
is verified same directly with the keeper and with every member admitted before it**. Pairs
never compared during the candidate search are compared on demand with the same full checks.
Byte-identical files form one class (identical bytes, no comparison needed). Files left out
form the next group with the next-best keeper. A chain A~B~C with A != C therefore never puts
A and C in one group, whichever of them is the keeper, and the same-but-left-out pair is listed
as related ("not grouped: ... chained match"). Each loser's evidence is its own check against
the keeper. Cost: every pair inside a group is verified (k files -> k(k-1)/2 checks), and video
pairs already linked through a third copy are no longer skipped (fixture library: 14.5 s ->
23.9 s, mostly one extra `same_video`).

## Videos

Pixel verification runs at **every** point 10 %, 20 % ... 90 %. Points are added so that no
two are more than 5 s apart.

Extraction pass (#480): all frames a pair needs are selected in one decode pass per side
(two `ffmpeg` pipelines instead of two per point). The selected frames still go through the
same two-stage native RGB48 -> area-average path and timestamps are rebuilt from the
`showinfo` pts/timebase, so pixel metrics and all thresholds/margins below are unchanged.
Calibration (default synthetic set, ffmpeg 7.1.5): 0 new WRONG — the same 3
pre-existing WRONG remain and old/new produce identical metrics on them (`h264_crf28`
max tile 10.37 x1.04 and `vp9_xcode` max tile 12.43 x1.24 on the mandelbrot clip;
`vp9_gen2` audio level dev 4.58 dB on the static clip); 120 s / 600 s parity and the
pipeline count are pinned in the plugin test suite (repo checkout).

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
- SAME: H.264 CRF 28, VP9 CRF 40 + Opus, second-generation VP9 (D17: re-encode of
  the VP9 copy), half scale, a copy cut 2 frames later.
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

## D17: video frame-mean near-misses (decision: keep mean <= 4, no codec-aware exception)

A01 found 48 of 55 related video pairs failing ONLY the frame-mean rule (max tile
6-8, mean 4.1-5.8; visually identical VP9 copies, Apple-vs-Apple and Apple-vs-Takeout).
Measured on synthetic VP9 re-encode chains (3 clips: moving testsrc2, moving mandelbrot,
near-static still with sensor noise; the plugin calibration suite plus a D17 probe of VP9
chains and VP9-built DIFF variants):

- Two same-master VP9 CRF 40 encodes are pixel-identical (mean 0.0 on all 3 clips)
  but NOT byte-identical: the Matroska muxer writes a fresh UID / encoder string
  per file (verified: same size, different SHA-256, even with `-threads 1`), so no
  cross-version/thread stability is claimed - only the chained generation is informative.
- Second VP9 generation (VP9 of the VP9 copy, Takeout-of-Takeout shape): worst mean
  3.20 (mandelbrot, ratio x0.80), 0.52 (testsrc2), 2.45 (static, where VP9 smooths
  the sensor noise). All pass at mean <= 4. The plugin test helper calibrate.py
  now builds this `vp9_gen2`
  SAME variant on every run, with audio re-encoded to Opus like the real shape
  (measured Opus-of-Opus still compares same: ncc 0.99, level dev 1.6 dB).
- Cross-encoder SAME (`vp9_xcode`: the H.264 CRF 28 copy re-encoded to VP9, the
  Apple-vs-Takeout shape): worst mean ~0.9, safely SAME. It tracks the A01 gap
  without reproducing it (real pairs carry extra grade/scale/HDR tone-map
  differences, so those pairs stay `related`, never moved - the safe direction).
- Cross-master / cross-CRF / half-scale VP9 pairs (the Apple-vs-Takeout shape):
  worst mean 0.61. The A01 near-misses (4.1-5.8) do not reproduce on synthetic
  chains; real copies carry extra differences (grade, scale, HDR tone-map), so those
  pairs stay `related` (listed, never moved - the safe direction).

No codec-aware mean limit, because the issue's own gate (DIFF margins >= x1.5) fails
on both synthetic and real numbers:

- Weakest synthetic DIFF ratio is whole-clip +6 % brightness, decided by the mean:
  x1.93 at mean 4 (mean 7.72). At mean 5 the mean ratio drops to x1.54 and max tile
  (13.21, x1.32) becomes the weakest link - below the gate. At mean 6: x1.29.
- Real sample: closest B&W mean 7.28 (x1.82 at 4) drops to x1.46 at 5 - also below
  the gate.

So any raise to 5+ breaks the gate while no synthetic SAME needs it (worst 3.20).
Guard (plugin test, repo checkout, not installed with the skill):
test_verify.py::Videos::test_vp9_two_generation_chain_is_same_and_bright6_keeps_margin
pins VIDEO_MEAN == 4.0, asserts the cumulative 2-generation chain (orig -> g2) is
same - not just the 1-generation delta (g1 -> g2) - and the >= 1.5x DIFF mean margin;
it fails with VIDEO_MEAN = 5 (7.44 / 5 = 1.49x) and 6 (1.24x)
(checked by mutating the constant: FAIL before, OK after restoring).
max_tile (1.20x) is excluded from the guard by design: below 1.5x even at mean 4.

Rerun note (ffmpeg 7.1.5, Debian): this run's H.264 CRF 28 of the mandelbrot clip
reaches max tile 10.40 (x1.04, mean 3.10) - above the 9.53 recorded earlier
(x264/ffmpeg version drift; reproduced with `-threads 1` at 10.11). Pre-existing,
out of scope for D17 (a max-tile edge, mean is fine), safe miss (stays related).
Max tile untouched: raising it is an FP-lane call (see D20 #96).

**Not covered.** An edit shorter than the gap between points that does not touch a point
is not seen by the pixel check. With 9 points on a 20-s clip the gap is 2 s; on long videos
it is at most 5 s. The audio check may still catch it.

## Same-capture class (DEDUP-SAME-CAPTURE #675)

Two still units with the same Apple `ContentIdentifier` (MakerNotes/Keys), the same
`DateTimeOriginal` (+ `OffsetTimeOriginal`) and the same camera model are candidate
duplicates (a full-resolution HEIC original and a Google Photos low-res JPEG-in-`.heic`
copy of the same capture). Metadata alone never groups them: the existing perceptual
check (`compare_frames`, 8x8 tiles + native-resolution local-detail veto) must confirm
the same picture, allowing resize, format change and a 90/180/270-degree rotation
fallback for a copy whose orientation tag was lost. A same-ID pair that fails the
visual check (edit, crop, burst frame or a stray collision) is listed as `related`,
never moved. Orphans (a JPEG-in-`.heic` with no same-ID partner) are never candidates.
The DateTimeOriginal UTC offset must match when both sides have one, but a copy that
lost OffsetTimeOriginal (or SubSecTimeOriginal on only one side) still becomes a
candidate and the visual check decides; two different non-empty subseconds are a
burst/retake veto (both present and different). The candidate key uses the strict
Apple `ContentIdentifier` (not the `MediaGroupUUID` Live fallback) and the capture
offset comes only from `DateTimeOriginal`'s offset / `OffsetTimeOriginal` (writer
clock tags `OffsetTime`/`OffsetTimeDigitized` are not used). If ffprobe exposes no
HEIF item streams for a tiled/multi-stream file, decode fails closed and
`summary.txt` reports `HEIC not decodable: N` instead of silently comparing a tile.

Decoding the HEIC side matters for this class: iPhone 17 / iOS 26 HEIC files are
multi-stream HEIF containers (primary Tile Grid 5712x4284, gray 2856x2142 grid, Main 10
4096x3072 grid, Gain Map) and carry `Rotate 90 CW` / `irot` orientation. A naive
`ffmpeg -i file.heic` selects a tile/auxiliary stream and ignores the rotation, giving
SSIM 0.02-0.4 for identical photos where the Apple decoder gives >= 0.989. `simlib.py`
now parses the HEIF meta boxes (`pitm`, `iinf`, `iloc`, `iprp` (`ispe`, `irot`,
`hvcC`), `iref` (`dimg`, `cdsc`), `idat`), selects the primary item stream, assembles a
primary Tile Grid from its tile streams with an ffmpeg `xstack` graph, and applies the
Exif/`irot` orientation before the two-stage area-average decode; the same selection
and rotation feed hashing, verification, `native_size` and report thumbnails. Tile grid
geometry is validated on synthetic HEIF fixtures built with ffmpeg/libx265 and exiftool
in the plugin's #675 test module (the macOS-only `sips` tiled-HEIC tests stay
unchanged).

## Audio

The audio is decoded to mono 8 kHz PCM, then (features computed with O(1) sliding-window
sums, #479, preserving the exact `env`/`zcr`/`hfr` values and thresholds below):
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
