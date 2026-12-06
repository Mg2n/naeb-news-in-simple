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
import math
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import arabic_reshaper
from bidi import get_display
from PIL import Image, ImageDraw, ImageFont

from newsinsimple import keynumber, photos
from newsinsimple.brand import Brand, BrandError, font_path, load_brand
from newsinsimple.keynumber import KeyNumber

CARD_SIZE = (1200, 630)
CARD_MAX_BYTES = 150 * 1024
PHOTO_CARD_MAX_BYTES = 250 * 1024  # photo cards are JPEG
MEME_MAX_BYTES = 300 * 1024
# Meme captions sit in these bands (share of the height); scenes keep them free of key objects.
MEME_TOP_BAND = 0.18
MEME_BOTTOM_BAND = 0.22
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


# ---------- icons ----------


def icon_image(kind: str, size: int, color: Color) -> Image.Image:
    """A flat topic icon (brand.ICONS) on a transparent square, drawn at 4x for smooth edges."""
    k = size * 4
    img = Image.new("RGBA", (k, k), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    fill, clear = (*color, 255), (0, 0, 0, 0)

    def P(*pts: float) -> list[tuple[float, float]]:  # unit coordinates to pixels
        return [(pts[i] * k, pts[i + 1] * k) for i in range(0, len(pts), 2)]

    def box(x0: float, y0: float, x1: float, y1: float) -> tuple[float, ...]:
        return (x0 * k, y0 * k, x1 * k, y1 * k)

    if kind == "alert":
        d.polygon(P(0.5, 0.06, 0.96, 0.9, 0.04, 0.9), fill=fill)
        d.rounded_rectangle(box(0.44, 0.32, 0.56, 0.64), radius=k * 0.05, fill=clear)
        d.ellipse(box(0.44, 0.7, 0.56, 0.82), fill=clear)
    elif kind == "drop":
        d.ellipse(box(0.2, 0.34, 0.8, 0.94), fill=fill)
        d.polygon(P(0.5, 0.04, 0.22, 0.56, 0.78, 0.56), fill=fill)
    elif kind == "tag":
        d.polygon(P(0.06, 0.5, 0.48, 0.08, 0.92, 0.08, 0.92, 0.52, 0.5, 0.94), fill=fill)
        d.ellipse(box(0.66, 0.2, 0.8, 0.34), fill=clear)
    elif kind == "star":
        pts = []
        for i in range(10):
            r = 0.46 if i % 2 == 0 else 0.2
            a = math.radians(-90 + i * 36)
            pts += [0.5 + r * math.cos(a), 0.54 + r * math.sin(a)]
        d.polygon(P(*pts), fill=fill)
    elif kind == "bolt":
        d.polygon(
            P(0.6, 0.02, 0.16, 0.56, 0.46, 0.56, 0.36, 0.98, 0.84, 0.4, 0.54, 0.4, 0.66, 0.02),
            fill=fill,
        )
    elif kind == "gavel":
        head = Image.new("RGBA", (k, k), (0, 0, 0, 0))
        hd = ImageDraw.Draw(head)
        hd.rounded_rectangle(box(0.14, 0.26, 0.66, 0.48), radius=k * 0.04, fill=fill)
        hd.rectangle(box(0.34, 0.46, 0.46, 0.9), fill=fill)
        img.alpha_composite(head.rotate(40, center=(k * 0.4, k * 0.45), resample=Image.BICUBIC))
        d.rounded_rectangle(box(0.5, 0.84, 0.96, 0.96), radius=k * 0.03, fill=fill)
    elif kind == "factory":
        d.polygon(
            P(
                0.04,
                0.94,
                0.04,
                0.42,
                0.3,
                0.6,
                0.3,
                0.42,
                0.56,
                0.6,
                0.56,
                0.42,
                0.96,
                0.62,
                0.96,
                0.94,
            ),
            fill=fill,
        )
        d.rectangle(box(0.74, 0.1, 0.86, 0.6), fill=fill)
        for x in (0.14, 0.4, 0.66):
            d.rectangle(box(x, 0.72, x + 0.12, 0.82), fill=clear)
    elif kind == "chart":
        for x, top in ((0.08, 0.6), (0.38, 0.4), (0.68, 0.14)):
            d.rounded_rectangle(box(x, top, x + 0.24, 0.94), radius=k * 0.03, fill=fill)
    else:  # info
        d.ellipse(box(0.04, 0.04, 0.96, 0.96), fill=fill)
        d.ellipse(box(0.43, 0.2, 0.57, 0.34), fill=clear)
        d.rounded_rectangle(box(0.43, 0.42, 0.57, 0.8), radius=k * 0.04, fill=clear)
    return img.resize((size, size), Image.Resampling.LANCZOS)


def paste_icon(img: Image.Image, kind: str, x: float, y: float, size: int, color: Color) -> None:
    icon = icon_image(kind, size, color)
    img.paste(icon, (round(x), round(y)), icon)


# ---------- cards ----------


@dataclass(frozen=True)
class CardFacts:
    """What one card shows besides the source: a topic label and icon, and the key number."""

    label: str
    icon: str
    number: KeyNumber | None

    @property
    def alt(self) -> str:
        return f"{self.label}: {self.number.text}" if self.number else self.label


def card_facts(content: dict[str, Any], brand: Brand) -> dict[tuple[int, str], CardFacts]:
    """Card facts for every story and language. Raises CardError if a key number is not in
    its story body (it never should be: it is taken from there)."""
    out: dict[tuple[int, str], CardFacts] = {}
    for i, en_story in enumerate(content["en"]["stories"]):
        stories = {lang: content[lang]["stories"][i] for lang in LANGS}
        numbers = keynumber.pick({lang: (s["headline"], s["body"]) for lang, s in stories.items()})
        topic = brand.topic(str(en_story.get("topic_type") or "other"))
        for lang, s in stories.items():
            kn = numbers[lang]
            if kn is not None and not keynumber.in_body(kn, s["body"]):
                raise CardError(f"story {s['position']} ({lang}): {kn.text} is not in the body")
            out[(int(s["position"]), lang)] = CardFacts(topic.label(lang), topic.icon, kn)
    return out


ARROW = "\u2195"  # marks the arrow's place among the pieces; drawn as a shape, not a glyph


def _arrow(
    draw: ImageDraw.ImageDraw, x: float, baseline: float, size: int, way: str, color: Color
) -> None:
    """A bold up or down arrow as tall as the digits, its left edge at x."""
    w, h = size * 0.5, size * 0.7  # digits in Plex are about 0.7 em tall
    top, bot = baseline - h, baseline
    stem = w * 0.36
    head = h * 0.5
    cx = x + w / 2
    if way == "down":
        pts = [
            (cx - stem / 2, top),
            (cx + stem / 2, top),
            (cx + stem / 2, bot - head),
            (x + w, bot - head),
            (cx, bot),
            (x, bot - head),
            (cx - stem / 2, bot - head),
        ]
    else:
        pts = [
            (cx, top),
            (x + w, top + head),
            (cx + stem / 2, top + head),
            (cx + stem / 2, bot),
            (cx - stem / 2, bot),
            (cx - stem / 2, top + head),
            (x, top + head),
        ]
    draw.polygon(pts, fill=color)


def _draw_key_number(
    draw: ImageDraw.ImageDraw,
    kn: KeyNumber,
    lang: str,
    box: tuple[int, int],
    baseline: int,
    color: Color,
    unit_color: Color,
    arrow_color: Color,
) -> None:
    """The number very large, a direction arrow before it, and currency, scale or count
    words a third of its size, all on one baseline."""
    width = box[1] - box[0]
    gap = 22

    def length(text: str, fnt: ImageFont.FreeTypeFont) -> float:
        return fnt.size * 0.5 if text == ARROW else fnt.getlength(text)

    for size in range(240, 95, -6):
        big, small = font("bold", size), font("semibold", max(34, int(size * 0.34)))
        before = shape(kn.prefix, lang) if kn.prefix else ""
        after = shape(kn.suffix, lang) if kn.suffix else ""
        # Reading order: arrow, prefix, number, suffix ("↓ 22%", "QAR 50,000", "3,700 people").
        pieces = [
            (ARROW if kn.direction else "", big, arrow_color),
            (before, small, unit_color),
            (kn.number, big, color),
            (after, small, unit_color),
        ]
        if lang == "ar":  # drawn left to right, so Arabic's reading order is reversed
            pieces.reverse()
        pieces = [p for p in pieces if p[0]]
        total = sum(length(t, f) for t, f, _ in pieces) + gap * (len(pieces) - 1)
        if total <= width:
            break
    x = box[1] - total if lang == "ar" else box[0]
    for text, fnt, col in pieces:
        if text == ARROW:
            _arrow(draw, x, baseline, fnt.size, kn.direction, col)
        else:
            draw.text((x, baseline), text, font=fnt, fill=col, anchor="ls")
        x += length(text, fnt) + gap


def cover(photo: Image.Image, size: tuple[int, int]) -> Image.Image:
    """The photo scaled to fill `size`, cropped around its centre."""
    w, h = size
    scale = max(w / photo.width, h / photo.height)
    img = photo.convert("RGB").resize(
        (round(photo.width * scale), round(photo.height * scale)), Image.Resampling.LANCZOS
    )
    left, top = (img.width - w) // 2, (img.height - h) // 2
    return img.crop((left, top, left + w, top + h))


def photo_background(photo: Image.Image, brand: Brand) -> Image.Image:
    """The photo under a brand-colour gradient: light at the top, dark where the text sits."""
    img = cover(photo, CARD_SIZE)
    w, h = CARD_SIZE
    shade = Image.new("RGB", CARD_SIZE, brand.rgb("primary"))
    mask = Image.new("L", (1, h))
    for y in range(h):
        t = y / (h - 1)
        mask.putpixel(
            (0, y), round(255 * (0.38 + 0.54 * t**1.3))
        )  # 38% at the top, 92% at the foot
    return Image.composite(shade, img, mask.resize(CARD_SIZE))


def render_card(
    facts: CardFacts,
    source: str,
    number: int,
    name: str,
    lang: str,
    brand: Brand,
    photo: Image.Image | None = None,
    credit: str = "",
    logo: Image.Image | None = None,
):
    """One 1200x630 story card: topic, the key number very large, the source small.
    Without a key number: the topic label large with its icon. With a photo: the same over the
    photo and a gradient, and the photo credit small at the bottom. With a logo: the logo large
    on a light panel on the end side, the label and number beside it, the credit at the foot."""
    w, h = CARD_SIZE
    margin = 72
    primary, sand, accent = brand.rgb("primary"), brand.rgb("background"), brand.rgb("accent")
    white = (255, 255, 255)
    if photo is not None:
        img = photo_background(photo, brand)
    else:
        img = Image.new("RGB", CARD_SIZE, primary)
        draw_pattern(img, brand)
    draw = ImageDraw.Draw(img)
    rtl = lang == "ar"
    box = (margin, w - margin)

    # Story number in an accent circle on the start side; the newsletter name on the other.
    d = 104
    cx = w - margin - d if rtl else margin
    cy = 56
    draw.ellipse((cx, cy, cx + d, cy + d), fill=accent)
    draw_line(draw, str(number), font("bold", 60), cy + 6, "en", (cx, cx + d), white, "center")
    name_box = (margin, w - margin - d - 40) if rtl else (margin + d + 40, w - margin)
    draw_line(draw, name, font("semibold", 30), cy + 30, lang, name_box, sand, align="end")

    full_box = box
    if logo is not None:
        box = _logo_panel(img, logo, lang, full_box, sand)

    if facts.number is not None:
        # Topic pill (icon + label) above the number, on the start side.
        label_font = font("semibold", 34)
        label = shape(facts.label, lang)
        icon, pad, ph = 38, 22, 66
        pw = pad + icon + 14 + label_font.getlength(label) + pad
        px = box[1] - pw if rtl else box[0]
        py = 214
        draw.rounded_rectangle((px, py, px + pw, py + ph), radius=ph // 2, fill=accent)
        ix = px + pw - pad - icon if rtl else px + pad
        paste_icon(img, facts.icon, ix, py + (ph - icon) / 2, icon, white)
        tx = px + pad if rtl else px + pad + icon + 14
        draw.text((tx, py + ph / 2), label, font=label_font, fill=white, anchor="lm")
        baseline = 476 if logo is not None else 500  # room for the source under it
        unit = mix(sand, primary, 0.15)
        _draw_key_number(draw, facts.number, lang, box, baseline, sand, unit, accent)
    elif logo is not None:
        # The label large beside the logo, with its icon above it.
        icon = 84
        ix = box[1] - icon if rtl else box[0]
        paste_icon(img, facts.icon, ix, 214, icon, accent)
        f = fit(facts.label, "bold", range(96, 47, -4), box[1] - box[0], 2, lang)
        y = 330
        for line in f.lines:
            draw_line(draw, line, f.font, y, lang, box, sand)
            y += f.line_height
    else:
        # Label large with a big icon disc on the end side.
        disc = 220
        dx = box[0] if rtl else box[1] - disc
        dy = 370 - disc // 2
        draw.ellipse((dx, dy, dx + disc, dy + disc), fill=accent)
        paste_icon(img, facts.icon, dx + 45, dy + 45, disc - 90, white)
        text_box = (box[0] + disc + 48, box[1]) if rtl else (box[0], box[1] - disc - 48)
        f = fit(facts.label, "bold", range(128, 63, -4), text_box[1] - text_box[0], 2, lang)
        y = 370 - f.line_height * len(f.lines) / 2 - f.font.size * 0.12
        for line in f.lines:
            draw_line(draw, line, f.font, y, lang, text_box, sand)
            y += f.line_height

    src = f"{SOURCE_LABEL[lang]}: {source}"
    if logo is not None:
        # Source and logo credit, small, under the panel; the lane strip at the edge.
        box = full_box
        draw_line(draw, src, font("regular", 26), 522, lang, box, mix(sand, primary, 0.15))
        f = fit(credit, "regular", range(21, 15, -1), box[1] - box[0], 1, lang)
        line = f.lines[0] if f.lines else ""
        draw_line(draw, line, f.font, 562, lang, box, mix(sand, primary, 0.3))
        _lane_strip(draw, brand)
        return img
    if photo is not None:
        # Source and photo credit, small, at the foot (the strip would hide the photo).
        draw_line(draw, src, font("regular", 26), 538, lang, box, sand)
        f = fit(credit, "regular", range(22, 15, -1), box[1] - box[0], 1, lang)
        draw_line(
            draw, f.lines[0] if f.lines else "", f.font, 580, lang, box, mix(sand, primary, 0.2)
        )
        return img
    # Source, small, above a lane-marking strip at the bottom edge.
    draw_line(draw, src, font("regular", 28), 548, lang, box, mix(sand, primary, 0.25))
    _lane_strip(draw, brand)
    return img


def _lane_strip(draw: ImageDraw.ImageDraw, brand: Brand) -> None:
    """A lane-marking strip along the bottom edge."""
    w, h = CARD_SIZE
    strip = 14
    draw.rectangle((0, h - strip, w, h), fill=brand.rgb("text"))
    for x in range(20, w, 90):
        draw.rectangle((x, h - strip + 5, x + 50, h - 5), fill=brand.rgb("background"))


LOGO_PANEL = (470, 290)  # width, height of the light panel behind a logo
LOGO_PANEL_TOP = 196


def _logo_panel(
    img: Image.Image, logo: Image.Image, lang: str, box: tuple[int, int], light: Color
) -> tuple[int, int]:
    """Draw the logo, as large as fits, on a light panel on the end side (left in Arabic, right
    in English). Returns the text box left beside it."""
    pw, ph = LOGO_PANEL
    px = box[0] if lang == "ar" else box[1] - pw
    py = LOGO_PANEL_TOP
    ImageDraw.Draw(img).rounded_rectangle((px, py, px + pw, py + ph), radius=28, fill=light)
    pad = 44
    mark = logo.convert("RGBA")
    scale = min((pw - 2 * pad) / mark.width, (ph - 2 * pad) / mark.height)
    mark = mark.resize(
        (max(1, round(mark.width * scale)), max(1, round(mark.height * scale))),
        Image.Resampling.LANCZOS,
    )
    img.paste(mark, (px + (pw - mark.width) // 2, py + (ph - mark.height) // 2), mark)
    gap = 48
    return (box[0] + pw + gap, box[1]) if lang == "ar" else (box[0], box[1] - pw - gap)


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


def save_jpeg(img: Image.Image, path: Path, max_bytes: int) -> Path:
    """JPEG under max_bytes, lowering the quality step by step."""
    path.parent.mkdir(parents=True, exist_ok=True)
    for quality in (88, 82, 76, 70, 62):
        buf = io.BytesIO()
        img.convert("RGB").save(buf, "JPEG", quality=quality, optimize=True, progressive=True)
        if buf.tell() <= max_bytes:
            path.write_bytes(buf.getvalue())
            return path
    raise CardError(f"{path.name} is {buf.tell() // 1024} KB even at quality 62")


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


def _caption_fit(text: str, lang: str, width: int, height: int) -> tuple[Fitted, int, int, int]:
    """The largest caption (at most 2 lines) whose ink, outline included, fits width x height.
    Returns it with its outline width and the ink's top and bottom relative to the first line."""
    for size in range(84, 27, -2):
        f = fit(text, "bold", range(size, size - 1, -1), width, 2, lang, leading=1.18)
        stroke = max(3, size // 11)
        if len(f.lines) > 2:
            continue
        boxes = [f.font.getbbox(shape(x, lang), stroke_width=stroke) for x in f.lines]
        top = boxes[0][1]
        bottom = (len(f.lines) - 1) * f.line_height + boxes[-1][3]
        widest = max(b[2] - b[0] for b in boxes)
        if bottom - top <= height and widest <= width:
            return f, stroke, top, bottom
    raise CardError(f"meme caption too long to fit its band: {text!r}")


def render_meme(template: Path, top: str, bottom: str, lang: str) -> Image.Image:
    """Caption top and bottom in white bold text with a black outline, centred. Each caption
    stays inside its band (MEME_TOP_BAND, MEME_BOTTOM_BAND), which the scenes keep clear."""
    img = Image.open(template).convert("RGB")
    w, h = img.size
    draw = ImageDraw.Draw(img)
    pad = 16
    box = (pad + 8, w - pad - 8)
    bands = ((top, 0, int(h * MEME_TOP_BAND)), (bottom, int(h * (1 - MEME_BOTTOM_BAND)), h))
    for text, y0, y1 in bands:
        if not text.strip():
            continue
        f, stroke, ink_top, ink_bottom = _caption_fit(
            text, lang, box[1] - box[0], y1 - y0 - 2 * pad
        )
        # Centre the ink in the band.
        y = y0 + (y1 - y0 - (ink_bottom - ink_top)) / 2 - ink_top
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


def card_path(out_dir: Path, position: int, lang: str, photo: bool = False) -> Path:
    """cards/<n>_<lang>.png, or .jpg for a card drawn on a photo."""
    return out_dir / "cards" / f"{position}_{lang}.{'jpg' if photo else 'png'}"


def existing_card(out_dir: Path, position: int, lang: str) -> Path:
    """The card build_images last wrote for a story: the photo card if there is one."""
    jpg = card_path(out_dir, position, lang, photo=True)
    return jpg if jpg.exists() else card_path(out_dir, position, lang)


def build_images(
    content: dict[str, Any], pack_dir: Path, brand: Brand, out_dir: Path
) -> list[Path]:
    """Every image of one issue. Returns the files written."""
    written: list[Path] = []
    facts = card_facts(content, brand)
    for lang in LANGS:
        edition = content[lang]
        name = edition["newsletter_name"]
        for story in edition["stories"]:
            n = int(story["position"])
            pick = photos.chosen(out_dir, story)
            if pick and pick[1].get("kind") == "logo":
                path, cand = pick
                with Image.open(path) as logo:
                    img = render_card(facts[(n, lang)], story["source_name"], n, name, lang,
                                      brand, credit=cand[f"credit_{lang}"], logo=logo)  # fmt: skip
                written.append(save_png(img, card_path(out_dir, n, lang), CARD_MAX_BYTES))
                card_path(out_dir, n, lang, True).unlink(missing_ok=True)
            elif pick:
                path, cand = pick
                with Image.open(path) as photo:
                    img = render_card(facts[(n, lang)], story["source_name"], n, name, lang,
                                      brand, photo, cand[f"credit_{lang}"])  # fmt: skip
                written.append(
                    save_jpeg(img, card_path(out_dir, n, lang, True), PHOTO_CARD_MAX_BYTES)
                )
                card_path(out_dir, n, lang).unlink(missing_ok=True)
            else:
                img = render_card(facts[(n, lang)], story["source_name"], n, name, lang, brand)
                written.append(save_png(img, card_path(out_dir, n, lang), CARD_MAX_BYTES))
                card_path(out_dir, n, lang, True).unlink(missing_ok=True)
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
