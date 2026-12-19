#!/usr/bin/env python3
"""Cross-root duplicate report (issue #208): the same capture in N sources.

Reads a dedup plan.json (produced by scanning several roots, e.g. Takeout,
iCloud and WhatsApp exports) and reports, for every exact/same group whose
members span 2+ roots, which source wins (the keeper's source) and why each
loser lost (the keeper rule reason from plan.json).

Read-only: the plan file and the report output are the only files touched.
Scanned roots are never modified, and --out inside a root is refused.

Usage:
    python3 -I scripts/cross_root_report.py PLAN_DIR/plan.json [--out FILE]
        [--source NAME=PATH ...]

--source labels one root (repeatable); the default label is the root's own
folder name, extended with parent folders while another root shares that
name, so two `Photos` roots stay distinct. Writes FILE (default:
cross_root_report.csv next to plan.json) plus a stdout summary with the
per-source keeper-win tally.
"""
import csv
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import medialib as ml  # noqa: E402

CSV_COLUMNS = ["group", "tier", "n_sources", "keeper_path", "keeper_source",
               "member_path", "member_source", "member_action", "reason"]


def fail(msg):
    print(f"cross_root_report: {msg}", file=sys.stderr)
    sys.exit(2)


def fix_stdio():  # native Windows consoles (cp1252) must not crash on CJK paths
    try:
        for stream in (sys.stdout, sys.stderr):
            if hasattr(stream, "reconfigure"):
                stream.reconfigure(encoding="utf-8", errors="backslashreplace")
    except Exception:
        pass


def _ends_with(path, cand):
    # PATH-P11: compare canonically (NFC + casefold) like norm() below, never
    # os.path.normcase (identity on macOS and POSIX, so an NFD- or
    # case-variant root never matched its own label or members).
    p = ml.nfc(os.path.normpath(path)).casefold()
    c = ml.nfc(os.path.normpath(cand)).casefold()
    return p == c or p.endswith(os.sep + c)


def default_label(root, roots=()):
    """Default source label for a root: its folder name, unless another root
    shares that name - then parent folders are prepended until the label is
    unique (the longest chain wins), so two `Photos` roots never collapse
    into one source. Deterministic in the root paths, not in walk order.
    Labels are NFC (one label for the NFC/NFD spellings of the same folder)
    and never absolute paths (P12: the stdout tally is shareable)."""
    parts = []
    head = os.path.normpath(root)
    while True:
        head, tail = os.path.split(head)
        if not tail:
            break
        parts.append(tail)
    if not parts:
        return root
    base = ml.nfc(parts[0])
    me = norm(root)
    fold = base.casefold()
    others = [r for r in (roots or ())
              if norm(r) != me and ml.nfc(os.path.basename(os.path.normpath(r))).casefold() == fold]
    if not others:
        return base
    for k in range(2, len(parts) + 1):
        cand = os.path.join(*reversed(parts[:k]))
        if not any(_ends_with(r, cand) for r in others):
            return ml.nfc(cand)
    # Full-chain collision (a root that is a bare name another root ends
    # with): the old code fell back to the absolute path. Disambiguate by
    # index instead, deterministic in the root paths.
    order = sorted(norm(r) for r in (roots or ()))
    return "%s #%d" % (base, order.index(me) + 1)


def norm(p):
    # PATH-P11: normcase is identity on macOS (and POSIX), so a root spelled
    # with different case or NFD bytes never matched its own label or members.
    # Canonical key: realpath + NFC + casefold (shared helper, fail-closed).
    return ml.norm_path_key(p)


def inside(path, root):
    """True when path is root itself or below it (separator-aware)."""
    try:
        return ml.path_inside(path, root)
    except (ValueError, OSError):
        return False


def parse_args(argv):
    a = {"plan": None, "out": None, "labels": {}}
    i = 0
    while i < len(argv):
        x = argv[i]
        if x in ("-h", "--help"):
            print(__doc__)
            sys.exit(0)
        if x == "--out":
            if i + 1 >= len(argv):
                fail("--out needs a file path")
            a["out"] = argv[i + 1]
            i += 2
            continue
        if x == "--source":
            if i + 1 >= len(argv) or "=" not in argv[i + 1]:
                fail("--source needs NAME=PATH")
            name, path = argv[i + 1].split("=", 1)
            if not name or not path:
                fail("--source needs NAME=PATH")
            a["labels"][norm(path)] = name
            i += 2
            continue
        if x.startswith("--"):
            fail(f"unknown option {x}")
        if a["plan"] is not None:
            fail("only one plan.json is accepted")
        a["plan"] = x
        i += 1
    if a["plan"] is None:
        print(__doc__)
        sys.exit(2)
    if a["out"] is None:
        a["out"] = os.path.join(os.path.dirname(os.path.abspath(a["plan"])),
                                "cross_root_report.csv")
    return a


def label_for(root, labels, roots=()):
    if norm(root) in labels:
        return labels[norm(root)]
    return default_label(root, roots)


def source_of(path, member_root, roots, labels):
    """Source label for one member: its recorded root first, else the longest
    matching root prefix; '?' when the path sits under no known root."""
    if member_root:
        return label_for(member_root, labels, roots)
    best = None
    for r in roots:
        if inside(path, r) and (best is None or len(r) > len(best)):
            best = r
    if best is None:
        return "?"
    return label_for(best, labels, roots)


def cross_root_rows(plan, labels):
    """(rows, summary) for groups spanning 2+ roots. Pure function of plan."""
    roots = plan["roots"]
    # Keys arrive norm()ed from the CLI but raw from direct callers (tests);
    # norm() is idempotent, so normalize once: an un-normalized key (case,
    # NFD or symlink variant) would otherwise miss its explicit label and
    # fall back to the basename ('icloud' != 'iCloud').
    labels = {norm(k): v for k, v in labels.items()}
    rows = []
    wins = {}
    single = 0
    for n, g in enumerate(plan["groups"], 1):
        members = g["members"]
        srcs = {source_of(m["path"], m.get("root"), roots, labels)
                for m in members}
        if len(srcs) < 2:
            single += 1
            continue
        keep = next(m for m in members if m["keeper"])
        ksrc = source_of(keep["path"], keep.get("root"), roots, labels)
        wins[ksrc] = wins.get(ksrc, 0) + 1
        for m in sorted(members, key=lambda m: os.path.normpath(m["path"])):
            if m.get("reference"):
                action = "reference"
            elif m["keep"]:
                action = "KEEP"
            else:
                action = "quarantine"
            rows.append({
                "group": n, "tier": g["tier"], "n_sources": len(srcs),
                "keeper_path": keep["path"], "keeper_source": ksrc,
                "member_path": m["path"],
                "member_source": source_of(m["path"], m.get("root"),
                                           roots, labels),
                "member_action": action, "reason": m.get("why") or m.get("reason", "")})
    summary = {"groups": len(plan["groups"]),
               "exact": sum(1 for g in plan["groups"] if g["tier"] == "exact"),
               "same": sum(1 for g in plan["groups"] if g["tier"] == "same"),
               "cross_root": len(plan["groups"]) - single,
               "single_source": single, "roots": len(roots), "wins": wins}
    return rows, summary


def load_plan(path):
    try:
        with open(path, encoding="utf-8") as f:
            plan = json.load(f)
    except (OSError, ValueError) as e:
        fail(f"cannot read plan.json: {e}")
    if not isinstance(plan, dict) or plan.get("schema") != 2:
        fail("not a media-dedup plan.json (schema 2)")
    if not isinstance(plan.get("roots"), list) or \
            not isinstance(plan.get("groups"), list):
        fail("plan.json misses roots/groups")
    for g in plan["groups"]:
        if not isinstance(g, dict) or "members" not in g or "tier" not in g:
            fail("plan.json has a malformed group")
        if not any(m.get("keeper") for m in g["members"]):
            fail("plan.json has a group without a keeper")
    return plan


def main(argv):
    fix_stdio()
    a = parse_args(argv)
    ml.refuse_if_photos_library(a["out"], what="--out")
    plan = load_plan(a["plan"])
    for r in plan["roots"]:
        if inside(os.path.abspath(a["out"]), r):
            fail(f"--out is inside scanned root {r}: refusing")
    rows, s = cross_root_rows(plan, a["labels"])
    with open(a["out"], "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=CSV_COLUMNS)
        w.writeheader()
        w.writerows(rows)
    tally = ", ".join(f"{k} {v}" for k, v in
                      sorted(s["wins"].items(), key=lambda kv: (-kv[1], kv[0])))
    print(f"groups: {s['groups']} (exact {s['exact']}, same {s['same']}); "
          f"cross-root: {s['cross_root']} spanning 2+ of {s['roots']} roots")
    print(f"keeper wins: {tally if tally else 'none'}")
    print(f"single-source groups skipped: {s['single_source']}")
    print(f"report: {a['out']}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
