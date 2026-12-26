"""The tables that a reader of some sections misses: cited by the results, or gone with a section that was left out.

Only the links of the source itself count. Read from the wording, "Table 1, 23 studies" cites a Table 23.
"""

from __future__ import annotations

from collections import Counter
from typing import TYPE_CHECKING

from .sections import item_of

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping, Sequence

    from .sections import FulltextSection


def tables_elsewhere(sections: Sequence[FulltextSection], outline: Sequence[FulltextSection]) -> tuple[list[str], str]:
    """The tables that the results among *sections* link to and that stand under a heading which was not chosen.

    Some publishers put every table behind the methods. Only results are looked at: a discussion cites
    tables that its reader knows.

    Returns:
        Their numbers, and a phrase that names them with their headings; both empty when there are none.
    """
    chosen = set(sections)
    cited = {table_id for section in sections if "results" in section.kinds for table_id in section.links}
    # The articles of one record can use the same ids.
    owners = Counter(table_id for table_id, _ in {(row.table_id, row.path) for row in outline if row.table_id})
    absent = {
        item[1].upper(): row
        for row in outline
        if row.table_id in cited and owners[row.table_id] == 1 and row not in chosen and (item := item_of(row))
    }
    if not absent:
        return [], ""
    return (
        list(absent),
        f"the text cites {_named(absent)}, which the source has under {_places(row.path[:-1] for row in absent.values())}",
    )


def tables_left_out(sections: Sequence[FulltextSection], outline: Sequence[FulltextSection]) -> tuple[list[str], str]:
    """The numbered tables of *outline* that went with the sections left out of *sections*, as above.

    Some publishers put the tables of the results under the discussion, which is often left out. Named are the
    headings of which nothing stayed, not those below them.
    """
    chosen = set(sections)
    absent = {item[1].upper(): row for row in outline if row.is_table and row not in chosen and (item := item_of(row))}
    if not absent:
        return [], ""
    stands = "stand" if len(absent) > 1 else "stands"
    stayed = {row.path[:depth] for row in sections for depth in range(1, len(row.path) + 1)}
    # The outermost heading that has nothing left.
    gone = [
        next((row.path[:depth] for depth in range(1, len(row.path)) if row.path[:depth] not in stayed), row.path[:-1])
        for row in absent.values()
    ]
    return list(absent), f"{_named(absent)} {stands} under {_places(gone)} and went with it"


def _named(tables: Mapping[str, FulltextSection]) -> str:
    return f"Table{'s' if len(tables) > 1 else ''} {', '.join(tables)}"


def _places(headings: Iterable[tuple[str, ...]]) -> str:
    return "; ".join(dict.fromkeys(" > ".join(path) or "no heading" for path in headings))


__all__ = ["tables_elsewhere", "tables_left_out"]
