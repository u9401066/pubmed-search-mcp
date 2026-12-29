"""The E-utilities client: what a reply is read as, which replies are refused, and what a request holds.

``fixtures/entrez`` has replies of NCBI (2026-12-29; only spaces at line ends are gone), and ``expected.json`` what Biopython 1.88, which
this client replaced, read from them. An element with attributes is written ``{"attributes": …, "value": …}`` there.
"""

from __future__ import annotations

import copy
import io
import json
import logging
import pickle
from email.message import Message
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest

from pubmed_search.infrastructure.ncbi import LiteratureSearcher, entrez
from pubmed_search.infrastructure.ncbi.base import Entrez, NCBIInfrastructureError, _attempt_entrez, run_entrez_callable
from pubmed_search.infrastructure.ncbi.entrez_xml import StringElement
from pubmed_search.infrastructure.ncbi.medline_text import parse_medline

REPLIES = Path(__file__).parent / "fixtures" / "entrez"
EXPECTED: dict[str, Any] = json.loads((REPLIES / "expected.json").read_text(encoding="utf-8"))

DECLARATION = '<?xml version="1.0" encoding="UTF-8"?>'
ARTICLES = f'{DECLARATION}<!DOCTYPE PubmedArticleSet PUBLIC "-//NLM//DTD" "https://dtd.nlm.nih.gov/pubmed.dtd">'
SEARCH = f'{DECLARATION}<!DOCTYPE eSearchResult PUBLIC "-//NLM//DTD" "https://eutils.ncbi.nlm.nih.gov/esearch.dtd">'


def _plain(node: Any) -> Any:
    if isinstance(node, dict):
        value: Any = {key: _plain(child) for key, child in node.items()}
    elif isinstance(node, list):
        value = [_plain(child) for child in node]
    else:
        value = node
    attributes = getattr(node, "attributes", None)
    return {"attributes": attributes, "value": value} if attributes else value


def _read(text: str) -> Any:
    return Entrez.read(io.BytesIO(text.encode()))


def _citation(inner: str) -> Any:
    record = f"<PubmedArticle><MedlineCitation>{inner}</MedlineCitation></PubmedArticle>"
    return _read(f"{ARTICLES}<PubmedArticleSet>{record}</PubmedArticleSet>")["PubmedArticle"][0]["MedlineCitation"]


def _title(inner: str) -> str:
    title: str = _citation(f"<Article><ArticleTitle>{inner}</ArticleTitle></Article>")["Article"]["ArticleTitle"]
    return title


@pytest.mark.parametrize("name", EXPECTED)
def test_real_replies_read_as_before(name: str) -> None:
    """Compared as JSON text, because ``1 == True`` and a number must not become a string."""
    read = _plain(Entrez.read(io.BytesIO((REPLIES / name).read_bytes())))

    assert json.dumps(read, sort_keys=True) == json.dumps(EXPECTED[name], sort_keys=True)


def test_error_reply_raises_the_words_of_ncbi() -> None:
    with pytest.raises(RuntimeError, match=r"^Invalid db name specified: nosuch$"):
        Entrez.read(io.BytesIO((REPLIES / "esearch_error.xml").read_bytes()))
    # EFetch answers in a document of its own, and an empty ERROR is none.
    with pytest.raises(RuntimeError, match=r"^ID list is empty!$"):
        _read(f"{DECLARATION}<eFetchResult><ERROR>ID list is empty!</ERROR></eFetchResult>")
    assert _read(f"{SEARCH}<eSearchResult><Count>0</Count><ERROR/></eSearchResult>") == {"Count": "0"}


def test_lists_with_one_child_or_none_stay_lists() -> None:
    citation = _citation(
        "<MeshHeadingList><MeshHeading><DescriptorName UI='D1'>A</DescriptorName></MeshHeading></MeshHeadingList>"
    )
    assert citation["MeshHeadingList"] == [{"DescriptorName": "A", "QualifierName": []}]
    assert citation["KeywordList"] == citation["OtherAbstract"] == []
    assert _read(f"{SEARCH}<eSearchResult><IdList/><ErrorList/></eSearchResult>") == {
        "IdList": [],
        "ErrorList": {"PhraseNotFound": [], "FieldNotFound": []},
    }


def test_attributes_that_only_the_dtd_gives_are_there() -> None:
    names = "<DescriptorName UI='D1'>A</DescriptorName><QualifierName UI='Q1' MajorTopicYN='Y'>b</QualifierName>"
    heading = _citation(f"<MeshHeadingList><MeshHeading>{names}</MeshHeading></MeshHeadingList>")["MeshHeadingList"][0]
    assert heading["DescriptorName"].attributes == {"UI": "D1", "MajorTopicYN": "N"}
    assert heading["QualifierName"][0].attributes == {"UI": "Q1", "MajorTopicYN": "Y"}


@pytest.mark.parametrize(
    ("inner", "title"),
    [
        ("H<sub>2</sub>O &lt; <i>a<sup>b</sup></i>", "H<sub>2</sub>O < <i>a<sup>b</sup></i>"),
        ("", ""),
        ("a<![CDATA[<b>]]><!-- no --><?no no?>c", "a<b>c"),
        # The namespace is NCBI's own declaration or, without one, that of its DTD.
        (
            '<mml:math display="inline"><mml:mi mathvariant="normal">x</mml:mi></mml:math> and <mml:math/>',
            '<math xmlns="http://www.w3.org/1998/Math/MathML"><mi mathvariant="normal">x</mi></math> and '
            '<math xmlns="http://www.w3.org/1998/Math/MathML"></math>',
        ),
        # The DTD of the reply declares names for characters.
        ("&alpha;-synuclein&nbsp;&#945;", "α-synuclein\xa0α"),
    ],
)
def test_text_keeps_the_markup_inside_it(inner: str, title: str) -> None:
    assert _title(inner) == title


def test_unknown_elements_in_an_article_are_left_out_with_a_warning(caplog: pytest.LogCaptureFixture) -> None:
    impact = "<Impact kind='x'><Score>secret</Score></Impact>"
    citation = _citation(
        f"<PMID>1</PMID>{impact}{impact}<ChemicalList><New>secret</New><New>secret</New></ChemicalList>"
    )

    assert citation["PMID"] == "1" and "Impact" not in citation
    assert citation["ChemicalList"] == []
    # Once a reply for each, and the log has the name alone.
    assert [record.args for record in caplog.records] == [("Impact",), ("New",)]
    assert "secret" not in caplog.text


def test_unknown_detail_outside_the_articles_is_left_out_with_a_warning(caplog: pytest.LogCaptureFixture) -> None:
    reply = _read(f"{SEARCH}<eSearchResult><Count>1</Count><Took>5</Took><IdList><Id>7</Id></IdList></eSearchResult>")

    assert reply == {"Count": "1", "IdList": ["7"]}
    assert "<Took>" in caplog.text


LINKS = f'{DECLARATION}<!DOCTYPE eLinkResult PUBLIC "-//NLM//DTD" "https://eutils.ncbi.nlm.nih.gov/elink.dtd">'


@pytest.mark.parametrize(
    "document",
    [
        # Links, articles and identifiers that a new name would hide.
        f"{LINKS}<eLinkResult><LinkSet><DbFrom>pubmed</DbFrom><LinkSetDatabase><Link><Id>2</Id></Link></LinkSetDatabase>"
        "</LinkSet></eLinkResult>",
        f"{ARTICLES}<PubmedArticleSet><PubmedArticle><MedlineCitation/></PubmedArticle>"
        "<PubmedPreprint><PMID>2</PMID></PubmedPreprint></PubmedArticleSet>",
        f"{SEARCH}<eSearchResult><Count>1</Count><IdList><Uid>7</Uid></IdList></eSearchResult>",
        f"{SEARCH}<eSearchResult><Count>1</Count><Uids><Id>7</Id></Uids></eSearchResult>",
    ],
)
def test_unknown_elements_that_may_be_results_are_refused(document: str) -> None:
    with pytest.raises(entrez.CorruptedXMLError, match="has an unknown <"):
        _read(document)


async def test_links_under_a_new_name_are_a_failure_and_not_no_links(monkeypatch: pytest.MonkeyPatch) -> None:
    reply = (
        f"{LINKS}<eLinkResult><LinkSet><DbFrom>pubmed</DbFrom><IdList><Id>1</Id></IdList><LinkSetDatabase>"
        "<LinkName>pubmed_pubmed_citedin</LinkName><Link><Id>2</Id></Link></LinkSetDatabase></LinkSet></eLinkResult>"
    )
    monkeypatch.setattr(entrez, "urlopen", lambda _request, **_: _Response(content=reply.encode()))

    with pytest.raises(NCBIInfrastructureError, match="citing_articles"):
        await LiteratureSearcher("x@example.invalid").get_pubmed_links(["1"], "citing")


@pytest.mark.parametrize(
    "document",
    [
        "<eSummaryResult><DocumentSummarySet><Id>1</Id></DocumentSummarySet></eSummaryResult>",
        "<PubmedArticleSet><Preprint>1</Preprint></PubmedArticleSet>",
        "<PubmedArticleSet><PMID>1</PMID></PubmedArticleSet>",
        "<html><body>Down for maintenance</body></html>",
    ],
)
def test_reply_in_another_format_is_not_an_empty_one(document: str) -> None:
    with pytest.raises(entrez.CorruptedXMLError, match=r"no reply of an E-utility|unknown <DocumentSummarySet>"):
        _read(DECLARATION + document)


@pytest.mark.parametrize(
    "payload",
    [
        b"",
        b'{"error":"API rate limit exceeded"}',
        b"<!DOCTYPE html><html><body>Down for maintenance</body></html>",
        b"<html><br><p>Down</html>",
        b"\n" + SEARCH.encode() + b"<eSearchResult/>",
    ],
)
def test_reply_that_is_no_xml_is_refused(payload: bytes) -> None:
    with pytest.raises(entrez.NotXMLError):
        Entrez.read(io.BytesIO(payload))


def test_reply_without_a_doctype_is_refused() -> None:
    with pytest.raises(entrez.CorruptedXMLError, match="no DOCTYPE"):
        _read(f"{DECLARATION}<eSearchResult><Count>1</Count></eSearchResult>")


def test_plain_text_is_no_xml_reply() -> None:
    with pytest.raises(entrez.NotXMLError, match="plain text"):
        Entrez.read(io.StringIO(SEARCH))


def test_reply_that_is_cut_off_or_wrongly_encoded_is_refused() -> None:
    whole = (REPLIES / "efetch_pubmed.xml").read_bytes()
    for payload in (whole[:9_000], whole + b"junk", f"{SEARCH}<eSearchResult>".encode() + b"\xe9</eSearchResult>"):
        with pytest.raises(entrez.CorruptedXMLError):
            Entrez.read(io.BytesIO(payload))


@pytest.mark.parametrize("encoding", ["ISO-8859-1", "UTF-16"])
def test_other_encodings_are_read_as_declared(encoding: str) -> None:
    text = f"{SEARCH}<eSearchResult><QueryTranslation>café</QueryTranslation></eSearchResult>"
    payload = text.replace("UTF-8", encoding).encode(encoding)
    assert Entrez.read(io.BytesIO(payload)) == {"QueryTranslation": "café"}


@pytest.mark.parametrize(
    "declared",
    [
        '<!ENTITY a "aaaaaaaaaa"><!ENTITY b "&a;&a;&a;&a;&a;&a;&a;&a;">',
        '<!ENTITY b SYSTEM "file:///etc/hostname">',
        '<!ENTITY % p SYSTEM "https://example.invalid/x.dtd"> %p;',
    ],
)
def test_entity_declarations_are_refused(declared: str) -> None:
    document = f"{DECLARATION}<!DOCTYPE eSearchResult [{declared}]><eSearchResult><Count>&b;</Count></eSearchResult>"
    with pytest.raises(entrez.CorruptedXMLError, match="entities"):
        _read(document)


def test_the_dtd_of_a_reply_is_not_loaded(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    dtd = tmp_path / "search.dtd"
    dtd.write_text('<!ENTITY nbsp "FROM THE DTD">', encoding="utf-8")
    monkeypatch.setattr("socket.create_connection", lambda *_a, **_k: pytest.fail("a connection was opened"))
    for system in (dtd.as_uri(), "https://eutils.ncbi.nlm.nih.gov/esearch.dtd"):
        document = f'{DECLARATION}<!DOCTYPE eSearchResult SYSTEM "{system}"><eSearchResult><Count>&nbsp;</Count>'
        assert _read(f"{document}</eSearchResult>") == {"Count": "\xa0"}


def test_elements_with_attributes_can_be_copied() -> None:
    text = StringElement("Main finding.", {"Label": "RESULTS"})
    for made in (copy.deepcopy(text), pickle.loads(pickle.dumps(text))):  # noqa: S301 - made here
        assert made == "Main finding." and made.attributes == {"Label": "RESULTS"}


def test_medline_text_and_xml_give_the_same_headings() -> None:
    article, book = parse_medline((REPLIES / "efetch_medline.txt").read_text(encoding="utf-8"))
    records = Entrez.read(io.BytesIO((REPLIES / "efetch_pubmed.xml").read_bytes()))["PubmedArticle"]
    citation = next(row["MedlineCitation"] for row in records if row["MedlineCitation"]["PMID"] == "20290178")
    assert (article["PMID"], book["PMID"]) == (["20290178"], ["35952011"])
    assert article["MH"] == LiteratureSearcher._extract_full_headings(citation) and len(article["MH"]) > 1
    # A long value goes on in the next line.
    assert article["TI"] == [citation["Article"]["ArticleTitle"]]


class _Response(io.BytesIO):
    def __init__(self, content_type: str = "text/xml; charset=UTF-8", content: bytes = b"1\n") -> None:
        super().__init__(content)
        self.headers = Message()
        self.headers["Content-Type"] = content_type


@pytest.fixture
def sent(monkeypatch: pytest.MonkeyPatch) -> list[Any]:
    """The requests that would go to NCBI, without the pause between two."""
    requests: list[Any] = []

    def urlopen(request: Any, *, timeout: float) -> _Response:
        assert 0 < timeout < 45  # the time a caller waits for one attempt
        requests.append(request)
        return _Response("text/plain; charset=UTF-8" if b"uilist" in _query(request) else "text/xml; charset=UTF-8")

    monkeypatch.setattr(entrez, "urlopen", urlopen)
    monkeypatch.setattr(entrez, "_wait_for_turn", lambda _spacing: None)
    return requests


def _query(request: Any) -> bytes:
    return request.data or urlsplit(request.full_url).query.encode()


def _sent_parameters(request: Any) -> dict[str, list[str]]:
    return parse_qs(_query(request).decode(), keep_blank_values=True)


def test_short_requests_go_by_get_and_long_ones_by_post(sent: list[Any]) -> None:
    Entrez.esearch(db="pubmed", term="a & b", retmax=5, sort=None, tool="t", email="e@example.invalid")
    Entrez.efetch(db="pubmed", webenv="W", query_key="1", retstart=0, retmax=5)
    ids = [str(20_000_000 + n) for n in range(200)]
    Entrez.efetch(db="pubmed", id=ids, retmode="xml")

    search, history, records = sent
    assert search.get_method() == history.get_method() == "GET" and records.get_method() == "POST"
    assert search.full_url.startswith("https://eutils.ncbi.nlm.nih.gov/entrez/eutils/esearch.fcgi?")
    # What is None is not sent, and urllib names itself.
    assert _sent_parameters(search) == {
        "db": ["pubmed"],
        "term": ["a & b"],
        "retmax": ["5"],
        "tool": ["t"],
        "email": ["e@example.invalid"],
    }
    assert not search.headers and not records.headers
    assert _sent_parameters(history)["webenv"] == ["W"] and _sent_parameters(history)["retstart"] == ["0"]
    assert records.full_url == "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/efetch.fcgi"
    assert _sent_parameters(records)["id"] == [",".join(ids)]


def test_elink_names_each_identifier_and_ecitmatch_keeps_its_pipes(sent: list[Any]) -> None:
    Entrez.elink(dbfrom="pubmed", id=["1", "2"], linkname="pubmed_pubmed")
    Entrez.ecitmatch(db="pubmed", bdata="science|1987|235|182|palmenberg ac|k|\rx|1|2|3|y|l|")

    links, citations = sent
    assert _sent_parameters(links)["id"] == ["1", "2"]
    assert "bdata=science|1987|235|182|palmenberg+ac|k|%0Dx|1|2|3|y|l|" in citations.full_url
    assert _sent_parameters(citations)["retmode"] == ["xml"]


def test_plain_text_replies_are_text_and_the_others_bytes(sent: list[Any]) -> None:
    assert Entrez.efetch(db="pubmed", id="1", rettype="uilist", retmode="text").read() == "1\n"
    assert Entrez.esummary(db="mesh", id="1").read() == b"1\n"


def test_a_request_holds_the_credentials_of_its_own_call(sent: list[Any], caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    run_entrez_callable(Entrez, Entrez.einfo, db="mesh", email="one@example.invalid", api_key="KEY-ONE", tool="one")
    run_entrez_callable(Entrez, Entrez.einfo, db="mesh", email="two@example.invalid", api_key=None, tool="two")
    _attempt_entrez(Entrez.einfo, db="mesh", email="three@example.invalid", api_key="KEY-THREE", tool="three")

    credentials = [
        {name: values for name, values in _sent_parameters(request).items() if name != "db"} for request in sent
    ]
    assert credentials == [
        {"tool": ["one"], "email": ["one@example.invalid"], "api_key": ["KEY-ONE"]},
        {"tool": ["two"], "email": ["two@example.invalid"]},
        {"tool": ["three"], "email": ["three@example.invalid"], "api_key": ["KEY-THREE"]},
    ]
    assert (entrez.email, entrez.api_key, entrez.tool) == (None, None, None)
    assert "KEY-" not in caplog.text


def test_requests_keep_the_distance_that_ncbi_asks_for(monkeypatch: pytest.MonkeyPatch) -> None:
    now, slept = [100.0], []

    class Clock:
        @staticmethod
        def monotonic() -> float:
            return now[0]

        @staticmethod
        def sleep(seconds: float) -> None:
            slept.append(round(seconds, 2))
            now[0] += seconds

    monkeypatch.setattr(entrez, "time", Clock)
    monkeypatch.setattr(entrez, "_next_start", 0.0)
    monkeypatch.setattr(entrez, "urlopen", lambda _request, **_: _Response())
    Entrez.einfo()
    Entrez.einfo()
    Entrez.einfo(api_key="KEY")
    now[0] += 5
    Entrez.einfo()
    assert slept == [0, 0.37, 0.1, 0]
