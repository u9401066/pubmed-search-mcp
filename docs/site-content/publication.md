<!-- Generated from docs/publication/README.md by scripts/build_docs_site.py -->
<!-- markdownlint-configure-file {"MD051": false} -->
<!-- markdownlint-disable MD051 -->

# Publication and citation workspace / 論文與引用

**Status: working manuscript, not submitted.** The manuscript, revised December 29, 2026, describes v0.27.0; most experiments ran on earlier versions, as stated there. It has no arXiv identifier, publication DOI, or acceptance. Cite the version used for a software result using [CITATION.cff](https://github.com/u9401066/pubmed-search-mcp/blob/master/CITATION.cff).
Author and affiliation, confirmed September 21, 2026: **Tz-Ping Gau,
Kaohsiung Medical University Hospital**.

The paper is **PubMed Search MCP as a Capability Amplifier: When an Auditable
Evidence Layer Helps Literature-Research Agents, and When It Does Not**. It argues
that a literature tool should supply what a stronger model still cannot (current,
complete, checkable and shared evidence), and it measures the change in score and
cost when the same agent works with and without the server. It reports the cells
with no gain and the refuted hypotheses, and states that the agents in rounds R1 to
R5 had no shell, a weaker baseline than most users have. It does not claim to introduce BM25, RRF,
MMR, main path analysis or active learning, or to improve clinical decisions.

The previous version, *An Auditable Integration Layer for Agent-Assisted
Biomedical Literature Retrieval* (September 21, 2026, v0.7.4), is in the
[Git history](https://github.com/u9401066/pubmed-search-mcp/blob/f2463a4/docs/publication/main.tex).

## Project history

The following dates distinguish work in the predecessor project, the creation of this GitHub repository and distribution of the software. All times are UTC.

| Date and time | What the record establishes | Primary record |
| --- | --- | --- |
| 2025-11-25 12:10:10 | The predecessor, `med-paper-assistant`, recorded its PubMed search implementation and MCP integration. | [Predecessor commit](https://github.com/u9401066/med-paper-assistant/commit/3caef4b10cfb9c27c705d9ac512854d4528bfd81) |
| 2025-12-02 13:44:15 | GitHub created the standalone repository (21:44:15 in Taiwan). | [GitHub repository metadata, field `created_at`](https://api.github.com/repos/u9401066/pubmed-search-mcp) |
| 2025-12-02 20:49:06 | The root Git commit records extraction of the library. At 21:14:56 the predecessor added this repository as a submodule. | [Root commit](https://github.com/u9401066/pubmed-search-mcp/commit/735113cc3d6c8fe08cbb8a821983fa2dbb87ff5e) · [Submodule change in the predecessor](https://github.com/u9401066/med-paper-assistant/commit/68701dfce294a7ee241ddc6924a7a382313b6140) |
| 2025-12-08 00:26:46 | PyPI records the upload of the 0.1.0 wheel, followed by the source archive two seconds later. | [PyPI 0.1.0 files](https://pypi.org/project/pubmed-search-mcp/0.1.0/#files) · [File timestamps](https://pypi.org/pypi/pubmed-search-mcp/0.1.0/json) |
| 2025-12-14 03:25:29 | The v0.1.13 commit declared a switch from MIT to Apache 2.0. Consult the license shipped with the version you use. Release v0.10.0 restores the standard Apache text, including section 8. | [Root MIT license](https://github.com/u9401066/pubmed-search-mcp/blob/735113cc3d6c8fe08cbb8a821983fa2dbb87ff5e/LICENSE) · [v0.1.13 change](https://github.com/u9401066/pubmed-search-mcp/commit/eda59af5c1ce9d227ebf402ba5fd47ac5934b283) · [Apache License 2.0](https://www.apache.org/licenses/LICENSE-2.0) |

To reproduce the creation lookup, run `gh api repos/u9401066/pubmed-search-mcp --jq .created_at`. In a full Git clone, `git log --max-parents=0 --format="%H %cI %s" origin/master` shows the root commit. A registry upload independently dates a distributed artifact. For a historical claim about a particular feature, cite its implementing commit.

Four Entrez modules have identical Git blob IDs in the predecessor immediately before extraction and at the root of this repository. They are `base.py`, `batch.py`, `search.py` and `utils.py`. For example, `search.py` has blob ID `85979059d0d4a87ac0f70a20fcf7f81783998119` in both trees. The matching file contents corroborate the extraction recorded in the commits. [Predecessor tree](https://github.com/u9401066/med-paper-assistant/tree/3632a130734b42da20c1297b30ad807fc8e9542a/src/med_paper_assistant/infrastructure/external/entrez) · [Standalone tree](https://github.com/u9401066/pubmed-search-mcp/tree/735113cc3d6c8fe08cbb8a821983fa2dbb87ff5e/src/pubmed_search/entrez)

The earliest entry in the GitHub Releases list when checked on November 20, 2026 was v0.5.8, published May 11, 2026. The PyPI archive above documents the earlier distribution. GitHub recognizes the corrected preview license as `Apache-2.0`. [GitHub release v0.5.8](https://github.com/u9401066/pubmed-search-mcp/releases/tag/v0.5.8) · [License detection at the correction commit](https://api.github.com/repos/u9401066/pubmed-search-mcp/license?ref=bfb87346c968e6581eb62e75583d7bece183c111)

## One source for each responsibility

| Source | Purpose |
| --- | --- |
| [main.tex](publication/main.tex) | The only current manuscript; complete methods, results, limitations and proposed evaluation |
| [references.bib](publication/references.bib) | Reviewed scholarly bibliography |
| [Reference review](publication/references-review.md) | Primary-source checks, claim scope and corrected old citations |
| [Evidence map](publication/evidence.md), [hash manifest](publication/evidence.json) | What each existing measurement supports, and what it does not |
| [Evaluation protocol](publication/evaluation-protocol.md) | Proposed controlled comparison and which parts later rounds have carried out; not a preregistration |
| [CITATION.cff](https://github.com/u9401066/pubmed-search-mcp/blob/master/CITATION.cff) | Canonical **software** citation and release metadata |
| [Historical originals](archive/publication/README.md) | Superseded January draft, old TeX, bibliography and PDF; do not cite their claims as current results |

## Read the existing evidence correctly

- **R1, three models, five tasks, ten runs per arm:** the plugin improved 3 of 15
  cells, worsened 1 and left 11 without a detectable difference. Haiku's costs
  fell in every task; Sonnet and Opus paid 1.3 to 7.4 times the native cost.
- **R5, one 2,074-record screen:** guided ledger use raised Opus's F2 by 0.115 ±
  0.044 at 2.6 times the cost. Three runs per arm on one topic. Without guidance
  (two runs) no difference was detectable. No arm had a shell; repeated with one
  (December 28), the guided gain was no longer detectable (+0.031, 95% interval
  -0.026 to +0.088).
- **Research history (R3, R5):** the claim check and the grader read the same
  citation source, so a link precision of 1.0 is not independent evidence.
- **Replays (ordering, stopping, second look):** no model was called. The first
  two reveal reviewers' decisions, which are less noisy than an agent's.
- **NFCorpus and scheduling (September 2026):** component measurements of earlier
  revisions, kept in the appendix.

## Build locally

From the repository root, validate evidence hashes and bibliography keys and
generate tables without TeX, provider requests, or agent calls:

```bash
uv run --frozen python scripts/build_publication.py --prepare-only
```

Install [Tectonic](https://tectonic-typesetting.github.io/) separately, then:

```bash
uv run --frozen python scripts/build_publication.py --tectonic /path/to/tectonic
```

The first Tectonic run may download its TeX support bundle. It does not call
PubMed or run a benchmark. Local outputs live in ignored `build/publication/`:

- `main.pdf`: compiled reading copy.
- `arxiv-source.zip`: allowlisted TeX sources, generated tables and figure, bibliography
  source and resolved `main.bbl`; no PDF, logs or historical drafts.
- `manifest.json`: source, citation metadata, builder and evidence hashes.
- `software-citation.bib`: generated from `CITATION.cff`.

`--prepare-only` invalidates old compiled artifacts so a previous PDF cannot be
mistaken for the current validated build. Do not edit generated tables, the figure or copies
in `build/`. Update a measured result by adding a dated report, reviewing its
scope, then intentionally updating `evidence.json`; never rewrite old evidence
to obtain a desired paper result.

Local compilation is not an arXiv submission check. Before actual upload, the
author must review the final text, the conflict-of-interest and AI-assistance
statement, authorship, manuscript license, declarations and contact details;
then follow [arXiv's TeX instructions](https://info.arxiv.org/help/submit_tex.html)
and inspect the PDF produced by arXiv. No submission is performed by the builder.

## Cite the released software

Use GitHub's **Cite this repository** or [CITATION.cff](https://github.com/u9401066/pubmed-search-mcp/blob/master/CITATION.cff), and
record the version or exact commit used by an experiment. The generated BibTeX
also includes the release version. Cite the software today; add a manuscript
citation only after an actual public manuscript identifier exists. An arXiv
placeholder or invented DOI must not become `preferred-citation`.

The author-approved name and institution replace the old username-only citation.
The existing software contact email is retained in CFF; no new corresponding
author address is invented for the manuscript.
