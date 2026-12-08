"""Sector packs. The engine (this package) is the same for every sector; a pack in
agent/sectors/<id>/ holds everything that differs: feeds, keywords, scoring words, brand.

    python -m newsinsimple.sector show [--sector ID]   # validate a pack and print it
    python -m newsinsimple.sector new ID               # copy _template to agent/sectors/ID/

The active sector comes from --sector, else SECTOR in the environment or .env, else the id
in agent/sectors/default.txt. Each sector keeps its data in data/<id>/.
"""

from __future__ import annotations

import argparse
import re
import shutil
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from newsinsimple.config import DATA_DIR, REPO_ROOT, load_settings

SECTORS_DIR = REPO_ROOT / "agent" / "sectors"
TEMPLATE_ID = "_template"
DEFAULT_FILE = "default.txt"
ID_PATTERN = re.compile(r"^[a-z][a-z0-9-]{1,30}$")
TOPIC_TYPE_PATTERN = re.compile(r"^[a-z][a-z0-9_]{1,30}$")
OTHER_TOPIC = "other"  # every pack lists it: the catch-all, exempt from the one-per-type rule

SCORE_KEYS = ("gulf_relevance", "impact", "novelty", "simplicity")
LANGS = ("ar", "en")
TEXT_FIELDS = (
    "id",
    "name_ar",
    "name_en",
    "newsletter_name_ar",
    "newsletter_name_en",
    "topic",
    "impact_definition",
    "minor_update_definition",
    "puzzle_theme",
)
LIST_FIELDS = ("countries_out_of_scope_hint", "meme_templates")  # may be empty
TOPIC_FIELD = "topic_types"
LANG_TEXT_FIELDS = ("audience",)
KEYWORD_FIELDS = ("keep_keywords", "drop_keywords")  # keep must be non-empty, drop may be empty
OTHER_FIELDS = (
    "countries_in_scope",
    "primary_country",
    TOPIC_FIELD,
    "score_weights",
    "max_non_gulf_picks",
)
# Optional: reminder_topic_types (a subset of topic_types) and change_words (ar/en lists).
REMINDER_FIELDS = ("reminder_topic_types", "change_words")
ALL_FIELDS = (
    *TEXT_FIELDS,
    *LIST_FIELDS,
    *LANG_TEXT_FIELDS,
    *KEYWORD_FIELDS,
    *OTHER_FIELDS,
    *REMINDER_FIELDS,
)
PACK_FILES = ("sector.yaml", "sources.yaml")

COUNTRY_NAMES = {
    "SA": "Saudi Arabia",
    "AE": "the UAE",
    "KW": "Kuwait",
    "QA": "Qatar",
    "BH": "Bahrain",
    "OM": "Oman",
    "EG": "Egypt",
    "JO": "Jordan",
    "IQ": "Iraq",
    "SY": "Syria",
    "LB": "Lebanon",
    "YE": "Yemen",
    "PS": "Palestine",
    "MA": "Morocco",
    "DZ": "Algeria",
    "TN": "Tunisia",
    "LY": "Libya",
    "SD": "Sudan",
    "TR": "Turkey",
    "IR": "Iran",
    "US": "the United States",
    "GB": "the United Kingdom",
    "CN": "China",
    "JP": "Japan",
    "KR": "South Korea",
    "IN": "India",
    "DE": "Germany",
    "FR": "France",
}


class SectorError(ValueError):
    """A sector pack is missing or invalid. The message lists every problem."""


@dataclass(frozen=True)
class Keywords:
    ar: tuple[str, ...] = ()
    en: tuple[str, ...] = ()

    @property
    def all(self) -> tuple[str, ...]:
        return self.ar + self.en


@dataclass(frozen=True)
class Sector:
    id: str
    name_ar: str
    name_en: str
    newsletter_name_ar: str
    newsletter_name_en: str
    topic: str
    audience_ar: str
    audience_en: str
    countries_in_scope: tuple[str, ...]
    primary_country: str  # home country: its stories get +1 gulf_relevance (max 5)
    topic_types: tuple[str, ...]  # one per pick at most (except "other")
    countries_out_of_scope_hint: tuple[str, ...]
    keep_keywords: Keywords
    drop_keywords: Keywords
    impact_definition: str
    minor_update_definition: str
    score_weights: dict[str, int] = field(hash=False)
    max_non_gulf_picks: int
    meme_templates: tuple[str, ...]
    puzzle_theme: str
    pack_dir: Path
    data_dir: Path
    # A story of these types whose text has none of change_words is a reminder, not news.
    reminder_topic_types: tuple[str, ...] = ()
    change_words: Keywords = field(default_factory=Keywords)

    @property
    def sources_file(self) -> Path:
        return self.pack_dir / "sources.yaml"

    @property
    def prompts_dir(self) -> Path:
        return self.pack_dir / "prompts"

    @property
    def db_path(self) -> Path:
        return self.data_dir / "pipeline.db"

    @property
    def output_dir(self) -> Path:
        return self.data_dir / "output"

    @property
    def max_total(self) -> int:
        return 5 * sum(self.score_weights.values())

    def prompt_values(self, prompt_name: str) -> dict[str, str]:
        """Placeholder values for the shared prompt templates in agent/prompts/."""
        notes = self.prompts_dir / f"{Path(prompt_name).stem}_notes.txt"
        return {
            "sector_name_en": self.name_en,
            "sector_name_ar": self.name_ar,
            "newsletter_name_en": self.newsletter_name_en,
            "newsletter_name_ar": self.newsletter_name_ar,
            "topic": self.topic,
            "audience": self.audience_en,
            "audience_ar": self.audience_ar,
            "impact_definition": self.impact_definition,
            "minor_definition": self.minor_update_definition,
            "countries_in_scope": country_list(self.countries_in_scope),
            "country_codes": ", ".join(self.countries_in_scope),
            "topic_types": ", ".join(self.topic_types),
            "countries_out_of_scope_hint": "; ".join(self.countries_out_of_scope_hint)
            or "other Arab countries",
            "sector_notes": notes.read_text(encoding="utf-8").strip() if notes.exists() else "",
            "meme_templates": ", ".join(self.meme_templates) or "none",
        }

    def style_examples(self, lang: str) -> str:
        """The pack's style examples (style_<lang>.md), without comment lines; may be empty."""
        path = self.pack_dir / f"style_{lang}.md"
        if not path.exists():
            return ""
        text = path.read_text(encoding="utf-8")
        return re.sub(r"<!--.*?-->", "", text, flags=re.S).strip()


def country_list(codes: tuple[str, ...]) -> str:
    return ", ".join(f"{COUNTRY_NAMES.get(c, c)} ({c})" for c in codes)


# ---------- finding sectors ----------


def available_sectors(sectors_dir: Path = SECTORS_DIR) -> list[str]:
    if not sectors_dir.is_dir():
        return []
    return sorted(
        p.name
        for p in sectors_dir.iterdir()
        if p.is_dir() and not p.name.startswith(("_", ".")) and (p / "sector.yaml").exists()
    )


def default_sector_id(sectors_dir: Path = SECTORS_DIR) -> str:
    path = sectors_dir / DEFAULT_FILE
    if not path.exists():
        raise SectorError(f"No sector given and {path} is missing. Set SECTOR in .env.")
    return path.read_text(encoding="utf-8").strip()


def active_sector_id(cli_value: str | None = None, sectors_dir: Path = SECTORS_DIR) -> str:
    """--sector beats SECTOR (environment, then .env), which beats agent/sectors/default.txt."""
    if cli_value:
        return cli_value.strip()
    return load_settings().sector or default_sector_id(sectors_dir)


def load_active(cli_value: str | None = None) -> Sector:
    return load_sector(active_sector_id(cli_value))


# ---------- loading and validation ----------


def load_sector(
    sector_id: str, sectors_dir: Path = SECTORS_DIR, data_root: Path = DATA_DIR
) -> Sector:
    """Load and validate agent/sectors/<id>/. Raises SectorError listing every problem."""
    pack = sectors_dir / sector_id
    if not (pack / "sector.yaml").exists():
        have = ", ".join(available_sectors(sectors_dir)) or "none"
        raise SectorError(
            f"Unknown sector '{sector_id}': {pack / 'sector.yaml'} not found. "
            f"Available: {have}. Create one with: make new-sector ID={sector_id}"
        )
    try:
        raw = yaml.safe_load((pack / "sector.yaml").read_text(encoding="utf-8")) or {}
    except yaml.YAMLError as e:
        raise SectorError(f"{pack / 'sector.yaml'} is not valid YAML: {e}") from e
    if not isinstance(raw, dict):
        raise SectorError(f"{pack / 'sector.yaml'} must be a mapping of field: value")

    errors = validate(raw, sector_id)
    errors += [f"missing file: {name}" for name in PACK_FILES if not (pack / name).exists()]
    if errors:
        rel = _rel(pack)
        lines = "\n".join(f"  - {e}" for e in errors)
        raise SectorError(f"Sector pack {rel}/ is not valid ({len(errors)} problems):\n{lines}")

    return Sector(
        id=raw["id"],
        name_ar=_text(raw["name_ar"]),
        name_en=_text(raw["name_en"]),
        newsletter_name_ar=_text(raw["newsletter_name_ar"]),
        newsletter_name_en=_text(raw["newsletter_name_en"]),
        topic=_text(raw["topic"]),
        audience_ar=_text(raw["audience"]["ar"]),
        audience_en=_text(raw["audience"]["en"]),
        countries_in_scope=tuple(c.upper() for c in raw["countries_in_scope"]),
        primary_country=str(raw["primary_country"]).upper(),
        topic_types=tuple(str(t) for t in raw[TOPIC_FIELD]),
        countries_out_of_scope_hint=tuple(_text(h) for h in raw.get(LIST_FIELDS[0]) or ()),
        keep_keywords=_keywords(raw["keep_keywords"]),
        drop_keywords=_keywords(raw.get("drop_keywords")),
        impact_definition=_text(raw["impact_definition"]),
        minor_update_definition=_text(raw["minor_update_definition"]),
        score_weights={k: int(raw["score_weights"][k]) for k in SCORE_KEYS},
        max_non_gulf_picks=int(raw["max_non_gulf_picks"]),
        meme_templates=tuple(str(m) for m in raw.get("meme_templates") or ()),
        puzzle_theme=_text(raw["puzzle_theme"]),
        pack_dir=pack,
        data_dir=data_root / sector_id,
        reminder_topic_types=tuple(str(t) for t in raw.get("reminder_topic_types") or ()),
        change_words=_keywords(raw.get("change_words")),
    )


def validate(raw: dict[str, Any], sector_id: str) -> list[str]:
    """Every problem in a parsed sector.yaml, as plain sentences. Empty means valid."""
    errors: list[str] = []
    optional = ("drop_keywords", *LIST_FIELDS, *REMINDER_FIELDS)
    missing = [f for f in ALL_FIELDS if f not in raw and f not in optional]
    if missing:
        errors.append(f"missing fields: {', '.join(missing)}")
    unknown = sorted(set(raw) - set(ALL_FIELDS))
    if unknown:
        errors.append(f"unknown fields (typo?): {', '.join(unknown)}")

    for f in TEXT_FIELDS:
        if f in raw and not _is_text(raw[f]):
            errors.append(f"{f} is empty")
    if "id" in raw and _is_text(raw["id"]) and raw["id"] != sector_id:
        errors.append(f"id is '{raw['id']}' but the folder is '{sector_id}': they must match")
    if not ID_PATTERN.match(sector_id):
        errors.append(f"folder name '{sector_id}' must be lowercase letters, digits or '-'")

    for f in LANG_TEXT_FIELDS:
        if f in raw:
            value = raw[f] if isinstance(raw[f], dict) else {}
            empty = [lang for lang in LANGS if not _is_text(value.get(lang))]
            if empty:
                errors.append(f"{f} needs one line for: {', '.join(empty)}")

    for f in LIST_FIELDS:
        if raw.get(f) is not None and not isinstance(raw[f], list):
            errors.append(f"{f} must be a list")

    for f in KEYWORD_FIELDS:
        if raw.get(f) is None:
            continue
        value = raw[f]
        if not isinstance(value, dict) or set(value) - set(LANGS):
            errors.append(f"{f} must have only 'ar' and 'en' lists")
            continue
        for lang in LANGS:
            words = value.get(lang) or []
            if not isinstance(words, list) or not all(_is_text(w) for w in words):
                errors.append(f"{f}.{lang} must be a list of non-empty strings")
            elif f == "keep_keywords" and not words:
                errors.append(f"keep_keywords.{lang} is empty: add at least one keyword")
            else:
                errors += _bad_regex(f, lang, words)

    if "countries_in_scope" in raw:
        codes = raw["countries_in_scope"]
        if not isinstance(codes, list) or not codes:
            errors.append("countries_in_scope must be a non-empty list of 2-letter codes")
        else:
            bad = [str(c) for c in codes if not re.fullmatch(r"[A-Za-z]{2}", str(c))]
            if bad:
                errors.append(f"countries_in_scope: not 2-letter codes: {', '.join(bad)}")

    if "primary_country" in raw:
        pc = str(raw["primary_country"]).upper()
        scope = [str(c).upper() for c in raw.get("countries_in_scope") or []]
        if not re.fullmatch(r"[A-Z]{2}", pc):
            errors.append(
                f"primary_country must be a 2-letter code, not '{raw['primary_country']}'"
            )
        elif scope and pc not in scope:
            errors.append(f"primary_country {pc} must be one of countries_in_scope")

    if TOPIC_FIELD in raw:
        types = raw[TOPIC_FIELD]
        if not isinstance(types, list) or not types:
            errors.append(f"{TOPIC_FIELD} must be a non-empty list")
        else:
            bad = [str(t) for t in types if not TOPIC_TYPE_PATTERN.match(str(t))]
            if bad:
                errors.append(f"{TOPIC_FIELD}: use lowercase_with_underscores: {', '.join(bad)}")
            if OTHER_TOPIC not in types:
                errors.append(f"{TOPIC_FIELD} must include '{OTHER_TOPIC}'")
            if len(set(map(str, types))) != len(types):
                errors.append(f"{TOPIC_FIELD} has duplicates")

    if "score_weights" in raw:
        w = raw["score_weights"]
        if not isinstance(w, dict) or set(w) != set(SCORE_KEYS):
            errors.append(f"score_weights must have exactly: {', '.join(SCORE_KEYS)}")
        elif not all(
            isinstance(v, int) and not isinstance(v, bool) and 0 <= v <= 5 for v in w.values()
        ):
            errors.append("score_weights values must be whole numbers from 0 to 5")
        elif sum(w.values()) == 0:
            errors.append("score_weights cannot all be 0")

    if "max_non_gulf_picks" in raw:
        v = raw["max_non_gulf_picks"]
        if not isinstance(v, int) or isinstance(v, bool) or not 0 <= v <= 3:
            errors.append("max_non_gulf_picks must be a whole number from 0 to 3")
    errors += _reminder_errors(raw)
    return errors


def _reminder_errors(raw: dict[str, Any]) -> list[str]:
    errors: list[str] = []
    types = raw.get("reminder_topic_types") or []
    if not isinstance(types, list):
        return ["reminder_topic_types must be a list of topic_types"]
    unknown = [str(t) for t in types if str(t) not in map(str, raw.get(TOPIC_FIELD) or [])]
    if unknown:
        errors.append(f"reminder_topic_types: not in topic_types: {', '.join(unknown)}")
    words = raw.get("change_words")
    if words is not None:
        if not isinstance(words, dict) or set(words) - set(LANGS):
            return [*errors, "change_words must have only 'ar' and 'en' lists"]
        for lang in LANGS:
            w = words.get(lang) or []
            if not isinstance(w, list) or not all(_is_text(x) for x in w):
                errors.append(f"change_words.{lang} must be a list of non-empty strings")
    if types and not any((words or {}).get(lang) for lang in LANGS):
        errors.append("reminder_topic_types needs change_words (ar or en)")
    return errors


def _bad_regex(f: str, lang: str, words: list[str]) -> list[str]:
    out = []
    for w in words:
        if w.startswith("re:"):
            try:
                re.compile(w[3:])
            except re.error as e:
                out.append(f"{f}.{lang}: bad regex {w!r} ({e})")
    return out


def _rel(path: Path) -> Path:
    """Path relative to the repo root when it is inside it (for messages)."""
    return path.relative_to(REPO_ROOT) if REPO_ROOT in path.parents else path


def _is_text(v: Any) -> bool:
    return isinstance(v, str) and bool(v.strip())


def _text(v: Any) -> str:
    return " ".join(str(v).split())


def _keywords(v: Any) -> Keywords:
    v = v or {}
    return Keywords(
        ar=tuple(str(w).strip() for w in v.get("ar") or ()),
        en=tuple(str(w).strip() for w in v.get("en") or ()),
    )


# ---------- new sector ----------


def new_sector(sector_id: str, sectors_dir: Path = SECTORS_DIR) -> list[Path]:
    """Copy _template/ to <id>/ and set its id. Returns the files created."""
    if not ID_PATTERN.match(sector_id):
        raise SectorError(
            f"'{sector_id}' is not a valid id: use lowercase letters, digits and '-', "
            "starting with a letter (e.g. finance, ai-tech)"
        )
    dest = sectors_dir / sector_id
    if dest.exists():
        raise SectorError(f"{dest} already exists")
    shutil.copytree(sectors_dir / TEMPLATE_ID, dest)
    yml = dest / "sector.yaml"
    text = yml.read_text(encoding="utf-8")
    yml.write_text(re.sub(r"(?m)^id:.*$", f"id: {sector_id}", text, count=1), encoding="utf-8")
    return sorted(p for p in dest.rglob("*") if p.is_file())


NEXT_STEPS = """
Next steps for sector '{id}':
  1. Fill agent/sectors/{id}/sector.yaml (names, audience, keywords, impact_definition ...).
  2. Add at least 30 feeds to agent/sectors/{id}/sources.yaml.
  3. Optional: scoring notes in agent/sectors/{id}/prompts/rank_notes.txt and triage_notes.txt.
  4. Check it:  make sector-check ID={id}
  5. Run it:    make fetch SECTOR={id} && make rank SECTOR={id}
  Data goes to data/{id}/. Do not change agent/newsinsimple/ for a new sector.
"""


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    show = sub.add_parser("show", help="validate a sector pack and print a summary")
    show.add_argument("--sector", help="sector id (default: SECTOR from .env, else default.txt)")
    new = sub.add_parser("new", help="create agent/sectors/<id>/ from _template")
    new.add_argument("id")
    sub.add_parser("list", help="list sector packs")
    args = ap.parse_args(argv)
    try:
        if args.cmd == "new":
            files = new_sector(args.id)
            print(f"Created agent/sectors/{args.id}/ from {TEMPLATE_ID}/:")
            for p in files:
                print(f"  {p.relative_to(REPO_ROOT)}")
            print(NEXT_STEPS.format(id=args.id))
        elif args.cmd == "list":
            print("\n".join(available_sectors()))
        else:
            print_summary(load_active(args.sector))
    except SectorError as e:
        print(f"ERROR {e}", file=sys.stderr)
        return 2
    return 0


def print_summary(s: Sector) -> None:
    w = s.score_weights
    print(f"Sector {s.id}: {s.name_en} / {s.name_ar}  (valid)")
    print(f"  newsletter: {s.newsletter_name_en} / {s.newsletter_name_ar}")
    print(f"  in scope:   {country_list(s.countries_in_scope)}; home {s.primary_country}")
    print(f"  topics:     {', '.join(s.topic_types)}")
    print(
        f"  keywords:   keep {len(s.keep_keywords.ar)} ar + {len(s.keep_keywords.en)} en, "
        f"drop {len(s.drop_keywords.ar)} ar + {len(s.drop_keywords.en)} en"
    )
    print(
        f"  weights:    {', '.join(f'{k} {v}' for k, v in w.items())} (max {s.max_total}); "
        f"max non-Gulf picks {s.max_non_gulf_picks}"
    )
    print(f"  pack:       {_rel(s.pack_dir)}/   data: {_rel(s.data_dir)}/")


if __name__ == "__main__":
    sys.exit(main())
