#!/usr/bin/env python3
"""Opt-in local OCR text classes for media-declutter (DECLUTTER-OCR #637).

Library module imported by declutter_scan.py; it has no CLI of its own.

The OCR engine is local and opt-in (Tesseract CLI + tessdata_fast, Apache-2.0;
see references/ocr-engines.md). Nothing is downloaded or installed here and
no network is used. OCR text is kept in memory only: the result carries a
category id (`keep_suggested`, `chat`, `review` or `screenshot_other`) plus
the numeric text-area ratio feature, never the recognised text. No OCR cache
is written.

Never called for Live Photo units (the scanner skips them first), HEIC/HEIF
files (owner decision: metadata only) or cloud placeholders.
"""
import os
import re
import shutil
import subprocess
import sys
import unicodedata

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import medialib as ml  # noqa: E402

VERSION = "2.0.11"
ENGINE_NAME = "tesseract"
DEFAULT_PSM = "6"
OCR_TIMEOUT_S = 60
MIN_WORD_CONF = 30.0
MAX_TSV_BYTES = 8 << 20
# Explicit, documented image subset: HEIC/HEIF are metadata-only and raw/video
# files are never OCR'd.
OCR_IMAGE_EXT = {"jpg", "jpeg", "png", "webp", "bmp", "tif", "tiff"}
HEIC_EXT = {"heic", "heif"}
CATEGORIES = ("keep_suggested", "chat", "review", "screenshot_other")

# Payment / proof / travel terms (pt-BR and en), matched accent-insensitively.
KEEP_TOKENS = (
    "comprovante", "recibo", "pagamento", "pago", "pix", "transferencia",
    "boleto", "fatura", "extrato", "nota fiscal", "cupom fiscal", "saldo",
    "cartao de credito", "cartao de debito", "parcela", "fechamento",
    "receipt", "invoice", "payment", "paid", "proof of payment",
    "bank transfer", "statement", "balance", "transaction", "purchase",
    "ticket", "boarding pass", "boarding", "reserva", "booking",
    "reservation", "itinerary", "itinerario", "hotel", "check-in",
    "checkin", "check-out", "checkout", "voo", "flight", "passagem",
    "embarque", "viagem", "travel", "trip", "ingresso", "ingressos",
    "confirmacao", "confirmation", "order confirmation", "pedido confirmado",
)
CHAT_STRONG_PRESENCE = (
    "digitando", "typing", "visto por ultimo", "last seen", "gravando audio",
    "recording audio", "recording voice",
)
CHAT_WEAK_PRESENCE = ("online",)
TIME_RE = re.compile(r"(?<![0-9])([01]?[0-9]|2[0-3]):[0-5][0-9](?![0-9])")


def _fold(text):
    """Lowercase, strip accents and collapse whitespace (never persisted)."""
    s = unicodedata.normalize("NFKD", text or "")
    s = "".join(ch for ch in s if not unicodedata.combining(ch))
    s = s.replace("\u00a0", " ").lower()
    return re.sub(r"\s+", " ", s).strip()


def _tokens_regex(tokens):
    parts = []
    for tok in tokens:
        folded = _fold(tok)
        if not folded:
            continue
        esc = re.escape(folded).replace(r"\ ", r"\s+")
        parts.append(r"(?<![a-z0-9])" + esc + r"(?![a-z0-9])")
    return re.compile("|".join(parts))


KEEP_RE = _tokens_regex(KEEP_TOKENS)
STRONG_PRESENCE_RE = _tokens_regex(CHAT_STRONG_PRESENCE)
WEAK_PRESENCE_RE = _tokens_regex(CHAT_WEAK_PRESENCE)


def _ext(path):
    return os.path.splitext(path or "")[1].lower().lstrip(".")


def is_ocr_eligible_path(path):
    """True only for the image subset allowed in OCR (never HEIC/HEIF/video)."""
    ext = _ext(path)
    if ext in HEIC_EXT:
        return False
    return ext in OCR_IMAGE_EXT


def _which_tesseract(env):
    override = env.get("DECLUTTER_TESSERACT")
    if override is not None:
        if override and os.path.isfile(override) and os.access(override, os.X_OK):
            return override
        return None
    return shutil.which("tesseract", path=env.get("PATH", ""))


def detect_engine(env=None, timeout=10):
    """Return (engine_dict, None) or (None, short_reason).

    Probes `tesseract --list-langs` so a binary without usable tessdata is
    reported as unavailable instead of failing on every screenshot.
    """
    env = dict(os.environ) if env is None else dict(env)
    path = _which_tesseract(env)
    if not path:
        return None, "tesseract not found or not executable"
    try:
        proc = subprocess.run(
            [path, "--list-langs"], stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=timeout,
            env=env)
    except (OSError, subprocess.SubprocessError):
        return None, "tesseract probe failed"
    if proc.returncode != 0:
        return None, "tesseract probe failed (tessdata missing or unreadable)"
    out = proc.stdout.decode("utf-8", "replace")
    avail = []
    for line in out.splitlines():
        line = line.strip()
        if not line or ":" in line:
            continue
        if line not in avail:
            avail.append(line)
    usable = [l for l in avail if l not in ("osd",)]
    if not usable:
        return None, "no OCR language data available"
    selected = [l for l in ("por", "eng") if l in usable]
    if not selected:
        selected = [usable[0]]
    return {
        "name": ENGINE_NAME,
        "path": path,
        "langs": selected,
        "available": avail,
    }, None


def find_engine():
    return detect_engine()


def _union_area(rects):
    """Exact union area of clipped integer rectangles (pure Python)."""
    if not rects:
        return 0
    xs = sorted({x for r in rects for x in (r[0], r[2])})
    area = 0
    for i in range(len(xs) - 1):
        x0, x1 = xs[i], xs[i + 1]
        if x1 <= x0:
            continue
        spans = sorted((r[1], r[3]) for r in rects if r[0] <= x0 and r[2] >= x1)
        if not spans:
            continue
        covered = 0
        cur0, cur1 = spans[0]
        for y0, y1 in spans[1:]:
            if y0 <= cur1:
                cur1 = max(cur1, y1)
            else:
                covered += cur1 - cur0
                cur0, cur1 = y0, y1
        covered += cur1 - cur0
        area += (x1 - x0) * covered
    return area


def _parse_tsv(tsv_text):
    """Parse Tesseract TSV into (lines_text, text_area_ratio).

    Only geometry and line reconstruction leave this function; the text is
    never returned to callers for persistence.
    """
    rows = []
    for line in (tsv_text or "").splitlines():
        if not line:
            continue
        parts = line.split("\t")
        if len(parts) < 12:
            continue
        rows.append(parts)
    if len(rows) < 2:
        return "", 0.0
    header = {name: i for i, name in enumerate(rows[0])}
    level_i = header.get("level", 0)
    left_i = header.get("left", 6)
    top_i = header.get("top", 7)
    width_i = header.get("width", 8)
    height_i = header.get("height", 9)
    conf_i = header.get("conf", 10)
    text_i = header.get("text", 11)
    page_w = page_h = 0
    words = []
    line_words = {}
    line_order = []
    for parts in rows[1:]:
        try:
            level = int(parts[level_i])
        except (IndexError, ValueError):
            continue
        try:
            left = int(parts[left_i])
            top = int(parts[top_i])
            width = int(parts[width_i])
            height = int(parts[height_i])
        except (IndexError, ValueError):
            continue
        if level == 1:
            page_w = max(page_w, width)
            page_h = max(page_h, height)
            continue
        text = parts[text_i].strip() if text_i < len(parts) else ""
        if not text:
            continue
        try:
            conf = float(parts[conf_i])
        except (IndexError, ValueError):
            conf = -1.0
        if conf < MIN_WORD_CONF:
            continue
        words.append((left, top, left + width, top + height))
        # line key: page/block/par/line columns 1..4
        key = tuple(parts[1:5])
        if key not in line_words:
            line_words[key] = []
            line_order.append(key)
        line_words[key].append((left, text))
    lines = []
    for key in line_order:
        ordered = sorted(line_words[key], key=lambda pair: pair[0])
        lines.append(" ".join(t for _x, t in ordered))
    text = "\n".join(lines)
    if page_w <= 0 or page_h <= 0:
        if words:
            page_w = max(r[2] for r in words)
            page_h = max(r[3] for r in words)
        else:
            return "", 0.0
    clipped = []
    for x0, y0, x1, y1 in words:
        x0 = max(0, min(page_w, x0))
        x1 = max(0, min(page_w, x1))
        y0 = max(0, min(page_h, y0))
        y1 = max(0, min(page_h, y1))
        if x1 > x0 and y1 > y0:
            clipped.append((x0, y0, x1, y1))
    area = _union_area(clipped)
    ratio = area / float(page_w * page_h) if page_w > 0 and page_h > 0 else 0.0
    ratio = max(0.0, min(1.0, ratio))
    return text, round(ratio, 4)


def classify_text(text, text_area_ratio=0.0):
    """Keyword/shape classes in memory; returns only category id + ratio."""
    raw_lines = [ln.strip() for ln in (text or "").replace("\r", "\n").split("\n")
                 if ln.strip()]
    folded = _fold(text or "")
    keep_hit = bool(KEEP_RE.search(folded))
    time_lines = sum(1 for ln in raw_lines if TIME_RE.search(ln))
    strong_presence = bool(STRONG_PRESENCE_RE.search(folded))
    weak_presence = bool(WEAK_PRESENCE_RE.search(folded))
    chat_shape = (time_lines >= 3 or strong_presence
                  or (weak_presence and time_lines >= 1))
    if keep_hit and chat_shape:
        category = "review"
    elif keep_hit:
        category = "keep_suggested"
    elif chat_shape:
        category = "chat"
    else:
        category = "screenshot_other"
    try:
        ratio = float(text_area_ratio or 0.0)
    except (TypeError, ValueError):
        ratio = 0.0
    return {"category": category, "text_area_ratio": round(ratio, 4)}


def classify_tsv(tsv_text):
    text, ratio = _parse_tsv(tsv_text)
    return classify_text(text, ratio)


def _run_tsv(path, engine, timeout=OCR_TIMEOUT_S):
    if not engine or not engine.get("path"):
        return None
    if not is_ocr_eligible_path(path):
        return None
    try:
        if ml.is_placeholder(path):
            return None
    except OSError:
        return None
    cmd = [engine["path"], os.path.abspath(path), "stdout",
           "-l", "+".join(engine.get("langs") or ["eng"]),
           "--psm", DEFAULT_PSM, "tsv"]
    try:
        proc = subprocess.run(
            cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, timeout=timeout)
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0 or len(proc.stdout) > MAX_TSV_BYTES:
        return None
    return proc.stdout.decode("utf-8", "replace")


def classify_image(path, engine=None, timeout=OCR_TIMEOUT_S):
    """OCR one eligible image and return {'category', 'text_area_ratio'} or None.

    The recognised text stays in memory and is never returned, logged or
    cached; failures are silent (caller counts them) and never include text.
    """
    if engine is None:
        engine, _reason = detect_engine()
    if not engine:
        return None
    tsv = _run_tsv(path, engine, timeout=timeout)
    if tsv is None:
        return None
    try:
        return classify_tsv(tsv)
    except Exception:  # noqa: BLE001 - never leak OCR text through an error
        return None
