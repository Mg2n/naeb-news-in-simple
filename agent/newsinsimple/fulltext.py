"""Download the full text of an article with trafilatura.

Google News items link to news.google.com/rss/articles/<id>, a JavaScript redirect that
trafilatura cannot follow, so those are decoded to the publisher's URL first.
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass
from urllib.parse import urlparse

import httpx
import trafilatura

log = logging.getLogger("fulltext")

MIN_CHARS = 400  # shorter extractions are usually a cookie wall or a teaser
GN_ARTICLE = re.compile(r"/(?:rss/)?articles/([^/?#]+)")
GN_BATCH = "https://news.google.com/_/DotsSplashUi/data/batchexecute"


@dataclass(frozen=True)
class FullText:
    url: str  # the publisher's URL (decoded from Google News when needed)
    text: str | None  # None when extraction failed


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
        return FullText(real, None)
    return FullText(real, text.strip())
