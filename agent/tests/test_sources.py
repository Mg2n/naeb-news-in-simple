from pathlib import Path

import pytest

from newsinsimple.sector import SECTORS_DIR
from newsinsimple.sources import Source, load_sources, parse_feed, strip_publisher_suffix

RSS = b"""<?xml version="1.0"?><rss version="2.0"><channel><title>t</title>
<item><title>Lucid opens plant - Arab News</title><link>https://news.google.com/rss/articles/abc</link>
<pubDate>Tue, 01 Dec 2026 10:00:00 GMT</pubDate>
<source url="https://arabnews.com">Arab News</source></item>
<item><title>No date</title><link>https://x/2</link></item>
</channel></rss>"""


def test_cars_sources_file_is_valid_and_big_enough() -> None:
    sources = load_sources(SECTORS_DIR / "cars" / "sources.yaml")
    assert len(sources) >= 30
    assert {s.lang for s in sources} == {"ar", "en"}
    assert {s.region for s in sources} == {"saudi", "gulf", "global"}
    assert sum(s.is_google_news for s in sources) >= 6


def test_load_sources_rejects_bad_region(tmp_path: Path) -> None:
    f = tmp_path / "s.yaml"
    f.write_text("- {name: a, url: 'https://a', lang: en, region: mars, weight: 1}\n")
    with pytest.raises(ValueError, match="region"):
        load_sources(f)


def test_parse_google_news_feed_uses_publisher_and_strips_suffix() -> None:
    src = Source("GN", "https://news.google.com/rss/search?q=x", "en", "saudi", 2)
    items = parse_feed(RSS, src)
    assert items[0].title == "Lucid opens plant"
    assert items[0].publisher == "Arab News"
    assert items[0].published is not None and items[0].published.day == 1
    assert items[1].published is None


def test_strip_publisher_suffix_only_when_it_matches() -> None:
    assert strip_publisher_suffix("A - B - Reuters", "Reuters") == "A - B"
    assert strip_publisher_suffix("A - B", "Reuters") == "A - B"


def test_outlet_names_by_domain(tmp_path) -> None:  # type: ignore[no-untyped-def]
    from newsinsimple.sources import bare_domain, load_outlet_names, outlet_for_url

    f = tmp_path / "outlets.yaml"
    f.write_text(
        "SA: [Arab News]\ndomains:\n"
        "  aawsat.com: {name_ar: الشرق الأوسط, name_en: Asharq Al-Awsat}\n",
        encoding="utf-8",
    )
    names = load_outlet_names(f)
    assert outlet_for_url("https://english.aawsat.com/x", names).name_en == "Asharq Al-Awsat"
    assert outlet_for_url("https://www.aawsat.com/x", names).name_ar == "الشرق الأوسط"
    assert outlet_for_url("https://notaawsat.com/x", names) is None
    assert bare_domain("https://WWW.Example.com:443/a") == "example.com"


def test_real_outlets_file_loads_and_names_the_picks() -> None:
    from newsinsimple.sources import load_outlet_names, load_outlets, outlet_for_url

    names = load_outlet_names()
    assert len(load_outlets()) > 50  # the country section still loads without domains:
    assert outlet_for_url("https://www.alkhaleej.ae/2026-11-30/x", names).name_en == "Al Khaleej"
    assert outlet_for_url("https://gulfnews.com/world", names).name_ar == "جلف نيوز"
