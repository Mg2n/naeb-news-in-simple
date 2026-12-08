"""Checks on a drafted issue. Each problem is a failure (the issue must not go out as it is) or a
warning (a human should look). The review app shows both; Approve stays a human decision.

write.py runs them after writing (make draft); run_checks() is the entry point.

Failures:
- fewer than 3 stories, or a story with an empty headline or body
- a story's article is older than 7 days
- a source link does not answer HTTP 200
- a number in a body does not appear in the article (Arabic-Indic digits count as digits)
- a body has more than 60 words
- any field of the Arabic edition (headline, body, source name, intro, meme) has English
  sentences (Latin names of companies and products are fine), or any field of the English
  edition has Arabic text
- two stories cover the same event
- an amount of money whose currency does not name its country when it is not Saudi (a bare
  ريال or riyals outside a Saudi story; any bare dirham or dinar)
- the Arabic and English versions of a story state a fact differently (numbers, and/or, who,
  where, when): prompts/crosslang.txt
- a story's link domain has no outlet name in agent/outlets.yaml
- the factcheck prompt finds a new fact (a name, website, service, number, date, place,
  promise ...) that the article does not support; the editor's explanations of why the news
  matters pass
Warnings: headline over 8 words (after the writer's rewrites and a shortening prompt), a very
short body, a story written from the feed summary only, a missing date, a factcheck evidence
quote that is not in the article, a link that still points at Google News, many Latin words in
the Arabic body, a meme that repeats a headline, a check that could not run.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from difflib import SequenceMatcher
from typing import Any, Literal
from urllib.parse import urlparse

import httpx

from newsinsimple.ollama import LLM, InvalidReply, ask_json, render
from newsinsimple.sources import make_client
from newsinsimple.topic import fold_arabic

MAX_AGE = timedelta(days=7)
MAX_EVENT_AGE_DAYS = 60  # a body may not date its event to a month older than this
MAX_BODY_WORDS = 60
MAX_HEADLINE_WORDS = 8
MAX_INTRO_WORDS = 25
MIN_BODY_WORDS = 20
STORIES_PER_ISSUE = 3
FACTCHECK_CHARS = 5000  # article text given to the factcheck prompt (the writer sees the same)
TITLE_SIMILARITY = 0.8
LATIN_SHARE_WARN = 0.25

Level = Literal["fail", "warn"]


# ---------- what the checks look at ----------


@dataclass(frozen=True)
class Written:
    """One story in one language. headline and body come from the writer; source_name comes
    from agent/outlets.yaml (empty when the link's domain is not listed there)."""

    headline: str
    body: str
    source_name: str


@dataclass(frozen=True)
class StoryDraft:
    position: int
    article_id: int
    title: str  # the article's own title
    article_text: str  # the article's text (full text, or the feed summary)
    text_source: str  # 'full' or 'summary'
    published_at: str | None
    source_url: str
    ar: Written
    en: Written
    source_domain: str = ""  # the link's domain, for the "add it to outlets.yaml" message
    country: str = ""  # where the story happens (2-letter code from the rank step), "" unknown
    topic_type: str = "other"  # from the rank step; the card shows its label

    def written(self, lang: str) -> Written:
        return self.ar if lang == "ar" else self.en

    @property
    def facts(self) -> str:
        """What numbers may come from: the title and the text."""
        return f"{self.title}\n{self.article_text}"


@dataclass(frozen=True)
class Finding:
    level: Level
    check: str
    message: str
    story: int | None = None  # position 1-3; None for the whole issue
    lang: str | None = None

    def line(self) -> str:
        where = f"story {self.story}" if self.story else "issue"
        if self.lang:
            where += f" ({self.lang})"
        return f"[{self.check}] {where}: {self.message}"


@dataclass
class CheckReport:
    findings: list[Finding] = field(default_factory=list)
    ran: list[str] = field(default_factory=list)  # names of the checks that ran

    def add(
        self,
        level: Level,
        check: str,
        message: str,
        story: int | None = None,
        lang: str | None = None,
    ) -> None:
        self.findings.append(Finding(level, check, message, story, lang))

    @property
    def failures(self) -> list[Finding]:
        return [f for f in self.findings if f.level == "fail"]

    @property
    def warnings(self) -> list[Finding]:
        return [f for f in self.findings if f.level == "warn"]

    @property
    def ok(self) -> bool:
        return not self.failures

    def to_dict(self) -> dict[str, Any]:
        def rows(items: list[Finding]) -> list[dict[str, Any]]:
            return [
                {"check": f.check, "story": f.story, "lang": f.lang, "message": f.message}
                for f in items
            ]

        return {
            "ok": self.ok,
            "checks_run": self.ran,
            "failures": rows(self.failures),
            "warnings": rows(self.warnings),
        }

    def to_markdown(self) -> str:
        head = "PASSED" if self.ok else f"FAILED ({len(self.failures)} failures)"
        out = [f"## Checks: {head}, {len(self.warnings)} warnings", ""]
        out.append(f"Checks run: {', '.join(self.ran)}")
        out += ["", f"### Failures ({len(self.failures)})", ""]
        out += [f"- {f.line()}" for f in self.failures] or ["- none"]
        out += ["", f"### Warnings ({len(self.warnings)})", ""]
        out += [f"- {f.line()}" for f in self.warnings] or ["- none"]
        return "\n".join(out) + "\n"


# ---------- words ----------

_WORD = re.compile(r"\w")
_ARABIC_LETTER = re.compile(r"[ء-يٮ-ۓ]")
_LATIN_LETTER = re.compile(r"[A-Za-z]")
_EDGE_PUNCT = re.compile(r"^[^\w]+|[^\w]+$")
ENGLISH_FUNCTION_WORDS = frozenset(
    "the a an is are was were will be been has have had of to in on for with and or but its "
    "it this that these those by from as at than which who would could should can not".split()
)


_DOMAIN = re.compile(
    r"^(?:https?://)?(?:www\.)?[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}(?:/\S*)?$"
)
_DOMAIN_IN_TEXT = re.compile(
    r"(?<![\w@.])(?:https?://)?(?:www\.)?[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}"
    r"(?:/[^\s\u0600-\u06FF]*)?(?![\w.]*\w)"
)


def is_domain(token: str) -> bool:
    """A web address or domain such as Recalls.sa or https://example.com/x."""
    return bool(_DOMAIN.match(_EDGE_PUNCT.sub("", token)))


def domains_in(text: str) -> set[str]:
    """Domains named in a text, lowercased, without http:// and www. (recalls.sa)."""
    out = set()
    for m in _DOMAIN_IN_TEXT.finditer(text):
        d = re.sub(r"^(?:https?://)?(?:www\.)?", "", m.group(0).lower()).split("/")[0]
        if "." in d and not d.replace(".", "").isdigit():
            out.add(d.rstrip("."))
    return out


def english_words(text: str) -> list[str]:
    """Lowercase Latin words in an Arabic text (showroom, update): common English words, not
    names. Names start with a capital (Samsung, Galaxy S25) or are acronyms (EV); web addresses
    (recalls.sa) are skipped. Words of 1 or 2 letters (km, kg) are units, not English."""
    found = []
    for tok in text.split():
        word = _EDGE_PUNCT.sub("", tok)
        if not word or is_domain(word) or _ARABIC_LETTER.search(word):
            continue
        letters = "".join(ch for ch in word if ch.isalpha())
        if len(letters) >= 3 and letters.isascii() and letters.islower():
            found.append(word)
    return found


MIN_EVIDENCE_WORDS = 4  # a shorter "quote" matches almost any article
EVIDENCE_MATCH = 0.95  # similarity that still counts as the same passage (a one-letter slip)
_TASHKEEL = re.compile("[\u064b-\u065f\u0670\u0640]")  # harakat, dagger alef, tatweel
_LETTER_VARIANTS = str.maketrans("أإآٱىةؤئ", "اااايهوي")
_QUOTE_MARKS = re.compile("[\"'«»“”„‘’`]")
_QUOTE_EDGES = " .,،؛;:!?؟…-–—()[]"


def normalise_quote(text: str) -> str:
    """Text for an exact-quote comparison: Arabic letter variants folded (أ إ آ → ا, ى → ي,
    ة → ه), diacritics, tatweel and quote marks removed, spaces collapsed, lower case, and
    punctuation at the ends stripped."""
    t = _TASHKEEL.sub("", text).translate(_LETTER_VARIANTS)
    t = _QUOTE_MARKS.sub("", t)
    t = re.sub(r"\s+([.,،؛;:!?؟])", r"\1", t)  # "word ،" = "word،"
    return " ".join(t.split()).lower().strip(_QUOTE_EDGES)


def best_match(quote: str, text: str) -> float:
    """The highest similarity (difflib ratio, 0 to 1) between `quote` and any run of words in
    `text` of about the same length (one word shorter or longer)."""
    words, n = text.split(), len(quote.split())
    sm = SequenceMatcher(autojunk=False)
    sm.set_seq2(quote)
    best = 0.0
    for size in sorted({max(1, n - 1), n, n + 1}):
        for i in range(max(1, len(words) - size + 1)):
            sm.set_seq1(" ".join(words[i : i + size]))
            if sm.real_quick_ratio() < EVIDENCE_MATCH or sm.quick_ratio() < EVIDENCE_MATCH:
                continue
            best = max(best, sm.ratio())
    return best


def evidence_in(evidence: str, article: str) -> bool:
    """True when the writer's evidence is a passage of the article (at least
    MIN_EVIDENCE_WORDS words), after normalise_quote on both: exactly, or at least
    EVIDENCE_MATCH similar, so a one-letter slip (ووضحت for وأوضحت) still counts."""
    quote = normalise_quote(evidence)
    if len(quote.split()) < MIN_EVIDENCE_WORDS:
        return False
    text = normalise_quote(article)
    return quote in text or best_match(quote, text) >= EVIDENCE_MATCH


_CHAT_DIGITS = re.compile(r"\b[A-Za-z]*[a-z][2357][a-z][A-Za-z]*\b")


def chat_digits(text: str) -> list[str]:
    """Words that write Arabic letters as digits (Lam3a, Bad3ala, 7ayat): not a name's English
    spelling. Model names (X5, GR86, Q8) have no lowercase letter on both sides of the digit."""
    return list(dict.fromkeys(_CHAT_DIGITS.findall(text)))


def count_words(text: str) -> int:
    """Words separated by spaces; a token of punctuation only (like ، or -) is not a word.
    Arabic prefixes and suffixes are part of their word (والكتاب is one word)."""
    return sum(1 for tok in text.split() if _WORD.search(tok))


def english_sentences(text: str) -> list[str]:
    """Runs of Latin-script words in an Arabic text that read like English sentences rather
    than names: 4+ Latin words with an English function word (the, is, of ...), or 6+ in a row.
    Numbers inside a run (Model 3) do not break it. Web addresses (Recalls.sa) are not English:
    they are skipped."""
    runs: list[list[str]] = [[]]
    for tok in text.split():
        word = _EDGE_PUNCT.sub("", tok)
        if not word or is_domain(word):
            continue
        if _LATIN_LETTER.search(word) and not _ARABIC_LETTER.search(word):
            runs[-1].append(word)
        elif word.isdigit() and runs[-1]:
            runs[-1].append(word)
        elif runs[-1]:
            runs.append([])
    found = []
    for run in runs:
        latin = [w for w in run if _LATIN_LETTER.search(w)]
        has_function_word = any(w.lower() in ENGLISH_FUNCTION_WORDS for w in latin)
        if (len(latin) >= 4 and has_function_word) or len(latin) >= 6:
            found.append(" ".join(run))
    return found


def latin_share(text: str) -> float:
    words = [t for t in text.split() if _WORD.search(t) and not is_domain(t)]
    if not words:
        return 0.0
    latin = sum(1 for w in words if _LATIN_LETTER.search(w) and not _ARABIC_LETTER.search(w))
    return latin / len(words)


# ---------- numbers ----------

_TO_WESTERN = str.maketrans("٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹٫٬", "01234567890123456789.,")
_NUMBER = re.compile(r"\d+(?:[.,]\d+)*")
_THOUSANDS = re.compile(r"\d{1,3}(?:,\d{3})+(?:\.\d+)?")
_SCALES = {
    "thousand": 3,
    "k": 3,
    "ألف": 3,
    "الف": 3,
    "آلاف": 3,
    "الاف": 3,
    "million": 6,
    "millions": 6,
    "m": 6,
    "mn": 6,
    "مليون": 6,
    "ملايين": 6,
    "billion": 9,
    "billions": 9,
    "bn": 9,
    "مليار": 9,
    "مليارات": 9,
    "trillion": 12,
    "تريليون": 12,
}
_SCALE_AFTER = re.compile(
    r"\s*(" + "|".join(sorted(_SCALES, key=len, reverse=True)) + r")\b", re.IGNORECASE
)


def to_western_digits(text: str) -> str:
    """Arabic-Indic (٠-٩) and Persian (۰-۹) digits, ٫ and ٬ to 0-9, '.' and ','."""
    return text.translate(_TO_WESTERN)


def normalize_number(token: str) -> list[str]:
    """Canonical forms of one number token: '1,200' -> ['1200'], '2.50' -> ['2.5'], '٣' -> ['3'].
    A token that is not one number (a date like 1.12.2026) gives its parts."""
    t = to_western_digits(token)
    if _THOUSANDS.fullmatch(t):
        t = t.replace(",", "")
    elif t.count(",") == 1 and "." not in t:
        t = t.replace(",", ".")  # decimal comma: 1,5
    try:
        return [_canon(Decimal(t))]
    except InvalidOperation:
        return [_canon(Decimal(p)) for p in re.split(r"[.,]", t) if p]


def _canon(d: Decimal) -> str:
    if d == d.to_integral_value():
        return str(int(d))
    return format(d.normalize(), "f")


def numbers_in(text: str) -> list[tuple[str, list[str], int]]:
    """(token as written, canonical forms, scale exponent of a word right after it or 0)."""
    western = to_western_digits(text)
    out = []
    for m in _NUMBER.finditer(western):
        scale = _SCALE_AFTER.match(western, m.end())
        exp = _SCALES[scale.group(1).lower()] if scale else 0
        out.append((text[m.start() : m.end()], normalize_number(m.group(0)), exp))
    return out


def _scaled(form: str, exp: int) -> str:
    return _canon(Decimal(form).scaleb(exp))


NUMBER_WORDS = {
    "first": 1,
    "second": 2,
    "third": 3,
    "الأول": 1,
    "الاول": 1,
    "الأولى": 1,
    "الاولى": 1,
    "الثاني": 2,
    "الثانية": 2,
    "الثالث": 3,
    "الثالثة": 3,
    "one": 1,
    "two": 2,
    "three": 3,
    "four": 4,
    "five": 5,
    "six": 6,
    "seven": 7,
    "eight": 8,
    "nine": 9,
    "ten": 10,
    "eleven": 11,
    "twelve": 12,
    "واحد": 1,
    "واحدة": 1,
    "اثنان": 2,
    "اثنين": 2,
    "اثنتين": 2,
    "ثلاث": 3,
    "ثلاثة": 3,
    "أربع": 4,
    "أربعة": 4,
    "خمس": 5,
    "خمسة": 5,
    "ست": 6,
    "ستة": 6,
    "سبع": 7,
    "سبعة": 7,
    "ثماني": 8,
    "ثمانية": 8,
    "تسع": 9,
    "تسعة": 9,
    "عشر": 10,
    "عشرة": 10,
}
_NUMBER_WORD = re.compile(
    r"(?<![^\W\d_])(?:[وبل]?(?:ال)?)("
    + "|".join(sorted(NUMBER_WORDS, key=len, reverse=True))
    + r")(?![^\W\d_])",
    re.IGNORECASE,
)


# Arabic ordinals, on folded text (ة->ه, ى->ي, أ->ا): الرابعة عشرة = 14, الحادية والعشرين = 21.
_AR_ORDINAL_UNITS = {
    "اول": 1, "اولي": 1, "حادي": 1, "حاديه": 1, "ثاني": 2, "ثانيه": 2, "ثالث": 3, "ثالثه": 3,
    "رابع": 4, "رابعه": 4, "خامس": 5, "خامسه": 5, "سادس": 6, "سادسه": 6, "سابع": 7, "سابعه": 7,
    "ثامن": 8, "ثامنه": 8, "تاسع": 9, "تاسعه": 9, "عاشر": 10, "عاشره": 10,
}  # fmt: skip
_AR_TENS = {
    "عشرون": 20, "عشرين": 20, "ثلاثون": 30, "ثلاثين": 30, "اربعون": 40, "اربعين": 40,
    "خمسون": 50, "خمسين": 50, "ستون": 60, "ستين": 60, "سبعون": 70, "سبعين": 70,
    "ثمانون": 80, "ثمانين": 80, "تسعون": 90, "تسعين": 90,
}  # fmt: skip
_AR_PREFIXED = r"(?<![^\W\d_])[وبف]?(?:ال|لل)"  # الرابعة, والرابعة, بالرابعة, للمرة
_AR_ORDINAL = re.compile(
    _AR_PREFIXED
    + r"("
    + "|".join(sorted(_AR_ORDINAL_UNITS, key=len, reverse=True))
    + r")(?:\s+(عشره|عشر)|\s+و(?:ال)?("
    + "|".join(sorted(_AR_TENS, key=len, reverse=True))
    + r"))?(?![^\W\d_])"
)
_AR_TENS_ORDINAL = re.compile(  # العشرين (the twentieth) on its own
    _AR_PREFIXED + "(" + "|".join(sorted(_AR_TENS, key=len, reverse=True)) + r")(?![^\W\d_])"
)
EN_ORDINALS = {
    "fourth": 4, "fifth": 5, "sixth": 6, "seventh": 7, "eighth": 8, "ninth": 9, "tenth": 10,
    "eleventh": 11, "twelfth": 12, "thirteenth": 13, "fourteenth": 14, "fifteenth": 15,
    "sixteenth": 16, "seventeenth": 17, "eighteenth": 18, "nineteenth": 19, "twentieth": 20,
}  # fmt: skip
_EN_ORDINAL = re.compile(r"\b(" + "|".join(EN_ORDINALS) + r")\b", re.IGNORECASE)
# "From a standstill" is a speed of 0: a body may write "0 to 100 km/h".
_STANDSTILL = re.compile(
    r"\bfrom\s+(?:a\s+)?(?:standstill|rest)\b"
    r"|(?<![^\W\d_])من\s+(?:(?:وضع|وضعيه|حاله)\s+)?(?:ال)?(?:سكون|ثبات|توقف)(?![^\W\d_])",
    re.IGNORECASE,
)


def ordinal_numbers(text: str) -> set[int]:
    """Numbers written as ordinal words (الرابعة عشرة, fourteenth) and 0 for "from a
    standstill" (من السكون, من الثبات)."""
    folded = fold_arabic(text)
    out = {EN_ORDINALS[m.group(1).lower()] for m in _EN_ORDINAL.finditer(text)}
    for m in _AR_ORDINAL.finditer(folded):
        n = _AR_ORDINAL_UNITS[m.group(1)]
        if m.group(2):
            n += 10
        elif m.group(3):
            n += _AR_TENS[m.group(3)]
        out.add(n)
    out.update(_AR_TENS[m.group(1)] for m in _AR_TENS_ORDINAL.finditer(folded))
    if _STANDSTILL.search(folded):
        out.add(0)
    return out


def number_forms(text: str) -> set[str]:
    """Every canonical number in a text, also multiplied out when a scale word follows it
    ('1.5 million' gives 1.5 and 1500000). Small numbers written as words (three, ثلاثة),
    ordinals (الرابعة عشرة = 14) and "from a standstill" (= 0) count too, so a body may write
    them as digits."""
    forms: set[str] = {str(NUMBER_WORDS[m.group(1).lower()]) for m in _NUMBER_WORD.finditer(text)}
    forms.update(str(n) for n in ordinal_numbers(text))
    for _, canon, exp in numbers_in(text):
        forms.update(canon)
        if exp:
            forms.update(_scaled(c, exp) for c in canon)
    return forms


def missing_numbers(body: str, article: str) -> list[str]:
    """Numbers in `body` (as written there) that do not appear in `article`."""
    known = number_forms(article)
    missing = []
    for token, canon, exp in numbers_in(body):
        ok = all(c in known or (exp and _scaled(c, exp) in known) for c in canon)
        if not ok and token not in missing:
            missing.append(token)
    return missing


# ---------- number format ----------
# One format everywhere: Western digits, thousands commas (3,700), a decimal point (3.16).
# A four-digit number from 1900 to 2099 is read as a year and left alone.

_ARABIC_DIGITS = re.compile(r"[٠-٩۰-۹٫٬]")
_LONG_INT = re.compile(r"(?<![\d.,])\d{4,}(?!\d)")
_GROUPED = re.compile(r"(?<![\d.,])\d+(?:,\d+)+(?:\.\d+)?(?![\d,])")


def _is_year(digits: str) -> bool:
    return len(digits) == 4 and 1900 <= int(digits) <= 2099


def format_numbers(text: str) -> str:
    """Western digits and thousands commas: '٣٧٠٠' and '3700' -> '3,700'. Years stay as they are."""
    text = to_western_digits(text)
    return _LONG_INT.sub(
        lambda m: m.group(0) if _is_year(m.group(0)) else f"{int(m.group(0)):,}", text
    )


def badly_formatted_numbers(text: str) -> list[str]:
    """Numbers not in the house format: Arabic-Indic digits, no thousands commas, wrong groups."""
    bad = [m.group(0) for m in re.finditer(r"[٠-٩۰-۹٫٬][٠-٩۰-۹٫٬0-9.,]*", text)]
    bad += [m.group(0) for m in _LONG_INT.finditer(text) if not _is_year(m.group(0))]
    bad += [m.group(0) for m in _GROUPED.finditer(text) if not _THOUSANDS.fullmatch(m.group(0))]
    return list(dict.fromkeys(bad))


# ---------- currencies ----------

HOME_CURRENCY_COUNTRY = "SA"  # a bare riyal (ريال, riyals) means Saudi riyals
_CUR_AR = re.compile(r"(?<![^\W\d_])[وبل]?(ريال\S*|درهم\S*|دراهم|دينار\S*|دنانير)(?:\s+(\S+))?")
_CUR_EN = re.compile(r"(?:(\S+)\s+)?\b(riyals?|dirhams?|dinars?)\b", re.IGNORECASE)
_AR_QUALIFIERS = (
    "قطر",
    "عمان",
    "سعود",
    "امارات",
    "اماراتي",
    "كويت",
    "بحرين",
    "اردن",
    "مصري",
    "عراق",
    "ليبي",
    "جزائر",
    "مغرب",
    "تونس",
)
_EN_QUALIFIERS = (
    "qatari",
    "omani",
    "saudi",
    "uae",
    "emirati",
    "kuwaiti",
    "bahraini",
    "jordanian",
    "iraqi",
    "libyan",
    "algerian",
    "moroccan",
    "tunisian",
)
_MONEY_BEFORE = re.compile(
    r"(?:\d|ألف|الف|آلاف|مليون|مليار|thousand|million|billion)\S*\s*(?:\S+\s+){0,2}$",
    re.IGNORECASE,
)


def bare_currencies(text: str, lang: str, country: str) -> list[str]:
    """Amounts whose currency does not name its country when it must: a riyal outside a Saudi
    story ("50 ألف ريال" about Qatar), and any dirham or dinar ("3.09 dirhams"). An unknown
    country counts as not Saudi. Returns the currency words as written."""
    western = to_western_digits(text)
    found = []
    if lang == "ar":
        for m in _CUR_AR.finditer(western):
            word, nxt = m.group(1), fold_arabic(m.group(2) or "").removeprefix("ال")
            if not _MONEY_BEFORE.search(western[: m.start()]):
                continue
            if any(nxt.startswith(fold_arabic(q)) for q in _AR_QUALIFIERS):
                continue
            if word.startswith("ريال") and country == HOME_CURRENCY_COUNTRY:
                continue
            found.append(word)
    else:
        for m in _CUR_EN.finditer(western):
            prev, word = (m.group(1) or "").lower().strip("(,"), m.group(2)
            before = western[: m.start(2)]
            if not _MONEY_BEFORE.search(before.rstrip() + " ") and not re.search(
                r"\d", before[-25:]
            ):
                continue
            if prev in _EN_QUALIFIERS:
                continue
            if word.lower().startswith("riyal") and country == HOME_CURRENCY_COUNTRY:
                continue
            found.append(word)
    return found


def currency_problem(found: list[str], lang: str) -> str:
    example = "ريال قطري، درهم إماراتي" if lang == "ar" else "Qatari riyals, UAE dirhams"
    return (
        f"Name the country of each currency ({', '.join(found)}): write it like {example}. "
        "A bare riyal means Saudi riyals."
    )


# ---------- dates and links ----------


def parse_time(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)


@dataclass(frozen=True)
class LinkStatus:
    status: int | None  # None when the request failed
    final_url: str
    error: str = ""


def http_status(url: str, client: httpx.Client | None = None) -> LinkStatus:
    """GET the link (following redirects) and return the final status."""
    own = client is None
    c = client or make_client()
    try:
        r = c.get(url, follow_redirects=True, timeout=20)
        return LinkStatus(r.status_code, str(r.url))
    except httpx.HTTPError as e:
        return LinkStatus(None, url, e.__class__.__name__)
    finally:
        if own:
            c.close()


# ---------- model checks ----------

NEW_FACT, EXPLANATION = "new_fact", "editor_explanation"
INTRO_FACTS = "intro facts"  # the check name of the intro's factcheck and comparison
NOT_FOUND = "not found"
FACTCHECK_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "claims": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "claim": {"type": "string"},
                    "kind": {"type": "string", "enum": [NEW_FACT, EXPLANATION]},
                    "evidence": {"type": "string"},
                    "supported": {"type": "boolean"},
                    "why": {"type": "string"},
                },
                "required": ["claim", "kind", "evidence", "supported", "why"],
            },
        }
    },
    "required": ["claims"],
}
SAME_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {"same": {"type": "boolean"}},
    "required": ["same"],
}
# Specific things are facts whatever the model calls them: digits and web addresses.
_ALWAYS_FACT = re.compile(
    r"[0-9٠-٩]|\b[\w-]+\.(?:com|net|org|sa|ae|qa|kw|bh|om|gov|io|co)\b", re.IGNORECASE
)


@dataclass(frozen=True)
class Claim:
    claim: str
    kind: str  # new_fact or editor_explanation
    supported: bool
    evidence: str  # the article sentence it was checked against, or "not found"
    why: str = ""
    evidence_in_article: bool = True  # False when the quoted evidence is not in the article

    @property
    def flagged(self) -> bool:
        """A failure: a new fact the article does not support."""
        return self.kind == NEW_FACT and not self.supported


def _fold(text: str) -> list[str]:
    return re.findall(r"\w+", fold_arabic(to_western_digits(text)).lower())


def quote_in_text(quote: str, text: str, min_share: float = 0.7) -> bool:
    """True if `quote` is in `text`, allowing small differences: 70% of its words appear
    in the article, in any order."""
    words = _fold(quote)
    if not words:
        return False
    have = set(_fold(text))
    return sum(1 for w in words if w in have) / len(words) >= min_share


# Places by country or region, in both languages: an explanation that names a place the
# article does not name is a new fact (the story is about Qatar, the summary says "the Gulf").
PLACES: dict[str, tuple[str, ...]] = {
    "Saudi Arabia": (
        "saudi",
        "kingdom",
        "riyadh",
        "jeddah",
        "السعودية",
        "السعودي",
        "المملكة",
        "الرياض",
        "جدة",
    ),
    "the UAE": (
        "uae",
        "emirates",
        "emirati",
        "dubai",
        "abu dhabi",
        "الإمارات",
        "الاماراتي",
        "دبي",
        "أبوظبي",
        "ابوظبي",
    ),
    "Qatar": ("qatar", "doha", "قطر", "الدوحة"),
    "Kuwait": ("kuwait", "الكويت"),
    "Bahrain": ("bahrain", "البحرين"),
    "Oman": ("oman", "muscat", "عمان", "مسقط"),
    "the Gulf": ("gulf", "gcc", "الخليج", "خليجي", "الخليجي", "الخليجية"),
}
_PLACE_PATTERNS = {
    place: re.compile(
        r"(?<![^\W\d_])(?:[وبلف]?)(?:"
        + "|".join(re.escape(fold_arabic(a)) for a in aliases)
        + r")(?![^\W\d_])",
        re.IGNORECASE,
    )
    for place, aliases in PLACES.items()
}


def places_in(text: str) -> set[str]:
    folded = fold_arabic(text)
    return {place for place, pat in _PLACE_PATTERNS.items() if pat.search(folded)}


def parse_factcheck(data: dict[str, Any], article: str = "", summary: str = "") -> list[Claim]:
    """Claims from the model's reply, with code rules on top:
    - a claim that is not in the summary (the model made it up) is dropped
    - a claim with digits or a web address is a new_fact whatever the model says
    - an explanation that names a place the article does not name is an unsupported new_fact
    - a new_fact with no evidence is not supported"""
    items = data["claims"]
    if not isinstance(items, list):
        raise InvalidReply("claims is not a list")
    claims = []
    article_places = places_in(article)
    for it in items:
        if not isinstance(it, dict) or not str(it.get("claim", "")).strip():
            continue
        text = " ".join(str(it["claim"]).split())
        if summary and not quote_in_text(text, summary, 0.6):
            continue
        extra_places = places_in(text) - article_places if article else set()
        if str(it.get("kind")) == EXPLANATION and extra_places:
            names = ", ".join(sorted(extra_places))
            claims.append(
                Claim(
                    text,
                    NEW_FACT,
                    False,
                    NOT_FOUND,
                    f"names {names}, which the article does not mention",
                )
            )
            continue
        kind = NEW_FACT if str(it.get("kind")) != EXPLANATION else EXPLANATION
        if _ALWAYS_FACT.search(text):
            kind = NEW_FACT
        evidence = " ".join(str(it.get("evidence", "")).split())
        no_evidence = evidence.strip(" .\"'").lower() in ("", "-", NOT_FOUND)
        if kind == NEW_FACT and no_evidence:
            evidence = NOT_FOUND
        supported = it.get("supported") is True and not (kind == NEW_FACT and no_evidence)
        found = no_evidence or not article or quote_in_text(evidence, article)
        claims.append(Claim(text, kind, supported, evidence, str(it.get("why", "")).strip(), found))
    return claims


def factcheck(
    llm: LLM, template: str, written: Written, title: str, article_text: str
) -> list[Claim]:
    text = article_text[:FACTCHECK_CHARS]
    prompt = render(template, headline=written.headline, body=written.body, title=title, text=text)
    summary = f"{written.headline}\n{written.body}"
    return ask_json(
        llm, prompt, FACTCHECK_SCHEMA, lambda d: parse_factcheck(d, f"{title}\n{text}", summary)
    )


CROSSLANG_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "mismatches": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "aspect": {
                        "type": "string",
                        "enum": ["numbers", "change", "and_or", "who", "where", "when", "other"],
                    },
                    "ar": {"type": "string"},
                    "en": {"type": "string"},
                    "article": {"type": "string"},
                    "correct": {"type": "string", "enum": ["ar", "en", "neither"]},
                    "why": {"type": "string"},
                },
                "required": ["aspect", "ar", "en", "article", "correct", "why"],
            },
        }
    },
    "required": ["mismatches"],
}


@dataclass(frozen=True)
class Mismatch:
    """A fact the Arabic and English versions of one story state differently."""

    aspect: str
    ar: str
    en: str
    article: str
    correct: str  # "ar", "en" or "neither": which version matches the article
    why: str = ""

    @property
    def wrong_langs(self) -> tuple[str, ...]:
        return {"ar": ("en",), "en": ("ar",)}.get(self.correct, ("ar", "en"))

    def line(self) -> str:
        return (
            f"{self.aspect} mismatch: AR {self.ar!r} vs EN {self.en!r}; "
            f"article: {self.article!r}; correct: {self.correct}"
            + (f" ({self.why})" if self.why else "")
        )


def is_omission(aspect: str, ar: str, en: str, article: str) -> bool:
    """A "numbers" or "when" mismatch that is not a contradiction: one sentence has no number
    (a fact left out), both cite the same numbers (they agree), or they cite different numbers
    that are all in the article (different facts)."""
    if aspect not in ("numbers", "when"):
        return False
    a, e = number_forms(ar), number_forms(en)
    if not a or not e or a == e:
        return True
    known = number_forms(article) if article else set()
    return not (a & e) and bool(known) and (a | e) <= known


def parse_crosslang(
    data: dict[str, Any], ar: str = "", en: str = "", article: str = ""
) -> list[Mismatch]:
    """Mismatches from the model's reply. Dropped: one whose sentences are not in the two
    versions (the model made them up), one that is not a contradiction (is_omission), and one
    where the model says neither version matches the article (both left a fact out), except
    and/or, where "neither" usually means both lost an "or both"."""
    items = data["mismatches"]
    if not isinstance(items, list):
        raise InvalidReply("mismatches is not a list")
    out = []
    for it in items:
        if not isinstance(it, dict):
            continue
        m_ar, m_en = (" ".join(str(it.get(k, "")).split()) for k in ("ar", "en"))
        if not m_ar or not m_en:
            continue
        if (ar and not quote_in_text(m_ar, ar, 0.6)) or (en and not quote_in_text(m_en, en, 0.6)):
            continue
        aspect = str(it.get("aspect", "other"))
        if is_omission(aspect, m_ar, m_en, article):
            continue
        correct = str(it.get("correct", "neither"))
        if correct not in ("ar", "en") and aspect != "and_or":
            continue  # "neither matches": both left something out, they do not conflict
        out.append(
            Mismatch(
                aspect,
                m_ar,
                m_en,
                " ".join(str(it.get("article", "")).split()) or NOT_FOUND,
                correct if correct in ("ar", "en") else "neither",
                str(it.get("why", "")).strip(),
            )
        )
    return out


def crosslang(
    llm: LLM, template: str, ar: Written, en: Written, title: str, article_text: str
) -> list[Mismatch]:
    prompt = render(
        template,
        ar_headline=ar.headline,
        ar_body=ar.body,
        en_headline=en.headline,
        en_body=en.body,
        title=title,
        text=article_text[:FACTCHECK_CHARS],
    )
    a, e = f"{ar.headline}\n{ar.body}", f"{en.headline}\n{en.body}"
    facts = f"{title}\n{article_text}"
    return ask_json(llm, prompt, CROSSLANG_SCHEMA, lambda d: parse_crosslang(d, a, e, facts))


INTRO_SOURCE_TITLE = "This week's stories (the intro may state only what they say)"


def stories_text(stories: Sequence[StoryDraft]) -> str:
    """The final headlines and bodies of every story, in both languages: the only facts the
    intro may use."""
    return "\n".join(
        f"{s.position}. {s.ar.headline}. {s.ar.body}\n{s.position}. {s.en.headline}. {s.en.body}"
        for s in stories
    )


@dataclass(frozen=True)
class IntroCheck:
    """The intro's model checks, against the stories (not the articles)."""

    claims: dict[str, list[Claim] | None]  # factcheck by language; None if it could not run
    mismatches: list[Mismatch] | None  # Arabic-English comparison; None if it could not run


def intro_check(
    llm: LLM,
    factcheck_template: str,
    crosslang_template: str,
    stories: Sequence[StoryDraft],
    intros: Mapping[str, str],
    memes: Mapping[str, str] | None = None,
) -> IntroCheck:
    """Factcheck each intro against the final story texts, and compare the two intros and the
    two meme captions (`memes`, by language; a joke is compared, not factchecked)."""
    facts = stories_text(stories)
    written = {lang: Written("", intros.get(lang, ""), "") for lang in ("ar", "en")}
    claims: dict[str, list[Claim] | None] = {}
    for lang, w in written.items():
        try:
            claims[lang] = factcheck(llm, factcheck_template, w, INTRO_SOURCE_TITLE, facts)
        except (InvalidReply, httpx.HTTPError):
            claims[lang] = None
    compared = {
        lang: Written((memes or {}).get(lang, ""), intros.get(lang, ""), "") for lang in written
    }
    try:
        mismatches: list[Mismatch] | None = crosslang(
            llm, crosslang_template, compared["ar"], compared["en"], INTRO_SOURCE_TITLE, facts
        )
    except (InvalidReply, httpx.HTTPError):
        mismatches = None
    return IntroCheck(claims, mismatches)


def check_intro_facts(result: IntroCheck | None, rep: CheckReport) -> None:
    """A claim in an intro that the stories do not state, or a fact the two intros state
    differently, is a failure."""
    rep.ran.append(INTRO_FACTS)
    if result is None:
        rep.add("warn", INTRO_FACTS, "skipped (no model)")
        return
    for lang in ("ar", "en"):
        claims = result.claims.get(lang)
        if claims is None:
            rep.add("warn", INTRO_FACTS, "factcheck could not run (no valid model reply)",
                    None, lang)  # fmt: skip
            continue
        for c in claims:
            if c.flagged:
                why = f" ({c.why})" if c.why else ""
                rep.add("fail", INTRO_FACTS, f"not in the stories: {c.claim!r}{why}", None, lang)
    if result.mismatches is None:
        rep.add("warn", INTRO_FACTS, "comparison could not run (no valid model reply)")
        return
    for m in result.mismatches:
        rep.add("fail", INTRO_FACTS, f"the intros disagree, {m.line()}")


def same_event(llm: LLM, template: str, a: StoryDraft, b: StoryDraft) -> bool:
    prompt = render(
        template,
        a=f"{a.en.headline} ({a.title}): {a.en.body}",
        b=f"{b.en.headline} ({b.title}): {b.en.body}",
    )
    return ask_json(llm, prompt, SAME_SCHEMA, lambda d: bool(d["same"]))


# ---------- the checks ----------


def check_complete(stories: Sequence[StoryDraft], rep: CheckReport) -> None:
    rep.ran.append("complete")
    if len(stories) < STORIES_PER_ISSUE:
        rep.add("fail", "complete", f"{len(stories)} stories, need {STORIES_PER_ISSUE}")
    for s in stories:
        for lang in ("ar", "en"):
            w = s.written(lang)
            if not w.headline.strip() or not w.body.strip():
                rep.add("fail", "complete", "empty headline or body", s.position, lang)
        if s.text_source != "full":
            rep.add(
                "warn",
                "complete",
                "written from the feed summary only (full text failed): read the source",
                s.position,
            )


def check_dates(stories: Sequence[StoryDraft], now: datetime, rep: CheckReport) -> None:
    rep.ran.append("date")
    for s in stories:
        when = parse_time(s.published_at)
        if when is None:
            rep.add("warn", "date", f"no publish date ({s.published_at!r})", s.position)
        elif now - when > MAX_AGE:
            age = (now - when).days
            rep.add("fail", "date", f"published {when:%Y-%m-%d}, {age} days ago", s.position)
        elif when - now > timedelta(days=1):
            rep.add("warn", "date", f"publish date {when:%Y-%m-%d} is in the future", s.position)


def check_links(
    stories: Sequence[StoryDraft], status_of: Callable[[str], LinkStatus], rep: CheckReport
) -> None:
    rep.ran.append("link")
    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(status_of, [s.source_url for s in stories]))
    for s, r in zip(stories, results, strict=True):
        if r.status != 200:
            got = f"HTTP {r.status}" if r.status is not None else f"no answer ({r.error})"
            rep.add("fail", "link", f"{got}: {s.source_url}", s.position)
        if urlparse(r.final_url).netloc == "news.google.com":
            rep.add("warn", "link", "link is a Google News page, not the outlet", s.position)


_MONTHS_AR = {
    "يناير": 1,
    "فبراير": 2,
    "مارس": 3,
    "ابريل": 4,
    "مايو": 5,
    "يونيو": 6,
    "يونيه": 6,
    "يوليو": 7,
    "يوليه": 7,
    "اغسطس": 8,
    "سبتمبر": 9,
    "اكتوبر": 10,
    "نوفمبر": 11,
    "ديسمبر": 12,
    "كانون الثاني": 1,
    "شباط": 2,
    "اذار": 3,
    "نيسان": 4,
    "ايار": 5,
    "حزيران": 6,
    "تموز": 7,
    "اب": 8,
    "ايلول": 9,
    "تشرين الاول": 10,
    "تشرين الثاني": 11,
    "كانون الاول": 12,
}  # fmt: skip  (folded: أ إ آ -> ا, ة -> ه)
_MONTHS_EN = {
    m.lower(): i
    for i, names in enumerate(
        [("January", "Jan"), ("February", "Feb"), ("March", "Mar"), ("April", "Apr"), ("May",),
         ("June", "Jun"), ("July", "Jul"), ("August", "Aug"), ("September", "Sep", "Sept"),
         ("October", "Oct"), ("November", "Nov"), ("December", "Dec")], 1)
    for m in names
}  # fmt: skip
_MONTH_YEAR = re.compile(
    r"(?<![^\W\d_])(?:[وبل]|ف)?("
    + "|".join(sorted([*_MONTHS_AR, *_MONTHS_EN], key=len, reverse=True))
    + r")\.?(?:\s*[,،])?\s+(?:(?:من\s+)?(?:عام|سنه)\s+)?((?:19|20)\d{2})(?!\d)",
    re.IGNORECASE,
)


def old_event_dates(text: str, now: datetime) -> list[str]:
    """Month-and-year dates in `text` ("يوليو 2020", "July 2020") whose month ended more than
    MAX_EVENT_AGE_DAYS days before `now`, as written."""
    folded = to_western_digits(fold_arabic(text))
    out = []
    for m in _MONTH_YEAR.finditer(folded):
        name = m.group(1).lower()
        month = _MONTHS_AR.get(name) or _MONTHS_EN[name]
        year = int(m.group(2))
        last_day = date(year + month // 12, month % 12 + 1, 1) - timedelta(days=1)
        if (now.date() - last_day).days > MAX_EVENT_AGE_DAYS:
            out.append(f"{m.group(1)} {year}")
    return out


def check_event_dates(stories: Sequence[StoryDraft], now: datetime, rep: CheckReport) -> None:
    """A story whose text dates its event to a month and year long past (an old article the
    feed dated this week) fails."""
    rep.ran.append("event date")
    for s in stories:
        for lang in ("ar", "en"):
            w = s.written(lang)
            old = old_event_dates(f"{w.headline}\n{w.body}", now)
            if old:
                rep.add(
                    "fail",
                    "event date",
                    f"dates the event to {', '.join(old)}, more than {MAX_EVENT_AGE_DAYS} days "
                    "before this issue: is the article old news re-published?",
                    s.position,
                    lang,
                )


def check_intro_length(extras: Mapping[str, Mapping[str, str]] | None, rep: CheckReport) -> None:
    """Each edition's intro has at most MAX_INTRO_WORDS words."""
    for lang in ("ar", "en"):
        intro = ((extras or {}).get(lang) or {}).get("intro", "")
        n = count_words(intro)
        if n > MAX_INTRO_WORDS:
            rep.add("fail", "length", f"intro has {n} words (max {MAX_INTRO_WORDS})", None, lang)


def check_lengths(stories: Sequence[StoryDraft], rep: CheckReport) -> None:
    rep.ran.append("length")
    for s in stories:
        for lang in ("ar", "en"):
            w = s.written(lang)
            n = count_words(w.body)
            if n > MAX_BODY_WORDS:
                rep.add(
                    "fail", "length", f"body has {n} words (max {MAX_BODY_WORDS})", s.position, lang
                )
            elif 0 < n < MIN_BODY_WORDS:
                rep.add("warn", "length", f"body has only {n} words", s.position, lang)
            h = count_words(w.headline)
            if h > MAX_HEADLINE_WORDS:
                rep.add(
                    "warn",
                    "length",
                    f"headline has {h} words (max {MAX_HEADLINE_WORDS})",
                    s.position,
                    lang,
                )


def check_numbers(stories: Sequence[StoryDraft], rep: CheckReport) -> None:
    rep.ran.append("numbers")
    for s in stories:
        for lang in ("ar", "en"):
            w = s.written(lang)
            for where, text in (("body", w.body), ("headline", w.headline)):
                missing = missing_numbers(text, s.facts)
                if missing:
                    rep.add(
                        "fail",
                        "numbers",
                        f"{where} numbers not in the article: {', '.join(missing)}",
                        s.position,
                        lang,
                    )


def check_number_format(stories: Sequence[StoryDraft], rep: CheckReport) -> None:
    rep.ran.append("number-format")
    for s in stories:
        for lang in ("ar", "en"):
            w = s.written(lang)
            for where, text in (("headline", w.headline), ("body", w.body)):
                bad = badly_formatted_numbers(text)
                if bad:
                    rep.add(
                        "fail",
                        "number-format",
                        f"{where} numbers not written like 3,700 or 3.16: {', '.join(bad)}",
                        s.position,
                        lang,
                    )


def check_sources(stories: Sequence[StoryDraft], rep: CheckReport) -> None:
    rep.ran.append("source")
    for s in stories:
        if not s.ar.source_name or not s.en.source_name:
            rep.add(
                "fail",
                "source",
                f"no outlet name for {s.source_domain or s.source_url}: add it under "
                f"domains: in agent/outlets.yaml, e.g. "
                f"{s.source_domain or 'example.com'}: {{name_ar: ..., name_en: ...}}",
                s.position,
            )


def edition_fields(
    stories: Sequence[StoryDraft], lang: str, extras: Mapping[str, Mapping[str, str]] | None
) -> list[tuple[int | None, str, str]]:
    """(story position or None, field name, text) for every text of one edition."""
    out: list[tuple[int | None, str, str]] = []
    for s in stories:
        w = s.written(lang)
        out += [
            (s.position, "headline", w.headline),
            (s.position, "body", w.body),
            (s.position, "source name", w.source_name),
        ]
    for name, text in ((extras or {}).get(lang) or {}).items():
        out.append((None, name, text))
    return out


def check_language(
    stories: Sequence[StoryDraft],
    rep: CheckReport,
    extras: Mapping[str, Mapping[str, str]] | None = None,
) -> None:
    """Every field of each edition: no English sentences in the Arabic, no Arabic in the
    English. `extras` adds the issue's other texts by language: {"ar": {"intro": ...}}."""
    rep.ran.append("language")
    for pos, name, text in edition_fields(stories, "ar", extras):
        sentences = english_sentences(text)
        for sentence in sentences:
            rep.add("fail", "language", f"English in the Arabic {name}: {sentence!r}", pos, "ar")
        words = [w for w in english_words(text) if not any(w in s for s in sentences)]
        if words:
            rep.add("fail", "language", f"English word in the Arabic {name} (write it in Arabic): "
                    f"{', '.join(dict.fromkeys(words))}", pos, "ar")  # fmt: skip
    for s in stories:
        share = latin_share(s.ar.body)
        if share > LATIN_SHARE_WARN:
            rep.add(
                "warn",
                "language",
                f"{share:.0%} of the Arabic body is Latin script",
                s.position,
                "ar",
            )
    for pos, name, text in edition_fields(stories, "en", extras):
        if _ARABIC_LETTER.search(text):
            rep.add("fail", "language", f"Arabic text in the English {name}: {text!r}", pos, "en")
        digits = chat_digits(text)
        if digits:
            rep.add("fail", "language", f"Arabic letters written as digits in the English {name} "
                    f"(spell the name in English): {', '.join(digits)}", pos, "en")  # fmt: skip


def check_same_event(
    stories: Sequence[StoryDraft],
    same: Callable[[StoryDraft, StoryDraft], bool] | None,
    rep: CheckReport,
) -> None:
    rep.ran.append("same-event")
    for i, a in enumerate(stories):
        for b in stories[i + 1 :]:
            pair = f"stories {a.position} and {b.position}"
            if a.article_id == b.article_id or a.source_url == b.source_url:
                rep.add("fail", "same-event", f"{pair} use the same article")
                continue
            ratio = SequenceMatcher(None, a.title.lower(), b.title.lower()).ratio()
            if ratio >= TITLE_SIMILARITY:
                rep.add("fail", "same-event", f"{pair} have near-identical titles")
                continue
            if same is None:
                continue
            try:
                if same(a, b):
                    rep.add("fail", "same-event", f"{pair} cover the same event (model check)")
            except (InvalidReply, httpx.HTTPError) as e:
                rep.add("warn", "same-event", f"{pair}: model check failed ({e})")
    if same is None:
        rep.add("warn", "same-event", "model check skipped")


def check_currency(stories: Sequence[StoryDraft], rep: CheckReport) -> None:
    rep.ran.append("currency")
    for s in stories:
        for lang in ("ar", "en"):
            w = s.written(lang)
            found = bare_currencies(f"{w.headline}\n{w.body}", lang, s.country)
            if found:
                where = s.country or "unknown country"
                rep.add(
                    "fail",
                    "currency",
                    f"amount in {', '.join(found)} without its country (story in {where})",
                    s.position,
                    lang,
                )


def check_crosslang(
    stories: Sequence[StoryDraft],
    results: Mapping[int, list[Mismatch] | None] | None,
    rep: CheckReport,
) -> None:
    """`results` maps a story position to the Arabic-English mismatches, or None if the
    comparison failed. Every mismatch is a failure."""
    rep.ran.append("cross-language")
    if results is None:
        rep.add("warn", "cross-language", "skipped (no model)")
        return
    for s in stories:
        found = results.get(s.position)
        if found is None:
            rep.add("warn", "cross-language", "could not run (no valid model reply)", s.position)
            continue
        for m in found:
            rep.add("fail", "cross-language", m.line(), s.position)


def check_meme(
    stories: Sequence[StoryDraft], extras: Mapping[str, Mapping[str, str]] | None, rep: CheckReport
) -> None:
    """Warn when a meme caption just repeats a headline."""
    for lang in ("ar", "en"):
        texts = (extras or {}).get(lang) or {}
        meme = " ".join(t for k, t in texts.items() if k.startswith("meme"))
        if count_words(meme) < 3:
            continue
        for s in stories:
            if quote_in_text(meme, s.written(lang).headline, 0.6):
                rep.add(
                    "warn",
                    "meme",
                    f"the meme repeats the headline of story {s.position}",
                    None,
                    lang,
                )


def check_factcheck(
    stories: Sequence[StoryDraft],
    results: Mapping[tuple[int, str], list[Claim] | None] | None,
    rep: CheckReport,
) -> None:
    """`results` maps (position, lang) to the factcheck's claims, or None if it failed.
    Only a new_fact the article does not support fails; explanations pass."""
    rep.ran.append("factcheck")
    if results is None:
        rep.add("warn", "factcheck", "skipped (no model)")
        return
    for s in stories:
        for lang in ("ar", "en"):
            claims = results.get((s.position, lang))
            if claims is None:
                rep.add(
                    "warn", "factcheck", "could not run (no valid model reply)", s.position, lang
                )
                continue
            for c in claims:
                if c.flagged:
                    rep.add("fail", "factcheck", claim_line(c), s.position, lang)
                elif c.kind == NEW_FACT and not c.evidence_in_article:
                    rep.add(
                        "warn",
                        "factcheck",
                        f"evidence quote not found in the article, check by hand: {claim_line(c)}",
                        s.position,
                        lang,
                    )


def claim_line(c: Claim) -> str:
    why = f" ({c.why})" if c.why else ""
    return f"unsupported new fact: {c.claim!r}; article: {c.evidence!r}{why}"


def run_factchecks(
    llm: LLM, template: str, stories: Sequence[StoryDraft]
) -> dict[tuple[int, str], list[Claim] | None]:
    out: dict[tuple[int, str], list[Claim] | None] = {}
    for s in stories:
        for lang in ("ar", "en"):
            try:
                out[(s.position, lang)] = factcheck(
                    llm, template, s.written(lang), s.title, s.article_text
                )
            except (InvalidReply, httpx.HTTPError):
                out[(s.position, lang)] = None
    return out


def run_checks(
    stories: Sequence[StoryDraft],
    now: datetime,
    status_of: Callable[[str], LinkStatus] = http_status,
    same: Callable[[StoryDraft, StoryDraft], bool] | None = None,
    factchecks: Mapping[tuple[int, str], list[Claim] | None] | None = None,
    extras: Mapping[str, Mapping[str, str]] | None = None,
    crosslangs: Mapping[int, list[Mismatch] | None] | None = None,
    intro: IntroCheck | None = None,
) -> CheckReport:
    """Every check. Model checks run only when `same`, `factchecks`, `crosslangs` and `intro`
    are given. `extras`: the issue's other texts by language (intro, meme)."""
    rep = CheckReport()
    check_complete(stories, rep)
    check_sources(stories, rep)
    check_dates(stories, now, rep)
    check_event_dates(stories, now, rep)
    check_links(stories, status_of, rep)
    check_lengths(stories, rep)
    check_intro_length(extras, rep)
    check_numbers(stories, rep)
    check_number_format(stories, rep)
    check_currency(stories, rep)
    check_language(stories, rep, extras)
    check_meme(stories, extras, rep)
    check_same_event(stories, same, rep)
    check_factcheck(stories, factchecks, rep)
    check_crosslang(stories, crosslangs, rep)
    check_intro_facts(intro, rep)
    return rep


HEADLINE_PROBLEM = "The headline has"  # start of the headline problem in local_problems()


def local_problems(w: Written, lang: str, facts: str, country: str | None = None) -> list[str]:
    """Problems the writer can fix by rewriting (no network, no model), as plain sentences
    for a retry prompt. Empty when the text passes. `facts` is the article title and text."""
    problems = []
    n = count_words(w.body)
    if n > MAX_BODY_WORDS:
        problems.append(f"The body has {n} words; it must have at most {MAX_BODY_WORDS - 5}.")
    h = count_words(w.headline)
    if h > MAX_HEADLINE_WORDS:
        problems.append(f"The headline has {h} words; it must have at most {MAX_HEADLINE_WORDS}.")
    missing = missing_numbers(f"{w.headline} {w.body}", facts)
    if missing:
        problems.append(
            f"These numbers are not in the article: {', '.join(missing)}. "
            "Use only numbers that appear in the article, or leave them out."
        )
    if country is not None:
        found = bare_currencies(f"{w.headline}\n{w.body}", lang, country)
        if found:
            problems.append(currency_problem(found, lang))
    if lang == "ar":
        sentences = english_sentences(f"{w.headline} {w.body}")
        for s in sentences:
            problems.append(f"Remove this English text and say it in Arabic: {s}")
        words = [x for x in english_words(f"{w.headline} {w.body}")
                 if not any(x in s for s in sentences)]  # fmt: skip
        if words:
            problems.append(
                f"Write these English words in Arabic: {', '.join(dict.fromkeys(words))}"
            )
    else:
        if _ARABIC_LETTER.search(w.headline + w.body):
            problems.append("Write in English only, with no Arabic letters.")
        digits = chat_digits(f"{w.headline} {w.body}")
        if digits:
            problems.append(f"Spell these names in English letters, with no digits for Arabic "
                            f"letters: {', '.join(digits)}")  # fmt: skip
    return problems
