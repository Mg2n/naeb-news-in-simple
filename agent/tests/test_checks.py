"""Checks: numbers (with Arabic-Indic digits), word counts, English in Arabic, and run_checks.
No network and no model: links and model checks are faked."""

from datetime import UTC, datetime, timedelta

import pytest

from newsinsimple.checks import (
    INTRO_FACTS,
    CheckReport,
    Claim,
    IntroCheck,
    LinkStatus,
    StoryDraft,
    Written,
    badly_formatted_numbers,
    check_number_format,
    count_words,
    english_sentences,
    format_numbers,
    intro_check,
    local_problems,
    missing_numbers,
    normalize_number,
    number_forms,
    ordinal_numbers,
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
        "ar": Written("ارتفاع الأسعار في الرياض", "ارتفعت الأسعار 5% في الرياض. " * 4, "مصدر"),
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
        "crosslangs": {s.position: [] for s in stories},
        "intro": IntroCheck({"ar": [], "en": []}, []),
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
    assert {f.check for f in rep.warnings} == {
        "same-event",
        "factcheck",
        "cross-language",
        "intro facts",
    }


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
        story(1, ar=Written("عنوان", "ارتفعت الأسعار 5% في الرياض. " * 4, "Gulf News")),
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
    s2 = story(2, source_domain="newsite.com", ar=Written("عنوان", "ارتفعت 5%. " * 10, ""))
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


# ---------- currencies ----------


@pytest.mark.parametrize(
    ("text", "lang", "country", "bare"),
    [
        ("غرامات تصل إلى 50 ألف ريال و3 سنوات", "ar", "QA", ["ريال"]),
        ("غرامات تصل إلى 50 ألف ريال قطري", "ar", "QA", []),
        ("غرامة ٥٠ ألف ريالًا قطريًا", "ar", "QA", []),
        ("سعر 50 ألف ريال", "ar", "SA", []),
        ("3.09 درهم للتر", "ar", "AE", ["درهم"]),
        ("3.09 درهم إماراتي للتر", "ar", "AE", []),
        ("75 دينارًا", "ar", "KW", ["دينارًا"]),
        ("fines of up to 50,000 riyals", "en", "QA", ["riyals"]),
        ("fines of up to 50,000 Qatari riyals", "en", "QA", []),
        ("a SAR 50,000 fine, or 50,000 riyals", "en", "SA", []),
        ("3.09 dirhams a litre", "en", "AE", ["dirhams"]),
        ("3.09 UAE dirhams a litre", "en", "AE", []),
        ("a fine in riyals", "en", "QA", []),  # no amount
        ("costs 40,000 riyals", "en", "", ["riyals"]),  # unknown country is not Saudi
    ],
)
def test_bare_currencies(text: str, lang: str, country: str, bare: list[str]) -> None:
    from newsinsimple.checks import bare_currencies

    assert bare_currencies(text, lang, country) == bare


def test_currency_check_fails_outside_saudi() -> None:
    s2 = story(
        2,
        country="QA",
        article_text="Fines rose to 50,000 Qatari riyals in Doha, up 5%.",
        en=Written("Qatar fines rise", "Fines rose to 50,000 riyals in Doha. " * 3, "S"),
    )
    rep = checks_of([story(1, country="SA"), s2, story(3, country="SA")])
    assert [(f.check, f.story, f.lang) for f in rep.failures] == [("currency", 2, "en")]


# ---------- Arabic and English agree ----------


def test_crosslang_mismatch_fails_with_both_sentences_and_the_article() -> None:
    from newsinsimple.checks import Mismatch, parse_crosslang

    ar, en = (
        "غرامة 50 ألف ريال قطري و3 سنوات سجن",
        "a fine of 50,000 Qatari riyals or three years in jail",
    )
    found = parse_crosslang(
        {
            "mismatches": [
                {
                    "aspect": "and_or",
                    "ar": ar,
                    "en": en,
                    "correct": "en",
                    "why": "article says or",
                    "article": "up to three years in prison, "
                    "fines of up to 50,000 Qatari riyals, or both",
                },
                {
                    "aspect": "numbers",
                    "ar": "جملة غير موجودة إطلاقا هنا",
                    "en": en,
                    "correct": "en",
                    "article": "x",
                    "why": "",
                },
            ]
        },
        ar,
        en,
    )
    assert len(found) == 1 and found[0].wrong_langs == ("ar",)  # the made-up one is dropped
    stories = [story(1), story(2), story(3)]
    rep = checks_of(stories, crosslangs={1: [], 2: found, 3: []})
    assert len(rep.failures) == 1
    msg = rep.failures[0].message
    assert ar in msg and en in msg and "or both" in msg and rep.failures[0].story == 2
    assert Mismatch("who", "a", "b", "c", "neither").wrong_langs == ("ar", "en")


def test_meme_repeating_a_headline_is_a_warning() -> None:
    stories = [story(1), story(2), story(3)]
    rep = checks_of(stories, extras={"en": {"meme top text": "Fuel prices rise in Riyadh"}})
    assert {(f.check, f.lang) for f in rep.warnings} == {("meme", "en")}


def test_crosslang_drops_omissions_but_keeps_real_conflicts() -> None:
    from newsinsimple.checks import is_omission

    article = "Petrol fell 22% and diesel 11%. Special 95 costs 3.16 dirhams. Starts on 1 December."
    ar_price, en_pct = "الجازولين 95 بسعر 3.16 درهم إماراتي", "Petrol fell 22% and diesel 11%."
    assert is_omission("numbers", ar_price, en_pct, article)  # different facts, both true
    assert is_omission("when", "يهمك لأن التعبئة أرخص", "Cheaper fuel for drivers", article)
    assert not is_omission("numbers", "انخفض 22%", "fell 12%", article)  # a real conflict
    assert not is_omission("numbers", "3 سنوات", "three years or 5 years", article)
    assert not is_omission("and_or", "غرامة وسجن", "a fine or jail", article)
    assert is_omission("numbers", "انخفض 22%", "fell by 22%", article)  # they agree
    assert is_omission("when", "يهمك إذا كنت في قطر", "The law starts on 19 December", article)


def test_crosslang_drops_neither_except_and_or() -> None:
    from newsinsimple.checks import parse_crosslang

    def m(aspect: str, correct: str) -> dict:
        return {
            "aspect": aspect,
            "ar": "سانتافي وأيونيك",
            "en": "Santa Fe models",
            "article": "x",
            "correct": correct,
            "why": "",
        }

    data = {"mismatches": [m("who", "neither"), m("and_or", "neither"), m("who", "en")]}
    found = parse_crosslang(data, "سانتافي وأيونيك", "Santa Fe models")
    assert [(f.aspect, f.correct) for f in found] == [("and_or", "neither"), ("who", "en")]


# ---------- web addresses ----------


def test_domains_in_arabic_are_not_english() -> None:
    from newsinsimple.checks import domains_in, is_domain, latin_share

    text = "تحقق من رقم الهيكل عبر موقع Recalls.sa أو https://www.mc.gov.sa/ar قبل زيارة الوكيل"
    assert english_sentences(text) == []
    assert latin_share(text) == 0.0
    assert domains_in(text) == {"recalls.sa", "mc.gov.sa"}
    assert is_domain("(Recalls.sa).") and not is_domain("Model.S") and not is_domain("e.g.")
    assert domains_in("Model 3.16 dirhams, e.g. Tesla") == set()
    w = Written("استدعاء", "تحقق عبر موقع Recalls.sa من سيارتك", "")
    assert local_problems(w, "ar", "Recalls.sa") == []


# ---------- number format ----------


def test_format_numbers_adds_commas_and_western_digits() -> None:
    assert (
        format_numbers("تستدعي 3700 سيارة لعامي 2024 و2025")
        == "تستدعي 3,700 سيارة لعامي 2024 و2025"
    )
    assert format_numbers("٣٧٠٠ و ٣٫١٦") == "3,700 و 3.16"
    assert format_numbers("12500.75 and 1,200 and 3.16") == "12,500.75 and 1,200 and 3.16"


def test_badly_formatted_numbers() -> None:
    assert badly_formatted_numbers("3,700 cars, 22%, 3.16, in 2025") == []
    assert badly_formatted_numbers("3700 cars, ٥٠ ألف, 37,00 and 1,5") == [
        "٥٠",
        "3700",
        "37,00",
        "1,5",
    ]


def test_number_format_check_fails_unformatted_headline() -> None:
    rep = CheckReport()
    s = story(1, ar=Written("تستدعي 3700 سيارة", "نص فيه 3,700 سيارة. " * 4, "مصدر"))
    check_number_format([s], rep)
    assert [(f.check, f.story, f.lang) for f in rep.failures] == [("number-format", 1, "ar")]
    assert "3700" in rep.failures[0].message


def test_lowercase_english_words_in_the_arabic_fail() -> None:
    from newsinsimple.checks import english_words

    assert english_words("وفتحت تسلا showroom في الرياض") == ["showroom"]
    assert english_words("تسلا (Tesla) طراز Model Y عبر موقع recalls.sa بمدى 500 km") == []
    assert english_words("سيارة (EV) و(iX) و(GR86)") == []


def test_arabic_letters_written_as_digits_fail_in_english() -> None:
    from newsinsimple.checks import chat_digits

    assert chat_digits("Lith Al Lam3a and Bad3ala partner") == ["Lam3a", "Bad3ala"]
    assert chat_digits("BMW X5, Toyota GR86, Audi Q8 and the 3 series") == []


# ---------- ordinals and "from a standstill" ----------


@pytest.mark.parametrize(
    ("text", "number"),
    [
        ("ضمن النسخة الرابعة عشرة من جائزة السيارات", 14),
        ("في دورتها الحادية والعشرين", 21),
        ("للمرة الثالثة", 3),
        ("بالنسخة العاشرة", 10),
        ("the fourteenth edition", 14),
        ("تندفع من السكون إلى 100 كم/س", 0),
        ("من وضع الثبات إلى 100", 0),
        ("from a standstill to 100 km/h", 0),
    ],
)
def test_ordinal_words_and_standstill_are_numbers(text: str, number: int) -> None:
    assert number in ordinal_numbers(text)
    assert str(number) in number_forms(text)


def test_a_body_may_write_ordinals_and_standstill_as_digits() -> None:
    article = (
        "فازت بجائزة ضمن النسخة الرابعة عشرة من جائزة السيارات الوطنية 2026. "
        "وتندفع السيارة من السكون إلى 100 كم/س خلال 3.5 ثوانٍ."
    )
    body = "It won at the 14th National Car Awards 2026 and goes from 0 to 100 km/h in 3.5 seconds."
    assert missing_numbers(body, article) == []
    # Without the words, 14 and 0 are still not in the article.
    assert missing_numbers(body, "It goes to 100 km/h in 3.5 seconds, 2026.") == ["14", "0"]


# ---------- the intro, checked against the stories ----------


class PromptsLLM:
    def __init__(self, *replies: str) -> None:
        self.replies, self.prompts = list(replies), []

    def generate_json(self, prompt: str, schema: dict) -> str:  # type: ignore[type-arg]
        self.prompts.append(prompt)
        return self.replies.pop(0)


def test_the_intro_is_checked_against_the_stories_not_the_articles() -> None:
    stories = [story(1, article_text="SECRET article detail."), story(2), story(3)]
    flagged = (
        '{"claims": [{"claim": "Owners must leave", "kind": "new_fact", '
        '"evidence": "not found", "supported": false, "why": "no story says it"}]}'
    )
    clash = (
        '{"mismatches": [{"aspect": "who", "ar": "إخراج السيارات", "en": "Owners must leave", '
        '"article": "take the cars out", "correct": "ar", "why": "the cars leave"}]}'
    )
    llm = PromptsLLM('{"claims": []}', flagged, clash)
    result = intro_check(
        llm,
        "fact {{headline}} {{body}} {{title}} {{text}}",
        "cmp {{ar_headline}} {{ar_body}} {{en_headline}} {{en_body}} {{title}} {{text}}",
        stories,
        {"ar": "انتهت المهلة، وعلى الملاك إخراج السيارات", "en": "Owners must leave"},
    )
    assert len(llm.prompts) == 3
    for p in llm.prompts:
        assert "Prices rose by 5% in Riyadh" in p and "ارتفعت الأسعار" in p  # the stories
        assert "SECRET" not in p  # never the article
    rep = checks_of(stories, intro=result)
    fails = [(f.story, f.lang, f.message) for f in rep.failures if f.check == INTRO_FACTS]
    assert [(story, lang) for story, lang, _ in fails] == [(None, "en"), (None, None)]
    assert fails[0][2].startswith("not in the stories: 'Owners must leave'")
    assert fails[1][2].startswith("the intros disagree, who mismatch: AR")


def test_an_intro_check_with_no_answer_is_a_warning() -> None:
    rep = checks_of([story(1), story(2), story(3)], intro=IntroCheck({"ar": [], "en": None}, None))
    assert rep.failures == []
    assert [(w.check, w.lang) for w in rep.warnings] == [(INTRO_FACTS, "en"), (INTRO_FACTS, None)]
