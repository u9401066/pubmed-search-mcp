"""Shared cache substrate with backend, TTL, and statistics primitives.

Design:
    This module provides the reusable cache foundation used by higher-level
    infrastructure caches. It separates storage backends, cache-store policy,
    expiration handling, and runtime statistics so feature modules can compose
    caching without reinventing invalidation or persistence behavior.

Maintenance:
    Keep cache semantics centralized here. When adding a backend or changing
    eviction behavior, update this substrate first and let wrappers such as
    EntityCache stay thin.
"""

from __future__ import annotations

import asyncio
import json
import logging
import threading
from abc import ABC, abstractmethod
from collections import OrderedDict
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any, Generic, TypeVar
from weakref import WeakValueDictionary

from pubmed_search.shared.datetime_utils import parse_iso8601_datetime
from pubmed_search.shared.file_io import atomic_write_json

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

logger = logging.getLogger(__name__)

T = TypeVar("T")
_STORED_CACHE_ENTRY_FIELDS = frozenset({"value", "cached_at", "expires_at", "metadata"})


def _utcnow() -> datetime:
    return datetime.now(tz=timezone.utc)


def _utcnow_iso() -> str:
    return _utcnow().isoformat()


def _parse_datetime(value: str | None) -> datetime | None:
    if not value:
        return None

    parsed = parse_iso8601_datetime(value)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


@dataclass
class CacheStats:
    """Runtime statistics for a cache store."""

    hits: int = 0
    misses: int = 0
    writes: int = 0
    invalidations: int = 0
    warmups: int = 0
    expirations: int = 0
    evictions: int = 0

    @property
    def total_requests(self) -> int:
        return self.hits + self.misses

    @property
    def hit_rate(self) -> float:
        total = self.total_requests
        return self.hits / total if total else 0.0

    def reset(self) -> None:
        self.hits = 0
        self.misses = 0
        self.writes = 0
        self.invalidations = 0
        self.warmups = 0
        self.expirations = 0
        self.evictions = 0

    def snapshot(self) -> dict[str, Any]:
        return {
            "hits": self.hits,
            "misses": self.misses,
            "writes": self.writes,
            "invalidations": self.invalidations,
            "warmups": self.warmups,
            "expirations": self.expirations,
            "evictions": self.evictions,
            "total_requests": self.total_requests,
            "hit_rate": self.hit_rate,
        }


@dataclass
class StoredCacheEntry:
    """Serialized cache entry stored by a backend."""

    value: Any
    cached_at: str = field(default_factory=_utcnow_iso)
    expires_at: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)

    def is_expired(self, *, now: datetime | None = None) -> bool:
        expires_at = _parse_datetime(self.expires_at)
        if expires_at is None:
            return False
        return (now or _utcnow()) >= expires_at

    def to_dict(self) -> dict[str, Any]:
        return {
            "value": self.value,
            "cached_at": self.cached_at,
            "expires_at": self.expires_at,
            "metadata": self.metadata,
        }

    @classmethod
    def from_dict(cls, data: Any) -> StoredCacheEntry:
        """Read exactly one current cache-entry envelope."""
        if not isinstance(data, dict) or set(data) != _STORED_CACHE_ENTRY_FIELDS:
            raise ValueError("Invalid cache entry payload")

        cached_at = data.get("cached_at")
        expires_at = data.get("expires_at")
        metadata = data.get("metadata")
        if not isinstance(cached_at, str) or not cached_at:
            raise TypeError("Invalid cache entry payload")
        if expires_at is not None and not isinstance(expires_at, str):
            raise TypeError("Invalid cache entry payload")
        if not isinstance(metadata, dict):
            raise TypeError("Invalid cache entry payload")
        if expires_at == "":
            raise ValueError("Invalid cache entry payload")
        try:
            _parse_datetime(cached_at)
            if expires_at is not None:
                _parse_datetime(expires_at)
        except ValueError:
            raise ValueError("Invalid cache entry payload") from None
        return cls(
            value=data.get("value"),
            cached_at=cached_at,
            expires_at=expires_at,
            metadata=dict(metadata),
        )


class CacheBackend(ABC):
    """Storage backend contract for cache stores."""

    @abstractmethod
    def get_entry(self, key: str) -> StoredCacheEntry | None:
        raise NotImplementedError

    @abstractmethod
    def set_entry(self, key: str, entry: StoredCacheEntry) -> int:
        raise NotImplementedError

    def set_entries(self, entries: list[tuple[str, StoredCacheEntry]]) -> int:
        """Store multiple entries, returning total evictions."""
        evicted = 0
        for key, entry in entries:
            evicted += self.set_entry(key, entry)
        return evicted

    @abstractmethod
    def delete(self, key: str) -> bool:
        raise NotImplementedError

    def delete_many(self, keys: list[str]) -> int:
        """Delete several entries, returning how many existed."""
        return sum(1 for key in keys if self.delete(key))

    @abstractmethod
    def clear(self) -> int:
        raise NotImplementedError

    @abstractmethod
    def keys(self) -> list[str]:
        raise NotImplementedError

    @abstractmethod
    def items(self) -> list[tuple[str, StoredCacheEntry]]:
        raise NotImplementedError


class MemoryCacheBackend(CacheBackend):
    """In-memory backend with optional LRU-style max entry eviction."""

    def __init__(self, max_entries: int | None = None):
        if max_entries is not None and max_entries < 0:
            raise ValueError("max_entries must be nonnegative or None")
        self._entries: OrderedDict[str, StoredCacheEntry] = OrderedDict()
        self._max_entries = max_entries
        self._lock = threading.RLock()

    def get_entry(self, key: str) -> StoredCacheEntry | None:
        with self._lock:
            entry = self._entries.get(key)
            if entry is None:
                return None
            self._entries.move_to_end(key)
            return entry

    def set_entry(self, key: str, entry: StoredCacheEntry) -> int:
        with self._lock:
            if key in self._entries:
                del self._entries[key]
            self._entries[key] = entry

            evicted = 0
            while self._max_entries is not None and len(self._entries) > self._max_entries:
                self._entries.popitem(last=False)
                evicted += 1
            return evicted

    def set_entries(self, entries: list[tuple[str, StoredCacheEntry]]) -> int:
        """Store a batch without exposing its intermediate LRU states."""
        with self._lock:
            return super().set_entries(entries)

    def delete(self, key: str) -> bool:
        with self._lock:
            if key not in self._entries:
                return False
            del self._entries[key]
            return True

    def clear(self) -> int:
        with self._lock:
            count = len(self._entries)
            self._entries.clear()
            return count

    def keys(self) -> list[str]:
        with self._lock:
            return list(self._entries.keys())

    def items(self) -> list[tuple[str, StoredCacheEntry]]:
        with self._lock:
            return list(self._entries.items())


class JsonFileCacheBackend(CacheBackend):
    """JSON file-backed cache backend."""

    def __init__(self, file_path: str | Path, max_entries: int | None = None):
        if max_entries is not None and max_entries < 0:
            raise ValueError("max_entries must be nonnegative or None")
        self._file_path = Path(file_path)
        self._file_path.parent.mkdir(parents=True, exist_ok=True)
        self._max_entries = max_entries
        self._entries: OrderedDict[str, StoredCacheEntry] = OrderedDict()
        self._lock = threading.RLock()
        self._load()

    def _load(self) -> None:
        with self._lock:
            if not self._file_path.exists():
                return

            try:
                with self._file_path.open(encoding="utf-8") as handle:
                    raw = json.load(handle)
            except (OSError, ValueError, json.JSONDecodeError) as exc:
                logger.warning("Failed to load cache backend (%s)", type(exc).__name__)
                return

            if not isinstance(raw, dict):
                logger.warning("Cache backend contained an invalid top-level payload")
                return

            for key, value in raw.items():
                try:
                    entry = StoredCacheEntry.from_dict(value)
                except (TypeError, ValueError) as exc:
                    logger.warning("Skipping invalid cache entry (%s)", type(exc).__name__)
                    continue
                self._entries[str(key)] = entry
            while self._max_entries is not None and len(self._entries) > self._max_entries:
                self._entries.popitem(last=False)

    def _save(self) -> None:
        payload = {key: entry.to_dict() for key, entry in self._entries.items()}
        try:
            # Compact JSON: the whole file is rewritten on every change.
            atomic_write_json(self._file_path, payload, indent=None)
        except (OSError, TypeError, ValueError) as exc:
            logger.warning("Failed to persist cache backend (%s)", type(exc).__name__)

    def get_entry(self, key: str) -> StoredCacheEntry | None:
        with self._lock:
            entry = self._entries.get(key)
            if entry is None:
                return None
            self._entries.move_to_end(key)
            return entry

    def set_entry(self, key: str, entry: StoredCacheEntry) -> int:
        with self._lock:
            if key in self._entries:
                del self._entries[key]
            self._entries[key] = entry

            evicted = 0
            while self._max_entries is not None and len(self._entries) > self._max_entries:
                self._entries.popitem(last=False)
                evicted += 1

            self._save()
            return evicted

    def set_entries(self, entries: list[tuple[str, StoredCacheEntry]]) -> int:
        with self._lock:
            if not entries:
                return 0

            for key, entry in entries:
                if key in self._entries:
                    del self._entries[key]
                self._entries[key] = entry

            evicted = 0
            while self._max_entries is not None and len(self._entries) > self._max_entries:
                self._entries.popitem(last=False)
                evicted += 1

            self._save()
            return evicted

    def delete(self, key: str) -> bool:
        with self._lock:
            if key not in self._entries:
                return False
            del self._entries[key]
            self._save()
            return True

    def delete_many(self, keys: list[str]) -> int:
        """Delete several entries with one file rewrite."""
        with self._lock:
            removed = 0
            for key in keys:
                if self._entries.pop(key, None) is not None:
                    removed += 1
            if removed:
                self._save()
            return removed

    def clear(self) -> int:
        with self._lock:
            count = len(self._entries)
            if count:
                self._entries.clear()
                self._save()
            return count

    def keys(self) -> list[str]:
        with self._lock:
            return list(self._entries.keys())

    def items(self) -> list[tuple[str, StoredCacheEntry]]:
        with self._lock:
            return list(self._entries.items())


class CacheStore(Generic[T]):
    """Unified cache abstraction used by article, entity, and session-adjacent caches."""

    def __init__(
        self,
        backend: CacheBackend,
        *,
        default_ttl: float | None = None,
        key_normalizer: Callable[[str], str] | None = None,
        serializer: Callable[[T], Any] | None = None,
        deserializer: Callable[[Any], T] | None = None,
        name: str = "cache",
    ):
        self._backend = backend
        self._default_ttl = default_ttl
        self._key_normalizer = key_normalizer or (lambda value: value.strip())
        self._serializer = serializer or (lambda value: value)
        self._deserializer = deserializer or (lambda value: value)
        # Coalesce fetches only for the same normalized key and event loop.
        # Weak values release idle locks instead of growing with every query.
        self._fetch_locks: WeakValueDictionary[tuple[asyncio.AbstractEventLoop, str], asyncio.Lock] = (
            WeakValueDictionary()
        )
        self._fetch_locks_guard = threading.Lock()
        self._stats = CacheStats()
        self._name = name

    @property
    def stats(self) -> CacheStats:
        return self._stats

    def _normalize_key(self, key: str) -> str:
        return self._key_normalizer(key)

    def _build_entry(
        self,
        value: T,
        *,
        ttl: float | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> StoredCacheEntry:
        ttl_seconds = self._default_ttl if ttl is None else ttl
        expires_at = None
        if ttl_seconds is not None:
            expires_at = (_utcnow() + timedelta(seconds=ttl_seconds)).isoformat()

        return StoredCacheEntry(
            value=self._serializer(value),
            cached_at=_utcnow_iso(),
            expires_at=expires_at,
            metadata=metadata or {},
        )

    def _lookup(self, nkey: str, stale: list[str]) -> T | None:
        """Read one entry; expired or unreadable keys are appended to *stale* for deletion."""
        entry = self._backend.get_entry(nkey)
        if entry is None:
            self._stats.misses += 1
            return None

        if entry.is_expired():
            stale.append(nkey)
            self._stats.misses += 1
            self._stats.expirations += 1
            return None

        try:
            value = self._deserializer(entry.value)
        except (TypeError, ValueError) as exc:
            stale.append(nkey)
            self._stats.misses += 1
            self._stats.invalidations += 1
            logger.warning("Discarded invalid %s entry (%s)", self._name, type(exc).__name__)
            return None

        self._stats.hits += 1
        return value

    def get(self, key: str) -> T | None:
        stale: list[str] = []
        value = self._lookup(self._normalize_key(key), stale)
        if stale:
            self._backend.delete_many(stale)
        return value

    def get_many(self, keys: list[str]) -> tuple[dict[str, T], list[str]]:
        cached: dict[str, T] = {}
        missing: list[str] = []
        stale: list[str] = []

        for key in keys:
            value = self._lookup(self._normalize_key(key), stale)
            if value is None:
                missing.append(key)
            else:
                cached[key] = value

        if stale:
            # One backend write for the whole batch, not one per expired entry.
            self._backend.delete_many(stale)
        return cached, missing

    def set(
        self,
        key: str,
        value: T,
        *,
        ttl: float | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> None:
        nkey = self._normalize_key(key)
        evicted = self._backend.set_entry(nkey, self._build_entry(value, ttl=ttl, metadata=metadata))
        self._stats.writes += 1
        self._stats.evictions += evicted

    def warmup(
        self,
        entries: dict[str, T] | list[tuple[str, T]],
        *,
        ttl: float | None = None,
        metadata_factory: Callable[[str, T], dict[str, Any] | None] | None = None,
    ) -> int:
        pairs = entries.items() if isinstance(entries, dict) else entries
        stored_entries: list[tuple[str, StoredCacheEntry]] = []

        for key, value in pairs:
            metadata = metadata_factory(key, value) if metadata_factory else None
            stored_entries.append((self._normalize_key(key), self._build_entry(value, ttl=ttl, metadata=metadata)))

        warmed = len(stored_entries)
        if warmed:
            evicted = self._backend.set_entries(stored_entries)
            self._stats.warmups += warmed
            self._stats.evictions += evicted
        return warmed

    def invalidate(self, key: str) -> bool:
        removed = self._backend.delete(self._normalize_key(key))
        if removed:
            self._stats.invalidations += 1
        return removed

    def clear(self) -> int:
        removed = self._backend.clear()
        if removed:
            self._stats.invalidations += removed
        return removed

    def cleanup_expired(self) -> int:
        expired = [key for key, entry in self._backend.items() if entry.is_expired()]
        removed = self._backend.delete_many(expired) if expired else 0
        if removed:
            self._stats.expirations += removed
        return removed

    def keys(self) -> list[str]:
        self.cleanup_expired()
        return self._backend.keys()

    def get_or_create(self, key: str, factory: Callable[[], T | None]) -> T | None:
        value = self.get(key)
        if value is not None:
            return value

        created = factory()
        if created is not None:
            self.set(key, created)
        return created

    async def get_or_fetch(self, key: str, fetch_func: Callable[[], Awaitable[T | None]]) -> T | None:
        """Coalesce equivalent fetches while allowing unrelated keys to proceed."""
        value = self.get(key)
        if value is not None:
            return value

        lock_key = (asyncio.get_running_loop(), self._normalize_key(key))
        with self._fetch_locks_guard:
            fetch_lock = self._fetch_locks.get(lock_key)
            if fetch_lock is None:
                fetch_lock = asyncio.Lock()
                self._fetch_locks[lock_key] = fetch_lock

        async with fetch_lock:
            value = self.get(key)
            if value is not None:
                return value

            try:
                fetched = await fetch_func()
            except Exception as exc:  # noqa: BLE001 - cache-aside failures are an intentional miss
                logger.warning("Cache fetch failed (%s)", type(exc).__name__)
                return None

            if fetched is not None:
                self.set(key, fetched)
            return fetched

    def snapshot(self) -> dict[str, Any]:
        return self._stats.snapshot()

    def __len__(self) -> int:
        return len(self.keys())

    def __contains__(self, key: str) -> bool:
        nkey = self._normalize_key(key)
        entry = self._backend.get_entry(nkey)
        if entry is None:
            return False
        if entry.is_expired():
            self._backend.delete(nkey)
            return False
        return True
