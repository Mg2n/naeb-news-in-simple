"""Images for an issue: one photo card per story and language, the meme, and the logo.

    python -m newsinsimple.cards [--slug YYYY-MM-DD] [--sector ID]

Everything is drawn here with Pillow from the sector's brand.yaml and its own meme templates
(agent/sectors/<id>/memes/<template>.png): nothing is copied from news articles.
Arabic text goes through arabic-reshaper and python-bidi and is right-aligned.

Output in data/<sector>/output/<slug>/: cards/<n>_<lang>.png (1200x630, under 150 KB),
meme_<lang>.png and logo_<lang>.png.
"""

from __future__ import annotations

import argparse
import io
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import arabic_reshaper
from bidi import get_display
from PIL import Image, ImageDraw, ImageFont

from newsinsimple.brand import Brand, BrandError, font_path, load_brand

CARD_SIZE = (1200, 630)
CARD_MAX_BYTES = 150 * 1024
MEME_MAX_BYTES = 300 * 1024
LOGO_SIZE = (480, 112)  # shown at 240x56 in the email
LANGS = ("ar", "en")
SOURCE_LABEL = {"ar": "المصدر", "en": "Source"}
Color = tuple[int, int, int]


class CardError(RuntimeError):
    """An image could not be made (missing meme template, too big, ...)."""


# ---------- text ----------


def shape(text: str, lang: str) -> str:
    """Text ready for Pillow's basic layout: Arabic is joined and put in visual order."""
    if lang != "ar":
        return text
    return get_display(arabic_reshaper.reshape(text), base_dir="R")


def font(weight: str, size: int) -> ImageFont.FreeTypeFont:
    return ImageFont.truetype(str(font_path(weight)), size, layout_engine=ImageFont.Layout.BASIC)


def text_width(text: str, fnt: ImageFont.FreeTypeFont, lang: str) -> float:
    return fnt.getlength(shape(text, lang))


def wrap(text: str, fnt: ImageFont.FreeTypeFont, max_width: int, lang: str) -> list[str]:
    """Greedy word wrap in logical order (each line is shaped on its own when drawn)."""
    lines: list[str] = []
    current = ""
    for word in text.split():
        trial = f"{current} {word}".strip()
        if current and text_width(trial, fnt, lang) > max_width:
            lines.append(current)
            current = word
        else:
            current = trial
    if current:
        lines.append(current)
    return lines


def balanced_wrap(text: str, fnt: ImageFont.FreeTypeFont, max_width: int, lang: str) -> list[str]:
    """As many lines as a greedy wrap, but as even as possible (no lone last word)."""
    lines = wrap(text, fnt, max_width, lang)
    if len(lines) < 2:
        return lines
    lo, hi = 1, max_width
    while lo < hi:  # the narrowest width that still needs no extra line
        mid = (lo + hi) // 2
        if len(wrap(text, fnt, mid, lang)) <= len(lines):
            hi = mid
        else:
            lo = mid + 1
    return wrap(text, fnt, lo, lang)


@dataclass(frozen=True)
class Fitted:
    lines: list[str]
    font: ImageFont.FreeTypeFont
    line_height: int


def fit(
    text: str,
    weight: str,
    sizes: range,
    max_width: int,
    max_lines: int,
    lang: str,
    leading: float = 1.3,
) -> Fitted:
    """The largest size whose wrapped text fits in max_lines; the smallest size otherwise."""
    fitted: Fitted | None = None
    for size in sizes:
        fnt = font(weight, size)
        lines = balanced_wrap(text, fnt, max_width, lang)
        fitted = Fitted(lines, fnt, int(size * leading))
        if len(lines) <= max_lines and all(text_width(x, fnt, lang) <= max_width for x in lines):
            return fitted
    assert fitted is not None
    return fitted


def draw_line(
    draw: ImageDraw.ImageDraw,
    text: str,
    fnt: ImageFont.FreeTypeFont,
    y: float,
    lang: str,
    box: tuple[int, int],
    fill: Color,
    align: str = "start",
    **kw: Any,
) -> None:
    """Draw one line between x = box[0] and box[1]. 'start' is right in Arabic, left in English."""
    shaped = shape(text, lang)
    width = fnt.getlength(shaped)
    left, right = box
    if align == "center":
        x = left + (right - left - width) / 2
    elif (align == "start") == (lang == "ar"):
        x = right - width
    else:
        x = left
    draw.text((x, y), shaped, font=fnt, fill=fill, **kw)


# ---------- colours and patterns ----------


def mix(a: Color, b: Color, t: float) -> Color:
    return tuple(round(x + (y - x) * t) for x, y in zip(a, b, strict=True))  # type: ignore[return-value]


def draw_pattern(img: Image.Image, brand: Brand) -> None:
    """A quiet background pattern in a colour just off the primary."""
    if brand.pattern == "none":
        return
    w, h = img.size
    faint = mix(brand.rgb("primary"), brand.rgb("background"), 0.065)
    if brand.pattern == "dots":
        draw = ImageDraw.Draw(img)
        for y in range(20, h, 40):
            for x in range(20 + (y // 40 % 2) * 20, w, 40):
                draw.ellipse((x - 3, y - 3, x + 3, y + 3), fill=faint)
        return
    # road_lines: slanted dashed lane markings across the card.
    side = int((w**2 + h**2) ** 0.5) + 40
    layer = Image.new("L", (side, side), 0)
    d = ImageDraw.Draw(layer)
    for i, y in enumerate(range(0, side, 120)):
        shift = (i % 2) * 50
        for x in range(-shift, side, 100):
            d.rounded_rectangle((x, y, x + 56, y + 9), radius=4, fill=255)
    layer = layer.rotate(-16, resample=Image.Resampling.BICUBIC)
    left, top = (side - w) // 2, (side - h) // 2
    mask = layer.crop((left, top, left + w, top + h))
    img.paste(Image.new("RGB", (w, h), faint), (0, 0), mask)


# ---------- cards ----------


def render_card(headline: str, source: str, number: int, name: str, lang: str, brand: Brand):
    """One 1200x630 story card."""
    w, h = CARD_SIZE
    margin = 72
    primary, sand, accent = brand.rgb("primary"), brand.rgb("background"), brand.rgb("accent")
    img = Image.new("RGB", CARD_SIZE, primary)
    draw_pattern(img, brand)
    draw = ImageDraw.Draw(img)
    rtl = lang == "ar"

    # Story number in an accent circle on the start side; the newsletter name on the other.
    d = 104
    cx = w - margin - d if rtl else margin
    cy = 56
    draw.ellipse((cx, cy, cx + d, cy + d), fill=accent)
    num_font = font("bold", 60)
    draw_line(draw, str(number), num_font, cy + 6, "en", (cx, cx + d), (255, 255, 255), "center")
    name_font = font("semibold", 30)
    name_box = (margin, w - margin - d - 40) if rtl else (margin + d + 40, w - margin)
    draw_line(draw, name, name_font, cy + 30, lang, name_box, sand, align="end")

    # Headline: large, bold, up to 3 lines, centred in the middle band.
    box = (margin, w - margin)
    head = fit(headline, "bold", range(84, 47, -4), box[1] - box[0], 3, lang, leading=1.32)
    top, bottom = 190, 520
    block = head.line_height * len(head.lines)
    y = top + max(0, (bottom - top - block) / 2) - head.font.size * 0.18
    for line in head.lines:
        draw_line(draw, line, head.font, y, lang, box, sand)
        y += head.line_height

    # Source, small, above a lane-marking strip at the bottom edge.
    src_font = font("regular", 28)
    src = f"{SOURCE_LABEL[lang]}: {source}"
    draw_line(draw, src, src_font, 540, lang, box, mix(sand, primary, 0.25))
    strip = 14
    draw.rectangle((0, h - strip, w, h), fill=brand.rgb("text"))
    for x in range(20, w, 90):
        draw.rectangle((x, h - strip + 5, x + 50, h - 5), fill=sand)
    return img


def png_bytes(img: Image.Image, max_bytes: int) -> bytes:
    """PNG under max_bytes: full colour if it fits, else fewer and fewer palette colours."""
    for colors in (0, 128, 64, 32):
        frame = img if colors == 0 else img.quantize(colors=colors, dither=Image.Dither.NONE)
        buf = io.BytesIO()
        frame.save(buf, "PNG", optimize=True)
        if buf.tell() <= max_bytes:
            return buf.getvalue()
    raise CardError(
        f"image is {buf.tell() // 1024} KB even at 32 colours (max {max_bytes // 1024})"
    )


def save_png(img: Image.Image, path: Path, max_bytes: int) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(png_bytes(img, max_bytes))
    return path


# ---------- meme ----------


def meme_template(pack_dir: Path, template: str) -> Path:
    path = pack_dir / "memes" / f"{template}.png"
    if not path.exists():
        have = sorted(p.stem for p in (pack_dir / "memes").glob("*.png"))
        raise CardError(
            f"meme template '{template}' not found at {path}. "
            f"Available: {', '.join(have) or 'none'}"
        )
    return path


def render_meme(template: Path, top: str, bottom: str, lang: str) -> Image.Image:
    """Caption top and bottom in white bold text with a black outline, centred."""
    img = Image.open(template).convert("RGB")
    w, h = img.size
    draw = ImageDraw.Draw(img)
    pad = 36
    box = (pad, w - pad)
    for text, at_top in ((top, True), (bottom, False)):
        if not text.strip():
            continue
        f = fit(text, "bold", range(76, 39, -4), w - 2 * pad, 2, lang, leading=1.25)
        stroke = max(3, f.font.size // 11)
        block = f.line_height * len(f.lines)
        y = pad - f.font.size * 0.15 if at_top else h - pad - block
        for line in f.lines:
            draw_line(
                draw,
                line,
                f.font,
                y,
                lang,
                box,
                (255, 255, 255),
                "center",
                stroke_width=stroke,
                stroke_fill=(0, 0, 0),
            )
            y += f.line_height
    return img


# ---------- logo ----------


def render_logo(name: str, lang: str, brand: Brand) -> Image.Image:
    """Wordmark on the primary colour, the same as the email header (dark-mode safe)."""
    w, h = LOGO_SIZE
    img = Image.new("RGB", LOGO_SIZE, brand.rgb("primary"))
    draw = ImageDraw.Draw(img)
    f = fit(name, "bold", range(56, 27, -2), w - 8, 1, lang)
    draw_line(
        draw,
        f.lines[0],
        f.font,
        (h - f.font.size * 1.55) / 2,
        lang,
        (4, w - 4),
        brand.rgb("background"),
    )
    # Three short accent dashes under the name, on the start side.
    for i in range(3):
        x = w - 4 - 40 - i * 52 if lang == "ar" else 4 + i * 52
        draw.rounded_rectangle((x, h - 16, x + 40, h - 8), radius=4, fill=brand.rgb("accent"))
    return img


# ---------- the issue ----------


def card_path(out_dir: Path, position: int, lang: str) -> Path:
    return out_dir / "cards" / f"{position}_{lang}.png"


def build_images(
    content: dict[str, Any], pack_dir: Path, brand: Brand, out_dir: Path
) -> list[Path]:
    """Every image of one issue. Returns the files written."""
    written: list[Path] = []
    for lang in LANGS:
        edition = content[lang]
        name = edition["newsletter_name"]
        for story in edition["stories"]:
            n = int(story["position"])
            img = render_card(story["headline"], story["source_name"], n, name, lang, brand)
            written.append(save_png(img, card_path(out_dir, n, lang), CARD_MAX_BYTES))
        meme = edition["meme"]
        tpl = meme_template(pack_dir, meme["template"])
        img = render_meme(tpl, meme.get("top_text", ""), meme.get("bottom_text", ""), lang)
        written.append(save_png(img, out_dir / f"meme_{lang}.png", MEME_MAX_BYTES))
        written.append(
            save_png(render_logo(name, lang, brand), out_dir / f"logo_{lang}.png", 40_000)
        )
    return written


def main(argv: list[str] | None = None) -> int:
    from newsinsimple.build_email import load_issue  # local: build_email imports this module

    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    ap.add_argument("--slug", help="issue slug YYYY-MM-DD (default: the latest draft)")
    ap.add_argument("--sector", help="sector id (default: SECTOR from .env)")
    args = ap.parse_args(argv)
    try:
        sector, out_dir, content = load_issue(args.sector, args.slug)
        brand = load_brand(sector.pack_dir)
        for p in build_images(content, sector.pack_dir, brand, out_dir):
            print(f"  {p.stat().st_size // 1024:>4} KB  {p}")
    except (CardError, BrandError, FileNotFoundError) as e:
        print(f"ERROR {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
