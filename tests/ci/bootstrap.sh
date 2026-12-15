#!/bin/sh
# Minimal CI bootstrap (POSIX sh: Alpine has no bash yet). Installs ONLY what the doctor cannot:
# bash (it is the doctor's interpreter) and git. python3, ffmpeg, exiftool... are left to the
# doctor's own --install path, which is what the CI exercises.
set -eu
case "$(uname -s)" in
  MINGW*|MSYS*|CYGWIN*)
    # Windows runner (Git Bash): bash/git come with the image, python + the media
    # tools are provisioned by tests/ci/windows.sh (portable builds via GITHUB_PATH:
    # winget installs would not reach this shell's PATH). Nothing to do here.
    echo "bootstrap: Windows runner has bash/git (see tests/ci/windows.sh)"
    exit 0
    ;;
esac
if [ "$(uname -s)" = "Darwin" ]; then echo "bootstrap: macOS runner has bash/git"; exit 0; fi
if command -v apt-get >/dev/null 2>&1; then
  export DEBIAN_FRONTEND=noninteractive
  apt-get update -qq && apt-get install -y bash git ca-certificates
elif command -v dnf >/dev/null 2>&1; then
  dnf install -y bash git
elif command -v pacman >/dev/null 2>&1; then
  pacman -Syu --noconfirm bash git   # full upgrade: -Sy without -u is a partial upgrade (breaks deps)
elif command -v zypper >/dev/null 2>&1; then
  # python3 only here: the doctor refuses to install anything on openSUSE (Packman), and the
  # repo consistency check in tests/ci/run.sh still needs an interpreter.
  zypper --non-interactive refresh && zypper --non-interactive install bash git python3
elif command -v apk >/dev/null 2>&1; then
  apk add --no-cache bash git
else
  echo "bootstrap: no supported package manager" >&2; exit 1
fi
