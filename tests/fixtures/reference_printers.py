"""How publishers print one PubMed record as a reference.

The styles are the ones a real list comes in besides those of PubMed's Cite button (NLM, AMA, APA, MLA), which are
frozen as NCBI prints them. Each function of ``PRINTERS`` takes the fields of a :class:`Printed` record.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from pubmed_search.application.reference_verification.locators import last_page_token

if TYPE_CHECKING:
    from collections.abc import Callable

_PLAIN_RANGE_RE = re.compile(r"(?P<first>[A-Za-z]*\d+)-[A-Za-z]*\d+")


@dataclass(frozen=True)
class Printed:
    """The fields of a record in the forms that the styles need."""

    names: list[tuple[str, str, str]]
    title: str
    journal: str
    abbreviation: str
    dotted_journal: str
    year: str
    volume: str
    issue: str
    pages: str
    doi: str

    @property
    def sentence(self) -> str:
        return self.title if self.title[-1:] in "?!" else f"{self.title}."

    @property
    def bracketed_issue(self) -> str:
        return f"({self.issue})" if self.issue else ""

    @property
    def link(self) -> str:
        return f" https://doi.org/{self.doi}" if self.doi else ""


def printed(record: dict[str, Any]) -> Printed | None:
    """The fields of a record, or ``None`` when it is no article by persons at a place in a volume."""
    people = record["authors_full"]
    pages = record["pages"] or record.get("article_number", "")
    if not (people and record["volume"] and pages) or not all(
        author.get("last_name") and author.get("initials") for author in people
    ):
        return None
    if record["title"].startswith("["):
        return None
    span = _PLAIN_RANGE_RE.fullmatch(pages)
    journal = record["journal"]
    abbreviation = (record.get("journal_abbrev") or journal).rstrip(".")
    return Printed(
        names=[(author["last_name"], author["initials"], author.get("fore_name") or "") for author in people],
        title=re.sub(r"<[^>]+>", "", record["title"]).rstrip("."),
        journal=journal,
        abbreviation=abbreviation,
        dotted_journal=" ".join(word if word in journal.split() else f"{word}." for word in abbreviation.split()),
        year=record["year"],
        volume=record["volume"],
        issue=record["issue"],
        pages=f"{span['first']}–{last_page_token(pages)}" if span else pages,
        doi=record["doi"],
    )


def _dotted(initials: str, separator: str = "") -> str:
    return separator.join(f"{letter}." for letter in initials if letter.isupper())


def _plain(work: Printed, shown: int, et_al: str = ", et al") -> str:
    names = [f"{surname} {initials}" for surname, initials, _ in work.names]
    return ", ".join(names[:shown]) + (et_al if len(names) > shown else "")


def _joined(names: list[str], last: str, *, most: int, shown: int) -> str:
    """``A, B<last>C`` for up to *most* names, otherwise the first *shown* and ``et al.``."""
    if len(names) > most:
        return f"{', '.join(names[:shown])}{',' if shown > 1 else ''} et al."
    return ", ".join(names[:-1]) + last + names[-1] if len(names) > 1 else names[0]


def _surname_first(work: Printed, separator: str = "") -> list[str]:
    return [f"{surname}, {_dotted(initials, separator)}" for surname, initials, _ in work.names]


def _surname_last(work: Printed, separator: str = "") -> list[str]:
    return [f"{_dotted(initials, separator)} {surname}" for surname, initials, _ in work.names]


def _elsevier_numbered(work: Printed) -> str:
    authors = ", ".join(_surname_last(work))
    return f"{authors}, {work.title}, {work.dotted_journal} {work.volume} ({work.year}) {work.pages}" + (
        f",{work.link}." if work.doi else "."
    )


def _elsevier_harvard(work: Printed) -> str:
    authors = ", ".join(_surname_first(work))
    return f"{authors}, {work.year}. {work.sentence} {work.dotted_journal} {work.volume}, {work.pages}.{work.link}"


def _nature(work: Printed) -> str:
    authors = _joined(_surname_first(work, " "), " & ", most=5, shown=1)
    return f"{authors} {work.sentence} {work.dotted_journal} {work.volume}, {work.pages} ({work.year})."


def _cell(work: Printed) -> str:
    authors = _joined(_surname_first(work), ", and ", most=10, shown=10)
    return f"{authors} ({work.year}). {work.sentence} {work.dotted_journal} {work.volume}, {work.pages}.{work.link}"


def _frontiers(work: Printed) -> str:
    authors = _joined(_surname_first(work, " "), ", and ", most=6, shown=6)
    doi = f" doi: {work.doi}" if work.doi else ""
    return f"{authors} ({work.year}). {work.sentence} {work.dotted_journal} {work.volume}:{work.pages}.{doi}"


def _springer(work: Printed) -> str:
    place = f"{work.abbreviation} {work.volume}{work.bracketed_issue}:{work.pages}"
    return f"{_plain(work, 3)} ({work.year}) {work.sentence} {place}.{work.link}"


def _bmj(work: Printed) -> str:
    doi = f" doi:{work.doi}" if work.doi else ""
    return f"{_plain(work, 3)}. {work.sentence} {work.abbreviation} {work.year};{work.volume}:{work.pages.split('–')[0]}.{doi}"


def _lancet(work: Printed) -> str:
    place = f"{work.abbreviation} {work.year}; {work.volume}: {work.pages}"
    return f"{_plain(work, 3)}. {work.sentence} {place}."


def _plos(work: Printed) -> str:
    place = f"{work.abbreviation}. {work.year};{work.volume}: {work.pages}"
    return f"{_plain(work, 6)}. {work.sentence} {place}.{f' doi:{work.doi}' if work.doi else ''}"


def _asm(work: Printed) -> str:
    return f"{_plain(work, 10)}. {work.year}. {work.sentence} {work.dotted_journal} {work.volume}:{work.pages}."


def _mdpi(work: Printed) -> str:
    names = _surname_first(work)
    authors = "; ".join(names[:10]) + ("; et al." if len(names) > 10 else "")
    place = f"{work.dotted_journal} {work.year}, {work.volume}, {work.pages}"
    return f"{authors} {work.sentence} {place}. [CrossRef] [PubMed]"


def _harvard(work: Printed) -> str:
    authors = _joined(_surname_first(work), " and ", most=3, shown=1)
    place = f"{work.journal}, {work.volume}{work.bracketed_issue}, pp. {work.pages}"
    return f"{authors} ({work.year}) ‘{work.title}’, {place}.{f' doi: {work.doi}.' if work.doi else ''}"


def _ieee(work: Printed) -> str:
    authors = _joined(_surname_last(work, " "), " and " if len(work.names) == 2 else ", and ", most=6, shown=1)
    issue = f"no. {work.issue}, " if work.issue else ""
    place = f"vol. {work.volume}, {issue}pp. {work.pages}, {work.year}"
    return f"{authors}, “{work.title},” {work.dotted_journal}, {place}{f', doi: {work.doi}' if work.doi else ''}."


def _written_out(work: Printed) -> str:
    names = [f"{work.names[0][0]}, {work.names[0][2]}", *(f"{fore} {surname}" for surname, _, fore in work.names[1:])]
    authors = _joined(names, ", and ", most=10, shown=7)
    return authors if authors.endswith(".") else f"{authors}."


def _chicago_author_date(work: Printed) -> str:
    issue = f" ({work.issue})" if work.issue else ""
    return f"{_written_out(work)} {work.year}. “{work.sentence}” {work.journal} {work.volume}{issue}: {work.pages}."


def _chicago_notes(work: Printed) -> str:
    issue = f", no. {work.issue}" if work.issue else ""
    return f"{_written_out(work)} “{work.sentence}” {work.journal} {work.volume}{issue} ({work.year}): {work.pages}."


def _initials_first_et_al(work: Printed, separator: str) -> str:
    """``X. Qu et al., Title``: from six authors on only the first one, with or without a comma behind the name."""
    names = _surname_last(work, " ")
    return f"{names[0]}{separator}et al." if len(names) > 5 else ", ".join(names)


def _pnas(work: Printed) -> str:
    authors = _initials_first_et_al(work, " ")
    return f"{authors}, {work.sentence} {work.dotted_journal} {work.volume}, {work.pages} ({work.year})."


def _science(work: Printed) -> str:
    link = f" doi: {work.doi}" if work.doi else ""
    return f"{_initials_first_et_al(work, ', ')}, {work.sentence} {work.dotted_journal} {work.volume}, {work.pages} ({work.year}).{link}"


def _elsevier_et_al(work: Printed) -> str:
    authors = _initials_first_et_al(work, " ")
    return f"{authors}, {work.title}, {work.dotted_journal} {work.volume} ({work.year}) {work.pages}."


def _jco(work: Printed) -> str:
    return f"{_plain(work, 3)}: {work.sentence} {work.abbreviation} {work.volume}:{work.pages}, {work.year}"


def _aps(work: Printed) -> str:
    return f"{_plain(work, 10)}. {work.sentence} {work.abbreviation} {work.volume}: {work.pages}, {work.year}."


def _royal_society(work: Printed) -> str:
    doi = f" (doi:{work.doi})" if work.doi else ""
    return f"{_plain(work, 9)}. {work.year} {work.sentence} {work.dotted_journal} {work.volume}, {work.pages}.{doi}"


def _copernicus(work: Printed) -> str:
    names = _surname_first(work, " ")
    authors = ", ".join(names[:-1]) + f", and {names[-1]}" if len(names) > 1 else names[0]
    link = f"{work.link}," if work.doi else ""
    return f"{authors}: {work.title}, {work.dotted_journal}, {work.volume}, {work.pages},{link} {work.year}."


def _rsc(work: Printed) -> str:
    """Without the title of the article."""
    names = _surname_last(work, " ")
    authors = f"{names[0]} et al." if len(names) > 8 else _joined(names, " and ", most=8, shown=8)
    return f"{authors}, {work.dotted_journal}, {work.year}, {work.volume}, {work.pages}."


def _iucr(work: Printed) -> str:
    """Without the title of the article."""
    authors = _joined(_surname_first(work, " "), " & ", most=99, shown=99)
    return f"{authors} ({work.year}). {work.dotted_journal} {work.volume}, {work.pages}."


def _names_without_commas(work: Printed) -> str:
    """As some converters print Vancouver style."""
    names = " ".join(f"{surname} {initials}" for surname, initials, _ in work.names[:6])
    return f"{names}. {work.sentence} {work.dotted_journal} ({work.year}) {work.volume}:{work.pages}."


def _volume_without_space(work: Printed) -> str:
    """Nature's style as it is often copied from the page."""
    authors = _joined(_surname_first(work, " "), " & ", most=5, shown=1)
    return f"{authors} {work.sentence} {work.dotted_journal}{work.volume}, {work.pages} ({work.year})."


PRINTERS: dict[str, Callable[[Printed], str]] = {
    "elsevier numbered": _elsevier_numbered,
    "elsevier harvard": _elsevier_harvard,
    "nature": _nature,
    "cell": _cell,
    "frontiers": _frontiers,
    "springer": _springer,
    "bmj": _bmj,
    "lancet": _lancet,
    "plos": _plos,
    "asm": _asm,
    "mdpi": _mdpi,
    "harvard": _harvard,
    "ieee": _ieee,
    "chicago author-date": _chicago_author_date,
    "chicago notes": _chicago_notes,
    "pnas": _pnas,
    "science": _science,
    "elsevier et al.": _elsevier_et_al,
    "jco": _jco,
    "american physiological society": _aps,
    "royal society": _royal_society,
    "copernicus": _copernicus,
    "rsc": _rsc,
    "iucr": _iucr,
    "names without commas": _names_without_commas,
    "volume without a space": _volume_without_space,
}


def references(record: dict[str, Any]) -> dict[str, str]:
    """The record in every style that has a form for it."""
    work = printed(record)
    if work is None:
        return {}
    spelled_out = all(fore for _, _, fore in work.names)
    return {
        style: printer(work) for style, printer in PRINTERS.items() if spelled_out or not style.startswith("chicago")
    }


__all__ = ["PRINTERS", "references"]
