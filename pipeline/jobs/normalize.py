"""
Pure parsers that turn an ATS posting's raw markup, title and pay text into searchable fields.

Design decisions:

- Stdlib only, no I/O: these run once per posting at upsert time, so they must be cheap and
  testable without fixtures.
- Unknown beats wrong. Search filters treat None as "unknown" and keep the posting, whereas a
  guessed seniority or salary would silently hide jobs from the owner.
"""
import html
import re
from dataclasses import dataclass
from html.parser import HTMLParser
from typing import Optional

_PARAGRAPH_TAGS = frozenset({
    "p", "div", "section", "article", "header", "footer", "blockquote", "table", "ul", "ol",
    "h1", "h2", "h3", "h4", "h5", "h6", "hr",
})
# Boards put no limit on either field, and parsing cost must not follow their size.
_MAX_DESCRIPTION = 100_000
_MAX_TITLE = 500
_SKIPPED_TAGS = frozenset({"script", "style"})
# Only real tag names count as markup, so plain text such as "a <b and c>" keeps its line breaks.
_TAG = re.compile(
    r"</?(?:p|div|br|hr|ul|ol|li|h[1-6]|span|strong|b|em|i|u|a|table|thead|tbody|tr|td|th|"
    r"section|article|header|footer|blockquote|script|style|font|img|pre|code)(?=[\s/>])[^<>]*>",
    re.IGNORECASE,
)


class _TextExtractor(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self._skip_depth = 0

    def handle_starttag(self, tag, attrs):
        if tag in _SKIPPED_TAGS:
            self._skip_depth += 1
        elif tag == "li":
            self.parts.append("\n- ")
        elif tag in ("br", "tr"):
            self.parts.append("\n")
        elif tag in _PARAGRAPH_TAGS:
            self.parts.append("\n\n")

    def handle_endtag(self, tag):
        if tag in _SKIPPED_TAGS:
            self._skip_depth = max(0, self._skip_depth - 1)
        elif tag in _PARAGRAPH_TAGS:
            self.parts.append("\n\n")

    def handle_data(self, data):
        if not self._skip_depth:
            # Source newlines are cosmetic in HTML; only tags create breaks.
            self.parts.append(re.sub(r"\s+", " ", data))


def _tidy(text: str) -> str:
    """Trims each line, collapses runs of blank lines and rejoins bullets split from their text."""
    text = "\n".join(re.sub(r"[^\S\n]+", " ", line).strip() for line in text.split("\n"))
    # <li><p>text</p></li> would otherwise leave the bullet on a line of its own.
    text = re.sub(r"(?m)^-\n+(?=[^\n-])", "- ", text)
    return re.sub(r"\n{3,}", "\n\n", text).strip()


def _parse_markup(markup: str) -> str:
    parser = _TextExtractor()
    parser.feed(markup)
    parser.close()
    return "".join(parser.parts)


def html_to_text(value: Optional[str]) -> str:
    """
    A posting description as readable plain text.

    Args:
        value: HTML, entity-escaped HTML (Greenhouse) or already-plain text.

    Returns:
        Text with paragraph breaks kept, list items as "- " lines and script/style removed; ""
        for empty input. At most 100,000 characters.
    """
    if not value:
        return ""
    text = html.unescape(value)
    if not _TAG.search(text):
        if not _TAG.search(html.unescape(text)):
            return _tidy(text)[:_MAX_DESCRIPTION]
        text = html.unescape(text)  # doubly escaped markup
    text = _parse_markup(text)
    if _TAG.search(text):
        # Doubly escaped input surfaces its tags only after the first parse.
        text = _parse_markup(text)
    return _tidy(text)[:_MAX_DESCRIPTION]


# First match wins, so the order settles titles that carry two levels ("Associate Director",
# "Senior Product Manager", "Product Manager Intern").
_SENIORITY_PATTERNS = tuple(
    (level, re.compile(pattern, re.IGNORECASE))
    for level, pattern in (
        ("intern", r"\b(?:intern|internship|co-op)\b"),
        ("vp", r"\b(?:vp|svp|evp|avp|vice[\s-]+president)\b"),
        ("executive", r"\b(?:ceo|cto|cfo|coo|cmo|cio|ciso|cpo|president|chief\b.*\bofficer)\b"),
        ("director", r"\b(?:director|head of)\b"),
        ("principal", r"\bprincipal\b"),
        ("staff", r"\bstaff\b"),
        ("junior", r"\b(?:junior|jr|entry[\s-]level|associate|new[\s-]grad(?:uate)?)\b"),
        ("manager", r"\bmanager\b"),
        ("senior", r"\b(?:senior|sr|iii)\b"),
        ("mid", r"\b(?:mid[\s-]?level|intermediate|ii)\b"),
    )
)
# Phrases that name a level belonging to someone else, or use a level word in another sense.
_SENIORITY_NOISE = re.compile(
    r"\bchief of staff\b|\b(?:member of (?:the )?)?technical staff\b|"
    r"\b(?:assistant|advisor|partner) (?:to|for)\b.*",
    re.IGNORECASE,
)


def parse_seniority(title: Optional[str]) -> Optional[str]:
    """
    The seniority level a job title states.

    Args:
        title: The posting's title.

    Returns:
        "intern", "junior", "mid", "senior", "staff", "principal", "manager", "director", "vp",
        "executive", or None when the title states no level.
    """
    title = " ".join((title or "").split())[:_MAX_TITLE]
    cleaned = _SENIORITY_NOISE.sub(" ", title)
    for level, pattern in _SENIORITY_PATTERNS:
        if pattern.search(cleaned):
            return level
    return None


@dataclass(frozen=True)
class ParsedSalary:
    """Annualized pay bounds; period records how the posting quoted them. All None when unsure."""
    salary_min: Optional[int] = None
    salary_max: Optional[int] = None
    currency: Optional[str] = None
    period: Optional[str] = None  # "hour" | "month" | "year"


_PERIODS_PER_YEAR = {"hour": 2080, "month": 12, "year": 1}
# Outside this window an annualized figure is more likely a stipend, budget or funding round.
_MIN_ANNUAL = 10_000
_MAX_ANNUAL = 2_000_000

_CURRENCIES = {
    "$": "USD", "us$": "USD", "usd": "USD", "ca$": "CAD", "c$": "CAD", "cad": "CAD",
    "£": "GBP", "gbp": "GBP", "€": "EUR", "eur": "EUR",
}


def _amount(side: str) -> str:
    # The lookbehind rejects other dollars (A$, HK$, NZ$): reading them as USD would be a guess.
    return (
        rf"(?:(?<![A-Za-z])(?P<pre{side}>US\$|CA\$|C\$|\$|£|€|(?:USD|CAD|GBP|EUR)\b)\s*)?"
        rf"(?<![\d.,])(?P<num{side}>\d{{1,3}}(?:[.,]\d{{3}})+|\d+)(?P<dec{side}>\.\d{{1,2}})?"
        rf"(?!\d)(?P<k{side}>\s?k\b)?"
        rf"(?:\s*(?P<post{side}>€|(?:USD|CAD|GBP|EUR)\b))?"
    )


_PERIOD_WORD = r"(?:hour|hr|month|mo|year|yr|annum|week|wk|day)"
_PERIOD_AFTER = (
    rf"(?:\s*(?:gross\s+)?(?:(?:/|per\b|an?\b|each\b)\s*(?P<unit>{_PERIOD_WORD})\b|"
    r"(?P<adverb>hourly|monthly|yearly|annually|annual|weekly|daily|p\.a\.)))?"
)
_SALARY = re.compile(
    _amount("1")
    + rf"(?:(?:\s*/\s*{_PERIOD_WORD})?\s*(?:-|–|—|\bto\b)\s*{_amount('2')})?"
    # A trailing magnitude or percent sign means this is not pay ("$50M", "$2 billion").
    + r"(?P<magnitude>\s?(?:[mb]\b|mm\b|bn\b|million|billion|%))?"
    + _PERIOD_AFTER,
    re.IGNORECASE,
)
_PERIOD_BEFORE = re.compile(
    r"\b(hourly|monthly|yearly|annual)\s+(?:base\s+)?(?:salary|rate|pay|wage|compensation)"
    r"[^.\d]{0,30}$",
    re.IGNORECASE,
)
_PAY_CONTEXT = re.compile(
    r"\b(?:salary|base pay|pay|compensation|wage|rate|ote)\b[^.\d]{0,30}$", re.IGNORECASE
)
# The noun must directly modify the amount ("$10,000 signing bonus"). Across punctuation, a line
# break or "plus" it starts a separate item ("$150,000 + bonus") and says nothing about the amount.
_NOT_PAY = re.compile(
    r"^[^\S\n]*(?:(?!plus\b)\w+(?:-\w+)*[^\S\n]+)?"
    r"(?:bonus|stipend|budget|funding|revenue|arr|reimbursement|allowance|raised)\b",
    re.IGNORECASE,
)
_NOT_PAY_BEFORE = re.compile(
    r"\b(?:bonus|stipend|budget|raised|funding|revenue|reimbursement|allowance)\b[^.\d]{0,20}$",
    re.IGNORECASE,
)
_FOREIGN_CODE_AFTER = re.compile(r"^\s*(?:AUD|NZD|HKD|SGD|MXN)\b", re.IGNORECASE)
_PERIOD_NAMES = {
    "hour": "hour", "hr": "hour", "hourly": "hour",
    "month": "month", "mo": "month", "monthly": "month",
    "year": "year", "yr": "year", "annum": "year", "yearly": "year", "annually": "year",
    "annual": "year", "p.a.": "year",
}


def _value(match: re.Match, side: str) -> float:
    number = float(re.sub(r"[.,]", "", match[f"num{side}"]) + (match[f"dec{side}"] or ""))
    return number * 1000 if match[f"k{side}"] else number


def _read_salary(text: str, match: re.Match) -> Optional[ParsedSalary]:
    """One regex hit as a salary, or None when it is not clearly pay."""
    is_range = match["num2"] is not None
    sides = ("1", "2") if is_range else ("1",)
    currencies = {
        _CURRENCIES[match[f"{part}{side}"].lower()]
        for side in sides
        for part in ("pre", "post")
        if match[f"{part}{side}"]
    }
    # "$120k CAD" is Canadian: a bare dollar sign yields to an explicit code.
    if currencies == {"USD", "CAD"} and "$" in (match["pre1"], match["pre2"] if is_range else None):
        currencies = {"CAD"}
    if len(currencies) != 1 or match["magnitude"]:
        return None

    before = text[max(0, match.start() - 60):match.start()]
    after = text[match.end():]
    if _NOT_PAY_BEFORE.search(before) or _FOREIGN_CODE_AFTER.search(after):
        return None

    values = [_value(match, side) for side in sides]
    # "120-150k": the suffix covers both ends.
    if is_range and match["k2"] and not match["k1"] and values[0] < 1000:
        values[0] *= 1000

    stated = match["unit"] or match["adverb"]
    if not stated:
        earlier = _PERIOD_BEFORE.search(before)
        stated = earlier[1] if earlier else None
    # The noun right after the figure says what it is: "$12,000 annual learning stipend" and
    # "$10,000 - $20,000 signing bonus" are perks. _NOT_PAY only looks at a directly attached noun,
    # so "$120K - $150K • Offers Bonus" and "... per year. Annual bonus eligible." stay pay.
    if _NOT_PAY.search(after):
        return None
    if stated:
        period = _PERIOD_NAMES.get(stated.lower())  # weekly/daily are unsupported, not yearly
        if period is None:
            return None
    elif min(values) >= _MIN_ANNUAL:
        # A lone figure with no period needs to be the whole text or be introduced as pay.
        if not is_range and match[0].strip() != text.strip() and not _PAY_CONTEXT.search(before):
            return None
        period = "year"
    else:
        return None

    annual = [round(value * _PERIODS_PER_YEAR[period]) for value in values]
    low, high = annual[0], annual[-1]
    if not _MIN_ANNUAL <= low <= high <= _MAX_ANNUAL:
        return None
    return ParsedSalary(low, high, currencies.pop(), period)


def parse_salary(text: Optional[str]) -> ParsedSalary:
    """
    The pay a posting states, annualized.

    Args:
        text: Compensation text or a plain-text description.

    Returns:
        ParsedSalary with integer yearly bounds (equal for a single figure), currency and the
        quoted period. Every field is None when there is no recognized currency, the amount does
        not look like pay, or the text states conflicting figures (e.g. per-region ranges).
    """
    if not text:
        return ParsedSalary()
    found = {
        salary
        for match in _SALARY.finditer(text)
        if (salary := _read_salary(text, match)) is not None
    }
    return found.pop() if len(found) == 1 else ParsedSalary()
