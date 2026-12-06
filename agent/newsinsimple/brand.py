"""A sector's look: colours, card pattern and puzzle copy, from agent/sectors/<id>/brand.yaml.

Every field has a default, so a blank brand.yaml (as in _template/) still builds.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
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

# Icons drawn in code (cards.py) for a story's topic.
ICONS = ("alert", "drop", "tag", "star", "bolt", "gavel", "factory", "chart", "info")
DEFAULT_TOPIC = {"ar": "خبر", "en": "News", "icon": "info"}  # a topic_type with no label


@dataclass(frozen=True)
class Topic:
    ar: str
    en: str
    icon: str

    def label(self, lang: str) -> str:
        return self.ar if lang == "ar" else self.en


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
    topics: dict[str, Topic] = field(default_factory=dict)

    def topic(self, topic_type: str) -> Topic:
        """The label and icon for a topic_type (a generic one when brand.yaml has none)."""
        return self.topics.get(topic_type) or Topic(**DEFAULT_TOPIC)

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
    topics, topic_errors = _topics(raw.get("topics"))
    errors += topic_errors
    extra = sorted(set(raw) - {"colors", "pattern", "puzzle", "topics"})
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
        topics=topics,
    )


def _topics(raw: Any) -> tuple[dict[str, Topic], list[str]]:
    """topics: {topic_type: {ar, en, icon}} from brand.yaml, and its problems."""
    if raw is None:
        return {}, []
    if not isinstance(raw, dict):
        return {}, ["topics must map each topic_type to {ar, en, icon}"]
    topics, errors = {}, []
    for name, t in raw.items():
        t = t if isinstance(t, dict) else {}
        missing = [k for k in ("ar", "en", "icon") if not str(t.get(k) or "").strip()]
        if missing:
            errors.append(f"topics.{name} needs: {', '.join(missing)}")
        elif t["icon"] not in ICONS:
            errors.append(
                f"topics.{name}.icon must be one of {', '.join(ICONS)}, not {t['icon']!r}"
            )
        else:
            topics[str(name)] = Topic(str(t["ar"]).strip(), str(t["en"]).strip(), t["icon"])
    return topics, errors
