#!/usr/bin/env python3
"""#587 DEDUP-RELATED-REVIEW-VOLUME for media-consolidate: fail-before tests.

The dedup stage question must quote the ACTIONABLE related count (bursts/retakes
excluded) and the series count, not the raw related pair count. The counts are
read from the dedup plan, surfaced on `scan dedup`/`dry-run dedup` stdout, in
dryrun.txt and recorded in state.

Run: python3 -I plugins/media-consolidate/tests/test_related_587.py
"""
import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest.mock as mock

HERE = os.path.dirname(os.path.abspath(__file__))
PLUGIN = os.path.dirname(HERE)
SCRIPTS = os.path.join(PLUGIN, "skills", "media-consolidate", "scripts")
sys.path.insert(0, SCRIPTS)
import consolidate as con  # noqa: E402

FAILED = []
CHECKS = [0]


def check(cond, msg, detail=""):
    CHECKS[0] += 1
    if cond:
        print("ok   %s" % msg)
    else:
        FAILED.append(msg)
        print("FAIL %s %s" % (msg, detail))


def main():
    tmp = tempfile.mkdtemp(prefix="cons587_")
    try:
        state_dir = os.path.join(tmp, "state")
        pdir = os.path.join(state_dir, "plans", "02-dedup")
        os.makedirs(pdir)
        rel = [
            {"a": "/lib/c_a.png", "b": "/lib/c_b.png",
             "why": "looks the same (pHash 0, tiles max 1.0), but not grouped: "
                    "not the same as every member of the other's group (chained match) - review",
             "risk": 0.3, "series": "S1"},
            {"a": "/lib/e_a.jpg", "b": "/lib/e_b.jpg",
             "why": "looks alike but 3 tile(s) differ (max 12.0, mean 8.0, tonal bias 15.0) - "
                    "edited/filtered/HDR version?", "risk": 0.5, "series": "S2"},
            {"a": "/lib/b_a.jpg", "b": "/lib/b_b.jpg",
             "why": "separate shots (capture times 2001:02:03 04:05:06.100 vs "
                    "2001:02:03 04:05:06.400) - burst or retake", "risk": 0.05, "series": "S2"},
            {"a": "/lib/f_a.png", "b": "/lib/f_b.png",
             "why": "similar picture, different framing/aspect (pHash 6)", "risk": 0.4,
             "series": None, "class_pair": True, "pair_count": 4,
             "members_a": ["/lib/f_a.png", "/lib/f_a2.png"],
             "members_b": ["/lib/f_b.png", "/lib/f_b2.png"]},
        ]
        plan = {"schema": 2, "tool": "media-dedup", "version": "0.1.0",
                "roots": [os.path.join(tmp, "lib")], "reference": [],
                "manifest": {}, "groups": [], "related": rel,
                "aliases": [], "scan_options": {}}
        plan_path = os.path.join(pdir, "plan.json")
        with open(plan_path, "w", encoding="utf-8") as fh:
            json.dump(plan, fh)
        state = {"_state_dir": state_dir,
                 "config": {"references": [], "dest": os.path.join(tmp, "dest"),
                            "dest_existed": False},
                 "stages": {"dedup": {"status": "scanned",
                                      "scan": {"at": "2026-01-01T00:00:00",
                                               "social": {"status": "skipped"}}}}}
        counts = con._dedup_related_counts(state)
        check(counts == {"total_pairs": 7, "actionable_pairs": 6,
                         "burst_pairs": 1, "series": 2},
              "counts: total 7, actionable 6 (bursts excluded), 2 series", repr(counts))
        line = con._dedup_related_line(counts)
        check(line == ("dedup related: 7 pair(s) total, 6 actionable "
                       "(excludes bursts/retakes), 2 series"),
              "line quotes actionable count and series", line)
        fake = subprocess.CompletedProcess(
            [], 0, "would apply (dry run; add --apply): 0 group(s), 0 file(s) to quarantine\n", "")
        buf = io.StringIO()
        with mock.patch.object(con, "check_fresh", return_value=True), \
                mock.patch.object(con, "sibling_dryrun_argv", return_value=["stub"]), \
                mock.patch.object(con, "run_sibling", return_value=fake), \
                contextlib.redirect_stdout(buf):
            con.do_dryrun_sibling(state, "dedup", [])
        out = buf.getvalue()
        check("dedup related: 7 pair(s) total, 6 actionable (excludes bursts/retakes), "
              "2 series" in out, "dry-run stdout quotes the actionable related count", out[-800:])
        dry = open(os.path.join(pdir, "dryrun.txt"), encoding="utf-8").read()
        check("dedup related: 7 pair(s) total, 6 actionable" in dry,
              "dryrun.txt records the actionable related count", dry[-500:])
        rec = state["stages"]["dedup"].get("dry_run") or {}
        check(rec.get("related") == counts,
              "state dry_run records related counts", repr(rec.get("related")))
        skill = open(os.path.join(PLUGIN, "skills", "media-consolidate", "SKILL.md"),
                     encoding="utf-8").read()
        check("ACTIONABLE related count" in skill and
              "never the raw related pair count" in skill,
              "SKILL.md stage question asks for the actionable related count")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    print("checks: %d, failures: %d" % (CHECKS[0], len(FAILED)))
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
