#!/usr/bin/env python3
"""#592 CONS-SOCIAL-LIKELY for media-consolidate: fail-before tests.

Covers the owner-reviewed `likely` path:
1. `dry-run dedup --social-labels labels.csv` lists only approve rows (including
   `likely` ones), forces quarantine and binds the labels file to the token.
2. Changing the labels file after the dry-run invalidates the token (exit 6).
3. `apply` passes `--only labels.csv --action quarantine` to social_apply.py:
   approved likely rows move to `_social_stamp/`, unapproved ones stay.
4. `--social-labels` + `--social-action delete` is refused (likely is never
   permanently deleted, even when requested).
5. `consolidate undo` restores the approved likely rows from the social journal.

#591 (dedup/social overlap: a stamped file that dedup already quarantined) is
still open; this fixture's stub dedup has empty groups and moves nothing, so
the social step never collides with a dedup move here.

Run: python3 -I plugins/media-consolidate/tests/test_social_likely_592.py
"""
import csv
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
PLUGIN = os.path.dirname(HERE)
SCRIPTS = os.path.join(PLUGIN, "skills", "media-consolidate", "scripts")
CON = os.path.join(SCRIPTS, "consolidate.py")
FAILED = []


def check(cond, msg, detail=""):
    if cond:
        print("ok   %s" % msg)
    else:
        FAILED.append(msg)
        print("FAIL %s %s" % (msg, detail))


def run(args):
    return subprocess.run(args, capture_output=True, text=True, timeout=1200)


def con(*args):
    return run([sys.executable, "-I", CON] + list(args))


def token_of(proc):
    for line in (proc.stdout or "").splitlines():
        if line.startswith("CONFIRM TOKEN:"):
            return line.split(":", 1)[1].strip()
    return None


def read_state(state):
    with open(os.path.join(state, "consolidate.json"), encoding="utf-8") as fh:
        return json.load(fh)


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        h.update(fh.read())
    return h.hexdigest()


_STUB_SCAN = r'''
import json, os, sys
a = sys.argv
out = a[a.index('--out') + 1]
os.makedirs(out, exist_ok=True)
json.dump({'schema': 2, 'tool': 'media-dedup', 'manifest': [], 'groups': [],
           'version': '0.1.0'}, open(os.path.join(out, 'plan.json'), 'w'))
open(os.path.join(out, 'summary.txt'), 'w').write('stub dedup\n')
print('stub dedup scan ok')
'''

_STUB_APPLY = r'''
import json, os, sys
args = sys.argv[1:]
plan = args[0]
d = os.path.dirname(plan)
action = None
if '--exact-action' in args:
    action = args[args.index('--exact-action') + 1]
if action == 'delete':
    if '--confirm' not in args:
        print('Confirmation token: c0ffee11')
        print('PERMANENT DELETION - exact copies cannot be undone.')
        sys.exit(2)
open(os.path.join(d, 'journal.jsonl'), 'a').write('{"action": "apply"}\n')
print('stub dedup apply ok')
'''

_STUB_SOCIAL_SCAN = r'''
import csv, hashlib, json, os, sys
a = sys.argv
out = a[a.index('--out') + 1]
toks = list(a[1:])
take = {'--out': 1, '--min-age': 1, '--quarantine': 1, '--ocr': 1,
        '--exclude-list': 1, '--jobs': 1, '--cache': 1, '--no-pixel': 0,
        '--reference': 1}
pos, k = [], 0
while k < len(toks):
    t = toks[k]
    if t.startswith('--'):
        name = t.split('=', 1)[0]
        n = take.get(name, 0)
        k += 1 + (n if '=' not in t else 0)
        continue
    pos.append(t)
    k += 1
seen = set()
roots = [r for r in (os.path.abspath(x) for x in pos if os.path.isdir(x))
         if not (r in seen or seen.add(r))]
os.makedirs(out, exist_ok=True)
vids = []
for r in roots:
    for dp, dn, fn in os.walk(r):
        dn[:] = [d for d in sorted(dn) if d not in ('_social_stamp', '_duplicados')]
        for f in sorted(fn):
            if f.endswith('.mp4'):
                vids.append(os.path.join(dp, f))
vids.sort()
files = []
for v in vids:
    st = os.stat(v)
    h = hashlib.sha256(open(v, 'rb').read()).hexdigest()
    tier = 'likely' if 'likely' in os.path.basename(v) else 'confirmed'
    files.append({'path': v, 'size': st.st_size, 'mtime_ns': st.st_mtime_ns,
                  'sha256': h, 'tier': tier, 'platform': 'tiktok',
                  'action': 'quarantine', 'reason': 'stub', 'evidence': 'stub',
                  'sidecars': [], 'width': 64, 'height': 64, 'duration': 1.0})
json.dump({'version': 1, 'roots': roots, 'files': files, 'tool_versions': {}},
          open(os.path.join(out, 'social_plan.json'), 'w'))
with open(os.path.join(out, 'social_review.csv'), 'w', newline='') as fh:
    w = csv.writer(fh)
    w.writerow(['path', 'label', 'group', 'tier', 'action', 'reason', 'evidence'])
    for f in files:
        w.writerow([f['path'], '', 'stub', f['tier'], f['action'],
                    f['reason'], f['evidence']])
open(os.path.join(out, 'summary.txt'), 'w').write(
    'stub social: %d confirmed, %d likely\n'
    % (sum(1 for f in files if f['tier'] == 'confirmed'),
       sum(1 for f in files if f['tier'] == 'likely')))
print('stub social scan ok: %d file(s)' % len(files))
'''

_STUB_SOCIAL_APPLY = r'''
import csv, json, os, shutil, sys
argv = sys.argv[1:]
only = None
action = 'skip'
apply = False
allow = False
journal = None
quarantine = None
positional = []
i = 0
while i < len(argv):
    t = argv[i]
    if t == '--apply':
        apply = True
        i += 1
        continue
    if t == '--dry-run':
        i += 1
        continue
    if t == '--allow-unreviewed':
        allow = True
        i += 1
        continue
    if t in ('--only', '--action', '--journal', '--quarantine', '--reference',
             '--confirm'):
        if i + 1 >= len(argv):
            print('missing value for %s' % t)
            sys.exit(2)
        val = argv[i + 1]
        if t == '--only':
            only = val
        elif t == '--action':
            action = val
        elif t == '--journal':
            journal = val
        elif t == '--quarantine':
            quarantine = val
        i += 2
        continue
    if t.startswith('--only='):
        only = t.split('=', 1)[1]
        i += 1
        continue
    if t.startswith('--action='):
        action = t.split('=', 1)[1]
        i += 1
        continue
    if t.startswith('-'):
        print('unknown option %s' % t)
        sys.exit(2)
    positional.append(t)
    i += 1
if not positional:
    print('missing plan')
    sys.exit(2)
plan_path = os.path.abspath(positional[0])
plan_dir = os.path.dirname(plan_path)
if journal is None:
    journal = os.path.join(plan_dir, 'journal.jsonl')
with open(os.path.join(plan_dir, 'social_apply_calls.jsonl'), 'a',
          encoding='utf-8') as fh:
    fh.write(json.dumps(sys.argv) + '\n')
plan = json.load(open(plan_path, encoding='utf-8'))
files = plan.get('files', [])
roots = plan.get('roots', [])
if action == 'skip':
    print('skip: 0 stamped videos deleted (0.0 MiB), 0 quarantined, %d listed as likely'
          % sum(1 for f in files if f.get('tier') == 'likely'))
    sys.exit(0)
if action not in ('quarantine', 'delete'):
    print('bad action %s' % action)
    sys.exit(2)
by_path = {f['path']: f for f in files}
problems = []
if only:
    with open(only, newline='', encoding='utf-8') as fh:
        rows = list(csv.reader(fh))
    header = [h.strip().lower() for h in rows[0]] if rows else []
    if 'path' not in header or 'label' not in header:
        print('REFUSED: labels CSV needs path,label header')
        sys.exit(1)
    pi, li = header.index('path'), header.index('label')
    wanted = [r[pi] for r in rows[1:]
              if len(r) > max(pi, li) and r[li].strip().lower() == 'approve']
    todo = []
    for p in wanted:
        if p not in by_path:
            problems.append('--only: not a file of this plan: %s' % p)
        else:
            todo.append(by_path[p])
else:
    todo = [f for f in files if f.get('tier') == 'confirmed']
if problems:
    print('REFUSED:')
    for p in problems:
        print('  ' + p)
    sys.exit(1)
if action == 'delete':
    eligible = [f for f in todo if f.get('tier') == 'confirmed'
                and f.get('platform') in ('tiktok', 'kwai')]
    skipped = len(todo) - len(eligible)
    if not apply or '--confirm' not in argv:
        print('Confirmation token: deadbeef')
        print('PERMANENT DELETION - cannot be undone.')
        if skipped:
            print('  kept (never deleted): %d row(s) not confirmed/supported' % skipped)
        sys.exit(2)
    done = 0
    jf = open(journal, 'a', encoding='utf-8')
    try:
        for f in eligible:
            if os.path.exists(f['path']):
                os.unlink(f['path'])
            jf.write(json.dumps({'action': 'delete', 'status': 'deleted',
                                 'src': f['path'], 'path': f['path'],
                                 'sha256': f.get('sha256')}) + '\n')
            done += 1
    finally:
        jf.close()
    print('%d stamped videos deleted (0.0 MiB), 0 quarantined, %d listed as likely'
          % (done, sum(1 for f in files if f.get('tier') == 'likely')))
    sys.exit(0)
if apply and not only and not allow and todo:
    print('REFUSED: --apply without --only would quarantine %d unreviewed '
          'confirmed file(s)' % len(todo))
    sys.exit(1)
done = 0
jf = open(journal, 'a', encoding='utf-8') if apply else None
try:
    for f in todo:
        src = f['path']
        dst = None
        qroot = os.path.abspath(quarantine) if quarantine else None
        for r in roots:
            if src.startswith(r + os.sep):
                if qroot is None:
                    qroot = os.path.join(r, '_social_stamp')
                dst = os.path.join(qroot, os.path.relpath(src, r))
                break
        if dst is None:
            print('REFUSED - outside roots: %s' % src)
            continue
        if apply:
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            shutil.move(src, dst)
            jf.write(json.dumps({'action': 'apply', 'unit': 'social:' + src,
                                 'src': src, 'dst': dst,
                                 'tier': f.get('tier'),
                                 'platform': f.get('platform'),
                                 'sha256': f.get('sha256'),
                                 'quarantine_root': qroot}) + '\n')
            print('quarantined %s -> %s' % (src, dst))
        else:
            print('[dry-run] quarantine %s -> %s (%s, tier %s)'
                  % (src, dst, f.get('platform', '?'), f.get('tier', '?')))
        done += 1
finally:
    if jf is not None:
        jf.close()
print('%s: %d file(s) quarantined, 0 refused'
      % ('done' if apply else 'would quarantine', done))
sys.exit(0)
'''

_STUB_SOCIAL_UNDO = r'''
import json, os, shutil, sys
argv = sys.argv[1:]
dry = '--dry-run' in argv
journal = None
for t in argv:
    if t == '--dry-run':
        continue
    if t.startswith('-'):
        print('unknown option %s' % t)
        sys.exit(2)
    if journal is None:
        journal = t
    else:
        print('unexpected argument %s' % t)
        sys.exit(2)
if journal is None:
    print('missing journal')
    sys.exit(2)
journal = os.path.abspath(journal)
recs = []
if os.path.exists(journal):
    for line in open(journal, encoding='utf-8'):
        line = line.strip()
        if line:
            recs.append(json.loads(line))
live = {}
for r in recs:
    if r.get('action') == 'apply' and r.get('dst'):
        live[r['dst']] = r
    elif r.get('action') == 'undo' and r.get('dst'):
        live.pop(r['dst'], None)
units = {}
for r in live.values():
    units.setdefault(r.get('unit') or ('social:' + r.get('src', '')), []).append(r)
ok_units = ok_files = 0
jf = open(journal, 'a', encoding='utf-8') if not dry else None
try:
    for uid in sorted(units):
        rs = units[uid]
        if dry:
            for r in rs:
                print('[dry-run] restore %s -> %s' % (r['dst'], r['src']))
            ok_units += 1
            ok_files += len(rs)
            continue
        for r in rs:
            os.makedirs(os.path.dirname(r['src']), exist_ok=True)
            shutil.move(r['dst'], r['src'])
            jf.write(json.dumps({'action': 'undo', 'dst': r['dst'],
                                 'src': r['src']}) + '\n')
        jf.flush()
        ok_units += 1
        ok_files += len(rs)
finally:
    if jf is not None:
        jf.close()
print('%s: %d unit(s), %d file(s)'
      % ('would restore' if dry else 'restored', ok_units, ok_files))
sys.exit(0)
'''


def make_stub(base, tag):
    """Stub media-dedup with social scripts; dedup groups are empty (#591)."""
    d = os.path.join(base, "stub-%s" % tag, "media-dedup")
    scripts = os.path.join(d, "scripts")
    os.makedirs(scripts, exist_ok=True)
    with open(os.path.join(d, "SKILL.md"), "w", encoding="utf-8") as fh:
        fh.write("---\nname: media-dedup\n"
                 "description: stub sibling with social-stamp for tests\n"
                 "metadata:\n  version: \"1.0.0\"\n---\n")
    for name, text in (("scan.py", _STUB_SCAN), ("apply.py", _STUB_APPLY),
                       ("undo.py", "print('stub dedup undo ok')\n"),
                       ("social_scan.py", _STUB_SOCIAL_SCAN),
                       ("social_apply.py", _STUB_SOCIAL_APPLY),
                       ("social_undo.py", _STUB_SOCIAL_UNDO)):
        with open(os.path.join(scripts, name), "w", encoding="utf-8") as fh:
            fh.write(text)
    return os.path.join(base, "stub-%s" % tag)


def make_files(src):
    names = ["confirmed_ok.mp4", "confirmed_no.mp4", "likely_ok.mp4",
             "likely_no.mp4", "likely_absent.mp4"]
    for i, name in enumerate(names):
        with open(os.path.join(src, name), "wb") as fh:
            fh.write(("stub-video-%d-%s" % (i, name)).encode("utf-8"))
    return names


def write_labels(path, by_name, rows):
    with open(path, "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["path", "label"])
        for name, label in rows:
            w.writerow([by_name[name], label])


def part_labels_flow(base):
    root = os.path.join(base, "592-flow")
    src, dest, state = os.path.join(root, "src"), os.path.join(root, "dest"), \
        os.path.join(root, "state")
    os.makedirs(src)
    make_files(src)
    stub = make_stub(base, "flow")
    p = con("init", "--state", state, "--source", src, "--dest", dest,
            "--tz", "America/Sao_Paulo", "--work-mode", "in-place",
            "--min-age", "0", "--skip", "repair", "--skip", "sensitive",
            "--skip", "convert", "--skills-dir", stub)
    check(p.returncode == 0, "init exits 0", p.stderr[-400:])
    if p.returncode != 0:
        return
    p = con("scan", "--state", state, "dedup")
    check(p.returncode == 0, "scan dedup exits 0", p.stderr[-500:])
    if p.returncode != 0:
        return
    st = read_state(state)
    social = st["stages"]["dedup"]["scan"].get("social") or {}
    check(social.get("confirmed") == 2 and social.get("likely") == 3,
          "scan social counts 2 confirmed / 3 likely: %r" % social)
    with open(os.path.join(state, "plans", "02-dedup", "social",
                           "social_plan.json"), encoding="utf-8") as fh:
        social_plan = json.load(fh)
    by_name = {os.path.basename(f["path"]): f["path"]
               for f in social_plan.get("files", [])}

    labels = os.path.join(root, "labels.csv")
    write_labels(labels, by_name, [("confirmed_ok.mp4", "approve"),
                                   ("likely_ok.mp4", "approve"),
                                   ("likely_no.mp4", "reject")])
    with open(labels, "rb") as fh:
        labels_bytes = fh.read()
    labels_abs = os.path.abspath(labels)

    p = con("dry-run", "--state", state, "dedup", "--social-labels", labels)
    check(p.returncode == 0, "dry-run dedup --social-labels exits 0",
          (p.stderr or "")[-500:])
    if p.returncode != 0:
        return
    out = p.stdout or ""
    tok = token_of(p)
    check(bool(tok), "dry-run with labels printed a CONFIRM TOKEN")
    check("[dry-run] quarantine" in out,
          "dry-run lists the approved social rows", out[-800:])
    check("social-stamp sub-step" in out and "approved" in out,
          "dry-run labels the social-stamp block as approved labels", out[-500:])
    check("likely_ok.mp4" in out and "confirmed_ok.mp4" in out,
          "dry-run lists the approved likely and confirmed rows")
    check("likely_no.mp4" not in out and "likely_absent.mp4" not in out
          and "confirmed_no.mp4" not in out,
          "dry-run hides unapproved rows (rejected and absent)")
    check("tier likely" in out, "dry-run shows the likely tier in the list")
    dry = open(os.path.join(state, "plans", "02-dedup", "dryrun.txt"),
               encoding="utf-8").read()
    check("likely_ok.mp4" in dry and "[dry-run] quarantine" in dry,
          "dryrun.txt keeps the approved likely list")
    st = read_state(state)
    rec = st["stages"]["dedup"]
    dr = (rec.get("dry_run") or {}).get("social") or {}
    check(rec.get("social_labels") == labels_abs,
          "state records the labels path: %r" % rec.get("social_labels"))
    check(dr.get("action") == "quarantine",
          "labels dry-run forces action=quarantine: %r" % dr)
    check(dr.get("labels") == labels_abs
          and dr.get("labels_sha256") == sha256_file(labels),
          "dry_run records labels path + sha256: %r" % dr)
    check((dr.get("approved") or {}).get("likely") == 1
          and (dr.get("approved") or {}).get("confirmed") == 1,
          "dry_run records approved counts (1 likely, 1 confirmed): %r" % dr)

    calls_path = os.path.join(state, "plans", "02-dedup", "social",
                              "social_apply_calls.jsonl")
    calls = [json.loads(x) for x in open(calls_path, encoding="utf-8") if x.strip()]
    dry_call = calls[-1]
    check("--only" in dry_call
          and dry_call[dry_call.index("--only") + 1] == labels_abs,
          "dry-run passes --only <labels> to social_apply: %r" % dry_call)
    check("--action" in dry_call
          and dry_call[dry_call.index("--action") + 1] == "quarantine",
          "dry-run passes --action quarantine to social_apply: %r" % dry_call)
    check("--apply" not in dry_call,
          "dry-run social call is not --apply")

    # a changed labels file invalidates the token (nothing moves)
    with open(labels, "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["path", "label"])
        w.writerow([by_name["confirmed_ok.mp4"], "approve"])
        w.writerow([by_name["likely_ok.mp4"], "approve"])
        w.writerow([by_name["likely_no.mp4"], "approve"])
    p = con("apply", "--state", state, "dedup", "--confirm", tok or "missing")
    check(p.returncode == 6,
          "changed labels invalidates the token (rc=%d: %s)"
          % (p.returncode, (p.stderr or "")[-300:]))
    check(os.path.isfile(by_name["likely_ok.mp4"]),
          "refused apply moved nothing")
    # restore labels, dry-run again, apply
    with open(labels, "wb") as fh:
        fh.write(labels_bytes)
    p = con("dry-run", "--state", state, "dedup", "--social-labels", labels)
    check(p.returncode == 0, "re-dry-run with restored labels exits 0",
          (p.stderr or "")[-400:])
    tok = token_of(p)
    if p.returncode != 0 or not tok:
        return
    p = con("apply", "--state", state, "dedup", "--confirm", tok)
    check(p.returncode == 0, "apply dedup with labels exits 0",
          (p.stderr or "")[-500:])
    if p.returncode != 0:
        return
    calls = [json.loads(x) for x in open(calls_path, encoding="utf-8") if x.strip()]
    app_call = calls[-1]
    check("--apply" in app_call and "--only" in app_call
          and app_call[app_call.index("--only") + 1] == labels_abs
          and app_call[app_call.index("--action") + 1] == "quarantine",
          "apply passes --only labels + --action quarantine: %r" % app_call)

    q = os.path.join(os.path.dirname(by_name["likely_ok.mp4"]), "_social_stamp")
    check(os.path.isfile(os.path.join(q, "likely_ok.mp4")),
          "approved likely row moved to _social_stamp/")
    check(os.path.isfile(os.path.join(q, "confirmed_ok.mp4")),
          "approved confirmed row moved to _social_stamp/")
    check(not os.path.exists(by_name["likely_ok.mp4"])
          and not os.path.exists(by_name["confirmed_ok.mp4"]),
          "approved rows left the work root")
    check(os.path.isfile(by_name["likely_no.mp4"])
          and os.path.isfile(by_name["likely_absent.mp4"])
          and os.path.isfile(by_name["confirmed_no.mp4"]),
          "unapproved rows stay in the work root")
    check(not os.path.exists(os.path.join(q, "likely_no.mp4"))
          and not os.path.exists(os.path.join(q, "likely_absent.mp4")),
          "unapproved likely rows are not in _social_stamp/")

    sj = os.path.join(state, "plans", "02-dedup", "social", "journal.jsonl")
    recs = [json.loads(x) for x in open(sj, encoding="utf-8") if x.strip()]
    applied = [r for r in recs if r.get("action") == "apply"]
    names = {os.path.basename(r.get("src", "")) for r in applied}
    check(names == {"likely_ok.mp4", "confirmed_ok.mp4"},
          "social journal records only the approved rows: %r" % names)
    check({r.get("tier") for r in applied} == {"likely", "confirmed"},
          "social journal keeps the likely tier on the moved row")

    p = con("undo", "--state", state, "--to", "dedup", "--dry-run")
    check(p.returncode == 0, "undo dry-run exits 0", (p.stderr or "")[-400:])
    check("dedup (social-stamp)" in (p.stdout or ""),
          "undo dry-run chains the social-stamp leg", (p.stdout or "")[-500:])
    check("would restore" in (p.stdout or ""),
          "undo dry-run lists the social restores", (p.stdout or "")[-500:])
    utok = token_of(p)
    p = con("undo", "--state", state, "--to", "dedup", "--confirm", utok or "x")
    check(p.returncode == 0, "undo confirm restores (rc=%d: %s)"
          % (p.returncode, (p.stderr or "")[-400:]))
    for name in ("likely_ok.mp4", "confirmed_ok.mp4"):
        check(os.path.isfile(by_name[name]),
              "undo restored %s to the work root" % name)
    check(os.path.isfile(by_name["likely_no.mp4"])
          and os.path.isfile(by_name["likely_absent.mp4"]),
          "unapproved rows untouched by undo")


def part_delete_refused(base):
    root = os.path.join(base, "592-delete")
    src, dest, state = os.path.join(root, "src"), os.path.join(root, "dest"), \
        os.path.join(root, "state")
    os.makedirs(src)
    make_files(src)
    stub = make_stub(base, "delete")
    p = con("init", "--state", state, "--source", src, "--dest", dest,
            "--tz", "America/Sao_Paulo", "--work-mode", "in-place",
            "--min-age", "0", "--skip", "repair", "--skip", "sensitive",
            "--skip", "convert", "--skills-dir", stub)
    check(p.returncode == 0, "delete: init exits 0", p.stderr[-400:])
    if p.returncode != 0:
        return
    p = con("scan", "--state", state, "dedup")
    check(p.returncode == 0, "delete: scan dedup exits 0", p.stderr[-400:])
    with open(os.path.join(state, "plans", "02-dedup", "social",
                           "social_plan.json"), encoding="utf-8") as fh:
        social_plan = json.load(fh)
    by_name = {os.path.basename(f["path"]): f["path"]
               for f in social_plan.get("files", [])}
    labels = os.path.join(root, "labels.csv")
    write_labels(labels, by_name, [("likely_ok.mp4", "approve")])
    p = con("dry-run", "--state", state, "dedup", "--social-labels", labels,
            "--social-action", "delete")
    msg = (p.stderr or "") + (p.stdout or "")
    check(p.returncode == 2,
          "labels + --social-action delete refused (rc=%d)" % p.returncode)
    check("likely" in msg.lower() and "delete" in msg.lower()
          and "quarantine" in msg.lower(),
          "refusal explains likely is never deleted (quarantine only)", msg[-400:])
    check("not allowed" not in msg.lower(),
          "refusal is about delete-for-likely, not an unknown flag", msg[-300:])
    check(not token_of(p), "refused delete dry-run prints no token")
    check(os.path.isfile(by_name["likely_ok.mp4"]),
          "delete refusal moved nothing")


def main():
    tmp = os.path.realpath(tempfile.mkdtemp(prefix="consolidate-592-"))
    try:
        part_labels_flow(tmp)
        part_delete_refused(tmp)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    if FAILED:
        print("\n%d failure(s)" % len(FAILED))
        return 1
    print("\nall checks passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
