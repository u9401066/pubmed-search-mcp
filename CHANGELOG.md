# Changelog

<!-- markdownlint-configure-file {"MD024": {"siblings_only": true}} -->
<!-- markdownlint-disable MD022 MD031 MD032 MD034 MD037 MD040 MD053 MD058 MD060 -->

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.0.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

## [0.27.0] - 2026-12-29

### Added

- PDFs are read in the default install, with `pypdfium2` in place of
  `pdfplumber`. Hyphenated words are joined, paragraphs and columns stay in
  order, and running heads are left out. The `pdf` extra is empty and stays
  only so that older install commands work.
- Supplementary files can be read: `pubmed-search fulltext PMC... --supplement
  [N|NAME|all]`, and `sections="supplement 2"` in `get_fulltext`. Word, Excel,
  csv, tsv, text and PDF files of articles in PMC's open-access files.
- `trials NCT... --outcomes` prints posted results by group, with denominators,
  units, spread and analyses; `--outcome REGEX` or `--outcome 2,5` picks some.
- `check-quotes` looks for the source of a quote given without a PMID and says
  whether it is there word for word, only similar, in a full text, or not found,
  and when not all records with its words were compared.
- [One list of every external service](docs/providers/EXTERNAL_SERVICES.md)
  with its purpose, addresses, keys and pace, and the order in which full text
  is looked for. Also as `pubmed-search sources` and the resource
  `pubmed://sources`. Tests fail when the code names an address that is not in
  it.
- A list of everything that any release since 0.5.17 offered, and of what was
  taken away with its replacement (`scripts/removed_features.yaml`). A test fails
  when a tool, parameter, value, command, option, column or setting disappears
  without an entry. Compared with 0.26.1, 0.27.0 takes nothing away.

### Changed

- Full text of PMC articles is read from NCBI first (PMC's open-access files,
  then E-utilities), with Europe PMC as the backup. The median of 66 articles
  was 1.9 s instead of 7.6 s, and 20 articles took 6.7 s instead of 11.6 s.
- `unified_search(fulltext="prefetch")` prepares the text from the same files, so
  that a later `get_fulltext` joins the download instead of starting another.
- Requests for article files of Europe PMC keep to its new limit (3 a second,
  80 a minute) across full text, prefetch and figures.
- NCBI's E-utilities are asked and read by our own small client instead of
  `biopython`. The records are the same: 22,805 PubMed records from 1781 to
  2026 and about 120 other replies were compared element by element. Reading
  takes half the processor time and memory, and nothing is written to
  `~/.config/biopython` any more.
- The local screening ranker and the study-design classifier use the standard
  library instead of `numpy`. On 12 replayed topics 95% recall is reached at the
  same record in 9, 4 records earlier in two and 62 later in one; the
  suggested stop is the same in all. Both policy versions are now `/2`.
- The default install is 56 MB instead of 119 MB.
- A detail that NCBI adds to an article or to another reply no longer makes the
  whole request fail; it is left out with a warning in the log. An unknown
  element that may hold results, such as a new kind of record or a new name for
  the list of links, is still an error, not a shorter or empty result.
- `get_fulltext` and `analyze_search_query` are marked as read-only, so that a
  client may run several at once. Tool descriptions fit within the 4,096
  characters that some clients show, and JSON replies have no indentation.
- `get_fulltext` works on long texts beside other requests, and no longer renders
  a very large text only to leave most of it out.
- On macOS before 13 the package installs without a PDF reader and says that
  PDFs were not read.
- Pushes test the modules that changed; the whole suite runs on every push of a
  version that is not released yet.
  CI starts only for pull requests that change shipped code.

### Fixed

- The Claude Code plugin starts its MCP server. Until 0.26.1 the manifest did
  not name it, so only the skills were loaded.
- Full text from NCBI has the authors' keywords and readable references where the
  source only tags the fields. Editors of a book are named as editors, not as
  authors of the chapter.
- Conflicts of interest, the role of the funder, author contributions and data
  availability are part of the back matter also in journals that keep them in the
  front of the article, such as JAMA and PLOS. A search for them used to find
  nothing.
- Formulas and symbols are read from MathML when the article has it, so that
  "≥" no longer appears as `\ge`.
- The heading row of a table is no longer lost when all its cells span two rows.
- When part of a long section does not fit into a reply, later parts that fit
  are still given in their order.
- When a supplementary file cannot be read, the error keeps the address where the
  file is, instead of cutting it as if it were a secret.
- Full text asked for by PMCID also gives the article's DOI.
- Examples of tool calls in the skills and guides that the server refused, and a
  wrong compound number, are corrected; a test now checks every example against
  the published parameters.
- A quote shortened with `[…]` or `(…)` is checked part by part, as with `...`.
- Requests for genes, compounds, variants and figures count toward the same NCBI
  budget as searches, so that together they stay within its limit.
- A request that NCBI does not answer ends after 40 seconds instead of holding
  back every later one.
- During an outage of NLM the local MeSH files stay at the current year instead
  of going back to the year before.
- For contributors: a commit that changes a tool no longer drops the unstaged edits
  of other files from the working tree. A hook staged a file of its own, which
  `pre-commit` could not reconcile.
- A browser check of PMC is reported with the address to open in a browser, not
  as a failure to repeat.

### Security

- XML replies that declare entities are refused, and the DTD a reply names is
  never loaded.
- `pillow`, whose locked versions had a known vulnerability without a fix, is no
  longer installed by any extra.

## [0.26.1] - 2026-12-28

A maintenance release from an audit of every dependency. What the tools return
is unchanged.

### Security

- Minimum versions exclude releases with known vulnerabilities: `mcp>=2.2`
  (five advisories, two of them about servers), `biopython>=1.87`
  (CVE-2025-68463) and `starlette>=1.3.1`.
- The lock file, from which the container image is built, has fixed versions of
  `mcp`, `pyjwt`, `httpx2`, `opentelemetry-api` and `certifi`; the image's
  packages have no known vulnerability on this date. Outside the image, the
  lock still holds Pillow versions without a fix, used by the optional `pdf`
  extra (12.3.0 on Python 3.10, 13.0.0 on later versions).

### Changed

- 14 direct runtime dependencies instead of 17. `fastapi` is replaced by
  `starlette` in the browser fetch broker and `anyio` by `asyncio`. `pywin32` and `typing-extensions` still come with
  `mcp`. `uvicorn`, which was used but not declared, is declared.
- The browser fetch broker no longer serves `/docs` and `/openapi.json`, and
  `/health` also answers HEAD.
- `scripts/run_security_scan.ps1` uses `uv audit` instead of `safety`, and
  `scripts/test-copilot-mcp.py` uses `httpx` instead of `requests`.

### Removed

- The `scripts` extra (`requests`), and the unused development packages
  `mutmut`, `safety` and `types-requests`.

### Documentation

- The screening of 2,074 records was repeated with a shell in every arm
  ([report](docs/reports/screening_shell_2026-12-28.md)). Guided use of the
  ledger is no longer detectably better (F2 +0.031, 95% interval -0.026 to
  +0.088), so large screenings are not cited as evidence that the plugin
  amplifies an agent with a shell. README, roadmap and manuscript say so.

## [0.26.0] - 2026-12-27

Two arms, with and without the plugin, did 39 new benchmark tasks
([report](docs/reports/noninferiority_duel_2026-12-27.md)). The plugin arm was
not worse; its lower cost cannot be credited to our tools. The deductions the
agent made were reproduced on other records first; most are handled here, and
the report names those that are not.

### Added

- **`trials --adverse`** gives the posted adverse events of given trials by arm,
  and **`--event REGEX`** the matching terms. What the registry does not state
  stays empty and is not 0; trials without posted results are named.
- **`--screened IDS/FILE`** on `search`, `citing`, `refs` and `similar` leaves
  out records already read, before the limit, and says how many.
- **`expand`** takes `--match`, `--type` and `--untagged`.
- **`substances`**, a column with registry number and MeSH ID, also in
  `fetch_article_details`.
- **`mesh`** has `mapped_to` (the headings of a supplementary concept) and
  `pharmacological_actions`. An installed vocabulary gets them with
  `pubmed-search-mcp-mesh update` or the next automatic check.
- **`fields NAME`** explains one column.
- **`check-refs`** reads an entry that is only a PMID.
- **`shared --edges`** has a column `listed_by`, the source of each link, and
  refuses options that do not apply.

### Changed

- **`type`** marks more analyses that call themselves secondary, post hoc,
  subgroup or pooled, and marks those PubMed has not tagged yet as
  `secondary_analysis?`. A registration number alone is no sign of a trial.
- **`mesh`** leaves out entry terms that only reorder the words of another one;
  `--fields entry_terms` gives all.
- **`fulltext -o`** prints one line for each saved article, with the number of
  images, in place of separate summary lines, and at most one line on stderr that
  names the options that apply. Scripts that read the old
  `ID<TAB>N characters<TAB>SOURCE` lines need a change.
- **Links behind a proxy** that opens no unnamed hosts are given up sooner: an
  article without text takes about 6 seconds and not 15.
- **`shared`** names versions of one Cochrane review whatever their titles.
- **Help and server instructions** name first what saves work.

### Fixed

- **A browser check of PMC** was reported as a refusal by the publisher. It is now
  a temporary failure with the address of the page, in `fulltext`,
  `get_fulltext` and for figure addresses.
- **One failed link request** no longer ends `refs`, `citing`, `shared` or
  `expand`: it is tried again. When ELink stays down, `refs` and `citing` still
  write the links of PubMed and iCite and say what is missing.
- **Descriptions and notes of trials** no longer have the backslashes of the
  registry's API (`HbA1c \<6.5%`).
- **`similar`** no longer says that its records are listed by PubMed only.
- **`citing`** names a paper that iCite lists as citing itself and that is left
  out.
- **Standard input** given for two options was read once and the second taken as
  empty; it is now refused.

### Removed

- **Figure addresses made up from file names** in `get_article_figures`, with the
  field `image_url_unverified`: they did not open.

## [0.25.0] - 2026-12-26

The changes come from the last batch of gate 2 of the non-inferiority benchmark
([report](docs/reports/noninferiority_gate2c_2026-12-26.md)): every deduction an
agent made was reproduced on other articles first.

### Added

- **`fulltext --skip NAME`** (repeatable, or several names with commas) leaves
  sections out and prints the rest; it also takes `references` and
  `'back matter'`. Names that left nothing out and tables that went with a
  section are named at the end.
- **`fulltext --table WORDS`** picks the tables whose caption or heading has the
  words and names them; `--toc` has a last column `caption`.
- **Columns on request:** `grants`, `notice_titles` and `mesh_full` (subheadings,
  `*` before a major topic) for records, also in `fetch_article_details`;
  `primary_outcome_descriptions` and `secondary_outcome_descriptions` for
  `trials`. `--fields all` writes them last.
- **`count --compare A B`** can be repeated for several pairs in one run.
- **ClinVar records** have `rsid` and `cdna_change`. For a bare rs number,
  records with another dbSNP number are left out and counted; one that names the
  number as an alias stays.
- **`trials --papers`** names the Europe PMC query that also searches full texts
  when a trial has no paper, and the line for DOIs without a PubMed record names
  Crossref.

### Changed

- **The PMC page of a single requested article** is read without `NCBI_EMAIL`
  too: the request then names this software, its version and its public
  repository. Limits, budgets, `PUBMED_FULLTEXT_PMC_HTML=false` and the back-off
  after a refusal are unchanged, and lists of articles still do not use it.
- **`fulltext` of several articles** asks once more after a temporary failure
  and names what is still missing for that reason apart from what is not
  available. An article without text gets one short line; what several share
  stands once at the end. `--images` names the articles whose image addresses
  were not found.
- **`fulltext --section abstract`** reads the abstracts from PubMed at once.
- **The heading of a saved article** says `integrity in PubMed: none_found`, so a
  text search for "retraction" finds only articles with a notice.
- **`count --file`** refuses a query that is the name of a line of the file, and
  a day given to `--since` or `--until` is answered with the query for it.

### Fixed

- **Another article's text, title or links:** Europe PMC adds DOIs to older
  records that have none in PubMed, and 38 of 67 we checked belong to another
  article. Such a DOI is used only when PubMed's or the article's own PMC record names
  it, or Crossref's record fits by title, volume, year and author. When that cannot be
  checked, the reply says so.
- **`check-refs` and `verify_reference_list`:** a cited abbreviation that is the
  name of another journal (`Pharm Res` for `Pharmacol Res`) was passed as OK; a
  journal volume was called unknown when only the article number was; study
  groups cited by acronym, `[RETRACTED]` before a title and "published online
  April 12" were reported as errors. The place of an erratum cited instead of the
  paper's is named. An invented author placed directly behind a study group
  (`RECOVERY Collaborative Group, Kowalski HB`) was not compared with the record.
- **The newest version of a Cochrane review** is found by its number, because
  PubMed's links miss some versions and tie others to another review. Without an
  answer the text says that there may be a later one.
- **Figures printed as a group of images** lost their number and caption.
- **Ranges in tables** that the publisher tagged as references, `20 [15-25]`, were
  printed as a list of citations.
- **A `*` that PubMed ignored** because fewer than four characters stand before
  it is named, with the word it searched instead.
- **`registry`** no longer prints scraps such as `NCTID to re` from PubMed's list.

## [0.24.0] - 2026-12-26

The changes come from the second batch of gate 2 of the non-inferiority
benchmark ([report](docs/reports/noninferiority_gate2b_2026-12-26.md)): what
slowed or misled an agent was read from its transcripts and reproduced on other
articles first.

### Added

- **`--format text`** for `search`, `fetch`, `citing`, `refs`, `similar`,
  `shared` and `expand` prints records to be read: one line with PMID, year,
  journal, type, first author and integrity, then the title and the whole
  abstract by section. An abstract that PubMed has only in another form or
  language is named as such.
- **Columns on request:** `author_details` (every author with affiliations and
  ORCID iD), `orcids`, `received`, `accepted`, `first_author` and
  `last_author`; `fetch_article_details` takes the first four too. `--fields
  all` writes them last, so the other columns keep their places.
- **`fulltext --grep --fields +cites`** gives the references that the source
  links in a passage as `NUMBER:PMID`, with the numbers of a range, and for
  Cochrane reviews as `STUDY:PMID` with every report of the study. Links printed
  behind the full stop belong to the sentence before it.
- **`trials`** has the columns `acronym` and `org_study_id`.
- **`mesh`** fills `year_introduced` and has `previous_indexing` and
  `all_narrower` on request. The local MeSH store has a new layout: an older one
  still answers without these values and is rebuilt at the next check, or by
  `pubmed-search-mcp-mesh update`.
- **Citations that cannot be right in time** are named: the cited record is more
  than a year newer than the citing paper, mostly another version of the work.
- **Errata that PubMed links by text only** are found by `check-refs` and
  `verify_reference_list`, when their title repeats that of the paper. This
  costs one search per 50 references without a notice, and at most 15 seconds.
  `fetch`, `check-quotes` and `evidence_check` do not look for them, and say so.
- **`refs`, `shared` and `get_article_references`** name records that have the
  DOI of a reference but match neither its first author nor its title. They are
  not counted, because such a DOI is often wrong.

### Changed

- **Full-text tables are complete Markdown:** every row stands between pipes,
  with `|---|` below the heading rows at the top of a table that the source
  marks. JSONL, TSV, `--grep` and `get_fulltext` keep their form.
- **`search --file`** keeps the number written before a line in the column
  `query`; a line without one still has its text there.
- **Search terms and files given twice** are no longer dropped silently. Records
  must match every `--grep`; in a full text a passage that matches any of them is
  printed, with the number for each. `--included` and `--screened` add up. `--file`,
  `--match`, `--compare`, `--condition`, `--intervention`, `--term` and
  `--sponsor` refuse a second value; of any other option the last one counts.
- **An unknown column** is refused with the closest names.
- **The closing line** counts preprints without a linked journal version, which
  can be published all the same, and in `check-refs` the references that have a
  newer version, and those to fix that also have an erratum.
- **Notices:** a correction that is quoted in part is followed by where to read
  all of it; supplementary files are named with their own address when the PMC
  Open Access files have them.
- **The help** shows how to read many articles in one run and how to leave out
  introduction and references.

### Fixed

- **Right references called wrong** by `check-refs` and
  `verify_reference_list`: a preprint compared with its journal article; the year
  of online publication when only Crossref has it; the issue or the year cited as
  the volume of a Cochrane review; "(Review)" behind its title; a volume that
  PubMed does not have, reported as a wrong issue.
- **A "newer version" that was itself outdated:** versions are followed to the
  last one, at most ten steps. Versions of a review that the reference does not
  tell apart are named instead of choosing one. A version whose own record could
  not be read is marked `not looked up: there may be a later one`.
- **A cited preprint that Crossref marks as retracted** is `RETRACTED`, also when
  PubMed has a journal article of that title. Preprints on SSRN, Preprints.org,
  ChemRxiv, PsyArXiv, Authorea, Qeios and JMIR are compared with their own
  Crossref record. A notice about the journal article of a cited preprint names
  that article, and one about another article does not decide the verdict.
- **`verify_reference_list`** names every source that did not answer. Before, a
  failed source was left out of its Markdown reply.
- **A command that ends incomplete** no longer waits for a request that hangs.
- **Query warnings:** a tag behind parentheses, `(a OR b)[tiab]`, was called
  unknown; the note now says what PubMed did. A distance that PubMed ignored and
  the wildcards `?`, `#` and `$` are named.
- **Author names with initials that PubMed does not know** are searched whole
  under every author and investigator tag, and a query is no longer rewritten
  when PubMed did search the word. With a written-out first name (`Surname Karl
  M`) the query stays as typed, and the warning says that PubMed left the surname
  out and what to write.
- **Raised citation numbers ran into the text** (`ASAS4014-19`) when one link had
  several; they now stand in brackets. Exponents and units are unchanged.
- **`--grep` in tables** no longer lists column headings beside a row that has
  more or fewer cells than there are headings.
- **`trials --papers --fields`** refused `nct`, `pmid` and `link`.
- **The benchmark grader** compared lists inside a cell in order.

## [0.23.0] - 2026-12-26

The changes come from the deductions an agent gave in the first batch of gate 2
of the non-inferiority benchmark
([report](docs/reports/noninferiority_gate2a_2026-12-25.md)), each reproduced on
real records first.

### Added

- **Table rows that can be read alone.** `pubmed-search fulltext --grep` and
  `get_fulltext(find=...)` give a matching table row with its column headings
  (new last column `columns`, which says so when the source marks no heading
  row) and its place in the table, as far as the source shows it.
- **`fulltext --images -o DIR`** saves the images of the figures beside the
  text, from the PMC Open Access files and the PMC image server only, up to 20
  MB per file and 60 MB per article. An image that stands in the text without
  a figure around it, as in many corrections, is listed as `Image FILE`.
- **What a full text lacks is named:** supplementary files, which are not
  read; a source without figures; tables that the text links to and the source
  keeps under another heading than the results asked for.
- **`get_fulltext` reports retractions, concerns and corrections** that PubMed
  links to the article.
- **`shared --merge PMID,PMID`** counts references that you know to be one
  work once. Likely pairs by the same leading authors are named on stderr.
- **`check-refs`** has a column `number` with the number the list itself gives
  an entry, names entries that match the same record, and reports progress on
  long lists. `verify_reference_list` shows the same numbers and repeats.
- **Columns `epub_date`, `issue_date` and `refers_to`** (the article a
  comment, erratum or retraction notice is about) for every command that
  writes records, and in `fetch_article_details`.
- **Trial numbers from title or abstract** are in `registry` with a `?`,
  because they can belong to another trial. `trials` accepts them, and has new
  columns `keywords` and `submitted_date`.
- **`count --since/--until`** limits every line of a strategy file. With
  `--seeds`, a line that only joins others with AND and NOT names which of
  them lose each missed study.
- **Progress and time limits.** Long commands say after 15 s how far the
  reading is. A time limit (`timeout`, SIGTERM) still writes every row known
  by then, with exit code 3, also through `uvx`.
- **`expand --fields +listed_by`** names the source of the citations.

### Changed

- **Corrections say what they corrected.** A corrected or retracted article is
  shown with what its notice says, or with where to read it. A table or figure
  that a notice prints twice quotes the words put right before it, so that the
  old and the new version can be told apart.
- **`fulltext -o DIR/`** creates the directory and writes one file per
  article; so does a new name without extension when several articles are
  written as text.
- **A raised letter stands in brackets** (`ALT (IU/L)[b]`) when it marks a
  note of its table or a linked note; other raised letters read as before
  (`H-2Kb`).
- **Without a readable full text** the message starts with the page of the
  article to open. Links that other sources give are marked as not checked,
  and other versions are named as such.
- **The year of online publication and a missing subtitle** are accepted by
  `check-refs` and `verify_reference_list` when no other record fits as well;
  the row says so. When several records fit equally well, the reference is
  `UNSURE` and all are named.
- **`citing` and `refs` read many papers together:** the links of 200 papers
  take about 15 s instead of 100 s. `refs` keeps the order of the PubMed
  record.
- **Records are read 500 at a time**, up to three requests at once, within
  NCBI's rate limit.
- **`--grep` finds a number however it is printed:** `12579` also matches
  12,579 and 12 579, and `0.65` matches 0·65.
- **Fewer repeated notes:** an issue that several lines of a query file share
  is said once, and more than five flagged records are counted when the file
  marks them.

### Fixed

- **A long comma-separated list of identifiers** in one argument (about 30
  PMIDs or more) stopped with "a source failed (OSError)".
- **An author whose surname PubMed does not know** was searched by the
  initials alone and returned unrelated records; the whole name is now
  searched, in the command and in the MCP search.
- **Reference lists were missing cited books and chapters**, and new papers
  lacked many references. `refs`, `shared`, `expand`, `get_article_references`
  and the ledger's `expand` now also read the list in the PubMed record,
  including references given only by DOI.
- **Doubtful citations are marked.** Citations that only NCBI's ELink has, and
  that are not found in the PubMed record of the citing paper, are often wrong
  matches; `listed_by` is `elink` and stderr names them.
- **`citing` of a book or chapter** says that citations of those are recorded
  only in part.
- **`#` inside a word** (`VSL#3`) or inside quotes was read as a reference to
  a strategy line. The MCP search refuses `AND#2`, which PubMed searched as
  the word 2.
- **References matched to the wrong record:** a guideline published in several
  journals, a paper that comes out every year, and a title shared with other
  authors are matched to the cited journal, year and author.
- **Forms of citing** that were read as part of the title or DOI: `[J]`,
  `[Internet]`, `[cited ...]`, access dates and `/full` behind a DOI. Chapters
  in the Frontiers style and registration numbers broken by blanks or commas
  are read.
- **One failed PubMed request** no longer loses the retraction status of an
  article.

## [0.22.0] - 2026-12-25

The changes come from the deductions an agent gave in the first gate of the
non-inferiority benchmark
([report](docs/reports/noninferiority_gate1_2026-12-25.md)), each reproduced on
real records first.

### Added

- **Many articles or one sentence with `get_fulltext`.** `source` accepts a list
  of up to 10 articles, and `find` returns only the sentences, table rows and
  references that contain a text, with their place. `pubmed-search fulltext
  ID... -o DIR` writes one file per article.
- **The address of each image** stands below its figure caption, or a note that
  none was found or that the lookup did not finish.
- **`pubmed-search search --file`** runs one query per line into one table with
  the columns `query` and `hits`. A query that finds nothing keeps its row.
- **`--grep REGEX`** for `search` and `fetch` keeps the records with a match in
  title, abstract, MeSH, publication type or keyword, shows the text in `match`
  and says how many were left out.
- **A search without hits is taken apart**, in the command and in
  `unified_search` (`no_hits`): the hits of each part, and the part that has no
  record in common with the others.
- **Tags PubMed reads otherwise are named**: a field tag that covers only the
  last words before it, and a MeSH clause it cannot read (`&` in a subheading,
  or two subheadings on one heading).
- `search --date issue` filters by the year of the issue. New columns: `crdt`
  (the day a record entered PubMed), `edat` and `notice_dates`, also in
  `fetch_article_details`. `pubmed-search fields` explains every column, and
  `-q` leaves out everything but data and problems.
- `count --compare A B` counts what two lines share and what each has alone;
  `count --seeds` names the fewest lines that find all seeds; `count --fields`.
- **References in their original language** are found by that title, where
  PubMed has it. **Book chapters** are recognised, matched under the name of
  their series, and their book is checked in Crossref. A book no source confirms
  is listed as not checked.
- A reference that is not found lists the closest PubMed records.
  `check-refs --fields` chooses the columns. Notices say since when PubMed has
  them.
- **`expand --min-links K`** lists every record linked by citation to at least K
  of the given papers, in either direction; `links` and `linked_to` say to how
  many and which. `--screened` is optional, `--no-similar` leaves out similar
  articles.
- `shared` shows which paper cites which version of a merged work (`versions`),
  what the merge rests on (`merged_on`), and look-alikes that count apart with
  the reason (`near_identical`). `get_article_references` reports the same.
- **`trials`** has arms, masking, date types, registration date, countries and
  more with `--fields`, and accepts numbers of 17 other registries, among them
  jRCT, UMIN, ISRCTN, ANZCTR, ChiCTR, EudraCT, CTIS and the Dutch ones. With
  `--papers` it finds the papers that carry the number; the foreign record
  itself is not read.

### Changed

- **Fixed public hosts are read through an outbound proxy by default.** PMC
  article pages, the PMC Open Access files, Crossref, DOAJ, Zenodo and NCBI
  E-utilities are on an exact list, over HTTPS only, and redirects elsewhere are
  still checked. Publisher and repository hosts still need
  `PUBMED_TRUST_OUTBOUND_PROXY`, which stays off.
- **An article without readable text is answered in a few lines**: the main
  reasons, the best links and the abstract marked "Abstract only". JSON keeps
  every source's answer. `pubmed-search fulltext` prints the abstract and still
  exits with 3.
- A record PubMed tags as a trial that says it is a protocol or a secondary
  analysis is typed `rct|protocol?` or `rct|secondary_analysis?`
  (`trial|protocol?` in `fetch_article_details`).
- `marks` shows PubMed's citation for a notice without a PMID.
- `trials`: `result_pmids` also has the papers in PubMed that carry the number,
  are typed as a trial and are no protocol, design paper or secondary analysis.
  `result_sources` says who names a paper and what speaks against it.
  `--papers` leaves out background references and counts them (`--background`
  lists them).
- `shared` shows a merged work by the version most of the given papers cite.
- In `unified_search`, `pubmed_query` holds only the query that ran; how PubMed
  read it is in the new field `pubmed_reading`.
- The `check-refs` table shows only how each reference starts; JSON Lines has
  the whole text. Up to 100 citations share one PubMed request.
- The summary of `-o` has one line of types and one line `PubMed [pt] count`.
  Scripts that read the former `type` and `PubMed tag` lines need a change.
- Instructions, skills and guides call the command with `uvx -q`, so that
  installation messages do not mix with the data.

### Fixed

- **Tables made of several panels** were printed with only the first one. If
  rows or cells of the source are missing from the text, the output names the
  table and the command exits with 3.
- **Boxes, section footnotes, and equations or cells that exist only as images**
  were dropped without a word.
- **A placeholder is no longer called full text.** A PMC record that only says
  its text is in the PDF, or shows pictures of its pages, gives the abstract, the
  reference list and exit code 3.
- **Records that hold several articles** (meeting abstracts, letters, report
  chapters) are read whole, each part below its title; before, no text was found
  or it came from a PDF page that also holds other studies.
- `get_article_figures` could time out after 60 seconds with nothing; it asks
  the next source after 3 seconds and names what it did not wait for. It no
  longer reports 0 figures for an article it could not read.
- `find` and `--grep` match words written with typographic hyphens, dashes,
  quotes, ligatures or a micro sign, in full texts and in records.
- A match in a table footnote prints its sentence, not the whole footnote.
- When the paper on the cited page has another title, the paper with exactly the
  cited title is reported, with the page as the error. A reference with a wrong
  journal is found by year, volume and first page. A study-group name at the end
  of a title is no longer a wrong title.
- A Crossref work with another first author, first page, year or book is no
  longer presented as the cited one.
- Tagged terms were reported as untagged words that PubMed expanded. Lists of
  terms PubMed did not find and of PMIDs in messages were cut without a way to
  see the rest.
- `trials` missed papers that write the number with a blank or other text
  between registry and digits (`NCT 01920867`, `ISRCTN, number 01027104`).
- An article asked for by PMID or DOI was said to have no readable full text
  while Europe PMC's record lacked its PMCID. NCBI is now asked for it, also for
  figures. `no copy at pmc` is said only when PubMed's record names no PMCID, an
  article under embargo is named with the date PMC will show it, and PMC's notice
  that a preprint's licence allows no copy there is not taken for its text.
- The volume of *Lecture Notes in Computer Science* and a number in the title of a
  book (`COVID-19`) are no longer compared with the volume PubMed has for the
  record.
- `expand`, also in the evidence ledger, reads PubMed's citation links for every
  seed, not only for those without references in NIH iCite. `shared` names every
  paper whose reference list is missing or comes from one source only.
- `pubmed-search-mcp --help` and `--version` started the server; they now print
  and exit.

## [0.21.0] - 2026-12-25

### Changed

- **A session starts with less text.** Clients resend the server instructions
  with every request. In the full profile they shrink from 24,257 to 1,896
  characters, in the core profile from 2,219 to 1,887. Claude Code cuts
  instructions at 4,096 characters, so it never showed most of the old text.
  The new text leads with the choice an agent has to make: the `pubmed-search`
  line that replaces a script over a whole result set, many identifiers or
  citation links, or the tool that answers one question.
- **The long guide is a resource.** `pubmed://guide` holds the former
  instructions, read only on demand. `scripts/count_mcp_tools.py` keeps its
  tool list current in `agent_guide.py`.
- **Shorter skill descriptions.** The descriptions of the 13 plugin skills,
  also sent in every session, shrink from 3,247 to 1,637 bytes and keep trigger
  words in both languages. The skills for quick search, systematic search,
  paper exploration, full text and the tool reference open with the command
  line for their task.
- The skills in the plugin pin the command to the plugin's version, so uvx
  reuses the environment the server runs in.
- **An unreleased server names its own command.** A stdio server installed from
  a checkout, a local file or git names the path of its own `pubmed-search` in
  the instructions, because the published version may lack its subcommands. The
  skills of a plugin built with `--dev-output` run the command from the checkout.

- **An article nobody hands out is refused within about 15 seconds**, in
  `pubmed-search fulltext` and `get_fulltext`; it took up to a minute. Europe
  PMC's own record now ends the wait for a text it does not serve, slow sources
  overlap instead of adding up, and one host is asked one thing at a time. The
  reply names what was not waited for (`unanswered_hosts` and `waited_seconds`
  in the JSON of `get_fulltext`), apart from what failed and from what has no
  copy. What may still use the whole deadline: an article that Europe PMC lists
  as open access, a PDF that is arriving, and a PDF that a source lists as open,
  unless its host stays silent for 30 seconds. A slower page or a link of
  unknown access is no longer waited for.
- A slow PDF is read in one request instead of being cut off after 30 seconds
  and asked for again from the beginning.
- Text without sections or tables, such as a publisher page, is used only when
  no structured copy of the article is still being read.
- `trials` and the other ClinicalTrials.gov lookups, the MCP tools included,
  leave 1.2 seconds between requests to the registry, which refuses faster
  readers after ten pages.
- **Titles print super- and subscripts as PubMed's page does**, like abstracts:
  `CD14+FCN1hi`, not `CD14(+)FCN1(hi)`. Where two numbers would run together a
  mark stays (`10^5`, `IL-12_70`).
- **Books are named as books.** The journal column reads `book: TITLE` for a
  chapter and `book` for a whole book. Citation exports keep the book title.
- A record typed "Expression of Concern" is the notice, not the article it is
  about, and reads `notice_record`.
- The **Integrity** line of the MCP detail output names every mark of a record,
  not only the most serious one.
- Records cached by an earlier version are read from PubMed again, because the
  new rows hold other titles.

### Added

- **`pubmed-search trials`.** Searches ClinicalTrials.gov by condition,
  intervention, sponsor, status, allocation, phase, posted results and dates,
  with the registry's total and every page (`--all`), or reads given NCT
  numbers. `result_pmids` holds only references the sponsor entered as results
  that are not older than the trial; the others are in `doubtful_pmids`.
- **`trials --papers`.** One row per trial and paper, with every source of the
  link and the role the paper itself states (protocol, secondary analysis,
  trial report and others). No paper is called the primary report.
- **`pubmed-search fulltext --table 1,3` or `--table all`.** Several tables of
  an article in one read. In TSV each line then starts with the label of its
  table, and in jsonl every row has a `table` key. Numbers the article lacks are
  named once, beside the tables it has. Text from a PDF is said to have no table
  structure instead of no tables.
- **`pubmed-search mesh`.** The MeSH heading of a term with its search clause,
  entry terms, tree numbers and neighbours, or candidates when only part of the
  term matches. Uses the installed vocabulary, or NCBI's MeSH database when
  there is none.
- **`marks`, every integrity mark of a record** with the PMID behind it, as an
  optional column (`--fields +marks`), a field of `fetch_article_details` and
  in the JSON `integrity` block. A replacement or another version has its own
  word (`replaced_by`, `republished_from`), and a notice names the article's new
  version (`republished_article`). `-h` and the guide explain every
  word of `integrity` and their order.
- `pubmed-search count` names the right heading, or the closest ones, when a
  MeSH clause does not exist.
- **`pubmed-search citing/refs/similar --match QUERY`** keeps the linked records
  that a PubMed query also finds, also in the count of untagged records, and
  refuses an empty query. `listed_by` says whether PubMed, NIH
  iCite or both list the citation.
- **`notices`**, an optional column that cites every notice of a record, also
  one without a PMID; **`primary_outcomes` and `secondary_outcomes`** of a
  registration; **`shared --by-pmid`**, which counts each version of a work on
  its own.
- **The optional extra `pubmed-search-mcp[pdf]`** adds a PDF reader. The standard
  installation has none, and said "no text in the PDF" about every PDF. Now a
  missing reader, a PDF without text, a damaged one and one that takes too long
  are told apart, in the command, in `get_fulltext` (`no_pdf_reader`,
  `pdf_without_text`) and in `register_fulltext`. PyMuPDF is used when it is
  installed. A PDF is read in a process of its own with limits on time and
  memory, column by column, and its text stays labelled as extracted.
- **`PUBMED_TRUST_OUTBOUND_PROXY`**, off by default. Behind a forward proxy the
  server could read no publisher page or PDF, because it connects only to the
  address it has checked. The setting lets the proxy resolve the name; URLs and
  addresses are still checked first, and a host in `NO_PROXY`, in any spelling the
  HTTP client accepts, is still reached at the checked address. `fulltext` says
  when this is the reason.
- A test fails when the instructions of either profile or the skill
  descriptions exceed their limit, or name a tool the profile does not publish
  or a subcommand or option that does not exist, or leave out a subcommand.

### Fixed

- **A publisher page counts as the article only when it shows the article.** A page
  with only the abstract was counted as read and searched for words of the
  article. It is now named as such (`abstract_page_only`), with its link; the PDFs
  are still tried, and without any text the command ends with exit code 3. The
  abstract is recognized without a heading too, from the metadata of the page, and
  addresses of authors do not count as text. A short letter with its references is
  read, also when the page cuts its title short, and from 1,000 characters on when
  it opens with "To the Editor" or the like. A page that may or may not be
  complete is named `publisher_page_undecided`, not an abstract, unless it has
  little text and offers the article for sale.
  The source of a page that is read is called `Publisher page`.
- The notes at the foot of a table stand below its data, also where the source
  stores them first, and tables labelled in Chinese or Japanese (`表1`) keep that
  label and can be asked for by it or as `Table 1`.
- **A PDF found on a page must be the article.** Of the PDFs a page links to, the
  first was taken: a certificate, a cited report or the instructions for authors.
  Unless the page itself names the PDF of its article, the text must have the DOI
  or the title. A preview PDF, which has fewer pages than the article, is refused
  and named as such (`pdf_preview`); the word "preview" in its address is no proof.
- An open copy that Unpaywall knows only by its address, not as a PDF, is tried
  too; it was reported as no copy.
- **An untagged quoted phrase that PubMed does not index is no longer said to
  match nothing** when PubMed searched its words separately. Hits then need not
  contain the phrase, and stderr says that. A single code or name, and a phrase
  of unknown words, did match nothing, also when another clause of the query has
  one of the words.
- **Reference checking compares the authors after the first.** A cited name that
  is not among the authors of the PubMed record is a wrong field (`authors`),
  also before "et al.". Other spellings, double surnames, study groups and
  left-out authors are accepted; another order is only mentioned; "other
  authors" is listed as not checked where PubMed's own list is shortened. The
  surname decides: initials that fit no author with that surname are mentioned
  (`initials differ: Chen QK (PubMed Chen L)`), and the row stays OK. Records
  cached by an earlier version are read again for this.
- **`check-refs` names wrong fields beside a notice.** The verdict of a
  retracted or corrected paper hid that its year or pages were also wrong; the
  new `wrong_fields` column lists them.
- **A quote may not begin or end inside a word.** "significant change" was found in
  "a nonsignificant change" and passed as verbatim, in `check-quotes`,
  `evidence_check` and the evidence ledger. It now fails, also for
  "non-significant", and the reply names the whole word. The label of a section
  that PubMed prints against the next word ("BackgroundThe", "METHODSCT scans") is
  no part of it: a quote may begin after it.
- **The words before a colon in a quote are checked.** Any words before the first
  colon counted as a section label and were ignored, so "Aspirin for migraine: a
  systematic review" passed for a review of another subject. Now only a real label
  ("RESULTS:", "Main Outcomes and Measures:") is ignored.
- **A quote may not cut a number that is printed with a space, a comma or a raised
  point.** "more than 100" was found in "more than 100 000 deaths", "75" in "75,0",
  "3" in "3·5" and "5 kg" in "−5 kg". These quotes now fail and the reply names the
  whole number, also for a minus sign after an abbreviation in brackets
  ("(MD) -2.3"), a minus sign with a space after it ("MD = - 0.24"), before a bare
  decimal point ("r = -.29") or before a currency ("-$62"), and an amount against its
  currency ("ZAR13 548"). `0.7` and `0·7` count as the same number. A dash between two
  numbers is a range ("20 - 30"). Every other dash before a number counts as its
  sign, so a quote that begins right after the dash of "nurses - 30% of the staff" fails
  too, until the dash is added. A minus sign after two dashes in a row ("-0.2--0.1") can
  still be left out without notice.
- A quote that fails is shown with the closest passage of the record, or with the
  part of it that is there and the part that is not. A sentence from another place
  in the record counts as there. The parts around an ellipsis are judged one by one.
- `notices` no longer says that PubMed names no notice beside one that PubMed
  names without a PMID.
- `fulltext --grep` no longer mixes matches from the reference list into the
  text; they are counted on stderr. Reading one part names the article, source
  and licence, and a missing table no longer counts the article as unread.
- The type counts after `-o` appear only when types were written, and come with
  the number of records that carry PubMed's own tag.
- Book chapters have their page range.
- `--fields` accepts singular and plural names (`author`, `types`).
- **Quotes match in every spelling of a superscript or subscript**: `CD8+`,
  `CD8(+)`, `CD8^+`, `CD8^{+}`, markup and Unicode, in `check-quotes`,
  `evidence_check` and the evidence ledger. A quote with `105` for `10^5` fails
  and the reason says so; a quote may no longer cut a number short.
- **`notice_pmid` no longer lists the replacement article** of a retracted and
  republished paper as its retraction notice.
- **A retraction notice is not called retracted** because PubMed links it to the
  republished article. Notices of retraction and replacement that PubMed files
  as plain articles are recognized by that link and their title. The withdrawn
  article's own record stays `retracted`, and a corrected article published
  again is `updated`, not a notice, when PubMed also types it as an erratum.
- **A reference without its number no longer disappears.** In a numbered list,
  and after its last number, `check-refs` and `verify_reference_list` joined it
  to the entry before and answered for that one only. It is now an entry of its
  own, also a report, a web page or a paper without volume and pages. An entry
  that still seems to hold two references is never correct, whatever stands
  between them, also when the second one has no year ("Submitted.").
- **More wrong references are found.** Words added in front of the real title
  ("Erratum:", "No benefit.") and a lost decimal point (25 mg for 2.5 mg) are
  title errors. A retracted paper cited with another title or author names these
  fields in `wrong_fields`.
- **Fewer correct references are called wrong.** `33 Suppl 1` is read once, not
  as "Suppl 1 Suppl 1"; italic and bold marks (`*63*`, `**336**`, `<i>`) are not
  read as part of a journal or volume; a year after the pages (IEEE style) is
  the year. What follows the pages is left out in every style: "Accessed March 3,
  2023", "[Google Scholar] [CrossRef]", "Article CAS PubMed", "Epub ...",
  "eCollection ...", "Review.", "Chinese.", "Comment in ...", "Erratum in: ...".
  Other words there are quoted as not read (`text_not_read`) and change no field;
  five or more, or any with names, a year or a link of their own, could be another
  reference, and the entry is `UNSURE`.
  The kind of hyphen in a title does not matter, nor `½` for `1/2`, `12.500` for
  `12,500` or a Greek letter for its name.
- **References as PubMed's Cite button prints them are read**, in NLM, AMA, APA
  and MLA form (`vol. 14,3 (1985): 8-12.`), with `[Preprint]` behind the journal,
  and with the original title in front of the bracketed English one; PubMed has
  only the latter, so the original title is listed as not checked. Also read are
  original titles of one word, issues such as `93,5 Pt 1`, dates that run into the
  next month or year (`2005 Feb 26-Mar 4`), arXiv numbers, chapters of StatPearls
  and other books, initials such as `Mdo C`, and last pages that include a printed
  discussion or reply. The year may be that of the article or of its yearly
  collection; PubMed cites the former. A test runs the four forms of 315 PubMed
  records and 26 styles of publishers, with common additions and with errors.
- **Elsevier's numbered style is read**: `K.A. Chan, M. Hauben, Title, J. Abbrev.
  14 (2005) 597-599`. So are journals whose name ends in "Suppl"
  (`Kidney Int. Suppl. 79, S20-S23`), and titles that end in a number and a type
  of article ("Tailgut cyst: 2 case reports") are no longer cut there.
- **An invented co-author named Du, Le, Di, Den or Lo is a wrong field.** These
  names were passed over because they are also parts of longer surnames. "Garcia
  Lopez ZQ" is no longer accepted for Lopez AD, nor D'Costa for Costa Benavente.
- An entry on which the program itself fails is `NOT_CHECKED` with that reason; it
  was reported as a source that did not answer.
- **Article numbers are compared** (`2021;21(10):3479`). They were "none in
  PubMed", so correct references were `UNSURE` and wrong numbers were not found.
  Records cached by an earlier version are read again for this.
- A journal name that PubMed cannot read, such as a Chinese or Japanese one, is
  no longer answered with an article of another journal at the cited place.
- **A lost space before a bracket is no title error in `check-refs`**, and a
  title is right in any spelling of its scripts together with such a loss:
  `sclerosis(ALS)`, `T(reg)`, `CO(2)`.
- **The verdict on a reference no longer depends on recognizing its style.** Once
  a candidate is found, the cited text is divided by the title, authors, journal,
  volume, issue, pages and year of the PubMed record, in whatever order and with
  whatever marks they stand; each number and name counts once, and volume, issue
  and pages must keep their order. Only a part that stands in the place of a field
  and differs from it is an error. Text that fits no field is quoted as not read,
  and the entry is not called wrong for it. So the forms of PNAS and Science
  (`X. Qu et al., Title. J. Abbrev. 43, 2541-2550 (2024)`), the Journal of
  Clinical Oncology (`Blood 140:1345-1377, 2022`), the American Physiological
  Society, the Royal Society, ACM and GOST are no longer answered with `FIX`.
- **Also no longer called wrong:** `Proc Natl Acad Sci`, `Angew. Chem. Int. Ed.`,
  `Chem. Eur. J.` and `Proc. R. Soc. B`; `Wikswo, J. P. Jr`; a hyphen between two
  surnames; a title without PubMed's section heading; `2108431` for `e2108431`;
  volumes such as `312 ( Pt 1)`; and labels that PubMed lacks as pages
  (`ISCB Comm J-998`). A DOI that PubMed does not have for the article is listed
  as not checked when title, journal, year and first page agree.
- Further forms that are read: `Issue 12. Art. No.: CD008367` (Cochrane),
  `Acta Cryst. D73, 469-477` without a title, `5608-5621, e18` (Cell), names
  without commas or with slashes between them, a volume that touches the journal,
  `EFSA Journal`, `MMWR Surveillance Summaries`, the full names of the journals of
  the Royal Society, `P. Natl. Acad. Sci. USA`, issue `3` where PubMed has `Pt 3`,
  capital Greek letters, and authors with more initials than PubMed gives.
- **Words added behind a title are a title error**, also when they look like
  a remark: "(in women)", ": meta-analysis", ": systematic review". Between title
  and journal only a note on the language, `[Internet]` and the like, or a sentence
  "Review." is passed over.
- **A number behind the volume is the page unless it is marked as the issue**, so
  `2022;14:1` is an error for an article in issue 1 on page 9. A number between the
  first and the last page is quoted as not read, and the entry is `UNSURE`.
- An entry whose title belongs to another paper is no longer `OK` with "not
  checked: title" when no mark divides the title from the names.
- **A second page range is an error** (`184-8, 999-1004`), and so is a comparison
  sign that was turned round in a title (`<` for `>`).
- Still called wrong although a reader would accept them: names of journals that
  are cut off (`IEEE T. Geosci. Remote`), and given names cited as surnames.
- Articles whose title PubMed gives as `[Not Available]` now carry their original
  title, in searches and in reference checking. Cached records are read again.
- **Reference checking reads every common style.** `check-refs` and
  `verify_reference_list` now divide Harvard, MLA, Chicago and Nature entries
  as well as Vancouver, AMA and APA, also with question marks, colons, periods
  or quotations inside the title. Before, most correct Harvard, MLA and Chicago
  references were answered with `NOT_FOUND` or with an error that was not there.
- **`NOT_FOUND` needs more evidence.** Before it, the longest clauses of the
  entry and the first author, each with two of year, volume and page, and the
  plain words are searched too. A text in which no title, journal or year can be read
  gets `UNSURE`, with the reason; the JSON lists them in `unread_fields`.
- A full journal name is no longer an error when PubMed's title goes on with a
  subtitle, a society, a place or a parallel title (European Spine Journal,
  Radiotherapy and Oncology), nor are the initials of a journal (PNAS).
- Another paper at the cited place, which PubMed's citation matcher returns for
  a wrong page, is no longer taken for the cited work.
- MeSH lookups, in the command and in the MCP tools, prefer a term as it is
  spelled over another plural or hyphenation (Insulin, Pharmacy, Retin-A), and
  read diacritics and Greek letters as PubMed does.
- The guides and the chronicle skill showed `check` claims with argument names
  the tool refuses: `precedes` takes `earlier` and `later`, `builds_on` takes
  `pmid` and `on`.

## [0.20.0] - 2026-12-24

Makes the tools worth choosing for an agent that can also write its own
scripts. Eight blind evaluators solved real literature tasks with this server,
the native PubMed connector and their own scripts, and reported 56 problems
with this server. Most changes below answer one of them.

In a re-test with ten new tasks and the new `pubmed-search` command, all ten
evaluators chose the command first and rated it 90 of 100 on average, against
63 for their own scripts, 75 for this server and 33 for the native connector
([report](docs/reports/tool_preference_2026-12-24.md)). This measures
preference, not better research results, and the evaluators belong to the same
model family that helped build the command. The misleading results that the
re-test exposed are corrected below; the ratings were not repeated afterwards.

### Added

- **`pubmed-search`, a shell command.** `search`, `count`, `fetch`, `citing`,
  `refs`, `similar`, `shared`, `expand`, `fulltext`, `check-refs` and
  `check-quotes` use the same services as the MCP tools, print one record per line with study type,
  retraction status and citations, and never shorten a result. One line on
  stderr says how complete it is, and an incomplete result has its own exit
  code. Run it with `uvx --from pubmed-search-mcp pubmed-search -h`
  ([guide](docs/guides/TOOLS_USAGE_GUIDE.md)).
- **Find studies a search missed.** `evidence_ledger` `expand` starts from the
  included studies and adds ranked rounds of candidates by citation links and
  PubMed similarity, with a stopping rule. `seed` with `decision` imports a
  screening done elsewhere. Replayed on 40 reviews it found more missed studies
  than reading the same number of records from a broader query. With Opus as the
  agent and a shell available, it gave **no measurable gain** and cost 1.5 times
  as much ([report](docs/reports/recall_completion_2026-12-23.md)).
- **What a set of papers builds on.** `get_article_references` accepts several
  PMIDs, `pmids="last"` or a PubMed query, and ranks the shared references with
  the citation links among them.
- **Untagged studies are counted.** Filtering by type says how many further
  records state that design in their title or abstract without PubMed's tag.
- **Earlier versions of a full text are named.** When the retrieved text is a
  preliminary report or carries another title than the PubMed record, the reply
  says so.
- **Title-only screening.** `next_batch` can hand out up to 200 titles; a
  decision made without seeing the abstract is recorded as such.

### Changed

- **Breaking: the stdio command publishes 14 core tools by default.** Set
  `PUBMED_TOOL_PROFILE=full` for all 46. The agent plugin and the workspace
  configuration already do.
- **Breaking: citation lists changed shape.** `find_citing_articles`,
  `get_article_references` and `find_related_articles` return one line per
  article with type, year and citation count, the true total, filters and
  paging. `get_article_references` takes `pmids` instead of `pmid`.
- **Breaking: `verify_reference_list` returns one line per reference** by
  default; `output_format="json"` gives the full report. In `evidence_check`
  JSON, `items` replaces `problems`.
- **Full text arrives whole.** A normal article is returned with its abstract
  and every table. What does not fit is named first, with the call that returns
  it. Sections can be requested by role, path or table number.
  `PUBMED_FULLTEXT_INLINE_MAX_CHARS` is gone; the response budget applies.
- **Complete sets describe themselves.** `options="all"` opens with counts by
  publication type, retracted PMIDs and the most cited records, and every row
  carries type, integrity and citations.
- **Plain text stays plain.** Only text that could become active Markdown is
  escaped, so quotes, statistics and suggested calls can be copied as printed.
  `fetch_article_details` keeps abstract section labels and does not cut a few
  abstracts.
- **Query comparison is one table** with the count of each block, what dropping
  it would add, and the known studies each block misses.

- **Searches are broadened less.** Broadening no longer falls back to a single
  concept, and a query with field tags or Boolean operators runs as written
  unless `options="relax"` is given. A question that matches few records names a
  shorter query and its count.
- **The trial registry adjunct is ordered by relevance** and reports how many
  trials match, with allocation, posted results and linked PMIDs.
- Full-text retrieval gives up after 60 seconds instead of 90, and the command
  separates "no copy", "refused", "rate limited" and "request failed".

### Fixed

- `ranking="impact"` sorted one small page and treated unknown counts as zero.
  It now ranks up to 5,000 matches and says how many had a count.
- `options="all"` failed on some large sets because of line separators inside
  abstracts.
- Reference checking compares issue and last page, and names what stands at the
  cited place when a reference is not found. A record without notice data is
  reported as not checked, and an updated Cochrane review is not a notice.
- Randomized trials that PubMed has not indexed yet are recognised from their
  own wording in more cases; secondary analyses, protocols and animal
  experiments are no longer labelled as trials.
- Plain-language questions also search their topic words among randomized trials.
- **A NOT that opens a bracket or a query excludes as written.** PubMed drops
  that NOT, so `ketamine[tiab] AND (NOT review[pt])` returned only the reviews.
  Other operators PubMed would drop or read as text are refused with the correct
  spelling, in searches, strategy files and comparisons.
- **Plain questions are searched without their question wording.** "What is the
  efficacy of acupuncture for chronic low back pain?" matched nothing, because
  PubMed read "is the" as an author. The reply shows the query that ran.
- **Comments and protocols are not typed as trials.** Untagged comments, replies
  and protocols are recognised from more titles, and "systematic literature
  review" counts as a systematic review. The wording rules are not perfect, so
  every type they infer carries a `?`.
- **Formulas in abstracts keep their meaning.** A fraction read as one number
  (`1/2` became `12`), and some abstracts showed raw MathML and TeX. Fractions,
  roots, powers and indices are now written on one line, as in full text.
- The incomplete-set notice gives the number of records listed, not fetched.
- In the core profile, a reply or prompt that names an unpublished tool says it
  needs `PUBMED_TOOL_PROFILE=full`, and prompts about such tools are not offered.
- `evidence_check` says "1 of 7 items failed: item 7" instead of
  "Failing items: 7", and shared-reference replies no longer show an empty link
  list when the links were not read.
- Errors name the wrong or unknown argument; PubMed's own reading of a query is shown when
  a field tag was ignored.

### Documentation

- The reports of R1, R3 and R5 and the manuscript now state that their
  comparison agents had no shell. Their advantages apply only to such agents.

## [0.19.1] - 2026-12-24

Corrects what the server reads from its data providers. An audit compared each
parser with live responses from every provider and confirmed 114 defects. Many
came from formats that providers had changed while the tests still used old
samples, so the tests passed. A weekly workflow now checks the live formats.

### Fixed

- **Local MeSH.** New installations get the vocabulary again. Every December NLM
  moves the current year's files to an archive directory, where the download now
  looks too. Existing installations were not affected.
- **Duplicates across sources.** A paper returned by several sources is merged
  again. OpenAlex's new PMCID format had produced malformed identifiers, and a
  source's own record number could block a merge although DOI or PMID agreed.
- **Merged citations.** Type, title, date, journal, volume, issue, pages and
  authors come from the PubMed copy when there is one.
- **PubMed.** Official RIS, MEDLINE and single-record CSL export work again.
  Book records are returned with their authors, and local exports write them as
  books. Republished retractions stay linked, title markup is removed, and
  suggested queries keep letters that name the topic, such as "hepatitis A".
  A spelling correction is applied only when PubMed uses the corrected word far
  more often, so names such as Ozempic and CRISPR are no longer rewritten.
- **Full text.** Tables, lists and equations placed directly in a section are
  no longer dropped, cells are separated, and merged cells are repeated across
  the columns and rows they span. References in the second Europe PMC format
  keep their PMID and DOI. Structured abstracts replace journal teasers. Links
  that only return a browser check or consumer-health pages are not offered.
- **OpenAlex.** Semantic search with a year limit, wildcard queries and keyless
  paging work. Star alleles such as CYP2C19*2 are searched as phrases. Dates
  known only to the year no longer show 1 January. Volume, issue, pages, diamond
  open access and new work types are read.
- **Semantic Scholar.** No match is reported as 0 results, not a source error.
  Author lookups and reference lists work, and preprints, publication types and
  open-access status are recognized.
- **Europe PMC, medRxiv, bioRxiv and arXiv.** Text-mined terms use the current
  Annotations API. Records carry abstracts, publication types and real journal
  names. medRxiv and bioRxiv are searched by keyword instead of one page of a
  date feed, and arXiv searches require every term.
- **Crossref and Unpaywall.** A new version of a Cochrane review is no longer
  labelled a notice, and a retraction notice is no longer labelled retracted.
  SICI DOIs are accepted and abstracts are plain text. Unpaywall is reported as
  `configuration_required` when no real contact address is set.
- **NCBI Gene, PubChem and ClinVar.** ClinVar clinical significance, review
  status, conditions and coordinates are filled. The organism filter works,
  results are ordered by relevance, and replaced Gene IDs are marked.
- **ClinicalTrials.gov, CORE and Open-i.** Boolean queries reach the trial
  registry whole. CORE placeholder text is no longer served as full text. Open-i
  labels match its codes, and different figures of one article are kept.

### Changed

- Gene results rename `gene_type` to `genetic_source`, which is what it always
  held, and add `record_status` and `replaced_by`.
- PubChem charge and counts are integers or null, never empty strings.
- `first_author` in compact records uses the citation form (`Takaki R`).
- Open-i `source_id` is the image file name instead of the article's number.
- `semantic_type` for text-mined terms accepts `GO_TERM` and no longer `EFO`.
- medRxiv and bioRxiv searches report `provider_mode: europe_pmc_keyword`.

### Removed

- CORE full-text search, lookup by PMID and the `has_fulltext` filter in the
  Python client. The CORE API no longer supports them.

### Added

- A weekly workflow, `provider-contracts.yml`, that checks live provider formats.
- Report on a second look at screening exclusions, replaying 11 real Opus runs.
  Ranking each run's exclusions by likeness to its inclusions placed 9 of 12
  missed inclusions in the first 20, but these were only three distinct studies.
- Roadmap table of seven amplifier directions, each with the result that would
  reject it.

### Documentation

- The working manuscript now describes v0.19.0 and argues for the server as a
  capability amplifier. It reports the R1 to R5 agent experiments, including the
  cells without a gain, the higher cost for larger models and four refuted
  hypotheses. The builder generates its figure, tables and main numbers from
  pinned evidence.

## [0.19.0] - 2026-12-18

Screening a set larger than an agent's context, and an internal structure
review. Prioritized evidence-ledger batches now report two stopping rules
(a gain-curve budget rule and 100 consecutive excludes). Replayed on 12 CLEF
TAR 2017 reviews of 64 to 5,220 records, stopping at the first rule met
screened 38% of the records on average (18% on sets of 1,600 or more) and kept
at least 98% of the final includes. `record` can return the next batch in the
same reply, and tool descriptions now lead with the tasks they answer. A new
harness round (R5, 16 Opus runs) used a 2,074-record screening task that does
not fit in context. Ledger screening with the workflow named reached F2 0.651
(recall 0.91) against 0.536 (recall 0.82) for Opus alone, in a third of the
time but at 2.6 times the cost. Unprompted, Opus chose a title-only pass with
`fetch_article_details` instead of the ledger. The research-history task's
unprompted chronicle use went from 0/5 to 5/5. A three-part structure review
of presentation, search and pipeline, and state handling fixed cross-process
session races, hidden refusal reasons, unbudgeted replies and filters that
were silently dropped, and removed the legacy pipeline search path. Report:
[R5 beyond-context screening (繁中)](docs/reports/beyond_context_r5_2026-12-18.md);
friction log: [memory-bank/frictionLog.md](memory-bank/frictionLog.md).

**Upgrade note:** no MCP tool was added or removed (46). `evidence_ledger`
`next_batch` replies gain a `stopping` block while screening is prioritized,
including the last batch, which needs no sorting (rules `screening-stop/1`). The block is advice: nothing is excluded or closed
for the agent. `record` takes an optional `next_limit` (1–50); `seed.pmids`
and `seed_pmids` accept comma-, semicolon- or whitespace-separated text as
well as lists. `unified_search`'s JSON analysis no longer carries
`recommended_sources` or `recommended_strategies`. `PipelineExecutor` no
longer takes `alternate_search_adapter`: pipeline search steps run only
through the source runners. Sessions and pipeline stores now take file locks
in the data directory (`.sessions.lock`, `.session_<id>.lock`, `.lock` per
pipeline scope). The record cache file is written as compact JSON; older
indented files still load.

### Added

- **Screening stopping rules** (`application/deciders/stopping.py`):
  `budget` (Cormack and Grossman 2016: 75% screened, or a knee slope ratio of
  at least 6 with at least 10 × candidates ÷ includes screened) and
  `consecutive_excludes` (the last 100 decisions excluded, after an include).
  The knee-only rule fired on 2 of 12 replayed reviews and 50 consecutive
  excludes once fell to 0.94 recall, so neither ships. Prioritized
  `next_batch` replies carry `stopping`: the rules met, records screened and
  unscreened, includes, records since the last include, and a note saying
  that stopping is the review team's call and that a stop is closed with
  `force` and a note naming the rule and the records left unscreened.
- **`record` returns the next batch** with `next_limit`, in the same reply,
  when no decision was rejected.
- **S12 harness task**: screening 2,074 candidates of CLEF TAR CD007431
  (physical examination for lumbar radiculopathy), graded on the CLEF human
  judgments; a guide arm that names the ledger's stopping signal.
- **Harness friction trace** (`scripts/analyze_claude_code_harness.py`): each
  tool call is classified from the transcript with fixed rules (error,
  spilled, spill read, wasted repeat, empty, web fallback, large result) and
  summarized per cell with the server tools each cell adopted. The memory bank
  keeps a friction log (F1–F7) of evidence, hypothesis, fix and re-measurement.
- `get_article_references` falls back to iCite references when PubMed has no
  reference links, and says which source answered.
- R5 report data and the stopping replay scripts (`docs/reports/r5-2026/`).

### Changed

- Tool descriptions lead with tasks: `build_research_chronicle` ("who was
  first, what built on what, lines, gaps"), `read_research_chronicle`
  (checking claims about a field's history) and `evidence_ledger` (screening a
  candidate set of any size). The server instructions open with which tool to
  pick for which task. The evidence-ledger skill covers large sets,
  `next_limit` and stopping.
- Citation, discovery and pipeline JSON replies stay within the response
  budget; hints name at most 20 PMIDs; a limited `get_fulltext` text is sent
  once; `read_session` commands carry `max_chars`.
- One `pmids="last"` resolver for every tool; it never creates a session.
- `/api/session/summary` and `read_session` share one summary; the HTTP route
  adds `created_at`, `updated_at` and `recent_searches[].pmid_count`.
- Pipelines: one validation rule set for steps; related, citing and
  references run through one action; upstream results are shared
  copy-on-write instead of deep-copied; one PubMed scope-filter vocabulary.
- `analyze_search_query` shows the planner's actual dispatch, including ICD
  expansion.
- `SourceBrokerPort` is typed; hybrid broadening relaxes through the PubMed
  runner.

### Fixed

- MCP processes that share a data directory no longer lose each other's
  session updates or interrupt each other's live searches; a run left by a
  dead process is recovered once its 15-minute lease has expired, on the next
  read or write of the session. Pipeline index and
  schedule writes are serialized across processes.
- A refused first evidence-ledger write no longer leaves a ledger file without
  tables.
- Refusals written for the agent reach it instead of "could not be completed":
  chronicle scope, OpenURL presets without `base_url`, pipeline validation and
  `stop_at` typos, the executor's own dependency checks (`PublicRequestError`).
- Source failures keep `retryable` and `retry_after`, and retry delays honour
  `retry_after`.
- Hybrid broadening is judged against the requested limit and reports
  `channel_limit`; `deep_search` shows off when the plan runs a single pass;
  each source of a pipeline search step has its own 25 s timeout; preprint and
  library sources report PubMed-only filters they did not apply.
- `/api/cached_article` and `/api/cached_articles` return 400 for invalid
  PMIDs.

### Performance

- Sessions load about ten times faster without re-copying; session reads come
  from targeted accessors.
- Chronicle builds render Mermaid and audit once per revision, answer `list`
  and `find` from a current `index.json`, and read independent iCite and
  PubMed data concurrently.
- Expired cache entries are deleted in one write; event-log SQLite I/O runs
  off the event loop; the ledger maps reports to studies once per snapshot.

### Removed

- The legacy pipeline search path (`alternate_search_adapter`), uncalled
  session and async helpers, and presentation helpers only tests called.

## [0.18.0] - 2026-12-09

Research-gap candidates and a seed-paper entry point, each measured before it
was recommended. A chronicle can now start from 1–20 known papers instead of a
topic: the population becomes the seeds and their most related papers by
co-citation, shared references and direct citation (iCite), and the usual
knowledge-flow structure is computed on it. Every structure gains a `gaps`
section with three candidate kinds, each showing the counts it came from:
research lines that share title vocabulary but rarely cite each other, lines
whose primary studies slowed to a quarter of their earlier pace while recent
papers still cite them, and gap sentences quoted verbatim from recent reviews.
`check` gains two gap claims, and the evidence ledger's gap grid separates
reviews from primary studies. A retrospective evaluation (R4), with its method
fixed before it ran, rebuilt seven topics at 2015 and 2018 and followed them
for seven years: 15 of 17 unbridged-line candidates were cited together later
(most within a year), against half of equally weakly linked pairs without
shared words. Stalled lines never appeared in those growing fields and stay
marked unvalidated. Report: [research-gap candidates R4 (繁中)](docs/reports/research_gaps_r4_2026-12-09.md);
design: [research gaps and seed expansion (繁中)](docs/design/RESEARCH_GAPS.md).

**Upgrade note:** no MCP tool was added or removed (46).
`build_research_chronicle` gains `seed_pmids` and `seed_limit`; stored
revisions may now have `input_scope.mode == "seeds"`. Structures gain `gaps`
(schema `research-gaps/v1`); revisions built before 0.18.0 have none until
rebuilt. With PubMed available, a build also reads the abstracts of up to 20
of the population's newest secondary papers (through the shared record cache)
for stated gaps. Gap-grid cells in `evidence_ledger` gain `secondary` and
`primary_estimate`, at one extra count query per non-empty cell.

### Added

- **Seed-paper expansion** (`application/chronicle/seeds.py`,
  `build_research_chronicle(seed_pmids=..., seed_limit=...)`): one point per
  co-citation with a seed (references of up to 600 newest citing papers), per
  reference shared with a seed (citing lists of up to 400 seed references;
  references cited more than 1,000 times are skipped as generic) and per
  direct citation; papers scoring at least 2 are ranked and the top
  `seed_limit` (default 300, up to 500) join the seeds. Entries are the seeds
  and the highest-ranked papers; the structure, lines and gap candidates use
  the whole neighbourhood. A seed that cites another seed counts as that
  seed's citing paper and reference. One remimazolam trial expanded to 1,814 qualifying
  papers in under a second; a two-seed build took 6.9 s. Re-running the
  chronicle re-expands the same seeds (`chronicle_id` with `seed_limit` changes
  the neighbourhood size); `as_of_year` is refused in seed mode.
- **Gap candidates** (`application/chronicle/gaps.py`, `structure.gaps`):
  `unbridged_lines` (title TF-IDF similarity ≥ 0.2 with topic-restating and
  study-form words removed, cross-citation lift ≤ 0.25, top 5 with shared
  terms and each line's hubs), `stalled_lines` (primary studies in the last
  3 years ≤ 25% of the pace of the 6 years before, at least 3 expected, still
  cited by at least 3 papers of the window) and `stated` (sentences of the 20
  newest secondary papers' abstracts that state a gap, verbatim with offsets
  and the matched cue; "further/future studies" count only with a need word and
  not after "no"/"not", and "lack of … data" only for evidence-quality data).
  Each section carries its thresholds, limits and the R4 outcome per kind.
  Only unbridged pairs need two research lines: a single line can still stall,
  stated gaps need none, and `not_computed` names a kind that could not run.
- **Gap claims in `check`**: `never_cocited` (pmid, other, optional year: the
  two papers' iCite citing lists do not intersect by that year or the
  chronicle's cut; without a year any common citing paper contradicts it, and
  common citing papers whose year was not read make it `not_supported`, never
  `supported`; each pair gets its own share of year lookups) and `no_study_before` (terms, year, design
  `any|rct|primary|secondary`: PubMed count of the chronicle's topic AND the
  terms by that year; topic chronicles only; the query is returned and a query
  PubMed did not run as written is `unverifiable`).
- **Gap-grid split** in `evidence_ledger` purpose `gap`: each non-empty cell
  is also counted for secondary literature, with `primary_estimate` and
  `review_only_cells`. When PubMed reports that it ignored part of the
  publication-type filter, the cell's split is `null` and listed in
  `split_unavailable_cells` instead of being read as review-only.
- **R4 retrospective evaluation** (`docs/reports/research-gaps-2026/`): script,
  per-cut data and summaries for the pre-registered topics and an exploratory
  set of six declining fields.

### Changed

- Secondary publication types live in the domain layer
  (`domain/value_objects/publication_types.py`) so the chronicle and the ledger
  count the same papers as secondary.
- A seed-mode structure that hits `seed_limit` says to raise it, instead of
  asking to narrow a topic.
- Releases start from a merge: when master CI passes on a version bump that has
  no tag yet, `release-tag.yml` tags that commit and starts `publish.yml` on the
  tag. A tag pushed by hand still works and makes the workflow skip that
  version.
- `NO_PROXY` cleanup (bracketed IPv6 entries) runs at the entry points only:
  the MCP server, the HTTP and MeSH CLIs, the browser broker and the Python SDK
  client. The shared HTTP client factory no longer touches `os.environ`, which
  inner layers must not read.

### Fixed

- The Claude Code harness reads S11's CLEF qrels only when an S11 command is
  built, so importing it or running other tasks no longer downloads them.
- Guided harness arms are opt-in: the default arm matrix excludes them, and a
  guided arm requested for a task without a guide is rejected before any paid
  run.
- Evidence-ledger screening asks the decision model, when one is configured,
  if the learned classifier abstains (no shared terms with the labelled
  records), instead of falling back to lexical priors without the model.

## [0.17.0] - 2026-12-09

Several deciders now answer one decision point together, and every combination
was measured before it became a default. Evidence-ledger screening is ordered by
local deciders that need no service: word overlap with the ledger question
until the agents have recorded one include and one exclude, then a classifier
retrained on those decisions. Chronicle study designs gain a local classifier,
trained on the population's own PubMed-indexed records, between text patterns
and the optional decision model. A new harness round (R3, 30 Opus runs) found
no accuracy gain from this server on a research-history task and a 348-record
screening task, where Opus alone already scored 0.75–0.97; with the chronicle
and `check`, wrong "builds on" claims fell from 6.4 per history to none and the
task took 46 s instead of 166 s, but Opus never chose the chronicle or the
ledger unprompted. R3 also found chronicle replies too large for the host's
inline limit, fixed here. Report: [local deciders and R3 (繁中)](docs/reports/local_deciders_and_r3_2026-12-09.md);
design: [query broker and decision points §4a (繁中)](docs/design/QUERY_BROKER_AND_DECISIONS.md).

**Upgrade note:** no MCP tool was added or removed (46). `evidence_ledger`
`next_batch` now orders screening batches by default (insertion order before);
`PUBMED_SCREENING_DECIDERS=off` restores insertion order, or the decision
model's order alone when one is configured. Screen items gain `priority_rank`;
`model_priority.score` appears only while the decision model is one of the
deciders, and the model is no longer asked once the classifier can rank.
Chronicle revisions may label designs `[learned]`; `PUBMED_DESIGN_CLASSIFIER=false`
turns that off. A chronicle build now reads the topic population before naming
designs and, with PubMed available, fetches up to 300 of its newest records
(through the shared record cache) to train the classifier. `numpy` is now a
direct dependency (it was already installed through biopython).

### Added

- **Local screening deciders** (`application/deciders/screening.py`,
  `PUBMED_SCREENING_DECIDERS`, default `lexical,learned`): BM25 of title and
  abstract against the ledger question, fused by mean rank with the decision
  model's scores when one is configured, until the ledger holds an include and
  an exclude; from then on a TF-IDF logistic regression retrained on the
  ledger's decisions (agreeing single reviews count before a record reaches
  its required reviews; conflicts do not) ranks the queue alone. Up to 4,000
  open records are ranked per call; about 1.5 s at that size in a worker thread.
  Replayed on seven CLEF TAR 2017 reviews with batches of 15, WSS@95 rose from
  −0.002 (insertion order) to 0.647, and the share of includes found in the
  first 10% screened from 9% to 59%; with the zero-shot model as a prior, 0.693
  and 68%.
- **Local study-design classifier** (`application/deciders/study_design.py`,
  `PUBMED_DESIGN_CLASSIFIER`, default on): one TF-IDF logistic regression per
  design family, trained on the timeline's and up to 300 population records'
  PubMed publication types. It names a design only for records indexing and
  text patterns leave unclassified, only when the top family leads the
  runner-up by 0.3 and at least 100 indexed records trained it, and marks the
  label `[learned]` (basis `local_classifier`). On 373 indexed records the
  text patterns could not classify (publication types hidden), it filled 30%
  at 96% accuracy trained within the topic and 15% at 96% across topics. Each
  revision records a `design_classifier` summary.
- **Decision policies as data** (`application/deciders/policies.py`) and the
  read-only resource `pubmed://decisions/policies`: each decision point's
  deciders, their order, how they combine and which this configuration runs.
- **`decision.policy_applied` events**: every screening order and design fill
  records the policy version, the deciders that answered, label counts and a
  hash of the outcome (with the first 50 ranked PMIDs, or the filled designs).
- **R3 harness tasks**: `S10` (remimazolam research history with milestones
  and "builds on" links, graded live against PubMed dates and iCite
  references) and `S11` (screen 348 candidates of CLEF TAR topic CD010542,
  F2 against pinned public qrels), and a `P-guided` arm that appends a task's
  guide naming the server workflow, so a workflow is measured apart from
  whether the agent would choose it. Opus scored S10 0.969 / 0.975 / 0.976 and
  S11 0.750 / 0.744 / 0.770 (native / plugin / guided; every difference inside
  its 95% interval). Guided S10 claimed no wrong link in five runs (native:
  6.4 per run) at 1.8× native cost; guided S11 kept recall at 0.875 in every
  run but cost 5.6× native, since 348 abstracts take 15 `next_batch`/`record`
  round trips within the response budget.

### Changed

- The study-design cascade is now PubMed indexing → text patterns
  `[heuristic]` → local classifier `[learned]` → optional decision model
  `[model]` → unknown; the model is asked only about what the classifier left.

### Fixed

- Chronicle JSON replies no longer embed the whole artifact locator (its
  manifest summary repeats the rendering): they carry the artifact's ID, URI,
  audit status, files and the call that reads the first, as the Markdown note
  does, and a rendering over `PUBMED_RESPONSE_BUDGET_CHARS` is sent without
  indentation. The remimazolam `output="structure"` reply fell from 74,977 to
  34,513 characters; at the old size Claude Code saved it to a file and the
  agent paged it with file tools.
- The chronicle package stays importable with the standard library alone (the
  Mermaid CI fixture export runs with `python -S`): the design classifier
  imports numpy when it predicts.

## [0.16.0] - 2026-12-09

`unified_search` shows and lets the agent change every choice the server makes,
pipeline search steps run through the same source runners as a normal search,
and the tenant's registered full text is a source like any provider. An
optional small decision model (laya-serve compatible, off by default) can order
evidence-ledger screening work; its effect was measured before any default was
set. Design: [query broker and decision points (繁中)](docs/design/QUERY_BROKER_AND_DECISIONS.md);
measurement: [decision model difference report (繁中)](docs/reports/decision_model_difference_2026-12-09.md).

**Upgrade note:** no MCP tool was added or removed (46). `dry_run=true` on a
normal (non-pipeline) search used to run the search without full-text
prefetch; it now returns the plan and searches nothing. The canonical PubMed
runner no longer passes unset year filters (`min_year=None`) to the searcher; a
custom `LiteratureSearcher` that required those keywords still receives every
filter that is set. Pipelines now search through the injected source runners
when the server provides them (the MCP server always does); embedders that
construct `PipelineExecutor` without `source_runners` keep the previous path.

### Added

- **Decision table on every unified search** (`UnifiedSearchPlan.decisions`):
  one row per choice (`sources`, `year_range`, `semantic_enhancement`,
  `deep_search`, `broadening`, `mesh_correction`, `ranking`, `channel_weights`)
  with its value, who made it (`default` or `agent`), the basis and the
  argument that changes it. Kept in the search-run journal and the research
  artifact's query strategy.
- **`unified_search(dry_run=true)`**: returns the proposed plan (sources,
  strategies, decisions) without searching any source; the agent amends one
  argument and calls again. The journal records the dry run as planned only.
- **`library` source**: full text registered with `register_fulltext`,
  searched beside providers when named in `sources` (`"pubmed,library"`). It is
  local and keyword-only, discloses that year filters cannot apply, and merges
  with provider records by PMID/DOI so a merged record lists `library` among its
  sources. Each such result carries `registered_fulltext` (`record_id`,
  `origin`, `has_body`) in every output format, so a registered text without a
  PMID or DOI can still be read back and supplied text is never mistaken for
  provider-verified text. Saved pipelines do not accept it.
- **Optional decision model** (`PUBMED_DECISION_MODEL_URL`, off by default):
  `DecisionModelPort` with an HTTP adapter for laya-serve
  (`/v1/systemone/batch`, loopback only unless
  `PUBMED_DECISION_MODEL_ALLOW_REMOTE=true`). Two decision points:
  - `screening_priority`: `evidence_ledger` `next_batch` hands out likely
    includes first (`model_priority.score`, `prioritized_by`). Order only;
    nothing is excluded. The score ranks records and is not a probability:
    measured zero-shot scores averaged 0.62 where 2.5% of records were included. The model scores at least four times the batch size
    per call, which the replay on CLEF TAR topics showed ranks as well as
    scoring the whole queue.
  - `study_design` (opt-in): names the design of chronicle papers that neither
    PubMed indexing nor text patterns classify, marked `[model]`, only at
    probability ≥ 0.9 (`PUBMED_DECISION_MODEL_DESIGN_MIN_PROBABILITY`).
  Every answer is recorded once in the tenant event log
  (`decision.model_answered`, input sha256, model revision) and reused. A slow
  or failing model is skipped; the caller proceeds as without one. A screening
  lease starts after scoring, so a slow model cannot hand out a batch whose
  lease has already expired. Requests
  carry 16 records each (timeout 30 s by default); when a later request fails,
  the answers already received are kept and the rest are scored on a later
  call.

### Changed

- Pipeline `search` steps call the same source runners as `unified_search`
  (`PipelineExecutor(source_runners=...)`), so the same search sends the same
  provider request on both paths. PRISMA-S records are unchanged (regression
  test). Planning stays separate: pipelines do not inherit automatic
  broadening or enrichment.
- The canonical PubMed runner forwards only filters that are set.

### Measured

- Study design (705 PubMed-indexed records, three topics, indexing hidden):
  the text-pattern heuristic labels 47% of records at 96.7% accuracy. On the
  373 records it leaves unlabelled, which are the only ones a model would
  fill, zero-shot laya was right 27% of the time overall and 63% at
  probability ≥ 0.9; its most common error calls a narrative review a
  systematic review. Hence `study_design` is opt-in with a 0.9 threshold.
- Screening priority (seven CLEF TAR 2017 reviews, 3,584 records): ordering
  by zero-shot laya raised WSS@95 from −0.002 (insertion order) to 0.339, on
  all seven topics, but BM25 on the review title reached 0.332 (laya better on
  3 of 7), and retraining a TF-IDF classifier on the decisions already made
  reached 0.673. Replaying the ledger's batching showed a scoring window of 64
  for batches of 50 lost 0.10 WSS@95, hence the window of at least four times
  the batch. Scores averaged 0.62 where 2.5% of records were included, hence
  `score` rather than `p_include`; laya's own temperature calibration only
  lowered ECE from 0.60 to 0.51.
- Cost (4-vCPU CPU): about 0.5 s per record (p95 0.74 s), 2 GB resident
  memory, no gain from batching; BM25 ranks a 981-record topic in 0.05 s. A
  64-record request therefore exceeded the first 10 s timeout every time, so
  the model abstained silently; hence 16 records per request and 30 s.

### Documentation

- Query broker and decision points design (繁中); the unified search
  architecture (both languages) now describes one source catalog for normal and
  pipeline search, the decision table and internal sources.
- Tool guides, multi-source, evidence-ledger and chronicle skills, Copilot and
  Cline rules and server instructions describe `dry_run`, `library`,
  `model_priority` and `[model]` designs; INTEGRATIONS lists the
  `PUBMED_DECISION_MODEL_*` settings.

## [0.15.0] - 2026-12-08

Research Chronicle finds a topic's research lines in its citation graph and
checks the historical claims an agent writes about them. Chronicle and the
evidence ledger now learn each other's integrity facts through a tenant event
log, and an architecture test enforces the DDD layering that was until now only
documented. Design: [internal event log (繁中)](docs/design/INTERNAL_EVENT_LOG.md),
[Chronicle first principles §12 (繁中)](docs/design/RESEARCH_CHRONICLE_FIRST_PRINCIPLES.md).

**Upgrade note:** the knowledge-flow structure schema is now
`chronicle-knowledge-flow/v2`. Revisions recorded before 0.15.0 load without
`branches`, and `diff` omits the branch comparison for them until the chronicle
is rebuilt. Builds and ledger checks create `events.sqlite` in the tenant data
directory; reading a tenant without it creates nothing. No MCP tool was added
or removed (46).

### Added

- **Knowledge-flow branches** (`branches` in `output="structure"`): citation
  communities found by deterministic Louvain modularity on the direct-citation
  graph, split into connected components (Leiden's connectivity guarantee).
  Each lists its size and years, `cohesion_lift` against a configuration-model
  graph, two hub papers, the main-path paper its members cite most
  (`attachment`) and its main-path papers. `main_path_thread` shows which lines
  each main path runs through, and `entry_papers` where the chronicle's entries
  sit. The server does not name lines; the agent names them from the hubs.
  For remimazolam, 1,480 of 1,482 linked papers fall into nine lines.
- **`lexical_alignment`**: each vocabulary (MeSH) branch of the chronicle is
  marked `aligned` with one citation line or `spread` over several, so a
  comparator grouping is not presented as a research line.
- **`read_research_chronicle` `check`**: verifies 1–25 historical claims
  (`precedes`, `builds_on`, `on_main_path`, `root`, `published_by`,
  `earliest_in_population`) against a stored revision with iCite years and
  reference lists and the revision's own structure. Verdicts are `supported`,
  `contradicted`, `not_supported` (incomplete record) and `unverifiable`, each
  with its evidence; claims about papers after an `as_of_year` cut are flagged
  `after_cut`. An iCite outage yields `unverifiable`, never an error.
- **Tenant event log** (`events.sqlite`): append-only, one sequence per tenant,
  idempotent facts, pull-only reads and safe appends from several processes.
  Chronicle builds record their revision and the retracted papers they observe;
  evidence-ledger `check` records retractions, partial retractions and
  expressions of concern. Logging never fails the producing operation.
- **Integrity learned elsewhere**: `load` (summary and structure) lists
  integrity facts about the revision's papers that the revision does not show,
  marked `before` or `after` the revision; the ledger `summary` adds
  `integrity_events` for included reports.
- `diff` reports citation branches that appeared, dissolved or grew.
- **Architecture fitness test**: an AST scan fails when `domain`,
  `application`, `infrastructure` or `shared` import an outer layer, or when the
  chronicle and evidence-ledger contexts import each other. Two type-only
  exceptions are listed and the list can only shrink.

### Documentation

- Internal event log design (繁中): why a durable log rather than a message
  broker or an in-process bus, its contract, producers and consumers, the
  fitness test and what is deferred (MCP notifications, a scheduled rebuild
  consumer, a transactional outbox).
- Chronicle first principles §12 (繁中) records the branch and check design and
  the live remimazolam result; the spec, tool guides, user guide, architecture,
  chronicle and ledger skills, Copilot and Cline rules and server instructions
  describe branches, `check` and learned integrity.

## [0.14.0] - 2026-12-04

Research Chronicle now reads a topic's whole literature, not just the ranked
candidates, and keeps time honest on two axes. Each build computes the topic's
citation structure on its complete PubMed set from iCite reference lists. In the
measured spike, today's 90-record candidate pool held 3 of the 26 papers on
remimazolam's citation main path. A historical cut (`as_of_year`) and a
transaction-time read (`recorded_on`) separate "what was published by then"
from "what this server had recorded by then". Design:
[first principles](docs/design/RESEARCH_CHRONICLE_FIRST_PRINCIPLES.md),
[time and space (繁中)](docs/design/RESEARCH_CHRONICLE_TIME_AND_SPACE.md),
[spike](docs/reports/chronicle_knowledge_flow_spike_2026-12-03.md).

**Upgrade note:** a topic build now also sends one ESearch for the topic's PMID
set (up to 10,000), three ESearch publication-type queries and about 50 iCite
requests. A failure there is recorded as an unavailable structure with an audit
warning and never fails the build. Revisions recorded before 0.14.0 load as
before; `output="structure"` reports `status="not_computed"` for them until the
chronicle is rebuilt.

### Added

- **`output="structure"`: the knowledge-flow structure of the whole
  population** (`knowledge_flow.json` in the artifact bundle). It includes:
  - the exact search-path-count main path of all literature and of primary
    studies, with key routes; PubMed publication types decide which papers are
    secondary, and iCite's flag is a labelled fallback;
  - roots outside the query, ranked by the share of papers citing them (the
    ketamine set recovers Zarate 2006 and Berman 2000, which its query missed);
  - the research front, attached to path anchors by shared references, and the
    translational trajectory in iCite's triangle of biomedicine;
  - an integrity check that gives each retracted paper's path membership and
    `flow_share`;
  - `provisional_tail` for path papers still inside the open citation window;
  - entry links (`entry_id`, `entry_coverage`).

  Errata, retraction notices and expressions of concern are excluded from the
  graph. The output is deterministic: the same records always give
  byte-identical JSON.
- **`as_of_year` on `build_research_chronicle`**: a historical reconstruction
  that cuts the population and entries at that year. It is a separate chronicle
  with its own ID. Its entries are retrieved, capped and selected by PubMed
  relevance, never by landmark scores or citations accrued later
  (`selection_basis="relevance"` in `TimelineBuilder`). `time_model.stance`
  labels every field as contemporaneous, indexing-time or hindsight.
- **`recorded_on` on `read_research_chronicle(action="load")`**: loads the
  revision that was current at a date or timestamp (transaction time).
- `diff` reports which papers joined or left each main path. `compare` sets main
  paths side by side, for example a live chronicle against its `as_of_year` cut,
  with the spine they share.
- The audit adds a `knowledge_flow` check. It warns when the structure is
  unavailable, the population was truncated, publication types could not be
  read, or a retracted paper lies on a main path.
- A publication-type lookup whose ESearch diagnostics show that PubMed did not
  run a type term as written is rejected and handled as a failed lookup, so an
  ignored filter can never flag a whole topic. The obsolete
  `"retraction of publication"[pt]` term was dropped (NLM now uses Retraction
  Notice), and explicit-PMID lookups use `[pmid]`, which the query validator
  accepts.

### Documentation

- Research Chronicle first-principles design (繁中), a knowledge-flow spike on
  two full PubMed topic sets, and the time-and-space design. The latter records
  the bitemporal model, why a spatial index is deferred and when to add one, and
  the fixes made after a self-review of the first implementation.
- The Chronicle spec, tool guides, user guide, architecture, skill, Copilot and
  Cline rules describe the structure, `as_of_year` and `recorded_on`.

## [0.13.0] - 2026-12-01

A local, versioned MeSH vocabulary and a round of search latency fixes found by
measuring `unified_search` offline (fixed-latency stand-in upstreams) and against
live providers. A cold live search fell from 9.6 s to 2.6 s and a search during a
source's rate-limit cooldown from 27.6 s to 1.6 s; MeSH lookups take about 1 ms
instead of about 650 ms. Records now carry retraction and correction notices, and
an opt-in `core` tool profile and an experimental hybrid search ship for evaluation.
Details: [performance round](docs/reports/performance_round_2026-12-01.md),
[local MeSH evaluation](docs/reports/mesh-vocabulary-2026/README.md),
[hybrid search pilot](docs/reports/hybrid_search_pilot_2026-11-26.md).

**Upgrade note:** on first start the server downloads NLM's MeSH (`desc{year}.gz`
and `supp{year}.gz` from `nlmpubs.nlm.nih.gov`, about 65 MB) in the background and
builds a store of about 190 MB under `PUBMED_DATA_DIR/mesh`; until it is ready MeSH
lookups use NCBI as before. Set `PUBMED_MESH_RESOLVER=network` to keep every MeSH
lookup on NCBI, or `PUBMED_MESH_AUTO_UPDATE=false` and run
`pubmed-search-mcp-mesh update` yourself.

### Added

- **`evidence_check`: check an answer before delivering it** (45th tool). The
  deterministic graders of the Claude Code harness are now a product check: for
  each cited PMID it confirms the record exists, the quote is verbatim in its
  title or abstract (case, whitespace, dash and quote-mark normalized; `...`
  separates ordered fragments) and the reported number is in its quote; it
  flags retracted records and notices cited as studies, and with
  `expected_pmids` lists missed, out-of-set and duplicate records. The matching
  rules live in `domain.services.quote_grounding`, shared with the harness, so
  the product check and the evaluation cannot drift. It is part of the `core`
  profile.
- **`evidence_ledger`: shared, checked evidence state for one question** (46th
  tool). Claims, candidate records, include/exclude dispositions and findings
  (a direction per study and claim with a verbatim quote) live in a tenant's
  SQLite file, one transaction per command, so several agents and processes
  can work one question. `next_batch` leases work to an agent so agents
  working at the same time never get the same record; expired leases return to
  the queue; submissions are idempotent; dual review, conflicts, adjudication
  and report-to-study links are supported. Quotes are checked at write time,
  `check` re-verifies them and reads retraction status fresh, and `close` is
  refused while work is open unless forced with a note. Purpose searches seed a
  ledger and are logged with their counts: `counter` (negated results,
  comments, retraction notices, stopped trials), `conflict`, `consensus`,
  `evolution`, `related` and `gap` (count grid); `unified_search` takes
  `options="purpose:counter|conflict|consensus|evolution"` to run them in one
  call. Design:
  [evidence ledger and hub](docs/design/EVIDENCE_LEDGER_AND_HUB.md); a new
  `pubmed-evidence-ledger` skill describes the team workflow.
- **Shared record cache with request coalescing** (`PUBMED_RECORD_CACHE`,
  `PUBMED_RECORD_CACHE_TTL_HOURS`). PubMed records read by `fetch_details` are
  public, so one cache under `<data dir>/public/records.sqlite` serves every
  tenant and agent of a server and survives restarts; each entry keeps
  `fetched_at`. Concurrent requests for one PMID share one upstream call, which
  matters when several agents work one record set under NCBI's three requests
  per second. Entries older than 24 hours are read again; `evidence_check`
  always reads fresh records so a new retraction is never missed.
- **Lean scans and field projection.** The R1 re-test showed the inline
  budget alone did not make a strong model cheaper with the plugin than
  natively: native agents read summarized pages, the plugin's records stayed in
  context. `unified_search` with more than 20 records (or `options="list"`)
  returns one line per record and drops sections the search artifact keeps
  (next-tool suggestions stay, retries first), with compact JSON (20 records: 23.8 to 9.6 K characters);
  `options="summary"` keeps abstract snippets. `fetch_article_details(fields=...)`
  returns only the requested fields (for example
  `"publication_types,integrity"`), one small row per record.
- **Responses that hosts show inline.** `unified_search` and
  `fetch_article_details` stay within `PUBMED_RESPONSE_BUDGET_CHARS` (45,000
  characters). Claude Code saved 147-490 KB search results to files in the R1
  harness; agents grepped them for PMIDs and missed what the response said.
  Over budget a response drops JSON indentation, trims sections the artifact
  keeps, steps record detail down to a one-line `list`, and only then omits the
  lowest-ranked records, reporting each step in `response_budget`; explicit
  `full_records` and `fetch_article_details` keep records whole and name the
  call for the rest. A 100-record default search now arrives inline at about
  43,000 characters with every record listed.
- **Complete PubMed result sets in one call: `unified_search(options="all")`.**
  Retrieves every PubMed record of the query through the History Server (up to
  10,000; larger sets are refused, not truncated), saves it as an exhaustive
  pipeline named from the query and year range, and returns the first 100
  one-line records with `next_page` and the `pipeline_screening` queue. The R1
  harness found agents treating a 100-record ranked sample as the whole set:
  every missed included study ranked below the first 100 of 455 matches, and a
  three-call recipe for the full set was seen and ignored. A ranked search whose
  PubMed set is larger (from `limit` 20) leads with this call in `completeness`
  (JSON) or a **Not the complete set** line (Markdown); a refused
  `options="systematic"` PubMed search names it too, and the systematic-search
  skill no longer routes PubMed to `systematic`, which never included it.
- **Publication integrity notices.** PubMed records now keep their
  `CommentsCorrections` retraction, partial-retraction, expression-of-concern,
  erratum and update links, OpenAlex works request `is_retracted`, and Crossref
  `updated-by` notices are read when present. Every article carries an
  `integrity` block (`status`, `caution`, the notice PMID or DOI, and which
  sources were checked). No extra request is made.
- `unified_search` Markdown and `fetch_article_details` show an **Integrity**
  line only for flagged records; summary and compact JSON rows include
  `integrity` only when a notice exists, so clean rows do not grow.
- `verify_reference_list` adds per-row `integrity` and a top-level
  `integrity_alerts` list, and puts a caution note first when a cited work was
  retracted or received an expression of concern. A `none_found` status means
  no provider recorded a notice; it is not a validity judgement.
- **Experimental hybrid search (`unified_search(options="hybrid")`).** The
  caller's query runs on PubMed as written (default precision-first tiers,
  MeSH and field tags included) while a tag-free translation runs on Europe PMC
  full text and OpenAlex (semantic, with keyword fallback). Records are ordered
  by reciprocal-rank fusion of provider ranks and list `found_by`; the `hybrid`
  block discloses each channel's query and mode, clauses applied on PubMed
  only, and failed channels. `breadth_quota` optionally reserves slots for
  records PubMed did not return. Opt-in; the default search is unchanged.
  **Measured, not assumed:** in the live pilot benchmark
  (`scripts/benchmark_hybrid_search.py`, six systematic-review topics, proxy
  gold) hybrid did not improve recall over the default, the quota lowered it,
  and OpenAlex semantic search was unavailable on every run without an API key.
- **Retrieval benchmark** dispatchable from CI (`run_hybrid_benchmark`), no LLM
  calls. Its first runs also measured the default search at about four times
  the recall@50 of PubMed Best Match on plain-language questions.
- **Opt-in `core` tool profile** (`PUBMED_TOOL_PROFILE=core`): publishes 11
  research tools with 1.7 K-character English instructions instead of 45 tools
  and 21 K characters (70 KB instead of 245 KB of tool definitions, measured on v0.13.0).
  Next-tool suggestions never name a tool outside the published profile. The
  default stays `full` until the harness evaluation compares both profiles.
- **Local MeSH vocabulary** (`infrastructure/mesh`): NLM descriptor and
  supplementary-concept XML is stream-parsed into a SQLite store indexed by the
  same term key exact matching uses. It answers `lookup_mesh_records` for
  `generate_search_queries`, MeSH correction and the semantic enhancer with NCBI's
  acceptance rules: a record must hold one of the phrase's searched surface forms
  and equal it as a preferred or entry term. On 110 Cochrane review topics 108 map
  exactly as through NCBI; the remaining differences are records NCBI's search
  cannot reach or NCBI's broader `(-)-Ketamine` match.
- `PUBMED_MESH_RESOLVER`: `hybrid` (default) uses the local store when installed
  and checked within `PUBMED_MESH_MAX_AGE_DAYS` (default 45), otherwise NCBI and a
  background update; `local` never contacts NCBI or PubTator3 for MeSH; `network`
  keeps the previous behaviour. Also `PUBMED_MESH_DIR`, `PUBMED_MESH_AUTO_UPDATE`,
  `PUBMED_MESH_UPDATE_INTERVAL_HOURS` and `PUBMED_MESH_YEAR` (pin a production year).
- Background maintenance installs a missing store and rechecks NLM with conditional
  requests (an unchanged vocabulary costs two `304` responses); a changed file is
  rebuilt incrementally by record content hash, published atomically, and the
  previous version kept. Updates are serialized by a lock file and back off for an
  hour after a failure. The production year follows the UTC calendar year.
- `pubmed-search-mcp-mesh` command: `status`, `update [--force] [--year]`, `verify`
  and `lookup`.
- `generate_search_queries` reports `coverage.mesh_vocabulary` (mode, source,
  production year) and `mesh_ui` (MeSH Unique ID) per mapped MeSH term.
- `unified_search` JSON reports `source_metadata.pubmed.mesh_concept_agreement`:
  the concepts it mapped compared with PubMed's automatic term mapping of the same
  ESearch, at no extra request.
- `scripts/evaluate_mesh_vocabulary.py`: local vs NCBI parity, ATM agreement and
  latency on a reproducible review-title corpus.
- `scripts/perf/unified_search_latency.py`: offline latency, session-growth and
  `tools/list` size baseline with stand-in upstreams.
- `scripts/benchmark_claude_code_harness.py` and `scripts/benchmark_tool_profile.py`:
  Claude Code agent harness with live deterministic grading and tool-description
  ablation arms (full, compact, headline-only, compact plus skills).

### Changed

- The pre-push gate (`scripts/check_repo.py full`) first runs every pre-commit
  hook on all files, skipping only the commit-time branch and size guards and
  ignoring an inherited `SKIP`. Ordinary CI never ran these hooks, so a clone or
  cloud container without installed git hooks could push code that fails them;
  this release had four Bandit findings and six files with stray module strings.
  The gate sets `PUBMED_HOOK_SCOPE=all` so the ten hooks that read the staged
  diff themselves judge every tracked file (`scripts/hooks/hook_scope.py`);
  that found a bare `type: ignore`, two unannotated tenant-root reads, two files
  without `from __future__ import annotations`, and a PDF diffed as text (PDFs
  are now `binary` in `.gitattributes`).
- Semantic enhancement maps the whole query with the local vocabulary's
  longest-first exact phrase rules in about 1 ms: "postoperative delirium" becomes
  Emergence Delirium and "EEG" Electroencephalography. Persons, publication types,
  geographic names and the H-L branches never become entities. In `hybrid` only
  gene-symbol-like leftovers (`BRCA1`, `TP53`) go to PubTator3. With PubTator3
  alone, "versus"/"vs" no longer take a lookup slot and acronyms are no longer
  dropped by length.
- Supplementary-concept entities search `[Supplementary Concept]`.
- Deep search starts the exact tier while entities resolve; the broker waits for
  entities only before broadening and ranking reads them after resolution, so
  strategies, fill decisions and ranking are unchanged.
- Session updates no longer deep-copy the whole session as a rollback point or
  re-serialize it through a recursive copy; session files are compact JSON. The
  40th search in a session costs the same CPU as the first.
- Keyless Semantic Scholar requests retry a 429 once instead of three times.
- Unpaywall search enrichment runs five lookups at a time at 20 requests/s.
- A `unified_search` query with PubMed field tags (`[tiab]`, `[Title]`,
  `[MeSH Terms]`) and no `sources` now searches PubMed instead of failing; an
  explicit mixed source expression is still rejected before any request. With
  `options="native_semantic"` or `"systematic"`, which PubMed does not support,
  the request is rejected instead of quietly becoming a PubMed keyword search.

### Fixed

- PubTator3 entity resolution never worked against the live API: autocomplete and
  relations answer with a top-level JSON array, which the client rejected as a
  schema error, so semantic enhancement resolved no entities while still spending
  about 1.5 s per cold search. The relations path also requested a 404 URL. Only a
  hit whose matched name or synonym equals the whole term now resolves:
  autocomplete matches prefixes, so "ICU" returned gene AGO1 (synonym "ICU9") and
  "ED" Edetic Acid.
- A source in a long upstream rate-limit cooldown (30 s after exhausted 429
  retries) fails fast with `retry_after` instead of holding every search until the
  25 s deep-search strategy timeout.
- The saved `query_strategy.json` and the search run's saved plan now list the
  entity-derived fill tiers that resolved after the exact tier started; they
  listed only the exact tier, so `generated_strategies` disagreed with
  `strategies_generated`.
- `docker-compose.service.yml` forwards `PUBMED_PIPELINE_RUN_TIMEOUT_SECONDS`,
  `PUBMED_PIPELINE_MAX_EXTERNAL_CALLS` and the MeSH settings from
  `.env.service.example`; the compose file lists its environment explicitly, so
  values set in `.env` never reached the container.

## [0.12.0] - 2026-11-25

Fulltext acquisition beyond PMC XML for host agents, plus agent-facing fixes
found by the first Claude Code harness pilot (Haiku 5.5): a transient NCBI
failure that the agent read as a query problem, structured search responses
too large for an agent context, and PubMed records that never carried their
article type or PMCID.

**Upgrade note:** `unified_search` JSON/TOON articles are now summary records.
Consumers that import `articles` wholesale (for example Zotero Keeper
`import_articles`) must pass `options="full_records"`; versions before 0.12.0
reject that option and already return complete records.

### Added

- `get_fulltext` reads the public PMC article page (`pmc_html`) for an explicit
  single-article request when the XML sources fail, have no body or are front
  matter only (for example JAMA records in PMC); search prefetch, batch and
  pipeline paths never use it. Requires `NCBI_EMAIL` (otherwise skipped as
  `not_configured`; placeholder contacts are never sent); 1 request/s, rolling
  hourly budgets per process and per tenant, per-tenant cache, redirects
  limited to NCBI hosts, back-off on 429, 403 or a bot challenge. Disable with
  `PUBMED_FULLTEXT_PMC_HTML=false`.
- `fulltext_plan` (JSON and Markdown) in `get_fulltext`: ordered next steps when
  no usable body is returned (`retry_later`, `host_fetch`, `download_oa_pdf` for
  verified open access only, `download_pdf` for free-to-read copies,
  `check_access` for unknown access, `expand_discovery`, `institutional`,
  `zotero_attachment`, `ask_user_for_pdf`), each with legal guidance and a
  `register_fulltext` call shaped for what the caller may use.
- `register_fulltext` tool (44 tools): register article text the host agent or
  user obtained (content, or a local file in the workspace, notes directory,
  tenant intake folder `<data>/fulltext/intake` or `PUBMED_FULLTEXT_INTAKE_ROOTS`)
  with required provenance. Stored per tenant as `agent_supplied`/`user_supplied`
  and reused by `get_fulltext`, notes and Chronicle evidence, never as
  provider-verified text. The newest registration wins per article across PMID,
  PMCID and DOI; registrations without body sections are kept as a
  `supplied_fulltext` note and never hide provider fulltext. Annotated
  destructive (it replaces the served text).
- `get_fulltext` fields and codes: `use_registered_fulltext` parameter,
  `fulltext_origin`, `fulltext_retrieval`, `supplied_fulltext`,
  `fulltext_provenance: "supplied"`; notices `supplied_not_verified`,
  `supplied_no_body`, `pdf_only`; skip reason `not_configured`.
- Settings: `PUBMED_FULLTEXT_PMC_HTML` (default true),
  `PUBMED_FULLTEXT_PMC_HTML_HOURLY_LIMIT` (60/process),
  `PUBMED_FULLTEXT_PMC_HTML_TENANT_HOURLY_LIMIT` (20/tenant),
  `PUBMED_FULLTEXT_INTAKE_ROOTS`.
- Agent Plugin skill `pubmed-fulltext-access` and server/Copilot/Cline guidance
  for the plan-then-register flow.
- Agent harness evaluation plan and the first Claude Code pilot report
  (`docs/design/AGENT_HARNESS_EVAL.md`,
  `docs/reports/claude_code_harness_pilot_2026-11-25.md`).

### Changed

- **`unified_search` JSON/TOON articles are summary records by default**
  (1.1-1.2 KB per PubMed record on the pilot payloads instead of 4.0-6.5 KB;
  the same live 30-record search fell from 190 KB to 59 KB): `rank`,
  `pmid`/`doi`/`pmc` (plus other provider IDs when present), `title`, `year`, `journal`, `first_author`,
  `author_count`, `publication_types`, a 400-character `abstract_snippet` with
  `abstract_truncated`, `source`/`sources`, open-access flags, rank scores and
  compact `retrieval` provenance. A top-level `record_detail` block says how to
  get complete records, and the response's `artifact` locator no longer embeds
  the artifact summary that repeats `source_metadata`. **Opt in to the previous
  complete records with `options="full_records"`** (exclusive with `compact`);
  the artifact `results.json`, Markdown output, pipeline mode and the Python
  SDK are unchanged. Consumers that import `articles` wholesale (for example
  Zotero Keeper `import_articles`) must add `options="full_records"`.
- Transient source failures carry a short message naming the failure class and
  upstream exception type (for example `Upstream transport failed (URLError)`,
  `Upstream request failed (HTTP 503)`), never the upstream message or URL.

### Fixed

- **Transient NCBI failures are retried and reported as retryable.** Bio.Entrez
  runs with `max_tries=1`, but the shared transport kernel only retried httpx
  transport errors, so `URLError` (DNS failure, connection reset, socket
  timeout), `RemoteDisconnected`, `IncompleteRead` and SSL EOF failed on the
  first attempt and surfaced as `kind: "unexpected"`, `retryable: false`.
  These are now retried within the existing total-timeout bounds and classified
  as `timeout`/`transport` (HTTP 408/425/429/5xx as `http`/`retryable`, NCBI
  "temporarily unavailable"/backend errors as `retryable`) with
  `retryable: true`, listed in `search_status.retryable_sources`, and given a
  `suggestion` to repeat the call. The same classification applies to httpx
  providers on the broker path (Europe PMC, OpenAlex, Semantic Scholar, CORE,
  Scopus, Web of Science), whose sanitized timeout/transport failures were
  also reported as `unexpected`.
- After a retryable failure that left the result under-filled, `next_tools[0]`
  is the same `unified_search` call with the same arguments; query rewriting
  (`generate_search_queries`) is no longer suggested when a transient failure is
  the only reason nothing was returned. Programming errors (including a
  `ValueError` whose text mentions "timeout") stay `unexpected` and are no
  longer retried.
- **PubMed records now carry their article type, PMCID and open-access flag.**
  The EFetch parser emits `publication_types` and `pmc_id`, but
  `article_from_pubmed` read `article_type` and `pmc`, so every PubMed record in
  `unified_search` and pipelines was `article_type: "unknown"`, `pmc: null`
  and not open access (0 of 30 in the pilot search; 30 typed and 9 with a PMC
  copy after the fix). Types follow the study-design precedence (notices are
  `other`, protocols are not typed as their trial, preprints are `preprint`);
  PMCIDs are normalized and mark the record `green` as for Europe PMC records.
  `ranking="quality"` and the quality part of balanced ranking now see the
  type, Markdown shows the study-type and OA lines, the pipeline
  `article_types` filter keeps typed PubMed records, pipeline run records
  export PubMed publication types instead of `unknown`, and PMC-backed PubMed
  results become eligible for the bounded `fulltext="prefetch"` (at most three
  Europe PMC XML jobs). Unpaywall enrichment no longer queries records already
  open in PMC, and a PubMed record indexed as `Preprint` is excluded by default
  like other detected preprints (`options="include_detected_preprints"` keeps
  it).

### Security

- Supplied content and PMC pages are parsed in linear time with hard caps on
  size, elements, depth and sections (breaches are `invalid_input`); intake
  parsing, file reads and store writes run off the event loop.
- `register_fulltext` refuses network-share, device and extended-length paths
  before any filesystem call, reads a file once with an identity check, refuses
  JATS/PMC pages that declare another article, and redacts credentials and
  signed query values from `source_url`.
- Outbound fetches can be limited to an allow-list of hosts across redirects.

## [0.11.0] - 2026-11-25

Systematic-review and evidence-quality release. A field benchmark on a PACU
processed-EEG question compared this server with a plain agent using NCBI
E-utilities and found the cases fixed below.

### Added

- **Exhaustive PubMed retrieval for saved pipelines** (`retrieval: exhaustive`): the complete PMID set via the E-utilities History Server up to `max_records` (≤ 10,000; larger counts are refused, not truncated), metadata in batches, the full set persisted as a run artifact and a bounded preview in the response.
- **PRISMA-S run records**: database/platform, saved and executed queries, PubMed QueryTranslation and not-found lists, counts, filters, UTC time, server version, config hash/SHA-256 and an immutable config snapshot. `get_pipeline_history(view="run" | "prisma_s" | "records")` adds a PRISMA-S table (Markdown and CSV); `prepare_export(pipeline_run=...)` exports a run's full set as RIS, CSV, CSL-JSON, BibTeX, MEDLINE or JSON.
- **`block_analysis` pipeline action**: counts per concept block, cumulative AND, records removed by NOT and each term's unique contribution, with a separate bounded count quota; terms PubMed could not resolve are marked.
- **`pipeline_screening` tool** (43 tools in total): per-PMID title/abstract and full-text decisions, automatic queueing of records from update runs, reviewer conflicts and PRISMA 2020 flow counts in a cross-process-safe SQLite log.
- **Automatic MeSH correction in `unified_search`**: when PubMed reports a `[Mesh]` clause as not found, the exact tier is re-run with an exact entry-term fix or, for terms with no MeSH record, the original words as text words OR a related heading ranked by exact PubMed recall/precision (F1). Disclosed as `mesh_correction`, a Markdown line, `query_strategy.json` and an audit check; opt out with `options="no_mesh_correction"`. Saved pipelines are never rewritten: they record suggest-only corrections in run warnings and PRISMA-S notes.
- PubMed search pages return ESearch diagnostics (`query_diagnostics`: translation, WarningList, ErrorList) and surface unresolved clauses as source warnings.
- `generate_search_queries` returns `co_occurrence` MeSH candidates with evidence for unmapped phrases; they are never promoted to confirmed `mesh_terms`.
- NCBI PMC fulltext fallback (`efetch db=pmc`, ESummary PMCID/DOI lookup) when Europe PMC fails, has no body or is slow; publisher-restricted PMC records are reported as `front_matter_only`. Overall `get_fulltext` deadline (`PUBMED_FULLTEXT_DEADLINE_SECONDS`, default 90 s) with `sources_skipped`; `PUBMED_FULLTEXT_NCBI_PMC_FALLBACK=false` disables the fallback.
- Research Chronicle highlights quote one verbatim abstract sentence (CONCLUSIONS first) with section and character offsets; `extractive_highlights` and `study_design_labels` audit checks.
- Claude Code's `CLAUDE_PROJECT_DIR` is used as the workspace root when `PUBMED_WORKSPACE_DIR` is unset.

### Changed

- **`unified_search` deep strategy is precision-first**: the caller's query gets the full per-source `limit`; only when it returns fewer eligible records does the server fetch deeper, then run `entity_semantic` and `broad_tiab` to fill the remaining slots. Broadened records rank after exact matches, carry per-article `retrieval` provenance (Markdown 🔻) and are disclosed in a `search-broadening/v1` block (Markdown, JSON/TOON, SDK, `query_strategy.json`, audit). `options="no_relax"` disables all broadening. Deep `budget` metadata reports `policy/requested/fetched/returned`.
- `generate_search_queries` confirms a MeSH mapping only when a phrase equals the descriptor's preferred term or an entry term (case, hyphen spacing and simple plurals ignored); results carry match evidence, `mesh_candidates` and `unmapped_phrases`, and a topic needs about 3 NCBI requests instead of dozens.
- Research Chronicle labels entries by study design from PubMed publication types (heuristics only as a marked fallback), applies NIH iCite metrics in pmids mode, and excludes topic-restating descriptors from branch formation.
- `verify_reference_list` rows add `corrections`, `attempted_strategies`, parsed `authors`/`issue` and `resolution_method: "metadata_search"`.
- `get_pipeline_history` shows run IDs, retrieval mode, PubMed total and strategy hashes; `unified_search` and scheduled pipeline runs share one recorder.
- `delete_pipeline` refuses to delete a screening log that holds decisions unless `delete_screening_log=true`.
- **Storage location**: with `scope: auto`, servers started by Claude Code (via `CLAUDE_PROJECT_DIR`) or the HTTP launcher store pipelines in `<project>/.pubmed-search/` — including run record sets with titles and abstracts, the SQLite screening log and reports. A newly created directory gets a `.gitignore` that ignores everything (with a recipe to share only `pipelines/*.yaml`); existing directories are never changed. Set `PUBMED_WORKSPACE_DIR` or save with `scope: "global"` to choose another location.
- `retrieval.exhaustive` is true only when every search feeding the final record set was exhaustive; runs mixing exhaustive and bounded searches report `mode: "mixed"`, are not auto-registered for screening, and PRISMA identification counts the search set before pipeline filters (`records_marked_ineligible_by_automation`; screening log schema v2, migrated automatically).
- `unified_search` deep mode: `budget.allocated` remains as a deprecated alias of `requested`; attempts no longer use `status="skipped_budget"` (an unneeded strategy is `status="skipped"` with a `skip_reason`); `search-broadening/v1` adds `failed_attempts`, and `applied`/`mechanisms` count only requests a provider answered. One deep search is bounded by an overall deadline (3 strategy timeouts, 75 s by default) that includes MeSH correction.
- `verify_reference_list` rows may include `corrections_withheld_reason` and `identifier_assessment`; rows whose PMID/DOI is probably wrong are `unresolved` with `matched_article: null`.
- Boolean operators follow PubMed's own rules (verified live): `or` and `not` work in lowercase, a lowercase `and` is a stopword, and mixed-case words are never operators; MeSH correction, topic mapping, block analysis and the query validator share this rule.
- `get_fulltext`: an NCBI publisher restriction no longer cancels a Europe PMC fetch that is already running.

### Fixed

- `verify_reference_list` takes the year from its citation position, keeps titles containing years intact, and finds real but mis-cited references (wrong year/volume) with a year-tolerant title-word and author/journal/volume/page search, reporting field corrections instead of `unresolved`. Long titles are no longer sent as one quoted phrase (PubMed `QuotedPhraseNotFound`).
- `generate_search_queries` no longer maps stopword-bounded fragments or scope-note mentions to unrelated MeSH descriptors (e.g. "length of" → 3-Hydroxyacyl-CoA Dehydrogenase).
- Expert Boolean queries that already fill the limit are no longer diluted by broadened results, and deep searches no longer return fewer results than requested because of a parallel budget split.
- `get_fulltext` no longer reports upstream outages, rate limits or timeouts as fulltext cache errors; each source reports a typed `source_errors[].code`.
- Research Chronicle no longer labels randomized trials whose abstracts mention adverse events as "Safety Alert".
- Saved pipelines are no longer capped at 100 records and PRISMA-relevant run metadata (executed query, total count, config hash) is no longer lost.
- Reference verification proposes field corrections only when at least two independent cited fields corroborate the record beyond the title, locator or identifier that found it, so a likely fabricated citation is no longer "corrected" into another real paper; a cited PMID/DOI contradicted by the other fields no longer ends resolution. Access dates and title years are no longer read as the publication year, different non-Latin titles no longer compare equal, and year parsing is linear-time.
- Screening: returning to an earlier decision (include → exclude → include) is recorded and counted; without `decision_id` only an exact repeat of the reviewer's latest decision is a replay.
- Exhaustive runs keep their complete PMID set when the run deadline interrupts metadata (`metadata_error`); filters keep metadata-less records and report `metadata_missing`; recording a 10,000-record run no longer blocks the event loop; `delete_pipeline` checks screening decisions atomically and leaves a retryable state on locked files; persistence failures and export completeness are disclosed; MeSH suggestions never starve required retrieval calls; same-name workspace/global pipelines stay in their own scope; record sets page beyond 10,000.
- MeSH auto-correction never changes a query's meaning: a `/` is a qualifier only for real MeSH subheadings (`"Ischemia/Reperfusion Injury"[Mesh]` → `"Reperfusion Injury"[Mesh]`), qualifiers are checked against each heading's allowable qualifiers, and inside a NOT operand — in every tier, including broadening and auto-relax queries — only an equivalent exact fix is applied (others are listed in `mesh_correction.suggestions`). MeSH phrase mapping keeps comma-inverted headings, folds Unicode hyphens, no longer depends on lookup order, and never caches a truncated MeSH search.
- Fulltext: an NCBI efetch HTTP 200 with an `<ERROR>` envelope or empty body is `invalid_response`, not complete coverage; only the main JATS article is extracted (never `<sub-article>` bodies); cancelled attempts are reaped; the PDF downloader gets the remaining request budget.
- Broadening disclosure: relaxed records are no longer also counted as exact, failed or timed-out broadening is reported as failed, `contributed` excludes ineligible records, deep-fill counting uses the aggregator's dedup rules, and a failed deep MeSH re-run no longer marks PubMed partial.
- Research Chronicle never quotes funding, registration, licence or publisher statements as the authors' words; sentence splitting keeps abbreviations, decimals and units; non-randomized/quasi-randomised studies, protocols, errata and retractions are no longer labelled RCTs or trial milestones; milestones that 0.10 emitted for observational designs are restored; abstract-pattern milestones ignore background mentions; unknown citation counts show as unknown; truncated abstracts are disclosed.

## [0.10.0] - 2026-11-20

### Added

- Bounded PubMed concept-block comparisons with saved evidence, compact provider warnings and an offline review table in the systematic-search skill.
- A [blinded, four-review evaluation](docs/reports/mesh-preflight-2017/README.md) with frozen inputs, decisions and offline scoring.
- A research workspace skill and MCP tool for recording questions, branching
  investigations, evidence locators, and unresolved actions across sessions.
  Each tenant has a local journal. Stable record IDs allow clients to retry a
  write and detect conflicting submissions.
- Source-checkout plugin builds with `scripts/build_agent_plugin.py --dev-output`
  for trying branch features in a compatible agent client.

## [0.9.0] - 2026-11-20

### Added

- Chronicle maps now surface dated topic-divergence candidates, earlier
  counterexamples, comparative and consensus sources, and yearly branch counts
  with revision denominators. Milestones expose recorded scoring inputs and
  reading representatives from smaller branches. The timeline recognizes the
  PubMed publication type `Consensus Statement`.
- Chronicle revision diffs identify which records behind each added branch were
  already present and which were newly observed in the compared revisions.
  Rebuild summaries show both counts. Evidence projections expose normalized
  full-text lookup identifiers and count stored full-text artifact links.
- Agent workflows document optional Zotero library cross-checks, Europe PMC
  section searches, and passage verification when only an abstract is available.

### Fixed

- An unsuccessful Chronicle evidence refresh now distinguishes a successful
  empty search from an upstream retrieval failure and suggests a local read.
- Pin line endings for plugin manifests, mirrored skills and checksummed
  publication sources. Windows validation now handles UTF-8 gate inputs,
  long pytest case names and hosts without symlink creation rights.
- Isolate the release checks from the Git working tree that invoked the push.
  Temporary repositories used by tests keep their own index and configuration.

## [0.8.0] - 2026-10-20

### Added

- Package the server and research skills as a portable [Agent Plugins 1.0.0](https://agent-plugins.org/) plugin under `plugins/pubmed-search/`, kept in sync by `scripts/build_agent_plugin.py`.
- Add `server.json` and a tag-release job that publishes `io.github.u9401066/pubmed-search-mcp` to the official MCP Registry, which feeds GitHub's MCP Registry.
- Add `options="exclude_seen"` to normal `unified_search` calls: exclude articles
  returned by earlier completed/partial searches in this session by PMID or
  normalized DOI before applying `limit`. Report excluded counts or unavailable
  history; reject the option with `pipeline=`.
- Add bounded multi-seed citation expansion with `seed_limit` (1–10) for pipeline
  `related`, `citing`, and `references` actions, plus a `snowball` template that
  searches, expands citing/referenced articles, and union-merges results.

### Changed

- Scheduled pipelines honor `diff_mode`: append new articles and removed PMIDs
  (up to 20 each), or a first-run baseline. With `notify` enabled, persist the last
  run ID and new/removed counts; `list_pipelines` points to execution history.
- Chronicle rebuilds include a bounded changes-since-previous-revision section in
  default summary output: entries, evidence, branches, scope and audit changes,
  with up to five added titles. Machine outputs are unchanged; an unreadable
  predecessor produces `Change summary unavailable` without failing the summary.
- Validate registry metadata with a pinned, checksum-verified `mcp-publisher` and
  check plugin drift before PyPI upload; publish to the registry afterward using
  GitHub OIDC. Release smoke checks exact-wheel metadata, the registry ownership
  marker, and all 41 tools through the installed console script with only
  registry-declared application environment variables.

### Fixed

- Escape the search query shown in the docs site's empty search result.

## [0.7.7] - 2026-10-01

### Changed

- Replace mock-only workflow checks with real loopback provider HTTP, JSON/JATS/
  PubMed XML parsing, fulltext prefetch reuse, note/CSL export and session reads.
  Production stdio/HTTP smoke now verifies rejected writes, one corrected retry,
  persisted pipelines across restart, data-root isolation and deletion.
- Share one fresh production-only installation across artifact tests; rebuild the
  sdist and compare every wheel entry. Test exact release distributions before
  publishing them. Container smoke now verifies a running non-root service and
  real HTTP/MCP calls instead of CLI help alone.
- Keep lint, types, documentation and full regressions in local `pretest`/`full`;
  retain independent Ubuntu/Windows artifact/runtime smoke in CI. Tag publication
  requires merged source with successful mainline CI and no longer repeats the
  entire unit suite. Release-branch pushes no longer duplicate PR runs.
- Record per-step validation evidence without caching successful results. Remove
  64 reviewed vacuous, duplicate or obsolete tests with retained-coverage mappings.
  Preserve security, malformed-input, cancellation and provider-quota regressions.

### Documentation

- Publish the testing policy, phased review and removal ledger; update website,
  Wiki, contributor/agent guidance and memory. No tool API or provider-limit change.

## [0.7.6] - 2026-10-01

### Added

- Opt-in `unified_search(fulltext="prefetch")` prepares known PMC XML for eligible
  top-three results without waiting. Bound queued work, response size, deadlines
  and memory; share existing provider limits and disable speculative retries.
- Reuse tenant/server-scoped XML and in-flight retrieval across fulltext reads,
  preserving independent section selection and cancellation ownership. Keep
  search responses compact and avoid polling, PDF/browser/institutional prefetch.

### Fixed

- Promote queued, not-yet-started XML prefetch to foreground reads without
  duplicating an active download; preserve reader cancellation and provider limits.
- Include native `read_request` arguments in prefetch rows and report the actual
  operator candidate limit, so agents can read directly without polling or guessing.
- Separate structured section selection from retrieval and rendering. Report
  available/unmatched titles; never substitute abstracts for missing body sections
  or start PDF fallback just because a filter missed. Abstract-only XML remains
  eligible for normal fallback rather than claiming successful fulltext.
- Consolidate fulltext request construction across identifier kinds and exercise
  handoff arguments through real stdio, HTTP and fresh-wheel acceptance.
- Skip Unpaywall link enrichment when structured fulltext has already succeeded
  and `get_fulltext(include_pdf_links=False)` requests only text.

## [0.7.5] - 2026-10-01

### Changed

- Organize canonical documentation into guides, development, architecture,
  providers, research, design and publication directories. Preserve website routes
  and Wiki page names; record changed repository paths in the document move map.
- Replace the old paper with an evidence-linked manuscript, reviewed bibliography,
  proposed native/package evaluation and a local PDF/arXiv source builder. Preserve
  old publication originals and correct software author metadata.
- Validate whole-repository file ownership and pinned manuscript evidence locally,
  without adding a cloud job or starting a full agent benchmark.
- Close the mobile documentation menu when selecting the already-active page.

### Fixed

- Apply one input contract across all 41 tools: automatically correct declared
  JSON containers/code fences, decimal numeric strings, explicit true/false text,
  and unambiguous enum/discriminator spelling before strict validation.
- Reuse PMID/PMCID/DOI/NCBI field types across tools. Parse official article URLs,
  inline identifier backticks, JSON/delimited PMID batches and Markdown lists.
  Reject entire invalid batches; preserve order and validate before deduplication.
- Publish accepted transport alternatives in inputSchema (contract metadata v4),
  with safe normalization metadata that preserves existing success bodies.
- Return structured pre-execution errors with stable codes, exact JSON Pointers,
  accepted constraints and recovery guidance; never echo rejected values or keys.
  Execution failures never claim that nothing ran.
- Preserve precise JSON syntax/duplicate-key/size errors for PMID batch strings,
  including typed validators. Match decimal alternatives in integer/number unions;
  keep enum/string unions from rewriting free text or widening bounded schemas.
- Include input-contract regressions in the independent CI smoke gate.
- Anchor PMID prefixes to prevent embedded text becoming a different ID. Reject
  foreign/ambiguous article URLs, duplicate JSON keys and non-finite constants.
- Validate native/corrected input schemas and one repaired retry for all 41 tools
  over real stdio, HTTP and installed-wheel transports. Add regressions for the
  reported nine-PMID request, partial-batch prevention and concurrent isolation.

## [0.7.4] - 2026-09-18

- Start pipeline steps when their own dependencies finish; preserve deterministic
  result order, aggregate budgets, branch isolation and cancellation ownership.
- Protect upstream APIs: apply rate permits after concurrency admission, allow
  queued waiters to observe new cooldowns, preserve full `Retry-After`, and share
  a cooldown from the first header-less 429. NCBI gets one shared operation slot;
  BaseAPIClient sources default to two shared slots without raising request rates.
- Reconcile shared concurrency with the smallest requested limit, preserving FIFO
  admission and returning cancelled reservations. Upstream cooldowns survive the
  initiating caller's exhausted time budget.
- Prevent cancelled Entrez threads from starting queued requests, close response
  handles arriving after cancellation, and relay late 429 cooldowns to the owning
  loop even when the original waiter has gone away.
- Add an offline executor/MCP latency comparison with equivalent IDs and call
  counts. Archive historical Phase documents with old-path pointers and publish
  documentation, report and maintenance-script indexes.

## [0.7.3] - 2026-09-15

### Fixed

- Preserve article identity, zero-valued citation metrics, nullable metadata,
  structured author order, and valid publication dates across source mapping,
  deduplication, ranking, timelines, and citation exports.
- Keep provider outages, partial coverage, rejected payloads, and successful
  empty results distinct through application execution and MCP error responses;
  verify returned identifiers before trusting reference or figure metadata.
- Harden pipeline replay, report serialization, session/artifact persistence,
  Chronicle lineage, and diagram escaping. Dry runs report planned steps without
  claiming execution; metric heuristics no longer imply clinical evidence grades.
- Bound browser retrieval by deadlines and file limits, clean up cancelled
  workers' listeners, and restrict institutional resolver mutations to trusted
  local identities. Preserve export limits and reject unsupported official
  abstract suppression explicitly.
- Validate frozen-corpus IDs and integer budgets before execution, atomically
  publish evaluation audits, verify checkpoint traces during resource accounting,
  and reject unknown completion states or mismatched cross-revision adapters.
  Hide SDK API keys from configuration repr output.
- Include concurrency-slot and cooldown-lock waits in the transport's total
  timeout; avoid constructing work after its deadline. Caller cancellation no
  longer trips circuit breakers or consumes half-open recovery capacity.
- Reject corrupt cache timestamps and negative capacities, enforce capacity on
  reload, and reuse unique-temp atomic persistence. Reject nonfinite rate/retry
  delays and invalid batch sizes; preserve explicit zero-second retry guidance.
- Ignore empty credential values during extraction/redaction so unrelated text
  cannot expand into per-character redaction markers.
- Normalize cache envelope metadata while preserving original article payloads;
  integer years, null optional fields, and structured authors now survive memory
  and disk round trips. Preserve explicitly injected empty article caches.
- Handle blank/null authors and single author strings in citation exports; share
  family-first author formatting between RIS and BibTeX.
- Convert malformed DOI URLs into the domain validation error, so optional DOI
  normalization returns no match instead of leaking a URL parser exception.
- Reject invalid complexity samples, unknown benchmark targets, and cache misses
  in the cache-hit benchmark. Recognize installed CLI entrypoints in import audits.
- Use one publication date parser for timeline ordering and milestone/event
  construction; reject booleans as months instead of interpreting `true` as January.
- Add an explicit research-skill installer that preserves existing whole skills
  and user settings; repeated installs add missing skills without mixing versions.
- Route generic Cline validation/project rules to PubMed's own workflows and
  scope sibling-project guidance away from this repository's Python scripts.

### Changed

- Complete all ten core-review phases: 223 source files, 456 classes and 2,445
  functions/methods/nested functions, with 2,901 authored decisions and current
  file hashes. No core entries are pending, stale, or follow-up. This records
  self-review and local regression evidence, not a new public benchmark score.
- Reuse application query-material fallback, pipeline config serialization,
  iCite filtering/sorting, and shared atomic file persistence instead of parallel
  implementations in MCP wrappers or evaluation helpers.
- Share NCBI's optional-string setting normalization and use dataclass context
  replacement in specialized exceptions instead of copying every context field.
- Move the final PDF fallback from the MCP tool into the fulltext application
  service. Standard and extended policies share download/coverage/cleanup logic,
  preserve acquired text after cleanup failures, and honor policy opt-out.
- Add a Git-visible symbol inventory and hash-bound review ledger. Local full
  validation regenerates counts; explicit review completion rejects pending or
  stale entries instead of equating static analysis with semantic review.
- Install both commit and push hooks by default. The shared full local gate runs
  lint, format, async checks, types, and all non-live tests before push, using one
  pytest process. Keep upstream Semgrep rule downloads explicitly manual.
- Run one independent cloud smoke job by default; move the full compatibility
  matrix, Mermaid rendering, and container smoke to opt-in extended CI. Keep
  complete tag-publication verification and all-tool fresh-wheel acceptance.
- Remove duplicate and ineffective coverage-driven tests while retaining stronger
  contract suites; replace test-generation guidance with focused regressions.

## [0.7.2] - 2026-09-09

### Fixed

- Align BM25 document statistics and scoring tokenization, preserve short
  biomedical terms, and exclude PubMed field tags, Boolean operators, and
  duplicate query terms from lexical relevance scoring.
- Share RRF across pipeline and ranking: count each document once per list,
  retain its first rank, and give absent documents no vote.
- Rank pipeline output using executed queries from successful search ancestors
  before applying the result limit.
- Require consistent supplied metadata for reference verification; DOI searches
  use exact normalized identifiers, PMID fetches validate returned identities,
  and identifier-only citations no longer invent authors or publication years.
  Existing typed source failures and batch isolation remain in place.
- Share DOI/PMC normalization across article identity and merging; recognize
  modern PMC URLs, normalize PMID whitespace, and prevent empty DOI prefixes
  from merging unrelated records or blocking title-based deduplication.
- Coalesce asynchronous cache misses per normalized key and event loop, allowing
  unrelated fetches to overlap without retaining idle locks or blocking retries
  after cancellation.
- Ignore empty/untitled matches in named fulltext section filters and expose
  sanitized cleanup warnings while preserving existing successful content.
- Keep frozen-benchmark network isolation effective on Python environments
  without Unix-domain socket support, including Windows.

### Added

- Offline BEIR retrieval-quality evaluator with measured precision, recall,
  nDCG, MRR, judged coverage, per-query outputs, and dataset fingerprints.
  See [benchmark assessment and measured results](docs/research/ACADEMIC_RETRIEVAL_BENCHMARKS.md).
- Real-agent paired evaluation runners for native Codex versus the complete
  PubMed MCP and packaged skills, plus a separate frozen-corpus diagnostic.
  Record public-label scores, failures, tool usage, budgets, and revision hashes.
- Full-dataset preparation and resumable paired evaluation with immutable
  manifests, atomic per-attempt checkpoints, batch limits, quota pauses,
  development-question exclusions, and query-level aggregation of repetitions.
- Before/after reliability regressions and a
  [repository audit](docs/research/REPOSITORY_RELIABILITY_AUDIT.md) covering citation
  identity, fulltext failure isolation, deduplication, and concurrent cache use.


## [0.7.1] - 2026-09-01

### Added

- Added deterministic protocol acceptance for all 41 canonical tools through
  official MCP clients and real source-tree stdio, Streamable HTTP, and
  freshly installed wheel-code paths. Each complete run performs 60 semantic
  calls across session, artifact, Chronicle, export, pipeline, and scheduler
  workflows while external-provider boundaries are replaced fail-closed.
- Added real-stdio rejection coverage for retired tool names, legacy flat
  action shapes, wrong scalar types, and stringified arrays/objects.
- Added digest/size verification for Mermaid returned over MCP plus pinned
  Mermaid 11.16.1 SVG rendering of the exact Chronicle and citation sources,
  including adversarial label repair.

### Changed

- Promoted complete source stdio/HTTP and fresh-wheel MCP acceptance into
  explicit PR CI and release gates, with an outbound DNS/socket sentinel that
  detects missed provider seams even when an application boundary catches the
  error.
- Updated the English and Traditional Chinese README, developer guides,
  generated website, contributor guidance, and memory bank with the exact test
  architecture and deterministic-versus-live-provider boundary.

### Fixed

- Preserved the saved pipeline name while materializing `saved:<name>` for
  execution, so structured reports and persisted history no longer expose an
  empty pipeline identity.

## [0.7.0] - 2026-09-01

### Added

- Added a shared Mermaid validation and repair kernel with deterministic
  rich → safe → minimal fallbacks, structured audit diagnostics, render-smoke
  fixtures, and reusable protection for Chronicle and citation diagrams.
- Added bilingual website pages that inventory every class/function reachable
  from `unified_search`, map its DDD/runtime relationships with Mermaid, and
  audit all 41 public tools for overlap, side effects, contracts, security, and
  remaining improvement opportunities.
- Added `validate_pico_plan`, `prepare_figure_search`, and a complete seven-tool
  pipeline lifecycle including explicit `unschedule_pipeline`, while keeping
  `unified_search` as the only generic literature-search entry point.
- Added shared canonical identifier value objects, schema-exact pipeline action
  contracts, bounded parser/step budgets, and strict source-result invariants.
- Added aggregate pipeline run budgets: a wall-clock deadline and an external-
  call quota now cover the complete DAG, including concurrently scheduled
  steps, alternate providers, and saved runs.

### Changed

- **Breaking:** reduced the primary MCP surface to 41 tools in 16 registry
  categories. Retired provider-search aliases, the `manage_pipeline` action
  bag, `parse_pico`, duplicate merge/timeline facades, and the separate Copilot
  tool implementation are no longer registered or retained as compatibility
  wrappers.
- **Breaking:** `read_session` and `read_research_chronicle` now require their
  discriminated `request={...}` envelopes. Pipeline configuration accepts only
  canonical `output` and `template_params`; retired `execution`/`params`
  fields, fuzzy action/template names, contradictory discriminators, enum
  typos, scalar/stringified arrays, and action-parameter type coercion fail
  closed.
- Research Chronicle now renders a horizontal year spine with evidence-derived
  thematic branches. Nested branch papers retain both their chronological year
  anchor and parent lineage, and all projections share precision-aware ordering
  and auditable branch evidence.
- Unified Search now uses one typed adapter catalog and strict
  `SourceAdapterResult` validator across shallow, deep, fallback, and
  auto-relax paths. Its architecture inventory documents every reachable
  planner, broker, provider, mapper, ranking, pipeline, artifact, and journal
  dependency.
- Copilot local smoke and authenticated service launchers now expose the same
  canonical strict registry; HTTP compatibility remains transport middleware,
  not a second product surface.
- Pipeline, tool, and source runtimes are server-scoped so multiple server
  instances in one process cannot replace one another's sessions, strategies,
  chronicles, exports, schedules, provider clients, contact identities,
  semantic caches, or HTTP pools. Scheduled DAGs capture their owning runtime;
  the Python SDK exposes the same lifecycle through `async with` and `aclose()`.
- **Breaking:** persisted sessions now require the exact
  `research-session/v1` / `research-session-index/v1` schemas and first-class
  `search_runs`. Legacy history-to-run projection, cache warmup payloads, and
  unknown nested fields are rejected rather than migrated at read time.
- **Breaking:** source selection uses exact canonical registry keys, and
  Semantic Scholar configuration uses only `SEMANTIC_SCHOLAR_API_KEY`.
  Hyphen/case/abbreviation aliases and `S2_API_KEY` are not normalized.
  Unified filter/option/source expressions also reject case variants,
  whitespace around separators, empty or duplicate tokens, retired spellings,
  and string-to-integer limit coercion.
- Full-text orchestration now has one owner under `application/fulltext`; the
  duplicate infrastructure registry/service facades and pass-through download
  wrappers were deleted.
- **Breaking:** provider clients no longer expose a `strict_errors` soft-fail
  mode, module-local client getters, convenience search/link functions, or a
  second ad-hoc rate limiter. Failures always cross the canonical typed source
  boundary, and runtime-owned client factories live only in
  `infrastructure.sources`.
- **Breaking:** `PubMedSearchClient.unified_search()` now composes the
  application use case directly and returns typed articles, source coverage,
  errors, and filter counts. It no longer imports an MCP runner or returns a
  serialized MCP/artifact facade; durable journals and artifacts remain MCP
  adapter responsibilities.

### Fixed

- The local browser broker now requires an explicitly provisioned bearer token
  of at least 32 characters and never generates or logs authentication secrets.
  Missing, weak, or whitespace-bearing tokens fail before Uvicorn starts.
- Reference-verification deadlines now catch `asyncio.TimeoutError` explicitly,
  so Python 3.10 returns auditable `not_checked` rows instead of leaking the
  timeout while newer Python versions happen to catch the built-in alias.
- Auto-relaxation no longer rewrites a typed PubMed timeout/failure as a valid
  zero-result response; incomplete coverage remains machine-readable through
  source errors, metadata, artifacts, and output status.
- Pipeline details no longer splits a scalar PMID into characters, and the
  metrics action now consumes the canonical PMID-keyed iCite response instead
  of silently skipping enrichment.
- Source envelopes now enforce exact source/operation provenance, runtime
  container types, `total_count >= len(items) >= 0`, coherent
  status/items/errors, and nested error identity. Malformed adapters fail
  closed.
- PubMed and licensed Scopus/Web of Science searches now return one typed page
  contract with explicit total, offset, continuation, and warnings. List-only
  search facades, mutable metadata side channels, and article-shaped error
  sentinel rows were removed.
- Provider outages and malformed Europe PMC, CORE, OpenAlex, Semantic Scholar,
  ClinicalTrials.gov, and preprint payloads now remain typed source failures;
  they cannot silently become authoritative empty result sets.
- PubMed EFetch and all seven NCBI Extended ESearch/ESummary/ELink paths now
  validate exact provider envelopes, requested-row identity, and duplicate or
  missing records. Only documented empty/not-found shapes remain successful;
  malformed NCBI payloads become non-retryable sanitized schema failures.
- Explicit `clinical_trials` adjunct requests now run for Markdown, JSON, and
  TOON and publish one `clinical-trials-adjunct/v1` coverage object across
  output, source errors, query strategy, results, metadata, summary, and audit.
  Retrieval, empty, timeout, validation, and Markdown-format failures remain
  distinct and never leak raw provider details.
- Open-i image search now requires a strict provider page and returns typed
  per-source coverage. Only `total=0` with an empty list is authoritative
  emptiness; malformed envelopes/all-invalid rows fail, mixed valid/invalid
  rows are partial, and failed sources never inflate `sources_used` or a known
  total. Markdown exposes the same sanitized failed/partial truth.
- Full-text discovery now treats only HTTP 204/404 or a successfully parsed
  zero-link response as source absence. Transport/HTTP outages and malformed
  payloads become sanitized source failures, producing `partial` coverage when
  another source succeeds and `unavailable` when none does.
- `generate_search_queries` now distinguishes successful unchanged spelling,
  zero MeSH matches, and zero-result query analysis from provider failure.
  Spelling, MeSH, and query-analysis stages publish explicit
  `completed`/`partial`/`failed` coverage and generic warnings without upstream
  error details.
- Chronicle retrieval now separates requested from effective ranking and emits
  `citation-metrics-coverage/v1`. iCite ordering is claimed only after a
  validated citation count is applied; partial, empty, malformed, and outage
  outcomes remain visible and sanitized, and the audit rejects contradictory
  provenance.
- Unified enrichment no longer mutates shared articles from concurrent tasks or
  lets provider completion order affect results. Crossref, journal-metrics,
  and Unpaywall return immutable typed patches, apply in deterministic order,
  and preserve sanitized partial/failure diagnostics through output, artifacts,
  and audit metadata.
- A runtime-derived audit now enforces 41 unique tool owners, recursively closed
  object schemas, bounded primitive fields, exact discriminated unions,
  required/default coherence, and annotation/side-effect consistency. Runtime,
  official-export, and figure failures no longer expose mutable downstream
  error text; duplicate citation-export pass-through facades were deleted.
- Full-text link discovery now returns one immutable typed coverage result.
  Successful links/text retain sibling-source failures as sanitized
  `partial` coverage through download, extraction, MCP output, and artifacts;
  mutable list facades and raw downstream error strings were removed.
- Institutional access now rejects resolver bases containing query parameters,
  credentials, fragments, or non-default ports, and the non-OpenURL WorldCat
  and PubMed-search presets were removed. PMID-to-DOI diagnosis distinguishes
  a confirmed missing DOI from a PubMed outage or malformed response without
  exposing provider details.
- Authenticated literature-note exports return tenant-relative logical
  locators instead of server filesystem paths. Corrupt pipeline run records
  now fail history reads explicitly and safely instead of being skipped and
  misreported as an empty history.
- Preprint outcomes now disclose provider query/window, limit, unknown corpus
  total, and exact local year-filter exclusions. Unknown-year records fail a
  requested hard year range, while medRxiv/bioRxiv Boolean or grouped syntax is
  rejected before I/O rather than misread as literal all-term text.
- Pipeline validation no longer offers an auto-fix path. Invalid YAML aliases,
  oversized trees, unknown actions, malformed parameters, and exhausted run
  budgets fail before later steps can consume rewritten caller intent.
- Ranking/export fields now name their semantics precisely: rank position uses
  `rank_percentile`, heuristic preprint handling uses
  `exclude_detected_preprints`, and overlap is reported as
  `pairwise_overlap`; removed context-graph projections no longer compete with
  Research Chronicle for chronology ownership.
- Inline Markdown code examples and queries use code-span escaping rather than
  text escaping, preventing visible stray backslashes while retaining backtick
  safety.
- Host progress, logging, and resource callbacks now enforce a hard deadline.
  Cooperative work is cancelled and reaped immediately; cancellation-resistant
  work is quarantined in a server-owned pool capped at 32 entries, keeping core
  tools responsive without unbounded detached tasks.
- Host callbacks and citation expansion now share one bounded task-supervisor
  primitive while retaining independent server-owned capacities and shutdown
  cleanup; this removes duplicate detached-task lifecycle implementations.
- Removed the environment-dependent profiling monkeypatch and hidden
  `get_performance_metrics` registration, plus the orphan standalone FastAPI
  presentation app and stdio background-HTTP launcher. Supported HTTP traffic
  now reaches the canonical MCP application and its explicit tenant-guarded
  companion routes only.
- Chronicle diffs no longer emit the retired `removed_from_view` compatibility
  key; absence remains the observational `not_observed_in_revision` fact.
- Tool counts, examples, recovery handoffs, READMEs, Copilot guidance, packaged
  skills, website content, architecture figures, and release metadata now agree
  with the canonical contracts.

### Security

- Full-text URL retrieval now uses the bounded public-outbound kernel for the
  initial request, every redirect, and every HTML-discovered candidate. Private,
  loopback, link-local, DNS-rebinding, oversized, and deadline-amplifying paths
  fail before protected content is fetched.
- External source calls share redirect validation, byte caps, deadlines,
  sanitized diagnostics, and explicit typed boundaries; global MCP text output
  is capped at 500k characters.
- Public errors and logs no longer echo provider response bodies, request URLs,
  local paths, queries, identifiers, tokens, or raw exception text; regression
  tests exercise representative secret/path-bearing failures.

## 0.6.5 (unpublished development snapshot) - 2026-08-18

> Unpublished development snapshot; these changes are included in v0.7.0.

### Fixed

- `build_research_chronicle(chronicle_id=...)` now re-runs the continued
  revision's own retrieval scope. `max_events`, `min_year`, and `max_year` are
  inherited from the stored revision instead of silently resetting to defaults,
  so a follow-up `read_research_chronicle(action="diff")` reports research
  movement rather than a changed retrieval window. Explicitly passed values
  still win, and stored filters are re-bounded before they drive retrieval.
- `ChronicleService.diff` now rejects a reversed or equal revision range before
  reading storage, and a missing revision error lists the stored revisions
  instead of failing without a recovery hint.

### Changed

- `build_research_chronicle` exposes `max_events` as optional. Omitting it
  inherits the continued revision's value, otherwise it falls back to 30.

## 0.6.4 (unpublished development snapshot) - 2026-08-18

> Unpublished development snapshot; these changes are included in v0.7.0.

### Changed

- Enhanced `build_research_chronicle` so providing an existing `chronicle_id`
  without re-specifying `topic` or `pmids` automatically reuses the existing
  scope and builds revision N+1 seamlessly.
- Improved validation error suggestions for `build_research_chronicle` to
  explicitly state that an existing `chronicle_id` can be used to continue
  a chronicle.

## [0.6.3] - 2026-08-14

### Added

- Added provider-neutral `SourceCapabilities` and raw `SourceSearchPage`
  contracts so the unified broker validates search mode, pagination, page/mode
  limits, batch support, and operator data-plane status before mapping each
  provider DTO exactly once.
- Added `unified_search(options="native_semantic")` for bounded OpenAlex
  native semantic retrieval and `options="systematic"` for deterministic
  provider execution, including OpenAlex cursor traversal and a fail-closed
  Semantic Scholar Boolean-to-bulk compiler. Both remain modes of the one
  generic literature-search tool.
- Added Semantic Scholar raw relevance/bulk pages, ordered batch lookup for up
  to 500 IDs, and a metadata-only release/dataset/diff client that never
  downloads dataset partitions during an MCP request.
- Added an entitlement- and contract-gated ClinicalKey AI citation metadata
  adapter with OAuth single-flight refresh, required end-user context,
  allowlisted output fields, zero persistence, and no MCP tool/source
  registration.
- Added a current BioMCP architecture analysis, official Semantic Scholar,
  OpenAlex, and ClinicalKey integration references, plus docs-site and GitHub
  Wiki navigation for the new provider/data-plane pages.
- Added a tenant-scoped SearchRun journal for every direct, inline, saved, and
  dry-run `unified_search` invocation. Runs retain plan, per-source attempts,
  terminal state, artifact locator, and credential-free replay arguments, and
  can be inspected with `read_session(search_runs/search_run/replay_search)`.
- Added deterministic in-memory and real-stdio MCP smoke tests covering tool
  discovery, partial upstream failure, artifact reads, restart recovery,
  pipeline handoff, replay, and credential-safe persistence.

### Changed

- `unified_search` now preserves per-source `source_metadata` and artifact
  retrieval strategy, including requested/provider modes, logical/physical or
  canonical query, continuation availability, safe cost/rate metadata, and
  capability warnings.
- OpenAlex API keys are held as secrets and sent with Bearer authorization
  instead of a query parameter; Semantic Scholar keys remain header-only.
  Source clients share conservative upstream budgets and are closed/reset with
  the server lifecycle.
- Bilingual README, tools guide, architecture, integrations, source contracts,
  provider boundaries, docs site, and Wiki now describe the single-search
  invariant and distinguish bounded live queries from operator-managed
  snapshot/dataset workflows.
- Deep/federated execution now treats `limit` as a per-source total budget
  across strategies, with bounded global/per-source concurrency, end-to-end
  deadlines, cancellation propagation, exact attempt provenance, and safe
  fallback rules that never widen explicit or systematic requests.
- Copilot Bash and PowerShell hooks now share one advisory Python runtime with
  structured completed/partial/empty/failed/recoverable states, atomic bounded
  state, HMAC query fingerprints, and artifact/SearchRun-aware handoff.
- The tag publication workflow now creates or repairs the GitHub Release from
  the same verified distributions published to PyPI. Release guidance uses
  reviewed path staging, PR CI, and a verified master commit before tagging.

### Fixed

- Removed the lossy double-normalization seam between OpenAlex/Semantic Scholar
  clients and the unified mapper, while retaining canonical identifiers,
  authors, OA/license hints, citation metrics, totals, continuation, and
  warnings.
- Added exact regression coverage that the runtime search category remains
  `["unified_search"]`, including hook-policy and generated documentation
  surfaces.
- Search failures can no longer masquerade as valid empty responses. Structured
  output, durable history, pipeline output, and artifacts now agree on empty,
  partial, rate-limited, failed, cancelled, interrupted, and persistence-
  unavailable states.
- Query options, modes, filters, ranges, provider query translation, and
  systematic auto-relaxation now fail closed instead of silently changing the
  requested search. Exact logical/physical queries and local-filter semantics
  are retained without fabricating unknown totals or continuation state.
- Search artifacts recover after an index-write interruption, validate manifest
  structure and checksums, and reconcile safely with the owning tenant's run on
  restart. JSON and TOON pipeline responses remain parseable after SearchRun
  handoff injection.
- Pipeline searches now reject unknown explicit sources and non-integer or
  out-of-range limits before provider I/O. Auto-saved, scheduled, and stored
  pipeline history shares one completed/partial/failed classifier instead of
  recording degraded or failed runs as successful.

### Security

- Centralized credential-material detection and recursive persistence redaction
  across requests, source provenance, pipelines, sessions, artifacts, and
  replay envelopes, including provider-specific environment and header aliases.
- Removed raw biomedical queries, contact addresses, credential-bearing URLs,
  and exception messages from unified/pipeline/provider logs; server entry
  points also suppress `httpx`/`httpcore` request-URL logging.
- Saved and inline pipelines containing credential material are rejected before
  validation or execution, including legacy malformed files, without echoing
  the rejected value to responses, logs, or durable storage.

## [0.6.2] - 2026-08-12

### Added

- Research Chronicle now provides a canonical horizontal Mermaid map with a chronological spine and evidence-derived topic branches, plus deterministic validation, repair, and rich → safe → minimal fallbacks. Artifact bundles include the pure `chronicle.mmd` source, `chronicle_map.json`, and `mermaid_validation.json` diagnostics.
- Chronicle audits now check snapshot identity, bidirectional branch membership, complete graph projection coverage, date precision, narrative citation preservation, lineage semantics, and artifact-bundle preflight integrity.

### Changed

- Chronicle chronology now uses one precision-aware ordering contract across graph, map, timeline, tree, and narrative projections. Equal-year publications are no longer asserted to precede one another without sufficient date precision.
- Topic branches require repeated assigned-paper evidence; sparse data is explicitly labeled as a research-stage fallback instead of being presented as discovered semantic lineage.
- Chronicle MCP schemas now constrain output modes, narrative modes, years, revisions, limits, IDs, and request sizes. Machine-readable actions return machine-readable errors, and exact stored-topic lookup replaces derived-ID guessing for comparisons.
- Revision persistence is immutable and atomic, with serialized revision allocation and topic-continuity checks when an explicit Chronicle ID is reused.
- Topic Chronicle retrieval now applies year filters at PubMed before bounded selection, records returned/available source counts, preserves chronological boundaries plus landmark/temporal spread, and warns when coverage is capped or unknown.
- Semantic lineage now keeps one primary branch plus explicit cross-signal links for multi-signal papers; overlap at or above 20% is surfaced as an audit warning. Landmark ranking uses explicit importance with citation fallback and excludes milestone-detection confidence.
- Chronicle identity now uses PMID/DOI-stable entry IDs and one canonical Unicode/case/whitespace topic key. Revision absence is reported as `not_observed_in_revision` / `removed_from_view`; the legacy `retired` field is non-conclusive compatibility output.

### Fixed

- Preserved the declared evidence role in provenance edges instead of treating every safety or controversy paper as contradicting evidence.
- Generic randomized trials are no longer mislabeled as Phase III, explicit PMID chronicles retain non-milestone papers, and “earliest observed in scope” provenance no longer overwrites an article's actual milestone.
- Withdrawal entries remain active unless explicit updating evidence supersedes them; later publications no longer imply supersession by chronology alone.
- Chronicle IDs for untitled PMID sets are derived from normalized unique PMIDs, artifact persistence failures are surfaced without losing the saved revision, and comparison rejects duplicate or ambiguous targets.
- Copilot hooks recognize Chronicle intent and Chronicle-specific context, and treat `warn` / `fail` audit output as actionable quality feedback.
- PubMed error/no-result payloads no longer create empty Chronicle revisions; explicit PMID input rejects DOI/mixed text instead of coercing digits, and artifact preflight now checks the concrete prepared payload rather than a parallel declared file list.
- Session tools and resources now capture their server's tenant registry explicitly, preventing unrelated process-global registry state from replacing an injected single-user or SDK session manager.

## [0.6.1] - 2026-08-10

### Added

- Explicit `local` and `service` HTTP deployment profiles. Local HTTP is a
  loopback-only single-user server; service mode fails closed unless bearer
  principals, the public MCP resource URL, Host/Origin allowlists, and tenant
  isolation are configured.
- A dedicated authenticated `docker-compose.service.yml` profile, service
  environment template, tenant-safe export endpoints, non-root container
  runtime, and pinned `uv` build tool.
- Broker contract documentation covering source planning, concurrent dispatch,
  conservative shared quotas, normalized partial failures, identifier-first
  deduplication, and the requirements for admitting another upstream API.
- Release-level edge and smoke coverage for real stdio and Streamable HTTP MCP
  traffic, hostile Host/Origin requests, tenant export isolation and traversal,
  local/service startup contracts, and fresh-wheel console entry points.
- MCP SDK v2 worker-thread regressions for concurrent pipeline/session/cache
  transactions, immutable Chronicle revisions, note and artifact collisions,
  plus an opt-in live upstream suite and container build/entrypoint smoke gate.

### Changed

- Runtime code, the Copilot helper, and tool-count validation now use MCP SDK
  v2 public facades (`mcp.server.MCPServer`, `list_tools()`, and constructor
  middleware) instead of private `_lowlevel_server` / `_tool_manager` state.
- `unified_search` now treats all configured primary sources, including arXiv,
  medRxiv, and bioRxiv, as first-class broker branches in normal and deep
  search. Per-source empty/error/partial outcomes and provenance are retained.
- Upstream source policies are conservative across client instances: arXiv is
  serialized at a three-second interval, Semantic Scholar uses a one-request-
  per-second budget, OpenAlex page sizes stay within its supported maximum, and
  source calls have bounded end-to-end deadlines.
- The documentation site, bilingual READMEs, architecture/deployment guides,
  GitHub Wiki inputs, SVG/Mermaid diagrams, Copilot schema, and GitHub Actions
  release gates are synchronized with the 45-tool MCP v2 surface.
- The website is now the complete role-oriented handbook rather than a README
  mirror: quick paths lead researchers, AI-client users, operators, and
  maintainers through workflows, integrations, broker/source behavior,
  deployment, troubleshooting, testing, and release operations. Repository
  description, homepage, topics, and triage labels were refreshed to match.
- The authenticated service Compose profile disables the process-local pipeline
  scheduler by default. Scheduling remains available locally; a service must
  add a separately elected leader before enabling it across workers or hosts.
- Public Copilot Studio and ngrok launchers now require an assigned HTTPS
  domain, reject occupied backend ports, start authenticated service mode, and
  verify readiness plus anonymous rejection before opening the tunnel. The
  simplified Copilot helper and local HTTPS launcher remain loopback-only; the
  latter now exposes the documented `/ready` probe.
- Documentation-site link generation now preserves routed anchors, maps
  repository-only files to GitHub, and keeps every deployed internal link
  inside the handbook. Cloud examples build into an operator-owned registry
  instead of referring to an unpublished project container image.

### Fixed

- Modern anonymous HTTP can no longer fall through to the durable stdio tenant
  in service mode. Authenticated principals own isolated sessions, caches, and
  exports; trusted local HTTP deliberately shares the one local durable tenant
  so `pmids="last"` and session workflows survive across tool calls.
- Large HTTP exports use opaque UUID artifact ids under the caller's tenant
  root. Listing and download routes enforce the same principal and reject
  traversal, symlink, anonymous, and cross-tenant access.
- The HTTP launcher now injects `PUBMED_DATA_DIR` into the server registry, so
  sessions and exports persist in the configured volume instead of silently
  falling back to the user-home default.
- Explicit source selection no longer falls back to PubMed after an empty
  response; PubMed auto-relaxation only runs when PubMed was planned and reuses
  the successful relaxed result. Disabled-source policy also applies to the
  `preprints` option.
- Provider identifiers now participate in aggregation deduplication, including
  PMC, OpenAlex, Semantic Scholar, CORE, and arXiv ids, with a deterministic
  fallback for records lacking titles.
- MCP SDK v2 sync handlers can run in AnyIO worker threads. Pipeline and session
  read-modify-write transactions are now serialized in-process and use unique
  same-directory atomic replacement; pipeline metadata can rebuild from YAML,
  run ids carry random entropy, and in-memory caches are thread-safe.
- Pipeline CRUD rejects traversal names, tenant-derived stores cannot inherit a
  checkout-wide workspace, and authenticated service callers cannot read an
  arbitrary `file:` pipeline or select server note/template paths. Per-tenant
  notes resolve from the installed session registry root.
- Chronicle commits allocate revisions transactionally at publish time and
  never overwrite immutable history. Artifact bundles use UUID identities and
  hidden staging directories; notes and large exports publish atomically.
- Every local HTTP surface, including opt-in stdio auxiliary routes and the
  browser fetch broker, now rejects hostile Host/Origin requests. The browser
  broker no longer accepts a published fixed token and generates a high-entropy
  value when the operator does not provide one.
- Untrusted principals can no longer collide with an already-normalized tenant
  id or claim the reserved local `default` tenant, including through blank or
  whitespace-only identities.
- Token-bucket waits now account for elapsed time exactly once, preventing the
  effective two-times burst that could violate shared arXiv and upstream API
  budgets after a throttled request.
- Python 3.10 now uses `tomli`, compatible parallel-task cleanup and timeout
  primitives, consistent built-in timeout classification, and an explicit
  `os.replace` atomic-publication boundary across supported Python versions.
  RFC 3339 timestamps ending in `Z` now parse consistently in caches, sessions,
  and pipeline metadata on every supported runtime.
- Auxiliary-HTTP startup probes use short connection attempts within a larger
  readiness budget so loaded macOS ARM runners do not fail spuriously.

## [0.6.0] - 2026-08-03

### Added

- `tenant-scoped-storage` pre-commit hook — flags any presentation-layer storage root that does not route through `tenant_data_dir()`, so cross-tenant leaks cannot be reintroduced. Legitimate shared roots are annotated with `# tenant-ok: <reason>`.
- **Multi-agent service mode** — the server can now be deployed once and called concurrently by many agents.
  - **Per-tenant isolation**: sessions, article cache, search history, `pmids="last"`, and artifacts are scoped per caller. Previously every client shared one process-wide `SessionManager` with a single mutable "current session", so concurrent agents read each other's data.
  - The v0.6.0 legacy HTTP path used verified bearer principal → client-supplied `mcp-session-id` correlation → `default` for stdio. The v0.6.1 modern HTTP hardening supersedes this: MCP 2026-07-28 has no transport session header, service callers require a bearer principal, and explicit loopback local mode owns the durable default tenant.
  - `SessionManagerRegistry` gives each tenant its own manager and storage root (`PUBMED_DATA_DIR/tenants/<id>`); the `default` tenant keeps the existing root so single-user installs upgrade in place.
  - **Bearer-token auth** via `PUBMED_AUTH_TOKENS="principal:token,..."`, wired into `MCPServer(token_verifier=..., auth=...)`. Tokens are stored only as SHA-256 digests and compared with `hmac.compare_digest`. `PUBMED_AUTH_REQUIRED=true` makes the server refuse to start unauthenticated.
  - The auxiliary HTTP API (`/api/cached_article`, `/api/cached_articles`, `/api/session/summary`) now requires the same bearer token and only ever returns the calling tenant's data. It was previously unauthenticated.
  - **Per-tenant fair share**: `PUBMED_TENANT_MAX_CONCURRENCY` caps in-flight requests per caller so one agent cannot consume the whole upstream budget. Upstream per-API rate limits stay global on purpose, because NCBI meters per API key rather than per caller.
  - New `/ready` readiness probe reporting transport, whether auth is enforced, and active tenant count.
  - `PUBMED_TENANT_ISOLATION=false` restores the previous single-tenant behavior.

- **Research Chronicle** — a persisted, versioned, evidence-backed record of how a research topic evolved.
  - Domain entities in `domain/entities/chronicle.py`: `ChronicleSnapshot`, `ChronicleEntry`, `ChronicleBranch`, `EvidenceBundle`, `EvidenceArticle`, typed `ChronicleGraph` with enforced edge invariants, and `ChronicleAudit`.
  - Application services in `application/chronicle/`: assembler, graph builder, audit, projectors, narrator, differ, revision store, and orchestrating `ChronicleService`.
  - New MCP tools `build_research_chronicle` and `read_research_chronicle` (load / list / diff / narrate / milestones / compare) are now the **single entry point for research evolution**, replacing the three timeline tools. The primary surface is 45 tools across 16 categories.
  - Chronology is the primary axis and research branches are a secondary projection of the same snapshot, so `output="timeline"` and `output="tree"` can never disagree. The default `summary` leads with the chronological spine.
  - Revisions are monotonic and immutable, so re-running a chronicle produces revision N+1 and `action="diff"` reports added, retired, and updated entries plus evidence and branch churn.
  - Every entry carries a citation-bearing claim; `action="narrate"` renders Markdown where each claim ends with its entry ID and article identifiers.
  - Each build persists a `research-chronicle-artifact/v1` artifact containing `snapshot.json`, `timeline.json`, `lineage_tree.json`, `graph.json`, `evidence.json`, `milestones.json`, `audit.json`, `narrative.md`, and `response.md`.

### Changed

- **Migrated to MCP Python SDK v2** (`mcp>=2.0,<3`, protocol revision 2026-07-28).
  - `FastMCP` → `MCPServer` (`mcp.server.fastmcp` → `mcp.server.mcpserver`) across the server, tool registry, resources, prompts, and all tool modules.
  - Transport keywords (`json_response`, `stateless_http`, `transport_security`) moved off the server constructor per the v2 API; `create_server()` records them as `TransportOptions` and the new `build_asgi_app()` replays them when building the ASGI app.
  - The server now reports its own package version in `serverInfo` instead of the SDK version.
  - In-memory protocol tests use the new first-class `Client(server)` instead of the removed `create_connected_server_and_client_session`.
  - `anyio` floor raised to `>=4.9` to match the SDK requirement.
- Research Chronicle rebuild spec updated from design-only to implementation reference, including the planned-tool → shipped-tool mapping.
- **Durable artifacts now require a trusted storage owner.** In the v0.6.0 legacy HTTP compatibility path, a client-supplied `mcp-session-id` could correlate requests but could not authenticate them. Modern MCP 2026-07-28 no longer supplies that header: authenticated service principals own isolated storage, explicit loopback local/stdio callers own the durable default tenant, and other HTTP callers cannot persist. `build_research_chronicle`, `read_research_chronicle`, `save_pipeline` / `manage_pipeline(action="save")`, and `save_literature_notes` enforce this boundary.
- **Upstream rate limits are now shared per service.** `BaseAPIClient` keyed its limiter by `id(self)`, so every client instance got its own budget; because clients are created ad hoc in several code paths, a parallel fan-out multiplied the real request rate by the number of instances. The limiter is now keyed by upstream service name, and `get_rate_limiter(..., conservative=True)` guarantees a client configured with an API key cannot raise the budget for clients without one.
- `install_http_profiling()` moved from `shared/profiling.py` to `infrastructure/sources/profiling.py`; the shared layer no longer imports infrastructure.
- Scheduling is explicitly refused for isolated tenants: the pipeline scheduler is a single process-wide instance bound to the default tenant, so scheduling from another tenant would have run the wrong store's pipeline.

### Removed

- Experimental MCP task support for `unified_search` (`tasks/get`, `tasks/result`). SEP-1686 was removed from the MCP specification and dropped from the SDK; long-running progress is reported through `ctx.report_progress()` and `progress_callback=` on the client instead.
- `build_research_timeline`, `analyze_timeline_milestones`, and `compare_timelines` — consolidated into the two chronicle tools. `analyze_timeline_milestones` becomes `read_research_chronicle(action="milestones")` and `compare_timelines` becomes `read_research_chronicle(action="compare", topics="a,b")`. Because chronicles are persisted, analysis and comparison now read stored evidence instead of re-running a search, and comparison additionally reports the evidence articles two topics share. The `application/timeline/` services (milestone detection, landmark scoring, branch detection) are unchanged and now feed the chronicle assembler.

### Fixed

- Session tools and resources resolved their session manager at registration time, which under tenancy would have pinned every caller to the startup tenant; they now resolve per request.
- Chronicle, pipeline, and literature-note storage roots were still derived from the global `PUBMED_DATA_DIR` and, for chronicles, captured once at tool-registration time. Every agent therefore shared one chronicle store and one pipeline store. All three now resolve per request through `tenant_data_dir()`.
- Resolving a tenant eagerly created its directory, so an unauthenticated client reconnecting N times left N unreachable directories behind. Callers that cannot own durable storage now get an in-memory session manager and no storage root at all.
- Shared asyncio primitives were registered under a key containing `id(loop)`. CPython recycles ids, so a new event loop could inherit a stale rate limiter or an already-tripped circuit breaker from a collected loop, and dead loops' entries were never released. They are now keyed by the loop object through a `WeakKeyDictionary`.
- `RateLimiter` accepted a non-positive `rate` or `per` and then raised `ZeroDivisionError` from inside `acquire()`; the budget is now validated at construction.
- `build_research_timeline(pmids="last")` resolved PMIDs from session search history instead of passing the literal `"last"` sentinel to PMID fetch; the fix carries over to `build_research_chronicle(pmids="last")`.
- `ImageContent` in `analyze_figure_for_search` uses the v2 `mime_type` field name.

---

## [0.5.17] - 2026-06-22

### Added

- `unicode-mojibake` pre-commit hook to block newly staged corrupted emoji/UTF-8 artifacts while allowing valid emoji.

### Changed

- `evolution-cycle` now validates the OOM-safe pytest timeout policy via `tomllib` instead of requiring global xdist workers in `pyproject.toml`.
- Rewrote the Research Chronicle rebuild spec as the single canonical contract for timeline, lineage tree, context graph preview, citation graph, artifact persistence, and planned chronicle tools.
- Documentation now distinguishes current timeline/lineage-tree projections from the planned persistent/versioned Research Chronicle.

### Fixed

- Propagated the server-selected runtime contact email to OpenAlex, CrossRef, Unpaywall, and fulltext downloader fallbacks so `get_fulltext` no longer drops to placeholder source API emails after MCP startup.

---

## [0.5.16] - 2026-06-05

### Added

- Stable Python SDK facade at `pubmed_search.api` with `PubMedSearchClient`, `PubMedSearchConfig`, and `UnifiedSearchResult`.
- Packaged HTTP MCP server CLI entry point: `pubmed-search-mcp-http`.
- Design note documenting the separated MCP tool, Python SDK, and HTTP CLI contracts.

### Changed

- MCP `unified_search` now delegates through a reusable presentation runner while preserving existing MCP behavior and private test patch points.
- Docker and full-surface Copilot/ngrok helper scripts now launch the packaged `pubmed-search-mcp-http` CLI; `run_server.py` is a thin source-tree wrapper.
- Documentation now distinguishes MCP tool usage, Python SDK imports, and auxiliary HTTP cache/session APIs.

### Fixed

- `UnifiedSearchResult.articles` now reads the real unified-search `articles` JSON schema while keeping a legacy `results` fallback.
- Structured `unified_search` errors now honor JSON/TOON output mode so SDK JSON callers receive parseable error payloads.

### Planned

- PRISMA flow tracking (init_prisma_flow, record_screening, get_prisma_diagram)
- Evidence level classification (Oxford CEBM I-V)
- Quality assessment templates (RoB 2, ROBINS-I, NOS)
- Research trend analysis (keyword frequency, publication trends)
- Chart generation (PNG output)

---

## [0.5.15] - 2026-06-05

### Added

- Research artifact envelopes for `unified_search` persisted outputs. Saved artifacts now include `audit.json`, `query_strategy.json`, `results.json` / `results.toon`, `query.md`, and optional `response.md` so agents can read complete evidence repeatedly without spending MCP response tokens.
- Artifact completeness auditing in default `source-counts` mode, covering result-count consistency, per-source counts, source errors, PMID uniqueness, missing identifiers/core metadata, and deep-search strategy execution.
- Remote/sandbox-friendly artifact retrieval hints: locators now expose schema version, audit status, recommended read order, `read_files`, URI-based read commands, and paged retrieval metadata.
- Repo complexity/import-surface audit scripts and reports for ongoing performance review.

### Changed

- `unified_search` structured responses now include `artifact_summary` when an artifact is available, keeping the inline response useful enough for immediate agent replies while directing full evidence reads to artifact files.
- Large structured responses preserve artifact retrieval metadata and source warnings through truncation paths when space allows.
- README, Tools Usage Guide, Advanced Research Workflows, generated docs-site content, and memory-bank notes now document the artifact-as-token-offload contract.
- Import surfaces and optional-heavy dependencies were made lazier across package/application/infrastructure/presentation barrels and several export/source helpers.

### Fixed

- Hardened session artifact reads with richer available-file and paging metadata while keeping local filesystem paths redacted by default.
- Reduced avoidable import/runtime cost and several internal performance hot spots in aggregation, session/cache handling, pipeline execution, export formatting, and fulltext fallback flows.
- Hardened Windows async client shutdown against event-loop-closed cleanup noise.

### Tests

- Added artifact envelope, import-surface, complexity-scan, browser-session, and performance optimization regression coverage.
- Revalidated with Ruff, Ruff format, mypy, async-test checker, MCP tool count validation, docs-site sync, lockfile check, and full non-integration pytest (`3403 passed, 21 skipped, 30 deselected`).

---

## [0.5.14] - 2026-05-15

### Fixed

- Removed stale PICO examples that implied backend natural-language PICO auto-parsing; agent-facing instructions now consistently require agent-provided P/I/C/O followed by `parse_pico` validation and `unified_search` execution.
- Updated the PICO workflow diagram, Copilot hook enforcement notes, arXiv paper draft wording, and internal MCP tool package header to match the current PICO handoff design.

### Tests

- Added direct MCP wrapper coverage for `diagnose_institutional_access`.
- Added a guardrail test that fails if critical agent-facing docs reintroduce stale PICO auto-parse examples.

---

## [0.5.13] - 2026-05-15

### Changed

- Expanded the user guide and tools usage guide with explicit coverage for research chronicle/timeline workflows, Open-i biomedical image search, uploaded-image-to-literature-search handoff, and persistent query memory artifacts.
- Clarified that `analyze_figure_for_search` returns MCP image content for the LLM agent to interpret, then continue with `search_biomedical_images` or `unified_search`; the MCP server does not perform standalone visual diagnosis.
- Updated Copilot hook guidance so export synthesis explicitly includes `save_literature_notes` alongside citation export and research timeline tools.

### Tests

- Added docs/agent alignment tests that fail if Copilot tool policy drifts from the 46-tool registry, PICO guidance loses the agent-provided handoff boundary, or user-facing docs omit timeline, Open-i image search, uploaded-image search, or artifact memory coverage.
- Revalidated timeline, biomedical image search, vision-search upload handling, session artifacts, docs-site sync, and tool registry coverage.

---

## [0.5.12] - 2026-05-14

### Added

- Production-grade LLM wiki export compatibility for `save_literature_notes`, including stable Foam/wiki link targets, title aliases, and post-export `wiki_validation` for unresolved wikilinks.
- `unified_search` now suggests `save_literature_notes(pmids="last", note_format="wiki")` for PMID-backed result sets so agents can persist local literature notes without inventing filenames or links.
- Agent-provided PICO handoff flow: `parse_pico` validates structured P/I/C/O input and returns a runnable `template: pico` pipeline for backend search execution.

### Changed

- Wiki/Foam note filenames and wikilink targets now prefer stable identifiers such as PMID, DOI, or PMCID instead of title-derived slugs, so title corrections do not break local LLM wiki links.
- Documentation, docs-site payloads, MCP tool references, Copilot/Cline/Claude guidance, and packaged tutorial references were synchronized with the PICO handoff and LLM wiki export workflows.

### Fixed

- Semantic Scholar 429/circuit-open behavior is documented for client remediation and source gating, reducing traceback-heavy agent failures in Cline-style MCP sessions.

### Tests

- Added regression coverage for stable wiki/Foam targets, wikilink validation, `unified_search` note-export suggestions, PICO pipeline handoff behavior, source settings, and source registry boundaries.
- Revalidated with full pytest, mypy, async-test checks, Ruff, docs-site JavaScript syntax checks, and generated docs alignment.

---

## [0.5.11] - 2026-05-14

### Fixed

- Removed the shebang from the non-executable `scripts/check_cline_skills.py` helper so Unix CI Ruff checks no longer fail on executable-bit hygiene while Windows Ruff remains green.

### Tests

- Revalidated the CI Ruff command locally, reran Cline/Codex skill validation, and republished after the v0.5.10 cloud CI Ruff failure.

---

## [0.5.10] - 2026-05-14

### Added

- Persistent tool artifacts for `unified_search` and `get_fulltext`, with session-backed manifests, checksum validation, paged reads through `read_session(action="artifact")`, and redacted local paths by default.
- Large `get_fulltext` responses now return an inline preview plus an artifact locator when session persistence is available, while preserving full payloads and raw-content sidecars for agent reuse.
- Institutional fulltext retrieval is now wired into `get_fulltext`. When a DOI lookup misses on Unpaywall, the orchestration layer attempts the Phase 1 (IP-aware direct DOI fetch) and Phase 2 (EZproxy hostname rewrite + replayed session cookie) paths via `InstitutionalFulltextClient`, extracts publisher HTML with `trafilatura` (optional `[institutional]` extra) plus a stdlib fallback, and returns the article body before falling through to CORE / extended sources.
- New `fetch_direct` / `fetch_ezproxy` retrieval-mode entrypoints in `institutional_fetch.py` complement the existing sniff-only `probe_direct` / `probe_ezproxy` diagnostics. `ProbeResult` gains optional `body` + `content_type` fields that are excluded from `to_dict()` so diagnostic JSON stays compact.

### Changed

- `FulltextRegistry` now exposes an `institutional` source (priority 4) and inserts it between `unpaywall` and `core` in all three default policies.
- README, integration docs, generated docs-site content, Cline rules, Codex skills, Claude skills, and Copilot agent/policy assets now document artifact reuse, large-output paging, Semantic Scholar 429 handling, and local-vs-remote path behavior.

### Fixed

- Semantic Scholar HTTP 429 and circuit-open failures now surface as source warnings instead of traceback-heavy tool failures, including deep-search paths and markdown responses with analysis disabled.
- Source retry state is task-local, preventing concurrent requests from leaking `last_retryable_error` diagnostics across shared client instances.
- Response-size truncation preserves `source_errors` whenever possible, so agents still receive retry/remediation guidance after capped responses.

### Tests

- Added regression coverage for artifact persistence/reading, `get_fulltext` artifact payloads and raw sidecars, Semantic Scholar 429/circuit behavior, alternate-source diagnostics, source-warning formatting, docs sync, and Cline skill validation.
- Revalidated with full pytest, Ruff, mypy, async-test checks, MCP tool count generation, docs-site generation, Cline skill audit, and diff whitespace checks.

---

## [0.5.9] - 2026-05-11

### Added

- **First-class preprint sources in `unified_search`**: arXiv, medRxiv, and bioRxiv are now selectable via `sources="arxiv,medrxiv,biorxiv"` and are merged into the main result aggregation (deduped against published versions via DOI/title) when `options="preprints"` is set. Previously preprints were fetched on a separate side-channel and displayed in their own section without dedup; now they participate in ranking and aggregation as full `UnifiedArticle` entries with `article_type=PREPRINT` and `oa_status=GREEN`. A new `article_from_preprint` mapper, three `_search_arxiv` / `_search_medrxiv` / `_search_biorxiv` source runners, and registry flags (`selectable_in_unified=True`, `supports_primary_search=True`) underpin the change.

### Removed

- Dead "📄 Preprints (Not Peer-Reviewed)" section in `unified_search` markdown output, the `UnifiedSearchExecutionResult.preprint_results` dataclass field, and the obsolete `PreprintSearcher.search_medical_preprints` convenience method (and its tests). Preprint results now flow through the main aggregator with explicit `article_type=PREPRINT` labelling instead of a parallel side-channel.

---

## [0.5.7] - 2026-04-29

### Added

- New `save_literature_notes` export path for guided local Markdown/wiki/Foam-compatible literature notes, including citation frontmatter, triage sections, index notes, and CSL JSON sidecars.
- Pipeline `globals` and `variables` support for reusable YAML configs with `${name}` substitution and saved-pipeline round trips.
- Pipeline `dry_run` and `stop_at` controls for previewing or partially executing DAGs.
- Structured pipeline JSON output for `output.format: json` and `output_format="json"`, including per-step metadata and structured articles.

### Changed

- Pipeline filter reports now show before/after counts, full exclusion reasons, article type mappings, warnings, and excluded examples.
- `article_types` filtering now supports aliases and fuzzy matching for common clinical study types such as RCT, systematic review, and meta-analysis.
- Pipeline reports now include handoff suggestions for `get_session_pmids`, `prepare_export`, and `save_literature_notes`.
- Docs and AI-agent guidance now clarify that Zotero Keeper remains an external integration boundary rather than PubMed MCP core behavior.

### Fixed

- Unknown `article_types` now fail closed with diagnostics instead of silently disabling the type filter.
- `stop_at` now executes only the requested step's ancestor closure, not independent sibling steps in the same topological batch.
- `min_citations` filters now read real `UnifiedArticle.citation_metrics`, pipeline iCite metadata, and source-specific fallback citation fields.
- `manage_pipeline(action="save")` now gives clearer errors when YAML/JSON parses to a list or scalar instead of a pipeline mapping.

### Tests

- Added coverage for local literature note export, pipeline filter diagnostics, article type aliases, JSON output, dry-run/stop_at behavior, globals/variables persistence, and improved pipeline save errors.
- Revalidated with Ruff, mypy, async-test checks, full pytest, MCP tool count, docs generation, and diff whitespace checks.

---

## [0.5.6] - 2026-04-24

### Added

- New `verify_reference_list` MCP tool for checking plain-text reference lists against PubMed evidence using PMID, DOI, ECitMatch, and conservative title-search paths.
- Workspace-level AI agent setup assets: shared `AGENTS.md`, Cline-specific `.clinerules/` rules and workflows, Copilot guidance sync, VS Code extension recommendations, and the VS Code AI harness setup script.
- Official generated client contract snapshots and source-client regression coverage for OpenAlex, Crossref, Semantic Scholar, Europe PMC, Scopus, Web of Science, and preprint adapters.
- Optional `OPENALEX_API_KEY` support so OpenAlex requests can use authenticated API-key query parameters instead of mailto-only polite-pool auth.

### Changed

- Moved `requests` out of the runtime dependency set and into the `scripts` optional extra; the packaged MCP server now relies on the async/httpx runtime path.
- Removed legacy root-package exports for `PubMedClient` and `SearchResult`; import those from their infrastructure modules when needed.
- Expanded session tooling with activity-log retrieval and stronger session manager coverage.

### Fixed

- Hardened Entrez runtime isolation, retry handling, timeout behavior, and citation/fulltext fallback paths.
- Tightened source-client XML parsing, cache persistence cleanup, browser-session fallback boundaries, and MCP tool callback wrapping.
- Cleaned integrated lint issues before release validation.

### Tests

- Added focused coverage for reference verification, Entrez runtime isolation, generated source clients, file hygiene, session tools, source contracts, and fulltext/source fallbacks.
- Stabilized high-pressure Entrez runtime isolation tests so macOS and Windows CI validate serialization behavior without depending on runner-specific micro-timing.
- Revalidated the integrated branch locally with Ruff, mypy, async-test checks, targeted smoke tests, full pytest, build, branch CI, master CI, and publish workflow before release.

---

## [0.5.5] - 2026-04-24

### Fixed

- Windows installs on Python 3.14 no longer fail during MCP server startup because the runtime no longer imports the native `dependency-injector` extension.
- Replaced the application DI container dependency with a small pure-Python provider layer while preserving singleton, config, override, and reset behavior used by the server and tests.

### Tests

- Verified package build metadata no longer declares `dependency-injector`.
- Revalidated MCP server creation plus the full local test suite.

---

## [0.5.4] - 2026-04-15

### Added

- Browser-session PDF fallback flow for `get_fulltext`, including broker-aware retrieval wiring and source exports for institutional or publisher-gated PDFs

### Changed

- Regenerated docs-site overview, troubleshooting, deployment, and quick-reference content to reflect the current browser-session and pipeline behavior
- Updated tool metadata and integration docs so README and docs navigation match the merged server surface

### Fixed

- Reconciled the local integration branch onto `master` for browser-session fulltext retrieval, Europe PMC fallback handling, and pipeline compatibility updates
- `run_server.py` no longer contains the duplicated `workspace_dir` argument introduced during the integration merge
- Result aggregation and pipeline entities now align with the merged compatibility layer expected by the MCP tools and tests

### Tests

- Added and stabilized regression coverage for Europe PMC fulltext fallback paths so Unpaywall / CORE / browser-session tests no longer depend on live external retries
- Revalidated the merged `master` branch with `scripts/check_async_tests.py` and the full `pytest` suite

---

## [0.5.3] - 2026-04-14

### Fixed

- `unified_search` no longer waits on background clinical-trials I/O after the `Formatting output...` phase begins
- Markdown formatting no longer performs fallback clinical-trials fetches inline, preventing post-formatting tool stalls and cancellations
- PubTator autocomplete now fails open after a 404 by disabling that endpoint for the current process instead of repeatedly retrying a missing route

### Tests

- Added regression coverage to ensure markdown output cancels slow clinical-trials work instead of blocking
- Added regression coverage to ensure formatting does not trigger inline clinical-trials fetches
- Added regression coverage to ensure PubTator autocomplete 404 disables subsequent autocomplete lookups

---

## [0.5.2] - 2026-04-07

### Added

- Cross-platform GitHub Actions CI matrix (Linux / macOS / Windows) with `timeout-minutes` and `concurrency` guard
- Bounded Agent Autonomy roadmap direction (planning / execution / critic / approval control plane)

### Fixed

- `run_server.py` export directory now uses OS temporary path instead of hardcoded `/tmp/pubmed_exports` for true cross-platform support
- `run_server.py` replaced `__import__("pathlib")` anti-pattern with proper top-level import

---

## [0.5.1] - 2026-04-07

### Added

- Pydantic-backed runtime settings surface in `shared/settings.py`
  - centralizes environment parsing for MCP server, HTTP API, source gating, profiling, OpenURL, and scheduler settings
- Source registry and source-expression parsing for unified search
  - supports `auto,-source` and `all,-source` expressions plus `PUBMED_SEARCH_DISABLED_SOURCES`
  - adds default-off Scopus and Web of Science connector skeletons for licensed environments
- Facade-style management tools
  - `read_session` consolidates session reads behind one action-based entry point while keeping legacy wrappers
  - `manage_pipeline` consolidates pipeline CRUD/history/scheduling behind one facade while keeping legacy wrappers
- APScheduler-backed persisted pipeline scheduling
  - `schedule_pipeline` now creates and removes real schedules
  - new scheduling infrastructure persists entries to `schedules.json` and restores jobs on server startup
- Pydantic schema layer for pipeline configs in `application/pipeline/schema.py`
  - separates structural parsing/coercion from semantic autofix
- Fulltext retrieval refactored into explicit discovery / fetch / extract phases
  - `fulltext_discovery.py`, `fulltext_fetch.py`, `fulltext_extract.py`, `fulltext_models.py`
  - `fulltext_download.py` preserved as backward-compatible facade
- Centralized Copilot hook policy in `.github/hooks/copilot-tool-policy.json`
  - bash and PowerShell hooks now read a single shared policy source
- Docs site pipeline tutorials, source-contract reference, and troubleshooting pages
- Article mapper extracted from domain entity into `infrastructure/sources/article_mapper.py`

### Changed

- High-level architecture and docs-site architecture pages now reflect the current 42-tool surface, facade tools, source registry, Pydantic settings, and real pipeline scheduling
- ROADMAP now reflects the current tool count, completed facade/scheduler work, updated session validation workflow, and the new default-off status of commercial connector skeletons
- Fulltext retrieval now routes through `fulltext_service.py` and `fulltext_registry.py`
  - keeps `get_fulltext` focused on normalization, progress/log bridging, and output formatting
  - centralizes identifier-aware source orchestration while preserving the existing public tool contract
- Unified search tool internals split into planning, execution, and request modules for testability

### Fixed

- Template-mode pipeline validation now applies the same output semantic autofix as step-mode validation instead of returning before output correction
- `run_server.py` `--no-security` flag now defaults to `False` instead of being always enabled
- Module-level design and maintenance docstrings restored across repository

---

## [0.5.0] - 2026-04-03

### Added

- Docs site surface under `docs/` with generated browseable pages, source-contract reference, and a site build script
- Shared orchestration primitives for multi-source adapters and cache backends
  - `shared/source_contracts.py` normalizes adapter execution, partial failures, and source-level error envelopes
  - `shared/cache_substrate.py` adds reusable in-memory / JSON-backed cache stores plus deterministic tests
- Release hardening utilities
  - `scripts/run_mutation_gate.py` adds deterministic mutation-gate coverage for core shared modules
  - `tests/test_mcp_protocol_in_memory.py` exercises the real FastMCP server in-memory
- Expanded MCP SDK usage beyond `unified_search`
  - Timeline tools now emit progress updates through FastMCP `Context`
  - `get_fulltext` and `get_text_mined_terms` now emit progress updates, and fulltext retrieval logs degraded-source events to MCP clients
  - New dynamic session resources: `session://last-search`, `session://last-search/pmids`, `session://last-search/results`

### Changed

- Raised MCP dependency floor to `mcp>=1.27` to match the runtime APIs now required by the server (`Context.report_progress`, `Context.log`, `FastMCP.list_tools`, task support)
- Reduced duplicated infrastructure in external clients
  - `PubTatorClient` now uses the shared `BaseAPIClient` transport path instead of maintaining its own retry/rate-limit/request loop
  - `ICiteMixin` now uses `cachetools.TTLCache` instead of a handwritten in-memory TTL cache
- Refactored image search and timeline policy logic into smaller, inspectable modules
  - Image query advising now separates policy tables, scoring, aggregation, and source adapter boundaries
  - Timeline milestone / landmark logic now separates policy tables, diagnostics, and scoring helpers
- Hardened runtime and local release workflows
  - `run_server.py`, `run_copilot.py`, Docker/start scripts, and Copilot smoke-test helpers now align around the current local MCP runtime
  - Test and mutation scripts now run through `uv` consistently
- Promoted PMC Open Access figure extraction as a first-class workflow in the public README guides
  - `get_article_figures` is now documented as the primary figure-first exploration path
  - `get_fulltext(include_figures=True)` is now documented as the fulltext+figures path for OA papers

### Fixed

- Release metadata is now consistent across package and server surfaces (`pyproject.toml`, `pubmed_search.__version__`, tool package headers)
- Source client overrides now accept the shared `params=` execution path used by `BaseAPIClient`
- Unpaywall email resolution now falls back to `NCBI_EMAIL` instead of defaulting to a fake example address
- MCP lifecycle logs now use ASCII separators so Windows terminal output no longer garbles startup / shutdown messages

---

## [0.4.5] - 2026-03-17

### Added

- **Research Context Graph preview in `unified_search`**
  - New `options="context_graph"` mode appends a lightweight Research Context Graph to Markdown output
  - JSON output now includes `research_context` when context graph generation succeeds
  - Reuses PMID-backed timeline data to expose thematic branches without a second tool call
- **MCP progress reporting for `unified_search`**
  - Reports progress for query analysis, semantic enhancement, source selection, deep search, aggregation, enrichment, ranking, and formatting
  - Reduces black-box wait time for MCP clients that provide a progress token
- **Deterministic article identity helpers**
  - New shared `canonical_article_key`, DOI normalization, and title normalization utilities in `shared/article_identity.py`
  - Used across ranking, aggregation, and pipeline execution for stable dedup and diagnostics

### Changed

- **Unified enrichment pipeline now runs in parallel**
  - CrossRef enrichment, OpenAlex journal metrics, and Unpaywall OA enrichment execute concurrently instead of sequentially
  - Reduces end-to-end latency for multi-source searches
- **Weighted RRF support** in ranking fusion
  - Reciprocal Rank Fusion now accepts dimension weights so ranking presets influence fused ordering
- **Tool registry validation prefers public FastMCP APIs**
  - Uses `list_tools()` when available and falls back to private registry only when needed

### Fixed

- Updated tests for async rate limiting, network-skippable external endpoints, and modern FastMCP tool registry behavior
- Synced README examples away from removed `include_preprints` / `peer_reviewed_only` direct params to current `options=` interface

---

## [0.4.4] - 2026-02-25

### Added

- **Article Figure Extraction** — New `get_article_figures` MCP tool (40 total tools, 15 categories)
  - Extract structured figure metadata (label, caption, image URL) from PMC Open Access articles
  - Multi-source fallback chain: Europe PMC XML → PMC efetch XML → BioC JSON
  - Direct image URLs via Europe PMC CDN pattern (deterministic, no extra HTTP request)
  - HTML scraping fallback for exact CDN URLs from PMC article pages
  - PDF download links (PubMed Central + Europe PMC) included in every response
  - Smart identifier detection: auto-detects PMID vs PMC ID from input
  - PMID→PMCID resolution via Europe PMC search API
  - Sub-figure parsing (`include_subfigures=True`) for multi-part figures (A, B, C...)
  - Table image extraction (`include_tables=True`) for `<table-wrap>` with `<graphic>`
  - Section reference mapping — shows which sections mention each figure
  - SSRF protection: URL validation against allowed academic domain whitelist
- **`get_fulltext(include_figures=True)`** — Optional inline figure metadata in fulltext responses
- **Domain Entity**: `ArticleFigure` + `ArticleFiguresResult` dataclasses (`domain/entities/figure.py`)
- **Infrastructure**: `FigureClient(BaseAPIClient)` with JATS XML + BioC JSON parsing (`infrastructure/sources/figure_client.py`)
- **New tool category**: "圖表擷取" (Figure Extraction) in tool registry
- **Spec document**: `docs/archive/design/MCP_Visual_Data_Retrieval_Spec.md` v1.1.0 with review notes (Appendix C)

### Tests

- `test_figure_entity.py` — 10 tests for domain entity serialization and edge cases
- `test_figure_client.py` — 30 tests for SSRF validation, XML/JSON parsing, multi-source fallback, URL resolution
- `test_figure_tools.py` — 18 tests for MCP tool layer, identifier detection, PMID→PMCID resolution, output formatting

---

## [0.4.3] - 2026-02-15

### Added

- **Landmark Paper Detection** (`landmark_scorer.py`, ~250 lines)
  - Multi-signal composite scoring to identify the most important papers
  - 5 weighted components: citation impact (35%), milestone confidence (20%), source agreement (15%), evidence quality (15%), citation velocity (15%)
  - Citation impact uses NIH percentile (priority) → RCR log-scaled → raw count fallback
  - Tier system: landmark (≥0.75) / notable (≥0.50) / minor (≥0.25) / standard
  - Star ratings (⭐⭐⭐ / ⭐⭐ / ⭐) for visual display
  - `LandmarkScore` frozen dataclass in domain entities
  - Integrated into `TimelineBuilder.build_timeline()` via `highlight_landmarks=True` (default)
  - `format_timeline_text()` enhanced with star ratings and score details
- **Research Lineage Tree** (`research_tree.py` domain + `branch_detector.py`)
  - Tree-structured view of research evolution (vs flat timeline)
  - Automatic branching by MilestoneType into 8 categories:
    Discovery, Clinical Development, Regulatory, Evidence Synthesis,
    Guidelines & Practice, Safety, Landmark Studies, Other
  - Clinical Development auto-splits into Phase I/II and Phase III/IV sub-branches
  - `ResearchBranch` dataclass with sub-branches and chronological sorting
  - `ResearchTree` with `to_text_tree()` (ASCII tree), `to_mermaid_mindmap()`, `to_dict()`
  - 3 new output formats in `build_research_timeline`: `tree`, `mindmap`, `json_tree`
- **81 new tests** (54 landmark + 27 tree), total: 2899 passed

### Changed

- `TimelineBuilder._search_topic()` now preserves full iCite data (RCR, percentile, APT, velocity) instead of only citation_count
- `TimelineEvent` gains `landmark_score: LandmarkScore | None` field
- `ResearchTimeline.get_landmark_events()` supports `min_landmark_score` parameter
- `build_research_timeline` MCP tool: new `highlight_landmarks` parameter; new output formats (`tree`, `mindmap`, `json_tree`)

---

## [0.4.2] - 2026-02-15

### Added

- **BM25 Okapi relevance scoring** (`ranking_algorithms.py`)
  - Field-specific boosting: title (2×), MeSH/keywords (1.5×)
  - Micro-corpus construction from search result set
  - Normalized scoring for cross-query comparability
- **Reciprocal Rank Fusion (RRF)** for multi-dimension score fusion
  - Combines BM25, citation, recency, source authority rankings
  - Per-article dimension contribution diagnostics
  - k=60 (Cormack et al., 2009 TREC-optimal)
- **Maximal Marginal Relevance (MMR)** for result diversification
  - MeSH/keyword Jaccard similarity (no ML embeddings needed)
  - Configurable λ parameter (relevance vs diversity balance)
- **Source Disagreement Analysis** (novel contribution)
  - Source Agreement Score (SAS): pairwise overlap coefficient
  - Source Complementarity: fraction of unique-source articles
  - Per-source exclusive findings count
  - Integrated into unified search Markdown & JSON output
- **Reproducibility Score** (novel contribution)
  - 5-component weighted composite: deterministic (0.25), query formality (0.20), source coverage (0.20), result stability (0.15), audit completeness (0.20)
  - Grade system A-F for human interpretation
  - Query feature detection: MeSH tags, Boolean operators, field tags, date restrictions
  - Source stability tiers (PubMed 0.95 → CORE 0.70)
  - Integrated into unified search Markdown & JSON output
- **86 new tests** for all algorithms (BM25, RRF, MMR, Source Disagreement, Reproducibility)

### Changed

- `ResultAggregator.rank()` rewritten with BM25+RRF+MMR pipeline
  - `RankingConfig` extended with `use_bm25`, `use_rrf`, `use_mmr`, `mmr_lambda` fields
  - Original weighted-sum fallback preserved when BM25/RRF disabled
- Unified search output now includes Source Agreement Analysis and Reproducibility Score sections

---

## [0.4.1] - 2026-02-15

### Changed
- **unified.py modular split**: 2802→720 lines (74% reduction)
  - `unified_pipeline.py` — Pipeline execution (~195 lines)
  - `unified_helpers.py` — ICD detection, dispatch strategy, dataclasses (~545 lines)
  - `unified_source_search.py` — Multi-source search + auto-relaxation (~387 lines)
  - `unified_enrichment.py` — CrossRef/Unpaywall/journal metrics enrichment (~363 lines)
  - `unified_formatting.py` — Markdown & JSON result formatting (~349 lines)
  - All 27 symbols re-exported via `__all__` for backward compatibility

### Added
- **Pipeline report auto-save**: Reports automatically saved to workspace `.pubmed-search/reports/`
  - `PipelineStore.save_report()` with dual-scope (workspace + global) support
  - Workspace auto-detection via `.git`/`pyproject.toml` markers

### Fixed
- **source-counts-guard hook**: Updated to scan `unified_formatting.py` (where `_format_unified_results` now lives)
- **Test patch targets**: 6 test files updated to patch functions at their actual module location

---

## [0.4.0] - 2026-02-15

### Added
- **Pipeline System**: DAG-based pipeline executor with dependency resolution
  - 4 built-in templates: quick, standard, deep, custom
  - YAML pipeline definition support
  - Parallel step execution with configurable concurrency
- **Pipeline Persistence**: Save, load, and reuse structured search plans
  - Dual-scope storage: workspace (`.pubmed-search/`) + global (`~/.pubmed-search-mcp/`)
  - 6 management tools: save_pipeline, list_pipelines, load_pipeline, delete_pipeline, get_pipeline_history, schedule_pipeline
  - Auto-validation on save, execution history tracking
  - Pipeline Report Generator with production-grade Markdown reports
- **CORE Integration**: CORE as 6th search source in unified_search
  - 200M+ open access papers from 14,000+ repositories
  - Full text retrieval via CORE API
- **Composite Parameters**: unified_search consolidated from 18 to 7 parameters
  - `filters`: "year:2020-2024, species:human, language:english"
  - `sources`: "pubmed, openalex, semantic_scholar"
  - `options`: "sort:relevance, include_preprints:true"
- **Per-source API Return Counts**: Search results now display per-source counts
  - e.g., "**Sources**: pubmed (8/500), openalex (5)" for agent coverage decisions
  - `source-counts-guard` pre-commit hook to protect this critical feature
- **Research Workflow Tracker**: 7-step TODO-style research guidance via Copilot Hooks
  - Automatic workflow initialization on research intent detection (`analyze-prompt`)
  - Step completion tracking via `postToolUse` hook (`evaluate-results`)
  - Dynamic `instructions` injection for AI context with progress markers (`[x]`/`[ ]`)
  - Intent detection with template mapping (comparison→pico, systematic→comprehensive, etc.)
- **Copilot Hooks Integration**: Three-tier parallel pipeline enforcement via GitHub Copilot Hooks
  - 5 hook events: sessionStart, userPromptSubmitted, preToolUse, postToolUse, sessionEnd
  - 10 scripts (bash + PowerShell) for cross-platform support
  - Three-tier strategy: T1 (simple, allow) / T2 (moderate, allow+suggest) / T3 (complex, deny→pipeline)
  - Quality feedback loop via state files for iterative search improvement
- **Deep Research Architecture Analysis**: Competitive analysis of 8 multi-source search repos

### Changed
- **Single Search Entry Point**: unified_search replaces search_literature as primary entry
- **PipelineExecutor DDD**: Dependency injection for infrastructure layer separation

### Fixed
- **Unpaywall DOI encoding**: Slashes in DOIs were not percent-encoded, causing 422 errors
- **Copilot Hooks encoding/mojibake**: All hook output now ASCII-only (replaced emoji/Chinese with ASCII tags)
  - PowerShell scripts force UTF-8 output encoding
  - All scripts fail-open on errors (`exit 0` instead of `exit 1`)

### Deprecated
- `search_by_icd` — use `convert_icd_mesh` + `unified_search` instead

---

## [0.3.10] - 2026-02-14

### Added

- **14 new pre-commit hooks** — expanded from 17 to 41 hooks total
  - **External tools**: bandit (security), vulture (dead code), deptry (dependency hygiene), semgrep (SAST)
  - **Custom hooks**: future-annotations, no-print-in-src, ddd-layer-imports, no-type-ignore-bare, docstring-tools, no-env-inner-layers, todo-scanner
  - **Standard hooks**: 10 additional pre-commit-hooks (check-builtin-literals, check-case-conflict, check-docstring-first, etc.)
- **vulture_whitelist.py** — Dead code scan whitelist for false positives

### Changed

- **mypy 168→0 errors** — Complete type-safety achievement under `strict = true`
  - Fixed 2 real bugs: missing `await` in `fulltext_download.py` (Semantic Scholar & OpenAlex PDF links were silently broken)
  - Fixed 1 logic bug: `timeline_builder.py` iterated `citation_data` dict keys instead of `.items()`
  - Added proper type annotations across 30+ source files
  - `pyproject.toml` overrides use `disable_error_code` (not `disallow_untyped_defs = false`) for mypy strict compatibility
  - Wrapped `float.__pow__()` returns in `float()` to handle typeshed `Any` return
- **`from __future__ import annotations`** — enforced across all src/ and tests/ files via custom hook
- **Pre-commit hooks expanded** — 17→41 hooks covering security, dead code, dependency hygiene, and SAST

### Fixed

- **Missing `await` in `fulltext_download.py`** — `SemanticScholarClient.get_paper()` and `OpenAlexClient.get_work()` were called without `await`, causing PDF links to never be found (silently caught by try/except)
- **`timeline_builder.py` citation mapping** — `citation_data` dict was iterated by keys instead of `.items()`, causing `citation_count` to never be mapped to articles
- **Test mocks updated** — `Mock()` → `AsyncMock()` for async client methods; citation metrics mock format aligned with actual `dict[str, dict]` return type

---

## [0.3.9] - 2026-02-14

### Added

- **Pre-commit Infrastructure** — 17 automated hooks for code quality enforcement
  - ruff lint + ruff format (auto-fix)
  - mypy strict type checking
  - file-hygiene checker (`scripts/hooks/check_file_hygiene.py`)
  - async-test-checker (`scripts/check_async_tests.py`)
  - tool-count-sync with auto-stage (`scripts/hooks/check_tool_sync.py`)
  - evolution-cycle consistency validator (`scripts/hooks/check_evolution_cycle.py`)
  - Standard hooks: trailing-whitespace, end-of-file-fixer, check-yaml/toml/json, detect-private-key, etc.
  - Pre-push hook: full pytest suite (`-n 4 --timeout=60`)
- **MCP Performance Profiling** — `shared/profiling.py` module with 20 profiling tests
  - Monkey-patches `BaseAPIClient._make_request` for request timing
  - Profiling decorators and context managers

### Changed

- **ruff strictified to maximum** — `select = ["ALL"]` with ~40 justified global ignores in pyproject.toml
- **mypy strictified** — `strict = true` with module overrides; 326→176 errors
- **pytest multi-core enforced** — `-n 4 --timeout=60` via pyproject.toml `addopts`
- **`# noqa` suppressions reduced from 18 to 9** — Root-cause fixes instead of suppression:
  - `_ranking_score` / `_relevance_score` / `_quality_score` renamed to public fields (eliminates SLF001 ×3)
  - `format` → `fmt` parameter rename in `ncbi/utils.py` `export_citations()` (eliminates A001 ×2)
  - Dead `retryable_status_codes` parameter removed from `with_retry()` decorator (eliminates ARG001)
  - Unused `index` parameter removed from `safe_run()` in `async_utils.py` (eliminates ARG001)
  - `RateLimitExceeded` → `RateLimitExceededError` in pubtator client (eliminates N818)
  - Bare `pass` in try-except replaced with `logger.debug()` / explicit `return False` (eliminates S110 ×2)
- **Remaining 9 `# noqa` are all justified** — monkey-patching (SLF001), ExceptionGroup polyfill (N818), security rules (S310, S311, S603), XML import convention (N817), gather error handling (BLE001)

### Fixed

- **Dead code removed** — `retryable_status_codes` parameter in `with_retry()` was never used; retry logic uses typed exception classes (`RateLimitError`, `ServiceUnavailableError`, `NetworkError`)
- **Field visibility corrected** — `_ranking_score`, `_relevance_score`, `_quality_score` in `UnifiedArticle` were accessed cross-module but named as private; now properly public

---

## [0.3.8.1] - 2026-02-12

### Added

- **Algorithm Innovation Research Document** (`docs/archive/research/ALGORITHM_INNOVATION_RESEARCH.md`)
  - Comprehensive internal research document assessing current algorithm depth
  - Honest evaluation: ~60% API wrapping, ~30% rule engines, ~10% real algorithms
  - Identified 3 core pain points: result indigestibility, cross-search amnesia, ranking-research mismatch
  - Proposed 4 solutions: Search Delta, Smart Top-K (MMR), Result Digest, Cumulative Coverage Tracker
  - Academic positioning: MMR (1998), TREC Session Track, Task-based Retrieval — none implemented in MCP ecosystem
  - 8 sections: motivation, pain points, honest assessment, innovation opportunities, search term analysis, implementation roadmap, validation methodology, references

### Changed

- **ROADMAP.md** — Added Phase 10.5: Algorithm Innovation Upgrade with 3-phase plan (A: BM25/RRF/PRF, B: Main Path/Burst/MeSH, C: SPECTER2/PubMedBERT)

---

## [0.3.8] - 2026-02-10

### Added

- **QueryValidator** — Pre-flight PubMed query syntax validation with auto-correction
  - Parentheses/quote balance checking and auto-fix
  - Field tag validation against 30+ valid PubMed tags
  - Empty Boolean operand detection, dangling operator fix
  - Query length limit enforcement (4096 chars)
  - Convenience function `validate_query()` for one-call usage
  - Integrated into `search.py` — queries auto-validated before NCBI API calls
- **NCBI WarningList Detection** — Post-search warning parsing (QuotedPhraseNotFound, PhraseIgnored, etc.)
- **Journal Metrics Enrichment** — OpenAlex `/sources` API integration in `unified_search`
  - `JournalMetrics` dataclass: h-index, 2-year mean citedness, works count, cited-by count, DOAJ status, subject areas
  - `impact_tier` property: Tier 1 (h≥150) / Tier 2 (h≥50) / Tier 3 (h≥20) / Tier 4
  - `get_source()` and `get_sources_batch()` methods on OpenAlex client
  - Output formatting: 📊 Journal metrics displayed per article
- **Peer Review Filter** — `peer_reviewed_only` parameter in `unified_search` (default=True)
  - `_is_preprint()` helper function for article type detection
  - OpenAlex `type` field mapping to `ArticleType` (article→JOURNAL_ARTICLE, preprint→PREPRINT, etc.)
  - Semantic Scholar preprint detection via `publicationVenue.type` and arXiv ID heuristics
- **Preprint Search** — `include_preprints` parameter in `unified_search` (default=False)
  - Dedicated preprint section in results (arXiv, medRxiv, bioRxiv)
  - Preprint detection via DOI prefix (6 prefixes: bioRxiv, medRxiv, arXiv, chemRxiv, SSRN, Research Square), source name, article type, journal name, arXiv ID

### Changed

- **Shared httpx.AsyncClient** — `get_shared_async_client()` singleton replacing per-request client creation in pdf.py, openurl tools, vision search
- **CI** — Removed test job from `publish.yml` (build+publish only, faster releases)

### Fixed

- **README formatting** — Fixed broken Unicode character in `## 🔗 Links` heading, removed stray empty code block in Security section
- **README tool names** — Synced tool tables with `TOOL_CATEGORIES` in both README.md and README.zh-TW.md (removed 5 non-existent tools, corrected ICD tool names)

### Documentation

- **Preprint Search** — Added preprint search sections to README.md and README.zh-TW.md (parameter table, usage examples, design philosophy)
- **Agent Instructions** — Added 情境 5 (preprint search) to `instructions.py` with `include_preprints`/`peer_reviewed_only` parameter guidance

### Tests

- **2380 passed, 27 skipped** — Full test suite healthy
- New: `test_query_validator.py` — 110 tests for QueryValidator
- New: `test_journal_metrics.py` — 41 tests for JournalMetrics enrichment
- New: 12 tests for `_is_preprint()` enhanced detection (DOI prefix, journal name)
- Updated mocks in multiple test files for shared httpx client singleton

---

## [0.3.7] - 2026-02-10

### Added

- **TRUE Deep Search** — `unified_search` now actually executes SemanticEnhancer strategies instead of just extracting entity names
  - 5 parallel strategies: original, mesh_expanded, entity_semantic, fulltext_epmc, broad_tiab
  - `_execute_deep_search()` runs all strategies via `asyncio.gather()`, aggregates and deduplicates results
  - New `deep_search` parameter (default=True) to control behavior
  - `SearchDepthMetrics` displayed in output (depth score, estimated recall/precision, strategies executed)
- **Auto Search Relaxation** — When 0 results found, progressively relax query across 6 levels
  - New `auto_relax` parameter (default=True)
  - 6 relaxation levels: advanced filters → year range → field tags → AND→OR → core keywords → broadest
  - `RelaxationResult` with step-by-step trace of what was tried
- **BaseAPIClient** — New base class for all 8 source clients (`infrastructure/sources/base_client.py`)
  - Unified retry on HTTP 429 with exponential backoff + `Retry-After` header support
  - Built-in rate limiting (configurable `min_interval`)
  - CircuitBreaker error tolerance
  - Consistent `httpx.AsyncClient` lifecycle management
- **Async test checker script** (`scripts/check_async_tests.py`) — Detect async/sync mismatches in tests

### Changed

- **8 source clients refactored to BaseAPIClient** — core.py, crossref.py, europe_pmc.py, ncbi_extended.py, openalex.py, openi.py, semantic_scholar.py, unpaywall.py now inherit from `BaseAPIClient`, removing ~500 lines of duplicated retry/rate-limit boilerplate
- **SemanticEnhancer** — `SearchPlan` dataclass now includes `source`, `expected_precision`, `expected_recall` fields
- **entity_cache.py** — Refactored for cleaner async patterns
- **strategy.py / search.py** — Improved search strategy dispatching
- **copilot-instructions.md** — Added anti-pattern rules (no reinventing wheel, no over-engineering)

### Fixed

- **unified_search never used SemanticEnhancer strategies** — Critical fix: strategies were generated but only entity names extracted for ranking weights; now all strategies are actually executed
- **`_search_europe_pmc()` field mapping** — Fixed to properly convert results using `from_pubmed()` with correct field name mapping
- **mypy type narrowing** — Fixed 4 locations where `asyncio.gather` results needed `cast()` for proper type inference

### Tests

- **2205 passed, 27 skipped** — Full test suite healthy
- New: 23 tests in `test_auto_relaxation.py` covering relaxation logic
- New: 16 tests in `test_unified_search.py` covering deep search integration
- Multiple test files updated for improved async mock patterns

### Technical Details

- 33 files changed, ~1427 insertions, ~939 deletions
- 3 new files: `base_client.py`, `check_async_tests.py`, `test_auto_relaxation.py`

---

## [0.3.6] - 2026-02-10

### Changed

- **Anti-pattern enforcement** — Added rules against reinventing the wheel and over-engineering to copilot-instructions.md
- **File hygiene** — Enforced `uv run` for all tool commands (ruff, mypy, pytest)
- **ruff format** — Applied consistent formatting across codebase

---

## [0.3.5] - 2026-02-10

### Fixed

- **P0: Rate limiting in batch.py** — Added `await _rate_limit()` before `Entrez.esearch` and `Entrez.efetch` calls to prevent NCBI 429 errors during batch operations
- **P1: HTTP 429 retry for all 8 source clients** — Added exponential backoff retry on 429 Too Many Requests for: core.py, crossref.py, europe_pmc.py, ncbi_extended.py, openalex.py, openi.py, semantic_scholar.py, unpaywall.py
  - Safe `Retry-After` header parsing with `try/except (ValueError, TypeError)` to prevent crashes on malformed headers
- **Code review P0/P1 fixes**:
  - `openalex.py`: Added missing `except Exception` handler for network errors
  - `semantic_scholar.py`: Added missing `except Exception` handler for network errors
  - `europe_pmc.py`: Fixed incorrect error message text
  - `ncbi_extended.py`: Removed duplicate exception handler

### Changed

- **copilot_tools.py** — Full rewrite: removed 11 duplicate tool registrations, added proper async/await, cleaned up docstrings (242 ins, 320 del)
- **File hygiene enforcement** — Added 第 7.1.1 條 to CONSTITUTION.md and 🧹 section to copilot-instructions.md; updated .gitignore with temp file exclusion patterns

### Tests

- **2181 passed, 0 failed, 27 skipped** — Full test suite passing
- Fixed 60+ test files for async compatibility after v0.3.4 async migration:
  - `with` → `async with` for httpx.AsyncClient context managers
  - `MagicMock()` → `AsyncMock()` for all async method mocks
  - `urllib.request.urlopen` / `requests.get` mocks → `httpx.AsyncClient` mocks
  - Removed `await` from sync functions; added `await` for async tool function calls
  - `time.sleep` → `asyncio.sleep` in async test code
- Skipped 4 integration test files that make real API calls (test_integration, test_advanced_filters, test_citation_tree, test_perf)

### Technical Details

- 94 files changed
- All source clients now have consistent 429 retry with exponential backoff (1s → 2s → 4s, max 3 retries)
- `pytest-timeout` added as dev dependency (30s default timeout)

---

## [0.3.4] - 2026-02-10

### Changed

- **Architecture: Full Async-First Migration** — All IO operations now use async/await
  - 8 source clients: `urllib.request` → `httpx.AsyncClient` (core, crossref, unpaywall, openi, europe_pmc, openalex, semantic_scholar, ncbi_extended)
  - 9 ncbi/ modules: `Entrez.*` → `await asyncio.to_thread(Entrez.*)` (base, search, citation, batch, strategy, utils, icite, pdf, citation_exporter)
  - `sources/__init__.py`: 5 functions → async (`cross_search` uses `asyncio.gather()` for parallel execution)
  - Application layer: `timeline_builder`, `image_search/service`, `export/links` → async
  - 13 MCP tool files (~49 functions) → `async def`
  - `time.sleep()` → `await asyncio.sleep()` throughout codebase
- **unified.py major refactor**: `ThreadPoolExecutor` → `asyncio.gather()` for parallel multi-source search; removed `asyncio.new_event_loop()` hack
- **openurl.py**: `urllib.request` → `httpx.AsyncClient` for `_test_resolver_url`
- **europe_pmc.py**: Removed `asyncio.run()` workaround (now natively async)
- 7 tool test files updated for async compatibility

### Technical Details

- 41 files changed, +990 insertions, -872 deletions
- All `requests`/`urllib` HTTP calls replaced with `httpx.AsyncClient`
- BioPython Entrez (sync library) wrapped with `asyncio.to_thread()` — no source modification needed
- `ruff check` + `ruff format` pass on all source files

---

## [0.3.3] - 2026-02-09

### Fixed

- **Critical**: Open-i image search returning irrelevant results (3 bugs)
  - Query parameter name was `q` instead of correct `query` — API ignored all search terms
  - Pagination parameter `n` treated as count but is actually end index — wrong page ranges
  - `it` (image type) was forced as required but is optional — prevented searching all types
- Updated `VALID_IMAGE_TYPES` to match official Swagger spec (`g` not `gl`, added `x`, `u`, `xm`, `m`, `p`, `c`)
- Updated `VALID_COLLECTIONS` to match official spec (added `cxr`, `usc`, `hmd`)
- Aligned `ImageQueryAdvisor` graphics type recommendation from `"gl"` → `"g"`

---

## [0.3.2] - 2026-02-09

### Fixed

- **Critical**: `_record_search_only` was calling `.get()` on `UnifiedArticle` dataclass objects
  - Error: `'UnifiedArticle' object has no attribute 'get'`
  - Now handles both dict and dataclass results using `isinstance`/`getattr`
  - Affects `unified_search` tool when recording search history

---

## [0.3.1] - 2026-02-09

### Changed

- **Tool Consolidation: 41 → 34 tools** (-7 tools) — Simplified API surface while preserving all functionality
  - **Timeline**: 6 → 3 tools
    - `build_timeline_from_pmids` → merged into `build_research_timeline(pmids=...)`
    - `get_timeline_visualization` → merged into `build_research_timeline(output_format=...)`
    - `list_milestone_patterns` → removed (static data, Agent can describe)
  - **Vision**: 2 → 1 tool
    - `reverse_image_search_pubmed` → merged into `analyze_figure_for_search(search_type=...)`
  - **ICD**: 3 → 2 tools
    - `convert_icd_to_mesh` + `convert_mesh_to_icd` → unified `convert_icd_mesh` (auto-detects direction)
  - **Citation**: 2 → 1 tool
    - `suggest_citation_tree` → removed (Agent can decide directly)
  - **Session**: 4 → 3 tools
    - `list_search_history` → merged into `get_session_summary(include_history=True)`
  - **OpenURL**: 4 → 2 tools (signature update only, full implementation deferred)
    - `list_resolver_presets` + `test_institutional_access` → planned merge into `configure_institutional_access`

### Removed

- `build_timeline_from_pmids` — use `build_research_timeline(pmids="123,456")`
- `get_timeline_visualization` — use `build_research_timeline(output_format="mermaid|timeline_js|d3")`
- `list_milestone_patterns` — static reference, will be MCP Resource
- `reverse_image_search_pubmed` — use `analyze_figure_for_search(search_type="medical|methodology|results|structure")`
- `convert_icd_to_mesh` / `convert_mesh_to_icd` — use `convert_icd_mesh(code=...)` or `convert_icd_mesh(mesh_term=...)`
- `suggest_citation_tree` — Agent decides based on fetch_article_details results
- `list_search_history` — use `get_session_summary(include_history=True, history_limit=10)`

### Fixed

- Updated 10+ test files to match consolidated tool API
- `tool_registry.py` TOOL_CATEGORIES updated for 34 tools / 13 categories
- All documentation auto-synced via `count_mcp_tools.py --update-docs`

---

## [0.3.0] - 2026-02-09

### Added

- **Phase 4.1: Biomedical Image Search MVP** — New `search_biomedical_images` tool
  - **Domain**: `ImageResult` dataclass + `ImageSource` enum (DDD entity)
  - **Infrastructure**: `OpenIClient` — Open-i (NLM) image search client with rate limiting, pagination, MeSH extraction
  - **Application**: `ImageSearchService` — coordinates search, source resolution, deduplication
  - **Presentation**: `search_biomedical_images` MCP tool with `InputNormalizer` integration
  - Supports image type filters (`xg`=X-ray, `mc`=Microscopy, `ph`=Photo, `gl`=Graphics) and collection filters (`pmc`, `mpx`, `iu`)
  - 44 tests covering all 4 DDD layers

- **Comprehensive Test Coverage (Round 6 & 7)** - 127+ new tests
  - `test_round6_coverage.py`: 85 tests covering unified.py, query_analyzer.py, _common.py
  - `test_round6_part2.py`: 42 tests covering fulltext_download.py, openurl.py, vision_search.py
  - Tests for: multi-source search, enrichment functions, DispatchStrategy, QueryAnalyzer
  - Tests for: FulltextDownloader async methods, OpenURL builder, Vision tools
  - Coverage improvement from 81.9% to 84%+

- **Tool-sync Auto-Update Skill** (`.claude/skills/tool-sync/SKILL.md`)
  - Documents the `count_mcp_tools.py --update-docs` workflow for keeping tool documentation in sync
  - Dynamic `_get_category_order()` in `count_mcp_tools.py` (replaces hardcoded list)

- **Documentation**: `docs/providers/IMAGE_SEARCH_API.md`, `docs/PHASE_4_IMAGE_SEARCH.md`

### Changed

- MCP tools: 40 → **41 tools** across **13 categories** (new: `image_search`)
- Total tests: 2093 passed, 14 skipped
- README Design Philosophy table expanded (5 → 10 rows), Key Differentiators (4 → 7 items)
- README MCP Tools Overview rewritten to match current 41 tools / 13 categories
- README PICO descriptions: clarified as Agent-driven workflow (not auto server behavior)
- Dev tooling: ruff 0.14.13, mypy 1.19.1 — all lint/type errors resolved
- Unified mypy config in `pyproject.toml` (removed standalone `.mypy.ini`)

### Fixed

- **Open-i API `it` parameter now required** — API silently changed behavior; without `it`, returns `{total: 0, Query-Error: "Invalid request type."}`. Default to `xg` (X-ray, broadest coverage ~1.5M results). Added `ph` (Photo) and `gl` (Graphics) to `VALID_IMAGE_TYPES`
- `pico.py` next_steps referencing removed `search_literature()` + `merge_search_results()` → `unified_search()`
- `ImageResult.to_dict()` now uses `dataclasses.asdict()` (auto-tracks new fields)
- `test_tool_registry.py` updated for 13 categories
- `test_perf.py` moved to `tests/` and fixed stale import paths
- Misleading PICO auto-detect claims corrected in both READMEs (5 locations each)
- 109 ruff lint errors fixed (86 auto + 23 manual: E741 `l`→`lnk`, F841 unused vars)

---

## [0.2.8.2] - 2026-02-06

### Added

- **FulltextDownloader Enhancement** - Robust PDF download with enterprise features
  - **Retry with exponential backoff**: Auto-retry on transient failures (429, 500, 502, 503, 504)
  - **Rate limiting**: `asyncio.Semaphore(5)` limits concurrent requests, global 429 handling
  - **Streaming download**: 8KB chunk streaming prevents memory overflow on large PDFs
  - **4 new fulltext sources**: CrossRef Links, DOAJ (Gold OA), Zenodo, PubMed LinkOut
  - Now supports 15 fulltext sources total (was 11)

- **get_fulltext Tool Enhancement**
  - New `extended_sources` parameter: Enable all 15 sources (default: 3 core sources)
  - Source priority: Europe PMC > Unpaywall > CORE > CrossRef > DOAJ > Zenodo > ...

- **Package Import Tests**
  - 27 comprehensive tests for package exports validation
  - Tests cover: core imports, infrastructure, domain, application, MCP tools
  - Verifies circular import prevention

### Fixed

- **Mypy Type Errors**
  - `session/manager.py`: Fixed `Path | None` operator error with proper null check
  - `openurl.py`: Added proper type annotation for `result` dict

- **Test File API Signatures**
  - Updated `test_package_imports.py` to match current API
  - Fixed `UnifiedArticle` creation (source → primary_source)
  - Fixed `create_mcp_server` parameters (ncbi_api_key → api_key)
  - Fixed export function imports (format_ris → export_ris)

### Changed

- FulltextDownloader now uses httpx streaming instead of buffered download
- Zenodo test allows 403 (Cloudflare protection) as valid response

---

## [0.2.9] - 2026-01-28

### Fixed

- **Timeline Tools Bug Fixes**
  - Fixed ResponseFormatter API calls (format_error→error, format_info→no_results)
  - Fixed search parameter name (max_results→limit) in TimelineBuilder
  - Fixed BioPython StringElement type conversion for year comparison
  - Added `_parse_month()` in MilestoneDetector for month string parsing ("Jan"→1)

- **Session Recording**
  - Fixed `unified_search` not recording results to session
  - Added `_record_search_only()` call for data consistency

### Added

- **ROADMAP Phase 14: Research Gap Detection** - New innovative direction
  - 5 gap types: topic intersection, method transfer, population, outcome, geographic
  - Tools planned: `detect_research_gaps`, `find_topic_intersection_gaps`, etc.
  - Competitive advantage: No competitor offers automated multi-type gap detection

### Changed

- Tool categories increased from 11 to 12 (added "研究時間軸")
- Updated tool_registry.py with timeline tools category

---

## [0.2.8] - 2026-01-28

### Added

- **Research Timeline System (Phase 13.1 MVP)** - 6 new MCP tools for temporal research analysis
  - `build_research_timeline` - Build timeline showing key milestones from a topic
  - `build_timeline_from_pmids` - Build timeline from specific PMID list
  - `analyze_timeline_milestones` - Analyze milestone distribution and patterns
  - `get_timeline_visualization` - Generate Mermaid/TimelineJS/D3 visualization
  - `compare_timelines` - Compare research timelines of multiple topics
  - `list_milestone_patterns` - View detection patterns for debugging

- **Milestone Detection Engine**
  - Pattern-based detection using regex (transparent and extensible)
  - Detects: FDA/EMA approvals, Phase 1/2/3/4 trials, meta-analyses, guidelines
  - Detects: Safety alerts, label updates, landmark studies (by citation count)
  - Evidence level inference (Oxford CEBM simplified)

- **Domain Entities**
  - `TimelineEvent` - Immutable event with milestone type, confidence score
  - `ResearchTimeline` - Complete timeline with period grouping
  - `MilestoneType` - 20+ categorized milestone types
  - `EvidenceLevel` - Evidence quality classification

- **Visualization Outputs**
  - Mermaid timeline (renders in VS Code, GitHub, Markdown)
  - TimelineJS JSON format (for web embedding)
  - D3.js compatible format (for custom visualization)

### Changed

- Tool count increased from 34 to 40 MCP tools

---

## [0.2.7] - 2026-01-28

### Security

- **XML Parsing Security** - Replaced vulnerable `xml.etree.ElementTree` with `defusedxml`
  - Prevents XXE (XML External Entity) attacks
  - Affected files: europe_pmc.py, preprints.py
  - Added `defusedxml>=0.7.1` to dependencies

- **URL Scheme Validation** - Added scheme validation for urlopen calls
  - Prevents SSRF (Server-Side Request Forgery) attacks
  - Only allows http/https schemes
  - Added nosec comments for hardcoded API endpoints (CORE, Europe PMC, CrossRef, etc.)

### Fixed

- **Bandit Security Scan** - Resolved all medium/high severity issues
  - B310: URL scheme validation added
  - B314: XML parsing security fixed
  - 0 security issues remaining

---

## [0.2.6] - 2026-01-27

### Fixed

- **HTTP API Error Handling** - Improved Windows compatibility
  - Handle WinError 10013 (permission denied) gracefully
  - Downgrade all HTTP API startup failures from ERROR to WARNING
  - HTTP API is optional; MCP server works normally without it

---

## [0.2.5] - 2026-01-27

### Fixed

- **Server Startup Bug** - Fixed AttributeError in `main()` function
  - Changed `server._session_manager` to `server._pubmed_session_manager`
  - This bug could cause MCP server startup failure with exit code 1

---

## [0.2.4] - 2026-01-27

### Added

- **Tool Registration Architecture Refactoring** - Centralized management
  - New `tool_registry.py` - Central tool registration with `TOOL_CATEGORIES` and validation
  - New `instructions.py` - AI Agent usage instructions (7KB)
  - New `tools/icd.py` - ICD conversion tools module (moved from resources.py, 379 lines)
  - New `TOOLS_INDEX.md` - Complete tool index documentation
  - `validate_tool_registry()` - Runtime validation to ensure TOOL_CATEGORIES sync with registered tools

- **Automated Tool Statistics Script** (`scripts/count_mcp_tools.py`)
  - Get actual tool count from FastMCP runtime (equals MCP tools/list response)
  - Auto-update README.md, README.zh-TW.md, copilot-instructions.md, TOOLS_INDEX.md
  - Usage: `uv run python scripts/count_mcp_tools.py --update-docs`
  - Supports `--json`, `--verbose`, `--quiet` output modes

### Changed

- **README Tool Count Sync** - 21 → 34 MCP Tools
  - Fixed outdated tool count in all documentation
  - Tool descriptions auto-generated from FastMCP Tool.description

- **Git Pre-commit Skill Update** - Added `tool-count-sync` step
  - Now includes mandatory tool statistics sync before commit
  - Ensures documentation always matches codebase

### Fixed

- **ICD Tools Misplacement** - Moved 379 lines from resources.py to tools/icd.py
  - Proper module separation following DDD architecture
  - Fixed import in unified.py to use new location

---

## [0.2.2] - 2026-01-26

### Changed

- **CI/CD Pipeline Modernization** - Production-level quality gates
  - Migrated from `pip` + `python -m build` to `uv` (faster, more reliable)
  - Added pre-publish test job: tests, ruff check, ruff format check
  - Only publishes to PyPI if all quality checks pass
  - Configured mypy for production-ready type checking
- **HTTP Client Refactoring** - Unified exception handling + auto-retry mechanism
  - Added exception hierarchy: `RateLimitError`, `NetworkError`, `ServiceUnavailableError`, `ParseError`
  - Added `@with_retry` decorator with exponential backoff (max 3 retries)
  - New methods: `http_get()`, `http_post()` (raise exceptions)
  - Backward compatible: `http_get_safe()`, `http_post_safe()` (return None)

### Fixed

- **Code Quality** - Achieved production-level linting standards
  - Fixed all 41 ruff linting errors (unused variables, imports, bare except, comparisons)
  - Auto-formatted 43 files with ruff format
  - Added types-requests for better type coverage
  - All 672 tests passing ✅
- **Test Import Paths** - Mass fix for 40+ test files after DDD refactoring
  - `pubmed_search.client` → `pubmed_search.infrastructure.http`
  - `pubmed_search.entrez` → `pubmed_search.infrastructure.ncbi`
  - `pubmed_search.sources` → `pubmed_search.infrastructure.sources`
  - `pubmed_search.mcp` → `pubmed_search.presentation.mcp_server`
  - `pubmed_search.exports` → `pubmed_search.application.export`
  - Export `SearchResult`, `AggregationStats` from main module
  - Fix `COREClient` import path (shared → core)
  - Update SessionManager test API calls
  - **Test Results**: 672 passed, 14 skipped ✅ (Before: 322 passed, 121 failed)

---

## [0.2.1] - 2026-01-26

### Added

- **ClinicalTrials.gov Integration** - Auto-display related ongoing trials
  - unified_search now shows relevant clinical trials at the end
  - Uses free public API (no API key required)
  - Status indicators: 🟢 RECRUITING, 🟡 ACTIVE, ✅ COMPLETED
- **Study Type Badge Display** - Evidence level badges from PubMed publication_types
  - 🟢 Meta-Analysis (1a), Systematic Review (1a), RCT (1b)
  - 🟡 Clinical Trial (1b-2b)
  - 🟠 Case Report (4)
  - Data from PubMed API, not inference

---

## [0.2.0] - 2026-01-26

### 🏗️ DDD Architecture Refactor

Major restructuring to Domain-Driven Design (DDD) architecture for better maintainability.

### Changed

**Directory Structure Reorganization:**
```
src/pubmed_search/
├── domain/                 # Core business logic
│   └── entities/           # UnifiedArticle, Author, etc.
├── application/            # Use cases
│   ├── search/             # QueryAnalyzer, ResultAggregator
│   ├── export/             # Citation export (RIS, BibTeX...)
│   └── session/            # SessionManager
├── infrastructure/         # External systems
│   ├── ncbi/               # Entrez, iCite, Citation Exporter
│   ├── sources/            # Europe PMC, CORE, CrossRef...
│   └── http/               # HTTP clients
├── presentation/           # User interfaces
│   ├── mcp_server/         # MCP tools, prompts, resources
│   └── api/                # REST API
└── shared/                 # Cross-cutting concerns
    ├── exceptions.py
    └── async_utils.py
```

**Breaking Changes:**
- `mcp/` → `presentation/mcp_server/` (避免與 mcp 套件衝突)
- `entrez/` → `infrastructure/ncbi/`
- `sources/` → `infrastructure/sources/`
- `exports/` → `application/export/`
- `unified/` → `application/search/`
- `models/` → `domain/entities/`

### Added

- **ResultAggregator Refactoring** - O(n) deduplication with Union-Find algorithm
  - Multi-dimensional ranking: relevance, quality, recency, impact, source_trust
  - RankingConfig presets: default, impact_focused, recency_focused, quality_focused
  - DeduplicationStrategy: STRICT, MODERATE, AGGRESSIVE
  - 66 tests, 96% coverage

- **9 MCP Research Prompts** (Phase 6 Complete):
  - `quick_search` - 快速主題搜尋
  - `systematic_search` - MeSH 擴展系統性搜尋
  - `pico_search` - PICO 臨床問題搜尋
  - `explore_paper` - 從關鍵論文深入探索
  - `gene_drug_research` - 基因/藥物研究
  - `export_results` - 匯出引用
  - `find_open_access` - 尋找開放存取版本
  - `literature_review` - 完整文獻回顧流程
  - `text_mining_workflow` - 文字探勘工作流程

- **NCBI Citation Exporter API** - Official citation export (RIS, MEDLINE, CSL)
  - `prepare_export(source="official")` uses official NCBI API (default)
  - `prepare_export(source="local")` uses local formatting (for BibTeX, CSV)
- **Python 3.10 Compatibility** - Fixed `TypeVar` syntax and `ExceptionGroup` fallback

### Fixed

- Import conflicts with `mcp` package resolved by renaming to `mcp_server`
- Deep relative imports replaced with absolute imports for maintainability

---

## [0.1.29] - 2026-01-22

### 📦 Complete API Export

Enhanced `__init__.py` to export all useful classes and functions for easy import.

### Added

Now you can import directly from `pubmed_search`:

```python
# NCBI Extended (Gene, PubChem, ClinVar)
from pubmed_search import NCBIExtendedClient

# Europe PMC (fulltext, text mining)
from pubmed_search import EuropePMCClient

# Export citations
from pubmed_search import export_articles, export_ris, export_bibtex

# OpenURL / Institutional access
from pubmed_search import get_openurl_link, list_openurl_presets

# Strategy & Query Analysis
from pubmed_search import SearchStrategyGenerator, QueryAnalyzer
```

**New Exports:**
- `NCBIExtendedClient` - Gene, PubChem, ClinVar databases
- `EuropePMCClient` - Fulltext XML, text-mined annotations
- `export_articles`, `export_ris`, `export_bibtex`, `export_csv`, `export_medline`, `export_json`
- `get_openurl_link`, `list_openurl_presets`, `configure_openurl`
- `SearchStrategyGenerator`, `QueryAnalyzer`, `ResultAggregator`
- Multi-source client getters: `get_semantic_scholar_client`, `get_openalex_client`, etc.

---

## [0.1.28] - 2026-01-22

### 🔧 Python Version Compatibility

Lowered Python version requirement for broader compatibility with ToolUniverse.

### Changed

- **Python Version**: Lowered `requires-python` from `>=3.12` to `>=3.10`
- Verified all syntax is Python 3.10+ compatible (union types `|`, generic types)
- MCP SDK only requires Python >=3.10

---

## [0.1.27] - 2026-01-22

### 🧹 Cleanup & ToolUniverse Integration

Repository cleanup and ToolUniverse integration finalized.

### Changed

- **Removed** `tooluniverse-integration/` folder (now in ToolUniverse repo)
- **Removed** `CHANGELOG_0.1.20.md` (legacy, content in main CHANGELOG)
- **Updated** `.gitignore`: Added `.mypy_cache/`, `.ruff_cache/` exclusions

### ToolUniverse Integration (25 Tools)

Complete integration with [ToolUniverse](https://github.com/HarvardLab/ToolUniverse):
- All 25 MCP tools now available as ToolUniverse Local Tools
- Thin wrapper pattern: delegates to `pubmed-search-mcp` package
- Categories: Search, Query Intelligence, Article Exploration, Full Text, NCBI Extended, Citation Network, Export, Vision Search, Institutional Access

---

## [0.1.26] - 2026-01-21

### 🏥 Advanced Clinical Filters (Phase 2.1)

New feature: PubMed advanced filters for precise clinical research!
Based on official PubMed Help documentation.

### Added

- **Advanced Filter Parameters** in `search_literature()` and `unified_search()`:
  - `age_group`: Filter by age group (newborn, infant, child, adolescent, adult, aged, aged_80...)
  - `sex`: Filter by sex (male, female)
  - `species`: Filter by species (humans, animals)
  - `language`: Filter by publication language (english, chinese, japanese...)
  - `clinical_query`: PubMed Clinical Queries (therapy, diagnosis, prognosis, etiology)

- **New Constants** (`entrez/search.py`):
  - `AGE_GROUP_FILTERS`: 10 MeSH-based age group filters
  - `SEX_FILTERS`: Male/Female MeSH filters
  - `SPECIES_FILTERS`: Humans/Animals filters
  - `LANGUAGE_FILTERS`: 10 common language codes
  - `CLINICAL_QUERY_FILTERS`: 5 validated clinical query strategies
  - `MESH_SUBHEADINGS`: 22 MeSH subheadings for future use

### Usage Examples

```python
# Find elderly diabetes treatment RCTs
search_literature(
    query="diabetes treatment",
    age_group="aged",
    species="humans",
    clinical_query="therapy",
    min_year=2020
)

# Female breast cancer screening studies
unified_search(
    query="breast cancer screening",
    sex="female",
    language="english"
)
```

### Updated Skills

- `pubmed-quick-search/SKILL.md`: Added advanced filter examples
- `pubmed-systematic-search/SKILL.md`: Added clinical filter workflow
- `pubmed-mcp-tools-reference/SKILL.md`: Added filter parameter table

---

## [0.1.25] - 2025-01-14

### 🏛️ Institutional Access / OpenURL Link Resolver Integration

New feature: Access paywalled articles through your institutional library subscription
using OpenURL link resolvers!

### Added

- **New Module** (`sources/openurl.py`):
  - `OpenURLBuilder`: Build OpenURL links from article metadata
  - `OpenURLConfig`: Configuration management with environment variable support
  - `configure_openurl()`: Programmatic configuration
  - Pre-configured presets for common institutions (台大、成大、Harvard、MIT...)

- **New MCP Tools** (`mcp/tools/openurl.py`):
  - `configure_institutional_access`: Set up your library's link resolver
  - `get_institutional_link`: Generate OpenURL for any article
  - `list_resolver_presets`: List available institution presets

### Configuration

```bash
# Environment variable
export OPENURL_RESOLVER="https://your.library.edu/openurl"
export OPENURL_PRESET="ntu"  # Or use preset name

# Or configure via MCP tool
configure_institutional_access(preset="ntu")
configure_institutional_access(resolver_url="https://...")
```

### Available Presets

| Region | Institutions |
|--------|--------------|
| 🇹🇼 台灣 | ntu (台大), ncku (成大), nthu (清大), nycu (陽明交大) |
| 🇺🇸 USA | harvard, stanford, mit, yale |
| 🇬🇧 UK | oxford, cambridge |
| 🔧 Generic | sfx, 360link, primo |

### Workflow

```
1. Configure your resolver:
   configure_institutional_access(preset="ntu")

2. Search for articles:
   unified_search("propofol pharmacokinetics")

3. Get library access link:
   get_institutional_link(pmid="38353755")
   → Opens your library's login to access full text
```

---

## [0.1.24] - 2025-01-12

### 📚 Enhanced Tool Documentation for Agent Understanding

Improved MCP tool descriptions with comprehensive workflows, step-by-step
instructions, and usage examples. This makes it easier for AI agents to
understand when and how to use each tool.

### Enhanced

- **Citation Network Tools** - Complete workflow documentation:
  - `find_related_articles`: Added 3-tool citation network exploration guide
  - `find_citing_articles`: Added forward citation search use cases
  - `get_article_references`: Added backward citation search workflow

- **Vision Search Tools** - Detailed 5-step workflow:
  - `reverse_image_search_pubmed`: Complete workflow from image to literature
  - Added search type explanations (comprehensive, methodology, results, structure, medical)

### Documentation

- Added `docs/research/REFERENCE_REPOSITORIES.md`:
  - Detailed analysis of 6 key Python libraries for literature search
  - scholarly, habanero, pyalex, metapub, bioservices, wos-starter
  - Learning points, integration suggestions, code examples
  - Web of Science Starter API documentation

### Reference Libraries Studied

| Library | Key Feature | Learning Priority |
|---------|-------------|-------------------|
| metapub | FindIt PDF discovery | **Extreme** |
| habanero | Content negotiation | High |
| pyalex | Pipe operations | Medium |
| scholarly | Proxy rotation | Medium |
| bioservices | Multi-service framework | Medium |
| wos-starter | Times Cited data | Low |

---

## [0.1.23] - 2025-01-11

### 🖼️ Vision-to-Literature Search (Experimental)

New feature: Search PubMed using images! Analyze scientific figures,
medical images, or molecular structures to find related literature.

### Added

- **New Tools** (`vision_search.py`):
  - `analyze_figure_for_search`: Analyze an image and extract search terms
  - `reverse_image_search_pubmed`: Specialized prompts for different image types

- **MCP ImageContent Protocol Support**:
  - Returns images using standard MCP `ImageContent` type
  - Agent uses vision capabilities to analyze
  - Supports URL, base64, and data URI inputs

### Workflow

```mermaid
graph LR
    A[User provides image] --> B[MCP returns ImageContent]
    B --> C[Agent vision analysis]
    C --> D[Extract search terms]
    D --> E[unified_search]
    E --> F[Related literature]
```

### Search Types

| Type | Focus |
|------|-------|
| `comprehensive` | General analysis |
| `methodology` | Lab equipment, techniques |
| `results` | Charts, graphs, data |
| `structure` | Molecular/chemical structures |
| `medical` | Clinical imaging |

### Example

```python
# From URL
analyze_figure_for_search(url="https://journal.com/figure1.png")

# From base64
analyze_figure_for_search(image="data:image/png;base64,...")

# With context
analyze_figure_for_search(
    url="https://example.com/western_blot.jpg",
    context="Looking for similar protein expression studies"
)
```

---

## [0.1.22] - 2025-01-12

### 🚀 Python 3.12+ Performance & Error Handling

Major infrastructure upgrade with Python 3.12+ features.

### Added

- **New Core Module** (`src/pubmed_search/core/`):
  - **Unified Exception Hierarchy**:
    - `PubMedSearchError` - Base with context, severity, retryable flags
    - `APIError` → `RateLimitError`, `NetworkError`, `ServiceUnavailableError`
    - `ValidationError` → `InvalidPMIDError`, `InvalidQueryError`, `InvalidParameterError`
    - `DataError` → `NotFoundError`, `ParseError`
    - `ConfigurationError`
  - **Agent-Friendly Error Formatting**:
    - `to_agent_message()` - Emoji-rich, structured error messages
    - `to_dict()` - JSON-serializable error info
    - `is_retryable_error()` - Automatic retry detection
    - `get_retry_delay()` - Exponential backoff calculation

- **Async Utilities** (`core/async_utils.py`):
  - `RateLimiter` - Token bucket rate limiting for API compliance
  - `async_retry` - Decorator with exponential backoff + jitter
  - `gather_with_errors[T]` - TaskGroup-based parallel execution
  - `batch_process[T, R]` - Batch processing with rate limiting
  - `CircuitBreaker` - Fault tolerance pattern
  - `AsyncConnectionPool[T]` - Generic connection pooling
  - `timeout_with_fallback[T]` - Timeout with fallback value

- **Tests**: `tests/test_core_module.py` - Comprehensive core module tests

### Changed

- **Python Version**: `>=3.11` → `>=3.12`
  - Type parameter syntax (PEP 695): `async def gather_with_errors[T](...)`
  - ExceptionGroup (PEP 654) for multi-error handling
  - `asyncio.TaskGroup` for structured concurrency
  - `slots=True` and `frozen=True` dataclasses for efficiency

### Python 3.12+ Features Used

```python
# Type parameter syntax (PEP 695)
async def gather_with_errors[T](*coros: Awaitable[T]) -> list[T]: ...

# Frozen dataclass with slots
@dataclass(frozen=True, slots=True)
class ErrorContext:
    tool_name: str | None = None
    suggestion: str | None = None

# TaskGroup for structured concurrency
async with asyncio.TaskGroup() as tg:
    for coro in coros:
        tg.create_task(coro)
```

---

## [0.1.21] - 2025-01-11

### 🔥 Enhanced Fulltext Retrieval

Major upgrade to `get_fulltext` tool with multi-source support.

### Added

- **New InputNormalizer methods for flexible identifier handling**:
  - `normalize_doi()`: Normalizes DOI formats (10.xxx, doi:xxx, https://doi.org/xxx)
  - `normalize_identifier()`: Auto-detects identifier type (PMID/PMC ID/DOI)

### Changed

- **`get_fulltext` now supports flexible input**:
  - PMC ID: `get_fulltext(pmcid="PMC7096777")`
  - PMID: `get_fulltext(pmid="12345678")`
  - DOI: `get_fulltext(doi="10.1038/...")`
  - Auto-detect: `get_fulltext(identifier="anything")`

- **Multi-source fulltext retrieval**:
  1. **Europe PMC** - Structured fulltext with sections
  2. **Unpaywall** - Finds OA versions via DOI (gold/green/hybrid)
  3. **CORE** - 200M+ open access papers

- **PDF link aggregation**:
  - Collects PDF links from all sources
  - Shows OA status (Gold 🥇, Green 🟢, Hybrid 🔶)
  - Includes version info and license

### Example Output

```markdown
📖 **Article Title**
🔍 Sources checked: Europe PMC, Unpaywall, CORE

## 📥 PDF/Fulltext Links

- 📄 **PubMed Central** 🔓 Open Access
  https://www.ncbi.nlm.nih.gov/pmc/articles/PMC.../pdf/
- 📄 **Unpaywall (repository)** 🟢 Green OA
  https://repository.example.com/paper.pdf
  _Version: acceptedVersion_
- 📄 **CORE**
  https://core.ac.uk/download/...

## 📝 Content

### Introduction
...
```

---

## [0.1.20] - 2025-01-26

### 🎯 Tool Simplification: 34 → 25 Tools (-26%)

Major architectural simplification for better Agent UX.

### Changed

- **Unified Search Entry Point**: `unified_search` now handles all multi-source searches
  - Integrated: `search_literature`, `search_europe_pmc`, `search_core`, `search_openalex`
  - Auto-executes: `merge_search_results`, `expand_search_queries`

- **Streamlined Fulltext Tools**:
  - `get_fulltext` retained (Europe PMC)
  - `get_text_mined_terms` retained (text mining annotations)
  - Removed redundant: `get_fulltext_xml`, `search_europe_pmc`, `get_europe_pmc_citations`

### Removed (Functionality Integrated)

- `search_literature` → Use `unified_search`
- `search_europe_pmc` → Use `unified_search(sources=["europe_pmc"])`
- `search_core`, `search_core_fulltext` → Use `unified_search(sources=["core"])`
- `search_openalex` → Use `unified_search(sources=["openalex"])`
- `merge_search_results` → Auto-executed by unified_search
- `expand_search_queries` → Auto-executed by unified_search
- `get_fulltext_xml` → Use `get_fulltext`
- `get_europe_pmc_citations` → Use `find_citing_articles`

### Tool Categories (25 Total)

| Category | Tools | Count |
|----------|-------|-------|
| Search Entry | `unified_search` | 1 |
| Query Intelligence | `parse_pico`, `generate_search_queries`, `analyze_search_query` | 3 |
| Article Exploration | `fetch_article_details`, `find_related_articles`, `find_citing_articles`, `get_article_references`, `get_citation_metrics` | 5 |
| Fulltext | `get_fulltext`, `get_text_mined_terms` | 2 |
| NCBI Extended | `search_gene`, `get_gene_details`, `get_gene_literature`, `search_compound`, `get_compound_details`, `get_compound_literature`, `search_clinvar` | 7 |
| Citation Network | `build_citation_tree`, `suggest_citation_tree` | 2 |
| Session Management | `get_session_pmids`, `list_search_history`, `get_cached_article`, `get_session_summary` | 4 |
| Export | `prepare_export` | 1 |

---

## [0.1.19] - 2025-01-26

### 🔧 InputNormalizer + Mypy Fixes

Stable release with comprehensive type safety improvements.

### Added

- **InputNormalizer** class in `_common.py` for consistent input handling
- Type-safe normalization for: PMIDs, queries, limits, years, booleans

### Fixed

- All 77 mypy type errors resolved
- All 12 ruff linting errors fixed
- Proper `Optional[T]` type annotations throughout

---

## [0.1.18] - 2025-12-15

### 📚 CORE API & NCBI Extended Databases Integration

Added two major data source integrations:
1. **CORE** - 200M+ open access research papers from institutional repositories
2. **NCBI Extended** - Gene, PubChem, and ClinVar databases

### Added

- **CORE API Client** (`sources/core.py` - 400+ lines)
  - `search()` - Search 200M+ metadata records with field-specific queries
  - `search_fulltext()` - Search within 42M+ full text papers
  - `get_work()` - Get work details by CORE ID
  - `get_fulltext()` - Retrieve full text content
  - `search_by_doi()` / `search_by_pmid()` - Find papers by identifier
  - Supports optional API key for higher rate limits (5000/day)

- **NCBI Extended Client** (`sources/ncbi_extended.py` - 400+ lines)
  - **Gene Database**:
    - `search_gene()` - Search by gene name/symbol
    - `get_gene()` - Get gene details by ID
    - `get_gene_pubmed_links()` - Get linked PubMed articles
  - **PubChem Database**:
    - `search_compound()` - Search chemical compounds
    - `get_compound()` - Get compound details (formula, SMILES, etc.)
    - `get_compound_pubmed_links()` - Get linked PubMed articles
  - **ClinVar Database**:
    - `search_clinvar()` - Search clinical variants
    - Returns pathogenicity, conditions, gene associations

- **MCP Tools for CORE** (`mcp/tools/core.py`)
  - `search_core` - Search 200M+ open access papers
  - `search_core_fulltext` - Search within paper content
  - `get_core_paper` - Get paper details
  - `get_core_fulltext` - 📄 Get full text content
  - `find_in_core` - Find papers by DOI/PMID

- **MCP Tools for NCBI Extended** (`mcp/tools/ncbi_extended.py`)
  - `search_gene` - 🧬 Search Gene database
  - `get_gene_details` - Get gene information
  - `get_gene_literature` - Get gene-linked PubMed articles
  - `search_compound` - 💊 Search PubChem
  - `get_compound_details` - Get compound information
  - `get_compound_literature` - Get compound-linked articles
  - `search_clinvar` - 🔬 Search clinical variants

- **Sources Module Integration**
  - `SearchSource.CORE` enum value
  - `get_core_client()` factory function
  - `get_ncbi_extended_client()` factory function
  - `cross_search()` now includes CORE by default

- **Tests** (`tests/test_core_ncbi_extended.py` - 17 tests)
  - Unit tests for CORE client
  - Unit tests for NCBI Extended client
  - MCP tools registration tests
  - Sources integration tests

### Technical Details

- **CORE API**:
  - Base URL: `https://api.core.ac.uk/v3`
  - Rate limits: 100/day (no key), 1000/day (free key), 5000/day (academic)
  - Environment variable: `CORE_API_KEY`

- **NCBI E-utilities**:
  - Uses existing Entrez infrastructure
  - Environment variables: `NCBI_EMAIL`, `NCBI_API_KEY`
  - Rate limits: 3/sec (no key), 10/sec (with key)

- **Dependencies**: Zero new dependencies (urllib only)

---

## [0.1.17] - 2025-12-15

### 🇪🇺 Europe PMC Integration

Added Europe PMC as a new data source with unique fulltext XML retrieval capabilities.
This provides access to 33M+ publications and 6.5M open access fulltext articles.

### Added

- **Europe PMC Client** (`sources/europe_pmc.py` - 500+ lines)
  - `search()` - Full-text search with OA/fulltext filters
  - `get_article()` - Get article by source/ID
  - `get_fulltext_xml()` - **Unique feature**: Direct JATS XML fulltext retrieval
  - `get_references()` / `get_citations()` - Citation network traversal
  - `get_text_mined_terms()` - Text-mined annotations (genes, diseases, chemicals)
  - `parse_fulltext_xml()` - Parse JATS XML into structured sections

- **MCP Tools for Europe PMC** (`mcp/tools/europe_pmc.py`)
  - `search_europe_pmc` - Search with OA/fulltext/sort filters
  - `get_fulltext` - 📄 Get parsed fulltext (structured sections)
  - `get_fulltext_xml` - Get raw JATS XML
  - `get_text_mined_terms` - 🔬 Get annotations (genes, diseases, chemicals)
  - `get_europe_pmc_citations` - Citation network (citing/references)

- **Sources Module Integration**
  - `SearchSource.EUROPE_PMC` enum value
  - `get_europe_pmc_client()` factory function
  - `search_alternate_source()` support for "europe_pmc"
  - `cross_search()` now includes europe_pmc by default

- **Tests** (`tests/test_europe_pmc.py` - 23 tests)
  - Unit tests for client with mocked responses
  - Unit tests for MCP tools
  - Integration tests with real API calls

### Technical Details

- **API**: No API key required, 1000 req/hour rate limit
- **Base URL**: `https://www.ebi.ac.uk/europepmc/webservices/rest`
- **Dependencies**: Zero new dependencies (urllib only)
- **Normalization**: Europe PMC results converted to PubMed-compatible format

---

## [0.1.16] - 2025-12-15

### 🔍 Multi-Source Academic Search (Internal)

Added internal support for Semantic Scholar and OpenAlex as alternate search sources.
External API unchanged - this is an internal enhancement ("掛羊頭賣狗肉").

### Added

- **Multi-Source Search Module** (`sources/`)
  - `SemanticScholarClient` - Semantic Scholar Graph API v1 client (318 lines)
  - `OpenAlexClient` - OpenAlex API client (340 lines)
  - Cross-search orchestration with deduplication (319 lines)
  - All using `urllib` (no extra dependencies)

- **Internal Parameters in `search_literature`** (not exposed in MCP API docs)
  - `source`: Switch between "pubmed", "semantic_scholar", "openalex"
  - `open_access_only`: Filter for open access papers
  - `cross_search_fallback`: Auto-search OpenAlex when PubMed < threshold
  - `cross_search_threshold`: Minimum results before fallback (default: 3)

- **API Documentation**
  - `docs/providers/OPENALEX_API.md` - OpenAlex API reference (265 lines)
  - `docs/providers/SEMANTIC_SCHOLAR_API.md` - Semantic Scholar API reference (272 lines)

### Technical Details

- **Architecture**: Internal sources module, MCP tool API unchanged
- **Dependencies**: Zero new dependencies (urllib only)
- **Rate Limiting**: Built-in rate limiters for both APIs
- **Normalization**: Both sources output PubMed-compatible format

---

## [0.1.14] - 2025-12-14

### 🧹 Code Quality Release

Comprehensive code quality improvements via ruff static analysis.

### Fixed

- **17 code issues** identified and fixed by ruff linter:
  - Removed unused imports (F401)
  - Fixed f-strings without placeholders (F541)
  - Fixed multiple statements on one line (E701) in `discovery.py`
  - Added proper `@pytest.mark.asyncio` decorator to `test_client.py`
  - Marked integration test with `@pytest.mark.skip`

### Changed

- Added `# noqa: F401` for intentional re-export in `tools/__init__.py`

### Technical Details

- **Test Coverage**: 407 tests passing, 4 skipped, 85% coverage
- **Linter Status**: All checks passed (0 errors)
- **Python**: Requires 3.11+

---

## [0.1.13] - 2025-12-14

### Changed
- **License: MIT → Apache 2.0** - Unified license with zotero-keeper ecosystem
  - All upstream dependencies are Apache 2.0 compatible:
    - biopython (Biopython License / BSD-like)
    - requests (Apache 2.0)
    - pylatexenc (MIT)
    - mcp (MIT)
  - Updated `LICENSE` file with full Apache 2.0 text
  - Updated `pyproject.toml` license field and classifier

### Architecture Review
- **DDD Structure Verified** - No refactoring needed
  - Application Layer: `mcp/tools/` (14 tools across 6 modules)
  - Infrastructure Layer: `entrez/`, `exports/`
  - Clean separation of concerns maintained
  - Mixin pattern for Entrez API (`LiteratureSearcher` inherits 6 mixins)

---

## [0.1.12] - 2025-12-14

### Added
- **Citation Tree Tools** - Build visual citation networks from any article
  - `build_citation_tree(pmid, depth, direction, output_format)` - Main tree builder
  - `suggest_citation_tree(pmid)` - Lightweight suggestion after fetching article
  - **6 Output Formats** supported:
    | Format | Library | Use Case |
    |--------|---------|----------|
    | `cytoscape` | Cytoscape.js | Academic research, bioinformatics |
    | `g6` | AntV G6 | Modern web apps, large graphs |
    | `d3` | D3.js | Flexible viz, Observable notebooks |
    | `vis` | vis-network | Quick prototypes |
    | `graphml` | GraphML XML | Gephi, VOSviewer, yEd, Pajek |
    | `mermaid` | Mermaid.js | ⭐ VS Code Markdown preview |
  - **Features**:
    - BFS traversal with configurable depth (1-3 levels)
    - Direction control: forward (citing), backward (references), or both
    - Max 100 nodes safety limit
    - Color-coded nodes: root (red), citing (cyan), reference (green)

- **Documentation Restructure**
  - New [ARCHITECTURE.md](ARCHITECTURE.md) - DDD design, data flows, ADRs
  - Simplified README.md HTTPS section with links to detailed docs
  - Added Citation Discovery Guide with tool comparison table
  - Decision tree for choosing the right citation tool

---

## [0.1.11] - 2025-12-12

### Changed
- **Python 3.11+ Modern Syntax** - Full adoption of Python 3.11 typing features
  - `Self` type from `typing` (PEP 673) for `from_dict()` classmethod
  - Union syntax: `X | None` instead of `Optional[X]` (PEP 604)
  - Built-in generics: `list[str]` instead of `List[str]` (PEP 585)
  - Cleaner, more readable type annotations throughout `client.py`

### Added
- **GitHub Actions CI/CD** - Auto-publish to PyPI on tag push
  - `.github/workflows/publish.yml` triggered by `v*` tags
  - Uses `pypa/gh-action-pypi-publish` with trusted publishing

---

## [0.1.10] - 2025-12-12

### Added
- **Author Affiliations** - `authors_full` now includes `affiliations` list
  - Extracts from PubMed `AffiliationInfo` elements
  - Example: `{"last_name": "Smith", "fore_name": "John", "affiliations": ["Harvard Medical School..."]}`
  - Enables downstream tools (zotero-keeper) to store institutional information

### Changed
- `_extract_authors()` now parses `AffiliationInfo` for each author
- Affiliations only included when available (backward compatible)
- **Python version requirement**: `>=3.10` → `>=3.11` (align with zotero-keeper and MCP ecosystem)

---

## [0.1.9] - 2025-12-12

### Added
- `PubMedClient.fetch_details()` - New method that returns dicts directly
  - Alias for `fetch_by_pmids_raw()` for better API consistency
  - Recommended for integrations needing dict format (e.g., zotero-keeper)
  - `fetch_by_pmids()` still returns `SearchResult` objects for type safety

### Fixed
- API consistency: Added `fetch_details()` as alias for `fetch_by_pmids_raw()`
- Integration compatibility with zotero-keeper MCP

---

## [0.1.8] - 2025-12-09

### Changed - Test Coverage Milestone 🎯

- **Test Coverage: 34% → 90%** - Major quality improvement
  - Added 360 new tests (51 → 411 total)
  - All 411 tests passing
  - Comprehensive mocking for NCBI APIs

- **Module Coverage Improvements**:
  | Module | Before | After |
  |--------|--------|-------|
  | `session_tools.py` | 64% | **100%** |
  | `client.py` | 77% | **97%** |
  | `pico.py` | - | **96%** |
  | `merge.py` | - | **95%** |
  | `links.py` | - | **96%** |
  | `pdf.py` | - | **95%** |
  | `session.py` | 76% | **94%** |
  | `formats.py` | 8% | **93%** |
  | `citation.py` | - | **91%** |
  | `icite.py` | - | **90%** |

- **New Test Files** (17 comprehensive test modules):
  - `test_90_percent.py` - Final push tests
  - `test_reach_90.py` - PubMedClient wrapper tests
  - `test_comprehensive_coverage.py` - Server, exports, session
  - `test_final_coverage.py` - Search mixins, strategy
  - `test_discovery_tools.py` - Citation discovery
  - `test_entrez_modules.py` - Base Entrez functionality
  - `test_exports.py` - All export formats
  - And 10 more targeted test files

### Fixed

- Fixed test assertions to match actual API return structures
- Fixed session manager method signatures
- Fixed SearchResult dataclass field requirements
- Proper mocking for all NCBI Entrez API calls

---

## [0.1.7] - 2025-12-08

### Added - NIH iCite Citation Metrics Integration

- **`get_citation_metrics` MCP Tool** - Get field-normalized citation data
  - Uses NIH iCite API (official, no API key required)
  - Returns citation metrics for any PMID(s)
  - Supports "last" keyword to analyze previous search results

- **Citation Metrics Available**:
  | Metric | Description |
  |--------|-------------|
  | `citation_count` | Total citations |
  | `relative_citation_ratio` (RCR) | Field-normalized (1.0 = average) |
  | `nih_percentile` | Percentile ranking (0-100) |
  | `citations_per_year` | Citation velocity |
  | `apt` | Approximate Potential to Translate (clinical relevance) |

- **Sorting & Filtering**:
  - Sort by any metric: `sort_by="relative_citation_ratio"`
  - Filter by thresholds: `min_citations=10`, `min_rcr=1.0`, `min_percentile=50`

- **New Module**: `src/pubmed_search/entrez/icite.py`
  - `ICiteMixin` class with methods:
    - `get_citation_metrics()` - Fetch metrics from iCite
    - `enrich_with_citations()` - Add metrics to article list
    - `sort_by_citations()` - Sort by any metric
    - `filter_by_citations()` - Filter by thresholds

### Example Usage

```
# Get citation metrics for specific PMIDs
get_citation_metrics(pmids="28968381,28324054")

# Analyze last search results, sorted by impact
get_citation_metrics(pmids="last", sort_by="relative_citation_ratio")

# Filter to high-impact articles only
get_citation_metrics(pmids="last", min_rcr=1.5, min_percentile=75)
```

---

## [0.1.6] - 2025-12-08

### Added - Citation Network: Get Article References

- **`get_article_references` MCP Tool** - Get the bibliography of any article
  - Uses PubMed ELink API (`pubmed_pubmed_refs`)
  - Returns papers THIS article cites (backward in time)
  - Complements existing `find_citing_articles` (forward in time)
  - Usage: Agent extracts PMID from user query/upload, then calls this tool

### Citation Network Tools (Complete Set)

| Tool | Direction | Description |
|------|-----------|-------------|
| `find_related_articles` | Similar | PubMed's similarity algorithm |
| `find_citing_articles` | Forward | Papers that cite this article |
| `get_article_references` | Backward | This article's bibliography |

---

## [0.1.5] - 2025-12-08

### Added - HTTPS Deployment (Enterprise Security)

- **Nginx Reverse Proxy** (`nginx/nginx.conf`)
  - TLS 1.2/1.3 termination with SSL certificates
  - Rate limiting (30 req/s)
  - Security headers (XSS, CSRF protection)
  - SSE optimization (24h timeout, no buffering)

- **Docker HTTPS Deployment** (`docker-compose.https.yml`)
  - Nginx + MCP service orchestration
  - Internal network isolation
  - Health checks

- **SSL Certificate Scripts**
  - `scripts/generate-ssl-certs.sh` - Generate self-signed certs for development
  - `scripts/start-https-docker.sh` - Docker HTTPS management (up/down/logs/restart)
  - `scripts/start-https-local.sh` - Local HTTPS via Uvicorn SSL

- **HTTPS Endpoints**
  - `https://localhost/` - MCP root
  - `https://localhost/sse` - SSE connection
  - `https://localhost/health` - Health check
  - `https://localhost/exports` - Export files

### Changed
- Updated DEPLOYMENT.md with comprehensive HTTPS deployment guide
- Added HTTPS section to README.md

---

## [0.1.4] - 2025-12-08

### Added - Query Analysis Integration
- **PubMed Query Interpretation** in `generate_search_queries()`
  - `estimated_count`: How many results PubMed would return for each suggested query
  - `pubmed_translation`: How PubMed actually interprets the query (vs Agent's understanding)
  - Helps Agent understand the gap between intended query and PubMed's actual search

---

## [0.1.3] - 2025-12-08

### Added - Enhanced Export Formats

- **Reference Manager Compatibility**
  - RIS format: EndNote, Zotero, Mendeley compatible
  - BibTeX format: LaTeX-ready with special character handling
  - CSV format: Excel-friendly with comprehensive metadata

- **New Export Fields**
  - ISSN (journal identifier)
  - Language (publication language)
  - Publication Type (Review, Clinical Trial, etc.)
  - First Author (for quick citation reference)
  - Author Count (collaboration indicator)
  - Publication Date (formatted)
  - DOI URL and PMC URL direct links

- **pylatexenc Integration**
  - Professional Unicode → LaTeX conversion
  - Handles Nordic characters (ø, æ, å), umlauts (ü, ö, ä)
  - Proper escaping for BibTeX special characters

### Changed
- RIS author format: `"Last, First Middle"` (was `"First Last"`)
- BibTeX author format: `{Last, First}` with LaTeX character conversion
- CSV headers: Standardized for reference manager import

### Fixed
- HTML tags in abstracts (`<sup>`, `<sub>`) now converted to plain text
- Special characters in author names properly escaped in BibTeX

---

## [0.1.2] - 2025-12-08

### Added - Export System
- **Export Tools**
  - `prepare_export` - Export citations in RIS, BibTeX, CSV, MEDLINE, JSON formats
  - `get_article_fulltext_links` - Get PMC/DOI links for article full text
  - `analyze_fulltext_access` - Analyze open access availability for article sets

- **HTTP Download Endpoints**
  - `/exports` - List all available export files
  - `/download/{filename}` - Direct file download (bypass agent, save tokens)
  - Large exports (>20 articles) auto-saved to /tmp/pubmed_exports/

- **Smart Hints**
  - Journal name disambiguation (anesthesiology = journal "Anesthesiology"?)
  - Detects 20+ common journals that may be confused with topics

### Changed
- Rate limiting for NCBI API compliance (0.34s without key, 0.1s with key)
- SERVER_INSTRUCTIONS improved with search workflow guidance

### Fixed
- Test isolation: Entrez.api_key cleanup between tests

---

## [0.1.1] - 2025-12-08

### Added
- Cache lookup before API calls - repeated searches return cached results
- `force_refresh` parameter for `search_literature` to bypass cache
- `find_cached_search()` method in SessionManager

### Changed
- Search results now show "(cached results)" when returned from cache
- Queries with filters (date, article_type) are not cached to ensure fresh results

---

## [0.1.0] - 2024-12-05

### Added

#### MCP Tools (8 tools)
- **Discovery Tools**
  - `search_literature` - PubMed literature search with date/type filters
  - `find_related_articles` - Find similar articles by PMID
  - `find_citing_articles` - Find articles citing a PMID
  - `fetch_article_details` - Get complete article metadata

- **Strategy Tools**
  - `generate_search_queries` - Generate multi-angle search queries with ESpell + MeSH
  - `expand_search_queries` - Expand queries with synonyms and related concepts

- **PICO Tools**
  - `parse_pico` - Parse clinical questions into P/I/C/O structure

- **Merge Tools**
  - `merge_search_results` - Deduplicate and merge results from multiple searches

#### Core Features
- MeSH vocabulary integration (mesh_lookup)
- Spelling correction via NCBI ESpell API
- Batch article fetching
- Citation network exploration (elink)
- Session management with automatic caching
- DDD (Domain-Driven Design) architecture

#### Infrastructure
- MCP server (stdio transport)
- HTTP/SSE remote server support
- Docker deployment support
- Submodule-ready design

### Architecture
- Modular tool organization: `discovery.py`, `strategy.py`, `pico.py`, `merge.py`
- Centralized session management (`session.py`)
- Entrez API abstraction layer (`entrez/`)

---

## [0.0.1] - 2024-12-01

### Added
- Initial project setup
- Basic PubMed search functionality
- MCP server prototype

---

## Links

- [GitHub Repository](https://github.com/u9401066/pubmed-search-mcp)
- [PyPI Package](https://pypi.org/project/pubmed-search-mcp/)
- [Smithery](https://smithery.ai/server/pubmed-search-mcp)

[Unreleased]: https://github.com/u9401066/pubmed-search-mcp/compare/v0.18.0...HEAD
[0.18.0]: https://github.com/u9401066/pubmed-search-mcp/compare/v0.17.0...v0.18.0
[0.17.0]: https://github.com/u9401066/pubmed-search-mcp/compare/v0.16.0...v0.17.0
[0.16.0]: https://github.com/u9401066/pubmed-search-mcp/compare/v0.15.0...v0.16.0
[0.15.0]: https://github.com/u9401066/pubmed-search-mcp/compare/v0.14.0...v0.15.0
[0.14.0]: https://github.com/u9401066/pubmed-search-mcp/compare/v0.13.0...v0.14.0
[0.13.0]: https://github.com/u9401066/pubmed-search-mcp/compare/v0.12.0...v0.13.0
[0.12.0]: https://github.com/u9401066/pubmed-search-mcp/compare/v0.11.0...v0.12.0
[0.11.0]: https://github.com/u9401066/pubmed-search-mcp/compare/v0.10.0...v0.11.0
[0.10.0]: https://github.com/u9401066/pubmed-search-mcp/compare/v0.9.0...v0.10.0
[0.9.0]: https://github.com/u9401066/pubmed-search-mcp/compare/v0.8.0...v0.9.0
[0.8.0]: https://github.com/u9401066/pubmed-search-mcp/compare/v0.7.7...v0.8.0
[0.7.7]: https://github.com/u9401066/pubmed-search-mcp/compare/v0.7.6...v0.7.7
[0.7.6]: https://github.com/u9401066/pubmed-search-mcp/compare/v0.7.5...v0.7.6
[0.7.5]: https://github.com/u9401066/pubmed-search-mcp/compare/v0.7.4...v0.7.5
[0.7.4]: https://github.com/u9401066/pubmed-search-mcp/compare/v0.7.3...v0.7.4
[0.7.3]: https://github.com/u9401066/pubmed-search-mcp/compare/v0.7.2...v0.7.3
[0.7.2]: https://github.com/u9401066/pubmed-search-mcp/compare/v0.7.1...v0.7.2
[0.7.1]: https://github.com/u9401066/pubmed-search-mcp/compare/v0.7.0...v0.7.1
[0.7.0]: https://github.com/u9401066/pubmed-search-mcp/compare/v0.6.3...v0.7.0
[0.6.3]: https://github.com/u9401066/pubmed-search-mcp/compare/v0.6.2...v0.6.3
[0.6.2]: https://github.com/u9401066/pubmed-search-mcp/compare/v0.6.1...v0.6.2
[0.6.1]: https://github.com/u9401066/pubmed-search-mcp/compare/v0.6.0...v0.6.1
[0.6.0]: https://github.com/u9401066/pubmed-search-mcp/tree/v0.6.0
[0.5.11]: https://github.com/u9401066/pubmed-search-mcp/releases/tag/v0.5.11
[0.5.10]: https://github.com/u9401066/pubmed-search-mcp/releases/tag/v0.5.10
[0.5.9]: https://github.com/u9401066/pubmed-search-mcp/releases/tag/v0.5.9
[0.5.0]: https://github.com/u9401066/pubmed-search-mcp/releases/tag/v0.5.0
[0.4.6]: https://github.com/u9401066/pubmed-search-mcp/releases/tag/v0.4.6
[0.4.5]: https://github.com/u9401066/pubmed-search-mcp/releases/tag/v0.4.5
[0.1.0]: https://github.com/u9401066/pubmed-search-mcp/releases/tag/v0.1.0
[0.0.1]: https://github.com/u9401066/pubmed-search-mcp/releases/tag/v0.0.1
