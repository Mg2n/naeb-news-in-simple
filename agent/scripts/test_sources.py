"""Fetch every feed in a sector's sources.yaml and report item count and newest date.

uv run python scripts/test_sources.py                 # active sector, report only
uv run python scripts/test_sources.py --sector ID     # another sector
uv run python scripts/test_sources.py --write         # also set active: false on feeds with 0
                                                      # items (and true on feeds that work again)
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

from newsinsimple.sector import SectorError, load_active  # noqa: E402
from newsinsimple.sources import (  # noqa: E402
    SOURCES_HEADER,
    Source,
    download_feed,
    load_sources,
    make_client,
    parse_feed,
)


def probe(source: Source) -> tuple[Source, int, datetime | None, str]:
    try:
        with make_client() as client:
            items = parse_feed(download_feed(source.url, client), source)
    except Exception as e:  # noqa: BLE001 - report any failure per feed
        return source, 0, None, f"{e.__class__.__name__}: {str(e)[:60]}"
    dates = [i.published for i in items if i.published]
    return source, len(items), max(dates) if dates else None, ""


def write_yaml(path: Path, sources: list[Source], working: dict[str, bool]) -> None:
    entries = []
    for s in sources:
        d = asdict(s)
        d["active"] = working[s.url]
        if d["active"]:
            del d["active"]
        entries.append(d)
    body = yaml.safe_dump(entries, allow_unicode=True, sort_keys=False, width=200)
    path.write_text(SOURCES_HEADER + "\n" + body.replace("\n- ", "\n\n- "), encoding="utf-8")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--write", action="store_true", help="mark feeds with 0 items inactive")
    ap.add_argument("--sector", help="sector id (default: SECTOR from .env)")
    args = ap.parse_args()
    try:
        sector = load_active(args.sector)
    except SectorError as e:
        print(f"ERROR {e}", file=sys.stderr)
        return 2

    print(f"Sector {sector.id}: {sector.sources_file}")
    sources = load_sources(sector.sources_file)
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
        write_yaml(sector.sources_file, sources, working)
        print(f"Updated {sector.sources_file} ({len(dead)} marked inactive).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
