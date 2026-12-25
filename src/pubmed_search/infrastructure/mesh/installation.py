"""On-disk layout of a local MeSH installation.

Design:
    ``root/versions/`` holds immutable store files, one per build. The file a
    reader should use is named by ``root/current.json``, which is replaced
    atomically after a build finishes, so readers switch versions without
    ever seeing a partial file. ``root/state.json`` records the conditional
    request validators (ETag, Last-Modified) and the outcome of the last
    update check. The previous version is kept for rollback and for
    reproducing earlier runs.

Maintenance:
    Never rewrite a published version file in place; publish a new name.
    Deleting an old version can fail on Windows while a reader holds it
    open; pruning ignores that and retries on the next publish.
"""

from __future__ import annotations

import contextlib
import json
import os
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any

from pubmed_search.shared.file_io import atomic_write_json

from .store import MeshStoreError, MeshStoreReader, read_meta

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

KEEP_VERSIONS = 2
STALE_LOCK_SECONDS = 3 * 3600


class MeshUpdateBusyError(RuntimeError):
    """Another process is updating this installation."""


@dataclass(frozen=True)
class InstalledVersion:
    path: Path
    production_year: int
    built_at: str
    meta: dict[str, str]


def utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _age_days(timestamp: str | None) -> float | None:
    if not timestamp:
        return None
    try:
        moment = datetime.strptime(timestamp, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except ValueError:
        return None
    return round((datetime.now(timezone.utc) - moment).total_seconds() / 86400, 2)


class MeshInstallation:
    """Paths, the published version pointer, update state and a cached reader."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.versions_dir = root / "versions"
        self.downloads_dir = root / "downloads"
        self.current_file = root / "current.json"
        self.state_file = root / "state.json"
        self.lock_file = root / "update.lock"
        self._reader: MeshStoreReader | None = None
        self._reader_marker: tuple[int, int, int] | None = None
        self._reader_lock = threading.Lock()

    # -- published version -------------------------------------------------

    def current(self) -> InstalledVersion | None:
        """The published version, or ``None`` when absent or unusable."""
        try:
            pointer = json.loads(self.current_file.read_text(encoding="utf-8"))
            relative = str(pointer["file"])
        except (OSError, ValueError, KeyError, TypeError):
            return None
        path = (self.root / relative).resolve()
        if self.versions_dir.resolve() not in path.parents or not path.is_file():
            return None
        try:
            meta = read_meta(path)
        except MeshStoreError:
            return None
        return InstalledVersion(
            path=path, production_year=int(meta["production_year"]), built_at=meta["built_at"], meta=meta
        )

    def unreadable(self) -> bool:
        """Whether a version was published here but cannot be used: its file is missing, damaged or of another schema."""
        return self.current_file.is_file() and self.current() is None

    def reader(self) -> MeshStoreReader | None:
        """A reader for the published version, reopened when the pointer changes."""
        try:
            stat = self.current_file.stat()
        except OSError:
            return None
        marker = (stat.st_ino, stat.st_mtime_ns, stat.st_size)
        with self._reader_lock:
            if self._reader is not None and marker == self._reader_marker:
                return self._reader
            version = self.current()
            if version is None:
                self._reader, self._reader_marker = None, None
                return None
            if self._reader is None or self._reader.path != version.path:
                self._reader = MeshStoreReader(version.path)
            self._reader_marker = marker
            return self._reader

    def new_version_path(self, production_year: int) -> Path:
        self.versions_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
        return self.versions_dir / f"mesh-{production_year}-{stamp}.sqlite"

    def publish(self, built: Path) -> InstalledVersion:
        """Point readers at a finished store file and prune old versions."""
        meta = read_meta(built)
        atomic_write_json(
            self.current_file,
            {
                "file": built.relative_to(self.root).as_posix(),
                "production_year": int(meta["production_year"]),
                "built_at": meta["built_at"],
            },
        )
        self._prune(keep={built.resolve()})
        version = self.current()
        if version is None:  # pragma: no cover - the file was just validated
            raise MeshStoreError("Published MeSH version is unreadable")
        return version

    def _prune(self, keep: set[Path]) -> None:
        versions = sorted(self.versions_dir.glob("mesh-*.sqlite"), key=lambda path: path.stat().st_mtime, reverse=True)
        retained = [path for path in versions if path.resolve() in keep]
        for path in versions:
            if path.resolve() in keep:
                continue
            if len(retained) < KEEP_VERSIONS:
                retained.append(path)
                continue
            with contextlib.suppress(OSError):
                path.unlink()
        for partial in self.versions_dir.glob("*.tmp"):
            with contextlib.suppress(OSError):
                if time.time() - partial.stat().st_mtime > STALE_LOCK_SECONDS:
                    partial.unlink()

    # -- update state ------------------------------------------------------

    def read_state(self) -> dict[str, Any]:
        try:
            state = json.loads(self.state_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {"sources": {}}
        if not isinstance(state, dict) or not isinstance(state.get("sources"), dict):
            return {"sources": {}}
        return state

    def write_state(self, state: dict[str, Any]) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        atomic_write_json(self.state_file, state)

    @contextlib.contextmanager
    def update_lock(self) -> Iterator[None]:
        """Exclusive across processes; a lock older than three hours is treated as abandoned."""
        self.root.mkdir(parents=True, exist_ok=True)
        try:
            descriptor = os.open(self.lock_file, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            try:
                abandoned = time.time() - self.lock_file.stat().st_mtime > STALE_LOCK_SECONDS
            except OSError:
                abandoned = True
            if not abandoned:
                raise MeshUpdateBusyError("Another process is updating the local MeSH vocabulary") from None
            with contextlib.suppress(OSError):
                self.lock_file.unlink()
            try:
                descriptor = os.open(self.lock_file, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            except FileExistsError:
                raise MeshUpdateBusyError("Another process is updating the local MeSH vocabulary") from None
        try:
            os.write(descriptor, f"{os.getpid()} {utc_now()}\n".encode())
            os.close(descriptor)
            yield
        finally:
            with contextlib.suppress(OSError):
                self.lock_file.unlink()

    # -- reporting ---------------------------------------------------------

    def status(self) -> dict[str, Any]:
        version = self.current()
        state = self.read_state()
        payload: dict[str, Any] = {
            "installed": version is not None,
            "root": str(self.root),
            "last_check": state.get("last_check"),
            "last_success": state.get("last_success"),
            "last_result": state.get("last_result"),
            "last_error": state.get("last_error"),
            "checked_days_ago": _age_days(state.get("last_success")),
        }
        if version is not None:
            payload.update(
                {
                    "production_year": version.production_year,
                    "built_at": version.built_at,
                    "built_days_ago": _age_days(version.built_at),
                    "file": version.path.name,
                    "size_bytes": version.path.stat().st_size,
                    "record_counts": json.loads(version.meta.get("record_counts", "{}")),
                    "sources": json.loads(version.meta.get("sources", "{}")),
                    "last_build": json.loads(version.meta.get("last_build", "{}")),
                }
            )
        return payload


__all__ = [
    "KEEP_VERSIONS",
    "InstalledVersion",
    "MeshInstallation",
    "MeshUpdateBusyError",
    "utc_now",
]
