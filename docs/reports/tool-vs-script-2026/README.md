# Layer 1: a command-line tool against a reference program that calls the raw public APIs

> The specification the reference programs were written from. Results: [report (繁中)](../tool_vs_script_2026-12-24.md).
> `probes/` and `expected/` hold the first run's questions, which are spent: they led to fixes.
>
> To run it again, copy `scripts/` to an empty folder, create `probes/` in it, change `SEED` in both `common.py` files,
> run `python3 -I ref/<family>.py generate` for each family, then `R8_TOOL=/path/to/pubmed-search ./run_all.sh`.
> At one request a second the 600 probes take about two hours.

600 probes. Each probe is answered twice, by a reference program (`ref/<family>.py`) and by an adapter around a
command-line tool (`tool/<family>.py`). Both write the same canonical JSON; a comparer checks every field.
A difference is later judged against the provider's raw XML/JSON, so neither side is assumed right.

## Files
- `probes/<family>.jsonl`: one probe per line, `{"id": "<family>-001", "family": ..., "input": {...}}`.
  Written once by `python3 -I ref/<family>.py generate` from a fixed rule and seed 20261224, never by hand.
  Sample from the provider (random MeSH headings, random PMIDs in stated ranges, journals), across years 1975-2026,
  topics and record types. Do not pick examples because they look good. State the rule in the module docstring.
- `python3 -I ref/<family>.py answer IN.jsonl OUT.jsonl` writes `{"id":..., "answer": {...}}` per probe, resumable
  (skips ids already in OUT). An item the provider cannot answer after retries is `{"id":..., "error": "..."}`.
- `python3 -I tool/<family>.py answer IN.jsonl OUT.jsonl` does the same through the tool. Extra key `"stated"`:
  the tool's stderr messages and exit code, so that an honest "incomplete" can be told from a silent error.
- Standard library only. `ref/common.py` (shared HTTP) already exists: read it, use it for every request.

## Rules
- PMIDs, DOIs and NCT numbers are strings; counts and years are integers; unknown is null; lists that are sets are
  sorted (PMIDs numerically). Text is compared after NFKC, whitespace collapsing and lower case.
- Reference programs parse raw XML with xml.etree and must not use any third-party PubMed wrapper.
- No personal data in requests: tool=lit-eval, email=benchmark@example.invalid.
- At most 1 request a second in total while you develop (common.py enforces it through a shared lock); test with
  5-10 probes per family. Do NOT run the whole family: the operator does that later.

## Families (number of probes; input -> answer)
| family | n | input | answer |
|---|---|---|---|
| count | 60 | `query`, optional `since`,`until` (publication years) | `count` |
| set | 60 | `query` (true size 20-4000), optional years | `count`, `pmids` (whole set) |
| types | 40 | `query`, `type` one of rct, systematic_review, meta_analysis, review, case_reports | `count`, `pmids` tagged so by PubMed |
| records | 70 | 6 `pmids` | `records`: [{pmid, title, journal (ISO/MEDLINE abbreviation), year (journal issue year, else article date), doi, pmcid, volume, issue, pages, first_author_last}] |
| status | 60 | 5 `pmids`, oversampling retracted / concern / corrected | `items`: [{pmid, retracted, concern, corrected (booleans), notice_pmids (of retraction)}] |
| metrics | 30 | 30 `pmids` | `items`: [{pmid, citation_count, rcr}] from NIH iCite |
| citing | 50 | `pmid` (5-3000 citers) | `pmids`: union of iCite cited_by and PubMed elink pubmed_pubmed_citedin |
| refs | 40 | `pmid` | `pmids`: union of iCite references and elink pubmed_pubmed_refs |
| shared | 30 | 4-8 `pmids` on one topic | `works`: [{pmid, cited_by: [pmids of the set]}] cited by >= 2; `edges`: [[citing, cited]] inside the set |
| refcheck | 60 | 5 `references` as strings in mixed styles; half have one planted error (year, volume, first page, journal, first author), some are invented | `items`: [{n, pmid or null, wrong_field or null}] |
| quotes | 40 | 5 {pmid, quote}; some changed by one number or word | `items`: [{n, verbatim}] |
| fulltext | 30 | `pmcid` (open access) | `sections` (titles in order), `tables`: [{label, rows, columns}], and `cells`: 5 seeded {table, row, column} -> text |
| strategy | 15 | `lines` {name: query} with `#name` references, `seeds` | `lines`: {name: {count, seeds_found, seeds_missed}} |
| trials | 10 | `nct` list or a condition/intervention search | registry fields: status, phase, enrollment, allocation, has_results, primary_completion_date |
| mesh | 5 | term | descriptor UI, preferred name, tree numbers, entry terms |
