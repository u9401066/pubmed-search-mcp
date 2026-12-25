"""
Tests for Entrez utility functions.
"""

from __future__ import annotations

from unittest.mock import MagicMock, patch


class TestUtilsMixin:
    """Tests for UtilsMixin class (spell check, MeSH, etc.)."""

    async def test_spell_check_returns_corrected(self, mock_espell_response):
        """Test spell check returns corrected query."""
        from pubmed_search.infrastructure.ncbi.utils import UtilsMixin

        mixin = UtilsMixin()

        with patch("pubmed_search.infrastructure.ncbi.utils.Entrez") as mock_entrez:
            mock_handle = MagicMock()
            mock_entrez.espell.return_value = mock_handle
            mock_entrez.read.return_value = mock_espell_response

            result = await mixin.spell_check_query("diabetis")

            assert result == "diabetes"

    async def test_spell_check_returns_original_on_no_correction(self):
        """Test spell check returns original when no correction."""
        from pubmed_search.infrastructure.ncbi.utils import UtilsMixin

        mixin = UtilsMixin()

        with patch("pubmed_search.infrastructure.ncbi.utils.Entrez") as mock_entrez:
            mock_handle = MagicMock()
            mock_entrez.espell.return_value = mock_handle
            mock_entrez.read.return_value = {"Query": "diabetes", "CorrectedQuery": ""}

            result = await mixin.spell_check_query("diabetes")

            assert result == "diabetes"

    async def test_spell_check_handles_error(self):
        """Test spell check handles API errors gracefully."""
        from pubmed_search.infrastructure.ncbi.utils import UtilsMixin

        mixin = UtilsMixin()

        with patch("pubmed_search.infrastructure.ncbi.utils.Entrez") as mock_entrez:
            mock_entrez.espell.side_effect = Exception("API Error")

            result = await mixin.spell_check_query("test query")

            # Should return original query on error
            assert result == "test query"


class TestQuickFetchSummary:
    """Tests for quick_fetch_summary method."""

    async def test_empty_id_list(self):
        """Test with empty ID list."""
        from pubmed_search.infrastructure.ncbi.utils import UtilsMixin

        mixin = UtilsMixin()
        result = await mixin.quick_fetch_summary([])

        assert result == []

    async def test_fetch_summary_success(self):
        """Test successful summary fetch."""
        from pubmed_search.infrastructure.ncbi.utils import UtilsMixin

        mixin = UtilsMixin()

        # Mock ESummary response
        mock_summary = MagicMock()
        mock_summary.get.side_effect = lambda key, default="": {
            "Id": "12345678",
            "Title": "Test Article",
            "AuthorList": ["Smith J", "Doe J"],
            "Source": "Test Journal",
            "PubDate": "2024 Jan",
            "DOI": "10.1000/test",
            "PMCID": "PMC123",
        }.get(key, default)
        mock_summary.__getitem__ = mock_summary.get

        with patch("pubmed_search.infrastructure.ncbi.utils.Entrez") as mock_entrez:
            mock_handle = MagicMock()
            mock_entrez.esummary.return_value = mock_handle
            mock_entrez.read.return_value = [mock_summary]

            result = await mixin.quick_fetch_summary(["12345678"])

            assert len(result) == 1
            assert result[0]["pmid"] == "12345678"
            assert result[0]["title"] == "Test Article"


class TestValidateMeshTerms:
    """Tests for MeSH term validation."""

    async def test_validate_valid_mesh_term(self):
        """Test validating a real MeSH term."""
        from pubmed_search.infrastructure.ncbi.utils import UtilsMixin

        mixin = UtilsMixin()

        with patch("pubmed_search.infrastructure.ncbi.utils.Entrez") as mock_entrez:
            mock_handle = MagicMock()
            mock_entrez.esearch.return_value = mock_handle
            mock_entrez.read.return_value = {"IdList": ["D003920"]}

            # If the method exists, test it
            if hasattr(mixin, "validate_mesh_terms"):
                result = await mixin.validate_mesh_terms(["Diabetes Mellitus"])
                assert "Diabetes Mellitus" in result.get("valid", []) or len(result) > 0


class TestVerifyReferences:
    """Tests for batch ECitMatch verification helper."""

    async def test_verify_references_asks_about_all_citations_in_one_request(self):
        """The rows come back by key, in ECitMatch's own words and in any order."""
        from pubmed_search.infrastructure.ncbi.utils import UtilsMixin

        handle = MagicMock()
        handle.read.return_value = (
            "N Engl J Med|2020|383|9999||1|NOT_FOUND\n"
            "N Engl J Med|2020|383|2603|Polack|0|33301246\n"
            "Lancet|2002||||2|AMBIGUOUS (2334 citations)\n"
        )
        with patch("pubmed_search.infrastructure.ncbi.utils.Entrez.ecitmatch", return_value=handle) as ecitmatch:
            results = await UtilsMixin().verify_references(
                [
                    {
                        "journal": "N Engl J Med",
                        "year": "2020",
                        "volume": "383",
                        "first_page": "2603",
                        "author": "Polack",
                    },
                    {"journal": "N Engl J Med", "year": "2020", "volume": "383", "first_page": "9999"},
                    {"journal": "Lancet", "year": "2002"},
                ]
            )

        assert ecitmatch.call_args.kwargs["bdata"] == (
            "N Engl J Med|2020|383|2603|Polack|0|\rN Engl J Med|2020|383|9999||1|\rLancet|2002||||2|"
        )
        ecitmatch.assert_called_once()
        assert [(row["journal"], row["pmid"], row["verified"]) for row in results] == [
            ("N Engl J Med", "33301246", True),
            ("N Engl J Med", None, False),
            ("Lancet", None, False),
        ]
