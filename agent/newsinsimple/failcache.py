"""Remember downloads that fail, so a rerun skips them instead of waiting for the same timeout.

Article pages (full text), press-site pages and press images that answer 401/403/404/410/451
(or another 4xx) are skipped for LASTING_DAYS; timeouts, connection errors and 5xx for
TRANSIENT_DAYS. 429 (too many requests) is never remembered. A success forgets the URL.

It sits in the HTTP client (FailCacheTransport), so every GET through that client is covered.
Hosts whose failures are passing (Wikimedia Commons, Google News) are left out. The cache is
data/<sector>/download_failures.db: url, status, first_failed, last_failed, attempts. It is
best-effort: a cache error never stops a download.
"""

from __future__ import annotations

import logging
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx

log = logging.getLogger("failcache")

LASTING_DAYS = 7
TRANSIENT_DAYS = 1
EXEMPT_HOSTS = ("wikimedia.org", "wikipedia.org", "news.google.com")
FILE_NAME = "download_failures.db"

SCHEMA = """CREATE TABLE IF NOT EXISTS download_failures (
    url TEXT PRIMARY KEY,
    status TEXT NOT NULL,
    first_failed TEXT NOT NULL,
    last_failed TEXT NOT NULL,
    attempts INTEGER NOT NULL DEFAULT 1
)"""


class SkippedDownload(httpx.TransportError):
    """Raised instead of downloading a URL that failed recently (an httpx.HTTPError)."""


@dataclass(frozen=True)
class Failure:
    url: str
    status: str
    last_failed: datetime
    retry_at: datetime
    attempts: int


def lasting(status: str) -> bool:
    """A 4xx (not 408/429) will fail again; a timeout or 5xx may not."""
    return status.isdigit() and 400 <= int(status) < 500 and status not in ("408", "429")


def remembered(status: str) -> bool:
    return status != "429"


def _iso(d: datetime) -> str:
    return d.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


@dataclass
class FailCache:
    path: Path
    now: Callable[[], datetime] = field(default=lambda: datetime.now(UTC))

    def _conn(self) -> sqlite3.Connection:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(self.path, timeout=5)
        conn.execute(SCHEMA)
        return conn

    def recent(self, url: str) -> Failure | None:
        """The URL's failure when it is too recent to try again, else None."""
        try:
            with self._conn() as conn:
                row = conn.execute(
                    "SELECT status, last_failed, attempts FROM download_failures WHERE url = ?",
                    (url,),
                ).fetchone()
        except sqlite3.Error as e:
            log.debug("fail cache unreadable: %s", e)
            return None
        if not row:
            return None
        status, last, attempts = row
        when = datetime.fromisoformat(last.replace("Z", "+00:00"))
        retry = when + timedelta(days=LASTING_DAYS if lasting(status) else TRANSIENT_DAYS)
        return Failure(url, status, when, retry, attempts) if self.now() < retry else None

    def failed(self, url: str, status: str) -> None:
        if not remembered(status):
            return
        now = _iso(self.now())
        try:
            with self._conn() as conn:
                conn.execute(
                    """INSERT INTO download_failures (url, status, first_failed, last_failed)
                       VALUES (?, ?, ?, ?)
                       ON CONFLICT(url) DO UPDATE SET status = excluded.status,
                         last_failed = excluded.last_failed, attempts = attempts + 1""",
                    (url, status, now, now),
                )
        except sqlite3.Error as e:
            log.debug("fail cache not written: %s", e)

    def ok(self, url: str) -> None:
        try:
            with self._conn() as conn:
                conn.execute("DELETE FROM download_failures WHERE url = ?", (url,))
        except sqlite3.Error as e:
            log.debug("fail cache not written: %s", e)

    def entries(self) -> list[tuple[str, str, str, int]]:
        """(url, status, last_failed, attempts), newest first."""
        if not self.path.exists():
            return []
        with self._conn() as conn:
            return conn.execute(
                "SELECT url, status, last_failed, attempts FROM download_failures "
                "ORDER BY last_failed DESC"
            ).fetchall()


def for_data_dir(data_dir: Path) -> FailCache:
    return FailCache(data_dir / FILE_NAME)


def exempt(url: httpx.URL) -> bool:
    host = url.host.lower()
    return any(host == h or host.endswith("." + h) for h in EXEMPT_HOSTS)


class FailCacheTransport(httpx.BaseTransport):
    """An httpx transport that skips URLs that failed recently and remembers new failures."""

    def __init__(self, cache: FailCache, inner: httpx.BaseTransport | None = None) -> None:
        self.cache = cache
        self.inner = inner or httpx.HTTPTransport()

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        if request.method != "GET" or exempt(request.url):
            return self.inner.handle_request(request)
        url = str(request.url)
        hit = self.cache.recent(url)
        if hit:
            log.info("skip (failed %s, %s; retry after %s): %s", _iso(hit.last_failed)[:10],
                     hit.status, _iso(hit.retry_at)[:10], url)  # fmt: skip
            raise SkippedDownload(f"skipped: failed {_iso(hit.last_failed)[:10]} ({hit.status})",
                                  request=request)  # fmt: skip
        try:
            response = self.inner.handle_request(request)
        except httpx.TransportError as e:
            self.cache.failed(url, e.__class__.__name__)
            raise
        if response.status_code >= 400:
            self.cache.failed(url, str(response.status_code))
        elif response.status_code < 300:
            self.cache.ok(url)
        return response

    def close(self) -> None:
        self.inner.close()


def cached_client(data_dir: Path | None, **kwargs: object) -> httpx.Client:
    """An httpx.Client that skips recent failures (no cache when data_dir is None)."""
    if data_dir is None:
        return httpx.Client(**kwargs)  # type: ignore[arg-type]
    transport = FailCacheTransport(for_data_dir(data_dir))
    return httpx.Client(transport=transport, **kwargs)  # type: ignore[arg-type]
