"""Adversarial regression tests for repository-owned Markdown renderers."""

from __future__ import annotations

from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from pubmed_search.application.chronicle.narrator import narrative_claim
from pubmed_search.application.export.notes import _render_article_note
from pubmed_search.application.fulltext.sections import FulltextSection
from pubmed_search.application.pipeline.report_generator import _format_article, _section_header
from pubmed_search.application.timeline.timeline_builder import format_timeline_text
from pubmed_search.domain.entities.article import ArticleType
from pubmed_search.domain.entities.timeline import MilestoneType, ResearchTimeline, TimelineEvent
from pubmed_search.infrastructure.sources.clinical_trials import format_trials_section
from pubmed_search.presentation.mcp_server.tools.europe_pmc import _section_markdown
from pubmed_search.shared.markdown import (
    escape_markdown_block,
    escape_markdown_inline,
    escape_markdown_table_cell,
    escape_markdown_text,
    escape_markdown_wikilink_label,
    markdown_code_block,
    markdown_link,
    safe_markdown_url,
)

_ATTACK = "# injected\n![pixel](javascript:alert(1)) [click](javascript:alert(2)) <script>\x00"


def _assert_inert(rendered: str) -> None:
    assert "\n# injected" not in rendered
    assert "![pixel]" not in rendered
    assert "](javascript:" not in rendered.lower()
    assert "<script>" not in rendered.lower()
    assert "\x00" not in rendered


def test_shared_markdown_primitives_preserve_structure_without_injection() -> None:
    inline = escape_markdown_text(_ATTACK)
    block = escape_markdown_block(f"first paragraph\n\n{_ATTACK}")

    assert "\n" not in inline
    assert block.startswith("first paragraph\n\n")
    _assert_inert(block)
    assert safe_markdown_url("javascript:alert(1)") is None
    assert safe_markdown_url("https://example.org/a path") is None
    assert markdown_link("click", "javascript:alert(1)") == "click"


@pytest.mark.parametrize(
    "prose",
    [
        "hypotension (72.7% vs 37.3%, p < 0.001)",
        "P<0.05, n>=30 & I2 = 24%",
        "[Title in French].",
        "IL_6* and TNF_alpha ~3 #4 | {x} a*b*c!",
        "-0.5 to 1.5; 1.5 mg/kg; data: see below",
        r"\mu and 5' end",
    ],
)
def test_ordinary_scientific_prose_is_returned_verbatim(prose: str) -> None:
    assert escape_markdown_text(prose) == prose
    assert escape_markdown_block(f"{prose}\n\n{prose}") == f"{prose}\n\n{prose}"


@pytest.mark.parametrize(
    "attack",
    [
        "<scr\u200bipt>alert(1)</script>",
        "<&#8203;script>alert(1)</script>",
        "a <!-- hidden --> <?php ?> <![CDATA[x]]> <b\nonmouseover=x>",
        "<https://evil.example> <mailto:a@evil.example>",
        "[a [b](https://evil.example) c](https://evil.example)",
        r"[a\](https://evil.example) [b]\(https://evil.example)",
        r"\![x](https://evil.example) \\![x](https://evil.example)",
        "![a][r] [b][r]\n\n[r]: https://evil.example",
        "[r]\n\n[r]:\nhttps://evil.example",
        "Key findings [click\nhere].\n\n[click\nhere]: https://evil.example/x\n\nSee [click here] now",
        "[a\nb\n[c]: https://evil.example\n\n[x\ny]:\nhttps://evil.example\n\n[c] [x y]",
        "[^1]\n[^1]: note",
        r"\`code` \\`code`",
        "```sh\nrm\n```\n~~~\nx\n~~~",
        "text\n===\ntext\n---\ntext\n--",
        "# h\n> quote\n- item\n+ item\n* item\n1. one\n2) two\n***\n_ _ _",
        "a | b\n--- | ---\nc | d",
        "| a |\n|:-:|\n| b |",
        "x\r# h\r\n\t- y\u2028# z",
        "**bold [x** y](https://evil.example)",
        "ends with a backslash\\",
        "ends with <",
    ],
)
def test_adversarial_text_renders_as_plain_paragraphs(attack: str) -> None:
    renderer = pytest.importorskip("markdown_it").MarkdownIt("commonmark", {"html": True}).enable("table")

    for rendered in (escape_markdown_text(attack), escape_markdown_block(attack)):
        # The value also has to stay inert when template text follows it directly.
        tokens = renderer.parse(f"{rendered}`id`")
        assert {token.type for token in tokens} == {"paragraph_open", "inline", "paragraph_close"}
        inline = [child for token in tokens for child in token.children or ()]
        assert {token.type for token in inline} <= {
            "text", "softbreak", "code_inline", "strong_open", "strong_close", "em_open", "em_close"
        }  # fmt: skip
        assert [token.content for token in inline if token.type == "code_inline"] == ["id"]


def test_line_start_markers_are_escaped_only_where_a_line_starts() -> None:
    value = "1. Contraction of muscle. 2. Recovery"

    assert escape_markdown_text(value) == "1\\. Contraction of muscle. 2. Recovery"
    assert escape_markdown_inline(value) == escape_markdown_table_cell(value) == value


def test_script_urls_and_control_entities_are_neutralized() -> None:
    assert escape_markdown_text("JavaScript:alert(1) data:text/html;base64,x") == (
        r"JavaScript\:alert(1) data\:text/html;base64,x"
    )
    assert escape_markdown_text("a&#8238;b&rlm;c &alpha; &lt;b&gt;") == "abc &alpha; &lt;b&gt;"


def test_table_cells_and_labels_cannot_leave_their_container() -> None:
    renderer = pytest.importorskip("markdown_it").MarkdownIt("commonmark").enable("table")
    cell = escape_markdown_table_cell("a | b \\| c\nd")
    row = renderer.render(f"| h | k |\n|---|---|\n| {cell} | end |")

    assert row.count("<td>") == 2
    assert "<td>end</td>" in row
    link = renderer.render(markdown_link("x](https://evil.example) [y", "https://example.org"))
    assert link.count("<a ") == 1
    assert 'href="https://example.org"' in link
    assert not {"[", "]", "|"} & set(escape_markdown_wikilink_label("a]] | [[b"))


def test_code_fence_expands_past_provider_backticks() -> None:
    rendered = markdown_code_block("before\n```\n# still code", language="json<script>")

    assert rendered.startswith("````jsonscript\n")
    assert rendered.endswith("\n````")


def test_pipeline_article_and_user_heading_are_inert() -> None:
    article = SimpleNamespace(
        title=_ATTACK,
        ranking_score=0,
        pmid="123\n# id",
        doi="10.1/x](javascript:alert(1))",
        pmc=None,
        article_type=ArticleType.UNKNOWN,
        author_string=_ATTACK,
        journal=_ATTACK,
        year=2024,
        volume=None,
        issue=None,
        pages=None,
        has_open_access=False,
        abstract=f"paragraph one\n\n{_ATTACK}",
        sources=[SimpleNamespace(source=_ATTACK)],
        citation_metrics=None,
        journal_metrics=None,
    )
    rendered = _section_header(SimpleNamespace(name=_ATTACK)) + _format_article(1, article)

    assert "# 📋 Pipeline Research Report:" in rendered
    assert "### 1." in rendered
    _assert_inert(rendered)


def test_provider_fulltext_preserves_paragraphs_but_not_markdown_or_html() -> None:
    rendered = _section_markdown(FulltextSection((_ATTACK,), f"paragraph one\n\n{_ATTACK}\n\n{_ATTACK} | {_ATTACK}"))

    assert rendered.startswith("## \\# injected")
    assert "paragraph one\n\n" in rendered
    _assert_inert(rendered)


def test_clinical_trials_fields_and_unsafe_url_are_inert() -> None:
    rendered = format_trials_section(
        [
            {
                "nct_id": _ATTACK,
                "url": "javascript:alert(1)",
                "status": _ATTACK,
                "phase": _ATTACK,
                "title": _ATTACK,
                "enrollment": _ATTACK,
            }
        ]
    )

    assert "clinicaltrials.gov" in rendered
    _assert_inert(rendered)


def test_legacy_timeline_and_chronicle_claim_fields_are_inert() -> None:
    timeline = ResearchTimeline(
        topic=_ATTACK,
        events=[
            TimelineEvent(
                pmid=_ATTACK,
                year=2024,
                milestone_type=MilestoneType.OTHER,
                title=_ATTACK,
                milestone_label=_ATTACK,
            )
        ],
    )
    rendered = format_timeline_text(timeline)
    claim = narrative_claim(
        SimpleNamespace(
            entry_id=_ATTACK,
            summary_claim=_ATTACK,
            evidence=SimpleNamespace(all_articles=[SimpleNamespace(evidence_id=_ATTACK)]),
        )
    )

    _assert_inert(rendered)
    _assert_inert(claim)


def test_default_and_medpaper_note_fields_are_inert() -> None:
    article = {
        "title": _ATTACK,
        "pmid": "12345678",
        "doi": "10.1/x](javascript:alert(1))",
        "pmc_id": "PMC123",
        "journal": _ATTACK,
        "year": "2024",
        "authors": [_ATTACK],
        "abstract": f"paragraph one\n\n{_ATTACK}",
    }
    created_at = datetime(2024, 1, 1, tzinfo=timezone.utc)

    for note_format in ("markdown", "medpaper"):
        rendered = _render_article_note(
            article,
            citation_key="safe-key",
            note_format=note_format,
            include_abstract=True,
            created_at=created_at,
        )
        assert "## Abstract" in rendered
        markdown_body = rendered.split("---", 2)[-1].split("## Citation Formats", 1)[0]
        _assert_inert(markdown_body)
