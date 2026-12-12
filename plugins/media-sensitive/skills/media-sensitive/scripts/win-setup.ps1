#Requires -Version 5.1
<#
.SYNOPSIS
  One-time setup for the media-sensitive skill on native Windows: no Git Bash,
  no WSL, no admin.

.DESCRIPTION
  Checks Python (>= 3.9), installs the pinned numpy + onnxruntime wheels plus
  tzdata (Windows has no system zoneinfo database and the scan resolves
  --tz through it)
  globally (no --user: the skill runs as `py -I scripts\...` and isolated
  mode ignores user site-packages, so a --user install would verify here
  yet stay invisible to the scan), verifies ffmpeg/ffprobe/exiftool are on
  PATH, and optionally fetches the hash-pinned models (fetch_models.py shows
  sizes and licences; passing -WithModels IS the consent, CI logs it).
  Run once per machine, then follow QUICKSTART-WINDOWS.md:
      powershell -ExecutionPolicy Bypass -File scripts\win-setup.ps1 -WithModels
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

.PARAMETER VerifyOnly
  Do not install or download anything: only check PATH + versions (like
  check_prereqs.sh on macOS/Linux) and exit 1 when something required
  is missing.
#>
[CmdletBinding()]
param(
    [string]$ModelsDir = "",
    [switch]$WithModels,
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
$Pin = ""
if (-not $fail) {
    $ver = Invoke-Native { & $Py -c "import sys; print(sys.version.split()[0])" }
    $Pin = Onnx-Pin (([string]$ver).Trim())
    if (-not $Pin) {
        Fail "python $ver has no onnxruntime wheel (supported: 3.9-3.14); install another interpreter first"
    } else {
        $probe = "import numpy, onnxruntime; print('onnxruntime ' + onnxruntime.__version__)"
        $tzprobe = "import zoneinfo; zoneinfo.ZoneInfo('America/Sao_Paulo')"
        $got = Invoke-Native { & $Py -I -c $probe }
        $depsOk = ($script:LASTNATIVE -eq 0 -and $got)
        $null = Invoke-Native { & $Py -I -c $tzprobe }
        $tzOk = ($script:LASTNATIVE -eq 0)
        if ($depsOk -and $tzOk) {
            Say ((("py deps ok: " + $got).Trim()) + "; tzdata ok: zoneinfo America/Sao_Paulo resolves")
        } elseif ($VerifyOnly) {
            Fail "numpy/onnxruntime/tzdata not importable (run without -VerifyOnly to install numpy + onnxruntime==$Pin + tzdata)"
        } else {
            Say "installing numpy + onnxruntime==$Pin + tzdata (global: py -I ignores user site-packages)..."
            $null = Invoke-Native { & $Py -m pip install --disable-pip-version-check "numpy" "onnxruntime==$Pin" "tzdata" }
            if ($script:LASTNATIVE -ne 0) { Fail "pip install numpy onnxruntime==$Pin tzdata failed" }
            else {
                $got = Invoke-Native { & $Py -I -c $probe }
                $depsOk = ($script:LASTNATIVE -eq 0 -and $got)
                $null = Invoke-Native { & $Py -I -c $tzprobe }
                $tzOk = ($script:LASTNATIVE -eq 0)
                if (-not $depsOk -or -not $tzOk) { Fail "numpy/onnxruntime/tzdata still not importable after install" }
                else { Say ((("py deps ok: " + $got).Trim()) + "; tzdata ok") }
            }
        }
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
