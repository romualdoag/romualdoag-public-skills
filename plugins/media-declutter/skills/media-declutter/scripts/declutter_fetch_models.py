#!/usr/bin/env python3
"""Download and verify the pinned media-declutter bakeoff models (opt-in only).

Usage:
  declutter_fetch_models.py [--models-dir DIR] [--manifest FILE]
                            [--only NAME ...] [--yes] [--offline] [--list]
                            [--verify]

This is the ONLY media-declutter script that uses the network, and only for
explicit model downloads after the owner sees each licence/size and consents
(--yes or an interactive y).  The read-only scan never imports or calls it.

Adapted from the verified download/verify flow of the media-sensitive fetcher:
weights are never bundled in the repo; downloads stream to an exclusive hidden
temp file, are checked for exact size and SHA-256, then atomically renamed.
Entries without a pinned SHA-256 or with status != ready are refused.  No
default model is selected when no --only is given (bakeoff is opt-in).

Default cache: $XDG_CACHE_HOME/media-declutter/models (or the platform cache
dir under media-declutter/models).

Exit codes: 0 ok, 1 refused/failed, 2 usage error.
"""
import argparse
import hashlib
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import medialib as ml  # noqa: E402

DEFAULT_MANIFEST = os.path.join(HERE, "declutter_bakeoff_models.json")
ALLOWED_SCHEMES = ("https", "file")  # file:// is for offline tests only


def default_models_dir():
    xdg = os.environ.get("XDG_CACHE_HOME")
    if xdg:
        base = xdg
    elif sys.platform == "darwin":
        base = os.path.join(os.path.expanduser("~"), "Library", "Caches")
    elif sys.platform == "win32":
        base = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
    else:
        base = os.path.join(os.path.expanduser("~"), ".cache")
    return os.path.join(base, "media-declutter", "models")


def load_manifest(path=DEFAULT_MANIFEST):
    with open(path, encoding="utf-8") as fh:
        data = json.load(fh)
    models = data.get("models")
    if not isinstance(models, list):
        raise ValueError("manifest has no models list")
    return models


def model_path(models_dir, entry):
    return os.path.join(models_dir, entry["name"], entry["filename"])


def sha256_file(path, chunk=1 << 20):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(chunk), b""):
            h.update(block)
    return h.hexdigest()


def verify_file(path, sha256, size=None):
    """Return (ok, reason). A missing pin is never ok."""
    if not sha256:
        return False, "no pinned SHA-256"
    if not os.path.isfile(path):
        return False, "file missing"
    if size is not None and os.path.getsize(path) != size:
        return False, "size %d != pinned %d" % (os.path.getsize(path), size)
    got = sha256_file(path)
    if got != sha256:
        return False, "SHA-256 mismatch (got %s)" % got
    return True, "ok"


def cached_ok(models_dir, entry):
    return verify_file(model_path(models_dir, entry), entry.get("sha256"),
                       entry.get("size"))


def _create_temp(dest):
    parent = os.path.dirname(dest) or "."
    base = os.path.basename(dest)
    flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    if hasattr(os, "O_BINARY"):
        flags |= os.O_BINARY
    for _ in range(32):
        tmp = os.path.join(parent, ".%s.%s.part" % (base, os.urandom(8).hex()))
        try:
            fd = os.open(tmp, flags, 0o600)
            return tmp, fd
        except FileExistsError:
            continue
    raise OSError("could not create a unique temp file in %s" % parent)


def download(url, dest, sha256, size=None):
    """Stream to an exclusive temp, verify size+SHA-256, then rename.

    Imports urllib lazily inside the function so importing this module for
    verification never pulls a network library into the process.
    """
    import urllib.parse
    import urllib.request
    scheme = urllib.parse.urlparse(url).scheme
    if scheme not in ALLOWED_SCHEMES:
        raise ValueError("refusing URL scheme %r" % scheme)
    if not sha256:
        raise ValueError("refusing an unpinned download (no SHA-256)")
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    legacy = dest + ".part"
    if os.path.lexists(legacy):
        raise ValueError("temporary download path already exists: %s" % legacy)
    h = hashlib.sha256()
    total = 0
    tmp = None
    fd = None
    req = urllib.request.Request(url, headers={"User-Agent": "media-declutter-fetch"})
    try:
        tmp, fd = _create_temp(dest)
        with os.fdopen(fd, "wb") as out:
            fd = None
            with urllib.request.urlopen(req, timeout=60) as resp:
                for block in iter(lambda: resp.read(1 << 20), b""):
                    total += len(block)
                    if size is not None and total > size:
                        raise ValueError("download exceeds pinned size %d bytes" % size)
                    h.update(block)
                    out.write(block)
        if size is not None and total != size:
            raise ValueError("size %d != pinned %d" % (total, size))
        if h.hexdigest() != sha256:
            raise ValueError("SHA-256 mismatch (got %s, pinned %s)"
                             % (h.hexdigest(), sha256))
        os.replace(tmp, dest)
        tmp = None
    except Exception:
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass
        if tmp is not None:
            try:
                os.unlink(tmp)
            except OSError:
                pass
        raise


def fmt_size(n):
    return "unknown size" if n is None else "%.1f MB" % (n / 1e6)


def select(models, only):
    if only:
        names = {m["name"] for m in models}
        for n in only:
            if n not in names:
                sys.exit("unknown model %r (known: %s)"
                         % (n, ", ".join(sorted(names))))
        return [m for m in models if m["name"] in only]
    return [m for m in models if m.get("default")]


def build_parser():
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter,
        allow_abbrev=False)
    ap.add_argument("--models-dir")
    ap.add_argument("--manifest", default=DEFAULT_MANIFEST)
    ap.add_argument("--only", nargs="+")
    ap.add_argument("--yes", action="store_true",
                    help="skip the confirmation question (only after the user agreed)")
    ap.add_argument("--offline", action="store_true",
                    help="never touch the network; verify what is already cached")
    ap.add_argument("--list", action="store_true")
    ap.add_argument("--verify", action="store_true")
    return ap


def main(argv=None):
    ml.fix_stdio()
    ap = build_parser()
    a = ap.parse_args(argv)
    mdir = a.models_dir or default_models_dir()
    try:
        models = load_manifest(a.manifest)
    except (OSError, ValueError) as exc:
        sys.exit("cannot read manifest: %s" % exc)

    if a.list:
        # Read the registry too (rejected entries) without importing network.
        rejected = []
        try:
            with open(a.manifest, encoding="utf-8") as fh:
                data = json.load(fh)
            rejected = data.get("rejected") or []
        except (OSError, ValueError):
            rejected = []
        print("models dir: %s" % mdir)
        for m in models:
            ok, why = cached_ok(mdir, m) if m.get("sha256") else (False, "unpinned")
            print("  %-26s %-13s %-8s %-9s %s | cache: %s" % (
                m["name"], m.get("role", ""), m.get("status", "ready"),
                fmt_size(m.get("size")), m.get("licence", "").split(" (")[0],
                "ok" if ok else why))
        for r in rejected:
            print("  %-26s %-13s %s | %s" % (
                r.get("name"), "rejected", r.get("licence", ""), r.get("reason", "")))
        return 0

    if not a.only:
        ap.error("--only NAME is required (bakeoff is opt-in; no default model)")
    chosen = select(models, a.only)

    if a.verify or a.offline:
        bad = 0
        for m in chosen:
            ok, why = cached_ok(mdir, m)
            print("%-26s %s" % (m["name"], "ok" if ok else "NOT READY: " + why))
            bad += 0 if ok else 1
        if bad:
            print("Missing/invalid models. Ask the user and rerun with the "
                  "matching --only ... --yes after showing licence/size.")
        return 1 if bad else 0

    todo = []
    for m in chosen:
        if m.get("status", "ready") != "ready":
            print("REFUSED %s: status %r (%s)"
                  % (m["name"], m.get("status"), m.get("disclosure", "")))
            return 1
        if not m.get("sha256") or not isinstance(m.get("size"), int):
            print("REFUSED %s: no pinned SHA-256/size" % m["name"])
            return 1
        if not m.get("urls"):
            print("REFUSED %s: no download URL" % m["name"])
            return 1
        ok, _why = cached_ok(mdir, m)
        if not ok:
            todo.append(m)
    if not todo:
        print("All selected models are already cached and verified in %s" % mdir)
        return 0

    print("Models to download into %s:" % mdir)
    for m in todo:
        print("\n- %s (%s, %s)\n  licence: %s\n  %s\n  from: %s" % (
            m["name"], m.get("role", ""), fmt_size(m.get("size")),
            m.get("licence", ""), m.get("disclosure", ""), m["urls"][0]))
    if not a.yes:
        if not sys.stdin.isatty():
            print("\nNot a terminal and --yes not given: nothing downloaded. "
                  "Show the licence/size to the owner, get consent, then rerun "
                  "with --yes.")
            return 1
        if input("\nDownload these files? [y/N] ").strip().lower() \
                not in ("y", "yes", "s", "sim"):
            print("Cancelled.")
            return 1
    for m in todo:
        dest = model_path(mdir, m)
        last = None
        for url in m["urls"]:
            try:
                print("downloading %s ..." % m["name"])
                download(url, dest, m["sha256"], m["size"])
                last = None
                break
            except (ValueError, OSError) as exc:
                last = "%s: %s" % (url, exc)
        if last:
            print("FAILED %s: %s" % (m["name"], last))
            return 1
        print("verified %s" % m["name"])
    return 0


if __name__ == "__main__":
    sys.exit(main())
