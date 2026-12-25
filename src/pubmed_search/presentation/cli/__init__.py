"""``pubmed-search``: the shell command over the same services as the MCP tools.

Design: ``docs/design/SHELL_COMMAND.md``. Data goes to stdout, one record per
line; stderr gets one line that says how complete it is, plus one line per
problem. The command keeps no state and never imports the MCP server.
"""

from __future__ import annotations

import asyncio
import errno
import logging
import os
import signal
import sys
import warnings
from collections.abc import AsyncGenerator
from contextlib import aclosing
from importlib import import_module
from io import TextIOWrapper
from typing import TYPE_CHECKING, Any, TextIO, cast

from .options import build_parser

if TYPE_CHECKING:
    import argparse
    from collections.abc import Iterable, Sequence
    from types import FrameType

    from .output import Output

_COMMANDS = {
    "search": ("search", "search"),
    "fetch": ("records", "fetch"),
    "citing": ("records", "links"),
    "refs": ("records", "links"),
    "similar": ("records", "links"),
    "shared": ("linked", "shared"),
    "expand": ("linked", "expand"),
    "count": ("strategy", "count"),
    "fulltext": ("fulltext", "fulltext"),
    "trials": ("trials", "trials"),
    "mesh": ("mesh", "mesh"),
    "check-refs": ("references", "check_refs"),
    "check-quotes": ("references", "check_quotes"),
    "fields": ("fields", "fields"),
}


def _say(text: str) -> None:
    line = " ".join(text.split())
    sys.stderr.write(f"pubmed-search: {line}\n")


async def _run(args: argparse.Namespace) -> Output:
    from pydantic import ValidationError

    from pubmed_search.infrastructure.cache.record_cache import build_record_cache
    from pubmed_search.infrastructure.ncbi import LiteratureSearcher
    from pubmed_search.infrastructure.sources.runtime import SourceRuntime, bind_source_runtime
    from pubmed_search.shared.async_utils import bind_shared_async_client_runtime
    from pubmed_search.shared.exceptions import PublicRequestError
    from pubmed_search.shared.settings import load_settings

    module, name = _COMMANDS[args.command]
    command = getattr(import_module(f".{module}", __package__), name)
    try:
        settings = load_settings()
    except ValidationError as exc:
        names = ", ".join(dict.fromkeys(str(error["loc"][0]) for error in exc.errors()))
        raise PublicRequestError(f"environment variable {names} has an invalid value") from None
    searcher = LiteratureSearcher(email=settings.ncbi_email, api_key=settings.ncbi_api_key)
    shared = settings.data_dir  # tenant-ok: only the cache of public PubMed records, which every tenant shares
    searcher.use_record_cache(build_record_cache(settings, shared))
    runtime = SourceRuntime(contact_email=settings.ncbi_email if "ncbi_email" in settings.model_fields_set else None)
    with bind_source_runtime(runtime), bind_shared_async_client_runtime(runtime.shared_http):
        try:
            output = cast("Output", await command(args, searcher))
            if isinstance(output.lines, AsyncGenerator):
                output.lines = await _streamed(output, output.lines, to_stdout=args.out is None, headed=_headed(args))
            return output
        finally:
            await runtime.close()


def _headed(args: argparse.Namespace) -> bool:
    """Whether the column names are written: always into a file, which has to stand for itself."""
    return args.out is not None or not args.quiet


async def _streamed(output: Output, lines: AsyncGenerator[str], *, to_stdout: bool, headed: bool) -> list[str]:
    """Print each line as it comes, so an interrupted command leaves what it had; or collect them."""
    from .output import HeaderLine

    collected: list[str] = []
    async with aclosing(lines):
        async for line in lines:
            if not headed and isinstance(line, HeaderLine):
                continue
            if not to_stdout:
                collected.append(line)
                output.files.setdefault(output.part, []).append(line)
            elif not _write(sys.stdout, [line]):
                break
    return collected


def _write(stream: TextIO, lines: Any) -> bool:
    """Print; ``False`` when the reader (``| head``) has gone, which is no error.

    Raises:
        WriteError: The output could not be written, for example to a full disk.
    """
    from .output import WriteError

    try:
        stream.writelines(f"{line}\n" for line in lines)
        stream.flush()
    except OSError as exc:
        # Python flushes stdout once more at exit; point it somewhere that accepts the rest.
        os.dup2(os.open(os.devnull, os.O_WRONLY), stream.fileno())
        # Windows reports a closed pipe as an invalid argument.
        if isinstance(exc, BrokenPipeError) or (os.name == "nt" and exc.errno == errno.EINVAL):
            return False
        raise WriteError(f"stdout could not be written: {exc.strerror}") from None
    return True


def main(argv: Sequence[str] | None = None) -> int:
    """Run one command and return its exit code; library logs and warnings stay out of its output."""
    from pubmed_search import __version__

    args = build_parser(__version__).parse_args(argv)
    disabled = logging.root.manager.disable
    logging.disable(logging.CRITICAL)
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            return _execute(args)
    finally:
        logging.disable(disabled)


def _check_years(args: argparse.Namespace) -> None:
    from pubmed_search.shared.exceptions import PublicRequestError

    since, until = getattr(args, "since", None), getattr(args, "until", None)
    if since and until and since > until:
        raise PublicRequestError(f"--since {since} is after --until {until}")


def _execute(args: argparse.Namespace) -> int:
    from pubmed_search.application.records import failure_reason
    from pubmed_search.shared.exceptions import PublicRequestError, PubMedSearchError
    from pubmed_search.shared.proxy_env import sanitize_no_proxy_env

    from .output import (
        EXIT_INCOMPLETE,
        EXIT_USAGE,
        HeaderLine,
        SourceFailedError,
        WriteError,
        check_writable,
        write_file,
    )

    sanitize_no_proxy_env(os.environ)
    try:
        _check_years(args)
        if args.out is not None:
            check_writable(args.out, directory=args.command == "fulltext")
        output = asyncio.run(_run(args))
        lines = cast("Iterable[str]", output.lines)
        if args.out is not None:
            files = {args.out: lines}
            if args.out.is_dir():
                files = {args.out / name: part for name, part in output.files.items()}
            for path, part in files.items():
                write_file(path, part)
            lines = [] if args.quiet else [*(f"file\t{path}" for path in files), *output.summary]
        _write(sys.stdout, lines if _headed(args) else (line for line in lines if not isinstance(line, HeaderLine)))
    except PublicRequestError as exc:
        _say(f"error: {exc}")
        return EXIT_USAGE
    except WriteError as exc:
        _say(f"INCOMPLETE: {exc}")
        return EXIT_INCOMPLETE
    except SourceFailedError as exc:
        _say(f"INCOMPLETE: nothing written, {exc}")
        return EXIT_INCOMPLETE
    except (PubMedSearchError, OSError) as exc:
        _say(f"INCOMPLETE: nothing written, a source failed ({failure_reason(exc)})")
        return EXIT_INCOMPLETE
    except Exception as exc:
        _say(f"INCOMPLETE: nothing written, internal error ({type(exc).__name__}: {exc})")
        return EXIT_INCOMPLETE
    for problem in output.problems:
        _say(problem)
    if output.code == EXIT_INCOMPLETE or output.cut or not args.quiet:
        _say(("INCOMPLETE: " if output.code == EXIT_INCOMPLETE else "") + output.done)
    return output.code


def _interrupted(_signal: int, _frame: FrameType | None) -> None:
    # A request may still hold a worker thread that a normal exit would wait for.
    os.write(2, b"pubmed-search: interrupted\n")
    os._exit(130)


def run() -> None:
    """Console entry point."""
    signal.signal(signal.SIGINT, _interrupted)
    # The same bytes on every platform, whatever the locale says.
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        if isinstance(stream, TextIOWrapper):
            stream.reconfigure(encoding="utf-8", newline="" if stream is sys.stdin else "\n")
    sys.exit(main())


__all__ = ["main", "run"]
