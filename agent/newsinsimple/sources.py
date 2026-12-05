"""News feeds from agent/sources.yaml, and downloading one feed."""

from __future__ import annotations

import calendar
import time
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlencode, urlparse, urlunparse

import feedparser
import httpx
import yaml

from newsinsimple.config import REPO_ROOT

SOURCES_FILE = REPO_ROOT / "agent" / "sources.yaml"
LANGS = {"ar", "en"}
REGIONS = {"saudi", "gulf", "global"}
USER_AGENT = "Mozilla/5.0 (compatible; NewsInSimpleBot/0.1; +https://naeb.ai)"
TIMEOUT = 20.0


@dataclass(frozen=True)
class Source:
    name: str
    url: str
    lang: str
    region: str
    weight: int
    active: bool = True
    # General (non-car) outlets: keep only items whose title/summary mention a car keyword.
    cars_only: bool = False

    @property
    def is_google_news(self) -> bool:
        return urlparse(self.url).netloc == "news.google.com"


@dataclass(frozen=True)
class FeedItem:
    title: str
    link: str
    summary: str
    published: datetime | None  # UTC
    publisher: str  # Google News gives the real outlet name; otherwise the source name


def load_sources(path: Path = SOURCES_FILE) -> list[Source]:
    """Read and validate sources.yaml. Raises ValueError on a bad entry."""
    raw = yaml.safe_load(path.read_text(encoding="utf-8")) or []
    sources: list[Source] = []
    seen: set[str] = set()
    for i, entry in enumerate(raw):
        src = Source(**entry)
        where = f"sources.yaml entry {i} ({src.name})"
        if src.lang not in LANGS:
            raise ValueError(f"{where}: lang must be one of {sorted(LANGS)}")
        if src.region not in REGIONS:
            raise ValueError(f"{where}: region must be one of {sorted(REGIONS)}")
        if src.weight not in (1, 2, 3):
            raise ValueError(f"{where}: weight must be 1, 2 or 3")
        if src.url in seen:
            raise ValueError(f"{where}: duplicate url")
        seen.add(src.url)
        sources.append(src)
    return sources


def google_news_window(url: str, start: date, end: date) -> str:
    """Add after:/before: to a Google News search URL so it returns one past week.

    Google treats both bounds as dates; `before:` is exclusive. Any `when:` filter is removed.
    """
    parts = urlparse(url)
    query = parse_qs(parts.query)
    q = " ".join(t for t in query.get("q", [""])[0].split() if not t.startswith("when:"))
    query["q"] = [f"{q} after:{start.isoformat()} before:{end.isoformat()}"]
    return urlunparse(parts._replace(query=urlencode(query, doseq=True)))


def _entry_time(entry: Any) -> datetime | None:
    for key in ("published_parsed", "updated_parsed", "created_parsed"):
        t = entry.get(key)
        if t:
            return datetime.fromtimestamp(calendar.timegm(t), tz=UTC)
    return None


def _publisher(entry: Any, source: Source) -> str:
    src = entry.get("source")
    if source.is_google_news and src and src.get("title"):
        return str(src["title"])
    return source.name


def strip_publisher_suffix(title: str, publisher: str) -> str:
    """Google News titles end in ' - Publisher'. Remove it."""
    suffix = f" - {publisher}"
    return title[: -len(suffix)].strip() if publisher and title.endswith(suffix) else title.strip()


def parse_feed(content: bytes, source: Source) -> list[FeedItem]:
    parsed = feedparser.parse(content)
    items: list[FeedItem] = []
    for e in parsed.entries:
        publisher = _publisher(e, source)
        items.append(
            FeedItem(
                title=strip_publisher_suffix(str(e.get("title", "")), publisher),
                link=str(e.get("link", "")).strip(),
                summary=str(e.get("summary", "")).strip(),
                published=_entry_time(e),
                publisher=publisher,
            )
        )
    return items


RETRY_STATUS = {403, 429, 500, 502, 503, 504}


def download_feed(url: str, client: httpx.Client, retries: int = 2, backoff: float = 3.0) -> bytes:
    """GET a feed. Retries rate limits and server errors with a growing pause."""
    for attempt in range(retries + 1):
        r = client.get(url, timeout=TIMEOUT, follow_redirects=True)
        if r.status_code not in RETRY_STATUS or attempt == retries:
            break
        time.sleep(backoff * (attempt + 1))
    r.raise_for_status()
    return r.content


def make_client() -> httpx.Client:
    return httpx.Client(headers={"User-Agent": USER_AGENT, "Accept-Language": "ar,en;q=0.8"})


def window_for_google(start_utc: datetime, end_utc: datetime) -> tuple[date, date]:
    """Whole-day bounds for Google's after:/before: (a day of slack each side; we filter later)."""
    return (start_utc - timedelta(days=1)).date(), (end_utc + timedelta(days=1)).date()
