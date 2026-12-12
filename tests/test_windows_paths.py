#!/usr/bin/env python3
"""Windows library-layout tests (issue #119).

The user's library lives at `C:\\Users\\...\\Pictures\\Takeout` and
`C:\\Users\\...\\Pictures\\iCloud Photos\\Photos`. These tests pin that the
shared code handles that layout: directory names with spaces, mixed path
separators (backslash vs `/`), nested Takeout albums (locale folder
`Google Fotos`, `Photos from <year>`) with `.supplemental-metadata.json`
sidecars, and flat iCloud Photos folders with same-stem HEIC+MOV pairs.

SYNTHETIC fixtures only, in a temp dir. Only the directory LAYOUT is mimicked;
no tools are needed and nothing here touches real content (format, never data).
Runs on every OS: the separator assertions that are Windows-only are skipped
elsewhere with a reason.
Run: python3 -I tests/test_windows_paths.py   (exit 0 = pass)
Also runs inside tests/check_repo.py (repo consistency, CI).
"""
import os
import shutil
import sys
import tempfile
import time
import unittest.mock as mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "shared"))
sys.path.insert(0, os.path.join(ROOT, "plugins", "media-sensitive", "skills",
                                "media-sensitive", "scripts"))
import medialib as ml  # noqa: E402
import scan as sens_scan  # noqa: E402
import fetch_models as sens_fm  # noqa: E402


def _w(path, data=b"x" * 200):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as fh:
        fh.write(data)


def _old(path, minutes=60):
    t = time.time() - minutes * 60
    os.utime(path, (t, t))


def _roots(tmp):
    """The two real-world root layouts (synthetic): Takeout albums + iCloud Photos."""
    takeout = os.path.join(tmp, "Takeout", "Google Fotos", "Photos from 2023")
    photo = os.path.join(takeout, "PXL_20230607_101530.jpg")
    _w(photo)
    _w(photo + ".supplemental-metadata.json",
       b'{"photoTakenTime": {"timestamp": "1686126330"}}')
    _old(photo)
    _old(photo + ".supplemental-metadata.json")
    icloud = os.path.join(tmp, "iCloud Photos", "Photos")
    still = os.path.join(icloud, "IMG_0001.HEIC")
    movie = os.path.join(icloud, "IMG_0001.MOV")
    _w(still)
    _w(movie)
    _old(still)
    _old(movie)
    return takeout, icloud


def t_takeout_layout(fail, tmp):
    takeout, _ = _roots(tmp)
    found = set()
    for d, _dn, fs in os.walk(os.path.join(tmp, "Takeout")):
        for f in fs:
            found.add(os.path.relpath(os.path.join(d, f), tmp))
    photo = os.path.join("Takeout", "Google Fotos", "Photos from 2023",
                          "PXL_20230607_101530.jpg")
    if photo + ".supplemental-metadata.json" not in found or photo not in found:
        fail("takeout layout: photo + .json sidecar must be found through spaces: %r" % (sorted(found),))
    if " " not in photo:
        fail("test setup: fixture must contain a space (iCloud Photos)")
    c = ml.SharedCache(os.path.join(tmp, "c.sqlite3"))
    p = os.path.join(tmp, photo)
    h = ml.sha256_cached(c, p)
    if ml.sha256_cached(c, p) != h or c.hits("sha256") != 1:
        fail("takeout layout: cache must hit through a path with spaces")
    if ml.unit_skip_reason([p, p + ".supplemental-metadata.json"], min_age_s=60) is not None:
        fail("takeout layout: an aged photo + sidecar unit must not wait")
    c.close()


def t_icloud_pairs(fail, tmp):
    _, icloud = _roots(tmp)
    names = sorted(os.listdir(icloud))
    if names != ["IMG_0001.HEIC", "IMG_0001.MOV"]:
        fail("icloud layout: flat Photos dir must list both pair members: %r" % (names,))
    stems = {}
    for n in names:
        stems.setdefault(os.path.splitext(n)[0], []).append(n)
    pair = stems.get("IMG_0001")
    if pair != ["IMG_0001.HEIC", "IMG_0001.MOV"]:
        fail("icloud layout: same-stem HEIC+MOV must pair into one unit: %r" % (stems,))
    c = ml.SharedCache(os.path.join(tmp, "c.sqlite3"))
    for n in pair:
        ml.sha256_cached(c, os.path.join(icloud, n))
    if c.get(os.path.join(icloud, pair[0]), "sha256") is None:
        fail("icloud layout: cache must key the HEIC through the spaced dir")
    c.close()


def t_separators(fail, tmp):
    takeout, _ = _roots(tmp)
    photo = os.path.join(takeout, "PXL_20230607_101530.jpg")
    slashy = photo.replace(os.sep, "/")
    if os.path.realpath(photo) != os.path.realpath(slashy):
        fail("separators: os.path.join and /-joined spellings must resolve together")
    c = ml.SharedCache(os.path.join(tmp, "c.sqlite3"))
    h = ml.sha256_cached(c, photo)
    if ml.sha256_cached(c, slashy) != h or c.hits("sha256") != 1:
        fail("separators: cache must hit across spelling variants (realpath keying)")
    c.close()
    if os.name != "nt":
        print("skip backslash spelling (Windows-only separator)")
        return
    back = photo.replace(os.sep, "\\")
    if os.path.realpath(back) != os.path.realpath(photo):
        fail("separators: backslash spelling must resolve to the same file")
    c = ml.SharedCache(os.path.join(tmp, "c2.sqlite3"))
    h = ml.sha256_cached(c, photo)
    if ml.sha256_cached(c, back) != h:
        fail("separators: cache must hit for the backslash spelling too")
    c.close()


def t_venv_python_path(fail, tmp):
    """The doctor venv's interpreter: Scripts/python.exe on Windows, bin/python elsewhere."""
    with mock.patch.object(os, "name", "nt"):
        got = sens_scan._doctor_venv_python(os.path.join(tmp, "cache"))
    if not got.replace("\\", "/").endswith("venv/Scripts/python.exe"):
        fail("venv python on Windows must be venv/Scripts/python.exe, got %r" % (got,))
    with mock.patch.object(os, "name", "posix"):
        got = sens_scan._doctor_venv_python(os.path.join(tmp, "cache"))
    if not got.replace("\\", "/").endswith("venv/bin/python"):
        fail("venv python on POSIX must stay venv/bin/python, got %r" % (got,))


def t_fetch_models_dir(fail, tmp):
    """fetch_models default dir: %LOCALAPPDATA% on native Windows (no ~/.cache
    there); $XDG_CACHE_HOME still wins when set (CI redirects with it);
    POSIX behaviour unchanged."""
    prev_xdg = os.environ.get("XDG_CACHE_HOME")
    try:
        os.environ.pop("XDG_CACHE_HOME", None)
        fake_local = os.path.join(tmp, "LocalApp")
        with mock.patch.object(sys, "platform", "win32"):
            with mock.patch.dict(os.environ, {"LOCALAPPDATA": fake_local}):
                got = sens_fm.default_models_dir()
        if got != os.path.join(fake_local, "media-sensitive", "models"):
            fail("fetch_models dir on win32 must be %%LOCALAPPDATA%%/media-sensitive/models, got %r" % (got,))
        with mock.patch.object(sys, "platform", "win32"):
            with mock.patch.dict(os.environ, {"XDG_CACHE_HOME": os.path.join(tmp, "xdg2")}):
                got = sens_fm.default_models_dir()
        if got != os.path.join(tmp, "xdg2", "media-sensitive", "models"):
            fail("XDG_CACHE_HOME must win over LOCALAPPDATA on win32, got %r" % (got,))
        with mock.patch.object(sys, "platform", "linux"):
            got = sens_fm.default_models_dir()
        if got != os.path.join(os.path.expanduser("~"), ".cache", "media-sensitive", "models"):
            fail("fetch_models dir on POSIX must stay ~/.cache-based, got %r" % (got,))
    finally:
        if prev_xdg is None:
            os.environ.pop("XDG_CACHE_HOME", None)
        else:
            os.environ["XDG_CACHE_HOME"] = prev_xdg


def run_all():
    """Run every check; return a list of failure messages (like test_doctor)."""
    failures = []

    def fail(msg):
        failures.append("test_windows_paths: " + msg)

    tmp = tempfile.mkdtemp(prefix="win-paths-test-")
    prev_xdg = os.environ.get("XDG_CACHE_HOME")
    os.environ["XDG_CACHE_HOME"] = os.path.join(tmp, "xdg")  # P7: never the real user cache
    try:
        t_takeout_layout(fail, tmp)
        t_icloud_pairs(fail, tmp)
        t_separators(fail, tmp)
        t_venv_python_path(fail, tmp)
        t_fetch_models_dir(fail, tmp)
    finally:
        if prev_xdg is None:
            del os.environ["XDG_CACHE_HOME"]
        else:
            os.environ["XDG_CACHE_HOME"] = prev_xdg
        shutil.rmtree(tmp, ignore_errors=True)
    return failures


def main():
    failures = run_all()
    for f in failures:
        print("FAIL: " + f)
    print("test_windows_paths: %d failure(s)" % len(failures))
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
