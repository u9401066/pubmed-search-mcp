"""Reads one downloaded document in a process of its own, within limits of time and memory.

Design:
    A document comes from an arbitrary host, and neither the time nor the memory a parser needs for it can be
    foreseen; a thread that hangs in one cannot be stopped. :func:`read_in_process` therefore runs this file as
    a program, which it can kill, and which limits its memory and processor time itself where the system allows.
    The program loads the reader, a file beside this one, and calls its ``read(data, *arguments)``, which returns
    a status, a fact in JSON and the text.

Maintenance:
    The program imports only the standard library here and in the readers: every import adds to each document read.
"""

from __future__ import annotations

import importlib.util
import json
import math
import os
import subprocess
import sys

_MAX_MEMORY = 2 * 1024**3


def start(reader: str, arguments: tuple[str, ...], seconds: float) -> subprocess.Popen[bytes]:
    """The process that reads the document it gets on standard input with the program file *reader*."""
    command = [json.dumps(sys.path), str(math.ceil(seconds)), reader, *arguments]
    return subprocess.Popen(  # noqa: S603 - this interpreter and files of this package
        [sys.executable, "-I", __file__, *command],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )


async def read_in_process(reader: str, data: bytes, *arguments: str, seconds: float) -> tuple[int, object, str]:
    """What the ``read`` of the file *reader* returns for *data*; a status of its own when the process died.

    Raises:
        TimeoutError: It took longer than *seconds*.
        OSError: The process could not be started.
    """
    import asyncio

    process = start(reader, arguments, seconds)
    try:
        output, _ = await asyncio.wait_for(asyncio.to_thread(process.communicate, data), seconds)
    except asyncio.TimeoutError:
        raise TimeoutError from None
    finally:
        # Also when the caller stops waiting: the process must not outlive the request.
        if process.poll() is None:
            process.kill()
    if process.returncode < 0 or not output:
        return process.returncode, None, ""
    fact, _, text = output.decode("utf-8").partition("\n")
    return process.returncode, json.loads(fact), text


def _limit_resources(seconds: int) -> None:
    try:
        import resource
    except ImportError:  # not on Windows, where only the caller's time limit holds
        return
    for name, limit in (("RLIMIT_AS", _MAX_MEMORY), ("RLIMIT_CPU", seconds)):
        try:
            resource.setrlimit(getattr(resource, name), (limit, limit))
        except (AttributeError, OSError, ValueError):
            continue


def main() -> int:
    path, seconds, reader, *arguments = sys.argv[1:]
    sys.path[:] = json.loads(path)
    _limit_resources(int(seconds))
    # A parser may print its complaints; only the text goes to the caller.
    output = os.fdopen(os.dup(1), "wb")
    os.dup2(2, 1)
    spec = importlib.util.spec_from_file_location("reader", reader)
    if spec is None or spec.loader is None:
        return 1
    module = sys.modules["reader"] = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    status, fact, text = module.read(sys.stdin.buffer.read(), *arguments)
    with output:
        output.write(f"{json.dumps(fact)}\n{text}".encode("utf-8", errors="replace"))
    return int(status)


if __name__ == "__main__":
    sys.exit(main())
