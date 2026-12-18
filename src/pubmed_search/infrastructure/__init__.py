"""
Infrastructure layer public exports.

Exports are lazy so importing a subpackage such as ``infrastructure.ncbi`` does
not also load optional citation-export HTTP/client dependencies.
"""

from __future__ import annotations

import os
from importlib import import_module
from typing import Any

from pubmed_search.shared.async_utils import register_http_client_preparer
from pubmed_search.shared.proxy_env import sanitize_no_proxy_env


def _clean_no_proxy() -> None:
    sanitize_no_proxy_env(os.environ)


# Every outbound client (source clients, NCBI and iCite helpers, the shared
# pool) is created through the shared factory, which must not read the
# environment. Infrastructure may, so importing any infrastructure module
# registers the NO_PROXY cleanup there. Root exports, scripts that call
# create_server() and library code that skips the SDK are covered too.
register_http_client_preparer("no_proxy", _clean_no_proxy)

_LAZY_EXPORTS: dict[str, tuple[str, str]] = {
    "LiteratureSearcher": ("pubmed_search.infrastructure.ncbi", "LiteratureSearcher"),
    "SearchStrategy": ("pubmed_search.infrastructure.ncbi", "SearchStrategy"),
    "NCBICitationExporter": ("pubmed_search.infrastructure.ncbi.citation_exporter", "NCBICitationExporter"),
}

__all__ = list(_LAZY_EXPORTS)


def __getattr__(name: str) -> Any:
    try:
        module_name, attr_name = _LAZY_EXPORTS[name]
    except KeyError as exc:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}") from exc

    value = getattr(import_module(module_name), attr_name)
    globals()[name] = value
    return value


def __dir__() -> list[str]:
    return sorted([*globals(), *_LAZY_EXPORTS])
