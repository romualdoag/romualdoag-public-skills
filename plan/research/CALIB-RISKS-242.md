# CALIB-RISKS report (issue #242)

Status: measurement + documentation only. Date: 2026-12-15. Scope: synthetic
fixtures only (plus anonymized model scores already in the repo); no user media
touched; no threshold, algorithm or default changed. Tier: implementation done by
agent; advisor unavailable — owner reviews and records the decisions below.

Question per item: is the accepted/fixed calibration risk still what the docs say
it is? Method per item: re-run the synthetic measurement on current `main`,
record numbers, fix stale doc pointers. Fail-before: the repro scripts below
demonstrate each risk exists (a changed threshold would flip the pinned tests).

Environment of this run: Linux x86_64, ffmpeg 7.1.5, Python 3 stdlib only.
`plan/PITFALLS.md` (named in #242) does not exist on `main`; `plan/RISKS.md`
was read instead. Requisito macOS + Windows: every new check is pure Python
(+ ffmpeg where the suite already requires it, `HAVE`-guarded and skipped
cleanly); no shell-outs, no OS-specific paths.

## 1. media-dedup — faint-text veto (`simlib.py` `LOCAL_TOL = 32`)

Risk as documented (`references/thresholds.md`, Local detail LIMIT): the
absolute 32-luma tolerance lets two receipts with different amounts printed in
faint ink (contrast <= ~35 levels below background) pass as `same`; the 512-px
tiles alone let them through too (max tile 0.5-2.1, limit 10), so the veto is
the only guard and it does not see them.

Reproduction (2026-12-15, `tests/textimg.py::receipt_faint` 600x900 scale 3,
`simlib.local_detail_aligned` + `compare_frames`):

| ink contrast N | local excess | verdict | doc value |
|---|---|---|---|
| 100 | 37.44 | related | 38.47 related |
| 50 | 9.31 | related | 9.56 related |
| 40 | 3.69 | related | 3.78 related |
| 35 | 0.89 | **same** | 0.89 same |
| 25 | 0.00 | **same** | 0.00 same |

Boundary reproduced exactly (40 rejects, 35 passes); the 100/50/40 deltas
(< 3 %) are ffmpeg-version noise. Direction: unsafe (a wrong `same` is moved
to `_duplicados/`); frequency bound: only same-template documents whose
*changed* ink is all fainter than ~35 levels (grey secondary/disabled UI text,
watermarks, light timestamps) — full-contrast changes are rejected at x12+.
Pinned by `test_verify.py::test_faint_text_known_risk`, now also at the 40/35
boundary (#242).

Cost side: the veto runs per image pair that passes the tiles, inside clique
grouping (k files -> k(k-1)/2 checks — `scan.py` grouping, `thresholds.md`
Grouping). Measured here: ~1 s per passing 600x900 pair, ~7 s per failing one
(search runs) on this box. Quadratic in cluster size, unchanged.

Stale pointers fixed in `thresholds.md` (#242):
- "Not measured on real photos yet (issue #70)": imprecise. #70 (closed D13)
  recorded the A01 real-library measurements that motivated the veto (10 of 75
  image `same` groups / 18 of 136 losers were same-template documents), and D20
  measured 8 of 116 true pairs staying `related` on the real sample. Still
  open is only the false-`related` (safe miss) rate of the veto on real
  HEIC/sensor-noise re-encodes at scale. The audit lanes that could measure it
  (A01 #56, D12 #41) are both closed; the re-run is now #351
  (see `CALIB-FOLLOWUP-299.md`, owner decision #333).
- "Tracked in issue #41": #41 (D12 perf) is closed; the remaining bounds work
  (memoised native decode/envelopes per file and size, early exit past the
  limit, persistent pair-verdict cache; any cap must send overflow to related,
  never to same) is now #352 (blocked by #351).

Owner decision (proposal): ACCEPT the faint-ink risk as documented (lowering
the tolerance would turn heavy re-encodes of detailed photos into misses —
wrong direction); ACCEPT the quadratic cost (correctness over speed per
AGENTS.md); open a follow-up card for the bounds work and/or the real-photo
veto re-run only if either stops being acceptable. No threshold change.

## 2. media-sensitive — `rev_second = 0.30` is in-sample

Risk as filed: 0.30 was picked on the same 114 owner-labelled points that quote
"0 misses / recall 28/28" — in-sample, no held-out or cross-validation.

Held-out estimate (2026-12-15, pure Python over
`tests/fixtures/s-tie2-177.json`; deterministic stratified folds by sorted idx
position % K within each label; per-fold refit bar = lowest bar catching all
*train* second-led sensitives):

| scheme | fixed rule 0.30, held-out misses | refit bar, held-out misses |
|---|---|---|
| 7-fold | 0/28 | 1/28 (idx 75, second 0.3577) |
| 4-fold | 0/28 | 1/28 (idx 75) |
| 2-fold | 0/28 | 2/28 (idx 75 + idx 98) |
| split-half even->odd / odd->even | 0 / 0 | 1 (idx 75) / 0 |

Reading: the *published fixed rule* holds 0 misses out of sample in every
scheme — the margin (lowest sensitive second 0.3577 vs highest cut second
0.2058, ~7x the 0.0083 int8-vs-fp32 drift bound) is doing the work, not the
point estimate. A purely data-driven refit would miss 1-2/28 out of sample,
which is why the bar rests on the unification argument (cut, corroboration and
lone bar all at 0.30) documented in `thresholds.md`, not on the ROC alone.
Near-tie pairs (sensitive 0.9933 vs not 0.9932; corroborated 0.7009/0.9742 vs
0.7033/0.9730) confirm no bar separates the classes — a human decides.
Pinned by `s04_heldout_242_tests` in `tests/run_tests.py` (#242); the
in-sample caveat is now in `thresholds.md`.

Owner decision (proposal): KEEP 0.30 with the in-sample caveat on record;
recalibrate only on genuinely new owner labels (the doc already says this).
No threshold change.

## 3. media-convert — PROVISIONAL CRF->HW quality mapping (`hwaccel.py`)

Risk as filed: the CRF-to-`cq`/`qp`/`global_quality` mapping is a starting
point, never calibrated (asked in #181, which closed without calibration).

What was measured without a GPU (detection only, no encode):
- Exact flag tables pinned in `hwaccel_tests` (#242): nvenc
  `-preset p4 -tune hq -rc vbr -cq N -b:v 0`; amf `-usage transcoding -quality
  balanced -rc cqp -qp_i/-qp_p/-qp_b N`; qsv `-preset medium -global_quality
  N`; vaapi `-qp N` (+`format=nv12,hwupload`, `-init_hw_device`); videotoolbox
  `-q:v max(1,round(100-N*1.6))`.
- Semantics differ per backend (now in `references/hwaccel.md`): nvenc `-cq`
  is a VBR quality target (closest to CRF, still not equal); amf `-qp_*` and
  vaapi `-qp` are fixed-QP (CQP), i.e. no rate adaptation; qsv
  `-global_quality` with `-preset medium` behaves like ICQ; videotoolbox
  `-q:v` is an opaque 0-100 scale. The same N therefore does NOT mean the same
  quality across backends, nor the same as CPU CRF N.
- Live behaviour on a GPU-less box with an nvenc/qsv-shipping ffmpeg 7.1.5:
  `available()` reports `nvenc, qsv`, `auto` resolves to `nvenc`; apply
  attempts hardware once, fails, and CPU-fallbacks journaled as
  `hwaccel_fallback` (safe by design, one wasted attempt). The doc's "What is
  checked" column said nvenc checks encoder + `nvidia-smi -L` — that check
  lives only in the doctor (`requirements.tsv` `hw-nvenc`) and
  `win-setup.ps1 -Hwaccel`, not in apply-time resolve; clarified in
  `references/hwaccel.md` (#242).
- The quality gate (`quality.py`, policy `warn`) stays the arbiter on both
  paths: a bad hardware encode is applied with WARN exactly like a bad CPU one
  (forced-fallback coverage via the `HOOKS["hwaccel"]` seam, existing tests).

Owner decision (proposal): KEEP CPU default, HW opt-in with the gate as
arbiter; do NOT tune the numbers without a GPU per backend/OS (the comparison
protocol — same source, `--hwaccel off` vs backend, wall time + `out_size` +
SSIM/PSNR in `quality.csv` — is in `references/hwaccel.md`). Calibrating is a
separate card if the owner wants it. No threshold change.

## Follow-ups (now tracked: see `CALIB-FOLLOWUP-299.md`, owner decisions #333)

- Dedup veto bounds work (memoise/early-exit/persistent verdict cache) — was #41 (closed); now #352.
- Dedup veto false-`related` rate on real HEIC/sensor noise — was A01 #56 (closed); now #351.
- HW quality calibration per backend/OS — was #181 (closed); now #353 (Windows nvenc) and #354 (macOS videotoolbox).
- Sensitive recalibration on new owner labels — standing invitation in `thresholds.md`.
