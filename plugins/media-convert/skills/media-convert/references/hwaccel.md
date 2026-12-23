# Hardware encoding (issue #181, `--hwaccel`)

Opt-in GPU encoding for `apply.py` re-encodes (remux is `-c:v copy` and never
touches an encoder). CPU (`libx264`/`libx265`) is the default and the
automatic fallback: any hardware attempt that fails — missing GPU, missing
driver, encode error, or an output the gates reject — is retried on CPU and
the fallback is journaled as a `hwaccel_fallback` warning. A hardware encode
whose quality metrics fall below the **severe floor** is also discarded and
retried on the CPU even under the default `warn` policy (#531): a SEVERE
verdict is never shipped from a hardware encoder. The gates
(structural, metadata parity, Apple, quality) are identical for both paths.

## Backends

| `--hwaccel` value | GPU | ffmpeg encoders (compat / hevc) | What is checked |
|---|---|---|---|
| `nvenc` | NVIDIA | `h264_nvenc` / `hevc_nvenc` | doctor: encoder + `nvidia-smi -L` (driver with a GPU); apply-time resolve: encoder + method only (a GPU-less box attempts hardware once, then CPU-fallbacks) |
| `amf` | AMD | `h264_amf` / `hevc_amf` | encoder (+ a GPU behind it at encode time) |
| `qsv` | Intel Quick Sync | `h264_qsv` / `hevc_qsv` | encoder (+ a GPU behind it at encode time) |
| `vaapi` | Linux Mesa/Intel/AMD | `h264_vaapi` / `hevc_vaapi` | encoder + `/dev/dri` |
| `videotoolbox` | macOS (built-in) | `h264_videotoolbox` / `hevc_videotoolbox` | encoder (no driver exists) |
| `auto` | — | — | first available above, in this order: nvenc, amf, qsv, vaapi, videotoolbox |
| `off` (default) | — | `libx264` / `libx265` | always works |

`scan.py --hwaccel ...` records the request in the plan settings and the
per-backend detection in `tool_versions.hwaccel`. `apply.py --hwaccel ...`
overrides the plan; without it the plan setting is used. Detection is
`ffmpeg -hwaccels` + `ffmpeg -encoders` (code: `scripts/hwaccel.py`); no GPU
is touched to detect.

Rules that stay CPU: remux items (stream copy), and interlaced sources kept
interlaced (hardware encoders write progressive only — a journaled note, same
as V6's reasoning). Everything else re-encoded may try hardware first.

## What needs installing (per OS/vendor)

Nothing here is installed by the scripts: `requirements.tsv` rows `hw-*`
are `optional` (the doctor only reports), and `win-setup.ps1` never installs
a driver (it only reports with `-Hwaccel`; `-VerifyOnly` downloads nothing
at all). Install the driver yourself, then re-run the doctor.

| Backend | Linux | macOS | Windows |
|---|---|---|---|
| nvenc | NVIDIA driver (`nvidia-smi -L` must list the GPU) + an ffmpeg with nvenc (Debian non-free, RPM Fusion/Packman) | n/a (no NVIDIA; use `videotoolbox`) | NVIDIA driver (GeForce/GameReady or datacenter) + Gyan Full/Essentials ffmpeg (both ship nvenc) |
| amf | AMD `amdgpu-pro`/Mesa + distro ffmpeg with amf | n/a | AMD Adrenalin + Gyan ffmpeg (ships amf) |
| qsv | Intel GPU + `intel-media-driver` (or Intel DSA) + distro ffmpeg with qsv | n/a (Intel Macs: qsv exists in some builds, no install) | Intel DSA + Gyan ffmpeg (ships qsv) |
| vaapi | Intel `intel-media-driver` / AMD `mesa-va-drivers`; `/dev/dri` must exist (headless/server boxes report missing) | n/a | n/a |
| videotoolbox | n/a | built in; any brew ffmpeg ships it | n/a |

## Quality mapping (PROVISIONAL)

There is no validated CRF correspondence for these encoders, so the mapping
is a starting point and the quality gate (`quality.py`, policy `warn`) stays
the arbiter — a hardware encode that measures badly is applied with the same
WARN a CPU encode would get:

| Backend | Flags for CRF N |
|---|---|
| nvenc | `-preset p4 -tune hq -rc vbr -cq N -b:v 0` |
| amf | `-usage transcoding -quality balanced -rc cqp -qp_i N -qp_p N -qp_b N` |
| qsv | `-preset medium -global_quality N` |
| vaapi | `-qp N` (+ `format=nv12,hwupload` tail; needs `-init_hw_device`) |
| videotoolbox | `-q:v max(1, round(100 - N*1.6))` (0-100 scale, higher is better) |

What N means differs per backend, and none of it is calibrated (asked in #181,
closed without calibration; #242 measured only the tables and the fallback,
no GPU encode):
- nvenc `-cq N` under `-rc vbr` is a VBR quality target - the closest analogue
  to CRF, still not the same rate control as `libx264` CRF. Known limit
  (#531): with `-b:v 0` and no explicit `-maxrate`, NVENC applies a default
  bitrate ceiling (~12 Mbps on the noisy 720p repro), so noisy/grainy video
  ignores N and can land at SSIM 0.55. `-maxrate 200M -bufsize 400M` only
  raised it to 0.815 (CPU 0.960); `-rc constqp -qp N` reached 0.966 but was
  not calibrated on ordinary clips, so the 1:1 `-cq N` mapping stays
  (ordinary clips matched or beat CPU in #353) and a result below the severe
  quality floor is retried on the CPU automatically.
- amf `-qp_i/-qp_p/-qp_b N` and vaapi `-qp N` are fixed-QP (CQP): no rate
  adaptation, so the same N behaves differently across easy/hard content.
- qsv `-global_quality N` with `-preset medium` behaves like ICQ (quality
  target with lookahead), closer to CRF in spirit than CQP.
- videotoolbox `-q:v` is an opaque 0-100 scale (higher is better): the linear
  `100 - 1.6N` map is a guess, not a fit. ffmpeg maps it to the VideoToolbox
  `Quality` property (constant-quality mode on Apple Silicon), not to an
  average-bitrate property, so NVENC's VBR default ceiling does not apply to
  videotoolbox; where `-q:v` is unavailable ffmpeg fails the hardware attempt
  and the normal CPU fallback (now including the severe-floor retry) runs.

So the same N does NOT mean the same quality across backends, nor the same as
CPU CRF N - expect different `out_size`/SSIM/PSNR per backend at the same N.
Calibrating needs one GPU per backend/OS: Windows x nvenc is issue #353 and
macOS x videotoolbox is #354 (owner decision #333); other cells have no card. #353 measured nvenc 1:1 `-cq N` as
equal or better than CPU on ordinary clips (real/easy/hard groups) and opened #531 for the noisy
default-bitrate ceiling; the exception is handled by the severe-floor CPU retry, not by a mapping change. #354 measured videotoolbox below the CPU at the same N (H.264 and HEVC): the proposed remap (`-q:v round(103 - 1.6*N)` for H.264, separate HEVC) is not applied here — it waits for a separate card/PR with the paired `quality.csv` delta and the updated `hwaccel_tests` pin (still 71/63). Until then the mapping stays PROVISIONAL and pinned by `hwaccel_tests`
(#299 extends the pin to a second CRF point; the per-backend/OS calibration
protocol and the owner decision live in the CALIB-FOLLOWUP-299 research note).

Hardware trades bits for speed: expect a larger file than the CPU CRF at a
similar metric. Compare with `quality.csv` (`encoder` column) before
recommending `--hwaccel` for a library: same source, `--hwaccel off` vs the
backend, wall time + `out_size` + SSIM/PSNR.

## Hybrid CPU/GPU (`--hwaccel hybrid`, #598)

`--hwaccel hybrid` is an opt-in run-level mode for `apply.py` (also recorded
by `scan.py --hwaccel hybrid` in the plan settings): CPU workers (`--jobs N`,
default 1) and GPU workers (`--gpu-jobs N`, default 1) pull items from ONE
shared queue and write ONE journal under ONE lock. The GPU pool resolves the
first available backend (`auto` order) per item; each item keeps the same
quality gates and CPU fallback as a single-backend run, and the journal's
`hwaccel` field records the backend actually used (`off` for a CPU-routed item
or a CPU fallback, otherwise the backend name). `--hybrid-route large` is the
optional routing rule: items with >= 1920x1080 frames (or a source >= 100 MiB)
go to the GPU pool, small ones to the CPU pool; `off` (default) lets either
pool take the next item from the shared queue. Without a usable GPU backend the
run behaves exactly as a CPU-only run (all items on CPU with `--jobs` workers).
Hybrid resume and undo are the same as a single-backend run (the journal is
written in plan order; done/kept items are skipped, interrupted items follow the
same WAL/undo rules). Trade-off: GPU items encode faster but can be larger
(NVENC field median 2.4x vs CPU ~2.0x) and quality mapping stays PROVISIONAL;
the growth forecast line and the consolidate stage question state that
trade-off. `--gpu-jobs`/`--hybrid-route` require `--hwaccel hybrid`.

## CI

Runners have no GPU: CI stays CPU-only. The plugin test suite (not installed
with the skill) mocks detection/quality mapping and forces one hardware
failure through the `HOOKS["hwaccel"]` seam to prove the CPU fallback with
the real gates — never a real GPU encode.
