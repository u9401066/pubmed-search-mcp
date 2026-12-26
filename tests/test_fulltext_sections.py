"""Which text a section request returns, on the heading shapes PMC articles really use."""

from __future__ import annotations

import pytest

from pubmed_search.application.fulltext.intake import split_text_sections
from pubmed_search.application.fulltext.sections import (
    fit_sections,
    render_sections,
    requests_for,
    select_sections,
    without_sections,
)
from pubmed_search.infrastructure.sources.jats import parse_jats_article


def _sec(title: str, body: str = "", *, sec_type: str = "") -> str:
    attribute = f' sec-type="{sec_type}"' if sec_type else ""
    return f"<sec{attribute}><title>{title}</title>{body}</sec>"


def _article(body: str, floats: str = "", back: str = "") -> dict:
    return parse_jats_article(
        "<article><front><article-meta><abstract><p>Nine severe cases versus one.</p></abstract></article-meta></front>"
        f"<body>{body}</body><back>{back}</back><floats-group>{floats}</floats-group></article>",
        source="test",
    )


# PMC7745181: an unheaded introduction, "Efficacy" twice, a comma in a title, floating tables.
NEJM = _article(
    "<p>Covid-19 has affected millions.</p>"
    + _sec(
        "Methods",
        _sec("Trial Objectives, Participants and Oversight", "<p>Objectives.</p>")
        + _sec("Efficacy", "<p>End points.</p>"),
        sec_type="methods",
    )
    + _sec(
        "Results",
        _sec("Participants", "<p>43,548 randomized.</p>")
        + _sec("Efficacy", '<p>8 versus 162 cases (<xref ref-type="table" rid="t3">Table 3</xref>).</p><p>Next.</p>'),
        sec_type="results",
    )
    + _sec("Discussion", "<p>A two-dose regimen.</p>", sec_type="discussion"),
    '<table-wrap id="t3"><label>Table 3</label><caption><p>By subgroup.</p></caption><table><tr><td>&gt;55 yr</td>'
    "<td>93.7</td></tr></table></table-wrap>"
    '<table-wrap id="t9"><label>Table 9</label><table><tr><td>Uncited</td><td>1</td></tr></table></table-wrap>'
    '<fig id="f2"><label>Figure 2</label><caption><p>Cumulative incidence.</p></caption></fig>',
)


def _titles(parsed: dict, request: str | None) -> list[str]:
    return [section.title for section in select_sections(parsed, request).sections]


def test_the_whole_article_is_the_default_with_the_abstract_first() -> None:
    assert _titles(NEJM, None) == [
        "Abstract",
        "Body",
        "Methods > Trial Objectives, Participants and Oversight",
        "Methods > Efficacy",
        "Results > Participants",
        "Results > Efficacy",
        "Results > Efficacy > Table 3",
        "Discussion",
        "Tables > Table 9",
        "Figures > Figure 2",
    ]


@pytest.mark.parametrize(
    ("request_", "titles"),
    [
        ("abstract", ["Abstract"]),
        ("introduction", ["Body"]),
        ("results", ["Results > Participants", "Results > Efficacy", "Results > Efficacy > Table 3"]),
        ("efficacy", ["Methods > Efficacy", "Results > Efficacy", "Results > Efficacy > Table 3"]),
        ("Results > Efficacy", ["Results > Efficacy", "Results > Efficacy > Table 3"]),
        ("results>efficacy (own text)", ["Results > Efficacy"]),
        ("discussion, Table 3", ["Results > Efficacy > Table 3", "Discussion"]),
        ("tables", ["Results > Efficacy > Table 3", "Tables > Table 9"]),
        # A part that another copy of the article had; this one is not divided.
        ("Table 3 (part 2/4)", ["Results > Efficacy > Table 3"]),
        ("fig. 2", ["Figures > Figure 2"]),
        # The table belongs to the requested section, so it is not sent twice.
        ("results, table 3", ["Results > Participants", "Results > Efficacy", "Results > Efficacy > Table 3"]),
    ],
)
def test_requests_name_article_parts_paths_and_items(request_: str, titles: list[str]) -> None:
    selection = select_sections(NEJM, request_)

    assert [section.title for section in selection.sections] == titles
    assert selection.status == "matched"


def test_a_title_with_a_comma_can_be_requested_and_reported_titles_all_work() -> None:
    selection = select_sections(NEJM, "abstract, Trial Objectives, Participants and Oversight, bogus")

    assert [section.title for section in selection.sections] == [
        "Abstract",
        "Methods > Trial Objectives, Participants and Oversight",
    ]
    assert selection.unmatched == ("bogus",)
    for title in selection.available:
        assert _titles(NEJM, title) == [title.removesuffix(" (own text)")]


def test_a_floating_table_follows_the_section_that_cites_it() -> None:
    text, table = select_sections(NEJM, "Results > Efficacy").sections

    assert text.content == "8 versus 162 cases (Table 3).\n\nNext."
    assert table.content == "Table 3\nBy subgroup.\n>55 yr | 93.7"


def test_numbered_headings_without_section_types_follow_their_parent() -> None:
    # PMC9553471: no sec-type at all.
    parsed = _article(
        _sec("1. Introduction", "<p>i</p>")
        + _sec("2. Methods", _sec("2.2. Case Selection", _sec("2.2.1. Selection Criteria", "<p>s</p>")))
        + _sec("3. Results", _sec("3.1. Comparison of General Clinical Data", "<p>c</p>"))
        + _sec("4. Discussion", "<p>d</p>")
    )

    assert _titles(parsed, "methods,results") == [
        "2. Methods > 2.2. Case Selection > 2.2.1. Selection Criteria",
        "3. Results > 3.1. Comparison of General Clinical Data",
    ]


@pytest.mark.parametrize(
    ("titles", "methods", "results"),
    [
        # Subsections only: the numbers between Introduction and Discussion decide.
        (
            ["1. Introduction", "2.1 Patients", "2.2 Drugs", "3.1 Baseline", "4. Discussion"],
            ["2.1 Patients", "2.2 Drugs"],
            ["3.1 Baseline"],
        ),
        # PMC9325758: findings under their own headings after "Results".
        (
            ["Introduction", "Methods", "Results", "Postoperative delirium", "Discussion", "Limitations"],
            ["Methods"],
            ["Results", "Postoperative delirium"],
        ),
        # Nothing says what these are, so nothing is guessed.
        (["Overview", "Mechanisms", "Outlook"], [], []),
    ],
)
def test_article_parts_are_inferred_only_from_order_and_numbering(
    titles: list[str], methods: list[str], results: list[str]
) -> None:
    parsed = _article("".join(_sec(title, "<p>x</p>") for title in titles))

    assert _titles(parsed, "methods") == methods
    assert _titles(parsed, "results") == results


def test_registered_markdown_keeps_its_heading_levels() -> None:
    parsed = split_text_sections("# Title\n\n## Methods\n\n### Drugs\n\nd\n\n## Results\n\n### Baseline\n\nb\n")

    assert _titles(parsed, "methods") == ["Methods > Drugs"]


def _table(number: int, rows: int) -> str:
    body = "".join(f"<tr><td>Trial {number}.{row}</td><td>{row * 7}</td></tr>" for row in range(rows))
    return (
        f'<table-wrap id="t{number}"><label>Table {number}</label><caption><p>Caption {number}.</p></caption>'
        f"<table><thead><tr><th>Study</th><th>Events</th></tr></thead><tbody>{body}</tbody></table></table-wrap>"
    )


# The shapes of PMC8538164 and PMC8504773: text directly under "Results", a table longer than one
# reply, a table that would straddle a cut, a repeated heading, and back matter.
LIMIT = 3_000
REVIEW = _article(
    _sec("1. Introduction", "<p>Why.</p>")
    + _sec("2. Methods", "<p>How in general.</p>" + _sec("2.1. Search, Selection", f"<p>{'searched ' * 100}</p>"))
    + _sec(
        "3. Results",
        "<p>Short overview.</p>"
        + _sec("3.1. Studies", f"<p>{'found ' * 400}</p>{_table(1, 40)}<p>{'found ' * 400}</p>")
        + _sec("3.2. Other", f"<p>Any.</p>{_table(2, 400)}")
        + _sec("3.2. Other", "<p>Printed twice.</p>"),
    )
    + _sec("4. Discussion", f"<p>{'means ' * 300}</p>"),
    back="<notes><title>Funding</title><p>By nobody.</p></notes><ack><p>Thanks.</p></ack>",
)


def test_no_table_is_lost_and_each_part_of_a_long_one_reads_alone() -> None:
    tables = select_sections(REVIEW, "tables", max_section_chars=LIMIT).sections
    [whole] = select_sections(REVIEW, "Table 2").sections
    parts = select_sections(REVIEW, "Table 2", max_section_chars=LIMIT).sections

    assert [table.path[-1] for table in tables] == ["Table 1", *["Table 2"] * len(parts)]
    assert tables[0].part is None
    header = "Table 2\nCaption 2.\nStudy | Events\n"
    assert len(parts) > 1 and all(part.content.startswith(header) and len(part.content) <= LIMIT for part in parts)
    assert header + "\n".join(part.content.removeprefix(header) for part in parts) == whole.content
    assert select_sections(REVIEW, parts[1].title, max_section_chars=LIMIT).sections == (parts[1],)


def test_following_every_suggested_request_returns_each_section_once() -> None:
    requests: list[str | None] = [None]
    read: list[str] = []
    replies = 0
    while requests:
        selection = select_sections(REVIEW, requests.pop(0), max_section_chars=LIMIT)
        assert not selection.unmatched
        kept, omitted = fit_sections(selection.sections, LIMIT + 200, lambda section: len(section.content))
        read += [section.title for section in kept]
        suggested = requests_for(omitted, selection.outline, max_text_chars=LIMIT, max_request_chars=2_000)
        requests += [", ".join(batch) for batch in suggested]
        replies += 1
        assert replies < 20

    assert sorted(read) == sorted(
        section.title for section in select_sections(REVIEW, None, max_section_chars=LIMIT).sections
    )
    assert len(set(read)) == len(read)


def test_a_reply_that_is_too_long_keeps_the_abstract_and_uses_its_room() -> None:
    sections = select_sections(REVIEW, None, max_section_chars=LIMIT).sections

    kept, omitted = fit_sections(sections, 5_000, lambda section: len(section.content))

    room = 5_000 - sum(len(section.content) for section in kept)
    assert kept[0].title == "Abstract"
    assert "3. Results > 3.1. Studies > Table 1" in {section.title for section in kept}
    assert all(len(section.content) > room for section in omitted)


def test_back_matter_can_be_read_and_never_counts_as_a_body() -> None:
    assert _titles(REVIEW, "funding") == ["Back matter > Funding"]
    assert _titles(REVIEW, "back matter") == ["Back matter > Funding", "Back matter > Acknowledgements"]
    front = "<article><front><funding-statement>By a grant.</funding-statement></front><body><p>x</p></body></article>"
    assert _titles(parse_jats_article(front, source="test"), "funding") == ["Back matter > Funding"]
    assert not select_sections(_article("", back="<ack><p>Thanks.</p></ack>"), None).body_available


def test_raised_citations_and_exponents_stay_apart_from_numbers() -> None:
    parsed = _article(
        '<p>in 2020.<sup><xref ref-type="bibr" rid="r2">2</xref></sup> At 10<sup>5</sup> cells, by 2021.'
        '<xref ref-type="bibr" rid="r3">3</xref> and [<xref ref-type="bibr" rid="r4">4</xref>].</p>'
    )

    assert parsed["sections"][0]["content"] == "in 2020.[2] At 10^5 cells, by 2021.[3] and [4]."


def _cite(*numbers: str) -> str:
    return "".join(f'<xref ref-type="bibr" rid="r{number}">{number}</xref>' for number in numbers)


@pytest.mark.parametrize(
    ("source", "text"),
    [
        # Raised by style only, or by a <sup> within or around the link.
        (f"ASAS40{_cite('14–19')} in week 16.", "ASAS40[14–19] in week 16."),
        (f"in IBD.{_cite('16 18 25 26')} Next", "in IBD.[16 18 25 26] Next"),
        ('of 46%.<xref ref-type="bibr" rid="r1"><sup>1, 2</sup></xref>', "of 46%.[1, 2]"),
        (f"of 46%.<sup>{_cite('1')},{_cite('2')}</sup>", "of 46%.[1,2]"),
        # Two links with nothing between them are two numbers.
        (f"was lower [{_cite('13', '14')}].", "was lower [13,14]."),
        (f"(TUBB4B{_cite('10')})", "(TUBB4B[10])"),
        # In a round bracket as well: PMC7101178, PMC7954554.
        (
            f"(eg, rheumatic diseases,{_cite('14')} at &gt;5 mg in 1 year{_cite('15')})",
            "(eg, rheumatic diseases,[14] at >5 mg in 1 year[15])",
        ),
        (f"(found elsewhere{_cite('8')},{_cite('9')})", "(found elsewhere[8],[9])"),
        (f"(found elsewhere{_cite('8')}\u2013{_cite('12')}, {_cite('15')})", "(found elsewhere[8]\u2013[12], [15])"),
        (f"(refs {_cite('8')},{_cite('9')})", "(refs 8,9)"),
        (f"(Verhaeghen & Salthouse,{_cite('1997')})".replace("&", "&amp;"), "(Verhaeghen & Salthouse,1997)"),
        # A bracket of the journal itself stays one bracket, however long.
        (f"[{', '.join(_cite(str(n)) for n in range(1, 60))}]", f"[{', '.join(map(str, range(1, 60)))}]"),
        (
            f"[7-9.11-13{''.join(f'.{_cite(str(n))}' for n in range(17, 30))}]",
            f"[7-9.11-13.{'.'.join(map(str, range(17, 30)))}]",
        ),
        (
            f"({''.join(f'Lee {_cite(str(year))}; ' for year in range(2000, 2015))}Wu {_cite('2020')})",
            f"({''.join(f'Lee {year}; ' for year in range(2000, 2015))}Wu 2020)",
        ),
        # What is not a citation is no number in brackets.
        (f"see Smith {_cite('Smith 2019')}", "see Smith Smith 2019"),
        (f"(see {_cite('7')})", "(see 7)"),
        ("10<sup>5</sup> cells, 5 m<sup>2</sup>, s<sup>−1</sup>, 2<sup>nd</sup>", "10^5 cells, 5 m^2, s^−1, 2nd"),
        ("a fall<sup>1, 2</sup>", "a fall^1, 2"),
        ('12%<xref ref-type="table-fn" rid="n1"><sup>1</sup></xref>', "12%[1]"),
        ('(<xref ref-type="table" rid="t1">1</xref>)', "(1)"),
    ],
)
def test_reference_numbers_are_set_off_and_other_raised_text_is_not_taken_for_them(source: str, text: str) -> None:
    assert _article(f"<p>{source}</p>")["sections"][0]["content"] == text


@pytest.mark.parametrize("bracket", ["(eg, the guide", "[eg, the guide"])
def test_a_bracket_that_is_never_closed_does_not_leave_later_citations_in_the_text(bracket: str) -> None:
    """PMC7119119: "Infection Control in Health Care Facilities.11"."""
    source = f"{bracket}. " + " ".join(f"The rate was {n}%.{_cite(str(n))}" for n in range(30, 44))
    text = _article(f"<p>{source}</p>")["sections"][0]["content"]
    assert text.endswith("The rate was 42%.[42] The rate was 43%.[43]")


def test_the_rows_of_a_table_are_printed_between_pipes() -> None:
    head = "<thead><tr><td colspan='2'>Harms</td></tr><tr><th>Arm</th><th>n | N</th></tr></thead>"
    cells = "<tr><td>A|B</td><td/></tr>"
    table = f"<table-wrap><label>Table 1</label>{{}}<table>{{}}<tbody>{cells}</tbody></table>{{}}</table-wrap>"
    caption, foot = "<caption><p>Events</p></caption>", "<table-wrap-foot><p>N, all.</p></table-wrap-foot>"
    (section,) = select_sections(_article(_sec("Results", table.format(caption, head, foot))), "Table 1").sections
    assert section.content == "Table 1\nEvents\nHarms\nArm | n | N\nA|B |\nN, all."
    assert render_sections([section]).split("\n") == [
        *(f"## {section.title}", "", "Table 1", "Events", ""),
        *("| Harms |", "| Arm | n \\| N |", "|---|---|", "| A\\|B | |", "", "N, all."),
    ]
    # The source marks no headings, so nothing says that the first row is one.
    (section,) = select_sections(_article(_sec("Results", table.format("", "", ""))), "Table 1").sections
    assert render_sections([section]).endswith("Table 1\n\n| A\\|B | |")
    # Text with a pipe of its own is left as it is.
    section = next(part for part in select_sections(_article("<p>P(A | B)</p>"), None).sections if "P(" in part.content)
    assert render_sections([section]).endswith("\n\nP(A | B)")


@pytest.mark.parametrize("request_", ["表2", "Table 2"])
def test_a_table_labelled_in_chinese_is_found_by_its_number(request_: str) -> None:
    table = "<table-wrap><label>表{}</label><table><tbody><tr><td>年龄</td><td>0.99{}</td></tr></tbody></table></table-wrap>"
    parsed = _article(_sec("结果", "<p>正文。</p>" + table.format(1, 1) + table.format(2, 2)))
    assert _titles(parsed, request_) == ["结果 > 表2"]


@pytest.mark.parametrize(
    ("heading", "names"),
    [
        ("2. Materials & Methods", ["methods"]),
        ("Patients and methods:", ["methods"]),
        ("Results and Discussion", ["results", "discussion"]),
        ("Introduction and background", ["introduction"]),
    ],
)
def test_a_heading_made_of_names_goes_when_all_are_left_out(heading: str, names: list[str]) -> None:
    outline = select_sections({"sections": [{"title": heading, "content": "Text."}]}, None).outline
    assert without_sections([",".join(names)], outline) == ([], names)
    if len(names) > 1:
        assert without_sections(names[:1], outline) == (list(outline), [])


def test_what_only_a_word_or_its_place_suggests_is_not_left_out() -> None:
    titles = ["", "Methods", "Discussion topics", "Results", "Limitations of the study", "Discussion"]
    outline = select_sections({"sections": [{"title": title, "content": "Text."} for title in titles]}, None).outline
    kept, used = without_sections(["introduction", "methods", "results", "discussion", "conclusion"], outline)
    # Text before the first heading is the introduction.
    assert [section.title for section in kept] == ["Discussion topics", "Limitations of the study"]
    assert used == ["introduction", "methods", "results", "discussion"]
    # What the source declares counts, whatever the heading says.
    declared = {"title": "Final remarks", "content": "Text.", "sec_types": ["discussion"]}
    assert without_sections(["discussion"], select_sections({"sections": [declared]}, None).outline)[0] == []
