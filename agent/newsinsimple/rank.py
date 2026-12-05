"""Rank step: score this week's candidates with the local LLM and pick the top 3.

    python -m newsinsimple.rank                    # this week
    python -m newsinsimple.rank --week 2026-11-29  # a past issue (its Sunday send date)
    python -m newsinsimple.rank --all              # score every candidate (slow), no triage

Two passes keep it fast on a laptop: a triage pass reads headlines in batches and marks
which deserve a closer look; then each shortlisted story gets full scores (prompts/rank.txt).
"""

from __future__ import annotations

import argparse
import json
import logging
import sqlite3
import sys
import time
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

import httpx

from newsinsimple.config import load_settings
from newsinsimple.db import connect
from newsinsimple.fetch import week_window
from newsinsimple.fulltext import download
from newsinsimple.ollama import (
    LLM,
    InvalidReply,
    Ollama,
    ask_json,
    load_prompt,
    prompt_version,
    render,
)
from newsinsimple.sources import make_client

log = logging.getLogger("rank")

SCORE_KEYS = ("gulf_relevance", "impact", "novelty", "simplicity")
WEIGHTS = {"gulf_relevance": 2, "impact": 1, "novelty": 1, "simplicity": 1}
MAX_TOTAL = 5 * sum(WEIGHTS.values())  # 25
GULF_MIN = 4  # gulf_relevance at or above this counts as a Gulf story
TOP_N = 3
MAX_OUTSIDE_GULF = 2
SHORTLIST = 60  # stories that get full scores after triage
TRIAGE_BATCH = 50
TRIAGE_MAX_PICKS = 12
SUMMARY_CHARS = 600

SCORE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        **{k: {"type": "integer", "minimum": 1, "maximum": 5} for k in SCORE_KEYS},
        "is_ad": {"type": "boolean"},
        "is_minor_trim": {"type": "boolean"},
        "reason": {"type": "string"},
    },
    "required": [*SCORE_KEYS, "is_ad", "is_minor_trim", "reason"],
}
TRIAGE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "picks": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "id": {"type": "integer"},
                    "importance": {"type": "integer", "minimum": 1, "maximum": 5},
                },
                "required": ["id", "importance"],
            },
        }
    },
    "required": ["picks"],
}
SAME_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {"same": {"type": "boolean"}},
    "required": ["same"],
}


@dataclass(frozen=True)
class Scores:
    gulf_relevance: int
    impact: int
    novelty: int
    simplicity: int
    is_ad: bool
    is_minor_trim: bool
    reason: str

    @property
    def total(self) -> int:
        """Weighted total, 5 to 25. gulf_relevance counts double."""
        return sum(getattr(self, k) * w for k, w in WEIGHTS.items())

    @property
    def rejected(self) -> str | None:
        if self.is_ad:
            return "ad"
        if self.is_minor_trim:
            return "minor trim"
        return None

    @property
    def is_gulf(self) -> bool:
        return self.gulf_relevance >= GULF_MIN


@dataclass(frozen=True)
class Article:
    id: int
    title: str
    summary: str
    url: str
    lang: str
    source: str
    publisher: str
    region: str
    weight: int
    coverage: int
    published_at: str


@dataclass(frozen=True)
class Ranked:
    article: Article
    scores: Scores


# ---------- parsing and scoring ----------


def parse_scores(data: dict[str, Any]) -> Scores:
    """Validate one scoring reply. Raises InvalidReply."""
    values: dict[str, Any] = {}
    for k in SCORE_KEYS:
        v = data[k]
        if isinstance(v, bool) or not isinstance(v, int | float) or int(v) != v:
            raise InvalidReply(f"{k} is not a whole number: {v!r}")
        if not 1 <= v <= 5:
            raise InvalidReply(f"{k} out of range 1-5: {v}")
        values[k] = int(v)
    for k in ("is_ad", "is_minor_trim"):
        if not isinstance(data[k], bool):
            raise InvalidReply(f"{k} is not true/false: {data[k]!r}")
        values[k] = data[k]
    reason = " ".join(str(data["reason"]).split())
    if not reason:
        raise InvalidReply("reason is empty")
    return Scores(**values, reason=reason)


def score_prompt(template: str, a: Article) -> str:
    return render(
        template,
        source=a.publisher if a.publisher != a.source else a.source,
        region=a.region,
        published=a.published_at[:10],
        title=a.title,
        summary=(a.summary or "(none)")[:SUMMARY_CHARS],
    )


def score_article(llm: LLM, template: str, a: Article) -> Scores:
    return ask_json(llm, score_prompt(template, a), SCORE_SCHEMA, parse_scores)


def parse_triage(data: dict[str, Any], valid_ids: set[int]) -> dict[int, int]:
    picks: dict[int, int] = {}
    for p in data["picks"]:
        pid, imp = int(p["id"]), int(p["importance"])
        if pid in valid_ids and 1 <= imp <= 5:
            picks[pid] = max(imp, picks.get(pid, 0))
    return picks


def triage(llm: LLM, template: str, articles: Sequence[Article]) -> dict[int, int]:
    """Importance 1-5 for headlines worth a closer look (article id -> importance)."""
    result: dict[int, int] = {}
    for start in range(0, len(articles), TRIAGE_BATCH):
        batch = articles[start : start + TRIAGE_BATCH]
        lines = [f"[{i}] ({a.publisher}, {a.region}) {a.title}" for i, a in enumerate(batch, 1)]
        prompt = render(template, max_picks=TRIAGE_MAX_PICKS, headlines="\n".join(lines))
        ids = set(range(1, len(batch) + 1))
        try:
            picks = ask_json(llm, prompt, TRIAGE_SCHEMA, lambda d, ids=ids: parse_triage(d, ids))
        except InvalidReply as e:
            log.warning("Triage batch %d skipped: %s", start // TRIAGE_BATCH + 1, e)
            continue
        for i, imp in picks.items():
            result[batch[i - 1].id] = imp
        log.info(
            "Triage %d/%d: %d of %d kept",
            start // TRIAGE_BATCH + 1,
            -(-len(articles) // TRIAGE_BATCH),
            len(picks),
            len(batch),
        )
    return result


def shortlist(
    articles: Sequence[Article], importance: dict[int, int], limit: int = SHORTLIST
) -> list[Article]:
    """The `limit` best triaged stories: importance, then coverage, then source weight."""
    picked = [a for a in articles if a.id in importance]
    picked.sort(key=lambda a: (importance[a.id], a.coverage, a.weight), reverse=True)
    return picked[:limit]


# ---------- picking ----------


def sort_key(r: Ranked) -> tuple[int, int, int, int]:
    return (r.scores.total, r.scores.gulf_relevance, r.article.coverage, r.article.weight)


def pick_top(
    ranked: Sequence[Ranked],
    same_story: Callable[[Article, Article], bool] = lambda a, b: False,
    n: int = TOP_N,
    max_outside_gulf: int = MAX_OUTSIDE_GULF,
) -> list[Ranked]:
    """Best `n` non-rejected stories, at most `max_outside_gulf` non-Gulf, no repeated event."""
    picks: list[Ranked] = []
    outside = 0
    for r in sorted(ranked, key=sort_key, reverse=True):
        if r.scores.rejected:
            continue
        if not r.scores.is_gulf and outside >= max_outside_gulf:
            continue
        if any(same_story(r.article, p.article) for p in picks):
            log.info("Skipped (same event as a pick): %s", r.article.title)
            continue
        picks.append(r)
        outside += not r.scores.is_gulf
        if len(picks) == n:
            break
    return picks


def make_same_story(llm: LLM, template: str) -> Callable[[Article, Article], bool]:
    def same(a: Article, b: Article) -> bool:
        prompt = render(template, a=a.title, b=b.title)
        try:
            return ask_json(llm, prompt, SAME_SCHEMA, lambda d: bool(d["same"]))
        except InvalidReply:
            return False

    return same


# ---------- database ----------


def load_articles(conn: sqlite3.Connection, week: str) -> list[Article]:
    rows = conn.execute(
        """SELECT a.id, a.title, COALESCE(a.summary, '') AS summary, a.url, a.lang,
                  s.name AS source, COALESCE(a.publisher, s.name) AS publisher, s.region,
                  CAST(s.weight AS INTEGER) AS weight, a.coverage, a.published_at
           FROM articles a JOIN sources s ON s.id = a.source_id
           WHERE a.week = ? AND a.status IN ('candidate', 'ranked', 'rejected', 'picked')
           ORDER BY a.published_at DESC""",
        (week,),
    ).fetchall()
    return [Article(**dict(r)) for r in rows]


def cached_scores(conn: sqlite3.Connection, article_id: int, key: str) -> Scores | None:
    row = conn.execute("SELECT scores_json FROM articles WHERE id = ?", (article_id,)).fetchone()
    if not row or not row["scores_json"]:
        return None
    data = json.loads(row["scores_json"])
    if data.get("cache_key") != key:
        return None
    return Scores(**{k: data[k] for k in Scores.__dataclass_fields__})


def save_scores(conn: sqlite3.Connection, a: Article, s: Scores, key: str) -> None:
    status = "rejected" if s.rejected else "ranked"
    payload = {**asdict(s), "total": s.total, "cache_key": key}
    conn.execute(
        "UPDATE articles SET scores_json = ?, score_total = ?, status = ? WHERE id = ?",
        (json.dumps(payload, ensure_ascii=False), s.total, status, a.id),
    )
    conn.commit()


def save_full_text(conn: sqlite3.Connection, r: Ranked) -> bool:
    """Download full text for a pick; fall back to the feed summary (flagged). True if full."""
    with make_client() as client:
        ft = download(r.article.url, client)
    if ft.text:
        text, source = ft.text, "full"
    else:
        text, source = r.article.summary or r.article.title, "summary"
        log.warning("FLAG full text failed, using feed summary: %s", r.article.title)
    conn.execute(
        "UPDATE articles SET text = ?, text_source = ?, canonical_url = ?, status = 'picked' "
        "WHERE id = ?",
        (text, source, ft.url, r.article.id),
    )
    conn.commit()
    return source == "full"


# ---------- main ----------


def _rank(
    conn: sqlite3.Connection,
    llm: Ollama,
    articles: list[Article],
    score_all: bool,
    limit: int,
    run_id: int | None,
) -> list[Ranked]:
    rank_tpl, triage_tpl = load_prompt("rank.txt"), load_prompt("triage.txt")
    cache_key = f"{llm.model}:{prompt_version(rank_tpl)}"
    started = time.monotonic()
    if score_all or len(articles) <= limit:
        todo = list(articles)
    else:
        importance = triage(llm, triage_tpl, articles)
        todo = shortlist(articles, importance, limit)
        log.info(
            "Triage kept %d; scoring the top %d (%.0fs)",
            len(importance),
            len(todo),
            time.monotonic() - started,
        )

    ranked: list[Ranked] = []
    failed = 0
    for i, a in enumerate(todo, 1):
        scores = cached_scores(conn, a.id, cache_key)
        if scores is None:
            try:
                scores = score_article(llm, rank_tpl, a)
            except InvalidReply as e:
                failed += 1
                log.warning("Skipped (invalid JSON after retries): %s (%s)", a.title, e)
                conn.execute("UPDATE articles SET status = 'skipped' WHERE id = ?", (a.id,))
                conn.commit()
                continue
        save_scores(conn, a, scores, cache_key)
        ranked.append(Ranked(a, scores))
        if i % 10 == 0:
            log.info("Scored %d/%d", i, len(todo))

    rejected = [r for r in ranked if r.scores.rejected]
    log.info(
        "Scored %d, rejected %d (ads %d, minor trims %d), invalid JSON %d",
        len(ranked),
        len(rejected),
        sum(r.scores.is_ad for r in ranked),
        sum(r.scores.is_minor_trim and not r.scores.is_ad for r in ranked),
        failed,
    )

    picks = pick_top(ranked, make_same_story(llm, load_prompt("same_story.txt")))
    if len(picks) < TOP_N:
        log.warning("Only %d picks (need %d).", len(picks), TOP_N)
    full = sum(save_full_text(conn, r) for r in picks)

    conn.execute(
        "UPDATE runs SET status = 'ok', message = ?, "
        "finished_at = strftime('%Y-%m-%dT%H:%M:%SZ', 'now') WHERE id = ?",
        (
            f"candidates {len(articles)}, scored {len(ranked)}, picks {len(picks)}, "
            f"full text {full}/{len(picks)}, {time.monotonic() - started:.0f}s",
            run_id,
        ),
    )
    conn.commit()
    return picks


def run(week: str | None, score_all: bool, limit: int) -> int:
    settings = load_settings()
    tz = ZoneInfo(settings.timezone)
    window = week_window(week, datetime.now(tz), tz)
    llm = Ollama(settings)

    with connect() as conn:
        articles = load_articles(conn, window.week)
        if not articles:
            log.error("No candidates for issue %s. Run make fetch first.", window.week)
            return 1
        conn.execute(
            "UPDATE articles SET status = 'candidate' WHERE week = ? AND status IN "
            "('ranked', 'rejected', 'picked')",
            (window.week,),
        )
        run_id = conn.execute(
            "INSERT INTO runs (step, week) VALUES ('rank', ?)", (window.week,)
        ).lastrowid
        conn.commit()
        log.info("Issue %s: %d candidates, model %s", window.week, len(articles), llm.model)

        try:
            picks = _rank(conn, llm, articles, score_all, limit, run_id)
        except Exception as e:
            conn.execute(
                "UPDATE runs SET status = 'failed', message = ?, "
                "finished_at = strftime('%Y-%m-%dT%H:%M:%SZ', 'now') WHERE id = ?",
                (f"{e.__class__.__name__}: {e}"[:300], run_id),
            )
            conn.commit()
            raise
        print_picks(conn, picks, window.week)
    return 0 if len(picks) == TOP_N else 1


def print_picks(conn: sqlite3.Connection, picks: Sequence[Ranked], week: str) -> None:
    print(f"\nTop {len(picks)} for issue {week}")
    print("(total = 2 x gulf_relevance + impact + novelty + simplicity, max 25)")
    for n, r in enumerate(picks, 1):
        s, a = r.scores, r.article
        row = conn.execute(
            "SELECT canonical_url, text_source, length(text) AS chars FROM articles WHERE id = ?",
            (a.id,),
        ).fetchone()
        flag = "" if row["text_source"] == "full" else "  [FLAG: summary only]"
        print(f"\n{n}. {a.title}")
        when = a.published_at[:10]
        print(f"   {a.publisher} ({a.region}, {a.lang})  {when}  carried by {a.coverage} feed(s)")
        print(
            f"   total {s.total}/{MAX_TOTAL} | gulf {s.gulf_relevance} x2, impact {s.impact}, "
            f"novelty {s.novelty}, simplicity {s.simplicity} | "
            f"{'Gulf' if s.is_gulf else 'outside Gulf'}"
        )
        print(f"   reason: {s.reason}")
        print(f"   text: {row['text_source']} ({row['chars']} chars){flag}")
        print(f"   {row['canonical_url']}")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--week", help="issue Sunday, YYYY-MM-DD (default: this week)")
    ap.add_argument("--all", action="store_true", help="score every candidate (no triage)")
    ap.add_argument("--limit", type=int, default=SHORTLIST, help="stories to score after triage")
    args = ap.parse_args(argv)
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
        datefmt="%H:%M:%S",
    )
    logging.getLogger("httpx").setLevel(logging.WARNING)
    try:
        return run(args.week or None, args.all, args.limit)
    except ValueError as e:
        log.error("%s", e)
        return 2
    except httpx.HTTPError as e:
        log.error("Ollama call failed (%s). Is Ollama running? Try: make doctor", e)
        return 3


if __name__ == "__main__":
    sys.exit(main())
