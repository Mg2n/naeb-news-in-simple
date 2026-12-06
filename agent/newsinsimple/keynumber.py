"""The key number of a story, shown very large on its card (22%, 3,700, 50,000 ر.ق / QAR 50,000).

It is always taken from the story body, never made up, and checked against the body again
before the card is drawn. Both languages show the same value: a number counts only if the
Arabic and English bodies both have it. A story with no clear number gets None, and its
card shows the topic label and icon instead.

Scoring: in the headline +4, a percentage +3, money +3, 1,000 or more +2, 100 or more +1.
Years (1900-2099), days of a month and plain numbers under 100 with no unit are skipped.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from decimal import Decimal

from newsinsimple.checks import (
    _SCALE_AFTER,
    _SCALES,
    _canon,
    _scaled,
    normalize_number,
    number_forms,
    to_western_digits,
)

LANGS = ("ar", "en")
_NUM = re.compile(r"(?<![A-Za-z\d.,])\d+(?:,\d{3})*(?:\.\d+)?(?![\d])")

# Currency codes and how each language writes them on a card.
CURRENCY_AR = {
    "SAR": "ر.س",
    "QAR": "ر.ق",
    "AED": "د.إ",
    "KWD": "د.ك",
    "BHD": "د.ب",
    "OMR": "ر.ع",
    "USD": "دولار",
}
_AR_QUALIFIER = {
    "قطر": "QAR",
    "سعود": "SAR",
    "عمان": "OMR",
    "ماراتي": "AED",
    "كويت": "KWD",
    "بحرين": "BHD",
    "أمريك": "USD",
    "امريك": "USD",
}
_AR_BASE = {"ريال": "SAR", "درهم": "AED", "دراهم": "AED", "دولار": "USD"}  # bare riyal = Saudi
_AR_MONEY = re.compile(r"\s*[وبل]?(ريال\S*|درهم\S*|دراهم|دينار\S*|دنانير|دولار\S*)(?:\s+(\S+))?")
_EN_QUALIFIER = {
    "qatari": "QAR",
    "saudi": "SAR",
    "omani": "OMR",
    "uae": "AED",
    "emirati": "AED",
    "kuwaiti": "KWD",
    "bahraini": "BHD",
    "us": "USD",
}
_EN_BASE = {"riyal": "SAR", "dirham": "AED", "dollar": "USD"}
_EN_MONEY_AFTER = re.compile(
    r"\s*(?:(qatari|saudi|omani|uae|emirati|kuwaiti|bahraini|us)\s+)?(riyal|dirham|dinar|dollar)s?\b",
    re.IGNORECASE,
)
_EN_MONEY_BEFORE = re.compile(r"(SAR|SR|QAR|QR|AED|Dhs?|KWD|BHD|OMR|USD|US\$|\$)\s?$")
_EN_CODES = {"SR": "SAR", "QR": "QAR", "DH": "AED", "DHS": "AED", "US$": "USD", "$": "USD"}
_PERCENT_AFTER = re.compile(r"\s*(%|٪|في\s*الم[ئا]ئ?ة|بالم[ئا]ئ?ة|percent\b|per\s+cent\b)", re.I)
_PERCENT_BEFORE = re.compile(r"[%٪]$")
_MONTHS = re.compile(
    r"(january|february|march|april|may|june|july|august|september|october|november|december|"
    r"jan|feb|mar|apr|jun|jul|aug|sep|sept|oct|nov|dec|يناير|فبراير|مارس|أبريل|ابريل|مايو|"
    r"يونيو|يوليو|أغسطس|اغسطس|سبتمبر|أكتوبر|اكتوبر|نوفمبر|ديسمبر)",
    re.IGNORECASE,
)
_SCALE_WORDS = {
    "ar": {6: "مليون", 9: "مليار", 12: "تريليون"},
    "en": {6: "million", 9: "billion", 12: "trillion"},
}


@dataclass(frozen=True)
class KeyNumber:
    value: str  # canonical value, e.g. "50000" or "22"
    number: str  # the big part: "50,000", "22%", "1.5"
    prefix: str = ""  # drawn smaller before the number (English currency code: "QAR")
    suffix: str = ""  # drawn smaller after it ("ر.ق", "million", "مليون ر.س")
    score: int = 0
    at: int = 0  # position in the body

    @property
    def text(self) -> str:
        return " ".join(p for p in (self.prefix, self.number, self.suffix) if p)


def _money_ar(after: str) -> str | None:
    m = _AR_MONEY.match(after)
    if not m:
        return None
    word, qual = m.group(1), m.group(2) or ""
    for key, code in _AR_QUALIFIER.items():
        if key in qual:
            return code
    for key, code in _AR_BASE.items():
        if word.startswith(key):
            return code
    return ""  # money, but which dinar is unknown: no symbol


def _money_en(before: str, after: str) -> str | None:
    m = _EN_MONEY_BEFORE.search(before)
    if m:
        code = m.group(1)
        return _EN_CODES.get(code.upper(), _EN_CODES.get(code, code.upper()))
    m = _EN_MONEY_AFTER.match(after)
    if not m:
        return None
    if m.group(1):
        return _EN_QUALIFIER[m.group(1).lower()]
    return _EN_BASE.get(m.group(2).lower(), "")


def _is_date(before: str, after: str) -> bool:
    return bool(_MONTHS.search(before[-12:]) or _MONTHS.match(after.strip()[:10]))


def _display(value: Decimal) -> str:
    if value == value.to_integral_value():
        return f"{int(value):,}"
    return f"{value.normalize():,f}"


def candidates(body: str, lang: str, headline: str = "") -> list[KeyNumber]:
    """Every number in the body that could stand alone on a card, with its score."""
    text = to_western_digits(body)
    in_headline = number_forms(headline) if headline else set()
    out: list[KeyNumber] = []
    for m in _NUM.finditer(text):
        before, after = text[: m.start()], text[m.end() :]
        forms = normalize_number(m.group(0))
        if len(forms) != 1:
            continue
        value = Decimal(forms[0])
        scale = _SCALE_AFTER.match(after)
        exp = _SCALES[scale.group(1).lower()] if scale else 0
        rest = after[scale.end() :] if scale else after
        percent = bool(_PERCENT_AFTER.match(after) or _PERCENT_BEFORE.search(before.rstrip()))
        money = _money_ar(rest) if lang == "ar" else _money_en(before, rest)
        unit = percent or money is not None or exp
        if not unit and (_is_date(before, after) or value < 100):
            continue
        if not unit and value == value.to_integral_value() and 1900 <= value <= 2099:
            continue  # a year
        full = Decimal(_scaled(forms[0], exp)) if exp else value
        canon = _canon(full)
        score = 3 * percent + 3 * (money is not None) + 2 * (full >= 1000) + (full >= 100)
        score += 4 * (canon in in_headline or forms[0] in in_headline)
        number, prefix, suffix = _display(full), "", ""
        if exp >= 6:  # 1.5 million: keep the word, a long row of zeros is hard to read
            number, suffix = _display(value), _SCALE_WORDS[lang][exp]
        if percent:
            number += "%"
        if money:
            if lang == "ar":
                suffix = f"{suffix} {CURRENCY_AR.get(money, '')}".strip()
            else:
                prefix = money
        out.append(KeyNumber(canon, number, prefix, suffix, score, m.start()))
    return out


def pick(stories: dict[str, tuple[str, str]]) -> dict[str, KeyNumber | None]:
    """The key number for each language, from {lang: (headline, body)}: the same value in
    both, the one with the best combined score (then the earliest). None when no value is
    in both bodies."""
    best: dict[str, dict[str, KeyNumber]] = {}
    for lang, (headline, body) in stories.items():
        by_value: dict[str, KeyNumber] = {}
        for c in candidates(body, lang, headline):
            if c.value not in by_value or c.score > by_value[c.value].score:
                by_value[c.value] = c
        best[lang] = by_value
    common = set.intersection(*(set(v) for v in best.values())) if best else set()
    if not common:
        return {lang: None for lang in stories}
    first = next(iter(best))

    def rank(v: str) -> tuple[int, int]:
        return sum(best[lang][v].score for lang in best), -best[first][v].at

    value = max(common, key=rank)
    return {lang: best[lang][value] for lang in stories}


def in_body(kn: KeyNumber, body: str) -> bool:
    """The check: the card's number is a number of the story body."""
    return kn.value in number_forms(body)
