#!/usr/bin/env bash
# Decide the CI scope for this run (CI-FAST #168). Run from the detect job with
# the repo checked out (fetch-depth 0 for PR diffs).
#
# Env in:
#   EVENT             github.event_name (push | pull_request | workflow_dispatch)
#   BASE_SHA          PR base SHA (pull_request only)
#   HEAD_SHA          commit to diff against the base (pull_request only)
#   LABELS            space-separated PR label names (pull_request only)
#   DISPATCH_PLUGINS  workflow_dispatch input `plugins` ("all" default)
#   FULL_MATRIX       "true" when dispatch asked for the full distro matrix
#
# GITHUB_OUTPUT out:
#   plugins  JSON array of affected plugins, e.g. ["media-repair"], or [] (docs-only)
#   full     "true" when the whole scope runs (main push, dispatch default,
#            shared/CI change, or the `ci-full` PR label)
#   images   JSON array of {"image":..., "expect_refusal":...} for the linux job
set -u
cd "$(dirname "$0")/../.."
[ -n "${GITHUB_OUTPUT:-}" ] || { echo "detect.sh: GITHUB_OUTPUT not set" >&2; exit 1; }

known=""
for pj in plugins/*/.claude-plugin/plugin.json; do
  [ -e "$pj" ] || continue
  known="$known $(basename "$(dirname "$(dirname "$pj")")")"
done
[ -n "$known" ] || { echo "detect.sh: no plugins found" >&2; exit 1; }

json_array() {
  # $1: space-separated items -> ["a","b"]
  out="["
  first=1
  # shellcheck disable=SC2086
  for x in $1; do
    [ "$first" -eq 1 ] || out="$out,"
    first=0
    out="$out\"$x\""
  done
  printf '%s]' "$out"
}

IMAGES_UBUNTU='[{"image":"ubuntu:latest"}]'
IMAGES_FULL='[{"image":"ubuntu:latest"},{"image":"debian:stable"},{"image":"fedora:latest"},{"image":"archlinux:latest"},{"image":"alpine:latest"},{"image":"opensuse/tumbleweed","expect_refusal":"1"}]'

full="false"
plugins=""
case "${EVENT:-}" in
  push)
    # main (and wip/**) pushes always run the full scope, as before.
    full="true"; plugins="$known" ;;
  workflow_dispatch)
    wanted="${DISPATCH_PLUGINS:-all}"
    if [ "$wanted" = "all" ]; then
      full="true"; plugins="$known"
    else
      for p in $wanted; do
        case " $known " in
          *" $p "*) ;;
          *) echo "detect.sh: unknown plugin '$p' (known:$known)" >&2; exit 1 ;;
        esac
      done
      plugins="$wanted"
    fi ;;
  pull_request|*)
    case " ${LABELS:-} " in
      *" ci-full "*) full="true"; plugins="$known" ;;
      *)
        [ -n "${BASE_SHA:-}" ] && [ -n "${HEAD_SHA:-}" ] \
          || { echo "detect.sh: BASE_SHA/HEAD_SHA required for pull_request" >&2; exit 1; }
        # Fail closed (#500): an invalid/missing commit (stale SHA, shallow
        # checkout, force-push) must fail detect instead of looking like an
        # empty diff -> plugins=[] -> all suites skipped with a green ci-gate.
        for pair in "BASE_SHA=${BASE_SHA}" "HEAD_SHA=${HEAD_SHA}"; do
          name="${pair%%=*}"
          sha="${pair#*=}"
          if ! git cat-file -e "${sha}^{commit}" 2>/dev/null; then
            echo "detect.sh: ${name} is not a commit in this checkout: ${sha}" >&2
            exit 1
          fi
        done
        if ! changed="$(git diff --name-only "$BASE_SHA...$HEAD_SHA")"; then
          echo "detect.sh: git diff failed for ${BASE_SHA}...${HEAD_SHA} (refusing to guess scope)" >&2
          exit 1
        fi
        if [ -z "$changed" ]; then
          plugins="" # empty diff (e.g. label-only event): repo-check alone covers it
        else
          mapped="$(printf '%s\n' "$changed" | bash tests/ci/detect-plugins.sh)"
          if [ "$mapped" = "ALL" ]; then
            full="true"; plugins="$known"
          else
            plugins="$mapped" # may be empty = docs-only
          fi
        fi ;;
    esac ;;
esac

images="$IMAGES_UBUNTU"
if [ "${FULL_MATRIX:-false}" = "true" ]; then images="$IMAGES_FULL"; fi

{
  echo "plugins=$(json_array "$plugins")"
  echo "full=$full"
  echo "images=$images"
} >>"$GITHUB_OUTPUT"
echo "detect: event=$EVENT full=$full plugins=[ $plugins ] images=$images"
