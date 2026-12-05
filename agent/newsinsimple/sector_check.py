"""`make sector-check ID=<id>`: check a sector pack before it goes live.

1. Validates sector.yaml (every problem listed at once).
2. Downloads every feed in sources.yaml once and reports items, newest date and how many
   items of the last 7 days pass the keyword filter.
3. Runs the fetch filters on the active feeds (a dry run: nothing is saved) and shows how many
   candidates are left, with samples of what the keyword filter kept and dropped.

    python -m newsinsimple.sector_check --sector ID
"""

from __future__ import annotations

import argparse
import logging
import sys
from collections import Counter
from datetime import UTC, datetime
from zoneinfo import ZoneInfo

from newsinsimple.config import load_settings
from newsinsimple.fetch import dedupe, filter_items, week_window
from newsinsimple.fetch import download_all as download_feeds
from newsinsimple.sector import SectorError, load_active, print_summary
from newsinsimple.sources import load_sources
from newsinsimple.topic import DROP_REASON, KEEP_REASON, TopicFilter

MIN_FEEDS = 30  # working feeds a sector should have
MIN_CANDIDATES = 50  # candidates a week that should pass the keyword filter
SAMPLES = 8


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    ap.add_argument("--sector", help="sector id (default: SECTOR from .env)")
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(name)s: %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)

    print("== 1. sector.yaml")
    try:
        sector = load_active(args.sector)
    except SectorError as e:
        print(f"FAIL {e}")
        return 2
    print_summary(sector)

    print("\n== 2. Feeds (sources.yaml)")
    try:
        sources = load_sources(sector.sources_file)
    except (ValueError, TypeError) as e:
        print(f"FAIL {sector.sources_file}: {e}")
        return 2
    if not sources:
        print(f"FAIL {sector.sources_file} has no feeds yet")
        return 1

    tz = ZoneInfo(load_settings().timezone)
    window = week_window(None, datetime.now(tz), tz)
    topic = TopicFilter.for_sector(sector)
    print(f"Downloading {len(sources)} feeds (Google News ones one at a time)...", flush=True)
    raw, errors = download_feeds(sources, window)

    items_by_feed: Counter[str] = Counter(src.name for src, _ in raw)
    newest: dict[str, datetime] = {}
    for src, fi in raw:
        if fi.published and (src.name not in newest or fi.published > newest[src.name]):
            newest[src.name] = fi.published
    kept_all, _ = filter_items(raw, window, topic)
    pass_by_feed = Counter(i.source.name for i in kept_all)

    now = datetime.now(UTC)
    print(f"{'feed':<44} {'lang':<4} {'region':<6} {'items':>5} {'pass':>5}  newest")
    for s in sources:
        n = items_by_feed[s.name]
        when = (
            f"{newest[s.name]:%Y-%m-%d} ({(now - newest[s.name]).days}d ago)"
            if s.name in newest
            else errors.get(s.name, "-")[:50]
        )
        flag = "" if s.active else "  (inactive)"
        flag += "  <- 0 items" if n == 0 else ("  <- none pass" if not pass_by_feed[s.name] else "")
        print(
            f"{s.name[:44]:<44} {s.lang:<4} {s.region:<6} {n:>5} {pass_by_feed[s.name]:>5}  "
            f"{when}{flag}"
        )
    working = sum(1 for s in sources if items_by_feed[s.name])

    print("\n== 3. Dry-run fetch on active feeds (last 7 days, nothing saved)")
    active = {s.url for s in sources if s.active}
    raw_active = [(src, fi) for src, fi in raw if src.url in active]
    kept, dropped = filter_items(raw_active, window, topic)
    unique, duped = dedupe(kept)
    print(
        f"IN   {len(raw_active):5d} items from {sum(1 for s in sources if s.active)} active feeds"
    )
    for reason, n in (dropped + duped).most_common():
        print(f"DROP {n:5d}  {reason}")
    print(f"OUT  {len(unique):5d} candidates pass the keyword filter")

    drop_hits = [
        (src.name, fi.title, topic.matched_drop(fi.title))
        for src, fi in raw_active
        if window.start <= (fi.published or window.start) <= window.end
        and topic.reason(fi.title, fi.summary) == DROP_REASON
    ]
    no_keep = [
        (src.name, fi.title)
        for src, fi in raw_active
        if fi.published
        and window.start <= fi.published <= window.end
        and topic.reason(fi.title, fi.summary) == KEEP_REASON
    ]
    _samples("Kept (sample)", [f"{i.source.name}: {i.title}" for i in unique])
    _samples(
        f"Dropped by a drop keyword ({len(drop_hits)})",
        [f"[{m}] {t}  ({n})" for n, t, m in drop_hits],
    )
    _samples(f"Dropped, no keep keyword ({len(no_keep)})", [f"{t}  ({n})" for n, t in no_keep])

    print("\n== Result")
    ok_feeds = working >= MIN_FEEDS
    ok_cands = len(unique) >= MIN_CANDIDATES
    print(
        f"{'OK  ' if ok_feeds else 'WARN'}  {working}/{len(sources)} feeds returned items "
        f"(target {MIN_FEEDS}+)"
    )
    print(
        f"{'OK  ' if ok_cands else 'WARN'}  {len(unique)} candidates this week pass the keyword "
        f"filter (target {MIN_CANDIDATES}+)"
    )
    return 0 if working else 1


def _samples(title: str, lines: list[str]) -> None:
    print(f"\n{title}:")
    for line in lines[:SAMPLES]:
        print(f"  - {line[:120]}")
    if not lines:
        print("  (none)")


if __name__ == "__main__":
    sys.exit(main())
