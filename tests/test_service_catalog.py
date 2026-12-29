"""The catalog of external services agrees with the code that contacts them.

A new host in the source, a new module that sends requests, a new key in one of
the two registries or a new link source fails here until the catalog knows it,
and the other way round.
"""

from __future__ import annotations

import ast
import re
from collections import defaultdict
from importlib import import_module
from pathlib import Path
from unittest.mock import MagicMock

import httpx
import pytest

from pubmed_search.application.fulltext.article_ids import EUROPE_PMC_IDS, NCBI_IDS
from pubmed_search.application.fulltext.registry import DEFAULT_POLICIES, DEFAULT_SOURCES
from pubmed_search.infrastructure.decision_model import decision_model_from_settings
from pubmed_search.infrastructure.http import safe_outbound
from pubmed_search.infrastructure.sources.browser_session import BrowserSessionFetcher
from pubmed_search.infrastructure.sources.openurl import OpenURLConfig
from pubmed_search.infrastructure.sources.registry import get_source_registry
from pubmed_search.infrastructure.sources.service_catalog import (
    EXTERNAL_SERVICES,
    LOCAL_SEARCH_KEYS,
    ROLES,
    STEP_SWITCHES,
)
from pubmed_search.infrastructure.sources.service_status import (
    default_values,
    fulltext_route,
    link_sources,
    on_by_default,
    other_seconds,
    route_rows,
    seconds_between_requests,
    service_rows,
    service_state,
    with_role,
)
from pubmed_search.shared.settings import load_settings

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "src" / "pubmed_search"
CATALOG = SOURCE / "infrastructure" / "sources" / "service_catalog.py"
BY_KEY = {service.key: service for service in EXTERNAL_SERVICES}

#: Hosts that the source names and never sends a request to, each with the reason.
NEVER_REQUESTED = {
    "127.0.0.1": "this machine",
    "localhost": "this machine",
    "metadata.google.internal": "refused: the inner address of a cloud machine",
    "pubmed-search-mcp.local": "made-up issuer of the server's own tokens",
    "example.org": "example address",
    "sfx.library.edu": "example of a library resolver in a help text",
    "your.library.edu": "example of a library resolver in a help text",
    "github.com": "links to this project, also in the User-Agent",
    "pubmed.ncbi.nlm.nih.gov": "links for the reader; records come from E-utilities",
    "ncbi.nlm.nih.gov": "ending by which NCBI addresses are recognised",
    "ftp.ncbi.nlm.nih.gov": "recognised in image addresses; NCBI retired it for articles",
    "www.europepmc.org": "recognised in image addresses; europepmc.org is asked",
    "openalex.org": "prefix of OpenAlex identifiers",
    "orcid.org": "prefix of author identifiers",
    "hdl.handle.net": "recognised as a resolver, never built",
    "dx.doi.org": "old prefix of a DOI, taken off",
    "www.doi.org": "old prefix of a DOI, taken off",
    "preprints.org": "recognised in the journal name or address of a record",
    "creativecommons.org": "address of a license",
    "www.creativecommons.org": "address of a license",
    "www.w3.org": "XML namespace",
    "graphml.graphdrawing.org": "XML namespace",
    "jamanetwork.com": "Referer of a file that an article links to (publisher_sites)",
    "linkinghub.elsevier.com": "recognised on the way to a publisher (publisher_sites)",
    "dev.elsevier.com": "address of API documentation",
    "developer.clarivate.com": "address of API documentation",
    "drks.de": "trial registry link for the reader",
    "ensaiosclinicos.gov.br": "trial registry link for the reader",
    "euclinicaltrials.eu": "trial registry link for the reader",
    "jrct.mhlw.go.jp": "trial registry link for the reader",
    "onderzoekmetmensen.nl": "trial registry link for the reader",
    "slctr.lk": "trial registry link for the reader",
    "trialsearch.who.int": "trial registry link for the reader",
    "www.anzctr.org.au": "trial registry link for the reader",
    "www.clinicaltrialsregister.eu": "trial registry link for the reader",
    "www.isrctn.com": "trial registry link for the reader",
    "hollis.harvard.edu": "library resolver preset; the address of the operator's choice (openurl)",
    "idiscover.lib.cam.ac.uk": "library resolver preset (openurl)",
    "mit.primo.exlibrisgroup.com": "library resolver preset (openurl)",
    "ncku.primo.exlibrisgroup.com": "library resolver preset (openurl)",
    "nthu.primo.exlibrisgroup.com": "library resolver preset (openurl)",
    "ntu.primo.exlibrisgroup.com": "library resolver preset (openurl)",
    "nycu.primo.exlibrisgroup.com": "library resolver preset (openurl)",
    "resolver.ebscohost.com": "library resolver preset (openurl)",
    "searchworks.stanford.edu": "library resolver preset (openurl)",
    "solo.bodleian.ox.ac.uk": "library resolver preset (openurl)",
    "yale.primo.exlibrisgroup.com": "library resolver preset (openurl)",
}

_URL_HOST = re.compile(r"https?://([^/\s\"'<>?#:)\\]+)")
#: Modules that send requests and stand behind no entry of their own, each with the reason.
SENDS_FOR_OTHERS = {
    "infrastructure/http/safe_outbound.py": "sends what the clients ask for",
    "infrastructure/sources/base_client.py": "base of the clients",
    "infrastructure/sources/fulltext_fetch.py": "reads the files for sources.fulltext_download",
    "infrastructure/sources/official_generated_clients.py": "builds clients for the modules of the entries",
    "presentation/mcp_server/tools/openurl.py": "tests the resolver of the entry openurl",
    "presentation/mcp_server/tools/vision_search.py": "reads the one image address that the caller gives",
    "shared/async_utils.py": "makes the HTTP clients",
}
#: What a module imports or calls to send a request. All of infrastructure/ncbi sends through ncbi.base.
_SENDERS = {"BaseAPIClient", "create_async_http_client", "fetch_public_url", "get_shared_async_client"}
_HTTP_CLIENTS = {"httpx.AsyncClient", "httpx.Client"}

#: A constant that is a host and nothing else: three labels or more, or two with a domain that sites use.
#: Not seen is a bare name of two labels under a domain that is missing here; as part of a URL it is.
_BARE_HOST = re.compile(
    r"(?:[a-z0-9-]+\.){2,}[a-z]{2,}|[a-z0-9-]+\.(?:[a-z]{2}|com|org|net|gov|edu|int|info|biz|science|health|dev|app|cloud"
    r"|online|network|academy|library|museum|site|tech|xyz|bio|pub|press|wiki)"
)
#: Constants that look like a host and are none.
_NO_HOST = re.compile(r"(?:http\.response|rft)\.\w+|.+\.(?:md|js|py|json|xml|pdf)")
#: What stands for a value that is only known at run time.
_UNKNOWN = "{}"


def hosts_in(tree: ast.AST) -> dict[str, int]:
    """Each host in the string constants of a module, with its line; docstrings and comments do not count."""
    skipped: set[int] = set()
    texts: list[tuple[str, int]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant):
            skipped.add(id(node.value))
        elif isinstance(node, ast.JoinedStr):
            skipped.update(id(part) for part in node.values)
            parts = [part.value if isinstance(part, ast.Constant) else _UNKNOWN for part in node.values]
            texts.append(("".join(map(str, parts)), node.lineno))
    texts += [
        (node.value, node.lineno)
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in skipped
    ]
    found: dict[str, int] = {}
    for text, line in texts:
        plain = text.replace("\\.", ".")  # a regular expression names a host as well
        bare = _BARE_HOST.fullmatch(plain) and not _NO_HOST.fullmatch(plain)
        names = _URL_HOST.findall(plain) + ([plain] if bare else [])
        for name in names:
            if name.strip("{}%s"):  # the whole host is a value: an address of the operator or of an article
                found.setdefault(name.lower().rstrip("."), line)
    return found


@pytest.fixture(scope="module")
def mentioned() -> dict[str, list[str]]:
    places: dict[str, list[str]] = defaultdict(list)
    for path in sorted(SOURCE.rglob("*.py")):
        if path != CATALOG:
            for host, line in hosts_in(ast.parse(path.read_text(encoding="utf-8"))).items():
                places[host].append(f"{path.relative_to(ROOT)}:{line}")
    return places


def test_the_scan_sees_requests_and_not_prose() -> None:
    module = ast.parse(
        '"""See https://in-a-docstring.org/."""\n'
        "# https://in-a-comment.org/\n"
        'API = "https://api.plain.org/v1"\n'
        'url = f"https://api.formatted.org/{key}?a=b"\n'
        'partly = f"https://www.{server}.org/x"\n'
        'operator = f"https://{host}/x"\n'
        'HOSTS = {"bare.example.com", "report.json", "query.term"}\n'
        'BASE = "api.altmetric.io"\n'
        'url = f"https://{BASE}/v1"\n'
        'more = httpx.URL(scheme="https", host="api.jst.go.jp"), "zenodo.cern.ch", "hal.science", "y.org.au", "doi.io"\n'
    )
    assert set(hosts_in(module)) == {
        "api.plain.org",
        "api.formatted.org",
        "www.{}.org",
        "bare.example.com",
        "api.altmetric.io",
        "api.jst.go.jp",
        "zenodo.cern.ch",
        "hal.science",
        "doi.io",
        "y.org.au",
    }


def test_every_host_in_the_source_is_in_the_catalog(mentioned: dict[str, list[str]]) -> None:
    known = {host for service in EXTERNAL_SERVICES for host in service.hosts}
    unknown = {host: places for host, places in mentioned.items() if host not in known | NEVER_REQUESTED.keys()}
    assert unknown == {}, (
        "The source names hosts that the catalog does not know. If a request goes there, add the host to an entry of "
        "EXTERNAL_SERVICES in src/pubmed_search/infrastructure/sources/service_catalog.py, or a new entry. If it is "
        "only printed or compared, add it to NEVER_REQUESTED in this file with the reason. A host with {} is put "
        f"together at run time: write out the whole names. Found: {unknown}"
    )


def test_every_listed_host_is_still_in_the_source(mentioned: dict[str, list[str]]) -> None:
    gone = {
        f"{service.key}: {host}" for service in EXTERNAL_SERVICES for host in service.hosts if host not in mentioned
    }
    assert gone == set(), "The catalog lists hosts that no code mentions; remove them there"
    assert set(NEVER_REQUESTED) - set(mentioned) == set(), "NEVER_REQUESTED lists hosts that no code mentions"
    both = {host for service in EXTERNAL_SERVICES for host in service.hosts} & set(NEVER_REQUESTED)
    assert both == set(), "A host is requested or it is not"


def test_each_entry_names_the_module_that_has_its_hosts() -> None:
    for service in EXTERNAL_SERVICES:
        named: set[str] = set()
        for module in service.modules:
            path = SOURCE / "infrastructure" / (module.replace(".", "/") + ".py")
            assert path.is_file(), f"{service.key}: no module {module}"
            named |= set(hosts_in(ast.parse(path.read_text(encoding="utf-8"))))
        built_in = {"eutils.ncbi.nlm.nih.gov", "doi.org"}  # by Bio.Entrez and by shared/article_identity.py
        assert set(service.hosts) - named <= built_in, f"{service.key}: its modules do not name {service.hosts}"


def sends_requests(tree: ast.AST) -> bool:
    """Whether a module imports one of the ways to send a request, or names an HTTP client outside of annotations."""
    typed: set[int] = set()
    for node in ast.walk(tree):
        for annotation in (getattr(node, "annotation", None), getattr(node, "returns", None)):
            if isinstance(annotation, ast.AST):
                typed.update(id(part) for part in ast.walk(annotation))
    return any(
        (isinstance(node, ast.ImportFrom) and any(alias.name in _SENDERS for alias in node.names))
        or (isinstance(node, ast.Attribute) and id(node) not in typed and ast.unparse(node) in _HTTP_CLIENTS)
        for node in ast.walk(tree)
    )


def test_every_module_that_sends_requests_stands_behind_an_entry() -> None:
    """Finds a service whose address the operator sets, which has no host in the source."""
    found = {
        path.relative_to(SOURCE).as_posix()
        for path in SOURCE.rglob("*.py")
        if sends_requests(ast.parse(path.read_text(encoding="utf-8")))
    }
    listed = {
        f"infrastructure/{module.replace('.', '/')}.py" for service in EXTERNAL_SERVICES for module in service.modules
    }
    assert found - listed - SENDS_FOR_OTHERS.keys() == set(), (
        "These modules send requests and no entry of EXTERNAL_SERVICES names them. Add an entry, or the module to the "
        "entry it belongs to, or to SENDS_FOR_OTHERS in this file with the reason"
    )
    assert SENDS_FOR_OTHERS.keys() - found == set(), "SENDS_FOR_OTHERS lists modules that send nothing"


def test_the_fixed_hosts_of_the_url_guard_are_known() -> None:
    known = {host for service in EXTERNAL_SERVICES for host in service.hosts}
    assert known >= safe_outbound._FIXED_HOSTS


def test_the_catalog_and_the_search_registry_name_the_same_sources() -> None:
    registered = set(get_source_registry().capability_manifest())
    listed = [key for service in EXTERNAL_SERVICES for key in service.search_keys]
    assert registered - set(listed) - LOCAL_SEARCH_KEYS == set(), "In registry.py, without an entry in the catalog"
    assert set(listed) - registered == set(), "In the catalog, unknown to registry.py"
    assert len(listed) == len(set(listed)), "One service stands behind each key"
    assert registered >= LOCAL_SEARCH_KEYS


def test_the_catalog_and_the_fulltext_registry_name_the_same_steps() -> None:
    registered = {source.key for source in DEFAULT_SOURCES} | {EUROPE_PMC_IDS, NCBI_IDS}
    listed = {key for service in EXTERNAL_SERVICES for key in service.fulltext_keys}
    assert registered == listed, "fulltext_keys of the catalog and application/fulltext/registry.py differ"
    links = {key for service in EXTERNAL_SERVICES for key in service.link_keys}
    assert links == {step.key for step in link_sources()}, (
        "link_keys of the catalog and FulltextDownloader._build_link_source_calls differ"
    )
    read = {service.key for service in EXTERNAL_SERVICES if service.fulltext_keys or service.link_keys}
    assert read == {service.key for service in EXTERNAL_SERVICES if "fulltext" in service.roles}


def test_credentials_agree_with_the_registry_and_the_settings() -> None:
    names = set(default_values())
    for service in EXTERNAL_SERVICES:
        used = {name for credential in service.credentials for name in credential.names} | set(service.switches)
        assert used <= names, f"{service.key}: no such setting"
        for key in service.search_keys:
            definition = get_source_registry().get(key)
            if definition is None:
                continue  # the test of the search registry says so
            assert set(definition.required_env_vars) <= used
            assert definition.enable_env_var is None or definition.enable_env_var in service.switches
            assert service.licensed == (definition.access_tier == "commercial")
            assert not definition.enabled_by_default or not service.licensed


def test_the_route_to_a_full_text_follows_the_policy() -> None:
    route = fulltext_route()
    first = [step.key for step in route if not step.together]
    policies = {policy.key: [key for key in policy.sources if key != "extended"] for policy in DEFAULT_POLICIES}
    assert first == ["article_ids", *policies["structured_first"]]
    # Without a PMCID the same steps remain that can be asked without one.
    without = [step.key for step in route if not step.together and step.asked_with != ("pmcid",)]
    assert (
        without == ["article_ids", *policies["standard_discovery"]] == ["article_ids", *policies["expanded_discovery"]]
    )
    assert all(step.services for step in route), "Each step names who is asked"
    asked = {step.key: step.asked_with for step in link_sources()}
    assert asked["pmc"] == ("pmcid",)
    assert asked["arxiv"] == asked["preprints"] == ("doi",)
    assert [step.key for step in route if step.own_dois] == ["arxiv", "preprints"], "No other DOI reaches them"
    # NCBI's open files, its E-utilities, and Europe PMC only after both.
    assert [service.key for service in with_role("fulltext")][:3] == ["pmc_open_data", "ncbi_pmc", "europe_pmc_files"]


def test_the_pace_is_the_one_the_client_keeps(monkeypatch: pytest.MonkeyPatch) -> None:
    from pubmed_search.infrastructure.ncbi.base import build_ncbi_execution_policy
    from pubmed_search.infrastructure.sources import ncbi_pmc
    from pubmed_search.infrastructure.sources.core import COREClient
    from pubmed_search.infrastructure.sources.crossref import CrossRefClient
    from pubmed_search.infrastructure.sources.europe_pmc import EuropePMCClient
    from pubmed_search.infrastructure.sources.pmc_oa_storage import PMCOpenAccessClient

    monkeypatch.setattr("pubmed_search.infrastructure.sources.crossref.SECONDS_BETWEEN_REQUESTS", 0.5)
    assert CrossRefClient()._min_interval == seconds_between_requests(BY_KEY["crossref"]) == 0.5
    core = BY_KEY["core"]
    assert COREClient()._min_interval == seconds_between_requests(core)
    assert COREClient(api_key="k")._min_interval == seconds_between_requests(core, with_key=True)
    storage = PMCOpenAccessClient()
    assert storage._min_interval == seconds_between_requests(BY_KEY["pmc_open_data"])
    files = "https://www.ebi.ac.uk/europepmc/webservices/rest/PMC1/fullTextXML"
    pace = EuropePMCClient()._execution_policy_for(files).rate_limit
    assert pace and pace.per / pace.rate == seconds_between_requests(BY_KEY["europe_pmc_files"])
    limits = (build_ncbi_execution_policy().rate_limit, build_ncbi_execution_policy(api_key="k").rate_limit)
    # Two clients on one budget of NCBI keep one pace.
    own = (ncbi_pmc.SECONDS_BETWEEN_REQUESTS, ncbi_pmc.SECONDS_BETWEEN_REQUESTS_WITH_KEY)
    assert tuple(limit.per for limit in limits if limit) == own


def test_requests_that_keep_another_pace_are_named() -> None:
    crossref = {other.covers: other_seconds(other.constant) for other in BY_KEY["crossref"].other_paces}
    assert crossref == {"searches": 0.35, "links to a full text": None}
    assert [other_seconds(other.constant) for other in BY_KEY["pmc_article_page"].other_paces] == [0.2]
    assert seconds_between_requests(BY_KEY["pmc_images"]) is None
    for service in EXTERNAL_SERVICES:
        for other in service.other_paces:
            assert other.covers and other.covers_zh
            assert not other.constant or other_seconds(other.constant)
        # A second module with a constant of its own keeps its own pace.
        named = {other.constant for other in service.other_paces}
        own = {
            f"{module}:SECONDS_BETWEEN_REQUESTS"
            for module in service.modules[1:]
            if hasattr(import_module(f"pubmed_search.infrastructure.{module}"), "SECONDS_BETWEEN_REQUESTS")
        }
        assert own <= named, f"{service.key}: name the pace of {sorted(own - named)} in other_paces"


def test_every_open_service_with_a_fixed_address_is_checked_every_week() -> None:
    for service in EXTERNAL_SERVICES:
        if not service.live_check:
            assert service.licensed or not service.hosts, (
                f"{service.key}: add a test to test_provider_contracts_live.py"
            )
            continue
        path, _, name = service.live_check.partition("::")
        tree = ast.parse((ROOT / path).read_text(encoding="utf-8"))
        assert name in {node.name for node in tree.body if isinstance(node, (ast.AsyncFunctionDef, ast.FunctionDef))}, (
            f"{service.key}: {path} has no test {name}"
        )


def test_entries_are_complete() -> None:
    assert len(BY_KEY) == len(EXTERNAL_SERVICES)
    for service in EXTERNAL_SERVICES:
        assert service.roles and set(service.roles) <= ROLES.keys()
        assert service.does.endswith(".") and service.does_zh.endswith("。")
        assert service.api_docs.startswith("https://") or not service.hosts, f"{service.key}: link its documentation"
        assert import_module(f"pubmed_search.infrastructure.{service.modules[0]}")
    assert "once a day" in BY_KEY["mesh_files"].does
    assert default_values()["PUBMED_MESH_UPDATE_INTERVAL_HOURS"] == 24, "The entry mesh_files says once a day"


def _state(key: str) -> tuple[str, str]:
    return service_state(BY_KEY[key], load_settings())


def test_a_new_installation_asks_what_needs_no_setting(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in default_values():
        monkeypatch.delenv(name, raising=False)
    for service in EXTERNAL_SERVICES:
        assert (_state(service.key)[0] == "on") == on_by_default(service), service.key
    assert _state("scopus") == ("off", "set SCOPUS_ENABLED, SCOPUS_API_KEY")
    assert _state("unpaywall") == ("needs_setting", "set UNPAYWALL_EMAIL or NCBI_EMAIL")


def test_the_state_follows_the_settings_and_shows_no_value(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("CORE_API_KEY", raising=False)
    assert _state("core") == ("on", "not set, optional: CORE_API_KEY")
    monkeypatch.setenv("CORE_API_KEY", "secret-core")
    assert _state("core") == ("on", "")

    monkeypatch.setenv("SCOPUS_ENABLED", "true")
    monkeypatch.delenv("SCOPUS_API_KEY", raising=False)
    assert _state("scopus") == ("needs_setting", "set SCOPUS_API_KEY")
    monkeypatch.setenv("SCOPUS_API_KEY", "secret-scopus")
    monkeypatch.setenv("SCOPUS_INSTTOKEN", "secret-token")
    assert _state("scopus") == ("on", "")
    assert get_source_registry().is_enabled("scopus")

    # The built-in address is no contact, and Unpaywall is not asked with it.
    monkeypatch.delenv("UNPAYWALL_EMAIL", raising=False)
    monkeypatch.setenv("NCBI_EMAIL", "pubmed-search@example.com")
    assert _state("unpaywall")[0] == "needs_setting"
    monkeypatch.setenv("NCBI_EMAIL", "secret@library.test")
    assert _state("unpaywall")[0] == "on"

    monkeypatch.setenv("PUBMED_MESH_AUTO_UPDATE", "true")
    monkeypatch.setenv("PUBMED_MESH_RESOLVER", "network")
    assert _state("mesh_files") == ("off", "set PUBMED_MESH_RESOLVER")

    # The kill switch is one of searches: other uses of a service go on, and are not called off.
    monkeypatch.setenv("PUBMED_SEARCH_DISABLED_SOURCES", "scopus,core,openi")
    assert _state("scopus") == ("off", "unified_search leaves out scopus: PUBMED_SEARCH_DISABLED_SOURCES")
    assert _state("core") == ("on", "unified_search leaves out core: PUBMED_SEARCH_DISABLED_SOURCES")
    assert _state("openi") == ("on", "")

    assert "secret" not in str(service_rows(EXTERNAL_SERVICES, load_settings()))


def test_a_configuration_that_the_client_turns_down_is_not_on(monkeypatch: pytest.MonkeyPatch) -> None:
    """The state is the one the client acts on: a set variable alone is not enough."""
    for name in default_values():
        monkeypatch.delenv(name, raising=False)

    model = "PUBMED_DECISION_MODEL_URL"
    for value, says in (("https://secret.example.net/v1", "PUBMED_DECISION_MODEL_ALLOW_REMOTE"), ("secret", model)):
        monkeypatch.setenv(model, value)
        assert not decision_model_from_settings(load_settings()).enabled
        state, why = _state("decision_model")
        assert (state, says in why, "secret" in why) == ("off", True, False)
    monkeypatch.setenv(model, "  ")
    assert _state("decision_model") == ("needs_setting", f"set {model}")
    monkeypatch.setenv(model, "https://secret.example.net/v1")
    monkeypatch.setenv("PUBMED_DECISION_MODEL_ALLOW_REMOTE", "true")
    assert decision_model_from_settings(load_settings()).enabled
    assert _state("decision_model")[0] == "on"

    for name in ("OPENURL_PRESET", "OPENURL_RESOLVER"):
        monkeypatch.setenv(name, "secret-library")
        assert OpenURLConfig.from_env().get_builder() is None
        state, why = _state("openurl")
        assert (state, name in why, "secret" in why) == ("off", True, False)
        monkeypatch.delenv(name)
    monkeypatch.setenv("OPENURL_PRESET", "ntu")
    assert _state("openurl") == ("on", "")

    monkeypatch.setenv("EZPROXY_ENABLED", "true")
    monkeypatch.setenv("EZPROXY_HOST", "secret host")
    monkeypatch.setenv("EZPROXY_COOKIE", "name=secret")
    assert _state("ezproxy") == ("off", "EZPROXY_HOST is not a host name")
    monkeypatch.setenv("EZPROXY_HOST", "ezproxy.lib.example.edu")
    assert _state("ezproxy") == ("on", "")


def test_a_setting_that_drops_a_step_of_the_full_text_is_reported(monkeypatch: pytest.MonkeyPatch) -> None:
    from pubmed_search.infrastructure.sources.fulltext_builder import build_fulltext_service

    def dropped() -> set[str]:
        service = build_fulltext_service(
            load_settings(), europe_pmc_client=MagicMock(), unpaywall_client_factory=MagicMock, core_client_factory=dict
        )
        sources = {
            "pmc_open_access": service._pmc_files_client_factory,
            "ncbi_pmc": service._ncbi_pmc_client_factory,
            "ncbi_metadata": service._ncbi_pmc_client_factory,
            "pmc_html": service._article_page_fetcher,
            "institutional": service._institutional_client_factory,
        }
        return {step for step, source in sources.items() if source is None}

    for name in default_values():
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("EZPROXY_ENABLED", "true")
    monkeypatch.setenv("EZPROXY_HOST", "ezproxy.lib.example.edu")
    monkeypatch.setenv("EZPROXY_COOKIE", "name=value")
    assert dropped() == set()
    assert all(row["on"] for row in route_rows(load_settings()))
    for switch in dict.fromkeys(STEP_SWITCHES.values()):
        with monkeypatch.context() as patch:
            patch.setenv(switch, "false")
            steps = {step for step, name in STEP_SWITCHES.items() if name == switch}
            assert dropped() == steps, switch
            assert {row["step"] for row in route_rows(load_settings()) if not row["on"]} == steps - {"ncbi_metadata"}
            for service in EXTERNAL_SERVICES:
                if steps & set(service.fulltext_keys):
                    state, why = _state(service.key)
                    # Only EZproxy has no other use: the figures of PMC and the pages of publishers are still read.
                    assert state == ("off" if service.key == "ezproxy" else "on") and switch in why


def test_the_browser_broker_reads_its_own_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in default_values():
        monkeypatch.delenv(name, raising=False)
    assert _state("browser_session")[0] == "off"
    monkeypatch.setenv("BROWSER_FETCH_ENABLED", "true")
    monkeypatch.setenv("BROWSER_FETCH_BROKER_URL", "https://secret.example.net/fetch")
    assert _state("browser_session") == (
        "needs_setting",
        "set BROWSER_FETCH_TOKEN or BROWSER_FETCH_CONFIG, BROWSER_FETCH_ALLOWED_HOSTS or BROWSER_FETCH_CONFIG",
    )
    monkeypatch.setenv("BROWSER_FETCH_CONFIG", '{"token": "secret", "allowed_hosts": ["secret.example"]}')
    state, why = _state("browser_session")
    assert state == "off" and "BROWSER_FETCH_REQUIRE_LOCAL=false" in why and "secret" not in why
    monkeypatch.setenv("BROWSER_FETCH_REQUIRE_LOCAL", "false")
    assert BrowserSessionFetcher().is_enabled()
    assert _state("browser_session") == (
        "on",
        "only when get_fulltext gets allow_browser_session=true: BROWSER_FETCH_AUTO is off",
    )
    monkeypatch.setenv("BROWSER_FETCH_AUTO", "true")
    assert _state("browser_session") == ("on", "")


def test_a_source_left_out_of_searches_is_named_alone(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PUBMED_SEARCH_DISABLED_SOURCES", "medrxiv")
    assert _state("europe_pmc") == ("on", "unified_search leaves out medrxiv: PUBMED_SEARCH_DISABLED_SOURCES")
    assert get_source_registry().is_enabled("europe_pmc") and get_source_registry().is_enabled("biorxiv")


@pytest.mark.parametrize(
    "check",
    ["test_pubtator_recognises_a_concept", "test_preprint_servers_serve_a_pdf", "test_pmc_figures_have_images"],
)
async def test_a_weekly_check_fails_when_the_address_is_gone(check: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """These clients report a failure without its reason; a skip would hide a provider that has moved."""
    from tests import test_provider_contracts_live as live

    async def gone(_client: httpx.AsyncClient, request: httpx.Request, **_: object) -> httpx.Response:
        return httpx.Response(404, json={}, request=request)

    monkeypatch.setattr(httpx.AsyncClient, "send", gone)
    arguments = [monkeypatch] if check == "test_pmc_figures_have_images" else []
    with pytest.raises(AssertionError):
        await getattr(live, check)(*arguments)
