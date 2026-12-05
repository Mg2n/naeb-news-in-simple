"""Two sectors' data never mix: each fetch writes to data/<sector>/ only, from its own feeds."""

from datetime import timedelta
from pathlib import Path

import pytest

from newsinsimple import fetch
from newsinsimple.db import connect
from newsinsimple.rank import load_articles
from newsinsimple.sector import Sector
from newsinsimple.sources import FeedItem, Source

HEADLINES = {
    # The same article in both sectors' feeds must stay a separate row in each database.
    "https://garden.example/feed": ["Date palm tree prices fall in Riyadh", "New car prices"],
    "https://hadaeq.example/feed": ["بذور جديدة للحدائق المنزلية"],
}
CAR_HEADLINE = "Toyota recalls Land Cruiser in Saudi Arabia"


def fake_download(sources: list[Source], window: fetch.Window):
    when = window.end - timedelta(hours=1)
    raw = []
    for s in sources:
        titles = HEADLINES.get(s.url, [CAR_HEADLINE, "Date palm tree prices fall in Riyadh"])
        for t in titles:
            link = f"https://news.example/{abs(hash(t))}"
            raw.append((s, FeedItem(t, link, "", when, s.name)))
    return raw, {}


@pytest.fixture(autouse=True)
def no_network(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(fetch, "download_all", fake_download)


def titles(sector: Sector) -> set[str]:
    with connect(sector.db_path) as conn:
        return {r["title"] for r in conn.execute("SELECT title FROM articles")}


def test_each_sector_has_its_own_folder(cars: Sector, gardening: Sector) -> None:
    assert cars.data_dir != gardening.data_dir
    assert cars.db_path.parent.name == "cars"
    assert gardening.db_path.parent.name == "gardening"
    assert cars.output_dir.parent == cars.data_dir


def test_two_sectors_fetch_into_separate_databases(cars: Sector, gardening: Sector) -> None:
    assert fetch.run(None, gardening) == 0
    assert fetch.run(None, cars) == 0

    # Each database holds only what passed that sector's own keyword filter.
    assert titles(gardening) == {
        "Date palm tree prices fall in Riyadh",
        "بذور جديدة للحدائق المنزلية",
    }
    assert titles(cars) == {CAR_HEADLINE}

    # Sources tables hold only each sector's feeds.
    with connect(gardening.db_path) as conn:
        urls = {r["url"] for r in conn.execute("SELECT url FROM sources")}
    assert urls == set(HEADLINES)
    with connect(cars.db_path) as conn:
        assert not {r["url"] for r in conn.execute("SELECT url FROM sources")} & set(HEADLINES)


def test_rerunning_one_sector_leaves_the_other_alone(cars: Sector, gardening: Sector) -> None:
    fetch.run(None, gardening)
    fetch.run(None, cars)
    with connect(gardening.db_path) as conn:
        week = conn.execute("SELECT week FROM articles LIMIT 1").fetchone()["week"]
        before = [tuple(r) for r in conn.execute("SELECT * FROM articles ORDER BY id")]
    fetch.run(None, cars)
    with connect(gardening.db_path) as conn:
        assert [tuple(r) for r in conn.execute("SELECT * FROM articles ORDER BY id")] == before
        assert {a.title for a in load_articles(conn, week)} == titles(gardening)
    with connect(cars.db_path) as conn:
        assert [a.title for a in load_articles(conn, week)] == [CAR_HEADLINE]


def test_no_shared_database_file(cars: Sector, gardening: Sector, tmp_path: Path) -> None:
    fetch.run(None, gardening)
    fetch.run(None, cars)
    dbs = sorted(p.relative_to(tmp_path / "data").as_posix() for p in tmp_path.rglob("*.db"))
    assert dbs == ["cars/pipeline.db", "gardening/pipeline.db"]
