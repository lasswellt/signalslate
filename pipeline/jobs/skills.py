"""
Deterministic skill extraction from job text, against the curated list in data/skills.json.

A fixed list with aliases (not an LLM call) keeps the result free, repeatable and comparable across
postings, so a saved search can filter on canonical names.
"""
import json
import re
from functools import lru_cache
from pathlib import Path
from typing import Iterable

_SKILLS_PATH = Path(__file__).parent / "data" / "skills.json"

# Names too short to match on their own: "go" and "r" are everyday text, so they need context.
_CONTEXT_NAMES = frozenset({"C", "Go", "R"})
# Terms that are also ordinary words in lower case ("excel at", "the rest of"), so casing matters.
_EXACT_CASE = frozenset({
    "Chef", "Excel", "Express", "Puppet", "REST", "SAFe", "Spring", "Swift",
})

# "+", "#" and dotted suffixes are part of a skill's name, so plain \b would let "C" match "C++"
# and "js" match "Node.js". A sentence-ending period is still a boundary.
_START = r"(?<![A-Za-z0-9_])(?<![A-Za-z0-9_]\.)"
_END = r"(?![A-Za-z0-9_+#])(?!\.[A-Za-z0-9])"

# Posting text comes from job boards with no length limit; skills are named well before this.
_MAX_TEXT = 100_000
# How far back a list marker is looked for. Scanning the whole prefix per hit is quadratic.
_BEFORE_WINDOW = 64

# What may sit on either side of a short name for it to read as an item in a skill list.
_LIST_BEFORE = re.compile(
    r"(?:^|[\n,/(;:|\u2022]|(?:^|\n)[ \t]*[-*]|\b(?i:and|or|in|with|using))[ \t]*\Z"
)
_LIST_AFTER = re.compile(r"[ \t]*(?:\Z|[\n\r,/);|]|\.(?!\w)|(?:and|or)\b)")
# A following noun that names a language is enough by itself ("Go developer").
_LANGUAGE_AFTER = re.compile(r"[ \t]+(?i:programming|language|developer)\b")


def _pattern(term: str) -> re.Pattern:
    """A boundary-aware pattern for one term; spaces in a phrase match any run of whitespace."""
    body = r"\s+".join(re.escape(word) for word in term.split())
    flags = 0 if term in _EXACT_CASE else re.IGNORECASE
    return re.compile(_START + body + _END, flags)


@lru_cache(maxsize=1)
def _catalog() -> tuple[dict[str, str], list[tuple[str, re.Pattern]]]:
    """(lower-cased term -> canonical name, (canonical name, pattern) pairs), loaded once."""
    canonical: dict[str, str] = {}
    patterns: list[tuple[str, re.Pattern]] = []
    for skill in json.loads(_SKILLS_PATH.read_text(encoding="utf-8")):
        name = skill["name"]
        for term in [name, *skill["aliases"]]:
            canonical[term.lower()] = name
            if term not in _CONTEXT_NAMES:
                patterns.append((name, _pattern(term)))
    return canonical, patterns


def _short_name_in_context(name: str, text: str) -> bool:
    """True when the capitalized short name appears as a list item or next to a language noun."""
    # "-" and "&" rule out "Go-to-market", "No-Go", "C-level" and "R&D".
    for match in re.finditer(_START + r"(?<![-&])" + name + _END + r"(?![-&'])", text):
        if _LANGUAGE_AFTER.match(text, match.end()):
            return True
        # pos/endpos rather than slices: no copying, and "^" still means the real start of text.
        start = match.start()
        if (_LIST_BEFORE.search(text, max(0, start - _BEFORE_WINDOW), start)
                and _LIST_AFTER.match(text, match.end())):
            return True
    return False


def extract_skills(text: str, extra: Iterable[str] = ()) -> list[str]:
    """
    Finds the skills a piece of job text mentions.

    Args:
        text: Free text such as a posting title plus description.
        extra: Additional phrases to look for, e.g. a saved search's own skills. One that is a
            known name or alias is reported under its canonical name, any other as given.

    Returns:
        Canonical skill names, sorted and deduped. Only the first 100,000 characters are read.
    """
    if not text:
        return []
    text = text[:_MAX_TEXT]
    canonical, patterns = _catalog()
    found = {name for name, pattern in patterns if pattern.search(text)}
    found.update(name for name in _CONTEXT_NAMES if _short_name_in_context(name, text))
    for phrase in extra:
        phrase = phrase.strip()
        # Known terms are already covered above, including their context rules.
        if phrase and phrase.lower() not in canonical and _pattern(phrase).search(text):
            found.add(phrase)
    return sorted(found)
