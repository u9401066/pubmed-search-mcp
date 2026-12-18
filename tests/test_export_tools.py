"""Tests for export MCP tools — prepare_export, helpers."""

from __future__ import annotations

import json
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

import pubmed_search.application.export.notes as notes_module
from pubmed_search.application.export import write_literature_notes
from pubmed_search.application.session.registry import SessionManagerRegistry
from pubmed_search.presentation.mcp_server.tools._common import get_session_registry, set_session_registry
from pubmed_search.presentation.mcp_server.tools.export import (
    _format_export_response,
    _get_file_extension,
    _redact_tenant_note_paths,
    register_export_tools,
)
from pubmed_search.shared.tenancy import TenantIdentity, bind_tenant

# ============================================================
# Pure helpers
# ============================================================


def test_authenticated_note_path_redaction_rejects_escape(tmp_path: Path):
    root = tmp_path / "tenant" / "references"
    result = {"files": [{"path": str(tmp_path / "outside-private.md")}], "output_dir": str(root)}

    with pytest.raises(ValueError, match="escaped"):
        _redact_tenant_note_paths(result, root)


class TestGetFileExtension:
    async def test_ris(self):
        assert _get_file_extension("ris") == "ris"

    async def test_bibtex(self):
        assert _get_file_extension("bibtex") == "bib"

    async def test_csv(self):
        assert _get_file_extension("csv") == "csv"

    async def test_medline(self):
        assert _get_file_extension("medline") == "txt"

    async def test_json(self):
        assert _get_file_extension("json") == "json"

    async def test_csl(self):
        assert _get_file_extension("csl") == "json"

    async def test_unknown(self):
        assert _get_file_extension("xyz") == "txt"


class TestFormatExportResponse:
    async def test_small_export(self):
        result = _format_export_response("TY  - JOUR\n", "ris", 5, source="official")
        parsed = json.loads(result)
        assert parsed["status"] == "success"
        assert parsed["article_count"] == 5
        assert "export_text" in parsed

    async def test_large_export_saves_file(self):
        result = _format_export_response("content", "ris", 25, source="local")
        parsed = json.loads(result)
        assert parsed["status"] == "success"
        assert "file_path" in parsed


class TestLastSearchSelection:
    """``pmids='last'`` resolves through one session read shared by every tool."""

    async def test_last_without_a_search_is_refused_alike_and_creates_no_session(self):
        from pubmed_search.application.session import SessionManager
        from pubmed_search.presentation.mcp_server.tools.discovery import register_discovery_tools
        from pubmed_search.presentation.mcp_server.tools.tool_session import (
            NO_LAST_SEARCH_MESSAGE,
            ToolSessionRuntime,
            bind_tool_session_runtime,
        )

        manager = SessionManager()
        export_tools = _capture_tools(MagicMock(), AsyncMock())
        discovery_tools: dict = {}
        discovery_mcp = MagicMock()
        discovery_mcp.tool = lambda: lambda func: (discovery_tools.__setitem__(func.__name__, func), func)[1]
        register_discovery_tools(discovery_mcp, AsyncMock())

        with bind_tool_session_runtime(ToolSessionRuntime(session_manager=manager)):
            replies = [
                json.loads(await export_tools["prepare_export"](pmids="last", format="ris"))["error"],
                await export_tools["save_literature_notes"](pmids="last"),
                json.loads(await discovery_tools["get_citation_metrics"](pmids="last", output_format="json"))["error"],
            ]

        export_error, notes_markdown, metrics_error = replies
        assert export_error == metrics_error == NO_LAST_SEARCH_MESSAGE
        assert NO_LAST_SEARCH_MESSAGE.replace("_", r"\_") in notes_markdown
        assert manager.get_current_session() is None

    async def test_last_resolves_the_whole_latest_search(self):
        from pubmed_search.application.session import SessionManager
        from pubmed_search.presentation.mcp_server.tools.tool_session import (
            ToolSessionRuntime,
            bind_tool_session_runtime,
            get_last_search_pmids,
            resolve_pmid_selection,
        )

        manager = SessionManager()
        latest = [str(i) for i in range(1, 151)]
        manager.add_search_record("earlier", ["999"])
        manager.add_search_record("latest", latest)

        with bind_tool_session_runtime(ToolSessionRuntime(session_manager=manager)):
            assert get_last_search_pmids() == latest
            assert resolve_pmid_selection(["last"]) == latest
            assert resolve_pmid_selection(["7", "8"]) == ["7", "8"]


# ============================================================
# prepare_export tool
# ============================================================


def _capture_tools(mcp, searcher):
    tools = {}
    mcp.tool = lambda: lambda func: (tools.__setitem__(func.__name__, func), func)[1]
    register_export_tools(mcp, searcher)
    return tools


class TestPrepareExport:
    @pytest.mark.asyncio
    async def test_no_pmids(self):
        mcp = MagicMock()
        searcher = AsyncMock()
        tools = _capture_tools(mcp, searcher)

        result = await tools["prepare_export"](pmids="", format="ris")
        assert "error" in result.lower()


class TestSaveLiteratureNotes:
    @pytest.mark.asyncio
    async def test_save_literature_notes_rejects_entire_malformed_pmid_batch(self):
        mcp = MagicMock()
        searcher = AsyncMock()
        tools = _capture_tools(mcp, searcher)

        result = await tools["save_literature_notes"](pmids=["12345678", "not-a-pmid"])

        assert "complete PMID strings using positive ASCII digits" in result
        searcher.fetch_details.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_save_literature_notes_rejects_string_boolean_coercion(self):
        mcp = MagicMock()
        searcher = AsyncMock()
        tools = _capture_tools(mcp, searcher)

        result = await tools["save_literature_notes"](pmids="12345678", overwrite="true")

        assert "overwrite must be a boolean" in result
        searcher.fetch_details.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_save_literature_notes_default_wiki_profile(self, temp_dir, mock_article_data):
        mcp = MagicMock()
        searcher = AsyncMock()
        searcher.fetch_details.return_value = [mock_article_data]
        tools = _capture_tools(mcp, searcher)

        result = await tools["save_literature_notes"](
            pmids="12345678",
            output_dir=str(temp_dir),
            create_index=False,
        )

        parsed = json.loads(result)
        assert parsed["status"] == "success"
        assert parsed["note_format"] == "wiki"
        assert parsed["files"][0]["wikilink"].startswith("[[12345678|")
        note_path = Path(parsed["files"][0]["path"])
        assert note_path.name == "12345678.md"
        note_text = note_path.read_text(encoding="utf-8")
        assert 'note_format: "wiki"' in note_text
        assert mock_article_data["title"] in note_text
        assert parsed["wiki_validation"]["status"] == "passed"
        assert parsed["wiki_validation"]["unresolved_count"] == 0

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("unsafe_argument", "expected"),
        [
            ({"output_dir": "./server-path"}, "cannot choose output_dir"),
            ({"template_file": "./server-template.md"}, "cannot read template_file"),
        ],
    )
    async def test_authenticated_service_rejects_remote_note_paths(
        self,
        temp_dir,
        mock_article_data,
        unsafe_argument,
        expected,
    ):
        mcp = MagicMock()
        searcher = AsyncMock()
        searcher.fetch_details.return_value = [mock_article_data]
        tools = _capture_tools(mcp, searcher)
        identity = TenantIdentity.for_principal("remote-team", source="auth")

        with (
            patch(
                "pubmed_search.presentation.mcp_server.tools.export.get_session_manager",
                return_value=MagicMock(data_dir=temp_dir / "tenant"),
            ),
            bind_tenant(identity),
        ):
            result = await tools["save_literature_notes"](pmids="12345678", **unsafe_argument)

        assert expected.replace("_", "\\_") in result
        searcher.fetch_details.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_authenticated_notes_use_installed_tenant_roots_and_ignore_shared_environment(
        self,
        temp_dir,
        mock_article_data,
        monkeypatch,
    ):
        installed_root = temp_dir / "installed"
        shared_notes = temp_dir / "shared-notes"
        shared_workspace = temp_dir / "shared-workspace"
        shared_data = temp_dir / "shared-data"
        monkeypatch.setenv("PUBMED_NOTES_DIR", str(shared_notes))
        monkeypatch.setenv("PUBMED_WORKSPACE_DIR", str(shared_workspace))
        monkeypatch.setenv("PUBMED_DATA_DIR", str(shared_data))

        registry = SessionManagerRegistry(installed_root)
        identity_a = TenantIdentity.for_principal("team-a", source="auth")
        identity_b = TenantIdentity.for_principal("team-b", source="auth")
        article_a = dict(mock_article_data, pmid="11111111", title="Tenant A evidence")
        article_b = dict(mock_article_data, pmid="22222222", title="Tenant B evidence")
        mcp = MagicMock()
        searcher = AsyncMock()
        searcher.fetch_details.side_effect = [[article_a], [article_b]]
        tools = _capture_tools(mcp, searcher)

        previous_registry = get_session_registry()
        set_session_registry(registry)
        try:
            with (
                patch(
                    "pubmed_search.shared.settings.load_settings",
                    side_effect=AssertionError("authenticated notes must not read process-wide paths"),
                ),
                bind_tenant(identity_a),
            ):
                result_a = json.loads(await tools["save_literature_notes"](pmids="11111111", create_index=False))
            with (
                patch(
                    "pubmed_search.shared.settings.load_settings",
                    side_effect=AssertionError("authenticated notes must not read process-wide paths"),
                ),
                bind_tenant(identity_b),
            ):
                result_b = json.loads(await tools["save_literature_notes"](pmids="22222222", create_index=False))
        finally:
            set_session_registry(previous_registry)

        root_a = Path(registry.tenant_data_dir(identity_a.tenant_id) or "") / "references"
        root_b = Path(registry.tenant_data_dir(identity_b.tenant_id) or "") / "references"
        locator_a = result_a["files"][0]["locator"]
        locator_b = result_b["files"][0]["locator"]
        assert locator_a["kind"] == "tenant_reference"
        assert locator_b["kind"] == "tenant_reference"
        assert locator_a["value"].startswith("references/")
        assert locator_b["value"].startswith("references/")
        path_a = root_a / Path(locator_a["value"]).relative_to("references")
        path_b = root_b / Path(locator_b["value"]).relative_to("references")
        assert path_a.read_text(encoding="utf-8").find("Tenant B evidence") == -1
        assert path_b.read_text(encoding="utf-8").find("Tenant A evidence") == -1
        for result, root in ((result_a, root_a), (result_b, root_b)):
            encoded = json.dumps(result)
            assert "output_dir" not in result
            assert result["storage_locator"] == {"kind": "tenant_references", "value": "references"}
            assert result["path_visibility"] == "redacted"
            assert result["csl_file"]["locator"]["value"].startswith("references/")
            assert str(root.resolve()) not in encoded
            assert '"path"' not in encoded
            assert '"metadata_path"' not in encoded
        assert root_a != root_b
        assert not shared_notes.exists()
        assert not shared_workspace.exists()
        assert not shared_data.exists()

    @pytest.mark.asyncio
    async def test_save_literature_notes_foam(self, temp_dir, mock_article_data):
        mcp = MagicMock()
        searcher = AsyncMock()
        searcher.fetch_details.return_value = [mock_article_data]
        tools = _capture_tools(mcp, searcher)

        result = await tools["save_literature_notes"](
            pmids="12345678",
            output_dir=str(temp_dir),
            note_format="foam",
            collection_name="test search",
        )

        parsed = json.loads(result)
        assert parsed["status"] == "success"
        assert parsed["note_format"] == "foam"
        assert parsed["written_count"] == 1
        assert parsed["index_file"]["path"].endswith("test-search.md")
        note_path = parsed["files"][0]["path"]
        note_text = Path(note_path).read_text(encoding="utf-8")
        assert "## Triage" in note_text
        assert parsed["csl_file"]["path"].endswith("references.csl.json")
        assert parsed["files"][0]["wikilink"].startswith("[[12345678|")
        index_text = Path(parsed["index_file"]["path"]).read_text(encoding="utf-8")
        assert f"[[12345678|{mock_article_data['title']}]]" in index_text
        assert parsed["wiki_validation"]["status"] == "passed"
        assert parsed["wiki_validation"]["unresolved"] == []

    def test_save_literature_notes_wiki_target_survives_title_changes(self, temp_dir, mock_article_data):
        first_article = dict(mock_article_data)
        second_article = dict(mock_article_data)
        second_article["title"] = "A corrected title that should not move the wiki note"

        first = write_literature_notes(
            [first_article],
            temp_dir,
            create_index=False,
        )
        second = write_literature_notes(
            [second_article],
            temp_dir,
            create_index=False,
            overwrite=True,
        )

        first_file = Path(first["files"][0]["path"])
        second_file = Path(second["files"][0]["path"])
        assert first_file.name == "12345678.md"
        assert second_file == first_file
        assert second["files"][0]["wikilink"].startswith("[[12345678|")
        assert second["wiki_validation"]["unresolved_count"] == 0

    @pytest.mark.asyncio
    async def test_save_literature_notes_medpaper_profile(self, temp_dir, mock_article_data):
        mcp = MagicMock()
        searcher = AsyncMock()
        searcher.fetch_details.return_value = [mock_article_data]
        tools = _capture_tools(mcp, searcher)

        result = await tools["save_literature_notes"](
            pmids="12345678",
            output_dir=str(temp_dir),
            note_format="medpaper",
            collection_name="test search",
        )

        parsed = json.loads(result)
        assert parsed["status"] == "success"
        assert parsed["note_format"] == "medpaper"
        assert parsed["files"][0]["citation_key"] == "smith2024_12345678"
        note_path = Path(parsed["files"][0]["path"])
        assert note_path.parts[-2:] == ("12345678", "smith2024_12345678.md")
        assert parsed["files"][0]["wikilink"].startswith("[[smith2024_12345678|")

        note_text = note_path.read_text(encoding="utf-8")
        assert 'type: "reference"' in note_text
        assert "^key-findings" in note_text
        assert "```json" in note_text

        metadata_path = Path(parsed["files"][0]["metadata_path"])
        metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
        assert metadata["citation_key"] == "smith2024_12345678"
        assert metadata["csl_json"]["type"] == "article-journal"
        assert metadata["csl_json"]["author"][0]["given"] == "John"

    def test_save_literature_notes_supports_real_pubmed_fore_name(self, temp_dir, mock_article_data):
        article = dict(mock_article_data)
        article["authors_full"] = [
            {"last_name": "Smith", "fore_name": "John", "initials": "J"},
            {"last_name": "Doe", "fore_name": "Jane", "initials": "J"},
        ]

        result = write_literature_notes(
            [article],
            temp_dir,
            note_format="foam",
            create_index=False,
        )

        csl_path = Path(result["csl_file"]["path"])
        csl_payload = json.loads(csl_path.read_text(encoding="utf-8"))
        assert csl_payload[0]["author"][0] == {"family": "Smith", "given": "John"}

    @pytest.mark.asyncio
    async def test_save_literature_notes_custom_template(self, temp_dir, mock_article_data):
        mcp = MagicMock()
        searcher = AsyncMock()
        searcher.fetch_details.return_value = [mock_article_data]
        tools = _capture_tools(mcp, searcher)
        template_path = temp_dir / "reference-template.md"
        template_path.write_text("# {title}\nPMID: {pmid}\nKey: {citation_key}\n{missing}\n", encoding="utf-8")

        result = await tools["save_literature_notes"](
            pmids="12345678",
            output_dir=str(temp_dir / "notes"),
            note_format="foam",
            template_file=str(template_path),
            create_index=False,
        )

        parsed = json.loads(result)
        note_text = Path(parsed["files"][0]["path"]).read_text(encoding="utf-8")
        assert note_text.startswith("# Test Article")
        assert "PMID: 12345678" in note_text
        assert "Key: smith2024_12345678" in note_text

    @pytest.mark.asyncio
    async def test_save_literature_notes_template_error_reports_template(self, temp_dir, mock_article_data):
        mcp = MagicMock()
        searcher = AsyncMock()
        searcher.fetch_details.return_value = [mock_article_data]
        tools = _capture_tools(mcp, searcher)
        template_path = temp_dir / "bad-template.md"
        template_path.write_text("# {title}\n{ literal json brace\n", encoding="utf-8")

        result = await tools["save_literature_notes"](
            pmids="12345678",
            output_dir=str(temp_dir / "notes"),
            template_file=str(template_path),
        )

        assert "template rendering failed" in result.lower()
        assert "template\\_file" in result

    def test_medpaper_profile_sanitizes_doi_directory_without_pmid(self, temp_dir, mock_article_data):
        article = dict(mock_article_data)
        article["pmid"] = ""

        result = write_literature_notes(
            [article],
            temp_dir,
            note_format="medpaper",
            create_index=False,
        )

        note_path = Path(result["files"][0]["path"])
        assert note_path.parent.name == "10-1000-test-2024-001"
        assert note_path.name == "smith2024_101000test2024001.md"

    def test_save_literature_notes_uses_available_collision_paths(self, temp_dir, mock_article_data, monkeypatch):
        class FixedDateTime(datetime):
            @classmethod
            def now(cls, tz=None):
                return datetime(2024, 1, 1, 12, 0, 0, tzinfo=tz or timezone.utc)

        monkeypatch.setattr(notes_module, "datetime", FixedDateTime)
        (temp_dir / "references.csl.json").write_text("existing\n", encoding="utf-8")
        (temp_dir / "references-20240101-120000.csl.json").write_text("existing\n", encoding="utf-8")
        (temp_dir / "test-search.md").write_text("existing\n", encoding="utf-8")
        (temp_dir / "test-search-120000.md").write_text("existing\n", encoding="utf-8")

        result = write_literature_notes(
            [mock_article_data],
            temp_dir,
            note_format="foam",
            collection_name="test search",
        )

        assert result["csl_file"]["path"].endswith("references-20240101-120000-2.csl.json")
        assert result["index_file"]["path"].endswith("test-search-120000-2.md")

    def test_concurrent_fixed_clock_note_batches_are_atomic_and_collision_free(
        self,
        temp_dir,
        mock_article_data,
        monkeypatch,
    ):
        class FixedDateTime(datetime):
            @classmethod
            def now(cls, tz=None):
                return datetime(2024, 1, 1, 12, 0, 0, tzinfo=tz or timezone.utc)

        monkeypatch.setattr(notes_module, "datetime", FixedDateTime)
        worker_count = 8
        barrier = threading.Barrier(worker_count)

        def export_batch(_index: int):
            barrier.wait()
            return write_literature_notes(
                [mock_article_data],
                temp_dir,
                note_format="foam",
                collection_name="concurrent review",
            )

        with ThreadPoolExecutor(max_workers=worker_count) as executor:
            results = list(executor.map(export_batch, range(worker_count)))

        csl_paths = [Path(result["csl_file"]["path"]) for result in results]
        index_paths = [Path(result["index_file"]["path"]) for result in results]
        assert len(set(csl_paths)) == worker_count
        assert len(set(index_paths)) == worker_count
        assert all(json.loads(path.read_text(encoding="utf-8")) for path in csl_paths)
        assert all("# concurrent review" in path.read_text(encoding="utf-8") for path in index_paths)
        assert not list(temp_dir.rglob("*.tmp"))

    @pytest.mark.asyncio
    async def test_save_literature_notes_skips_existing(self, temp_dir, mock_article_data):
        mcp = MagicMock()
        searcher = AsyncMock()
        searcher.fetch_details.return_value = [mock_article_data]
        tools = _capture_tools(mcp, searcher)

        first = await tools["save_literature_notes"](
            pmids="12345678",
            output_dir=str(temp_dir),
            create_index=False,
        )
        second = await tools["save_literature_notes"](
            pmids="12345678",
            output_dir=str(temp_dir),
            create_index=False,
        )

        assert json.loads(first)["written_count"] == 1
        parsed_second = json.loads(second)
        assert parsed_second["written_count"] == 0
        assert parsed_second["skipped_count"] == 1
        assert parsed_second["csl_file"] is None
        assert parsed_second["index_file"] is None
        assert len(list(temp_dir.glob("*.csl.json"))) == 1

    def test_save_literature_notes_repeat_export_keeps_named_collection_artifacts(self, temp_dir, mock_article_data):
        first = write_literature_notes(
            [mock_article_data],
            temp_dir,
            collection_name="named review",
        )
        second = write_literature_notes(
            [mock_article_data],
            temp_dir,
            collection_name="named review",
        )

        assert first["written_count"] == 1
        assert second["written_count"] == 0
        assert second["skipped_count"] == 1
        assert second["csl_file"]["path"].endswith(".csl.json")
        assert second["index_file"]["path"].endswith(".md")
        assert len(list(temp_dir.glob("*.csl.json"))) == 2

    def test_save_literature_notes_handles_author_string_payload(self, temp_dir, mock_article_data):
        article = dict(mock_article_data)
        article["authors"] = "Smith J; Doe J"
        article["authors_full"] = []

        result = write_literature_notes(
            [article],
            temp_dir,
            create_index=False,
        )

        note_text = Path(result["files"][0]["path"]).read_text(encoding="utf-8")
        assert "- Authors: Smith J; Doe J" in note_text

    @pytest.mark.asyncio
    async def test_save_literature_notes_invalid_format(self, temp_dir, mock_article_data):
        mcp = MagicMock()
        searcher = AsyncMock()
        searcher.fetch_details.return_value = [mock_article_data]
        tools = _capture_tools(mcp, searcher)

        result = await tools["save_literature_notes"](
            pmids="12345678",
            output_dir=str(temp_dir),
            note_format="unknown",
        )

        assert "unsupported note format" in result.lower() or "error" in result.lower()

    @pytest.mark.parametrize("note_format", ["WIKI", " wiki", "wiki ", "", None])
    def test_application_note_format_does_not_repair_aliases(self, temp_dir, mock_article_data, note_format):
        with pytest.raises(ValueError, match="Unsupported note format"):
            write_literature_notes(
                [mock_article_data],
                temp_dir,
                note_format=note_format,  # type: ignore[arg-type]
            )

    @pytest.mark.asyncio
    async def test_official_ris(self):
        mcp = MagicMock()
        searcher = AsyncMock()
        tools = _capture_tools(mcp, searcher)

        mock_result = MagicMock()
        mock_result.success = True
        mock_result.content = "TY  - JOUR\nER  -\n"
        mock_result.pmid_count = 1
        exporter = MagicMock()
        exporter.export_citations = AsyncMock(return_value=mock_result)

        with patch(
            "pubmed_search.infrastructure.ncbi.citation_exporter.get_exporter",
            return_value=exporter,
        ):
            result = await tools["prepare_export"](pmids="12345678", format="ris", source="official")
        parsed = json.loads(result)
        assert parsed["status"] == "success"
        assert parsed["source"] == "official"

    @pytest.mark.asyncio
    async def test_local_bibtex(self):
        mcp = MagicMock()
        searcher = AsyncMock()
        searcher.fetch_details.return_value = [{"pmid": "123", "title": "T", "authors": ["A"]}]
        tools = _capture_tools(mcp, searcher)

        with patch(
            "pubmed_search.presentation.mcp_server.tools.export.export_articles",
            return_value="@article{123,\n  title={T}\n}",
        ):
            result = await tools["prepare_export"](pmids="123", format="bibtex", source="local")
        parsed = json.loads(result)
        assert parsed["status"] == "success"
        assert parsed["format"] == "bibtex"

    @pytest.mark.asyncio
    async def test_unsupported_format(self):
        mcp = MagicMock()
        searcher = AsyncMock()
        tools = _capture_tools(mcp, searcher)

        result = await tools["prepare_export"](pmids="123", format="xyz", source="official")
        assert "unsupported" in result.lower() or "error" in result.lower()

    @pytest.mark.asyncio
    async def test_official_api_failure_does_not_change_provenance(self):
        mcp = MagicMock()
        searcher = AsyncMock()
        tools = _capture_tools(mcp, searcher)

        mock_result = MagicMock()
        mock_result.success = False
        mock_result.error = "API down token=secret /srv/private/export-cache"
        exporter = MagicMock()
        exporter.export_citations = AsyncMock(return_value=mock_result)

        with (
            patch(
                "pubmed_search.infrastructure.ncbi.citation_exporter.get_exporter",
                return_value=exporter,
            ),
            patch("pubmed_search.presentation.mcp_server.tools.export.export_articles") as local_export,
        ):
            result = await tools["prepare_export"](pmids="123", format="ris", source="official")
        parsed = json.loads(result)
        assert parsed["success"] is False
        assert parsed["error"] == "Official NCBI citation export failed"
        assert "secret" not in result
        assert "/srv/private" not in result
        assert "retry" in parsed["suggestion"].lower()
        local_export.assert_not_called()

    @pytest.mark.asyncio
    async def test_official_source_rejects_local_only_format(self):
        mcp = MagicMock()
        searcher = AsyncMock()
        tools = _capture_tools(mcp, searcher)

        result = await tools["prepare_export"](pmids="123", format="bibtex", source="official")

        parsed = json.loads(result)
        assert parsed["success"] is False
        assert "source='local'" in parsed["suggestion"]
        searcher.fetch_details.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_exception_handling(self):
        mcp = MagicMock()
        searcher = AsyncMock()
        tools = _capture_tools(mcp, searcher)

        with patch(
            "pubmed_search.infrastructure.ncbi.citation_exporter.get_exporter",
            side_effect=RuntimeError("token=secret /srv/private/export-cache"),
        ):
            result = await tools["prepare_export"](pmids="123", format="ris", source="official")
        parsed = json.loads(result)
        assert parsed["error"] == "Citation export could not be completed"
        assert "secret" not in result
        assert "/srv/private" not in result


def test_medpaper_duplicate_ids_keep_distinct_note_and_csl_targets(tmp_path):
    rows = [{"pmid": "123", "title": "First"}, {"pmid": "123", "title": "Second"}]
    result = write_literature_notes(rows, tmp_path, note_format="medpaper", overwrite=True)
    assert len({row["path"] for row in result["files"]}) == 2
    payload = json.loads(Path(result["csl_file"]["path"]).read_text())
    assert len({row["id"] for row in payload}) == 2
    assert all(Path(row["path"]).read_text().find(row["title"]) >= 0 for row in result["files"])


async def test_official_export_refuses_unsupported_abstract_suppression():
    tools = _capture_tools(MagicMock(), AsyncMock())
    exporter = MagicMock()
    exporter.export_citations = AsyncMock(
        return_value=MagicMock(
            success=True,
            content="AB  - Private abstract\n",
            pmid_count=1,
        )
    )
    with patch("pubmed_search.infrastructure.ncbi.citation_exporter.get_exporter", return_value=exporter):
        result = json.loads(await tools["prepare_export"](pmids="123", include_abstract=False))
    assert result["success"] is False
    assert "Private abstract" not in json.dumps(result)
    exporter.export_citations.assert_not_awaited()
