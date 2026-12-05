"""Rank tests. Ollama is mocked: no model needed."""

import json
from collections import deque
from typing import Any

import pytest

from newsinsimple.ollama import InvalidReply, ask_json, load_prompt, render
from newsinsimple.rank import (
    SCORE_SCHEMA,
    Article,
    Ranked,
    Scores,
    parse_scores,
    parse_triage,
    pick_top,
    score_article,
    shortlist,
    triage,
)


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
        "gulf_relevance": 3,
        "impact": 3,
        "novelty": 3,
        "simplicity": 3,
        "is_ad": False,
        "is_minor_trim": False,
        "reason": "ok",
    }
    return json.dumps({**base, **kw})


def scores(g: int = 3, i: int = 3, n: int = 3, s: int = 3, **kw: Any) -> Scores:
    return Scores(g, i, n, s, kw.get("ad", False), kw.get("trim", False), "r")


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
    assert scores(trim=True).rejected == "minor trim"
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


def test_score_article_retries_invalid_json_twice() -> None:
    llm = FakeLLM("not json", '{"gulf_relevance": 9}', reply(impact=5))
    s = score_article(llm, load_prompt("rank.txt"), article(1, "Saudi petrol prices rise"))
    assert s.impact == 5
    assert len(llm.prompts) == 3
    assert "Saudi petrol prices rise" in llm.prompts[0]


def test_score_article_gives_up_after_three_attempts() -> None:
    llm = FakeLLM("nope", "{", "[]", reply())
    with pytest.raises(InvalidReply):
        score_article(llm, load_prompt("rank.txt"), article(1))
    assert len(llm.replies) == 1  # the 4th reply was never requested


def test_ask_json_strips_code_fences_and_think_tags() -> None:
    llm = FakeLLM('<think>hmm</think>\n```json\n{"same": true}\n```')
    assert ask_json(llm, "p", {}, lambda d: d["same"]) is True


def test_score_schema_requires_all_fields() -> None:
    assert set(SCORE_SCHEMA["required"]) == {
        "gulf_relevance", "impact", "novelty", "simplicity", "is_ad", "is_minor_trim", "reason",
    }  # fmt: skip


def test_render_fills_placeholders_and_catches_typos() -> None:
    assert render("{{a}} and {{b}}", a=1, b="x") == "1 and x"
    with pytest.raises(KeyError):
        render("{{missing}}")


# ---------- triage ----------


def test_parse_triage_ignores_unknown_ids() -> None:
    data = {"picks": [{"id": 1, "importance": 4}, {"id": 99, "importance": 5}]}
    assert parse_triage(data, {1, 2}) == {1: 4}


def test_triage_maps_batch_numbers_to_article_ids() -> None:
    arts = [article(10), article(20), article(30)]
    llm = FakeLLM(json.dumps({"picks": [{"id": 3, "importance": 5}, {"id": 1, "importance": 2}]}))
    assert triage(llm, load_prompt("triage.txt"), arts) == {30: 5, 10: 2}
    assert "[2] (S, gulf) Story 20" in llm.prompts[0]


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
