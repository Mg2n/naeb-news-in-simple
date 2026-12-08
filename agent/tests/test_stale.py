"""Stale, repeated and evergreen stories, and the headline and meme comparison."""

from __future__ import annotations

import json
import sqlite3
from datetime import UTC, date, datetime
from typing import Any

import pytest

from newsinsimple import rank
from newsinsimple.checks import (
    CROSSLANG_SCHEMA,
    LinkStatus,
    StoryDraft,
    Written,
    intro_check,
    old_event_dates,
    run_checks,
)
from newsinsimple.db import connect
from newsinsimple.fulltext import FullText, page_date
from newsinsimple.ollama import load_prompt
from newsinsimple.rank import (
    EVERGREEN,
    Article,
    Published,
    Ranked,
    RepeatCheck,
    fetch_leads,
    load_published,
    parse_scores,
    pick_top,
    stale_reason,
)
from newsinsimple.sector import Sector

TODAY = date(2026, 12, 10)


def art(id: int, **kw: Any) -> Article:
    values: dict[str, Any] = dict(
        id=id, title=f"Story {id}", summary="", url=f"https://x/{id}", lang="ar", source="S",
        publisher="S", region="saudi", weight=2, coverage=1,
        published_at="2026-12-04T12:00:00+00:00",
    )  # fmt: skip
    values.update(kw)
    return Article(**values)


# ---------- the page's own date ----------


def page(meta: str = "", body: str = "<p>Text</p>") -> str:
    return f"<html><head>{meta}</head><body><article>{body}</article></body></html>"


def test_page_date_comes_from_the_page_metadata() -> None:
    html = page('<meta property="article:published_time" content="2020-07-10T20:01:06+03:00"/>')
    assert page_date(html, "https://maaal.com/news/x", TODAY) == "2020-07-10"


def test_no_or_implausible_page_date_is_none() -> None:
    assert page_date(page(), "https://x/a", TODAY) is None
    future = page('<meta property="article:published_time" content="2027-05-01"/>')
    assert page_date(future, "https://x/a", TODAY) is None
    junk = page('<meta property="article:published_time" content="1999-01-01"/>')
    assert page_date(junk, "https://x/a", TODAY) is None


def test_an_old_page_date_rejects_the_article() -> None:
    week = date(2026, 12, 3)
    assert "before this week's window" in str(stale_reason(art(1, page_date="2020-07-10"), week))
    # Inside the window, but far from the feed's date (the feed re-dated it).
    late_feed = art(2, page_date="2026-12-03", published_at="2026-12-11T00:00:00+00:00")
    assert "more than 7 days from the feed date" in str(stale_reason(late_feed, week))
    assert stale_reason(art(3, page_date="2026-12-03"), week) is None
    assert stale_reason(art(4, page_date=""), week) is None  # no date on the page
    assert stale_reason(art(5), week) is None


@pytest.fixture
def conn(cars: Sector) -> sqlite3.Connection:
    c = connect(cars.db_path)
    c.execute(
        "INSERT INTO articles (id, url, title, week, status, lead) "
        "VALUES (1, 'https://x/1', 'Story 1', '2026-12-13', 'candidate', 'Cached lead.')"
    )
    c.execute(
        "INSERT INTO articles (id, url, title, week, status) "
        "VALUES (2, 'https://x/2', 'Story 2', '2026-12-13', 'candidate')"
    )
    c.commit()
    return c


def test_a_cached_lead_without_a_date_is_downloaded_once_for_the_date(
    conn: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[str] = []

    def fake(url: str, data_dir: Any = None) -> FullText:
        calls.append(url)
        if url.endswith("/1"):
            return FullText(url, "Fresh text " * 50, "2020-07-10", fetched=True)
        return FullText(url, "Story two text " * 50, None, fetched=True)  # no date on page

    monkeypatch.setattr(rank, "_download", fake)
    out = fetch_leads(conn, [art(1), art(2)])
    assert out[0].lead == "Cached lead." and out[0].page_date == "2020-07-10"
    assert out[1].page_date == ""  # looked, none found: not downloaded again
    calls.clear()
    again = fetch_leads(conn, [art(1), art(2)])
    assert calls == [] and again[0].page_date == "2020-07-10"


# ---------- evergreen ----------


def score_reply(**kw: Any) -> dict[str, Any]:
    base = {
        "country": "SA", "new_this_week": True, "gulf_relevance": 5, "impact": 5, "novelty": 5,
        "simplicity": 5, "is_ad": False, "is_minor": False, "topic_type": "other", "reason": "r",
    }  # fmt: skip
    return {**base, **kw}


def test_nothing_new_this_week_means_novelty_1_and_no_pick() -> None:
    guide = parse_scores(score_reply(new_this_week=False))
    assert guide.novelty == 1 and guide.rejected == EVERGREEN
    news = parse_scores(score_reply(gulf_relevance=3))
    picks = pick_top([Ranked(art(1), guide), Ranked(art(2), news)], n=1)
    assert [p.article.id for p in picks] == [2]


def test_the_scoring_prompt_asks_about_the_last_7_days(cars: Sector) -> None:
    tpl = load_prompt("rank.txt", cars)
    window = rank.window_text(datetime(2026, 12, 3, 21), datetime(2026, 12, 10, 21))
    assert window == "3 December 2026 to 10 December 2026"
    prompt = rank.score_prompt(tpl, art(1), window=window)
    assert "Did something new happen in the last 7 days (3 December 2026 to 10 December" in prompt
    assert "nothing new happened in the last 7 days" in load_prompt("triage.txt", cars)


# ---------- already published ----------


def published(n: int = 1, **kw: Any) -> Published:
    values: dict[str, Any] = dict(
        slug="2026-12-06", number=1, position=n, article_id=100 + n, url=f"https://old/{n}",
        headline=f"Old story {n}", body="Hyundai recalls 3,700 cars over a seatbelt fault.",
    )  # fmt: skip
    values.update(kw)
    return Published(**values)


class Answers:
    def __init__(self, *replies: dict[str, Any]) -> None:
        self.replies, self.prompts = list(replies), []

    def generate_json(self, prompt: str, schema: dict[str, Any]) -> str:
        self.prompts.append(prompt)
        return json.dumps(self.replies.pop(0))


def test_the_same_article_or_link_is_a_repeat_without_asking(cars: Sector) -> None:
    llm = Answers()
    check = RepeatCheck(llm, load_prompt("already_published.txt", cars), [published(1)])
    assert "the same article as issue 1" in str(check(art(101)))
    assert "the same article" in str(check(art(7, url="https://old/1")))
    assert llm.prompts == []


def test_a_repeat_is_skipped_unless_it_has_a_new_development(cars: Sector) -> None:
    tpl = load_prompt("already_published.txt", cars)
    llm = Answers(
        {"same_as": 1, "new_development": False, "whats_new": ""},
        {"same_as": 1, "new_development": True, "whats_new": "The recall now covers 9,000 cars."},
        {"same_as": 0, "new_development": False, "whats_new": ""},
    )
    check = RepeatCheck(llm, tpl, [published(1), published(2)])
    assert check(art(1)) == "same event as issue 1 (2026-12-06) story 1: Old story 1"
    assert check(art(2)) is None
    assert check.notes[2] == (
        "new development since issue 1 (2026-12-06) story 1: Old story 1: "
        "The recall now covers 9,000 cars."
    )
    assert check(art(3)) is None and 3 not in check.notes
    assert check(art(1)) is not None and len(llm.prompts) == 3  # answers kept for the run
    assert "[1] 2026-12-06: Old story 1." in llm.prompts[0]


def test_pick_top_skips_a_repeat_and_takes_the_next_story() -> None:
    s = parse_scores(score_reply())
    picks = pick_top(
        [Ranked(art(1), s), Ranked(art(2), s), Ranked(art(3), s)],
        n=2,
        repeat=lambda a: "same event as issue 1" if a.id == 1 else None,
    )
    assert [p.article.id for p in picks] == [2, 3]


def test_no_earlier_issue_means_no_model_call(cars: Sector) -> None:
    llm = Answers()
    assert RepeatCheck(llm, load_prompt("already_published.txt", cars), [])(art(1)) is None
    assert llm.prompts == []


def test_published_stories_come_from_the_last_8_issues(cars: Sector) -> None:
    c = connect(cars.db_path)
    for n in range(1, 11):
        slug = date.fromordinal(date(2026, 1, 4).toordinal() + 7 * n).isoformat()
        c.execute("INSERT INTO issues (id, number, slug) VALUES (?, ?, ?)", (n, n, slug))
        c.execute(
            "INSERT INTO stories (issue_id, position, headline_en, body_en, source_url) "
            "VALUES (?, 1, ?, 'b', ?)",
            (n, f"Issue {n} story", f"https://s/{n}"),
        )
    c.commit()
    got = load_published(c, "2026-03-15")  # issue 10's Sunday: issues 2 to 9 before it
    assert [p.number for p in got] == [9, 8, 7, 6, 5, 4, 3, 2]
    assert got[0].label == "issue 9 (2026-03-08) story 1: Issue 9 story"


# ---------- a story dated long ago ----------

NOW = datetime(2026, 12, 10, 21, tzinfo=UTC)


@pytest.mark.parametrize(
    ("text", "found"),
    [
        ("أعلنت أرامكو أسعار البنزين لشهر يوليو 2020، حيث", ["يوليو 2020"]),
        ("Aramco set July 2020 prices.", ["July 2020"]),
        ("بدأ التطبيق في سبتمبر من عام 2025", ["سبتمبر 2025"]),
        ("تموز 2021", ["تموز 2021"]),
        ("الأسعار لشهر أكتوبر 2026", []),  # ended 41 days before: recent enough
        ("موديلات 2024 و2025", []),  # model years, not an event date
        ("The rule starts in January 2027.", []),
    ],
)
def test_old_event_dates(text: str, found: list[str]) -> None:
    assert old_event_dates(text, NOW) == found


def draft(pos: int, ar_body: str, en_body: str) -> StoryDraft:
    return StoryDraft(
        position=pos, article_id=pos, title=f"t{pos}", article_text=f"{ar_body} {en_body}",
        text_source="full", published_at="2026-12-08T00:00:00+00:00",
        source_url=f"https://example.com/{pos}", ar=Written("عنوان", ar_body, "مصدر"),
        en=Written("Headline", en_body, "Source"), source_domain="example.com",
    )  # fmt: skip


def test_a_story_dated_to_july_2020_fails() -> None:
    old = draft(1, "أعلنت أرامكو أسعار البنزين لشهر يوليو 2020.", "Aramco set July 2020 prices.")
    rep = run_checks([old], NOW, status_of=lambda u: LinkStatus(200, u))
    fails = [(f.check, f.lang) for f in rep.failures if f.check == "event date"]
    assert fails == [("event date", "ar"), ("event date", "en")]
    assert "يوليو 2020" in next(f.message for f in rep.failures if f.check == "event date")


# ---------- headlines and the meme in the Arabic-English comparison ----------


def test_the_comparison_knows_a_change_of_direction_and_reads_headlines(cars: Sector) -> None:
    tpl = load_prompt("crosslang.txt", cars)
    assert "the headlines as well as the bodies" in tpl
    assert "تخفض lowers" in tpl and "keeps steady" in tpl
    aspect = CROSSLANG_SCHEMA["properties"]["mismatches"]["items"]["properties"]["aspect"]
    assert "change" in aspect["enum"]


def test_the_intro_comparison_includes_the_meme(cars: Sector) -> None:
    llm = Answers(
        {"claims": []},
        {"claims": []},
        {"mismatches": [{"aspect": "change", "ar": "الأسعار انخفضت", "en": "Prices stayed",
                         "article": "x", "correct": "ar", "why": "down vs unchanged"}]},
    )  # fmt: skip
    result = intro_check(
        llm,
        load_prompt("factcheck.txt", cars),
        load_prompt("crosslang.txt", cars),
        [draft(1, "خبر", "News")],
        {"ar": "مقدمة", "en": "Intro"},
        {"ar": "الأسعار انخفضت / مفاجأة", "en": "Prices stayed / No surprise"},
    )
    assert "Arabic headline: الأسعار انخفضت / مفاجأة" in llm.prompts[2]
    assert "Prices stayed / No surprise" not in llm.prompts[1]  # the joke is not factchecked
    assert result.mismatches and result.mismatches[0].aspect == "change"


def test_a_page_without_article_text_gives_no_date() -> None:
    from newsinsimple.fulltext import download

    meta = '<meta property="article:published_time" content="2019-03-01"/>'

    class Client:
        def __init__(self, body: str) -> None:
            self.body = body

        def get(self, url: str, **kw: Any) -> Any:
            import httpx

            return httpx.Response(200, text=self.body, request=httpx.Request("GET", url))

    shell = download("https://www.spa.gov.sa/N1", Client(page(meta)))  # type: ignore[arg-type]
    assert shell.fetched and shell.text is None and shell.page_date is None
    long = "<p>" + "خبر عن السيارات في الرياض. " * 40 + "</p>"
    real = download("https://maaal.com/n/1", Client(page(meta, long)))  # type: ignore[arg-type]
    assert real.text and real.page_date == "2019-03-01"


# ---------- reminders are not news (the sector's change words) ----------


def traffic(**kw: Any) -> rank.Scores:
    return parse_scores(score_reply(topic_type="regulation_traffic", **kw), ["regulation_traffic",
                        "recall", "other"])  # fmt: skip


@pytest.mark.parametrize(
    ("text", "reminder"),
    [
        ("يفرض المرور السعودي غرامة تصل إلى 900 ريال وفقًا للأنظمة المعمول بها.", True),
        ("Traffic police warn drivers: news about fines of up to 900 riyals.", True),  # news
        ("غرامات جديدة تصل إلى 900 ريال على المركبات الملوثة.", False),
        ("يبدأ تطبيق النظام اعتباراً من 19 ديسمبر.", False),  # tanween folded
        ("The amended law takes effect on 19 December.", False),
        ("The rules are effective from today.", False),
    ],
)
def test_a_traffic_rule_without_a_change_word_is_a_reminder(
    cars: Sector, text: str, reminder: bool
) -> None:
    s = rank.mark_reminder(traffic(), text, cars)
    assert s.reminder is reminder
    if reminder:
        assert s.novelty == 1 and s.rejected == rank.REMINDER
        assert "[reminder, not news: no change word in the article]" in s.reason
    else:
        assert s.novelty == 5 and s.rejected is None


def test_the_reminder_rule_only_applies_to_the_packs_types(cars: Sector, gardening: Sector) -> None:
    recall = parse_scores(score_reply(topic_type="recall"), ["recall", "other"])
    assert rank.mark_reminder(recall, "Hyundai recalls 3,700 cars.", cars) is recall
    assert cars.reminder_topic_types == ("regulation_traffic",)
    assert "اعتبارًا من" in cars.change_words.ar and "effective" in cars.change_words.en
    assert gardening.reminder_topic_types == ()  # optional: no rule without the fields
    assert rank.mark_reminder(traffic(), "an old rule", gardening).reminder is False


def test_reminder_fields_are_validated() -> None:
    from newsinsimple.sector import validate

    base = {"topic_types": ["recall", "other"]}
    assert "reminder_topic_types: not in topic_types: fines" in validate(
        {**base, "reminder_topic_types": ["fines"], "change_words": {"en": ["new"]}}, "x"
    )
    assert "reminder_topic_types needs change_words (ar or en)" in validate(
        {**base, "reminder_topic_types": ["recall"]}, "x"
    )
    assert "change_words must have only 'ar' and 'en' lists" in validate(
        {**base, "change_words": {"fr": ["nouveau"]}}, "x"
    )


def test_cached_scores_from_before_a_new_field_still_load(cars: Sector) -> None:
    c = connect(cars.db_path)
    c.execute("INSERT INTO articles (id, url, title) VALUES (1, 'https://x/1', 't')")
    old = {k: v for k, v in score_reply().items() if k != "new_this_week"}
    old.update(lead_used=True, weights={}, total=0, cache_key="k")
    c.execute(
        "INSERT INTO score_cache (article_id, cache_key, scores_json) VALUES (1, 'k', ?)",
        (json.dumps(old),),
    )
    s = rank.cached_scores(c, 1, "k", cars.score_weights)
    assert s is not None and s.new_this_week is True and s.reminder is False
