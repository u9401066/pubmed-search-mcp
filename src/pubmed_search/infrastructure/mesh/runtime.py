"""Process-wide local MeSH runtime shared by every MeSH consumer.

Design:
    The strategy generator, MeSH correction and semantic enhancement all ask
    the same installation, the same freshness policy and the same background
    maintenance. One runtime per installation directory and resolver mode
    keeps a single updater task and a single cached reader per process.

Maintenance:
    ``acquire_maintenance`` must be called from a running event loop (the
    server lifespan), and each caller releases it when it exits; the task
    stops with its last owner. Tests reset the registry with
    ``reset_mesh_runtimes``.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass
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

    def router(self, network: MeshVocabularyPort | None) -> MeshVocabularyRouter:
        # Not retained here: the caller's container owns the router.
        return MeshVocabularyRouter(policy=self.policy, network=network)

    def acquire_maintenance(self) -> MeshMaintenance | None:
        """Take a share of background installation/updates; ``None`` when disabled.

        Release the returned maintenance with ``await maintenance.release()``.
        """
        if self.maintenance is None:
            return None
        self.maintenance.acquire()
        return self.maintenance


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
