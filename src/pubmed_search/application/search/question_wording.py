"""Rewrite a plain-language question as the PubMed query its author meant.

PubMed requires every untagged word of a query, so "adults", "versus" or
"placebo" silently remove trials whose records never use that word. These
rewrites drop only the phrasing of a question and keep every word that can be
part of a topic ("birth control", "infection control", "perioperative"), and
they need no entity lookup. A query with field tags, quotes,
wildcards, parentheses or Boolean operators is deliberate syntax, whose topic
words are never rewritten.

:func:`plain_question` is the milder step every untagged query takes: it drops
the words that only make a text a question. PubMed skips most of them one by
one but searches some pairs as an author ("is the" as "the, is[Author]"), which
leaves "What is the effect of ..." without a single match.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from pubmed_search.application.reference_verification.queries import PUBMED_STOPWORDS

_SYNTAX = re.compile(r'[\[\]"()*:]|\b(?:AND|OR|NOT)\b')
_FIELD_TAG_OR_OPERATOR = re.compile(r"\[[^\[\]]+\]|\b(?:AND|OR|NOT)\b")
_PUNCTUATION = re.compile(r"[?!;,.]+(?=\s|$)")
#: Phrasing that names a randomized trial, which PubMed indexes as a publication type instead.
_TRIAL_PHRASING = re.compile(
    r"""(?<![\w-])(?:
        (?:(?:randomi[sz]ed|placebo-controlled|controlled|clinical)\s+)+(?:trials?|stud(?:y|ies))
        | randomi[sz]ed | rcts? | trials
        | (?:(?:versus|vs|compared|or|and|than|to|with)\s+)*(?<!label\s)(?:placebo|sham)
    )(?![\w-])""",
    re.IGNORECASE | re.VERBOSE,
)
#: Trials or placebo as the subject itself: "reporting quality of randomized trials".
_ABOUT_TRIALS = re.compile(
    r"\b(?:in|of)\s+(?:[\w-]+\s+){0,3}(?:trials|rcts)\b|\bof\s+(?:placebo|sham)\b|\bplacebo\s+(?:effect|response|analgesia)",
    re.IGNORECASE,
)
#: Phrasing that asks what an intervention does.
_EFFECT_PHRASING = re.compile(
    r"""(?<![\w-])(?:
        versus | vs | (?:compared|comparison|comparing)(?:\s+(?:of|to|with))?
        | (?<!side\s)(?<!adverse\s)(?:effects?|efficacy|effective|effectiveness)
          (?=\s+(?:of|on|for|in|at|than|against|to|versus|vs|compared)\b|\s*$)
        | (?:reduce|improve|prevent|affect)s?
    )(?![\w-])""",
    re.IGNORECASE | re.VERBOSE,
)
#: Who and when, in words that name no topic; PubMed ignores the other function words itself.
_POPULATION_PHRASING = re.compile(
    r"""(?<![\w-])(?:
        (?:(?:in|of|for|among)\s+)?
        (?:(?:adult\s+)?(?:patients|participants) | adults | individuals | people | persons | subjects | studies)
        | after | before | receiving | scheduled | undergoing
        | (?-i:who | gets?) | whom | whose | why | where | whether
    )(?![\w-])""",
    re.IGNORECASE | re.VERBOSE,
)
#: PubMed indexes "non-cardiac" and "noncardiac" as different words.
_PREFIXED = re.compile(
    r"(?<![\w-])(?:(non|post|pre|anti)-([a-z]{4,})|(non)([a-z]{5,}))(?![\w-])",
    re.IGNORECASE,
)
#: When in the course of an operation; dropped only while another word still says "surgery".
_SURGICAL_TIMING = re.compile(r"(?<![\w-])(?:intra|peri|post|pre)operative(?![\w-])", re.IGNORECASE)
_SURGERY = re.compile(r"\bsurg(?:ery|eries|ical)\b", re.IGNORECASE)
_MIN_TOPIC_WORDS = 2

_WORD_OR_PHRASE = re.compile(r'"[^"]*"|[^\s"]+')
_AUXILIARIES = frozenset(
    [
        "is",
        "are",
        "was",
        "were",
        "do",
        "does",
        "did",
        "can",
        "could",
        "should",
        "would",
        "will",
        "may",
        "might",
        "must",
        "has",
        "have",
        "had",
        "isn't",
        "aren't",
        "wasn't",
        "weren't",
        "don't",
        "doesn't",
        "didn't",
        "can't",
        "couldn't",
        "shouldn't",
        "wouldn't",
        "won't",
        "hasn't",
        "haven't",
    ]
)
_ASKING = frozenset(
    [
        "what",
        "what's",
        "which",
        "how",
        "how's",
        "why",
        "when",
        "when's",
        "where",
        "where's",
        "who",
        "who's",
        "whom",
        "whose",
        "whether",
    ]
)
#: First words that also open a name or a topic: "Will Rogers phenomenon", "WHO guideline".
_AMBIGUOUS_OPENINGS = frozenset(
    ["can", "will", "may", "might", "must", "has", "have", "had", "when", "where", "who", "whom", "whose"]
)
_FUNCTION_WORDS = PUBMED_STOPWORDS | _AUXILIARIES | _ASKING | {"you", "your"}
#: "How often", "how common": the measure asked for, not a word of the topic.
_HOW_MUCH = frozenset(
    ["much", "many", "often", "common", "commonly", "frequent", "frequently", "well", "soon", "quickly", "far"]
)
_EXTENT = re.compile(r"^(?:to (?:what|which) extent|in (?:what|which) way)\s+", re.IGNORECASE)
_PREPOSITION_ASKING = re.compile(r"^(?:in|for|to|at|by|on|with|from)\s+(?=(?:what|which|whom|whose)\s)", re.IGNORECASE)
#: What a question asks for, as opposed to what it is about.
_ASKED_FOR = re.compile(
    r"""(?<![\w-])(?:
        best | better | optimal | most\s+effective | (?<!self\s)helps?(?!\s+seeking)
        | (?:the\s+)?(?:benefits?|impact|influence)\s+(?=(?:of|for|on)\b)
        | ^effective
    )(?![\w-])""",
    re.IGNORECASE | re.VERBOSE,
)
_ASKED_ABOUT = re.compile(
    r"""^(?:(?:clinical|current|available|recommended)\s+)*
        (?:known\s+about | happens\s+(?:to|in|when|if|during|after) | (?:role|evidence)\s+(?:of|for|on|that|about) | evidence\s+says?\s+(?:about|on)
            | (?:percentage|proportion)\s+of | (?:role|evidence)(?=\s+(?:does|do|is|are)\b))
        (?![\w-]) | \bplays?\s+(?:a\s+role\s+)?(?=in\b)""",
    re.IGNORECASE | re.VERBOSE,
)
_LONE_AUXILIARY = re.compile(r"(?<![\w-])(?:is|are|was|were|be|do|does|did)(?![\w-])")
_LEFTOVER_START = re.compile(r"^(?:(?:the|an?|of|on|for|in|at|to|about|with|that|from)\s+)+(?=\S)")


@dataclass(frozen=True)
class QuestionWording:
    """Rewordings of one plain-language question, closest first."""

    topic: str
    """The question without its phrasing: every word that can be part of the topic stays."""
    wider: str | None
    """The topic without surgical timing words; ``None`` when nothing else says "surgery"."""
    names_trials: bool
    """The question itself asks for randomized trials ("placebo", "sham", "randomized")."""
    asks_effect: bool
    """The question asks what an intervention does, which randomized trials answer."""


def has_search_operators(query: str) -> bool:
    """Whether the caller wrote field tags or Boolean operators, so the query means what it says."""
    return bool(_FIELD_TAG_OR_OPERATOR.search(query))


def _is_function_word(word: str) -> bool:
    """A word PubMed does not search, as opposed to an abbreviation in capitals (WHO, IT, type I)."""
    return word.lower() in _FUNCTION_WORDS and (word.islower() or (word.istitle() and len(word) > 1) or "'" in word)


def is_question(text: str) -> bool:
    """Whether the first word asks something; one that may also open a name needs a second sign."""
    text = _PREPOSITION_ASKING.sub("", _EXTENT.sub("what ", text.strip()))
    first, _, rest = text.partition(" ")
    if not _is_function_word(first) or first.lower() not in _AUXILIARIES | _ASKING:
        return False
    following = rest.partition(" ")[0]
    return first.lower() not in _AMBIGUOUS_OPENINGS or text.endswith("?") or _is_function_word(following)


def _without_negation(words: list[str], *, asked: bool) -> list[str]:
    """Drop every "not" that can only be wording, which PubMed would run as NOT, refuse or skip.

    That is one in a question ("but not" still excludes), "or not", and one that
    follows an auxiliary ("who do not respond") or opens the text, unless a phrase or
    a bracket to exclude comes next.
    """
    kept: list[str] = []
    for position, word in enumerate(words):
        before, after = kept[-1] if kept else "", words[position + 1] if position + 1 < len(words) else ""
        negates = not kept or (_is_function_word(before) and before.lower() in _AUXILIARIES)
        wording = before == "or" or (negates and after[:1] not in {"", "(", '"'})
        if word in {"not", "Not"} and (wording or (asked and before != "but")):
            if before in {"and", "or"}:
                kept.pop()
        else:
            kept.append(word)
    return kept


def plain_question(query: str) -> str:
    """``query`` without the words that only make it a question; any other text comes back unchanged.

    Removed are the opening ("What is the", "Does", "How often do"), a "not" that is
    only wording, and anywhere a run of function words that starts with an auxiliary
    or a question word. A curly apostrophe is a straight one, and a question written in
    capitals only is read as lower case.
    """
    query = query.replace("\u2019", "'")
    if query.isupper() and query.rstrip().endswith("?"):
        query = query.lower()
    if "[" in query:
        return query
    asked = is_question(query)
    text = _PREPOSITION_ASKING.sub("", _EXTENT.sub("", query.strip())) if asked else query.strip()
    words = given = _WORD_OR_PHRASE.findall(text.rstrip("? ") if asked else text)
    if not has_search_operators(query):
        words = _without_negation(given, asked=asked)
    kept: list[str] = []
    position = 0
    while position < len(words):
        end = _run_end(words, position)
        opening = asked and not kept
        if opening and words[end - 1].lower() == "how":
            end += _measure_asked(words[end : end + 2])
        if end - position > 1 or (opening and end > position):
            position = end
        else:
            kept.append(words[position])
            position += 1
    return " ".join(kept) if kept and (asked or len(kept) < len(given)) else query


def _run_end(words: list[str], start: int) -> int:
    """Where the function words that follow an auxiliary or a question word at ``start`` end."""
    if not _is_function_word(words[start]) or words[start].lower() not in _AUXILIARIES | _ASKING:
        return start
    end = start + 1
    while end < len(words) and (_is_function_word(words[end]) or words[end] == "I"):
        end += 1
    return end


def _measure_asked(words: list[str]) -> int:
    """1 when "how" is followed by the measure it asks for; "long" may also begin "long COVID"."""
    if not words:
        return 0
    word, following = words[0].lower(), words[1].lower() if len(words) > 1 else ""
    return int(word in _HOW_MUCH or (word == "long" and following in _AUXILIARIES))


def _both_spellings(match: re.Match[str]) -> str:
    prefix, stem = (match[1], match[2]) if match[1] else (match[3], match[4])
    return f"({prefix}-{stem} OR {prefix}{stem})"


def _pubmed_words(text: str) -> str:
    return _PREFIXED.sub(_both_spellings, " ".join(text.split()))


def _drop_phrasing(question: str) -> tuple[str, dict[re.Pattern[str], int]]:
    """``question`` without its phrasing, and how many phrases of each kind it had."""
    bare = " ".join(_PUNCTUATION.sub(" ", question).split())
    dropped = {}
    for phrasing in (_ASKED_ABOUT, _TRIAL_PHRASING, _ASKED_FOR, _EFFECT_PHRASING, _POPULATION_PHRASING):
        bare, dropped[phrasing] = phrasing.subn(" ", bare)
        bare = " ".join(bare.split())
    if any(dropped.values()):
        bare = _LEFTOVER_START.sub("", " ".join(_LONE_AUXILIARY.sub(" ", bare).split()))
    return bare, dropped


def drop_question_phrasing(query: str) -> str:
    """A plain query without its question and trial wording, for an index that holds only trials."""
    question = plain_question(query)
    if _SYNTAX.search(question) or _ABOUT_TRIALS.search(question):
        return question
    return _drop_phrasing(question)[0] or question


def reword_question(query: str) -> QuestionWording | None:
    """Return the rewordings of a plain-language question, or ``None`` when it has no phrasing to drop."""
    question = plain_question(query)
    if _SYNTAX.search(question) or _ABOUT_TRIALS.search(question):
        return None
    question = " ".join(_PUNCTUATION.sub(" ", question).split())
    bare, dropped = _drop_phrasing(question)
    topic = _pubmed_words(bare)
    if topic == question or len(bare.split()) < _MIN_TOPIC_WORDS:
        return None
    wider = _pubmed_words(_SURGICAL_TIMING.sub(" ", bare)) if _SURGERY.search(bare) else topic
    return QuestionWording(
        topic=topic,
        wider=wider if wider != topic else None,
        names_trials=dropped[_TRIAL_PHRASING] > 0,
        asks_effect=dropped[_TRIAL_PHRASING] + dropped[_ASKED_FOR] + dropped[_EFFECT_PHRASING] > 0,
    )


__all__ = [
    "QuestionWording",
    "drop_question_phrasing",
    "has_search_operators",
    "is_question",
    "plain_question",
    "reword_question",
]
