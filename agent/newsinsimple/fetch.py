"""Fetch step: pull all active feeds, keep the last 7 days, dedupe, save candidates.

python -m newsinsimple.fetch                  # this week (window ends now)
python -m newsinsimple.fetch --week 2026-11-29  # a past issue (its Sunday send date)
"""

from __future__ import annotations

import argparse
import html
import logging
import re
import sqlite3
import sys
import time as clock
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace
from datetime import date, datetime, time, timedelta
from difflib import SequenceMatcher
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse
from zoneinfo import ZoneInfo

from newsinsimple.config import load_settings
from newsinsimple.db import connect
from newsinsimple.sources import (
    FeedItem,
    Source,
    download_feed,
    google_news_window,
    load_sources,
    make_client,
    parse_feed,
    window_for_google,
)

log = logging.getLogger("fetch")

WINDOW = timedelta(days=7)
TITLE_SIMILARITY = 0.8
REGION_RANK = {"saudi": 2, "gulf": 1, "global": 0}
TRACKING_PARAMS = re.compile(r"^(utm_|fbclid$|gclid$|ocid$|cmpid$|ref$)")

# Used only for sources with cars_only: true (general news outlets).
CAR_WORDS = re.compile(
    r"\b(cars?|autos?|automotive|automakers?|vehicles?|EVs?|electric vehicles?|motoring|"
    r"motorists?|driving licen[cs]es?|traffic|petrol|gasoline|fuel prices?|charging stations?|"
    r"Tesla|Toyota|Hyundai|Kia|Nissan|Lucid|Ceer|BYD|Geely|Mercedes|BMW|Ford|Chery|Jetour|"
    r"recalls?|dealerships?|showroom)\b"
    r"|سيار|مركب[ةا]|المرور|مروري|البنزين|الوقود|محروقات|رخص[ةه] القيادة|الشحن الكهربائي"
    r"|تويوتا|هيونداي|كيا|نيسان|لوسد|تسلا|بي واي دي|جيلي|شيري|جيتور|\bسير\b",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class Window:
    """The 7 days an issue covers. `week` is the issue slug (Sunday send date)."""

    week: str
    start: datetime  # aware, Asia/Riyadh
    end: datetime
    past: bool  # True when --week was given (use Google News after:/before:)


@dataclass(frozen=True)
class Item:
    source: Source
    title: str
    link: str
    summary: str
    published: datetime
    publisher: str
    coverage: int = 1  # how many feed items (incl. duplicates) carried this story


def next_sunday(d: date) -> date:
    return d + timedelta(days=(6 - d.weekday()) % 7)


def week_window(week: str | None, now: datetime, tz: ZoneInfo) -> Window:
    """Default: the 7 days ending now, for the coming Sunday's issue.

    With a week (a Sunday, YYYY-MM-DD): the 7 days ending Thursday 21:00 before it,
    which is when the weekly run happens.
    """
    if week is None:
        end = now.astimezone(tz)
        return Window(next_sunday(end.date()).isoformat(), end - WINDOW, end, past=False)
    d = date.fromisoformat(week)
    if d.weekday() != 6:
        raise ValueError(f"WEEK must be a Sunday (the send date). Next Sunday: {next_sunday(d)}")
    end = datetime.combine(d - timedelta(days=3), time(21, 0), tzinfo=tz)
    return Window(week, end - WINDOW, end, past=True)


# ---------- cleaning and filtering ----------

_TAGS = re.compile(r"<[^>]+>")
_SPACES = re.compile(r"\s+")


def clean_text(s: str) -> str:
    return _SPACES.sub(" ", html.unescape(_TAGS.sub(" ", s))).strip()


def normalize_url(url: str) -> str:
    """Lowercase host, drop tracking params, fragment and trailing slash."""
    p = urlparse(url.strip())
    query = [(k, v) for k, v in parse_qsl(p.query) if not TRACKING_PARAMS.match(k)]
    path = p.path.rstrip("/") or "/"
    netloc = p.netloc.lower().removeprefix("www.")
    return urlunparse((p.scheme.lower(), netloc, path, "", urlencode(query), ""))


_AR_DIACRITICS = re.compile(r"[ؐ-ًؚ-ٰٟـ]")
_PUNCT = re.compile(r"[^\w\s]", re.UNICODE)
_AR_LETTERS = str.maketrans({"أ": "ا", "إ": "ا", "آ": "ا", "ى": "ي", "ة": "ه", "ؤ": "و", "ئ": "ي"})


def normalize_title(title: str) -> str:
    t = _AR_DIACRITICS.sub("", title.lower()).translate(_AR_LETTERS)
    return _SPACES.sub(" ", _PUNCT.sub(" ", t)).strip()


def in_window(published: datetime, window: Window) -> bool:
    return window.start <= published <= window.end


def is_about_cars(title: str, summary: str) -> bool:
    return bool(CAR_WORDS.search(f"{title} {summary}"))


def filter_items(
    raw: list[tuple[Source, FeedItem]], window: Window
) -> tuple[list[Item], Counter[str]]:
    """Drop items with no link, no date, outside the window or (cars_only feeds) off-topic."""
    kept: list[Item] = []
    dropped: Counter[str] = Counter()
    for source, fi in raw:
        if not fi.link:
            dropped["no link"] += 1
        elif fi.published is None:
            dropped["no date"] += 1
        elif fi.published < window.start:
            dropped["older than 7 days"] += 1
        elif fi.published > window.end:
            dropped["after the window"] += 1
        elif not fi.title:
            dropped["no title"] += 1
        elif source.cars_only and not is_about_cars(fi.title, fi.summary):
            dropped["not about cars (general outlet)"] += 1
        else:
            summary = clean_text(fi.summary)
            if source.is_google_news:  # Google's summary is just the title again
                summary = ""
            kept.append(
                Item(source, clean_text(fi.title), fi.link, summary, fi.published, fi.publisher)
            )
    return kept, dropped


def _priority(item: Item) -> tuple[int, int, int, float]:
    """Higher sorts first: weight, region, direct feed over Google News, earlier publish."""
    s = item.source
    return (s.weight, REGION_RANK[s.region], int(not s.is_google_news), -item.published.timestamp())


def dedupe(
    items: list[Item], threshold: float = TITLE_SIMILARITY
) -> tuple[list[Item], Counter[str]]:
    """Dedupe by normalized URL, then by title similarity above `threshold`.

    The copy from the higher-weight source is kept; it counts how many copies it absorbed.
    """
    dropped: Counter[str] = Counter()
    kept: list[Item] = []
    norm_titles: list[str] = []
    seen_urls: dict[str, int] = {}
    for item in sorted(items, key=_priority, reverse=True):
        url = normalize_url(item.link)
        if url in seen_urls:
            i = seen_urls[url]
            kept[i] = replace(kept[i], coverage=kept[i].coverage + 1)
            dropped["duplicate url"] += 1
            continue
        title = normalize_title(item.title)
        match = _similar_index(title, norm_titles, threshold)
        if match is not None:
            kept[match] = replace(kept[match], coverage=kept[match].coverage + 1)
            dropped["similar title"] += 1
            continue
        seen_urls[url] = len(kept)
        kept.append(item)
        norm_titles.append(title)
    return kept, dropped


def _similar_index(title: str, others: list[str], threshold: float) -> int | None:
    for i, other in enumerate(others):
        m = SequenceMatcher(None, title, other, autojunk=False)
        if m.real_quick_ratio() > threshold and m.quick_ratio() > threshold:
            if m.ratio() > threshold:
                return i
    return None


# ---------- download and save ----------


def feed_url(source: Source, window: Window) -> str:
    if window.past and source.is_google_news:
        after, before = window_for_google(window.start, window.end)
        return google_news_window(source.url, after, before)
    return source.url


GOOGLE_PAUSE = 1.5  # seconds between Google News requests; parallel requests get HTTP 429


def download_all(
    sources: list[Source], window: Window
) -> tuple[list[tuple[Source, FeedItem]], dict[str, str]]:
    """Fetch every feed. Returns items and {source name: error} for failures.

    Direct feeds run in parallel; Google News feeds run one at a time, in their own thread.
    """
    errors: dict[str, str] = {}

    def one(source: Source) -> list[tuple[Source, FeedItem]]:
        try:
            with make_client() as client:
                items = parse_feed(download_feed(feed_url(source, window), client), source)
        except Exception as e:  # noqa: BLE001 - one bad feed must not stop the run
            errors[source.name] = f"{e.__class__.__name__}: {e}".split("\n")[0][:120]
            return []
        log.debug("%-45s %4d items", source.name, len(items))
        return [(source, fi) for fi in items]

    def google_lane(feeds: list[Source]) -> list[list[tuple[Source, FeedItem]]]:
        out = []
        for i, source in enumerate(feeds):
            if i:
                clock.sleep(GOOGLE_PAUSE)
            out.append(one(source))
        return out

    google = [s for s in sources if s.is_google_news]
    direct = [s for s in sources if not s.is_google_news]
    with ThreadPoolExecutor(max_workers=8) as pool:
        google_job = pool.submit(google_lane, google)
        batches = list(pool.map(one, direct)) + google_job.result()
    return [pair for batch in batches for pair in batch], errors


def sync_sources(conn: sqlite3.Connection, sources: list[Source]) -> dict[str, int]:
    """Mirror sources.yaml into the sources table. Returns {url: id}."""
    for s in sources:
        conn.execute(
            """INSERT INTO sources (name, url, lang, region, weight, active)
               VALUES (?, ?, ?, ?, ?, ?)
               ON CONFLICT(url) DO UPDATE SET name = excluded.name, lang = excluded.lang,
                 region = excluded.region, weight = excluded.weight, active = excluded.active""",
            (s.name, s.url, s.lang, s.region, s.weight, int(s.active)),
        )
    return {r["url"]: r["id"] for r in conn.execute("SELECT id, url FROM sources")}


def save_candidates(
    conn: sqlite3.Connection, items: list[Item], week: str, source_ids: dict[str, int]
) -> None:
    """Replace this week's candidates. Earlier LLM scores are kept (rank reuses them)."""
    conn.execute(
        "UPDATE articles SET status = 'skipped', week = NULL WHERE week = ? AND status IN "
        "('new', 'candidate', 'ranked', 'rejected', 'picked')",
        (week,),
    )
    for it in items:
        conn.execute(
            """INSERT INTO articles (source_id, url, title, summary, published_at, lang,
                 publisher, week, coverage, status)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'candidate')
               ON CONFLICT(url) DO UPDATE SET source_id = excluded.source_id,
                 title = excluded.title, summary = excluded.summary,
                 published_at = excluded.published_at, lang = excluded.lang,
                 publisher = excluded.publisher, week = excluded.week,
                 coverage = excluded.coverage, status = 'candidate'""",
            (
                source_ids[it.source.url],
                it.link,
                it.title,
                it.summary,
                it.published.isoformat(),
                it.source.lang,
                it.publisher,
                week,
                it.coverage,
            ),
        )
    conn.commit()


def run(week: str | None) -> int:
    settings = load_settings()
    tz = ZoneInfo(settings.timezone)
    window = week_window(week, datetime.now(tz), tz)
    all_sources = load_sources()
    sources = [s for s in all_sources if s.active]
    log.info(
        "Issue %s: window %s -> %s (%s)",
        window.week,
        f"{window.start:%Y-%m-%d %H:%M}",
        f"{window.end:%Y-%m-%d %H:%M %Z}",
        "past week via Google News after:/before:" if window.past else "live feeds",
    )
    log.info("Feeds: %d active, %d inactive", len(sources), len(all_sources) - len(sources))

    raw, errors = download_all(sources, window)
    for name, err in errors.items():
        log.warning("Feed failed: %s (%s)", name, err)
    log.info("IN   %5d items from %d feeds", len(raw), len(sources) - len(errors))

    items, dropped = filter_items(raw, window)
    unique, duped = dedupe(items)
    for reason, n in (dropped + duped).most_common():
        log.info("DROP %5d  %s", n, reason)
    log.info("OUT  %5d candidates", len(unique))
    by_lang = Counter(i.source.lang for i in unique)
    by_region = Counter(i.source.region for i in unique)
    log.info(
        "     by lang: %s | by region: %s",
        ", ".join(f"{k} {v}" for k, v in by_lang.items()),
        ", ".join(f"{k} {v}" for k, v in by_region.items()),
    )

    with connect() as conn:
        run_id = conn.execute(
            "INSERT INTO runs (step, week) VALUES ('fetch', ?)", (window.week,)
        ).lastrowid
        save_candidates(conn, unique, window.week, sync_sources(conn, all_sources))
        msg = f"in {len(raw)}, out {len(unique)}; " + ", ".join(
            f"{r} {n}" for r, n in (dropped + duped).most_common()
        )
        conn.execute(
            "UPDATE runs SET status = 'ok', message = ?, "
            "finished_at = strftime('%Y-%m-%dT%H:%M:%SZ', 'now') WHERE id = ?",
            (msg, run_id),
        )
        conn.commit()
    return 0 if unique else 1


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--week", help="issue Sunday, YYYY-MM-DD (default: this week)")
    ap.add_argument("-v", "--verbose", action="store_true", help="per-feed counts")
    args = ap.parse_args(argv)
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
        datefmt="%H:%M:%S",
    )
    logging.getLogger("httpx").setLevel(logging.WARNING)
    try:
        return run(args.week or None)
    except ValueError as e:
        log.error("%s", e)
        return 2


if __name__ == "__main__":
    sys.exit(main())
