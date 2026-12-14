"""Tier rules for media-sensitive (pure functions, standard library only).

Recalibrated on the user's own labels (issue #141, card S-TIE; feeds S04 #46):
2 sensitive confirmed (both models agree) and 7 keep (at most shirtless people,
no nudity) per the owner's final verdicts. Cut on the second opinion
(issue #177, card S-TIE2; feeds S04 #46): the 114-point owner-labelled review
sample shows an absent second opinion or one below 0.30 never accompanies a
sensitive item (41/114 cut, all not_sensitive, 0 misses; lowest sensitive
second 0.3577, highest cut second 0.2058). Structure (fixed):
  sensitive = both models agree (detector core region AND second opinion), never one alone
  review    = detector suggestive AND second opinion corroborates (>= 0.30)
  safe      = otherwise (including a missing second opinion or one below 0.30)
Scores of different models are never averaged.
"""

RANK = {"safe": 0, "review": 1, "sensitive": 2}

BASE = {
    # sensitive: (det_core >= A and second >= B) or (det_core >= C and second >= D)
    "sens_det": 0.60, "sens_second": 0.50, "strong_det": 0.85, "strong_second": 0.30,
    # review: det_core >= E, det_body >= F,
    #         or (det_core >= G and second >= H): moderate detector + corroborating second.
    # Covered-region scores alone never flag: covered without exposed-detector
    # support is the swimwear/underwear false-positive pattern (#141 R1/R2).
    # A lone high second opinion without detector support is likewise safe
    # (#141 R1/R2/R6/R7: second-opinion false positives up to 1.00).
    "rev_det": 0.65, "rev_body": 0.50,
    "rev_corr_det": 0.50, "rev_corr_second": 0.30,
}


def thresholds(sensitive_at=None, review_at=None):
    """`--sensitive-at` = det_core needed for `sensitive` (default 0.60); `--review-at` = det_core
    for `review` (default 0.65). The other constants scale by the same ratio so the structure
    stays fixed (lower = stricter = more files flagged)."""
    fs = 1.0 if sensitive_at is None else float(sensitive_at) / BASE["sens_det"]
    fr = 1.0 if review_at is None else float(review_at) / BASE["rev_det"]
    th = {}
    for k in ("sens_det", "sens_second", "strong_det", "strong_second"):
        th[k] = min(1.0, BASE[k] * fs)
    for k in ("rev_det", "rev_body", "rev_corr_det", "rev_corr_second"):
        th[k] = min(1.0, BASE[k] * fr)
    return th


def frame_tier(f, th):
    """f: dict with det_core, det_body, det_covered (floats) and second (float or None)."""
    core = f.get("det_core") or 0.0
    body = f.get("det_body") or 0.0
    # det_covered is reported but never flags on its own (#141: covered-only
    # with a low exposed detector is safe).
    second = f.get("second")
    if second is not None:
        if (core >= th["sens_det"] and second >= th["sens_second"]) or \
           (core >= th["strong_det"] and second >= th["strong_second"]):
            return "sensitive"
    # S-TIE2 (#177): a missing second opinion or one below 0.30 never flags,
    # even with a strong detector alone - the 114-point owner-labelled sample
    # cuts 41 review items this way with 0 misses.
    if second is None or second < 0.30:
        return "safe"
    if core >= th["rev_det"] or body >= th["rev_body"]:
        return "review"
    if core >= th["rev_corr_det"] and second >= th["rev_corr_second"]:
        return "review"
    return "safe"


def is_very_strong(f, th):
    return (f.get("det_core") or 0.0) >= th["strong_det"]


def distinct_hits(times, min_gap=1.0):
    """Count hit instants at least min_gap seconds apart (greedy over sorted times)."""
    n, last = 0, None
    for t in sorted(times):
        if last is None or t - last >= min_gap:
            n += 1
            last = t
    return n


def unit_tier(frames, th, is_video):
    """frames: list of dicts with t, tier (from frame_tier) and scores.
    Image: highest frame tier. Video: `sensitive` needs >= 2 distinct hit frames (>= 1 s apart)
    or one hit frame that is very strong; a lone weaker hit is downgraded to `review`.
    Returns (tier, reason)."""
    if not frames:
        return "review", "no frame could be decoded - not scanned"
    top = max((f["tier"] for f in frames), key=RANK.get)
    if not is_video or top != "sensitive":
        return top, ("both models agree" if top == "sensitive" else
                     "one model suggestive" if top == "review" else "no model flagged it")
    hits = [f for f in frames if f["tier"] == "sensitive"]
    if distinct_hits([f["t"] for f in hits]) >= 2:
        return "sensitive", "%d hit frames, both models agree" % len(hits)
    if any(is_very_strong(f, th) for f in hits):
        return "sensitive", "one very strong frame, both models agree"
    return "review", "single weak hit frame in a video (needs >= 2 hit frames >= 1 s apart)"
