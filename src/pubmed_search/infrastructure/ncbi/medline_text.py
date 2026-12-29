"""Reader of PubMed's MEDLINE text format: ``PMID- 123``, ``MH  - Humans`` and lines that go on with six spaces."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Iterator

_CONTINUED = " " * 6


def parse_medline(text: str) -> Iterator[dict[str, list[str]]]:
    """The values of each tag of each record, in order; a blank line ends a record."""
    record: dict[str, list[str]] = {}
    values: list[str] = []
    for line in text.split("\n"):
        if line.startswith(_CONTINUED):
            if values:
                values[-1] = f"{values[-1]} {line[6:]}".rstrip()
        elif line.strip():
            values = record.setdefault(line[:4].rstrip(), [])
            values.append(line[6:].rstrip())
        elif record:
            yield record
            record, values = {}, []
    if record:
        yield record


__all__ = ["parse_medline"]
