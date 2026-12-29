"""What a client is told at session start: one short text per tool profile, from one shared core.

Design:
    Clients resend these instructions with every request, and some cut them
    at 4,096 characters, so they hold only the choice between the shell command
    and a tool, and the integrity rule. Everything longer belongs in
    ``agent_guide.py`` (``pubmed://guide``) or in the tool descriptions.

Maintenance:
    ``tests/test_session_start_cost.py`` holds the size limit and checks every
    tool, subcommand and option named here. The limit counts the published
    command; a local script's path may be longer.
"""

from __future__ import annotations

import shlex
from importlib import metadata
from pathlib import Path
from typing import Literal

from pubmed_search import __version__

#: The published shell command, in the environment ``uvx pubmed-search-mcp@<version>`` already built.
#: ``-q`` keeps uv's own notices, such as about deprecated variables, off stderr; its errors still show.
PUBLISHED_COMMAND = f"uvx -q --from pubmed-search-mcp@{__version__} pubmed-search"


def local_shell_command() -> str:
    """The ``pubmed-search`` that runs this server's own code, for a client on the same machine.

    A package index serves only released code, so an editable, local or git
    installation, which ``direct_url.json`` (PEP 610) records, names the script
    it installed. Everything else names the published version.
    """
    try:
        installed = metadata.distribution("pubmed-search-mcp")
    except metadata.PackageNotFoundError:
        return PUBLISHED_COMMAND
    if installed.read_text("direct_url.json") is None:
        return PUBLISHED_COMMAND
    for file in installed.files or ():
        script = Path(str(file.locate())).resolve()
        if file.name in {"pubmed-search", "pubmed-search.exe"} and script.is_file():
            return shlex.quote(script.as_posix())
    return PUBLISHED_COMMAND


_CORE = """\
PubMed and related literature. Choose before writing a script against E-utilities, iCite or ClinicalTrials.gov:

1. With a shell, for a whole result set, many IDs, or links to filter or join, run{on_path}
  {command} search 'QUERY' --all -o hits.tsv
One line per record with study type, retraction status, citations; exit 3 if incomplete. ID can be a file or - (stdin). Subcommands (-h: options):
- search QUERY: --all beyond 9,999 too; --type rct,meta; --grep REGEX; --file: many queries
- count QUERY or --file: hits, terms PubMed dropped; --seeds: studies missed
- fetch ID: --fields +abstract,notice_pmid adds the retraction notice
- fields: columns: epub_date, issue_date, refers_to (what a comment or erratum is about)
- citing ID, refs ID: PubMed and NIH iCite; similar ID
- shared ID: common references; --edges: who cites whom
- expand --included ID: records tied to a set
- fulltext ID ID: -o DIR/, --table 1,3, --grep
- trials NCT or --condition X: dates, --outcomes, --adverse, --papers
- mesh TERM: MeSH heading
- check-refs FILE, check-quotes FILE: verdict per line
- sources --role fulltext: services asked

2. For one question, other sources, or without a shell, call a tool: unified_search (PubMed, Europe PMC, OpenAlex and more, deduplicated; options="all": every PubMed record up to 10,000), fetch_article_details, find_citing_articles, get_fulltext, verify_reference_list, and before delivering, evidence_check. evidence_ledger keeps screening decisions. {more}

A failed source does not mean nothing exists; repeat the call.
Records name retractions, concerns and errata: tell the user before citing a flagged work. "none_found" vouches for nothing. Cite only PMIDs and DOIs you retrieved; invent none.
Guide: pubmed://guide
"""

_MORE = {
    "full": "build_research_chronicle traces how a field developed; prepare_export writes RIS or BibTeX.",
    "core": "PUBMED_TOOL_PROFILE=full adds export, notes, research history, gene and drug data.",
}


def server_instructions(profile: Literal["core", "full"], command: str = PUBLISHED_COMMAND) -> str:
    """The text for *profile*, leading with *command*."""
    # A pubmed-search on PATH may be a release, so it replaces only the published command.
    on_path = " (plain pubmed-search if on PATH)" if command == PUBLISHED_COMMAND else ""
    return _CORE.format(command=command, on_path=on_path, more=_MORE[profile])


__all__ = ["PUBLISHED_COMMAND", "local_shell_command", "server_instructions"]
