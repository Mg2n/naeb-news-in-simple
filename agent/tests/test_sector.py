"""Sector packs: loading, validation errors, the active sector, new-sector, and the engine rule."""

import re
import shutil
from pathlib import Path

import pytest
import yaml

from newsinsimple import sector as sector_mod
from newsinsimple.config import REPO_ROOT, Settings, load_settings
from newsinsimple.sector import (
    SECTORS_DIR,
    TEMPLATE_ID,
    Sector,
    SectorError,
    active_sector_id,
    available_sectors,
    default_sector_id,
    load_sector,
    new_sector,
)
from newsinsimple.sources import load_sources

FIXTURE_SECTORS = Path(__file__).parent / "fixtures" / "sectors"


def write_pack(root: Path, sector_id: str, data: dict | str, sources: str = "[]") -> Path:
    pack = root / sector_id
    pack.mkdir(parents=True, exist_ok=True)
    text = data if isinstance(data, str) else yaml.safe_dump(data, allow_unicode=True)
    (pack / "sector.yaml").write_text(text, encoding="utf-8")
    (pack / "sources.yaml").write_text(sources, encoding="utf-8")
    return pack


def valid_raw(sector_id: str = "demo") -> dict:
    raw = yaml.safe_load((FIXTURE_SECTORS / "gardening" / "sector.yaml").read_text("utf-8"))
    raw["id"] = sector_id
    return raw


# ---------- the packs in the repo ----------


def test_default_pack_is_valid_and_others_load_or_explain() -> None:
    """The default sector must be valid. A pack just made by make new-sector is blank and
    invalid until filled in; it must fail with a clear SectorError, never crash."""
    ids = available_sectors()
    assert TEMPLATE_ID not in ids
    default = load_sector(default_sector_id())
    assert len(load_sources(default.sources_file)) >= 1
    for sid in ids:
        try:
            load_sector(sid)
        except SectorError as e:
            assert "is not valid" in str(e), sid


def test_default_sector_is_cars_and_valid() -> None:
    assert default_sector_id() == "cars"


def test_cars_pack_values(cars: Sector) -> None:
    assert cars.countries_in_scope == ("SA", "AE", "KW", "QA", "BH", "OM")
    assert cars.score_weights == {"gulf_relevance": 2, "impact": 1, "novelty": 1, "simplicity": 1}
    assert cars.max_total == 25
    assert cars.max_non_gulf_picks == 2
    assert cars.primary_country == "SA"
    assert cars.topic_types[0] == "recall" and cars.topic_types[-1] == "other"
    assert cars.db_path.parts[-2:] == ("cars", "pipeline.db")
    assert cars.output_dir.parts[-2:] == ("cars", "output")
    assert len(load_sources(cars.sources_file)) >= 30


def test_fixture_sector_loads(gardening: Sector) -> None:
    assert gardening.name_en == "Gardening"
    assert gardening.max_total == 25  # 5 x (1 + 3 + 1 + 0)
    assert gardening.keep_keywords.ar == ("حديق*", "نبات*", "بذور")


# ---------- validation errors ----------


def test_missing_fields_are_listed_together(tmp_path: Path) -> None:
    write_pack(tmp_path, "demo", {"id": "demo", "name_en": "Demo"})
    with pytest.raises(SectorError) as e:
        load_sector("demo", tmp_path, tmp_path)
    msg = str(e.value)
    assert "missing fields:" in msg
    for name in ("name_ar", "audience", "keep_keywords", "impact_definition", "score_weights"):
        assert name in msg
    listed = msg.split("missing fields:")[1].splitlines()[0].strip().split(", ")
    assert "name_en" not in listed and "id" not in listed


def test_blank_template_lists_every_empty_field(tmp_path: Path) -> None:
    shutil.copytree(SECTORS_DIR / TEMPLATE_ID, tmp_path / TEMPLATE_ID)
    new_sector("finance", tmp_path)
    with pytest.raises(SectorError) as e:
        load_sector("finance", tmp_path, tmp_path)
    msg = str(e.value)
    for problem in (
        "name_ar is empty",
        "name_en is empty",
        "impact_definition is empty",
        "audience needs one line for: ar, en",
        "keep_keywords.ar is empty",
        "keep_keywords.en is empty",
    ):
        assert problem in msg
    assert "id is empty" not in msg  # new_sector filled it in


@pytest.mark.parametrize(
    ("change", "expected"),
    [
        ({"id": "other"}, "they must match"),
        ({"countries_in_scope": ["SA", "Gulf"]}, "not 2-letter codes: Gulf"),
        ({"countries_in_scope": []}, "countries_in_scope must be a non-empty list"),
        ({"score_weights": {"gulf_relevance": 2}}, "score_weights must have exactly"),
        (
            {"score_weights": {"gulf_relevance": 9, "impact": 1, "novelty": 1, "simplicity": 1}},
            "from 0 to 5",
        ),
        ({"max_non_gulf_picks": 5}, "max_non_gulf_picks"),
        ({"keep_keywords": {"ar": ["x"], "en": ["re:(unclosed"]}}, "bad regex"),
        ({"keep_keywords": {"ar": ["x"], "fr": ["y"]}}, "only 'ar' and 'en'"),
        ({"impact_defintion": "typo"}, "unknown fields (typo?): impact_defintion"),
        ({"audience": {"ar": "x"}}, "audience needs one line for: en"),
        ({"primary_country": "EG"}, "primary_country EG must be one of countries_in_scope"),
        ({"primary_country": "Saudi"}, "primary_country must be a 2-letter code"),
        ({"topic_types": ["recall"]}, "topic_types must include 'other'"),
        ({"topic_types": ["Recall", "other"]}, "lowercase_with_underscores: Recall"),
        ({"topic_types": []}, "topic_types must be a non-empty list"),
    ],
)
def test_validation_errors(tmp_path: Path, change: dict, expected: str) -> None:
    write_pack(tmp_path, "demo", {**valid_raw(), **change})
    with pytest.raises(SectorError, match=re.escape(expected)):
        load_sector("demo", tmp_path, tmp_path)


def test_missing_sources_file(tmp_path: Path) -> None:
    pack = write_pack(tmp_path, "demo", valid_raw())
    (pack / "sources.yaml").unlink()
    with pytest.raises(SectorError, match="missing file: sources.yaml"):
        load_sector("demo", tmp_path, tmp_path)


def test_unknown_sector_names_the_available_ones(tmp_path: Path) -> None:
    write_pack(tmp_path, "demo", valid_raw())
    with pytest.raises(SectorError, match=r"Unknown sector 'finance'.*Available: demo"):
        load_sector("finance", tmp_path, tmp_path)


def test_bad_yaml(tmp_path: Path) -> None:
    write_pack(tmp_path, "demo", "id: [unclosed\n")
    with pytest.raises(SectorError, match="not valid YAML"):
        load_sector("demo", tmp_path, tmp_path)


def test_sources_reject_unknown_fields(tmp_path: Path) -> None:
    f = tmp_path / "sources.yaml"
    f.write_text(
        "- {name: a, url: 'https://a', lang: en, region: gulf, weight: 1, cars_only: true}"
    )
    with pytest.raises(ValueError, match="unknown fields cars_only"):
        load_sources(f)


# ---------- active sector ----------


def test_active_sector_precedence(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """--sector beats SECTOR (env or .env), which beats default.txt."""
    (tmp_path / "default.txt").write_text("alpha\n")
    env_sector = ""
    monkeypatch.setattr(sector_mod, "load_settings", lambda: Settings(sector=env_sector))
    assert active_sector_id(None, tmp_path) == "alpha"
    env_sector = "beta"
    assert active_sector_id(None, tmp_path) == "beta"
    assert active_sector_id("gamma", tmp_path) == "gamma"


def test_sector_setting_read_from_env_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("SECTOR", raising=False)
    env = tmp_path / ".env"
    env.write_text("SECTOR=finance\n")
    assert load_settings(env).sector == "finance"
    monkeypatch.delenv("SECTOR", raising=False)  # load_dotenv set it; leave the env clean


# ---------- new sector ----------


def test_new_sector_copies_template_and_sets_id(tmp_path: Path) -> None:
    shutil.copytree(SECTORS_DIR / TEMPLATE_ID, tmp_path / TEMPLATE_ID)
    files = new_sector("finance", tmp_path)
    names = {p.relative_to(tmp_path / "finance").as_posix() for p in files}
    assert {"sector.yaml", "sources.yaml", "brand.yaml", "memes/.gitkeep"} <= names
    raw = yaml.safe_load((tmp_path / "finance" / "sector.yaml").read_text("utf-8"))
    assert raw["id"] == "finance"
    with pytest.raises(SectorError, match="already exists"):
        new_sector("finance", tmp_path)


@pytest.mark.parametrize("bad", ["Finance", "_x", "a", "with space", "../up"])
def test_new_sector_rejects_bad_ids(tmp_path: Path, bad: str) -> None:
    with pytest.raises(SectorError, match="not a valid id"):
        new_sector(bad, tmp_path)


# ---------- the engine rule ----------

SECTOR_WORDS = re.compile(
    r"\b(cars?|vehicles?|automotive|motoring|petrol|gasoline|Toyota|Lucid|Ceer|Tesla|trims?)\b"
    r"|سيار|مركب[ةا]|المرور|البنزين",
    re.IGNORECASE,
)


def test_engine_and_shared_prompts_have_no_sector_words() -> None:
    """Rule: no sector-specific words in agent/newsinsimple/ or the shared prompts."""
    engine = REPO_ROOT / "agent" / "newsinsimple"
    files = [*engine.glob("*.py"), *(REPO_ROOT / "agent" / "prompts").glob("*")]
    hits = [
        f"{f.relative_to(REPO_ROOT)}:{n}: {m.group(0)}"
        for f in files
        for n, line in enumerate(f.read_text("utf-8").splitlines(), 1)
        if (m := SECTOR_WORDS.search(line))
    ]
    assert hits == []
