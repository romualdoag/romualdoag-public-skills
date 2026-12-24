#!/usr/bin/env python3
"""Reproducible ONNX export for graded/multi-class candidates without ONNX (#626).

Freepik/nsfw_image_detector (MIT, EVA02, 4 levels) and
LukeJacob2023/nsfw-image-detector (Apache-2.0, ViT-B, 5 classes) publish only
safetensors weights, so they cannot be fetched as ONNX. This script downloads
the pinned source config + safetensors AFTER showing the licence, source and
size and getting consent, verifies the pinned source SHA-256, exports a local
ONNX file into the media-sensitive model cache, verifies it against the pinned
export SHA-256/size and runs one synthetic onnxruntime sanity check.

The source weights and the exported ONNX never enter the repository; the
registry (`scripts/bakeoff_models.json`) stores the export recipe, source pins
and exported-file pins. Export must run in the pinned environment printed by
`--list` (same versions that produced the pinned hash); a different version is
refused before any download because it may not reproduce the pinned bytes.

Usage (from the skill folder):
  python3 -I scripts/export_graded_models.py --list
  python3 -I scripts/export_graded_models.py --only NAME --dry-run
  python3 -I scripts/export_graded_models.py --only NAME          # asks first
  python3 -I scripts/export_graded_models.py --only NAME --yes    # after consent
  python3 -I scripts/export_graded_models.py --only NAME --yes --models-dir DIR
  python3 -I scripts/export_graded_models.py --only NAME --source-file FILE \
      --config-file FILE                                          # offline re-export

Exit codes: 0 ok, 1 refused/failed (no consent, missing/wrong export env,
bad source/export pin, export error), 2 usage.
"""
import argparse
import json
import os
import platform
import shutil
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import fetch_models as fm  # noqa: E402
import medialib as ml  # noqa: E402

DEFAULT_REGISTRY = os.path.join(HERE, "bakeoff_models.json")
ENV_KEYS = ("platform", "python", "torch", "transformers", "timm",
            "safetensors", "onnx", "onnxruntime", "numpy")


class ExportError(Exception):
    """Refused/failed export (exit 1)."""


def load_entries(path=DEFAULT_REGISTRY):
    """Read the registry and return entries that carry an `export` recipe."""
    try:
        with open(path, encoding="utf-8") as fh:
            doc = json.load(fh)
    except (OSError, ValueError) as exc:
        raise ExportError("cannot read registry %s: %s" % (path, exc))
    models = doc.get("models") if isinstance(doc, dict) else None
    if not isinstance(models, list):
        raise ExportError("registry %s has no models list" % path)
    out = []
    for m in models:
        if isinstance(m, dict) and isinstance(m.get("export"), dict):
            out.append(m)
    return out


def entry_by_name(name, path=DEFAULT_REGISTRY):
    entries = load_entries(path)
    for m in entries:
        if m.get("name") == name:
            return m
    known = ", ".join(sorted(str(m.get("name")) for m in entries))
    raise ExportError("unknown export model %r (known: %s)" % (name, known))


def validate_recipe(entry):
    """Validate the export block of a registry entry (pure, no imports)."""
    exp = entry.get("export")
    if not isinstance(exp, dict):
        raise ExportError("model %r has no export recipe" % entry.get("name"))
    for key in ("loader", "source_url", "source_sha256", "source_size",
                "config_url", "config_sha256", "config_size", "opset",
                "input_name", "output_name", "env"):
        if key not in exp:
            raise ExportError("model %r export recipe lacks %r" % (entry.get("name"), key))
    if exp["loader"] not in ("vit", "timm_wrapper"):
        raise ExportError("model %r has unknown export loader %r"
                          % (entry.get("name"), exp["loader"]))
    if not isinstance(exp["env"], dict) or any(k not in exp["env"] for k in ENV_KEYS):
        raise ExportError("model %r export env must pin %s"
                          % (entry.get("name"), ", ".join(ENV_KEYS)))
    for label, sha in (("source", exp.get("source_sha256")),
                       ("config", exp.get("config_sha256"))):
        if not isinstance(sha, str) or len(sha) != 64:
            raise ExportError("model %r has invalid %s_sha256" % (entry.get("name"), label))
    for label, size in (("source", exp.get("source_size")),
                        ("config", exp.get("config_size"))):
        if isinstance(size, bool) or not isinstance(size, int) or size <= 0:
            raise ExportError("model %r has invalid %s_size" % (entry.get("name"), label))
    if isinstance(exp["opset"], bool) or not isinstance(exp["opset"], int) or exp["opset"] < 11:
        raise ExportError("model %r has invalid export opset" % entry.get("name"))
    pre = entry.get("preprocess") or {}
    if isinstance(pre.get("size"), bool) or not isinstance(pre.get("size"), int):
        raise ExportError("model %r has no preprocess.size for export" % entry.get("name"))
    return exp


def env_summary():
    """Installed versions relevant to a reproducible export."""
    out = {"platform": "%s-%s" % (sys.platform, platform.machine().lower()),
           "python": "%d.%d" % (sys.version_info[0], sys.version_info[1])}
    for mod, key in (("torch", "torch"), ("transformers", "transformers"),
                     ("timm", "timm"), ("safetensors", "safetensors"),
                     ("onnx", "onnx"), ("onnxruntime", "onnxruntime"),
                     ("numpy", "numpy")):
        try:
            m = __import__(mod)
        except ImportError:
            out[key] = "missing"
        else:
            out[key] = str(getattr(m, "__version__", "unknown"))
    return out


def env_mismatches(required, have=None):
    """Return list of (key, required, got) for different pinned versions."""
    have = env_summary() if have is None else have
    bad = []
    for key in ENV_KEYS:
        want = str(required.get(key))
        got = have.get(key)
        if got != want:
            bad.append((key, want, got))
    return bad


def check_env(entry):
    exp = validate_recipe(entry)
    bad = env_mismatches(exp["env"])
    if bad:
        detail = "; ".join("%s required %s, got %s" % item for item in bad)
        raise ExportError(
            "export environment does not match the pinned recipe for %s: %s. "
            "Use the versions listed by --list (the pinned ONNX SHA-256 depends "
            "on them); nothing was downloaded." % (entry.get("name"), detail))


def verify_pinned_file(path, sha256, size, label):
    if not os.path.isfile(path):
        raise ExportError("%s file not found: %s" % (label, path))
    got_size = os.path.getsize(path)
    if size is not None and got_size != size:
        raise ExportError("%s size %d != pinned %d (%s)"
                          % (label, got_size, size, os.path.basename(path)))
    got = fm.sha256_file(path)
    if sha256 is not None and got != sha256:
        raise ExportError("%s SHA-256 mismatch (got %s, pinned %s)"
                          % (label, got, sha256))
    return got, got_size


def format_plan(entry):
    exp = validate_recipe(entry)
    name = entry["name"]
    pre = entry.get("preprocess") or {}
    lines = [
        "model: %s" % name,
        "licence: %s" % entry.get("licence", "unknown"),
        "role: %s (default=%s)" % (entry.get("role"), entry.get("default")),
        "source: %s" % exp["source_url"],
        "source sha256: %s (%d bytes)" % (exp["source_sha256"], exp["source_size"]),
        "config: %s" % exp["config_url"],
        "config sha256: %s (%d bytes)" % (exp["config_sha256"], exp["config_size"]),
        "export: %s -> %s (opset %d, input %s %s, output %s)"
        % (exp["loader"], entry.get("filename"), exp["opset"],
           exp["input_name"], pre.get("size"),
           exp["output_name"]),
        "export env: %s" % ", ".join("%s=%s" % (k, exp["env"][k]) for k in ENV_KEYS),
    ]
    if entry.get("sha256"):
        lines.append("exported onnx sha256: %s (%s bytes)"
                     % (entry["sha256"], entry.get("size")))
    else:
        lines.append("exported onnx sha256: (not pinned yet; update the registry after export)")
    return "\n".join(lines)


def _cache_state(entry, models_dir):
    if not entry.get("sha256"):
        return "unpinned"
    ok, why = fm.cached_ok(models_dir, entry)
    return "ok" if ok else why


def confirm_consent(entry):
    if not sys.stdin.isatty():
        raise ExportError(
            "not a terminal and --yes not given: nothing downloaded. "
            "Show the licence/source to the user, then rerun with --yes.")
    answer = input("\nDownload the pinned config/source files and export ONNX? [y/N] ")
    if answer.strip().lower() not in ("y", "yes", "s", "sim"):
        raise ExportError("cancelled; nothing downloaded")


def build_model(entry, config_path, source_path):
    """Load the source safetensors into the transformers model (pinned env)."""
    import json as _json
    import torch
    from transformers import (TimmWrapperConfig, TimmWrapperForImageClassification,
                              ViTConfig, ViTForImageClassification)
    from safetensors.torch import load_file
    exp = validate_recipe(entry)
    torch.manual_seed(0)
    # Read the verified config FILE itself (not dirname(config)/config.json, which
    # could be a different file next to a renamed --config-file).
    with open(config_path, encoding="utf-8") as fh:
        cfg_dict = _json.load(fh)
    if exp["loader"] == "vit":
        cfg = ViTConfig.from_dict(cfg_dict)
        model = ViTForImageClassification(cfg)
    else:
        cfg = TimmWrapperConfig.from_dict(cfg_dict)
        model = TimmWrapperForImageClassification(cfg)
    state = load_file(source_path)
    missing, unexpected = model.load_state_dict(state, strict=False)
    if missing or unexpected:
        raise ExportError("source weights do not match %s: missing=%s unexpected=%s"
                          % (entry["name"], list(missing)[:5], list(unexpected)[:5]))
    return model.float().eval()


def export_onnx(entry, config_path, source_path, out_path):
    """Export loaded model to out_path; returns (sha256, size, parity_diff)."""
    check_env(entry)
    os.environ.setdefault("OMP_NUM_THREADS", "1")
    os.environ.setdefault("MKL_NUM_THREADS", "1")
    import torch
    try:
        torch.set_num_threads(1)
    except Exception:  # noqa: BLE001 - best effort determinism
        pass
    import numpy as np
    exp = validate_recipe(entry)
    size = int(entry["preprocess"]["size"])
    model = build_model(entry, config_path, source_path)
    dummy = torch.zeros((1, 3, size, size), dtype=torch.float32)
    with torch.no_grad():
        ref = model(pixel_values=dummy).logits.detach().cpu().numpy()
    torch.onnx.export(
        model, (dummy,), out_path, opset_version=exp["opset"],
        input_names=[exp["input_name"]], output_names=[exp["output_name"]],
        do_constant_folding=True, dynamo=False)
    try:
        import onnxruntime as ort
    except ImportError as exc:
        raise ExportError("onnxruntime is required for the synthetic export sanity check (%s)" % exc)
    opts = ort.SessionOptions()
    opts.log_severity_level = 3
    sess = ort.InferenceSession(out_path, opts, providers=["CPUExecutionProvider"])
    got = sess.run(None, {exp["input_name"]: dummy.numpy()})[0]
    if got.shape != ref.shape or not np.isfinite(got).all():
        raise ExportError("exported ONNX sanity failed: shape %s vs %s"
                          % (got.shape, ref.shape))
    diff = float(np.max(np.abs(got.astype(np.float64) - ref.astype(np.float64))))
    if diff > 1e-3:
        raise ExportError("exported ONNX differs from PyTorch by %.6g (max abs)" % diff)
    return fm.sha256_file(out_path), os.path.getsize(out_path), diff


def write_exported(entry, models_dir, config_path, source_path):
    """Export into the model cache atomically, verifying pinned ONNX hash/size."""
    dest = fm.model_path(models_dir, entry)
    parent = os.path.dirname(dest)
    os.makedirs(parent, exist_ok=True)
    tmp = os.path.join(parent, ".%s.%s.tmp" % (entry.get("filename"), os.urandom(6).hex()))
    result = None
    try:
        sha, size, diff = export_onnx(entry, config_path, source_path, tmp)
        want_sha, want_size = entry.get("sha256"), entry.get("size")
        if want_sha and sha != want_sha:
            raise ExportError("exported ONNX SHA-256 mismatch (got %s, pinned %s); "
                              "check the pinned export env versions" % (sha, want_sha))
        if want_size and size != want_size:
            raise ExportError("exported ONNX size %d != pinned %d" % (size, want_size))
        os.replace(tmp, dest)
        tmp = None
        result = (sha, size, diff)
    finally:
        if tmp and os.path.exists(tmp):
            try:
                os.unlink(tmp)
            except OSError:
                pass
    return result


def main(argv=None):
    ml.fix_stdio()
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter,
        allow_abbrev=False)
    ap.add_argument("--registry", default=DEFAULT_REGISTRY)
    ap.add_argument("--models-dir", help="model cache (default: fetch_models.default_models_dir())")
    ap.add_argument("--list", action="store_true", help="list exportable candidates")
    ap.add_argument("--only", help="export model name (one per run)")
    ap.add_argument("--dry-run", action="store_true",
                    help="show licence/source/pins/env and exit without downloading")
    ap.add_argument("--yes", action="store_true", help="skip the consent prompt (after user consent)")
    ap.add_argument("--force", action="store_true", help="re-export even when the pinned file is cached")
    ap.add_argument("--source-file", help="local safetensors already downloaded (verified against pin)")
    ap.add_argument("--config-file", help="local config.json already downloaded (verified against pin)")
    a = ap.parse_args(argv)
    mdir = a.models_dir or fm.default_models_dir()

    if a.list:
        try:
            for entry in load_entries(a.registry):
                print("%s (%s)  cache: %s" % (entry["name"], entry.get("licence", "unknown"),
                                              _cache_state(entry, mdir)))
                print("  " + format_plan(entry).replace("\n", "\n  "))
            return 0
        except (ExportError, OSError, ValueError) as exc:
            sys.stderr.write("export_graded_models: %s\n" % exc)
            return 1
    if not a.only:
        ap.error("one of --list or --only is required")

    tmpdir = None
    try:
        entry = entry_by_name(a.only, a.registry)
        print(format_plan(entry))
        if a.dry_run:
            print("dry run: nothing downloaded or exported")
            return 0
        if not a.force and entry.get("sha256"):
            ok, why = fm.cached_ok(mdir, entry)
            if ok:
                print("already cached and verified in %s" % mdir)
                return 0
        offline_source = bool(a.source_file and a.config_file)
        check_env(entry)
        if not offline_source and not a.yes:
            confirm_consent(entry)

        tmpdir = tempfile.mkdtemp(prefix="export-graded-")
        exp = validate_recipe(entry)
        if a.config_file:
            config_path = a.config_file
            verify_pinned_file(config_path, exp["config_sha256"], exp["config_size"], "config")
        else:
            config_path = os.path.join(tmpdir, "config.json")
            print("downloading pinned config ...")
            fm.download(exp["config_url"], config_path, exp["config_sha256"], exp["config_size"])
        if a.source_file:
            source_path = a.source_file
            verify_pinned_file(source_path, exp["source_sha256"], exp["source_size"], "source")
        else:
            source_path = os.path.join(tmpdir, "source.safetensors")
            print("downloading pinned source weights (%s) ..." % fm.fmt_size(exp["source_size"]))
            fm.download(exp["source_url"], source_path, exp["source_sha256"], exp["source_size"])
        print("exporting ONNX (%s, opset %d) ..." % (exp["loader"], exp["opset"]))
        sha, size, diff = write_exported(entry, mdir, config_path, source_path)
        print("exported %s: %d bytes sha256=%s (torch-vs-onnx max abs diff %.2g)"
              % (entry["name"], size, sha, diff))
    except (ExportError, OSError, ValueError) as exc:
        sys.stderr.write("export_graded_models: %s\n" % exc)
        return 1
    except Exception as exc:  # noqa: BLE001 - one-line contract for toolchain errors
        sys.stderr.write("export_graded_models: failed: %s\n" % exc)
        return 1
    finally:
        if tmpdir:
            shutil.rmtree(tmpdir, ignore_errors=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
