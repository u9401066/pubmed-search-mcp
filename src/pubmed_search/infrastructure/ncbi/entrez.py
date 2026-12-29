"""Requests to NCBI's E-utilities (https://www.ncbi.nlm.nih.gov/books/NBK25499/) and the reader of their replies.

Imported as ``Entrez``. A function sends one request and returns the open response, which the caller closes:
bytes for :func:`read`, or text when NCBI sends plain text. Nothing is retried here; the transport kernel does that.
A request names its caller by ``tool``, ``email`` and ``api_key``, given to the function or, without, set on this
module by ``base.run_entrez_callable`` for the time of one call.
"""

from __future__ import annotations

import io
import threading
import time
from typing import TYPE_CHECKING, Any
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from .entrez_xml import CorruptedXMLError, NotXMLError, read

if TYPE_CHECKING:
    from collections.abc import Iterable

_EUTILS = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/"

email: str | None = None
api_key: str | None = None
tool: str | None = None

#: NCBI asks for POST above about 200 identifiers, which are longer than this, as a long search can be.
_MAX_GET_CHARS = 1000

#: Seconds between two requests, which is just under the 3 a second NCBI allows, or the 10 with a key.
_SPACING = 0.37
_SPACING_WITH_KEY = 0.1
#: How long NCBI may stay silent before the request ends. A thread that waits for ever would keep the next request
#: from starting, and the caller has given up on this one after 45 seconds.
_SILENCE = 40.0
_spacing_lock = threading.Lock()
_next_start = 0.0


def esearch(db: str, term: str, **params: Any) -> Any:
    """The identifiers of the records that match *term*."""
    return _ask("esearch.fcgi", {"db": db, "term": term, **params})


def efetch(db: str, **params: Any) -> Any:
    """Whole records, as XML or in the text format of ``rettype``."""
    return _ask("efetch.fcgi", {"db": db, **params})


def esummary(**params: Any) -> Any:
    """Short records."""
    return _ask("esummary.fcgi", params)


def elink(**params: Any) -> Any:
    """Records linked to others; for a list of identifiers NCBI answers for each instead of for all together."""
    return _ask("elink.fcgi", params, join_ids=False)


def espell(**params: Any) -> Any:
    """The spelling that NCBI suggests."""
    return _ask("espell.fcgi", params)


def einfo(**params: Any) -> Any:
    """The fields and the size of a database."""
    return _ask("einfo.fcgi", params)


def ecitmatch(**params: Any) -> Any:
    """The PMIDs of the citations in ``bdata``, one ``journal|year|volume|page|author|key|`` a line."""
    return _ask("ecitmatch.cgi", {"retmode": "xml", **params}, keep_pipes=True)


def _ask(program: str, params: dict[str, Any], **options: bool) -> Any:
    request = _build_request(_EUTILS + program, params, **options)
    _wait_for_turn(_SPACING_WITH_KEY if params.get("api_key", api_key) else _SPACING)
    handle = urlopen(request, timeout=_SILENCE)  # noqa: S310  # nosec B310 - always the https address above
    if handle.headers.get_content_subtype() == "plain":
        return io.TextIOWrapper(handle, encoding="utf-8")
    return handle


def _build_request(url: str, params: dict[str, Any], *, join_ids: bool = True, keep_pipes: bool = False) -> Request:
    """The request for *params* and the caller's name; a parameter that is ``None`` is not sent."""
    named = {"tool": tool, "email": email, "api_key": api_key, **params}
    sent = {name: value for name, value in named.items() if value is not None}
    if join_ids and "id" in sent:
        sent["id"] = _joined(sent["id"])
    query = urlencode(sent, doseq=True)
    if keep_pipes:  # ECitMatch does not decode them
        query = query.replace("%7C", "|")
    if len(query) > _MAX_GET_CHARS:
        return Request(url, data=query.encode(), method="POST")  # noqa: S310
    return Request(f"{url}?{query}", method="GET")  # noqa: S310


def _joined(ids: int | str | Iterable[int | str]) -> str:
    if isinstance(ids, (int, str)):
        return ",".join(part.strip() for part in str(ids).split(","))
    return ",".join(map(str, ids))


def _wait_for_turn(spacing: float) -> None:
    """Sleep until *spacing* after the start of the last request; callers in several threads go one after another."""
    global _next_start
    with _spacing_lock:
        start = max(time.monotonic(), _next_start + spacing)
        _next_start = start
    time.sleep(max(0.0, start - time.monotonic()))


__all__ = [
    "CorruptedXMLError",
    "NotXMLError",
    "ecitmatch",
    "efetch",
    "einfo",
    "elink",
    "esearch",
    "espell",
    "esummary",
    "read",
]
