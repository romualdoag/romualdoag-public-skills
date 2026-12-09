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
#   ./install.sh --dir /path/to/skills         # any other client (e.g. Muse)
#   ./install.sh --agent opencode --link       # symlink instead of copy (git pull updates it)
#   ./install.sh --agent hermes --project      # project-level folder (current dir) when supported
#   ./install.sh --agent claude --uninstall
# Options: --force (replace an existing copy; the old one goes to ~/.local/share/romualdoag-public-skills/backups/)
#          --dry-run (print what would happen)

set -euo pipefail
REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

# client -> user-level dir | project-level dir
target_dir() {
  local agent="$1" scope="$2"
  case "$agent:$scope" in
    claude:user)    echo "$HOME/.claude/skills" ;;
    claude:project) echo "$PWD/.claude/skills" ;;
    codex:user)     echo "$HOME/.agents/skills" ;;          # Codex (current docs); legacy: ~/.codex/skills
    codex:project)  echo "$PWD/.agents/skills" ;;
    agents:user)    echo "$HOME/.agents/skills" ;;          # shared .agents convention (Codex, opencode, others)
    agents:project) echo "$PWD/.agents/skills" ;;
    opencode:user)  echo "${XDG_CONFIG_HOME:-$HOME/.config}/opencode/skills" ;;
    opencode:project) echo "$PWD/.opencode/skills" ;;
    hermes:user)    echo "${HERMES_HOME:-$HOME/.hermes}/skills" ;;
    hermes:project) echo "" ;;
    gemini:user)    echo "$HOME/.gemini/skills" ;;
    gemini:project) echo "$PWD/.gemini/skills" ;;
    *) echo "" ;;
  esac
}
KNOWN="claude codex opencode hermes gemini agents"

detect() {  # client seems installed?
  case "$1" in
    claude)   command -v claude >/dev/null 2>&1 || [ -d "$HOME/.claude" ] ;;
    codex)    command -v codex >/dev/null 2>&1 || [ -d "$HOME/.codex" ] ;;
    opencode) command -v opencode >/dev/null 2>&1 || [ -d "${XDG_CONFIG_HOME:-$HOME/.config}/opencode" ] ;;
    hermes)   command -v hermes >/dev/null 2>&1 || [ -d "${HERMES_HOME:-$HOME/.hermes}" ] ;;
    gemini)   command -v gemini >/dev/null 2>&1 || [ -d "$HOME/.gemini" ] ;;
    agents)   [ -d "$HOME/.agents" ] ;;
    *) return 1 ;;
  esac
}

skills=()
while IFS= read -r f; do skills+=("$(dirname "$f")"); done \
  < <(find "$REPO/plugins" -mindepth 4 -maxdepth 4 -path '*/skills/*/SKILL.md' | sort)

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
    -h|--help) sed -n '2,20p' "$0"; exit 0 ;;
    *) echo "unknown option: $1" >&2; exit 2 ;;
  esac
  shift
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

for a in "${agents[@]}"; do
  d="$(target_dir "$a" "$scope")"
  [ -n "$d" ] || { echo "no $scope-level skills folder known for '$a' (use --dir)" >&2; exit 2; }
  dirs+=("$d")
done

run() { if [ $dry -eq 1 ]; then echo "  [dry-run] $*"; else "$@"; fi; }
# backups go OUTSIDE the skills folder, otherwise clients would load them as a duplicate skill
BACKUPS="${XDG_DATA_HOME:-$HOME/.local/share}/romualdoag-public-skills/backups/$(date +%Y%m%d-%H%M%S)"
backup() {  # $1 = installed skill path
  local to="$BACKUPS/$(echo "$(dirname "$1")" | tr '/' '_')"
  run mkdir -p "$to"; run mv "$1" "$to/"; echo "         old copy -> $to/$(basename "$1")"
}
# de-duplicate target folders (e.g. codex and agents share ~/.agents/skills)
uniq_dirs=()
for d in "${dirs[@]}"; do
  case " ${uniq_dirs[*]:-} " in *" $d "*) ;; *) uniq_dirs+=("$d") ;; esac
done
dirs=("${uniq_dirs[@]}")
n=0
for d in "${dirs[@]}"; do
  for s in "${skills[@]}"; do
    name="$(basename "$s")"
    [ -n "$only" ] && [ "$name" != "$only" ] && continue
    dest="$d/$name"
    if [ $uninstall -eq 1 ]; then
      if [ -L "$dest" ] || [ -d "$dest" ]; then
        echo "removed  $dest"; backup "$dest"
      fi
      continue
    fi
    if [ -e "$dest" ] || [ -L "$dest" ]; then
      if [ $force -eq 0 ]; then echo "exists   $dest  (use --force to replace; the old copy is backed up)"; continue; fi
      backup "$dest"
    fi
    run mkdir -p "$d"
    if [ $link -eq 1 ]; then run ln -s "$s" "$dest"; else run cp -R "$s" "$dest"; fi
    echo "$([ $dry -eq 1 ] && echo '[dry-run] ')installed $name -> $dest$([ $link -eq 1 ] && echo ' (symlink)')"
    n=$((n + 1))
  done
done
[ $uninstall -eq 1 ] || echo "done: $n install(s). Restart the client so it rescans its skills folder."
