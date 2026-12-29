# PubMed Search MCP Tools Usage Guide

Capability-first guide for using the 46-tool PubMed Search MCP surface without treating the tool list as a menu to memorize.

**Language**: **English** | [繁體中文](TOOLS_USAGE_GUIDE.zh-TW.md)

## Reading Order

1. Start with the capability family that matches the user intent.
2. Use session tools to reuse the latest result set instead of asking the model to remember PMIDs.
3. Export citations or notes only after the evidence set is clear.
4. Use the raw [tools index](../../src/pubmed_search/presentation/mcp_server/TOOLS_INDEX.md) only when you need exact tool names.

## Input formats and validation

All 46 tools use a shared input contract (metadata `contractVersion: 4`).
The server first corrects unambiguous representations, then validates the entire
request before executing the tool. Prefer native JSON; `tools/list.inputSchema`
also advertises the text form of containers, numbers and booleans. Choices are
published as plain enums; other case and spacing is accepted without being listed.

| Declared field | Automatic correction |
| --- | --- |
| Object or array | One JSON string layer at each declared container field; optional JSON code fence |
| Integer | ASCII decimal string, including surrounding ASCII whitespace, becomes an integer |
| Number | Finite decimal string becomes a number; the original bounds still apply |
| Boolean | `"true"` or `"false"`, ignoring ASCII case/outer whitespace; `"false"` becomes **false** |
| Enum / discriminator | Unique match after ASCII case and outer-whitespace normalization, including `kind` and `action` |
| PMID / PMCID / DOI | Shared rules across scalar fields, article `source.value`, session requests and batches; prefixes, official article URLs, surrounding whitespace and inline backticks |
| PMID batch | Native string array, JSON array string, delimited text, or one identifier per Markdown bullet/numbered line |

For example, the reported `fetch_article_details(pmids='["33053718", "36170657"]',
output_format="markdown")` works directly. `read_session(request='{"action":" SUMMARY ",
"include_history":"false","history_limit":" 10 "}')` also needs only one call.
PMID text accepts comma, whitespace/newline, semicolon, pipe and Chinese
`，` / `；` / `、` separators. Markdown examples: `- 33053718` and `1. PMID:36170657`
on separate lines. Every array or Markdown item denotes exactly one identifier.

PMID URLs must use `pubmed.ncbi.nlm.nih.gov/<PMID>/`. PMCID URLs use
`pmc.ncbi.nlm.nih.gov/articles/PMC<ID>/` or the legacy
`www.ncbi.nlm.nih.gov/pmc/articles/PMC<ID>/`. DOI URLs use `doi.org` or `dx.doi.org`.
Only HTTP(S) article URLs are parsed; credentials, explicit ports, queries,
fragments and foreign hosts are rejected. Parsing does not fetch the URL.
Gene IDs and compound CIDs remain positive ASCII digit strings.

The five batch tools (`fetch_article_details`, `get_citation_metrics`,
`prepare_export`, `save_literature_notes`, `build_research_chronicle`) validate
**every** item before deduplicating in first-seen order. Empty, null, numeric,
boolean, nested or malformed array items reject the whole batch. `last` remains
available only where documented, as the sole batch value; `fetch_article_details`
requires explicit IDs. The raw batch limit is 1,000 items / 100,000 text characters;
Chronicle additionally limits the evidence set to 500 unique IDs.

No guessing of field names, enum synonyms, yes/no or 1/0 booleans, scientific
notation, Unicode digits, leading-zero identifiers, filenames or opaque IDs.
Values outside numeric bounds are rejected, never clipped. Free-text fields such
as `query`, `pipeline`, `config`, and `unified_search.sources` retain their own
syntax; the shared boundary does not rewrite them. String/container unions with
ambiguous meanings also retain their string branch. Unknown fields, duplicate
JSON keys, NaN/Infinity and Python list literals remain invalid. Encoded containers
are limited to 1,000,000 characters, with a schema traversal depth limit of 32.

The schema describes transport representations; a field that also accepts JSON text has a
string branch saying so, and its native branch describes the value after decoding. Named identifier
formats and numeric-branch bounds describe validation after decoding. Generic JSON
Schema clients may not enforce these semantic constraints; the server does.
Successful normalization is recorded in response `_meta.pubmed-search.normalizations`
with paths and rule names only (at most 20 distinct entries), leaving successful
Markdown/JSON/TOON bodies compatible.

Argument failures return `isError: true`, with the same safe error information in
`structuredContent` and the text response. For example:

```json
{
  "status": "invalid_input",
  "executed": false,
  "errors": [{
    "code": "out_of_range",
    "path": "/request/history_limit",
    "message": "Use a value within the published bounds.",
    "expected": {"type": "integer", "minimum": 1, "maximum": 100}
  }],
  "error_count": 1,
  "truncated": false,
  "recovery": {
    "action": "correct_arguments",
    "retry_unchanged": false,
    "instruction": "Correct the reported fields using expected constraints, then call the same tool."
  }
}
```

Paths are JSON Pointers into the **decoded** request (`/pmids/1` identifies the
second item). Unknown keys are not echoed; their parent object and `allowed_fields`
are returned instead. Invalid/missing discriminator errors point to `kind`/`action`
and list valid choices. Up to 20 distinct issues are returned with the total count.
PMID batch JSON syntax, duplicate-key and size errors retain `invalid_json`,
`duplicate_key` and `input_too_large` codes. Integer/number unions accept decimal
strings; a free-text union branch preserves the literal string.
Correct the reported fields together, preserve the rest, and retry once; do not
repeat unchanged arguments or retry a write merely because execution failed.
Only argument validation can assert `executed: false`; application/provider errors
retain their existing result contracts. This is not a guarantee that every
business-rule or external-service failure can be repaired in one call.

Implementation phases and verification: [agent input contract](../design/AGENT_INPUT_CONTRACT.md).

## The 8 Capability Families

![PubMed Search MCP capability map](../images/tool-capability-map.svg)

| Capability | Primary Tools | Use When |
| --- | --- | --- |
| Search entry | `unified_search` | The user wants papers, articles, or a first pass over a topic. |
| Query intelligence | `analyze_search_query`, `validate_pico_plan`, `generate_search_queries` | The query needs MeSH, agent-provided PICO handoff, synonym expansion, or strategy planning. |
| Discovery | `fetch_article_details`, `find_related_articles`, `find_citing_articles`, `get_article_references`, `build_citation_tree` | The user has seed PMIDs and wants context, related work, or citation lineage. |
| Full text and figures | `get_fulltext`, `register_fulltext`, `get_text_mined_terms`, `get_article_figures` | The user needs article body text, evidence sections, entities, captions, or image URLs. |
| External biomedical data | `search_gene`, `get_gene_details`, `search_compound`, `get_compound_details`, `search_clinvar` | The research question moves from papers into NCBI gene, compound, or clinical variant data. |
| Evaluation and research evolution | `get_citation_metrics`, `build_research_chronicle`, `read_research_chronicle` | The user asks what matters, what changed over time, or how fields compare. |
| Persistence and sessions | `research_workspace`, `read_session` and the eight pipeline tools | Resume a research decision, reopen a result, or repeat, audit, schedule or save a search. |
| Export and local notes | `prepare_export`, `save_literature_notes` | The user wants Zotero/EndNote/BibTeX files or local Markdown/wiki notes. |

## Intent Routing

| User Intent | Recommended Flow |
| --- | --- |
| Quick literature search | `unified_search(query=..., limit=...)` |
| Clinical comparison | Agent P/I/C/O -> `validate_pico_plan` -> `unified_search(pipeline="template: pico...")` |
| Systematic review seed | `analyze_search_query` -> `generate_search_queries` -> PubMed complete set: `unified_search(sources="pubmed", options="all")` -> record pages -> `pipeline_screening`; other sources: `unified_search(options="systematic")` |
| Provider-native semantic retrieval | `unified_search(sources="openalex", options="native_semantic")` |
| Important paper exploration | `fetch_article_details` -> `find_related_articles` / `find_citing_articles` / `get_article_references` |
| Full-text synthesis | `get_fulltext` -> `get_text_mined_terms` -> structured summary |
| Zotero handoff | `prepare_export(pmids="last", format="ris")` or Zotero Keeper import tools |
| Local knowledge-base notes | `save_literature_notes(pmids="last")` |
| Resume a literature investigation | `research_workspace` with `read` loads prior decisions, source handoffs and outstanding actions. [Worked example](ADVANCED_RESEARCH_WORKFLOWS.md#resume-a-research-workspace) |
| Repeatable search workflow | `save_pipeline` -> `unified_search(pipeline="saved:<name>")` |
| Screen or extract with a team of agents; find counter-evidence, conflicts, consensus or gaps | `evidence_ledger`: `create` -> `seed` (pmids, a saved pipeline, or a purpose) -> each agent loops `next_batch` / `record` -> `summary` -> `check` -> `close` |
| Deliver an evidence table or a cited answer | `evidence_check(items=[{pmid, quote, number}], expected_pmids=[...])`, fix what it reports, then deliver |
| Systematic review / meta-analysis | `save_pipeline` with `retrieval: exhaustive` -> `unified_search(pipeline="saved:<name>")` -> `get_pipeline_history(view="prisma_s")` -> `prepare_export(pipeline_run="<name>")` -> `pipeline_screening` |

Zotero Keeper should remain an external integration boundary. PubMed Search MCP produces official RIS/MEDLINE/CSL JSON exports, local RIS/BibTeX/CSV/MEDLINE/JSON exports, and local wiki notes; Zotero Keeper or another client owns Zotero import, duplicate handling, and library-specific policies.

## The `pubmed-search` shell command

An agent with a shell can take whole result sets to files instead of reading them page by page. `pubmed-search` calls the same services as the tools above. Run it as `uvx -q --from pubmed-search-mcp pubmed-search ...`, or plainly as `pubmed-search` where the package is installed. The server's instructions name the running version (`pubmed-search-mcp@<version>`), so uvx reuses the environment the server was started from. A stdio server installed from a checkout, a local file or git names its own `pubmed-search` by path instead, because the published version may lack its changes. Over HTTP the server always names the published version: the client may be on another machine.

Prefer the command to save, filter, count or join many records, to read chosen parts of a full text, or to check a reference list in a script. Prefer the MCP tools for a few results to read now, for literature sources other than PubMed, and for anything that must be remembered (pipelines, PRISMA-S records, the evidence ledger, chronicles): the command stores no research state.

| Command | Output |
| --- | --- |
| `search QUERY` | The PubMed query as written; what PubMed read otherwise is said on stderr, and only an author whose surname PubMed does not know, so that it searched the initials alone, is put in quotes (`ran:` shows it). An unknown surname before a written-out first name and an initial (`Katzenbacher Ulrich M[au]`) can as well be a word beside the name `Ulrich M`, so the query stays, and the warning says that PubMed left the surname out and names the form to write: `"Katzenbacher Ulrich M"[au]`. 50 records by default, `-n N`, or `--all` (up to 100,000). `--type rct,meta`, `--since`, `--until`, `--sort relevance\|date\|citations` (citations order the whole set; a cut among equally cited records is named on stderr). `--file` runs one query per line and gives one table with the columns `query` and `hits`; a line that finds nothing, or nothing the filters keep, has a row without `pmid`, and a line that cannot be used does not stop the others (exit 3). Lines are read as in `count`: one word and a colon are the name of the line, also in a title (`3: TITLE`, with the number of the line, searches a title whole and has `3` in `query`; a line without a name or number has its text there), and stderr names those that may have been meant as words: a word before a title or plain words that no other line refers to. An issue that several lines share is said once. Lines that share a name are listed as `NAME (line 1)`, `NAME (line 2)`, and `#NAME` then means none of them. `--grep REGEX` keeps the records with a match in the title, in one section of the abstract (in all of it when it has none), or in one MeSH heading (with its subheadings when `--fields` names `mesh_full`), publication type or keyword, shows the text around it in `match` and says how many it left out, also with `--file`; `12579` also finds 12,579, 12 579 and 12·579, and `0.65` finds 0·65. Given several times, each pattern has to match somewhere in the record, not in the same place. `--screened IDS/FILE` leaves out records already read, before the limit, and stderr says how many; with `-n` they are looked for among the first 9,999 hits. Known citations and titles go to `check-refs` |
| `count QUERY...` | One line per query: hits, PubMed's translation, terms it did not find; for a MeSH heading that does not exist stderr names the right one, and it says when PubMed did not apply a field tag, a distance such as `[tiab:~3]` or a wildcard: it has no `?`, `#` or `$`, and it ignores a `*` with fewer than 4 characters before it, spaces included (`fat*` finds only fat, `"in vi*"` works). PubMed ignores a tag behind a parenthesis, `(a OR b)[tiab]`, and searches one it does not have, `(a OR b)[abstract]`, as a word that is joined with AND: tag every term. `--file` takes lines of `name: query` that may use `#name`; `--seeds IDS` (a file or `a,b,c`) shows which known studies each line misses, the fewest lines that together find them all, and for a line that only joins others with `AND` and `NOT` which of those lose each study. `--since` and `--until` limit every line as in `search`; known studies outside those years are named. `--compare A B` also counts `A AND B`, `A NOT B` and `B NOT A`; repeat it for another pair. A QUERY that is the name of a line of `--file` is refused. `--fields line,count` leaves the query and its translation out |
| `fetch ID...` | Records by PMID, PMCID or DOI; `--grep` as for `search`. `--format text` prints them to read, see below. With the column `abstract`, stderr names the notices of a correction or retraction of which PubMed has no text and that PMC lists; read them with `fulltext`, one at a time, because a page of PMC is read for one article only. For a DOI without a PubMed record stderr gives the address of Crossref, which may have it |
| `fields` | What each column means |
| `sources` | Every external service the software can ask, what it is for, and whether it is on, off or needs a setting on this machine (names of the variables, never values). `--role fulltext` lists those for full text in the order in which they are asked. Sends no request. The resource `pubmed://sources` has the same, and [External services](../providers/EXTERNAL_SERVICES.md) explains it |
| `citing`, `refs`, `similar ID...` | Every linked record, with the input paper it belongs to in an added column. `--match QUERY` keeps the linked records a PubMed query also finds: `'1[uid] OR 2[uid]'` asks which of many papers cite these records, `'all[sb] NOT review[pt]'` leaves a type out, `'"2015/03/02"[crdt] : "3000"[crdt]'` keeps those that entered PubMed from a day on (`--since` and `--until` take years), and `'review[ptyp:noexp]'` a type without its narrower ones. `--fields +listed_by` says who lists the citation: `pubmed`, `icite`, or `elink`: only NCBI's ELink has it, and it was not found by PMID or DOI in the PubMed record of the citing paper. Such a citation is often a wrong match, sometimes a cited book or another version of a cited review; stderr names each one that is written. It also names a citation whose cited paper is over a year newer than the citing one by the dates of the two PubMed records: the citing paper had an earlier or unpublished version, or the link is wrong; both stay in the list. When no record is read for the list (`--fields pmid`, `shared --edges`), only a cited paper with the higher PMID is compared, which leaves out a citing paper that PubMed added years late. For `refs` and `shared`, stderr also names the PubMed records that have the DOI of a reference but did not match its citation by first author or title as PubMed writes them: they are not counted, because such a DOI is often wrong, but some are the cited paper, with the author's name in another form, a cut or translated title, or one under three words, which is not compared. `expand` leaves such records out without naming them. Books and chapters that cite a paper are not listed, and citations of a book or chapter are recorded only in part `--screened IDS/FILE` leaves out records already read, before the limit. A paper that NIH iCite lists as citing itself is left out and named, because iCite's count of citations includes it. When NCBI's ELink does not answer, the links of the PubMed records and of iCite are still written, stderr says that those only ELink has are missing, and the exit code is 3. A linked PMID without a PubMed record is named on stderr and is no failure. `refs` lists the references in the order PubMed has them, then those only iCite lists; a row is not the reference number, which is in `fulltext ID --section references`. |
| `shared ID...` | References several papers have in common (`--min`), and which of the papers cite each other; `--edges` lists the citation pairs with the columns `citing`, `cited` and `listed_by`, also between two files (`shared reviews.tsv trials.tsv --edges`), and takes no `--fields`, `--min` or `-n`. Versions of one work published in several journals count once, see below; `--by-pmid` counts each PMID on its own |
| `expand --included ID...` | What the given papers cite, are cited by and resemble, in one ranked list: the candidates `evidence_ledger` action `expand` would propose, without a ledger. `--screened F` leaves records out. `--type`, `--untagged` and `--match QUERY` work as on `citing` and apply before the limit; by words of title and abstract: `expand --included seeds.txt --all --fields pmid -o e.tsv; fetch e.tsv --grep REGEX`. `--min-links 2` keeps every record linked by citation to two or more of the papers, in either direction, each paper counted once; `--no-similar` leaves out PubMed's similar articles. `links` is the number of papers, `linked_to` names each with the direction (`cites:PMID`, `cited_by:PMID`, `similar_to:PMID`), `--fields +listed_by` the source of the citations. The given papers are not listed; stderr has the number of citations among them. 50 by default, `-n N` or `--all`; with `--min-links` the whole set. The total is counted after `--since`/`--until`, `--type` and `--match`, and what they left out is said |
| `fulltext ID...` | The article as Markdown with its supplement legends and reference list; `--toc` (sections, sizes and the captions of tables and figures; with `--section NAME`: only the parts of that section), `--section NAME` (`--section abstract` alone reads the abstracts from PubMed and waits for no full text; an article without one there is named), `--skip NAME` (leaves a section out, repeatable), `--table 1,3` (numbers or labels, or `all`, or the heading the tables stand under, or else words of a caption or heading, such as `baseline`: stderr then says which tables they picked; with `--format tsv` each line starts with the label of its table when several tables are asked for or the words pick several, while a single table prints its cells alone), `--grep REGEX` (matching sentences, also those in the notes of a table, and table rows, with their place; `columns` has the column headings of a row, or says instead that the source marks none or has more or fewer of them than cells (`5 headings for 4 cells: not aligned in the source`; `--table` shows both); `where` names the row above it that the source shows: the one it is `indented under`, or the last labelled one with cells empty that this row fills, mostly its variable but sometimes the reference group before it; case-sensitive when the pattern has a capital letter; given several times, a passage that any of the patterns matches is printed, unlike for records, where each has to match, and stderr has the number for each; matches in the reference list are only counted on stderr, unless `--section references` is given; `--fields +cites` adds the references that the sentence, row or legend cites, as `12:PMID`, `12 (doi ...)` or `12 (no PMID)`: the number or name in the reference list, else the position there. In a Cochrane review a link names a study, and every report of it is listed under that name (`ANISA 2016:PMID`; `Lee 2019 (no PMID, 2 entries)` stands for two reports without one). Only links in the XML of the article count, and the numbers between the linked ends of a range such as `3-5`; where the source does not make these certain, `1-4 (only the linked ones listed)` stands beside the linked ones; stderr names the articles for which nothing can be read and says why: no full text was read, the text is from a web page or PDF, no link leads to an entry of the reference list, or the source has no links). A row of a table is `\| cell \| cell \|` (a pipe within a cell is `\\|`) and `\|---\|---\|` stands below the heading rows at the top of a table that the source marks, so every table row of a saved text starts with a pipe; `←` in a heading row marks a column covered by the heading to its left. A text that is an earlier version than the PubMed record, such as a preliminary report, is named on stderr. Under each figure caption stands the address of its image, that none was found, that the lookup did not finish, or that PMC answered with a browser check, which stderr says too; ask again after a few minutes. Never cut; give all IDs in one run, not one run per article (`fulltext ID ID ID -o texts/ --images`), and they are printed as they are read; `-o DIR/` writes one file per article and makes the directory; so does a name without extension when several articles are written as text (`-o all.md` stays one file), and the summary has one line for each file with its size, the number of saved images and the source of its text; one line on stderr names the options that apply to these texts, not with `-q`. `--images` saves the images of the figures in that directory too, from the PMC Open Access files and the PMC image server only, up to 20 MB each and 60 MB per article. A correction or retraction is named with what its notice says, or with where to read the notice; when the quotation is cut or speaks of a table or figure, it is followed by where the whole notice is. The heading of an article names its supplementary files, with their address among the PMC Open Access files or else the page of the article (`--supplement` [reads them](#supplementary-files)), and says when the source has no figures (an image that stands in the text without one is listed as `Image FILE`); with `--grep` or `--toc` over several articles one line on stderr names the articles that have such files. `--skip introduction --skip discussion --skip 'back matter' --skip references` prints everything else. `--skip` takes the names that `--section` takes, several with commas; an article without such a section is no error, and stderr names those that left nothing out in any article. Tables that the source keeps under a skipped section go with it, and stderr names them with the command to read them. A section of two parts such as Results and discussion goes only when both are named, and a heading that only has the word, such as Discussion topics, stays. With `--table` it takes tables away from those asked for, and stderr names them. With `--section` instead, any heading that none of the names covers is missing too. `--section results` points to tables that the text links to and the source keeps under another heading. If rows of a table in the source are not in the text, stderr says which table is incomplete and the exit code is 3. An article nobody hands out is refused after about 15 seconds, with the page of the article to open, the reasons, what was not waited for and the best links of other sources, which are not checked and can be another version, and gives its abstract marked ABSTRACT ONLY, with its reference list when a source has that (exit code 3); only a copy that a source lists as open, or a file that is arriving, is waited for longer, up to 60 seconds. Of several articles each one without text gets one line, its main reason and the free copy that another source lists, not checked, or else the page to open; what several have in common stands once at the end, such as those to run alone, because the page in PMC is read for a single article only, which the heading of the saved abstract says too. When PMC was rate limited or did not answer in time, an article of a batch is asked for once more; if that fails too, it is named first, as a temporary failure to run again. When PMC asks for a browser check, the reply names the page to open in a browser; in some networks the check passes after a few minutes, in others PMC asks every program. With `--images`, articles whose image addresses are only on their page in PMC are named with the command for one of them. |
| `trials` | Registrations of ClinicalTrials.gov: a search by `--condition`, `--intervention`, `--term`, `--sponsor`, `--status`, `--allocation`, `--phase`, `--results yes\|no`, `--since`/`--until` (years of `--date`: `start` by default, `primary-completion`, `completion`, `registered` or `results`), 50 by default, `-n N` or `--all`, with the registry's total; or `trials NCT...` for given numbers (arguments, a file or `-`; also read from the `registry` column of articles; numbers of other registries too, see below). `--papers` gives one row per trial and paper, see below. `--outcomes` and `--adverse` give the posted results and adverse events of given numbers, see below |
| `mesh TERM...` | The MeSH heading of each term or `none`, whether the term is the `heading`, an `entry_term` or only a `partial` match with candidates, the clause to search with, unique ID, tree numbers, broader and narrower headings and entry terms. The spelling as given decides first, then the one PubMed reads (`TNF-α` as `TNF-alpha`, without diacritics), then another plural or hyphen; `matched_term` shows which. `--file` takes one term per line. `year_introduced` is the years NLM's history note begins with: `2017(1991)` is a heading of 2017 with an earlier form in 1991, `2004, 1963-1993` one that was also a heading from 1963 to 1993. It is empty when the note begins with no year, as for most headings of the 1960s. `--fields +previous_indexing,all_narrower` adds the headings NLM used for the concept before, with their years, and every heading below this one, which `[Mesh]` searches too. `mapped_to` has the headings under which records with a supplementary concept are indexed (stderr names them too), `pharmacological_actions` the headings of what a substance does. `entry_terms` leaves out a term that only reorders the words of another one (`Neoplasm, Malignant`); `--fields entry_terms` gives all. The installed vocabulary answers; without one NCBI's MeSH database does, which does not give `all_narrower`. stderr says which, and what it lacks: a vocabulary installed by 0.25 or earlier has no `mapped_to` or `pharmacological_actions`, and one installed by 0.23 or earlier no year or previous indexing either, until `pubmed-search-mcp-mesh update` or the next automatic check rebuilds it |
| `check-refs FILE` | References one per line, numbered (`1.`, `1)`, `(1)` or `[1]`), or separated by blank lines with indented continuation lines, in Vancouver, AMA, APA, Harvard, MLA, Chicago, Nature or Elsevier style; one verdict each: `OK`, `FIX`, `RETRACTED`, `CONCERN`, `CORRECTED`, `NOT_FOUND`, `UNSURE`, `NOT_CHECKED`. `wrong_fields` names the fields to correct, also for a retracted or corrected paper, whose verdict is the notice. `--format jsonl` adds `corrections`, `notices` and the matched `record` with its DOI; for `UNSURE`, where the record may be another paper, `wrong_fields` stays empty, what differs is in `differences` and `corrections` is empty. `UNSURE` without a record means that the title, journal or year could not be read in the text, so that finding nothing says little. An entry that seems to hold two references is `UNSURE` too: put each on a line of its own. The table shows how each reference starts; `--fields +reference` prints it whole. `n` counts the entries and `number` is the number the list itself gives, which differs in a list with gaps. stderr names the entries that match the same record |
| `check-quotes FILE` | One quote per line (PMID, tab, quote; or the quote alone, to find its source, see below), checked verbatim against the PubMed title and abstract as `evidence_check` does: `OK`, `FAIL`, `NOT_FOUND`, `RETRACTED` and other notices, whose `detail` also says whether the quote is verbatim. Super- and subscripts match in any spelling (see [check an answer](#check-an-answer-before-delivering-it)); a quote that lost one so that a number changed (`105` for `10^5`) is a `FAIL` that says so, and so is one that begins or ends inside a word or a number (`significant` from `nonsignificant`, `900` from `900 000`). A `FAIL` shows the passage of the record closest to the quote, or the part of the quote that is there and the part that is not, or says that nothing there is like it. The parts around an ellipsis are judged one by one |

- **Input:** identifiers as arguments, a file, or `-` for stdin. A TSV, CSV or JSONL with a `pmid` column (or else `pmcid` or `doi`) works as it is, so the output of every command that prints a `pmid` column can be the input of the next; `count`, `fulltext` and `shared --edges` print none.
- **Output:** TSV with the same first columns everywhere (`pmid year journal type integrity citations title`). `--fields abstract,doi` picks columns, `--fields +doi` adds them; `pubmed-search fields` explains every column, `pubmed-search fields NAME` one; the columns that say how a record is tied to the papers asked about are always kept. `registry` lists the trial registrations and databank numbers PubMed has, and with `?` a trial number that only title or abstract have (`ISRCTN17896007?`), which may belong to another trial. A number that PubMed lists as digits alone has its databank before it (`ChiCTR 1800016396`). `refers_to` names the article a comment, erratum or retraction notice is about (`comment_on:21807543`). `journal` says `book: TITLE` for a chapter in a book (GeneReviews, StatPearls) and `book` for a whole book, so a count by journal does not take a book for one; `type` stays the study design. Tabs and line breaks in a value become one space; an unknown value is empty, never a guess. Special spaces in titles stay as PubMed has them. Several values in one cell are joined with `|`. `--format jsonl` keeps line breaks and uses `null`. `--format text` (`search`, `fetch`, `citing`, `refs`, `similar`, `shared`, `expand`) is for reading: one line with PMID, year, journal, type, first author and integrity, then the title and the whole abstract with a line per labelled section (or, where PubMed has only an `OtherAbstract`, such as one by PIP or in another language, its type and language instead of its text), then as `name: value` the other columns of `--fields` that have a value and what ties the record to the papers asked about; a line of `search --file` without a record says `no record`, or `not run`; it is no input for the next command. Many abstracts are long: save them with `-o abstracts.txt` and read the file in parts. `first_author` and `last_author` are columns too, with `--fields all` behind the older ones; the last one, which may be a group, is empty where PubMed keeps only part of the author list or may (10 authors in 1984 to 1995, 25 in 1996 to 1999). An unknown name in `--fields` is refused with the closest ones. `-o FILE` writes there and prints one line with the counts by type, one with what PubMed's `[pt]` counts in the set for randomized trials, systematic reviews, meta-analyses, reviews and case reports, and the retracted and doubted articles, each with its notice (only their number when there are more than five and the file has the column `integrity`). The two lines of counts differ because `type` puts each record in one class while a record can carry several tags. `-q` leaves out column names, summary and closing line, but never a problem or that more records were found than written.
- **Long runs:** after 15 s stderr says how far the reading is. A time limit (`timeout 100 pubmed-search ...`, that is SIGTERM) ends the reading of records and writes every row: those not read have only the PMID and what ties them to your papers, stderr counts them, and the exit code is 3 (`timeout` itself returns 124). Writing takes some seconds more for thousands of rows; further signals do not stop it; Ctrl-C at a terminal does, and so does a reader that takes nothing for 5 s. Use `-o FILE` then, because a limit can also end the program behind a pipe. Before the linked PMIDs are known nothing is written.
- **Counting ties:** the last column (with `--fields all` the one before `first_author`) names the given papers of a row, joined with `|`. At least two papers of each of two groups:
  `for g in a b; do pubmed-search citing $g.txt --fields pmid | awk -F'\t' 'split($NF, tied, "|") > 1 {print $1}' | sort > $g.two; done; comm -12 a.two b.two`
- **`year`:** the year of the issue as PubMed prints it. An issue over two years has its first year, an article without an issue the year it appeared online, and a book chapter its own year when PubMed has one. `--since` and `--until` ask PubMed for the publication date in print or online, so they can return a record with a neighbouring `year`; `--date issue` keeps only records whose `year` is in the range. `epub_date` is the day of the electronic publication and `issue_date` the date of the issue, as exact as PubMed has them. `crdt` ("entrez" in PubMed's history) is the day the record entered PubMed: a search on an earlier day could not find it. For a book or chapter it is the day of the last revision (StatPearls, GeneReviews) or the date of publication, so it does not show when PubMed first had it. `edat` can be the publication date when an older article was added late. `notice_dates` gives the `crdt` of each linked notice and `notice_titles` its title. `received` and `accepted` are the days the journal received and accepted the manuscript; they are empty when the publisher did not tell PubMed.
- **Authors:** `authors` has surname and given names, group authors among them. `author_details` has for every author, in order, `name`, `group` (true for a group author), `orcid` and `affiliations`; it is a list in jsonl and the same as JSON in a TSV cell. `orcids` lists only the authors with an ORCID iD, as `NAME:ID`. For most papers until 2013 PubMed has the affiliation of the first author alone, and for many older ones none; an author without an ORCID iD there can still have one.
- **`grants`:** each grant PubMed lists, with `id`, `acronym`, `agency` and `country` as printed; a list in jsonl and the same as JSON in a TSV cell. One project can have several spellings (`U01 CA084294`, `CA084294`), and an empty value does not mean that the work had no funding.
- **`mesh_full`:** the MeSH headings with their subheadings and `*` before a major topic, `Midwifery/economics/*methods`; `mesh` has the headings alone. When `--fields` names it (not with `all`), `--grep` reads it in place of `mesh`: `--grep 'midwifery.*methods'`.
- **`substances`:** the substances of a record with registry number and MeSH ID, `Oxaliplatin [04ZR38536J; D000077150]`, or the ID alone where there is no number, then its other supplementary concepts (drug protocols, rare diseases, organisms, populations). The name can be a chemical or an older one, so look for the ID, which `mesh` gives. Empty for a record that PubMed has not indexed yet.
- **`integrity`:** one word, the most serious that applies, in this order: `retracted`; `partially_retracted`; `expression_of_concern`; `corrected` (an erratum exists, or an editor's note that PubMed files as one, which only `notice_titles` tells apart); `updated` (no notice, but PubMed links another version: a newer one, or the article was republished in or from another record, also when PubMed types the corrected and republished article as an erratum too); then `notice_record` (the record is itself a retraction notice, an erratum or an expression of concern, not a study) or `none_found`. `none_found` means that the record links no notice. A few errata name their article by its place or DOI only, and PubMed then links neither record: `check-refs` and `verify_reference_list` look for these with one search per 50 references, by journal and title words, and report one only when it names this very paper and no other. A citation of nothing but the page range, or of journal, volume and issue, counts when the title of the erratum is also the whole title of the paper. An erratum whose title does not repeat that of the paper is not found. `fetch` and `check-quotes` do not look for unlinked errata. A corrected paper is still valid evidence, so leave out `retracted` and `notice_record` instead of keeping only `none_found`. PubMed gives some withdrawn articles in press only the type "Retraction Notice"; they are `notice_record` too.
- **`marks` and `notice_pmid`** (with `--fields +marks,notice_pmid`): `marks` lists every mark with the PMID behind it when PubMed has one, for example `retracted:38552648|replaced_by:38548406` or `expression_of_concern:N|corrected:N`. Links to another version have their own words, because that PMID is not a notice: `replaced_by`, `newer_version`, `republished_in`, `republished_from` (PubMed also uses this link to name the notice) and `retracted_and_republished_in` (on a record without a retraction link, PubMed does not say whether it is the notice or the replacement; without a PMID the link leads to the record's own DOI). A notice PubMed cites without a PMID is marked with that citation, `corrected (no PMID: Lancet. 2011 Jan 29;377(9763):382)`, and `(PubMed names no notice)` means that the record is only typed so. A preprint without `newer_version` may be published all the same, because PubMed does not link every one; stderr counts such preprints when `integrity` or `marks` is shown, and `similar PMID` or a search for the title may find the article. On a notice, `republished_article` names the new version of the article it is about. `notice_pmid` lists only the notices behind the word in `integrity`. `notices` cites every notice with journal, date and PMID, or `no PMID` when PubMed gives none.
- **`type`:** `rct`, `clinical_trial`, `non_randomized_trial`, `meta_analysis`, `systematic_review`, `systematic_review_meta_analysis`, `review`, `guideline`, `observational`, `trial_protocol`, `review_protocol`, `case_report`, `editorial`, `comment` and others; empty (`null` in JSONL) when nothing names a design. A trailing `?` means the design was read from the title or abstract because PubMed has not tagged it; a comment or reply that repeats the title of a trial is `comment?`, and a study whose title or abstract only announces it is a protocol. PubMed also tags protocols and later analyses of a trial as trials: `rct|protocol?` and `rct|secondary_analysis?` keep the tag and say beside it what title or abstract states, so leave them out with `$4 == "rct"`. `secondary_analysis?` alone is a secondary, post hoc, subgroup or pooled analysis of a trial that PubMed has not tagged. Only what a paper says of itself is marked, so no mark does not prove a main report. `--type` uses PubMed's tag with the narrower types PubMed files under it (`meta` finds Network Meta-Analysis), which new records lack, and some have only another one (a meta-analysis tagged Systematic Review); stderr says how many records found by the same query and dates state the type in title or abstract without its tag, and `--untagged` includes them with the stated type and a `?` (for `rct`, `trial`, `meta` and `systematic review`). Match several forms with a pattern: `awk -F'\t' '$4 ~ /meta_analysis/'`.
- **Merged versions (`shared`):** references count as one work when they have the same title (spelling and punctuation aside) and year, different journals and a leading author in common. A break between words makes no difference (`health care`, `healthcare`). `pmid` is the version most of the given papers cite, and among equals the lowest PMID; `co_published` names the others, `versions` lists for each its journal and the papers that cite it, `merged_on` the year and the shared authors. `near_identical` names references with nearly the same title that count apart, with the reason (another year, the same journal, other authors, or a title that differs), and papers by the same leading authors that came out together in two journals when one title mostly holds the other; parts and editions, whose titles differ in a number, are not named. Versions of one Cochrane review (the same CD number in the DOI) are named whatever their titles and years, and count once only with `--merge`. A pair whose reason ends with `same leading authors` is often one document with two titles or years. stderr lists such pairs; read them, and count those that are one work once with `--merge "18948368,18963350 26464394,26477702"`, which also joins the versions that each of them was merged with. Pairs that reach `--min` only together are named on stderr.
- **Trials:** `--fields` has every column of a registry extraction, and `--fields all` prints them: `arms` (type, label, interventions) with `arm_descriptions` and `intervention_descriptions`, `masking` with who is masked, `primary_outcomes` and `secondary_outcomes` with their time frames, and `primary_outcome_descriptions` and `secondary_outcome_descriptions` with the registry's text on each, start, primary completion and completion dates each with a `_type`, `submitted_date` (first sent to the registry), `registered_date` and `results_date` (first posted), `sponsor`, `countries`, `keywords`, `secondary_ids`, `org_study_id` (the sponsor's own number of the study), `acronym`; `trials -h` lists all. Values are the registry's codes (`NA` is its own "not applicable"), and `enrollment_type` says whether the number is `ACTUAL` or `ESTIMATED`. `result_pmids` holds the references the sponsor entered as results and whose citation, by month, is not older than the trial's start, and the papers in PubMed that carry the number in databank list, title or abstract, are typed as a trial and do not say, in title or abstract, that they are a protocol or design paper, secondary analysis or review; a secondary analysis that does not say so is among them. `result_sources` says for each `registry`, `pubmed` or both, or `pubmed incomplete` when PubMed did not answer, and after it what speaks against the paper as the report of this trial: `25058217:pubmed:before_completion` is from before the primary completion, so an interim or baseline report at best; `3_trials` names so many registrations, so it may pool them or be about another one; `another_trial` was entered by the sponsor and names another registration but not this one; `protocol`, `review`, `comment` and the like are what a paper the sponsor entered says it is; `not_in_pubmed` is a PMID PubMed has no record of. No mark means that none of this was found, not that the paper reports the outcome. stderr names the trials that have only papers with such a mark. These two columns read PubMed for every trial: for a fast listing of a large set choose `--fields` without them. An empty cell means that no paper is linked to the registration, not that none is published. References that are older or have too little of a date to tell (only the year the trial started) are in `doubtful_pmids`, and those the registry links by machine, which can be about something else, in `derived_pmids` (`--fields +derived_pmids`). ClinicalTrials.gov takes about 50 requests a minute from one address, so large sets are read at that pace, 1,000 trials a request.
- **Numbers of other registries:** jRCT, UMIN, JapicCTI, ISRCTN, the Dutch registers (NTR, NL, NL-OMON), ACTRN, ChiCTR, CTRI, EudraCT, CTIS, DRKS, IRCT, PACTR, TCTR, KCT, SLCTR and RBR are recognized. The digits identify the trial, and they belong to the registry named nearest before them, by acronym, full name or web address, up to 60 characters away without another digit: "ISRCTN, number 01027104", "www.umin.ac.jp/ctr/. Unique identifier: C000000137" and `CTRI-2021-07-035182` are found, and so are a `JPRN-` or `EUCTR` prefix and the country that WHO adds. ANZCTR, CTRI, Iranian, EU and old UMIN numbers (`C000000137`) have a shape of their own and need no name; the older form `ACTRN012606000274572` is the same trial as `ACTRN12606000274572`. A number in PubMed's databank list is read with the name of its databank, also when it is only digits. Papers that have the digits of another number without its registry are not counted; stderr names them. A misspelt acronym joined to the digits (`ACTRB126...`) is not found. A Dutch number after NL, or of up to three digits after NTR, is also a postal code, a coronavirus (NL63) or a pedometer (NL-1000); it counts only where PubMed lists it as a registration or title or abstract show it as one, such as by the word "register". Papers often give Dutch digits without letters. The later sites' addresses mean NL (`trialregister.nl/trial/6570`) and NL-OMON; `TC 1563`, `?TC=2018` and three or four digits after the register's name ("Dutch Trial Register number: 5589") are read as NTR up to 7600. Papers with higher digits, which can be either, are not counted; stderr names them. Digits that can be a year are read only after a word such as "number", and otherwise taken as a date. In the `registry` column of articles, a number that the ClinicalTrials.gov record lists as its own stands for that trial, and any other beside an NCT number is passed over; stderr names both. The records of these registries are not read: `url` has the address of the record at the registry, or at WHO's ICTRP where the registry has none that can be built from the number, and `--papers` lists the papers in PubMed that carry the number. Without the record the start of the trial is unknown, so no paper is marked `before_start`.
- **Papers of a trial (`--papers`):** `nct pmid link role registrations primary_completion` always stand first, whether `--fields` names them or not. `link` says where a tie comes from: `registry:RESULT` and `registry:BACKGROUND` (entered by the sponsor; a background reference may be another study or the trial's own report), `registry:DERIVED` (made by machine from PubMed's databank list, so together with `pubmed:databank` it is one source), `pubmed:abstract` (the number is in title or abstract), `pubmed:other` (it is elsewhere in PubMed's record, such as an author's competing interests or a second abstract). References that are only `registry:BACKGROUND` are left out and counted on stderr; `--background` lists them. A trial without a paper has `none_found`, `background_only` when only such references were left out, or `not_searched` when PubMed could not be searched. `role` is what the paper states about itself, not which trial it reports: `protocol` (also design papers), `secondary_analysis` (also of baseline data), `review`, `comment`, `notice`, or `trial_report` for a paper typed as a trial that states none of these; `?` means read from title or abstract, empty not stated. A trial whose abstract tells what was found in its participants is not called a protocol for words about its design or plans. Two roles are about the tie: `before_start` is older than the trial, so it cannot report it, and `mentioned` has no link but `pubmed:other`, so it usually reports another study. stderr names papers whose date does not show whether they are older. No paper is called the primary report: compare `registrations` (with several, a paper may only mention the trial), `year` and `primary_completion`. A paper that gives the number only in its full text is not found; Europe PMC also searches full texts: `https://www.ebi.ac.uk/europepmc/webservices/rest/search?format=json&query=NCT02637648`. A hit there may only mention the trial.
- **Posted adverse events (`--adverse`, `--event REGEX`):** for registration numbers only, and read only when asked for. `--adverse` gives one row per trial and group: `nct group group_title group_description`, then `serious_`, `other_` and `deaths_` each with `affected` and `at_risk` (participants), and `time_frame`. `--event 'renal|kidney'` gives one row per matching term and group: `nct group group_title kind organ_system term affected at_risk events notes`, where `kind` is `serious` or `other`; case never counts, and `.` gives every term. The pattern is looked for in the term only; stderr names terms where only the sponsor's `notes` have it, and `notes` can tell apart two rows with the same term. `--fields` adds `other_threshold` (other events are listed only above this percentage) and `reporting_description` (who was assessed and how), and with `--event` also `vocabulary`, `assessment`, `group_description` and `time_frame`. An empty cell is not stated in the registry, which is not 0; `at_risk` 0 means that nobody was assessed. A participant can have several terms, so terms cannot be added up. Trials without posted results, without posted adverse events or without a matching term have no row and are named on stderr; the exit code stays 0.
- **Posted results (`--outcomes`, `--outcome REGEX`):** for registration numbers only. One row per outcome, class, category and group, and one per analysis, as the sponsor posted them; nothing is computed, not even a percentage. `outcome` is the number of the outcome on the registry's page. `kind` says what a row is: `result` (`value` in one group, with `unit`, `statistic` and the `participants` analyzed), `analysis` (of the groups named, which can be one, two or more, with `value`, `p_value`, `method` and `test`, such as `NON_INFERIORITY`), `no_data` (that group has no value), `not_posted` (the sponsor has not posted this outcome) or `left_out`. `participants` is the number of the class when it has its own; `units_analyzed` is set when eyes, lesions or samples were analyzed too. For a count, `unit` says which of them it counts; for a measurement, such as a mean in mm, see the title, and `denominator_unit`, the one the registry selects. `dispersion` says what `spread`, `lower` and `upper` are; a one-sided interval has one limit; `NA` is posted for "not available", with the reason in `notes`. For an analysis, `notes` name the comparison and the non-inferiority margin, if stated. A table on the screen that would have more than 60 rows has only the primary outcomes that fit, and one row (`left_out`) for each of the others, or for all others of a trial when there are many trials; `--outcome 2,5` or `--outcome 'death|stroke'` (titles of outcomes, classes and categories) gives those in full, and `--outcome .`, `-o FILE` and `--format jsonl` have every row. Without `--outcome`, `-o` or `--fields`, the table cuts time frames and notes after 150 characters, and stderr says so; jsonl has every column, such as `description`, `population` and `ci_percent`. Trials without posted results or outcomes, or without a number asked for, are named on stderr.
- **The source of a quote (`check-quotes` without a PMID):** a line without a tab, or with nothing before it, is looked for by its words in the titles and abstracts of Europe PMC, and what is found is compared with PubMed word for word. `FOUND`: `pmid` has it verbatim. `SEVERAL`: each of these records has it. `CLOSE`: none of the records compared has it, and `pmid` is the one with the most similar text, which can be another study; `detail` shows the passage. `LEAD`: it was not found in a title or abstract; `detail` names an article whose full text has it word for word, has only something like it or only its words, or could not be read. When more records have words of the quote than were compared (25), `detail` gives both numbers. `NO_SOURCE`: nothing was found, which does not mean that the quote is invented: it may be reworded or from a text that is not open. `NOT_CHECKED`: Europe PMC failed (exit 3). `TOO_SHORT`: fewer than four plain words. A quote takes 1 to 4 seconds and all rows are printed at the end, so give a long list in parts. Only `OK` and `FOUND` give exit 0.
- **stderr:** one line with the number of records, with the query that ran when it differs from yours, and one line per problem. Lists of terms and PMIDs are complete there unless the line says where the rest is. A tag that PubMed applied only to the last words before it is named, and so is a MeSH clause it cannot read (`&` in a subheading, which has to be `and`, or two subheadings on one heading). A search without hits is taken apart: the hits of each part, and which part has no record in common with the others; of an OR, the first four alternatives; of a proximity search (`"a b"[tiab:~3]`), whether its words occur together at all. `count` prints PubMed's whole translation.
- **Options given twice:** `--type`, `--status`, `--allocation`, `--phase`, `--section`, `--skip`, `--table`, `--seeds`, `--merge`, `--included`, `--screened` and `--compare` add up, and `--grep` as described above. `--file`, `--match`, `--condition`, `--intervention`, `--term`, `--sponsor` and `--event` take one value and refuse a second. Of any other option the last one counts.
- **Exit code:** `0` complete, `1` a check found problems, `2` wrong arguments, `3` incomplete or a source failed.

```bash
pubmed-search count --file strategy.txt --seeds known.txt
pubmed-search search "$QUERY" --all --type rct -o trials.tsv
awk -F'\t' 'NR==1 || $5!="retracted"' trials.tsv | pubmed-search shared - --min 5
pubmed-search search --file topics.txt -n 5 --fields pmid,year,title
pubmed-search fetch 35353960 34981068 --format text
pubmed-search fulltext PMC9531607 --grep 'delirium.*%'
pubmed-search mesh 'Clostridioides difficile Infections'      # Clostridium Infections
pubmed-search expand --included 37490086 26981934 22475493 --min-links 2 --no-similar   # linked to two or more, either way
pubmed-search trials --condition depression --intervention psilocybin --allocation randomized --all --papers -o papers.tsv
pubmed-search trials NCT03036124 NCT01035255 --event 'hypotension|renal' -o events.tsv   # posted adverse events by arm
pubmed-search trials NCT03036124 --outcomes   # posted results by arm, with denominators and analyses
```

`integrity` is what PubMed records; `none_found` is not a validity judgement. Design: [shell command](../design/SHELL_COMMAND.md).

## Capability Workflow Diagrams

Each feature family has a workflow diagram so users and developers can see where a tool sits in the larger research path.

### Search Entry And Query Intelligence

![PubMed cochlear implant example showing the additional records found by relaxing each MeSH condition](../images/search-query-workflow.svg)

Use this path for `unified_search`, `validate_pico_plan`, `generate_search_queries`, `analyze_search_query`, and ICD-aware search preparation. The important boundary is that the agent performs semantic PICO extraction, while `validate_pico_plan` validates the structured handoff and returns a backend `template: pico` pipeline.

#### Where MeSH answers come from

MeSH mapping accepts a phrase only when it equals a record's preferred or entry term. Since v0.13.0
the server answers these lookups from a local copy of NLM's MeSH by default (`PUBMED_MESH_RESOLVER=hybrid`),
in about 1 ms and without sending the topic anywhere; it uses NCBI E-utilities while the local copy is
missing or stale. `generate_search_queries` reports which one answered in `coverage.mesh_vocabulary`
(`mode`, `source`, `production_year`) and adds each term's MeSH Unique ID as `mesh_ui` (for example
`D003693`; `mesh_id` keeps the identifier of the answering source). `unified_search` JSON adds
`source_metadata.pubmed.mesh_concept_agreement`: the concepts semantic enhancement mapped, how many
PubMed's own automatic term mapping (ATM) mapped to the same heading, and the ones it mapped
differently or not at all. ATM is broader than exact matching, so a difference is a prompt to look,
not an error. [Modes and updates](INTEGRATIONS.md#local-mesh-vocabulary)

#### MeSH headings PubMed cannot resolve

PubMed reports clauses it could not resolve in ESearch's WarningList and ErrorList, for example
`"Post-Anesthesia Care Units"[Mesh]` as `QuotedPhraseNotFound`. Such a clause matches nothing,
so `"Post-Anesthesia Care Units"[Mesh] AND delirium[tiab]` returns 0. PubMed search pages keep
PubMed's translation and both lists in `query_diagnostics`, and `unified_search` lists each issue in
`source_metadata.pubmed.warnings`.

When no MeSH record has a topic phrase as a preferred or entry term, `generate_search_queries` adds
`mesh_candidates` with `reason: "co_occurrence"` for up to two `unmapped_phrases` (multi-word first).
It searches the phrase as `[tiab]` in MEDLINE-indexed records and counts the MeSH headings of a
150-record sample, dropping check tags (Humans, Male, Adult...) and study-design headings. The sample
only nominates the six most frequent headings; each is then scored exactly from two PubMed counts:
`recall = joint_count / evidence_total` and `precision = joint_count / background_count`, where
`joint_count` is the evidence records indexed with the heading. Candidates rank by their F1 (`score`).
Each phrase costs one search, one MEDLINE fetch and up to twelve counts, at most 20 requests per call;
`coverage.mesh_cooccurrence` lists what ran.

On 2026-11-25 the variants of "Post-Anesthesia Care Units" matched 3,717 MEDLINE records. Anesthesia
Recovery Period scored 0.137 (673 of its 6,140 records use the phrase: recall 0.181, precision 0.110)
and Recovery Room 0.110 (282 of 1,394: recall 0.076, precision 0.202). Postoperative Pain co-occurs
about as often, but 57,605 records carry it, so its precision cannot exceed 3,717 / 57,605 = 0.065.
Exact counts matter: a sample-based precision estimate let a recently introduced heading with 531
records rank first.
Candidates are related concepts, not synonyms; they never enter `mesh_terms` or
`suggested_queries`. Keep the words when using one:
`("post-anesthesia care unit"[tiab] OR "Anesthesia Recovery Period"[MeSH Terms])`.
With the phrase's spelling variants as `[tiab]` words OR that heading, `AND delirium[tiab]` returned
518 records where the original query returned 0.

`unified_search` applies this automatically. When the PubMed exact-tier search reports a MeSH clause as
not found, the exact tier is re-run with a corrected query, and deepening, broadening and relaxation
decide on the corrected results. Three tiers are tried: `exact` (a preferred or entry term after
folding case, hyphen spacing and plurals; `"Emergence Deliriums"[Mesh]` → `"Emergence Delirium"[Mesh]`),
`co_occurrence` (the words as `[tiab]` text words OR the best related heading, never the heading alone)
and `text_words`. The response carries `mesh_correction` (Markdown **MeSH correction** line) with
NCBI's reason, the replacement, tier, evidence, confidence and the before/after PubMed totals, and
`broadening.mechanisms` starts with `mesh_correction`. The superseded original attempt stays in
`broadening.attempts`; corrected records carry retrieval strategy `original:mesh_corrected`. Opt out
with `options="no_mesh_correction"`; `no_relax` disables broadening only. Queries whose MeSH clauses
PubMed resolves cost no extra request. Inside a NOT operand only an exact correction that keeps every
restriction (qualifier, `[Majr]`, `:noexp`) is applied, in every tier; anything else is listed in
`mesh_correction.suggestions` and the clause is left as written. A `/qualifier` is recognized only for real
MeSH subheadings and is checked against the heading's allowable qualifiers. Operators follow PubMed: `or`
and `not` work in lowercase, but a lowercase `and` is a stopword (before a tagged phrase it becomes part of
the phrase), so write `AND`.

Saved pipelines are never rewritten. A pipeline PubMed step (bounded, exhaustive or `block_analysis`)
records a `mesh_correction` suggestion with `applied: false`, shown in the run's `warnings`, the Markdown
report and `get_pipeline_history(view="prisma_s")`. Adopt it by saving a new pipeline version.
`block_analysis` marks terms PubMed did not find (`pubmed_not_found`, `contribution_meaningful: false`)
instead of reporting them as zero-contribution terms.

#### Compare PubMed concept blocks

Name two to five PubMed clauses in `comparison.blocks` (up to 4,000 characters each); all are ANDed, in the order given. `query` is optional here: a fixed scope added to every count. Keep the synonyms of one concept in one OR clause. A scope or block may start with NOT; a comparison in which PubMed ignored an operator is refused, not counted.

```python
analyze_search_query(comparison={
    "blocks": {"drug": 'esketamine[tiab] OR ketamine[tiab]',
               "population": 'treatment-resistant[tiab] AND depress*[tiab]',
               "trial": 'randomized controlled trial[pt]'},
    "seed_pmids": ["31109201", "10686270"]})
```

```json
{"status": "ok", "total": 220,
 "seeds": {"found": 1, "of": 2, "missed": [{"pmid": "10686270", "lost_by": ["population"],
   "title": "Antidepressant effects of ketamine in depressed patients."}]},
 "blocks": [
  {"block": "drug", "count": 28645, "cumulative": 28645, "added_if_dropped": 543, "sample_added": ["43160566", "43106725", "42962721"]},
  {"block": "population", "count": 7975, "cumulative": 2026, "added_if_dropped": 2353, "sample_added": ["43226617", "43188031", "43169498"]},
  {"block": "trial", "count": 678075, "cumulative": 220, "added_if_dropped": 1806, "sample_added": ["43201318", "43199192", "43197092"]}]}
```

(2026-12-24; counts follow PubMed's index.) `count` is the block alone (within the scope), `cumulative` the blocks so far, `added_if_dropped` the records gained by removing the block. `seed_pmids` (up to 100 papers the strategy must find) reports which are missed and every block that does not match them. `warnings` names the terms PubMed did not find, by block. A count or a sample PMID alone cannot establish eligibility.

Each count is retried inside the call. If one still fails, `status` is `partial`, `not_counted` and `reason` say what and why, unknown values are `null` (never zero), and repeating the call is the remedy.

In the full tool profile the evidence is also stored: `read_with` gives the `read_session` call for `plan.json`, and `drop-<block>.json` holds each relaxed query, difference query, observation time and PubMed translation. Link the artifact URI from a `research_workspace` record to preserve the rationale, or render it offline with the systematic-search skill ([four-review evaluation and usage](../reports/mesh-preflight-2017/README.md)). In the core profile, or without durable storage, nothing is stored and no artifact is named.

Plain `analyze_search_query(query=...)` continues to run locally: it shows the sources, ranking and plan decisions (with the argument that changes each) that a default `unified_search(query=...)` would run, without searching. The `analysis` block of `unified_search` JSON no longer carries the analyzer's own `recommended_sources`/`recommended_strategies`; `source_counts` and the plan decisions report what ran.

There is exactly one generic literature-search tool. Choose its retrieval
policy with `options` instead of looking for provider-specific search tools:

| Policy | Example | Contract |
| --- | --- | --- |
| Default | `unified_search(query="sepsis biomarkers")` | Relevance/keyword routing across the normal capable source plan. |
| Native semantic | `unified_search(query="mechanisms of resistance", sources="openalex", options="native_semantic")` | OpenAlex title/abstract semantic retrieval; provider maximum 50. |
| Systematic | `unified_search(query="melanoma AND immunotherapy", sources="openalex,semantic_scholar", options="systematic")` | Deterministic, bounded provider execution: OpenAlex cursor and Semantic Scholar bulk. PubMed is keyword-only and is rejected in this mode; the refusal names `options="all"` for the same query. |
| Hybrid (experimental) | `unified_search(query='"Delirium"[Mesh] AND dexmedetomidine', options="hybrid")` | Your query runs on PubMed as written (default precision-first tiers); a tag-free translation runs on Europe PMC full text and OpenAlex (semantic, keyword fallback). Records are ordered by reciprocal-rank fusion (by citations with `ranking="impact"`) and list `found_by`; the `hybrid` block shows each channel's query and failures. Each channel is read deeper than `limit`; `broadening.channel_limit` names that depth, while `broadening.filled` is still judged against `limit`. `breadth_quota` reserves slots for records PubMed did not return. In a six-topic live pilot it did not improve recall over the default and the quota lowered it ([pilot](../reports/hybrid_search_pilot_2026-11-26.md)); use it to explore, not as the default. |

**Review the plan before searching.** `unified_search(query=..., dry_run=true)`
returns the plan without searching any source: the sources, the strategies and
a `decisions` table. Each row names a choice (`sources`, `year_range`,
`semantic_enhancement`, `deep_search`, `broadening`, `mesh_correction`,
`ranking`, `channel_weights`), its value, who made it (`default` or `agent`),
why, and the argument that changes it, for example `options="no_relax"` or
`sources="auto,-semantic_scholar"`. Call again with that argument and without
`dry_run` to run the amended plan. A normal search keeps the same table in its
search-run journal and research artifact, so a reader can see which choices the
server made. Validation, quotas, licensing and identifier merge rules are not
decisions and cannot be changed this way.

**Search your registered full text.** `sources="pubmed,library"` (or
`"auto,library"`) also searches text registered with `register_fulltext` in
this tenant. It is local and keyword-only: every query term must appear in the
title, abstract or body; Boolean operators and field tags are ignored, and year
filters cannot apply (records carry no publication year; the response says so).
A registered paper PubMed also returned is merged by PMID/DOI and lists
`library` among its sources: you already hold its full text. Every such result
carries `registered_fulltext` (`record_id`, `origin`, `has_body`); the
`record_id` is the only handle for a registered text without a PMID or DOI, and
`origin` says the text was supplied by the user or an agent, not verified by a
provider. `library` is never searched unless named, and saved pipelines do not
accept it.

For iterative searching, `unified_search(query="sepsis biomarkers", options="exclude_seen")`
filters PMID or normalized DOI identities returned by earlier completed/partial
searches in this session, before `limit` truncation. It reports the excluded
count, no-history, or history-unavailable status; unavailable history excludes
nothing. This option is rejected with `pipeline=`.

`native_semantic` and `systematic` are mutually exclusive. Both disable the
multi-strategy deep-search expansion so the selected provider-native plan stays
auditable. An explicit unsupported source/mode combination fails before the
network call; automatic routing retains capable sources only. The public
`limit` remains at most 100 per source, so `systematic` is a reproducible
retrieval primitive, not proof of exhaustive systematic-review coverage.

Input validation is strict and occurs before provider I/O. `limit` must be an
integer in `1..100`; filter tokens must use supported `key:value` forms; year
bounds must be within 1000–2100 and ordered; and unknown option flags, ranking
modes, or output formats are rejected instead of silently ignored.
Source identifiers must be exact canonical keys such as `semantic_scholar`,
`europe_pmc`, and `web_of_science`; aliases, case variants, surrounding token
whitespace, empty tokens, and duplicates are rejected. Canonical filter keys
are `year`, `age_group`, `sex`, `species`, `language`, and `clinical_query`.
Normal deep mode is **precision-first**. Your query (the `exact` tier) runs on
every planned source with that source's full `limit`. A query with PubMed field
tags or AND/OR/NOT runs as written and is broadened only with `options="relax"`,
so a few real matches stay a few. For any other query, only when the
exact tier returns fewer eligible unique records than `limit` (after
deduplication and the `exclude_seen` / detected-preprint filters) does the
broker fetch deeper into the same exact query and then run lower-precision
strategies (`wording`, then `semantic`) one at a time, each filling only
the remaining slots. For a plain-language question, `wording` drops its phrasing
(versus, adults, effect of) and keeps every topic word, trying randomized trials
first; "postoperative" goes only while "surgery" remains. A question that itself
names trials (placebo, sham, randomized) also runs among PubMed's randomized
trials beside the original, except with `no_relax` or `ranking="impact"`. No step reduces a query to one of its
concepts or joins them with OR. When a question matches fewer than 100 records, the
**Few matches** line (`narrow_query` in JSON/TOON) names the shorter topic query and its
PubMed count. Study protocols rank below completed studies unless the query asks for
protocols. A source whose exact query failed is never broadened, and
`options="no_relax"` disables both this fill and zero-result auto-relaxation.
Bounded global and per-source concurrency, adapter clipping, and strategy
deadlines still apply.

Read the `broadening` object (JSON/TOON, artifact `query_strategy.json`, and the
Markdown **Broadening** line) before interpreting a deep or relaxed result:

| Field | Meaning |
| --- | --- |
| `needed` / `applied` | Whether the exact tier under-filled `limit`, and whether an automatic query change (MeSH correction, deepening, broadening or relaxation) ran and was answered by the provider |
| `failed_attempts` | Broadening or relaxation requests that failed or timed out; they are reported as failures, never as empty results |
| `summary` | One-line reason, e.g. `original returned 6 of requested 15 (PubMed total 6) → broadened with question_topic, adding 9 lower-precision record(s)` or `no broadening needed (original total 45 ≥ limit 15)` |
| `attempts[]` | Per strategy: `tier`, `phase`, executed query, `total_available`, `returned`, `contributed` after deduplication, and `skip_reason` |
| `articles[].retrieval` | Record provenance; `broadened=true` (Markdown 🔻) means only a lower-precision query found the record |

Broadened records are always ranked after records that match the original query.
Zero-result auto-relaxation reports through the same object with
`mechanisms=["auto_relax"]` and `tier="relaxed"`.

The **PubMed query** line (`pubmed_query` in JSON/TOON) shows what PubMed ran when
that differs from your input. The **PubMed note** line (`pubmed_reading`) names field
tags PubMed ignored or gave to fewer words than it looks like, and a distance or a
wildcard it did not search with (`fat*`: it needs 4 characters before the `*`); when nothing matched
it adds PubMed's translation, and **Why nothing matched** (`no_hits`) gives the hits
of each part and names the one that empties the search. A malformed query is refused
with its reason.

`ranking="impact"` orders by citation count. For PubMed it compares the iCite
counts of the 5,000 most relevant matches (all of them when there are fewer) and
the **Ranking** line (`ranking`) states the pool, for example `among 291 of 291
PubMed matches`. Other sources rank only their returned page by their own count,
named beside it. Every ranking shows the count when one is known; an unknown count
is listed as unknown and ranked last, never as zero.

JSON/TOON output and persistent artifacts preserve `retrieval_mode` and
per-source `source_metadata`, including requested/provider mode, canonical or
compiled query, opaque continuation token/cursor when returned, cost/rate
metadata, and warnings. Continuation data is currently provenance only: the
public facade has no cursor-resume argument. Consult
[Source Contracts](../architecture/SOURCE_CONTRACTS.md),
[Semantic Scholar](../providers/SEMANTIC_SCHOLAR_API.md), and [OpenAlex](../providers/OPENALEX_API.md)
before interpreting provider totals or continuing a search.

Responses stay within a size hosts show inline (`PUBMED_RESPONSE_BUDGET_CHARS`,
45,000 characters by default; Claude Code saved larger results to files that
agents then grepped). Above it `unified_search` drops JSON indentation, trims
sections the search artifact keeps (artifact summary, section provenance, full
source metadata), steps record detail down (summary → compact → a one-line
`list`: rank, PMID, year, title, first author, journal) and only then omits the
lowest-ranked records. JSON reports every step in `response_budget`
(`detail`, `shown`, `omitted`, `trimmed`); Markdown lists the records one per
line under a **Response budget** note. An explicit `options="full_records"`
keeps full records and omits the tail instead. `fetch_article_details` keeps
records and abstracts whole; when some do not fit, its first line says how many
are shown and gives the call that returns the rest, and the next names shorter
`fields`. `fields` also takes `crdt` (the day the record entered PubMed; of a book or
chapter the day it was last revised or published), `edat`, `notice_dates`, `epub_date`,
`issue_date`, `received`, `accepted`, `author_details`, `orcids`, `refers_to`,
`grants`, `notice_titles`, `mesh_full` and `substances`, as in the [shell command](#the-pubmed-search-shell-command).

Asking for more than 20 records is treated as a scan: each record is one line
(PMID, year, title, journal, type, integrity) and the structured response
drops sections the search artifact keeps (provider metadata, provenance,
tool descriptions, broadening detail) and JSON indentation. Pass
`options="summary"` for abstract snippets at any size, or `options="list"` for
one-line records below 20. To read what you chose, ask
`fetch_article_details` only for the fields you need:
`fetch_article_details(pmids="...", fields="abstract")` or, to classify
hundreds of records, `fields="publication_types,integrity"` (one small row per
record, `missing_pmids` for records PubMed did not return).

`unified_search(query=..., sources="pubmed", options="all")` returns every
PubMed record of the query instead of a ranked sample: it retrieves the
complete PMID set through the E-utilities History Server (up to 10,000; larger
sets are refused, not truncated), saves it as an exhaustive pipeline named from
the query and year range (with its PRISMA-S run record), and returns a `summary`
of the whole set (counts by publication type as PubMed `[pt]` counts them, retracted PMIDs, most cited), the
first 100 one-line records (up to 150 when that completes the set) with
publication types, integrity status and iCite citation count, `next_page` (the
`get_pipeline_history(view="records")` call that continues) and `screen` (the
`pipeline_screening` queue with abstracts). A field nobody reported is absent.
`options="pmids"` returns the same summary with every PMID instead of records, and
`get_pipeline_history(view="pmids")` does so for a saved run. `pmids="last"` then
means the whole set; above 1,000 PMIDs the tools say so instead of taking a part.
If retrieval fails, the error names the step and lists the PMIDs obtained. For
abstracts and all fields, pass PMIDs to `fetch_article_details` or export the run
with `prepare_export(pipeline_run="<name>@<run_id>")`. When a ranked search has `limit` of
at least 20 and PubMed matched more records than were returned, the response
leads with this call: `completeness.full_set.calls` right after `tool` in
JSON/TOON, and a **Not the complete set** line first in Markdown. The ranked
sample is not the set: an agent asked for every eligible study should screen
the pages, not the sample.

For agent decisions on a normal result envelope, prefer the structured
`search_status` object over rendered text length. It labels the retrieval as
bounded and non-exhaustive and
separates `completed`, valid `empty`, `partial`, and all-source `failed`
outcomes. It also reports returned count, attempted/successful/failed/retryable
sources, continuation sources, and sources whose completeness is unknown.

A source listed in `retryable_sources` failed transiently: its
`source_errors[]` entry has `retryable: true`, a `kind` of `timeout`,
`transport` (connection reset/refused, DNS, NCBI `URLError`), `http` or
`retryable` (HTTP 408/425/429/5xx, NCBI "temporarily unavailable"), a message
such as `Upstream transport failed (URLError)` and a `suggestion` to repeat
the call. That is not evidence that the query is too narrow. When the result is
under-filled, `next_tools[0]` is the same `unified_search` call with the same
arguments; run it unchanged before rewriting the query. `kind: "unexpected"`
with `retryable: false` is a non-transient failure and keeps the usual
suggestions.

When several sources return the same paper, the merged record takes its type,
title, abstract, date, journal, volume, issue, pages and authors from the PubMed
copy if there is one. `primary_source` and open-access data can still come from
another source. An `action_required` with code `configuration_required` means a
source was not checked because the server lacks a setting, not that it found
nothing.

JSON and TOON `articles` are **summary records** by default, sized for an agent
context (about 1-1.5 KB per PubMed record):

| Field | Content |
| --- | --- |
| `rank`, `pmid`, `doi`, `pmc` | Result position and identifiers (`openalex_id`, `s2_id`, `core_id`, `arxiv_id` when present) |
| `title`, `year`, `journal` | Bibliographic anchors |
| `first_author`, `author_count` | First author in citation form (`Takaki R`; OpenAlex and Semantic Scholar names stay as sent) and total number of authors |
| `publication_types`, `article_type` | Provider-indexed types (PubMed `PublicationType`) and the normalized type derived from them (a notice is `other`, a protocol is not typed as its trial); not a quality grade |
| `abstract_snippet`, `abstract_truncated` | First 400 characters of the abstract (word boundary, `…` when cut) |
| `source`, `sources` | Primary and contributing providers |
| `open_access`, `oa_status`, `pdf_available` | Open-access flags; a PubMed record with a PMCID is `green` (free to read in PMC) |
| `ranking_score`, `rank_percentile`, `retrieval` | Rank signals (hidden by `no_scores`) and exact/broadened provenance |

The top-level `record_detail` block names the level. For complete records (all
authors, full abstract, MeSH terms, keywords, link lists, rank details) repeat
the call with `options="full_records"`, read the artifact `results.json`, or
use `fetch_article_details` / `read_session` for selected PMIDs. Pass
`full_records` when a downstream tool imports the `articles` list as-is (for
example Zotero Keeper `import_articles`). `options="compact"` remains the
smallest preview and cannot be combined with `full_records`.

ClinicalTrials.gov is an explicit adjunct, not another literature-search leg.
Use `options="clinical_trials"` only when related registry records are useful.
The request is never made by default and does not affect article ranking or
literature-source counts. Three trials are listed, or up to `limit` (at most 50)
when `limit` is above 10, in the registry's own relevance order. The line above them gives the
registry total ("3 of 205 matches shown") and the registry query that was sent: a plain question
is cut to its first five topic words, because the registry requires every word.
A row shows allocation, whether results are posted and the PMIDs of the trial's own
publications, when the registry states them. Response and artifact both carry the same versioned
`clinical-trials-adjunct/v1` retrieval/format coverage and sanitized failures.

#### Retractions, expressions of concern and errata

Every article carries an `integrity` block built without extra requests from
PubMed `CommentsCorrections` links and publication types, OpenAlex `is_retracted`
and Crossref `updated-by` notices: `status` is `retracted`,
`partially_retracted`, `expression_of_concern`, `corrected`, `updated` or
`none_found`, with a `caution` sentence, the notice PMID or DOI and the sources
checked. Markdown shows an **Integrity** line only for flagged records; summary
and compact JSON rows include `integrity` only when a notice exists, and a
published notice itself (an erratum, a retraction, a concern) reads
`notice_record`; it is not called retracted because it announces a retraction.
An article that supersedes its preprint is an ordinary record. `status` is the
most serious mark. `marks` and the **Integrity** line name all of them, and
name a replacement or another version as such, not as a notice; the words are
explained under [shell command](#the-pubmed-search-shell-command).
`none_found` means no provider recorded a notice, not that the work is valid. An erratum that names
its article by citation only is not linked in PubMed; `verify_reference_list` looks for those, `evidence_check` does not.

### Article Discovery And Citation Mapping

![Article discovery and citation workflow](../images/discovery-citation-workflow.svg)

Use this path once you have one or more seed PMIDs. It covers `fetch_article_details`, `find_related_articles`, `find_citing_articles`, `get_article_references`, `build_citation_tree`, and `get_citation_metrics`.

`fetch_article_details` supports Markdown, JSON, and TOON. Abstracts are plain
text with their section labels (`RESULTS: ...`) and formulas on one line (`1/2`,
`x^2`). Titles and abstracts print super- and subscripts as PubMed's page does
(`CD8+`, `A2-2`, `kg-1`), except where two numbers would run together: `10^6`,
`10^-3`, `IL-12_70`, `log10 2.5`. The journal of a book chapter reads
`book: TITLE`. A record without an abstract says "no abstract in PubMed" in Markdown
and has an empty `abstract` in JSON and TOON; where PubMed has only an
`OtherAbstract` (such as one by PIP or in another language), both name its type
and language, JSON and TOON in `other_abstracts`, and not its text. The `design` field is the
study-design family: PubMed indexing, unless the title or abstract states that
the paper randomized its own participants (only the title, when PubMed indexes a
case report or a retrospective, case-control or cross-sectional study). Citation metrics describe
impact; publication types and journal citation means do not establish evidence
quality. Unknown metrics do not pass an explicitly requested zero threshold.

`find_citing_articles`, `get_article_references` and `find_related_articles`
print one line per record (PMID, year, journal, type, citations, integrity flag,
title). The first line states the total behind the page, and the last line the
call for the next page when records are left out, also when
`PUBMED_RESPONSE_BUDGET_CHARS` cut the page. `output_format` can be `abstracts`,
`pmids` (identifiers only) or `json`.

Citing and referenced articles are the union of what PubMed, which has only the
reference lists that publishers deposit, and NIH iCite list; the reply counts
each source and says when iCite could not be read. `find_citing_articles`
filters by `min_year`, `max_year` and `publication_type` (`rct`, `meta`, any
PubMed publication type, or several as `rct,meta`) over all citing articles, and sorts by `newest`
(highest PMID first) or `most_cited`. Years follow PubMed's print or electronic
date, so a listed year can differ by one. PubMed tags only indexed records, so articles whose title or
abstract states the design without the tag are listed separately, not mixed in.

With several PMIDs, `pmids="last"` or a PubMed `query`, `get_article_references`
answers what a set of papers builds on: the references most cited within the set
as `n/N`, their total citations, and which of the first 25 cite each other.
Versions of one paper published in several journals (same normalized title and
year, different journals, a shared leading author) count as one, shown by the version most of the papers cite
(the lowest PMID among equals); the others are named, and JSON says which papers cite which version and lists
references with nearly the same title that were not merged, with the reason;
reviews by other authors, letters and replies stay separate. `"last"` covers the
PMIDs the search returned, and the reply states how many it matched. Reference
lists are the union of NIH iCite and the reference list in the PubMed record, which alone has most books and
chapters; papers without a list in either source are counted in the reply. In sets over 500 papers the
records are read only for papers iCite has no list for, and the reply says so. A reference with
a DOI but no PMID counts when its text also names the first author or the title of the paper with that DOI;
asked for one paper, the reply names the records left out for this. References that only
NCBI's ELink lists are named when they are on the page: they count, but are often wrong matches. So are citations of a paper over a
year newer than the citing one, which had an earlier version of it or is linked wrongly (JSON: `cited_is_newer`).

`get_citation_metrics` ranks by one iCite metric; `top=10` returns the head of
the ranking, and PMIDs without iCite data are listed.

### Reference Verification

![Reference verification workflow](../images/reference-verification-workflow.svg)

Use `verify_reference_list` when a manuscript, bibliography, or generated answer needs PubMed-backed citation checking. Treat matches and mismatches as an audit trail, not as prose-only summary.

The default reply is one line per reference: status, PMID, each wrong field as
cited -> PubMed, and the title and year of every integrity notice and the day it
entered PubMed, so a partial retraction reads differently from a full one. `output_format="json"` returns the
full report with parsed fields, matched records and per-field evidence.

```text
4. partial_match PMID 11794169 (Rivers 2003) | year 2003 -> 2001
6. unresolved (Smithson 2023) | not found in PubMed | Anesthesiology 138 p 401 is inside 388-402 (issue 4, PMID 36637480); the next article is 403-419 (issue 4, PMID 36716430) | no matching work in Crossref | searched by place, title words, author, all words, main title words
```

`verified` means every field the reference gives matches the PubMed record,
issue and last page included (`1368-77` and `1368-1377` are equal). A field
PubMed has no value for, or that was not found in the cited text, is listed as
not checked; the former rules out `verified`, except for a DOI when title,
journal, year and first page agree.

The authors after the first are compared too. A cited name that is not among the
authors of the record is an error in the field `authors`; so an invented
co-author is found also before "et al.". Other spellings, one part of a double
surname and study groups are accepted. An author the reference leaves out is no
error, and real authors in another order are only mentioned
(`author_order_differs`). When PubMed's own list is shortened, names only a
group, or a name cannot be told from a group, the row lists "other authors" as
not checked.

Only surnames decide this. When the initials of a co-author fit nobody with that
surname, the row says so (`initials differ: Chen QK (PubMed Chen L)`, in JSON
`author_initials_differ`) but can still be `verified`. Read this remark: in a
list of common surnames it can be the only sign of an invented co-author.

A numbered list may hold references without a number: each still gets its own
row, also a report, a web page or a paper without volume and pages. An entry that
seems to hold two references is never `verified`; the row says so and carries
`holds_several_references`. The same can happen to a single reference whose title
cites another paper with journal, year and page, such as a corrigendum.

When several entries match the same record, the report names them by position.
In a list with gaps each row shows the number the list gives, then the position
(`38 (entry 35).`; in JSON `number` and `index`).

Text behind the pages, such as "Accessed March 3, 2023", "[Google Scholar]",
"Epub ...", "Review." or "Erratum in: ...", is left out of the comparison. Other
words there are quoted as not read (`text_not_read` in JSON). Five or more of
them could be the title of another paper, so the entry counts as one that seems
to hold two references.

A paper in another language may be cited by its English title, by its original
title, or by both (`Apport de ... [Value of ...]`). PubMed has the original title
of many such papers, and then either one matches. Where it has only the English
title, in brackets, an original title behind or in front of it is listed as not
checked.

A title cited without its subtitle is right: the row quotes the words left out
(`subtitle_not_cited`). A title that is cut in the middle of a part is an error.
So few words as `Acute pancreatitis` open many titles: they count as a title without
its subtitle only when the authors, the volume with the page, or an identifier agree.

The parts of a series share the main title, and a paper of every year has the same
title in each issue; a guideline may stand in several journals. A DOI, a PMID or the volume with
the first page says which record is cited, so a wrong year of a yearly paper is corrected even when
another issue has that year. It decides nothing when another field differs too, or while PubMed has no volume for
a version that agrees as well: all versions of a Cochrane review have one page. Otherwise, when only such a title or
the online year speaks for a record, or its author, journal, year or volume is not the cited one, the
cited journal and that of the record are searched for the others. The one that agrees best
is reported, and a paper of another year with exactly the cited title is only named; when several agree
equally well, or the search failed, the row is `partial_match` and
`same_title_records` names all of them with what sets their titles apart. An erratum with the title
of its paper does not count as another one. Unless the first
page or an identifier agrees, no correction is proposed to a record in another journal whose
title only begins with a cited one of up to four words, or to one that differs in title, year and volume,
such as the paper of another year when PubMed does not have the cited one.

When the cited volume and first page are those of an erratum or another notice that the record links, the row says so:
`first page 1266 -> 1079 (the cited place is that of its correction, PMID 37061268)`, in JSON `place_of_notice`;
without the PMID when PubMed lists the notice by its citation alone. A study group cited as the first author may be
cited by its acronym, `ACCORD Study Group` for `Action to Control Cardiovascular Risk in Diabetes Study Group`. Its
number must be there too: `CAST` is not the `Cardiac Arrhythmia Suppression Trial II`.

The name of a study group that ends a title on one side only is no difference; the
row mentions it (`title_group`). Two different groups are a wrong title.

A matching DOI or PMID does not override conflicting or unconfirmed supplied
fields. When a cited PMID/DOI disagrees with the other cited fields, or points to
a paper with another title, first author and first page, resolution
continues with ECitMatch and the year-tolerant searches; `identifier_assessment`
reports it as `probably_wrong` (row `unresolved` unless the cited paper is found)
or `weakly_corroborated` (`partial_match` without corrections). DOI
resolution requires an exact normalized DOI, and PMID lookup checks the returned
record's identity. Individual lookup failures retain successful rows and report
`source_unavailable`; they are not missing references. This check does not
determine whether the cited paper supports a claim; read the relevant passage.

The publication year is read from the citation locator (`Journal. 2019;321(5):473`),
so a year inside a title such as `...surgery-2018.` does not break parsing. When
ECitMatch finds nothing, a title-word search and a first-author + journal +
volume/first-page search run **without the cited year**, because a wrong year is
the most common citation error, and the title words are searched for in the cited journal
and year. No punctuation says for certain where a title
ends, so five more searches follow that do not depend on it: the longest
clauses of the entry as title words, then the first author, each with any two of
year, volume and first page; year, volume and first page alone, for a wrong
journal; the clauses with the first author; and the words of the entry without field tags. When the record at the
cited place or identifier has another title, the cited title is searched for: papers
of one study often stand side by side, and a record with exactly that title, whose
authors, journal and year do not disagree, is the cited one. The row then corrects
the page and names the paper at the cited place (`at_cited_place`). When the record with
exactly that title has other authors, another journal or year, neither is clearly the cited
work: the row is not corrected and names both. A record is compared with the
cited text by its own title, authors, journal and numbers, so the style and the
marks between the parts do not matter. Each name and number counts once, and
volume, issue and pages must keep their order. A part that stands in the place of
a field and differs from it is an error; text that fits no field is quoted as not
read, and unless it is behind the pages the row is not `verified`. Words between
the title and the journal belong to the title, except a note on the language,
`[Internet]`, `[cited 2020 Jan 1]`, the `[J]` of GB/T 7714 or a sentence "Review.", and the "(Review)" that the
cover page of a Cochrane review prints behind its title; a number behind the volume is the page,
unless it is marked as the issue. In brackets it is the issue, but the first page of the record and an article number,
`2015;350(g7594)`, are the page there too. The journal
matches under its abbreviation, its full title, that title without its subtitle,
society, country or place, a parallel title, its initials, or another abbreviation
of the same words in order. When only the openings of its words agree, PubMed is asked, in one search for the whole
list, whether the cited name is that of another journal: `Pharm Res` for a paper in `Pharmacol Res` is a correction
with `cited_is`, while a short form that PubMed does not know, such as `Hum Genom`, stays right. A record found this way is accepted only when its
title agrees and it does not conflict on both first author and journal (without a
cited title, author, journal, volume and first page must all agree); the closest
year, author order and locator agreement rank versions of the same work. Its row is
`partial_match` with `corrections` such as
`{"field": "year", "cited": "2018", "pubmed": "2019"}`. Corrections are offered only
when at least two independent cited fields agree with the record besides the title,
locator or identifier that found it; otherwise the candidate is returned for review
with `corrections_withheld_reason`. They are also withheld when the cited title
conflicts with the record or several versions match equally.
Confirm `matched_article` before applying them.

A cited year is right when it is that of the issue or, for an article of an online
journal that joined a yearly collection, that of its publication: PubMed's own
citations use the latter. The year of the online publication, a year before the issue, is right
too, as Crossref and reference managers often give it; the row names the year of the issue
(`cites_online_year`), in case a journal wants that one. PubMed has no online date for some articles. When the year
is the only wrong field of one, Crossref is asked by the DOI of the record, and a year taken from there is named as such
(`2009 is the year of the online publication (Crossref), the issue is of 2010`). If Crossref does not answer, the year
stays a wrong field and the row says that the online year was not checked. For a paper cited ahead of print, the row
gives the volume and pages that PubMed has now. For a chapter of a book that is revised, PubMed has only the year of
the last revision, so an earlier cited year is listed as not checked.

An entry that names a preprint server, or has a DOI that Crossref lists as a preprint's, is a citation of the preprint,
also when PubMed has only the journal article. It is compared with what Crossref has of the preprint (title, authors,
server, year), so nothing of the journal article counts as wrong. `matched_article` is the article, and `preprint` has
the DOI, server and year: `cites the preprint, bioRxiv 2018 (Crossref), published as PMID 30395178, Bioinformatics
2019`. When Crossref does not link the two, the row says whether the article has the cited title or only a similar one.
`integrity` has the notices about both: a preprint that Crossref marks as retracted is `RETRACTED`, whatever its article
is. A notice about the article names it (`its journal article PMID 32461654 is corrected: ...`). When Crossref names
another publication of the preprint than the article that PubMed has, a notice about that article is only a remark
(in JSON `preprint.article_integrity`) and does not decide the verdict. A linked DOI that names a version of the article,
as eLife has them (`10.7554/elife.92136.4`), is the article. When its record has no DOI, or the DOIs differ only in the
last number, that is not certain: `match_is_its_article` is left out, and the notice decides. Crossref dates a preprint
by its first version, so a later cited year is listed as not checked, and so is a server that it does not name. Without a cited DOI, Crossref is asked only for the preprints that it lists for the article. When
it lists none, does not have the cited DOI or did not answer, the row is `UNSURE` and says which.

Some journals count their issues by the year, and PubMed has the year as the volume: `2013;2013(3)`. The issue cited
as the volume, `2013;3`, is then no wrong field; the row says how PubMed has it (`volume 3 is the issue: PubMed has
2013;2013(3):CD004807`, in JSON `volume_cited_as`). For the Cochrane Database PubMed often has the issue as the
volume, `2017;6(6)` or `2015;8`, so there the year, `2017;2017`, is accepted too. Any other number stays a wrong
volume. When PubMed has no volume, the one number behind the year is read as the issue, `2010;4.` for
`2010;(4):MR000013`, and the year or another number cited as the volume, `vol. 2007, no. 2`, is listed as not checked.
Versions of a review from one year share their title and page, and only the issue tells them apart. When there are
several and the year is cited as the volume without an issue, or none of them has the cited issue, the row names them
and decides nothing.

For most chapters PubMed names the series, such as `Adv Exp Med Biol`, and not the
book. The book is then checked in Crossref by the DOI of the record. A wrong one is
a correction with the Crossref title (`{"field": "book", "cited": ..., "crossref": ...}`),
and an article of a journal cited as a chapter has a wrong `journal`. When no source confirms
the book, it is listed as not checked, and the row is `verified` only when the text
gives the series that PubMed has. When Crossref did not answer, the row says so and is never
`verified`: check that reference again. A Crossref title that shares most words with the
cited one, or that the cited one abbreviates (`ICCV`, `Proc. IEEE Int. Conf. ...`), is neither,
as conferences are named in several ways: the book is not checked.

The marks of a book in the text are editors (`(Eds.)`, `Book, edited by`, `Book, eds A. Name`), an edition, or
`In` in front of a name with pages. None of them says for certain that the entry cites a
book: German styles put `In:` before a journal (`In: Pain 159 (2018), Nr. 11, S. 2414-2416`),
journals have `ed.` in their name, and titles have the word (`Work during COVID-19, in Italy`).
They therefore only decide what is said about the cited name. A journal that PubMed has for the
record stays confirmed; year, volume, issue and pages are compared as for any article; and a
record that agrees in title, first author and year is always given, with `UNSURE` when only the
name is open. A name after `In` without editors or an edition that no source has for the record
is looked up in PubMed: a journal that PubMed knows is a wrong `journal`, and a short name that
PubMed reads as the journal of the record (`CVPR`, `MICCAI`) is right. When nothing is
found, `possible_book` names the book that the text may mean.

An `unresolved` row means PubMed returned no acceptable record, not that the
reference is fabricated. When the text did not show a title, journal or year,
`parsed_reference.unread_fields` names them, the row says so, and `check-refs`
answers `UNSURE` instead of `NOT_FOUND`. An unresolved row carries three further lookups: `cited_place` (the
PubMed articles that start at, contain, precede or follow the cited page of the
cited volume; an article number such as `E1010` that PubMed does not have is also looked up as `1010`, in
`without_letter`), `crossref` (a title and author search for works PubMed does not
index, with the fields that differ) and `closest_records` (up to three records
that come nearest, from all searches and from broader ones by the main title words
or by the first author, which are counted in `retry_queries`). When Crossref has the work,
its DOI is looked up in PubMed too, so a record of a common title is still found. None of the closest
records was confirmed as the cited work, yet one may be it, for example under
another translation of the title: compare the authors, journal and year. A Crossref work of the same title with
another first author, first page, year or book is `similar`, not `found`. For a preprint, `published_as` is the
journal article that Crossref links to it, which may have another title. An entry with the number of a trial registration
is no article: the row names the command that looks it up (`trial_registrations`). The chapter of
a book (`In: Editor (ed.) Book`) is looked up in Crossref by its title together
with that of the book. These lookups share a 15-second limit. One
that failed, was rate limited or ran out of time says so instead of reading as
absence, and so does a cited journal name or volume PubMed has no records for. A volume that PubMed has, without an
article of the cited number, is a finding: `PubMed has BMJ 372, but no article with the number e099777`.

The versions of a Cochrane review share its number, and PubMed does not link each to the next, or links it to another
review. So `verify_reference_list`, `check-refs`, `evidence_check` and `check-quotes` look the numbers up, with one
search per 50 reviews, and name the highest version, also for a record without a link. `fetch` and `search` show
PubMed's own links only. When the search fails, the row has `latest linked version ... (there may be a later one)`, in
JSON `by_links`, and the source is named; for a quote without a link the detail says
`not checked for a newer version`.

A record names the version after it, and not always the last one. `newer_version` notices are
followed to the last one, at most ten steps: `updated: latest version 29388197 2018 "..."`, in JSON `latest_version`
beside the `pmid` of the next one. When a record names several, each is followed, and the last is that of the latest
year; if two share that year, only the next one is named, as a `newer version`. When a record on the way, the next version included, could not be read, the row names it with
`not looked up: there may be a later one`.

The searches for journal names and Cochrane versions have 5 seconds, 15 in the shell, and no verdict waits longer for
them. The search for errata that PubMed does not link comes after the lookup of the notice titles and has as long. It takes in works with a newer version. The Markdown reply names every source that failed
(`INCOMPLETE, not every source answered: PubMed erratum search`), and JSON lists them in `degraded_sources`.

Every row carries `integrity`; without a matched record it is `not_checked`,
never `none_found`. A row with the status `not_checked` was not compared: time ran
out, or the program failed on this entry, which its note then says; no source is blamed for that. The JSON report lists `integrity_alerts` when a cited work
was retracted, corrected or received an expression of concern; report those to
the user before anything else.

#### Check an answer before delivering it

`evidence_check` applies the same deterministic rules that grade agents in the
Claude Code harness, so an answer can be checked before a reader sees it. Each
item is a cited `pmid` with an optional verbatim `quote` and a whole `number`
the quote must contain. The reply has one line per item, passing ones included,
with the verdict on its quote and number and its integrity notices by title; a
correction is shown but does not fail the check. Errata that PubMed does not link are
looked for by `verify_reference_list` only. The check reports PMIDs PubMed does not know, quotes
that are not verbatim in the record's title or abstract (after case,
whitespace, dash and quote-mark normalization; `...` separates fragments in
order). Super- and subscripts match in every spelling a reader can copy:
`CD8+`, `CD8(+)`, `CD8^+`, `CD8^{+}`, `CD8<sup>+</sup>` and Unicode characters.
A raised decimal point (`0·7`) equals a full stop, and a section label printed against the
next word (`BackgroundThe`, `METHODSCT scans`) is no part of that word. A section label at the start of a
quote (`RESULTS:`) is ignored; other words before a colon are checked. A changed number does not match: `10^6` for `10^5` fails, a quote may not cut a number
or a word short (`significant` is not in `nonsignificant` or `non-significant`; the reply names
the whole word; nor is `900` in `900 000`, `75` in `75,0`, or `2.3` in `(MD) -2.3`, `MD = - 2.3` or
`-$2.3`; a dash before a number is its sign unless it stands between two numbers, so quote the dash too), and `105`, which PubMed's page shows for `10^5`, fails with "quote has
105 where the PubMed record has 10^5". The check also reports numbers missing from their quotes, cited records that are retracted or
carry an expression of concern, and retraction or erratum notices cited as if
they were studies. With `expected_pmids`, for example the included set of a
screening, it also lists expected records the answer misses, records outside
the set and records cited twice. `passed` is true only when nothing is reported.

```text
evidence_check(
  items=[{"pmid": "32417976", "quote": "A total of 1,204 patients were randomised", "number": 1204, "label": "row 1"}],
  expected_pmids=["32417976", "34999964"],
)
```

Quotes from full text are outside its scope: quote the abstract, or say that a
value comes from full text. A PubMed lookup failure is returned as a retryable
error, never as a verdict. Unlike `verify_reference_list`, it takes identifiers
the agent already has and checks what the answer says about them, not whether
a free-text citation resolves.

#### Shared evidence ledger for one question

`evidence_ledger` keeps a question's evidence on the server so several agents,
or one agent across sessions, can work it without duplicating or losing work.
A ledger holds claims, candidate records, include/exclude dispositions,
findings (a direction per study and claim with a verbatim quote) and every
search that seeded it.

- **Seed** from PMIDs, a saved pipeline (the complete PubMed set that
  `unified_search(options="all")` saves), or a purpose: `counter`
  (negated-result wording, comments and letters, retraction and erratum
  notices, trials stopped early), `conflict` (primary studies), `consensus`
  (reviews, meta-analyses, guidelines, trials), `evolution`, `related` (similar,
  citing and cited records of seed PMIDs) or `gap` (count-only grid). Each
  search is logged with its count, so "searched, none found" is a result.
- **Work** with `next_batch` and `record`. A batch is leased to the calling
  `agent` for the ledger's lease time, so agents working at the same time never
  receive the same record; an expired lease returns the item to the queue, and
  a repeated call returns the items the agent already holds. With
  `reviews_per_record: 2` each record needs two independent agents.
  Submissions with a `submission_id` replay instead of double counting.
  `record` with `next_limit` (1–200) returns the agent's next batch in the
  same reply when no decision was rejected. `seed` takes PMIDs as a list or
  as comma-, semicolon- or whitespace-separated text.
- **Skim titles** with `next_batch` and `titles_only` (`limit` up to 200): one
  `pmid | year | title` line per record. Record the clear excludes, then call
  `next_batch` without `titles_only` for the abstracts of the ones you still
  hold. A decision made when the ledger had shown that agent only the title is
  stored as such and counted in `progress.decided_on_title_only`; report it as
  title screening, not as abstracts read. Records without a PubMed abstract count
  the same way; a decision on a record the ledger never displayed is not marked.
- **Order.** Screening batches come likely includes first (`priority_rank`,
  `prioritized_by`). Until the ledger holds one include and one exclude the
  order is word overlap (BM25) with the ledger question, fused with an optional
  decision model's scores; afterwards a classifier retrained on the recorded
  decisions ranks the queue alone. Replayed on seven CLEF TAR reviews this
  found 59% of includes in the first 10% screened, against 9% in insertion
  order. Order only: nothing is excluded. `PUBMED_SCREENING_DECIDERS=off`
  restores insertion order; `pubmed://decisions/policies` shows what runs.
- **Stopping.** Prioritized batches, and the last batch after them, carry `stopping` (rules
  `screening-stop/1`): `budget` (75% screened, or the gain curve's knee slope
  ratio reached 6 with at least 10 × candidates ÷ includes screened) and
  `consecutive_excludes` (the last 100 decisions excluded, after an include),
  with the records screened and unscreened. Replayed on 12 CLEF TAR reviews
  of 64 to 5,220 records, stopping at the first rule met screened 38% of the
  records on average (18% on sets of 1,600 or more) and kept at least 98% of
  the final includes ([R5 report, 繁中](../reports/beyond_context_r5_2026-12-18.md)).
  Stopping is the review team's decision: the server excludes nothing and
  closes nothing. To stop, `close` with `force` and a note naming the rule and
  the records left unscreened, and report them.
- **Import** a screening done elsewhere: `seed` with `decision` (`include` or
  `exclude`) records the PMIDs or pipeline as already screened. Import the
  includes first, then the whole search as `exclude`; a decision the ledger
  already holds is never overridden. Imported decisions train the ranking but
  do not count toward the stopping rules.
- **Find what the searches missed** with `expand`. The seeds are the ledger's
  includes. The server collects their references, the papers citing them
  (iCite and PubMed) and PubMed's similar articles, ranks the candidates by how closely
  they are tied to the includes, and adds the best 50 (`limit`, up to 200) that
  the ledger does not hold. The reply lists them, best first, one line each: PMID,
  year, score, tie (`cites 2, similar to 1` counts your includes) and title.
  Screen that round, then call `expand` again: new
  includes become seeds. After two fully screened rounds without an include
  `recall.finished` is true. `min_year` and `max_year` keep to a publication
  window (the year PubMed reports). In a replay of 40 published reviews this raised mean recall from
  0.90 to 0.97 (25 diagnostic reviews) and from 0.68 to 0.84 (15 others),
  against 0.92 and 0.70 for a broader query with the same reading. The replay
  used the reviewers' own decisions. An agent that could write scripts found as
  many missed studies without this server in a six-review test, at a lower cost
  ([report, 繁中](../reports/recall_completion_2026-12-23.md)).
- **Checks at write time.** A finding's quote must be verbatim in the record's
  title or abstract; a quote declared as `full_text` is kept and shown as
  unverified. Disagreeing dispositions or directions become conflicts for
  `adjudicate`; `link` joins several reports of one trial into one study.
- **Finish.** `summary` gives directions per claim by design with quotes,
  conflicts and the search log; `check` re-matches every quote against fresh
  PubMed records and reads retraction status fresh; `close` is refused while
  records, findings or conflicts are open unless forced with a note, and the
  ledger is then marked incomplete. `summary` also lists `integrity_events`:
  retractions or expressions of concern about included reports that the
  tenant's event log holds (from a chronicle build or a ledger `check`) but the
  ledger's stored metadata does not show.

The server never decides what the evidence means: directions are the agents'
judgments, and the arm that found a record is only a lead.

Like `options="all"`, purpose searches apply only year filters; write other
limits (species, language, age) in the query, for example `humans[mh]`.

`unified_search(query, options="purpose:counter")` (also `conflict`,
`consensus`, `evolution`) runs the same purpose searches in one call into the
ledger `purpose-<name>-<hash>` and returns each search's count with the calls
to add claims, screen and summarize.

### Full Text, Figures, And Image Evidence

![Full text, figures, and biomedical image workflow](../images/visual-evidence-workflow.svg)

Use this path for `get_fulltext`, `get_text_mined_terms`, `get_article_figures`, `prepare_figure_search`, and `search_biomedical_images`. Full text, figure metadata, and image search are separate evidence channels with different availability limits.

For a search you expect to follow with close reading, use
`unified_search(query="...", fulltext="prefetch")`. Search returns without waiting
while the server prepares open-access XML for eligible articles among the top
three results. Default `fulltext="off"` avoids speculative requests.

Read a selected article normally with `get_fulltext`; use the PMCID source shown
in `enrichment.fulltext_prefetch.articles` to reuse ready or in-flight XML without
another identifier lookup. This is a snapshot: **do not poll**. XML is cached for
15 minutes, scoped to the stable tenant and server. It is lost on restart.
Each row includes `read_request` (`tool`, native `arguments`) for a text-only
JSON read; add `sections` when needed. A queued prefetch is promoted to foreground
retrieval; an already-running download remains shared. Provider limits still apply.
Section filters still operate independently on the complete cached XML.

Prefetch uses one background request at a time, a 15-second queue-inclusive
deadline, no retries, and no speculative PDF, figure, institutional or browser
retrieval. Missing IDs and known closed-access articles are skipped. Pipeline
calls require `fulltext="off"`. Operators can set `PUBMED_FULLTEXT_PREFETCH_LIMIT`
to 0 to disable speculation or 1–3 to lower its candidate window. Anonymous
service requests do not keep cross-request background state.

Prefetch can waste requests for unread papers; keep it off during broad screening.
Fulltext reads share the XML cache even when prefetch is off. Set
`include_pdf_links=False` when only text is needed: once XML succeeds, the server
skips extra OA link enrichment. See the [assessment and measured tradeoff](../design/FULLTEXT_PREFETCH.md).

A normal article comes back whole: abstract, body under headings that show their
path (`## Results > Efficacy`), each table under the section that cites it
(`### Results > Efficacy > Table 3`), figure captions and back matter such as
funding. When it exceeds `PUBMED_RESPONSE_BUDGET_CHARS`, whole sections are left
out. The abstract always stays; tables get up to half of the room, then text fills
it, with results first and introduction and back matter last. The first lines give
the `get_fulltext(sections=...)` calls that return the rest; JSON reports `status:
partial`, `content_truncated`, `omitted_sections` and `read_omitted`. A section
longer than one reply is offered as `Title (part 1/3)`; every part of a table
repeats its caption and heading rows. `Results (own text)` is the text directly
under a heading, without its subsections and tables. JSON carries the text once,
in `content_sections`. Follow-up calls read the same cached copy of the article.

A raised letter stands in brackets (`ALT (IU/L)[b]`) when the source links it or its table has
a note with that letter, and a raised number after `^` (`10^9`). Numbers that link to the
reference list stand in brackets as the source prints them (`in IBD.[15 17 19]`). Other raised text is read as
people type it (`BRAFV600E`, `H-2Kb`). A symbol that the source has only as an image is
`[image FILE]`. A correction can print a table or figure twice: both are counted, and each has
the words above it in the notice that name its version, if any (`Table 1 (after "instead of:") (part 2/2)`).
An image that stands in the text without a figure, as many corrected figures do, is listed under
`Figures` as `Image FILE`. The first lines also say:

- what PubMed links to the article: a retraction, concern or correction, with the words of
  the notice when its abstract or PMC text gives them, or else where to read it; a quotation
  that is cut or speaks of a table or figure is followed by where the whole notice is; two notices
  are read, retractions first, and the others are named as not read
- which supplementary files exist, where they are and [how to read them](#supplementary-files). A reply with the whole article
  or its figures gives their address in the PMC Open Access files if they are there, any other the
  page of the article
- that the source has no figures, when that is so
- for a request for the results, which of their tables the source keeps under another heading

To look something up, pass `find="mortality|death"` instead of reading everything: the
reply holds only the sentences, table rows and references with that text, each with its
place, and their number. It is plain text, not a pattern; `|` separates alternatives, and
a capital letter makes the case count. A non-breaking hyphen, a dash, a curly apostrophe or
a ligature in the article matches the plain character, and the other way round, here and with
the command's `--grep`, which also finds a number however its thousands are separated. In a text without headings, such as one read from a PDF, a sentence of
the abstract that is printed there again is given once.
A table row comes with its column headings, unless the source marks none, and with the rows it
stands under. Without a text, `Page of the article` is the address to open; links that other
sources give can be another version (`link_versions`) or another text.
`sections` narrows where it looks. `source` also takes a list of up to 10 articles, which
share the size limit of one reply in equal parts, so combine a list with `find` or
`sections`; the PMC article page is not read for a list. In JSON each article of a list is a
short entry (`warnings`, `not_in_text`, `why_no_text`, `sections_not_found`, `links`) without
the plan and the next tools, and an article that does not fit its part has the call that
reads the rest in `read_omitted`. A long requested part starts with the sizes of its own
parts. With `include_figures` a list keeps the labels and image addresses of figures whose
captions are too long for it, and says so in `figure_captions`. All articles of a list share
the time of one request. Each figure caption is followed by the address of its image, or by the
statement that none was found, that the lookup did not finish or that PMC answered with a browser check; a figure without a caption is listed as `[no caption]`. A figure
that the journal prints as a group of images is one figure with all their addresses; when the images
have captions of their own, the caption of the group comes before them. For one article the
PMC page is asked for images that the PMC Open Access files lack.

`sections` takes a comma-separated list of `abstract`, `introduction`, `methods`,
`results`, `discussion` or `conclusion` (with their subsections), `tables`,
`Table 3`, `figures`, `Figure 2`, or any title or path. `methods` and `results`
follow the JATS section types, the headings and their numbers; when a journal
states none of these, only the order between recognized headings is used, and
otherwise the request is reported as not found.

When requesting structured sections, `section_selection` reports requested,
available and unmatched titles. Missing titles return no substitute abstract
and do not trigger another PDF download. Use an available title or omit `sections`
in one corrected read; cached XML is reused. Empty filter entries are ignored,
empty sections are excluded, and untitled body text is named `Body`. Text without
headings (extracted PDF, CORE) is returned whole and says so; the abstract stands beside
it as a section of its own when the record has one. Abstract-only XML cannot establish
fulltext availability; normal fallbacks still apply. The exception is a record that PMC
itself types as a conference abstract: its abstract is the whole text, returned as
`Abstract > Methods` and so on, with its figures and the notice `conference_abstract`, and no
PDF is read. When such a record, or another one without a text of its own, consists of nested
articles (the abstracts of a meeting, the letters of an exchange, the chapters of a report), each
is read below its title, after its authors and their institutions: `sections="methods"` returns
that part of every abstract, and `find` is the short way into hundreds of them. Translations,
peer reviews and replies beside an article stay out of its text; the notice `texts_left_out`
names them. When a source declares that it has the text only as a PDF or as pictures of the
pages, its record is no text: the notice is `pdf_only`, the other sources and the PDF are tried,
and without them the reply is the abstract, with the number of references that `find` also
searches.
Extended-source initialization or cleanup failures preserve successful content.

PubMed has no DOI for many older articles, and the one Europe PMC adds can be of another text. A DOI
that Europe PMC gives and PubMed's own record does not have is therefore used, shown and followed
only when the article's own record in PMC names it, or Crossref's title, volume and year of it fit
the article. Journals print several letters under one heading, so a title that is not equal, or that
PubMed gives in translation and Crossref without pages, also needs an author in both. When neither
NCBI nor Crossref can settle it, the reply names the DOI as not checked, says who did not answer,
and does not ask the sources that go by DOI. A text that was read waits at most 2 s for this check,
and is then given without the DOI.

#### When the server cannot read the body: `fulltext_plan` and `register_fulltext`

`get_fulltext` serves text in this order: text previously registered for the
article, the JATS of PMC's Open Access files (`pmc_open_access`, the newest version of
the article), NCBI PMC JATS (`ncbi_pmc`) for articles that are not among them, Europe PMC
JATS when NCBI fails, has no body or is slow, then the public PMC article page
(`pmc_html`), then OA and institutional routes. The PMC article page is read
only for a `get_fulltext` request for one article and only after an XML
source failed, had no body or reported `front_matter_only` (never just because XML
is slow); if another XML source is still running, the first body wins and the other
is reported as `superseded`. Search prefetch and batch paths never read it. The request
names this software with the operator's `NCBI_EMAIL`, or without one with its version and
public repository (a placeholder address is never sent). It is limited to 1 request/s plus
hourly page budgets per process and per tenant (`PUBMED_FULLTEXT_PMC_HTML_HOURLY_LIMIT`, default 60;
`PUBMED_FULLTEXT_PMC_HTML_TENANT_HOURLY_LIMIT`, default 20), is cached per tenant,
records `fulltext_retrieval` (URL, `retrieved_at`, displayed license text) and can be
disabled with `PUBMED_FULLTEXT_PMC_HTML=false`. A CAPTCHA page is reported as
`browser_check`, a spent budget or a cooldown as `rate_limited`; the server backs off instead of retrying. The plan then names the page (`host_fetch`) before `retry_later`.

##### Supplementary files

`--supplement` after the ID lists the supplementary files of an article, numbered; `--supplement 2`, `2,4`, `2-4`,
`mmc1.docx`, a part of a name or `all` reads them instead of the article. The parts of a file, its tables and its sheets
are then used like those of an article: with `--toc`, `--table S3`, `--section`, `--grep`, `--format jsonl` and `-o`.
With `get_fulltext`, name the files in `sections`: `sections="supplement 2"`, `"supplement 1, 3"`, `"supplement all"`
with `find="..."`, or `"supplement 2, Table S3"`.

```bash
pubmed-search fulltext PMC8860036 --supplement                     # which files there are
pubmed-search fulltext PMC8860036 --supplement all --grep sepsis   # sentences and rows in them
```

- **Which files:** Word (`docx`), Excel (`xlsx`), `csv`, `tsv`, `txt` and PDF, up to 40 MB each, of articles in PMC's
  open-access files. Any other type, a file that is too large, an article that is not among those files, and a list or a
  file that did not come are named with the reason and the address, and the exit code is 3.
- **Word:** the text with all tracked changes accepted, footnotes in `Notes`, and page headers and footers at the end.
  Pictures, charts and diagrams are counted, not read. Numbers that Word gives to headings and lists by itself are not in
  the text. A formula is written in a line: `4π(D/2)^2`, `√(x)`, `x̂` or `hat(xy)`, `∑_(i=1)^n x_i`, `[a, b; c, d]`.
  Brackets are added where the line needs them.
- **Excel and csv:** every sheet is a table, also a hidden one, which is marked so; hidden rows and columns are in the
  text and named, and text boxes follow the sheet. A cell has the value that is stored,
  not the rounded one on the screen; dates and percentages are written as such; a formula whose result was not saved is
  counted as missing. The text of merged cells is repeated in each row; `←` marks the other columns. Empty cells at the
  end of a row are left out, so count the cells from the left; a match has them. Hardly any sheet
  marks its heading row: a match then quotes the first row, which can also be a title.

##### Publisher pages and PDFs

`get_fulltext` and `pubmed-search fulltext` count a publisher page as the article
only when it shows the article: enough running text outside the abstract, together
with a reference list or the usual section names, or no abstract at all, as in an
editorial. A short letter counts too when the page shows its title, a few paragraphs, a
reference list and no abstract, or when it opens with "To the Editor" or the like and has a
reference list and at least 1,000 characters. A page with only the abstract or a preview
is reported as `abstract_page_only`, and so is one with little text that offers the
article for sale. One with some text that may or may not be the whole article, such as a
short letter without references, is reported as `publisher_page_undecided`: open it to
see. In both cases the link is kept and the PDFs are still tried. Without any text the
command ends with exit code 3.

PDFs are read too, without anything to install. Only a system for which there is no
build of pypdfium2 cannot, and then the reply says `no_pdf_reader`; `pdf_without_text` means
that the PDF holds no text, as a scan does. Text from a PDF is labelled as extracted
(`fulltext_provenance: derived`, on stderr "text extracted from the PDF") and has no
sections or tables, so use `--grep`. It has one paragraph or table row per line. In a row ` | ` stands where
there is a wide gap on the page, and an empty cell leaves no trace: count the values before
you name their column. A raised number has `^` before it (`10^6`, or the citation in
`mice.^12`), and U+FFFD stands for a character that the PDF does not name. The notice `text_from_pdf` warns that a page can also hold parts of
other articles. A PDF that a page only links to is taken only when its text has the
DOI or the title of the article, because pages also link to supplements, reports and
instructions for authors. A PDF found on a page that has fewer pages than the article has
in its journal is reported as `pdf_preview` and not used. The word "preview" in an address
proves nothing, because file names hold the title of the article: such a file is read, and
refused only when it has fewer pages than the article.

When no usable body is returned, the text reply is a few lines: the main reasons, the
sources that did not answer, the two best links, the names of the next steps, and the
abstract under "Abstract only". `output_format="json"` has what every source answered,
and `fulltext_plan` with the ordered, applicable next steps and their `why` and `legal`
notes. Only steps that fit the record appear:

| `step` | Applies when | Agent action |
| --- | --- | --- |
| `retry_later` | A source timed out, was rate-limited or skipped at the deadline | Re-read this one article after `retry_after_seconds` |
| `host_fetch` | A PMCID is known, or an open landing page was found | Host WebFetch of that URL (verbatim text, not a summary), then `register_fulltext` |
| `download_oa_pdf` | A PDF verified as open access was located | Download into an allowed folder; asset-aware-mcp `ingest_documents` for citation-ready spans; `register_fulltext(file_path=...)` |
| `download_pdf` | A free-to-read (not necessarily open-licensed) or licensed PDF | As above, for the user's own research only |
| `check_access` | A PDF of unknown access (for example a publisher link from CrossRef) | Confirm the user may use it before downloading |
| `expand_discovery` | Some extended discovery sources were not asked | `get_fulltext(..., extended_sources=true)` |
| `institutional` | OpenURL, EZproxy or the browser broker is configured | `get_institutional_link`, or the broker; only in the user's own session |
| `zotero_attachment` | A DOI or PMID can be matched | Zotero Keeper `check_articles_owned`, then register the attachment |
| `ask_user_for_pdf` | Always last | Ask for a copy the user is entitled to |

`register_fulltext` stores host- or user-supplied text in the tenant fulltext
store. Provenance is required (`retrieval_method`, `retrieved_at`, and a
`source_url` or file); a declared license is kept verbatim under
`fulltext_retrieval.license` (never as the article's license), and credentials or
signed query values are removed from the URL. Send `content` (Markdown, text, JATS or
HTML, up to 1,000,000 characters) or a `file_path` (`.pdf`, `.txt`, `.md`, `.html`,
`.xml`) on a local drive inside the workspace, notes directory, the tenant fulltext
intake folder (`<data>/fulltext/intake`) or `PUBMED_FULLTEXT_INTAKE_ROOTS`; network
shares, device paths, `..` components and symlinks leaving those roots are rejected,
and remote service callers may only send content. Content beyond the size, heading or
HTML nesting limits, or a JATS/PMC page that declares another article than `source`,
fails with `invalid_input`. A new registration replaces the text for every known
identifier of the article. Later `get_fulltext` reads serve text with a body first, with
`fulltext_origin: agent_supplied|user_supplied`, `fulltext_provenance: supplied`,
`provider_verified: false` and a `supplied_not_verified` notice (pass
`use_registered_fulltext=false` to re-query providers); a registration without body
text is only reported (`supplied_no_body`, `supplied_fulltext`) and providers are
queried as usual. Literature notes record `fulltext_state`, and Chronicle
evidence rows reach the same text through `fulltext_lookup_source`. PDFs are
text-extracted without page locators; ingest the same PDF with asset-aware-mcp
for citation-ready evidence spans.

Use these routes for individual reading in the user's own research. NCBI permits
reading individual PMC articles but prohibits systematic or bulk downloading
from the PMC website; use the PMC Open Access subset services for bulk reuse.
Never loop host fetches over search results, bypass access controls or CAPTCHAs,
or use unauthorized copies.

Use `prepare_figure_search` when the user provides an image URL or uploaded image payload and wants the agent to infer search terms from the visual content. The tool returns MCP `ImageContent`; the LLM agent performs the visual interpretation and should immediately continue with `search_biomedical_images` or `unified_search`.

Use `search_biomedical_images` when the visual question is already textual. Open-i is the current primary source, supports filters such as `image_type`, `collection`, `article_type`, `specialty`, `license_type`, `search_fields`, and requires English medical terminology.

Read its typed source coverage before interpreting an empty display. Only a
valid Open-i page with `total=0` and no rows is empty; an outage or malformed
page is failed, and mixed valid/invalid rows are partial. Markdown preserves
that distinction and unknown totals.

### External Biomedical Data

![NCBI extended biomedical data workflow](../images/ncbi-extended-workflow.svg)

Use this path for `search_gene`, `get_gene_details`, `get_gene_literature`, `search_compound`, `get_compound_details`, `get_compound_literature`, and `search_clinvar` when the question moves beyond papers into NCBI biomedical records. A ClinVar record has its dbSNP number (`rsid`) and `cdna_change`. ClinVar's search for a bare rs number also returns other variants: those with another dbSNP number are left out, and `left_out` has their count and numbers. A record that names the number in an alias stays, with that number in `alias_rsid`: dbSNP may have merged it into `rsid`. The parts of a haplotype stand in the same order in `rsid` and `cdna_change`, with `-` where one has none.

### Evaluation, Timeline, And Comparison

![Cochlear implant sources by publication year and the later revision that recognizes a connection](../images/research-chronicle-lineage-flow.svg)
![Evaluation and timeline workflow](../images/timeline-evaluation-workflow.svg)

Use this path for `get_citation_metrics`, `build_research_chronicle`, and `read_research_chronicle` when the user asks what mattered, when the field changed, or how topics diverged.

`build_research_chronicle` is the single research-evolution builder. It accepts `topic=...`, explicit comma-separated `pmids=...`, or an existing `chronicle_id=...`, detects milestone-like papers, and can return `summary`, `chronicle_map`, `timeline`, `tree`, `structure`, `graph`, `evidence`, `milestones`, `mermaid`, `narrative`, or `json`. `mermaid` is the canonical audited diagram: a horizontal year spine with lineage branches; `chronicle_map` is its JSON coordinate contract. Use typed `read_research_chronicle(request={...})` actions for stored diagnostics and comparisons.

Use precise terms:

- **Timeline**: chronological milestone projection.
- **Lineage tree**: retrieval-bounded branch projection from timeline events, not a causal genealogy.
- **Chronicle map**: one horizontal time spine with observed lines anchored at their earliest dated papers in the retrieved scope. Semantic branches require a signal shared by multiple papers; singleton-only or insufficient MeSH/keyword support produces a warned research-stage fallback. Same-year layout does not imply precedence when date precision cannot establish it.
- **Research lineage**: use `build_research_chronicle`; it is the sole persistent chronological and branching context capability.
- **Citation tree**: `build_citation_tree`, a single-seed forward/backward citation network.
- **Research Chronicle**: `build_research_chronicle` / `read_research_chronicle`, the persistent, versioned, evidence-backed record. See [Advanced Research Workflows](ADVANCED_RESEARCH_WORKFLOWS.md) and [Research Chronicle Rebuild Spec](../design/RESEARCH_CHRONICLE_REFACTOR_SPEC.md).

### Research Chronicle

Use `build_research_chronicle` whenever the user asks how a field evolved. It replaces the older one-shot timeline tools: each immutable revision is appended atomically with a monotonic number, so re-running it later lets you diff revisions and answer "what changed since last time".

A rebuild's default summary compares the preceding revision and lists up to five added titles. If that predecessor cannot be read, it reports `Change summary unavailable`. To inspect every newly observed branch, read `action="diff"` and check `branches.added_details[].evidence_observation`. Its two lists give the IDs and publication years of previously observed and newly observed papers. `basis` can also be `mixed` or `undetermined`.

| Question | What to inspect in a stored revision |
| --- | --- |
| Was there a fork? | In `chronicle_map`, the layout anchor is the earliest dated entry in a branch or its descendants. Review `divergence_review.candidates` for a shared paper, two later papers and any earlier evidence of separate lines. Read contemporary comparative or consensus sources listed in `sources_for_review`. |
| Which lines were most visible? | For each branch, `direct_activity` gives its directly assigned entries and the total across the revision in each observed year. Adoption by a community requires separate evidence. |
| What does the field build on? | Load `output="structure"`. `main_path.all_literature` and `main_path.primary_studies` are the citation main paths of the whole population; `roots` are references outside the query that much of it cites; `integrity.retracted` reports retracted papers on a path with their `flow_share`. |
| Which lines does the field have? | In `output="structure"`, `branches.items` are citation communities with `hubs` (name the line from their titles), `cohesion_lift`, the main-path paper they attach to, and `main_path_thread`; `branches.lexical_alignment` marks vocabulary branches as `aligned` or `spread`. |
| Is my historical account right? | `read_research_chronicle(request={"action":"check",...})` checks up to 25 claims (`precedes`, `builds_on`, `on_main_path`, `root`, `published_by`, `earliest_in_population`, and the gap claims `never_cocited` and `no_study_before`) against the stored revision. Rewrite or drop claims that are not `supported`. |
| Where are the gaps? | In `output="structure"`, `gaps` lists candidates with their counts: `unbridged_lines` (lines with similar title words that rarely cite each other; R4 found most were cited together within a few years, so read them as convergence, not as unstudied), `stalled_lines` (primary studies fell below a quarter of the earlier pace while still cited; unvalidated) and `stated` (gap sentences quoted from recent reviews). Check a gap claim with `never_cocited` or `no_study_before` before stating it. |
| Can I check a passage? | Load `output="evidence"`. Pass a row's populated `fulltext_lookup_source` to `get_fulltext`. `fulltext_coverage` counts stored links. If access fails, record the gap or match the exact PMID/DOI in an authorized local library. |

Chronology is the primary axis and research branches are a secondary projection of the same stored entries. Branches describe patterns observed in the selected query/PMID/source/year scope, not causal descent. `earliest_observed_in_scope` identifies the earliest dated retrieved candidate only; it does not establish the field's true first report. Date-precision intervals must be disjoint before the graph can assert `precedes` or `supersedes`.

Each chronicle entry carries a study-design label, a one-line claim with inline citations, its supporting/contradicting/updating evidence, a branch (lineage) assignment, and a confidence score. The label comes from PubMed publication types (then MeSH study-design descriptors); a title or abstract pattern is used only when PubMed has not indexed a design, or when the paper states that it randomized its own participants and the indexed design contradicts that, and is marked `[heuristic]`. When no pattern matches either, a local classifier trained on the same population's indexed records names the design only if its top family leads the runner-up by 0.3, marked `[learned]` (the revision's `design_classifier` summary gives its training size; `PUBMED_DESIGN_CLASSIFIER=false` turns it off); an optional decision model, when enabled for `study_design`, sees only what is still unclassified and marks its answers `[model]`. Indexed designs outrank text-pattern milestones, so an RCT whose abstract mentions adverse events is not a safety alert. When an abstract exists, the claim quotes the paper's own conclusion sentence verbatim with its section and character offsets into the stored abstract (`provenance.extractive_highlight`); it is extractive, not an interpretation. Explicit-PMID builds apply validated iCite metrics for landmark scoring without re-ranking the set, and descriptors that merely restate the topic are excluded from branch formation (`lineage_diagnostics.excluded_topic_signals`). A typed provenance graph links Topic → Branch → Entry → EvidenceArticle and is validated against edge invariants. The audit reports evidence coverage, identifier coverage, branch coverage, semantic-lineage basis/coverage, heuristic study-design labels, quote integrity, citation-metric coverage, graph integrity, chronology gaps, and per-source retrieval counts.

Topic mode applies `min_year` / `max_year` in the PubMed request before the relevance-capped fetch. Final event selection pins the first and last observed papers, prioritizes explicit landmark importance/citations, then fills the remaining capacity across the largest temporal gaps. Audit source coverage distinguishes PubMed `returned` from `available` and warns for capped samples, downstream selection, or unknown availability. An upstream failure or empty retrieval returns an error. Read a previously saved revision to continue while PubMed is unavailable and record which revision supplied the evidence.

PMID input accepts only ASCII digits with an optional `PMID:` prefix and explicit separators; DOI or arbitrary mixed identifier text is rejected. Entry IDs use PMID, then DOI, as stable evidence identity so date and milestone reclassification becomes an update rather than false remove/add churn. Chronicle derivation, topic lookup, comparison, and continuity share a Unicode-normalized, case-folded, whitespace-collapsed topic key while preserving the stored display topic.

A paper matching several selected semantic signals has one primary branch and explicit secondary cross-links in lineage diagnostics. If at least 20% of all or assigned entries overlap, the audit warns that branches are not cleanly separated. `confidence` remains milestone-detection confidence; inspect `landmark_entries[].score_components` and `observed_max_citations` for the recorded basis of a ranking. `branch_representatives` also covers lines missing from the global shortlist.

- `build_research_chronicle(topic=...)` or `build_research_chronicle(pmids="last")` atomically creates revision N+1. When session artifact persistence is enabled, it also writes a `research-chronicle-artifact/v1` bundle; a write failure is visible in Markdown or as `artifact.status="failed"` in structured output, while the revision remains saved.
- `build_research_chronicle(chronicle_id=...)` re-runs the continued revision's own topic/PMID set and filters to produce revision N+1. Compare coverage, publication dates and classification changes when interpreting the diff.
- `read_research_chronicle(request={"action":"list"})` lists stored chronicles.
- `read_research_chronicle(request={"action":"load","chronicle_id":"...","output":"mermaid"})` reads one revision or the combined map.
- `read_research_chronicle(request={"action":"diff","chronicle_id":"...","from_revision":1})` reports added, updated, and not-observed entries plus evidence and branch churn. Absence is never conclusive retirement.
- `read_research_chronicle(request={"action":"narrate","chronicle_id":"...","mode":"full"})` renders prose where every claim cites its entry ID and article identifiers.
- `read_research_chronicle(request={"action":"compare","selection":{"kind":"topics","values":["a","b"]}})` uses normalized exact stored-topic names. Multiple chronicles with the same topic are reported as ambiguous; select distinct Chronicle IDs instead. Duplicate targets are invalid.
- `read_research_chronicle(request={"action":"check","chronicle_id":"...","claims":[{"kind":"precedes","earlier":"17585216","later":"22190555"},{"kind":"on_main_path","pmid":"30292760","path":"primary_studies"}]})` returns a verdict per claim (`supported`, `contradicted`, `not_supported`, `unverifiable`) with its evidence. Reference lists and top-N roots are incomplete, so a missing citation is `not_supported`, never `contradicted`; same-year order is `unverifiable`. On an `as_of_year` revision, claims naming papers published after the cut are flagged `after_cut`.

The public schema and runtime checks bound Chronicle requests: `max_events` is 1–200, an explicit set has at most 500 unique PMIDs, topic text has at most 500 characters, list limits are 1–100, and comparisons contain 2–5 distinct chronicles. JSON projections and structured read actions keep validation/not-found errors structured.

#### Knowledge-flow structure and time

Each build also computes a knowledge-flow structure on the **whole population**, not the ranked candidates: topic mode reads the topic's complete PMID set through ESearch (up to 10,000), PMID mode uses the explicit set, and iCite reference lists give a time-ordered citation graph (cited → citing; backward-in-time edges are dropped and same-year cycles are broken by PubMed record order). Read it with `output="structure"`; the artifact bundle stores it as `knowledge_flow.json`.

- `main_path.all_literature` is the search-path-count main path. `main_path.primary_studies` recomputes it without PubMed secondary literature (reviews, meta-analyses, letters, comments, editorials, guidelines, protocols); `primary_basis` names the source, and falls back to iCite's research-article flag with a `limits` note when PubMed publication types cannot be read. Errata, retraction notices and expressions of concern are excluded from the graph and counted in `population.notices_excluded`.
- `main_path.provisional_tail` lists the trailing papers inside the open citation window (the last two years): they show where the flow points now, not settled history.
- `roots` are out-of-population references ranked by the share of papers with reference data that cite them; `front` attaches recent papers to path anchors by shared references; `translation` is the yearly position in iCite's triangle of biomedicine.
- `integrity.retracted` gives, per retracted paper, whether it lies on either path and its `flow_share` (the share of source-to-sink citation paths through it). A retracted paper on a path, or publication types that could not be read (`integrity.checked=false`), is an audit warning (`knowledge_flow`). Roots never include papers the query itself returned.
- `papers[pmid].entry_id` links a path paper to its chronicle entry, and `entry_coverage` counts how many path papers are entries.
- `branches` are citation communities (deterministic Louvain modularity, split into connected components; at least `max(5, 1%)` of linked papers, at most 12). Each has `cohesion_lift` (internal citations over a random graph's expectation), two `hubs`, an `attachment` to the main-path paper its members cite most, and `main_path_papers`; `main_path_thread` shows which branches each path runs through and `entry_papers` where the entries sit. The server does not name branches. `diff` reports branches that appeared, dissolved or grew.
- `integrity_learned_elsewhere` (structure) and the summary section "Integrity learned outside this revision" list integrity facts from the tenant event log about this revision's papers that the revision does not show, each marked `before` or `after` the revision. A revision is never rewritten. See [internal event log (繁中)](../design/INTERNAL_EVENT_LOG.md).
- A citation edge records that one paper builds on another; it does not establish endorsement or causation.

`gaps` (schema `research-gaps/v1`) holds research-gap candidates, each with the counts it came from, the section's `thresholds`, `limits` and an `evaluation` naming the R4 outcome per kind ([design, 繁中](../design/RESEARCH_GAPS.md), [R4 report, 繁中](../reports/research_gaps_r4_2026-12-09.md)):

- `unbridged_lines`: pairs of research lines whose title vocabulary is similar (TF-IDF cosine ≥ 0.2, topic-restating and study-form words removed) but whose cross citations are at most a quarter of what chance would give (`cross_lift` ≤ 0.25), with shared terms and each line's hubs. Validated as a sign of convergence: 15 of 17 such pairs were cited together within seven years, against half of a comparison group.
- `stalled_lines`: lines whose primary studies in the last three years fell to at most 25% of the pace of the six years before (at least three expected) while at least three papers of the window still cite them. Not validated; a lead only.
- `stated`: sentences of the newest secondary papers' abstracts (up to 20, last three years) that state a gap, verbatim with character offsets and the matched cue. Not scored.

`check` takes two gap claims: `{"kind":"never_cocited","pmid":"...","other":"...","year":2020}` (the two papers' iCite citing lists do not intersect by that year or the revision's cut; a contradiction lists the earliest co-citing papers; without a year any common citing paper contradicts it, and co-citing papers whose year was not read make it `not_supported`) and `{"kind":"no_study_before","terms":"children OR pediatric","year":2023,"design":"rct"}` (PubMed count of the chronicle topic AND the terms by that year, with `design` `any`, `rct`, `primary` or `secondary`; topic chronicles only; the query is returned, and a query PubMed did not run as written is `unverifiable`). `supported` means "not found in the record", not "does not exist".

`build_research_chronicle(seed_pmids=[...], seed_limit=300)` starts from 1–20 known papers instead of a topic: the population becomes the seeds and their related papers (one point per co-citation with a seed, per shared reference and per direct citation, at least two points, top `seed_limit` up to 500). Entries are the seeds and the highest-ranked papers; the structure uses the whole neighbourhood, and `metadata.seed_expansion` records what was read. Seed mode cannot be combined with `pmids` or `as_of_year`.

`as_of_year=T` builds a historical reconstruction: the population and entries stop at year T, entries are retrieved and selected by PubMed relevance rather than landmark scores or later citations, and the result is a separate chronicle with its own ID (`as_of_year` cannot continue a live chronicle or cut an explicit PMID set). `time_model` carries the valid-time cut, the source assertion time (iCite `last_modified`), the revision's transaction time and a `stance` per field: citation edges and paths are contemporaneous, publication types and translation reflect today's indexing, and retraction is hindsight. Citation counts on entries are still observed at build time.

`read_research_chronicle(request={"action":"load",...,"recorded_on":"2026-06-30"})` reads the revision that was current at that moment (a bare date means the end of that UTC day; it cannot be combined with `revision`). `diff` adds a `structure` section showing which papers joined or left each main path, and `compare` adds `main_paths` when at least two chronicles have structures: compare a live chronicle with its `as_of_year` cut by Chronicle ID to see the stable spine (`shared`) and what became central later. The design and its time model are in [Chronicle time and space (繁中)](../design/RESEARCH_CHRONICLE_TIME_AND_SPACE.md).

Artifact preflight audits the names produced by the actual artifact payload builder (plus the store-generated manifest), rather than trusting a parallel declared list. It validates preparation only; persistence success is reported separately by the artifact locator/status.

### Session, Pipeline, And Scheduled Reuse

![Session and pipeline workflow](../images/session-pipeline-workflow.svg)

Use this path for `read_session`, `save_pipeline`, `list_pipelines`, `load_pipeline`, `delete_pipeline`, `get_pipeline_history`, `schedule_pipeline`, `unschedule_pipeline`, and `pipeline_screening`.

For systematic reviews, a PubMed search step with `retrieval: exhaustive` collects the complete PMID set through the E-utilities History Server (cap `max_records` ≤ 10000; larger counts are refused, not truncated) and the saved run persists it with PRISMA-S provenance: database/platform, saved and executed query, PubMed query translation, total/retrieved counts, filters, UTC time, server version and an immutable config snapshot. `unified_search` returns only a bounded preview. `get_pipeline_history` offers `view="run"`, `view="prisma_s"` (Markdown + CSV) and `view="records"` (paged full set); `prepare_export(pipeline_run=...)` exports the full set as RIS/CSV/CSL-JSON; a `block_analysis` step audits MeSH blocks and term contributions with bounded count-only queries; `pipeline_screening` records per-PMID decisions and reports PRISMA 2020 flow counts. Records first identified by an update run enter the screening queue automatically.

Local and service capabilities are intentionally different. A trusted local
caller may use workspace scope, `file:` pipeline sources, and the in-process
scheduler. An authenticated service caller can only read saved pipelines from
its tenant-derived store; process-wide workspace/file reads are blocked, and
the service Compose profile disables scheduling unless an operator supplies a
single external leader/lease.

The `snowball` template starts from `query`, with `seed_limit=5` (1–10) and
`limit=20` defaults, or from known papers in `pmids` (1–10): search → citing + references → union merge, including the
original search results. In custom DAGs, `related`, `citing`, and `references`
accept `inputs` plus `seed_limit`, mutually exclusive with `pmid`. They take the
first unique input PMIDs, spend one external-call budget per seed, then dedupe
the union, exclude seeds, and cap the action result at `limit`.

Scheduled `diff_mode=True` appends changes against the previous successful run:
up to 20 new articles and 20 removed PMIDs, or a first-run baseline. Partial/error
runs do not imply removals. With `notify=True`, the schedule retains last run ID
and new/removed counts; `list_pipelines` shows the new-article count and points to
`get_pipeline_history`. This is a local summary, not external push delivery;
disabling notification clears the old summary. See the [pipeline tutorial](PIPELINE_MODE_TUTORIAL.en.md).

History reads are fail-closed. A malformed persisted run record produces a
sanitized error; it is never skipped to produce a misleading partial or empty
history.

### Institutional Access

![Institutional access workflow](../images/institutional-access-workflow.svg)

Use this path for `configure_institutional_access`, `get_institutional_link`, `list_resolver_presets`, `test_institutional_access`, and `diagnose_institutional_access`. OpenURL is a browser handoff; direct DOI and EZproxy paths become agent-fetchable only when the environment is configured and access is permitted.

Resolver bases cannot contain query parameters or embedded credentials. For a
PMID input, diagnosis exposes the DOI-resolution state separately, preserving
the distinction between a confirmed missing DOI and a PubMed failure.

### Export And Local Notes

![Export and local notes workflow](../images/export-notes-workflow.svg)

Use this path for `prepare_export` and `save_literature_notes`. Citation exports are for reference managers; local notes are editable literature-review artifacts with machine-readable metadata.

`pmids="last"` uses the complete stored PMID selection within the 1,000-ID batch
limit; it does not silently keep only the first 100. To omit citation abstracts,
use `prepare_export(..., source="local", include_abstract=False)` with a local
format. Official payloads remain unmodified, so requesting abstract suppression
with `source="official"` returns an explicit error before fetching the export.

## Persistent Query Memory For Large Outputs

When session persistence is configured, `unified_search` and `get_fulltext`
write complete reusable outputs to artifacts and return a compact locator in
the tool response. Treat the response as an index card: it has enough counts,
warnings, and artifact hints for the agent to answer immediately, while the
complete evidence payload stays in retrievable files. Use the session facade for
remote clients, and set `PUBMED_ARTIFACT_INCLUDE_LOCAL_PATHS=true` only for
local MCP clients that should receive direct server paths:

```python
read_session(request={"action":"list_artifacts"})
read_session(request={"action":"artifact","locator":{"kind":"artifact_id","value":"..."}})
read_session(request={"action":"artifact","locator":{"kind":"artifact_uri","value":"artifact://..."}})
read_session(request={"action":"artifact","locator":{"kind":"artifact_uri","value":"artifact://..."},"artifact_file":"audit.json"})
read_session(request={"action":"artifact","locator":{"kind":"artifact_uri","value":"artifact://..."},"artifact_file":"results.json","offset":0,"max_chars":200000})
```

When session management is active, every `unified_search` invocation includes a
stable `search_run.run_id`: normal search, validation/planning failure, inline
pipeline, `saved:<name>`, and pipeline `dry_run=true`. The tenant-scoped
`search-run/v1` journal is written before provider I/O or a terminal validation
response and retains a credential-sanitized replay request, normalized plan,
per-source or per-pipeline-step attempts, safe failure details, compact result
references, warnings, and an artifact locator when applicable. Structured
responses attach the handoff and Markdown adds a compact run note.

Successful, zero-result, partial, planning/execution failure, and cancelled
invocations therefore leave inspectable state. A valid zero-result run has
journal status `completed` while `search_status.state` is `empty`; an unfinished
active run is changed to `interrupted` once its owning process has not updated it
for 15 minutes (a lease), so processes that share one data directory never
interrupt each other's live searches. A non-dry-
run saved pipeline additionally keeps its PipelineStore report/run history.
PipelineStore history and the invocation journal are complementary.

```python
read_session(request={"action":"search_runs"})
read_session(request={"action":"search_runs","status":"partial","limit":20})
read_session(request={"action":"search_run","run_id":"..."})
read_session(request={"action":"replay_search","run_id":"..."})
```

`replay_search` is intentionally read-only. It returns exact, credential-free
`unified_search` kwargs and `automatic_execution=false`; an agent must review
and explicitly call `unified_search` to run them. Pipeline replay includes its
inline or `saved:<name>` argument plus `dry_run` / `stop_at`. Pipeline text that
contains credentials is rejected as a failed run; use server environment
configuration for provider keys, tokens, cookies, and secrets. Because there is no public
cursor-resume input yet, opaque cursor/token provenance cannot resume a page in
place and replay begins a new bounded request.

If the terminal history commit cannot be recovered, the bounded handoff changes
to `status="history_unavailable"` with `history_available=false`, the intended
status, and a warning. Inspect/replay actions are omitted in that degraded state
because durable recovery cannot be promised.

`unified_search` artifacts use a research envelope. Start with `audit.json` to
check completeness warnings, then `query_strategy.json` for the exact query
plan, and `results.json` / `results.toon` for the full result list. This avoids
spending MCP response tokens on long article lists while still making the run
auditable and reproducible.

Artifact publication and session indexing are separate atomic boundaries. On
session reload, the store discovers only complete checksum-indexed manifests
that are missing from the session index and relinks a recovered search artifact
by `search_run_id`; a conservative same-query fallback exists for older
artifacts that predate that metadata.

`local_path` and `manifest_path` are paths on the MCP server host. `read_session`
redacts local paths by default unless `include_local_paths=true` is requested.
A `get_fulltext` artifact always holds the whole article. This is persistent query memory:
agents can reopen the exact saved search/fulltext output by artifact ID without
rerunning the external source call. Full-text artifacts can contain article body
text, so handle storage and sharing according to publisher, license, and
institutional access terms.

If a source fails but the search can continue, `unified_search` may return
`source_errors` in JSON or `Source warnings` in markdown. Semantic Scholar HTTP
429 warnings usually mean the workflow should set
`SEMANTIC_SCHOLAR_API_KEY`, retry later, or exclude the source. Other
`retryable: true` failures are transient; repeat the same call before changing
the query (see `search_status.retryable_sources` above).

## Local Wiki Note Export

![Export and local notes workflow](../images/export-notes-workflow.svg)

Use `save_literature_notes` when the user wants a guided, semi-structured file output after search. This is better than asking an agent to assemble a Markdown note with a generic write-file operation.

Default behavior:

```python
save_literature_notes(pmids="last")
```

The default `note_format` is `wiki`. It writes one `.md` file per article with:

- YAML frontmatter for title, PMID, DOI, PMCID, journal, year, citation key, aliases, and tags
- Foam-compatible wikilinks in the generated index note
- stable wiki/Foam link targets based on PMID, DOI, PMCID, or a fallback identifier; article titles stay as link labels and aliases
- a `wiki_validation` report showing emitted wikilinks and any unresolved targets
- triage fields for status, relevance, and decision
- summary, key findings, methods/population, limitations, and follow-up question sections
- source links to PubMed, DOI, and PMC when available
- by default, a collection-level `references.csl.json` sidecar when notes or index artifacts are created

When `unified_search` returns PMID-backed results, its next-tool suggestions include:

```python
save_literature_notes(pmids="last", note_format="wiki")
```

That gives agents a local LLM-wiki handoff without requiring them to invent filenames or wikilinks from the search response.

Supported note formats:

| Format | Link Style | Layout | Best For |
| --- | --- | --- | --- |
| `wiki` | `[[stable-id|title]]` | default guided literature note | Foam, Obsidian-style, and general wiki workflows |
| `foam` | `[[stable-id|title]]` | same compatible profile as `wiki` | existing Foam-specific users |
| `markdown` | `` `[title](../note.md)` `` | same guided sections | plain Markdown repositories |
| `medpaper` | `[[citation_key|title]]` | per-reference directory containing `<citation_key>.md` plus `metadata.json` | MedPaper-style or Zotero Keeper-compatible reference libraries |

Local-mode directory resolution:

1. `output_dir`, if provided
2. `PUBMED_NOTES_DIR`
3. `PUBMED_WORKSPACE_DIR/references` (falls back to `CLAUDE_PROJECT_DIR/references` when Claude Code launched the server)
4. `PUBMED_DATA_DIR/references`
5. `~/.pubmed-search-mcp/references`

Authenticated service callers do not participate in that host-path resolution.
They cannot supply `output_dir` or `template_file`; notes use a built-in format
and stay below the current principal's isolated `references/` directory.

## Good Markdown Note Shape

A good literature note should separate retrieved bibliographic data from human or agent interpretation:

```markdown
---
title: "Article title"
pmid: "12345678"
doi: "10.xxxx/example"
citation_key: "smith2024_12345678"
source: "PubMed"
note_format: "wiki"
tags: ["literature", "pubmed"]
aliases: ["smith2024_12345678", "Article title", "12345678", "Smith 2024"]
---

# Article title

## Metadata
- PMID: [12345678](https://pubmed.ncbi.nlm.nih.gov/12345678/)
- DOI: [10.xxxx/example](https://doi.org/10.xxxx/example)
- Journal: Journal name
- Year: 2024
- Authors: Smith J; Doe J

## Triage
- Status:
- Relevance:
- Decision:

## Summary
-

## Key Findings
-

## Methods And Population
-

## Limitations
-

## Follow Up Questions
-

## Citation
- Smith J; Doe J. Article title. Journal name. 2024. doi:10.xxxx/example
```

Keep retrieved metadata machine-readable in frontmatter and sidecars. Keep interpretation editable in body sections.

Exporting does not verify bibliographic identity or claim support. MedPaper notes use
`verified: false` and `trust_state: "unverified"`; abstract excerpts are labeled as
excerpts. `include_abstract=False` omits abstracts from new notes, templates, sidecars,
and CSL JSON. Existing files remain untouched unless `overwrite=True`. Each file is
published atomically; a failed batch may leave already completed files.


## Custom Templates

In trusted local mode, use `template_file` when a user has a house style:

```python
save_literature_notes(
    pmids="last",
    output_dir="./references",
    template_file="./reference-template.md"
)
```

Available placeholders include `{title}`, `{pmid}`, `{doi}`, `{pmc_id}`, `{journal}`, `{journal_abbrev}`, `{year}`, `{volume}`, `{issue}`, `{pages}`, `{authors}`, `{abstract}`, `{citation_key}`, `{reference_id}`, `{note_format}`, `{created}`, `{pubmed_url}`, `{doi_url}`, `{citation}`, `{keywords}`, `{mesh_terms}`, and `{csl_json}`.

For an authenticated service, choose one of the built-in note formats instead;
reading an arbitrary template from the server filesystem is rejected. The
response replaces every host path with a tenant-relative logical locator.

## Pipeline And Packaged Agent References

Pipeline tutorials live canonically in:

- `docs/guides/PIPELINE_MODE_TUTORIAL.en.md`
- `docs/guides/PIPELINE_MODE_TUTORIAL.md`

`scripts/build_docs_site.py` also syncs those tutorials into `.claude/skills/pipeline-persistence/references/` so external agent bundles and VSIX packages that do not ship `docs/site-content/` can still read them.
