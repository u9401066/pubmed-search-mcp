"""Proxy environment compatibility for HTTP clients.

Some hosts export ``NO_PROXY`` with bracketed IPv6 literals, for
example ``localhost,127.0.0.1,::1,[::1]``. ``httpx`` parses that
value when a client is created with ``trust_env`` enabled and raises
``InvalidURL: Invalid port: ':1]'`` for the bracketed entry, which
made every outbound search fail before any source was contacted.

Unwrapping the brackets preserves the entry. ``httpx`` accepts the
bare IPv6 form, so ``[::1]`` becomes ``::1`` and ``[::1]:8080``
becomes ``::1:8080``. Other entries are left unchanged.

This module stays pure: callers pass ``os.environ`` in, because inner layers
do not read the environment. ``pubmed_search.infrastructure`` registers the
cleanup with the shared HTTP client factory, so it runs before every client
is created; process entry points also run it once at startup.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import MutableMapping

_BRACKETED_ENTRY = re.compile(r"^\[(?P<host>[^\]]+)\](?P<suffix>:\d+)?$")


def sanitize_no_proxy_value(value: str) -> str:
    """Return a ``NO_PROXY`` value with bracketed IPv6 entries unwrapped."""
    entries: list[str] = []
    for raw_entry in value.split(","):
        entry = raw_entry.strip()
        if not entry:
            continue
        match = _BRACKETED_ENTRY.match(entry)
        if match:
            entry = f"{match.group('host')}{match.group('suffix') or ''}"
        entries.append(entry)
    return ",".join(entries)


def sanitize_no_proxy_env(env: MutableMapping[str, str]) -> None:
    """Rewrite ``NO_PROXY`` and ``no_proxy`` in ``env`` in place when they need it.

    Entry points call this with ``os.environ`` before any ``httpx`` client
    is created. Values without bracketed entries are left byte for byte
    unchanged.
    """
    for key in ("NO_PROXY", "no_proxy"):
        value = env.get(key)
        if not value or "[" not in value:
            continue
        sanitized = sanitize_no_proxy_value(value)
        if sanitized != value:
            env[key] = sanitized


__all__ = ["sanitize_no_proxy_env", "sanitize_no_proxy_value"]
