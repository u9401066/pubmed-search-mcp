"""The command line of ``pubmed-search``: subcommands, options and help. Imports nothing heavy."""

from __future__ import annotations

import argparse
from pathlib import Path

DEFAULT_PAGE = 50
DEFAULT_FIELDS = ("pmid", "year", "journal", "type", "integrity", "citations", "title")
FIELDS = (
    *DEFAULT_FIELDS,
    "abstract",
    "doi",
    "pmcid",
    "authors",
    "pubtypes",
    "mesh",
    "keywords",
    "volume",
    "issue",
    "pages",
    "epub_year",
    "crdt",
    "edat",
    "notice_pmid",
    "marks",
    "notices",
    "notice_dates",
    "rcr",
    "language",
    "registry",
)
#: Columns a command adds, whatever --fields names: how a record is tied to the articles asked about.
RELATION_FIELDS = {
    "citing": ("cites",),
    "refs": ("cited_by",),
    "similar": ("similar_to",),
    "shared": ("cited_in_set", "cited_by", "co_published", "versions", "merged_on", "near_identical"),
    "expand": ("score", "links", "cites", "cited_by", "similar_to", "linked_to"),
}

#: Columns a command knows beside FIELDS, printed when asked for.
OPTIONAL_FIELDS = {"citing": ("listed_by",), "refs": ("listed_by",)}

REFERENCE_DEFAULT_FIELDS = ("n", "verdict", "pmid", "wrong_fields", "detail", "reference")
REFERENCE_FIELDS = (*REFERENCE_DEFAULT_FIELDS, "corrections", "differences", "notices", "record")
_DESCRIPTION = """\
PubMed from the shell: data on stdout, one record per line; one line on stderr
says how complete it is and what was run.

  search QUERY        run a PubMed query as written (--all for every record, --file for many)
  count QUERY...      hits per query, its translation, terms PubMed did not find
  fetch ID...         records by PMID, PMCID or DOI
  citing | refs | similar ID...   citing articles, references, similar articles
  shared ID...        references several papers have in common
  expand              records tied to several papers in either direction; --min-links 2: to two or more
  fulltext ID...      open-access full text; --toc, --section, --table, --grep
  trials              ClinicalTrials.gov by field or NCT number; --papers for their papers
  mesh TERM...        the MeSH heading of a term, its entry terms and neighbours
  check-refs FILE     check a reference list against PubMed
  check-quotes FILE   check quotes against the titles and abstracts they cite
  fields              what each column of a record means

ID is an identifier, a file, or - for stdin; any output with a pmid column can
be the input of the next command. Every record has its study type, retraction
status and citations. TSV with a header by default, --format jsonl for programs.

  pubmed-search search 'remimazolam AND delirium' --all --type rct,meta -o hits.tsv
  cut -f1 hits.tsv | pubmed-search fetch - --fields pmid,title,abstract --format jsonl

exit: 0 complete  1 a check found problems  2 wrong arguments  3 incomplete
"""

_FIELDS_HELP = (
    "columns: a,b,c; +a,b adds to the default ones; all. `pubmed-search fields` explains each. Known: "
    + " ".join(FIELDS)
)


def _fields_option(parser: argparse.ArgumentParser, command: str = "") -> None:
    added = RELATION_FIELDS.get(command)
    always = f". Always added: {' '.join(added)}" if added else ""
    if command in OPTIONAL_FIELDS:
        always += ". Also known: listed_by, the sources that list the link (pubmed, icite)"
    parser.add_argument("--fields", metavar="LIST", help=_FIELDS_HELP + always)


def _positive(text: str) -> int:
    value = int(text)
    if value < 1:
        raise ValueError
    return value


def _year(text: str) -> int:
    value = int(text)
    if not 1700 <= value <= 2100:
        raise ValueError
    return value


# argparse names the type in its message: "invalid year value: '20x'".
_positive.__name__ = "count"
_year.__name__ = "year"


def _command(
    commands: argparse._SubParsersAction[argparse.ArgumentParser], name: str, text: str, epilog: str = ""
) -> argparse.ArgumentParser:
    return commands.add_parser(
        name,
        help=text,
        description=text,
        epilog=epilog,
        formatter_class=argparse.RawDescriptionHelpFormatter,
        allow_abbrev=False,
    )


def _output_options(
    parser: argparse.ArgumentParser,
    formats: tuple[str, ...] = ("tsv", "jsonl"),
    out: str = "write the data there and print a summary",
) -> None:
    parser.add_argument("--format", choices=formats, default=formats[0], help=f"default {formats[0]}")
    parser.add_argument("-o", "--out", type=Path, metavar="FILE", help=out)
    parser.add_argument(
        "-q",
        "--quiet",
        action="store_true",
        help="no column names on stdout, no summary, and no closing line when every record found is written; "
        "problems are still named",
    )


def _record_options(parser: argparse.ArgumentParser, limit: str, command: str) -> None:
    parser.add_argument("-n", "--limit", type=_positive, metavar="N", help=limit)
    _fields_option(parser, command)
    _output_options(parser)


def _filter_options(parser: argparse.ArgumentParser, sort: tuple[str, ...]) -> None:
    parser.add_argument(
        "--type",
        action="append",
        metavar="TYPE",
        help="PubMed's own tag: rct, trial, meta, systematic review, review, guideline or any publication type; "
        "a,b for either. A type includes the narrower ones of PubMed, as [pt] does: rct has Equivalence Trial, meta "
        "Network Meta-Analysis, trial every phase, Pragmatic Clinical Trial and rct, review meta and systematic review. "
        "How many state the type without its tag, as new records do, is said on stderr",
    )
    parser.add_argument(
        "--untagged",
        action="store_true",
        help="with --type rct, trial, meta or systematic review: also records that state it in title or abstract; "
        "their type is the one stated, with ?",
    )
    _year_options(parser)
    date = "" if "relevance" in sort else "; date is newest PMID first"
    parser.add_argument("--sort", choices=sort, default=sort[0], help=f"default {sort[0]}{date}")


def _grep_option(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--grep",
        metavar="REGEX",
        help="only records with a match in the title, a section of the abstract (all of it without sections), or one "
        "MeSH heading, publication type or keyword; column match has the text around it. A pattern with a capital letter is case-sensitive. How many were left out is said on stderr",
    )


def _year_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--since", type=_year, metavar="YEAR", help="published in or after, in print or online")
    parser.add_argument("--until", type=_year, metavar="YEAR", help="published in or before, in print or online")


def _mesh_options(commands: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    mesh = _command(
        commands,
        "mesh",
        "The MeSH heading of each term, or the headings that come close.",
        "match is heading, entry_term, partial, ambiguous or none. Only an exact one gives a heading; PubMed finds\n"
        "nothing for an entry term with [Mesh], so use the clause in column search. matched_term is the spelling MeSH\n"
        "has: the one given, else the one without diacritics and with Greek letters spelled out, else another plural,\n"
        "hyphen or punctuation. candidates of a partial match hold the words of the term, or are the headings of a\n"
        "part of it: choose, do not assume.\n"
        "broader and narrower are one step up and down the tree; [Mesh] includes everything below a heading.\n"
        "kind supplementary_concept (mostly substances) and publication_type have fields of their own in PubMed.\n"
        "The installed NLM vocabulary answers when there is one, NCBI's MeSH database otherwise; stderr says which.\n"
        "The installed one has no year_introduced, which is then empty.\n\n"
        "  pubmed-search mesh 'Clostridioides difficile Infections' 'heart attack'",
    )
    mesh.add_argument("terms", nargs="*", metavar="TERM", help="a term, with or without quotes and [Mesh]")
    mesh.add_argument("--file", metavar="FILE", help="one term per line, or - for stdin")
    mesh.add_argument(
        "--candidates", type=_positive, default=10, metavar="N", help="most candidates named per term (default 10)"
    )
    _output_options(mesh)


def build_parser(version: str) -> argparse.ArgumentParser:
    # These modules use the helpers above.
    from .link_options import add_link_options
    from .trial_options import add_trial_options

    parser = argparse.ArgumentParser(
        prog="pubmed-search",
        usage="pubmed-search COMMAND ...   (pubmed-search COMMAND -h for its options)",
        description=_DESCRIPTION,
        formatter_class=argparse.RawDescriptionHelpFormatter,
        allow_abbrev=False,
        add_help=False,
    )
    parser.add_argument("-h", "--help", action="help", help=argparse.SUPPRESS)
    parser.add_argument("--version", action="version", version=f"%(prog)s {version}", help=argparse.SUPPRESS)
    commands = parser.add_subparsers(
        prog="pubmed-search", dest="command", metavar="COMMAND", required=True, help=argparse.SUPPRESS
    )

    search = _command(
        commands,
        "search",
        "Run a PubMed query exactly as written; one line per record.",
        "--file runs one query per line (`name: query` and #name as in count) and gives one row per query and\n"
        "record: column query has the name or text of the line, hits its number of records. A line that finds\n"
        "nothing, or nothing that the filters keep, has a row without pmid. One word and a colon are a name also\n"
        "in a title: number it, `3: TITLE`. Known citations or titles go to check-refs, not here.\n"
        "A query without hits is taken apart: stderr has the hits of each part.\n"
        "--all reads sets above ESearch's 9,999 records in PMID ranges, up to 100,000 records.\n\n"
        "  pubmed-search search 'remimazolam[tiab] AND delirium[mh]' --all --grep 'non-?inferior'\n"
        "  pubmed-search search --file topics.txt -n 5 --fields pmid,title",
    )
    search.add_argument("query", nargs="?", metavar="QUERY")
    search.add_argument("--file", metavar="FILE", help="one query per line, or - for stdin; instead of QUERY")
    group = search.add_mutually_exclusive_group()
    group.add_argument("--all", action="store_true", help="every record")
    group.add_argument(
        "-n", "--limit", type=_positive, metavar="N", help=f"records written per query (default {DEFAULT_PAGE})"
    )
    _filter_options(search, ("relevance", "date", "citations"))
    search.add_argument(
        "--date",
        choices=("any", "issue"),
        default="any",
        help="what --since and --until are about: any is PubMed's [dp], in print or online; issue is column year",
    )
    _grep_option(search)
    _fields_option(search)
    _output_options(search)

    count = _command(
        commands,
        "count",
        "Count the hits of each query and show how PubMed read it.",
        "A strategy file has one query per line, `name: query`; a later line may use #name.\n"
        "Lines without a name are numbered, and `# ` starts a comment:\n\n"
        "  drug: remimazolam[tiab] OR CNS7056[tiab]\n"
        "  final: #drug AND delirium[tiab]\n\n"
        "not_found lists the terms PubMed dropped or could not find; for a MeSH heading that does not\n"
        "exist stderr names the right one, or those that come close (see mesh). --fields line,count leaves the\n"
        "query and its translation out.\n\n"
        "  pubmed-search count --file strategy.txt --seeds known.txt --compare mesh words",
    )
    count.add_argument("queries", nargs="*", metavar="QUERY")
    count.add_argument("--file", metavar="FILE", help="a strategy file, or - for stdin")
    count.add_argument(
        "--seeds",
        action="append",
        metavar="IDS",
        help="records every line should find, as a,b,c, a file or -; shows those it misses, and the fewest lines "
        "that together find them all",
    )
    count.add_argument(
        "--compare",
        nargs=2,
        metavar="NAME",
        help="also count what two lines share and what each has alone: A AND B, A NOT B, B NOT A",
    )
    count.add_argument(
        "--fields",
        metavar="LIST",
        help="columns: line, count, not_found, query, translation; with --seeds also seeds_found, seeds_missed",
    )
    _output_options(count)

    fetch = _command(commands, "fetch", "Records by PMID, PMCID or DOI, in the order given.")
    fetch.add_argument("ids", nargs="+", metavar="ID", help="an identifier, a file, or - for stdin")
    _grep_option(fetch)
    _fields_option(fetch)
    _output_options(fetch)

    for name, text in (
        ("citing", "Articles that cite the given ones (PubMed and NIH iCite), newest first."),
        ("refs", "References of the given articles (PubMed and NIH iCite) that have a PMID."),
        ("similar", "Articles PubMed computes as similar, most similar first."),
    ):
        column = RELATION_FIELDS[name][0]
        several = f"Several articles give the union; column {column} names those a record is tied to."
        both = "\nBoth directions at once, or only records linked to K of them: expand --min-links K --no-similar."
        link = _command(commands, name, text, several + ("" if name == "similar" else both))
        link.add_argument("ids", nargs="+", metavar="ID", help="an identifier, a file, or - for stdin")
        _filter_options(link, ("listed", "date", "citations"))
        link.add_argument(
            "--match", metavar="QUERY", help="only those a PubMed query also finds, such as 'delirium[mesh]'"
        )
        link.add_argument("--all", action="store_true", help="every record, which is the default")
        _record_options(link, "records written (default: all)", name)

    add_link_options(commands)

    fulltext = _command(
        commands,
        "fulltext",
        "Full text of open-access articles as plain Markdown, never shortened.",
        "Abstract, body, tables, figure and supplement legends, back matter and the reference list. Figures are\n"
        "given as the address of the image; supplementary files are not read. An article without readable text\n"
        "gives its abstract, marked ABSTRACT ONLY. Several articles are printed as they are read, each\n"
        "under its heading. Row 1 of a table is its first heading row, in --grep and in --table --format tsv.\n"
        "TSV prints the cells of one table; for 1,3 or all each line starts with the label of its table.\n"
        "An article nobody hands out is refused after about 15 s, with the reasons, what was not waited for and\n"
        "the links; a copy that a source lists as open, or a file that is arriving, may take up to 60 s.\n"
        "In heading rows \u2190 marks a column covered by the heading to its left; data that spans is repeated.",
    )
    fulltext.add_argument("ids", nargs="+", metavar="ID", help="one or more identifiers, a file, or - for stdin")
    part = fulltext.add_mutually_exclusive_group()
    part.add_argument("--toc", action="store_true", help="the sections and tables with their sizes")
    part.add_argument(
        "--table",
        action="append",
        metavar="N",
        help="tables by number or label: 2, or 1,3,S1, or all, in one read of the article; repeatable",
    )
    part.add_argument(
        "--grep",
        metavar="REGEX",
        help="matching sentences and table rows with their place; a pattern with a capital letter is case-sensitive; "
        "hits in the reference list are only counted, unless --section references asks for them",
    )
    fulltext.add_argument(
        "--section",
        action="append",
        metavar="NAME",
        help="a heading from --toc, or methods, results ...; repeatable; with --toc: the parts of that section and their sizes",
    )
    _output_options(
        fulltext,
        ("text", "tsv", "jsonl"),
        "write the data there and print a summary; a directory: one file per article",
    )

    add_trial_options(commands)
    _mesh_options(commands)

    check = _command(
        commands,
        "check-refs",
        "Check a reference list against PubMed; one line per reference. Entries are one per line, numbered\n"
        "(1. or 1) or (1) or [1], which may wrap), or separated by blank lines with their continuation lines indented.\n"
        "Vancouver, AMA, APA, Harvard, MLA, Chicago, Nature, Elsevier and similar styles are read.",
        "OK every field that could be compared matches; not checked names the rest. A title may be cited in\n"
        "English or in the language of the paper\n"
        "FIX a field is wrong: cited -> PubMed; authors: a cited co-author is not on the record | RETRACTED, CONCERN\n"
        "Only surnames decide about co-authors; initials that fit nobody of that name are mentioned in detail\n"
        "CORRECTED matches, and has an erratum | UNSURE PubMed cannot confirm the match, or\n"
        "the text could not be read well enough to call it not found, or it seems to hold two references\n"
        "Words behind the pages that are no known addition are quoted in detail as not read\n"
        "wrong_fields names the fields that differ, also of a RETRACTED or CONCERN one. It is empty for UNSURE,\n"
        "which does not mean that the fields are right: detail says what differs.\n"
        "NOT_FOUND no PubMed record, which is no proof of fabrication: detail names what was searched by, the closest\n"
        "records and what Crossref has | NOT_CHECKED a source or this program failed\n"
        "Exit 1 unless every line is OK or CORRECTED. Whether a work supports a claim is not checked.\n"
        "The table shows how each reference starts; --fields +reference prints it whole.\n"
        "--format jsonl adds corrections and notices as lists, and record: what PubMed has, with its DOI. For\n"
        "UNSURE, where record may be another paper, what differs is in differences instead of corrections.\n"
        "A reference that is not found takes 5 to 10 seconds, a right one far less than one.",
    )
    check.add_argument("file", metavar="FILE", help="a text file, or - for stdin")
    check.add_argument(
        "--fields",
        metavar="LIST",
        help=f"columns: a,b,c; +a,b adds to the default ones; all. Known: {' '.join(REFERENCE_FIELDS)}",
    )
    _output_options(check)

    quotes = _command(
        commands,
        "check-quotes",
        "Check that quotes stand verbatim in the PubMed title or abstract of the record they cite.\n"
        "One quote per line: PMID, a tab, the quote. It does not find where a quote comes from: without a PMID,\n"
        "search a few words that stand together in it first: pubmed-search search '\"four words of it\"[tiab:~0]'",
        "OK | FAIL not verbatim there | NOT_FOUND no such record | RETRACTED and other notices about the record\n"
        "Super- and subscripts match in any spelling: CD8+, CD8(+), CD8^+ or Unicode; 10^5, 10(5). A changed number fails,\n"
        "also 105 for 10^5: the reason names it. Case, spacing and dashes do not count. FAIL shows the closest passage.\n"
        "Exit 1 unless every line is OK. The full text is not searched: use fulltext --grep.",
    )
    quotes.add_argument("file", metavar="FILE", help="a text file, or - for stdin")
    _output_options(quotes)

    fields = _command(commands, "fields", "What each column of --fields means, and which are written by default.")
    _output_options(fields)
    return parser


__all__ = [
    "DEFAULT_FIELDS",
    "DEFAULT_PAGE",
    "FIELDS",
    "OPTIONAL_FIELDS",
    "REFERENCE_DEFAULT_FIELDS",
    "REFERENCE_FIELDS",
    "RELATION_FIELDS",
    "build_parser",
]
