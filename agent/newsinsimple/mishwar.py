"""The weekly route puzzle as images: an unsolved 6x6 grid and its solution.

The reader draws one continuous route from the start square to the finish flag, moving between
side-by-side squares, passing the numbered checkpoints in order and filling every square once.

The grid is seeded by "<sector>:<slug>", so a rebuild never changes a week's puzzle. We build a
full solution route first (a random Hamiltonian path), then put the start at its first square,
the flag at its last and the checkpoints along it, so every grid is solvable. This is a line-by-
line port of site/src/lib/mishwar.ts (same seed, same grid), kept in step by a test.

The puzzle's name comes from brand.yaml (puzzle.name_ar / name_en). A sector pack may draw its
own start marker as <pack>/puzzle/start.png (square, transparent); otherwise a plain one is drawn.
"""

from __future__ import annotations

import math
import re
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from PIL import Image, ImageDraw

from newsinsimple.brand import Brand
from newsinsimple.cards import Color, draw_line, font, mix, save_png, shape

SIZE = 6
CHECKPOINTS = 6
M32 = 0xFFFFFFFF
IMAGE_W = 1200
IMAGE_H = 1330
GRID = 1080  # grid side in pixels
GRID_TOP = 190
MAX_BYTES = 200 * 1024
SOLUTION_WORD = {"ar": "الحل", "en": "solution"}
LRM = "\u200e"  # keeps "#1" in order inside Arabic text

Cell = int  # row * SIZE + col, from the top-left


@dataclass(frozen=True)
class Puzzle:
    size: int
    start: Cell
    end: Cell
    checkpoints: list[Cell]  # checkpoint 1, 2, ... in route order
    solution: list[Cell]


# ---------- seeded randomness (same numbers as the TypeScript version) ----------


def _imul(a: int, b: int) -> int:
    return (a * b) & M32


def hash_seed(text: str) -> int:
    """FNV-1a over UTF-16 code units, as JavaScript's charCodeAt sees them."""
    h = 0x811C9DC5
    data = text.encode("utf-16-le")
    for i in range(0, len(data), 2):
        h ^= data[i] | (data[i + 1] << 8)
        h = _imul(h, 0x01000193)
    return h


def rng(seed: int) -> Callable[[], float]:
    """mulberry32, returning [0, 1)."""
    state = seed & M32

    def nxt() -> float:
        nonlocal state
        state = (state + 0x6D2B79F5) & M32
        t = state
        t = _imul(t ^ (t >> 15), t | 1)
        t ^= (t + _imul(t ^ (t >> 7), t | 61)) & M32
        return ((t ^ (t >> 14)) & M32) / 4294967296

    return nxt


def js_round(x: float) -> int:
    """JavaScript's Math.round: halves go up."""
    return math.floor(x + 0.5)


# ---------- generation ----------


def neighbours(cell: Cell, size: int = SIZE) -> list[Cell]:
    r, c = divmod(cell, size)
    out = []
    if r > 0:
        out.append(cell - size)
    if r < size - 1:
        out.append(cell + size)
    if c > 0:
        out.append(cell - 1)
    if c < size - 1:
        out.append(cell + 1)
    return out


def _walk_from(start: Cell, random: Callable[[], float], size: int) -> list[Cell] | None:
    """Depth-first search that tries the neighbour with the fewest free onward squares first
    (Warnsdorff's rule, ties broken at random), with backtracking and a step budget."""
    total = size * size
    seen = [False] * total
    seen[start] = True
    path = [start]
    budget = 20000

    def free(cell: Cell) -> int:
        return sum(1 for n in neighbours(cell, size) if not seen[n])

    def walk() -> bool:
        nonlocal budget
        if len(path) == total:
            return True
        budget -= 1
        if budget < 0:
            return False
        options = [(n, free(n) + random() * 0.9) for n in neighbours(path[-1], size) if not seen[n]]
        for n, _score in sorted(options, key=lambda o: o[1]):
            seen[n] = True
            path.append(n)
            if walk():
                return True
            path.pop()
            seen[n] = False
        return False

    return path if walk() else None


def _hamiltonian_path(random: Callable[[], float], size: int) -> list[Cell]:
    for _ in range(50):
        path = _walk_from(math.floor(random() * size * size), random, size)
        if path:
            return path
    raise RuntimeError("could not build a route")


def _checkpoint_indices(random: Callable[[], float], length: int, count: int) -> list[int]:
    step = (length - 1) / (count + 1)
    out: list[int] = []
    for i in range(1, count + 1):
        jitter = js_round((random() - 0.5) * (step - 1))
        lo = (out[-1] if out else 0) + 1
        hi = length - 2 - (count - i)
        out.append(min(hi, max(lo, js_round(i * step) + jitter)))
    return out


def generate(sector: str, slug: str, size: int = SIZE) -> Puzzle:
    random = rng(hash_seed(f"{sector}:{slug}"))
    solution = _hamiltonian_path(random, size)
    cps = [solution[i] for i in _checkpoint_indices(random, len(solution), CHECKPOINTS)]
    return Puzzle(size, solution[0], solution[-1], cps, solution)


def is_solution(p: Puzzle, path: list[Cell]) -> bool:
    """Starts at the start, side-by-side steps, every square once, checkpoints in order, ends at
    the flag."""
    total = p.size * p.size
    if len(path) != total or len(set(path)) != total or path[0] != p.start or path[-1] != p.end:
        return False
    if any(b not in neighbours(a, p.size) for a, b in zip(path, path[1:], strict=False)):
        return False
    order = [path.index(c) for c in p.checkpoints]
    return order == sorted(order)


# ---------- drawing ----------


def _cell_box(cell: Cell, size: int) -> tuple[float, float, float, float]:
    side = GRID / size
    r, c = divmod(cell, size)
    x0 = (IMAGE_W - GRID) / 2 + c * side
    y0 = GRID_TOP + r * side
    return x0, y0, x0 + side, y0 + side


def _centre(cell: Cell, size: int) -> tuple[float, float]:
    x0, y0, x1, y1 = _cell_box(cell, size)
    return (x0 + x1) / 2, (y0 + y1) / 2


def _start_marker(pack_dir: Path, side: int, brand: Brand) -> Image.Image:
    own = pack_dir / "puzzle" / "start.png"
    if own.exists():
        return Image.open(own).convert("RGBA").resize((side, side), Image.Resampling.LANCZOS)
    k = side * 4  # plain marker: an accent disc with a white arrow, drawn at 4x
    img = Image.new("RGBA", (k, k), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.ellipse((0, 0, k - 1, k - 1), fill=(*brand.rgb("accent"), 255))
    d.polygon([(k * 0.38, k * 0.26), (k * 0.38, k * 0.74), (k * 0.76, k * 0.5)], fill="white")
    return img.resize((side, side), Image.Resampling.LANCZOS)


def _flag(side: int, color: Color) -> Image.Image:
    k = side * 4
    img = Image.new("RGBA", (k, k), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle((k * 0.2, k * 0.08, k * 0.28, k * 0.94), radius=k * 0.04, fill=color)
    sq = k * 0.11  # chequered flag, 5 x 3 squares
    for row in range(3):
        for col in range(5):
            x, y = k * 0.28 + col * sq, k * 0.1 + row * sq
            fill = color if (row + col) % 2 == 0 else (255, 255, 255)
            d.rectangle((x, y, x + sq, y + sq), fill=fill)
    d.rectangle(
        (k * 0.28, k * 0.1, k * 0.28 + 5 * sq, k * 0.1 + 3 * sq), outline=color, width=k // 60
    )
    return img.resize((side, side), Image.Resampling.LANCZOS)


def _road(img: Image.Image, route: list[Cell], size: int) -> None:
    """The solution drawn as a road: dark asphalt with a dashed white centre line."""
    side = GRID / size
    pts = [_centre(c, size) for c in route]
    d = ImageDraw.Draw(img)
    width = int(side * 0.42)
    d.line(pts, fill=(59, 58, 56), width=width, joint="curve")
    r = width / 2
    for x, y in (pts[0], pts[-1]):
        d.ellipse((x - r, y - r, x + r, y + r), fill=(59, 58, 56))
    # One dash pattern along the whole route, so corners don't break it into stubs.
    dash, gap, lane = side * 0.16, side * 0.14, max(4, int(side * 0.05))
    period = dash + gap
    travelled = 0.0
    for (x0, y0), (x1, y1) in zip(pts, pts[1:], strict=False):
        length = math.hypot(x1 - x0, y1 - y0)
        pos = -((travelled - gap / 2) % period)  # where the current dash started, this segment
        while pos < length:
            a, b = max(pos, 0.0) / length, min(length, pos + dash) / length
            if b > a:
                d.line(
                    [
                        (x0 + (x1 - x0) * a, y0 + (y1 - y0) * a),
                        (x0 + (x1 - x0) * b, y0 + (y1 - y0) * b),
                    ],
                    fill="white",
                    width=lane,
                )
            pos += period
        travelled += length


def render(p: Puzzle, title: str, lang: str, brand: Brand, pack_dir: Path, solved: bool = False):
    """The grid with its start, flag and numbered checkpoints; with the route when solved."""
    primary, sand, ink, accent = (brand.rgb(c) for c in ("primary", "background", "text", "accent"))
    img = Image.new("RGB", (IMAGE_W, IMAGE_H), sand)
    d = ImageDraw.Draw(img)
    # Arabic: shape with left-to-right marks around "#1", then drop them (they have no glyph).
    visual = shape(re.sub(r"#\d+", lambda m: LRM + m.group(0) + LRM, title), lang).replace(LRM, "")
    draw_line(d, visual, font("bold", 76), 70, "en", (60, IMAGE_W - 60), primary, align="center")

    pad = 14
    x0, y0 = (IMAGE_W - GRID) / 2 - pad, GRID_TOP - pad
    d.rounded_rectangle(
        (x0, y0, x0 + GRID + 2 * pad, y0 + GRID + 2 * pad), 28, fill=mix(sand, ink, 0.18)
    )
    on = set(p.solution) if solved else set()
    for cell in range(p.size * p.size):
        bx0, by0, bx1, by1 = _cell_box(cell, p.size)
        fill = mix(sand, primary, 0.2) if cell in on else mix(sand, (255, 255, 255), 0.45)
        d.rounded_rectangle((bx0 + 5, by0 + 5, bx1 - 5, by1 - 5), 18, fill=fill)
    if solved:
        _road(img, p.solution, p.size)

    side = GRID / p.size
    marker = int(side * 0.72)
    for cell, mark in (
        (p.start, _start_marker(pack_dir, marker, brand)),
        (p.end, _flag(marker, primary)),
    ):
        cx, cy = _centre(cell, p.size)
        img.paste(mark, (int(cx - marker / 2), int(cy - marker / 2)), mark)
    num = font("bold", int(side * 0.36))
    r = side * 0.3
    for i, cell in enumerate(p.checkpoints, 1):
        cx, cy = _centre(cell, p.size)
        d.ellipse((cx - r, cy - r, cx + r, cy + r), fill="white", outline=accent, width=10)
        d.text((cx, cy), str(i), font=num, fill=ink, anchor="mm")
    return img


def save_images(
    p: Puzzle, name: str, number: int, lang: str, brand: Brand, pack_dir: Path, out_dir: Path
) -> tuple[Path, Path]:
    """mishwar.png (to play) and mishwar_solution.png (for next week) in out_dir."""
    title = f"{name} #{number}"
    play = save_png(render(p, title, lang, brand, pack_dir), out_dir / "mishwar.png", MAX_BYTES)
    solved_title = f"{title}: {SOLUTION_WORD[lang]}"
    solved = render(p, solved_title, lang, brand, pack_dir, solved=True)
    return play, save_png(solved, out_dir / "mishwar_solution.png", MAX_BYTES)
