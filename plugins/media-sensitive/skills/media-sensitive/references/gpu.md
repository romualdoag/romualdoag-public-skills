# GPU and hardware decode (media-sensitive)

Opt-in GPU paths for `scripts/scan.py`. CPU is the default everywhere; CI
runs CPU + `--mock` only. CPU scans use the int8 second opinion; every GPU
backend uses the pinned fp32 ViT from the same upstream repo (see below).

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

**Second-opinion model on GPU (SENS-VIT-GPU #609).** The int8 ViT graph
(`model_quantized.onnx`) contains `DynamicQuantizeLinear`, which ONNX Runtime
lists for CPU/DirectML but not CUDA: in the owner's CUDA profile 393 nodes ran
on CPU (3996 ms) versus 1974 CUDA nodes (1208 ms). Any non-CPU provider
therefore loads the already pinned fp32 model (`adamcodd-vit-fp32`, role
`second-opinion-fp32`; the fp32 graph has no quantize ops), while CPU keeps
int8. The model name and SHA-256 are in `classifier.models` in `plan.json` and
in the `units.jsonl` resume header: an old CPU journal (int8) still resumes,
and an old GPU journal (int8) reprocesses because the model changed. Fetch
the fp32 file once before a GPU run (same consent/licence display as the
other weights): `python3 -I scripts/fetch_models.py --only adamcodd-vit-fp32`.
The GPU path refuses with that command if the file is missing; it never
silently falls back to the int8 model on CUDA. `--list` shows the cache state.

Windows CUDA DLLs from pip `nvidia-*` wheels live under
`site-packages/nvidia/**/bin` (the layout moves per generation, e.g.
`nvidia/cu13/bin/x86_64` + `nvidia/cudnn/bin`), off PATH. Before creating
any onnxruntime session the scan calls `onnxruntime.preload_dlls()` when the
build has it AND appends every DLL directory found under
`<site-packages>/nvidia` to PATH / `os.add_dll_directory` (handles kept
alive; idempotent; found with stdlib sysconfig/site paths, so it also works
inside the doctor's venv). No manual PATH change is needed. The doctor runs
a tiny Identity-model inference on the requested ExecutionProvider (not
just the provider list) and reports the real error + fix when inference
cannot run (`gpu-cuda: missing` with the DLL/error note).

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

One ffmpeg call per video (all sample instants of the unit, chunked only
when the argv would exceed the command-line budget) decodes each frame once
and emits the raw RGB tensors for BOTH models through a `split` filter with
the same filter order as the old PNG path (`SCALE,format=rgb24` then each
model's `pad`/`scale`), so tensors are byte-identical to the old
extract-PNG + `raw_rgb` chain and every model consumes the same
preprocessed frame (no more one ffmpeg spawn per frame per model). Still
images use one combined decode (`raw_rgb_multi`) for both tensors. The
tensors feed the same batched inference (`--infer-batch N`, default 32: one
`session.run` per model per batch). Tensors and verdicts are identical for
any N, so `--extract-batch`/`--infer-batch` stay out of
`plan.json`/`units.jsonl` like `--jobs`. On a 30 s 640x360 synthetic clip
(20 sampled frames, CPU) the profile was: probe 0.08 s, scene detection
0.29 s, old PNG+per-model raw decode 4.07 s (43 spawns) vs 1.75 s for the
one raw-tensor call (3 spawns total per unit); numpy preprocessing 0.06 s
for both models; inference is model-dependent (not included there, stub
0.001 s). Scene detection decodes the whole video and dominates long clips:
`--hwaccel` applies to it too. On videos the frames are processed
coarse-to-fine (base grid first, scene-change extras after) and inference
stops as soon as the unit tier is already `sensitive` (SENS-EARLY-EXIT #610);
the extraction itself stays one ffmpeg call per video (#601) and tiers are
identical to a full pass.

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
methods this ffmpeg sees. The backend is recorded in `plan.json` only: it is
decode-only and verdicts are identical, so it stays out of the resume journal
and switching it does not discard finished units.

To measure the gain, run the same scan twice on a fixed subset (CPU, then
`--hwaccel cuda|d3d11va|videotoolbox`) and compare the wall time. Inference
is a small fraction, so expect the GPU line to rise above 10% only when
decode was the bottleneck.

Calibration behind the corroboration bars: [thresholds.md](thresholds.md).
