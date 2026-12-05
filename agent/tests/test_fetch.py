from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from newsinsimple.fetch import (
    Item,
    Window,
    dedupe,
    filter_items,
    normalize_title,
    normalize_url,
    week_window,
)
from newsinsimple.sector import Sector
from newsinsimple.sources import FeedItem, Source, google_news_window
from newsinsimple.topic import TopicFilter

RIYADH = ZoneInfo("Asia/Riyadh")
NOW = datetime(2026, 12, 3, 21, 0, tzinfo=RIYADH)  # a Thursday, 21:00 Riyadh

GULF = Source("Gulf Motors", "https://gulf.example/feed", "en", "gulf", 3)
GLOBAL = Source("Global Cars", "https://global.example/feed", "en", "global", 1)
GENERAL = Source("Daily", "https://daily.example/feed", "en", "saudi", 2)
GOOGLE = Source("GN", "https://news.google.com/rss/search?q=cars+when:7d", "en", "saudi", 2)


def feed_item(title: str = "Toyota recalls Land Cruiser", **kw: object) -> FeedItem:
    values: dict[str, object] = {
        "title": title,
        "link": f"https://x.example/{abs(hash(title))}",
        "summary": "",
        "published": NOW - timedelta(days=1),
        "publisher": "X",
    }
    values.update(kw)
    return FeedItem(**values)  # type: ignore[arg-type]


def item(title: str, source: Source = GULF, link: str | None = None) -> Item:
    return Item(
        source, title, link or f"https://x.example/{abs(hash(title))}", "", NOW, source.name
    )


# ---------- week window and date filtering ----------


def test_default_window_is_last_7_days_for_next_sunday() -> None:
    w = week_window(None, NOW, RIYADH)
    assert w.week == "2026-12-06"
    assert w.end == NOW
    assert w.end - w.start == timedelta(days=7)
    assert not w.past


def test_default_window_on_a_sunday_is_that_sunday() -> None:
    sunday = datetime(2026, 12, 6, 9, 0, tzinfo=RIYADH)
    assert week_window(None, sunday, RIYADH).week == "2026-12-06"


def test_window_uses_riyadh_date_not_utc_date() -> None:
    utc_now = datetime(2026, 12, 6, 22, 30, tzinfo=UTC)  # Sunday in UTC, Monday 01:30 in Riyadh
    w = week_window(None, utc_now, RIYADH)
    assert w.end.utcoffset() == timedelta(hours=3)
    assert w.week == "2026-12-13"


def test_past_week_ends_thursday_21_riyadh() -> None:
    w = week_window("2026-11-29", NOW, RIYADH)
    assert w.past
    assert w.end == datetime(2026, 11, 26, 21, 0, tzinfo=RIYADH)
    assert w.start == datetime(2026, 11, 19, 21, 0, tzinfo=RIYADH)


def test_past_week_must_be_a_sunday() -> None:
    with pytest.raises(ValueError, match="Sunday"):
        week_window("2026-11-27", NOW, RIYADH)


def test_filter_keeps_only_items_inside_window() -> None:
    w = Window("2026-12-06", NOW - timedelta(days=7), NOW, past=False)
    inside = feed_item("Inside", published=NOW - timedelta(days=6, hours=23))
    edge = feed_item("Edge", published=(NOW - timedelta(days=7)).astimezone(UTC))
    old = feed_item("Old", published=NOW - timedelta(days=7, seconds=1))
    future = feed_item("Future", published=NOW + timedelta(minutes=5))
    kept, dropped = filter_items([(GULF, i) for i in (inside, edge, old, future)], w)
    assert [k.title for k in kept] == ["Inside", "Edge"]
    assert dropped == {"older than 7 days": 1, "after the window": 1}


def test_filter_window_compares_across_time_zones() -> None:
    # 2026-11-26 18:30 UTC is 21:30 Riyadh: after a window ending Thursday 21:00 Riyadh.
    w = week_window("2026-11-29", NOW, RIYADH)
    late = feed_item("Late", published=datetime(2026, 11, 26, 18, 30, tzinfo=UTC))
    ok = feed_item("Ok", published=datetime(2026, 11, 26, 17, 59, tzinfo=UTC))
    kept, _ = filter_items([(GULF, late), (GULF, ok)], w)
    assert [k.title for k in kept] == ["Ok"]


def test_filter_drops_items_without_link_or_date() -> None:
    w = Window("2026-12-06", NOW - timedelta(days=7), NOW, past=False)
    raw = [(GULF, feed_item("No link", link="")), (GULF, feed_item("No date", published=None))]
    kept, dropped = filter_items(raw, w)
    assert kept == []
    assert dropped == {"no link": 1, "no date": 1}


def test_keyword_filter_applies_to_every_feed(cars: Sector) -> None:
    w = Window("2026-12-06", NOW - timedelta(days=7), NOW, past=False)
    raw = [
        (GENERAL, feed_item("Saudi stocks close higher")),
        (GENERAL, feed_item("New EV charging stations open in Riyadh")),
        (GENERAL, feed_item("ارتفاع أسعار السيارات المستعملة")),
        (GULF, feed_item("Saudi stocks close higher again")),  # a sector feed is filtered too
        (GULF, feed_item("Lewis Hamilton wins F1 race in Qatar")),
        (GULF, feed_item("Stocks up", summary="<p>Lucid opens plant</p>")),  # summary counts
    ]
    kept, dropped = filter_items(raw, w, TopicFilter.for_sector(cars))
    assert [k.title for k in kept] == [
        "New EV charging stations open in Riyadh",
        "ارتفاع أسعار السيارات المستعملة",
        "Stocks up",
    ]
    assert dropped == {"no keep keyword": 2, "matches a drop keyword": 1}


def test_no_topic_filter_keeps_everything() -> None:
    w = Window("2026-12-06", NOW - timedelta(days=7), NOW, past=False)
    kept, _ = filter_items([(GENERAL, feed_item("Saudi stocks close higher"))], w)
    assert len(kept) == 1


def test_google_news_summary_is_dropped() -> None:
    w = Window("2026-12-06", NOW - timedelta(days=7), NOW, past=False)
    kept, _ = filter_items([(GOOGLE, feed_item(summary="<a href='x'>Same as title</a>"))], w)
    assert kept[0].summary == ""


def test_google_news_window_sets_after_before_and_drops_when() -> None:
    url = google_news_window(GOOGLE.url, *[d.date() for d in (NOW - timedelta(days=8), NOW)])
    assert "after%3A2026-11-25" in url
    assert "before%3A2026-12-03" in url
    assert "when" not in url


# ---------- dedupe ----------


def test_dedupe_by_url_ignores_tracking_and_trailing_slash() -> None:
    a = item("A story", GULF, "https://www.site.com/news/1/?utm_source=x")
    b = item("Totally different words", GLOBAL, "https://site.com/news/1")
    kept, dropped = dedupe([b, a])
    assert len(kept) == 1
    assert kept[0].source is GULF  # higher weight wins
    assert kept[0].coverage == 2
    assert dropped == {"duplicate url": 1}


def test_normalize_url() -> None:
    assert normalize_url("HTTPS://WWW.A.com/x/?b=1&utm_medium=y#top") == "https://a.com/x?b=1"


def test_dedupe_by_similar_title_keeps_higher_weight() -> None:
    low = item("Saudi Arabia raises petrol prices for 2027", GLOBAL)
    high = item("Saudi Arabia raises petrol prices for 2027!", GULF)
    kept, dropped = dedupe([low, high])
    assert [k.source for k in kept] == [GULF]
    assert dropped == {"similar title": 1}


def test_dedupe_keeps_different_titles() -> None:
    kept, _ = dedupe([item("Lucid opens Saudi factory"), item("Toyota recalls Hilux in UAE")])
    assert len(kept) == 2


def test_dedupe_threshold_is_strictly_above_0_8() -> None:
    a, b = "abcdefghij", "abcdefghxy"  # ratio exactly 0.8
    kept, _ = dedupe([item(a), item(b)])
    assert len(kept) == 2
    kept, _ = dedupe([item(a), item(b)], threshold=0.79)
    assert len(kept) == 1


def test_arabic_titles_normalize_hamza_and_diacritics() -> None:
    assert normalize_title("إطلاقُ سيارةٍ جديدة!") == normalize_title("اطلاق سياره جديده")
    a = item("السعودية: إطلاق أول سيارة كهربائية من سير", GLOBAL)
    b = item("السعودية: اطلاق اول سيارة كهربائية من سير", GULF)
    kept, _ = dedupe([a, b])
    assert [k.source for k in kept] == [GULF]
