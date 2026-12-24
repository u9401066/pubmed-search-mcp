"""Read identifiers and text from arguments, files and standard input."""

from __future__ import annotations

import csv
import json
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

from pubmed_search.domain.value_objects.article_identifiers import IdentifierValidationError, parse_article_identifier
from pubmed_search.shared.exceptions import PublicRequestError

if TYPE_CHECKING:
    from collections.abc import Sequence


@dataclass
class Identifiers:
    """Distinct identifiers in the order given, and how many input rows named none."""

    values: list[str] = field(default_factory=list)
    without: int = 0

    def add(self, text: str, where: str) -> None:
        try:
            self.values.append(parse_article_identifier(text).value)
        except IdentifierValidationError:
            raise PublicRequestError(f"{where}: {text[:80]!r} is not a PMID, PMCID or DOI") from None


def read_text(source: str) -> str:
    """The text of a file, or of standard input for ``-``."""
    try:
        if source == "-":
            return sys.stdin.read().removeprefix("\ufeff")
        return Path(source).read_text(encoding="utf-8-sig")
    except (OSError, UnicodeDecodeError) as exc:
        reason = exc.strerror if isinstance(exc, OSError) else "not UTF-8 text"
        raise PublicRequestError(f"{'stdin' if source == '-' else source}: {reason}") from None


def read_identifiers(arguments: Sequence[str], *, may_be_empty: bool = False) -> Identifiers:
    """PMIDs, PMCIDs and DOIs from arguments, files and ``-``.

    A file or standard input may be this command's own TSV or JSON Lines, any
    TSV or CSV with a ``pmid`` column (or else ``pmcid`` or ``doi``), or a plain list.

    Raises:
        PublicRequestError: An entry is no identifier, or the input is empty.
    """
    found = Identifiers()
    for argument in arguments:
        if argument != "-" and _is_identifier(argument):
            found.add(argument, "argument")
        elif argument == "-" or (Path(argument).exists() and not Path(argument).is_dir()):
            text = read_text(argument)
            source = "stdin" if argument == "-" else argument
            if not text.strip() and not may_be_empty:
                raise PublicRequestError(f"{source} is empty: no identifiers given")
            _read_list(text, source, found)
        elif len(parts := argument.replace(",", " ").split()) > 1:
            for part in parts:
                found.add(part, "argument")
        else:
            raise PublicRequestError(f"{argument!r} is not a PMID, PMCID or DOI, and no file has that name")
    found.values = list(dict.fromkeys(found.values))
    return found


def _is_identifier(text: str) -> bool:
    try:
        parse_article_identifier(text)
    except IdentifierValidationError:
        return False
    return True


def _read_list(text: str, source: str, found: Identifiers) -> None:
    lines = re.split(r"\r\n|\r|\n", text)
    first = next((line for line in lines if line.strip()), "")
    if first.lstrip().startswith("{"):
        for number, line in enumerate(lines, start=1):
            if line.strip():
                _add_cell(_json_pmid(line, f"{source} line {number}"), f"{source} line {number}", found)
        return
    delimiter = "\t" if "\t" in first else ","
    header = [name.strip().strip('"').lower() for name in first.split(delimiter)]
    if column_name := next((name for name in ("pmid", "pmcid", "doi") if name in header), None):
        # A quoted CSV cell may hold a line break; this command's TSV has neither quotes nor breaks.
        csv.field_size_limit(sys.maxsize)
        body = lines[lines.index(first) + 1 :]
        reader = csv.reader(body, delimiter="\t", quoting=csv.QUOTE_NONE) if delimiter == "\t" else csv.reader(body)
        column = header.index(column_name)
        for number, row in enumerate(reader, start=lines.index(first) + 2):
            if row:
                _add_cell(row[column] if column < len(row) else "", f"{source} line {number}", found)
        return
    for number, line in enumerate(lines, start=1):
        # Without a header the first column of a TSV is taken, as `cut -f1` would.
        entry = line.split("\t")[0] if "\t" in line else line
        parts = [entry] if _is_identifier(entry) else entry.replace(",", " ").split()
        for part in filter(str.strip, parts):
            found.add(part, f"{source} line {number}")


def _json_pmid(line: str, where: str) -> str:
    try:
        row = json.loads(line)
    except ValueError:
        raise PublicRequestError(f"{where}: not a JSON object") from None
    if not isinstance(row, dict) or "pmid" not in row:
        raise PublicRequestError(f'{where}: no "pmid"')
    return "" if row["pmid"] is None else str(row["pmid"])


def _add_cell(value: str, where: str, found: Identifiers) -> None:
    if value.strip().strip('"'):
        found.add(value.strip().strip('"'), where)
    else:
        found.without += 1


__all__ = ["Identifiers", "read_identifiers", "read_text"]
