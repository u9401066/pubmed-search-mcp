"""Find which record a quote comes from: a phrase search in Europe PMC, then the word-for-word check.

Design:
    A phrase search finds every record that has a few words of the quote side
    by side, but it does not see signs, and it says nothing about the rest of
    the quote. So it only names candidates; ``EvidenceCheckService`` decides
    against PubMed's own record, by the rules that quotes with a PMID have.
    A quote that is in no title or abstract can still be in a full text. That
    is reported as a lead, also when an open text has it word for word: other
    texts that cannot be read may have it too.

Maintenance:
    Checked against the service on 2026-12-29: punctuation, hyphens and case
    do not count in a phrase; markup (the scripts of CD8+ and of "Cmax", an
    italic P) and a typographic apostrophe break it. The phrases therefore are
    runs of plain words and numbers within one sentence, without a P at the end.
    Whether "Cmax" has markup cannot be seen, so when no record has every phrase,
    records with any two short ones are compared: a changed or marked-up word
    spoils only one. Asking for any one of them would be slow (up to a
    time-out) and not list the right record first. Numbers belong to the phrases
    because often only they tell studies apart ("A total of 62 patients were
    included"). In place of a word such as "is", "not" or "the" any word matches,
    so "is not the most common" finds "is currently the most common": a hit
    alone never shows that a quote is right.
"""

from __future__ import annotations

import asyncio
import re
from dataclasses import dataclass, field
from itertools import combinations
from typing import TYPE_CHECKING, Any, Protocol

from pubmed_search.application.evidence_check import MAX_CHECK_ITEMS, EvidenceItem, ItemResult
from pubmed_search.domain.services.quote_grounding import closest_passage, quote_in_source, quote_pieces
from pubmed_search.domain.services.typography import as_typed

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Sequence

    from pubmed_search.application.evidence_check import EvidenceCheckService

#: Records of a search that a quote is compared with, as Europe PMC gives them.
_ROWS = 25
#: Of these, the most similar ones that are read from PubMed when none has the quote.
_CLOSEST = 5
#: Quotes looked for at the same time; the client has limits of its own.
_AT_ONCE = 3
#: Words of a phrase, and phrases of a query.
_LONGEST = 10
_PHRASES = 3
#: Fewer words in all are in too many records to name one.
MIN_WORDS = 4
#: Words of the short phrases of which any two are enough: the first length that gives _ENOUGH of them, _PARTS at most.
_PART_WORDS = (6, 4, 3)
_ENOUGH = 3
_PARTS = 6
#: Articles whose full text is read to look for a quote.
_TEXTS = 3
_CITATION_MARK = re.compile(r"\[\d{1,4}\]")

_PLAIN_WORD = re.compile(r"[^\W\d_]+(?:-[^\W\d_]+)*")
_NUMBER = re.compile(r"\d+(?:[.,-]\d+)*%?")
_SENTENCE_END = re.compile(r"[.?!:][\"')\]]*$")


class PhraseSearch(Protocol):
    """The Europe PMC operation this module needs."""

    async def search(self, query: str, limit: int = 10, result_type: str = "lite") -> dict[str, Any]: ...


@dataclass
class QuoteSource:
    """What was found for one quote.

    Attributes:
        verbatim: Checks of the PubMed records that have the quote word for word.
        close: The check of the record that has most of it, when none has all.
        elsewhere: A record outside PubMed whose title or abstract has the quote word for word.
        lead: A record whose full text the search finds with words of the quote.
        lead_read: Whether that full text could be read.
        lead_text: What it has like the quote.
        lead_verbatim: Whether it has the quote word for word.
        records: How many records have the words searched for in title or abstract.
        compared: How many of these the quote was compared with.
        too_short: The quote has too few words to search for.
        failure: The error, when a search did not answer; then nothing found says nothing.
    """

    verbatim: list[ItemResult] = field(default_factory=list)
    close: ItemResult | None = None
    elsewhere: dict[str, Any] | None = None
    lead: dict[str, Any] | None = None
    lead_read: bool = False
    lead_text: str | None = None
    lead_verbatim: bool = False
    records: int = 0
    compared: int = 0
    too_short: bool = False
    failure: Exception | None = None


def _runs(quote: str) -> list[list[str]]:
    """The words and numbers of *quote* that stand side by side in any spelling of it, sentence by sentence."""
    runs: list[list[str]] = [[]]
    for piece in quote_pieces(quote):
        for token in as_typed(piece).split():
            word = token.strip("()[],;:.?!\"'")
            if _PLAIN_WORD.fullmatch(word) or _NUMBER.fullmatch(word):
                # What an opening bracket begins or a closing one ends is still side by side for the search.
                runs[-1].append(word)
                if _SENTENCE_END.search(token):
                    runs.append([])
            else:
                runs.append([])
        runs.append([])
    for run in runs:
        # A letter that a sign follows is a symbol, mostly an italic one: "comparison (P = 0.69)".
        while run and len(run[-1]) == 1 and run[-1].isalpha():
            run.pop()
    return [run for run in runs if run]


def phrases(quote: str) -> list[str]:
    """Up to three phrases of *quote* to search for together; empty when it has too few words."""
    runs = _runs(quote)
    if sum(map(len, runs)) < MIN_WORDS:
        return []
    # From both ends of a long run, so the phrases hold as much of the quote as possible.
    slices = [
        part
        for run in runs
        for part in ([run] if len(run) <= _LONGEST else [run[:_LONGEST], run[max(_LONGEST, len(run) - _LONGEST) :]])
    ]
    longest = sorted(slices, key=len, reverse=True)[:_PHRASES]
    return [" ".join(part) for part in longest if len(part) > 1 or len(longest) == 1]


def _parts(quote: str) -> list[str]:
    """Short phrases from all over *quote*, for a quote that is not word for word what the search has."""
    parts: list[str] = []
    for size in _PART_WORDS:
        parts = [
            " ".join(run[start : start + size])
            for run in _runs(quote)
            if len(run) >= _PART_WORDS[-1]
            # The last one overlaps the one before, so that every word is in a part.
            for start in dict.fromkeys((*range(0, max(1, len(run) - size + 1), size), max(0, len(run) - size)))
        ]
        if len(parts) >= _ENOUGH:
            break
    return parts[:: max(1, -(-len(parts) // _PARTS))]


def _all(texts: Sequence[str], area: str = "TITLE_ABS:") -> str:
    return " AND ".join(f'{area}"{text}"' for text in texts)


def _any_two(texts: Sequence[str]) -> str:
    """Records with any two of *texts*."""
    return " OR ".join(f"({_all([one, other])})" for one, other in combinations(texts, 2))


def _text(row: dict[str, Any]) -> str:
    return f"{row.get('title') or ''} {row.get('abstract') or ''}"


def _alike(quote: str, row: dict[str, Any]) -> float:
    """How much of *quote*, or of its best part, a passage of the record holds; 0 when it is about something else."""
    found = (closest_passage(piece, _text(row)) for piece in (quote, *quote_pieces(quote)))
    return max((passage[1] for passage in found if passage), default=0.0)


def _nearest(quote: str, rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The *rows* that have the quote as Europe PMC writes them, or else the few that are most like it."""
    if verbatim := [row for row in rows if quote_in_source(quote, _text(row))]:
        return verbatim
    alike = [(share, row) for row in rows if (share := _alike(quote, row))]
    return [row for _, row in sorted(alike, key=lambda item: item[0], reverse=True)[:_CLOSEST]]


class QuoteSourceService:
    """Names the source of quotes whose record is not known."""

    def __init__(
        self,
        search: PhraseSearch,
        checks: EvidenceCheckService,
        read_text: Callable[[str], Awaitable[str | None]],
    ) -> None:
        """*read_text* gives the running text of an open article by its PMCID, or ``None`` when it has none."""
        self._search = search
        self._checks = checks
        self._read_text = read_text

    async def find(self, quotes: Sequence[str]) -> list[QuoteSource]:
        """The source of each quote, or what is known instead."""
        found = [QuoteSource() for _ in quotes]
        places = asyncio.Semaphore(_AT_ONCE)

        async def candidates(quote: str, source: QuoteSource) -> list[dict[str, Any]]:
            async with places:
                return await self._candidates(quote, source)

        async def decide(
            quote: str, source: QuoteSource, rows: list[dict[str, Any]], results: list[ItemResult]
        ) -> None:
            async with places:
                await self._decide(quote, source, rows, results)

        rows = await asyncio.gather(*map(candidates, quotes, found))
        checked = await self._checked(quotes, rows)
        await asyncio.gather(*map(decide, quotes, found, rows, checked))
        return found

    async def _rows(self, query: str, source: QuoteSource, limit: int) -> tuple[int, list[dict[str, Any]]]:
        try:
            page = await self._search.search(query, limit=limit, result_type="core")
        except Exception as exc:
            source.failure = exc
            return 0, []
        return page["hit_count"], page["results"]

    async def _candidates(self, quote: str, source: QuoteSource) -> list[dict[str, Any]]:
        wanted = phrases(quote)
        if not wanted:
            source.too_short = True
            return []
        source.records, rows = await self._rows(_all(wanted), source, _ROWS)
        near = _nearest(quote, rows)
        if not near and source.failure is None and len(parts := _parts(quote)) > 1:
            source.records, rows = await self._rows(_any_two(parts), source, _ROWS)
            near = _nearest(quote, rows)
        source.compared = len(rows)
        return near

    async def _checked(self, quotes: Sequence[str], candidates: list[list[dict[str, Any]]]) -> list[list[ItemResult]]:
        """The word-for-word check of every candidate that PubMed has."""
        pairs = [
            (index, EvidenceItem(str(row["pmid"]), quote))
            for index, (quote, rows) in enumerate(zip(quotes, candidates, strict=True))
            for row in rows
            if row.get("pmid")
        ]
        results: list[list[ItemResult]] = [[] for _ in quotes]
        for start in range(0, len(pairs), MAX_CHECK_ITEMS):
            batch = pairs[start : start + MAX_CHECK_ITEMS]
            report = await self._checks.check([item for _, item in batch])
            for (index, _), result in zip(batch, report.items, strict=True):
                if result.in_pubmed:
                    results[index].append(result)
        return results

    @staticmethod
    def _has_quote(quote: str, source: QuoteSource, rows: list[dict[str, Any]], results: list[ItemResult]) -> bool:
        """Whether a title or abstract has the quote word for word; *source* then names it."""
        verbatim = [result for result in results if result.quote == "ok"]
        # A notice repeats the title of its article, which is the source.
        source.verbatim = [result for result in verbatim if not result.integrity.get("is_notice")] or verbatim
        if not source.verbatim:
            outside = [row for row in rows if not row.get("pmid")]
            source.elsewhere = next((row for row in outside if quote_in_source(quote, _text(row))), None)
        return bool(source.verbatim or source.elsewhere)

    async def _decide(
        self, quote: str, source: QuoteSource, rows: list[dict[str, Any]], results: list[ItemResult]
    ) -> None:
        if source.too_short or self._has_quote(quote, source, rows, results):
            return
        alike = {str(row["pmid"]): _alike(quote, row) for row in rows if row.get("pmid")}
        source.close = max(results, key=lambda result: alike.get(result.pmid, 0.0), default=None)
        if source.close is None and source.failure is None:
            await self._lead(quote, source)

    async def _lead(self, quote: str, source: QuoteSource) -> None:
        """An article whose full text has the quote, or else may have it."""
        _, rows = await self._rows(_all(phrases(quote), ""), source, _TEXTS)
        # The words can be found here and yet stand in the abstract, where markup kept the search from them.
        [results] = await self._checked([quote], [rows])
        if self._has_quote(quote, source, rows, results):
            return
        best = 0
        for row in rows:
            text = await self._full_text(row)
            if text and quote_in_source(quote, text):
                source.lead, source.lead_read, source.lead_text, source.lead_verbatim = row, True, quote, True
                return
            closest = closest_passage(quote, text) if text else None
            # A text that could not be read may have the quote; one that was read and has nothing like it hardly does.
            worth = 3 if closest else 1 if text else 2
            if worth > best:
                best, source.lead, source.lead_read = worth, row, bool(text)
                source.lead_text = closest[0] if closest else None

    async def _full_text(self, row: dict[str, Any]) -> str | None:
        """The running text of an open article; ``None`` when it cannot be read, which leaves the lead as it is."""
        if not row.get("pmc_id"):
            return None
        try:
            text = await self._read_text(row["pmc_id"])
        except Exception:
            return None
        return _CITATION_MARK.sub("", text) if text else None


__all__ = ["MIN_WORDS", "PhraseSearch", "QuoteSource", "QuoteSourceService", "phrases"]
