#!/usr/bin/env python3
"""DECLUTTER-CONSOLIDATE (#642): optional declutter stage state machine.

Run: python3 -I plugins/media-consolidate/tests/test_declutter_642.py
Stub media-declutter sibling (no media needed): checks opt-in default off,
scan/dry-run token (labels bound), skip, apply, reverse-order undo refusal
and journal SHA binding. Existing flows without the flag stay unchanged.
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPTS = os.path.join(os.path.dirname(HERE), "skills", "media-consolidate", "scripts")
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
                          universal_newlines=True, timeout=180)


def token_of(proc):
    for line in (proc.stdout or "").splitlines():
        if line.startswith("CONFIRM TOKEN:"):
            return line.split(":", 1)[1].strip()
    return None


_APPLY = """#!/usr/bin/env python3
import json, os, sys
args = sys.argv[1:]
plan = args[0]
d = os.path.dirname(plan)
json.dump(args, open(os.path.join(d, 'apply_argv.json'), 'w'))
action = args[args.index('--action') + 1] if '--action' in args else 'quarantine'
if action == 'skip':
    if '--apply' in args:
        open(os.path.join(d, 'journal.jsonl'), 'a').close()
    print('skip: 0 unit(s) quarantined, 0 deleted')
    sys.exit(0)
if action == 'delete':
    print('PERMANENT DELETION - deleted at the user\\'s request cannot be undone.')
print('[dry-run] quarantine dummy -> _declutter/dummy')
print('Confirmation token: c0ffee11')
if '--apply' not in args:
    sys.exit(0)
if '--confirm' in args and args[args.index('--confirm') + 1] != 'c0ffee11':
    print('REFUSED: wrong confirmation token')
    sys.exit(1)
open(os.path.join(d, 'journal.jsonl'), 'a').write(
    json.dumps({'action': 'apply', 'unit': 'declutter:dummy', 'src': 'dummy',
                'dst': 'dummy_q', 'sha256': '0' * 64}) + '\\n')
print('done: 1 unit(s) quarantined, 0 refused')
"""

_SCAN = """#!/usr/bin/env python3
import json, os, sys
args = sys.argv[1:]
out = args[args.index('--out') + 1]
os.makedirs(out, exist_ok=True)
json.dump({'schema': 1, 'tool': 'media-declutter/declutter_scan.py',
           'rows': [{'path': '/x/a.png', 'class': 'junk-candidate',
                     'subclass': 'screenshot', 'reasons': ['usercomment_screenshot'],
                     'members': ['/x/a.png']}],
           'counts': {'review': 0, 'junk-candidate': 1}},
          open(os.path.join(out, 'plan.json'), 'w'))
open(os.path.join(out, 'summary.txt'), 'w').write('stub declutter\\n')
print('stub declutter scanned')
"""

_UNDO = """#!/usr/bin/env python3
import json, os, sys
args = sys.argv[1:]
journal = args[0]
d = os.path.dirname(journal)
json.dump(args, open(os.path.join(d, 'undo_argv.json'), 'w'))
if '--dry-run' in args:
    print('[dry-run] restore dummy_q -> dummy')
    print('would restore: 1 unit(s), 1 file(s)')
    sys.exit(0)
open(journal, 'a').write(json.dumps({'action': 'undo', 'dst': 'dummy_q',
                                     'src': 'dummy'}) + '\\n')
print('restored: 1 unit(s), 1 file(s)')
"""


def make_stub(base):
    d = os.path.join(base, "stub-skills", "media-declutter")
    scripts = os.path.join(d, "scripts")
    os.makedirs(scripts, exist_ok=True)
    with open(os.path.join(d, "SKILL.md"), "w", encoding="utf-8") as fh:
        fh.write("---\nname: media-declutter\ndescription: stub media-declutter\n"
                 "metadata:\n  version: \"1.0.0\"\n---\n")
    for name, body in (("declutter_scan.py", _SCAN), ("apply.py", _APPLY),
                       ("undo.py", _UNDO)):
        with open(os.path.join(scripts, name), "w", encoding="utf-8") as fh:
            fh.write(body)
    return os.path.join(base, "stub-skills")


def new_state(base, tag, with_declutter=False, extra=()):
    root = os.path.join(base, tag)
    src = os.path.join(root, "src")
    dest = os.path.join(root, "dest")
    os.makedirs(src, exist_ok=True)
    os.makedirs(dest, exist_ok=True)
    state = os.path.join(root, "state")
    stub = make_stub(root)
    args = ["init", "--state", state, "--source", src + "=src", "--dest", dest,
            "--tz", "America/Sao_Paulo", "--work-mode", "in-place", "--min-age", "0",
            "--skip", "repair", "--skip", "dedup", "--skip", "convert",
            "--skip", "sensitive", "--skills-dir", stub] + list(extra)
    if with_declutter:
        args.append("--with-declutter")
    p = con_cli(*args)
    check("%s: init rc=0" % tag, p.returncode == 0,
          "rc=%d %s" % (p.returncode, (p.stderr or p.stdout)[-400:]))
    return state, root


def mark_organize_skipped(state):
    path = os.path.join(state, "consolidate.json")
    with open(path, encoding="utf-8") as fh:
        doc = json.load(fh)
    doc["stages"]["organize"] = {"status": "skipped",
                                 "skip": {"at": "now", "reason": "stub"}}
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(doc, fh)


def real_sibling_contract(tmp):
    """Real media-declutter through consolidate: quarantine apply and delete."""
    if not shutil.which("ffmpeg") or not shutil.which("exiftool"):
        print("skip real sibling contract (ffmpeg/exiftool missing)")
        return
    ff = ["ffmpeg", "-nostdin", "-hide_banner", "-v", "error", "-y"]
    for tag, action, want_gone in (("realq", "quarantine", False),
                                   ("realdel", "delete", True)):
        root = os.path.join(tmp, tag)
        src = os.path.join(root, "src")
        dest = os.path.join(root, "dest")
        os.makedirs(src, exist_ok=True)
        os.makedirs(dest, exist_ok=True)
        shot = os.path.join(dest, "shot.png")
        subprocess.run(ff + ["-f", "lavfi", "-i", "color=red:size=32x24",
                             "-frames:v", "1", shot], check=True,
                       stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        subprocess.run(["exiftool", "-overwrite_original", "-q", "-q",
                        "-UserComment=Screenshot", shot], check=True,
                       stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        state = os.path.join(root, "state")
        p = con_cli("init", "--state", state, "--source", src + "=src",
                    "--dest", dest, "--tz", "America/Sao_Paulo",
                    "--work-mode", "in-place", "--min-age", "0",
                    "--skip", "repair", "--skip", "dedup", "--skip", "convert",
                    "--skip", "sensitive", "--with-declutter")
        check("%s: real init rc=0" % tag, p.returncode == 0,
              "rc=%d %s" % (p.returncode, p.stderr[-300:]))
        mark_organize_skipped(state)
        p = con_cli("scan", "--state", state, "declutter")
        check("%s: real scan declutter rc=0" % tag, p.returncode == 0,
              "rc=%d %s" % (p.returncode, p.stderr[-400:]))
        plan = json.load(open(os.path.join(state, "plans", "05-declutter",
                                           "plan.json"), encoding="utf-8"))
        check("%s: real scan lists the screenshot" % tag,
              len(plan.get("rows", [])) == 1,
              str(plan.get("counts")))
        labels = os.path.join(root, "labels.csv")
        with open(labels, "w", encoding="utf-8") as fh:
            fh.write("path,label,class,subclass,reasons\n%s,junk,junk-candidate,"
                     "screenshot,usercomment_screenshot\n" % shot)
        p = con_cli("dry-run", "--state", state, "declutter",
                    "--declutter-action", action, "--declutter-labels", labels)
        tok = token_of(p)
        if action == "delete":
            check("%s: real dry-run shows permanent deletion + token" % tag,
                  p.returncode == 0 and "PERMANENT DELETION" in (p.stdout or "")
                  and bool(tok), "rc=%d %s" % (p.returncode, (p.stdout or "")[-400:]))
        else:
            check("%s: real dry-run lists quarantine + token" % tag,
                  p.returncode == 0 and "-> " in (p.stdout or "")
                  and "_declutter" in (p.stdout or "") and bool(tok),
                  "rc=%d %s" % (p.returncode, (p.stdout or "")[-400:]))
        p = con_cli("apply", "--state", state, "declutter", "--confirm", tok or "x")
        check("%s: real apply declutter rc=0" % tag, p.returncode == 0,
              "rc=%d %s" % (p.returncode, p.stderr[-400:]))
        if want_gone:
            check("%s: real delete removed the approved file" % tag,
                  not os.path.exists(shot))
            p = con_cli("undo", "--state", state, "--to", "declutter", "--dry-run")
            check("%s: undo reports deletion as not restorable" % tag,
                  p.returncode == 0 and "cannot be restored" in (p.stdout or ""),
                  "rc=%d %s" % (p.returncode, (p.stdout or "")[-400:]))
        else:
            q = os.path.join(dest, "_declutter", "shot.png")
            check("%s: real apply quarantined whole unit" % tag,
                  not os.path.exists(shot) and os.path.isfile(q))
            p = con_cli("undo", "--state", state, "--to", "declutter", "--dry-run")
            utok = token_of(p)
            p = con_cli("undo", "--state", state, "--to", "declutter",
                        "--confirm", utok or "x")
            check("%s: real undo restored the file" % tag,
                  p.returncode == 0 and os.path.isfile(shot) and not os.path.exists(q),
                  "rc=%d %s" % (p.returncode, p.stderr[-400:]))


def main():
    tmp = tempfile.mkdtemp(prefix="cons642_")
    try:
        # 1. default flow: declutter absent (existing flows byte-identical)
        state, _root = new_state(tmp, "default")
        with open(os.path.join(state, "consolidate.json"), encoding="utf-8") as fh:
            doc = json.load(fh)
        check("default: declutter not in state stages",
              "declutter" not in doc["stages"], str(sorted(doc["stages"])))
        check("default: declutter not in stages_selected",
              "declutter" not in doc["config"]["stages_selected"])
        p = con_cli("status", "--state", state, "--json", "--shareable")
        check("default: shareable status omits declutter (identical output)",
              p.returncode == 0 and "declutter" not in (p.stdout or ""),
              (p.stdout or "")[-300:])
        p = con_cli("report", "--state", state, "--shareable")
        check("default: shareable report omits declutter",
              p.returncode == 0 and "declutter" not in (p.stdout or ""),
              (p.stdout or "")[-300:])
        p = con_cli("init", "--state", os.path.join(tmp, "skipdecl"),
                    "--source", os.path.join(tmp, "default", "src") + "=src",
                    "--dest", os.path.join(tmp, "skipdecl-dest"),
                    "--skip", "declutter", "--skip", "repair", "--skip", "dedup",
                    "--skip", "convert", "--skip", "sensitive")
        check("default: --skip declutter is accepted", p.returncode == 0,
              "rc=%d %s" % (p.returncode, p.stderr[-300:]))
        p = con_cli("skip", "--state", state, "declutter", "--reason", "x")
        with open(os.path.join(state, "consolidate.json"), encoding="utf-8") as fh:
            after_skip = json.load(fh)
        check("default: skip declutter refuses and leaves state unchanged",
              p.returncode == 2 and "declutter" not in after_skip["stages"],
              "rc=%d %s" % (p.returncode, p.stderr[-300:]))

        # 2. enabled stage: scan -> dry-run (labels bound) -> apply
        state, root = new_state(tmp, "enabled", with_declutter=True)
        mark_organize_skipped(state)
        with open(os.path.join(state, "consolidate.json"), encoding="utf-8") as fh:
            doc = json.load(fh)
        check("enabled: declutter recorded todo and selected",
              doc["stages"].get("declutter", {}).get("status") == "todo"
              and "declutter" in doc["config"]["stages_selected"])
        p = con_cli("next", "--state", state)
        check("enabled: next asks to scan declutter", (p.stdout or "").strip() == "scan declutter",
              p.stdout or "")
        p = con_cli("scan", "--state", state, "declutter", "--declutter-labels",
                    "x.csv")
        check("enabled: scan refuses dry-run-only declutter options (exit 2)",
              p.returncode == 2, "rc=%d %s" % (p.returncode, p.stderr[-200:]))
        p = con_cli("scan", "--state", state, "declutter")
        check("enabled: scan declutter rc=0", p.returncode == 0,
              "rc=%d %s" % (p.returncode, p.stderr[-400:]))
        labels = os.path.join(root, "labels.csv")
        with open(labels, "w", encoding="utf-8") as fh:
            fh.write("path,label\n/x/a.png,junk\n")
        p = con_cli("dry-run", "--state", state, "declutter",
                    "--declutter-labels", labels)
        tok = token_of(p)
        check("enabled: dry-run prints list + token", p.returncode == 0 and bool(tok)
              and "[dry-run] quarantine" in (p.stdout or ""),
              "rc=%d %s" % (p.returncode, (p.stdout or "")[-400:]))
        with open(os.path.join(state, "consolidate.json"), encoding="utf-8") as fh:
            doc = json.load(fh)
        di = doc["stages"]["declutter"]["dry_run"].get("declutter") or {}
        check("enabled: dry-run records action/labels/token/approved counts",
              di.get("action") == "quarantine" and di.get("labels") == os.path.abspath(labels)
              and di.get("labels_sha256") and di.get("token") == "c0ffee11"
              and di.get("approved") == {"junk": 1, "keep": 0}, str(di))
        # editing the labels after dry-run invalidates the token (exit 6)
        with open(labels, "a", encoding="utf-8") as fh:
            fh.write("/x/b.png,junk\n")
        p = con_cli("apply", "--state", state, "declutter", "--confirm", tok or "x")
        check("enabled: edited labels reject old token (exit 6)",
              p.returncode == 6, "rc=%d %s" % (p.returncode, p.stderr[-300:]))
        p = con_cli("dry-run", "--state", state, "declutter",
                    "--declutter-labels", labels)
        tok2 = token_of(p)
        check("enabled: fresh dry-run after label edit prints a new token",
              p.returncode == 0 and bool(tok2) and tok2 != tok,
              "rc=%d %s" % (p.returncode, (p.stdout or "")[-300:]))
        # apply forwards action/labels/token to the sibling
        p = con_cli("apply", "--state", state, "declutter", "--confirm", tok2 or "x")
        check("enabled: apply declutter rc=0", p.returncode == 0,
              "rc=%d %s" % (p.returncode, p.stderr[-400:]))
        argv_p = os.path.join(state, "plans", "05-declutter", "apply_argv.json")
        argv = json.load(open(argv_p, encoding="utf-8")) if os.path.isfile(argv_p) else []
        check("enabled: apply forwards --action quarantine --only labels --apply --confirm",
              "--action" in argv and argv[argv.index("--action") + 1] == "quarantine"
              and "--only" in argv and argv[argv.index("--only") + 1] == os.path.abspath(labels)
              and "--apply" in argv
              and "--confirm" in argv and argv[argv.index("--confirm") + 1] == "c0ffee11",
              repr(argv))
        with open(os.path.join(state, "consolidate.json"), encoding="utf-8") as fh:
            doc = json.load(fh)
        check("enabled: declutter applied with journal counts",
              doc["stages"]["declutter"]["status"] == "applied"
              and (doc["stages"]["declutter"].get("apply") or {}).get("counts", {}).get("applied") == 1,
              str(doc["stages"]["declutter"].get("apply")))
        # 3. out-of-order undo refusal, then reverse-order undo token binding
        p = con_cli("undo", "--state", state, "--to", "dedup", "--dry-run")
        check("undo: out-of-order undo to dedup refused while declutter applied",
              p.returncode == 2 and "declutter" in (p.stderr or ""),
              "rc=%d %s" % (p.returncode, p.stderr[-300:]))
        p = con_cli("undo", "--state", state, "--to", "declutter", "--dry-run")
        utok = token_of(p)
        check("undo: declutter undo dry-run prints token", p.returncode == 0 and bool(utok),
              "rc=%d %s" % (p.returncode, (p.stdout or "")[-300:]))
        # journal edited after dry-run invalidates the undo token
        jpath = os.path.join(state, "plans", "05-declutter", "journal.jsonl")
        with open(jpath, "a", encoding="utf-8") as fh:
            fh.write('{"op": "tamper"}\n')
        p = con_cli("undo", "--state", state, "--to", "declutter",
                    "--confirm", utok or "x")
        check("undo: edited declutter journal rejects old token (exit 6)",
              p.returncode == 6, "rc=%d %s" % (p.returncode, p.stderr[-300:]))
        p = con_cli("undo", "--state", state, "--to", "declutter", "--dry-run")
        utok2 = token_of(p)
        p = con_cli("undo", "--state", state, "--to", "declutter",
                    "--confirm", utok2 or "x")
        check("undo: declutter undone after fresh dry-run",
              p.returncode == 0, "rc=%d %s" % (p.returncode, p.stderr[-400:]))
        with open(os.path.join(state, "consolidate.json"), encoding="utf-8") as fh:
            doc = json.load(fh)
        check("undo: declutter status undone",
              doc["stages"]["declutter"]["status"] == "undone",
              str(doc["stages"]["declutter"]["status"]))

        # 4. explicit delete choice forwarded; skip records decision
        state2, root2 = new_state(tmp, "delete", with_declutter=True)
        mark_organize_skipped(state2)
        con_cli("scan", "--state", state2, "declutter")
        labels2 = os.path.join(root2, "labels2.csv")
        with open(labels2, "w", encoding="utf-8") as fh:
            fh.write("path,label\n/x/a.png,junk\n")
        p = con_cli("dry-run", "--state", state2, "declutter",
                    "--declutter-action", "delete",
                    "--declutter-labels", labels2)
        check("delete: dry-run shows permanent deletion list and token",
              p.returncode == 0 and "PERMANENT DELETION" in (p.stdout or "")
              and bool(token_of(p)), "rc=%d %s" % (p.returncode, (p.stdout or "")[-400:]))
        argv_p = os.path.join(state2, "plans", "05-declutter", "apply_argv.json")
        # dry-run recorded child argv only after apply; apply now
        tok3 = token_of(p)
        p = con_cli("apply", "--state", state2, "declutter", "--confirm", tok3 or "x")
        check("delete: apply declutter rc=0", p.returncode == 0,
              "rc=%d %s" % (p.returncode, p.stderr[-300:]))
        argv = json.load(open(argv_p, encoding="utf-8")) if os.path.isfile(argv_p) else []
        check("delete: --declutter-action delete forwarded to sibling apply",
              "--action" in argv and argv[argv.index("--action") + 1] == "delete",
              repr(argv))

        state3, _root3 = new_state(tmp, "skip", with_declutter=True)
        mark_organize_skipped(state3)
        p = con_cli("skip", "--state", state3, "declutter", "--reason",
                    "owner does not want declutter")
        check("skip: skip declutter rc=0", p.returncode == 0,
              "rc=%d %s" % (p.returncode, p.stderr[-300:]))
        p = con_cli("next", "--state", state3)
        check("skip: next ends at report after skip",
              (p.stdout or "").startswith("report"), p.stdout or "")
        with open(os.path.join(state3, "consolidate.json"), encoding="utf-8") as fh:
            doc = json.load(fh)
        check("skip: declutter recorded skipped",
              doc["stages"]["declutter"]["status"] == "skipped")
        check("module: declutter between sensitive and convert (#667)",
              con.STAGES[-1] == "convert"
              and con.STAGES.index("sensitive") < con.STAGES.index("declutter") < con.STAGES.index("convert")
              and con.PLAN_SUBDIR["declutter"] == "05-declutter"
              and con.STAGE_SKILL["declutter"] == "media-declutter"
              and con.UNDO_ORDER[0] == "convert"
              and con.UNDO_ORDER.index("declutter") < con.UNDO_ORDER.index("sensitive"))
        # hard-kill orphan intent on disk must not count as applied work
        hk_state = os.path.join(tmp, "hardkill", "state")
        hk_plan = os.path.join(hk_state, "plans", "05-declutter")
        os.makedirs(hk_plan, exist_ok=True)
        hk_src = os.path.join(tmp, "hardkill", "src.png")
        open(hk_src, "wb").write(b"x")
        with open(os.path.join(hk_plan, "journal.jsonl"), "w", encoding="utf-8") as fh:
            fh.write(json.dumps({"action": "apply", "status": "moving",
                                 "unit": "declutter:src", "src": hk_src,
                                 "dst": os.path.join(tmp, "hardkill", "gone.png"),
                                 "sha256": "0" * 64}) + "\n")
        hk_doc = json.load(open(os.path.join(state, "consolidate.json"),
                                encoding="utf-8"))
        hk_doc["_state_dir"] = hk_state
        hk_info = con.stage_journal_info(hk_doc, "declutter")
        check("hard-kill: orphan moving intent is not counted as applied work",
              not hk_info["has_work"], str(hk_info))
        real_sibling_contract(tmp)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    print("\n%d checks, %d failed" % (CHECKS[0], len(FAILED)))
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
