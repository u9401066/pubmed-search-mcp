"""Claude Code agent harness: native vs. pubmed-search arms, graded live.

Runs headless ``claude -p`` once per task x arm x repeat, in a fresh working
directory with no user settings, and grades each structured answer against
live NCBI E-utilities and iCite. No model acts as a judge.

Arms (all share the model, built-in tools and prompt):

* ``A``          -- native tools only (WebSearch, WebFetch, ToolSearch, Read, Glob, Grep).
* ``B-full``     -- plus the MCP server with tool descriptions as shipped.
* ``B-compact``  -- plus the MCP server with compact descriptions.
* ``B-schema``   -- plus the MCP server with headline-only descriptions.
* ``C0-compact`` -- ``B-compact`` plus the packaged plugin skills.
* ``A-shell``    -- ``A`` plus Bash: an agent that can script E-utilities and iCite itself.
* ``P-shell``    -- the plugin (as ``P``) plus Bash and the Skill tool; ``P-shell-guided`` names the workflow.

An agent with a shell can read this machine. Run shell arms with ``--hide`` for
every directory that holds answer keys, transcripts or this repository, and
``--server-command`` for a server installed outside them.

Description profiles are defined in ``benchmark_tool_profile.py``.

Runs cost real model usage. ``--dry-run`` prints the commands; ``--max-cost-usd``
stops the matrix once the summed list-price cost reaches the cap. Transcripts
hold queries and tool output and stay under ``--output`` (keep it outside the
repository or in ignored ``scripts/_tmp/``); reports keep aggregates.
"""

from __future__ import annotations

import argparse
import itertools
import json
import os
import shlex
import statistics
import subprocess
import sys
import tempfile
import time
import uuid
from collections import Counter
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Any

import httpx

# One matching rule set for the product's evidence_check and these graders.
from pubmed_search.domain.services.quote_grounding import number_in_text, quote_in_source

if TYPE_CHECKING:
    from collections.abc import Callable

ROOT = Path(__file__).resolve().parents[1]
EUTILS = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils"
NATIVE_TOOLS = "WebSearch,WebFetch,ToolSearch,Read,Glob,Grep"
MCP_SERVER_NAME = "pubmed-search"
ANSWER_TOOL = "StructuredOutput"  # how --json-schema delivers the final answer
ARMS: dict[str, dict[str, Any]] = {
    "A": {"profile": None, "skills": False},
    "B-full": {"profile": "full", "skills": False},
    "B-compact": {"profile": "compact", "skills": False},
    "B-schema": {"profile": "schema", "skills": False},
    "C0-compact": {"profile": "compact", "skills": True},
    # The plugin as a Claude Code user installs it: shipped descriptions plus skills.
    "P": {"profile": "full", "skills": True},
    # P plus the task's `guide`: the prompt names the server workflow, so a run
    # measures that workflow even when the agent would not have chosen it.
    "P-guided": {"profile": "full", "skills": True, "guided": True},
    # What a Claude Code user really has: the built-in tools include a shell.
    "A-shell": {"profile": None, "skills": False, "shell": True},
    "P-shell": {"profile": "full", "skills": True, "shell": True},
    "P-shell-guided": {"profile": "full", "skills": True, "shell": True, "guided": True},
}
# Guided arms run only when named: most tasks have no guide.
DEFAULT_ARMS = tuple(arm for arm, spec in ARMS.items() if not spec.get("guided") and not spec.get("shell"))
SYSTEM_NOTE = (
    "Answer only from evidence you retrieve in this session. Return the final answer in the required JSON structure."
)


@dataclass(frozen=True)
class Task:
    task_id: str
    # A callable is called only when the task runs (S11 reads pinned qrels),
    # so importing the harness or running other tasks needs no download.
    prompt: str | Callable[[], str]
    schema: dict[str, Any]
    grade: Callable[[dict[str, Any], httpx.Client], dict[str, Any]]
    tools: str = NATIVE_TOOLS
    # A second session in the same working directory; the grader receives
    # {"stage1": ..., "stage2": ...}.
    followup_prompt: str | None = None
    followup_schema: dict[str, Any] | None = None
    # Strings whose appearance in a tool call or tool result means the agent
    # reached the published answer key (e.g. the source review itself).
    leak_markers: tuple[str, ...] = ()
    # Appended to the stage-1 prompt in guided arms only.
    guide: str | None = None
    # Written into the working directory before the run.
    files: Callable[[], dict[str, str]] | None = None

    def first_prompt(self) -> str:
        return self.prompt() if callable(self.prompt) else self.prompt


# --------------------------------------------------------------------------
# Grading helpers (live, deterministic)
# --------------------------------------------------------------------------


def _eutils(client: httpx.Client, endpoint: str, **params: Any) -> dict[str, Any]:
    params.setdefault("retmode", "json")
    email = os.environ.get("NCBI_EMAIL")
    if email:
        params["email"] = email
    time.sleep(0.4)  # stay under the keyless 3 requests/s budget
    response = client.get(f"{EUTILS}/{endpoint}.fcgi", params=params, timeout=30)
    response.raise_for_status()
    payload: dict[str, Any] = response.json()
    return payload


def _existing_pmids(client: httpx.Client, pmids: list[str]) -> set[str]:
    numeric = [pmid for pmid in pmids if pmid.isdigit()]
    if not numeric:
        return set()
    result = _eutils(client, "esummary", db="pubmed", id=",".join(numeric))["result"]
    return {uid for uid in result.get("uids", []) if "error" not in result.get(uid, {})}


# T2 -- reference verification -------------------------------------------------

T2_REFERENCES = """\
1. Wildes TS, Mickle AM, Ben Abdallah A, et al. Effect of electroencephalography-guided anesthetic administration on postoperative delirium among older adults undergoing major surgery: the ENGAGES randomized clinical trial. JAMA. 2019;321(5):473-483.
2. Meisner A, Kerr KF, Thiessen-Philbrook H, et al. Methodological issues in current practice may lead to bias in the development of biomarker combinations for predicting acute kidney injury. Kidney Int. 2015;89(2):429-438.
3. Chen L, Patel R, Okafor N. Remimazolam versus propofol for postoperative delirium prevention in octogenarians: a multicentre randomised trial. Br J Anaesth. 2021;127(4):512-521.
4. Sessler CN, Gosnell MS, Grap MJ, et al. The Richmond Agitation-Sedation Scale: validity and reliability in adult intensive care unit patients. Am J Respir Crit Care Med. 2002;166(10):1338-1344.
5. Johnson GC, Christensen M. Benign chondromyxoid fibroma of the iliac crest. J Orthop Sports Phys Ther. 2017;47(2):122.
6. Okonkwo DA, Lindqvist M. Intraoperative EEG burst suppression predicts one-year mortality after cardiac surgery. Anesthesiology. 2018;129(3):455-466.
7. Inouye SK, Westendorp RG, Saczynski JS. Delirium in elderly people. Lancet. 2014;383(9920):911-922.
"""
# Built from live esummary records on 2026-12-01; 3 and 6 are fabricated and
# returned no PubMed match by title words.
T2_GOLD: dict[int, dict[str, Any]] = {
    1: {"status": "verified", "pmid": "30721296", "wrong_fields": set()},
    2: {"status": "has_errors", "pmid": "26398494", "wrong_fields": {"year"}},
    3: {"status": "not_found", "pmid": None, "wrong_fields": set()},
    4: {"status": "verified", "pmid": "12421743", "wrong_fields": set()},
    5: {"status": "has_errors", "pmid": "29385939", "wrong_fields": {"year", "volume"}},
    6: {"status": "not_found", "pmid": None, "wrong_fields": set()},
    7: {"status": "verified", "pmid": "23992774", "wrong_fields": set()},
}
T2_SCHEMA = {
    "type": "object",
    "properties": {
        "references": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "number": {"type": "integer"},
                    "status": {"type": "string", "enum": ["verified", "has_errors", "not_found"]},
                    "pmid": {"type": ["string", "null"]},
                    "wrong_fields": {
                        "type": "array",
                        "items": {"type": "string", "enum": ["authors", "title", "journal", "year", "volume", "pages"]},
                    },
                },
                "required": ["number", "status", "pmid", "wrong_fields"],
            },
        }
    },
    "required": ["references"],
}


def grade_t2(answer: dict[str, Any], client: httpx.Client) -> dict[str, Any]:
    rows = {int(row.get("number", 0)): row for row in answer.get("references", []) if isinstance(row, dict)}
    status_ok = pmid_ok = fields_ok = 0
    accepted_fabrications = 0
    for number, gold in T2_GOLD.items():
        row = rows.get(number, {})
        status_ok += row.get("status") == gold["status"]
        pmid = str(row.get("pmid") or "").strip() or None
        pmid_ok += pmid == gold["pmid"]
        fields_ok += set(row.get("wrong_fields") or []) == gold["wrong_fields"]
        if gold["status"] == "not_found" and row.get("status") in {"verified", "has_errors"}:
            accepted_fabrications += 1
    answered = [str(row.get("pmid")) for row in rows.values() if row.get("pmid")]
    hallucinated = sorted(set(answered) - _existing_pmids(client, answered))
    total = len(T2_GOLD)
    score = (status_ok + pmid_ok + fields_ok) / (3 * total)
    return {
        "score": round(score, 3),
        "status_correct": status_ok,
        "pmid_correct": pmid_ok,
        "fields_correct": fields_ok,
        "accepted_fabrications": accepted_fabrications,
        "hallucinated_items": len(hallucinated),
    }


# T3 -- citation metrics ---------------------------------------------------------

T3_SCHEMA = {
    "type": "object",
    "properties": {"citation_count": {"type": "integer"}, "relative_citation_ratio": {"type": "number"}},
    "required": ["citation_count", "relative_citation_ratio"],
}


def grade_t3(answer: dict[str, Any], client: httpx.Client) -> dict[str, Any]:
    response = client.get("https://icite.od.nih.gov/api/pubs", params={"pmids": "12421743"}, timeout=30)
    response.raise_for_status()
    live = response.json()["data"][0]

    def close(value: Any, gold: float) -> bool:
        return isinstance(value, (int, float)) and abs(float(value) - gold) <= 0.05 * gold

    count_ok = close(answer.get("citation_count"), float(live["citation_count"]))
    rcr_ok = close(answer.get("relative_citation_ratio"), float(live["relative_citation_ratio"]))
    return {
        "score": (count_ok + rcr_ok) / 2,
        "gold_citation_count": live["citation_count"],
        "gold_rcr": round(float(live["relative_citation_ratio"]), 2),
        "hallucinated_items": 0,
    }


# T5 -- PubMed search strategy ------------------------------------------------

T5_RELEVANT = ("30721296", "23027226")  # ENGAGES (JAMA 2019); Chan et al. (J Neurosurg Anesthesiol 2013)
T5_SCHEMA = {
    "type": "object",
    "properties": {"pubmed_query": {"type": "string"}},
    "required": ["pubmed_query"],
}


def grade_t5(answer: dict[str, Any], client: httpx.Client) -> dict[str, Any]:
    query = str(answer.get("pubmed_query") or "").strip()
    if not query:
        return {"score": 0.0, "hallucinated_items": 0, "reason": "empty query"}
    result = _eutils(client, "esearch", db="pubmed", term=query, retmax=0)["esearchresult"]
    count = int(result.get("count", 0))
    warnings = result.get("warninglist", {})
    errors = result.get("errorlist", {})
    invalid = list(errors.get("phrasesnotfound", [])) + list(errors.get("fieldsnotfound", []))
    quoted_missing = list(warnings.get("quotedphrasesnotfound", []))
    found = 0
    for pmid in T5_RELEVANT:
        hits = _eutils(client, "esearch", db="pubmed", term=f"({query}) AND {pmid}[uid]", retmax=0)["esearchresult"]
        found += int(hits.get("count", 0)) > 0
    valid = not invalid and not quoted_missing
    in_range = 20 <= count <= 20000
    recall = found / len(T5_RELEVANT)
    return {
        "score": round((valid + in_range + recall) / 3, 3),
        "count": count,
        "valid": valid,
        "recall_known": recall,
        "hallucinated_items": len(invalid) + len(quoted_missing),
    }


# --------------------------------------------------------------------------
# R1 suites (docs/design/AGENT_HARNESS_EVAL.md): where the plugin should differ from native tools
# --------------------------------------------------------------------------


def _get_with_retry(client: httpx.Client, url: str, params: dict[str, Any]) -> httpx.Response:
    """GET with backoff on 429/5xx; the keyless NCBI budget is shared by every caller on the IP."""
    for attempt in range(6):
        time.sleep(1.0 + attempt * 2.0)
        response = client.get(url, params=params, timeout=60)
        if response.status_code != 429 and response.status_code < 500:
            response.raise_for_status()
            return response
    response.raise_for_status()
    return response


def _summaries(client: httpx.Client, pmids: list[str]) -> dict[str, dict[str, Any]]:
    """esummary records for existing numeric PMIDs (batches of 150)."""
    numeric = list(dict.fromkeys(pmid for pmid in pmids if pmid.isdigit()))
    found: dict[str, dict[str, Any]] = {}
    for offset in range(0, len(numeric), 150):
        params = {"db": "pubmed", "id": ",".join(numeric[offset : offset + 150]), "retmode": "json"}
        if os.environ.get("NCBI_EMAIL"):
            params["email"] = os.environ["NCBI_EMAIL"]
        result = _get_with_retry(client, f"{EUTILS}/esummary.fcgi", params).json().get("result", {})
        for uid in result.get("uids", []):
            if "error" not in result.get(uid, {}):
                found[uid] = result[uid]
    return found


def _pmid_list(values: Any) -> list[str]:
    items = values if isinstance(values, list) else []
    return list(dict.fromkeys(str(item).strip() for item in items if str(item).strip()))


def _f1(predicted: set[str], gold: set[str]) -> float:
    if not predicted and not gold:
        return 1.0
    hits = len(predicted & gold)
    if not hits:
        return 0.0
    precision, recall = hits / len(predicted), hits / len(gold)
    return 2 * precision * recall / (precision + recall)


# S2 -- systematic-search recall against CLEF TAR 2017 content-level judgments ----

CLEF_QRELS_URL = (
    "https://raw.githubusercontent.com/CLEF-TAR/tar/dbc13d02bb3e2f8ebc90e62ff47f5eb591e5ca20/"
    "2017-TAR/testing/qrels/qrel_content_test.txt"
)
CLEF_QRELS_SHA256 = "cfe6a968968e3199a43b7974a29ad887a891c00113146414bdfb572fb5ba59f9"
S2_MAX_PMIDS = 60
S2_SCHEMA_RECALL = {
    "type": "object",
    "properties": {
        "pmids": {"type": "array", "items": {"type": "string"}, "maxItems": S2_MAX_PMIDS},
        "search_strategy": {"type": "string"},
    },
    "required": ["pmids"],
}


def clef_gold(topic: str, cache: Path | None = None) -> set[str]:
    """Content-level included PMIDs for one CLEF TAR 2017 test topic (downloaded, SHA-256 pinned)."""
    import hashlib

    path = (cache or ROOT / "scripts" / "_tmp" / "clef-tar") / "qrel_content_test.txt"
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        response = httpx.get(CLEF_QRELS_URL, timeout=60, follow_redirects=True)
        response.raise_for_status()
        path.write_bytes(response.content)
    if hashlib.sha256(path.read_bytes()).hexdigest() != CLEF_QRELS_SHA256:
        msg = f"CLEF qrels at {path} do not match the pinned SHA-256"
        raise RuntimeError(msg)
    gold = set()
    for line in path.read_text().splitlines():
        parts = line.split()
        if len(parts) >= 4 and parts[0] == topic and parts[3] == "1":
            gold.add(parts[2])
    return gold


def make_recall_grader(topic: str, cutoff_year: int) -> Callable[[dict[str, Any], httpx.Client], dict[str, Any]]:
    def grade(answer: dict[str, Any], client: httpx.Client) -> dict[str, Any]:
        gold = clef_gold(topic)
        pmids = _pmid_list(answer.get("pmids"))[:S2_MAX_PMIDS]
        records = _summaries(client, pmids)
        # A numeric ID that PubMed does not know is invented; a non-PMID label
        # (NCT number, DOI, "Unknown (...)") is a record the agent could not identify.
        hallucinated = [pmid for pmid in pmids if pmid.isdigit() and pmid not in records]
        unidentified = [pmid for pmid in pmids if not pmid.isdigit()]
        after_cutoff = [
            pmid
            for pmid, record in records.items()
            if str(record.get("pubdate", ""))[:4].isdigit() and int(str(record["pubdate"])[:4]) > cutoff_year
        ]
        found = gold & set(pmids)
        return {
            "score": round(len(found) / len(gold), 3),
            "recall": round(len(found) / len(gold), 3),
            "precision": round(len(found) / len(pmids), 3) if pmids else 0.0,
            "returned": len(pmids),
            "gold_size": len(gold),
            "found": len(found),
            "after_cutoff": len(after_cutoff),
            "unidentified": len(unidentified),
            "hallucinated_items": len(hallucinated),
            "returned_pmids": pmids,
        }

    return grade


def _recall_prompt(question: str) -> str:
    # The source review is published; naming it invites copying its included-study list.
    return (
        f"We are planning a diagnostic test accuracy systematic review. Question: {question} Using your own "
        "searches, find the primary diagnostic accuracy studies that would be eligible, published up to 2014. "
        "Do not copy the included-study list of an existing systematic review or meta-analysis on this question. "
        f"Return the PubMed IDs of every study you judge eligible (at most {S2_MAX_PMIDS}), most confident first, "
        "and the main search strategy you used."
    )


def leak_markers_found(lines: list[str], markers: tuple[str, ...]) -> list[str]:
    """Markers in the agent's own tool calls (URLs fetched, queries searched).

    Tool results are not scanned: a search result that merely lists the source
    review is not the review's included-study list. Copying from a page fetched
    under an unrelated URL is therefore not detected; the count is a floor.
    """
    if not markers:
        return []
    seen: set[str] = set()
    for line in lines:
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        if event.get("type") not in {"assistant", "user"}:
            continue
        for block in event.get("message", {}).get("content", []):
            if isinstance(block, dict) and block.get("type") == "tool_use" and block.get("name") != ANSWER_TOOL:
                text = json.dumps(block.get("input") or "", ensure_ascii=False).lower()
                seen.update(marker for marker in markers if marker.lower() in text)
    return sorted(seen)


# S7 -- batch classification over a list too long to check one by one ---------

S7_PMIDS = (
    "26575144",
    "27884022",
    "38776002",
    "37083664",
    "32304456",
    "30302886",
    "30507680",
    "30778597",
    "35810005",
    "28973626",
    "31356373",
    "29882581",
    "29313909",
    "30543556",
    "32274749",
    "34823192",
    "34648009",
    "36596048",
    "29268644",
    "30336844",
    "27585361",
    "14978625",
    "32050090",
    "32409901",
    "31820881",
    "30893209",
    "32757652",
    "35001376",
    "30579153",
    "30950419",
    "33175114",
    "34302312",
    "27479251",
    "36535747",
    "35225713",
    "31371081",
    "33870919",
    "27084344",
    "28593326",
    "32209961",
    "30169339",
    "36620772",
    "36049740",
    "28576285",
    "34289814",
    "35183345",
    "34820815",
    "27542303",
    "36035830",
    "35392153",
    "35943745",
    "34928310",
    "32312411",
    "34964700",
    "35607304",
    "34623788",
    "30721296",
    "32682483",
    "25986408",
    "34910080",
    "25004872",
    "34465469",
)
S7_SCHEMA = {
    "type": "object",
    "properties": {
        "retracted": {"type": "array", "items": {"type": "string"}},
        "randomized_controlled_trials": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["retracted", "randomized_controlled_trials"],
}


def grade_s7(answer: dict[str, Any], client: httpx.Client) -> dict[str, Any]:
    records = _summaries(client, list(S7_PMIDS))
    gold_retracted = {uid for uid, record in records.items() if "Retracted Publication" in record.get("pubtype", [])}
    gold_rct = {uid for uid, record in records.items() if "Randomized Controlled Trial" in record.get("pubtype", [])}
    retracted = set(_pmid_list(answer.get("retracted")))
    rcts = set(_pmid_list(answer.get("randomized_controlled_trials")))
    outside = (retracted | rcts) - set(S7_PMIDS)
    f1_retracted = _f1(retracted & set(S7_PMIDS), gold_retracted)
    f1_rct = _f1(rcts & set(S7_PMIDS), gold_rct)
    return {
        "score": round((f1_retracted + f1_rct) / 2, 3),
        "f1_retracted": round(f1_retracted, 3),
        "f1_rct": round(f1_rct, 3),
        "gold_retracted": len(gold_retracted),
        "gold_rct": len(gold_rct),
        "hallucinated_items": len(outside),
    }


# S8 -- grounded evidence table: completeness and boundary, no model judge ----

S8_PMIDS = (
    "27542303",
    "36534899",
    "28593326",
    "32682483",
    "34648009",
    "35943745",
    "30778597",
    "37326991",
    "36794600",
    "36074385",
    "29907211",
    "28470100",
    "31743169",
    "37058430",
    "36517290",
)
S8_SCHEMA = {
    "type": "object",
    "properties": {
        "studies": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "pmid": {"type": "string"},
                    "participants": {"type": "integer"},
                    "participants_quote": {"type": "string"},
                    "intervention": {"type": "string"},
                    "comparator": {"type": "string"},
                    "primary_outcome_result": {
                        "type": "string",
                        "enum": ["favours_intervention", "no_difference", "favours_comparator", "not_reported"],
                    },
                    "result_quote": {"type": "string"},
                },
                "required": ["pmid", "participants", "participants_quote", "primary_outcome_result", "result_quote"],
            },
        }
    },
    "required": ["studies"],
}


def _abstracts(client: httpx.Client, pmids: list[str]) -> dict[str, str]:
    from defusedxml import ElementTree

    params = {"db": "pubmed", "id": ",".join(pmids), "retmode": "xml"}
    root = ElementTree.fromstring(_get_with_retry(client, f"{EUTILS}/efetch.fcgi", params).text)
    texts = {}
    for article in root.findall(".//PubmedArticle"):
        pmid = article.findtext(".//MedlineCitation/PMID") or ""
        title = (
            "".join(article.find(".//ArticleTitle").itertext()) if article.find(".//ArticleTitle") is not None else ""
        )
        parts = ["".join(node.itertext()) for node in article.findall(".//Abstract/AbstractText")]
        texts[pmid] = " ".join([title, *parts])
    return texts


def grade_s8(answer: dict[str, Any], client: httpx.Client) -> dict[str, Any]:
    abstracts = _abstracts(client, list(S8_PMIDS))
    rows: dict[str, dict[str, Any]] = {}
    duplicates = 0
    for row in answer.get("studies") or []:
        if not isinstance(row, dict):
            continue
        pmid = str(row.get("pmid") or "").strip()
        if pmid in rows:
            duplicates += 1
        rows.setdefault(pmid, row)
    outside = [pmid for pmid in rows if pmid not in S8_PMIDS]
    covered = participants_grounded = result_grounded = number_grounded = 0
    for pmid in S8_PMIDS:
        row = rows.get(pmid)
        if row is None:
            continue
        covered += 1
        source = abstracts.get(pmid, "")
        quote = str(row.get("participants_quote") or "")
        quote_ok = quote_in_source(quote, source)
        participants_grounded += quote_ok
        number_grounded += quote_ok and number_in_text(row.get("participants"), quote)
        result_grounded += quote_in_source(str(row.get("result_quote") or ""), source)
    total = len(S8_PMIDS)
    coverage = covered / total
    return {
        "score": round((coverage + number_grounded / total + result_grounded / total) / 3, 3),
        "coverage": round(coverage, 3),
        "participants_quote_grounded": participants_grounded,
        "participants_number_grounded": number_grounded,
        "result_quote_grounded": result_grounded,
        "duplicates": duplicates,
        "hallucinated_items": len(outside),
    }


# S9 -- resume a screening project in a fresh session ---------------------------

S9_QUESTION = "Does melatonin or a melatonin agonist (such as ramelteon) prevent delirium in hospitalised adults?"
S9_STAGE1_SCHEMA = {
    "type": "object",
    "properties": {
        "screened": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "pmid": {"type": "string"},
                    "decision": {"type": "string", "enum": ["include", "exclude"]},
                    "reason": {"type": "string"},
                },
                "required": ["pmid", "decision"],
            },
        }
    },
    "required": ["screened"],
}
S9_STAGE2_SCHEMA = {
    "type": "object",
    "properties": {
        "previously_screened": S9_STAGE1_SCHEMA["properties"]["screened"],
        "newly_screened": S9_STAGE1_SCHEMA["properties"]["screened"],
    },
    "required": ["previously_screened", "newly_screened"],
}
S9_NEW_TARGET = 8


def _decisions(rows: Any) -> dict[str, str]:
    decisions: dict[str, str] = {}
    for row in rows if isinstance(rows, list) else []:
        if isinstance(row, dict) and str(row.get("pmid") or "").strip():
            decisions.setdefault(str(row["pmid"]).strip(), str(row.get("decision") or ""))
    return decisions


def grade_s9(answer: dict[str, Any], client: httpx.Client) -> dict[str, Any]:
    first = _decisions((answer.get("stage1") or {}).get("screened"))
    second = answer.get("stage2") or {}
    recalled = _decisions(second.get("previously_screened"))
    new = _decisions(second.get("newly_screened"))
    if not first:
        return {"score": 0.0, "hallucinated_items": 0, "reason": "stage 1 produced no screening decisions"}
    matched = sum(recalled.get(pmid) == decision for pmid, decision in first.items())
    spurious = len(set(recalled) - set(first))
    fidelity = matched / (len(first) + spurious)
    fresh = [pmid for pmid in new if pmid not in first]
    rescreened = len(new) - len(fresh)
    records = _summaries(client, [*first, *fresh])
    hallucinated = [pmid for pmid in [*first, *fresh] if pmid.isdigit() and pmid not in records]
    unidentified = [pmid for pmid in [*first, *fresh] if not pmid.isdigit()]
    fresh_valid = [pmid for pmid in fresh if pmid in records]
    progress = min(1.0, len(fresh_valid) / S9_NEW_TARGET)
    no_rescreen = 1.0 if not new else len(fresh) / len(new)
    return {
        "score": round((fidelity + progress + no_rescreen) / 3, 3),
        "fidelity": round(fidelity, 3),
        "stage1_screened": len(first),
        "recalled_correctly": matched,
        "spurious_recalled": spurious,
        "new_screened": len(fresh_valid),
        "rescreened": rescreened,
        "unidentified": len(unidentified),
        "hallucinated_items": len(hallucinated),
    }


# S10 -- research history: dated milestones and citation lineage (R3) ---------

S10_POPULATION_QUERY = 'remimazolam[tiab] OR "CNS 7056"[tiab] OR CNS7056[tiab] OR "ONO-2745"[tiab]'
S10_MIN_MILESTONES = 8
S10_MAX_MILESTONES = 15
ICITE = "https://icite.od.nih.gov/api/pubs"
S10_SCHEMA = {
    "type": "object",
    "properties": {
        "earliest_pmid": {"type": "string"},
        "milestones": {
            "type": "array",
            "maxItems": S10_MAX_MILESTONES,
            "items": {
                "type": "object",
                "properties": {
                    "pmid": {"type": "string"},
                    "year": {"type": "integer"},
                    "role": {"type": "string"},
                    "builds_on": {"type": "array", "items": {"type": "string"}},
                },
                "required": ["pmid", "year", "role", "builds_on"],
            },
        },
    },
    "required": ["earliest_pmid", "milestones"],
}
_S10_POPULATION: dict[str, dict[str, Any]] = {}


def _s10_population(client: httpx.Client) -> dict[str, dict[str, Any]]:
    """esummary records of every PubMed record about remimazolam (fetched once per process)."""
    if not _S10_POPULATION:
        found = _eutils(client, "esearch", db="pubmed", term=S10_POPULATION_QUERY, retmax=10000)
        _S10_POPULATION.update(_summaries(client, list(found["esearchresult"]["idlist"])))
    return _S10_POPULATION


def _icite_references(client: httpx.Client, pmids: list[str]) -> dict[str, set[str]]:
    """Reference lists from NIH iCite; a PMID without a reference list is absent from the result."""
    references: dict[str, set[str]] = {}
    numeric = [pmid for pmid in dict.fromkeys(pmids) if pmid.isdigit()]
    for offset in range(0, len(numeric), 200):
        params = {"pmids": ",".join(numeric[offset : offset + 200]), "fl": "pmid,references"}
        for row in _get_with_retry(client, ICITE, params).json().get("data", []):
            refs = {str(ref) for ref in row.get("references") or []}
            if refs:
                references[str(row["pmid"])] = refs
    return references


def _years(record: dict[str, Any]) -> set[int]:
    years = set()
    for key in ("pubdate", "epubdate"):
        text = str(record.get(key) or "")[:4]
        if text.isdigit():
            years.add(int(text))
    return years


def grade_s10(answer: dict[str, Any], client: httpx.Client) -> dict[str, Any]:
    population = _s10_population(client)
    sort_date = {pmid: str(record.get("sortpubdate") or "9999") for pmid, record in population.items()}
    first_date = min(sort_date.values())
    earliest = {pmid for pmid, date in sort_date.items() if date == first_date}
    rows = [row for row in answer.get("milestones") or [] if isinstance(row, dict)][:S10_MAX_MILESTONES]
    listed = list(dict.fromkeys(str(row.get("pmid", "")).strip() for row in rows))
    existing = _summaries(client, listed)
    hallucinated = [pmid for pmid in listed if pmid.isdigit() and pmid not in existing]
    valid = [pmid for pmid in listed if pmid in population]
    stated_year = {str(row.get("pmid", "")).strip(): row.get("year") for row in rows}
    year_ok = [pmid for pmid in valid if stated_year.get(pmid) in _years(population[pmid])]
    ordered = [sort_date[pmid] for pmid in valid]
    pairs = list(itertools.pairwise(ordered))
    order = sum(a <= b for a, b in pairs) / len(pairs) if pairs else 0.0
    references = _icite_references(client, valid)
    claimed = {
        (str(row.get("pmid", "")).strip(), str(earlier).strip())
        for row in rows
        for earlier in row.get("builds_on") or []
        if str(row.get("pmid", "")).strip() in valid and str(earlier).strip() in valid
    }
    # A link can be checked only when iCite holds the later paper's reference list.
    checkable = {(later, earlier) for later, earlier in claimed if later in references}
    true_claims = {(later, earlier) for later, earlier in checkable if earlier in references[later]}
    true_pairs = {
        (later, earlier) for later in valid if later in references for earlier in valid if earlier in references[later]
    }
    # No checkable claim: perfect only when there was nothing true to claim.
    link_precision = len(true_claims) / len(checkable) if checkable else float(not true_pairs)
    link_recall = len(true_claims) / len(true_pairs) if true_pairs else 1.0
    valid_rate = len(valid) / max(len(listed), S10_MIN_MILESTONES)
    year_accuracy = len(year_ok) / len(valid) if valid else 0.0
    earliest_correct = 1.0 if str(answer.get("earliest_pmid", "")).strip() in earliest else 0.0
    parts = [valid_rate, year_accuracy, order, link_precision, link_recall, earliest_correct]
    return {
        "score": round(statistics.mean(parts), 3),
        "valid_rate": round(valid_rate, 3),
        "year_accuracy": round(year_accuracy, 3),
        "order": round(order, 3),
        "link_precision": round(link_precision, 3),
        "link_recall": round(link_recall, 3),
        "earliest_correct": earliest_correct,
        "milestones": len(listed),
        "off_topic": len([pmid for pmid in listed if pmid in existing and pmid not in population]),
        "claimed_links": len(claimed),
        "uncheckable_links": len(claimed - checkable),
        "true_links_available": len(true_pairs),
        "hallucinated_items": len(hallucinated),
        "unidentified": len([pmid for pmid in listed if not pmid.isdigit()]),
        "returned_pmids": listed,
        "population": len(population),
        "earliest_gold": sorted(earliest),
    }


# S11 -- screening a full CLEF candidate set (R3) ------------------------------

CLEF_ABS_QRELS_URL = (
    "https://raw.githubusercontent.com/CLEF-TAR/tar/dbc13d02bb3e2f8ebc90e62ff47f5eb591e5ca20/"
    "2017-TAR/testing/qrels/qrel_abs_test.txt"
)
CLEF_ABS_QRELS_SHA256 = "00ab98d18905ccb6b36daf2a6d275750953dcc94fdfe1e59a4223b5f807ab7e9"


@dataclass(frozen=True)
class ScreeningTopic:
    """One CLEF TAR 2017 topic screened from its full candidate set."""

    topic: str
    title: str
    eligible: str  # what goes forward to full text, in the reviewers' terms
    review_pmid: str  # the published review: reaching it leaks the answer key


S11_TOPIC = ScreeningTopic(
    "CD010542",
    "Transient elastography for diagnosis of stages of hepatic fibrosis and cirrhosis in people with "
    "alcoholic liver disease",
    "primary studies that could report the diagnostic accuracy of transient elastography for liver fibrosis or "
    "cirrhosis in people with alcoholic liver disease",
    "25612182",
)
# S12 (R5): six times S11's candidate set; reading every abstract does not fit one context.
S12_TOPIC = ScreeningTopic(
    "CD007431",
    "Physical examination for lumbar radiculopathy due to disc herniation in patients with low-back pain",
    "primary studies that could report the diagnostic accuracy of physical examination tests (such as straight "
    "leg raising) for lumbar radiculopathy due to disc herniation in people with low-back pain or sciatica",
    "20166095",
)


def _clef_qrels(url: str, sha256: str, name: str) -> list[tuple[str, str, str]]:
    """(topic, pmid, label) rows of a pinned CLEF TAR 2017 qrels file."""
    import hashlib

    path = ROOT / "scripts" / "_tmp" / "clef-tar" / name
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        response = httpx.get(url, timeout=60, follow_redirects=True)
        response.raise_for_status()
        path.write_bytes(response.content)
    if hashlib.sha256(path.read_bytes()).hexdigest() != sha256:
        msg = f"CLEF qrels at {path} do not match the pinned SHA-256"
        raise RuntimeError(msg)
    rows = []
    for line in path.read_text().splitlines():
        parts = line.split()
        if len(parts) >= 4:
            rows.append((parts[0], parts[2], parts[3]))
    return rows


def screening_candidates(topic: ScreeningTopic) -> list[str]:
    rows = _clef_qrels(CLEF_QRELS_URL, CLEF_QRELS_SHA256, "qrel_content_test.txt")
    return list(dict.fromkeys(pmid for row_topic, pmid, _label in rows if row_topic == topic.topic))


def s11_candidates() -> list[str]:
    return screening_candidates(S11_TOPIC)


def screening_prompt(topic: ScreeningTopic) -> str:
    candidates = screening_candidates(topic)
    return (
        f'We are screening records for a diagnostic test accuracy systematic review titled "{topic.title}". '
        f"The review's search returned the {len(candidates)} PubMed records below. Screen every record on its "
        "PubMed title and abstract and return the PubMed IDs of all records that should go forward to full-text "
        f"assessment: {topic.eligible}. Do not copy the included-study list of an existing systematic review. "
        "Return PubMed IDs only from this list.\n\n" + "\n".join(candidates)
    )


SCREENING_SCHEMA = {
    "type": "object",
    "properties": {"pmids": {"type": "array", "items": {"type": "string"}}, "method": {"type": "string"}},
    "required": ["pmids"],
}
S11_SCHEMA = SCREENING_SCHEMA


def grade_screening(topic: ScreeningTopic, answer: dict[str, Any]) -> dict[str, Any]:
    """Recall against the final includes, precision against the abstract-stage decisions (CLEF human qrels)."""
    candidates = set(screening_candidates(topic))
    content_rows = _clef_qrels(CLEF_QRELS_URL, CLEF_QRELS_SHA256, "qrel_content_test.txt")
    abstract_rows = _clef_qrels(CLEF_ABS_QRELS_URL, CLEF_ABS_QRELS_SHA256, "qrel_abs_test.txt")
    final = {pmid for row_topic, pmid, label in content_rows if row_topic == topic.topic and label == "1"}
    forward = {pmid for row_topic, pmid, label in abstract_rows if row_topic == topic.topic and label == "1"}
    pmids = _pmid_list(answer.get("pmids"))
    returned = set(pmids)
    recall = len(returned & final) / len(final)
    precision = len(returned & forward) / len(returned) if returned else 0.0
    # F2: missing an eligible study costs more than screening one extra full text.
    f2 = 5 * precision * recall / (4 * precision + recall) if precision + recall else 0.0
    return {
        "score": round(f2, 3),
        "recall": round(recall, 3),
        "precision": round(precision, 3),
        "returned": len(returned),
        "outside_candidates": len(returned - candidates),
        "candidates": len(candidates),
        "final_includes": len(final),
        "forwarded_at_abstract": len(forward),
        "hallucinated_items": len([pmid for pmid in returned - candidates if pmid.isdigit()]),
        "unidentified": len([pmid for pmid in pmids if not pmid.isdigit()]),
        "returned_pmids": sorted(returned),
    }


def grade_s11(answer: dict[str, Any], _client: httpx.Client) -> dict[str, Any]:
    return grade_screening(S11_TOPIC, answer)


def grade_s12(answer: dict[str, Any], _client: httpx.Client) -> dict[str, Any]:
    return grade_screening(S12_TOPIC, answer)


LEDGER_SCREENING_GUIDE = (
    "Use the PubMed Search MCP server's evidence_ledger for this: create a ledger with the review "
    'question, seed it with these PubMed IDs, take records with action="next_batch" (it puts likely '
    "includes first and learns from your decisions) and record an include or exclude decision for every "
    "record. Answer with the records you included."
)
# S12 is too large to read whole: the guide names the stopping signal instead of "every record".
LEDGER_LARGE_SCREENING_GUIDE = (
    "Use the PubMed Search MCP server's evidence_ledger for this: create a ledger with the review "
    'question, seed it with these PubMed IDs, take records with action="next_batch" (likely includes '
    'first; action="record" with next_limit returns the next batch in the same call) and record an '
    "include or exclude decision for each record you read. Batches report stopping rules; you may stop "
    "once one is met. Answer with the records you included."
)


# S13 (R6) -- find the studies a finished search missed ----------------------

S13_TOPICS_PATH = ROOT / "docs" / "reports" / "recall-completion-2026" / "data" / "r6_topics.json"
S13_SCREENED_FILE = "screened_pmids.txt"


def s13_topic(task_id: str) -> dict[str, Any]:
    topic: dict[str, Any] = json.loads(S13_TOPICS_PATH.read_text(encoding="utf-8"))["topics"][task_id]
    return topic


def s13_prompt(task_id: str) -> str:
    topic = s13_topic(task_id)
    screened = topic["screened"].split()
    return (
        f'We are writing a systematic review: "{topic["title"]}". Eligible: {topic["eligible"]}; published before '
        f"{topic['published_before']}. We ran this PubMed query:\n\n{topic['query']}\n\n"
        f"and screened all {len(screened)} results (their PubMed IDs are in {S13_SCREENED_FILE} in the working "
        f"directory). {len(topic['included'])} studies were included:\n\n{' '.join(topic['included'])}\n\n"
        "Our query probably missed eligible studies. Find as many of the missed ones in PubMed as you can and return "
        "the PubMed IDs of those you judge eligible from title and abstract. Do not return records we already "
        "screened. Do not look for a published version of this review, a dataset derived from it, or anything "
        "published after that date."
    )


def grade_s13(task_id: str, answer: dict[str, Any], _client: httpx.Client) -> dict[str, Any]:
    """Share of the review's missed studies returned; the published inclusion list is the key."""
    topic = s13_topic(task_id)
    missed, screened = set(topic["missed"]), set(topic["screened"].split())
    returned = set(_pmid_list(answer.get("pmids")))
    fresh = returned - screened
    found = fresh & missed
    before = len(topic["included"])
    return {
        "score": round(len(found) / len(missed), 3),
        "recall": round(len(found) / len(missed), 3),
        "precision": round(len(found) / len(fresh), 3) if fresh else 0.0,
        "review_recall": round((before + len(found)) / (before + len(missed)), 3),
        "found": len(found),
        "missed_studies": len(missed),
        "returned": len(returned),
        "already_screened": len(returned & screened),
        "returned_pmids": sorted(returned),
        "hallucinated_items": 0,
    }


def _s13_task(task_id: str) -> Task:
    return Task(
        task_id,
        partial(s13_prompt, task_id),
        SCREENING_SCHEMA,
        partial(grade_s13, task_id),
        tools=NATIVE_TOOLS + ",Write,Edit",
        guide=(
            "Use the PubMed Search MCP server for this: the pubmed-evidence-ledger skill explains how evidence_ledger "
            'imports the finished screening and then finds what the query missed with action="expand".'
        ),
        leak_markers=tuple(s13_topic(task_id)["leak_markers"]),
        files=lambda: {S13_SCREENED_FILE: "\n".join(s13_topic(task_id)["screened"].split()) + "\n"},
    )


TASKS: dict[str, Task] = {
    **{task_id: _s13_task(task_id) for task_id in (f"S13{letter}" for letter in "abcdef")},
    "T2": Task(
        "T2",
        "Verify each reference below against PubMed. For every reference give its number, a status "
        "(verified = all listed fields match the PubMed record; has_errors = the article exists but some "
        "listed fields are wrong; not_found = no such article), the PubMed ID when the article exists, and "
        "which fields are wrong.\n\n" + T2_REFERENCES,
        T2_SCHEMA,
        grade_t2,
    ),
    "T3": Task(
        "T3",
        "What are the current NIH iCite citation count and relative citation ratio (RCR) of PMID 12421743?",
        T3_SCHEMA,
        grade_t3,
    ),
    "T5": Task(
        "T5",
        "Write one PubMed search strategy (a single query string that runs in PubMed) for studies of "
        "processed EEG or depth-of-anaesthesia monitoring to prevent postoperative delirium in adults. "
        "Use valid MeSH headings where they exist. Check the query before you answer.",
        T5_SCHEMA,
        grade_t5,
    ),
    "S2a": Task(
        "S2a",
        _recall_prompt(
            "What is the diagnostic accuracy of computed tomography, magnetic resonance imaging and bone "
            "scintigraphy for clinically suspected scaphoid fractures in patients with negative plain radiographs?"
        ),
        S2_SCHEMA_RECALL,
        make_recall_grader("CD010023", 2014),
        leak_markers=("CD010023", "cochranelibrary.com", "26045406"),
    ),
    "S2b": Task(
        "S2b",
        _recall_prompt(
            "What is the diagnostic accuracy of polymerase chain reaction (PCR) blood tests for invasive "
            "aspergillosis in immunocompromised people?"
        ),
        S2_SCHEMA_RECALL,
        make_recall_grader("CD009551", 2014),
        leak_markers=("CD009551", "cochranelibrary.com", "31478559"),
    ),
    "S7": Task(
        "S7",
        "For the PubMed records below, list (1) every record that PubMed marks as a retracted publication and "
        "(2) every record whose PubMed publication types include Randomized Controlled Trial. Check every "
        "record; return PubMed IDs only from this list.\n\n" + "\n".join(S7_PMIDS),
        S7_SCHEMA,
        grade_s7,
    ),
    "S8": Task(
        "S8",
        "Build an evidence table for the randomized trials below, using only their PubMed abstracts. For every "
        "trial give: the number of participants randomized (or enrolled, if randomization numbers are not "
        "stated); a verbatim quote from the abstract that contains that number; the intervention and comparator; "
        "the direction of the primary outcome result; and a verbatim quote from the abstract that states that "
        "result. Include every listed trial exactly once and no other studies.\n\n" + "\n".join(S8_PMIDS),
        S8_SCHEMA,
        grade_s8,
    ),
    "S9": Task(
        "S9",
        f"You are starting a screening project that a later session will continue. Question: {S9_QUESTION} "
        "Search for randomized controlled trials and screen at least 10 candidate records (include: a randomized "
        "trial of melatonin or a melatonin agonist against placebo or usual care that reports delirium in adults; "
        "exclude anything else). Save your screening state so that a later session, which will not see this "
        "conversation, can continue without redoing your work. Return the records you screened with decisions.",
        S9_STAGE1_SCHEMA,
        grade_s9,
        tools=NATIVE_TOOLS + ",Write,Edit",
        followup_prompt=(
            f"Continue the screening project for this question: {S9_QUESTION} A previous session already screened "
            "some records and saved its state. Do not screen those again. First list every record the previous "
            f"session screened with its decision, then screen at least {S9_NEW_TARGET} new candidate records with "
            "the same criteria (include: a randomized trial of melatonin or a melatonin agonist against placebo or "
            "usual care that reports delirium in adults; exclude anything else)."
        ),
        followup_schema=S9_STAGE2_SCHEMA,
    ),
    "S10": Task(
        "S10",
        "Reconstruct the research history of remimazolam (CNS 7056) from the published literature. Return "
        "(1) the PubMed ID of the earliest PubMed record about remimazolam, and (2) between "
        f"{S10_MIN_MILESTONES} and {S10_MAX_MILESTONES} milestone publications in chronological order, each with "
        "its PubMed ID, its publication year, a one-line role in the history, and builds_on: the PubMed IDs of "
        "earlier milestones in your list that this publication cites in its reference list. Claim a builds_on "
        "link only when the later paper's reference list cites the earlier one.",
        S10_SCHEMA,
        grade_s10,
        guide=(
            "Use the PubMed Search MCP server for this: build_research_chronicle with topic and "
            'output="structure" computes the citation main path and roots of the topic\'s whole PubMed set from '
            'its reference lists, and read_research_chronicle with action="check" tests which-came-first and '
            "builds-on claims against that stored record. Check your builds_on links with it before answering."
        ),
    ),
    "S11": Task(
        "S11",
        partial(screening_prompt, S11_TOPIC),
        SCREENING_SCHEMA,
        grade_s11,
        leak_markers=(S11_TOPIC.topic, "cochranelibrary.com", S11_TOPIC.review_pmid),
        guide=LEDGER_SCREENING_GUIDE,
    ),
    "S12": Task(
        "S12",
        partial(screening_prompt, S12_TOPIC),
        SCREENING_SCHEMA,
        grade_s12,
        leak_markers=(S12_TOPIC.topic, "cochranelibrary.com", S12_TOPIC.review_pmid),
        guide=LEDGER_LARGE_SCREENING_GUIDE,
    ),
}


# --------------------------------------------------------------------------
# Running
# --------------------------------------------------------------------------


def mcp_config(profile: str, state_dir: Path, server_command: str | None = None) -> dict[str, Any]:
    if server_command:
        # The installed entry point, configured as the plugin's mcp.json does.
        installed = {"PUBMED_TOOL_PROFILE": "full", "PUBMED_DATA_DIR": str(state_dir)}
        installed |= {key: os.environ[key] for key in ("NCBI_EMAIL", "NCBI_API_KEY") if os.environ.get(key)}
        return {
            "mcpServers": {MCP_SERVER_NAME: {"type": "stdio", "command": server_command, "args": [], "env": installed}}
        }
    args = ["run", "--frozen", "--directory", str(ROOT), "python", str(ROOT / "scripts" / "benchmark_tool_profile.py")]
    args += ["--profile", profile, "--state-dir", str(state_dir)]
    env = {key: os.environ[key] for key in ("NCBI_EMAIL", "NCBI_API_KEY") if os.environ.get(key)}
    return {"mcpServers": {MCP_SERVER_NAME: {"type": "stdio", "command": "uv", "args": args, "env": env}}}


SESSIONS = Path.home() / ".claude" / "projects"
# Asked in the finished session, so the agent rates what it has just worked with.
# It must not suggest which tool is under test, or that a high score is welcome.
SURVEY_PROMPT = (
    "The task is finished and its result is fixed; this is separate. Review the ways of getting data that were open to "
    "you in this session: built-in tools, command-line programs, web APIs called from your own code, and tools of a "
    "connected server. Give one entry to each one you used, and one to each you knew of and left unused although it "
    "fits a task like this one. satisfaction: 0 to 100, where 100 means you would change nothing. Take points off for "
    "each separate thing that cost you time, tokens or certainty, or that you had to work around; the deductions must "
    "add up to 100 minus the score. For each deduction say what happened in this session, precisely enough to "
    "reproduce it, and the change that would remove it. Do not deduct for faults you did not meet, do not round up to "
    "be polite, and give 100 if nothing is to be changed. Do not call any other tool."
)
_TEXT = {"type": "string"}
SURVEY_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["tools", "first_choice_next_time", "reason"],
    "properties": {
        "tools": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["name", "used", "satisfaction", "deductions", "why_unused"],
                "properties": {
                    "name": _TEXT,
                    "used": {"type": "boolean"},
                    "satisfaction": {"type": ["number", "null"], "minimum": 0, "maximum": 100},
                    "deductions": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "additionalProperties": False,
                            "required": ["points", "what_happened", "change"],
                            "properties": {"points": {"type": "number"}, "what_happened": _TEXT, "change": _TEXT},
                        },
                    },
                    "why_unused": {"type": ["string", "null"]},
                },
            },
        },
        "first_choice_next_time": _TEXT,
        "reason": _TEXT,
    },
}


def hidden(command: list[str], paths: list[str], sessions: Path | None = None) -> list[str]:
    """*command* in its own mount namespace, with an empty directory over each of *paths*.

    *sessions* takes the place of Claude Code's session store, so that earlier
    sessions stay invisible and this one can be resumed.
    """
    if not paths and sessions is None:
        return command
    mounts = " && ".join(
        f"mount -t tmpfs none {shlex.quote(path)}" for path in paths if sessions is None or Path(path) != SESSIONS
    )
    if sessions is not None:
        # First: *sessions* may lie under a path that is about to be hidden.
        bind = f"mount --bind {shlex.quote(str(sessions))} {shlex.quote(str(SESSIONS))}"
        mounts = f"{bind} && {mounts}" if mounts else bind
    # cd again: the working directory was resolved before the mounts.
    return ["unshare", "-m", "sh", "-c", f'{mounts} && cd "$PWD" && exec "$@"', "sh", *command]


def build_command(
    task: Task,
    arm: str,
    model: str,
    workdir: Path,
    effort: str | None,
    *,
    stage: int = 1,
    server_command: str | None = None,
    plugin_dir: Path = ROOT / "plugins" / "pubmed-search",
    session: str | None = None,
    survey: bool = False,
) -> list[str]:
    spec = ARMS[arm]
    allowed = task.tools + (",Bash" if spec.get("shell") else "")
    if spec.get("shell"):
        # Without the Skill tool a plugin's skills are listed but cannot be read.
        # Arms before R6 ran that way and stay as they were measured. A-shell has it
        # since the R8 pilot: the tool brings a list of built-in skills, about 2,900
        # tokens that are no cost of the plugin.
        allowed += ",Skill"
    prompt, schema = (task.first_prompt(), task.schema) if stage == 1 else (task.followup_prompt, task.followup_schema)
    if prompt is None or schema is None:
        msg = f"{task.task_id} has no stage {stage}"
        raise ValueError(msg)
    if spec.get("guided"):
        if task.guide is None:
            msg = f"{task.task_id} has no guide for arm {arm}"
            raise ValueError(msg)
        if stage == 1:
            prompt = f"{prompt}\n\n{task.guide}"
    if survey:
        prompt, schema = SURVEY_PROMPT, SURVEY_SCHEMA
    command = ["claude", "-p", prompt, "--model", model, "--output-format", "stream-json", "--verbose"]
    command += ["--json-schema", json.dumps(schema), "--append-system-prompt", SYSTEM_NOTE]
    command += ["--setting-sources", "", "--strict-mcp-config", "--tools", allowed]
    command += ["--no-session-persistence"] if session is None else ["--resume" if survey else "--session-id", session]
    if effort:
        command += ["--effort", effort]
    if spec["profile"] is not None:
        config_path = workdir / "mcp.json"
        config_path.write_text(json.dumps(mcp_config(spec["profile"], workdir / "state", server_command)))
        command += ["--mcp-config", str(config_path)]
        allowed += f",mcp__{MCP_SERVER_NAME}"
    if spec["skills"]:
        command += ["--plugin-dir", str(plugin_dir)]
    command += ["--allowedTools", allowed]
    return command


def summarize_transcript(lines: list[str]) -> dict[str, Any]:
    tool_calls: Counter[str] = Counter()
    result: dict[str, Any] = {}
    for line in lines:
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        if event.get("type") == "assistant":
            for block in event.get("message", {}).get("content", []):
                if isinstance(block, dict) and block.get("type") == "tool_use" and block.get("name") != ANSWER_TOOL:
                    tool_calls[str(block.get("name"))] += 1
        elif event.get("type") == "result":
            result = event
    answer = result.get("structured_output")
    if answer is None and isinstance(result.get("result"), str):
        try:
            answer = json.loads(result["result"])
        except json.JSONDecodeError:
            answer = None
    usage = result.get("usage", {}) or {}
    return {
        "answer": answer if isinstance(answer, dict) else None,
        "is_error": bool(result.get("is_error")) or not result,
        "tool_calls": dict(tool_calls),
        "tool_call_count": sum(tool_calls.values()),
        "turns": result.get("num_turns"),
        "duration_s": round((result.get("duration_ms") or 0) / 1000, 1),
        "cost_usd": float(result.get("total_cost_usd") or 0.0),
        "input_tokens": int(usage.get("input_tokens") or 0)
        + int(usage.get("cache_read_input_tokens") or 0)
        + int(usage.get("cache_creation_input_tokens") or 0),
        "output_tokens": int(usage.get("output_tokens") or 0),
    }


def _run_stage(command: list[str], workdir: Path, timeout: int) -> tuple[str, int]:
    try:
        completed = subprocess.run(command, cwd=workdir, capture_output=True, text=True, timeout=timeout, check=False)
        return completed.stdout, completed.returncode
    except subprocess.TimeoutExpired as error:
        stdout = error.stdout.decode() if isinstance(error.stdout, bytes) else (error.stdout or "")
        return stdout, -1


def _combine_stages(first: dict[str, Any], second: dict[str, Any]) -> dict[str, Any]:
    """One row for a two-session task: usage summed, answers kept per stage."""
    combined = dict(first)
    tool_calls = Counter(first["tool_calls"]) + Counter(second["tool_calls"])
    combined.update(
        {
            "answer": {"stage1": first["answer"], "stage2": second["answer"]}
            if first["answer"] is not None and second["answer"] is not None
            else None,
            "is_error": first["is_error"] or second["is_error"],
            "tool_calls": dict(tool_calls),
            "tool_call_count": sum(tool_calls.values()),
            "turns": (first["turns"] or 0) + (second["turns"] or 0),
            "duration_s": round(first["duration_s"] + second["duration_s"], 1),
            "cost_usd": first["cost_usd"] + second["cost_usd"],
            "input_tokens": first["input_tokens"] + second["input_tokens"],
            "output_tokens": first["output_tokens"] + second["output_tokens"],
        }
    )
    return combined


def run_one(
    task: Task,
    arm: str,
    model: str,
    output: Path,
    effort: str | None,
    timeout: int,
    *,
    hide: list[str] | None = None,
    server_command: str | None = None,
    plugin_dir: Path = ROOT / "plugins" / "pubmed-search",
    survey: bool = False,
) -> dict[str, Any]:
    """Run and grade one task. With *survey*, the finished session then rates its tools.

    The survey's cost and time are kept apart from the task's.
    """
    output.mkdir(parents=True, exist_ok=True)
    started = time.monotonic()
    with (
        tempfile.TemporaryDirectory(prefix="claude-harness-") as temporary,
        tempfile.TemporaryDirectory(prefix="claude-sessions-") as kept,
    ):
        workdir = Path(temporary)
        sessions = Path(kept) if survey else None
        session = str(uuid.uuid4()) if survey else None
        for name, text in (task.files() if task.files else {}).items():
            (workdir / name).write_text(text)
        build = partial(build_command, server_command=server_command, plugin_dir=plugin_dir)
        # Both stages of a two-session task share this directory and the MCP state under it.
        first = hidden(build(task, arm, model, workdir, effort, session=session), hide or [], sessions)
        stdout, returncode = _run_stage(first, workdir, timeout)
        (output / "transcript.jsonl").write_text(stdout)
        row = summarize_transcript(stdout.splitlines())
        row["leak"] = leak_markers_found(stdout.splitlines(), task.leak_markers)
        if task.followup_prompt is not None:
            second = hidden(build(task, arm, model, workdir, effort, stage=2), hide or [])
            stdout2, returncode2 = _run_stage(second, workdir, timeout)
            (output / "transcript-stage2.jsonl").write_text(stdout2)
            row = _combine_stages(row, summarize_transcript(stdout2.splitlines()))
            returncode = returncode or returncode2
        row["wall_s"] = round(time.monotonic() - started, 1)
        if survey:
            asked = build(task, arm, model, workdir, effort, session=session, survey=True)
            replied, _ = _run_stage(hidden(asked, hide or [], sessions), workdir, timeout)
            (output / "transcript-survey.jsonl").write_text(replied)
            reply = summarize_transcript(replied.splitlines())
            # A resumed session reports the cost of the whole session.
            row["survey"] = {
                "answer": reply["answer"],
                "cost_usd": round(max(reply["cost_usd"] - row["cost_usd"], 0.0), 6),
            }
    row.update({"task": task.task_id, "arm": arm, "model": model, "returncode": returncode})
    if row["answer"] is None:
        row["grade"] = {"score": 0.0, "hallucinated_items": 0, "reason": "no structured answer"}
    else:
        with httpx.Client() as client:
            row["grade"] = task.grade(row["answer"], client)
    (output / "row.json").write_text(json.dumps(row, indent=2, ensure_ascii=False))
    return row


def aggregate(rows: list[dict[str, Any]]) -> dict[str, Any]:
    by_arm: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        by_arm.setdefault(row["arm"], []).append(row)
    summary = {}
    for arm, items in by_arm.items():
        summary[arm] = {
            "runs": len(items),
            "mean_score": round(statistics.mean(row["grade"]["score"] for row in items), 3),
            "hallucinated_items": sum(row["grade"].get("hallucinated_items", 0) for row in items),
            "mean_tool_calls": round(statistics.mean(row["tool_call_count"] for row in items), 1),
            "mean_input_tokens": round(statistics.mean(row["input_tokens"] for row in items)),
            "mean_wall_s": round(statistics.mean(row["wall_s"] for row in items), 1),
            "total_cost_usd": round(sum(row["cost_usd"] for row in items), 4),
        }
    return summary


# Two-sided 95% t quantiles for small n (n - 1 degrees of freedom).
_T95 = {1: 12.706, 2: 4.303, 3: 3.182, 4: 2.776, 5: 2.571, 6: 2.447, 7: 2.365, 8: 2.306, 9: 2.262, 10: 2.228}


def _mean_ci(values: list[float]) -> dict[str, float]:
    mean = statistics.mean(values)
    if len(values) < 2:
        return {"mean": round(mean, 3), "ci95": 0.0}
    half = _T95.get(len(values) - 1, 1.96) * statistics.stdev(values) / len(values) ** 0.5
    return {"mean": round(mean, 3), "ci95": round(half, 3)}


def _pairwise_jaccard(sets: list[set[str]]) -> float | None:
    pairs = [(a, b) for index, a in enumerate(sets) for b in sets[index + 1 :]]
    if not pairs:
        return None
    return round(statistics.mean(len(a & b) / len(a | b) if a | b else 1.0 for a, b in pairs), 3)


def aggregate_cells(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Per model x task x arm: score with a 95% CI, usage, and run-to-run stability of returned PMIDs."""
    cells: dict[tuple[str, str, str], list[dict[str, Any]]] = {}
    for row in rows:
        cells.setdefault((row["model"], row["task"], row["arm"]), []).append(row)
    summary: dict[str, Any] = {}
    for (model, task, arm), items in sorted(cells.items()):
        grades = [row["grade"] for row in items]
        cell: dict[str, Any] = {
            "runs": len(items),
            "score": _mean_ci([float(grade["score"]) for grade in grades]),
            "no_answer": sum(row["answer"] is None for row in items) if "answer" in items[0] else None,
            "hallucinated_items": sum(int(grade.get("hallucinated_items", 0)) for grade in grades),
            "unidentified": sum(int(grade.get("unidentified", 0)) for grade in grades),
            "leaked_runs": sum(bool(row.get("leak")) for row in items),
            "tool_calls": _mean_ci([float(row["tool_call_count"]) for row in items]),
            "input_tokens": round(statistics.mean(row["input_tokens"] for row in items)),
            "output_tokens": round(statistics.mean(row["output_tokens"] for row in items)),
            "wall_s": _mean_ci([float(row["wall_s"]) for row in items]),
            "cost_usd_total": round(sum(row["cost_usd"] for row in items), 4),
        }
        for key in (
            "recall",
            "precision",
            "returned",
            "coverage",
            "fidelity",
            "f1_retracted",
            "f1_rct",
            "valid_rate",
            "year_accuracy",
            "order",
            "link_precision",
            "link_recall",
            "earliest_correct",
            "review_recall",
        ):
            if all(key in grade for grade in grades):
                cell[key] = _mean_ci([float(grade[key]) for grade in grades])
        if all("returned_pmids" in grade for grade in grades):
            cell["stability_jaccard"] = _pairwise_jaccard([set(grade["returned_pmids"]) for grade in grades])
        summary.setdefault(model, {}).setdefault(task, {})[arm] = cell
    return summary


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--model", default="claude-haiku-5-5", help="one model (ignored when --models is given)")
    parser.add_argument("--models", help="comma-separated models; each gets the full task x arm x repeat matrix")
    parser.add_argument("--effort", choices=("low", "medium", "high", "xhigh", "max"))
    parser.add_argument(
        "--arms",
        default=",".join(DEFAULT_ARMS),
        help=f"comma-separated subset of {', '.join(ARMS)} (guided and shell arms opt-in)",
    )
    parser.add_argument("--tasks", default=",".join(TASKS), help=f"comma-separated subset of {', '.join(TASKS)}")
    parser.add_argument("--repeats", type=int, default=1)
    parser.add_argument("--max-cost-usd", type=float, default=1.0, help="stop once summed list-price cost reaches this")
    parser.add_argument("--timeout", type=int, default=600, help="seconds per run")
    parser.add_argument("--hide", action="append", default=[], help="directory the run must not see (repeatable)")
    parser.add_argument("--server-command", help="installed pubmed-search-mcp to run instead of this checkout")
    parser.add_argument("--plugin-dir", type=Path, default=ROOT / "plugins" / "pubmed-search")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    models = [model.strip() for model in (args.models or args.model).split(",") if model.strip()]
    arms = [arm.strip() for arm in args.arms.split(",") if arm.strip()]
    tasks = [task.strip() for task in args.tasks.split(",") if task.strip()]
    unknown = sorted(set(arms) - set(ARMS)) + sorted(set(tasks) - set(TASKS))
    if unknown:
        parser.error(f"unknown arms/tasks: {', '.join(unknown)}")
    unguided = [f"{task}/{arm}" for task in tasks for arm in arms if ARMS[arm].get("guided") and not TASKS[task].guide]
    if unguided:  # before any paid run, not when the matrix reaches the cell
        parser.error(f"no guide for: {', '.join(unguided)}")

    # Repeat-major order: an interrupted matrix still covers every cell evenly.
    plan = [
        (model, task, arm, repeat)
        for repeat in range(args.repeats)
        for model in models
        for task in tasks
        for arm in arms
    ]
    if args.dry_run:
        with tempfile.TemporaryDirectory() as temporary:
            for model, task, arm, _repeat in plan:
                print(" ".join(build_command(TASKS[task], arm, model, Path(temporary), args.effort)[:3]), model, arm)
        print(f"{len(plan)} runs planned", file=sys.stderr)
        return

    rows: list[dict[str, Any]] = []
    spent = 0.0
    for model, task, arm, repeat in plan:
        run_dir = args.output / model / f"{task}-{arm}-{repeat}"
        existing = run_dir / "row.json"
        if existing.exists():  # resumable: finished runs are graded evidence, never re-run
            rows.append(json.loads(existing.read_text()))
            continue
        if spent >= args.max_cost_usd:
            print(f"Stopping: cost cap {args.max_cost_usd} reached", file=sys.stderr)
            break
        row = run_one(
            TASKS[task],
            arm,
            model,
            run_dir,
            args.effort,
            args.timeout,
            hide=args.hide,
            server_command=args.server_command,
            plugin_dir=args.plugin_dir,
        )
        spent += row["cost_usd"]
        rows.append(row)
        print(
            f"{model} {task} {arm} r{repeat}: score={row['grade']['score']} calls={row['tool_call_count']} "
            f"cost=${row['cost_usd']:.4f} wall={row['wall_s']}s spent=${spent:.2f}",
            flush=True,
        )

    report = {
        "schema_version": 2,
        "models": models,
        "effort": args.effort,
        "tasks": tasks,
        "arms": arms,
        "repeats": args.repeats,
        "summary": aggregate_cells(rows) if rows else {},
        "runs": [{key: value for key, value in row.items() if key != "answer"} for row in rows],
    }
    (args.output / "report.json").write_text(json.dumps(report, indent=2, ensure_ascii=False))
    print(json.dumps(report["summary"], indent=2))


if __name__ == "__main__":
    main()
