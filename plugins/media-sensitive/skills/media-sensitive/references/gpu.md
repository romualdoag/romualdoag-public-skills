# GPU and hardware decode (media-sensitive)

Opt-in GPU paths for `scripts/scan.py`. CPU is the default everywhere; the
same hash-pinned weights run on every provider and CI runs CPU + `--mock`
only.

## Inference providers (`--gpu-provider`)

`cpu` (default) | `auto` (first available of CUDA, DirectML, CoreML, else
CPU) | `cuda` (NVIDIA) | `dml`/`directml` (Windows DirectX 12) | `coreml`
(macOS).

A GPU backend runs only when the installed onnxruntime build provides it;
otherwise the scan warns on stderr and falls back to CPU. The effective
backend is read back from the session, never the request: a silent CPU
fallback records CPU with a session-level warning, and two disagreeing
sessions refuse the run instead of a split verdict. The provider is recorded
in `plan.json`/`units.jsonl`, so changing it reprocesses every unit.

Per-OS/vendor installs (nothing GPU-related is installed without consent):

- Linux + NVIDIA: `pip install onnxruntime-gpu==PIN` into the skill venv
  (PIN follows the interpreter: 3.9: 1.19.2, 3.10: 1.23.2, 3.11-3.14:
  1.32.0; none for 3.15+) plus the NVIDIA driver/CUDA runtime.
- Windows: `win-setup.ps1 -Gpu DirectML` (any DirectX 12 GPU) or
  `-Gpu CUDA` (NVIDIA); passing `-Gpu` IS the consent. For CUDA the setup
  provisions the runtime on its own, in order (S-GPU #200; `-VerifyOnly`
  only reports):
  (1) the pip CUDA runtime matching the pinned wheel (only the 1.32 / CUDA 13
  wheels: `nvidia-cublas` + `nvidia-cudnn-cu13`, no login/admin) with the nvidia DLL dirs persisted
  to the user PATH, then (2) the CUDA toolkit via
  `winget install -e --id Nvidia.CUDA` (a missing winget is reported with
  the fix), then (3) the manual CUDA 13 + cuDNN 9 + MSVC links. The gate is
  the DLLs actually loading (`cublasLt64_13.dll` / `cudnn64_9.dll` on PATH;
  the script diagnoses disk-vs-PATH when the provider stays missing with
  Error 126). The run still fails clearly when no interpreter exposes
  `CUDAExecutionProvider`.
- macOS: no extra package (CoreML ships in the onnxruntime wheel).

`scripts/check_prereqs.sh --json` reports the `gpu-*` rows and the providers
the scan interpreter sees; `scripts/fetch_models.py --list` shows them too.

To measure the gain on the user's library, run the same scan twice (CPU,
then `--gpu-provider cuda|dml|coreml`) and compare the wall time.

## Decode and batching (`--hwaccel`, `--extract-batch`, `--infer-batch`)

Frame batches (`--extract-batch N`, default 8: N frames per ffmpeg call)
and inference batches (`--infer-batch N`, default 32: one
`session.run` per model per batch) keep frames byte-identical and verdicts
identical for any N, so both stay out of `plan.json`/`units.jsonl` like
`--jobs`.

`scan.py --hwaccel off|auto|cuda|d3d11va|videotoolbox` (default `off` =
CPU) decodes video through the GPU: `cuda` (NVIDIA, Linux + Windows, needs
the driver), `d3d11va` (Windows, any DirectX 11 GPU), `videotoolbox`
(macOS, no driver), `auto` (first method for the OS, else CPU). A backend
runs only when `ffmpeg -hwaccels` lists it; a runtime failure warns
(`hwaccel_fallback: <backend> ...`) and retries the frames on explicit CPU
(never re-resolves `auto`). Scene detection applies the same rule once up
front, and later chunks go straight to CPU after the first failure, so there
is no retry-per-chunk loop. Nothing is installed, no driver, no admin: the
stock ffmpeg already reports these methods (Gyan Full on Windows);
`scripts/check_prereqs.sh --json` reports the `hw-decode-*` rows and the
methods this ffmpeg sees. The backend is recorded in
`plan.json`/`units.jsonl`, so changing it reprocesses every unit.

To measure the gain, run the same scan twice on a fixed subset (CPU, then
`--hwaccel cuda|d3d11va|videotoolbox`) and compare the wall time. Inference
is a small fraction, so expect the GPU line to rise above 10% only when
decode was the bottleneck.

Calibration behind the corroboration bars: [thresholds.md](thresholds.md).
