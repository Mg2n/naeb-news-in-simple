"""What the review app does to a draft, without the web part (review_app.py is the web part).

Every change goes to data/<sector>/output/<slug>/content.json (and photos/photos.json), is
mirrored in pipeline.db, and is logged at the end of report.md under "Review log".

Status (content.json "status"): draft -> kit_exported -> sent.
- Editing anything after an export sets it back to draft: the kit on disk is then out of date.
- A sent issue can no longer be changed.

Checks after an edit: the code checks run again for the whole issue at once, before the save
returns. The model checks (factcheck, Arabic-English comparison) run again only for the stories
whose text changed, in the background: those stories go into content.json "model_checks"
{state running/done/failed, pending [story numbers; 0 is the intro], message, at}. The intro's
model checks (factcheck against the stories, Arabic-English comparison) run again when the
intro or any story changes, and run_model_checks clears
them (the review app runs it on a thread). The export is blocked while any are pending. The
other stories keep their earlier model results. The link check is not repeated (the links do
not change in the review app). The editor can mark a failure "reviewed, OK" with a note; it is
matched by its check, story, language and message, so a changed failure is open again.
"""

from __future__ import annotations

import hashlib
import json
import re
import shutil
import sqlite3
import subprocess
import sys
from collections.abc import Callable
from contextlib import AbstractContextManager, nullcontext
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import httpx

from newsinsimple import kit, photos
from newsinsimple.brand import load_brand
from newsinsimple.build_email import draft_slugs
from newsinsimple.cards import LANGS, build_images, existing_card
from newsinsimple.checks import (
    INTRO_FACTS,
    CheckReport,
    Finding,
    LinkStatus,
    StoryDraft,
    Written,
    check_crosslang,
    check_factcheck,
    check_intro_facts,
    crosslang,
    factcheck,
    format_numbers,
    intro_check,
    run_checks,
)
from newsinsimple.config import load_settings
from newsinsimple.db import connect
from newsinsimple.fetch import week_window
from newsinsimple.ollama import LLM, InvalidReply, load_prompt
from newsinsimple.rank import Timer
from newsinsimple.sector import Sector
from newsinsimple.sources import bare_domain
from newsinsimple.write import edition_extras, intro_meme_from_content, write_issue

DRAFT, EXPORTED, SENT = "draft", "kit_exported", "sent"
STATUS_LABEL = {DRAFT: "Draft", EXPORTED: "Kit exported", SENT: "Sent"}
MODEL_CHECKS = ("factcheck", "cross-language", INTRO_FACTS)  # re-run for edited texts only
INTRO = 0  # in "pending" and in the changed set: the intro (its model checks), not a story
LOG_HEADING = "## Review log"


class ReviewError(RuntimeError):
    """A review action that cannot be done now (the message says why)."""


# ---------- files ----------


def now_utc() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def load_content(out_dir: Path) -> dict[str, Any]:
    return json.loads((out_dir / "content.json").read_text("utf-8"))


def save_content(out_dir: Path, content: dict[str, Any]) -> None:
    path = out_dir / "content.json"
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(content, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)


def status(content: dict[str, Any]) -> str:
    s = content.get("status") or DRAFT
    return s if s in STATUS_LABEL else DRAFT


def log(out_dir: Path, line: str) -> None:
    """Add a dated line to the review log at the end of report.md."""
    path = out_dir / "report.md"
    text = path.read_text("utf-8") if path.exists() else ""
    if LOG_HEADING not in text:
        text = text.rstrip("\n") + f"\n\n{LOG_HEADING}\n\n"
    stamp = datetime.now(UTC).strftime("%Y-%m-%d %H:%M UTC")
    path.write_text(text.rstrip("\n") + f"\n- {stamp}: {line}\n", encoding="utf-8")


def review_log(out_dir: Path) -> list[str]:
    path = out_dir / "report.md"
    text = path.read_text("utf-8") if path.exists() else ""
    if LOG_HEADING not in text:
        return []
    part = text.split(LOG_HEADING, 1)[1]
    return [x[2:] for x in part.splitlines() if x.startswith("- ")]


def issues(sector: Sector) -> list[dict[str, Any]]:
    """Every draft of the sector, newest first, with what the list page shows."""
    out = []
    for slug in reversed(draft_slugs(sector.output_dir)):
        path = sector.output_dir / slug / "content.json"
        content = json.loads(path.read_text("utf-8"))
        out.append(
            {
                "slug": content["slug"],
                "number": content["issue_number"],
                "status": status(content),
                "open": len(open_failures(content)),
                "headline": content["en"]["stories"][0]["headline"]
                if content["en"]["stories"]
                else "",
                "sent_at": content.get("sent_at"),
                "kit_exported_at": content.get("kit_exported_at"),
            }
        )
    return out


# ---------- failures and "reviewed, OK" ----------


def finding_key(f: dict[str, Any]) -> str:
    raw = f"{f.get('check')}|{f.get('story')}|{f.get('lang')}|{f.get('message')}"
    return hashlib.sha1(raw.encode()).hexdigest()[:12]


def reviewed(content: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {r["key"]: r for r in content.get("reviewed") or []}


def failures(content: dict[str, Any]) -> list[dict[str, Any]]:
    """The draft's failures, each with its key and its "reviewed, OK" record (or None)."""
    done = reviewed(content)
    return [
        {**f, "key": finding_key(f), "reviewed": done.get(finding_key(f))}
        for f in content.get("checks", {}).get("failures") or []
    ]


def open_failures(content: dict[str, Any]) -> list[dict[str, Any]]:
    return [f for f in failures(content) if not f["reviewed"]]


def mark_reviewed(out_dir: Path, content: dict[str, Any], key: str, note: str) -> None:
    _not_sent(content)
    f = next((x for x in failures(content) if x["key"] == key), None)
    if f is None:
        raise ReviewError("That failure is no longer in the checks (it was fixed or changed).")
    note = " ".join(note.split())
    if not note:
        raise ReviewError("Add a short note saying why it is OK.")
    rows = [r for r in content.get("reviewed") or [] if r["key"] != key]
    keep = ("check", "story", "lang", "message")
    rows.append({"key": key, **{k: f[k] for k in keep}, "note": note, "at": now_utc()})
    content["reviewed"] = rows
    _touched(out_dir, content)
    save_content(out_dir, content)
    where = f"story {f['story']}" if f["story"] else "issue"
    log(out_dir, f"reviewed, OK: [{f['check']}] {where}: {f['message']} (note: {note})")


# ---------- checks again after an edit ----------


def _article(conn: sqlite3.Connection, article_id: int) -> dict[str, Any]:
    row = conn.execute(
        """SELECT title, COALESCE(text, summary, title) AS text,
                  COALESCE(text_source, 'summary') AS text_source, scores_json
           FROM articles WHERE id = ?""",
        (article_id,),
    ).fetchone()
    if row is None:
        return {"title": "", "text": "", "text_source": "summary", "scores": {}}
    scores = json.loads(row["scores_json"]) if row["scores_json"] else {}
    return {**dict(row), "scores": scores}


def drafts(sector: Sector, content: dict[str, Any]) -> list[StoryDraft]:
    """The stories as the checks see them: the edited texts plus each article from the db."""
    out = []
    with connect(sector.db_path) as conn:
        for ar, en in zip(content["ar"]["stories"], content["en"]["stories"], strict=True):
            art = _article(conn, int(en.get("article_id") or 0))
            out.append(
                StoryDraft(
                    position=int(en["position"]),
                    article_id=int(en.get("article_id") or 0),
                    title=art["title"],
                    article_text=art["text"],
                    text_source=art["text_source"],
                    published_at=en.get("published_at"),
                    source_url=en["source_url"],
                    ar=Written(ar["headline"], ar["body"], ar.get("source_name", "")),
                    en=Written(en["headline"], en["body"], en.get("source_name", "")),
                    source_domain=bare_domain(en["source_url"]),
                    country=str(art["scores"].get("country") or "").upper(),
                    topic_type=str(en.get("topic_type") or "other"),
                )
            )
    return out


def _model_findings(
    sector: Sector,
    stories: list[StoryDraft],
    llm: LLM,
    intro: tuple[list[StoryDraft], dict[str, str], dict[str, str]] | None = None,
) -> list[Finding]:
    """Factcheck and Arabic-English comparison for the given stories, by the model; with
    `intro` (every story, the intros and the meme captions by language) also the intro's."""
    rep = CheckReport()
    fc_tpl = load_prompt("factcheck.txt", sector)
    cl_tpl = load_prompt("crosslang.txt", sector)
    claims: dict[tuple[int, str], Any] = {}
    mismatches: dict[int, Any] = {}
    errors: list[str] = []
    for s in stories:
        for lang in LANGS:
            try:
                claims[(s.position, lang)] = factcheck(
                    llm, fc_tpl, s.written(lang), s.title, s.article_text
                )
            except (InvalidReply, httpx.HTTPError) as e:
                claims[(s.position, lang)] = None
                errors.append(f"{e.__class__.__name__}: {e}")
        try:
            mismatches[s.position] = crosslang(llm, cl_tpl, s.ar, s.en, s.title, s.article_text)
        except (InvalidReply, httpx.HTTPError) as e:
            mismatches[s.position] = None
            errors.append(f"{e.__class__.__name__}: {e}")
    asked = 3 * len(stories)
    if intro is not None:
        result = intro_check(llm, fc_tpl, cl_tpl, intro[0], intro[1], intro[2])
        answers = [*result.claims.values(), result.mismatches]
        asked += len(answers)
        errors += ["no valid reply for the intro" for a in answers if a is None]
    if asked and len(errors) == asked:  # not one answer: the model is not there
        raise ReviewError(f"The model did not answer (is Ollama running?): {errors[-1][:200]}")
    check_factcheck(stories, claims, rep)
    check_crosslang(stories, mismatches, rep)
    if intro is not None:
        check_intro_facts(result, rep)
    return rep.findings


def finding_part(f: Finding) -> int | None:
    """The part a model finding belongs to: its story, or INTRO for the intro's checks."""
    return INTRO if f.check == INTRO_FACTS else f.story


def pending_label(parts: list[int]) -> str:
    """For pending parts: "story 1, 2 and the intro"."""
    stories = [str(n) for n in sorted(parts) if n != INTRO]
    names = [f"story {', '.join(stories)}"] if stories else []
    if INTRO in parts:
        names.append("the intro")
    return " and ".join(names)


def saved_findings(content: dict[str, Any]) -> list[Finding]:
    """The findings saved in content.json "checks"."""
    old = content.get("checks", {})
    rows = [("fail", r) for r in old.get("failures") or []]
    rows += [("warn", r) for r in old.get("warnings") or []]
    return [
        Finding(level, r.get("check"), str(r.get("message", "")), r.get("story"), r.get("lang"))  # type: ignore[arg-type]
        for level, r in rows
    ]


def _kept(content: dict[str, Any], changed: set[int]) -> list[Finding]:
    """Earlier findings that are not re-run: the link check, the model's same-event answers,
    and the model checks of stories whose text did not change."""
    return [
        f
        for f in saved_findings(content)
        if f.check == "link"
        or (f.check == "same-event" and "model check" in f.message)
        or (f.check in MODEL_CHECKS and finding_part(f) not in changed)
    ]


def save_checks(
    out_dir: Path, content: dict[str, Any], findings: list[Finding], ran: list[str]
) -> CheckReport:
    """Save findings as content.json "checks" and in report.md."""
    rep = CheckReport(findings=list(findings), ran=list(ran))
    rep.findings.sort(key=lambda f: (f.story or 0, f.check, f.lang or ""))
    content["checks"] = rep.to_dict()
    content["checked_at"] = now_utc()
    save_content(out_dir, content)
    _report_checks(out_dir, rep)
    return rep


def recheck(
    sector: Sector, out_dir: Path, content: dict[str, Any], changed: set[int], llm: LLM | None
) -> CheckReport:
    """Run the checks again (see the module notes) and save them in content.json and
    report.md. Without a model (llm None) the model checks of changed stories are left out."""
    settings = load_settings()
    tz = ZoneInfo(settings.timezone)
    window = week_window(content["slug"], datetime.now(tz), tz)
    stories = drafts(sector, content)
    code = run_checks(
        stories,
        now=window.end,
        status_of=lambda url: LinkStatus(200, url),  # links: kept from the draft
        extras=edition_extras(intro_meme_from_content(content)),
    )
    skipped = ("model check skipped", "skipped (no model)")
    fresh = [
        f
        for f in code.findings
        if f.check not in (*MODEL_CHECKS, "link") and not any(s in f.message for s in skipped)
    ]
    redo = [s for s in stories if s.position in changed]
    intro = _intro_input(content, stories) if INTRO in changed else None
    model = []
    if (redo or intro) and llm is not None:
        model = _model_findings(sector, redo, llm, intro)
    return save_checks(out_dir, content, fresh + _kept(content, changed) + model, code.ran)


# ---------- the model checks, in the background ----------


def model_state(content: dict[str, Any]) -> dict[str, Any]:
    """content.json "model_checks"; a draft from make draft has its model checks done."""
    return content.get("model_checks") or {"state": "done", "pending": []}


def model_pending(content: dict[str, Any]) -> list[int]:
    return sorted(int(n) for n in model_state(content).get("pending") or [])


def queue_model_checks(content: dict[str, Any], stories: set[int]) -> None:
    """Mark stories whose text changed: their model checks are still to run (not saved here)."""
    pending = set(model_pending(content)) | stories
    content["model_checks"] = {"state": "running", "pending": sorted(pending), "message": "",
                               "at": now_utc()}  # fmt: skip


def _story_texts(content: dict[str, Any], n: int) -> list[str]:
    """The texts a part's model checks read: a story's, or for the intro every text."""
    if n == INTRO:
        stories = range(1, len(content["en"]["stories"]) + 1)
        return [
            t for lang in LANGS for t in (content[lang]["intro"], _meme_line(content, lang))
        ] + [t for k in stories for t in _story_texts(content, k)]
    return [content[lang]["stories"][n - 1][f] for lang in LANGS for f in ("headline", "body")]


def _meme_line(content: dict[str, Any], lang: str) -> str:
    m = content[lang].get("meme") or {}
    return f"{m.get('top_text', '')} / {m.get('bottom_text', '')}"


def _intro_input(
    content: dict[str, Any], stories: list[StoryDraft]
) -> tuple[list[StoryDraft], dict[str, str], dict[str, str]]:
    intros = {lang: content[lang]["intro"] for lang in LANGS}
    return stories, intros, {lang: _meme_line(content, lang) for lang in LANGS}


def run_model_checks(
    sector: Sector,
    out_dir: Path,
    llm: LLM,
    lock: AbstractContextManager[Any] | None = None,
) -> str:
    """Run the pending model checks until none are left, and merge their findings. The model
    runs outside `lock` (the editor can keep working); a story edited meanwhile stays pending
    and is checked again. Returns a summary; raises ReviewError (state failed) on failure."""
    lock = lock or nullcontext()
    checked: list[int] = []
    while True:
        with lock:
            content = load_content(out_dir)
            pending = model_pending(content)
            if not pending:
                done = {"state": "done", "pending": [], "message": "", "at": now_utc()}
                content["model_checks"] = done
                save_content(out_dir, content)
                n = len(open_failures(content))
                return (f"Model checks done for {pending_label(sorted(set(checked)))}"
                        f": {n} open failure{'s' if n != 1 else ''}.")  # fmt: skip
            snap = {n: _story_texts(content, n) for n in pending}
            every = drafts(sector, content)
            stories = [s for s in every if s.position in snap]
            intro = _intro_input(content, every) if INTRO in snap else None
        try:
            found = _model_findings(sector, stories, llm, intro)
        except Exception as e:
            with lock:
                content = load_content(out_dir)
                state = model_state(content)
                content["model_checks"] = {**state, "state": "failed", "at": now_utc(),
                                           "message": str(e)[:300]}  # fmt: skip
                save_content(out_dir, content)
                log(out_dir, f"model checks failed for {pending_label(pending)}: {e}")
            raise ReviewError(f"The model checks failed: {e}") from e
        with lock:
            content = load_content(out_dir)
            same = {n for n in snap if n <= len(content["en"]["stories"])
                    and _story_texts(content, n) == snap[n]}  # fmt: skip
            keep = [f for f in saved_findings(content)
                    if not (f.check in MODEL_CHECKS and finding_part(f) in same)]  # fmt: skip
            new = [f for f in found if finding_part(f) in same]
            left = [n for n in model_pending(content) if n not in same]
            content["model_checks"] = {"state": "running" if left else "done", "pending": left,
                                       "message": "", "at": now_utc()}  # fmt: skip
            ran = content.get("checks", {}).get("checks_run") or []
            rep = save_checks(out_dir, content, keep + new, ran)
            fails = sum(f.level == "fail" for f in new)
            log(out_dir, f"model checks for {pending_label(sorted(same))}: "
                         f"{fails} failures; checks now {len(rep.failures)} failures")  # fmt: skip
            checked += sorted(same)


def retry_model_checks(out_dir: Path, content: dict[str, Any]) -> None:
    """After a failure: set the pending stories running again (the app starts the worker)."""
    _not_sent(content)
    if not model_pending(content):
        raise ReviewError("No model checks are waiting.")
    content["model_checks"] = {**model_state(content), "state": "running", "message": ""}
    save_content(out_dir, content)


def _report_checks(out_dir: Path, rep: CheckReport) -> None:
    """Replace the checks section of report.md with the new results."""
    path = out_dir / "report.md"
    if not path.exists():
        return
    text = path.read_text("utf-8")
    new = rep.to_markdown().rstrip("\n") + f"\n\n_Re-checked in the review app, {now_utc()}._\n"
    m = re.search(r"^## Checks:.*?(?=^## (?!#))", text, flags=re.S | re.M)
    if m:
        text = text[: m.start()] + new + "\n" + text[m.end() :]
    path.write_text(text, encoding="utf-8")


# ---------- edits ----------


def _not_sent(content: dict[str, Any]) -> None:
    if status(content) == SENT:
        raise ReviewError("This issue was sent: it can no longer be changed.")


def _touched(out_dir: Path, content: dict[str, Any]) -> None:
    """After any change: an exported kit is out of date, so the issue is a draft again."""
    if status(content) == EXPORTED:
        content["status"] = DRAFT
        content["kit_outdated"] = True
        log(out_dir, "changed after the kit was exported: export the copy kit again")


def clean(text: str) -> str:
    """Spaces tidied and numbers in the one format both languages use (3,700)."""
    lines = [" ".join(x.split()) for x in str(text).replace("\r\n", "\n").split("\n")]
    return format_numbers("\n".join(x for x in lines if x).strip())


def save_texts(
    sector: Sector,
    out_dir: Path,
    content: dict[str, Any],
    form: dict[str, str],
    llm: LLM | None = None,
) -> set[int]:
    """Apply edited texts (fields intro_<lang>, s<n>_<lang>_headline, s<n>_<lang>_body), run
    the code checks again and rebuild the cards. The model checks of the changed stories are
    queued for run_model_checks (or run here, before returning, when `llm` is given). Returns
    the stories whose text changed, and INTRO when the intro or any story did (the intro is
    checked against the stories)."""
    _not_sent(content)
    changed: set[int] = set()
    lines = []
    for lang in LANGS:
        ed = content[lang]
        key = f"intro_{lang}"
        if key in form and clean(form[key]) != ed["intro"]:
            if not clean(form[key]):
                raise ReviewError(f"The {lang.upper()} intro cannot be empty.")
            lines.append(f"edited the intro ({lang}): {ed['intro']!r} -> {clean(form[key])!r}")
            ed["intro"] = clean(form[key])
            changed.add(INTRO)
        for s in ed["stories"]:
            n = int(s["position"])
            for field in ("headline", "body"):
                key = f"s{n}_{lang}_{field}"
                if key not in form or clean(form[key]) == s[field]:
                    continue
                new = clean(form[key])
                if not new:
                    raise ReviewError(f"Story {n} {field} ({lang.upper()}) cannot be empty.")
                lines.append(f"edited story {n} {field} ({lang}): {s[field]!r} -> {new!r}")
                s[field] = new
                changed.add(n)
    if not lines:
        return changed
    if changed:
        changed.add(INTRO)  # the intro is checked against the stories: check it again too
    _touched(out_dir, content)
    save_content(out_dir, content)
    _save_db(sector, content)
    for line in lines:
        log(out_dir, line)
    if changed and llm is None:
        queue_model_checks(content, changed)
    rep = recheck(sector, out_dir, content, changed, llm)
    waiting = f"; model checks queued for {pending_label(sorted(changed))}"
    log(out_dir, f"checks run again: {len(rep.failures)} failures, {len(rep.warnings)} warnings"
                 + (waiting if changed and llm is None else ""))  # fmt: skip
    rebuild_images(sector, out_dir, content)
    return changed


def _save_db(sector: Sector, content: dict[str, Any]) -> None:
    """Mirror the texts in pipeline.db (stories and issues rows of this slug)."""
    with connect(sector.db_path) as conn:
        row = conn.execute("SELECT id FROM issues WHERE slug = ?", (content["slug"],)).fetchone()
        if row is None:
            return
        for ar, en in zip(content["ar"]["stories"], content["en"]["stories"], strict=True):
            conn.execute(
                """UPDATE stories SET headline_ar = ?, body_ar = ?, headline_en = ?, body_en = ?
                   WHERE issue_id = ? AND position = ?""",
                (ar["headline"], ar["body"], en["headline"], en["body"], row["id"],
                 en["position"]),
            )  # fmt: skip
        memes = {lang: content[lang].get("meme") for lang in LANGS}
        conn.execute(
            """UPDATE issues SET intro_ar = ?, intro_en = ?, meme_ar = ?, meme_en = ?,
                      updated_at = strftime('%Y-%m-%dT%H:%M:%SZ', 'now') WHERE id = ?""",
            (
                content["ar"]["intro"],
                content["en"]["intro"],
                json.dumps(memes["ar"], ensure_ascii=False),
                json.dumps(memes["en"], ensure_ascii=False),
                row["id"],
            ),
        )
        conn.commit()


def rebuild_images(sector: Sector, out_dir: Path, content: dict[str, Any]) -> None:
    build_images(content, sector.pack_dir, load_brand(sector.pack_dir), out_dir)


def images_missing(out_dir: Path, content: dict[str, Any]) -> bool:
    paths = [existing_card(out_dir, int(s["position"]), lang)
             for lang in LANGS for s in content[lang]["stories"]]  # fmt: skip
    paths += [out_dir / f"{kind}_{lang}.png" for kind in ("meme", "logo") for lang in LANGS]
    return not all(p.exists() for p in paths)


# ---------- meme ----------


def pick_meme(sector: Sector, out_dir: Path, content: dict[str, Any], index: int) -> None:
    _not_sent(content)
    options = content.get("meme_options") or []
    if not 0 <= index < len(options):
        raise ReviewError("No such meme option.")
    o = options[index]
    for lang in LANGS:
        content[lang]["meme"] = {"template": o["template"], **_caption(o[lang])}
    for i, opt in enumerate(options):
        opt["picked"] = i == index
    content.pop("meme_custom", None)
    _meme_saved(sector, out_dir, content, f"picked meme option {index + 1} ({o['template']})")


def custom_meme(
    sector: Sector, out_dir: Path, content: dict[str, Any], template: str, texts: dict[str, str]
) -> None:
    """The editor's own captions (top_<lang>, bottom_<lang>) on one of the sector's templates."""
    _not_sent(content)
    if template not in sector.meme_templates:
        raise ReviewError(f"Unknown meme template {template!r}.")
    for lang in LANGS:
        top, bottom = (" ".join(texts.get(f"{k}_{lang}", "").split()) for k in ("top", "bottom"))
        if not top and not bottom:
            raise ReviewError(f"Write at least one {lang.upper()} caption line.")
        content[lang]["meme"] = {"template": template, "top_text": top, "bottom_text": bottom}
    for opt in content.get("meme_options") or []:
        opt["picked"] = False
    content["meme_custom"] = True
    _meme_saved(sector, out_dir, content, f"wrote a custom meme caption on {template}")


def edit_meme_caption(
    sector: Sector, out_dir: Path, content: dict[str, Any], lang: str, line: str, text: str
) -> None:
    """One meme caption line (line top or bottom) edited on the Ready to send page: the
    captions become custom ones on the same template, the other lines kept."""
    if lang not in LANGS or line not in ("top", "bottom"):
        raise ReviewError(f"Unknown meme caption {line}_{lang}.")
    texts = {f"{k}_{lg}": content[lg]["meme"].get(f"{k}_text", "") for k in ("top", "bottom")
             for lg in LANGS}  # fmt: skip
    if " ".join(text.split()) == texts[f"{line}_{lang}"]:
        return
    texts[f"{line}_{lang}"] = text
    custom_meme(sector, out_dir, content, content[lang]["meme"]["template"], texts)


# The Ready to send page's own texts: empty means the default the kit computes.
SEND_FIELDS = ("subject", "preview", "footer")


def save_send_texts(
    out_dir: Path,
    content: dict[str, Any],
    form: dict[str, str],
    defaults: dict[str, str] | None = None,
) -> bool:
    """Save subject_<lang>, preview_<lang> and footer_<lang> (content[<lang>][<field>]). A value
    left empty or equal to its default (`defaults`, by the same keys) goes back to the default.
    These texts carry no facts of their own, so no check runs again. True when one changed."""
    _not_sent(content)
    lines = []
    for lang in LANGS:
        for name in SEND_FIELDS:
            key = f"{name}_{lang}"
            if key not in form:
                continue
            new = " ".join(form[key].split())
            if defaults and new == defaults.get(key):
                new = ""
            old = content[lang].get(name) or ""
            if new == old:
                continue
            if new:
                content[lang][name] = new
            else:
                content[lang].pop(name, None)
            lines.append(f"edited the {name} ({lang}): {old or '(default)'!r} -> "
                         f"{new or '(default)'!r}")  # fmt: skip
    if not lines:
        return False
    _touched(out_dir, content)
    save_content(out_dir, content)
    for line in lines:
        log(out_dir, line)
    return True


def _caption(c: dict[str, str]) -> dict[str, str]:
    return {"top_text": c.get("top_text", ""), "bottom_text": c.get("bottom_text", "")}


def _meme_saved(sector: Sector, out_dir: Path, content: dict[str, Any], line: str) -> None:
    _touched(out_dir, content)
    save_content(out_dir, content)
    _save_db(sector, content)
    log(out_dir, line)
    # The code checks now; the intro's model checks (they compare the two captions) are queued.
    queue_model_checks(content, {INTRO})
    recheck(sector, out_dir, content, set(), None)
    rebuild_images(sector, out_dir, content)


# ---------- photos ----------


def photo_entries(out_dir: Path, content: dict[str, Any]) -> dict[int, dict[str, Any]]:
    """photos.json per story, with "stale" when the story's link changed since the search."""
    data = photos.load_photos(out_dir).get("stories", {})
    out = {}
    for s in content["en"]["stories"]:
        n = int(s["position"])
        entry = data.get(str(n))
        if entry:
            out[n] = {**entry, "stale": entry.get("story_url") != s["source_url"]}
    return out


def pick_photo(
    sector: Sector, out_dir: Path, content: dict[str, Any], n: int, index: int | None
) -> None:
    """Choose candidate `index` for story n (None: no photo) and rebuild the cards."""
    _not_sent(content)
    data = photos.load_photos(out_dir)
    entry = data.get("stories", {}).get(str(n))
    if entry is None:
        raise ReviewError(f"Story {n} has no photo search yet: use Find photos.")
    if index is not None and not 0 <= index < len(entry["candidates"]):
        raise ReviewError("No such photo.")
    entry["chosen"] = index
    photos.save_photos(out_dir, data)
    if index is None:
        what = "no photo (plain card)"
    else:
        c = entry["candidates"][index]
        what = f"{'logo' if c.get('kind') == 'logo' else 'photo'} {c['file']} ({c['credit_en']})"
    _touched(out_dir, content)
    save_content(out_dir, content)
    log(out_dir, f"story {n}: chose {what}")
    rebuild_images(sector, out_dir, content)


def find_photos(
    sector: Sector,
    out_dir: Path,
    content: dict[str, Any],
    n: int,
    subject: str = "",
    llm: LLM | None = None,
    client: httpx.Client | None = None,
) -> None:
    """Run the photo step again for story n (optionally with the editor's subject)."""
    _not_sent(content)
    photos.run(sector, out_dir, content, llm=llm, client=client, only=n, subject=subject)
    entry = photos.load_photos(out_dir)["stories"][str(n)]
    _touched(out_dir, content)
    save_content(out_dir, content)
    log(out_dir, f"story {n}: found photos again for {entry['subject']!r}: "
                 f"{len(entry['candidates'])} candidates")  # fmt: skip
    rebuild_images(sector, out_dir, content)


# ---------- regenerate ----------


def regenerate_story(
    sector: Sector, out_dir: Path, n: int, llm: LLM | None = None, status_of: Any = None
) -> None:
    """make write STORY=n for this issue; the review state (reviewed, OK notes, the review log)
    is kept, and the issue is a draft again."""
    before = load_content(out_dir)
    _not_sent(before)
    log_lines = review_log(out_dir)
    kwargs = {"status_of": status_of} if status_of else {}
    code = write_issue(sector, before["slug"], Timer(), llm=llm, only=n, **kwargs)
    if code != 0:
        raise ReviewError(f"Regenerating story {n} failed (see the terminal running make review).")
    after = load_content(out_dir)
    for key in ("reviewed", "kit_exported_at", "sent_at"):
        if key in before:
            after[key] = before[key]
    after["kit_outdated"] = status(before) == EXPORTED or before.get("kit_outdated", False)
    save_content(out_dir, after)
    report = out_dir / "report.md"
    if log_lines:
        report.write_text(
            report.read_text("utf-8").rstrip("\n") + f"\n\n{LOG_HEADING}\n\n"
            + "".join(f"- {x}\n" for x in log_lines),
            encoding="utf-8",
        )  # fmt: skip
    log(out_dir, f"regenerated story {n}: {after['en']['stories'][n - 1]['headline']!r}")
    rebuild_images(sector, out_dir, after)


# ---------- export and sent ----------


def export_kit(sector: Sector, out_dir: Path, content: dict[str, Any]) -> Path:
    """kit.build_kit (make kit), only when every failure is fixed or reviewed, OK."""
    _not_sent(content)
    waiting = model_pending(content)
    if waiting:
        stories = pending_label(waiting)
        if model_state(content).get("state") == "failed":
            raise ReviewError(f"The model checks failed for {stories}: run them again.")
        raise ReviewError(f"The model checks are still running for {stories}: wait for "
                          "them to finish.")  # fmt: skip
    blocking = open_failures(content)
    if len(blocking) == 1:
        raise ReviewError("1 failure is still open: fix it or mark it reviewed, OK first.")
    if blocking:
        raise ReviewError(
            f"{len(blocking)} failures are still open: fix them or mark them reviewed, OK first."
        )
    folder = kit.build_kit(sector, out_dir, content)
    content["status"] = EXPORTED
    content["kit_exported_at"] = now_utc()
    content.pop("kit_outdated", None)
    save_content(out_dir, content)
    log(out_dir, f"exported the copy kit to {folder}")
    return folder


def kit_files(sector: Sector, slug: str) -> list[dict[str, Any]]:
    folder = kit.kit_dir(sector, slug)
    if not folder.exists():
        return []
    return [
        {"path": p.relative_to(folder).as_posix(), "kb": p.stat().st_size / 1024}
        for p in sorted(folder.rglob("*"))
        if p.is_file()
    ]


def mark_sent(sector: Sector, out_dir: Path, content: dict[str, Any], day: str) -> None:
    """Record the day the founder sent the issue from Brevo."""
    if status(content) != EXPORTED:
        raise ReviewError("Export the copy kit first: the sent issue is the exported kit.")
    try:
        sent = date.fromisoformat(day)
    except ValueError as e:
        raise ReviewError("The send date must look like 2026-12-06.") from e
    content["status"] = SENT
    content["sent_at"] = sent.isoformat()
    save_content(out_dir, content)
    with connect(sector.db_path) as conn:
        conn.execute(
            "UPDATE issues SET status = 'sent', sent_at = ? WHERE slug = ?",
            (sent.isoformat(), content["slug"]),
        )
        conn.commit()
    log(out_dir, f"marked as sent in Brevo on {sent.isoformat()}")


def show_in_finder(path: Path, run: Callable[..., Any] = subprocess.Popen) -> None:
    """Open the folder in Finder (macOS), Explorer (Windows) or the file manager (Linux)."""
    if sys.platform == "darwin":
        run(["open", str(path)])
    elif sys.platform == "win32":
        run(["explorer", str(path)])
    elif shutil.which("xdg-open"):
        run(["xdg-open", str(path)])
    else:
        raise ReviewError(f"Open this folder yourself: {path}")
