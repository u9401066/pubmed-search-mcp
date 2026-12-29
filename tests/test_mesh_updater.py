"""Local MeSH updater: conditional downloads, incremental rebuilds and safe failures."""

from __future__ import annotations

import gzip
import json
import os
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

import httpx
import pytest

from pubmed_search.domain.services.mesh_phrase_matching import term_key
from pubmed_search.infrastructure.mesh.installation import KEEP_VERSIONS, MeshInstallation
from pubmed_search.infrastructure.mesh.updater import NLM_MESH_XML_URL, MeshUpdater
from tests.test_mesh_local_store import as_schema

FIXTURES = Path(__file__).parent / "fixtures" / "mesh"
DESC = (FIXTURES / "desc2026_sample.xml").read_bytes()
SUPP = (FIXTURES / "supp2026_sample.xml").read_bytes()


@dataclass
class FakeNLM:
    """Serves desc/supp gzip files like nlmpubs: ETags, 304s and Content-Encoding: gzip."""

    files: dict[str, bytes] = field(default_factory=dict)
    etags: dict[str, str] = field(default_factory=dict)
    requests: list[tuple[str, str, dict[str, str]]] = field(default_factory=list)
    truncate: set[str] = field(default_factory=set)
    archived: set[str] = field(default_factory=set)
    outage: bool = False
    revision: int = 0

    def publish(self, name: str, xml: bytes) -> None:
        self.revision += 1
        self.files[name] = gzip.compress(xml)
        self.etags[name] = f'"{self.revision}-{len(xml)}"'

    def handler(self, request: httpx.Request) -> httpx.Response:
        name = request.url.path.rsplit("/", 1)[-1]
        self.requests.append((request.method, name, dict(request.headers)))
        if self.outage and "2027" in name:
            return httpx.Response(503)
        directory = f"/{name[4:8]}/xmlmesh/" if name in self.archived else "/MESH_FILES/xmlmesh/"
        if name not in self.files or directory not in request.url.path:
            return httpx.Response(302, headers={"Location": "https://www.nlm.nih.gov/"})
        etag = self.etags[name]
        if request.headers.get("If-None-Match") == etag:
            return httpx.Response(304, headers={"ETag": etag})
        body = self.files[name]
        headers = {"ETag": etag, "Last-Modified": "Wed, 12 Aug 2026 18:33:47 GMT", "Content-Encoding": "gzip"}
        if request.method == "HEAD":
            return httpx.Response(200, headers={**headers, "Content-Length": str(len(body))})
        if name in self.truncate:
            partial = httpx.ByteStream(body[: len(body) // 2])
            return httpx.Response(200, stream=partial, headers={**headers, "Content-Length": str(len(body))})
        return httpx.Response(200, stream=httpx.ByteStream(body), headers=headers)

    def downloads(self) -> list[str]:
        return [name for method, name, headers in self.requests if method == "GET" and "if-none-match" not in headers]


def _updater(tmp_path: Path, nlm: FakeNLM, *, year: int = 2026) -> MeshUpdater:
    return MeshUpdater(
        MeshInstallation(tmp_path / "mesh"),
        client_factory=lambda: httpx.Client(transport=httpx.MockTransport(nlm.handler), follow_redirects=False),
        today=lambda: datetime(year, 12, 1, tzinfo=timezone.utc),
    )


def _lookup(installation: MeshInstallation, phrase: str) -> list[str]:
    reader = installation.reader()
    assert reader is not None
    return [record.preferred for record in reader.records_for_keys([term_key(phrase)])[term_key(phrase)]]


@pytest.fixture
def nlm() -> FakeNLM:
    server = FakeNLM()
    server.publish("desc2026.gz", DESC)
    server.publish("supp2026.gz", SUPP)
    return server


def test_first_update_installs_and_an_unchanged_check_downloads_nothing(tmp_path: Path, nlm: FakeNLM) -> None:
    updater = _updater(tmp_path, nlm)

    first = updater.update()
    assert first.status == "installed"
    assert first.production_year == 2026
    assert _lookup(updater.installation, "postoperative delirium") == ["Emergence Delirium"]

    nlm.requests.clear()
    second = updater.update()
    assert second.status == "up_to_date"
    assert sorted(second.not_modified) == ["desc2026.gz", "supp2026.gz"]
    assert nlm.downloads() == []
    status = updater.installation.status()
    assert status["installed"] is True
    assert status["last_result"] == "up_to_date"
    assert status["sources"]["desc2026.gz"]["etag"] == nlm.etags["desc2026.gz"]
    assert not list((tmp_path / "mesh" / "downloads").glob("*"))


def test_a_store_of_the_earlier_schema_serves_until_it_is_rebuilt_in_full(tmp_path: Path, nlm: FakeNLM) -> None:
    updater = _updater(tmp_path, nlm)
    updater.update()
    version = updater.installation.current()
    assert version is not None
    as_schema("1", version.path)
    installation = MeshInstallation(tmp_path / "mesh")
    assert _lookup(installation, "postoperative delirium") == ["Emergence Delirium"]

    # The files are unchanged, but the store lacks what this version keeps of them.
    nlm.requests.clear()
    result = updater.update()
    assert result.status == "updated" and sorted(nlm.downloads()) == ["desc2026.gz", "supp2026.gz"]
    assert result.report is not None and result.report.incremental is False
    reader = installation.reader()
    assert reader is not None and not reader.lacks
    record = reader.record("D000071257")
    assert record is not None and record.year_introduced == "2017"
    assert updater.update().status == "up_to_date"


def test_changed_supplementary_file_is_applied_incrementally(tmp_path: Path, nlm: FakeNLM) -> None:
    updater = _updater(tmp_path, nlm)
    updater.update()
    renamed = SUPP.replace(b"<String>remimazolam</String>", b"<String>remimazolam besylate</String>")
    nlm.publish("supp2026.gz", renamed)

    result = updater.update()

    assert result.status == "updated"
    assert result.downloaded == ["supp2026.gz"]
    assert result.report is not None
    assert result.report.incremental is True
    assert (result.report.changed, result.report.added, result.report.removed) == (1, 0, 0)
    assert _lookup(updater.installation, "remimazolam besylate") == ["remimazolam besylate"]
    assert _lookup(updater.installation, "delirium") == ["Delirium"]  # descriptors kept from the base


def test_truncated_download_fails_and_keeps_the_published_version(tmp_path: Path, nlm: FakeNLM) -> None:
    updater = _updater(tmp_path, nlm)
    updater.update()
    before = updater.installation.current()
    nlm.publish("supp2026.gz", SUPP.replace(b"bevonium", b"bevonium two"))
    nlm.truncate.add("supp2026.gz")

    result = updater.update()

    assert result.status == "failed"
    assert result.error == "MeshDownloadError: supp2026.gz download was truncated"
    assert updater.installation.current() == before
    state = updater.installation.read_state()
    assert state["last_result"] == "failed"
    assert state["sources"]["supp2026.gz"]["etag"] != nlm.etags["supp2026.gz"]  # retried next time
    assert not list((tmp_path / "mesh" / "downloads").glob("*"))


def test_missing_calendar_year_falls_back_to_the_previous_year(tmp_path: Path, nlm: FakeNLM) -> None:
    updater = _updater(tmp_path, nlm, year=2027)

    result = updater.update()

    assert result.status == "installed"
    assert result.production_year == 2026
    assert ("HEAD", "desc2027.gz") in [(method, name) for method, name, _headers in nlm.requests]


def test_an_outage_of_nlm_does_not_bring_back_the_previous_year(tmp_path: Path, nlm: FakeNLM) -> None:
    nlm.publish("desc2027.gz", DESC)
    nlm.publish("supp2027.gz", SUPP)
    updater = _updater(tmp_path, nlm, year=2027)
    assert updater.update().production_year == 2027
    nlm.outage = True

    result = updater.update()

    assert (result.status, result.error) == ("failed", "HTTPStatusError: NLM answered HTTP 503")
    current = updater.installation.current()
    assert current is not None and current.production_year == 2027


@pytest.mark.parametrize(("today", "pinned"), [(2026, None), (2027, None), (2028, 2026)])
def test_files_moved_to_the_year_archive_are_found(
    tmp_path: Path, nlm: FakeNLM, today: int, pinned: int | None
) -> None:
    """Every December NLM moves the current year's files out of MESH_FILES."""
    nlm.archived = {"desc2026.gz", "supp2026.gz"}

    result = _updater(tmp_path, nlm, year=today).update(year=pinned)

    assert (result.status, result.production_year) == ("installed", 2026)


def test_a_move_to_the_archive_downloads_nothing_again(tmp_path: Path, nlm: FakeNLM) -> None:
    _updater(tmp_path, nlm).update()
    nlm.archived = {"desc2026.gz", "supp2026.gz"}
    downloads = nlm.downloads()

    assert _updater(tmp_path, nlm).update().status == "up_to_date"
    assert nlm.downloads() == downloads


def test_new_production_year_rebuilds_from_scratch(tmp_path: Path, nlm: FakeNLM) -> None:
    _updater(tmp_path, nlm).update()
    nlm.publish("desc2027.gz", DESC)
    nlm.publish("supp2027.gz", SUPP)

    result = _updater(tmp_path, nlm, year=2027).update()

    assert result.status == "updated"
    assert result.production_year == 2027
    assert result.report is not None
    assert result.report.incremental is False
    current = MeshInstallation(tmp_path / "mesh").current()
    assert current is not None
    assert current.production_year == 2027


def test_only_the_current_and_previous_versions_are_kept(tmp_path: Path, nlm: FakeNLM) -> None:
    updater = _updater(tmp_path, nlm)
    for index in range(4):
        nlm.publish("supp2026.gz", SUPP.replace(b"bevonium", f"bevonium {index}".encode()))
        assert updater.update(force=index == 0).status in {"installed", "updated"}
        time.sleep(0.01)

    versions = list((tmp_path / "mesh" / "versions").glob("mesh-*.sqlite"))
    assert len(versions) == KEEP_VERSIONS
    current = updater.installation.current()
    assert current is not None
    assert current.path in versions


def test_concurrent_update_reports_busy_and_abandoned_lock_is_replaced(tmp_path: Path, nlm: FakeNLM) -> None:
    updater = _updater(tmp_path, nlm)
    lock = updater.installation.lock_file
    lock.parent.mkdir(parents=True)
    lock.write_text("123 2026-12-01T00:00:00Z\n")

    assert updater.update().status == "busy"
    assert updater.installation.current() is None

    old = time.time() - 4 * 3600
    os.utime(lock, (old, old))
    assert updater.update().status == "installed"
    assert not lock.exists()


def test_reader_switches_to_a_newly_published_version(tmp_path: Path, nlm: FakeNLM) -> None:
    updater = _updater(tmp_path, nlm)
    updater.update()
    installation = MeshInstallation(tmp_path / "mesh")
    assert _lookup(installation, "remimazolam") == ["remimazolam"]

    nlm.publish("supp2026.gz", SUPP.replace(b"<String>remimazolam</String>", b"<String>remimazolam tosilate</String>"))
    assert updater.update().status == "updated"

    assert _lookup(installation, "remimazolam tosilate") == ["remimazolam tosilate"]


def test_only_https_directory_urls_are_accepted(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="https://"):
        MeshUpdater(MeshInstallation(tmp_path), base_url="http://nlmpubs.nlm.nih.gov/")
    assert NLM_MESH_XML_URL.startswith("https://nlmpubs.nlm.nih.gov/")


def test_current_pointer_outside_versions_is_ignored(tmp_path: Path, nlm: FakeNLM) -> None:
    updater = _updater(tmp_path, nlm)
    updater.update()
    pointer = tmp_path / "mesh" / "current.json"
    pointer.write_text(json.dumps({"file": "../elsewhere.sqlite"}))

    assert updater.installation.current() is None
