#!/usr/bin/env bash
# Prerequisite doctor for this skill (macOS + Linux + native Windows under Git Bash; WSL also works).
# Reads requirements.tsv next to this script. Never installs unless --install
# is given AND confirmed (or --yes after the user agreed).
#
# Usage:
#   bash check_prereqs.sh                 # human table
#   bash check_prereqs.sh --json          # machine-readable (for agents)
#   bash check_prereqs.sh --print-install # the plan: manual steps, prerequisite steps, install command
#   bash check_prereqs.sh --install [--yes] [--all]   # run the plan (asks first; --all = optional too)
# Exit codes: 0 all required ok, 1 something required is missing,
#             2 usage error or missing/unreadable requirements.tsv.
# Testing: DOCTOR_PM=apt|dnf|pacman|zypper|apk|brew|brew-missing|winget|none simulates a package
#          manager; DOCTOR_DRYRUN=1 makes --install print the plan and run NOTHING.
#          DOCTOR_UNAME=MINGW64_NT-... simulates Git Bash on Windows (venv paths use Scripts/).
#          DOCTOR_PERL_DIRS="/fake/vendor_perl /fake/site_perl" replaces the Linux perl dirs
#          appended to PATH (test hook: simulate Arch without root).
#          DOCTOR_DISTRO="rocky rhel centos fedora" simulates /etc/os-release
#          (ID + ID_LIKE); DOCTOR_HAS_FUSION=1/0 pretends the RPM Fusion release
#          package is installed/absent; DOCTOR_PACMAN_JACK2 / DOCTOR_PACMAN_PIPEWIRE
#          =1/0 pretend that jack provider is installed/absent (unset = ask pacman).
# Check column of requirements.tsv: a shell snippet that must START with `command -v <bin>`
# (or call a capability probe defined here). Exit 0 = ok, 77 = unknown (could not test), else missing.
#          DOCTOR_PYVER=3.15 simulates the default python3 version for the onnxruntime row (and makes its
#          probe report "not installed"); DOCTOR_PY_CANDIDATES="/path/py1 /path/py2" replaces the search for other interpreters.
# onnxruntime row (media-sensitive): MEDIA_SENSITIVE_PYTHON=<interpreter> selects the interpreter that has
#          numpy+onnxruntime; otherwise python3, then the skill venv in the user cache, are probed.
# Never run by --install: the Homebrew installer and the Packman setup (printed for the user only).
# Fedora: --install first enables RPM Fusion (shown in the plan), then installs the full ffmpeg.
# RHEL clones (Rocky/Alma/CentOS Stream/...): same, but the EL RPM Fusion URL picked
# via $distro below - the Fedora URL 404s there and `rpm -E %fedora` is empty.
# Amazon Linux is refused outright: its ID_LIKE mimics centos/rhel/fedora but
# `rpm -E %rhel` is empty there, so neither the Fedora nor the EL release URL
# works (same class as #241) - prescribing either one 404s.

set -u
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
export DOCTOR_SCRIPTS_DIR="$HERE"  # probes may import the skill helper (e.g. preload_gpu_dlls)
REQ="$HERE/requirements.tsv"
mode="table"; yes=0; all=0
for a in "$@"; do
  case "$a" in
    --json) mode="json" ;; --print-install) mode="print" ;; --install) mode="install" ;;
    --yes) yes=1 ;; --all) all=1 ;;
    -h|--help) awk 'NR>1 && /^#/ {print; next} NR>1 {exit}' "$0"; exit 0 ;;
    *) echo "unknown option: $a (see Usage at the top of $0)" >&2; exit 2 ;;
  esac
done
# Fail closed: without a readable requirements.tsv the check loop would read
# zero rows and report "required tools ok" (exit 0) for a partial copy.
if [ ! -f "$REQ" ] || [ ! -r "$REQ" ]; then
  echo "ERROR: requirements file missing or unreadable: $REQ" >&2
  exit 2
fi

my_uname() {  # uname -s, honouring the DOCTOR_UNAME test hook (MINGW* = Git Bash on Windows)
  if [ -n "${DOCTOR_UNAME:-}" ]; then echo "$DOCTOR_UNAME"; else uname -s 2>/dev/null || echo unknown; fi
}
os="$(my_uname)"
# Arch installs perl tools (exiftool) in /usr/bin/vendor_perl, which only login shells (/etc/profile.d)
# add to PATH; non-login shells (containers, CI, agents) would report exiftool missing right after install.
# These paths are Linux-only: guard with $os so a MINGW*/Darwin run (or a DOCTOR_UNAME test) never
# picks up the host's perl tools, which shadowed the synthetic winpath stub on archlinux (#584).
# DOCTOR_PERL_DIRS overrides the list (test hook: simulate the Arch dirs without root).
if [ "$os" = "Linux" ]; then
  for d in ${DOCTOR_PERL_DIRS:-/usr/bin/vendor_perl /usr/bin/site_perl /usr/bin/core_perl}; do
    [ -d "$d" ] && case ":$PATH:" in *":$d:"*) ;; *) PATH="$PATH:$d" ;; esac
  done
fi
export PATH
# Native Windows (Git Bash/MSYS/Cygwin): winget writes the new PATH to the
# User/Machine registry value, never to the running shell, and WinGet\Links
# carries no ffmpeg/exiftool alias (#570) - right after `winget install` the
# doctor reported both missing. Append the known winget/portable install dirs
# and the registry PATH (User + Machine), converted with cygpath -u when
# available, and export PATH so capability probes and child shells see it.
win_path_added=""
win_to_posix() {  # Windows path -> MSYS path; identity off Windows/without cygpath
  local p="$1"
  if command -v cygpath >/dev/null 2>&1; then
    cygpath -u "$p" 2>/dev/null || printf '%s' "$p"
    return 0
  fi
  case "$p" in
    [A-Za-z]:\\*|[A-Za-z]:/*)  # C:\x or C:/x -> /c/x (colon breaks PATH otherwise)
      local drive="${p%%:*}" rest="${p#*:}"
      rest="${rest//\\//}"
      case "$rest" in /*) ;; *) rest="/$rest" ;; esac
      printf '/%s%s' "$(printf '%s' "$drive" | tr 'A-Z' 'a-z')" "$rest"
      ;;
    *) printf '%s' "$p" ;;
  esac
}
win_add_dir() {  # append $1 to PATH when it is an existing dir not already there
  local d="${1%/}"
  [ -n "$d" ] && [ -d "$d" ] || return 0
  case ":$PATH:" in *":$d:"*|*":$d/:"*) return 0 ;; esac
  PATH="$PATH:$d"
  win_path_added="${win_path_added:+$win_path_added:}$d"
}
case "$os" in
  MINGW*|MSYS*|CYGWIN*)
    if [ -n "${LOCALAPPDATA:-}" ]; then
      lad="$(win_to_posix "$LOCALAPPDATA")"
      win_add_dir "$lad/Microsoft/WinGet/Links"
      # Gyan.FFmpeg_* package: use the newest ffmpeg-*-full_build/bin match
      newest=""
      for d in "$lad"/Microsoft/WinGet/Packages/Gyan.FFmpeg_*/ffmpeg-*-full_build/bin \
               "$lad"/Microsoft/WinGet/Packages/Gyan.FFmpeg_*/ffmpeg-*/bin; do
        [ -d "$d" ] || continue
        if [ -z "$newest" ] || [ "$d" -nt "$newest" ]; then newest="$d"; fi
      done
      win_add_dir "$newest"
      win_add_dir "$lad/Programs/ExifTool"
    fi
    win_add_dir "/c/Program Files/ExifTool"
    # Merge the User + Machine Path from the registry once (winget and
    # portable installers write there; the current shell never sees it).
    if ps="$(command -v powershell.exe 2>/dev/null || command -v powershell 2>/dev/null)"; then
      reg_path="$("$ps" -NoProfile -NonInteractive -Command "[Environment]::GetEnvironmentVariable('Path','User'); [Environment]::GetEnvironmentVariable('Path','Machine')" 2>/dev/null | tr -d '\r')"
      had_noglob=0; case $- in *f*) had_noglob=1 ;; esac
      set -f  # registry PATH entries are literal paths, never globs
      old_ifs="$IFS"; IFS=$';\n'
      for d in $reg_path; do
        d="${d%\"}"; d="${d#\"}"
        win_add_dir "$(win_to_posix "$d")"
      done
      IFS="$old_ifs"
      [ "$had_noglob" -eq 0 ] && set +f
    fi
    ;;
esac
export PATH
distro=""
if [ -n "${DOCTOR_DISTRO:-}" ]; then
  distro="$DOCTOR_DISTRO"  # test hook: simulate /etc/os-release (ID + ID_LIKE)
elif [ -r /etc/os-release ]; then
  distro="$(. /etc/os-release; echo "${ID:-} ${ID_LIKE:-}")"
fi
detect_pm() {
  if [ -n "${DOCTOR_PM:-}" ]; then echo "$DOCTOR_PM"; return; fi
  if [ "$os" = "Darwin" ]; then command -v brew >/dev/null 2>&1 && echo brew || echo brew-missing; return; fi
  for p in apt-get:apt dnf:dnf pacman:pacman zypper:zypper apk:apk winget:winget; do
    command -v "${p%%:*}" >/dev/null 2>&1 && { echo "${p##*:}"; return; }
  done
  echo none
}
venv_bindir() {  # where a venv keeps its executables: Scripts on Windows, bin elsewhere
  # (self-contained: capability probes run in child shells that only inherit exported functions)
  local u="${DOCTOR_UNAME:-$(uname -s 2>/dev/null || echo unknown)}"
  case "$u" in MINGW*|MSYS*|CYGWIN*) echo Scripts ;; *) echo bin ;; esac
}
export -f venv_bindir
pm="$(detect_pm)"
SUDO=""
if [ "$(id -u 2>/dev/null || echo 0)" != "0" ] && [ "$pm" != "brew" ] && [ "$pm" != "brew-missing" ] && [ "$pm" != "winget" ]; then
  command -v sudo >/dev/null 2>&1 && SUDO="sudo "
fi

col() {  # column index by package manager (requirements.tsv layout)
  case "$1" in brew|brew-missing) echo 5 ;; apt) echo 6 ;; dnf) echo 7 ;; pacman) echo 8 ;; zypper) echo 9 ;;
    apk) echo 10 ;; winget) echo 11 ;; *) echo 0 ;; esac
}

# ---- capability probes (exported so requirements.tsv checks can call them) ----
# heic-decode: generate a tiny HEVC still with the heic brand in a private temp dir, then decode it.
# Exit 0 = decodes, 1 = cannot decode, 77 = cannot generate a sample (encoder missing) -> unknown.
# Limit: this proves the HEVC decoder and brand sniffing; a real camera HEIC (tiled grid) also depends
# on the ffmpeg version, so the HEIC steps of the skills still verify each file.
probe_heic() {
  command -v ffmpeg >/dev/null 2>&1 || return 1
  ffmpeg -hide_banner -encoders 2>/dev/null | grep -q libx265 || return 77
  local d rc=77
  d="$(mktemp -d "${TMPDIR:-/tmp}/doctor-heic.XXXXXX" 2>/dev/null)" || return 77
  if ffmpeg -nostdin -v error -y -f lavfi -i color=c=gray:s=64x64 -frames:v 1 -pix_fmt yuv420p \
       -c:v libx265 -x265-params log-level=error -f mp4 -brand heic "$d/probe.heic" >/dev/null 2>&1 \
     && [ -s "$d/probe.heic" ]; then
    if ffmpeg -nostdin -v error -i "$d/probe.heic" -frames:v 1 -f null - >/dev/null 2>&1; then
      echo "decodes a generated HEVC/heic sample"; rc=0
    else rc=1; fi
  fi
  rm -rf "$d"
  return $rc
}
export -f probe_heic

# ---- ffmpeg capability for media-sensitive (export_review_frame needs force_divisible_by) ----
# Capability test, not a version gate: git/snapshot builds identify themselves by
# date or "N-xxxxx" and are accepted as long as the scale filter exposes
# force_divisible_by. The N.N reading below is only the human message.
probe_ffmpeg_min() {
  command -v ffmpeg >/dev/null 2>&1 || return 1
  local v note
  v="$(ffmpeg -version 2>/dev/null | head -n1)" || v=""
  case "$v" in
    "ffmpeg version "*)
      v="${v#ffmpeg version }"
      case "$v" in
        [0-9]*.[0-9]*) note="ffmpeg ${v%% *}" ;;
        *) note="ffmpeg build ${v%% *}" ;;
      esac ;;
    *) note="ffmpeg build" ;;
  esac
  if ffmpeg -hide_banner -h filter=scale 2>/dev/null | grep -q force_divisible_by; then
    return 0
  fi
  echo "$note lacks the scale filter option force_divisible_by (needs ffmpeg >= 4.3)" >&2
  return 1
}
export -f probe_ffmpeg_min

# ---- ffmpeg find_rect capability for media-dedup social-stamp wordmark search (GPL builds only) ----
# Probe the filter, not the version string: git/snapshot builds lack a plain
# version and non-GPL builds omit find_rect; strip CR from Windows ffmpeg output.
probe_find_rect() {
  command -v ffmpeg >/dev/null 2>&1 || return 1
  ffmpeg -hide_banner -filters 2>/dev/null | tr -d '\r' | \
    grep -q '[[:space:]]find_rect[[:space:]]' || return 1
  echo "find_rect filter available"
}
export -f probe_find_rect

# ---- onnxruntime / numpy for media-sensitive (a pip package: must live in the skill's own venv) ----
# Wheel range of onnxruntime, hardcoded so the doctor needs no network. Checked 2026-12-09 against
# https://pypi.org/pypi/onnxruntime/json : release 1.32.0 declares Python 3.11-3.14 (requires_python >=3.11);
# older releases cover 3.9 (last: 1.19.2) and 3.10 (last: 1.23.2). Python 3.15 and newer: no wheel.
# Update ONNX_PY_MAX_MINOR and the pins when PyPI adds a Python version.
ONNX_PY_MIN_MINOR=9
ONNX_PY_MAX_MINOR=14
onnx_pin_for_minor() {  # python minor version -> onnxruntime pin ("" = no wheel)
  case "$1" in 9) echo 1.19.2 ;; 10) echo 1.23.2 ;; 11|12|13|14) echo 1.32.0 ;; *) echo "" ;; esac
}
onnx_cache_dir() {
  if [ -n "${XDG_CACHE_HOME:-}" ]; then echo "$XDG_CACHE_HOME/media-sensitive"
  elif [ "$(uname -s 2>/dev/null)" = "Darwin" ]; then echo "$HOME/Library/Caches/media-sensitive"
  else echo "$HOME/.cache/media-sensitive"; fi
}
py_minor() {  # "3.15" -> 15 ; interpreter path -> its minor ("" when not Python 3)
  local v="$1"
  case "$v" in 3.*) ;; *) v="$("$1" -c 'import sys; print("%d.%d" % sys.version_info[:2])' 2>/dev/null </dev/null)" ;; esac
  case "$v" in 3.[0-9]|3.[0-9][0-9]) echo "${v#3.}" ;; *) echo "" ;; esac
}
# Exit 0 = numpy+onnxruntime importable by MEDIA_SENSITIVE_PYTHON, else python3, else the cache venv.
probe_onnxruntime() {
  local py out
  [ -n "${DOCTOR_PYVER:-}" ] && return 1
  if [ -n "${MEDIA_SENSITIVE_PYTHON:-}" ]; then
    py="$(command -v "$MEDIA_SENSITIVE_PYTHON" 2>/dev/null)" || return 1
  else
    if command -v python3 >/dev/null 2>&1 && out="$(python3 -c 'import onnxruntime, numpy; print(onnxruntime.__version__)' 2>/dev/null </dev/null)"; then
      echo "$out"; return 0
    fi
    py="$(onnx_cache_dir)/venv/$(venv_bindir)/python"
    [ -x "$py" ] || return 1
  fi
  out="$("$py" -c 'import onnxruntime, numpy; print(onnxruntime.__version__)' 2>/dev/null </dev/null)" || return 1
  echo "$out (via $py)"
}
export -f onnx_cache_dir probe_onnxruntime

# ---- GPU execution providers (S-GPU #182: opt-in via scan.py --gpu-provider; never required) ----
# Each probe exits 0 (printing the EP detail) when the interpreter that owns
# onnxruntime - the same selection as probe_onnxruntime - exposes that
# ExecutionProvider, else 1. No new dependency: CUDA needs the onnxruntime-gpu
# pip wheel (same per-Python pin as onnxruntime) + the NVIDIA driver/CUDA
# runtime; DirectML needs the onnxruntime-directml wheel (Windows only);
# CoreML ships in the onnxruntime macOS wheel (no extra package).
ort_python() {  # the interpreter whose onnxruntime the scan would use ("" when none)
  [ -n "${DOCTOR_PYVER:-}" ] && return 1  # simulated runs stay deterministic
  if [ -n "${MEDIA_SENSITIVE_PYTHON:-}" ]; then
    command -v "$MEDIA_SENSITIVE_PYTHON" 2>/dev/null || return 1
  else
    if command -v python3 >/dev/null 2>&1 && python3 -c 'import onnxruntime' 2>/dev/null </dev/null; then
      command -v python3 || return 1
    else
      py="$(onnx_cache_dir)/venv/$(venv_bindir)/python"
      [ -x "$py" ] || return 1
      echo "$py"
    fi
  fi
}
probe_gpu_ep() {  # $1 = ExecutionProvider name; prints it + onnxruntime version when present
  local want="$1" py out res rc
  py="$(ort_python)" || return 1
  out="$("$py" -c 'import onnxruntime; print(onnxruntime.__version__ + " [" + ",".join(onnxruntime.get_available_providers()) + "]")' 2>/dev/null </dev/null)" || return 1
  case "$out" in *"$want"*) ;; *) return 1 ;; esac
  # SENS-CUDA-DLL (#600): listing the provider is not proof that inference
  # runs (a missing cudnn64_9.dll only fails when the session runs). Run a
  # tiny Identity model on the requested EP and report the real error + fix.
  res="$("$py" -c 'import base64, os, sys, tempfile
want = sys.argv[1]
try:
    import numpy as np
    import onnxruntime as ort
except Exception as exc:
    print("%s tiny inference failed: cannot import numpy/onnxruntime (%s)" % (want, exc))
    sys.exit(1)
sd = os.environ.get("DOCTOR_SCRIPTS_DIR") or ""
if sd:
    try:
        sys.path.insert(0, sd)
        import classify
        classify.preload_gpu_dlls(ort)
    except Exception:
        pass
b64 = "CAcSBHRpbnk6QwoUCgF4EgF5GgJpZCIISWRlbnRpdHkSAWdaEwoBeBIOCgwIARIICgIIAQoCCANiEwoBeRIOCgwIARIICgIIAQoCCANCBAoAEA0="
p = None
try:
    fd, p = tempfile.mkstemp(suffix=".onnx")
    os.write(fd, base64.b64decode(b64))
    os.close(fd)
    so = ort.SessionOptions()
    so.log_severity_level = 3
    sess = ort.InferenceSession(p, so, providers=[want])
    got = list(sess.get_providers())
    if want not in got:
        raise RuntimeError("session fell back to %s" % (got,))
    out = sess.run(None, {sess.get_inputs()[0].name: np.ones((1, 3), dtype=np.float32)})[0]
    if tuple(getattr(out, "shape", ())) != (1, 3):
        raise RuntimeError("unexpected output shape %r" % (getattr(out, "shape", None),))
except Exception as exc:
    print("%s tiny inference failed: %s. Fix: install the CUDA runtime (win-setup.ps1 -Gpu CUDA: nvidia-cublas + nvidia-cudnn-cu13) or put site-packages/nvidia/*/bin on PATH; scan.py preloads them automatically on Windows." % (want, exc))
    sys.exit(1)
finally:
    if p and os.path.exists(p):
        os.unlink(p)
print("%s tiny inference ok (onnxruntime %s)" % (want, ort.__version__))' "$want" 2>/dev/null </dev/null)"; rc=$?
  if [ $rc -eq 0 ]; then
    echo "$want (onnxruntime $out; ${res:-tiny inference ok})"
    return 0
  fi
  if [ -n "$res" ]; then echo "$res"; else echo "$want tiny inference failed (unknown error); Fix: install the CUDA runtime (win-setup.ps1 -Gpu CUDA) or put site-packages/nvidia/*/bin on PATH"; fi
  return 1
}
probe_gpu_cuda() { probe_gpu_ep CUDAExecutionProvider; }
probe_gpu_directml() { probe_gpu_ep DmlExecutionProvider; }
probe_gpu_coreml() { probe_gpu_ep CoreMLExecutionProvider; }
export -f ort_python probe_gpu_ep probe_gpu_cuda probe_gpu_directml probe_gpu_coreml
gpu_note() {  # one summary line: which GPU backends the scan interpreter can actually use
  case "$HERE" in */media-sensitive/scripts) ;; *) return 0 ;; esac  # shared doctor: GPU is a sensitive-only step
  local py out
  py="$(ort_python 2>/dev/null)" || return 0
  out="$("$py" -c 'import onnxruntime; print(",".join(onnxruntime.get_available_providers()))' 2>/dev/null </dev/null)" || return 0
  notes+=("gpu providers visible to the scan interpreter: $out (opt-in via scan.py --gpu-provider cpu|auto|cuda|dml|coreml; a missing GPU backend warns and falls back to CPU; hash-pinned models: int8 on CPU, fp32 on GPU)")
}

# ---- ffmpeg decode acceleration (S-PERF #215: opt-in via scan.py --hwaccel; never required) ----
# Each probe exits 0 (printing the ffmpeg detail) when `ffmpeg -hwaccels`
# lists that decode method, else 1. No driver is touched: cuda needs the
# NVIDIA driver at scan time (else the scan warns and retries on CPU);
# d3d11va needs a Windows DirectX 11 GPU; videotoolbox ships with macOS.
probe_hw_method() {  # $1 = ffmpeg hwaccel method; prints it when listed
  local want="$1" methods
  command -v ffmpeg >/dev/null 2>&1 || return 1
  methods="$(ffmpeg -hide_banner -hwaccels 2>/dev/null | tr -d '\r')" || return 1
  printf '%s\n' "$methods" | grep -qiE "^[[:space:]]*$want[[:space:]]*$" || return 1
  echo "$want (ffmpeg -hwaccels)"
}
probe_hw_cuda() { probe_hw_method cuda; }
probe_hw_d3d11va() { probe_hw_method d3d11va; }
probe_hw_videotoolbox() { probe_hw_method videotoolbox; }
export -f probe_hw_method probe_hw_cuda probe_hw_d3d11va probe_hw_videotoolbox
hw_note() {  # one summary line: which decode methods this ffmpeg reports
  case "$HERE" in */media-sensitive/scripts) ;; *) return 0 ;; esac  # shared doctor: hw is a sensitive-only step
  local methods
  command -v ffmpeg >/dev/null 2>&1 || return 0
  # strip CR: Windows ffmpeg prints CRLF, and the raw \r leaked into the JSON note (#417).
  methods="$(ffmpeg -hide_banner -hwaccels 2>/dev/null | tr -d '\r' | tail -n +2 | tr '\n' ' ')" || return 0
  methods="$(printf '%s' "$methods" | sed 's/^[[:space:]]*//; s/[[:space:]]*$//; s/[[:space:]][[:space:]]*/ /g')"
  [ -n "$methods" ] && notes+=("hw decode methods visible to ffmpeg: $methods (opt-in via scan.py --hwaccel off|auto|cuda|d3d11va|videotoolbox; CPU default; a failing backend warns and retries on CPU)")
}

# ---- pure-bash JSON helpers (no python3 needed) ----
jstr() {  # JSON string from $1; non-ASCII/control bytes are dropped so output is always valid
  local s
  s="$(printf '%s' "$1" | LC_ALL=C tr -cd '\11\12\15\40-\176')"
  s=${s//\\/\\\\}; s=${s//\"/\\\"}; s=${s//$'\t'/\\t}; s=${s//$'\n'/\\n}; s=${s//$'\r'/\\r}
  printf '"%s"' "$s"
}
jlist() {  # JSON list from newline-separated $1 (empty -> [])
  local line first=1
  printf '['
  while IFS= read -r line; do
    [ -z "$line" ] && continue
    [ $first -eq 0 ] && printf ','
    first=0; jstr "$line"
  done <<EOF
$1
EOF
  printf ']'
}

r_name=(); r_level=(); r_status=(); r_purpose=(); r_ver=(); r_url=()
missing_req=(); missing_opt=(); pkgs_req=(); pkgs_opt=(); notes=(); failed_req=0
manual_tools_req=""  # required missing tools with no package for the detected manager (#417)
c="$(col "$pm")"
while IFS= read -r line || [ -n "$line" ]; do
  line=${line%$'\r'}  # CRLF requirements.tsv (Windows checkout): drop the trailing CR
  IFS=$'\t' read -r name level check purpose brew apt dnf pacman zypper apk winget url note <<< "$line"
  case "$name" in ''|\#*) continue ;; esac
  out="$(bash -c "$check" 2>/dev/null </dev/null)"; rc=$?
  ver=""
  if [ $rc -eq 0 ]; then
    status="ok"; ver="$(printf '%s\n' "$out" | head -n1 | cut -c1-60)"
  elif [ $rc -eq 77 ]; then
    status="unknown"
    notes+=("$name: could not be tested on this machine (no way to generate a sample); treat as unverified")
  else
    status="missing"
    pkg=""
    if [ "$c" != 0 ]; then pkg="$(printf '%s\t%s\t%s\t%s\t%s\t%s\t%s' "$brew" "$apt" "$dnf" "$pacman" "$zypper" "$apk" "$winget" | cut -f$((c - 4)))"; fi
    if [ "$level" = "required" ]; then
      failed_req=1; missing_req+=("$name")
      if [ -n "$pkg" ] && [ "$pkg" != "-" ]; then
        pkgs_req+=("$pkg")
      else
        # No package for the detected manager (e.g. tzdata on winget): the
        # note/url is the only install path, so it MUST become a manual step.
        step_note="$note"; [ "$step_note" = "-" ] && step_note=""
        step_url="$url"; [ "$step_url" = "-" ] && step_url=""
        if [ -n "$step_note" ] && [ -n "$step_url" ]; then
          step="# $name: $step_note ($step_url)"
        elif [ -n "$step_note" ]; then
          step="# $name: $step_note"
        elif [ -n "$step_url" ]; then
          step="# $name: no $pm package; install it manually: $step_url"
        else
          step="# $name: no $pm package; install it manually"
        fi
        manual_tools_req="${manual_tools_req:+$manual_tools_req$'\n'}$step"
      fi
    else
      missing_opt+=("$name")
      [ -n "$pkg" ] && [ "$pkg" != "-" ] && pkgs_opt+=("$pkg")
    fi
    [ -n "$note" ] && [ "$note" != "-" ] && notes+=("$name: $note")
    # Probe-provided failure detail (e.g. the GPU tiny inference error + fix);
    # success output is already in `ver`, so only failures reach this branch.
    if [ -n "$out" ]; then
      notes+=("$name: $(printf '%s\n' "$out" | head -n1 | cut -c1-500)")
    fi
  fi
  r_name+=("$name"); r_level+=("$level"); r_status+=("$status"); r_purpose+=("$purpose"); r_ver+=("$ver"); r_url+=("$url")
done < "$REQ"

# When the onnxruntime row is missing: explain the interpreter situation and build the venv recipe.
onnx_venv_cmd=""
onnx_hint() {
  local venv defmin="" defpy="" m p cand pin best="" bestmin=-1 others="" seen=" "
  venv="$(onnx_cache_dir)/venv"
  if [ -n "${DOCTOR_PYVER:-}" ]; then defmin="$(py_minor "$DOCTOR_PYVER")"; defpy="python3"
  elif command -v python3 >/dev/null 2>&1; then defmin="$(py_minor python3)"; defpy="python3"; fi
  if [ -n "$defpy" ] && [ -n "$defmin" ] && [ "$defmin" -ge $ONNX_PY_MIN_MINOR ] && [ "$defmin" -le $ONNX_PY_MAX_MINOR ]; then
    best="$defpy"; bestmin="$defmin"
    notes+=("onnxruntime: python3 (3.$defmin) has a wheel but numpy/onnxruntime are not installed in it; keep them out of system Python and use the skill venv")
  else
    if [ -z "$defpy" ]; then notes+=("onnxruntime: python3 not found")
    else notes+=("onnxruntime: python3 is 3.$defmin, which has no onnxruntime wheel (supported: 3.$ONNX_PY_MIN_MINOR-3.$ONNX_PY_MAX_MINOR); the scan needs another interpreter")
    fi
    if [ -n "${DOCTOR_PY_CANDIDATES:-}" ]; then cand="$DOCTOR_PY_CANDIDATES"
    else
      cand=""
      for m in 14 13 12 11 10 9; do
        for p in "$(command -v python3.$m 2>/dev/null)" "/opt/homebrew/opt/python@3.$m/bin/python3.$m" "/usr/local/opt/python@3.$m/bin/python3.$m"; do
          [ -n "$p" ] && cand="$cand $p"
        done
      done
      cand="$cand /usr/bin/python3"
    fi
    for p in $cand; do
      [ -x "$p" ] || continue
      m="$(py_minor "$p")"
      [ -n "$m" ] && [ "$m" -ge $ONNX_PY_MIN_MINOR ] && [ "$m" -le $ONNX_PY_MAX_MINOR ] || continue
      case "$seen" in *" $m "*) continue ;; esac   # one interpreter per minor version
      seen="$seen$m "
      others="${others:+$others, }3.$m=$p"
      if [ "$m" -gt "$bestmin" ]; then best="$p"; bestmin="$m"; fi
    done
    if [ -n "$others" ]; then notes+=("onnxruntime: compatible interpreters found: $others")
    else notes+=("onnxruntime: no compatible interpreter (3.$ONNX_PY_MIN_MINOR-3.$ONNX_PY_MAX_MINOR) found; install one first (macOS: brew install python@3.13; Debian/Ubuntu: apt install python3.12-venv; Fedora: dnf install python3.12) and re-run")
    fi
  fi
  if [ -n "$best" ]; then
    pin="$(onnx_pin_for_minor "$bestmin")"
    printf -v onnx_venv_cmd '%q -m venv %q && %q/'"$(venv_bindir)"'/pip install numpy onnxruntime==%s' "$best" "$venv" "$venv" "$pin"
    notes+=("onnxruntime: venv recipe (the skill's own environment, not system Python): $onnx_venv_cmd ; then run the scan with MEDIA_SENSITIVE_PYTHON=$venv/$(venv_bindir)/python (scan.py also finds this venv by itself)")
  fi
}
for i in "${!r_name[@]}"; do
  [ "${r_name[$i]}" = onnxruntime ] && [ "${r_status[$i]}" = missing ] && onnx_hint
done
gpu_note  # S-GPU: one line naming the EPs the scan interpreter can use (or nothing when onnxruntime is absent)
hw_note  # S-PERF: one line naming the ffmpeg decode methods (or nothing when ffmpeg is absent)
# #570: surface the exact export line so the agent/user can give the same PATH
# to the rest of the session (stage subprocesses inherit only an exported PATH).
if [ -n "$win_path_added" ]; then
  win_export_q="$(printf '%q' "$win_path_added")"
  notes+=("windows PATH: added $win_path_added (Git Bash does not see the PATH written by winget/registry in the running shell); apply to this terminal and its subprocesses with: export PATH=\$PATH:$win_export_q")
fi

# ---- distro-dependent package state (test hooks keep the suite deterministic) ----
# has_rpmfusion: DOCTOR_HAS_FUSION=1/0 pretends the RPM Fusion release package is
# installed/absent; unset asks rpm. pac_has: DOCTOR_PACMAN_JACK2 / DOCTOR_PACMAN_PIPEWIRE
# =1/0 pretend that jack provider is installed/absent; unset asks `pacman -Q`.
has_rpmfusion() {
  case "${DOCTOR_HAS_FUSION:-}" in 1) return 0 ;; 0) return 1 ;; esac
  rpm -q rpmfusion-free-release >/dev/null 2>&1
}
pac_has() {  # $1 = jack provider package name
  local v
  case "$1" in
    jack2) v="${DOCTOR_PACMAN_JACK2:-}" ;;
    pipewire-jack) v="${DOCTOR_PACMAN_PIPEWIRE:-}" ;;
    *) v="" ;;
  esac
  case "$v" in 1) return 0 ;; 0) return 1 ;; esac
  pacman -Q "$1" >/dev/null 2>&1
}

uniq_words() { printf '%s\n' "$@" | tr ' ' '\n' | awk 'NF && !seen[$0]++' | tr '\n' ' ' | sed 's/ *$//'; }

# compute_plan PREFIX PKG...  -> sets PREFIX_cmd, PREFIX_pre (steps --install runs, one per line),
# PREFIX_manual (steps only the user may run, one per line), PREFIX_block (reason --install refuses).
compute_plan() {
  local pfx="$1"; shift
  local pkgs cmd="" pre="" manual="" block="" p
  pkgs="$(uniq_words "$@")"
  if [ -n "$pkgs" ]; then
    case "$pm" in
      brew|brew-missing) cmd="brew install $pkgs" ;;
      apt) cmd="${SUDO}apt-get install -y $pkgs" ;;
      dnf) cmd="${SUDO}dnf install -y $pkgs" ;;
      pacman) cmd="${SUDO}pacman -S --needed --noconfirm $pkgs" ;;
      zypper) cmd="${SUDO}zypper install -y $pkgs" ;;
      apk) cmd="${SUDO}apk add $pkgs" ;;
      winget) for p in $pkgs; do cmd="${cmd:+$cmd && }winget install -e --id $p --silent --accept-source-agreements --accept-package-agreements"; done ;; # headless CI/run --install --yes: never prompt
    esac
    case " $pkgs " in
      *" ffmpeg "*)
        if [ "$pm" = pacman ]; then
          # Arch's ffmpeg needs the virtual package "jack"; with two providers pacman asks (even with
          # --noconfirm it stops without a TTY). Name the provider: keep jack2 if installed, else pipewire-jack.
          if ! pac_has pipewire-jack && ! pac_has jack2; then
            cmd="${SUDO}pacman -S --needed --noconfirm $pkgs pipewire-jack"
          elif pac_has jack2 && ! pac_has pipewire-jack; then
            cmd="${SUDO}pacman -S --needed --noconfirm $pkgs jack2"
          fi
        elif [ "$pm" = dnf ]; then
          # Fedora's ffmpeg-free has no libx264: RPM Fusion's full ffmpeg must come first and replace it.
          # RHEL clones share the dnf package manager, but the Fedora RPM Fusion URL 404s there
          # (and `rpm -E %fedora` is empty), so the distro - not just the pm - picks the URL.
          if ! has_rpmfusion; then
            case " $distro " in
              *" amzn "*)
                # Amazon Linux first: ID_LIKE mimics centos/rhel/fedora (AL2:
                # "amzn centos rhel fedora", AL2023: "amzn fedora") but `rpm -E
                # %rhel` is empty here, so the EL release URL below 404s - and
                # the Fedora URL 404s too. Refuse instead of prescribing one.
                manual="# Amazon Linux: RPM Fusion ships no amzn release package (rpm -E %rhel is empty here) - enable a full-ffmpeg source for your AMI (https://rpmfusion.org/Configuration), then re-run this script"
                block="Amazon Linux has no %rhel macro, so the script cannot guess the right RPM Fusion release package (both the Fedora and the EL URLs 404 there)."
                ;;
              *" rhel "*|*" centos "*|*" rocky "*|*" alma"*|*" ol "*|*" oracle "*|*" scientific "*)
                pre="${SUDO}dnf install -y https://mirrors.rpmfusion.org/free/el/rpmfusion-free-release-\$(rpm -E %rhel).noarch.rpm"
                ;;
              *" fedora "*)
                pre="${SUDO}dnf install -y https://mirrors.rpmfusion.org/free/fedora/rpmfusion-free-release-\$(rpm -E %fedora).noarch.rpm"
                ;;
              *)
                manual="# enable RPM Fusion for your distribution (https://rpmfusion.org/Configuration), then re-run this script"
                block="RPM Fusion is not enabled and this distribution (${distro:-unknown}) is neither Fedora nor a known RHEL clone, so the script cannot guess the right RPM Fusion release package."
                ;;
            esac
          fi
          cmd="${SUDO}dnf install -y --allowerasing $pkgs"
        elif [ "$pm" = zypper ]; then
          if ! { command -v zypper >/dev/null 2>&1 && zypper lr 2>/dev/null | grep -qi packman; }; then
            manual="# openSUSE Tumbleweed (Leap: use .../packman/suse/openSUSE_Leap_<version>/):
${SUDO}zypper addrepo -cfp 90 https://ftp.gwdg.de/pub/linux/misc/packman/suse/openSUSE_Tumbleweed/ packman
${SUDO}zypper dup --from packman --allow-vendor-change"
            block="openSUSE's own ffmpeg lacks H.264/H.265/AAC codecs. Add the Packman repository first (manual steps above, run them yourself), then re-run this script."
          fi
        fi ;;
    esac
  fi
  case "$pm" in
    brew-missing) manual='/bin/bash -c "$(curl -fsSL https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh)"   # Homebrew (https://brew.sh); this script never runs it'
      block="Homebrew is not installed. Install it yourself (manual step above), then re-run this script." ;;
    none) manual="# no supported package manager found - install the tools from the URLs listed (Windows: use WSL Ubuntu)"
      block="no supported package manager found." ;;
  esac
  printf -v "${pfx}_cmd" '%s' "$cmd"; printf -v "${pfx}_pre" '%s' "$pre"
  printf -v "${pfx}_manual" '%s' "$manual"; printf -v "${pfx}_block" '%s' "$block"
}
compute_plan req "${pkgs_req[@]:-}"
compute_plan all "${pkgs_req[@]:-}" "${pkgs_opt[@]:-}"
if [ -n "$manual_tools_req" ]; then
  req_manual="${req_manual:+$req_manual$'\n'}$manual_tools_req"
  all_manual="${all_manual:+$all_manual$'\n'}$manual_tools_req"
fi
# The skill venv is part of the "all" plan only (onnxruntime is recommended, not required).
[ -n "$onnx_venv_cmd" ] && all_cmd="${all_cmd:+$all_cmd && }$onnx_venv_cmd"

if [ $all -eq 1 ]; then sel=all; else sel=req; fi
sel_cmd="${sel}_cmd"; sel_pre="${sel}_pre"; sel_manual="${sel}_manual"; sel_block="${sel}_block"

case "$mode" in
  json)
    printf '{"os":%s,"distro":%s,"package_manager":%s,"required_ok":%s,"tools":[' "$(jstr "$os")" "$(jstr "$distro")" "$(jstr "$pm")" "$([ $failed_req -eq 0 ] && echo true || echo false)"
    i=0
    while [ $i -lt ${#r_name[@]} ]; do
      [ $i -gt 0 ] && printf ','
      printf '{"name":%s,"level":%s,"status":%s,"purpose":%s,"version":%s,"url":%s}' \
        "$(jstr "${r_name[$i]}")" "$(jstr "${r_level[$i]}")" "$(jstr "${r_status[$i]}")" "$(jstr "${r_purpose[$i]}")" "$(jstr "${r_ver[$i]}")" "$(jstr "${r_url[$i]}")"
      i=$((i + 1))
    done
    printf '],"prerequisite_steps":%s,"manual_steps":%s,"install_required":%s,"install_all":%s,"install_blocked":%s,"notes":%s}\n' \
      "$(jlist "$all_pre")" "$(jlist "$all_manual")" "$(jstr "$req_cmd")" "$(jstr "$all_cmd")" "$(jstr "$all_block")" "$(jlist "$(printf '%s\n' "${notes[@]:-}")")"
    ;;
  print)
    [ -n "${!sel_manual}" ] && echo "${!sel_manual}"
    [ -n "${!sel_pre}" ] && echo "${!sel_pre}"
    if [ -n "${!sel_cmd}" ]; then echo "${!sel_cmd}"
    elif [ $failed_req -eq 1 ]; then echo "# no package for the missing required tools; follow the manual step(s) above"
    elif [ $all -eq 1 ]; then echo "# nothing to install"; else echo "# required tools already installed"; fi
    ;;
  install)
    if [ -z "${!sel_cmd}" ] && [ -z "${!sel_block}" ]; then
      [ -n "${!sel_manual}" ] && printf 'manual step(s) (never run by this script):\n%s\n' "${!sel_manual}"
      echo "nothing to install"; exit $failed_req
    fi
    if [ -n "${!sel_block}" ]; then
      [ -n "${!sel_manual}" ] && printf 'manual step(s) (never run by this script):\n%s\n' "${!sel_manual}"
      echo "REFUSING to install: ${!sel_block}"
      exit 1
    fi
    echo "plan:"
    if [ -n "${!sel_pre}" ]; then printf '  1. %s\n  2. %s\n' "${!sel_pre}" "${!sel_cmd}"; else printf '  1. %s\n' "${!sel_cmd}"; fi
    if [ -n "${DOCTOR_DRYRUN:-}" ]; then echo "dry-run: nothing executed"; exit 0; fi
    if [ $yes -eq 0 ]; then
      printf "proceed? [y/N] "; read -r ans
      case "$ans" in y|Y|yes|s|S|sim) ;; *) echo "cancelled"; exit 1 ;; esac
    fi
    if [ "$pm" = "apt" ]; then ${SUDO}apt-get update -qq || true; fi
    if [ -n "${!sel_pre}" ]; then eval "${!sel_pre}" || { echo "prerequisite step failed; stopping"; exit 1; }; fi
    eval "${!sel_cmd}" && exec bash "$0"
    ;;
  *)
    echo "prerequisites for $(basename "$(dirname "$HERE")")  (os=$os${distro:+, $distro}, package manager=$pm)"
    echo
    i=0
    while [ $i -lt ${#r_name[@]} ]; do
      case "${r_status[$i]}" in
        ok) printf "  [ok]      %-12s %-11s %s\n" "${r_name[$i]}" "${r_level[$i]}" "${r_ver[$i]}" ;;
        unknown) printf "  [unknown] %-12s %-11s %s\n" "${r_name[$i]}" "${r_level[$i]}" "${r_purpose[$i]}" ;;
        *) printf "  [MISSING] %-12s %-11s %s\n" "${r_name[$i]}" "${r_level[$i]}" "${r_purpose[$i]}" ;;
      esac
      i=$((i + 1))
    done
    echo
    for n in "${notes[@]:-}"; do [ -n "$n" ] && echo "  note: $n"; done
    if [ $failed_req -eq 1 ]; then
      echo "RESULT: required missing: ${missing_req[*]}"
    else
      echo "RESULT: required tools ok."
    fi
    [ ${#missing_opt[@]} -gt 0 ] && echo "        optional missing: ${missing_opt[*]} (only needed by some steps)"
    if [ -n "$req_cmd$all_cmd$all_manual" ]; then
      echo
      echo "To fix (show this to the user and ask before running):"
      [ -n "$all_manual" ] && printf '%s\n' "$all_manual" | sed 's/^/  /'
      [ -n "$all_pre" ] && printf '%s\n' "$all_pre" | sed 's/^/  /'
      [ -n "$req_cmd" ] && echo "  required:  $req_cmd"
      [ -n "$all_cmd" ] && [ "$all_cmd" != "$req_cmd" ] && echo "  + optional: $all_cmd"
      echo "  or: bash $0 --install [--all]"
    fi
    ;;
esac
exit $failed_req
