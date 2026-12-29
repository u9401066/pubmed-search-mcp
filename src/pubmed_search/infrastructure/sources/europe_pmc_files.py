"""The pace of requests for the article files of Europe PMC, shared by every client that asks for one.

Europe PMC announced on 23 December 2026 that ``fullTextXML`` and ``supplementaryFiles`` take at
most 3 requests a second and 80 a minute. Its search and its records have no such limit, so the
files get a budget of their own: a busy or paused file service does not hold back a lookup. Every
client passes its policy through :func:`article_file_policy`.
"""

from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

from pubmed_search.shared.async_utils import RateLimitPolicy

if TYPE_CHECKING:
    from pubmed_search.shared.async_utils import RequestExecutionPolicy

#: Evenly spaced, this keeps both limits: no minute has more than 76 requests.
SECONDS_BETWEEN_REQUESTS = 0.8
_BUDGET = "source:europe pmc files"
_CONCURRENCY = 2
_HOST = "www.ebi.ac.uk"
_FILES = ("/fullTextXML", "/supplementaryFiles")


def article_file_policy(policy: RequestExecutionPolicy, url: str) -> RequestExecutionPolicy:
    """*policy* with the shared pace of article files when *url* is one of Europe PMC's, else *policy* itself."""
    address = urlsplit(url)
    if address.hostname != _HOST or not address.path.endswith(_FILES):
        return policy
    return replace(
        policy,
        rate_limit=RateLimitPolicy(name=_BUDGET, rate=1.0, per=SECONDS_BETWEEN_REQUESTS),
        concurrency_limit=_CONCURRENCY,
        concurrency_name=_BUDGET,
    )


__all__ = ["SECONDS_BETWEEN_REQUESTS", "article_file_policy"]
