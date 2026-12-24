"""
QueryAnalyzer - Intelligent Query Analysis for Multi-Source Search

This module analyzes user queries to determine:
1. Query complexity (simple keyword vs. complex clinical question)
2. Query intent (lookup, exploration, systematic review)
3. PICO elements (Population, Intervention, Comparison, Outcome)
4. Recommended search strategy and source selection

Architecture Decision:
    QueryAnalyzer is stateless and uses heuristics + patterns for analysis.
    It does NOT call any external APIs - pure local processing for speed.

    For MeSH expansion and synonym lookup, the existing generate_search_queries
    tool should be called separately.

Example:
    >>> analyzer = QueryAnalyzer()
    >>> result = analyzer.analyze("remimazolam vs propofol for ICU sedation")
    >>> result.complexity
    QueryComplexity.COMPLEX
    >>> result.pico
    {'P': 'ICU patients', 'I': 'remimazolam', 'C': 'propofol', 'O': 'sedation'}
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Literal


def _keyword_matches(query: str, keywords: set[str]) -> list[str]:
    """Match whole English keywords while retaining Chinese phrase detection."""
    lowered = query.lower()
    return [
        keyword
        for keyword in sorted(keywords)
        if (
            re.search(r"(?<!\w)" + re.escape(keyword.lower()) + r"(?!\w)", lowered)
            if keyword.isascii()
            else keyword.lower() in lowered
        )
    ]


class QueryComplexity(Enum):
    """
    Query complexity levels determining search strategy.

    SIMPLE: Single concept, direct lookup
        → PubMed only, title search
        Example: "PMID:12345678", "aspirin mechanism"

    MODERATE: Multiple concepts, standard search
        → PubMed + optional CrossRef
        Example: "diabetes treatment guidelines 2024"

    COMPLEX: Clinical question, comparison, PICO structure
        → Full multi-source search, parallel queries
        Example: "Is remimazolam better than propofol for ICU sedation?"

    AMBIGUOUS: Unclear intent, needs clarification
        → Exploratory search with broad sources
        Example: "cancer" (too broad)
    """

    SIMPLE = "simple"
    MODERATE = "moderate"
    COMPLEX = "complex"
    AMBIGUOUS = "ambiguous"


class QueryIntent(Enum):
    """
    User's search intent determining result presentation.

    LOOKUP: Find specific article(s) by identifier
        → Exact match, single result expected
        Example: "PMID:12345678", "doi:10.1000/example"

    EXPLORATION: General topic exploration
        → Diverse results, good for literature review start
        Example: "machine learning in anesthesia"

    COMPARISON: Compare interventions/treatments
        → Need studies comparing A vs B
        Example: "metformin vs glipizide for diabetes"

    SYSTEMATIC: Comprehensive search for systematic review
        → High recall, multiple strategies
        Example: PICO-structured clinical questions

    CITATION_TRACKING: Find related/citing articles
        → Citation network exploration
        Example: "papers citing PMID:12345678"

    AUTHOR_SEARCH: Find works by specific author
        → Author-focused search
        Example: "publications by John Smith Harvard"
    """

    LOOKUP = "lookup"
    EXPLORATION = "exploration"
    COMPARISON = "comparison"
    SYSTEMATIC = "systematic"
    CITATION_TRACKING = "citation_tracking"
    AUTHOR_SEARCH = "author_search"


@dataclass
class PICOElements:
    """
    PICO framework elements for clinical questions.

    PICO helps structure clinical questions:
    - P: Population/Patient/Problem
    - I: Intervention/Indicator
    - C: Comparison/Control
    - O: Outcome

    Optional extensions:
    - T: Timeframe
    - S: Study type
    """

    population: str | None = None
    intervention: str | None = None
    comparison: str | None = None
    outcome: str | None = None
    timeframe: str | None = None
    study_type: str | None = None

    @property
    def is_complete(self) -> bool:
        """Check if core PICO elements are present."""
        return bool(self.population and self.intervention and self.outcome)

    @property
    def has_comparison(self) -> bool:
        """Check if comparison element is present."""
        return bool(self.comparison)

    def to_dict(self) -> dict[str, str | None]:
        """Convert to dictionary."""
        return {
            "P": self.population,
            "I": self.intervention,
            "C": self.comparison,
            "O": self.outcome,
            "T": self.timeframe,
            "S": self.study_type,
        }


@dataclass
class ExtractedIdentifier:
    """Identifier extracted from query."""

    type: Literal["pmid", "doi", "pmc", "arxiv", "title"]
    value: str
    confidence: float = 1.0


# "X versus Y" reader for the PICO heuristic. A term is a run of content words
# between two boundaries that can only start or end a noun phrase; when either
# edge is unclear the reader returns nothing instead of a fragment.
_EFFECT_VERB = r"(?:reduc|improv|increas|decreas|prevent|lower|affect|caus|enhanc)(?:e|es|s)?"
_FUNCTION_WORDS = (
    "a|an|the|of|in|on|for|to|with|without|by|at|from|among|during|after|before|between|and|or|plus|but|than|as|when|"
    "vs|versus|compare|compared|comparing|do|does|did|is|are|was|were|be|can|could|will|would|should|"
    f"what|which|who|how|whether|that|{_EFFECT_VERB}"
)
_WORD_CHARS = r"[\w/+'’-]"
_CONTENT_WORD = rf"(?<!{_WORD_CHARS})(?!(?:{_FUNCTION_WORDS})(?!{_WORD_CHARS}))(?!(?:19|20)\d\d\b)\w{_WORD_CHARS}*"
_TERM = rf"{_CONTENT_WORD}(?:\s+{_CONTENT_WORD}){{0,3}}"
_VERSUS = r",?\s+(?:(?:as|when)\s+)?(?:vs\.?|versus|compared?\s+(?:to|with))\s+(?:(?:the|an?)\s+)?"
_COMPARATOR = (
    rf"(?P<comparison>{_TERM}(?:\s+of\s+care)?)"
    rf"(?P<rest>\s*$|\s*[?.,;:)].*|\s+(?:in|on|for|to|among|during|after|before|{_EFFECT_VERB})\s.*)"
)
_EFFECT_QUESTION_RE = re.compile(
    rf"\b(?:does|do|did|can|could|will|would)\s+(?:the\s+)?(?P<intervention>{_TERM})\s+{_EFFECT_VERB}\s+"
    rf"(?P<effect>[^?,;]+?){_VERSUS}{_COMPARATOR}",
    re.IGNORECASE | re.DOTALL,
)
# "safety of X versus Y" compares X; in "quality of life versus survival" the phrase starts earlier.
_MEASURE = (
    r"(?:effects?|efficacy|effectiveness|safety|accuracy|sensitivity|specificity|performance|superiority|"
    r"comparisons?|use|impact|role|benefits?|outcomes?)"
)
_COMPARISON_RE = re.compile(
    rf"(?:^\s*|[,;:(]\s*|\b(?:{_MEASURE}\s+of|the|an?|do|does|did|is|are|can|could|will|would|should|whether|how|comparing)\s+)"
    rf"(?P<intervention>{_TERM}){_VERSUS}{_COMPARATOR}",
    re.IGNORECASE | re.DOTALL,
)
_PHRASE_END = r"(?=\s+(?:{stops})\s|\s*[?.,;:)]|\s*$)"
_POPULATION_RE = re.compile(
    r"\b(?:in|among)\s+(?!\w+ing\s)(.+?)" + _PHRASE_END.format(stops="on|for|during"), re.IGNORECASE
)
_PURPOSE_RE = re.compile(
    r"\bfor\s+(?:(?:the|an?)\s+)?(.+?)" + _PHRASE_END.format(stops="on|in|among|during"), re.IGNORECASE
)
_OUTCOME_RE = re.compile(r"\bon\s+(.+?)" + _PHRASE_END.format(stops="for|in|among|during"), re.IGNORECASE)
# "for sedation" and "for preventing X" state what is to be achieved.
_OUTCOME_PURPOSE_RE = re.compile(
    r"(?!.*\b(?:patients?|adults?|children|infants|neonates|women|men|people)\b)"
    r"(?:(?:prevent|reduc|improv|lower|increas|decreas|control|maintain|achiev|revers|avoid|reliev|minimi[sz])ing\s.+|"
    r"(?:[\w-]+\s+){0,2}"
    r"(?:prevention|prophylaxis|sedation|analgesia|relief|reversal|reduction|control)(?:\s+of\s.+)?)$",
    re.IGNORECASE,
)
# "for treating X" and "for detection of X" name an activity, neither who was treated nor what was measured.
_ACTIVITY_RE = re.compile(r"(?:\w+ing|treatment|management|diagnosis|detection)(?![\w-])", re.IGNORECASE)
# "early" in "early versus late tracheostomy" lacks the noun it describes.
_BARE_MODIFIER_RE = re.compile(
    r"early|late|immediate|delayed|single|dual|double|triple|multiple|high|low|short|long|standard|routine|"
    r"intensive|conservative|liberal|restrictive|oral|intravenous|topical|[\w-]+-(?:dose|course|term|flow|intensity)",
    re.IGNORECASE,
)
# "patients on dialysis" names who was treated, not what was measured.
_ONGOING_TREATMENT_RE = re.compile(r"dialysis|ventilat|therapy|treatment|anticoag|oxygen|ecmo|insulin", re.IGNORECASE)
_MIN_PICO_SPAN_CHARS = 3


def _comparison_pico(query: str) -> PICOElements | None:
    """Read I and C, and P and O when stated, from one unambiguous comparison."""
    match = _EFFECT_QUESTION_RE.search(query) or _COMPARISON_RE.search(query)
    if match is None:
        return None
    spans = match.groupdict()
    intervention, comparison, rest = spans["intervention"], spans["comparison"], spans["rest"]
    words = comparison.split()
    if min(len(intervention), len(comparison)) < _MIN_PICO_SPAN_CHARS:
        return None
    if _BARE_MODIFIER_RE.fullmatch(intervention) or _BARE_MODIFIER_RE.fullmatch(comparison):
        return None
    # Keyword queries ("X vs Y delirium elderly") do not show where Y ends.
    open_ended = len(words) > 2 and not rest.strip() and " of " not in comparison
    if open_ended or (len(words) > 1 and words[0].casefold() == "placebo"):
        return None

    effect = spans.get("effect") or ""
    context = f"{effect} {rest}"
    population = _POPULATION_RE.search(context)
    purpose = _PURPOSE_RE.search(rest)
    outcome = _OUTCOME_RE.search(rest)
    pico = PICOElements(intervention=intervention, comparison=comparison)
    if effect:
        pico.outcome = re.split(r"\s+(?:in|among|for|during)\s", effect, maxsplit=1, flags=re.IGNORECASE)[0].strip()
    elif outcome:
        if _ONGOING_TREATMENT_RE.search(outcome.group(1)):
            population = purpose = None
        else:
            pico.outcome = outcome.group(1)
    if population:
        pico.population = population.group(1)
    if purpose:
        before_population = population is not None and rest.find(population.group()) > purpose.start()
        if _OUTCOME_PURPOSE_RE.match(purpose.group(1)):
            pico.outcome = pico.outcome or purpose.group(1)
        elif not before_population and not _ACTIVITY_RE.match(purpose.group(1)):
            # "for sepsis in neonates" keeps the population and names no outcome.
            # After "in Z", the "for" phrase may still describe Z (surgery for cancer).
            pico.population = purpose.group(1) if population is None else None
    return pico


@dataclass
class AnalyzedQuery:
    """
    Result of query analysis.

    Contains all information needed to dispatch search to appropriate sources.
    """

    # Original query
    original_query: str

    # Normalized/cleaned query
    normalized_query: str

    # Analysis results
    complexity: QueryComplexity
    intent: QueryIntent

    # PICO elements (if detected)
    pico: PICOElements | None = None

    # Extracted identifiers (PMIDs, DOIs, etc.)
    identifiers: list[ExtractedIdentifier] = field(default_factory=list)

    # Extracted keywords (significant terms)
    keywords: list[str] = field(default_factory=list)

    # Detected clinical question type (for PubMed Clinical Queries filter)
    clinical_category: Literal["therapy", "diagnosis", "prognosis", "etiology", "prediction"] | None = None

    # Year constraints detected
    year_from: int | None = None
    year_to: int | None = None

    # Recommended sources (ordered by priority)
    recommended_sources: list[str] = field(default_factory=list)

    # Recommended search strategies
    recommended_strategies: list[str] = field(default_factory=list)

    # Confidence score (0-1)
    confidence: float = 0.5

    # Image search recommendation
    image_search_recommended: bool = False
    image_search_reason: str = ""

    # Additional metadata
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        """Convert to dictionary for JSON serialization."""
        return {
            "original_query": self.original_query,
            "normalized_query": self.normalized_query,
            "complexity": self.complexity.value,
            "intent": self.intent.value,
            "pico": self.pico.to_dict() if self.pico else None,
            "identifiers": [{"type": i.type, "value": i.value, "confidence": i.confidence} for i in self.identifiers],
            "keywords": self.keywords,
            "clinical_category": self.clinical_category,
            "year_constraints": {
                "from": self.year_from,
                "to": self.year_to,
            },
            "recommended_sources": self.recommended_sources,
            "recommended_strategies": self.recommended_strategies,
            "confidence": self.confidence,
            "image_search_recommended": self.image_search_recommended,
            "image_search_reason": self.image_search_reason,
        }


class QueryAnalyzer:
    """
    Intelligent query analyzer for multi-source search.

    Analyzes user queries to determine:
    - Complexity level
    - Search intent
    - PICO elements (for clinical questions)
    - Recommended sources and strategies

    Usage:
        analyzer = QueryAnalyzer()
        result = analyzer.analyze("remimazolam vs propofol in ICU")

        print(result.complexity)  # QueryComplexity.COMPLEX
        print(result.intent)      # QueryIntent.COMPARISON
        print(result.pico)        # PICOElements(...)

    Note:
        QueryAnalyzer is purely local - no API calls.
        For MeSH expansion, use generate_search_queries tool.
    """

    # Identifier patterns
    PMID_PATTERN = re.compile(r"(?<![\w./])(?:PMID[:\s]+([1-9][0-9]{0,19})|([1-9][0-9]{6,7}))(?![\w.])", re.IGNORECASE)
    DOI_PATTERN = re.compile(r"(?:doi[:\s]?)?(10\.\d{4,}/[^\s]+)", re.IGNORECASE)
    PMC_PATTERN = re.compile(r"(?<!\w)PMC\s?([1-9][0-9]{0,19})(?!\w)", re.IGNORECASE)
    ARXIV_PATTERN = re.compile(r"(?:arxiv[:\s]?)?([\d]{4}\.[\d]{4,5}(?:v\d+)?)", re.IGNORECASE)

    # Year patterns
    YEAR_PATTERN = re.compile(r"\b(19\d{2}|20[0-3]\d)\b")
    YEAR_RANGE_PATTERN = re.compile(r"\b(19\d{2}|20[0-3]\d)\s*(?:[-–]|to)\s*(19\d{2}|20[0-3]\d)\b", re.IGNORECASE)
    RECENT_PATTERN = re.compile(r"\b(recent|last\s+\d+\s+years?|past\s+\d+\s+years?)\b", re.IGNORECASE)

    # Comparison keywords
    COMPARISON_KEYWORDS = {
        "vs",
        "versus",
        "compared",
        "comparison",
        "comparing",
        "better",
        "worse",
        "superior",
        "inferior",
        "equivalent",
        "vs.",
        "v.",
        "or",
        "and",
        "比較",
        "相比",
        "優於",
        "劣於",
    }

    # Clinical question keywords
    CLINICAL_THERAPY_KEYWORDS = {
        "treatment",
        "therapy",
        "intervention",
        "effect",
        "efficacy",
        "effective",
        "治療",
        "療效",
        "治療效果",
    }
    CLINICAL_DIAGNOSIS_KEYWORDS = {
        "diagnosis",
        "diagnostic",
        "sensitivity",
        "specificity",
        "accuracy",
        "診斷",
        "敏感度",
        "特異度",
    }
    CLINICAL_PROGNOSIS_KEYWORDS = {
        "prognosis",
        "outcome",
        "survival",
        "mortality",
        "risk",
        "prediction",
        "預後",
        "存活",
        "死亡率",
    }
    CLINICAL_ETIOLOGY_KEYWORDS = {
        "cause",
        "etiology",
        "aetiology",
        "pathogenesis",
        "mechanism",
        "association",
        "risk factor",
        "病因",
        "機轉",
    }

    # PICO indicator patterns
    PICO_POPULATION_INDICATORS = {
        "in",
        "among",
        "for",
        "with",
        "患者",
        "病人",
        "患有",
    }
    PICO_INTERVENTION_INDICATORS = {
        "using",
        "with",
        "receiving",
        "given",
        "administered",
        "使用",
        "給予",
        "接受",
    }
    PICO_COMPARISON_INDICATORS = {
        "vs",
        "versus",
        "compared to",
        "compared with",
        "or",
        "相比",
        "對比",
        "比較",
    }
    PICO_OUTCOME_INDICATORS = {
        "on",
        "effect on",
        "impact on",
        "outcome",
        "result",
        "對",
        "影響",
        "效果",
    }

    # Image search intent keywords
    IMAGE_INTENT_KEYWORDS = {
        "image",
        "images",
        "picture",
        "photo",
        "scan",
        "scans",
        "x-ray",
        "xray",
        "radiograph",
        "ct scan",
        "mri",
        "microscopy",
        "histology",
        "pathology",
        "biopsy",
        "figure",
        "diagram",
        "illustration",
        "clinical photo",
        "endoscopy",
        "fundoscopy",
        "圖片",
        "影像",
        "X光",
        "顯微鏡",
        "組織學",
        "切片",
    }

    # Visual anatomy keywords (implicit image intent)
    VISUAL_ANATOMY_KEYWORDS = {
        "fracture",
        "pneumonia",
        "pneumothorax",
        "effusion",
        "nodule",
        "mass",
        "opacity",
        "consolidation",
        "stenosis",
        "aneurysm",
        "calcification",
        "skin lesion",
        "rash",
        "wound",
        "ulcer",
    }

    # Study type keywords
    STUDY_TYPE_KEYWORDS = {
        "rct": "Randomized Controlled Trial",
        "randomized": "Randomized Controlled Trial",
        "meta-analysis": "Meta-Analysis",
        "systematic review": "Systematic Review",
        "cohort": "Cohort Study",
        "case-control": "Case-Control Study",
        "observational": "Observational Study",
        "clinical trial": "Clinical Trial",
    }

    def analyze(self, query: str) -> AnalyzedQuery:
        """
        Analyze a search query.

        Args:
            query: User's search query

        Returns:
            AnalyzedQuery with analysis results
        """
        # Normalize query
        normalized = self._normalize_query(query)

        # Extract identifiers
        identifiers = self._extract_identifiers(query)

        # Extract year constraints
        year_from, year_to = self._extract_year_constraints(query)

        # Detect intent
        intent = self._detect_intent(normalized, identifiers)

        # Extract keywords
        keywords = self._extract_keywords(normalized)

        # Detect PICO elements
        pico = self._detect_pico(normalized)

        # Detect clinical category
        clinical_category = self._detect_clinical_category(normalized)

        # Determine complexity
        complexity = self._determine_complexity(normalized, identifiers, pico, keywords)

        # Recommend sources
        sources = self._recommend_sources(complexity, intent, pico)

        # Recommend strategies
        strategies = self._recommend_strategies(complexity, intent, pico)

        # Detect image search intent
        image_recommended, image_reason = self._detect_image_intent(normalized, keywords)

        # Calculate confidence
        confidence = self._calculate_confidence(identifiers, pico, clinical_category, keywords)

        return AnalyzedQuery(
            original_query=query,
            normalized_query=normalized,
            complexity=complexity,
            intent=intent,
            pico=pico,
            identifiers=identifiers,
            keywords=keywords,
            clinical_category=clinical_category,
            year_from=year_from,
            year_to=year_to,
            recommended_sources=sources,
            recommended_strategies=strategies,
            confidence=confidence,
            image_search_recommended=image_recommended,
            image_search_reason=image_reason,
        )

    def _normalize_query(self, query: str) -> str:
        """Normalize query string."""
        # Strip whitespace
        query = query.strip()

        # Normalize whitespace
        return re.sub(r"\s+", " ", query)

        # Don't lowercase (preserve case for identifiers)

    def _extract_identifiers(self, query: str) -> list[ExtractedIdentifier]:
        """Extract identifiers (PMID, DOI, etc.) from query."""
        found: list[tuple[int, ExtractedIdentifier]] = []
        occupied: list[tuple[int, int]] = []
        patterns: list[tuple[Literal["pmid", "doi", "pmc", "arxiv", "title"], re.Pattern[str]]] = [
            ("doi", self.DOI_PATTERN),
            ("pmc", self.PMC_PATTERN),
            ("arxiv", self.ARXIV_PATTERN),
            ("pmid", self.PMID_PATTERN),
        ]
        for kind, pattern in patterns:
            for match in pattern.finditer(query):
                if any(match.start() < end and match.end() > start for start, end in occupied):
                    continue
                value = match.group(1) or match.group(2)
                if kind == "pmc":
                    value = f"PMC{value}"
                found.append((match.start(), ExtractedIdentifier(type=kind, value=value)))
                occupied.append(match.span())
        return [identifier for _, identifier in sorted(found, key=lambda item: item[0])]

    def _extract_year_constraints(self, query: str) -> tuple[int | None, int | None]:
        """Extract year constraints from query."""
        year_from = None
        year_to = None
        for pattern in (self.DOI_PATTERN, self.PMC_PATTERN, self.ARXIV_PATTERN, self.PMID_PATTERN):
            query = pattern.sub(" ", query)

        # Check for year range
        range_match = self.YEAR_RANGE_PATTERN.search(query)
        if range_match:
            year_from = int(range_match.group(1))
            year_to = int(range_match.group(2))
            return year_from, year_to

        # Check for "recent" or "last N years"
        recent_match = self.RECENT_PATTERN.search(query)
        if recent_match:
            # Default to last 5 years
            import datetime

            current_year = datetime.datetime.now(tz=datetime.timezone.utc).year
            count = re.search(r"[0-9]+", recent_match.group(0))
            years_back = int(count.group(0)) if count else 5
            year_from = max(1, current_year - years_back)
            year_to = current_year
            return year_from, year_to

        # Check for single year mentions
        years = []
        for match in self.YEAR_PATTERN.finditer(query):
            years.append(int(match.group(1)))

        if years:
            # If single year mentioned, use as lower bound
            if len(years) == 1:
                year_from = years[0]
            else:
                year_from = min(years)
                year_to = max(years)

        return year_from, year_to

    def _detect_intent(self, query: str, identifiers: list[ExtractedIdentifier]) -> QueryIntent:
        """Detect user's search intent."""
        query_lower = query.lower()

        if _keyword_matches(query_lower, {"citing", "cited by", "related to", "引用"}):
            return QueryIntent.CITATION_TRACKING
        if identifiers:
            return QueryIntent.LOOKUP
        if _keyword_matches(query_lower, {"author", "publications by", "papers by", "作者"}):
            return QueryIntent.AUTHOR_SEARCH

        # Explicit systematic intent takes precedence over comparison wording.
        if _keyword_matches(query_lower, {"systematic", "meta-analysis", "pico", "系統性"}):
            return QueryIntent.SYSTEMATIC
        if _keyword_matches(query_lower, self.COMPARISON_KEYWORDS):
            return QueryIntent.COMPARISON

        # Default: EXPLORATION
        return QueryIntent.EXPLORATION

    def _extract_keywords(self, query: str) -> list[str]:
        """Extract significant keywords from query."""
        # Remove common stop words
        stop_words = {
            "a",
            "an",
            "the",
            "is",
            "are",
            "was",
            "were",
            "be",
            "been",
            "in",
            "on",
            "at",
            "for",
            "to",
            "of",
            "and",
            "or",
            "with",
            "by",
            "from",
            "as",
            "that",
            "which",
            "this",
            "these",
            "what",
            "how",
            "why",
            "when",
            "where",
            "who",
            "can",
            "could",
            "would",
            "should",
            "may",
            "might",
            "have",
            "has",
            "had",
            "do",
            "does",
            "did",
            "的",
            "是",
            "在",
            "和",
            "與",
            "或",
            "對",
            "於",
        }

        # Tokenize (simple word split)
        query = re.sub(r"\[[^\]]*\]", " ", query)
        words = re.findall(r"\b[a-zA-Z\u4e00-\u9fff][\w-]*\b", query)

        # Filter stop words and short words
        keywords = [word for word in words if word.lower() not in stop_words and len(word) >= 2]

        return keywords[:10]  # Limit to top 10

    def _detect_pico(self, query: str) -> PICOElements | None:
        """
        Detect PICO elements from query.

        This is heuristic metadata only. The agent is responsible for
        clinical PICO extraction; validate_pico_plan validates agent-provided
        structured P/I/C/O and hands off to the PICO pipeline.
        """
        query_lower = query.lower()

        # Quick check: Does it look like a clinical question?
        has_comparison = bool(_keyword_matches(query_lower, self.COMPARISON_KEYWORDS))
        has_clinical = any(
            kw in query_lower for kw in self.CLINICAL_THERAPY_KEYWORDS | self.CLINICAL_DIAGNOSIS_KEYWORDS
        )

        if not (has_comparison or has_clinical):
            return None

        return _comparison_pico(query)

    def _detect_clinical_category(
        self, query: str
    ) -> Literal["therapy", "diagnosis", "prognosis", "etiology", "prediction"] | None:
        """Detect clinical question category for PubMed Clinical Queries."""
        query_lower = query.lower()

        # Check each category
        if any(kw in query_lower for kw in self.CLINICAL_THERAPY_KEYWORDS):
            return "therapy"
        if any(kw in query_lower for kw in self.CLINICAL_DIAGNOSIS_KEYWORDS):
            return "diagnosis"
        if any(kw in query_lower for kw in self.CLINICAL_PROGNOSIS_KEYWORDS):
            return "prognosis"
        if any(kw in query_lower for kw in self.CLINICAL_ETIOLOGY_KEYWORDS):
            return "etiology"

        return None

    def _determine_complexity(
        self,
        query: str,
        identifiers: list[ExtractedIdentifier],
        pico: PICOElements | None,
        keywords: list[str],
    ) -> QueryComplexity:
        """Determine query complexity level."""
        query_lower = query.lower()

        # SIMPLE: Direct identifier lookup
        if identifiers and len(keywords) < 3:
            return QueryComplexity.SIMPLE

        # AMBIGUOUS: Very broad single term
        if len(keywords) == 1 and keywords[0].lower() in {
            "cancer",
            "diabetes",
            "heart",
            "brain",
            "treatment",
            "癌症",
            "糖尿病",
            "心臟",
            "大腦",
            "治療",
        }:
            return QueryComplexity.AMBIGUOUS

        # SIMPLE: Very short query (1-2 words) without comparison
        if len(keywords) <= 2 and not pico:
            # Check if it's a genuine comparison (e.g., "A vs B")
            has_real_comparison = bool(re.search(r"\b\w+\s+(?:vs\.?|versus)\s+\w+", query_lower))
            if not has_real_comparison:
                return QueryComplexity.SIMPLE

        # COMPLEX: Has PICO structure with at least intervention AND (comparison OR outcome)
        if pico and pico.intervention and (pico.comparison or pico.outcome):
            return QueryComplexity.COMPLEX

        # COMPLEX: Has genuine comparison structure (A vs B pattern, not just "vs" anywhere)
        # Must have actual entities on both sides
        comparison_match = re.search(
            r"\b(\w{3,})\s+(?:vs\.?|versus|compared?\s+(?:to|with))\s+(\w{3,})",
            query_lower,
        )
        if comparison_match:
            # Only COMPLEX if both sides are substantive words (not "the vs that")
            left = comparison_match.group(1)
            right = comparison_match.group(2)
            stopwords = {"the", "this", "that", "with", "and", "for", "from"}
            if left not in stopwords and right not in stopwords:
                return QueryComplexity.COMPLEX

        # MODERATE: Default for multi-term queries (3+ keywords)
        if len(keywords) >= 3:
            return QueryComplexity.MODERATE

        # Default: SIMPLE for 2-keyword queries without special structure
        return QueryComplexity.SIMPLE

    def _recommend_sources(
        self,
        complexity: QueryComplexity,
        intent: QueryIntent,
        pico: PICOElements | None,
    ) -> list[str]:
        """Recommend data sources based on analysis."""

        # LOOKUP: Just need primary source
        if intent == QueryIntent.LOOKUP:
            return ["pubmed", "crossref"]

        # SIMPLE: PubMed + optional CrossRef for DOI enrichment
        if complexity == QueryComplexity.SIMPLE:
            return ["pubmed"]

        # COMPLEX/SYSTEMATIC: Full multi-source
        if complexity in (QueryComplexity.COMPLEX, QueryComplexity.AMBIGUOUS):
            return ["pubmed", "crossref", "openalex", "semantic_scholar"]

        # MODERATE: PubMed + one alternative
        return ["pubmed", "crossref"]

    def _recommend_strategies(
        self,
        complexity: QueryComplexity,
        intent: QueryIntent,
        pico: PICOElements | None,
    ) -> list[str]:
        """Recommend search strategies based on analysis."""
        strategies = []

        # LOOKUP: Direct identifier search
        if intent == QueryIntent.LOOKUP:
            return ["direct_lookup"]

        if intent == QueryIntent.CITATION_TRACKING:
            return ["citing", "references", "related"]

        # COMPARISON: Need comparison-focused search
        if intent == QueryIntent.COMPARISON:
            strategies = ["pico_search", "comparison_filter"]
            if pico:
                strategies.append("mesh_expansion")
            return strategies

        # SYSTEMATIC: Comprehensive strategies
        if intent == QueryIntent.SYSTEMATIC:
            return [
                "pico_search",
                "mesh_expansion",
                "title_abstract",
                "clinical_queries",
            ]

        # Default strategies
        if complexity == QueryComplexity.COMPLEX:
            strategies = ["mesh_expansion", "title_abstract", "clinical_queries"]
        elif complexity == QueryComplexity.AMBIGUOUS:
            strategies = ["broad_search", "faceted_search"]
        else:
            strategies = ["relevance_search"]

        return strategies

    def _detect_image_intent(self, query: str, keywords: list[str]) -> tuple[bool, str]:
        """
        Detect if the query has image search intent.

        Returns:
            (is_recommended, reason) tuple
        """
        query_lower = query.lower()
        reasons: list[str] = []

        # Check explicit image keywords
        image_hits = _keyword_matches(query_lower, self.IMAGE_INTENT_KEYWORDS)
        if image_hits:
            reasons.append(f"影像關鍵字: {', '.join(image_hits[:3])}")

        # Check visual anatomy keywords (weaker signal)
        anatomy_hits = _keyword_matches(query_lower, self.VISUAL_ANATOMY_KEYWORDS)
        if anatomy_hits:
            reasons.append(f"視覺解剖關鍵字: {', '.join(anatomy_hits[:3])}")

        # Score: explicit image keywords are strong, anatomy is moderate
        score = len(image_hits) * 2 + len(anatomy_hits)

        if score >= 2:
            return True, "; ".join(reasons)
        return False, ""

    def _calculate_confidence(
        self,
        identifiers: list[ExtractedIdentifier],
        pico: PICOElements | None,
        clinical_category: str | None,
        keywords: list[str],
    ) -> float:
        """Calculate confidence in analysis (0-1)."""
        confidence = 0.5  # Base confidence

        # Boost for identifiers
        if identifiers:
            confidence += 0.3

        # Boost for complete PICO
        if pico and pico.is_complete:
            confidence += 0.2
        elif pico:
            confidence += 0.1

        # Boost for clinical category detection
        if clinical_category:
            confidence += 0.1

        # Boost for meaningful keywords
        if len(keywords) >= 3:
            confidence += 0.1

        return min(confidence, 1.0)
