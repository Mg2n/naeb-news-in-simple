"""Shared fixtures: the real cars pack and a tiny fake second sector, both with data in tmp."""

from pathlib import Path

import pytest

from newsinsimple.sector import SECTORS_DIR, Sector, load_sector

FIXTURE_SECTORS = Path(__file__).parent / "fixtures" / "sectors"


@pytest.fixture
def cars(tmp_path: Path) -> Sector:
    return load_sector("cars", SECTORS_DIR, tmp_path / "data")


@pytest.fixture
def gardening(tmp_path: Path) -> Sector:
    return load_sector("gardening", FIXTURE_SECTORS, tmp_path / "data")


@pytest.fixture(autouse=True)
def ready_opened(monkeypatch: pytest.MonkeyPatch) -> list[Path]:
    """Never open Finder or a Markdown app from a test: record what an export would open."""
    from newsinsimple import kit

    opened: list[Path] = []
    monkeypatch.setattr(kit, "open_ready", lambda folder, run=None: opened.append(folder))
    monkeypatch.setattr(
        kit, "open_after_export", lambda folder, slug, run=None: opened.append(folder)
    )
    return opened
