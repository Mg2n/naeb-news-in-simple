"""Writer: JSON parsing, rewrites on rule breaks, the issue in the database and the output files.
Ollama is mocked: no model needed."""

import json
from collections import deque
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from newsinsimple.checks import LinkStatus, parse_factcheck
from newsinsimple.db import connect
from newsinsimple.ollama import InvalidReply, ask_json, load_prompt, render
from newsinsimple.rank import Timer
from newsinsimple.sector import Sector
from newsinsimple.write import (
    WRITE_SCHEMA,
    IssueLocked,
    Pick,
    WritePrompts,
    home_first,
    load_picks,
    parse_intro_meme,
    parse_written,
    style_guide,
    upsert_issue,
    write_issue,
    write_story,
)


class QueueLLM:
    def __init__(self, *replies: str) -> None:
        self.replies = deque(replies)
        self.prompts: list[str] = []

    def generate_json(self, prompt: str, schema: dict[str, Any]) -> str:
        self.prompts.append(prompt)
        return self.replies.popleft()


def written(headline: str, body: str) -> str:
    return json.dumps({"headline": headline, "body": body})


def fc_reply(*claims: tuple[str, str, bool, str]) -> str:
    return json.dumps(
        {
            "claims": [
                {"claim": c, "kind": k, "supported": ok, "evidence": ev, "why": "w"}
                for c, k, ok, ev in claims
            ]
        }
    )


PICK = Pick(
    article_id=1,
    title="Fuel prices rise 5% in Saudi Arabia",
    text="Saudi Aramco raised fuel prices by 5% on Monday. The change starts on 1 December.",
    text_source="full",
    published_at="2026-11-25T08:00:00+00:00",
    url="https://example.com/a",
    publisher="Arab News",
    lang="en",
    scores={"total": 20},
)

# ---------- JSON parsing ----------


def test_parse_written_cleans_spaces_and_ignores_a_source_name() -> None:
    w = parse_written(
        {"headline": "  Fuel  prices\nrise ", "body": "Up 5%.", "source_name": " AN "}
    )
    assert (w.headline, w.body, w.source_name) == ("Fuel prices rise", "Up 5%.", "")


def test_parse_written_rejects_empty_and_missing() -> None:
    with pytest.raises(InvalidReply):
        parse_written({"headline": " ", "body": "x", "source_name": ""})
    with pytest.raises(KeyError):
        parse_written({"headline": "x"})


def test_ask_json_strips_fences_and_think_and_retries() -> None:
    llm = QueueLLM(
        "not json at all",
        '<think>hmm</think>```json\n{"headline": "عنوان", "body": "نص"}\n```',
    )
    w = ask_json(llm, "p", WRITE_SCHEMA, parse_written)
    assert w.headline == "عنوان" and len(llm.prompts) == 2


def test_ask_json_gives_up_after_retries() -> None:
    llm = QueueLLM("[]", "{}", '{"headline": ""}')
    with pytest.raises(InvalidReply):
        ask_json(llm, "p", WRITE_SCHEMA, parse_written)


def test_parse_factcheck_kinds_and_evidence() -> None:
    article = "Owners can check their VIN on Recalls.sa. The repair is free."
    claims = parse_factcheck(
        json.loads(
            fc_reply(
                ("Check your VIN on Recalls.sa", "new_fact", True, "check their VIN on Recalls.sa"),
                ("Drivers in the Gulf face fines", "new_fact", False, "not found"),
                ("This can save money", "editor_explanation", True, "-"),
                ("Visit Recalls.sa for help", "editor_explanation", True, "-"),
                ("Repairs take 2 days", "new_fact", True, "not found"),
                ("Free repairs", "new_fact", True, "The repairs cost nothing at all ever"),
            )
        ),
        article,
    )
    assert [c.flagged for c in claims] == [False, True, False, True, True, False]
    assert claims[3].kind == "new_fact"  # a website is always a fact
    assert claims[4].evidence == "not found" and not claims[4].supported
    assert claims[0].evidence_in_article and not claims[5].evidence_in_article


def test_parse_factcheck_rejects_a_non_list() -> None:
    assert parse_factcheck({"claims": []}) == []
    with pytest.raises(InvalidReply):
        parse_factcheck({"claims": "none"})


def test_parse_intro_meme_picks_the_funniest_valid_option() -> None:
    def opt(template: str, funny: object, top: str) -> dict:
        return {
            "template": template,
            "idea": "i",
            "funny": funny,
            "en": {"top_text": top, "bottom_text": "b"},
            "ar": {"top_text": "فوق", "bottom_text": "تحت"},
        }

    data = {
        "intro_ar": "أهلًا",
        "intro_en": "Hello",
        "memes": [opt("parking", 5, "one"), opt("beach", 10, "two"), opt("traffic", "7", "three")],
    }
    im = parse_intro_meme(data, ("traffic", "parking"))
    assert im.template == "traffic" and im.meme_en["top_text"] == "three"  # beach is not a template
    assert len(im.options) == 2 and im.chosen == 1
    with pytest.raises(InvalidReply):
        parse_intro_meme({**data, "memes": [opt("beach", 9, "x")]}, ("traffic", "parking"))


# ---------- writing ----------


def en_template(cars: Sector) -> str:
    return render(load_prompt("write_en.txt", cars), partial=True, style="S")


def test_write_story_rewrites_until_the_rules_pass(cars: Sector) -> None:
    llm = QueueLLM(
        written("Fuel prices rise", "Prices rose by 7% on Monday."),  # 7 is not in the article
        written("Fuel prices rise", "Aramco raised fuel prices by 5% on Monday. " * 2),
    )
    res = write_story(llm, en_template(cars), PICK, "en")
    assert res.attempts == 2 and res.problems_left == []
    assert "These numbers are not in the article: 7" in llm.prompts[1]
    assert "Previous body: Prices rose by 7% on Monday." in llm.prompts[1]


def test_write_story_keeps_last_answer_when_rules_still_fail(cars: Sector) -> None:
    bad = written("Fuel prices rise", "Prices rose by 7%.")
    res = write_story(QueueLLM(bad, bad, bad), en_template(cars), PICK, "en")
    assert res.attempts == 3 and res.problems_left and res.written.body == "Prices rose by 7%."


def test_write_story_rewrites_a_flagged_claim(cars: Sector) -> None:
    prompts = WritePrompts(en_template(cars), factcheck=load_prompt("factcheck.txt", cars))
    llm = QueueLLM(
        written("Fuel prices rise", "Aramco raised prices by 5%. Gulf drivers pay more too."),
        fc_reply(("Gulf drivers pay more", "new_fact", False, "not found")),
        written("Fuel prices rise", "Aramco raised prices by 5% on Monday."),
        fc_reply(("Aramco raised prices by 5%", "new_fact", True, "raised fuel prices by 5%")),
    )
    res = write_story(llm, prompts, PICK, "en")
    assert res.attempts == 2 and res.problems_left == []
    assert "The article does not support this: 'Gulf drivers pay more'" in llm.prompts[2]
    assert res.claims is not None and not any(c.flagged for c in res.claims)


def test_long_headline_gets_the_short_prompt(cars: Sector) -> None:
    long_h = "Saudi Aramco raises fuel prices by five percent this week"
    prompts = WritePrompts(
        en_template(cars),
        factcheck=load_prompt("factcheck.txt", cars),
        headline=load_prompt("headline_short.txt", cars),
    )
    ok = fc_reply(("prices up 5%", "new_fact", True, "raised fuel prices by 5%"))
    body = "Aramco raised fuel prices by 5% on Monday."
    llm = QueueLLM(
        written(long_h, body),
        ok,
        written(long_h, body),
        ok,
        written(long_h, body),
        ok,
        '{"headline": "Aramco raises fuel prices by 5%"}',
        ok,
    )
    res = write_story(llm, prompts, PICK, "en")
    assert res.headline_shortened and res.written.headline == "Aramco raises fuel prices by 5%"
    assert res.problems_left == [] and "at most 8 words, in English" in llm.prompts[6]


def test_headline_that_stays_long_is_kept(cars: Sector) -> None:
    long_h = "Saudi Aramco raises fuel prices by five percent this week"
    prompts = WritePrompts(en_template(cars), headline=load_prompt("headline_short.txt", cars))
    body = "Aramco raised fuel prices by 5% on Monday."
    llm = QueueLLM(*[written(long_h, body)] * 3, *[json.dumps({"headline": long_h})] * 2)
    res = write_story(llm, prompts, PICK, "en")
    assert not res.headline_shortened and res.written.headline == long_h
    assert res.problems_left and res.problems_left[0].startswith("The headline has 10 words")


def test_prompts_fill_every_placeholder(cars: Sector) -> None:
    for lang in ("ar", "en"):
        tpl = render(load_prompt(f"write_{lang}.txt", cars), partial=True, style="S")
        render(tpl, title="t", source="s", published="p", text="x", feedback="")
        assert cars.newsletter_name_en in tpl or cars.newsletter_name_ar in tpl
    render(load_prompt("intro_meme.txt", cars), stories="1. x")
    render(load_prompt("factcheck.txt", cars), headline="h", body="b", title="t", text="x")
    render(
        load_prompt("headline_short.txt", cars),
        max_words=8,
        language="English",
        words=9,
        headline="h",
        body="b",
    )
    assert "fuel_station" in load_prompt("intro_meme.txt", cars)


def test_style_guide_has_shared_rules_and_sector_examples(cars: Sector) -> None:
    ar = style_guide(cars, "ar")
    assert "60 كلمة" in ar and "10 جمل جيدة" in ar and "5 جمل سيئة" in ar
    en = style_guide(cars, "en")
    assert "60 words" in en and "10 good sentences" in en and "5 bad sentences" in en


# ---------- the issue ----------


def test_upsert_issue_numbers_and_locks(tmp_path: Path) -> None:
    with connect(tmp_path / "p.db") as conn:
        assert upsert_issue(conn, "2026-11-29")[1] == 1
        assert upsert_issue(conn, "2026-12-06")[1] == 2
        assert upsert_issue(conn, "2026-11-29")[1] == 1  # a rerun keeps its number
        conn.execute("UPDATE issues SET status = 'approved' WHERE slug = '2026-11-29'")
        with pytest.raises(IssueLocked):
            upsert_issue(conn, "2026-11-29")


ARTICLES = [
    ("Fuel prices rise 5% in Saudi Arabia", "Aramco raised fuel prices by 5% on Monday.", 20),
    ("Riyadh opens 12 new charging stations", "The city opened 12 charging stations.", 18),
    ("Kuwait raises fines for phone use", "Kuwait raised the fine to 75 Kuwaiti dinars.", 16),
]


def seed(conn: Any, week: str) -> None:
    conn.execute(
        "INSERT INTO sources (id, name, url, lang, region) "
        "VALUES (1, 'S', 'https://s', 'en', 'gulf')"
    )
    for i, (title, text, total) in enumerate(ARTICLES, 1):
        conn.execute(
            "INSERT INTO articles (id, source_id, url, title, text, text_source, published_at, "
            "lang, publisher, week, status, score_total, scores_json) "
            "VALUES (?, 1, ?, ?, ?, 'full', '2026-11-25T08:00:00+00:00', 'en', 'Arab News', ?, "
            "'picked', ?, ?)",
            (
                i,
                f"https://www.arabnews.com/node/{i}",
                title,
                text,
                week,
                total,
                json.dumps({"total": total}),
            ),
        )
    conn.commit()


class RoutingLLM:
    """Answers each prompt by its kind; the writer copies the article's first sentence."""

    def generate_json(self, prompt: str, schema: dict[str, Any]) -> str:
        if "fact-checker" in prompt:
            return '{"claims": []}'
        if "state the same facts" in prompt:
            return '{"mismatches": []}'
        if "مدقق لغوي" in prompt:
            texts = json.loads(prompt.split("النصوص (JSON):\n")[1].split("\n\nأجب")[0])
            return json.dumps({"texts": texts}, ensure_ascii=False)
        if "same news event" in prompt:
            return '{"same": false}'
        if "intro_en" in prompt:
            cap = {"top_text": "a", "bottom_text": "b"}
            memes = [
                {"template": t, "idea": "i", "en": cap, "ar": cap, "funny": f}
                for t, f in (("parking", 4), ("traffic", 8), ("showroom", 8))
            ]
            return json.dumps({"intro_ar": "أهلًا", "intro_en": "Hi", "memes": memes})
        fact = prompt.split("Text:\n" if "Text:\n" in prompt else "النص:\n")[1].split(".")[0]
        if "النسخة العربية" in prompt:
            nums = "".join(c for c in fact if c.isdigit())
            return written("عنوان الخبر", f"الخبر باختصار رقم {nums} " + "كلمة " * 20)
        return written("Headline here", f"{fact}. " + "word " * 20)


def test_write_issue_end_to_end(cars: Sector, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TIMEZONE", "Asia/Riyadh")
    week = "2026-11-29"
    with connect(cars.db_path) as conn:
        seed(conn, week)
    assert [p.article_id for p in load_picks(connect(cars.db_path), week)] == [1, 2, 3]

    code = write_issue(
        cars, week, Timer(), llm=RoutingLLM(), status_of=lambda url: LinkStatus(200, url)
    )
    out = cars.output_dir / week
    content = json.loads((out / "content.json").read_text("utf-8"))
    assert code == 0, content["checks"]
    assert content["issue_number"] == 1 and content["ar"]["dir"] == "rtl"
    assert [s["headline"] for s in content["en"]["stories"]] == ["Headline here"] * 3
    assert content["ar"]["meme"] == {"template": "traffic", "top_text": "a", "bottom_text": "b"}
    assert [o["picked"] for o in content["meme_options"]] == [False, True, False]
    assert content["ar"]["stories"][0]["source_name"] == "عرب نيوز"
    assert content["en"]["stories"][0]["source_name"] == "Arab News"
    report = (out / "report.md").read_text("utf-8")
    assert "Checks: PASSED" in report and "### 3. Kuwait raises fines" in report
    with connect(cars.db_path) as conn:
        rows = conn.execute("SELECT position, body_ar FROM stories ORDER BY position").fetchall()
        assert [r["position"] for r in rows] == [1, 2, 3]
        assert "75" in rows[2]["body_ar"]
        assert conn.execute("SELECT intro_en FROM issues").fetchone()[0] == "Hi"


def test_write_issue_factchecks_the_intro_against_the_stories(
    cars: Sector, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("TIMEZONE", "Asia/Riyadh")
    week = "2026-11-29"
    with connect(cars.db_path) as conn:
        seed(conn, week)
    intro_prompts: list[str] = []

    class IntroClaims(RoutingLLM):
        def generate_json(self, prompt: str, schema: dict[str, Any]) -> str:
            if "fact-checker" in prompt and "This week's stories" in prompt:
                intro_prompts.append(prompt)
                claim = "Hi" if "Summary body: Hi" in prompt else "أهلًا"
                return fc_reply((claim, "new_fact", False, "not found"))
            return super().generate_json(prompt, schema)

    write_issue(cars, week, Timer(), llm=IntroClaims(), status_of=lambda u: LinkStatus(200, u))
    content = json.loads((cars.output_dir / week / "content.json").read_text("utf-8"))
    fails = [(f["check"], f["story"], f["lang"]) for f in content["checks"]["failures"]]
    assert fails == [("intro facts", None, "ar"), ("intro facts", None, "en")]
    assert len(intro_prompts) == 2 and all("Headline here" in p for p in intro_prompts)


# ---------- proofreading and Arabic-English repair ----------


def test_proofread_keeps_fixes_and_rejects_fact_changes() -> None:
    from newsinsimple.write import proofread_ar

    texts = {"a": "يهم من يستهلك وقودًا كثيرة في 2026", "b": "الغرامة 50 ألف ريال قطري", "c": "تمام"}
    llm = QueueLLM(
        json.dumps(
            {
                "texts": {
                    "a": "يهم من يستهلك وقودًا كثيرًا في 2026",  # grammar fix: kept
                    "b": "الغرامة 60 ألف ريال قطري",  # changed a number: rejected
                    "c": "تمام",
                }
            },
            ensure_ascii=False,
        )
    )
    pr = proofread_ar(llm, "{{texts}}", texts)
    assert pr.texts["a"].endswith("وقودًا كثيرًا في 2026") and pr.texts["b"] == texts["b"]
    assert set(pr.changed) == {"a"} and set(pr.rejected) == {"b"}


def test_write_pair_rewrites_the_wrong_language(cars: Sector) -> None:
    from newsinsimple.write import Prompts, write_pair

    pick = Pick(
        article_id=2,
        title="Qatar's new traffic law",
        text="Motorists face up to 3 years in prison, "
        "a fine of up to 50,000 Qatari riyals, or both.",
        text_source="full",
        published_at="2026-12-01T00:00:00+00:00",
        url="https://gulfnews.com/x",
        publisher="Gulf News",
        lang="en",
        scores={"country": "QA"},
    )
    ar_and = "غرامة تصل إلى 50 ألف ريال قطري و3 سنوات سجن للمخالفين في قطر"
    ar_or = "غرامة تصل إلى 50 ألف ريال قطري أو سجن حتى 3 سنوات أو كلاهما"
    en = "Fines of up to 50,000 Qatari riyals or 3 years in prison, or both."
    mismatch = {
        "aspect": "and_or",
        "ar": ar_and,
        "en": en,
        "correct": "en",
        "why": "or",
        "article": "a fine of up to 50,000 Qatari riyals, or both",
    }
    llm = QueueLLM(
        written("قانون مرور جديد في قطر", ar_and),
        written("Qatar's new traffic law", en),
        json.dumps({"texts": {"headline": "قانون مرور جديد في قطر", "body": ar_and}}),
        json.dumps({"mismatches": [mismatch]}),
        written("قانون مرور جديد في قطر", ar_or),  # the Arabic is rewritten, not the English
        json.dumps({"texts": {"headline": "قانون مرور جديد في قطر", "body": ar_or}}),
        json.dumps({"mismatches": []}),
    )
    prompts = Prompts(
        write={
            lang: WritePrompts(
                render(load_prompt(f"write_{lang}.txt", cars), partial=True, style="S")
            )
            for lang in ("ar", "en")
        },
        proofread=load_prompt("proofread_ar.txt", cars),
        crosslang=load_prompt("crosslang.txt", cars),
    )
    pair = write_pair(llm, prompts, pick)
    assert pair.results["ar"].written.body == ar_or and pair.results["en"].written.body == en
    assert pair.mismatches == [] and len(pair.first_mismatches) == 1
    assert "The article says: 'a fine of up to 50,000 Qatari riyals, or both'" in llm.prompts[4]
    assert not llm.replies


def test_missing_website_is_added_to_the_other_edition(cars: Sector) -> None:
    from newsinsimple.checks import Written
    from newsinsimple.write import Prompts, WriteResult, keep_domains

    pick = replace_pick(text="Owners can check their car on Recalls.sa before visiting a dealer.")
    prompts = Prompts(
        write={lang: WritePrompts(f"WRITE {lang} {{{{feedback}}}}") for lang in ("ar", "en")},
        proofread="",
        crosslang="",
    )
    results = {
        "ar": WriteResult(Written("استدعاء", "تحقق من سيارتك عبر الموقع الرسمي", ""), 1, []),
        "en": WriteResult(Written("Recall", "Check your car on Recalls.sa.", ""), 1, []),
    }
    llm = QueueLLM(written("استدعاء", "تحقق من سيارتك عبر موقع Recalls.sa"))
    out = keep_domains(llm, prompts, pick, results)
    assert "Recalls.sa" in out["ar"].written.body and out["ar"].attempts == 2
    assert "The article gives the website recalls.sa" in llm.prompts[0]
    assert out["en"] is results["en"]


def replace_pick(**kw: Any) -> Pick:
    from dataclasses import replace

    return replace(PICK, **kw)


def test_draft_with_failures_still_exits_0(
    cars: Sector, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("TIMEZONE", "Asia/Riyadh")
    week = "2026-11-29"
    with connect(cars.db_path) as conn:
        seed(conn, week)
    code = write_issue(
        cars, week, Timer(), llm=RoutingLLM(), status_of=lambda url: LinkStatus(404, url)
    )
    assert code == 0
    assert "Draft ready: 3 failures to review" in capsys.readouterr().out


def test_no_picks_exits_non_zero(cars: Sector) -> None:
    assert write_issue(cars, "2026-11-29", Timer(), llm=RoutingLLM()) == 1


def test_story_option_rewrites_one_story_and_keeps_the_rest(
    cars: Sector, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("TIMEZONE", "Asia/Riyadh")
    week = "2026-11-29"
    with connect(cars.db_path) as conn:
        seed(conn, week)
    ok = {"status_of": lambda url: LinkStatus(200, url)}
    assert write_issue(cars, week, Timer(), llm=RoutingLLM(), **ok) == 0
    path = cars.output_dir / week / "content.json"
    content = json.loads(path.read_text("utf-8"))
    for lang in ("ar", "en"):
        for st in content[lang]["stories"]:
            st["headline"] = f"Kept {st['position']}" if lang == "en" else f"محفوظ {st['position']}"
    content["en"]["intro"] = "Kept intro"
    path.write_text(json.dumps(content, ensure_ascii=False), "utf-8")

    assert write_issue(cars, week, Timer(), llm=RoutingLLM(), only=2, **ok) == 0
    after = json.loads(path.read_text("utf-8"))
    assert [st["headline"] for st in after["en"]["stories"]] == [
        "Kept 1",
        "Headline here",
        "Kept 3",
    ]
    assert [st["headline"] for st in after["ar"]["stories"]] == [
        "محفوظ 1",
        "عنوان الخبر",
        "محفوظ 3",
    ]
    assert after["en"]["intro"] == "Kept intro"
    assert write_issue(cars, week, Timer(), llm=RoutingLLM(), only=4, **ok) == 1


# ---------- order: the home country's story first ----------


def _pick(i: int, country: str, total: int) -> Pick:
    return replace(
        PICK, article_id=i, title=f"Story {i}", scores={"total": total, "country": country}
    )


def test_home_story_leads_even_when_a_gulf_story_scores_higher() -> None:
    picks = [_pick(1, "AE", 22), _pick(2, "QA", 20), _pick(3, "SA", 18)]
    order, note = home_first(picks, "SA")
    assert [p.article_id for p in order] == [3, 1, 2]  # the others keep their score order
    assert note.startswith("SA story moved to 1 (was 3): Story 3 (score 18)")
    assert "Story 1 (AE, 22), Story 2 (QA, 20)" in note


def test_only_the_best_home_story_moves_and_nothing_moves_without_one() -> None:
    picks = [_pick(1, "AE", 22), _pick(2, "SA", 20), _pick(3, "SA", 18)]
    assert [p.article_id for p in home_first(picks, "sa")[0]] == [2, 1, 3]
    lead = [_pick(1, "SA", 22), _pick(2, "AE", 20), _pick(3, "QA", 18)]
    assert home_first(lead, "SA") == (lead, "")
    none = [_pick(1, "AE", 22), _pick(2, "QA", 20), _pick(3, "", 18)]
    assert home_first(none, "SA") == (none, "")


def _seed_countries(conn: Any, week: str, countries: list[str]) -> None:
    seed(conn, week)
    for i, c in enumerate(countries, 1):
        total = conn.execute("SELECT score_total FROM articles WHERE id = ?", (i,)).fetchone()[0]
        conn.execute("UPDATE articles SET scores_json = ? WHERE id = ?",
                     (json.dumps({"total": total, "country": c}), i))  # fmt: skip
    conn.commit()


def test_write_puts_the_home_story_first_and_logs_it(
    cars: Sector, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("TIMEZONE", "Asia/Riyadh")
    week = "2026-11-29"
    with connect(cars.db_path) as conn:
        _seed_countries(conn, week, ["AE", "QA", "SA"])
    ok = {"status_of": lambda url: LinkStatus(200, url)}
    assert write_issue(cars, week, Timer(), llm=RoutingLLM(), **ok) == 0
    content = json.loads((cars.output_dir / week / "content.json").read_text("utf-8"))
    assert [s["article_id"] for s in content["en"]["stories"]] == [3, 1, 2]
    assert [s["position"] for s in content["en"]["stories"]] == [1, 2, 3]
    report = (cars.output_dir / week / "report.md").read_text("utf-8")
    assert "Order: SA story moved to 1 (was 3)" in report
    # Regenerating one story keeps the draft's order.
    assert write_issue(cars, week, Timer(), llm=RoutingLLM(), only=2, **ok) == 0
    content = json.loads((cars.output_dir / week / "content.json").read_text("utf-8"))
    assert [s["article_id"] for s in content["en"]["stories"]] == [3, 1, 2]


def test_regenerating_an_older_draft_keeps_its_order(
    cars: Sector, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("TIMEZONE", "Asia/Riyadh")
    week = "2026-11-29"
    with connect(cars.db_path) as conn:
        _seed_countries(conn, week, ["AE", "QA", "SA"])
    ok = {"status_of": lambda url: LinkStatus(200, url)}
    assert write_issue(cars, week, Timer(), llm=RoutingLLM(), **ok) == 0
    path = cars.output_dir / week / "content.json"
    content = json.loads(path.read_text("utf-8"))
    for lang in ("ar", "en"):  # as a draft written before the order rule: score order
        st = content[lang]["stories"]
        st[:] = [st[1], st[2], st[0]]
    path.write_text(json.dumps(content, ensure_ascii=False), "utf-8")
    assert write_issue(cars, week, Timer(), llm=RoutingLLM(), only=3, **ok) == 0
    content = json.loads(path.read_text("utf-8"))
    assert [s["article_id"] for s in content["en"]["stories"]] == [1, 2, 3]


# ---------- why it matters: evidence ----------


def test_evidence_must_be_a_real_passage_of_the_article() -> None:
    from newsinsimple.checks import evidence_in

    article = "قالت الإدارة إن المهلة   تنتهي في 23 نوفمبر، ويجب إخراج المركبة أو ترسيمها."
    assert evidence_in(
        "«قالت الادارة ان المهلة تنتهي في 23 نوفمبر»", article
    )  # أ/ا, spaces, quotes
    assert evidence_in("يجب إخراج المركبة أو ترسيمها.", article)
    assert not evidence_in("ويجب دفع غرامة على المركبة", article)  # not in the article
    assert not evidence_in("المهلة تنتهي", article)  # too short to prove anything
    assert evidence_in("The deadline ends  on 23 November", "the deadline ends on 23 November.")


def test_why_without_valid_evidence_is_dropped(cars: Sector) -> None:
    from newsinsimple.checks import Written
    from newsinsimple.write import Reply, with_why

    facts = Written("Gulf cars must leave", "The 90-day grace period ended.", "")
    article = "The 90-day grace period ended. Owners must take the cars out or register them."
    w, why = with_why(
        Reply(facts, "Act now to avoid penalties.", "Owners face penalties."), article
    )
    assert w.body == "The 90-day grace period ended." and not why.kept
    assert "DROPPED" in why.line() and "penalties" in why.line()
    w, why = with_why(
        Reply(facts, "If you own one, register it.", "Owners must take the cars out or register"),
        article,
    )
    assert w.body == "The 90-day grace period ended. If you own one, register it." and why.kept
    w, why = with_why(Reply(facts, "", ""), article)
    assert w.body == facts.body and why.line() == "none written (plain facts only)"


def test_write_story_drops_an_unsupported_why_and_reports_it(cars: Sector) -> None:
    reply = {
        "headline": "Fuel prices rise 5%",
        "body": "Saudi Aramco raised fuel prices by 5% on Monday.",
        "why": "Owners will pay higher fines.",
        "evidence": "owners will pay higher fines",
    }
    res = write_story(QueueLLM(json.dumps(reply)), en_template(cars), PICK, "en")
    assert res.written.body == "Saudi Aramco raised fuel prices by 5% on Monday."
    assert res.why and not res.why.kept


def test_the_factcheck_runs_on_the_checker_model_not_the_writer(cars: Sector) -> None:
    prompts = WritePrompts(en_template(cars), factcheck=load_prompt("factcheck.txt", cars))
    writer = QueueLLM(written("Fuel prices rise", "Aramco raised prices by 5% on Monday."))
    checker = QueueLLM(fc_reply(("Aramco raised prices by 5%", "new_fact", True, "by 5%")))
    res = write_story(writer, prompts, PICK, "en", checker=checker)
    assert len(writer.prompts) == 1 and len(checker.prompts) == 1
    assert res.claims is not None and res.problems_left == []


def test_write_model_defaults_to_ollama_model() -> None:
    from newsinsimple.config import Settings

    assert Settings(ollama_model="a").writer == "a"
    assert Settings(ollama_model="a", write_model="b").writer == "b"


def test_evidence_with_a_one_letter_slip_still_matches() -> None:
    from newsinsimple.checks import evidence_in

    article = (
        "استيفاء الشروط\nوأوضحت الهيئة أن تصحيح وضع المركبة يتم إما بإخراجها من المملكة، "
        "أو ترسيمها وإصدار لوحات سعودية، من خلال تفويض مخلص جمركي."
    )
    slip = "ووضحت الهيئة أن تصحيح وضع المركبة يتم إما بإخراجها من المملكة، أو ترسيمها"
    assert evidence_in(slip, article)  # ووضحت for وأوضحت
    assert evidence_in("استيفاء الشروط " + slip, article)  # a heading run into the paragraph
    other = "وأوضحت الهيئة أن على المالك دفع غرامة مالية قبل إخراج المركبة من المملكة"
    assert not evidence_in(other, article)


def test_why_the_evidence_does_not_support_is_dropped(cars: Sector) -> None:
    from newsinsimple.write import SUPPORT_SCHEMA  # noqa: F401

    prompts = WritePrompts(en_template(cars), support=load_prompt("why_support.txt", cars))
    reply = {
        "headline": "Fuel prices rise 5%",
        "body": "Saudi Aramco raised fuel prices by 5% on Monday.",
        "why": "This will create jobs in Saudi Arabia.",
        "evidence": "The change starts on 1 December.",
    }
    writer = QueueLLM(json.dumps(reply))
    checker = QueueLLM(
        json.dumps({"supported": False, "reason": "the evidence says nothing about jobs"})
    )
    res = write_story(writer, prompts, PICK, "en", checker=checker)
    assert res.written.body == "Saudi Aramco raised fuel prices by 5% on Monday."
    assert res.why is not None and res.why.found and res.why.supported is False
    assert "does not support it (the evidence says nothing about jobs)" in res.why.line()
    assert "This will create jobs" in checker.prompts[0]

    reply["why"] = "Note the date: the new prices start on 1 December."
    writer = QueueLLM(json.dumps(reply))
    checker = QueueLLM(json.dumps({"supported": True, "reason": "the evidence gives the date"}))
    res = write_story(writer, prompts, PICK, "en", checker=checker)
    assert res.written.body.endswith("start on 1 December.") and res.why and res.why.kept


def intro_reply(ar: str, en: str, cars: Sector) -> str:
    t = cars.meme_templates[0]
    cap = {"top_text": "a", "bottom_text": "b"}
    memes = [{"template": t, "idea": "i", "en": cap, "ar": cap, "funny": 5}] * 3
    return json.dumps({"intro_ar": ar, "intro_en": en, "memes": memes})


def test_a_long_intro_gets_one_rewrite_and_keeps_the_memes(cars: Sector) -> None:
    from newsinsimple.write import fit_intros, parse_intro_meme

    long_en = " ".join(["word"] * 30)
    first = parse_intro_meme(
        json.loads(intro_reply("مقدمة قصيرة", long_en, cars)), cars.meme_templates
    )
    llm = QueueLLM(intro_reply("مقدمة أخرى", "A short intro this week.", cars))
    im = fit_intros(llm, "{{stories}}", [], cars, first)
    assert im.intro_en == "A short intro this week." and im.intro_ar == "مقدمة قصيرة"
    assert im.meme_en == first.meme_en
    assert "intro_en had 30 words" in llm.prompts[0]
    assert fit_intros(QueueLLM(), "{{stories}}", [], cars, im) is im  # fits: no model call


def test_an_intro_over_25_words_fails_the_length_check() -> None:
    from newsinsimple.checks import CheckReport, check_intro_length

    rep = CheckReport()
    check_intro_length({"ar": {"intro": "كلمة " * 26}, "en": {"intro": "word " * 25}}, rep)
    assert [(f.check, f.lang, f.message) for f in rep.failures] == [
        ("length", "ar", "intro has 26 words (max 25)")
    ]


def test_ollama_retries_a_model_that_failed_to_load(monkeypatch: pytest.MonkeyPatch) -> None:
    import httpx

    from newsinsimple.config import Settings
    from newsinsimple.ollama import Ollama

    codes = [500, 500, 200]
    slept: list[float] = []

    def post(url: str, **kw: Any) -> httpx.Response:
        req = httpx.Request("POST", url)
        code = codes.pop(0)
        return httpx.Response(code, json={"message": {"content": "{}"}}, request=req)

    monkeypatch.setattr(httpx, "post", post)
    llm = Ollama(Settings(), sleep=slept.append)
    assert llm.generate_json("p", {}) == "{}" and slept == [30.0, 90.0]

    contents = iter(["", "{}"])
    codes[:] = [200, 200]

    def post_empty(url: str, **kw: Any) -> httpx.Response:
        req = httpx.Request("POST", url)
        body = {"message": {"content": next(contents)}}
        return httpx.Response(codes.pop(0), json=body, request=req)

    monkeypatch.setattr(httpx, "post", post_empty)
    slept.clear()
    assert Ollama(Settings(), sleep=slept.append).generate_json("p", {}) == "{}"
    assert slept == [30.0]  # an empty reply is tried again too

    monkeypatch.setattr(httpx, "post", post)
    codes[:] = [500, 500, 500]
    with pytest.raises(httpx.HTTPStatusError):
        Ollama(Settings(), sleep=slept.append).generate_json("p", {})
