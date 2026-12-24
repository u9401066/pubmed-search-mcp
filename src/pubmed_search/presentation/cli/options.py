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
    "notice_pmid",
    "rcr",
    "language",
    "registry",
)
#: Columns a command adds, whatever --fields names: how a record is tied to the articles asked about.
RELATION_FIELDS = {
    "citing": ("cites",),
    "refs": ("cited_by",),
    "similar": ("similar_to",),
    "shared": ("cited_in_set", "cited_by", "co_published"),
    "expand": ("score", "cites", "cited_by", "similar_to"),
}

_DESCRIPTION = """\
PubMed from the shell: data on stdout, one record per line; one line on stderr
says how complete it is and what was run.

  search QUERY        run a PubMed query as written (--all for every record)
  count QUERY...      hits per query, its translation, terms PubMed did not find
  fetch ID...         records by PMID, PMCID or DOI
  citing | refs | similar ID...   citing articles, references, similar articles
  shared ID...        references several papers have in common
  expand              what included studies are tied to and nobody screened
  fulltext ID...      open-access full text; --toc, --section, --table, --grep
  check-refs FILE     check a reference list against PubMed
  check-quotes FILE   check quotes against the titles and abstracts they cite

ID is an identifier, a file, or - for stdin; any output with a pmid column can
be the input of the next command. Every record has its study type, retraction
status and citations. TSV with a header by default, --format jsonl for programs.

  pubmed-search search 'remimazolam AND delirium' --all --type rct,meta -o hits.tsv
  cut -f1 hits.tsv | pubmed-search fetch - --fields pmid,title,abstract --format jsonl

exit: 0 complete  1 a check found problems  2 wrong arguments  3 incomplete
"""

_FIELDS_HELP = (
    "columns: a,b,c; +a,b adds to the default ones; all. Known: "
    + " ".join(FIELDS)
    + ". registry: trial registration and other databank numbers PubMed lists. type: ? means read from title or abstract; "
    "empty (null in jsonl) means no type known"
)


def _fields_option(parser: argparse.ArgumentParser, command: str = "") -> None:
    added = RELATION_FIELDS.get(command)
    always = f". Always added: {' '.join(added)}" if added else ""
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


def _output_options(parser: argparse.ArgumentParser, formats: tuple[str, ...] = ("tsv", "jsonl")) -> None:
    parser.add_argument("--format", choices=formats, default=formats[0], help=f"default {formats[0]}")
    parser.add_argument("-o", "--out", type=Path, metavar="FILE", help="write the data there and print a summary")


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
        "a,b for either. New records have no tag yet and some have only another; how many state the type without "
        "its tag is said on stderr",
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


def _year_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--since", type=_year, metavar="YEAR", help="published in or after, in print or online")
    parser.add_argument("--until", type=_year, metavar="YEAR", help="published in or before, in print or online")


def build_parser(version: str) -> argparse.ArgumentParser:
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
        "--all reads sets above ESearch's 9,999 records in PMID ranges, up to 100,000 records.",
    )
    search.add_argument("query", metavar="QUERY")
    group = search.add_mutually_exclusive_group()
    group.add_argument("--all", action="store_true", help="every record")
    group.add_argument("-n", "--limit", type=_positive, metavar="N", help=f"records written (default {DEFAULT_PAGE})")
    _filter_options(search, ("relevance", "date", "citations"))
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
        "not_found lists the terms PubMed dropped or could not find.",
    )
    count.add_argument("queries", nargs="*", metavar="QUERY")
    count.add_argument("--file", metavar="FILE", help="a strategy file, or - for stdin")
    count.add_argument(
        "--seeds",
        action="append",
        metavar="IDS",
        help="records every line should find, as a,b,c, a file or -; shows those it misses",
    )
    _output_options(count)

    fetch = _command(commands, "fetch", "Records by PMID, PMCID or DOI, in the order given.")
    fetch.add_argument("ids", nargs="+", metavar="ID", help="an identifier, a file, or - for stdin")
    _fields_option(fetch)
    _output_options(fetch)

    for name, text in (
        ("citing", "Articles that cite the given ones (PubMed and NIH iCite), newest first."),
        ("refs", "References of the given articles (PubMed and NIH iCite) that have a PMID."),
        ("similar", "Articles PubMed computes as similar, most similar first."),
    ):
        column = RELATION_FIELDS[name][0]
        link = _command(
            commands, name, text, f"Several articles give the union; column {column} names those a record is tied to."
        )
        link.add_argument("ids", nargs="+", metavar="ID", help="an identifier, a file, or - for stdin")
        _filter_options(link, ("listed", "date", "citations"))
        _record_options(link, "records written (default: all)", name)

    shared = _command(
        commands,
        "shared",
        "References that several papers have in common, most shared first.",
        "Columns added: cited_in_set, cited_by, co_published (other versions of the same work, counted once).",
    )
    shared.add_argument("ids", nargs="+", metavar="ID", help="two or more papers: identifiers, a file, or -")
    shared.add_argument("--min", type=_positive, default=2, metavar="K", help="cited by at least K of them (default 2)")
    shared.add_argument(
        "--edges", action="store_true", help="instead: which of the papers cite each other, as citing/cited pairs"
    )
    _record_options(shared, "records written (default: all)", "shared")

    expand = _command(
        commands,
        "expand",
        "Rank the records tied to the included studies (cited, citing, similar) that were not screened yet.",
        "Screen the result, add its includes and repeat until a round finds nothing.\n"
        "Columns added: score, cites, cited_by, similar_to (number of included studies tied in each way).",
    )
    expand.add_argument("--included", nargs="+", required=True, metavar="FILE", help="included records")
    expand.add_argument("--screened", nargs="+", required=True, metavar="FILE", help="every record read so far")
    _year_options(expand)
    _record_options(expand, f"records written (default {DEFAULT_PAGE})", "expand")

    fulltext = _command(
        commands,
        "fulltext",
        "Full text of open-access articles as plain Markdown, never shortened.",
        "Abstract, body, tables, figure and supplement legends, back matter and the reference list; the content of\n"
        "figures and supplementary files is not in the text. Several articles are printed as they are read, each\n"
        "under its heading. Row 1 of a table is its first heading row, in --grep and in --table N --format tsv.\n"
        "In heading rows \u2190 marks a column covered by the heading to its left; data that spans is repeated.",
    )
    fulltext.add_argument("ids", nargs="+", metavar="ID", help="an identifier, a file, or - for stdin")
    part = fulltext.add_mutually_exclusive_group()
    part.add_argument("--toc", action="store_true", help="the sections and tables with their sizes")
    part.add_argument("--table", metavar="N", help="one table, by number (2, S1) or label")
    part.add_argument(
        "--grep",
        metavar="REGEX",
        help="matching sentences and table rows with their place; a pattern with a capital letter is case-sensitive",
    )
    fulltext.add_argument(
        "--section", action="append", metavar="NAME", help="a heading from --toc, or methods, results ...; repeatable"
    )
    _output_options(fulltext, ("text", "tsv", "jsonl"))

    check = _command(
        commands,
        "check-refs",
        "Check a reference list against PubMed; one line per reference. Entries are one per line, numbered\n"
        "(1. or 1) or (1) or [1], which may wrap), or separated by blank lines with their continuation lines indented.",
        "OK every field given matches | FIX a field is wrong: cited -> PubMed | RETRACTED, CONCERN\n"
        "CORRECTED matches, and has an erratum | UNSURE PubMed cannot confirm the match\n"
        "NOT_FOUND no PubMed record, which is no proof of fabrication | NOT_CHECKED a source failed\n"
        "Exit 1 unless every line is OK or CORRECTED. Whether a work supports a claim is not checked.\n"
        "--format jsonl adds corrections and notices as lists, and record: what PubMed has, with its DOI. For\n"
        "UNSURE, where record may be another paper, what differs is in differences instead of corrections.",
    )
    check.add_argument("file", metavar="FILE", help="a text file, or - for stdin")
    _output_options(check)

    quotes = _command(
        commands,
        "check-quotes",
        "Check that quotes stand verbatim in the PubMed title or abstract of the record they cite.\n"
        "One quote per line: PMID, a tab, the quote.",
        "OK | FAIL not verbatim there | NOT_FOUND no such record | RETRACTED and other notices about the record\n"
        "Exit 1 unless every line is OK. The full text is not searched: use fulltext --grep.",
    )
    quotes.add_argument("file", metavar="FILE", help="a text file, or - for stdin")
    _output_options(quotes)
    return parser


__all__ = ["DEFAULT_FIELDS", "DEFAULT_PAGE", "FIELDS", "RELATION_FIELDS", "build_parser"]
