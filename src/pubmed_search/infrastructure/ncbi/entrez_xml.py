"""The XML replies of NCBI's E-utilities as Python dictionaries, lists and strings.

An element is a dictionary of its children, a list of them, or a string. Which of these it is does not show
in a reply with one child or none, so :data:`SHAPES` says it for every element. Markup inside a text is kept:
``H<sub>2</sub>O``.

An element that the tables do not name is left out, with one warning a reply that gives its name. Only where it may
be results, the reply is refused, because fewer results or none would pass for the answer: outside the articles and
documents, that is an unknown element that holds others or stands in a list.

An element with attributes has them as ``attributes``; one without is a plain ``str``, ``list`` or ``dict``.
"""

from __future__ import annotations

import logging
from html.entities import html5
from typing import TYPE_CHECKING, Any, NamedTuple, NoReturn
from xml.parsers import expat  # nosec B406 - entity declarations are refused and nothing external is loaded

if TYPE_CHECKING:
    from collections.abc import Collection, Mapping

    from typing_extensions import Self

logger = logging.getLogger(__name__)

_CHUNK_BYTES = 65_536
_MATHML_NAMESPACE = "http://www.w3.org/1998/Math/MathML"


class NotXMLError(ValueError):
    """The reply is no XML document, such as a web page or JSON."""


class CorruptedXMLError(ValueError):
    """The reply is XML that is cut off, not well-formed, unsafe, or no reply of an E-utility."""


class StringElement(str):
    """The text of an element with ``attributes``."""

    __slots__ = ("attributes",)
    attributes: dict[str, str]

    def __new__(cls, text: str, attributes: dict[str, str] | None = None) -> Self:
        element = super().__new__(cls, text)
        element.attributes = attributes or {}
        return element


class ListElement(list[Any]):
    """The children of an element with ``attributes``, which holds one kind of element."""

    __slots__ = ("attributes",)

    def __init__(self, attributes: dict[str, str]) -> None:
        super().__init__()
        self.attributes = attributes


class DictionaryElement(dict[str, Any]):
    """The children of an element with ``attributes`` by name."""

    __slots__ = ("attributes",)

    def __init__(self, attributes: dict[str, str]) -> None:
        super().__init__()
        self.attributes = attributes


class Shapes(NamedTuple):
    """The elements of one kind of reply."""

    texts: frozenset[str]
    """Elements that hold text, with or without markup, or nothing."""
    lists: Mapping[str, frozenset[str]]
    """Element that is a list -> the elements in it."""
    records: Mapping[str, tuple[str, ...]]
    """Element that is a dictionary -> its children that can occur more than once; each of them is a list."""
    defaults: Mapping[str, Mapping[str, str]]
    """Element -> attributes that the DTD gives it when the reply does not."""


def _shapes(
    texts: str,
    lists: Mapping[str, str],
    records: Mapping[str, str],
    defaults: Mapping[str, Mapping[str, str]] | None = None,
) -> Shapes:
    return Shapes(
        frozenset(texts.split()),
        {tag: frozenset(items.split()) for tag, items in lists.items()},
        {tag: tuple(repeated.split()) for tag, repeated in records.items()},
        defaults or {},
    )


#: Root element of a reply -> the shapes of its elements, written down from the DTD that the reply names:
#: a list holds one element that may repeat, or a choice of elements that may; every other element with
#: children is a dictionary. ``ERROR`` is left out, because it is raised. To check the table against the DTDs
#: that NCBI's replies name today (weekly in ``provider-contracts.yml``):
#: ``PUBMED_RUN_LIVE_TESTS=1 uv run pytest -m integration tests/test_provider_contracts_live.py -k shapes``.
SHAPES: Mapping[str, Shapes] = {
    "eSearchResult": _shapes(  # 20060628/esearch.dtd
        "Count Explode Field FieldNotFound From Id OP OutputMessage PhraseIgnored PhraseNotFound QueryKey "
        "QueryTranslation QuotedPhraseNotFound RetMax RetStart Term To WebEnv",
        {"IdList": "Id", "TranslationSet": "Translation", "TranslationStack": "TermSet OP"},
        {
            "eSearchResult": "",
            "Translation": "",
            "TermSet": "",
            "ErrorList": "PhraseNotFound FieldNotFound",
            "WarningList": "PhraseIgnored QuotedPhraseNotFound OutputMessage",
        },
    ),
    "eSpellResult": _shapes(  # eSpell.dtd
        "CorrectedQuery Database Original Query Replaced",
        {"SpelledQuery": "Replaced Original"},
        {"eSpellResult": ""},
    ),
    "eInfoResult": _shapes(  # 20190110/einfo.dtd
        "Count DbBuild DbName DbTo Description FullName Hierarchy IsDate IsHidden IsNumerical IsRangable "
        "IsTruncatable LastUpdate Menu MenuName Name SingleToken TermCount Warning",
        {"DbList": "DbName", "FieldList": "Field", "LinkList": "Link"},
        {"eInfoResult": "DbInfo", "DbInfo": "", "Field": "", "Link": ""},
    ),
    "eLinkResult": _shapes(  # 20101123/elink.dtd
        "Attribute Category DbFrom DbTo FirstChar HtmlTag IconUrl Id Info LinkName MenuTag Name NameAbbr "
        "Priority QueryKey Score SubProvider SubjectType Url WebEnv",
        {"eLinkResult": "LinkSet", "IdList": "Id", "FirstChars": "FirstChar"},
        {
            "LinkSet": "LinkSetDb LinkSetDbHistory",
            "LinkSetDb": "Link",
            "LinkSetDbHistory": "",
            "Link": "",
            "IdUrlList": "IdUrlSet FirstChars",
            "IdUrlSet": "ObjUrl",
            "ObjUrl": "SubjectType Category Attribute",
            "Provider": "",
            "IdCheckList": "Id IdLinkSet",
            "IdLinkSet": "LinkInfo",
            "LinkInfo": "",
        },
        {"Url": {"LNG": "EN"}, "IconUrl": {"LNG": "EN"}},
    ),
    # 20041029/esummary-v1.dtd, whose ``Item`` elements say their names and types themselves.
    "eSummaryResult": _shapes("Id Item", {"eSummaryResult": "DocSum"}, {"DocSum": ""}),
    "PubmedArticleSet": _shapes(  # pubmed_250101.dtd
        "AbstractText AccessionNumber Acronym Affiliation Agency ArticleId ArticleTitle BookTitle Citation "
        "CitationSubset CoiStatement CollectionTitle CollectiveName CopyrightInformation Country DataBankName "
        "Day DescriptorName ELocationID Edition EndPage ForeName GeneSymbol GeneralNote GrantID Hour "
        "ISOAbbreviation ISSN ISSNLinking Identifier Initials Isbn Issue Item Keyword Language LastName "
        "LocationLabel Medium MedlineDate MedlinePgn MedlineTA Minute Month NameOfSubstance NlmUniqueID Note "
        "NumberOfReferences OtherID PMID Param PublicationStatus PublicationType PublisherLocation "
        "PublisherName QualifierName RefSource RegistryNumber ReportNumber Season Second SectionTitle "
        "SpaceFlightMission StartPage Suffix SupplMeshName Title VernacularTitle Volume VolumeTitle Year",
        {
            "AccessionNumberList": "AccessionNumber",
            "ArticleIdList": "ArticleId",
            "AuthorList": "Author",
            "ChemicalList": "Chemical",
            "CommentsCorrectionsList": "CommentsCorrections",
            "DataBankList": "DataBank",
            "DeleteCitation": "PMID",
            "GeneSymbolList": "GeneSymbol",
            "GrantList": "Grant",
            "History": "PubMedPubDate",
            "InvestigatorList": "Investigator",
            "ItemList": "Item",
            "KeywordList": "Keyword",
            "MeshHeadingList": "MeshHeading",
            "Object": "Param",
            "ObjectList": "Object",
            "PersonalNameSubjectList": "PersonalNameSubject",
            "PublicationTypeList": "PublicationType",
            "Sections": "Section",
            "SupplMeshList": "SupplMeshName",
        },
        {
            "PubmedArticleSet": "PubmedArticle PubmedBookArticle",
            "Abstract": "AbstractText",
            "AffiliationInfo": "Identifier",
            "Article": "ELocationID Language ArticleDate",
            "ArticleDate": "",
            "Author": "Identifier AffiliationInfo",
            "BeginningDate": "",
            "Book": "AuthorList Isbn ELocationID",
            "BookDocument": "LocationLabel Language AuthorList PublicationType KeywordList ItemList ReferenceList",
            "Chemical": "",
            "CommentsCorrections": "",
            "ContributionDate": "",
            "DataBank": "",
            "DateCompleted": "",
            "DateRevised": "",
            "EndingDate": "",
            "Grant": "",
            "Investigator": "Identifier AffiliationInfo",
            "Journal": "",
            "JournalIssue": "",
            "MedlineCitation": (
                "CitationSubset OtherID OtherAbstract KeywordList SpaceFlightMission InvestigatorList GeneralNote"
            ),
            "MedlineJournalInfo": "",
            "MeshHeading": "QualifierName",
            "OtherAbstract": "AbstractText",
            "Pagination": "",
            "PersonalNameSubject": "",
            "PubDate": "",
            "PubMedPubDate": "",
            "Publisher": "",
            "PubmedArticle": "",
            "PubmedBookArticle": "",
            "PubmedBookData": "",
            "PubmedData": "ReferenceList",
            "Reference": "",
            "ReferenceList": "Reference ReferenceList",
            "Section": "Section",
        },
        {
            "ArticleDate": {"DateType": "Electronic"},
            "ArticleId": {"IdType": "pubmed"},
            "Author": {"ValidYN": "Y"},
            "AuthorList": {"CompleteYN": "Y"},
            "DataBankList": {"CompleteYN": "Y"},
            "DescriptorName": {"MajorTopicYN": "N"},
            "ELocationID": {"ValidYN": "Y"},
            "GeneralNote": {"Owner": "NLM"},
            "GrantList": {"CompleteYN": "Y"},
            "Investigator": {"ValidYN": "Y"},
            "Keyword": {"MajorTopicYN": "N"},
            "KeywordList": {"Owner": "NLM"},
            "MedlineCitation": {"Owner": "NLM"},
            "OtherAbstract": {"Language": "eng"},
            "QualifierName": {"MajorTopicYN": "N"},
        },
    ),
}
_NO_SHAPES = _shapes("", {}, {})

#: One article or document of a reply. An unknown element in it is a detail; outside it can be more of them.
_DOCUMENTS = frozenset({"PubmedArticle", "PubmedBookArticle", "DocSum"})

#: ESummary types these two as lists, but a document can have several of only two identifiers in them.
_NAMED_ITEMS = ("ArticleIds", "History")
_REPEATED_IDENTIFIERS = ("pubmed", "medline")


class _Open(NamedTuple):
    """An element whose children are being read."""

    value: Any
    """The list or dictionary they go to."""
    names: Collection[str] | None
    """What a list takes (``None``: everything), or the children of which a dictionary has lists."""


class _Reader:
    """The handlers of one XML document. It does not know its parser, so that no cycle keeps the reply in memory."""

    def __init__(self) -> None:
        self.declared = False
        self.typed = False
        self.document: Any = None
        self._shapes: Shapes | None = None
        self._open: list[_Open] = []
        # The element whose text is being read: its name, its attributes, and how many elements are open in it.
        self._name: str | None = None
        self._attributes: dict[str, str] = {}
        self._depth = 0
        self._math_depth = 0
        self._integer = False
        self._text: list[str] = []
        self._unknown = False
        self._text_in_root = False
        self._in_document = False
        self._left_out: set[str] = set()

    def declaration(self, _version: str, _encoding: str | None, _standalone: int) -> None:
        self.declared = True

    def document_type(self, *_declaration: object) -> None:
        self.typed = True

    def entity_declaration(self, *_declaration: object) -> NoReturn:
        raise CorruptedXMLError("The reply declares XML entities, which NCBI does not and which can be an attack")

    def skipped_entity(self, name: str, is_parameter_entity: bool) -> None:
        """A character by a name that the DTD of the reply declares: these are the names HTML has too."""
        if is_parameter_entity:
            return
        character = html5.get(f"{name};")
        if character is None:
            raise CorruptedXMLError("The reply names an unknown character")
        self.characters(character)

    def characters(self, text: str) -> None:
        if self._name is not None:
            self._text.append(text)

    def start(self, tag: str, attributes: dict[str, str]) -> None:
        if self._name is not None:
            if self._unknown and not self._in_document:
                raise self._failure(f"The reply has an unknown <{self._name[:40]}> that may be results")
            self._depth += 1
            self._text.append(self._markup(tag, attributes))
            return
        shapes = self._shapes
        if shapes is None:
            shapes = self._shapes = SHAPES.get(tag, _NO_SHAPES)
            if shapes is _NO_SHAPES:  # read on, because it may say an ERROR
                self._open.append(_Open({}, ()))
                return
        if tag == "Item" and "Type" in attributes:
            self._start_item(attributes)
            return
        if (defaults := shapes.defaults.get(tag)) is not None:
            attributes = {**defaults, **attributes}
        if (repeated := shapes.records.get(tag)) is not None:
            record = DictionaryElement(attributes) if attributes else {}
            for name in repeated:
                record[name] = []
            self._add(tag, record)
            self._open.append(_Open(record, repeated))
            if tag in _DOCUMENTS:
                self._in_document = True
        elif (allowed := shapes.lists.get(tag)) is not None:
            items = ListElement(attributes) if attributes else []
            self._add(tag, items)
            self._open.append(_Open(items, allowed))
        else:
            self._name = tag
            self._attributes = attributes
            self._unknown = tag not in shapes.texts and shapes is not _NO_SHAPES and tag != "ERROR"

    def end(self, tag: str) -> None:
        name = self._name
        if name is None:
            value, names = self._open.pop()
            if tag in _DOCUMENTS:
                self._in_document = False
            if not self._open:
                self._check_root(tag, value, names)
            return
        if self._depth:
            self._depth -= 1
            if self._math_depth:
                self._math_depth -= 1
            self._text.append(f"</{tag.rpartition(':')[2]}>")
            return
        text = "".join(self._text)
        self._name = None
        self._text = []
        if name == "ERROR":
            if text:
                raise RuntimeError(text)
            return
        self._text_in_root |= len(self._open) == 1
        if self._unknown:
            self._unknown = False
            self._leave_out(name)
        elif self._integer:
            self._integer = False
            self._add(name, int(text) if text else None)
        else:
            self._add(name, StringElement(text, self._attributes) if self._attributes else text)

    def _check_root(self, tag: str, value: Any, names: Collection[str] | None) -> None:
        """Refuse a reply that has nothing of what is expected but something else: it must not pass for an empty one."""
        found = value if isinstance(value, list) else any(value.get(name) for name in names or ())
        if self._shapes is _NO_SHAPES or (names and self._text_in_root and not found):
            raise self._failure(f"This <{tag[:40]}> is no reply of an E-utility that is known here")

    def _failure(self, message: str) -> ValueError:
        return (CorruptedXMLError if self.declared else NotXMLError)(message)

    def _leave_out(self, name: str) -> None:
        """Go on without an element that is not expected here, unless it may be a result."""
        if isinstance(self._open[-1].value, list) and not self._in_document:
            raise self._failure(f"The reply has an unknown <{name[:40]}> in a list of results")
        if name not in self._left_out:  # once a reply, not once a record
            self._left_out.add(name)
            logger.warning("NCBI sent an unknown element <%s>; it was left out", name[:40])

    def _start_item(self, attributes: dict[str, str]) -> None:
        """One value of an ESummary document."""
        name, kind = attributes["Name"], attributes["Type"]
        if kind == "Structure" or name in _NAMED_ITEMS:
            repeated = () if kind == "Structure" else _REPEATED_IDENTIFIERS
            record: dict[str, Any] = {key: [] for key in repeated}
            self._add(name, record)
            self._open.append(_Open(record, repeated))
        elif kind == "List":
            items: list[Any] = []
            self._add(name, items)
            self._open.append(_Open(items, None))
        else:
            self._name, self._attributes, self._integer = name, {}, kind == "Integer"

    def _add(self, name: str, value: Any) -> None:
        if not self._open:
            self.document = value
            return
        parent, names = self._open[-1]
        if isinstance(parent, list):
            if names is None or name in names:
                parent.append(value)
            else:
                self._leave_out(name)
        elif names and name in names:
            parent[name].append(value)
        else:
            parent[name] = value

    def _markup(self, tag: str, attributes: dict[str, str]) -> str:
        """The start tag of an element inside a text. A formula has its namespace on the outermost element alone."""
        prefix, _, name = tag.rpartition(":")
        if self._math_depth:
            self._math_depth += 1
            attributes = {key: value for key, value in attributes.items() if not key.startswith("xmlns")}
        elif prefix == "mml":
            self._math_depth = 1
            attributes = {"xmlns": _MATHML_NAMESPACE}
        listed = "".join([f' {key}="{value}"' for key, value in attributes.items()])
        return f"<{name}{listed}>"


def read(handle: Any) -> Any:
    """The document that *handle*, a binary stream, holds.

    Raises:
        RuntimeError: NCBI answered with an ``ERROR`` element; its text is the message.
        NotXMLError: The reply is no XML.
        CorruptedXMLError: The reply is cut off, broken or unsafe, or no reply of an E-utility.
    """
    reader = _Reader()
    parser = expat.ParserCreate()
    parser.buffer_text = True
    parser.XmlDeclHandler = reader.declaration
    parser.StartDoctypeDeclHandler = reader.document_type
    parser.EntityDeclHandler = reader.entity_declaration
    parser.SkippedEntityHandler = reader.skipped_entity
    parser.StartElementHandler = reader.start
    parser.EndElementHandler = reader.end
    parser.CharacterDataHandler = reader.characters
    try:
        while chunk := handle.read(_CHUNK_BYTES):
            if isinstance(chunk, str):
                raise NotXMLError("NCBI sent plain text where XML was asked for")
            parser.Parse(chunk, False)
        parser.Parse(b"", True)
    except expat.ExpatError as exc:
        raise (CorruptedXMLError if reader.declared else NotXMLError)(f"The reply is not whole XML: {exc}") from None
    if not reader.declared:
        raise NotXMLError("The reply has no XML declaration")
    if not reader.typed:  # every reply of NCBI has one
        raise CorruptedXMLError("The reply has no DOCTYPE")
    return reader.document


__all__ = [
    "SHAPES",
    "CorruptedXMLError",
    "DictionaryElement",
    "ListElement",
    "NotXMLError",
    "Shapes",
    "StringElement",
    "read",
]
