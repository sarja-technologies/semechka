"""A real, nicely UV-mapped textured binary glTF for the browser tests: a torus with a checker texture and a PBR base colour (no 3D library needed)."""
from __future__ import annotations

import json
import math
import struct
import zlib


def png_checker(n: int = 256, cells: int = 8, a=(232, 119, 34), b=(32, 140, 150)) -> bytes:
    rows = []
    for y in range(n):
        row = bytearray(b"\x00")
        for x in range(n):
            row += bytes(a if ((x * cells // n) + (y * cells // n)) % 2 == 0 else b)
        rows.append(bytes(row))

    def chunk(t, d):
        c = struct.pack(">I", len(d)) + t + d
        return c + struct.pack(">I", zlib.crc32(t + d) & 0xFFFFFFFF)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", n, n, 8, 2, 0, 0, 0)) + chunk(b"IDAT", zlib.compress(b"".join(rows), 6)) + chunk(b"IEND", b"")


def torus_glb(major: float = 1.0, minor: float = 0.38, nu: int = 56, nv: int = 28, textured: bool = True) -> bytes:
    pos, nrm, uv = [], [], []
    for i in range(nu + 1):
        u = i / nu * 2 * math.pi
        for j in range(nv + 1):
            v = j / nv * 2 * math.pi
            cx, cz = math.cos(u), math.sin(u)
            x, y, z = (major + minor * math.cos(v)) * cx, minor * math.sin(v), (major + minor * math.cos(v)) * cz
            pos += [x, y, z]
            nrm += [math.cos(v) * cx, math.sin(v), math.cos(v) * cz]
            uv += [i / nu, j / nv]
    idx = []
    for i in range(nu):
        for j in range(nv):
            a, b = i * (nv + 1) + j, (i + 1) * (nv + 1) + j
            idx += [a, b, a + 1, b, b + 1, a + 1]
    def pad(b: bytes) -> bytes:
        return b + b"\0" * (-len(b) % 4)
    P, N, U, I = struct.pack(f"<{len(pos)}f", *pos), struct.pack(f"<{len(nrm)}f", *nrm), struct.pack(f"<{len(uv)}f", *uv), pad(struct.pack(f"<{len(idx)}H", *idx))
    png = pad(png_checker()) if textured else b""
    parts = [P, N] + ([U] if textured else []) + [I] + ([png] if textured else [])
    off, views = 0, []
    for p in parts:
        views.append({"buffer": 0, "byteOffset": off, "byteLength": len(p)})
        off += len(p)
    cnt = len(pos) // 3
    acc = [{"bufferView": 0, "componentType": 5126, "count": cnt, "type": "VEC3", "min": [-major - minor, -minor, -major - minor], "max": [major + minor, minor, major + minor]},
           {"bufferView": 1, "componentType": 5126, "count": cnt, "type": "VEC3"}]
    attrs = {"POSITION": 0, "NORMAL": 1}
    if textured:
        acc.append({"bufferView": 2, "componentType": 5126, "count": cnt, "type": "VEC2"})
        attrs["TEXCOORD_0"] = 2
    iv = 3 if textured else 2
    acc.append({"bufferView": iv, "componentType": 5123, "count": len(idx), "type": "SCALAR"})
    g = {"asset": {"version": "2.0", "generator": "semechka-tests"}, "scene": 0, "scenes": [{"nodes": [0]}], "nodes": [{"mesh": 0, "name": "torus"}],
         "meshes": [{"primitives": [{"attributes": attrs, "indices": len(acc) - 1, "material": 0}]}],
         "materials": [{"name": "checker", "pbrMetallicRoughness": {"metallicFactor": 0.0, "roughnessFactor": 0.7, **({"baseColorTexture": {"index": 0}} if textured else {"baseColorFactor": [0.8, 0.4, 0.2, 1.0]})}}],
         "buffers": [{"byteLength": off}], "bufferViews": views, "accessors": acc}
    if textured:
        g["images"] = [{"bufferView": 4, "mimeType": "image/png"}]
        g["textures"] = [{"source": 0}]
    js = pad(json.dumps(g).replace(" ", "").encode()).replace(b"\0", b" ")
    bin_ = b"".join(parts)
    return struct.pack("<4sII", b"glTF", 2, 12 + 8 + len(js) + 8 + len(bin_)) + struct.pack("<I4s", len(js), b"JSON") + js + struct.pack("<I4s", len(bin_), b"BIN\0") + bin_


if __name__ == "__main__":
    import sys
    open(sys.argv[1], "wb").write(torus_glb())
