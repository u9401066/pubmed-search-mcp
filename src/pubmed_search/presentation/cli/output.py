"""What a command prints: records as TSV or JSON Lines, and the one line that says how complete they are."""

from __future__ import annotations

import contextlib
import json
import os
import re
import tempfile
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from pubmed_search.domain.services.publication_integrity import CAUTION_STATUSES
from pubmed_search.shared.exceptions import PublicRequestError

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator, Iterable, Mapping, Sequence

EXIT_OK, EXIT_FOUND, EXIT_USAGE, EXIT_INCOMPLETE = 0, 1, 2, 3

#: How a summary names records whose ``type`` cell is empty.
NO_TYPE = "no type (empty cell)"

#: Publication types a reader counts studies by.
_COUNTED_TAGS = ("Randomized Controlled Trial", "Meta-Analysis", "Systematic Review")

#: Tabs and everything a reader may take for the end of a line.
_BREAKS_RE = re.compile(r"[\t\n\r\v\f\x1c-\x1e\x85\u2028\u2029]+")
#: Names of this process's own open streams; no descriptor number is longer.
_OWN_STREAM_RE = re.compile(r"/dev/(?:(stdout|stderr)|fd/(\d{1,9}))")


class WriteError(Exception):
    """The data could not be written to stdout or to ``--out``."""


class SourceFailedError(Exception):
    """The one source a command needs did not answer. The text names it, the reason and what to do about it."""


@dataclass
class Output:
    """The result of one command.

    Attributes:
        lines: The data, one entry per line. An asynchronous generator is printed while it is read,
            and the other attributes are final when it ends.
        done: How complete the data is and what was run.
        summary: Printed instead of the data when it goes to a file.
        problems: One line each: what is missing, ignored or wrong.
        code: The exit code.
    """

    lines: Iterable[str] | AsyncGenerator[str]
    done: str
    summary: list[str] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)
    code: int = EXIT_OK


def cell(value: Any) -> str:
    """One TSV cell; unknown is empty and a list is joined with ``|``."""
    if value is None:
        return ""
    text = "|".join(map(str, value)) if isinstance(value, (list, tuple)) else str(value)
    return _BREAKS_RE.sub(" ", text)


def shortened(text: str, limit: int = 200) -> str:
    """The start of a long text, with its full length."""
    return text if len(text) <= limit else f"{text[:limit].rstrip()} ... ({len(text):,} characters)"


def some(items: Sequence[str], limit: int = 5) -> str:
    """The first few of a list that belongs on one line of stderr; the count stands before it."""
    return ", ".join(items[:limit]) + (", ..." if len(items) > limit else "")


def tsv_line(values: Iterable[Any]) -> str:
    return "\t".join(map(cell, values))


def table(columns: Sequence[str], rows: Iterable[Mapping[str, Any]], form: str) -> list[str]:
    """The rows as TSV with a header line, or as one JSON object per line."""
    if form == "jsonl":
        return [
            json.dumps({name: row.get(name) for name in columns}, ensure_ascii=False)
            # Legal in JSON strings, but some line readers split at them.
            .replace("\u2028", "\\u2028")
            .replace("\u2029", "\\u2029")
            .replace("\x85", "\\u0085")
            for row in rows
        ]
    return ["\t".join(columns), *(tsv_line(row.get(name) for name in columns) for row in rows)]


def chosen_columns(
    requested: str | None, default: Sequence[str], known: Sequence[str], extra: Sequence[str] = ()
) -> list[str]:
    """The columns ``--fields`` names, ``+a,b`` in addition to the default ones.

    The *extra* ones say how a record is tied to what was asked about, which is what the command
    was run for, so they are always there.
    """
    default, known = [*default, *extra], [*known, *extra]
    if requested is None:
        return default
    names = [name.strip().lower() for name in requested.removeprefix("+").split(",") if name.strip()]
    if names == ["all"]:
        return known
    # "types" for "type", "author" for "authors".
    names = [
        next((form for form in (name, f"{name}s", name.removesuffix("s")) if form in known), name) for name in names
    ]
    if unknown := [name for name in names if name not in known]:
        raise PublicRequestError(f"unknown field {', '.join(unknown)}; choose from {', '.join(known)}, or all")
    if not names:
        raise PublicRequestError("--fields names no field")
    return list(dict.fromkeys([*default, *names] if requested.startswith("+") else [*names, *extra]))


def record_summary(rows: Sequence[Mapping[str, Any]], columns: Sequence[str] = ("type",)) -> list[str]:
    """Counts by type when that column is written, and every retraction or concern, with its notice."""
    lines = [tsv_line(("records", len(rows)))]
    if "type" in columns and any("type" in row for row in rows):
        # A row without the key belongs to a record that could not be read.
        kinds = Counter(row["type"] or NO_TYPE for row in rows if "type" in row)
        lines += [tsv_line(("type", kind, count)) for kind, count in kinds.most_common()]
        if unread := sum("type" not in row for row in rows):
            lines.append(tsv_line(("type", "not read", unread)))
        # A record has one type here but several tags, so PubMed's own [pt] counts differ.
        tags = Counter(tag for row in rows for tag in row.get("pubtypes") or () if tag in _COUNTED_TAGS)
        lines += [tsv_line(("PubMed tag", tag, tags[tag])) for tag in _COUNTED_TAGS if tags[tag]]
    for row in rows:
        if row.get("integrity") in CAUTION_STATUSES:
            # Without a notice in PubMed the marks say what it has, such as where the article was republished.
            notice = "|".join(row.get("notice_pmid") or ())
            known = f"notice {notice}" if notice else "|".join(row.get("marks") or ())
            lines.append(tsv_line((row["integrity"], row["pmid"], known)))
    return lines


def check_writable(path: Path) -> None:
    """Refuse an output path before any request is made.

    Raises:
        PublicRequestError: *path* cannot be written.
    """
    if path.is_dir():
        raise PublicRequestError(f"--out {path} is a directory")
    if not path.parent.is_dir():
        raise PublicRequestError(f"--out {path}: no such directory")
    if not os.access(path if path.exists() else path.parent, os.W_OK):
        raise PublicRequestError(f"--out {path} is not writable")


def write_file(path: Path, lines: Iterable[str]) -> None:
    """Replace *path* in one step, so an interrupted command leaves no half-written file.

    Raises:
        WriteError: The file could not be written.
    """
    try:
        _replace(path, lines)
    except OSError as exc:
        raise WriteError(f"{path} could not be written: {exc.strerror}") from None


def _replace(path: Path, lines: Iterable[str]) -> None:
    if own := _OWN_STREAM_RE.fullmatch(path.as_posix()):
        # The stream itself: resolving the name gives the file behind it, which the shell may append to.
        number = {"stdout": 1, "stderr": 2}.get(own[1]) or int(own[2])
        with open(number, "w", encoding="utf-8", newline="", closefd=False) as stream:
            stream.writelines(f"{line}\n" for line in lines)
        return
    if path.exists() and not path.is_file():
        # A named pipe or a device: nothing to replace.
        with path.open("w", encoding="utf-8", newline="") as stream:
            stream.writelines(f"{line}\n" for line in lines)
        return
    target = path.resolve()
    descriptor, name = tempfile.mkstemp(dir=target.parent, prefix=f".{target.name}.")
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8", newline="") as stream:
            stream.writelines(f"{line}\n" for line in lines)
        mask = os.umask(0)
        os.umask(mask)
        Path(name).chmod(target.stat().st_mode if target.exists() else 0o666 & ~mask)
        Path(name).replace(target)
    except BaseException:
        with contextlib.suppress(OSError):
            Path(name).unlink()
        raise


__all__ = [
    "EXIT_FOUND",
    "EXIT_INCOMPLETE",
    "EXIT_OK",
    "EXIT_USAGE",
    "Output",
    "SourceFailedError",
    "WriteError",
    "cell",
    "check_writable",
    "chosen_columns",
    "record_summary",
    "shortened",
    "some",
    "table",
    "tsv_line",
    "write_file",
]
