"""Volume, issue, pages and year of a citation, read from its end.

Citation styles agree on one thing: the place of the article closes the entry.
They differ in its order, punctuation and labels::

    , vol. 32, no. 1, 1983, pp. 20-23.      MLA
     32, no. 1 (1983): 20-23.               Chicago
    , 11(1), pp. 119-123.                   Harvard
     215, 403-410 (1990).                   Nature

So the end is taken apart token by token from the right, each token by its
label or shape, until something is left that is no part of a place: the
journal name. This module performs no I/O.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

MONTH = (
    r"(?i:Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|June?|July?|Aug(?:ust)?|"
    r"Sep(?:t(?:ember)?)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?|Spring|Summer|Autumn|Fall|Winter)\.?"
)
_MONTH_AND_DAY = rf"{MONTH}(?:\s+\d{{1,2}})?"
# What may follow the year in NLM style: ``Feb 5``, ``Nov-Dec``, ``Dec 2-16`` and ``Feb 26-Mar 4``.
MONTHS_AND_DAYS = rf"\s+{_MONTH_AND_DAY}(?:\s*[-–/]\s*(?:{_MONTH_AND_DAY}|\d{{1,2}}(?!\d)))?"

# "S62", "12A", "305ra145", "05LT01", "E4AC" and "2333794X19848869", and the number of a preprint, "2024.12.11.628068" or
# "arXiv:2303.03793"; ``781.e1`` and ``710523p1`` count on inside one article, ``v2`` is the version of a preprint.
ARXIV = r"(?i:arxiv):\s?(?:[a-z-]+(?:\.[A-Z]{2})?/)?\d{4}\.?\d{3,5}"
PAGE = rf"(?:20\d\d\.\d\d\.\d\d\.\d+|{ARXIV}|[A-Z]\d[A-Z]{{2}}(?!\w)|[A-Za-z]{{0,4}}\d+(?:(?:ra|X|[A-Z]{{2}})\d+|[A-Za-z]?))"
_COUNTED_PAGE = rf"{PAGE}(?:(?:\.e|(?<=\dp)|(?<=\d)v)\d+)?"
PAGE_RANGE = rf"{_COUNTED_PAGE}(?:\s*[-–—]\s*{_COUNTED_PAGE})?"

# The hyphens that word processors and typesetters print for "-"; the dashes – and — are read as they are.
_HYPHENS = str.maketrans(dict.fromkeys("‐‑‒―−﹣－", "-"))

_FIRST_PAGE_RE = re.compile(rf"\s*({PAGE})")
_PAGE_SPAN_RE = re.compile(r"\s*(?P<prefix>[A-Za-z]{0,4})(?P<first>\d+)[A-Za-z]?\s*[-–—]\s*[A-Za-z]{0,4}(?P<last>\d+)")
_VOLUME_SUPPLEMENT_RE = re.compile(
    r"^(?P<volume>[^\s(]+)\s*(?:\s(?P<supplement>(?:pt|part)\b.*|suppl.*)|\(\s*(?P<issue>[^()]+)\))$", re.IGNORECASE
)
# ``discussion 326-7``, ``author reply 713-4``
_PAGES_LABEL_RE = re.compile(r"^\s*(?:[^\W\d_]{3,}\s+)+")
_ISSUE_PART_RE = re.compile(r"\d+|[^\W\d_]+")
_SUPPLEMENT_WORDS = frozenset({"s", "sup", "supp", "suppl", "supplement"})
# Nucleic Acids Research prints ``D1`` and ``W1`` where PubMed has "Database issue" and "Web Server issue".
_NAMED_ISSUE_RE = re.compile(r"\b([dw])(?:atabase|eb server) issue\b")

# A place is short; looking no further back keeps the cost of a long entry bounded.
_PLACE_WINDOW = 160
_MAX_VOLUME_DIGITS = 4
_YEAR = r"(?:1[89]|20)\d{2}"
_START = r"(?<![\w.–—-])"
_DATE = rf"(?:(?:\d{{1,2}}\s+)?{MONTH}(?:\s*[-–/]\s*{MONTH})?\s+(?:\d{{1,2}},?\s+)?)?(?P<year>{_YEAR})(?:{MONTHS_AND_DAYS})?"
_PART = r"(?i:suppl(?:ement)?|pt|part|online|(?:spec(?:ial)?|database|web\s+server)\s+(?:no|iss(?:ue)?))\b\.?(?:\s*[\dA-Z]{1,4})?"
_NUMBER = r"[A-Za-z]?\d+[A-Za-z]?(?:[-–/](?:\d+|[A-Z](?![A-Za-z])))?"
VOLUME = rf"{_NUMBER}(?:\s+{_PART})?"
_ISSUE = rf"(?:{_PART}|[A-Za-z]{{0,2}}-?\d[^,;:()]{{0,24}})"
_COVER = r"(?i:inside (?:front|back) cover)"
_PAREN_TOKEN_RE = re.compile(r"\((?P<value>[^()]{1,40})\)$")
# ``(3)`` or ``(Suppl)``, but not the ``(Basel)`` that belongs to a journal name.
_PAREN_ISSUE_RE = re.compile(rf"[^()]*\d[^()]*|\s*(?:{_PART}|{MONTH}(?:\s*[-–/]\s*{MONTH})?)\s*")
_PAREN_DATE_RE = re.compile(
    # ``(2017, March 3)``, ``(Springer, 2024)``
    rf"\s*(?:{_DATE}|(?P<after>{_YEAR})\s*,\s*{MONTH}(?:\s+\d{{1,2}})?"
    rf"|(?!Suppl|Spec|P(?:ar)?t\b|No\b)[^\W\d_a-z][^\d()]*,\s*(?P<published>{_YEAR}))\s*"
)
# ``GeNeDis 2022 (eds Vlamos, P.) 485–489``
_PAREN_EDITORS_RE = re.compile(r"\s*eds?\.?\s")
# ``(pp. 538-546)``, ``(Vol. 345, pp. 173-224)`` and ``(S. 5-10)``: the brackets hold pages, and no issue.
_BRACKETED_PAGES_RE = re.compile(rf"(?:.*[\s,])?(?:(?i:pp?|pages?)\b\.?\s*{PAGE_RANGE}|S\.\s*\d+\s*[-–—]\s*\d+)\s*")
_LABELLED_TOKENS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "pages",
        re.compile(
            rf"{_START}(?:(?i:pp?|pages?|pgs?|art(?:icle)?(?:\s+(?:no|number|id))?)\b\.?|S\.)"
            rf"\s*(?P<value>(?:{PAGE_RANGE}|[ivxlc]+(?:\s*[-–—]\s*[ivxlc]+)?)(?:\s*,\s*(?:\d+|[ivxlc]+|{_COVER}))*)$"
        ),
    ),
    (
        "issue",
        re.compile(
            rf"{_START}(?<!(?i:spec) )(?i:n\.?\s?º|(?:nos?|nr?|issues?|iss|number)\b)[.°]?\s*(?!Am\s)(?P<value>{_ISSUE})$"
        ),
    ),
    # "The Journal of bone and joint surgery. American volume" is a name.
    ("volume", re.compile(rf"{_START}(?<!American )(?<!British )(?i:v(?:ol(?:ume)?)?|bd)\b\.?\s*(?P<value>{VOLUME})$")),
)
# The MLA text behind PubMed's Cite button: ``vol. 14,3``, ``vol. 30,Suppl 1``, ``vol. 93,5 Pt 1``, and
# ``Vrachebnoe delo ,1`` without a volume.
_MLA_ISSUE = rf"(?:{_PART}|{_NUMBER})(?:\s+{_PART})*"
_VOLUME_AND_ISSUE_RE = re.compile(
    rf"{_START}vol\.\s(?P<volume>{VOLUME}),(?P<issue>{_MLA_ISSUE})$|(?<=\s),(?P<alone>{_MLA_ISSUE})$"
)
# Behind a colon a lone year is a page.
_DATE_TOKEN_RE = re.compile(rf"{_START}(?!(?:(?<=:)|(?<=:\s))\d{{4}}$){_DATE}$")
_VOLUME_PART_RE = re.compile(rf"{_START}(?P<value>{_NUMBER}\s+{_PART})$")
_BARE_TOKEN_RE = re.compile(rf"{_START}(?P<value>{_NUMBER}|{PAGE_RANGE})$")
_SEPARATORS = " \t.,;:"
#: A year with its month and day, the end of a period behind it, and the brackets around it.
DATE_RE = re.compile(
    rf"[(\[]?\s*(?<![\w–—-])(?<!\d\.){_DATE.replace('(?P<year>' + _YEAR + ')', '(?P<year>' + _YEAR + ')[a-z]?')}"
    rf"(?:\s*[-–/]\s*{_YEAR}(?:{MONTHS_AND_DAYS})?(?=\s*;))?(?![\w])(?!\s*[-–—]\s*\d)\s*[)\]]?"
)


@dataclass(frozen=True, slots=True)
class Locator:
    """Volume / issue / page tokens read from a citation tail."""

    volume: str = ""
    issue: str = ""
    first_page: str = ""
    last_page: str = ""


@dataclass(frozen=True, slots=True)
class Place:
    """The place that closes a citation.

    Attributes:
        start: Where it begins; the journal name ends before it.
        locator: Its volume, issue and pages.
        year: The year printed among them, or ``""``.
        labelled: Whether a word such as ``vol.`` or ``pp.`` marks a part, so that the numbers cannot be title text.
    """

    start: int
    locator: Locator
    year: str = ""
    labelled: bool = False

    @property
    def found(self) -> bool:
        return bool(self.locator.volume or self.locator.issue or self.locator.first_page)


def plain_hyphens(text: str) -> str:
    """Write every kind of hyphen as "-": ``1962‑1964`` with a non-breaking one looks the same and means the same."""
    return text.translate(_HYPHENS)


def first_page_token(pages: object) -> str:
    """Return the first page / article number of a pages string (``1338-44`` -> ``1338``)."""
    match = _FIRST_PAGE_RE.match(str(pages or ""))
    return match.group(1) if match else ""


def last_page_token(pages: object) -> str:
    """Return the last page in full (``1368-77`` -> ``1377``, ``e310-8`` -> ``e318``), or ``""`` for one page."""
    match = _PAGE_SPAN_RE.match(str(pages or ""))
    if match is None:
        return ""
    first, last = match.group("first"), match.group("last")
    return match.group("prefix") + first[: max(0, len(first) - len(last))] + last


def page_parts(pages: object) -> list[tuple[str, str, str]]:
    """The parts of ``323-6; discussion 326-7`` and ``627-640.e5``, each with its first and its last page.

    An article that is printed in several parts may be said to end with any of them.
    """
    parts = [_PAGES_LABEL_RE.sub("", part) for part in re.split(r"[,;]|\.(?=e\d)", str(pages or ""))]
    return [(part, first := first_page_token(part), last_page_token(part) or first) for part in parts]


def issue_key(value: object) -> tuple[str, ...]:
    """Normalize an issue label: ``Suppl 1``, ``1 Suppl`` and ``S1`` are the same issue, and so are ``Pt 3`` and ``3``."""
    label = _NAMED_ISSUE_RE.sub(lambda name: f"{name[1]}1", str(value or "").casefold())
    parts = _ISSUE_PART_RE.findall(label)
    if len(parts) == 2 and parts[0] in {"pt", "part", "iss"}:
        del parts[0]
    return tuple(sorted("suppl" if part in _SUPPLEMENT_WORDS else part.lstrip("0") or "0" for part in parts))


def split_supplement(volume: str, issue: str) -> tuple[str, str]:
    """Move a supplement or part written with the volume (``41 Suppl 1``, ``77 ( Pt 3)``) to the issue.

    PubMed often gives it in both places: volume ``33 Suppl 1``, issue ``Suppl 1``.
    """
    volume = volume.removeprefix("Volume ")
    match = _VOLUME_SUPPLEMENT_RE.match(volume)
    if match is None:
        return volume, issue
    supplement = match["supplement"] or match["issue"]
    same = issue_key(supplement) == issue_key(issue)
    return match["volume"], issue if same else f"{issue} {supplement}".strip()


def locator_from_tokens(volume: str, issue: str, pages: str) -> Locator:
    """Normalize the three tokens of a place."""
    volume, issue = split_supplement(volume.strip(" .;"), issue.strip(" .;"))
    return Locator(volume, issue, first_page_token(pages), last_page_token(pages))


def read_place(text: str, *, year_known: bool = False) -> Place:
    """Read the place at the end of *text*, whatever its style.

    ``year_known`` says that the entry gives its year elsewhere, so that a
    number such as 1983 here is a page or a volume.
    """
    offset = max(0, len(text) - _PLACE_WINDOW)
    rest = text[offset:]
    parts: dict[str, str] = {}
    labelled = False
    while True:
        rest = rest.rstrip(_SEPARATORS)
        if (bracket := _PAREN_TOKEN_RE.search(rest)) and _BRACKETED_PAGES_RE.fullmatch(bracket["value"]):
            rest = f"{rest[: bracket.start()]} {bracket['value']}"
        token = _last_token(rest, parts, year_known=year_known)
        if token is None:
            break
        kind, value, start, has_label = token
        if kind == "volume" and "volume" in parts:
            # "32, 1, 20-23": what looked like the volume was the issue.
            parts["issue"] = parts["volume"]
        parts[kind] = value
        labelled = labelled or has_label
        rest = rest[:start]
    volume, pages = parts.get("volume", ""), parts.get("pages", "")
    if (
        pages
        and not volume
        and "issue" not in parts
        and not labelled
        and pages.isdecimal()
        and len(pages) <= _MAX_VOLUME_DIGITS
    ):
        # One lone number after a journal is its volume; a longer one is an article number.
        volume, pages = pages, ""
    return Place(
        offset + len(rest), locator_from_tokens(volume, parts.get("issue", ""), pages), parts.get("year", ""), labelled
    )


def _last_token(text: str, parts: dict[str, str], *, year_known: bool) -> tuple[str, str, int, bool] | None:
    """The kind, value and start of the last token of *text*, or ``None`` when it is no part of a place."""
    if match := _PAREN_TOKEN_RE.search(text):
        date = _PAREN_DATE_RE.fullmatch(match["value"])
        if date and "year" not in parts and not year_known:
            return "year", date["year"] or date["after"] or date["published"], match.start(), False
        if _PAREN_EDITORS_RE.match(match["value"]):
            return None
        # Right behind a number it is the issue, whatever it is called: ``12(Suppl Nature)``.
        before = text[: match.start()]
        behind_number = (before.rstrip() if "pages" in parts else before)[-1:].isdigit()
        if parts.keys().isdisjoint({"issue", "volume"}) and (
            behind_number or _PAREN_ISSUE_RE.fullmatch(match["value"])
        ):
            return "issue", match["value"], match.start(), False
        return None
    if "volume" not in parts and "issue" not in parts and (match := _VOLUME_AND_ISSUE_RE.search(text)):
        if match["alone"]:
            return "issue", match["alone"], match.start(), False
        # ``vol. 6 Suppl 3,Suppl 3``: the supplement stands in both fields.
        volume = match["volume"].removesuffix(f" {match['issue']}")
        return "volume", f"{volume}({match['issue']})", match.start(), True
    for kind, pattern in _LABELLED_TOKENS:
        if kind not in parts and (match := pattern.search(text)):
            return kind, match["value"], match.start(), True
    if "year" not in parts and not year_known and (match := _DATE_TOKEN_RE.search(text)):
        return "year", match["year"], match.start(), False
    if "volume" not in parts and (match := _VOLUME_PART_RE.search(text)):
        return "volume", match["value"], match.start(), False
    if (match := _BARE_TOKEN_RE.search(text)) is None:
        return None
    if "volume" in parts:
        listed = "pages" in parts and "issue" not in parts and parts["volume"].isdecimal()
        return ("volume", match["value"], match.start(), False) if listed and match["value"].isdecimal() else None
    # Pages close a place, so a number to the left of the pages or of an issue is the volume.
    kind = "volume" if "pages" in parts or "issue" in parts else "pages"
    return kind, match["value"], match.start(), False
