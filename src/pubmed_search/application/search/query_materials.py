"""Query materials: conservative local fallbacks and data-driven MeSH candidates."""

from __future__ import annotations

import logging
import re
from typing import TYPE_CHECKING, Any

from pubmed_search.application.reference_verification.queries import PUBMED_STOPWORDS
from pubmed_search.domain.services.pubmed_boolean import boolean_operator, resembles_operator

from .mesh_correction import cooccurrence_candidate_entry

if TYPE_CHECKING:
    from .mesh_correction import MeshCorrectionService

logger = logging.getLogger(__name__)

_QUERY_SYNTAX_RE = re.compile(r'[()[\]"]')
#: Comparison words that carry no topic of their own, beyond PubMed's stopwords.
_COMPARISON_WORDS = frozenset({"vs", "versus"})
_QUOTE = '"'
#: Words that make a following lower-case "a" or "i" part of a name, not an article or pronoun.
_LETTERED_NAMES = {
    "a": frozenset(
        [
            "hepatitis",
            "influenza",
            "type",
            "group",
            "vitamin",
            "hemophilia",
            "haemophilia",
            "cyclosporin",
            "cyclosporine",
            "ciclosporin",
            "coenzyme",
        ]
    ),
    "i": frozenset(
        ["type", "class", "grade", "stage", "phase", "group", "factor", "angiotensin", "troponin", "bipolar"]
    ),
}
_IS_A_VERBS = frozenset({"is", "are", "was", "were"})


def _letter_names_term(words: list[str], index: int) -> bool:
    """Whether the one-letter stopword at ``index`` belongs to the term before it.

    "cyclosporin A nephrotoxicity" and "hepatitis a vaccine" name a type;
    "obesity a risk factor" and "following a stroke" have an article.
    """
    word = words[index]
    letter = word.strip(".,;:?!")
    # An article or a pronoun never ends a phrase.
    if index == len(words) - 1 or not word.endswith(letter):
        return True
    # In "A Title Like This" or "ALL CAPITALS" the case of the letter says nothing.
    if letter.isupper() and any(other[0].islower() for other in words):
        return True
    if letter.casefold() == "a" and any(other.casefold() in _IS_A_VERBS for other in words[:index]):
        return False  # "is hepatitis a risk factor"
    return words[index - 1].casefold() in _LETTERED_NAMES.get(letter.casefold(), ())


def topic_terms(topic: str) -> list[str] | None:
    """Split a plain topic into searchable words, or ``None`` when it must stay as written.

    Topics with Boolean operators, quotes, brackets or parentheses are not
    split. Stopwords are dropped because PubMed finds nothing for a tagged
    stopword (``of[ti]``). A stopword that names part of the topic stays in a
    quoted phrase with its neighbour: "hepatitis A", "type I", "childhood ALL".
    """
    words = topic.split()
    if _QUERY_SYNTAX_RE.search(topic) or any(boolean_operator(word) for word in words):
        return None
    mixed_case = topic != topic.upper()
    terms: list[str] = []
    after_term = False  # the previous word is the last term, with nothing between them
    acronym = ""  # an upper-case stopword waiting for the term it belongs to
    for index, word in enumerate(words):
        term = word.strip(".,;:?!")
        if not any(character.isalnum() for character in term):
            if acronym:
                return None
            after_term = False
            continue
        if term.casefold() not in PUBMED_STOPWORDS | _COMPARISON_WORDS and not resembles_operator(term):
            terms.append(f'"{acronym} {term}"' if acronym else term)
            acronym = ""
            after_term = term == word
            continue
        is_acronym = mixed_case and len(term) > 1 and term.isupper()
        if acronym:
            return None
        if after_term and (is_acronym or (len(term) == 1 and _letter_names_term(words, index))):
            terms[-1] = f'"{terms[-1].strip(_QUOTE)} {term}"'
        elif is_acronym:
            acronym = term
        after_term = False
    if acronym:
        return None
    return list(dict.fromkeys(terms)) or None


def all_terms_query(terms: list[str], tag: str) -> str:
    """Require every term in one PubMed field.

    PubMed applies a tag after a parenthesised group to the last phrase only,
    so ``(a b c)[ti]`` is not a title search for all three words.
    """
    return " AND ".join(f"{term}[{tag}]" for term in terms)


def build_fallback_query_materials(
    topic: str,
    *,
    strategy: str,
    include_suggestions: bool,
    fallback_reason: str,
) -> dict[str, Any]:
    """Offer unverified candidates for a validated topic without rewriting Boolean syntax."""
    queries: list[dict[str, Any]] = []
    if include_suggestions:
        terms = topic_terms(topic)
        if terms is None:
            queries.append({"id": "q_original", "query": topic, "purpose": "Original query, unverified", "priority": 1})
        else:
            queries.extend(
                [
                    {
                        "id": "q1_title",
                        "query": all_terms_query(terms, "ti"),
                        "purpose": "All terms in title",
                        "priority": 1,
                    },
                    {
                        "id": "q2_tiab",
                        "query": all_terms_query(terms, "tiab"),
                        "purpose": "All terms in title or abstract",
                        "priority": 2,
                    },
                ]
            )
            if len(terms) > 1:
                queries.append(
                    {
                        "id": "q3_and",
                        "query": "(" + " AND ".join(term.lower() for term in terms) + ")",
                        "purpose": "All keywords required",
                        "priority": 2,
                    }
                )
            queries.append(
                {
                    "id": "q4_mesh",
                    "query": f"({topic})[MeSH Terms]",
                    "purpose": "Unverified MeSH candidate",
                    "priority": 2,
                }
            )
    return {
        "status": "partial",
        "generation_mode": "basic_fallback",
        "fallback_reason": fallback_reason,
        "topic": topic,
        "strategy": strategy,
        "spelling": None,
        "mesh_terms": [],
        "queries_count": len(queries),
        "suggested_queries": queries,
        "instruction": "Review the query materials, then execute unified_search; local query analysis cannot verify NCBI translation",
        "warnings": [
            "MeSH lookup and PubMed translation analysis were not available; suggested queries are unverified."
        ],
        "note": "Using explicit fallback generator (MeSH lookup unavailable)",
    }


DEFAULT_COOCCURRENCE_PHRASES = 2


async def attach_cooccurrence_candidates(
    materials: dict[str, Any],
    service: MeshCorrectionService | None,
    *,
    max_phrases: int = DEFAULT_COOCCURRENCE_PHRASES,
) -> dict[str, Any]:
    """Add data-driven MeSH candidates for ``unmapped_phrases`` to ``mesh_candidates``.

    Only phrases left unmapped by a completed exact MeSH lookup are tried,
    multi-word phrases first, at most ``max_phrases`` (NCBI cost per phrase:
    one evidence search, one MEDLINE fetch and two counts for each of up to
    ``policy.scored_candidates`` nominated headings, capped by the service's
    phrase budget). Entries carry ``reason="co_occurrence"`` with share and
    evidence; they are never added to ``mesh_terms`` or ``suggested_queries``.
    ``coverage["mesh_cooccurrence"]`` reports what was attempted and skipped.
    """
    coverage = materials.get("coverage")
    if not isinstance(coverage, dict):
        coverage = materials["coverage"] = {}
    raw_phrases = materials.get("unmapped_phrases")
    phrases = [phrase for phrase in raw_phrases if isinstance(phrase, str)] if isinstance(raw_phrases, list) else []
    mesh_status = coverage.get("mesh", {}).get("status") if isinstance(coverage.get("mesh"), dict) else None
    state: dict[str, Any] = {"status": "not_needed", "attempted": 0, "completed": 0, "failed": 0}
    if not phrases:
        coverage["mesh_cooccurrence"] = state
        return materials
    if service is None:
        coverage["mesh_cooccurrence"] = {**state, "status": "disabled"}
        return materials
    if mesh_status != "completed":
        coverage["mesh_cooccurrence"] = {**state, "status": "skipped", "reason": "exact MeSH lookup did not complete"}
        return materials
    try:
        suggestions = await service.suggest_for_phrases(phrases, max_phrases=max_phrases)
    except Exception as exc:
        logger.warning("Co-occurrence MeSH candidates failed (%s)", type(exc).__name__)
        coverage["mesh_cooccurrence"] = {**state, "status": "failed", "attempted": 1, "failed": 1}
        materials.setdefault("warnings", []).append("Co-occurrence MeSH candidates were unavailable.")
        return materials

    candidates = materials.setdefault("mesh_candidates", [])
    completed = failed = 0
    phrase_status: dict[str, str] = {}
    for report in suggestions.reports:
        phrase_status[report.phrase] = report.status
        if report.status == "failed":
            failed += 1
        else:
            completed += 1
        if report.candidates:
            candidates.append(cooccurrence_candidate_entry(report))
    attempted = len(suggestions.reports)
    coverage["mesh_cooccurrence"] = {
        "status": "completed" if not failed else "partial" if completed else "failed",
        "attempted": attempted,
        "completed": completed,
        "failed": failed,
        "phrases": phrase_status,
        "phrases_not_considered": list(suggestions.phrases_not_considered),
        "max_phrases": max_phrases,
        "budget": dict(suggestions.budget),
    }
    if suggestions.budget.get("truncated"):
        materials.setdefault("warnings", []).append(
            "Co-occurrence MeSH evidence was truncated by its NCBI request budget; see coverage.mesh_cooccurrence."
        )
    return materials
