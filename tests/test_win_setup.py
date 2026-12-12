#!/usr/bin/env python3
"""win-setup.ps1 mirror/resume checks.

The native-Windows setup script must survive a slow SourceForge mirror (seen:
5+ min stuck on a 1 Gbps link in Brasil): exiftool tries a Brazilian mirror
first with the default redirector as fallback, every download shows curl
progress with retry/timeout, and a tool that already exists AND runs is never
downloaded again (same downloader for both ffmpeg variants).

Static text checks over the .ps1 (no Windows needed), so they run on every OS
inside tests/check_repo.py. WINSETUP_PS1 env overrides the script under test
(used to prove these checks fail on the pre-mirror version).
Run: python3 -I tests/test_win_setup.py   (exit 0 = pass)
Python 3.9+ standard library only.
"""
import os
import re
import shutil
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULT_PS1 = os.path.join(
    ROOT, "plugins", "media-organize", "skills", "media-organize",
    "scripts", "win-setup.ps1")


def _load():
    path = os.environ.get("WINSETUP_PS1", DEFAULT_PS1)
    with open(path, encoding="utf-8-sig") as fh:
        return fh.read()


def _urls_of(src, var):
    m = re.search(r"\$" + var + r"\s*=\s*@\((.*?)\)", src, re.S)
    if not m:
        return None
    return re.findall(r'"(https?://[^"]+)"', m.group(1))


def t_exiftool_mirrors(fail, src):
    urls = _urls_of(src, "ExiftoolUrls")
    if urls is None:
        fail("win-setup: $ExiftoolUrls array missing (BR mirror first + default fallback)")
        return
    if len(urls) < 2:
        fail("win-setup: $ExiftoolUrls needs >= 2 mirrors, got %r" % (urls,))
    if urls and "downloads.sourceforge.net" in urls[0]:
        fail("win-setup: first $ExiftoolUrls entry must be the BR mirror, not the redirector: %r" % (urls,))
    if urls and not any("downloads.sourceforge.net" in u for u in urls[1:]):
        fail("win-setup: $ExiftoolUrls must keep downloads.sourceforge.net as fallback: %r" % (urls,))
    files = {u.rsplit("/", 1)[-1] for u in urls}
    if len(files) != 1:
        fail("win-setup: every $ExiftoolUrls entry must pin the same file: %r" % (urls,))


def t_download_resilience(fail, src):
    m = re.search(r"function Invoke-CurlDownload\s*\{(.*?)\n\}", src, re.S)
    if not m:
        fail("win-setup: Invoke-CurlDownload function missing (visible-progress single attempt)")
        return
    body = re.sub(r"(?m)^\s*#.*$", "", m.group(1))  # flags named in comments don't count
    for flag in ("--progress-bar", "--fail", "--retry", "--connect-timeout", "--max-time"):
        if flag not in body:
            fail("win-setup: Invoke-CurlDownload lacks %s" % flag)
    if re.search(r"(^|\s)-s\b|(--silent)", body):
        fail("win-setup: Invoke-CurlDownload must not silence curl (progress would be hidden)")
    m2 = re.search(r"function Get-Portable\(\[string\[\]\]\$Urls.*?\{(.*?)\n\}", src, re.S)
    if not m2 or "foreach" not in m2.group(1) or "trying next" not in m2.group(1):
        fail("win-setup: Get-Portable must loop over [string[]]$Urls with per-mirror failover")
    elif "tried" not in m2.group(1):
        fail("win-setup: Get-Portable must list every tried mirror when all fail")


def t_skip_if_present(fail, src):
    if not re.search(r"function Test-ExeOk", src):
        fail("win-setup: Test-ExeOk probe missing (exe exists AND runs, exit 0)")
        return
    if not re.search(r"Test-ExeOk [^\n]*-ver", src):
        fail("win-setup: exiftool must be probed runnable before downloading")
    if not re.search(r"Test-ExeOk [^\n]*-hide_banner", src):
        fail("win-setup: ffmpeg/ffprobe must be probed runnable before downloading")
    if len(re.findall(r"skipping download", src)) < 2:
        fail("win-setup: both exiftool and ffmpeg need a 'skipping download' path")


def t_ffmpeg_same_logic(fail, src):
    for var in ("FfmpegEssentialsUrls", "FfmpegFullUrls"):
        if _urls_of(src, var) is None:
            fail("win-setup: $%s array missing" % var)
        if not re.search(r"Get-Portable \$" + var, src):
            fail("win-setup: $%s must download through Get-Portable (same retry/progress logic)" % var)


def run_all():
    """Run every check; return a list of failure messages (like test_doctor)."""
    failures = []

    def fail(msg):
        failures.append("test_win_setup: " + msg)

    try:
        src = _load()
    except OSError as exc:
        fail("cannot read win-setup.ps1: %s" % exc)
        return failures
    t_exiftool_mirrors(fail, src)
    t_download_resilience(fail, src)
    t_skip_if_present(fail, src)
    t_ffmpeg_same_logic(fail, src)
    return failures


def main():
    failures = run_all()
    for f in failures:
        print("FAIL: " + f)
    print("test_win_setup: %d failure(s)" % len(failures))
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
