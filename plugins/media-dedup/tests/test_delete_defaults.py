#!/usr/bin/env python3
"""Permanent-delete defaults for media-dedup (#555 social, #558 exact).

Synthetic files and hand-written plans only (no media tools needed).
Run: python3 -I plugins/media-dedup/tests/test_delete_defaults.py

Fail-before: on the pre-change code apply.py/social_apply.py have no
--exact-action/--action delete flow, no confirm token and no delete journal;
every test here fails behaviourally on that code.
"""
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPTS = os.path.join(os.path.dirname(HERE), "skills", "media-dedup", "scripts")
sys.path.insert(0, SCRIPTS)
import apply as ap  # noqa: E402


def sha256(p):
    h = hashlib.sha256()
    with open(p, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def run(script, *args):
    return subprocess.run([sys.executable, "-I", os.path.join(SCRIPTS, script)] + list(args),
                          capture_output=True, text=True)


def token_of(text):
    m = re.search(r"Confirmation token:\s*([0-9a-f]{8})", text)
    return m.group(1) if m else None


def write(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as fh:
        fh.write(data)


def manifest_for(paths):
    out = {}
    for p in paths:
        st = os.stat(p)
        out[p] = {"size": st.st_size, "mtime_ns": st.st_mtime_ns, "sha256": sha256(p)}
    return out


def make_world(tmp, exact=1, same=0, related=0, keeper_in_ref=False):
    """Plan with real byte files; keeper outside the root when requested."""
    root = os.path.join(tmp, "lib")
    ref = os.path.join(tmp, "ref")
    os.makedirs(root, exist_ok=True)
    groups, files = [], []
    for i in range(exact):
        name = "e%d.jpg" % (i + 1)
        data = b"exact-bytes-%d" % i
        kp = os.path.join(root, name)
        lp = os.path.join(root, "copy_%s" % name)
        write(kp, data)
        write(lp, data)
        if keeper_in_ref:
            os.makedirs(ref, exist_ok=True)
            rp = os.path.join(ref, "master_%s" % name)
            write(rp, data)
            kp = rp
        files += [kp, lp]
        groups.append((kp, lp, "exact", root))
    for i in range(same):
        kp = os.path.join(root, "s%d.jpg" % (i + 1))
        lp = os.path.join(root, "s%d_b.jpg" % (i + 1))
        write(kp, b"same-keeper-%d" % i)
        write(lp, b"same-other-%d" % i)
        files += [kp, lp]
        groups.append((kp, lp, "same", root))
    manifest = manifest_for(files)
    out_groups = []
    for kp, lp, tier, r in groups:
        out_groups.append({
            "tier": tier, "keeper": kp,
            "members": [
                {"path": kp, "keep": True, "keeper": True, "reference": keeper_in_ref,
                 "sidecars": [], "live": [], "root": r, "size": manifest[kp]["size"]},
                {"path": lp, "keep": False, "keeper": False, "reference": False,
                 "sidecars": [], "live": [], "root": r, "size": manifest[lp]["size"]},
            ],
        })
    rel = []
    for i in range(related):
        a = os.path.join(root, "r%d_a.jpg" % (i + 1))
        b = os.path.join(root, "r%d_b.jpg" % (i + 1))
        write(a, b"related-a-%d" % i)
        write(b, b"related-b-%d" % i)
        files += [a, b]
        manifest.update(manifest_for([a, b]))
        rel.append({"a": a, "b": b, "why": "crop"})
    out = os.path.join(tmp, "out")
    os.makedirs(out, exist_ok=True)
    plan = {"schema": 2, "roots": [root], "reference": [ref] if keeper_in_ref else [],
            "manifest": manifest, "groups": out_groups, "related": rel,
            "aliases": [], "scan_options": {"quarantine": None}}
    pp = os.path.join(out, "plan.json")
    with open(pp, "w", encoding="utf-8") as fh:
        json.dump(plan, fh)
    return {"root": root, "ref": ref, "out": out, "plan": pp, "groups": out_groups,
            "manifest": manifest}


def add_sidecar(member, path, data):
    write(path, data)
    member["sidecars"].append(path)
    return path


def add_live(member, path, data):
    write(path, data)
    member["live"].append(path)
    return path


def refresh_plan(world, extra_paths=()):
    files = list(world["manifest"]) + list(extra_paths)
    for g in world["groups"]:
        for m in g["members"]:
            files += list(m.get("sidecars") or []) + list(m.get("live") or [])
    world["manifest"].update(manifest_for([p for p in files if os.path.exists(p)]))
    with open(world["plan"], "w", encoding="utf-8") as fh:
        json.dump({"schema": 2, "roots": [world["root"]],
                   "reference": [world["ref"]] if os.path.isdir(world["ref"]) else [],
                   "manifest": world["manifest"], "groups": world["groups"],
                   "related": [], "aliases": [], "scan_options": {"quarantine": None}}, fh)


class ExactDeleteTests(unittest.TestCase):
    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp(prefix="dedup_del_"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)

    def test_dry_run_shows_list_size_keeper_permanent_and_token(self):
        w = make_world(self.tmp)
        loser = w["groups"][0]["members"][1]["path"]
        keeper = w["groups"][0]["keeper"]
        r = run("apply.py", w["plan"], "--exact-action", "delete")
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        out = r.stdout
        self.assertIn("PERMANENT DELETION", out)
        self.assertIn("cannot be undone", out.lower())
        self.assertIn(loser, out)
        self.assertIn(keeper, out)
        self.assertIn("keeper", out.lower())
        self.assertRegex(out, r"\d+ file\(s\), [0-9.]+ MiB")
        self.assertTrue(token_of(out))
        self.assertTrue(os.path.isfile(loser) and os.path.isfile(keeper))

    def test_delete_requires_token_and_yes_alone_is_not_enough(self):
        w = make_world(self.tmp)
        loser = w["groups"][0]["members"][1]["path"]
        r = run("apply.py", w["plan"], "--exact-action", "delete", "--apply")
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        self.assertTrue(os.path.isfile(loser))
        r = run("apply.py", w["plan"], "--exact-action", "delete", "--apply", "--yes")
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        self.assertTrue(os.path.isfile(loser))
        r = run("apply.py", w["plan"], "--exact-action", "delete", "--apply",
                "--confirm", "deadbeef")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("REFUSED", r.stdout)
        self.assertTrue(os.path.isfile(loser))

    def test_exact_deleted_sidecar_deleted_journal_and_undo_reports(self):
        w = make_world(self.tmp)
        g = w["groups"][0]
        keeper, loser = g["members"][0], g["members"][1]
        kside = add_sidecar(keeper, keeper["path"] + ".xmp", b"<xmp>same</xmp>")
        lside = add_sidecar(loser, loser["path"] + ".xmp", b"<xmp>same</xmp>")
        refresh_plan(w)
        r = run("apply.py", w["plan"], "--exact-action", "delete")
        tok = token_of(r.stdout)
        self.assertTrue(tok, r.stdout)
        r = run("apply.py", w["plan"], "--exact-action", "delete", "--apply", "--confirm", tok)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertFalse(os.path.exists(loser["path"]))
        self.assertFalse(os.path.exists(lside))
        self.assertTrue(os.path.isfile(keeper["path"]))
        self.assertTrue(os.path.isfile(kside))
        self.assertIn("1 exact copies deleted", r.stdout)
        self.assertIn("related listed", r.stdout)
        recs = [json.loads(x) for x in open(os.path.join(w["out"], "journal.jsonl"))
                if x.strip()]
        dels = [x for x in recs if x.get("action") == "delete" and x.get("status") == "deleted"]
        self.assertEqual(len(dels), 1, recs)
        d = dels[0]
        self.assertEqual(d["sha256"], sha256(keeper["path"]))
        self.assertEqual(d["keeper"], keeper["path"])
        self.assertEqual(d["keeper_sha256"], w["manifest"][keeper["path"]]["sha256"])
        self.assertEqual(d["size"], os.path.getsize(keeper["path"]))
        self.assertIn(lside, [s["path"] for s in d.get("sidecars", [])])
        # undo reports the permanent deletion and carries on (exit 0)
        r = run("undo.py", os.path.join(w["out"], "journal.jsonl"))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("deleted at the user's request, cannot be restored", r.stdout)
        self.assertIn(loser["path"], r.stdout)
        self.assertFalse(os.path.exists(loser["path"]))

    def test_same_is_quarantined_never_deleted_and_related_untouched(self):
        w = make_world(self.tmp, exact=0, same=1, related=1)
        s_loser = w["groups"][0]["members"][1]["path"]
        rel_a = w["groups"][0]  # unused
        r = run("apply.py", w["plan"], "--exact-action", "delete", "--apply")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertTrue(os.path.isfile(
            os.path.join(w["root"], "_duplicados", os.path.basename(s_loser))))
        self.assertTrue(os.path.exists(os.path.join(w["root"], "r1_a.jpg")))
        self.assertTrue(os.path.exists(w["groups"][0]["members"][0]["path"]))
        r = run("apply.py", w["plan"], "--apply")  # idempotent
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_default_cli_without_explicit_action_quarantines_not_deletes(self):
        w = make_world(self.tmp)
        loser = w["groups"][0]["members"][1]["path"]
        r = run("apply.py", w["plan"], "--apply")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertTrue(os.path.isfile(
            os.path.join(w["root"], "_duplicados", os.path.basename(loser))))
        self.assertFalse(os.path.exists(loser))

    def test_changed_loser_refuses_whole_batch(self):
        w = make_world(self.tmp, exact=2)
        r = run("apply.py", w["plan"], "--exact-action", "delete")
        tok = token_of(r.stdout)
        l1 = w["groups"][0]["members"][1]["path"]
        l2 = w["groups"][1]["members"][1]["path"]
        st = os.stat(l1)
        data = bytearray(open(l1, "rb").read())
        data[0] ^= 0xFF
        write(l1, bytes(data))
        os.utime(l1, ns=(st.st_atime_ns, st.st_mtime_ns))
        r = run("apply.py", w["plan"], "--exact-action", "delete", "--apply", "--confirm", tok)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("REFUSED", r.stdout)
        self.assertTrue(os.path.isfile(l1) and os.path.isfile(l2))

    def test_changed_or_missing_keeper_refuses(self):
        for mode in ("changed", "missing"):
            with self.subTest(mode=mode):
                sub = os.path.join(self.tmp, mode)
                os.makedirs(sub)
                w = make_world(sub)
                keeper = w["groups"][0]["keeper"]
                loser = w["groups"][0]["members"][1]["path"]
                r = run("apply.py", w["plan"], "--exact-action", "delete")
                tok = token_of(r.stdout)
                if mode == "missing":
                    os.unlink(keeper)
                else:
                    write(keeper, b"changed-keeper")
                r = run("apply.py", w["plan"], "--exact-action", "delete",
                        "--apply", "--confirm", tok)
                self.assertNotEqual(r.returncode, 0)
                self.assertIn("REFUSED", r.stdout)
                self.assertTrue(os.path.isfile(loser))

    def test_alias_hard_link_is_never_deleted(self):
        w = make_world(self.tmp)
        loser = w["groups"][0]["members"][1]["path"]
        other = os.path.join(w["root"], "other_name.jpg")
        os.link(loser, other)  # nlink > 1: deleting this name frees nothing
        r = run("apply.py", w["plan"], "--exact-action", "delete")
        self.assertNotEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("alias", (r.stdout + r.stderr).lower())
        self.assertTrue(os.path.isfile(loser))
        self.assertTrue(os.path.isfile(other))

    def test_loser_sidecar_with_extra_info_quarantines_instead(self):
        w = make_world(self.tmp)
        g = w["groups"][0]
        keeper, loser = g["members"][0], g["members"][1]
        add_sidecar(keeper, keeper["path"] + ".xmp", b"<xmp>keeper</xmp>")
        lside = add_sidecar(loser, loser["path"] + ".xmp", b"<xmp>extra-tags</xmp>")
        refresh_plan(w)
        r = run("apply.py", w["plan"], "--exact-action", "delete")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertNotIn("PERMANENT DELETION", r.stdout)
        r = run("apply.py", w["plan"], "--exact-action", "delete", "--apply")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertTrue(os.path.isfile(
            os.path.join(w["root"], "_duplicados", os.path.basename(loser["path"]))))
        self.assertTrue(os.path.isfile(
            os.path.join(w["root"], "_duplicados", os.path.basename(lside))))
        self.assertFalse(os.path.exists(loser["path"]))

    def test_live_pair_deleted_only_when_keeper_pair_is_exact(self):
        for matching in (True, False):
            with self.subTest(matching=matching):
                sub = os.path.join(self.tmp, "live_%s" % matching)
                os.makedirs(sub)
                w = make_world(sub)
                g = w["groups"][0]
                keeper, loser = g["members"][0], g["members"][1]
                add_live(keeper, keeper["path"] + ".mov", b"live-bytes")
                add_live(loser, loser["path"] + ".mov",
                         b"live-bytes" if matching else b"other-live")
                refresh_plan(w)
                if matching:
                    r = run("apply.py", w["plan"], "--exact-action", "delete")
                    tok = token_of(r.stdout)
                    self.assertTrue(tok, r.stdout)
                    r = run("apply.py", w["plan"], "--exact-action", "delete",
                            "--apply", "--confirm", tok)
                    self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
                    self.assertFalse(os.path.exists(loser["path"] + ".mov"))
                    self.assertTrue(os.path.isfile(keeper["path"] + ".mov"))
                else:
                    r = run("apply.py", w["plan"], "--exact-action", "delete", "--apply")
                    self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
                    self.assertTrue(os.path.isfile(
                        os.path.join(w["root"], "_duplicados",
                                     os.path.basename(loser["path"] + ".mov"))))
                    self.assertFalse(os.path.exists(loser["path"] + ".mov"))

    def test_undo_after_delete_continues_restoring_quarantined_same(self):
        w = make_world(self.tmp, exact=1, same=1)
        exact_loser = w["groups"][0]["members"][1]["path"]
        same_loser = w["groups"][1]["members"][1]["path"]
        r = run("apply.py", w["plan"], "--exact-action", "delete")
        tok = token_of(r.stdout)
        r = run("apply.py", w["plan"], "--exact-action", "delete", "--apply", "--confirm", tok)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertFalse(os.path.exists(exact_loser))
        self.assertFalse(os.path.exists(same_loser))
        self.assertTrue(os.path.isfile(
            os.path.join(w["root"], "_duplicados", os.path.basename(same_loser))))
        r = run("undo.py", os.path.join(w["out"], "journal.jsonl"))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertTrue(os.path.isfile(same_loser))
        self.assertFalse(os.path.exists(exact_loser))
        self.assertIn("deleted at the user's request, cannot be restored", r.stdout)
        self.assertIn("restored: 1 unit(s)", r.stdout)

    def test_keeper_in_reference_folder_is_named_in_list_and_deleted(self):
        w = make_world(self.tmp, keeper_in_ref=True)
        keeper = w["groups"][0]["keeper"]
        loser = w["groups"][0]["members"][1]["path"]
        r = run("apply.py", w["plan"], "--exact-action", "delete")
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        self.assertIn(keeper, r.stdout)
        self.assertIn("reference folder", r.stdout.lower())
        tok = token_of(r.stdout)
        r = run("apply.py", w["plan"], "--exact-action", "delete", "--apply", "--confirm", tok)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertFalse(os.path.exists(loser))
        self.assertTrue(os.path.isfile(keeper))


class SocialDeleteTests(unittest.TestCase):
    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp(prefix="social_del_"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.root = os.path.join(self.tmp, "lib")
        os.makedirs(self.root)

    def make_plan(self, rows):
        files = []
        for name, tier, platform, extra in rows:
            p = os.path.join(self.root, name)
            data = b"video-" + name.encode() + b"-" + b"0" * 128
            write(p, data)
            st = os.stat(p)
            entry = {"path": p, "size": st.st_size, "mtime_ns": st.st_mtime_ns,
                     "sha256": sha256(p), "tier": tier, "platform": platform,
                     "action": "quarantine" if tier == "confirmed" else "review",
                     "reason": "r", "evidence": "e", "sidecars": [], "score": 0.9}
            side = os.path.join(self.root, name + ".json")
            if extra == "sidecar":
                write(side, b"{\"title\":\"x\"}")
                sts = os.stat(side)
                entry["sidecars"].append({"path": side, "size": sts.st_size,
                                          "mtime_ns": sts.st_mtime_ns, "sha256": sha256(side)})
            files.append(entry)
        out = os.path.join(self.tmp, "plan")
        os.makedirs(out, exist_ok=True)
        pp = os.path.join(out, "social_plan.json")
        with open(pp, "w", encoding="utf-8") as fh:
            json.dump({"version": 1, "roots": [self.root], "files": files}, fh)
        return pp, files, out

    def test_delete_dry_run_list_size_permanent_token_and_apply_journal_undo(self):
        pp, files, out = self.make_plan([("clip.mp4", "confirmed", "tiktok", "sidecar")])
        f = files[0]
        r = run("social_apply.py", pp, "--action", "delete")
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        out_s = r.stdout
        self.assertIn("PERMANENT DELETION", out_s)
        self.assertIn("cannot be undone", out_s.lower())
        self.assertIn(f["path"], out_s)
        self.assertIn("1 video(s)", out_s)
        self.assertTrue(token_of(out_s))
        self.assertTrue(os.path.isfile(f["path"]))
        # no token / --yes alone: still a dry run, nothing deleted
        r = run("social_apply.py", pp, "--action", "delete", "--apply")
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        self.assertTrue(os.path.isfile(f["path"]))
        r = run("social_apply.py", pp, "--action", "delete", "--apply", "--yes")
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        self.assertTrue(os.path.isfile(f["path"]))
        r = run("social_apply.py", pp, "--action", "delete", "--apply", "--confirm", "deadbeef")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertTrue(os.path.isfile(f["path"]))
        tok = token_of(out_s)
        r = run("social_apply.py", pp, "--action", "delete", "--apply", "--confirm", tok)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertFalse(os.path.exists(f["path"]))
        self.assertFalse(os.path.exists(f["path"] + ".json"))
        recs = [json.loads(x) for x in open(os.path.join(out, "journal.jsonl")) if x.strip()]
        dels = [x for x in recs if x.get("action") == "delete" and x.get("status") == "deleted"]
        self.assertEqual(len(dels), 1, recs)
        d = dels[0]
        self.assertEqual(d["sha256"], f["sha256"])
        self.assertEqual(d["size"], f["size"])
        self.assertEqual(d.get("network"), "tiktok")
        self.assertIn("score", d)
        self.assertEqual(len(d.get("sidecars", [])), 1)
        # undo reports the permanent deletion and exits 0
        r = run("social_undo.py", os.path.join(out, "journal.jsonl"))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("deleted at the user's request, cannot be restored", r.stdout)
        self.assertIn(f["path"], r.stdout)
        self.assertFalse(os.path.exists(f["path"]))

    def test_likely_and_unsupported_never_deleted(self):
        pp, files, out = self.make_plan([
            ("good.mp4", "confirmed", "tiktok", ""),
            ("kwai.mp4", "confirmed", "kwai", ""),
            ("likely.mp4", "likely", "tiktok", ""),
            ("othernet.mp4", "confirmed", "instagram_reels", ""),
        ])
        r = run("social_apply.py", pp, "--action", "delete")
        tok = token_of(r.stdout)
        self.assertTrue(tok, r.stdout)
        self.assertNotIn(files[2]["path"], r.stdout)
        self.assertNotIn(files[3]["path"], r.stdout)
        r = run("social_apply.py", pp, "--action", "delete", "--apply", "--confirm", tok)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertFalse(os.path.exists(files[0]["path"]))
        self.assertFalse(os.path.exists(files[1]["path"]))
        self.assertTrue(os.path.isfile(files[2]["path"]))
        self.assertTrue(os.path.isfile(files[3]["path"]))

    def test_changed_file_after_dry_run_refuses_whole_batch(self):
        pp, files, out = self.make_plan([
            ("one.mp4", "confirmed", "tiktok", ""),
            ("two.mp4", "confirmed", "tiktok", ""),
        ])
        r = run("social_apply.py", pp, "--action", "delete")
        tok = token_of(r.stdout)
        p = files[0]["path"]
        st = os.stat(p)
        data = bytearray(open(p, "rb").read())
        data[0] ^= 0xFF
        write(p, bytes(data))
        os.utime(p, ns=(st.st_atime_ns, st.st_mtime_ns))
        r = run("social_apply.py", pp, "--action", "delete", "--apply", "--confirm", tok)
        self.assertEqual(r.returncode, 3, r.stdout + r.stderr)
        self.assertIn("REFUSED", r.stdout)
        self.assertTrue(os.path.isfile(files[0]["path"]))
        self.assertTrue(os.path.isfile(files[1]["path"]))

    def test_default_without_action_skips_and_quarantine_action_still_works(self):
        pp, files, out = self.make_plan([("clip.mp4", "confirmed", "tiktok", "sidecar")])
        f = files[0]
        r = run("social_apply.py", pp, "--apply", "--allow-unreviewed")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertTrue(os.path.isfile(f["path"]))
        self.assertTrue(os.path.isfile(f["path"] + ".json"))
        r = run("social_apply.py", pp, "--action", "skip", "--apply")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertTrue(os.path.isfile(f["path"]))
        q = os.path.join(self.tmp, "q")
        r = run("social_apply.py", pp, "--action", "quarantine", "--apply",
                "--allow-unreviewed", "--quarantine", q)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertFalse(os.path.exists(f["path"]))
        self.assertTrue(os.path.isfile(os.path.join(q, "clip.mp4")))
        self.assertTrue(os.path.isfile(os.path.join(q, "clip.mp4.json")))
        r = run("social_undo.py", os.path.join(out, "journal.jsonl"))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertTrue(os.path.isfile(f["path"]))


if __name__ == "__main__":
    unittest.main()
