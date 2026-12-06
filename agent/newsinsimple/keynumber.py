"""The key number of a story, shown very large on its card (22%, 3,700, 50,000 ر.ق / QAR 50,000).

It is always taken from the story body, never made up, and checked against the body again
before the card is drawn. Both languages show the same value: a number counts only if the
Arabic and English bodies both have it. A story with no clear number gets None, and its
card shows the topic label and icon instead.

A percentage or an amount of money gets the direction of the change from its sentence
(an arrow on the card: down for انخفاض / dropped, up for ارتفاع / rose); a count gets the
noun it counts from the words after it (3,700 شخص / 3,700 people).

Scoring: in the headline +4, a percentage +3, money +3, 1,000 or more +2, 100 or more +1.
Years (1900-2099), days of a month and plain numbers under 100 with no unit are skipped.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, replace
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


# Direction of a change, from the words of the same sentence ("up to" is not a rise).
_DOWN = {
    "ar": ("انخفا", "انخفض", "تنخفض", "ينخفض", "تراجع", "يتراجع", "هبوط", "هبط", "تهبط", "يهبط",
           "خفض", "تخفيض", "نقص", "تقليص"),
    "en": ("drop", "fell", "fall", "down", "cut", "lower", "decreas", "declin", "reduc", "slump",
           "plung", "slash"),
}  # fmt: skip
_UP = {
    "ar": ("ارتفا", "ارتفع", "ترتفع", "يرتفع", "زياد", "زاد", "تزيد", "يزيد", "رفع", "صعود",
           "قفز", "نمو", "نما"),
    "en": ("rise", "rose", "risen", "rising", "up", "increas", "higher", "rais", "jump", "grew",
           "grow", "surg", "climb", "hike"),
}  # fmt: skip
_AR_PREFIXES = ("وال", "بال", "لل", "ال", "و", "ب", "ل", "ف")
_SENTENCE_END = re.compile(r"[.!?؟؛;\n]\s")
_WORD = re.compile(r"[^\W\d_]+")
DIRECTION_WORDS = {"ar": {"down": "انخفاض", "up": "ارتفاع"}, "en": {"down": "down", "up": "up"}}

# Words that never name what is counted (the unit is the next noun after a count).
_EN_SKIP = frozenset(
    "a an the and or of with over under about than more less new old "
    "its their this that these those all some up nearly almost around roughly".split()
)
_EN_STOP = frozenset(
    "in on at from by for to into during since across within per after before".split()
)  # a preposition ends the search: "3,700 in the kingdom" has no unit
_AR_SKIP = frozenset("من في على إلى الى عن مع أو و حتى نحو حوالي قرابة".split())


@dataclass(frozen=True)
class KeyNumber:
    value: str  # canonical value, e.g. "50000" or "22"
    number: str  # the big part: "50,000", "22%", "1.5"
    prefix: str = ""  # drawn smaller before the number (English currency code: "QAR")
    suffix: str = ""  # drawn smaller after it ("ر.ق", "million", "مليون ر.س")
    score: int = 0
    at: int = 0  # position in the body
    direction: str = ""  # "up" or "down" for a change (drawn as an arrow), else ""
    unit: str = ""  # what a count counts, from the body ("شخص", "people"); also in suffix
    lang: str = "en"

    @property
    def text(self) -> str:
        """In words, for alt text: "down 22%", "3,700 people"."""
        word = DIRECTION_WORDS[self.lang].get(self.direction, "")
        return " ".join(p for p in (word, self.prefix, self.number, self.suffix) if p)


def _stem(word: str, lang: str) -> str:
    w = word.lower()
    if lang == "ar":
        for pre in _AR_PREFIXES:
            if w.startswith(pre) and len(w) - len(pre) >= 3:
                return w[len(pre) :]
    return w


def _direction_of(word: str, lang: str) -> str:
    w = _stem(word, lang)
    if any(w.startswith(x) for x in _DOWN[lang]):
        return "down"
    if any(w.startswith(x) for x in _UP[lang]):
        return "up"
    return ""


def direction(text: str, start: int, end: int, lang: str) -> str:
    """'up', 'down' or '' for the number at text[start:end]: the nearest direction word
    before it in the same sentence, else one just after it ("22% drop")."""
    cuts = [m.end() for m in _SENTENCE_END.finditer(text, 0, start)]
    sentence_start = cuts[-1] if cuts else 0
    stop = _SENTENCE_END.search(text, end)
    after = text[end : stop.start() if stop else len(text)][:40]
    before = [m for m in _WORD.finditer(text, sentence_start, start)]
    for m in reversed(before):
        if (
            lang == "en"
            and m.group(0).lower() == "up"
            and text[m.end() :].lstrip().startswith("to")
        ):
            continue  # "up to 22%" is a ceiling, not a rise
        found = _direction_of(m.group(0), lang)
        if found:
            return found
    for m in _WORD.finditer(after):
        found = _direction_of(m.group(0), lang)
        if found:
            return found
    return ""


def count_unit(after: str, lang: str) -> str:
    """The noun a count counts, from the words right after it: Arabic, the next word
    ("3,700 شخص"); English, the first lower-case noun-like word, skipping names and
    stopping at a preposition ("3,700 Acme Pro units from" -> "units"). '' when none."""
    stop = _SENTENCE_END.search(after)
    clause = re.split(r"[,،:()]", after[: stop.start() if stop else len(after)])[0]
    words = clause.split()[: 1 if lang == "ar" else 8]
    for raw in words:
        w = raw.strip("\"'«»“”.")
        if not w or not _WORD.fullmatch(w) or len(w) > 14:
            if lang == "ar":
                return ""
            continue
        if lang == "ar":
            return "" if w in _AR_SKIP or _direction_of(w, lang) else w
        if w.lower() in _EN_STOP:
            return ""
        if w[0].isupper() or w.lower() in _EN_SKIP or len(w) < 3:
            continue
        return "" if _direction_of(w, lang) or w.endswith(("ly", "ing", "ed")) else w
    return ""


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
        way, noun = "", ""
        if percent or money is not None:  # a change in a rate or a price: show its direction
            way = direction(text, m.start(), m.end(), lang)
        else:  # a count: show what it counts
            noun = count_unit(rest, lang)
            suffix = f"{suffix} {noun}".strip()
        out.append(KeyNumber(canon, number, prefix, suffix, score, m.start(), way, noun, lang))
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
    chosen = {lang: best[lang][value] for lang in stories}
    # One direction on both cards: drop it if the languages disagree; if only one body
    # says it, both cards show it (the cross-language check keeps the facts the same).
    ways = {kn.direction for kn in chosen.values()} - {""}
    way = ways.pop() if len(ways) == 1 else ""
    return {lang: replace(kn, direction=way) for lang, kn in chosen.items()}


def in_body(kn: KeyNumber, body: str) -> bool:
    """The check: the card's number, and its unit word, are in the story body."""
    return kn.value in number_forms(body) and (not kn.unit or kn.unit in body)
