"""
Generate Ghost Rider CB app icons using only the Python standard library.

Produces:
  web/icons/icon-192.png
  web/icons/icon-512.png
  web/icons/maskable-512.png   (extra 20 % safe-zone padding for maskable)
  web/icons/icon.svg           (source; also used as favicon reference)

No third-party imaging libraries required — PNGs are built from raw RGBA pixels
using Python's zlib and struct modules.
"""
from __future__ import annotations

import pathlib
import struct
import zlib

OUT = pathlib.Path(__file__).parent.parent / "web" / "icons"
OUT.mkdir(parents=True, exist_ok=True)

# ── Colour palette (matches style.css CSS variables) ─────────────────────────
BG      = (0x0a, 0x0b, 0x0c, 0xff)   # --bg: near-black body
AMBER   = (0xe8, 0xa0, 0x20, 0xff)   # --amber: phosphor amber
PURPLE  = (0xa8, 0x55, 0xf7, 0xff)   # --ghost-tint: ghost pin purple
WHITE   = (0xff, 0xff, 0xff, 0xff)
TRANSP  = (0x00, 0x00, 0x00, 0x00)


# ── Minimal PNG encoder ───────────────────────────────────────────────────────

def _png_chunk(tag: bytes, data: bytes) -> bytes:
    crc = zlib.crc32(tag + data) & 0xFFFFFFFF
    return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", crc)


def rgba_to_png(pixels: list[list[tuple[int,int,int,int]]], size: int) -> bytes:
    """Encode a size×size RGBA pixel grid as a PNG bytestring."""
    # PNG signature
    sig = b"\x89PNG\r\n\x1a\n"

    # IHDR
    ihdr_data = struct.pack(">IIBBBBB", size, size, 8, 2, 0, 0, 0)
    # colour type 6 = RGBA (8-bit depth per channel)
    ihdr_data = struct.pack(">II", size, size) + bytes([8, 6, 0, 0, 0])
    ihdr = _png_chunk(b"IHDR", ihdr_data)

    # Scanlines: filter byte (0 = None) + raw RGBA
    raw_rows = bytearray()
    for row in pixels:
        raw_rows.append(0)                                # filter type None
        for r, g, b, a in row:
            raw_rows += bytes([r, g, b, a])

    idat = _png_chunk(b"IDAT", zlib.compress(bytes(raw_rows), 9))
    iend = _png_chunk(b"IEND", b"")
    return sig + ihdr + idat + iend


# ── Drawing primitives ────────────────────────────────────────────────────────

def _dist(cx: float, cy: float, x: int, y: int) -> float:
    return ((x - cx) ** 2 + (y - cy) ** 2) ** 0.5


def _circle(
    px: list[list[tuple]], size: int,
    cx: float, cy: float, r: float, colour: tuple,
    aa: int = 2,
) -> None:
    """Fill a circle with 2× super-sampled anti-aliasing."""
    r2, r2o = (r * aa) ** 2, ((r + 1) * aa) ** 2
    ix0 = max(0, int(cx - r - 2))
    ix1 = min(size, int(cx + r + 2))
    iy0 = max(0, int(cy - r - 2))
    iy1 = min(size, int(cy + r + 2))

    for iy in range(iy0, iy1):
        for ix in range(ix0, ix1):
            # Count sub-pixel samples inside the circle
            hits = 0
            for sy in range(aa):
                for sx in range(aa):
                    fx = ix * aa + sx + 0.5 - cx * aa
                    fy = iy * aa + sy + 0.5 - cy * aa
                    if fx * fx + fy * fy <= r2o:
                        hits += 1

            if hits == 0:
                continue
            alpha = hits / (aa * aa)

            # Blend colour onto existing pixel
            pr, pg, pb, pa = px[iy][ix]
            cr, cg, cb, ca = colour
            na = pa / 255.0 * (1 - alpha * ca / 255.0) + alpha * ca / 255.0
            if na < 1e-9:
                continue
            blend = lambda base, over: int(
                (base * (pa / 255.0) * (1 - alpha * ca / 255.0) + over * alpha * ca / 255.0) / na
            )
            px[iy][ix] = (blend(pr, cr), blend(pg, cg), blend(pb, cb), int(na * 255))


def _filled_ghost(size: int, padding: int = 0) -> list[list[tuple]]:
    """
    Draw a ghost silhouette on a dark background.

    Shape:  dome (semicircle) on top of a rectangular body with three
    rounded scallops on the bottom — classic Pac-Man ghost outline.
    Eyes are amber dots.  A small amber antenna arc sits on top.
    """
    s = size - 2 * padding   # drawing area
    ox, oy = padding, padding  # origin offset

    # Background
    px: list[list[tuple]] = [[BG for _ in range(size)] for _ in range(size)]

    # Ghost body dimensions
    gw = s * 0.60           # ghost width
    gh = s * 0.72           # ghost height
    gx = ox + (s - gw) / 2  # left edge
    gy = oy + s * 0.12       # top edge

    # Dome radius — matches gw/2 so the top is a perfect semicircle
    dome_r  = gw / 2
    dome_cx = gx + dome_r
    dome_cy = gy + dome_r

    # --- Ghost body fill (dome + rectangle) with PURPLE ---
    # First draw the dome
    for iy in range(size):
        for ix in range(size):
            # Dome part: semicircle top half
            dx, dy = ix - dome_cx, iy - dome_cy
            in_dome = (dx * dx + dy * dy <= dome_r * dome_r) and iy <= dome_cy
            # Rectangular body below the dome centre
            in_rect = (gx <= ix <= gx + gw) and (dome_cy <= iy <= gy + gh)
            if in_dome or in_rect:
                px[iy][ix] = PURPLE

    # Scallop cutouts on the bottom: three bumps
    scallop_r = gw / 6
    scallop_y = gy + gh  # bottom baseline
    for k in range(3):
        scx = gx + scallop_r + k * 2 * scallop_r
        # Remove pixels inside each scallop semicircle (cut up into the body)
        for iy in range(size):
            for ix in range(size):
                dx, dy = ix - scx, iy - scallop_y
                if dx * dx + dy * dy <= scallop_r * scallop_r and iy >= scallop_y:
                    px[iy][ix] = BG

    # Anti-aliased amber eyes
    eye_r  = gw * 0.085
    eye_y  = dome_cy - dome_r * 0.05
    eye_lx = dome_cx - gw * 0.17
    eye_rx = dome_cx + gw * 0.17
    _circle(px, size, eye_lx, eye_y, eye_r, AMBER)
    _circle(px, size, eye_rx, eye_y, eye_r, AMBER)

    # Tiny amber radio antenna arc — two pixels wide at the top of the dome
    ant_cx = dome_cx
    ant_cy = dome_cy - dome_r
    ant_r  = dome_r * 0.30
    _circle(px, size, ant_cx, ant_cy - ant_r * 0.6, ant_r, AMBER)

    return px


def _make_png(size: int, padding: int = 0) -> bytes:
    px = _filled_ghost(size, padding)
    return rgba_to_png(px, size)


# ── SVG source ────────────────────────────────────────────────────────────────

def _make_svg() -> str:
    """
    Scalable ghost icon as an SVG string.

    Coordinates match the raster art: dome + rect + three scallop cutouts +
    amber eyes + amber antenna dot.
    """
    return """\
<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 100" width="100" height="100">
  <!-- Background -->
  <rect width="100" height="100" fill="#0a0b0c"/>
  <!-- Ghost body: dome + rectangular body -->
  <path d="M20,55 a30,30 0 0,1 60,0 L80,80
           Q73.3,74 66.7,80 Q60,74 53.3,80 Q46.7,74 40,80 Q33.3,74 26.7,80 Q20,74 20,80 Z"
        fill="#a855f7"/>
  <!-- Left eye -->
  <circle cx="39" cy="52" r="5" fill="#e8a020"/>
  <!-- Right eye -->
  <circle cx="61" cy="52" r="5" fill="#e8a020"/>
  <!-- Antenna dot -->
  <circle cx="50" cy="22" r="4" fill="#e8a020"/>
</svg>
"""


# ── Write output files ────────────────────────────────────────────────────────

if __name__ == "__main__":
    # Regular icons
    for sz in (192, 512):
        path = OUT / f"icon-{sz}.png"
        path.write_bytes(_make_png(sz))
        print(f"wrote {path}")

    # Maskable 512 — 20 % safe-zone padding on each side
    pad = int(512 * 0.10)   # 10 % each side = 20 % total inset (matches maskable spec)
    path = OUT / "maskable-512.png"
    path.write_bytes(_make_png(512, padding=pad))
    print(f"wrote {path}")

    # SVG source
    svg_path = OUT / "icon.svg"
    svg_path.write_text(_make_svg(), encoding="utf-8")
    print(f"wrote {svg_path}")

    print("Done.")
