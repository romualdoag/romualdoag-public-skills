#!/usr/bin/env python3
"""Incremental-scan state pointer (issue #205): shared helper tests (synthetic only).

Covers shared/medialib.py incremental helpers used by every scan
(organize/convert/dedup/sensitive/repair) plus consolidate forwarding:
- parse_since(): relative (7d/24h/30m/90s/1w), epoch seconds, ISO date/datetime;
  garbage raises ValueError; never touches user media (tmp_path only).
- save/load_scan_state(): atomic write, reload round-trip, missing/corrupt
  files and tool mismatches load as None (full scan fallback, never a crash).
- resolve_state_path(): explicit --state-file wins, else <out>/scan-state.json.
- changed_since(): strict newer-than-pointer comparison on mtime_ns.

Run: python3 -I tests/test_incremental_state.py   (exit 0 = pass)
check_repo.py also runs run_all() (repo gate, like test_shared_cache.py).
Python 3.9+ standard library only; macOS + native Windows safe (no symlinks,
no fcntl, os.replace atomic writes).
"""
import datetime as dt
import json
import os
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "shared"))
import medialib as ml  # noqa: E402

FAILURES = []


def check(cond, msg):
    if not cond:
        FAILURES.append(msg)
        print("FAIL: %s" % msg)


def run_all():
    global FAILURES
    FAILURES = []
    now_ns = time_ns = __import__("time").time_ns()

    # --- parse_since: relative durations ---
    got = ml.parse_since("7d", now=1_000_000_000_000_000_000)
    check(got == 1_000_000_000_000_000_000 - 7 * 86400 * 10 ** 9,
          "parse_since 7d, got %r" % got)
    check(ml.parse_since("24h", now=1_000_000_000_000_000_000) ==
          1_000_000_000_000_000_000 - 24 * 3600 * 10 ** 9, "parse_since 24h")
    check(ml.parse_since("30m", now=1_000_000_000_000_000_000) ==
          1_000_000_000_000_000_000 - 30 * 60 * 10 ** 9, "parse_since 30m")
    check(ml.parse_since("90s", now=1_000_000_000_000_000_000) ==
          1_000_000_000_000_000_000 - 90 * 10 ** 9, "parse_since 90s")
    check(ml.parse_since("1w", now=1_000_000_000_000_000_000) ==
          ml.parse_since("7d", now=1_000_000_000_000_000_000), "parse_since 1w == 7d")

    # --- parse_since: epoch seconds ---
    check(ml.parse_since("1700000000") == 1_700_000_000 * 10 ** 9, "parse_since epoch int")
    check(ml.parse_since("1700000000.5") == 1_700_000_000_500_000_000,
          "parse_since epoch float, got %r" % ml.parse_since("1700000000.5"))

    # --- parse_since: ISO date / datetime (naive = local day start) ---
    day = ml.parse_since("2026-11-01")
    back = dt.datetime.fromtimestamp(day / 1e9)
    check((back.year, back.month, back.day, back.hour, back.minute) ==
          (2026, 11, 1, 0, 0), "parse_since ISO date, got %r" % back)
    stamp = ml.parse_since("2026-11-01T10:30:00")
    back2 = dt.datetime.fromtimestamp(stamp / 1e9)
    check((back2.year, back2.month, back2.day, back2.hour, back2.minute) ==
          (2026, 11, 1, 10, 30), "parse_since ISO datetime, got %r" % back2)
    check(stamp > day, "parse_since datetime after day start")

    # --- parse_since: garbage ---
    for bad in ("", "yesterday", "7x", "2026-13-01", "--since", "12:00"):
        try:
            ml.parse_since(bad)
            check(False, "parse_since(%r) should raise ValueError" % bad)
        except ValueError:
            pass

    # --- save / load round-trip (tmp dir only) ---
    with tempfile.TemporaryDirectory() as tmp:
        out = os.path.join(tmp, "out")
        os.makedirs(out)
        p = ml.resolve_state_path(out, None)
        check(p == os.path.join(os.path.abspath(out), ml.SCAN_STATE_NAME),
              "default state path, got %r" % p)
        explicit = os.path.join(tmp, "custom-state.json")
        check(ml.resolve_state_path(out, explicit) == os.path.abspath(explicit),
              "explicit --state-file wins")
        check(ml.load_scan_state(p, "media-organize") is None, "missing state loads as None")
        ok = ml.save_scan_state(p, tool="media-organize", roots=[tmp],
                                since_ns=now_ns, counts={"reused": 2, "processed": 1})
        check(ok and os.path.isfile(p), "save_scan_state writes the file")
        st = ml.load_scan_state(p, "media-organize")
        check(isinstance(st, dict) and st.get("since_ns") == now_ns, "round-trip since_ns")
        check(st.get("counts") == {"reused": 2, "processed": 1}, "round-trip counts")
        check(st.get("tool") == "media-organize", "round-trip tool")
        check(ml.load_scan_state(p, "media-dedup") is None, "tool mismatch loads as None")
        with open(p, "w", encoding="utf-8") as fh:
            fh.write("{torn json")
        check(ml.load_scan_state(p, "media-organize") is None, "corrupt state loads as None")
        with open(p, "w", encoding="utf-8") as fh:
            json.dump({"v": 999, "tool": "media-organize"}, fh)
        check(ml.load_scan_state(p, "media-organize") is None, "future version loads as None")

    # --- changed_since: strict newer-than-pointer ---
    with tempfile.TemporaryDirectory() as tmp:
        f = os.path.join(tmp, "a.jpg")
        with open(f, "wb") as fh:
            fh.write(b"x")
        st_ns = os.stat(f).st_mtime_ns
        check(ml.changed_since(f, st_ns - 1) is True, "newer file is changed")
        check(ml.changed_since(f, st_ns) is False, "same-ns file is not changed")
        check(ml.changed_since(f, st_ns + 10 ** 9) is False, "older pointer is not changed")
        check(ml.changed_since(os.path.join(tmp, "missing.jpg"), st_ns) is True,
              "missing file counts as changed (processed, never silently skipped)")

    return ["incremental_state: %s" % m for m in FAILURES]


def main():
    msgs = run_all()
    if msgs:
        print("\n".join(msgs))
        return 1
    print("test_incremental_state: all checks passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
