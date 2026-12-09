#!/usr/bin/env bash
# Checks every program the media-organize skill may use. READ-ONLY: it never
# installs anything. For each missing tool it prints the install command for
# the detected platform, so the agent can show it to the user and ask first.
#
# Usage: bash check_prereqs.sh [--all | --video | --image | --audio | --recovery]
# Exit code: 0 = all REQUIRED tools present, 1 = a required tool is missing.

set -u
want="${1:---all}"

os="$(uname -s 2>/dev/null || echo unknown)"
pm="none"
if [ "$os" = "Darwin" ]; then
  command -v brew >/dev/null 2>&1 && pm="brew"
elif command -v apt-get >/dev/null 2>&1; then pm="apt"
elif command -v dnf >/dev/null 2>&1; then pm="dnf"
elif command -v pacman >/dev/null 2>&1; then pm="pacman"
elif command -v winget >/dev/null 2>&1; then pm="winget"
fi

missing_required=0
missing_req=()
missing_opt=()

# row: level group binary version-cmd brew apt dnf pacman winget url purpose
check() {
  local level="$1" group="$2" bin="$3" vcmd="$4" brew="$5" apt="$6" dnf="$7" pac="$8" win="$9" url="${10}" purpose="${11}"
  case "$want" in --all) ;; --"$group") ;; *) [ "$group" = "core" ] || return 0 ;; esac
  if command -v "$bin" >/dev/null 2>&1; then
    local v
    v="$(eval "$vcmd" 2>&1 | head -n1 | cut -c1-70)"
    printf "  [ok]      %-10s %-8s %s\n" "$bin" "$level" "$v"
  else
    local hint=""
    case "$pm" in
      brew) hint="$brew" ;; apt) hint="$apt" ;; dnf) hint="$dnf" ;;
      pacman) hint="$pac" ;; winget) hint="$win" ;;
      *) if [ "$os" = "Darwin" ] && [ "$brew" != "-" ]; then
           hint="install Homebrew first (https://brew.sh), then: $brew"
         else
           hint="see $url"
         fi ;;
    esac
    printf "  [MISSING] %-10s %-8s %s\n" "$bin" "$level" "$purpose"
    printf "            install: %s\n" "$hint"
    printf "            source:  %s\n" "$url"
    if [ "$level" = "required" ]; then
      missing_required=1; missing_req+=("$bin")
    else
      missing_opt+=("$bin")
    fi
  fi
}

echo "media-organize prerequisites  (os=$os, package manager=$pm)"
echo

check required core python3  "python3 -c 'import sys,zoneinfo;print(sys.version.split()[0])'" \
  "brew install python" "sudo apt-get install -y python3" "sudo dnf install -y python3" \
  "sudo pacman -S python" "winget install Python.Python.3.12" \
  "https://www.python.org/downloads/" "runs the scripts (stdlib only, needs zoneinfo = Python 3.9+)"

check required core exiftool "exiftool -ver" \
  "brew install exiftool" "sudo apt-get install -y libimage-exiftool-perl" "sudo dnf install -y perl-Image-ExifTool" \
  "sudo pacman -S perl-image-exiftool" "winget install OliverBetz.ExifTool" \
  "https://exiftool.org/" "reads capture dates from every photo/video/sidecar format"

check recommended core ffmpeg "ffmpeg -version" \
  "brew install ffmpeg" "sudo apt-get install -y ffmpeg" "sudo dnf install -y ffmpeg (RPM Fusion)" \
  "sudo pacman -S ffmpeg" "winget install Gyan.FFmpeg" \
  "https://ffmpeg.org/download.html" "recover_dates.py: video frames, contact sheets"

check recommended core ffprobe "ffprobe -version" \
  "brew install ffmpeg" "sudo apt-get install -y ffmpeg" "sudo dnf install -y ffmpeg (RPM Fusion)" \
  "sudo pacman -S ffmpeg" "winget install Gyan.FFmpeg" \
  "https://ffmpeg.org/download.html" "recover_dates.py: durations for same-content search"

if [ -x /opt/homebrew/opt/ffmpeg-full/bin/ffmpeg ] || ffmpeg -hide_banner -filters 2>/dev/null | grep -q ' ocr '; then
  echo "  [ok]      ocr        optional ffmpeg with the 'ocr' filter found (dates printed in images)"
else
  echo "  [MISSING] ocr        optional OCR of dates printed in images/videos"
  echo "            install: $( [ "$pm" = brew ] && echo 'brew install ffmpeg-full   (installs next to ffmpeg, keg-only)' || echo 'an ffmpeg build with --enable-libtesseract')"
  missing_opt+=("ffmpeg-ocr")
fi
echo
if [ $missing_required -eq 1 ]; then
  echo "RESULT: REQUIRED missing: ${missing_req[*]} - show the install line(s) above and ask the user before installing."
else
  echo "RESULT: required tools ok."
fi
if [ ${#missing_opt[@]} -gt 0 ]; then
  echo "        optional/recommended missing: ${missing_opt[*]} - install only if the chosen playbook needs it, after asking."
fi
exit $missing_required
