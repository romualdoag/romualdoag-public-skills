#!/usr/bin/env bash
# Prerequisite doctor for this skill (macOS + Linux; Windows via WSL).
# Reads requirements.tsv next to this script. Never installs unless --install
# is given AND confirmed (or --yes after the user agreed).
#
# Usage:
#   bash check_prereqs.sh                 # human table
#   bash check_prereqs.sh --json          # machine-readable (for agents)
#   bash check_prereqs.sh --print-install # ONE command that installs everything missing
#   bash check_prereqs.sh --install [--yes] [--all]   # run it (asks first; --all = optional too)
# Exit code: 0 all required ok, 1 something required is missing.
# Override detection for testing: DOCTOR_PM=apt|dnf|pacman|zypper|apk|brew|winget

set -u
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REQ="$HERE/requirements.tsv"
mode="table"; yes=0; all=0
for a in "$@"; do
  case "$a" in
    --json) mode="json" ;; --print-install) mode="print" ;; --install) mode="install" ;;
    --yes) yes=1 ;; --all) all=1 ;;
    -h|--help) sed -n '2,13p' "$0"; exit 0 ;;
  esac
done

os="$(uname -s 2>/dev/null || echo unknown)"
distro=""
[ -r /etc/os-release ] && distro="$(. /etc/os-release; echo "${ID:-} ${ID_LIKE:-}")"
detect_pm() {
  if [ -n "${DOCTOR_PM:-}" ]; then echo "$DOCTOR_PM"; return; fi
  if [ "$os" = "Darwin" ]; then command -v brew >/dev/null 2>&1 && echo brew || echo brew-missing; return; fi
  for p in apt-get:apt dnf:dnf pacman:pacman zypper:zypper apk:apk winget:winget; do
    command -v "${p%%:*}" >/dev/null 2>&1 && { echo "${p##*:}"; return; }
  done
  echo none
}
pm="$(detect_pm)"
SUDO=""
if [ "$(id -u 2>/dev/null || echo 0)" != "0" ] && [ "$pm" != "brew" ] && [ "$pm" != "winget" ]; then
  command -v sudo >/dev/null 2>&1 && SUDO="sudo "
fi

col() {  # column index by package manager (requirements.tsv layout)
  case "$1" in brew) echo 5 ;; apt) echo 6 ;; dnf) echo 7 ;; pacman) echo 8 ;; zypper) echo 9 ;;
    apk) echo 10 ;; winget) echo 11 ;; *) echo 0 ;; esac
}
install_prefix() {
  case "$1" in
    brew) echo "brew install" ;; apt) echo "${SUDO}apt-get install -y" ;; dnf) echo "${SUDO}dnf install -y" ;;
    pacman) echo "${SUDO}pacman -S --needed --noconfirm" ;; zypper) echo "${SUDO}zypper install -y" ;;
    apk) echo "${SUDO}apk add" ;; winget) echo "winget install -e --id" ;; *) echo "" ;;
  esac
}

rows=(); missing_req=(); missing_opt=(); pkgs_req=(); pkgs_opt=(); notes=(); failed_req=0
c="$(col "$pm")"
while IFS=$'\t' read -r name level check purpose brew apt dnf pacman zypper apk winget url note; do
  case "$name" in ''|\#*) continue ;; esac
  if bash -c "$check" >/dev/null 2>&1; then
    status="ok"
    ver="$(bash -c "$check" 2>/dev/null | head -n1 | cut -c1-60)"
  else
    status="missing"; ver=""
    pkg=""
    if [ "$c" != 0 ]; then pkg="$(printf '%s\t%s\t%s\t%s\t%s\t%s\t%s' "$brew" "$apt" "$dnf" "$pacman" "$zypper" "$apk" "$winget" | cut -f$((c - 4)))"; fi
    if [ "$level" = "required" ]; then
      failed_req=1; missing_req+=("$name")
      [ -n "$pkg" ] && [ "$pkg" != "-" ] && pkgs_req+=("$pkg")
    else
      missing_opt+=("$name")
      [ -n "$pkg" ] && [ "$pkg" != "-" ] && pkgs_opt+=("$pkg")
    fi
    [ -n "$note" ] && [ "$note" != "-" ] && notes+=("$name: $note")
  fi
  rows+=("$name|$level|$status|$purpose|$ver|$url")
done < "$REQ"

uniq_words() { printf '%s\n' "$@" | tr ' ' '\n' | awk 'NF && !seen[$0]++' | tr '\n' ' '; }
cmd_req=""; cmd_all=""
if [ ${#pkgs_req[@]} -gt 0 ]; then cmd_req="$(install_prefix "$pm") $(uniq_words "${pkgs_req[@]}")"; fi
if [ ${#pkgs_req[@]} -gt 0 ] || [ ${#pkgs_opt[@]} -gt 0 ]; then
  cmd_all="$(install_prefix "$pm") $(uniq_words "${pkgs_req[@]:-}" "${pkgs_opt[@]:-}")"
fi
pre=""
case "$pm" in
  brew-missing) pre='/bin/bash -c "$(curl -fsSL https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh)"   # Homebrew (https://brew.sh), then re-run this check' ;;
  dnf) printf '%s\n' "${pkgs_req[@]:-}" "${pkgs_opt[@]:-}" | grep -q '^ffmpeg$' && \
       pre="${SUDO}dnf install -y https://mirrors.rpmfusion.org/free/fedora/rpmfusion-free-release-\$(rpm -E %fedora).noarch.rpm   # RPM Fusion: full ffmpeg (Fedora's ffmpeg-free lacks libx264)" ;;
  zypper) printf '%s\n' "${pkgs_req[@]:-}" "${pkgs_opt[@]:-}" | grep -q '^ffmpeg' && \
       pre="# openSUSE: add the Packman repository for a full ffmpeg (https://en.opensuse.org/Additional_package_repositories#Packman)" ;;
  none) pre="# no supported package manager found - install the tools from the URLs listed (Windows: use WSL Ubuntu)" ;;
esac

json_escape() { python3 -c 'import json,sys;print(json.dumps(sys.stdin.read().rstrip("\n")))' 2>/dev/null || printf '"%s"' "$(cat | sed 's/"/\\"/g')"; }

case "$mode" in
  json)
    printf '{"os":"%s","distro":"%s","package_manager":"%s","required_ok":%s,"tools":[' "$os" "$distro" "$pm" "$([ $failed_req -eq 0 ] && echo true || echo false)"
    first=1
    for r in "${rows[@]}"; do
      IFS='|' read -r n l s p v u <<<"$r"
      [ $first -eq 0 ] && printf ','
      first=0
      printf '{"name":"%s","level":"%s","status":"%s","purpose":%s,"version":%s,"url":"%s"}' "$n" "$l" "$s" "$(printf '%s' "$p" | json_escape)" "$(printf '%s' "$v" | json_escape)" "$u"
    done
    printf '],"prerequisite_step":%s,"install_required":%s,"install_all":%s,"notes":%s}\n' \
      "$(printf '%s' "$pre" | json_escape)" "$(printf '%s' "$cmd_req" | json_escape)" "$(printf '%s' "$cmd_all" | json_escape)" \
      "$(printf '%s\n' "${notes[@]:-}" | json_escape)"
    ;;
  print)
    [ -n "$pre" ] && echo "$pre"
    if [ $all -eq 1 ]; then echo "${cmd_all:-# nothing to install}"; else echo "${cmd_req:-# required tools already installed}"; fi
    ;;
  install)
    cmd="$cmd_req"; [ $all -eq 1 ] && cmd="$cmd_all"
    if [ -z "$cmd" ]; then echo "nothing to install"; exit $failed_req; fi
    [ -n "$pre" ] && { echo "first: $pre"; echo "(run that step yourself, then re-run this script)"; [ "$pm" = brew-missing ] || [ "$pm" = none ] && exit 1; }
    echo "will run: $cmd"
    if [ $yes -eq 0 ]; then
      printf "proceed? [y/N] "; read -r ans
      case "$ans" in y|Y|yes|s|S|sim) ;; *) echo "cancelled"; exit 1 ;; esac
    fi
    if [ "$pm" = "apt" ]; then ${SUDO}apt-get update -qq || true; fi
    # shellcheck disable=SC2086
    eval "$cmd" && exec bash "$0"
    ;;
  *)
    echo "prerequisites for $(basename "$(dirname "$HERE")")  (os=$os${distro:+, $distro}, package manager=$pm)"
    echo
    for r in "${rows[@]}"; do
      IFS='|' read -r n l s p v u <<<"$r"
      if [ "$s" = ok ]; then printf "  [ok]      %-12s %-11s %s\n" "$n" "$l" "$v"
      else printf "  [MISSING] %-12s %-11s %s\n" "$n" "$l" "$p"; fi
    done
    echo
    for n in "${notes[@]:-}"; do [ -n "$n" ] && echo "  note: $n"; done
    if [ $failed_req -eq 1 ]; then
      echo "RESULT: required missing: ${missing_req[*]}"
    else
      echo "RESULT: required tools ok."
    fi
    [ ${#missing_opt[@]} -gt 0 ] && echo "        optional missing: ${missing_opt[*]} (only needed by some steps)"
    if [ -n "$cmd_req$cmd_all$pre" ]; then
      echo
      echo "To fix (show this to the user and ask before running):"
      [ -n "$pre" ] && echo "  $pre"
      [ -n "$cmd_req" ] && echo "  required:  $cmd_req"
      [ -n "$cmd_all" ] && [ "$cmd_all" != "$cmd_req" ] && echo "  + optional: $cmd_all"
      echo "  or: bash $0 --install [--all]"
    fi
    ;;
esac
exit $failed_req
