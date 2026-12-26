"""The tables that the results of an article cite and that the source keeps under another heading.

Only the links of the source itself count. Read from the wording, "Table 1, 23 studies" cites a Table 23.
"""

from __future__ import annotations

from collections import Counter
from typing import TYPE_CHECKING

from .sections import item_of

if TYPE_CHECKING:
    from collections.abc import Sequence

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
    places = dict.fromkeys(" > ".join(row.path[:-1]) or "no heading" for row in absent.values())
    named = f"Table{'s' if len(absent) > 1 else ''} {', '.join(absent)}"
    return list(absent), f"the text cites {named}, which the source has under {'; '.join(places)}"


__all__ = ["tables_elsewhere"]
