#!/usr/bin/env python3
"""SHA-256 integrity of the Windows tool downloads (issue #240).

win-setup.ps1 (media-organize + media-convert) and tests/ci/windows.sh used to
install exiftool/ffmpeg from third-party hosts with no integrity check, and a
partial download >= 1 MB was reused forever, breaking Expand-Archive on every
later run. Now every archive is pinned by exact size + SHA-256 in tools.json
(manifest like models.json) and verified before extraction; a mismatch is
deleted and refused (fail-closed).

Static text checks (every OS) + behavioral checks (every OS: the real bash
helpers run against fixtures; the real PowerShell helpers run when pwsh
exists, else that part skips with a reason). Synthetic fixtures only.
Run: python3 -I tests/test_win_setup_integrity.py   (exit 0 = pass)
Also runs inside tests/check_repo.py (repo consistency, CI).
Python 3.9+ standard library only.
"""
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PS1_ORGANIZE = os.environ.get(
    "WINSETUP_PS1_ORGANIZE",
    os.path.join(ROOT, "plugins", "media-organize", "skills",
                 "media-organize", "scripts", "win-setup.ps1"))
PS1_CONVERT = os.environ.get(
    "WINSETUP_PS1_CONVERT",
    os.path.join(ROOT, "plugins", "media-convert", "skills",
                 "media-convert", "scripts", "win-setup.ps1"))
TOOLS_ORGANIZE = os.environ.get(
    "TOOLS_JSON_ORGANIZE",
    os.path.join(ROOT, "plugins", "media-organize", "skills",
                 "media-organize", "scripts", "tools.json"))
TOOLS_CONVERT = os.environ.get(
    "TOOLS_JSON_CONVERT",
    os.path.join(ROOT, "plugins", "media-convert", "skills",
                 "media-convert", "scripts", "tools.json"))
WINDOWS_SH = os.environ.get(
    "WINDOWS_SH", os.path.join(ROOT, "tests", "ci", "windows.sh"))

HEX64 = re.compile(r"^[0-9a-f]{64}$")


def _load(path):
    with open(path, encoding="utf-8-sig") as fh:
        return fh.read()


def t_manifest_valid(fail):
    for path in (TOOLS_ORGANIZE, TOOLS_CONVERT):
        try:
            with open(path, encoding="utf-8") as fh:
                manifest = json.load(fh)
        except (OSError, ValueError) as exc:
            fail("cannot parse %s: %s" % (path, exc))
            continue
        tools = manifest.get("tools")
        if not isinstance(tools, list) or len(tools) < 3:
            fail("%s needs >= 3 pinned tools, got %r" % (path, tools))
            continue
        seen = set()
        for tool in tools:
            for key in ("name", "file", "version", "urls", "sha256", "size"):
                if key not in tool:
                    fail("%s entry %r lacks %r" % (path, tool.get("name"), key))
            if not HEX64.match(str(tool.get("sha256", ""))):
                fail("%s entry %r sha256 is not 64 lowercase hex"
                     % (path, tool.get("name")))
            if not isinstance(tool.get("size"), int) or tool["size"] <= 0:
                fail("%s entry %r size must be a positive int"
                     % (path, tool.get("name")))
            urls = tool.get("urls", [])
            if not urls or not all(u.startswith("https://") for u in urls):
                fail("%s entry %r urls must be non-empty https"
                     % (path, tool.get("name")))
            if tool.get("file") in seen:
                fail("%s duplicates leaf %r" % (path, tool.get("file")))
            seen.add(tool.get("file"))
        if "exiftool.zip" not in seen or "ffmpeg.7z" not in seen \
                or "ffmpeg.zip" not in seen:
            fail("%s must pin exiftool.zip + ffmpeg.zip + ffmpeg.7z, got %r"
                 % (path, sorted(seen)))


def t_manifests_in_sync(fail):
    try:
        org = _load(TOOLS_ORGANIZE)
        conv = _load(TOOLS_CONVERT)
    except OSError as exc:
        fail("cannot read tools.json copies: %s" % exc)
        return
    if org != conv:
        fail("tools.json differs between media-organize and media-convert "
             "(single pin set, keep byte-identical)")
    try:
        src = _load(WINDOWS_SH)
    except OSError as exc:
        fail("cannot read windows.sh: %s" % exc)
        return
    m = re.search(r'^TOOLS_JSON="([^"]+)"', src, re.M)
    if not m:
        fail("windows.sh must read pins from tools.json (TOOLS_JSON=...)")
        return
    ref = os.path.normpath(os.path.join(ROOT, m.group(1)))
    if os.path.normpath(TOOLS_ORGANIZE) != ref:
        fail("windows.sh TOOLS_JSON points at %s, want the organize tools.json"
             % m.group(1))
        return
    try:
        with open(ref, encoding="utf-8") as fh:
            ref_manifest = json.load(fh)
        org_manifest = json.loads(org)
    except ValueError as exc:
        fail("tools.json invalid JSON: %s" % exc)
        return
    if ref_manifest != org_manifest:
        fail("windows.sh manifest content != organize tools.json")


def _label(path):
    parts = path.replace("\\", "/").split("/")
    if "plugins" in parts:
        i = parts.index("plugins")
        if i + 1 < len(parts):
            return parts[i + 1]
    return os.path.basename(path)


def _ps1_urls(src):
    out = []
    for var in ("ExiftoolUrls", "FfmpegEssentialsUrls", "FfmpegFullUrls"):
        m = re.search(r"\$" + var + r"\s*=\s*@\((.*?)\)", src, re.S)
        if m:
            out += re.findall(r'"(https?://[^"]+)"', m.group(1))
    return out


def t_urls_match_manifest(fail):
    """Single source of truth: script download URLs == manifest URLs, and no
    rolling ffmpeg-release-* URL survives anywhere (its bytes change upstream
    within hours, rotting any pin - caught live in CI on this very PR)."""
    try:
        with open(TOOLS_ORGANIZE, encoding="utf-8") as fh:
            manifest_urls = {u for t in json.load(fh)["tools"] for u in t["urls"]}
    except (OSError, ValueError) as exc:
        fail("cannot read organize tools.json: %s" % exc)
        return
    for path in (PS1_ORGANIZE, PS1_CONVERT):
        try:
            src = _load(path)
        except OSError as exc:
            fail("cannot read %s: %s" % (path, exc))
            continue
        label = _label(path)
        if re.search(r"https://[^\s\"]*ffmpeg-release-", src):
            fail("%s win-setup.ps1 still uses a rolling ffmpeg-release-* URL "
                 "(pin would rot; use the versioned packages/ URL)" % label)
        urls = _ps1_urls(src)
        for u in urls:
            if u not in manifest_urls:
                fail("%s win-setup.ps1 downloads %s, unpinned in tools.json"
                     % (label, u))
        for u in manifest_urls:
            if u not in urls:
                fail("%s win-setup.ps1 lacks manifest URL %s" % (label, u))
    try:
        sh = _load(WINDOWS_SH)
    except OSError as exc:
        fail("cannot read windows.sh: %s" % exc)
        return
    if re.search(r"https://[^\s\"]*ffmpeg-release-", sh):
        fail("windows.sh still uses a rolling ffmpeg-release-* URL "
             "(pin would rot; use the versioned packages/ URL)")
    m = re.search(r'^FFMPEG_URL="([^"]+)"', sh, re.M)
    if not m or m.group(1) not in manifest_urls:
        fail("windows.sh FFMPEG_URL must be a tools.json URL, got %r"
             % (m.group(1) if m else None))
    if "exiftool-13.68_64.zip" not in sh:
        fail("windows.sh must download the pinned exiftool 13.68 archive")


def t_ps1_enforcement(fail):
    for path in (PS1_ORGANIZE, PS1_CONVERT):
        try:
            src = _load(path)
        except OSError as exc:
            fail("cannot read %s: %s" % (path, exc))
            continue
        label = os.path.basename(os.path.dirname(os.path.dirname(path)))
        for token in ("$ToolsManifestPath", "tools.json", "Get-ToolPin",
                      "Test-FileIntegrity", "Get-FileHash"):
            if token not in src:
                fail("%s win-setup.ps1 lacks %s (integrity pin lookup/verify)"
                     % (label, token))
        if "-ge 1000000" in src:
            fail("%s win-setup.ps1 still reuses archives by size "
                 "(>= 1 MB shortcut must go, hash decides)" % label)
        if not re.search(r"Get-Portable \$[A-Za-z]+ \$?\([^)]*\) "
                         r"\$[A-Za-z0-9_.]+\.sha256 \$[A-Za-z0-9_.]+\.size", src):
            fail("%s win-setup.ps1 Get-Portable calls must pass the "
                 "manifest pin (.sha256 .size)" % label)
        if "checksum failed" not in src or "Remove-Item -Force $DestFile" not in src:
            fail("%s win-setup.ps1 must delete the archive on checksum "
                 "failure" % label)
        if "throw (\"download failed" not in src:
            fail("%s win-setup.ps1 must throw when every mirror fails/refuses"
                 % label)
        get_portable = src.find("function Get-Portable")
        if get_portable < 0:
            fail("%s win-setup.ps1: Get-Portable function missing" % label)
        # every extraction must be gated by a pinned Get-ToolPin + verified
        # Get-Portable for the same archive (nothing unzips unverified):
        # pin load < verified download < extraction line mentioning the leaf
        for leaf, urls_var in (("exiftool.zip", "ExiftoolUrls"),
                               ("ffmpeg.zip", "FfmpegEssentialsUrls"),
                               ("ffmpeg.7z", "FfmpegFullUrls")):
            pin_at = src.find('Get-ToolPin "%s"' % leaf)
            call_at = src.find("Get-Portable $%s" % urls_var)
            ext_at = src.rfind('"%s"' % leaf)
            if pin_at < 0 or call_at < 0 or ext_at < 0 \
                    or not (pin_at < call_at < ext_at):
                fail("%s win-setup.ps1: %s must flow pin -> verified "
                     "Get-Portable -> extraction" % (label, leaf))


def t_sh_enforcement(fail):
    try:
        src = _load(WINDOWS_SH)
    except OSError as exc:
        fail("cannot read windows.sh: %s" % exc)
        return
    for token in ("verify_pin", "pin_for", "sha256_of", "tools.json"):
        if token not in src:
            fail("windows.sh lacks %s (manifest pin lookup/verify)" % token)
    if "1000000" in src:
        fail("windows.sh still uses the size-only shortcut")
    if "tr -d '\\r'" not in src:
        fail("windows.sh must strip CR from pin_for output (Windows python "
             "prints CRLF, breaking size compare on Git Bash)")
    if "reusing cached" in src and "reusing cached verified" not in src:
        fail("windows.sh must only reuse a VERIFIED cached archive")
    if src.count("checksum mismatch (deleted), refusing") < 2:
        fail("windows.sh must delete + refuse both archives on mismatch")
    if "fail=1" not in src:
        fail("windows.sh must fail the step on checksum mismatch")


def _fixtures(tmp):
    """Synthetic fixtures: a good zip, a >1MB truncated zip (old code would
    reuse it: size >= 1 MB) and a same-size wrong-hash file."""
    good = os.path.join(tmp, "good.zip")
    with zipfile.ZipFile(good, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("tool.exe", b"x" * 5000)
    with open(good, "rb") as fh:
        blob = fh.read()
    trunc = os.path.join(tmp, "trunc.zip")
    with open(trunc, "wb") as fh:
        fh.write(blob[:len(blob) // 2])
        fh.write(b"\0" * (1100000 - len(blob) // 2))
    wrong = os.path.join(tmp, "wrong.zip")
    with open(wrong, "wb") as fh:
        fh.write(os.urandom(os.path.getsize(good)))
    return good, trunc, wrong


def _policy_ok(path, sha256, size):
    """The fail-closed rule Get-Portable/verify_pin enforce: exact size AND
    SHA-256 must match the pin, else the file is deleted and refused."""
    if not os.path.isfile(path):
        return False
    if os.path.getsize(path) != size:
        return False
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest() == sha256


def t_policy_fixtures(fail):
    """Truncated zip + wrong hash refused; the truncated >1MB fixture is one
    the OLD size-only rule accepted (fail-before behaviour)."""
    tmp = tempfile.mkdtemp(prefix="winsetup-integrity-")
    try:
        good, trunc, wrong = _fixtures(tmp)
        with open(good, "rb") as fh:
            good_blob = fh.read()
        pin_sha = hashlib.sha256(good_blob).hexdigest()
        pin_size = len(good_blob)
        if not _policy_ok(good, pin_sha, pin_size):
            fail("policy refuses the intact archive (should accept)")
        try:
            with zipfile.ZipFile(trunc) as zf:
                zf.testzip()
            fail("truncated fixture unexpectedly opens as a zip")
        except zipfile.BadZipFile:
            pass  # genuinely broken: Expand-Archive would fail on it
        if os.path.getsize(trunc) < 1000000:
            fail("truncated fixture must be > 1 MB: the old size-only rule "
                 "(reuse when >= 1 MB) accepts it, reproducing the reported "
                 "bug that the new policy must refuse")
        # old rule (size >= 1MB) would have reused it -> the reported bug
        if _policy_ok(trunc, pin_sha, pin_size):
            fail("policy accepts the truncated zip (must refuse + delete)")
        if _policy_ok(wrong, pin_sha, pin_size):
            fail("policy accepts the wrong-hash file (must refuse + delete)")
        # same-size wrong content: hash (not size) must decide
        same = os.path.join(tmp, "same.zip")
        shutil.copyfile(good, same)
        with open(same, "r+b") as fh:
            fh.seek(10)
            fh.write(b"ZZ" if good_blob[10:12] != b"ZZ" else b"QQ")
        if os.path.getsize(same) != pin_size:
            fail("same-size fixture setup broken")
        elif _policy_ok(same, pin_sha, pin_size):
            fail("policy accepts same-size wrong-hash file (hash must decide)")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def _bash_block():
    src = _load(WINDOWS_SH)
    m = re.search(r"# --- integrity helpers \(BEGIN(.*?)"
                  r"# --- integrity helpers \(END", src, re.S)
    if not m:
        return None
    block = m.group(1)
    # drop the tail of the BEGIN marker line (a bare ": ..." remainder is a
    # bash no-op but a syntax error in PowerShell, which runs the same block)
    return block.split("\n", 1)[1] if "\n" in block else ""


def _sh(path):
    # Bash (Git Bash on Windows) eats backslashes in unquoted text and the
    # [ builtin mishandles some C:\... forms: give it forward slashes, which
    # every Windows API accepts. No-op elsewhere (a literal backslash dir on
    # Linux must stay verbatim for the backslash regression test).
    return path.replace("\\", "/") if os.name == "nt" else path


def _bash_env(tmp):
    # Inherit the whole environment (Windows binaries need SYSTEMROOT etc. to
    # start); redirect only HOME so no test writes to the real user profile.
    env = dict(os.environ)
    env["HOME"] = tmp
    for var in ("TEMP", "TMP", "TMPDIR"):
        env[var] = tmp
    return env


def _bash_exe():
    # Never rely on PATH "bash": on Windows, process creation finds
    # C:\Windows\System32\bash.exe (WSL stub, fails without distros) before
    # PATH. Prefer Git Bash explicitly (also what the CI steps use).
    if os.name == "nt":
        for cand in ("C:\\Program Files\\Git\\bin\\bash.exe",
                     "C:\\Program Files (x86)\\Git\\bin\\bash.exe"):
            if os.path.isfile(cand):
                return cand
        return None
    return shutil.which("bash") or "bash"


def t_verify_fn_real(fail):
    """Run the REAL verify_pin/pin_for/sha256_of from windows.sh (verbatim
    block) against fixtures: truncated zip + wrong hash refused."""
    bash = _bash_exe()
    if bash is None:
        print("SKIP: t_verify_fn_real (no Git Bash; "
              "windows-native/pwsh coverage applies)")
        return
    block = _bash_block()
    if block is None:
        fail("windows.sh integrity-helper block markers missing")
        return
    tmp = tempfile.mkdtemp(prefix="winsetup-sh-")
    try:
        good, trunc, wrong = _fixtures(tmp)
        man_path = os.path.join(tmp, "tools.json")
        # truncated fixture is >1MB; shrink copies for shell speed
        small = {}
        for name, src_path in (("good", good), ("trunc", trunc), ("wrong", wrong)):
            dst = os.path.join(tmp, name + ".sh.zip")
            with open(src_path, "rb") as fh:
                blob = fh.read()
            blob = blob[:60000] if len(blob) > 60000 else blob
            with open(dst, "wb") as fh:
                fh.write(blob)
            small[name] = (dst, blob)
        man_small = {"tools": [
            {"name": "t", "file": "good.zip", "version": "test",
             "urls": ["https://example.invalid/t.zip"],
             "sha256": hashlib.sha256(small["good"][1]).hexdigest(),
             "size": len(small["good"][1])}]}
        with open(man_path, "w", encoding="utf-8") as fh:
            json.dump(man_small, fh)
        script = ("set -u\nTOOLS_JSON=\"%s\"\n%s\n"
                  "verify_pin \"%s\" good.zip && echo ACCEPT-good\n"
                  "verify_pin \"%s\" good.zip && echo ACCEPT-trunc\n"
                  "verify_pin \"%s\" good.zip && echo ACCEPT-wrong\n"
                  % (_sh(man_path), block, _sh(small["good"][0]),
                     _sh(small["trunc"][0]), _sh(small["wrong"][0])))
        proc = subprocess.run([bash, "-c", script], capture_output=True,
                              text=True, timeout=120, env=_bash_env(tmp))
        out = proc.stdout
        if "ACCEPT-good" not in out:
            dbg = subprocess.run(
                [bash, "-x", "-c", "command -v bash python3 sha256sum awk wc tr; " + script],
                capture_output=True, text=True, timeout=120,
                env=_bash_env(tmp))
            fail("real verify_pin refuses the intact archive: rc=%d which-bash=%s "
                 "stdout=%r stderr=%r dbg-rc=%s dbg-out=%r dbg-err=%r script=%r"
                 % (proc.returncode, shutil.which("bash"), proc.stdout[-500:],
                    proc.stderr[-500:], dbg.returncode, dbg.stdout[-500:],
                    dbg.stderr[-3000:], script[:600]))
        if "ACCEPT-trunc" in out:
            fail("real verify_pin ACCEPTS the truncated zip (must refuse)")
        if "ACCEPT-wrong" in out:
            fail("real verify_pin ACCEPTS the wrong-hash file (must refuse)")
        # CRLF regression (caught in CI): Windows python prints CRLF, so a
        # pin lookup ending in CR must still verify an intact file.
        crlf = ("set -u\n%s\n"
                "pin_for() { printf '%%s %%s\\r' '%s' '%d'; }\n"
                "verify_pin \"%s\" good.zip && echo ACCEPT-crlf\n"
                % (block, hashlib.sha256(small["good"][1]).hexdigest(),
                   len(small["good"][1]), _sh(small["good"][0])))
        proc = subprocess.run([bash, "-c", crlf], capture_output=True,
                              text=True, timeout=120, env=_bash_env(tmp))
        if "ACCEPT-crlf" not in proc.stdout:
            fail("real verify_pin refuses the intact archive when the pin "
                 "carries CRLF (Windows python): %s" % proc.stderr[-500:])
        # backslash regression (caught in CI): GNU sha256sum escapes the
        # digest line when the path holds backslashes (D:\... on Git Bash),
        # so a file under such a dir must still verify.
        bsdir = os.path.join(tmp, "back\\slash")
        os.makedirs(bsdir, exist_ok=True)
        bspath = os.path.join(bsdir, "good.zip")
        shutil.copyfile(small["good"][0], bspath)
        bs = ("set -u\nTOOLS_JSON=\"%s\"\n%s\n"
              "verify_pin \"%s\" good.zip && echo ACCEPT-bs\n"
              % (_sh(man_path), block, _sh(bspath)))
        proc = subprocess.run([bash, "-c", bs], capture_output=True,
                              text=True, timeout=120, env=_bash_env(tmp))
        if "ACCEPT-bs" not in proc.stdout:
            fail("real verify_pin refuses the intact archive under a "
                 "backslash path (Git Bash D:\\...): %s" % proc.stderr[-500:])
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def t_pwsh_real(fail):
    """Run the REAL Test-FileIntegrity from win-setup.ps1 when pwsh exists
    (Windows CI); skip with a reason elsewhere (P13: skipUnless)."""
    pwsh = shutil.which("pwsh") or shutil.which("powershell")
    if not pwsh:
        print("SKIP: t_pwsh_real (no pwsh on PATH; bash + policy tests cover "
              "the same fixtures on this OS)")
        return
    try:
        src = _load(PS1_ORGANIZE)
    except OSError as exc:
        fail("cannot read organize win-setup.ps1: %s" % exc)
        return
    m = re.search(r"# --- integrity helpers \(BEGIN(.*?)"
                  r"# --- integrity helpers \(END", src, re.S)
    if not m:
        fail("win-setup.ps1 integrity-helper block markers missing")
        return
    block = m.group(1)
    # drop the tail of the BEGIN marker line (not valid PowerShell alone)
    block = block.split("\n", 1)[1] if "\n" in block else ""
    tmp = tempfile.mkdtemp(prefix="winsetup-pwsh-")
    if os.name != "nt" and "\\" in tmp:
        # Windows-style TMPDIR on non-Windows pwsh: pwsh normalizes \ to /,
        # so no such path can exist here (environment artifact; the real
        # Windows CI job covers pwsh).
        print("SKIP: t_pwsh_real (backslash TMPDIR on non-Windows pwsh)")
        shutil.rmtree(tmp, ignore_errors=True)
        return
    try:
        good, trunc, wrong = _fixtures(tmp)
        with open(good, "rb") as fh:
            good_blob = fh.read()
        pin_sha = hashlib.sha256(good_blob).hexdigest()
        script = (
            "$ErrorActionPreference = \"Stop\"\n"
            "$ToolsManifestPath = \"none.json\"\n" + block + "\n"
            "$r1 = Test-FileIntegrity -Path \"%s\" -Sha256 \"%s\" -Size %d\n"
            "$r2 = Test-FileIntegrity -Path \"%s\" -Sha256 \"%s\" -Size %d\n"
            "$r3 = Test-FileIntegrity -Path \"%s\" -Sha256 \"%s\" -Size %d\n"
            "if ($r1) { Write-Host (\"REFUSED-good: \" + $r1); exit 10 }\n"
            "if (-not $r2) { Write-Host \"ACCEPTED-trunc\"; exit 11 }\n"
            "if (-not $r3) { Write-Host \"ACCEPTED-wrong\"; exit 12 }\n"
            "Write-Host (\"pwsh-ok trunc=\" + $r2 + \" wrong=\" + $r3)\n"
            % (good, pin_sha, len(good_blob),
               trunc, pin_sha, len(good_blob),
               wrong, pin_sha, os.path.getsize(good)))
        proc = subprocess.run(
            [pwsh, "-NoProfile", "-NonInteractive", "-Command", script],
            capture_output=True, text=True, timeout=180,
            env=_bash_env(tmp))
        if proc.returncode != 0 or "pwsh-ok" not in proc.stdout:
            fail("real Test-FileIntegrity misbehaves under pwsh: rc=%d "
                 "out=%s err=%s" % (proc.returncode, proc.stdout[-500:],
                                    proc.stderr[-500:]))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def run_all():
    """Run every check; return a list of failure messages (like test_doctor)."""
    failures = []

    def fail(msg):
        failures.append("test_win_setup_integrity: " + msg)

    t_manifest_valid(fail)
    t_manifests_in_sync(fail)
    t_urls_match_manifest(fail)
    t_ps1_enforcement(fail)
    t_sh_enforcement(fail)
    t_policy_fixtures(fail)
    t_verify_fn_real(fail)
    t_pwsh_real(fail)
    return failures


def main():
    failures = run_all()
    for f in failures:
        print("FAIL: " + f)
    print("test_win_setup_integrity: %d failure(s)" % len(failures))
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
