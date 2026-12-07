"""Downloads that keep failing are skipped on a rerun until their retry date."""

from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest

from newsinsimple import photos, rank
from newsinsimple.failcache import (
    LASTING_DAYS,
    FailCache,
    FailCacheTransport,
    SkippedDownload,
    for_data_dir,
)
from newsinsimple.fulltext import download

T0 = datetime(2026, 12, 7, 18, 0, tzinfo=UTC)


class Clock:
    def __init__(self) -> None:
        self.t = T0

    def __call__(self) -> datetime:
        return self.t


def client_for(tmp_path: Path, handler, clock: Clock) -> tuple[httpx.Client, list[str]]:
    seen: list[str] = []

    def record(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        return handler(request)

    cache = FailCache(tmp_path / "download_failures.db", now=clock)
    transport = FailCacheTransport(cache, httpx.MockTransport(record))
    return httpx.Client(transport=transport), seen


def test_a_403_is_skipped_for_a_week_then_tried_again(tmp_path: Path) -> None:
    clock = Clock()
    client, seen = client_for(tmp_path, lambda r: httpx.Response(403), clock)
    url = "https://news.example/a"
    assert client.get(url).status_code == 403
    with pytest.raises(SkippedDownload, match=r"failed 2026-12-07 \(403\)"):
        client.get(url)
    assert seen == [url]  # the second call never went out
    clock.t = T0 + timedelta(days=LASTING_DAYS, minutes=1)
    assert client.get(url).status_code == 403 and len(seen) == 2
    [(u, status, _, attempts)] = FailCache(tmp_path / "download_failures.db").entries()
    assert (u, status, attempts) == (url, "403", 2)


def test_a_timeout_is_skipped_for_a_day_and_a_success_forgets_it(tmp_path: Path) -> None:
    clock = Clock()
    state = {"down": True}

    def handler(request: httpx.Request) -> httpx.Response:
        if state["down"]:
            raise httpx.ReadTimeout("slow", request=request)
        return httpx.Response(200, text="ok")

    client, seen = client_for(tmp_path, handler, clock)
    url = "https://slow.example/b"
    with pytest.raises(httpx.ReadTimeout):
        client.get(url)
    with pytest.raises(SkippedDownload):
        client.get(url)
    clock.t = T0 + timedelta(hours=25)
    state["down"] = False
    assert client.get(url).text == "ok"
    assert FailCache(tmp_path / "download_failures.db").entries() == []
    assert len(seen) == 2


def test_429_and_wikimedia_are_never_remembered(tmp_path: Path) -> None:
    client, seen = client_for(tmp_path, lambda r: httpx.Response(429), Clock())
    for url in ("https://busy.example/c", "https://upload.wikimedia.org/x.jpg"):
        client.get(url)
        client.get(url)
    client2, _ = client_for(tmp_path, lambda r: httpx.Response(503), Clock())
    client2.get("https://commons.wikimedia.org/w/api.php")
    client2.get("https://commons.wikimedia.org/w/api.php")
    assert len(seen) == 4 and FailCache(tmp_path / "download_failures.db").entries() == []


def test_full_text_download_skips_a_known_failure(tmp_path: Path) -> None:
    client, seen = client_for(tmp_path, lambda r: httpx.Response(403), Clock())
    url = "https://paywall.example/story"
    assert download(url, client).text is None
    assert download(url, client).text is None  # skipped: an HTTPError, handled the same way
    assert seen == [url]


def test_rank_and_photos_use_the_sector_cache(tmp_path: Path) -> None:
    import sqlite3

    db = tmp_path / "cars" / "pipeline.db"
    db.parent.mkdir()
    conn = sqlite3.connect(db)
    assert rank.data_dir_of(conn) == db.parent
    assert for_data_dir(db.parent).path == db.parent / "download_failures.db"
    assert rank.data_dir_of(sqlite3.connect(":memory:")) is None
    client = photos.cached_client(tmp_path, headers={"User-Agent": "x"})
    assert isinstance(client._transport, FailCacheTransport)
