#!/usr/bin/env python3
"""Incremental scan (issue #205) for media-consolidate: forwarding tests.

media-consolidate runs the sibling scans; --incremental/--since/--state-file
must be accepted for the scan-backed stages and routed to the sibling scan
argv (never to apply), so one `consolidate.py scan --incremental` covers the
whole pipeline. No media, no subprocess: pure allowlist/split checks on the
real consolidate.py (imported, not executed).

Run: python3 -I plugins/media-consolidate/tests/test_incremental.py
"""
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPTS = os.path.join(ROOT, "skills", "media-consolidate", "scripts")
sys.path.insert(0, SCRIPTS)
import consolidate as con  # noqa: E402

FAILED = []


def check(cond, msg):
    if cond:
        print("ok   %s" % msg)
    else:
        FAILED.append(msg)
        print("FAIL %s" % msg)


def accepts(stage, opts):
    try:
        con.check_stage_opts(stage, list(opts))
        return True
    except SystemExit:
        return False


def main():
    for stage in ("dedup", "organize", "sensitive", "convert"):
        check("--incremental" in con.ALLOWLIST[stage],
              "%s allowlist carries --incremental" % stage)
        check("--since" in con.ALLOWLIST[stage] and "--state-file" in con.ALLOWLIST[stage],
              "%s allowlist carries --since/--state-file" % stage)
        check("--incremental" in con.SCAN_ONLY_OPTS[stage],
              "%s routes --incremental to scan (never apply)" % stage)
        check(accepts(stage, ["--incremental"]),
              "%s accepts a bare --incremental" % stage)
        check(accepts(stage, ["--since", "7d", "--state-file", "/tmp/s.json"]),
              "%s accepts --since/--state-file with values" % stage)
        scan_o, apply_o = con.split_opts(stage, ["--incremental", "--since", "7d"])
        check(scan_o == ["--incremental", "--since", "7d"] and apply_o == [],
              "%s split_opts keeps incremental flags on the scan side" % stage)
    check("--since" in con.OPT_WITH_VALUE and "--state-file" in con.OPT_WITH_VALUE,
          "OPT_WITH_VALUE consumes --since/--state-file values")
    check("--incremental" not in con.DENYLIST, "--incremental is not denylisted")

    print("test_incremental: %s" % ("ALL PASSED" if not FAILED else "%d FAILURES" % len(FAILED)))
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
