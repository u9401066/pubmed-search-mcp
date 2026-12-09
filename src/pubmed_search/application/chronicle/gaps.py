"""Research-gap candidates read from a population's citation structure.

A research gap is a judgement; parts of it leave traces in the record that a
server can find and show, so an agent can judge them instead of guessing:

- **Unbridged lines.** Two research lines of the population write about the
  same things (their titles share vocabulary) but rarely cite each other.
  Either they study one question without knowing of each other, or they only
  look alike: the agent reads the evidence and decides.
- **Stalled lines.** A line that was producing primary studies has slowed to a
  quarter of its earlier rate or less, yet recent papers still cite it: it is
  still discussed, but few are adding data.
- **Stated gaps.** Recent reviews say what is missing ("further trials are
  needed", "remains unclear"). The sentences are quoted verbatim with their
  offsets so the agent can cite them.

Every candidate carries the counts it was computed from. Nothing here is a
conclusion, and a missing candidate is not evidence that a field is complete.
The thresholds were fixed before the retrospective evaluation (R4,
``docs/design/RESEARCH_GAPS.md``) that measures how often candidates were
later filled.
"""

from __future__ import annotations

import math
import re
from collections import Counter
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Collection, Iterable, Mapping, Sequence

    from .knowledge_flow import CitationGraph, CitationRecord

GAPS_SCHEMA = "research-gaps/v1"

#: Lowest title-vocabulary cosine similarity of an unbridged pair.
MIN_LINE_SIMILARITY = 0.2

#: Highest ratio of observed to expected citations between an unbridged pair.
MAX_CROSS_LIFT = 0.25

#: Unbridged pairs reported, most similar and least connected first.
MAX_UNBRIDGED = 5

#: The stall window: the population's last years, compared with the years before.
STALL_YEARS = 3

#: Years before the stall window that set a line's earlier primary-study rate.
PRIOR_YEARS = 6

#: Primary studies the earlier rate must predict for the window before a line can stall.
MIN_EXPECTED_PRIMARY = 3.0

#: Highest share of the predicted primary studies a stalled line produced in the window.
MAX_STALL_SHARE = 0.25

#: Papers of the stall window that must still cite a stalled line.
MIN_RECENT_CITERS = 3

#: Stalled lines reported, most cited first.
MAX_STALLED = 5

#: A term in at least this share of the population's titles restates the
#: topic and cannot tell lines apart.
TOPIC_TERM_SHARE = 0.3

#: What the retrospective evaluation (R4) showed for each candidate kind,
#: reported with every gap section so an agent weighs candidates accordingly.
EVALUATION: dict[str, str] = {
    "report": "https://github.com/u9401066/pubmed-search-mcp/blob/master/docs/reports/research_gaps_r4_2026-12-09.md",
    "unbridged_lines": (
        "Validated (R4, 7 topics x 2 cuts): 15 of 17 such pairs were cited together within 7 years, most "
        "within a year, against half of equally weakly linked pairs without shared words; a signal of "
        "convergence the field was about to make, not of a hole nobody fills."
    ),
    "stalled_lines": (
        "Not validated: R4 found none in seven growing fields; in six declining fields the four found "
        "kept a fifth of their earlier pace, with no comparison group. Treat as a lead only."
    ),
    "stated": "Not scored: verbatim sentences to read, not a measured signal.",
}

#: Shared terms shown per unbridged pair.
SHARED_TERMS_SHOWN = 6

#: Recent citers shown per stalled line.
CITERS_SHOWN = 2

#: Stated-gap sentences kept per paper and in total.
STATED_PER_PAPER = 2
MAX_STATED = 12

_TITLE_CHARS = 110

_WORD = re.compile(r"[a-z][a-z0-9]+(?:-[a-z0-9]+)*")

#: Function words and words that describe study form rather than content.
_STOPWORDS = frozenset(
    [
        "a",
        "about",
        "after",
        "against",
        "among",
        "an",
        "and",
        "are",
        "as",
        "at",
        "be",
        "been",
        "before",
        "between",
        "both",
        "but",
        "by",
        "can",
        "case",
        "cases",
        "clinical",
        "comparison",
        "compared",
        "comparing",
        "controlled",
        "cross",
        "de",
        "did",
        "do",
        "does",
        "during",
        "each",
        "effect",
        "effects",
        "efficacy",
        "et",
        "evaluation",
        "evidence",
        "for",
        "from",
        "had",
        "has",
        "have",
        "how",
        "in",
        "into",
        "is",
        "it",
        "its",
        "la",
        "le",
        "meta-analysis",
        "more",
        "new",
        "non",
        "not",
        "of",
        "on",
        "or",
        "other",
        "our",
        "over",
        "patient",
        "patients",
        "phase",
        "pilot",
        "post",
        "pre",
        "prospective",
        "randomised",
        "randomized",
        "report",
        "retrospective",
        "review",
        "role",
        "safety",
        "series",
        "single",
        "some",
        "study",
        "studies",
        "such",
        "systematic",
        "than",
        "that",
        "the",
        "their",
        "these",
        "this",
        "those",
        "through",
        "to",
        "trial",
        "trials",
        "under",
        "use",
        "used",
        "using",
        "versus",
        "via",
        "vs",
        "was",
        "were",
        "what",
        "when",
        "which",
        "while",
        "with",
        "within",
        "without",
        "among",
        "analysis",
        "approach",
        "assessment",
        "associated",
        "based",
        "blind",
        "cohort",
        "comment",
        "double-blind",
        "following",
        "general",
        "impact",
        "management",
        "multicenter",
        "multicentre",
        "narrative",
        "non-inferiority",
        "observational",
        "open-label",
        "placebo-controlled",
        "protocol",
        "real-world",
        "single-center",
        "single-centre",
        "total",
        "undergoing",
        "update",
        "updated",
    ]
)

_SENTENCE = re.compile(r"[^.!?]+(?:[.!?]+|$)")

#: "Further studies" and "future research" state a gap only when the sentence
#: also says they are needed; otherwise they are often methods text ("reference
#: lists were scanned for further studies").
_CALL_CUES = re.compile(
    r"(?<!\bno )(?<!\bnot )\b(?:"
    r"further (?:\w+[ -]){0,3}(?:research|studies|study|trials?|investigations?|evidence|work|data)"
    r"|future (?:\w+[ -]){0,2}(?:research|studies|trials?|investigations?|work)"
    r")\b",
    re.IGNORECASE,
)
_NEED = re.compile(
    r"\b(?:needed|required|warranted|necessary|necessitates?|should|must|need|merits?|deserves?|awaits?)\b",
    re.IGNORECASE,
)

#: Cues that state a gap on their own; one hit makes the sentence a candidate.
_GAP_CUES = re.compile(
    r"\b(?:"
    r"(?:more|larger|additional|well-designed|high-quality|adequately powered|multicent(?:er|re)) "
    r"(?:\w+[ -]){0,3}(?:studies|trials|research|data|evidence) (?:\w+ ){0,3}"
    r"(?:is|are) (?:still |urgently )?(?:needed|required|warranted|necessary|lacking)"
    r"|(?:remains?|remained|is still|are still) (?:largely |poorly |still )?"
    r"(?:unclear|unknown|uncertain|controversial|unexplored|understudied|to be (?:determined|established|elucidated|clarified))"
    r"|(?:lack|paucity|scarcity|absence|dearth) of (?:\w+[ -]){0,3}(?:evidence|studies|trials|research)"
    r"|(?:lack|paucity|scarcity|absence|dearth) of (?:(?:published|clinical|outcome|long-term|reliable|robust"
    r"|sufficient|adequate|high-quality|quality|prospective|comparative|randomi[sz]ed) )?data"
    r"|(?:knowledge|evidence|research) gaps?"
    r"|(?:has|have) (?:not|rarely|seldom|not yet) (?:yet )?been (?:\w+ )?"
    r"(?:studied|investigated|evaluated|examined|established|explored|compared|addressed)"
    r"|(?:poorly|incompletely|not well|not fully) understood"
    r"|(?:no|few|limited) (?:\w+[ -]){0,2}(?:randomi[sz]ed|controlled|prospective|head-to-head|comparative) "
    r"(?:\w+[ -]){0,2}(?:trials?|studies)"
    r")\b",
    re.IGNORECASE,
)


def title_terms(title: str) -> frozenset[str]:
    """Return the content words of *title* (lowercase, no function words)."""
    return frozenset(word for word in _WORD.findall(title.lower()) if len(word) >= 3 and word not in _STOPWORDS)


def _line_profiles(
    members: Mapping[str, Sequence[str]], titles: Mapping[str, str]
) -> tuple[dict[str, dict[str, float]], frozenset[str]]:
    """Return each line's TF-IDF title profile and the topic terms left out of it."""
    documents = {pmid: title_terms(title) for pmid, title in titles.items() if title}
    count = len(documents)
    frequency: Counter[str] = Counter()
    for terms in documents.values():
        frequency.update(terms)
    topic = frozenset(term for term, seen in frequency.items() if count and seen / count >= TOPIC_TERM_SHARE)
    profiles: dict[str, dict[str, float]] = {}
    for line, pmids in members.items():
        totals: Counter[str] = Counter()
        papers = [documents[pmid] for pmid in pmids if pmid in documents]
        for terms in papers:
            totals.update(term for term in terms if term not in topic)
        profile = {
            term: (seen / len(papers)) * math.log(count / frequency[term]) for term, seen in totals.items() if seen >= 2
        }
        norm = math.sqrt(sum(weight * weight for weight in profile.values()))
        profiles[line] = {term: weight / norm for term, weight in profile.items()} if norm else {}
    return profiles, topic


def _cosine(left: Mapping[str, float], right: Mapping[str, float]) -> float:
    if len(left) > len(right):
        left, right = right, left
    return sum(weight * right.get(term, 0.0) for term, weight in left.items())


def _cross_edges(graph: CitationGraph, branch_of: Mapping[str, str]) -> Counter[tuple[str, str]]:
    """Count citations between each pair of lines, in either direction."""
    cross: Counter[tuple[str, str]] = Counter()
    for cited, citers in graph.successors.items():
        source = branch_of.get(cited)
        if source is None:
            continue
        for citing in citers:
            target = branch_of.get(citing)
            if target is not None and target != source:
                cross[(min(source, target), max(source, target))] += 1
    return cross


def line_pairs(
    graph: CitationGraph,
    members: Mapping[str, Sequence[str]],
    branch_of: Mapping[str, str],
    titles: Mapping[str, str],
) -> list[dict[str, Any]]:
    """Return every pair of lines with its vocabulary similarity and citation lift.

    ``cross_lift`` compares the citations observed between two lines with the
    number expected if citations ignored the lines (edges spread evenly over
    pairs of linked papers). The list is the raw material of
    :func:`unbridged_lines` and of the retrospective evaluation.
    """
    profiles, _topic = _line_profiles(members, titles)
    cross = _cross_edges(graph, branch_of)
    linked = len(graph.order)
    pairs_total = linked * (linked - 1) / 2
    edges = graph.edge_count
    lines = sorted(members)
    pairs: list[dict[str, Any]] = []
    for index, left in enumerate(lines):
        for right in lines[index + 1 :]:
            expected = edges * len(members[left]) * len(members[right]) / pairs_total if pairs_total else 0.0
            observed = cross.get((left, right), 0)
            shared = sorted(
                set(profiles[left]) & set(profiles[right]),
                key=lambda term: (-min(profiles[left][term], profiles[right][term]), term),
            )
            pairs.append(
                {
                    "lines": [left, right],
                    "similarity": round(_cosine(profiles[left], profiles[right]), 3),
                    "cross_citations": observed,
                    "expected_cross_citations": round(expected, 2),
                    "cross_lift": round(observed / expected, 3) if expected else None,
                    "shared_terms": shared[:SHARED_TERMS_SHOWN],
                }
            )
    return pairs


def is_unbridged(pair: Mapping[str, Any]) -> bool:
    """Return whether a pair from :func:`line_pairs` is an unbridged-lines candidate."""
    lift = pair["cross_lift"]
    return bool(pair["similarity"] >= MIN_LINE_SIMILARITY and lift is not None and lift <= MAX_CROSS_LIFT)


def unbridged_lines(pairs: Iterable[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Return the unbridged-lines candidates, most similar and least connected first."""
    candidates = [dict(pair) for pair in pairs if is_unbridged(pair)]
    candidates.sort(key=lambda pair: (-pair["similarity"] * (1 - pair["cross_lift"]), pair["lines"]))
    return [
        {"id": f"gap-unbridged-{pair['lines'][0]}-{pair['lines'][1]}", "kind": "unbridged_lines", **pair}
        for pair in candidates[:MAX_UNBRIDGED]
    ]


def line_activity(
    members: Mapping[str, Sequence[str]],
    records: Mapping[str, CitationRecord],
    graph: CitationGraph,
    primary: Collection[str],
    last_year: int,
) -> list[dict[str, Any]]:
    """Return each line's primary-study rate before and in the stall window, and its recent citers.

    The stall window is the last :data:`STALL_YEARS` years of the population
    (``last_year`` included); the :data:`PRIOR_YEARS` years before it set the
    rate a line was producing primary studies at. ``recent_citers`` are papers
    of the window that cite at least one member and are not the line's own
    primary studies: other lines' papers and the line's own reviews.
    """
    window_start = last_year - STALL_YEARS + 1
    prior_start = window_start - PRIOR_YEARS
    activity: list[dict[str, Any]] = []
    for line in sorted(members):
        inside = set(members[line])
        own_primary = {pmid for pmid in inside if pmid in primary}
        primary_years = sorted(year for pmid in own_primary if (year := records[pmid].year) is not None)
        prior = sum(1 for year in primary_years if prior_start <= year < window_start)
        expected = prior / PRIOR_YEARS * STALL_YEARS
        citers: set[str] = set()
        for pmid in inside:
            for citing in graph.successors.get(pmid, ()):
                year = records[citing].year if citing in records else None
                if citing not in own_primary and year is not None and year >= window_start:
                    citers.add(citing)
        ordered = sorted(citers, key=lambda pmid: (-(records[pmid].year or 0), -int(pmid)))
        activity.append(
            {
                "line": line,
                "papers": len(inside),
                "primary_studies": len(primary_years),
                "last_primary_year": primary_years[-1] if primary_years else None,
                "window": [window_start, last_year],
                "prior_window": [prior_start, window_start - 1],
                "primary_in_prior_window": prior,
                "expected_primary_in_window": round(expected, 2),
                "primary_in_window": sum(1 for year in primary_years if year >= window_start),
                "recent_citers": len(citers),
                "recent_primary_citers": sum(1 for pmid in citers if pmid in primary),
                "recent_citer_examples": [
                    {"pmid": pmid, "year": records[pmid].year, "title": records[pmid].title[:_TITLE_CHARS]}
                    for pmid in ordered[:CITERS_SHOWN]
                ],
            }
        )
    return activity


def is_stalled(line: Mapping[str, Any]) -> bool:
    """Return whether a line from :func:`line_activity` is a stalled-line candidate."""
    expected = line["expected_primary_in_window"]
    return bool(
        expected >= MIN_EXPECTED_PRIMARY
        and line["primary_in_window"] <= MAX_STALL_SHARE * expected
        and line["recent_citers"] >= MIN_RECENT_CITERS
    )


def stalled_lines(activity: Iterable[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Return the stalled-line candidates, most cited in the window first."""
    candidates = sorted(
        (dict(line) for line in activity if is_stalled(line)),
        key=lambda line: (-line["recent_citers"], line["line"]),
    )
    return [{"id": f"gap-stalled-{line['line']}", "kind": "stalled_line", **line} for line in candidates[:MAX_STALLED]]


def stated_gap_sentences(abstract: str) -> list[dict[str, Any]]:
    """Return the sentences of *abstract* that state a gap, verbatim with offsets."""
    found: list[dict[str, Any]] = []
    for match in _SENTENCE.finditer(abstract):
        raw = match.group(0)
        start = match.start() + (len(raw) - len(raw.lstrip()))
        sentence = raw.strip()
        cue = _GAP_CUES.search(sentence)
        if cue is None and _NEED.search(sentence):
            cue = _CALL_CUES.search(sentence)
        if cue is None:
            continue
        found.append(
            {
                "sentence": sentence,
                "start": start,
                "end": start + len(sentence),
                "cue": cue.group(0),
            }
        )
        if len(found) >= STATED_PER_PAPER:
            break
    return found


def stated_gaps(papers: Iterable[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Return stated-gap candidates from papers with ``pmid``, ``year``, ``title`` and ``abstract``."""
    candidates: list[dict[str, Any]] = []
    for paper in papers:
        abstract = paper.get("abstract")
        if not isinstance(abstract, str) or not abstract.strip():
            continue
        for index, hit in enumerate(stated_gap_sentences(abstract), start=1):
            candidates.append(
                {
                    "id": f"gap-stated-{paper['pmid']}-{index}",
                    "kind": "stated_gap",
                    "pmid": paper["pmid"],
                    "year": paper.get("year"),
                    "title": str(paper.get("title") or "")[:_TITLE_CHARS],
                    **hit,
                }
            )
            if len(candidates) >= MAX_STATED:
                return candidates
    return candidates


def gap_section(
    graph: CitationGraph,
    *,
    records: Mapping[str, CitationRecord],
    branch_of: Mapping[str, str],
    primary: Collection[str],
    primary_basis: str,
) -> dict[str, Any]:
    """Return the structure's ``gaps`` section (stated gaps are added by the service)."""
    members: dict[str, list[str]] = {}
    for pmid, line in branch_of.items():
        members.setdefault(line, []).append(pmid)
    years = [record.year for record in records.values() if record.year is not None]
    limits = [
        "Candidates, not conclusions: each one shows the counts it was computed from; the agent judges whether it is "
        "a gap. A missing candidate is not evidence that the field is complete.",
        "Unbridged lines compare title vocabulary, not methods or populations; similar words can name different "
        "questions.",
    ]
    if primary_basis != "pubmed_publication_types":
        limits.append("Primary studies follow iCite's research-article flag, so stalled lines are less reliable.")
    if not years:
        return {
            "schema": GAPS_SCHEMA,
            "status": "insufficient",
            "reason": "No population paper has a publication year.",
            "evaluation": EVALUATION,
            "unbridged_lines": [],
            "stalled_lines": [],
            "stated": None,
            "limits": limits,
        }
    # Only unbridged pairs compare lines; a single line can still stall, and
    # stated gaps need no line at all.
    not_computed: dict[str, str] = {}
    if len(members) < 2:
        not_computed["unbridged_lines"] = "Fewer than two research lines; no pair of lines can be compared."
        pairs: list[dict[str, Any]] = []
    else:
        titles = {pmid: records[pmid].title for pmid in branch_of if pmid in records}
        pairs = line_pairs(graph, members, branch_of, titles)
    if not members:
        not_computed["stalled_lines"] = "No research line was reported."
    activity = line_activity(members, records, graph, primary, max(years)) if members else []
    section: dict[str, Any] = {
        "schema": GAPS_SCHEMA,
        "status": "ok",
        "thresholds": {
            "min_line_similarity": MIN_LINE_SIMILARITY,
            "max_cross_lift": MAX_CROSS_LIFT,
            "stall_years": STALL_YEARS,
            "prior_years": PRIOR_YEARS,
            "min_expected_primary": MIN_EXPECTED_PRIMARY,
            "max_stall_share": MAX_STALL_SHARE,
            "min_recent_citers": MIN_RECENT_CITERS,
        },
        "evaluation": EVALUATION,
        "lines_compared": len(members),
        "unbridged_lines": unbridged_lines(pairs),
        "stalled_lines": stalled_lines(activity),
        "stated": None,
        "limits": limits,
    }
    if not_computed:
        section["not_computed"] = not_computed
    return section


__all__ = [
    "EVALUATION",
    "GAPS_SCHEMA",
    "MAX_CROSS_LIFT",
    "MIN_LINE_SIMILARITY",
    "STALL_YEARS",
    "gap_section",
    "is_stalled",
    "is_unbridged",
    "line_activity",
    "line_pairs",
    "stalled_lines",
    "stated_gap_sentences",
    "stated_gaps",
    "title_terms",
    "unbridged_lines",
]
