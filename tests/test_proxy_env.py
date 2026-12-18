"""Bracketed IPv6 entries in NO_PROXY must not break httpx clients.

Some hosts export ``NO_PROXY=localhost,127.0.0.1,::1,[::1]``.
``httpx`` raises ``InvalidURL: Invalid port: ':1]'`` for the
bracketed entry when a client is created, which made every
``unified_search`` call fail before any source was contacted.
"""

from __future__ import annotations

import os

import httpx
import pytest

from pubmed_search.api import PubMedSearchClient
from pubmed_search.shared.async_utils import create_async_http_client
from pubmed_search.shared.proxy_env import sanitize_no_proxy_env, sanitize_no_proxy_value


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("localhost,127.0.0.1,::1,[::1]", "localhost,127.0.0.1,::1,::1"),
        ("[::1]", "::1"),
        ("[::1]:8080", "::1:8080"),
        ("[fd8b:4f84:7d32:99::1]", "fd8b:4f84:7d32:99::1"),
        (" localhost , [::1] , .example.com ", "localhost,::1,.example.com"),
        ("localhost,127.0.0.1", "localhost,127.0.0.1"),
        ("*", "*"),
        ("", ""),
    ],
)
def test_sanitize_no_proxy_value_unwraps_bracketed_ipv6(value: str, expected: str) -> None:
    assert sanitize_no_proxy_value(value) == expected


def test_sanitize_no_proxy_env_rewrites_both_cases() -> None:
    env = {
        "NO_PROXY": "localhost,[::1]",
        "no_proxy": "localhost,[::1]",
        "HTTPS_PROXY": "http://proxy.example:3128",
    }

    sanitize_no_proxy_env(env)

    assert env == {
        "NO_PROXY": "localhost,::1",
        "no_proxy": "localhost,::1",
        "HTTPS_PROXY": "http://proxy.example:3128",
    }


def test_sanitize_no_proxy_env_leaves_clean_values_unchanged() -> None:
    env = {"NO_PROXY": "localhost, 127.0.0.1"}

    sanitize_no_proxy_env(env)

    assert env == {"NO_PROXY": "localhost, 127.0.0.1"}


def test_httpx_client_accepts_sanitized_no_proxy(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NO_PROXY", "localhost,127.0.0.1,::1,[::1]")
    monkeypatch.setenv("no_proxy", "localhost,127.0.0.1,::1,[::1]")

    with pytest.raises(httpx.InvalidURL):
        httpx.AsyncClient()

    sanitize_no_proxy_env(os.environ)

    client = httpx.AsyncClient()
    assert client is not None


def test_the_sdk_client_cleans_no_proxy_before_its_http_clients_exist(monkeypatch: pytest.MonkeyPatch) -> None:
    # The SDK is the library entry point; the shared factory stays free of
    # environment access (inner layers do not read os.environ).
    monkeypatch.setenv("NO_PROXY", "localhost,[::1]")
    monkeypatch.setenv("no_proxy", "localhost,[::1]")

    PubMedSearchClient()

    assert os.environ["NO_PROXY"] == "localhost,::1"
    client = create_async_http_client()

    assert client is not None
