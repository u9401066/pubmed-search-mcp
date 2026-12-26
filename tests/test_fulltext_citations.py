"""Which references a passage of a JATS article cites, by the links in its text."""

from __future__ import annotations

import re
from typing import Any

import pytest

from pubmed_search.application.fulltext.sections import reference_section, search_sections, select_sections
from pubmed_search.infrastructure.sources.jats import parse_jats_article

_DASH = "\u2013"
_PMID = '<element-citation><pub-id pub-id-type="pmid">{}</pub-id></element-citation>'
_LISTED = {"1": "111", "2": "", "3": "333", "4": "444", "5": "555", "12": "1212"}


def _reference(number: str, pmid: str) -> str:
    known = f'<pub-id pub-id-type="pmid">{pmid}</pub-id>' if pmid else '<pub-id pub-id-type="doi">10.1000/x</pub-id>'
    return (
        f'<ref id="r{number}"><label>{number}</label><element-citation><article-title>Work {number}</article-title>'
        f"{known}</element-citation></ref>"
    )


def _link(number: str, printed: str = "") -> str:
    return f'<xref ref-type="bibr" rid="r{number}">{printed or number}</xref>'


def _article(body: str, references: str | None = None) -> str:
    listed = "".join(_reference(*item) for item in _LISTED.items()) if references is None else references
    return (
        "<article><front><article-meta><title-group><article-title>T</article-title></title-group>"
        f"</article-meta></front><body><sec><title>Results</title>{body}</sec></body>"
        f"<back><ref-list>{listed}</ref-list></back></article>"
    )


def _cites(body: str, pattern: str, **options: Any) -> list[tuple[str, ...]]:
    parsed = parse_jats_article(_article(body, **options), source="fixture")
    selection = select_sections(parsed, None)
    return [passage.cites for passage in search_sections(re.compile(pattern), selection.outline)]


@pytest.mark.parametrize(
    ("sentence", "cites"),
    [
        (f"Pain fell [{_link('1')}].", ("1:111",)),
        # One link stands for the numbers printed in it, or up to the next link.
        (f"Pain fell [{_link('3', '3-5')}].", ("3:333", "4:444", "5:555")),
        (f"Pain fell [{_link('3')}\u2013{_link('5')}].", ("3:333", "4:444", "5:555")),
        (f"Pain fell [{_link('1', '1,4')}].", ("1:111", "4:444")),
        (f"Pain fell<sup>{_link('1')},{_link('12')}</sup>.", ("1:111", "12:1212")),
        # The dash of a range can be a link, raised by itself, or stand between brackets.
        (
            f"Pain fell ({_link('1')}{_link('2', _DASH)}{_link('5')}).",
            ("1:111", "2 (doi 10.1000/x)", "3:333", "4:444", "5:555"),
        ),
        (f"Pain fell<sup>{_link('3')}</sup><sup>\u2013</sup><sup>{_link('5')}</sup>.", ("3:333", "4:444", "5:555")),
        (f"Pain fell [{_link('3')}]\u2013[{_link('5')}].", ("3:333", "4:444", "5:555")),
        (f"Pain fell<sup>{_link('5', '3-5')}</sup>.", ("5:555", "3:333", "4:444")),
        # What the source does not make certain is named as printed: one end is no link, or the list differs.
        (f"Pain fell [{_link('1')}\u20134].", ("1:111", "1-4 (only the linked ones listed)")),
        (f"Pain fell<sup>{_link('12')}</sup>-<sup>14</sup>.", ("12:1212", "12-14 (only the linked ones listed)")),
        (f"Pain fell [{_link('5', '5-6')}].", ("5:555", "5-6 (only the linked ones listed)")),
        (
            f"Pain fell<sup>{_link('12')},3-{_link('5')}</sup>.",
            ("12:1212", "5:555", "3-5 (only the linked ones listed)"),
        ),
        (
            f"Pain fell [{_link('5', '3')}-{_link('12', '5')}].",
            ("5:555", "3-5 (only the linked ones listed)", "12:1212"),
        ),
        (f"Pain fell [{_link('5')}\u2013{_link('12')}].", ("5:555", "5-12 (only the linked ones listed)", "12:1212")),
        # A dash that belongs to a unit or to a result is no range of references.
        (f"Pain fell at 3-<sup>{_link('5')}</sup> and 4-month visits.", ("5:555",)),
        (f"Pain fell by 2.1 [{_link('1')}]\u20134.7 [{_link('5')}].", ("1:111", "5:555")),
        (f"Pain fell to 10<sup>{_link('1')}</sup> \u2013 5<sup>{_link('3')}</sup>.", ("1:111", "3:333")),
        # Not every reference has a PMID, and authors and year are links too.
        (f"Pain fell ({_link('2', 'Lee 2019')}).", ("2 (doi 10.1000/x)",)),
        # A number that is no link is not taken for a reference.
        ("Pain fell [1].", ()),
        (f"Pain fell 4 [3-5] in <xref ref-type='table' rid='t1'>Table 1</xref> [{_link('12')}].", ("12:1212",)),
    ],
)
def test_a_sentence_has_the_references_that_it_links(sentence: str, cites: tuple[str, ...]) -> None:
    before = f"<p>Nausea was common [{_link('4')}]. </p>"
    assert _cites(f"{before}<p>{sentence} Costs rose [{_link('5')}].</p>", "Pain") == [cites]


@pytest.mark.parametrize(
    ("between", "first", "second"),
    [
        (f"[{_link('1')}]", ("1:111",), ()),
        (f"{_link('1')}, {_link('3')}", ("1:111", "3:333"), ()),
        (f"[{_link('1')}], [{_link('3')}]", ("1:111", "3:333"), ()),
        (f"({_link('1', 'Lee 2019')})", ("1:111",), ()),
        (f"[{_link('1')}].", ("1:111",), ()),
        # Part of the second sentence, or a sentence in brackets.
        (f"(Drugs, too [{_link('1')}].)", (), ()),
        (f"[{_link('1')}] reported that", (), ("1:111",)),
        (f"12 patients of [{_link('1')}]:", (), ("1:111",)),
    ],
)
@pytest.mark.parametrize(
    "frame", ["<p>{}</p>", "<p>Text.</p><fig id='f1'><label>Figure 1</label><caption><p>{}</p></caption></fig>"]
)
def test_links_between_two_sentences_go_with_the_first(
    frame: str, between: str, first: tuple[str, ...], second: tuple[str, ...]
) -> None:
    body = frame.format(f"Pain fell. {between} Costs rose.")
    assert (_cites(body, "Pain"), _cites(body, "Costs")) == ([first], [second])
    assert _cites(frame.format(f"Pain fell. {between}"), "Pain") == [first]


def test_a_table_row_and_a_legend_have_their_own_references() -> None:
    table = (
        f"<p>See the table [{_link('1')}].</p><table-wrap id='t1'><label>Table 1</label><caption><p>Trials "
        f"[{_link('5')}]</p></caption><table><tr><th>Trial</th><th>n</th></tr><tr><td>Alpha {_link('3')}</td><td>10</td>"
        f"</tr><tr><td>Beta [{_link('4')}]</td><td>20</td></tr></table></table-wrap>"
        f"<fig id='f1'><label>Figure 1</label><caption><p>Survival, from [{_link('12')}].</p></caption></fig>"
        f"<p>Deaths were rare [{_link('2')}].</p>"
    )
    assert _cites(table, r"Alpha") == [("3:333",)]
    assert _cites(table, r"Beta") == [("4:444",)]
    assert _cites(table, r"Survival") == [("12:1212",)]
    assert _cites(table, r"Deaths") == [("2 (doi 10.1000/x)",)]


def test_an_unnumbered_reference_has_its_position() -> None:
    listed = '<ref id="r9"><element-citation><pub-id pub-id-type="pmid">999</pub-id></element-citation></ref>'
    listed += '<ref id="r8"><element-citation><article-title>Lost</article-title></element-citation></ref>'
    body = f"<p>Pain fell ({_link('9', 'Wu 2020')}; {_link('8', 'Lee 1990')}).</p>"
    assert _cites(body, "Pain", references=listed) == [("1:999", "2 (no PMID)")]


def test_the_text_itself_is_printed_as_before() -> None:
    parsed = parse_jats_article(_article(f"<p>Pain fell [{_link('3')}\u2013{_link('5')}] .</p>"), source="fixture")
    assert parsed["sections"][0]["content"] == "Pain fell [3\u20135] ."


def test_a_link_without_text_leaves_no_space() -> None:
    empty = '<xref ref-type="bibr" rid="r3"/>'
    parsed = parse_jats_article(_article(f"<p>High stability \u2212 {empty} {empty} {empty} Owing.</p>"), source="x")
    assert parsed["sections"][0]["content"] == "High stability \u2212 Owing."


@pytest.mark.parametrize(
    ("label", "shown"),
    [("Lee (2017)", "Lee (2017)"), ("[7]", "7"), ("(7)", "7"), ("7)", "7"), ("7.", "7"), ("7.\u2022", "7.\u2022")],
)
def test_the_name_of_a_reference_is_that_of_the_list(label: str, shown: str) -> None:
    listed = _reference("7", "777").replace("<label>7<", f"<label>{label}<")
    body = f"<p>Pain fell ({_link('7')}).</p>"
    assert _cites(body, "Pain", references=listed) == [(f"{shown}:777",)]
    section = reference_section(parse_jats_article(_article(body, listed), source="fixture")["references"])
    assert section is not None
    assert section.content.startswith(f"[{shown}] Work 7")


def test_a_reference_with_a_sign_is_part_of_a_range() -> None:
    listed = "".join(_reference(number, number * 3) for number in "345").replace("<label>4<", "<label>4.\u2022\u2022<")
    body = f"<p>Pain fell [{_link('3')}-{_link('5')}].</p>"
    assert _cites(body, "Pain", references=listed) == [("3:333", "4.\u2022\u2022:444", "5:555")]


def test_an_id_can_stand_in_the_structured_form_of_a_reference_alone() -> None:
    """A reference written twice has its PMID mostly in both forms; one that is a note has none at all."""
    structured = '<element-citation><pub-id pub-id-type="pmid">777</pub-id></element-citation>'
    readable = "<mixed-citation>Lee. Pain. 2017.</mixed-citation>"
    listed = (
        f'<ref id="r7"><label>7</label><citation-alternatives>{structured}{readable}</citation-alternatives></ref>'
        f'<ref id="r8"><label>8</label>{readable}{readable}{structured}</ref>'
        '<ref id="r9"><label>9</label><note><p>Data on request.</p></note></ref>'
    )
    body = f"<p>Pain fell ({_link('7')}, {_link('8')}, {_link('9')}).</p>"
    assert _cites(body, "Pain", references=listed) == [("7:777", "8 (no PMID)", "9 (no PMID)")]
    references = parse_jats_article(_article(body, listed), source="fixture")["references"]
    assert [(row["text"], row["pmid"]) for row in references][:1] == [("Lee. Pain. 2017.", "777")]


def _study(link: str, title: str, *pmids: str) -> str:
    """A nested list that has the name of a study and its reports; an empty PMID is a report without one."""
    entries = "".join(f'<ref id="{link}-{index}">{_PMID.format(pmid)}</ref>' for index, pmid in enumerate(pmids))
    return f'<ref-list id="{link}"><title>{title}</title>{entries}</ref-list>'


def _name(target: str, printed: str) -> str:
    return f'<xref rid="{target}" ref-type="ref-list">{printed}</xref>'


def test_a_cochrane_review_links_the_reports_of_a_study() -> None:
    """PMC8785898: the link leads to the nested list that has the name of the study, not to an entry."""
    listed = (
        '<ref-list id="s0"><title>References to studies included in this review</title>'
        f"{_study('s1', 'ANISA 2016 {published data only}', '111', '333', '111')}"
        f"{_study('s2', 'Lee 2019 {unpublished data only}', '', '')}"
        f"{_study('s3', 'GRADEpro GDT [Computer program]', '')}</ref-list>"
    )
    body = (
        f"<p>Pain fell ({_name('s1', 'ANISA 2016')}; {_name('s2', 'Lee 2019')}; {_name('s3', 'GRADEpro GDT')}).</p>"
        # A whole part of the list is no citation.
        f"<p>Nausea was common in the {_name('s0', 'Included studies')}.</p>"
    )
    assert _cites(body, "Pain", references=listed) == [
        ("ANISA 2016:111", "ANISA 2016:333", "Lee 2019 (no PMID, 2 entries)", "GRADEpro GDT (no PMID)")
    ]
    assert _cites(body, "Nausea", references=listed) == [()]


def test_a_study_is_no_further_entry_of_a_list_without_numbers() -> None:
    entries = "".join(f'<ref id="r{number}">{_PMID.format(number * 3)}</ref>' for number in "123")
    listed = entries + _study("s1", "Lee 2019", "444")
    body = f"<p>Pain fell [{_link('1')}\u2013{_link('3')}] ({_name('s1', 'Lee 2019')}).</p>"
    assert _cites(body, "Pain", references=listed) == [("1:111", "2:222", "3:333", "Lee 2019:444")]
    # The list has four entries, and no fifth.
    body = f"<p>Pain fell [{_link('3', '3-5')}].</p>"
    assert _cites(body, "Pain", references=listed) == [("3:333", "4:444", "3-5 (only the linked ones listed)")]
