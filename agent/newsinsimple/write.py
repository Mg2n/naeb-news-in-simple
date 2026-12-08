"""Write step: turn the week's 3 picks into an Arabic and an English edition, then check them.

    python -m newsinsimple.write                 # write this week's picks (after make rank)
    python -m newsinsimple.write --pipeline      # make draft: fetch, rank, write and check
    python -m newsinsimple.write --week 2026-11-29 --sector ID
    python -m newsinsimple.write --story 3           # rewrite story 3, keep 1 and 2

Exit 0 when the draft was produced, even when checks fail ("Draft ready: N failures to
review"); non-zero when a step crashes or there is nothing to draft.

Each language is written from the article's facts with its own prompt (prompts/write_ar.txt,
write_en.txt), never translated from the other. A reply that breaks a rule the code can see
(too long, a number not in the article, English in the Arabic) is sent back once or twice with
the problems listed. Then: an intro line and a meme caption (prompts/intro_meme.txt), a
factcheck of every body (prompts/factcheck.txt) and the checks in checks.py.

Output: the issue and its stories in the database (status draft; slug = the issue's Sunday),
data/<sector>/output/<slug>/content.json and report.md. Nothing is sent: a founder reviews and
approves in the review app.
"""

from __future__ import annotations

import argparse
import json
import logging
import re
import sqlite3
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import httpx

from newsinsimple import fetch, rank
from newsinsimple.checks import (
    HEADLINE_PROBLEM,
    MAX_HEADLINE_WORDS,
    MAX_INTRO_WORDS,
    NEW_FACT,
    CheckReport,
    Claim,
    IntroCheck,
    Mismatch,
    StoryDraft,
    Written,
    count_words,
    crosslang,
    domains_in,
    evidence_in,
    factcheck,
    format_numbers,
    intro_check,
    local_problems,
    numbers_in,
    quote_in_text,
    run_checks,
    same_event,
)
from newsinsimple.config import PROMPTS_DIR, load_settings
from newsinsimple.db import connect
from newsinsimple.fetch import week_window
from newsinsimple.ollama import LLM, InvalidReply, Ollama, ask_json, load_prompt, render
from newsinsimple.rank import TOP_N, Timer
from newsinsimple.sector import Sector, SectorError, load_active
from newsinsimple.sources import bare_domain, load_outlet_names, outlet_for_url

log = logging.getLogger("write")

LANGS = ("ar", "en")
MAX_TEXT_CHARS = 5000  # article text given to the writer (and the factcheck)
REWRITES = 2  # extra attempts when a reply breaks a rule the code can check

WRITE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "headline": {"type": "string"},
        "body": {"type": "string"},
        "why": {"type": "string"},
        "evidence": {"type": "string"},
    },
    "required": ["headline", "body", "why", "evidence"],
}
HEADLINE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {"headline": {"type": "string"}},
    "required": ["headline"],
}
HEADLINE_TRIES = 2  # shortening attempts for a headline still too long after the rewrites
LANG_NAMES = {"ar": "Arabic (simple Modern Standard Arabic)", "en": "English"}
_CAPTION = {
    "type": "object",
    "properties": {"top_text": {"type": "string"}, "bottom_text": {"type": "string"}},
    "required": ["top_text", "bottom_text"],
}


def intro_schema(templates: Sequence[str]) -> dict[str, Any]:
    template: dict[str, Any] = {"type": "string"}
    if templates:
        template["enum"] = list(templates)
    option = {
        "type": "object",
        "properties": {
            "template": template,
            "idea": {"type": "string"},
            "en": _CAPTION,
            "ar": _CAPTION,
            "funny": {"type": "integer", "minimum": 1, "maximum": 10},
        },
        "required": ["template", "idea", "en", "ar", "funny"],
    }
    return {
        "type": "object",
        "properties": {
            "intro_en": {"type": "string"},
            "intro_ar": {"type": "string"},
            "memes": {"type": "array", "items": option, "minItems": 3, "maxItems": 3},
        },
        "required": ["intro_en", "intro_ar", "memes"],
    }


# ---------- the picks ----------


@dataclass(frozen=True)
class Pick:
    article_id: int
    title: str
    text: str
    text_source: str
    published_at: str | None
    url: str
    publisher: str
    lang: str
    scores: dict[str, Any]

    @property
    def facts(self) -> str:
        return f"{self.title}\n{self.text}"

    @property
    def country(self) -> str:
        """Where the story happens, from the rank step's scores ("" when unknown)."""
        return str(self.scores.get("country") or "").upper()

    @property
    def topic_type(self) -> str:
        """The rank step's topic type ("other" when unknown)."""
        return str(self.scores.get("topic_type") or "other")


def load_picks(conn: sqlite3.Connection, week: str) -> list[Pick]:
    """The week's picks from the rank step, best first."""
    rows = conn.execute(
        """SELECT a.id, a.title, COALESCE(a.text, a.summary, a.title) AS text,
                  COALESCE(a.text_source, 'summary') AS text_source, a.published_at,
                  COALESCE(a.canonical_url, a.url) AS url,
                  COALESCE(a.publisher, s.name) AS publisher, a.lang, a.scores_json
           FROM articles a JOIN sources s ON s.id = a.source_id
           WHERE a.week = ? AND a.status = 'picked'
           ORDER BY a.score_total DESC, a.published_at DESC
           LIMIT ?""",
        (week, TOP_N),
    ).fetchall()
    return [
        Pick(
            article_id=r["id"],
            title=r["title"],
            text=r["text"],
            text_source=r["text_source"],
            published_at=r["published_at"],
            url=r["url"],
            publisher=r["publisher"],
            lang=r["lang"] or "",
            scores=json.loads(r["scores_json"]) if r["scores_json"] else {},
        )
        for r in rows
    ]


def home_first(picks: Sequence[Pick], home: str) -> tuple[list[Pick], str]:
    """The best story in the sector's primary_country leads the issue, even when a story from
    elsewhere scores higher; the others keep their score order. Returns the order and a note
    for report.md ("" when nothing moved)."""
    home = home.upper()
    at = next((i for i, p in enumerate(picks) if p.country == home), None)
    if not at:  # None: no home story; 0: it already leads
        return list(picks), ""
    lead = picks[at]
    order = [lead, *picks[:at], *picks[at + 1 :]]
    total = lead.scores.get("total", "?")
    above = ", ".join(f"{p.title} ({p.country or '?'}, {p.scores.get('total', '?')})"
                      for p in picks[:at])  # fmt: skip
    note = (f"{home} story moved to 1 (was {at + 1}): {lead.title} (score {total}); "
            f"it now leads ahead of {above}")  # fmt: skip
    return order, note


def in_previous_order(picks: Sequence[Pick], previous: dict[str, Any]) -> list[Pick]:
    """The picks in the order of the previous draft (for --story), so regenerating one story
    never reorders a draft written before the order rules changed."""
    ids = [s.get("article_id") for s in previous["en"]["stories"]]
    return sorted(picks, key=lambda p: ids.index(p.article_id))


# ---------- writing ----------


def style_guide(sector: Sector, lang: str) -> str:
    """The shared style rules (agent/prompts/style_<lang>.md) plus the sector's examples."""
    shared = (PROMPTS_DIR / f"style_{lang}.md").read_text(encoding="utf-8").strip()
    examples = sector.style_examples(lang)
    return f"{shared}\n\n{examples}" if examples else shared


def parse_written(data: dict[str, Any]) -> Written:
    """The writer's reply. The source name is not the model's to write: it comes from
    agent/outlets.yaml later."""
    headline = " ".join(str(data["headline"]).split())
    body = " ".join(str(data["body"]).split())
    if not headline or not body:
        raise InvalidReply("empty headline or body")
    return Written(headline, body, "")


@dataclass(frozen=True)
class Why:
    """The writer's "why it matters" sentence and the article passage it quoted for it. The
    sentence is kept only when the passage is really in the article (checks.evidence_in)."""

    sentence: str
    evidence: str
    found: bool
    supported: bool | None = None  # the model's answer; None: not asked or no answer
    reason: str = ""

    @property
    def kept(self) -> bool:
        return bool(self.sentence) and self.found and self.supported is not False

    def line(self) -> str:
        if not self.sentence:
            return "none written (plain facts only)"
        if not self.found:
            given = f"evidence given: {self.evidence!r}" if self.evidence else "no evidence given"
            return f"DROPPED, its evidence is not in the article: {self.sentence!r}; {given}"
        if self.supported is False:
            return (
                f"DROPPED, the evidence does not support it ({self.reason}): "
                f"{self.sentence!r}; evidence: {self.evidence!r}"
            )
        support = {True: f"supported ({self.reason})", None: "support not checked"}
        return f"kept, {support[self.supported]}; evidence: {self.evidence!r}"


@dataclass(frozen=True)
class Reply:
    written: Written  # the body holds only what happened
    why: str
    evidence: str


def parse_reply(data: dict[str, Any]) -> Reply:
    """The writer's reply: headline, body (what happened), why and its evidence (both may be
    empty)."""
    w = parse_written(data)
    why = " ".join(str(data.get("why") or "").split())
    evidence = " ".join(str(data.get("evidence") or "").split())
    return Reply(w, why, evidence)


SUPPORT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {"supported": {"type": "boolean"}, "reason": {"type": "string"}},
    "required": ["supported", "reason"],
}


def support_why(llm: LLM, template: str, why: Why, title: str) -> Why:
    """Ask the model whether the evidence supports the why-it-matters sentence. No answer
    leaves `supported` None: the sentence is kept and the factcheck still reads it."""
    prompt = render(template, claim=why.sentence, evidence=why.evidence, title=title)
    try:
        ok, reason = ask_json(
            llm, prompt, SUPPORT_SCHEMA, lambda d: (bool(d["supported"]), str(d["reason"]))
        )
    except (InvalidReply, httpx.HTTPError) as e:
        log.warning("Support check failed for %r: %s", why.sentence[:50], e)
        return replace(why, reason="the model did not answer")
    return replace(why, supported=ok, reason=" ".join(reason.split()))


def with_why(
    reply: Reply, article: str, judge: Callable[[Why], Why] | None = None
) -> tuple[Written, Why]:
    """The body with the why-it-matters sentence added when its evidence is in the article
    and `judge` (the support check) does not reject it; otherwise the plain facts."""
    why = Why(reply.why, reply.evidence, evidence_in(reply.evidence, article))
    if judge and why.sentence and why.found:
        why = judge(why)
    w = reply.written
    if why.kept:
        w = Written(w.headline, f"{w.body.rstrip()} {why.sentence}", w.source_name)
    return w, why


def feedback_text(previous: Written, problems: Sequence[str]) -> str:
    listed = "\n".join(f"- {p}" for p in problems)
    return (
        "Your previous answer broke these rules. Write it again and fix them:\n"
        f"{listed}\n"
        f"Previous headline: {previous.headline}\n"
        f"Previous body: {previous.body}"
    )


def claim_feedback(c: Claim) -> str:
    return (
        f"The article does not support this: {c.claim!r}. Remove it, or say only what the "
        "article says. Do not say the news applies to people or places the article does not "
        "mention."
    )


@dataclass(frozen=True)
class WritePrompts:
    write: str  # write_<lang>.txt with the style guide filled in
    factcheck: str | None = None  # None: no factcheck while writing (tests)
    headline: str | None = None  # headline_short.txt; None: no shortening
    support: str | None = None  # why_support.txt; None: evidence is only matched, not judged


@dataclass(frozen=True)
class WriteResult:
    written: Written
    attempts: int
    problems_left: list[str]
    claims: list[Claim] | None = None  # factcheck of the final text; None if it did not run
    headline_shortened: bool = False
    why: Why | None = None  # None: kept from a previous draft


def _factcheck(llm: LLM, prompts: WritePrompts, w: Written, pick: Pick) -> list[Claim] | None:
    if not prompts.factcheck:
        return None
    try:
        return factcheck(llm, prompts.factcheck, w, pick.title, pick.text[:MAX_TEXT_CHARS])
    except (InvalidReply, httpx.HTTPError) as e:
        log.warning("Factcheck failed for %r: %s", pick.title[:50], e)
        return None


def write_story(
    llm: LLM,
    prompts: WritePrompts | str,
    pick: Pick,
    lang: str,
    feedback: str = "",
    checker: LLM | None = None,
) -> WriteResult:
    """Write one story in one language. The why-it-matters sentence is kept only when its
    evidence is in the article. A reply that breaks a rule the code can see, or that the
    factcheck (run by `checker`, default `llm`) flags, is sent back with the problems
    (REWRITES times at most). A headline still too long after that gets a dedicated
    shortening prompt."""
    if isinstance(prompts, str):
        prompts = WritePrompts(prompts)
    checker = checker or llm
    article = f"{pick.title}\n{pick.text}"
    support_tpl = prompts.support

    def judge(why: Why) -> Why:
        return support_why(checker, support_tpl, why, pick.title) if support_tpl else why

    problems: list[str] = []
    claims: list[Claim] | None = None
    written: Written | None = None
    why: Why | None = None
    attempt = 0
    for attempt in range(1, REWRITES + 2):
        prompt = render(
            prompts.write,
            title=pick.title,
            source=pick.publisher,
            published=(pick.published_at or "unknown")[:10],
            text=pick.text[:MAX_TEXT_CHARS],
            feedback=feedback,
        )
        written, why = with_why(ask_json(llm, prompt, WRITE_SCHEMA, parse_reply), article, judge)
        if why.sentence and not why.kept:
            log.info("Story %r (%s): why dropped, %s", pick.title[:50], lang, why.line())
        problems = local_problems(written, lang, pick.facts, pick.country)
        claims = None
        if not [p for p in problems if not p.startswith(HEADLINE_PROBLEM)]:
            claims = _factcheck(checker, prompts, written, pick)
            problems += [claim_feedback(c) for c in claims or [] if c.flagged]
        if not problems:
            break
        log.info("Story %r (%s) attempt %d: %s", pick.title[:50], lang, attempt, problems)
        feedback = feedback_text(written, problems)
    assert written is not None

    shortened = False
    if count_words(written.headline) > MAX_HEADLINE_WORDS and prompts.headline:
        short = shorten_headline(llm, prompts.headline, written, lang, pick.facts, pick.country)
        if short:
            written, shortened = Written(short, written.body, written.source_name), True
            problems = [p for p in problems if not p.startswith(HEADLINE_PROBLEM)]
            claims = None  # the headline changed: check again below
    if claims is None:  # always check the final text, even when other problems are left
        claims = _factcheck(checker, prompts, written, pick)
    left = [p for p in problems if not p.startswith("The article does not support")]
    left += [claim_feedback(c) for c in claims or [] if c.flagged]
    return WriteResult(written, attempt, left, claims, shortened, why)


def shorten_headline(
    llm: LLM, template: str, w: Written, lang: str, facts: str, country: str | None = None
) -> str | None:
    """A headline of at most MAX_HEADLINE_WORDS words that keeps the rules, or None."""
    for _ in range(HEADLINE_TRIES):
        prompt = render(
            template,
            max_words=MAX_HEADLINE_WORDS,
            language=LANG_NAMES[lang],
            words=count_words(w.headline),
            headline=w.headline,
            body=w.body,
        )
        try:
            short = ask_json(
                llm, prompt, HEADLINE_SCHEMA, lambda d: " ".join(str(d["headline"]).split())
            )
        except InvalidReply:
            continue
        candidate = Written(short, w.body, w.source_name)
        if short and not local_problems(candidate, lang, facts, country):
            log.info("Headline shortened: %r -> %r", w.headline, short)
            return short
    log.warning("Headline still over %d words: %r", MAX_HEADLINE_WORDS, w.headline)
    return None


# ---------- Arabic proofreading ----------


def proofread_schema(keys: Sequence[str]) -> dict[str, Any]:
    return {
        "type": "object",
        "properties": {
            "texts": {
                "type": "object",
                "properties": {k: {"type": "string"} for k in keys},
                "required": list(keys),
            }
        },
        "required": ["texts"],
    }


def proofread_ok(before: str, after: str) -> bool:
    """The proofread text may fix grammar only: same numbers, same Latin words, about the same
    length, and almost the same words."""
    if not after.strip():
        return False

    def nums(t: str) -> list[str]:
        return sorted(c for _, canon, _ in numbers_in(t) for c in canon)

    def latin(t: str) -> list[str]:
        return sorted(re.findall(r"[A-Za-z][A-Za-z0-9.\-]*", t))

    nb, na = count_words(before), count_words(after)
    return (
        nums(before) == nums(after)
        and latin(before) == latin(after)
        and 0.8 * nb <= na <= 1.25 * nb + 1
        and quote_in_text(after, before, 0.6)
        and quote_in_text(before, after, 0.6)
    )


@dataclass(frozen=True)
class Proofread:
    texts: dict[str, str]
    changed: dict[str, tuple[str, str]]  # key: (before, after) for each accepted change
    rejected: dict[str, str]  # key: the rejected proposal (it changed facts or length)


def proofread_ar(llm: LLM, template: str, texts: dict[str, str]) -> Proofread:
    """Grammar and agreement only. A proposal that changes numbers, names or length is
    rejected and the text kept."""
    texts = {k: v for k, v in texts.items() if v.strip()}
    if not texts:
        return Proofread({}, {}, {})
    prompt = render(template, texts=json.dumps(texts, ensure_ascii=False, indent=1))
    try:
        reply = ask_json(llm, prompt, proofread_schema(list(texts)), lambda d: d["texts"])
    except (InvalidReply, httpx.HTTPError) as e:
        log.warning("Proofreading failed: %s", e)
        return Proofread(dict(texts), {}, {})
    out, changed, rejected = dict(texts), {}, {}
    for k, before in texts.items():
        after = " ".join(str(reply.get(k, "")).split()) if isinstance(reply, dict) else ""
        if not after or after == before:
            continue
        if proofread_ok(before, after):
            out[k], changed[k] = after, (before, after)
        else:
            rejected[k] = after
    return Proofread(out, changed, rejected)


# ---------- Arabic and English agree ----------

CROSSLANG_FIXES = 1  # rounds of rewriting the wrong version when the two disagree


def mismatch_feedback(m: Mismatch, lang: str) -> str:
    mine = m.ar if lang == "ar" else m.en
    other = m.en if lang == "ar" else m.ar
    return (
        f"This sentence disagrees with the article ({m.aspect}): {mine!r}. "
        f"The article says: {m.article!r}. The other edition says: {other!r}. "
        "Write the fact exactly as the article has it."
    )


@dataclass(frozen=True)
class MemeOption:
    template: str
    idea: str
    en: dict[str, str]
    ar: dict[str, str]
    funny: int


@dataclass(frozen=True)
class IntroMeme:
    intro_ar: str
    intro_en: str
    template: str
    meme_ar: dict[str, str]
    meme_en: dict[str, str]
    options: tuple[MemeOption, ...] = ()
    chosen: int = 0  # index of the picked option


MEME_OPTIONS = 3


def _caption(v: Any) -> dict[str, str]:
    if not isinstance(v, dict):
        raise InvalidReply("meme caption is not an object")
    out = {k: " ".join(str(v.get(k, "")).split()) for k in ("top_text", "bottom_text")}
    if not any(out.values()):
        raise InvalidReply("empty meme caption")
    return out


def parse_intro_meme(data: dict[str, Any], templates: Sequence[str]) -> IntroMeme:
    """The intro lines and the funniest of the meme options (by the model's own rating;
    the first one wins a tie)."""
    intro_ar, intro_en = (" ".join(str(data[k]).split()) for k in ("intro_ar", "intro_en"))
    if not intro_ar or not intro_en:
        raise InvalidReply("empty intro")
    raw = data["memes"]
    if not isinstance(raw, list) or not raw:
        raise InvalidReply("no meme options")
    options = []
    for it in raw[:MEME_OPTIONS]:
        if not isinstance(it, dict):
            continue
        template = str(it.get("template", "")).strip()
        if templates and template not in templates:
            continue
        try:
            funny = max(1, min(10, int(it.get("funny", 1))))
        except (TypeError, ValueError):
            funny = 1
        idea = " ".join(str(it.get("idea", "")).split())
        options.append(
            MemeOption(template, idea, _caption(it.get("en")), _caption(it.get("ar")), funny)
        )
    if not options:
        raise InvalidReply("no valid meme option")
    best = max(range(len(options)), key=lambda i: (options[i].funny, -i))
    b = options[best]
    return IntroMeme(intro_ar, intro_en, b.template, b.ar, b.en, tuple(options), best)


def write_intro_meme(
    llm: LLM, template: str, stories: Sequence[StoryDraft], sector: Sector, feedback: str = ""
) -> IntroMeme:
    listed = "\n".join(
        f"{s.position}. English: {s.en.headline}. {s.en.body}\n"
        f"   Arabic: {s.ar.headline}. {s.ar.body}"
        for s in stories
    )
    prompt = render(template, stories=listed)
    if feedback:
        prompt = f"{prompt}\n\n{feedback}"
    return ask_json(
        llm,
        prompt,
        intro_schema(sector.meme_templates),
        lambda d: parse_intro_meme(d, sector.meme_templates),
    )


def long_intros(im: IntroMeme) -> dict[str, int]:
    """Word counts of the intros over MAX_INTRO_WORDS, by language."""
    counts = {"ar": count_words(im.intro_ar), "en": count_words(im.intro_en)}
    return {lang: n for lang, n in counts.items() if n > MAX_INTRO_WORDS}


def fit_intros(
    llm: LLM, template: str, stories: Sequence[StoryDraft], sector: Sector, im: IntroMeme
) -> IntroMeme:
    """One rewrite when an intro is over MAX_INTRO_WORDS words. Only the too-long intro is
    replaced, and only by a shorter one; the memes stay from the first reply. An intro still
    too long fails the length check."""
    long = long_intros(im)
    if not long:
        return im
    fb = "Your previous answer broke this rule. Write it again and fix it:\n" + "\n".join(
        f"- intro_{lang} had {n} words; it must have at most {MAX_INTRO_WORDS - 5}. Previous: "
        f"{im.intro_ar if lang == 'ar' else im.intro_en}"
        for lang, n in long.items()
    )
    log.info("Intro too long (%s): one rewrite", long)
    try:
        again = write_intro_meme(llm, template, stories, sector, fb)
    except InvalidReply as e:
        log.warning("Intro rewrite failed: %s", e)
        return im
    if "ar" in long and count_words(again.intro_ar) < long["ar"]:
        im = replace(im, intro_ar=again.intro_ar)
    if "en" in long and count_words(again.intro_en) < long["en"]:
        im = replace(im, intro_en=again.intro_en)
    return im


def edition_extras(im: IntroMeme | None) -> dict[str, dict[str, str]]:
    """The issue's texts outside the stories, by language, for the language check."""
    if im is None:
        return {}
    return {
        lang: {
            "intro": im.intro_ar if lang == "ar" else im.intro_en,
            "meme top text": (im.meme_ar if lang == "ar" else im.meme_en)["top_text"],
            "meme bottom text": (im.meme_ar if lang == "ar" else im.meme_en)["bottom_text"],
        }
        for lang in LANGS
    }


@dataclass(frozen=True)
class Prompts:
    write: dict[str, WritePrompts]
    proofread: str
    crosslang: str


@dataclass(frozen=True)
class Pair:
    results: dict[str, WriteResult]  # by language, after proofreading and repairs
    mismatches: list[Mismatch] | None  # the final comparison; None if it could not run
    first_mismatches: list[Mismatch]  # what the first comparison found (fixed or not)
    proofread: Proofread


def _proofread_story(llm: LLM, tpl: str, res: WriteResult) -> tuple[WriteResult, Proofread]:
    pr = proofread_ar(llm, tpl, {"headline": res.written.headline, "body": res.written.body})
    if not pr.changed:
        return res, pr
    w = Written(pr.texts["headline"], pr.texts["body"], res.written.source_name)
    return replace(res, written=w), pr


def _compare(
    llm: LLM, tpl: str, results: dict[str, WriteResult], pick: Pick
) -> list[Mismatch] | None:
    try:
        return crosslang(
            llm, tpl, results["ar"].written, results["en"].written, pick.title, pick.text
        )
    except (InvalidReply, httpx.HTTPError) as e:
        log.warning("Cross-language check failed for %r: %s", pick.title[:50], e)
        return None


def missing_domains(results: dict[str, WriteResult], article: str) -> dict[str, set[str]]:
    """By language: the article's web addresses that the other edition names and this one
    leaves out (so the reader of each language gets the same link)."""
    known = domains_in(article)
    named = {
        lang: domains_in(f"{r.written.headline} {r.written.body}") & known
        for lang, r in results.items()
    }
    return {lang: (named["en" if lang == "ar" else "ar"] - named[lang]) for lang in results}


def keep_domains(
    llm: LLM,
    prompts: Prompts,
    pick: Pick,
    results: dict[str, WriteResult],
    checker: LLM | None = None,
) -> dict[str, WriteResult]:
    """Rewrite an edition once when it leaves out a web address the other one names."""
    results = dict(results)
    for lang, domains in missing_domains(results, pick.facts).items():
        if not domains:
            continue
        log.info("Story %r (%s): adding %s", pick.title[:50], lang, sorted(domains))
        need = [
            f"The article gives the website {d} and the other edition names it: keep it in "
            "the body, written exactly as the article does (Latin letters are fine for a "
            "website)."
            for d in sorted(domains)
        ]
        fb = feedback_text(results[lang].written, need)
        fixed = write_story(llm, prompts.write[lang], pick, lang, feedback=fb, checker=checker)
        if not missing_domains({**results, lang: fixed}, pick.facts)[lang]:
            results[lang] = replace(fixed, attempts=results[lang].attempts + fixed.attempts)
    return results


def keep_pair(
    llm: LLM,
    prompts: Prompts,
    pick: Pick,
    previous: dict[str, dict[str, Any]],
    checker: LLM | None = None,
) -> Pair:
    """A story kept from the previous draft (--story rewrites another one): no rewriting,
    but its factcheck and comparison run again so the report is complete."""
    checker = checker or llm
    results = {}
    for lang in LANGS:
        w = Written(previous[lang]["headline"], previous[lang]["body"], "")
        claims = _factcheck(checker, prompts.write[lang], w, pick)
        results[lang] = WriteResult(w, 0, [], claims)
    return Pair(
        results, _compare(checker, prompts.crosslang, results, pick), [], Proofread({}, {}, {})
    )


def write_pair(llm: LLM, prompts: Prompts, pick: Pick, checker: LLM | None = None) -> Pair:
    """Both editions of one story: write each from the article, proofread the Arabic, compare
    the two fact by fact, and rewrite the version the article contradicts. `llm` writes and
    proofreads; `checker` (default `llm`) runs the factcheck and the comparison."""
    checker = checker or llm
    results = {
        lang: write_story(llm, prompts.write[lang], pick, lang, checker=checker) for lang in LANGS
    }
    results = keep_domains(llm, prompts, pick, results, checker)
    results["ar"], pr = _proofread_story(llm, prompts.proofread, results["ar"])
    mismatches = _compare(checker, prompts.crosslang, results, pick)
    first = list(mismatches or [])
    for _ in range(CROSSLANG_FIXES):
        if not mismatches:
            break
        for lang in LANGS:
            wrong = [m for m in mismatches if lang in m.wrong_langs]
            if not wrong:
                continue
            log.info("Story %r: fixing %s (%s)", pick.title[:50], lang, [m.aspect for m in wrong])
            fb = feedback_text(results[lang].written, [mismatch_feedback(m, lang) for m in wrong])
            fixed = write_story(llm, prompts.write[lang], pick, lang, feedback=fb, checker=checker)
            fixed = replace(fixed, attempts=results[lang].attempts + fixed.attempts)
            if lang == "ar":
                fixed, more = _proofread_story(llm, prompts.proofread, fixed)
                pr = Proofread(
                    more.texts, {**pr.changed, **more.changed}, {**pr.rejected, **more.rejected}
                )
            results[lang] = fixed
        mismatches = _compare(checker, prompts.crosslang, results, pick)
    return Pair(results, mismatches, first, pr)


def intro_meme_from_content(content: dict[str, Any]) -> IntroMeme | None:
    ar, en = content.get("ar") or {}, content.get("en") or {}
    if not ar.get("intro") or not ar.get("meme") or not en.get("meme"):
        return None
    options = tuple(
        MemeOption(o["template"], o.get("idea", ""), o["en"], o["ar"], int(o.get("funny", 1)))
        for o in content.get("meme_options") or []
    )
    chosen = next(
        (i for i, o in enumerate(content.get("meme_options") or []) if o.get("picked")), 0
    )

    def cap(m: dict[str, str]) -> dict[str, str]:
        return {"top_text": m.get("top_text", ""), "bottom_text": m.get("bottom_text", "")}

    return IntroMeme(
        ar["intro"],
        en["intro"],
        ar["meme"].get("template", ""),
        cap(ar["meme"]),
        cap(en["meme"]),
        options,
        chosen,
    )


# ---------- the issue in the database ----------


class IssueLocked(RuntimeError):
    """The issue was already approved, published or sent: a draft must not overwrite it."""


def upsert_issue(conn: sqlite3.Connection, slug: str) -> tuple[int, int]:
    """(issue id, issue number) of the draft for this slug, created if needed."""
    row = conn.execute("SELECT id, number, status FROM issues WHERE slug = ?", (slug,)).fetchone()
    if row:
        if row["status"] != "draft":
            raise IssueLocked(f"issue {slug} is already {row['status']}; not overwriting it")
        return int(row["id"]), int(row["number"])
    number = conn.execute("SELECT COALESCE(MAX(number), 0) + 1 FROM issues").fetchone()[0]
    cur = conn.execute("INSERT INTO issues (number, slug) VALUES (?, ?)", (number, slug))
    return int(cur.lastrowid or 0), int(number)


def save_issue(
    conn: sqlite3.Connection, issue_id: int, stories: Sequence[StoryDraft], im: IntroMeme | None
) -> None:
    conn.execute("DELETE FROM stories WHERE issue_id = ?", (issue_id,))
    for s in stories:
        conn.execute(
            """INSERT INTO stories (issue_id, position, article_id, headline_ar, body_ar,
                                    headline_en, body_en, source_name, source_url)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                issue_id,
                s.position,
                s.article_id,
                s.ar.headline,
                s.ar.body,
                s.en.headline,
                s.en.body,
                s.en.source_name,
                s.source_url,
            ),
        )
    if im:
        conn.execute(
            """UPDATE issues SET intro_ar = ?, intro_en = ?, meme_ar = ?, meme_en = ?,
                      updated_at = strftime('%Y-%m-%dT%H:%M:%SZ', 'now') WHERE id = ?""",
            (
                im.intro_ar,
                im.intro_en,
                json.dumps({"template": im.template, **im.meme_ar}, ensure_ascii=False),
                json.dumps({"template": im.template, **im.meme_en}, ensure_ascii=False),
                issue_id,
            ),
        )
    conn.commit()


# ---------- output files ----------


def content_json(
    slug: str,
    number: int,
    sector: Sector,
    model: str,
    stories: Sequence[StoryDraft],
    im: IntroMeme | None,
    rep: CheckReport,
) -> dict[str, Any]:
    def edition(lang: str) -> dict[str, Any]:
        meme = None
        if im:
            meme = {"template": im.template, **(im.meme_ar if lang == "ar" else im.meme_en)}
        return {
            "newsletter_name": sector.newsletter_name_ar
            if lang == "ar"
            else sector.newsletter_name_en,
            "dir": "rtl" if lang == "ar" else "ltr",
            "intro": (im.intro_ar if lang == "ar" else im.intro_en) if im else "",
            "meme": meme,
            "stories": [
                {
                    "position": s.position,
                    "headline": s.written(lang).headline,
                    "body": s.written(lang).body,
                    "source_name": s.written(lang).source_name,
                    "source_url": s.source_url,
                    "published_at": s.published_at,
                    "article_id": s.article_id,
                    "topic_type": s.topic_type,
                }
                for s in stories
            ],
        }

    return {
        "slug": slug,
        "issue_number": number,
        "sector": sector.id,
        "status": "draft",
        "generated_at": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "model": model,
        "ar": edition("ar"),
        "en": edition("en"),
        "meme_options": [
            {
                "template": o.template,
                "idea": o.idea,
                "funny": o.funny,
                "en": o.en,
                "ar": o.ar,
                "picked": i == im.chosen,
            }
            for i, o in enumerate(im.options)
        ]
        if im
        else [],
        "checks": rep.to_dict(),
    }


def report_md(
    slug: str,
    number: int,
    sector: Sector,
    model: str,
    picks: Sequence[Pick],
    stories: Sequence[StoryDraft],
    attempts: dict[tuple[int, str], WriteResult],
    factchecks: dict[tuple[int, str], list[Claim] | None],
    im: IntroMeme | None,
    rep: CheckReport,
    timer: Timer,
    pairs: dict[int, Pair] | None = None,
    intro_pr: Proofread | None = None,
    order_note: str = "",
) -> str:
    out = [
        f"# Issue {number} draft: {slug} ({sector.newsletter_name_en}, sector {sector.id})",
        "",
        f"Generated {datetime.now(UTC):%Y-%m-%d %H:%M} UTC with {model}. "
        f"Result: **{'PASSED' if rep.ok else 'FAILED'}**, "
        f"{len(rep.failures)} failures, {len(rep.warnings)} warnings.",
        "",
        rep.to_markdown(),
        "## Stories",
    ]
    if order_note:
        out += ["", f"Order: {order_note}"]
    for pick, s in zip(picks, stories, strict=True):
        sc = pick.scores
        out += [
            "",
            f"### {s.position}. {pick.title}",
            "",
            f"- Source: {pick.publisher} ({pick.lang}), "
            f"published {(pick.published_at or '?')[:16]}",
            f"- Link: {s.source_url}",
            f"- Text: {pick.text_source} ({len(pick.text)} chars)",
        ]
        if sc:
            out.append(
                f"- Score: {sc.get('total')} | gulf {sc.get('gulf_relevance')}, impact "
                f"{sc.get('impact')}, novelty {sc.get('novelty')}, simplicity "
                f"{sc.get('simplicity')} | {sc.get('country')}, {sc.get('topic_type')}"
            )
            out.append(f"- Why picked: {sc.get('reason')}")
        for lang in LANGS:
            w, res = s.written(lang), attempts[(s.position, lang)]
            claims = factchecks.get((s.position, lang))
            if claims is None:
                fc = "could not run"
            else:
                facts = sum(c.kind == NEW_FACT for c in claims)
                flagged = sum(c.flagged for c in claims)
                fc = (
                    f"{len(claims)} claims ({facts} facts, {len(claims) - facts} "
                    f"explanations), {flagged} unsupported"
                )
            short = ", headline shortened" if res.headline_shortened else ""
            out += [
                "",
                f"**{lang.upper()}** ({count_words(w.body)} words, "
                f"{res.attempts} attempt{'s' if res.attempts > 1 else ''}{short}; "
                f"factcheck: {fc})",
                "",
                f"> **{w.headline}**  ",
                f"> {w.body}  ",
                f"> Source: {w.source_name or '(missing: add the domain to outlets.yaml)'}",
                "",
                f"- Why it matters: {res.why.line() if res.why else 'kept from the last draft'}",
            ]
            for c in claims or []:
                mark = (
                    "UNSUPPORTED" if c.flagged else ("ok" if c.kind == NEW_FACT else "explanation")
                )
                out.append(f"- [{mark}] {c.claim}  \n  article: {c.evidence}")
        pair = (pairs or {}).get(s.position)
        if pair:
            out += ["", "**Arabic proofreading**", ""]
            out += [f"- {k}: {b} → {a}" for k, (b, a) in pair.proofread.changed.items()] or [
                "- no changes"
            ]
            out += [
                f"- rejected (changed facts or length), {k}: {a}"
                for k, a in pair.proofread.rejected.items()
            ]
            out += ["", "**Arabic ↔ English comparison**", ""]
            for m in pair.first_mismatches:
                out.append(f"- found and sent back to rewrite: {m.line()}")
            if pair.mismatches is None:
                out.append("- final comparison could not run")
            elif not pair.mismatches:
                out.append("- final: the two editions agree")
            for m in pair.mismatches or []:
                out.append(f"- STILL DIFFERENT: {m.line()}")
    out += ["", "## Intro and meme", ""]
    if im:
        out += [
            f"- Intro (ar): {im.intro_ar}",
            f"- Intro (en): {im.intro_en}",
            f"- Meme template: `{im.template}`",
            f"- Meme (ar): {im.meme_ar['top_text']} / {im.meme_ar['bottom_text']}",
            f"- Meme (en): {im.meme_en['top_text']} / {im.meme_en['bottom_text']}",
            "",
            "Meme options (the model rated each; the funniest was picked):",
            "",
        ]
        for i, o in enumerate(im.options):
            pick_mark = " ← picked" if i == im.chosen else ""
            out += [
                f"{i + 1}. `{o.template}`, funny {o.funny}/10{pick_mark}: {o.idea}  ",
                f"   EN: {o.en['top_text']} / {o.en['bottom_text']}  ",
                f"   AR: {o.ar['top_text']} / {o.ar['bottom_text']}",
            ]
        if intro_pr and (intro_pr.changed or intro_pr.rejected):
            out += ["", "Arabic proofreading of the intro and meme:", ""]
            out += [f"- {k}: {b} → {a}" for k, (b, a) in intro_pr.changed.items()]
            out += [f"- rejected, {k}: {a}" for k, a in intro_pr.rejected.items()]
    else:
        out.append("- Not written (no valid model reply).")
    out += ["", "## Time per step", ""]
    out += [f"- {step}: {secs:.1f}s" for step, secs in timer.steps.items()]
    out.append(f"- total: {timer.total:.1f}s")
    return "\n".join(out) + "\n"


# ---------- main ----------


def write_issue(
    sector: Sector,
    week: str | None,
    timer: Timer,
    llm: LLM | None = None,
    status_of: Callable[..., Any] | None = None,
    only: int | None = None,
) -> int:
    """Write the issue and save the draft. Returns 0 when the draft was produced, even with
    check failures (they are reviewed in the review app); 1 when there is nothing to write.
    With `only`, rewrite just that story and keep the others from the previous draft."""
    settings = load_settings()
    tz = ZoneInfo(settings.timezone)
    window = week_window(week, datetime.now(tz), tz)
    slug = window.week
    model = settings.writer
    checker = llm or Ollama(settings)  # factcheck and comparison: OLLAMA_MODEL
    llm = llm or Ollama(settings, model=settings.writer)  # writing: WRITE_MODEL
    if settings.writer != settings.ollama_model:
        model = f"{settings.writer} (checks: {settings.ollama_model})"

    with connect(sector.db_path) as conn:
        picks = load_picks(conn, slug)
        if not picks:
            log.error("No picks for issue %s. Run make rank SECTOR=%s first.", slug, sector.id)
            return 1
        picks, order_note = home_first(picks, sector.primary_country)
        previous: dict[str, Any] | None = None
        if only is not None:
            previous = load_previous(sector.output_dir / slug, picks, only)
            if previous is None:
                return 1
            picks, order_note = in_previous_order(picks, previous), ""
        if order_note:
            log.info("Order: %s", order_note)
        issue_id, number = upsert_issue(conn, slug)
        conn.commit()
        log.info("Issue %d (%s): writing %d stories with %s", number, slug, len(picks), model)

        fc_tpl = load_prompt("factcheck.txt", sector)
        short_tpl = load_prompt("headline_short.txt", sector)
        support_tpl = load_prompt("why_support.txt", sector)
        prompts = Prompts(
            write={
                lang: WritePrompts(
                    render(
                        load_prompt(f"write_{lang}.txt", sector),
                        partial=True,
                        style=style_guide(sector, lang),
                    ),
                    fc_tpl,
                    short_tpl,
                    support_tpl,
                )
                for lang in LANGS
            },
            proofread=load_prompt("proofread_ar.txt", sector),
            crosslang=load_prompt("crosslang.txt", sector),
        )
        outlets = load_outlet_names()
        attempts: dict[tuple[int, str], WriteResult] = {}
        pairs: dict[int, Pair] = {}
        stories: list[StoryDraft] = []
        for pos, pick in enumerate(picks, 1):
            if previous is not None and pos != only:
                kept = {lang: previous[lang]["stories"][pos - 1] for lang in LANGS}
                pair = pairs[pos] = keep_pair(llm, prompts, pick, kept, checker)
            else:
                pair = pairs[pos] = write_pair(llm, prompts, pick, checker)
            for lang in LANGS:
                attempts[(pos, lang)] = pair.results[lang]
            outlet = outlet_for_url(pick.url, outlets)
            if outlet is None:
                log.warning("No outlet name for %s: add it to agent/outlets.yaml", pick.url)

            def named(lang: str, pos: int = pos, outlet: Any = outlet) -> Written:
                w = attempts[(pos, lang)].written
                name = (outlet.name_ar if lang == "ar" else outlet.name_en) if outlet else ""
                # One number format in both languages (3,700), set in code, not by the model.
                return Written(format_numbers(w.headline), format_numbers(w.body), name)

            stories.append(
                StoryDraft(
                    position=pos,
                    article_id=pick.article_id,
                    title=pick.title,
                    article_text=pick.text,
                    text_source=pick.text_source,
                    published_at=pick.published_at,
                    source_url=pick.url,
                    ar=named("ar"),
                    en=named("en"),
                    source_domain=bare_domain(pick.url),
                    country=pick.country,
                    topic_type=pick.topic_type,
                )
            )
            log.info("Wrote story %d: %s", pos, stories[-1].en.headline)
        timer.lap("write, factcheck, proofread, compare")

        im: IntroMeme | None = None
        if previous is not None:
            im = intro_meme_from_content(previous)
        else:
            try:
                im_tpl = load_prompt("intro_meme.txt", sector)
                im = write_intro_meme(llm, im_tpl, stories, sector)
                im = fit_intros(llm, im_tpl, stories, sector, im)
            except InvalidReply as e:
                log.warning("Intro and meme failed: %s", e)
        intro_pr = None
        if im and previous is None:
            intro_pr = proofread_ar(
                llm,
                prompts.proofread,
                {
                    "intro": im.intro_ar,
                    "meme_top": im.meme_ar["top_text"],
                    "meme_bottom": im.meme_ar["bottom_text"],
                },
            )
            t = intro_pr.texts
            im = replace(
                im,
                intro_ar=t.get("intro", im.intro_ar),
                meme_ar={
                    "top_text": t.get("meme_top", im.meme_ar["top_text"]),
                    "bottom_text": t.get("meme_bottom", im.meme_ar["bottom_text"]),
                },
            )
        save_issue(conn, issue_id, stories, im)
        intro_result: IntroCheck | None = None
        if im is not None:
            intro_result = intro_check(
                checker,
                fc_tpl,
                prompts.crosslang,
                stories,
                {"ar": im.intro_ar, "en": im.intro_en},
                {
                    lang: f"{m['top_text']} / {m['bottom_text']}"
                    for lang, m in (("ar", im.meme_ar), ("en", im.meme_en))
                },
            )
        timer.lap("intro + meme")

        factchecks = {key: res.claims for key, res in attempts.items()}
        same_tpl = load_prompt("same_story.txt", sector)
        kwargs: dict[str, Any] = {"status_of": status_of} if status_of else {}
        rep = run_checks(
            stories,
            now=window.end,
            same=lambda a, b: same_event(llm, same_tpl, a, b),
            factchecks=factchecks,
            extras=edition_extras(im),
            crosslangs={pos: pair.mismatches for pos, pair in pairs.items()},
            intro=intro_result,
            **kwargs,
        )
        timer.lap("checks")

    out_dir = sector.output_dir / slug
    out_dir.mkdir(parents=True, exist_ok=True)
    content = content_json(slug, number, sector, model, stories, im, rep)
    (out_dir / "content.json").write_text(
        json.dumps(content, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    report = report_md(
        slug,
        number,
        sector,
        model,
        picks,
        stories,
        attempts,
        factchecks,
        im,
        rep,
        timer,
        pairs,
        intro_pr,
        order_note,
    )
    (out_dir / "report.md").write_text(report, encoding="utf-8")
    print_summary(rep, out_dir)
    return 0


def load_previous(out_dir: Path, picks: Sequence[Pick], only: int) -> dict[str, Any] | None:
    """The previous draft's content.json, for --story. None (logged) when it cannot be used."""
    path = out_dir / "content.json"
    if not 1 <= only <= len(picks):
        log.error("--story must be 1 to %d", len(picks))
        return None
    if not path.exists():
        log.error("No previous draft at %s: run make write first.", path)
        return None
    content = json.loads(path.read_text(encoding="utf-8"))
    ids = [s.get("article_id") for s in content.get("en", {}).get("stories", [])]
    if sorted(ids, key=str) != sorted((p.article_id for p in picks), key=str):
        log.error("The picks changed since the previous draft: run make write for all stories.")
        return None
    return content


def print_summary(rep: CheckReport, out_dir: Path) -> None:
    print(f"\nChecks: {'PASSED' if rep.ok else 'FAILED'}")
    print(f"FAILURES ({len(rep.failures)})")
    for f in rep.failures:
        print(f"  FAIL  {f.line()}")
    print(f"WARNINGS ({len(rep.warnings)})")
    for f in rep.warnings:
        print(f"  WARN  {f.line()}")
    print(f"\nWrote {out_dir / 'content.json'}\n      {out_dir / 'report.md'}")
    print(f"\nDraft ready: {len(rep.failures)} failures to review")


def run_pipeline(sector: Sector, week: str | None) -> int:
    """make draft: fetch, rank, write and check, with the time of each step. 0 when the draft
    was produced (check failures included); non-zero when a step finds nothing to work on."""
    timer = Timer()
    code = fetch.run(week, sector)
    timer.lap("fetch")
    if code != 0:
        log.error("Fetch found no candidates; stopping.")
        return code
    code = rank.run(week, False, rank.SHORTLIST, sector)
    timer.lap("rank")
    if code != 0:
        log.warning("Rank did not find %d picks; writing what there is.", TOP_N)
    code = write_issue(sector, week, timer)
    print_draft_times(timer)
    return code


def print_draft_times(timer: Timer) -> None:
    print("\nTime per step")
    for step, secs in timer.steps.items():
        print(f"   {step:<20} {secs:7.1f}s")
    print(f"   {'TOTAL':<20} {timer.total:7.1f}s  ({timer.total / 60:.1f} min)")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    ap.add_argument("--week", help="issue Sunday, YYYY-MM-DD (default: this week)")
    ap.add_argument("--sector", help="sector id (default: SECTOR from .env)")
    ap.add_argument("--pipeline", action="store_true", help="run fetch and rank first (make draft)")
    ap.add_argument("--story", type=int, help="rewrite only this story (1-3), keep the others")
    args = ap.parse_args(argv)
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
        datefmt="%H:%M:%S",
    )
    logging.getLogger("httpx").setLevel(logging.WARNING)
    try:
        sector = load_active(args.sector)
        if args.pipeline:
            return run_pipeline(sector, args.week or None)
        timer = Timer()
        code = write_issue(sector, args.week or None, timer, only=args.story)
        print_draft_times(timer)
        return code
    except (SectorError, ValueError, IssueLocked) as e:
        log.error("%s", e)
        return 2
    except httpx.HTTPError as e:
        log.error("Ollama call failed (%s). Is Ollama running? Try: make doctor", e)
        return 3


if __name__ == "__main__":
    sys.exit(main())
