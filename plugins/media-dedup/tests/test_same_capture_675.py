#!/usr/bin/env python3
"""#675 DEDUP-SAME-CAPTURE fail-before tests.

Covered:
1. Synthetic HEIC original (multi-stream Tile Grid primary + auxiliary image,
   Exif Orientation 6 = Rotate 90 CW) + downscaled JPEG-bytes-in-.heic copy with
   the same Apple ContentIdentifier / DateTimeOriginal+OffsetTimeOriginal / camera
   model -> one same-capture group, keeper = HEIC, loser unit keeps its Live motion
   video; extension mismatch + googlePhotosOrigin finding; byte-identical Live
   motion finding; metadata hints (people/GPS) from the loser's Takeout JSON.
2. Same ContentIdentifier but visually different (edit/crop/burst) -> related, not
   in any group.
3. Orphan JPEG-in-.heic with no same-CID partner -> never flagged.
4. Multi-group HEIC decode: primary Tile Grid selected, assembled and rotated
   (platform-independent, ffmpeg-only), compared against an upright reference.
5. Rotation allowed in the visual confirmation: a pixel-rotated copy without
   orientation metadata still confirms same (rotated comparison).
6. Opt-in --merge-metadata path for this class (people/GPS into keeper XMP) and
   undo restore.
7. Libraries without ContentIdentifier collisions keep the old plan shape (no
   same_capture/findings keys; duplicate groups behave as before).

Also covered: burst guard veto/missing subsec, offset-missing copy candidate,
16-bit/32-bit grid dims, ipma version/flags matrix, spec irot Box, 1x1 grid,
malformed grid fail-closed, ffprobe without stream groups, orientation fallback.

Requires ffmpeg with libx265, ffprobe and exiftool; skips (silently) on hosts
without them (CI images include libx265, so the class is exercised there).

Run: python3 -I plugins/media-dedup/tests/test_same_capture_675.py
"""
import hashlib
import json
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPTS = os.path.join(os.path.dirname(HERE), "skills", "media-dedup", "scripts")
sys.path.insert(0, SCRIPTS)
import scan  # noqa: E402
import simlib as sl  # noqa: E402

FF = ["ffmpeg", "-nostdin", "-hide_banner", "-v", "error", "-y"]
HAVE = bool(shutil.which("ffmpeg") and shutil.which("ffprobe") and shutil.which("exiftool"))


def run(cmd, **kw):
    return subprocess.run(cmd, capture_output=True, text=True, **kw)


def ff(*args):
    r = run(FF + list(args))
    if r.returncode != 0:
        raise RuntimeError("ffmpeg failed: " + " ".join(args) + "\n" + r.stderr[-400:])


def has_encoder(name):
    out = run(["ffmpeg", "-hide_banner", "-encoders"]).stdout
    return any(len(ln.split()) > 1 and ln.split()[1] == name for ln in out.splitlines())


def digest(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def plasma(path, k, size="320x240", vf=None):
    a, b, c = 11 + 7 * k, 9 + 5 * k, 61 + 13 * k
    src = (f"nullsrc=size={size},format=rgb24,geq="
           f"r='128+127*sin(X/{a}+Y/{c}+sin(Y/{b})*3)':"
           f"g='128+127*sin(X/{b + 13}-Y/{a + 17}+sin(X/{c})*2)':"
           f"b='128+127*sin((X+Y)/{a + b}+sin(X*Y/{c * 900})*4)'")
    args = ["-f", "lavfi", "-i", src, "-frames:v", "1"]
    if vf:
        args += ["-vf", vf]
    ff(*(args + [path]))


def box(typ, payload):
    return struct.pack(">I", 8 + len(payload)) + typ.encode("latin1") + payload


def fullbox(typ, ver, flags, payload):
    return box(typ, bytes([ver]) + flags.to_bytes(3, "big") + payload)


def _extract_mp4(path):
    d = open(path, "rb").read()
    i = d.find(b"stco")
    off = struct.unpack(">I", d[i + 12:i + 16])[0]
    i = d.find(b"stsz")
    ssz = struct.unpack(">I", d[i + 8:i + 12])[0]
    i = d.find(b"hvcC")
    sz = struct.unpack(">I", d[i - 4:i])[0]
    return d[i + 4:i - 4 + sz], d[off:off + ssz]


def hevc_item(src, w, h, x, y, tmp_mp4):
    ff("-i", src, "-vf", f"crop={w}:{h}:{x}:{y},format=yuv420p", "-frames:v", "1",
       "-c:v", "libx265", "-x265-params", "log-level=error:keyint=1", "-pix_fmt", "yuv420p",
       "-threads", "1", "-f", "mp4", tmp_mp4)
    return _extract_mp4(tmp_mp4)


def build_heif(path, primary_grid, aux_grid=None, aux_simple=None,
               ipma_ver=0, ipma_flags=0):
    """Build a real HEIF container: primary tile grid (plus optional auxiliary
    stream group and/or simple auxiliary item), the iPhone 17 multi-group shape.
    primary_grid: dict(id, tiles=[(iid,data,w,h,hvcc)], rows, cols, w, h).
    aux_grid: same dict (id distinct); aux_simple: list of (iid,data,w,h,hvcc)."""
    grids = [primary_grid] + ([aux_grid] if aux_grid else [])
    simple = list(aux_simple or [])
    all_items = []
    for g in grids:
        all_items += [(t[0], t[1], t[2], t[3], t[4], "hvc1") for t in g["tiles"]]
        if g.get("grid_wide") or g["w"] > 65535 or g["h"] > 65535:
            grid_payload = struct.pack(">BBBBII", 0, 1, g["rows"] - 1, g["cols"] - 1, g["w"], g["h"])
        else:
            grid_payload = struct.pack(">BBBBHH", 0, 0, g["rows"] - 1, g["cols"] - 1, g["w"], g["h"])
        all_items.append((g["id"], grid_payload, g["w"], g["h"], None, "grid"))
    all_items += [(i, d, w, h, hv, "hvc1") for i, d, w, h, hv in simple]
    ftyp = box("ftyp", b"heic" + struct.pack(">I", 0) + b"mif1heic")
    infe = b"".join(fullbox("infe", 2, 0, struct.pack(">HH", iid, 0) + typ.encode() + b"\x00")
                    for iid, _d, _w, _h, _hv, typ in all_items)
    iinf = fullbox("iinf", 0, 0, struct.pack(">H", len(all_items)) + infe)
    hdlr = fullbox("hdlr", 0, 0, struct.pack(">I", 0) + b"pict" + b"\x00" * 12 + b"\x00")
    pitm = fullbox("pitm", 0, 0, struct.pack(">H", primary_grid["id"]))
    refs = b"".join(
        box("dimg", struct.pack(">HH", g["id"], len(g["tiles"]))
            + b"".join(struct.pack(">H", t[0]) for t in g["tiles"])) for g in grids)
    iref = fullbox("iref", 0, 0, refs) if refs else b""
    props = {}

    def add(pb):
        props[len(props) + 1] = pb
        return len(props)

    assoc = []
    grid_irot = {(primary_grid["id"]): primary_grid.get("irot")}
    if aux_grid:
        grid_irot[aux_grid["id"]] = aux_grid.get("irot")
    for iid, data, w, h, hv, typ in all_items:
        if typ == "grid":
            props_for = [add(fullbox("ispe", 0, 0, struct.pack(">II", w, h)))]
            if grid_irot.get(iid) is not None:
                props_for.append(add(box("irot", bytes([grid_irot[iid] & 0x03]))))
            assoc.append((iid, props_for))
        else:
            hc = add(box("hvcC", hv))
            isp = add(fullbox("ispe", 0, 0, struct.pack(">II", w, h)))
            assoc.append((iid, [hc, isp]))
    ipco = box("ipco", b"".join(props[i] for i in sorted(props)))
    idsz = 4 if ipma_ver >= 1 else 2
    entries = b""
    for iid, a in assoc:
        entries += iid.to_bytes(idsz, "big") + bytes([len(a)])
        for idx in a:
            entries += (idx | 0x8000 if ipma_flags & 1 else idx).to_bytes(2 if ipma_flags & 1 else 1, "big")
    ipma = fullbox("ipma", ipma_ver, ipma_flags, struct.pack(">I", len(assoc)) + entries)
    iprp = box("iprp", ipco + ipma)

    def make_meta(base):
        ent = b""
        off = base
        for iid, data, _w, _h, _hv, _typ in all_items:
            ent += struct.pack(">HHH", iid, 0, 1) + struct.pack(">II", off, len(data))
            off += len(data)
        iloc = fullbox("iloc", 0, 0, bytes([0x44, 0x00])
                       + struct.pack(">H", len(all_items)) + ent)
        return fullbox("meta", 0, 0, hdlr + pitm + iinf + iref + iloc + iprp)

    m0 = make_meta(0)
    base = len(ftyp) + len(m0) + 8
    meta = make_meta(base)
    with open(path, "wb") as fh:
        fh.write(ftyp + meta + box("mdat", b"".join(it[1] for it in all_items)))


def maker_notes(cid):
    raw = cid.encode() + b"\x00"
    return (b"Apple iOS\x00\x00\x01MM" + struct.pack(">H", 1)
            + struct.pack(">HHII", 0x0011, 2, len(raw), 32)
            + struct.pack(">I", 0) + raw)


def apple_meta(path, cid, dto="2024:05:06 07:08:09", off="-03:00",
               model="SynthCam", ori=None, subsec=None):
    mn = path + ".mn.tmp"
    with open(mn, "wb") as fh:
        fh.write(maker_notes(cid))
    args = ["exiftool", "-overwrite_original", "-q", "-Make=Apple", "-Model=" + model,
            "-DateTimeOriginal=" + dto, "-MakerNotes<=" + mn]
    if off is not None:
        args.append("-OffsetTimeOriginal=" + off)
    if ori is not None:
        args.append("-Orientation#=%d" % ori)
    if subsec is not None:
        args.append("-SubSecTimeOriginal=%s" % subsec)
    args.append(path)
    try:
        r = run(args)
        if r.returncode != 0:
            raise RuntimeError("exiftool failed: " + r.stdout + r.stderr)
        got = run(["exiftool", "-s3", "-ContentIdentifier", path]).stdout.strip()
        if got != cid:
            raise RuntimeError("fixture: ContentIdentifier not written to %s (%r)" % (path, got))
    finally:
        try:
            os.unlink(mn)
        except OSError:
            pass


def motion_video(path, cid, seconds=1.2):
    ff("-f", "lavfi", "-i", "testsrc2=size=160x120:rate=15", "-t", str(seconds),
       "-c:v", "libx264", "-crf", "24", "-pix_fmt", "yuv420p", "-an", "-threads", "1",
       "-fflags", "+bitexact", "-flags", "+bitexact", path)
    r = run(["exiftool", "-overwrite_original", "-q", "-Keys:ContentIdentifier=" + cid, path])
    if r.returncode != 0:
        raise RuntimeError("exiftool video CID failed: " + r.stdout + r.stderr)


def jpeg_photo(path, k, size="320x240", q="3", vf=None):
    plasma(path, k, size, vf)
    tmp = path + ".jpg"
    ff("-i", path, "-frames:v", "1", "-q:v", q, tmp)
    os.replace(tmp, path)


def takeout_json(path, title, ts, **extra):
    data = {"title": title, "photoTakenTime": {"timestamp": str(ts)}}
    data.update(extra)
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(data, fh)


def scan_lib(lib, out, *extra):
    env = dict(os.environ)
    env["XDG_CACHE_HOME"] = os.path.join(os.path.dirname(out), "xdg")
    r = run([sys.executable, "-I", os.path.join(SCRIPTS, "scan.py"), lib,
             "--out", out, "--min-age", "0", "--no-thumbs", "--workers", "1",
             "--cache", ""] + list(extra), env=env)
    return r


def plan_of(out):
    with open(os.path.join(out, "plan.json"), encoding="utf-8") as fh:
        return json.load(fh)


def by_base(plan):
    for g in plan["groups"]:
        for m in g["members"]:
            yield os.path.basename(m["path"]), g, m


@unittest.skipUnless(HAVE and has_encoder("libx265"), "needs ffmpeg/libx265 + ffprobe + exiftool")
class SameCapture675(unittest.TestCase):
    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp(prefix="dedup_675_"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.lib = os.path.join(self.tmp, "lib")
        self.out = os.path.join(self.tmp, "out")
        for sub in ("grp", "rel", "orphan", "rot", "plain", "burst", "sub", "off", "offdiff"):
            os.makedirs(os.path.join(self.lib, sub))

    def build_group_case(self, root=None):
        root = root or self.lib
        src = os.path.join(self.tmp, "src.png")
        plasma(src, 5)
        tiles = []
        for i, (x, y) in enumerate([(0, 0), (160, 0), (0, 120), (160, 120)], 1):
            hv, data = hevc_item(src, 160, 120, x, y, os.path.join(self.tmp, "tile%d.mp4" % i))
            tiles.append((i, data, 160, 120, hv))
        # Auxiliary Tile Grid group (gray small) + simple auxiliary image: the
        # multi-stream iPhone 17 shape; naive ffmpeg picks an auxiliary/tile stream.
        aux_tiles = []
        aux_src = os.path.join(self.tmp, "aux.png")
        plasma(aux_src, 9, "80x60")
        for i, (x, y) in enumerate([(0, 0), (40, 0)], 50):
            hv, data = hevc_item(aux_src, 40, 30, x, y, os.path.join(self.tmp, "at%d.mp4" % i))
            aux_tiles.append((i, data, 40, 30, hv))
        simple = []
        hv, data = hevc_item(aux_src, 80, 60, 0, 0, os.path.join(self.tmp, "as.mp4"))
        simple.append((70, data, 80, 60, hv))
        heic = os.path.join(root, "grp", "IMG_0001.HEIC")
        build_heif(heic,
                   {"id": 10, "tiles": tiles, "rows": 2, "cols": 2, "w": 320, "h": 240},
                   aux_grid={"id": 60, "tiles": aux_tiles, "rows": 1, "cols": 2,
                             "w": 80, "h": 30},
                   aux_simple=simple)
        apple_meta(heic, "CID-GRP-1", ori=6)  # Rotate 90 CW -> displayed 240x320
        # 5.1: copy is a downscaled upright portrait JPEG named .heic
        tmp_copy = os.path.join(self.tmp, "copy.jpg")
        plasma(tmp_copy, 5, "320x240", vf="transpose=1,scale=180:240")
        tmp_jpg = os.path.join(self.tmp, "copy_q.jpg")
        ff("-i", tmp_copy, "-frames:v", "1", "-q:v", "4", tmp_jpg)
        apple_meta(tmp_jpg, "CID-GRP-1", ori=None)
        copy = os.path.join(root, "grp", "IMG_0002.HEIC")
        os.replace(tmp_jpg, copy)
        # Live motion videos: byte-identical (same Live capture), tagged with the still ID
        vid = os.path.join(self.tmp, "motion.mov")
        motion_video(vid, "CID-GRP-1")
        shutil.copy2(vid, os.path.join(root, "grp", "IMG_0001.MOV"))
        shutil.copy2(vid, os.path.join(root, "grp", "IMG_0002.MOV"))
        # Takeout JSON sidecars: copy carries people + geoDataExif + origin
        takeout_json(os.path.join(root, "grp", "IMG_0001.HEIC.json"), "IMG_0001.HEIC",
                     1714989489, description="original")
        takeout_json(os.path.join(root, "grp", "IMG_0002.HEIC.json"), "IMG_0002.HEIC",
                     1714989489, description="copy description",
                     people=[{"name": "Person A"}],
                     geoDataExif={"latitude": -23.0, "longitude": -46.0, "altitude": 10.0},
                     googlePhotosOrigin={"mobileUpload": {"deviceType": "IOS_PHONE"}})
        return heic, copy

    def build_related_case(self, root=None):
        root = root or self.lib
        a = os.path.join(root, "rel", "REL_A.jpg")
        b = os.path.join(root, "rel", "REL_B.jpg")
        jpeg_photo(a, 11)
        jpeg_photo(b, 17)
        apple_meta(a, "CID-REL-1", ori=None)
        apple_meta(b, "CID-REL-1", ori=None)
        return a, b

    def build_orphan_case(self, root=None):
        root = root or self.lib
        p = os.path.join(root, "orphan", "ORPHAN.jpg")
        jpeg_photo(p, 20)
        apple_meta(p, "CID-ORPHAN-1", ori=None)
        dest = os.path.join(root, "orphan", "ORPHAN.HEIC")
        os.replace(p, dest)
        takeout_json(dest + ".json", "ORPHAN.HEIC", 1714989489,
                     googlePhotosOrigin={"mobileUpload": {"deviceType": "IOS_PHONE"}})
        return dest

    def build_rotation_case(self, root=None):
        root = root or self.lib
        # same picture, one copy pixel-rotated 90 degrees with no orientation tag
        up = os.path.join(root, "rot", "ROT_A.jpg")
        side = os.path.join(root, "rot", "ROT_B.jpg")
        jpeg_photo(up, 23)
        plasma(side, 23, "320x240", vf="transpose=1")
        tmp = side + ".jpg"
        ff("-i", side, "-frames:v", "1", "-q:v", "3", tmp)
        os.replace(tmp, side)
        apple_meta(up, "CID-ROT-1", ori=None)
        apple_meta(side, "CID-ROT-1", ori=None)
        return up, side

    def build_burst_case(self, root=None):
        root = root or self.lib
        src = os.path.join(self.tmp, "burst_src.png")
        plasma(src, 37)
        a = os.path.join(root, "burst", "BURST_A.jpg")
        b = os.path.join(root, "burst", "BURST_B.jpg")
        ff("-i", src, "-frames:v", "1", "-q:v", "2", a)
        ff("-i", src, "-frames:v", "1", "-q:v", "6", b)
        apple_meta(a, "CID-BURST-1", ori=None, subsec="10")
        apple_meta(b, "CID-BURST-1", ori=None, subsec="20")
        return a, b

    def build_subsec_missing_case(self, root=None):
        root = root or self.lib
        src = os.path.join(self.tmp, "sub_src.png")
        plasma(src, 53)
        a = os.path.join(root, "sub", "SUB_A.jpg")
        b = os.path.join(root, "sub", "SUB_B.jpg")
        ff("-i", src, "-frames:v", "1", "-q:v", "2", a)
        apple_meta(a, "CID-SUB-1", ori=None, subsec="123")
        shutil.copy2(a, b)
        r = subprocess.run(["exiftool", "-overwrite_original", "-q",
                            "-SubSecTimeOriginal=", b], capture_output=True)
        if r.returncode != 0:
            raise RuntimeError("fixture: strip subsec failed: %r" % (r.stdout + r.stderr))
        got = subprocess.run(["exiftool", "-s3", "-SubSecTimeOriginal", b],
                             capture_output=True).stdout.decode().strip()
        if got:
            raise RuntimeError("fixture: SubSecTimeOriginal not removed: %r" % got)
        return a, b

    def build_offset_missing_case(self, root=None):
        root = root or self.lib
        src = os.path.join(self.tmp, "off_src.png")
        plasma(src, 13)
        a = os.path.join(root, "off", "OFF_A.jpg")
        b = os.path.join(root, "off", "OFF_B.jpg")
        ff("-i", src, "-frames:v", "1", "-q:v", "2", a)
        ff("-i", src, "-frames:v", "1", "-q:v", "5", b)
        apple_meta(a, "CID-OFF-1", ori=None)  # OffsetTimeOriginal -03:00
        apple_meta(b, "CID-OFF-1", ori=None, off=None)  # copy lost offset
        # writer clock tag on the copy (must NOT be used as capture offset)
        subprocess.run(["exiftool", "-overwrite_original", "-q", "-OffsetTime=+05:00", b],
                       capture_output=True)
        return a, b

    def build_offset_conflict_case(self, root=None):
        root = root or self.lib
        src = os.path.join(self.tmp, "doff_src.png")
        plasma(src, 17)
        a = os.path.join(root, "offdiff", "DOFF_A.jpg")
        b = os.path.join(root, "offdiff", "DOFF_B.jpg")
        ff("-i", src, "-frames:v", "1", "-q:v", "2", a)
        ff("-i", src, "-frames:v", "1", "-q:v", "5", b)
        apple_meta(a, "CID-DOFF-1", ori=None)  # -03:00
        apple_meta(b, "CID-DOFF-1", ori=None, off="+02:00")  # different offset
        return a, b

    # ---- 1+2+3: end-to-end scan ------------------------------------------
    def test_group_related_orphan_and_findings(self):
        heic, copy = self.build_group_case()
        rel_a, rel_b = self.build_related_case()
        orphan = self.build_orphan_case()
        r = scan_lib(self.lib, self.out)
        self.assertEqual(r.returncode, 0, r.stderr[-1000:])
        plan = plan_of(self.out)
        summary = open(os.path.join(self.out, "summary.txt"), encoding="utf-8").read()

        # one same-capture group, keeper = HEIC original, loser = JPEG-in-.heic copy
        groups = [g for g in plan["groups"]
                  if {os.path.basename(m["path"]) for m in g["members"]}
                  == {"IMG_0001.HEIC", "IMG_0002.HEIC"}]
        self.assertEqual(len(groups), 1, json.dumps(plan["groups"], indent=1)[:2000])
        g = groups[0]
        self.assertEqual(g["tier"], "same")
        self.assertTrue(g.get("same_capture"))
        self.assertEqual(os.path.basename(g["keeper"]), "IMG_0001.HEIC")
        loser = next(m for m in g["members"] if not m["keep"])
        keeper = next(m for m in g["members"] if m["keep"])
        self.assertEqual(os.path.basename(loser["path"]), "IMG_0002.HEIC")
        self.assertEqual([os.path.basename(p) for p in loser["live"]], ["IMG_0002.MOV"])
        self.assertEqual([os.path.basename(p) for p in keeper["live"]], ["IMG_0001.MOV"])
        # findings on the loser: extension mismatch with origin + identical Live motion
        kinds = {f["kind"]: f for f in loser.get("findings") or []}
        self.assertIn("extension_mismatch", kinds)
        self.assertIn("IOS_PHONE", kinds["extension_mismatch"]["message"])
        self.assertIn("mobileUpload", kinds["extension_mismatch"]["origin"])
        self.assertIn("live_motion_identical", kinds)
        self.assertEqual(kinds["live_motion_identical"]["sha256"],
                         digest(os.path.join(self.lib, "grp", "IMG_0001.MOV")))
        # metadata hints from the loser's Takeout JSON (people + GPS), merge opt-in
        hints = " ".join(g["metadata_hints"])
        self.assertIn("people/face tags", hints)
        self.assertIn("GPS", hints)
        # keeper evidence names the same-capture class
        self.assertTrue(any("same capture" in e for e in keeper["evidence"]))
        # summary count line
        self.assertIn("same-capture low-res copies: 1 groups (1 files", summary)

        # same CID but visually different -> related, never grouped
        rel_pairs = [r for r in plan["related"]
                     if {os.path.basename(r["a"]), os.path.basename(r["b"])}
                     == {"REL_A.jpg", "REL_B.jpg"}]
        self.assertEqual(len(rel_pairs), 1, plan["related"])
        self.assertTrue(rel_pairs[0]["why"].startswith("same capture ID but visually different"))
        self.assertFalse(any(os.path.basename(rel_a) in
                             {os.path.basename(m["path"]) for m in gg["members"]} for gg in plan["groups"]))
        self.assertFalse(any(os.path.basename(rel_b) in
                             {os.path.basename(m["path"]) for m in gg["members"]} for gg in plan["groups"]))

        # orphan JPEG-in-.heic never flagged as a same-capture copy anywhere
        for gg in plan["groups"]:
            self.assertNotIn(orphan, [m["path"] for m in gg["members"]])
            self.assertFalse(gg.get("same_capture") and any(
                os.path.basename(m["path"]).startswith("ORPHAN") for m in gg["members"]))
        for rr in plan["related"]:
            if orphan in (rr.get("a"), rr.get("b")):
                self.assertFalse(rr["why"].startswith("same capture"),
                                 "orphan flagged as same-capture: %s" % rr)
        self.assertFalse(any(f.get("kind") == "extension_mismatch"
                             for gg in plan["groups"] for m in gg["members"]
                             if os.path.basename(m["path"]).startswith("ORPHAN")
                             for f in (m.get("findings") or [])))

    def test_rotated_copy_confirms_same(self):
        up, side = self.build_rotation_case()
        r = scan_lib(self.lib, self.out)
        self.assertEqual(r.returncode, 0, r.stderr[-1000:])
        plan = plan_of(self.out)
        groups = [g for g in plan["groups"]
                  if {os.path.basename(m["path"]) for m in g["members"]}
                  == {"ROT_A.jpg", "ROT_B.jpg"}]
        self.assertEqual(len(groups), 1, json.dumps(plan["groups"], indent=1)[:1500])
        self.assertTrue(groups[0].get("same_capture"))
        self.assertTrue(any("rotated " in e and "deg to match" in e
                            for m in groups[0]["members"] for e in m["evidence"]))

    def test_multigroup_heic_decoder_selects_primary_grid_and_rotation(self):
        heic, copy = self.build_group_case()
        # primary grid is 320x240 stored, EXIF orientation 6 => displayed 240x320
        self.assertEqual(sl.image_orientation(heic), 6)
        self.assertEqual(sl.native_size(heic), (240, 320))
        # helper: a naive single-stream ffmpeg decode picks an auxiliary/tile stream
        # (wrong dims), proving the fixture has the pitfall that used to break pHash.
        # (some ffmpeg builds already pick the primary stream; the fixture is the
        # multi-group shape, and our own decoder below must still yield 240x320)
        # our decoder matches the upright JPEG copy with the existing perceptual check
        c = sl.compare_frames(heic, copy, (240, 320), (180, 240))
        self.assertIsNotNone(c)
        self.assertTrue(c["same"], c)
        # a transient ffprobe failure must not fall back to the wrong stream or
        # cache the failure: decode returns None (review/related), then recovers.
        old_probe = sl.FFPROBE
        sl.FFPROBE = os.path.join(self.tmp, "missing-ffprobe")
        sl._HEIF_STREAM_CACHE.clear()
        try:
            self.assertIsNone(sl.decode(heic, 240, 320, "rgb24"))
            self.assertEqual(sl._HEIF_STREAM_CACHE, {})
        finally:
            sl.FFPROBE = old_probe
            sl._HEIF_STREAM_CACHE.clear()
        self.assertIsNotNone(sl.decode(heic, 240, 320, "rgb24"))
        # empty/unusable stream map surfaces a feature flag counted in summary.txt
        sl.FFPROBE = os.path.join(self.tmp, "missing-ffprobe-2")
        sl._HEIF_STREAM_CACHE.clear()
        try:
            feat = scan.features({"path": heic, "kind": "image", "duration": 0}, None)
            self.assertIsNone(feat["img"])
            self.assertTrue(feat.get("heif_undecodable"))
        finally:
            sl.FFPROBE = old_probe
            sl._HEIF_STREAM_CACHE.clear()

    def test_burst_guard_gate_stays_related(self):
        a, b = self.build_burst_case()
        r = scan_lib(self.lib, self.out)
        self.assertEqual(r.returncode, 0, r.stderr[-1000:])
        plan = plan_of(self.out)
        self.assertFalse(any({os.path.basename(m["path"]) for m in g["members"]}
                             == {"BURST_A.jpg", "BURST_B.jpg"} for g in plan["groups"]))
        rels = [r for r in plan["related"]
                if {os.path.basename(r["a"]), os.path.basename(r["b"])}
                == {"BURST_A.jpg", "BURST_B.jpg"}]
        self.assertEqual(len(rels), 1, plan["related"])
        self.assertIn("separate shots", rels[0]["why"])
        self.assertTrue(rels[0]["why"].startswith("same capture ID but visually different"))

    def test_subsec_or_offset_missing_copy_still_groups(self):
        self.build_subsec_missing_case()
        self.build_offset_missing_case()
        self.build_offset_conflict_case()
        r = scan_lib(self.lib, self.out)
        self.assertEqual(r.returncode, 0, r.stderr[-1000:])
        plan = plan_of(self.out)
        sc = [g for g in plan["groups"] if g.get("same_capture")]
        self.assertEqual(len(sc), 2, sc)
        names = [{os.path.basename(m["path"]) for m in g["members"]} for g in sc]
        self.assertIn({"SUB_A.jpg", "SUB_B.jpg"}, names)
        self.assertIn({"OFF_A.jpg", "OFF_B.jpg"}, names)
        # both offsets present and different: never a same-capture group
        self.assertFalse(any({"DOFF_A.jpg", "DOFF_B.jpg"} <=
                             {os.path.basename(m["path"]) for m in g["members"]} and
                             g.get("same_capture") for g in plan["groups"]))

    def test_heif_ipma_flags_and_irot(self):
        src = os.path.join(self.tmp, "ipma_src.png")
        plasma(src, 41, "160x60")
        tiles = []
        for i, x in enumerate((0, 80), 1):
            hv, data = hevc_item(src, 80, 60, x, 0, os.path.join(self.tmp, "ip%d.mp4" % i))
            tiles.append((i, data, 80, 60, hv))
        for ver, flags in ((0, 0), (0, 1), (1, 0), (1, 1)):
            path = os.path.join(self.tmp, "ipma_%d_%d.heic" % (ver, flags))
            build_heif(path, {"id": 10, "tiles": tiles, "rows": 1, "cols": 2,
                              "w": 160, "h": 60, "irot": 3},
                       ipma_ver=ver, ipma_flags=flags)
            info = sl._heif_parse(path)
            self.assertIsNotNone(info, "ipma v%d flags%d" % (ver, flags))
            self.assertEqual(info["grid"]["tiles"], [1, 2])
            self.assertEqual(sl.image_orientation(path), 6,  # irot 3 = 90 CW
                             "ipma v%d flags%d" % (ver, flags))
        # 32-bit grid field variant (flags bit 0) still parses its out dims.
        wide = os.path.join(self.tmp, "ipma_wide.heic")
        build_heif(wide, {"id": 10, "tiles": tiles, "rows": 1, "cols": 2,
                          "w": 160, "h": 60, "grid_wide": True})
        wi = sl._heif_parse(wide)
        self.assertEqual((wi["grid"]["out_w"], wi["grid"]["out_h"]), (160, 60))
        # irot takes precedence over Exif Orientation in both the decoder and
        # describe() (same source of truth): irot=0 (normal) vs Exif=6.
        p0 = os.path.join(self.tmp, "irot0_exif6.heic")
        build_heif(p0, {"id": 10, "tiles": tiles, "rows": 1, "cols": 2,
                        "w": 160, "h": 60, "irot": 0})
        self.assertEqual(sl.image_orientation(p0), 1)
        unit = {"path": p0, "sidecars": []}
        scan.describe(unit, {os.path.abspath(p0): {
            "Orientation": "6", "ImageWidth": "160", "ImageHeight": "60"}})
        self.assertEqual((unit["w"], unit["h"]), (160, 60))
        # ffprobe without -show_stream_groups (ffmpeg < 7) retries with
        # -show_streams and still decodes the primary grid.
        heic = os.path.join(self.tmp, "ipma_0_0.heic")
        real_probe = sl.FFPROBE
        if os.name != "nt":
            wrap = os.path.join(self.tmp, "ffprobe_nogroups")
            with open(wrap, "w") as fh:
                fh.write("#!/bin/sh\nfor a in \"$@\"; do [ \"$a\" = -show_stream_groups ] && exit 1; done\n"
                         "exec " + real_probe + " \"$@\"\n")
            os.chmod(wrap, 0o755)
            try:
                sl.FFPROBE = wrap
                sl._HEIF_STREAM_CACHE.clear()
                self.assertIsNotNone(sl.decode(heic, 240, 320, "rgb24"))
            finally:
                sl.FFPROBE = real_probe
                sl._HEIF_STREAM_CACHE.clear()
        # no irot/exif: orientation unknown (None), describe falls back to
        # ExifTool tags; a 1x1 grid still decodes via single-stream filter.
        pnone = os.path.join(self.tmp, "no_ori.heic")
        build_heif(pnone, {"id": 10, "tiles": tiles, "rows": 1, "cols": 2,
                           "w": 160, "h": 60})
        self.assertIsNone(sl.image_orientation(pnone))
        un = {"path": pnone, "sidecars": []}
        scan.describe(un, {os.path.abspath(pnone): {
            "Orientation": "6", "ImageWidth": "160", "ImageHeight": "60"}})
        self.assertEqual((un["w"], un["h"]), (60, 160))
        # malformed grid (rows*cols != dimg tile count) fails closed (decode None)
        bad = os.path.join(self.tmp, "bad_grid.heic")
        build_heif(bad, {"id": 10, "tiles": tiles, "rows": 2, "cols": 2,
                         "w": 160, "h": 60})
        self.assertIsNone(sl.decode(bad, 160, 60, "rgb24"))
        # 1x1 grid decodes instead of returning undecodable
        src1 = os.path.join(self.tmp, "one_src.png")
        plasma(src1, 43, "80x60")
        hv1, d1 = hevc_item(src1, 80, 60, 0, 0, os.path.join(self.tmp, "one_tile.mp4"))
        one = os.path.join(self.tmp, "one_grid.heic")
        build_heif(one, {"id": 10, "tiles": [(1, d1, 80, 60, hv1)], "rows": 1,
                         "cols": 1, "w": 80, "h": 60})
        self.assertEqual(sl.native_size(one), (80, 60))
        self.assertIsNotNone(sl.decode(one, 80, 60, "rgb24"))
        # real-world irot-only HEIC (no Exif Orientation): decoded displayed image
        # matches the upright reference picture.
        ref = os.path.join(self.tmp, "ipma_ref.jpg")
        ff("-i", src, "-vf", "transpose=1", "-frames:v", "1", "-q:v", "2", ref)
        self.assertEqual(sl.image_orientation(heic), 6)
        self.assertEqual(sl.native_size(heic), (60, 160))
        c = sl.compare_frames(heic, ref, (60, 160), (60, 160))
        self.assertIsNotNone(c)
        self.assertTrue(c["same"], c)

    # ---- 4: opt-in merge metadata path -----------------------------------
    def test_merge_metadata_opt_in_and_undo(self):
        heic, copy = self.build_group_case()
        r = scan_lib(self.lib, self.out)
        self.assertEqual(r.returncode, 0, r.stderr[-1000:])
        plan = plan_of(self.out)
        g = next(g for g in plan["groups"] if g.get("same_capture"))
        keeper = next(m for m in g["members"] if m["keep"])["path"]
        # without --merge-metadata nothing is written beside the keeper
        r0 = run([sys.executable, "-I", os.path.join(SCRIPTS, "apply.py"),
                  os.path.join(self.out, "plan.json")])
        self.assertEqual(r0.returncode, 0, r0.stdout + r0.stderr)
        self.assertFalse(os.path.exists(keeper + ".xmp"))
        # opt-in merge writes keeper XMP with people/GPS from the copy's sidecar
        r1 = run([sys.executable, "-I", os.path.join(SCRIPTS, "apply.py"),
                  os.path.join(self.out, "plan.json"), "--apply", "--merge-metadata"])
        self.assertEqual(r1.returncode, 0, r1.stdout + r1.stderr)
        self.assertTrue(os.path.exists(keeper + ".xmp"))
        with open(keeper + ".xmp", encoding="utf-8", errors="replace") as fh:
            xmp = fh.read()
        self.assertIn("Person A", xmp)
        self.assertIn("GPSLatitude", xmp)
        self.assertIn("GPSLongitude", xmp)
        # loser still + its motion video moved together
        self.assertFalse(os.path.exists(copy))
        self.assertFalse(os.path.exists(os.path.join(self.lib, "grp", "IMG_0002.MOV")))
        self.assertTrue(os.path.exists(os.path.join(self.lib, "_duplicados", "grp",
                                                   "IMG_0002.HEIC")))
        self.assertTrue(os.path.exists(os.path.join(self.lib, "_duplicados", "grp",
                                                   "IMG_0002.MOV")))
        # undo restores both file and removes the created XMP
        r2 = run([sys.executable, "-I", os.path.join(SCRIPTS, "undo.py"),
                  os.path.join(self.out, "journal.jsonl")])
        self.assertEqual(r2.returncode, 0, r2.stdout + r2.stderr)
        self.assertTrue(os.path.exists(copy))
        self.assertTrue(os.path.exists(os.path.join(self.lib, "grp", "IMG_0002.MOV")))
        self.assertFalse(os.path.exists(keeper + ".xmp"))

    # ---- 5: no-CID libraries keep the old plan shape ---------------------
    def test_plain_library_has_no_same_capture_fields(self):
        d = os.path.join(self.lib, "plain")
        a = os.path.join(d, "P1.jpg")
        b = os.path.join(d, "P2.jpg")
        jpeg_photo(a, 31)
        shutil.copy2(a, b)
        r = scan_lib(self.lib, self.out)
        self.assertEqual(r.returncode, 0, r.stderr[-1000:])
        plan = plan_of(self.out)
        for g in plan["groups"]:
            self.assertNotIn("same_capture", g)
            for m in g["members"]:
                self.assertNotIn("findings", m)
                self.assertNotIn("same_capture", m)
        summary = open(os.path.join(self.out, "summary.txt"), encoding="utf-8").read()
        self.assertIn("same-capture low-res copies: 0 groups (0 files, 0.00 GB)", summary)


@unittest.skipUnless(HAVE, "needs ffmpeg + ffprobe + exiftool")
class SameCaptureHelpers(unittest.TestCase):
    def test_cache_version_bumped_invalidates_old_features(self):
        self.assertGreaterEqual(scan.CACHE_VERSION, 6)
        with tempfile.TemporaryDirectory() as d:
            f = os.path.join(d, "x.heic")
            with open(f, "wb") as fh:
                fh.write(b"abc")
            old_ts = 1600000000
            os.utime(f, (old_ts, old_ts))
            c = scan.Cache(os.path.join(d, "cache.sqlite"))
            try:
                self.assertTrue(c.put(f, "feat", {"old": 1}, {"dedup": 5}))
                self.assertIsNone(c.get(f, "feat", scan.VERSIONS),
                                  "stale CACHE_VERSION feature entry was reused")
                self.assertTrue(c.put(f, "feat", {"new": 1}, scan.VERSIONS))
                self.assertEqual(c.get(f, "feat", scan.VERSIONS), {"new": 1})
            finally:
                c.close()

    def test_takeout_origin_formats(self):
        self.assertEqual(scan._takeout_origin({"googlePhotosOrigin": {
            "mobileUpload": {"deviceType": "IOS_PHONE"}}}), "mobileUpload / IOS_PHONE")
        self.assertEqual(scan._takeout_origin({"googlePhotosOrigin": {
            "thirdPartyApp": {"appName": "Apple Data and Privacy"}}}),
            "thirdPartyApp: Apple Data and Privacy")
        self.assertIsNone(scan._takeout_origin({}))

    def test_same_capture_key_requires_still_cid_dto_model(self):
        base = {"kind": "image", "cid": "X", "dto": "2024-01-01 00:00:00",
                "dto_offset": -180, "model": "SynthCam"}
        self.assertEqual(scan._same_capture_key(base),
                         ("X", "2024-01-01 00:00:00", -180, "synthcam"))
        self.assertIsNone(scan._same_capture_key(dict(base, kind="video")))
        self.assertIsNone(scan._same_capture_key(dict(base, cid=None)))
        self.assertIsNone(scan._same_capture_key(dict(base, model="")))
        self.assertIsNone(scan._same_capture_key(dict(base, dto="")))
        # strict ContentIdentifier: MediaGroupUUID fallback alone never qualifies
        self.assertIsNone(scan._same_capture_key(dict(base, cid="MG-1", content_identifier=None)))
        self.assertEqual(scan._same_capture_key(dict(base, cid="MG-1", content_identifier="CID-1"))[0],
                         "CID-1")
        # capture_offset (OffsetTimeOriginal only) drives the key when present
        self.assertEqual(scan._same_capture_key(dict(base, dto_offset=-180, capture_offset=None))[2],
                         None)
        self.assertEqual(scan._same_capture_key(dict(base, dto_offset=300, capture_offset=-180))[2],
                         -180)


if __name__ == "__main__":
    unittest.main(verbosity=2)
