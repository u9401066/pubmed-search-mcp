"""
Tests for Entrez modules - citation, icite, batch, pdf.
"""

from __future__ import annotations

import contextlib
import io
import json
from email.message import Message
from unittest.mock import AsyncMock, MagicMock, patch
from urllib.error import HTTPError

import pytest
from Bio import Entrez

from pubmed_search.application.citation_network.listing import read_links
from pubmed_search.application.records import read_articles
from pubmed_search.infrastructure.ncbi import LiteratureSearcher
from pubmed_search.infrastructure.ncbi.base import EntrezBase, NCBIInfrastructureError
from pubmed_search.shared.async_utils import TransportExecutionKernel
from pubmed_search.shared.exceptions import ServiceUnavailableError

_EFETCH = "pubmed_search.infrastructure.ncbi.citation.Entrez.efetch"


@contextlib.contextmanager
def _efetch(
    records: str,
    linked: dict[str, tuple[str, ...]] | None = None,
    known: tuple[str, ...] = (),
    dois: dict[str, tuple[str, ...]] | None = None,
):
    """PubMed records, what ELink lists beside them, papers of which only the PMID matters, and DOI, title and
    authors of others."""
    dois = dict.fromkeys(known, ("", "")) | (dois or {})
    body = f'<?xml version="1.0" ?><PubmedArticleSet>{records}</PubmedArticleSet>'.encode()

    def elink(*, id, linkname, **_):  # noqa: A002
        sets = "".join(
            f"<LinkSet><DbFrom>pubmed</DbFrom><IdList><Id>{pmid}</Id></IdList><LinkSetDb><DbTo>pubmed</DbTo>"
            f"<LinkName>{linkname}</LinkName>"
            + "".join(f"<Link><Id>{item}</Id></Link>" for item in (linked or {}).get(pmid, ()))
            + "</LinkSetDb></LinkSet>"
            for pmid in id
        )
        return io.BytesIO(
            b'<?xml version="1.0"?><!DOCTYPE eLinkResult PUBLIC "-//NLM//DTD elink 20101123//EN" '
            b'"https://eutils.ncbi.nlm.nih.gov/eutils/dtd/20101123/elink.dtd">'
            + f"<eLinkResult>{sets}</eLinkResult>".encode()
        )

    def esearch(*, term, **_):
        asked = term.casefold().split(" or ")
        hits = [pmid for pmid, (doi, *_rest) in dois.items() if f'"{doi.casefold()}"[aid]' in asked]
        found = "".join(f"<Id>{pmid}</Id>" for pmid in hits)
        return io.BytesIO(
            b'<?xml version="1.0"?><!DOCTYPE eSearchResult PUBLIC "-//NLM//DTD esearch 20060628//EN" '
            b'"https://eutils.ncbi.nlm.nih.gov/eutils/dtd/20060628/esearch.dtd">'
            + f"<eSearchResult><Count>0</Count><IdList>{found}</IdList></eSearchResult>".encode()
        )

    def esummary(*, id, **_):  # noqa: A002
        rows: dict[str, dict] = {pmid: {"uid": pmid, "error": "cannot get document summary"} for pmid in id.split(",")}
        for pmid in rows.keys() & dois.keys():
            doi, title, *authors = dois[pmid]
            rows[pmid] = {
                "uid": pmid,
                "title": title,
                "authors": [{"name": name, "authtype": "Author", "clusterid": ""} for name in authors],
                "articleids": [{"idtype": "doi", "idtypen": 3, "value": doi}] if doi else [],
            }
        return io.BytesIO(json.dumps({"result": {"uids": list(rows), **rows}}).encode())

    entrez = "pubmed_search.infrastructure.ncbi.citation.Entrez"
    with (
        patch(_EFETCH, side_effect=lambda **_: io.BytesIO(body)),
        patch(f"{entrez}.elink", side_effect=elink),
        patch(f"{entrez}.esearch", side_effect=esearch),
        patch(f"{entrez}.esummary", side_effect=esummary),
    ):
        yield


@contextlib.contextmanager
def _elink_errors(times: int):
    """The first replies of ELink are ERROR documents; without a wait between the attempts."""
    asked: list[object] = []
    elink = Entrez.elink

    def reply(**options):
        asked.append(options["id"])
        if len(asked) > times:
            return elink(**options)
        return io.BytesIO(
            b'<?xml version="1.0"?><!DOCTYPE eLinkResult PUBLIC "-//NLM//DTD elink 20101123//EN" '
            b'"https://eutils.ncbi.nlm.nih.gov/eutils/dtd/20101123/elink.dtd">'
            b"<eLinkResult><ERROR>cannot get the links</ERROR></eLinkResult>"
        )

    with (
        patch("pubmed_search.infrastructure.ncbi.citation.Entrez.elink", side_effect=reply),
        patch.object(TransportExecutionKernel, "_compute_retry_delay", return_value=0.0),
    ):
        yield asked


def _record(pmid: str, *cited: str) -> str:
    references = "".join(
        f'<Reference><Citation>Paper</Citation><ArticleIdList><ArticleId IdType="pubmed">{item}</ArticleId>'
        "</ArticleIdList></Reference>"
        for item in cited
    )
    return (
        f'<PubmedArticle><MedlineCitation><PMID Version="1">{pmid}</PMID></MedlineCitation>'
        f"<PubmedData><ReferenceList>{references}</ReferenceList></PubmedData></PubmedArticle>"
    )


class TestCitationMixin:
    """Tests for CitationMixin methods."""

    @pytest.fixture
    def mock_entrez_read(self):
        """Mock Entrez.read response."""
        return [
            {
                "IdList": ["999"],
                "LinkSetDb": [
                    {
                        "LinkName": "pubmed_pubmed",
                        "Link": [{"Id": "12345"}, {"Id": "67890"}],
                    }
                ],
            }
        ]

    async def test_get_related_articles_success(self, mock_entrez_read):
        """Test getting related articles successfully."""
        from pubmed_search.infrastructure.ncbi.citation import CitationMixin

        class TestSearcher(CitationMixin, EntrezBase):
            async def fetch_details(self, pmids):
                return [{"pmid": pmid, "title": f"Article {pmid}"} for pmid in pmids]

        searcher = TestSearcher()

        with (
            patch("pubmed_search.infrastructure.ncbi.citation.Entrez.elink") as mock_elink,
            patch("pubmed_search.infrastructure.ncbi.citation.Entrez.read") as mock_read,
        ):
            mock_read.return_value = mock_entrez_read
            mock_elink.return_value = MagicMock()

            results = await searcher.get_related_articles("999", limit=5)

            assert len(results) == 2
            assert results[0]["pmid"] == "12345"

    async def test_get_related_articles_empty(self):
        """Test getting related articles when none exist."""
        from pubmed_search.infrastructure.ncbi.citation import CitationMixin

        class TestSearcher(CitationMixin, EntrezBase):
            async def fetch_details(self, pmids):
                return []

        searcher = TestSearcher()

        with (
            patch("pubmed_search.infrastructure.ncbi.citation.Entrez.elink") as mock_elink,
            patch("pubmed_search.infrastructure.ncbi.citation.Entrez.read") as mock_read,
        ):
            mock_read.return_value = [{"IdList": ["999"]}]  # No LinkSetDb
            mock_elink.return_value = MagicMock()

            results = await searcher.get_related_articles("999", limit=5)
            assert results == []

    async def test_get_related_articles_error(self):
        """Test getting related articles with error."""
        from pubmed_search.infrastructure.ncbi.citation import CitationMixin

        class TestSearcher(CitationMixin, EntrezBase):
            async def fetch_details(self, pmids):
                return []

        searcher = TestSearcher()

        with patch("pubmed_search.infrastructure.ncbi.citation.Entrez.elink") as mock_elink:
            upstream = Exception("API Error with token=private")
            mock_elink.side_effect = upstream

            with pytest.raises(NCBIInfrastructureError) as exc_info:
                await searcher.get_related_articles("999")

        assert str(exc_info.value) == "NCBI related_articles failed"
        assert exc_info.value.upstream_type == "Exception"
        assert exc_info.value.__cause__ is upstream
        assert "private" not in str(exc_info.value)

    async def test_get_citing_articles_success(self):
        """Test getting citing articles successfully."""
        from pubmed_search.infrastructure.ncbi.citation import CitationMixin

        class TestSearcher(CitationMixin, EntrezBase):
            async def fetch_details(self, pmids):
                return [{"pmid": pmid, "title": f"Article {pmid}"} for pmid in pmids]

        searcher = TestSearcher()

        with (
            patch("pubmed_search.infrastructure.ncbi.citation.Entrez.elink") as mock_elink,
            patch("pubmed_search.infrastructure.ncbi.citation.Entrez.read") as mock_read,
        ):
            mock_read.return_value = [
                {
                    "IdList": ["999"],
                    "LinkSetDb": [
                        {
                            "LinkName": "pubmed_pubmed_citedin",
                            "Link": [{"Id": "111"}, {"Id": "222"}],
                        }
                    ],
                }
            ]
            mock_elink.return_value = MagicMock()

            results = await searcher.get_citing_articles("999", limit=10)

            assert len(results) == 2

    async def test_get_article_references_success(self):
        """Test getting article references successfully."""
        from pubmed_search.infrastructure.ncbi.citation import CitationMixin

        class TestSearcher(CitationMixin, EntrezBase):
            async def fetch_details(self, pmids):
                return [{"pmid": pmid, "title": f"Ref {pmid}"} for pmid in pmids]

        searcher = TestSearcher()

        with _efetch(_record("999", "111", "222")):
            results = await searcher.get_article_references("999", limit=20)

            assert len(results) == 2


class TestLinkedPmids:
    """PubMed records have the lists publishers deposit, iCite misses some of them: the list is their union."""

    @staticmethod
    def _searcher(*, icite_rows=None, icite_error=None, with_icite=True):
        from pubmed_search.infrastructure.ncbi.citation import CitationMixin

        fetched: list[list[str]] = []
        icite_calls: list[tuple[list[str], list[str] | None]] = []

        class _Base(CitationMixin, EntrezBase):
            async def fetch_details(self, pmids):
                fetched.append(list(pmids))
                return [{"pmid": pmid, "title": f"Ref {pmid}"} for pmid in pmids]

        class _WithICite(_Base):
            async def get_citation_metrics(self, pmids, fields=None):
                icite_calls.append((list(pmids), fields))
                if icite_error is not None:
                    raise icite_error
                return icite_rows or {}

        return (_WithICite() if with_icite else _Base()), fetched, icite_calls

    async def test_references_are_the_union_of_both_sources(self):
        searcher, fetched, icite_calls = self._searcher(
            icite_rows={"999": {"pmid": 999, "references": [222, "444", 222, 999, "not-a-pmid", True, 555]}}
        )
        with _efetch(_record("999", "111", "222")):
            found = await searcher.get_linked_pmids("999", "references")
            listed = await searcher.get_article_references("999", limit=3)

        assert icite_calls[0] == (["999"], ["pmid", "references"])
        # iCite lists the paper itself too, which is no reference, but in iCite's count.
        assert found.pmids == ("111", "222", "444", "555") and found.cites_itself
        assert (found.pubmed, found.icite, found.icite_unavailable) == (2, 3, False)
        assert [row["pmid"] for row in listed] == fetched[0] == ["111", "222", "444"]

    async def test_citing_articles_are_merged_newest_first(self):
        searcher, _, _ = self._searcher(icite_rows={"999": {"pmid": 999, "cited_by": [1500, 3000]}})
        rows = [
            {
                "IdList": ["999"],
                "LinkSetDb": [{"LinkName": "pubmed_pubmed_citedin", "Link": [{"Id": "2000"}, {"Id": "1500"}]}],
            }
        ]
        with (
            _efetch(_record("2000", "999")),
            patch("pubmed_search.infrastructure.ncbi.citation.Entrez.read", return_value=rows),
        ):
            found = await searcher.get_linked_pmids("999", "citing")

        assert found.pmids == ("3000", "2000", "1500")

    async def test_a_citing_article_only_elink_has_is_looked_up_in_its_record(self):
        """PMID 39873291 cites Anand 2006, for which ELink has PMID 4724965, a paper of 1973 on another subject."""
        searcher, _, _ = self._searcher(icite_rows={"4724965": {"pmid": 4724965, "cited_by": [12345]}})
        linked = {"4724965": ("39873291", "12345"), "16777824": ("39873291",)}
        with _efetch(_record("39873291", "16777824"), linked):
            found = await searcher.get_linked_lists(["4724965", "16777824"], "citing")
            recorded = await searcher.get_recorded_citations({"39873291": ["4724965", "16777824"]})

        assert found["4724965"].sources == {"39873291": ("pubmed",), "12345": ("pubmed", "icite")}
        assert recorded == {"39873291": ("16777824",)}
        marked = found["4724965"].without_record(["39873291"])
        assert marked.elink_only == ("39873291",) and marked.pmids == found["4724965"].pmids

    async def test_a_reference_given_by_its_doi_is_in_the_record(self):
        """Cut from PMID 43173481, 43108009 and a guideline whose references have their DOI in the text only."""
        searcher, _, _ = self._searcher(icite_rows={})
        records = """<PubmedArticle><MedlineCitation><PMID Version="1">43173481</PMID></MedlineCitation><PubmedData>
            <ReferenceList><Reference><Citation>Jhaveri KL. N Engl J Med. 2025;392(12):1189-202. 10.1056/NEJMoa2410858.
            </Citation><ArticleIdList><ArticleId IdType="doi">10.1056/NEJMoa2410858</ArticleId></ArticleIdList>
            </Reference></ReferenceList></PubmedData></PubmedArticle>
            <PubmedArticle><MedlineCitation><PMID Version="1">43108009</PMID></MedlineCitation><PubmedData>
            <ReferenceList><Reference><Citation>American College of Sports Medicine. Guidelines. 12th ed.</Citation>
            </Reference><Reference><Citation>Rowe PC. Front Pediatr. 2017;5:121.</Citation><ArticleIdList>
            <ArticleId IdType="doi">10.3389/fped.2017.00121</ArticleId></ArticleIdList></Reference><Reference><Citation>
            Intensive blood-pressure control. N Engl J Med. 2015. https://doi.org/10.1056/NEJMoa1511939 .</Citation>
            </Reference><Reference><Citation>No record</Citation><ArticleIdList><ArticleId IdType="doi">10.1000/none
            </ArticleId></ArticleIdList></Reference></ReferenceList></PubmedData></PubmedArticle>"""
        dois = {
            "39660834": ("10.1056/NEJMoa2410858", "Imlunestrant with or without Abemaciclib.", "Jhaveri KL"),
            "28674681": ("10.3389/fped.2017.00121", "Myalgic Encephalomyelitis: A Primer.", "Rowe PC", "Underhill RA"),
            "26551272": ("10.1056/NEJMoa1511939", "Intensive Blood-Pressure Control.", "Wright JT Jr"),
        }
        linked = {"43108009": ("28674681", "23851406"), "43173481": ()}
        with _efetch(records, linked, known=("23851406",), dois=dois):
            recorded = await searcher.get_recorded_citations({"43173481": ["39660834", "28674681"]})
            found = await searcher.get_linked_lists(["43173481", "43108009"], "references")

        assert recorded == {"43173481": ("39660834",)}
        assert found["43173481"].sources == {"39660834": ("pubmed",)}
        assert found["43108009"].sources == {
            "28674681": ("pubmed",),
            "26551272": ("pubmed",),
            "23851406": ("elink",),
        }

    async def test_a_wrong_doi_does_not_make_another_paper_a_reference(self):
        """Cut from PMID 43062468: the DOI deposited for a review by Dietz is that of a paper on HIV infection."""
        searcher, _, _ = self._searcher(icite_rows={})
        record = """<PubmedArticle><MedlineCitation><PMID Version="1">43062468</PMID></MedlineCitation><PubmedData>
            <ReferenceList><Reference><Citation>Dietz HP. Pelvic floor ultrasound: a review. Am J Obstet Gynecol.
            2004;190:581-92. https://doi.org/10.1016/j.ajog.2003.07.018</Citation></Reference></ReferenceList>
            </PubmedData></PubmedArticle>"""
        title = "Maternal toxicity and pregnancy complications in human immunodeficiency virus-infected women."
        dois = {"14981398": ("10.1016/j.ajog.2003.07.018", title, "Tuomala RE")}
        with _efetch(record, {"43062468": ("14981398",)}, known=("14981398",), dois=dois):
            found = await searcher.get_linked_lists(["43062468"], "references")
            recorded = await searcher.get_recorded_citations({"43062468": ["14981398"]})
            alone = await self._linked_without_elink(searcher, record, dois)
        assert found["43062468"].sources == {"14981398": ("elink",)} and recorded == {"43062468": ()}
        # Listed as a doubtful one or not at all, the record is named either way.
        assert found["43062468"].misnamed == {} and alone.pmids == ()
        assert alone.misnamed == {"14981398": "10.1016/j.ajog.2003.07.018"}

    @staticmethod
    async def _linked_without_elink(searcher, record, dois):
        with _efetch(record, dois=dois):
            return (await searcher.get_linked_lists(["43062468"], "references"))["43062468"]

    async def test_a_paper_of_a_study_group_given_by_doi_is_a_reference(self):
        """Cut from PMID 43210724: old records have the group behind the title, and Intersalt no author at all.

        PMID 43231426 cuts the title of its reference and names a person whom the record does not list.
        """
        searcher, _, _ = self._searcher(icite_rows={"43210724": {"pmid": 43210724, "references": [21748590]}})
        records = """<PubmedArticle><MedlineCitation><PMID Version="1">43210724</PMID></MedlineCitation><PubmedData>
            <ReferenceList><Reference><Citation>DASH-Sodium Collaborative Research Group. (1999). The DASH diet, sodium
            intake and blood pressure trial (DASH-Sodium): Rationale and design. Journal of the American Dietetic
            Association, 99(8 Suppl. l), S96. https://doi.org/10.1016/S0002-8223(99)00423-X</Citation></Reference>
            <Reference><Citation>Intersalt Cooperative Research Group. (1988). Intersalt: An international study of
            electrolyte excretion and blood pressure. British Medical Journal, 297(6644), 319.
            https://doi.org/10.1136/bmj.297.6644.319</Citation></Reference><Reference><Citation>Eich HT. Assessment of
            residual bulky tumor. Strahlenther Onkol 2011;1:48. https://doi.org/10.1007/s00066-011-1001-z</Citation>
            </Reference></ReferenceList></PubmedData></PubmedArticle>
            <PubmedArticle><MedlineCitation><PMID Version="1">43231426</PMID></MedlineCitation><PubmedData>
            <ReferenceList><Reference><Citation>Zhou B, Danaei G. Worldwide trends in hypertension prevalence and
            progress in treatment. Lancet. 2021;398:957. https://doi.org/10.1016/s0140-6736(21)01330-1</Citation>
            </Reference></ReferenceList></PubmedData></PubmedArticle>"""
        dash = (
            "The DASH Diet, Sodium Intake and Blood Pressure Trial (DASH-sodium): rationale and design. "
            "DASH-Sodium Collaborative Research Group."
        )
        intersalt = (
            "Intersalt: an international study of electrolyte excretion and blood pressure. Results for 24 hour urinary "
            "sodium and potassium excretion. Intersalt Cooperative Research Group."
        )
        trends = "Worldwide trends in hypertension prevalence and progress in treatment and control from 1990 to 2019."
        dois = {
            "10450301": ("10.1016/s0002-8223(99)00423-x", dash, "Svetkey LP"),
            "3416162": ("10.1136/bmj.297.6644.319", intersalt),
            "21748590": ("10.1007/s00066-011-1001-z", "Abstracts of DEGRO 2011, the 17th Annual Congress."),
            "34450083": ("10.1016/s0140-6736(21)01330-1", trends, "NCD Risk Factor Collaboration (NCD-RisC)"),
        }
        with _efetch(records, dois=dois):
            found = await searcher.get_linked_lists(["43210724", "43231426"], "references")
            links = await searcher.get_pubmed_links(["43210724"], "references")

        first, second = found["43210724"], found["43231426"]
        assert links == {"43210724": {"10450301": "pubmed", "3416162": "pubmed"}}
        assert first.pmids == ("10450301", "3416162", "21748590")
        # iCite lists the volume of abstracts, so nothing is missing from the list.
        assert first.misnamed == {}
        assert second.pmids == () and second.misnamed == {"34450083": "10.1016/s0140-6736(21)01330-1"}

    @pytest.mark.parametrize(
        ("citation", "same"),
        [
            ("McDonagh TA, Metra M. 2023 Focused update of the 2021 ESC guidelines. Eur J Heart Fail.", True),
            ("Metra M. Another paper. Eur J Heart Fail.", False),
        ],
    )
    def test_the_first_person_behind_a_group_is_a_first_author(self, citation, same):
        """PMID 38169072, whose first author is "Authors/Task Force Members:" and whose title goes on after a colon."""
        from pubmed_search.infrastructure.ncbi.reference_lists import Reference, parse_works

        names = [("Authors/Task Force Members:", "CollectiveName"), ("McDonagh TA", "Author"), ("Metra M", "Author")]
        row = {
            "title": "2023 Focused Update of the 2021 ESC Guidelines: Developed by the task force of the ESC.",
            "authors": [{"name": name, "authtype": kind} for name, kind in names],
            "articleids": [{"idtype": "doi", "value": "10.1002/ejhf.3024"}],
        }
        (work,) = parse_works({"result": {"uids": ["38169072"], "38169072": row}}, "test")
        assert work.is_cited_as(Reference(None, "10.1002/ejhf.3024", citation)) is same

    @pytest.mark.parametrize(
        "citation",
        [
            # The part of a series whose DOI was deposited for another part, and a kind of study both have.
            "Li X. Clinical practice guidelines for sepsis. Part 3: antibiotics. 2020.",
            "Li X. Sodium in the diet. A systematic review. 2020.",
        ],
    )
    def test_one_sentence_of_a_title_does_not_name_the_paper(self, citation):
        from pubmed_search.infrastructure.ncbi.reference_lists import Reference, Work

        for title in (
            "Clinical practice guidelines for sepsis. Part 2: fluids.",
            "Potassium in the diet. A systematic review.",
        ):
            assert not Work("1", "10.1000/x", title, ("Marder",)).is_cited_as(Reference(None, "10.1000/x", citation))

    async def test_a_reference_without_an_identifier_is_in_the_record_by_author_and_title(self):
        """Cut from PMID 42566493 and 41627690: ELink links both, and the second names another version by PMID."""
        searcher, _, _ = self._searcher(icite_rows={})
        records = """<PubmedArticle><MedlineCitation><PMID Version="1">42566493</PMID></MedlineCitation><PubmedData>
            <ReferenceList><Reference><Citation>Mach F, Koskinas KC, van Lennep JER, et al. 2025 focused update of the
            2019 ESC/EAS guidelines for the management of dyslipidaemias: developed by the task force. Eur Heart J.
            2025;46:4359-78.</Citation></Reference></ReferenceList></PubmedData></PubmedArticle>
            <PubmedArticle><MedlineCitation><PMID Version="1">41627690</PMID></MedlineCitation><PubmedData>
            <ReferenceList><Reference><Citation>Praz F, Borger MA, Lanz J, et al. 2025 ESC/EACTS Guidelines for the
            management of valvular heart disease. Eur Heart J. 2025;2025:ehaf194.</Citation><ArticleIdList>
            <ArticleId IdType="pubmed">41217787</ArticleId></ArticleIdList></Reference><Reference>
            <Citation>Mach F. Another update.</Citation></Reference></ReferenceList></PubmedData></PubmedArticle>"""
        update = "2025 Focused Update of the 2019 ESC/EAS Guidelines for the management of dyslipidaemias."
        valves = "2025 ESC/EACTS Guidelines for the management of valvular heart disease."
        dois = {
            "40878289": ("10.1093/eurheartj/ehaf190", update, "Mach F", "Koskinas KC"),
            "40878295": ("10.1093/eurheartj/ehaf194", valves, "Praz F", "Borger MA"),
        }
        linked = {"42566493": ("40878289",), "41627690": ("40878295", "40878289")}
        with _efetch(records, linked, dois=dois):
            recorded = await searcher.get_recorded_citations(linked)
            found = await searcher.get_linked_lists(list(linked), "references")

        assert recorded == {"42566493": ("40878289",), "41627690": ()}
        assert found["42566493"].sources == {"40878289": ("pubmed",)}
        assert found["41627690"].sources["41217787"] == ("pubmed",)
        assert found["41627690"].elink_only == ("40878295", "40878289")

    async def test_a_book_cited_by_its_doi_is_a_reference(self):
        """Cut from PMID 43224163: the summary of a book has its title as ``booktitle``, and all boards as author."""
        from pubmed_search.infrastructure.ncbi.reference_lists import Reference, parse_works

        book = {
            "title": "",
            "booktitle": "Social Isolation and Loneliness in Older Adults: Opportunities for the Health Care System",
            "authors": [
                {
                    "name": "National Academies of Sciences, Engineering, and Medicine; Health and Medicine Division; "
                    "Board on Health Sciences Policy",
                    "authtype": "CollectiveName",
                }
            ],
            "articleids": [{"idtype": "doi", "value": "10.17226/25663"}],
        }
        (work,) = parse_works({"result": {"uids": ["32510896"], "32510896": book}}, "test")
        for citation in (
            "Social Isolation and Loneliness in Older Adults: Opportunities for the Health Care System. 2020.",
            "National Academies of Sciences, Engineering, and Medicine. 2020. Social Isolation in Older Adults.",
        ):
            assert work.is_cited_as(Reference(None, "10.17226/25663", citation))
        assert not work.is_cited_as(Reference(None, "10.17226/25663", "Division of Medicine. Loneliness."))

    @pytest.mark.parametrize(
        ("citation", "author", "title", "same"),
        [
            ("Wlaźlak E, Surkont G. Solid masses.", "Wlazlak E", "Can we diagnose paraurethral masses?", True),
            ("SPRINT Research Group. A trial.", "SPRINT Research Group", "Intensive control.", True),
            ("Effects of the drug on sleep. Lancet 2020.", "Li X", "Effects of <i>the drug</i> on sleep.", True),
            ("Khan KA. Schizophrenia in Lima. 2019.", "Marder SR", "Schizophrenia.", False),
            ("Lima B. A trial. 2019.", "Li X", "Another trial of it.", False),
        ],
    )
    def test_a_citation_names_the_paper_of_its_doi_by_author_or_title(self, citation, author, title, same):
        from pubmed_search.infrastructure.ncbi.reference_lists import Reference, parse_works

        kind = "CollectiveName" if "Group" in author else "Author"
        row = {
            "title": title,
            "authors": [{"name": author, "authtype": kind}],
            "articleids": [{"idtype": "doi", "value": "10.1000/ABC"}],
        }
        (work,) = parse_works({"result": {"uids": ["1"], "1": row}}, "test")
        assert work.is_cited_as(Reference(None, "10.1000/abc", citation)) is same
        assert not work.is_cited_as(Reference(None, "10.1000/abd", citation))

    async def test_icite_outage_is_reported_not_hidden(self):
        from pubmed_search.shared.exceptions import ServiceUnavailableError

        searcher, _, _ = self._searcher(icite_error=ServiceUnavailableError("request failed", service="NIH iCite"))
        with _efetch(_record("999", "111")):
            found = await searcher.get_linked_pmids("999", "references")

        assert (found.pmids, found.icite, found.icite_unavailable) == (("111",), None, True)

    @pytest.mark.parametrize("with_icite", [True, False])
    async def test_no_source_lists_references(self, with_icite):
        searcher, fetched, _ = self._searcher(
            icite_rows={"999": {"pmid": 999, "references": []}}, with_icite=with_icite
        )
        with _efetch(_record("999")):
            found = await searcher.get_linked_pmids("999", "references")
            listed = await searcher.get_article_references("999", limit=20)

        assert (found.pmids, found.icite_unavailable, listed, fetched) == ((), False, [], [])

    async def test_books_are_part_of_a_reference_list_and_have_one(self):
        """Cut from PMID 34739136 and StatPearls 32150360: neither ELink nor iCite has these links."""
        searcher, _, _ = self._searcher(icite_rows={"34739136": {"pmid": 34739136, "references": [25242971]}})
        with _efetch(
            """<PubmedArticle><MedlineCitation><PMID Version="3">34739136</PMID><CommentsCorrectionsList>
            <CommentsCorrections RefType="UpdateOf"><PMID Version="1">28321854</PMID></CommentsCorrections>
            </CommentsCorrectionsList></MedlineCitation><PubmedData><ArticleIdList>
            <ArticleId IdType="pubmed">34739136</ArticleId></ArticleIdList><ReferenceList>
            <Title>References to studies included in this review</Title><ReferenceList>
            <Title>Akbari 2012 {published data only}</Title><Reference><Citation>Akbari S.</Citation><ArticleIdList>
            <ArticleId IdType="pmc">PMC4163260</ArticleId><ArticleId IdType="pubmed">25242971</ArticleId>
            </ArticleIdList></Reference></ReferenceList></ReferenceList><ReferenceList><ReferenceList>
            <Title>NHS 2021</Title><Reference><Citation>National Health Service. Infertility.</Citation></Reference>
            </ReferenceList><ReferenceList><Title>NICE Guidelines 2013</Title><Reference><Citation>Fertility.</Citation>
            <ArticleIdList><ArticleId IdType="pubmed">25340218</ArticleId></ArticleIdList></Reference></ReferenceList>
            </ReferenceList></PubmedData></PubmedArticle>
            <PubmedBookArticle><BookDocument><PMID Version="1">32150360</PMID><ArticleIdList>
            <ArticleId IdType="bookaccession">NBK554776</ArticleId></ArticleIdList><ReferenceList><Reference>
            <Citation>Flisiak R.</Citation><ArticleIdList><ArticleId IdType="pmc">PMC11989246</ArticleId>
            <ArticleId IdType="pubmed">40217755</ArticleId></ArticleIdList></Reference><Reference>
            <Citation>Sharma A.</Citation><ArticleIdList><ArticleId IdType="pubmed">33572857</ArticleId>
            </ArticleIdList></Reference></ReferenceList></BookDocument></PubmedBookArticle>"""
        ):
            found = await searcher.get_linked_lists(["34739136", "32150360", "99999999"], "references")

        assert found["34739136"].pmids == ("25242971", "25340218")
        assert found["34739136"].sources == {"25242971": ("pubmed", "icite"), "25340218": ("pubmed",)}
        assert found["32150360"].pmids == ("40217755", "33572857")
        assert found["99999999"].pmids == ()

    async def test_references_only_elink_has_are_kept_apart(self):
        """Cut from PMID 36458811, whose record names four versions of a review by the PMID of the first.

        ELink has the other versions, and for PMID 40135712 also numbers that are no PMIDs.
        """
        searcher, _, _ = self._searcher(icite_rows={"40135712": {"pmid": 40135712, "references": [25086371]}})
        linked = {
            "36458811": ("27673392", "25086371", "22786487", "12917983"),
            "40135712": ("2013227008", "70775304", "25086371"),
        }
        with _efetch(
            _record("36458811", "12917983", "33782057") + _record("40135712", "33782057"),
            linked,
            known=("22786487", "25086371", "27673392"),
        ):
            found = await searcher.get_linked_lists(["36458811", "40135712"], "references")

        first, second = found["36458811"], found["40135712"]
        assert first.pmids == ("12917983", "33782057", "27673392", "25086371", "22786487")
        assert first.sources["12917983"] == ("pubmed",) and first.sources["22786487"] == ("elink",)
        assert first.elink_only == ("27673392", "25086371", "22786487")
        assert second.sources == {"33782057": ("pubmed",), "25086371": ("elink", "icite")}
        assert second.elink_only == ()

    async def test_an_error_reply_of_elink_is_asked_again(self):
        searcher, _, _ = self._searcher()
        with _efetch(_record("1", "10"), {"1": ("10", "11")}, known=("11",)):
            with _elink_errors(1) as asked:
                found = (await searcher.get_linked_lists(["1"], "references"))["1"]
        assert (found.pmids, found.partial, len(asked)) == (("10", "11"), False, 2)

    async def test_a_refused_request_for_reference_lists_is_asked_again(self):
        searcher, _, _ = self._searcher()
        with _efetch(_record("1", "10")):
            answer, refused = Entrez.efetch, HTTPError("https://example.invalid", 400, "Bad", Message(), None)
            with (
                patch(_EFETCH, side_effect=[refused, answer()]) as efetch,
                patch.object(TransportExecutionKernel, "_compute_retry_delay", return_value=0.0),
            ):
                found = (await searcher.get_linked_lists(["1"], "references"))["1"]
        assert (found.pmids, found.partial, efetch.call_count) == (("10",), False, 2)

    async def test_an_elink_that_is_down_is_not_asked_for_every_batch(self):
        pmids = [str(number) for number in range(1, 201)]
        searcher, _, _ = self._searcher()
        with _efetch(_record("1", "10")), _elink_errors(1_000) as asked:
            found = await searcher.get_linked_lists(pmids, "references")
        assert all(item.elink_unavailable for item in found.values()) and len(asked) < 15

    async def test_without_elink_the_other_lists_stay_and_are_marked_as_short(self):
        pmids = [str(number) for number in range(1, 46)]
        searcher, _, _ = self._searcher(icite_rows={"1": {"pmid": 1, "references": [20], "cited_by": [30]}})
        with _efetch("".join(_record(pmid, "10") for pmid in pmids)), _elink_errors(1_000):
            references = await read_links(searcher, pmids, "references")
            citing = await read_links(searcher, ["1"], "citing")
            similar = await read_links(searcher, ["1"], "related")
        assert (references.failed, len(references.rows)) == ([], 45)
        assert references.rows["1"].pmids == ("10", "20") and references.rows["45"].pmids == ("10",)
        assert all(found.elink_unavailable for found in references.rows.values())
        assert citing.rows["1"].pmids == ("30",) and citing.rows["1"].partial
        # Nobody else has similar articles, nor who cites a paper while iCite is out too.
        assert (similar.failed, similar.reason) == (["1"], "NCBI answered with an error")
        searcher, _, _ = self._searcher(icite_error=ServiceUnavailableError("down", service="NIH iCite"))
        with _elink_errors(1_000):
            assert (await read_links(searcher, ["1"], "citing")).failed == ["1"]

    @pytest.mark.parametrize("relation", ["citing", "references"])
    async def test_a_bare_list_is_not_given_short_when_elink_is_down(self, relation):
        """The citation tree and the pipeline read these lists, and would call a short one complete."""
        searcher, _, _ = self._searcher(icite_rows={"1": {"pmid": 1, "references": [20], "cited_by": [30]}})
        read = searcher.get_citing_articles if relation == "citing" else searcher.get_article_references
        with _efetch(_record("1", "10")), _elink_errors(1_000), pytest.raises(NCBIInfrastructureError) as failure:
            await read("1", 5)
        assert failure.value.retryable

    async def test_a_reply_that_is_no_record_set_is_not_an_empty_reference_list(self):
        searcher, _, _ = self._searcher()
        reply = io.BytesIO(b"<eFetchResult><ERROR>Unable to obtain query</ERROR></eFetchResult>")
        with patch(_EFETCH, return_value=reply), pytest.raises(NCBIInfrastructureError):
            await searcher.get_linked_pmids("999", "references")


class TestICiteMixin:
    """Tests for ICiteMixin methods."""

    @pytest.fixture
    def mock_icite_response(self):
        """Mock iCite API response."""
        return {
            "data": [
                {
                    "pmid": 12345678,
                    "year": 2024,
                    "title": "Test Article",
                    "journal": "Test Journal",
                    "citation_count": 50,
                    "relative_citation_ratio": 2.5,
                    "nih_percentile": 85.0,
                    "citations_per_year": 10.0,
                    "apt": 0.8,
                }
            ]
        }

    async def test_get_citation_metrics_success(self, mock_icite_response):
        """Test getting citation metrics successfully."""
        from pubmed_search.infrastructure.ncbi.icite import ICiteMixin

        class TestSearcher(ICiteMixin):
            pass

        searcher = TestSearcher()
        searcher._get_icite_cache().clear()

        mock_http = AsyncMock()
        mock_http.is_closed = False
        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.json.return_value = mock_icite_response
        mock_response.raise_for_status = MagicMock()
        mock_http.get = AsyncMock(return_value=mock_response)

        with patch("pubmed_search.infrastructure.ncbi.icite.get_shared_async_client", return_value=mock_http):
            results = await searcher.get_citation_metrics(["12345678"])

            assert "12345678" in results
            assert results["12345678"]["citation_count"] == 50
            assert results["12345678"]["relative_citation_ratio"] == 2.5

    async def test_get_citation_metrics_empty(self):
        """Test getting citation metrics with no PMIDs."""
        from pubmed_search.infrastructure.ncbi.icite import ICiteMixin

        class TestSearcher(ICiteMixin):
            pass

        searcher = TestSearcher()
        results = await searcher.get_citation_metrics([])

        assert results == {}

    async def test_get_citation_metrics_batch(self, mock_icite_response):
        """Test getting citation metrics in batches."""
        from pubmed_search.infrastructure.ncbi.icite import (
            MAX_PMIDS_PER_REQUEST,
            ICiteMixin,
        )

        class TestSearcher(ICiteMixin):
            pass

        searcher = TestSearcher()

        # Create more PMIDs than the batch limit
        pmids = [str(i) for i in range(MAX_PMIDS_PER_REQUEST + 50)]
        searcher._get_icite_cache().clear()

        mock_http = AsyncMock()
        mock_http.is_closed = False
        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.json.return_value = {"data": []}
        mock_response.raise_for_status = MagicMock()
        mock_http.get = AsyncMock(return_value=mock_response)

        with patch(
            "pubmed_search.infrastructure.ncbi.icite.get_shared_async_client",
            return_value=mock_http,
        ) as mock_get_client:
            await searcher.get_citation_metrics(pmids)

            # Shared client getter is reused for each batch without allocating new clients.
            assert mock_get_client.call_count == 2
            assert mock_http.get.await_count == 2

    async def test_get_citation_metrics_api_error(self):
        """Transport failures are distinct from a legitimate empty iCite result."""
        from pubmed_search.infrastructure.ncbi.icite import ICiteMixin
        from pubmed_search.shared.exceptions import ServiceUnavailableError

        class TestSearcher(ICiteMixin):
            pass

        searcher = TestSearcher()
        searcher._get_icite_cache().clear()

        mock_http = AsyncMock()
        mock_http.is_closed = False
        mock_http.get = AsyncMock(side_effect=Exception("API Error"))

        with patch("pubmed_search.infrastructure.ncbi.icite.get_shared_async_client", return_value=mock_http):
            with pytest.raises(ServiceUnavailableError, match="NIH iCite: request failed") as exc_info:
                await searcher.get_citation_metrics(["12345"])

        assert exc_info.value.retryable is True

    async def test_get_citation_metrics_rejects_invalid_response(self):
        """Malformed upstream JSON cannot masquerade as an unindexed PMID."""
        from pubmed_search.infrastructure.ncbi.icite import ICiteMixin
        from pubmed_search.shared.exceptions import ServiceUnavailableError

        class TestSearcher(ICiteMixin):
            pass

        searcher = TestSearcher()
        searcher._get_icite_cache().clear()
        mock_response = MagicMock()
        mock_response.raise_for_status = MagicMock()
        mock_response.json.return_value = {"unexpected": []}
        mock_http = AsyncMock()
        mock_http.get = AsyncMock(return_value=mock_response)

        with patch("pubmed_search.infrastructure.ncbi.icite.get_shared_async_client", return_value=mock_http):
            with pytest.raises(ServiceUnavailableError, match="returned an invalid response"):
                await searcher.get_citation_metrics(["12345"])

    async def test_get_citation_metrics_forces_pmid_mapping_field(self):
        """Custom field selections still request PMID for deterministic mapping."""
        from pubmed_search.infrastructure.ncbi.icite import ICiteMixin

        class TestSearcher(ICiteMixin):
            pass

        searcher = TestSearcher()
        searcher._get_icite_cache().clear()
        mock_response = MagicMock()
        mock_response.raise_for_status = MagicMock()
        mock_response.json.return_value = {"data": [{"pmid": 12345, "citation_count": 2}]}
        mock_http = AsyncMock()
        mock_http.get = AsyncMock(return_value=mock_response)

        with patch("pubmed_search.infrastructure.ncbi.icite.get_shared_async_client", return_value=mock_http):
            result = await searcher.get_citation_metrics(["12345"], fields=["citation_count"])

        assert result["12345"]["citation_count"] == 2
        assert mock_http.get.await_args.kwargs["params"]["fl"] == "pmid,citation_count"

    async def test_get_related_articles_closes_handle_when_entrez_read_fails(self):
        """Citation mixin should close handles even when Entrez parsing fails."""
        from pubmed_search.infrastructure.ncbi.citation import CitationMixin

        class TestSearcher(CitationMixin, EntrezBase):
            async def fetch_details(self, pmids):
                return []

        searcher = TestSearcher()
        handle = MagicMock()

        with patch("pubmed_search.infrastructure.ncbi.citation.Entrez.elink", return_value=handle):
            with patch("pubmed_search.infrastructure.ncbi.citation.Entrez.read", side_effect=ValueError("bad xml")):
                with pytest.raises(NCBIInfrastructureError, match="NCBI related_articles failed"):
                    await searcher.get_related_articles("999")

        handle.close.assert_called_once()


@pytest.mark.parametrize(("refusals", "calls"), [(1, 2), (9, 2)])
async def test_a_refusal_of_valid_pmids_is_asked_again_once(refusals: int, calls: int) -> None:
    """NCBI answered HTTP 400 for a PMID it had a record of a moment later."""
    asked: list[object] = []

    def efetch(**options):
        asked.append(options["id"])
        if len(asked) <= refusals:
            raise HTTPError("https://example.invalid/?api_key=private", 400, "Bad Request", Message(), None)
        return io.BytesIO(
            b'<?xml version="1.0"?><!DOCTYPE PubmedArticleSet PUBLIC "-//NLM//DTD PubMedArticle, 1st January 2025//EN" '
            b'"https://dtd.nlm.nih.gov/ncbi/pubmed/out/pubmed_250101.dtd"><PubmedArticleSet></PubmedArticleSet>'
        )

    searcher = LiteratureSearcher(email="test@example.invalid")
    with (
        patch.object(Entrez, "efetch", side_effect=efetch),
        patch.object(TransportExecutionKernel, "_compute_retry_delay", return_value=0.0),
    ):
        reading = await read_articles(searcher, ["1"])

    assert len(asked) == calls
    # PubMed answers that it has no such record, or the reason names the code.
    assert (reading.absent, reading.reason) == ((["1"], "") if refusals == 1 else ([], "HTTP 400"))


class TestBatchMixin:
    """Tests for BatchMixin methods."""

    async def test_search_with_history_success(self):
        """Test search with history server."""
        from pubmed_search.infrastructure.ncbi.batch import BatchMixin

        class TestSearcher(BatchMixin):
            pass

        searcher = TestSearcher()

        with (
            patch("pubmed_search.infrastructure.ncbi.batch.Entrez.esearch") as mock_search,
            patch("pubmed_search.infrastructure.ncbi.batch.Entrez.read") as mock_read,
        ):
            mock_read.return_value = {
                "WebEnv": "WEB_ENV_123",
                "QueryKey": "1",
                "Count": "500",
            }
            mock_search.return_value = MagicMock()

            result = await searcher.search_with_history("cancer therapy")

            assert result["webenv"] == "WEB_ENV_123"
            assert result["query_key"] == "1"
            assert result["count"] == 500

    async def test_search_with_history_error(self):
        """Test search with history server error."""
        from pubmed_search.infrastructure.ncbi.batch import BatchMixin

        class TestSearcher(BatchMixin):
            pass

        searcher = TestSearcher()

        with patch("pubmed_search.infrastructure.ncbi.batch.Entrez.esearch") as mock_search:
            mock_search.side_effect = Exception("API Error")

            with pytest.raises(NCBIInfrastructureError, match="NCBI history_search failed"):
                await searcher.search_with_history("test")

    async def test_fetch_batch_from_history_success(self):
        """Test fetching batch from history."""
        from pubmed_search.infrastructure.ncbi.batch import BatchMixin

        class TestSearcher(BatchMixin):
            pass

        searcher = TestSearcher()

        with (
            patch("pubmed_search.infrastructure.ncbi.batch.Entrez.efetch") as mock_fetch,
            patch("pubmed_search.infrastructure.ncbi.batch.Entrez.read") as mock_read,
        ):
            mock_read.return_value = {
                "PubmedArticle": [
                    {
                        "MedlineCitation": {
                            "PMID": "12345",
                            "Article": {
                                "ArticleTitle": "Test Article",
                                "AuthorList": [{"LastName": "Smith", "ForeName": "John"}],
                                "Journal": {
                                    "Title": "Test Journal",
                                    "JournalIssue": {"PubDate": {"Year": "2024"}},
                                },
                            },
                        }
                    }
                ]
            }
            mock_fetch.return_value = MagicMock()

            results = await searcher.fetch_batch_from_history("WEB_ENV", "1", 0, 10)

            assert len(results) == 1
            assert results[0]["pmid"] == "12345"
            assert results[0]["title"] == "Test Article"


class TestSearchMixin:
    """Tests for SearchMixin routing between summary/direct/history paths."""

    async def test_search_summary_uses_quick_fetch_summary(self):
        """Summary mode should use ESummary-style lightweight fetching."""
        from pubmed_search.infrastructure.ncbi.search import SearchMixin
        from pubmed_search.infrastructure.ncbi.utils import UtilsMixin

        class TestSearcher(SearchMixin, UtilsMixin, EntrezBase):
            pass

        searcher = TestSearcher()
        searcher.quick_fetch_summary = AsyncMock(return_value=[{"pmid": "12345", "title": "Summary Result"}])
        searcher.fetch_details = AsyncMock(return_value=[{"pmid": "12345", "title": "Full Result"}])

        with patch.object(searcher, "_search_ids", AsyncMock(return_value=(["12345", "67890"], 2, "", ""))):
            page = await searcher.search_page("test query", limit=1, detail_level="summary")

        searcher.quick_fetch_summary.assert_awaited_once_with(["12345"])
        searcher.fetch_details.assert_not_called()
        assert page.items[0]["pmid"] == "12345"
        assert page.total == 2
        assert page.metadata["detail_level"] == "summary"

    async def test_search_full_auto_uses_history_server_for_large_result_sets(self):
        """Full-detail searches should switch to History Server when the batch is large enough."""
        from pubmed_search.infrastructure.ncbi.search import SearchMixin
        from pubmed_search.infrastructure.ncbi.utils import UtilsMixin

        class TestSearcher(SearchMixin, UtilsMixin, EntrezBase):
            pass

        searcher = TestSearcher()
        searcher.fetch_details = AsyncMock(return_value=[{"pmid": "12345", "title": "Direct Result"}])
        searcher._fetch_articles = AsyncMock(return_value={"PubmedArticle": []})
        searcher._parse_fetch_results = MagicMock(return_value=[{"pmid": "12345", "title": "History Result"}])

        with (
            patch.object(
                searcher,
                "_search_ids",
                AsyncMock(return_value=(["12345", "67890", "13579"], 3, "WEBENV123", "1")),
            ),
            patch("pubmed_search.infrastructure.ncbi.search._HISTORY_BATCH_THRESHOLD", 2),
        ):
            page = await searcher.search_page("test query", limit=2, detail_level="full")

        searcher._fetch_articles.assert_awaited_once_with(
            ["12345", "67890", "13579"], webenv="WEBENV123", query_key="1"
        )
        searcher._parse_fetch_results.assert_called_once_with(
            {"PubmedArticle": []},
            expected_pmids=["12345", "67890", "13579"],
        )
        searcher.fetch_details.assert_not_called()
        assert page.items[0]["title"] == "History Result"
        assert page.total == 3
        assert page.metadata["detail_level"] == "full"

    async def test_fetch_batch_from_history_error(self):
        """Test fetching batch with error."""
        from pubmed_search.infrastructure.ncbi.batch import BatchMixin

        class TestSearcher(BatchMixin):
            pass

        searcher = TestSearcher()

        with patch("pubmed_search.infrastructure.ncbi.batch.Entrez.efetch") as mock_fetch:
            mock_fetch.side_effect = Exception("API Error")

            with pytest.raises(NCBIInfrastructureError, match="NCBI history_fetch failed"):
                await searcher.fetch_batch_from_history("WEB_ENV", "1", 0, 10)


async def test_icite_cache_respects_fields_and_isolates_returned_records():
    from pubmed_search.infrastructure.ncbi.icite import ICiteMixin

    searcher = ICiteMixin()
    fetch = AsyncMock(
        side_effect=[
            {"123": {"pmid": 123, "citation_count": 2}},
            {"123": {"pmid": 123, "relative_citation_ratio": 1.5}},
        ]
    )
    with patch.object(searcher, "_fetch_icite_batch", fetch):
        first = await searcher.get_citation_metrics(["123"], fields=["citation_count"])
        first["123"]["citation_count"] = 999
        second = await searcher.get_citation_metrics(["123"], fields=["relative_citation_ratio"])
        third = await searcher.get_citation_metrics(["123"], fields=["citation_count"])
    assert second["123"]["relative_citation_ratio"] == 1.5
    assert third["123"]["citation_count"] == 2
    assert fetch.await_count == 2


async def test_search_keeps_boolean_topic_grouped_when_adding_filters():
    from pubmed_search.infrastructure.ncbi import LiteratureSearcher

    searcher = LiteratureSearcher()
    with patch.object(searcher, "_search_ids", AsyncMock(return_value=([], 0, "", ""))) as fetch:
        page = await searcher.search_page("asthma OR diabetes", language="english")
    assert page.query == "(asthma OR diabetes) AND eng[la]"
    assert fetch.await_args.args[0] == page.query
