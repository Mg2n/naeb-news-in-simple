"""Write step: turn the week's 3 picks into an Arabic and an English edition, then check them.

    python -m newsinsimple.write                 # write this week's picks (after make rank)
    python -m newsinsimple.write --pipeline      # make draft: fetch, rank, write and check
    python -m newsinsimple.write --week 2026-11-29 --sector ID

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
import sqlite3
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import httpx

from newsinsimple import fetch, rank
from newsinsimple.checks import (
    HEADLINE_PROBLEM,
    MAX_HEADLINE_WORDS,
    NEW_FACT,
    CheckReport,
    Claim,
    StoryDraft,
    Written,
    count_words,
    factcheck,
    local_problems,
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
    "properties": {"headline": {"type": "string"}, "body": {"type": "string"}},
    "required": ["headline", "body"],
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
    return {
        "type": "object",
        "properties": {
            "intro_en": {"type": "string"},
            "intro_ar": {"type": "string"},
            "template": template,
            "meme_en": _CAPTION,
            "meme_ar": _CAPTION,
        },
        "required": ["intro_en", "intro_ar", "template", "meme_en", "meme_ar"],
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


@dataclass(frozen=True)
class WriteResult:
    written: Written
    attempts: int
    problems_left: list[str]
    claims: list[Claim] | None = None  # factcheck of the final text; None if it did not run
    headline_shortened: bool = False


def _factcheck(llm: LLM, prompts: WritePrompts, w: Written, pick: Pick) -> list[Claim] | None:
    if not prompts.factcheck:
        return None
    try:
        return factcheck(llm, prompts.factcheck, w, pick.title, pick.text[:MAX_TEXT_CHARS])
    except (InvalidReply, httpx.HTTPError) as e:
        log.warning("Factcheck failed for %r: %s", pick.title[:50], e)
        return None


def write_story(llm: LLM, prompts: WritePrompts | str, pick: Pick, lang: str) -> WriteResult:
    """Write one story in one language. A reply that breaks a rule the code can see, or that
    the factcheck flags, is sent back with the problems (REWRITES times at most). A headline
    still too long after that gets a dedicated shortening prompt."""
    if isinstance(prompts, str):
        prompts = WritePrompts(prompts)
    feedback = ""
    problems: list[str] = []
    claims: list[Claim] | None = None
    written: Written | None = None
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
        written = ask_json(llm, prompt, WRITE_SCHEMA, parse_written)
        problems = local_problems(written, lang, pick.facts)
        claims = None
        if not [p for p in problems if not p.startswith(HEADLINE_PROBLEM)]:
            claims = _factcheck(llm, prompts, written, pick)
            problems += [claim_feedback(c) for c in claims or [] if c.flagged]
        if not problems:
            break
        log.info("Story %r (%s) attempt %d: %s", pick.title[:50], lang, attempt, problems)
        feedback = feedback_text(written, problems)
    assert written is not None

    shortened = False
    if count_words(written.headline) > MAX_HEADLINE_WORDS and prompts.headline:
        short = shorten_headline(llm, prompts.headline, written, lang, pick.facts)
        if short:
            written, shortened = Written(short, written.body, written.source_name), True
            problems = [p for p in problems if not p.startswith(HEADLINE_PROBLEM)]
            claims = None  # the headline changed: check again below
    if claims is None:  # always check the final text, even when other problems are left
        claims = _factcheck(llm, prompts, written, pick)
    left = [p for p in problems if not p.startswith("The article does not support")]
    left += [claim_feedback(c) for c in claims or [] if c.flagged]
    return WriteResult(written, attempt, left, claims, shortened)


def shorten_headline(llm: LLM, template: str, w: Written, lang: str, facts: str) -> str | None:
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
        if short and not local_problems(candidate, lang, facts):
            log.info("Headline shortened: %r -> %r", w.headline, short)
            return short
    log.warning("Headline still over %d words: %r", MAX_HEADLINE_WORDS, w.headline)
    return None


@dataclass(frozen=True)
class IntroMeme:
    intro_ar: str
    intro_en: str
    template: str
    meme_ar: dict[str, str]
    meme_en: dict[str, str]


def parse_intro_meme(data: dict[str, Any], templates: Sequence[str]) -> IntroMeme:
    template = str(data["template"]).strip()
    if templates and template not in templates:
        raise InvalidReply(f"unknown meme template {template!r}")

    def caption(v: Any) -> dict[str, str]:
        if not isinstance(v, dict):
            raise InvalidReply("meme caption is not an object")
        return {k: " ".join(str(v.get(k, "")).split()) for k in ("top_text", "bottom_text")}

    intro_ar, intro_en = (" ".join(str(data[k]).split()) for k in ("intro_ar", "intro_en"))
    if not intro_ar or not intro_en:
        raise InvalidReply("empty intro")
    return IntroMeme(
        intro_ar, intro_en, template, caption(data["meme_ar"]), caption(data["meme_en"])
    )


def write_intro_meme(
    llm: LLM, template: str, stories: Sequence[StoryDraft], sector: Sector
) -> IntroMeme:
    listed = "\n".join(
        f"{s.position}. English: {s.en.headline}. {s.en.body}\n"
        f"   Arabic: {s.ar.headline}. {s.ar.body}"
        for s in stories
    )
    prompt = render(template, stories=listed)
    return ask_json(
        llm,
        prompt,
        intro_schema(sector.meme_templates),
        lambda d: parse_intro_meme(d, sector.meme_templates),
    )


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
            ]
            for c in claims or []:
                mark = (
                    "UNSUPPORTED" if c.flagged else ("ok" if c.kind == NEW_FACT else "explanation")
                )
                out.append(f"- [{mark}] {c.claim}  \n  article: {c.evidence}")
    out += ["", "## Intro and meme", ""]
    if im:
        out += [
            f"- Intro (ar): {im.intro_ar}",
            f"- Intro (en): {im.intro_en}",
            f"- Meme template: `{im.template}`",
            f"- Meme (ar): {im.meme_ar['top_text']} / {im.meme_ar['bottom_text']}",
            f"- Meme (en): {im.meme_en['top_text']} / {im.meme_en['bottom_text']}",
        ]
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
) -> int:
    settings = load_settings()
    tz = ZoneInfo(settings.timezone)
    window = week_window(week, datetime.now(tz), tz)
    slug = window.week
    model = settings.ollama_model
    llm = llm or Ollama(settings)

    with connect(sector.db_path) as conn:
        picks = load_picks(conn, slug)
        if not picks:
            log.error("No picks for issue %s. Run make rank SECTOR=%s first.", slug, sector.id)
            return 1
        issue_id, number = upsert_issue(conn, slug)
        conn.commit()
        log.info("Issue %d (%s): writing %d stories with %s", number, slug, len(picks), model)

        fc_tpl = load_prompt("factcheck.txt", sector)
        short_tpl = load_prompt("headline_short.txt", sector)
        prompts = {
            lang: WritePrompts(
                render(
                    load_prompt(f"write_{lang}.txt", sector),
                    partial=True,
                    style=style_guide(sector, lang),
                ),
                fc_tpl,
                short_tpl,
            )
            for lang in LANGS
        }
        outlets = load_outlet_names()
        attempts: dict[tuple[int, str], WriteResult] = {}
        stories: list[StoryDraft] = []
        for pos, pick in enumerate(picks, 1):
            for lang in LANGS:
                attempts[(pos, lang)] = write_story(llm, prompts[lang], pick, lang)
            outlet = outlet_for_url(pick.url, outlets)
            if outlet is None:
                log.warning("No outlet name for %s: add it to agent/outlets.yaml", pick.url)

            def named(lang: str, pos: int = pos, outlet: Any = outlet) -> Written:
                w = attempts[(pos, lang)].written
                name = (outlet.name_ar if lang == "ar" else outlet.name_en) if outlet else ""
                return Written(w.headline, w.body, name)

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
                )
            )
            log.info("Wrote story %d: %s", pos, stories[-1].en.headline)
        timer.lap("write + factcheck")

        try:
            im: IntroMeme | None = write_intro_meme(
                llm, load_prompt("intro_meme.txt", sector), stories, sector
            )
        except InvalidReply as e:
            log.warning("Intro and meme failed: %s", e)
            im = None
        save_issue(conn, issue_id, stories, im)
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
        slug, number, sector, model, picks, stories, attempts, factchecks, im, rep, timer
    )
    (out_dir / "report.md").write_text(report, encoding="utf-8")
    print_summary(rep, out_dir)
    return 0 if rep.ok else 1


def print_summary(rep: CheckReport, out_dir: Path) -> None:
    print(f"\nChecks: {'PASSED' if rep.ok else 'FAILED'}")
    print(f"FAILURES ({len(rep.failures)})")
    for f in rep.failures:
        print(f"  FAIL  {f.line()}")
    print(f"WARNINGS ({len(rep.warnings)})")
    for f in rep.warnings:
        print(f"  WARN  {f.line()}")
    print(f"\nWrote {out_dir / 'content.json'}\n      {out_dir / 'report.md'}")


def run_pipeline(sector: Sector, week: str | None) -> int:
    """make draft: fetch, rank, write and check, with the time of each step."""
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
        code = write_issue(sector, args.week or None, timer)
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
