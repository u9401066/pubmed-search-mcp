"""Shared laya loading and question definitions (run with the scratch venv python)."""
from __future__ import annotations

import os
import resource
import time

import torch

THREADS = int(os.environ.get("EVAL_THREADS", "4"))
torch.set_num_threads(THREADS)

from laya import Router  # noqa: E402
from laya.revisions import PINNED_REVISIONS  # noqa: E402

REPO = "convaiinnovations/laya"
REVISION = PINNED_REVISIONS[REPO]


def load_router():
    """English ModernBERT-large checkpoint only, pinned to laya's reviewed revision, vega lane off."""
    t0 = time.perf_counter()
    router = Router(revision=REVISION, vega=False, default="english", max_loaded=1)
    router.preload(["english"])
    load_s = time.perf_counter() - t0
    agent = router._agents["english"]
    info = {
        "laya_version": __import__("laya").__version__,
        "torch_version": torch.__version__,
        "torch_threads": torch.get_num_threads(),
        "checkpoint_repo": REPO,
        "checkpoint_subfolder": None,
        "checkpoint_revision": router.loaded_revisions.get("english"),
        "router_model": "english",
        "vega": False,
        "device": str(getattr(agent, "device", "cpu")),
        "cfg": {k: v for k, v in getattr(agent, "cfg", {}).items() if isinstance(v, (int, float, str, bool))},
        "load_seconds": load_s,
        "maxrss_mb_after_load": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024,
        "n_params": sum(p.numel() for p in agent.model.parameters()) if hasattr(agent, "model") else None,
    }
    return router, info


def maxrss_mb() -> float:
    return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024


def screening_questions(review_title: str) -> dict:
    """Two phrasings of the include question; each is asked in its OWN forward pass."""
    return {
        "p1_include": {
            "inc": {
                "type": "noul",
                "instructions": (
                    f'Should this record be included in a systematic review titled "{review_title}"?'
                ),
            }
        },
        "p2_relevant_study": {
            "inc": {
                "type": "noul",
                "instructions": (
                    f'Is this article a study that addresses the question of the systematic review "{review_title}", '
                    "so that it could be one of the review's included studies?"
                ),
            }
        },
    }


FAMILY_DESCRIPTIONS = {
    "trial": "clinical trial reporting results, randomized or non-randomized intervention study",
    "evidence_synthesis": "systematic review or meta-analysis pooling earlier studies",
    "observational": "observational study: cohort, case-control or cross-sectional",
    "review": "narrative or scoping review of the literature, not systematic",
    "case_report": "case report or case series of individual patients",
    "guidance": "clinical practice guideline or consensus statement",
    "protocol": "protocol of a planned trial or review, no results yet",
    "commentary": "editorial, comment, letter or news item",
    "publication_notice": "erratum, retraction or expression of concern",
    "other": "other research: laboratory, animal, validation, comparative or pilot study",
}


def design_question(families: list[str]) -> dict:
    return {
        "design": {
            "type": "choice",
            "instructions": "What is the study design of this article?",
            "criteria": {f: FAMILY_DESCRIPTIONS[f] for f in families},
        }
    }


def record_state(title: str, abstract: str) -> dict:
    return {"title": title or "", "abstract": abstract or ""}
