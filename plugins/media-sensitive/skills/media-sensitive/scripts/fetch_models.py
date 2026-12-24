#!/usr/bin/env python3
"""Download and verify the pinned models for media-sensitive (the ONLY step that uses the network).

Usage:
  fetch_models.py [--models-dir DIR] [--manifest models.json] [--only NAME ...]
                  [--yes] [--offline] [--allow-unpinned] [--list] [--verify]

  (no flags)         download the default models (detector + second opinion) after showing
                     licences/sizes and asking for confirmation
  --yes              skip the question (use only after the user agreed)
  --offline          never touch the network; only verify what is already cached
  --verify           verify cached files against their pinned SHA-256 and exit
  --progress on|off  stderr download progress (default: on): per-model
                     `fetch: [i/N] name` plus throttled byte counters;
                     stdout is identical either way
  --list             show the manifest and the cache state, plus which GPU
                     execution providers this interpreter can use (S-GPU #182;
                     informational; CPU uses int8, GPU uses the pinned fp32
                     second opinion: fetch it with --only adamcodd-vit-fp32)
  --allow-unpinned   also accept entries without a published SHA-256 (prints a warning)
  --models-dir DIR   default: $XDG_CACHE_HOME/media-sensitive/models, or
                     ~/Library/Caches/media-sensitive/models on macOS,
                     %LOCALAPPDATA%/media-sensitive/models on native Windows,
                     or ~/.cache/... elsewhere (100% stdlib: runs on `py` with no bash/WSL)

Weights are never stored in the repo. A file whose SHA-256 differs from the pin is deleted and
refused. Entries with status "planned" are not downloadable yet.
Exit code: 0 ok, 1 refused/failed, 2 usage.
"""
import argparse
import hashlib
import json
import os
import sys
import time
import urllib.parse
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import medialib as ml  # noqa: E402
DEFAULT_MANIFEST = os.path.join(HERE, "models.json")
ALLOWED_SCHEMES = ("https", "file")  # file:// exists for offline tests with local fake models


def default_models_dir():
    xdg = os.environ.get("XDG_CACHE_HOME")
    if xdg:
        base = xdg
    elif sys.platform == "darwin":
        base = os.path.join(os.path.expanduser("~"), "Library", "Caches")
    elif sys.platform == "win32":
        # Native Windows (no bash/WSL): the per-user cache root is %LOCALAPPDATA%,
        # not ~/.cache (which has no meaning there). $XDG_CACHE_HOME still wins
        # when set (CI redirects the cache with it).
        base = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
    else:
        base = os.path.join(os.path.expanduser("~"), ".cache")
    return os.path.join(base, "media-sensitive", "models")


def load_manifest(path=DEFAULT_MANIFEST):
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)["models"]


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
    return verify_file(model_path(models_dir, entry), entry.get("sha256"), entry.get("size"))


def _create_temp(dest):
    """Create an exclusive hidden temp next to `dest`; never follows or reuses a link."""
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
    raise OSError("could not create a unique temporary download file in %s" % parent)


def download(url, dest, sha256, size=None, progress=None):
    """Stream to an exclusive hidden temp, verify, then rename. Raises ValueError on
    any mismatch. progress(done_bytes, total_bytes_or_None) fires after every chunk
    (the caller throttles); totals are unknown only for unpinned sizes."""
    scheme = urllib.parse.urlparse(url).scheme
    if scheme not in ALLOWED_SCHEMES:
        raise ValueError("refusing URL scheme %r" % scheme)
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    # Refuse a pre-planted/legacy predictable part path (file or symlink) fail-closed:
    # the new download never uses or removes it.
    legacy = dest + ".part"
    if os.path.lexists(legacy):
        raise ValueError("temporary download path already exists (refusing to reuse it): %s" % legacy)
    h = hashlib.sha256()
    total = 0
    tmp = None
    fd = None
    req = urllib.request.Request(url, headers={"User-Agent": "media-sensitive-fetch"})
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
                    if progress is not None:
                        progress(total, size)
        if size is not None and total != size:
            raise ValueError("size %d != pinned %d" % (total, size))
        if sha256 and h.hexdigest() != sha256:
            raise ValueError("SHA-256 mismatch (got %s, pinned %s)" % (h.hexdigest(), sha256))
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
                sys.exit("unknown model %r (known: %s)" % (n, ", ".join(sorted(names))))
        return [m for m in models if m["name"] in only]
    return [m for m in models if m.get("default")]


def main(argv=None):
    ml.fix_stdio()
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter,
                                 allow_abbrev=False)  # #287
    ap.add_argument("--models-dir")
    ap.add_argument("--manifest", default=DEFAULT_MANIFEST)
    ap.add_argument("--only", nargs="+")
    ap.add_argument("--yes", action="store_true")
    ap.add_argument("--offline", action="store_true")
    ap.add_argument("--allow-unpinned", action="store_true")
    ap.add_argument("--list", action="store_true")
    ap.add_argument("--verify", action="store_true")
    ap.add_argument("--progress", choices=("on", "off"), default="on",
                    help="stderr download progress (default: on); stdout identical either way")
    a = ap.parse_args(argv)
    show = a.progress == "on"
    mdir = a.models_dir or default_models_dir()
    models = load_manifest(a.manifest)

    if a.list:
        print("models dir: %s" % mdir)
        for m in models:
            ok, why = cached_ok(mdir, m) if m.get("sha256") else (False, "unpinned")
            print("  %-26s %-15s %-8s %-12s %s | cache: %s" % (
                m["name"], m["role"], m.get("status", "ready"), fmt_size(m.get("size")),
                m["licence"].split(" (")[0], "ok" if ok else why))
        # S-GPU (#182): --list also reports which GPU backends this interpreter
        # can use (no network, informational only; installing a GPU wheel
        # always needs consent). CPU uses int8, GPU uses the pinned fp32 ViT.
        try:
            import onnxruntime as _ort
            print("gpu providers visible here: %s" % ",".join(_ort.get_available_providers()))
        except ImportError:
            print("gpu providers visible here: onnxruntime not installed (CPU scan needs it first)")
        print("gpu installs (opt-in, never required): CUDA = pip install onnxruntime-gpu==PIN "
              "(PIN = onnxruntime pin for your Python; needs the NVIDIA driver); "
              "Windows DirectML = win-setup.ps1 -Gpu DirectML; macOS CoreML = in the "
              "onnxruntime wheel already. See check_prereqs.sh --json (gpu-* rows).")
        return 0

    chosen = select(models, a.only)
    if a.verify or a.offline:
        bad = 0
        for m in chosen:
            ok, why = cached_ok(mdir, m)
            print("%-26s %s" % (m["name"], "ok" if ok else "NOT READY: " + why))
            bad += 0 if ok else 1
        if bad:
            if any(m.get("export") for m in chosen):
                print("Export-only entries are produced locally: after user consent run "
                      "python3 -I scripts/export_graded_models.py --only NAME --yes")
            print("Missing/invalid models. Run without --offline to download them "
                  "(ask the user first): python3 -I %s" % os.path.abspath(__file__))
        return 1 if bad else 0

    todo = []
    for m in chosen:
        if m.get("status", "ready") != "ready":
            print("REFUSED %s: status %r - not usable yet (%s)" % (m["name"], m.get("status"), m["disclosure"]))
            return 1
        if not m.get("sha256"):
            if not a.allow_unpinned:
                print("REFUSED %s: no published SHA-256. Pass --allow-unpinned only if you accept "
                      "an unverified file." % m["name"])
                return 1
            print("WARNING %s: downloading WITHOUT integrity pin (--allow-unpinned)" % m["name"], file=sys.stderr)
        ok, _ = cached_ok(mdir, m) if m.get("sha256") else (False, "")
        if ok:
            continue
        if not m.get("urls"):
            if m.get("export"):
                print("REFUSED %s: no hosted ONNX; export it locally from the pinned "
                      "safetensors with scripts/export_graded_models.py (after consent)"
                      % m["name"])
            else:
                print("REFUSED %s: no download URL" % m["name"])
            return 1
        todo.append(m)
    if not todo:
        print("All selected models are already cached and verified in %s" % mdir)
        return 0

    print("Models to download into %s:" % mdir)
    for m in todo:
        print("\n- %s (%s, %s)\n  licence: %s\n  %s\n  from: %s" % (
            m["name"], m["role"], fmt_size(m.get("size")), m["licence"], m["disclosure"], m["urls"][0]))
    if not a.yes:
        if not sys.stdin.isatty():
            print("\nNot a terminal and --yes not given: nothing downloaded. Ask the user, then rerun with --yes.")
            return 1
        if input("\nDownload these files? [y/N] ").strip().lower() not in ("y", "yes", "s", "sim"):
            print("Cancelled.")
            return 1
    for mi, m in enumerate(todo, 1):
        dest = model_path(mdir, m)
        last = None
        _emit(show, "media-sensitive: fetch: [%d/%d] %s" % (mi, len(todo), m["name"]))
        for url in m["urls"]:
            try:
                print("downloading %s ..." % m["name"])
                download(url, dest, m.get("sha256"), m.get("size"), _throttled(m, show))
                last = None
                break
            except (ValueError, OSError) as exc:
                last = "%s: %s" % (url, exc)
        if last:
            print("FAILED %s: %s" % (m["name"], last))
            return 1
        _emit(show, "media-sensitive: fetch: %s: %.1f MB" % (m["name"], os.path.getsize(dest) / 1e6))
        print("verified %s" % m["name"])
    return 0


def _throttled(entry, show):
    """A download() progress callback: stderr `fetch: <name>: X/Y MB` lines at
    most every 2 s (plus the final 100 % line from main). Model names are manifest
    names, never user paths."""
    name = entry["name"]
    last = [0.0]

    def cb(done, total):
        if not show or os.environ.get("MEDIA_QUIET"):
            return
        now = time.monotonic()
        if total is not None and done >= total:
            pass  # final line always prints, even inside the throttle window
        elif now - last[0] < 2.0:
            return
        last[0] = now
        if total is None:
            _emit(True, "media-sensitive: fetch: %s: %.1f MB" % (name, done / 1e6))
        else:
            _emit(True, "media-sensitive: fetch: %s: %.1f/%.1f MB" % (name, done / 1e6, total / 1e6))

    return cb


def _emit(show, msg):
    """One stderr progress line. stdout (licence prompts, verified lines) is
    untouched, so `--progress on` and `off` download byte-identical files."""
    if show and not os.environ.get("MEDIA_QUIET"):
        try:
            sys.stderr.write(msg + "\n")
            sys.stderr.flush()
        except (OSError, ValueError):
            pass


if __name__ == "__main__":
    sys.exit(main())
