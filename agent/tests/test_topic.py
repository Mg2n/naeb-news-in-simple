"""Keyword filter: matching rules and the cars pack's keywords on real headlines."""

import pytest

from newsinsimple.sector import Keywords, Sector
from newsinsimple.topic import DROP_REASON, KEEP_REASON, TopicFilter, compile_keywords, fold_arabic


def matches(keywords: list[str], text: str) -> bool:
    pattern = compile_keywords(keywords)
    assert pattern is not None
    return bool(pattern.search(fold_arabic(text)))


# ---------- matching rules ----------


@pytest.mark.parametrize(
    ("keyword", "text", "expected"),
    [
        ("car", "New cars arrive", True),  # English plural
        ("car", "Every career matters", False),  # whole words only
        ("EV", "Kia EV6 launches", True),  # a digit after the word still ends it
        ("battery", "battery prices", True),
        ("كيا", "وكيا تطلق", True),  # Arabic prefix و
        ("كيا", "تركيا تعلن", False),  # not inside another word
        ("كيا", "أمريكيا", False),
        ("سير", "سير تطلق منصة", True),
        ("سير", "مسيرة الطلاب", False),
        ("سيار*", "والسيارات الكهربائية", True),  # * = word starts with
        ("سيارة", "السيارات", False),  # no * = whole word
        ("ديزل", "والديزل11%", True),
        ("رخصة القيادة", "رخصه القياده الجديدة", True),  # ة/ه folded
        ("دراجات نارية", "الدراجات النارية", True),  # prefix on every word
        ("إطلاق", "اطلاق", True),  # hamza folded
        ("re:\\bF-?1\\b", "F-1 race", True),
    ],
)
def test_keyword_rules(keyword: str, text: str, expected: bool) -> None:
    assert matches([keyword], text) is expected


def test_keep_and_drop() -> None:
    f = TopicFilter.from_keywords(Keywords(ar=("سيار*",), en=("car",)), Keywords(en=("GTA",)))
    assert f.reason("New car launched") is None
    assert f.reason("Stocks rise", "") == KEEP_REASON
    assert f.reason("Stocks rise", "car sales helped") is None  # keep checks the summary too
    assert f.reason("GTA 6 car physics") == DROP_REASON  # drop beats keep
    assert f.matched_drop("GTA 6 car physics") == "GTA"


def test_drop_keywords_check_the_title_only() -> None:
    f = TopicFilter.from_keywords(Keywords(en=("car",)), Keywords(en=("Formula 1",)))
    assert f.reason("Ferrari's first electric car debuts", "during the Formula 1 weekend") is None
    assert f.reason("Formula 1: car upgrades for Abu Dhabi") == DROP_REASON


def test_empty_keep_list_keeps_everything() -> None:
    assert TopicFilter.from_keywords(Keywords(), Keywords()).reason("anything") is None


# ---------- the cars pack on real headlines ----------


@pytest.mark.parametrize(
    "title",
    [
        "وزارة التجارة السعودية تعلن استدعاء 3,700 سيارة هيونداي سانتافي وأيونيك 6",
        "تسلا تفتتح أول متجر تجزئة بالسعودية وتوسع شبكة الشحن بـ 4 مدن",
        "Absher launches service to extend stay of GCC-registered vehicles",
        "الإمارات.. انخفاض أسعار الجازولين 22% خلال ديسمبر.. والديزل11%",
        "«سير» تراهن على بناء صناعة سيارات سعودية متكاملة",
        "فورثينج S7 الجديدة: سيدان كهربائية بمدى 1250 كم",
        "UAE fuel prices plunge in December: How much will you save?",
    ],
)
def test_cars_keeps_car_stories(cars: Sector, title: str) -> None:
    assert TopicFilter.for_sector(cars).reason(title) is None


@pytest.mark.parametrize(
    ("title", "reason"),
    [
        ("Israel approves pilot deployment of Gaza stabilization force", KEEP_REASON),
        ("تركيا: تراجع شعبية حزب إردوغان", KEEP_REASON),
        ("Russell beats Antonelli to pole for F1's Qatar Grand Prix", DROP_REASON),
        ("واقعية السيارات في جي تي إيه 6 تفرض التزود بالوقود كل 18 دقيقة", DROP_REASON),
    ],
)
def test_cars_drops_off_topic(cars: Sector, title: str, reason: str) -> None:
    assert TopicFilter.for_sector(cars).reason(title) == reason
