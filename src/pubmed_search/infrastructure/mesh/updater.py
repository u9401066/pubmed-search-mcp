"""Download and incrementally rebuild the local MeSH vocabulary.

Design:
    NLM publishes complete files, not deltas: descriptors once a year and
    supplementary concept records more often. Every check sends conditional
    requests (``If-None-Match`` / ``If-Modified-Since``) for the two gzip
    files of the production year, so an unchanged vocabulary costs two
    ``304`` responses and no download. A changed file is downloaded, its
    gzip stream verified while parsing, and the store rebuilt incrementally
    on top of the published version of the same year.

    The production year follows the calendar year (UTC). NLM releases the
    next year's MeSH in November, but PubMed switches during year-end
    processing in December; following the calendar year keeps local terms
    within what PubMed searches. ``year=`` pins a year explicitly. NLM moves
    a year's files to that year's archive directory when it publishes the next
    ones, so both places are checked.

Maintenance:
    Only ``nlmpubs.nlm.nih.gov`` is contacted and redirects are refused (a
    missing year redirects to an HTML page). Updates are synchronous and
    CPU-bound; async callers run them in a worker thread.
"""

from __future__ import annotations

import contextlib
import hashlib
import logging
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any, Literal

import httpx

from .installation import MeshInstallation, MeshUpdateBusyError, utc_now
from .records import MeshSourceError, SourceKind
from .store import BuildReport, MeshStoreError, build_store, has_current_schema

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

logger = logging.getLogger(__name__)

NLM_MESH_XML_URL = "https://nlmpubs.nlm.nih.gov/projects/mesh/MESH_FILES/xmlmesh/"
NLM_MESH_ARCHIVE_URL = "https://nlmpubs.nlm.nih.gov/projects/mesh/{year}/xmlmesh/"
MAX_SOURCE_BYTES = 400 * 1024 * 1024  # 2026: desc 17 MB, supp 47 MB compressed
_SOURCE_NAMES: dict[SourceKind, str] = {"descriptor": "desc{year}.gz", "supplementary": "supp{year}.gz"}
_CHUNK = 1024 * 1024

UpdateStatus = Literal["updated", "installed", "up_to_date", "failed", "busy"]


class MeshDownloadError(RuntimeError):
    """NLM did not provide a usable MeSH file."""


@dataclass
class UpdateResult:
    status: UpdateStatus
    production_year: int | None = None
    downloaded: list[str] = field(default_factory=list)
    not_modified: list[str] = field(default_factory=list)
    report: BuildReport | None = None
    error: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "production_year": self.production_year,
            "downloaded": list(self.downloaded),
            "not_modified": list(self.not_modified),
            "report": self.report.to_dict() if self.report else None,
            "error": self.error,
        }


@dataclass(frozen=True)
class _Fetched:
    name: str
    path: Path | None  # None when the server answered 304 Not Modified
    validators: dict[str, Any]


def _default_client() -> httpx.Client:
    return httpx.Client(
        timeout=httpx.Timeout(120.0, connect=20.0),
        follow_redirects=False,
        headers={"User-Agent": "pubmed-search-mcp MeSH updater"},
    )


class MeshUpdater:
    """Check NLM for new MeSH files and publish an updated local store."""

    def __init__(
        self,
        installation: MeshInstallation,
        *,
        base_url: str = NLM_MESH_XML_URL,
        archive_url: str = NLM_MESH_ARCHIVE_URL,
        client_factory: Callable[[], httpx.Client] = _default_client,
        today: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
    ) -> None:
        if any(not url.startswith("https://") or not url.endswith("/") for url in (base_url, archive_url)):
            raise ValueError("MeSH base URL must be an https:// directory URL")
        self.installation = installation
        self._directories = (base_url, archive_url)
        self._client_factory = client_factory
        self._today = today

    def update(self, *, force: bool = False, year: int | None = None) -> UpdateResult:
        """Check, download what changed and publish; never raises for provider failures."""
        try:
            with self.installation.update_lock():
                return self._update_locked(force=force, year=year)
        except MeshUpdateBusyError as exc:
            return UpdateResult(status="busy", error=str(exc))
        except Exception as exc:
            # Provider and file errors carry safe static messages; anything else is named only.
            known = (MeshDownloadError, MeshSourceError, MeshStoreError)
            message = f"{type(exc).__name__}: {exc}" if isinstance(exc, known) else type(exc).__name__
            if isinstance(exc, httpx.HTTPStatusError):
                message += f": NLM answered HTTP {exc.response.status_code}"
            logger.warning("Local MeSH update failed (%s)", message)
            state = self.installation.read_state()
            state.update(last_check=utc_now(), last_result="failed", last_error=message)
            self.installation.write_state(state)
            return UpdateResult(status="failed", error=message)

    def _update_locked(self, *, force: bool, year: int | None) -> UpdateResult:
        current = self.installation.current()
        state = self.installation.read_state()
        with self._client_factory() as client:
            production_year, directory = self._locate(client, year)
            # A store of an earlier schema is no base either: both files are read again in full.
            same_year = (
                current is not None
                and current.production_year == production_year
                and has_current_schema(current.meta)
                and not force
            )
            fetched: dict[SourceKind, _Fetched] = {}
            for kind, pattern in _SOURCE_NAMES.items():
                name = pattern.format(year=production_year)
                validators = state["sources"].get(name) if same_year else None
                fetched[kind] = self._fetch(
                    client, directory, name, validators if isinstance(validators, dict) else None
                )

        result = UpdateResult(status="up_to_date", production_year=production_year)
        result.downloaded = [item.name for item in fetched.values() if item.path is not None]
        result.not_modified = [item.name for item in fetched.values() if item.path is None]
        changed = {kind: item.path for kind, item in fetched.items() if item.path is not None}
        try:
            if changed:
                target = self.installation.new_version_path(production_year)
                partial = target.with_suffix(".sqlite.tmp")
                partial.unlink(missing_ok=True)
                result.report = build_store(
                    partial,
                    production_year=production_year,
                    sources=changed,
                    base=current.path if same_year and current is not None else None,
                    source_metadata={item.name: item.validators for item in fetched.values() if item.path is not None},
                )
                partial.replace(target)
                self.installation.publish(target)
                result.status = "updated" if current is not None else "installed"
        finally:
            for item in fetched.values():
                if item.path is not None:
                    with contextlib.suppress(OSError):
                        item.path.unlink()

        for item in fetched.values():
            if item.path is not None:
                state["sources"][item.name] = item.validators
        now = utc_now()
        state.update(last_check=now, last_success=now, last_result=result.status, last_error=None)
        self.installation.write_state(state)
        logger.info("Local MeSH %s: %s", production_year, result.status)
        return result

    def _locate(self, client: httpx.Client, year: int | None) -> tuple[int, str]:
        """The pinned year, or else the calendar year or the one before it, and the directory that holds it."""
        this_year = self._today().year
        years = (year,) if year else (this_year, this_year - 1)
        for candidate in years:
            for pattern in self._directories:
                directory = pattern.format(year=candidate)
                response = client.head(directory + _SOURCE_NAMES["descriptor"].format(year=candidate))
                if response.status_code == 200:
                    return candidate, directory
                if (
                    response.status_code == 429 or response.status_code >= 500
                ):  # no word on the file: do not go back a year
                    response.raise_for_status()
        raise MeshDownloadError(f"NLM publishes no MeSH descriptor file for {' or '.join(map(str, years))}")

    def _fetch(self, client: httpx.Client, directory: str, name: str, validators: dict[str, Any] | None) -> _Fetched:
        headers: dict[str, str] = {}
        if validators:
            if validators.get("etag"):
                headers["If-None-Match"] = str(validators["etag"])
            if validators.get("last_modified"):
                headers["If-Modified-Since"] = str(validators["last_modified"])
        with client.stream("GET", directory + name, headers=headers) as response:
            if response.status_code == 304 and validators:
                return _Fetched(name=name, path=None, validators=dict(validators))
            if response.status_code != 200:
                raise MeshDownloadError(f"NLM returned HTTP {response.status_code} for {name}")
            self.installation.downloads_dir.mkdir(parents=True, exist_ok=True)
            path = self.installation.downloads_dir / f"{name}.part"
            try:
                size, sha256 = _write_verified(response, path, name)
            except BaseException:
                path.unlink(missing_ok=True)
                raise
            return _Fetched(
                name=name,
                path=path,
                validators={
                    "etag": response.headers.get("ETag"),
                    "last_modified": response.headers.get("Last-Modified"),
                    "size": size,
                    "sha256": sha256,
                    "downloaded_at": utc_now(),
                },
            )


def _write_verified(response: httpx.Response, path: Path, name: str) -> tuple[int, str]:
    """Stream a body to ``path`` within the size cap; reject truncation and non-gzip bodies.

    NLM labels the ``.gz`` files ``Content-Encoding: gzip``; the raw stream
    keeps the compressed file bytes instead of letting httpx inflate them.
    """
    declared = response.headers.get("Content-Length")
    expected = int(declared) if declared is not None and declared.isdigit() else None
    if expected is not None and expected > MAX_SOURCE_BYTES:
        raise MeshDownloadError(f"{name} exceeds the {MAX_SOURCE_BYTES}-byte limit")
    digest = hashlib.sha256()
    size = 0
    with path.open("wb") as handle:
        for chunk in response.iter_raw(_CHUNK):
            size += len(chunk)
            if size > MAX_SOURCE_BYTES:
                raise MeshDownloadError(f"{name} exceeds the {MAX_SOURCE_BYTES}-byte limit")
            digest.update(chunk)
            handle.write(chunk)
    if expected is not None and expected != size:
        raise MeshDownloadError(f"{name} download was truncated")
    with path.open("rb") as handle:
        if handle.read(2) != b"\x1f\x8b":
            raise MeshDownloadError(f"{name} is not a gzip file")
    return size, digest.hexdigest()


__all__ = ["NLM_MESH_XML_URL", "MeshDownloadError", "MeshUpdater", "UpdateResult"]
