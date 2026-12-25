"""Pre-delivery evidence check: quote grounding rules, the service and the MCP tool."""

from __future__ import annotations

import json
from typing import Any
from unittest.mock import MagicMock

import pytest
from pydantic import ValidationError

from pubmed_search.application.evidence_check import (
    MAX_CHECK_ITEMS,
    EvidenceCheckInputError,
    EvidenceCheckService,
    EvidenceItem,
    quote_problem,
)
from pubmed_search.domain.services.quote_grounding import cut_word, normalize_text, number_in_text, quote_in_source
from pubmed_search.presentation.mcp_server.tools.evidence_check import (
    EvidenceItemInput,
    register_evidence_check_tools,
)

ABSTRACT = (
    "Dexmedetomidine for ICU sedation. BACKGROUND: Delirium is common. RESULTS: A total of 1,204 patients "
    "were randomised. Delirium occurred in 9% vs 23% (odds ratio 0.35; 95% CI 0.22–0.54)."
)


class FakeSearcher:
    def __init__(self, rows: dict[str, dict[str, Any]]) -> None:
        self.rows = rows
        self.calls: list[list[str]] = []

    async def fetch_details(self, pmids: list[str], *, max_age_seconds: float | None = None) -> list[dict[str, Any]]:
        if max_age_seconds is not None:  # Notice titles, unlike the status itself, may come from the cache.
            assert max_age_seconds == 0, "integrity checks must read fresh records"
            self.calls.append(list(pmids))
        return [self.rows[pmid] for pmid in pmids if pmid in self.rows]


def _row(pmid: str, **extra: Any) -> dict[str, Any]:
    return {"pmid": pmid, "title": "Dexmedetomidine for ICU sedation.", "abstract": ABSTRACT[34:], **extra}


class TestQuoteGrounding:
    def test_quotes_match_after_normalization_and_in_order(self) -> None:
        assert quote_in_source("RESULTS: A total of 1,204 patients  were randomised.", ABSTRACT)
        assert quote_in_source("“odds ratio 0.35; 95% CI 0.22-0.54”", ABSTRACT)
        assert quote_in_source("1,204 patients ... odds ratio 0.35", ABSTRACT)
        assert not quote_in_source("odds ratio 0.35 ... 1,204 patients", ABSTRACT)
        assert not quote_in_source("Dexmedetomidine reduced delirium", ABSTRACT)
        assert not quote_in_source("  ", ABSTRACT)

    @pytest.mark.parametrize(
        ("quote", "source", "cut", "whole"),
        [
            # 29895557 and 35139723 were said to report a significant change.
            ("significant change was found", "A nonsignificant change was found.", "significant", "nonsignificant"),
            ("The dose was ... effective", "The dose was high but ineffective.", "effective", "ineffective"),
            ("effect", "The effects were small", "effect", "effects"),
            ("inferior to placebo", "It was non-inferior to placebo.", "inferior", "non-inferior"),
            ("significant", "a non-\nsignificant change", "significant", "non- significant"),
            ("significant", "a non significant change", "significant", "non significant"),
            ("vitamin B", "vitamin B12 was given", "b", "b12"),
            ("162b2 was", "BNT162b2 was", "162b2", "bnt162b2"),
            ("a dose of 12", "a dose of 12mg", "12", "12mg"),
            ("12 patients", "0.12 patients", "12", "0.12"),
            # Numbers as 28673424, 34808752, 28577860 and 30644675 print them.
            ("more than 100", "more than 100 000 deaths every year", "100", "100 000"),
            ("152 genes", "a total of 20 152 genes were quantified", "152", "20 152"),
            ("is about 3", "in the population aged 40 years or older is about 3·5%.", "3", "3.5"),
            ("5%. Chronic forms", "is about 3·5%. Chronic forms of glaucoma", "5", "3.5"),
            ("henholdsvis 75", "Svarprosenten var henholdsvis 75,0 (2014)", "75", "75,0"),
            ("345 were seen", "12,345 were seen", "345", "12,345"),
            ("5 kg", "a mean change of −5 kg", "5", "-5"),
            ("05 was", "p <.05 was significant", "05", ".05"),
            # A minus sign after an abbreviation in brackets: 22895982, 23152233 and 22972143.
            ("mean difference ... 2.3 points", "mean difference (MD) -2.3 points; 95% CI -4.0", "2.3", "-2.3"),
            ("0.27, 95%", "(standardised mean difference (SMD) \u22120.27, 95% confidence interval", "0.27", "-0.27"),
            ("0.37 to", "95% confidence interval [CI] -0.37 to -0.17", "0.37", "-0.37"),
            # An amount against its currency: 26792304.
            ("an estimated ZAR13", "cost an estimated ZAR13 548.72 v. the private quotes", "13", "13 548.72"),
            ("548.72 v. the", "cost an estimated ZAR13 548.72 v. the private quotes", "548.72", "13 548.72"),
            ("500 per patient", "a saving of R12 500 per patient", "500", "12 500"),
            # A minus sign with a space after it: 31952517, 23876067, 31312807, 31020539, 41963857 and 31782050.
            ("HbA1c% ... 0.24, 95% CI", "in HbA1c% (WMD = - 0.24, 95% CI [- 0.44, - 0.04]", "0.24", "- 0.24"),
            ("0.04], p", "in HbA1c% (WMD = - 0.24, 95% CI [- 0.44, - 0.04], p = 0.02)", "0.04", "- 0.04"),
            ("0.13% (95%", "HbA1c [mean difference - 0.13% (95% CI", "0.13", "- 0.13"),
            ("0\u00b718 (95% CI", "(standardised mean difference) was - 0\u00b718 (95% CI", "0.18", "- 0.18"),
            ("5.20 mg/dL", "(weighted mean difference [WMD] - 5.20 mg/dL", "5.20", "- 5.20"),
            ("2.8 mL/min", "a declining eGFR trend of \u2212 2.8 mL/min", "2.8", "- 2.8"),
            ("0.51%", "(mean difference [95% CI] - 0.51%", "0.51", "- 0.51"),
            # Before a bare decimal point or a currency: 36201836, 3019586, 33248510, 33765985 and 28486670.
            (".29). Furthermore", "positive mental health (r = -.29). Furthermore", ".29", "-.29"),
            (".64, p less", "plasma renin activity (r = - .64, p less than .001)", ".64", "- .64"),
            (".29). Furthermore", "positive mental health (r = 0.29). Furthermore", ".29", "0.29"),
            ("$62/DALY", "for HBV and -$62/DALY (cost-saving)", "$62", "-$62"),
            ("62/DALY", "for HBV and -$62/DALY (cost-saving)", "62", "-$62"),
            ("\u20ac115.67, representing", "was -\u20ac115.67, representing", "\u20ac115.67", "-\u20ac115.67"),
            ("3434 (US$114)", "and NT$-3434 (US$114)", "3434", "-3434"),
            ("$114 saved", "a change of -US$114 saved", "$114", "-us$114"),
            # The first number names the interval: 39319863.
            ("0.57 to 0.17; 2", "(SMD -0.20, 95% -0.57 to 0.17; 2 studies", "0.57", "-0.57"),
            # The label is no part of the first word: 40013544.
            ("The Internat", "BackgroundThe International Classification", "internat", "international"),
        ],
    )
    def test_a_quote_cut_inside_a_word_fails_and_names_the_word(
        self, quote: str, source: str, cut: str, whole: str
    ) -> None:
        assert not quote_in_source(quote, source)
        assert cut_word(quote, source) == (cut, whole)
        assert f'"{cut}" is cut from "{whole}" there' in quote_problem(quote, source)

    @pytest.mark.parametrize(
        ("quote", "source"),
        [
            ("blind trial of COVID", "a double-blind trial of COVID-19"),
            ("significant", "It was nonsignificant at first, then significant."),
            ("none significant", "with none significant"),
            ("CD8", "CD8<sup>+</sup> T cells"),
            ("the AUC", "the AUC(0-24 h) rose"),
            ("deaths in 2015", "deaths in 2015 100 patients"),
            ("100 patients", "the first COVID-19 100 patients"),
            ("until November 1", "until November 1,2018, a trial"),
            ("OR 1.49; 95% CI 1.02", "OR 1.49; 95% CI 1.02,2.19"),
            (".05 was", "p <.05 was significant"),
            ("almost 900 000 deaths", "almost 900 000 deaths annually"),
            ("1.2 to", "at 0.5-1.2 to"),
            # A dash between two numbers is a range, also with a unit or a bracket.
            ("20 days", "from day 10 (10) -20 days"),
            ("20% of", "between 10% -20% of patients"),
            ("20% of", "between (10%) -20% of patients"),
            ("the mean (MD) -2.3", "the mean (MD) -2.3 points"),
            ("100 patients", "tumours of type HER2 100 patients"),
            ("30% tax rate", "assuming a 20 - 30% tax rate"),
            ("2022), and", "over a 44-year period (1978 - 2022), and"),
            ("98% of", "between 95% -98% of patients"),
            ("(WMD = - 0.24", "in HbA1c% (WMD = - 0.24, 95% CI"),
            ("303% for nurses", "medical professionals: 303% for nurses"),
            ("12 years", "a mean age of 45 +/- 12 years"),
            ("12 years", "a mean age of 45 +/-12 years"),
            ("$6,320", "(range $1,266-$6,320)"),
            ("the savings were -$62", "the savings were -$62/DALY"),
            ("patient", "the patient\u2019s age"),
            ("\u8b6b\u5984\u767c\u751f", "\u8853\u5f8c\u8b6b\u5984\u767c\u751f\u7387"),
        ],
    )
    def test_a_quote_may_begin_and_end_at_any_mark_between_words(self, quote: str, source: str) -> None:
        assert quote_in_source(quote, source)

    @pytest.mark.parametrize(
        ("quote", "source"),
        [
            # 40013544, 33215947, 33932969, 32324595, 40632291 and 30126638: only the label stands before the sentence.
            (
                "The International Classification of Vestibular Disorders defines",
                "Vestibular migraine. BackgroundThe International Classification of Vestibular Disorders defines",
            ),
            ("We used Symplur Signals to extract data", "tweets shared.MethodsWe used Symplur Signals to extract data"),
            (
                "In a case-control design, adolescents aged 12-18 years",
                "in adolescents.Materials and methodsIn a case-control design, adolescents aged 12–18 years",
            ),
            ("A total of 65 SARS-CoV-2", "after admission.RESULTSA total of 65 SARS-CoV-2-positive patients"),
            ("Narrative literature review", "Study DesignNarrative literature review.ObjectivesTo summarize"),
            ("65 patients", "Results65 patients were included"),
            # The label itself may be quoted, as printed or as a reader sees it.
            ("MethodsWe used Symplur", "shared.MethodsWe used Symplur Signals"),
            ("Methods We used Symplur", "shared.MethodsWe used Symplur Signals"),
            ("METHODS: We used Symplur", "shared.MethodsWe used Symplur Signals"),
            # A word in capitals that begins like a label is whole: 26167730 and 36618226.
            (
                "daily by ultrasound. Measurements and Main Results: Over the first week",
                "daily by ultrasound. MEASUREMENTS AND MAIN RESULTS: Over the first week",
            ),
            ("Methodology: This was a retrospective", "uncertain pandemic. METHODOLOGY: This was a retrospective"),
            ("ongoing pandemic. Methodology We", "ongoing pandemic. METHODOLOGYWe used"),
            ("the methodological quality", "THE METHODOLOGICAL QUALITY OF TRIALS"),
            ("designed for resulting", "DESIGNED FOR RESULTING"),
            ("in adults. Contexte: Les", "in adults. CONTEXTE: Les"),
            # A quote may begin after a label in capitals that stands against more: 29328003, 34448730 and 31910162.
            ("CT scans were systematically", "at our department.METHODSCT scans were systematically analyzed"),
            ("METHODSCT scans were", "at our department.METHODSCT scans were systematically analyzed"),
            ("SARS-CoV-2 infection induces", "BACKGROUNDSARS-CoV-2 infection induces mucin overexpression"),
            ("HIV reservoirs persisted", "from each site.CONCLUSIONHIV reservoirs persisted in all deep tissues"),
            # A label the reader wrote before the sentence.
            ("RESULTS: 65 patients", "In all, 65 patients were included"),
            ("Measurements and Main Results: Over the first", "Over the first week"),
            ("Main Outcomes and Measures: Death", "Death from any cause"),
            # A raised decimal point is a decimal point.
            ("An estimated 0.7-1 million", "An estimated 0·7-1 million new cases"),
            ("An estimated 0·7-1 million", "An estimated 0·7-1 million new cases"),
        ],
    )
    def test_a_quote_is_found_as_a_reader_sees_it(self, quote: str, source: str) -> None:
        assert quote_in_source(quote, source)

    @pytest.mark.parametrize(
        ("quote", "source"),
        [
            # 40888683, 39498461 and 39246260: the words before the colon are the claim.
            (
                "Epidemiology of arterial stroke: implications for clinical practice.",
                "Epidemiology of venous thromboembolism: implications for clinical practice.",
            ),
            ("Aspirin for migraine: a systematic review", "Treatment for essential tremor: a systematic review"),
            ("No benefit was found: A Systematic Review.", "Postoperative Feeding: A Systematic Review."),
            ("No significant results: 65 patients", "Results: 65 patients were included"),
            # A quote may begin after a label in capitals, but not end there.
            ("THE METHOD", "THE METHODOLOGY OF TRIALS"),
            ("the outcome", "THE OUTCOMES WERE"),
        ],
    )
    def test_only_a_section_label_is_ignored(self, quote: str, source: str) -> None:
        assert not quote_in_source(quote, source)

    def test_inline_markup_matches_either_way(self) -> None:
        # The server keeps PubMed's inline tags; E-utilities XML text drops them.
        tagged = "a highly selective α<sub>2</sub> adrenoceptor agonist at 0.4 μg kg<sup>-1</sup> h<sup>-1</sup>"
        plain = "a highly selective α2 adrenoceptor agonist at 0.4 μg kg-1 h-1"
        assert quote_in_source(plain, tagged)
        assert quote_in_source(tagged, plain)
        assert quote_in_source("p&lt;0.05", "difference (p<0.05) in delirium")
        assert normalize_text("p<0.05 and <b>bold</b> <in vitro>") == "p<0.05 and bold <in vitro>"

    def test_normalize_text_folds_case_dashes_quotes_and_space(self) -> None:
        assert normalize_text("  A–B “C”  ") == 'a-b "c"'

    def test_number_must_be_a_whole_number_of_the_text(self) -> None:
        assert number_in_text(1204, "A total of 1,204 patients")
        assert number_in_text(1204, "A total of 1 204 patients")
        assert not number_in_text(120, "A total of 1,204 patients")
        assert not number_in_text(35, "odds ratio 0.35")
        assert not number_in_text(True, "1 patient")
        assert not number_in_text(0, "0 events")
        assert not number_in_text("1204", "1204 patients")


class TestQuoteProblem:
    #: PMID 33301246, three of its sentences.
    SOURCE = (
        "The primary end points were efficacy of the vaccine against laboratory-confirmed Covid-19 and safety. "
        "BNT162b2 was 95% effective in preventing Covid-19 (95% credible interval, 90.3 to 97.6). "
        "The incidence of serious adverse events was low and was similar in the vaccine and placebo groups."
    )

    @pytest.mark.parametrize(
        ("quote", "says"),
        [
            (
                "BNT162b2 was 95% effective in preventing Covid-19 [...] and mortality was reduced by half",
                'of its 2 parts, 1 not there: "and mortality was reduced by half" (nothing there is like it)',
            ),
            (
                "The primary end points were efficacy of the vaccine against laboratory-confirmed Covid-19 and safety, "
                "which were assessed in all participants who had no evidence of prior infection before day 7",
                'and safety."; not there: "which were assessed in all participants who had no evidence of prior '
                'infection before day 7"',
            ),
            (
                "similar in the vaccine and placebo groups ... BNT162b2 was 95% effective",
                "its parts are there, but not in this order",
            ),
            (
                "The incidence of serious adverse events was low and was similar in the vaccine and placebo groups. "
                "BNT162b2 was 95% effective in preventing Covid-19",
                "its parts are there, but not together in this order",
            ),
            (
                "The incidence of serious adverse events was low and was similar in the vaccine and placebo groups. "
                "BNT162b2 was 95% effective in preventing Covid-19 (95% credible interval, 90.3 to 97.6), and it "
                "halved mortality in all age groups, in men and in women, during one year of follow-up",
                '90.3 to 97.6)."; not there: "and it halved mortality in all age groups, in men and in women, during '
                'one year of follow-up"',
            ),
            (
                "laboratory-confirmed Covid-19: similar in the vaccine and placebo groups after one year, "
                "when the last of the participants had been seen",
                'at another place: "laboratory-confirmed Covid-19:"; not there: "after one year, when',
            ),
            ("Mortality was halved in the treated patients", "nothing there is like it"),
        ],
    )
    def test_the_part_that_is_there_is_told_from_the_part_that_is_not(self, quote: str, says: str) -> None:
        assert says in quote_problem(quote, self.SOURCE)


class TestEvidenceCheckService:
    async def test_grounded_answer_passes(self) -> None:
        searcher = FakeSearcher({"1": _row("1"), "2": _row("2")})
        report = await EvidenceCheckService(searcher).check(
            [EvidenceItem("1", "A total of 1,204 patients were randomised", 1204), EvidenceItem("2")],
            expected_pmids=["1", "2"],
        )
        assert report.passed
        assert report.to_dict()["coverage"] == {"expected": 2, "missing": [], "outside": [], "duplicates": []}
        assert searcher.calls == [["1", "2"]]

    async def test_reports_each_problem_against_its_item(self) -> None:
        searcher = FakeSearcher({"1": _row("1"), "2": _row("2")})
        report = await EvidenceCheckService(searcher).check(
            [
                EvidenceItem("1", "Delirium was halved in 1,204 patients", label="row 1"),
                EvidenceItem("2", "A total of 1,204 patients were randomised", 1200),
                EvidenceItem("2", number=23),
                EvidenceItem("doi:10.1/x"),
                EvidenceItem("99"),
            ]
        )
        items = report.to_dict()["items"]
        problems = {(item["index"], item["pmid"]): list(item["problems"]) for item in items if item["problems"]}
        assert problems == {
            (1, "1"): ["quote is not verbatim in the PubMed title or abstract, and nothing there is like it"],
            (2, "2"): ["number 1200 does not appear in its quote"],
            (3, "2"): ["number has no quote to check it against"],
            (4, "doi:10.1/x"): ["not a PubMed ID"],
        }
        assert report.unknown_pmids == ["99"]
        assert items[0]["label"] == "row 1"
        assert [(item["quote"], item["number"]) for item in items] == [
            ("fail", "not_given"),
            ("ok", "fail"),
            ("not_given", "not_checked"),
            ("not_given", "not_given"),
            ("not_given", "not_given"),
        ]
        assert [item["in_pubmed"] for item in items] == [True, True, True, False, False]
        assert not report.passed

    async def test_coverage_against_an_expected_set(self) -> None:
        searcher = FakeSearcher({pmid: _row(pmid) for pmid in ("1", "2", "3")})
        report = await EvidenceCheckService(searcher).check(
            [EvidenceItem("1"), EvidenceItem("1"), EvidenceItem("3")], expected_pmids=["1", " 2 ", "2"]
        )
        assert (report.expected, report.missing, report.outside, report.duplicates) == (2, ["2"], ["3"], ["1"])
        assert not report.passed

    async def test_retracted_records_and_cited_notices_are_flagged(self) -> None:
        searcher = FakeSearcher(
            {
                "1": _row("1", publication_types=["Journal Article", "Retracted Publication"]),
                "2": _row("2", publication_types=["Retraction of Publication"]),
                "3": _row("3", publication_types=["Journal Article"], comments_corrections=[]),
            }
        )
        report = await EvidenceCheckService(searcher).check([EvidenceItem("1"), EvidenceItem("2"), EvidenceItem("3")])
        assert report.flagged == [{"pmid": "1", "status": "retracted"}, {"pmid": "2", "status": "notice_record"}]
        assert not report.passed

    @pytest.mark.parametrize("link", ["UpdateOf", "RepublishedFrom", "CorrectedandRepublishedFrom"])
    async def test_a_newer_version_of_an_article_is_not_a_notice(self, link: str) -> None:
        # PMID 30073665, a Cochrane review that updates its 2013 version.
        review = _row(
            "30073665",
            publication_types=["Journal Article", "Meta-Analysis", "Systematic Review"],
            comments_corrections=[{"ref_type": link, "pmid": "23450531"}],
        )
        report = await EvidenceCheckService(FakeSearcher({"30073665": review})).check([EvidenceItem("30073665")])
        assert report.passed
        assert "NOTICE RECORD" not in await _capture_tool(FakeSearcher({"30073665": review}))(
            items=[EvidenceItemInput(pmid="30073665")]
        )

    async def test_rejects_empty_and_oversized_answers(self) -> None:
        service = EvidenceCheckService(FakeSearcher({}))
        with pytest.raises(EvidenceCheckInputError):
            await service.check([])
        with pytest.raises(EvidenceCheckInputError):
            await service.check([EvidenceItem(str(i)) for i in range(MAX_CHECK_ITEMS + 1)])


def _capture_tool(searcher: Any) -> Any:
    tools: dict[str, Any] = {}
    mcp = MagicMock()

    def _tool(*_args: Any, **_kwargs: Any) -> Any:
        def _decorator(func: Any) -> Any:
            tools[func.__name__] = func
            return func

        return _decorator

    mcp.tool = _tool
    register_evidence_check_tools(mcp, searcher)
    return tools["evidence_check"]


class TestEvidenceCheckTool:
    async def test_json_and_markdown_reports(self) -> None:
        tool = _capture_tool(FakeSearcher({"1": _row("1", publication_types=["Retracted Publication"])}))
        items = [EvidenceItemInput(pmid="1", quote="not in the abstract", label="row 1")]
        payload = json.loads(await tool(items=items, expected_pmids=["1", "2"], output_format="json"))
        assert payload["tool"] == "evidence_check"
        assert payload["passed"] is False
        assert payload["coverage"]["missing"] == ["2"]
        assert payload["scope"] == "quotes are matched against PubMed titles and abstracts"

        text = await tool(items=items, expected_pmids=["1", "2"])
        assert "problems found" in text
        assert "1. PMID 1 (row 1): FAIL: quote is not verbatim" in text
        assert "1. PMID abc: FAIL: not a PubMed ID" in await tool(items=[EvidenceItemInput(pmid="abc")])
        assert "integrity RETRACTED" in text
        assert "Expected but not cited: 2" in text

    async def test_every_item_has_a_line_and_corrections_name_their_notice(self) -> None:
        corrected = _row("2", comments_corrections=[{"ref_type": "ErratumIn", "pmid": "20"}])
        rows = {
            "1": _row("1", comments_corrections=[]),
            "2": corrected,
            "20": {"pmid": "20", "title": "Erratum to <b>sedation</b> table 2.", "year": "2021"},
        }
        text = await _capture_tool(FakeSearcher(rows))(
            items=[
                EvidenceItemInput(pmid="1", quote="1,204 patients", number=1204),
                EvidenceItemInput(pmid="2"),
                EvidenceItemInput(pmid="99"),
            ]
        )
        assert "1. PMID 1: quote ok; number ok; integrity none found" in text
        # A correction is shown but does not fail the item; provider text stays inert Markdown.
        assert "2. PMID 2: quote not given; integrity corrected: 20 2021" in text and "<b>" not in text
        assert "3. PMID 99: FAIL: no such record in PubMed" in text
        assert "1 of 3 items failed: item 3\n" in text

    async def test_upstream_failure_is_a_retryable_error_not_a_verdict(self) -> None:
        class Failing:
            async def fetch_details(self, pmids: list[str], **_: Any) -> list[dict[str, Any]]:
                raise TimeoutError

        tool = _capture_tool(Failing())
        payload = json.loads(await tool(items=[EvidenceItemInput(pmid="1")], output_format="json"))
        assert "passed" not in payload
        assert "Retry the same call" in json.dumps(payload)

    def test_input_items_reject_unknown_fields(self) -> None:
        with pytest.raises(ValidationError):
            EvidenceItemInput(pmid="1", quote="x", source="full text")  # type: ignore[call-arg]
