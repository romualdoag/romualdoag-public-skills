#!/usr/bin/env python3
"""Regenerate the social-stamp wordmark templates (grayscale PGM files).

The SOCIAL-STAMP detector (media-dedup) matches small wordmark templates with
ffmpeg's `find_rect` filter. No logo image is stored: each PGM is the plain
wordmark text rendered from an open-source bold font on a black background,
cropped to the ink box (TikTok/Kwai get an 8 px margin), and area-average
scaled to the target pixel width at a 360 px analysis frame.

Fonts (SIL Open Font License 1.1):
  TikTok  Liberation Sans Bold  (liberationfonts/liberation-fonts)
  Kwai    Noto Sans Bold        (notofonts/noto-fonts, hinted/ttf/NotoSans)
Likee is name-only (no templates until there are measured samples).

Usage:
  python3 tools/make_social_templates.py [--font-tiktok PATH] [--font-kwai PATH]
                                         [--out DIR]

With no explicit font the script probes the usual locations and the
MEDIA_TEMPLATE_FONT_TIKTOK / _KWAI environment variables. Templates
are deterministic for a given font and ffmpeg build. Committed outputs live in
plugins/media-dedup/skills/media-dedup/references/stamp_templates/.
Python 3.9+ standard library only plus ffmpeg.
"""
import argparse
import os
import shutil
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULT_OUT = os.path.join(ROOT, "plugins", "media-dedup", "skills",
                           "media-dedup", "references", "stamp_templates")

# (template word, filename, target width in px at a 360 px analysis frame)
PLATFORMS = (
    ("tiktok", "TikTok", 150, 8, (
        (28, "tiktok_28.pgm"), (32, "tiktok_32.pgm"),
        (36, "tiktok_36.pgm"), (40, "tiktok_40.pgm"),
        (46, "tiktok_46.pgm"), (52, "tiktok_52.pgm"),
        (58, "tiktok_58.pgm"), (64, "tiktok_64.pgm"),
        (72, "tiktok_72.pgm"), (79, "tiktok_79.pgm"),
        (86, "tiktok_86.pgm"),
    )),
    ("kwai", "Kwai", 150, 8, (
        (32, "kwai_32.pgm"), (39, "kwai_39.pgm"),
        (45, "kwai_45.pgm"), (52, "kwai_52.pgm"),
        (58, "kwai_58.pgm"), (64, "kwai_64.pgm"),
        (69, "kwai_69.pgm"), (74, "kwai_74.pgm"),
        (80, "kwai_80.pgm"), (88, "kwai_88.pgm"),
    )),
)

FONT_CANDIDATES = {
    "tiktok": (
        "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
        "/usr/share/fonts/truetype/liberation2/LiberationSans-Bold.ttf",
        "/usr/share/fonts/liberation/LiberationSans-Bold.ttf",
        "/usr/share/fonts/liberation-sans/LiberationSans-Bold.ttf",
        "/usr/local/share/fonts/LiberationSans-Bold.ttf",
        "/Library/Fonts/LiberationSans-Bold.ttf",
        "/opt/homebrew/share/fonts/LiberationSans-Bold.ttf",
        os.path.expanduser("~/Library/Fonts/LiberationSans-Bold.ttf"),
        "C:/Windows/Fonts/LiberationSans-Bold.ttf",
    ),
    "kwai": (
        "/usr/share/fonts/truetype/noto/NotoSans-Bold.ttf",
        "/usr/share/fonts/noto/NotoSans-Bold.ttf",
        "/usr/share/fonts/truetype/noto/Noto Sans Bold.ttf",
        "/usr/local/share/fonts/NotoSans-Bold.ttf",
        "/Library/Fonts/NotoSans-Bold.ttf",
        "/opt/homebrew/share/fonts/NotoSans-Bold.ttf",
        os.path.expanduser("~/Library/Fonts/NotoSans-Bold.ttf"),
        "C:/Windows/Fonts/NotoSans-Bold.ttf",
    ),
}


def find_font(kind, explicit=None):
    if explicit:
        if not os.path.isfile(explicit):
            sys.exit("%s font not found: %s" % (kind, explicit))
        return explicit
    env = os.environ.get("MEDIA_TEMPLATE_FONT_" + kind.upper())
    if env:
        if not os.path.isfile(env):
            sys.exit("MEDIA_TEMPLATE_FONT_%s not found: %s" % (kind.upper(), env))
        return env
    for cand in FONT_CANDIDATES[kind]:
        if os.path.isfile(cand):
            return cand
    sys.exit("no %s bold open font found; pass --font-%s PATH" % (kind, kind))


def _read_pgm(path):
    with open(path, "rb") as fh:
        raw = fh.read()
    if raw[:2] != b"P5":
        raise ValueError("not a P5 PGM: %s" % path)
    ws = b" \t\r\n\v\f"
    pos, parts = 2, []
    while len(parts) < 3:
        while pos < len(raw) and raw[pos] in ws:
            pos += 1
        end = pos
        while end < len(raw) and raw[end] not in ws:
            end += 1
        parts.append(raw[pos:end])
        pos = end
    w, h, mx = int(parts[0]), int(parts[1]), int(parts[2])
    # PGM has exactly ONE whitespace separator before the raster; a pixel byte
    # can itself be an ASCII whitespace value, so skip only that separator.
    if pos < len(raw) and raw[pos] in ws:
        if raw[pos] == 13 and pos + 1 < len(raw) and raw[pos + 1] == 10:
            pos += 2
        else:
            pos += 1
    if mx != 255:
        raise ValueError("only maxval 255 PGM is supported: %s" % path)
    return w, h, raw[pos:pos + w * h]


def _write_pgm(path, w, h, px):
    with open(path, "wb") as fh:
        fh.write(b"P5\n%d %d\n255\n" % (w, h))
        fh.write(px)


def _ink_box(w, h, px):
    xs, ys = [], []
    for y in range(h):
        row = px[y * w:(y + 1) * w]
        if any(row):
            ys.append(y)
            xs.extend(x for x, v in enumerate(row) if v)
    if not xs:
        raise ValueError("rendered template is blank")
    return min(xs), max(xs), min(ys), max(ys)


def render_word(ffmpeg, font, word, width, out_pgm, fontsize=150, margin=8):
    """Render `word` as a white-on-black P5 PGM `width` px wide.

    Draw at `fontsize` px, crop the ink box with a `margin` px black border,
    then area-average down to `width` px (height follows the aspect ratio).
    """
    with tempfile.TemporaryDirectory(prefix="stamp-tpl-") as td:
        full = os.path.join(td, "full.pgm")
        cmd = [ffmpeg, "-nostdin", "-hide_banner", "-v", "error", "-y",
               "-f", "lavfi", "-i", "color=c=black:s=1600x400:d=1:r=1",
               "-frames:v", "1",
               "-vf", "drawtext=fontfile=%s:text='%s':fontsize=%d:"
                      "fontcolor=white:x=40:y=80" % (font, word, fontsize),
               "-pix_fmt", "gray", full]
        r = subprocess.run(cmd, capture_output=True, text=True, errors="replace")
        if r.returncode != 0:
            sys.exit("ffmpeg render failed for %s: %s" % (word, r.stderr[-500:]))
        w, h, px = _read_pgm(full)
        x0, x1, y0, y1 = _ink_box(w, h, px)
        x0, y0 = max(0, x0 - margin), max(0, y0 - margin)
        x1, y1 = min(w - 1, x1 + margin), min(h - 1, y1 + margin)
        cw, ch = x1 - x0 + 1, y1 - y0 + 1
        crop = b"".join(px[y * w + x0:y * w + x1 + 1]
                        for y in range(y0, y1 + 1))
        crop_path = os.path.join(td, "crop.pgm")
        _write_pgm(crop_path, cw, ch, crop)
        r = subprocess.run([ffmpeg, "-nostdin", "-hide_banner", "-v", "error",
                            "-y", "-i", crop_path,
                            "-vf", "scale=%d:-1:flags=area" % width,
                            "-pix_fmt", "gray", out_pgm],
                           capture_output=True, text=True, errors="replace")
        if r.returncode != 0:
            sys.exit("ffmpeg scale failed for %s: %s" % (word, r.stderr[-500:]))
    tw, th, _ = _read_pgm(out_pgm)
    return tw, th


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--font-tiktok", default=None,
                    help="Liberation Sans Bold TTF/OTF for TikTok")
    ap.add_argument("--font-kwai", default=None,
                    help="Noto Sans Bold TTF/OTF for Kwai")
    ap.add_argument("--out", default=DEFAULT_OUT, help="template output folder")
    ap.add_argument("--ffmpeg", default="ffmpeg")
    a = ap.parse_args(argv)
    ffmpeg = shutil.which(a.ffmpeg) or a.ffmpeg
    if not shutil.which(ffmpeg) and not os.path.isfile(ffmpeg):
        sys.exit("ffmpeg not found: %s" % a.ffmpeg)
    explicit = {"tiktok": a.font_tiktok, "kwai": a.font_kwai}
    fonts = {k: find_font(k, explicit.get(k)) for k in explicit}
    for k in ("tiktok", "kwai"):
        print("font %s: %s" % (k, fonts[k]))
    os.makedirs(a.out, exist_ok=True)
    for platform, word, fontsize, margin, widths in PLATFORMS:
        for width, name in widths:
            out = os.path.join(a.out, name)
            tw, th = render_word(ffmpeg, fonts[platform], word, width, out,
                                 fontsize=fontsize, margin=margin)
            print("%s %dx%d" % (name, tw, th))
    return 0


if __name__ == "__main__":
    sys.exit(main())
