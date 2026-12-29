"""A PDF of a page or a few, small enough to read and to write by hand."""

from __future__ import annotations


def small_pdf(content: bytes = b"", pages: int = 1) -> bytes:
    """A PDF whose every page is drawn by *content*; without it a page is empty, like a scan without a text layer."""
    return pdf_of(*[content] * pages)


def pdf_of(*contents: bytes) -> bytes:
    """A PDF with a page for each of *contents*."""
    pages = range(len(contents))
    page = b"<</Type/Page/Parent 2 0 R/MediaBox[0 0 612 792]/Resources<</Font<</F1 3 0 R>>>>/Contents %d 0 R>>"
    objects = [
        b"<</Type/Catalog/Pages 2 0 R>>",
        b"<</Type/Pages/Kids[%s]/Count %d>>" % (b" ".join(b"%d 0 R" % (4 + number) for number in pages), len(pages)),
        b"<</Type/Font/Subtype/Type1/BaseFont/Helvetica>>",
        *[page % (4 + len(pages) + number) for number in pages],
        *[b"<</Length %d>>stream\n%s\nendstream" % (len(content), content) for content in contents],
    ]
    written, offsets = b"%PDF-1.5\n", []
    for number, body in enumerate(objects, 1):
        offsets.append(len(written))
        written += b"%d 0 obj\n%s\nendobj\n" % (number, body)
    entries = b"".join(b"%010d 00000 n \n" % offset for offset in offsets)
    table = b"xref\n0 %d\n0000000000 65535 f \n%s" % (len(objects) + 1, entries)
    end = b"trailer\n<</Size %d/Root 1 0 R>>\nstartxref\n%d\n%%%%EOF" % (len(objects) + 1, len(written))
    return written + table + end


def line(x: int, y: int, text: str, size: int = 10) -> bytes:
    """One line of text at a place on the page, in points from the lower left corner."""
    return b"BT /F1 %d Tf %d %d Td (%s) Tj ET\n" % (size, x, y, text.encode())
