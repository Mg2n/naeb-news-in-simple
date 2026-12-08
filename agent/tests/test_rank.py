"""Rank tests. Ollama is mocked: no model needed."""

import json
import re
from collections import deque
from dataclasses import replace
from typing import Any

import pytest

from newsinsimple.db import connect
from newsinsimple.ollama import InvalidReply, ask_json, load_prompt, render
from newsinsimple.rank import (
    SCORE_SCHEMA,
    Article,
    Ranked,
    Scores,
    apply_topic_filter,
    boost_home,
    cached_triage_run,
    cap_out_of_scope,
    outlet_label,
    parse_country,
    parse_scores,
    parse_triage,
    pick_top,
    score_article,
    score_prompt,
    score_schema,
    shortlist,
    triage,
)
from newsinsimple.sector import Sector
from newsinsimple.sources import load_outlets
from newsinsimple.topic import TopicFilter


class FakeLLM:
    """Returns queued replies in order and records prompts."""

    def __init__(self, *replies: str) -> None:
        self.replies = deque(replies)
        self.prompts: list[str] = []

    def generate_json(self, prompt: str, schema: dict[str, Any]) -> str:
        self.prompts.append(prompt)
        return self.replies.popleft()


def reply(**kw: Any) -> str:
    base = {
        "country": "SA",
        "new_this_week": True,
        "gulf_relevance": 3,
        "impact": 3,
        "novelty": 3,
        "simplicity": 3,
        "is_ad": False,
        "is_minor": False,
        "topic_type": "other",
        "reason": "ok",
    }
    return json.dumps({**base, **kw})


def scores(g: int = 3, i: int = 3, n: int = 3, s: int = 3, **kw: Any) -> Scores:
    return Scores(
        g, i, n, s, kw.get("ad", False), kw.get("trim", False), "r",
        kw.get("country", "GLOBAL"), kw.get("topic", "other"),
    )  # fmt: skip


def article(id: int, title: str = "", coverage: int = 1, weight: int = 2) -> Article:
    return Article(
        id, title or f"Story {id}", "", f"https://x/{id}", "en", "S", "S", "gulf", weight,
        coverage, "2026-12-01T00:00:00+00:00",
    )  # fmt: skip


# ---------- score math ----------


def test_total_counts_gulf_relevance_twice() -> None:
    assert scores(5, 1, 1, 1).total == 13
    assert scores(1, 5, 1, 1).total == 9
    assert scores(1, 1, 1, 1).total == 5
    assert scores(5, 5, 5, 5).total == 25


def test_gulf_story_needs_relevance_4_or_more() -> None:
    assert scores(g=4).is_gulf
    assert not scores(g=3).is_gulf


def test_rejected_reasons() -> None:
    assert scores(ad=True).rejected == "ad"
    assert scores(trim=True).rejected == "minor update"
    assert scores().rejected is None


# ---------- parsing and retries ----------


def test_parse_scores_valid() -> None:
    s = parse_scores(json.loads(reply(gulf_relevance=5, reason="  Saudi  fuel price  ")))
    assert s.gulf_relevance == 5
    assert s.reason == "Saudi fuel price"


@pytest.mark.parametrize(
    "bad",
    [{"impact": 6}, {"impact": 0}, {"impact": 2.5}, {"impact": "4"}, {"impact": True}],
)
def test_parse_scores_rejects_bad_numbers(bad: dict[str, Any]) -> None:
    with pytest.raises(InvalidReply):
        parse_scores(json.loads(reply(**bad)))


def test_parse_scores_rejects_missing_field() -> None:
    data = json.loads(reply())
    del data["novelty"]
    with pytest.raises(KeyError):
        parse_scores(data)


def test_score_article_retries_invalid_json_twice(cars: Sector) -> None:
    llm = FakeLLM("not json", '{"gulf_relevance": 9}', reply(impact=5))
    s = score_article(
        llm, load_prompt("rank.txt", cars), article(1, "Saudi petrol prices rise"), cars
    )
    assert s.impact == 5
    assert len(llm.prompts) == 3
    assert "Saudi petrol prices rise" in llm.prompts[0]


def test_score_article_gives_up_after_three_attempts(cars: Sector) -> None:
    llm = FakeLLM("nope", "{", "[]", reply())
    with pytest.raises(InvalidReply):
        score_article(llm, load_prompt("rank.txt", cars), article(1), cars)
    assert len(llm.replies) == 1  # the 4th reply was never requested


def test_ask_json_strips_code_fences_and_think_tags() -> None:
    llm = FakeLLM('<think>hmm</think>\n```json\n{"same": true}\n```')
    assert ask_json(llm, "p", {}, lambda d: d["same"]) is True


def test_score_schema_requires_all_fields() -> None:
    assert set(SCORE_SCHEMA["required"]) == {
        "country", "new_this_week", "gulf_relevance", "impact", "novelty", "simplicity",
        "is_ad", "is_minor", "topic_type", "reason",
    }  # fmt: skip
    assert next(iter(SCORE_SCHEMA["properties"])) == "country"  # decided before gulf_relevance


def test_render_fills_placeholders_and_catches_typos() -> None:
    assert render("{{a}} and {{b}}", a=1, b="x") == "1 and x"
    with pytest.raises(KeyError):
        render("{{missing}}")


# ---------- triage ----------


def test_parse_triage_ignores_unknown_ids() -> None:
    data = {"picks": [{"id": 1, "importance": 4}, {"id": 99, "importance": 5}]}
    assert parse_triage(data, {1, 2}) == {1: 4}


def test_triage_maps_batch_numbers_to_article_ids(cars: Sector) -> None:
    arts = [article(10), article(20), article(30)]
    llm = FakeLLM(json.dumps({"picks": [{"id": 3, "importance": 5}, {"id": 1, "importance": 2}]}))
    assert triage(llm, load_prompt("triage.txt", cars), arts) == {30: 5, 10: 2, 20: 0}
    assert "[2] (S, gulf outlet) Story 20" in llm.prompts[0]


def test_shortlist_orders_by_importance_then_coverage() -> None:
    arts = [article(1, coverage=1), article(2, coverage=5), article(3), article(4)]
    out = shortlist(arts, {1: 4, 2: 4, 3: 5}, limit=2)
    assert [a.id for a in out] == [3, 2]


# ---------- picking ----------


def test_pick_top_by_total_and_skips_rejected() -> None:
    ranked = [
        Ranked(article(1), scores(5, 5, 5, 5, ad=True)),
        Ranked(article(2), scores(5, 4, 4, 4)),
        Ranked(article(3), scores(4, 3, 3, 3)),
        Ranked(article(4), scores(5, 5, 5, 5, trim=True)),
        Ranked(article(5), scores(4, 5, 5, 5)),
        Ranked(article(6), scores(4, 1, 1, 1)),
    ]
    assert [r.article.id for r in pick_top(ranked)] == [5, 2, 3]


def test_pick_top_allows_at_most_two_outside_gulf() -> None:
    ranked = [
        Ranked(article(1), scores(3, 5, 5, 5)),  # outside Gulf, total 21
        Ranked(article(2), scores(3, 5, 5, 5)),
        Ranked(article(3), scores(3, 5, 5, 4)),
        Ranked(article(4), scores(4, 1, 1, 1)),  # Gulf, total 11
    ]
    picks = pick_top(ranked)
    assert [r.article.id for r in picks] == [1, 2, 4]
    assert sum(not r.scores.is_gulf for r in picks) == 2


def test_pick_top_breaks_ties_by_coverage() -> None:
    ranked = [Ranked(article(1, coverage=1), scores()), Ranked(article(2, coverage=4), scores())]
    assert pick_top(ranked, n=1)[0].article.id == 2


def test_pick_top_skips_same_event() -> None:
    ranked = [
        Ranked(article(1, "Lucid opens Saudi plant"), scores(5, 5, 5, 5)),
        Ranked(article(2, "لوسد تفتتح مصنعها في السعودية"), scores(5, 5, 5, 4)),
        Ranked(article(3, "Fuel prices"), scores(5, 4, 4, 4)),
    ]

    def same(a: Article, b: Article) -> bool:
        return {a.id, b.id} == {1, 2}

    assert [r.article.id for r in pick_top(ranked, same, n=2)] == [1, 3]


def test_pick_top_returns_fewer_when_not_enough() -> None:
    assert len(pick_top([Ranked(article(1), scores())])) == 1


# ---------- out-of-scope countries ----------


@pytest.mark.parametrize(
    ("value", "code"),
    [
        ("JO", "JO"),
        ("eg", "EG"),
        ("Jordan", "JO"),
        ("the UAE", "AE"),
        ("UAE", "AE"),
        ("KSA", "SA"),
        ("UK", "GB"),
        ("GLOBAL", "GLOBAL"),
        ("GCC", "GLOBAL"),  # a region: never capped
        ("", "GLOBAL"),
    ],
)
def test_parse_country(value: str, code: str) -> None:
    assert parse_country(value) == code


def test_parse_country_rejects_nonsense() -> None:
    with pytest.raises(InvalidReply):
        parse_country("Middle Earth")


def test_cap_out_of_scope() -> None:
    scope = ("SA", "AE", "KW", "QA", "BH", "OM")
    jordan = cap_out_of_scope(Scores(5, 4, 5, 5, False, False, "fuel", "JO"), scope)
    assert jordan.gulf_relevance == 2
    assert "capped at 2: JO" in jordan.reason
    assert not jordan.is_gulf
    for country in ("SA", "KW", "GLOBAL"):
        s = Scores(5, 4, 5, 5, False, False, "r", country)
        assert cap_out_of_scope(s, scope) == s
    low = Scores(1, 4, 5, 5, False, False, "r", "EG")
    assert cap_out_of_scope(low, scope) == low


def test_arabic_story_about_jordan_scores_low_even_if_model_says_5(cars: Sector) -> None:
    """The Jordanian fuel-price story: even if the model says gulf 5, the cap makes it 2."""
    llm = FakeLLM(reply(country="JO", gulf_relevance=5, impact=4, novelty=5, simplicity=5))
    a = article(92, "تخفيض أسعار البنزين 50 فلساً وتثبيت السولار والكاز والغاز")
    s = score_article(llm, load_prompt("rank.txt", cars), a, cars)
    assert (s.gulf_relevance, s.total, s.is_gulf) == (2, 22, False)  # 2x2 + 4x2 + 5 + 5


def test_egyptian_factory_story_capped(cars: Sector) -> None:
    llm = FakeLLM(reply(country="Egypt", gulf_relevance=5, impact=4, novelty=4, simplicity=5))
    a = article(98, "كاميرا «مبتدا» ترصد مراحل تجميع سيارة «MAGE EV» الكهربائية داخل مصنع النصر")
    s = score_article(llm, load_prompt("rank.txt", cars), a, cars)
    assert s.gulf_relevance == 2
    assert s.country == "EG"


def test_out_of_scope_stories_lose_to_gulf_stories(cars: Sector) -> None:
    tpl = load_prompt("rank.txt", cars)
    jo = score_article(
        FakeLLM(reply(country="JO", gulf_relevance=5, impact=5)), tpl, article(1), cars
    )
    sa = score_article(
        FakeLLM(reply(country="SA", gulf_relevance=4, impact=3)), tpl, article(2), cars
    )
    picks = pick_top([Ranked(article(1), jo), Ranked(article(2), sa)], n=1)
    assert picks[0].article.id == 2


# ---------- sector values in prompts and scores ----------


def test_rank_prompt_is_filled_from_the_sector(cars: Sector) -> None:
    tpl = load_prompt("rank.txt", cars)
    assert "News In Simple" in tpl
    assert "Saudi Arabia (SA), the UAE (AE), Kuwait (KW)" in tpl
    assert "Jordan" in tpl  # countries_out_of_scope_hint
    assert "Notes for car stories" in tpl  # agent/sectors/cars/prompts/rank_notes.txt
    assert "{{sector" not in tpl and "{{countries" not in tpl and "{{impact" not in tpl
    assert "{{title}}" in tpl  # left for each story
    values = {"source": "s", "region": "r", "published": "d", "title": "t", "summary": "x"}
    render(tpl, **values, lead="y", window="1 to 8 December 2026")


RUNTIME_PLACEHOLDERS = {
    *("source", "region", "published", "title", "summary", "lead", "window"),  # rank.txt
    *("max_picks", "headlines"),  # triage.txt (and window)
    *("published", "published_at"),  # already_published.txt (and title, lead)
    *("a", "b"),  # same_story.txt
    "text",  # country_check.txt
}


def test_shared_prompts_have_no_unfilled_sector_placeholders(
    cars: Sector, gardening: Sector
) -> None:
    for sector in (cars, gardening):
        names = ("rank.txt", "triage.txt", "same_story.txt", "country_check.txt",
                 "already_published.txt")  # fmt: skip
        for name in names:
            left = set(re.findall(r"\{\{(\w+)\}\}", load_prompt(name, sector)))
            assert left <= RUNTIME_PLACEHOLDERS, (sector.id, name, left)


def test_second_sector_gets_its_own_words(gardening: Sector) -> None:
    tpl = load_prompt("rank.txt", gardening)
    assert "Gardens In Simple" in tpl and "GARDENING-NOTES" in tpl
    assert "Kuwait" not in tpl  # its scope is SA and AE only


def test_sector_prompt_override_replaces_shared_prompt(gardening: Sector, tmp_path: Any) -> None:
    import shutil

    pack = tmp_path / "pack"
    shutil.copytree(gardening.pack_dir, pack)
    (pack / "prompts" / "same_story.txt").write_text("OVERRIDE {{sector_name_en}} {{a}} {{b}}")
    from dataclasses import replace

    s = replace(gardening, pack_dir=pack)
    assert load_prompt("same_story.txt", s) == "OVERRIDE Gardening {{a}} {{b}}"


def test_sector_weights_change_the_total(gardening: Sector) -> None:
    llm = FakeLLM(reply(country="SA", gulf_relevance=5, impact=2, novelty=1, simplicity=5))
    s = score_article(llm, load_prompt("rank.txt", gardening), article(1), gardening)
    assert s.total == 5 * 1 + 2 * 3 + 1 * 1 + 5 * 0


def test_pick_top_uses_the_sectors_non_gulf_limit() -> None:
    ranked = [Ranked(article(i), scores(3, 5, 5, 5)) for i in (1, 2, 3)]
    assert len(pick_top(ranked, max_outside_gulf=1)) == 1


def test_topic_filter_runs_before_triage(cars: Sector) -> None:
    conn = connect(cars.db_path)
    titles = ["Toyota recalls Hilux", "Gaza ceasefire talks resume"]
    for i, t in enumerate(titles, 1):
        conn.execute(
            "INSERT INTO articles (id, url, title, status) VALUES (?, ?, ?, 'candidate')",
            (i, f"https://x/{i}", t),
        )
    kept = apply_topic_filter(
        conn, [article(1, titles[0]), article(2, titles[1])], TopicFilter.for_sector(cars)
    )
    assert [a.id for a in kept] == [1]
    assert conn.execute("SELECT status FROM articles WHERE id = 2").fetchone()[0] == "skipped"


SEARCH = "https://news.google.com/rss/search?q=%D8%B3%D9%8A%D8%B1%20when%3A7d&hl=ar"


def test_outlet_country_unknown_for_open_google_news_searches() -> None:
    site = "https://news.google.com/rss/search?q=site%3Aarabnews.com%20car"
    a = article(1)
    assert outlet_label(replace(a, feed_url=SEARCH)) == "outlet country unknown"
    assert outlet_label(replace(a, feed_url=site)) == "gulf outlet"
    assert outlet_label(replace(a, feed_url="https://drive.example/feed")) == "gulf outlet"


def test_known_outlets_get_their_country() -> None:
    outlets = load_outlets()
    egypt = replace(article(98), publisher="مبتدا", feed_url=SEARCH)
    jordan = replace(article(92), publisher="صحيفة الأنباط", feed_url=SEARCH)
    saudi = replace(article(1), publisher="عكاظ", feed_url=SEARCH)
    assert outlet_label(egypt, outlets) == "outlet in Egypt (EG)"
    assert outlet_label(jordan, outlets) == "outlet in Jordan (JO)"
    assert outlet_label(saudi, outlets) == "outlet in Saudi Arabia (SA)"
    prompt = score_prompt(
        "{{source}} ({{region}}) {{title}} {{published}} {{summary}}", egypt, outlets
    )
    assert prompt.startswith("مبتدا (outlet in Egypt (EG))")


def test_outlets_file_rejects_a_name_in_two_countries(tmp_path: Any) -> None:
    f = tmp_path / "outlets.yaml"
    f.write_text("EG: [الوطن]\nSA: [الوطن]\n", encoding="utf-8")
    with pytest.raises(ValueError, match="listed under EG and SA"):
        load_outlets(f)


# ---------- topic variety ----------


def test_topic_type_comes_from_the_sector_list(cars: Sector) -> None:
    llm = FakeLLM(reply(topic_type="recall"))
    s = score_article(llm, load_prompt("rank.txt", cars), article(1), cars)
    assert s.topic_type == "recall"
    assert "recall, prices_fuel, launch_new_model" in llm.prompts[0]


def test_unknown_topic_type_becomes_other(cars: Sector) -> None:
    s = parse_scores(json.loads(reply(topic_type="Space Travel")), cars.topic_types)
    assert s.topic_type == "other"
    assert parse_scores(
        json.loads(reply(topic_type="Prices Fuel")), cars.topic_types
    ).topic_type == ("prices_fuel")


def test_score_schema_limits_topic_type_to_the_sector(cars: Sector) -> None:
    enum = score_schema(cars.topic_types)["properties"]["topic_type"]["enum"]
    assert enum == list(cars.topic_types)
    assert "enum" not in SCORE_SCHEMA["properties"]["topic_type"]  # base schema untouched


def test_pick_top_takes_at_most_one_story_per_topic_type() -> None:
    ranked = [
        Ranked(article(1), scores(5, 5, 5, 5, topic="recall")),
        Ranked(article(2), scores(5, 5, 5, 4, topic="recall")),
        Ranked(article(3), scores(5, 5, 4, 4, topic="prices_fuel")),
        Ranked(article(4), scores(5, 4, 4, 4, topic="launch_new_model")),
    ]
    assert [p.article.id for p in pick_top(ranked)] == [1, 3, 4]


def test_other_topic_type_may_repeat() -> None:
    ranked = [Ranked(article(i), scores(5, 5, 5, 5 - i)) for i in (1, 2, 3)]
    assert len(pick_top(ranked)) == 3


# ---------- home country ----------


def test_home_country_gets_one_more_gulf_relevance() -> None:
    sa = boost_home(scores(4, country="SA"), "SA")
    assert sa.gulf_relevance == 5 and "home country SA" in sa.reason
    assert boost_home(scores(5, country="SA"), "SA").gulf_relevance == 5  # max 5
    assert boost_home(scores(4, country="AE"), "SA").gulf_relevance == 4
    assert boost_home(scores(3, country="GLOBAL"), "SA").gulf_relevance == 3


def test_saudi_story_beats_an_equal_uae_story(cars: Sector) -> None:
    tpl = load_prompt("rank.txt", cars)
    ae = score_article(FakeLLM(reply(country="AE", gulf_relevance=4)), tpl, article(1), cars)
    sa = score_article(FakeLLM(reply(country="SA", gulf_relevance=4)), tpl, article(2), cars)
    assert sa.total == ae.total + 2  # gulf_relevance counts twice for cars
    assert pick_top([Ranked(article(1), ae), Ranked(article(2), sa)], n=1)[0].article.id == 2


def test_out_of_scope_story_gets_no_home_boost(cars: Sector) -> None:
    llm = FakeLLM(reply(country="US", gulf_relevance=5))
    s = score_article(llm, load_prompt("rank.txt", cars), article(1), cars)
    assert s.gulf_relevance == 2


# ---------- triage cache ----------


def test_triage_rerun_reads_only_new_headlines(cars: Sector) -> None:
    conn = connect(cars.db_path)
    for i in (1, 2, 3):
        conn.execute(
            "INSERT INTO articles (id, url, title, week, status) "
            "VALUES (?, ?, ?, '2026-12-06', 'candidate')",
            (i, f"https://x/{i}", f"Story {i}"),
        )
    conn.commit()
    tpl = load_prompt("triage.txt", cars)
    first = FakeLLM(json.dumps({"picks": [{"id": 1, "importance": 5}]}))
    got = cached_triage_run(conn, first, "m", tpl, [article(1), article(2)], cars, {})
    assert got == {1: 5, 2: 0}

    again = FakeLLM(json.dumps({"picks": [{"id": 1, "importance": 3}]}))
    got = cached_triage_run(conn, again, "m", tpl, [article(1), article(2), article(3)], cars, {})
    assert got == {1: 5, 2: 0, 3: 3}
    assert len(again.prompts) == 1 and "Story 3" in again.prompts[0]
    assert "Story 1" not in again.prompts[0]  # cached, not sent again

    other_model = FakeLLM(json.dumps({"picks": []}))
    cached_triage_run(conn, other_model, "m2", tpl, [article(1)], cars, {})
    assert len(other_model.prompts) == 1  # a different model is not a cache hit


def test_failed_triage_batch_is_not_cached(cars: Sector) -> None:
    conn = connect(cars.db_path)
    conn.execute("INSERT INTO articles (id, url, title, week) VALUES (1, 'u', 't', '2026-12-06')")
    conn.commit()
    tpl = load_prompt("triage.txt", cars)
    cached_triage_run(conn, FakeLLM("x", "x", "x"), "m", tpl, [article(1)], cars, {})
    assert conn.execute("SELECT count(*) FROM triage_cache").fetchone()[0] == 0


def test_on_a_tie_the_story_with_more_impact_wins() -> None:
    from newsinsimple.rank import Ranked, sort_key

    def r(i: int, impact: int, novelty: int, coverage: int) -> Ranked:
        s = Scores(5, impact, novelty, 4, False, False, "r", "SA")
        return Ranked(replace(article(i, f"t{i}"), coverage=coverage), s)

    press, deadline = r(1, impact=3, novelty=5, coverage=3), r(2, impact=5, novelty=3, coverage=1)
    assert press.scores.total == deadline.scores.total
    assert sorted([press, deadline], key=sort_key, reverse=True)[0] is deadline
