"""Draw the cars sector's meme templates: our own flat illustrations, no outside images.

    cd agent && uv run python sectors/cars/memes/draw.py

Writes traffic.png, showroom.png, fuel_station.png, desert_drive.png and parking.png
(1200x800) next to this file. The top and bottom of each scene stay calm because the
meme captions go there. Run again after changing a scene; the PNGs are committed.
"""

from __future__ import annotations

import math
import random
from collections.abc import Callable
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter

W, H = 1200, 800
S = 2  # draw at 2x, then scale down for smooth edges
HERE = Path(__file__).parent

GREEN = (15, 92, 76)
SAND = (244, 235, 221)
CHARCOAL = (30, 30, 30)
ORANGE = (232, 119, 46)
ASPHALT = (74, 76, 80)
CAR_COLORS = [
    (232, 119, 46),
    (15, 92, 76),
    (236, 236, 232),
    (52, 95, 160),
    (196, 58, 52),
    (40, 40, 44),
    (168, 170, 172),
    (240, 196, 70),
    (120, 150, 130),
]

Point = tuple[float, float]
RGB = tuple[int, ...]


class Canvas:
    """Coordinates in the 1200x800 space; drawn at S times the size on an RGBA image."""

    def __init__(self, color: RGB = SAND) -> None:
        self.img = Image.new("RGBA", (W * S, H * S), (*color[:3], 255))
        self.d = ImageDraw.Draw(self.img)

    def _p(self, pts: list[Point]) -> list[tuple[float, float]]:
        return [(x * S, y * S) for x, y in pts]

    def rect(self, x0: float, y0: float, x1: float, y1: float, fill: RGB, r: float = 0) -> None:
        box = (x0 * S, y0 * S, x1 * S, y1 * S)
        if r:
            self.d.rounded_rectangle(box, radius=r * S, fill=fill)
        else:
            self.d.rectangle(box, fill=fill)

    def ellipse(self, cx: float, cy: float, rx: float, ry: float, fill: RGB) -> None:
        self.d.ellipse(((cx - rx) * S, (cy - ry) * S, (cx + rx) * S, (cy + ry) * S), fill=fill)

    def circle(self, cx: float, cy: float, r: float, fill: RGB) -> None:
        self.ellipse(cx, cy, r, r, fill)

    def poly(self, pts: list[Point], fill: RGB) -> None:
        self.d.polygon(self._p(pts), fill=fill)

    def line(self, pts: list[Point], fill: RGB, width: float) -> None:
        self.d.line(self._p(pts), fill=fill, width=int(width * S), joint="curve")

    def overlay(self, draw: Callable[[Canvas], None], blur: float = 0) -> None:
        """Draw semi-transparent shapes on a separate layer and blend it in."""
        layer = Canvas.__new__(Canvas)
        layer.img = Image.new("RGBA", self.img.size, (0, 0, 0, 0))
        layer.d = ImageDraw.Draw(layer.img)
        draw(layer)
        if blur:
            layer.img = layer.img.filter(ImageFilter.GaussianBlur(blur * S))
        self.img.alpha_composite(layer.img)

    def gradient(self, y0: float, y1: float, top: RGB, bottom: RGB) -> None:
        for y in range(int(y0 * S), int(y1 * S)):
            t = (y - y0 * S) / max(1, (y1 - y0) * S)
            c = tuple(round(a + (b - a) * t) for a, b in zip(top, bottom, strict=False))
            self.d.line([(0, y), (W * S, y)], fill=c)

    def save(self, name: str) -> Path:
        out = self.img.resize((W, H), Image.Resampling.LANCZOS).convert("RGB")
        path = HERE / f"{name}.png"
        out.quantize(colors=128, dither=Image.Dither.NONE).save(path, optimize=True)
        return path


def shade(c: RGB, f: float) -> RGB:
    """Darker (f < 1) or lighter (f > 1) version of a colour."""
    if f <= 1:
        return tuple(round(v * f) for v in c[:3])
    return tuple(round(v + (255 - v) * (f - 1)) for v in c[:3])


# ---------- vehicles ----------


def car_side(
    cv: Canvas,
    x: float,
    ground: float,
    length: float,
    color: RGB,
    suv: bool = False,
    facing: int = 1,
    brake: bool = False,
) -> None:
    """A flat side-view car; x is its left end, ground the road line."""
    L = length
    r = L * (0.12 if suv else 0.105)

    def X(u: float) -> float:  # position along the car, 0 = rear, 1 = front
        return x + (u if facing == 1 else 1 - u) * L

    bottom = ground - r * 0.55
    top = bottom - L * (0.2 if suv else 0.17)
    roof = top - L * (0.2 if suv else 0.16)
    cv.rect(x, top, x + L, bottom, color, r=L * 0.06)
    cabin = [
        (X(0.12 if suv else 0.2), top + 2),
        (X(0.17 if suv else 0.3), roof),
        (X(0.66 if suv else 0.62), roof),
        (X(0.8), top + 2),
    ]
    cv.poly(cabin, color)
    glass = (178, 214, 228)
    inset = L * 0.022
    w1 = [
        (X(0.2 if suv else 0.27), top),
        (X(0.22 if suv else 0.33), roof + inset),
        (X(0.42), roof + inset),
        (X(0.42), top),
    ]
    w2 = [
        (X(0.46), top),
        (X(0.46), roof + inset),
        (X(0.64 if suv else 0.6), roof + inset),
        (X(0.76), top),
    ]
    cv.poly(w1, glass)
    cv.poly(w2, glass)
    cv.line(
        [(X(0.05), top + (bottom - top) * 0.45), (X(0.95), top + (bottom - top) * 0.45)],
        shade(color, 0.82),
        3,
    )
    if suv:
        cv.rect(min(X(0.2), X(0.7)), roof - 7, max(X(0.2), X(0.7)), roof - 3, CHARCOAL, r=2)
    # Lights: headlight at the front, tail light at the back.
    hx, tx = X(0.975), X(0.025)
    cv.rect(hx - 9, top + 8, hx + 9, top + 20, (255, 236, 150), r=4)
    tail = (235, 50, 40) if brake else (170, 40, 36)
    cv.rect(tx - 9, top + 8, tx + 9, top + 22, tail, r=4)
    if brake:
        cv.overlay(lambda o: o.circle(tx, top + 15, 26, (255, 60, 40, 120)), blur=8)
    for u in (0.2, 0.8):
        cv.circle(X(u), ground - r, r, CHARCOAL)
        cv.circle(X(u), ground - r, r * 0.5, (150, 152, 156))


def car_top(cv: Canvas, cx: float, cy: float, length: float, color: RGB, angle: float = 0) -> None:
    """A flat top-down car centred at (cx, cy), pointing up, rotated by angle degrees."""
    L, Wd = length, length * 0.48
    layer = Image.new("RGBA", (int(L * 1.6 * S), int(L * 1.6 * S)), (0, 0, 0, 0))
    sub = Canvas.__new__(Canvas)
    sub.img, sub.d = layer, ImageDraw.Draw(layer)
    c = L * 0.8
    sub.rect(c - Wd / 2, c - L / 2, c + Wd / 2, c + L / 2, color, r=Wd * 0.3)
    sub.poly(
        [
            (c - Wd * 0.38, c - L * 0.2),
            (c + Wd * 0.38, c - L * 0.2),
            (c + Wd * 0.3, c - L * 0.05),
            (c - Wd * 0.3, c - L * 0.05),
        ],
        (60, 70, 80),
    )
    sub.rect(c - Wd * 0.3, c - L * 0.04, c + Wd * 0.3, c + L * 0.2, shade(color, 1.12), r=6)
    sub.poly(
        [
            (c - Wd * 0.3, c + L * 0.21),
            (c + Wd * 0.3, c + L * 0.21),
            (c + Wd * 0.36, c + L * 0.32),
            (c - Wd * 0.36, c + L * 0.32),
        ],
        (60, 70, 80),
    )
    for sx in (-1, 1):
        sub.rect(
            c + sx * Wd * 0.33 - 6,
            c - L * 0.49,
            c + sx * Wd * 0.33 + 6,
            c - L * 0.45,
            (255, 236, 150),
            r=3,
        )
        sub.rect(
            c + sx * Wd * 0.33 - 6,
            c + L * 0.45,
            c + sx * Wd * 0.33 + 6,
            c + L * 0.49,
            (190, 40, 36),
            r=3,
        )
    rotated = layer.rotate(angle, resample=Image.Resampling.BICUBIC)
    cv.img.paste(rotated, (int((cx - c) * S), int((cy - c) * S)), rotated)


# ---------- scenery ----------


def sun(cv: Canvas, x: float, y: float, r: float) -> None:
    for k, alpha in ((1.6, 40), (1.3, 60)):  # flat halo rings
        cv.overlay(lambda o, k=k, alpha=alpha: o.circle(x, y, r * k, (255, 226, 150, alpha)))
    cv.circle(x, y, r, (255, 214, 110))


def dune(cv: Canvas, base: float, amp: float, wave: float, phase: float, color: RGB) -> None:
    pts = [(x, base - amp * math.sin(x / wave + phase)) for x in range(-10, W + 20, 10)]
    cv.poly([*pts, (W + 20, H + 10), (-10, H + 10)], color)


def palm(cv: Canvas, x: float, ground: float, h: float) -> None:
    for i in range(10):
        t = i / 10
        cv.line(
            [(x + 10 * t * t, ground - h * t), (x + 10 * (t + 0.1) ** 2, ground - h * (t + 0.1))],
            (120, 86, 52),
            12 - 4 * t,
        )
    tx, ty = x + 10, ground - h
    for ang in (-160, -130, -100, -70, -40, -15, 200):
        a = math.radians(ang)
        ex, ey = tx + math.cos(a) * h * 0.42, ty + math.sin(a) * h * 0.25 + h * 0.08
        mx, my = (tx + ex) / 2, min(ty, ey) - h * 0.06
        cv.line([(tx, ty), (mx, my), (ex, ey)], (46, 120, 70), 10)


def skyline(cv: Canvas, ground: float) -> None:
    rnd = random.Random(7)
    x = -20.0
    while x < W:
        w = rnd.randint(50, 110)
        h = rnd.randint(70, 230)
        col = rnd.choice([(150, 170, 186), (132, 154, 172), (166, 182, 194)])
        cv.rect(x, ground - h, x + w, ground, col)
        for wy in range(int(ground - h + 14), int(ground - 14), 22):
            for wx in range(int(x + 10), int(x + w - 12), 18):
                if rnd.random() < 0.55:
                    cv.rect(wx, wy, wx + 8, wy + 10, shade(col, 1.25))
        x += w + rnd.randint(4, 24)
    # One tall tower with a spire.
    cv.poly(
        [(700, ground), (722, ground - 330), (738, ground - 330), (760, ground)], (120, 142, 160)
    )
    cv.line([(730, ground - 330), (730, ground - 380)], (120, 142, 160), 4)


# ---------- scenes ----------


def traffic() -> Canvas:
    cv = Canvas()
    cv.gradient(0, 480, (170, 212, 226), (246, 228, 200))
    sun(cv, 1010, 150, 60)
    skyline(cv, 480)
    cv.rect(0, 470, W, H, ASPHALT)
    cv.rect(0, 470, W, 482, (200, 196, 186))
    for x in range(0, W, 110):
        cv.rect(x, 628, x + 60, 636, SAND)
    rnd = random.Random(3)
    x = -60.0
    while x < W:  # back lane, smaller and closer together
        L = rnd.randint(165, 190)
        car_side(cv, x, 610, L, rnd.choice(CAR_COLORS), suv=rnd.random() < 0.3, brake=True)
        x += L + 14
    x = -110.0
    while x < W:
        L = rnd.randint(225, 255)
        car_side(cv, x, 780, L, rnd.choice(CAR_COLORS), suv=rnd.random() < 0.3, brake=True)
        x += L + 16
    return cv


def showroom() -> Canvas:
    cv = Canvas((236, 230, 218))
    cv.rect(0, 0, W, 470, (238, 232, 220))
    for col in range(5):  # big windows
        x0 = 70 + col * 216
        cv.rect(x0, 70, x0 + 196, 420, (186, 216, 226))
        cv.rect(x0, 70, x0 + 196, 80, (214, 206, 192))
        cv.poly([(x0 + 30, 420), (x0 + 110, 70), (x0 + 150, 70), (x0 + 70, 420)], (206, 228, 236))
    cv.rect(0, 0, W, 60, (214, 206, 192))
    cv.rect(0, 470, W, H, (214, 210, 204))
    for i in range(-8, 9):  # floor tiles in perspective
        cv.line([(600 + i * 40, 470), (600 + i * 170, H)], (200, 196, 190), 2)
    for y in (520, 590, 680):
        cv.line([(0, y), (W, y)], (200, 196, 190), 2)
    for lx in (260, 600, 940):  # spotlights
        cv.rect(lx - 26, 60, lx + 26, 86, CHARCOAL, r=8)
        cv.overlay(
            lambda o, lx=lx: o.poly(
                [(lx - 22, 86), (lx + 22, 86), (lx + 170, 680), (lx - 170, 680)],
                (255, 246, 210, 60),
            ),
            blur=10,
        )
    cv.ellipse(600, 700, 360, 62, (180, 176, 170))
    cv.ellipse(600, 690, 350, 56, (250, 248, 244))
    car_side(cv, 330, 690, 540, (196, 58, 52))
    cv.overlay(lambda o: o.ellipse(600, 692, 280, 14, (0, 0, 0, 70)), blur=6)
    sparkle = [(470, 470), (760, 450), (900, 540)]
    for sx, sy in sparkle:
        cv.poly(
            [
                (sx, sy - 22),
                (sx + 6, sy - 6),
                (sx + 22, sy),
                (sx + 6, sy + 6),
                (sx, sy + 22),
                (sx - 6, sy + 6),
                (sx - 22, sy),
                (sx - 6, sy - 6),
            ],
            (255, 255, 255),
        )
    cv.rect(1040, 470, 1050, 700, (120, 120, 120))  # price stand, no numbers on it
    cv.rect(990, 400, 1100, 480, ORANGE, r=10)
    for i in range(3):
        cv.rect(1006, 414 + i * 20, 1084 - i * 18, 424 + i * 20, SAND, r=4)
    for px in (70, 1150):  # plants
        cv.rect(px - 34, 640, px + 34, 720, GREEN, r=6)
        for a in (-60, -30, 0, 30, 60):
            r = math.radians(a - 90)
            cv.line(
                [(px, 640), (px + math.cos(r) * 80, 640 + math.sin(r) * 100)], (60, 140, 80), 14
            )
    return cv


def fuel_station() -> Canvas:
    cv = Canvas()
    cv.gradient(0, 520, (164, 208, 224), (248, 230, 196))
    sun(cv, 170, 140, 56)
    dune(cv, 520, 18, 120, 0.5, (230, 200, 150))
    cv.rect(0, 540, W, H, (222, 190, 140))
    cv.poly([(250, 800), (330, 540), (870, 540), (950, 800)], ASPHALT)
    # Canopy and pillars.
    cv.rect(210, 180, 990, 250, GREEN, r=8)
    cv.rect(210, 236, 990, 252, ORANGE)
    cv.rect(230, 252, 970, 262, shade(GREEN, 0.7))
    for px in (330, 870):
        cv.rect(px - 16, 262, px + 16, 640, (226, 226, 222))
    # Two pumps.
    for px in (460, 740):
        cv.rect(px - 50, 420, px + 50, 640, (246, 246, 242), r=10)
        cv.rect(px - 50, 420, px + 50, 450, GREEN, r=10)
        cv.rect(px - 34, 470, px + 34, 520, CHARCOAL, r=6)
        cv.rect(px - 26, 478, px + 26, 492, (120, 220, 170), r=3)
        cv.rect(px - 50, 620, px + 50, 640, shade(GREEN, 0.7))
        cv.rect(px + 50, 520, px + 66, 570, CHARCOAL, r=4)
        cv.line([(px + 58, 570), (px + 90, 640), (px + 140, 600)], CHARCOAL, 7)
    car_side(cv, 560, 760, 360, (52, 95, 160), suv=True, facing=-1)
    # Price pylon without numbers: an orange panel and a fuel-drop sign.
    cv.rect(1080, 230, 1096, 560, (200, 200, 196))
    cv.rect(1020, 150, 1156, 330, GREEN, r=12)
    cv.circle(1088, 222, 34, ORANGE)
    cv.poly([(1088, 168), (1110, 222), (1066, 222)], ORANGE)
    for i in range(2):
        cv.rect(1040, 266 + i * 30, 1136, 286 + i * 30, SAND, r=5)
    palm(cv, 90, 560, 260)
    return cv


def desert_drive() -> Canvas:
    cv = Canvas()
    cv.gradient(0, 600, (150, 196, 220), (252, 222, 170))
    sun(cv, 900, 230, 80)
    dune(cv, 450, 40, 160, 1.0, (236, 196, 136))
    # A camel on the far dune.
    cx, cy = 300, 420
    camel = (150, 104, 60)
    cv.ellipse(cx, cy, 46, 22, camel)
    cv.ellipse(cx - 6, cy - 22, 20, 18, camel)
    cv.line([(cx + 38, cy - 6), (cx + 64, cy - 40), (cx + 78, cy - 44)], camel, 12)
    for lx in (-30, -14, 22, 36):
        cv.line([(cx + lx, cy + 10), (cx + lx, cy + 52)], camel, 7)
    dune(cv, 560, 50, 210, 2.2, (226, 180, 116))
    dune(cv, 690, 60, 260, 0.2, (212, 160, 96))
    # SUV climbing the near dune, tilted, with dust behind it.
    layer = Canvas.__new__(Canvas)
    layer.img = Image.new("RGBA", (W * S, H * S), (0, 0, 0, 0))
    layer.d = ImageDraw.Draw(layer.img)
    car_side(layer, 470, 690, 330, (236, 236, 232), suv=True)
    tilted = layer.img.rotate(9, center=(635 * S, 680 * S), resample=Image.Resampling.BICUBIC)

    def dust(o: Canvas) -> None:
        for i, (dx, dy, r) in enumerate(
            [(430, 650, 50), (370, 620, 64), (300, 600, 70), (230, 590, 60), (400, 680, 40)]
        ):
            o.circle(dx, dy, r, (240, 214, 170, 200 - i * 25))

    cv.overlay(dust, blur=4)
    cv.img.alpha_composite(tilted)
    palm(cv, 1100, 660, 200)
    return cv


def parking() -> Canvas:
    cv = Canvas(ASPHALT)
    cv.rect(0, 0, W, 120, (180, 176, 168))  # pavement and planters at the edges
    cv.rect(0, 680, W, H, (180, 176, 168))
    for x in range(40, W, 260):
        cv.rect(x, 30, x + 120, 90, (80, 140, 90), r=20)
        cv.rect(x + 20, 710, x + 140, 770, (80, 140, 90), r=20)
    stall = 120
    rows = [(140, 330), (470, 660)]
    for y0, y1 in rows:
        for i in range(11):
            x = 0 + i * stall
            cv.rect(x - 3, y0, x + 3, y1, (240, 240, 236))
        cv.rect(0, y0 if y0 > 200 else y1 - 3, W, (y0 if y0 > 200 else y1 - 3) + 6, (240, 240, 236))
    for x in (250, 650, 1050):  # lane arrows
        cv.rect(x - 70, 396, x + 30, 404, (240, 240, 236))
        cv.poly([(x + 30, 384), (x + 70, 400), (x + 30, 416)], (240, 240, 236))
    rnd = random.Random(11)
    empty = {(0, 4), (1, 7), (0, 9)}
    for r, (y0, y1) in enumerate(rows):
        for i in range(10):
            if (r, i) in empty or (r == 1 and i in (2, 3)):
                continue
            car_top(
                cv,
                i * stall + stall / 2,
                (y0 + y1) / 2,
                160,
                rnd.choice(CAR_COLORS),
                angle=rnd.uniform(-3, 3) + (180 if r == 0 else 0),
            )
    # The one car parked across two stalls.
    car_top(cv, 3 * stall, 565, 170, ORANGE, angle=-62)
    return cv


SCENES: dict[str, Callable[[], Canvas]] = {
    "traffic": traffic,
    "showroom": showroom,
    "fuel_station": fuel_station,
    "desert_drive": desert_drive,
    "parking": parking,
}


if __name__ == "__main__":
    for name, scene in SCENES.items():
        path = scene().save(name)
        print(f"  {path.stat().st_size // 1024:>4} KB  {path}")
