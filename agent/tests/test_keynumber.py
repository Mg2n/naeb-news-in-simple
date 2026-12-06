"""The key number on each card: from the body, the same value in both languages."""

import pytest

from newsinsimple.keynumber import candidates, in_body, pick


def both(ar: tuple[str, str], en: tuple[str, str]) -> dict:
    return {lang: (kn.text if kn else None) for lang, kn in pick({"ar": ar, "en": en}).items()}


def test_percentage_first() -> None:
    ar = ("", "انخفاض أسعار الجازولين 22% والديزل 11%. سعر الجازولين 95 مثلًا 3.16 درهم إماراتي.")
    en = ("", "Petrol dropped 22% and diesel dropped 11%.")
    assert both(ar, en) == {"ar": "انخفاض 22%", "en": "down 22%"}


def test_money_with_scale_word_and_currency() -> None:
    ar = ("", "عقوبات تصل إلى 3 سنوات سجن أو غرامة 50 ألف ريال قطري، أو كليهما.")
    en = ("", "fines of up to 50,000 Qatari riyals or three years in jail.")
    assert both(ar, en) == {"ar": "50,000 ر.ق", "en": "QAR 50,000"}


def test_headline_number_wins_and_years_are_skipped() -> None:
    ar = ("تستدعي 3,700 سيارة", "استدعاء 3,700 سيارة لعامي 2024 و2025 وعددها 120 في جدة.")
    en = ("Saudi recalls 3,700 cars", "3,700 cars from 2024 and 2025 models, 120 in Jeddah.")
    assert both(ar, en) == {"ar": "3,700 سيارة", "en": "3,700 cars"}


def test_currency_codes_and_millions() -> None:
    assert [c.text for c in candidates("a SAR 1.5 billion plant", "en")] == ["SAR 1.5 billion"]
    assert [c.text for c in candidates("بقيمة 2 مليون ريال", "ar")] == ["2 مليون ر.س"]
    assert [c.text for c in candidates("only AED 3.16 a litre", "en")] == ["AED 3.16"]


@pytest.mark.parametrize(
    "body",
    ["on December 19, 2026 the law starts", "Ioniq 6 and 95 octane", "يبدأ في 19 ديسمبر 2026"],
)
def test_dates_years_and_small_plain_numbers_are_not_key(body: str) -> None:
    lang = "ar" if "ديسمبر" in body else "en"
    assert candidates(body, lang) == []


def test_no_shared_number_means_no_number_on_either_card() -> None:
    ar = ("", "ارتفعت المبيعات 15% هذا العام.")
    en = ("", "Sales rose sharply this year, up 40% on last year.")
    assert both(ar, en) == {"ar": None, "en": None}


def test_in_body() -> None:
    kn = pick({"ar": ("", "غرامة 50 ألف ريال قطري"), "en": ("", "QAR 50,000 fine")})["ar"]
    assert in_body(kn, "غرامة 50 ألف ريال قطري")
    assert not in_body(kn, "غرامة 40 ألف ريال قطري")


# ---------- direction and units ----------


def picked(ar: str, en: str) -> dict:
    return {
        lang: (kn.direction, kn.unit, kn.text) if kn else None
        for lang, kn in pick({"ar": ("", ar), "en": ("", en)}).items()
    }


def test_drop_gets_a_down_arrow_and_up_to_is_not_a_rise() -> None:
    got = picked(
        "أعلنت الإمارات انخفاض أسعار الجازولين 22% والديزل 11%.",
        "Prices in the UAE dropped by up to 22% and 11% in December.",
    )
    assert got == {"ar": ("down", "", "انخفاض 22%"), "en": ("down", "", "down 22%")}


def test_rise_gets_an_up_arrow() -> None:
    got = picked("ارتفعت المبيعات بنسبة 15% هذا العام.", "Sales rose 15% this year.")
    assert got["ar"][0] == got["en"][0] == "up"


def test_a_ceiling_has_no_direction() -> None:
    got = picked("غرامات تصل إلى 50 ألف ريال قطري.", "fines of up to 50,000 Qatari riyals.")
    assert got["ar"][0] == got["en"][0] == ""


def test_languages_that_disagree_show_no_arrow() -> None:
    got = picked("ارتفعت الأسعار 5%.", "Prices fell 5%.")
    assert got["ar"][0] == got["en"][0] == ""


def test_count_unit_comes_from_the_body() -> None:
    got = picked(
        "استدعاء 3,700 سيارة من طرازي هيونداي سانتافي وأيونيك 6.",
        "recalling 3,700 Hyundai Santa Fe and Hyundai Ioniq 6 cars from 2024 models.",
    )
    assert got == {"ar": ("", "سيارة", "3,700 سيارة"), "en": ("", "cars", "3,700 cars")}


def test_no_unit_when_a_count_is_followed_by_a_function_word() -> None:
    got = picked("بلغ العدد 3,700 في المملكة.", "The total reached 3,700 in the kingdom.")
    assert got["ar"][1] == got["en"][1] == ""


def test_in_body_checks_the_unit_too() -> None:
    kn = pick({"ar": ("", "استدعاء 3,700 سيارة"), "en": ("", "3,700 cars")})["en"]
    assert in_body(kn, "a recall of 3,700 cars")
    assert not in_body(kn, "a recall of 3,700 vehicles")
