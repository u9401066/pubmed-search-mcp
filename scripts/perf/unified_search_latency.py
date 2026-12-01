"""Offline unified_search latency, CPU and context-size baseline.

Every upstream is a stand-in with a configurable round-trip latency, so the
numbers describe this package's own overhead and scheduling, not provider
speed. Primary search adapters and the PubMed provider page are replaced at
their ports; every other HTTP call (PubTator, CrossRef, Unpaywall, ...) goes
through the real clients into a fixed-latency httpx transport that records a
request timeline. External sockets are blocked.

What it reports:

* ``search``: wall/CPU time of one ``unified_search`` per upstream latency,
  plus the HTTP timeline (when each stand-in request started and finished).
* ``session_growth``: CPU and session-file size of the Nth search in the same
  session, to expose per-search persistence cost that grows with history.
* ``context``: ``tools/list`` and server-instruction sizes.

Not covered: NCBI's own E-utilities transport (the PubMed page is replaced
above it), real network/TLS latency, model time and process startup.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import platform
import socket
import statistics
import subprocess
import sys
import time
from contextlib import ExitStack, contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import TYPE_CHECKING, Any
from unittest.mock import patch

import httpx
from mcp import Client

from pubmed_search.application.search.source_models import SourceSearchPage
from pubmed_search.domain.entities.article import UnifiedArticle
from pubmed_search.infrastructure.cache.entity_cache import reset_entity_cache
from pubmed_search.infrastructure.sources import unified_broker
from pubmed_search.presentation.mcp_server.server import create_server, get_container
from pubmed_search.shared.source_contracts import SourceAdapterResult

if TYPE_CHECKING:
    from collections.abc import Iterator

ROOT = Path(__file__).resolve().parents[2]
QUERY = "propofol versus dexmedetomidine sedation and delirium in mechanically ventilated ICU patients"
SESSION_CHECKPOINTS = (1, 10, 20, 40)


def block_network(event: str, args: tuple[Any, ...]) -> None:
    """Fail closed if any code path escapes the stand-ins."""
    if event == "socket.getaddrinfo" or (
        event == "socket.connect" and args[0].family != getattr(socket, "AF_UNIX", None)
    ):
        raise RuntimeError("unified_search latency benchmark forbids external networking")


class Clock:
    """Shared monotonic origin, timeline and concurrency gauge for stand-ins."""

    def __init__(self, latency: float) -> None:
        self.latency = latency
        self.origin = time.perf_counter()
        self.events: list[dict[str, Any]] = []
        self.active = 0
        self.peak = 0

    def now(self) -> float:
        return time.perf_counter() - self.origin

    @contextmanager
    def span(self, kind: str, target: str) -> Iterator[None]:
        start = self.now()
        self.active += 1
        self.peak = max(self.peak, self.active)
        try:
            yield
        finally:
            self.active -= 1
            self.events.append(
                {"kind": kind, "target": target, "start_s": round(start, 3), "end_s": round(self.now(), 3)}
            )


def _pubmed_rows(query: str, count: int, salt: int) -> list[dict[str, Any]]:
    seed = abs(hash((query, salt))) % 1_000_000
    return [
        {
            "pmid": str(30_000_000 + seed * 100 + index),
            "title": f"Stand-in PubMed article {index} for {query[:40]}",
            "authors": ["Example A", "Example B"],
            "journal": "Offline Journal",
            "year": str(2015 + index % 10),
            "doi": f"10.9999/pubmed.{seed}.{index}",
            "abstract": "Background. " + "Stand-in abstract text. " * 20,
        }
        for index in range(count)
    ]


def install_stand_ins(stack: ExitStack, searcher: Any, clock: Clock, rows: int) -> None:
    """Replace provider ports and HTTP transport with fixed-latency stand-ins."""
    salt = [0]

    async def search_page(query: str, limit: int = 10, **_kwargs: Any) -> SourceSearchPage[dict[str, Any]]:
        salt[0] += 1
        with clock.span("adapter", "pubmed"):
            await asyncio.sleep(clock.latency)
        items = _pubmed_rows(query, min(limit, rows), salt[0])
        return SourceSearchPage(source="pubmed", query=query, total=rows * 20, items=items)

    stack.enter_context(patch.object(searcher, "search_page", search_page))

    def make_adapter(source: str) -> Any:
        async def adapter(
            query: str, limit: int, _min_year: int | None, _max_year: int | None, options: dict[str, Any]
        ) -> SourceAdapterResult[UnifiedArticle]:
            salt[0] += 1
            with clock.span("adapter", source):
                await asyncio.sleep(clock.latency)
            items = [
                UnifiedArticle(
                    title=f"Stand-in {source} article {index}",
                    primary_source=source,
                    doi=f"10.9999/{source}.{salt[0]}.{index}",
                    year=2016 + index % 9,
                    abstract="Stand-in abstract text. " * 20,
                )
                for index in range(min(limit, rows))
            ]
            return SourceAdapterResult(
                source=source,
                operation="search",
                items=items,
                total_count=rows * 20,
                metadata={
                    "total_available": rows * 20,
                    "requested_mode": str(options.get("_retrieval_mode", "auto")),
                    "provider_mode": "keyword",
                    "logical_query": query,
                    "physical_query": query,
                    "query_executed": True,
                    "warnings": [],
                },
            )

        return adapter

    for source, name in unified_broker._DEFAULT_SEARCH_ADAPTER_NAMES.items():  # noqa: SLF001 - documented test seam
        if source != "pubmed":
            stack.enter_context(patch.object(unified_broker, name, make_adapter(source)))

    async def handle(_transport: Any, request: httpx.Request) -> httpx.Response:
        host = request.url.host
        with clock.span("http", host):
            await asyncio.sleep(clock.latency)
        if "pubtator" in str(request.url) and "autocomplete" in str(request.url):
            term = request.url.params.get("query", "term")
            # The live autocomplete endpoint answers with a top-level array.
            body = [
                {
                    "_id": f"@CHEMICAL_{term}",
                    "biotype": "chemical",
                    "db_id": "D000001",
                    "db": "ncbi_mesh",
                    "name": term.title(),
                    "match": f"Matched on name <m>{term}</m>",
                }
            ]
            return httpx.Response(200, json=body, request=request)
        return httpx.Response(404, json={"status": "not found"}, request=request)

    stack.enter_context(patch.object(httpx.AsyncHTTPTransport, "handle_async_request", handle))


def _call_text(result: Any) -> str:
    if result.is_error:
        raise RuntimeError(f"unified_search failed: {result.content}")
    return "".join(item.text for item in result.content if item.type == "text")


async def timed_call(client: Client, arguments: dict[str, Any]) -> tuple[float, float, int]:
    cpu = time.process_time()
    wall = time.perf_counter()
    text = _call_text(await client.call_tool("unified_search", arguments))
    return time.perf_counter() - wall, time.process_time() - cpu, len(text.encode())


def session_file_bytes(data_dir: Path) -> int:
    files = [path for path in data_dir.rglob("*.json") if "session" in path.name or "session" in str(path.parent)]
    return max((path.stat().st_size for path in files), default=0)


async def measure(latencies: list[float], repeats: int, rows: int, limit: int, growth: int) -> dict[str, Any]:
    report: dict[str, Any] = {"search": {}, "session_growth": {}}
    arguments = {"query": QUERY, "limit": limit}
    for latency in latencies:
        with TemporaryDirectory(prefix="pubmed-unified-latency-") as temporary, ExitStack() as stack:
            stack.enter_context(patch.dict(os.environ, _environment(temporary)))
            server = create_server(email="benchmark@example.invalid", data_dir=temporary, mode="local")
            clock = Clock(latency)
            install_stand_ins(stack, get_container(server).searcher(), clock, rows)
            async with Client(server) as client:
                # Cold: empty PubTator entity cache and a new session.
                reset_entity_cache()
                clock.origin = time.perf_counter()
                cold_wall, cold_cpu, _size = await timed_call(client, arguments)
                cold_timeline = sorted(clock.events, key=lambda event: event["start_s"])
                walls: list[float] = []
                cpus: list[float] = []
                sizes: list[int] = []
                timelines: list[list[dict[str, Any]]] = []
                for _ in range(repeats):
                    clock.events.clear()
                    clock.origin = time.perf_counter()
                    wall, cpu, size = await timed_call(client, {**arguments, "query": f"{QUERY} {len(walls)}"})
                    walls.append(wall)
                    cpus.append(cpu)
                    sizes.append(size)
                    timelines.append(sorted(clock.events, key=lambda event: event["start_s"]))
                report["search"][f"{latency:g}s"] = {
                    "upstream_latency_s": latency,
                    "cold_wall_s": round(cold_wall, 3),
                    "cold_cpu_s": round(cold_cpu, 3),
                    "cold_upstream_calls": len(cold_timeline),
                    "cold_timeline": cold_timeline,
                    "wall_p50_s": round(statistics.median(walls), 3),
                    "cpu_p50_s": round(statistics.median(cpus), 3),
                    "wait_share_p50": round(1 - statistics.median(cpus) / statistics.median(walls), 3)
                    if statistics.median(walls)
                    else 0.0,
                    "response_bytes_p50": int(statistics.median(sizes)),
                    "upstream_calls": len(timelines[-1]),
                    "peak_concurrent_upstream": clock.peak,
                    "timeline_last_run": timelines[-1],
                }
    with TemporaryDirectory(prefix="pubmed-unified-growth-") as temporary, ExitStack() as stack:
        stack.enter_context(patch.dict(os.environ, _environment(temporary)))
        server = create_server(email="benchmark@example.invalid", data_dir=temporary, mode="local")
        install_stand_ins(stack, get_container(server).searcher(), Clock(0.0), rows)
        async with Client(server) as client:
            for index in range(1, growth + 1):
                _wall, cpu, _size = await timed_call(client, {**arguments, "query": f"{QUERY} growth {index}"})
                if index in SESSION_CHECKPOINTS or index == growth:
                    report["session_growth"][str(index)] = {
                        "cpu_s": round(cpu, 3),
                        "session_file_bytes": session_file_bytes(Path(temporary)),
                    }
    return report


async def context_size() -> dict[str, Any]:
    with TemporaryDirectory(prefix="pubmed-context-") as temporary, patch.dict(os.environ, _environment(temporary)):
        server = create_server(email="benchmark@example.invalid", data_dir=temporary, mode="local")
        async with Client(server) as client:
            tools = (await client.list_tools()).tools
            instructions = client.instructions or ""
    rows: list[dict[str, Any]] = []
    for tool in tools:
        dumped = tool.model_dump(mode="json", by_alias=True, exclude_none=True)
        rows.append(
            {
                "name": tool.name,
                "bytes": len(json.dumps(dumped, ensure_ascii=False).encode()),
                "description_chars": len(tool.description or ""),
                "input_schema_chars": len(json.dumps(tool.input_schema, ensure_ascii=False)),
            }
        )
    rows.sort(key=lambda row: row["bytes"], reverse=True)
    total = sum(row["bytes"] for row in rows)
    return {
        "tool_count": len(rows),
        "tools_list_bytes": total,
        "description_chars": sum(row["description_chars"] for row in rows),
        "input_schema_chars": sum(row["input_schema_chars"] for row in rows),
        "instructions_chars": len(instructions),
        "estimated_tokens_at_4_chars": round((total + len(instructions)) / 4),
        "largest_tools": rows[:8],
    }


def _environment(temporary: str) -> dict[str, str]:
    return {
        "PUBMED_SCHEDULER_ENABLED": "false",
        "PUBMED_AUTH_REQUIRED": "false",
        "PUBMED_SERVER_MODE": "local",
        "PUBMED_DATA_DIR": temporary,
        "PUBMED_NOTES_DIR": temporary + "/notes",
        "PUBMED_WORKSPACE_DIR": "",
        "CLINICALKEY_AI_ENABLED": "false",
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--latency", type=float, action="append", help="upstream round trip in seconds (repeatable)")
    parser.add_argument("--repeats", type=int, default=5)
    parser.add_argument("--rows", type=int, default=50, help="records each stand-in source returns")
    parser.add_argument("--limit", type=int, default=50)
    parser.add_argument("--growth", type=int, default=40, help="searches in one session for the growth curve")
    args = parser.parse_args()
    latencies = args.latency or [0.0, 0.5]
    if not 1 <= args.repeats <= 50 or not 1 <= args.growth <= 200:
        parser.error("--repeats must be 1-50 and --growth 1-200")
    logging.disable(logging.WARNING)
    sys.addaudithook(block_network)
    started = time.perf_counter()
    report: dict[str, Any] = {
        "schema_version": 1,
        "scope": "Offline stand-in upstreams; real server, MCP protocol, session and enrichment code",
        "revision": subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip(),
        "python": platform.python_version(),
        "query": QUERY,
        "parameters": {"repeats": args.repeats, "rows": args.rows, "limit": args.limit, "growth": args.growth},
        "context": asyncio.run(context_size()),
        **asyncio.run(measure(latencies, args.repeats, args.rows, args.limit, args.growth)),
    }
    report["benchmark_seconds"] = round(time.perf_counter() - started, 1)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n")
    summary = {
        "context": {key: report["context"][key] for key in ("tool_count", "tools_list_bytes", "instructions_chars")},
        "search": {
            key: {name: value[name] for name in ("cold_wall_s", "wall_p50_s", "cpu_p50_s", "upstream_calls")}
            for key, value in report["search"].items()
        },
        "session_growth": report["session_growth"],
    }
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()
