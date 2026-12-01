"""Process-wide local MeSH runtime shared by every MeSH consumer.

Design:
    The strategy generator, MeSH correction and semantic enhancement all ask
    the same installation, the same freshness policy and the same background
    maintenance. One runtime per installation directory and resolver mode
    keeps a single updater task and a single cached reader per process.

Maintenance:
    ``start_maintenance`` must be called from a running event loop (the
    server lifespan). Tests reset the registry with ``reset_mesh_runtimes``.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from .installation import MeshInstallation
from .maintenance import MeshMaintenance
from .updater import MeshUpdater
from .vocabulary import LocalMeshPolicy, LocalMeshVocabulary, MeshResolverMode, MeshVocabularyRouter

if TYPE_CHECKING:
    from pubmed_search.shared.settings import AppSettings

    from .vocabulary import MeshVocabularyPort


@dataclass
class MeshRuntime:
    mode: MeshResolverMode
    installation: MeshInstallation
    local: LocalMeshVocabulary
    policy: LocalMeshPolicy
    maintenance: MeshMaintenance | None
    _routers: list[MeshVocabularyRouter] = field(default_factory=list)

    def router(self, network: MeshVocabularyPort | None) -> MeshVocabularyRouter:
        router = MeshVocabularyRouter(policy=self.policy, network=network)
        self._routers.append(router)
        return router

    def start_maintenance(self) -> bool:
        """Start background installation/updates; ``False`` when disabled for this mode."""
        if self.maintenance is None:
            return False
        self.maintenance.start()
        return True


_RUNTIMES: dict[tuple[str, str], MeshRuntime] = {}
_LOCK = threading.Lock()


def get_mesh_runtime(settings: AppSettings | None = None) -> MeshRuntime:
    """The runtime for the configured installation directory and mode."""
    if settings is None:
        from pubmed_search.shared.settings import get_settings

        settings = get_settings()
    root = settings.mesh_root  # tenant-ok: public NLM vocabulary, identical for every tenant
    key = (str(root.resolve()), settings.mesh_resolver)
    with _LOCK:
        runtime = _RUNTIMES.get(key)
        if runtime is not None:
            return runtime
        installation = MeshInstallation(root)
        local = LocalMeshVocabulary(installation)
        policy = LocalMeshPolicy(mode=settings.mesh_resolver, local=local, max_age_days=settings.mesh_max_age_days)
        maintenance: MeshMaintenance | None = None
        if settings.mesh_resolver != "network" and settings.mesh_auto_update:
            maintenance = MeshMaintenance(
                MeshUpdater(installation),
                interval_hours=settings.mesh_update_interval_hours,
                year=settings.mesh_year,
                on_published=policy.invalidate,
            )
            policy.set_update_requester(maintenance.request)
        runtime = MeshRuntime(
            mode=settings.mesh_resolver,
            installation=installation,
            local=local,
            policy=policy,
            maintenance=maintenance,
        )
        _RUNTIMES[key] = runtime
        return runtime


def reset_mesh_runtimes() -> None:
    """Forget every runtime (tests). Running maintenance tasks are not awaited here."""
    with _LOCK:
        _RUNTIMES.clear()


__all__ = ["MeshRuntime", "get_mesh_runtime", "reset_mesh_runtimes"]
