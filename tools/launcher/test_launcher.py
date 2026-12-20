#!/usr/bin/env python3
"""Fail-before + gate tests for tools/launcher (issues #210, #230).

Every check here failed on the pre-fix code and must pass with the fix.
Style follows the repo: run_all() returns failure strings; exit 0 = pass.
Synthetic paths only.

Run: python3 -I tools/launcher/test_launcher.py
Python 3.9+ standard library only.
"""
import ast
import contextlib
import io
import os
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, "tools", "launcher"))

failures = []


def fail(msg):
    failures.append("test_launcher: " + msg)


def need_launcher():
    try:
        import launcher as L
        if not hasattr(L, "_real_spawn"):
            L._real_spawn = L._spawn  # fail-before stash, restored by tests
        return L
    except Exception as exc:  # fail-before: module missing on main
        fail("cannot import launcher: %r" % (exc,))
        return None


def tail(argv, isolated=True):
    """Argv without the interpreter prefix (1 item bare, 2 with -I)."""
    return argv[2:] if isolated else argv[1:]


def t_organize_scan_parity():
    L = need_launcher()
    if not L:
        return
    argv = L.b_organize_scan(["FOTOS"], "ORGANIZADAS", "PLANO", "America/Sao_Paulo")
    got = tail(argv, True)
    want = ["scripts/scan.py", "FOTOS", "--dest", "ORGANIZADAS",
            "--out", "PLANO", "--tz", "America/Sao_Paulo"]
    if got != want:
        fail("organize scan != docs SKILL.md: %r != %r" % (got, want))


def t_organize_apply_gates():
    L = need_launcher()
    if not L:
        return
    dry = L.b_organize_apply("PLANO/plan.json", mode="copy", apply=False)
    if "--apply" in dry:
        fail("organize apply dry-run must not contain --apply")
    if "--mode" not in dry or "copy" not in dry:
        fail("organize apply must spell --mode copy: %r" % (dry,))
    exe = L.b_organize_apply("PLANO/plan.json", mode="copy", apply=True)
    if exe[-1] != "--apply":
        fail("organize apply exec must end with --apply: %r" % (exe,))
    try:
        L.b_organize_apply("PLANO/plan.json", apply=True, dry_run=True)
        fail("organize apply must refuse --apply + --dry-run together")
    except L.Refused:
        pass


def t_convert_scan_parity():
    L = need_launcher()
    if not L:
        return
    argv = L.b_convert_scan(["VIDEOS"], "PLANO")
    got = tail(argv, True)
    if got[:4] != ["scripts/scan.py", "VIDEOS", "--out", "PLANO"]:
        fail("convert scan != docs SKILL.md: %r" % (got,))
    argv2 = L.b_convert_scan(["V"], "P", include_excluded=True)
    if "--include-excluded" not in tail(argv2, True):
        fail("convert scan must pass --include-excluded through")


def t_convert_apply_parity():
    L = need_launcher()
    if not L:
        return
    dry = L.b_convert_apply("PLANO", apply=False)
    if "--apply" in dry or tail(dry, True)[0] != "scripts/apply.py":
        fail("convert apply dry-run != docs: %r" % (dry,))
    exe = L.b_convert_apply("PLANO", apply=True, only="a,b", limit=3)
    t = tail(exe, True)
    if "--apply" not in t or "--only" not in t or "--limit" not in t:
        fail("convert apply exec must carry --apply/--only/--limit: %r" % (t,))


def t_sensitive_bare_python():
    # SKILL.md documents sensitive WITHOUT -I (venv selection inside scan.py).
    # The launcher must reproduce that exact difference.
    L = need_launcher()
    if not L:
        return
    scan = L.b_sensitive_scan(["FOTOS"], "RELATORIO")
    if len(scan) < 3 or scan[1] == "-I":
        fail("sensitive scan must NOT use -I (docs use bare python): %r" % (scan,))
    if tail(scan, False)[:3] != ["scripts/scan.py", "FOTOS", "--out"]:
        fail("sensitive scan != docs SKILL.md: %r" % (scan,))
    ap = L.b_sensitive_apply("OUT/plan.json", disposition="rename",
                             tiers="sensitive", apply=False)
    if len(ap) >= 2 and ap[1] == "-I":
        fail("sensitive apply must NOT use -I: %r" % (ap,))
    t = tail(ap, False)
    if "--disposition" not in t or "rename" not in t or "--tiers" not in t:
        fail("sensitive apply must spell --disposition/--tiers: %r" % (t,))
    if "--apply" in t:
        fail("sensitive apply dry-run must not contain --apply")


def t_repair_parity():
    L = need_launcher()
    if not L:
        return
    dg = L.b_repair_diagnose("COPIA.mov", apple=False, full=False, json=True)
    if tail(dg, True) != ["scripts/diagnose.py", "COPIA.mov", "--json"]:
        fail("repair diagnose != docs: %r" % (dg,))
    rp = L.b_repair_replace("ORIG", "FIXA.mp4", "abc123", dry_run=True)
    t = tail(rp, True)
    if t[:4] != ["scripts/replace_original.py", "ORIG", "FIXA.mp4",
                 "--expect-sha256"] or "--dry-run" not in t:
        fail("repair replace != docs: %r" % (t,))


def t_doctor_parity():
    L = need_launcher()
    if not L:
        return
    argv, _ = L.b_doctor("media-organize", platform="posix")
    if argv != ["bash", "scripts/check_prereqs.sh", "--json"]:
        fail("posix doctor != docs: %r" % (argv,))
    argv, _ = L.b_doctor("media-organize", platform="win32")
    if "-VerifyOnly" not in argv or not any(
            str(a).endswith("win-setup.ps1") for a in argv):
        fail("windows doctor must be win-setup.ps1 -VerifyOnly: %r" % (argv,))


def t_consent_gate():
    L = need_launcher()
    if not L:
        return
    calls = []
    L._spawn = lambda argv, cwd: calls.append((argv, cwd)) or (0, "ok", "")
    try:
        argv = L.b_convert_apply("PLANO", apply=True)
        try:
            L.run(argv, cwd=ROOT, log_dir=tempfile.mkdtemp(), consent="nao")
            fail("destructive run without APLICAR consent must be refused")
        except L.Refused:
            pass
        if calls:
            fail("refused run must not spawn any process")
        L.run(argv, cwd=ROOT, log_dir=tempfile.mkdtemp(), consent="APLICAR")
        if len(calls) != 1:
            fail("consented run must spawn exactly once")
    finally:
        L._spawn = L._real_spawn


def t_dryrun_gate():
    L = need_launcher()
    if not L:
        return
    order = []
    L._spawn = lambda argv, cwd: order.append(list(argv)) or (0, "ok", "")
    try:
        dry = L.b_convert_apply("PLANO", apply=False)
        exe = L.b_convert_apply("PLANO", apply=True)
        try:
            L.apply_with_gates(dry, exe, cwd=ROOT,
                               log_dir=tempfile.mkdtemp(), consent="errado")
            fail("apply_with_gates with wrong token must be refused")
        except L.Refused:
            pass
        if order:
            fail("refused apply must not spawn (wrong token)")
        L.apply_with_gates(dry, exe, cwd=ROOT,
                           log_dir=tempfile.mkdtemp(), consent="APLICAR")
        if len(order) != 2 or "--apply" in order[0] or "--apply" not in order[1]:
            fail("gated apply must run dry-run first, then --apply: %r" % (order,))
        # dry-run failure blocks the real apply
        order.clear()
        L._spawn = lambda argv, cwd: (1, "dry failed", "") if "--apply" not in argv \
            else (0, "ok", "")
        try:
            L.apply_with_gates(dry, exe, cwd=ROOT,
                               log_dir=tempfile.mkdtemp(), consent="APLICAR")
            fail("failed dry-run must block --apply")
        except L.Refused:
            pass
    finally:
        L._spawn = L._real_spawn


def t_log_gate():
    L = need_launcher()
    if not L:
        return
    L._spawn = lambda argv, cwd: (0, "hello-log", "")
    try:
        tmp = tempfile.mkdtemp()
        argv = L.b_convert_scan(["V"], "P")
        path, rc = L.run(argv, cwd=ROOT, log_dir=tmp)
        if rc != 0:
            fail("run must report the subprocess exit code")
            return
        if not os.path.isfile(path):
            fail("run must write a log file")
            return
        with open(path, encoding="utf-8") as fh:
            body = fh.read()
        if "hello-log" not in body or "exit-code: 0" not in body:
            fail("log must hold stdout + exit code")
        if "scripts/scan.py" not in body:
            fail("log must hold the executed command")
        # unwritable log dir refuses BEFORE spawning
        L._spawn = lambda argv, cwd: (_ for _ in ()).throw(AssertionError("spawned"))
        try:
            L.run(argv, cwd=ROOT,
                  log_dir=os.path.join(tmp, "no", "such", "dir", "x" * 300))
            fail("run with an impossible log dir must be refused")
        except L.Refused:
            pass
    finally:
        L._spawn = L._real_spawn


def t_no_network_and_stdlib():
    L = need_launcher()
    if not L:
        return
    src = os.path.join(os.path.dirname(os.path.abspath(__file__)), "launcher.py")
    tree = ast.parse(open(src, encoding="utf-8").read())
    mods = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            mods.update(a.name.split(".")[0] for a in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            mods.add(node.module.split(".")[0])
    banned = {"socket", "ssl", "urllib", "http", "ftplib", "smtplib",
              "xmlrpc", "webbrowser", "asyncio"}
    found = mods & banned
    if found:
        fail("launcher must be offline, found network imports: %r" % (sorted(found),))
    try:
        stdlib = sys.stdlib_module_names
    except AttributeError:
        stdlib = None
    if stdlib is not None:
        extra = {m for m in mods if m not in stdlib}
        if extra:
            fail("launcher must be stdlib-only, found: %r" % (sorted(extra),))


def t_windows_quoting():
    L = need_launcher()
    if not L:
        return
    shown = L.preview(["prog", "D:\\Minhas fotos\\a.jpg", "--out", "C:\\Plano"])
    if "Minhas fotos" not in shown:
        fail("preview must show spaced paths: %r" % (shown,))
    if '"D:\\Minhas fotos\\a.jpg"' not in shown and "'D:\\Minhas fotos" not in shown:
        fail("preview must quote spaced paths: %r" % (shown,))


def t_purge_gate():
    L = need_launcher()
    if not L:
        return
    calls = []
    L._spawn = lambda argv, cwd: calls.append(list(argv)) or (0, "TOKEN-X", "")
    try:
        lst = L.b_sensitive_purge("OUT/journal.jsonl")
        if "--yes" in lst or "--confirm" in lst:
            fail("purge listing must not carry --yes/--confirm: %r" % (lst,))
        do = L.b_sensitive_purge("OUT/journal.jsonl", yes=True, confirm="TOKEN-X")
        if "--yes" not in do or "TOKEN-X" not in do:
            fail("purge exec must carry --yes --confirm TOKEN: %r" % (do,))
        try:
            L.run(do, cwd=ROOT, log_dir=tempfile.mkdtemp(), consent="APLICAR")
            fail("purge exec with a mismatched token must be refused")
        except L.Refused:
            pass
        if calls:
            fail("refused purge must not spawn")
    finally:
        L._spawn = L._real_spawn


def t_cwd_is_skill_dir():
    # End-to-end learning (#210): commands run with cwd = the SKILL folder
    # (docs spell `scripts/scan.py`), never scripts/ itself.
    L = need_launcher()
    if not L:
        return
    for skill in ("media-organize", "media-convert",
                  "media-sensitive", "media-repair"):
        root = L.skill_dir(skill)
        if L.scripts_dir(skill) != os.path.join(root, "scripts"):
            fail("scripts_dir must be skill_dir/scripts for %s" % skill)
        if not os.path.isfile(os.path.join(root, "SKILL.md")):
            fail("skill_dir must hold SKILL.md: %s" % root)


def t_scripts_exist():
    L = need_launcher()
    if not L:
        return
    for skill, script in L.referenced_scripts():
        p = os.path.join(ROOT, "plugins", skill, "skills", skill, "scripts", script)
        if not os.path.isfile(p):
            fail("builder references missing script: %s" % p)


def t_outside_root_gate():
    L = need_launcher()
    if not L:
        return
    tmp = tempfile.mkdtemp()
    root = os.path.join(tmp, "LIB")
    os.makedirs(root)
    inside = os.path.join(root, "RELATORIO")
    try:
        L.check_outside_roots([root], inside)
        fail("OUT inside a scanned root must be refused")
    except L.Refused:
        pass
    L.check_outside_roots([root], os.path.join(tmp, "RELATORIO"))  # must not raise


# ---------------- issue #230 regression tests (fail on pre-fix code) ------


def t_230_extra_apply_never_in_dryrun():
    # GUI "Extra flags (verbatim)" carrying --apply must not turn the
    # dry-run into a real apply: the sanitizer refuses it, and
    # apply_with_gates refuses a dry argv that carries --apply.
    L = need_launcher()
    if not L:
        return
    try:
        L.sanitize_extra("--jobs 4")
    except L.Refused:
        fail("benign extra flags must be accepted")
        return
    for bad in ("--apply", "--yes", "--confirm TOKEN",
                "--purge-quarantine", "--no-backup", "--confirm=TOKEN"):
        try:
            L.sanitize_extra(bad)
            fail("extra flags must refuse %r" % bad)
        except L.Refused:
            pass
    dry = L.b_convert_apply("PLANO", apply=False)
    poisoned = list(dry) + ["--apply"]
    calls = []
    L._spawn = lambda argv, cwd: calls.append(list(argv)) or (0, "ok", "")
    try:
        try:
            L.apply_with_gates(poisoned, list(dry) + ["--apply"], cwd=ROOT,
                               log_dir=tempfile.mkdtemp(),
                               consent=L.CONSENT_TOKEN)
            fail("dry argv carrying --apply must be refused before spawning")
        except L.Refused:
            pass
        if calls:
            fail("poisoned dry-run must not spawn any process")
    finally:
        L._spawn = L._real_spawn


def t_230_undo_needs_consent():
    # undo moves/removes files: without --dry-run it needs consent.
    L = need_launcher()
    if not L:
        return
    calls = []
    L._spawn = lambda argv, cwd: calls.append(list(argv)) or (0, "ok", "")
    try:
        for undo in (L.b_organize_undo("J/journal.jsonl"),
                     L.b_convert_undo("P", dry_run=False),
                     L.b_sensitive_undo("J/journal.jsonl")):
            if not L.is_destructive(undo):
                fail("undo without --dry-run must be destructive: %r" % (undo,))
            try:
                L.run(undo, cwd=ROOT, log_dir=tempfile.mkdtemp())
                fail("undo without consent must be refused: %r" % (undo,))
            except L.Refused:
                pass
        if calls:
            fail("refused undo runs must not spawn")
        dry_undo = L.b_organize_undo("J/journal.jsonl", dry_run=True)
        if L.is_destructive(dry_undo):
            fail("undo --dry-run must stay non-destructive")
        L.run(dry_undo, cwd=ROOT, log_dir=tempfile.mkdtemp())
        if len(calls) != 1:
            fail("undo --dry-run must run freely, exactly once")
        calls.clear()
        L.run(L.b_organize_undo("J/journal.jsonl"), cwd=ROOT,
              log_dir=tempfile.mkdtemp(), consent=L.CONSENT_TOKEN)
        if len(calls) != 1:
            fail("consented undo must run exactly once")
    finally:
        L._spawn = L._real_spawn


def t_230_exit_code_propagated():
    # run() reports the exit code and main() returns it (no more silent 0).
    L = need_launcher()
    if not L:
        return
    L._spawn = lambda argv, cwd: (3, "boom", "")
    try:
        path, rc = L.run(L.b_convert_scan(["V"], "P"), cwd=ROOT,
                         log_dir=tempfile.mkdtemp())
        if rc != 3:
            fail("run must return the subprocess exit code, got %r" % (rc,))
        tmp = tempfile.mkdtemp()
        root = os.path.join(tmp, "LIB")
        os.makedirs(root)
        out = os.path.join(tmp, "PLANO")
        logs = os.path.join(tmp, "logs")
        rc = L.main(["c-scan", root, "--out", out, "--run",
                     "--cwd", tmp, "--log-dir", logs])
        if rc != 3:
            fail("main must return the command exit code, got %r" % (rc,))
    finally:
        L._spawn = L._real_spawn
    L._spawn = lambda argv, cwd: (0, "ok", "")
    try:
        tmp = tempfile.mkdtemp()
        root = os.path.join(tmp, "LIB")
        os.makedirs(root)
        rc = L.main(["c-scan", root, "--out", os.path.join(tmp, "PLANO"),
                     "--run", "--cwd", tmp,
                     "--log-dir", os.path.join(tmp, "logs")])
        if rc != 0:
            fail("main must return 0 on success, got %r" % (rc,))
    finally:
        L._spawn = L._real_spawn


def t_230_replace_placeholder_hash_refused():
    # The GUI must ask for the real hash; the placeholder never executes.
    L = need_launcher()
    if not L:
        return
    try:
        L.b_repair_replace("O", "F", "HASH-DO-PASSO-1")
        fail("placeholder hash must be refused by the builder")
    except L.Refused:
        pass
    for bad in ("", "HASH-DO-PASSO-1", "xyz", "ab" * 10):
        try:
            L.check_expect_sha256(bad)
            fail("hash field must refuse %r" % bad)
        except L.Refused:
            pass
    good = "ab" * 32
    if L.check_expect_sha256("  %s  " % good) != good:
        fail("hash field must accept a 64-hex sha256")


def t_230_convert_scan_g5_and_flags():
    # G5 reaches c-scan, and c-scan is 1:1 with SKILL.md
    # (--cache/--jobs/--exclude-list/--hwaccel).
    L = need_launcher()
    if not L:
        return
    tmp = tempfile.mkdtemp()
    root = os.path.join(tmp, "LIB")
    os.makedirs(root)
    try:
        L.main(["c-scan", root, "--out", os.path.join(root, "PLANO")])
        fail("c-scan with OUT inside the root must be refused (G5)")
    except L.Refused:
        pass
    except SystemExit as exc:
        fail("c-scan G5 must raise Refused, not SystemExit(%r)" % (exc,))
    argv = L.b_convert_scan(["V"], "P", cache="C", jobs=4,
                            exclude_list="X", hwaccel="off")
    t = argv[2:] if argv[1] == "-I" else argv[1:]
    for flag in ("--cache", "--jobs", "--exclude-list", "--hwaccel"):
        if flag not in t:
            fail("convert scan must pass %s through: %r" % (flag, t))
    ns = L.build_parser().parse_args(
        ["c-scan", "V", "--out", "P", "--cache", "C", "--jobs", "4",
         "--exclude-list", "X", "--hwaccel", "off"])
    if (ns.cache, ns.jobs, ns.exclude_list, ns.hwaccel) != (
            "C", "4", "X", "off"):
        fail("c-scan CLI must accept the SKILL.md flags: %r" % (ns,))


def t_230_doctor_respects_cwd():
    # doctor --cwd/--log-dir win over the skill dir and the temp dir.
    L = need_launcher()
    if not L:
        return
    seen = {}

    def _fake(argv, cwd):
        seen["cwd"] = cwd
        return (0, "ok", "")

    L._spawn = _fake
    try:
        tmp = tempfile.mkdtemp()
        cwd = os.path.join(tmp, "work")
        os.makedirs(cwd)
        logs = os.path.join(tmp, "logs")
        rc = L.main(["doctor", "--skill", "media-organize", "--run",
                     "--cwd", cwd, "--log-dir", logs])
        if rc != 0:
            fail("doctor --run must return 0 on success")
        if seen.get("cwd") != cwd:
            fail("doctor must run with --cwd, got %r" % (seen.get("cwd"),))
        if not os.path.isdir(logs) or not os.listdir(logs):
            fail("doctor must log under --log-dir, not the temp dir")
    finally:
        L._spawn = L._real_spawn


def t_230_log_names_unique():
    # Microsecond stamps: two runs in the same second never share a log.
    L = need_launcher()
    if not L:
        return
    L._spawn = lambda argv, cwd: (0, "ok", "")
    try:
        tmp = tempfile.mkdtemp()
        argv = L.b_convert_scan(["V"], "P")
        p1, _ = L.run(argv, cwd=ROOT, log_dir=tmp, op="uniq")
        p2, _ = L.run(argv, cwd=ROOT, log_dir=tmp, op="uniq")
        if p1 == p2:
            fail("back-to-back runs must not share a log path")
        if not (os.path.isfile(p1) and os.path.isfile(p2)):
            fail("both run logs must exist on disk")
        # Freeze the clock (Windows datetime.now() can repeat): a collision
        # must allocate a distinct file instead of overwriting the first log.
        real_datetime = L.datetime

        class _FixedDateTime(real_datetime.datetime):
            @classmethod
            def now(cls, tz=None):
                return cls(2026, 1, 2, 3, 4, 5, 123456)

        class _FixedDatetimeModule(object):
            datetime = _FixedDateTime

        L.datetime = _FixedDatetimeModule()
        try:
            p3, _ = L.run(argv, cwd=ROOT, log_dir=tmp, op="uniq")
            p4, _ = L.run(argv, cwd=ROOT, log_dir=tmp, op="uniq")
            if p3 == p4:
                fail("same-timestamp runs must not share a log path")
            if not (os.path.isfile(p3) and os.path.isfile(p4)):
                fail("same-timestamp logs must both exist on disk")
        finally:
            L.datetime = real_datetime
    finally:
        L._spawn = L._real_spawn


# ---------------- issue #287 regression tests (fail on pre-fix code) ------


def t_287_extra_prefix_refused():
    # The GUI "Extra flags" box carrying a PREFIX of a banned flag must be
    # refused: argparse would otherwise expand it (--appl -> --apply) and
    # the run would execute in apply mode without dry-run or consent.
    L = need_launcher()
    if not L:
        return
    for bad in ("--appl", "--app", "--appl=1", "--ye", "--yes=x",
                "--purge", "--purge-q", "--purge-quarantine=x",
                "--conf", "--confirm", "--conf=TOKEN",
                "--no-back", "--no-backup=x"):
        try:
            L.sanitize_extra(bad)
            fail("extra flags must refuse the banned prefix %r" % bad)
        except L.Refused:
            pass
    for good in ("--jobs 4", "--limit 3", "--mode copy", "--layout year",
                 "--tz America/Sao_Paulo", "--dry-run", "--set-file-date"):
        try:
            L.sanitize_extra(good)
        except L.Refused:
            fail("benign extra flags must stay accepted: %r" % good)
            return
    try:
        L.with_extra(L.b_convert_apply("PLANO", apply=False), "--appl")
        fail("with_extra must propagate the prefix refusal")
    except L.Refused:
        pass


def t_287_is_destructive_prefix():
    L = need_launcher()
    if not L:
        return
    if not L.is_destructive(["py", "-I", "scripts/apply.py", "P", "--appl"]):
        fail("--appl must count as destructive")
    if not L.is_destructive(["py", "-I", "scripts/apply.py", "P", "--appl=x"]):
        fail("--appl=x must count as destructive")
    if not L.is_destructive(["py", "scripts/apply.py",
                             "--purge-q", "--journal", "J", "--ye"]):
        fail("--purge-q + --ye must count as destructive")
    undo_dry = L.b_organize_undo("J/journal.jsonl", dry_run=True)
    if L.is_destructive(undo_dry):
        fail("exact --dry-run undo must stay non-destructive")
    abbrev = [a if a != "--dry-run" else "--dry" for a in undo_dry]
    if not L.is_destructive(abbrev):
        fail("undo with --dry (not the exact --dry-run) must be destructive")
    if L.is_destructive(L.b_convert_scan(["V"], "P")):
        fail("read-only scan must stay non-destructive")
    rep = L.b_repair_replace("O", "F", "ab" * 32, apple=True, dry_run=True)
    if L.is_destructive(rep):
        fail("--apple (prefix-sibling of --apply) must not count: %r" % (rep,))


def t_287_run_and_gates_refuse_prefix():
    L = need_launcher()
    if not L:
        return
    calls = []
    L._spawn = lambda argv, cwd: calls.append(list(argv)) or (0, "ok", "")
    try:
        argv = L.b_convert_apply("PLANO", apply=False) + ["--appl"]
        try:
            L.run(argv, cwd=ROOT, log_dir=tempfile.mkdtemp(), consent="wrong")
            fail("run with --appl and a wrong consent must be refused")
        except L.Refused:
            pass
        if calls:
            fail("refused prefix run must not spawn any process")
        dry = L.b_convert_apply("PLANO", apply=False) + ["--appl"]
        exe = L.b_convert_apply("PLANO", apply=True)
        try:
            L.apply_with_gates(dry, exe, cwd=ROOT,
                               log_dir=tempfile.mkdtemp(),
                               consent=L.CONSENT_TOKEN)
            fail("dry argv carrying --appl must be refused before spawning")
        except L.Refused:
            pass
        if calls:
            fail("poisoned dry-run must not spawn any process")
        purg = (L.b_sensitive_purge("OUT/journal.jsonl")
                + ["--purge-q", "--ye", "--conf", "TOKEN-X"])
        try:
            L.run(purg, cwd=ROOT, log_dir=tempfile.mkdtemp(),
                  consent="APLICAR")
            fail("abbreviated purge with a mismatched token must be refused")
        except L.Refused:
            pass
        if calls:
            fail("refused purge must not spawn")
        L.run(purg, cwd=ROOT, log_dir=tempfile.mkdtemp(), consent="TOKEN-X")
        if len(calls) != 1:
            fail("abbreviated purge with the right token must run exactly once")
    finally:
        L._spawn = L._real_spawn


def t_287_cli_rejects_abbrev():
    L = need_launcher()
    if not L:
        return
    buf = io.StringIO()
    with contextlib.redirect_stderr(buf):
        for args in (["c-apply", "P", "--appl"],
                     ["c-apply", "P", "--onl", "a,b"],
                     ["o-apply", "P", "--set"],
                     ["s-purge", "--journal", "J", "--conf", "T"],
                     ["--g"]):
            try:
                L.build_parser().parse_args(args)
                fail("launcher CLI must reject the abbreviation %r (exit 2)"
                     % (args,))
            except SystemExit as exc:
                if exc.code != 2:
                    fail("launcher CLI %r exited %r, want 2" % (args, exc.code))
        ns = L.build_parser().parse_args(["c-apply", "P", "--apply"])
        if not ns.apply:
            fail("launcher CLI must still accept the full --apply flag")


def run_all():
    for name, fn in sorted(globals().items()):
        if not (name.startswith("t_") and callable(fn)):
            continue
        try:
            fn()
        except Exception as exc:  # a crashing test is a failure, not a pass
            fail("%s crashed: %r" % (name, exc))
    return failures


def main():
    for f in run_all():
        print("FAIL: " + f)
    print("test_launcher: %d failure(s)" % len(failures))
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
