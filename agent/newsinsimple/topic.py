"""Topic filter: keep only items that match a sector's keep_keywords and none of its drop_keywords.

Keyword rules (the same for every sector, see agent/sectors/_template/sector.yaml):
- A keyword matches whole words, case ignored. Spaces match any run of spaces. A digit right
  after a word still counts as a word end ("Windows" matches "Windows11").
- English keywords also match their plural (s / es): "bank" matches "banks".
- Each word of an Arabic keyword may have the prefixes و ف ب ل ك ال in front: "أسواق مالية"
  matches "والأسواق المالية". Hamza forms, ة/ه and ى/ي count as the same letter; diacritics
  are ignored.
- End a keyword with * to match any word that starts with it: "مصرف*" matches "المصرفية".
- Start a keyword with re: to give a raw regular expression instead.

keep_keywords are checked against the title and summary. drop_keywords are checked against the
title only, so a passing mention in a summary does not throw away a real story.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass

from newsinsimple.sector import Keywords, Sector

AR_DIACRITICS = re.compile(r"[ؐ-ًؚ-ٰٟـ]")
AR_LETTERS = str.maketrans(
    {"أ": "ا", "إ": "ا", "آ": "ا", "ٱ": "ا", "ى": "ي", "ة": "ه", "ؤ": "و", "ئ": "ي"}
)
_ARABIC = re.compile(r"[؀-ۿ]")
_AR_PREFIX = r"(?:[وفبلك]{0,2}(?:ال)?)"
_NO_LETTER_BEFORE = r"(?<![^\W\d_])"  # start of text, or after a space, digit or punctuation
_NO_LETTER_AFTER = r"(?![^\W\d_])"

DROP_REASON = "matches a drop keyword"
KEEP_REASON = "no keep keyword"


def fold_arabic(text: str) -> str:
    """Remove Arabic diacritics and tatweel, and unify letters that are often swapped."""
    return AR_DIACRITICS.sub("", text).translate(AR_LETTERS)


def keyword_pattern(keyword: str, plurals: bool = True) -> str:
    """Regex source for one keyword (see the module docstring for the rules). plurals=False:
    an English word does not also match with -s/-es ("new" must not match "news")."""
    if keyword.startswith("re:"):
        return keyword[3:]
    prefix_only = keyword.endswith("*")
    words = [re.escape(w) for w in fold_arabic(keyword.rstrip("*")).split()]
    if _ARABIC.search(keyword):
        body = _AR_PREFIX + rf"\s+{_AR_PREFIX}".join(words)
        end = "" if prefix_only else _NO_LETTER_AFTER
    else:
        body = r"\s+".join(words)
        plural = r"(?:s|es)?" if plurals else ""
        end = "" if prefix_only else rf"{plural}{_NO_LETTER_AFTER}"
    return f"{_NO_LETTER_BEFORE}{body}{end}"


def compile_keywords(keywords: Iterable[str], plurals: bool = True) -> re.Pattern[str] | None:
    """One pattern for the keywords; match it against fold_arabic(text)."""
    parts = [f"(?:{keyword_pattern(k, plurals)})" for k in keywords if k.strip()]
    return re.compile("|".join(parts), re.IGNORECASE) if parts else None


@dataclass(frozen=True)
class TopicFilter:
    keep: re.Pattern[str] | None
    drop: re.Pattern[str] | None

    @classmethod
    def from_keywords(cls, keep: Keywords, drop: Keywords) -> TopicFilter:
        return cls(compile_keywords(keep.all), compile_keywords(drop.all))

    @classmethod
    def for_sector(cls, sector: Sector) -> TopicFilter:
        return cls.from_keywords(sector.keep_keywords, sector.drop_keywords)

    def reason(self, title: str, summary: str = "") -> str | None:
        """Why an item is dropped, or None when it passes."""
        if self.drop and self.drop.search(fold_arabic(title)):
            return DROP_REASON
        if self.keep and not self.keep.search(fold_arabic(f"{title} {summary}")):
            return KEEP_REASON
        return None

    def matched_drop(self, title: str) -> str | None:
        """The title text a drop keyword matched (for reports)."""
        m = self.drop.search(fold_arabic(title)) if self.drop else None
        return m.group(0).strip() if m else None
