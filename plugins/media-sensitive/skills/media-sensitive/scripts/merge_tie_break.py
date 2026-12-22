#!/usr/bin/env python3
"""Merge opt-in agent tie-break verdicts (S06). Suggests only, never applies.

Usage:
  merge_tie_break.py REVIEW_QUEUE_JSON AGENT_VERDICTS_JSON [--delete-export]

REVIEW_QUEUE_JSON is the `review_queue.json` written by
`scan.py --export-review` (schema 2: unit ids + frame images/instants only;
schema 1 queues from the same tool are still accepted; both must carry
`"tool": "media-sensitive-tie-break"`). It lives next to `frames/`,
`review_sources.json` (local file paths: never send that file anywhere) and
a `.tie-break-export` marker. AGENT_VERDICTS_JSON is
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
- A verdict whose model does not mention the consented queue provider merges
  with a stderr warning (naming conventions vary, so it stays a warning).
- Queue units without a verdict keep `review` (missing is not an error).
- `--delete-export` removes the tool-named `frames/*.jpg`, `frames/` (when
  empty afterwards), `review_queue.json` and `review_sources.json` (private
    local paths); only `tie_break_suggestions.json` stays, now carrying the
    queue digest (`queue_sha256`) instead of any local path. Anything else
    found in `frames/` is preserved, never deleted. The export dir must carry
    the `.tie-break-export` marker and `frames/` must not be a symlink. The
    suggestions are recorded FIRST (atomic write); only then are the queue
    and sources deleted: a failed write records nothing and leaves the
    export in place (exit 2, fix and retry), while a failed cleanup keeps
    the recorded suggestions and refuses (exit 2, remove the leftovers by
    hand).
- If you suspect sexual content involving a child: STOP, do not export,
  share or keep investigating; report to your local authorities.

Standard library only. Never uses the network. Exit 0 merges, 2 refuses.
"""
import argparse
import hashlib
import json
import os
import re
import sys
from typing import NoReturn

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import medialib as ml  # noqa: E402

VERDICTS = ("adult", "not_adult", "abstain")
SUGGESTION = {"adult": "suggest_sensitive", "not_adult": "suggest_safe",
              "abstain": "stays_review"}
TOOL = "media-sensitive-tie-break"
EXPORT_FRAME_RE = r"^[0-9a-f]{16}_[0-9]+\.jpg$"


def load_json(path):
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def refuse(msg) -> NoReturn:
    """Refuse loudly: same message style as before, but exit 2 (see docstring)."""
    sys.stderr.write("%s\n" % msg)
    raise SystemExit(2)


def main(argv=None):
    ml.fix_stdio()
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
    if not isinstance(queue, dict) or queue.get("schema") not in (1, 2) \
            or not isinstance(queue.get("units"), list):
        refuse("refusing %s: not a media-sensitive-tie-break queue (schema 1 or 2)" % a.queue)
    if queue.get("tool") != TOOL:
        refuse("refusing %s: not a media-sensitive-tie-break export (missing tool marker)" % a.queue)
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
        if isinstance(conf, bool) or not isinstance(conf, (int, float)):
            refuse("refusing %s: id %r needs confidence 0..1 (a number, not true/false)" % (a.verdicts, vid))
        try:
            conf_f = float(conf)
        except (OverflowError, ValueError):
            refuse("refusing %s: id %r needs confidence 0..1 (not representable)" % (a.verdicts, vid))
        if not 0.0 <= conf_f <= 1.0:
            refuse("refusing %s: id %r needs confidence 0..1 (a number, not true/false)" % (a.verdicts, vid))
        if not isinstance(model, str) or not model.strip():
            refuse("refusing %s: id %r needs a model id" % (a.verdicts, vid))
        suggestions.append({"id": vid, "suggestion": SUGGESTION[verdict],
                            "verdict": verdict, "confidence": conf_f,
                            "model": model.strip()})
    consented = (queue.get("provider") or "").strip()
    for s in suggestions:
        m, p = s["model"].casefold(), consented.casefold()
        if consented and p not in m and m not in p:
            sys.stderr.write("warning: verdict id %r model %r does not mention the "
                             "consented provider %r - merging anyway\n" % (s["id"], s["model"], consented))
    have = {s["id"] for s in suggestions}
    for uid in sorted(queued):
        if uid not in have:
            suggestions.append({"id": uid, "suggestion": "stays_review",
                                "verdict": "abstain", "confidence": 0.0,
                                "model": "none (no verdict)"})
    suggestions.sort(key=lambda s: s["id"])
    try:
        with open(a.queue, "rb") as fh:
            queue_sha256 = hashlib.sha256(fh.read()).hexdigest()
    except OSError as exc:
        refuse("cannot read review queue %s: %s" % (a.queue, exc))
    out = {"schema": 1, "tool": "media-sensitive-tie-break-suggestions",
           "queue_name": os.path.basename(os.path.abspath(a.queue)),
           "queue_sha256": queue_sha256, "suggestions": suggestions}
    out_path = os.path.join(os.path.dirname(os.path.abspath(a.queue)),
                            "tie_break_suggestions.json")
    frames_dir = None
    if a.delete_export:
        # validate BEFORE anything is recorded: these refusals delete nothing
        export_root = os.path.dirname(os.path.abspath(a.queue))
        try:
            with open(os.path.join(export_root, ".tie-break-export"), encoding="utf-8") as fh:
                marker = json.load(fh)
        except (OSError, ValueError):
            marker = None
        if not isinstance(marker, dict) or marker.get("tool") != TOOL:
            refuse("refusing --delete-export: %s is not a tie-break export dir "
                   "(missing .tie-break-export marker - remove it by hand)" % export_root)
        frames_dir = os.path.join(export_root, "frames")
        if os.path.islink(frames_dir):
            refuse("refusing --delete-export: %s is a symlink - remove it by hand" % frames_dir)
        elif os.path.lexists(frames_dir) and not os.path.isdir(frames_dir):
            refuse("refusing --delete-export: %s is not a directory - remove it by hand"
                   % frames_dir)
    # record the suggestions FIRST (atomic tmp + replace): a failed write must
    # never cost the private export (the old delete-first order lost everything
    # on a full disk). Only then are the queue and sources deleted.
    tmp_out = out_path + ".tmp"
    try:
        with open(tmp_out, "w", encoding="utf-8") as fh:
            json.dump(out, fh, indent=1, sort_keys=True, ensure_ascii=False)
            fh.write("\n")
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_out, out_path)
    except OSError as exc:
        try:
            os.remove(tmp_out)
        except OSError:
            pass
        refuse("could not record the suggestions (%s); the export was left in place - fix and retry" % exc)
    leftover = None
    if a.delete_export:
        export_root = os.path.dirname(os.path.abspath(a.queue))
        fatal = []
        if os.path.isdir(frames_dir):
            for n in sorted(os.listdir(frames_dir)):
                if re.match(EXPORT_FRAME_RE, n.lower()) is None:
                    continue
                try:
                    os.remove(os.path.join(frames_dir, n))
                except OSError as exc:
                    fatal.append("frames/%s: %s" % (n, exc))
            try:
                os.rmdir(frames_dir)
            except OSError as exc:
                leftover = "frames: %s" % exc
        for name in ("review_queue.json", "review_sources.json"):
            try:
                os.remove(os.path.join(export_root, name))
            except FileNotFoundError:
                pass
            except OSError as exc:
                fatal.append("%s: %s" % (name, exc))
        if fatal:
            refuse("suggestions recorded at %s, but the private export was NOT fully deleted "
                   "(%s); remove it by hand" % (out_path, "; ".join(fatal)))
    if leftover:
        sys.stderr.write("warning: private export merged, but %s left in place "
                         "(only tool-named frames are removed)\n" % leftover)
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
