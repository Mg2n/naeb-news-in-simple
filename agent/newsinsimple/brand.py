"""A sector's look: colours, card pattern and puzzle copy, from agent/sectors/<id>/brand.yaml.

Every field has a default, so a blank brand.yaml (as in _template/) still builds.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from newsinsimple.config import REPO_ROOT

FONTS_DIR = REPO_ROOT / "agent" / "assets" / "fonts"
FONT_FILES = {
    "regular": "IBMPlexSansArabic-Regular.ttf",
    "semibold": "IBMPlexSansArabic-SemiBold.ttf",
    "bold": "IBMPlexSansArabic-Bold.ttf",
}
FONT_STACK = "'IBM Plex Sans Arabic', Tahoma, Arial, sans-serif"
PATTERNS = ("road_lines", "dots", "none")
HEX = re.compile(r"^#[0-9A-Fa-f]{6}$")

DEFAULT_COLORS = {
    "primary": "#0F5C4C",  # card and email header background
    "background": "#F4EBDD",  # email page background; headline colour on cards
    "text": "#1E1E1E",  # body text
    "accent": "#E8772E",  # story numbers, buttons
}
DEFAULT_PUZZLE = {
    "name_ar": "مشوار",
    "name_en": "Mishwar",
    "teaser_ar": "لغز هذا الأسبوع جاهز. هل تقدر تحله؟",
    "teaser_en": "This week's puzzle is ready. Can you solve it?",
    "button_ar": "العب الآن",
    "button_en": "Play now",
}


class BrandError(ValueError):
    """brand.yaml is invalid. The message lists every problem."""


@dataclass(frozen=True)
class Brand:
    primary: str
    background: str
    text: str
    accent: str
    pattern: str
    puzzle: dict[str, str]

    def rgb(self, name: str) -> tuple[int, int, int]:
        return hex_to_rgb(getattr(self, name))

    def puzzle_text(self, key: str, lang: str) -> str:
        return self.puzzle[f"{key}_{lang}"]


def hex_to_rgb(value: str) -> tuple[int, int, int]:
    v = value.lstrip("#")
    return int(v[0:2], 16), int(v[2:4], 16), int(v[4:6], 16)


def font_path(weight: str) -> Path:
    path = FONTS_DIR / FONT_FILES[weight]
    if not path.exists():
        raise BrandError(
            f"Font missing: {path}. Run make setup or re-download IBM Plex Sans Arabic."
        )
    return path


def load_brand(pack_dir: Path) -> Brand:
    """Load <pack>/brand.yaml, filling defaults. Raises BrandError listing every problem."""
    path = pack_dir / "brand.yaml"
    raw: Any = {}
    if path.exists():
        try:
            raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        except yaml.YAMLError as e:
            raise BrandError(f"{path} is not valid YAML: {e}") from e
    if not isinstance(raw, dict):
        raise BrandError(f"{path} must be a mapping of field: value")

    errors: list[str] = []
    colors = {**DEFAULT_COLORS, **(raw.get("colors") or {})}
    for name, value in colors.items():
        if name not in DEFAULT_COLORS:
            errors.append(f"colors.{name}: unknown colour (use {', '.join(DEFAULT_COLORS)})")
        elif not HEX.match(str(value)):
            errors.append(f'colors.{name} must look like "#0F5C4C", not {value!r}')
    pattern = str(raw.get("pattern") or "road_lines")
    if pattern not in PATTERNS:
        errors.append(f"pattern must be one of {', '.join(PATTERNS)}, not {pattern!r}")
    puzzle = {**DEFAULT_PUZZLE, **{k: str(v) for k, v in (raw.get("puzzle") or {}).items()}}
    unknown = sorted(set(puzzle) - set(DEFAULT_PUZZLE))
    if unknown:
        errors.append(f"puzzle: unknown fields: {', '.join(unknown)}")
    extra = sorted(set(raw) - {"colors", "pattern", "puzzle"})
    if extra:
        errors.append(f"unknown fields (typo?): {', '.join(extra)}")
    if errors:
        lines = "\n".join(f"  - {e}" for e in errors)
        raise BrandError(f"{path} is not valid ({len(errors)} problems):\n{lines}")
    return Brand(
        primary=colors["primary"],
        background=colors["background"],
        text=colors["text"],
        accent=colors["accent"],
        pattern=pattern,
        puzzle=puzzle,
    )
