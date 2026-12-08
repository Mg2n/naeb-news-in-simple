"""Download the full text of an article with trafilatura, and the publish date on its page.

The feed's date can be wrong: an outlet re-publishes an old story and the feed dates it today.
The page's own date (htmldate from the page's metadata and URL; else trafilatura's metadata)
lets the rank step reject it. It is trusted only when the article text came out of the same
page: an app shell or cookie wall (no text) carries the site's date, not the article's.

Google News items link to news.google.com/rss/articles/<id>, a JavaScript redirect that
trafilatura cannot follow, so those are decoded to the publisher's URL first.
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass
from datetime import date, timedelta
from urllib.parse import urlparse

import htmldate
import httpx
import trafilatura

log = logging.getLogger("fulltext")

MIN_CHARS = 400  # shorter extractions are usually a cookie wall or a teaser
GN_ARTICLE = re.compile(r"/(?:rss/)?articles/([^/?#]+)")
GN_BATCH = "https://news.google.com/_/DotsSplashUi/data/batchexecute"
OLDEST_PAGE_DATE = date(2000, 1, 1)  # earlier "dates" are template defaults, not publish dates
_ISO_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")


@dataclass(frozen=True)
class FullText:
    url: str  # the publisher's URL (decoded from Google News when needed)
    text: str | None  # None when extraction failed
    page_date: str | None = None  # publish date on the page, YYYY-MM-DD; None if none found
    fetched: bool = False  # True when the page itself was downloaded (even without text or date)


def page_date(html: str, url: str, today: date | None = None) -> str | None:
    """The original publish date in the page: htmldate from the page's metadata and URL
    (no guessing from the body text), else trafilatura's metadata. None when neither finds a
    plausible date (from 2000 to tomorrow)."""
    today = today or date.today()
    found: str | None = None
    try:
        found = htmldate.find_date(html, original_date=True, extensive_search=False, url=url)
        if not found:
            meta = trafilatura.extract_metadata(html, default_url=url)
            found = meta.date if meta else None
    except Exception as e:  # a malformed page: no date rather than no article
        log.info("No page date for %s (%s)", url, e.__class__.__name__)
        return None
    if not found or not _ISO_DATE.fullmatch(found[:10]):
        return None
    try:
        d = date.fromisoformat(found[:10])
    except ValueError:
        return None
    return d.isoformat() if OLDEST_PAGE_DATE <= d <= today + timedelta(days=1) else None


def decode_google_news(url: str, client: httpx.Client) -> str | None:
    """Publisher URL behind a Google News article link, or None if Google changed the scheme."""
    m = GN_ARTICLE.search(urlparse(url).path)
    if not m:
        return None
    gid = m.group(1)
    try:
        page = client.get(f"https://news.google.com/rss/articles/{gid}", follow_redirects=True)
        sg = re.search(r'data-n-a-sg="([^"]+)"', page.text)
        ts = re.search(r'data-n-a-ts="([^"]+)"', page.text)
        if not sg or not ts:
            return None
        inner = (
            '["garturlreq",[["X","X",["X","X"],null,null,1,1,"US:en",null,1,null,null,null,'
            'null,null,0,1],"X","X",1,[1,1,1],1,1,null,0,0,null,0],'
            f'"{gid}",{ts.group(1)},"{sg.group(1)}"]'
        )
        r = client.post(GN_BATCH, data={"f.req": json.dumps([[["Fbv4je", inner]]])})
        r.raise_for_status()
        rows = json.loads(r.text.split("\n\n")[1])[:-2]
        decoded = json.loads(rows[0][2])[1]
    except (httpx.HTTPError, ValueError, IndexError, TypeError) as e:
        log.warning("Could not decode Google News link (%s)", e.__class__.__name__)
        return None
    return decoded if isinstance(decoded, str) and decoded.startswith("http") else None


def download(url: str, client: httpx.Client) -> FullText:
    real = url
    if urlparse(url).netloc == "news.google.com":
        real = decode_google_news(url, client) or url
    try:
        r = client.get(real, follow_redirects=True, timeout=30)
        r.raise_for_status()
        real = str(r.url)
        text = trafilatura.extract(r.text, url=real, favor_precision=True)
    except httpx.HTTPError as e:
        log.warning("Download failed for %s (%s)", real, e.__class__.__name__)
        return FullText(real, None)
    if not text or len(text) < MIN_CHARS:
        return FullText(real, None, None, fetched=True)
    return FullText(real, text.strip(), page_date(r.text, real), fetched=True)
