#!/usr/bin/env bash
# Checks every program the media-repair skill may use. READ-ONLY: it never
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

# untrunc built from source per prerequisites.md lives outside PATH
if ! command -v untrunc >/dev/null 2>&1 && [ -x "$HOME/src/untrunc/untrunc" ]; then
  PATH="$PATH:$HOME/src/untrunc"
  echo "note: using untrunc from ~/src/untrunc (not on PATH - call it by full path)"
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

echo "media-repair prerequisites  (os=$os, package manager=$pm)"
echo

check required core python3  "python3 --version" \
  "brew install python" "sudo apt-get install -y python3" "sudo dnf install -y python3" \
  "sudo pacman -S python" "winget install Python.Python.3.12" \
  "https://www.python.org/downloads/" "runs scripts/diagnose.py (stdlib only)"

check required core ffmpeg   "ffmpeg -version" \
  "brew install ffmpeg" "sudo apt-get install -y ffmpeg" "sudo dnf install -y ffmpeg (RPM Fusion)" \
  "sudo pacman -S ffmpeg" "winget install Gyan.FFmpeg" \
  "https://ffmpeg.org/download.html" "decode test, remux, re-encode (all media)"

check required core ffprobe  "ffprobe -version" \
  "brew install ffmpeg" "sudo apt-get install -y ffmpeg" "sudo dnf install -y ffmpeg (RPM Fusion)" \
  "sudo pacman -S ffmpeg" "winget install Gyan.FFmpeg" \
  "https://ffmpeg.org/download.html" "stream/container inspection (ships with ffmpeg)"

check recommended core exiftool "exiftool -ver" \
  "brew install exiftool" "sudo apt-get install -y libimage-exiftool-perl" "sudo dnf install -y perl-Image-ExifTool" \
  "sudo pacman -S perl-image-exiftool" "winget install OliverBetz.ExifTool" \
  "https://exiftool.org/" "read/copy metadata (dates, GPS, camera) before/after repair"

check optional core mediainfo "mediainfo --Version | tail -n1" \
  "brew install media-info" "sudo apt-get install -y mediainfo" "sudo dnf install -y mediainfo" \
  "sudo pacman -S mediainfo" "winget install MediaArea.MediaInfo" \
  "https://mediaarea.net/en/MediaInfo" "second opinion on container/codec details"

check optional video untrunc "untrunc 2>&1 | grep -i version || echo present" \
  "build from source: git clone https://github.com/anthwlock/untrunc && cd untrunc && CPPFLAGS=-I/opt/homebrew/include LDFLAGS=-L/opt/homebrew/lib make" \
  "sudo apt-get install -y untrunc  (or build from source)" "build from source (see URL)" \
  "yay -S untrunc-git (AUR)" "download release zip from GitHub (see URL)" \
  "https://github.com/anthwlock/untrunc" "MP4/MOV with missing 'moov' index (interrupted recording)"

check optional image jpeginfo "jpeginfo --version" \
  "brew install jpeginfo" "sudo apt-get install -y jpeginfo" "sudo dnf install -y jpeginfo" \
  "sudo pacman -S jpeginfo" "use WSL: sudo apt-get install -y jpeginfo" \
  "https://github.com/tjko/jpeginfo" "JPEG integrity check (NEVER use its -d/--delete flag)"

check optional image pngcheck "pngcheck -h 2>&1 | head -n1" \
  "brew install pngcheck" "sudo apt-get install -y pngcheck" "sudo dnf install -y pngcheck" \
  "sudo pacman -S pngcheck" "download from source URL" \
  "http://www.libpng.org/pub/png/apps/pngcheck.html" "PNG chunk/CRC integrity check"

check optional recovery photorec "photorec /version | grep -i photorec" \
  "brew install testdisk" "sudo apt-get install -y testdisk" "sudo dnf install -y testdisk" \
  "sudo pacman -S testdisk" "winget install CGSecurity.TestDisk" \
  "https://www.cgsecurity.org/wiki/PhotoRec" "carve photos/videos from a card or disk image (read-only on source)"

check optional recovery ddrescue "ddrescue --version" \
  "brew install ddrescue" "sudo apt-get install -y gddrescue" "sudo dnf install -y ddrescue" \
  "sudo pacman -S ddrescue" "use WSL: sudo apt-get install -y gddrescue" \
  "https://www.gnu.org/software/ddrescue/" "image a failing card/disk before anything else"

if [ "$os" = "Darwin" ]; then
  check optional core swift "swift --version 2>&1 | head -n1" \
    "xcode-select --install" "-" "-" "-" "-" \
    "https://developer.apple.com/xcode/resources/" "diagnose.py --apple (asks AVFoundation if QuickTime/Photos can play it)"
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
