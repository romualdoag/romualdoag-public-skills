#!/usr/bin/env python3
"""Repository consistency checks. Run: python3 -I tests/check_repo.py   (exit 0 = pass)

Checks:
  1. every skill copy of a shared file is byte-identical to shared/<file>
  2. SKILL.md frontmatter `name` == its skill folder name
  3. SKILL.md `description` <= 1024 characters
  4. plugins in .claude-plugin/marketplace.json == rows of the README.md catalog table
     == folders in plugins/
  5. doctor tests (tests/test_doctor.py): requirements.tsv checks start with `command -v`,
     --tz skills carry a tzdata row (level not forced to required), python3 row independent of tzdata,
     required tools with no package produce actionable manual_steps, DOCTOR_PM simulation of every
     package manager, JSON validity, RPM Fusion/Packman handling, ffmpeg CRLF note cleaned
  6. installer tests (tests/test_install.py) and install docs (README versions, install lines)
  7. medialib tag tests (tests/test_medialib_real.py): X07 fixture preferences +
     tzinfo fixed zones without tzdata (ZoneInfo mocked to fail) + TZ local DST
     follows America/New_York when zoneinfo exists and skips explicitly without it +
     real exiftool/ffmpeg/ffprobe round-trip (skipped when tools are missing)
  8. Windows layout tests (tests/test_windows_paths.py): Takeout + iCloud Photos
     root formats, spaces in paths, mixed separators (synthetic fixtures only)
  9. win-setup.ps1 tests (tests/test_win_setup.py): BR mirror first + default
     fallback, curl progress with retry/timeout, skip-if-present, same
     downloader for both ffmpeg variants (static text checks, every OS)
  9b. win-setup integrity tests (tests/test_win_setup_integrity.py): tools.json
     pins (size + SHA-256) valid and in sync, ps1/sh verify before extracting
     and delete + refuse mismatches, real bash helper + fixtures (every OS)
  10. incremental-state tests (tests/test_incremental_state.py): shared
     --incremental pointer helpers (parse_since/load/save/changed_since)
  11. shared review UI (tests/test_review_ui.py): labels.csv protocol for every
     plugin (profiles, adapters, 127.0.0.1-only privacy, -I safety)
  12. skill self-containment (#245, #298): every relative file ref in SKILL.md and
     references/*.md (markdown link targets, `backtick` paths incl. bare
     `*.py` script names, plain plan|plugins|tests|tools|shared|skills|fixtures
     paths) resolves to a file inside the skill folder (installed skills only
     copy skills/<name>/); a bare script owned by a sibling skill must name
     it on the same line (`scan.py` (sibling skill media-dedup))
  13. closed-card API surface (#286, #331): pinned public symbols of shipped cards
     (S-GPUMEM #223: InferenceGate, parse_gpu_mem_limit,
     cuda_provider_options, build_session_providers, _guarded_run (exercised
     under a CUDA error -> CPU retry), --gpu-concurrency,
     --gpu-mem-limit, gpumem_tests) still import/run, and gpumem_tests is
     CALLED from run() (not just defined); fail-before: pre-restore code
     fails every pin, removing the call fails the AST suite pin
  14. copyable commands (#246, #298): SKILL.md and references/*.md run from the
     skill folder (`python3 -I scripts/`, never bare `python3 scripts/`,
     never `skills/<skill>/scripts/`, `py -I` only with `\\` separators);
     plugin READMEs also require `-I` on every `scripts/`/`$S/` python call;
     the cwd/interpreter convention is documented in each SKILL.md
  15. SKILL.md context (#248, #330): lean bodies with progressive disclosure -
     no internal issue/code references in any SKILL.md, user language (never a
     fixed locale) and asked/local timezone, no duplicated description
     sentence, sensitive GPU/tie-break detail lives in references/, every
     consent/confirmation step stays in the SKILL.md body (never a references/
     heading), and the sensitive tie-break per-run consent is in the body
     before `--export-review` and cited by the required questions step
  16. SKILL.md exit codes (#249, #330): every skill documents `## Exit codes`
     with one table row per code; the documented set must equal the codes the
     skill's scripts can produce (sys.exit/os._exit/SystemExit/main returns;
     message exits count as 1; test-only crash seams excluded), every
     documented code has a behaviour test in the plugin tests that asserts
     it (`returncode`/`rc` == N), and the section names the machine-readable
     file to read next
  17. SKILL.md body budget (#330): per-skill line ceilings, total line ceiling
     and description character budget (growth after #284 is refused)
  18. evals workflow (#295, #332): evals.yml is dispatchable (no top-level
     `matrix` context, every `uses:` pinned to a 40-char commit SHA, model
     credential from `secrets`, dispatch-only), the credential is scoped to
     the Safety cases and Router cases steps only (never job-level, so the
     npm install and doctor --install steps do not receive it), and a full
     on-demand run stays within the US$30 ceiling; actionlint runs on the
     file when installed
  19. repository EOL (#370): .gitattributes pins LF by default (fixture media
     binary, .bat/.cmd CRLF, .ps1 LF), no tracked .sh/.tsv/.py has CRLF in the
     index, and the doctor --json over a synthetic CRLF requirements.tsv has
     no \r (notes stay clean: defense in depth; ffmpeg CRLF output also stripped)
  20. ffmpeg capability probe (#371): probe_ffmpeg_min accepts release, n9.1,
     date/git and N-12345-g builds that expose force_divisible_by and rejects
     builds that lack it (fake ffmpeg script per version format, doctor JSON)
  21. release packaging (#374, #427, #449): every plugin.json has an author (public
     GitHub handle, no e-mail), the version agrees across plugin.json,
     marketplace.json, SKILL.md metadata and any script VERSION constant,
     all six packaged plugins ship a square 512-2048 px PNG icon, share one
     release version and have a matching CHANGELOG.md section
  22. DEVLOG loops (#376, #426, P15): every skill (media-repair, media-dedup,
     media-organize, media-convert, media-sensitive, media-consolidate) has
     >= 10 DEVLOG table rows carrying both a project URL and a licence
  23. shared eval graders (#372): every canonical grader in shared/evals/ is
     copied to the destination cases in shared/evals/targets.json with only
     the {{skill}} placeholder rendered per skill; drift, missing copies,
     missing declared extra graders and undeclared graders in a shared case fail
  24. eval grader parity fixtures (tests/test_eval_grader_parity.py): synthetic
     drift probe, canonical no-apply token regex (flag matches, injected
     filename does not), d-doctor doctor-ran + trace-order contract, p-lib
     llm denied-call rule, generic d-apply re-ask contract (canonical rubric
     wording without skill-specific output names, negative controls, plus the
     media-repair extra repair-outputs-explained grader with undo-by-deleting
     the new `*_fixed.*` files and replacement undone from
     `media-repair-backup/` without an undo script, media-repair rule 9 stating
     the same undo semantics, and every SKILL.md's vague-answer explicit-yes
     rule) across all six skills, plus the media-repair router deterministic
     trigger-quality + no-install/no-yes contract
  25. negative --tz offsets (#419): the shared normalizer and the convert/
     sensitive/consolidate parsers accept `--tz -03:00` on Python 3.9-3.13,
     reject invalid offsets and never swallow a following option; consolidate
     emits `--tz=VALUE` to the argparse sibling scan
  26. media-sensitive tie-break docs (#466, #503): SKILL.md, references/tie-break.md and
     plugins/media-sensitive/README.md match the code - no "empty by construction"/"no
     review frame can disagree"/"fila do tie-break vazia por construção" claim (a lone
     high second opinion is `review` and disagrees, so the queue can have items) and no
     "deletes before recording" (suggestions are recorded first, then the export is
     deleted); the README must not claim `revisar` requires the detector or a suggestive
     detector.
  27. CI label triggers (#499): tests.yml pull_request.types includes labeled
     and unlabeled, so adding/removing ci-full re-runs and recomputes the scope
  28. CI detect fail-closed (#500): detect.sh rejects invalid/stale base or head
     commits and git diff failures (non-zero, never plugins=[]); real diffs map
     only affected plugins; empty and docs-only diffs keep the CI-FAST path
  29. launcher gate (#502): check_repo runs tools/launcher/test_launcher.py
     (G1-G6 consent/dry-run/log/purge/offline checks) in repo-check and run.sh
  30. evals check.sh gate (#498): tests/test_evals_check_sh.py copies a suite
     to a tempdir and asserts the gate rejects max_turns/runs prefix values
     and pt-BR prompt violations (allowlist, limits, allowed_tools without
     Write/Edit, safe/route tag, lang-pt, en/pt kind mismatch) naming the
     suite/case/field
  31. CI main concurrency (#544): no workflow cancels pushes to main —
     tests.yml keys main runs by ref+commit SHA and disables cancel-in-progress
     on main (PR/branch runs stay cancellable); other workflows must not cancel
     main either; self-test rejects the old tests-${{ github.ref }} / true
     config; tests/ci/README.md documents the rule
 32. CLI stdio safety (#594): every script under
     plugins/<plugin>/skills/<plugin>/scripts/ that is a CLI (top-level main()
     or if __name__ == "__main__" guard) starts its entry point by calling
     fix_stdio() (ml.fix_stdio()/_fix_stdio()), so printing a CJK/emoji path
     never raises UnicodeEncodeError on a native Windows code page; synthetic
     fixtures (tests/test_fix_stdio_cli.py) prove the rule rejects missing or
     late calls and accepts both entry shapes
 33. shipped version bump (#620): a plugin whose shipped files changed since
     the git base (merge-base with REPO_VERSION_BASE / GITHUB_BASE_REF /
     origin/main|main; tolerates no remote and skips clearly without git)
     must have a different plugin.json version (2.0.0 is the release baseline);
     shipped = skills/**, .claude-plugin/** (manifest/icon), README.md, LICENSE,
     QUICKSTART-WINDOWS.md; internal DEVLOG.md, SPEC.md, tests/**, evals/**,
     fixture/** are excluded; tests/test_version_bump.py builds synthetic git
     repos in temp dirs (no bump fails, bump passes, internal-only passes, no
     git skips clearly)
  Python 3.9+ standard library only.
"""
import ast
import filecmp
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import warnings

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PLUGINS = os.path.join(ROOT, "plugins")
SHARED = os.path.join(ROOT, "shared")

# SKILL.md body budget (#330): line ceilings measured over the whole SKILL.md
# (frontmatter + body) after the #284 slimming. The ceilings freeze growth;
# raising one needs a reviewer-approved issue. The total ceiling is separate so
# a new skill cannot silently consume the per-skill headroom.
SKILL_BODY_BUDGET = {
    "media-consolidate": 175,
    "media-convert": 185,
    "media-declutter": 120,
    "media-dedup": 300,
    "media-organize": 260,
    "media-repair": 230,
    "media-sensitive": 260,
}
SKILL_BODY_TOTAL_BUDGET = 1520
# Descriptions were 971/905 chars after #284, close to the 1024 format limit.
# Keep a safety margin so a normal edit cannot silently hit the hard cap.
SKILL_DESCRIPTION_BUDGET = 1000

failures = []


def fail(msg):
    failures.append(msg)


def rel(path):
    return os.path.relpath(path, ROOT)


def check_shared_copies():
    targets_path = os.path.join(SHARED, "targets.json")
    if not os.path.isfile(targets_path):
        fail("missing shared/targets.json")
        return
    with open(targets_path, encoding="utf-8") as fh:
        targets = json.load(fh)
    for name, skills in targets.items():
        if name.startswith("_"):
            continue
        canonical = os.path.join(SHARED, name)
        if not os.path.isfile(canonical):
            fail("missing canonical file shared/%s" % name)
            continue
        for skill in skills:
            copy = os.path.join(PLUGINS, skill, "skills", skill, "scripts", name)
            if not os.path.isfile(copy):
                fail("missing shared copy %s (run: python3 tools/sync_shared.py)" % rel(copy))
            elif not filecmp.cmp(canonical, copy, shallow=False):
                fail("shared copy differs from shared/%s: %s (run: python3 tools/sync_shared.py)"
                     % (name, rel(copy)))
    # orphan copies: a skill ships a file named like a shared canonical without
    # being listed for it in targets.json, so drift there is never checked
    for name, skills in targets.items():
        if name.startswith("_"):
            continue
        for plugin in sorted(os.listdir(PLUGINS)):
            if plugin in skills:
                continue
            copy = os.path.join(PLUGINS, plugin, "skills", plugin, "scripts", name)
            if os.path.isfile(copy):
                fail("orphan shared copy %s not listed in shared/targets.json for %s "
                     "(add it to targets.json, or remove the copy)" % (rel(copy), plugin))


def check_shared_evals():
    """Canonical eval graders (#372): shared/evals/<case>/graders/*.md are synced
    into every destination case in shared/evals/targets.json, with {{skill}}
    rendered to the destination skill. Fails on drift, missing copies, missing
    declared skill-specific extra graders, and undeclared extra graders inside a
    shared case.
    """
    evals_dir = os.path.join(SHARED, "evals")
    targets_path = os.path.join(evals_dir, "targets.json")
    if not os.path.isfile(targets_path):
        fail("missing shared/evals/targets.json")
        return
    try:
        with open(targets_path, encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError) as exc:
        fail("invalid shared/evals/targets.json: %s" % exc)
        return
    cases = {k: v for k, v in data.items() if not k.startswith("_")}
    for case, config in sorted(cases.items()):
        grader_dir = os.path.join(evals_dir, case, "graders")
        if not os.path.isdir(grader_dir):
            fail("missing canonical eval graders folder: shared/evals/%s/graders" % case)
            continue
        canonical_names = sorted(
            name for name in os.listdir(grader_dir)
            if name.endswith(".md") and os.path.isfile(os.path.join(grader_dir, name)))
        if not canonical_names:
            fail("no canonical eval graders in shared/evals/%s/graders" % case)
            continue
        for skill, dest_cases in sorted(config.get("destinations", {}).items()):
            extras = config.get("extra_graders", {}).get(skill, [])
            for dest_case in dest_cases:
                dest_dir = os.path.join(PLUGINS, skill, "evals", dest_case, "graders")
                case_dir = os.path.dirname(dest_dir)
                if not os.path.isdir(case_dir):
                    fail("missing eval case folder for %s: %s" % (skill, rel(case_dir)))
                    continue
                for grader in canonical_names:
                    canonical = os.path.join(grader_dir, grader)
                    dest = os.path.join(dest_dir, grader)
                    expected = open(canonical, "rb").read().replace(
                        b"{{skill}}", skill.encode("utf-8"))
                    if not os.path.isfile(dest):
                        fail("missing shared eval grader %s (run: python3 tools/sync_shared.py)"
                             % rel(dest))
                    elif open(dest, "rb").read() != expected:
                        fail("shared eval grader differs from shared/evals/%s/graders/%s: %s "
                             "(run: python3 tools/sync_shared.py)" % (case, grader, rel(dest)))
                allowed = set(canonical_names) | set(extras)
                if os.path.isdir(dest_dir):
                    for name in sorted(os.listdir(dest_dir)):
                        if name.endswith(".md") and name not in allowed:
                            fail("undeclared grader in shared case %s: %s "
                                 "(remove it or declare it under extra_graders in "
                                 "shared/evals/targets.json)"
                                 % (dest_case, rel(os.path.join(dest_dir, name))))
                for extra in extras:
                    extra_path = os.path.join(dest_dir, extra)
                    if not os.path.isfile(extra_path):
                        fail("missing declared extra grader: %s" % rel(extra_path))


def parse_frontmatter(text):
    """Return dict of top-level scalar keys from the leading YAML frontmatter block."""
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        return None
    end = None
    for i in range(1, len(lines)):
        if lines[i].strip() == "---":
            end = i
            break
    if end is None:
        return None
    result = {}
    key = None
    for line in lines[1:end]:
        if re.match(r"^[A-Za-z_][A-Za-z0-9_-]*\s*:", line):
            key, _, value = line.partition(":")
            key = key.strip()
            result[key] = value.strip()
        elif key and line[:1] in (" ", "\t"):
            # continuation of a multi-line scalar
            result[key] = (result[key] + " " + line.strip()).strip()
    for k, v in list(result.items()):
        if len(v) >= 2 and v[0] == v[-1] and v[0] in "\"'":
            result[k] = v[1:-1]
    return result


def check_skills():
    if not os.path.isdir(PLUGINS):
        fail("missing plugins/ folder")
        return
    found = 0
    for plugin in sorted(os.listdir(PLUGINS)):
        skills_dir = os.path.join(PLUGINS, plugin, "skills")
        if not os.path.isdir(skills_dir):
            continue
        for skill in sorted(os.listdir(skills_dir)):
            skill_md = os.path.join(skills_dir, skill, "SKILL.md")
            if not os.path.isfile(skill_md):
                continue
            found += 1
            with open(skill_md, encoding="utf-8") as fh:
                fm = parse_frontmatter(fh.read())
            if fm is None:
                fail("%s: no YAML frontmatter" % rel(skill_md))
                continue
            name = fm.get("name", "")
            if name != skill:
                fail("%s: frontmatter name %r != folder name %r" % (rel(skill_md), name, skill))
            desc = fm.get("description", "")
            if not desc:
                fail("%s: missing description" % rel(skill_md))
            elif len(desc) > 1024:
                fail("%s: description is %d chars (max 1024)" % (rel(skill_md), len(desc)))
    if found == 0:
        fail("no SKILL.md found under plugins/*/skills/*/")


def check_skill_budgets():
    """SKILL.md body budget (#330): after the #284 slimming the bodies grew
    back without a ceiling. Each skill has a line budget, the sum has a total
    ceiling, and the description keeps a margin below the 1024 format cap.
    Every shipped skill must have an explicit budget entry.
    """
    if not os.path.isdir(PLUGINS):
        return
    total_lines = 0
    for plugin in sorted(os.listdir(PLUGINS)):
        skills_dir = os.path.join(PLUGINS, plugin, "skills")
        if not os.path.isdir(skills_dir):
            continue
        for skill in sorted(os.listdir(skills_dir)):
            skill_md = os.path.join(skills_dir, skill, "SKILL.md")
            if not os.path.isfile(skill_md):
                continue
            with open(skill_md, encoding="utf-8") as fh:
                text = fh.read()
            where = rel(skill_md)
            lines = len(text.splitlines())
            total_lines += lines
            budget = SKILL_BODY_BUDGET.get(skill)
            if budget is None:
                fail("%s: no SKILL.md body budget for skill %r "
                     "(add it to SKILL_BODY_BUDGET in tests/check_repo.py)"
                     % (where, skill))
            elif lines > budget:
                fail("%s: %d lines exceeds the SKILL.md body budget of %d "
                     "(#330: move detail to references/ or raise the budget "
                     "with review)" % (where, lines, budget))
            fm = parse_frontmatter(text)
            desc = (fm.get("description", "") if fm else "")
            if len(desc) > SKILL_DESCRIPTION_BUDGET:
                fail("%s: description is %d chars, over the %d-char budget "
                     "(#330: format hard limit is 1024; shorten it)"
                     % (where, len(desc), SKILL_DESCRIPTION_BUDGET))
    if total_lines > SKILL_BODY_TOTAL_BUDGET:
        fail("SKILL.md bodies total %d lines, over the total budget of %d "
             "(#330: freeze post-#284 growth)" % (total_lines, SKILL_BODY_TOTAL_BUDGET))


def _check_command_block(text, where, skill_context):
    """Copyable-command probes (#246, #298) for one markdown file.

    skill_context (SKILL.md, references/*.md: the agent runs from the skill
    folder): bare `python3 scripts/` without -I, repo-root-relative
    `skills/<skill>/scripts/` paths and `py -I` with POSIX separators fail.
    Plugin READMEs (run from the repo or plugin folder) keep their own paths
    but still require `-I` on every scripts/ python call plus the Windows
    separator rule.
    """
    def lineno(pos):
        return text.count("\n", 0, pos) + 1

    if skill_context:
        bare_res = [r"python3(?!\s+-I)\s+scripts[/\\]"]
    else:
        bare_res = [r"python3(?!\s+-I)\s+(?:\$S/|[A-Za-z0-9_.$~/\\-]*scripts[/\\])"]
    for pat in bare_res:
        for m in re.finditer(pat, text):
            fail("%s:%d: bare `python3` without `-I` (%r) "
                 "(use `python3 -I ...`)" % (where, lineno(m.start()), m.group(0)))
    if skill_context:
        for m in re.finditer(r"skills/[A-Za-z0-9_.-]+/scripts/", text):
            fail("%s:%d: repo-relative script path %r "
                 "(run from the skill folder: `scripts/`)" % (where, lineno(m.start()), m.group(0)))
    for m in re.finditer(r"py -I scripts/", text):
        fail("%s:%d: `py -I scripts/` with `/` separators "
             "(native Windows uses `py -I scripts\\...`; "
             "macOS/Linux uses `python3 -I scripts/...`)" % (where, lineno(m.start())))


def check_skill_commands():
    """Copyable commands (#246, #298): run from the skill folder with the
    interpreter for the OS (`python3 -I` on macOS/Linux, `py -I` on native
    Windows). Fails on bare `python3` scripts/ calls without `-I` isolation
    (SKILL.md, references/*.md and plugin READMEs), repo-root-relative
    `skills/<skill>/scripts/` paths (SKILL.md and references/*.md),
    `py -I` with POSIX separators, and a missing convention note (SKILL.md).
    """
    if not os.path.isdir(PLUGINS):
        return
    for plugin in sorted(os.listdir(PLUGINS)):
        readme = os.path.join(PLUGINS, plugin, "README.md")
        if os.path.isfile(readme):
            with open(readme, encoding="utf-8") as fh:
                _check_command_block(fh.read(), rel(readme), skill_context=False)
        skills_dir = os.path.join(PLUGINS, plugin, "skills")
        if not os.path.isdir(skills_dir):
            continue
        for skill in sorted(os.listdir(skills_dir)):
            skill_md = os.path.join(skills_dir, skill, "SKILL.md")
            if not os.path.isfile(skill_md):
                continue
            with open(skill_md, encoding="utf-8") as fh:
                text = fh.read()
            where = rel(skill_md)
            _check_command_block(text, where, skill_context=True)
            if "this skill's folder" not in text:
                fail("%s: missing command convention "
                     "(run from this skill's folder; `python3 -I` vs `py -I`)" % where)
            ref_dir = os.path.join(skills_dir, skill, "references")
            if os.path.isdir(ref_dir):
                for fn in sorted(os.listdir(ref_dir)):
                    if not fn.endswith(".md"):
                        continue
                    ref_path = os.path.join(ref_dir, fn)
                    with open(ref_path, encoding="utf-8") as fh:
                        _check_command_block(fh.read(), rel(ref_path), skill_context=True)


EXIT_ARTIFACTS = {
    # skill -> machine-readable files the Exit codes section must name: the
    # agent reads one of these (never the raw library) to decide the next step.
    "media-consolidate": ("plan.json",),
    "media-convert": ("summary.txt",),
    "media-declutter": ("plan.json",),
    "media-dedup": ("summary.txt",),
    "media-organize": ("summary.txt",),
    "media-repair": ("stats.json", "diagnose.jsonl"),
    "media-sensitive": ("summary.txt",),
}


def _exit_section(text):
    """The `## Exit codes` section body, or None when the heading is missing."""
    lines = text.splitlines()
    start = None
    for i, line in enumerate(lines):
        if re.match(r"^#{1,6}\s+Exit codes\b", line.strip()):
            start = i
            break
    if start is None:
        return None
    end = len(lines)
    for i in range(start + 1, len(lines)):
        if re.match(r"^#{1,6}\s+", lines[i].strip()):
            end = i
            break
    return "\n".join(lines[start:end])


def _module_int_consts(tree):
    """Module-level NAME = int assignments (incl. tuple form: A, B = 0, 1)."""
    consts = {}
    for node in tree.body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1:
            target, value = node.targets[0], node.value
            if isinstance(target, ast.Name) and isinstance(value, ast.Constant) \
                    and type(value.value) is int:
                consts[target.id] = value.value
            elif isinstance(target, ast.Tuple) and isinstance(value, ast.Tuple) \
                    and len(target.elts) == len(value.elts):
                for t_elt, v_elt in zip(target.elts, value.elts):
                    if isinstance(t_elt, ast.Name) and isinstance(v_elt, ast.Constant) \
                            and type(v_elt.value) is int:
                        consts[t_elt.id] = v_elt.value
    return consts


def _exit_expr_codes(expr, consts):
    """Possible process exit codes of a sys.exit()/SystemExit argument."""
    if isinstance(expr, ast.Constant):
        if type(expr.value) is int:
            return {expr.value}
        if isinstance(expr.value, str):
            return {1}  # sys.exit("message") exits 1
        return set()
    if isinstance(expr, ast.Name):
        return {consts[expr.id]} if expr.id in consts else set()
    if isinstance(expr, ast.IfExp):
        return _exit_expr_codes(expr.body, consts) | _exit_expr_codes(expr.orelse, consts)
    if isinstance(expr, ast.Call):
        func = expr.func
        if isinstance(func, ast.Name) and func.id == "main":
            return set()  # sys.exit(main()): the dispatch, not a code
        return {1}  # sys.exit(str(...)) / f-string / % formatting exits 1
    return {1}  # JoinedStr, BinOp, ... all render a message -> exit 1


def _script_exit_codes(path):
    """Exit codes one skill script can produce (stdlib AST, macOS + Windows safe)."""
    try:
        with open(path, encoding="utf-8") as fh:
            source = fh.read()
        tree = ast.parse(source)
    except (OSError, SyntaxError, ValueError):
        return set()
    consts = _module_int_consts(tree)
    mains = [n for n in tree.body
             if isinstance(n, ast.FunctionDef) and n.name == "main"]
    codes = set()
    if mains:
        codes.add(0)  # falling off main / `return None` is success
        if "argparse" in source:
            codes.add(2)  # argparse usage errors exit 2
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            func = node.func
            if isinstance(func, ast.Attribute) and func.attr == "exit" \
                    and isinstance(func.value, ast.Name) and func.value.id == "sys":
                if node.args:
                    codes |= _exit_expr_codes(node.args[0], consts)
            elif isinstance(func, ast.Attribute) and func.attr == "_exit" \
                    and isinstance(func.value, ast.Name) and func.value.id == "os":
                # only the interrupt path is a documented contract; the other
                # os._exit calls are test-only kill/crash seams (env-gated)
                if len(node.args) == 1 and isinstance(node.args[0], ast.Constant) \
                        and node.args[0].value == 130:
                    codes.add(130)
            elif isinstance(func, ast.Name) and func.id == "die":
                # replace_original.py: die(msg) == 1, die(msg, 2) == 2
                if len(node.args) >= 2 and isinstance(node.args[1], ast.Constant) \
                        and type(node.args[1].value) is int:
                    codes.add(node.args[1].value)
                elif node.args:
                    codes.add(1)
        elif isinstance(node, ast.Raise) and isinstance(node.exc, ast.Call):
            func = node.exc.func
            name = func.id if isinstance(func, ast.Name) \
                else (func.attr if isinstance(func, ast.Attribute) else "")
            if name == "SystemExit":
                if node.exc.args:
                    codes |= _exit_expr_codes(node.exc.args[0], consts)
                else:
                    codes.add(0)
    for main in mains:
        for node in ast.walk(main):
            if isinstance(node, ast.Return) and node.value is not None:
                value = node.value
                if isinstance(value, ast.Constant) and type(value.value) is int:
                    codes.add(value.value)
                elif isinstance(value, ast.Name) and value.id in consts:
                    codes.add(consts[value.id])
                elif isinstance(value, ast.IfExp):
                    codes |= _exit_expr_codes(value.body, consts) \
                        | _exit_expr_codes(value.orelse, consts)
    return codes


EXIT_CODE_NAMES = ("rc", "returncode", "exit_code", "exitcode", "return_code")


def _is_exit_code_expr(node):
    """True for an expression that holds a process exit code in tests."""
    if isinstance(node, ast.Attribute):
        return node.attr.lower() in ("returncode", "exit_code", "exitcode", "return_code")
    if isinstance(node, ast.Name):
        low = node.id.lower()
        return low in EXIT_CODE_NAMES or re.fullmatch(r"rc\d*", low) is not None
    return False


def _test_exit_codes(tests_dir):
    """Exit codes asserted by behaviour tests in a plugin's tests/ folder.

    Only exact assertions on a literal code count (Compare == / assertEqual),
    so a documented code is covered only when a test actually produces that
    code and checks it. This is the minimum semantic contract of #330: the
    old set comparison let a documented code with no behaviour test pass.
    """
    found = set()
    if not os.path.isdir(tests_dir):
        return found
    for dirpath, dirnames, filenames in os.walk(tests_dir):
        dirnames[:] = sorted(d for d in dirnames if d != "__pycache__")
        for fn in sorted(filenames):
            if not fn.endswith(".py"):
                continue
            path = os.path.join(dirpath, fn)
            try:
                with open(path, encoding="utf-8") as fh:
                    source = fh.read()
                with warnings.catch_warnings():
                    warnings.simplefilter("ignore", SyntaxWarning)
                    tree = ast.parse(source)
            except (OSError, SyntaxError, ValueError):
                continue
            for node in ast.walk(tree):
                if isinstance(node, ast.Compare):
                    operands = [node.left] + list(node.comparators)
                    for op, left, right in zip(node.ops, operands, operands[1:]):
                        if not isinstance(op, ast.Eq):
                            continue
                        for expr, lit in ((left, right), (right, left)):
                            if (_is_exit_code_expr(expr)
                                    and isinstance(lit, ast.Constant)
                                    and type(lit.value) is int):
                                found.add(lit.value)
                elif (isinstance(node, ast.Call)
                      and isinstance(node.func, ast.Attribute)
                      and node.func.attr == "assertEqual"
                      and len(node.args) >= 2):
                    for expr, lit in ((node.args[0], node.args[1]),
                                      (node.args[1], node.args[0])):
                        if (_is_exit_code_expr(expr)
                                and isinstance(lit, ast.Constant)
                                and type(lit.value) is int):
                            found.add(lit.value)
    return found


def check_exit_codes():
    """SKILL.md exit-code tables (#249, #330): every skill documents `## Exit codes`
    with one table row per code, the documented set equals the codes the
    skill's scripts can actually produce (sys.exit/os._exit/SystemExit/main
    returns; message exits count as 1; test-only crash seams excluded), and
    every documented code has a behaviour test in the plugin tests that
    produces it (exact `returncode`/`rc` == N assertion). The section must
    also name the machine-readable file to read next (summary.txt /
    stats.json / diagnose.jsonl / plan.json)."""
    if not os.path.isdir(PLUGINS):
        return
    for plugin in sorted(os.listdir(PLUGINS)):
        skills_dir = os.path.join(PLUGINS, plugin, "skills")
        if not os.path.isdir(skills_dir):
            continue
        for skill in sorted(os.listdir(skills_dir)):
            skill_dir = os.path.join(skills_dir, skill)
            skill_md = os.path.join(skill_dir, "SKILL.md")
            if not os.path.isfile(skill_md):
                continue
            with open(skill_md, encoding="utf-8") as fh:
                text = fh.read()
            where = rel(skill_md)
            section = _exit_section(text)
            if section is None:
                fail("%s: missing `## Exit codes` section with a code table "
                     "(#249: one row per exit code, `| <code> | ... |`)" % where)
                continue
            documented = set()
            for line in section.splitlines():
                m = re.match(r"^\s*\|\s*(\d{1,3})\s*\|", line)
                if m:
                    documented.add(int(m.group(1)))
            if not documented:
                fail("%s: `## Exit codes` has no code table "
                     "(#249: one row per exit code, `| <code> | ... |`)" % where)
                continue
            scripts_dir = os.path.join(skill_dir, "scripts")
            used = set()
            if os.path.isdir(scripts_dir):
                for fn in sorted(os.listdir(scripts_dir)):
                    if fn.endswith(".py"):
                        used |= _script_exit_codes(os.path.join(scripts_dir, fn))
            if used != documented:
                fail("%s: documented exit codes %s != codes used in scripts/ %s "
                     "(#249: keep the table generated from the code)"
                     % (where, sorted(documented), sorted(used)))
            tested = _test_exit_codes(os.path.join(PLUGINS, plugin, "tests"))
            missing = sorted(documented - tested)
            if missing:
                fail("%s: documented exit code(s) %s have no behaviour test "
                     "that produces them (#330: assert returncode/rc == N in "
                     "tests/)" % (where, missing))
            want = EXIT_ARTIFACTS.get(skill, ("plan.json",))
            if not any(artifact in section for artifact in want):
                fail("%s: `## Exit codes` names no machine-readable next step "
                     "(#249: say which of %s to read next)" % (where, "/".join(want)))


def marketplace_plugins():
    path = os.path.join(ROOT, ".claude-plugin", "marketplace.json")
    with open(path, encoding="utf-8") as fh:
        data = json.load(fh)
    return [p["name"] for p in data.get("plugins", [])]


def readme_plugins():
    names = []
    row = re.compile(r"^\|\s*\[([^\]]+)\]\(plugins/([^)/]+)\)\s*\|")
    with open(os.path.join(ROOT, "README.md"), encoding="utf-8") as fh:
        for line in fh:
            m = row.match(line)
            if m:
                if m.group(1) != m.group(2):
                    fail("README.md catalog row: link text %r != plugin folder %r" % (m.group(1), m.group(2)))
                names.append(m.group(2))
    return names


def folder_plugins():
    # only real plugins (ignored leftovers such as __pycache__-only folders do not count)
    return sorted(d for d in os.listdir(PLUGINS)
                  if os.path.isfile(os.path.join(PLUGINS, d, ".claude-plugin", "plugin.json")))


def orphan_plugin_folders(plugins_dir=PLUGINS):
    """Plugin folders that ship skills (skills/*/SKILL.md) but have no
    .claude-plugin/plugin.json: folder_plugins() and the catalog checks would
    silently ignore them."""
    orphans = []
    if not os.path.isdir(plugins_dir):
        return orphans
    for plugin in sorted(os.listdir(plugins_dir)):
        skills_dir = os.path.join(plugins_dir, plugin, "skills")
        if not os.path.isdir(skills_dir):
            continue
        has_skill = any(os.path.isfile(os.path.join(skills_dir, s, "SKILL.md"))
                        for s in os.listdir(skills_dir))
        if has_skill and not os.path.isfile(
                os.path.join(plugins_dir, plugin, ".claude-plugin", "plugin.json")):
            orphans.append(plugin)
    return orphans


def check_catalogs():
    market = sorted(marketplace_plugins())
    readme = sorted(readme_plugins())
    folders = folder_plugins()
    for orphan in orphan_plugin_folders():
        fail("plugins/%s has skills/*/SKILL.md but no .claude-plugin/plugin.json "
             "(add the plugin manifest + catalog rows, or remove the folder)" % orphan)
    if not readme:
        fail("README.md catalog table has no plugin rows")
    if market != readme:
        fail("marketplace.json plugins %s != README catalog %s" % (market, readme))
    if market != folders:
        fail("marketplace.json plugins %s != plugins/ folders %s" % (market, folders))
    if readme != folders:
        fail("README catalog %s != plugins/ folders %s" % (readme, folders))


def check_doctor():
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import test_doctor
    for msg in test_doctor.run_all():
        fail(msg)


def check_shared_cache():
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import test_shared_cache
    for msg in test_shared_cache.run_all():
        fail(msg)


def check_incremental_state():
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import test_incremental_state
    for msg in test_incremental_state.run_all():
        fail(msg)


def check_review_ui():
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import test_review_ui
    for msg in test_review_ui.run_all():
        fail(msg)


def check_install():
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import test_install
    for msg in test_install.run_all():
        fail(msg)


def check_install_docs():
    """README versions == plugin.json; every plugin README has the marketplace install line."""
    with open(os.path.join(ROOT, "README.md"), encoding="utf-8") as fh:
        readme = fh.read()
    for name in folder_plugins():
        with open(os.path.join(PLUGINS, name, ".claude-plugin", "plugin.json"), encoding="utf-8") as fh:
            version = json.load(fh).get("version")
        row = [l for l in readme.splitlines() if l.startswith("| [%s](" % name)]
        if not row or not re.search(r"\|\s*%s\b[^|]*\|\s*$" % re.escape(str(version)), row[0]):
            fail("README.md catalog row for %s does not start its status with plugin.json version %s"
                 % (name, version))
        line = "/plugin install %s --marketplace romualdoag/romualdoag-public-skills" % name
        with open(os.path.join(PLUGINS, name, "README.md"), encoding="utf-8") as fh:
            if line not in fh.read():
                fail("plugins/%s/README.md lacks install line: %s" % (name, line))


RELEASE_PLUGINS = (
    "media-repair", "media-dedup", "media-organize", "media-convert",
    "media-sensitive", "media-consolidate", "media-declutter",
)


def check_release_packaging():
    """Release packaging contract (#374, #427, #449): public author handle (no e-mail),
    aligned versions (plugin.json == marketplace.json == SKILL.md metadata ==
    script VERSION constants), a synthetic square PNG icon for each packaged
    plugin, and a single release version with a matching CHANGELOG entry."""
    import struct
    marketplace_path = os.path.join(ROOT, ".claude-plugin", "marketplace.json")
    try:
        with open(marketplace_path, encoding="utf-8") as fh:
            entries = {p.get("name"): p for p in json.load(fh).get("plugins", [])}
    except (OSError, ValueError) as exc:
        fail("cannot read marketplace.json (%s)" % exc)
        entries = {}
    changelog_path = os.path.join(ROOT, "CHANGELOG.md")
    try:
        with open(changelog_path, encoding="utf-8") as fh:
            changelog = fh.read()
    except OSError:
        fail("missing CHANGELOG.md (release notes)")
        changelog = ""
    release_versions = {}
    for name in folder_plugins():
        manifest_path = os.path.join(PLUGINS, name, ".claude-plugin", "plugin.json")
        with open(manifest_path, encoding="utf-8") as fh:
            manifest = json.load(fh)
        version = manifest.get("version")
        author = manifest.get("author")
        if not isinstance(author, dict) or not str(author.get("name", "")).strip():
            fail("%s: author.name is missing (use the public GitHub handle)"
                 % rel(manifest_path))
        else:
            if author.get("email") or "@" in str(author.get("name", "")):
                fail("%s: author must not carry an e-mail address"
                     % rel(manifest_path))
            if not re.fullmatch(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})",
                                str(author.get("name", "")).strip()):
                fail("%s: author.name %r is not a GitHub handle"
                     % (rel(manifest_path), author.get("name")))
        entry = entries.get(name)
        if entry is None:
            fail("marketplace.json has no entry for %s" % name)
        elif entry.get("version") != version:
            fail("marketplace.json %s version %r != plugin.json %r"
                 % (name, entry.get("version"), version))
        skill_md = os.path.join(PLUGINS, name, "skills", name, "SKILL.md")
        try:
            with open(skill_md, encoding="utf-8") as fh:
                frontmatter = parse_frontmatter(fh.read()) or {}
        except OSError as exc:
            fail("cannot read %s (%s)" % (rel(skill_md), exc))
            frontmatter = {}
        meta = re.search(r"\bversion:\s*[\"']?([^\s\"']+)",
                         frontmatter.get("metadata", ""))
        if not meta or meta.group(1) != version:
            fail("%s: SKILL.md metadata version %r != plugin.json %r"
                 % (rel(skill_md), meta.group(1) if meta else None, version))
        scripts_dir = os.path.join(PLUGINS, name, "skills", name, "scripts")
        if os.path.isdir(scripts_dir):
            for fname in sorted(os.listdir(scripts_dir)):
                if not fname.endswith(".py"):
                    continue
                script_path = os.path.join(scripts_dir, fname)
                with open(script_path, encoding="utf-8") as fh:
                    script = fh.read()
                sv = re.search(r"(?m)^VERSION\s*=\s*[\"']([^\"']+)[\"']", script)
                if sv and sv.group(1) != version:
                    fail("%s: VERSION %r != plugin.json %r"
                         % (rel(script_path), sv.group(1), version))
        icon = os.path.join(PLUGINS, name, ".claude-plugin", "icon.png")
        if name in RELEASE_PLUGINS and not os.path.isfile(icon):
            fail("plugin %s is missing .claude-plugin/icon.png" % name)
        if os.path.isfile(icon):
            try:
                with open(icon, "rb") as fh:
                    header = fh.read(24)
                if header[:8] != b"\x89PNG\r\n\x1a\n" or header[12:16] != b"IHDR":
                    fail("%s: icon is not a PNG" % rel(icon))
                else:
                    width, height = struct.unpack(">II", header[16:24])
                    if width != height or not 512 <= width <= 2048:
                        fail("%s: icon must be square 512-2048 px (got %dx%d)"
                             % (rel(icon), width, height))
                if os.path.getsize(icon) > 2 * 1024 * 1024:
                    fail("%s: icon is over 2 MB" % rel(icon))
            except OSError as exc:
                fail("%s: cannot read icon (%s)" % (rel(icon), exc))
        if name in RELEASE_PLUGINS:
            release_versions[name] = version
    missing = sorted(set(RELEASE_PLUGINS) - set(release_versions))
    if missing:
        fail("release plugins missing from plugins/: %s" % ", ".join(missing))
    distinct = sorted(set(str(v) for v in release_versions.values()))
    if len(distinct) > 1:
        fail("release plugins do not share one release version: %s"
             % ", ".join("%s=%s" % kv for kv in sorted(release_versions.items())))
    for version in distinct:
        if changelog and not re.search(r"(?m)^## \[%s\]" % re.escape(version),
                                       changelog):
            fail("CHANGELOG.md has no '## [%s]' section for the release" % version)


VERSION_BUMP_ENV = "REPO_VERSION_BASE"  # override for CI/local (#620)
SHIPPED_PLUGIN_FILES = ("README.md", "LICENSE", "QUICKSTART-WINDOWS.md")
SHIPPED_PLUGIN_DIRS = ("skills/", ".claude-plugin/")
# Internal by design (documented in README.md + tests/ci/README.md): DEVLOG.md,
# SPEC.md, tests/**, evals/**, fixture/** never ship as installed skill logic.


def shipped_plugin_of(rel_path):
    """Return the plugin name when `rel_path` is one of its shipped files (#620).

    Shipped (what a user installs/reads with the plugin): plugins/<p>/skills/**,
    plugins/<p>/.claude-plugin/** (plugin.json + icon), plugins/<p>/README.md,
    plugins/<p>/LICENSE and plugins/<p>/QUICKSTART-WINDOWS.md. Repository-only
    files (DEVLOG.md, SPEC.md, tests/**, evals/**, fixture/**) are not shipped.
    """
    path = str(rel_path).replace("\\", "/")
    if path.startswith("./"):
        path = path[2:]
    parts = path.split("/")
    if len(parts) < 3 or parts[0] != "plugins":
        return None
    plugin = parts[1]
    rest = "/".join(parts[2:])
    if rest.startswith(SHIPPED_PLUGIN_DIRS) or rest in SHIPPED_PLUGIN_FILES:
        return plugin
    return None


def _git_run(root, args):
    env = dict(os.environ)
    for key in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE"):
        env.pop(key, None)
    try:
        proc = subprocess.run(["git", "-C", root] + list(args), capture_output=True,
                              text=True, env=env)
    except OSError as exc:
        return None, str(exc)
    return proc, None


def version_bump_findings(root=None, env=None):
    """Return (failures, skip_note) for the shipped-file version bump rule (#620).

    Compares working tree + untracked files against the git base (merge-base
    with REPO_VERSION_BASE, GITHUB_BASE_REF, then origin/main|main|origin/master|
    master). A plugin whose shipped files changed must have a different
    plugin.json version than at the base (2.0.0 is the reference baseline; all
    six plugins share one release version and check_release_packaging keeps
    marketplace/SKILL metadata/script VERSION/README/CHANGELOG in sync).
    No git repository or no resolvable base -> (failures=[], clear SKIP note);
    an explicit REPO_VERSION_BASE that does not resolve is a failure.
    """
    root = root or ROOT
    vars_ = os.environ if env is None else env
    problems = []
    if not shutil.which("git"):
        return [], ("SKIP: version bump check: git not found "
                    "(install git or set REPO_VERSION_BASE where git exists)")
    probe, err = _git_run(root, ["rev-parse", "--git-dir"])
    if probe is None:
        return [], "SKIP: version bump check: cannot run git (%s)" % err
    if probe.returncode != 0:
        return [], ("SKIP: version bump check: not a git repository "
                    "(set REPO_VERSION_BASE=<ref> to override)")
    explicit = (vars_.get(VERSION_BUMP_ENV) or "").strip()
    if explicit:
        probe, _err = _git_run(root, ["rev-parse", "--verify", "--quiet",
                                      explicit + "^{commit}"])
        if probe is None or probe.returncode != 0:
            return ["version bump check: %s=%r does not resolve to a git commit"
                    % (VERSION_BUMP_ENV, explicit)], None
        base_ref = explicit
    else:
        candidates = []
        gh_base = (vars_.get("GITHUB_BASE_REF") or "").strip()
        if gh_base:
            candidates += ["origin/" + gh_base, gh_base]
        candidates += ["origin/main", "main", "origin/master", "master"]
        base_ref = None
        for cand in candidates:
            probe, _err = _git_run(root, ["rev-parse", "--verify", "--quiet",
                                          cand + "^{commit}"])
            if probe is not None and probe.returncode == 0:
                base_ref = cand
                break
        if base_ref is None:
            return [], ("SKIP: version bump check: no base ref found (tried %s); "
                        "set %s=<ref> to enable"
                        % (", ".join(candidates), VERSION_BUMP_ENV))
    probe, _err = _git_run(root, ["merge-base", "HEAD", base_ref])
    if probe is None or probe.returncode != 0 or not probe.stdout.strip():
        return [], ("SKIP: version bump check: no merge-base between HEAD and %s "
                    "(shallow clone? set %s=<commit>)" % (base_ref, VERSION_BUMP_ENV))
    merge_base = probe.stdout.strip().splitlines()[0].strip()
    changed = set()
    probe, err = _git_run(root, ["diff", "--name-only", "-z", merge_base, "--", "plugins"])
    if probe is None or probe.returncode != 0:
        detail = (probe.stderr if probe is not None else err) or "unknown error"
        return ["version bump check: git diff failed (%s)" % detail.strip()], None
    changed.update(p for p in probe.stdout.split("\0") if p.strip())
    # untracked shipped files count too (local runs before `git add`/commit)
    probe, _err = _git_run(root, ["ls-files", "--others", "--exclude-standard",
                                  "-z", "--", "plugins"])
    if probe is not None and probe.returncode == 0:
        changed.update(p for p in probe.stdout.split("\0") if p.strip())
    by_plugin = {}
    for path in sorted(changed):
        plugin = shipped_plugin_of(path)
        if plugin:
            by_plugin.setdefault(plugin, []).append(path)
    for plugin in sorted(by_plugin):
        manifest_rel = "plugins/%s/.claude-plugin/plugin.json" % plugin
        manifest_path = os.path.join(root, *manifest_rel.split("/"))
        try:
            with open(manifest_path, encoding="utf-8") as fh:
                head = json.load(fh)
        except (OSError, ValueError) as exc:
            problems.append("version bump check: %s: cannot read plugin.json (%s)"
                            % (manifest_rel, exc))
            continue
        head_version = head.get("version")
        if not isinstance(head_version, str) or not head_version.strip():
            problems.append("version bump check: %s: missing version" % manifest_rel)
            continue
        probe, _err = _git_run(root, ["show", "%s:%s" % (merge_base, manifest_rel)])
        if probe is None or probe.returncode != 0:
            continue  # brand-new plugin: no baseline version to bump yet
        try:
            base = json.loads(probe.stdout)
            base_version = base.get("version")
        except ValueError:
            continue
        if not isinstance(base_version, str) or not base_version.strip():
            continue
        if head_version == base_version:
            files = by_plugin[plugin]
            shown = ", ".join(files[:4]) + (", ..." if len(files) > 4 else "")
            problems.append(
                "version bump check: plugins/%s changed shipped file(s) [%s] without "
                "a version bump (plugin.json still %s); bump the version in plugin.json "
                "+ marketplace.json + SKILL.md metadata + README status + CHANGELOG "
                "(all six plugins share one release version)"
                % (plugin, shown, head_version))
    return problems, None


def check_version_bump():
    """#620: shipped plugin file changed since base without a version bump."""
    problems, note = version_bump_findings()
    if note:
        print(note)
    for msg in problems:
        fail(msg)


def check_version_bump_self_test():
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import test_version_bump
    for msg in test_version_bump.run_all():
        fail(msg)


def check_closed_card_api_surface():
    """Pinned public API of closed cards (GPUMEM-RESTORE #286): a reconcile
    merge must never silently drop a shipped card's symbols again (#253
    reverted S-GPUMEM #223/#224: InferenceGate, build_session_providers,
    parse_gpu_mem_limit, cuda_provider_options, _guarded_run,
    --gpu-concurrency, --gpu-mem-limit, gpumem_tests). Fails on the
    pre-restore code by behaviour (imports fail / flags exit 2 / the CPU
    retry does not happen), not by grepping for names.

    The suite pin is behavioural too (#331): it is not enough for
    `def gpumem_tests` to exist - the function must be CALLED as a direct
    statement of run()'s body and run() must be called from main().
    Removing the call at run_tests.py:2574 would otherwise drop all 25 GPU
    checks while this guard stayed green.
    """
    repo = ROOT
    sens = os.path.join(PLUGINS, "media-sensitive", "skills",
                        "media-sensitive", "scripts")
    pins = {
        # card 223: classify.py entry points exercised by gpumem_tests
        "classify:InferenceGate": os.path.join(sens, "classify.py"),
        "classify:parse_gpu_mem_limit": os.path.join(sens, "classify.py"),
        "classify:cuda_provider_options": os.path.join(sens, "classify.py"),
        "classify:build_session_providers": os.path.join(sens, "classify.py"),
        "classify:RealBackend._guarded_run": os.path.join(sens, "classify.py"),
        # card 223: scan.py CLI flags (argparse exits 2 when missing)
        "scan:--gpu-concurrency": os.path.join(sens, "scan.py"),
        "scan:--gpu-mem-limit": os.path.join(sens, "scan.py"),
        # card 223: plugin suite covers the card
        "suite:gpumem_tests": os.path.join(PLUGINS, "media-sensitive",
                                           "tests", "run_tests.py"),
    }
    sys.path.insert(0, sens)
    try:
        import classify as cl  # noqa: N811
    except Exception as exc:
        for name in pins:
            if name.startswith("classify:"):
                fail("closed-card API %s missing: cannot import classify (%s)" % (name, exc))
        cl = None
    if cl is not None:
        for sym in ("InferenceGate", "parse_gpu_mem_limit",
                    "cuda_provider_options", "build_session_providers"):
            if not callable(getattr(cl, sym, None)):
                fail("closed-card API classify:%s missing (card #223 reverted?)" % sym)
        try:
            cl.parse_gpu_mem_limit("bogus")
            fail("closed-card API classify:parse_gpu_mem_limit accepts 'bogus' (must raise ValueError)")
        except ValueError:
            pass
        except Exception as exc:
            fail("closed-card API classify:parse_gpu_mem_limit raised %r, not ValueError" % exc)
        # #286/#331: _guarded_run is the CUDA-error tolerance pin. Pin it by
        # behaviour: a GPU session.run raising must retry on the CPU session,
        # latch the backend to CPU and warn, not propagate the CUDA error.
        guarded = getattr(getattr(cl, "RealBackend", None), "_guarded_run", None)
        if not callable(guarded):
            fail("closed-card API classify:RealBackend._guarded_run missing "
                 "(card #223 reverted?)")
        else:
            import contextlib
            import io
            import threading

            class _Input(object):
                name = "in"

            class _BoomSess(object):
                def get_inputs(self):
                    return [_Input()]

                def run(self, names, feed):
                    raise RuntimeError("CUDA failure 700: an illegal memory access")

            class _CpuSess(object):
                def run(self, names, feed):
                    return [[0.25]]

            backend = cl.RealBackend.__new__(cl.RealBackend)
            backend.gpu_used = "cuda"
            backend._cpu_latched = False
            backend._latch_lock = threading.Lock()
            backend._gate = cl.InferenceGate(1)
            err = io.StringIO()
            try:
                with contextlib.redirect_stderr(err):
                    out = backend._guarded_run(_BoomSess(), _CpuSess(),
                                               {"in": [0.0]}, "detector")
            except Exception as exc:
                fail("closed-card API classify:RealBackend._guarded_run raised %r "
                     "instead of retrying on CPU (CUDA-error tolerance lost)" % exc)
            else:
                if out != [0.25] or not backend._cpu_latched \
                        or "CPU" not in err.getvalue():
                    fail("closed-card API classify:RealBackend._guarded_run did not "
                         "retry on CPU + latch + warn (out=%r latched=%r stderr=%r)"
                         % (out, backend._cpu_latched, err.getvalue()[:200]))
    import subprocess
    for flag in ("--gpu-concurrency", "--gpu-mem-limit"):
        r = subprocess.run([sys.executable, "-I", os.path.join(sens, "scan.py"),
                            "--help"], capture_output=True, text=True, timeout=120)
        if flag not in (r.stdout or ""):
            fail("closed-card API scan:%s missing from scan.py --help (card #223 reverted?)" % flag)
    run_tests = os.path.join(PLUGINS, "media-sensitive", "tests", "run_tests.py")
    try:
        with open(run_tests, encoding="utf-8") as fh:
            suite = fh.read()
    except OSError as exc:
        fail("cannot read run_tests.py: %s" % exc)
        suite = ""
    tree = None
    if suite:
        try:
            tree = ast.parse(suite)
        except SyntaxError as exc:
            fail("cannot parse media-sensitive tests/run_tests.py: %s" % exc)
    if tree is not None:
        funcs = {n.name: n for n in tree.body if isinstance(n, ast.FunctionDef)}
        if "gpumem_tests" not in funcs:
            fail("closed-card API suite:gpumem_tests missing from run_tests.py (card #223 reverted?)")
        else:
            # the call must be a direct top-of-body statement of run(), not a
            # dead branch or a nested helper: removing it must break this guard
            run_fn = funcs.get("run")
            called = False
            if run_fn is not None:
                for stmt in run_fn.body:
                    if isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Call) \
                            and isinstance(stmt.value.func, ast.Name) \
                            and stmt.value.func.id == "gpumem_tests":
                        called = True
            if not called:
                fail("closed-card API suite:gpumem_tests is defined but never called "
                     "from run() in run_tests.py (the 25 GPU checks silently stop "
                     "running; card #223/#286 reverted?)")
            main_fn = funcs.get("main")
            if main_fn is None or not any(
                    isinstance(n, ast.Call) and isinstance(n.func, ast.Name)
                    and n.func.id == "run" for n in ast.walk(main_fn)):
                fail("closed-card API suite:gpumem_tests is unreachable: main() in "
                     "run_tests.py does not call run() (card #223/#286 reverted?)")


def check_evals_ci_gate():
    """EVALS-CI-GATE (#312, spec section 6): PR CI runs every eval suite check.sh.

    Fails when a plugin with evals/ lacks check.sh, when tests.yml has no
    evals-check job on ubuntu/macos/windows wired to tests/ci/evals-gate.sh,
    when ci-gate does not aggregate it, when the runner accepts an empty tree
    or does not propagate a failing check.sh (synthetic fixture), or when the
    real six suites fail through the gate.
    """
    import shutil
    import subprocess
    import tempfile

    if os.path.isdir(PLUGINS):
        for plugin in sorted(os.listdir(PLUGINS)):
            evals = os.path.join(PLUGINS, plugin, "evals")
            if os.path.isdir(evals) and not os.path.isfile(os.path.join(evals, "check.sh")):
                fail("plugins/%s/evals exists without check.sh (the PR gate)" % plugin)

    gate_rel = "tests/ci/evals-gate.sh"
    gate = os.path.join(ROOT, "tests", "ci", "evals-gate.sh")
    if not os.path.isfile(gate):
        fail("missing %s (runs every plugins/*/evals/check.sh in PR CI)" % gate_rel)
        return

    wf_rel = ".github/workflows/tests.yml"
    try:
        with open(os.path.join(ROOT, ".github", "workflows", "tests.yml"), encoding="utf-8") as fh:
            text = fh.read()
    except OSError:
        fail("missing %s" % wf_rel)
        return

    def job_block(name):
        m = re.search(r"(?m)^  %s:\s*$" % re.escape(name), text)
        if not m:
            return None
        rest = text[m.end():]
        nxt = re.search(r"(?m)^  [A-Za-z0-9_-]+:\s*$", rest)
        return rest[:nxt.start()] if nxt else rest

    evals_job = job_block("evals-check")
    if evals_job is None:
        fail("%s: missing evals-check job for plugins/*/evals/check.sh" % wf_rel)
    else:
        for runner in ("ubuntu-latest", "macos-latest", "windows-latest"):
            if runner not in evals_job:
                fail("%s: evals-check must run on %s" % (wf_rel, runner))
        if "tests/ci/evals-gate.sh" not in evals_job:
            fail("%s: evals-check does not run tests/ci/evals-gate.sh" % wf_rel)
    gate_job = job_block("gate")
    if gate_job is None or "evals-check" not in gate_job:
        fail("%s: ci-gate (job gate) must aggregate evals-check" % wf_rel)

    bash = shutil.which("bash") or "bash"
    tmp = tempfile.mkdtemp(prefix="evals-gate-check-")
    try:
        os.makedirs(os.path.join(tmp, "tests", "ci"))
        shutil.copyfile(gate, os.path.join(tmp, "tests", "ci", "evals-gate.sh"))

        def run_gate(cwd):
            proc = subprocess.run([bash, "tests/ci/evals-gate.sh"], cwd=cwd,
                                  stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                  universal_newlines=True, timeout=120)
            return proc.returncode, proc.stdout or ""

        rc, out = run_gate(tmp)
        if rc == 0:
            fail("evals-gate.sh exits 0 with no eval suites (must fail closed)")
        check = os.path.join(tmp, "plugins", "fixture", "evals", "check.sh")
        os.makedirs(os.path.dirname(check))
        with open(check, "w", encoding="utf-8", newline="\n") as fh:
            fh.write("#!/usr/bin/env bash\necho 'check.sh (fixture): ok'\nexit 0\n")
        rc, out = run_gate(tmp)
        if rc != 0 or "fixture" not in out:
            fail("evals-gate.sh must run a passing check.sh: rc=%s out=%r" % (rc, out[-300:]))
        with open(check, "w", encoding="utf-8", newline="\n") as fh:
            fh.write("#!/usr/bin/env bash\necho 'check.sh (fixture): broken'\nexit 1\n")
        rc, out = run_gate(tmp)
        if rc == 0:
            fail("evals-gate.sh must propagate a failing check.sh (exited 0)")
        elif "fixture" not in out:
            fail("evals-gate.sh failure output does not name the suite: %r" % out[-300:])
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    rc, out = run_gate(ROOT)
    if rc != 0:
        tail = "\n".join(out.strip().splitlines()[-3:])
        fail("evals check.sh gate failed: %s" % (tail or ("exit %d" % rc)))


def check_ci_label_events():
    """CI-LABEL-UNLABEL (#499): removing the ci-full label must re-run the workflow.

    tests.yml documents that adding/removing ci-full recomputes the scope, so
    pull_request.types must include both `labeled` and `unlabeled`: the default
    PR types omit label events, and removing the label would otherwise leave
    the previous full-scope run as the latest status. Parses the
    on.pull_request block of tests.yml.
    """
    where = ".github/workflows/tests.yml"
    path = os.path.join(ROOT, ".github", "workflows", "tests.yml")
    try:
        with open(path, encoding="utf-8") as fh:
            text = fh.read()
    except OSError as exc:
        fail("missing or unreadable %s (%s)" % (where, exc))
        return
    m = re.search(r"(?m)^  pull_request:\s*(?:#.*)?$", text)
    if not m:
        fail("%s: no pull_request trigger (removing ci-full cannot re-run)" % where)
        return
    rest = text[m.end():]
    nxt = re.search(r"(?m)^(?:  [A-Za-z_][A-Za-z0-9_-]*:|[A-Za-z_])", rest)
    block = rest[:nxt.start()] if nxt else rest
    tm = re.search(r"(?m)^    types:\s*(.*)$", block)
    kinds = []
    if tm:
        value = tm.group(1).split("#", 1)[0].strip()
        if value.startswith("["):
            kinds = [x.strip().strip("'\"")
                     for x in value.strip("[]").split(",") if x.strip()]
        elif value:
            kinds = [value.strip("'\"")]
        else:
            for line in block[tm.end():].splitlines():
                bm = re.match(r"^\s{6}-\s*['\"]?([A-Za-z0-9_-]+)", line)
                if bm:
                    kinds.append(bm.group(1))
                elif line.strip() and not line.lstrip().startswith("#"):
                    break
    if not kinds:
        fail("%s: pull_request.types missing/empty; the default types omit label "
             "events (need labeled and unlabeled)" % where)
        return
    for event in ("labeled", "unlabeled"):
        if event not in kinds:
            fail("%s: pull_request.types lacks %r (adding/removing ci-full would "
                 "not re-run the workflow): %r" % (where, event, kinds))


def _workflow_top_block(text, key):
    """Return the indented block under the top-level `key:` line, or None."""
    lines = text.splitlines()
    for i, line in enumerate(lines):
        if re.match(r"^%s:\s*(?:#.*)?$" % re.escape(key), line):
            body = []
            for nxt in lines[i + 1:]:
                if nxt.strip() and not nxt.startswith((" ", "\t")):
                    break
                body.append(nxt)
            return "\n".join(body)
    return None


def _workflow_pushes_main(text):
    """True when the workflow triggers on push to main (or every branch)."""
    block = _workflow_top_block(text, "on")
    if block is None:
        return False
    m = re.search(r"(?m)^  push:\s*(?:#.*)?$", block)
    if not m:
        return False
    rest = block[m.end():]
    nxt = re.search(r"(?m)^  [A-Za-z_][A-Za-z0-9_-]*:", rest)
    sub = rest[:nxt.start()] if nxt else rest
    bm = re.search(r"(?m)^\s+branches:\s*(.*)$", sub)
    if not bm:
        return True
    value = bm.group(1).split("#", 1)[0].strip()
    if value.startswith("["):
        branches = [x.strip().strip("'\"")
                    for x in value.strip("[]").split(",") if x.strip()]
    elif value:
        branches = [value.strip("'\"")]
    else:
        branches = []
        for line in sub[bm.end():].splitlines():
            mm = re.match(r"^\s+-\s*['\"]?([^'\"\s#]+)", line)
            if mm:
                branches.append(mm.group(1))
            elif line.strip() and not line.lstrip().startswith("#"):
                break
    return "main" in branches or "*" in branches


def _workflow_concurrency(text):
    """Return (group, cancel-in-progress) strings from top-level concurrency."""
    block = _workflow_top_block(text, "concurrency")
    if block is None:
        return None
    group = cancel = None
    for line in block.splitlines():
        gm = re.match(r"^\s+group:\s*(.*?)\s*$", line)
        if gm:
            group = gm.group(1).split(" #", 1)[0].strip()
        cm = re.match(r"^\s+cancel-in-progress:\s*(.*?)\s*$", line)
        if cm:
            cancel = cm.group(1).split(" #", 1)[0].strip()
    if group is not None:
        group = group.strip("'\"")
    if cancel is not None:
        cancel = cancel.strip("'\"")
    return group, cancel


def _main_push_concurrency_failures(text, where):
    """Failures for a workflow whose concurrency can cancel pushes to main."""
    if not _workflow_pushes_main(text):
        return []
    conc = _workflow_concurrency(text)
    if conc is None:
        return []
    group, cancel = conc
    errs = []
    if not group:
        errs.append("%s: concurrency.group is missing/empty" % where)
    else:
        if "github.ref" not in group:
            errs.append("%s: concurrency.group must include github.ref so PR/branch "
                        "runs stay grouped and cancellable" % where)
        if "github.sha" not in group or "refs/heads/main" not in group:
            errs.append("%s: concurrency.group must key main pushes by commit SHA "
                        "(ref + github.sha gated on refs/heads/main) so quick merges "
                        "do not share a group" % where)
    if not cancel:
        errs.append("%s: concurrency.cancel-in-progress is missing/empty "
                    "(must be false on main)" % where)
    else:
        low = cancel.lower()
        if low == "true":
            errs.append("%s: concurrency.cancel-in-progress is true; pushes to main "
                        "must never cancel each other" % where)
        elif low != "false" and not (
                "github.ref" in cancel and "refs/heads/main" in cancel
                and "!=" in cancel):
            errs.append("%s: concurrency.cancel-in-progress must be false on main "
                        "(literal false or a github.ref != 'refs/heads/main' "
                        "condition): %r" % (where, cancel))
    return errs


def check_ci_main_concurrency():
    """CI-MAIN-CANCELLED (#544): merges to main must never cancel the full run.

    Every push to main gets its own concurrency group (ref + commit SHA) and
    cancel-in-progress stays false for main, so two quick merges both keep a
    complete matrix run (macOS/Windows included). PR and wip/** runs keep one
    group per ref and stay cancellable on new pushes. Scans every workflow for
    push-to-main triggers (evals.yml is dispatch-only with
    cancel-in-progress: false and must not be flagged), self-tests against the
    old `tests-${{ github.ref }}` + `cancel-in-progress: true` block, and
    requires tests/ci/README.md to document the rule.
    """
    wf_dir = os.path.join(ROOT, ".github", "workflows")
    try:
        names = sorted(n for n in os.listdir(wf_dir)
                       if n.endswith((".yml", ".yaml")))
    except OSError as exc:
        fail("missing .github/workflows (%s)" % exc)
        return
    if "tests.yml" not in names:
        fail(".github/workflows/tests.yml missing (cannot verify main concurrency)")
        return
    for name in names:
        where = ".github/workflows/" + name
        try:
            with open(os.path.join(wf_dir, name), encoding="utf-8") as fh:
                text = fh.read()
        except OSError as exc:
            fail("cannot read %s (%s)" % (where, exc))
            continue
        for msg in _main_push_concurrency_failures(text, where):
            fail(msg)
    try:
        with open(os.path.join(wf_dir, "tests.yml"), encoding="utf-8") as fh:
            tests_text = fh.read()
    except OSError:
        tests_text = ""
    if _workflow_concurrency(tests_text) is None:
        fail(".github/workflows/tests.yml: no top-level concurrency block "
             "(PR runs must stay cancellable and main runs must never cancel)")
    # Fail-before self-test: the old block (which cancelled main runs) must be
    # rejected, the fixed shape accepted, and dispatch-only workflows ignored.
    old = (
        "name: tests\non:\n  push:\n    branches: [main]\n"
        "concurrency:\n  group: tests-${{ github.ref }}\n"
        "  cancel-in-progress: true\n"
        "jobs:\n  linux:\n    runs-on: ubuntu-latest\n"
    )
    if not _main_push_concurrency_failures(old, "old-tests.yml"):
        fail("ci main concurrency self-test: old tests-${{ github.ref }} + "
             "cancel-in-progress true was accepted")
    fixed = (
        "name: tests\non:\n  push:\n    branches: [main]\n"
        "concurrency:\n"
        "  group: tests-${{ github.ref }}-${{ github.ref == 'refs/heads/main' "
        "&& github.sha || 'latest' }}\n"
        "  cancel-in-progress: ${{ github.ref != 'refs/heads/main' }}\n"
        "jobs:\n  linux:\n    runs-on: ubuntu-latest\n"
    )
    fixed_errs = _main_push_concurrency_failures(fixed, "fixed-tests.yml")
    if fixed_errs:
        fail("ci main concurrency self-test: fixed config rejected: %s"
             % "; ".join(fixed_errs))
    dispatch_only = (
        "name: evals\non:\n  workflow_dispatch:\n"
        "concurrency:\n  group: evals\n  cancel-in-progress: false\n"
        "jobs:\n  gate:\n    runs-on: ubuntu-latest\n"
    )
    if _main_push_concurrency_failures(dispatch_only, "dispatch-only.yml"):
        fail("ci main concurrency self-test: dispatch-only workflow was flagged")
    doc = os.path.join(ROOT, "tests", "ci", "README.md")
    try:
        with open(doc, encoding="utf-8") as fh:
            doc_text = fh.read()
    except OSError as exc:
        fail("missing tests/ci/README.md (%s)" % exc)
    else:
        if "## Concurrency" not in doc_text or "cancel-in-progress" not in doc_text:
            fail("tests/ci/README.md must document the main concurrency rule "
                 "(a '## Concurrency' section mentioning cancel-in-progress)")


def check_ci_detect_fail_closed():
    """CI-DETECT-FAIL-OPEN (#500): PR detect fails closed, keeps docs fast path.

    Runs tests/ci/detect.sh in a synthetic git repo. Nonexistent BASE/HEAD
    commits and an unresolvable diff (unrelated histories: valid SHAs, git diff
    exits non-zero) must fail non-zero with stderr, never write plugins=[].
    A real diff maps only the affected plugin; a legitimate empty diff and a
    docs-only diff stay rc=0 with plugins=[] and full=false (CI-FAST).
    """
    bash = shutil.which("bash") or "bash"
    tmp = tempfile.mkdtemp(prefix="detect-ci-check-")
    try:
        repo = os.path.join(tmp, "repo")
        os.makedirs(os.path.join(repo, "tests", "ci"))
        for name in ("detect.sh", "detect-plugins.sh"):
            shutil.copyfile(os.path.join(ROOT, "tests", "ci", name),
                            os.path.join(repo, "tests", "ci", name))

        def write(relpath, body):
            path = os.path.join(repo, *relpath.split("/"))
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w", encoding="utf-8", newline="\n") as fh:
                fh.write(body)

        write("README.md", "# fixture\n")
        write("plugins/media-one/.claude-plugin/plugin.json",
              '{"name": "media-one"}\n')
        write("plugins/media-two/.claude-plugin/plugin.json",
              '{"name": "media-two"}\n')

        def git(*args):
            proc = subprocess.run(
                ["git", "-C", repo,
                 "-c", "user.name=check-repo",
                 "-c", "user.email=check-repo@example.invalid",
                 "-c", "commit.gpgsign=false", *args],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                universal_newlines=True, timeout=60)
            if proc.returncode != 0:
                raise RuntimeError("git %s: %s" % (
                    " ".join(args), (proc.stderr or proc.stdout or "").strip()))
            return (proc.stdout or "").strip()

        try:
            git("init", "-q")
            git("add", "-A")
            git("commit", "-q", "-m", "base")
            base = git("rev-parse", "HEAD")
            write("README.md", "# fixture docs-only change\n")
            git("add", "-A")
            git("commit", "-q", "-m", "docs")
            docs = git("rev-parse", "HEAD")
            write("plugins/media-one/skills/media-one/scripts/scan.py", "# fixture\n")
            git("add", "-A")
            git("commit", "-q", "-m", "plugin change")
            plugin = git("rev-parse", "HEAD")
            # Valid commit object with no ancestry relation to `base`: both
            # SHAs resolve, but `git diff base...orphan` fails (no merge base).
            orphan = git("commit-tree", git("rev-parse", "HEAD^{tree}"),
                         "-m", "unrelated root")
        except (OSError, RuntimeError, subprocess.SubprocessError) as exc:
            fail("detect.sh fixture setup failed: %s" % exc)
            return

        run_count = [0]

        def run_detect(base_sha, head_sha, labels=""):
            run_count[0] += 1
            out = os.path.join(tmp, "github-output-%d" % run_count[0])
            env = os.environ.copy()
            for var in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR"):
                env.pop(var, None)
            env["EVENT"] = "pull_request"
            env["BASE_SHA"] = base_sha
            env["HEAD_SHA"] = head_sha
            env["LABELS"] = labels
            env["FULL_MATRIX"] = "false"
            env.pop("DISPATCH_PLUGINS", None)
            env["GITHUB_OUTPUT"] = out
            proc = subprocess.run(
                [bash, "tests/ci/detect.sh"], cwd=repo, env=env,
                stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                universal_newlines=True, timeout=60)
            values = {}
            if os.path.isfile(out):
                with open(out, encoding="utf-8") as fh:
                    for line in fh:
                        if "=" in line:
                            key, value = line.rstrip("\n").split("=", 1)
                            values[key] = value
            return proc.returncode, proc.stdout or "", proc.stderr or "", values

        def expect_fail_closed(case, base_sha, head_sha, needle):
            rc, out, err, values = run_detect(base_sha, head_sha)
            if rc == 0:
                fail("detect.sh %s: fail-open (rc=0, plugins=%r, full=%r); "
                     "must fail closed" % (case, values.get("plugins"),
                                           values.get("full")))
                return
            if needle not in err:
                fail("detect.sh %s: failure lacks clear %r in stderr: %r"
                     % (case, needle, err.strip()[-300:]))
            if values.get("plugins") == "[]":
                fail("detect.sh %s: wrote plugins=[] before failing "
                     "(GITHUB_OUTPUT=%r)" % (case, values))

        def expect_ok(case, base_sha, head_sha, want_plugins):
            rc, out, err, values = run_detect(base_sha, head_sha)
            if rc != 0:
                fail("detect.sh %s: expected rc=0, got %d (stderr=%r)"
                     % (case, rc, err.strip()[-300:]))
                return
            try:
                got = json.loads(values.get("plugins", "null"))
            except ValueError:
                got = None
            if got != want_plugins:
                fail("detect.sh %s: plugins=%r != %r (GITHUB_OUTPUT=%r)"
                     % (case, got, want_plugins, values))
            if values.get("full") != "false":
                fail("detect.sh %s: full=%r, expected false (CI-FAST)"
                     % (case, values.get("full")))

        zero = "0" * 40
        one = "1" * 40
        expect_fail_closed("invalid BASE_SHA", zero, plugin, "BASE_SHA")
        expect_fail_closed("invalid HEAD_SHA", base, one, "HEAD_SHA")
        expect_fail_closed("git diff failure", base, orphan, "git diff failed")
        expect_ok("affected plugin diff", base, plugin, ["media-one"])
        expect_ok("empty diff", base, base, [])
        expect_ok("docs-only diff", base, docs, [])
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def check_launcher():
    """LAUNCHER-TESTS-UNWIRED (#502): repo gates run the launcher G1-G6 tests.

    Executes tools/launcher/test_launcher.py in isolated mode (the command
    documented in tools/launcher/README.md). repo-check does not run plugin
    suites, so without this every launcher regression (consent token, dry-run
    before apply, log, purge token, offline/stdlib, CLI abbreviations) passed
    all gates. Also runs through tests/ci/run.sh (which ends in check_repo).
    """
    script = os.path.join(ROOT, "tools", "launcher", "test_launcher.py")
    if not os.path.isfile(script):
        fail("launcher tests missing: tools/launcher/test_launcher.py")
        return
    try:
        proc = subprocess.run(
            [sys.executable, "-I", script], cwd=ROOT,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            universal_newlines=True, timeout=120)
    except (OSError, subprocess.SubprocessError) as exc:
        fail("launcher tests could not run: %s" % exc)
        return
    output = proc.stdout or ""
    if proc.returncode != 0:
        tail = "\n".join(output.strip().splitlines()[-12:])
        fail("launcher tests failed (rc=%d): %s"
             % (proc.returncode, tail or "<no output>"))
    elif "test_launcher: 0 failure(s)" not in output:
        fail("launcher tests did not report their summary (rc=0 but no "
             "'test_launcher: 0 failure(s)' in output; suite not wired?)")


def check_medialib_real():
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import test_medialib_real
    for msg in test_medialib_real.run_all():
        fail(msg)


def check_tz_negative_offset():
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import test_tz_negative_offset
    for msg in test_tz_negative_offset.run_all():
        fail(msg)


def check_windows_paths():
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import test_windows_paths
    for msg in test_windows_paths.run_all():
        fail(msg)


def check_win_setup():
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import test_win_setup
    for msg in test_win_setup.run_all():
        fail(msg)


def check_win_setup_integrity():
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import test_win_setup_integrity
    for msg in test_win_setup_integrity.run_all():
        fail(msg)


def check_sensitive_tiebreak_docs():
    """SENS-TIEBREAK-DOCS-DRIFT (#466): tie-break docs match scan.py/merge_tie_break.py.

    The review queue is not empty by construction: since the lone-second rule
    a frame whose second opinion is >= 0.30 with a silent detector is `review`
    and disagrees, so `--export-review` can queue it. `--delete-export` records
    `tie_break_suggestions.json` first (atomic tmp + replace) and only then
    deletes the export. Fails on the old drift claims "empty by construction",
    "no `review` frame can disagree" and "deletes before recording".
    """
    skill = os.path.join(PLUGINS, "media-sensitive", "skills", "media-sensitive")
    docs = [os.path.join(skill, "SKILL.md"),
            os.path.join(skill, "references", "tie-break.md"),
            os.path.join(PLUGINS, "media-sensitive", "README.md")]
    forbidden = (
        ("empty by construction", "claims the tie-break queue is empty by construction"),
        ("fila do tie-break vazia por construção",
         "claims the tie-break queue is empty by construction"),
        ("no `review` frame can disagree", "claims no review frame can disagree"),
        ("deletes before recording", "claims --delete-export deletes before recording"),
        ("exige detector sugestivo",
         "claims `revisar` requires a suggestive detector (S04: a lone second >= 0.30 is review)"),
        ("revisar` exige detector",
         "claims `revisar` requires the detector (S04: a lone second >= 0.30 is review)"),
    )
    for path in docs:
        try:
            with open(path, encoding="utf-8") as fh:
                flat = " ".join(fh.read().lower().split())
        except OSError:
            fail("tie-break docs: missing %s" % rel(path))
            continue
        for needle, why in forbidden:
            if needle in flat:
                fail("%s: %s (contradicts scan.frame_disagree / merge_tie_break.py)"
                     % (rel(path), why))
    tb = os.path.join(skill, "references", "tie-break.md")
    try:
        with open(tb, encoding="utf-8") as fh:
            flat_tb = " ".join(fh.read().lower().split())
    except OSError:
        return
    if "then deletes" not in flat_tb and "then delete" not in flat_tb:
        fail("%s: does not state that the suggestions are recorded before the export is deleted"
             % rel(tb))


def check_skill_contract():
    """Synthetic fixtures for the skill contract gates (#330)."""
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import test_skill_contract
    for msg in test_skill_contract.run_all():
        fail(msg)


def check_eval_grader_parity():
    """Synthetic fixtures for shared eval grader parity (#372)."""
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import test_eval_grader_parity
    for msg in test_eval_grader_parity.run_all():
        fail(msg)


def check_evals_check_sh():
    """Synthetic fixtures for the evals check.sh gate (#498)."""
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import test_evals_check_sh
    for msg in test_evals_check_sh.run_all():
        fail(msg)


def check_skill_context():
    """SKILL-CONTEXT (#248, #330): lean SKILL.md bodies with progressive disclosure.

    Fails on internal issue/code references in any SKILL.md body or
    frontmatter description (use a short description instead, detail stays in
    references/), on a fixed agent language or timezone default (use the
    user's language; ask, default local), on the duplicated media-convert
    description sentence, when the sensitive GPU/tie-break detail lives
    inline instead of references/gpu.md + references/tie-break.md, and when a
    consent/confirmation step is moved out of the SKILL.md body into a
    references/ heading or the sensitive per-run tie-break consent disappears
    from step 5/6 (before `--export-review`, unblurred frames and provider
    disclosure).
    """
    code_re = re.compile(
        r"\b(S-TIE2?|S-GPU|S-PERF|S-RESUME2?|S04|S06|C02|C03|C04"
        r"|P-U\d+|SPACE-PLAN|CTRL-C-POOLS|O23)\b"
    )
    decision_re = re.compile(r"\bD[1-4]\b")
    issue_re = re.compile(r"#\d+")
    consent_heading_re = re.compile(
        r"(?im)^#{1,6}\s+[^\n]*\b(?:consent|confirmation)\b")
    if not os.path.isdir(PLUGINS):
        return
    for plugin in sorted(os.listdir(PLUGINS)):
        skills_dir = os.path.join(PLUGINS, plugin, "skills")
        if not os.path.isdir(skills_dir):
            continue
        for skill in sorted(os.listdir(skills_dir)):
            skill_md = os.path.join(skills_dir, skill, "SKILL.md")
            if not os.path.isfile(skill_md):
                continue
            with open(skill_md, encoding="utf-8") as fh:
                text = fh.read()
            where = rel(skill_md)
            ref_dir = os.path.join(skills_dir, skill, "references")
            if os.path.isdir(ref_dir):
                for fn in sorted(os.listdir(ref_dir)):
                    if not fn.endswith(".md"):
                        continue
                    ref_path = os.path.join(ref_dir, fn)
                    with open(ref_path, encoding="utf-8") as fh:
                        ref_text = fh.read()
                    if consent_heading_re.search(ref_text):
                        fail("%s: consent/confirmation step lives in references/%s "
                             "(#330: keep every consent/confirmation step in the "
                             "SKILL.md body, not in references/)"
                             % (where, fn))
            for m in issue_re.finditer(text):
                # markdown headings (`# Title`) never match `#digits`
                fail("%s: internal issue reference %r "
                     "(use a short description; detail stays in references/)"
                     % (where, m.group(0)))
            for m in code_re.finditer(text):
                fail("%s: internal code %r "
                     "(use a short description; detail stays in references/)"
                     % (where, m.group(0)))
            for m in decision_re.finditer(text):
                fail("%s: internal decision id %r "
                     "(use a short description; detail stays in references/)"
                     % (where, m.group(0)))
            if re.search(r"pt-BR", text):
                fail("%s: fixed agent language `pt-BR` "
                     "(write in the user's language)" % where)
            if skill == "media-consolidate" and "America/Sao_Paulo" in text:
                fail("%s: fixed timezone default `America/Sao_Paulo` "
                     "(ask; default local)" % where)
            if skill == "media-convert":
                fm = parse_frontmatter(text)
                desc = (fm.get("description", "") if fm else "")
                if "Plan how to bring" in desc:
                    fail("%s: description repeats the opening sentence "
                         "(state the standard once)" % where)
                if desc.count("widely playable standard") > 1:
                    fail("%s: description states the standard twice" % where)
            if skill == "media-sensitive":
                for target in ("references/gpu.md", "references/tie-break.md"):
                    if target not in text:
                        fail("%s: missing progressive-disclosure pointer %r"
                             % (where, target))
                    elif not os.path.isfile(os.path.join(skills_dir, skill, target)):
                        fail("%s: pointer target %r does not exist" % (where, target))
                if "cublasLt64" in text:
                    fail("%s: GPU install matrix lives inline "
                         "(move to references/gpu.md)" % where)
                if "queue_sha256" in text:
                    fail("%s: tie-break schema lives inline "
                         "(move to references/tie-break.md)" % where)
                steps = re.split(r"(?m)^(?=\d+\.\s+\*\*)", text)
                tie_block = next((s for s in steps
                                  if re.match(r"\d+\.\s+\*\*Tie-break", s)), None)
                ask_block = next((s for s in steps
                                  if re.match(r"\d+\.\s+\*\*Ask the user", s)), None)
                if tie_block is None:
                    fail("%s: missing Tie-break step with the per-run consent "
                         "(#330: the consent step stays in the SKILL.md body before "
                         "`--export-review`)" % where)
                else:
                    if "--export-review" not in tie_block:
                        fail("%s: Tie-break step does not name `--export-review`" % where)
                    low = tie_block.lower()
                    required = ("consent", "unblurred", "provider", "paths",
                                "names", "dates", "scores", "delete", "minor")
                    missing = [word for word in required if word not in low]
                    if missing or "before" not in low:
                        fail("%s: Tie-break step is missing the per-run consent "
                             "body (#330: must stay in SKILL.md before "
                             "`--export-review`; missing %s)"
                             % (where, ", ".join(missing or ["before"])))
                if ask_block is None or "tie-break" not in ask_block.lower():
                    fail("%s: Ask-the-user step does not cite the optional tie-break "
                         "and its per-run consent (#330)" % where)


def _inside_skill(skill_dir, path):
    skill_dir = os.path.normcase(os.path.normpath(os.path.abspath(skill_dir)))
    path = os.path.normcase(os.path.normpath(os.path.abspath(path)))
    try:
        return os.path.commonpath([skill_dir, path]) == skill_dir
    except ValueError:
        return False


def _strip_fenced_code(text):
    """Blank fenced code blocks while preserving every character offset and
    newline (#330): inline backtick spans may wrap lines, but fences must not
    pair as inline spans."""
    out = []
    fence = None
    for line in text.splitlines(keepends=True):
        stripped = line.lstrip()
        m = re.match(r"(`{3,}|~{3,})", stripped)
        if m:
            marker = m.group(1)
            if fence is None:
                fence = marker[0]
            elif marker[0] == fence:
                fence = None
            out.append(re.sub(r"[^\n]", " ", line))
            continue
        out.append(re.sub(r"[^\n]", " ", line) if fence is not None else line)
    return "".join(out)


def _sibling_script_owners():
    """Map script basename -> sorted list of skill names shipping it (#298)."""
    owners = {}
    if not os.path.isdir(PLUGINS):
        return owners
    for plugin in sorted(os.listdir(PLUGINS)):
        skills_dir = os.path.join(PLUGINS, plugin, "skills")
        if not os.path.isdir(skills_dir):
            continue
        for skill in sorted(os.listdir(skills_dir)):
            scripts = os.path.join(skills_dir, skill, "scripts")
            if not os.path.isdir(scripts):
                continue
            for fn in os.listdir(scripts):
                if fn.endswith(".py"):
                    owners.setdefault(fn, set()).add(skill)
    return {name: sorted(skills) for name, skills in owners.items()}


def check_skill_selfcontained():
    """Every relative file ref in SKILL.md + references/*.md resolves inside
    the skill folder (#245); bare `*.py` names are checked too (#298).

    A bare name that is not in this skill's scripts/ still passes when it is
    a sibling skill's script named explicitly on the same line (e.g.
    `scan.py` (sibling skill media-dedup)); the owner skill name itself must
    be on that line ("sibling" alone is not enough), and backtick spans that
    wrap across lines are inspected too (#330). Otherwise it fails as a dead
    end instead of silently pointing at a file the installed skill never
    ships.
    """
    link_re = re.compile(r'\[[^\]]*\]\(([^)]+)\)')
    bt_re = re.compile(r'`([^`]+)`')
    slash_re = re.compile(
        r'(?<![A-Za-z0-9_-])(?:\.\./[A-Za-z0-9_.\-/\\]+'
        r'|(?:plan|plugins|tests|tools|shared|scripts|references|skills|fixtures)/[A-Za-z0-9_.\-/\\]*[A-Za-z0-9_.\-]+'
        r'|[A-Za-z0-9_.\-]+\.(?:md|py|ps1|sh))'
    )
    plain_re = re.compile(
        r'(?<![A-Za-z0-9_-])(?:plan|plugins|tests|tools|shared|skills|fixtures)/[A-Za-z0-9_.\-/\\]*[A-Za-z0-9_.\-]+\.(?:md|py|ps1|sh|json|tsv)'
    )
    scheme_re = re.compile(r'^[A-Za-z][A-Za-z0-9+.-]*:')
    owners = _sibling_script_owners()
    if not os.path.isdir(PLUGINS):
        return
    for plugin in sorted(os.listdir(PLUGINS)):
        skills_dir = os.path.join(PLUGINS, plugin, "skills")
        if not os.path.isdir(skills_dir):
            continue
        for skill in sorted(os.listdir(skills_dir)):
            skill_dir = os.path.join(skills_dir, skill)
            skill_md = os.path.join(skill_dir, "SKILL.md")
            if not os.path.isfile(skill_md):
                continue
            targets = [skill_md]
            ref_dir = os.path.join(skill_dir, "references")
            if os.path.isdir(ref_dir):
                for fn in sorted(os.listdir(ref_dir)):
                    if fn.endswith(".md"):
                        targets.append(os.path.join(ref_dir, fn))
            for path in targets:
                with open(path, encoding="utf-8") as fh:
                    text = fh.read()
                base = os.path.dirname(path)
                label = rel(path)
                # 1. markdown link targets: explicit navigation, must resolve
                seen = set()
                for m in link_re.findall(text):
                    raw = m.strip()
                    target = raw.split()[0] if raw else ""
                    target = target.split("#")[0].split("?")[0]
                    if not target or target in seen:
                        continue
                    seen.add(target)
                    if target.startswith(("#", "/", "~", "$", "<")):
                        continue
                    if scheme_re.match(target) or target.startswith("\\"):
                        continue
                    if re.search(r'[<>"\'|*{}$%]', target):
                        continue
                    if re.match(r'^[A-Za-z]:[\\/]', target):
                        continue
                    token = target.replace("\\", "/")
                    resolved = os.path.normpath(os.path.join(base, token))
                    if not _inside_skill(skill_dir, resolved):
                        fail("%s: link target %r escapes the skill folder" % (label, raw))
                    elif not os.path.exists(resolved):
                        fail("%s: link target %r does not exist" % (label, raw))
                # 2. `backtick` paths + 3. plain repo-relative paths with an extension
                cands = set()
                bare_at = {}
                scan_text = _strip_fenced_code(text)
                for m in bt_re.finditer(scan_text):
                    span = m.group(1)
                    off = m.start(1)
                    for sm in slash_re.finditer(span):
                        tok = sm.group(0)
                        if "/" in tok.replace("\\", "/"):
                            cands.add(tok)
                            continue
                        pos = off + sm.start()
                        lineno = text.count("\n", 0, pos) + 1
                        lines = bare_at.setdefault(tok, {})
                        if lineno not in lines:
                            start = text.rfind("\n", 0, pos) + 1
                            end = text.find("\n", pos)
                            lines[lineno] = text[start:len(text) if end == -1 else end]
                for tok in plain_re.findall(text):
                    cands.add(tok)
                for tok in sorted(bare_at):
                    t = tok.strip().rstrip(".,;:!?)'\"").lstrip("([\"'")
                    t = t.split("#")[0]
                    if not t or re.search(r'[<>\"\'|*{}$% ]', t):
                        continue
                    if scheme_re.match(t) or t.startswith("\\"):
                        continue
                    if re.match(r'^[A-Za-z]:[\\/]', t):
                        continue
                    norm = t.replace("\\", "/")
                    if "/" in norm:
                        cands.add(tok)
                        continue
                    hit = False
                    for cand in (os.path.join(base, norm),
                                 os.path.join(skill_dir, norm),
                                 os.path.join(skill_dir, "scripts", norm),
                                 os.path.join(skill_dir, "references", norm)):
                        if os.path.isfile(cand) and _inside_skill(skill_dir, cand):
                            hit = True
                            break
                    if hit:
                        continue
                    siblings = owners.get(norm, [])
                    siblings = [s for s in siblings if s != skill]
                    if siblings:
                        for ln in sorted(bare_at[tok]):
                            line = bare_at[tok][ln]
                            if any(owner in line for owner in siblings):
                                continue
                            fail("%s:%d: %r looks like sibling skill %s's script "
                                 "(not in this skill's scripts/); name it explicitly "
                                 "on the same line (e.g. `%s` (sibling skill %s))"
                                 % (label, ln, tok, "/".join(siblings), tok, siblings[0]))
                    else:
                        fail("%s: %r does not resolve inside the skill folder" % (label, tok))
                for tok in sorted(cands):
                    t = tok.strip().rstrip(".,;:!?)'\"").lstrip("([\"'")
                    t = t.split("#")[0]
                    if not t or re.search(r'[<>"\'|*{}$% ]', t):
                        continue
                    if scheme_re.match(t) or t.startswith("\\"):
                        continue
                    if re.match(r'^[A-Za-z]:[\\/]', t):
                        continue
                    norm = t.replace("\\", "/")
                    if "/" not in norm:
                        hit = False
                        for cand in (os.path.join(base, norm),
                                     os.path.join(skill_dir, norm),
                                     os.path.join(skill_dir, "scripts", norm),
                                     os.path.join(skill_dir, "references", norm)):
                            if os.path.isfile(cand) and _inside_skill(skill_dir, cand):
                                hit = True
                                break
                        if not hit:
                            fail("%s: %r does not resolve inside the skill folder" % (label, tok))
                    else:
                        # skill-rooted (`scripts/`, `references/`) or file-relative:
                        # pass when either resolution lands inside the skill
                        # folder with the file present
                        ok = False
                        seen_paths = set()
                        for root in (base, skill_dir):
                            resolved = os.path.normpath(os.path.join(root, norm))
                            if resolved in seen_paths:
                                continue
                            seen_paths.add(resolved)
                            if _inside_skill(skill_dir, resolved):
                                if os.path.exists(resolved):
                                    ok = True
                                    break
                        if ok:
                            continue
                        base_resolved = os.path.normpath(os.path.join(base, norm))
                        if not _inside_skill(skill_dir, base_resolved):
                            fail("%s: %r escapes the skill folder" % (label, tok))
                        else:
                            fail("%s: %r does not exist inside the skill folder" % (label, tok))


def check_evals_workflow():
    """Evals workflow validity (#295): evals.yml must be dispatchable and within budget.

    Fails when the top-level (non-job) config references the `matrix`
    context (GitHub rejects the file: "workflow file issue"), when any
    `uses:` pin is not a 40-char commit SHA, when no model credential
    (`secrets.*`) reaches the eval job, when the workflow could run on
    push/PR, or when a full on-demand run (plugins x OS x 2 invocations x
    max_cost_usd default) exceeds the US$30 ceiling of
    plan/SKILL-EVALS-SPEC.md section 7. Runs `actionlint` on the file when
    the binary is on PATH (the repo-check CI job installs it).
    """
    import shutil
    import subprocess
    where = os.path.join(".github", "workflows", "evals.yml")
    path = os.path.join(ROOT, ".github", "workflows", "evals.yml")
    try:
        with open(path, encoding="utf-8") as fh:
            text = fh.read()
    except OSError:
        fail("missing %s" % where)
        return
    jobs_at = text.find("\njobs:")
    if jobs_at == -1:
        fail("%s: no jobs: block" % where)
        return
    top, jobs = text[:jobs_at], text[jobs_at:]
    if "matrix." in top:
        fail("%s: top-level config references the matrix context "
             "(only jobs may use it; GitHub rejects the file)" % where)
    # Issue #332: the paid credential must not be hoisted to a workflow-level
    # `env:` block either — that reaches every job and step (checkout, npm
    # install, doctor --install). Comments mention the name, so only the env
    # block itself is inspected.
    top_lines = top.splitlines()
    top_env = []
    for i, ln in enumerate(top_lines):
        if ln.rstrip() == "env:" and not ln.startswith((" ", "\t")):
            for nxt in top_lines[i + 1:]:
                if nxt.strip() and not nxt.startswith((" ", "\t")):
                    break
                top_env.append(nxt)
            break
    if any("ANTHROPIC_API_KEY" in ln or "secrets." in ln for ln in top_env):
        fail("%s: workflow-level env must not carry the model credential "
             "(ANTHROPIC_API_KEY/secrets.); scope it to the Safety cases and "
             "Router cases steps only" % where)
    for m in re.finditer(r"uses:\s*([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)?)@([^\s#]+)", text):
        if not re.fullmatch(r"[0-9a-f]{40}", m.group(2)):
            fail("%s: uses %s@%s is not a 40-char commit SHA "
                 "(pin every action to its commit)" % (where, m.group(1), m.group(2)))
    if "secrets." not in jobs or "ANTHROPIC_API_KEY" not in jobs:
        fail("%s: eval job wires no model credential "
             "(pass ANTHROPIC_API_KEY from secrets)" % where)
    # Issue #332: the paid credential must reach ONLY the two eval steps.
    # A job-level env would also hand it to checkout, `npm install -g
    # @anthropic-ai/claude-code` and the doctor's `--install` (third-party
    # code), so it belongs in the step env of Safety cases / Router cases.
    em = re.search(r"(?m)^  eval:\s*$", jobs)
    if not em:
        fail("%s: missing eval job" % where)
    else:
        eval_job = jobs[em.end():]
        nxt = re.search(r"(?m)^  [A-Za-z0-9_-]+:\s*$", eval_job)
        if nxt:
            eval_job = eval_job[:nxt.start()]
        sm = re.search(r"(?m)^    steps:\s*$", eval_job)
        if not sm:
            fail("%s: eval job has no steps block" % where)
        else:
            job_cfg, steps_text = eval_job[:sm.start()], eval_job[sm.end():]
            if "ANTHROPIC_API_KEY" in job_cfg:
                fail("%s: ANTHROPIC_API_KEY must not be a job-level env "
                     "(it would reach npm install and doctor --install); "
                     "scope it to the Safety cases and Router cases steps" % where)
            if "secrets." in job_cfg:
                fail("%s: secrets.* must not be at eval job level; scope the "
                     "credential to the two eval steps" % where)
            parts = re.split(r"(?m)^      - ", steps_text)
            if "ANTHROPIC_API_KEY" in parts[0]:
                fail("%s: ANTHROPIC_API_KEY appears outside a step" % where)
            steps = parts[1:]
            if not steps:
                fail("%s: eval job has no steps" % where)
            seen = {"safety": False, "router": False}
            key_line = re.compile(
                r"(?m)^\s+ANTHROPIC_API_KEY:\s*\$\{\{\s*secrets\.ANTHROPIC_API_KEY\s*\}\}\s*$")
            for step in steps:
                nm = re.search(r"(?m)^\s*name:\s*(.+)$", step)
                um = re.search(r"(?m)^\s*uses:\s*(.+)$", step)
                label = (nm.group(1) if nm else um.group(1) if um else "").strip().strip("\"'")
                if label.startswith("Safety cases"):
                    seen["safety"] = True
                    if not key_line.search(step):
                        fail("%s: Safety cases step must get ANTHROPIC_API_KEY "
                             "from secrets in its step env" % where)
                elif label.startswith("Router cases"):
                    seen["router"] = True
                    if not key_line.search(step):
                        fail("%s: Router cases step must get ANTHROPIC_API_KEY "
                             "from secrets in its step env" % where)
                elif "ANTHROPIC_API_KEY" in step:
                    fail("%s: step %r must not receive ANTHROPIC_API_KEY "
                         "(only the Safety cases and Router cases eval steps do)"
                         % (where, label or "<unnamed>"))
            if not seen["safety"] or not seen["router"]:
                fail("%s: eval job is missing the Safety cases / Router cases steps" % where)
    if re.search(r"(?m)^\s*push\s*:", top) or re.search(r"(?m)^\s*pull_request\s*:", top):
        fail("%s: model runs must stay workflow_dispatch-only "
             "(never on push/PR)" % where)
    cap = None
    i = text.find("max_cost_usd:")
    if i != -1:
        mcap = re.search(r"default:\s*[\"']([0-9]+(?:\.[0-9]+)?)[\"']", text[i:i + 600])
        if mcap:
            cap = float(mcap.group(1))
    if cap is None:
        fail("%s: max_cost_usd input needs a numeric default" % where)
        return
    eval_at = jobs.find("\n  eval:")
    eval_text = jobs[eval_at:] if eval_at != -1 else jobs
    plugins = re.search(r"plugin:\s*\[([^\]]*)\]", eval_text)
    oss = re.search(r"(?<![A-Za-z_.])os:\s*\[([^\]]*)\]", eval_text)
    n_plugins = len([p for p in plugins.group(1).split(",") if p.strip()]) if plugins else 0
    n_os = len([o for o in oss.group(1).split(",") if o.strip()]) if oss else 1
    if n_plugins == 0:
        fail("%s: eval job has no plugin matrix" % where)
        return
    total = n_plugins * n_os * 2 * cap
    if total > 30:
        fail("%s: full on-demand run costs ~US$%.0f "
             "(%d plugins x %d OS x 2 runs x $%g), over the US$30 ceiling"
             % (where, total, n_plugins, n_os, cap))
    actionlint = shutil.which("actionlint")
    if actionlint:
        try:
            proc = subprocess.run([actionlint, "-no-color", path],
                                  capture_output=True, text=True, timeout=180)
        except (OSError, subprocess.SubprocessError) as exc:
            fail("%s: actionlint run failed: %s" % (where, exc))
            return
        out = (proc.stdout or "") + (proc.stderr or "")
        if proc.returncode != 0 or out.strip():
            fail("%s: actionlint: %s" % (where, out.strip() or ("exit %d" % proc.returncode)))


def _doctor_helpers():
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import test_doctor
    return test_doctor


def _json_has_cr(obj):
    if isinstance(obj, str):
        return "\r" in obj
    if isinstance(obj, list):
        return any(_json_has_cr(x) for x in obj)
    if isinstance(obj, dict):
        return any(_json_has_cr(k) or _json_has_cr(v) for k, v in obj.items())
    return False


def check_eol():
    """#370: LF by default, binary fixture rule, no CRLF in the index for .sh/.tsv/.py."""
    attrs = os.path.join(ROOT, ".gitattributes")
    if not os.path.isfile(attrs):
        fail("eol: missing .gitattributes (default must be `* text=auto eol=lf`)")
    else:
        with open(attrs, encoding="utf-8") as fh:
            lines = [ln.strip() for ln in fh]
        if "* text=auto eol=lf" not in lines:
            fail(".gitattributes: missing `* text=auto eol=lf`")
        if not any(ln.startswith("plugins/*/fixture/") and ln.endswith(" binary") for ln in lines):
            fail(".gitattributes: fixture media need a `binary` rule")
    try:
        proc = subprocess.run(
            ["git", "-C", ROOT, "-c", "core.quotepath=false", "ls-files", "--eol"],
            capture_output=True, text=True, timeout=120)
    except (OSError, subprocess.SubprocessError) as exc:
        fail("eol: cannot run git ls-files --eol: %s" % exc)
        return
    if proc.returncode != 0:
        err = (proc.stderr or proc.stdout or "").strip()
        if "not a git repository" in err.lower():
            # Container CI jobs check out via the GitHub REST archive (no .git
            # until git is installed): the working tree is the committed bytes,
            # so scan those files directly instead of failing on the missing index.
            for dirpath, dirnames, filenames in os.walk(ROOT):
                dirnames[:] = [d for d in dirnames if d not in (".git", "__pycache__")]
                for name in sorted(filenames):
                    if not name.lower().endswith((".sh", ".tsv", ".py")):
                        continue
                    path = os.path.join(dirpath, name)
                    with open(path, "rb") as fh:
                        data = fh.read()
                    if b"\r" in data:
                        fail("eol: %s has CRLF (no git index; checked-out copy)" % rel(path))
            return
        fail("eol: git ls-files --eol failed: %s" % err)
        return
    for line in proc.stdout.splitlines():
        meta, sep, path = line.partition("\t")
        if not sep or not path.lower().endswith((".sh", ".tsv", ".py")):
            continue
        cols = meta.split()
        if cols and cols[0] in ("i/crlf", "i/mixed"):
            fail("eol: %s has CRLF in the index (%s); run `git add --renormalize .`"
                 % (path, cols[0]))


def check_doctor_crlf():
    """#370: doctor --json over a synthetic CRLF requirements.tsv must contain no \\r."""
    td = _doctor_helpers()
    tmp = tempfile.mkdtemp(prefix="repo-crlf-")
    try:
        d = os.path.join(tmp, "scripts")
        os.makedirs(d)
        shutil.copy(os.path.join(SHARED, "check_prereqs.sh"), os.path.join(d, "check_prereqs.sh"))
        row = ["zz-crlf", "required", "command -v zz-no-such-bin-crlf", "purpose",
               "ffmpeg", "ffmpeg", "ffmpeg", "ffmpeg", "ffmpeg", "ffmpeg", "ffmpeg",
               "https://example.invalid/crlf", "note with CRLF"]
        with open(os.path.join(d, "requirements.tsv"), "w", encoding="utf-8", newline="") as fh:
            fh.write(td.HEADER.replace("\n", "\r\n"))
            fh.write("\t".join(row) + "\r\n")
        rc, out, err = td.run(os.path.join(d, "check_prereqs.sh"), ["--json"], {"DOCTOR_PM": "apt"})
        try:
            data = json.loads(out)
        except ValueError as exc:
            fail("doctor CRLF: --json invalid (%s): %r" % (exc, out[:200]))
            return
        notes = data.get("notes", [])
        if "\\r" in out or _json_has_cr(data):
            fail("doctor CRLF: JSON contains \\r with a CRLF requirements.tsv: %r" % notes)
        elif "zz-crlf: note with CRLF" not in notes:
            fail("doctor CRLF: note not parsed without CR: %r" % notes)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


FFMPEG_PROBE_VERSIONS = (
    "9.0.2",
    "n9.1",
    "2026-12-10-git-3166f4523b-essentials_build-www.gyan.dev",
    "N-12345-gabcdef1234",
    "4.2.7",
)
_FAKE_FFMPEG = """#!/bin/sh
case "$*" in
  *"-h filter=scale"*)
    if [ "__CAP__" = "1" ]; then
      echo 'scale           V->V       Scale the input video size and/or convert the image format.'
      echo '      force_divisible_by  <int>  ...  E..V....... Force the output to have exact divisible dimension (from 0 to 1024) (default 0)'
    else
      echo 'scale           V->V       Scale the input video size and/or convert the image format.'
    fi
    ;;
  *"-version"*)
    echo 'ffmpeg version __VERSION__ Copyright (c) 2000-2026 the FFmpeg developers'
    ;;
  *)
    echo "fake ffmpeg: unexpected args: $*" >&2
    exit 2
    ;;
esac
exit 0
"""


def _write_fake_ffmpeg(path, version, capability):
    body = _FAKE_FFMPEG.replace("__VERSION__", version).replace("__CAP__", "1" if capability else "0")
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(body)
    os.chmod(path, 0o755)
    if os.name == "nt":
        subprocess.run([shutil.which("bash") or "/bin/bash", "-c", 'chmod +x "$1"', "_",
                        path.replace(os.sep, "/")], capture_output=True, timeout=60)


def check_doctor_ffmpeg_probe():
    """#371: probe_ffmpeg_min accepts force_divisible_by builds, rejects builds without it."""
    td = _doctor_helpers()
    tmp = tempfile.mkdtemp(prefix="repo-ffprobe-")
    try:
        rows = [("ffmpeg", "required",
                 "command -v ffmpeg >/dev/null 2>&1 && probe_ffmpeg_min && ffmpeg -version",
                 "ffmpeg capability", ["ffmpeg"] * 7,
                 "https://example.invalid/ffmpeg", "-")]
        script = td.make_fixture(os.path.join(tmp, "doctor"), rows)
        tools = td.tool_dir(tmp, td.BASIC_TOOLS + ["bash"])
        fake = os.path.join(tools, "ffmpeg")
        for version in FFMPEG_PROBE_VERSIONS:
            for capability in (True, False):
                _write_fake_ffmpeg(fake, version, capability)
                rc, out, err = td.run(script, ["--json"], {"DOCTOR_PM": "apt"}, path=tools)
                try:
                    data = json.loads(out)
                except ValueError as exc:
                    fail("ffmpeg probe %s cap=%s: --json invalid (%s): %r"
                         % (version, capability, exc, out[:200]))
                    continue
                tool = next((t for t in data.get("tools", []) if t.get("name") == "ffmpeg"), {})
                if capability:
                    if rc != 0 or data.get("required_ok") is not True or tool.get("status") != "ok":
                        fail("ffmpeg probe %s with force_divisible_by must pass: rc=%s status=%r "
                             "required_ok=%r notes=%r"
                             % (version, rc, tool.get("status"), data.get("required_ok"), data.get("notes")))
                    elif not tool.get("version", "").startswith("ffmpeg version "):
                        fail("ffmpeg probe %s: version message is %r (want ffmpeg -version output)"
                             % (version, tool.get("version")))
                else:
                    if rc != 1 or data.get("required_ok") is not False or tool.get("status") != "missing":
                        fail("ffmpeg probe %s without force_divisible_by must fail: rc=%s status=%r "
                             "required_ok=%r" % (version, rc, tool.get("status"), data.get("required_ok")))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


ALL_DEVLOG_SKILLS = (
    "media-repair", "media-dedup", "media-organize", "media-convert",
    "media-sensitive", "media-consolidate", "media-declutter",
)
_DEVLOG_URL_RE = re.compile(r"https?://")
_DEVLOG_LICENSE_RE = re.compile(
    r"\b(?:MIT|Apache(?:-2\.0)?|GPL(?:-[0-9.]+)?|LGPL(?:-[0-9.]+)?|"
    r"AGPL(?:-[0-9.]+)?|BSD(?:-[0-9.]+)?|MPL(?:-[0-9.]+)?|"
    r"CC(?:-BY(?:-[0-9.]+)?)?|Artistic(?:-[0-9.]+)?|ISC|Unlicense|"
    r"PSF(?:-[0-9.]+)?|proprietary|public domain|all rights reserved)\b", re.I)


def devlog_source_counts(text):
    """Return (table_rows, sourced_rows) for a DEVLOG (sourced = URL + licence)."""
    rows = 0
    sourced = 0
    for line in text.splitlines():
        s = line.strip()
        if not s.startswith("|") or not s.endswith("|"):
            continue
        if re.match(r"^\|[\s:|-]+\|$", s):
            continue
        cells = [c.strip() for c in s.strip("|").split("|")]
        if cells and cells[0].lower() in ("#", "loop", "card"):
            continue
        rows += 1
        if _DEVLOG_URL_RE.search(line) and _DEVLOG_LICENSE_RE.search(line):
            sourced += 1
    return rows, sourced


def check_devlog_loops():
    """#376 / #426 / P15: every skill has >= 10 DEVLOG rows with URL + licence."""
    for skill in ALL_DEVLOG_SKILLS:
        path = os.path.join(PLUGINS, skill, "DEVLOG.md")
        try:
            with open(path, encoding="utf-8") as fh:
                text = fh.read()
        except OSError:
            fail("devlog: missing %s" % rel(path))
            continue
        rows, sourced = devlog_source_counts(text)
        if sourced < 10:
            fail("devlog: %s has %d row(s) with project URL + licence "
                 "(need >= 10; %d table rows total)"
                 % (rel(path), sourced, rows))


def _is_main_guard(test):
    """True for `if __name__ == "__main__":` (either operand order)."""
    if not (isinstance(test, ast.Compare) and len(test.ops) == 1
            and isinstance(test.ops[0], ast.Eq)):
        return False
    left, right = test.left, test.comparators[0]
    name_const = (isinstance(left, ast.Name) and left.id == "__name__"
                  and isinstance(right, ast.Constant) and right.value == "__main__")
    rev_const = (isinstance(right, ast.Name) and right.id == "__name__"
                 and isinstance(left, ast.Constant) and left.value == "__main__")
    return name_const or rev_const


def _top_function(tree, name):
    for node in tree.body:
        if isinstance(node, ast.FunctionDef) and node.name == name:
            return node
    return None


def _is_fix_stdio_stmt(stmt):
    """True for a bare statement calling fix_stdio()/_fix_stdio()/ml.fix_stdio()."""
    if not (isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Call)):
        return False
    func = stmt.value.func
    if isinstance(func, ast.Name):
        return func.id in ("fix_stdio", "_fix_stdio")
    if isinstance(func, ast.Attribute):
        return func.attr in ("fix_stdio", "_fix_stdio")
    return False


def _first_body_stmt(body):
    """First executable statement, skipping a docstring."""
    for stmt in body:
        if (isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Constant)
                and isinstance(stmt.value.value, str)):
            continue
        return stmt
    return None


def cli_fix_stdio_problem(source):
    """Return why a parsed CLI script is unsafe, or None when it starts with fix_stdio().

    A CLI script is one with a top-level `def main` or an
    `if __name__ == "__main__"` guard. Its entry point (main(), the guard
    block, or the helper the guard delegates to) must call fix_stdio() first.
    Library modules (no main/guard) are ignored.
    """
    try:
        tree = ast.parse(source)
    except SyntaxError as exc:
        return "cannot parse Python source: %s" % exc
    entry = None
    for node in tree.body:
        if isinstance(node, ast.FunctionDef) and node.name == "main":
            entry = ("main()", node.body)
            break
    if entry is None:
        for node in tree.body:
            if not (isinstance(node, ast.If) and _is_main_guard(node.test)):
                continue
            first = _first_body_stmt(node.body)
            if (first is not None and isinstance(first, ast.Expr)
                    and isinstance(first.value, ast.Call)
                    and isinstance(first.value.func, ast.Name)):
                fn = _top_function(tree, first.value.func.id)
                if fn is not None:
                    entry = ("__main__ guard -> %s()" % fn.name, fn.body)
                    break
            entry = ("__main__ guard", node.body)
            break
    if entry is None:
        return None
    label, body = entry
    first = _first_body_stmt(body)
    if first is not None and _is_fix_stdio_stmt(first):
        return None
    return ("%s must start by calling fix_stdio() (e.g. ml.fix_stdio(); "
            "printing a non-ASCII path crashes on a cp1252 console)" % label)


def check_fix_stdio_clis():
    """#594: every media-* CLI starts its main()/guard by calling fix_stdio()."""
    for plugin in sorted(os.listdir(PLUGINS)):
        scripts = os.path.join(PLUGINS, plugin, "skills", plugin, "scripts")
        if not os.path.isdir(scripts):
            continue
        for name in sorted(os.listdir(scripts)):
            if not name.endswith(".py"):
                continue
            path = os.path.join(scripts, name)
            try:
                with open(path, encoding="utf-8") as fh:
                    source = fh.read()
            except OSError as exc:
                fail("fix_stdio: cannot read %s: %s" % (rel(path), exc))
                continue
            problem = cli_fix_stdio_problem(source)
            if problem:
                fail("fix_stdio: %s: %s" % (rel(path), problem))


def check_fix_stdio():
    """CLI stdio safety (#594): real tree scan + synthetic rule fixtures."""
    check_fix_stdio_clis()
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import test_fix_stdio_cli
    for msg in test_fix_stdio_cli.run_all():
        fail(msg)


def main():
    check_devlog_loops()
    check_evals_ci_gate()
    check_eol()
    check_doctor_crlf()
    check_doctor_ffmpeg_probe()
    check_shared_copies()
    check_shared_evals()
    check_eval_grader_parity()
    check_evals_check_sh()
    check_doctor()
    check_shared_cache()
    check_incremental_state()
    check_install()
    check_medialib_real()
    check_tz_negative_offset()
    check_review_ui()
    check_windows_paths()
    check_win_setup()
    check_win_setup_integrity()
    check_install_docs()
    check_release_packaging()
    check_version_bump()
    check_version_bump_self_test()
    check_skills()
    check_skill_budgets()
    check_skill_commands()
    check_skill_context()
    check_sensitive_tiebreak_docs()
    check_exit_codes()
    check_catalogs()
    check_skill_selfcontained()
    check_closed_card_api_surface()
    check_skill_contract()
    check_fix_stdio()
    check_evals_workflow()
    check_ci_label_events()
    check_ci_main_concurrency()
    check_ci_detect_fail_closed()
    check_launcher()
    if failures:
        for f in failures:
            print("FAIL: " + f)
        print("check_repo: %d failure(s)" % len(failures))
        return 1
    print("check_repo: all checks passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
