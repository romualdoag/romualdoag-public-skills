#!/usr/bin/env python3
"""#591 CONS-SOCIAL-DEDUP-OVERLAP for media-consolidate: fail-before tests.

Covers the overlap between the dedup sub-step and the social-stamp sub-step:
1. A stamped non-keeper duplicate (dedup moves it) is reported as "already
   handled by dedup" in the social dry-run, not as a refusal; dry-run and
   apply report the same social count and apply exits 0.
2. The dry-run warns when a duplicate group would keep no copy in the library
   (all copies stamped / stamped keeper).
3. With --social-labels (#592) an approved row that dedup moves is still
   handled by dedup (labels/plan filtered) while the other approved row moves.
4. A really changed or missing social row is still refused (exit 3).
5. Undo restores both sub-steps (dedup journal + social journal).

Run: python3 -I plugins/media-consolidate/tests/test_social_dedup_overlap_591.py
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


_STUB_DEDUP_SCAN = r'''
import hashlib, json, os, sys
a = sys.argv
out = a[a.index('--out') + 1]
toks = list(a[1:])
take = {'--out': 1, '--min-age': 1, '--reference': 1, '--exclude-list': 1,
        '--jobs': 1, '--cache': 1, '--workers': 1, '--no-thumbs': 0,
        '--no-pixel': 0, '--ocr': 0, '--no-social': 0, '--exact-only': 0,
        '--incremental': 0}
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
roots = []
for p in pos:
    if os.path.isdir(p):
        r = os.path.abspath(p)
        if r not in roots:
            roots.append(r)
files = []
for r in roots:
    for dp, dn, fn in os.walk(r):
        dn[:] = [d for d in sorted(dn) if d not in ('_social_stamp', '_duplicados')]
        for f in sorted(fn):
            if f.endswith('.mp4'):
                files.append(os.path.join(dp, f))
files.sort()

def root_of(p):
    for r in roots:
        if p.startswith(r + os.sep):
            return r
    return os.path.dirname(p)

manifest = {}
for p in files:
    st = os.stat(p)
    h = hashlib.sha256(open(p, 'rb').read()).hexdigest()
    manifest[p] = {'size': st.st_size, 'mtime_ns': st.st_mtime_ns, 'sha256': h}
by = {}
for p in files:
    by.setdefault(manifest[p]['sha256'], []).append(p)
groups = []
for h in sorted(by):
    ps = sorted(by[h])
    if len(ps) < 2:
        continue
    keeper = next((p for p in ps if os.path.basename(p).startswith('keep')), ps[0])
    members = []
    for p in ps:
        members.append({'path': p, 'keep': p == keeper, 'keeper': p == keeper,
                        'reference': False, 'reason': 'stub', 'sidecars': [],
                        'live': [], 'root': root_of(p),
                        'size': manifest[p]['size']})
    groups.append({'tier': 'exact', 'keeper': keeper, 'members': members,
                   'metadata_hints': []})
os.makedirs(out, exist_ok=True)
json.dump({'schema': 2, 'tool': 'media-dedup', 'version': '0.1.0',
           'roots': roots, 'reference': [], 'manifest': manifest,
           'groups': groups, 'related': [], 'aliases': [], 'scan_options': {}},
          open(os.path.join(out, 'plan.json'), 'w'))
open(os.path.join(out, 'summary.txt'), 'w').write('stub dedup\n')
print('stub dedup scan ok: %d group(s)' % len(groups))
'''

_STUB_DEDUP_APPLY = r'''
import json, os, shutil, sys
args = sys.argv[1:]
plan_path = None
apply = False
exact = 'quarantine'
journal = None
quarantine = None
confirm = None
i = 0
while i < len(args):
    t = args[i]
    if t == '--apply':
        apply = True
        i += 1
        continue
    if t == '--dry-run':
        i += 1
        continue
    if t in ('--exact-action', '--reference', '--journal', '--quarantine', '--confirm'):
        val = args[i + 1] if i + 1 < len(args) else ''
        if t == '--exact-action':
            exact = val
        elif t == '--journal':
            journal = val
        elif t == '--quarantine':
            quarantine = val
        elif t == '--confirm':
            confirm = val
        i += 2
        continue
    if t.startswith('--exact-action='):
        exact = t.split('=', 1)[1]
        i += 1
        continue
    if t.startswith('-'):
        i += 1
        continue
    if plan_path is None:
        plan_path = t
    i += 1
plan_path = os.path.abspath(plan_path)
pdir = os.path.dirname(plan_path)
plan = json.load(open(plan_path, encoding='utf-8'))
journal = os.path.abspath(journal) if journal else os.path.join(pdir, 'journal.jsonl')
qbase = os.path.abspath(quarantine) if quarantine else None
if exact == 'delete' and not (apply and confirm):
    print('Confirmation token: c0ffee11')
    print('PERMANENT DELETION - exact copies cannot be undone.')
    sys.exit(2)
def target(p, root):
    qr = qbase if qbase else os.path.join(root, '_duplicados')
    return os.path.join(qr, os.path.relpath(p, root)), qr
moved = 0
groups_done = 0
jf = open(journal, 'a', encoding='utf-8') if apply else None
try:
    for gi, g in enumerate(plan.get('groups', [])):
        if g.get('tier') not in ('exact', 'same'):
            continue
        if g.get('tier') == 'exact' and exact in ('skip', 'delete'):
            continue
        losers = [m for m in g.get('members', [])
                  if not m.get('keep') and not m.get('keeper') and not m.get('reference')]
        if not losers:
            continue
        groups_done += 1
        for m in losers:
            src = m['path']
            dst, qr = target(src, m.get('root') or plan['roots'][0])
            if not apply:
                print('[dry-run] quarantine (media) %s -> %s' % (src, dst))
                moved += 1
                continue
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            shutil.move(src, dst)
            rec = {'action': 'apply', 'unit': 'g%d:%s' % (gi, src),
                   'role': 'media', 'keeper': g.get('keeper'), 'tier': g.get('tier'),
                   'src': src, 'dst': dst,
                   'sha256': plan['manifest'][src]['sha256'],
                   'size': plan['manifest'][src]['size'], 'quarantine_root': qr}
            jf.write(json.dumps(rec, ensure_ascii=False) + '\n')
            moved += 1
    if jf is not None:
        jf.flush()
finally:
    if jf is not None:
        jf.close()
if apply:
    print('applied: %d group(s), %d file(s) to quarantine' % (groups_done, moved))
    print('journal: %s' % journal)
else:
    print('would apply (dry run; add --apply): %d group(s), %d file(s) to quarantine'
          % (groups_done, moved))
'''

_STUB_DEDUP_UNDO = r'''
import json, os, shutil, sys
args = sys.argv[1:]
dry = '--dry-run' in args
pos = [t for t in args if not t.startswith('-')]
if not pos:
    sys.exit(2)
journal = os.path.abspath(pos[0])
recs = []
if os.path.exists(journal):
    recs = [json.loads(l) for l in open(journal, encoding='utf-8') if l.strip()]
live = {}
for r in recs:
    if r.get('action') == 'apply' and r.get('dst'):
        live[r['dst']] = r
    elif r.get('action') == 'undo' and r.get('dst'):
        live.pop(r['dst'], None)
if dry:
    for r in live.values():
        print('[dry-run] restore %s -> %s' % (r['dst'], r['src']))
    print('would restore %d file(s)' % len(live))
    sys.exit(0)
jf = open(journal, 'a', encoding='utf-8')
n = 0
try:
    for dst, r in sorted(live.items()):
        if not os.path.exists(dst):
            continue
        os.makedirs(os.path.dirname(r['src']), exist_ok=True)
        shutil.move(dst, r['src'])
        jf.write(json.dumps({'action': 'undo', 'dst': dst, 'src': r['src']}) + '\n')
        n += 1
finally:
    jf.close()
print('restored %d file(s)' % n)
'''

_STUB_SOCIAL_SCAN = r'''
import csv, hashlib, json, os, sys
a = sys.argv
out = a[a.index('--out') + 1]
toks = list(a[1:])
take = {'--out': 1, '--min-age': 1, '--reference': 1, '--exclude-list': 1,
        '--jobs': 1, '--cache': 1, '--no-pixel': 0, '--ocr': 0}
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
roots = []
for p in pos:
    if os.path.isdir(p):
        r = os.path.abspath(p)
        if r not in roots:
            roots.append(r)
os.makedirs(out, exist_ok=True)
files = []
for r in roots:
    for dp, dn, fn in os.walk(r):
        dn[:] = [d for d in sorted(dn) if d not in ('_social_stamp', '_duplicados')]
        for f in sorted(fn):
            if not f.endswith('.mp4'):
                continue
            p = os.path.join(dp, f)
            st = os.stat(p)
            h = hashlib.sha256(open(p, 'rb').read()).hexdigest()
            tier = 'confirmed' if 'stamped' in f else 'likely'
            files.append({'path': p, 'size': st.st_size, 'mtime_ns': st.st_mtime_ns,
                          'sha256': h, 'tier': tier, 'platform': 'tiktok',
                          'action': 'quarantine', 'reason': 'stub', 'evidence': 'stub',
                          'sidecars': [], 'width': 64, 'height': 64, 'duration': 1.0})
files.sort(key=lambda f: f['path'])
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
import csv, hashlib, json, os, shutil, sys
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
    if t.startswith('--'):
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
journal = os.path.abspath(journal)
with open(os.path.join(plan_dir, 'social_apply_calls.jsonl'), 'a',
          encoding='utf-8') as fh:
    fh.write(json.dumps(sys.argv) + '\n')
plan = json.load(open(plan_path, encoding='utf-8'))
files = [f for f in plan.get('files', [])
         if isinstance(f, dict) and isinstance(f.get('path'), str)]
roots = [os.path.abspath(r) for r in plan.get('roots', [])]
if action == 'skip':
    print('skip: 0 stamped videos deleted (0.0 MiB), 0 quarantined, %d listed as likely'
          % sum(1 for f in files if f.get('tier') == 'likely'))
    sys.exit(0)
if action not in ('quarantine', 'delete'):
    print('bad action %s' % action)
    sys.exit(2)
by_path = {f['path']: f for f in files}
problems, todo = [], []
if only:
    with open(only, newline='', encoding='utf-8') as fh:
        rows = list(csv.reader(fh))
    header = [h.strip().lower() for h in rows[0]] if rows else []
    if 'path' not in header or 'label' not in header:
        print('REFUSED: labels CSV needs path,label header')
        sys.exit(1)
    pi, li = header.index('path'), header.index('label')
    wanted = [r[pi] for r in rows[1:]
              if r and len(r) > max(pi, li) and r[li].strip().lower() == 'approve']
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
                and str(f.get('platform', '')).lower() in ('tiktok', 'kwai')]
    if not apply or '--confirm' not in argv:
        print('Confirmation token: deadbeef')
        print('PERMANENT DELETION - cannot be undone.')
        sys.exit(2)
    jf = open(journal, 'a', encoding='utf-8')
    n = 0
    try:
        for f in eligible:
            if os.path.exists(f['path']):
                os.unlink(f['path'])
            jf.write(json.dumps({'action': 'delete', 'status': 'deleted',
                                 'src': f['path'], 'path': f['path'],
                                 'sha256': f.get('sha256')}) + '\n')
            n += 1
    finally:
        jf.close()
    print('%d stamped videos deleted (0.0 MiB), 0 quarantined, %d listed as likely'
          % (n, sum(1 for f in files if f.get('tier') == 'likely')))
    sys.exit(0)
if apply and not only and not allow and todo:
    print('REFUSED: --apply without --only would quarantine %d unreviewed '
          'confirmed file(s)' % len(todo))
    sys.exit(1)
live = {}
if os.path.exists(journal):
    for line in open(journal, encoding='utf-8'):
        line = line.strip()
        if not line:
            continue
        r = json.loads(line)
        if r.get('action') == 'apply' and r.get('dst'):
            live[r['dst']] = r
        elif r.get('action') == 'undo' and r.get('dst'):
            live.pop(r['dst'], None)
live_src = {r.get('src'): r for r in live.values()}
refused, done = [], 0
jf = open(journal, 'a', encoding='utf-8') if apply else None
try:
    for f in todo:
        src = f['path']
        if src in live_src and os.path.exists(live_src[src].get('dst', '')):
            print('[skip] already quarantined: %s' % src)
            continue
        why = None
        if not os.path.isfile(src):
            why = 'missing since the scan (stale plan): %s' % src
        else:
            st = os.stat(src)
            if st.st_size != f.get('size') or st.st_mtime_ns != f.get('mtime_ns'):
                why = 'size/mtime changed since the scan (stale plan): %s' % src
            elif hashlib.sha256(open(src, 'rb').read()).hexdigest() != f.get('sha256'):
                why = 'content changed since the scan (stale plan): %s' % src
        dst = None
        qroot = os.path.abspath(quarantine) if quarantine else None
        if why is None:
            for root in roots:
                if src.startswith(root + os.sep):
                    if qroot is None:
                        qroot = os.path.join(root, '_social_stamp')
                    dst = os.path.join(qroot, os.path.relpath(src, root))
                    break
            if dst is None:
                why = 'file is outside every scanned root: %s' % src
        if why is not None:
            refused.append((src, why))
            print('REFUSED - %s' % why)
            continue
        if not apply:
            print('[dry-run] quarantine %s -> %s (%s, tier %s)'
                  % (src, dst, f.get('platform', '?'), f.get('tier', '?')))
            done += 1
            continue
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        shutil.move(src, dst)
        jf.write(json.dumps({'action': 'apply', 'unit': 'social:' + src,
                             'src': src, 'dst': dst, 'tier': f.get('tier'),
                             'platform': f.get('platform'),
                             'sha256': f.get('sha256'),
                             'quarantine_root': qroot}) + '\n')
        done += 1
        print('quarantined %s -> %s' % (src, dst))
    if jf is not None:
        jf.flush()
finally:
    if jf is not None:
        jf.close()
print('%s: %d file(s) quarantined, %d refused'
      % ('done' if apply else 'would quarantine', done, len(refused)))
if apply:
    print('%d stamped videos deleted (0.0 MiB), %d quarantined, %d listed as likely'
          % (0, done, sum(1 for f in files if f.get('tier') == 'likely')))
sys.exit(3 if refused else 0)
'''

_STUB_SOCIAL_UNDO = r'''
import json, os, shutil, sys
argv = sys.argv[1:]
dry = '--dry-run' in argv
pos = [t for t in argv if not t.startswith('-')]
if not pos:
    print('missing journal')
    sys.exit(2)
journal = os.path.abspath(pos[0])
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
if dry:
    for r in live.values():
        print('[dry-run] restore %s -> %s' % (r['dst'], r['src']))
    print('would restore %d file(s)' % len(live))
    sys.exit(0)
jf = open(journal, 'a', encoding='utf-8')
n = 0
try:
    for dst, r in sorted(live.items()):
        if not os.path.exists(dst):
            continue
        os.makedirs(os.path.dirname(r['src']), exist_ok=True)
        shutil.move(dst, r['src'])
        jf.write(json.dumps({'action': 'undo', 'dst': dst, 'src': r['src']}) + '\n')
        n += 1
finally:
    jf.close()
print('restored %d file(s)' % n)
'''


def make_stub(base, tag):
    d = os.path.join(base, "stub-%s" % tag, "media-dedup")
    scripts = os.path.join(d, "scripts")
    os.makedirs(scripts, exist_ok=True)
    with open(os.path.join(d, "SKILL.md"), "w", encoding="utf-8") as fh:
        fh.write("---\nname: media-dedup\n"
                 "description: stub sibling with coherent dedup+social for tests\n"
                 "metadata:\n  version: \"1.0.0\"\n---\n")
    for name, text in (("scan.py", _STUB_DEDUP_SCAN),
                       ("apply.py", _STUB_DEDUP_APPLY),
                       ("undo.py", _STUB_DEDUP_UNDO),
                       ("social_scan.py", _STUB_SOCIAL_SCAN),
                       ("social_apply.py", _STUB_SOCIAL_APPLY),
                       ("social_undo.py", _STUB_SOCIAL_UNDO)):
        with open(os.path.join(scripts, name), "w", encoding="utf-8") as fh:
            fh.write(text)
    return os.path.join(base, "stub-%s" % tag)


def make_files(src):
    data = {
        "keep_stamped.mp4": b"stamped-video-A",
        "dup_stamped.mp4": b"stamped-video-A",
        "solo_stamped.mp4": b"stamped-video-B",
        "keep_plain.mp4": b"plain-video-C",
        "dup_plain.mp4": b"plain-video-C",
    }
    for name, blob in data.items():
        with open(os.path.join(src, name), "wb") as fh:
            fh.write(blob)
    return data


def init_flow(base, tag):
    root = os.path.join(base, tag)
    src = os.path.join(root, "src")
    state = os.path.join(root, "state")
    os.makedirs(src)
    make_files(src)
    stub = make_stub(base, tag)
    p = con("init", "--state", state, "--source", src,
            "--dest", os.path.join(root, "dest"), "--tz", "America/Sao_Paulo",
            "--work-mode", "in-place", "--min-age", "0", "--skip", "repair",
            "--skip", "sensitive", "--skip", "convert", "--skills-dir", stub)
    check(p.returncode == 0, "%s: init exits 0" % tag, p.stderr[-400:])
    if p.returncode != 0:
        return None, None
    p = con("scan", "--state", state, "dedup")
    check(p.returncode == 0, "%s: scan dedup exits 0" % tag, p.stderr[-500:])
    if p.returncode != 0:
        return None, None
    return state, src


def part_overlap_flow(base):
    state, src = init_flow(base, "591-flow")
    if state is None:
        return
    p = con("dry-run", "--state", state, "dedup", "--social-action", "quarantine")
    check(p.returncode == 0, "overlap: dry-run exits 0 (rc=%d: %s)"
          % (p.returncode, (p.stderr or "")[-500:]))
    if p.returncode != 0:
        return
    out = p.stdout or ""
    tok = token_of(p)
    check("[already handled by dedup] " + os.path.join(src, "dup_stamped.mp4") in out,
          "overlap: dry-run marks the stamped non-keeper as already handled by dedup",
          out[-1200:])
    check("already handled by dedup: 1 file(s)" in out,
          "overlap: dry-run prints the overlap count", out[-800:])
    check("would quarantine: 2 file(s) quarantined, 0 refused" in out,
          "overlap: dry-run counts only the social-owned rows (2)", out[-800:])
    check("WARNING: 1 duplicate group(s) would leave no copy in the library" in out,
          "overlap: dry-run warns when every copy leaves the library", out[-800:])
    check("1 with every copy stamped" in out,
          "overlap: warning counts the all-stamped group", out[-800:])
    st = read_state(state)
    rec = st["stages"]["dedup"]
    dr = (rec.get("dry_run") or {}).get("social") or {}
    check(dr.get("overlap") == 1, "overlap: dry_run records overlap=1: %r" % dr)
    check(dr.get("no_copy_groups") == 1 and dr.get("all_stamped_groups") == 1,
          "overlap: dry_run records group warnings: %r" % dr)
    with open(os.path.join(state, "plans", "02-dedup", "dryrun.txt"),
              encoding="utf-8") as fh:
        dry = fh.read()
    check("already handled by dedup" in dry and "WARNING: 1 duplicate group(s)" in dry,
          "overlap: dryrun.txt keeps overlap + warning")
    calls_path = os.path.join(state, "plans", "02-dedup", "social",
                              "social_apply_calls.jsonl")
    calls = [json.loads(x) for x in open(calls_path, encoding="utf-8") if x.strip()]
    dry_call = calls[-1]
    check(any(str(x).endswith("social_plan.effective.json") for x in dry_call),
          "overlap: dry-run passes the filtered effective plan to social_apply: %r"
          % dry_call)
    p = con("apply", "--state", state, "dedup", "--confirm", tok or "missing")
    check(p.returncode == 0, "overlap: apply exits 0 (rc=%d: %s)"
          % (p.returncode, (p.stdout or "")[-500:] + (p.stderr or "")[-500:]))
    if p.returncode != 0:
        return
    out = p.stdout or ""
    check("2 file(s) quarantined, 0 refused, 1 already handled by dedup" in out,
          "overlap: apply reports the same counts as the dry-run", out[-800:])
    st = read_state(state)
    check(st["stages"]["dedup"]["status"] == "applied",
          "overlap: stage status applied")
    sa = st["stages"]["dedup"].get("social_apply") or {}
    check(sa.get("overlap") == 1 and sa.get("quarantined") == 2
          and sa.get("refused") == 0,
          "overlap: state records apply counts/overlap: %r" % sa)
    q = os.path.join(src, "_duplicados")
    s = os.path.join(src, "_social_stamp")
    check(os.path.isfile(os.path.join(q, "dup_stamped.mp4")),
          "overlap: dedup moved the stamped non-keeper to _duplicados/")
    check(os.path.isfile(os.path.join(q, "dup_plain.mp4")),
          "overlap: dedup moved the plain duplicate to _duplicados/")
    check(not os.path.exists(os.path.join(src, "dup_stamped.mp4")),
          "overlap: stamped non-keeper left the work root")
    check(os.path.isfile(os.path.join(s, "keep_stamped.mp4"))
          and os.path.isfile(os.path.join(s, "solo_stamped.mp4")),
          "overlap: social moved the keeper and the solo stamp to _social_stamp/")
    check(not os.path.exists(os.path.join(s, "dup_stamped.mp4")),
          "overlap: social did not touch the dedup-handled row")
    check(os.path.isfile(os.path.join(src, "keep_plain.mp4")),
          "overlap: plain keeper stays in the work root")
    sj = os.path.join(state, "plans", "02-dedup", "social", "journal.jsonl")
    srecs = [json.loads(x) for x in open(sj, encoding="utf-8") if x.strip()]
    snames = {os.path.basename(r.get("src", "")) for r in srecs
              if r.get("action") == "apply"}
    check(snames == {"keep_stamped.mp4", "solo_stamped.mp4"},
          "overlap: social journal holds only social-moved rows: %r" % snames)
    dj = os.path.join(state, "plans", "02-dedup", "journal.jsonl")
    drecs = [json.loads(x) for x in open(dj, encoding="utf-8") if x.strip()]
    dnames = {os.path.basename(r.get("src", "")) for r in drecs
              if r.get("action") == "apply"}
    check({"dup_stamped.mp4", "dup_plain.mp4"} <= dnames,
          "overlap: dedup journal holds the duplicate moves: %r" % dnames)
    # undo restores both sub-steps
    p = con("undo", "--state", state, "--to", "dedup", "--dry-run")
    check(p.returncode == 0, "overlap: undo dry-run exits 0")
    check("dedup (social-stamp)" in (p.stdout or "")
          and "[dry-run] restore" in (p.stdout or ""),
          "overlap: undo dry-run chains both sub-steps", (p.stdout or "")[-800:])
    utok = token_of(p)
    p = con("undo", "--state", state, "--to", "dedup", "--confirm", utok or "x")
    check(p.returncode == 0, "overlap: undo confirm exits 0 (rc=%d: %s)"
          % (p.returncode, (p.stderr or "")[-400:]))
    for name in ("keep_stamped.mp4", "dup_stamped.mp4", "solo_stamped.mp4",
                 "keep_plain.mp4", "dup_plain.mp4"):
        check(os.path.isfile(os.path.join(src, name)),
              "overlap: undo restored %s to the work root" % name)


def part_labels_overlap(base):
    state, src = init_flow(base, "591-labels")
    if state is None:
        return
    with open(os.path.join(state, "plans", "02-dedup", "social",
                           "social_plan.json"), encoding="utf-8") as fh:
        social_plan = json.load(fh)
    by_name = {os.path.basename(f["path"]): f["path"]
               for f in social_plan.get("files", [])}
    labels = os.path.join(os.path.dirname(src), "labels.csv")
    with open(labels, "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["path", "label"])
        w.writerow([by_name["dup_stamped.mp4"], "approve"])
        w.writerow([by_name["solo_stamped.mp4"], "approve"])
        w.writerow([by_name["keep_stamped.mp4"], "reject"])
    p = con("dry-run", "--state", state, "dedup", "--social-labels", labels)
    check(p.returncode == 0, "labels overlap: dry-run exits 0 (rc=%d: %s)"
          % (p.returncode, (p.stderr or "")[-500:]))
    if p.returncode != 0:
        return
    out = p.stdout or ""
    tok = token_of(p)
    check("already handled by dedup: 1 file(s)" in out
          and "dup_stamped.mp4" in out,
          "labels overlap: dry-run reports the approved duplicate as handled", out[-1000:])
    check("would quarantine: 1 file(s) quarantined, 0 refused" in out,
          "labels overlap: only the non-overlap approved row remains to move",
          out[-800:])
    check("WARNING:" not in out,
          "labels overlap: rejected keeper means a copy stays (no warning)", out[-800:])
    st = read_state(state)
    dr = (st["stages"]["dedup"].get("dry_run") or {}).get("social") or {}
    check(dr.get("labels") == os.path.abspath(labels)
          and (dr.get("approved") or {}).get("confirmed") == 2,
          "labels overlap: labels still bound in state: %r" % dr)
    p = con("apply", "--state", state, "dedup", "--confirm", tok or "missing")
    check(p.returncode == 0, "labels overlap: apply exits 0 (rc=%d: %s)"
          % (p.returncode, (p.stdout or "")[-400:] + (p.stderr or "")[-400:]))
    if p.returncode != 0:
        return
    check("1 file(s) quarantined, 0 refused, 1 already handled by dedup" in (p.stdout or ""),
          "labels overlap: apply counts match the dry-run", (p.stdout or "")[-600:])
    check(os.path.isfile(os.path.join(src, "_social_stamp", "solo_stamped.mp4")),
          "labels overlap: approved non-duplicate moved to _social_stamp/")
    check(os.path.isfile(os.path.join(src, "_duplicados", "dup_stamped.mp4")),
          "labels overlap: approved duplicate moved by dedup")
    check(os.path.isfile(os.path.join(src, "keep_stamped.mp4")),
          "labels overlap: rejected keeper stayed in the work root")
    p = con("undo", "--state", state, "--to", "dedup", "--dry-run")
    utok = token_of(p)
    p = con("undo", "--state", state, "--to", "dedup", "--confirm", utok or "x")
    check(p.returncode == 0, "labels overlap: undo exits 0")
    for name in ("dup_stamped.mp4", "solo_stamped.mp4"):
        check(os.path.isfile(os.path.join(src, name)),
              "labels overlap: undo restored %s" % name)


def part_refusal_flow(base):
    state, src = init_flow(base, "591-refuse")
    if state is None:
        return
    sp = os.path.join(state, "plans", "02-dedup", "social", "social_plan.json")
    with open(sp, encoding="utf-8") as fh:
        plan = json.load(fh)
    for f in plan["files"]:
        if os.path.basename(f["path"]) == "solo_stamped.mp4":
            f["sha256"] = "0" * 64
    ghost = os.path.join(src, "ghost_stamp.mp4")
    plan["files"].append({"path": ghost, "size": 1, "mtime_ns": 1,
                          "sha256": "0" * 64, "tier": "confirmed",
                          "platform": "tiktok", "action": "quarantine",
                          "reason": "stub", "evidence": "stub", "sidecars": []})
    with open(sp, "w", encoding="utf-8") as fh:
        json.dump(plan, fh)
    p = con("dry-run", "--state", state, "dedup", "--social-action", "quarantine")
    out = p.stdout or ""
    check(p.returncode == 0, "refusal: dry-run completes (rc=%d)" % p.returncode)
    check("REFUSED - content changed since the scan" in out
          and "solo_stamped.mp4" in out,
          "refusal: changed stamped file is refused", out[-1200:])
    check("REFUSED - missing since the scan" in out and "ghost_stamp.mp4" in out,
          "refusal: missing stamped file is refused", out[-1200:])
    check("[social-stamp partial refusal: exit 3]" in out,
          "refusal: dry-run marks the partial refusal", out[-800:])
    tok = token_of(p)
    p = con("apply", "--state", state, "dedup", "--confirm", tok or "missing")
    check(p.returncode == 3, "refusal: apply exits 3 (rc=%d: %s)"
          % (p.returncode, (p.stdout or "")[-400:] + (p.stderr or "")[-400:]))
    st = read_state(state)
    check(st["stages"]["dedup"]["status"] == "applied-with-refusals",
          "refusal: stage status applied-with-refusals: %r"
          % st["stages"]["dedup"]["status"])
    check(os.path.isfile(os.path.join(src, "solo_stamped.mp4")),
          "refusal: changed file was not moved")
    check(not os.path.exists(ghost),
          "refusal: missing file stays absent")


def main():
    tmp = os.path.realpath(tempfile.mkdtemp(prefix="consolidate-591-"))
    try:
        part_overlap_flow(tmp)
        part_labels_overlap(tmp)
        part_refusal_flow(tmp)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    if FAILED:
        print("\n%d failure(s)" % len(FAILED))
        return 1
    print("\nall checks passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
