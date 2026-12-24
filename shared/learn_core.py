"""Shared stdlib helpers for opt-in local learning (SENS-LEARN-REVIEW / DECLUTTER-LEARN).

Extracted from media-sensitive learn_review.py (#613) so media-declutter can
reuse the exact same logistic head, private JSON writer and near-duplicate
grouping without duplicating code.  Pure standard library, Python 3.9+.

Nothing here touches the network, reads labels or writes media.  Near-duplicate
grouping is advisory only (ordering/UI/diagnostic); callers must never copy a
label or verdict across a group.
"""
import hashlib
import json
import math
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import zlib


def _is_placeholder(path):
    """P1 guard: fail closed (treat as placeholder) when medialib is absent."""
    try:
        import medialib as ml
    except Exception:  # noqa: BLE001 - fail closed rather than read/trigger download
        return True
    try:
        return bool(ml.is_placeholder(path))
    except Exception:  # noqa: BLE001
        return True


def write_private_json(path, data):
    """Atomic local write with 0600 permissions where the OS supports it."""
    parent = os.path.dirname(os.path.abspath(path))
    if parent:
        try:
            created = not os.path.isdir(parent)
            os.makedirs(parent, mode=0o700, exist_ok=True)
            if created and os.name != "nt":
                try:
                    os.chmod(parent, 0o700)
                except OSError:
                    pass
        except OSError as exc:
            raise ValueError("cannot create local folder: %s" % exc)
    tmp = None
    try:
        fd, tmp = tempfile.mkstemp(prefix=".learn-", suffix=".tmp", dir=parent)
        if os.name != "nt":
            try:
                os.chmod(tmp, 0o600)
            except OSError:
                pass
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(data, fh, indent=1, sort_keys=True)
            fh.write("\n")
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
        if os.name != "nt":
            try:
                os.chmod(path, 0o600)
            except OSError:
                pass
    except OSError as exc:
        raise ValueError("cannot write local file: %s" % exc)
    finally:
        if tmp and os.path.exists(tmp):
            try:
                os.unlink(tmp)
            except OSError:
                pass


def _sigmoid(z):
    if z >= 0:
        return 1.0 / (1.0 + math.exp(-min(z, 60.0)))
    ez = math.exp(max(z, -60.0))
    return ez / (1.0 + ez)


def _solve_linear(A, b):
    """Gaussian elimination with partial pivoting (pure stdlib)."""
    n = len(b)
    M = [list(A[i]) + [b[i]] for i in range(n)]
    for col in range(n):
        piv = max(range(col, n), key=lambda r: abs(M[r][col]))
        if abs(M[piv][col]) < 1e-12:
            M[piv][col] = 1e-12
        if piv != col:
            M[col], M[piv] = M[piv], M[col]
        pv = M[col][col]
        for r in range(col + 1, n):
            factor = M[r][col] / pv
            if factor:
                for c in range(col, n + 1):
                    M[r][c] -= factor * M[col][c]
    x = [0.0] * n
    for r in range(n - 1, -1, -1):
        s = M[r][n] - sum(M[r][c] * x[c] for c in range(r + 1, n))
        x[r] = s / M[r][r]
    return x


def fit_logistic(X, y, l2=1.0, balanced=True, max_iter=60, tol=1e-8,
                 feature_names=None, schema=1, version="", tool="",
                 model_version="", embedding_version="",
                 positive_name="positive", negative_name="negative"):
    """Small L2-regularised logistic regression (IRLS/Newton, stdlib only).

    Features are standardised with the training mean/std; the L2 penalty
    applies to the feature coefficients (never the intercept).  Balanced class
    weights give the few positives the same total weight as the negatives;
    l2 must be > 0 so few positives cannot fit a perfect separating hyperplane
    with unbounded weights.
    """
    if not isinstance(l2, (int, float)) or isinstance(l2, bool) or float(l2) <= 0:
        raise ValueError("l2 must be > 0, got %r" % (l2,))
    if not X or len(X) != len(y):
        raise ValueError("X and y must be non-empty and have the same length")
    dim = len(X[0])
    if dim == 0 or any(len(row) != dim for row in X):
        raise ValueError("all feature rows must have the same non-zero length")
    for row in X:
        for v in row:
            if isinstance(v, bool) or not isinstance(v, (int, float)) \
                    or not math.isfinite(float(v)):
                raise ValueError("features must be finite numbers")
    n = len(y)
    y = [1 if v else 0 for v in y]
    pos = sum(y)
    neg = n - pos
    if pos == 0 or neg == 0:
        raise ValueError("training needs at least one %s and one %s label "
                         "(got %d %s, %d %s)"
                         % (positive_name, negative_name, pos, positive_name,
                            neg, negative_name))
    mean = [sum(float(row[j]) for row in X) / n for j in range(dim)]
    scale = []
    for j in range(dim):
        var = sum((float(row[j]) - mean[j]) ** 2 for row in X) / n
        scale.append(math.sqrt(var) if var > 1e-18 else 1.0)
    Z = [[(float(row[j]) - mean[j]) / scale[j] for j in range(dim)] + [1.0]
         for row in X]
    weights = [1.0] * n
    if balanced:
        w_pos = n / (2.0 * pos)
        w_neg = n / (2.0 * neg)
        weights = [w_pos if v else w_neg for v in y]
    beta = [0.0] * (dim + 1)
    for _ in range(max_iter):
        grad = [0.0] * (dim + 1)
        hess = [[0.0] * (dim + 1) for _ in range(dim + 1)]
        for i, z in enumerate(Z):
            eta = sum(beta[j] * z[j] for j in range(dim + 1))
            p = min(max(_sigmoid(eta), 1e-9), 1.0 - 1e-9)
            err = weights[i] * (p - y[i])
            w = max(weights[i] * p * (1.0 - p), 1e-12)
            for j in range(dim + 1):
                grad[j] += err * z[j]
                wz = w * z[j]
                for k in range(j, dim + 1):
                    hess[j][k] += wz * z[k]
        for j in range(dim + 1):
            for k in range(j):
                hess[j][k] = hess[k][j]
        for j in range(dim):
            grad[j] += float(l2) * beta[j]
            hess[j][j] += float(l2)
        for j in range(dim + 1):
            hess[j][j] += 1e-9
        step = _solve_linear(hess, grad)
        new_beta = [beta[j] - step[j] for j in range(dim + 1)]
        if max(abs(v) for v in step) < tol:
            beta = new_beta
            break
        beta = new_beta
    return {
        "schema": schema,
        "version": version,
        "tool": tool,
        "model_version": model_version,
        "embedding_version": embedding_version,
        "feature_names": (list(feature_names) if feature_names is not None
                          else ["embedding_%d" % j for j in range(dim)]),
        "feature_dim": dim,
        "mean": [round(v, 10) for v in mean],
        "scale": [round(v, 10) for v in scale],
        "coef": [round(v, 10) for v in beta[:dim]],
        "intercept": round(beta[dim], 10),
        "l2": float(l2),
        "balanced": bool(balanced),
        "n": n,
        "positives": pos,
        "negatives": neg,
        "only_reranks": True,
        "never_auto_clear": True,
    }


def predict_proba(model, features):
    """Probability for one embedding under the trained logistic head."""
    if len(features) != model["feature_dim"]:
        raise ValueError("feature length %d != model dimension %d"
                         % (len(features), model["feature_dim"]))
    z = float(model["intercept"])
    for j, value in enumerate(features):
        z += float(model["coef"][j]) * ((float(value) - float(model["mean"][j]))
                                        / float(model["scale"][j]))
    return _sigmoid(z)


# ---- perceptual hashes and near-duplicate grouping (advisory only) ---------

_N = 32
_C = [[math.cos(math.pi * k * (2 * n + 1) / (2 * _N)) for n in range(_N)]
      for k in range(8)]


def _resample_gray(px, w, h, nw, nh):
    if w == nw and h == nh:
        return bytes(px)
    out = bytearray(nw * nh)
    for y in range(nh):
        y0, y1 = y * h / float(nh), (y + 1) * h / float(nh)
        yy0, yy1 = int(y0), max(int(y0) + 1, int(math.ceil(y1)))
        for x in range(nw):
            x0, x1 = x * w / float(nw), (x + 1) * w / float(nw)
            xx0, xx1 = int(x0), max(int(x0) + 1, int(math.ceil(x1)))
            s = a = 0.0
            for yy in range(max(0, yy0), min(h, yy1)):
                wy = min(y1, yy + 1) - max(y0, yy)
                row = yy * w
                for xx in range(max(0, xx0), min(w, xx1)):
                    wx = min(x1, xx + 1) - max(x0, xx)
                    s += px[row + xx] * wx * wy
                    a += wx * wy
            out[y * nw + x] = int(round(s / a)) if a else 0
    return bytes(out)


def phash_from_gray(px):
    """64-bit pHash: 32x32 gray -> 8x8 low-frequency DCT-II, median threshold."""
    if len(px) != _N * _N:
        raise ValueError("pHash expects a 32x32 gray buffer")
    rows = [px[y * _N:(y + 1) * _N] for y in range(_N)]
    r1 = [[sum(_C[k][n] * row[n] for n in range(_N)) for k in range(8)]
          for row in rows]
    co = [[sum(_C[k][y] * r1[y][u] for y in range(_N)) for u in range(8)]
          for k in range(8)]
    flat = [v for r in co for v in r]
    srt = sorted(flat)
    med = (srt[31] + srt[32]) / 2.0
    return sum(1 << i for i, v in enumerate(flat) if v > med)


def dhash_from_gray(px):
    """64-bit dHash: 9x8 gray gradient (left > right bits)."""
    if len(px) != 9 * 8:
        raise ValueError("dHash expects a 9x8 gray buffer")
    bits = 0
    i = 0
    for y in range(8):
        row = px[y * 9:(y + 1) * 9]
        for x in range(8):
            if row[x + 1] > row[x]:
                bits |= 1 << i
            i += 1
    return bits


def ham(a, b):
    return bin(int(a) ^ int(b)).count("1")


def _png_gray(data):
    if data[:8] != b"\x89PNG\r\n\x1a\n":
        return None
    pos = 8
    width = height = bit_depth = color_type = interlace = None
    idat = bytearray()
    while pos + 8 <= len(data):
        length = struct.unpack(">I", data[pos:pos + 4])[0]
        ctype = data[pos + 4:pos + 8]
        chunk = data[pos + 8:pos + 8 + length]
        pos += 12 + length
        if ctype == b"IHDR":
            if len(chunk) < 13:
                return None
            width, height, bit_depth, color_type, _comp, _filt, interlace = \
                struct.unpack(">IIBBBBB", chunk[:13])
        elif ctype == b"IDAT":
            idat.extend(chunk)
        elif ctype == b"IEND":
            break
    if not width or not height or bit_depth != 8 or interlace != 0 \
            or color_type not in (0, 2, 4, 6):
        return None
    try:
        raw = zlib.decompress(bytes(idat))
    except zlib.error:
        return None
    bpp = {0: 1, 2: 3, 4: 2, 6: 4}[color_type]
    stride = width * bpp
    if len(raw) < (stride + 1) * height:
        return None
    prev = bytearray(stride)
    out = bytearray(width * height)
    idx = 0
    for y in range(height):
        ft = raw[idx]
        idx += 1
        row = bytearray(raw[idx:idx + stride])
        idx += stride
        if ft == 1:
            for i in range(bpp, stride):
                row[i] = (row[i] + row[i - bpp]) & 255
        elif ft == 2:
            for i in range(stride):
                row[i] = (row[i] + prev[i]) & 255
        elif ft == 3:
            for i in range(stride):
                a = row[i - bpp] if i >= bpp else 0
                row[i] = (row[i] + ((a + prev[i]) >> 1)) & 255
        elif ft == 4:
            for i in range(stride):
                a = row[i - bpp] if i >= bpp else 0
                b = prev[i]
                c = prev[i - bpp] if i >= bpp else 0
                p = a + b - c
                pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
                pr = a if (pa <= pb and pa <= pc) else (b if pb <= pc else c)
                row[i] = (row[i] + pr) & 255
        elif ft != 0:
            return None
        for x in range(width):
            o = x * bpp
            if color_type in (0, 4):
                g = row[o]
            else:
                g = (299 * row[o] + 587 * row[o + 1] + 114 * row[o + 2]) // 1000
            out[y * width + x] = g
        prev = row
    return width, height, bytes(out)


def _pnm_gray(data):
    if not (data.startswith(b"P5") or data.startswith(b"P6")):
        return None
    magic = data[:2]
    tokens = []
    i = 2
    while len(tokens) < 3 and i < len(data):
        while i < len(data) and data[i:i + 1].isspace():
            i += 1
        if data[i:i + 1] == b"#":
            while i < len(data) and data[i:i + 1] not in (b"\n", b"\r"):
                i += 1
            continue
        start = i
        while i < len(data) and not data[i:i + 1].isspace():
            i += 1
        if i == start:
            break
        tokens.append(data[start:i])
    if len(tokens) < 3:
        return None
    try:
        width, height, maxval = (int(t) for t in tokens[:3])
    except ValueError:
        return None
    if width <= 0 or height <= 0 or maxval != 255:
        return None
    while i < len(data) and data[i:i + 1].isspace():
        i += 1
    bpp = 1 if magic == b"P5" else 3
    need = width * height * bpp
    raw = data[i:i + need]
    if len(raw) < need:
        return None
    if bpp == 1:
        return width, height, bytes(raw)
    out = bytearray(width * height)
    for p in range(width * height):
        o = p * 3
        out[p] = (299 * raw[o] + 587 * raw[o + 1] + 114 * raw[o + 2]) // 1000
    return width, height, bytes(out)


def _find_ffmpeg(env=None):
    env = os.environ if env is None else env
    override = env.get("DECLUTTER_FFMPEG")
    if override is not None:
        if override and os.path.isfile(override) and os.access(override, os.X_OK):
            return override
        return None
    return shutil.which("ffmpeg", path=env.get("PATH"))


def decode_gray32(path):
    """32x32 gray bytes from PNG/PNM (stdlib) or a local ffmpeg frame."""
    if _is_placeholder(path):
        return None
    try:
        with open(path, "rb") as fh:
            head = fh.read(16)
            if head.startswith(b"\x89PNG\r\n\x1a\n"):
                data = head + fh.read()
                got = _png_gray(data)
            elif head.startswith((b"P5", b"P6")):
                data = head + fh.read()
                got = _pnm_gray(data)
            else:
                got = None
    except OSError:
        return None
    if got is None:
        ff = _find_ffmpeg()
        if not ff:
            return None
        try:
            proc = subprocess.run(
                [ff, "-nostdin", "-hide_banner", "-v", "error",
                 "-threads", "1", "-i", path, "-frames:v", "1",
                 "-vf", "scale=%d:%d:flags=area" % (_N, _N),
                 "-pix_fmt", "gray", "-f", "rawvideo", "-"],
                capture_output=True, timeout=30)
        except (OSError, subprocess.TimeoutExpired):
            return None
        if proc.returncode != 0 or len(proc.stdout) != _N * _N:
            return None
        return proc.stdout
    width, height, gray = got
    return _resample_gray(gray, width, height, _N, _N)


def perceptual_hash(path):
    """{'phash': int, 'dhash': int, 'flat': bool} of a local image/frame, or None."""
    gray = decode_gray32(path)
    if not gray:
        return None
    try:
        mean = sum(gray) / float(len(gray))
        variance = sum((v - mean) ** 2 for v in gray) / float(len(gray))
        return {"phash": phash_from_gray(gray),
                "dhash": dhash_from_gray(_resample_gray(gray, _N, _N, 9, 8)),
                "flat": variance < 4.0}
    except ValueError:
        return None


def sha256_file(path):
    if _is_placeholder(path):
        return None
    h = hashlib.sha256()
    try:
        with open(path, "rb") as fh:
            while True:
                chunk = fh.read(1024 * 128)
                if not chunk:
                    break
                h.update(chunk)
    except OSError:
        return None
    return h.hexdigest()


def group_near_duplicates(items, threshold=8, hash_fn=None):
    """Group exact copies + perceptual near-duplicates (advisory only).

    items: [{'path': ..., optional 'sha256': ...}, ...].  Returns deterministic
    groups [{'key': 'dup-1', 'members': [indices], 'size': n}, ...] with size
    >= 2.  Never reads or writes labels; grouping is ordering/UI only.
    """
    if not isinstance(threshold, int) or isinstance(threshold, bool) \
            or not (0 <= threshold <= 64):
        raise ValueError("near-duplicate threshold must be an integer in 0..64")
    n = len(items)
    parent = list(range(n))

    def find(a):
        while parent[a] != a:
            parent[a] = parent[parent[a]]
            a = parent[a]
        return a

    def union(a, b):
        ra, rb = find(a), find(b)
        if ra != rb:
            if ra < rb:
                parent[rb] = ra
            else:
                parent[ra] = rb

    exact = {}
    for i, item in enumerate(items):
        path = item.get("path") if isinstance(item, dict) else None
        sha = (item.get("sha256") if isinstance(item, dict) else None) or None
        if not sha and path and os.path.isfile(path):
            sha = sha256_file(path)
        if sha:
            if sha in exact:
                union(i, exact[sha])
            else:
                exact[sha] = i
    fps = []
    for item in items:
        path = item.get("path") if isinstance(item, dict) else None
        fp = None
        if hash_fn is not None:
            fp = hash_fn(path)
        elif path and os.path.isfile(path):
            fp = perceptual_hash(path)
        if isinstance(fp, dict):
            if fp.get("flat"):
                fps.append((None, None))
            else:
                fps.append((fp.get("phash"), fp.get("dhash")))
        elif isinstance(fp, int):
            fps.append((int(fp), None))
        else:
            fps.append((None, None))

    def close(a, b):
        pairs = [(x, y) for x, y in ((a[0], b[0]), (a[1], b[1]))
                 if x is not None and y is not None]
        return any(ham(x, y) <= threshold for x, y in pairs)

    if threshold >= 16:
        # 16 nibble bands cannot guarantee a collision above 15 differing
        # bits; fall back to pairwise comparison for high thresholds.
        for i in range(n):
            for j in range(i):
                if close(fps[i], fps[j]):
                    union(i, j)
    else:
        buckets = {}
        for i, (ph, dh) in enumerate(fps):
            cand = set()
            for tag, value in (("p", ph), ("d", dh)):
                if value is None:
                    continue
                for band in range(16):
                    nib = (int(value) >> (4 * band)) & 0xF
                    for j in buckets.get((tag, band, nib), ()):
                        cand.add(j)
            for j in cand:
                if close(fps[i], fps[j]):
                    union(i, j)
            for tag, value in (("p", ph), ("d", dh)):
                if value is None:
                    continue
                for band in range(16):
                    nib = (int(value) >> (4 * band)) & 0xF
                    buckets.setdefault((tag, band, nib), []).append(i)
    groups = {}
    for i in range(n):
        groups.setdefault(find(i), []).append(i)
    out = []
    for members in groups.values():
        if len(members) < 2:
            continue
        out.append(sorted(members))
    out.sort(key=lambda m: m[0])
    return [{"key": "dup-%d" % (i + 1), "members": members, "size": len(members)}
            for i, members in enumerate(out)]