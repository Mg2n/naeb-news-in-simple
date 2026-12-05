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
