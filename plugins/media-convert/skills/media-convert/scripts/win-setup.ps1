#Requires -Version 5.1
<#
.SYNOPSIS
  One-time setup for the media-convert skill on native Windows: no Git Bash,
  no WSL, no admin, nothing installed - portable tools are only unzipped
  into $ToolsDir.

.DESCRIPTION
  Checks Python (>= 3.9, python.org build with the `py` launcher), installs the
  tzdata package (Windows has no system zoneinfo database), downloads the
  pinned portable exiftool + ffmpeg builds and verifies every tool runs.

  --hwaccel (issue #181) needs nothing extra downloaded: the Gyan ffmpeg
  builds below already ship the Windows hardware encoders (h264_nvenc,
  h264_amf, h264_qsv). What Windows cannot provide is the GPU driver - pass
  -Hwaccel to verify which encoder + GPU this machine has and get the
  per-vendor driver link. Drivers are NEVER installed by this script (manual
  vendor installers); -VerifyOnly additionally downloads NOTHING at all.

  CONSENT: running this script without -VerifyOnly downloads the portable
  tool zips (exiftool, ffmpeg) and pip-installs tzdata. Pass -VerifyOnly to
  only check PATH + versions (exit 1 when something required is missing).
  Run once per machine, then:
      powershell -ExecutionPolicy Bypass -File scripts\win-setup.ps1
      $env:PATH = "$env:LOCALAPPDATA\media-tools\bin;" + $env:PATH
      py -I scripts\scan.py SRC --out PLAN

.PARAMETER ToolsDir
  Folder the portable .exe files are copied to. Default: %LOCALAPPDATA%\media-tools\bin.

.PARAMETER DownloadDir
  Folder the downloaded zips are kept in (reused across runs; point the CI
  cache at it). Default: %TEMP%\media-tools-setup.

.PARAMETER Variant
  Essentials (default): ffmpeg-release-essentials.zip, unzips with built-in
  Expand-Archive, no extra software needed. Full: the Gyan full build (.7z,
  same one the Linux/macOS CI uses: libx264/libx265/full filters + libvmaf
  for the quality report) - needs 7-Zip on PATH.

.PARAMETER Hwaccel
  Also verify the --hwaccel path (issue #181): report which hardware video
  encoders the provisioned ffmpeg ships (nvenc/amf/qsv; vaapi and
  videotoolbox are never on Windows) and whether a matching GPU + driver is
  visible (nvidia-smi for NVIDIA; a video-controller check otherwise).
  Missing GPU/driver is GUIDANCE ONLY (links printed, exit code unchanged):
  --hwaccel is opt-in and apply.py always falls back to CPU.

.PARAMETER VerifyOnly
  Do not download or install anything: only check PATH + versions (like
  check_prereqs.sh on macOS/Linux) and exit 1 when something required is
  missing. With -Hwaccel this also only reports the GPU/driver state.
#>
[CmdletBinding()]
param(
    [string]$ToolsDir = (Join-Path $env:LOCALAPPDATA "media-tools\bin"),
    [string]$DownloadDir = (Join-Path ([System.IO.Path]::GetTempPath()) "media-tools-setup"),
    [ValidateSet("Essentials", "Full")][string]$Variant = "Essentials",
    [switch]$Hwaccel,
    [switch]$VerifyOnly
)

$ErrorActionPreference = "Stop"

# Pinned portable builds.
# exiftool: Brazilian mirror first, default redirector as fallback (same
# reasoning as the media-organize win-setup: a slow single mirror stalls the
# whole setup with no visible progress).
$ExiftoolUrls = @(
    "https://sinalbr.dl.sourceforge.net/project/exiftool/exiftool-13.68_64.zip",
    "https://downloads.sourceforge.net/project/exiftool/exiftool-13.68_64.zip"
)
# ffmpeg: Gyan's builds are versioned/immutable files; each is mirrored
# byte-identical on the GyanD/codexffmpeg GitHub release tag 9.0.2 (same
# SHA-256 pin) as the fallback when gyan.dev is down (#362: HTTP 503 for
# hours blocked Windows CI). The rolling ffmpeg-release-* URLs change
# upstream within hours, so a SHA-256 pin on them rots immediately (#240).
# Both variants ship the Windows hardware encoders (nvenc/amf/qsv); Full adds
# the filters the quality report wants (libvmaf) - see -Hwaccel.
$FfmpegEssentialsUrls = @(
    "https://www.gyan.dev/ffmpeg/builds/packages/ffmpeg-9.0.2-essentials_build.zip",
    "https://github.com/GyanD/codexffmpeg/releases/download/9.0.2/ffmpeg-9.0.2-essentials_build.zip"
)
$FfmpegFullUrls = @(
    "https://www.gyan.dev/ffmpeg/builds/packages/ffmpeg-9.0.2-full_build.7z",
    "https://github.com/GyanD/codexffmpeg/releases/download/9.0.2/ffmpeg-9.0.2-full_build.7z"
)

# Integrity pins (issue #240): exact size + SHA-256 per archive, manifest
# like models.json. win-setup.ps1 never extracts an archive whose bytes do
# not match tools.json - a partial download or a tampered/cached wrong file
# is deleted and refused (fail-closed), never unzipped.
$ToolsManifestPath = Join-Path $PSScriptRoot "tools.json"

# Driver links are GUIDANCE ONLY (never downloaded or installed by this script).
$HwaccelVendors = @(
    @{ Backend = "nvenc";         Encoder = "h264_nvenc";         Gpu = "NVIDIA"; Intel = $false; Url = "https://developer.nvidia.com/cuda-downloads" },
    @{ Backend = "amf";           Encoder = "h264_amf";           Gpu = "AMD";     Intel = $false; Url = "https://www.amd.com/en/support/download/drivers.html" },
    @{ Backend = "qsv";           Encoder = "h264_qsv";           Gpu = "Intel";  Intel = $true;  Url = "https://www.intel.com/content/www/us/en/support/detect.html" },
    @{ Backend = "vaapi";         Encoder = "h264_vaapi";         Gpu = "n/a on Windows (Linux only)"; Intel = $false; Url = "https://wiki.archlinux.org/title/Hardware_video_acceleration" },
    @{ Backend = "videotoolbox";   Encoder = "h264_videotoolbox"; Gpu = "n/a on Windows (macOS only)"; Intel = $false; Url = "https://developer.apple.com/documentation/videotoolbox" }
)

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

# --- 1. Python (python.org build: `py` launcher; Microsoft Store python also works) ---
# `python` first: in CI it is setup-python's pinned interpreter, while the `py`
# launcher picks whatever is newest on the machine.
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
        Say ("python ok: " + $ver).Trim()
    }
}

# --- 2. tzdata (zoneinfo --tz; Windows ships no tz database) ---
# Installed GLOBALLY (no --user): the skills run as `py -I scripts\...`, and
# isolated mode ignores user site-packages, so a --user tzdata would verify
# here yet stay invisible to scan.py (ModuleNotFoundError in the smoke step).
if (-not $fail) {
    $probe = "import zoneinfo; zoneinfo.ZoneInfo('America/Sao_Paulo')"
    $interps = @($Py)
    $pyCmd = Get-Command "py" -ErrorAction SilentlyContinue
    if ($pyCmd) {
        $pyExe = (Invoke-Native { & py -c "import sys; print(sys.executable)" } | Select-Object -First 1)
        if ($script:LASTNATIVE -eq 0 -and $pyExe) {
            $pyExe = ([string]$pyExe).Trim()
            if ($pyExe -and $pyExe -ine $Py) { $interps += $pyExe }
        }
    }
    foreach ($interp in $interps) {
        $null = Invoke-Native { & $interp -I -c $probe }
        $tzOk = ($script:LASTNATIVE -eq 0)
        if (-not $tzOk -and -not $VerifyOnly) {
            Say "installing tzdata for $interp (no --user: py -I ignores user site-packages)..."
            $null = Invoke-Native { & $interp -m pip install --disable-pip-version-check tzdata }
            $null = Invoke-Native { & $interp -I -c $probe }
            $tzOk = ($script:LASTNATIVE -eq 0)
        }
        if ($tzOk) { Say "tzdata ok ($interp): zoneinfo America/Sao_Paulo resolves" }
        else { Fail "tzdata missing for $interp (run without -VerifyOnly, or: $interp -m pip install tzdata)" }
    }
}

function Find-Curl {
    # curl.exe ships with Windows 10 1803+ (System32) and follows SourceForge
    # mirrors fine - the same tool the bash CI uses. 5.1's Invoke-WebRequest
    # gets an HTML interstitial there instead of the file.
    $c = Get-Command "curl.exe" -ErrorAction SilentlyContinue
    if ($c -and $c.Source) { return $c.Source }
    $sys = Join-Path $env:SystemRoot "System32\curl.exe"
    if (Test-Path $sys) { return $sys }
    return $null
}

function Test-CurlRetryAllErrors {
    # --retry-all-errors needs curl >= 7.71.0; the curl.exe bundled with
    # older Windows 10 (1803+) predates it and fails EVERY download when
    # given the unknown flag (issue #297). Probe once, cache, and fall back
    # to plain --retry on old curl.
    if ($null -ne $script:CurlRetryAll) { return $script:CurlRetryAll }
    $script:CurlRetryAll = $false
    try {
        $line = & $script:Curl --version 2>$null | Select-Object -First 1
        if ($line -match "curl (\d+)\.(\d+)") {
            $major = [int]$Matches[1]; $minor = [int]$Matches[2]
            if ($major -gt 7 -or ($major -eq 7 -and $minor -ge 71)) {
                $script:CurlRetryAll = $true
            }
        }
    } catch { }
    return $script:CurlRetryAll
}

function Invoke-CurlDownload {
    # One curl attempt with VISIBLE progress. No -s/--silent on purpose:
    # --progress-bar goes to stderr, which is let through so a stalled mirror
    # is obvious instead of a silent hang. $ErrorActionPreference drops to
    # Continue just for this call (5.1 + "Stop" would promote curl's stderr to
    # a terminating NativeCommandError); the exit code is the only verdict.
    # --retry-all-errors is version-gated (see Test-CurlRetryAllErrors): old
    # inbox curl.exe would fail every download on the unknown flag.
    param([string]$Url, [string]$DestFile)
    $prev = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try {
        if (Test-CurlRetryAllErrors) {
            & $script:Curl -L --fail --progress-bar `
                --retry 5 --retry-all-errors --retry-delay 5 `
                --retry-max-time 120 `
                --connect-timeout 30 --max-time 900 `
                -o $DestFile $Url
        } else {
            & $script:Curl -L --fail --progress-bar `
                --retry 5 --retry-delay 5 `
                --retry-max-time 120 `
                --connect-timeout 30 --max-time 900 `
                -o $DestFile $Url
        }
        $code = $LASTEXITCODE
    } finally { $ErrorActionPreference = $prev }
    return $code
}

# --- integrity helpers (BEGIN: tests/test_win_setup_integrity.py runs this
# block verbatim under pwsh when available, and mirrors its policy in Python
# otherwise - keep every function self-contained) ---
function Get-ToolPin([string]$Leaf) {
    # The SHA-256/size pins live in tools.json next to this script: one
    # source of truth for every download (manifest like models.json).
    if (-not $script:ToolPins) {
        $script:ToolPins = @{}
        $manifest = Get-Content -Raw $ToolsManifestPath | ConvertFrom-Json
        foreach ($tool in $manifest.tools) { $script:ToolPins[$tool.file] = $tool }
    }
    if ($script:ToolPins.ContainsKey($Leaf)) { return $script:ToolPins[$Leaf] }
    throw ("no integrity pin for " + $Leaf + " in " + $ToolsManifestPath)
}

function Test-FileIntegrity {
    # Fail-closed: exact size AND SHA-256 must match the manifest pin.
    # Returns $null when ok, else the reason (the caller deletes + refuses).
    param([string]$Path, [string]$Sha256, [long]$Size)
    $actual = (Get-Item $Path).Length
    if ($actual -ne $Size) { return ("size " + $actual + " != pinned " + $Size) }
    $hash = (Get-FileHash -Path $Path -Algorithm SHA256).Hash.ToLower()
    if ($hash -ne $Sha256.ToLower()) { return ("SHA-256 mismatch (got " + $hash + ")") }
    return $null
}
# --- integrity helpers (END) ---

function Get-Portable([string[]]$Urls, [string]$DestFile, [string]$Sha256, [long]$Size) {
    # Try each mirror in order; the first MANIFEST-VERIFIED file wins. A file
    # already on disk (CI cache / previous run) is reused only when its size
    # AND SHA-256 match the pin, so a partial download from a killed run (of
    # ANY size) is deleted and redownloaded, never unzipped (issue #240).
    # Nothing reaches Expand-Archive/7z without passing Test-FileIntegrity.
    # Called ONLY when -VerifyOnly is off: the user's explicit run is the
    # consent to download (drivers are never handled here - see -Hwaccel).
    $leaf = Split-Path $DestFile -Leaf
    if (Test-Path $DestFile) {
        $reason = Test-FileIntegrity -Path $DestFile -Sha256 $Sha256 -Size $Size
        if (-not $reason) { Say ("reusing verified " + $leaf); return }
        Say ("discarding " + $leaf + " (" + $reason + "), redownloading...")
        Remove-Item -Force $DestFile
    }
    $tried = @()
    foreach ($url in $Urls) {
        $tried += $url
        Say ("downloading " + $url + " ...")
        $code = Invoke-CurlDownload -Url $url -DestFile $DestFile
        if ($code -eq 0 -and (Test-Path $DestFile)) {
            $reason = Test-FileIntegrity -Path $DestFile -Sha256 $Sha256 -Size $Size
            if (-not $reason) { Say ("saved verified " + $leaf); return }
            Say ("checksum failed for " + $leaf + " (" + $reason + "), trying next...")
        } else {
            Say ("mirror failed (curl exit " + $code + "), trying next...")
        }
        if (Test-Path $DestFile) { Remove-Item -Force $DestFile }
    }
    throw ("download failed for " + $leaf + " (tried: " + ($tried -join ", ") + ")")
}

function Test-ExeOk {
    # Skip-if-present probe: the .exe exists AND runs (exit 0). For exiftool
    # this also proves exiftool_files/ sits beside it (-ver needs that dir).
    param([string]$ExePath, [string[]]$ToolArgs)
    if (-not (Test-Path $ExePath)) { return $false }
    $null = Invoke-Native { & $ExePath @ToolArgs }
    return ($script:LASTNATIVE -eq 0)
}

function Find-SevenZip {
    $z = Get-Command "7z" -ErrorAction SilentlyContinue
    if ($z -and $z.Source) { return $z.Source }
    $pf = Join-Path $env:ProgramFiles "7-Zip\7z.exe"
    if (Test-Path $pf) { return $pf }
    return $null
}

# --- 3. exiftool + ffmpeg/ffprobe (portable: unzip only; consent = running without -VerifyOnly) ---
$script:Curl = Find-Curl
if (-not $script:Curl) { Fail "curl.exe not found (ships with Windows 10 1803+ in System32)" }
$tmp = $DownloadDir
if (-not $VerifyOnly -and -not $fail) {
    New-Item -ItemType Directory -Force -Path $ToolsDir, $tmp | Out-Null

    $exiftoolExe = Join-Path $ToolsDir "exiftool.exe"
    if (Test-ExeOk $exiftoolExe @("-ver")) {
        Say "exiftool already installed and runs, skipping download"
    } else {
        $exiftoolPin = Get-ToolPin "exiftool.zip"
        Get-Portable $ExiftoolUrls (Join-Path $tmp "exiftool.zip") $exiftoolPin.sha256 $exiftoolPin.size
        $exDir = Join-Path $tmp "ex"
        if (Test-Path $exDir) { Remove-Item -Recurse -Force $exDir }
        Expand-Archive -Path (Join-Path $tmp "exiftool.zip") -DestinationPath $exDir -Force
        $exe = Get-ChildItem -Path $exDir -Recurse -Filter "exiftool(-k).exe" | Select-Object -First 1
        if (-not $exe) { Fail "exiftool(-k).exe not found in the zip"; }
        else {
            Copy-Item $exe.FullName $exiftoolExe -Force
            $support = Join-Path $exe.DirectoryName "exiftool_files"
            if (Test-Path $support) { Copy-Item $support (Join-Path $ToolsDir "exiftool_files") -Recurse -Force }
        }
    }

    $ffDir = Join-Path $tmp "ff"
    $ffmpegExe = Join-Path $ToolsDir "ffmpeg.exe"
    $ffprobeExe = Join-Path $ToolsDir "ffprobe.exe"
    $ffOk = ((Test-ExeOk $ffmpegExe @("-hide_banner", "-version")) -and (Test-ExeOk $ffprobeExe @("-hide_banner", "-version")))
    if ($ffOk) {
        Say "ffmpeg/ffprobe already installed and run, skipping download"
    } elseif ($Variant -eq "Full") {
        $seven = Find-SevenZip
        if (-not $seven) { Fail "7-Zip not found (needed for the Full .7z build; use -Variant Essentials or install 7-Zip)" }
        else {
            $ffmpegFullPin = Get-ToolPin "ffmpeg.7z"
            Get-Portable $FfmpegFullUrls (Join-Path $tmp "ffmpeg.7z") $ffmpegFullPin.sha256 $ffmpegFullPin.size
            if (Test-Path $ffDir) { Remove-Item -Recurse -Force $ffDir }
            $null = Invoke-Native { & $seven x -y ("-o" + $ffDir) (Join-Path $tmp "ffmpeg.7z") }
            if ($script:LASTNATIVE -ne 0) { Fail "7z extraction failed" }
            else {
                $bin = Get-ChildItem -Path $ffDir -Recurse -Filter "ffmpeg.exe" | Select-Object -First 1
                if (-not $bin) { Fail "unexpected ffmpeg layout under $ffDir" }
                else {
                    Copy-Item (Join-Path $bin.DirectoryName "ffmpeg.exe") $ToolsDir -Force
                    Copy-Item (Join-Path $bin.DirectoryName "ffprobe.exe") $ToolsDir -Force
                }
            }
        }
    } else {
        $ffmpegPin = Get-ToolPin "ffmpeg.zip"
        Get-Portable $FfmpegEssentialsUrls (Join-Path $tmp "ffmpeg.zip") $ffmpegPin.sha256 $ffmpegPin.size
        if (Test-Path $ffDir) { Remove-Item -Recurse -Force $ffDir }
        Expand-Archive -Path (Join-Path $tmp "ffmpeg.zip") -DestinationPath $ffDir -Force
        $bin = Get-ChildItem -Path $ffDir -Recurse -Filter "ffmpeg.exe" | Select-Object -First 1
        if ($bin) {
            Copy-Item (Join-Path $bin.DirectoryName "ffmpeg.exe") $ToolsDir -Force
            if (Test-Path (Join-Path $bin.DirectoryName "ffprobe.exe")) {
                Copy-Item (Join-Path $bin.DirectoryName "ffprobe.exe") $ToolsDir -Force
            }
        }
    }
    if (-not (Test-ExeOk $ffmpegExe @("-hide_banner", "-version"))) { Fail "ffmpeg.exe was not provisioned" }
    if (-not (Test-ExeOk $ffprobeExe @("-hide_banner", "-version"))) { Fail "ffprobe.exe was not provisioned" }
}

# --- 4. verify what runs (with $ToolsDir first, like the persisted PATH will be) ---
$env:PATH = "$ToolsDir;" + $env:PATH
foreach ($t in @("exiftool", "ffmpeg", "ffprobe")) {
    $c = Get-Command $t -ErrorAction SilentlyContinue
    if ($c) {
        if ($t -eq "exiftool") { $v = Invoke-Native { & $t -ver } }
        else { $v = (Invoke-Native { & $t -hide_banner -version } | Select-Object -First 1) }
        if ($script:LASTNATIVE -ne 0 -or -not $v) { Fail "$t does not run ($($c.Source))" }
        else { Say ("$t ok: " + $v) }
    } elseif ($t -eq "ffmpeg" -or $t -eq "exiftool") {
        Fail "$t not on PATH"
    } else {
        Say "ffprobe not on PATH (optional for this skill; scan needs it - see check_prereqs.sh)"
    }
}

# --- 5. -Hwaccel: report encoders + GPU/driver (GUIDANCE ONLY, never installs) ---
if ($Hwaccel -and -not $fail) {
    $ff = Get-Command "ffmpeg" -ErrorAction SilentlyContinue
    if (-not $ff) {
        Say "hwaccel: skipped (ffmpeg not on PATH)"
    } else {
        $encs = (Invoke-Native { & ffmpeg -hide_banner -encoders } | Out-String)
        $accels = (Invoke-Native { & ffmpeg -hide_banner -hwaccels } | Out-String)
        $nvsmi = Get-Command "nvidia-smi" -ErrorAction SilentlyContinue
        $nvGpu = $false
        if ($nvsmi) {
            $nvOut = (Invoke-Native { & nvidia-smi -L } | Out-String)
            $nvGpu = ($script:LASTNATIVE -eq 0 -and $nvOut -match "GPU")
        }
        foreach ($row in $HwaccelVendors) {
            $haveEnc = $encs -match [regex]::Escape($row.Encoder)
            if ($row.Backend -in @("vaapi", "videotoolbox")) {
                Say ("hwaccel " + $row.Backend + ": " + $row.Gpu + " (" + $row.Url + ")")
                continue
            }
            if (-not $haveEnc) {
                Say ("hwaccel " + $row.Backend + ": encoder " + $row.Encoder + " NOT in this ffmpeg build - " +
                     "use -Variant Full (Gyan full) or a distro ffmpeg with " + $row.Backend)
                continue
            }
            if ($row.Backend -eq "nvenc") {
                if ($nvGpu) { Say "hwaccel nvenc: encoder present AND NVIDIA GPU visible (nvidia-smi) - --hwaccel nvenc should work" }
                else { Say ("hwaccel nvenc: encoder present but no NVIDIA GPU/driver visible - install the driver or stay on CPU (" + $row.Url + ")") }
            } else {
                Say ("hwaccel " + $row.Backend + ": encoder " + $row.Encoder + " present - needs a " + $row.Gpu +
                     " GPU + driver (" + $row.Url + "); without it apply.py falls back to CPU automatically")
            }
        }
    }
}

if ($fail) { Say "setup FAILED"; exit 1 }
Say "setup ok. Tools live in: $ToolsDir"
if (-not $VerifyOnly) {
    Say 'make them permanent for this session: $env:PATH = "' + $ToolsDir + ';" + $env:PATH'
    Say "to keep them after reboot, prepend $ToolsDir to the user PATH once (Settings > environment variables)."
}
exit 0
