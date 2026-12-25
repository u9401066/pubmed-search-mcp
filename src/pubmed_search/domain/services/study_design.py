"""Deterministic study-design labels from PubMed indexing.

PubMed ``PublicationType`` values (the MeSH Publication Characteristics
vocabulary) are the primary source. MeSH study-design descriptors such as
``Cohort Studies`` or ``Prospective Studies`` only refine an observational
label or label a record whose publication types carry no design. Title and
abstract text patterns are a disclosed fallback for records PubMed has not yet
indexed with a design; such labels are always marked heuristic. One statement
outranks indexing: a paper that says it randomized its own participants is a
trial even when PubMed types it otherwise. Where indexing rules randomization
out (case reports, ``Retrospective Studies``), only the title is believed.
Protocols, publication notices (errata, retractions, expressions of concern) and
comments report no results of their own, so they are never labelled as the
completed design they describe. PubMed tags many comments and protocols only
"Journal Article" at first; their titles, and an abstract in the future tense,
say what they are.

The classifier is pure and order-independent with respect to its inputs so the
same record always receives the same label across revisions.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

STUDY_DESIGN_SCHEMA_VERSION = "study-design-label/v1"

#: Label basis values, from strongest to weakest.
BASIS_PUBLICATION_TYPE = "pubmed_publication_type"
BASIS_MESH = "mesh_study_design_descriptor"
BASIS_TEXT = "text_pattern_heuristic"
BASIS_NOT_INDEXED = "publication_type_without_design"
BASIS_UNAVAILABLE = "no_indexing_metadata"
#: Suggested by the optional decision model for a record nothing else classified.
BASIS_MODEL = "decision_model"
#: Predicted by the local classifier trained on the population's own indexed records.
BASIS_LEARNED = "local_classifier"

INDEXED_BASES = frozenset({BASIS_PUBLICATION_TYPE, BASIS_MESH})

#: Design families used to judge whether a text heuristic contradicts indexing.
FAMILY_TRIAL = "trial"
FAMILY_SYNTHESIS = "evidence_synthesis"
FAMILY_GUIDANCE = "guidance"
FAMILY_OBSERVATIONAL = "observational"
FAMILY_REVIEW = "review"
FAMILY_CASE_REPORT = "case_report"
FAMILY_COMMENTARY = "commentary"
FAMILY_PROTOCOL = "protocol"
FAMILY_NOTICE = "publication_notice"
FAMILY_OTHER = "other"
FAMILY_UNSPECIFIED = "unspecified"

_MAX_TEXT_CHARS = 20_000


@dataclass(frozen=True)
class StudyDesign:
    """One study-design label and the indexing evidence behind it.

    Attributes:
        key: Stable machine key, e.g. ``rct`` or ``observational``.
        label: Human-readable design label.
        family: Coarse design family used for consistency checks.
        basis: Where the label came from (see the ``BASIS_*`` constants).
        matched: Publication types, descriptors, or text phrases that matched.
        qualifiers: Refinements such as ``pragmatic`` or ``prospective``.
        flags: Integrity notices such as ``retracted``.
        indexed_publication_types: Design-relevant PubMed types present on the
            record, kept when a heuristic refines a coarser indexed type.
    """

    key: str
    label: str
    family: str
    basis: str
    matched: tuple[str, ...] = ()
    qualifiers: tuple[str, ...] = ()
    flags: tuple[str, ...] = ()
    indexed_publication_types: tuple[str, ...] = ()

    @property
    def heuristic(self) -> bool:
        """Whether the label comes from text patterns rather than indexing."""
        return self.basis == BASIS_TEXT

    @property
    def indexed(self) -> bool:
        """Whether PubMed indexing (publication type or MeSH) supports the label."""
        return self.basis in INDEXED_BASES

    @property
    def classified(self) -> bool:
        """Whether any design (indexed or heuristic) was recognized."""
        return self.family != FAMILY_UNSPECIFIED

    @property
    def display_label(self) -> str:
        """Return the label with qualifiers, integrity flags and heuristic marker."""
        label = self.label
        if self.qualifiers:
            label += f" ({', '.join(self.qualifiers)})"
        if "retracted" in self.flags:
            label += " [RETRACTED]"
        if self.heuristic:
            label += " [heuristic]"
        if self.model_derived:
            label += " [model]"
        if self.learned:
            label += " [learned]"
        return label

    @property
    def model_derived(self) -> bool:
        """Whether the optional decision model, not indexing or text, supplied the label."""
        return self.basis == BASIS_MODEL

    @property
    def learned(self) -> bool:
        """Whether the local classifier trained on indexed records of the population supplied the label."""
        return self.basis == BASIS_LEARNED

    def to_dict(self) -> dict[str, Any]:
        """Serialize for durable Chronicle provenance."""
        return {
            "schema_version": STUDY_DESIGN_SCHEMA_VERSION,
            "key": self.key,
            "label": self.label,
            "display_label": self.display_label,
            "family": self.family,
            "basis": self.basis,
            "indexed": self.indexed,
            "heuristic": self.heuristic,
            "matched": list(self.matched),
            "qualifiers": list(self.qualifiers),
            "flags": list(self.flags),
            "indexed_publication_types": list(self.indexed_publication_types),
            **({"model_derived": True} if self.model_derived else {}),
            **({"learned": True} if self.learned else {}),
        }


@dataclass(frozen=True)
class _TypeRule:
    key: str
    label: str
    family: str
    publication_types: frozenset[str]


def _types(*values: str) -> frozenset[str]:
    return frozenset(value.casefold() for value in values)


_NOTICE_TYPES = _types(
    "Published Erratum",
    "Retraction Notice",
    "Retraction of Publication",  # name before the NLM rename; cached records keep it
    "Expression of Concern",
)
_PROTOCOL_TYPES = _types("Clinical Trial Protocol")

# Precedence matters: the first rule with a matching publication type wins. A
# notice or protocol outranks the design types it carries: an erratum to an RCT
# or a protocol indexed as an RCT reports no trial results.
_PUBLICATION_TYPE_RULES: tuple[_TypeRule, ...] = (
    _TypeRule("notice", "Publication Notice", FAMILY_NOTICE, _NOTICE_TYPES),
    _TypeRule("trial_protocol", "Clinical Trial Protocol", FAMILY_PROTOCOL, _PROTOCOL_TYPES),
    _TypeRule("guideline", "Guideline", FAMILY_GUIDANCE, _types("Practice Guideline", "Guideline")),
    _TypeRule(
        "consensus",
        "Consensus Statement",
        FAMILY_GUIDANCE,
        _types("Consensus Development Conference", "Consensus Development Conference, NIH", "Consensus Statement"),
    ),
    _TypeRule("meta_analysis", "Meta-Analysis", FAMILY_SYNTHESIS, _types("Meta-Analysis", "Network Meta-Analysis")),
    _TypeRule("systematic_review", "Systematic Review", FAMILY_SYNTHESIS, _types("Systematic Review")),
    _TypeRule(
        "rct",
        "Randomized Controlled Trial",
        FAMILY_TRIAL,
        _types("Randomized Controlled Trial", "Randomized Controlled Trial, Veterinary"),
    ),
    _TypeRule(
        "clinical_trial",
        "Clinical Trial",
        FAMILY_TRIAL,
        _types(
            "Clinical Trial",
            "Clinical Trial, Phase I",
            "Clinical Trial, Phase II",
            "Clinical Trial, Phase III",
            "Clinical Trial, Phase IV",
            "Controlled Clinical Trial",
            "Pragmatic Clinical Trial",
            "Adaptive Clinical Trial",
            "Equivalence Trial",
            "Clinical Trial, Veterinary",
        ),
    ),
    _TypeRule(
        "observational",
        "Observational Study",
        FAMILY_OBSERVATIONAL,
        _types("Observational Study", "Observational Study, Veterinary", "Twin Study"),
    ),
    _TypeRule("case_report", "Case Report", FAMILY_CASE_REPORT, _types("Case Reports")),
    _TypeRule("validation_study", "Validation Study", FAMILY_OTHER, _types("Validation Study")),
    _TypeRule("evaluation_study", "Evaluation Study", FAMILY_OTHER, _types("Evaluation Study")),
    _TypeRule("scoping_review", "Scoping Review", FAMILY_REVIEW, _types("Scoping Review")),
    _TypeRule("review", "Review", FAMILY_REVIEW, _types("Review")),
    _TypeRule("comparative_study", "Comparative Study", FAMILY_OTHER, _types("Comparative Study")),
    _TypeRule("multicenter_study", "Multicenter Study", FAMILY_OTHER, _types("Multicenter Study")),
    _TypeRule("editorial", "Editorial", FAMILY_COMMENTARY, _types("Editorial")),
    _TypeRule("comment", "Comment", FAMILY_COMMENTARY, _types("Comment")),
    _TypeRule("letter", "Letter", FAMILY_COMMENTARY, _types("Letter")),
    _TypeRule("news", "News", FAMILY_COMMENTARY, _types("News", "Newspaper Article", "Interview")),
    _TypeRule("preprint", "Preprint", FAMILY_OTHER, _types("Preprint")),
)

_QUALIFIER_TYPES: dict[str, str] = {
    "pragmatic clinical trial": "pragmatic",
    "equivalence trial": "equivalence",
    "adaptive clinical trial": "adaptive",
    "controlled clinical trial": "controlled",
    "clinical trial, phase i": "Phase I",
    "clinical trial, phase ii": "Phase II",
    "clinical trial, phase iii": "Phase III",
    "clinical trial, phase iv": "Phase IV",
    "multicenter study": "multicenter",
    "network meta-analysis": "network",
}
_QUALIFIER_FAMILIES = frozenset({FAMILY_TRIAL, FAMILY_OBSERVATIONAL, FAMILY_SYNTHESIS, FAMILY_PROTOCOL})
#: Trial types a protocol may describe; kept as provenance and qualifiers.
_PROTOCOL_DESIGN_TYPES = _types(
    "Randomized Controlled Trial",
    "Clinical Trial",
    "Clinical Trial, Phase I",
    "Clinical Trial, Phase II",
    "Clinical Trial, Phase III",
    "Clinical Trial, Phase IV",
    "Controlled Clinical Trial",
    "Pragmatic Clinical Trial",
    "Adaptive Clinical Trial",
    "Equivalence Trial",
)

# MeSH design descriptors. "X as Topic" descriptors describe what a paper is
# about (for example a meta-analysis *of* trials) and are never used here.
_MESH_OBSERVATIONAL_QUALIFIERS: dict[str, str] = {
    "cohort studies": "cohort",
    "prospective studies": "prospective",
    "retrospective studies": "retrospective",
    "longitudinal studies": "longitudinal",
    "case-control studies": "case-control",
    "cross-sectional studies": "cross-sectional",
}
_MESH_PILOT = _types("Pilot Projects", "Feasibility Studies")

_FLAG_TYPES: dict[str, str] = {
    "retracted publication": "retracted",
    "expression of concern": "expression_of_concern",
}

_GENERIC_PUBLICATION_TYPES = _types(
    "Journal Article",
    "English Abstract",
    "Research Support, N.I.H., Extramural",
    "Research Support, N.I.H., Intramural",
    "Research Support, Non-U.S. Gov't",
    "Research Support, U.S. Gov't, P.H.S.",
    "Research Support, U.S. Gov't, Non-P.H.S.",
    "Research Support, American Recovery and Reinvestment Act",
    "Research Support, U.S. Gov't",
)


@dataclass(frozen=True)
class _TextRule:
    key: str
    label: str
    family: str
    pattern: re.Pattern[str]
    #: Whether the rule asserts genuine randomization (negations are rejected).
    randomized: bool = False


def _text_rule(key: str, label: str, family: str, pattern: str, *, randomized: bool = False) -> _TextRule:
    return _TextRule(key, label, family, re.compile(pattern, re.IGNORECASE), randomized)


_SENTENCE_MARKS = (". ", "? ", "! ", "; ")
_DASHES = r"[\s\-\u2010-\u2013]?"
_RANDOMIZATION = re.compile(r"randomi[sz]", re.IGNORECASE)
# "non-randomized", "quasi-randomised", "pseudo-randomized", "not randomized".
_NEGATED_RANDOMIZATION_PREFIX = re.compile(rf"(?:\b(?:non|quasi|pseudo){_DASHES}|\bnot\s+)$", re.IGNORECASE)
# Wording that refers to other studies rather than to the paper itself: a
# temporal or citing qualifier on a study noun ("a previous randomized trial",
# "recent meta-analyses"), a sentence-initial "Earlier,", or literature-search
# phrasing. A qualifier on patients ("previously treated adults") is not one.
_BACKGROUND_CUE = re.compile(
    r"\b(?:previous(?:ly)?|prior|earlier|recent(?:ly)?|past|published|existing|landmark|seminal|other)\s+"
    r"(?:[\w-]+\s+){0,3}?(?:trials?|stud(?:y|ies)|meta-?\s?analys[ie]s|(?:systematic\s+)?reviews?|work|"
    r"research|reports?|literature|evidence|data|RCTs?)\b"
    r"|\b(?:earlier|previously|recently)\s*,"
    r"|\b(?:trials|studies|RCTs)\s+(?:in\s+which|where|that)\b|\bwe\s+searched\b"
    r"|\b(?:has|have)\s+been\s+(?:shown|reported|demonstrated|suggested)\b",
    re.IGNORECASE,
)


#: Hyphen, non-breaking hyphen, figure dash and minus sign, all written for "-".
_HYPHENS = dict.fromkeys((0x2010, 0x2011, 0x2012, 0x2013, 0x2212), "-")


def _plain(text: str) -> str:
    """*text* with one kind of hyphen, on one line, as the patterns expect it."""
    return " ".join(text.translate(_HYPHENS).split())


def negated_randomization(text: str, start: int, end: int) -> bool:
    """Whether a randomization word inside ``text[start:end]`` is negated."""
    for match in _RANDOMIZATION.finditer(text, start, end):
        if _NEGATED_RANDOMIZATION_PREFIX.search(text[max(0, match.start() - 8) : match.start()]):
            return True
    return False


# Papers that use a trial without being its report.
_DERIVED_FROM_TRIAL = re.compile(
    r"\b(?:secondary|post[\s-]?hoc|ancillary|pooled|sub-?group|mediation|moderat\w+|cost\S*|economic)\s+"
    r"(?:[\w-]+,?\s+){0,3}?(?:analys[ie]s|evaluation|study|data)\b|\bexploratory\s+analys[ie]s\b"
    r"|\b(?:re-?|meta-?\s?)analys[ie]s\b|\bsub-?stud(?:y|ies)\b|(?<!randomi[sz]ed\s)\bcohorts?\b|\bobservational\b"
    r"|\b(?:data|participants|patients|samples|lessons)\s+(?:\w+\s+)?(?:from|of|in)\s+(?:an?|the|\w+)\s+"
    r"(?:[\w-]+,?\s+){0,6}?(?:(?<!were )randomi[sz]ed[\s,-]+(?:[\w-]+,?\s+){0,4}?(?:trials?|stud(?:y|ies))|RCTs?)\b"
    r"|\b(?:(?:nested|embedded)\s+in|within|(?<!based\s)on)\s+(?:an?|the)\s+"
    r"(?:[\w-]+,?\s+){0,6}?randomi[sz]ed\b|\bsurvey\b|\bcross-sectional\b"
    r"|\b(?:feasibility|acceptability|design|methodology|reporting|quality)\s+of\s+(?:[\w-]+\s+){0,3}randomi[sz]ed\b"
    r"|\b(?:commentary|critique|appraisal|reviews?(?!\s+board))\b|\bmendelian\b",
    re.IGNORECASE,
)
# Said once anywhere in an abstract, these settle what its "were randomly divided" means.
_ANALYSES_EXISTING_DATA = re.compile(
    r"\b(?:this|the\s+present|(?:performed|conducted|is|was)\s+an?)\s+(?:[\w-]+,?\s+){0,4}?"
    r"(?:secondary|post[\s-]?hoc|pooled)\s+(?:[\w-]+\s+){0,2}?analys[ie]s\b"
    r"|\bnested\s+(?:with)?in\s+(?:an?|the)\s+(?:[\w-]+,?\s+){0,6}?(?:trial|RCT)\b"
    r"|\bretrospective(?:ly)?\s+(?:[\w-]+,?\s+){0,3}?(?:study|analy\w+|review\w*|collected|enrolled|included)\b",
    re.IGNORECASE,
)
# A trial that is planned, called for or defined has randomized nobody yet.
_NOT_DONE = re.compile(
    r"\bwill\b"
    r"|\b(?:is|are)\s+(?:\w+\s+)?(?:needed|warranted)\b"
    r"|\b(?:proposed|hypothetical|simulated|emulat\w+)\s+(?:[\w-]+\s+){0,3}?randomi"
    r"|\b(?:no|lack\s+of)\s+randomi"
    r"|\btrial\s+(?:is|would|should|could|may)\b",
    re.IGNORECASE,
)
# Taking in or allocating participants is yet to come: the study has no results. Trials in general "will likely
# enroll" and a later one "will need to recruit".
_PLANNED_ENTRY = re.compile(
    r"\bwill\s+(?!likely\b|need\b)(?:[\w-]+\s+){0,2}?(?:be\s+(?:[\w-]+\s+){0,2}?(?:randomi[sz]ed|randomly|assigned|allocated|recruited|enrol+ed)"
    r"|(?:randomi[sz]e|allocate|recruit|enrol+))\b",
    re.IGNORECASE,
)
_PLANS_NEEDED = 2
# Said once this may be about later work; finished studies do not say it twice.
_PLANNED_CONDUCT = re.compile(
    r"\bwill\s+(?:[\w-]+\s+){0,2}?(?:be\s+(?:[\w-]+\s+)?(?:invited|conducted|performed|included|assessed|measured|"
    r"collected|analy[sz]ed|evaluated|searched|synthesi[sz]ed|extracted|followed|compared|used|pooled|calculated|"
    r"screened|divided)"
    r"|receive|undergo|include|compare|conduct|assess|evaluate|search|use|involve|consist|"
    r"examine|measure|perform|follow|complete|test|investigate|determine)\b",
    re.IGNORECASE,
)
# Records dealt out to build and check a model. "Training group" or "test group"
# alone is not one: exercise and dental trials name their arms so.
_DATA_SPLIT = re.compile(
    r"\bvalidation\b(?!\s+therapy)|\b(?:data|sub-?)(?:sets?|samples?)\b"
    r"|\b(?:training|development|derivation)\s+(?:\([^)]*\)\s+)?(?:sets?|cohorts?|samples?|data)\b"
    r"|\b(?:training|development|derivation)\b.{0,80}?\btest(?:ing)?\s+(?:\([^)]*\)\s+)?(?:sets?|cohorts?|groups?|samples?|data)\b"
    r"|\b(?:7\s?:\s?3|8\s?:\s?2|70\s?:\s?30|80\s?:\s?20)\b",
    re.IGNORECASE,
)
# Plurals only: "fish oil", "rabbit antithymocyte globulin" and the CAT score are given to people.
_NOT_PATIENTS = re.compile(
    r"\b(?:specimens|cadavers|cadaveric|premolars|molars|incisors)\b"
    r"|\bcompletely\s+randomi[sz]ed\b|\brandomi[sz]ed\s+(?:complete\s+)?block\b"  # field plots and pens
    r"|\b(?:rats|mice|rabbits|(?:mini)?pigs|piglets|dogs|cats|sheep|lambs|goats|cows|cattle|broilers|chickens|chicks|"
    r"hens|poults|sows|heifers|steers|barrows|ewes|monkeys|macaques|zebrafish|hamsters|horses|animals|larvae|seedlings)\b",
    re.IGNORECASE,
)


def _sentence_start(text: str, position: int) -> int:
    return max(text.rfind(mark, 0, position) for mark in _SENTENCE_MARKS) + 1


def _randomizes_own_participants(text: str, start: int, end: int, *, title: bool) -> bool:
    """Whether a randomization phrase reports this paper's own, completed allocation."""
    if negated_randomization(text, start, end):
        return False
    if title:
        return not (_DERIVED_FROM_TRIAL.search(text) or _NOT_PATIENTS.search(text))
    # Not at "; ", which also separates the figures of "training (n = 7; 70%) and validation".
    sentence_end = min(
        (found for mark in (". ", "? ", "! ") if (found := text.find(mark, end)) >= 0), default=len(text)
    )
    sentence = text[_sentence_start(text, start) : sentence_end]
    return not (
        any(cue.search(sentence) for cue in (_DERIVED_FROM_TRIAL, _NOT_DONE, _DATA_SPLIT, _NOT_PATIENTS))
        or _ANALYSES_EXISTING_DATA.search(text)
    )


def is_background_mention(text: str, start: int, end: int) -> bool:
    """Whether ``text[start:end]`` describes other studies, not the paper itself.

    Only the sentence up to the end of the match is inspected, so "A recent
    meta-analysis suggested..." and "In a previous randomized trial..." are
    background while "We performed a randomized trial of recently extubated
    patients" is not.
    """
    return bool(_BACKGROUND_CUE.search(text[_sentence_start(text, start) : end]))


_SR_MA = ("systematic_review_meta_analysis", "Systematic Review & Meta-Analysis", FAMILY_SYNTHESIS)
_META = r"meta-?\s?a?nalys[ie]s"
_SYSTEMATIC_REVIEW = r"systematic\s+(?:literature\s+)?review"
#: The start of a title, or of the part after a colon, a full stop or a dash.
_PART = r"(?:^\W*|[:.?!;\u2014]\s*|\s-+\s*|-(?=an?\s|(?:study\s+|research\s+)?protocol\b))"
_SYNTHESIS = (
    r"(?:(?:systematic|scoping|umbrella|rapid|living|integrative|realist)\s+(?:literature\s+)?review"
    rf"|overview\s+of\s+(?:systematic\s+)?reviews|(?:network\s+)?{_META})"
)
_FEW_WORDS = r"(?:\w[\w,-]*\s+){0,5}?"
#: "Protocols" are mostly the subject of a paper: these announce one or a few studies.
_PROTOCOLS_FOR = (
    rf"(?:{_PART}|\bstudy\s+)protocols\s+(?:for|of)\s+(?!the\s+study\s+of\b)(?:an?|the|two|three)\s+{_FEW_WORDS}"
)

#: Cohorts, registries and laboratory work have a rationale and a design too.
_DESIGN_PAPER = _text_rule(
    "trial_protocol",
    "Clinical Trial Protocol",
    FAMILY_PROTOCOL,
    r"\brationale\s+and\s+(?:study\s+)?design\b|\bdesign\s+and\s+rationale\b"
    # Not "a review of rationale, methods and ..." or "biological rationale, design strategies".
    r"|(?:(?:^|[^\w\s])\s*|\b(?:study|trial)\s+)rationale,?\s+(?:and\s+)?"
    r"(?:(?:(?:study|protocol)\s+)?(?:design|methods?)\b|protocol\W*$)"
    r"|\brationale,?\s+and\s+(?:methods?|protocol)\W*$"
    r"|^\W*(?:study\s+)?design(?:\s+and\s+[\w-]+)*\s+of\s+(?:the|an?)\s+(?:[\w,()-]+\s+){0,12}(?:trial|study)\b",
)
#: What a protocol is for is planned, not done: "protocol for a clinical practice guideline".
_PLANNED_IN_TITLE = re.compile(
    rf"{_PART}(?:an?\s+|the\s+)?protocols?\s+(?:for|of)\s(?:(?!\s-|-\s)[^:.?!])*", re.IGNORECASE
)
_NAMES_A_TRIAL = re.compile(r"\btrials?\b|randomi[sz]", re.IGNORECASE)

# Titles state the design deliberately, so they may label an unindexed record
# or refine a coarse "Review" publication type.
_TITLE_RULES: tuple[_TextRule, ...] = (
    # A comment or reply repeats the title of the article it is about. "Response to"
    # alone is also what a treatment gets, so it needs a letter, a quotation or a colon.
    _text_rule(
        "comment",
        "Comment",
        FAMILY_COMMENTARY,
        rf"{_PART}(?:an?\s+)?(?:(?:invited|reviewers?|editorial|critical|brief|authors?\W?s?)\s+)*"
        r"(?:comment(?:s|ing)?|commentary|critique|(?:in\s+)?reply|replies|correspondence)"
        r"(?:\s+(?:on|to|from|by|regarding|about)\b|\W*$|\s*[:,\u2014-])"
        r"|(?<!\band\s)\b(?:comment|commentary)\s+on\b(?!-)|\bletters?\s+to\s+(?:the\s+)?editors?\b"
        r"|\b(?:response|reply)\s+to\s+(?:(?:the|a)\s+)?(?:letters?|comments?|commentary|editor|reviewers?)\b"
        rf"|^\W*in\s+response\s+to\b|{_PART}response\s+to\s*(?:[:\"\u201c\u2018']|(?:[\w.-]+\s+){{1,3}}et\s+al\b)"
        r"|\bauthors?\W?s?\s+(?:response|reflections)\s*(?:on\s*)?:|\breaders?\s+(?:response|comment)\b"
        rf"|{_PART}(?:(?:editorial|publisher\W?s)\s+note|notice\s+of\s+duplicate\s+publication|(?:rebuttal\s+)?letter)\s*(?:[:\]]|on\b|to\b|for\b|regarding\b)"
        rf"|{_PART}editorial\s+on\b"
        r"|[\[(](?:letter|reply|response)\W*$"
        r"|(?:^\W*|\s)re\s*:|^\W*regarding\b|^\W*response\s*:|\bcorrigendum\b"
        # "Dose-response" is one word.
        r"|\w(?:\s-\s?|-\s)(?:reply|response|correspondence)\W*$|\w\s?-\s?(?:reply|authors?\W?s?\s+(?:reply|response))\W*$"
        # A quotation that names a design is the title of another article.
        rf"|^[^\w\"\u201c]*\w[^\"\u201c]*[\"\u201c][^\"\u201d]*\b(?:trial|randomi[sz]ed|{_SYSTEMATIC_REVIEW}|{_META})\b"
        rf"|(?:^|\s)['\u2018][^'\u2019]{{15,}}\b(?:trial|{_SYSTEMATIC_REVIEW}|{_META})\b",
    ),
    # A review protocol announces a synthesis; it reports no pooled results.
    _text_rule(
        "review_protocol",
        "Systematic Review Protocol",
        FAMILY_PROTOCOL,
        rf"\bprotocol\s+(?:for|of)\s+{_FEW_WORDS}{_SYNTHESIS}\b|{_PROTOCOLS_FOR}{_SYNTHESIS}\b"
        rf"|\b(?:systematic|scoping|umbrella)\s+(?:literature\s+)?review\s+(?:and\s+(?:network\s+)?{_META}\s+)?protocol\b"
        rf"|\b(?:review|{_META}|(?:meta-?|evidence\s+|narrative\s+)synthesis)\s+(?:study\s+)?protocol\W*$"
        rf"|\b(?:review|{_META}|synthesis)\b.*(?:[:.,]|\s-|-(?=a\s))\s*(?:an?\s+|the\s+)?(?:study\s+)?protocol\W*$",
    ),
    # A protocol announces a design; it reports no results. "Protocol-driven" or
    # "protocol-based" care is an intervention, and a laboratory method or a course of
    # care is a protocol too: the words after "for", or an earlier part, must name the study.
    _text_rule(
        "trial_protocol",
        "Clinical Trial Protocol",
        FAMILY_PROTOCOL,
        r"\b(?:study|trial|RCT)\s+protocol\b(?!-\w)|^\W*protocol(?:\s+(?:paper|article))?\s*:"
        r"|^\W*protocol\s+(?:for|of)\b.*\b(?:trial|randomi[sz]ed|RCT)\b"
        rf"|\bprotocol\s+(?:for|of)\s+(?!the\s+study\s+of\b)(?:an?|the)\s+{_FEW_WORDS}(?:trial|study)\b"
        rf"|{_PROTOCOLS_FOR}(?:trials?|study|studies)\b"
        # Without an article only where a part of the title opens with the word:
        # "a triage protocol for minor trauma: a randomized trial" tests a protocol.
        rf"|{_PART}(?:an?\s+|the\s+)?(?:(?:research|clinical|(?:design|rationale)\s+and)\s+)?protocol\s+(?:for|of)\s+"
        r"(?!the\s+study\s+of\b)(?:[^:.?!]|\.\d)*\b(?:trial|randomi[sz]ed|RCT|study)\b"
        rf"|\b(?:trials?|randomi[sz]ed|RCTs?|{_SYNTHESIS})\b.*[:.?!\u2014]\s*(?:an?\s+|the\s+)?protocol\s+(?:for|of)\b"
        r"|(?:[:.,]|\s-|-(?=a\s|protocol))\s*(?:(?:an?\s+)?(?:(?:research|clinical|design\s+and)\s+)?|the\s+[\w-]+\s+)"
        r"protocol(?:\s+(?:paper|article|study))?\W*$"
        rf"|{_PART}protocol\s+and\s+(?:rationale|design|baseline|study|methods?|data)\b"
        r"|\bstatistical\s+analysis\s+plan\b",
    ),
    _DESIGN_PAPER,
    _text_rule(
        *_SR_MA,
        rf"\b{_SYSTEMATIC_REVIEW}\b.*\b{_META}\b|\b{_META}\b.*\b{_SYSTEMATIC_REVIEW}\b",
    ),
    _text_rule("meta_analysis", "Meta-Analysis", FAMILY_SYNTHESIS, rf"\b(?:network\s+)?{_META}\b"),
    _text_rule("systematic_review", "Systematic Review", FAMILY_SYNTHESIS, rf"\b{_SYSTEMATIC_REVIEW}\b"),
    _text_rule(
        "quasi_randomized_trial",
        "Quasi-randomized Trial",
        FAMILY_TRIAL,
        rf"\b(?:quasi|pseudo){_DASHES}randomi[sz]ed\b.{{0,60}}\b(?:trial|study)\b",
    ),
    _text_rule(
        "non_randomized_trial",
        "Non-randomized Trial",
        FAMILY_TRIAL,
        rf"\bnon{_DASHES}randomi[sz]ed\b.{{0,60}}\b(?:trial|study)\b",
    ),
    _text_rule(
        "rct",
        "Randomized Controlled Trial",
        FAMILY_TRIAL,
        r"\brandomi[sz]ed\b.{0,60}?\b(?:trial|study|experiment|comparison)\b"
        r"|\brandomi[sz]ed\W+controlled\b(?!\s+(?:trials|studies|experiments|data|evidence|research)\b)"
        # "An RCT to compare ...", "... versus ...: a double-blind RCT".
        r"|(?:^|:\s+)(?:an?\s+)?(?:[\w-]+,?\s+){0,5}?RCT\b(?=\s+(?:to|of|on|comparing|evaluating|with)\b|\W*$)",
        randomized=True,
    ),
    _text_rule(
        "observational",
        "Observational Study",
        FAMILY_OBSERVATIONAL,
        r"\b(?:cohort|observational|case-control|cross-sectional)\s+(?:study|analysis)\b",
    ),
    _text_rule("case_report", "Case Report", FAMILY_CASE_REPORT, r"\bcase\s+report\b"),
    _text_rule(
        "guideline",
        "Guideline",
        FAMILY_GUIDANCE,
        r"\b(?:clinical\s+practice|practice|clinical)\s+guidelines?\b|\bguidelines?\s+(?:for|on)\b"
        r"|\bconsensus\s+(?:statement|recommendations?|guidelines?)\b",
    ),
    _text_rule("scoping_review", "Scoping Review", FAMILY_REVIEW, r"\bscoping\s+review\b"),
    _text_rule("review", "Review", FAMILY_REVIEW, r"\b(?:narrative|literature)\s+review\b|:\s*a\s+review\b"),
)

_RANDOMIZED_TRIAL_NOUN = (
    r"(?:(?!(?:of|the|that|for|from|no|to)\b)[\w-]+,?\s+){0,6}?(?:[\w-]+-)?randomi[sz]ed[\s,-]+"
    r"(?:[\w-]+[,\s]+){0,6}?(?:trial|study|experiment|design|research)\b"
)
_ALLOCATION_RULE = _text_rule(
    "rct",
    "Randomized Controlled Trial",
    FAMILY_TRIAL,
    r"\bwere\s+(?:(?!(?:from|in|of|not)\b)[\w-]+\s+){0,3}?"
    r"(?:randomly\s+(?:assigned|allocated|divided|grouped|classified)|randomi[sz]ed(?!\s+(?:controlled|clinical)\b))"
    r"(?:\s+(?:in)?to\b)?"
    r"|\bwe\s+(?:randomi[sz]ed|randomly\s+(?:assigned|allocated))\b",
    randomized=True,
)
# Abstract text is noisier: methods sections describe the cited literature as
# well as the study itself, so only self-descriptive phrasings are accepted.
_ABSTRACT_RULES: tuple[_TextRule, ...] = (
    _text_rule(
        *_SR_MA,
        r"\b(?:we\s+(?:performed|conducted)\s+a|this)\s+systematic\s+(?:literature\s+)?review\s+and\s+meta-?\s?analysis\b",
    ),
    _text_rule(
        "rct",
        "Randomized Controlled Trial",
        FAMILY_TRIAL,
        # "This ... randomized ... trial", "In a randomized trial, ..." or the whole of a design sentence.
        # Later in a sentence "in a randomized trial" is mostly another trial, or one still to be done.
        rf"\b(?:this|the\s+present|(?:is|was|used|using)\s+an?|we\s+(?:performed|conduct(?:ed)?|report|did|undertook)\s+an?)"
        rf"\s+{_RANDOMIZED_TRIAL_NOUN}"
        rf"|(?:^|[.:]\s+)in\s+an?\s+{_RANDOMIZED_TRIAL_NOUN}"
        rf"|(?:^|[.:]\s+)(?:an?\s+)?{_RANDOMIZED_TRIAL_NOUN}"
        r"(?=\s*(?:[.;]|$|(?:of|with|in|including)\s+\d|was\s+(?:conducted|performed|carried|designed|undertaken)))",
        randomized=True,
    ),
    _ALLOCATION_RULE,
    _text_rule(
        "observational",
        "Observational Study",
        FAMILY_OBSERVATIONAL,
        r"\b(?:this|in\s+a|we\s+(?:performed|conducted)\s+a)\s+(?:[\w-]+\s+){0,3}"
        r"(?:cohort|observational|case-control|cross-sectional)\s+study\b",
    ),
)


def _clean_strings(values: Any) -> list[str]:
    if isinstance(values, str):
        values = [values]
    if not isinstance(values, (list, tuple)):
        return []
    return [" ".join(str(value).split()) for value in values if isinstance(value, str) and value.strip()]


def _mesh_descriptor(value: str) -> str:
    """Strip qualifiers (``Delirium/diagnosis``) and the major-topic marker."""
    return value.split("/", 1)[0].strip().rstrip("*").strip()


def _publication_type_design(publication_types: list[str]) -> StudyDesign | None:
    present = {value.casefold(): value for value in publication_types}
    for rule in _PUBLICATION_TYPE_RULES:
        matched = tuple(sorted(present[key] for key in present if key in rule.publication_types))
        if not matched:
            continue
        key, label = rule.key, rule.label
        if rule.family == FAMILY_SYNTHESIS and rule.key == "meta_analysis" and "systematic review" in present:
            key, label = _SR_MA[0], _SR_MA[1]
            matched = (*matched, present["systematic review"])
        qualifiers: tuple[str, ...] = ()
        if rule.family in _QUALIFIER_FAMILIES:
            qualifiers = tuple(qualifier for type_key, qualifier in _QUALIFIER_TYPES.items() if type_key in present)
        if rule.family == FAMILY_PROTOCOL:
            # Keep the planned design as provenance without claiming its results.
            planned = tuple(sorted(present[key] for key in present if key in _PROTOCOL_DESIGN_TYPES))
            matched = (*matched, *planned)
            if "randomized controlled trial" in present:
                qualifiers = ("randomized", *qualifiers)
        return StudyDesign(
            key=key,
            label=label,
            family=rule.family,
            basis=BASIS_PUBLICATION_TYPE,
            matched=matched,
            qualifiers=qualifiers,
            indexed_publication_types=matched,
        )
    return None


def _observational_mesh_qualifiers(mesh_terms: list[str]) -> tuple[tuple[str, ...], tuple[str, ...]]:
    descriptors = {_mesh_descriptor(term).casefold(): _mesh_descriptor(term) for term in mesh_terms}
    matched = tuple(descriptors[key] for key in _MESH_OBSERVATIONAL_QUALIFIERS if key in descriptors)
    qualifiers = tuple(value for key, value in _MESH_OBSERVATIONAL_QUALIFIERS.items() if key in descriptors)
    return matched, qualifiers


def _mesh_design(mesh_terms: list[str]) -> StudyDesign | None:
    matched, qualifiers = _observational_mesh_qualifiers(mesh_terms)
    if matched:
        return StudyDesign(
            key="observational",
            label="Observational Study",
            family=FAMILY_OBSERVATIONAL,
            basis=BASIS_MESH,
            matched=matched,
            qualifiers=qualifiers,
        )
    pilot = tuple(
        sorted({_mesh_descriptor(term) for term in mesh_terms if _mesh_descriptor(term).casefold() in _MESH_PILOT})
    )
    if pilot:
        return StudyDesign(
            key="pilot_study",
            label="Pilot or Feasibility Study",
            family=FAMILY_OTHER,
            basis=BASIS_MESH,
            matched=pilot,
        )
    return None


def _text_design(
    rules: tuple[_TextRule, ...],
    text: str,
    *,
    field: str,
    allowed_families: frozenset[str] | None,
    indexed_types: tuple[str, ...],
    self_describing: bool = False,
) -> StudyDesign | None:
    bounded = text[:_MAX_TEXT_CHARS]
    for rule in rules:
        if allowed_families is not None and rule.family not in allowed_families:
            continue
        match = next(
            (
                candidate
                for candidate in rule.pattern.finditer(bounded)
                if not (
                    rule.randomized
                    and not _randomizes_own_participants(
                        bounded, candidate.start(), candidate.end(), title=not self_describing
                    )
                )
                and not (self_describing and is_background_mention(bounded, candidate.start(), candidate.end()))
            ),
            None,
        )
        if match:
            return StudyDesign(
                key=rule.key,
                label=rule.label,
                family=rule.family,
                basis=BASIS_TEXT,
                matched=(f"{field}: {' '.join(match.group(0).split())}",),
                indexed_publication_types=indexed_types,
            )
    return None


#: Indexed designs a report of the paper's own randomization outranks. Reviews,
#: syntheses, commentary, protocols and notices describe other papers' trials.
_RCT_OVERRIDES = frozenset(
    {
        "observational",
        "case_report",
        "pilot_study",
        "validation_study",
        "evaluation_study",
        "comparative_study",
        "multicenter_study",
        "preprint",
    }
)
#: Descriptors of designs that randomize nobody: an abstract that says so means a
#: dataset or another paper's trial, so only a title overrides them.
_MESH_WITHOUT_RANDOMIZATION = frozenset({"retrospective studies", "case-control studies", "cross-sectional studies"})


def _observes(indexed: StudyDesign | None) -> bool:
    """Whether PubMed types the record "Observational Study".

    A trial it names is then usually the one it observes: only the paper's own allocation counts.
    """
    return indexed is not None and indexed.key == "observational" and indexed.basis == BASIS_PUBLICATION_TYPE


#: Families that claim results: a record that only announces or discusses them must not carry one.
_FINISHED = frozenset({FAMILY_TRIAL, FAMILY_SYNTHESIS})


def _plans(abstract: str) -> list[str]:
    """The words with which an abstract says how its own study will be done; empty when it does not."""
    bounded = abstract[:_MAX_TEXT_CHARS]
    if entry := _PLANNED_ENTRY.search(bounded):
        return [entry.group(0)]
    plans = [match.group(0) for match in _PLANNED_CONDUCT.finditer(bounded)][:_PLANS_NEEDED]
    return plans if len(plans) == _PLANS_NEEDED else []


def _as_announced(design: StudyDesign | None, abstract: str) -> StudyDesign | None:
    """*design*, or its protocol where the abstract says how the study will be done."""
    if design is None or design.family not in _FINISHED:
        return design
    plans = _plans(abstract)
    if not plans:
        return design
    review = design.family == FAMILY_SYNTHESIS
    return StudyDesign(
        key="review_protocol" if review else "trial_protocol",
        label="Systematic Review Protocol" if review else "Clinical Trial Protocol",
        family=FAMILY_PROTOCOL,
        basis=BASIS_TEXT,
        matched=(*design.matched, *(f"abstract: {' '.join(plan.split())}" for plan in plans)),
        indexed_publication_types=design.indexed_publication_types,
    )


def _title_design(
    title: str, abstract: str | None, indexed: StudyDesign | None, families: frozenset[str] | None = None
) -> StudyDesign | None:
    indexed_types = indexed.indexed_publication_types if indexed else ()
    rules = _TITLE_RULES
    if abstract is not None and not _NAMES_A_TRIAL.search(f"{title} {abstract}"):
        rules = tuple(rule for rule in rules if rule is not _DESIGN_PAPER)
    design = _text_design(rules, title, field="title", allowed_families=families, indexed_types=indexed_types)
    if design is not None and design.family not in {FAMILY_PROTOCOL, FAMILY_COMMENTARY}:
        done = _PLANNED_IN_TITLE.sub("", title)
        design = _text_design(rules, done, field="title", allowed_families=families, indexed_types=indexed_types)
    if abstract == "" and design is not None and design.family in _FINISHED and not _presents_as_own(title, design):
        return None
    return _as_announced(design, abstract or "")


def _abstract_design(
    title: str, abstract: str, mesh_terms: list[str], indexed: StudyDesign | None
) -> StudyDesign | None:
    design = _text_design(
        (_ALLOCATION_RULE,) if _observes(indexed) else _ABSTRACT_RULES,
        abstract,
        field="abstract",
        allowed_families=None,
        indexed_types=indexed.indexed_publication_types if indexed else (),
        self_describing=True,
    )
    design = _as_announced(design, abstract)
    if design is None or design.key != "rct":
        return design
    descriptors = {_mesh_descriptor(term).casefold() for term in mesh_terms}
    if descriptors & _MESH_WITHOUT_RANDOMIZATION or (indexed is not None and indexed.key == "case_report"):
        return None
    # Laboratory animals are "randomly divided" too; indexing calls no such paper a trial.
    animals_only = "animals" in descriptors and "humans" not in descriptors
    animals_only = animals_only or bool(_NOT_PATIENTS.search(title))
    derived = _DERIVED_FROM_TRIAL.search(title) or _ANALYSES_EXISTING_DATA.search(title)
    return None if animals_only or derived else design


#: Records about another article, whose title they repeat.
_ABOUT_ANOTHER_ARTICLE = _types("Comment", "Editorial", "News", "Newspaper Article", "Interview")
_PART_END = re.compile(r"[:\u2014]\s*|[.?!;]\s|\s-+\s*|-(?=[A-Z]|an?\s)")
_REFERENCE = re.compile(
    # Not in "proof-of-concept" or "time-to-event".
    r"(?<!-)\b(?:in|on|of|from|to|by|with|for|about|beyond|against|using|is|are|this|that|recent|previous|published)\b(?!-)"
    r"|(?<=\w\s)the\b",
    re.IGNORECASE,
)
_OWN_RESULTS = re.compile(
    r"^.*\b(?:results?|evidence|findings|outcomes|follow-?\s?up)\s+(?:from|of)\s+an?\s+", re.IGNORECASE
)
_OWN_DESIGN_GOES_ON = re.compile(
    r"\W*$|\s*[^\w\s]|\s+(?:and|of|in|on|with|for|to|by|from|at|among|versus|vs|\w+ing|\w+ed)\b", re.IGNORECASE
)


def title_announces_study(title: str) -> bool:
    """Whether a title calls the paper a protocol or a design paper, whatever PubMed typed it as.

    PubMed types many protocols "Randomized Controlled Trial", which :func:`classify_study_design` reports.
    """
    return _title_design(_plain(title), None, None, frozenset({FAMILY_PROTOCOL})) is not None


def abstract_announces_study(abstract: str) -> bool:
    """Whether an abstract says how its study will be done, whatever PubMed typed the paper as; it may tell results, too."""
    return bool(_plans(_plain(abstract)))


def _presents_as_own(title: str, stated: StudyDesign) -> bool:
    """Whether a title gives the design as its own ("X: a meta-analysis"), not as its subject.

    Letters, and records without an abstract, are mostly about an article. A
    research letter is titled like a paper; others speak of "flaws in a meta-analysis".
    """
    matched = stated.matched[0].removeprefix("title: ")
    end = title.find(matched) + len(matched)
    # The RCT rule takes in the colon before "a double-blind RCT".
    start = end - len(matched.lstrip(": "))
    lead = _OWN_RESULTS.sub("", _PART_END.split(title[:start])[-1])
    return not _REFERENCE.search(lead) and _OWN_DESIGN_GOES_ON.match(title, end) is not None


def text_states_design(
    keys: frozenset[str],
    publication_types: Any = None,
    mesh_terms: Any = None,
    *,
    title: str | None = None,
    abstract: str | None = None,
) -> StudyDesign | None:
    """The design among *keys* that title or abstract states, whatever other design PubMed indexed.

    :func:`classify_study_design` prefers an indexed design, so a record typed
    "Systematic Review" alone never says there that it is a meta-analysis too.
    Notices, protocols and records about another article state no design of
    their own, and an abstract speaks of its own trial only where that label
    may override the indexed one.
    """
    types, mesh = _clean_strings(publication_types), _clean_strings(mesh_terms)
    title, abstract = _plain(title or ""), None if abstract is None else _plain(abstract)
    present = {value.casefold() for value in types}
    indexed = _publication_type_design(types) or _mesh_design(mesh)
    if present & (_ABOUT_ANOTHER_ARTICLE | _NOTICE_TYPES | _PROTOCOL_TYPES):
        return None
    in_title = _title_design(title, abstract, indexed)
    if in_title is not None and (
        in_title.family in {FAMILY_PROTOCOL, FAMILY_COMMENTARY}
        or ("letter" in present and not _presents_as_own(title, in_title))
    ):
        return None
    if in_title is not None and in_title.key in keys and not (in_title.family == FAMILY_TRIAL and _observes(indexed)):
        return in_title
    in_abstract = _abstract_design(title, abstract or "", mesh, indexed)
    if in_abstract is None or in_abstract.key not in keys:
        return None
    if in_abstract.family == FAMILY_TRIAL and (
        # The title names another design, or the indexed one describes other papers' trials.
        in_title is not None or (indexed is not None and indexed.key not in {"clinical_trial", *_RCT_OVERRIDES})
    ):
        return None
    return in_abstract


def classify_study_design(
    publication_types: Any = None,
    mesh_terms: Any = None,
    *,
    title: str | None = None,
    abstract: str | None = None,
) -> StudyDesign:
    """Classify one PubMed record's study design.

    Args:
        publication_types: PubMed ``PublicationType`` values.
        mesh_terms: MeSH descriptors, optionally with ``/qualifier`` suffixes.
        title: Article title, used only as a disclosed heuristic fallback.
        abstract: Abstract text, used only as a disclosed heuristic fallback for
            records without any indexed design, or whose abstract states that
            the paper randomized its own participants. ``""`` says the record
            has none, as letters do; ``None`` that it was not looked at.

    Returns:
        A :class:`StudyDesign`; never ``None``.
    """
    types = _clean_strings(publication_types)
    mesh = _clean_strings(mesh_terms)
    title, abstract = _plain(title or ""), None if abstract is None else _plain(abstract)
    flags = tuple(
        sorted({flag for type_key, flag in _FLAG_TYPES.items() if type_key in {value.casefold() for value in types}})
    )

    design = _publication_type_design(types)
    if design is not None and design.family == FAMILY_OBSERVATIONAL:
        matched, qualifiers = _observational_mesh_qualifiers(mesh)
        if qualifiers:
            design = StudyDesign(
                key=design.key,
                label=design.label,
                family=design.family,
                basis=design.basis,
                matched=(*design.matched, *matched),
                qualifiers=tuple(dict.fromkeys((*qualifiers, *design.qualifiers))),
                indexed_publication_types=design.indexed_publication_types,
            )
    if design is not None and design.family == FAMILY_REVIEW and title:
        # PubMed often indexes new systematic reviews (and their protocols) as
        # "Review" until full MEDLINE indexing completes; an explicit title
        # may refine that.
        design = (
            _title_design(title, abstract, design, frozenset({FAMILY_SYNTHESIS, FAMILY_PROTOCOL, FAMILY_COMMENTARY}))
            or design
        )
    if design is None:
        design = _mesh_design(mesh)
    if design is None or design.key in _RCT_OVERRIDES:
        stated = (None if _observes(design) else _title_design(title, abstract, design)) or _abstract_design(
            title, abstract or "", mesh, design
        )
        if stated is not None and (design is None or stated.key == "rct"):
            design = stated
    if design is None:
        generic = tuple(value for value in types if value.casefold() in _GENERIC_PUBLICATION_TYPES)
        design = StudyDesign(
            key="unspecified",
            label="Journal Article (design not indexed)" if types else "Unclassified",
            family=FAMILY_UNSPECIFIED,
            basis=BASIS_NOT_INDEXED if types else BASIS_UNAVAILABLE,
            matched=generic,
        )
    if flags:
        design = StudyDesign(
            key=design.key,
            label=design.label,
            family=design.family,
            basis=design.basis,
            matched=design.matched,
            qualifiers=design.qualifiers,
            flags=flags,
            indexed_publication_types=design.indexed_publication_types,
        )
    return design


#: Families the decision model may name, with the labels its suggestions carry.
MODEL_FAMILY_LABELS: dict[str, str] = {
    FAMILY_TRIAL: "Clinical Trial",
    FAMILY_SYNTHESIS: "Systematic Review or Meta-Analysis",
    FAMILY_OBSERVATIONAL: "Observational Study",
    FAMILY_REVIEW: "Review",
    FAMILY_CASE_REPORT: "Case Report",
    FAMILY_GUIDANCE: "Guideline",
    FAMILY_PROTOCOL: "Protocol",
    FAMILY_COMMENTARY: "Commentary",
    FAMILY_NOTICE: "Publication Notice",
    FAMILY_OTHER: "Other Research",
}


#: What each family means, in the words the decision model is asked with.
MODEL_FAMILY_DESCRIPTIONS: dict[str, str] = {
    FAMILY_TRIAL: "clinical trial reporting results, randomized or non-randomized intervention study",
    FAMILY_SYNTHESIS: "systematic review or meta-analysis pooling earlier studies",
    FAMILY_OBSERVATIONAL: "observational study: cohort, case-control or cross-sectional",
    FAMILY_REVIEW: "narrative or scoping review of the literature, not systematic",
    FAMILY_CASE_REPORT: "case report or case series of individual patients",
    FAMILY_GUIDANCE: "clinical practice guideline or consensus statement",
    FAMILY_PROTOCOL: "protocol of a planned trial or review, no results yet",
    FAMILY_COMMENTARY: "editorial, comment, letter or news item",
    FAMILY_NOTICE: "erratum, retraction or expression of concern",
    FAMILY_OTHER: "other research: laboratory, animal, validation, comparative or pilot study",
}


def with_model_design(design: StudyDesign, family: str, probability: float) -> StudyDesign:
    """Fill an unclassified design with the decision model's suggestion.

    Indexed and text-pattern labels are kept: the model only names a design
    nothing else recognized, and its label is marked ``[model]`` with the
    probability it gave.
    """
    if design.classified or family not in MODEL_FAMILY_LABELS:
        return design
    return StudyDesign(
        key=f"model_{family}",
        label=MODEL_FAMILY_LABELS[family],
        family=family,
        basis=BASIS_MODEL,
        matched=(f"p={probability:.2f}",),
        flags=design.flags,
        indexed_publication_types=design.indexed_publication_types,
    )


def with_learned_design(design: StudyDesign, family: str, margin: float) -> StudyDesign:
    """Fill an unclassified design with the local classifier's prediction.

    Like :func:`with_model_design`, it never overrides indexing or a text
    pattern. The label is marked ``[learned]`` and keeps the classifier's
    margin over the runner-up family.
    """
    if design.classified or family not in MODEL_FAMILY_LABELS:
        return design
    return StudyDesign(
        key=f"learned_{family}",
        label=MODEL_FAMILY_LABELS[family],
        family=family,
        basis=BASIS_LEARNED,
        matched=(f"margin={margin:.2f}",),
        flags=design.flags,
        indexed_publication_types=design.indexed_publication_types,
    )


def indexed_design_family(publication_types: Any = None) -> str | None:
    """Return the design family PubMed publication types state, or ``None``.

    Text heuristics are deliberately ignored: this answers whether indexed
    metadata already states what kind of publication a record is. MeSH
    study-design descriptors are ignored too: indexers add descriptors such as
    ``Prospective Studies`` to trials as well, so they refine a label but are
    not authoritative enough to veto a milestone.
    """
    design = classify_study_design(publication_types)
    return design.family if design.basis == BASIS_PUBLICATION_TYPE else None


__all__ = [
    "BASIS_LEARNED",
    "BASIS_MESH",
    "BASIS_NOT_INDEXED",
    "BASIS_PUBLICATION_TYPE",
    "BASIS_MODEL",
    "BASIS_TEXT",
    "BASIS_UNAVAILABLE",
    "FAMILY_CASE_REPORT",
    "FAMILY_COMMENTARY",
    "FAMILY_GUIDANCE",
    "FAMILY_NOTICE",
    "FAMILY_OBSERVATIONAL",
    "FAMILY_OTHER",
    "FAMILY_PROTOCOL",
    "FAMILY_REVIEW",
    "FAMILY_SYNTHESIS",
    "FAMILY_TRIAL",
    "FAMILY_UNSPECIFIED",
    "INDEXED_BASES",
    "MODEL_FAMILY_DESCRIPTIONS",
    "MODEL_FAMILY_LABELS",
    "STUDY_DESIGN_SCHEMA_VERSION",
    "StudyDesign",
    "abstract_announces_study",
    "classify_study_design",
    "indexed_design_family",
    "with_learned_design",
    "is_background_mention",
    "negated_randomization",
    "text_states_design",
    "title_announces_study",
    "with_model_design",
]
