"""Read identifiers and text from arguments, files and standard input."""

from __future__ import annotations

import csv
import json
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

from pubmed_search.domain.value_objects.article_identifiers import parse_article_identifier
from pubmed_search.domain.value_objects.trial_numbers import not_a_registration, parse_trial_number
from pubmed_search.shared.exceptions import PublicRequestError

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence


@dataclass(frozen=True)
class Kind:
    """What a command's identifiers are.

    Attributes:
        name: How a message names one.
        parse: The identifier in its canonical form; raises ``ValueError`` for anything else.
        columns: Columns it is read from, the first one present.
        listing: Columns of ``|``-joined lists that hold other things too, which are passed over.
        why_not: What to add when an entry is refused; empty for most.
    """

    name: str
    parse: Callable[[str], str]
    columns: tuple[str, ...]
    listing: tuple[str, ...] = ()
    why_not: Callable[[str], str] = lambda _text: ""

    def matches(self, text: str) -> bool:
        try:
            self.parse(text)
        except ValueError:
            return False
        return True

    def refusal(self, text: str, also: str = "") -> str:
        reason = self.why_not(text)
        return f"{text[:80]!r} is not a {self.name}{f': {reason}' if reason else also}"

    def parts(self, text: str) -> list[str]:
        """The entries of a list with commas or blanks; an entry this kind knows may itself have blanks."""
        chunks = [text] if self.matches(text) else text.split(",")
        return [part for chunk in chunks for part in ([chunk] if self.matches(chunk) else chunk.split())]


def _trial_number(text: str) -> str:
    number = parse_trial_number(text)
    if number is None:
        raise ValueError(text)
    return number.value


ARTICLES = Kind("PMID, PMCID or DOI", lambda text: parse_article_identifier(text).value, ("pmid", "pmcid", "doi"))
TRIALS = Kind(
    "trial registration number",
    _trial_number,
    ("nct", "nct_id", "registry"),
    listing=("registry",),
    why_not=not_a_registration,
)


@dataclass
class Identifiers:
    """Distinct identifiers in the order given, and what has to be said about them.

    Attributes:
        without: How many input rows named none.
        together: Those that stood in one cell.
        listed: Those of a list that marks some with ``?``, as the title or abstract alone has them, without the mark.
        marked: Those with the mark.
    """

    kind: Kind = ARTICLES
    values: list[str] = field(default_factory=list)
    without: int = 0
    together: list[list[str]] = field(default_factory=list)
    listed: set[str] = field(default_factory=set)
    marked: set[str] = field(default_factory=set)

    @property
    def only_marked(self) -> list[str]:
        """The identifiers that no input names without the mark."""
        return [value for value in self.values if value in self.marked - self.listed]

    def add(self, text: str, where: str) -> None:
        value = self._parsed(text, where)
        self.together.append([value])
        self.listed.add(value)
        self.values.append(value)

    def _parsed(self, text: str, where: str) -> str:
        try:
            return self.kind.parse(text)
        except ValueError:
            raise PublicRequestError(f"{where}: {self.kind.refusal(text)}") from None

    def add_cell(self, value: str, where: str, column: str) -> None:
        """One cell of a table; an empty one is counted."""
        text = value.strip().strip('"')
        if column in self.kind.listing:
            text = "|".join(part for part in text.split("|") if self.kind.matches(part.removesuffix("?")))
        if not text:
            self.without += 1
            return
        parts = text.split("|") if column in self.kind.listing else [text]
        self.together.append([])
        for part in filter(None, parts):
            value = self._parsed(part.removesuffix("?") if column in self.kind.listing else part, where)
            (self.marked if part.endswith("?") else self.listed).add(value)
            self.together[-1].append(value)
        self.values += self.together[-1]


def read_text(source: str) -> str:
    """The text of a file, or of standard input for ``-``."""
    try:
        if source == "-":
            return sys.stdin.read().removeprefix("\ufeff")
        return Path(source).read_text(encoding="utf-8-sig")
    except (OSError, UnicodeDecodeError) as exc:
        reason = exc.strerror if isinstance(exc, OSError) else "not UTF-8 text"
        raise PublicRequestError(f"{'stdin' if source == '-' else source}: {reason}") from None


def _names_a_file(argument: str) -> bool:
    """Whether *argument* is a file or pipe; a list longer than a file name can be is none."""
    try:
        path = Path(argument)
        return path.exists() and not path.is_dir()
    except (OSError, ValueError):
        return False


def read_identifiers(arguments: Sequence[str], *, may_be_empty: bool = False, kind: Kind = ARTICLES) -> Identifiers:
    """PMIDs, PMCIDs and DOIs, or trial registration numbers, from arguments, files and ``-``.

    A file or standard input may be this command's own TSV or JSON Lines, any
    TSV or CSV with a ``pmid`` column (or else ``pmcid`` or ``doi``), or a plain list.
    Registration numbers are read from ``nct``, or else from the ``registry`` column of articles.

    Raises:
        PublicRequestError: An entry is no identifier, or the input is empty.
    """
    found = Identifiers(kind)
    for argument in arguments:
        if argument != "-" and kind.matches(argument):
            found.add(argument, "argument")
        elif argument == "-" or _names_a_file(argument):
            text = read_text(argument)
            source = "stdin" if argument == "-" else argument
            if not text.strip() and not may_be_empty:
                raise PublicRequestError(f"{source} is empty: no identifiers given")
            _read_list(text, source, found)
        elif len(parts := kind.parts(argument)) > 1:
            for part in parts:
                found.add(part, f"argument {argument[:80]!r}")
        else:
            raise PublicRequestError(kind.refusal(argument, ", and no file has that name"))
    found.values = list(dict.fromkeys(found.values))
    return found


def _read_list(text: str, source: str, found: Identifiers) -> None:
    lines = re.split(r"\r\n|\r|\n", text)
    first, second = ([line for line in lines if line.strip()] + ["", ""])[:2]
    if first.startswith("# ") and " | " in second and (own := re.search(r"(?:^|\| )(?:PMID |(?=PMC))(\w+)", second)):
        # What fulltext wrote, given to it again to search in.
        raise PublicRequestError(
            f"{source} is a saved article, not a list of identifiers: search it with grep, or name the article: {own[1]}"
        )
    if first.lstrip().startswith("{"):
        for number, line in enumerate(lines, start=1):
            if line.strip():
                _read_object(line, f"{source} line {number}", found)
        return
    delimiter = "\t" if "\t" in first else ","
    header = [name.strip().strip('"').lower() for name in first.split(delimiter)]
    if column_name := next((name for name in found.kind.columns if name in header), None):
        # A quoted CSV cell may hold a line break; this command's TSV has neither quotes nor breaks.
        csv.field_size_limit(sys.maxsize)
        body = lines[lines.index(first) + 1 :]
        reader = csv.reader(body, delimiter="\t", quoting=csv.QUOTE_NONE) if delimiter == "\t" else csv.reader(body)
        column = header.index(column_name)
        for number, row in enumerate(reader, start=lines.index(first) + 2):
            if row:
                found.add_cell(row[column] if column < len(row) else "", f"{source} line {number}", column_name)
        return
    for number, line in enumerate(lines, start=1):
        # Without a header the first column of a TSV is taken, as `cut -f1` would.
        entry = line.split("\t")[0] if "\t" in line else line
        for part in found.kind.parts(entry):
            found.add(part, f"{source} line {number}")


def _read_object(line: str, where: str, found: Identifiers) -> None:
    # Articles are only read by PMID here: every command writes it, null when unknown.
    names = found.kind.columns[:1] if found.kind is ARTICLES else found.kind.columns
    try:
        row = json.loads(line)
    except ValueError:
        raise PublicRequestError(f"{where}: not a JSON object") from None
    name = next((name for name in names if isinstance(row, dict) and name in row), None)
    if name is None:
        raise PublicRequestError(f'{where}: no "{names[0]}"')
    value = row[name]
    found.add_cell(
        "" if value is None else "|".join(map(str, value)) if isinstance(value, list) else str(value), where, name
    )


__all__ = ["ARTICLES", "TRIALS", "Identifiers", "Kind", "read_identifiers", "read_text"]
