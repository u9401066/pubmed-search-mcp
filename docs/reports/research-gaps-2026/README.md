# Research-gap candidates R4: data

Machine-readable results behind the
[research-gap candidates R4 report (繁中)](../research_gaps_r4_2026-12-09.md).
The method was fixed in [`docs/design/RESEARCH_GAPS.md`](../../design/RESEARCH_GAPS.md)
section 6 before these runs.

| File | Content |
| --- | --- |
| `r4/structures.jsonl` | One line per topic and cut (7 pre-registered topics, cuts 2015 and 2018): every pair of research lines with its similarity, cross-citation lift, candidate flag and follow-up outcome (papers citing either line, both lines, both with a primary study, first bridging year), and every line with its activity and rebuild outcome |
| `r4/summary.json` | The comparisons of the protocol: candidate vs low-link dissimilar pairs, per-structure comparison, Spearman correlations, the post-hoc primary-only bridges, and the stalled / dormant / active line groups |
| `r4/stated.json` | Stated-gap sentences of the 20 newest reviews at the 2018 cut of each topic (a sample to read; not scored) |
| `r4-declining/` | The same for an exploratory set chosen after the main results: aprotinin, hydroxyethyl starch, rosiglitazone, droperidol, intra-aortic balloon pump and vertebroplasty, cuts 2012 and 2015 |
| `scripts/r4_gaps.py` | The evaluation |

Reproduce (PubMed and iCite only; no model and no API key; a few minutes per
set):

```bash
uv run python docs/reports/research-gaps-2026/scripts/r4_gaps.py \
    --output docs/reports/research-gaps-2026/r4
uv run python docs/reports/research-gaps-2026/scripts/r4_gaps.py \
    --output docs/reports/research-gaps-2026/r4-declining \
    --topics "aprotinin,hydroxyethyl starch,rosiglitazone,droperidol,intra-aortic balloon pump,vertebroplasty" \
    --cuts 2012,2015
```

The script computes lines and candidates with the server's own functions
(`pubmed_search.application.chronicle.gaps`, `flow_branches`), so a change to
them shows up as a change in these numbers. PubMed and iCite keep adding
records and citations, so a rerun later can differ slightly.

Retain these files unchanged; a new measurement belongs in a new dated report.
