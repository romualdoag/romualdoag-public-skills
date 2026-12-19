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

# --- 2. tzdata (Windows has no system zoneinfo database; organize/sensitive/consolidate use IANA --tz in tests) ---
python3 -m pip install --disable-pip-version-check -q tzdata \
  || { say "pip install tzdata failed"; fail=1; }
python3 -c "import zoneinfo; zoneinfo.ZoneInfo('America/Sao_Paulo')" \
  || { say "zoneinfo America/Sao_Paulo still unavailable"; fail=1; }

# --- 2b. integrity pins (issue #240): tools.json is the single source of
# truth, shared with win-setup.ps1. Every archive below is verified by exact
# size AND SHA-256 before extraction; a mismatch is deleted and refused
# (fail-closed), never extracted.
TOOLS_JSON="plugins/media-organize/skills/media-organize/scripts/tools.json"
[ -f "$TOOLS_JSON" ] || { say "missing integrity manifest $TOOLS_JSON"; fail=1; }

# --- integrity helpers (BEGIN: tests/test_win_setup_integrity.py runs this
# block verbatim under bash - keep every function self-contained) ---
sha256_of() { # portable hash: coreutils on Linux/Git Bash, shasum on macOS
  # Hash stdin, never the path: GNU sha256sum backslash-escapes the digest
  # line when the filename holds backslashes (D:\... paths on Git Bash),
  # which failed every comparison (caught in CI).
  if command -v sha256sum >/dev/null 2>&1; then sha256sum <"$1" | awk '{print $1}';
  else shasum -a 256 <"$1" | awk '{print $1}'; fi
}
pin_for() { # <leaf> -> "sha256 size" from tools.json; fails when unpinned
  python3 -c 'import json,sys; m=json.load(open(sys.argv[1]));
for t in m["tools"]:
    if t["file"]==sys.argv[2]: print(t["sha256"]+" "+str(t["size"])); break
else: sys.exit("no integrity pin for "+sys.argv[2])' "$TOOLS_JSON" "$1"
}
verify_pin() { # <path> <leaf> : 0 when size AND SHA-256 match the pin, else 1
  _vp_path="$1"; _vp_leaf="$2"; _vp_want=""; _vp_sha=""; _vp_size=""
  # tr -d '\r': Windows python prints CRLF, and command substitution keeps the
  # CR, which would fail every size comparison on Git Bash (caught in CI).
  _vp_want="$(pin_for "$_vp_leaf" | tr -d '\r')" || return 1
  _vp_sha="${_vp_want% *}"; _vp_size="${_vp_want#* }"
  [ -f "$_vp_path" ] || return 1
  [ "$(wc -c <"$_vp_path" | tr -d ' ')" = "$_vp_size" ] || return 1
  [ "$(sha256_of "$_vp_path")" = "$_vp_sha" ] || return 1
}
tool_urls() { # <leaf> -> every manifest URL, one per line (mirror order preserved)
  _tu_out="$(python3 -c 'import json,sys
m=json.load(open(sys.argv[1]))
for t in m["tools"]:
    if t["file"]==sys.argv[2]:
        print("\n".join(t["urls"]))
        break
else:
    sys.exit("no urls for "+sys.argv[2])' "$TOOLS_JSON" "$1")" || return 1
  printf '%s\n' "$_tu_out" | tr -d '\r'
}
download_mirrors() { # <dest> <leaf> <max-time> : 0 when one mirror yields the file
  _dm_dest="$1"; _dm_leaf="$2"; _dm_max="$3"
  for _dm_url in $(tool_urls "$_dm_leaf"); do
    say "downloading $_dm_leaf from $_dm_url"
    # -f: an HTTP error (503 maintenance page etc.) must count as a mirror
    # failure and move on (#362: gyan.dev served a 503 page and the old
    # no-f curl "succeeded", so the fallback never ran). No --retry here:
    # curl would honor a Retry-After and sleep for minutes; the mirror list
    # is the retry strategy.
    if curl -fsSL --max-time "$_dm_max" -o "$_dm_dest" "$_dm_url"; then
      return 0
    fi
    say "mirror failed: $_dm_url (trying next)"
  done
  return 1
}
# --- integrity helpers (END) ---

diag_pin() { # <path> <leaf> : one-line want-vs-got for the log (public hashes only)
  _dp_exp="$(pin_for "$2" | tr -d '\r')"
  if [ -f "$1" ]; then
    _dp_got="size $(wc -c <"$1" | tr -d ' ') sha $(sha256_of "$1")"
  else
    _dp_got="missing"
  fi
  say "integrity $2: want [$_dp_exp], got [$_dp_got]"
}

# --- 3. ffmpeg + ffprobe (Gyan full build 9.0.2 via tools.json mirrors: gyan.dev
# first, the byte-identical GyanD/codexffmpeg GitHub release as fallback —
# issue #362: gyan.dev was down with HTTP 503 for hours and blocked all
# Windows CI; libx264/libx265/libvmaf/zscale, like the Linux CI) ---
need curl
SEVEN="$(command -v 7z 2>/dev/null || true)"
[ -n "$SEVEN" ] || SEVEN="/c/Program Files/7-Zip/7z.exe"
if [ ! -x "$SEVEN" ] && ! command -v 7z >/dev/null 2>&1; then
  say "7z not found ($SEVEN)"; fail=1
else
  tool_urls "ffmpeg.7z" >/dev/null 2>&1 \
    || { say "cannot read the ffmpeg URL(s) from $TOOLS_JSON"; fail=1; }
  if [ $fail -eq 0 ]; then
    if verify_pin "$WORK/ffmpeg.7z" "ffmpeg.7z"; then
      say "reusing cached verified ffmpeg full build"
    else
      if [ -f "$WORK/ffmpeg.7z" ]; then
        say "discarding ffmpeg.7z (checksum failed), redownloading..."
        rm -f "$WORK/ffmpeg.7z"
      fi
      say "downloading Gyan ffmpeg full build..."
      download_mirrors "$WORK/ffmpeg.7z" "ffmpeg.7z" 600 \
        || { say "ffmpeg download failed"; fail=1; }
      if [ $fail -eq 0 ]; then
        verify_pin "$WORK/ffmpeg.7z" "ffmpeg.7z" \
          || { diag_pin "$WORK/ffmpeg.7z" "ffmpeg.7z"; say "ffmpeg checksum mismatch (deleted), refusing"; rm -f "$WORK/ffmpeg.7z"; fail=1; }
      fi
    fi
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

# --- 4. exiftool (BR mirror first + default fallback, like win-setup.ps1) ---
# Single source of truth (issue #297): every URL comes from tools.json, never
# hardcoded here - the old hardcoded sourceforge.net/.../download redirector
# was not a manifest pin at all. #331: the fallback is real: try every
# manifest URL in order (BR mirror, then the default redirector) instead of
# only urls[0].
tool_urls exiftool.zip >/dev/null 2>&1 \
  || { say "cannot read the exiftool URL(s) from $TOOLS_JSON"; fail=1; }
if [ $fail -eq 0 ]; then
  if verify_pin "$WORK/exif.zip" "exiftool.zip"; then
    say "reusing cached verified exiftool 13.68..."
  else
    if [ -f "$WORK/exif.zip" ]; then
      say "discarding exif.zip (checksum failed), redownloading..."
      rm -f "$WORK/exif.zip"
    fi
    say "downloading exiftool 13.68..."
    download_mirrors "$WORK/exif.zip" "exiftool.zip" 300 \
      || { say "exiftool download failed"; fail=1; }
    if [ $fail -eq 0 ]; then
      verify_pin "$WORK/exif.zip" "exiftool.zip" \
        || { diag_pin "$WORK/exif.zip" "exiftool.zip"; say "exiftool checksum mismatch (deleted), refusing"; rm -f "$WORK/exif.zip"; fail=1; }
    fi
  fi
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
