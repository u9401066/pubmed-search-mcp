"""Extended tests for article.py — Author, OpenAccessLink, CitationMetrics, UnifiedArticle."""

from __future__ import annotations

from datetime import date

import pytest

from pubmed_search.domain.entities.article import (
    ArticleType,
    Author,
    CitationMetrics,
    OpenAccessLink,
    OpenAccessStatus,
    SourceMetadata,
    UnifiedArticle,
)

# ============================================================
# Author
# ============================================================


class TestAuthor:
    @pytest.mark.parametrize("name", ["family consortium", "display_name group"])
    def test_string_author_keeps_provider_key_words(self, name):
        assert Author.from_dict(name).display_name == name

    def test_crossref_null_affiliation(self):
        assert Author.from_dict({"family": "Smith", "affiliation": None}).affiliation is None

    def test_apa_large_group_keeps_actual_last_author(self):
        paper = UnifiedArticle(
            title="Team study",
            primary_source="pubmed",
            year=2024,
            authors=[Author(family_name=f"Author{i}", given_name="X") for i in range(22)],
        )
        citation = paper.cite_apa()
        assert "Author18, X., . . . Author21, X. (2024)." in citation
        assert "Author19," not in citation and "Author20," not in citation

    def test_merge_preserves_zero_metrics_and_donor_ownership(self):
        first = UnifiedArticle(
            title="T",
            primary_source="pubmed",
            citation_metrics=CitationMetrics(
                relative_citation_ratio=0.0,
                nih_percentile=0.0,
                apt=0.0,
                influential_citation_count=0,
            ),
        )
        donor = UnifiedArticle(
            title="T",
            primary_source="s2",
            citation_metrics=CitationMetrics(
                citation_count=3,
                relative_citation_ratio=2.0,
                nih_percentile=90.0,
                apt=0.8,
                influential_citation_count=2,
            ),
        )
        first.merge_from(donor)
        assert first.citation_metrics == CitationMetrics(
            citation_count=3,
            relative_citation_ratio=0.0,
            nih_percentile=0.0,
            apt=0.0,
            influential_citation_count=0,
        )
        empty = UnifiedArticle(title="T", primary_source="pubmed")
        empty.merge_from(donor)
        assert empty.citation_metrics is not None
        empty.citation_metrics.citation_count = 99
        assert donor.citation_metrics is not None and donor.citation_metrics.citation_count == 3

    async def test_display_name_full_name(self):
        a = Author(full_name="John Smith")
        assert a.display_name == "John Smith"

    async def test_display_name_parts(self):
        a = Author(given_name="John", family_name="Smith")
        assert a.display_name == "John Smith"

    async def test_display_name_family_only(self):
        a = Author(family_name="Smith")
        assert a.display_name == "Smith"

    async def test_display_name_none(self):
        a = Author()
        assert a.display_name == "Unknown"

    async def test_citation_name(self):
        a = Author(given_name="John Robert", family_name="Smith")
        assert a.citation_name == "Smith JR"

    async def test_citation_name_single_initial(self):
        a = Author(given_name="John", family_name="Smith")
        assert a.citation_name == "Smith J"

    async def test_citation_name_fallback(self):
        a = Author(full_name="Smith J")
        assert a.citation_name == "Smith J"

    async def test_from_dict_crossref(self):
        data = {
            "family": "Smith",
            "given": "John",
            "ORCID": "0000-0001-2345-6789",
            "affiliation": [{"name": "MIT"}],
        }
        a = Author.from_dict(data)
        assert a.family_name == "Smith"
        assert a.orcid == "0000-0001-2345-6789"
        assert a.affiliation == "MIT"

    async def test_from_dict_openalex(self):
        data = {"display_name": "John Smith", "orcid": "0000-0001"}
        a = Author.from_dict(data)
        assert a.full_name == "John Smith"
        assert a.orcid == "0000-0001"

    async def test_from_dict_generic(self):
        data = {"family_name": "Smith", "given_name": "John"}
        a = Author.from_dict(data)
        assert a.family_name == "Smith"

    async def test_from_dict_string_handled_by_generic(self):
        # When a string is passed inside a dict access path
        data = {"name": "Smith J"}
        a = Author.from_dict(data)
        assert a.full_name == "Smith J"


# ============================================================
# OpenAccessLink
# ============================================================


class TestOpenAccessLink:
    async def test_is_pdf_true(self):
        link = OpenAccessLink(url="https://example.com/paper.pdf")
        assert link.is_pdf is True

    async def test_is_pdf_with_path(self):
        link = OpenAccessLink(url="https://example.com/pdf/12345")
        assert link.is_pdf is True

    async def test_is_pdf_false(self):
        link = OpenAccessLink(url="https://example.com/paper.html")
        assert link.is_pdf is False


# ============================================================
# CitationMetrics
# ============================================================


class TestCitationMetrics:
    async def test_impact_high_percentile(self):
        m = CitationMetrics(nih_percentile=95.0)
        assert m.impact_level == "high"

    async def test_impact_medium_percentile(self):
        m = CitationMetrics(nih_percentile=60.0)
        assert m.impact_level == "medium"

    async def test_impact_low_percentile(self):
        m = CitationMetrics(nih_percentile=30.0)
        assert m.impact_level == "low"

    async def test_impact_high_rcr(self):
        m = CitationMetrics(relative_citation_ratio=3.0)
        assert m.impact_level == "high"

    async def test_impact_medium_rcr(self):
        m = CitationMetrics(relative_citation_ratio=1.0)
        assert m.impact_level == "medium"

    async def test_impact_low_rcr(self):
        m = CitationMetrics(relative_citation_ratio=0.2)
        assert m.impact_level == "low"

    async def test_impact_high_citation_count(self):
        m = CitationMetrics(citation_count=200)
        assert m.impact_level == "high"

    async def test_impact_medium_citation_count(self):
        m = CitationMetrics(citation_count=50)
        assert m.impact_level == "medium"

    async def test_impact_low_citation_count(self):
        m = CitationMetrics(citation_count=5)
        assert m.impact_level == "low"

    async def test_impact_unknown(self):
        m = CitationMetrics()
        assert m.impact_level == "unknown"


# ============================================================
# UnifiedArticle — Properties
# ============================================================


class TestUnifiedArticleProperties:
    async def test_best_identifier_pmid(self):
        a = UnifiedArticle(title="T", primary_source="pubmed", pmid="12345")
        assert "PMID:12345" in a.best_identifier

    async def test_best_identifier_doi(self):
        a = UnifiedArticle(title="T", primary_source="crossref", doi="10.1/x")
        assert "DOI:10.1/x" in a.best_identifier

    async def test_best_identifier_pmc(self):
        a = UnifiedArticle(title="T", primary_source="pubmed", pmc="PMC123")
        assert "PMC" in a.best_identifier

    async def test_best_identifier_openalex(self):
        a = UnifiedArticle(title="T", primary_source="openalex", openalex_id="W123")
        assert "OpenAlex" in a.best_identifier

    async def test_best_identifier_s2(self):
        a = UnifiedArticle(title="T", primary_source="s2", s2_id="abc12345" * 5)
        assert "S2:" in a.best_identifier

    async def test_best_identifier_title_fallback(self):
        a = UnifiedArticle(title="My Research Paper", primary_source="other")
        assert "Title:" in a.best_identifier

    async def test_has_open_access_true_flag(self):
        a = UnifiedArticle(title="T", primary_source="p", is_open_access=True)
        assert a.has_open_access is True

    async def test_has_open_access_gold(self):
        a = UnifiedArticle(title="T", primary_source="p", oa_status=OpenAccessStatus.GOLD)
        assert a.has_open_access is True

    async def test_has_open_access_links(self):
        a = UnifiedArticle(
            title="T",
            primary_source="p",
            oa_links=[OpenAccessLink(url="https://x.com/1.pdf")],
        )
        assert a.has_open_access is True

    async def test_has_open_access_false(self):
        a = UnifiedArticle(title="T", primary_source="p")
        assert a.has_open_access is False

    async def test_best_oa_link_none(self):
        a = UnifiedArticle(title="T", primary_source="p")
        assert a.best_oa_link is None

    async def test_best_oa_link_is_best(self):
        link1 = OpenAccessLink(url="https://a.com")
        link2 = OpenAccessLink(url="https://b.com", is_best=True)
        a = UnifiedArticle(title="T", primary_source="p", oa_links=[link1, link2])
        assert a.best_oa_link.url == "https://b.com"

    async def test_best_oa_link_published_version(self):
        link1 = OpenAccessLink(url="https://a.com", version="acceptedVersion")
        link2 = OpenAccessLink(url="https://b.com", version="publishedVersion")
        a = UnifiedArticle(title="T", primary_source="p", oa_links=[link1, link2])
        assert a.best_oa_link.url == "https://b.com"

    async def test_best_oa_link_first_fallback(self):
        link = OpenAccessLink(url="https://a.com")
        a = UnifiedArticle(title="T", primary_source="p", oa_links=[link])
        assert a.best_oa_link.url == "https://a.com"

    async def test_author_string(self):
        a = UnifiedArticle(
            title="T",
            primary_source="p",
            authors=[Author(full_name="Smith J"), Author(full_name="Doe A")],
        )
        assert "Smith J" in a.author_string

    async def test_author_string_et_al(self):
        authors = [Author(full_name=f"Author{i}") for i in range(5)]
        a = UnifiedArticle(title="T", primary_source="p", authors=authors)
        assert "et al." in a.author_string

    async def test_author_string_unknown(self):
        a = UnifiedArticle(title="T", primary_source="p")
        assert a.author_string == "Unknown"

    async def test_pubmed_url(self):
        a = UnifiedArticle(title="T", primary_source="p", pmid="12345")
        assert "12345" in a.pubmed_url

    async def test_pubmed_url_none(self):
        a = UnifiedArticle(title="T", primary_source="p")
        assert a.pubmed_url is None

    async def test_doi_url(self):
        a = UnifiedArticle(title="T", primary_source="p", doi="10.1/x")
        assert "doi.org/10.1/x" in a.doi_url

    async def test_doi_url_none(self):
        a = UnifiedArticle(title="T", primary_source="p")
        assert a.doi_url is None

    async def test_pmc_url(self):
        a = UnifiedArticle(title="T", primary_source="p", pmc="PMC12345")
        assert "PMC12345" in a.pmc_url

    async def test_pmc_url_none(self):
        a = UnifiedArticle(title="T", primary_source="p")
        assert a.pmc_url is None


# ============================================================
# UnifiedArticle — Citation Formatting
# ============================================================


class TestCiteVancouver:
    async def test_full_citation(self):
        a = UnifiedArticle(
            title="Machine Learning in Healthcare",
            primary_source="pubmed",
            authors=[Author(full_name="Smith J"), Author(full_name="Doe A")],
            journal="JAMA",
            journal_abbrev="JAMA",
            year=2024,
            volume="331",
            issue="2",
            pages="123-130",
            doi="10.1000/example",
        )
        cite = a.cite_vancouver()
        assert "Smith J" in cite
        assert "JAMA" in cite
        assert "2024" in cite
        assert "10.1000/example" in cite

    async def test_minimal_citation(self):
        a = UnifiedArticle(title="Paper", primary_source="other")
        cite = a.cite_vancouver()
        assert "Paper" in cite


class TestCiteApa:
    async def test_full_apa(self):
        a = UnifiedArticle(
            title="Test Paper",
            primary_source="pubmed",
            authors=[
                Author(given_name="John", family_name="Smith"),
                Author(given_name="Anna", family_name="Doe"),
            ],
            year=2024,
            journal="Nature",
            volume="12",
            doi="10.1/x",
        )
        cite = a.cite_apa()
        assert "Smith, J." in cite
        assert "(2024)" in cite
        assert "doi.org" in cite

    async def test_apa_no_year(self):
        a = UnifiedArticle(title="T", primary_source="p")
        cite = a.cite_apa()
        assert "(n.d.)" in cite

    async def test_apa_many_authors(self):
        authors = [Author(given_name=f"Author{i}", family_name=f"Last{i}") for i in range(10)]
        a = UnifiedArticle(title="T", primary_source="p", authors=authors, year=2024)
        cite = a.cite_apa()
        assert "..." not in cite
        assert "Last9, A. (2024)." in cite

    async def test_apa_three_authors(self):
        authors = [
            Author(given_name="A", family_name="X"),
            Author(given_name="B", family_name="Y"),
            Author(given_name="C", family_name="Z"),
        ]
        a = UnifiedArticle(title="T", primary_source="p", authors=authors, year=2024)
        cite = a.cite_apa()
        assert ", &" in cite  # Oxford comma


# ============================================================
# UnifiedArticle — Factory Methods
# ============================================================


class TestFromPubmed:
    def test_generic_publication_type_does_not_hide_randomized_trial(self):
        article = UnifiedArticle.from_pubmed(
            {
                "title": "Trial",
                "authors": None,
                "article_type": ["Journal Article", "Randomized Controlled Trial"],
            }
        )
        assert article.article_type is ArticleType.RANDOMIZED_CONTROLLED_TRIAL

    @pytest.mark.parametrize(
        "factory,key",
        [
            (UnifiedArticle.from_crossref, "is-referenced-by-count"),
            (UnifiedArticle.from_openalex, "cited_by_count"),
            (UnifiedArticle.from_semantic_scholar, "citationCount"),
            (UnifiedArticle.from_scopus, "cited_by_count"),
            (UnifiedArticle.from_web_of_science, "cited_by_count"),
        ],
    )
    def test_source_mapping_distinguishes_zero_citations_from_missing(self, factory, key):
        article = factory({"title": "T", key: 0})
        assert article.citation_metrics is not None
        assert article.citation_metrics.citation_count == 0

    def test_crossref_empty_title_and_null_author_metadata(self):
        article = UnifiedArticle.from_crossref({"title": [], "author": None, "published": None})
        assert article.title == "Unknown Title" and article.authors == []

    async def test_basic(self):
        data = {
            "pmid": "12345",
            "title": "Test Paper",
            "authors": ["Smith J", "Doe A"],
            "journal": "JAMA",
            "year": "2024",
            "doi": "10.1/x",
            "pmc": "PMC999",
            "abstract": "An abstract",
        }
        a = UnifiedArticle.from_pubmed(data)
        assert a.pmid == "12345"
        assert a.primary_source == "pubmed"
        assert len(a.authors) == 2
        assert a.has_open_access  # PMC = green OA

    async def test_article_type_parsing(self):
        data = {
            "title": "T",
            "article_type": ["Randomized Controlled Trial", "Journal Article"],
        }
        a = UnifiedArticle.from_pubmed(data)
        assert a.article_type == ArticleType.RANDOMIZED_CONTROLLED_TRIAL

    async def test_date_parsing_year_string(self):
        data = {"title": "T", "pub_date": "2024 Jan 15"}
        a = UnifiedArticle.from_pubmed(data)
        assert a.year == 2024

    async def test_dict_authors(self):
        data = {"title": "T", "authors": [{"family": "Smith", "given": "John"}]}
        a = UnifiedArticle.from_pubmed(data)
        assert a.authors[0].family_name == "Smith"


class TestFromCrossref:
    async def test_basic(self):
        data = {
            "DOI": "10.1/x",
            "title": ["CrossRef Paper"],
            "author": [{"family": "Smith", "given": "J"}],
            "published": {"date-parts": [[2024, 1, 15]]},
            "container-title": ["Nature"],
            "short-container-title": ["Nat."],
            "type": "journal-article",
            "is-referenced-by-count": 50,
            "volume": "1",
            "page": "100-110",
        }
        a = UnifiedArticle.from_crossref(data)
        assert a.doi == "10.1/x"
        assert a.year == 2024
        assert a.publication_date == date(2024, 1, 15)
        assert a.article_type == ArticleType.JOURNAL_ARTICLE
        assert a.citation_metrics.citation_count == 50

    async def test_title_string(self):
        data = {"title": "Simple Title", "DOI": "10.1/y"}
        a = UnifiedArticle.from_crossref(data)
        assert a.title == "Simple Title"

    async def test_pmc_from_alt_id(self):
        data = {"title": ["T"], "alternative-id": ["PMC12345"]}
        a = UnifiedArticle.from_crossref(data)
        assert a.pmc == "PMC12345"

    async def test_crossref_pdf_link_does_not_assert_open_access(self):
        data = {
            "title": ["T"],
            "link": [
                {
                    "URL": "https://x.com/1.pdf",
                    "content-type": "application/pdf",
                    "intended-application": "publisher",
                }
            ],
        }
        a = UnifiedArticle.from_crossref(data)
        assert a.oa_links == [] and not a.has_open_access
        assert a.sources[0].raw_data == data

    async def test_article_number_is_the_locator_when_there_are_no_pages(self):
        data = {"DOI": "10.1038/s41467-026-68956-6", "title": ["T"], "volume": "17", "article-number": "2269"}
        assert UnifiedArticle.from_crossref(data).pages == "2269"
        assert UnifiedArticle.from_crossref({**data, "page": "1-9"}).pages == "1-9"

    async def test_doi_deposited_as_article_number_is_not_a_page(self):
        data = {"DOI": "10.1097/ju.0000000000003191", "article-number": "10.1097/JU.0000000000003191"}
        assert UnifiedArticle.from_crossref(data).pages is None

    async def test_escaped_entities_in_titles_are_decoded(self):
        data = {
            "DOI": "10.1002/alz.71577",
            "title": ["Tau &amp; amyloid"],
            "container-title": ["Alzheimer's &amp; Dementia"],
            "short-container-title": ["Alzheimer's &amp;amp; Dementia"],
        }
        a = UnifiedArticle.from_crossref(data)
        assert (a.title, a.journal, a.journal_abbrev) == (
            "Tau & amyloid",
            "Alzheimer's & Dementia",
            "Alzheimer's & Dementia",
        )
        assert a.sources[0].raw_data["short-container-title"] == ["Alzheimer's &amp;amp; Dementia"]

    @pytest.mark.parametrize(
        ("abstract", "expected"),
        [
            (
                "<jats:title>Abstract</jats:title>\n                  <jats:p>\n  Array programming provides</jats:p>",
                "Array programming provides",
            ),
            (
                "<jats:sec><jats:title>Background</jats:title><jats:p>CO<jats:sub>2</jats:sub> and "
                "<jats:italic>S. aureus</jats:italic> (p &lt; 0.05).</jats:p></jats:sec>"
                "<jats:sec><jats:title>Methods:</jats:title><jats:p>10<jats:sup>9</jats:sup> CFU</jats:p></jats:sec>",
                "Background: CO2 and S. aureus (p < 0.05). Methods: 10^9 CFU",
            ),
            ("<ns4:p>Hikikomori &amp;lt;30 years</ns4:p>", "Hikikomori <30 years"),
            ("<jats:p>&lt;p&gt;Counts of &lt;em&gt;n&lt;/em&gt; &lt; 5&lt;/p&gt;</jats:p>", "Counts of n < 5"),
            ("Plain text, a < b and c > d", "Plain text, a < b and c > d"),
            ("<jats:p/>", None),
            (None, None),
        ],
    )
    async def test_jats_abstract_becomes_plain_text(self, abstract, expected):
        assert UnifiedArticle.from_crossref({"title": ["T"], "abstract": abstract}).abstract == expected

    @pytest.mark.parametrize(
        ("abstract", "expected"),
        [
            # 10.1089/scd.2019.0300: Crossref pretty-prints the inline tags.
            (
                "<jats:p>three doses (1\u2009×\u200910\n                    <jats:sup>6</jats:sup>\n"
                "                    , or 5\u2009×\u200910\n                    <jats:sup>6</jats:sup>\n"
                "                    cells)</jats:p>",
                "three doses (1 × 10^6 , or 5 × 10^6 cells)",
            ),
            # 10.1101/2023.08.29.23294760 and 10.1038/s41439-023-00246-9
            ("<jats:p>p=3×10\n  <jats:sup>-3</jats:sup>\n  )</jats:p>", "p=3×10^-3 )"),
            ("<jats:p>value\u2009&lt;\u200910<jats:sup>–6</jats:sup>)</jats:p>", "value < 10^–6)"),
            # 10.1007/jhep01(2025)109: the minus sign has its own tag.
            (
                "<jats:p>9 × 10\n  <jats:sup>\n    <jats:italic>−</jats:italic>\n    5\n  </jats:sup>\n  ,</jats:p>",
                "9 × 10^−5 ,",
            ),
            # 10.21203/rs.3.rs-3789770/v1
            ("<p><italic>p=1.22×10</italic><sup><italic>-5</italic></sup></p>", "p=1.22×10^-5"),
            ("<p>10&lt;sup&gt;6&lt;/sup&gt; cells</p>", "10^6 cells"),
            # 10.1017/jfm.2026.12295
            (
                "<jats:p><mml:math><mml:msup>\n <mml:mn>10</mml:mn>\n <mml:mrow>\n  <mml:mo>−</mml:mo>\n"
                "  <mml:mn>4</mml:mn>\n </mml:mrow>\n</mml:msup></mml:math></jats:p>",
                "10^−4",
            ),
            # A count before a nuclide is not a base: 10.1097/rlu.0000000000003295
            (
                "<jats:p>In total, 341\n  <jats:sup>131</jats:sup>\n  I uptake foci</jats:p>",
                "In total, 341 ^131 I uptake foci",
            ),
            (
                "<jats:p>49\n <jats:sup>18</jats:sup>F-FDG and 20 <jats:sup>99m</jats:sup>Tc</jats:p>",
                "49 ^18F-FDG and 20 ^99mTc",
            ),
            (
                "<jats:p>10<jats:sup>12</jats:sup> L and 10\n <jats:sup>11</jats:sup>\n CFU</jats:p>",
                "10^12 L and 10^11 CFU",
            ),
            # A power before an element symbol: 10.1166/jno.2018.2392, 10.1557/proc-27-275, 10.1557/proc-201-259
            ("<jats:p>and 10<jats:sup>15</jats:sup> N<jats:sup>+</jats:sup>/cm</jats:p>", "and 10^15 N+/cm"),
            (
                "<jats:p>1.5 × 10<jats:sup>18</jats:sup> O<jats:sub>2</jats:sub>+ cm</jats:p>",
                "1.5 × 10^18 O2+ cm",
            ),
            ("<jats:p>4 × 10<jats:sup>17</jats:sup> O<jats:sup>+</jats:sup>/cm</jats:p>", "4 × 10^17 O+/cm"),
            ("<jats:p>10<jats:sup>3</jats:sup> H. pylori cells</jats:p>", "10^3 H. pylori cells"),
            ("<jats:p>10<jats:sup>2</jats:sup> H5N1</jats:p>", "10^2 H5N1"),
            # The end of the superscript stays visible: 10.1128/jvi.76.9.4420-4429.2002, 10.1002/kin.550100104
            (
                "<jats:p>with 10<jats:sup>7</jats:sup>50% egg infectious doses</jats:p>",
                "with 10^7 50% egg infectious doses",
            ),
            (
                "<jats:p>1.9±0.1 × 10<jats:sup>11</jats:sup>1<jats:sup>2</jats:sup>/mol</jats:p>",
                "1.9±0.1 × 10^11 1^2/mol",
            ),
            ("<jats:p>10<jats:sup>−6</jats:sup>and 10&lt;sup&gt;7&lt;/sup&gt;PFU</jats:p>", "10^−6 and 10^7 PFU"),
            (
                "<jats:p>1.0 mg kg<jats:sup>−1</jats:sup>8‐OH‐DPAT and χ<jats:sup>2</jats:sup><jats:sub>1</jats:sub></jats:p>",
                "1.0 mg kg−1 8‐OH‐DPAT and χ2 1",
            ),
            # The superscript of a detached nuclide belongs to the next word.
            ("<jats:p>10 <jats:sup>18</jats:sup>F-FDG scans</jats:p>", "10 ^18F-FDG scans"),
            (
                "<jats:p>H<jats:sub>2</jats:sub><jats:sup>15</jats:sup>O, SO<jats:sub>4</jats:sub><jats:sup>2−</jats:sup></jats:p>",
                "H2^15O, SO4^2−",
            ),
            # Powers of other bases: 10.1002/ddr.20005, 10.1007/s13346-022-01217-3, 10.4028/p-bxul3c,
            # 10.2139/ssrn.7537363, 10.1007/s11746-002-0506-6, 10.15244/pjoes/64665, 10.1002/jmv.26292
            ("<jats:p>A 3<jats:sup>2</jats:sup> full factorial design</jats:p>", "A 3^2 full factorial design"),
            ("<jats:p>A 2<jats:sup>3</jats:sup> full factorial design</jats:p>", "A 2^3 full factorial design"),
            ("<jats:p>treatments are 3<jats:sup>3</jats:sup>=27 trials</jats:p>", "treatments are 3^3=27 trials"),
            ("<jats:p>with 3<jats:sup>5</jats:sup>=243 points</jats:p>", "with 3^5=243 points"),
            ("<jats:p>2<jats:sup>2</jats:sup>×3 factorial designs</jats:p>", "2^2×3 factorial designs"),
            ("<jats:p>2<jats:sup>10-3</jats:sup> fractional</jats:p>", "2^10-3 fractional"),
            ("<jats:p>and 2<jats:sup>−2</jats:sup> HA unit/100\u2009μL</jats:p>", "and 2^−2 HA unit/100 μL"),
            # 10.1208/s12249-022-02337-2: pretty-printed, so it looks like a count before a nuclide.
            (
                "<jats:p>using 2\n   <jats:sup>3</jats:sup>\n   full-factorial design</jats:p>",
                "using 2 ^3 full-factorial design",
            ),
            # 10.1017/s002185960005067x and 10.22331/q-2026-07-22-2168: a variable exponent.
            ("<jats:p>3 × 2<jats:sup>n</jats:sup> types</jats:p>", "3 × 2^n types"),
            ("<mml:msup>\n <mml:mn>2</mml:mn>\n <mml:mi>n</mml:mi>\n</mml:msup>", "2^n"),
            # 10.1155/2024/4566123 and 10.1155/2013/823912: a MathML superscript that is no number.
            (
                "<a:msup><a:mrow><a:mn>30</a:mn></a:mrow><a:mrow><a:mo>°</a:mo></a:mrow></a:msup><a:mtext>C</a:mtext>",
                "30°C",
            ),
            (
                "at<mml:msup><mml:mrow><mml:mn>4</mml:mn></mml:mrow><mml:mo>°</mml:mo></mml:msup><mml:mtext>C</mml:mtext>",
                "at4°C",
            ),
            ("<mml:msup><mml:mn>90</mml:mn><mml:mo>∘</mml:mo></mml:msup>", "90∘"),
            ("<mml:msup><mml:mn>2</mml:mn><mml:mtext>nd</mml:mtext></mml:msup>", "2nd"),
            ("<mml:msup><mml:mn>3</mml:mn><mml:mrow><mml:mn>2</mml:mn></mml:mrow></mml:msup> design", "3^2 design"),
            (
                '<mml:msup><mml:mn fontstyle="italic">10</mml:mn><mml:mn mathvariant="normal">17</mml:mn></mml:msup>',
                "10^17",
            ),
            (
                '<mml:msup id="E1"><mml:mrow><mml:mn>3</mml:mn></mml:mrow><mml:mrow class="x"><mml:mn>2</mml:mn></mml:mrow></mml:msup>',
                "3^2",
            ),
            # 10.4028/www.scientific.net/msf.963.416: one exponent in two tags.
            ("<jats:p>10<jats:sup>1</jats:sup><jats:sup>1</jats:sup> cm</jats:p>", "10^11 cm"),
            # 10.21203/rs.3.rs-2211568/v1: the white space is inside the tag.
            ("<p>of both<sup> 18</sup>F-FDG and 5 mg kg<sup>− 1</sup></p>", "of both 18F-FDG and 5 mg kg−1"),
            # Other superscripts after a digit are no exponents.
            (
                "<jats:p>CD34\n <jats:sup>+</jats:sup>\n 5 cells, CD45<jats:sup>−</jats:sup> 7</jats:p>",
                "CD34 + 5 cells, CD45− 7",
            ),
            (
                "<jats:p>the 1<jats:sup>st</jats:sup> of 12 kg/m\n <jats:sup>2</jats:sup></jats:p>",
                "the 1st of 12 kg/m 2",
            ),
        ],
    )
    async def test_abstract_superscripts_after_a_digit_stay_readable(self, abstract, expected):
        assert UnifiedArticle.from_crossref({"title": ["T"], "abstract": abstract}).abstract == expected

    @pytest.mark.parametrize(
        ("subtype", "expected"),
        [
            ("preprint", ArticleType.PREPRINT),
            (None, ArticleType.PREPRINT),
            ("other", ArticleType.UNKNOWN),
            ("blog", ArticleType.UNKNOWN),
        ],
    )
    async def test_only_preprint_posted_content_is_a_preprint(self, subtype, expected):
        data = {"title": ["Figure S2"], "type": "posted-content", "subtype": subtype}
        assert UnifiedArticle.from_crossref(data).article_type == expected


class TestFromOpenalex:
    async def test_basic(self):
        data = {
            "id": "https://openalex.org/W123",
            "title": "OA Paper",
            "doi": "https://doi.org/10.1/x",
            "publication_year": 2024,
            "publication_date": "2024-01-15",
            "authorships": [{"author": {"display_name": "Smith J"}}],
            "ids": {"pmid": "https://pubmed.ncbi.nlm.nih.gov/12345/"},
            "open_access": {
                "is_oa": True,
                "oa_url": "https://oa.com",
                "oa_status": "gold",
            },
            "cited_by_count": 100,
            "primary_location": {"source": {"display_name": "Nature"}},
        }
        a = UnifiedArticle.from_openalex(data)
        assert a.openalex_id == "W123"
        assert a.doi == "10.1/x"
        assert a.pmid == "12345"
        assert a.is_open_access is True
        assert a.oa_status == OpenAccessStatus.GOLD
        assert a.journal == "Nature"

    async def test_no_location(self):
        data = {"title": "T", "id": "https://openalex.org/W1"}
        a = UnifiedArticle.from_openalex(data)
        assert a.journal is None

    async def test_article_type_mapping(self):
        """OpenAlex 'type' field should map to ArticleType."""
        # Journal article
        data = {"title": "T", "id": "https://openalex.org/W1", "type": "article"}
        a = UnifiedArticle.from_openalex(data)
        assert a.article_type == ArticleType.JOURNAL_ARTICLE

        # Preprint
        data = {"title": "T", "id": "https://openalex.org/W2", "type": "preprint"}
        a = UnifiedArticle.from_openalex(data)
        assert a.article_type == ArticleType.PREPRINT

        # Review
        data = {"title": "T", "id": "https://openalex.org/W3", "type": "review"}
        a = UnifiedArticle.from_openalex(data)
        assert a.article_type == ArticleType.REVIEW

        # Book chapter
        data = {"title": "T", "id": "https://openalex.org/W4", "type": "book-chapter"}
        a = UnifiedArticle.from_openalex(data)
        assert a.article_type == ArticleType.BOOK_CHAPTER

        # Unknown type defaults to UNKNOWN
        data = {"title": "T", "id": "https://openalex.org/W5", "type": "some-new-type"}
        a = UnifiedArticle.from_openalex(data)
        assert a.article_type == ArticleType.UNKNOWN

        # Missing type defaults to UNKNOWN
        data = {"title": "T", "id": "https://openalex.org/W6"}
        a = UnifiedArticle.from_openalex(data)
        assert a.article_type == ArticleType.UNKNOWN


class TestFromSemanticScholar:
    async def test_basic(self):
        data = {
            "paperId": "abc123",
            "title": "S2 Paper",
            "authors": [{"name": "Smith J"}],
            "externalIds": {"DOI": "10.1/x", "PubMed": "12345", "PubMedCentral": "999"},
            "venue": "Nature",
            "year": 2024,
            "citationCount": 50,
            "influentialCitationCount": 5,
            "isOpenAccess": True,
            "openAccessPdf": {"url": "https://oa.com/pdf"},
        }
        a = UnifiedArticle.from_semantic_scholar(data)
        assert a.s2_id == "abc123"
        assert a.pmid == "12345"
        assert a.pmc == "PMC999"
        assert a.citation_metrics.influential_citation_count == 5

    async def test_preprint_detection_arxiv_no_pmid(self):
        """ArXiv paper without PubMed ID should be detected as preprint."""
        data = {
            "paperId": "abc",
            "title": "ArXiv Paper",
            "authors": [],
            "externalIds": {"ArXiv": "2301.12345"},
            "year": 2023,
        }
        a = UnifiedArticle.from_semantic_scholar(data)
        assert a.article_type == ArticleType.PREPRINT
        assert a.arxiv_id == "2301.12345"

    async def test_arxiv_with_pmid_not_preprint(self):
        """ArXiv paper that also has PubMed ID is published, not preprint."""
        data = {
            "paperId": "abc",
            "title": "Published Paper",
            "authors": [],
            "externalIds": {"ArXiv": "2301.12345", "PubMed": "12345"},
            "year": 2023,
        }
        a = UnifiedArticle.from_semantic_scholar(data)
        # Has PMID → not a preprint (venue detection or fallback)
        assert a.article_type != ArticleType.PREPRINT

    async def test_venue_type_journal(self):
        """S2 publicationVenue.type='journal' should map to JOURNAL_ARTICLE."""
        data = {
            "paperId": "abc",
            "title": "Journal Paper",
            "authors": [],
            "externalIds": {},
            "publicationVenue": {"type": "journal"},
            "year": 2023,
        }
        a = UnifiedArticle.from_semantic_scholar(data)
        assert a.article_type == ArticleType.JOURNAL_ARTICLE

    async def test_venue_type_conference(self):
        """S2 publicationVenue.type='conference' should map to CONFERENCE_PAPER."""
        data = {
            "paperId": "abc",
            "title": "Conf Paper",
            "authors": [],
            "externalIds": {},
            "publicationVenue": {"type": "conference"},
            "year": 2023,
        }
        a = UnifiedArticle.from_semantic_scholar(data)
        assert a.article_type == ArticleType.CONFERENCE_PAPER


# ============================================================
# UnifiedArticle.from_core
# ============================================================


class TestFromCore:
    async def test_basic_core_article(self):
        data = {
            "core_id": 152480964,
            "title": "Machine Learning in Healthcare",
            "authors": ["Alice Smith", "Bob Jones"],
            "abstract": "A review of ML applications.",
            "year": 2023,
            "journal": "Nature Medicine",
            "doi": "10.1038/test",
            "pmid": "12345678",
            "has_fulltext": True,
            "download_url": "https://core.ac.uk/download/152480964.pdf",
        }
        a = UnifiedArticle.from_core(data)
        assert a.primary_source == "core"
        assert a.core_id == "152480964"
        assert a.title == "Machine Learning in Healthcare"
        assert len(a.authors) == 2
        assert a.authors[0].full_name == "Alice Smith"
        assert a.doi == "10.1038/test"
        assert a.pmid == "12345678"
        assert a.year == 2023
        assert a.is_open_access is True
        assert len(a.oa_links) >= 1

    async def test_core_with_dict_authors(self):
        data = {
            "core_id": 999,
            "title": "Test",
            "authors": [{"name": "Alice"}, {"name": "Bob"}],
        }
        a = UnifiedArticle.from_core(data)
        assert len(a.authors) == 2
        assert a.authors[0].full_name == "Alice"

    async def test_core_minimal_data(self):
        data = {"core_id": 1}
        a = UnifiedArticle.from_core(data)
        assert a.title == "Unknown Title"
        assert a.core_id == "1"
        assert a.primary_source == "core"

    async def test_core_zero_citation_count_is_unknown(self):
        """CORE sends 0 for every work, including heavily cited trials."""
        assert UnifiedArticle.from_core({"title": "T", "citation_count": 0}).citation_metrics is None

    async def test_core_with_citation_count(self):
        data = {
            "core_id": 123,
            "title": "Cited Paper",
            "citation_count": 42,
        }
        a = UnifiedArticle.from_core(data)
        assert a.citation_metrics is not None
        assert a.citation_metrics.citation_count == 42

    async def test_core_no_citation_count(self):
        data = {"core_id": 123, "title": "Uncited"}
        a = UnifiedArticle.from_core(data)
        assert a.citation_metrics is None

    async def test_core_oa_links_multiple(self):
        data = {
            "core_id": 123,
            "title": "OA Paper",
            "download_url": "https://dl.example.com/paper.pdf",
            "pdf_url": "https://pdf.example.com/paper.pdf",
            "reader_url": "https://reader.example.com/paper",
        }
        a = UnifiedArticle.from_core(data)
        assert len(a.oa_links) == 3

    async def test_core_arxiv_id(self):
        data = {
            "core_id": 123,
            "title": "ArXiv Paper",
            "arxiv_id": "2301.12345",
        }
        a = UnifiedArticle.from_core(data)
        assert a.arxiv_id == "2301.12345"


# ============================================================
# UnifiedArticle — merge_from
# ============================================================


class TestMergeFrom:
    async def test_fills_missing_identifiers(self):
        a = UnifiedArticle(title="T", primary_source="pubmed", pmid="12345")
        b = UnifiedArticle(title="T", primary_source="crossref", doi="10.1/x", pmc="PMC999")
        a.merge_from(b)
        assert a.doi == "10.1/x"
        assert a.pmc == "PMC999"

    async def test_can_skip_identifier_transfer(self):
        a = UnifiedArticle(title="T", primary_source="pubmed", year=2024)
        b = UnifiedArticle(title="T", primary_source="crossref", doi="10.1/x", pmid="12345")
        a.merge_from(b, merge_identifiers=False)
        assert a.doi is None
        assert a.pmid is None
        assert a.year == 2024

    async def test_does_not_overwrite_existing(self):
        a = UnifiedArticle(title="T", primary_source="pubmed", pmid="12345", doi="10.1/orig")
        b = UnifiedArticle(title="T", primary_source="crossref", doi="10.1/other")
        a.merge_from(b)
        assert a.doi == "10.1/orig"

    async def test_merges_authors_if_empty(self):
        a = UnifiedArticle(title="T", primary_source="pubmed")
        b = UnifiedArticle(title="T", primary_source="crossref", authors=[Author(full_name="Smith")])
        a.merge_from(b)
        assert len(a.authors) == 1

    async def test_keeps_existing_authors(self):
        a = UnifiedArticle(title="T", primary_source="pubmed", authors=[Author(full_name="Doe")])
        b = UnifiedArticle(title="T", primary_source="crossref", authors=[Author(full_name="Smith")])
        a.merge_from(b)
        assert len(a.authors) == 1
        assert a.authors[0].full_name == "Doe"

    async def test_merges_keywords(self):
        a = UnifiedArticle(title="T", primary_source="pubmed", keywords=["A"])
        b = UnifiedArticle(title="T", primary_source="crossref", keywords=["A", "B"])
        a.merge_from(b)
        assert set(a.keywords) == {"A", "B"}

    async def test_merges_oa_links_deduped(self):
        link = OpenAccessLink(url="https://x.com/1.pdf")
        a = UnifiedArticle(title="T", primary_source="p", oa_links=[link])
        b = UnifiedArticle(
            title="T",
            primary_source="p",
            oa_links=[link, OpenAccessLink(url="https://y.com/2.pdf")],
        )
        a.merge_from(b)
        assert len(a.oa_links) == 2

    async def test_merges_citation_metrics(self):
        a = UnifiedArticle(
            title="T",
            primary_source="p",
            citation_metrics=CitationMetrics(citation_count=10),
        )
        b = UnifiedArticle(
            title="T",
            primary_source="p",
            citation_metrics=CitationMetrics(citation_count=50, nih_percentile=80.0),
        )
        a.merge_from(b)
        assert a.citation_metrics.citation_count == 50  # Higher wins
        assert a.citation_metrics.nih_percentile == 80.0

    async def test_fills_citation_metrics_from_none(self):
        a = UnifiedArticle(title="T", primary_source="p")
        b = UnifiedArticle(
            title="T",
            primary_source="p",
            citation_metrics=CitationMetrics(citation_count=10),
        )
        a.merge_from(b)
        assert a.citation_metrics.citation_count == 10

    async def test_tracks_sources(self):
        a = UnifiedArticle(
            title="T",
            primary_source="pubmed",
            sources=[SourceMetadata(source="pubmed")],
        )
        b = UnifiedArticle(
            title="T",
            primary_source="crossref",
            sources=[SourceMetadata(source="crossref")],
        )
        a.merge_from(b)
        source_names = [s.source for s in a.sources]
        assert "pubmed" in source_names
        assert "crossref" in source_names

    async def test_updates_article_type(self):
        a = UnifiedArticle(title="T", primary_source="p", article_type=ArticleType.UNKNOWN)
        b = UnifiedArticle(title="T", primary_source="p", article_type=ArticleType.REVIEW)
        a.merge_from(b)
        assert a.article_type == ArticleType.REVIEW


# ============================================================
# UnifiedArticle — to_dict
# ============================================================


class TestToDict:
    async def test_basic_structure(self):
        a = UnifiedArticle(title="T", primary_source="pubmed", pmid="12345")
        d = a.to_dict()
        assert d["title"] == "T"
        assert d["identifiers"]["pmid"] == "12345"
        assert "open_access" in d

    async def test_with_citation_metrics(self):
        a = UnifiedArticle(
            title="T",
            primary_source="p",
            citation_metrics=CitationMetrics(citation_count=50),
        )
        d = a.to_dict()
        assert d["citation_metrics"]["citation_count"] == 50

    async def test_with_ranking_score(self):
        a = UnifiedArticle(title="T", primary_source="p")
        a.ranking_score = 0.85
        d = a.to_dict()
        assert d["_ranking_score"] == 0.85

    async def test_with_rank_percentile(self):
        a = UnifiedArticle(
            title="T",
            primary_source="p",
            rank_percentile=0.95,
            rank_percentile_source="final_result_order",
        )
        d = a.to_dict()
        assert d["rank_percentile"] == 0.95
        assert "similarity" not in d


# ============================================================
# UnifiedArticle — matches_identifier
# ============================================================


class TestMatchesIdentifier:
    async def test_doi_match(self):
        a = UnifiedArticle(title="T", primary_source="p", doi="10.1/x")
        b = UnifiedArticle(title="T", primary_source="p", doi="10.1/x")
        assert a.matches_identifier(b)

    async def test_doi_normalized(self):
        a = UnifiedArticle(title="T", primary_source="p", doi="10.1/X")
        b = UnifiedArticle(title="T", primary_source="p", doi="https://doi.org/10.1/x")
        assert a.matches_identifier(b)

    async def test_pmid_match(self):
        a = UnifiedArticle(title="T", primary_source="p", pmid="12345")
        b = UnifiedArticle(title="T", primary_source="p", pmid="12345")
        assert a.matches_identifier(b)

    async def test_no_match(self):
        a = UnifiedArticle(title="T1", primary_source="p")
        b = UnifiedArticle(title="T2", primary_source="p")
        assert a.matches_identifier(b) is False

    async def test_pmc_match(self):
        a = UnifiedArticle(title="T", primary_source="p", pmc="PMC123")
        b = UnifiedArticle(title="T", primary_source="p", pmc="123")
        assert a.matches_identifier(b)

    async def test_s2_match(self):
        a = UnifiedArticle(title="T", primary_source="p", s2_id="ABC123")
        b = UnifiedArticle(title="T", primary_source="p", s2_id="abc123")
        assert a.matches_identifier(b)
