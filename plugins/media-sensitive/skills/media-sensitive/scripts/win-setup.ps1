#Requires -Version 5.1
<#
.SYNOPSIS
  One-time setup for the media-sensitive skill on native Windows: no Git Bash,
  no WSL, no admin.

.DESCRIPTION
  Checks Python (>= 3.9), installs the pinned numpy + onnxruntime wheels plus
  tzdata (Windows has no system zoneinfo database and the scan resolves
  --tz through it) into every usable interpreter (`python` plus the
  `py`-launcher default when they differ)
  globally (no --user: the skill runs as `py -I scripts\...` and isolated
  mode ignores user site-packages, so a --user install would verify here
  yet stay invisible to the scan), verifies ffmpeg/ffprobe/exiftool are on
  PATH, and optionally fetches the hash-pinned models (fetch_models.py shows
  sizes and licences; passing -WithModels IS the consent, CI logs it).
  The optional -Gpu flag installs the matching GPU wheel instead of plain
  onnxruntime (DirectML for any DirectX 12 GPU, CUDA for NVIDIA; passing
  -Gpu IS the consent - nothing GPU-related is ever installed without it).
  Run once per machine, then follow QUICKSTART-WINDOWS.md:
      powershell -ExecutionPolicy Bypass -File scripts\win-setup.ps1 -WithModels
      powershell -ExecutionPolicy Bypass -File scripts\win-setup.ps1 -Gpu DirectML
      py -I scripts\fetch_models.py --verify
      py -I scripts\scan.py SRC --out PLAN --min-age 0
  The model download (fetch_models.py, stdlib only) is the ONLY step that uses
  the network; every SHA-256 is verified, a mismatch is deleted and refused.

.PARAMETER ModelsDir
  Where the verified models live. Default: the fetch_models.py default
  (%LOCALAPPDATA%\media-sensitive\models, or $XDG_CACHE_HOME when set).

.PARAMETER WithModels
  Also download + SHA-256-verify the default models (detector + second
  opinion, ~100 MB one time) after printing their licences and sizes.
  Without it, only the Python packages are installed.

.PARAMETER Gpu
  Optional GPU backend (S-GPU #182): DirectML (any DirectX 12 GPU) or CUDA
  (NVIDIA; also needs the NVIDIA driver/CUDA 12 runtime, which this script
  cannot install - see the CUDA EP docs). Passing -Gpu IS the consent to
  replace plain onnxruntime with the pinned onnxruntime-directml /
  onnxruntime-gpu wheel (same weights run on every provider; scan.py
  --gpu-provider selects it, missing backends fall back to CPU with a
  warning). Default None keeps CPU-only. Combines with -VerifyOnly to only
  report which EPs each interpreter sees.

.PARAMETER VerifyOnly
  Do not install or download anything: only check PATH + versions (like
  check_prereqs.sh on macOS/Linux) and exit 1 when something required
  is missing.
#>
[CmdletBinding()]
param(
    [string]$ModelsDir = "",
    [switch]$WithModels,
    [ValidateSet("None", "DirectML", "CUDA")]
    [string]$Gpu = "None",
    [switch]$VerifyOnly
)

$ErrorActionPreference = "Stop"
$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$Fetch = Join-Path $ScriptDir "fetch_models.py"

$fail = $false
function Say([string]$m) { Write-Host "win-setup: $m" }
function Fail([string]$m) { $script:fail = $true; Write-Host "win-setup: MISSING: $m" }

function Invoke-Native {
    # Run a native .exe so its stderr can never abort the script: Windows
    # PowerShell 5.1 + $ErrorActionPreference = "Stop" promotes native stderr
    # to a terminating NativeCommandError (even with 2>$null). Stdout passes
    # through (assign it at the call site); the exit code lands in
    # $script:LASTNATIVE - every caller judges that, never $LASTEXITCODE.
    param([scriptblock]$Cmd)
    $prev = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try { & $Cmd 2>$null } finally { $ErrorActionPreference = $prev }
    $script:LASTNATIVE = $LASTEXITCODE
}

function Onnx-Pin([string]$ver) {
    # Mirrors check_prereqs.sh (onnx_pin_for_minor): per-interpreter pins,
    # hardcoded so the setup needs no network to decide. 3.15+ has no wheel.
    $minor = $null
    if ($ver -match "^3\.(\d+)") { $minor = [int]$Matches[1] }
    if ($null -eq $minor) { return "" }
    if ($minor -eq 9) { return "1.19.2" }
    if ($minor -eq 10) { return "1.23.2" }
    if ($minor -ge 11 -and $minor -le 14) { return "1.32.0" }
    return ""
}

function Dml-Pin([string]$ver) {
    # onnxruntime-directml pins per interpreter (Windows-only wheels; verified
    # against PyPI 2026-12-14: 1.19.2 has cp39, 1.23.0 has cp310, 1.24.4 has
    # cp311-cp314). Used only with -Gpu DirectML (explicit consent).
    $minor = $null
    if ($ver -match "^3\.(\d+)") { $minor = [int]$Matches[1] }
    if ($null -eq $minor) { return "" }
    if ($minor -eq 9) { return "1.19.2" }
    if ($minor -eq 10) { return "1.23.0" }
    if ($minor -ge 11 -and $minor -le 14) { return "1.24.4" }
    return ""
}

# --- 1. Python (python.org build; `python` first: in CI it is setup-python's
# pinned interpreter, while the `py` launcher picks whatever is newest) ---
$Py = $null
foreach ($cand in @("python", "python3", "py")) {
    $cmd = Get-Command $cand -ErrorAction SilentlyContinue
    if ($cmd -and $cmd.Source) { $script:Py = $cmd.Source; break }
}
if (-not $Py) {
    Fail "no Python on PATH (install https://www.python.org/downloads/ and tick 'Add python.exe to PATH')"
} else {
    $null = Invoke-Native { & $Py -c "import sys; assert sys.version_info >= (3, 9)" }
    if ($script:LASTNATIVE -ne 0) {
        Fail "python at $Py is older than 3.9"
    } else {
        $ver = Invoke-Native { & $Py -c "import sys; print(sys.version.split()[0])" }
        Say (("python ok: " + $ver).Trim())
    }
}

# --- 2. numpy + onnxruntime + tzdata (global, never --user: see the header) ---
# tzdata rides along because Windows ships no system zoneinfo database and the
# scan resolves --tz (e.g. America/Sao_Paulo) through ZoneInfo (same lesson as
# media-organize's win-setup.ps1).
# Every usable interpreter is provisioned: `python` first (in CI that is
# setup-python's pinned 3.12) plus the `py`-launcher default when it is a
# different binary. `py` picks the NEWEST interpreter on the box, which may be
# a 3.15+ with no onnxruntime wheel at all: that one is skipped with a note and
# the user calls the older interpreter explicitly (QUICKSTART-WINDOWS step 1).
$Interps = @($Py)
$pyCmd = Get-Command "py" -ErrorAction SilentlyContinue
if ($pyCmd) {
    $pyExe = (Invoke-Native { & py -c "import sys; print(sys.executable)" } | Select-Object -First 1)
    if ($script:LASTNATIVE -eq 0 -and $pyExe) {
        $pyExe = ([string]$pyExe).Trim()
        if ($pyExe -and $pyExe -ine $Py) { $Interps += $pyExe }
    }
}
$probe = "import numpy, onnxruntime; print('onnxruntime ' + onnxruntime.__version__)"
$tzprobe = "import zoneinfo; zoneinfo.ZoneInfo('America/Sao_Paulo')"
$haveDeps = $false
if (-not $fail) {
    foreach ($interp in $Interps) {
        $ver = Invoke-Native { & $interp -c "import sys; print(sys.version.split()[0])" }
        $ver = ([string]$ver).Trim()
        if ($script:LASTNATIVE -ne 0 -or -not $ver) { Say "skipping $interp (does not run)"; continue }
        $pin = Onnx-Pin $ver
        if (-not $pin) { Say "skipping $interp (python $ver has no onnxruntime wheel, supported 3.9-3.14)"; continue }
        $got = Invoke-Native { & $interp -I -c $probe }
        $depsOk = ($script:LASTNATIVE -eq 0 -and $got)
        $null = Invoke-Native { & $interp -I -c $tzprobe }
        $tzOk = ($script:LASTNATIVE -eq 0)
        if (-not ($depsOk -and $tzOk) -and -not $VerifyOnly) {
            Say "installing numpy + onnxruntime==$pin + tzdata for $interp (global: py -I ignores user site-packages)..."
            $null = Invoke-Native { & $interp -m pip install --disable-pip-version-check "numpy" "onnxruntime==$pin" "tzdata" }
            if ($script:LASTNATIVE -ne 0) { Say "${interp}: pip install failed (see above)"; continue }
            $got = Invoke-Native { & $interp -I -c $probe }
            $depsOk = ($script:LASTNATIVE -eq 0 -and $got)
            $null = Invoke-Native { & $interp -I -c $tzprobe }
            $tzOk = ($script:LASTNATIVE -eq 0)
        }
        if ($depsOk -and $tzOk) {
            $haveDeps = $true
            Say ((("py deps ok ($interp): " + $got).Trim()) + "; tzdata ok: zoneinfo America/Sao_Paulo resolves")
        } elseif ($VerifyOnly) {
            Say "${interp}: numpy/onnxruntime/tzdata not importable"
        } else {
            Say "${interp}: numpy/onnxruntime/tzdata still not importable after install"
        }
    }
    if (-not $haveDeps) { Fail "no interpreter with numpy/onnxruntime/tzdata (supported: 3.9-3.14; use -VerifyOnly to check, else install one: https://www.python.org/downloads/)" }
}

# --- 2b. optional GPU wheel (S-GPU #182: explicit consent via -Gpu; never required) ---
# Passing -Gpu IS the consent to replace plain onnxruntime with the pinned GPU
# wheel for every usable interpreter (same weights run on every provider;
# scan.py --gpu-provider selects it later). Skip-if-present like every other
# tool here: an interpreter that already exposes the wanted EP is untouched.
# With -VerifyOnly this only reports which EPs each interpreter sees.
$epProbe = "import onnxruntime; print(','.join(onnxruntime.get_available_providers()))"
$haveGpu = $false
if ($Gpu -ne "None" -and -not $fail) {
    $wantEp = if ($Gpu -eq "CUDA") { "CUDAExecutionProvider" } else { "DmlExecutionProvider" }
    if ($VerifyOnly) {
        foreach ($interp in $Interps) {
            $eps = Invoke-Native { & $interp -I -c $epProbe }
            if ($script:LASTNATIVE -eq 0 -and $eps) { Say (("gpu EPs visible to ${interp}: " + $eps).Trim()) }
            else { Say "${interp}: onnxruntime not importable (install the CPU deps first)" }
        }
    } else {
        foreach ($interp in $Interps) {
            $ver = Invoke-Native { & $interp -c "import sys; print(sys.version.split()[0])" }
            $ver = ([string]$ver).Trim()
            if ($script:LASTNATIVE -ne 0 -or -not $ver) { Say "skipping GPU install for $interp (does not run)"; continue }
            if ($Gpu -eq "CUDA") { $pin = Onnx-Pin $ver; $wantPkg = "onnxruntime-gpu" }
            else { $pin = Dml-Pin $ver; $wantPkg = "onnxruntime-directml" }
            if (-not $pin) { Say "skipping GPU install for $interp (python $ver has no $wantPkg wheel, supported 3.9-3.14)"; continue }
            $eps = Invoke-Native { & $interp -I -c $epProbe }
            if ($script:LASTNATIVE -eq 0 -and $eps -match $wantEp) {
                $haveGpu = $true
                Say "skipping GPU install for $interp ($wantEp already visible)"
                continue
            }
            Say "installing $wantPkg==$pin for $interp (consent: you passed -Gpu $Gpu; replaces plain onnxruntime)..."
            $null = Invoke-Native { & $interp -m pip install --disable-pip-version-check "$wantPkg==$pin" }
            if ($script:LASTNATIVE -ne 0) {
                Say "${interp}: $wantPkg install failed; restoring plain onnxruntime==$(Onnx-Pin $ver)..."
                $null = Invoke-Native { & $interp -m pip install --disable-pip-version-check "numpy" "onnxruntime==$(Onnx-Pin $ver)" "tzdata" }
                continue
            }
            $eps = Invoke-Native { & $interp -I -c $epProbe }
            if ($script:LASTNATIVE -eq 0 -and $eps -match $wantEp) {
                $haveGpu = $true
                Say ((("gpu ok ($interp): " + $eps).Trim()))
            } elseif ($Gpu -eq "CUDA") {
                Say "${interp}: $wantPkg installed but $wantEp is still missing - install the NVIDIA driver/CUDA 12 runtime, then rerun (see https://onnxruntime.ai/docs/execution-providers/CUDA-ExecutionProvider.html)"
            } else {
                Say "${interp}: $wantPkg installed but $wantEp is still missing - needs a DirectX 12 GPU with an up-to-date driver"
            }
        }
        if (-not $haveGpu) { Fail "no interpreter exposes the requested GPU backend ($wantEp): fix the driver/runtime note above, or drop -Gpu and stay CPU-only" }
    }
}

# --- 3. ffmpeg/ffprobe/exiftool (the scan decodes and reads metadata with them) ---
if (-not $fail -or $VerifyOnly) {
    foreach ($t in @("ffmpeg", "ffprobe", "exiftool")) {
        $c = Get-Command $t -ErrorAction SilentlyContinue
        if (-not $c) {
            if ($t -eq "ffprobe") { Say "ffprobe not on PATH (optional here; needed only by recover flows)" }
            else { Fail "$t not on PATH (portable provision: media-organize win-setup.ps1, or winget install Gyan.FFmpeg / OliverBetz.ExifTool)" }
        } else {
            Say "$t ok: $($c.Source)"
        }
    }
}

# --- 4. models (fetch_models.py: licences + sizes + SHA-256, the only network step) ---
if ($WithModels -and -not $fail) {
    if ($VerifyOnly) { Fail "-WithModels cannot be combined with -VerifyOnly" }
    else {
        Say "fetching the default models (consent: you passed -WithModels; sizes/licences below)..."
        $fetchArgs = @("-I", $Fetch, "--yes")
        if ($ModelsDir) { $fetchArgs += @("--models-dir", $ModelsDir) }
        $null = Invoke-Native { & $Py @fetchArgs }
        if ($script:LASTNATIVE -ne 0) { Fail "model download/verify failed (see above; licences shown before anything was fetched)" }
        else { Say "models ok: hash-verified" }
    }
} elseif (-not $fail) {
    $fetchArgs = @("-I", $Fetch, "--verify")
    if ($ModelsDir) { $fetchArgs += @("--models-dir", $ModelsDir) }
    $null = Invoke-Native { & $Py @fetchArgs }
    if ($script:LASTNATIVE -ne 0) {
        if ($VerifyOnly) { Fail "models not cached/verified (run without -VerifyOnly and with -WithModels after agreeing to the licences)" }
        else { Say "models not yet cached: rerun with -WithModels after agreeing to the licences (fetch shows them first)" }
    } else { Say "models ok: cached and hash-verified" }
}

if ($fail) { Say "setup FAILED"; exit 1 }
Say "setup ok."
exit 0
