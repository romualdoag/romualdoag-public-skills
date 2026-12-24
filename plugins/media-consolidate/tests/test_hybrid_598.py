#!/usr/bin/env python3
"""CONV-HYBRID (#598) forwarding through media-consolidate.

Fail-before: on the pre-fix consolidate.py --gpu-jobs/--hybrid-route are not in
ALLOWLIST/OPT_WITH_VALUE/APPLY_ONLY_OPTS, check_stage_opts refuses them, and
--hwaccel hybrid is not accepted/documented with its size/quality trade-off.

Run: python3 -I plugins/media-consolidate/tests/test_hybrid_598.py
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
PLUGIN = os.path.dirname(HERE)
SCRIPTS = os.path.join(PLUGIN, "skills", "media-consolidate", "scripts")
sys.path.insert(0, SCRIPTS)
import consolidate as con  # noqa: E402

FAILED = []
CHECKS = [0]


def check(msg, cond, detail=""):
    CHECKS[0] += 1
    if cond:
        print("ok   %s" % msg)
    else:
        FAILED.append(msg)
        print("FAIL %s %s" % (msg, detail))


def con_cli(*args):
    return subprocess.run([sys.executable, "-I", os.path.join(SCRIPTS, "consolidate.py")]
                          + list(args), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          universal_newlines=True, timeout=600)


def token_of(proc):
    for line in (proc.stdout or "").splitlines():
        if line.startswith("CONFIRM TOKEN:"):
            return line.split(":", 1)[1].strip()
    return None


def mkclip(path):
    r = subprocess.run(["ffmpeg", "-nostdin", "-hide_banner", "-v", "error", "-y",
                        "-f", "lavfi", "-i", "testsrc=size=64x64:rate=10:duration=1",
                        "-f", "lavfi", "-i", "sine=frequency=440:duration=1",
                        "-c:v", "mjpeg", "-q:v", "3", "-c:a", "pcm_s16le",
                        "-pix_fmt", "yuvj420p", "-shortest", path],
                       capture_output=True, text=True)
    assert r.returncode == 0, r.stderr


def main():
    # ---- pure allowlist / split_opts contract ----
    for flag in ("--gpu-jobs", "--hybrid-route"):
        check("allowlist: %s allowed for convert" % flag,
              flag in con.ALLOWLIST["convert"])
        check("apply-only: %s listed for convert apply" % flag,
              flag in con.APPLY_ONLY_OPTS["convert"])
        check("value: %s consumes its value" % flag,
              flag in con.OPT_WITH_VALUE)
        check("scan-only: %s stays out of convert scan" % flag,
              flag not in con.SCAN_ONLY_OPTS["convert"])
    check("hybrid hwaccel is a both-sides flag (scan + apply)",
          "--hwaccel" in con.BOTH_OPTS.get("convert", set()))
    for flag, val in (("--gpu-jobs", "2"), ("--hybrid-route", "large"),
                      ("--hwaccel", "hybrid")):
        try:
            con.check_stage_opts("convert", [flag, val])
            ok = True
        except SystemExit:
            ok = False
        check("check_stage_opts accepts convert %s %s" % (flag, val), ok)
    scan_o, apply_o = con.split_opts(
        "convert", ["--hwaccel", "hybrid", "--gpu-jobs", "2",
                    "--hybrid-route", "large", "--accept-growth"])
    check("split_opts: --hwaccel hybrid goes to scan and apply; gpu flags apply-only",
          scan_o == ["--hwaccel", "hybrid"]
          and apply_o == ["--hwaccel", "hybrid", "--gpu-jobs", "2",
                          "--hybrid-route", "large", "--accept-growth"],
          "scan=%r apply=%r" % (scan_o, apply_o))

    tmp = tempfile.mkdtemp(prefix="cons598_")
    try:
        root = os.path.join(tmp, "598")
        src = os.path.join(root, "src")
        os.makedirs(src)
        clip = os.path.join(src, "VID_20200102_101530.avi")
        mkclip(clip)
        os.utime(clip, (1577944800, 1577944800))
        dest = os.path.join(root, "dest")
        state = os.path.join(root, "state")
        p = con_cli("init", "--state", state, "--source", src, "--dest", dest,
                    "--tz", "America/Sao_Paulo", "--work-mode", "in-place",
                    "--min-age", "0", "--skip", "repair", "--skip", "dedup",
                    "--skip", "sensitive")
        check("init ok for hybrid convert fixture", p.returncode == 0,
              "rc=%d %s" % (p.returncode, (p.stderr or p.stdout)[-400:]))
        if p.returncode != 0:
            return 1
        p = con_cli("scan", "--state", state, "organize", "--accept-date-only")
        check("scan organize ok", p.returncode == 0, p.stderr[-400:])
        p = con_cli("dry-run", "--state", state, "organize")
        tok = token_of(p)
        p = con_cli("apply", "--state", state, "organize", "--confirm", tok or "x")
        check("apply organize ok", p.returncode == 0, p.stderr[-400:])

        # scan convert refuses apply-only flags
        for bad in ("--gpu-jobs", "--hybrid-route"):
            p = con_cli("scan", "--state", state, "convert", bad,
                        "2" if bad == "--gpu-jobs" else "large")
            check("scan convert %s refused with exit 2" % bad,
                  p.returncode == 2 and bad in (p.stderr or ""),
                  "rc=%d %s" % (p.returncode, (p.stderr or "")[-300:]))

        p = con_cli("scan", "--state", state, "convert", "--include-revisar",
                    "--hwaccel", "hybrid")
        out = (p.stdout or "") + (p.stderr or "")
        check("scan convert --hwaccel hybrid exits 0", p.returncode == 0, out[-500:])
        with open(os.path.join(state, "consolidate.json"), encoding="utf-8") as fh:
            st = json.load(fh)
        argv = st["stages"]["convert"]["scan"]["argv"]
        check("scan convert forwards --hwaccel hybrid to the sibling",
              "--hwaccel" in argv and argv[argv.index("--hwaccel") + 1] == "hybrid",
              repr(argv))
        with open(os.path.join(state, "plans", "06-convert", "plan.json"),
                  encoding="utf-8") as fh:
            plan = json.load(fh)
        check("plan settings record hwaccel=hybrid",
              plan["settings"].get("hwaccel") == "hybrid",
              repr(plan["settings"].get("hwaccel")))

        # dry-run/apply convert forward the hybrid flags and state the trade-off
        p = con_cli("dry-run", "--state", state, "convert", "--hwaccel", "hybrid",
                    "--gpu-jobs", "2", "--hybrid-route", "large")
        out = (p.stdout or "") + (p.stderr or "")
        check("dry-run convert accepts hybrid flags (rc 0)", p.returncode == 0, out[-500:])
        check("dry-run shows the hybrid size/quality trade-off",
              "hybrid encode" in out and "size/quality trade-off" in out, out[-800:])
        with open(os.path.join(state, "consolidate.json"), encoding="utf-8") as fh:
            st = json.load(fh)
        dry_opts = st["stages"]["convert"].get("dry_run_opts") or []
        check("dry_run_opts records --hwaccel hybrid --gpu-jobs 2 --hybrid-route large",
              "--hwaccel" in dry_opts
              and dry_opts[dry_opts.index("--hwaccel") + 1] == "hybrid"
              and "--gpu-jobs" in dry_opts
              and dry_opts[dry_opts.index("--gpu-jobs") + 1] == "2"
              and "--hybrid-route" in dry_opts
              and dry_opts[dry_opts.index("--hybrid-route") + 1] == "large",
              repr(dry_opts))
        drytxt = open(os.path.join(state, "plans", "06-convert", "dryrun.txt"),
                      encoding="utf-8").read()
        check("dryrun.txt carries the hybrid trade-off",
              "hybrid encode" in drytxt, drytxt[-400:])
        tok = token_of(p)
        check("dry-run printed a confirm token", bool(tok))
        p = con_cli("apply", "--state", state, "convert", "--confirm", tok or "x")
        check("apply convert with recorded hybrid flags exits 0",
              p.returncode == 0, ((p.stdout or "") + (p.stderr or ""))[-600:])
        logtxt = open(os.path.join(state, "log", "consolidate.log"),
                      encoding="utf-8").read()
        check("apply keeps --hwaccel hybrid --gpu-jobs 2 --hybrid-route large in the argv",
              "--hwaccel" in logtxt and "--gpu-jobs" in logtxt
              and "--hybrid-route" in logtxt and "--apply" in logtxt,
              logtxt[-800:])

        # docs mention the hybrid exposure and trade-off
        skill = open(os.path.join(PLUGIN, "skills", "media-consolidate", "SKILL.md"),
                     encoding="utf-8").read()
        stages = open(os.path.join(PLUGIN, "skills", "media-consolidate", "references",
                                   "stages.md"), encoding="utf-8").read()
        check("docs: SKILL.md documents hybrid + gpu flags + trade-off",
              "--hwaccel hybrid" in skill and "--gpu-jobs" in skill
              and "--hybrid-route" in skill and "trade-off" in skill)
        check("docs: stages.md documents the hybrid forwarding/trade-off",
              "--hwaccel hybrid" in stages and "--gpu-jobs" in stages
              and "--hybrid-route" in stages and "trade-off" in stages)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    print("checks: %d, failures: %d" % (CHECKS[0], len(FAILED)))
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
