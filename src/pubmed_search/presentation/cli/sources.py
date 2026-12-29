"""``sources``: the external services behind the commands, and which of them this installation asks."""

from __future__ import annotations

from collections import Counter
from typing import TYPE_CHECKING

from pubmed_search.infrastructure.sources.service_status import SERVICE_COLUMNS, service_rows, with_role
from pubmed_search.shared.settings import load_settings

from .output import Output, table

if TYPE_CHECKING:
    import argparse

    from pubmed_search.infrastructure.ncbi import LiteratureSearcher


async def sources(args: argparse.Namespace, _searcher: LiteratureSearcher) -> Output:
    """One line per service, from the catalog and the settings; no request is sent."""
    rows = service_rows(with_role(args.role), load_settings())
    states = Counter(row["state"] for row in rows)
    summary = f"{len(rows)} service{'s' * (len(rows) != 1)}: {states['on']} on, {states['off']} off, {states['needs_setting']} need a setting"
    if args.role == "fulltext":
        summary += "; in the order in which they are first asked"
    return Output(table(SERVICE_COLUMNS, rows, args.format), summary)


__all__ = ["sources"]
