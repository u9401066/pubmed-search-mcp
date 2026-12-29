"""Tests for FigureClient - multi-source figure extraction."""

from __future__ import annotations

import asyncio
import functools
import logging
import re
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import httpx
import pytest

from pubmed_search.application.fulltext.images import PAGE_REFUSED
from pubmed_search.domain.entities.figure import ArticleFigure, ArticleFiguresResult
from pubmed_search.infrastructure.sources import figure_client
from pubmed_search.infrastructure.sources.figure_client import (
    ALLOWED_IMAGE_DOMAINS,
    FigureClient,
    _normalize_pmcid,
    validate_image_url,
)
from tests.fixtures.pmc_html import PMC_CHALLENGE_PAGE
from tests.fixtures.pmc_live_shapes import (
    BIOC_FIGURES,
    EFETCH_ABSTRACT_COLLECTION,
    EFETCH_CONFERENCE_ABSTRACT,
    EFETCH_WITHHELD_CONFERENCE_ABSTRACT,
    EUROPE_PMC_CONVERTED,
    EUROPE_PMC_PDF_ONLY,
    pmc_oa_listing,
)


@pytest.fixture(autouse=True)
def ncbi_xml(monkeypatch: pytest.MonkeyPatch) -> AsyncMock:
    """What NCBI's own client gives for an article: nothing, unless a test says otherwise."""
    get_article_xml = AsyncMock(return_value=None)
    monkeypatch.setattr(figure_client, "get_ncbi_pmc_client", lambda: SimpleNamespace(get_article_xml=get_article_xml))
    return get_article_xml


async def _no_answer(*_args: object, **_kwargs: object) -> None:
    await asyncio.Event().wait()


def _file(content: bytes, kind: str = "image/jpeg") -> httpx.Response:
    return httpx.Response(200, content=content, headers={"content-type": kind})


# =========================================================================
# Sample fixtures
# =========================================================================

SAMPLE_JATS_XML = """\
<article>
  <front>
    <article-meta>
      <title-group>
        <article-title>Test Article With Figures</article-title>
      </title-group>
    </article-meta>
  </front>
  <body>
    <sec>
      <title>Introduction</title>
      <p>As shown in Figure 1, the results suggest...</p>
    </sec>
    <sec>
      <title>Results</title>
      <p>Figure 1 demonstrates the main finding. Figure 2 shows additional data.</p>
      <fig id="fig1">
        <label>Figure 1</label>
        <caption>
          <title>Main Findings</title>
          <p>This figure shows the primary results.</p>
        </caption>
        <graphic xmlns:xlink="http://www.w3.org/1999/xlink" xlink:href="article-fig1"/>
      </fig>
      <fig id="fig2">
        <label>Figure 2</label>
        <caption>
          <p>Secondary data analysis.</p>
        </caption>
        <graphic xmlns:xlink="http://www.w3.org/1999/xlink" xlink:href="article-fig2"/>
      </fig>
    </sec>
  </body>
</article>
"""

SAMPLE_JATS_XML_WITH_FIG_GROUP = """\
<article>
  <front>
    <article-meta>
      <title-group>
        <article-title>Article with Fig Group</article-title>
      </title-group>
    </article-meta>
  </front>
  <body>
    <sec>
      <title>Results</title>
      <fig-group id="fg1">
        <label>Figure 3</label>
        <caption><p>Multi-part figure</p></caption>
        <graphic xmlns:xlink="http://www.w3.org/1999/xlink" xlink:href="article-fg1"/>
        <fig id="fig3a">
          <label>Figure 3A</label>
          <caption><p>Part A</p></caption>
          <graphic xmlns:xlink="http://www.w3.org/1999/xlink" xlink:href="article-fig3a"/>
        </fig>
        <fig id="fig3b">
          <label>Figure 3B</label>
          <caption><p>Part B</p></caption>
          <graphic xmlns:xlink="http://www.w3.org/1999/xlink" xlink:href="article-fig3b"/>
        </fig>
      </fig-group>
    </sec>
  </body>
</article>
"""

SAMPLE_JATS_XML_WITH_TABLE = """\
<article>
  <front>
    <article-meta>
      <title-group><article-title>Table Article</article-title></title-group>
    </article-meta>
  </front>
  <body>
    <sec>
      <title>Results</title>
      <table-wrap id="tbl1">
        <label>Table 1</label>
        <caption><p>Summary statistics</p></caption>
        <graphic xmlns:xlink="http://www.w3.org/1999/xlink" xlink:href="table1-img"/>
      </table-wrap>
    </sec>
  </body>
</article>
"""

SAMPLE_BIOC_JSON = {
    "documents": [
        {
            "passages": [
                {
                    "infons": {"type": "fig_title_caption", "id": "fig_1"},
                    "text": "Figure 1. Main results of the study showing trends.",
                },
                {
                    "infons": {"section_type": "FIG", "id": "fig_2"},
                    "text": "Figure 2 Additional analysis panel.",
                },
                {
                    "infons": {"type": "paragraph"},
                    "text": "This is a regular paragraph, not a figure.",
                },
            ]
        }
    ]
}


# =========================================================================
# Test classes
# =========================================================================


class TestValidateImageUrl:
    """Tests for SSRF protection URL validation."""

    def test_valid_europepmc_url(self):
        assert validate_image_url("https://europepmc.org/articles/PMC123/bin/fig1.jpg")

    def test_valid_ncbi_cdn_url(self):
        assert validate_image_url("https://cdn.ncbi.nlm.nih.gov/pmc/blobs/xyz.jpg")

    def test_valid_pmc_url(self):
        assert validate_image_url("https://pmc.ncbi.nlm.nih.gov/articles/PMC123/")

    def test_reject_ftp_scheme(self):
        assert not validate_image_url("ftp://europepmc.org/fig.jpg")

    def test_reject_non_whitelisted_domain(self):
        assert not validate_image_url("https://evil.com/image.jpg")

    def test_reject_data_uri(self):
        assert not validate_image_url("data:image/png;base64,abc")

    def test_reject_empty_string(self):
        assert not validate_image_url("")

    def test_reject_malformed_url(self):
        assert not validate_image_url("not-a-url")

    def test_all_allowed_domains(self):
        for domain in ALLOWED_IMAGE_DOMAINS:
            assert validate_image_url(f"https://{domain}/test.jpg")


class TestNormalizePmcid:
    """Tests for PMCID normalization."""

    def test_already_prefixed(self):
        assert _normalize_pmcid("PMC12345") == "PMC12345"

    def test_numeric_only(self):
        assert _normalize_pmcid("12345") == "PMC12345"

    def test_lowercase_prefix(self):
        assert _normalize_pmcid("pmc12345") == "PMC12345"

    def test_strip_whitespace(self):
        assert _normalize_pmcid("  PMC12345  ") == "PMC12345"


class TestFigureClient:
    """Tests for FigureClient infrastructure layer."""

    @pytest.fixture
    def client(self):
        return FigureClient(timeout=10.0)

    # ----- JATS XML Parsing -----

    def test_parse_jats_figures_basic(self, client):
        figures, title = client._parse_jats_figures(SAMPLE_JATS_XML)
        assert title == "Test Article With Figures"
        assert figures is not None
        assert len(figures) == 2
        assert figures[0].label == "Figure 1"
        assert figures[0].caption_title == "Main Findings"
        assert figures[0].caption_text == "This figure shows the primary results."
        assert figures[0].graphic_href == "article-fig1"
        assert figures[1].label == "Figure 2"

    def test_parse_jats_figures_section_references(self, client):
        figures, _ = client._parse_jats_figures(SAMPLE_JATS_XML)
        assert figures is not None
        # Figure 1 is mentioned in Introduction and Results
        assert "Introduction" in figures[0].mentioned_in_sections
        assert "Results" in figures[0].mentioned_in_sections
        # Figure 2 is mentioned in Results only
        assert "Results" in figures[1].mentioned_in_sections

    def test_parse_jats_with_subfigures(self, client):
        figures, title = client._parse_jats_figures(
            SAMPLE_JATS_XML_WITH_FIG_GROUP,
            include_subfigures=True,
        )
        assert title == "Article with Fig Group"
        assert figures is not None
        # Should have individual figs (3A, 3B from within fig-group iter)
        # plus the fig-group itself with subfigures
        fig_group = [f for f in figures if f.subfigures]
        assert len(fig_group) >= 1

    def test_parse_jats_with_tables(self, client):
        figures, _ = client._parse_jats_figures(
            SAMPLE_JATS_XML_WITH_TABLE,
            include_tables=True,
        )
        assert figures is not None
        assert len(figures) >= 1
        assert figures[0].label == "Table 1"

    def test_parse_jats_invalid_xml(self, client):
        result = client._parse_jats_figures("not valid xml <><>")
        assert result == (None, None)

    def test_parse_failure_log_exposes_only_exception_type(self, client, caplog):
        malicious = "<article><secret>token=super-secret&query=private"

        with caplog.at_level(logging.WARNING):
            result = client._parse_jats_figures(malicious)

        assert result == (None, None)
        assert "token=super-secret" not in caplog.text
        assert "query=private" not in caplog.text
        assert "ParseError" in caplog.text

    def test_parse_jats_empty_article(self, client):
        xml = "<article><body><p>A short letter.</p></body></article>"
        assert client._parse_jats_figures(xml) == ([], None)

    @pytest.mark.parametrize(
        "xml", ["<article><body></body></article>", EUROPE_PMC_PDF_ONLY, EFETCH_WITHHELD_CONFERENCE_ABSTRACT]
    )
    def test_an_article_without_text_says_nothing_about_its_figures(self, client, xml):
        assert client._parse_jats_figures(xml) == (None, None)

    # ----- BioC JSON Parsing -----

    def test_parse_bioc_figures(self, client):
        figures = client._parse_bioc_figures(SAMPLE_BIOC_JSON)
        assert len(figures) == 2
        assert figures[0].label == "Figure 1"
        assert "results of the study" in figures[0].caption_title  # a fig_title_caption passage is the title
        assert figures[0].image_url is None  # no infons.file, so no image name
        assert figures[1].label == "Figure 2"
        assert figures[1].caption_text == "Additional analysis panel"

    def test_parse_bioc_groups_the_passages_of_one_figure(self, client):
        figures = client._parse_bioc_figures(BIOC_FIGURES[0])

        assert [(f.figure_id, f.label, f.caption_title, f.caption_text, f.graphic_href) for f in figures] == [
            (
                "f1",
                "Figure 1",
                "Chest Radiographs.",
                "Shown are chest radiographs from Patient 2.",
                "NEJMoa2001017_f1.jpg",
            ),
            (
                "F2",
                "Figure 2",
                None,
                "Forest plot for the incidence of hypotension. (a) Remimazolam decreased the risk.",
                "ejanet-41-738-g002.jpg",
            ),
            # The label is never derived from document order.
            ("sch1", "", None, "Synthesis route.", "scheme.jpg"),
        ]

    def test_parse_bioc_empty(self, client):
        assert client._parse_bioc_figures({}) == []
        assert client._parse_bioc_figures({"documents": []}) == []

    # ----- URL Resolution -----

    # ----- Full extraction flow -----

    async def test_get_article_figures_epmc_success(self, client):
        """Test full extraction using Europe PMC source."""
        with patch.object(client, "_make_request", new_callable=AsyncMock) as mock:
            mock.return_value = SAMPLE_JATS_XML
            result = await client.get_article_figures("PMC123")

            assert isinstance(result, ArticleFiguresResult)
            assert result.source == "europepmc"
            assert result.total_figures == 2
            assert len(result.pdf_links) == 2
            assert result.error is None

    async def test_get_article_figures_prefers_exact_html_image_urls(self, client):
        """Use HTML/CDN resolution so callers get real image URLs for web rendering."""

        def enrich(figures: list[ArticleFigure]) -> list[ArticleFigure]:
            figures[0].image_url = "https://cdn.ncbi.nlm.nih.gov/pmc/blobs/abc/article-fig1.jpg"
            figures[1].image_url = "https://cdn.ncbi.nlm.nih.gov/pmc/blobs/xyz/article-fig2.gif"
            return figures

        with (
            patch.object(client, "_fetch_epmc_xml", new_callable=AsyncMock) as mock_xml,
            patch.object(
                client,
                "resolve_image_urls_from_html",
                new_callable=AsyncMock,
            ) as mock_resolve,
        ):
            mock_xml.return_value = SAMPLE_JATS_XML
            mock_resolve.side_effect = lambda pmcid, figures: enrich(figures)

            result = await client.get_article_figures("PMC123")

            assert result.figures[0].image_url is not None
            assert "cdn.ncbi.nlm.nih.gov" in result.figures[0].image_url
            assert result.figures[1].image_url is not None
            assert result.figures[1].image_url.endswith(".gif")
            mock_resolve.assert_awaited_once()

    async def test_get_article_figures_fallback_to_efetch(self, client, ncbi_xml):
        """NCBI is asked through its own client, which has the key and the budget of that host."""
        ncbi_xml.return_value = SAMPLE_JATS_XML

        with patch.object(client, "_make_request", side_effect=ConnectionError("EPMC down")):
            result = await client.get_article_figures("PMC123")

        ncbi_xml.assert_awaited_once_with("PMC123")
        assert result.source == "pmc_efetch"
        assert result.total_figures == 2

    async def test_get_article_figures_fallback_to_bioc(self, client):
        """Test fallback to BioC JSON when both XML sources fail."""
        call_count = 0

        async def side_effect(url, **kwargs):
            nonlocal call_count
            call_count += 1
            if "europepmc" in url or "efetch" in url:
                raise ConnectionError("Down")
            return SAMPLE_BIOC_JSON

        with patch.object(client, "_make_request", side_effect=side_effect):
            result = await client.get_article_figures("PMC123")

            assert result.source == "bioc"
            assert result.total_figures == 2

    async def test_get_article_figures_all_fail(self, client):
        """Test error when all sources fail."""
        with patch.object(
            client,
            "_make_request",
            new_callable=AsyncMock,
            side_effect=ConnectionError("All down"),
        ):
            result = await client.get_article_figures("PMC123")

            assert result.error == "source_unavailable"
            assert result.error_detail is not None

    async def test_a_slow_source_is_not_waited_for_and_is_named(self, client, monkeypatch, ncbi_xml):
        """Europe PMC took over 60 s for PMC11146180, while NCBI had the same figures at once."""
        monkeypatch.setattr(figure_client, "_HEDGE_SECONDS", 0.01)
        ncbi_xml.return_value = SAMPLE_JATS_XML

        async def answer(url, **kwargs):
            if "europepmc" in url:
                await asyncio.Event().wait()

        with patch.object(client, "_make_request", side_effect=answer):
            result = await client.get_article_figures("PMC123")

        assert (result.source, result.total_figures) == ("pmc_efetch", 2)
        assert result.notes[0] == "not waited for: Europe PMC"

    async def test_captions_are_returned_when_the_image_lookup_does_not_answer(self, monkeypatch):
        monkeypatch.setattr(figure_client, "_IMAGE_LOOKUP_SECONDS", 0.05)

        async def answer(url, **kwargs):
            if "europepmc" not in url:
                await asyncio.Event().wait()
            return SAMPLE_JATS_XML

        client = FigureClient()
        with patch.object(client, "_make_request", side_effect=answer):
            result = await client.get_article_figures("PMC123")

        assert [figure.label for figure in result.figures] == ["Figure 1", "Figure 2"]
        # An address made from the file name was answered with 403, so none is given.
        assert [(figure.image_url, figure.graphic_href) for figure in result.figures] == [
            (None, "article-fig1"),
            (None, "article-fig2"),
        ]
        assert "the lookup did not finish; retry" in result.notes[0]

    async def test_a_failed_image_lookup_is_said(self, client):
        async def answer(url, **kwargs):
            if "europepmc" in url:
                return SAMPLE_JATS_XML
            raise ConnectionError

        with patch.object(client, "_make_request", side_effect=answer):
            result = await client.get_article_figures("PMC123")
        assert result.notes == [
            "some image addresses are missing: the lookup did not finish; retry, "
            "or see https://pmc.ncbi.nlm.nih.gov/articles/PMC123/",
        ]

    async def test_a_host_that_does_not_answer_holds_back_no_other(self, monkeypatch, ncbi_xml):
        """Three lists of figures at once took over 30 s while Europe PMC stalled: it held every slot."""
        monkeypatch.setattr(figure_client, "_HEDGE_SECONDS", 0.05)
        client = FigureClient(deadline_seconds=20)
        ncbi_xml.return_value = SAMPLE_JATS_XML

        async def execute(url, **kwargs):
            if "europepmc" in url:
                await asyncio.Event().wait()
            return httpx.Response(200, text="<ListBucketResult/>", request=httpx.Request("GET", url))

        monkeypatch.setattr(client, "_execute_request", execute)
        results = await asyncio.wait_for(
            asyncio.gather(*(client.get_article_figures(f"PMC{number}") for number in range(1, 5))), 10
        )
        assert [result.source for result in results] == ["pmc_efetch"] * 4

    async def test_an_article_that_was_read_is_not_fetched_again_for_its_figures(self, client):
        with patch.object(client, "_make_request", new_callable=AsyncMock, return_value=None) as request:
            result = await client.get_article_figures("PMC123", xml=SAMPLE_JATS_XML)
        assert (result.source, result.total_figures) == ("article_xml", 2)
        assert not [call for call in request.await_args_list if "XML" in call.args[0] or "efetch" in call.args[0]]

    async def test_nothing_known_at_the_deadline_names_every_slow_source(self, monkeypatch, ncbi_xml):
        monkeypatch.setattr(figure_client, "_HEDGE_SECONDS", 0.01)
        client = FigureClient(deadline_seconds=0.3)
        ncbi_xml.side_effect = _no_answer

        with patch.object(client, "_make_request", side_effect=_no_answer):
            result = await client.get_article_figures("PMC123")

        assert result.error == "source_unavailable"
        assert result.error_detail == "not waited for: Europe PMC, NCBI PMC"

    async def test_front_matter_without_a_body_is_not_an_article_without_figures(self, client):
        front = "<article><front><article-meta><title-group><article-title>T</article-title></title-group></article-meta></front></article>"

        with patch.object(client, "_make_request", new_callable=AsyncMock, return_value=front):
            result = await client.get_article_figures("PMC123")

        assert result.error == "source_unavailable"

    async def test_every_image_of_a_figure_is_listed(self, client):
        """PMC7245049 Figure 2 is one <fig> with two <graphic>s."""
        xml = (
            '<article xmlns:xlink="http://www.w3.org/1999/xlink"><body><fig id="dyz099-F2"><label>Figure 2.</label>'
            '<caption><p>Forest plot.</p></caption><graphic xlink:href="dyz099f2a.jpg"/>'
            '<graphic xlink:href="dyz099f2b.jpg"/></fig></body></article>'
        )
        listing = pmc_oa_listing("PMC123.", "PMC123.1/dyz099f2a.jpg", "PMC123.1/dyz099f2b.jpg")

        async def answer(url, **kwargs):
            return listing if "s3.amazonaws.com" in url else xml

        with patch.object(client, "_make_request", side_effect=answer):
            (figure,) = (await client.get_article_figures("PMC123")).figures

        base = "https://pmc-oa-opendata.s3.amazonaws.com/PMC123.1/"
        assert figure.image_url == f"{base}dyz099f2a.jpg"
        assert [(part.label, part.image_url) for part in figure.subfigures] == [
            ("Figure 2. (image 2)", f"{base}dyz099f2b.jpg")
        ]

    async def test_source_exception_log_does_not_expose_upstream_details(self, client, caplog):
        with (
            patch.object(
                client,
                "_fetch_epmc_xml",
                new_callable=AsyncMock,
                side_effect=RuntimeError("https://upstream.example/path?api_key=super-secret body=private"),
            ),
            patch.object(client, "_fetch_pmc_efetch_xml", new_callable=AsyncMock, return_value=None),
            patch.object(client, "_fetch_bioc_figures", new_callable=AsyncMock, return_value=[]),
            caplog.at_level(logging.WARNING),
        ):
            result = await client.get_article_figures("PMC123")

        assert result.error == "source_unavailable"
        assert "super-secret" not in caplog.text
        assert "upstream.example" not in caplog.text
        assert "body=private" not in caplog.text
        assert "RuntimeError" in caplog.text

    async def test_get_article_figures_normalizes_pmcid(self, client):
        """Test that numeric PMCIDs are normalized."""
        with patch.object(client, "_make_request", new_callable=AsyncMock) as mock:
            mock.return_value = SAMPLE_JATS_XML
            result = await client.get_article_figures("12345")

            assert result.pmcid == "PMC12345"

    # ----- HTML scraping fallback -----

    async def test_resolve_image_urls_from_html(self, client):
        """Test HTML scraping for CDN URLs."""
        html = """
        <html><body>
        <img src="https://cdn.ncbi.nlm.nih.gov/pmc/blobs/abc/article-fig1.jpg" alt="Fig 1"/>
        <img src="https://cdn.ncbi.nlm.nih.gov/pmc/blobs/xyz/article-fig2.gif" alt="Fig 2"/>
        </body></html>
        """
        figures = [
            ArticleFigure(figure_id="f1", label="Figure 1", graphic_href="article-fig1"),
            ArticleFigure(figure_id="f2", label="Figure 2", graphic_href="article-fig2"),
        ]

        with patch.object(client, "_make_request", new_callable=AsyncMock, return_value=html):
            assert await client.resolve_image_urls_from_html("PMC123", figures) is True

            assert "cdn.ncbi.nlm.nih.gov" in figures[0].image_url
            assert figures[1].image_url is not None

    async def test_resolve_image_urls_from_html_failure(self, client, caplog):
        """Test HTML scraping gracefully handles failure."""
        figures = [ArticleFigure(figure_id="f1", label="Fig 1", graphic_href="x")]

        with patch.object(
            client,
            "_make_request",
            new_callable=AsyncMock,
            side_effect=ConnectionError("password=super-secret https://private.example/path"),
        ):
            with caplog.at_level(logging.WARNING):
                assert await client.resolve_image_urls_from_html("PMC123", figures) is False
            assert figures[0].image_url is None
            assert "super-secret" not in caplog.text
            assert "private.example" not in caplog.text
            assert "ConnectionError" in caplog.text

    @pytest.mark.parametrize("on_page", [True, False])
    async def test_the_page_is_asked_for_an_image_only_when_one_article_is_read(self, client, on_page):
        """PMC1435778: no file in the Open Access bucket, both images on the PMC page."""
        page = '<img src="https://cdn.ncbi.nlm.nih.gov/pmc/blobs/54fb/1468452/d07a/pmed.0030158.g001.jpg" alt=""/>'

        async def answer(url, **kwargs):
            return page if url.startswith("https://pmc.ncbi.nlm.nih.gov/") else "<ListBucketResult/>"

        with patch.object(client, "_make_request", side_effect=answer):
            found = await client.image_urls("PMC1435778", ["pmed.0030158.g001"], on_page=on_page)

        assert list(found) == ["pmed.0030158.g001"] and bool(found["pmed.0030158.g001"]) is on_page

    async def test_other_files_are_looked_up_in_the_listing_only(self, client):
        key = "PMC1435778.1/pmed.0030158.sd001.doc"
        listing = f"<ListBucketResult><Contents><Key>{key}</Key></Contents></ListBucketResult>"

        with patch.object(client, "_make_request", AsyncMock(return_value=listing)) as request:
            others = ["pmed.0030158.sd001.doc", "pmed.0030158.sd002.doc"]
            found = await client.image_urls("PMC1435778", [], others=others, on_page=True)

        assert found == {others[0]: f"https://pmc-oa-opendata.s3.amazonaws.com/{key}", others[1]: None}
        assert not [call for call in request.await_args_list if "pmc.ncbi.nlm.nih.gov" in call.args[0]]

    async def test_a_file_of_which_nothing_is_known_is_not_said_to_be_missing(self, client):
        async def answer(url, **kwargs):
            raise ConnectionError

        with patch.object(client, "_make_request", side_effect=answer):
            assert await client.image_urls("PMC1435778", ["pmed.0030158.g001"], on_page=True) == {}

    async def test_a_slow_page_does_not_take_back_what_was_found(self, client, monkeypatch):
        monkeypatch.setattr("pubmed_search.infrastructure.sources.figure_client._CAPTION_IMAGE_SECONDS", 0.05)

        async def from_storage(pmcid, figures):
            figures[0].image_url = "https://pmc-oa-opendata.s3.amazonaws.com/PMC1.1/a.jpg"

        async def page(pmcid, figures):
            await asyncio.sleep(5)

        monkeypatch.setattr(client, "_resolve_image_urls_from_oa_storage", from_storage)
        monkeypatch.setattr(client, "resolve_image_urls_from_html", page)
        assert list(await client.image_urls("PMC1", ["a", "b"], on_page=True)) == ["a"]

    async def test_the_figures_of_a_conference_abstract_are_listed(self, client):
        figures, title = client._parse_jats_figures(EFETCH_CONFERENCE_ABSTRACT)
        assert [figure.graphic_href for figure in figures] == ["ofad500_2179_f1.jpg"]
        assert title.startswith("2179.")

    @pytest.mark.parametrize(
        "xml", [re.sub(r"<fig .*?</fig>", "", EFETCH_CONFERENCE_ABSTRACT, flags=re.DOTALL), EFETCH_ABSTRACT_COLLECTION]
    )
    async def test_a_conference_abstract_that_was_read_and_has_no_figure_has_none(self, client, xml):
        assert "<fig" not in xml
        with patch.object(client, "_make_request", return_value=xml):
            result = await client.get_article_figures("PMC10678386")
        assert (result.total_figures, result.error) == (0, None)

    # ----- Exact image URLs, today's provider shapes -----

    async def test_converted_xml_names_exact_cdn_files_without_a_page_read(self, client):
        requested: list[str] = []

        async def answer(url, **kwargs):
            requested.append(url)
            return EUROPE_PMC_CONVERTED

        with patch.object(client, "_make_request", side_effect=answer):
            result = await client.get_article_figures("PMC11377052")

        assert [f.image_url for f in result.figures] == [
            "https://cdn.ncbi.nlm.nih.gov/pmc/blobs/596b/11377052/6718411b0916/ejanet-41-738-g001.jpg",
            "https://cdn.ncbi.nlm.nih.gov/pmc/blobs/596b/11377052/f5e036221092/ejanet-41-738-g002.jpg",
        ]
        assert result.notes == []
        assert result.figures[1].caption_text.endswith(
            "(a) Remimazolam significantly decreased the risk of postinduction hypotension."
        )
        assert len(requested) == 1

    async def test_bot_challenge_page_falls_through_to_the_open_access_listing(self, client):
        listing = pmc_oa_listing("PMC123.", "PMC123.1/article-fig1.jpg", "PMC123.2/article-fig1.jpg")

        async def answer(url, **kwargs):
            if "s3.amazonaws.com" in url:
                assert url == "https://pmc-oa-opendata.s3.amazonaws.com/?list-type=2&prefix=PMC123."
                return listing
            return PMC_CHALLENGE_PAGE if "pmc.ncbi.nlm.nih.gov" in url else SAMPLE_JATS_XML

        with patch.object(client, "_make_request", side_effect=answer):
            result = await client.get_article_figures("PMC123")

        exact, unknown = result.figures
        assert exact.image_url == "https://pmc-oa-opendata.s3.amazonaws.com/PMC123.2/article-fig1.jpg"
        assert (unknown.image_url, unknown.graphic_href) == (None, "article-fig2")
        (note,) = result.notes
        assert "browser check; ask again in a few minutes, or open https://pmc" in note and "retry" not in note

    async def test_a_browser_check_is_told_from_a_missing_file_and_from_a_failed_lookup(self, client):
        """Six requests for the page of an author manuscript within a minute: four checks, then the page."""
        listing = pmc_oa_listing("PMC123.", "PMC123.1/a.jpg")

        async def answer(url, **kwargs):
            return listing if "s3.amazonaws.com" in url else PMC_CHALLENGE_PAGE

        with patch.object(client, "_make_request", side_effect=answer):
            found = await client.image_urls("PMC123", ["a", "b"], on_page=True)
        assert found == {"a": "https://pmc-oa-opendata.s3.amazonaws.com/PMC123.1/a.jpg", "b": PAGE_REFUSED}

    async def test_bioc_fallback_resolves_its_file_names(self, client):
        listing = pmc_oa_listing("PMC7092803.", "PMC7092803.1/NEJMoa2001017_f1.jpg")

        async def answer(url, **kwargs):
            if "BioC_json" in url:
                return BIOC_FIGURES
            if "s3.amazonaws.com" in url:
                return listing
            raise ConnectionError("Down")

        with patch.object(client, "_make_request", side_effect=answer):
            result = await client.get_article_figures("PMC7092803")

        assert result.source == "bioc"
        assert result.total_figures == 3
        assert result.figures[0].image_url == (
            "https://pmc-oa-opendata.s3.amazonaws.com/PMC7092803.1/NEJMoa2001017_f1.jpg"
        )
        assert [f.image_url for f in result.figures[1:]] == [None, None]

    # ----- Singleton -----

    def test_get_figure_client_singleton(self):
        from pubmed_search.infrastructure.sources.figure_client import (
            get_figure_client,
        )

        c1 = get_figure_client()
        c2 = get_figure_client()
        assert c1 is c2

    # ----- 404 handling -----

    def test_handle_expected_status_404(self, client):
        """Test 404 is treated as expected (not_found)."""

        class FakeResp:
            status_code = 404

        result = client._handle_expected_status(FakeResp(), "http://example.com")
        assert result == {"error": "not_found"}


async def test_namespaced_figures_preserve_inline_text_anonymous_rows_and_real_extensions():
    client = FigureClient()
    xml = """<article xmlns="urn:jats" xmlns:xlink="http://www.w3.org/1999/xlink"><front><article-title>A <italic>new</italic> result</article-title></front><body>
    <fig><caption><p>A <bold>complete</bold> caption</p></caption><graphic xlink:href="one.png"/></fig>
    <fig><caption><p>Second caption</p></caption><graphic xlink:href="two"/></fig></body></article>"""
    figures, title = client._parse_jats_figures(xml)
    assert title == "A new result"
    assert figures is not None and len(figures) == 2
    assert figures[0].caption_text == "A complete caption"
    assert (figures[0].graphic_href, figures[0].image_url) == ("one.png", None)


async def test_bioc_fallback_accepts_official_collection_array():
    client = FigureClient()
    from unittest.mock import AsyncMock, patch

    payload = [
        {"documents": [{"passages": [{"infons": {"section_type": "FIG", "id": "f1"}, "text": "Figure 1. Caption"}]}]}
    ]
    with patch.object(client, "_make_request", new_callable=AsyncMock, return_value=payload):
        figures = await client._fetch_bioc_figures("PMC123")
    assert len(figures) == 1
    assert figures[0].caption_text == "Caption"


def test_figure_context_uses_exact_references_without_counting_captions() -> None:
    from defusedxml.ElementTree import fromstring

    client = FigureClient()
    body = fromstring("""<body><sec><title>Results</title>
      <p>Figure 10 reports the result; <xref ref-type="fig" rid="f2">panel B</xref> confirms it.</p>
      <fig id="f1"><label>Figure 1</label><caption><p>Figure 1 description.</p></caption></fig>
      <sec><title>Detail</title><p>Figure 1 is discussed here.</p></sec>
    </sec></body>""")
    figures = [
        ArticleFigure(figure_id="f1", label="Figure 1", caption_text=""),
        ArticleFigure(figure_id="f2", label="Figure 2", caption_text=""),
        ArticleFigure(figure_id="f10", label="Figure 10", caption_text=""),
    ]
    client._resolve_figure_references(figures, body)
    assert [figure.mentioned_in_sections for figure in figures] == [["Detail"], ["Results"], ["Results"]]


@pytest.mark.parametrize(
    ("url", "answer", "problem"),
    [
        (
            "https://pmc-oa-opendata.s3.amazonaws.com/PMC1.1/a.jpg",
            httpx.Response(200, content=b"x" * 50),
            "unknown type",
        ),
        ("https://pmc-oa-opendata.s3.amazonaws.com/PMC1.1/a.jpg", _file(b"x" * 101), "larger than"),
        ("https://cdn.ncbi.nlm.nih.gov/pmc/blobs/a.jpg", _file(b"<html>", "text/html"), "text/html, no image"),
        ("https://cdn.ncbi.nlm.nih.gov/pmc/blobs/a.jpg", httpx.Response(404), "HTTP 404"),
        (
            "https://cdn.ncbi.nlm.nih.gov/pmc/blobs/a.jpg",
            httpx.Response(302, headers={"location": "https://elsewhere.example/a.jpg"}),
            "no answer",
        ),
        ("https://elsewhere.example/a.jpg", _file(b"image"), "not among the files of NCBI"),
        ("http://127.0.0.1/a.jpg", _file(b"image"), "not among the files of NCBI"),
        ("https://cdn.ncbi.nlm.nih.gov/pmc/blobs/a.jpg", _file(b"image"), None),
    ],
)
async def test_an_image_is_read_from_the_two_places_of_ncbi_only(
    monkeypatch: pytest.MonkeyPatch, url: str, answer: httpx.Response, problem: str | None
) -> None:
    from pubmed_search.infrastructure.http import safe_outbound
    from pubmed_search.shared.exceptions import PublicRequestError

    async def public(_host: str, _port: int) -> list[str]:
        return ["93.184.216.34"]

    fetch = functools.partial(
        safe_outbound.fetch_public_url,
        resolver=public,
        client=httpx.AsyncClient(transport=httpx.MockTransport(lambda _request: answer)),
    )
    monkeypatch.setattr("pubmed_search.infrastructure.sources.figure_client.fetch_public_url", fetch)
    if problem is None:
        assert await FigureClient().read_image(url, 100) == b"image"
    else:
        with pytest.raises(PublicRequestError, match=problem):
            await FigureClient().read_image(url, 100)


def test_an_image_without_a_figure_is_among_the_figures() -> None:
    """PMC5829663: the corrected figure is a bare <graphic> in the body."""
    xml = (
        '<article article-type="correction" xmlns:xlink="http://www.w3.org/1999/xlink"><body>'
        '<p>The corrected figure 2 is shown below:</p><graphic xlink:href="corr1f01.jpg"/></body></article>'
    )
    figures, _ = FigureClient()._parse_jats_figures(xml)
    assert figures is not None
    assert [(figure.label, figure.graphic_href) for figure in figures] == [("Image corr1f01.jpg", "corr1f01.jpg")]
