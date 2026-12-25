"""What a paper tied to a registered trial says it is: protocol, secondary analysis, review, or a trial report.

A registration number in a paper does not say what the paper reports. This
module repeats only what PubMed's publication types, the title or the abstract
state, and never names the primary report: a paper typed as a trial that does
not call itself a secondary analysis may still be one. The role is the paper's
own and says nothing about which trial it reports.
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
_ANALYSIS = r"(?:[\w-]+\s+){0,2}?analys[ie]s"
_SECONDARY_TITLE = re.compile(
    rf"\bpost[\s-]*hoc\b|\bsub-?stud(?:y|ies)\b|\bre-?analys[ie]s\b|\bancillary\s+(?:study|{_ANALYSIS})\b"
    rf"|(?<!\band\s)\bsecondary\s+(?:{_ANALYSIS}|outcomes?|end\s*-?points?)\b"
    rf"|\b(?:exploratory|sub-?group|pooled|mediation|moderat(?:or|ion)|responder|sensitivity)\s+{_ANALYSIS}\b",
    re.IGNORECASE,
)
# A trial's own report also mentions its post hoc analyses, so the abstract has to say whose data are analysed.
_SECONDARY_ABSTRACT = re.compile(
    r"\bthis\s+(?:[\w-]+\s+){0,2}?(?:secondary|post[\s-]*hoc|ancillary)\s+(?:[\w-]+\s+){0,2}?(?:analysis|study)\b"
    r"|\b(?:secondary|post[\s-]*hoc|ancillary|pooled)\s+(?:[\w-]+\s+){0,2}?analys[ie]s\s+(?:of|from|using)\s+"
    r"(?:[\w'-]+\s+){0,8}?(?:trials?|RCTs?|stud(?:y|ies)|datasets?)\b",
    re.IGNORECASE,
)

_PART = r"(?:^|[:;,.?!)\u2013\u2014-])\s*"
# Wording that only beside a registration number surely means a design paper.
_DESIGN_TITLE = re.compile(
    rf"{_PART}(?:(?:study|trial)\s+)?design(?:\s+and\s+[\w-]+)*\s+of\s+(?:the|an?)\s+(?:[^\s:?!]+\s+){{0,14}}?(?:trial|study)\b"
    r"|\bdesign(?:,?\s+(?:and\s+)?[\w-]+){0,2},?\s+and\s+(?:baseline|patient|participant)\s+(?:[\w-]+\s+)?(?:characteristics|data)\b"
    r"|\bbaseline\s+characteristics\s+and\s+(?:(?:study|trial)\s+)?design\b"
    rf"|{_PART}(?:the\s+)?(?:study|trial)\s+design(?:\s+and\s+(?:rationale|method(?:s|ology)?|protocol))?(?:\W*$|\s+(?:for|of)\s+an?\b)",
    re.IGNORECASE,
)
_WITH_RESULTS = re.compile(
    r"\b(?:design|rationale|methods?|protocol|characteristics)\b,?\s+(?:and\s+)?(?:[\w-]+\s+){0,3}(?:results|findings)\b",
    re.IGNORECASE,
)


def _announces(title: str) -> bool:
    """Whether the title is that of a protocol or design paper, which has no results of the trial."""
    if _WITH_RESULTS.search(title):
        return False
    return title_announces_study(title) or _DESIGN_TITLE.search(title) is not None


def stated_role(design: StudyDesign, *, title: str = "", abstract: str = "") -> tuple[PaperRole | None, bool]:
    """The role a paper states, and whether it was read from its text and not from PubMed's types.

    ``None`` means that neither PubMed nor the paper says what it is.
    """
    if role := _FAMILY_ROLES.get(design.family):
        return role, design.heuristic
    # PubMed types many of these "Randomized Controlled Trial" too.
    if _announces(title):
        return "protocol", True
    if _SECONDARY_TITLE.search(title) or _SECONDARY_ABSTRACT.search(abstract):
        return "secondary_analysis", True
    if design.family == FAMILY_TRIAL:
        return "trial_report", design.heuristic
    return None, False


__all__ = ["PaperRole", "stated_role"]
