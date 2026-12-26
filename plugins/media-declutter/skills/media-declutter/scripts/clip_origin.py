#!/usr/bin/env python3
"""Pure decision layer for forwarded/motivational/ad/meme videos (#641).

No I/O, no subprocess, no network: like media-dedup social_stamp.decide, it
takes already extracted facts (metadata/vetoes, provenance names, structure
features and burned-text flags) and returns a stable decision.  clip_scan.py
extracts the facts (one local ffmpeg pass per video, optional local OCR only
on unresolved clips).

Rules (media-declutter SPEC.md, card #641):
- keep vetoes (camera or Android make/model, GPS, favorites) win first;
- screen recordings are a separate class and never forwarded-video;
- weak signal families: provenance (downloader/social filename hints),
  structure (static image, slideshow cut rate, black bars), burned-in
  caption/handle/broadcaster/CTA text (OCR), optional speech keywords;
- a clip is listed only with at least two *independent* families, always as
  class `review` / subclass `forwarded video` (never junk-candidate);
- `likely` also needs a strong cue: a downloader file name or a multi-word
  motivational / call-to-action phrase;
- short duration, WhatsApp origin, missing metadata are never signals.

Thresholds are uncalibrated until DECLUTTER-EVAL (#636) measures them.
"""
import re
import unicodedata

VERSION = "2.0.15"

# Uncalibrated structural thresholds (synthetic smoke fixtures only).
STATIC_FREEZE_RATIO_MIN = 0.85
SLIDESHOW_CUT_RATE_MIN = 0.50   # scene cuts per second
BARS_RATIO_MIN = 0.15           # fraction of a frame dimension black-barred

FAMILIES = ("provenance", "structure", "burned_text", "speech")

# Provenance: downloader file names are a strong cue; platform tokens are a
# weak provenance hint.  WhatsApp origin is deliberately absent (forbidden
# lone signal; its re-encoding is shared by own and forwarded clips).
DOWNLOADER_TOKENS = (
    "snaptik", "ssstik", "tikmate", "musicaldown", "tikdown", "snapinsta",
    "igram", "savefrom", "y2mate", "ssyoutube", "yt1s", "y2down", "9convert",
    "fbdown", "x2twitter", "twdown", "instaloader", "tiktokdownloader",
    "savettok", "youtube-dl", "yt-dlp", "co.wuk", "socialdownloader",
)
PLATFORM_TOKENS = (
    "tiktok", "douyin", "kwai", "kuaishou", "instagram", "reels", "facebook",
    "youtube", "shorts", "snapchat", "likee", "vimeo", "twitter",
)

# Multi-word motivational / call-to-action phrases (pt-BR and en).  Matching
# is accent-insensitive; a phrase needs at least two words by construction.
STRONG_PHRASES = (
    "share this", "share this video", "share this with", "send this to",
    "send this video", "link in bio", "follow for more", "follow me",
    "follow us", "like and subscribe", "like subscribe", "subscribe to",
    "subscribe now", "comment below", "comment down", "tag a friend",
    "turn on notifications", "watch till end", "watch until the end",
    "don t give up", "dont give up", "never give up", "you can do it",
    "stay strong", "keep going", "one day or day one",
    "compartilhe", "compartilha", "compartilhe este", "compartilha isso",
    "manda para", "mande para", "envie para", "siga para", "siga o",
    "siga a", "siga nos", "curta e compartilhe", "curte e compartilha",
    "deixa o like", "deixe o like", "ativa o sininho", "ative o sininho",
    "se inscreve", "se inscreva", "inscreva se", "link na bio",
    "assista ate o final", "assista ate", "salve este", "salva esse",
    "marcar um amigo", "marca um amigo",
    "nunca desista", "nao desista", "voce consegue", "voce e capaz",
    "acredite em voce", "acredite em vc", "tudo vai dar certo",
    "tudo e possivel", "forca e fe", "deus tem", "fe em deus",
    "pense positivo", "nao pare", "sempre em frente", "vai dar certo",
    "levanta e anda", "a luta continua",
)
HANDLE_RE = re.compile(r"(?i)(^|\s)[@#][a-z0-9._]{2,}")
URL_RE = re.compile(r"(?i)\b(?:www\.|https?://)?[a-z0-9-]+\.(?:com|net|org|br|io)\b")
DATE_ONLY_RE = re.compile(
    r"(?i)^[^\w]*\d{1,4}[./:-]\d{1,2}[./:-]\d{1,4}(?:[ t,-]+\d{1,2}:\d{2}(?::\d{2})?)?[^\w]*$")


def _fold(text):
    s = unicodedata.normalize("NFKD", str(text or ""))
    s = "".join(ch for ch in s if not unicodedata.combining(ch))
    s = s.lower().replace("\u00a0", " ")
    return re.sub(r"\s+", " ", s).strip()


def _words(text):
    return [w for w in re.split(r"[^a-z0-9]+", _fold(text)) if w]


def provenance_flags(names):
    """Provenance from file/sidecar names (never from WhatsApp origin alone)."""
    downloader = platform = None
    for name in names or ():
        low = _fold(name)
        if not low:
            continue
        for tok in DOWNLOADER_TOKENS:
            if re.search(r"(?<![a-z0-9])%s(?![a-z0-9])" % re.escape(tok), low):
                downloader = tok
                break
        if downloader:
            break
        for tok in PLATFORM_TOKENS:
            if re.search(r"(?<![a-z0-9])%s(?![a-z0-9])" % re.escape(tok), low):
                platform = tok
                break
    return {"downloader": bool(downloader),
            "downloader_token": downloader,
            "platform": bool(platform),
            "platform_token": platform,
            "strong": bool(downloader)}


def classify_burned_text(text):
    """Return flags only (never the raw text; P12 safe to persist).

    A date/time-only overlay produces all-false flags: it is not a caption,
    handle or broadcaster stamp and must not become a second family for a
    noisy tripod shot.
    """
    flags = {"cta": False, "motivational": False, "handle": False,
             "broadcaster": False, "caption": False, "strong": False}
    lines = [ln.strip() for ln in str(text or "").replace("\r", "\n").split("\n")
             if ln.strip()]
    if not lines:
        return flags
    kept = [ln for ln in lines if not DATE_ONLY_RE.match(ln)]
    if not kept:
        return flags
    folded = " ".join(_fold(ln) for ln in kept)
    folded = re.sub(r"[^a-z0-9 ]+", " ", folded)
    folded = re.sub(r"\s+", " ", folded).strip()
    padded = " " + folded + " "
    phrase_hit = False
    for phrase in STRONG_PHRASES:
        if (" " + phrase + " ") in padded:
            phrase_hit = True
            break
    if phrase_hit:
        # CTA vs motivational split is advisory; both are strong cues.
        cta_words = ("share", "send", "link", "follow", "like", "subscribe",
                     "comment", "tag", "compartilh", "manda", "envie", "siga",
                     "curta", "curte", "like", "sininho", "inscrev", "salve",
                     "salva", "marcar", "marca", "assista", "watch")
        if any(w in folded for w in cta_words):
            flags["cta"] = True
        else:
            flags["motivational"] = True
            flags["cta"] = True  # both are strong CTA-like cues (#641)
    words = _words(folded)
    if HANDLE_RE.search(" ".join(kept)) or URL_RE.search(" ".join(kept)):
        flags["handle"] = True
    promo_phrases = ("ao vivo", "live news", "breaking news", "live now",
                     "news channel", "broadcast", "canal", "channel",
                     "noticias", "ultimas noticias", "urgente")
    if any((" %s " % w) in padded for w in promo_phrases):
        flags["broadcaster"] = True
    # A weak caption needs a real line of several words; generic two-word
    # signage / a book title on a static clip must not become a family.
    if len(words) >= 3:
        flags["caption"] = True
    flags["strong"] = bool(flags["motivational"] or flags["cta"])
    return flags


def _families_and_reasons(sig, prov, text_flags):
    families = []
    reasons = []
    strong = []
    # provenance
    if prov.get("downloader"):
        families.append("provenance")
        reasons.append("video_provenance_downloader")
        strong.append("downloader_name")
    elif prov.get("platform"):
        families.append("provenance")
        reasons.append("video_provenance_platform")
    # structure
    struct = []
    freeze_ratio = sig.get("freeze_ratio")
    if isinstance(freeze_ratio, (int, float)) and float(freeze_ratio) >= STATIC_FREEZE_RATIO_MIN:
        struct.append("static")
    cut_rate = sig.get("cut_rate")
    if isinstance(cut_rate, (int, float)) and float(cut_rate) >= SLIDESHOW_CUT_RATE_MIN:
        struct.append("slideshow")
    if sig.get("pillarbox"):
        struct.append("bars")
    if struct:
        families.append("structure")
        reasons.extend("video_structure_%s" % s for s in sorted(set(struct)))
    # burned text (OCR flags only; missing OCR just means no flags)
    if text_flags and any(text_flags.get(k) for k in
                          ("cta", "motivational", "handle", "broadcaster", "caption")):
        families.append("burned_text")
        for key, tok in (("cta", "video_text_cta"),
                         ("motivational", "video_text_motivational"),
                         ("handle", "video_text_handle"),
                         ("broadcaster", "video_text_broadcaster"),
                         ("caption", "video_text_caption")):
            if text_flags.get(key):
                reasons.append(tok)
        if text_flags.get("cta") or text_flags.get("motivational"):
            strong.append("motivational_or_cta_phrase")
    # optional speech keywords (missing speech removes this signal only)
    if sig.get("speech_keyword"):
        families.append("speech")
        reasons.append("video_speech_keyword")
    return families, reasons, strong


def decide(sig):
    """Return the stable decision for one clip.

    sig keys (all optional): vetoes (list), screen_recording (bool),
    names/provenance (via provenance_flags or downloader/platform booleans),
    freeze_ratio, cut_rate, pillarbox, burned_text (flags dict), speech_keyword.
    """
    sig = sig or {}
    vetoes = sorted(set(sig.get("vetoes") or []))
    if vetoes:
        return {"listed": False, "class": "keep", "subclass": "", "verdict": None,
                "families": [], "strong_cues": [], "reasons": vetoes}
    if sig.get("screen_recording"):
        return {"listed": True, "class": "review", "subclass": "screen_recording",
                "verdict": "review", "families": ["screen_recording"],
                "strong_cues": [],
                "reasons": ["screen_recording_name:%s" % sig.get("screen_recording_token")
                            if sig.get("screen_recording_token")
                            else "screen_recording"]}
    prov = {"downloader": bool(sig.get("downloader")),
            "platform": bool(sig.get("platform"))}
    if sig.get("provenance"):
        prov = sig["provenance"]
    text_flags = sig.get("burned_text") or {}
    families, reasons, strong = _families_and_reasons(sig, prov, text_flags)
    if len(set(families)) < 2:
        return {"listed": False, "class": "keep", "subclass": "", "verdict": None,
                "families": sorted(set(families)), "strong_cues": sorted(set(strong)),
                "reasons": reasons}
    verdict = "likely" if strong else "review"
    reasons = ["video_%s" % verdict] + reasons
    reasons.append("video_families:%s" % "+".join(sorted(set(families))))
    return {"listed": True, "class": "review", "subclass": "forwarded video",
            "verdict": verdict, "families": sorted(set(families)),
            "strong_cues": sorted(set(strong)), "reasons": reasons}