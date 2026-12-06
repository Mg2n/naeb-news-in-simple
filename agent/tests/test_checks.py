"""Checks: numbers (with Arabic-Indic digits), word counts, English in Arabic, and run_checks.
No network and no model: links and model checks are faked."""

from datetime import UTC, datetime, timedelta

import pytest

from newsinsimple.checks import (
    Claim,
    LinkStatus,
    StoryDraft,
    Written,
    count_words,
    english_sentences,
    local_problems,
    missing_numbers,
    normalize_number,
    number_forms,
    run_checks,
    to_western_digits,
)

NOW = datetime(2026, 12, 6, 12, 0, tzinfo=UTC)

# ---------- numbers ----------


def test_arabic_indic_digits_become_western() -> None:
    assert to_western_digits("١٢٣ و٤٥٦٫٧ و۸۹") == "123 و456.7 و89"


@pytest.mark.parametrize(
    ("token", "forms"),
    [
        ("1,200", ["1200"]),
        ("1,200,000", ["1200000"]),
        ("2.50", ["2.5"]),
        ("1,5", ["1.5"]),
        ("٣", ["3"]),
        ("١٢٣", ["123"]),
        ("٢٬٥٠٠", ["2500"]),
        ("٢٫٥", ["2.5"]),
        ("007", ["7"]),
        ("1.12.2026", ["1", "12", "2026"]),
    ],
)
def test_normalize_number(token: str, forms: list[str]) -> None:
    assert normalize_number(token) == forms


def test_arabic_digits_in_body_match_western_in_article() -> None:
    article = "Toyota recalled 123 cars and raised prices by 4.5% in 2026."
    assert missing_numbers("استدعت الشركة ١٢٣ سيارة ورفعت الأسعار ٤٫٥٪ في ٢٠٢٦", article) == []


def test_western_digits_in_body_match_arabic_in_article() -> None:
    article = "استدعت الشركة ١٢٣ سيارة في عام ٢٠٢٦ بسعر ٩٩٬٩٠٠ ريال"
    assert missing_numbers("The company recalled 123 cars priced at 99,900 riyals.", article) == []


def test_number_not_in_article_is_reported_as_written() -> None:
    article = "Prices rose by 5% this month."
    assert missing_numbers("ارتفعت الأسعار ٧٪ هذا الشهر بعد ٥٪ سابقًا", article) == ["٧"]


def test_number_inside_a_bigger_number_does_not_count() -> None:
    assert missing_numbers("They sold 30 cars", "They sold 30,000 cars") == ["30"]
    assert missing_numbers("about 200 riyals", "a price of 1200 riyals") == ["200"]


def test_scale_words_on_either_side() -> None:
    assert missing_numbers("باعت 30 ألف سيارة", "sold 30,000 cars") == []
    assert missing_numbers("sold 30,000 cars", "باعت 30 ألف سيارة") == []
    assert missing_numbers("a 1.5 billion riyal plant", "a SAR 1,500,000,000 plant") == []
    assert missing_numbers("استثمار ١٫٥ مليار ريال", "an investment of 1.5 billion riyals") == []


def test_number_forms_multiply_scales() -> None:
    assert {"2", "2000000"} <= number_forms("2 million units")
    assert {"3", "3000"} <= number_forms("٣ آلاف")


def test_model_names_and_years_with_numbers() -> None:
    article = "The 2026 Hyundai Ioniq 5 and the BMW X5 arrive in the UAE."
    assert missing_numbers("وصلت هيونداي أيونيك 5 (Ioniq 5) موديل 2026", article) == []
    assert missing_numbers("The X7 arrives", article) == ["7"]


def test_no_numbers_means_nothing_missing() -> None:
    assert missing_numbers("لا أرقام هنا", "") == []


# ---------- words ----------


def test_count_words_english() -> None:
    assert count_words("Toyota is recalling 1,200 Land Cruiser cars.") == 7


def test_count_words_arabic_prefixes_stay_one_word() -> None:
    assert count_words("والسيارة وبالسعر للمشترين") == 3


def test_count_words_ignores_lone_punctuation() -> None:
    assert count_words("أعلنت الشركة ، اليوم - رسميًا : الخبر .") == 5


def test_count_words_arabic_digits_and_latin_names() -> None:
    assert count_words("وصلت تويوتا (Toyota Camry) بسعر ١٢٣ ألف ريال") == 8


def test_count_words_diacritics_and_tatweel() -> None:
    assert count_words("السَّيَّارَةُ الجـــديدة") == 2


def test_count_words_sixty_word_limit() -> None:
    assert count_words(" ".join(["كلمة"] * 60)) == 60
    assert count_words(" ".join(["كلمة"] * 61)) == 61


# ---------- English in Arabic ----------


def test_brand_and_model_names_are_allowed() -> None:
    text = "أطلقت تويوتا (Toyota Land Cruiser Prado) الجديدة، وكذلك بي إم دبليو (BMW X5)."
    assert english_sentences(text) == []


def test_english_sentence_is_found() -> None:
    text = "أعلنت الشركة الخبر. The new model comes with a hybrid engine. وهذا مهم."
    found = english_sentences(text)
    assert len(found) == 1 and found[0].startswith("The new model")


def test_long_latin_run_without_function_words_is_found() -> None:
    assert english_sentences("قالت الشركة: Big Savings Now Available Across All Showrooms") != []


def test_model_number_inside_a_name_does_not_break_the_run() -> None:
    assert english_sentences("وصلت (Tesla Model 3 Long Range) إلى السوق") == []


# ---------- run_checks ----------


TITLES = {
    1: "Fuel prices rise in Riyadh",
    2: "New charging stations open along the Dammam highway",
    3: "Kuwait tightens rules for learner drivers",
}


def story(pos: int, **kw: object) -> StoryDraft:
    base: dict[str, object] = {
        "position": pos,
        "article_id": pos,
        "title": TITLES[pos],
        "article_text": "Prices rose by 5% in Riyadh on Monday.",
        "text_source": "full",
        "published_at": (NOW - timedelta(days=2)).isoformat(),
        "source_url": f"https://example.com/{pos}",
        "ar": Written("ارتفاع الأسعار في الرياض", "ارتفعت الأسعار ٥٪ في الرياض. " * 4, "مصدر"),
        "en": Written("Prices rise in Riyadh", "Prices rose by 5% in Riyadh. " * 4, "Source"),
    }
    base.update(kw)
    return StoryDraft(**base)  # type: ignore[arg-type]


def ok_link(url: str) -> LinkStatus:
    return LinkStatus(200, url)


def no_claims(stories: list[StoryDraft]) -> dict[tuple[int, str], list[Claim] | None]:
    return {(s.position, lang): [] for s in stories for lang in ("ar", "en")}


def checks_of(stories: list[StoryDraft], **kw: object):  # type: ignore[no-untyped-def]
    args: dict[str, object] = {
        "status_of": ok_link,
        "same": lambda a, b: False,
        "factchecks": no_claims(stories),
    }
    args.update(kw)
    return run_checks(stories, NOW, **args)  # type: ignore[arg-type]


def test_clean_issue_passes() -> None:
    rep = checks_of([story(1), story(2), story(3)])
    assert rep.ok, [f.line() for f in rep.findings]
    assert rep.warnings == []


def test_each_rule_is_a_failure() -> None:
    long_body = "word " * 61
    stories = [
        story(1, published_at=(NOW - timedelta(days=9)).isoformat()),
        story(2, en=Written("Prices rise", long_body, "S")),
        story(
            3, ar=Written("عنوان", "ارتفعت الأسعار ٩٪. The prices are going up again today.", "م")
        ),
    ]
    rep = checks_of(
        stories,
        status_of=lambda url: LinkStatus(404 if url.endswith("/2") else 200, url),
        factchecks={
            **no_claims(stories),
            (1, "en"): [Claim("rose by 5%", "new_fact", False, "not found")],
        },
    )
    failed = {(f.check, f.story) for f in rep.failures}
    assert ("date", 1) in failed
    assert ("link", 2) in failed
    assert ("length", 2) in failed
    assert ("numbers", 3) in failed
    assert ("language", 3) in failed
    assert ("factcheck", 1) in failed
    assert not rep.ok


def test_same_event_fails_and_warnings_stay_separate() -> None:
    stories = [story(1), story(2, text_source="summary"), story(3)]
    rep = checks_of(stories, same=lambda a, b: {a.position, b.position} == {1, 3})
    assert [f.message for f in rep.failures] == [
        "stories 1 and 3 cover the same event (model check)"
    ]
    assert [(f.check, f.story) for f in rep.warnings] == [("complete", 2)]


def test_too_few_stories_and_missing_model_checks() -> None:
    rep = run_checks([story(1)], NOW, status_of=ok_link)
    assert any("1 stories, need 3" in f.message for f in rep.failures)
    assert {f.check for f in rep.warnings} == {"same-event", "factcheck"}


def test_local_problems_feed_the_rewrite() -> None:
    w = Written("عنوان طويل جدا جدا جدا جدا جدا جدا جدا", "ارتفعت ٧٪. The price is going up.", "")
    problems = local_problems(w, "ar", "Prices rose 5%")
    assert len(problems) == 3  # headline length, number 7, English sentence
    assert local_problems(Written("ok", "Prices rose 5%.", ""), "en", "Prices rose 5%") == []


def test_number_words_in_article_allow_digits_in_body() -> None:
    assert missing_numbers("up to 3 years in jail", "up to three years in jail") == []
    assert missing_numbers("السجن 3 سنوات", "السجن لمدة ثلاث سنوات") == []
    assert missing_numbers("4 years", "three years") == ["4"]
    assert missing_numbers("10 cars", "it is often said") == ["10"]  # "often" is not "ten"


def test_explanations_pass_and_only_unsupported_facts_fail() -> None:
    stories = [story(1), story(2), story(3)]
    claims = [
        Claim("Prices rose by 5%", "new_fact", True, "Prices rose by 5% in Riyadh"),
        Claim("This hurts budgets", "editor_explanation", True, "-"),
        Claim("Visit Recalls.sa", "new_fact", False, "not found", "no website in the article"),
        Claim("Prices rose", "new_fact", True, "Costs went up", evidence_in_article=False),
    ]
    rep = checks_of(stories, factchecks={**no_claims(stories), (2, "ar"): claims})
    assert [f.message for f in rep.failures] == [
        "unsupported new fact: 'Visit Recalls.sa'; article: 'not found' (no website in the article)"
    ]
    assert [f.check for f in rep.warnings] == ["factcheck"]  # the quote not in the article


def test_language_check_covers_every_field() -> None:
    stories = [
        story(1, ar=Written("عنوان", "ارتفعت الأسعار ٥٪ في الرياض. " * 4, "Gulf News")),
        story(2, en=Written("Prices rise", "Prices rose by 5% in Riyadh. " * 4, "السيارات")),
        story(3),
    ]
    extras = {
        "ar": {"intro": "This week is all about the new prices for you", "meme top text": "يا"},
        "en": {"intro": "Hi", "meme bottom text": "يا سلام"},
    }
    rep = checks_of(stories, extras=extras)
    found = {(f.story, f.lang, f.message.split(":")[0]) for f in rep.failures}
    assert found == {
        (2, "en", "Arabic text in the English source name"),
        (None, "ar", "English in the Arabic intro"),
        (None, "en", "Arabic text in the English meme bottom text"),
    }  # a Latin outlet name alone ("Gulf News") is a name, not a sentence


def test_missing_outlet_name_fails_and_names_the_domain() -> None:
    s2 = story(2, source_domain="newsite.com", ar=Written("عنوان", "ارتفعت ٥٪. " * 10, ""))
    rep = checks_of([story(1), s2, story(3)])
    assert [(f.check, f.story) for f in rep.failures] == [("source", 2)]
    assert "newsite.com" in rep.failures[0].message and "outlets.yaml" in rep.failures[0].message


def test_ordinal_words_count_as_numbers() -> None:
    assert (
        missing_numbers("The new prices start on December 1st.", "اعتباراً من الأول من ديسمبر") == []
    )
    assert missing_numbers("from the 2nd", "from the second day") == []


def test_explanation_naming_a_place_the_article_does_not_name_is_flagged() -> None:
    from newsinsimple.checks import parse_factcheck, places_in

    assert places_in("يهم السائقين في الخليج وفي قطر") == {"the Gulf", "Qatar"}
    assert places_in("drivers in Doha and Riyadh") == {"Qatar", "Saudi Arabia"}
    article = "Motorists in Qatar could face up to three years in prison."
    summary = "Qatar raises fines. يهم السائقين في الخليج. This matters to drivers in Qatar."
    data = {
        "claims": [
            {
                "claim": "يهم السائقين في الخليج",
                "kind": "editor_explanation",
                "evidence": "-",
                "supported": True,
                "why": "",
            },
            {
                "claim": "This matters to drivers in Qatar",
                "kind": "editor_explanation",
                "evidence": "-",
                "supported": True,
                "why": "",
            },
            {
                "claim": "This can lower monthly costs",
                "kind": "editor_explanation",
                "evidence": "-",
                "supported": True,
                "why": "",
            },
        ]
    }
    claims = parse_factcheck(data, article, summary)
    assert [(c.claim, c.flagged) for c in claims] == [
        ("يهم السائقين في الخليج", True),
        ("This matters to drivers in Qatar", False),
    ]  # the third claim is not in the summary: the model made it up, so it is dropped
    assert "the Gulf" in claims[0].why
