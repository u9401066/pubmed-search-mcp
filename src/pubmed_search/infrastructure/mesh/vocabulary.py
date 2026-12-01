"""MeSH vocabulary ports backed by the local store, NCBI, or both.

Design:
    Every MeSH consumer depends on one port, ``lookup_mesh_records(phrases)``,
    which returns, per ``term_key``, the records holding the phrase as an
    exact preferred or entry term. ``LocalMeshVocabulary`` answers it from
    the installed store with the same ``match_term`` acceptance the NCBI
    adapter applies, so switching sources never changes what counts as a
    match. ``MeshVocabularyRouter`` chooses the source per call:

    * ``network`` -- always NCBI E-utilities (the previous behaviour);
    * ``hybrid``  -- the local store when installed and checked within
      ``max_age_days``; otherwise NCBI, and a background update is requested;
    * ``local``   -- only the local store; NCBI is never contacted for MeSH.

Maintenance:
    Lookups are sub-millisecond SQLite probes and run inline. A local store
    that fails mid-lookup degrades a hybrid router to NCBI for the rest of
    the process and is reported by ``describe()``.
"""

from __future__ import annotations

import logging
import threading
import time
from typing import TYPE_CHECKING, Any, Literal, Protocol

from pubmed_search.domain.services.mesh_phrase_matching import (
    MeshRecord,
    exact_form,
    lookup_variants,
    match_term,
    term_key,
)
from pubmed_search.infrastructure.ncbi.base import NCBIInfrastructureError

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable

    from .installation import MeshInstallation

logger = logging.getLogger(__name__)

MeshResolverMode = Literal["local", "hybrid", "network"]
_FRESHNESS_TTL_SECONDS = 60.0


class MeshVocabularyPort(Protocol):
    async def lookup_mesh_records(self, phrases: Iterable[str]) -> dict[str, tuple[MeshRecord, ...]]: ...


class LocalMeshUnavailableError(NCBIInfrastructureError):
    """``PUBMED_MESH_RESOLVER=local`` but no usable local vocabulary is installed."""

    def __init__(self, reason: str) -> None:
        super().__init__("local_mesh_lookup", upstream_type=reason, retryable=False)


class LocalMeshVocabulary:
    """Exact-term lookups against the installed local store."""

    def __init__(self, installation: MeshInstallation) -> None:
        self.installation = installation

    def lookup_sync(self, phrases: Iterable[str]) -> dict[str, tuple[MeshRecord, ...]]:
        reader = self.installation.reader()
        if reader is None:
            raise LocalMeshUnavailableError("MeshNotInstalled")
        keys = {phrase: term_key(phrase) for phrase in dict.fromkeys(phrases)}
        keys = {phrase: key for phrase, key in keys.items() if key}
        found = reader.records_for_keys(keys.values())
        buckets: dict[str, dict[str, MeshRecord]] = {}
        for phrase, key in keys.items():
            bucket = buckets.setdefault(key, {})
            searched = {exact_form(variant) for variant in lookup_variants(phrase)}
            for stored in found.get(key, []):
                record = stored.to_mesh_record()
                # The NCBI adapter only finds records holding one of the phrase's
                # searched surface forms; the key index alone would also match
                # "multi-PLE" for "multiple". Require the same surface evidence.
                if not any(exact_form(term) in searched for term in record.terms):
                    continue
                if match_term(phrase, record) is not None:
                    bucket.setdefault(record.uid, record)
        return {key: tuple(bucket.values()) for key, bucket in buckets.items()}

    async def lookup_mesh_records(self, phrases: Iterable[str]) -> dict[str, tuple[MeshRecord, ...]]:
        return self.lookup_sync(phrases)


class LocalMeshPolicy:
    """Whether the local store should answer, per resolver mode and freshness."""

    def __init__(
        self,
        *,
        mode: MeshResolverMode,
        local: LocalMeshVocabulary,
        max_age_days: float,
        request_update: Callable[[], None] | None = None,
    ) -> None:
        self.mode = mode
        self.local = local
        self.max_age_days = max_age_days
        self._request_update = request_update
        self._degraded: str | None = None
        self._freshness: tuple[float, bool, str] | None = None
        self._lock = threading.Lock()

    def _local_state(self) -> tuple[bool, str]:
        """(usable, reason) for the local store, cached briefly."""
        now = time.monotonic()
        with self._lock:
            cached = self._freshness
            if cached is not None and now - cached[0] < _FRESHNESS_TTL_SECONDS:
                return cached[1], cached[2]
        status = self.local.installation.status()
        if not status["installed"]:
            usable, reason = False, "not_installed"
        else:
            age = status.get("checked_days_ago")
            if age is None:
                age = status.get("built_days_ago")
            usable, reason = (False, "stale") if age is not None and age > self.max_age_days else (True, "fresh")
        with self._lock:
            self._freshness = (now, usable, reason)
        return usable, reason

    def set_update_requester(self, request_update: Callable[[], None] | None) -> None:
        """Callback asked for an early update when the local store is missing or stale."""
        self._request_update = request_update

    def invalidate(self) -> None:
        """Re-read installation state on the next lookup (after an update)."""
        with self._lock:
            self._freshness = None
            self._degraded = None

    def degrade(self, reason: str) -> None:
        logger.warning("Local MeSH store failed (%s); using NCBI for this process", reason)
        with self._lock:
            self._degraded = reason

    def active_source(self) -> tuple[Literal["local", "ncbi"], str]:
        if self.mode == "network":
            return "ncbi", "mode=network"
        if self._degraded and self.mode == "hybrid":
            return "ncbi", f"local store failed ({self._degraded})"
        usable, reason = self._local_state()
        if not usable and self._request_update is not None:
            self._request_update()
        if self.mode == "local":
            return "local", f"mode=local ({reason})"
        return ("local", "fresh") if usable else ("ncbi", f"local {reason}")

    def describe(self) -> dict[str, Any]:
        """Provenance for responses: which vocabulary answered and which version."""
        source, reason = self.active_source()
        payload: dict[str, Any] = {"mode": self.mode, "source": source, "reason": reason}
        if source == "local":
            version = self.local.installation.current()
            if version is not None:
                payload.update(production_year=version.production_year, built_at=version.built_at)
        return payload


class MeshVocabularyRouter:
    """Answer ``lookup_mesh_records`` from the local store or NCBI per the policy."""

    def __init__(self, *, policy: LocalMeshPolicy, network: MeshVocabularyPort | None) -> None:
        if policy.mode != "local" and network is None:
            raise ValueError("hybrid and network MeSH modes need a network vocabulary")
        self.policy = policy
        self.network = network

    @property
    def mode(self) -> MeshResolverMode:
        return self.policy.mode

    def describe(self) -> dict[str, Any]:
        return self.policy.describe()

    async def lookup_mesh_records(self, phrases: Iterable[str]) -> dict[str, tuple[MeshRecord, ...]]:
        phrases = list(phrases)
        source, _reason = self.policy.active_source()
        if source == "local":
            try:
                return self.policy.local.lookup_sync(phrases)
            except LocalMeshUnavailableError:
                if self.mode == "local":
                    raise
                self.policy.invalidate()
            except Exception as exc:  # store read failure (sqlite3.Error, OSError, MeshStoreError)
                if self.mode == "local":
                    raise LocalMeshUnavailableError(type(exc).__name__) from None
                self.policy.degrade(type(exc).__name__)
        if self.network is None:  # pragma: no cover - __init__ requires it outside local mode
            raise LocalMeshUnavailableError("NoNetworkVocabulary")
        return await self.network.lookup_mesh_records(phrases)


__all__ = [
    "LocalMeshPolicy",
    "LocalMeshUnavailableError",
    "LocalMeshVocabulary",
    "MeshResolverMode",
    "MeshVocabularyPort",
    "MeshVocabularyRouter",
]
