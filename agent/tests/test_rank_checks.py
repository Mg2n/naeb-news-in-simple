"""Opening paragraphs, the full-text country check of picks, and no stale scores.
Ollama and downloads are mocked."""

import json
import logging
import sqlite3
from typing import Any

import pytest

from newsinsimple import rank
from newsinsimple.db import connect
from newsinsimple.fulltext import FullText
from newsinsimple.ollama import load_prompt
from newsinsimple.rank import (
    NO_LEAD,
    Article,
    Ranked,
    Scores,
    cached_scores,
    clear_scores,
    fetch_leads,
    lead_from_text,
    pick_top,
    save_scores,
    score_article,
    score_prompt,
    verify_picks,
)
from newsinsimple.sector import Sector

SCOPE = ("SA", "AE", "KW", "QA", "BH", "OM")


def art(id: int, title: str = "", **kw: Any) -> Article:
    values: dict[str, Any] = dict(
        id=id, title=title or f"Story {id}", summary="", url=f"https://x/{id}", lang="ar",
        source="S", publisher="S", region="saudi", weight=2, coverage=1,
        published_at="2026-12-01T00:00:00+00:00",
    )  # fmt: skip
    values.update(kw)
    return Article(**values)


def sc(g: int, i: int = 5, n: int = 5, s: int = 4, country: str = "SA") -> Scores:
    return Scores(g, i, n, s, False, False, "r", country)


@pytest.fixture
def conn(cars: Sector) -> sqlite3.Connection:
    c = connect(cars.db_path)
    for i in range(1, 6):
        c.execute(
            "INSERT INTO articles (id, url, title, week, status) "
            "VALUES (?, ?, ?, '2026-12-06', 'candidate')",
            (i, f"https://x/{i}", f"Story {i}"),
        )
    c.commit()
    return c


# ---------- opening paragraphs ----------


def test_lead_is_the_first_two_paragraphs() -> None:
    text = "First para.\n\n  Second   para.\nThird para."
    assert lead_from_text(text) == "First para. Second para."


def test_lead_is_cut_at_a_word() -> None:
    lead = lead_from_text("word " * 300)
    assert len(lead) <= 604 and lead.endswith(" ...")


def test_fetch_leads_downloads_once_and_caches(
    conn: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[str] = []

    def fake(url: str, data_dir: Any = None) -> FullText:
        calls.append(url)
        if url.endswith("/2"):
            return FullText(url, None)  # failed
        text = "BMW recalls 720,796 vehicles in the United States.\nMore."
        return FullText(url + "?real", text, "2026-12-01", fetched=True)

    monkeypatch.setattr(rank, "_download", fake)
    out = fetch_leads(conn, [art(1), art(2)])
    assert out[0].lead == "BMW recalls 720,796 vehicles in the United States. More."
    assert out[1].lead is None
    row = conn.execute(
        "SELECT lead, text_source, canonical_url FROM articles WHERE id = 1"
    ).fetchone()
    assert row["lead"].startswith("BMW recalls") and row["text_source"] == "full"
    assert row["canonical_url"] == "https://x/1?real"
    assert out[0].page_date == "2026-12-01" and out[1].page_date is None

    calls.clear()
    again = fetch_leads(conn, [art(1), art(2)])
    assert calls == ["https://x/2"]  # 1 is cached; the failed one is tried again
    assert again[0].lead == out[0].lead


def test_prompt_shows_the_lead_or_says_it_is_missing(cars: Sector) -> None:
    tpl = load_prompt("rank.txt", cars)
    assert "in the United States" in score_prompt(tpl, art(1, lead="Recall in the United States"))
    assert NO_LEAD in score_prompt(tpl, art(1))


def test_scores_record_whether_the_lead_was_used(cars: Sector) -> None:
    reply = json.dumps({
        "country": "US", "new_this_week": True, "gulf_relevance": 5, "impact": 5, "novelty": 5,
        "simplicity": 4, "is_ad": False, "is_minor": False, "topic_type": "recall",
        "reason": "US recall",
    })  # fmt: skip

    class LLM:
        def generate_json(self, prompt: str, schema: dict[str, Any]) -> str:
            return reply

    tpl = load_prompt("rank.txt", cars)
    with_lead = score_article(LLM(), tpl, art(1, lead="In the United States ..."), cars)
    without = score_article(LLM(), tpl, art(1), cars)
    assert with_lead.lead_used and not without.lead_used
    assert with_lead.gulf_relevance == 2  # US: capped


# ---------- full-text check of the picks ----------


def test_us_recall_is_swapped_for_the_next_saudi_story(caplog: pytest.LogCaptureFixture) -> None:
    bmw = Ranked(art(1, "بي إم دبليو تستدعي أكثر من 720 ألف سيارة"), sc(5))  # headline: SA
    byd = Ranked(art(2, "BYD plans Saudi showrooms"), sc(5))
    tesla = Ranked(art(3, "Tesla opens first Saudi store"), sc(5, i=4))
    hyundai = Ranked(art(4, "Saudi recall of 3,700 Hyundai cars"), sc(5, i=4, s=3))
    ranked = [bmw, byd, tesla, hyundai]
    full_text_country = {1: "US", 2: "SA", 3: "SA", 4: "SA"}

    def pick(pool: list[Ranked]) -> list[Ranked]:
        return pick_top(pool, max_outside_gulf=2)

    first = pick(ranked)
    assert 1 in {p.article.id for p in first}
    with caplog.at_level(logging.WARNING, logger="rank"):
        picks, rescored = verify_picks(ranked, pick, lambda a: full_text_country[a.id], SCOPE)
    assert [p.article.id for p in picks] == [2, 3, 4]
    assert [(r.article.id, r.scores.country, r.scores.gulf_relevance) for r in rescored] == [
        (1, "US", 2)
    ]
    assert "[full text: US]" in rescored[0].scores.reason
    assert "SWAP out: بي إم دبليو" in caplog.text
    assert "SWAP in:  Saudi recall of 3,700 Hyundai cars" in caplog.text


def test_new_pick_is_checked_too() -> None:
    """The replacement must also pass the check: here it is Jordanian, so a third story wins."""
    a = Ranked(art(1), sc(5))
    b = Ranked(art(2), sc(5, i=4))
    c = Ranked(art(3), sc(4, i=3))
    country = {1: "US", 2: "JO", 3: "SA"}
    picks, rescored = verify_picks(
        [a, b, c], lambda p: pick_top(p, n=1), lambda x: country[x.id], SCOPE
    )
    assert [p.article.id for p in picks] == [3]
    assert {r.article.id for r in rescored} == {1, 2}


@pytest.mark.parametrize("country", ["SA", "AE", "GLOBAL", None])
def test_pick_is_kept_when_in_scope_global_or_unchecked(country: str | None) -> None:
    r = Ranked(art(1), sc(5))
    picks, rescored = verify_picks([r], lambda p: pick_top(p, n=1), lambda a: country, SCOPE)
    assert picks == [r] and rescored == []


def test_no_swap_picks_once() -> None:
    calls: list[int] = []

    def pick(pool: list[Ranked]) -> list[Ranked]:
        calls.append(1)
        return pick_top(pool)

    verify_picks([Ranked(art(i), sc(5)) for i in (1, 2, 3)], pick, lambda a: "SA", SCOPE)
    assert len(calls) == 1


def test_each_story_is_checked_once() -> None:
    seen: list[int] = []
    ranked = [Ranked(art(i), sc(5, i=6 - i)) for i in (1, 2, 3, 4)]

    def country(a: Article) -> str:
        seen.append(a.id)
        return "US" if a.id == 1 else "SA"

    verify_picks(ranked, lambda p: pick_top(p), country, SCOPE)
    assert sorted(seen) == [1, 2, 3, 4]


# ---------- no stale scores ----------


def test_rank_run_clears_old_scores_but_keeps_the_cache(conn: sqlite3.Connection) -> None:
    save_scores(conn, art(1), sc(5), "key1")
    save_scores(conn, art(2), sc(4), "key1")
    clear_scores(conn, "2026-12-06")
    rows = conn.execute("SELECT scores_json, score_total, status FROM articles").fetchall()
    assert all(r["scores_json"] is None and r["score_total"] is None for r in rows)
    assert all(r["status"] == "candidate" for r in rows)
    cached = cached_scores(
        conn, 1, "key1", {"gulf_relevance": 2, "impact": 1, "novelty": 1, "simplicity": 1}
    )
    assert cached is not None and cached.gulf_relevance == 5
    assert cached_scores(conn, 1, "other-key", {}) is None


def test_full_text_rescore_is_not_cached(conn: sqlite3.Connection) -> None:
    save_scores(conn, art(1), sc(5), "key1")
    save_scores(conn, art(1), sc(2, country="US"), "full-text-check", cache=False)
    assert conn.execute("SELECT score_total FROM articles WHERE id = 1").fetchone()[0] == 18
    assert conn.execute("SELECT count(*) FROM score_cache").fetchone()[0] == 1
