"""Which deciders answer each decision point, in what order, and how their answers combine.

A decision point can have several deciders: PubMed indexing, text rules, local
learned models and the optional external decision model. How they combine is
the policy, declared here as data so that responses, the event log and the
documentation name the same thing (``docs/design/QUERY_BROKER_AND_DECISIONS.md``).

Two combinations exist, each chosen by measurement (decision-model report and
its 0.17.0 addendum):

- ``prior_then_learned`` (screening priority): priors rank the queue, fused by
  mean rank, until the agents' own decisions can train a learner; the learner
  then ranks alone. Fusing it with the priors measured worse.
- ``cascade`` (study design): each step names a design only for records every
  earlier step left unclassified, and its label says which step it came from.

Invariants every policy keeps: deciders order or fill, never exclude a record
or override indexing; deterministic steps (verification, ``check``,
deduplication) are not decision points.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from pubmed_search.application.deciders import screening, study_design
from pubmed_search.application.decision_model import POINT_SCREENING_PRIORITY, POINT_STUDY_DESIGN

if TYPE_CHECKING:
    from pubmed_search.shared.settings import AppSettings


@dataclass(frozen=True)
class Decider:
    """One decider at a decision point."""

    name: str
    role: str
    setting: str | None = None
    note: str = ""


@dataclass(frozen=True)
class DecisionPolicy:
    """How a decision point combines its deciders."""

    point: str
    version: str
    combination: str
    deciders: tuple[Decider, ...]
    invariant: str

    def describe(self, enabled: dict[str, bool] | None = None) -> dict[str, Any]:
        """JSON-ready form; *enabled* marks which deciders this server runs."""
        return {
            "point": self.point,
            "version": self.version,
            "combination": self.combination,
            "deciders": [
                {
                    "name": decider.name,
                    "role": decider.role,
                    **({"setting": decider.setting} if decider.setting else {}),
                    **({"enabled": enabled[decider.name]} if enabled and decider.name in enabled else {}),
                    **({"note": decider.note} if decider.note else {}),
                }
                for decider in self.deciders
            ],
            "invariant": self.invariant,
        }


SCREENING_POLICY = DecisionPolicy(
    point=POINT_SCREENING_PRIORITY,
    version=screening.POLICY_VERSION,
    combination="prior_then_learned",
    deciders=(
        Decider(screening.LEXICAL, "prior", "PUBMED_SCREENING_DECIDERS", "BM25 against the ledger question"),
        Decider(screening.MODEL, "prior", "PUBMED_DECISION_MODEL_URL", "external decision model, off by default"),
        Decider(
            screening.LEARNED,
            "learner",
            "PUBMED_SCREENING_DECIDERS",
            "TF-IDF logistic regression on the ledger's decisions; ranks alone once one include and one exclude exist",
        ),
    ),
    invariant="Orders the queue only; every record still needs an agent's decision.",
)

STUDY_DESIGN_POLICY = DecisionPolicy(
    point=POINT_STUDY_DESIGN,
    version=study_design.POLICY_VERSION,
    combination="cascade",
    deciders=(
        Decider("pubmed_indexing", "step", note="publication types and MeSH design descriptors"),
        Decider("text_heuristic", "step", note="title and abstract patterns, marked [heuristic]"),
        Decider(
            "learned",
            "step",
            "PUBMED_DESIGN_CLASSIFIER",
            f"classifier trained on the population's indexed records, margin >= {study_design.MIN_MARGIN}, "
            "marked [learned]",
        ),
        Decider("model", "step", "PUBMED_DECISION_MODEL_POINTS", "external decision model (opt-in), marked [model]"),
    ),
    invariant="A later step names a design only for records every earlier step left unclassified.",
)

POLICIES = (SCREENING_POLICY, STUDY_DESIGN_POLICY)


def effective_policies(settings: AppSettings) -> list[dict[str, Any]]:
    """Each decision point's policy with the deciders this configuration runs."""
    local = screening.ScreeningDeciders.parse(settings.screening_deciders)
    model_points = {point.strip() for point in settings.decision_model_points.split(",") if point.strip()}
    model_on = bool(settings.decision_model_url)
    return [
        SCREENING_POLICY.describe(
            {
                screening.LEXICAL: local.lexical,
                screening.LEARNED: local.learned,
                screening.MODEL: model_on and POINT_SCREENING_PRIORITY in model_points,
            }
        ),
        STUDY_DESIGN_POLICY.describe(
            {
                "pubmed_indexing": True,
                "text_heuristic": True,
                "learned": settings.design_classifier,
                "model": model_on and POINT_STUDY_DESIGN in model_points,
            }
        ),
    ]


__all__ = ["POLICIES", "SCREENING_POLICY", "STUDY_DESIGN_POLICY", "Decider", "DecisionPolicy", "effective_policies"]
