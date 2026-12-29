"""laya-serve compatible HTTP adapter for the optional decision model.

The model runs out of process. The server is many short-lived stdio processes
(one per MCP host), and loading an ~800 MB checkpoint in each would be slow and
would pull torch into a pip-installed tool. One ``laya-serve`` process on the
same machine answers them all over HTTP.

Wire format (``POST /v1/systemone/batch``)::

    {"model": "english", "states": [{...}, ...],
     "questions": {"inc": {"type": "noul", "instructions": "..."}}}
    -> {"results": [{"answers": {"inc": {"type": "noul", "noul": 0.78, ...}},
                     "routing": {"model": "english", ...}}, ...]}

``GET /health`` names the loaded checkpoint revision, recorded with every
decision. Only loopback endpoints are used unless remote use is configured
explicitly: titles and abstracts of a review in progress stay on the machine.
"""

from __future__ import annotations

import ipaddress
import logging
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

import httpx

from pubmed_search.application.decision_model import (
    DECISION_MODEL_POINTS,
    DecisionAnswer,
    DecisionModelInfo,
    DecisionModelPort,
    DecisionQuestion,
    NullDecisionModel,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence

    from pubmed_search.shared.settings import AppSettings

logger = logging.getLogger(__name__)

#: laya-serve refuses larger batches (``MAX_BATCH_STATES``).
MAX_STATES_PER_REQUEST = 64
#: Records per request. On a 4-vCPU CPU laya answers one record in about 0.5 s
#: (p95 0.75 s) and batching does not speed it up, so 16 records take about
#: 8-12 s: well inside the per-request timeout, and a slow model still returns
#: the chunks it finished (docs/reports/decision_model_difference_2026-12-09.md).
STATES_PER_REQUEST = 16
_LOOPBACK_NAMES = frozenset({"localhost", "localhost.localdomain"})


class DecisionModelResponseError(RuntimeError):
    """The endpoint answered with something that is not a decision batch."""


def is_loopback_url(url: str) -> bool:
    host = (urlsplit(url).hostname or "").strip("[]").lower()
    if host in _LOOPBACK_NAMES:
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _probability(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    number = float(value)
    return number if 0.0 <= number <= 1.0 else None


def parse_answer(key: str, question: DecisionQuestion, raw: Any) -> DecisionAnswer | None:
    """Read one laya answer; ``None`` when it is missing, abstained or malformed."""
    if not isinstance(raw, dict) or raw.get("abstained") is True:
        return None
    confidence = _probability(raw.get("confidence"))
    if question.kind == "noul":
        probability = _probability(raw.get("noul"))
        if probability is None:
            return None
        return DecisionAnswer(key=key, kind="noul", probability=probability, confidence=confidence)
    choice = raw.get("choice")
    if not isinstance(choice, str) or (question.criteria and choice not in question.criteria):
        return None
    probabilities = {
        str(label): number
        for label, value in (raw.get("probabilities") or {}).items()
        if (number := _probability(value)) is not None
    }
    probability = probabilities.get(choice, _probability(raw.get("answer_confidence")))
    if probability is None:
        return None
    return DecisionAnswer(
        key=key,
        kind="choice",
        probability=probability,
        value=choice,
        probabilities=probabilities,
        confidence=confidence,
    )


class LayaDecisionModel:
    """Decision model served by ``laya-serve`` (or any compatible endpoint)."""

    enabled = True

    def __init__(
        self,
        url: str,
        *,
        model: str = "english",
        points: Sequence[str] = DECISION_MODEL_POINTS,
        timeout_seconds: float = 30.0,
        states_per_request: int = STATES_PER_REQUEST,
        api_key: str | None = None,
        client_factory: Callable[..., httpx.AsyncClient] = httpx.AsyncClient,
    ) -> None:
        self._url = url.rstrip("/")
        self._model = model
        self._points = frozenset(points)
        self._timeout = timeout_seconds
        self._api_key = api_key
        self._client_factory = client_factory
        if not 1 <= states_per_request <= MAX_STATES_PER_REQUEST:
            raise ValueError(f"states_per_request must be between 1 and {MAX_STATES_PER_REQUEST}")
        self._states_per_request = states_per_request
        # A local endpoint must not be routed through an outbound proxy.
        self._trust_env = not is_loopback_url(url)

    def enabled_for(self, point: str) -> bool:
        return point in self._points

    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self._api_key}"} if self._api_key else {}

    async def _revision(self, client: httpx.AsyncClient) -> str | None:
        try:
            response = await client.get(f"{self._url}/health", headers=self._headers())
            response.raise_for_status()
            revisions = response.json().get("revisions") or {}
        except (httpx.HTTPError, ValueError, AttributeError):
            return None
        revision = revisions.get(self._model) if isinstance(revisions, dict) else None
        return str(revision) if revision else None

    async def _ask_chunk(
        self,
        client: httpx.AsyncClient,
        chunk: list[dict[str, Any]],
        wire_questions: dict[str, Any],
        by_key: dict[str, DecisionQuestion],
    ) -> list[dict[str, DecisionAnswer]]:
        response = await client.post(
            f"{self._url}/v1/systemone/batch",
            json={"model": self._model, "states": chunk, "questions": wire_questions},
            headers=self._headers(),
        )
        response.raise_for_status()
        payload = response.json()
        items = payload.get("results") if isinstance(payload, dict) else None
        if not isinstance(items, list) or len(items) != len(chunk):
            msg = "decision endpoint returned a malformed batch"
            raise DecisionModelResponseError(msg)
        parsed_items: list[dict[str, DecisionAnswer]] = []
        for item in items:
            answers = item.get("answers") if isinstance(item, dict) else None
            parsed: dict[str, DecisionAnswer] = {}
            for key, question in by_key.items():
                answer = parse_answer(key, question, (answers or {}).get(key))
                if answer is not None:
                    parsed[key] = answer
            parsed_items.append(parsed)
        return parsed_items

    async def decide(
        self, states: Sequence[Mapping[str, Any]], questions: Sequence[DecisionQuestion]
    ) -> tuple[DecisionModelInfo, list[dict[str, DecisionAnswer]]]:
        """Answer every state; after a chunk fails, the remaining states stay unanswered.

        A first chunk that fails raises (the caller abstains). A later failure
        keeps the answers already received, so a slow model contributes what it
        finished and the rest is asked again on a later call.
        """
        wire_questions = {question.key: question.to_wire() for question in questions}
        by_key = {question.key: question for question in questions}
        results: list[dict[str, DecisionAnswer]] = []
        async with self._client_factory(timeout=self._timeout, trust_env=self._trust_env) as client:
            revision = await self._revision(client)
            for offset in range(0, len(states), self._states_per_request):
                chunk = [dict(state) for state in states[offset : offset + self._states_per_request]]
                try:
                    results.extend(await self._ask_chunk(client, chunk, wire_questions, by_key))
                except (httpx.HTTPError, DecisionModelResponseError, ValueError) as exc:
                    if not results:
                        raise
                    logger.warning(
                        "Decision model stopped after %d of %d records (%s); the rest stay unscored",
                        len(results),
                        len(states),
                        type(exc).__name__,
                    )
                    break
        results.extend({} for _ in range(len(states) - len(results)))
        return DecisionModelInfo(provider="laya", model=self._model, revision=revision), results


def decision_url_refusal(settings: AppSettings) -> str:
    """Why the configured address is not used, naming settings and never a value; empty when it is."""
    url = (settings.decision_model_url or "").strip()
    try:
        usable = urlsplit(url).scheme in {"http", "https"} and bool(urlsplit(url).hostname)
    except ValueError:
        usable = False
    if not usable:
        return "PUBMED_DECISION_MODEL_URL must be an http(s) URL"
    if not settings.decision_model_allow_remote and not is_loopback_url(url):
        return (
            "PUBMED_DECISION_MODEL_URL is not a loopback address; "
            "set PUBMED_DECISION_MODEL_ALLOW_REMOTE=true to send record text to it"
        )
    return ""


def decision_model_refusal(settings: AppSettings) -> str:
    """Why a configured decision model is never asked; empty when it is."""
    if not set(_named_points(settings)) & set(DECISION_MODEL_POINTS):
        return decision_url_refusal(settings) or "PUBMED_DECISION_MODEL_POINTS names no known point"
    return decision_url_refusal(settings)


def _named_points(settings: AppSettings) -> list[str]:
    return [point.strip() for point in settings.decision_model_points.split(",") if point.strip()]


def decision_model_from_settings(settings: AppSettings) -> DecisionModelPort:
    """Build the configured decision model, or the abstaining default."""
    url = (settings.decision_model_url or "").strip()
    if not url:
        return NullDecisionModel()
    refusal = decision_url_refusal(settings)
    if refusal:
        logger.warning("Decision model disabled: %s", refusal)
        return NullDecisionModel()
    points = _named_points(settings)
    unknown = sorted(set(points) - set(DECISION_MODEL_POINTS))
    if unknown:
        logger.warning("Unknown decision model point(s) ignored: %s", ", ".join(unknown))
    api_key = settings.decision_model_api_key
    return LayaDecisionModel(
        url,
        model=settings.decision_model_name,
        points=[point for point in points if point in DECISION_MODEL_POINTS],
        timeout_seconds=settings.decision_model_timeout_seconds,
        api_key=api_key.get_secret_value() if api_key is not None else None,
    )


__all__ = [
    "MAX_STATES_PER_REQUEST",
    "STATES_PER_REQUEST",
    "DecisionModelResponseError",
    "LayaDecisionModel",
    "decision_model_from_settings",
    "decision_model_refusal",
    "decision_url_refusal",
    "is_loopback_url",
    "parse_answer",
]
