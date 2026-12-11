#!/usr/bin/env python3
"""Merge opt-in agent tie-break verdicts (S06). Suggests only, never applies.

Usage:
  merge_tie_break.py REVIEW_QUEUE_JSON AGENT_VERDICTS_JSON [--delete-export]

REVIEW_QUEUE_JSON is the `review_queue.json` written by
`scan.py --export-review` (lives next to `frames/`). AGENT_VERDICTS_JSON is
written by the host agent after showing those frames to the named remote
provider with the user's per-run consent:

  {"verdicts": [{"id": "<unit id>", "verdict": "adult|not_adult|abstain",
                 "confidence": 0.0..1.0, "model": "<model id>"}, ...]}

Rules:
- `adult` suggests `sensitive`, `not_adult` suggests `safe`, `abstain`
  keeps `review`. Suggestions never rewrite `plan.json`: the user decides
  in `review.csv` as usual.
- Every verdict id must exist in the queue; unknown ids, duplicate ids,
  bad verdicts, out-of-range confidence or an empty model are refused.
- Queue units without a verdict keep `review` (missing is not an error).
- `--delete-export` removes the `frames/` dir and `review_queue.json`
  (private local paths) after a successful merge; only
  `tie_break_suggestions.json` stays.
- If you suspect sexual content involving a child: STOP, do not export,
  share or keep investigating; report to your local authorities.

Standard library only. Never uses the network. Exit 0 merges, 2 refuses.
"""
import argparse
import json
import os
import shutil
import sys
from typing import NoReturn

VERDICTS = ("adult", "not_adult", "abstain")
SUGGESTION = {"adult": "suggest_sensitive", "not_adult": "suggest_safe",
              "abstain": "stays_review"}


def load_json(path):
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def refuse(msg) -> NoReturn:
    """Refuse loudly: same message style as before, but exit 2 (see docstring)."""
    sys.stderr.write("%s\n" % msg)
    raise SystemExit(2)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("queue")
    ap.add_argument("verdicts")
    ap.add_argument("--delete-export", action="store_true")
    a = ap.parse_args(argv)

    try:
        queue = load_json(a.queue)
    except (OSError, ValueError) as exc:
        refuse("cannot read review queue %s: %s" % (a.queue, exc))
    if not isinstance(queue, dict) or queue.get("schema") != 1 \
            or not isinstance(queue.get("units"), list):
        refuse("refusing %s: not a media-sensitive-tie-break queue (schema 1)" % a.queue)
    queued = {}
    for u in queue["units"]:
        if not isinstance(u, dict) or not isinstance(u.get("id"), str) or not u["id"]:
            refuse("refusing %s: queue has a unit without a string id" % a.queue)
        if u["id"] in queued:
            refuse("refusing %s: duplicate queue id %r" % (a.queue, u["id"]))
        queued[u["id"]] = u

    try:
        doc = load_json(a.verdicts)
    except (OSError, ValueError) as exc:
        refuse("cannot read verdicts %s: %s" % (a.verdicts, exc))
    verdicts = doc.get("verdicts") if isinstance(doc, dict) else None
    if not isinstance(verdicts, list):
        refuse("refusing %s: need {\"verdicts\": [...]}" % a.verdicts)
    seen, suggestions = set(), []
    for v in verdicts:
        if not isinstance(v, dict):
            refuse("refusing %s: every verdict must be an object" % a.verdicts)
        vid, verdict = v.get("id"), v.get("verdict")
        conf, model = v.get("confidence"), v.get("model")
        if not isinstance(vid, str) or not vid:
            refuse("refusing %s: every verdict needs a string unit id" % a.verdicts)
        if vid in seen:
            refuse("refusing %s: duplicate verdict id %r" % (a.verdicts, vid))
        seen.add(vid)
        if vid not in queued:
            refuse("refusing %s: unknown unit id %r (not in the review queue)" % (a.verdicts, vid))
        if verdict not in VERDICTS:
            refuse("refusing %s: id %r needs verdict adult|not_adult|abstain" % (a.verdicts, vid))
        if isinstance(conf, bool) or not isinstance(conf, (int, float)) \
                or not 0.0 <= float(conf) <= 1.0:
            refuse("refusing %s: id %r needs confidence 0..1 (a number, not true/false)" % (a.verdicts, vid))
        if not isinstance(model, str) or not model.strip():
            refuse("refusing %s: id %r needs a model id" % (a.verdicts, vid))
        suggestions.append({"id": vid, "suggestion": SUGGESTION[verdict],
                            "verdict": verdict, "confidence": float(conf),
                            "model": model.strip()})
    have = {s["id"] for s in suggestions}
    for uid in sorted(queued):
        if uid not in have:
            suggestions.append({"id": uid, "suggestion": "stays_review",
                                "verdict": "abstain", "confidence": 0.0,
                                "model": "none (no verdict)"})
    suggestions.sort(key=lambda s: s["id"])
    out = {"schema": 1, "tool": "media-sensitive-tie-break-suggestions",
           "queue": os.path.abspath(a.queue), "suggestions": suggestions}
    out_path = os.path.join(os.path.dirname(os.path.abspath(a.queue)),
                            "tie_break_suggestions.json")
    with open(out_path, "w", encoding="utf-8") as fh:
        json.dump(out, fh, indent=1, sort_keys=True, ensure_ascii=False)
        fh.write("\n")
    if a.delete_export:
        export_root = os.path.dirname(os.path.abspath(a.queue))
        problems = []
        try:
            shutil.rmtree(os.path.join(export_root, "frames"))
        except FileNotFoundError:
            pass
        except OSError as exc:
            problems.append("frames: %s" % exc)
        try:
            os.remove(os.path.abspath(a.queue))
        except FileNotFoundError:
            pass
        except OSError as exc:
            problems.append("review_queue.json: %s" % exc)
        if problems:
            refuse("merged %d verdict(s) but could not delete the private export (%s)" %
                   (len(verdicts), "; ".join(problems)))
    counts = {}
    for s in suggestions:
        counts[s["suggestion"]] = counts.get(s["suggestion"], 0) + 1
    print("merged %d verdict(s): %s -> %s" % (
        len(verdicts),
        ", ".join("%s=%d" % (k, counts.get(k, 0)) for k in
                  ("suggest_sensitive", "suggest_safe", "stays_review")),
        out_path))
    return 0


if __name__ == "__main__":
    sys.exit(main())
