"""The key number on each card: from the body, the same value in both languages."""

import pytest

from newsinsimple.keynumber import candidates, in_body, pick


def both(ar: tuple[str, str], en: tuple[str, str]) -> dict:
    return {lang: (kn.text if kn else None) for lang, kn in pick({"ar": ar, "en": en}).items()}


def test_percentage_first() -> None:
    ar = ("", "انخفاض أسعار الجازولين 22% والديزل 11%. سعر الجازولين 95 مثلًا 3.16 درهم إماراتي.")
    en = ("", "Petrol dropped 22% and diesel dropped 11%.")
    assert both(ar, en) == {"ar": "22%", "en": "22%"}


def test_money_with_scale_word_and_currency() -> None:
    ar = ("", "عقوبات تصل إلى 3 سنوات سجن أو غرامة 50 ألف ريال قطري، أو كليهما.")
    en = ("", "fines of up to 50,000 Qatari riyals or three years in jail.")
    assert both(ar, en) == {"ar": "50,000 ر.ق", "en": "QAR 50,000"}


def test_headline_number_wins_and_years_are_skipped() -> None:
    ar = ("تستدعي 3,700 سيارة", "استدعاء 3,700 سيارة لعامي 2024 و2025 وعددها 120 في جدة.")
    en = ("Saudi recalls 3,700 cars", "3,700 cars from 2024 and 2025 models, 120 in Jeddah.")
    assert both(ar, en) == {"ar": "3,700", "en": "3,700"}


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
