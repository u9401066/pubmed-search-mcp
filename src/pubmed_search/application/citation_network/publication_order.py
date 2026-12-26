"""Citations of a record that is much newer than the paper said to cite it.

PubMed and NIH iCite link a citation of an earlier version of a review to its newest record, so the link is
real while the record listed is not what the authors read. A paper of the same year or the next one can be cited
before it came out, so only dates that lie further apart are named.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from pubmed_search.application.records import Reading, read_articles
from pubmed_search.domain.value_objects.publication_types import book_label

if TYPE_CHECKING:
    from collections.abc import Collection, Mapping

    from pubmed_search.application.records import RecordSource

#: Records read to compare them with those already read, at most one request; of more only those likely to be concerned.
_READ_ALL = 200
#: Years between two dates that are more than a year apart, whatever their months.
_YEARS_APART = 2


def _years(article: Mapping[str, Any], *keys: str) -> list[int]:
    """The years of the dates in *keys* that the record has."""
    found = (str(article.get(key) or "")[:4] for key in keys)
    return [int(year) for year in found if len(year) == 4 and year.isascii() and year.isdigit()]


async def newer_than_citing(
    source: RecordSource,
    citations: Mapping[str, Collection[str]],
    known: Mapping[str, Mapping[str, Any]] | None = None,
) -> tuple[dict[str, list[str]], Reading]:
    """Which of *citations*, citing PMID to those cited, name a record from more than a year after the citing paper.

    The earliest date of the cited record is compared with the latest of the citing one. Books are left out, whose
    records have the date of the last revision. Those in *known* are not read again. Where neither record is known,
    or more than :data:`_READ_ALL` would have to be read, only a cited record with a higher PMID than the citing
    paper's is compared, which leaves out a citing paper that PubMed added years after it was published.

    Returns:
        These by citing PMID, and the reading of the records, whose ``failed`` could not be compared.
    """
    known = known or {}
    pairs = [(citing, cited) for citing, items in citations.items() for cited in items]
    higher = {pmid for pair in pairs if int(pair[1]) > int(pair[0]) for pmid in pair if pmid not in known}
    beside_known = {pmid for pair in pairs if any(item in known for item in pair) for pmid in pair if pmid not in known}
    wanted = higher | beside_known
    if len(wanted) > _READ_ALL:
        wanted = higher
    reading = await read_articles(source, sorted(wanted, key=int)) if wanted else Reading()

    def is_newer(citing: str, cited: str) -> bool:
        paper, record = (known.get(pmid) or reading.rows.get(pmid) or {} for pmid in (citing, cited))
        if book_label(paper) or book_label(record):
            return False
        published, first_seen = _years(paper, "year", "epub_date"), _years(record, "year", "epub_date", "crdt")
        return bool(published and first_seen) and min(first_seen) - max(published) >= _YEARS_APART

    newer: dict[str, list[str]] = {}
    for citing, cited in pairs:
        if is_newer(citing, cited):
            newer.setdefault(citing, []).append(cited)
    return newer, reading


def undated_citations(reading: Reading) -> str:
    """What to say of the records that :func:`newer_than_citing` could not read; empty without any."""
    return (
        f"the dates of {len(reading.failed)} records could not be read ({reading.reason}): whether a cited record is "
        "newer than the citing paper was not checked for them"
        if reading.failed
        else ""
    )


__all__ = ["newer_than_citing", "undated_citations"]
