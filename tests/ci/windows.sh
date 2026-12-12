#!/usr/bin/env bash
# Windows CI provisioning (runs under Git Bash on windows-latest, one step before run.sh).
# Installs NOTHING system-wide: portable builds go to $RUNNER_TEMP/win-tools, which is
# prepended to PATH via $GITHUB_PATH (visible to every later step). winget is deliberately
# avoided here: an installer that updates the machine PATH mid-job does not refresh the
# PATH of the already-running CI shell, so the doctor would keep reporting tools missing.
# The doctor's own --install path (--yes --all, exercised by run.sh) still covers the
# remaining optional tools (mediainfo, TestDisk) and the onnxruntime venv via winget.
# Versions are pinned in the URLs below; the log prints every tool version at the end.
set -u
cd "$(dirname "$0")/../.."
fail=0
: "${RUNNER_TEMP:?RUNNER_TEMP is set by the GitHub runner}"
: "${GITHUB_PATH:?GITHUB_PATH is set by the GitHub runner}"
WORK="$RUNNER_TEMP/win-tools"
mkdir -p "$WORK/bin"

say() { printf 'windows.sh: %s\n' "$*"; }
need() { command -v "$1" >/dev/null 2>&1 || { say "missing required helper: $1"; fail=1; }; }

# --- 1. python3 shim (setup-python exposes `python`; the suite and doctors call `python3`) ---
PY="$(command -v python 2>/dev/null || command -v python3 2>/dev/null || true)"
if [ -z "$PY" ]; then say "no python on PATH (add actions/setup-python first)"; fail=1; else
  mkdir -p "$WORK/pybin"
  printf '#!/bin/sh\nexec "%s" "$@"\n' "$PY" >"$WORK/pybin/python3"
  chmod +x "$WORK/pybin/python3"
  echo "$WORK/pybin" >>"$GITHUB_PATH"
  export PATH="$WORK/pybin:$PATH"
  python3 -c 'import sys; assert sys.version_info >= (3, 9); print(sys.version.split()[0])' \
    || { say "python3 shim does not run"; fail=1; }
fi

# --- 2. tzdata (Windows has no system zoneinfo database; media-organize requires America/Sao_Paulo) ---
python3 -m pip install --disable-pip-version-check -q tzdata \
  || { say "pip install tzdata failed"; fail=1; }
python3 -c "import zoneinfo; zoneinfo.ZoneInfo('America/Sao_Paulo')" \
  || { say "zoneinfo America/Sao_Paulo still unavailable"; fail=1; }

# --- 3. ffmpeg + ffprobe (Gyan full build: libx264/libx265/libvmaf/zscale, like the Linux CI) ---
FFMPEG_URL="https://www.gyan.dev/ffmpeg/builds/ffmpeg-release-full.7z"
need curl
SEVEN="$(command -v 7z 2>/dev/null || true)"
[ -n "$SEVEN" ] || SEVEN="/c/Program Files/7-Zip/7z.exe"
if [ ! -x "$SEVEN" ] && ! command -v 7z >/dev/null 2>&1; then
  say "7z not found ($SEVEN)"; fail=1
else
  if [ -f "$WORK/ffmpeg.7z" ]; then
    say "reusing cached ffmpeg full build (actions/cache)"
  else
    say "downloading Gyan ffmpeg full build..."
    curl -sSL --retry 3 --max-time 600 -o "$WORK/ffmpeg.7z" "$FFMPEG_URL" \
      || { say "ffmpeg download failed"; fail=1; }
  fi
  if [ $fail -eq 0 ]; then
    "$SEVEN" x -y -o"$WORK/ff" "$WORK/ffmpeg.7z" >/dev/null || { say "ffmpeg extraction failed"; fail=1; }
    FFBIN="$(echo "$WORK"/ff/ffmpeg-*-full_build/bin)"
    if [ ! -x "$FFBIN/ffmpeg.exe" ] || [ ! -x "$FFBIN/ffprobe.exe" ]; then
      say "unexpected ffmpeg layout under $WORK/ff"; fail=1
    else
      cp "$FFBIN/ffmpeg.exe" "$FFBIN/ffprobe.exe" "$WORK/bin/"
      echo "$WORK/bin" >>"$GITHUB_PATH"
      export PATH="$WORK/bin:$PATH"
      ffmpeg -hide_banner -encoders 2>/dev/null | grep -q ' libx264 ' \
        || { say "ffmpeg lacks libx264"; fail=1; }
    fi
  fi
fi

# --- 4. exiftool (official SourceForge portable build, pinned 13.68) ---
EXIF_URL="https://sourceforge.net/projects/exiftool/files/exiftool-13.68_64.zip/download"
if [ $fail -eq 0 ]; then
  say "downloading exiftool 13.68..."
  curl -sSL --retry 3 --max-time 300 -o "$WORK/exif.zip" "$EXIF_URL" \
    || { say "exiftool download failed"; fail=1; }
  if [ $fail -eq 0 ]; then
    mkdir -p "$WORK/ex" && "$SEVEN" x -y -o"$WORK/ex" "$WORK/exif.zip" >/dev/null \
      || { say "exiftool extraction failed"; fail=1; }
    EXEDIR="$(echo "$WORK"/ex/exiftool-*)"
    EXE="$EXEDIR/exiftool(-k).exe"
    if [ ! -f "$EXE" ]; then say "exiftool(-k).exe not found in the zip"; fail=1; else
      # the PAR exe needs its exiftool_files/ support dir next to it: ship both
      cp "$EXE" "$WORK/bin/exiftool.exe"
      cp -r "$EXEDIR/exiftool_files" "$WORK/bin/"
      exiftool -ver || { say "exiftool does not run"; fail=1; }
    fi
  fi
fi

# --- 5. Git bin dirs (native-Python test helpers spawn `bash` + coreutils directly) ---
for d in "/c/Program Files/Git/bin" "/c/Program Files/Git/usr/bin"; do
  [ -d "$d" ] && echo "$d" >>"$GITHUB_PATH"
done

if [ $fail -eq 0 ]; then
  say "toolchain ready:"
  say "  $(python3 --version 2>&1)"
  say "  $(ffmpeg -hide_banner -version 2>/dev/null | head -n1)"
  say "  $(ffprobe -version 2>/dev/null | head -n1)"
  say "  exiftool $(exiftool -ver 2>/dev/null)"
  say "  $(python3 -c "import zoneinfo; print('tzdata ok:', zoneinfo.ZoneInfo('America/Sao_Paulo'))")"
else
  say "provisioning FAILED"
fi
exit $fail
