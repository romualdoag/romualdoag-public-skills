#!/usr/bin/env bash
# Map changed files -> affected plugins (the paths-filter role of CI-FAST #168).
#
# Usage:
#   git diff --name-only BASE...HEAD | bash tests/ci/detect-plugins.sh
#   bash tests/ci/detect-plugins.sh path/to/file [...]
#
# Output (stdout, single line):
#   ALL                        shared code, CI, installer or anything unrecognized changed
#   "p1 p2"                    only those plugins changed (sorted, space-separated)
#   (empty)                    docs-only change; repo-check alone covers it
#
# Exit 0 always. Bash 3.2 compatible (macOS). No dependencies beyond git-less paths.
set -u
cd "$(dirname "$0")/../.."

known=""
for pj in plugins/*/.claude-plugin/plugin.json; do
  [ -e "$pj" ] || continue
  known="$known $(basename "$(dirname "$(dirname "$pj")")")"
done

if [ "$#" -gt 0 ]; then
  input="$(printf '%s\n' "$@")"
else
  input="$(cat)"
fi

selected=""
all=0
add() {
  case " $selected " in
    *" $1 "*) ;;
    *) selected="$selected $1" ;;
  esac
}
while IFS= read -r p; do
  case "$p" in
    "" ) continue ;;
  esac
  p="${p#./}"
  case "$p" in
    plugins/*)
      rest="${p#plugins/}"
      name="${rest%%/*}"
      case " $known " in
        *" $name "*) add "$name" ;;
        *) all=1 ;; # unknown top-level dir under plugins/: structural, be conservative
      esac
      ;;
    *.md|*.markdown)
      ;; # docs-only: tests/check_repo.py (always run) covers catalog/frontmatter consistency
    shared/*|tests/*|.github/*|.claude-plugin/*|install.sh|tools/*)
      all=1 ;;
    *)
      all=1 ;; # anything unrecognized: be conservative
  esac
done <<<"$input"

if [ "$all" -eq 1 ]; then
  echo "ALL"
elif [ -n "$selected" ]; then
  # shellcheck disable=SC2086
  printf '%s\n' $selected | sort -u | tr '\n' ' ' | sed 's/ *$//'
  echo
fi
