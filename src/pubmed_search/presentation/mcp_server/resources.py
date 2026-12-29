"""
MCP Resources - 提供過濾條件說明和工具文檔

Resources:
- pubmed://guide
- pubmed://filters/age_group
- pubmed://filters/clinical_query
- pubmed://filters/all
- pubmed://tools/reference
- pubmed://icd/lookup
"""

from __future__ import annotations

import json
import logging
from typing import TYPE_CHECKING, Any, cast

from .agent_guide import AGENT_GUIDE
from .tool_registry import TOOL_CATEGORIES as TOOL_REGISTRY_CATEGORIES
from .tools.agent_output import tools_published

if TYPE_CHECKING:
    from mcp.server.mcpserver import MCPServer

logger = logging.getLogger(__name__)
_JSON_MIME_TYPE = "application/json"


def _resource_kwargs(
    *, name: str, title: str, description: str, category: str, mime_type: str = _JSON_MIME_TYPE
) -> dict[str, object]:
    """Build consistent host-facing metadata for resources."""
    return {
        "name": name,
        "title": title,
        "description": description,
        "mime_type": mime_type,
        "meta": {"pubmedSearch": {"category": category, "format": mime_type.rpartition("/")[2]}},
    }


# ============================================================================
# Filter Reference Data
# ============================================================================

AGE_GROUP_REFERENCE = {
    "description": "PubMed 年齡層過濾器 (MeSH-based)",
    "options": {
        "newborn": {"mesh": '"Infant, Newborn"[MeSH]', "age_range": "0-1 month"},
        "infant": {"mesh": '"Infant"[MeSH]', "age_range": "1-23 months"},
        "preschool": {"mesh": '"Child, Preschool"[MeSH]', "age_range": "2-5 years"},
        "child": {"mesh": '"Child"[MeSH]', "age_range": "6-12 years"},
        "adolescent": {"mesh": '"Adolescent"[MeSH]', "age_range": "13-18 years"},
        "young_adult": {"mesh": '"Young Adult"[MeSH]', "age_range": "19-24 years"},
        "adult": {"mesh": '"Adult"[MeSH]', "age_range": "19+ years (general)"},
        "middle_aged": {"mesh": '"Middle Aged"[MeSH]', "age_range": "45-64 years"},
        "aged": {"mesh": '"Aged"[MeSH]', "age_range": "65+ years"},
        "aged_80": {"mesh": '"Aged, 80 and over"[MeSH]', "age_range": "80+ years"},
    },
    "usage_example": 'unified_search(query="diabetes", filters="age_group:aged")',
}

SEX_REFERENCE = {
    "description": "性別過濾器 (MeSH-based)",
    "options": {
        "male": {"mesh": '"Male"[MeSH]'},
        "female": {"mesh": '"Female"[MeSH]'},
    },
    "usage_example": 'unified_search(query="breast cancer", filters="sex:female")',
}

SPECIES_REFERENCE = {
    "description": "物種過濾器 (MeSH-based)",
    "options": {
        "humans": {"mesh": '"Humans"[MeSH]', "note": "Human studies only"},
        "animals": {"mesh": '"Animals"[MeSH]', "note": "Animal studies only"},
    },
    "usage_example": 'unified_search(query="gene therapy", filters="species:humans")',
}

LANGUAGE_REFERENCE = {
    "description": "語言過濾器",
    "options": {
        "english": {"syntax": "eng[la]"},
        "chinese": {"syntax": "chi[la]"},
        "japanese": {"syntax": "jpn[la]"},
        "german": {"syntax": "ger[la]"},
        "french": {"syntax": "fre[la]"},
        "spanish": {"syntax": "spa[la]"},
        "korean": {"syntax": "kor[la]"},
        "italian": {"syntax": "ita[la]"},
        "portuguese": {"syntax": "por[la]"},
        "russian": {"syntax": "rus[la]"},
    },
    "note": "Use one exact lowercase option key listed above.",
    "usage_example": 'unified_search(query="COVID-19", filters="language:english")',
}

CLINICAL_QUERY_REFERENCE = {
    "description": "PubMed Clinical Queries 過濾器 (EBM 搜尋策略)",
    "reference_url": "https://www.ncbi.nlm.nih.gov/pubmed/clinical",
    "options": {
        "therapy": {
            "syntax": "(Therapy/Broad[filter])",
            "scope": "Broad (high sensitivity)",
            "use_case": "治療效果、臨床試驗",
        },
        "therapy_narrow": {
            "syntax": "(Therapy/Narrow[filter])",
            "scope": "Narrow (high specificity)",
            "use_case": "高特異性治療研究檢索；仍須評讀",
        },
        "diagnosis": {
            "syntax": "(Diagnosis/Broad[filter])",
            "scope": "Broad",
            "use_case": "診斷準確度、敏感度/特異度",
        },
        "diagnosis_narrow": {
            "syntax": "(Diagnosis/Narrow[filter])",
            "scope": "Narrow",
            "use_case": "高特異性診斷研究檢索",
        },
        "prognosis": {
            "syntax": "(Prognosis/Broad[filter])",
            "scope": "Broad",
            "use_case": "預後、存活率、疾病進程",
        },
        "prognosis_narrow": {
            "syntax": "(Prognosis/Narrow[filter])",
            "scope": "Narrow",
            "use_case": "高特異性預後研究檢索",
        },
        "etiology": {
            "syntax": "(Etiology/Broad[filter])",
            "scope": "Broad",
            "use_case": "病因、風險因子",
        },
        "etiology_narrow": {
            "syntax": "(Etiology/Narrow[filter])",
            "scope": "Narrow",
            "use_case": "高特異性病因研究檢索",
        },
        "clinical_prediction": {
            "syntax": "(Clinical Prediction Guides/Broad[filter])",
            "scope": "Broad",
            "use_case": "臨床預測規則、決策輔助",
        },
        "clinical_prediction_narrow": {
            "syntax": "(Clinical Prediction Guides/Narrow[filter])",
            "scope": "Narrow",
            "use_case": "高特異性臨床預測研究檢索",
        },
    },
    "usage_example": 'unified_search(query="diabetes treatment", filters="clinical_query:therapy")',
}

ARTICLE_TYPE_REFERENCE = {
    "description": "文章類型過濾器 [pt]",
    "common_types": {
        "Review": "綜述文章",
        "Systematic Review": "系統性回顧",
        "Meta-Analysis": "統合分析",
        "Randomized Controlled Trial": "隨機對照試驗",
        "Clinical Trial": "臨床試驗",
        "Case Reports": "個案報告",
        "Guideline": "指引",
        "Practice Guideline": "臨床指引",
        "Editorial": "社論",
        "Letter": "讀者來函",
        "Comment": "評論",
    },
    "usage_example": """unified_search(query='COVID-19 AND "Systematic Review"[pt]')""",
}

# ============================================================================
# ============================================================================
# Tool Reference
# ============================================================================

TOOL_CATEGORIES = TOOL_REGISTRY_CATEGORIES


# ============================================================================
# Register Resources
# ============================================================================


_PIPELINE_REFERENCE = """\
# Pipelines for unified_search(pipeline=...)

YAML or JSON. A plan runs instead of `query`, with at most 20 steps.

## Templates

```yaml
template: pico
template_params: {P: ICU patients, I: remimazolam, C: propofol, O: sedation}
```

| Template | template_params |
|---|---|
| `pico` | `P`, `I`, `C`, `O` |
| `comprehensive` | `query` |
| `exploration` | `pmid` |
| `gene_drug` | `term` |
| `snowball` | `query` (with `seed_limit`) or `pmids`, `limit` |

## Steps

```yaml
name: Two searches, fused
steps:
  - {id: s1, action: search, params: {query: remimazolam ICU, sources: [pubmed, europe_pmc], limit: 50}}
  - {id: s2, action: search, params: {query: propofol ICU, sources: [pubmed], limit: 50}}
  - {id: merged, action: merge, inputs: [s1, s2], params: {method: rrf}}
  - {id: enriched, action: metrics, inputs: [merged]}
output: {format: markdown, limit: 20, ranking: impact}
```

| Action | Params |
|---|---|
| `search` | `query`, `sources`, `limit`, `min_year`, `max_year` |
| `pico` | `P`, `I`, `C`, `O` |
| `expand` | `topic` (MeSH and synonyms) |
| `details` | `pmids` |
| `related`, `citing`, `references` | `pmid` or `seed_limit`, and `limit` |
| `metrics` | none; takes `inputs` only (iCite) |
| `merge` | `method`: `union`, `intersection` or `rrf` |
| `filter` | `min_year`, `max_year`, `article_types`, `min_citations`, `has_abstract` |

`seed_limit` (1-10) follows the first unique PMIDs of `inputs`; it excludes
`pmid`, and the seeds are left out of the result.

`globals` holds default params for every action that declares the same key.
`variables` holds typed values for `${name}` placeholders; a replacement inside
a longer text must be a string.

`dry_run=true` validates and previews a plan without searching.
`stop_at="merged"` runs it only through that step.
"""


def register_resources(mcp: MCPServer):
    """Register all MCP resources for filter and tool documentation."""

    @mcp.resource(
        "pubmed://filters/age_group",
        **cast(
            "Any",
            _resource_kwargs(
                name="pubmed_filter_age_group",
                title="Age Group Filters",
                description="PubMed age-group filter reference and usage examples.",
                category="filters",
            ),
        ),
    )
    def get_age_group_filters() -> str:
        """Age group filter options for PubMed search."""
        return json.dumps(AGE_GROUP_REFERENCE, indent=2, ensure_ascii=False)

    @mcp.resource(
        "pubmed://filters/sex",
        **cast(
            "Any",
            _resource_kwargs(
                name="pubmed_filter_sex",
                title="Sex Filters",
                description="PubMed sex filter reference and usage examples.",
                category="filters",
            ),
        ),
    )
    def get_sex_filters() -> str:
        """Sex filter options for PubMed search."""
        return json.dumps(SEX_REFERENCE, indent=2, ensure_ascii=False)

    @mcp.resource(
        "pubmed://filters/species",
        **cast(
            "Any",
            _resource_kwargs(
                name="pubmed_filter_species",
                title="Species Filters",
                description="PubMed species filter reference and usage examples.",
                category="filters",
            ),
        ),
    )
    def get_species_filters() -> str:
        """Species filter options for PubMed search."""
        return json.dumps(SPECIES_REFERENCE, indent=2, ensure_ascii=False)

    @mcp.resource(
        "pubmed://filters/language",
        **cast(
            "Any",
            _resource_kwargs(
                name="pubmed_filter_language",
                title="Language Filters",
                description="PubMed language filter reference and usage examples.",
                category="filters",
            ),
        ),
    )
    def get_language_filters() -> str:
        """Language filter options for PubMed search."""
        return json.dumps(LANGUAGE_REFERENCE, indent=2, ensure_ascii=False)

    @mcp.resource(
        "pubmed://filters/clinical_query",
        **cast(
            "Any",
            _resource_kwargs(
                name="pubmed_filter_clinical_query",
                title="Clinical Query Filters",
                description="PubMed Clinical Queries reference and usage examples.",
                category="filters",
            ),
        ),
    )
    def get_clinical_query_filters() -> str:
        """Clinical query filter options (PubMed Clinical Queries)."""
        return json.dumps(CLINICAL_QUERY_REFERENCE, indent=2, ensure_ascii=False)

    @mcp.resource(
        "pubmed://filters/article_type",
        **cast(
            "Any",
            _resource_kwargs(
                name="pubmed_filter_article_type",
                title="Article Type Filters",
                description="PubMed article-type filter reference and usage examples.",
                category="filters",
            ),
        ),
    )
    def get_article_type_filters() -> str:
        """Article type filter options for PubMed search."""
        return json.dumps(ARTICLE_TYPE_REFERENCE, indent=2, ensure_ascii=False)

    @mcp.resource(
        "pubmed://filters/all",
        **cast(
            "Any",
            _resource_kwargs(
                name="pubmed_filter_all",
                title="All Search Filters",
                description="Combined filter reference for PubMed search options.",
                category="filters",
            ),
        ),
    )
    def get_all_filters() -> str:
        """Complete reference for all PubMed search filters."""
        return json.dumps(
            {
                "age_group": AGE_GROUP_REFERENCE,
                "sex": SEX_REFERENCE,
                "species": SPECIES_REFERENCE,
                "language": LANGUAGE_REFERENCE,
                "clinical_query": CLINICAL_QUERY_REFERENCE,
                "article_type": ARTICLE_TYPE_REFERENCE,
            },
            indent=2,
            ensure_ascii=False,
        )

    @mcp.resource(
        "pubmed://guide",
        **cast(
            "Any",
            _resource_kwargs(
                name="pubmed_guide",
                title="Agent Guide",
                description="Long guide: search strategies, research history, full text, sessions, with example calls.",
                category="tools",
                mime_type="text/markdown",
            ),
        ),
    )
    def get_agent_guide() -> str:
        """The long guide that the short server instructions name."""
        return AGENT_GUIDE

    @mcp.resource(
        "pubmed://tools/reference",
        **cast(
            "Any",
            _resource_kwargs(
                name="pubmed_tools_reference",
                title="PubMed MCP Tool Reference",
                description="Category view of the MCP tools this server publishes.",
                category="tools",
            ),
        ),
    )
    def get_tools_reference() -> str:
        """Complete reference for all available MCP tools."""
        published = {
            name: {**category, "tools": [tool for tool in category["tools"] if tools_published(tool)]}
            for name, category in TOOL_CATEGORIES.items()
        }
        return json.dumps(
            {name: category for name, category in published.items() if category["tools"]}, indent=2, ensure_ascii=False
        )

    @mcp.resource(
        "pubmed://pipelines/reference",
        **cast(
            "Any",
            _resource_kwargs(
                name="pubmed_pipelines_reference",
                title="Pipeline Reference",
                description="Templates, actions and parameters of unified_search pipelines.",
                category="tools",
                mime_type="text/markdown",
            ),
        ),
    )
    def get_pipeline_reference() -> str:
        """Templates, actions and parameters of multi-step search plans."""
        return _PIPELINE_REFERENCE

    @mcp.resource(
        "pubmed://icd/mapping",
        **cast(
            "Any",
            _resource_kwargs(
                name="pubmed_icd_mapping",
                title="ICD to MeSH Mapping",
                description="Bidirectional ICD-9/10 and MeSH reference data.",
                category="mappings",
            ),
        ),
    )
    def get_icd_mapping() -> str:
        """Return the canonical curated ICD/MeSH reference payload."""
        from pubmed_search.application.search.icd import get_icd_reference

        reference = get_icd_reference()
        reference["usage"] = {
            "icd_to_mesh": 'convert_icd_mesh(direction="icd_to_mesh", value="E11")',
            "mesh_to_icd": ('convert_icd_mesh(direction="mesh_to_icd", value="Diabetes Mellitus")'),
        }
        return json.dumps(reference, indent=2, ensure_ascii=False)

    @mcp.resource(
        "pubmed://decisions/policies",
        **cast(
            "Any",
            _resource_kwargs(
                name="pubmed_decision_policies",
                title="Decision Policies",
                description=(
                    "Deciders this server runs at each decision point (screening priority, study design), "
                    "their order and how they combine."
                ),
                category="decisions",
            ),
        ),
    )
    def get_decision_policies() -> str:
        """Each decision point's policy, with the deciders this configuration enables."""
        from pubmed_search.application.deciders.policies import effective_policies
        from pubmed_search.shared.settings import load_settings

        return json.dumps({"policies": effective_policies(load_settings())}, indent=2, ensure_ascii=False)

    @mcp.resource(
        "pubmed://sources",
        **cast(
            "Any",
            _resource_kwargs(
                name="pubmed_external_services",
                title="External Services",
                description="Every external API this server can contact, what for, and whether it is on here.",
                category="sources",
            ),
        ),
    )
    def get_external_services() -> str:
        """The service catalog with this installation's state; names of settings, never a value."""
        from pubmed_search.infrastructure.sources.service_status import route_rows, service_rows, with_role
        from pubmed_search.shared.settings import load_settings

        settings = load_settings()
        payload = {"services": service_rows(with_role(None), settings), "fulltext_order": route_rows(settings)}
        return json.dumps(payload, ensure_ascii=False)

    logger.info("Registered MCP resources for filters and tools")
