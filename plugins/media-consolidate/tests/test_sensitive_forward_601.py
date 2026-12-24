#!/usr/bin/env python3
"""SENS-SPAWN-PERF (#601) forwarding for media-consolidate: the sensitive
stage accepts and forwards --gpu-provider and --hwaccel to media-sensitive's
scan (scan-only: apply.py decodes nothing), keeping every existing flag.

Run: python3 -I plugins/media-consolidate/tests/test_sensitive_forward_601.py
Fail-before: on the pre-fix consolidate.py --gpu-provider/--hwaccel are not in
ALLOWLIST/SCAN_ONLY_OPTS/OPT_WITH_VALUE, check_stage_opts refuses them and the
scan never reaches the sibling.
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
PLUGIN = os.path.dirname(HERE)
SCRIPTS = os.path.join(PLUGIN, "skills", "media-consolidate", "scripts")
sys.path.insert(0, SCRIPTS)
import consolidate as con  # noqa: E402

FAILED = []
CHECKS = [0]


def check(msg, cond, detail=""):
    CHECKS[0] += 1
    if cond:
        print("ok   %s" % msg)
    else:
        FAILED.append(msg)
        print("FAIL %s %s" % (msg, detail))


def con_cli(*args):
    return subprocess.run([sys.executable, "-I", os.path.join(SCRIPTS, "consolidate.py")]
                          + list(args), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          universal_newlines=True, timeout=600)


def make_sensitive_stub(base):
    root = os.path.join(base, "601-stub")
    d = os.path.join(root, "media-sensitive")
    scripts = os.path.join(d, "scripts")
    os.makedirs(scripts, exist_ok=True)
    with open(os.path.join(d, "SKILL.md"), "w", encoding="utf-8") as fh:
        fh.write("---\nname: media-sensitive\ndescription: stub sibling for "
                 "media-consolidate tests\nmetadata:\n  version: \"1.0.0\"\n---\n")
    with open(os.path.join(scripts, "exclusion.py"), "w", encoding="utf-8") as fh:
        fh.write("# S09 exclusion marker (capability probe)\n")
    with open(os.path.join(scripts, "scan.py"), "w", encoding="utf-8") as fh:
        fh.write("#!/usr/bin/env python3\n"
                 "import json, os, sys\n"
                 "a = sys.argv[1:]\n"
                 "out = a[a.index('--out') + 1]\n"
                 "os.makedirs(out, exist_ok=True)\n"
                 "json.dump(a, open(os.path.join(out, 'scan_argv.json'), 'w'))\n"
                 "json.dump({'schema': 1, 'tool': 'media-sensitive', 'version': '1.0.0',\n"
                 "           'settings': {}, 'units': [], 'summary': {}, 'skipped': [],\n"
                 "           'excluded': []},\n"
                 "          open(os.path.join(out, 'plan.json'), 'w'))\n"
                 "open(os.path.join(out, 'summary.txt'), 'w').write('stub\\n')\n"
                 "print('stub scanned: ' + out)\n")
    with open(os.path.join(scripts, "apply.py"), "w", encoding="utf-8") as fh:
        fh.write("#!/usr/bin/env python3\n"
                 "import json, os, sys\n"
                 "a = sys.argv[1:]\n"
                 "json.dump(a, open(os.path.join(os.path.dirname(a[0]), "
                 "'apply_argv.json'), 'w'))\n"
                 "print('stub apply ok')\n")
    with open(os.path.join(scripts, "undo.py"), "w", encoding="utf-8") as fh:
        fh.write("#!/usr/bin/env python3\nprint('stub undo ok')\n")
    with open(os.path.join(scripts, "fetch_models.py"), "w", encoding="utf-8") as fh:
        fh.write("#!/usr/bin/env python3\nprint('stub fetch')\n")
    return root


def main():
    tmp = tempfile.mkdtemp(prefix="cons601_")
    try:
        # ---- pure allowlist / split_opts contract ----
        for flag in ("--gpu-provider", "--hwaccel"):
            check("allowlist: %s allowed for sensitive" % flag,
                  flag in con.ALLOWLIST["sensitive"])
            check("scan-only: %s listed for sensitive scan" % flag,
                  flag in con.SCAN_ONLY_OPTS["sensitive"])
            check("value: %s consumes its value" % flag,
                  flag in con.OPT_WITH_VALUE)
        check("apply: sensitive decode/inference flags stay out of BOTH_OPTS",
              "--gpu-provider" not in con.BOTH_OPTS.get("sensitive", set())
              and "--hwaccel" not in con.BOTH_OPTS.get("sensitive", set()))
        for flag, val in (("--gpu-provider", "cuda"), ("--hwaccel", "cuda")):
            try:
                con.check_stage_opts("sensitive", [flag, val])
                ok = True
            except SystemExit:
                ok = False
            check("check_stage_opts accepts sensitive %s %s" % (flag, val), ok)
        scan_o, apply_o = con.split_opts(
            "sensitive", ["--gpu-provider", "cuda", "--hwaccel", "cuda",
                          "--no-second-opinion", "--exclude-list", "list.txt"])
        check("split_opts: new flags + existing flags reach the sensitive scan",
              scan_o == ["--gpu-provider", "cuda", "--hwaccel", "cuda",
                         "--no-second-opinion", "--exclude-list", "list.txt"]
              and apply_o == [], "scan=%r apply=%r" % (scan_o, apply_o))

        # ---- CLI: scan sensitive forwards both flags to the sibling ----
        root = os.path.join(tmp, "601")
        src = os.path.join(root, "src")
        dest = os.path.join(root, "dest")
        os.makedirs(src)
        os.makedirs(dest)
        with open(os.path.join(src, "note.txt"), "w", encoding="utf-8") as fh:
            fh.write("x")
        stub = make_sensitive_stub(tmp)
        state = os.path.join(root, "state")
        p = con_cli("init", "--state", state, "--source", src, "--dest", dest,
                    "--tz", "America/Sao_Paulo", "--work-mode", "in-place",
                    "--min-age", "0", "--skip", "repair", "--skip", "dedup",
                    "--skills-dir", stub)
        check("init ok for sensitive forwarding fixture", p.returncode == 0,
              "rc=%d %s" % (p.returncode, (p.stderr or p.stdout)[-400:]))
        pdir = os.path.join(state, "plans", "04-sensitive")
        scan_argv = os.path.join(pdir, "scan_argv.json")
        p = con_cli("scan", "--state", state, "sensitive", "--gpu-provider", "cuda",
                    "--hwaccel", "cuda", "--no-second-opinion")
        check("scan sensitive accepts --gpu-provider/--hwaccel (rc 0)",
              p.returncode == 0, "rc=%d %s" % (p.returncode, (p.stderr or p.stdout)[-500:]))
        argv = json.load(open(scan_argv, encoding="utf-8")) if os.path.isfile(scan_argv) else []
        check("scan sensitive forwards --gpu-provider cuda to media-sensitive",
              "--gpu-provider" in argv and argv[argv.index("--gpu-provider") + 1] == "cuda",
              repr(argv))
        check("scan sensitive forwards --hwaccel cuda and keeps existing flags",
              "--hwaccel" in argv and argv[argv.index("--hwaccel") + 1] == "cuda"
              and "--no-second-opinion" in argv, repr(argv))
        st = json.load(open(os.path.join(state, "consolidate.json"), encoding="utf-8"))
        rec_argv = (st.get("stages", {}).get("sensitive", {}).get("scan") or {}).get("argv") or []
        check("state records the forwarded sensitive scan argv",
              "--gpu-provider" in rec_argv and "--hwaccel" in rec_argv, repr(rec_argv))

        # = spelling is forwarded verbatim (no value swallowing)
        p = con_cli("scan", "--state", state, "sensitive", "--gpu-provider=coreml",
                    "--hwaccel=d3d11va")
        argv = json.load(open(scan_argv, encoding="utf-8")) if os.path.isfile(scan_argv) else []
        check("scan sensitive forwards --gpu-provider=VALUE / --hwaccel=VALUE verbatim",
              p.returncode == 0 and "--gpu-provider=coreml" in argv
              and "--hwaccel=d3d11va" in argv,
              "rc=%d argv=%r" % (p.returncode, argv))
        p = con_cli("rescan", "--state", state, "sensitive", "--gpu-provider", "cuda",
                    "--hwaccel", "cuda")
        argv = json.load(open(scan_argv, encoding="utf-8")) if os.path.isfile(scan_argv) else []
        check("rescan sensitive forwards --gpu-provider/--hwaccel too",
              p.returncode == 0 and "--gpu-provider" in argv and "--hwaccel" in argv,
              "rc=%d argv=%r" % (p.returncode, argv))

        # ---- dry-run/apply: scan-only flags are NOT sent to apply.py ----
        apply_argv = os.path.join(pdir, "apply_argv.json")
        p = con_cli("dry-run", "--state", state, "sensitive", "--disposition", "rename")
        check("dry-run sensitive ok", p.returncode == 0,
              "rc=%d %s" % (p.returncode, (p.stderr or p.stdout)[-400:]))
        aargv = json.load(open(apply_argv, encoding="utf-8")) if os.path.isfile(apply_argv) else []
        check("dry-run sensitive apply argv has no scan-only decode/gpu flags",
              "--gpu-provider" not in aargv and "--hwaccel" not in aargv
              and "--disposition" in aargv, repr(aargv))
        st = json.load(open(os.path.join(state, "consolidate.json"), encoding="utf-8"))
        dry_opts = st.get("stages", {}).get("sensitive", {}).get("dry_run_opts") or []
        check("dry_run_opts excludes the scan-only flags",
              "--gpu-provider" not in dry_opts and "--hwaccel" not in dry_opts,
              repr(dry_opts))

        # ---- docs: SKILL / stages / DEVLOG mention the forwarding ----
        skill = open(os.path.join(PLUGIN, "skills", "media-consolidate", "SKILL.md"),
                     encoding="utf-8").read()
        stages = open(os.path.join(PLUGIN, "skills", "media-consolidate", "references",
                                   "stages.md"), encoding="utf-8").read()
        devlog = open(os.path.join(PLUGIN, "DEVLOG.md"), encoding="utf-8").read()
        check("docs: SKILL.md documents sensitive --gpu-provider/--hwaccel forwarding",
              "--gpu-provider" in skill and "--hwaccel" in skill
              and "sensitive" in skill)
        check("docs: stages.md documents the sensitive forwarding (scan-only)",
              "--gpu-provider" in stages and "--hwaccel" in stages
              and "04-sensitive" in stages)
        check("docs: DEVLOG logs the #601 forwarding loop",
              "#601" in devlog and "--gpu-provider" in devlog)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    print("checks: %d, failures: %d" % (CHECKS[0], len(FAILED)))
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
