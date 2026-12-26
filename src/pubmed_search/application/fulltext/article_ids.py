"""Find the PMCID, PMID and DOI that belong to one article, from Europe PMC and NCBI.

Europe PMC is asked first. Its PubMed records can lack the PMCID of an article that is in PMC, for
days or months, so a record without one does not mean that PMC has no copy: NCBI, which assigns the
numbers, is asked then.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from pubmed_search.domain.value_objects.article_identifiers import (
    try_normalize_doi,
    try_normalize_pmcid,
    try_normalize_pmid,
)

from .racing import HedgedAttempt, HedgedOutcome, run_hedged

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from .racing import FulltextDeadline

    ArticleLookup = Callable[[], Awaitable[dict[str, Any] | None]]

EUROPE_PMC_IDS = "europe_pmc_metadata"
NCBI_IDS = "ncbi_metadata"
#: How long NCBI is waited for once Europe PMC has answered without a PMCID.
_NCBI_SECONDS = 5.0


def _pmcid(article: dict[str, Any]) -> str | None:
    """The PMCID under which the article can be read; none while it is under embargo."""
    if article.get("embargo_until"):
        return None
    return try_normalize_pmcid(article.get("pmc_id") or article.get("pmcid"))


async def look_up_article_ids(
    europe_pmc: ArticleLookup,
    ncbi: ArticleLookup | None,
    *,
    hedge_after: float,
    deadline: FulltextDeadline,
) -> tuple[dict[str, str | None], list[HedgedOutcome[dict[str, Any] | None]]]:
    """Return the ``pmcid``, ``pmid`` and ``doi`` found, and what came of each lookup.

    Args:
        europe_pmc: Returns Europe PMC's record of the article, or None when it has none.
        ncbi: The same for PubMed; None when NCBI may not be asked.
        hedge_after: Ask NCBI too after this many seconds without an answer.
        deadline: When to give up. It is shortened once only NCBI is left to confirm that there is no PMCID.
    """
    undecided: dict[str, Any] | None = None

    async def ask_europe_pmc() -> dict[str, Any] | None:
        nonlocal undecided
        article = await europe_pmc()
        if article is not None and _pmcid(article) is None:
            undecided = article
            deadline.extend_to(deadline.capped(_NCBI_SECONDS))
        return article

    attempts = [HedgedAttempt(EUROPE_PMC_IDS, ask_europe_pmc)]
    if ncbi is not None:
        attempts.append(HedgedAttempt(NCBI_IDS, ncbi))
    outcomes = await run_hedged(
        attempts,
        usable=lambda article: article is not None and article is not undecided,
        hedge_after=hedge_after,
        deadline=deadline,
    )
    articles = [outcome.value for outcome in outcomes if outcome.answered and outcome.value is not None]
    # All numbers of the record that names the PMCID come first: another one may be of an erratum with the same DOI.
    # Then those of NCBI: Europe PMC gives some articles the DOI of another one.
    from_ncbi = next((outcome.value for outcome in outcomes if outcome.source == NCBI_IDS), None)
    articles.sort(key=lambda article: (_pmcid(article) is None, article is not from_ncbi))

    def first(read: Callable[[dict[str, Any]], str | None]) -> str | None:
        return next((value for article in articles if (value := read(article))), None)

    return {
        "pmcid": first(_pmcid),
        "pmid": first(lambda article: try_normalize_pmid(article.get("pmid"))),
        "doi": first(lambda article: try_normalize_doi(article.get("doi"))),
    }, outcomes


def known_not_in_pmc(outcomes: list[HedgedOutcome[dict[str, Any] | None]]) -> bool:
    """Whether PubMed's record of the article was read and names no PMCID."""
    return any(
        outcome.source == NCBI_IDS and outcome.answered and outcome.value is not None and not _pmcid(outcome.value)
        for outcome in outcomes
    )


def embargo_until(outcomes: list[HedgedOutcome[dict[str, Any] | None]]) -> str:
    """The date from which PMC will show the article (``YYYY-MM-DD``), or ``""`` when no embargo is known."""
    records = [outcome.value for outcome in outcomes if outcome.answered and outcome.value]
    return next((str(record["embargo_until"]) for record in records if record.get("embargo_until")), "")


__all__ = ["EUROPE_PMC_IDS", "NCBI_IDS", "embargo_until", "known_not_in_pmc", "look_up_article_ids"]
