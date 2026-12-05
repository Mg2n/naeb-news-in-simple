"""Fetch every feed in sources.yaml and report item count and newest date.

uv run python scripts/test_sources.py           # report only
uv run python scripts/test_sources.py --write   # also set active: false on feeds with 0 items
                                                # (and active: true on feeds that work again)
"""

from __future__ import annotations

import argparse
import sys
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))  # run from anywhere

from newsinsimple.sources import (  # noqa: E402
    SOURCES_FILE,
    Source,
    download_feed,
    load_sources,
    make_client,
    parse_feed,
)

HEADER = """\
# News feeds for the fetch step. Checked by scripts/test_sources.py (--write marks dead feeds).
# name: display name. url: RSS/Atom feed. lang: ar | en. region: saudi | gulf | global.
# weight: 1-3 (higher wins when two feeds carry the same story).
# cars_only: true for general outlets; fetch keeps only items that mention a car keyword.
# active: false skips the feed.
"""


def probe(source: Source) -> tuple[Source, int, datetime | None, str]:
    try:
        with make_client() as client:
            items = parse_feed(download_feed(source.url, client), source)
    except Exception as e:  # noqa: BLE001 - report any failure per feed
        return source, 0, None, f"{e.__class__.__name__}: {str(e)[:60]}"
    dates = [i.published for i in items if i.published]
    return source, len(items), max(dates) if dates else None, ""


def write_yaml(sources: list[Source], working: dict[str, bool]) -> None:
    entries = []
    for s in sources:
        d = asdict(s)
        d["active"] = working[s.url]
        if not d["cars_only"]:
            del d["cars_only"]
        if d["active"]:
            del d["active"]
        entries.append(d)
    body = yaml.safe_dump(entries, allow_unicode=True, sort_keys=False, width=200)
    SOURCES_FILE.write_text(HEADER + "\n" + body.replace("\n- ", "\n\n- "), encoding="utf-8")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--write", action="store_true", help="mark feeds with 0 items inactive")
    args = ap.parse_args()

    sources = load_sources()
    with ThreadPoolExecutor(max_workers=12) as pool:
        results = list(pool.map(probe, sources))

    now = datetime.now(UTC)
    print(f"{'feed':<42} {'lang':<4} {'region':<6} {'items':>5}  newest")
    working: dict[str, bool] = {}
    for src, count, newest, err in results:
        working[src.url] = count > 0
        if newest:
            age = (now - newest).days
            when = f"{newest:%Y-%m-%d %H:%M}Z ({age}d ago)"
        else:
            when = err or "-"
        flag = "" if count else "  <- 0 items"
        print(f"{src.name[:42]:<42} {src.lang:<4} {src.region:<6} {count:>5}  {when}{flag}")

    dead = [s.name for s in sources if not working[s.url]]
    live = len(sources) - len(dead)
    print(f"\n{live}/{len(sources)} feeds returned items. 0 items: {', '.join(dead) or 'none'}")
    if args.write:
        write_yaml(sources, working)
        print(f"Updated {SOURCES_FILE} ({len(dead)} marked inactive).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
