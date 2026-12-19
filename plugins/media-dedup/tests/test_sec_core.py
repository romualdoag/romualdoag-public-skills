#!/usr/bin/env python3
"""SEC-CORE-HARDENING (#394) for media-dedup: SEC-CORE-06 guards.

Fail-before: the old scan/social_scan create --out (and open --cache) inside a
*.photoslibrary bundle before walking, and cross_root_report writes --out
into the bundle (small gap #419). These checks assert refusal with no file
created inside the bundle.
Run: python3 -I plugins/media-dedup/tests/test_sec_core.py
"""
import json
import os
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPTS = os.path.join(os.path.dirname(HERE), "skills", "media-dedup", "scripts")
FAILS = []


def check(cond, msg):
    print("%s  %s" % ("ok  " if cond else "FAIL", msg))
    if not cond:
        FAILS.append(msg)


def run(script, *args, xdg=None):
    env = dict(os.environ)
    if xdg:
        env["XDG_CACHE_HOME"] = xdg
    p = subprocess.run([sys.executable, "-I", os.path.join(SCRIPTS, script)] + list(args),
                       capture_output=True, text=True, env=env)
    return p.returncode, p.stdout + p.stderr


def main():
    with tempfile.TemporaryDirectory(prefix="sec394-dedup-06-") as tmp:
        xdg = os.path.join(tmp, "xdg")
        src = os.path.join(tmp, "src")
        os.makedirs(src)
        lib = os.path.join(tmp, "lib", "X.photoslibrary")
        os.makedirs(os.path.join(lib, "originals"))
        out_in_lib = os.path.join(lib, "plan")
        rc, text = run("scan.py", src, "--out", out_in_lib, "--min-age", "0", "--no-thumbs",
                       "--cache", os.path.join(tmp, "cache.sqlite3"), xdg=xdg)
        check(rc != 0 and "photos library" in text.lower() and "REFUSED" in text.upper(),
              "SEC-CORE-06 dedup scan --out inside *.photoslibrary refused (rc=%s): %s"
              % (rc, text[-200:]))
        check(not os.path.exists(out_in_lib),
              "SEC-CORE-06 dedup scan --out inside library creates nothing")
        out_ok = os.path.join(tmp, "plan-ok")
        cache_in_lib = os.path.join(lib, "cache.sqlite3")
        rc, text = run("scan.py", src, "--out", out_ok, "--min-age", "0", "--no-thumbs",
                       "--cache", cache_in_lib, xdg=xdg)
        check(rc != 0 and "photos library" in text.lower() and "REFUSED" in text.upper(),
              "SEC-CORE-06 dedup scan --cache inside *.photoslibrary refused (rc=%s): %s"
              % (rc, text[-200:]))
        check(not os.path.exists(out_ok) and not os.path.exists(cache_in_lib),
              "SEC-CORE-06 dedup scan --cache inside library creates nothing")
        out_social = os.path.join(lib, "social-plan")
        rc, text = run("social_scan.py", src, "--out", out_social, "--no-pixel", xdg=xdg)
        check(rc != 0 and "photos library" in text.lower() and "REFUSED" in text.upper(),
              "SEC-CORE-06 social_scan --out inside *.photoslibrary refused (rc=%s): %s"
              % (rc, text[-200:]))
        check(not os.path.exists(out_social),
              "SEC-CORE-06 social_scan --out inside library creates nothing")
        plan_path = os.path.join(tmp, "plan.json")
        with open(plan_path, "w", encoding="utf-8") as fh:
            json.dump({"schema": 2, "roots": [src], "groups": []}, fh)
        out_xrep = os.path.join(lib, "cross_root_report.csv")
        rc, text = run("cross_root_report.py", plan_path, "--out", out_xrep, xdg=xdg)
        check(rc != 0 and "photos library" in text.lower() and "REFUSED" in text.upper(),
              "SEC-CORE-06 cross_root_report --out inside *.photoslibrary refused (rc=%s): %s"
              % (rc, text[-200:]))
        check(not os.path.exists(out_xrep),
              "SEC-CORE-06 cross_root_report --out inside library creates nothing")
    print("%d failure(s)" % len(FAILS))
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
