"""Publication integrity: retractions, expressions of concern, errata and updates.

A record's integrity status is assembled from provider metadata that each
source already returns, so no extra request is needed:

* PubMed ``PublicationType``: ``Retracted Publication`` marks the article;
  ``Retraction Notice``, ``Published Erratum`` and ``Expression of Concern``
  mark the notice.
* PubMed ``CommentsCorrectionsList`` links (``RetractionIn``, ``ErratumIn``,
  ``ExpressionOfConcernIn`` ...), which name the notice PMID, or another
  version of the article (``RetractedandRepublishedIn``, ``UpdateIn`` ...).
* OpenAlex ``is_retracted``.
* Crossref ``updated-by`` (Crossmark and Retraction Watch notices attached to
  the original DOI).

The status is a statement about indexing, not about scientific validity: a
``none_found`` result means no provider recorded a notice, never that the
article is sound. A notice record itself (an erratum or a retraction notice)
is reported as ``is_notice`` so it is not mistaken for the article it updates.
It is retracted only when PubMed retracts the record itself, and an article
that was corrected and republished is a study even when PubMed also types it as
an erratum. ``status`` is the most serious mark; ``marks`` names every one.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

INTEGRITY_SCHEMA_VERSION = 1

STATUS_RETRACTED = "retracted"
STATUS_PARTIALLY_RETRACTED = "partially_retracted"
STATUS_EXPRESSION_OF_CONCERN = "expression_of_concern"
STATUS_CORRECTED = "corrected"
STATUS_UPDATED = "updated"
STATUS_NONE_FOUND = "none_found"

#: Most severe first. The headline status is the most severe notice found.
STATUS_SEVERITY: tuple[str, ...] = (
    STATUS_RETRACTED,
    STATUS_PARTIALLY_RETRACTED,
    STATUS_EXPRESSION_OF_CONCERN,
    STATUS_CORRECTED,
    STATUS_UPDATED,
    STATUS_NONE_FOUND,
)

#: The label of a published notice that has no mark itself, and the status of its link to the republished article.
MARK_NOTICE_RECORD = "notice_record"

#: Statuses that should stop an agent from citing the work without comment.
CAUTION_STATUSES = frozenset({STATUS_RETRACTED, STATUS_PARTIALLY_RETRACTED, STATUS_EXPRESSION_OF_CONCERN})

# PubMed CommentsCorrections RefType -> status of the record carrying the link.
# Only links that point *from* the original article *to* a notice change the
# original's status. Notice links (below) mark the notice itself.
_PUBMED_INBOUND_REFTYPES: Mapping[str, str] = {
    "retractionin": STATUS_RETRACTED,
    "partialretractionin": STATUS_PARTIALLY_RETRACTED,
    "expressionofconcernin": STATUS_EXPRESSION_OF_CONCERN,
    "erratumin": STATUS_CORRECTED,
    "correctedandrepublishedin": STATUS_CORRECTED,
    "retractedandrepublishedin": STATUS_RETRACTED,
    "updatein": STATUS_UPDATED,
    "republishedin": STATUS_UPDATED,
    # The replacement article itself, not a notice about the earlier version.
    "retractedandrepublishedfrom": STATUS_UPDATED,
    "correctedandrepublishedfrom": STATUS_UPDATED,
    "republishedfrom": STATUS_UPDATED,
}
_REPUBLISHED_LINKS = frozenset({"retractedandrepublishedin", "retractedandrepublishedfrom"})
# Links whose PMID is another version of the article rather than a notice. A
# republished article may link to its notice as well, so "from" is all they say.
# "Retracted and republished in" is the replacement when the record also names
# the retraction; alone it may be the notice (JAMA), so PubMed's words stay.
NEWER_VERSION = "newer_version"
_PUBMED_VERSION_LINKS: Mapping[str, str] = {
    "retractedandrepublishedin": "retracted_and_republished_in",
    "correctedandrepublishedin": "replaced_by",
    "updatein": NEWER_VERSION,
    "republishedin": "republished_in",
    "retractedandrepublishedfrom": "republished_from",
    "correctedandrepublishedfrom": "republished_from",
    "republishedfrom": "republished_from",
}
_REPUBLISHED_FROM_LINKS = frozenset(kind for kind, word in _PUBMED_VERSION_LINKS.items() if word == "republished_from")
# On a notice, the later version is that of the article the notice is about.
_NOTICE_VERSION_LINKS: Mapping[str, str] = {
    "retractedandrepublishedin": "republished_article",
    "correctedandrepublishedin": "republished_article",
    "republishedin": "republished_article",
    "updatein": NEWER_VERSION,
}
#: Links to a version that came after the record.
_LATER_VERSION_LINKS = frozenset(kind for kind, word in _PUBMED_VERSION_LINKS.items() if word != "republished_from")
_ERRATUM_TYPE = "published erratum"
_ERRATUM_REFTYPE = "erratumfor"
_PUBMED_NOTICE_REFTYPES = frozenset(
    {
        "retractionof",
        "partialretractionof",
        "expressionofconcernfor",
        _ERRATUM_REFTYPE,
    }
)
# The article that supersedes a preprint or an earlier edition: an ordinary record.
_PUBMED_UPDATE_REFTYPES = frozenset({"updateof"})

#: From a comment, notice or newer version to the article it is about, and how :func:`refers_to` writes it.
_REFERS_TO = {
    "commenton": "comment_on",
    "erratumfor": "erratum_for",
    "expressionofconcernfor": "expression_of_concern_for",
    "partialretractionof": "partial_retraction_of",
    "retractionof": "retraction_of",
    "updateof": "update_of",
}
#: Every RefType the parser keeps; what a comment is on is no integrity link and changes no status.
PUBMED_LINK_REFTYPES = frozenset(_PUBMED_INBOUND_REFTYPES) | frozenset(_REFERS_TO)

_RETRACTED_TYPE = "retracted publication"
# NLM renamed "Retraction of Publication" to "Retraction Notice"; cached and
# Europe PMC records may still carry the old name.
_PUBMED_NOTICE_TYPES = frozenset(
    {"retraction notice", "retraction of publication", _ERRATUM_TYPE, "expression of concern"}
)

# Crossref ``updated-by[].type`` (Crossmark / Retraction Watch vocabulary), with
# the publisher spellings and misspellings seen live. Other live types, such as
# ``comment`` or ``article``, are not integrity notices.
_CROSSREF_UPDATE_TYPES: Mapping[str, str] = {
    "retraction": STATUS_RETRACTED,
    "retration": STATUS_RETRACTED,
    "retracion": STATUS_RETRACTED,
    "withdrawal": STATUS_RETRACTED,
    "removal": STATUS_RETRACTED,
    "partial_retraction": STATUS_PARTIALLY_RETRACTED,
    "expression_of_concern": STATUS_EXPRESSION_OF_CONCERN,
    "correction": STATUS_CORRECTED,
    "erratum": STATUS_CORRECTED,
    "corrigendum": STATUS_CORRECTED,
    "err": STATUS_CORRECTED,
    "corrected": STATUS_CORRECTED,
    "corrected_article": STATUS_CORRECTED,
    "addendum": STATUS_UPDATED,
    "clarification": STATUS_UPDATED,
    "publisher_note": STATUS_UPDATED,
    "new_version": STATUS_UPDATED,
    "new_edition": STATUS_UPDATED,
}
# A record that updates an earlier version is an article, not a notice.
_CROSSREF_VERSION_TYPES = frozenset({"new_version", "new_edition"})

_DOI_RE = re.compile(r"\b10\.\d{4,9}/[^\s;]+")
# Every version of a Cochrane review has its number: "10.1002/14651858.CD004667.pub6".
_REVIEW_DOI_RE = re.compile(r"10\.1002/14651858\.(?P<number>(?:CD|MR)\d{6})(?:\.pub(?P<version>\d+))?$", re.IGNORECASE)
_REVIEW_NUMBER_RE = re.compile(r"\b(?:CD|MR)\d{6}\b")
# "J Am Coll Cardiol. 2014 Feb 25;63(7):746. doi: 10.1016/..."
_CITED_PLACE_RE = re.compile(r"\s*([^;]+?)[.\s]\s*(\d{4})\b[^;:]*;\s*([^:;]+?)\s*:\s*([\w-]+)")
# What NLM writes for an article without a PMID: "Oncotarget. 7:14605.", "Endocr Relat Cancer. 24(1):17."
_NOTICE_SUBJECT_RE = re.compile(
    r"(?P<journal>.+?)\.\s+(?:(?P<year>\d{4})\b[^;:]*;\s*)?(?P<volume>[^\s:;()]+)(?:\((?P<issue>[^)]*)\))?\s*:\s*(?P<page>\w+)"
)
_MARKUP_RE = re.compile(r"<[^>]*>")
# Titles that only a notice carries: "Retraction: ...", "Retraction Notice",
# "Expression of Concern: ...", "...: Retraction". An article about tissue
# retraction, drug withdrawal or arsenic removal must not match, nor must the
# "Retracted:" prefix of the retracted article itself.
_NOTICE_TITLE_RE = re.compile(
    r"""
    ^\W*(?:
        (?:editorial\s+)?expressions?\s+of\s+concerns?\b
        | (?:partial\s+)?retraction\s*(?:$|[:—]|\s[-–]\s|(?:notice|note|statement|to)\b)
        | (?:withdrawal|removal)\s*(?:$|(?:notice|note|statement)\b)
        | (?:erratum|corrigendum)\b
        | (?:notice|statement)\s+of\s+(?:retraction|withdrawal|removal)\b
    )
    | :\s*(?:retraction|expressions?\s+of\s+concerns?)\W*$
    """,
    re.IGNORECASE | re.VERBOSE,
)

# Of a record that PubMed links to a republished article.
_REPUBLICATION_TITLE_RE = re.compile(r"\bretraction\s+and\s+re(?:publication|placement)\b", re.IGNORECASE)
# "Withdrawal: TITLE" heads the withdrawn article's own record as well, which has an abstract.
_WITHDRAWAL_TITLE_RE = re.compile(r"^\W*withdrawal\s*:", re.IGNORECASE)


@dataclass(frozen=True)
class IntegrityNotice:
    """One notice that changes how a work may be cited."""

    status: str
    source: str
    kind: str
    pmid: str | None = None
    doi: str | None = None
    citation: str | None = None
    date: str | None = None
    #: How the linked work relates to this one when it is another version, not a notice.
    version: str | None = None

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {"status": self.status, "source": self.source, "kind": self.kind}
        for key in ("version", "pmid", "doi", "citation", "date"):
            value = getattr(self, key)
            if value:
                payload[key] = value
        return payload


@dataclass(frozen=True)
class PublicationIntegrity:
    """Integrity status of one work, with the notices that support it."""

    status: str = STATUS_NONE_FOUND
    notices: tuple[IntegrityNotice, ...] = ()
    is_notice: bool = False
    checked_sources: tuple[str, ...] = field(default_factory=tuple)

    @property
    def caution(self) -> bool:
        """Whether the work should not be cited without disclosing the notice."""
        return self.status in CAUTION_STATUSES

    @property
    def flagged(self) -> bool:
        """Whether anything worth showing was found."""
        return self.status != STATUS_NONE_FOUND or self.is_notice

    @property
    def label(self) -> str:
        """One-word status that tells a notice record apart from a clean article."""
        return MARK_NOTICE_RECORD if self.is_notice and self.status == STATUS_NONE_FOUND else self.status

    @property
    def notice_pmids(self) -> tuple[str, ...]:
        """The notices behind the status; another version of the article is none."""
        return tuple(self._linked(self.status, None))

    @property
    def marks(self) -> tuple[str, ...]:
        """Every mark, most serious first: ``retracted:38552648``, ``replaced_by:38548406``.

        A notice PubMed cites without a PMID has its citation: ``corrected (no PMID: Lancet. 2011 ...)``.
        """
        found: list[str] = []
        for status, version, pmids in self._groups():
            word = version or status
            cited = self._without_pmid(status, version)
            found += [f"{word}:{pmid}" for pmid in pmids] + [f"{word} ({text})" for text in cited] or [word]
        return tuple(found)

    def _without_pmid(self, status: str, version: str | None) -> dict[str, None]:
        """What PubMed says about the notices it gives no PMID for."""
        return dict.fromkeys(
            f"no PMID: {' '.join(notice.citation.replace('|', '/').split())}"
            if notice.citation
            else "PubMed names no notice"
            for notice in self.notices
            if not notice.pmid and notice.source == "pubmed" and notice.status == status and notice.version == version
        )

    @property
    def linked_notices(self) -> tuple[str, ...]:
        """The PMIDs of every notice about the work, whatever its kind; another version is none."""
        return tuple(dict.fromkeys(item.pmid for item in self.notices if item.pmid and not item.version))

    @property
    def notice_texts(self) -> tuple[str, ...]:
        """Every notice and other version with PubMed's citation of it, which has its date: ``retracted: Lancet. 2020 ...``."""
        return tuple(
            f"{notice.version or notice.status}: {notice.citation or 'PubMed names none'}"
            f" ({f'PMID {notice.pmid}' if notice.pmid else 'no PMID'})"
            for notice in self.notices
        )

    @property
    def badge(self) -> str | None:
        """Every mark in one Markdown-safe label, or ``None`` when nothing was found."""
        labels: dict[str, list[str]] = {}
        for status, version, pmids in self._groups():
            linked = labels.setdefault(status, [])
            word = version.replace("_", " ") if version else "notice"
            if pmids:
                linked.append(f"{word} PMID {', '.join(pmids)}")
            linked += [
                f"{word} without a PMID{text[7:]}"
                for text in self._without_pmid(status, version)
                if text.startswith("no PMID")
            ]
        parts = [
            status.replace("_", " ").upper() + (f": {'; '.join(linked)}" if linked else "")
            for status, linked in labels.items()
        ]
        return f"[{' / '.join(parts)}]" if parts else None

    def _linked(self, status: str, version: str | None) -> dict[str, None]:
        return dict.fromkeys(
            notice.pmid
            for notice in self.notices
            if notice.pmid and notice.status == status and notice.version == version
        )

    def _groups(self) -> list[tuple[str, str | None, list[str]]]:
        """``(status, version, PMIDs)`` of the notices, then of the other versions, per status, most serious first."""
        groups: list[tuple[str, str | None, list[str]]] = []
        for status in (*STATUS_SEVERITY, MARK_NOTICE_RECORD):
            versions = dict.fromkeys(notice.version for notice in self.notices if notice.status == status)
            if (versions and status != STATUS_UPDATED) or (self.is_notice and status == MARK_NOTICE_RECORD):
                # "retracted" is said even when only the replacement is known.
                versions = {None: None, **versions}
            groups += [(status, version, list(self._linked(status, version))) for version in versions]
        return groups

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "schema_version": INTEGRITY_SCHEMA_VERSION,
            "status": self.status,
            "caution": self.caution,
            "notices": [notice.to_dict() for notice in self.notices],
            "checked_sources": list(self.checked_sources),
        }
        if marks := self.marks:
            payload["marks"] = list(marks)
        if self.is_notice:
            payload["is_notice"] = True
        if self.status == STATUS_NONE_FOUND:
            payload["note"] = "No provider recorded a notice; this is not a validity judgement."
        return payload


def refers_to(raw: Mapping[str, Any]) -> tuple[str, ...]:
    """The article a comment, notice or newer version is about: ``comment_on:21807543``, ``erratum_for:35155857``.

    One PubMed gives no PMID for has its citation: ``comment_on (no PMID: Lancet. 2011 ...)``.
    """
    found = []
    for link in raw.get("comments_corrections") or ():
        if word := _REFERS_TO.get(_text(link.get("ref_type")).casefold()):
            pmid, cited = _text(link.get("pmid")), _text(link.get("ref_source")).replace("|", "/")
            found.append(f"{word}:{pmid}" if pmid else f"{word} (no PMID: {cited or 'PubMed names none'})")
    return tuple(dict.fromkeys(found))


def _text(value: object) -> str:
    return value.strip() if isinstance(value, str) else str(value).strip() if value is not None else ""


def _cited_place(citation: object) -> str:
    """Journal, year, volume and page of a citation, as they compare: ``j am coll cardiol 2014 63(7):746``.

    Without a volume or page it is empty, so an incomplete citation is like no other.
    """
    match = _CITED_PLACE_RE.match(_text(citation))
    return " ".join(match.groups()).casefold() if match else ""


def _names_doi(text: object, doi: str) -> bool:
    return doi in {found.casefold().rstrip(".),") for found in _DOI_RE.findall(_text(text))}


def _is_republished_article(types: set[str], kinds: set[str], raw: Mapping[str, Any]) -> bool:
    """Whether a record that PubMed also types as an erratum is the corrected article, published again."""
    return (
        not kinds.isdisjoint(_REPUBLISHED_FROM_LINKS)
        and types & _PUBMED_NOTICE_TYPES <= {_ERRATUM_TYPE}
        and kinds & _PUBMED_NOTICE_REFTYPES <= {_ERRATUM_REFTYPE}
        and not _has_notice_title(raw)
    )


def _is_untyped_notice(kinds: set[str], raw: Mapping[str, Any]) -> bool:
    """Whether a record with a republication link is the notice of it, which PubMed often files as an article."""
    if kinds.isdisjoint(_REPUBLISHED_LINKS):
        return False
    title = _text(raw.get("title"))
    return _has_notice_title(raw) or (
        "retractedandrepublishedin" in kinds
        and (
            _REPUBLICATION_TITLE_RE.search(title) is not None
            or (_WITHDRAWAL_TITLE_RE.search(title) is not None and not _text(raw.get("abstract")))
        )
    )


def cochrane_review(raw: Mapping[str, Any]) -> tuple[str, int] | None:
    """The number of a Cochrane review and the version a record is, by its DOI: ``("CD004667", 6)``."""
    match = _REVIEW_DOI_RE.match(_text(raw.get("doi")))
    return (match["number"].upper(), int(match["version"] or 1)) if match else None


def linked_review(link: Mapping[str, Any]) -> str:
    """The number of the Cochrane review that a link names, or ``""``."""
    match = _REVIEW_NUMBER_RE.search(_text(link.get("ref_source")).upper())
    return match[0] if match else ""


def is_newer_version_link(link: Mapping[str, Any]) -> bool:
    return _PUBMED_VERSION_LINKS.get(_text(link.get("ref_type")).casefold()) == NEWER_VERSION


def _links(raw: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    """The links of a record, of the newer versions of a Cochrane review only its own ones when there are any.

    PubMed ties some versions to one of another review as well: 23450543, CD003774, to CD004667.
    """
    links = [link for link in raw.get("comments_corrections") or () if isinstance(link, Mapping)]
    review = cochrane_review(raw)
    if review and any(is_newer_version_link(link) and linked_review(link) == review[0] for link in links):
        return [link for link in links if not is_newer_version_link(link) or linked_review(link) in {"", review[0]}]
    return links


def _pubmed_notices(raw: Mapping[str, Any]) -> tuple[list[IntegrityNotice], bool]:
    types = {_text(value).casefold() for value in raw.get("publication_types") or ()}
    links = [(_text(link.get("ref_type")).casefold(), link) for link in _links(raw)]
    kinds = {kind for kind, _ in links}
    own_doi = _text(raw.get("doi")).casefold().rstrip(".),")
    own_links = [
        kind == "retractedandrepublishedin" and _names_doi(link.get("ref_source"), own_doi) for kind, link in links
    ]
    typed_notice = not types.isdisjoint(_PUBMED_NOTICE_TYPES) or not kinds.isdisjoint(_PUBMED_NOTICE_REFTYPES)
    # "Retracted and republished" where the link or the withdrawal statement names
    # this record's own DOI: the record is the withdrawn article, whatever its title.
    withdrawn_itself = any(own_links) or (
        "retractedandrepublishedin" in kinds and not typed_notice and _names_doi(raw.get("abstract"), own_doi)
    )
    retracted = _RETRACTED_TYPE in types or "retractionin" in kinds or withdrawn_itself
    is_notice = (typed_notice and not _is_republished_article(types, kinds, raw)) or (
        not retracted and _is_untyped_notice(kinds, raw)
    )

    # PubMed may give one notice twice, with its PMID and without.
    with_pmid = {(kind, _cited_place(link.get("ref_source"))) for kind, link in links if _text(link.get("pmid"))}
    notices = []
    for (kind, link), own in zip(links, own_links, strict=True):
        place = _cited_place(link.get("ref_source"))
        if place and not _text(link.get("pmid")) and (kind, place) in with_pmid:
            continue
        status, version = _PUBMED_INBOUND_REFTYPES.get(kind), _PUBMED_VERSION_LINKS.get(kind)
        if status is None:
            continue
        if is_notice and version and not own:
            if kind not in _NOTICE_VERSION_LINKS:
                continue
            status, version = MARK_NOTICE_RECORD, _NOTICE_VERSION_LINKS[kind]
        elif retracted and kind == "retractedandrepublishedin" and not own:
            version = "replaced_by"
        notices.append(
            IntegrityNotice(
                status=status,
                source="pubmed",
                kind=_text(link.get("ref_type")),
                pmid=_text(link.get("pmid")) or None,
                citation=_text(link.get("ref_source")) or None,
                version=version,
            )
        )
    # The link to the retraction, with its PMID or citation, says more than the bare publication type.
    if _RETRACTED_TYPE in types and not any(
        notice.status == STATUS_RETRACTED and (notice.pmid or notice.citation) and not notice.version
        for notice in notices
    ):
        notices.insert(
            0, IntegrityNotice(status=STATUS_RETRACTED, source="pubmed", kind=f"publication_type:{_RETRACTED_TYPE}")
        )
    return notices, is_notice


def pubmed_notice_subjects(raw: Mapping[str, Any]) -> set[str]:
    """The PMIDs of the articles that a PubMed notice, such as an erratum, is about; empty for any other record."""
    if not _pubmed_notices(raw)[1]:
        return set()
    return {
        _text(link.get("pmid"))
        for link in raw.get("comments_corrections") or ()
        if isinstance(link, Mapping) and _text(link.get("ref_type")).casefold() in _PUBMED_NOTICE_REFTYPES
    } - {""}


def is_erratum_for(notice: Mapping[str, Any], article: Mapping[str, Any]) -> bool:
    """Whether a PubMed erratum says that it is for *article*: by PMID, else by DOI, else by journal, volume and page."""
    pmid, doi = _text(article.get("pmid")), _text(article.get("doi")).casefold()
    for link in notice.get("comments_corrections") or ():
        if _text(link.get("ref_type")).casefold() != _ERRATUM_REFTYPE:
            continue
        cited = _text(link.get("ref_source"))
        if named := _text(link.get("pmid")):
            if named == pmid:
                return True
        elif _DOI_RE.search(cited):
            if doi and _names_doi(cited, doi):
                return True
        elif _is_place_of(cited, article):
            return True
    return False


def _is_place_of(citation: str, article: Mapping[str, Any]) -> bool:
    """Whether *citation* gives the journal, volume and first page of *article*, and no other issue or year."""

    def plain(value: object) -> str:
        return " ".join(_text(value).replace(".", " ").casefold().split())

    match = _NOTICE_SUBJECT_RE.match(citation)
    first_page = re.match(r"\w+", plain(article.get("pages")))
    if match is None or first_page is None:
        return False
    own = {
        "journal": plain(article.get("journal_abbrev")),
        "volume": plain(article.get("volume")),
        "page": first_page[0],
    }
    either = {"issue": plain(article.get("issue")), "year": plain(article.get("year"))}
    return all(plain(match[part]) == value for part, value in own.items()) and all(
        not (match[part] and value) or plain(match[part]) == value for part, value in either.items()
    )


def newer_versions(raw: Mapping[str, Any]) -> list[str]:
    """The PMIDs of the versions that supersede a PubMed record; it may name several, and not only the last one."""
    pmids = [_text(link.get("pmid")) for link in _links(raw) if is_newer_version_link(link)]
    return list(dict.fromkeys(filter(str.isdecimal, pmids)))


def preprint_versions(records: Iterable[tuple[str, Mapping[str, Any]]]) -> set[str]:
    """PMIDs and DOIs (casefolded) of the earlier versions this record states it updates.

    PubMed links a published article to its preprint with ``UpdateOf``; the
    reference text carries the preprint's DOI, which is all a preprint server's
    own record shares with it.
    """
    earlier: set[str] = set()
    for _source, raw in records:
        for link in raw.get("comments_corrections") or ():
            if not isinstance(link, Mapping) or _text(link.get("ref_type")).casefold() not in _PUBMED_UPDATE_REFTYPES:
                continue
            earlier.add(_text(link.get("pmid")))
            earlier.update(doi.casefold().rstrip(".") for doi in _DOI_RE.findall(_text(link.get("ref_source"))))
    return earlier - {""}


def is_unlinked_preprint(raw: Mapping[str, Any]) -> bool:
    """Whether a PubMed record is a preprint that names no later version; one may be published all the same."""
    links = {
        _text(link.get("ref_type")).casefold()
        for link in raw.get("comments_corrections") or ()
        if isinstance(link, Mapping)
    }
    types = {_text(kind).casefold() for kind in raw.get("publication_types") or ()}
    return "preprint" in types and links.isdisjoint(_LATER_VERSION_LINKS)


def _openalex_notices(raw: Mapping[str, Any]) -> list[IntegrityNotice]:
    if raw.get("is_retracted") is True:
        return [IntegrityNotice(status=STATUS_RETRACTED, source="openalex", kind="is_retracted")]
    return []


def _crossref_date(update: Mapping[str, Any]) -> str | None:
    updated = update.get("updated")
    if isinstance(updated, Mapping):
        parts = updated.get("date-parts")
        if isinstance(parts, list) and parts and isinstance(parts[0], list):
            return "-".join(f"{int(part):02d}" if index else str(int(part)) for index, part in enumerate(parts[0]))
    return None


def _crossref_updates(value: object) -> list[tuple[str, str, Mapping[str, Any]]]:
    """Return ``(kind, casefolded DOI, entry)`` for each Crossref update link."""
    if not isinstance(value, (list, tuple)):
        return []
    return [
        (
            _text(entry.get("type")).casefold().replace("-", "_").replace(" ", "_"),
            _text(entry.get("DOI")).casefold(),
            entry,
        )
        for entry in value
        if isinstance(entry, Mapping)
    ]


def _has_notice_title(raw: Mapping[str, Any]) -> bool:
    title = raw.get("title")
    if isinstance(title, (list, tuple)):
        title = title[0] if title else None
    return _NOTICE_TITLE_RE.search(_MARKUP_RE.sub("", _text(title)).strip()) is not None


def _crossref_notices(raw: Mapping[str, Any]) -> tuple[list[IntegrityNotice], bool]:
    own_doi = _text(raw.get("DOI")).casefold()
    updated_by = _crossref_updates(raw.get("updated-by"))
    # Only a link to another work, of a notice type, marks this record as a
    # notice: articles also list themselves, and new versions list the old one.
    notice_targets = {
        doi
        for kind, doi, _entry in _crossref_updates(raw.get("update-to"))
        if kind in _CROSSREF_UPDATE_TYPES and kind not in _CROSSREF_VERSION_TYPES and not (own_doi and doi == own_doi)
    }

    # Some publishers deposit one link in both directions, so the article and
    # its notice each claim to update the other. The record's own title decides
    # which side it is. The retracted status stays whenever that is uncertain,
    # including when Retraction Watch says that this record was updated.
    reversed_links: set[str] = set()
    two_way = notice_targets & {doi for _kind, doi, _entry in updated_by if doi}
    if two_way:
        if _has_notice_title(raw):
            reversed_links = two_way - {
                doi for _kind, doi, entry in updated_by if _text(entry.get("source")).casefold() == "retraction-watch"
            }
        else:
            notice_targets -= two_way

    notices: list[IntegrityNotice] = []
    for kind, doi, update in updated_by:
        status = _CROSSREF_UPDATE_TYPES.get(kind)
        if status is None or doi in reversed_links:
            continue
        if kind in _CROSSREF_VERSION_TYPES and own_doi and doi == own_doi:
            continue
        notices.append(
            IntegrityNotice(
                status=status,
                source=f"crossref:{_text(update.get('source')) or 'publisher'}",
                kind=kind,
                doi=_text(update.get("DOI")) or None,
                date=_crossref_date(update),
            )
        )
    return notices, bool(notice_targets)


def assess_integrity(records: Iterable[tuple[str, Mapping[str, Any]]]) -> PublicationIntegrity:
    """Combine per-source raw records into one integrity status.

    Args:
        records: ``(source_name, raw_record)`` pairs, e.g. from
            ``UnifiedArticle.sources``.
    """
    notices: list[IntegrityNotice] = []
    checked: list[str] = []
    is_notice = False
    for source, raw in records:
        if not isinstance(raw, Mapping):
            continue
        if source == "pubmed" or "comments_corrections" in raw:
            found, notice_record = _pubmed_notices(raw)
            notices.extend(found)
            is_notice = is_notice or notice_record
            if "comments_corrections" in raw:
                checked.append("pubmed")
        elif source == "openalex":
            notices.extend(_openalex_notices(raw))
            if "is_retracted" in raw:
                checked.append("openalex")
        elif source == "crossref":
            found, notice_record = _crossref_notices(raw)
            notices.extend(found)
            is_notice = is_notice or notice_record
            checked.append("crossref")
    unique = tuple(dict.fromkeys(notices))
    status = next(
        (candidate for candidate in STATUS_SEVERITY if any(notice.status == candidate for notice in unique)),
        STATUS_NONE_FOUND,
    )
    return PublicationIntegrity(
        status=status,
        notices=unique,
        is_notice=is_notice,
        checked_sources=tuple(dict.fromkeys(checked)),
    )
