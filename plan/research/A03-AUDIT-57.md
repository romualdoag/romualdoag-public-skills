# A03 - convert real-library audit (issue #57)

Status: research only - consolidation of the inputs already available; no code,
threshold or default changed. Date: 2026-12-20. Tier: L (owner audit lane).
All counts are aggregate; no filenames, folder names, dates, places or paths.

## 1. Inputs

- #57 comments 2026-12-20 15:26Z and 20:46Z (sample results from #40).
- #40 comments 2026-12-20 15:26Z (Windows sample run) and 20:46Z (macOS repeat).
- #351/#352 read-only scan and `plan/research/CALIB-FOLLOWUP-299.md` section 1
  (library scale and dedup scan phases; no convert plan output).
- Existing read-only kit: `plan/audits/OWNER-AUDIT-KIT.md` section 3
  (`audit_convert_summary.py`, computes N4/N4b and short-with-still counts from
  a convert `plan.json` without printing names).

The sample runs were executed by the owner on the owner's machines; the real
library is read-only and only copies outside it were converted. This report adds
no new measurement and does not invent values for missing fields.

## 2. Library scale (from #351/#352)

| Item | Value |
|---|---|
| files walked | 24041 |
| units | 10404 (4720 images + 5684 videos) |
| scan wall | 8h05 (29092 s) |
| phases (s) | walk 16.1, metadata 147.3, exact 0.2, features 774.8, images 26.5, videos 22035.1, groups 6105.2 |
| dedup pairs considered | 438127 image / 3953962 video |
| dedup verifications | 482 image tile / 4726 video; 3375 audio fingerprints |
| dedup result | 1307 `same` groups; 5360 `related` pairs (127 series + 778 loose; 4182 video) |

This is a media-dedup scan: it gives the library scale and phase times only.
It contains no convert class/rule counts and no N4/N4b count (gap, section 6).

## 3. Sample runs (convert)

Two different random samples, on different OS and main commits; do not pool them.

| | Run 1 | Run 2 |
|---|---|---|
| when / source | 2026-12-20 15:26Z, #40 comment | 2026-12-20 20:46Z, #40 comment / #57 comment |
| OS / main | native Windows, `c17a000` | macOS 27.2.1 (Apple M5), `55853a4` |
| sample | 360 media (235 images, 125 videos, 12 planted copies) + 244 JSON, ~390 MB, <= 25 MB; copied | new random sample: 348 Takeout media (<= 25 MB) + 12 planted copies + JSON, 592 files, 554 MB; copied and deleted; in-place mode |
| convert scan / apply | 191 s / 823 s | 32 s / 603 s |

### Convert outcomes

| Outcome | Run 1 | Run 2 |
|---|---|---|
| videos scanned / candidates | 120 scanned: 117 E1 (97.5%), 3 K1 (2.5%) | 120 videos in copied sample; 85 convert candidates, all E1 |
| converted | 67 (57.3% of the 117 E1) | 32 (37.6% of 85), all `size_grew`, all libx264 |
| rejected (total) | 50 (42.7% of 117) | 53 (62.4% of 85) |
| - output growth beyond limit (> 2.0x source) | 41 (35.0% of 117) | 43 (50.6% of 85) |
| - metadata parity (#550) | not reported in this run | 10 (11.8% of 85) |
| - MP4 header version (#535) | 9 (7.7% of 117) | 0 (#535 fixed) |

Notes: Run 1's 67 converted had "no quality warning" (#57 comment). Run 2
converted 32 with `size_grew` (warn only; ratio between 1.0x and 2.0x) and the
apply exited 3 + `accept` (#40 table). Run 2's full undo returned all 592 files
to their original paths with identical SHA-256 (#40).

Data consistency notes (not assumed or corrected here):
- #40 describes the Run 1 sample as 125 videos; #57 reports 120 videos scanned
  (117 E1 + 3 K1). The inputs do not explain the 5-video difference.
- Run 2 reports 85 candidates of 120 videos; the class/rule breakdown of the
  other 35 videos is not in the inputs.
- Run 1's encoder is not stated in the inputs; Run 2 states libx264 for all.

## 4. Quality warnings and parity failures

| Item | Run 1 | Run 2 |
|---|---|---|
| converted with no quality warning | 67 | not stated separately; all 32 carry `size_grew` |
| `size_grew` warnings | 0 reported | 32 |
| SSIM/PSNR/VMAF warnings | none reported | none reported |
| structural/parity rejections | 50 (41 growth, 9 header version) | 53 (43 growth, 10 metadata) |

No metric values (SSIM/PSNR/VMAF mean or 1 % low), no per-item `quality.csv`
rows and no source/output size ratios appear in the inputs. `size_grew` is
information, not a quality warning (`references/quality.md`), and the growth
rejections are the E1 > 2.0x guard.

## 5. Calibrated threshold proposal

**No calibrated threshold change is proposed from the available inputs.** The
inputs contain no SSIM/PSNR/VMAF distribution and no CRF split, so there is no
evidence to move any WARN/severe threshold or the CRF 18/20 choice. They stay
PROVISIONAL as in `references/quality.md` and SPEC 5.2.

What the counts do show (context for a calibration card, not numbers to fix):
- `size_grew` is the only warning observed (all 32 converted in Run 2; it is
  information per `references/quality.md`, not a quality-metric warning);
  growth beyond 2.0x rejected 41/117 (Run 1) and 43/85 (Run 2) candidates;
- after #535, header-version rejections fell from 9/117 to 0/85;
- metadata parity (#550) was 10/85 in Run 2 and was fixed by #550/#557.

To close this gap, a calibration measurement on copies outside the library must
record, per converted item: class/rule, CRF/preset, source and output size (or
ratio), SSIM mean and 1 % low, PSNR-Y mean and 1 % low, VMAF mean and 1 % low
(or `skipped (no libvmaf)`), plus `size_grew` and outcome; aggregate by class
and CRF, no names. Any threshold/CRF retune stays its own card with a
fail-before test, as in the #299/#333 pattern.

## 6. Gaps (why this PR is Refs #57, not Closes)

1. **N4/N4b motion parts that lost `Keys:ContentIdentifier`**: not counted in
   any input. The sample runs report only E1/K1 (Run 1) and E1 candidates (Run 2);
   there is no library-wide convert plan class/rule count and no confirmation
   that every short video with a same-stem still is N4/N4b `never`. The helper
   `audit_convert_summary.py` in `plan/audits/OWNER-AUDIT-KIT.md` section 3
   already computes `n4`, `n4b`, `n4_n4b_not_never`, `short_with_same_stem_still`,
   `short_with_still_n4_n4b_never` and `short_with_still_other` from a read-only
   `plan.json` and has not been run for A03 yet.
2. **HDR10 round-trip on real files**: no result in the inputs (synthetic C06
   fixtures only).
3. **Keys/GPS/date read in Apple Photos and Google Photos**: no result in the
   inputs.
4. **Linux `FileCreateDate`**: no Linux run in the inputs (Run 1 Windows, Run 2
   macOS); the `linux_only` allowlist row is not verified on real files.
5. **Quality metric distribution / CRF + threshold calibration**: absent (section 5).
6. **Whole-library convert class/rule distribution**: the #351/#352 scan is
   dedup-only (section 2); the convert audits are random samples.
7. **Sample accounting**: 125 vs 120 videos (Run 1 sample vs scanned) and the
   class breakdown of the remaining 35 videos in Run 2 are not in the inputs.

## 7. DoD check for #57

| DoD item | Status | Evidence |
|---|---|---|
| comment with counts: classes, N4/N4b, parity failures, quality warnings distribution | partial | classes/rejections/warnings in sections 3-4; N4/N4b missing (gap 1); counts live in this report because workers do not post issue comments |
| calibrated threshold proposal | not possible | section 5 (no metric values in inputs) |
| tests of touched plugin | n/a (docs-only) | `python3 -I plugins/media-convert/tests/run_tests.py` green; no code changed |
| check_repo + sync_shared --check | green | checked locally before the PR |
| privacy grep empty | green | `git diff origin/main` checked with the #57 privacy pattern: empty |
| DEVLOG row | added | `plugins/media-convert/DEVLOG.md` row `A03-AUDIT (#57)` |
| PR body `Closes #57` | not used | `Refs #57` because gaps 1-7 remain |
