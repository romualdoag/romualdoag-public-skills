#!/usr/bin/env python3
"""DECLUTTER-EVAL (#636): local calibration harness tests (synthetic only).

Fail-before: before #636 the plugin has no declutter_eval.py, no phash split,
no Wilson intervals, no --eval-inventory and therefore no way to measure
false-flag rate on keepers or reproducibility from a seed.

Run: python3 -I plugins/media-declutter/tests/test_eval_636.py
No network, no real user media; HOME/XDG are redirected to a temp dir (P7).
"""
import csv
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
PLUGIN = os.path.dirname(HERE)
SCRIPTS = os.path.join(PLUGIN, "skills", "media-declutter", "scripts")
SCANNER = os.path.join(SCRIPTS, "declutter_scan.py")
EVAL = os.path.join(SCRIPTS, "declutter_eval.py")
sys.path.insert(0, SCRIPTS)
import declutter_eval as ev  # noqa: E402
import declutter_phash as ph  # noqa: E402
import medialib as ml  # noqa: E402
import review_ui as ru  # noqa: E402

FF = ["ffmpeg", "-nostdin", "-hide_banner", "-v", "error", "-y"]
FAILED = []
PASSED = 0


def check(name, cond, detail=""):
    global PASSED
    if cond:
        PASSED += 1
        print("ok   %s" % name)
    else:
        FAILED.append(name)
        print("FAIL %s %s" % (name, detail))


def sh(cmd, env=None, timeout=180):
    return subprocess.run(cmd, capture_output=True, text=True, env=env,
                          timeout=timeout)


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


def old(path, minutes=90):
    t = time.time() - minutes * 60
    os.utime(path, (t, t))


def img(path, color="red"):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    r = sh(FF + ["-f", "lavfi", "-i", "color=%s:size=64x48" % color,
                 "-frames:v", "1", path])
    assert r.returncode == 0, r.stderr
    old(path)


def vid(path, dur=1):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    r = sh(FF + ["-f", "lavfi", "-i",
                 "testsrc2=size=64x48:rate=5:duration=%d" % dur,
                 "-c:v", "libx264", "-pix_fmt", "yuv420p", path])
    assert r.returncode == 0, r.stderr
    old(path)


def exif(path, *args):
    r = sh(["exiftool", "-overwrite_original", "-q", "-q"] + list(args) + [path])
    assert r.returncode == 0, r.stderr
    old(path)


def make_library(work):
    lib = os.path.join(work, "lib")
    wa = os.path.join(lib, "wa_keep.jpg")
    img(wa, "gray")
    exif(wa, "-Make=Canon", "-Software=WhatsApp")
    plain = os.path.join(lib, "plain_keep.jpg")
    img(plain, "blue")
    shot = os.path.join(lib, "shot.png")
    img(shot, "green")
    exif(shot, "-UserComment=Screenshot")
    comp = os.path.join(lib, "comprovante_123.png")
    img(comp, "cyan")
    exif(comp, "-UserComment=Screenshot")
    photo = os.path.join(lib, "photo.jpg")
    img(photo, "yellow")
    exif(photo, "-Make=Canon", "-ExposureTime=1/125", "-FNumber=2.8")
    live_img = os.path.join(lib, "IMG_LIVE.JPG")
    img(live_img, "red")
    vid(os.path.join(lib, "IMG_LIVE.MOV"), 1)
    return lib, {"wa": wa, "plain": plain, "shot": shot, "comp": comp,
                 "photo": photo, "live": live_img}


def run_scan(lib, out, work, extra=(), env=None):
    cmd = [sys.executable, "-I", SCANNER, lib, "--out", out, "--cache", "",
           "--min-age", "0"] + list(extra)
    return sh(cmd, env=env or env_for(work))


def csv_rows(path):
    with open(path, newline="", encoding="utf-8") as fh:
        return list(csv.DictReader(fh))


def test_inventory_and_sampling(work):
    lib, paths = make_library(work)
    env = env_for(work)
    out_plain = os.path.join(work, "out_plain")
    r0 = run_scan(lib, out_plain, work, env=env)
    check("636 scan without inventory exits 0", r0.returncode == 0, r0.stderr[-400:])
    inv_plain = os.path.join(out_plain, "inventory.csv")
    check("636 default scan writes no inventory file (option off changes nothing)",
          not os.path.exists(inv_plain))
    plan_plain = json.load(open(os.path.join(out_plain, "plan.json"),
                                encoding="utf-8"))
    check("636 default plan still lists only candidates (no keep rows)",
          all(row["class"] != "keep" for row in plan_plain["rows"]),
          str([row["class"] for row in plan_plain["rows"]]))

    inv = os.path.join(work, "private_inventory.csv")
    out = os.path.join(work, "out_with_inv")
    r = run_scan(lib, out, work, extra=["--eval-inventory", inv], env=env)
    check("636 scan with --eval-inventory exits 0", r.returncode == 0, r.stderr[-500:])
    check("636 inventory CSV written outside the library", os.path.isfile(inv))
    rows = csv_rows(inv)
    by_base = {os.path.basename(row["path"]): row for row in rows}
    check("636 inventory header includes keep/eval columns",
          list(rows[0].keys()) == ["path", "class", "subclass", "reasons",
                                   "origin", "capture_date", "size_bytes", "kind"],
          str(list(rows[0].keys())))
    wa = by_base.get("wa_keep.jpg")
    check("636 inventory keeps vetoed messenger keeper with class keep + origin",
          wa is not None and wa["class"] == "keep"
          and wa["origin"] == "whatsapp" and "veto_camera" in wa["reasons"],
          str(wa))
    check("636 inventory includes plain keep (no signal)",
          by_base.get("plain_keep.jpg", {}).get("class") == "keep",
          str(by_base.get("plain_keep.jpg")))
    check("636 inventory includes junk-candidate screenshot row",
          by_base.get("shot.png", {}).get("class") == "junk-candidate"
          and by_base.get("shot.png", {}).get("subclass") == "screenshot",
          str(by_base.get("shot.png")))
    check("636 inventory includes useful review row",
          by_base.get("comprovante_123.png", {}).get("class") == "review",
          str(by_base.get("comprovante_123.png")))
    check("636 inventory never lists Live Photo units",
          not any("IMG_LIVE" in row["path"] for row in rows),
          str([row["path"] for row in rows]))
    plan_inv = json.load(open(os.path.join(out, "plan.json"), encoding="utf-8"))
    check("636 --eval-inventory does not change counts or candidate rows",
          plan_inv["counts"] == plan_plain["counts"]
          and len(plan_inv["rows"]) == len(plan_plain["rows"])
          and plan_inv["counts"]["keep"] >= 3,
          str(plan_inv["counts"]))
    check("636 plan/review/report/summary still contain no keep names",
          all("wa_keep" not in open(os.path.join(out, n), encoding="utf-8").read()
              for n in ("plan.json", "review.csv", "report.html", "summary.txt")))

    # --eval-inventory must stay outside the scanned root (read-only contract).
    inside = os.path.join(lib, "inv_inside.csv")
    r_in = run_scan(lib, os.path.join(work, "out_inside"), work,
                    extra=["--eval-inventory", inside], env=env)
    check("636 --eval-inventory inside scanned root refused (exit 1)",
          r_in.returncode == 1 and "REFUSED" in r_in.stderr
          and not os.path.exists(inside), "%s %s" % (r_in.returncode, r_in.stderr[-300:]))
    photos_inv = os.path.join(work, "Fake.photoslibrary", "inv.csv")
    r_ph = run_scan(lib, os.path.join(work, "out_ph"), work,
                    extra=["--eval-inventory", photos_inv], env=env)
    check("636 --eval-inventory inside *.photoslibrary refused",
          r_ph.returncode == 1 and not os.path.exists(photos_inv),
          str(r_ph.returncode))
    # Inventory named like a scan output must never clobber the plan.
    out_keep = os.path.join(work, "out_clobber")
    r_pre = run_scan(lib, out_keep, work, env=env)
    plan_before = open(os.path.join(out_keep, "plan.json"), "rb").read()
    r_clob = run_scan(lib, out_keep, work,
                      extra=["--eval-inventory", os.path.join(out_keep, "plan.json")],
                      env=env)
    check("636 --eval-inventory named plan.json refused; plan.json intact",
          r_pre.returncode == 0 and r_clob.returncode == 1
          and "REFUSED" in r_clob.stderr
          and open(os.path.join(out_keep, "plan.json"), "rb").read() == plan_before,
          "%s %s" % (r_clob.returncode, r_clob.stderr[-300:]))

    # Sampling: deterministic, header protocol, uniform vs targeted never mixed.
    tpl = os.path.join(work, "sample_uniform.csv")
    s1 = sh([sys.executable, "-I", EVAL, "--inventory", inv,
             "--sample-uniform", "2", "--sample-out", tpl, "--seed", "7"], env=env)
    check("636 uniform sampler exits 0", s1.returncode == 0, s1.stderr[-400:])
    first = open(tpl, "rb").read()
    s2 = sh([sys.executable, "-I", EVAL, "--inventory", inv,
             "--sample-uniform", "2", "--sample-out", tpl, "--seed", "7",
             "--force"], env=env)
    check("636 uniform sampler reproducible from seed (byte-identical, --force)",
          s2.returncode == 0 and open(tpl, "rb").read() == first)
    s_no_force = sh([sys.executable, "-I", EVAL, "--inventory", inv,
                     "--sample-uniform", "2", "--sample-out", tpl, "--seed", "7"],
                    env=env)
    check("636 sampler refuses to overwrite an existing labels file by default",
          s_no_force.returncode == 1 and "already exists" in s_no_force.stderr
          and open(tpl, "rb").read() == first,
          s_no_force.stderr[-300:])
    keep_me = os.path.join(work, "owner_labels.csv")
    with open(keep_me, "w", newline="", encoding="utf-8") as fh:
        fh.write("path,label,class,subclass,reasons\n/x.jpg,junk,review,,x\n")
    before_keep = open(keep_me, "rb").read()
    s_clobber = sh([sys.executable, "-I", EVAL, "--inventory", inv,
                    "--sample-uniform", "1", "--sample-out", keep_me], env=env)
    check("636 sampler never overwrites owner labels (exit 1, bytes intact)",
          s_clobber.returncode == 1 and open(keep_me, "rb").read() == before_keep,
          s_clobber.stderr[-300:])
    s_dir = sh([sys.executable, "-I", EVAL, "--inventory", inv,
                "--sample-uniform", "1", "--sample-out", work], env=env)
    check("636 sampler path is a directory exits cleanly (1, no traceback)",
          s_dir.returncode == 1 and "Traceback" not in s_dir.stderr,
          s_dir.stderr[-300:])
    # Existing inventory is refused unless --force-inventory is given.
    inv_before = open(inv, "rb").read()
    r_inv_again = run_scan(lib, out, work, extra=["--eval-inventory", inv], env=env)
    check("636 existing --eval-inventory file refused without --force-inventory",
          r_inv_again.returncode == 1 and "already exists" in r_inv_again.stderr
          and open(inv, "rb").read() == inv_before,
          r_inv_again.stderr[-300:])
    r_inv_force = run_scan(lib, out, work,
                           extra=["--eval-inventory", inv, "--force-inventory"],
                           env=env)
    check("636 --force-inventory allows explicit overwrite",
          r_inv_force.returncode == 0 and os.path.isfile(inv),
          r_inv_force.stderr[-300:])
    with open(tpl, newline="", encoding="utf-8") as fh:
        reader = csv.reader(fh)
        header = next(reader)
        data = list(reader)
    check("636 sample template uses review_ui declutter header and blank labels",
          header == ["path", "label", "class", "subclass", "reasons"]
          and len(data) == 2 and all(row[1] == "" for row in data),
          str((header, data)))
    prof, items = ru.load_review(tpl)
    check("636 review_ui detects declutter profile on the sample template",
          prof == "declutter" and len(items) == 2, "%s %s" % (prof, len(items)))
    group = ru.group_of("declutter", items[0])
    check("636 review_ui labels keep/junk and group is class|origin|date",
          ru.PROFILE_LABELS["declutter"].LABELS == ("keep", "junk")
          and group.split("|", 1)[0] in ("keep", "review", "junk-candidate"),
          group)

    both = sh([sys.executable, "-I", EVAL, "--inventory", inv,
               "--sample-uniform", "1", "--sample-targeted", "1", "--stratum",
               "class=keep", "--sample-out", tpl], env=env)
    check("636 uniform + targeted in one run is a usage error (exit 2)",
          both.returncode == 2, str(both.returncode))
    strat_uniform = sh([sys.executable, "-I", EVAL, "--inventory", inv,
                        "--sample-uniform", "1", "--stratum", "class=keep",
                        "--sample-out", tpl], env=env)
    check("636 --stratum with uniform is refused (never mixed, exit 2)",
          strat_uniform.returncode == 2, str(strat_uniform.returncode))
    no_stratum = sh([sys.executable, "-I", EVAL, "--inventory", inv,
                     "--sample-targeted", "1", "--sample-out", tpl], env=env)
    check("636 targeted sampling without --stratum is exit 2",
          no_stratum.returncode == 2, str(no_stratum.returncode))
    tgt = os.path.join(work, "targeted.csv")
    st = sh([sys.executable, "-I", EVAL, "--inventory", inv,
             "--sample-targeted", "1", "--stratum", "origin=whatsapp",
             "--stratum", "class=keep", "--sample-out", tgt, "--seed", "3"], env=env)
    check("636 targeted sampler exits 0", st.returncode == 0, st.stderr[-400:])
    trows = csv_rows(tgt)
    inv_by_path = {r["path"]: r for r in rows}
    check("636 targeted sampler draws from named strata only",
          any(r["path"].endswith("wa_keep.jpg") for r in trows)
          and all(inv_by_path[r["path"]]["class"] == "keep"
                  or inv_by_path[r["path"]]["origin"] == "whatsapp" for r in trows)
          and len(trows) == len({r["path"] for r in trows}),
          str([(os.path.basename(r["path"]), inv_by_path[r["path"]]["origin"])
               for r in trows]))
    too_many = sh([sys.executable, "-I", EVAL, "--inventory", inv,
                   "--sample-targeted", "9", "--stratum", "origin=whatsapp",
                   "--sample-out", tgt], env=env)
    check("636 sampling more than a stratum holds exits 1",
          too_many.returncode == 1, str(too_many.returncode))


def test_metrics_wilson_and_split():
    check("636 wilson n=0 is None", ev.wilson_interval(0, 0) is None)
    lo, hi = ev.wilson_interval(0, 300)
    check("636 Wilson upper 0/300 is just above 1% (two-sided 95%)",
          lo == 0.0 and 0.01 < hi < 0.013, str((lo, hi)))
    check("636 keepers needed for <1% one-sided 95% is 299 (~300)",
          ev.keepers_needed_for_bound(0.01, 0.95) == 299
          and 1.0 - 0.05 ** (1.0 / 299) < 0.01,
          str(ev.keepers_needed_for_bound(0.01, 0.95)))
    lo2, hi2 = ev.wilson_interval(5, 10)
    check("636 Wilson 5/10 brackets 0.5", lo2 < 0.5 < hi2, str((lo2, hi2)))
    items = [
        {"path": "a", "pred_class": "review", "pred_subclass": "screenshot",
         "origin": "whatsapp", "label": "keep", "subclass": "", "reasons": ""},
        {"path": "b", "pred_class": "keep", "pred_subclass": "",
         "origin": "whatsapp", "label": "keep", "subclass": "", "reasons": ""},
        {"path": "c", "pred_class": "junk-candidate", "pred_subclass": "screenshot",
         "origin": "unknown", "label": "keep", "subclass": "", "reasons": ""},
        {"path": "d", "pred_class": "keep", "pred_subclass": "",
         "origin": "unknown", "label": "keep", "subclass": "", "reasons": ""},
        {"path": "e", "pred_class": "junk-candidate", "pred_subclass": "screenshot",
         "origin": "unknown", "label": "junk", "subclass": "screenshot", "reasons": ""},
        {"path": "f", "pred_class": "keep", "pred_subclass": "",
         "origin": "unknown", "label": "junk", "subclass": "screenshot", "reasons": ""},
        {"path": "g", "pred_class": "review", "pred_subclass": "screenshot",
         "origin": "unknown", "label": "junk", "subclass": "screenshot", "reasons": ""},
        {"path": "h", "pred_class": "review", "pred_subclass": "screenshot",
         "origin": "unknown", "label": "junk", "subclass": "ad", "reasons": ""},
    ]
    m = ev.compute_metrics(items)
    check("636 confusion counts on synthetic labels",
          m["confusion"] == {"tp": 3, "fp": 2, "fn": 1, "tn": 2},
          str(m["confusion"]))
    check("636 primary false-flag rate on messenger keepers = 1/2",
          m["false_flag_rate_messenger_keepers"]["count"] == 1
          and m["false_flag_rate_messenger_keepers"]["n"] == 2
          and m["false_flag_rate_messenger_keepers"]["rate"] == 0.5,
          str(m["false_flag_rate_messenger_keepers"]))
    check("636 false-flag rate on all keepers = 2/4",
          m["false_flag_rate_all_keepers"]["count"] == 2
          and m["false_flag_rate_all_keepers"]["n"] == 4
          and m["false_flag_rate_all_keepers"]["rate"] == 0.5,
          str(m["false_flag_rate_all_keepers"]))
    check("636 junk recall = 3/4 and precision = 3/5",
          m["junk_recall"]["rate"] == 0.75 and m["junk_precision"]["rate"] == 0.6,
          str((m["junk_recall"], m["junk_precision"])))
    check("636 recall by junk subclass (screenshot 2/3, ad 1/1)",
          m["recall_by_subclass"]["screenshot"]["count"] == 2
          and m["recall_by_subclass"]["screenshot"]["n"] == 3
          and m["recall_by_subclass"]["ad"]["rate"] == 1.0,
          str(m["recall_by_subclass"]))
    check("636 subclass recall carries an explicit caveat note",
          "optimistic" in m["recall_by_subclass_note"])
    check("636 per-class precision/recall present with Wilson intervals",
          set(m["per_class"]) == {"keep", "review", "junk-candidate"}
          and all("wilson95" in m["per_class"][c]["precision"] for c in m["per_class"]))
    kc = m["per_class"]["keep"]
    check("636 keep precision is owner keep among predicted keep (not inverted)",
          kc["n_predicted"] == 3 and kc["precision"]["count"] == 2
          and kc["precision"]["rate"] == round(2 / 3, 6)
          and kc["recall"]["rate"] == 0.5
          and kc["owner_junk_rate"]["rate"] == round(1 / 3, 6),
          str(kc))

    # Near-duplicate grouping and train/test split, deterministic from seed.
    import hashlib as _hashlib

    def hf(path):
        if path in ("e", "f"):
            return {"hash": "ffffffffffffffff", "luma": 100.0}
        digest = _hashlib.sha1(path.encode("utf-8")).hexdigest()[:16]
        return {"hash": digest, "luma": 100.0}

    sp1, info1 = ev.near_duplicate_split(items, seed=7, test_fraction=0.5, hash_fn=hf)
    sp2, info2 = ev.near_duplicate_split(items, seed=7, test_fraction=0.5, hash_fn=hf)
    check("636 split reproducible from seed", sp1 == sp2 and info1 == info2)
    check("636 near-duplicate group never crosses train/test",
          sp1["e"] == sp1["f"] and info1["group_integrity"] is True,
          str((sp1, info1)))
    check("636 split has both train and test rows", info1["rows_train"] > 0
          and info1["rows_test"] > 0, str(info1))
    # When hashing fails, all unhashable items stay in ONE group (fail-closed)
    # so identical unreadable items can never be split against each other.
    def hf_raise(_path):
        raise RuntimeError("ffmpeg unavailable")
    groups_fb, info_fb = ph.group_paths([it["path"] for it in items], hash_fn=hf_raise)
    check("636 unhashable items are grouped together (fail-closed split)",
          len(set(groups_fb.values())) == 1
          and info_fb["fallback"] == len(items),
          str((groups_fb, info_fb)))
    bad_splits = dict(sp1)
    bad_splits["e"] = "test" if sp1["e"] == "train" else "train"
    check("636 verify_group_integrity returns False on an injected leak",
          ev.verify_group_integrity(bad_splits, ph.group_paths(
              [it["path"] for it in items], hash_fn=hf)[0], items) is False)
    one_hash = lambda _p: {"hash": "0000000000000000", "luma": 100.0}
    _, info_one = ev.near_duplicate_split(items, seed=7, test_fraction=0.5,
                                          hash_fn=one_hash)
    check("636 single near-duplicate group warns and leaves no held-out rows",
          info_one["test_split_empty"] is True
          and info_one["rows_test"] == 0
          and "no held-out test rows" in (info_one["split_warning"] or ""),
          str(info_one))
    sp_fb, info_split_fb = ev.near_duplicate_split(
        items, seed=7, test_fraction=0.5, hash_fn=hf_raise)
    check("636 all-unhashable split keeps group integrity and one side",
          info_split_fb["group_integrity"] is True
          and len(set(sp_fb.values())) == 1
          and info_split_fb["items_unhashed_grouped_together"] == len(items),
          str(info_split_fb))
    check("636 phash placeholder/missing file returns error (never read)",
          _raises(lambda: ph.dhash_file(os.path.join("/nonexistent", "x.jpg"))))


def _raises(fn):
    try:
        fn()
    except Exception:  # noqa: BLE001
        return True
    return False


def test_cli_eval_privacy_and_repro(work):
    lib, paths = make_library(work)
    env = env_for(work)
    inv = os.path.join(work, "inv2.csv")
    out = os.path.join(work, "out2")
    r = run_scan(lib, out, work, extra=["--eval-inventory", inv], env=env)
    assert r.returncode == 0, r.stderr
    rows = csv_rows(inv)
    by_base = {os.path.basename(row["path"]): row for row in rows}
    labels = os.path.join(work, "labels.csv")
    with open(labels, "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["path", "label", "class", "subclass", "reasons"])
        for base in ("wa_keep.jpg", "plain_keep.jpg", "photo.jpg"):
            row = by_base[base]
            w.writerow([row["path"], "keep", row["class"], row["subclass"],
                        row["reasons"]])
        row = by_base["comprovante_123.png"]
        w.writerow([row["path"], "keep", row["class"], row["subclass"], row["reasons"]])
        row = by_base["shot.png"]
        w.writerow([row["path"], "junk", row["class"], row["subclass"], row["reasons"]])
    before = open(labels, "rb").read()
    summary = os.path.join(work, "summary.txt")
    report = os.path.join(work, "report.json")
    e1 = sh([sys.executable, "-I", EVAL, "--inventory", inv, "--labels", labels,
             "--seed", "7", "--summary", summary, "--out", report, "--json"], env=env)
    check("636 eval CLI exits 0", e1.returncode == 0, e1.stderr[-500:])
    if e1.returncode != 0:
        return
    rep = json.loads(e1.stdout)
    check("636 summary/report labels local (labels.csv unchanged)",
          open(labels, "rb").read() == before)
    m = rep["metrics"]["all"]
    check("636 CLI metrics: messenger keepers 0/1, all keepers 1/4, junk recall 1/1",
          m["false_flag_rate_messenger_keepers"]["count"] == 0
          and m["false_flag_rate_messenger_keepers"]["n"] == 1
          and m["false_flag_rate_all_keepers"]["count"] == 1
          and m["false_flag_rate_all_keepers"]["n"] == 4
          and m["junk_recall"]["rate"] == 1.0,
          str((m["false_flag_rate_messenger_keepers"],
               m["false_flag_rate_all_keepers"], m["junk_recall"])))
    check("636 CLI confusion tp=1 fp=1 fn=0 tn=3",
          m["confusion"] == {"tp": 1, "fp": 1, "fn": 0, "tn": 3},
          str(m["confusion"]))
    check("636 CLI report has group integrity and train/test split",
          rep["metrics"]["split"]["group_integrity"] is True
          and rep["metrics"]["split"]["rows_train"] >= 1
          and rep["metrics"]["split"]["rows_test"] >= 1,
          str(rep["metrics"]["split"]))
    summ = open(summary, encoding="utf-8").read()
    check("636 shareable summary carries counts and Wilson intervals",
          "false-flag rate, messenger keepers: 0/1" in summ
          and "Wilson95" in summ and "299" in summ, summ[:400])
    leaked = [n for n in ("wa_keep", "plain_keep", "comprovante", "shot.png",
                          work) if n in summ or n in e1.stdout
              or n in open(report, encoding="utf-8").read()]
    check("636 summary/JSON/report contain no paths or names (P12)",
          not leaked, str(leaked))
    e2 = sh([sys.executable, "-I", EVAL, "--inventory", inv, "--labels", labels,
             "--seed", "7", "--summary", summary + ".2", "--out", report + ".2",
             "--json"], env=env)
    check("636 evaluation reproducible from seed (JSON + summary byte-identical)",
          e2.returncode == 0
          and open(report, "rb").read() == open(report + ".2", "rb").read()
          and open(summary, "rb").read() == open(summary + ".2", "rb").read())
    txt = sh([sys.executable, "-I", EVAL, "--inventory", inv, "--labels", labels,
              "--seed", "7", "--list-false-flags"], env=env)
    check("636 --list-false-flags is opt-in local path output",
          txt.returncode == 0 and "comprovante_123.png" in txt.stdout
          and "wa_keep.jpg" not in txt.stdout.split("false-flagged")[-1],
          txt.stdout[-500:])
    js = sh([sys.executable, "-I", EVAL, "--inventory", inv, "--labels", labels,
             "--seed", "7", "--list-false-flags", "--json"], env=env)
    check("636 JSON output never contains paths even with --list-false-flags",
          js.returncode == 0 and "comprovante_123" not in js.stdout
          and work not in js.stdout)
    missed_labels = os.path.join(work, "missed_labels.csv")
    with open(labels, newline="", encoding="utf-8") as fh:
        lrows = list(csv.DictReader(fh))
    for lr in lrows:
        if os.path.basename(lr["path"]) == "plain_keep.jpg":
            lr["label"] = "junk"
            lr["subclass"] = "screenshot"
    with open(missed_labels, "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=["path", "label", "class", "subclass", "reasons"])
        w.writeheader()
        w.writerows(lrows)
    mtxt = sh([sys.executable, "-I", EVAL, "--inventory", inv, "--labels",
               missed_labels, "--seed", "7", "--list-missed"], env=env)
    mjson = sh([sys.executable, "-I", EVAL, "--inventory", inv, "--labels",
                missed_labels, "--seed", "7", "--list-missed", "--json"], env=env)
    check("636 --list-missed prints local paths only in text mode",
          mtxt.returncode == 0 and "plain_keep.jpg" in mtxt.stdout
          and mjson.returncode == 0 and "plain_keep" not in mjson.stdout,
          (mtxt.stdout[-300:], mjson.stdout[-300:]))

    # Duplicate labels for one path are refused (no double counting/narrow CI).
    dup_labels = os.path.join(work, "dup_labels.csv")
    with open(dup_labels, "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["path", "label", "class", "subclass", "reasons"])
        row = by_base["shot.png"]
        w.writerow([row["path"], "junk", row["class"], row["subclass"], row["reasons"]])
        w.writerow([row["path"], "keep", row["class"], row["subclass"], row["reasons"]])
    r_dup = sh([sys.executable, "-I", EVAL, "--inventory", inv,
                "--labels", dup_labels, "--json"], env=env)
    check("636 duplicate labelled path refused (exit 1)",
          r_dup.returncode == 1 and "repeats a path" in r_dup.stderr,
          r_dup.stderr[-300:])
    # --plan has candidate rows only: calibration/sampling is refused with
    # guidance instead of producing degenerate 100%/100% metrics.
    eplan = sh([sys.executable, "-I", EVAL, "--plan", os.path.join(out, "plan.json"),
                "--labels", labels, "--json"], env=env)
    check("636 --plan evaluation refused (candidates only, exit 1)",
          eplan.returncode == 1 and "candidate rows only" in
          (eplan.stdout + eplan.stderr),
          (eplan.stdout + eplan.stderr)[-300:])
    splan = sh([sys.executable, "-I", EVAL, "--plan",
                os.path.join(out, "plan.json"), "--sample-uniform", "1",
                "--sample-out", os.path.join(work, "plan_sample.csv")], env=env)
    check("636 --plan uniform sampling refused (candidates only, exit 1)",
          splan.returncode == 1 and not os.path.exists(
              os.path.join(work, "plan_sample.csv")), splan.stderr[-300:])
    # Exit code 2 usage + 1 missing labels.
    r2 = sh([sys.executable, "-I", EVAL, "--bogus"], env=env)
    check("636 eval unknown flag exits 2", r2.returncode == 2)
    r1 = sh([sys.executable, "-I", EVAL, "--inventory", inv, "--labels",
             os.path.join(work, "missing.csv")], env=env)
    check("636 eval missing labels exits 1", r1.returncode == 1)
    src = open(EVAL, encoding="utf-8").read()
    bad = [tok for tok in ("urllib", "socket", "http.client", "requests", "ftplib")
           if any(ln.strip().startswith(("import " + tok, "from " + tok))
                  for ln in src.splitlines())]
    check("636 eval script imports no network module", not bad, str(bad))


def run_all():
    work = tempfile.mkdtemp(prefix="declutter-eval636-")
    try:
        test_inventory_and_sampling(work)
        test_metrics_wilson_and_split()
        test_cli_eval_privacy_and_repro(work)
    finally:
        shutil.rmtree(work, ignore_errors=True)
    print("\n%d checks, %d failed" % (PASSED + len(FAILED), len(FAILED)))
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(run_all())
