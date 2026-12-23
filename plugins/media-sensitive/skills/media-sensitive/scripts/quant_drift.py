#!/usr/bin/env python3
"""Quantisation drift: int8 vs fp32 second-opinion scores on SYNTHETIC inputs only.

Usage:
  python3 scripts/quant_drift.py [--models-dir DIR] [--only NAME ...]

Loads the pinned int8 ViT (the CPU scan's second opinion) and the fp32 reference from the
same upstream repo (models.json: adamcodd-vit-int8 / adamcodd-vit-fp32; the fp32 file is
also the GPU second opinion since SENS-VIT-GPU #609), runs both over the same synthetic
benign inputs (ffmpeg test sources, nothing explicit, no user media) and reports per-input
absolute score drift plus max/mean.

Exit 0 with a table on stdout (and --out-json for machines). Exit 2 when a model file
is missing or hash-invalid (run scripts/fetch_models.py first). Needs numpy +
onnxruntime (the skill venv). Does not change any threshold: the numbers are raw input
for the S04 calibration card.
"""
import argparse
import json
import os
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import fetch_models as fm  # noqa: E402
import frames as fr  # noqa: E402
import medialib as ml  # noqa: E402

# Benign synthetic inputs only (same spirit as tests/test_real_models.py SYNTHETIC).
SYNTHETIC = [
    ("black", "color=c=black:s=640x480"),
    ("white", "color=c=white:s=640x480"),
    ("skin_tone_solid", "color=c=0xE0AC69:s=640x480"),
    ("skin_tone_gradient", "gradients=s=640x480:c0=0xE0AC69:c1=0xFFDBAC:seed=5"),
    ("test_pattern", "testsrc2=s=640x480"),
    ("noise", "nullsrc=s=640x480,geq=random(1)*255:128:128"),
]


def ffmpeg(*args):
    return subprocess.run(["ffmpeg", "-nostdin", "-hide_banner", "-v", "error", "-y"] + list(args),
                          capture_output=True, text=True)


def load_session(path):
    import onnxruntime as ort
    opts = ort.SessionOptions()
    opts.log_severity_level = 3
    sess = ort.InferenceSession(path, opts, providers=["CPUExecutionProvider"])
    return sess


def second_score(sess, np, png, pre):
    s = pre["size"]
    raw = fr.raw_rgb(png, s, s)
    x = np.frombuffer(raw, dtype=np.uint8).reshape(s, s, 3).astype(np.float32) / 255.0
    x = (x - np.array(pre["mean"], dtype=np.float32)) / np.array(pre["std"], dtype=np.float32)
    x = x.transpose(2, 0, 1)[None].astype(np.float32)
    logits = sess.run(None, {sess.get_inputs()[0].name: x})[0].reshape(-1)
    if logits.size != 2:
        raise RuntimeError("expected 2 logits, got shape %s" % (logits.shape,))
    e = np.exp(logits - logits.max())
    return float((e / e.sum())[pre["nsfw_index"]])


def main(argv=None):
    ml.fix_stdio()
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--models-dir")
    ap.add_argument("--int8", default="adamcodd-vit-int8")
    ap.add_argument("--fp32", default="adamcodd-vit-fp32")
    ap.add_argument("--only", nargs="*", help="run a subset of the synthetic inputs by name")
    ap.add_argument("--out-json", help="write the per-input table + summary as JSON")
    a = ap.parse_args(argv)

    try:
        import numpy as np
    except ImportError:
        sys.exit("needs numpy + onnxruntime (skill venv): cannot measure drift here")
    mdir = a.models_dir or fm.default_models_dir()
    models = {m["name"]: m for m in fm.load_manifest()}
    rows, problems = [], []
    for role, name in (("int8", a.int8), ("fp32", a.fp32)):
        e = models.get(name)
        if e is None:
            sys.exit("unknown model %r in models.json" % name)
        ok, why = fm.cached_ok(mdir, e)
        if not ok:
            problems.append("%s (%s): %s" % (name, role, why))
    if problems:
        sys.exit("model files missing/invalid:\n  %s\nFix with: python3 %s --only %s %s" %
                 ("\n  ".join(problems), os.path.join(HERE, "fetch_models.py"), a.int8, a.fp32))
    pre = models[a.int8]["preprocess"]
    int8 = load_session(fm.model_path(mdir, models[a.int8]))
    fp32 = load_session(fm.model_path(mdir, models[a.fp32]))
    for sess, want in ((int8, "int8"), (fp32, "fp32")):
        vin, vout = sess.get_inputs()[0], sess.get_outputs()[0]
        if vin.name != "pixel_values" or len(vout.shape) != 2 or vout.shape[1] != 2:
            sys.exit("%s model I/O mismatch: in=%s %s out=%s (expected pixel_values / (batch, 2))" %
                     (want, vin.name, vin.shape, vout.shape))

    names = a.only or [n for n, _ in SYNTHETIC]
    known = {n: src for n, src in SYNTHETIC}
    for n in names:
        if n not in known:
            sys.exit("unknown synthetic input %r (known: %s)" % (n, ", ".join(sorted(known))))
    with tempfile.TemporaryDirectory(prefix="quant-drift-") as work:
        for name in names:
            png = os.path.join(work, name + ".png")
            r = ffmpeg("-f", "lavfi", "-i", known[name], "-frames:v", "1", png)
            if r.returncode:
                sys.exit("could not generate synthetic input %r: %s" % (name, r.stderr[-300:]))
            s8 = second_score(int8, np, png, pre)
            s32 = second_score(fp32, np, png, pre)
            rows.append({"input": name, "int8": round(s8, 6), "fp32": round(s32, 6),
                         "abs_drift": round(abs(s8 - s32), 6)})
    diffs = [row["abs_drift"] for row in rows]
    summary = {"n": len(rows), "max_abs_drift": max(diffs), "mean_abs_drift": sum(diffs) / len(diffs),
               "int8": a.int8, "fp32": a.fp32,
               "note": "synthetic benign inputs only; raw input for S04 calibration, not a threshold"}
    print("%-20s %10s %10s %10s" % ("input", "int8", "fp32", "|drift|"))
    for row in rows:
        print("%-20s %10.6f %10.6f %10.6f" % (row["input"], row["int8"], row["fp32"], row["abs_drift"]))
    print("max |drift| = %.6f, mean |drift| = %.6f (n=%d)" %
          (summary["max_abs_drift"], summary["mean_abs_drift"], summary["n"]))
    if a.out_json:
        with open(a.out_json, "w", encoding="utf-8") as fh:
            json.dump({"rows": rows, "summary": summary}, fh, indent=1, sort_keys=True)
            fh.write("\n")
        print("wrote %s" % a.out_json)
    return 0


if __name__ == "__main__":
    sys.exit(main())
