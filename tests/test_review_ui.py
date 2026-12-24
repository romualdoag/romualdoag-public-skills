#!/usr/bin/env python3
"""Shared local review UI (#204): labels.csv protocol for every plugin.

Profiles (auto-detected from the input header, `--profile` overrides):
  sensitive  review.csv from media-sensitive scan  -> labels sensitive|not_sensitive
  organize   review.csv from media-organize scan   -> labels approve|reject
  convert    review.csv from media-convert scan    -> labels approve|reject
  dedup      report.csv from media-dedup scan      -> labels approve|reject

Protocol: labels.csv always starts with `path,label,...` (extra columns are
copied from the input row so each plugin can re-join). Adapters (`--export`)
turn labels back into each plugin's consumable file:
  organize -> overrides.csv (path,approved_datetime) for approved rows
  convert  -> decisions.csv (id,src,decision) + rescan flag hints per rule
  dedup    -> keep.csv (path,action,decision) for rows the user rejected

Privacy: binds 127.0.0.1 only, /media serves only listed files by index,
nothing leaves the machine (asserted by the privacy_* checks below).

Run: python3 -I tests/test_review_ui.py   (exit 0 = pass)
Called from tests/check_repo.py via run_all() -> [failure messages].

Fail-before: every check here FAILS on the pre-#204 tree (no shared/review_ui.py
to import, no synced copies, no labels protocol outside media-sensitive).
Security (#229) fail-before: the sec_* checks below FAIL on the pre-#229 tree
(no token/Host/content-type gates, --export overwrites, no truncated-tail
repair) because they probe behaviour, not attribute names:

- pre-#229 vote() accepts a plain POST with no X-Review-Token and a
  text/plain body (real unsolicited row lands in labels.csv);
- pre-#229 _page() has no token to echo, do_GET() answers any Host, and
  export_consumable() refuses no existing destination (all observed, none
  AttributeError/TypeError).
"""
import csv
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import threading
import urllib.error
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _load_canonical():
    sys.path.insert(0, os.path.join(ROOT, "shared"))
    import review_ui as ru
    return ru


SENS_HEADER = ["tier", "path", "kind", "frames", "hit_frames", "max_detector",
               "max_second_opinion", "first_hit_s", "evidence", "reason", "notes"]
ORG_HEADER = ["path", "status", "best_guess", "best_source", "flags", "candidates",
              "floor_year", "approved_datetime"]
CONV_HEADER = ["id", "src", "class", "rule", "reason", "target", "profile", "size",
               "duration", "planned_changes", "planned_losses", "flags"]
DEDUP_HEADER = ["group", "tier", "action", "path", "resolution", "size_bytes",
                "duration", "codec", "capture_date", "gps", "reason", "evidence",
                "risk", "series"]
DECLUTTER_HEADER = ["path", "class", "subclass", "reasons", "origin",
                    "capture_date", "size_bytes"]


def _write_csv(path, header, rows):
    with open(path, "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(header)
        w.writerows(rows)


def _media(root, files):
    for name, blob in files.items():
        with open(os.path.join(root, name), "wb") as fh:
            fh.write(blob)


def _get(base, path):
    try:
        with urllib.request.urlopen(base + path) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read()


def _post(base, path, obj, token=None, ctype="application/json"):
    headers = {"Content-Type": ctype}
    if token is not None:
        headers["X-Review-Token"] = token
    req = urllib.request.Request(base + path, data=json.dumps(obj).encode("utf-8"),
                                 headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req) as r:
            return r.status, json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read().decode("utf-8")


def _post_raw(base, path, body_bytes, headers):
    req = urllib.request.Request(base + path, data=body_bytes,
                                 headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read()


def _get_host(base, path, host):
    req = urllib.request.Request(base + path, headers={"Host": host})
    try:
        with urllib.request.urlopen(req) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read()


def _serve(state, ru, token="t"):
    server = ru.ReviewServer(0, state, token=token)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, thread, "http://127.0.0.1:%d" % server.server_address[1]


def run_all():
    failures = []

    def check(name, cond, detail=""):
        if not cond:
            failures.append("%s: %s" % (name, detail) if detail else name)

    try:
        ru = _load_canonical()
    except Exception as exc:  # noqa: BLE001 - fail-before reports, never crashes
        return ["review_ui: shared/review_ui.py imports (stdlib, -I safe): %r" % (exc,)]
    check("review_ui: imports (stdlib, -I safe)", True)
    check("review_ui: binds 127.0.0.1 only", ru.HOST == "127.0.0.1", str(ru.HOST))
    check("review_ui: five profiles", tuple(ru.PROFILES) == (
        "sensitive", "organize", "convert", "dedup", "declutter"), str(ru.PROFILES))

    # ---- profile auto-detection -------------------------------------------------
    for header, want in ((SENS_HEADER, "sensitive"), (ORG_HEADER, "organize"),
                         (CONV_HEADER, "convert"), (DEDUP_HEADER, "dedup"),
                         (DECLUTTER_HEADER, "declutter")):
        try:
            got = ru.detect_profile(header)
        except Exception as exc:  # noqa: BLE001
            got = "error: %r" % (exc,)
        check("review_ui: header detects profile %s" % want, got == want, str(got))
    try:
        ru.detect_profile(["a", "b"])
        check("review_ui: unknown header is refused", False)
    except ValueError:
        check("review_ui: unknown header is refused", True)

    # ---- labels protocol: path,label first, per-profile extras ------------------
    check("review_ui: sensitive labels header is the S04 format",
          ru.PROFILE_LABELS["sensitive"].HEADER == [
              "path", "label", "max_detector", "max_second_opinion",
              "evidence", "tier"],
          str(ru.PROFILE_LABELS["sensitive"].HEADER))
    for prof in ("organize", "convert", "dedup", "declutter"):
        hdr = ru.PROFILE_LABELS[prof].HEADER
        check("review_ui: %s labels start with path,label" % prof,
              hdr[:2] == ["path", "label"], str(hdr))
    check("review_ui: declutter labels are keep/junk",
          ru.PROFILE_LABELS["declutter"].LABELS == ("keep", "junk"),
          str(ru.PROFILE_LABELS["declutter"].LABELS))

    work = tempfile.mkdtemp(prefix="review-ui-")
    try:
        # ---- declutter: keep/junk labels, class groups, no export consumable ---
        decl_csv = os.path.join(work, "declutter_review.csv")
        _write_csv(decl_csv, DECLUTTER_HEADER,
                   [[os.path.join(work, "d1.png"), "junk-candidate", "screenshot",
                     "usercomment_screenshot", "whatsapp", "2024-01-02 03:04:05",
                     "123"],
                    [os.path.join(work, "d2.mp4"), "review", "screen_recording",
                     "screen_recording_name:rpreplay", "other", "", "456"]])
        prof, items = ru.load_review(decl_csv)
        check("review_ui: declutter review loads 2 items",
              prof == "declutter" and len(items) == 2, "%s %d" % (prof, len(items)))
        check("review_ui: declutter groups by class|origin|day burst",
              [ru.group_of("declutter", it) for it in items]
              == ["junk-candidate|whatsapp|2024-01-02",
                  "review|other|sem-data"],
              str([ru.group_of("declutter", it) for it in items]))
        check("review_ui: declutter meta shows class/subclass/reasons",
              "screenshot" in ru.meta_of("declutter", items[0])
              and "usercomment_screenshot" in ru.meta_of("declutter", items[0]),
              ru.meta_of("declutter", items[0]))
        lbl_row = ru.label_row("declutter", items[0], "junk")
        check("review_ui: declutter labels row keeps path,label,class,subclass,reasons",
              lbl_row == [items[0]["path"], "junk", "junk-candidate", "screenshot",
                          "usercomment_screenshot"], str(lbl_row))
        decl_labels = os.path.join(work, "declutter_labels.csv")
        _write_csv(decl_labels, ru.PROFILE_LABELS["declutter"].HEADER,
                   [["junk", "dummy"]])
        try:
            ru.export_consumable("declutter", decl_csv,
                                 os.path.join(work, "declutter_labels2.csv"),
                                 os.path.join(work, "out.csv"))
            check("review_ui: declutter export is refused (no apply step yet)", False)
        except ValueError as exc:
            check("review_ui: declutter export is refused (no apply step yet)",
                  "no export" in str(exc), str(exc))

        # ---- sensitive: uncertainty order + pattern groups (as review_app) -------
        sroot = os.path.join(work, "sens")
        os.makedirs(sroot)
        _media(sroot, {"a.jpg": b"fa", "b.jpg": b"fb", "c.mp4": b"fc",
                       "d.jpg": b"fd", "e.jpg": b"fe", "f.jpg": b"ff"})
        rows = [("a.jpg", "0.00", "1.00", "covered region detected"),
                ("b.jpg", "0.62", "0.04", "covered region detected"),
                ("c.mp4", "0.39", "0.80", "exposed region detected"),
                ("d.jpg", "0.50", "0.55", "second opinion only"),
                ("e.jpg", "0.02", "0.05", "second opinion only"),
                ("f.jpg", "0.90", "0.95", "covered region detected")]
        sens_csv = os.path.join(work, "sens_review.csv")
        _write_csv(sens_csv, SENS_HEADER,
                   [["review", os.path.join(sroot, n),
                     "video" if n.endswith(".mp4") else "image",
                     1, 1, det, sec, "", ev, "reason", ""]
                    for n, det, sec, ev in rows])
        sens_labels = os.path.join(work, "sens_labels.csv")
        _write_csv(sens_labels, ru.PROFILE_LABELS["sensitive"].HEADER,
                   [[os.path.join(sroot, "b.jpg"), "not_sensitive", "0.62",
                     "0.04", "covered region detected", "review"]])
        prof, items = ru.load_review(sens_csv)
        check("review_ui: sensitive loads 6 items", prof == "sensitive" and len(items) == 6,
              "%s %d" % (prof, len(items)))
        state = ru.ReviewState(items, sens_labels, prof, ru.load_labels(sens_labels))
        queue = state.remaining()
        order = [os.path.basename(i["path"]) for i in
                 (state.items[q["index"]] for q in queue)]
        check("review_ui: sensitive queue is uncertainty-first",
              order == ["a.jpg", "c.mp4", "d.jpg", "f.jpg", "e.jpg"], str(order))
        code = None
        server, thread, base = _serve(state, ru)
        try:
            check("review_ui: server binds localhost only",
                  server.server_address[0] == "127.0.0.1",
                  str(server.server_address))
            code, page = _get(base, "/")
            check("review_ui: page has vote + batch + stop controls",
                  code == 200 and b"Parar" in page and b"/api/vote_group" in page,
                  str(code))
            check("review_ui: page pulls nothing external (no URLs)",
                  code == 200 and b"http" not in page, str(code))
            code, qbody = _get(base, "/api/queue")
            names = [q["name"] for q in json.loads(qbody.decode("utf-8"))["remaining"]]
            check("review_ui: /api/queue serves the uncertainty order",
                  code == 200 and names == ["a.jpg", "c.mp4", "d.jpg", "f.jpg", "e.jpg"],
                  str(names))
            idx_a = next(q["index"] for q in state.remaining()
                         if q["name"] == "a.jpg")
            code, media = _get(base, "/media?i=%d" % idx_a)
            check("review_ui: /media serves only listed files",
                  code == 200 and media == b"fa", str(code))
            code, _ = _get(base, "/media?i=999")
            check("review_ui: /media refuses out-of-list indexes", code == 404, str(code))
            code, _ = _get(base, "/media?i=abc")
            check("review_ui: /media refuses non-numeric indexes", code == 400, str(code))
            code, resp = _post(base, "/api/vote", {"index": idx_a, "label": "sensitive"},
                             token=server.token)
            with open(sens_labels, newline="", encoding="utf-8") as fh:
                saved = list(csv.DictReader(fh))
            check("review_ui: sensitive vote appends in S04 format",
                  code == 200 and len(saved) == 2
                  and saved[-1]["label"] == "sensitive"
                  and saved[-1]["max_detector"] == "0.00", str(saved[-1] if saved else None))
            code, resp = _post(base, "/api/vote", {"index": idx_a, "label": "maybe"},
                             token=server.token)
            check("review_ui: bad label is refused", code == 422, str((code, resp)))
            code, batch = _post(base, "/api/vote_group",
                                {"group": "both-mid", "label": "not_sensitive"},
                                token=server.token)
            check("review_ui: batch vote resolves the group",
                  code == 200 and batch.get("applied") == 1, str(batch))
            code, _ = _post(base, "/api/stop", {}, token=server.token)
            thread.join(timeout=10)
            check("review_ui: Parar stops the server", code == 200 and not thread.is_alive(),
                  str((code, thread.is_alive())))
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=10)

        # ---- interchange with the sensitive review_app --------------------------
        app_path = os.path.join(ROOT, "plugins", "media-sensitive", "skills",
                                "media-sensitive", "scripts", "review_app.py")
        spec = importlib.util.spec_from_file_location("ms_review_app", app_path)
        ra = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(ra)
        app_labels = os.path.join(work, "app_labels.csv")
        _write_csv(app_labels, ra.LABELS_HEADER,
                   [[os.path.join(sroot, "c.mp4"), "sensitive", "0.39", "0.80",
                     "exposed region detected", "review"]])
        voted = ru.load_labels(app_labels)
        check("review_ui: reads review_app labels (resume interop)",
              len(voted) == 1, str(voted))
        check("review_ui: sensitive header is byte-identical to review_app",
              ru.PROFILE_LABELS["sensitive"].HEADER == ra.LABELS_HEADER,
              "%s vs %s" % (ru.PROFILE_LABELS["sensitive"].HEADER, ra.LABELS_HEADER))

        # ---- organize: dates ----------------------------------------------------
        oroot = os.path.join(work, "org")
        os.makedirs(oroot)
        _media(oroot, {"p1.jpg": b"p1", "p2.jpg": b"p2"})
        org_csv = os.path.join(work, "org_review.csv")
        _write_csv(org_csv, ORG_HEADER,
                   [[os.path.join(oroot, "p1.jpg"), "suspicious", "2021:05:06 07:08:09",
                     "exif", "flagx", "exif=2021:05:06 07:08:09", "2021", ""],
                    [os.path.join(oroot, "p2.jpg"), "undated", "", "none",
                     "", "", "", ""]])
        org_labels = os.path.join(work, "org_labels.csv")
        oprof, oitems = ru.load_review(org_csv)
        check("review_ui: organize loads 2 items", oprof == "organize" and len(oitems) == 2,
              "%s %d" % (oprof, len(oitems)))
        ostate = ru.ReviewState(oitems, org_labels, oprof, ru.load_labels(org_labels))
        oqueue = ostate.remaining()
        check("review_ui: organize queue keeps file order",
              [q["name"] for q in oqueue] == ["p1.jpg", "p2.jpg"],
              str([q["name"] for q in oqueue]))
        server, thread, base = _serve(ostate, ru)
        try:
            idx = oqueue[0]["index"]
            code, _ = _post(base, "/api/vote", {"index": idx, "label": "approve"},
                           token=server.token)
            idx2 = [q["index"] for q in ostate.remaining() if q["name"] == "p2.jpg"][0]
            code2, _ = _post(base, "/api/vote", {"index": idx2, "label": "approve"},
                            token=server.token)
            check("review_ui: organize votes land in labels.csv",
                  code == 200 and code2 == 200, str((code, code2)))
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=10)
        ovr = os.path.join(work, "overrides.csv")
        n, _ = ru.export_consumable("organize", org_csv, org_labels, ovr)
        with open(ovr, newline="", encoding="utf-8") as fh:
            ovr_rows = list(csv.DictReader(fh))
        check("review_ui: organize export writes overrides for approved dates",
              n == 1 and ovr_rows[0]["approved_datetime"] == "2021:05:06 07:08:09"
              and ovr_rows[0]["path"] == os.path.join(oroot, "p1.jpg"),
              str(ovr_rows))

        # ---- convert: quality ---------------------------------------------------
        croot = os.path.join(work, "conv")
        os.makedirs(croot)
        _media(croot, {"v1.mp4": b"v1", "v2.mp4": b"v2"})
        conv_csv = os.path.join(work, "conv_review.csv")
        _write_csv(conv_csv, CONV_HEADER,
                   [["3", os.path.join(croot, "v1.mp4"), "review", "V2", "data stream",
                     "t.mp4", "compat", 10, 5.0, "audio copy", "dropped tmcd", ""],
                    ["7", os.path.join(croot, "v2.mp4"), "review", "V1", "master",
                     "t2.mp4", "hevc", 20, 6.0, "re-encode", "lossy master", ""]])
        conv_labels = os.path.join(work, "conv_labels.csv")
        cprof, citems = ru.load_review(conv_csv)
        check("review_ui: convert loads 2 items", cprof == "convert" and len(citems) == 2,
              "%s %d" % (cprof, len(citems)))
        cstate = ru.ReviewState(citems, conv_labels, cprof, ru.load_labels(conv_labels))
        groups = {g["key"]: g["remaining"] for g in cstate.group_info()}
        check("review_ui: convert groups by rule",
              groups.get("V1") == 1 and groups.get("V2") == 1, str(groups))
        server, thread, base = _serve(cstate, ru)
        try:
            code, batch = _post(base, "/api/vote_group", {"group": "V2", "label": "approve"},
                              token=server.token)
            check("review_ui: convert batch vote approves the rule group",
                  code == 200 and batch.get("applied") == 1, str(batch))
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=10)
        dec = os.path.join(work, "decisions.csv")
        n, hints = ru.export_consumable("convert", conv_csv, conv_labels, dec)
        with open(dec, newline="", encoding="utf-8") as fh:
            dec_rows = list(csv.DictReader(fh))
        check("review_ui: convert export writes approved ids",
              n == 1 and dec_rows[0]["id"] == "3", str(dec_rows))
        check("review_ui: convert export hints the waive flag",
              any("drop-data-streams" in h for h in hints), str(hints))

        # ---- dedup: keeper ------------------------------------------------------
        droot = os.path.join(work, "dedup")
        os.makedirs(droot)
        _media(droot, {"k.jpg": b"k", "q.jpg": b"q", "r1.jpg": b"r1"})
        dedup_csv = os.path.join(work, "dedup_report.csv")
        _write_csv(dedup_csv, DEDUP_HEADER,
                   [["1", "same", "KEEP", os.path.join(droot, "k.jpg"), "4032x3024",
                     100, "", "jpeg", "2020:01:01", "", "keeper", "", "", ""],
                    ["1", "same", "quarantine", os.path.join(droot, "q.jpg"),
                     "1600x1200", 50, "", "jpeg", "", "", "fewer pixels", "", "", ""],
                    ["", "related", "review", os.path.join(droot, "r1.jpg"), "",
                     0, "", "", "", "", "burst?", os.path.join(droot, "k.jpg"),
                     "0.9", ""]])
        dedup_labels = os.path.join(work, "dedup_labels.csv")
        dprof, ditems = ru.load_review(dedup_csv)
        check("review_ui: dedup queues only actionable rows (KEEP skipped)",
              dprof == "dedup" and
              sorted(os.path.basename(i["path"]) for i in ditems) == ["q.jpg", "r1.jpg"],
              "%s %s" % (dprof, [i["path"] for i in ditems]))
        dstate = ru.ReviewState(ditems, dedup_labels, dprof, ru.load_labels(dedup_labels))
        server, thread, base = _serve(dstate, ru)
        try:
            idxq = next(q["index"] for q in dstate.remaining() if q["name"] == "q.jpg")
            code, _ = _post(base, "/api/vote", {"index": idxq, "label": "reject"},
                           token=server.token)
            check("review_ui: dedup reject vote lands", code == 200, str(code))
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=10)
        keep = os.path.join(work, "keep.csv")
        n, _ = ru.export_consumable("dedup", dedup_csv, dedup_labels, keep)
        with open(keep, newline="", encoding="utf-8") as fh:
            keep_rows = list(csv.DictReader(fh))
        check("review_ui: dedup export lists rejected quarantine paths",
              n == 1 and keep_rows[0]["path"] == os.path.join(droot, "q.jpg"),
              str(keep_rows))

        # ---- REVIEW-UI-SEC (#229): Host/Origin, POST, export, truncated tail ----
        sec_root = os.path.join(work, "sec")
        os.makedirs(sec_root)
        _media(sec_root, {"s1.jpg": b"s1", "s2.jpg": b"s2"})
        sec_csv = os.path.join(work, "sec_review.csv")
        _write_csv(sec_csv, ORG_HEADER,
                   [[os.path.join(sec_root, "s1.jpg"), "suspicious", "2021:01:02",
                     "exif", "", "", "2021", ""],
                    [os.path.join(sec_root, "s2.jpg"), "undated", "", "none",
                     "", "", "", ""]])
        sec_labels = os.path.join(work, "sec_labels.csv")
        _sec_prof, sec_items = ru.load_review(sec_csv)
        sec_state = ru.ReviewState(sec_items, sec_labels, _sec_prof,
                                  ru.load_labels(sec_labels))
        server, thread, base = _serve(sec_state, ru, token="sec-token")
        try:
            evil = "evil.example:%d" % server.server_address[1]
            code, _ = _get_host(base, "/", evil)
            check("review_ui: sec rejects a rebinding Host on /", code == 403, str(code))
            code, _ = _get_host(base, "/api/queue", evil)
            check("review_ui: sec rejects a rebinding Host on /api/queue",
                  code == 403, str(code))
            idx0 = sec_state.remaining()[0]["index"]
            code, body = _get_host(base, "/media?i=%d" % idx0, evil)
            check("review_ui: sec rejects a rebinding Host on /media",
                  code == 403, str(code))
            code, media = _get(base, "/media?i=%d" % idx0)
            check("review_ui: sec loopback Host still reads /media",
                  code == 200 and media == b"s1", str(code))
            before = (len(open(sec_labels, "rb").read().splitlines())
                      if os.path.isfile(sec_labels) else 0)
            # foreign simple-request form post: no token, text/plain body
            code, _ = _post_raw(
                base, "/api/vote",
                ("index=%d&label=approve" % idx0).encode("utf-8"),
                {"Content-Type": "text/plain"})
            check("review_ui: sec refuses cross-origin text/plain POST",
                  code == 403, str(code))
            after = (len(open(sec_labels, "rb").read().splitlines())
                     if os.path.isfile(sec_labels) else 0)
            check("review_ui: sec refused POST writes nothing",
                  after == before, "%r -> %r" % (before, after))
            # JSON body but no token (attacker cannot read the served page)
            code, _ = _post(base, "/api/vote",
                           {"index": idx0, "label": "approve"})
            check("review_ui: sec refuses a token-less JSON POST", code == 403, str(code))
            # wrong token, then the real token
            code, _ = _post(base, "/api/vote",
                           {"index": idx0, "label": "approve"}, token="wrong")
            check("review_ui: sec refuses a wrong token", code == 403, str(code))
            code, _ = _post(base, "/api/vote",
                           {"index": idx0, "label": "approve"}, token="sec-token")
            check("review_ui: sec accepts the page token", code == 200, str(code))
            code, _ = _post(base, "/api/vote_group",
                           {"group": sec_state.remaining()[0]["group"]
                            if sec_state.remaining() else "x",
                            "label": "approve"})
            check("review_ui: sec refuses a token-less batch POST", code == 403, str(code))
            code, _ = _post(base, "/api/stop", {})
            check("review_ui: sec refuses a token-less stop", code == 403, str(code))
            token_ok = server.token == "sec-token"
            check("review_ui: sec page echoes the per-run token",
                  token_ok and b"sec-token" in _get(base, "/")[1], token_ok)
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=10)

        # ---- REVIEW-UI-SEC (#229): --export never overwrites ------------------
        sec_exp = os.path.join(work, "sec_overrides.csv")
        with open(sec_exp, "w", encoding="utf-8") as fh:
            fh.write("path,approved_datetime\nvictim,2000:01:01\n")
        try:
            ru.export_consumable("organize", org_csv, org_labels, sec_exp)
            check("review_ui: sec export refuses an existing destination", False)
        except ValueError as exc:
            check("review_ui: sec export refuses an existing destination",
                  "exists" in str(exc), str(exc))
        check("review_ui: sec refused export leaves the file untouched",
              open(sec_exp, encoding="utf-8").read() == "path,approved_datetime\nvictim,2000:01:01\n")
        n, _ = ru.export_consumable("organize", org_csv, org_labels, sec_exp,
                                    force=True)
        check("review_ui: sec --force exports after a .bak backup",
              n == 1 and os.path.isfile(sec_exp + ".bak")
              and "victim" in open(sec_exp + ".bak", encoding="utf-8").read()
              and "victim" not in open(sec_exp, encoding="utf-8").read(),
              str(n))
        r = subprocess.run([sys.executable, "-I",
                            os.path.join(ROOT, "shared", "review_ui.py"),
                            org_csv, "--out", org_labels, "--export", sec_exp],
                           capture_output=True, text=True, timeout=60)
        check("review_ui: sec --export CLI refuses an existing destination",
              r.returncode == 2, str((r.returncode, r.stderr[-200:])))
        r = subprocess.run([sys.executable, "-I",
                            os.path.join(ROOT, "shared", "review_ui.py"),
                            org_csv, "--out", org_labels, "--export", sec_exp,
                            "--force"],
                           capture_output=True, text=True, timeout=60)
        check("review_ui: sec --export CLI --force succeeds",
              r.returncode == 0, str((r.returncode, r.stderr[-200:])))

        # ---- REVIEW-UI never-overwrite backups (#297): a second --force ----
        # must not destroy the first .bak (the old code reopened
        # <dest>.bak with "wb", losing the only previous copy).
        rep = os.path.join(work, "repeat.csv")
        with open(rep, "w", encoding="utf-8") as fh:
            fh.write("path,approved_datetime\nfirst,2000:01:01\n")
        ru.export_consumable("organize", org_csv, org_labels, rep, force=True)
        with open(rep, "w", encoding="utf-8") as fh:
            fh.write("path,approved_datetime\nsecond,2000:01:01\n")
        n, _ = ru.export_consumable("organize", org_csv, org_labels, rep,
                                    force=True)
        bak = rep + ".bak"
        bak1 = rep + ".bak.1"
        check("review_ui: sec second --force keeps the first .bak intact",
              n == 1 and os.path.isfile(bak)
              and "first" in open(bak, encoding="utf-8").read()
              and "second" not in open(bak, encoding="utf-8").read(),
              str(n))
        check("review_ui: sec second --force spills to <dest>.bak.1",
              os.path.isfile(bak1)
              and "second" in open(bak1, encoding="utf-8").read()
              and "second" not in open(rep, encoding="utf-8").read(),
              str(os.path.isfile(bak1)))
        check("review_ui: sec _next_backup picks the first free name",
              ru._next_backup(os.path.join(work, "nope.csv")) ==
              os.path.join(work, "nope.csv.bak")
              and ru._next_backup(rep) == rep + ".bak.2",
              ru._next_backup(rep))

        # ---- REVIEW-UI-SEC (#229): truncated tail repaired before append -----
        tail_state = ru.ReviewState(list(sec_items), os.path.join(work, "tail.csv"),
                                   _sec_prof, {})
        ru.ensure_labels_file(tail_state.labels_path,
                              ru.PROFILE_LABELS[_sec_prof].HEADER)
        hdr = ru.PROFILE_LABELS[_sec_prof].HEADER
        good = ",".join([sec_items[0]["path"], "approve", "2021:01:02",
                         "exif", "", ""])
        with open(tail_state.labels_path, "a", newline="", encoding="utf-8") as fh:
            fh.write(good + "\n")
        with open(tail_state.labels_path, "ab") as fh:
            fh.write(b"x,approve")  # torn row: kill before newline
        check("review_ui: sec truncated tail (no newline) is repaired",
              ru.repair_truncated_tail(tail_state.labels_path, len(hdr)) is True)
        tail_state.vote(1, "approve")
        with open(tail_state.labels_path, newline="", encoding="utf-8") as fh:
            tail_rows = list(csv.DictReader(fh))
        check("review_ui: sec vote after repair lands clean (no glued row)",
              len(tail_rows) == 2
              and tail_rows[0]["path"] == sec_items[0]["path"]
              and tail_rows[1]["path"] == sec_items[1]["path"],
              str([r["path"] for r in tail_rows]))
        with open(tail_state.labels_path, "ab") as fh:
            fh.write(b"garbage-without-enough-columns\n")  # with newline, short
        check("review_ui: sec truncated tail (short line) is repaired",
              ru.repair_truncated_tail(tail_state.labels_path, len(hdr)) is True)
        with open(tail_state.labels_path, newline="", encoding="utf-8") as fh:
            tail_rows2 = list(csv.DictReader(fh))
        check("review_ui: sec short-line repair keeps the good votes",
              len(tail_rows2) == 2, str(len(tail_rows2)))

        # ---- REVIEW-UI-TAIL-NEWLINE (#460): newline path is a valid vote ------
        nl_items = [
            {"path": "a/photo.jpg\n",
             "row": {"max_detector": "0.9", "max_second_opinion": "0.8",
                     "evidence": "ev", "tier": "high"}},
            {"path": "a/b\nc.jpg",
             "row": {"max_detector": "0.4", "max_second_opinion": "0.3",
                     "evidence": "ev", "tier": "mid"}},
            {"path": "b.jpg",
             "row": {"max_detector": "0.1", "max_second_opinion": "0.1",
                     "evidence": "ev", "tier": "low"}},
        ]
        nl_path = os.path.join(work, "newline_labels.csv")
        nl_state = ru.ReviewState(nl_items, nl_path, "sensitive", {})
        ok0, _ = nl_state.vote(0, "sensitive")
        ok1, _ = nl_state.vote(1, "not_sensitive")
        ok2, _ = nl_state.vote(2, "not_sensitive")
        got = ru.load_labels(nl_path)
        check("review_ui: newline-tail path vote survives the next append",
              ok0 and ok1 and ok2
              and got.get(ru.normkey("a/photo.jpg")) == "sensitive"
              and got.get(ru.normkey("a/b\nc.jpg")) == "not_sensitive"
              and got.get(ru.normkey("b.jpg")) == "not_sensitive"
              and len(got) == 3,
              repr((ok0, ok1, ok2, got)))
        with open(nl_path, "rb") as fh:
            before_bytes = fh.read()
        torn_path = os.path.join(work, "newline_torn.csv")
        with open(torn_path, "wb") as fh:
            fh.write(before_bytes + b'"half/torn')
        repaired = ru.repair_truncated_tail(
            torn_path, len(ru.PROFILE_LABELS["sensitive"].HEADER))
        with open(torn_path, "rb") as fh:
            after_bytes = fh.read()
        check("review_ui: torn quoted tail keeps newline-path votes byte-identical",
              repaired is True and after_bytes == before_bytes
              and len(ru.load_labels(torn_path)) == 3,
              repr((repaired, len(after_bytes), len(before_bytes))))

        # ---- REVIEW-UI-MIME (#462): own tables, never the OS mime db ----------
        try:
            import medialib as _ml
        except Exception as exc:  # noqa: BLE001
            _ml = None
            check("review_ui: medialib import for MIME table parity", False, repr(exc))
        vids = ("a.3gp", "a.3g2", "a.mts", "a.m2ts", "a.insv", "a.lrv",
                "a.vob", "a.mkv", "a.m4v")
        bad = ["%s=%s/%s" % (n, ru.media_kind(n), ru.content_type(n))
               for n in vids
               if ru.media_kind(n) != "video"
               or not ru.content_type(n).startswith("video/")]
        check("review_ui: 3gp/3g2/mts/m2ts/insv/lrv/vob/mkv/m4v are video", not bad,
              str(bad))
        import mimetypes as _mt
        orig_guess = _mt.guess_type
        try:
            _mt.guess_type = _mt.MimeTypes(filenames=()).guess_type
            bare = ("a.mkv", "a.m4v", "a.wmv", "a.flv", "a.mts", "a.3gp", "a.mp4")
            bad_bare = [n for n in bare
                        if ru.media_kind(n) != "video"
                        or not ru.content_type(n).startswith("video/")]
            check("review_ui: bare OS mime db still maps video suffixes", not bad_bare,
                  str(bad_bare))
        finally:
            _mt.guess_type = orig_guess
        table = getattr(ru, "EXT_MIME", {})
        if _ml is not None:
            missing = sorted(set(_ml.MEDIA_EXT) - set(table))
            check("review_ui: EXT_MIME covers every medialib.MEDIA_EXT",
                  not missing, str(missing))
            wrong = {e: m for e, m in table.items()
                     if not (m.startswith("video/") if e in _ml.VIDEO_EXT
                             else m.startswith("image/"))}
            check("review_ui: EXT_MIME types agree with MEDIA_EXT/VIDEO_EXT",
                  not wrong, str(wrong))
            check("review_ui: VIDEO_EXT mirrors medialib.VIDEO_EXT",
                  set(getattr(ru, "VIDEO_EXT", ())) == set(_ml.VIDEO_EXT),
                  str(sorted(set(getattr(ru, "VIDEO_EXT", ())) ^ set(_ml.VIDEO_EXT))))
            not_video = sorted(e for e in _ml.VIDEO_EXT
                               if ru.media_kind("x." + e) != "video")
            check("review_ui: every medialib.VIDEO_EXT suffix is kind video",
                  not not_video, str(not_video))
        else:
            check("review_ui: EXT_MIME covers every medialib.MEDIA_EXT", False, "no medialib")

        # ---- CLI errors ---------------------------------------------------------
        r = subprocess.run([sys.executable, "-I",
                            os.path.join(ROOT, "shared", "review_ui.py"),
                            os.path.join(work, "nope.csv"), "--out", "x.csv"],
                           capture_output=True, text=True, timeout=60)
        check("review_ui: missing review.csv exits 2", r.returncode == 2, str(r.returncode))
        bad = os.path.join(work, "bad.csv")
        with open(bad, "w", encoding="utf-8") as fh:
            fh.write("a,b\n1,2\n")
        r = subprocess.run([sys.executable, "-I",
                            os.path.join(ROOT, "shared", "review_ui.py"),
                            bad, "--out", "x.csv"],
                           capture_output=True, text=True, timeout=60)
        check("review_ui: header without path exits 2", r.returncode == 2, str(r.returncode))
        r = subprocess.run([sys.executable, "-I",
                            os.path.join(ROOT, "shared", "review_ui.py"), "--help"],
                           capture_output=True, text=True, timeout=60)
        check("review_ui: --help works under -I", r.returncode == 0, str(r.returncode))

        # ---- privacy: nothing leaves the machine --------------------------------
        src = open(os.path.join(ROOT, "shared", "review_ui.py"),
                   encoding="utf-8").read()
        code_lines = [l for l in src.splitlines()
                      if l.split("#", 1)[0].strip()]
        hits = [l for l in code_lines
                if ("http://" in l or "https://" in l) and "127.0.0.1" not in l]
        check("review_ui: no external URLs in code", not hits,
              "; ".join(h[:120] for h in hits[:3]))
        for token in ("urlopen", "urlretrieve", "create_connection",
                      "0.0.0.0", "gethostbyname"):
            hits = [l for l in code_lines if token in l]
            check("review_ui: no network egress token %r" % token, not hits,
                  "; ".join(h[:120] for h in hits[:3]))
        for mod in ("fcntl", "pwd", "grp", "ctypes", "subprocess", "signal"):
            check("review_ui: no %s (macOS + Windows native)" % mod,
                  ("import %s" % mod) not in src and ("from %s" % mod) not in src)
    finally:
        import shutil
        shutil.rmtree(work, ignore_errors=True)
    return failures


if __name__ == "__main__":
    fails = run_all()
    if fails:
        print("%d failed:" % len(fails))
        for f in fails:
            print("FAIL: " + f)
    else:
        print("review_ui: all checks passed")
    sys.exit(1 if fails else 0)
