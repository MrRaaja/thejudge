"""Generate the dashboard's pixel art (The Judge theme) as crisp PNGs and SVGs.

Original art, drawn in code on a pixel grid: a wood-panelled courtroom with the judge's bench,
a gavel and the scales of justice, plus a judge sprite in robe and wig. Run from the repo root:

    uv run python scripts/make_pixel_art.py

Writes src/thejudge/web/static/{judge-banner.png, judge.png, icons/icon-*.png, gavel.svg, stars.svg}.
"""
from __future__ import annotations

import random
import struct
import zlib
from pathlib import Path

OUT = Path(__file__).resolve().parents[1] / "src" / "thejudge" / "web" / "static"

# Palette
WALL = ["#0a0810", "#110d1a", "#181226", "#1f1832", "#271f3e", "#30264a"]
WOOD, WOOD_LIT, WOOD_DARK, WOOD_DEEP = "#4a2c1a", "#6b4326", "#33200f", "#21140a"
GOLD, GOLD_HI, GOLD_DARK = "#e2bd5f", "#f6dc93", "#9c7a2e"
WINDOW, WINDOW_HI = "#2f4a8c", "#6f9de0"
STAR_DIM, STAR_BLUE = "#7f8cc4", "#9fdcff"
FLOOR, FLOOR_LINE = "#140c06", "#26170b"
STONE, STONE_LIT = "#1d1830", "#2c2547"

BAYER = [[0, 8, 2, 10], [12, 4, 14, 6], [3, 11, 1, 9], [15, 7, 13, 5]]


class Canvas:
    def __init__(self, w: int, h: int):
        self.w, self.h = w, h
        self.px: dict[tuple[int, int], str] = {}

    def set(self, x: int, y: int, c: str) -> None:
        if 0 <= x < self.w and 0 <= y < self.h:
            self.px[(x, y)] = c

    def get(self, x: int, y: int) -> str | None:
        return self.px.get((x, y))

    def rect(self, x0: int, y0: int, x1: int, y1: int, c: str) -> None:
        for y in range(y0, y1 + 1):
            for x in range(x0, x1 + 1):
                self.set(x, y, c)

    def png(self) -> bytes:
        """RGBA PNG with the standard library (zlib + struct); empty pixels are clear."""
        rows = bytearray()
        for y in range(self.h):
            rows.append(0)
            for x in range(self.w):
                c = self.px.get((x, y))
                rows += bytes.fromhex(c[1:]) + b"\xff" if c else b"\0\0\0\0"

        def chunk(kind: bytes, data: bytes) -> bytes:
            return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

        return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", self.w, self.h, 8, 6, 0, 0, 0))
                + chunk(b"IDAT", zlib.compress(bytes(rows), 9)) + chunk(b"IEND", b""))

    def svg(self) -> str:
        out = [f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {self.w} {self.h}" '
               f'width="{self.w}" height="{self.h}" shape-rendering="crispEdges">']
        for y in range(self.h):
            x = 0
            while x < self.w:
                c = self.px.get((x, y))
                if c is None:
                    x += 1
                    continue
                run = 1
                while self.px.get((x + run, y)) == c:
                    run += 1
                out.append(f'<rect x="{x}" y="{y}" width="{run}" height="1" fill="{c}"/>')
                x += run
        out.append("</svg>")
        return "".join(out)


def wall(cv: Canvas, bottom: int) -> None:
    """Dithered vertical gradient wall."""
    bands = len(WALL) - 1
    for y in range(bottom):
        f = y / max(bottom - 1, 1) * bands
        i = min(int(f), bands - 1)
        for x in range(cv.w):
            cv.set(x, y, WALL[i + 1] if BAYER[y % 4][x % 4] < (f - i) * 16 else WALL[i])


def pillar(cv: Canvas, x0: int, x1: int, top: int, bottom: int) -> None:
    cv.rect(x0, top, x1, bottom, STONE)
    for y in range(top, bottom + 1):
        cv.set(x1, y, STONE_LIT)
    cv.rect(x0 - 1, top, x1 + 1, top + 1, GOLD_DARK)  # capital
    cv.rect(x0 - 1, bottom - 1, x1 + 1, bottom, GOLD_DARK)  # base


def arched_window(cv: Canvas, x0: int, x1: int, top: int, bottom: int) -> None:
    mid = (x0 + x1) / 2
    r = (x1 - x0) / 2
    for y in range(top, bottom + 1):
        for x in range(x0, x1 + 1):
            if y < top + r and ((x - mid) ** 2 + (y - top - r) ** 2) > r * r:
                continue
            cv.set(x, y, WINDOW_HI if (x + y) % 7 == 0 else WINDOW)
    for y in range(top, bottom + 1):  # mullion
        cv.set(round(mid), y, GOLD_DARK)
    cv.rect(x0, int(top + r + 3), x1, int(top + r + 3), GOLD_DARK)
    for y in range(int(top + r), bottom + 1):  # frame
        cv.set(x0 - 1, y, GOLD_DARK)
        cv.set(x1 + 1, y, GOLD_DARK)


def wainscot(cv: Canvas, x0: int, x1: int, top: int, bottom: int) -> None:
    """Wood panelling with recessed panels and a gold rail."""
    cv.rect(x0, top, x1, bottom, WOOD)
    cv.rect(x0, top, x1, top, WOOD_LIT)
    cv.rect(x0, top + 1, x1, top + 1, GOLD_DARK)
    for px in range(x0 + 3, x1 - 8, 14):
        cv.rect(px, top + 5, px + 9, bottom - 3, WOOD_DARK)
        cv.rect(px, top + 5, px + 9, top + 5, WOOD_DEEP)
        cv.rect(px + 9, top + 6, px + 9, bottom - 3, WOOD_LIT)


def scales(cv: Canvas, cx: int, base: int, height: int) -> None:
    """The scales of justice: pole, beam, two hanging pans, gold."""
    for y in range(base - height, base):
        cv.set(cx, y, GOLD)
    cv.rect(cx - 3, base - 1, cx + 3, base, GOLD_DARK)
    cv.rect(cx - 1, base - 2, cx + 1, base - 2, GOLD)
    top = base - height
    cv.set(cx, top - 1, GOLD_HI)
    cv.rect(cx - 10, top, cx + 10, top, GOLD)
    for side in (-10, 10):
        px = cx + side
        for y in range(top + 1, top + 9):  # chains
            cv.set(px - 3 + (y - top) // 3, y, GOLD_DARK)
            cv.set(px + 3 - (y - top) // 3, y, GOLD_DARK)
        cv.rect(px - 4, top + 9, px + 4, top + 9, GOLD)
        cv.rect(px - 3, top + 10, px + 3, top + 10, GOLD_DARK)
        cv.rect(px - 2, top + 11, px + 2, top + 11, GOLD_DARK)


def gavel_on_block(cv: Canvas, x: int, y: int) -> None:
    """A gavel resting on its sound block, on the bench top at row y."""
    cv.rect(x, y - 3, x + 9, y - 1, WOOD_LIT)  # sound block
    cv.rect(x, y - 1, x + 9, y - 1, WOOD_DARK)
    cv.rect(x - 2, y, x + 11, y, GOLD_DARK)
    cv.rect(x + 4, y - 11, x + 14, y - 8, WOOD_DARK)  # head
    cv.rect(x + 4, y - 11, x + 14, y - 11, WOOD_LIT)
    cv.rect(x + 4, y - 11, x + 4, y - 8, GOLD)
    cv.rect(x + 14, y - 11, x + 14, y - 8, GOLD)
    cv.rect(x + 8, y - 7, x + 9, y - 4, WOOD_DARK)  # handle down to the block


def banner() -> Canvas:
    # Open wall on the left (the page title sits there), the bench with gavel and scales on the right.
    W, H, floor = 384, 80, 71
    rng = random.Random(7)
    cv = Canvas(W, H)
    wall(cv, floor)
    for x in range(W):  # a faint dust of light
        if rng.random() < 0.08:
            cv.set(x, rng.randrange(0, 40), STAR_DIM if rng.random() < 0.7 else STAR_BLUE)
    for x0 in (22, 120, 218, 316):
        pillar(cv, x0, x0 + 5, 6, 62)
    for x0 in (64, 162, 260):
        arched_window(cv, x0, x0 + 18, 14, 54)
    wainscot(cv, 0, W - 1, 54, floor - 1)
    cv.rect(0, floor, W - 1, H - 1, FLOOR)  # floor with plank lines
    for y in range(floor + 2, H, 3):
        cv.rect(0, y, W - 1, y, FLOOR_LINE)
    bx0, bx1, btop = 238, 383, 44  # the bench
    cv.rect(bx0, btop, bx1, floor, WOOD)
    cv.rect(bx0 - 3, btop - 3, bx1, btop - 1, WOOD_LIT)
    cv.rect(bx0 - 3, btop, bx1, btop, GOLD_DARK)
    for px in range(bx0 + 4, bx1 - 10, 22):
        cv.rect(px, btop + 6, px + 15, floor - 4, WOOD_DARK)
        cv.rect(px + 15, btop + 7, px + 15, floor - 4, WOOD_LIT)
        cv.rect(px + 7, btop + 11, px + 8, btop + 14, GOLD)  # little brass plaque
    cv.rect(bx0 - 3, floor - 1, bx1, floor, WOOD_DEEP)
    scales(cv, 350, btop - 3, 30)
    gavel_on_block(cv, 266, btop - 3)
    return cv


def judge() -> Canvas:
    """An original judge: grey curled wig, black robe, white collar bands, a raised gavel.

    The figure is drawn as left halves mirrored into full rows (so it stays symmetric), then the
    gavel and hand are laid over it.
    """
    W, H, fx, fy = 32, 44, 5, 3
    colors = {"K": "#07070d", "R": "#1d1d2b", "r": "#12121c", "L": "#34344d", "W": "#eceef6", "w": "#c9cbd8",
              "v": "#9a9db4", "H": "#eceef6", "S": "#e9c3a0", "s": "#b98a68", "E": "#10102a",
              "G": GOLD, "g": GOLD_DARK, "B": "#6b4326", "b": "#4a2c1a", "T": "#f6dc93"}
    left = [
        "......vvvvv", "....vvHHHHH", "...vHHwwHww", "..vHwwvHwwH", "..vwwvHwvwH", "..vHHwvwHHw",
        "..vvSSSSSSS", "..vwSSSSSSS", "..vwSESSSSS", "..vwSSSSSSS", "..vvSSSSSSs", "..vvSSSSSSS",
        "...KRSSSSSS", "..KRRRRRWWW",
        "..KRLRRRWWW", "..KRLRRRWWW", "..KRLRRRRRR", ".KRLRRRRRRR", ".KRLRRRRRRR",
    ] + [".KRLRRRRRRR"] * 13 + ["KRLRRRRRRRR"] * 6 + ["KKKKKKKKKKK", ".rrrrrrrrrr"]
    mirror = {"L": "r"}
    cv = Canvas(W, H)
    for y, half in enumerate(left[: H - fy]):
        row = half + "".join(mirror.get(ch, ch) for ch in reversed(half))
        for x, ch in enumerate(row):
            if ch in colors:
                cv.set(fx + x, fy + y, colors[ch])

    def put(x: int, y: int, spec: str) -> None:
        for i, ch in enumerate(spec):
            if ch in colors:
                cv.set(x + i, y, colors[ch])

    # raised gavel in the right hand: head on top, handle down to the fist
    put(23, 13, "KKKKKKK")
    put(23, 14, "KGBBBBGK"[:7])
    put(23, 15, "KGBTBGK")
    put(23, 16, "KGBBBGK")
    put(23, 17, "KKKKKKK")
    for y in range(18, 27):
        put(26, y, "bB")
    put(25, 27, "SSSS")
    put(25, 28, "sSSs")
    put(25, 29, "RRRR")
    return cv


def gavel_canvas() -> Canvas:
    cv = Canvas(16, 16)
    rows = [  # a gavel with gold bands, resting on its sound block
        "................",
        "......aaaaaa....",
        ".....aHHbbbba...",
        "....aGHHbbbbGa..",
        "....aGHHbbbbGa..",
        ".....aHbbbbda...",
        "......aaaada....",
        ".......abda.....",
        ".......abda.....",
        ".......abda.....",
        ".......abda.....",
        "...aaaaaaaaaaa..",
        "...aGggggggggGa.",
        "...aaaaaaaaaaa..",
        "................",
        "................",
    ]
    colors = {"a": "#0b0810", "H": "#a97648", "b": "#6b4326", "d": "#4a2c1a", "G": GOLD, "g": GOLD_DARK}
    for y, row in enumerate(rows):
        for x, ch in enumerate(row):
            if ch in colors:
                cv.set(x, y, colors[ch])
    return cv


def app_icon(size: int, scale: int) -> Canvas:
    """Square PWA icon: the gavel on the dark wall colour, inside the maskable safe zone."""
    cv = Canvas(size, size)
    cv.rect(0, 0, size - 1, size - 1, "#181226")
    off = (size - 16 * scale) // 2
    for (x, y), c in gavel_canvas().px.items():
        cv.rect(off + x * scale, off + y * scale, off + x * scale + scale - 1, off + y * scale + scale - 1, c)
    return cv


def star_tile() -> str:
    cv = Canvas(96, 96)
    rng = random.Random(3)
    for _ in range(22):
        x, y = rng.randrange(96), rng.randrange(96)
        cv.set(x, y, rng.choice([STAR_DIM, STAR_DIM, "#3d4a8a", STAR_BLUE]))
    return cv.svg()


if __name__ == "__main__":
    (OUT / "icons").mkdir(exist_ok=True)
    for name, canvas in (("judge-banner.png", banner()), ("judge.png", judge()),
                         ("icons/icon-192.png", app_icon(192, 7)), ("icons/icon-512.png", app_icon(512, 18))):
        png = canvas.png()
        (OUT / name).write_bytes(png)
        print(f"{name}: {len(png)} bytes")
    for name, svg in (("gavel.svg", gavel_canvas().svg()), ("stars.svg", star_tile())):
        (OUT / name).write_text(svg, encoding="utf-8", newline="\n")
        print(f"{name}: {len(svg) // 1024} KB")
