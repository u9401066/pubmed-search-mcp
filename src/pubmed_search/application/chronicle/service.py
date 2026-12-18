"""Chronicle application service.

This is the single orchestration point for building, updating, reading, and
comparing research chronicles. MCP tools stay thin wrappers over these methods.

The service depends on a narrow :class:`ChronicleEvidenceProvider` port rather
than the concrete timeline builder, so evidence retrieval can be swapped or
faked in tests without touching chronicle logic.
"""

from __future__ import annotations

import asyncio
import dataclasses
import logging
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any, Literal, Protocol

from pubmed_search.application.deciders.study_design import POLICY_VERSION as DESIGN_POLICY_VERSION
from pubmed_search.application.deciders.study_design import predict_designs
from pubmed_search.application.decision_model import (
    POINT_STUDY_DESIGN,
    DecisionModelPort,
    DecisionQuestion,
    ask_decision_model,
)
from pubmed_search.application.event_log import EventLogError, integrity_observations, record_events, recorded_before
from pubmed_search.domain.entities.chronicle import ChronicleInputScope, ChronicleSnapshot
from pubmed_search.domain.services.study_design import (
    MODEL_FAMILY_DESCRIPTIONS,
    classify_study_design,
    indexed_design_family,
)
from pubmed_search.domain.value_objects.domain_events import (
    chronicle_revision_recorded,
    decision_policy_applied,
    integrity_observed,
)
from pubmed_search.shared.exceptions import PublicRequestError, PubMedSearchError

from .analytics import analyze_milestones, compare_chronicles
from .assembler import (
    LEARNED_STUDY_DESIGN_KEY,
    MODEL_STUDY_DESIGN_KEY,
    assemble_chronicle,
    canonical_topic_key,
    derive_chronicle_id,
)
from .audit import audit_chronicle
from .citation_source import Population
from .claims import verify_claims
from .differ import diff_chronicles
from .gaps import stated_gaps
from .knowledge_flow import (
    DEFAULT_ROOT_LIMIT,
    ROOT_LOOKAHEAD,
    build_knowledge_flow_structure,
    cut_population,
    rank_roots,
    unavailable_structure,
)
from .lineage import build_chronicle_lineage
from .narrator import narrate_chronicle
from .projectors import (
    project_chronicle_map,
    project_evidence,
    project_graph,
    project_lineage_tree,
    project_structure,
    project_timeline,
    render_chronicle_mermaid_result,
)
from .seeds import DEFAULT_SEED_LIMIT, MAX_SEED_LIMIT, MAX_SEEDS, expand_seeds

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence

    from pubmed_search.application.event_log import EventLog
    from pubmed_search.domain.entities.timeline import ResearchTimeline
    from pubmed_search.domain.value_objects.domain_events import DomainEvent

    from .citation_source import CitationLinks, MatchCount
    from .claims import HistoricalClaim
    from .knowledge_flow import CitationRecord, PublicationFlags
    from .store import ChronicleStore

logger = logging.getLogger(__name__)

#: File names written for every persisted chronicle revision.
CHRONICLE_ARTIFACT_FILES = (
    "snapshot.json",
    "chronicle_map.json",
    "chronicle.mmd",
    "mermaid_validation.json",
    "timeline.json",
    "lineage_tree.json",
    "graph.json",
    "evidence.json",
    "milestones.json",
    "audit.json",
)

#: Recommended order for an agent reading a chronicle artifact.
CHRONICLE_READ_ORDER = (
    "audit.json",
    "snapshot.json",
    "chronicle_map.json",
    "chronicle.mmd",
    "mermaid_validation.json",
    "timeline.json",
    "lineage_tree.json",
    "evidence.json",
)

_MAX_TOPIC_CHARS = 500
_MAX_CHRONICLE_PMIDS = 500
_MAX_CHRONICLE_EVENTS = 200
_MAX_PMID_DIGITS = 20

#: Timeline events considered when the caller does not specify a bound.
DEFAULT_CHRONICLE_EVENTS = 30

#: Papers citing both of a ``never_cocited`` pair whose years are read.
MAX_CO_CITING_DATED = 400
#: Year lookups each ``never_cocited`` pair gets at least, however many pairs a check holds.
MIN_CO_CITING_DATED = 20

#: Related papers whose seed-expansion scores are stored with the revision.
SEED_SCORES_KEPT = 50

#: Most recent secondary papers whose abstracts are read for stated gaps.
STATED_GAP_PAPERS = 20

#: Last years of the population whose secondary literature is read for stated gaps.
STATED_GAP_YEARS = 3

#: Lowest decision-model probability at which an unclassified record gets a design.
#: Measured (docs/reports/decision_model_difference_2026-12-09.md): zero-shot
#: answers on records the text patterns leave unclassified were 27% correct
#: overall and 63% at >= 0.9, so only a high-confidence answer is used.
MODEL_DESIGN_MIN_PROBABILITY = 0.9
_MODEL_ABSTRACT_CHARS = 4_000

_DESIGN_QUESTION = DecisionQuestion(
    key="design",
    kind="choice",
    instructions="What is the study design of this article?",
    criteria=MODEL_FAMILY_DESCRIPTIONS,
)


class ChronicleNoEvidenceError(ValueError):
    """The retrieval completed without article evidence for a new revision."""


class ChronicleScopeError(PublicRequestError):
    """A chronicle request is refused because of its own arguments.

    Out-of-range or conflicting arguments, and arguments that do not fit the
    stored chronicle or revision they name; the message names the arguments
    only and is safe to show.
    """


def _validated_pmids(values: object, *, field: str) -> list[str]:
    """Return *values* as stripped PMIDs without leading zeros, in input order.

    Raises:
        ChronicleScopeError: If *values* is not a list of positive ASCII-digit
            PubMed IDs; the message previews at most five invalid values.
    """
    if values is None:
        return []
    if not isinstance(values, list):
        raise ChronicleScopeError(f"{field} must be a list of PubMed ID strings")
    invalid = [
        pmid
        for pmid in values
        if not isinstance(pmid, str)
        or not pmid.strip().isascii()
        or not pmid.strip().isdigit()
        or len(pmid.strip()) > _MAX_PMID_DIGITS
        or not pmid.strip().lstrip("0")
    ]
    if invalid:
        preview = ", ".join(repr(value) for value in invalid[:5])
        raise ChronicleScopeError(f"{field} must contain positive ASCII-digit PubMed IDs; invalid values: {preview}")
    return [pmid.strip().lstrip("0") for pmid in values]


def _inherit_filter(requested: int | None, stored: Any, low: int, high: int) -> int | None:
    """Resolve one retrieval filter, keeping a stored value only if still in range.

    Stored filters are read back from disk, so an out-of-range value is dropped
    rather than raising: the caller asked to continue, not to supply that bound.
    """
    if requested is not None:
        return requested
    if isinstance(stored, int) and not isinstance(stored, bool) and low <= stored <= high:
        return stored
    return None


class ChronicleEvidenceProvider(Protocol):
    """Retrieval port supplying timeline evidence for chronicle assembly."""

    async def build_timeline(
        self,
        topic: str,
        max_events: int = 50,
        include_all: bool = False,
        min_year: int | None = None,
        max_year: int | None = None,
        sort_by_citations: bool = True,
        auto_periods: bool = True,
        highlight_landmarks: bool = True,
        source_counts: dict[str, int] | None = None,
        selection_basis: Literal["landmark", "relevance"] = "landmark",
    ) -> ResearchTimeline:
        """Build a timeline by searching for *topic*."""
        ...

    async def build_timeline_from_pmids(
        self,
        pmids: list[str],
        topic: str = "Custom Timeline",
        auto_periods: bool = True,
    ) -> ResearchTimeline:
        """Build a timeline from an explicit PMID list."""
        ...


class ChronicleRecordSource(Protocol):
    """PubMed records (publication types, title, abstract) for the design classifier's training sample."""

    async def fetch_details(self, id_list: list[str], *, max_age_seconds: float | None = None) -> list[dict[str, Any]]:
        """Return PubMed records for *id_list*; missing PMIDs are absent."""
        ...


#: Population records (newest PMIDs outside the timeline) fetched to train the design classifier.
DESIGN_TRAINING_SAMPLE = 300


class ChronicleCitationSource(Protocol):
    """Population and citation port for the knowledge-flow structure."""

    async def population(
        self,
        query: str,
        *,
        min_year: int | None = None,
        max_year: int | None = None,
    ) -> Population:
        """Return the topic's whole PMID set with its provenance."""
        ...

    async def citation_records(self, pmids: Sequence[str]) -> dict[str, CitationRecord]:
        """Return citation records (reference lists included) keyed by PMID."""
        ...

    async def citation_links(self, pmids: Sequence[str], *, with_cited_by: bool) -> dict[str, CitationLinks]:
        """Return references (and citing PMIDs when asked) keyed by PMID."""
        ...

    async def count_matching(self, query: str, *, max_year: int | None, retmax: int = 5) -> MatchCount:
        """Return PubMed's count for *query* up to *max_year* with its first PMIDs."""
        ...

    async def publication_flags(
        self,
        query: str,
        *,
        min_year: int | None = None,
        max_year: int | None = None,
    ) -> PublicationFlags:
        """Return the topic's retracted, notice and secondary PMIDs."""
        ...

    async def publication_flags_among(self, pmids: Sequence[str]) -> PublicationFlags:
        """Return the retracted, notice and secondary PMIDs of an explicit set."""
        ...


def _retracted_in_structure(snapshot: ChronicleSnapshot) -> list[dict[str, Any]]:
    """Return the retracted papers a revision's knowledge-flow structure flags."""
    structure = snapshot.metadata.get("knowledge_flow")
    integrity = structure.get("integrity") if isinstance(structure, dict) else None
    retracted = integrity.get("retracted") if isinstance(integrity, dict) else None
    return [item for item in retracted or [] if isinstance(item, dict) and item.get("pmid")]


class ChronicleService:
    """Build, persist, and read versioned research chronicles."""

    def __init__(
        self,
        evidence_provider: ChronicleEvidenceProvider,
        store: ChronicleStore,
        citation_source: ChronicleCitationSource | None = None,
        events: EventLog | None = None,
        decision_model: DecisionModelPort | None = None,
        model_design_min_probability: float = MODEL_DESIGN_MIN_PROBABILITY,
        design_records: ChronicleRecordSource | None = None,
        design_classifier: bool = True,
    ) -> None:
        """Wire the service to its retrieval ports and revision store.

        Args:
            evidence_provider: Supplies timelines for topics or PMID lists.
            store: Persists and reads chronicle revisions.
            citation_source: Supplies the whole population and its citation
                records. Without it, revisions carry no knowledge-flow structure.
            events: Tenant event log. Builds record each revision and the
                retractions they observe; reads report retractions other
                contexts recorded that a revision does not reflect.
            decision_model: Optional decision model. When configured for
                ``study_design`` it names the design of records that neither
                PubMed indexing nor text patterns classify, marked ``[model]``.
            model_design_min_probability: Lowest answer probability at which
                a model-named design is used; lower answers leave it unknown.
            design_records: Supplies indexed population records that train the
                local design classifier, beyond the timeline's own.
            design_classifier: Whether the local classifier names designs that
                indexing and text patterns left unclassified, marked ``[learned]``.
                It runs before the decision model, which sees only what it left.
        """
        if not 0.0 < model_design_min_probability <= 1.0:
            raise ValueError("model_design_min_probability must be in (0, 1]")
        self._evidence = evidence_provider
        self._store = store
        self._citations = citation_source
        self._events = events
        self._decision_model = decision_model
        self._model_design_min_probability = model_design_min_probability
        self._design_records = design_records
        self._design_classifier = design_classifier

    async def build(
        self,
        *,
        topic: str | None = None,
        pmids: list[str] | None = None,
        max_events: int | None = None,
        min_year: int | None = None,
        max_year: int | None = None,
        chronicle_id: str | None = None,
        source_artifact_uris: list[str] | None = None,
        pipeline_run_ids: list[str] | None = None,
        as_of_year: int | None = None,
        seed_pmids: list[str] | None = None,
        seed_limit: int | None = None,
    ) -> ChronicleSnapshot:
        """Build a new chronicle revision and persist it.

        When a chronicle already exists for the topic (or *chronicle_id* is
        given), the new snapshot becomes ``latest_revision + 1`` and inherits the
        original creation timestamp.

        Passing only *chronicle_id* re-runs the stored revision's own scope, so
        a later diff reflects research movement rather than a silently reset
        retrieval window.

        Args:
            topic: Research topic. Required unless *pmids* or a stored
                *chronicle_id* is supplied.
            pmids: Explicit PMIDs to chronicle instead of running a search.
            max_events: Maximum timeline events to consider (topic mode).
                ``None`` inherits the continued revision's value, else
                :data:`DEFAULT_CHRONICLE_EVENTS`.
            min_year: Earliest publication year to include (topic mode).
            max_year: Latest publication year to include (topic mode).
            chronicle_id: Continue an existing chronicle instead of deriving one.
            source_artifact_uris: Upstream artifacts feeding this revision.
            pipeline_run_ids: Pipeline runs feeding this revision.
            as_of_year: Valid-time cut (topic mode). The revision reconstructs
                the topic as published by the end of that year: the search and
                the population stop there, and the knowledge-flow structure is
                computed on that cut. It is stored as its own chronicle so its
                revisions never mix with the live history.
            seed_pmids: One to :data:`~.seeds.MAX_SEEDS` known papers. The
                population becomes the seeds and their most related papers by
                co-citation and bibliographic coupling (iCite); entries are the
                seeds and the highest-ranked related papers. Re-running the
                chronicle re-expands the same seeds.
            seed_limit: Related papers kept besides the seeds (seed mode).

        Returns:
            The persisted :class:`ChronicleSnapshot`, audit included.

        Raises:
            ValueError: If no topic, PMIDs, or stored chronicle can be resolved.
        """
        if topic is not None and not isinstance(topic, str):
            raise ChronicleScopeError("topic must be a string")
        if chronicle_id is not None and not isinstance(chronicle_id, str):
            raise ChronicleScopeError("chronicle_id must be a string")
        provided_topic = topic.strip() if topic and topic.strip() else None
        if provided_topic is not None and len(provided_topic) > _MAX_TOPIC_CHARS:
            raise ChronicleScopeError(f"topic must contain at most {_MAX_TOPIC_CHARS} characters")
        if max_events is not None and (
            isinstance(max_events, bool)
            or not isinstance(max_events, int)
            or not 1 <= max_events <= _MAX_CHRONICLE_EVENTS
        ):
            raise ChronicleScopeError(f"max_events must be an integer between 1 and {_MAX_CHRONICLE_EVENTS}")
        latest_year = datetime.now(timezone.utc).year + 1
        for label, year in (("min_year", min_year), ("max_year", max_year), ("as_of_year", as_of_year)):
            if year is not None and (
                isinstance(year, bool) or not isinstance(year, int) or not 1000 <= year <= latest_year
            ):
                raise ChronicleScopeError(f"{label} must be an integer between 1000 and {latest_year}")

        normalized_pmids = sorted(set(_validated_pmids(pmids, field="pmids")))
        if len(normalized_pmids) > _MAX_CHRONICLE_PMIDS:
            raise ChronicleScopeError(f"At most {_MAX_CHRONICLE_PMIDS} unique PMIDs can be chronicled at once")
        normalized_seeds = list(dict.fromkeys(_validated_pmids(seed_pmids, field="seed_pmids")))
        if len(normalized_seeds) > MAX_SEEDS:
            raise ChronicleScopeError(f"At most {MAX_SEEDS} seed PMIDs can be expanded at once")
        if normalized_seeds and normalized_pmids:
            raise ChronicleScopeError("Pass either pmids or seed_pmids, not both")
        if seed_limit is not None and (
            isinstance(seed_limit, bool) or not isinstance(seed_limit, int) or not 1 <= seed_limit <= MAX_SEED_LIMIT
        ):
            raise ChronicleScopeError(f"seed_limit must be an integer between 1 and {MAX_SEED_LIMIT}")

        existing_hint = await asyncio.to_thread(self._store.load, chronicle_id) if chronicle_id else None
        inherited: dict[str, Any] = {}
        if provided_topic is None and not normalized_pmids and not normalized_seeds:
            if existing_hint is None:
                if chronicle_id:
                    msg = f"Chronicle '{chronicle_id}' not found. Provide 'topic' or 'pmids' to create a new chronicle."
                else:
                    msg = "Provide either 'topic', 'pmids', or an existing 'chronicle_id' to build a chronicle."
                raise ChronicleScopeError(msg)
            if existing_hint.input_scope.mode == "pmids" and existing_hint.input_scope.pmids:
                normalized_pmids = sorted(set(existing_hint.input_scope.pmids))
                resolved_topic = existing_hint.topic
            elif existing_hint.input_scope.mode == "seeds" and existing_hint.input_scope.pmids:
                normalized_seeds = list(existing_hint.input_scope.pmids)
                resolved_topic = existing_hint.topic
            else:
                resolved_topic = existing_hint.input_scope.query or existing_hint.topic
                provided_topic = resolved_topic
            inherited = existing_hint.input_scope.filters
        else:
            fallback = f"Seed map {', '.join(normalized_seeds[:3])}" if normalized_seeds else "Custom Chronicle"
            resolved_topic = provided_topic or (existing_hint.topic if existing_hint else fallback)

        max_events = _inherit_filter(max_events, inherited.get("max_events"), 1, _MAX_CHRONICLE_EVENTS)
        min_year = _inherit_filter(min_year, inherited.get("min_year"), 1000, latest_year)
        max_year = _inherit_filter(max_year, inherited.get("max_year"), 1000, latest_year)
        as_of_year = _inherit_filter(as_of_year, inherited.get("as_of_year"), 1000, latest_year)
        if seed_limit is not None and not normalized_seeds:
            msg = "seed_limit applies only to seed chronicles (seed_pmids, or the chronicle_id of a seed chronicle)"
            raise ChronicleScopeError(msg)
        seed_limit = _inherit_filter(seed_limit, inherited.get("seed_limit"), 1, MAX_SEED_LIMIT)
        if max_events is None:
            max_events = DEFAULT_CHRONICLE_EVENTS
        if normalized_seeds and seed_limit is None:
            seed_limit = DEFAULT_SEED_LIMIT
        if normalized_seeds and as_of_year is not None:
            raise ChronicleScopeError(
                "as_of_year applies to topic chronicles; a seed neighbourhood is read from today's citations"
            )
        if as_of_year is not None:
            if normalized_pmids:
                raise ChronicleScopeError("as_of_year applies to topic chronicles; it cannot cut an explicit PMID set")
            if max_year is not None and max_year > as_of_year:
                raise ChronicleScopeError("max_year cannot be later than as_of_year")
            max_year = as_of_year if max_year is None else max_year
        if min_year is not None and max_year is not None and min_year > max_year:
            raise ChronicleScopeError("min_year cannot be later than max_year")

        expansion = None
        if normalized_seeds:
            if self._citations is None:
                raise ValueError("Seed expansion needs citation data (iCite), which is not configured here")
            try:
                expansion = await expand_seeds(
                    self._citations, normalized_seeds, limit=seed_limit or DEFAULT_SEED_LIMIT
                )
            except (PubMedSearchError, TimeoutError) as exc:
                msg = f"iCite could not be read to expand the seeds ({type(exc).__name__}); retry later."
                raise ChronicleNoEvidenceError(msg) from exc
            if not expansion.seeds:
                msg = "None of the seed PMIDs has an iCite record; no Chronicle revision was saved. Check the PMIDs."
                raise ChronicleNoEvidenceError(msg)
            timeline = await self._evidence.build_timeline_from_pmids(
                pmids=expansion.population[: max(max_events, len(expansion.seeds))],
                topic=resolved_topic,
            )
            mode = "seeds"
        elif normalized_pmids:
            timeline = await self._evidence.build_timeline_from_pmids(
                pmids=normalized_pmids,
                topic=resolved_topic,
            )
            mode = "pmids"
        else:
            # A historical reconstruction must not pick its entries by citations
            # accumulated after the cut: neither the retrieval order nor the
            # candidate and output caps may use them. PubMed relevance does not
            # reward later fame.
            historical = as_of_year is not None
            timeline = await self._evidence.build_timeline(
                topic=resolved_topic,
                max_events=max_events,
                include_all=True,
                min_year=min_year,
                max_year=max_year,
                sort_by_citations=not historical,
                selection_basis="relevance" if historical else "landmark",
            )
            mode = "topic"

        if not timeline.events:
            scope_label = (
                f"the {len(normalized_pmids)} requested PMIDs"
                if normalized_pmids
                else f"the {len(normalized_seeds)} seeds and their neighbourhood"
                if normalized_seeds
                else repr(resolved_topic)
            )
            msg = (
                f"No PubMed article evidence was retrieved for {scope_label}; "
                "no Chronicle revision was saved. Check the identifiers, broaden the topic, or adjust the year range."
            )
            raise ChronicleNoEvidenceError(msg)

        scope = ChronicleInputScope(
            mode=mode,
            query=resolved_topic,
            pmids=normalized_seeds or normalized_pmids,
            source_artifact_uris=list(source_artifact_uris or []),
            pipeline_run_ids=list(pipeline_run_ids or []),
            filters={"max_events": max_events, "min_year": min_year, "max_year": max_year}
            | ({"as_of_year": as_of_year} if as_of_year is not None else {})
            | ({"seed_limit": seed_limit} if normalized_seeds else {}),
            source_counts=self._extract_source_counts(timeline),
        )

        if chronicle_id:
            resolved_id = chronicle_id
        elif normalized_seeds:
            seed_key = f"seeds:{','.join(sorted(normalized_seeds, key=int))}"
            resolved_id = derive_chronicle_id(resolved_topic, scope_key=seed_key)
        elif provided_topic is None:
            pmid_scope_key = f"pmids:{','.join(normalized_pmids)}"
            resolved_id = derive_chronicle_id(resolved_topic, scope_key=pmid_scope_key)
        else:
            existing_ids = await asyncio.to_thread(
                self._store.find_chronicle_ids_by_topic, resolved_topic, as_of_year=as_of_year
            )
            if len(existing_ids) > 1:
                msg = (
                    f"Multiple stored chronicles match topic {resolved_topic!r}: {', '.join(existing_ids)}. "
                    "Pass chronicle_id explicitly to choose which history to continue."
                )
                raise ChronicleScopeError(msg)
            as_of_key = f"as_of:{as_of_year}" if as_of_year is not None else ""
            resolved_id = existing_ids[0] if existing_ids else derive_chronicle_id(resolved_topic, scope_key=as_of_key)

        knowledge_flow, population_pmids = await self._knowledge_flow(
            query=resolved_topic,
            pmids=expansion.population if expansion is not None else normalized_pmids,
            min_year=min_year,
            max_year=max_year,
            as_of_year=as_of_year,
            entry_pmids=[event.pmid for event in timeline.events if event.pmid and event.pmid.isdigit()],
            population_provenance=expansion.provenance if expansion is not None else None,
        )
        # Design cascade after indexing and text patterns: local classifier, then the optional model.
        timeline, learned_designs = await self._with_learned_study_designs(
            timeline, population_pmids or normalized_pmids, resolved_id
        )
        timeline, model_designs = await self._with_model_study_designs(timeline, resolved_id)

        def _assemble_revision(revision: int, previous: ChronicleSnapshot | None) -> ChronicleSnapshot:
            if previous is not None and not self._topics_match(previous.topic, resolved_topic):
                msg = (
                    f"Chronicle {resolved_id} belongs to topic {previous.topic!r}; "
                    f"it cannot be continued as {resolved_topic!r}."
                )
                raise ChronicleScopeError(msg)
            previous_as_of = previous.input_scope.filters.get("as_of_year") if previous is not None else None
            if previous is not None and previous_as_of != as_of_year:
                msg = (
                    f"Chronicle {resolved_id} records valid-time cut {previous_as_of!r}; "
                    f"a revision with as_of_year={as_of_year!r} belongs to a separate chronicle."
                )
                raise ChronicleScopeError(msg)

            stable_topic = previous.topic if previous is not None else resolved_topic
            historical_entry_ids: dict[str, str] = {}
            ambiguous_evidence_ids: set[str] = set()
            if previous is not None:
                for previous_entry in previous.entries:
                    for article in previous_entry.evidence.all_articles:
                        evidence_id = article.evidence_id
                        prior_id = historical_entry_ids.get(evidence_id)
                        if prior_id is not None and prior_id != previous_entry.entry_id:
                            ambiguous_evidence_ids.add(evidence_id)
                        else:
                            historical_entry_ids[evidence_id] = previous_entry.entry_id
                for evidence_id in ambiguous_evidence_ids:
                    historical_entry_ids.pop(evidence_id, None)
            snapshot = assemble_chronicle(
                topic=stable_topic,
                timeline=timeline,
                tree=build_chronicle_lineage(timeline) if timeline.events else None,
                scope=scope,
                chronicle_id=resolved_id,
                revision=revision,
                created_at=previous.created_at if previous else None,
                entry_id_overrides=historical_entry_ids,
            )
            mermaid = render_chronicle_mermaid_result(snapshot)
            snapshot.metadata["mermaid_validation"] = mermaid.to_dict()
            if learned_designs is not None:
                snapshot.metadata["design_classifier"] = learned_designs
            if model_designs is not None:
                snapshot.metadata["decision_model"] = model_designs
            if knowledge_flow is not None:
                snapshot.metadata["knowledge_flow"] = knowledge_flow
            if expansion is not None:
                snapshot.metadata["seed_expansion"] = {
                    **expansion.provenance,
                    "top_related": [
                        {"pmid": pmid, **expansion.scores[pmid]} for pmid in expansion.related[:SEED_SCORES_KEPT]
                    ],
                }
            if as_of_year is not None:
                snapshot.metadata["valid_time"] = {
                    "cut_year": as_of_year,
                    "entry_selection": "pubmed_relevance",
                    "selection_basis": "relevance",
                    "observed_now_on_entries": ["citation_count", "rcr"],
                    "note": (
                        "Historical reconstruction: entries and population stop at the cut year and entries are selected and "
                        "ordered by PubMed relevance, not later citations, but citation counts shown on entries are observed at "
                        "build time and PubMed indexing reflects today."
                    ),
                }
            # Audit the names the payload builder produces, not a self-declared
            # constant. The manifest is created by the session artifact store;
            # every other required name must be present in this projection.
            snapshot.audit = audit_chronicle(
                snapshot,
                artifact_files=["manifest.json", *self.artifact_file_names_for(snapshot)],
                mermaid=mermaid,
            )
            return snapshot

        # ChronicleStore uses an inter-process file lock and blocking filesystem
        # durability calls. Keep that work off the MCP server's async event loop.
        snapshot = await asyncio.to_thread(self._store.append, resolved_id, _assemble_revision)
        await asyncio.to_thread(record_events, self._events, self._revision_events(snapshot))
        return snapshot

    @staticmethod
    def _revision_events(snapshot: ChronicleSnapshot) -> list[DomainEvent]:
        """Return the facts a persisted revision tells other contexts."""
        events: list[DomainEvent] = [
            chronicle_revision_recorded(
                snapshot.chronicle_id,
                snapshot.revision,
                topic=snapshot.topic,
                recorded_at=snapshot.updated_at,
                as_of_year=snapshot.input_scope.filters.get("as_of_year"),
            )
        ]
        for item in _retracted_in_structure(snapshot):
            events.append(
                integrity_observed(
                    str(item.get("pmid")),
                    "retracted",
                    producer="chronicle",
                    context={
                        "chronicle_id": snapshot.chronicle_id,
                        "revision": snapshot.revision,
                        "on_main_path": bool(item.get("on_main_path") or item.get("on_primary_path")),
                    },
                )
            )
        return events

    def integrity_learned_elsewhere(self, snapshot: ChronicleSnapshot) -> list[dict[str, Any]] | None:
        """Return integrity facts about this revision's papers that the revision does not reflect.

        Each fact is one the tenant's event log holds (from a later build, an
        evidence-ledger check, ...) about a paper shown in the revision, other
        than retractions the revision's own structure already flags. ``when``
        says whether it was recorded before or after the revision: before
        means the system knew and this revision missed it; after means it is
        hindsight relative to the revision, which is never rewritten.
        Returns ``None`` without an event log or when it cannot be read.
        """
        if self._events is None:
            return None
        pmids = {article.pmid for article in snapshot.evidence_articles if article.pmid}
        structure = snapshot.metadata.get("knowledge_flow")
        papers = structure.get("papers") if isinstance(structure, dict) else None
        if isinstance(papers, dict):
            pmids |= {str(pmid) for pmid in papers}
        reflected = {str(item.get("pmid")) for item in _retracted_in_structure(snapshot)}
        try:
            observations = integrity_observations(self._events, pmids)
        except EventLogError:
            return None
        learned: list[dict[str, Any]] = []
        for observation in observations:
            if observation["status"] == "retracted" and str(observation["pmid"]) in reflected:
                continue
            before = recorded_before(str(observation["recorded_at"]), snapshot.updated_at)
            learned.append({**observation, "when": "unknown" if before is None else "before" if before else "after"})
        return learned

    async def _with_learned_study_designs(
        self, timeline: ResearchTimeline, population_pmids: Sequence[str], chronicle_id: str
    ) -> tuple[ResearchTimeline, dict[str, Any] | None]:
        """Name designs nothing else classified with a classifier trained on indexed records.

        Training records are the timeline's indexed events plus up to
        :data:`DESIGN_TRAINING_SAMPLE` of the population's newest records
        outside the timeline. Returns the timeline with predictions in event
        metadata (a copy) and a summary, or ``None`` when the classifier is off.
        """
        if not self._design_classifier:
            return timeline, None
        training: list[tuple[str, str]] = []
        targets: dict[str, str] = {}
        for event in timeline.events:
            metadata = event.metadata if isinstance(event.metadata, dict) else {}
            abstract = metadata.get("abstract")
            text = f"{event.title or ''} {abstract if isinstance(abstract, str) else ''}".strip()
            family = indexed_design_family(metadata.get("publication_types"))
            if family is not None and text:
                training.append((text, family))
                continue
            if not event.pmid or not event.pmid.isdigit() or not text:
                continue
            design = classify_study_design(
                metadata.get("publication_types"),
                metadata.get("mesh_terms"),
                title=event.title,
                abstract=abstract if isinstance(abstract, str) else None,
            )
            if not design.classified:
                targets[event.pmid] = text
        if not targets:
            return timeline, {"policy": DESIGN_POLICY_VERSION, "asked": 0, "filled": 0}
        training += await self._design_training_sample(timeline, population_pmids)
        result = await asyncio.to_thread(predict_designs, training, targets)
        summary = result.describe()
        if not result.predictions:
            return timeline, summary
        await asyncio.to_thread(
            record_events,
            self._events,
            [
                decision_policy_applied(
                    point=POINT_STUDY_DESIGN,
                    subject=f"chronicle:{chronicle_id}",
                    producer="chronicle",
                    data={
                        **summary,
                        "predictions": {
                            pmid: {"family": item.family, "margin": item.margin}
                            for pmid, item in sorted(result.predictions.items())
                        },
                    },
                    order=[f"{pmid}:{item.family}" for pmid, item in sorted(result.predictions.items())],
                )
            ],
        )
        events = [
            dataclasses.replace(
                event,
                metadata={
                    **(event.metadata or {}),
                    LEARNED_STUDY_DESIGN_KEY: {
                        "family": result.predictions[event.pmid].family,
                        "margin": result.predictions[event.pmid].margin,
                    },
                },
            )
            if event.pmid in result.predictions
            else event
            for event in timeline.events
        ]
        return dataclasses.replace(timeline, events=events), summary

    async def _design_training_sample(
        self, timeline: ResearchTimeline, population_pmids: Sequence[str]
    ) -> list[tuple[str, str]]:
        """Indexed population records outside the timeline, newest first; empty when unavailable."""
        source = self._design_records
        if source is None:
            return []
        in_timeline = {event.pmid for event in timeline.events if event.pmid}
        candidates = sorted(
            {pmid for pmid in population_pmids if pmid.isdigit() and pmid not in in_timeline}, key=int, reverse=True
        )[:DESIGN_TRAINING_SAMPLE]
        if not candidates:
            return []
        try:
            rows = await source.fetch_details(candidates)
        except (PubMedSearchError, TimeoutError) as exc:
            logger.warning("Design classifier training sample unavailable (%s)", type(exc).__name__)
            return []
        sample = []
        for row in rows or []:
            if not isinstance(row, dict):
                continue
            family = indexed_design_family(row.get("publication_types"))
            text = f"{row.get('title') or ''} {row.get('abstract') or ''}".strip()
            if family is not None and text:
                sample.append((text, family))
        return sample

    async def _with_model_study_designs(
        self, timeline: ResearchTimeline, chronicle_id: str
    ) -> tuple[ResearchTimeline, dict[str, Any] | None]:
        """Ask the decision model for designs nothing else classified.

        Returns the timeline with suggestions in event metadata (a copy; the
        retrieved events are not changed) and a summary for the revision, or the
        timeline unchanged and ``None`` when no model is configured.
        """
        model = self._decision_model
        if model is None or not model.enabled_for(POINT_STUDY_DESIGN):
            return timeline, None
        candidates = []
        for event in timeline.events:
            metadata = event.metadata if isinstance(event.metadata, dict) else {}
            abstract = metadata.get("abstract")
            if not event.pmid or not event.pmid.isdigit() or LEARNED_STUDY_DESIGN_KEY in metadata:
                continue
            design = classify_study_design(
                metadata.get("publication_types"),
                metadata.get("mesh_terms"),
                title=event.title,
                abstract=abstract if isinstance(abstract, str) else None,
            )
            if not design.classified:
                candidates.append(event)
        if not candidates:
            return timeline, {"point": POINT_STUDY_DESIGN, "asked": 0, "filled": 0}
        batch = await ask_decision_model(
            model,
            point=POINT_STUDY_DESIGN,
            pmids=[event.pmid for event in candidates if event.pmid],
            states=[
                {
                    "title": event.title or "",
                    "abstract": str((event.metadata or {}).get("abstract") or "")[:_MODEL_ABSTRACT_CHARS],
                }
                for event in candidates
            ],
            questions=[_DESIGN_QUESTION],
            events=self._events,
            producer="chronicle",
            context=chronicle_id,
        )
        filled: dict[int, dict[str, Any]] = {}
        for event, answers in zip(candidates, batch.answers, strict=True):
            answer = answers.get("design")
            if answer is not None and answer.value and answer.probability >= self._model_design_min_probability:
                filled[id(event)] = {"family": answer.value, "probability": round(answer.probability, 4)}
        summary: dict[str, Any] = {
            "point": POINT_STUDY_DESIGN,
            "asked": len(candidates),
            "answered": batch.answered,
            "filled": len(filled),
            "min_probability": self._model_design_min_probability,
        }
        if batch.info is not None:
            summary["model"] = batch.info.to_dict()
        if not filled:
            return timeline, summary
        events = [
            dataclasses.replace(event, metadata={**(event.metadata or {}), MODEL_STUDY_DESIGN_KEY: filled[id(event)]})
            if id(event) in filled
            else event
            for event in timeline.events
        ]
        return dataclasses.replace(timeline, events=events), summary

    async def _knowledge_flow(
        self,
        *,
        query: str,
        pmids: list[str],
        min_year: int | None,
        max_year: int | None,
        as_of_year: int | None,
        entry_pmids: Sequence[str] = (),
        population_provenance: Mapping[str, Any] | None = None,
    ) -> tuple[dict[str, Any] | None, list[str]]:
        """Compute the knowledge-flow structure of the revision's whole population.

        Topic mode reads the topic's complete PMID set (not the ranked
        candidates); PMID and seed modes use the explicit set, described by
        *population_provenance* when given. Provider failures are
        recorded as an ``unavailable`` structure instead of failing the build.
        Returns the structure (``None`` when no citation source is configured)
        and the population's PMIDs (empty when it could not be read).
        """
        source = self._citations
        if source is None:
            return None, []
        # Publication types need only the query (topic mode) or the explicit
        # PMIDs, so they are read while the citation records are.
        flags_read = asyncio.ensure_future(
            self._publication_flags(source, query, pmids=pmids, min_year=min_year, max_year=max_year)
        )
        try:
            try:
                if pmids:
                    population = Population(
                        pmids=list(pmids),
                        provenance=dict(population_provenance)
                        if population_provenance is not None
                        else {"mode": "pmids", "available": len(pmids), "retrieved": len(pmids), "truncated": False},
                    )
                else:
                    population = await source.population(query, min_year=min_year, max_year=max_year)
                records = await source.citation_records(population.pmids)
                cut, dropped = cut_population(records, as_of_year)
                # Roots must lie outside the whole query, not merely outside the
                # papers that have iCite rows or survived the valid-time cut.
                within = frozenset(population.pmids) | frozenset(records)
                candidates = rank_roots(cut, within=within, limit=DEFAULT_ROOT_LIMIT + ROOT_LOOKAHEAD)
                root_details = await source.citation_records([candidate.pmid for candidate in candidates])
            except (PubMedSearchError, TimeoutError) as exc:
                logger.warning("Chronicle knowledge-flow data unavailable (%s)", type(exc).__name__)
                return unavailable_structure(
                    f"Citation data could not be retrieved ({type(exc).__name__}); retry the build later.",
                    as_of_year=as_of_year,
                ), []
            flags = await flags_read
        finally:
            flags_read.cancel()  # no-op once it finished; stops it when the citation reads failed

        provenance = {**population.provenance, "with_citation_data": len(records)}
        structure = await asyncio.to_thread(
            build_knowledge_flow_structure,
            cut,
            population=provenance,
            as_of_year=as_of_year,
            flags=flags,
            root_details=root_details,
            cut_dropped=dropped,
            population_pmids=within,
            entry_pmids=entry_pmids,
        )
        gaps = structure.get("gaps")
        if isinstance(gaps, dict) and gaps.get("status") == "ok":
            gaps["stated"] = await self._stated_gaps(cut, flags)
        return structure, list(population.pmids)

    @staticmethod
    async def _publication_flags(
        source: ChronicleCitationSource,
        query: str,
        *,
        pmids: list[str],
        min_year: int | None,
        max_year: int | None,
    ) -> PublicationFlags | None:
        """Read publication types for the population; ``None`` when PubMed cannot be read."""
        try:
            if pmids:
                return await source.publication_flags_among(list(pmids))
            return await source.publication_flags(query, min_year=min_year, max_year=max_year)
        except (PubMedSearchError, TimeoutError) as exc:
            logger.warning("Chronicle publication-type lookup unavailable (%s)", type(exc).__name__)
            return None

    async def _stated_gaps(
        self, records: Mapping[str, CitationRecord], flags: PublicationFlags | None
    ) -> dict[str, Any]:
        """Quote the gap sentences of the population's most recent secondary literature."""
        if flags is None:
            return {"status": "unavailable", "reason": "PubMed publication types could not be read.", "items": []}
        if self._design_records is None:
            return {"status": "unavailable", "reason": "PubMed abstracts cannot be read here.", "items": []}
        years = [record.year for record in records.values() if record.year is not None]
        if not years:
            return {"status": "ok", "papers_read": 0, "items": []}
        since = max(years) - STATED_GAP_YEARS + 1
        recent = sorted(
            (pmid for pmid in flags.secondary if pmid in records and (records[pmid].year or 0) >= since),
            key=lambda pmid: (-(records[pmid].year or 0), -int(pmid)),
        )[:STATED_GAP_PAPERS]
        if not recent:
            return {"status": "ok", "since_year": since, "papers_read": 0, "items": []}
        try:
            rows = await self._design_records.fetch_details(recent)
        except (PubMedSearchError, TimeoutError) as exc:
            logger.warning("Stated gaps unavailable (%s)", type(exc).__name__)
            return {
                "status": "unavailable",
                "reason": f"PubMed abstracts could not be read ({type(exc).__name__}).",
                "items": [],
            }
        by_pmid = {str(row.get("pmid")): row for row in rows or [] if isinstance(row, dict)}
        papers = [
            {
                "pmid": pmid,
                "year": records[pmid].year,
                "title": by_pmid[pmid].get("title") or records[pmid].title,
                "abstract": by_pmid[pmid].get("abstract"),
            }
            for pmid in recent
            if pmid in by_pmid
        ]
        return {
            "status": "ok",
            "since_year": since,
            "papers_read": len(papers),
            "source": "PubMed abstracts of the most recent secondary literature; sentences quoted verbatim",
            "items": stated_gaps(papers),
        }

    async def _co_citations(
        self, claims: Sequence[HistoricalClaim]
    ) -> tuple[dict[str, CitationLinks], dict[str, int | None]]:
        """Read the citing papers of ``never_cocited`` pairs and the years of those citing both."""
        source = self._citations
        pairs = [claim.pmids for claim in claims if claim.kind == "never_cocited"]
        if source is None or not pairs:
            return {}, {}
        pmids = list(dict.fromkeys(pmid for pair in pairs for pmid in pair))
        try:
            links = await source.citation_links(pmids, with_cited_by=True)
            # Each pair gets its own share of year lookups, oldest (lowest PMID) first,
            # so one heavily co-cited pair cannot leave another pair's papers unread.
            share = max(MAX_CO_CITING_DATED // len(pairs), MIN_CO_CITING_DATED)
            common = sorted(
                {
                    pmid
                    for first, second in pairs
                    if first in links and second in links
                    for pmid in sorted(set(links[first].cited_by) & set(links[second].cited_by), key=int)[:share]
                },
                key=int,
            )
            dated = await source.citation_links(common, with_cited_by=False) if common else {}
        except (PubMedSearchError, TimeoutError) as exc:
            logger.warning("Chronicle co-citation check could not read iCite (%s)", type(exc).__name__)
            return {}, {}
        return links, {pmid: dated[pmid].year if pmid in dated else None for pmid in common}

    async def _gap_counts(
        self, snapshot: ChronicleSnapshot, claims: Sequence[HistoricalClaim]
    ) -> tuple[dict[int, MatchCount], dict[int, str]]:
        """Count PubMed records for each ``no_study_before`` claim within the chronicle's topic."""
        counts: dict[int, MatchCount] = {}
        problems: dict[int, str] = {}
        scope = snapshot.input_scope
        for index, claim in enumerate(claims):
            if claim.kind != "no_study_before":
                continue
            if scope.mode != "topic" or not scope.query:
                problems[index] = (
                    "no_study_before counts PubMed records of a topic chronicle; this chronicle was built from "
                    f"{scope.mode}, so there is no topic query to count within."
                )
                continue
            if self._citations is None:
                problems[index] = "PubMed counts are not available here."
                continue
            try:
                counts[index] = await self._citations.count_matching(
                    claim.pubmed_query(scope.query), max_year=claim.year
                )
            except (PubMedSearchError, TimeoutError) as exc:
                logger.warning("Chronicle gap count unavailable (%s)", type(exc).__name__)
                problems[index] = f"PubMed could not be searched ({type(exc).__name__}); retry the check later."
        return counts, problems

    async def check(self, snapshot: ChronicleSnapshot, claims: Sequence[HistoricalClaim]) -> dict[str, Any]:
        """Check historical claims against *snapshot* and the papers' iCite records.

        Structure claims (main path, roots, earliest) are judged against the
        revision's stored structure; year and citation claims against iCite.
        An iCite outage makes only the latter unverifiable.
        """
        pmids = list(dict.fromkeys(pmid for claim in claims for pmid in claim.pmids))
        records: dict[str, CitationRecord] = {}
        available = self._citations is not None
        if self._citations is not None and pmids:
            try:
                records = await self._citations.citation_records(pmids)
            except (PubMedSearchError, TimeoutError) as exc:
                logger.warning("Chronicle claim check could not read iCite (%s)", type(exc).__name__)
                available = False
        links, citer_years = await self._co_citations(claims) if available else ({}, {})
        pubmed_counts, problems = await self._gap_counts(snapshot, claims)
        report = verify_claims(
            claims,
            structure=snapshot.metadata.get("knowledge_flow"),
            records=records,
            records_available=available,
            links=links,
            citer_years=citer_years,
            pubmed_counts=pubmed_counts,
            problems=problems,
        )
        return {
            "chronicle_id": snapshot.chronicle_id,
            "revision": snapshot.revision,
            "recorded_at": snapshot.updated_at,
            "checked_at": datetime.now(timezone.utc).isoformat(),
            **report,
        }

    def load(self, chronicle_id: str, revision: int | None = None) -> ChronicleSnapshot | None:
        """Load one chronicle revision, defaulting to the latest."""
        return self._store.load(chronicle_id, revision)

    def load_recorded_on(self, chronicle_id: str, moment: datetime) -> ChronicleSnapshot | None:
        """Return the revision that was current at *moment* (transaction time).

        This is the second time axis: ``as_of_year`` cuts what was published,
        while this answers "what had this server recorded by then". Returns
        ``None`` when no revision had been recorded yet.
        """
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=timezone.utc)
        for revision in sorted(self._store.list_revisions(chronicle_id), reverse=True):
            snapshot = self._store.load(chronicle_id, revision)
            if snapshot is None:
                continue
            try:
                recorded = datetime.fromisoformat(snapshot.updated_at)
            except ValueError:
                continue
            if recorded.tzinfo is None:
                recorded = recorded.replace(tzinfo=timezone.utc)
            if recorded <= moment:
                return snapshot
        return None

    def list_chronicles(self, *, topic: str | None = None, limit: int = 20) -> list[dict[str, Any]]:
        """List stored chronicles, most recently updated first."""
        return self._store.list_chronicles(topic=topic, limit=limit)

    def find_chronicle_ids_by_topic(self, topic: str) -> list[str]:
        """Return every stored chronicle ID matching one normalized exact topic."""
        return self._store.find_chronicle_ids_by_topic(topic)

    def list_revisions(self, chronicle_id: str) -> list[int]:
        """List every stored revision number for *chronicle_id*."""
        return self._store.list_revisions(chronicle_id)

    def diff(self, chronicle_id: str, from_revision: int, to_revision: int | None = None) -> dict[str, Any]:
        """Compare two revisions of one chronicle.

        Args:
            chronicle_id: Chronicle to compare.
            from_revision: Earlier revision number.
            to_revision: Later revision number, or ``None`` for the latest.

        Returns:
            The delta report from :func:`diff_chronicles`.

        Raises:
            ValueError: If the range is not forward or either revision is absent.
        """
        if to_revision is not None and from_revision >= to_revision:
            msg = f"Chronicle diffs must be forward and strictly increasing: revision {from_revision} -> {to_revision}"
            raise ValueError(msg)

        before = self._store.load(chronicle_id, from_revision)
        after = self._store.load(chronicle_id, to_revision)
        missing = [
            str(requested)
            for requested, snapshot in ((from_revision, before), (to_revision or "latest", after))
            if snapshot is None
        ]
        if missing or before is None or after is None:
            stored = self._store.list_revisions(chronicle_id)
            available = f"Stored revisions: {stored}" if stored else "No revisions are stored yet"
            msg = f"Revision {' and '.join(missing)} not found for chronicle {chronicle_id}. {available}."
            raise ChronicleScopeError(msg)
        return diff_chronicles(before, after)

    def changes_since_previous(self, snapshot: ChronicleSnapshot) -> dict[str, Any] | None:
        """Compare a built snapshot to its predecessor without failing the build."""
        if snapshot.revision <= 1:
            return None
        try:
            previous = self._store.load(snapshot.chronicle_id, snapshot.revision - 1)
            return diff_chronicles(previous, snapshot) if previous is not None else None
        except Exception as exc:
            logger.warning("Chronicle change summary unavailable (%s)", type(exc).__name__)
            return None

    def narrate(self, snapshot: ChronicleSnapshot, *, mode: str = "brief") -> str:
        """Render *snapshot* as evidence-backed Markdown."""
        return narrate_chronicle(snapshot, mode=mode)

    def compare(self, chronicle_ids: Sequence[str]) -> dict[str, Any]:
        """Compare the latest revision of several stored chronicles.

        Args:
            chronicle_ids: Two or more chronicle identifiers.

        Returns:
            The comparison report from :func:`compare_chronicles`.

        Raises:
            ValueError: If fewer than two IDs are given or any is not stored.
        """
        snapshots: list[ChronicleSnapshot] = []
        missing: list[str] = []
        for chronicle_id in chronicle_ids:
            snapshot = self._store.load(chronicle_id)
            if snapshot is None:
                missing.append(chronicle_id)
            else:
                snapshots.append(snapshot)

        if missing:
            msg = f"No stored chronicle for: {', '.join(missing)}. Build each topic first."
            raise ValueError(msg)
        return compare_chronicles(snapshots)

    @staticmethod
    def artifact_file_names() -> list[str]:
        """Return the file names a persisted chronicle artifact must contain."""
        return ["manifest.json", *CHRONICLE_ARTIFACT_FILES]

    @staticmethod
    def artifact_file_names_for(snapshot: ChronicleSnapshot) -> list[str]:
        """Return the payload names :meth:`build_artifact_files` writes for *snapshot*.

        Pure: it builds no payload. The manifest and an optional
        ``narrative.md`` are not included.
        """
        names = list(CHRONICLE_ARTIFACT_FILES)
        if isinstance(snapshot.metadata.get("knowledge_flow"), dict):
            names.append("knowledge_flow.json")
        return names

    @classmethod
    def build_artifact_files(cls, snapshot: ChronicleSnapshot, *, narrative: str | None = None) -> dict[str, Any]:
        """Build the artifact payload for one chronicle revision.

        Args:
            snapshot: The revision to serialize.
            narrative: Optional narrative Markdown to include as ``narrative.md``.

        Returns:
            A mapping of file name to content, ready for the artifact store,
            with exactly the names :meth:`artifact_file_names_for` lists.
        """
        mermaid_result = render_chronicle_mermaid_result(snapshot)
        builders: dict[str, Callable[[], Any]] = {
            "snapshot.json": snapshot.to_dict,
            "chronicle_map.json": lambda: project_chronicle_map(snapshot),
            "chronicle.mmd": lambda: mermaid_result.source,
            "mermaid_validation.json": mermaid_result.to_dict,
            "timeline.json": lambda: project_timeline(snapshot),
            "lineage_tree.json": lambda: project_lineage_tree(snapshot),
            "graph.json": lambda: project_graph(snapshot),
            "evidence.json": lambda: project_evidence(snapshot),
            "milestones.json": lambda: analyze_milestones(snapshot),
            "audit.json": snapshot.audit.to_dict,
            "knowledge_flow.json": lambda: project_structure(snapshot),
        }
        files: dict[str, Any] = {name: builders[name]() for name in cls.artifact_file_names_for(snapshot)}
        if narrative:
            files["narrative.md"] = narrative
        return files

    @staticmethod
    def render(snapshot: ChronicleSnapshot, output_format: str) -> dict[str, Any] | str:
        """Render a chronicle projection in the requested format.

        Args:
            snapshot: The revision to render.
            output_format: One of ``json``, ``chronicle_map``, ``timeline``,
                ``tree``, ``graph``, ``evidence``, ``mermaid``,
                ``milestones``, ``narrative``, or ``structure``.

        Returns:
            A dict for JSON projections, or a string for text renderings.

        Raises:
            ValueError: If *output_format* is not supported.
        """
        renderers: dict[str, Callable[[], dict[str, Any] | str]] = {
            "json": snapshot.to_dict,
            "chronicle_map": lambda: project_chronicle_map(snapshot),
            "timeline": lambda: project_timeline(snapshot),
            "tree": lambda: project_lineage_tree(snapshot),
            "graph": lambda: project_graph(snapshot),
            "evidence": lambda: project_evidence(snapshot),
            "milestones": lambda: analyze_milestones(snapshot),
            "mermaid": lambda: render_chronicle_mermaid_result(snapshot).source,
            "narrative": lambda: narrate_chronicle(snapshot, mode="full"),
            "structure": lambda: project_structure(snapshot),
        }
        renderer = renderers.get(output_format)
        if renderer is None:
            msg = f"Unsupported chronicle output format: {output_format!r}. Choose one of {sorted(renderers)}."
            raise ValueError(msg)
        return renderer()

    @staticmethod
    def _extract_source_counts(timeline: ResearchTimeline) -> dict[str, Any]:
        """Pull per-source retrieval counts out of timeline metadata."""
        metadata = timeline.metadata if isinstance(timeline.metadata, dict) else {}
        counts = metadata.get("source_counts")
        return dict(counts) if isinstance(counts, dict) else {}

    @staticmethod
    def _topics_match(left: str, right: str) -> bool:
        """Return whether two topic labels differ only by safe normalization."""
        return canonical_topic_key(left) == canonical_topic_key(right)


__all__ = [
    "CHRONICLE_ARTIFACT_FILES",
    "CHRONICLE_READ_ORDER",
    "ChronicleEvidenceProvider",
    "ChronicleService",
]
