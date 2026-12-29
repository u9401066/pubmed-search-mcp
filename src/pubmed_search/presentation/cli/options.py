"""The command line of ``pubmed-search``: subcommands, options and help. Imports nothing heavy."""

from __future__ import annotations

import argparse
import os
import re
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Callable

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
    "epub_date",
    "issue_date",
    "crdt",
    "edat",
    "notice_pmid",
    "marks",
    "notices",
    "notice_dates",
    "refers_to",
    "rcr",
    "language",
    "registry",
    "first_author",
    "last_author",
    "author_details",
    "orcids",
    "received",
    "accepted",
    "grants",
    "notice_titles",
    "mesh_full",
    "substances",
)
#: Columns that came after 0.23.0: ``--fields all`` writes them behind all others.
NEW_FIELDS = (
    "first_author",
    "last_author",
    "author_details",
    "orcids",
    "received",
    "accepted",
    "grants",
    "notice_titles",
    "mesh_full",
    "substances",
)
#: What ``--format text`` shows of every record.
TEXT_FIELDS = ("pmid", "year", "journal", "type", "first_author", "integrity", "title", "abstract")
#: Columns a command adds, whatever --fields names: how a record is tied to the articles asked about.
RELATION_FIELDS = {
    "citing": ("cites",),
    "refs": ("cited_by",),
    "similar": ("similar_to",),
    "shared": ("cited_in_set", "cited_by", "co_published", "versions", "merged_on", "near_identical"),
    "expand": ("score", "links", "cites", "cited_by", "similar_to", "linked_to"),
}

#: Columns a command knows beside FIELDS, printed when asked for.
OPTIONAL_FIELDS = dict.fromkeys(("citing", "refs", "expand"), ("listed_by",))

#: Columns of a passage that fulltext --grep finds, and those printed when asked for.
GREP_FIELDS = ("id", "where", "text", "columns")
GREP_OPTIONAL_FIELDS = ("cites",)

REFERENCE_DEFAULT_FIELDS = ("n", "verdict", "pmid", "wrong_fields", "detail", "reference", "number")
REFERENCE_FIELDS = (*REFERENCE_DEFAULT_FIELDS, "corrections", "differences", "notices", "record")

MESH_DEFAULT_FIELDS = (
    "term",
    "match",
    "heading",
    "id",
    "search",
    "matched_term",
    "kind",
    "year_introduced",
    "tree_numbers",
    "broader",
    "narrower",
    "entry_terms",
    "candidates",
)
MESH_FIELDS = (*MESH_DEFAULT_FIELDS, "all_narrower", "previous_indexing", "mapped_to", "pharmacological_actions")

#: The roles of the service catalog, written out so that the arguments are read without loading a client.
SERVICE_ROLES = (
    "search",
    "fulltext",
    "figures",
    "identifiers",
    "citations",
    "trials",
    "structured_data",
    "vocabulary",
    "institutional",
    "ranking",
)

_DESCRIPTION = """\
PubMed from the shell: data on stdout, one record per line; one line on stderr
says how complete it is and what was run.

  search QUERY        run a PubMed query as written (--all for every record, --file for many)
  count QUERY...      hits per query, its translation, terms PubMed did not find
  fetch ID...         records by PMID, PMCID or DOI
  citing | refs | similar ID...   citing articles, references, similar articles
  shared ID...        references several papers have in common; --edges: who cites whom, also between two files
  expand              records tied to several papers, in either direction
  fulltext ID...      open-access full text; --toc, --section, --table, --grep
  trials NCT...       ClinicalTrials.gov, also by --condition; --papers; posted --outcomes and --adverse events by arm
  mesh TERM...        the MeSH heading of a term, its entry terms and neighbours
  check-refs FILE     check a reference list against PubMed
  check-quotes FILE   check quotes against the titles and abstracts they cite, or find the source of one
  fields              all columns: online and issue date, what a comment or erratum is about
  sources             the services asked, on or off here; --role fulltext: in which order

ID is an identifier, a file, or - for stdin; any output with a pmid column can
be the input of the next command. Every record has its study type, retraction
status and citations. TSV with a header by default, --format jsonl for programs,
--format text to read titles and abstracts.

  pubmed-search search 'remimazolam AND delirium' --all --type rct,meta -o hits.tsv
  cut -f1 hits.tsv | pubmed-search fetch - --format text -o abstracts.txt
  pubmed-search fulltext PMC8860036 PMC9553471 PMC11144431 -o texts/     (one run, a file each)

exit: 0 complete  1 a check found problems  2 wrong arguments  3 incomplete
"""

_TRIALS_POINTER = "Registration and start dates and outcomes of a trial: pubmed-search trials NCT..."
_FIELDS_HELP = (
    "columns: a,b,c; +a,b adds to the default ones; all. `pubmed-search fields NAME` explains one. Known: "
    + " ".join(FIELDS)
)


def _fields_option(parser: argparse.ArgumentParser, command: str = "") -> None:
    added = RELATION_FIELDS.get(command)
    always = f". Always added: {' '.join(added)}" if added else ""
    if command in OPTIONAL_FIELDS:
        always += ". Also: listed_by, who lists the link (pubmed, elink, icite)"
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

_DATE = re.compile(r"(\d{4})[-/.](\d{1,2})(?:[-/.](\d{1,2}))?")


def _year_not_day(advice: str, separator: str = "/") -> Callable[[str], int]:
    """Reads a year as :func:`_year`, and refuses a date with *advice*, in which ``DAY`` stands for it."""

    def year(text: str) -> int:
        if match := _DATE.fullmatch(text):
            day = separator.join(part.zfill(2) for part in match.groups() if part)
            raise argparse.ArgumentTypeError(f"takes a year; {advice.replace('DAY', day)}")
        return _year(text)

    return year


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


class _SupplementAction(argparse.Action):
    """Keeps which files are wanted; an article after the option would be taken for the name of one."""

    def __call__(
        self, parser: argparse.ArgumentParser, namespace: argparse.Namespace, values: Any, option_string: Any = None
    ) -> None:
        if re.fullmatch(r"PMC\d+|\d{6,9}|10\.\d{4,}/\S+", values or "", re.IGNORECASE):
            parser.error(f"{values} is an article; it goes before the option: fulltext {values} {option_string}")
        setattr(namespace, self.dest, values)


class _OutAction(argparse.Action):
    """Keeps the path, and whether it was written with a slash at its end, which ``Path`` drops."""

    def __call__(self, parser: Any, namespace: argparse.Namespace, values: Any, _option: str | None = None) -> None:
        namespace.out = Path(values)
        namespace.out_is_directory = values.endswith(("/", os.sep))


class _OnceAction(argparse.Action):
    """Refuses an option given twice, of which argparse would drop the first without a word."""

    def __call__(self, parser: Any, namespace: argparse.Namespace, values: Any, _option: str | None = None) -> None:
        if getattr(namespace, self.dest) is not None:
            raise argparse.ArgumentError(self, "given twice, and only one can be used")
        setattr(namespace, self.dest, values)


_RECORD_FORMATS = ("tsv", "jsonl", "text")
_RECORD_FORMATS_HELP = (
    "default tsv; text is for reading: PMID, year, journal, type, first author and integrity in one line, then title "
    "and abstract, whole and by section, then the other columns of --fields that have a value"
)


def _output_options(
    parser: argparse.ArgumentParser,
    formats: tuple[str, ...] = ("tsv", "jsonl"),
    out: str = "write the data there and print a summary",
) -> None:
    parser.add_argument(
        "--format",
        choices=formats,
        default=formats[0],
        help=_RECORD_FORMATS_HELP if formats is _RECORD_FORMATS else f"default {formats[0]}",
    )
    parser.add_argument("-o", "--out", action=_OutAction, metavar="FILE", help=out)
    parser.set_defaults(out_is_directory=False)
    parser.add_argument(
        "-q",
        "--quiet",
        action="store_true",
        help="no column names, summary or closing line on the screen; what is missing or left out is still said",
    )


def _record_options(parser: argparse.ArgumentParser, limit: str, command: str) -> None:
    parser.add_argument("-n", "--limit", type=_positive, metavar="N", help=limit)
    _fields_option(parser, command)
    _output_options(parser, _RECORD_FORMATS)


def _type_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--type",
        action="append",
        metavar="TYPE",
        help="PubMed's own tag: rct, trial, meta, systematic review, review, guideline or any publication type; "
        "a,b for either. Narrower types count too, as in [pt]: trial has every phase and rct, review has meta and "
        "systematic review. How many state the type without its tag, as new records do, is said on stderr",
    )
    parser.add_argument(
        "--untagged",
        action="store_true",
        help="with --type rct, trial, meta or systematic review: also those that only state it in title or abstract, "
        "their type with ?",
    )


def _match_option(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--match",
        action=_OnceAction,
        metavar="QUERY",
        help="only those a PubMed query also finds: 'delirium[mesh]', '1[uid] OR 2[uid]' for given records, "
        "'all[sb] NOT review[pt]' for all but reviews, '\"2015/03/02\"[crdt] : \"3000\"[crdt]' for those in PubMed "
        "from a day on, 'review[ptyp:noexp]' for a type without its narrower ones",
    )


def _screened_option(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--screened",
        action="extend",
        nargs="+",
        default=[],
        metavar="ID",
        help="records to leave out, such as every one read so far: identifiers, a file, or -",
    )


def _filter_options(parser: argparse.ArgumentParser, sort: tuple[str, ...], order: str = "") -> None:
    """The filters of a list of records and its ``--sort``; *order* tells what the default one is."""
    _type_options(parser)
    _year_options(parser, "the QUERY" if "relevance" in sort else "--match")
    date = "" if "relevance" in sort else "; date is newest PMID first"
    parser.add_argument("--sort", choices=sort, default=sort[0], help=f"default {sort[0]}{date}{order}")
    _screened_option(parser)


def _grep_option(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--grep",
        action="append",
        metavar="REGEX",
        help="only records with a match in the title, a section of the abstract (all of it without sections), or one "
        "MeSH heading, publication type or keyword; column match has the text. With mesh_full named in --fields a "
        "heading has its subheadings: 'Asthma.*therapy'. 12579 finds 12,579 and 12 579 too, 0.65 finds 0\u00b765. A capital letter "
        "makes it case-sensitive. Repeatable: each has to match somewhere in the record. stderr says how many were left out",
    )


def _year_options(parser: argparse.ArgumentParser, day_in: str = "the QUERY") -> None:
    """``--since`` and ``--until``; *day_in* is where a day goes."""

    def year(days: str) -> Callable[[str], int]:
        return _year_not_day(f"a day goes in {day_in}: {days}, or [crdt] for when a record entered PubMed")

    parser.add_argument(
        "--since",
        type=year('"DAY"[dp] : "3000"[dp]'),
        metavar="YEAR",
        help="published in or after, in print or online: either date is enough, and column year is the print one",
    )
    parser.add_argument(
        "--until", type=year('"1000"[dp] : "DAY"[dp]'), metavar="YEAR", help="published in or before, likewise"
    )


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
        "broader and narrower are one step up and down the tree; [Mesh] includes everything below a heading, which\n"
        "--fields +all_narrower lists. year_introduced 2017(1991) is a heading of 2017 with an earlier form in 1991,\n"
        "2004, 1963-1993 one that was also a heading from 1963 to 1993; it is empty when NLM's note begins with no\n"
        "year, as for most headings of the 1960s. +previous_indexing has the headings NLM used before that, with\n"
        "their years: add them to a [Mesh] search that goes further back.\n"
        "kind supplementary_concept (mostly substances) and publication_type have fields of their own in PubMed.\n"
        "Records with a supplementary concept also get the headings in +mapped_to. +pharmacological_actions has the\n"
        "headings of what a substance does.\n"
        "entry_terms leaves out a term that only has the words of another in another order (Neoplasm, Malignant);\n"
        "--fields entry_terms gives all.\n"
        "The installed NLM vocabulary answers when there is one, NCBI's MeSH database otherwise, which does not give\n"
        "all_narrower; stderr says which, and what it has not.\n\n"
        "  pubmed-search mesh 'Clostridioides difficile Infections' 'heart attack'\n"
        "  pubmed-search mesh Vasculitis --fields heading,year_introduced,previous_indexing,all_narrower",
    )
    mesh.add_argument("terms", nargs="*", metavar="TERM", help="a term, with or without quotes and [Mesh]")
    mesh.add_argument("--file", action=_OnceAction, metavar="FILE", help="one term per line, or - for stdin")
    mesh.add_argument(
        "--candidates", type=_positive, default=10, metavar="N", help="most candidates named per term (default 10)"
    )
    mesh.add_argument(
        "--fields",
        metavar="LIST",
        help=f"columns: a,b,c; +a,b adds to the default ones ({' '.join(MESH_DEFAULT_FIELDS)}); all. Also: "
        f"{' '.join(MESH_FIELDS[len(MESH_DEFAULT_FIELDS) :])}",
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
        "record: column query has the name or number in front of the line, or the text of a line without one, and\n"
        "hits its number of records. A line that finds nothing, or nothing that the filters keep, has a row\n"
        "without pmid. One word and a colon are a name also in a title: number it, `3: TITLE`, which gives 3 in\n"
        "query. Known citations or titles go to check-refs, not here.\n"
        "A query without hits is taken apart: stderr has the hits of each part.\n"
        "--all reads sets above ESearch's 9,999 records in PMID ranges, up to 100,000 records.\n\n"
        "  pubmed-search search 'remimazolam[tiab] AND delirium[mh]' --all --grep 'non-?inferior'\n"
        "  pubmed-search search --file topics.txt -n 5 --fields pmid,title",
    )
    search.add_argument("query", nargs="?", metavar="QUERY")
    search.add_argument(
        "--file", action=_OnceAction, metavar="FILE", help="one query per line, or - for stdin; instead of QUERY"
    )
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
    _output_options(search, _RECORD_FORMATS)

    count = _command(
        commands,
        "count",
        "Count the hits of each query and show how PubMed read it.",
        "A strategy file has one query per line, `name: query`; a later line may use #name.\n"
        "Lines without a name are numbered, and `# ` starts a comment:\n\n"
        "  drug: remimazolam[tiab] OR CNS7056[tiab]\n"
        "  final: #drug AND delirium[tiab]\n\n"
        "not_found lists the terms PubMed dropped or could not find; for a MeSH heading that does not\n"
        "exist stderr names the right one, or those that come close (see mesh). It also names a tag, a\n"
        "distance ([tiab:~3]) or a wildcard that PubMed did not search with: ? # $, and a * with fewer than\n"
        "4 characters before it (fat*).\n\n"
        "  pubmed-search count --file strategy.txt --seeds known.txt --compare mesh words",
    )
    count.add_argument("queries", nargs="*", metavar="QUERY")
    count.add_argument("--file", action=_OnceAction, metavar="FILE", help="a strategy file, or - for stdin")
    count.add_argument(
        "--seeds",
        action="append",
        metavar="IDS",
        help="records every line should find, as a,b,c, a file or -; shows those it misses, and the fewest lines "
        "that together find them all",
    )
    _year_options(count)
    count.add_argument(
        "--compare",
        action="append",
        nargs=2,
        metavar="NAME",
        help="also count what two lines share and what each has alone: A AND B, A NOT B, B NOT A; repeatable, "
        "one pair each",
    )
    count.add_argument(
        "--fields",
        metavar="LIST",
        help="columns: line, count, not_found, query, translation; with --seeds also seeds_found, seeds_missed",
    )
    _output_options(count)

    fetch = _command(
        commands,
        "fetch",
        "Records by PMID, PMCID or DOI, in the order given.",
        "An erratum that names its article by citation only is not linked in PubMed: check-refs looks for it.\n"
        f"{_TRIALS_POINTER}\n\n  pubmed-search fetch 35353960 34981068 --format text",
    )
    fetch.add_argument("ids", nargs="+", metavar="ID", help="an identifier, a file, or - for stdin")
    _grep_option(fetch)
    _fields_option(fetch)
    _output_options(fetch, _RECORD_FORMATS)

    for name, text in (
        (
            "citing",
            "Articles that cite the given ones (PubMed and NIH iCite), newest first. Books and chapters that cite\n"
            "an article are not listed, and those that cite a book or chapter only in part.",
        ),
        ("refs", "References of the given articles (PubMed and NIH iCite) that have a PMID."),
        ("similar", "Articles PubMed computes as similar, most similar first."),
    ):
        column = RELATION_FIELDS[name][0]
        several = f"Several articles give the union; column {column} names those a record is tied to."
        both = (
            "\nOnly those tied to 2 or more: ... --fields pmid | awk -F'\\t' 'split($NF, tied, \"|\") > 1'\n"
            "Both directions at once: expand --min-links 2 --no-similar."
        )
        link = _command(commands, name, text, several + ("" if name == "similar" else both))
        link.add_argument("ids", nargs="+", metavar="ID", help="an identifier, a file, or - for stdin")
        # A row of refs is easily taken for the number of the reference, which it is not.
        order = (
            "; listed has the references in the order PubMed has them for the article, then those only iCite lists, in "
            "no order; one without a PMID is not listed, so a row is not the reference number: that is in fulltext ID "
            "--section references"
        )
        _filter_options(link, ("listed", "date", "citations"), order if name == "refs" else "")
        _match_option(link)
        link.add_argument("--all", action="store_true", help="every record, which is the default")
        _record_options(link, "records written (default: all)", name)

    add_link_options(commands)

    fulltext = _command(
        commands,
        "fulltext",
        "Full text of open-access articles as plain Markdown, never shortened.\n\n"
        "  pubmed-search fulltext PMC8860036 PMC9553471 -o texts/ --images   # a file each, and the figures\n"
        "  pubmed-search fulltext PMC8860036 --table all   # or 1,3 or baseline\n"
        "  pubmed-search fulltext PMC8860036 --grep 'sepsis|enterocolitis' --fields +cites   # sentences and rows, "
        "with the PMIDs they cite\n"
        "  pubmed-search fulltext PMC8860036 --supplement all --grep sepsis   # in its supplementary files",
        "Abstract, body, tables, figure and supplement legends, back matter and the reference list. Figures are\n"
        "given as the image address; supplementary files are named, and read with --supplement. Without readable\n"
        "text: the abstract, marked ABSTRACT ONLY. A table row is | cell | cell |, and |---| stands below the heading\n"
        "rows at the top of a table that the source marks. Row 1 of a table is its first heading row, in --grep and\n"
        "in --table --format tsv. TSV prints the cells of one table; for 1,3 or all, or words that pick several, each\n"
        "line starts with the label of its table. An article nobody hands out is refused after about 15 s, with reasons\n"
        "and links; one listed as open may take up to 60 s. In heading rows \u2190 marks a column covered by the heading\n"
        "to its left; data that spans is repeated.\n"
        f"{_TRIALS_POINTER}\n\n"
        "Without the parts named; everything else stays, also a heading that only has the word, such as\n"
        "Discussion topics, and a section of two parts such as Results and discussion when only one is named:\n"
        "  pubmed-search fulltext PMC8860036 PMC9553471 PMC11144431 -o texts/ --skip introduction \\\n"
        "    --skip discussion --skip 'back matter' --skip references",
    )
    fulltext.add_argument("ids", nargs="+", metavar="ID", help="one or more identifiers, a file, or - for stdin")
    part = fulltext.add_mutually_exclusive_group()
    part.add_argument("--toc", action="store_true", help="the sections and tables with their sizes and captions")
    part.add_argument(
        "--table",
        action="append",
        metavar="N",
        help="tables by number or label: 2, or 1,3,S1, or all, in one read of the article; by the heading they stand "
        "under; or else by words of a caption or heading: baseline; repeatable",
    )
    part.add_argument(
        "--grep",
        action="append",
        metavar="REGEX",
        help="matching sentences and table rows with their place and headings; a capital letter makes it case-sensitive; "
        "repeatable: a passage that any of them matches is printed, and stderr has the number for each; "
        "hits in the reference list are only counted, unless --section references asks for them",
    )
    fulltext.add_argument(
        "--fields",
        metavar="LIST",
        help=f"with --grep, columns: {' '.join(GREP_FIELDS)}; +cites adds the references that the source links in the "
        "passage, as NUMBER:PMID",
    )
    fulltext.add_argument(
        "--section",
        action="append",
        metavar="NAME",
        help="a heading from --toc, or methods, results ...; repeatable; with --toc: the parts of that section and their "
        "sizes; abstract alone is read from PubMed, without waiting for a full text",
    )
    fulltext.add_argument(
        "--skip",
        action="append",
        metavar="NAME",
        help="leave this section out, with the tables under it: names as for --section, also tables, "
        "references and 'back matter'; repeatable, or several with commas; an article without it is no error; with --table: takes tables away from those asked for",
    )
    _output_options(
        fulltext,
        ("text", "tsv", "jsonl"),
        "write the data there and print a summary; one file per article in DIR/, or for several articles as text "
        "in a name without extension",
    )
    fulltext.add_argument("--images", action="store_true", help="with -o DIR: also save the figure images")
    fulltext.add_argument(
        "--supplement",
        action=_SupplementAction,
        nargs="?",
        const="",
        metavar="N|NAME|all",
        help="after the ID: read these supplementary files instead of the article (docx, xlsx, csv, tsv, txt, pdf; only "
        "of articles in PMC's open-access files), several as 1,3 or 2-4; alone it lists them; with --toc, --table, --section, --grep: in them. "
        "A cell of a sheet is given as stored, not as rounded for display",
    )

    add_trial_options(commands)
    _mesh_options(commands)

    check = _command(
        commands,
        "check-refs",
        "Check a reference list against PubMed; one line per reference. Entries are one per line, numbered\n"
        "(1. or 1) or (1) or [1], which may wrap), or separated by blank lines with their continuation lines indented.\n"
        "Vancouver, AMA, APA, Harvard, MLA, Chicago, Nature, Elsevier and similar styles are read. No title is needed\n"
        "with first author, journal, year, volume and first page.",
        "OK every field that could be compared matches; not checked names the rest. A title may be cited in\n"
        "English or in the language of the paper, and without its subtitle. The year may be that of the online\n"
        "publication, also when only Crossref has it: detail names that of the issue. A preprint is compared with\n"
        "Crossref's record of it, and pmid is that of its journal article. The book of a chapter is checked in\n"
        "Crossref when PubMed has only the series\n"
        "FIX a field is wrong: cited -> PubMed; authors: a cited co-author is not on the record, by surname alone;\n"
        "journal: also when the cited abbreviation is another journal's, Pharm Res for Pharmacol Res\n"
        "RETRACTED, CONCERN | CORRECTED matches, and has an erratum. One that PubMed does not link, because it names\n"
        "the paper by citation only, is looked for by title words. It is missed when its title does not repeat that\n"
        "of the paper, or when its citation says too little or fits another paper too. For a preprint, detail says\n"
        "when a notice is about the journal article\n"
        "UNSURE PubMed cannot confirm the match, several records fit, the text could not be read well enough to\n"
        "call it not found, or it seems to be two references\n"
        "wrong_fields names the fields that differ, also of a RETRACTED or CONCERN one. It is empty for UNSURE,\n"
        "which does not mean that the fields are right: detail says what differs.\n"
        "NOT_FOUND no PubMed record, which is no proof of fabrication: detail names what was searched by, the closest\n"
        "records, what Crossref has (books and chapters too) and the number of a trial registration\n"
        "NOT_CHECKED a source or this program failed\n"
        "Exit 1 unless every line is OK or CORRECTED. Whether a work supports a claim is not checked.\n"
        "n counts entries, number is the list's own. The table shows how each reference starts;\n"
        "--fields +reference prints it whole.\n"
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
        "Check that quotes stand verbatim in the PubMed title or abstract of the record they cite, or find that record.\n"
        "One quote per line: PMID, a tab, the quote; or the quote alone, to find its source through Europe PMC.",
        "OK | FAIL not verbatim there | NOT_FOUND no such record | RETRACTED and other notices about the record\n"
        "For a quote alone:\n"
        "FOUND verbatim in the record pmid | SEVERAL in each of these | CLOSE not verbatim in any record compared; pmid\n"
        "has the most similar text, which can be another study: see detail\n"
        "LEAD not found in a title or abstract, but detail names an article whose full text has it, or may have it\n"
        "NO_SOURCE nothing found, which does not mean invented | NOT_CHECKED Europe PMC failed | TOO_SHORT to search\n"
        "Super- and subscripts match in any spelling: CD8+, CD8(+), CD8^+ or Unicode; 10^5, 10(5). A changed number fails,\n"
        "also 105 for 10^5: the reason names it. Case, spacing and dashes do not count, and ... stands for left-out words.\n"
        "An erratum that PubMed does not link to the record is not looked for: check-refs does that.\n"
        "A quote alone takes 1 to 4 s and all rows come at the end, so give more than 25 in parts or in the background.\n"
        "Exit 1 unless every line is OK or FOUND, 3 when one is NOT_CHECKED. For the full text of a known article use\n"
        "fulltext --grep.",
    )
    quotes.add_argument("file", metavar="FILE", help="a text file, or - for stdin")
    _output_options(quotes)

    fields = _command(commands, "fields", "What each column of --fields means, and which are written by default.")
    fields.add_argument("names", nargs="*", metavar="NAME", help="only these columns")
    _output_options(fields)

    sources = _command(
        commands, "sources", "Every external service, what it is for, and whether it is on here. Sends no request."
    )
    sources.add_argument(
        "--role", choices=SERVICE_ROLES, help="only services for this; fulltext in the order in which they are asked"
    )
    _output_options(sources)
    return parser


__all__ = [
    "DEFAULT_FIELDS",
    "DEFAULT_PAGE",
    "FIELDS",
    "GREP_FIELDS",
    "GREP_OPTIONAL_FIELDS",
    "NEW_FIELDS",
    "OPTIONAL_FIELDS",
    "REFERENCE_DEFAULT_FIELDS",
    "REFERENCE_FIELDS",
    "RELATION_FIELDS",
    "SERVICE_ROLES",
    "TEXT_FIELDS",
    "build_parser",
]
