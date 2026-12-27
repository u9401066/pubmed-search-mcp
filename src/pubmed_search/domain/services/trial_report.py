"""What a paper tied to a registered trial says it is: protocol, secondary analysis, review, or a trial report.

A registration number in a paper does not say what the paper reports. This
module repeats only what PubMed's publication types, the title or the abstract
state, and never names the primary report: a paper typed as a trial that does
not call itself a secondary analysis may still be one. The role is the paper's
own and says nothing about which trial it reports.

An abstract is read for a protocol only when nothing in it tells what was found
in the people a study enrolled (:func:`_tells_findings`). Papers with both a plan
and findings, such as an interim report or a pilot trial that announces the next
one, keep what PubMed's types say.
"""

from __future__ import annotations

import re
from typing import Literal

from .study_design import (
    FAMILY_COMMENTARY,
    FAMILY_GUIDANCE,
    FAMILY_NOTICE,
    FAMILY_PROTOCOL,
    FAMILY_REVIEW,
    FAMILY_SYNTHESIS,
    FAMILY_TRIAL,
    StudyDesign,
    abstract_announces_study,
    title_announces_study,
)

PaperRole = Literal["protocol", "secondary_analysis", "review", "comment", "notice", "trial_report"]

_FAMILY_ROLES: dict[str, PaperRole] = {
    FAMILY_NOTICE: "notice",
    FAMILY_COMMENTARY: "comment",
    FAMILY_PROTOCOL: "protocol",
    FAMILY_SYNTHESIS: "review",
    FAMILY_REVIEW: "review",
    FAMILY_GUIDANCE: "review",
}
_PART = r"(?:^|[:;,.?!)\u2013\u2014-])\s*"
_ANALYSIS = r"(?:[\w-]+\s+){0,2}?analys[ie]s"
_SECONDARY_TITLE = re.compile(
    rf"(?<!\()\bpost[\s-]*hoc\b|\bsub-?stud(?:y|ies)\b|\b(?:re|sub)-?analys[ie]s\b|\bancillary\s+(?:study|{_ANALYSIS})\b"
    rf"|(?<!\band\s)\bsecondary[\s-]+(?:{_ANALYSIS}|outcomes?|end\s*-?points?)\b"
    # The people a trial enrolled, before anything was done.
    rf"|{_PART}baseline\s+(?:characteristics|data|findings)(?=\W*$|\s*[:,.]|\s+(?:from|of|in|for|and)\b)(?!.{{0,40}}\b(?:results|outcomes)\b)"
    # Not "an RCT with mediation analysis", nor "exploratory analyses identify ...".
    rf"|(?<!,\s)(?<!trial\sand\s)\b(?:exploratory|sub-?group|pooled|mediation|moderat(?:or|ion)|responder)\s+{_ANALYSIS}\b"
    r"(?=\W|$)(?!\s+(?:identif|show|suggest|reveal|indicat|demonstrat))",
    re.IGNORECASE,
)
_WITH_ANALYSIS = re.compile(
    rf"\bwith\s+(?:[\w-]+\s+){{0,2}}?(?:mediation|sub-?group|exploratory)\s+{_ANALYSIS}\b", re.IGNORECASE
)
# "final and exploratory analyses of a randomised trial", "final analysis and substudy results", "a randomised,
# double-blind substudy of": the results of the trial itself, or of a randomisation of its own.
_OWN_RESULTS = re.compile(
    r"\bfinal\s+(?:[\w-]+\s+)?(?:and|analys[ie]s)\b"
    r"|\brandomi[sz]ed,?\s+(?:(?!trial)[\w-]+,?\s+){0,4}?sub-?study\b",
    re.IGNORECASE,
)
# "In this predefined sub-analysis", "a cross-sectional substudy", but not "this trial included a substudy".
_LATER = (
    r"(?:(?!(?:an?|the|and|with|of|in|by|for|from|trial|study|includ\w+)\b)[\w-]+,?\s+){0,4}?"
    r"(?:(?:secondary|post[\s-]*hoc|ancillary)\s+(?:[\w-]+\s+){0,2}?analys[ie]s|(?:re|sub)-?analys[ie]s|sub-?stud(?:y|ies))"
)
# Up to the trial or study analysed, in the same sentence. "The trial" or "this study" alone is the paper's own.
_OF_STUDY = (
    r"(?:[^\s;:]*(?:[^\s;:.]|\b[A-Z]\.)\s+){0,14}?(?:[^\s;:]+-)?(?<!\bthe\s)(?<!\bthis\s)(?<!\bour\s)(?<!present\s)(?<!current\s)"
    r"(?:trials?|RCTs?|stud(?:y|ies)|datasets?)\b"
)
_DONE = r"(?:was|were)\s+(?:performed|conducted|undertaken|carried\s+out|done)"
# A trial's own report also mentions its post hoc and pooled analyses, and those of earlier trials that led to it, so
# the abstract has to say that this paper is one: "this secondary analysis", "DESIGN: Secondary analysis of ... trial",
# "we performed a post hoc analysis of", "in a secondary analysis of ... trial, we", "this study was a substudy of".
# Not "despite a subanalysis of the results" or "on sub-analysis of the patients".
_SECONDARY_ABSTRACT = re.compile(
    rf"\b(?:this|the\s+(?:present|current))\s+(?:{_LATER}\b|(?:[\w-]+\s+){{0,2}}?(?:secondary|post[\s-]*hoc|ancillary)\s+study\b)"
    r"|(?<!\bas\s)(?<!because\s)(?<!since\s)\b(?:(?:this|these|study|article|paper|report)\s+"
    r"(?:is|are|was|were|comprises|presents|reports|represents)|we\s+(?:here\s+)?(?:report|present))\s+"
    rf"(?:(?:the\s+)?results\s+(?:of|from)\s+)?(?:(?:an?|the)\s+)?{_LATER}\s+(?:\([^()]*\)\s+)?(?:derived\s+|based\s+)?(?:of|from|on|using|nested|embedded|within)\b"
    rf"|(?:\b(?:design|methods?|setting|participants)(?:\s+and\s+[\w-]+)?\s*:\s*(?:in\s+)?"
    r"|\b(?:we|authors|study|article)\s+(?:(?!(?:also|previous(?:ly)?|recently|earlier|had)\b)[\w-]+\s+){1,3}"
    r"|\band\s+(?:performed|conducted)\s+|\bas\s+(?:part\s+of\s+)?)"
    rf"(?:(?:in|with)\s+)?(?:(?:an?|the)\s+)?{_LATER}\s+(?:of|from|within|in|using)\s+{_OF_STUDY}"
    # Named as the design, not only as one of the analyses.
    r"|\b(?:design|participants)\s*:\s*(?:(?:an?|this\s+was\s+an?)\s+)?(?:pre-?specified,?\s+)?"
    rf"(?:sub-?group|exploratory|pooled)\s+analys[ie]s\s+(?:of|from)\s+{_OF_STUDY}"
    rf"|\bin\s+an?\s+{_LATER}\s+(?:of|from)\s+{_OF_STUDY}[^.;:]{{0,80}}?,\s+we\s+(?!found|observed)"
    rf"|\ban?\s+{_LATER}\s+(?:{_DONE}\s+(?:using|of|on|from|based\s+on)\s+{_OF_STUDY}"
    rf"|(?:of|from)\s+{_OF_STUDY}[^.;:]{{0,80}}?\s{_DONE})\b",
    re.IGNORECASE,
)

# What a record without a type has to say in its title, if its abstract does not: not "improve power for subgroup
# analysis in trials", nor "a mediation analysis", which is also done with a trial's own results.
_SECONDARY_UNTYPED = re.compile(
    r"(?<!\bfor\s)(?<!\bof\s)\b(?:(?:secondary|post[\s-]*hoc|ancillary)[\s-]+(?:[\w-]+\s+){0,2}?analys[ie]s"
    r"|sub-?analys[ie]s|sub-?stud(?:y|ies)|sub-?group\s+analys[ie]s|pooled\s+(?:[\w-]+\s+){0,2}?analys[ie]s"
    r"|exploratory\s+analys[ie]s(?=\s+(?:of|from)\b))\b(?!\s+in\b)",
    re.IGNORECASE,
)
# About the method or a paper of others.
_NOT_AN_ANALYSIS = re.compile(
    r"\b(?:methods?|methodolog(?:y|ies)|statistical|framework|simulations?|tutorial|guid(?:ance\s+(?:for|on)|elines?)|(?<!-)reporting"
    r"|credibility|challenges|pitfalls|interpret(?:ing|ation)|meta-?analys[ie]s|cochrane|reviews?"
    r"|addendum|commentary|corr\s+insights|repl(?:y|ies))\b",
    re.IGNORECASE,
)
_OTHER_DATA = r"(?:registr(?:y|ies)|cohorts?|surveys?|observational|cross-sectional|pre-?clinical|animals?)\b"
_NO_TRIAL_TITLE = re.compile(rf"\b{_OTHER_DATA}", re.IGNORECASE)
# "A secondary analysis of a retrospective multinational cohort study", whatever its title says of trials.
_OF_OTHER_DATA = re.compile(
    rf"\b{_LATER}\s+(?:of|from|using)\s+(?:(?!(?:trials?|RCTs?|randomi[sz]ed)\b)[^\s;:.]+\s+){{0,8}}?{_OTHER_DATA}"
    r"(?!\s+(?:[^\s;:.]+\s+){0,6}?(?:trials?|RCTs?)\b)",
    re.IGNORECASE,
)
_PHASE = r"\bphase\s*-?\s*(?:[1-4]|I{1,3}|IV)(?:[ab]|\b)"
_TRIAL_TITLE = re.compile(rf"{_PHASE}|\btrials?\b|\bRCTs?\b|\brandomi[sz]ed\b", re.IGNORECASE)
# Trials of others are pooled too, as in a meta-analysis; these are named or were run by one sponsor.
_POOLED = re.compile(r"\bpooled\b", re.IGNORECASE)
_POOLED_TRIALS = re.compile(rf"{_PHASE}|\b(?:of|from)\s+the\s+[^:]*\btrials?\b", re.IGNORECASE)
_TRIAL_ABSTRACT = re.compile(
    r"\b(?:was|were)\s+(?:[\w:-]+\s+)?randomi[sz]ed\b|\brandomly\s+(?:assigned|allocated)\b|\bplacebo\b"
    r"|\b(?:the|an?|this)\s+(?:[^\s.;:]+\s+){0,5}?"
    rf"(?:randomi[sz]ed\s+(?:[^\s.;:]+\s+){{0,3}}?(?:trial|study)\b|clinical\s+trial\b|{_PHASE})",
    re.IGNORECASE,
)
# "CLINICAL TRIAL REGISTRATION: ..." closes the abstract of a registered cohort too.
_REGISTRATION = re.compile(
    r"\btrials?\W+(?:regist\w+|number|identifier|ID)\b|\bregistry\s+of\s+clinical\s+trials\b", re.IGNORECASE
)
# With a registration number a trial need only be named, unless the text speaks of another kind of study.
_NAMED_TRIAL = re.compile(
    rf"\b(?:trials?|RCTs?|randomi[sz](?:ed|ation)|placebo|open-label|(?:double|single)-blind(?:ed)?)\b|{_PHASE}",
    re.IGNORECASE,
)
_OTHER_STUDY = re.compile(
    rf"\b(?:{_OTHER_DATA}|(?:retrospective|real-world|non-?interventional|post-?marketing)\b)", re.IGNORECASE
)

_STUDY = r"(?:trials?|stud(?:y|ies)|program(?:me)?|project)\b"
_UP_TO_STUDY = rf"(?:[^\s:?!]+\s+){{0,14}}?(?:[^\s:?!]+-)?{_STUDY}"
# Titles that beside a registration number surely mean a paper on how a trial was set up.
_DESIGN_TITLE = re.compile(
    # "Design and implementation of the X trial", "objectives and design of a study"
    rf"(?:{_PART}(?:the\s+)?(?:(?:study|trial|statistical)\s+)?|\band\s+)designs?(?:\s+and\s+[\w-]+){{0,2}}\s+of\s+{_UP_TO_STUDY}"
    rf"|{_PART}(?:design|rationale),\s+(?:and\s+)?(?:rationale|objectives|aims|method|protocol|statistic|sample|recruitment|challenges)"
    rf"|{_PART}rationale\s+(?:and\s+(?:[\w-]+\s+)?description|behind\s+the)\b"
    # Not "designing a module to help patients with asthma - a pilot study".
    rf"|{_PART}designing\s+(?:the|an?)\s+(?:[^\s:?!]+\s+){{0,6}}?{_STUDY}"
    # "X trial: study design and population", "TONIC trial design"
    rf"|{_PART}(?:(?:the|[\w-]+\s+and)\s+)?(?:study|trial)\s+design(?=\W*$|\s*[,:]|\s+(?:and|for|of|considerations)\b)"
    r"|\b(?-i:[A-Z][A-Z0-9-]{2,}(?:\s+[IVX\d]+)?)\s+(?:study|trial)\s+design(?=\W*$|\s*[,:]|\s+and\b)"
    r"|\bdesign(?:,?\s+(?:and\s+)?[\w-]+){0,2},?\s+and\s+(?:baseline|patient|participant)\s+(?:[\w-]+\s+)?(?:characteristics|data)\b"
    r"|\b(?:challenges|issues)\s+(?:of|in)\s+(?:(?:the\s+)?(?:study|trial)\s+design|(?:conducting|designing)\s+an?)\b"
    r"|\bmethodologic(?:al)?\s+(?:issues|challenges|considerations|description)\s+(?:of|in|for)\s+(?:the|an?)\b"
    rf"|{_PART}(?:the\s+)?method(?:s|ology)\s+of\s+(?:the|an?)\s+{_UP_TO_STUDY}",
    re.IGNORECASE,
)
# Not a "protocol-specified analysis", "a conditioning design" or "the design and results of".
_DESIGN_ABSTRACT = re.compile(
    r"\b(?:we|here|article|paper|report|manuscript|publication)\b[^.]{0,60}?"
    r"\b(?:describes?|reports?|presents?|outlines?|details?|discuss(?:es)?|summari[sz]es?)\s+(?:here\s+)?(?!an?\s)"
    r"(?:[\w-]+,?\s+(?:and\s+)?){0,5}?(?:design|rationale|protocol|methods|methodology)(?=,|\s+(?:and|of|for)\b)"
    r"(?!,?\s+(?:and\s+)?(?:(?!baseline)[\w-]+,?\s+(?:and\s+)?){0,2}(?:results|findings)\b)"
    r"|\b(?:aims?|intends?|plans?)\s+to\s+(?:recruit|enrol+|randomi[sz]e)\b"
    # Its own sentence: "the results of this study will help" follows results.
    r"|(?:(?:^|[.:]\s+)(?:this|our|the)\s+(?:[\w-]+\s+){0,2}?(?:trial|study)|\bdiscussion:\s+(?:[\w+'-]+\s+){0,7}?[\w+'-]+)"
    r"\s+will\s+(?:provide|determine|inform|clarify|establish|show|help)\b",
    re.IGNORECASE,
)
# 0.05 alone is a threshold.
_COMPARED = re.compile(
    r"\bp\s*(?:-?\s?values?)?\s*[<=>\u2264]\s*0?[.\u00b7](?!05\b)\d|\b(?:9\d(?:\.5)?\s*%\s*)?CI\b\W{0,3}\d",
    re.IGNORECASE,
)
# Where a labelled part starts, and the label of the one with the results; "ESTIMATED DATES FOR RESULTS" is none.
_PARTS = re.compile(
    r"(?<!\S)(?<![A-Z]\s)(?=[A-Z][A-Z /&,()-]{3,60}:\s|(?:Methods|Results|Findings|Conclusions?|Discussion):\s)"
)
_RESULTS_PART = re.compile(r"(?!ESTIMATED|EXPECTED)[^:]*\b(?:RESULTS?|FINDINGS)\b[^:]*:", re.IGNORECASE)
_SENTENCES = re.compile(r"(?<=[.;?!])\s+(?=[A-Z0-9])")
_PAST = re.compile(
    r"\b(?:was|were|had|did|found|(?:enrol+|recruit|randomi[sz]|complet|consent|achiev|improv|demonstrat|show|experienc"
    r"|report|compris|consist|receiv|increas|decreas|reduc|develop|enter|observ|result|di)ed)\b",
    re.IGNORECASE,
)
_NOT_PAST = re.compile(
    r"\b(?:will|is|are|would|should|may|might|can|could|expect\w*|anticipat\w*|plan\w*|aims?|estimated|assum\w+"
    r"|sample\s+size)\b|%\s+power\b",
    re.IGNORECASE,
)
_PEOPLE = re.compile(
    r"\b(?:patients|participants|subjects|(?:wo)?men|children|infants|adults|individuals|persons|people|students|we"
    r"|groups?|arms?)\b",
    re.IGNORECASE,
)
_MEASURED = re.compile(
    r"\d\s*%|\u00b1|\bn\s*=\s*\d|\b(?:mean|median)\b|\bsignificant"
    r"|\b(?:lower|higher|greater|better|worse|shorter|longer)\s+than\b",
    re.IGNORECASE,
)
_RESULTS_TITLE = re.compile(r"(?<!baseline )(?<!expected )(?<!recruitment )\b(?:results|findings)\b", re.IGNORECASE)
_WITH_RESULTS = re.compile(
    r"\b(?:design|rationale|methods?|protocol|characteristics)\b,?\s+(?:and\s+)?(?:[\w-]+\s+){0,3}(?:results|findings)\b",
    re.IGNORECASE,
)


def _announces(title: str) -> bool:
    """Whether the title is that of a protocol or design paper, which has no results of the trial."""
    if _WITH_RESULTS.search(title):
        return False
    return title_announces_study(title) or _DESIGN_TITLE.search(title) is not None


def _tells_findings(abstract: str) -> bool:
    """Whether an abstract compares groups, or says in the past tense what was found.

    In a part with the results every such sentence counts, elsewhere one about people with something measured.
    """
    if _COMPARED.search(abstract):
        return True
    for part in _PARTS.split(" ".join(abstract.split())):
        of_results = _RESULTS_PART.match(part) is not None
        for sentence in _SENTENCES.split(part):
            if _PAST.search(sentence) is None or _NOT_PAST.search(sentence):
                continue
            if of_results or (_PEOPLE.search(sentence) and _MEASURED.search(sentence)):
                return True
    return False


def _describes_design(title: str, abstract: str) -> bool:
    """Whether the abstract only describes a study or says how it will be done, and nothing shows results."""
    if _RESULTS_TITLE.search(title):
        return False
    planned = abstract_announces_study(abstract) or _DESIGN_ABSTRACT.search(abstract) is not None
    return planned and not _tells_findings(abstract)


def stated_role(design: StudyDesign, *, title: str = "", abstract: str = "") -> tuple[PaperRole | None, bool]:
    """The role a paper states, and whether it was read from its text and not from PubMed's types.

    ``None`` means that neither PubMed nor the paper says what it is.
    """
    if role := _FAMILY_ROLES.get(design.family):
        return role, design.heuristic
    # PubMed types many of these "Randomized Controlled Trial" too.
    if _announces(title):
        return "protocol", True
    if _describes_design(title, abstract):
        return "protocol", True
    if (
        not _OWN_RESULTS.search(title) and _SECONDARY_TITLE.search(_WITH_ANALYSIS.sub("", title))
    ) or _SECONDARY_ABSTRACT.search(abstract):
        return "secondary_analysis", True
    if design.family == FAMILY_TRIAL:
        return "trial_report", design.heuristic
    return None, False


def _analyses_a_trial(title: str, abstract: str, *, registered: bool) -> bool:
    """Whether a paper without a type, which calls itself a secondary analysis, is one of a trial.

    Surveys and cohorts are analysed again too, and some papers with such a title are about the method.
    """
    if _NOT_AN_ANALYSIS.search(title) or not (_SECONDARY_UNTYPED.search(title) or _SECONDARY_ABSTRACT.search(abstract)):
        return False
    if _OF_OTHER_DATA.search(abstract):
        return False
    pooled = _POOLED.search(title) is not None
    if (_POOLED_TRIALS if pooled and not registered else _TRIAL_TITLE).search(title):
        return True
    if _NO_TRIAL_TITLE.search(title):
        return False
    said = _REGISTRATION.sub(" ", abstract)
    if not pooled and _TRIAL_ABSTRACT.search(said):
        return True
    # A cohort can be registered too.
    named = f"{title}\n{said}"
    return registered and _NAMED_TRIAL.search(named) is not None and not _OTHER_STUDY.search(named)


def beside_type(
    name: str | None, design: StudyDesign, *, title: str = "", abstract: str = "", registered: bool = False
) -> str | None:
    """*name*, the type of a trial, and what its text says it is instead: ``rct|protocol?``.

    PubMed tags protocols and secondary analyses "Randomized Controlled Trial" like the trial itself. Of a record
    without a type only a secondary analysis of a trial is told, as ``secondary_analysis?``; *registered* says that
    the record has the number of one.
    """
    role, _from_text = stated_role(design, title=title, abstract=abstract)
    if design.family == FAMILY_TRIAL:
        return f"{name}|{role}?" if role in {"protocol", "secondary_analysis"} else name
    if (
        not design.classified
        and role == "secondary_analysis"
        and _analyses_a_trial(title, abstract, registered=registered)
    ):
        return f"{role}?"
    return name


__all__ = ["PaperRole", "beside_type", "stated_role"]
