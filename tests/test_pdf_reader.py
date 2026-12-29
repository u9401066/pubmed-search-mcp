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
from pubmed_search.infrastructure.sources import limited_process, pdf_reader
from pubmed_search.infrastructure.sources.fulltext_download import (
    DownloadResult,
    FulltextDownloader,
    PDFLink,
    PDFLinkDiscoveryResult,
    PDFSource,
)
from pubmed_search.infrastructure.sources.fulltext_extract import FulltextExtractPhase, is_text_of_article
from tests.fixtures.small_pdf import line, pdf_of, small_pdf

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


def lines_at(top: int, *texts: str, x: int = 60) -> bytes:
    return b"".join(line(x, top - 12 * row, text) for row, text in enumerate(texts))


async def read(*pages: bytes) -> str | None:
    return await FulltextExtractPhase().extract_pdf_text(pdf_of(*pages))


async def test_a_column_that_stands_whole_in_the_file_is_read_before_the_next() -> None:
    left = lines_at(700, "Delirium fell in the group that was", "given the drug before their major")
    right = lines_at(700, "operation, and nausea was as common", "in both groups of the trial.", x=330)
    assert await read(left + right) == (
        "Delirium fell in the group that was given the drug before their major operation, and nausea was as common "
        "in both groups of the trial."
    )


async def test_a_hyphen_at_the_end_of_a_line_stays_only_where_it_belongs_to_the_word() -> None:
    text = await read(
        lines_at(
            700,
            "The dose of the drug was high, and the treat-",
            "ment effect was dependent on it: a dose-",
            "dependent rise of IL-",
            "6 in short- and long-",
            "term users of 0.5-",
            "1.5 mg a day.",
        )
    )
    assert text == (
        "The dose of the drug was high, and the treatment effect was dependent on it: a dose-dependent rise of IL-6 "
        "in short- and long-term users of 0.5-1.5 mg a day."
    )


async def test_paragraphs_end_at_a_short_line_an_indentation_or_a_gap() -> None:
    text = await read(
        lines_at(700, "Methods")
        + lines_at(676, "Patients were allocated at random to one of two groups.", "Nobody knew the group.")
        + lines_at(652, "The sample size was calculated for the primary outcome.")
        + line(72, 640, "Analyses were done by intention to treat, as planned.")
        + lines_at(628, "Missing values were not replaced.")
    )
    assert text == (
        "Methods\n\nPatients were allocated at random to one of two groups. Nobody knew the group.\n\n"
        "The sample size was calculated for the primary outcome.\n\n"
        "Analyses were done by intention to treat, as planned. Missing values were not replaced."
    )


async def test_a_raised_number_is_not_run_into_the_number_before_it() -> None:
    """``10`` with a small ``6`` above it was read as 106 cells."""
    drawn = line(60, 700, "We gave 1 x 10") + line(131, 704, "6", 6) + line(136, 700, "cells to each mouse.")
    assert await read(drawn) == "We gave 1 x 10^6 cells to each mouse."


def test_a_raised_number_that_pdfium_gives_as_a_line_of_its_own_stays_with_its_unit() -> None:
    """The places are those of a BMC article, which read "5\u00b0C min\u207b to 280\u00b0C" and a lone "1" further on."""
    page = [
        pdf_reader._Line("an increase at a rate of 5\u00b0C min\u207b", 56.7, 194.1, 404.5, 14.5, is_cut=False),
        pdf_reader._Line("1", 194.1, 197.5, 410.0, 10.2, is_cut=False),
        pdf_reader._Line(" to 280\u00b0C, with a final ", 200.8, 290.6, 404.5, 14.5, is_cut=False),
        pdf_reader._Line("hold at 280 \u00b0C for 5 min.", 56.7, 290.5, 392.5, 14.5, is_cut=False),
    ]
    assert pdf_reader._paragraphs([page]) == (
        "an increase at a rate of 5\u00b0C min^\u22121 to 280\u00b0C, with a final hold at 280 \u00b0C for 5 min."
    )


async def test_characters_without_height_do_not_cost_the_document(monkeypatch: pytest.MonkeyPatch) -> None:
    """A label that is not to be seen made the reader divide by zero, and the PDF counted as damaged."""
    flat = b"BT /F1 10 Tf 1 0 0 0 60 688 Tm (A-LABEL) Tj ET\n"
    drawn = line(60, 700, "Delirium fell in the group") + flat + line(60, 676, "that was given the drug.")
    text = await read(drawn)
    assert text and "Delirium fell in the group" in text and "that was given the drug." in text

    # Whatever else goes wrong with the paragraphs, the text is there.
    monkeypatch.setattr(pdf_reader, "_paragraphs", None)
    assert pdf_reader.read(ONE_LINE) == (0, 1, "Delirium fell in the treated group.")


async def test_a_table_row_stays_a_line_with_its_cells_apart() -> None:
    rows = [("Age, years", "64.2 (9.3)", "63.7 (9.3)"), ("Women, n", "143 (58%)", "66 (64%)")]
    drawn = b"".join(line(x, 700 - 12 * n, cell) for n, row in enumerate(rows) for x, cell in zip((60, 200, 300), row))
    assert await read(drawn) == "Age, years | 64.2 (9.3) | 63.7 (9.3)\nWomen, n | 143 (58%) | 66 (64%)"


async def test_the_head_and_foot_of_the_pages_do_not_cut_a_sentence_and_no_row_is_lost() -> None:
    def page(number: int, *body: str) -> bytes:
        head = line(60, 760, "Journal of Trials 2024") + line(500, 30, f"Page {number} of 4")
        # The first row of each page is that of a table which goes on; only its numbers differ.
        return head + lines_at(700, *body) + line(60, 500, "Subject") + line(200, 500, f"{number * 7}.5")

    text = await read(
        page(1, "Delirium fell in the group that was given the drug before"),
        page(2, "the operation. Nausea was as common in", "both groups, and no patient left early."),
        page(3, "Third."),
        page(4, "Fourth."),
    )
    assert text is not None
    assert text.count("Journal of Trials") == text.count("Page ") == 1
    assert "given the drug before the operation." in text
    assert all(f"Subject | {number * 7}.5" in text for number in range(1, 5))


def _line(text: str, base: float, size: float = 10) -> pdf_reader._Line:
    return pdf_reader._Line(text, 60, 60 + 5 * len(text), base, size, is_cut=False)


def test_a_foot_of_four_lines_goes_also_below_the_axis_labels_of_figures_but_no_table_heading() -> None:
    """Its first line stood on each page in the middle of a sentence; the labels run up the page, with a base below 0."""
    foot = ["© 2026 The Study Group.", "All rights reserved.", "Supplement 2", "Downloaded today"]
    body = [
        [f"{word} of {name}" for word in ("Onset", "Course", "Cause")] for name in ("falls", "pain", "sepsis", "gout")
    ]
    pages = [
        [_line(text, 700 - 12 * row) for row, text in enumerate([*texts, "Arm and dose", texts[0][::-1]])]
        + [_line(text, 50 - 10 * row) for row, text in enumerate(foot)]
        for texts in body
    ]
    pages[2] += [_line(f"Change in {name}", -400 - 20 * row) for row, name in enumerate("abcd")]
    kept = [[line.text for line in page] for page in pdf_reader._without_repeated_edges(pages)]
    assert [sum(text in page for page in kept) for text in foot] == [1, 1, 1, 1]
    assert all({*texts, "Arm and dose"} <= {*page} for texts, page in zip(body, kept, strict=True))
    assert sum("Change" in text for text in kept[2]) == 4


async def test_a_sentence_goes_on_after_the_footnote_of_the_page_before() -> None:
    """The end of the sentence became that of the footnote, and with it a formula that the paper does not have."""
    text = pdf_reader._paragraphs(
        [
            [
                _line("The keys and the values are projected and give in parallel", 200),
                _line("the wide", 188),
                _line("4To illustrate this, the dot product of both is", 60, 9),
            ],
            [_line("output values. These are put together and are projected", 700), _line("once more.", 688)],
        ]
    )
    assert "the wide output values. These are put together and are projected once more." in text


async def test_a_scan_a_damaged_pdf_and_a_missing_reader_are_told_apart(monkeypatch: pytest.MonkeyPatch) -> None:
    """All three were reported as "no text in the PDF"."""
    phase = FulltextExtractPhase()
    assert await phase.extract_pdf_text(small_pdf()) is None
    with pytest.raises(PdfTextError, match=PDF_NOT_READABLE):
        await phase.extract_pdf_text(b"%PDF-1.7\nnothing that follows")
    # A system for which there is no build of PDFium: the package cannot be imported.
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
    start = limited_process.start
    monkeypatch.setattr(limited_process, "start", lambda *args: started.append(start(*args)) or started[0])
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
