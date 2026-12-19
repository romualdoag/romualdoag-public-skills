#!/usr/bin/env python3
"""Rewrite a PNG with recomputed chunk CRCs (standard library only).

Usage: python3 -I png_fix_crc.py INPUT.png OUTPUT.png

Fixes files where only the CRC fields are wrong (bit flip in the checksum,
buggy writer). If the chunk *data* itself is damaged the output may still not
decode - diagnose it again afterwards. Never modifies INPUT; refuses to
overwrite an existing OUTPUT and refuses any path inside a *.photoslibrary
bundle (INPUT or OUTPUT, also through symlinks).
"""
import os
import struct
import sys
import zlib

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import medialib as ml  # noqa: E402

SIG = b"\x89PNG\r\n\x1a\n"


def main():
    ml.fix_stdio()
    if len(sys.argv) != 3:
        print(__doc__)
        sys.exit(2)
    src, dst = sys.argv[1], sys.argv[2]
    # never read or write inside a Photos library (also through symlinks)
    ml.refuse_if_photos_library(src, what="INPUT")
    ml.refuse_if_photos_library(dst, what="OUTPUT")
    if os.path.abspath(src) == os.path.abspath(dst) or os.path.exists(dst):
        sys.exit("refusing: OUTPUT must be a new file different from INPUT")
    data = open(src, "rb").read()
    if not data.startswith(SIG):
        sys.exit("not a PNG (bad signature)")
    out, pos, fixed = [SIG], len(SIG), 0
    while pos + 8 <= len(data):
        length, ctype = struct.unpack(">I4s", data[pos:pos + 8])
        body = data[pos + 8:pos + 8 + length]
        if len(body) < length:
            print(f"chunk {ctype!r} at {pos} truncated; stopping (file was cut short)")
            break
        stored = data[pos + 8 + length:pos + 12 + length]
        crc = zlib.crc32(ctype + body) & 0xFFFFFFFF
        if stored != struct.pack(">I", crc):
            fixed += 1
            print(f"chunk {ctype.decode('latin-1')} at {pos}: CRC "
                  f"{stored.hex() or 'missing'} -> {crc:08x}")
        out.append(struct.pack(">I4s", length, ctype) + body + struct.pack(">I", crc))
        pos += 12 + length
        if ctype == b"IEND":
            break
    else:
        out.append(struct.pack(">I4sI", 0, b"IEND", zlib.crc32(b"IEND") & 0xFFFFFFFF))
        print("IEND missing; appended")
    with open(dst, "xb") as f:
        f.write(b"".join(out))
    print(f"wrote {dst} ({fixed} CRC(s) corrected)")


if __name__ == "__main__":
    main()
