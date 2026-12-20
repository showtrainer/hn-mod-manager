"""Draw the app icon (a house with a green check mark) and save assets/icon.ico.

Standard library only: shapes are rasterised with 4x4 supersampling, each size is stored
as a PNG inside the .ico (supported since Windows Vista).

    python scripts/make_icon.py
"""
from __future__ import annotations

import struct
import zlib
from pathlib import Path

SIZES = (16, 24, 32, 48, 64, 128, 256)
OUT = Path(__file__).resolve().parent.parent / "assets" / "icon.ico"

BG = (43, 58, 85)  # dark blue tile
WALL = (245, 240, 230)
ROOF = (217, 69, 59)
DOOR = (60, 45, 40)
WINDOW = (120, 170, 220)
BADGE = (46, 160, 67)
TICK = (255, 255, 255)


def _in_rounded_rect(x, y, x0, y0, x1, y1, r):
    if not (x0 <= x <= x1 and y0 <= y <= y1):
        return False
    cx = min(max(x, x0 + r), x1 - r)
    cy = min(max(y, y0 + r), y1 - r)
    return (x - cx) ** 2 + (y - cy) ** 2 <= r * r


def _in_triangle(x, y, a, b, c):
    def side(p, q):
        return (q[0] - p[0]) * (y - p[1]) - (q[1] - p[1]) * (x - p[0])
    s1, s2, s3 = side(a, b), side(b, c), side(c, a)
    return (s1 >= 0 and s2 >= 0 and s3 >= 0) or (s1 <= 0 and s2 <= 0 and s3 <= 0)


def _near_segment(x, y, p, q, width):
    px, py = q[0] - p[0], q[1] - p[1]
    t = max(0.0, min(1.0, ((x - p[0]) * px + (y - p[1]) * py) / (px * px + py * py)))
    dx, dy = x - (p[0] + t * px), y - (p[1] + t * py)
    return dx * dx + dy * dy <= (width / 2) ** 2


def _color_at(x, y):
    """Colour of the point (x, y) in a 1x1 unit square, or None for transparent."""
    # badge (drawn last = on top)
    if (x - 0.76) ** 2 + (y - 0.76) ** 2 <= 0.205 ** 2:
        if _near_segment(x, y, (0.66, 0.77), (0.73, 0.84), 0.07) or \
                _near_segment(x, y, (0.73, 0.84), (0.87, 0.68), 0.07):
            return TICK
        return BADGE
    if (x - 0.76) ** 2 + (y - 0.76) ** 2 <= 0.24 ** 2:
        return BG  # ring that separates the badge from the house
    if _in_triangle(x, y, (0.5, 0.14), (0.13, 0.47), (0.87, 0.47)):
        return ROOF
    if 0.22 <= x <= 0.78 and 0.46 <= y <= 0.84:
        if 0.43 <= x <= 0.57 and 0.62 <= y <= 0.84:
            return DOOR
        if 0.28 <= x <= 0.39 and 0.53 <= y <= 0.64:
            return WINDOW
        return WALL
    if _in_rounded_rect(x, y, 0.02, 0.02, 0.98, 0.98, 0.18):
        return BG
    return None


def render(size: int, ss: int = 4) -> bytes:
    rows = []
    for py in range(size):
        row = bytearray([0])  # PNG filter: none
        for px in range(size):
            r = g = b = a = 0
            for sy in range(ss):
                for sx in range(ss):
                    c = _color_at((px + (sx + 0.5) / ss) / size, (py + (sy + 0.5) / ss) / size)
                    if c:
                        r, g, b, a = r + c[0], g + c[1], b + c[2], a + 1
            n = ss * ss
            row += bytes((r // a, g // a, b // a, 255 * a // n) if a else (0, 0, 0, 0))
        rows.append(bytes(row))
    return _png(size, size, b"".join(rows))


def _png(w: int, h: int, raw: bytes) -> bytes:
    def chunk(tag, data):
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 6, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw, 9)) + chunk(b"IEND", b""))


def make_ico(path: Path = OUT) -> Path:
    images = [render(s) for s in SIZES]
    header = struct.pack("<HHH", 0, 1, len(images))
    offset = 6 + 16 * len(images)
    entries, data = b"", b""
    for size, png in zip(SIZES, images):
        dim = 0 if size >= 256 else size
        entries += struct.pack("<BBBBHHII", dim, dim, 0, 0, 1, 32, len(png), offset + len(data))
        data += png
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(header + entries + data)
    (path.parent / "icon.png").write_bytes(images[-1])  # for the README
    return path


if __name__ == "__main__":
    print(make_ico())
