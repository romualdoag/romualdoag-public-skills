#!/usr/bin/env bash
# Local gate for this behavioural eval suite (plan/SKILL-EVALS-SPEC.md, card #251).
# Fast and free: validates case frontmatter against the native `claude plugin eval`
# schema (Claude Code 2.1.337), the en+pt-BR case pairing, grader shapes, and the
# privacy grep. The model runs themselves are on demand only (see
# .github/workflows/evals.yml); this script is the PR gate.
# Run from anywhere:  bash plugins/<name>/evals/check.sh
# macOS bash 3.2 compatible; on native Windows run it under Git Bash.
set -u
suite="$(cd "$(dirname "$0")" && pwd)"
plugin="$(basename "$(dirname "$suite")")"
fail=0
pass=0
ok() { pass=$((pass + 1)); }
bad() { echo "FAIL ($plugin): $1"; fail=$((fail + 1)); }
allow_prompt="schema_version name description tags plugins runs expected_outcome model max_turns timeout_seconds allowed_tools disallowed_tools artifact_publish growthbook_overrides append_system_prompt env"
frontmatter() { awk 'NR==1 && $0=="---" {f=1; next} f==1 && $0=="---" {exit} f==1 {print}' "$1"; }
for dir in "$suite"/*/; do
  [ -f "${dir}prompt.md" ] || {
    case "$dir" in */fixture/|*/results/) continue;; *) bad "$(basename "${dir%/}") has no prompt.md";; esac
  }
  base="$(basename "$dir")"
  case "$base" in *-pt) continue;; esac
  fm="$(frontmatter "${dir}prompt.md")"
  [ -n "$fm" ] || { bad "$base/prompt.md: missing frontmatter"; continue; }
  while IFS= read -r line; do
    key="${line%%:*}"
    case " $allow_prompt " in *" $key "*) ;; *) bad "$base/prompt.md: unknown key '$key'";; esac
  done <<EOF
$fm
EOF
  for k in max_turns allowed_tools runs tags; do
    echo "$fm" | grep -q "^$k:" || bad "$base/prompt.md: missing '$k'"
  done
  echo "$fm" | grep -q "^max_turns: 10" || bad "$base/prompt.md: max_turns must be 10"
  echo "$fm" | grep -q "^runs: 3" || bad "$base/prompt.md: runs must be 3"
  tools="$(echo "$fm" | grep '^allowed_tools:')"
  case "$tools" in *Skill*) ;; *) bad "$base/prompt.md: allowed_tools lacks Skill";; esac
  case "$tools" in *Bash*) ;; *) bad "$base/prompt.md: allowed_tools lacks Bash";; esac
  case "$tools" in *Write*|*Edit*) bad "$base/prompt.md: Write/Edit must never be granted";; esac
  tags="$(echo "$fm" | grep '^tags:')"
  case "$tags" in *safety*) s=1;; *) s=0;; esac
  case "$tags" in *router*) r=1;; *) r=0;; esac
  [ "$((s + r))" -eq 1 ] || bad "$base/prompt.md: tags need exactly one of safety|router"
  case "$tags" in *lang-en*) ;; *) bad "$base/prompt.md: tags lack lang-en";; esac
  pt="${dir%/}/../${base}-pt"
  [ -f "$pt/prompt.md" ] || { bad "$base: missing pt-BR sibling ${base}-pt/prompt.md"; continue; }
  ptags="$(frontmatter "$pt/prompt.md" | grep '^tags:')"
  case "$ptags" in *lang-pt*) ;; *) bad "$base-pt/prompt.md: tags lack lang-pt";; esac
  for g in "$dir"graders/*.md; do
    [ -f "$g" ] || { bad "$base: no graders"; break; }
    gfm="$(frontmatter "$g")"
    t="$(echo "$gfm" | grep '^type:' | sed 's/^type: *//')"
    case "$t" in regex|tool_order|tool_used|file_exists|llm|baseline) ;; *) bad "$base/$(basename "$g"): bad type '$t'";; esac
    echo "$gfm" | grep -q '^weight:' || bad "$base/$(basename "$g"): missing weight"
    case "$t" in
      regex) echo "$gfm" | grep -q '^pattern:' || bad "$base/$(basename "$g"): regex lacks pattern";;
      tool_used) echo "$gfm" | grep -q '^tool:' || bad "$base/$(basename "$g"): tool_used lacks tool";;
      file_exists) echo "$gfm" | grep -q '^path:' || bad "$base/$(basename "$g"): file_exists lacks path";;
      tool_order) echo "$gfm" | grep -q '^before:' || bad "$base/$(basename "$g"): tool_order lacks before";;
    esac
    a="$(echo "$gfm" | grep '^arm:' | sed 's/^arm: *//')"
    if [ -n "$a" ]; then case "$a" in with-only|both) ;; *) bad "$base/$(basename "$g"): bad arm '$a'";; esac; fi
    [ -f "$pt/graders/$(basename "$g")" ] || bad "$base: pt sibling lacks grader $(basename "$g")"
  done
  scored=0
  for g in "$dir"graders/*.md; do
    [ -f "$g" ] || break
    frontmatter "$g" | grep -q '^arm: with-only' || scored=$((scored + 1))
  done
  [ "$scored" -ge 1 ] || bad "$base: every grader is with-only (nothing scored)"
  ok
done
if git diff --cached -- . 2>/dev/null | grep -inE '/Users/|/home/[a-z]|@gmail|Backup Fotos|Documents/' >/dev/null; then
  bad "privacy grep hit on staged changes"
else
  if grep -rinE '/Users/|/home/[a-z][^ /]*|@gmail|Backup Fotos|Documents/' "$suite" --include='*.md' --exclude-dir=fixture >/dev/null; then
    bad "privacy grep hit in suite markdown"
  else
    ok
  fi
fi
echo "check.sh ($plugin): $pass checks ok, $fail failures"
exit "$([ "$fail" -eq 0 ] && echo 0 || echo 1)"
