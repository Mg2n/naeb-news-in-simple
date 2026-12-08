"""Rank step: score this week's candidates with the local LLM and pick the top 3.

    python -m newsinsimple.rank                    # this week, active sector
    python -m newsinsimple.rank --week 2026-11-29  # a past issue (its Sunday send date)
    python -m newsinsimple.rank --all              # score every candidate (slow), no triage
    python -m newsinsimple.rank --sector ID        # another sector

Steps:
1. Drop candidates that fail the sector's keyword filter.
2. Triage: read headlines in batches and mark which deserve a closer look.
3. Fetch the opening paragraphs of each shortlisted story (cached in articles.lead), so the
   model sees where a story happens, not only the headline, and the publish date on its page
   (articles.page_date). A story whose page date is before this week's window, or more than
   PAGE_DATE_GAP days from its feed date (an old story re-published), is rejected unscored.
4. Score each shortlisted story (prompts/rank.txt). The model first answers whether something
   new happened in the last 7 days; a guide, explainer or unchanged rule ("evergreen") gets
   novelty 1 and cannot be picked. A story about a country outside the
   sector's countries_in_scope gets gulf_relevance 2 at most.
   Each story also gets a topic_type from the sector's topic_types, and a story in the
   sector's primary_country gets +1 gulf_relevance (max 5).
5. Pick the top 3 (at most 1 per topic_type, "other" excepted), then check each pick's
   country against its full text (prompts/country_check.txt); a pick that turns out to be
   about a country outside the scope is re-scored with the cap and the next story takes its
   place. Each would-be pick is also compared with the stories of the last PUBLISHED_ISSUES
   issues (prompts/already_published.txt): a repeat is skipped unless it reports a new
   development, which is noted in its reason.

Words, weights and the countries in scope come from the sector pack
(agent/sectors/<id>/sector.yaml). articles.scores_json holds only this run's scores; every
score is also kept in score_cache, and every triage answer in triage_cache, so a rerun with
the same prompt and model reuses them. Triage may use a smaller, faster model (TRIAGE_MODEL).
"""

from __future__ import annotations

import argparse
import json
import logging
import sqlite3
import sys
import time
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import MISSING, dataclass, field, fields, replace
from datetime import date, datetime
from pathlib import Path
from types import MappingProxyType
from typing import Any
from urllib.parse import unquote
from zoneinfo import ZoneInfo

import httpx

from newsinsimple.config import load_settings
from newsinsimple.db import connect
from newsinsimple.fetch import Window, week_window
from newsinsimple.fulltext import FullText, download
from newsinsimple.ollama import (
    LLM,
    InvalidReply,
    Ollama,
    ask_json,
    load_prompt,
    prompt_version,
    render,
)
from newsinsimple.sector import (
    COUNTRY_NAMES,
    OTHER_TOPIC,
    SCORE_KEYS,
    Sector,
    SectorError,
    load_active,
)
from newsinsimple.sources import load_outlets, make_client, outlet_key, outlets_version
from newsinsimple.topic import TopicFilter, compile_keywords, fold_arabic

log = logging.getLogger("rank")

DEFAULT_WEIGHTS: Mapping[str, int] = MappingProxyType(
    {"gulf_relevance": 2, "impact": 1, "novelty": 1, "simplicity": 1}
)
GULF_MIN = 4  # gulf_relevance at or above this counts as a Gulf story
OUT_OF_SCOPE_MAX = 2  # most gulf_relevance a story about a country outside the sector's scope gets
GLOBAL = "GLOBAL"  # the model's country for a story that is not about one country
TOP_N = 3
MAX_OUTSIDE_GULF = 2
SHORTLIST = 60  # stories that get full scores after triage
TRIAGE_BATCH = 50
TRIAGE_MAX_PICKS = 12
SUMMARY_CHARS = 600
LEAD_CHARS = 600  # opening paragraphs given to the scoring prompt
CHECK_CHARS = 2500  # full text given to the country check of each pick
NO_LEAD = "(could not be fetched: judge from the title and summary only)"
PAGE_DATE_GAP = 7  # days a page's publish date may be off the feed's date
PUBLISHED_ISSUES = 8  # earlier issues whose stories a pick must not repeat
EVERGREEN = "evergreen (nothing new in the last 7 days)"
REMINDER = "reminder, not news"

SCORE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "country": {"type": "string"},  # first, so the model decides it before gulf_relevance
        "new_this_week": {"type": "boolean"},  # before novelty: did something new happen?
        **{k: {"type": "integer", "minimum": 1, "maximum": 5} for k in SCORE_KEYS},
        "is_ad": {"type": "boolean"},
        "is_minor": {"type": "boolean"},
        "topic_type": {"type": "string"},
        "reason": {"type": "string"},
    },
    "required": [
        "country",
        "new_this_week",
        *SCORE_KEYS,
        "is_ad",
        "is_minor",
        "topic_type",
        "reason",
    ],
}


def score_schema(topic_types: Sequence[str]) -> dict[str, Any]:
    """SCORE_SCHEMA with topic_type limited to the sector's types."""
    props = {
        **SCORE_SCHEMA["properties"],
        "topic_type": {"type": "string", "enum": list(topic_types)},
    }
    return {**SCORE_SCHEMA, "properties": props}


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
COUNTRY_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {"country": {"type": "string"}},
    "required": ["country"],
}
SAME_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {"same": {"type": "boolean"}},
    "required": ["same"],
}
REPEAT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "same_as": {"type": "integer", "minimum": 0},
        "new_development": {"type": "boolean"},
        "whats_new": {"type": "string"},
    },
    "required": ["same_as", "new_development", "whats_new"],
}


@dataclass(frozen=True)
class Scores:
    gulf_relevance: int
    impact: int
    novelty: int
    simplicity: int
    is_ad: bool
    is_minor: bool
    reason: str
    country: str = GLOBAL
    topic_type: str = OTHER_TOPIC
    lead_used: bool = False  # False: scored from the headline and summary only
    new_this_week: bool = True  # False: a guide, explainer or unchanged rule (evergreen)
    reminder: bool = False  # True: no change word in a reminder-type story (mark_reminder)
    weights: Mapping[str, int] = field(default=DEFAULT_WEIGHTS, compare=False, repr=False)

    @property
    def total(self) -> int:
        """Weighted total (the sector's score_weights; default 2/1/1/1, so 5 to 25)."""
        return sum(getattr(self, k) * w for k, w in self.weights.items())

    @property
    def rejected(self) -> str | None:
        if self.is_ad:
            return "ad"
        if self.is_minor:
            return "minor update"
        if not self.new_this_week:
            return EVERGREEN
        if self.reminder:
            return REMINDER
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
    feed_url: str = ""
    lead: str | None = None  # opening paragraphs; None when they could not be fetched
    page_date: str | None = None  # publish date on the article page; None or "" if unknown


def outlet_label(a: Article, outlets: Mapping[str, str] | None = None) -> str:
    """Where the outlet is from, for the prompts. agent/outlets.yaml first. Otherwise the feed's
    region, except for Google News searches without site:, which return outlets from any
    country (an Egyptian site in a Saudi search), so their country is unknown."""
    code = (outlets or {}).get(outlet_key(a.publisher))
    if code:
        return f"outlet in {COUNTRY_NAMES.get(code, code)} ({code})"
    if "news.google.com" in a.feed_url and "site:" not in unquote(a.feed_url):
        return "outlet country unknown"
    return f"{a.region} outlet"


@dataclass(frozen=True)
class Ranked:
    article: Article
    scores: Scores


# ---------- parsing and scoring ----------


_NAME_TO_CODE = {
    **{name.removeprefix("the ").lower(): code for code, name in COUNTRY_NAMES.items()},
    "ksa": "SA",
    "usa": "US",
    "uk": "GB",
}
# Regions, not countries: no cap (gulf_relevance stays as the model gave it).
_REGIONS = {GLOBAL, "WORLD", "INTERNATIONAL", "NONE", "", "GCC", "GULF", "MENA", "MIDDLE EAST"}


def parse_country(value: Any) -> str:
    """A 2-letter code or GLOBAL. Accepts a few country names too. Raises InvalidReply."""
    v = " ".join(str(value).split()).strip(" .")
    if v.upper() in _REGIONS:
        return GLOBAL
    if v.lower() in _NAME_TO_CODE:
        return _NAME_TO_CODE[v.lower()]
    if len(v) == 2 and v.isalpha():
        return v.upper()
    code = _NAME_TO_CODE.get(v.lower().removeprefix("the "))
    if code is None:
        raise InvalidReply(f"country is not a 2-letter code: {value!r}")
    return code


def parse_topic_type(value: Any, topic_types: Sequence[str] | None) -> str:
    """The sector's topic type; anything else (or nothing to check against) falls back to other."""
    v = "_".join(str(value).lower().replace("-", " ").split())
    if topic_types is None:
        return v or OTHER_TOPIC
    return v if v in topic_types else OTHER_TOPIC


def parse_scores(data: dict[str, Any], topic_types: Sequence[str] | None = None) -> Scores:
    """Validate one scoring reply. Raises InvalidReply."""
    values: dict[str, Any] = {"country": parse_country(data["country"])}
    for k in SCORE_KEYS:
        v = data[k]
        if isinstance(v, bool) or not isinstance(v, int | float) or int(v) != v:
            raise InvalidReply(f"{k} is not a whole number: {v!r}")
        if not 1 <= v <= 5:
            raise InvalidReply(f"{k} out of range 1-5: {v}")
        values[k] = int(v)
    for k in ("is_ad", "is_minor", "new_this_week"):
        if not isinstance(data[k], bool):
            raise InvalidReply(f"{k} is not true/false: {data[k]!r}")
        values[k] = data[k]
    if not values["new_this_week"]:
        values["novelty"] = 1  # nothing new happened: old news, whatever the model said
    reason = " ".join(str(data["reason"]).split())
    if not reason:
        raise InvalidReply("reason is empty")
    topic_type = parse_topic_type(data["topic_type"], topic_types)
    return Scores(**values, topic_type=topic_type, reason=reason)


def window_text(start: datetime, end: datetime) -> str:
    """The week the scoring prompt asks about, e.g. "1 December 2026 to 8 December 2026"."""
    return f"{start.day} {start:%B %Y} to {end.day} {end:%B %Y}"


def score_prompt(
    template: str,
    a: Article,
    outlets: Mapping[str, str] | None = None,
    window: str = "the last 7 days",
) -> str:
    return render(
        template,
        window=window,
        source=a.publisher if a.publisher != a.source else a.source,
        region=outlet_label(a, outlets),
        published=a.published_at[:10],
        title=a.title,
        summary=(a.summary or "(none)")[:SUMMARY_CHARS],
        lead=a.lead or NO_LEAD,
    )


def cap_out_of_scope(s: Scores, in_scope: Sequence[str]) -> Scores:
    """A story about one country outside the sector's scope gets gulf_relevance 2 at most,
    whatever the model said (Arabic news from Egypt or Jordan is not Gulf news)."""
    if s.country == GLOBAL or s.country in in_scope or s.gulf_relevance <= OUT_OF_SCOPE_MAX:
        return s
    log.info(
        "Capped gulf_relevance %d -> %d (country %s)", s.gulf_relevance, OUT_OF_SCOPE_MAX, s.country
    )
    return replace(
        s,
        gulf_relevance=OUT_OF_SCOPE_MAX,
        reason=f"{s.reason} [gulf_relevance capped at {OUT_OF_SCOPE_MAX}: {s.country}]",
    )


def boost_home(s: Scores, primary_country: str) -> Scores:
    """A story in the sector's home country gets +1 gulf_relevance (max 5), so it beats an
    equal story from a neighbouring country."""
    if s.country != primary_country or s.gulf_relevance >= 5:
        return s
    return replace(
        s,
        gulf_relevance=s.gulf_relevance + 1,
        reason=f"{s.reason} [+1 gulf_relevance: home country {primary_country}]",
    )


def score_article(
    llm: LLM,
    template: str,
    a: Article,
    sector: Sector,
    outlets: Mapping[str, str] | None = None,
    window: str = "the last 7 days",
) -> Scores:
    s = ask_json(
        llm,
        score_prompt(template, a, outlets, window),
        score_schema(sector.topic_types),
        lambda d: parse_scores(d, sector.topic_types),
    )
    s = replace(s, weights=sector.score_weights, lead_used=bool(a.lead))
    return boost_home(cap_out_of_scope(s, sector.countries_in_scope), sector.primary_country)


def mark_reminder(s: Scores, text: str, sector: Sector) -> Scores:
    """The sector's reminder rule: a story of one of its reminder_topic_types whose article text
    has none of its change_words repeats a rule that already applied. Novelty 1, never picked."""
    if s.topic_type not in sector.reminder_topic_types:
        return s
    words = compile_keywords(sector.change_words.all, plurals=False)
    if words is None or words.search(fold_arabic(text)):
        return s
    return replace(
        s,
        novelty=1,
        reminder=True,
        reason=f"{s.reason} [{REMINDER}: no change word in the article]",
    )


def article_text(conn: sqlite3.Connection, a: Article) -> str:
    """The text the reminder rule reads: the cached full text, else the opening paragraphs,
    else the title and summary."""
    row = conn.execute("SELECT text, text_source FROM articles WHERE id = ?", (a.id,)).fetchone()
    body = row["text"] if row and row["text_source"] == "full" and row["text"] else ""
    return f"{a.title}\n{a.summary}\n{body or a.lead or ''}"


# ---------- opening paragraphs and full text ----------


def lead_from_text(text: str, limit: int = LEAD_CHARS) -> str:
    """The first 2 paragraphs, cut at a word to about `limit` characters."""
    paras = [" ".join(p.split()) for p in text.splitlines() if p.strip()]
    lead = " ".join(paras[:2])
    if len(lead) > limit:
        lead = lead[:limit].rsplit(" ", 1)[0] + " ..."
    return lead


def data_dir_of(conn: sqlite3.Connection) -> Path | None:
    """The folder of the connection's database file (the sector's data dir); None in memory."""
    row = conn.execute("PRAGMA database_list").fetchone()
    return Path(row[2]).parent if row and row[2] else None


def _download(url: str, data_dir: Path | None = None) -> FullText:
    with make_client(data_dir) as client:
        return download(url, client)


def fetch_leads(conn: sqlite3.Connection, articles: Sequence[Article]) -> list[Article]:
    """Add the opening paragraphs and the page's publish date to each article. Cached in
    articles.lead (the full text in articles.text) and articles.page_date ("" when the page
    has none); only missing ones are downloaded, in parallel."""
    rows = {
        r["id"]: r
        for r in conn.execute(
            f"SELECT id, lead, text, text_source, page_date FROM articles WHERE id IN "
            f"({','.join('?' * len(articles))})",
            [a.id for a in articles],
        )
    }
    leads: dict[int, str | None] = {}
    dates: dict[int, str | None] = {}
    need_lead: set[int] = set()
    for a in articles:
        row = rows.get(a.id)
        dates[a.id] = row["page_date"] if row else None
        if row and row["lead"]:
            leads[a.id] = row["lead"]
        elif row and row["text_source"] == "full" and row["text"]:
            leads[a.id] = lead_from_text(row["text"])
        else:
            need_lead.add(a.id)
    missing = [a for a in articles if a.id in need_lead or dates[a.id] is None]
    with ThreadPoolExecutor(max_workers=8) as pool:
        folder = data_dir_of(conn)
        downloaded = list(pool.map(lambda a: _download(a.url, folder), missing))
    for a, ft in zip(missing, downloaded, strict=True):
        if ft.fetched:
            dates[a.id] = ft.page_date or ""
            conn.execute("UPDATE articles SET page_date = ? WHERE id = ?", (dates[a.id], a.id))
        if a.id not in need_lead:
            continue
        if ft.text:
            leads[a.id] = lead_from_text(ft.text)
            conn.execute(
                "UPDATE articles SET text = ?, text_source = 'full', canonical_url = ? "
                "WHERE id = ?",
                (ft.text, ft.url, a.id),
            )
        else:
            leads[a.id] = None
    for a in articles:
        if leads[a.id]:
            conn.execute("UPDATE articles SET lead = ? WHERE id = ?", (leads[a.id], a.id))
    conn.commit()
    failed = [a for a in articles if not leads[a.id]]
    log.info(
        "Opening paragraphs: %d of %d (%d cached, %d downloaded, %d failed); page dates %d",
        len(articles) - len(failed),
        len(articles),
        len(articles) - len(need_lead),
        len(need_lead) - sum(1 for a in articles if a.id in need_lead and not leads[a.id]),
        len(failed),
        sum(1 for a in articles if dates[a.id]),
    )
    for a in failed:
        log.info("FLAG no opening paragraphs, scoring from the headline: %s", a.title)
    return [replace(a, lead=leads[a.id], page_date=dates[a.id]) for a in articles]


def stale_reason(a: Article, window_start: date) -> str | None:
    """Why an article is old news re-dated by its feed, or None. Judged by the publish date
    on its page: before this week's window, or more than PAGE_DATE_GAP days off the feed date.
    No page date: not judged (the write step's event-date check still runs)."""
    if not a.page_date:
        return None
    try:
        page = date.fromisoformat(a.page_date[:10])
        feed = date.fromisoformat(a.published_at[:10])
    except ValueError:
        return None
    if page < window_start:
        return f"page date {page} is before this week's window (from {window_start})"
    if abs((feed - page).days) > PAGE_DATE_GAP:
        return f"page date {page} is more than {PAGE_DATE_GAP} days from the feed date {feed}"
    return None


def drop_stale(
    conn: sqlite3.Connection, articles: Sequence[Article], window_start: date
) -> list[Article]:
    """Reject (status skipped, logged) the articles stale_reason finds; return the others."""
    kept = []
    for a in articles:
        why = stale_reason(a, window_start)
        if why is None:
            kept.append(a)
            continue
        log.warning("REJECTED old story re-dated by its feed (%s): %s", why, a.title)
        conn.execute("UPDATE articles SET status = 'skipped' WHERE id = ?", (a.id,))
    conn.commit()
    return kept


def full_text(conn: sqlite3.Connection, a: Article) -> str | None:
    """The article's full text: from articles.text when cached, else downloaded and cached."""
    row = conn.execute("SELECT text, text_source FROM articles WHERE id = ?", (a.id,)).fetchone()
    if row and row["text_source"] == "full" and row["text"]:
        return str(row["text"])
    ft = _download(a.url, data_dir_of(conn))
    if not ft.text:
        return None
    conn.execute(
        "UPDATE articles SET text = ?, text_source = 'full', canonical_url = ? WHERE id = ?",
        (ft.text, ft.url, a.id),
    )
    conn.commit()
    return ft.text


# ---------- checking the picks ----------


def check_country(llm: LLM, template: str, a: Article, text: str) -> str:
    prompt = render(template, title=a.title, text=text[:CHECK_CHARS])
    return ask_json(llm, prompt, COUNTRY_SCHEMA, lambda d: parse_country(d["country"]))


def verify_picks(
    ranked: Sequence[Ranked],
    pick: Callable[[list[Ranked]], list[Ranked]],
    country_of: Callable[[Article], str | None],
    in_scope: Sequence[str],
) -> tuple[list[Ranked], list[Ranked]]:
    """Pick, check each pick's country against its full text, and re-pick until every pick
    is checked. `country_of` returns None when there is no full text (the pick is kept).

    A pick whose full text is about a country outside the scope is re-scored with the cap,
    so the next story can take its place. Returns (picks, re-scored stories).
    """
    pool = list(ranked)
    checked: set[int] = set()
    rescored: list[Ranked] = []
    first = picks = pick(pool)
    while True:
        todo = [p for p in picks if p.article.id not in checked]
        changed = False
        for p in todo:
            checked.add(p.article.id)
            country = country_of(p.article)
            if country is None:
                log.warning(
                    "Could not check the country of a pick (no full text): %s", p.article.title
                )
                continue
            if country == GLOBAL or country in in_scope or country == p.scores.country:
                continue
            new = replace(
                p.scores, country=country, reason=f"{p.scores.reason} [full text: {country}]"
            )
            new = cap_out_of_scope(new, in_scope)
            fixed = Ranked(p.article, new)
            pool[pool.index(p)] = fixed
            rescored.append(fixed)
            changed = True
            log.warning(
                "Full text says %s, not %s: re-scored %d -> %d: %s",
                country,
                p.scores.country,
                p.scores.total,
                new.total,
                p.article.title,
            )
        if not changed:  # every pick checked and kept
            log_swaps(first, picks)
            return picks, rescored
        picks = pick(pool)


def log_swaps(before: Sequence[Ranked], after: Sequence[Ranked]) -> None:
    out = [r for r in before if r.article.id not in {p.article.id for p in after}]
    new = [r for r in after if r.article.id not in {p.article.id for p in before}]
    for r in out:
        log.warning("SWAP out: %s (%s)", r.article.title, r.article.publisher)
    for r in new:
        log.warning(
            "SWAP in:  %s (%s, total %d)", r.article.title, r.article.publisher, r.scores.total
        )


def parse_triage(data: dict[str, Any], valid_ids: set[int]) -> dict[int, int]:
    picks: dict[int, int] = {}
    for p in data["picks"]:
        pid, imp = int(p["id"]), int(p["importance"])
        if pid in valid_ids and 1 <= imp <= 5:
            picks[pid] = max(imp, picks.get(pid, 0))
    return picks


def triage(
    llm: LLM,
    template: str,
    articles: Sequence[Article],
    outlets: Mapping[str, str] | None = None,
    window: str = "the last 7 days",
) -> dict[int, int]:
    """Importance for every headline in a batch the model answered (article id -> 1-5, or 0
    when not picked). Headlines of a batch that failed are left out, so they are not cached."""
    result: dict[int, int] = {}
    for start in range(0, len(articles), TRIAGE_BATCH):
        batch = articles[start : start + TRIAGE_BATCH]
        lines = [
            f"[{i}] ({a.publisher}, {outlet_label(a, outlets)}) {a.title}"
            for i, a in enumerate(batch, 1)
        ]
        prompt = render(
            template, max_picks=TRIAGE_MAX_PICKS, headlines="\n".join(lines), window=window
        )
        ids = set(range(1, len(batch) + 1))
        try:
            picks = ask_json(llm, prompt, TRIAGE_SCHEMA, lambda d, ids=ids: parse_triage(d, ids))
        except InvalidReply as e:
            log.warning("Triage batch %d skipped: %s", start // TRIAGE_BATCH + 1, e)
            continue
        for i, a in enumerate(batch, 1):
            result[a.id] = picks.get(i, 0)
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
    picked = [a for a in articles if importance.get(a.id, 0) > 0]
    picked.sort(key=lambda a: (importance[a.id], a.coverage, a.weight), reverse=True)
    return picked[:limit]


# ---------- picking ----------


def sort_key(r: Ranked) -> tuple[int, int, int, int, int]:
    """Best first: total, then relevance, then impact (more readers affected), then how many
    outlets covered it and the source's weight."""
    s = r.scores
    return (s.total, s.gulf_relevance, s.impact, r.article.coverage, r.article.weight)


def pick_top(
    ranked: Sequence[Ranked],
    same_story: Callable[[Article, Article], bool] = lambda a, b: False,
    n: int = TOP_N,
    max_outside_gulf: int = MAX_OUTSIDE_GULF,
    repeat: Callable[[Article], str | None] = lambda a: None,
) -> list[Ranked]:
    """Best `n` non-rejected stories: at most `max_outside_gulf` non-Gulf, at most 1 per
    topic_type ("other" excepted, so an issue never has two recalls), no repeated event, and
    nothing `repeat` says an earlier issue already published (asked last: it calls the model)."""
    picks: list[Ranked] = []
    outside = 0
    for r in sorted(ranked, key=sort_key, reverse=True):
        if r.scores.rejected:
            continue
        if not r.scores.is_gulf and outside >= max_outside_gulf:
            continue
        t = r.scores.topic_type
        if t != OTHER_TOPIC and any(p.scores.topic_type == t for p in picks):
            log.info("Skipped (already have a %s story): %s", t, r.article.title)
            continue
        if any(same_story(r.article, p.article) for p in picks):
            log.info("Skipped (same event as a pick): %s", r.article.title)
            continue
        published = repeat(r.article)
        if published:
            log.warning("Skipped (already published: %s): %s", published, r.article.title)
            continue
        picks.append(r)
        outside += not r.scores.is_gulf
        if len(picks) == n:
            break
    return picks


def make_same_story(llm: LLM, template: str) -> Callable[[Article, Article], bool]:
    answers: dict[frozenset[int], bool] = {}  # picking runs again after a swap: ask once

    def same(a: Article, b: Article) -> bool:
        key = frozenset((a.id, b.id))
        if key not in answers:
            prompt = render(template, a=a.title, b=b.title)
            try:
                answers[key] = ask_json(llm, prompt, SAME_SCHEMA, lambda d: bool(d["same"]))
            except InvalidReply:
                answers[key] = False
        return answers[key]

    return same


# ---------- stories already published ----------


@dataclass(frozen=True)
class Published:
    """A story of an earlier issue."""

    slug: str
    number: int
    position: int
    article_id: int | None
    url: str
    headline: str
    body: str

    @property
    def label(self) -> str:
        return f"issue {self.number} ({self.slug}) story {self.position}: {self.headline}"


def load_published(
    conn: sqlite3.Connection, week: str, issues: int = PUBLISHED_ISSUES
) -> list[Published]:
    """The stories of the last `issues` issues before `week`, newest first."""
    rows = conn.execute(
        """SELECT i.slug, i.number, s.position, s.article_id, COALESCE(s.source_url, '') AS url,
                  COALESCE(s.headline_en, s.headline_ar, '') AS headline,
                  COALESCE(s.body_en, s.body_ar, '') AS body
           FROM stories s JOIN issues i ON i.id = s.issue_id
           WHERE i.slug IN (SELECT slug FROM issues WHERE slug < ? ORDER BY slug DESC LIMIT ?)
           ORDER BY i.slug DESC, s.position""",
        (week, issues),
    ).fetchall()
    return [Published(**dict(r)) for r in rows]


@dataclass(frozen=True)
class Repeat:
    """The model's answer: which earlier story it repeats (None: none), and what is new."""

    of: Published | None
    new_development: bool
    whats_new: str


def parse_repeat(data: dict[str, Any], published: Sequence[Published]) -> Repeat:
    n = data["same_as"]
    if isinstance(n, bool) or not isinstance(n, int):
        raise InvalidReply(f"same_as is not a number: {n!r}")
    of = published[n - 1] if 1 <= n <= len(published) else None
    new = data["new_development"] is True and of is not None
    return Repeat(of, new, " ".join(str(data.get("whats_new") or "").split()) if new else "")


def published_list(published: Sequence[Published]) -> str:
    return "\n".join(
        f"[{i}] {p.slug}: {p.headline}. {' '.join(p.body.split()[:40])}"
        for i, p in enumerate(published, 1)
    )


class RepeatCheck:
    """Is a candidate already published? Called by pick_top for each would-be pick: the same
    article or link is a repeat outright; otherwise the model compares it with every earlier
    story at once. A repeat that reports a new development is kept, and `notes` says what is
    new (article id -> line). Answers are kept for the run (picking runs again after a swap)."""

    def __init__(self, llm: LLM, template: str, published: Sequence[Published]) -> None:
        self.llm, self.template, self.published = llm, template, list(published)
        self.answers: dict[int, str | None] = {}
        self.notes: dict[int, str] = {}

    def __call__(self, a: Article) -> str | None:
        if a.id not in self.answers:
            self.answers[a.id] = self._check(a)
        return self.answers[a.id]

    def _check(self, a: Article) -> str | None:
        for p in self.published:
            if (p.article_id and p.article_id == a.id) or (p.url and p.url == a.url):
                return f"the same article as {p.label}"
        if not self.published:
            return None
        prompt = render(
            self.template,
            published=published_list(self.published),
            title=a.title,
            published_at=a.published_at[:10],
            lead=a.lead or a.summary or NO_LEAD,
        )
        try:
            r = ask_json(self.llm, prompt, REPEAT_SCHEMA, lambda d: parse_repeat(d, self.published))
        except InvalidReply as e:
            log.warning("Repeat check failed (kept): %s (%s)", a.title, e)
            return None
        if r.of is None:
            return None
        if r.new_development:
            note = f"new development since {r.of.label}: {r.whats_new or 'not said'}"
            self.notes[a.id] = note
            log.info("Kept (%s): %s", note, a.title)
            return None
        return f"same event as {r.of.label}"


# ---------- database ----------


def load_articles(conn: sqlite3.Connection, week: str) -> list[Article]:
    rows = conn.execute(
        """SELECT a.id, a.title, COALESCE(a.summary, '') AS summary, a.url, a.lang,
                  s.name AS source, COALESCE(a.publisher, s.name) AS publisher, s.region,
                  CAST(s.weight AS INTEGER) AS weight, a.coverage, a.published_at,
                  s.url AS feed_url, a.page_date
           FROM articles a JOIN sources s ON s.id = a.source_id
           WHERE a.week = ? AND a.status IN ('candidate', 'ranked', 'rejected', 'picked')
           ORDER BY a.published_at DESC""",
        (week,),
    ).fetchall()
    return [Article(**dict(r)) for r in rows]


def clear_scores(conn: sqlite3.Connection, week: str) -> None:
    """Forget the week's scores from earlier runs, so an article this run does not score shows
    no score at all (the score_cache keeps them for reuse)."""
    conn.execute(
        "UPDATE articles SET scores_json = NULL, score_total = NULL, status = 'candidate' "
        "WHERE week = ? AND status IN ('candidate', 'ranked', 'rejected', 'picked')",
        (week,),
    )
    conn.commit()


def cached_triage(conn: sqlite3.Connection, ids: Sequence[int], key: str) -> dict[int, int]:
    if not ids:
        return {}
    rows = conn.execute(
        f"SELECT article_id, importance FROM triage_cache WHERE cache_key = ? "
        f"AND article_id IN ({','.join('?' * len(ids))})",
        [key, *ids],
    )
    return {r["article_id"]: r["importance"] for r in rows}


def save_triage(conn: sqlite3.Connection, importance: Mapping[int, int], key: str) -> None:
    conn.executemany(
        "INSERT OR REPLACE INTO triage_cache (article_id, cache_key, importance) VALUES (?, ?, ?)",
        [(aid, key, imp) for aid, imp in importance.items()],
    )
    conn.commit()


def cached_triage_run(
    conn: sqlite3.Connection,
    llm: LLM,
    model: str,
    template: str,
    articles: Sequence[Article],
    sector: Sector,
    outlets: Mapping[str, str],
    window: str = "the last 7 days",
) -> dict[int, int]:
    """Triage, reusing triage_cache: only headlines never triaged with this model, prompt and
    outlet list go to the model."""
    key = f"{sector.id}:{model}:{prompt_version(template)}:{outlets_version()}"
    importance = cached_triage(conn, [a.id for a in articles], key)
    todo = [a for a in articles if a.id not in importance]
    log.info("Triage with %s: %d headlines cached, %d to read", model, len(importance), len(todo))
    if todo:
        new = triage(llm, template, todo, outlets, window)
        save_triage(conn, new, key)
        importance.update(new)
    return importance


def cached_scores(
    conn: sqlite3.Connection, article_id: int, key: str, weights: Mapping[str, int]
) -> Scores | None:
    row = conn.execute(
        "SELECT scores_json FROM score_cache WHERE article_id = ? AND cache_key = ?",
        (article_id, key),
    ).fetchone()
    if not row:
        return None
    data = json.loads(row["scores_json"])
    values = {}
    for f in fields(Scores):
        if f.name in ("weights", "reminder"):  # reminder: re-applied by mark_reminder each run
            continue
        if f.name in data:
            values[f.name] = data[f.name]
        elif f.default is MISSING:
            return None
    return Scores(**values, weights=weights)


def save_scores(
    conn: sqlite3.Connection, a: Article, s: Scores, key: str, cache: bool = True
) -> None:
    """This run's scores into articles; with cache=True also into score_cache for reruns."""
    status = "rejected" if s.rejected else "ranked"
    payload = json.dumps(
        {
            **{f.name: getattr(s, f.name) for f in fields(s) if f.name != "weights"},
            "weights": dict(s.weights),
            "total": s.total,
            "cache_key": key,
        },
        ensure_ascii=False,
    )
    conn.execute(
        "UPDATE articles SET scores_json = ?, score_total = ?, status = ? WHERE id = ?",
        (payload, s.total, status, a.id),
    )
    if cache:
        conn.execute(
            "INSERT OR REPLACE INTO score_cache (article_id, cache_key, scores_json) "
            "VALUES (?, ?, ?)",
            (a.id, key, payload),
        )
    conn.commit()


def mark_picked(conn: sqlite3.Connection, r: Ranked) -> bool:
    """Mark a pick. Without full text, fall back to the feed summary (flagged). True if full."""
    if full_text(conn, r.article):
        conn.execute("UPDATE articles SET status = 'picked' WHERE id = ?", (r.article.id,))
        conn.commit()
        return True
    log.warning("FLAG full text failed, using feed summary: %s", r.article.title)
    conn.execute(
        "UPDATE articles SET text = ?, text_source = 'summary', status = 'picked' WHERE id = ?",
        (r.article.summary or r.article.title, r.article.id),
    )
    conn.commit()
    return False


# ---------- main ----------


def apply_topic_filter(
    conn: sqlite3.Connection, articles: list[Article], topic: TopicFilter
) -> list[Article]:
    """Drop candidates that fail the sector's keyword filter (marked skipped)."""
    kept, dropped = [], []
    for a in articles:
        (dropped if topic.reason(a.title, a.summary) else kept).append(a)
    if dropped:
        conn.executemany(
            "UPDATE articles SET status = 'skipped' WHERE id = ?", [(a.id,) for a in dropped]
        )
        conn.commit()
        log.info("Keyword filter dropped %d candidates; %d left", len(dropped), len(kept))
    return kept


class Timer:
    """Seconds per step, in order."""

    def __init__(self) -> None:
        self.steps: dict[str, float] = {}
        self._last = time.monotonic()

    def lap(self, step: str) -> float:
        now = time.monotonic()
        self.steps[step] = self.steps.get(step, 0.0) + now - self._last
        self._last = now
        return self.steps[step]

    @property
    def total(self) -> float:
        return sum(self.steps.values())


def _rank(
    conn: sqlite3.Connection,
    llm: Ollama,
    triage_llm: Ollama,
    articles: list[Article],
    sector: Sector,
    score_all: bool,
    limit: int,
    run_id: int | None,
    timer: Timer,
    window: Window,
) -> list[Ranked]:
    rank_tpl, triage_tpl = load_prompt("rank.txt", sector), load_prompt("triage.txt", sector)
    outlets = load_outlets()
    week_text = window_text(window.start, window.end)
    # The filled-in template includes the sector's words, so a pack edit re-scores. The home
    # country's +1 is stored with the scores, so it is part of the key too.
    cache_key = (
        f"{sector.id}:{llm.model}:{prompt_version(rank_tpl)}:{outlets_version()}"
        f":home={sector.primary_country}"
    )
    if score_all or len(articles) <= limit:
        todo = list(articles)
    else:
        importance = cached_triage_run(
            conn, triage_llm, triage_llm.model, triage_tpl, articles, sector, outlets, week_text
        )
        todo = shortlist(articles, importance, limit)
        log.info(
            "Triage kept %d; scoring the top %d (%.0fs)",
            sum(1 for v in importance.values() if v > 0),
            len(todo),
            timer.lap("triage"),
        )

    todo = fetch_leads(conn, todo)
    shortlisted = len(todo)
    todo = drop_stale(conn, todo, window.start.date())
    stale = shortlisted - len(todo)
    timer.lap("opening paragraphs")
    ranked: list[Ranked] = []
    failed = 0
    for i, a in enumerate(todo, 1):
        key = f"{cache_key}:{'lead' if a.lead else 'headline'}"
        scores = cached_scores(conn, a.id, key, sector.score_weights)
        if scores is None:
            try:
                scores = score_article(llm, rank_tpl, a, sector, outlets, week_text)
            except InvalidReply as e:
                failed += 1
                log.warning("Skipped (invalid JSON after retries): %s (%s)", a.title, e)
                conn.execute("UPDATE articles SET status = 'skipped' WHERE id = ?", (a.id,))
                conn.commit()
                continue
        save_scores(conn, a, scores, key)  # the model's scores: the cache keeps them as they are
        marked = mark_reminder(scores, article_text(conn, a), sector)
        if marked is not scores:
            log.info("Reminder, not news (no change word): %s", a.title)
            save_scores(conn, a, marked, key, cache=False)
        ranked.append(Ranked(a, marked))
        if i % 10 == 0:
            log.info("Scored %d/%d", i, len(todo))

    timer.lap("scoring")
    rejected = [r for r in ranked if r.scores.rejected]
    log.info(
        "Scored %d, rejected %d (ads %d, minor updates %d, evergreen %d, reminders %d), capped "
        "out of scope %d, invalid JSON %d; old stories re-dated by their feed %d",
        len(ranked),
        len(rejected),
        sum(r.scores.is_ad for r in ranked),
        sum(r.scores.is_minor and not r.scores.is_ad for r in ranked),
        sum(r.scores.rejected == EVERGREEN for r in ranked),
        sum(r.scores.rejected == REMINDER for r in ranked),
        sum("capped at" in r.scores.reason for r in ranked),
        failed,
        stale,
    )

    same_story = make_same_story(llm, load_prompt("same_story.txt", sector))
    country_tpl = load_prompt("country_check.txt", sector)
    published = load_published(conn, window.week)
    repeat = RepeatCheck(llm, load_prompt("already_published.txt", sector), published)
    log.info("Checking picks against %d stories of earlier issues", len(published))

    def pick(pool: list[Ranked]) -> list[Ranked]:
        return pick_top(pool, same_story, max_outside_gulf=sector.max_non_gulf_picks, repeat=repeat)

    def country_of(a: Article) -> str | None:
        text = full_text(conn, a)
        if not text:
            return None
        try:
            return check_country(llm, country_tpl, a, text)
        except InvalidReply:
            return None

    picks, rescored = verify_picks(ranked, pick, country_of, sector.countries_in_scope)
    for r in rescored:  # this run only: the cache keeps the first score
        save_scores(conn, r.article, r.scores, "full-text-check", cache=False)
    for i, r in enumerate(picks):  # a repeat kept for its new development says what is new
        note = repeat.notes.get(r.article.id)
        if note:
            picks[i] = Ranked(r.article, replace(r.scores, reason=f"{r.scores.reason} [{note}]"))
            save_scores(conn, r.article, picks[i].scores, "repeat-check", cache=False)
    skipped = sum(1 for v in repeat.answers.values() if v)
    if len(picks) < TOP_N:
        log.warning("Only %d picks (need %d).", len(picks), TOP_N)
    full = sum(mark_picked(conn, r) for r in picks)
    timer.lap("picking + full-text checks")

    conn.execute(
        "UPDATE runs SET status = 'ok', message = ?, "
        "finished_at = strftime('%Y-%m-%dT%H:%M:%SZ', 'now') WHERE id = ?",
        (
            f"candidates {len(articles)}, scored {len(ranked)}, picks {len(picks)}, "
            f"re-scored after full-text check {len(rescored)}, "
            f"old stories re-dated {stale}, already published {skipped}, "
            f"full text {full}/{len(picks)}, "
            + ", ".join(f"{k} {v:.0f}s" for k, v in timer.steps.items()),
            run_id,
        ),
    )
    conn.commit()
    return picks


def run(week: str | None, score_all: bool, limit: int, sector: Sector) -> int:
    settings = load_settings()
    tz = ZoneInfo(settings.timezone)
    window = week_window(week, datetime.now(tz), tz)
    llm = Ollama(settings)
    triage_llm = Ollama(settings, model=settings.triage)
    timer = Timer()

    with connect(sector.db_path) as conn:
        articles = load_articles(conn, window.week)
        if not articles:
            log.error(
                "No candidates for sector %s, issue %s. Run make fetch SECTOR=%s first.",
                sector.id,
                window.week,
                sector.id,
            )
            return 1
        clear_scores(conn, window.week)
        run_id = conn.execute(
            "INSERT INTO runs (step, week) VALUES ('rank', ?)", (window.week,)
        ).lastrowid
        conn.commit()
        log.info(
            "Sector %s | issue %s: %d candidates, scoring model %s, triage model %s",
            sector.id,
            window.week,
            len(articles),
            llm.model,
            triage_llm.model,
        )
        articles = apply_topic_filter(conn, articles, TopicFilter.for_sector(sector))
        timer.lap("keyword filter")

        try:
            picks = _rank(
                conn, llm, triage_llm, articles, sector, score_all, limit, run_id, timer, window
            )
        except Exception as e:
            conn.execute(
                "UPDATE runs SET status = 'failed', message = ?, "
                "finished_at = strftime('%Y-%m-%dT%H:%M:%SZ', 'now') WHERE id = ?",
                (f"{e.__class__.__name__}: {e}"[:300], run_id),
            )
            conn.commit()
            raise
        print_picks(conn, picks, window.week, sector)
        print_times(timer, triage_llm.model, llm.model)
    return 0 if len(picks) == TOP_N else 1


def print_picks(
    conn: sqlite3.Connection, picks: Sequence[Ranked], week: str, sector: Sector
) -> None:
    w = sector.score_weights
    formula = " + ".join(f"{w[k]} x {k}" for k in SCORE_KEYS if w[k])
    print(f"\nTop {len(picks)} for sector {sector.id}, issue {week}")
    print(f"(total = {formula}, max {sector.max_total})")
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
            f"   total {s.total}/{sector.max_total} | gulf {s.gulf_relevance}, impact {s.impact}, "
            f"novelty {s.novelty}, simplicity {s.simplicity}"
        )
        print(
            f"   topic_type {s.topic_type} | country {s.country}, "
            f"{'Gulf' if s.is_gulf else 'outside Gulf'}"
        )
        print(f"   reason: {s.reason}")
        print(f"   scored from: {'title + opening paragraphs' if s.lead_used else 'title only'}")
        print(f"   text: {row['text_source']} ({row['chars']} chars){flag}")
        print(f"   {row['canonical_url']}")


def print_times(timer: Timer, triage_model: str, score_model: str) -> None:
    models = {"triage": triage_model, "scoring": score_model}
    print("\nTime per step")
    for step, secs in timer.steps.items():
        model = f"  ({models[step]})" if step in models else ""
        print(f"   {step:<28} {secs:7.1f}s{model}")
    print(f"   {'total':<28} {timer.total:7.1f}s")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--week", help="issue Sunday, YYYY-MM-DD (default: this week)")
    ap.add_argument("--all", action="store_true", help="score every candidate (no triage)")
    ap.add_argument("--limit", type=int, default=SHORTLIST, help="stories to score after triage")
    ap.add_argument("--sector", help="sector id (default: SECTOR from .env)")
    args = ap.parse_args(argv)
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
        datefmt="%H:%M:%S",
    )
    logging.getLogger("httpx").setLevel(logging.WARNING)
    try:
        return run(args.week or None, args.all, args.limit, load_active(args.sector))
    except SectorError as e:
        log.error("%s", e)
        return 2
    except ValueError as e:
        log.error("%s", e)
        return 2
    except httpx.HTTPError as e:
        log.error("Ollama call failed (%s). Is Ollama running? Try: make doctor", e)
        return 3


if __name__ == "__main__":
    sys.exit(main())
