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
    # #362: gyan.dev served HTTP 503 for hours and blocked every Windows job;
    # ffmpeg must go through the tools.json mirror list (gyan.dev then the
    # byte-identical GyanD GitHub release), never a single hardcoded URL.
    if re.search(r'^FFMPEG_URL=', sh, re.M):
        fail("windows.sh still hardcodes FFMPEG_URL (ffmpeg must use the "
             "tools.json mirror list via download_mirrors, #362)")
    if "ffmpeg.7z" not in sh:
        fail("windows.sh must download ffmpeg.7z via download_mirrors "
             "(tools.json mirror list, #362)")
    try:
        with open(TOOLS_ORGANIZE, encoding="utf-8") as fh:
            ff_tools = [t for t in json.load(fh)["tools"]
                        if t["file"] in ("ffmpeg.zip", "ffmpeg.7z")]
    except (OSError, ValueError) as exc:
        fail("cannot read organize tools.json: %s" % exc)
        return
    for t in ff_tools:
        if len(t.get("urls") or []) < 2:
            fail("tools.json %s needs the GitHub-release fallback after "
                 "gyan.dev (#362), got %r" % (t.get("file"), t.get("urls")))
    # single source of truth (issue #297): the exiftool download URL must
    # come from tools.json, never hardcoded in windows.sh (the old
    # sourceforge.net/.../download redirector was not a manifest pin).
    if re.search(r'^EXIF_URL="https?://', sh, re.M):
        fail("windows.sh EXIF_URL must be read from tools.json "
             "(TOOLS_JSON), not hardcoded")
    if "exiftool.zip" not in sh or "TOOLS_JSON" not in sh:
        fail("windows.sh must look up the exiftool URL in tools.json")
    if re.search(r'https://[^\s"\']*exiftool[^"\s\']*', sh):
        fail("windows.sh holds a hardcoded exiftool URL "
             "(must come from tools.json)")


def _curl_gate_static(label, src, fail):
    """Static half of the curl >= 7.71 gate (#331): the old regex checks let
    an inverted default pass. Require the cached default to be $false, the
    only $true inside the >= 7.71 branch, and --retry-all-errors only on the
    gated branch (the fallback must stay flag-free)."""
    m = re.search(r"function Test-CurlRetryAllErrors\s*\{.*?\n\}", src, re.S)
    if not m:
        fail("%s: Test-CurlRetryAllErrors function missing" % label)
        return
    body = re.sub(r"(?m)^\s*#.*$", "", m.group(0))
    assigns = re.findall(r"\$script:CurlRetryAll\s*=\s*\$(true|false)", body)
    if assigns != ["false", "true"]:
        fail("%s Test-CurlRetryAllErrors must default $script:CurlRetryAll to "
             "$false and set $true only inside the version gate, got %r "
             "(an inverted default passed the old regex checks)" % (label, assigns))
    else:
        probe = re.search(r"curl\s+--version", body, re.I)
        a_false = re.search(r"\$script:CurlRetryAll\s*=\s*\$false", body)
        a_true = re.search(r"\$script:CurlRetryAll\s*=\s*\$true", body)
        gate = re.search(r"if\s*\([^\n]*(?:-ge\s*71|-gt\s*7)[^\n]*\)\s*\{[^{}]*"
                         r"\$script:CurlRetryAll\s*=\s*\$true", body, re.S)
        if not (probe and a_false and a_true
                and a_false.start() < probe.start() < a_true.start() and gate):
            fail("%s Test-CurlRetryAllErrors: $false must precede the "
                 "`curl --version` probe and $true must sit under the >= 7.71 "
                 "comparison" % label)
    im = re.search(r"function Invoke-CurlDownload\s*\{(.*?)\n\}", src, re.S)
    if not im:
        fail("%s: Invoke-CurlDownload function missing" % label)
        return
    ibody = re.sub(r"(?m)^\s*#.*$", "", im.group(1))
    br = re.search(r"if\s*\(\s*Test-CurlRetryAllErrors\s*\)\s*\{(.*?)\}\s*"
                   r"else\s*\{(.*?)\}", ibody, re.S)
    if not br:
        fail("%s Invoke-CurlDownload must branch on Test-CurlRetryAllErrors "
             "(gated flag + plain --retry fallback)" % label)
    else:
        if "--retry-all-errors" not in br.group(1):
            fail("%s Invoke-CurlDownload gated branch lacks --retry-all-errors"
                 % label)
        if "--retry-all-errors" in br.group(2):
            fail("%s Invoke-CurlDownload fallback branch passes "
                 "--retry-all-errors (old inbox curl fails every download)"
                 % label)


def t_curl_compat(fail):
    """--retry-all-errors needs curl >= 7.71.0 but the scripts promise
    Windows 10 1803+ with its inbox curl.exe, which can be older: an
    unconditional --retry-all-errors fails EVERY download there (issue
    #297). So the flag must be version-gated (probe `curl --version`),
    with a plain --retry fallback. #331: regex presence alone was not
    enough - the static gate shape + the real pwsh execution below pin it."""
    for path in (PS1_ORGANIZE, PS1_CONVERT):
        try:
            src = _load(path)
        except OSError as exc:
            fail("cannot read %s: %s" % (path, exc))
            continue
        label = _label(path)
        if "--retry-all-errors" not in src:
            continue  # flag dropped entirely: old curl is safe by default
        if not re.search(r"curl --version", src, re.I):
            fail("%s passes --retry-all-errors without probing "
                 "`curl --version` (fails every download on old inbox curl)"
                 % label)
        if not re.search(r"7[\.,]?\s*71|7\s*,\s*71|-ge 71", src):
            fail("%s gates --retry-all-errors without the 7.71.0 floor "
                 "(the flag exists since curl 7.71.0)" % label)
        m = re.search(r"function Invoke-CurlDownload\s*\{(.*?)\n\}", src, re.S)
        if not m:
            fail("%s: Invoke-CurlDownload function missing" % label)
            continue
        body = re.sub(r"(?m)^\s*#.*$", "", m.group(1))
        if body.count("--retry 5") < 2 and "--retry-all-errors" in body:
            # one call site passes --retry-all-errors unconditionally and no
            # fallback without it exists: old curl has no working path
            if "Test-CurlRetryAllErrors" not in body and "if " not in body:
                fail("%s Invoke-CurlDownload passes --retry-all-errors on "
                     "every path (old curl needs a fallback without it)"
                     % label)
        _curl_gate_static(label, src, fail)


def _fake_curl_stub(dirpath, name, version, log_path):
    """A stub `curl` that prints its version line and logs its arguments."""
    if os.name == "nt":
        p = os.path.join(dirpath, name + ".cmd")
        with open(p, "w", encoding="utf-8", newline="") as fh:
            fh.write("@echo off\r\n")
            fh.write('if "%%~1"=="--version" echo curl %s\r\n' % version)
            fh.write('echo %%*>>"%s"\r\n' % log_path)
    else:
        p = os.path.join(dirpath, name)
        with open(p, "w", encoding="utf-8") as fh:
            fh.write("#!/bin/sh\n")
            fh.write('if [ "$1" = "--version" ]; then echo "curl %s"; fi\n' % version)
            fh.write('printf "%%s\\n" "$*" >> "%s"\n' % log_path)
        os.chmod(p, 0o755)
    return p


def t_curl_retry_gate_real(fail):
    """Run the REAL Test-CurlRetryAllErrors + Invoke-CurlDownload under pwsh
    with stub curl binaries (7.68.0 vs 8.5.0): the old inbox curl must get
    the plain --retry path (no --retry-all-errors), curl >= 7.71 the gated
    one. Fails on an inverted default/gate that regex-only checks missed
    (#331). Skips with a reason where pwsh is unavailable (macOS/Linux);
    Windows CI covers the real PowerShell behavior."""
    pwsh = shutil.which("pwsh") or shutil.which("powershell")
    if not pwsh:
        print("SKIP: t_curl_retry_gate_real (no pwsh on PATH; the static gate "
              "shape check covers the inverted default here, real PS runs on "
              "Windows CI)")
        return
    for path in (PS1_ORGANIZE, PS1_CONVERT):
        label = _label(path)
        try:
            src = _load(path)
        except OSError as exc:
            fail("cannot read %s: %s" % (path, exc))
            continue
        funcs = []
        missing = False
        for fn in ("Test-CurlRetryAllErrors", "Invoke-CurlDownload"):
            fm = re.search(r"function %s\s*\{.*?\n\}" % re.escape(fn), src, re.S)
            if not fm:
                fail("%s win-setup.ps1: cannot extract %s for the pwsh test"
                     % (label, fn))
                missing = True
            else:
                funcs.append(fm.group(0))
        if missing:
            continue
        tmp = tempfile.mkdtemp(prefix="winsetup-curlgate-")
        if os.name != "nt" and "\\" in tmp:
            print("SKIP: t_curl_retry_gate_real[%s] (backslash TMPDIR on "
                  "non-Windows pwsh)" % label)
            shutil.rmtree(tmp, ignore_errors=True)
            continue
        try:
            old_log = os.path.join(tmp, "old.log")
            new_log = os.path.join(tmp, "new.log")
            old_stub = _fake_curl_stub(tmp, "curl-old", "7.68.0-stub", old_log)
            new_stub = _fake_curl_stub(tmp, "curl-new", "8.5.0-stub", new_log)
            dest = os.path.join(tmp, "dl.bin")
            script = "\n".join([
                '$ErrorActionPreference = "Stop"',
                "function Say([string]$m) { }",
                funcs[0],
                funcs[1],
                "$script:CurlRetryAll = $null",
                "$script:Curl = " + _pq(old_stub),
                "if (Test-CurlRetryAllErrors) "
                "{ throw 'old curl 7.68.0 got the retry-all-errors gate = true' }",
                "$code = Invoke-CurlDownload -Url 'https://example.invalid/x.zip' "
                "-DestFile " + _pq(dest),
                "if ($code -ne 0) { throw ('stub curl failed: ' + $code) }",
                "$log1 = Get-Content -Raw " + _pq(old_log),
                "if ($log1 -match '--retry-all-errors') "
                "{ throw ('old curl call carried --retry-all-errors: ' + $log1) }",
                "if ($log1 -notmatch '--retry 5') "
                "{ throw ('old curl call lost plain --retry: ' + $log1) }",
                "$script:CurlRetryAll = $null",
                "$script:Curl = " + _pq(new_stub),
                "if (-not (Test-CurlRetryAllErrors)) "
                "{ throw 'curl 8.5.0 got the retry-all-errors gate = false' }",
                "$code = Invoke-CurlDownload -Url 'https://example.invalid/x.zip' "
                "-DestFile " + _pq(dest),
                "if ($code -ne 0) { throw ('stub curl failed (new): ' + $code) }",
                "$log2 = Get-Content -Raw " + _pq(new_log),
                "if ($log2 -notmatch '--retry-all-errors') "
                "{ throw ('curl 8.5.0 call lacks --retry-all-errors: ' + $log2) }",
                "Write-Output 'pwsh-curlgate-ok'",
            ]) + "\n"
            proc = subprocess.run(
                [pwsh, "-NoProfile", "-NonInteractive", "-Command", script],
                capture_output=True, text=True, timeout=180,
                env=_bash_env(tmp))
            if proc.returncode != 0 or "pwsh-curlgate-ok" not in proc.stdout:
                fail("real curl retry gate misbehaves under pwsh [%s]: rc=%d "
                     "out=%s err=%s" % (label, proc.returncode,
                                        proc.stdout[-500:],
                                        proc.stderr[-500:]))
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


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


def t_exif_mirror_fallback(fail):
    """#331: windows.sh promised 'BR mirror first + default fallback, like
    win-setup.ps1' but only read urls[0]. Static: no single-URL lookup and the
    exiftool block goes through download_mirrors. Behavior: the REAL bash
    helpers run against a temp manifest with a failing first URL and a good
    second one (stub curl), proving the fallback tries the next mirror and
    that all-mirrors-failing returns non-zero."""
    try:
        src = _load(WINDOWS_SH)
    except OSError as exc:
        fail("cannot read windows.sh: %s" % exc)
        return
    if '["urls"][0]' in src or "['urls'][0]" in src:
        fail("windows.sh still downloads only urls[0] (the promised mirror "
             "fallback does not exist)")
    if "download_mirrors" not in src or "tool_urls" not in src:
        fail("windows.sh lacks tool_urls/download_mirrors (manifest mirror "
             "fallback for exiftool/ffmpeg)")
    bash = _bash_exe()
    if bash is None:
        print("SKIP: t_exif_mirror_fallback behavior (no bash on this host)")
        return
    block = _bash_block()
    if block is None:
        fail("windows.sh integrity-helper block markers missing")
        return
    tmp = tempfile.mkdtemp(prefix="winsetup-mirror-")
    try:
        man = os.path.join(tmp, "tools.json")
        with open(man, "w", encoding="utf-8") as fh:
            json.dump({"tools": [{
                "name": "t", "file": "exiftool.zip", "version": "test",
                "urls": ["https://mirror.invalid/first.zip",
                         "https://mirror.invalid/second.zip"],
                "sha256": "0" * 64, "size": 7}]}, fh)
        good = os.path.join(tmp, "good.bin")
        with open(good, "wb") as fh:
            fh.write(b"payload")
        dest = os.path.join(tmp, "out.zip")
        log = os.path.join(tmp, "curl.log")

        def run_case(fail_all, out_path):
            curl_fn = (
                'curl() { _o=""; _u=""; while [ $# -gt 0 ]; do case "$1" in '
                '-o) _o="$2"; shift 2;; *) _u="$1"; shift;; esac; done; '
                'echo "$_u" >>"$CURL_LOG"; %s cp "$GOOD" "$_o"; return 0; }'
                % ("return 22;" if fail_all
                   else 'case "$_u" in *first.zip) return 22;; esac;'))
            script = "\n".join([
                "set -u",
                'TOOLS_JSON="%s"' % _sh(man),
                "say() { :; }",
                block,
                'GOOD="%s"; CURL_LOG="%s"' % (_sh(good), _sh(log)),
                curl_fn,
                'URLS="$(tool_urls exiftool.zip | tr "\\n" ",")"',
                'echo "URLS:$URLS"',
                'if download_mirrors "%s" exiftool.zip 5; then echo MIRROR-OK; '
                'else echo MIRROR-FAIL; fi' % _sh(out_path),
            ]) + "\n"
            return subprocess.run([bash, "-c", script], capture_output=True,
                                  text=True, timeout=120, env=_bash_env(tmp))

        proc = run_case(False, dest)
        out = proc.stdout or ""
        if "MIRROR-OK" not in out:
            fail("real download_mirrors did not fall back to the second "
                 "mirror: rc=%d out=%r err=%r"
                 % (proc.returncode, out[-400:], (proc.stderr or "")[-400:]))
        want_urls = ("URLS:https://mirror.invalid/first.zip,"
                     "https://mirror.invalid/second.zip,")
        if want_urls not in out:
            fail("tool_urls must list every manifest URL in order: out=%r"
                 % out[-300:])
        try:
            with open(log, encoding="utf-8") as fh:
                logged = fh.read()
        except OSError:
            logged = ""
        if "first.zip" not in logged or "second.zip" not in logged:
            fail("mirror fallback must try the first URL, then the second: "
                 "log=%r" % logged)
        try:
            with open(dest, "rb") as fh:
                blob = fh.read()
        except OSError:
            blob = b""
        if blob != b"payload":
            fail("mirror fallback wrote the wrong payload: %r" % blob[:50])
        proc = run_case(True, os.path.join(tmp, "out2.zip"))
        if "MIRROR-FAIL" not in (proc.stdout or ""):
            fail("all mirrors failing must return non-zero: out=%r"
                 % (proc.stdout or "")[-300:])
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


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


def _pq(s):
    # PowerShell single-quoted literal (a ' inside becomes '').
    return "'" + s.replace("'", "''") + "'"


def t_get_portable_real(fail):
    """Run the REAL Get-Portable from win-setup.ps1 when pwsh exists
    (Windows CI); skip with a reason elsewhere (P13: skipUnless).

    The policy checks above only run a Python mirror (_policy_ok) plus
    substring checks for Get-Portable (issue #297): here the delivered
    PowerShell function itself runs against fixtures, with a stubbed
    Invoke-CurlDownload (a mirror dir on disk, no network): a verified
    cache must be reused without downloading, a corrupt/truncated cache
    must be deleted and redownloaded, mirror failover must try the next
    URL, and all-mirrors-failed must throw.
    """
    pwsh = shutil.which("pwsh") or shutil.which("powershell")
    if not pwsh:
        print("SKIP: t_get_portable_real (no pwsh on PATH; "
              "bash + policy tests cover the same fixtures on this OS)")
        return
    for path in (PS1_ORGANIZE, PS1_CONVERT):
        label = _label(path)
        try:
            src = _load(path)
        except OSError as exc:
            fail("cannot read %s: %s" % (path, exc))
            continue
        m = re.search(r"# --- integrity helpers \(BEGIN(.*?)"
                      r"# --- integrity helpers \(END", src, re.S)
        if not m:
            fail("%s win-setup.ps1 integrity-helper block markers missing "
                 "(Get-Portable test)" % label)
            continue
        integrity = m.group(1)
        integrity = integrity.split("\n", 1)[1] if "\n" in integrity else ""
        gp = src.find("function Get-Portable")
        nxt = src.find("\nfunction ", gp + 1) if gp >= 0 else -1
        if gp < 0 or nxt <= gp:
            fail("%s win-setup.ps1: cannot extract Get-Portable" % label)
            continue
        get_portable = src[gp:nxt]
        tmp = tempfile.mkdtemp(prefix="winsetup-portable-")
        if os.name != "nt" and "\\" in tmp:
            print("SKIP: t_get_portable_real[%s] (backslash TMPDIR on "
                  "non-Windows pwsh)" % label)
            shutil.rmtree(tmp, ignore_errors=True)
            continue
        try:
            good, trunc, wrong = _fixtures(tmp)
            with open(good, "rb") as fh:
                good_blob = fh.read()
            pin_sha = hashlib.sha256(good_blob).hexdigest()
            pin_size = len(good_blob)
            mirror = os.path.join(tmp, "mirror")
            os.makedirs(mirror)
            shutil.copyfile(good, os.path.join(mirror, "good-pkg.zip"))
            good_url = "https://example.invalid/good-pkg.zip"
            bad_url = "https://example.invalid/no-such.zip"
            script = "\n".join([
                '$ErrorActionPreference = "Stop"',
                "function Say([string]$m) { Write-Host (\"say: \" + $m) }",
                integrity,
                get_portable,
                "$script:MirrorDir = " + _pq(mirror),
                "$script:Downloads = @()",
                "function Invoke-CurlDownload {",
                "    param([string]$Url, [string]$DestFile)",
                "    $script:Downloads += $Url",
                "    $leaf = $Url.Substring($Url.LastIndexOf('/') + 1)",
                "    $src = Join-Path $script:MirrorDir $leaf",
                "    if (Test-Path $src) "
                "{ Copy-Item -Force $src $DestFile; return 0 }",
                "    return 1",
                "}",
                "$goodSha = " + _pq(pin_sha),
                "$goodSize = %d" % pin_size,
                "$goodUrl = " + _pq(good_url),
                "$badUrl = " + _pq(bad_url),
                "$dest1 = " + _pq(os.path.join(tmp, "d1.zip")),
                "$dest2 = " + _pq(os.path.join(tmp, "d2.zip")),
                "$dest3 = " + _pq(os.path.join(tmp, "d3.zip")),
                "$dest4 = " + _pq(os.path.join(tmp, "d4.zip")),
                "$dest5 = " + _pq(os.path.join(tmp, "d5.zip")),
                # case 1: intact cache is reused, downloader never called
                "Copy-Item -Force " + _pq(good) + " $dest1",
                "Get-Portable @($goodUrl) $dest1 $goodSha $goodSize",
                "if ($script:Downloads.Count -ne 0) "
                "{ throw (\"case1: verified cache was redownloaded\") }",
                # case 2: corrupt cache is deleted and redownloaded
                "Copy-Item -Force " + _pq(wrong) + " $dest2",
                "Get-Portable @($goodUrl) $dest2 $goodSha $goodSize",
                "if ($script:Downloads.Count -ne 1) "
                "{ throw (\"case2: corrupt cache was not redownloaded\") }",
                "$r = Test-FileIntegrity -Path $dest2 "
                "-Sha256 $goodSha -Size $goodSize",
                "if ($r) { throw (\"case2: redownloaded file is bad: \" + $r) }",
                # case 3: first mirror fails, failover tries the next URL
                "Get-Portable @($badUrl, $goodUrl) $dest3 $goodSha $goodSize",
                "if ($script:Downloads.Count -ne 3) "
                "{ throw (\"case3: failover did not try both mirrors\") }",
                "$r = Test-FileIntegrity -Path $dest3 "
                "-Sha256 $goodSha -Size $goodSize",
                "if ($r) { throw (\"case3: failover file is bad: \" + $r) }",
                # case 4: every mirror fails -> throw, nothing usable left
                "$threw = $false",
                "try { Get-Portable @($badUrl) $dest4 $goodSha $goodSize } "
                "catch { $threw = $true; "
                "if (\"$_\" -notmatch \"download failed\") "
                "{ throw (\"case4: wrong error: \" + $_) } }",
                "if (-not $threw) "
                "{ throw \"case4: all-failed mirrors did not throw\" }",
                # case 5: truncated (>1MB) cache is refused, not reused
                "Copy-Item -Force " + _pq(trunc) + " $dest5",
                "Get-Portable @($goodUrl) $dest5 $goodSha $goodSize",
                "$r = Test-FileIntegrity -Path $dest5 "
                "-Sha256 $goodSha -Size $goodSize",
                "if ($r) { throw (\"case5: truncated cache survived: \" + $r) }",
                "Write-Host \"pwsh-getportable-ok\"",
            ]) + "\n"
            proc = subprocess.run(
                [pwsh, "-NoProfile", "-NonInteractive", "-Command", script],
                capture_output=True, text=True, timeout=180,
                env=_bash_env(tmp))
            if proc.returncode != 0 or "pwsh-getportable-ok" not in proc.stdout:
                fail("real Get-Portable misbehaves under pwsh [%s]: rc=%d "
                     "out=%s err=%s" % (label, proc.returncode,
                                        proc.stdout[-500:],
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
    t_curl_compat(fail)
    t_curl_retry_gate_real(fail)
    t_ps1_enforcement(fail)
    t_sh_enforcement(fail)
    t_exif_mirror_fallback(fail)
    t_policy_fixtures(fail)
    t_verify_fn_real(fail)
    t_pwsh_real(fail)
    t_get_portable_real(fail)
    return failures


def main():
    failures = run_all()
    for f in failures:
        print("FAIL: " + f)
    print("test_win_setup_integrity: %d failure(s)" % len(failures))
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
