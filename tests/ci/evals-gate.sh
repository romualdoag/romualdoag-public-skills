#!/usr/bin/env bash
# EVALS-CI-GATE (#312, plan/SKILL-EVALS-SPEC.md section 6): run every eval
# suite's free structural gate. This is the PR gate; model runs are not.
# Bash 3.2 compatible (macOS). On Windows it runs under Git Bash
# (windows-latest); the pwsh-only windows-native job cannot execute bash and
# has no PowerShell port of check.sh - that gap is documented in
# tests/ci/README.md instead of being skipped silently.
# Run from anywhere:  bash tests/ci/evals-gate.sh
set -u
root="$(cd "$(dirname "$0")/../.." && pwd)"
cd "$root" || exit 1

found=0
fail=0
for suite in plugins/*/evals; do
  [ -d "$suite" ] || continue
  check="$suite/check.sh"
  if [ ! -f "$check" ]; then
    echo "FAIL: $suite exists without check.sh"
    fail=1
    continue
  fi
  found=$((found + 1))
  echo "::group::evals check.sh ($check)"
  bash "$check"
  rc=$?
  if [ "$rc" -ne 0 ]; then
    echo "FAIL: $check exited $rc"
    fail=1
  fi
  echo "::endgroup::"
done

if [ "$found" -eq 0 ]; then
  echo "FAIL: no plugins/*/evals/check.sh found"
  exit 1
fi
echo "evals-gate: $found suites, $fail failure(s)"
exit "$fail"
