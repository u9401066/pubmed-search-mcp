"""Security regression tests for user-influenced outbound HTTP fetches."""

from __future__ import annotations

import gzip
import logging
import socket
from typing import TYPE_CHECKING

import httpx
import pytest

from pubmed_search.infrastructure.http import safe_outbound
from pubmed_search.infrastructure.http.safe_outbound import (
    OutboundResponseTooLargeError,
    SafeFetchPolicy,
    SafeOutboundError,
    UnsafeOutboundURLError,
    fetch_public_url,
    redact_url_for_log,
    validate_public_url,
)
from pubmed_search.infrastructure.sources.institutional_fetch import _probe_url
from pubmed_search.shared.async_utils import create_async_http_client

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Callable


async def _public_resolver(_host: str, _port: int) -> tuple[str, ...]:
    return ("93.184.216.34",)


@pytest.mark.parametrize(
    "url",
    [
        "http://127.0.0.1/",
        "http://169.254.169.254/latest/meta-data/",
        "http://10.0.0.1/",
        "http://172.16.0.1/",
        "http://192.168.1.1/",
        "http://0.0.0.0/",
        "http://224.0.0.1/",
        "http://[::1]/",
        "http://[fe80::1]/",
        "http://[::ffff:127.0.0.1]/",
        "http://[2002:7f00:1::]/",
        "http://[64:ff9b::7f00:1]/",
    ],
)
async def test_literal_non_public_addresses_are_rejected(url: str) -> None:
    with pytest.raises(UnsafeOutboundURLError, match="non-public"):
        await validate_public_url(url, resolver=_public_resolver)


async def test_dns_answer_must_contain_only_public_addresses() -> None:
    async def mixed_resolver(_host: str, _port: int) -> tuple[str, ...]:
        return ("93.184.216.34", "10.0.0.8")

    with pytest.raises(UnsafeOutboundURLError, match="non-public"):
        await validate_public_url("https://papers.example/article", resolver=mixed_resolver)


async def test_non_default_ports_and_credentials_are_rejected() -> None:
    with pytest.raises(UnsafeOutboundURLError, match="port"):
        await validate_public_url("https://papers.example:8443/article", resolver=_public_resolver)
    with pytest.raises(UnsafeOutboundURLError, match="credentials"):
        await validate_public_url("https://user:secret@papers.example/article", resolver=_public_resolver)


async def test_public_url_is_streamed_successfully() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.host == "93.184.216.34"
        assert request.headers["host"] == "papers.example"
        assert request.extensions["sni_hostname"] == "papers.example"
        return httpx.Response(200, content=b"bounded", request=request)

    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(transport=transport) as client:
        result = await fetch_public_url(
            "https://papers.example/article?token=secret",
            policy=SafeFetchPolicy(max_bytes=64),
            resolver=_public_resolver,
            client=client,
        )

    assert result.response.content == b"bounded"
    assert str(result.response.url) == "https://papers.example/article?token=secret"
    assert result.redirect_chain == ("https://papers.example/…",)


async def test_redirect_to_private_address_is_blocked_before_second_request() -> None:
    requested: list[tuple[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requested.append((request.url.host, request.headers["host"]))
        return httpx.Response(302, headers={"location": "http://127.0.0.1/admin"}, request=request)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(UnsafeOutboundURLError, match="non-public"):
            await fetch_public_url(
                "https://papers.example/start",
                policy=SafeFetchPolicy(max_bytes=64),
                resolver=_public_resolver,
                client=client,
            )

    assert requested == [("93.184.216.34", "papers.example")]


async def test_content_length_over_limit_is_rejected() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            headers={"content-length": "1000"},
            stream=httpx.ByteStream(b"small"),
            request=request,
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(OutboundResponseTooLargeError):
            await fetch_public_url(
                "https://papers.example/large",
                policy=SafeFetchPolicy(max_bytes=32),
                resolver=_public_resolver,
                client=client,
            )


async def test_compressed_response_is_rejected_before_decompression() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["accept-encoding"] == "identity"
        return httpx.Response(
            200,
            headers={"content-encoding": "gzip"},
            content=gzip.compress(b"not-read-as-a-compressed-body"),
            request=request,
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(safe_outbound.SafeOutboundError, match="Encoded"):
            await fetch_public_url(
                "https://papers.example/compressed",
                policy=SafeFetchPolicy(max_bytes=64),
                resolver=_public_resolver,
                client=client,
            )


class _ChunkedBody(httpx.AsyncByteStream):
    async def __aiter__(self) -> AsyncIterator[bytes]:
        yield b"a" * 20
        yield b"b" * 20


async def test_chunked_body_over_limit_is_rejected() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, stream=_ChunkedBody(), request=request)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(OutboundResponseTooLargeError):
            await fetch_public_url(
                "https://papers.example/chunked",
                policy=SafeFetchPolicy(max_bytes=32),
                resolver=_public_resolver,
                client=client,
            )


class _PrivatePeer:
    def get_extra_info(self, _name: str) -> tuple[str, int]:
        return ("127.0.0.1", 443)


async def test_connected_private_peer_is_rejected_when_transport_exposes_it() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            content=b"must not be accepted",
            extensions={"network_stream": _PrivatePeer()},
            request=request,
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(UnsafeOutboundURLError, match="peer"):
            await fetch_public_url(
                "https://papers.example/content",
                policy=SafeFetchPolicy(max_bytes=64),
                resolver=_public_resolver,
                client=client,
            )


async def test_query_secret_is_absent_from_logs_and_redirect_chain(caplog: pytest.LogCaptureFixture) -> None:
    sentinel = "TOPSECRET_QUERY_SENTINEL"
    previous_httpx = logging.getLogger("httpx").level
    previous_httpcore = logging.getLogger("httpcore").level
    try:
        caplog.set_level(logging.INFO)
        transport = httpx.MockTransport(lambda request: httpx.Response(200, content=b"ok", request=request))
        async with httpx.AsyncClient(transport=transport) as client:
            result = await fetch_public_url(
                f"https://papers.example/image.png?signature={sentinel}",
                policy=SafeFetchPolicy(max_bytes=64),
                resolver=_public_resolver,
                client=client,
            )

        assert sentinel not in caplog.text
        assert sentinel not in "".join(result.redirect_chain)
        assert redact_url_for_log(f"https://user:{sentinel}@papers.example/private/{sentinel}?x={sentinel}") == (
            "https://papers.example/…"
        )
    finally:
        logging.getLogger("httpx").setLevel(previous_httpx)
        logging.getLogger("httpcore").setLevel(previous_httpcore)


async def test_sensitive_headers_and_cookies_do_not_cross_origins() -> None:
    seen: list[tuple[str, str, str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(
            (
                request.url.host,
                request.headers["host"],
                request.headers.get("authorization", ""),
                request.headers.get("cookie", ""),
            )
        )
        if request.headers["host"] == "papers.example":
            return httpx.Response(302, headers={"location": "https://cdn.example/image.png"}, request=request)
        return httpx.Response(200, content=b"ok", request=request)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        await fetch_public_url(
            "https://papers.example/start",
            policy=SafeFetchPolicy(max_bytes=64),
            headers={"Authorization": "Bearer private", "cookie": "must-not-win=yes"},
            cookies={"session": "private"},
            resolver=_public_resolver,
            client=client,
        )

    assert seen == [
        ("93.184.216.34", "papers.example", "Bearer private", "session=private"),
        ("93.184.216.34", "cdn.example", "", ""),
    ]


async def test_response_cookies_are_not_retained_by_shared_client() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            headers={"set-cookie": "publisher_session=secret; Path=/; Secure"},
            content=b"ok",
            request=request,
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        await fetch_public_url(
            "https://papers.example/content",
            policy=SafeFetchPolicy(max_bytes=64),
            resolver=_public_resolver,
            client=client,
        )
        assert list(client.cookies.jar) == []


async def test_institutional_soft_redirect_to_private_address_is_blocked(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    requested: list[str] = []

    def fake_getaddrinfo(host: str, port: int, **_kwargs: object) -> list[tuple[object, ...]]:
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port))]

    def handler(request: httpx.Request) -> httpx.Response:
        requested.append(request.headers["host"])
        if request.headers["host"] == "doi.org":
            target = "http%3A%2F%2F127.0.0.1%2Finternal"
            return httpx.Response(
                302,
                headers={"location": f"https://linkinghub.elsevier.com/select?Redirect={target}"},
                request=request,
            )
        return httpx.Response(200, headers={"content-type": "text/html"}, content=b"<html></html>", request=request)

    monkeypatch.setattr(socket, "getaddrinfo", fake_getaddrinfo)
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        monkeypatch.setattr(safe_outbound, "get_shared_async_client", lambda: client)
        response, chain, error = await _probe_url("https://doi.org/10.1000/test")

    assert response is None
    assert error and "non-public" in error
    assert requested == ["doi.org", "linkinghub.elsevier.com"]
    assert all("127.0.0.1" not in item for item in chain)


@pytest.mark.parametrize(
    "kwargs", [{"max_bytes": float("nan")}, {"max_bytes": True}, {"max_bytes": 12, "max_redirects": 1.5}]
)
def test_outbound_limits_reject_non_integral_budgets(kwargs):
    with pytest.raises((ValueError, TypeError)):
        SafeFetchPolicy(**kwargs)


def _client_of_the_environment(
    monkeypatch: pytest.MonkeyPatch, handler: Callable[[httpx.Request], httpx.Response]
) -> httpx.AsyncClient:
    """The client the package makes, with its proxies taken from the environment, answered by *handler*."""
    client = create_async_http_client()
    client._transport = httpx.MockTransport(handler)
    client._mounts = {
        pattern: None if transport is None else httpx.MockTransport(handler)
        for pattern, transport in client._mounts.items()
    }
    monkeypatch.setattr(safe_outbound, "get_shared_async_client", lambda: client)
    return client


@pytest.mark.parametrize("trusted", [False, True])
async def test_only_a_trusted_proxy_is_given_the_hostname(trusted: bool, monkeypatch: pytest.MonkeyPatch) -> None:
    """Unset, the setting changes nothing: the checked address is connected to and a private peer is refused."""
    for name in ("no_proxy", "NO_PROXY"):
        monkeypatch.setenv(name, "")
    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:3128")
    if trusted:
        monkeypatch.setenv("PUBMED_TRUST_OUTBOUND_PROXY", "true")
    asked: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        asked.append(request.url.host)
        extensions = {"network_stream": _PrivatePeer()}
        return httpx.Response(200, content=b"text", extensions=extensions, request=request)

    policy = SafeFetchPolicy(max_bytes=64)
    async with _client_of_the_environment(monkeypatch, handler) as client:
        fetch = fetch_public_url(
            "https://papers.example/content", policy=policy, resolver=_public_resolver, client=client
        )
        if trusted:
            assert (await fetch).response.content == b"text"
        else:
            with pytest.raises(UnsafeOutboundURLError, match="peer"):
                await fetch
        assert asked == (["papers.example"] if trusted else ["93.184.216.34"])
        assert safe_outbound.untrusted_proxy_in_use() is not trusted


@pytest.mark.parametrize(
    ("url", "connects_to"),
    [
        ("https://pmc.ncbi.nlm.nih.gov/articles/PMC1/", "pmc.ncbi.nlm.nih.gov"),
        ("https://pmc-oa-opendata.s3.amazonaws.com/PMC1.1/PMC1.1.pdf", "pmc-oa-opendata.s3.amazonaws.com"),
        ("https://api.crossref.org/works/10.1/x", "api.crossref.org"),
        # The same names without TLS, their neighbours and look-alikes get no exception.
        ("http://pmc.ncbi.nlm.nih.gov/articles/PMC1/", "93.184.216.34"),
        ("https://other.s3.amazonaws.com/a.pdf", "93.184.216.34"),
        ("https://pmc.ncbi.nlm.nih.gov.example.org/a", "93.184.216.34"),
    ],
)
async def test_only_fixed_hosts_are_named_to_a_proxy_that_is_not_trusted(
    url: str, connects_to: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in ("no_proxy", "NO_PROXY"):
        monkeypatch.setenv(name, "")
    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:3128")
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:3128")
    asked: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        asked.append(request.url.host)
        if len(asked) == 1:
            return httpx.Response(302, headers={"Location": "https://papers.example/elsewhere"}, request=request)
        return httpx.Response(200, content=b"text", request=request)

    policy = SafeFetchPolicy(max_bytes=64)
    async with _client_of_the_environment(monkeypatch, handler) as client:
        await fetch_public_url(url, policy=policy, resolver=_public_resolver, client=client)
    # A redirect to another host is on its own: the proxy is given the checked address, not the name.
    assert asked == [connects_to, "93.184.216.34"]


@pytest.mark.parametrize("exempt", ["papers.example", ".example", "https://papers.example"])
async def test_a_trusted_proxy_is_not_asked_for_internal_or_exempt_hosts(
    exempt: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An entry written as a URL was not known here, but the client connects directly for it, by the unchecked name."""
    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:3128")
    monkeypatch.setenv("PUBMED_TRUST_OUTBOUND_PROXY", "true")
    monkeypatch.setenv("no_proxy", exempt)
    monkeypatch.setenv("NO_PROXY", exempt)
    asked: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        asked.append(request.url.host)
        return httpx.Response(200, content=b"text", request=request)

    async def private_resolver(_host: str, _port: int) -> tuple[str, ...]:
        return ("10.0.0.7",)

    policy = SafeFetchPolicy(max_bytes=64)
    async with _client_of_the_environment(monkeypatch, handler) as client:
        await fetch_public_url("https://papers.example/a", policy=policy, resolver=_public_resolver, client=client)
        for url in ("https://intranet.example/a", "https://metadata.google.internal/"):
            with pytest.raises(UnsafeOutboundURLError):
                await fetch_public_url(url, policy=policy, resolver=private_resolver, client=client)
    # A host exempt from the proxy is reached directly, so its checked address is used.
    assert asked == ["93.184.216.34"]


@pytest.mark.parametrize("opens", [False, True])
async def test_a_proxy_that_opens_no_checked_address_is_not_waited_for_again(
    opens: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The links of an article nobody hands out took nine of its fifteen seconds, each waiting for the same refusal."""
    for name in ("no_proxy", "NO_PROXY"):
        monkeypatch.setenv(name, "")
    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:3128")
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:3128")
    now = 100.0
    monkeypatch.setattr(safe_outbound, "_checked_addresses", safe_outbound._CheckedAddresses(lambda: now))
    asked: list[float] = []

    def handler(request: httpx.Request) -> httpx.Response:
        asked.append(request.extensions["timeout"]["connect"])
        if request.url.scheme == "http":
            return httpx.Response(403, content=b"the proxy does not allow this", request=request)
        if request.headers["host"] == "down.example" or not (opens or request.url.host == "pmc.ncbi.nlm.nih.gov"):
            raise httpx.ConnectTimeout("no answer", request=request)
        return httpx.Response(200, content=b"text", request=request)

    async with _client_of_the_environment(monkeypatch, handler) as client:

        async def opened(host: str, scheme: str = "https") -> bool:
            try:
                await fetch_public_url(
                    f"{scheme}://{host}/a",
                    policy=SafeFetchPolicy(max_bytes=64),
                    resolver=_public_resolver,
                    client=client,
                )
            except SafeOutboundError:
                return False
            return True

        # What a proxy answers over plain HTTP can be its own refusal, so it proves nothing.
        assert await opened("plain.example", "http")
        # One publisher that is down does not speak for the proxy: the next one is still asked for.
        assert not await opened("down.example")
        assert await opened("papers.example") is opens
        assert not await opened("down.example")
        assert await opened("other.example") is opens
        # The hosts the proxy is asked for by name are read all the same.
        assert await opened("pmc.ncbi.nlm.nih.gov")
        if opens:
            assert asked == [3.0, 3.0, 3.0, 20.0, 20.0, 20.0]
        else:
            assert asked == [3.0, 3.0, 3.0, 20.0]
            now += 61
            assert not await opened("papers.example")
            assert len(asked) == 5
