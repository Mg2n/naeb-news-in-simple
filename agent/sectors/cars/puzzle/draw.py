"""Draw this pack's Mishwar start marker, puzzle/start.png: a car in the accent colour on a white
disc. Run from agent/: uv run python sectors/cars/puzzle/draw.py
"""

from pathlib import Path

from PIL import Image, ImageDraw

K = 1024  # drawn large, saved at 512 for smooth edges
ACCENT = (232, 119, 46)  # brand.yaml colors.accent
INK = (30, 30, 30)
GLASS = (214, 236, 244)


def draw() -> Image.Image:
    img = Image.new("RGBA", (K, K), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.ellipse((8, 8, K - 8, K - 8), fill="white", outline=ACCENT, width=40)
    # Body, cabin and windows (side view, facing right).
    d.rounded_rectangle((170, 470, 860, 650), radius=70, fill=ACCENT)
    d.polygon([(300, 480), (380, 330), (640, 330), (740, 480)], fill=ACCENT)
    d.polygon([(335, 470), (400, 360), (500, 360), (500, 470)], fill=GLASS)
    d.polygon([(530, 470), (530, 360), (625, 360), (700, 470)], fill=GLASS)
    d.rectangle((800, 520, 860, 560), fill=(255, 214, 120))  # headlight
    for cx in (330, 700):  # wheels
        d.ellipse((cx - 95, 560, cx + 95, 750), fill=INK)
        d.ellipse((cx - 42, 613, cx + 42, 697), fill=(200, 200, 200))
    return img.resize((512, 512), Image.Resampling.LANCZOS)


if __name__ == "__main__":
    out = Path(__file__).with_name("start.png")
    draw().save(out, optimize=True)
    print(f"wrote {out}")
