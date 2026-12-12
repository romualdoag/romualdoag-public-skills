"""Synthetic TEXT images (receipts, confirmations, app screens) for the D13 tests and the
calibration - Python standard library + ffmpeg only (ffmpeg's drawtext needs libfreetype,
which several builds lack).

Glyphs come from a 5x7 bitmap font drawn at SUPER x the final scale and area-averaged down by
ffmpeg, so the strokes have anti-aliased edges like a real screenshot. Every layout is
deterministic: the same arguments always give the same pixels.
"""
import os
import subprocess

FONT = {
    "0": ["01110", "10001", "10011", "10101", "11001", "10001", "01110"],
    "1": ["00100", "01100", "00100", "00100", "00100", "00100", "01110"],
    "2": ["01110", "10001", "00001", "00010", "00100", "01000", "11111"],
    "3": ["11111", "00010", "00100", "00010", "00001", "10001", "01110"],
    "4": ["00010", "00110", "01010", "10010", "11111", "00010", "00010"],
    "5": ["11111", "10000", "11110", "00001", "00001", "10001", "01110"],
    "6": ["00110", "01000", "10000", "11110", "10001", "10001", "01110"],
    "7": ["11111", "00001", "00010", "00100", "01000", "01000", "01000"],
    "8": ["01110", "10001", "10001", "01110", "10001", "10001", "01110"],
    "9": ["01110", "10001", "10001", "01111", "00001", "00010", "01100"],
    "A": ["01110", "10001", "10001", "11111", "10001", "10001", "10001"],
    "B": ["11110", "10001", "10001", "11110", "10001", "10001", "11110"],
    "C": ["01110", "10001", "10000", "10000", "10000", "10001", "01110"],
    "D": ["11100", "10010", "10001", "10001", "10001", "10010", "11100"],
    "E": ["11111", "10000", "10000", "11110", "10000", "10000", "11111"],
    "F": ["11111", "10000", "10000", "11110", "10000", "10000", "10000"],
    "G": ["01110", "10001", "10000", "10111", "10001", "10001", "01111"],
    "H": ["10001", "10001", "10001", "11111", "10001", "10001", "10001"],
    "I": ["01110", "00100", "00100", "00100", "00100", "00100", "01110"],
    "J": ["00111", "00010", "00010", "00010", "00010", "10010", "01100"],
    "K": ["10001", "10010", "10100", "11000", "10100", "10010", "10001"],
    "L": ["10000", "10000", "10000", "10000", "10000", "10000", "11111"],
    "M": ["10001", "11011", "10101", "10101", "10001", "10001", "10001"],
    "N": ["10001", "10001", "11001", "10101", "10011", "10001", "10001"],
    "O": ["01110", "10001", "10001", "10001", "10001", "10001", "01110"],
    "P": ["11110", "10001", "10001", "11110", "10000", "10000", "10000"],
    "Q": ["01110", "10001", "10001", "10001", "10101", "10010", "01101"],
    "R": ["11110", "10001", "10001", "11110", "10100", "10010", "10001"],
    "S": ["01111", "10000", "10000", "01110", "00001", "00001", "11110"],
    "T": ["11111", "00100", "00100", "00100", "00100", "00100", "00100"],
    "U": ["10001", "10001", "10001", "10001", "10001", "10001", "01110"],
    "V": ["10001", "10001", "10001", "10001", "10001", "01010", "00100"],
    "W": ["10001", "10001", "10001", "10101", "10101", "10101", "01010"],
    "X": ["10001", "10001", "01010", "00100", "01010", "10001", "10001"],
    "Y": ["10001", "10001", "10001", "01010", "00100", "00100", "00100"],
    "Z": ["11111", "00001", "00010", "00100", "01000", "10000", "11111"],
    " ": ["00000"] * 7,
    ":": ["00000", "01100", "01100", "00000", "01100", "01100", "00000"],
    ".": ["00000", "00000", "00000", "00000", "00000", "01100", "01100"],
    ",": ["00000", "00000", "00000", "00000", "01100", "00100", "01000"],
    "/": ["00000", "00001", "00010", "00100", "01000", "10000", "00000"],
    "-": ["00000", "00000", "00000", "11111", "00000", "00000", "00000"],
    "$": ["00100", "01111", "10100", "01110", "00101", "11110", "00100"],
    "*": ["00000", "10101", "01110", "11111", "01110", "10101", "00000"],
    "#": ["01010", "01010", "11111", "01010", "11111", "01010", "01010"],
}

SUPER = 4   # drawn at 4x, area-averaged down -> anti-aliased glyph edges

# A receipt / payment confirmation: (text, colour) lines. RECEIPT_FIELDS are the values that
# change between two documents made from the same template.
RECEIPT_FIELDS = {"date": "03/02/2001 14:05", "id": "TX 4417 2093 8810", "amount": "$ 1,284.50",
                  "fee": "$ 12.90", "total": "$ 1,297.40", "card": "**** 5521"}


def receipt_lines(f):
    return [("PAYMENT CONFIRMED", (20, 120, 60)), ("", None),
            ("DATE: " + f["date"], (40, 40, 40)), ("ID: " + f["id"], (40, 40, 40)),
            ("CARD: " + f["card"], (40, 40, 40)), ("", None),
            ("AMOUNT " + f["amount"], (20, 20, 20)), ("FEE " + f["fee"], (20, 20, 20)),
            ("TOTAL " + f["total"], (10, 10, 10)), ("", None),
            ("THANK YOU FOR YOUR PURCHASE", (90, 90, 90)), ("KEEP THIS RECEIPT", (90, 90, 90))]


def render(lines, w, h, scale, top=None, bg=(250, 250, 248), header=(30, 90, 170)):
    """rgb24 bytes of a w x h text page drawn at SUPER x: a coloured header bar, then one line
    per (text, colour) with glyph cells of 6 x 9 font pixels, each font pixel `scale` final
    pixels. Returned at SUPER x the size (w*SUPER x h*SUPER)."""
    W, H = w * SUPER, h * SUPER
    s = scale * SUPER
    img = bytearray(bytes(bg) * (W * H))
    bar = int(H * 0.08)
    row = bytes(header) * W
    for y in range(bar):
        img[y * W * 3:(y + 1) * W * 3] = row
    y0 = bar + (top if top is not None else 2 * 9 * s // SUPER) * SUPER
    x0 = 8 * s
    for text, col in lines:
        if text:
            cx = x0
            for ch in text:
                g = FONT[ch]
                for gy, bits in enumerate(g):
                    for gx, bit in enumerate(bits):
                        if bit == "1":
                            px = bytes(col) * s
                            for yy in range(y0 + gy * s, y0 + (gy + 1) * s):
                                if 0 <= yy < H and cx + gx * s + s <= W:
                                    o = (yy * W + cx + gx * s) * 3
                                    img[o:o + s * 3] = px
                cx += 6 * s
        y0 += 11 * s
    return bytes(img), W, H


def write(path, lines, w=600, h=900, scale=3, *extra_vf, ffargs=()):
    """Render `lines` and write it to `path` (format from the extension) with ffmpeg:
    area-downscale from SUPER x, then optional extra filters and encoder arguments."""
    rgb, W, H = render(lines, w, h, scale)
    vf = [f"scale={w}:{h}:flags=area"] + list(extra_vf)
    cmd = ["ffmpeg", "-nostdin", "-v", "error", "-y", "-f", "rawvideo", "-pix_fmt", "rgb24",
           "-s", f"{W}x{H}", "-i", "-", "-vf", ",".join(vf), "-frames:v", "1"]
    cmd += list(ffargs) + ["-threads", "1", "-fflags", "+bitexact", "-flags", "+bitexact", path]
    p = subprocess.run(cmd, input=rgb, capture_output=True)
    if p.returncode != 0:
        raise RuntimeError("ffmpeg failed: " + p.stderr.decode("utf-8", "replace"))
    return path


def receipt(path, w=600, h=900, scale=3, *extra_vf, ffargs=(), **changes):
    """A receipt from the shared template; keyword arguments replace RECEIPT_FIELDS values."""
    f = dict(RECEIPT_FIELDS)
    f.update(changes)
    return write(path, receipt_lines(f), w, h, scale, *extra_vf, ffargs=ffargs)


def receipt_faint(path, contrast, w=600, h=900, scale=3, **changes):
    """The receipt with ALL text in one grey `contrast` luma levels below the background (faint
    secondary/disabled UI text, watermarks, light timestamps) - the KNOWN_RISK of the local-detail
    veto (references/thresholds.md)."""
    f = dict(RECEIPT_FIELDS)
    f.update(changes)
    ink = 250 - contrast
    lines = [(t, (ink, ink, ink) if c else None) for t, c in receipt_lines(f)]
    return write(path, lines, w, h, scale)


def derive(src, dst, *vf, ffargs=()):
    """Re-save an existing picture (resize, crop, pad, re-encode)."""
    cmd = ["ffmpeg", "-nostdin", "-v", "error", "-y", "-i", src]
    if vf:
        cmd += ["-vf", ",".join(vf)]
    cmd += ["-frames:v", "1"] + list(ffargs) + ["-threads", "1", "-fflags", "+bitexact",
                                                 "-flags", "+bitexact", dst]
    p = subprocess.run(cmd, capture_output=True)
    if p.returncode != 0:
        raise RuntimeError("ffmpeg failed: " + p.stderr.decode("utf-8", "replace"))
    return dst


if __name__ == "__main__":   # quick look: python3 textimg.py OUT_DIR
    import sys
    d = sys.argv[1]
    os.makedirs(d, exist_ok=True)
    receipt(os.path.join(d, "receipt.png"))
    receipt(os.path.join(d, "receipt_other.png"), amount="$ 1,234.50", total="$ 1,247.40")
