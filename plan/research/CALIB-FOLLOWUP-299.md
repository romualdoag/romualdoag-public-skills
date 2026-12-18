# CALIB-FOLLOWUP plan (issue #299)

Status: measurement plan + documentation only. Date: 2026-12-16. Scope: synthetic
fixtures only; no user media touched; no threshold, algorithm or default changed.
Tier: implementation done by agent; owner decisions recorded 2026-12-17 (#333):
measure, do not just accept. Any threshold retune is a separate card (none opened here).

Question per item: who owns the remaining calibration risk left `untracked` by
#242, what exactly would be measured, and what is the proposed owner decision?
Method per item: re-run the synthetic reproduction on current `main`, record
numbers, give a read-only measurement protocol the owner can run on real
hardware/media, fix the doc pointers from "untracked" to this plan.
Fail-before: the pinned tests below demonstrate each risk still exists (a
changed threshold/mapping would flip them).

Environment of this run: Linux x86_64, ffmpeg 7.1.5, Python 3 stdlib only.
`plan/PITFALLS.md` (named in #299) was read. Requisito macOS + Windows: every
new check is pure Python (+ ffmpeg where the suite already requires it,
`HAVE`-guarded and skipped cleanly); no shell-outs, no OS-specific paths.

## 1. media-dedup — veto false-`related` rate at scale (real HEIC / sensor noise)

Risk as documented (`references/thresholds.md`, "Partly measured on real
photos"): the veto's safe-miss side on real HEIC/sensor-noise re-encodes at
scale was never re-run; the audit lanes for a re-run (A01 #56, D12 #41) are
both closed, so #242 left it untracked.

Reproduction (2026-12-16, synthetic analogues, same box as above):

- Faint-ink boundary still holds (`tests/textimg.py::receipt_faint` 600x900
  scale 3, `simlib.compare_frames`): 100 -> 37.44 related, 50 -> 9.31 related,
  40 -> 3.69 related, 35 -> 0.89 same, 25 -> 0.00 same. Same numbers as #242.
- Heavy-detail photo boundary still holds (lavfi `mandelbrot=1600x1200` PNG
  master vs `-q:v` JPEG, `simlib.compare_frames`): q16 -> same (local 1.12,
  max_tile 3.02), q31 -> related by veto (local 4.25 > 3, `local_veto` set).
  Mechanism is the documented one: heavy quantisation of high-frequency
  detail, the same family as the open real-photo risk.
- Pinned by `test_verify.py::HeavyPhotoBoundary` (#299: q16 same / q31 vetoed
  related) alongside the existing `test_faint_text_known_risk` 40/35 pin.
  Loosening `LOCAL_MAX` to admit q31 flips the new test; tightening it to
  reject q16 flips it the other way; either retune is a separate card.

Measurement protocol (owner device only, read-only, no files written):

1. Sample: random subset (seed recorded) of real HEIC originals + their
   in-library re-encodes/resizes (JPEG/HEIC, phone + camera), plus
   low-light/high-ISO pairs where sensor noise survives the area average.
   Library path given only on the command line; files modified in the last
   10 minutes skipped (existing calibration-suite rule); no names, dates,
   places or paths recorded — only aggregate counts.
2. Run the plugin calibration suite (`tests/calibrate.py`) read-only over the
   sample; record per-pair `local` excess + verdict for true-duplicate pairs.
3. Metric: false-`related` rate = true pairs staying related by the veto
   only (tiles pass, veto fails), with the `local` margin distribution.
   Report N pairs, rate, and worst offenders by category (HEIC re-encode /
   sensor noise / text re-save / dark low-light) — categories only, no
   file identities.
4. Cost note: the veto runs per passing pair inside clique grouping
   (k files -> k(k-1)/2 checks); record wall time + pair count so the
   quadratic bound stays measured, not estimated.
5. macOS + Windows: the protocol is the same binary (`calibrate.py` +
   ffmpeg/ffprobe/exiftool via the doctor); on Windows use native paths with
   spaces, backslash-tolerant asserts already in the suite; `sips`-built
   tiled HEIC only where `sips` exists (macOS), otherwise `HAVE`-skipped.

Owner decision (2026-12-17, #333): MEASURE. Run the protocol above on the
owner's real library (#351, read-only, aggregate numbers only), then do the
bounds work (#352: memoised decode/envelopes, early exit, persistent
pair-verdict cache — overflow always to related, never to same; blocked by
#351 so its cost numbers set the target). Until #351 reports, the safe miss
stays accepted and `LOCAL_MAX = 3` / `LOCAL_TOL = 32` stay; any retune that
#351 recommends is its own card with a fail-before test.

### Result of the re-run (#351, 2026-12-17/18)

Environment: Windows 11 native, Python 3 stdlib, ffmpeg 2026-12 build with
libx265, exiftool 13.68; 20 logical cores. Owner library given only on the
command line, read-only, no cloud placeholders (0 of the files). Only aggregate
numbers are recorded here; no names, dates, places or paths.

Phase 1 — real in-library pairs (full `scan.py` read-only, `--jobs 16`, output
and cache outside the library): 24041 files -> 4720 images + 5684 videos.
- Image `same` pairs accepted: 121 losers; their `local` margin p50 0.00,
  p99 2.03, max 2.39 (limit 3).
- Pairs `related` by the veto only (tiles passed): 7, each inspected visually.
  6 are true duplicates (safe misses), all re-saved text screenshots (chat,
  app, social post, document; `local` 4.11-9.23). 1 is a real local edit of
  a camera photo (one region blurred; `local` 7.66) — a correct veto.
- False-`related` rate on real image pairs: 6 / 127 = 4.7%, all text
  screenshots; 0 on camera photos. 0 real HEIC duplicate pairs exist in this
  library (its HEIC near-pairs are burst neighbours, 296 `separate shots`),
  so HEIC/sensor noise is covered by phase 2.
- No `LOCAL_MAX` recovers the 6 misses without also admitting the real edit
  (7.66 lies inside 4.11-9.23); raising it is ruled out by data, not by
  caution alone.
- Cost (wall 8h05 total): images phase 26.5 s (482 tile verifications,
  438127 image pairs considered); videos 22035 s and groups 6105 s. The
  image veto is not the bottleneck on a real library; video comparison and
  grouping are (input for #352).

Phase 2 — synthetic variants of real originals (`tests/calibrate.py` on
copies outside the library; seed 351; 60 HEIC + 40 ISO >= 800 + 40 JPEG,
`--no-video`; 10 parallel shards, same per-image computation):

| category | images | SAME pairs | false-related (veto) | false-related (other) | DIFF false-same | SAME `local` max | `heavy_q31` passes (local max) |
|---|---|---|---|---|---|---|---|
| HEIC | 60 | 420 | 0 | 2 (`original`, tonal bias 3.03 > 3) | 0 / 360 | 0.22 | 60/60 (1.75) |
| ISO >= 800 | 40 | 280 | 0 | 0 | 0 / 240 | 0.00 | 40/40 (1.70) |
| JPEG | 40 | 280 | 0 | 0 | 0 / 237 | 0.33 | 38/40 (2.41) |

- The veto never failed a true duplicate on real HEIC or high-ISO content;
  heavy q31 re-encodes of real photos stay at `local` <= 2.41, unlike the
  synthetic mandelbrot boundary (`HeavyPhotoBoundary`, q31 vetoed), which is
  more pessimistic than camera content.
- `small_local_edit` passes 3 / 140 (LIMIT, `local` ~95 when caught).
- The 2 HEIC misses are the documented tonal-bias KNOWN_RISK of a smooth HEIC
  (`local` 0.00), not the veto.

Recommendation: KEEP `LOCAL_MAX = 3` and `LOCAL_TOL = 32` (no retune card).
The residual safe miss is re-saved text screenshots; recovering it needs a
different signal than the threshold. For #352, the measured cost says the
image-veto bounds work has little to win; the owner should re-scope it to
video comparison/grouping (or close it).

## 2. media-convert — PROVISIONAL CRF->HW quality mapping per backend/OS

Risk as documented (`references/hwaccel.md`, Quality mapping PROVISIONAL): the
CRF-to-`cq`/`qp`/`global_quality` numbers are starting points, never
calibrated (#181 closed without calibration; #242 pinned the exact tables +
fallback, no GPU encode).

Reproduction (2026-12-16, no GPU, detection + mapping only):

- Exact tables unchanged: nvenc `-preset p4 -tune hq -rc vbr -cq N -b:v 0`,
  amf `-usage transcoding -quality balanced -rc cqp -qp_i/-p/-b N`, qsv
  `-preset medium -global_quality N`, vaapi `-qp N`, videotoolbox
  `-q:v max(1,round(100-N*1.6))`. Pinned at two CRF points now (N=18 and
  N=23: vt 71/63) so any retune of the numbers or the 1.6 slope shows up.
- Semantics unchanged (now in `references/hwaccel.md`): nvenc `-cq` is a VBR
  quality target (closest to CRF, still not equal); amf/vaapi `-qp_*`/`-qp`
  are fixed-QP (CQP, no rate adaptation); qsv `-global_quality` behaves like
  ICQ; videotoolbox `-q:v` is an opaque 0-100 scale. Same N does NOT mean the
  same quality across backends or vs CPU CRF N.
- Pinned by `hwaccel_tests` (#299 extends the #242 exact-flags pin from N=18
  to N=23 for nvenc/amf/qsv/vaapi; vt 0/18/23/51/62 already pinned). Changing
  any flag or the vt slope flips the test; recalibration is a separate card.

Calibration protocol (one GPU per backend/OS; owner hardware only):

1. Matrix: Linux x nvenc/amf/qsv/vaapi, Windows x nvenc/amf/qsv,
   macOS x videotoolbox (Intel Mac qsv only if the build ships it; HW rows
   that need a driver stay `optional` in `requirements.tsv`, installed by the
   owner via the documented vendor path — never by the scripts).
2. Per cell: same source set (still + clip, easy + hard content), `--hwaccel
   off` vs the backend at the same N, record wall time + `out_size` +
   SSIM/PSNR into `quality.csv` (`encoder` column already exists).
3. Decide per cell only on the gate output: the quality gate (`quality.py`,
   policy `warn`) stays the arbiter on both paths — a bad HW encode ships
   with WARN exactly like a bad CPU one. No per-backend N shift without the
   paired `quality.csv` delta in the same PR.
4. CI stays CPU-only (mocked detection/mapping + forced-fallback e2e through
   the `HOOKS["hwaccel"]` seam + env-forced nvenc failure); a real GPU
   encode never runs in CI.

Owner decision (2026-12-17, #333): CALIBRATE the cells the owner has
hardware for — Windows x nvenc (#353) and macOS x videotoolbox (#354), protocol
above. CPU default, HW opt-in and the gate as arbiter stay. The other cells
(Linux nvenc/amf/qsv/vaapi, Windows amf/qsv) stay PROVISIONAL with no card
until hardware is available. A mapping change lands only with its paired
`quality.csv` delta and the updated `hwaccel_tests` pin.

## Follow-ups (owner decisions #333; thresholds/mappings unchanged until they report)

- Dedup veto re-run at scale (protocol §1) — #351, done (result above).
- Dedup veto bounds work (memoise/early-exit/verdict cache; overflow to
  related) — #352, blocked by #351.
- HW quality calibration, Windows x nvenc — #353; macOS x videotoolbox — #354.
  Remaining cells: no hardware, no card (stay PROVISIONAL).
- Sensitive recalibration on new owner labels — standing invitation in
  `thresholds.md`, unchanged.
