"""``pubmed-search``: the shell command over the same services as the MCP tools.

Design: ``docs/design/SHELL_COMMAND.md``. Data goes to stdout, one record per
line; stderr gets one line that says how complete it is, plus one line per
problem, and says how far a long read has come. SIGTERM, which ``timeout`` sends,
ends the reading of records and prints what there is; it can come several times,
because ``timeout`` signals its group too and ``uvx`` passes signals on. Only a
reader that takes nothing for some seconds after it ends the writing. The
command keeps no state and never imports the MCP server.
"""

from __future__ import annotations

import asyncio
import errno
import logging
import os
import select
import signal
import sys
import time
import warnings
from _thread import start_new_thread
from collections.abc import AsyncGenerator
from contextlib import aclosing
from importlib import import_module
from io import TextIOWrapper
from itertools import chain, repeat
from typing import TYPE_CHECKING, Any, TextIO, cast

from .options import build_parser

if TYPE_CHECKING:
    import argparse
    from collections.abc import Iterable, Sequence
    from types import FrameType

    from pubmed_search.shared.progress import Progress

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
    "sources": ("sources", "sources"),
}


#: Seconds until a command says how far it is, and then between two such lines.
_PROGRESS_SECONDS = (15, 30)
#: Seconds without a line taken by the reader after which a signalled command gives up writing.
_STUCK_SECONDS = 5.0
#: The command under way, or the last one, and its event loop, for the signal handlers.
_running: tuple[Progress, asyncio.AbstractEventLoop] | None = None
#: Whether the process is this command alone, and may end while a request still hangs.
_own_process = False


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
            if _running is not None:
                # Closing the connections takes a moment, and all is known.
                _running[0].finishing = True
            return output
        finally:
            await runtime.close()


async def _watched(args: argparse.Namespace) -> int:
    """Run the command, say how far a long one is, and write its result; returns the exit code."""
    global _running

    from pubmed_search.shared.progress import Progress, current_progress

    from .output import EXIT_INCOMPLETE

    async def tell() -> None:
        seconds = 0
        for pause in chain(_PROGRESS_SECONDS, repeat(_PROGRESS_SECONDS[-1])):
            await asyncio.sleep(pause)
            seconds += pause
            if reads := progress.open_reads():
                _say(f"{seconds} s, reading {reads}")

    progress = Progress()
    current_progress.set(progress)
    _running = progress, asyncio.get_running_loop()
    told = None if args.quiet else asyncio.create_task(tell())
    try:
        output = await _run(args)
        progress.finishing = True
        progress.exit_code = _finish(args, output)
        if progress.stop.is_set() or (_own_process and progress.exit_code == EXIT_INCOMPLETE):
            # A request may still hold a worker thread, which the end of the loop would wait for.
            _leave(progress.exit_code)
        return progress.exit_code
    finally:
        if told is not None:
            told.cancel()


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

    progress = _running[0] if _running is not None else None

    def counted() -> Iterable[str]:
        for line in lines:
            yield f"{line}\n"
            if progress is not None:
                progress.written += 1

    if progress is not None:
        progress.writing = True
    try:
        stream.writelines(counted())
        stream.flush()
    except OSError as exc:
        # Python flushes stdout once more at exit; point it somewhere that accepts the rest.
        os.dup2(os.open(os.devnull, os.O_WRONLY), stream.fileno())
        # Windows reports a closed pipe as an invalid argument.
        if isinstance(exc, BrokenPipeError) or (os.name == "nt" and exc.errno == errno.EINVAL):
            return False
        raise WriteError(f"stdout could not be written: {exc.strerror}") from None
    finally:
        if progress is not None:
            progress.writing = False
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

    from .output import EXIT_INCOMPLETE, EXIT_USAGE, SourceFailedError, WriteError, check_writable, shortened

    sanitize_no_proxy_env(os.environ)
    try:
        _check_years(args)
        if args.out is not None:
            check_writable(args.out, directory=args.command == "fulltext")
        return asyncio.run(_watched(args))
    except PublicRequestError as exc:
        _say(f"error: {exc}")
        return EXIT_USAGE
    except WriteError as exc:
        _say(f"INCOMPLETE: {exc}")
        return EXIT_INCOMPLETE
    except SourceFailedError as exc:
        _say(f"INCOMPLETE: nothing written, {exc}")
        return EXIT_INCOMPLETE
    except (PubMedSearchError, ConnectionError, TimeoutError) as exc:
        _say(f"INCOMPLETE: nothing written, a source failed ({failure_reason(exc)})")
        return EXIT_INCOMPLETE
    except Exception as exc:
        _say(f"INCOMPLETE: nothing written, internal error ({type(exc).__name__}: {shortened(str(exc))})")
        return EXIT_INCOMPLETE


def _finish(args: argparse.Namespace, output: Output) -> int:
    """Write the data, then what is missing and how complete it is; returns the exit code."""
    from .output import EXIT_INCOMPLETE, HeaderLine, WriteError, write_file

    lines = cast("Iterable[str]", output.lines)
    try:
        if args.out is not None:
            files = {args.out: (lines, output.part)}
            if args.out.is_dir():
                files = {args.out / name: (part, name) for name, part in output.files.items()}
            for path, (part, _) in files.items():
                write_file(path, part)
            named = ("\t".join(["file", str(path), *output.about.get(name, ())]) for path, (_, name) in files.items())
            lines = [] if args.quiet else [*named, *output.summary]
        _write(sys.stdout, lines if _headed(args) else (line for line in lines if not isinstance(line, HeaderLine)))
    except WriteError as exc:
        _say(f"INCOMPLETE: {exc}")
        return EXIT_INCOMPLETE
    for problem in output.problems:
        _say(problem)
    if output.hint and args.out is not None and not args.quiet:
        _say(output.hint)
    if output.code == EXIT_INCOMPLETE or output.cut or not args.quiet:
        _say(("INCOMPLETE: " if output.code == EXIT_INCOMPLETE else "") + output.done)
    return output.code


def _leave(code: int) -> None:
    sys.stdout.flush()
    os._exit(code)


def _typed() -> bool:
    """Whether Ctrl-C can be meant for this process: it is in the foreground of a terminal, or cannot tell."""
    for stream in range(3):
        try:
            return os.tcgetpgrp(stream) == os.getpgrp()
        except OSError:
            continue
        except AttributeError:  # Windows, where only a keyboard sends SIGINT
            return True
    return False


def _let_finish(progress: Progress) -> None:
    """Let the result be written, however often a signal comes, unless nobody reads it."""

    def watch() -> None:
        written, since = -1, 0.0
        while True:
            if not progress.writing or progress.written != written:
                written, since = progress.written, time.monotonic()
            elif time.monotonic() - since > _STUCK_SECONDS:
                # The reader of stdout may be that of stderr, and then this line would wait for it too.
                if select.select([], [2], [], 0)[1]:
                    os.write(2, b"pubmed-search: INCOMPLETE: interrupted, and the output is no longer read\n")
                os._exit(3)
            time.sleep(0.2)

    if not progress.watched:
        progress.watched = True
        # Not threading.Thread, whose locks the interrupted code may hold.
        start_new_thread(watch, ())


def _interrupted(_signal: int, _frame: FrameType | None) -> None:
    if _running is not None:
        if _running[0].exit_code is not None:
            _leave(_running[0].exit_code)
        if _running[0].finishing and not _typed():
            _let_finish(_running[0])
            return
    # A request may still hold a worker thread that a normal exit would wait for.
    os.write(2, b"pubmed-search: interrupted\n")
    os._exit(130)


def _terminated(_signal: int, _frame: FrameType | None) -> None:
    """End with the rows there are, when they are known and only values of them are still being read."""
    reads = ""
    if _running is not None:
        progress, loop = _running
        if progress.exit_code is not None:
            _leave(progress.exit_code)
        if progress.partial and not progress.finishing:
            progress.finishing = True
            loop.call_soon_threadsafe(progress.stop.set)
        if progress.finishing:
            _let_finish(progress)
            return
        reads = progress.open_reads()
    os.write(2, f"pubmed-search: INCOMPLETE: interrupted{f' while reading {reads}' if reads else ''}\n".encode())
    os._exit(3)


def run() -> None:
    """Console entry point."""
    global _own_process

    _own_process = True
    signal.signal(signal.SIGINT, _interrupted)
    signal.signal(signal.SIGTERM, _terminated)
    # The same bytes on every platform, whatever the locale says.
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        if isinstance(stream, TextIOWrapper):
            stream.reconfigure(encoding="utf-8", newline="" if stream is sys.stdin else "\n")
    sys.exit(main())


__all__ = ["main", "run"]
