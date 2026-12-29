"""Supplementary files: what is read of a Word, Excel or text file, what is refused, and how both are said."""

from __future__ import annotations

import io
import json
import threading
import zipfile
from types import SimpleNamespace
from typing import Any

import pytest

from pubmed_search.application.fulltext.sections import (
    render_sections,
    search_pattern,
    search_sections,
    select_sections,
)
from pubmed_search.application.fulltext.service import FulltextServiceResult
from pubmed_search.application.fulltext.supplements import read_supplements, supplement_request
from pubmed_search.infrastructure.http.safe_outbound import OutboundResponseTooLargeError
from pubmed_search.infrastructure.sources import supplement_files, supplement_reader
from pubmed_search.infrastructure.sources.supplement_files import PMCSupplementFiles
from pubmed_search.presentation.cli import main
from pubmed_search.presentation.mcp_server.tools import europe_pmc
from tests.fixtures.small_pdf import line, pdf_of, small_pdf

_W = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'
_S = 'xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"'
_BUCKET = "https://pmc-oa-opendata.s3.amazonaws.com"


def _zip(parts: dict[str, str]) -> bytes:
    file = io.BytesIO()
    with zipfile.ZipFile(file, "w", zipfile.ZIP_DEFLATED) as package:
        for name, text in parts.items():
            package.writestr(name, text)
    return file.getvalue()


_RELATIONS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"


def _links(**targets: str) -> str:
    links = "".join(
        f'<Relationship Id="{name}" Type="{_RELATIONS}/{name.rstrip("0123456789")}" Target="{target}"/>'
        for name, target in targets.items()
    )
    return (
        f'<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">{links}</Relationships>'
    )


def _docx(body: str, *, footnotes: str = "", header: str = "", **more: str) -> bytes:
    styles = '<w:style w:type="paragraph" w:styleId="Heading1"><w:name w:val="heading 1"/></w:style>'
    return _zip(
        {
            "word/document.xml": f"<w:document {_W}><w:body>{body}</w:body></w:document>",
            "word/_rels/document.xml.rels": _links(
                styles="styles.xml", footnotes="footnotes.xml", header="header1.xml"
            ),
            "word/styles.xml": f"<w:styles {_W}>{styles}</w:styles>",
            "word/footnotes.xml": f"<w:footnotes {_W}>{footnotes}</w:footnotes>",
            "word/header1.xml": f"<w:hdr {_W}>{header}</w:hdr>",
            **more,
        }
    )


def _p(*runs: str, style: str = "") -> str:
    properties = f'<w:pPr><w:pStyle w:val="{style}"/></w:pPr>' if style else ""
    return f"<w:p>{properties}{''.join(run if run.startswith('<') else _r(run) for run in runs)}</w:p>"


def _r(text: str, properties: str = "") -> str:
    return f'<w:r><w:rPr>{properties}</w:rPr><w:t xml:space="preserve">{text}</w:t></w:r>'


def _row(*cells: str, header: bool = False) -> str:
    return f"<w:tr>{'<w:trPr><w:tblHeader/></w:trPr>' if header else ''}{''.join(cells)}</w:tr>"


def _tc(text: str, properties: str = "") -> str:
    return f"<w:tc><w:tcPr>{properties}</w:tcPr>{_p(text)}</w:tc>"


def _xlsx(sheets: dict[str, str], *, strings: str = "", styles: str = "", hidden: str = "", **more: str) -> bytes:
    states = ("visible", "hidden")
    listed = "".join(
        f'<sheet name="{name}" sheetId="{number}" r:id="worksheet{number}" state="{states[name == hidden]}"/>'
        for number, name in enumerate(sheets, 1)
    )
    files = {f"worksheet{number}": f"worksheets/sheet{number}.xml" for number in range(1, len(sheets) + 1)}
    return _zip(
        {
            "xl/workbook.xml": f'<workbook {_S} xmlns:r="{_RELATIONS}"><sheets>{listed}</sheets></workbook>',
            "xl/_rels/workbook.xml.rels": _links(sharedStrings="sharedStrings.xml", styles="styles.xml", **files),
            "xl/sharedStrings.xml": f"<sst {_S}>{strings}</sst>",
            "xl/styles.xml": f"<styleSheet {_S}>{styles}</styleSheet>",
            **{
                f"xl/{file}": f"<worksheet {_S}>{sheet}</worksheet>"
                for file, sheet in zip(files.values(), sheets.values(), strict=True)
            },
            **more,
        }
    )


class _Bucket:
    """PMC's open-access files of PMC123, or one of the ways in which they fail."""

    def __init__(self) -> None:
        self.files: dict[str, bytes] = {}
        self.listing_status = 200
        self.asked: list[str] = []

    async def fetch(self, url: str, *, policy: Any) -> Any:
        assert policy.allowed_hosts == ("pmc-oa-opendata.s3.amazonaws.com",) and policy.max_redirects == 0
        self.asked.append(url)
        if "list-type" in url:
            keys = "".join(f"<Contents><Key>PMC123.1/{name}</Key></Contents>" for name in self.files)
            text = f"<ListBucketResult><IsTruncated>false</IsTruncated>{keys}</ListBucketResult>"
            return SimpleNamespace(response=SimpleNamespace(status_code=self.listing_status, content=text.encode()))
        data = self.files[url.rpartition("/")[2]]
        if len(data) > policy.max_bytes:
            raise OutboundResponseTooLargeError("too large")
        return SimpleNamespace(response=SimpleNamespace(status_code=200, content=data))


@pytest.fixture
def bucket(monkeypatch: pytest.MonkeyPatch) -> _Bucket:
    files = _Bucket()
    monkeypatch.setattr(supplement_files, "fetch_public_url", files.fetch)
    return files


async def _read(bucket: _Bucket, name: str, data: bytes) -> Any:
    bucket.files[name] = data
    text = await PMCSupplementFiles().read(name, f"{_BUCKET}/PMC123.1/{name}")
    return select_sections({"sections": text.sections}, None).outline, text.notes


# --- Word ---------------------------------------------------------------------------------------------------------------


async def test_inserted_text_counts_and_deleted_and_hidden_text_does_not(bucket: _Bucket) -> None:
    deleted_mark = '<w:p><w:pPr><w:rPr><w:del w:id="9"/></w:rPr></w:pPr><w:r><w:t>joined </w:t></w:r></w:p>'
    body = (
        _p(
            "The dose was ",
            '<w:del w:id="1"><w:r><w:delText>5</w:delText></w:r></w:del>',
            f'<w:ins w:id="2">{_r("50")}</w:ins>',
            " mg",
            f'<w:moveFrom w:id="3">{_r(" moved away")}</w:moveFrom>',
            f'<w:moveTo w:id="4">{_r(" a day")}</w:moveTo>',
            _r(" secret", "<w:vanish/>"),
        )
        + deleted_mark
        + _p("lines")
        + f"<w:tbl>{_row(_tc('A'), _tc('1'))}<w:tr><w:trPr><w:del w:id='5'/></w:trPr>{_tc('B')}{_tc('2')}</w:tr></w:tbl>"
    )
    sections, _ = await _read(bucket, "a.docx", _docx(body))
    text = render_sections(sections)
    assert "The dose was 50 mg a day\n\njoined lines" in text
    assert "A | 1" in text and "B" not in text


async def test_merged_cells_of_a_document_stand_in_every_row_and_column_they_cover(bucket: _Bucket) -> None:
    span, start, more = '<w:gridSpan w:val="2"/>', '<w:vMerge w:val="restart"/>', "<w:vMerge/>"
    table = (
        '<w:tbl><w:tblGrid><w:gridCol w:w="1"/><w:gridCol w:w="1"/><w:gridCol w:w="1"/></w:tblGrid>'
        + _row(_tc("Outcome", start), _tc("Drug", span), header=True)
        + _row(_tc("", more), _tc("n"), _tc("%"), header=True)
        + _row(_tc("Death", start), _tc("4"), _tc("1.5"))
        + _row(_tc("", more), _tc("not known", span))
        + "</w:tbl>"
    )
    sections, _ = await _read(bucket, "a.docx", _docx(_p("Text.") + _p("Table S2. Deaths by arm") + table))
    (found,) = [section for section in sections if section.is_table]
    assert found.path == ("a.docx", "Table S2")
    assert "Table S2. Deaths by arm" in found.content
    assert [list(row) for row in found.rows][-2:] == [["Death", "4", "1.5"], ["Death", "not known", "not known"]]
    (match,) = search_sections(search_pattern("1\\.5"), [found])
    assert match.columns == ("Outcome", "Drug > n", "Drug > %")


async def test_notes_headers_and_raised_numbers_are_text_of_their_own(bucket: _Bucket) -> None:
    note = f'<w:footnote w:type="separator" w:id="0">{_p("-----")}</w:footnote>'
    data = _docx(
        _p("Results", style="Heading1")
        + _p(
            "Mean 12", _r("3", '<w:vertAlign w:val="superscript"/>'), " g", '<w:r><w:footnoteReference w:id="7"/></w:r>'
        ),
        footnotes=note + f'<w:footnote w:id="7">{_p("Wet weight.")}</w:footnote>',
        header=_p("Protocol version 3"),
    )
    sections, _ = await _read(bucket, "a.docx", data)
    text = {section.path[-1]: section.content for section in sections}
    assert text["Results"] == "Mean 12^3 g[footnote 1]"
    assert "footnote 1" in text["Notes"] and "Wet weight." in text["Notes"] and "-----" not in text["Notes"]
    assert text["Headers and footers"] == "Header: Protocol version 3"


_M = 'xmlns:m="http://schemas.openxmlformats.org/officeDocument/2006/math"'


def _m(name: str, **parts: str) -> str:
    """A part of a formula; what ends in ``Pr`` is a setting such as ``chr``."""
    settings = "".join(f'<m:{key[:-2]} m:val="{value}"/>' for key, value in parts.items() if key.endswith("Pr"))
    inside = "".join(f"<m:{key}>{value}</m:{key}>" for key, value in parts.items() if not key.endswith("Pr"))
    return f"<m:{name}><m:{name}Pr>{settings}</m:{name}Pr>{inside}</m:{name}>"


def _t(text: str) -> str:
    return f"<m:r><m:t>{text}</m:t></m:r>"


_X_I = _m("sSub", e=_t("x"), sub=_t("i"))


@pytest.mark.parametrize(
    ("formula", "text"),
    [
        # Those of real files, which lost their brackets, roots and hats: 4πD/2^2L, αγ/(γ^2), 1/hA_m.
        (
            _t("4\u03c0") + _m("sSup", e=_m("d", e=_m("f", num=_t("D"), den=_t("2"))), sup=_t("2")) + _t("L"),
            "4\u03c0(D/2)^2 L",
        ),
        (
            _m("f", num=_t("\u03b1\u03b3"), den=_m("rad", deg="", e=_m("sSup", e=_t("\u03b3"), sup=_t("2")))),
            "αγ/√(γ^2)",
        ),
        (_m("f", num=_t("1"), den=_t("h") + _m("sSub", e=_t("A"), sub=_t("m"))), "1/(hA_m)"),
        (_m("f", num=_t("1"), den=_t("n") + _m("d", e=_t("n-1"))), "1/(n(n-1))"),
        (_m("sSub", e=_m("acc", chrPr="\u0302", e=_t("\u03b2")), sub=_t("IVW")), "\u03b2\u0302_IVW"),
        (_m("bar", posPr="top", e=_t("xy")) + _t("=0"), "bar(xy)=0"),
        # What stands beside a fraction does not run into it.
        (_t("2") + _m("f", num=_t("1"), den=_t("3")) + _t("x"), "2(1/3)x"),
        (_m("sSup", e=_m("f", num=_t("a"), den=_t("b")), sup=_t("n-1")), "(a/b)^(n-1)"),
        (_m("nary", chrPr="\u2211", sub=_t("i=1"), sup=_t("n"), e=_X_I), "\u2211_(i=1)^n x_i"),
        (_m("d", begChrPr="|", endChrPr="|", e=_X_I) + _m("rad", deg=_t("3"), e=_t("x")), "|x_i|\u221a[3](x)"),
        (_m("d", begChrPr="{", endChrPr="", e=_m("eqArr", e=_t("a") + "</m:e><m:e>" + _t("b"))), "{a; b"),
        (_m("m", mr="<m:e>" + _t("1") + "</m:e><m:e>" + _t("0") + "</m:e>"), "[1, 0]"),
        (_m("func", fName=_m("limLow", e=_t("lim"), lim=_t("n\u2192\u221e")), e=_X_I), "lim_(n\u2192\u221e) x_i"),
    ],
)
async def test_a_formula_keeps_what_its_place_on_the_page_says(bucket: _Bucket, formula: str, text: str) -> None:
    sections, _ = await _read(bucket, "a.docx", _docx(f"<w:p><m:oMath {_M}>{formula}</m:oMath></w:p>"))
    assert sections[0].content == text


async def test_a_symbol_does_not_replace_the_text_and_the_note_beside_it(bucket: _Bucket) -> None:
    run = (
        '<w:r><w:t xml:space="preserve">P </w:t><w:sym w:font="Symbol" w:char="F0A3"/>'
        '<w:t xml:space="preserve"> 0.05 was significant</w:t><w:footnoteReference w:id="7"/></w:r>'
    )
    data = _docx(f"<w:p>{run}</w:p>", footnotes=f'<w:footnote w:id="7">{_p("Two-sided.")}</w:footnote>')
    sections, _ = await _read(bucket, "a.docx", data)
    assert sections[0].content == "P \u2264 0.05 was significant[footnote 1]"
    assert "Two-sided." in sections[1].content


# --- Excel and plain text ------------------------------------------------------------------------------------------------


async def test_a_sheet_has_stored_values_dates_and_merged_cells(bucket: _Bucket) -> None:
    strings = '<si><t>Arm</t></si><si><r><t>Drug </t></r><r><t>A</t></r><rPh sb="0" eb="1"><t>x</t></rPh></si>'
    styles = '<cellXfs><xf numFmtId="0"/><xf numFmtId="14"/><xf numFmtId="10"/></cellXfs>'
    sheet = """<sheetData>
<row r="1"><c r="A1" t="s"><v>0</v></c><c r="B1" t="inlineStr"><is><t>Seen</t></is></c><c r="C1" t="str"><v>p</v></c></row>
<row r="2"><c r="A2" t="s"><v>1</v></c><c r="B2" s="1"><v>45292</v></c><c r="C2"><v>4.9999999999999996E-2</v></c></row>
<row r="4"><c r="B4" s="2"><v>0.125</v></c><c r="C4" t="b"><v>1</v></c><c r="E4" t="e"><v>#N/A</v></c></row>
<row r="5"><c r="A5"><v>12.3456</v></c><c r="C5"><f>A1</f></c><c r="D5"><v>7</v></c></row></sheetData>
<autoFilter ref="A1:C5"/><mergeCells count="2"><mergeCell ref="A2:A4"/><mergeCell ref="A5:B5"/></mergeCells>"""
    data = _xlsx({"Main": sheet, "Codes": sheet}, strings=strings, styles=styles, hidden="Codes")
    sections, notes = await _read(bucket, "a.xlsx", data)
    assert [section.path for section in sections][0] == ("a.xlsx", "Main")
    rows = [" | ".join(row).rstrip(" |") for row in sections[0].rows]
    assert rows[0] == "Arm | Seen | p"
    assert rows[1] == "Drug A | 2024-01-01 | 0.05"
    assert rows[2:] == ["Drug A | 12.5% | TRUE |  | #N/A", "12.3456 | \u2190 |  | 7"]
    assert sections[1].path[-1] == "Codes (hidden sheet)" and notes == ["2 formulas without a saved result"]
    # The table part of the sheet marks the first row, so that a found cell comes with its column.
    assert search_sections(search_pattern("0\\.05"), [sections[0]])[0].columns == ("Arm", "Seen", "p")


async def test_an_unmarked_sheet_quotes_its_first_row_as_no_more_than_that(bucket: _Bucket) -> None:
    sections, _ = await _read(bucket, "a.tsv", b"gene\tp\nIL6\t0.01\nTNF\t0.2\n")
    (match,) = search_sections(search_pattern("TNF"), sections)
    assert match.columns == ("(the source marks no heading row; row 1: gene | p)",)


async def test_a_row_without_its_last_cells_keeps_the_names_of_its_columns(bucket: _Bucket) -> None:
    """They were given up as "3 headings for 2 cells: not aligned in the source"."""

    def row(number: int, *cells: str) -> str:
        filled = "".join(
            f'<c r="{letter}{number}" t="str"><v>{cell}</v></c>' for letter, cell in zip("ABCD", cells) if cell
        )
        return f'<row r="{number}">{filled}</row>'

    rows = row(1, "Study", "Test", "Sensitivity"), row(2, "Odendaal 2014", "RT-PCR"), row(3, "Mia 2020", "", "", "note")
    sheet = f'<sheetData>{"".join(rows)}</sheetData><autoFilter ref="A1:C3"/>'
    sections, _ = await _read(bucket, "a.xlsx", _xlsx({"Main": sheet}))
    first, second = search_sections(search_pattern("20"), sections)
    assert first.columns == ("Study", "Test", "Sensitivity") and first.text == "Odendaal 2014 | RT-PCR |"
    assert second.columns == ("Study", "Test", "Sensitivity", "") and second.text == "Mia 2020 | | | note"


async def test_text_boxes_are_read_and_hidden_rows_and_columns_are_named(bucket: _Bucket) -> None:
    sheet = (
        '<cols><col min="2" max="2" hidden="1"/><col min="9" max="9" hidden="1"/></cols><sheetData>'
        '<row r="1"><c r="A1"><v>1</v></c><c r="B1"><v>2</v></c></row><row r="2" hidden="1"><c r="A2"><v>3</v></c></row>'
        "</sheetData>"
    )
    box = f"<a:p><a:r><a:t>Dose = </a:t></a:r><a14:m><m:oMath {_M}>{_m('f', num=_t('a'), den=_t('b'))}</m:oMath></a14:m></a:p>"
    names = 'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" xmlns:a14="urn:a14" xmlns:x="urn:x"'
    parts = {
        "xl/worksheets/_rels/sheet1.xml.rels": _links(drawing1="../drawings/drawing1.xml"),
        "xl/drawings/drawing1.xml": f"<x:wsDr {names}><x:sp><x:txBody>{box}</x:txBody></x:sp></x:wsDr>",
    }
    sections, notes = await _read(bucket, "a.xlsx", _xlsx({"Main": sheet}, **parts))
    assert [list(row) for row in sections[0].rows] == [["1", "2"], ["3"]]
    assert (sections[1].title, sections[1].content) == ("a.xlsx > Main > Text boxes", "Dose = a/b")
    assert notes == ["sheet Main: its hidden row 2 and hidden column B are given too"]
    _, notes = await _read(bucket, "a.docx", _docx(_p("Flow"), **{"word/diagrams/data1.xml": "<a/>"}))
    assert notes == ["1 diagram not read"]


async def test_a_colour_in_a_number_format_is_no_time(bucket: _Bucket) -> None:
    formats = '<numFmts><numFmt numFmtId="170" formatCode="[Magenta]0.00"/><numFmt numFmtId="171" formatCode="[h]:mm"/></numFmts>'
    styles = formats + '<cellXfs><xf numFmtId="170"/><xf numFmtId="171"/></cellXfs>'
    sheet = '<sheetData><row r="1"><c r="A1" s="0"><v>12.5</v></c><c r="B1" s="1"><v>1.5</v></c></row></sheetData>'
    sections, _ = await _read(bucket, "a.xlsx", _xlsx({"Main": sheet}, styles=styles))
    assert list(sections[0].rows[0]) == ["12.5", "36:00:00"]


@pytest.mark.parametrize(
    ("name", "data", "row"),
    [
        # As many decimal commas as semicolons; and a real comma beside texts with semicolons.
        ("a.csv", b"Name;Dose, mg;Response, %\nA;1,5;2,3\nB;1,6;2,4\n", "A | 1,5 | 2,3"),
        ("a.csv", b"1,5;2,3;4,5\n1,6;2,4;4,6\n", "1,5 | 2,3 | 4,5"),
        ("a.csv", b"gene,terms\nIL6,GO:1;GO:2\nTNF,GO:3;GO:4\nA,b;c\n", "IL6 | GO:1;GO:2"),
        ("a.csv", 'site;value\nZ\u00fcrich;"1,5"\n'.encode("cp1252"), "Z\u00fcrich | 1,5"),
        ("a.csv", 'id,note\n1,"two\nlines, one cell"\n'.encode("utf-16"), "1 | two lines, one cell"),
        ("a.tsv", b'id\tlength\n1\t5" long\n2\t6" long\n', '1 | 5" long'),
    ],
)
async def test_plain_tables_are_split_at_their_own_mark(bucket: _Bucket, name: str, data: bytes, row: str) -> None:
    sections, _ = await _read(bucket, name, data)
    assert row in [" | ".join(cells) for cells in sections[0].rows]


# --- Hostile and broken files --------------------------------------------------------------------------------------------


def test_a_file_that_unpacks_to_too_much_is_refused_before_it_is_unpacked(monkeypatch: pytest.MonkeyPatch) -> None:
    many = _zip({f"word/{number}.xml": "" for number in range(30)})
    wide = _docx(_p("x" * 100_000))
    monkeypatch.setattr(supplement_reader, "_MAX_MEMBERS", 20)
    assert supplement_reader.read(many, "docx")[0] == supplement_reader.TOO_LARGE
    monkeypatch.setattr(supplement_reader, "_MAX_UNPACKED", 50_000)
    assert supplement_reader.read(wide, "docx")[0] == supplement_reader.TOO_LARGE


def test_a_small_file_cannot_ask_for_a_large_table(monkeypatch: pytest.MonkeyPatch) -> None:
    cell = '<sheetData><row r="1"><c r="A1"><v>1</v></c></row></sheetData>'
    data = _xlsx({"S": cell + '<mergeCells><mergeCell ref="A1:XFD1048576"/></mergeCells>'})
    status, found, _ = supplement_reader.read(data, "xlsx")
    assert status == supplement_reader.TOO_LARGE or len(str(found)) < 10_000
    spans = "".join(_row(_tc("a", '<w:gridSpan w:val="999999999"/>')) for _ in range(5))
    status, found, _ = supplement_reader.read(_docx(f"<w:tbl>{spans}</w:tbl>"), "docx")
    assert status == supplement_reader.TOO_LARGE or len(str(found)) < 10_000


async def test_entities_older_formats_and_wrong_names_are_not_read(bucket: _Bucket) -> None:
    entity = '<!DOCTYPE d [<!ENTITY a "aaaa"><!ENTITY b SYSTEM "file:///etc/passwd">]>'
    text = f"{entity}<w:document {_W}><w:body><w:p><w:r><w:t>&a;&b;</w:t></w:r></w:p></w:body></w:document>"
    # The parser holds back a long beginning, so that the end of the part came before the declaration.
    late = f"<!--{'x' * 2_500}-->{text.replace(' SYSTEM', '').replace('&b;', '')}"
    for name, data in {
        "entity.docx": _zip({"word/document.xml": text}),
        "late.docx": _zip({"word/document.xml": late}),
        "sheet.xlsx": _docx(_p("a document")),
        "cut.docx": _docx(_p("text"))[:-40],
        "page.xlsx": b"<html>Not found</html>",
    }.items():
        with pytest.raises(supplement_files.PublicRequestError, match="could not be read as"):
            await _read(bucket, name, data)
    with pytest.raises(supplement_files.PublicRequestError, match="encrypted, or of an older Office format"):
        await _read(bucket, "old.docx", b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + bytes(100))


async def test_only_the_named_parts_of_a_package_are_read(bucket: _Bucket) -> None:
    data = _docx(_p("Kept."), **{"../../evil.py": "x", "/etc/cron.d/a": "x", "word/media/image1.xml": "<broken"})
    sections, _ = await _read(bucket, "a.docx", data)
    assert render_sections(sections).strip().endswith("Kept.")


# --- What was asked for and what came --------------------------------------------------------------------------------------


def _article(*names: str, pmcid: str | None = "PMC123") -> FulltextServiceResult:
    result = FulltextServiceResult(pmid="1", pmcid=pmcid, doi=None, title="A trial")
    result.supplements = list(names)
    return result


async def test_every_file_that_was_not_read_is_named_with_the_reason(
    bucket: _Bucket, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(supplement_files, "MAX_FILE_BYTES", 5_000)
    bucket.files |= {
        "PMC123.1.xml": b"",
        "fig1.jpg": b"",
        "s1.txt": b"Dose 5 mg.",
        "s2.csv": b"a,b\n" * 5_000,
        "s3.mp4": b"",
        "s5.pdf": pdf_of(b""),
    }
    result = _article("s1.txt", "s2.csv", "s3.mp4", "s4.docx")
    reading = await read_supplements(result, "all", PMCSupplementFiles())
    assert [str(file) for file in reading.files] == ["1 s1.txt", "2 s2.csv", "3 s3.mp4", "4 s4.docx", "5 s5.pdf"]
    assert "Dose 5 mg." in (result.fulltext_content or "")
    large, video, absent, scan = reading.problems
    assert "2 s2.csv not read: it is larger than" in large and f"{_BUCKET}/PMC123.1/s2.csv" in large
    assert "type .mp4 are not read" in video
    assert "not among its open-access files" in absent
    assert scan.startswith("5 s5.pdf not read")

    reading = await read_supplements(_article(), "1-2,4-9", PMCSupplementFiles())
    assert "no supplementary file 5 to 9; it has: " in reading.problems[0]
    reading = await read_supplements(_article("s1.txt"), "7", PMCSupplementFiles())
    assert "no supplementary file '7'; it has: 1 s1.txt" in reading.problems[0]


async def test_a_part_of_a_name_is_enough_and_said_when_it_fits_several(bucket: _Bucket) -> None:
    bucket.files |= {f"x_MOESM{number}_ESM.txt": b"Text." for number in (1, 2, 10)}
    result = _article()
    reading = await read_supplements(result, "MOESM1", PMCSupplementFiles())
    assert "MOESM1_" in (result.fulltext_content or "") and "MOESM10" not in (result.fulltext_content or "")
    assert not reading.problems and not reading.notes
    reading = await read_supplements(_article(), "MOESM", PMCSupplementFiles())
    assert reading.notes == ["'MOESM' is a part of several names, so 3 files were asked for"]


async def test_a_failed_list_is_not_an_article_without_files(bucket: _Bucket) -> None:
    async def said(result: FulltextServiceResult) -> tuple[str, str]:
        reading = await read_supplements(result, "all", PMCSupplementFiles())
        assert not result.has_retrieved_text
        return " ".join(reading.problems), " ".join(reading.notes)

    bucket.listing_status = 503
    problem, _ = await said(_article("s1.txt"))
    assert "the list of the files was not read" in problem and "503" in problem and "run again" in problem

    bucket.listing_status = 200
    problem, _ = await said(_article("s1.txt"))
    assert "not among the open-access files of PMC" in problem and "1 s1.txt" in problem and "in a browser" in problem

    assert "no PMCID is known" in (await said(_article(pmcid=None)))[0]

    bucket.files["PMC123.1.xml"] = b""
    problem, note = await said(_article())
    assert not problem and "no supplementary file among the open-access files" in note


@pytest.mark.parametrize(
    ("sections", "asked"),
    [
        ("supplement 2", ("2", None)),
        ("Supplement all", ("all", None)),
        ("supplement mmc1.docx, Table S3", ("mmc1.docx", "Table S3")),
        ("mmc1.docx > Table S3, b.xlsx > Sheet1 (part 2/9)", ("mmc1.docx,b.xlsx",) * 1),
        ("supplement 1, 2", ("1,2", None)),
        ("supplement 1, supplement 2, Table S3", ("1,2", "Table S3")),
        ("supplement 2-4", ("2-4", None)),
        ("supplements 1, b.xlsx, 2019", ("1,b.xlsx", "2019")),
        ("supplement Supplementary_file_2", ("Supplementary_file_2", None)),
        ("Supplementary_file_2.xlsx", ("Supplementary_file_2.xlsx",) * 1),
        ("supplementary material", None),
        ("methods, Table 3", None),
        (None, None),
    ],
)
def test_a_request_for_sections_can_name_supplementary_files(sections: str | None, asked: Any) -> None:
    found = supplement_request(sections)
    if asked and len(asked) == 1:
        asked = (asked[0], sections)  # The names that a reply gives to the parts are found again.
    assert found == asked


# --- The command and the tool ----------------------------------------------------------------------------------------------


@pytest.fixture
def surfaces(bucket: _Bucket, monkeypatch: pytest.MonkeyPatch) -> _Bucket:
    """Both surfaces find an article whose text did not come, and whose files are there all the same."""
    header = _row(_tc("Outcome"), _tc("Drug"), header=True)
    table = f"<w:tbl>{header}{_row(_tc('Delirium'), _tc('8.5%'))}</w:tbl>"
    bucket.files |= {
        "PMC123.1.xml": b"",
        "s1.docx": _docx(_p("Methods", style="Heading1") + _p("We used 5 mg.") + _p("Table S1. Delirium") + table),
        "s2.csv": b"site,delirium\nA,4\n",
    }
    status = SimpleNamespace(notice="", checked=True, version="")

    async def retrieve(retrieval: Any, *_: Any, **__: Any) -> tuple[FulltextServiceResult, Any]:
        retrieval.close()
        return _article("s1.docx", "s2.csv"), status

    monkeypatch.setattr("pubmed_search.presentation.cli.fulltext.retrieve_with_status", retrieve)
    monkeypatch.setattr(europe_pmc, "retrieve_with_status", retrieve)
    return bucket


def test_the_command_searches_lists_and_saves_supplementary_files(
    surfaces: _Bucket, capsys: pytest.CaptureFixture[str], tmp_path: Any
) -> None:
    def shell(*argv: str) -> tuple[int, list[str], str]:
        code = main(["fulltext", "PMC123", *argv])
        printed = capsys.readouterr()
        return code, printed.out.splitlines(), printed.err

    code, out, _ = shell("--supplement")
    assert code == 0 and out[0].split("\t") == ["id", "number", "file", "readable", "address"]
    assert out[1].split("\t")[1:3] == ["1", "s1.docx"] and len(out) == 3
    assert len(surfaces.asked) == 1

    with pytest.raises(SystemExit):
        main(["fulltext", "--supplement", "PMC123"])
    assert "goes before the option: fulltext PMC123 --supplement" in capsys.readouterr().err

    code, out, _ = shell("--supplement", "all", "--grep", "Delirium")
    assert code == 0
    assert "PMC123\ts1.docx > Methods > Table S1, row 2\tDelirium | 8.5%\tOutcome | Drug" in out

    code, out, _ = shell("--supplement", "s1.docx", "--table", "1", "--format", "tsv")
    assert (code, out[-2:]) == (0, ["Outcome\tDrug", "Delirium\t8.5%"])

    target = tmp_path / "texts"
    code, out, _ = shell("--supplement", "1", "--format", "jsonl", "-o", f"{target}/")
    (saved,) = target.iterdir()
    rows = [json.loads(line) for line in saved.read_text(encoding="utf-8").splitlines()]
    assert code == 0 and "supplement" in saved.name
    assert [row["section"] for row in rows] == ["s1.docx > Methods", "s1.docx > Methods > Table S1"]

    code, out, err = shell("--supplement", "1,9")
    assert code == 3 and "no supplementary file '9'; it has: 1 s1.docx, 2 s2.csv" in err and "INCOMPLETE" in err
    assert shell("--supplement", "1", "--images", "-o", f"{target}/")[0] == 2


async def test_the_tool_reads_supplementary_files_named_as_sections(surfaces: _Bucket) -> None:
    from pubmed_search.presentation.mcp_server.tools.article_source import PMCIDSource

    async def ask(sections: str, **options: Any) -> Any:
        tools: dict[str, Any] = {}
        europe_pmc.register_europe_pmc_tools(
            SimpleNamespace(tool=lambda **_: lambda f: tools.setdefault(f.__name__, f))
        )
        return await tools["get_fulltext"](PMCIDSource(kind="pmcid", value="PMC123"), sections=sections, **options)

    files = dict(surfaces.files)
    text = await ask("supplement 1")
    assert "We used 5 mg." in text and "Delirium | 8.5%" in text and "supplementary files in PMC" in text
    text = await ask("supplement 1, Table S1")
    assert "Delirium | 8.5%" in text and "We used 5 mg." not in text
    assert "Delirium | 8.5%" in await ask("supplement all", find="8.5%")
    text = await ask("supplement 1, 2")
    assert "We used 5 mg." in text and "A | 4" in text and "not found" not in text
    surfaces.files = {"film.mp4": b"0"}
    # An agent without a shell opens the file at this address, so an error must not cut it.
    assert "https://pmc-oa-opendata.s3.amazonaws.com/PMC123.1/film.mp4" in await ask("supplement 1")
    surfaces.files = files
    failed = await ask("supplement 9")
    assert "no supplementary file '9'; it has: 1 s1.docx, 2 s2.csv" in failed and "Suggestion" in failed


def test_the_tables_of_a_pdf_are_not_said_to_be_absent_and_a_scan_is_not_a_text(
    surfaces: _Bucket, capsys: pytest.CaptureFixture[str]
) -> None:
    """Both ended as a complete answer: "the article has no tables", and a search in the text "≥" without a match."""
    surfaces.files["s1.pdf"] = small_pdf(line(72, 720, "eTable 1. Falls by group: 5.47 and 5.56"))
    surfaces.files["s4.pdf"] = pdf_of(line(72, 720, "a"), b"", b"")
    note = "3 s1.pdf: a PDF comes without table structure, so its tables cannot be picked out"

    def shell(*argv: str) -> tuple[int, str, str]:
        code = main(["fulltext", "PMC123", *argv])
        return code, *capsys.readouterr()

    for tables in ("all", "1"):
        code, _, err = shell("--supplement", "3", "--table", tables)
        assert code == 3 and note in err and "no tables" not in err
    code, out, err = shell("--supplement", "1,3", "--table", "all")
    assert code == 3 and "Delirium" in out and note in err
    code, _, err = shell("--supplement", "4", "--grep", "blinding")
    assert code == 3 and "4 s4.pdf not read: its 3 pages are pictures with almost no text ('a')" in err


async def test_the_tool_too_says_why_a_table_of_a_pdf_is_not_found(surfaces: _Bucket) -> None:
    from pubmed_search.presentation.mcp_server.tools.article_source import PMCIDSource

    surfaces.files["s1.pdf"] = small_pdf(line(72, 720, "eTable 1. Falls by group: 5.47 and 5.56"))
    tools: dict[str, Any] = {}
    europe_pmc.register_europe_pmc_tools(SimpleNamespace(tool=lambda **_: lambda f: tools.setdefault(f.__name__, f)))
    source = PMCIDSource(kind="pmcid", value="PMC123")
    note = "3 s1.pdf: a PDF comes without table structure"
    assert note in await tools["get_fulltext"](source, sections="supplement 3, Table 1")


async def test_a_large_sheet_is_not_rendered_to_leave_it_out_and_other_requests_go_on(
    surfaces: _Bucket, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A sheet of a million cells held up the whole server for 13 s."""
    from pubmed_search.presentation.mcp_server.tools.article_source import PMCIDSource

    surfaces.files["s2.csv"] = b"site,delirium\n" + b"A,4\n" * 150_000
    rendered: list[int] = []
    real = europe_pmc._section_markdown
    in_loop = threading.get_ident()

    def counted(section: Any) -> str:
        assert threading.get_ident() != in_loop
        rendered.append(len(section.content))
        return real(section)

    monkeypatch.setattr(europe_pmc, "_section_markdown", counted)
    tools: dict[str, Any] = {}
    europe_pmc.register_europe_pmc_tools(SimpleNamespace(tool=lambda **_: lambda f: tools.setdefault(f.__name__, f)))
    text = await tools["get_fulltext"](PMCIDSource(kind="pmcid", value="PMC123"), sections="supplement 2")
    assert "A | 4" in text and "Not in this reply (size limit)" in text and "(part 2/" in text
    assert sum(rendered) < 5 * len(text)
