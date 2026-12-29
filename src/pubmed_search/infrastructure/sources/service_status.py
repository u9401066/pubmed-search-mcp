"""What the code and this installation's settings say about each external service.

Reads the pace from the clients, the order for full text from the policy
registry and the link discovery, and on or off from the settings. Offline: no
function here sends a request.
"""

from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
from importlib import import_module
from typing import TYPE_CHECKING, Any, Literal

from .registry import get_source_registry
from .service_catalog import EXTERNAL_SERVICES, STEP_SWITCHES, ExternalService, Role

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable

    from pubmed_search.shared.settings import AppSettings

ServiceState = Literal["on", "off", "needs_setting"]
Identifier = Literal["pmcid", "pmid", "doi"]

#: How each kind of identifier reads in the question that a link source is asked.
_IDENTIFIERS: tuple[Identifier, ...] = ("pmcid", "pmid", "doi")
#: A DOI like any other, and those of the servers that are only asked for their own.
_ANY_DOI = "10.1000/sample"
_SERVER_DOIS = ("10.48550/arxiv.2101.00001", "10.1101/2020.01.01.123456")
#: Values of a switch that mean no: ``network`` is MeSH without a local copy.
_NO = frozenset({"", "off", "network"})

#: What ``service_rows`` says about a service, in order.
SERVICE_COLUMNS = ("key", "name", "roles", "state", "settings", "access", "hosts", "does", "api_docs")


@dataclass(frozen=True, slots=True)
class RouteStep:
    """One step of the way to a full text.

    Attributes:
        key: The step in the policy registry, a link source, or ``article_ids``.
        services: The catalog keys that are asked, all at once or the next when one is silent.
        asked_with: The identifiers it can be asked with; any one is enough.
        together: The step starts together with the one before.
        own_dois: It is only asked for the DOIs that it gave out itself.
    """

    key: str
    services: tuple[str, ...]
    asked_with: tuple[Identifier, ...]
    together: bool = False
    own_dois: bool = False


def _constant(module: str, name: str, default: float | None = None) -> float | None:
    return getattr(import_module(f"pubmed_search.infrastructure.{module}"), name, default)


def seconds_between_requests(service: ExternalService, *, with_key: bool = False) -> float | None:
    """The pace that the client keeps, from its own constant; ``None`` when it keeps no fixed one.

    ``other_seconds`` has the requests that keep another. Imports the client, so it is not for the start of a program.
    """
    if not service.paced:
        return None
    pace = _constant(service.modules[0], "SECONDS_BETWEEN_REQUESTS")
    return _constant(service.modules[0], "SECONDS_BETWEEN_REQUESTS_WITH_KEY", pace) if with_key else pace


def other_seconds(constant: str) -> float | None:
    """The pace that an ``OtherPace.constant`` names; ``None`` when nothing spaces the requests."""
    module, _, name = constant.partition(":")
    if not constant:
        return None
    pace = _constant(module, name)
    if pace is None:
        raise LookupError(f"No constant {name} in {module}")
    return pace


@lru_cache(maxsize=1)
def _attributes() -> dict[str, str]:
    """Attribute of ``AppSettings`` by the name of its environment variable."""
    from pubmed_search.shared.settings import AppSettings

    return {str(field.alias): name for name, field in AppSettings.model_fields.items() if field.alias}


@lru_cache(maxsize=1)
def default_values() -> dict[str, Any]:
    """The value of each setting in a new installation, by the name of its environment variable."""
    from pubmed_search.shared.settings import AppSettings

    from .browser_session import BrowserSessionConfig

    fields = AppSettings.model_fields
    return {
        **{name: fields[attribute].default for name, attribute in _attributes().items()},
        **BrowserSessionConfig().by_setting(),
    }


def _values(settings: AppSettings) -> dict[str, Any]:
    """The same for this installation. The browser broker reads its own settings, which can come as one JSON."""
    from .browser_session import BrowserSessionConfig

    return {
        **{name: getattr(settings, attribute) for name, attribute in _attributes().items()},
        **BrowserSessionConfig.from_env().by_setting(),
    }


def _says_no(value: object) -> bool:
    return not value or (isinstance(value, str) and value.strip().lower() in _NO)


def step_switches(service: ExternalService) -> tuple[str, ...]:
    """The settings that take the service out of a step of ``get_fulltext`` and leave its other uses."""
    return tuple(dict.fromkeys(STEP_SWITCHES[key] for key in service.fulltext_keys if key in STEP_SWITCHES))


def off_by_default(service: ExternalService) -> tuple[str, ...]:
    """The switches of the service that are off in a new installation."""
    return tuple(name for name in service.switches if _says_no(default_values()[name]))


def on_by_default(service: ExternalService) -> bool:
    """Whether a new installation without any setting asks the service."""
    return not off_by_default(service) and not any(credential.required for credential in service.credentials)


def _browser_refusal(_settings: AppSettings) -> str:
    from .browser_session import BrowserSessionConfig

    return BrowserSessionConfig.from_env().refusal()


def _decision_model_refusal(settings: AppSettings) -> str:
    from pubmed_search.infrastructure.decision_model import decision_model_refusal

    return decision_model_refusal(settings)


def _ezproxy_refusal(settings: AppSettings) -> str:
    from .institutional_fetch import EZProxyConfig

    return EZProxyConfig.from_settings(settings).refusal()


def _openurl_refusal(settings: AppSettings) -> str:
    from .openurl import OpenURLConfig

    return OpenURLConfig.from_settings(settings).refusal()


#: Services whose client can turn down what the operator set: the client says why.
_REFUSALS: dict[str, Callable[[AppSettings], str]] = {
    "browser_session": _browser_refusal,
    "decision_model": _decision_model_refusal,
    "ezproxy": _ezproxy_refusal,
    "openurl": _openurl_refusal,
}


def _asked_elsewhere(service: ExternalService) -> bool:
    """Whether the service has a use that no entry of ``STEP_SWITCHES`` stops."""
    steps = set(service.fulltext_keys) - STEP_SWITCHES.keys()
    return bool(service.link_keys or steps or set(service.roles) - {"fulltext", "institutional"})


def service_state(service: ExternalService, settings: AppSettings) -> tuple[ServiceState, str]:
    """Whether this installation asks the service, and which variables decide it. Names only, never a value."""
    from .contact import is_configured_contact

    values = _values(settings)

    def is_set(name: str, kind: str) -> bool:
        value = values[name]
        if kind == "contact":
            return is_configured_contact(value)
        return bool(value.strip() if isinstance(value, str) else value)

    missing = [
        " or ".join(credential.names)
        for credential in service.credentials
        if credential.required and not any(is_set(name, credential.kind) for name in credential.names)
    ]
    off = [name for name in service.switches if _says_no(values[name])]
    steps_off = [name for name in step_switches(service) if _says_no(values[name])]
    if steps_off and not _asked_elsewhere(service):
        off += steps_off
    if off:
        return "off", "set " + ", ".join([*off, *missing])
    if missing:
        return "needs_setting", "set " + ", ".join(missing)
    refusal = _REFUSALS[service.key](settings) if service.key in _REFUSALS else ""
    if refusal:
        return "off", refusal

    notes = []
    if service.key == "browser_session" and not values["BROWSER_FETCH_AUTO"]:
        notes.append("only when get_fulltext gets allow_browser_session=true: BROWSER_FETCH_AUTO is off")
    for name in steps_off:
        steps = [step for step in service.fulltext_keys if STEP_SWITCHES.get(step) == name]
        notes.append(f"get_fulltext leaves out its step {' and '.join(steps)}: {name} is off")
    disabled = _left_out_of_searches(service, settings)
    if disabled:
        named = f"unified_search leaves out {', '.join(disabled)}: PUBMED_SEARCH_DISABLED_SOURCES"
        if service.roles == ("search",):
            return "off", named
        notes.append(named)
    could = [
        " or ".join(credential.names)
        for credential in service.credentials
        if not credential.required and not any(is_set(name, credential.kind) for name in credential.names)
    ]
    if could:
        notes.append("not set, optional: " + ", ".join(could))
    return "on", "; ".join(notes)


def _left_out_of_searches(service: ExternalService, settings: AppSettings) -> list[str]:
    """The search keys of the service that ``PUBMED_SEARCH_DISABLED_SOURCES`` stops; only ``unified_search`` reads it."""
    registry = get_source_registry()
    disabled = [key for key in service.search_keys if key in settings.disabled_sources]
    return [key for key in disabled if (found := registry.get(key)) and found.selectable_in_unified]


def _services(attribute: str, key: str) -> tuple[str, ...]:
    return tuple(service.key for service in EXTERNAL_SERVICES if key in getattr(service, attribute))


@lru_cache(maxsize=1)
def link_sources() -> tuple[RouteStep, ...]:
    """The link sources of the download step and what each is asked with, as the downloader builds them."""
    from .fulltext_download import FulltextDownloader

    downloader = FulltextDownloader()

    def asked(identifier: Identifier, value: str) -> list[str]:
        given: dict[str, str | None] = {"pmid": None, "pmcid": None, "doi": None, identifier: value}
        return [call.source for call in downloader._build_link_source_calls(**given)]

    by_identifier = {"pmcid": asked("pmcid", "PMC1"), "pmid": asked("pmid", "1"), "doi": asked("doi", _ANY_DOI)}
    own = [source for doi in _SERVER_DOIS for source in asked("doi", doi) if source not in by_identifier["doi"]]
    by_identifier["doi"] += own
    return tuple(
        RouteStep(
            source,
            _services("link_keys", source),
            tuple(identifier for identifier in _IDENTIFIERS if source in by_identifier[identifier]),
            together=True,
            own_dois=source in own,
        )
        for source in dict.fromkeys(source for sources in by_identifier.values() for source in sources)
    )


def fulltext_route() -> tuple[RouteStep, ...]:
    """The way to a full text, in order; a later step is started when the earlier ones have no text or are slow."""
    from pubmed_search.application.fulltext.article_ids import EUROPE_PMC_IDS, NCBI_IDS
    from pubmed_search.application.fulltext.registry import get_fulltext_registry

    registry = get_fulltext_registry()
    policy = registry.resolve_policy(pmcid="PMC1", pmid="1", doi=_ANY_DOI, extended_sources=False)
    lookup = tuple(dict.fromkeys(key for ids in (EUROPE_PMC_IDS, NCBI_IDS) for key in _services("fulltext_keys", ids)))
    steps = [RouteStep("article_ids", lookup, ("pmid", "doi"))]
    for source in policy.sources:
        if source == "extended":  # asks what the fallback asks, when the caller wants it besides a text
            continue
        support = registry.get_source_definition(source).identifier_support
        identifiers = tuple(name for name in _IDENTIFIERS if name in support)
        if source == "pdf_retrieval_fallback":
            steps += link_sources()
        steps.append(RouteStep(source, _services("fulltext_keys", source), identifiers))
    return tuple(steps)


def with_role(role: Role | None) -> tuple[ExternalService, ...]:
    """The services with one role, all without; those for full text in the order in which they are first asked."""
    if role is None:
        return EXTERNAL_SERVICES
    found = [service for service in EXTERNAL_SERVICES if role in service.roles]
    if role == "fulltext":
        order = list(dict.fromkeys(key for step in fulltext_route()[1:] for key in step.services))
        found.sort(key=lambda service: order.index(service.key))
    return tuple(found)


def route_rows(settings: AppSettings) -> list[dict[str, Any]]:
    """The way to a full text in this installation, for the resource."""
    values = _values(settings)
    return [
        {
            "step": step.key,
            "on": not (step.key in STEP_SWITCHES and _says_no(values[STEP_SWITCHES[step.key]])),
            "services": step.services,
            "asked_with": step.asked_with,
            "only_for_its_own_dois": step.own_dois,
        }
        for step in fulltext_route()
    ]


def service_rows(services: Iterable[ExternalService], settings: AppSettings) -> list[dict[str, Any]]:
    """The catalog with the state of this installation, for the command and the resource."""
    rows = []
    for service in services:
        state, why = service_state(service, settings)
        rows.append(
            {
                "key": service.key,
                "name": service.label,
                "roles": list(service.roles),
                "state": state,
                "settings": why,
                "access": "licensed" if service.licensed else "open",
                "hosts": list(service.hosts),
                "does": service.does,
                "api_docs": service.api_docs,
            }
        )
    return rows


__all__ = [
    "SERVICE_COLUMNS",
    "RouteStep",
    "default_values",
    "fulltext_route",
    "link_sources",
    "off_by_default",
    "on_by_default",
    "other_seconds",
    "route_rows",
    "seconds_between_requests",
    "service_rows",
    "service_state",
    "step_switches",
    "with_role",
]
