#!/usr/bin/env python3
"""Pre-apply disk forecast from a sibling plan.json (SPACE-PLAN #207). READ-ONLY.

Usage:
  python3 -I space_plan.py PLAN_JSON [--mode copy|move]
      [--disposition rename|move|quarantine] [--dest DIR]
      [--quarantine DIR] [--backup-dir DIR] [--output replace|beside]

Reads the exact byte counts already in the plan (no tree walk) and reports,
per target volume, needed vs free bytes. Text on stdout (counts + GiB only,
never file names: safe to paste into PRs and CI logs); the exit code is the
CI gate:

  0  fits (every charged volume: free >= need + 1 GiB margin)
  7  at least one volume short (same code as consolidate EXIT_SPACE)
  2  usage error, unreadable file, or unknown plan format

Plan kinds are auto-detected:

  media-organize (schema 1): copy charges every op size on the dst volume;
    move charges only cross-volume ops (same-volume renames need nothing).
  media-dedup (schema 2): losers (+ sidecars/live partners) move to quarantine
    (--quarantine, else scan_options.quarantine, else <root>/_duplicados);
    same-volume quarantines are renames (0).
  media-sensitive (schema 1): rename needs nothing (in place); move/quarantine
    charge unit files (+ sidecars) on the --dest volume (DEST/_sensivel/...).
  media-convert (version 1): replace with a backup on another volume charges the
  originals there (+ biggest temp on the target); with the backup on the same
  volume (rename) the new bytes are the converted outputs (estimated as the
  source size) plus the biggest temp; beside charges every estimated output
  there. Reports the space after release too. The estimate mirrors apply.py's
  "2x size + 1 GiB" per-item refusal at plan level.

macOS + Windows: standard library only (shutil.disk_usage, os.stat st_dev).
SPACE_PLAN_TEST_FREE fakes free bytes in tests (same seam as consolidate's
CONSOLIDATE_TEST_STATVFS_FREE).
"""
import argparse
import json
import os
import shutil
import sys
from collections import Counter

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import medialib as ml  # noqa: E402

GIB = 1 << 30
MARGIN = GIB  # same 1 GiB margin consolidate check_space applies

EXIT_OK, EXIT_SPACE, EXIT_USAGE = 0, 7, 2

CONVERT_WORK_CLASSES = ("remux", "reencode")


def _growth_entry(plan, item):
    """(factor, low, high) forecast entry for one convert item (#597).

    Uses the plan's growth_forecast by source codec; old plans without it keep
    the source-size estimate (factor 1.0).
    """
    if item.get("class") != "reencode":
        return 1.0, 1.0, 1.0
    fc = plan.get("growth_forecast") if isinstance(plan, dict) else None
    codecs = fc.get("codecs") if isinstance(fc, dict) else None
    codec = ((item.get("video") or {}).get("codec_name") or "unknown").lower()
    plan_profile = ((plan.get("settings") or {}).get("profile")
                    if isinstance(plan, dict) else None) or "compat"
    prof = (item.get("profile") or plan_profile).lower()
    ent = None
    if isinstance(codecs, dict):
        if prof != str(plan_profile).lower():
            ent = codecs.get("%s@%s" % (codec, prof))
        if ent is None:
            ent = codecs.get(codec) or (fc.get("default") if isinstance(fc, dict) else None)
    if not isinstance(ent, dict):
        ent = {"factor": 1.0, "low": 1.0, "high": 1.0}
    return (float(ent.get("factor", 1.0)), float(ent.get("low", 1.0)),
            float(ent.get("high", 1.0)))


def _est_out(plan, item):
    size = item.get("size") or 0
    factor, _low, _high = _growth_entry(plan, item)
    return int(round(size * factor))


def eprint(msg):
    sys.stderr.write(str(msg) + "\n")
    sys.stderr.flush()


def _existing(path):
    """Nearest existing ancestor of path (abspath). Always returns a path."""
    cur = os.path.abspath(path)
    while not os.path.exists(cur):
        parent = os.path.dirname(cur)
        if parent == cur:
            break
        cur = parent
    return cur


def _vol_key(path):
    """Volume identity of path: device number, else the drive anchor.

    os.stat st_dev identifies the volume on POSIX and on Windows (per drive);
    the anchor fallback only fires when nothing exists to stat.
    """
    try:
        return ("dev", os.stat(_existing(path)).st_dev)
    except OSError:
        drive, _ = os.path.splitdrive(os.path.abspath(path))
        return ("anchor", (drive or os.sep).lower())


def _anchor(path):
    """Display root of path's volume: `C:\\` on Windows, `/` on POSIX."""
    drive, _ = os.path.splitdrive(os.path.abspath(path))
    if drive:
        return drive + os.sep
    return os.sep


def same_volume(a, b):
    return _vol_key(a) == _vol_key(b)


def free_bytes(path):
    override = os.environ.get("SPACE_PLAN_TEST_FREE")
    if override is not None:  # tests only: fake a nearly-full disk
        try:
            return int(override)
        except ValueError:
            return 0
    try:
        return shutil.disk_usage(_existing(path)).free
    except OSError:
        return 0


def _gb(n):
    return n / GIB


class _Need(object):
    """Needed bytes per volume key, with a display anchor each.

    Persistent charges (backups, copies, quarantines) SUM per volume; the
    transient convert temp file is a PEAK (the biggest 2x item). The volume
    need is charge_sum + peak_max: while the temp exists the backups are
    still on disk, so on one shared volume both count (SPEC 7.5). Separate
    counters keep diff-volume plans identical (peak on the target volume
    only) while fixing the same-volume collapse where max(sum, peak)
    silently dropped the smaller side.
    """

    def __init__(self):
        self.bytes = {}
        self.peaks = {}
        self.anchor = {}
        self.sample = {}
        self.files = 0
        self.planned = 0

    def charge(self, path, size):
        key = _vol_key(os.path.dirname(os.path.abspath(path)))
        self.bytes[key] = self.bytes.get(key, 0) + size
        self.anchor.setdefault(key, _anchor(path))
        self.sample.setdefault(key, path)

    def peak(self, path, size):
        """Transient peak (convert temp file): keep the max, not the sum."""
        key = _vol_key(os.path.dirname(os.path.abspath(path)))
        self.peaks[key] = max(self.peaks.get(key, 0), size)
        self.anchor.setdefault(key, _anchor(path))
        self.sample.setdefault(key, path)

    def need(self):
        """{volume key: charge_sum + peak_max} (SPEC 7.5)."""
        out = dict(self.bytes)
        for key, peak in self.peaks.items():
            out[key] = out.get(key, 0) + peak
            self.anchor.setdefault(key, self.anchor.get(key, "?"))
        return out


def _kind(plan):
    if not isinstance(plan, dict):
        return None
    if plan.get("tool") == "media-organize" and plan.get("schema") == 1 \
            and isinstance(plan.get("operations"), list):
        return "organize"
    if plan.get("schema") == 2 and isinstance(plan.get("manifest"), dict) \
            and isinstance(plan.get("groups"), list):
        return "dedup"
    if plan.get("tool") == "media-sensitive" and plan.get("schema") == 1 \
            and isinstance(plan.get("units"), list):
        return "sensitive"
    if isinstance(plan.get("items"), list) and isinstance(plan.get("settings"), dict):
        return "convert"
    return None


def _organize_need(plan, mode):
    need = _Need()
    for op in plan["operations"]:
        size = op.get("size") or 0
        need.planned += size
        need.files += 1
        dst = op.get("dst")
        if not dst:
            raise ValueError("operation without dst")
        if mode == "move" and same_volume(op.get("src", ""), os.path.dirname(dst)):
            continue  # same-volume move is a rename: no new bytes
        need.charge(dst, size)
    return need


def _manifest_size(plan, path):
    rec = (plan.get("manifest") or {}).get(path)
    if isinstance(rec, dict):
        return rec.get("size") or 0
    return 0


def _dedup_need(plan, quarantine):
    need = _Need()
    for group in plan.get("groups", []):
        for mbr in group.get("members", []):
            if mbr.get("keep"):
                continue  # keepers (and reference folders) never move
            if mbr.get("reference"):
                continue
            root = mbr.get("root") or ""
            qdir = quarantine or (plan.get("scan_options") or {}).get("quarantine") \
                or os.path.join(root, "_duplicados")
            paths = [mbr.get("path")] + list(mbr.get("sidecars") or []) \
                + list(mbr.get("live") or [])
            for p in paths:
                if not p:
                    continue
                size = mbr.get("size") if p == mbr.get("path") else None
                if size is None:
                    size = _manifest_size(plan, p)
                need.planned += size or 0
                need.files += 1
                if same_volume(p, qdir):
                    continue  # same-volume quarantine is a rename
                need.charge(os.path.join(qdir, "x"), size or 0)
    return need


def _sensitive_need(plan, disposition, dest):
    need = _Need()
    if disposition == "rename":
        n = sum(len(u.get("files", [])) + len(u.get("sidecars", []))
                for u in plan.get("units", []))
        need.files = n
        return need  # in-place renames: no new bytes on any volume
    if not dest:
        raise ValueError("--dest is required for move/quarantine")
    for unit in plan.get("units", []):
        recs = list(unit.get("files", [])) + list(unit.get("sidecars", []))
        for rec in recs:
            path = rec.get("path") if isinstance(rec, dict) else rec
            size = rec.get("size") if isinstance(rec, dict) else 0
            if not path:
                continue
            need.planned += size or 0
            need.files += 1
            target = os.path.join(os.path.abspath(dest), "_sensivel", "x")
            if same_volume(path, target):
                continue
            need.charge(target, size or 0)
    return need


def _convert_need(plan, output, backup_dir):
    """Convert forecast: same-volume backup = converted outputs + biggest temp;
    other-volume backup = originals on the backup volume (+ biggest temp on
    the target). Converted output uses the plan's growth forecast (#597);
    old plans without one fall back to the source size.
    """
    need = _Need()
    settings = plan.get("settings", {})
    roots = plan.get("roots", [])
    output = output or settings.get("output", "replace")
    if output not in ("replace", "beside"):
        raise ValueError("--output must be replace or beside")
    configured = backup_dir if backup_dir is not None else settings.get("backup_dir")
    for item in plan.get("items", []):
        if item.get("class") not in CONVERT_WORK_CLASSES:
            continue
        size = item.get("size") or 0
        est = _est_out(plan, item)
        need.planned += size
        need.files += 1
        try:
            root = roots[item.get("root", 0)]
        except (IndexError, TypeError):
            raise ValueError("item root out of range")
        src_abs = os.path.join(root, item.get("src", ""))
        target_abs = os.path.join(root, item.get("target") or item.get("src", ""))
        if output == "replace":
            if configured:
                if os.path.isabs(configured):
                    bdir = configured
                elif backup_dir is not None:
                    bdir = os.path.abspath(configured)
                else:
                    bdir = os.path.join(root, configured)
            else:
                bdir = os.path.join(root, "media-convert-backup")
            backup_abs = os.path.join(bdir, item.get("src", ""))
            if same_volume(root, bdir):
                # original backup is a same-volume rename (no extra bytes): the
                # new bytes are the converted outputs + the biggest temp file.
                need.charge(target_abs, est)
                if item.get("target"):
                    need.peak(target_abs, est)
            else:
                # other volume: the originals are copied to the backup volume
                need.charge(backup_abs, size)
                if item.get("target"):
                    growth = max(0, est - size)
                    if growth:
                        need.charge(target_abs, growth)
                    need.peak(target_abs, est)
        else:  # beside: originals stay, every output is new bytes
            if item.get("target"):
                need.charge(target_abs, est)
            else:
                need.charge(src_abs, est)
    return need, output


def _convert_after_release(plan, output, backup_dir):
    """After release: backups deleted, converted outputs remain. Returns
    {volume key: (anchor, sample path, net used delta bytes)} (negative = freed)."""
    out = {}
    if output != "replace":
        return out
    settings = plan.get("settings", {})
    roots = plan.get("roots", [])
    for item in plan.get("items", []):
        if item.get("class") not in CONVERT_WORK_CLASSES:
            continue
        size = item.get("size") or 0
        est = _est_out(plan, item)
        try:
            root = roots[item.get("root", 0)]
        except (IndexError, TypeError):
            continue
        target_abs = os.path.join(root, item.get("target") or item.get("src", ""))
        key = _vol_key(target_abs)
        anchor, sample, delta = out.get(key, (_anchor(target_abs), target_abs, 0))
        out[key] = (anchor, sample, delta + (est - size))
    return out


def build_parser():
    ap = argparse.ArgumentParser(prog="space_plan.py", description=__doc__.splitlines()[0],
                                 allow_abbrev=False)  # #287
    ap.add_argument("plan", help="sibling plan.json (organize/dedup/sensitive/convert)")
    ap.add_argument("--mode", choices=("copy", "move"), default="copy",
                    help="media-organize apply mode (default copy)")
    ap.add_argument("--disposition", choices=("rename", "move", "quarantine"),
                    default="rename", help="media-sensitive apply disposition")
    ap.add_argument("--dest", default=None, help="media-sensitive scanned root (DEST)")
    ap.add_argument("--quarantine", default=None, help="media-dedup quarantine dir override")
    ap.add_argument("--backup-dir", default=None, help="media-convert backup dir override")
    ap.add_argument("--output", choices=("replace", "beside"), default=None,
                    help="media-convert output override (default: plan settings)")
    return ap


def main(argv=None):
    ml.fix_stdio()
    args = build_parser().parse_args(argv)
    try:
        with open(args.plan, encoding="utf-8") as fh:
            plan = json.load(fh)
    except (OSError, ValueError) as exc:
        eprint("space-plan: cannot read plan %s: %s" % (args.plan, exc))
        return EXIT_USAGE
    kind = _kind(plan)
    if kind is None:
        eprint("space-plan: unsupported plan (need a media-organize / media-dedup / "
               "media-sensitive / media-convert plan.json): %s" % args.plan)
        return EXIT_USAGE
    after = {}
    try:
        if kind == "organize":
            need, extra = _organize_need(plan, args.mode), "mode=%s" % args.mode
        elif kind == "dedup":
            need, extra = _dedup_need(plan, args.quarantine), "quarantine"
        elif kind == "sensitive":
            need, extra = _sensitive_need(plan, args.disposition, args.dest), \
                "disposition=%s" % args.disposition
        else:
            need, output = _convert_need(plan, args.output, args.backup_dir)
            extra = "output=%s" % output
            after = _convert_after_release(plan, output, args.backup_dir)
    except ValueError as exc:
        eprint("space-plan: %s" % exc)
        return EXIT_USAGE
    print("space-plan: %s plan (%d file(s), %.1f GiB planned; %s)"
          % (kind, need.files, _gb(need.planned), extra))
    conv_range = None
    if kind == "convert":
        work = [it for it in plan.get("items", [])
                if it.get("class") in CONVERT_WORK_CLASSES]
        total_src = sum(it.get("size") or 0 for it in work)
        total_out = total_low = total_high = 0
        for it in work:
            size = it.get("size") or 0
            factor, low, high = _growth_entry(plan, it)
            total_out += int(round(size * factor))
            total_low += int(round(size * low))
            total_high += int(round(size * high))
        net = total_out - total_src
        net_low = total_low - total_src
        net_high = total_high - total_src
        conv_range = (net_low, net_high)
        print("convert preflight: backups kept until release %.1f GiB; converted outputs "
              "after release %.1f GiB (range %.1f-%.1f GiB; estimate, not a guarantee; "
              "net target change ~%+.1f GiB, range %+.1f to %+.1f GiB)"
              % (_gb(total_src), _gb(total_out), _gb(total_low), _gb(total_high),
                 _gb(net), _gb(net_low), _gb(net_high)))
        fc = plan.get("growth_forecast") if isinstance(plan, dict) else None
        if isinstance(fc, dict) and fc.get("reject_candidates"):
            print("growth guard (>2.0x): ~%d of %d re-encode item(s) estimated to be rejected "
                  "(estimate); --accept-growth applies them, --skip-growth-risk skips them, "
                  "or skip the stage"
                  % (fc.get("reject_expected", 0), fc.get("reject_candidates", 0)))
        tip = fc.get("hevc_tip") if isinstance(fc, dict) else None
        line = tip.get("line") if isinstance(tip, dict) else None
        if isinstance(line, str) and line:
            print(line)
    totals = need.need()
    short = []
    if not totals:
        print("needs no new bytes (same-volume moves/renames)")
    else:
        dupes = Counter(need.anchor.get(k, "?") for k in totals)
        seen = Counter()
        for key in sorted(totals, key=lambda k: str(need.anchor.get(k))):
            want = totals[key]
            anchor = need.anchor.get(key, "?")
            if dupes[anchor] > 1:  # same anchor (e.g. `/`), different volumes
                seen[anchor] += 1
                anchor = "%s #%d" % (anchor, seen[anchor])
            have = free_bytes(need.sample.get(key, "."))
            ok = have >= want + MARGIN
            print("volume %s: need %.1f GiB (+1.0 GiB margin), free %.1f GiB -> %s"
                  % (anchor, _gb(want), _gb(have), "OK" if ok else "SHORT"))
            if not ok:
                short.append((anchor, want + MARGIN - have))
        if short:
            for anchor, missing in short:
                print("shortfall on %s: %.1f GiB" % (anchor, _gb(missing)))
    for key in sorted(after, key=lambda k: str(after[k][0])):
        anchor, sample, delta = after[key]
        have = free_bytes(sample)
        freed = -delta
        print("after release volume %s: net change %+.1f GiB, free %.1f GiB (was %.1f GiB)"
              % (anchor, _gb(delta), _gb(have + freed), _gb(have)))
    if kind == "convert" and after:
        total_delta = sum(v[2] for v in after.values())
        if conv_range:
            print("space after release: net target usage ~%+.1f GiB "
                  "(range %+.1f to %+.1f GiB; estimate, not a guarantee)"
                  % (_gb(total_delta), _gb(conv_range[0]), _gb(conv_range[1])))
        else:
            print("space after release: net target usage ~%+.1f GiB "
                  "(estimate, not a guarantee)" % _gb(total_delta))
    if not totals:
        print("result: OK")
        return EXIT_OK
    if short:
        print("result: SHORT")
        return EXIT_SPACE
    print("result: OK")
    return EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
