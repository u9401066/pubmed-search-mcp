"""Reading a PDF: what it gives, why it gives nothing, and that it stays inside its limits."""

from __future__ import annotations

import sys
import time
from typing import TYPE_CHECKING, Any
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest

from pubmed_search.application.fulltext.coverage import (
    PDF_NOT_READABLE,
    PDF_PREVIEW,
    PDF_READER_MISSING,
    PDF_TOO_SLOW,
    PDF_WITHOUT_TEXT,
    PdfTextError,
)
from pubmed_search.infrastructure.sources import fulltext_extract, pdf_reader
from pubmed_search.infrastructure.sources.fulltext_download import (
    DownloadResult,
    FulltextDownloader,
    PDFLink,
    PDFLinkDiscoveryResult,
    PDFSource,
)
from pubmed_search.infrastructure.sources.fulltext_extract import FulltextExtractPhase, is_text_of_article
from tests.fixtures.small_pdf import line, small_pdf

if TYPE_CHECKING:
    import subprocess

ONE_LINE = small_pdf(line(72, 720, "Delirium fell in the treated group."))


async def test_the_text_of_a_pdf_is_read() -> None:
    assert await FulltextExtractPhase().extract_pdf_text(ONE_LINE) == "Delirium fell in the treated group."


async def test_columns_are_not_mixed_and_wrapped_lines_make_one_paragraph() -> None:
    left = ["Delirium fell in the group that was", "given the drug before the operation."]
    right = ["Nausea was as common in both groups", "and no patient left the trial early."]
    drawn = b"".join(
        line(x, 700 - 12 * row, text) for row in range(2) for x, text in ((60, left[row]), (330, right[row]))
    )
    text = await FulltextExtractPhase().extract_pdf_text(small_pdf(drawn))
    assert text == f"{' '.join(left)}\n\n{' '.join(right)}"


async def test_a_scan_a_damaged_pdf_and_a_missing_reader_are_told_apart(monkeypatch: pytest.MonkeyPatch) -> None:
    """All three were reported as "no text in the PDF"."""
    phase = FulltextExtractPhase()
    assert await phase.extract_pdf_text(small_pdf()) is None
    with pytest.raises(PdfTextError, match=PDF_NOT_READABLE):
        await phase.extract_pdf_text(b"%PDF-1.7\nnothing that follows")
    # A standard installation: neither PyMuPDF nor pdfplumber can be imported.
    monkeypatch.setattr(sys, "path", [item for item in sys.path if "site-packages" not in item])
    with pytest.raises(PdfTextError, match=PDF_READER_MISSING):
        await phase.extract_pdf_text(ONE_LINE)


async def test_a_pdf_that_takes_too_long_is_given_up_and_its_process_ended(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Any
) -> None:
    hanging = tmp_path / "reader.py"
    hanging.write_text("import time\ntime.sleep(60)\n")
    monkeypatch.setattr(pdf_reader, "__file__", str(hanging))
    started: list[subprocess.Popen[bytes]] = []
    start = fulltext_extract._start_reader
    monkeypatch.setattr(fulltext_extract, "_start_reader", lambda seconds: started.append(start(seconds)) or started[0])
    before = time.monotonic()
    with pytest.raises(PdfTextError, match=PDF_TOO_SLOW):
        await FulltextExtractPhase().extract_pdf_text(ONE_LINE, timeout=0.5)
    assert time.monotonic() - before < 10
    assert started[0].wait(timeout=10) != 0


@pytest.mark.parametrize(
    ("extracted", "reason"),
    [
        (AsyncMock(return_value=None), PDF_WITHOUT_TEXT),
        (AsyncMock(side_effect=PdfTextError(PDF_READER_MISSING)), PDF_READER_MISSING),
        (AsyncMock(side_effect=PdfTextError(PDF_TOO_SLOW)), PDF_TOO_SLOW),
    ],
)
async def test_the_download_names_the_reason_for_each_link(extracted: AsyncMock, reason: str) -> None:
    downloader = FulltextDownloader()
    link = PDFLink(url="https://a.example/a.pdf", source=PDFSource.CORE, access_type="open_access", is_direct_pdf=True)
    downloader.get_pdf_links = AsyncMock(
        return_value=PDFLinkDiscoveryResult(links=(link,), attempted_sources=("core",), completed_sources=("core",))
    )
    done = DownloadResult(success=True, content=ONE_LINE, content_type="application/pdf", source=link.source)
    downloader._download_candidate = AsyncMock(return_value=done)
    downloader._extract_phase = MagicMock(extract_pdf_text=extracted)
    result = await downloader.get_fulltext(doi="10.1234/x", strategy="extract_text")
    assert result.failed_links == [(link.url, reason)] and not result.text_content


TITLE = "Effect of ginger on nausea in patients after gynecological surgery"
#: The links of 10.26355/eurrev_202112_27653 and of an article at the Ovid site, in their order there.
CERTIFICATE, GUIDELINES, REPORT = "/Certificato_ISO_9001.pdf", "/permissions.pdf", "https://who.example/sitrep.pdf"
SUPPLEMENT, ARTICLE = "/uploads/8019-supplement.pdf", "/uploads/8019-8022.pdf"


@pytest.mark.parametrize(
    ("links", "metadata", "text", "reason"),
    [
        ((CERTIFICATE, GUIDELINES, REPORT, ARTICLE), "", TITLE, None),
        ((SUPPLEMENT, ARTICLE), "", TITLE, None),
        ((GUIDELINES, REPORT), "", None, "Received HTML instead of PDF (landing page with no direct PDF link)"),
        ((CERTIFICATE, GUIDELINES), "", None, PDF_WITHOUT_TEXT),
        # What the page itself names as the PDF of its article needs no such proof.
        (
            (),
            f'<meta name="citation_pdf_url" content="{GUIDELINES}">',
            "Ginger Journal: Author Permission Guidelines",
            None,
        ),
    ],
)
async def test_a_pdf_found_on_a_page_counts_only_when_it_is_the_article(
    links: tuple[str, ...], metadata: str, text: str | None, reason: str | None
) -> None:
    """The first PDF of a page was read as the article: a certificate, or instructions for authors."""
    pages = {
        CERTIFICATE: small_pdf(),
        GUIDELINES: small_pdf(line(72, 720, "Ginger Journal: Author Permission Guidelines")),
        "/sitrep.pdf": small_pdf(line(72, 720, "Report on nausea in patients after surgery of any kind")),
        SUPPLEMENT: small_pdf(line(72, 720, f"Supplement to: {TITLE}")),
        ARTICLE: small_pdf(line(72, 720, TITLE.upper())),
    }
    anchors = "".join(f'<a href="{href}">PDF</a>' for href in links)
    html = f"<html><head>{metadata}<title>Ginger Journal</title></head><h1><b>{TITLE}</b></h1>{anchors}</html>"

    def handler(request: httpx.Request) -> httpx.Response:
        found = pages.get(request.url.path)
        kind = "application/pdf" if found else "text/html"
        return httpx.Response(200, headers={"Content-Type": kind}, content=found or html.encode())

    downloader = FulltextDownloader()
    link = PDFLink(url="https://a.example/article", source=PDFSource.CORE, access_type="unknown", is_direct_pdf=False)
    found = PDFLinkDiscoveryResult(links=(link,), attempted_sources=("core",), completed_sources=("core",))
    downloader.get_pdf_links = AsyncMock(return_value=found)
    downloader._fetch_phase._address_resolver = AsyncMock(return_value=("93.184.216.34",))
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        downloader._fetch_phase._get_client = AsyncMock(return_value=client)
        result = await downloader.get_fulltext(doi="10.1234/x", strategy="extract_text")
    assert (result.text_content or "").casefold() == (text or "").casefold()
    assert [why for _, why in result.failed_links] == ([reason] if reason else [])


@pytest.mark.parametrize(
    ("address", "metadata", "pages", "reason"),
    [
        # The page of 10.3171/2017.8.JNS17749 names a file with two pages of its twelve.
        ("/previewpdf/view/journals/j-neurosurg/130/2/article-p589.xml", (589, 600), 2, PDF_PREVIEW),
        ("/pdf/article-p589.pdf", (589, 600), 2, PDF_PREVIEW),
        ("/pdf/article-p589.pdf", (589, 590), 2, None),
        # A repository may put a page of its own before the article.
        ("/pdf/article-p589.pdf", (589, 589), 2, None),
        ("/pdf/article-p589.pdf", (589, 90), 2, None),
        ("/pdf/article-p589.pdf", ("e589", "e600"), 2, None),
    ],
)
async def test_the_first_pages_of_an_article_are_not_the_article(
    address: str, metadata: Any, pages: int, reason: str | None
) -> None:
    """The preview was returned as the full text, although it stops in the middle of a sentence."""
    first, last = metadata or ("", "")
    html = (
        f'<html><meta name="citation_pdf_url" content="{address}"><meta name="citation_firstpage" content="{first}">'
        f'<meta name="citation_lastpage" content="{last}"><h1>{TITLE}</h1></html>'
    )
    pdf = small_pdf(line(72, 720, TITLE), pages)

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=pdf if request.url.path == address else html.encode())

    downloader = FulltextDownloader()
    link = PDFLink(url="https://a.example/article", source=PDFSource.CORE, access_type="unknown", is_direct_pdf=False)
    found = PDFLinkDiscoveryResult(links=(link,), attempted_sources=("core",), completed_sources=("core",))
    downloader.get_pdf_links = AsyncMock(return_value=found)
    downloader._fetch_phase._address_resolver = AsyncMock(return_value=("93.184.216.34",))
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        downloader._fetch_phase._get_client = AsyncMock(return_value=client)
        result = await downloader.get_fulltext(doi="10.1234/x", strategy="extract_text")
    assert bool(result.text_content) is (reason is None)
    assert [why for _, why in result.failed_links] == ([reason] if reason else [])


JNS_PREVIEW = "/previewpdf/view/journals/j-neurosurg/100/3/article-p407.xml"


@pytest.mark.parametrize("listed", ["file", "page"])
@pytest.mark.parametrize(
    ("address", "work", "pages", "reason"),
    [
        # Unpaywall lists the preview of 10.3171/jns.2004.100.3.0407 as its open copy.
        (JNS_PREVIEW, {"pages": "407-413"}, 2, PDF_PREVIEW),
        (JNS_PREVIEW, None, 2, None),
        # The files of PubMed 26784003, 17637153 and 27195768 are whole articles.
        ("/ws/files/20172958/Worth_a_quick_look_Initial_scene_previews.pdf", {"pages": "982-994"}, 13, None),
        ("/core/S1481803500006114a.pdf/third-residents-workshop-preview-div.pdf", {"pages": "300"}, 1, None),
        ("/preview/789241/Preview%20Search%20Manuscript%20Final.pdf", {"pages": "80-83"}, 5, None),
    ],
)
async def test_the_word_preview_in_an_address_proves_nothing(
    monkeypatch: pytest.MonkeyPatch, address: str, work: Any, pages: int, reason: str | None, listed: str
) -> None:
    """Whole articles were refused unread, because file names hold the title of the article."""
    pdf = small_pdf(line(72, 720, TITLE), pages)
    html = f'<html><meta name="citation_pdf_url" content="{address}"><h1>{TITLE}</h1></html>'

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=html.encode() if request.url.path == "/article" else pdf)

    client = MagicMock(get_work=AsyncMock(return_value=work))
    monkeypatch.setattr("pubmed_search.infrastructure.sources.get_openalex_client", lambda: client)
    downloader = FulltextDownloader()
    path = address if listed == "file" else "/article"
    link = PDFLink(f"https://a.example{path}", PDFSource.CORE, "open_access", is_direct_pdf=listed == "file")
    found = PDFLinkDiscoveryResult(links=(link,), attempted_sources=("core",), completed_sources=("core",))
    downloader.get_pdf_links = AsyncMock(return_value=found)
    downloader._fetch_phase._address_resolver = AsyncMock(return_value=("93.184.216.34",))
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as transport:
        downloader._fetch_phase._get_client = AsyncMock(return_value=transport)
        result = await downloader.get_fulltext(doi="10.1234/x", strategy="extract_text")
    assert bool(result.text_content) is (reason is None)
    assert [why for _, why in result.failed_links] == ([reason] if reason else [])


def test_the_doi_or_the_title_names_the_article() -> None:
    title = "Detection of 2019 novel coronavirus (2019-nCoV) by real-time RT-PCR"
    report = "Novel coronavirus (2019-nCoV): detection of cases by laboratories, situation report 1"
    assert is_text_of_article(f"Research\n\n{title}\n\nVictor M", titles=[title], doi=None)
    assert is_text_of_article("doi.org/10.1234/ X.5", titles=[], doi="10.1234/x.5")
    assert not is_text_of_article(report, titles=[title, "Eurosurveillance"], doi="10.1234/x.5")
    assert not is_text_of_article("The Ginger Journal: instructions", titles=["Ginger Journal"], doi=None)
