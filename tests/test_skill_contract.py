#!/usr/bin/env python3
"""Synthetic fixtures for the skill contract gates (#330). Called from
tests/check_repo.py; also runnable alone:
    python3 -I tests/test_skill_contract.py        (exit 0 = pass)

Every fixture is a temporary mini-repo (synthetic SKILL.md/references/tests
only). Nothing in the real repo is modified. Python 3.9+ standard library only.
"""
import os
import shutil
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT + os.sep + "tests")


def _write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)


def _make_plugin(base, skill, skill_md, refs=None, scripts=None, tests=None):
    root = os.path.join(base, "plugins", skill, "skills", skill)
    _write(os.path.join(root, "SKILL.md"), skill_md)
    for name, text in (refs or {}).items():
        _write(os.path.join(root, "references", name), text)
    for name, text in (scripts or {}).items():
        _write(os.path.join(root, "scripts", name), text)
    for name, text in (tests or {}).items():
        _write(os.path.join(base, "plugins", skill, "tests", name), text)
    _write(os.path.join(base, "plugins", skill, ".claude-plugin", "plugin.json"),
           '{"name": "%s", "version": "0.1.0"}\n' % skill)


def _run_check(check_repo, base, fn):
    """Run one check against the synthetic tree, returning only its failures."""
    old_root, old_plugins, old_shared = (check_repo.ROOT, check_repo.PLUGINS,
                                         check_repo.SHARED)
    check_repo.ROOT = base
    check_repo.PLUGINS = os.path.join(base, "plugins")
    check_repo.SHARED = os.path.join(base, "shared")
    before = len(check_repo.failures)
    try:
        fn()
        return list(check_repo.failures[before:])
    finally:
        del check_repo.failures[before:]
        check_repo.ROOT, check_repo.PLUGINS, check_repo.SHARED = (
            old_root, old_plugins, old_shared)


SENSITIVE_HEAD = """---
name: media-sensitive
description: Synthetic contract fixture.
---

# Media sensitive

Pointers: `references/gpu.md`, `references/tie-break.md`.

5. **Tie-break (opt-in, only if the user asks)** - `scan.py --export-review EXPORTDIR --tie-break-provider NAME`.
   **Per-run consent (ask before every `--export-review`):** show the user that
   only unblurred frame images, unit ids and instants leave this machine to the
   named provider; file paths, names, dates and scores stay local; keep the
   export folder private and delete it after merging. Get an explicit yes
   before exporting. A suspected minor: STOP, report, do not export.
   Full lifecycle: [references/tie-break.md](references/tie-break.md).

6. **Ask the user (always, one question at a time; never assume)**:
   - Tie-break: only if the user asks; repeat the per-run consent before
     `--export-review` and get an explicit yes.
   - Disposition: rename or move.
"""

SENSITIVE_NO_CONSENT = """---
name: media-sensitive
description: Synthetic contract fixture.
---

# Media sensitive

Pointers: `references/gpu.md`, `references/tie-break.md`.

5. **Tie-break (opt-in, only if the user asks)** - `scan.py --export-review EXPORTDIR --tie-break-provider NAME`.
   Full lifecycle: [references/tie-break.md](references/tie-break.md).

6. **Ask the user (always, one question at a time; never assume)**:
   - Disposition: rename or move.
"""


def _case_consent(check_repo):
    msgs = []
    base = tempfile.mkdtemp(prefix="skill-contract-consent-")
    try:
        refs = {
            "gpu.md": "# GPU\n",
            "tie-break.md": "# Tie-break\n\nShow the per-run consent from the "
                            "skill body before exporting.\n",
        }
        _make_plugin(base, "media-sensitive", SENSITIVE_HEAD, refs=refs)
        fails = _run_check(check_repo, base, check_repo.check_skill_context)
        if fails:
            msgs.append("consent: valid body still fails: %r" % fails)
        # Body without the per-run consent must fail (moved to references).
        _make_plugin(base, "media-sensitive", SENSITIVE_NO_CONSENT, refs=refs)
        fails = _run_check(check_repo, base, check_repo.check_skill_context)
        if not any("consent" in f.lower() for f in fails):
            msgs.append("consent: missing body consent did not fail: %r" % fails)
        # A consent heading in a reference must fail even with a valid body.
        refs2 = dict(refs)
        refs2["tie-break.md"] = ("# Tie-break\n\n## Consent\n\nShow this to the "
                                 "user before exporting.\n")
        _make_plugin(base, "media-sensitive", SENSITIVE_HEAD, refs=refs2)
        fails = _run_check(check_repo, base, check_repo.check_skill_context)
        if not any("lives in references/tie-break.md" in f for f in fails):
            msgs.append("consent: reference heading did not fail: %r" % fails)
        # Step 6 must cite the optional tie-break and its consent.
        no_ask = SENSITIVE_HEAD.replace(
            "   - Tie-break: only if the user asks; repeat the per-run consent before\n"
            "     `--export-review` and get an explicit yes.\n", "")
        _make_plugin(base, "media-sensitive", no_ask, refs=refs)
        fails = _run_check(check_repo, base, check_repo.check_skill_context)
        if not any("Ask-the-user" in f for f in fails):
            msgs.append("consent: step 6 citation not enforced: %r" % fails)
    finally:
        shutil.rmtree(base, ignore_errors=True)
    return msgs


def _skill_with_lines(name, count, desc="Synthetic budget fixture."):
    head = "---\nname: %s\ndescription: %s\n---\n# Fixture\n" % (name, desc)
    used = len(head.splitlines())
    return head + ("line\n" * max(0, count - used))


def _case_budget(check_repo):
    msgs = []
    base = tempfile.mkdtemp(prefix="skill-contract-budget-")
    try:
        budget = check_repo.SKILL_BODY_BUDGET["media-repair"]
        _make_plugin(base, "media-repair", _skill_with_lines("media-repair", budget))
        fails = _run_check(check_repo, base, check_repo.check_skill_budgets)
        if fails:
            msgs.append("budget: exact budget still fails: %r" % fails)
        _make_plugin(base, "media-repair",
                     _skill_with_lines("media-repair", budget + 1))
        fails = _run_check(check_repo, base, check_repo.check_skill_budgets)
        if not any("exceeds the SKILL.md body budget" in f for f in fails):
            msgs.append("budget: over-budget body did not fail: %r" % fails)
        # Description safety margin below the 1024 format limit.
        long_desc = "x" * (check_repo.SKILL_DESCRIPTION_BUDGET + 1)
        _make_plugin(base, "media-repair",
                     _skill_with_lines("media-repair", 20, desc=long_desc))
        fails = _run_check(check_repo, base, check_repo.check_skill_budgets)
        if not any("description is" in f for f in fails):
            msgs.append("budget: over-budget description did not fail: %r" % fails)
        # A skill without an explicit budget entry must fail closed.
        _make_plugin(base, "brand-new-skill",
                     _skill_with_lines("brand-new-skill", 5))
        fails = _run_check(check_repo, base, check_repo.check_skill_budgets)
        if not any("no SKILL.md body budget" in f for f in fails):
            msgs.append("budget: unbudgeted skill did not fail: %r" % fails)
        # Total ceiling is enforced independently of the per-skill entries.
        old_total = check_repo.SKILL_BODY_TOTAL_BUDGET
        check_repo.SKILL_BODY_TOTAL_BUDGET = 10
        try:
            _make_plugin(base, "media-repair",
                         _skill_with_lines("media-repair", 20))
            fails = _run_check(check_repo, base, check_repo.check_skill_budgets)
            if not any("bodies total" in f and "over the total budget" in f
                       for f in fails):
                msgs.append("budget: total ceiling did not fail: %r" % fails)
        finally:
            check_repo.SKILL_BODY_TOTAL_BUDGET = old_total
    finally:
        shutil.rmtree(base, ignore_errors=True)
    return msgs


def _case_sibling_owner(check_repo):
    msgs = []
    base = tempfile.mkdtemp(prefix="skill-contract-sibling-")
    try:
        _make_plugin(base, "alpha", "# Alpha\n\nSee [doc](references/doc.md).\n",
                     refs={"doc.md": "plain line\n"},
                     scripts={"a.py": "print('a')\n"})
        _make_plugin(base, "beta", "# Beta\n",
                     scripts={"scan.py": "print('scan')\n"})

        def check_doc(text):
            _write(os.path.join(base, "plugins", "alpha", "skills", "alpha",
                                "references", "doc.md"), text)
            return _run_check(check_repo, base,
                              check_repo.check_skill_selfcontained)

        fails = check_doc("`scan.py` (sibling)\n")
        if not any("sibling skill beta" in f for f in fails):
            msgs.append("sibling: bare 'sibling' word still exempted: %r" % fails)
        fails = check_doc("`scan.py` (sibling skill beta)\n")
        if fails:
            msgs.append("sibling: explicit owner name still fails: %r" % fails)
        fails = check_doc("`scan.py ARG\n--more`\n")
        if not any("sibling skill beta" in f for f in fails):
            msgs.append("sibling: multi-line backtick span not inspected: %r" % fails)
        fails = check_doc("(sibling skill beta) `scan.py ARG\n--more`\n")
        if fails:
            msgs.append("sibling: owner on multi-line token line fails: %r" % fails)
    finally:
        shutil.rmtree(base, ignore_errors=True)
    return msgs


OLD_SENSITIVE_TIEBREAK = """# Tie-break

It needs the local second opinion. The queue is empty by construction:
every `review` frame already carries a corroborating second opinion
(>= 0.30), so no `review` frame can disagree.

`--delete-export` deletes before recording: a failed cleanup refuses with
exit 2 and records nothing. Record the suggestions, then delete the export folder.
"""

FIXED_SENSITIVE_TIEBREAK = """# Tie-break

It needs the local second opinion. The queue can have items: a frame whose
second opinion is >= 0.30 with a silent detector is `review` and the models
disagree, so it can be queued. With `--no-second-opinion` there are no
`review` units.

`--delete-export` records the suggestions first, then deletes the export;
a failed write keeps the export intact and refuses with exit 2.
"""


def _case_tiebreak_docs(check_repo):
    msgs = []
    base = tempfile.mkdtemp(prefix="skill-contract-tiebreak-")
    try:
        def fails_for(skill_md, ref, readme="# Media sensitive\n"):
            _make_plugin(base, "media-sensitive", skill_md,
                         refs={"gpu.md": "# GPU\n", "tie-break.md": ref})
            _write(os.path.join(base, "plugins", "media-sensitive", "README.md"),
                   readme)
            return _run_check(check_repo, base, check_repo.check_sensitive_tiebreak_docs)

        plain = "# Media sensitive\n\nSee [tie-break](references/tie-break.md).\n"
        fails = fails_for(plain, OLD_SENSITIVE_TIEBREAK)
        text = " ".join(" ".join(fails).split()).lower()
        if "empty by construction" not in text or "deletes before recording" not in text:
            msgs.append("tiebreak: old reference docs did not fail both claims: %r" % fails)
        fails = fails_for(plain, FIXED_SENSITIVE_TIEBREAK)
        if fails:
            msgs.append("tiebreak: fixed reference docs still fail: %r" % fails)
        fails = fails_for(plain.replace("See", "The queue is empty by construction.\n\nSee"),
                          FIXED_SENSITIVE_TIEBREAK)
        if not any("empty by construction" in f for f in fails):
            msgs.append("tiebreak: SKILL.md old claim did not fail: %r" % fails)
        fails = fails_for(
            plain, FIXED_SENSITIVE_TIEBREAK,
            readme="# media-sensitive\n\n`revisar` exige detector sugestivo + "
                   "segunda opinião >= 0.30 (fila do tie-break vazia por construção).\n")
        if not any("queue is empty by construction" in f or
                   "requires a suggestive detector" in f for f in fails):
            msgs.append("tiebreak: README old claim did not fail: %r" % fails)
    finally:
        shutil.rmtree(base, ignore_errors=True)
    return msgs


EXIT_SKILL = """---
name: x
description: Synthetic exit-code fixture.
---

## Exit codes

| Code | Meaning | Read next |
|---|---|---|
| 3 | refused | plan.json |
"""


def _case_exit_tests(check_repo):
    msgs = []
    base = tempfile.mkdtemp(prefix="skill-contract-exit-")
    try:
        _make_plugin(base, "x", EXIT_SKILL,
                     scripts={"s.py": "import sys\nsys.exit(3)\n"},
                     tests={"run_tests.py": "print('no assertion yet')\n"})
        fails = _run_check(check_repo, base, check_repo.check_exit_codes)
        if not any("no behaviour test that produces them" in f for f in fails):
            msgs.append("exit: missing behaviour test did not fail: %r" % fails)
        _write(os.path.join(base, "plugins", "x", "tests", "run_tests.py"),
               "p = object()\nassert p.returncode == 3\n")
        fails = _run_check(check_repo, base, check_repo.check_exit_codes)
        if fails:
            msgs.append("exit: exact behaviour assertion still fails: %r" % fails)
    finally:
        shutil.rmtree(base, ignore_errors=True)
    return msgs


def run_all():
    import check_repo
    failures = []
    for case in (_case_consent, _case_budget, _case_sibling_owner,
                 _case_exit_tests, _case_tiebreak_docs):
        try:
            failures.extend(case(check_repo))
        except Exception as exc:  # noqa: BLE001
            failures.append("%s raised %r" % (case.__name__, exc))
    return ["skill-contract: " + msg for msg in failures]


if __name__ == "__main__":
    errs = run_all()
    for e in errs:
        print("FAIL: " + e)
    print("test_skill_contract: %d failure(s)" % len(errs))
    sys.exit(1 if errs else 0)
