#!/usr/bin/env bash
# Install the skills in this repository into one or more agent clients.
# Every skill is a self-contained folder (SKILL.md + scripts/ + references/)
# following the open Agent Skills format, so "installing" = placing that
# folder where the client looks for skills. Nothing is downloaded or executed.
#
# Usage:
#   ./install.sh                               # list skills and detected clients
#   ./install.sh --agent codex                 # all skills -> Codex
#   ./install.sh --agent all --skill media-repair
#   ./install.sh --dir /path/to/skills         # any other client; --dir is then the ONLY target
#   ./install.sh --agent opencode --link       # symlink instead of copy (git pull updates it)
#   ./install.sh --agent hermes --project      # project-level folder (current dir) when supported
#   ./install.sh --agent claude --uninstall
# Options: --force (replace an existing copy; the old one goes to ~/.local/share/romualdoag-public-skills/backups/)
#          --dry-run (print what would happen; every line is prefixed "[dry-run]", nothing is written)
# --uninstall MOVES the installed copy to that backup folder (nothing is deleted);
#          to purge for good, delete the backup folder yourself afterwards.
# --agent X --dir D installs ONLY into D (X is only validated). Exit codes: 0 ok, 2 bad usage.

set -euo pipefail
REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

# client -> user-level dir | project-level dir
target_dir() {
  local agent="$1" scope="$2"
  case "$agent:$scope" in
    claude:user)    echo "$HOME/.claude/skills" ;;
    claude:project) echo "$PWD/.claude/skills" ;;
    codex:user)     echo "$HOME/.agents/skills" ;;          # same folder as "agents"; legacy ~/.codex/skills is NOT used
    codex:project)  echo "$PWD/.agents/skills" ;;
    agents:user)    echo "$HOME/.agents/skills" ;;          # shared .agents convention (Codex, opencode, others)
    agents:project) echo "$PWD/.agents/skills" ;;
    opencode:user)  echo "${XDG_CONFIG_HOME:-$HOME/.config}/opencode/skills" ;;
    opencode:project) echo "$PWD/.opencode/skills" ;;
    hermes:user)    echo "${HERMES_HOME:-$HOME/.hermes}/skills" ;;
    hermes:project) echo "$PWD/.hermes/skills" ;;  # only read after `hermes skills trust`
    gemini:user)    echo "$HOME/.gemini/skills" ;;
    gemini:project) echo "$PWD/.gemini/skills" ;;
    *) echo "" ;;
  esac
}
KNOWN="claude codex opencode hermes gemini agents"

detect() {  # client seems installed?
  case "$1" in
    claude)   command -v claude >/dev/null 2>&1 || [ -d "$HOME/.claude" ] ;;
    codex)    command -v codex >/dev/null 2>&1 || [ -d "$HOME/.agents" ] ;;
    opencode) command -v opencode >/dev/null 2>&1 || [ -d "${XDG_CONFIG_HOME:-$HOME/.config}/opencode" ] ;;
    hermes)   command -v hermes >/dev/null 2>&1 || [ -d "${HERMES_HOME:-$HOME/.hermes}" ] ;;
    gemini)   command -v gemini >/dev/null 2>&1 || [ -d "$HOME/.gemini" ] ;;
    agents)   [ -d "$HOME/.agents" ] ;;
    *) return 1 ;;
  esac
}

skills=()
# plain glob (sorted by the shell): no dependency on find/sort, which minimal containers may lack
for f in "$REPO"/plugins/*/skills/*/SKILL.md; do
  [ -f "$f" ] && skills+=("$(dirname "$f")")
done

agents=(); dirs=(); only=""; link=0; force=0; dry=0; uninstall=0; scope="user"
while [ $# -gt 0 ]; do
  case "$1" in
    --agent) shift; if [ "${1:-}" = "all" ]; then
               for a in $KNOWN; do detect "$a" && agents+=("$a"); done
             else agents+=("${1:?--agent needs a value}"); fi ;;
    --dir) shift; dirs+=("${1:?--dir needs a path}") ;;
    --skill) shift; only="${1:?--skill needs a name}" ;;
    --link) link=1 ;; --force) force=1 ;; --dry-run) dry=1 ;;
    --uninstall) uninstall=1 ;; --project) scope="project" ;;
    -h|--help) sed -n '2,24p' "$0"; exit 0 ;;
    *) echo "unknown option: $1" >&2; exit 2 ;;
  esac
  shift
done

if [ -n "$only" ]; then
  found=0
  for s in "${skills[@]}"; do [ "$(basename "$s")" = "$only" ] && found=1; done
  if [ $found -eq 0 ]; then
    echo "unknown skill: $only (available: $(for s in "${skills[@]}"; do printf '%s ' "$(basename "$s")"; done))" >&2
    exit 2
  fi
fi
for a in ${agents[@]+"${agents[@]}"}; do
  case " $KNOWN " in *" $a "*) ;; *) echo "unknown agent: $a (known: $KNOWN)" >&2; exit 2 ;; esac
done

if [ ${#agents[@]} -eq 0 ] && [ ${#dirs[@]} -eq 0 ]; then
  echo "Skills in this repo:"
  for s in "${skills[@]}"; do echo "  - $(basename "$s")   (${s#$REPO/})"; done
  echo; echo "Clients (user-level skill folder):"
  for a in $KNOWN; do
    if detect "$a"; then st="detected"; else st="not found"; fi
    printf "  %-9s %-10s %s\n" "$a" "$st" "$(target_dir "$a" user)"
  done
  echo; echo "Run with --agent <name>|all or --dir <path>. See --help."
  exit 0
fi

# --dir given -> it is the ONLY target (agents were only validated above)
if [ ${#dirs[@]} -eq 0 ]; then
  for a in "${agents[@]}"; do
    d="$(target_dir "$a" "$scope")"
    [ -n "$d" ] || { echo "no $scope-level skills folder known for '$a' (use --dir)" >&2; exit 2; }
    dirs+=("$d")
  done
fi

DRY=""; [ $dry -eq 1 ] && DRY="[dry-run] "
run() { if [ $dry -eq 1 ]; then echo "  [dry-run] $*"; else "$@"; fi; }
# normalize a folder: absolute, no trailing slash, no "." / ".." / "//" (resolves symlinks when it exists)
norm() {
  local p="$1" out="" seg
  case "$p" in "~") p="$HOME" ;; "~/"*) p="$HOME/${p#\~/}" ;; esac
  case "$p" in /*) ;; *) p="$PWD/$p" ;; esac
  if [ -d "$p" ]; then (cd -P "$p" && pwd); return; fi
  local IFS=/
  for seg in $p; do
    case "$seg" in ""|.) ;; ..) out="${out%/*}" ;; *) out="$out/$seg" ;; esac
  done
  echo "${out:-/}"
}
# backups go OUTSIDE the skills folder, otherwise clients would load them as a duplicate skill.
# One folder per run (timestamp + pid); a numeric suffix keeps repeated backups from ever colliding.
BACKUP_ROOT="${XDG_DATA_HOME:-$HOME/.local/share}/romualdoag-public-skills/backups/$(date +%Y%m%d-%H%M%S)-$$"
backup() {  # $1 = installed skill path
  local flat to i=1
  flat="$(dirname "$1" | tr '/' '_')"; to="$BACKUP_ROOT/$flat"
  while [ -e "$to/$(basename "$1")" ] || [ -L "$to/$(basename "$1")" ]; do to="$BACKUP_ROOT/$flat.$i"; i=$((i + 1)); done
  run mkdir -p "$to"; run mv "$1" "$to/"; echo "         ${DRY}old copy -> $to/$(basename "$1")"
}
# de-duplicate target folders by exact match (a substring test on the joined
# list drops a real target: with "my skills" already kept, "my" matches inside
# " my skills " and would be swallowed - Windows paths contain spaces).
uniq_dirs=()
for d in ${dirs[@]+"${dirs[@]}"}; do
  d="$(norm "$d")"
  seen=0
  for u in ${uniq_dirs[@]+"${uniq_dirs[@]}"}; do
    [ "$u" = "$d" ] && seen=1 && break
  done
  [ $seen -eq 0 ] && uniq_dirs+=("$d")
done
if [ ${#uniq_dirs[@]} -gt 0 ]; then dirs=("${uniq_dirs[@]}"); else dirs=(); fi
n=0
for d in "${dirs[@]}"; do
  for s in "${skills[@]}"; do
    name="$(basename "$s")"
    [ -n "$only" ] && [ "$name" != "$only" ] && continue
    dest="$d/$name"
    if [ $uninstall -eq 1 ]; then
      if [ -L "$dest" ] || [ -d "$dest" ]; then
        echo "${DRY}removed  $dest"; backup "$dest"
      fi
      continue
    fi
    if [ -e "$dest" ] || [ -L "$dest" ]; then
      if [ $force -eq 0 ]; then echo "${DRY}exists   $dest  (use --force to replace; the old copy is backed up)"; continue; fi
      backup "$dest"
    fi
    run mkdir -p "$d"
    if [ $link -eq 1 ]; then run ln -s "$s" "$dest"; else run cp -R "$s" "$dest"; fi
    echo "${DRY}installed $name -> $dest$([ $link -eq 1 ] && echo ' (symlink)')"
    n=$((n + 1))
  done
done
[ $uninstall -eq 1 ] || echo "${DRY}done: $n install(s). Restart the client so it rescans its skills folder."
