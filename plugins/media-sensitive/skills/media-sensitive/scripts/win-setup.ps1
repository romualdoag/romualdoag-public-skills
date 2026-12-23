#Requires -Version 5.1
<#
.SYNOPSIS
  One-time setup for the media-sensitive skill on native Windows: no Git Bash,
  no WSL, no admin.

.DESCRIPTION
  Checks Python (>= 3.9), installs the pinned numpy + onnxruntime wheels plus
  pinned tzdata (Windows has no system zoneinfo database and the scan resolves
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
  (NVIDIA). Passing -Gpu IS the consent to replace plain onnxruntime with
  the pinned onnxruntime-directml / onnxruntime-gpu wheel AND to provision
  its runtime. For CUDA the script provisions the runtime on its own, in
  order (S-GPU #200): (1) the pip CUDA runtime matching onnxruntime-gpu
  1.32/CUDA 13 (nvidia-cublas + nvidia-cudnn-cu13, no login/admin) with the
  nvidia DLL dirs persisted to the user PATH, then (2) the CUDA toolkit via
  winget (Nvidia.CUDA; missing winget is reported with the fix), then (3)
  the manual CUDA 13 + cuDNN 9 + MSVC links - and the run still fails
  clearly when no interpreter exposes CUDAExecutionProvider (CPU uses int8,
  GPU uses the pinned fp32 ViT; scan.py --gpu-provider selects it, missing
  backends fall back to CPU with a warning). Default None keeps CPU-only.
  Combines with -VerifyOnly to only report which EPs each interpreter sees.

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

function Numpy-Pin([string]$ver) {
    # numpy Windows-wheel pins per interpreter (checked against PyPI
    # 2026-12-20): 3.9: 2.0.2, 3.10: 2.2.6, 3.11: 2.4.6, 3.12-3.14: 2.5.5.
    $minor = $null
    if ($ver -match "^3\.(\d+)") { $minor = [int]$Matches[1] }
    if ($null -eq $minor) { return "" }
    if ($minor -eq 9) { return "2.0.2" }
    if ($minor -eq 10) { return "2.2.6" }
    if ($minor -eq 11) { return "2.4.6" }
    if ($minor -ge 12 -and $minor -le 14) { return "2.5.5" }
    return ""
}

function Tzdata-Pin {
    # Pure-Python wheel (all interpreters); pinned like every other install.
    return "2026.6"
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

function CudaRuntime-Pin([string]$ortPin) {
    # pip CUDA-runtime specs matching the onnxruntime-gpu generation (S-GPU
    # #200; checked 2026-12-14 against the onnxruntime-gpu 1.32.0 metadata on
    # PyPI, whose cuda/cudnn extras are nvidia-cuda-*~=13.0 and
    # nvidia-cudnn-cu13~=9.0). The nvidia-cublas-cu13 suffixed package is a
    # deprecated upstream stub ("Use nvidia-cublas instead"), so the real
    # cuBLAS package is pinned (nvidia-cudnn-cu13 requires it anyway).
    # Older onnxruntime-gpu pins are the CUDA 12 generation (1.23.x) or older
    # (1.19.x): no pip spec here, they fall through to winget/manual below.
    if ($ortPin -like "1.32.*") { return @("nvidia-cublas~=13.0", "nvidia-cudnn-cu13~=9.0") }
    return @()
}

function Find-NvidiaDllDir([string]$nvidiaRoot, [string]$dllName) {
    # Locate a pip nvidia DLL by FILE NAME under site-packages\nvidia: the
    # per-wheel sublayout moves between generations (cuBLAS lived under its
    # own per-package bin dir on CUDA-12 wheels but ships at
    # nvidia\cu13\bin\x86_64 on the 1.32/CUDA-13 wheels), so fixed subpaths miss it, the EP stays
    # invisible (Error 126) and the setup falls through to the GB-sized
    # winget toolkit for nothing. Returns the distinct directories holding
    # $dllName (possibly none). Shared by Ensure-NvidiaDllPath (persist) and
    # Find-CudaDllState (diagnose) so both always agree.
    if (-not $nvidiaRoot -or -not (Test-Path $nvidiaRoot)) { return @() }
    $dirs = Get-ChildItem -Path $nvidiaRoot -Filter $dllName -Recurse -File `
        -ErrorAction SilentlyContinue | ForEach-Object { $_.DirectoryName } | Sort-Object -Unique
    if ($null -eq $dirs) { return @() }
    return @($dirs)
}

function Ensure-NvidiaDllPath([string]$interp) {
    # The pip nvidia wheels keep their DLLs under site-packages\nvidia (the
    # exact subdir moves per generation: nvidia\cu13\bin\x86_64 on the
    # 1.32/CUDA-13 wheels), which Windows never searches: on the owner's PC
    # the CUDA EP kept failing with Error 126 until those bin dirs reached
    # PATH. Persist every dir holding a wanted DLL to the USER Path (no
    # login, no admin) and to this session so the EP re-probe below sees
    # them. Skip-if-present like every step.
    $site = Invoke-Native { & $interp -c "import site; print(site.getsitepath())" }
    if ($script:LASTNATIVE -ne 0 -or -not $site) { return }
    $site = ([string]$site).Trim()
    $nvidiaRoot = Join-Path $site "nvidia"
    $userPath = [Environment]::GetEnvironmentVariable("Path", "User")
    if ($null -eq $userPath) { $userPath = "" }
    $seen = @()
    foreach ($dll in @("cublasLt64_13.dll", "cudnn64_9.dll")) {
        foreach ($dir in @(Find-NvidiaDllDir $nvidiaRoot $dll)) {
            if ($seen -contains $dir) { continue }
            $seen += $dir
            if ((@($env:Path -split ";" | Where-Object { $_ -ne "" }) -contains $dir)) {
                Say "nvidia DLL path already on PATH: $dir"
                continue
            }
            Say "adding nvidia DLL path to the user PATH (no admin): $dir"
            $userPath = if ($userPath) { $userPath + ";" + $dir } else { $dir }
            [Environment]::SetEnvironmentVariable("Path", $userPath, "User")
            $env:Path = $env:Path + ";" + $dir
        }
    }
}

function Find-CudaDllState([string]$interp) {
    # Owner-PC finding (Error 126): the wheel being installed is NOT the
    # gate - the CUDA EP only appears when cublasLt64_13.dll / cudnn64_9.dll
    # actually LOAD, which needs their bin dirs on PATH. The DLLs are found
    # by FILE NAME under site-packages\nvidia (same Find-NvidiaDllDir glob as
    # Ensure-NvidiaDllPath: the sublayout moves per generation, e.g.
    # nvidia\cu13\bin\x86_64 on the 1.32/CUDA-13 wheels). Read-only
    # diagnosis used by the install branch (why is the EP still missing?) and
    # by -VerifyOnly (report-only): DLLs on disk vs DLLs visible on PATH.
    $site = Invoke-Native { & $interp -c "import site; print(site.getsitepath())" }
    if ($script:LASTNATIVE -ne 0 -or -not $site) { return "could not locate site-packages" }
    $site = ([string]$site).Trim()
    $nvidiaRoot = Join-Path $site "nvidia"
    $want = @("cublasLt64_13.dll", "cudnn64_9.dll")
    $found = @(); $missing = @()
    foreach ($dll in $want) {
        if (@(Find-NvidiaDllDir $nvidiaRoot $dll).Count -gt 0) { $found += $dll } else { $missing += $dll }
    }
    $onPath = @()
    foreach ($d in @("cublasLt64_13.dll", "cudnn64_9.dll")) {
        if (Get-Command $d -ErrorAction SilentlyContinue) { $onPath += $d }
    }
    $disk = "on disk: $($found.Count)/$($want.Count) expected DLLs"
    if ($missing.Count -gt 0) { $disk += " (missing: " + ($missing -join ", ") + ")" }
    $vis = if ($onPath.Count -gt 0) { $onPath -join ", " } else { "none (Error 126 until the nvidia bin dirs are on PATH)" }
    return "$disk; on PATH: $vis"
}

function Install-CudaRuntime([string]$interp, [string]$ortPin, [string]$epProbe, [string]$wantEp) {
    # Ordered CUDA-runtime provisioning for ONE interpreter (S-GPU #200).
    # Consent is the -Gpu CUDA flag itself: callers only reach here in the
    # install branch (never under -VerifyOnly, which only reports).
    # Returns $true when $wantEp becomes visible.
    # (1) pip CUDA runtime (no login, no admin) + DLL visibility.
    $specs = CudaRuntime-Pin $ortPin
    if ($specs.Count -eq 0) {
        Say "${interp}: no pip CUDA runtime spec for onnxruntime-gpu==$ortPin (pre-CUDA-13 generation); skipping to winget/manual below"
    } else {
        Say "installing the pip CUDA runtime for $interp (no login, no admin: $($specs -join ' '))..."
        $null = Invoke-Native { & $interp -m pip install --disable-pip-version-check $specs }
        if ($script:LASTNATIVE -ne 0) {
            Say "${interp}: pip CUDA runtime install failed (see above); trying winget below"
        } else {
            $null = Ensure-NvidiaDllPath $interp
            $eps = Invoke-Native { & $interp -I -c $epProbe }
            if ($script:LASTNATIVE -eq 0 -and $eps -match $wantEp) {
                Say ((("gpu ok ($interp): " + $eps).Trim()))
                return $true
            }
            Say "${interp}: pip CUDA runtime installed but $wantEp is still missing (DLL state: $(Find-CudaDllState $interp)); trying winget below"
        }
    }
    # (2) winget CUDA toolkit (the toolkit installer may ask for admin).
    $winget = Get-Command "winget" -ErrorAction SilentlyContinue
    if (-not $winget) {
        Say "${interp}: winget not found - install App Installer from the Microsoft Store (https://aka.ms/getwinget), then run: winget install -e --id Nvidia.CUDA --silent"
    } else {
        Say "installing the CUDA toolkit via winget for $interp (Nvidia.CUDA; the toolkit installer may ask for admin)..."
        $null = Invoke-Native { & $winget.Source install -e --id Nvidia.CUDA --silent --accept-source-agreements --accept-package-agreements }
        if ($script:LASTNATIVE -ne 0) {
            Say "${interp}: winget Nvidia.CUDA install failed (see above); manual steps below"
        } else {
            $eps = Invoke-Native { & $interp -I -c $epProbe }
            if ($script:LASTNATIVE -eq 0 -and $eps -match $wantEp) {
                Say ((("gpu ok ($interp): " + $eps).Trim()))
                return $true
            }
            Say "${interp}: winget Nvidia.CUDA installed but $wantEp is still missing (a toolkit install can need a new shell/driver); manual steps below"
        }
    }
    # (3) manual fallback: CUDA 13 + cuDNN 9 + MSVC (older onnxruntime-gpu
    # 1.23.x/1.19.x are the CUDA 12 generation: match the toolkit to the wheel).
    Say ("${interp}: manual CUDA setup (1.32.x needs CUDA 13 + cuDNN 9; 1.23.x/1.19.x need CUDA 12 + cuDNN 9): " +
        "CUDA toolkit https://developer.nvidia.com/cuda-downloads, " +
        "cuDNN 9 https://developer.nvidia.com/cudnn-downloads (free login), " +
        "MSVC build tools https://visualstudio.microsoft.com/visual-cpp-build-tools/ " +
        "(see https://onnxruntime.ai/docs/execution-providers/CUDA-ExecutionProvider.html), then rerun this script")
    return $false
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
        $numpyPin = Numpy-Pin $ver
        if (-not $pin -or -not $numpyPin) { Say "skipping $interp (python $ver has no pinned onnxruntime/numpy wheel, supported 3.9-3.14)"; continue }
        $got = Invoke-Native { & $interp -I -c $probe }
        $depsOk = ($script:LASTNATIVE -eq 0 -and $got)
        $null = Invoke-Native { & $interp -I -c $tzprobe }
        $tzOk = ($script:LASTNATIVE -eq 0)
        if (-not ($depsOk -and $tzOk) -and -not $VerifyOnly) {
            Say "installing numpy==$numpyPin + onnxruntime==$pin + tzdata==$(Tzdata-Pin) for $interp (global: py -I ignores user site-packages)..."
            $null = Invoke-Native { & $interp -m pip install --disable-pip-version-check "numpy==$numpyPin" "onnxruntime==$pin" "tzdata==$(Tzdata-Pin)" }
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
# wheel for every usable interpreter (CPU uses int8, GPU uses the pinned fp32
# ViT; scan.py --gpu-provider selects it later). Skip-if-present like every other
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
            if ($Gpu -eq "CUDA" -and $script:LASTNATIVE -eq 0 -and $eps) {
                # Report-only: -VerifyOnly never installs. Shows whether the
                # pip CUDA runtime is present (step 1 of Install-CudaRuntime).
                $rt = Invoke-Native { & $interp -c "import importlib.metadata as m; print(m.version('nvidia-cudnn-cu13'))" }
                if ($script:LASTNATIVE -eq 0 -and $rt) { Say (("pip CUDA runtime (nvidia-cudnn-cu13) for ${interp}: " + ([string]$rt).Trim())) }
                else { Say "${interp}: pip CUDA runtime not installed (a non-VerifyOnly -Gpu CUDA run would install it)" }
                Say (("CUDA DLL load state for ${interp}: " + (Find-CudaDllState $interp)))
            }
        }
        if ($Gpu -eq "CUDA") {
            $winget = Get-Command "winget" -ErrorAction SilentlyContinue
            if ($winget) { Say "winget ok: $($winget.Source) (a non-VerifyOnly -Gpu CUDA run would use it for Nvidia.CUDA)" }
            else { Say "winget not found (only matters for -Gpu CUDA: App Installer from the Microsoft Store, https://aka.ms/getwinget)" }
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
                $numpyPin = Numpy-Pin $ver
                Say "${interp}: $wantPkg install failed; restoring plain numpy==$numpyPin + onnxruntime==$(Onnx-Pin $ver) + tzdata==$(Tzdata-Pin)..."
                $null = Invoke-Native { & $interp -m pip install --disable-pip-version-check "numpy==$numpyPin" "onnxruntime==$(Onnx-Pin $ver)" "tzdata==$(Tzdata-Pin)" }
                continue
            }
            $eps = Invoke-Native { & $interp -I -c $epProbe }
            if ($script:LASTNATIVE -eq 0 -and $eps -match $wantEp) {
                $haveGpu = $true
                Say ((("gpu ok ($interp): " + $eps).Trim()))
            } elseif ($Gpu -eq "CUDA") {
                # S-GPU #200: provision the CUDA runtime on its own (pip
                # runtime + user-PATH DLLs, then winget, then manual links)
                # instead of stopping at a manual-install message.
                if (Install-CudaRuntime $interp $pin $epProbe $wantEp) { $haveGpu = $true }
            } else {
                Say "${interp}: $wantPkg installed but $wantEp is still missing - needs a DirectX 12 GPU with an up-to-date driver"
            }
        }
        if (-not $haveGpu) { Fail "no interpreter exposes the requested GPU backend ($wantEp) after the pip runtime + winget + manual steps above: fix the driver/runtime note, or drop -Gpu and stay CPU-only" }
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
