"""The supplementary files of an article: which there are, and the text of those that are asked for.

Design:
    The article names its files, and PMC gives those of its open-access articles to programs. Each has a
    number, in the order in which the article names them. The text of a file
    takes the place of the article's text in the result, so that everything that can be done with an article
    (its parts, its tables, a search) can be done with it: the first heading of each part is the name of the file.

    What was asked for and not read is always said, with the reason and what to do: a file of a type that is not
    read, one that is too large, a list of files that did not come. Only an article whose list came and is empty
    is called one without files.
"""

from __future__ import annotations

import asyncio
import re
import time
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Protocol

from pubmed_search.shared.exceptions import PublicRequestError

from .explain import READ_TYPES, SUPPLEMENTS, article_page, notices_of, temporary_failures
from .sections import SectionSelection, render_sections, select_sections

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from .service import FulltextServiceResult

#: Several files at once give no more text than this; each can still be asked for alone.
_MOST_CHARS = 60_000_000
_IMAGE_TYPES = frozenset({"jpg", "jpeg", "png", "gif", "tif", "tiff", "eps", "svg", "webp"})
_RANGE_RE = re.compile(r"(\d{1,3})\s*[-\u2013]\s*(\d{1,3})")
#: The files after the word "supplement": a number, two with a dash, a name with its ending, or one with a digit.
_REQUEST_RE = re.compile(
    rf"supplements?(?:\s*:\s*|\s+|(?=\d))(all|{_RANGE_RE.pattern}|\d+|\S.*\.\w{{2,5}}|(?=\D*\d)\S+)", re.IGNORECASE
)
#: What can stand for a further file after a comma without this word. A longer number can be the name of a sheet.
_FURTHER_RE = re.compile(rf"\d{{1,3}}|{_RANGE_RE.pattern}|[^>]+\.(?:{'|'.join(READ_TYPES)})", re.IGNORECASE)
#: The title of a part of a file, or the name of a whole one.
_PART_OF_FILE_RE = re.compile(rf"(?:^|,)([^,>]+\.(?:{'|'.join(READ_TYPES)}))(?= > | \(part |\s*(?:,|$))", re.IGNORECASE)
_SOURCE_NAME = "supplementary files in PMC"


@dataclass(frozen=True, slots=True)
class SupplementText:
    """A file as sections in the form that the parsers of articles use, and what of it is not in them."""

    sections: list[dict[str, Any]]
    notes: list[str] = field(default_factory=list)
    is_structured: bool = True
    """Its tables are tables. Those of a PDF are lines of its text."""


class SupplementSource(Protocol):
    """Where the files are. Both methods raise :class:`PublicRequestError` with the reason of a failure."""

    async def addresses(self, pmcid: str) -> Mapping[str, str]:
        """The address of every file of the article by its name; empty when the article is not there."""
        ...

    async def read(self, name: str, address: str) -> SupplementText: ...


@dataclass(frozen=True, slots=True)
class SupplementFile:
    number: int
    name: str
    address: str = ""
    """Empty for a file that the article names and PMC does not have."""

    @property
    def is_readable(self) -> bool:
        return bool(self.address) and _type_of(self.name) in READ_TYPES

    def __str__(self) -> str:
        return f"{self.number} {self.name}"


@dataclass
class SupplementReading:
    """What came of a request for supplementary files; the text is in the result that was given."""

    files: list[SupplementFile] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)
    """What was asked for and is missing."""
    notes: list[str] = field(default_factory=list)
    """What the files hold that is no text, such as pictures, or that the article has none."""
    unstructured: list[SupplementFile] = field(default_factory=list)
    """The files that were read and whose tables, if they have any, are only in the running text."""

    @property
    def tables_note(self) -> str:
        """What to say to a request for tables; empty when all tables of the files that were read can be given."""
        if not self.unstructured:
            return ""
        names = ", ".join(map(str, self.unstructured))
        return (
            f"{names}: a PDF comes without table structure, so its tables cannot be picked out; search or read its text"
        )


def _type_of(name: str) -> str:
    return name.rpartition(".")[2].lower()


def supplement_request(sections: str | None) -> tuple[str, str | None] | None:
    """Which files a request for sections such as ``supplement 2`` names, and which sections of them.

    ``supplement all``, ``supplement 1, 3``, ``supplement 2-4`` and ``supplement mmc1.docx`` do too. What follows
    after a comma and names no further file is looked for in the files. So is a part of a file under the name that a
    reply gives it, such as ``mmc1.docx > Table S2``.
    """
    files: list[str] = []
    rest = sections or ""
    while rest:
        first, _, following = rest.partition(",")
        match = _REQUEST_RE.fullmatch(first.strip())
        if not match and not (files and _FURTHER_RE.fullmatch(first.strip())):
            break
        files.append(match[1] if match else first.strip())
        rest = following.strip()
    if files:
        return ",".join(files), rest or None
    names = dict.fromkeys(match[1].strip() for match in _PART_OF_FILE_RE.finditer(sections or ""))
    return (",".join(names), sections) if names else None


async def read_supplements(
    result: FulltextServiceResult,
    wanted: str,
    source: SupplementSource,
    *,
    sections: str | None = None,
    max_section_chars: int = 0,
    seconds: float = float("inf"),
) -> SupplementReading:
    """Put the text of the *wanted* files in the place of the article's text in *result*.

    Args:
        result: The article as it was read, or not read: its files can be there all the same.
        wanted: Numbers or names, separated by commas, or ``all``; nothing to learn only which files there are.
        source: Gives the files.
        sections: Parts of the files, as they are named for an article.
        max_section_chars: Split longer parts, as for an article.
        seconds: No further file is begun after this time.
    """
    named = list(result.supplements)
    reading = SupplementReading()
    page = article_page(result)
    status = notices_of(result, "publication_status")
    _clear(result)
    if not result.pmcid:
        reason = "no PMCID is known for this article, and only PMC gives supplementary files to programs"
        if temporary_failures(result):
            reason = "the PMCID of this article was not found because a source did not answer; run again"
        reading.problems.append(f"supplementary files not read: {reason}" + (f"; see {page}" if page else ""))
        return reading
    try:
        addresses = await source.addresses(result.pmcid)
    except PublicRequestError as exc:
        reading.files = [SupplementFile(number, name) for number, name in enumerate(named, 1)]
        reading.problems.append(f"the list of the files was not read ({exc}); run again")
        return reading
    reading.files = _files(result.pmcid, named, addresses)
    if not addresses:
        names = f": {', '.join(map(str, reading.files))}" if reading.files else ""
        reading.problems.append(
            f"not among the open-access files of PMC, the only ones that programs may read, so its supplementary "
            f"files were not read{names}; open {page} in a browser"
        )
        return reading
    if not reading.files:
        reading.notes.append(
            f"no supplementary file among the open-access files of this article in PMC; its journal can have some: {page}"
        )
        return reading
    if not wanted:
        return reading
    chosen = _chosen(wanted, reading)
    found: list[dict[str, Any]] = []
    until = time.monotonic() + seconds
    left = _MOST_CHARS
    for file in chosen:
        if left < 0 or time.monotonic() > until:
            why = "all files together hold too much" if left < 0 else "no time was left"
            reading.problems.append(f"{file} not read: {why}; ask for it alone")
            continue
        try:
            text = await _read(file, source)
        except PublicRequestError as exc:
            reading.problems.append(f"{file} not read: {exc}; it is at {file.address or page}")
            continue
        found += text.sections
        if not text.is_structured:
            reading.unstructured.append(file)
        left -= sum(len(part["content"]) for part in text.sections)
        reading.notes += [f"{file.name}: {note}" for note in text.notes]
    if found:
        # A sheet can have a million cells; other requests must not wait for them.
        selection = await asyncio.to_thread(
            select_sections, {"sections": found}, sections, max_section_chars=max_section_chars
        )
        if any(name.lower().startswith("tab") for name in selection.unmatched) and reading.tables_note:
            reading.notes.append(reading.tables_note)
        result.section_selection = selection
        result.fulltext_content = await asyncio.to_thread(render_sections, selection.sections)
        result.fulltext_source_name = _SOURCE_NAME
        result.fulltext_canonical_host = "PubMed Central"
        result.fulltext_provenance = "direct"
        result.fulltext_origin = "provider"
        result.sources_tried.append(SUPPLEMENTS)
        result.record_source_completed(SUPPLEMENTS)
        if missing := [*reading.problems, *reading.notes]:
            result.record_source_notice(SUPPLEMENTS, "supplements_not_read", "; ".join(missing))
    for message in status:
        result.record_source_attempted("pubmed")
        result.record_source_notice("pubmed", "publication_status", message)
    return reading


async def _read(file: SupplementFile, source: SupplementSource) -> SupplementText:
    if not file.address:
        raise PublicRequestError("the article names it, but it is not among its open-access files")
    if not file.is_readable:
        raise PublicRequestError(f"files of the type .{_type_of(file.name)} are not read")
    text = await source.read(file.name, file.address)
    if not any(part["content"] for part in text.sections):
        raise PublicRequestError(f"there is no text in it{'; ' if text.notes else ''}{'; '.join(text.notes)}")
    return text


def _clear(result: FulltextServiceResult) -> None:
    """Take the text of the article out of *result*, with everything that is said about that text."""
    result.section_selection = SectionSelection("unavailable", (), (), (), ())
    result.source_notices = []
    result.content_sections, result.references, result.figures = [], [], []
    result.pdf_links, result.fulltext_plan = [], []
    result.fulltext_content = result.plain_text = result.structured_xml = result.abstract = None
    result.fulltext_retrieval = result.fulltext_source_name = None
    result.fulltext_plan_reason = None
    result.reference_count = 0


def _files(pmcid: str, named: Sequence[str], addresses: Mapping[str, str]) -> list[SupplementFile]:
    """The files that the article names, in its order, and then those that only the list has.

    That also has the article itself, and its figures.
    """
    own = re.compile(rf"{pmcid}\.\d+\.\w+")
    others = [
        name
        for name in addresses
        if name not in named and not own.fullmatch(name) and _type_of(name) not in _IMAGE_TYPES
    ]
    return [SupplementFile(number, name, addresses.get(name, "")) for number, name in enumerate([*named, *others], 1)]


def _chosen(wanted: str, reading: SupplementReading) -> list[SupplementFile]:
    chosen: dict[SupplementFile, None] = {}
    for request in filter(None, map(str.strip, wanted.split(","))):
        word = request.casefold()
        if word == "all":
            return reading.files
        found = [
            file for file in reading.files if word in {str(file.number), file.name.casefold(), str(file).casefold()}
        ]
        absent = "" if found else repr(request)
        if not found and (numbers := _RANGE_RE.fullmatch(word)):
            first, last = int(numbers[1]), int(numbers[2])
            found = [file for file in reading.files if first <= file.number <= last]
            beyond = max(first, len(reading.files) + 1)
            absent = "" if last < beyond else str(last) if last == beyond else f"{beyond} to {last}"
        elif not found and not word.isdigit():
            # "S1" is not a part of the name S10.docx.
            before, behind = r"(?<!\d)" if word[0].isdigit() else "", r"(?!\d)" if word[-1].isdigit() else ""
            part = re.compile(before + re.escape(word) + behind)
            found = [file for file in reading.files if part.search(file.name.casefold())]
            absent = "" if found else absent
            if len(found) > 1:
                reading.notes.append(f"{request!r} is a part of several names, so {len(found)} files were asked for")
        if absent or not found:
            names = ", ".join(map(str, reading.files))
            reading.problems.append(f"no supplementary file {absent or repr(request)}; it has: {names}")
        chosen.update(dict.fromkeys(found))
    return list(chosen)


__all__ = [
    "SupplementFile",
    "SupplementReading",
    "SupplementSource",
    "SupplementText",
    "read_supplements",
    "supplement_request",
]
