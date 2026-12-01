"""Local/hybrid/network MeSH routing, freshness, degradation and maintenance."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

from pubmed_search.domain.services.mesh_phrase_matching import MeshRecord, term_key
from pubmed_search.infrastructure.mesh.installation import MeshInstallation
from pubmed_search.infrastructure.mesh.maintenance import MeshMaintenance
from pubmed_search.infrastructure.mesh.store import build_store
from pubmed_search.infrastructure.mesh.updater import UpdateResult
from pubmed_search.infrastructure.mesh.vocabulary import (
    LocalMeshPolicy,
    LocalMeshUnavailableError,
    LocalMeshVocabulary,
    MeshVocabularyRouter,
)

FIXTURES = Path(__file__).parent / "fixtures" / "mesh"
NETWORK_RECORD = MeshRecord(uid="68003693", preferred="Delirium", mesh_ui="D003693")


class FakeNetwork:
    def __init__(self) -> None:
        self.calls: list[list[str]] = []

    async def lookup_mesh_records(self, phrases):
        phrases = list(phrases)
        self.calls.append(phrases)
        return {term_key(phrase): (NETWORK_RECORD,) for phrase in phrases}


def _install(root: Path, *, checked: str = "2099-01-01T00:00:00Z") -> MeshInstallation:
    installation = MeshInstallation(root)
    target = installation.new_version_path(2026)
    build_store(
        target,
        production_year=2026,
        sources={"descriptor": FIXTURES / "desc2026_sample.xml", "supplementary": FIXTURES / "supp2026_sample.xml"},
    )
    installation.publish(target)
    installation.write_state({"sources": {}, "last_success": checked, "last_check": checked})
    return installation


def _router(installation: MeshInstallation, mode: str, *, max_age: float = 45, requests: list[str] | None = None):
    policy = LocalMeshPolicy(
        mode=mode,  # type: ignore[arg-type]
        local=LocalMeshVocabulary(installation),
        max_age_days=max_age,
        request_update=(lambda: requests.append("update")) if requests is not None else None,
    )
    network = FakeNetwork()
    return MeshVocabularyRouter(policy=policy, network=None if mode == "local" else network), network


async def test_local_lookup_keeps_only_exact_term_matches(tmp_path: Path) -> None:
    vocabulary = LocalMeshVocabulary(_install(tmp_path / "mesh"))

    found = await vocabulary.lookup_mesh_records(["Postoperative Delirium", "ICU", "deliriums"])

    assert [record.preferred for record in found[term_key("postoperative delirium")]] == ["Emergence Delirium"]
    assert found[term_key("ICU")] == ()
    [delirium] = found[term_key("delirium")]
    assert (delirium.uid, delirium.mesh_ui, delirium.record_type) == ("D003693", "D003693", "descriptor")


async def test_hybrid_uses_the_fresh_local_store_without_contacting_ncbi(tmp_path: Path) -> None:
    router, network = _router(_install(tmp_path / "mesh"), "hybrid")

    found = await router.lookup_mesh_records(["postoperative delirium"])

    assert found[term_key("postoperative delirium")][0].preferred == "Emergence Delirium"
    assert network.calls == []
    assert router.describe() == {
        "mode": "hybrid",
        "source": "local",
        "reason": "fresh",
        "production_year": 2026,
        "built_at": router.policy.local.installation.current().built_at,  # type: ignore[union-attr]
    }


async def test_hybrid_without_installation_uses_ncbi_and_requests_an_install(tmp_path: Path) -> None:
    requests: list[str] = []
    router, network = _router(MeshInstallation(tmp_path / "mesh"), "hybrid", requests=requests)

    found = await router.lookup_mesh_records(["delirium"])

    assert found[term_key("delirium")] == (NETWORK_RECORD,)
    assert network.calls == [["delirium"]]
    assert requests == ["update"]
    assert router.describe()["reason"] == "local not_installed"


async def test_hybrid_treats_a_long_unchecked_store_as_stale(tmp_path: Path) -> None:
    requests: list[str] = []
    installation = _install(tmp_path / "mesh", checked="2020-01-01T00:00:00Z")
    router, network = _router(installation, "hybrid", max_age=45, requests=requests)

    await router.lookup_mesh_records(["delirium"])

    assert network.calls == [["delirium"]]
    assert requests
    assert router.describe()["reason"] == "local stale"


async def test_hybrid_degrades_to_ncbi_when_the_store_breaks(tmp_path: Path) -> None:
    installation = _install(tmp_path / "mesh")
    router, network = _router(installation, "hybrid")
    reader = installation.reader()
    assert reader is not None
    reader.close()  # a later query on a closed connection fails like a corrupted file would

    found = await router.lookup_mesh_records(["delirium"])
    again = await router.lookup_mesh_records(["propofol"])

    assert found[term_key("delirium")] == (NETWORK_RECORD,)
    assert term_key("propofol") in again
    assert len(network.calls) == 2
    assert router.describe()["source"] == "ncbi"
    assert router.describe()["reason"].startswith("local store failed")


async def test_local_mode_never_falls_back_to_ncbi(tmp_path: Path) -> None:
    router, _network = _router(MeshInstallation(tmp_path / "mesh"), "local")

    with pytest.raises(LocalMeshUnavailableError) as raised:
        await router.lookup_mesh_records(["delirium"])
    assert raised.value.operation == "local_mesh_lookup"

    installed, _ = _router(_install(tmp_path / "other"), "local")
    assert (await installed.lookup_mesh_records(["EEG"]))[term_key("EEG")][0].preferred == "Electroencephalography"


async def test_network_mode_ignores_an_installed_store(tmp_path: Path) -> None:
    router, network = _router(_install(tmp_path / "mesh"), "network")

    await router.lookup_mesh_records(["delirium"])

    assert network.calls == [["delirium"]]
    assert router.describe() == {"mode": "network", "source": "ncbi", "reason": "mode=network"}


class FakeUpdater:
    def __init__(self, installation: MeshInstallation, status: str = "installed") -> None:
        self.installation = installation
        self.status = status
        self.calls = 0

    def update(self, *, year: int | None = None) -> UpdateResult:
        self.calls += 1
        if self.status == "installed":
            _install(self.installation.root)
        return UpdateResult(status=self.status)  # type: ignore[arg-type]


def test_maintenance_is_due_for_a_missing_or_old_store_but_backs_off_after_failure(tmp_path: Path) -> None:
    installation = MeshInstallation(tmp_path / "mesh")
    maintenance = MeshMaintenance(FakeUpdater(installation), interval_hours=24)  # type: ignore[arg-type]
    assert maintenance.due() is True

    installation.write_state({"sources": {}, "last_check": "2999-01-01T00:00:00Z", "last_result": "failed"})
    assert maintenance.due() is False  # failed moments ago: wait an hour

    _install(tmp_path / "mesh", checked="2999-01-01T00:00:00Z")
    installation.write_state({"sources": {}, "last_check": "2999-01-01T00:00:00Z", "last_result": "up_to_date"})
    assert maintenance.due() is False
    installation.write_state({"sources": {}, "last_check": "2020-01-01T00:00:00Z", "last_result": "up_to_date"})
    assert maintenance.due() is True


async def test_maintenance_installs_in_the_background_and_invalidates_the_policy(tmp_path: Path) -> None:
    installation = MeshInstallation(tmp_path / "mesh")
    published: list[str] = []
    updater = FakeUpdater(installation)
    maintenance = MeshMaintenance(updater, interval_hours=24, on_published=lambda: published.append("yes"))  # type: ignore[arg-type]

    maintenance.start()
    for _ in range(100):
        if published:
            break
        await asyncio.sleep(0.01)
    await maintenance.stop()

    assert updater.calls == 1
    assert published == ["yes"]
    assert installation.current() is not None
    assert maintenance.running is False


async def test_request_wakes_the_maintenance_loop(tmp_path: Path) -> None:
    installation = _install(tmp_path / "mesh", checked="2999-01-01T00:00:00Z")
    installation.write_state({"sources": {}, "last_check": "2999-01-01T00:00:00Z", "last_result": "up_to_date"})
    updater = FakeUpdater(installation, status="up_to_date")
    maintenance = MeshMaintenance(updater, interval_hours=24)  # type: ignore[arg-type]

    maintenance.start()
    await asyncio.sleep(0.05)
    assert updater.calls == 0  # not due
    installation.write_state({"sources": {}, "last_check": "2020-01-01T00:00:00Z", "last_result": "up_to_date"})
    maintenance.request()
    for _ in range(100):
        if updater.calls:
            break
        await asyncio.sleep(0.01)
    await maintenance.stop()

    assert updater.calls == 1


async def test_container_strategy_generator_answers_mesh_from_the_local_store(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from pubmed_search.container import ApplicationContainer
    from pubmed_search.infrastructure.mesh.runtime import reset_mesh_runtimes
    from pubmed_search.infrastructure.ncbi.strategy import SearchStrategyGenerator
    from pubmed_search.shared.settings import reset_settings_cache

    _install(tmp_path / "mesh")
    monkeypatch.setenv("PUBMED_MESH_DIR", str(tmp_path / "mesh"))
    monkeypatch.setenv("PUBMED_MESH_RESOLVER", "hybrid")
    reset_settings_cache()
    reset_mesh_runtimes()

    async def no_ncbi(self, phrases):
        raise AssertionError("NCBI MeSH must not be contacted while the local store is fresh")

    monkeypatch.setattr(SearchStrategyGenerator, "lookup_mesh_records", no_ncbi)
    try:
        container = ApplicationContainer()
        container.config.from_dict({"email": "test@example.com", "api_key": None, "data_dir": str(tmp_path)})
        generator = container.strategy_generator()

        info = await generator.get_mesh_info("postoperative delirium")  # type: ignore[attr-defined]

        assert info is not None
        assert info["preferred_term"] == "Emergence Delirium"
        assert info["mesh_ui"] == "D000071257"
        assert generator.mesh_vocabulary_provenance()["source"] == "local"  # type: ignore[attr-defined]
    finally:
        reset_settings_cache()
        reset_mesh_runtimes()


def test_state_file_is_plain_json(tmp_path: Path) -> None:
    installation = _install(tmp_path / "mesh")
    assert json.loads(installation.state_file.read_text())["last_success"] == "2099-01-01T00:00:00Z"


async def test_shared_maintenance_keeps_running_until_its_last_owner_releases_it(tmp_path: Path) -> None:
    """Two servers on one installation: closing the first must not stop updates for the second."""
    installation = _install(tmp_path / "mesh", checked="2999-01-01T00:00:00Z")
    installation.write_state({"sources": {}, "last_check": "2999-01-01T00:00:00Z", "last_result": "up_to_date"})
    maintenance = MeshMaintenance(FakeUpdater(installation, status="up_to_date"), interval_hours=24)  # type: ignore[arg-type]

    maintenance.acquire()
    maintenance.acquire()
    await maintenance.release()
    assert maintenance.running is True
    await maintenance.release()
    assert maintenance.running is False


def test_a_task_left_on_another_event_loop_is_replaced_on_the_callers_loop(tmp_path: Path) -> None:
    installation = _install(tmp_path / "mesh", checked="2999-01-01T00:00:00Z")
    installation.write_state({"sources": {}, "last_check": "2999-01-01T00:00:00Z", "last_result": "up_to_date"})
    maintenance = MeshMaintenance(FakeUpdater(installation, status="up_to_date"), interval_hours=24)  # type: ignore[arg-type]

    async def acquire() -> None:
        maintenance.acquire()

    first = asyncio.new_event_loop()
    try:
        first.run_until_complete(acquire())  # the loop stops; its task stays pending there
        stale = maintenance._task
        assert stale is not None and not stale.done()

        async def second_server() -> bool:
            maintenance.acquire()
            task = maintenance._task
            on_this_loop = task is not None and task.get_loop() is asyncio.get_running_loop()
            await maintenance.release()
            await maintenance.release()
            return on_this_loop

        assert asyncio.run(second_server()) is True
        first.run_until_complete(asyncio.sleep(0))  # deliver the cancellation sent to the first loop
        first.run_until_complete(asyncio.sleep(0))
        assert stale.cancelled()
    finally:
        first.close()


@pytest.mark.parametrize(
    ("scheduler", "auto_update", "resolver", "started"),
    [
        ("true", "true", "hybrid", True),
        ("true", "true", "local", True),
        ("true", "true", "network", False),
        ("true", "false", "hybrid", False),
        ("false", "true", "hybrid", True),  # the pipeline scheduler switch does not govern MeSH updates
    ],
)
def test_server_starts_mesh_maintenance_only_when_enabled(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, scheduler: str, auto_update: str, resolver: str, started: bool
) -> None:
    from pubmed_search.infrastructure.mesh.runtime import reset_mesh_runtimes
    from pubmed_search.presentation.mcp_server import server

    calls: list[MeshMaintenance] = []
    monkeypatch.setattr(MeshMaintenance, "start", lambda self: calls.append(self))
    monkeypatch.setenv("PUBMED_SCHEDULER_ENABLED", scheduler)
    monkeypatch.setenv("PUBMED_MESH_AUTO_UPDATE", auto_update)
    monkeypatch.setenv("PUBMED_MESH_RESOLVER", resolver)
    monkeypatch.setenv("PUBMED_MESH_DIR", str(tmp_path / "mesh"))
    reset_mesh_runtimes()
    try:
        assert (server._start_mesh_maintenance() is not None) is started
        assert len(calls) == int(started)
    finally:
        reset_mesh_runtimes()


async def test_key_collisions_without_the_searched_surface_form_are_rejected(tmp_path: Path) -> None:
    """NLM's C088513 lists "multi-PLE"; its key equals "multiple", but NCBI never returns it for that word."""
    supp = tmp_path / "supp.xml"
    supp.write_text(
        '<?xml version="1.0"?>\n<SupplementalRecordSet LanguageCode = "eng">\n'
        '<SupplementalRecord SCRClass = "1"><SupplementalRecordUI>C088513</SupplementalRecordUI>'
        "<SupplementalRecordName><String>poly(lactic acid-ethylene glycol)</String></SupplementalRecordName>"
        '<ConceptList><Concept PreferredConceptYN="Y"><TermList>'
        "<Term><String>poly(lactic acid-ethylene glycol)</String></Term><Term><String>multi-PLE</String></Term>"
        "</TermList></Concept></ConceptList></SupplementalRecord>\n</SupplementalRecordSet>\n",
        encoding="utf-8",
    )
    installation = MeshInstallation(tmp_path / "mesh")
    target = installation.new_version_path(2026)
    build_store(target, production_year=2026, sources={"supplementary": supp})
    installation.publish(target)
    vocabulary = LocalMeshVocabulary(installation)

    assert (await vocabulary.lookup_mesh_records(["multiple"]))[term_key("multiple")] == ()
    written = await vocabulary.lookup_mesh_records(["multi-PLE"])
    assert [record.preferred for record in written[term_key("multi-PLE")]] == ["poly(lactic acid-ethylene glycol)"]
