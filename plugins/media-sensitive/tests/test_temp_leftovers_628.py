#!/usr/bin/env python3
"""SENS-TEMP-LEFTOVERS (#628): killed scans must not leave private frames behind.

Fails on the old scan.py: no owner marker, no startup cleanup of stale
media-sensitive-* dirs (a force-killed scan leaves its work dir forever) and
no per-frame raw tensor removal. Synthetic fixtures only.

Run: python3 -I plugins/media-sensitive/tests/test_temp_leftovers_628.py
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
PLUGIN = os.path.dirname(HERE)
SCRIPTS = os.path.join(PLUGIN, "skills", "media-sensitive", "scripts")
SCAN = os.path.join(SCRIPTS, "scan.py")
sys.path.insert(0, SCRIPTS)
import scan as sc  # noqa: E402

FF = ["ffmpeg", "-nostdin", "-hide_banner", "-v", "error", "-y"]
FAILED = []


def check(msg, cond, detail=""):
    if cond:
        print("ok   %s" % msg)
    else:
        FAILED.append(msg)
        print("FAIL %s %s" % (msg, detail))


def sh(cmd):
    return subprocess.run(cmd, capture_output=True, text=True)


def old(path):
    t = time.time() - 3600
    os.utime(path, (t, t))


def img(path):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    r = sh(FF + ["-f", "lavfi", "-i", "testsrc2=size=160x120", "-frames:v", "1", path])
    assert r.returncode == 0, r.stderr
    old(path)


def vid(path, dur=4):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    r = sh(FF + ["-f", "lavfi", "-i",
                 "testsrc2=size=96x64:rate=10:duration=%d" % dur,
                 "-c:v", "libx264", "-pix_fmt", "yuv420p", path])
    assert r.returncode == 0, r.stderr
    old(path)


def write_json(path, data):
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(data, fh)
    return path


def scan_env(tmp):
    env = dict(os.environ)
    for k in ("TMPDIR", "TEMP", "TMP"):
        env[k] = tmp
    return env


def scan_cmd(lib, out, mock):
    return [sys.executable, "-I", SCAN, lib, "--out", out, "--min-age", "0",
            "--cache", "", "--mock", mock, "--progress", "off"]


def media_dirs(root):
    try:
        names = os.listdir(root)
    except OSError:
        return []
    return sorted(os.path.join(root, n) for n in names
                  if n.startswith("media-sensitive-") and os.path.isdir(os.path.join(root, n)))


def marker_data(pid, started=None, token="tok"):
    return {"pid": pid, "started": time.time() if started is None else started,
            "token": token}


def write_marker(d, data):
    with open(os.path.join(d, sc.OWNER_FILE), "w", encoding="utf-8") as fh:
        json.dump(data, fh)
    return d


def helper_checks(tmp):
    names = ("create_work_dir", "cleanup_stale_work_dirs", "OWNER_FILE")
    if not all(hasattr(sc, n) for n in names):
        check("628 helpers exist (fail-before: missing on old scan.py)", False)
        return
    work = sc.create_work_dir(temp_root=tmp)
    marker = os.path.join(work, sc.OWNER_FILE)
    check("628 work dir: owner marker exists with pid, timestamp and token",
          os.path.isfile(marker), marker)
    data = {}
    try:
        with open(marker, encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError) as exc:
        print("detail: %s" % exc)
    check("628 owner marker: pid/current, numeric started and non-empty token",
          data.get("pid") == os.getpid() and isinstance(data.get("started"), (int, float))
          and isinstance(data.get("token"), str) and len(data.get("token")) >= 8,
          repr(data))

    # a live owner PID (this process / a concurrent scan) is never touched
    removed = sc.cleanup_stale_work_dirs(temp_root=tmp)
    check("628 cleanup: live owner PID keeps the work dir intact",
          work not in removed and os.path.isdir(work), repr(removed))

    # dead owner PID -> removed
    dead = subprocess.Popen([sys.executable, "-I", "-c", "pass"])
    dead.wait()
    stale = os.path.join(tmp, "media-sensitive-dead")
    os.makedirs(stale)
    write_marker(stale, marker_data(dead.pid))
    removed = sc.cleanup_stale_work_dirs(temp_root=tmp)
    check("628 cleanup: stale dir with dead owner PID is removed",
          not os.path.exists(stale) and os.path.isdir(work), repr(removed))

    # no marker -> never deleted
    nomark = os.path.join(tmp, "media-sensitive-nomark")
    os.makedirs(nomark)
    with open(os.path.join(nomark, "frame.png"), "wb") as fh:
        fh.write(b"unblurred")
    removed = sc.cleanup_stale_work_dirs(temp_root=tmp)
    check("628 cleanup: dir without owner marker is left untouched",
          os.path.isdir(nomark) and os.path.isfile(os.path.join(nomark, "frame.png")),
          repr(removed))

    # invalid markers -> never deleted
    bad = os.path.join(tmp, "media-sensitive-badmarker")
    os.makedirs(bad)
    with open(os.path.join(bad, sc.OWNER_FILE), "w", encoding="utf-8") as fh:
        fh.write("{not json")
    bad2 = os.path.join(tmp, "media-sensitive-notoken")
    os.makedirs(bad2)
    write_marker(bad2, {"pid": dead.pid, "started": time.time()})
    removed = sc.cleanup_stale_work_dirs(temp_root=tmp)
    check("628 cleanup: invalid/incomplete owner marker is left untouched",
          os.path.isdir(bad) and os.path.isdir(bad2), repr(removed))

    # another user's dir (ownership check) -> never deleted
    other = os.path.join(tmp, "media-sensitive-otheruser")
    os.makedirs(other)
    write_marker(other, marker_data(dead.pid))
    orig_owner = getattr(sc, "_dir_owned_by_current_user", None)
    if hasattr(os, "getuid") and callable(orig_owner):
        sc._dir_owned_by_current_user = lambda st: False
        try:
            sc.cleanup_stale_work_dirs(temp_root=tmp)
        finally:
            sc._dir_owned_by_current_user = orig_owner
        check("628 cleanup: dir owned by another user is left untouched",
              os.path.isdir(other))
        sc.cleanup_stale_work_dirs(temp_root=tmp)
        check("628 cleanup: owned dead dir is removed once ownership matches",
              not os.path.exists(other))
    else:
        print("skip other-user ownership check (no os.getuid on this platform)")
        sc.cleanup_stale_work_dirs(temp_root=tmp)

    # symlink named like a work dir is never followed/deleted
    target = os.path.join(tmp, "media-sensitive-target")
    os.makedirs(target)
    link = os.path.join(tmp, "media-sensitive-link")
    try:
        os.symlink(target, link)
    except (OSError, NotImplementedError):
        link = None
    if link:
        sc.cleanup_stale_work_dirs(temp_root=tmp)
        check("628 cleanup: symlink is left untouched",
              os.path.islink(link) and os.path.isdir(target))

    # finally remove our live work dir
    shutil.rmtree(work, ignore_errors=True)
    check("628 cleanup: test work dir removed", not os.path.exists(work))


def integration_checks(tmp):
    root = os.path.join(tmp, "scanroot")
    slow = os.path.join(root, "slow")
    small = os.path.join(root, "small")
    vid(os.path.join(slow, "clip0.mp4"), dur=4)
    for i in range(1, 20):
        shutil.copyfile(os.path.join(slow, "clip0.mp4"), os.path.join(slow, "clip%d.mp4" % i))
        old(os.path.join(slow, "clip%d.mp4" % i))
    img(os.path.join(small, "plain.jpg"))
    mock = write_json(os.path.join(root, "mock.json"), {"files": {}})
    tmp_root = os.path.join(tmp, "tmproot")
    os.makedirs(tmp_root)
    env = scan_env(tmp_root)

    # concurrent scan: start a slow scan, wait for its work dir + marker
    out_a = os.path.join(tmp, "out_a")
    proc = subprocess.Popen(scan_cmd(slow, out_a, mock) + ["--jobs", "1"],
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            text=True, env=env)
    dir_a = None
    seen_at = None
    deadline = time.time() + 30
    owner_file = getattr(sc, "OWNER_FILE", ".owner.json")
    while time.time() < deadline:
        dirs = media_dirs(tmp_root)
        if dirs:
            dir_a = dirs[0]
            if seen_at is None:
                seen_at = time.time()
            if os.path.isfile(os.path.join(dir_a, owner_file)):
                break
            # old code has no marker: take the dir once it has existed briefly
            if time.time() - seen_at > 0.2:
                break
        if proc.poll() is not None:
            break
        time.sleep(0.01)
    check("628 force-kill: slow scan created a working dir while running",
          bool(dir_a) and proc.poll() is None,
          "dir=%r rc=%r" % (dir_a, proc.poll()))
    if not dir_a or proc.poll() is not None:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=15)
        return
    check("628 concurrent: live work dir has an owner marker",
          os.path.isfile(os.path.join(dir_a, owner_file)))

    # another scan starting now must not remove the live scan's directory
    out_b = os.path.join(tmp, "out_b")
    rb = subprocess.run(scan_cmd(small, out_b, mock), capture_output=True, text=True,
                        env=env, timeout=120)
    check("628 concurrent: second scan runs green while first is alive",
          rb.returncode == 0, (rb.stdout + rb.stderr)[-400:])
    check("628 concurrent: live scan dir survived the second scan's startup cleanup",
          os.path.isdir(dir_a), dir_a)
    check("628 concurrent: first scan is still alive after the second finished",
          proc.poll() is None, "rc=%r" % (proc.poll(),))

    # force-kill the first scan: no finally, leftovers remain on disk
    proc.kill()
    try:
        proc.wait(timeout=15)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait()
    check("628 force-kill: killed scan left leftover dir behind (proof of bug path)",
          os.path.isdir(dir_a), dir_a)

    # plant a dir without marker: next scan must keep it
    nomark = os.path.join(tmp_root, "media-sensitive-nomarker")
    os.makedirs(nomark)
    with open(os.path.join(nomark, "frame.png"), "wb") as fh:
        fh.write(b"not-ours")

    # next scan startup removes the dead owner's leftover, keeps foreign dirs
    out_c = os.path.join(tmp, "out_c")
    rc = subprocess.run(scan_cmd(small, out_c, mock), capture_output=True, text=True,
                        env=env, timeout=120)
    check("628 next run: scan exits 0 after cleaning stale leftovers",
          rc.returncode == 0, (rc.stdout + rc.stderr)[-400:])
    check("628 next run: stale dir from force-killed scan is removed",
          not os.path.exists(dir_a), "still=%s" % dir_a)
    check("628 next run: dir without owner marker is kept",
          os.path.isdir(nomark))
    check("628 next run: no media-sensitive-* dir left by the new scan",
          media_dirs(tmp_root) == [nomark], repr(media_dirs(tmp_root)))
    check("628 next run: stderr reports the cleaned stale dir count",
          "cleaned 1 stale" in rc.stderr, rc.stderr[-300:])


def docs_checks():
    priv = open(os.path.join(PLUGIN, "skills", "media-sensitive", "references",
                             "privacy.md"), encoding="utf-8").read()
    devlog = open(os.path.join(PLUGIN, "DEVLOG.md"), encoding="utf-8").read()
    check("628 privacy docs: temp location, owner marker and startup cleanup documented",
          "media-sensitive-" in priv and ".owner.json" in priv
          and "temp" in priv.lower() and "force" in priv.lower())
    check("628 docs: DEVLOG logs SENS-TEMP-LEFTOVERS (#628)",
          "SENS-TEMP-LEFTOVERS" in devlog and "#628" in devlog)


def main():
    tmp = os.path.realpath(tempfile.mkdtemp(prefix="sensitive-628-"))
    try:
        helper_checks(tmp)
        integration_checks(tmp)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    docs_checks()
    if FAILED:
        print("\n%d failure(s)" % len(FAILED))
        return 1
    print("\nall checks passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
