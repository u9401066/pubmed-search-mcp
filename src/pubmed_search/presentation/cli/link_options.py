"""Options and help of ``shared`` and ``expand``. Imports nothing heavy."""

from __future__ import annotations

from typing import TYPE_CHECKING

from .options import (
    DEFAULT_PAGE,
    _command,
    _match_option,
    _positive,
    _record_options,
    _screened_option,
    _type_options,
    _year_options,
)

if TYPE_CHECKING:
    import argparse


def add_link_options(commands: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    shared = _command(
        commands,
        "shared",
        "References that several papers have in common, most shared first.",
        "One work published in several journals counts once. Two PMIDs are one work when title and year are the same,\n"
        "the journals differ and a leading author is shared, or when --merge says so. pmid is the version most of the\n"
        "papers cite, and among equals the lowest PMID. Columns added:\n"
        "  cited_in_set    how many of the papers cite the work, in any version\n"
        "  cited_by        which ones\n"
        "  co_published    PMIDs of the other versions\n"
        "  versions        each version: PMID journal <- PMIDs of the papers that cite it\n"
        "  merged_on       year and leading authors they share, or --merge\n"
        "  near_identical  references with a similar title, or versions of a Cochrane review, that were not merged, and\n"
        "                  why; not yearly editions",
    )
    shared.add_argument("ids", nargs="+", metavar="ID", help="two or more papers: identifiers, a file, or -")
    shared.add_argument("--min", type=_positive, metavar="K", help="cited by at least K of them (default 2)")
    shared.add_argument(
        "--edges",
        action="store_true",
        help="instead: which of the papers cite each other, with two files also across them: columns citing, cited "
        "and listed_by (pubmed, elink, icite)",
    )
    shared.add_argument(
        "--by-pmid", action="store_true", help="count every PMID for itself, also versions of one work in two journals"
    )
    shared.add_argument(
        "--merge",
        action="append",
        default=[],
        metavar="PMID,PMID",
        help="count these as one work; several groups in quotes",
    )
    _record_options(shared, "records written (default: all)", "shared")

    expand = _command(
        commands,
        "expand",
        "The records tied to several papers: those they cite, those that cite them, and those PubMed calls similar.\n"
        "Citations are the union of PubMed and NIH iCite.",
        "Columns added:\n"
        "  score           the order: citation links and similarity ranked together\n"
        "  links           how many of the papers it cites or is cited by, each counted once; similar ones do not count\n"
        "  cites, cited_by, similar_to   how many of the papers it is tied to in each way\n"
        "  linked_to       which ones: cites:PMID, cited_by:PMID, similar_to:PMID\n\n"
        "Every record linked to two or more of six papers, in either direction:\n"
        "  pubmed-search expand --included seeds.txt --min-links 2 --no-similar\n"
        "To find what a search missed, give what was read as --screened, screen the result, add its includes and\n"
        "repeat until a round finds nothing. By words of title and abstract:\n"
        "  pubmed-search expand --included seeds.txt --all --fields pmid -o e.tsv; pubmed-search fetch e.tsv --grep REGEX",
    )
    expand.add_argument(
        "--included",
        action="extend",
        nargs="+",
        required=True,
        metavar="ID",
        help="the papers to start from: identifiers, a file, or -",
    )
    _screened_option(expand)
    expand.add_argument(
        "--min-links",
        type=_positive,
        metavar="K",
        help="only records that cite or are cited by at least K of the papers, and all of them",
    )
    expand.add_argument("--no-similar", action="store_true", help="citations only, without PubMed's similar articles")
    expand.add_argument("--all", action="store_true", help="every record")
    _type_options(expand)
    _match_option(expand)
    _year_options(expand, "--match")
    _record_options(expand, f"records written (default {DEFAULT_PAGE}, with --min-links all)", "expand")


__all__ = ["add_link_options"]
