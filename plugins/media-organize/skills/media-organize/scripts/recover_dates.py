#!/usr/bin/env python3
"""Look for evidence of the real capture date of files sent to review. READ-ONLY.

Usage:
  python3 -I recover_dates.py PLAN_DIR [--search DIR ...] [--tz NAME] [--no-ocr]
                              [--sheets]

For every row of PLAN_DIR/review.csv it gathers:
  1. copies of the same content in other libraries (--search), with their dates
     (exact bytes, or for videos: same duration + same frames);
  2. dates in the filename (Unix timestamps, camera patterns) - already in review.csv;
  3. OCR of dates printed in the first seconds of videos / in images
     (needs an ffmpeg with the 'ocr' filter, e.g. Homebrew ffmpeg-full);
  4. the date range of neighbouring files in the same source folder;
  5. --sheets: a contact sheet (6 thumbnails) per item in PLAN_DIR/sheets/, so the
     agent or the user can recognise the event visually.

Writes PLAN_DIR/recovery.csv with suggestions and confidence. It NEVER applies a
date: the user approves by copying the chosen date into overrides.csv
(path,approved_datetime) and re-running scan.py --overrides.
"""
import csv
import datetime as dt
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
from collections import defaultdict

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import medialib as ml  # noqa: E402

OCR_FFMPEG = None
for cand in ("/opt/homebrew/opt/ffmpeg-full/bin/ffmpeg", "/usr/local/opt/ffmpeg-full/bin/ffmpeg",
             shutil.which("ffmpeg") or ""):
    if cand and os.path.exists(cand):
        p = subprocess.run([cand, "-hide_banner", "-filters"], capture_output=True, text=True)
        if re.search(r"\bocr\b", p.stdout):
            OCR_FFMPEG = cand
            break

DATE_TEXT = [
    (r"\b(?P<d>[0-3]?\d)[/.\-](?P<m>[01]?\d)[/.\-](?P<y>(?:19|20)\d{2})(?:\D+(?P<H>[0-2]?\d)[:h](?P<M>[0-5]\d))?", "dmy"),
    (r"\b(?P<y>(?:19|20)\d{2})[/.\-](?P<m>[01]?\d)[/.\-](?P<d>[0-3]?\d)(?:\D+(?P<H>[0-2]?\d)[:h](?P<M>[0-5]\d))?", "ymd"),
]


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def probe(path):
    p = subprocess.run(["ffprobe", "-v", "error", "-show_entries",
                        "format=duration:stream=width,height,codec_type", "-of", "json", path],
                       capture_output=True, text=True)
    try:
        d = json.loads(p.stdout)
        v = next((s for s in d.get("streams", []) if s.get("codec_type") == "video"), {})
        return float(d.get("format", {}).get("duration") or 0), v.get("width"), v.get("height")
    except (json.JSONDecodeError, ValueError):
        return 0.0, None, None


def frames_sig(path, duration, n=3, size=16):
    """Tiny grayscale thumbnails at fixed fractions of the video (aspect-normalised)."""
    sig = []
    for i in range(1, n + 1):
        t = duration * i / (n + 1)
        p = subprocess.run(["ffmpeg", "-v", "error", "-ss", f"{t:.3f}", "-i", path, "-frames:v", "1",
                            "-vf", f"scale={size}:{size},format=gray", "-f", "rawvideo", "-"],
                           capture_output=True)
        if len(p.stdout) != size * size:
            return None
        sig.append(p.stdout)
    return sig


def sig_distance(a, b):
    return sum(abs(x - y) for fa, fb in zip(a, b) for x, y in zip(fa, fb)) / (len(a) * len(a[0]))


def ocr_dates(path, is_video):
    if not OCR_FFMPEG:
        return []
    vf = "fps=1," if is_video else ""
    cmd = [OCR_FFMPEG, "-v", "error"] + (["-t", "6"] if is_video else []) + [
        "-i", path, "-vf", vf + "scale='min(1280,iw)':-2,format=gray,ocr=language=eng,"
        "metadata=print:key=lavfi.ocr.text:file=-", "-f", "null", "-"]
    p = subprocess.run(cmd, capture_output=True, text=True, errors="replace", timeout=300)
    found = []
    for line in p.stdout.splitlines():
        if not line.startswith("lavfi.ocr.text="):
            continue
        txt = line.split("=", 1)[1]
        for rx, _ in DATE_TEXT:
            for m in re.finditer(rx, txt):
                g = m.groupdict()
                try:
                    d = dt.datetime(int(g["y"]), int(g["m"]), int(g["d"]),
                                    int(g["H"] or 0), int(g["M"] or 0))
                except ValueError:
                    continue
                if 1990 <= d.year <= dt.datetime.now().year:
                    found.append((d, txt.strip()[:80]))
    uniq = {}
    for d, t in found:
        uniq.setdefault(d, t)
    return sorted(uniq.items())


def contact_sheet(path, is_video, out_jpg):
    os.makedirs(os.path.dirname(out_jpg), exist_ok=True)
    if is_video:
        dur = probe(path)[0] or 1
        vf = f"fps={6 / max(dur, 0.1):.4f},scale=320:-2,tile=3x2"
        cmd = ["ffmpeg", "-v", "error", "-y", "-i", path, "-vf", vf, "-frames:v", "1", out_jpg]
    else:
        cmd = ["ffmpeg", "-v", "error", "-y", "-i", path, "-vf", "scale=960:-2", "-frames:v", "1",
               out_jpg]
    subprocess.run(cmd, capture_output=True)
    return out_jpg if os.path.exists(out_jpg) else ""


def main():
    a = sys.argv[1:]
    if not a or a[0].startswith("--"):
        print(__doc__)
        sys.exit(2)
    plan_dir = os.path.abspath(a[0])
    search = []
    i = 1
    tzname, use_ocr, sheets = "local", True, False
    while i < len(a):
        if a[i] == "--search":
            i += 1
            while i < len(a) and not a[i].startswith("--"):
                search.append(os.path.abspath(a[i]))
                i += 1
            continue
        if a[i] == "--tz":
            tzname = a[i + 1]
            i += 2
            continue
        if a[i] == "--no-ocr":
            use_ocr = False
        if a[i] == "--sheets":
            sheets = True
        i += 1
    tz = ml.tzinfo(tzname)
    plan = json.load(open(os.path.join(plan_dir, "plan.json"), encoding="utf-8"))
    rows = list(csv.DictReader(open(os.path.join(plan_dir, "review.csv"), encoding="utf-8")))
    rows = [r for r in rows if r["status"] in ("suspicious", "undated", "low-confidence")]
    if not rows:
        print("nothing to recover")
        return

    # neighbours: dates of good files per source folder
    folder_dates = defaultdict(list)
    for g in plan["groups"]:
        if g["date"]["status"] == "ok" and g["date"]["datetime"]:
            folder_dates[os.path.dirname(g["main"])].append(g["date"]["datetime"])

    # index of the search libraries (size -> paths; duration for videos)
    by_size, videos = defaultdict(list), []
    if search:
        print(f"indexing {len(search)} search folder(s) ...", file=sys.stderr)
        for root in search:
            for d, dirs, files in os.walk(root):
                dirs[:] = [x for x in dirs if not x.startswith(".") and not x.lower().endswith(".photoslibrary")]
                for f in files:
                    p = os.path.join(d, f)
                    e = os.path.splitext(f)[1].lower().lstrip(".")
                    if e not in ml.MEDIA_EXT:
                        continue
                    try:
                        by_size[os.path.getsize(p)].append(p)
                    except OSError:
                        continue
                    if e in ml.VIDEO_EXT:
                        videos.append(p)
        vid_meta = {p: probe(p) for p in videos}
    out_rows = []
    for r in rows:
        path = r["path"]
        is_video = os.path.splitext(path)[1].lower().lstrip(".") in ml.VIDEO_EXT
        sugg = []
        # 1. same content elsewhere
        if search:
            size = os.path.getsize(path)
            h = None
            for other in by_size.get(size, []):
                if os.path.abspath(other) == os.path.abspath(path):
                    continue
                h = h or sha256(path)
                if sha256(other) == h:
                    sugg.append(("identical copy", other))
            if is_video:
                dur, w, hh = probe(path)
                mine = None
                for other, (od, ow, oh) in vid_meta.items():
                    if os.path.abspath(other) == os.path.abspath(path) or not dur or not od:
                        continue
                    if abs(od - dur) > 0.15 or not w or not ow or abs(w / hh - ow / oh) > 0.02:
                        continue
                    mine = mine or frames_sig(path, dur)
                    theirs = frames_sig(other, od)
                    if mine and theirs and sig_distance(mine, theirs) < 6:
                        sugg.append(("same video content", other))
        content = []
        if sugg:
            meta = ml.exiftool_json([o for _, o in sugg])
            for kind, other in sugg:
                info = ml.resolve_date(other, meta.get(os.path.abspath(other), {}), {}, None, tz)
                if info["datetime"] and info["status"] == "ok":
                    content.append((info["datetime"], f"{kind}: {other} ({info['source']})"))
        # 3. OCR
        ocr = ocr_dates(path, is_video) if use_ocr else []
        # 4. neighbours
        nb = sorted(folder_dates.get(os.path.dirname(path), []))
        neighbour = f"{nb[0]} .. {nb[-1]} ({len(nb)} files)" if nb else ""
        sheet = contact_sheet(path, is_video, os.path.join(plan_dir, "sheets",
                                                           os.path.basename(path) + ".jpg")) \
            if sheets else ""
        if content:
            best, conf, why = content[0][0], "high", content[0][1]
        elif ocr:
            best, conf, why = ocr[0][0], "medium", f"OCR text '{ocr[0][1]}'"
        elif r.get("best_source") == "filename" or "filename" in r.get("flags", ""):
            m = re.search(r"filename \((\d{4}-\d{2}-\d{2} \d{2}:\d{2})\)", r.get("flags", ""))
            best = m.group(1) if m else r.get("best_guess", "")
            conf, why = "medium", "date in filename"
        else:
            best, conf, why = "", "none", "no evidence found - ask the user (see sheet) or keep in _revisar"
        out_rows.append({"path": path, "status": r["status"], "current_date": r["best_guess"],
                         "suggested_datetime": str(best)[:19], "confidence": conf, "evidence": why,
                         "ocr": " | ".join(f"{d:%Y-%m-%d %H:%M} '{t}'" for d, t in ocr),
                         "same_content": " | ".join(f"{d} {w}" for d, w in content),
                         "neighbours": neighbour, "sheet": sheet, "approved_datetime": ""})
    out = os.path.join(plan_dir, "recovery.csv")
    with open(out, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(out_rows[0].keys()))
        w.writeheader()
        w.writerows(out_rows)
    from collections import Counter
    c = Counter(r["confidence"] for r in out_rows)
    print(f"{len(out_rows)} item(s): " + ", ".join(f"{k}={v}" for k, v in c.most_common()))
    print(f"OCR: {'on (' + OCR_FFMPEG + ')' if OCR_FFMPEG and use_ocr else 'off'}")
    print(f"written: {out}\nApprove by filling approved_datetime and passing the file to "
          f"scan.py --overrides.")


if __name__ == "__main__":
    main()
