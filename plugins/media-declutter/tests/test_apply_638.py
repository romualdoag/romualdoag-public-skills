#!/usr/bin/env python3
"""Synthetic tests for media-declutter review/apply/undo (DECLUTTER-REVIEW-APPLY #638).

Run: python3 -I plugins/media-declutter/tests/test_apply_638.py
No network, no real user files; fixtures are generated in a temp dir.
HOME/XDG_CACHE_HOME are redirected into the temp dir (P7).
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
SCRIPTS = os.path.join(PLUGIN, "skills", "media-declutter", "scripts")
SCANNER = os.path.join(SCRIPTS, "declutter_scan.py")
APPLY = os.path.join(SCRIPTS, "apply.py")
UNDO = os.path.join(SCRIPTS, "undo.py")
sys.path.insert(0, SCRIPTS)
import review_ui as ru  # noqa: E402

FF = ["ffmpeg", "-nostdin", "-hide_banner", "-v", "error", "-y"]
passed = 0
failed = []


def check(name, cond, detail=""):
    global passed
    if cond:
        passed += 1
        print("ok   %s" % name)
    else:
        failed.append(name)
        print("FAIL %s %s" % (name, detail))


def sh(cmd):
    return subprocess.run(cmd, capture_output=True, text=True)


def img(path, color="red", marker=True):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    r = sh(FF + ["-f", "lavfi", "-i", "color=%s:size=32x24" % color,
                 "-frames:v", "1", path])
    assert r.returncode == 0, r.stderr
    if marker:
        r = sh(["exiftool", "-overwrite_original", "-q", "-q",
                "-UserComment=Screenshot", path])
        assert r.returncode == 0, r.stderr


def sha_tree(root):
    out = {}
    for dp, dns, fns in os.walk(root):
        dns.sort()
        for fn in sorted(fns):
            p = os.path.join(dp, fn)
            with open(p, "rb") as fh:
                out[os.path.relpath(p, root)] = hashlib.sha256(fh.read()).hexdigest()
    return out


def env_for(work):
    home = os.path.join(work, "home")
    cache = os.path.join(work, "cache")
    os.makedirs(home, exist_ok=True)
    os.makedirs(cache, exist_ok=True)
    env = dict(os.environ)
    env["HOME"] = home
    env["XDG_CACHE_HOME"] = cache
    env["USERPROFILE"] = home
    return env


def run(cmd, work, env_extra=None):
    e = env_for(work)
    if env_extra:
        e.update(env_extra)
    return subprocess.run([sys.executable, "-I"] + cmd, capture_output=True,
                          text=True, timeout=180, env=e)


def run_scan(lib, out, work):
    return run([SCANNER, lib, "--out", out, "--cache", "", "--min-age", "0"], work)


def load_plan(out):
    with open(os.path.join(out, "plan.json"), encoding="utf-8") as fh:
        return json.load(fh)


def write_labels(path, plan, verdicts):
    with open(path, "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["path", "label", "class", "subclass", "reasons"])
        for row in plan["rows"]:
            lab = verdicts.get(row["path"])
            if lab:
                w.writerow([row["path"], lab, row["class"], row["subclass"],
                            ";".join(row["reasons"])])


def token_of(proc):
    for line in (proc.stdout or "").splitlines():
        if line.startswith("Confirmation token:"):
            return line.split(":", 1)[1].strip()
    return None


def test_grouped_review(work):
    """Grouped review by class|origin|day; batch vote labels only that group; resume skips."""
    items = [
        {"path": "/x/a.png", "row": {"path": "/x/a.png", "class": "junk-candidate",
                                     "subclass": "screenshot", "reasons": "usercomment_screenshot",
                                     "origin": "whatsapp", "capture_date": "2024-01-02 10:00:00"}},
        {"path": "/x/b.png", "row": {"path": "/x/b.png", "class": "junk-candidate",
                                     "subclass": "screenshot", "reasons": "usercomment_screenshot",
                                     "origin": "whatsapp", "capture_date": "2024-01-02 10:01:00"}},
        {"path": "/x/c.png", "row": {"path": "/x/c.png", "class": "junk-candidate",
                                     "subclass": "screenshot", "reasons": "usercomment_screenshot",
                                     "origin": "whatsapp", "capture_date": "2024-01-03 10:00:00"}},
        {"path": "/x/d.mp4", "row": {"path": "/x/d.mp4", "class": "review",
                                     "subclass": "screen_recording",
                                     "reasons": "screen_recording_name:rpreplay",
                                     "origin": "unknown", "capture_date": ""}},
    ]
    keys = [ru.group_of("declutter", it) for it in items]
    check("group: class|origin|month-day burst",
          keys == ["junk-candidate|whatsapp|2024-01-02",
                   "junk-candidate|whatsapp|2024-01-02",
                   "junk-candidate|whatsapp|2024-01-03",
                   "review|unknown|sem-data"], str(keys))
    labels = os.path.join(work, "group_labels.csv")
    state = ru.ReviewState(items, labels, "declutter", {})
    ok, info = state.vote_group("junk-candidate|whatsapp|2024-01-02", "junk")
    check("group: batch vote ok and labels only its 2 rows",
          ok and info.get("applied") == 2, "%s %s" % (ok, info))
    rows = list(csv.reader(open(labels, newline="", encoding="utf-8")))
    check("group: vote_group wrote only the two paths of that group",
          sorted(r[0] for r in rows[1:]) == ["/x/a.png", "/x/b.png"],
          str(rows))
    remaining = state.remaining()
    check("group: remaining skips already-labelled items in the group",
          sorted(it["name"] for it in remaining) == ["c.png", "d.mp4"],
          str(remaining))
    # resume: a fresh state reading labels.csv skips the labelled paths
    voted = ru.load_labels(labels)
    state2 = ru.ReviewState(items, labels, "declutter", voted)
    rem2 = state2.remaining()
    check("group: resume from labels.csv hides labelled rows",
          sorted(it["name"] for it in rem2) == ["c.png", "d.mp4"],
          str(rem2))
    ok, info = state2.vote_group("junk-candidate|whatsapp|2024-01-03", "keep")
    rows = list(csv.reader(open(labels, newline="", encoding="utf-8")))
    check("group: second batch vote labels only the other group (keep is not junk)",
          ok and info.get("applied") == 1
          and any(r[0] == "/x/c.png" and r[1] == "keep" for r in rows[1:])
          and not any(r[0] == "/x/d.mp4" for r in rows[1:]),
          str(rows))


def test_apply_undo_lifecycle(work):
    """apply without labels moves nothing; whole unit quarantine; undo byte-identical."""
    lib = os.path.join(work, "lib_apply")
    a = os.path.join(lib, "unit_a.png")
    b = os.path.join(lib, "unit_b.png")
    img(a, "red")
    img(b, "blue")
    xmp = a + ".xmp"
    with open(xmp, "w", encoding="utf-8") as fh:
        fh.write("<x:xmpmeta><rdf:Description xmp:Label=\"Blue\"/></x:xmpmeta>\n")
    take = a + ".json"
    with open(take, "w", encoding="utf-8") as fh:
        json.dump({"title": "unit_a.png",
                   "photoTakenTime": {"timestamp": "1704164645"}}, fh)
    before = sha_tree(lib)
    out = os.path.join(work, "plan_apply")
    r = run_scan(lib, out, work)
    check("apply-life: scan exits 0", r.returncode == 0, r.stderr[-400:])
    plan = load_plan(out)
    check("apply-life: plan lists both capture units", len(plan["rows"]) == 2,
          str([x["path"] for x in plan["rows"]]))
    labels_all = os.path.join(work, "labels_apply.csv")
    write_labels(labels_all, plan, {a: "junk", b: "keep"})
    labels_junk = os.path.join(work, "labels_junk.csv")
    write_labels(labels_junk, plan, {a: "junk"})

    # DoD: apply without labels moves nothing
    r = run([APPLY, os.path.join(out, "plan.json"), "--apply"], work)
    check("apply without labels moves nothing",
          r.returncode == 0 and sha_tree(lib) == before,
          "rc=%d %s" % (r.returncode, r.stdout[-300:]))
    # only junk labels selected; keep rows ignored
    r = run([APPLY, os.path.join(out, "plan.json"), "--only", labels_all], work)
    tok = token_of(r)
    check("apply dry-run prints a token", r.returncode == 0 and bool(tok),
          "%s %s" % (r.returncode, r.stdout[-300:]))
    check("apply dry-run lists only the approved unit",
          a in r.stdout and b not in r.stdout, r.stdout[-400:])
    # wrong/missing token refuses
    r = run([APPLY, os.path.join(out, "plan.json"), "--only", labels_all,
             "--apply", "--confirm", "deadbeef"], work)
    check("apply wrong token refuses and moves nothing",
          r.returncode == 1 and sha_tree(lib) == before,
          "rc=%d %s" % (r.returncode, r.stdout[-300:]))
    r = run([APPLY, os.path.join(out, "plan.json"), "--only", labels_all,
             "--apply", "--confirm", tok], work)
    check("apply with token quarantines the whole unit",
          r.returncode == 0
          and not os.path.exists(a) and not os.path.exists(xmp)
          and not os.path.exists(take) and os.path.exists(b)
          and os.path.isfile(os.path.join(lib, "_declutter", "unit_a.png"))
          and os.path.isfile(os.path.join(lib, "_declutter", "unit_a.png.xmp"))
          and os.path.isfile(os.path.join(lib, "_declutter", "unit_a.png.json")),
          "rc=%d %s" % (r.returncode, r.stdout[-500:]))
    journal = os.path.join(out, "journal.jsonl")
    recs = [json.loads(l) for l in open(journal, encoding="utf-8") if l.strip()]
    finals = [x for x in recs if x.get("action") == "apply"
              and x.get("status") == "applied"]
    movings = [x for x in recs if x.get("action") == "apply"
               and x.get("status") == "moving"]
    check("apply journals SHA-256 for every moved file",
          len(finals) == 3 and all(len(x.get("sha256", "")) == 64 for x in finals),
          str(recs[:3]))
    check("journal writes intent (moving) before the final applied record",
          len(movings) == 3
          and all(recs.index(m) < recs.index(f)
                  for m in movings
                  for f in finals if f["src"] == m["src"]),
          str([(x.get("status"), os.path.basename(x.get("src", "")))
               for x in recs]))
    # undo restores byte-identical
    r = run([UNDO, journal, "--dry-run"], work)
    check("undo dry-run reports restore", r.returncode == 0 and "restore" in r.stdout,
          r.stdout[-300:])
    r = run([UNDO, journal], work)
    check("undo restores byte-identical tree",
          r.returncode == 0 and sha_tree(lib) == before,
          "rc=%d %s" % (r.returncode, r.stdout[-300:]))


def test_stale_changed_refused(work):
    lib = os.path.join(work, "lib_stale")
    p = os.path.join(lib, "shot.png")
    img(p, "green")
    out = os.path.join(work, "plan_stale")
    r = run_scan(lib, out, work)
    plan = load_plan(out)
    labels = os.path.join(work, "labels_stale.csv")
    write_labels(labels, plan, {p: "junk"})
    r = run([APPLY, os.path.join(out, "plan.json"), "--only", labels], work)
    tok = token_of(r)
    check("stale: initial dry-run token", r.returncode == 0 and bool(tok),
          r.stdout[-300:])
    # same-size content change after the dry-run invalidates the token
    with open(p, "rb") as fh:
        data = fh.read()
    with open(p, "wb") as fh:
        fh.write(bytes([data[0] ^ 0xFF]) + data[1:])
    r = run([APPLY, os.path.join(out, "plan.json"), "--only", labels,
             "--apply", "--confirm", tok], work)
    check("stale: changed unit refuses (old token) and nothing moves",
          r.returncode == 1 and os.path.isfile(p),
          "rc=%d %s" % (r.returncode, r.stdout[-300:]))
    # size changed since the scan: dry-run refuses the whole unit
    with open(p, "ab") as fh:
        fh.write(b"extra")
    r = run([APPLY, os.path.join(out, "plan.json"), "--only", labels], work)
    check("stale: size changed since scan is refused whole (exit 3)",
          r.returncode == 3 and "REFUSED" in r.stdout and os.path.isfile(p),
          "rc=%d %s" % (r.returncode, r.stdout[-400:]))


def test_delete_token_and_guards(work):
    lib = os.path.join(work, "lib_delete")
    a = os.path.join(lib, "del_a.png")
    b = os.path.join(lib, "del_b.png")
    img(a, "red")
    img(b, "blue")
    xmp = b + ".xmp"
    with open(xmp, "w", encoding="utf-8") as fh:
        fh.write("<x:xmpmeta><rdf:Description xmp:Label=\"Blue\"/></x:xmpmeta>\n")
    out = os.path.join(work, "plan_delete")
    r = run_scan(lib, out, work)
    plan = load_plan(out)
    labels_a = os.path.join(work, "labels_del_a.csv")
    write_labels(labels_a, plan, {a: "junk"})
    labels_b = os.path.join(work, "labels_del_b.csv")
    write_labels(labels_b, plan, {b: "junk"})
    # explicit delete choice: dry-run prints full list + token, deletes nothing
    r = run([APPLY, os.path.join(out, "plan.json"), "--only", labels_a,
             "--action", "delete"], work)
    tok = token_of(r)
    check("delete dry-run shows full list and token, removes nothing",
          r.returncode == 0 and a in r.stdout and "PERMANENT DELETION" in r.stdout
          and bool(tok) and os.path.isfile(a) and os.path.isfile(b),
          "rc=%d %s" % (r.returncode, r.stdout[-400:]))
    r = run([APPLY, os.path.join(out, "plan.json"), "--only", labels_a,
             "--action", "delete", "--apply"], work)
    check("delete without token removes nothing",
          r.returncode == 1 and os.path.isfile(a),
          "rc=%d %s" % (r.returncode, r.stdout[-300:]))
    r = run([APPLY, os.path.join(out, "plan.json"), "--only", labels_a,
             "--action", "delete", "--apply", "--confirm", tok], work)
    check("delete with token removes the approved unit",
          r.returncode == 0 and not os.path.exists(a) and os.path.isfile(b),
          "rc=%d %s" % (r.returncode, r.stdout[-300:]))
    r = run([UNDO, os.path.join(out, "journal.jsonl")], work)
    check("undo reports deleted files as not restorable",
          r.returncode == 0
          and "deleted at the user's request, cannot be restored" in r.stdout,
          r.stdout[-400:])
    # sidecar metadata: delete refused whole, nothing removed
    r = run([APPLY, os.path.join(out, "plan.json"), "--only", labels_b,
             "--action", "delete"], work)
    check("delete refuses a unit with extra sidecar metadata",
          r.returncode == 3 and "extra sidecar metadata" in r.stdout
          and os.path.isfile(b) and os.path.exists(xmp),
          "rc=%d %s" % (r.returncode, r.stdout[-400:]))
    # hard-link alias: delete refused whole
    lib2 = os.path.join(work, "lib_hardlink")
    c = os.path.join(lib2, "del_c.png")
    img(c, "yellow")
    d = os.path.join(lib2, "del_c_alias.png")
    os.link(c, d)
    out2 = os.path.join(work, "plan_hardlink")
    r = run_scan(lib2, out2, work)
    plan2 = load_plan(out2)
    labels_c = os.path.join(work, "labels_del_c.csv")
    write_labels(labels_c, plan2, {c: "junk", d: "junk"})
    r = run([APPLY, os.path.join(out2, "plan.json"), "--only", labels_c,
             "--action", "delete"], work)
    check("delete refuses hard-link alias units",
          r.returncode == 3 and "hard-link" in r.stdout
          and os.path.isfile(c) and os.path.isfile(d),
          "rc=%d %s" % (r.returncode, r.stdout[-400:]))


def test_journal_intent_rollback(work):
    """Interrupted quarantine rolls back, cancels its intent, leaves no live record."""
    lib = os.path.join(work, "lib_crash")
    p = os.path.join(lib, "shot.png")
    img(p, "orange")
    with open(p, "rb") as fh:
        before = fh.read()
    out = os.path.join(work, "plan_crash")
    r = run_scan(lib, out, work)
    plan = load_plan(out)
    labels = os.path.join(work, "labels_crash.csv")
    write_labels(labels, plan, {p: "junk"})
    r = run([APPLY, os.path.join(out, "plan.json"), "--only", labels], work)
    tok = token_of(r)
    code = (
        "import sys\n"
        "sys.path.insert(0, %r)\n"
        "import apply as ap\n"
        "def boom(*a, **k):\n"
        "    raise KeyboardInterrupt('simulated interruption')\n"
        "ap.move_file = boom\n"
        "sys.argv = ['apply.py', %r, '--only', %r, '--apply', '--confirm', %r]\n"
        "try:\n"
        "    ap.main()\n"
        "except KeyboardInterrupt:\n"
        "    print('INTERRUPTED')\n"
    ) % (SCRIPTS, os.path.join(out, "plan.json"), labels, tok)
    r = run(["-c", code], work)
    journal = os.path.join(out, "journal.jsonl")
    recs = [json.loads(l) for l in open(journal, encoding="utf-8") if l.strip()]
    check("crash: file stays at original path after interruption",
          r.returncode == 0 and os.path.isfile(p)
          and not os.path.exists(os.path.join(lib, "_declutter", "shot.png"))
          and open(p, "rb").read() == before,
          "rc=%d %s %s" % (r.returncode, r.stdout[-300:], r.stderr[-300:]))
    check("crash: intent was journaled then cancelled (moving + undo, no live apply)",
          any(x.get("status") == "moving" for x in recs)
          and any(x.get("action") == "undo" for x in recs),
          str(recs))
    r = run([UNDO, journal], work)
    check("crash: undo sees no live record to restore",
          r.returncode == 0 and "0 unit(s)" in r.stdout,
          r.stdout[-300:])
    # hard kill: intent written but the file never left its original path
    digest = hashlib.sha256(before).hexdigest()
    dst = os.path.join(lib, "_declutter", "shot.png")
    hk = os.path.join(out, "hardkill_journal.jsonl")
    with open(hk, "w", encoding="utf-8") as fh:
        fh.write(json.dumps({"action": "apply", "status": "moving",
                             "unit": "declutter:" + p, "src": p, "dst": dst,
                             "sha256": digest}) + "\n")
    r = run([UNDO, hk, "--dry-run"], work)
    check("hard-kill before move: orphan intent is ignored by undo",
          r.returncode == 0 and "0 unit(s)" in r.stdout and os.path.isfile(p),
          "rc=%d %s" % (r.returncode, r.stdout[-300:]))
    # hard kill after the rename but before the final record: still restorable
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    os.replace(p, dst)
    r = run([UNDO, hk], work)
    check("hard-kill after move: moving intent still restores byte-identical",
          r.returncode == 0 and os.path.isfile(p)
          and not os.path.exists(dst) and open(p, "rb").read() == before,
          "rc=%d %s" % (r.returncode, r.stdout[-300:]))


def test_sensitive_refused_in_apply(work):
    """A .nsfw-marked unit in a hand-built plan is refused before any read/move."""
    lib = os.path.join(work, "lib_nsfw")
    p = os.path.join(lib, "shot.nsfw.png")
    img(p, "purple")
    out = os.path.join(work, "plan_nsfw")
    r = run_scan(lib, out, work)
    plan = load_plan(out)
    check("sensitive: scanner excludes the .nsfw unit", not plan["rows"], str(plan["rows"]))
    # hand-build a plan row pointing at it: apply must still refuse the unit
    fake = dict(plan)
    fake["schema"] = 1
    fake["tool"] = "media-declutter/declutter_scan.py"
    fake["options"] = {"roots": [lib]}
    row = {"unit_id": "u1", "path": p, "members": [p], "sidecars": [],
           "takeouts": [], "class": "junk-candidate", "subclass": "screenshot",
           "reasons": ["usercomment_screenshot"], "origin": "unknown",
           "capture_date": "", "original_name": os.path.basename(p),
           "size_bytes": os.path.getsize(p), "kind": "image"}
    fake["rows"] = [row]
    plan_path = os.path.join(out, "fake_plan.json")
    with open(plan_path, "w", encoding="utf-8") as fh:
        json.dump(fake, fh)
    labels = os.path.join(work, "labels_nsfw.csv")
    with open(labels, "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["path", "label"])
        w.writerow([p, "junk"])
    r = run([APPLY, plan_path, "--only", labels], work)
    check("sensitive: apply refuses .nsfw unit (held out of galleries)",
          r.returncode == 3 and "media-sensitive marked" in r.stdout and os.path.isfile(p),
          "rc=%d %s" % (r.returncode, r.stdout[-300:]))


def run_all():
    work = tempfile.mkdtemp(prefix="media-declutter-638-")
    try:
        test_grouped_review(work)
        test_apply_undo_lifecycle(work)
        test_stale_changed_refused(work)
        test_journal_intent_rollback(work)
        test_delete_token_and_guards(work)
        test_sensitive_refused_in_apply(work)
    finally:
        shutil.rmtree(work, ignore_errors=True)
    print("\n%d checks, %d failed" % (passed + len(failed), len(failed)))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(run_all())
