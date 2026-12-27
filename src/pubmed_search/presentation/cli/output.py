"""What a command prints: records as TSV or JSON Lines, and the one line that says how complete they are."""

from __future__ import annotations

import contextlib
import difflib
import json
import os
import re
import tempfile
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from pubmed_search.application.records import missing_abstract
from pubmed_search.domain.services.publication_integrity import CAUTION_STATUSES
from pubmed_search.domain.value_objects.publication_types import count_publication_types
from pubmed_search.shared.exceptions import PublicRequestError

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator, Iterable, Mapping, Sequence

EXIT_OK, EXIT_FOUND, EXIT_USAGE, EXIT_INCOMPLETE = 0, 1, 2, 3

#: How a summary names records whose ``type`` cell is empty.
NO_TYPE = "no type (empty cell)"

#: Publication types a reader counts studies by.
_COUNTED_TAGS = (
    "Randomized Controlled Trial",
    "Systematic Review",
    "Meta-Analysis",
    "Review",
    "Case Reports",
)

#: Retracted and doubted records a summary names one by one.
_NAMED_NOTICES = 5

#: Tabs and everything a reader may take for the end of a line.
_BREAKS_RE = re.compile(r"[\t\n\r\v\f\x1c-\x1e\x85\u2028\u2029]+")
#: Names of this process's own open streams; no descriptor number is longer.
_OWN_STREAM_RE = re.compile(r"/dev/(?:(stdout|stderr)|fd/(\d{1,9}))")


#: What stands between the PMID and the integrity of a record in the line above its title.
_HEAD_FIELDS = ("year", "journal", "type", "first_author")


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
        about: The cells that follow the name of a file in the summary, by the ``part`` it was written for.
        hint: What the command could do next about the files; not said with ``--quiet``.
        problems: One line each: what is missing, ignored or wrong.
        part: The file that the line just given belongs to when ``--out`` is a directory.
        files: The lines of each such file.
        code: The exit code.
        cut: More was found than is written, which ``--quiet`` says too.
    """

    lines: Iterable[str] | AsyncGenerator[str]
    done: str
    summary: list[str] = field(default_factory=list)
    about: dict[str, Sequence[str]] = field(default_factory=dict)
    hint: str = ""
    problems: list[str] = field(default_factory=list)
    part: str = ""
    files: dict[str, list[str]] = field(default_factory=dict)
    code: int = EXIT_OK
    cut: bool = False


class HeaderLine(str):
    """The line that names the columns, which ``--quiet`` leaves out of stdout."""

    __slots__ = ()


def cell(value: Any) -> str:
    """One TSV cell; unknown is empty, a list is joined with ``|``, and a list of objects is JSON."""
    if value is None:
        return ""
    if isinstance(value, list) and value and isinstance(value[0], dict):
        value = json.dumps(value, ensure_ascii=False)
    text = "|".join(map(str, value)) if isinstance(value, (list, tuple)) else str(value)
    return _BREAKS_RE.sub(" ", text)


def shortened(text: str, limit: int = 200) -> str:
    """The start of a long text, with its full length."""
    return text if len(text) <= limit else f"{text[:limit].rstrip()} ... ({len(text):,} characters)"


def some(items: Sequence[str], limit: int | None = None) -> str:
    """A list on one line of stderr; the count stands before it.

    With *limit* only its start, for a list the same line says how to get in full.
    """
    return ", ".join(items[:limit]) + (", ..." if limit is not None and len(items) > limit else "")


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
    return [HeaderLine("\t".join(columns)), *(tsv_line(row.get(name) for name in columns) for row in rows)]


def readable(columns: Sequence[str], rows: Iterable[Mapping[str, Any]]) -> list[str]:
    """Each record as text to read: a head line, the title, the abstract with a line per section, and other columns.

    A record starts with ``PMID``, and an empty line parts it from the next. Nothing is shortened. A row without
    ``title`` belongs to a record that could not be read, or to none; one with ``hits`` unknown to a query not run.
    """
    lines: list[str] = []
    for row in rows:
        nothing = "not run" if "hits" in row and row["hits"] is None else "no record"
        head = [f"PMID {row['pmid']}" if row.get("pmid") else nothing]
        if "title" in row:
            head += [cell(row.get(name)) or f"no {name.replace('_', ' ')}" for name in _HEAD_FIELDS]
            head.append(f"integrity: {row['integrity']}")
        elif row.get("pmid"):
            head.append("not read")
        lines += [""] if lines else []
        lines.append(" | ".join(head))
        if "title" in row:
            lines.append(cell(row["title"]) or "no title")
            lines += map(cell, (row["abstract"] or missing_abstract(row)).split("\n"))
        for name in columns:
            if name not in {"pmid", "title", "abstract", "integrity", *_HEAD_FIELDS}:
                # Sentences, unlike PMIDs or headings, are read one by one.
                entries = row.get(name) or () if name == "match" else (row.get(name),)
                lines += [f"{name}: {text}" for text in map(cell, entries) if text]
    return lines


def chosen_columns(
    requested: str | None,
    default: Sequence[str],
    known: Sequence[str],
    extra: Sequence[str] = (),
    last: Sequence[str] = (),
) -> list[str]:
    """The columns ``--fields`` names, ``+a,b`` in addition to the default ones.

    The *extra* ones say how a record is tied to what was asked about, which is what the command
    was run for, so they are always there. ``all`` puts the *last* ones behind the others, because
    scripts read the columns of earlier versions by their position.
    """
    default, known = [*default, *extra], [*known, *extra]
    if requested is None:
        return default
    names = [name.strip().lower() for name in requested.removeprefix("+").split(",") if name.strip()]
    if names == ["all"]:
        return sorted(known, key={*last}.__contains__)
    # "types" for "type", "author" for "authors".
    names = [
        next((form for form in (name, f"{name}s", name.removesuffix("s")) if form in known), name) for name in names
    ]
    if unknown := [name for name in names if name not in known]:
        closest = [
            f"{name} (closest: {', '.join(near)})" if (near := difflib.get_close_matches(name, known)) else name
            for name in unknown
        ]
        raise PublicRequestError(f"unknown field {', '.join(closest)}; choose from {', '.join(known)}, or all")
    if not names:
        raise PublicRequestError("--fields names no field")
    return list(dict.fromkeys([*default, *names] if requested.startswith("+") else [*names, *extra]))


def record_summary(rows: Sequence[Mapping[str, Any]], columns: Sequence[str] = ("type",)) -> list[str]:
    """Counts by type when that column is written, and the retractions and concerns.

    Each is named with its notice; many of them are counted when the written column ``integrity`` marks them.
    """
    lines = [tsv_line(("records", len({row["pmid"] for row in rows if row.get("pmid")})))]
    if "type" in columns and any("type" in row for row in rows):
        # A row without the key belongs to a record that could not be read.
        read = {row["pmid"]: row for row in rows if "type" in row}
        kinds = Counter(row["type"] or NO_TYPE for row in read.values())
        if unread := len({row["pmid"] for row in rows if row.get("pmid") and "type" not in row}):
            kinds["not read"] = unread
        lines.append(tsv_line(("type", _counts(kinds.most_common()))))
        # A record has one type here but several tags, and PubMed counts a narrower tag under the broader one too.
        # Only types that some row has are counted, so one more row, taken off again, names them all.
        found, _includes = count_publication_types(
            [_COUNTED_TAGS, *(row.get("pubtypes") or () for row in read.values())]
        )
        if tags := [(tag, found[tag] - 1) for tag in _COUNTED_TAGS if found[tag] > 1]:
            lines.append(tsv_line(("PubMed [pt] count", _counts(tags))))
    noted = {row["pmid"]: row for row in rows if row.get("integrity") in CAUTION_STATUSES}
    if len(noted) > _NAMED_NOTICES and "integrity" in columns:
        kinds = Counter(row["integrity"] for row in noted.values())
        return [*lines, tsv_line(("integrity", f"{_counts(kinds.most_common())} (marked in column integrity)"))]
    for row in noted.values():
        # Without a notice in PubMed the marks say what it has, such as where the article was republished.
        notice = "|".join(row.get("notice_pmid") or ())
        known = f"notice {notice}" if notice else "|".join(row.get("marks") or ())
        lines.append(tsv_line((row["integrity"], row["pmid"], known)))
    return lines


def _counts(items: Iterable[tuple[str, int]]) -> str:
    return " | ".join(f"{name} {count}" for name, count in items)


def check_writable(path: Path, *, directory: bool = False) -> None:
    """Refuse an output path before any request is made.

    Args:
        path: Where the data goes.
        directory: Whether the command writes several files, so that *path* may be a directory.

    Raises:
        PublicRequestError: *path* cannot be written.
    """
    if path.is_dir():
        if directory:
            if os.access(path, os.W_OK | os.X_OK):
                return
            raise PublicRequestError(f"--out {path} is not writable")
        raise PublicRequestError(f"--out {path} is a directory")
    if not path.parent.is_dir():
        raise PublicRequestError(f"--out {path}: no such directory")
    if not os.access(path if path.exists() else path.parent, os.W_OK):
        raise PublicRequestError(f"--out {path} is not writable")


def make_directory(path: Path) -> None:
    """Create the directory that several files go to, unless it is there.

    Raises:
        PublicRequestError: It cannot be created.
    """
    try:
        path.mkdir(exist_ok=True)
    except OSError as exc:
        raise PublicRequestError(f"--out {path}: no such directory, and it cannot be made: {exc.strerror}") from None


def write_image(path: Path, data: bytes) -> None:
    """Write an image file.

    Raises:
        WriteError: The file could not be written.
    """
    try:
        path.write_bytes(data)
    except OSError as exc:
        raise WriteError(f"{path} could not be written: {exc.strerror}") from None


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
    "HeaderLine",
    "Output",
    "SourceFailedError",
    "WriteError",
    "cell",
    "check_writable",
    "chosen_columns",
    "make_directory",
    "readable",
    "record_summary",
    "shortened",
    "some",
    "table",
    "tsv_line",
    "write_file",
    "write_image",
]
