"""News feeds from a sector's sources.yaml (agent/sectors/<id>/), and downloading one feed."""

from __future__ import annotations

import calendar
import hashlib
import json
import time
from dataclasses import dataclass, fields
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlencode, urlparse, urlunparse

import feedparser
import httpx
import yaml

from newsinsimple.topic import fold_arabic

OUTLETS_FILE = Path(__file__).resolve().parents[1] / "outlets.yaml"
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


SOURCES_HEADER = """\
# News feeds for this sector's fetch step. Checked by `make sector-check` and `make sources`.
# name: display name. url: RSS/Atom feed. lang: ar | en. region: saudi | gulf | global.
# weight: 1-3 (higher wins when two feeds carry the same story).
# active: false skips the feed.
# Every item must also pass keep_keywords / drop_keywords in sector.yaml.
"""
SOURCE_FIELDS = {f.name for f in fields(Source)}


def load_sources(path: Path) -> list[Source]:
    """Read and validate a sources.yaml. Raises ValueError on a bad entry."""
    raw = yaml.safe_load(path.read_text(encoding="utf-8")) or []
    sources: list[Source] = []
    seen: set[str] = set()
    for i, entry in enumerate(raw):
        unknown = sorted(set(entry) - SOURCE_FIELDS)
        if unknown:
            raise ValueError(f"{path.name} entry {i}: unknown fields {', '.join(unknown)}")
        src = Source(**entry)
        where = f"{path.name} entry {i} ({src.name})"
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


def make_client(data_dir: Path | None = None) -> httpx.Client:
    """The HTTP client for feeds and articles. With the sector's data_dir, URLs that failed
    recently are skipped (failcache.py)."""
    from newsinsimple.failcache import cached_client

    headers = {"User-Agent": USER_AGENT, "Accept-Language": "ar,en;q=0.8"}
    return cached_client(data_dir, headers=headers)


def window_for_google(start_utc: datetime, end_utc: datetime) -> tuple[date, date]:
    """Whole-day bounds for Google's after:/before: (a day of slack each side; we filter later)."""
    return (start_utc - timedelta(days=1)).date(), (end_utc + timedelta(days=1)).date()


# ---------- outlet countries (agent/outlets.yaml, shared by every sector) ----------


def outlet_key(name: str) -> str:
    return " ".join(fold_arabic(name).lower().split())


DOMAINS_KEY = "domains"  # outlets.yaml section with display names by web domain


def _outlets_raw(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    if not isinstance(raw, dict):
        raise ValueError(f"{path.name} must be a mapping")
    return raw


def load_outlets(path: Path = OUTLETS_FILE) -> dict[str, str]:
    """{folded outlet name: 2-letter country code}. Raises ValueError on a bad file."""
    out: dict[str, str] = {}
    for code, names in _outlets_raw(path).items():
        if code == DOMAINS_KEY:
            continue
        if not (isinstance(code, str) and len(code) == 2 and isinstance(names, list)):
            raise ValueError(f"{path.name}: '{code}' must be a 2-letter code with a list of names")
        for name in names:
            key = outlet_key(str(name))
            if key in out and out[key] != code.upper():
                raise ValueError(f"{path.name}: '{name}' is listed under {out[key]} and {code}")
            out[key] = code.upper()
    return out


def outlets_version(path: Path = OUTLETS_FILE) -> str:
    """Changes when the outlet countries change, so cached scores are redone. The display
    names (domains:) are not part of it: they do not change scores."""
    if not path.exists():
        return "none"
    countries = json.dumps(sorted(load_outlets(path).items()), ensure_ascii=False)
    return hashlib.sha1(countries.encode()).hexdigest()[:8]


@dataclass(frozen=True)
class OutletName:
    domain: str  # the outlets.yaml key it matched
    name_ar: str
    name_en: str


def load_outlet_names(path: Path = OUTLETS_FILE) -> dict[str, OutletName]:
    """{domain: display names} from the domains: section. Raises ValueError on a bad entry."""
    section = _outlets_raw(path).get(DOMAINS_KEY) or {}
    if not isinstance(section, dict):
        raise ValueError(f"{path.name}: {DOMAINS_KEY} must map a domain to name_ar and name_en")
    out: dict[str, OutletName] = {}
    for domain, names in section.items():
        ar = str((names or {}).get("name_ar", "")).strip() if isinstance(names, dict) else ""
        en = str((names or {}).get("name_en", "")).strip() if isinstance(names, dict) else ""
        if not ar or not en:
            raise ValueError(f"{path.name}: {DOMAINS_KEY}.{domain} needs name_ar and name_en")
        key = bare_domain(str(domain))
        out[key] = OutletName(key, ar, en)
    return out


def bare_domain(url_or_domain: str) -> str:
    """'https://www.Example.com/a' -> 'example.com'."""
    text = url_or_domain.strip()
    host = urlparse(text).netloc if "//" in text else text.split("/")[0]
    host = host.lower().split(":")[0]
    return host.removeprefix("www.")


def outlet_for_url(url: str, names: dict[str, OutletName]) -> OutletName | None:
    """The outlet whose domain is the link's domain or a parent of it (english.aawsat.com
    matches aawsat.com)."""
    host = bare_domain(url)
    parts = host.split(".")
    for i in range(len(parts) - 1):
        hit = names.get(".".join(parts[i:]))
        if hit:
            return hit
    return None
