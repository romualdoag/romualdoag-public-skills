#!/usr/bin/env bash
# CI body, same on every OS: doctor --install --yes --all for every plugin, then all tests.
# Bash 3.2 compatible (macOS). Env: CI_EXPECT_DOCTOR_REFUSAL=1 for platforms where the doctor
# refuses to install by design (openSUSE: ffmpeg needs the Packman repo, a manual step).
set -u
cd "$(dirname "$0")/../.."
fail=0
# The suite calls `python3`; GitHub's Windows image only guarantees `python`
# (setup-python), so fall back to it. windows.sh provides a python3 shim, but
# run.sh must also work on a bare user machine with only `python` on PATH.
PYBIN="$(command -v python3 2>/dev/null || command -v python 2>/dev/null || echo python3)"
# Arch installs perl tools (exiftool) in /usr/bin/vendor_perl, which only login shells (/etc/profile.d)
# add to PATH; non-login shells (containers, CI, agents) would report exiftool missing right after install.
for d in /usr/bin/vendor_perl /usr/bin/site_perl /usr/bin/core_perl; do
  [ -d "$d" ] && case ":$PATH:" in *":$d:"*) ;; *) PATH="$PATH:$d" ;; esac
done
export PATH
plugins=""
for pj in plugins/*/.claude-plugin/plugin.json; do
  [ -e "$pj" ] || continue
  plugins="$plugins $(basename "$(dirname "$(dirname "$pj")")")"
done
[ -n "$plugins" ] || { echo "no plugins found"; exit 1; }
# CI-FAST (#168): CI_PLUGINS restricts the run to a subset ("p1 p2", "all" or
# unset = everything, the historical behavior). Unknown names fail loudly.
# The repo consistency check at the end always runs, whatever the filter.
all_plugins="$plugins"
case "${CI_PLUGINS:-all}" in
  ""|all)
    echo "plugins:$plugins" ;;
  *)
    plugins=""
    for p in $CI_PLUGINS; do
      case " $all_plugins " in
        *" $p "*) plugins="$plugins $p" ;;
        *) echo "FAIL: unknown plugin '$p' (CI_PLUGINS='$CI_PLUGINS'; known:$all_plugins)"; fail=1 ;;
      esac
    done
    [ -n "$plugins" ] || { echo "FAIL: CI_PLUGINS selected no plugins"; fail=1; }
    echo "plugins (CI_PLUGINS='$CI_PLUGINS'):$plugins" ;;
esac
if [ "$(id -u)" = 0 ]; then echo "running as root (sudo present: $(command -v sudo >/dev/null 2>&1 && echo yes || echo no))"; fi

refused=0
# CI-FAST (#168): required tools first, per plugin, so each per-plugin job
# stands alone. Full runs used to rely on install order (an earlier plugin's
# --all pulled in python3/ffmpeg for later ones); in isolation an --all plan
# can abort on an unpackaged optional (e.g. untrunc on ubuntu) before the
# required tools land. The --all loop below is unchanged.
for p in $plugins; do
  doctor="plugins/$p/skills/$p/scripts/check_prereqs.sh"
  echo "::group::doctor --install --yes, required only ($p)"
  out="$(bash "$doctor" --install --yes 2>&1)"; rc=$?
  printf '%s\n' "$out"
  echo "::endgroup::"
  if [ "${CI_EXPECT_DOCTOR_REFUSAL:-0}" = 1 ] && printf '%s' "$out" | grep -q '^REFUSING to install'; then
    if [ $rc -ne 0 ]; then echo "OK ($p): doctor refused by design (rc=$rc)"; refused=$((refused + 1)); continue; fi
    echo "FAIL ($p): doctor printed REFUSING but exited 0"; fail=1; continue
  fi
  if [ $rc -ne 0 ]; then echo "FAIL ($p): doctor --install (required) exited $rc"; fail=1; fi
done
for p in $plugins; do
  doctor="plugins/$p/skills/$p/scripts/check_prereqs.sh"
  echo "::group::doctor --install --yes --all ($p)"
  out="$(bash "$doctor" --install --yes --all 2>&1)"; rc=$?
  printf '%s\n' "$out"
  echo "::endgroup::"
  if [ "${CI_EXPECT_DOCTOR_REFUSAL:-0}" = 1 ] && printf '%s' "$out" | grep -q '^REFUSING to install'; then
    if [ $rc -ne 0 ]; then echo "OK ($p): doctor refused by design (rc=$rc)"; refused=$((refused + 1)); continue; fi
    echo "FAIL ($p): doctor printed REFUSING but exited 0"; fail=1; continue
  fi
  if [ $rc -ne 0 ]; then echo "FAIL ($p): doctor --install exited $rc"; fail=1; fi
  echo "::group::doctor --json ($p)"
  bash "$doctor" --json | head -c 4000; echo
  echo "::endgroup::"
done

if [ "${CI_EXPECT_DOCTOR_REFUSAL:-0}" = 1 ] && [ $refused -eq 0 ]; then
  echo "FAIL: expected the doctor to refuse on this platform, but it never did"; fail=1
fi

if [ $refused -eq 0 ]; then
  for p in $plugins; do
    t="plugins/$p/tests/run_tests.py"
    [ -e "$t" ] || { echo "FAIL ($p): no $t"; fail=1; continue; }
    echo "::group::tests ($p)"
    "$PYBIN" -I "$t" || { echo "FAIL ($p): tests"; fail=1; }
    echo "::endgroup::"
  done
else
  echo "plugin tests skipped: required tools cannot be installed non-interactively here (asserted refusal above)"
fi

echo "::group::repo consistency"
if command -v "$PYBIN" >/dev/null 2>&1; then
  "$PYBIN" -I tests/check_repo.py || { echo "FAIL: tests/check_repo.py"; fail=1; }
else
  echo "FAIL: python3 missing after doctor run"; fail=1
fi
echo "::endgroup::"
exit $fail
