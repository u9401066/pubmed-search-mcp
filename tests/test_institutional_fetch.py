"""Tests for institutional_fetch (Phase 1 direct + Phase 2 EZproxy)."""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest

from pubmed_search.infrastructure.sources import institutional_fetch as ifetch
from pubmed_search.infrastructure.sources.institutional_extract import _OutlineParser, read_page
from pubmed_search.infrastructure.sources.institutional_fetch import (
    AccessDiagnosis,
    EZProxyConfig,
    ProbeResult,
    _normalize_cookies,
    classify_content,
    diagnose_access,
    load_cookies,
    probe_direct,
    probe_ezproxy,
    rewrite_to_ezproxy,
    safe_url_preview,
)

# ---------------------------------------------------------------------------
# rewrite_to_ezproxy
# ---------------------------------------------------------------------------


class TestRewriteToEzproxy:
    def test_rewrites_sciencedirect(self):
        out = rewrite_to_ezproxy(
            "https://www.sciencedirect.com/science/article/pii/S0001",
            "ezproxy.lib.ntu.edu.tw",
        )
        assert out == ("https://www-sciencedirect-com.ezproxy.lib.ntu.edu.tw/science/article/pii/S0001")

    def test_preserves_query_and_path(self):
        out = rewrite_to_ezproxy(
            "https://link.springer.com/article/10.1007/x?foo=1",
            "ez.example.edu",
        )
        assert out is not None
        assert "link-springer-com.ez.example.edu" in out
        assert "foo=1" in out

    def test_strips_leading_dot_and_trailing_slash(self):
        out = rewrite_to_ezproxy("https://a.b.com/x", ".ez.example.edu/")
        assert out is not None
        assert "a-b-com.ez.example.edu" in out

    def test_returns_none_for_non_http(self):
        assert rewrite_to_ezproxy("ftp://example.com/x", "ez.example.edu") is None
        assert rewrite_to_ezproxy("not a url", "ez.example.edu") is None

    def test_returns_none_when_no_proxy_host(self):
        assert rewrite_to_ezproxy("https://x.com/", "") is None


# ---------------------------------------------------------------------------
# _normalize_cookies
# ---------------------------------------------------------------------------


class TestNormalizeCookies:
    def test_array_form(self):
        raw = [
            {"name": "ezproxy", "value": "abc", "domain": ".x.edu"},
            {"name": "JSESSIONID", "value": "xyz"},
            {"value": "no-name"},  # ignored
        ]
        assert _normalize_cookies(raw) == {"ezproxy": "abc", "JSESSIONID": "xyz"}

    def test_storage_state_form(self):
        raw = {"cookies": [{"name": "a", "value": "1"}]}
        assert _normalize_cookies(raw) == {"a": "1"}

    def test_flat_dict_form(self):
        assert _normalize_cookies({"a": "1", "b": 2}) == {"a": "1", "b": "2"}

    def test_garbage_returns_empty(self):
        assert _normalize_cookies(None) == {}
        assert _normalize_cookies("string") == {}


# ---------------------------------------------------------------------------
# load_cookies
# ---------------------------------------------------------------------------


class TestLoadCookies:
    def test_load_from_file(self, tmp_path):
        f = tmp_path / "cookies.json"
        f.write_text(json.dumps([{"name": "a", "value": "1"}]), encoding="utf-8")
        assert load_cookies(cookie_file=str(f)) == {"a": "1"}

    def test_load_from_string(self):
        assert load_cookies(cookie_string="a=1; b=2 ; c=") == {"a": "1", "b": "2", "c": ""}

    def test_file_takes_precedence_then_string_adds(self, tmp_path):
        f = tmp_path / "c.json"
        f.write_text(json.dumps({"a": "from-file"}), encoding="utf-8")
        out = load_cookies(cookie_file=str(f), cookie_string="b=from-string")
        assert out == {"a": "from-file", "b": "from-string"}

    def test_missing_file_returns_empty(self):
        assert load_cookies(cookie_file="/nonexistent/path.json") == {}

    def test_invalid_json_returns_empty(self, tmp_path):
        f = tmp_path / "bad.json"
        f.write_text("{not json", encoding="utf-8")
        assert load_cookies(cookie_file=str(f)) == {}


PAGES = Path(__file__).parent / "fixtures" / "publisher_pages"
ARTICLE_PAGE = (PAGES / "article_mmwr.html").read_bytes()


# ---------------------------------------------------------------------------
# classify_content
# ---------------------------------------------------------------------------


class TestClassifyContent:
    def test_empty(self):
        assert classify_content("text/html", b"") == "empty"

    def test_pdf_by_content_type(self):
        assert classify_content("application/pdf", b"any") == "unknown"

    def test_pdf_by_magic_bytes(self):
        assert classify_content("application/octet-stream", b"%PDF-1.4\nfoo") == "pdf"

    def test_paywall(self):
        body = b"<html><body>" + b"x" * 100 + b"please purchase access to view" + b"</body></html>"
        assert classify_content("text/html", body) == "paywall"

    def test_login_required(self):
        body = b"<html>" + b"sign in via your institution" + b"</html>"
        assert classify_content("text/html", body) == "login_required"

    def test_paywall_beats_fulltext_signals(self):
        body = (
            b"<html><article>"
            + b"x" * 5000
            + b" full text content "
            + b"purchase access to read more"
            + b"</article></html>"
        )
        assert classify_content("text/html", body) == "paywall"

    def test_fulltext_requires_min_length(self):
        # Has fulltext phrase but body too short
        body = b"<html><article>short</article></html>"
        assert classify_content("text/html", body) == "unknown"

    def test_fulltext_html(self):
        assert classify_content("text/html", ARTICLE_PAGE) == "fulltext_html"

    def test_a_long_page_without_the_body_is_not_the_article(self):
        """Such pages were taken for the article because of their length and a word such as "full text"."""
        for name in ("arxiv", "cambridge"):
            page = (PAGES / f"abstract_page_{name}.html").read_bytes()
            page += b"<p>Full text. <a href='https://doi.org/10.1000/x'>doi.org/10.1000/x</a></p>" * 50
            assert classify_content("text/html", page) == "abstract_page", name
        assert classify_content("text/html", b"<p>" + b"full text references " * 500 + b"</p>") == "undecided_page"

    def test_authors_and_an_abstract_without_a_heading_are_no_body(self):
        """The page of 10.3171/2021.4.JNS21246 has 20 addresses and an abstract with four headings of its own."""
        page = (PAGES / "abstract_page_thejns.html").read_bytes()
        assert classify_content("text/html", page) == "abstract_page"

    def test_a_title_may_begin_like_the_heading_of_a_side_section(self):
        page = (PAGES / "article_frontiers.html").read_text(encoding="utf-8")
        title = "Response rates in low-stakes testing"
        assert classify_content("text/html", page.encode()) == "fulltext_html"
        for other in (
            "Financial literacy",
            "Shared decisions",
            "Reference values",
            "Data",
            "Access to care",
            "Summary",
        ):
            assert classify_content("text/html", page.replace(title, other).encode()) == "fulltext_html", other

    @pytest.mark.parametrize(
        ("name", "kind"),
        [
            ("Data analysis", "body"),
            ("Response to treatment", "body"),
            ("Access to health care", "body"),
            ("Reference standard", "body"),
            ("Search strategy", "body"),
            ("Shared decision making", "body"),
            ("Supporting teachers", "body"),
            ("Financial burden", "body"),
            ("Data availability statement", "side"),
            ("Access options", "side"),
            ("References (35)", "side"),
            ("Share this article", "side"),
            ("Funding", "side"),
            ("Ethics approval", "side"),
            ("Cited by", "side"),
        ],
    )
    def test_a_section_is_beside_the_article_by_its_whole_heading(self, name, kind):
        parser = _OutlineParser()
        parser.feed(f"<h2>{name}</h2>")
        assert parser.sections[-1].kind == kind

    def test_an_article_without_sections_or_abstract_is_read_and_a_short_one_is_undecided(self):
        """The editorial 10.3389/feduc.2023.1291024 was said to be only an abstract."""
        page = (PAGES / "editorial_frontiers.html").read_bytes()
        assert classify_content("text/html", page) == "fulltext_html"
        cut = page.index(b"The second paper")
        assert classify_content("text/html", page[:cut] + page[page.index(b"<h2>Statements") :]) == "undecided_page"

    def test_a_description_of_the_page_need_not_be_its_abstract(self):
        """That of 10.3389/fpubh.2024.1516102 repeats the last paragraph of the editorial."""
        page = (PAGES / "editorial_frontiers.html").read_text(encoding="utf-8")
        last = page[
            page.index("The final research article") : page.index("</p>", page.index("The final research article"))
        ]
        page = page.replace("<title>", f'<meta name="description" content="{last}"><title>')
        assert classify_content("text/html", page.encode()) == "fulltext_html"

    def test_a_letter_may_go_on_below_its_abstract_without_a_heading(self):
        """As those of Emerging Infectious Diseases do, for example 10.3201/eid2912.231114."""
        letter = b"<h3>Abstract</h3>" + b"<p>" + b"We sequenced isolates from urine in 2015. " * 12 + b"</p>"
        rest = b"<p>" + b"Most isolates were from the south of the country. " * 20 + b"</p>"
        assert classify_content("text/html", letter + b"<h3>References</h3>") == "abstract_page"
        assert classify_content("text/html", letter + rest * 4 + b"<h3>References</h3>") == "fulltext_html"

    def test_a_letter_may_stand_below_a_general_heading(self):
        """As that of 10.1017/S0033291719003635, whose text follows "Information"."""
        head = b"<h1>The benefit of directly comparing both</h1><h2>Abstract</h2>"
        head += b"<p>An abstract is not available for this content. As you have access, full HTML is provided.</p>"
        prose = b"<p>" + b"Diagnosis-based approaches run counter to these principles. " * 30 + b"</p>"
        end = b"<h2>References</h2>"
        assert classify_content("text/html", head + b"<h2>Information</h2>" + prose * 3 + end) == "fulltext_html"
        assert classify_content("text/html", head + b"<h2>Information</h2>" + prose + end) == "undecided_page"

    def test_a_short_letter_with_its_references_is_read(self):
        """Those of 10.3171/2025.1.SPINE241670 and 10.3171/2024.3.FOCUS24174 had to be opened by hand."""
        title = b"<title>Letter to the Editor. Michael Jackson</title><h1>Letter to the Editor. Michael Jackson</h1>"
        texts = [b"<p>" + b"We were intrigued by this article about the spine. " * 10 + b"</p>"] * 4
        references = b"<h2>Disclosures</h2><p>None.</p><h2>References</h2><ol><li>1</li></ol>"
        letter = title + b"".join(texts)
        assert classify_content("text/html", letter + references) == "fulltext_html"
        for name, page in {
            "without references": letter,
            "too short": title + b"".join(texts[:2]) + references,
            "offered for sale": letter + references + b"<a>Purchase PDF</a>",
            "an abstract with labels": title
            + b"".join(text.replace(b"<p>", b"<p>" + name) for text, name in zip(texts, (b"Aims: ", b"Results: ")))
            + texts[2]
            + references,
            "an abstract with headings": title
            + b"".join(b"<h2>" + name + b"</h2>" + texts[0] for name in (b"Aims", b"Methods", b"Results"))
            + references,
        }.items():
            assert read_page(page).shows == "undecided", name

    def test_a_title_the_page_cuts_short_is_still_the_title(self):
        """Ovid shows 31404045 so, a whole editorial of 3,300 characters."""
        shown = "Mobile health at critical moments: how bold is"
        head = f'<title></title><meta property="og:title" content="{shown}... : JBI Database of Reviews"/>'
        body = "<p>" + "There is increasing ownership of mobile phones in every country. " * 9 + "</p>"
        rest = body * 3 + "<h2>References</h2><h2>1.</h2><h2>Related Articles</h2>"
        assert read_page(f"{head}<h1>{shown} global health?</h1>{rest}".encode()).shows == "article"
        assert read_page(f"{head}<h1>Mobile health</h1>{rest}".encode()).shows == "undecided"
        cut_early = head.replace(shown, "Mobile health")
        assert read_page(f"{cut_early}<h1>{shown} global health?</h1>{rest}".encode()).shows == "undecided"

    @pytest.mark.parametrize("opening", ["To the Editor: ", "Dear Editor, ", "In Response: "])
    def test_a_letter_to_the_editor_may_be_shorter_still(self, opening):
        """As 38836868, with 1,323 characters, and 35730168, in a single paragraph."""
        title = "<title>Edible gummies: reply to Goldman</title><h1>Edible gummies: reply to Goldman</h1>"
        text = "we welcome future research on the efficacy of these standardized doses. " * 16
        references = "<h2>References (3)</h2><ol><li>1</li></ol>"
        assert read_page(f"{title}<p>{opening}{text}</p>{references}".encode()).shows == "article"
        for name, page in {
            "no salutation": f"{title}<p>{text}</p>{references}",
            "without references": f"{title}<p>{opening}{text}</p>",
            "too short": f"{title}<p>{opening}{text[:800]}</p>{references}",
            "an abstract": f"{title}<h2>Abstract</h2><p>{text[:400]}</p><h2>Text</h2><p>{opening}{text}</p>{references}",
            "offered for sale": f"{title}<p>{opening}{text}</p>{references}<a>Purchase PDF</a>",
        }.items():
            assert read_page(page.encode()).shows == "undecided", name

    @pytest.mark.parametrize("name", ["<h2>{}</h2><p>", "<p>{}: "])
    def test_a_page_that_sells_the_article_shows_no_more_than_an_abstract(self, name):
        """As those of 10.1302/0301-620X.106B10.BJJ-2023-1454.R1 (headings) and of psychiatrist.com (labels)."""
        page = "<h1>Predicting recurrence of instability</h1><h3>Abstract</h3><h2>Article</h2>"
        for section in ("Aims", "Methods", "Results", "Conclusions"):
            page += name.format(section) + "The rate of recurrence was high in both of the groups. " * 7 + "</p>"
        page += "<h2>References</h2>"
        assert read_page(page.encode()).shows == "undecided"
        assert read_page(page.encode() + b"<a>Access through your institution</a>").shows == "abstract"

    def test_an_open_article_may_have_links_to_log_in_or_buy(self):
        page = ARTICLE_PAGE + b"<a>Sign in via your institution</a> <a>Purchase PDF</a>"
        assert classify_content("text/html", page) == "fulltext_html"

    def test_section_names_that_are_no_headings_count(self):
        prose = b"<p>" + b"Delirium was assessed twice a day by trained staff. " * 30 + b"</p>"
        spans = b"<h2>A trial</h2><div><span>Methods</span></div>" + prose + b"<div>Results</div>" + prose
        assert classify_content("text/html", spans) == "undecided_page"
        assert classify_content("text/html", spans + prose) == "fulltext_html"
        abstract = b"<h2>Abstract</h2><h3>Methods</h3>" + prose * 2 + b"<h3>Results</h3>" + prose
        assert classify_content("text/html", abstract) == "abstract_page"

    def test_non_html_unknown(self):
        assert classify_content("application/json", b'{"a":1}') == "unknown"


# ---------------------------------------------------------------------------
# EZProxyConfig
# ---------------------------------------------------------------------------


class TestEZProxyConfig:
    def test_is_configured_false_by_default(self):
        cfg = EZProxyConfig()
        assert cfg.is_configured is False

    def test_is_configured_true_when_all_set(self):
        cfg = EZProxyConfig(
            proxy_host="ez.x.edu",
            cookie_file="/tmp/c.json",
            enabled=True,
        )
        assert cfg.is_configured is True

    def test_is_configured_requires_enabled(self):
        cfg = EZProxyConfig(proxy_host="ez.x.edu", cookie_string="a=1", enabled=False)
        assert cfg.is_configured is False

    def test_from_env_reads_settings(self):
        fake_settings = MagicMock()
        fake_settings.ezproxy_host = "ez.x.edu"
        fake_settings.ezproxy_cookie_file = "/tmp/c.json"
        fake_settings.ezproxy_cookie = ""
        fake_settings.ezproxy_enabled = True
        with patch.object(ifetch, "load_settings", return_value=fake_settings):
            cfg = EZProxyConfig.from_env()
        assert cfg.proxy_host == "ez.x.edu"
        assert cfg.enabled is True
        assert cfg.is_configured is True


# ---------------------------------------------------------------------------
# probe_direct  (mock _probe_url)
# ---------------------------------------------------------------------------


def _make_response(*, status: int = 200, body: bytes = b"", content_type: str = "text/html") -> httpx.Response:
    """Build a synthetic httpx.Response anchored to a real URL."""
    request = httpx.Request("GET", "https://publisher.example/article/1")
    return httpx.Response(
        status_code=status,
        headers={"content-type": content_type},
        content=body,
        request=request,
    )


class TestProbeDirect:
    async def test_no_doi_returns_error(self):
        result = await probe_direct("")
        assert result.attempted is True
        assert result.success is False
        assert result.error == "no DOI"

    async def test_fulltext_success(self):
        big_body = ARTICLE_PAGE
        fake_resp = _make_response(status=200, body=big_body)

        async def fake_probe(url, *, cookies=None, timeout=15.0):
            return fake_resp, [url], None

        with patch.object(ifetch, "_probe_url", side_effect=fake_probe):
            result = await probe_direct("10.1000/test")

        assert result.attempted is True
        assert result.success is True
        assert result.content_class == "fulltext_html"
        assert result.status_code == 200
        assert "directly" in (result.advice or "").lower()

    async def test_paywall_failure_has_advice(self):
        body = b"<html>" + b"x" * 200 + b"purchase access to this article</html>"
        fake_resp = _make_response(status=200, body=body)

        async def fake_probe(url, *, cookies=None, timeout=15.0):
            return fake_resp, [url], None

        with patch.object(ifetch, "_probe_url", side_effect=fake_probe):
            result = await probe_direct("10.1000/test")

        assert result.success is False
        assert result.content_class == "paywall"
        assert "vpn" in (result.advice or "").lower() or "ezproxy" in (result.advice or "").lower()

    async def test_network_error_recorded(self):
        async def fake_probe(url, *, cookies=None, timeout=15.0):
            return None, [], "Timeout: too slow"

        with patch.object(ifetch, "_probe_url", side_effect=fake_probe):
            result = await probe_direct("10.1000/test")

        assert result.success is False
        assert "Timeout" in (result.error or "")
        assert result.advice  # has remediation hint

    async def test_doi_url_with_redirect_query_is_rejected_before_fetch(self):
        malicious = "https://doi.org/10.1000/test?url=http%3A%2F%2F127.0.0.1%2Finternal"
        with patch.object(ifetch, "_probe_url", AsyncMock()) as probe:
            result = await probe_direct(malicious)

        assert result.success is False
        assert result.error == "invalid DOI"
        probe.assert_not_awaited()


# ---------------------------------------------------------------------------
# probe_ezproxy
# ---------------------------------------------------------------------------


class TestProbeEzproxy:
    async def test_not_configured(self):
        cfg = EZProxyConfig()  # disabled
        result = await probe_ezproxy("10.1000/x", config=cfg)
        assert result.attempted is False
        assert result.success is False
        assert "not configured" in (result.error or "").lower()

    async def test_missing_cookies(self, tmp_path):
        # Configured but cookie file is empty/garbage
        empty = tmp_path / "empty.json"
        empty.write_text("[]", encoding="utf-8")
        cfg = EZProxyConfig(
            proxy_host="ez.x.edu",
            cookie_file=str(empty),
            enabled=True,
        )

        async def fake_probe(url, *, cookies=None, timeout=15.0):
            # DOI resolves to a publisher URL
            return _make_response(status=200, body=b"redirected"), [url], None

        with patch.object(ifetch, "_probe_url", side_effect=fake_probe):
            result = await probe_ezproxy("10.1000/x", config=cfg)

        assert result.attempted is True
        assert result.success is False
        assert "cookies" in (result.error or "").lower()

    async def test_success_with_cookies(self, tmp_path):
        cookies_file = tmp_path / "c.json"
        cookies_file.write_text(
            json.dumps([{"name": "session", "value": "abc", "domain": ".ez.x.edu", "path": "/"}]),
            encoding="utf-8",
        )
        cfg = EZProxyConfig(
            proxy_host="ez.x.edu",
            cookie_file=str(cookies_file),
            enabled=True,
        )

        big_body = ARTICLE_PAGE
        call_count = {"n": 0}

        async def fake_probe(url, *, cookies=None, timeout=15.0):
            call_count["n"] += 1
            if call_count["n"] == 1:
                # Step 1: DOI -> publisher URL (no cookies expected)
                return _make_response(status=200, body=b""), [url], None
            # Step 2: EZproxy URL with replayed cookies
            assert cookies and cookies.get("session") == "abc"
            return _make_response(status=200, body=big_body), [url], None

        with patch.object(ifetch, "_probe_url", side_effect=fake_probe):
            result = await probe_ezproxy("10.1000/x", config=cfg)

        assert result.attempted is True
        assert result.success is True
        assert result.content_class == "fulltext_html"
        assert call_count["n"] == 2


# ---------------------------------------------------------------------------
# diagnose_access
# ---------------------------------------------------------------------------


class TestDiagnoseAccess:
    async def test_no_doi_only_openurl(self):
        with patch(
            "pubmed_search.infrastructure.sources.openurl.get_openurl_link",
            return_value="https://library.x.edu/openurl?pmid=1",
        ):
            diag = await diagnose_access(pmid="12345", doi=None)

        assert isinstance(diag, AccessDiagnosis)
        assert diag.doi is None
        assert diag.openurl is not None
        assert diag.probes == []
        assert "No DOI" in diag.summary

    async def test_success_via_direct(self):
        good = ProbeResult(
            path="direct",
            attempted=True,
            success=True,
            status_code=200,
            content_class="fulltext_html",
        )
        ezfail = ProbeResult(path="ezproxy", attempted=False, error="EZproxy not configured")

        with (
            patch.object(ifetch, "probe_direct", AsyncMock(return_value=good)),
            patch.object(ifetch, "probe_ezproxy", AsyncMock(return_value=ezfail)),
            patch(
                "pubmed_search.infrastructure.sources.openurl.get_openurl_link",
                return_value=None,
            ),
        ):
            diag = await diagnose_access(doi="10.1000/x")

        assert diag.recommended_path == "direct"
        assert "direct" in diag.summary.lower()
        assert len(diag.probes) == 2

    async def test_all_fail_recommends_openurl(self):
        d = ProbeResult(path="direct", attempted=True, success=False, advice="paywall hit")
        e = ProbeResult(path="ezproxy", attempted=False, error="EZproxy not configured")

        with (
            patch.object(ifetch, "probe_direct", AsyncMock(return_value=d)),
            patch.object(ifetch, "probe_ezproxy", AsyncMock(return_value=e)),
            patch(
                "pubmed_search.infrastructure.sources.openurl.get_openurl_link",
                return_value="https://library.x.edu/openurl?doi=10.1000/x",
            ),
        ):
            diag = await diagnose_access(doi="10.1000/x")

        # ezproxy was not attempted, so fallback summary picks direct probe advice
        assert diag.recommended_path in {"openurl", "direct"}
        assert diag.openurl is not None

    async def test_respects_try_flags(self):
        with (
            patch.object(ifetch, "probe_direct", AsyncMock()) as md,
            patch.object(ifetch, "probe_ezproxy", AsyncMock()) as me,
            patch(
                "pubmed_search.infrastructure.sources.openurl.get_openurl_link",
                return_value=None,
            ),
        ):
            await diagnose_access(doi="10.1000/x", try_direct=False, try_ezproxy=False)

        md.assert_not_called()
        me.assert_not_called()


# ---------------------------------------------------------------------------
# safe_url_preview
# ---------------------------------------------------------------------------


class TestSafeUrlPreview:
    def test_empty(self):
        assert safe_url_preview(None) == ""
        assert safe_url_preview("") == ""

    def test_strips_control_chars(self):
        assert safe_url_preview("https://x.com/\x00\x07/y?token=secret") == "[invalid URL]"

    def test_truncates(self):
        long = "https://x.com/" + "a" * 200
        out = safe_url_preview(long, max_len=50)
        assert out == "https://x.com/…"
        assert out.endswith("…")


# ---------------------------------------------------------------------------
# OpenURL fallback emits access_mode
# ---------------------------------------------------------------------------


class TestFallbackAccessMode:
    def test_pmc_is_open_access(self):
        from pubmed_search.infrastructure.sources.openurl import (
            get_fulltext_link_with_fallback,
        )

        result = get_fulltext_link_with_fallback(
            {"pmid": "1", "pmc_id": "PMC123", "doi": "10.1/x"},
            include_openurl=False,
        )
        assert result["access_mode"] == "open_access"
        # DOI gets pushed into alternatives with publisher_direct mode
        assert any(alt.get("access_mode") == "publisher_direct" for alt in result.get("alternatives", []))

    def test_doi_only_is_publisher_direct(self):
        from pubmed_search.infrastructure.sources.openurl import (
            get_fulltext_link_with_fallback,
        )

        result = get_fulltext_link_with_fallback(
            {"pmid": "1", "doi": "10.1/x"},
            include_openurl=False,
        )
        assert result["access_mode"] == "publisher_direct"


# ---------------------------------------------------------------------------
# fetch_direct / fetch_ezproxy (body-returning probes)
# ---------------------------------------------------------------------------


class TestFetchDirect:
    async def test_returns_body_on_success(self):
        body = ARTICLE_PAGE
        fake_resp = _make_response(status=200, body=body)

        async def fake_probe(url, *, cookies=None, timeout=15.0):
            return fake_resp, [url], None

        with patch.object(ifetch, "_probe_url", side_effect=fake_probe):
            result = await ifetch.fetch_direct("10.1000/x")

        assert result.success is True
        assert result.body == body
        assert result.content_type == "text/html"

    async def test_default_probe_direct_does_not_keep_body(self):
        body = b"<html><article>" + b"x" * 5000 + b" References</article></html>"
        fake_resp = _make_response(status=200, body=body)

        async def fake_probe(url, *, cookies=None, timeout=15.0):
            return fake_resp, [url], None

        with patch.object(ifetch, "_probe_url", side_effect=fake_probe):
            result = await probe_direct("10.1000/x")

        # Diagnostic probe must never carry the body field
        assert result.body is None

    async def test_to_dict_excludes_body(self):
        body = b"<html><article>" + b"x" * 5000 + b" References</article></html>"
        fake_resp = _make_response(status=200, body=body)

        async def fake_probe(url, *, cookies=None, timeout=15.0):
            return fake_resp, [url], None

        with patch.object(ifetch, "_probe_url", side_effect=fake_probe):
            result = await ifetch.fetch_direct("10.1000/x")

        as_dict = result.to_dict()
        assert "body" not in as_dict
        assert "resolved_url" not in as_dict


class TestFetchEzproxy:
    async def test_returns_body_on_success(self, tmp_path):
        cookie_file = tmp_path / "cookies.json"
        cookie_file.write_text(json.dumps([{"name": "EZP", "value": "abc", "domain": ".ezp.example.edu", "path": "/"}]))
        cfg = EZProxyConfig(
            proxy_host="ezp.example.edu",
            cookie_file=str(cookie_file),
            cookie_string="",
            enabled=True,
        )

        body = ARTICLE_PAGE
        fake_resp = _make_response(status=200, body=body)

        async def fake_probe(url, *, cookies=None, timeout=15.0):
            return fake_resp, [url], None

        with patch.object(ifetch, "_probe_url", side_effect=fake_probe):
            result = await ifetch.fetch_ezproxy("10.1000/x", config=cfg)

        assert result.success is True
        assert result.body == body


# ---------------------------------------------------------------------------
# InstitutionalFulltextClient
# ---------------------------------------------------------------------------


class TestInstitutionalFulltextClient:
    async def test_direct_success_returns_text(self):
        from pubmed_search.infrastructure.sources.institutional_fulltext import (
            InstitutionalFulltextClient,
        )

        body = b"<html><body><article>" + (b"Lorem ipsum dolor sit amet. " * 100) + b"</article></body></html>"
        probe = ProbeResult(
            path="direct",
            attempted=True,
            success=True,
            final_url="https://publisher.example/x",
            status_code=200,
            content_class="fulltext_html",
            body=body,
            content_type="text/html",
        )

        with patch(
            "pubmed_search.infrastructure.sources.institutional_fulltext.fetch_direct",
            AsyncMock(return_value=probe),
        ):
            client = InstitutionalFulltextClient(config=EZProxyConfig(proxy_host="", cookie_file="", cookie_string=""))
            outcome = await client.get_fulltext_by_doi("10.1000/x")

        assert outcome.success is True
        assert outcome.source_used == "direct"
        assert outcome.text is not None
        assert "Lorem ipsum" in outcome.text

    @pytest.mark.parametrize(
        ("name", "phrase", "doi", "status", "expected"),
        [
            ("arxiv", "", "10.48550/arXiv.1706.03762", 200, "abstract"),
            ("cambridge", "<p>Purchase access</p>", "10.1017/S0033291720004808", 200, "abstract"),
            ("cambridge", "<p>Purchase access</p>", "10.1017/S0033291720004808", 403, None),
            ("", "<p>Please log in to access 10.1234/x.</p>", "10.1234/x", 200, None),
            (
                "",
                "<p>As we wrote (10.1234/x), delirium is common after surgery and rather hard to prevent.</p>" * 12,
                "10.1234/x",
                200,
                "undecided",
            ),
            # The journal of 10.18433/jpps31197 answers with a page of such text and no DOI.
            ("", "<p>You see this page to protect the server against programs.</p>" * 12, "10.1234/x", 200, None),
        ],
    )
    async def test_a_page_that_is_not_the_whole_article_is_reported_as_such(self, name, phrase, doi, status, expected):
        from pubmed_search.infrastructure.sources.institutional_fulltext import InstitutionalFulltextClient

        page = (PAGES / f"abstract_page_{name}.html").read_bytes() if name else b""

        async def fake_probe(url, *, cookies=None, timeout=15.0):
            return _make_response(status=status, body=page + phrase.encode()), [url], None

        with patch.object(ifetch, "_probe_url", side_effect=fake_probe):
            client = InstitutionalFulltextClient(config=EZProxyConfig(proxy_host="", cookie_file="", cookie_string=""))
            outcome = await client.get_fulltext_by_doi(doi)
        assert outcome.success is False and outcome.text is None
        assert outcome.page_shows == expected

    async def test_direct_paywall_falls_through_when_ezproxy_unconfigured(self):
        from pubmed_search.infrastructure.sources.institutional_fulltext import (
            InstitutionalFulltextClient,
        )

        probe = ProbeResult(
            path="direct",
            attempted=True,
            success=False,
            content_class="paywall",
        )
        with patch(
            "pubmed_search.infrastructure.sources.institutional_fulltext.fetch_direct",
            AsyncMock(return_value=probe),
        ):
            client = InstitutionalFulltextClient(config=EZProxyConfig(proxy_host="", cookie_file="", cookie_string=""))
            outcome = await client.get_fulltext_by_doi("10.1000/x")

        assert outcome.success is False

    async def test_direct_pdf_success_is_not_discarded(self):
        from pubmed_search.infrastructure.sources.institutional_fulltext import (
            InstitutionalFulltextClient,
        )

        probe = ProbeResult(
            path="direct",
            attempted=True,
            success=True,
            final_url="https://publisher.example/paper.pdf",
            status_code=200,
            content_class="pdf",
            body=b"%PDF-1.4 content",
            content_type="application/pdf",
        )
        with patch(
            "pubmed_search.infrastructure.sources.institutional_fulltext.fetch_direct",
            AsyncMock(return_value=probe),
        ):
            client = InstitutionalFulltextClient(config=EZProxyConfig(proxy_host="", cookie_file="", cookie_string=""))
            outcome = await client.get_fulltext_by_doi("10.1000/x")

        assert outcome.success is True
        assert outcome.content_class == "pdf"
        assert outcome.final_url == "https://publisher.example/paper.pdf"
        assert outcome.source_used == "direct"

    async def test_no_doi_returns_failure(self):
        from pubmed_search.infrastructure.sources.institutional_fulltext import (
            InstitutionalFulltextClient,
        )

        client = InstitutionalFulltextClient(config=EZProxyConfig(proxy_host="", cookie_file="", cookie_string=""))
        outcome = await client.get_fulltext_by_doi("")
        assert outcome.success is False
        assert outcome.error == "no DOI"

    async def test_ezproxy_used_when_direct_fails_and_configured(self, tmp_path):
        from pubmed_search.infrastructure.sources.institutional_fulltext import (
            InstitutionalFulltextClient,
        )

        cookie_file = tmp_path / "cookies.json"
        cookie_file.write_text(json.dumps([{"name": "EZP", "value": "abc", "domain": ".ezp.example.edu", "path": "/"}]))
        cfg = EZProxyConfig(
            proxy_host="ezp.example.edu",
            cookie_file=str(cookie_file),
            cookie_string="",
            enabled=True,
        )

        direct_probe = ProbeResult(path="direct", success=False, content_class="paywall")
        body = (
            b"<html><body><article>" + (b"Detailed methods and results section. " * 100) + b"</article></body></html>"
        )
        ezp_probe = ProbeResult(
            path="ezproxy",
            attempted=True,
            success=True,
            final_url="https://ezp.example.edu/x",
            status_code=200,
            content_class="fulltext_html",
            body=body,
            content_type="text/html",
        )

        with (
            patch(
                "pubmed_search.infrastructure.sources.institutional_fulltext.fetch_direct",
                AsyncMock(return_value=direct_probe),
            ),
            patch(
                "pubmed_search.infrastructure.sources.institutional_fulltext.fetch_ezproxy",
                AsyncMock(return_value=ezp_probe),
            ),
        ):
            client = InstitutionalFulltextClient(config=cfg)
            outcome = await client.get_fulltext_by_doi("10.1000/x")

        assert outcome.success is True
        assert outcome.source_used == "ezproxy"
        assert outcome.text and "Detailed methods" in outcome.text


# ---------------------------------------------------------------------------
# HTML extractor
# ---------------------------------------------------------------------------


class TestExtractFulltext:
    def test_extracts_article_body(self):
        from pubmed_search.infrastructure.sources.institutional_extract import (
            extract_fulltext,
        )

        html = (
            b"<html><head><title>My Paper</title></head>"
            b"<body><article>" + (b"This is the article body. " * 200) + b"</article></body></html>"
        )
        result = extract_fulltext(html, "https://publisher.example/x")
        assert result is not None
        assert result["text"]
        assert len(result["text"]) >= 500

    def test_returns_none_for_paywall_stub(self):
        from pubmed_search.infrastructure.sources.institutional_extract import (
            extract_fulltext,
        )

        html = b"<html><body>Please log in.</body></html>"
        assert extract_fulltext(html, "https://publisher.example/x") is None

    def test_handles_empty_bytes(self):
        from pubmed_search.infrastructure.sources.institutional_extract import (
            extract_fulltext,
        )

        assert extract_fulltext(b"", "https://x") is None


async def test_ezproxy_cookie_file_scopes_browser_entries_to_target(tmp_path):
    import time

    cookie_file = tmp_path / "cookies.json"
    cookie_file.write_text(
        json.dumps(
            {
                "cookies": [
                    {"name": "session", "value": "proxy", "domain": ".proxy.lib.edu", "path": "/", "secure": True},
                    {"name": "private", "value": "unrelated", "domain": ".example.com", "path": "/"},
                    {
                        "name": "expired",
                        "value": "old",
                        "domain": ".proxy.lib.edu",
                        "path": "/",
                        "expires": time.time() - 100,
                    },
                    {"name": "elsewhere", "value": "wrong path", "domain": ".proxy.lib.edu", "path": "/admin"},
                ]
            }
        )
    )
    assert load_cookies(cookie_file=str(cookie_file), target_url="https://www-nature-com.proxy.lib.edu/article") == {
        "session": "proxy"
    }
