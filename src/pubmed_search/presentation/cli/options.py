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
    "marks",
    "notices",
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

#: Columns a command knows beside FIELDS, printed when asked for.
OPTIONAL_FIELDS = {"citing": ("listed_by",), "refs": ("listed_by",)}

#: Columns of ``trials``.
TRIAL_DEFAULT_FIELDS = (
    "nct",
    "status",
    "allocation",
    "phase",
    "enrollment",
    "enrollment_type",
    "start_year",
    "completion_year",
    "results_posted",
    "result_pmids",
    "conditions",
    "interventions",
    "title",
)
TRIAL_FIELDS = (
    *TRIAL_DEFAULT_FIELDS,
    "doubtful_pmids",
    "derived_pmids",
    "background_pmids",
    "study_type",
    "sponsor",
    "collaborators",
    "official_title",
    "primary_outcomes",
    "secondary_outcomes",
    "start_date",
    "primary_completion_date",
    "completion_date",
    "completion_date_type",
    "results_date",
    "aliases",
    "url",
)
#: Columns of ``trials --papers`` that say how a paper is tied to a trial.
PAIR_FIELDS = ("nct", "pmid", "link", "role", "registrations", "primary_completion")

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
  trials              ClinicalTrials.gov by field or NCT number; --papers for their papers
  mesh TERM...        the MeSH heading of a term, its entry terms and neighbours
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
    "columns: a,b,c; +a,b adds to the default ones; all. A cell with several values joins them with |. Known: "
    + " ".join(FIELDS)
    + ". registry: trial registration and other databank numbers PubMed lists. type: ? means read from title or abstract; "
    "empty (null in jsonl) means no type known. journal: 'book: TITLE' for a chapter, 'book' for a whole book. "
    "integrity: the most serious of retracted, partially_retracted, expression_of_concern, corrected (has an erratum, "
    "still valid evidence), updated (no notice; another version exists: a newer one, or the article was republished); "
    "else notice_record (is itself a retraction, concern or erratum notice, not a study) or none_found. "
    "marks: every one of them with its PMID (retracted:N, corrected:N) and the other versions: replaced_by:N, "
    "newer_version:N, republished_in:N, republished_from:N, retracted_and_republished_in:N (its notice or its "
    "replacement: PubMed does not say); on a notice republished_article:N. notice_pmid: only the notices behind integrity, "
    "whichever kind it names, and empty when PubMed cites the notice without a PMID. notices: every one with PubMed's "
    "citation of it, which has its date"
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


def _trials_options(commands: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    trials = _command(
        commands,
        "trials",
        "Trials registered at ClinicalTrials.gov, by search field or by NCT number.",
        "Values are the registry's codes: NA is its own 'not applicable', an empty cell is not stated. completion_year\n"
        "is the whole study's, and may be an estimate. result_pmids has only references the sponsor entered as\n"
        "results and whose citation, by month, is not older than the trial's start; older ones and those with too\n"
        "little of a date to tell are in doubtful_pmids, and in derived_pmids those the registry links by machine,\n"
        "which may be about something else.\n\n"
        "The registry takes about 50 requests a minute, so a large set is read at that pace (1,000 trials a request).\n\n"
        "--papers gives one row per trial and paper, from the registry's references and a PubMed search for the number.\n"
        "link says where the tie comes from:\n"
        "  registry:RESULT, registry:BACKGROUND   entered by the sponsor; neither is reliable: a background reference\n"
        "                  may be another study or the trial's own report\n"
        "  registry:DERIVED, pubmed:databank      one source: the registry's machine reads PubMed's databank list\n"
        "  pubmed:abstract the number is in title or abstract\n"
        "  pubmed:other    it is elsewhere in PubMed's record, such as an author's competing interests or a second\n"
        "                  abstract\n"
        "  none_found      no paper was found; not_searched: PubMed could not be searched and the registry names none\n"
        "role is what the paper states about itself, not which trial it reports; ? means read from title or abstract:\n"
        "  protocol (also design papers), secondary_analysis, review, comment, notice\n"
        "  trial_report    typed as a trial and states none of these, which does not make it the primary report\n"
        "  before_start    older than the trial, so it cannot report it\n"
        "  mentioned       the only link is pubmed:other: usually another study, whatever its type\n"
        "  empty           not stated\n"
        "Other columns:\n"
        "  registrations   how many registrations the paper names: with several, it may only mention this one\n"
        "  primary_completion   as registered, maybe an estimate; a paper from before it cannot have the final results\n\n"
        "  pubmed-search trials --condition depression --intervention psilocybin --allocation randomized --all\n"
        "  pubmed-search trials NCT04959253 --papers",
    )
    trials.add_argument(
        "ids", nargs="*", metavar="NCT", help="NCT numbers, a file, or - for stdin; instead of a search"
    )
    trials.add_argument("--condition", metavar="TEXT", help="condition or disease, with the registry's synonyms")
    trials.add_argument(
        "--intervention", metavar="TEXT", help="intervention or treatment, with the registry's synonyms"
    )
    trials.add_argument("--term", metavar="TEXT", help="any other words; the registry's AND, OR, NOT and AREA[] work")
    trials.add_argument("--sponsor", metavar="TEXT", help="lead sponsor or collaborator")
    trials.add_argument(
        "--status", action="append", metavar="LIST", help="recruiting, active, completed, terminated ..."
    )
    trials.add_argument("--allocation", action="append", metavar="LIST", help="randomized, non-randomized, na")
    trials.add_argument("--phase", action="append", metavar="LIST", help="early1, 1, 2, 3, 4, na; a,b for either")
    trials.add_argument("--results", choices=("yes", "no"), help="whether results are posted in the registry")
    trials.add_argument("--since", type=_year, metavar="YEAR", help="--date in or after this year")
    trials.add_argument("--until", type=_year, metavar="YEAR", help="--date in or before this year")
    trials.add_argument(
        "--date",
        choices=("start", "primary-completion", "completion", "registered", "results"),
        default="start",
        help="the date --since and --until are about; default start, which may be a planned one",
    )
    group = trials.add_mutually_exclusive_group()
    group.add_argument("--all", action="store_true", help="every trial of the search")
    group.add_argument("-n", "--limit", type=_positive, metavar="N", help=f"trials read (default {DEFAULT_PAGE})")
    trials.add_argument("--papers", action="store_true", help="one row per trial and paper tied to it")
    trials.add_argument(
        "--fields",
        metavar="LIST",
        help=f"columns: a,b,c; +a,b adds to the default ones; all. Known: {' '.join(TRIAL_FIELDS)}. "
        f"With --papers: those of fetch, after {' '.join(PAIR_FIELDS)}",
    )
    _output_options(trials)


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
        "not_found lists the terms PubMed dropped or could not find; for a MeSH heading that does not\n"
        "exist stderr names the right one, or those that come close (see mesh).",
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
        link.add_argument(
            "--match", metavar="QUERY", help="only those a PubMed query also finds, such as 'delirium[mesh]'"
        )
        link.add_argument("--all", action="store_true", help="every record, which is the default")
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
    shared.add_argument(
        "--by-pmid", action="store_true", help="count every PMID for itself, also versions of one work in two journals"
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
        "under its heading. Row 1 of a table is its first heading row, in --grep and in --table --format tsv.\n"
        "TSV prints the cells of one table; for 1,3 or all each line starts with the label of its table.\n"
        "An article nobody hands out is refused after about 15 s, with the reasons, what was not waited for and\n"
        "the links; a copy that a source lists as open, or a file that is arriving, may take up to 60 s.\n"
        "In heading rows \u2190 marks a column covered by the heading to its left; data that spans is repeated.",
    )
    fulltext.add_argument("ids", nargs="+", metavar="ID", help="an identifier, a file, or - for stdin")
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
        "--section", action="append", metavar="NAME", help="a heading from --toc, or methods, results ...; repeatable"
    )
    _output_options(fulltext, ("text", "tsv", "jsonl"))

    _trials_options(commands)
    _mesh_options(commands)

    check = _command(
        commands,
        "check-refs",
        "Check a reference list against PubMed; one line per reference. Entries are one per line, numbered\n"
        "(1. or 1) or (1) or [1], which may wrap), or separated by blank lines with their continuation lines indented.\n"
        "Vancouver, AMA, APA, Harvard, MLA, Chicago, Nature, Elsevier and similar styles are read.",
        "OK every field that could be compared matches; not checked names the rest\n"
        "FIX a field is wrong: cited -> PubMed; authors: a cited co-author is not on the record | RETRACTED, CONCERN\n"
        "Only surnames decide about co-authors; initials that fit nobody of that name are mentioned in detail\n"
        "CORRECTED matches, and has an erratum | UNSURE PubMed cannot confirm the match, or\n"
        "the text could not be read well enough to call it not found, or it seems to hold two references\n"
        "Words behind the pages that are no known addition are quoted in detail as not read\n"
        "wrong_fields names the fields that differ, also of a RETRACTED or CONCERN one. It is empty for UNSURE,\n"
        "which does not mean that the fields are right: detail says what differs.\n"
        "NOT_FOUND no PubMed record, which is no proof of fabrication | NOT_CHECKED a source or this program failed\n"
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
        "Super- and subscripts match in any spelling: CD8+, CD8(+), CD8^+ or Unicode; 10^5, 10(5). A changed number fails,\n"
        "also 105 for 10^5: the reason names it. Case, spacing and dashes do not count. FAIL shows the closest passage.\n"
        "Exit 1 unless every line is OK. The full text is not searched: use fulltext --grep.",
    )
    quotes.add_argument("file", metavar="FILE", help="a text file, or - for stdin")
    _output_options(quotes)
    return parser


__all__ = [
    "DEFAULT_FIELDS",
    "DEFAULT_PAGE",
    "FIELDS",
    "OPTIONAL_FIELDS",
    "PAIR_FIELDS",
    "RELATION_FIELDS",
    "TRIAL_DEFAULT_FIELDS",
    "TRIAL_FIELDS",
    "build_parser",
]
