"""trials: registry fields from ClinicalTrials.gov (API v2), for given NCT numbers or for a search.

Sampling rule (seed 20261224), 10 probes:
- 1-5, {"nct": [10 numbers]}: numbers drawn uniformly from one range per probe, so that all registry ages are covered
  (NCT00000102-00500000, 00500001-01500000, 01500001-03000000, 03000001-05000000, 05000001-07200000); the first ten
  that exist are kept, whatever their study type.
- 6-10, {"condition", "intervention"}: from the same five ranges, the first random interventional trial whose first
  listed condition and first listed intervention name (both at most 40 characters, without punctuation that the query
  language reads) find 5-200 trials together.

Answer: {"count": n, "trials": [{nct, status, phase, enrollment, allocation, has_results, primary_completion_date}]},
sorted by NCT number. A search is the registry's own `query.cond` + `query.intr` (its synonym expansion included) and
the answer is the whole set, any status. Values are the registry's own codes:
- status: overallStatus, e.g. COMPLETED, ACTIVE_NOT_RECRUITING, UNKNOWN, WITHHELD
- phase: phases joined by "/" in registry order, e.g. PHASE2/PHASE3, EARLY_PHASE1, NA; null when the field is absent
  (observational studies). NA is the registry's "not applicable" and is not null.
- enrollment: integer, actual or estimated, 0 when the registry says 0; null when absent
- allocation: RANDOMIZED, NON_RANDOMIZED, NA; null when absent
- has_results: boolean, results posted in the registry
- primary_completion_date: as registered, YYYY-MM-DD or YYYY-MM, actual or anticipated; null when absent
A number the registry does not hold is {"nct": number, every other field null}.
"""
import json, random, re, sys
from pathlib import Path
sys.path.append(str(Path(__file__).resolve().parent))  # append: ref/types.py must not hide the standard library
from common import ROOT, SEED, fetch, run
from _links import write_probes

API = "https://clinicaltrials.gov/api/v2/studies"
FIELDS = "NCTId|OverallStatus|Phase|EnrollmentCount|DesignAllocation|HasResults|PrimaryCompletionDate"
RANGES = [(102, 500_000), (500_001, 1_500_000), (1_500_001, 3_000_000), (3_000_001, 5_000_000), (5_000_001, 7_200_000)]
EMPTY = dict.fromkeys(["status", "phase", "enrollment", "allocation", "has_results", "primary_completion_date"])


def studies(fields=FIELDS, **query):
    """Every study of a query, following the page tokens, checked against the registry's own total."""
    found, token, total = [], None, None
    while True:
        params = {**query, "fields": fields, "pageSize": 200, "countTotal": "true"}
        if token: params["pageToken"] = token
        page = json.loads(fetch(API, params))
        total = page.get("totalCount", total)
        found += page["studies"]
        token = page.get("nextPageToken")
        if not token: break
    if len(found) != total: raise RuntimeError(f"registry says {total}, delivered {len(found)}")
    return found


def nct_of(study): return study["protocolSection"]["identificationModule"]["nctId"]


def row(study):
    section = study["protocolSection"]
    status, design = section.get("statusModule", {}), section.get("designModule", {})
    return {"nct": nct_of(study), "status": status.get("overallStatus"),
            "phase": "/".join(design.get("phases") or []) or None,
            "enrollment": design.get("enrollmentInfo", {}).get("count"),
            "allocation": design.get("designInfo", {}).get("allocation"),
            "has_results": study.get("hasResults"),
            "primary_completion_date": status.get("primaryCompletionDateStruct", {}).get("date")}


def answer(item):
    if "nct" in item:
        rows = {r["nct"]: r for r in map(row, studies(**{"filter.ids": "|".join(item["nct"])}))}
        rows = [rows.get(n, {"nct": n, **EMPTY}) for n in sorted(set(item["nct"]))]
    else:
        rows = sorted(map(row, studies(**{"query.cond": item["condition"], "query.intr": item["intervention"]})),
                      key=lambda r: r["nct"])
    return {"answer": {"count": len(rows), "trials": rows}}


def generate():
    lists, searches = [], []
    for low, high in RANGES:
        rng = random.Random(f"{SEED}-trials-{low}")
        drawn = [f"NCT{rng.randint(low, high):08d}" for _ in range(400)]
        held = {nct_of(s): s["protocolSection"] for s in studies(
            "NCTId|StudyType|Condition|InterventionName", **{"filter.ids": "|".join(drawn)})}
        exist = [n for n in dict.fromkeys(drawn) if n in held]
        lists.append({"nct": exist[:10]})
        for n in exist[10:]:
            section = held[n]
            names = [(section.get("conditionsModule", {}).get("conditions") or [""])[0],
                     (section.get("armsInterventionsModule", {}).get("interventions") or [{}])[0].get("name", "")]
            if section.get("designModule", {}).get("studyType") != "INTERVENTIONAL": continue
            if not all(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9 '-]{2,39}", x) for x in names): continue
            query = {"query.cond": names[0], "query.intr": names[1]}
            total = json.loads(fetch(API, {**query, "fields": "NCTId", "pageSize": 1, "countTotal": "true"}))["totalCount"]
            if not 5 <= total <= 200: continue
            searches.append({"condition": names[0], "intervention": names[1]})
            break
        else: raise RuntimeError(f"no search for range {low}")
    write_probes(ROOT / "probes" / "trials.jsonl", "trials", lists + searches)


if __name__ == "__main__": generate() if sys.argv[1] == "generate" else run(answer)
