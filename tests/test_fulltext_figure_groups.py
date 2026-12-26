"""Figures that a journal prints as a ``<fig-group>`` of several images, in the shapes PMC serves."""

from __future__ import annotations

from typing import Any

from pubmed_search.application.fulltext.sections import search_pattern, search_sections, select_sections
from pubmed_search.infrastructure.sources.figure_client import FigureClient
from pubmed_search.infrastructure.sources.jats import parse_jats_article


def _article(*groups: str, kind: str = "research-article", before: str = "") -> str:
    return (
        f'<article article-type="{kind}"><front><article-meta><title-group><article-title>Five case studies'
        "</article-title></title-group></article-meta></front><body><sec><title>Results</title>"
        f"<p>See Figure 2.</p>{before}{''.join(groups)}</sec></body></article>"
    )


def _fig(name: str, inner: str = "") -> str:
    return f'<fig id="{name}">{inner}<graphic href="{name}.jpg"/></fig>'


# PMC9796926 (images without anything) and PMC13197826 (images with their letter).
UNLABELLED = (
    '<fig-group id="g2"><label>Figure 2</label><caption><p>E2027. (A) SAD. (B) MAD.</p></caption>'
    f"{_fig('d96e754')}{_fig('d96e756')}</fig-group>"
)
LETTERED = (
    '<fig-group id="g3"><label>Figure 3</label><caption><p>Enrichment. (a) GO. (b) KEGG.</p></caption>'
    f"{_fig('p1', '<caption><p>(a)</p></caption>')}{_fig('p2', '<label>(b)</label>')}</fig-group>"
)
# PMC13275071: the group has only a caption, and its figures have their own.
CAPTIONED_PARTS = (
    '<fig-group id="g1"><caption><p>At the time of injury.</p></caption>'
    f"{_fig('f1a', '<label>Fig. 1-A</label><caption><p>Right knee.</p></caption>')}"
    f"{_fig('f1b', '<label>Fig. 1-B</label>')}</fig-group>"
)


def _figures(xml: str) -> list[Any]:
    outline = select_sections(parse_jats_article(xml, source="fixture"), None).outline
    return [(section.path[-1], section.content, section.images) for section in outline if section.path[0] == "Figures"]


def test_a_group_of_bare_images_is_one_figure_with_the_caption_of_the_group() -> None:
    assert _figures(_article(UNLABELLED, LETTERED)) == [
        ("Figure 2", "E2027. (A) SAD. (B) MAD.", ("d96e754.jpg", "d96e756.jpg")),
        ("Figure 3", "Enrichment. (a) GO. (b) KEGG.", ("p1.jpg", "p2.jpg")),
    ]


def test_the_caption_of_a_group_is_found_and_asked_for_by_its_number() -> None:
    parsed = parse_jats_article(_article(UNLABELLED, LETTERED), source="fixture")

    assert [section.title for section in select_sections(parsed, "Figure 3").sections] == ["Figures > Figure 3"]
    outline = select_sections(parsed, None).outline
    found = {text: search_sections(search_pattern(text), outline) for text in ("KEGG", "E2027. .A. SAD", "Figures? 2")}
    assert [(passage.where, passage.text) for passage in found["KEGG"]] == [("Figures > Figure 3", "(b) KEGG.")]
    assert [(passage.where, passage.text) for passage in found["E2027. .A. SAD"]] == [
        ("Figures > Figure 2", "E2027. (A) SAD. (B) MAD.")
    ]
    assert [passage.where for passage in found["Figures? 2"]] == ["Results"]


def test_figures_with_their_own_captions_stay_and_the_caption_of_the_group_comes_before_them() -> None:
    assert _figures(_article(CAPTIONED_PARTS)) == [
        ("Fig. 1-A to Fig. 1-B", "At the time of injury.", None),
        ("Fig. 1-A", "Right knee.", ("f1a.jpg",)),
        ("Fig. 1-B", "[caption under Fig. 1-A to Fig. 1-B]", ("f1b.jpg",)),
    ]


def test_a_figure_of_a_group_without_a_label_is_named_after_the_group() -> None:
    parts = "".join(
        _fig(name, f"{label}<caption><p>{text}</p></caption>")
        for name, label, text in (("x", "", "Before treatment."), ("y", "<label>B</label>", "After treatment."))
    )
    group = f"<fig-group><label>Figure 4</label><caption><p>One patient.</p></caption>{parts}</fig-group>"
    assert _figures(_article(group)) == [
        ("Figure 4", "One patient.", None),
        ("Figure 4 (image 1 of 2)", "Before treatment.", ("x.jpg",)),
        ("Figure 4 B", "After treatment.", ("y.jpg",)),
    ]


def test_a_group_says_where_its_images_are_when_its_number_does_not_find_them() -> None:
    parts = "".join(
        _fig(name, f"<label>Figure 5{name}</label><caption><p>Panel {name} text.</p></caption>") for name in "AB"
    )
    group = f"<fig-group><label>Figure 5</label><caption><p>Whole.</p></caption>{parts}</fig-group>"
    assert _figures(_article(group))[0] == ("Figure 5", "Whole.\nImages: under Figure 5A; Figure 5B", None)


def test_images_of_the_group_itself_are_no_loose_images_and_a_group_without_a_caption_changes_nothing() -> None:
    own = '<fig-group><label>Figure 6</label><graphic href="a.jpg"/><graphic href="b.jpg"/></fig-group>'
    plain = f"<fig-group>{_fig('z', '<label>Figure 7</label><caption><p>Alone.</p></caption>')}</fig-group>"
    assert _figures(_article(own, plain)) == [
        ("Figure 6", "[no caption]", ("a.jpg", "b.jpg")),
        ("Figure 7", "Alone.", ("z.jpg",)),
    ]


def test_a_captioned_group_inside_a_group_keeps_its_caption_and_images() -> None:
    def group(number: int, inner: str) -> str:
        return f"<fig-group><label>Figure {number}</label><caption><p>Text {number}.</p></caption>{inner}</fig-group>"

    images = group(9, '<graphic href="c.jpg"/>')
    panels = group(10, _fig("d") + _fig("e"))
    assert _figures(_article(group(8, images + _fig("f") + panels))) == [
        ("Figure 8", "Text 8.\nImages: under Figure 9; Figure 10", None),
        ("Figure 9", "Text 9.", ("c.jpg",)),
        ("Figure 8 (image 2 of 3)", "[caption under Figure 8]", ("f.jpg",)),
        ("Figure 10", "Text 10.", ("d.jpg", "e.jpg")),
    ]


def test_a_group_inside_a_group_is_named_after_it_and_keeps_the_words_before_it() -> None:
    inner = "<fig-group><label>A</label><caption><p>Mice.</p></caption>{}</fig-group>"
    third = f"<fig-group><label>Figure 1A2</label><caption><p>Fat.</p></caption>{_fig('a')}</fig-group>"
    outer = "<fig-group><label>Figure 1</label><caption><p>Whole.</p></caption>{}</fig-group>"
    assert _figures(_article(outer.format(inner.format(_fig("a") + _fig("b"))))) == [
        ("Figure 1", "Whole.", None),
        ("Figure 1 A", "Mice.", ("a.jpg", "b.jpg")),
    ]
    parsed = parse_jats_article(_article(outer.format(inner.format(_fig("a") + _fig("b")))), source="fixture")
    asked = select_sections(parsed, "Figure 1").sections
    assert [section.title for section in asked] == ["Figures > Figure 1", "Figures > Figure 1 A"]
    notice = _article(outer.format(inner.format(third)), kind="correction", before="<p>The wrong Figure 1:</p>")
    titles = [title for title, _, _ in _figures(notice)]
    assert len(titles) == 3 and all("The wrong Figure 1" in title for title in titles)


def test_a_notice_names_the_version_of_a_group_and_not_its_caption_as_the_words_before_it() -> None:
    xml = _article(UNLABELLED, kind="correction", before="<p>The correct Figure 2 is shown below:</p>")
    assert [title for title, _, _ in _figures(xml)] == ['Figure 2 (after "The correct Figure 2 is shown below:")']


def test_the_figure_tool_gives_the_same_figures() -> None:
    client = FigureClient()

    figures, _ = client._parse_jats_figures(_article(UNLABELLED, CAPTIONED_PARTS), "PMC9796926")

    assert figures is not None
    assert [(row.label, row.caption_text, row.graphic_href) for row in figures] == [
        ("Figure 2", "E2027. (A) SAD. (B) MAD.", "d96e754.jpg"),
        ("Fig. 1-A to Fig. 1-B", "At the time of injury.", ""),
        ("Fig. 1-A", "Right knee.", "f1a.jpg"),
        ("Fig. 1-B", "[caption under Fig. 1-A to Fig. 1-B]", "f1b.jpg"),
    ]
    assert [part.graphic_href for part in figures[0].subfigures or []] == ["d96e756.jpg"]
    assert figures[0].mentioned_in_sections == ["Results"]

    figures, _ = client._parse_jats_figures(_article(CAPTIONED_PARTS), "PMC13275071", include_subfigures=True)
    assert figures is not None
    assert [part.label for part in figures[0].subfigures or []] == ["Fig. 1-A", "Fig. 1-B"]
