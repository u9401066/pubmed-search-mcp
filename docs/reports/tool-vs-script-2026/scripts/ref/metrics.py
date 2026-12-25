"""metrics: 30 probes of 30 PMIDs -> citation count and Relative Citation Ratio from NIH iCite (raw JSON).

Sampling rule (seed 20261224). 26 random PMIDs per probe, every publication year 1975-2026 with equal weight; 3 random
PMIDs of the last year (42,000,000 and up, where iCite often has no ratio or no entry yet); 1 book or chapter.
Shuffled.

Reading of the fields: citation_count and relative_citation_ratio exactly as the iCite API gives them (ratio not
rounded, provisional ratios included). A PMID that iCite does not hold, and a ratio that iCite does not give, is null:
not zero.
"""
import json, random, sys
from pathlib import Path
sys.path.append(str(Path(__file__).resolve().parent))
from common import ROOT, SEED, fetch, run
from pmxml import HIGHEST_PMID, Pool, Stratum, efetch, write_jsonl

FAMILY, PROBES = "metrics", 30
URL = "https://icite.od.nih.gov/api/pubs"

def generate():
    rng = random.Random(f"{SEED}-{FAMILY}"); pool = Pool(rng, 5000); used = pool.used
    recent = [p for p in efetch([str(n) for n in rng.sample(range(42000000, HIGHEST_PMID + 1), 200)]) if p not in pool.elements]
    recent = rng.sample(sorted(recent), 3 * PROBES); books = Stratum(rng, "pubmed books[sb]", 1993)
    rows = []
    for i in range(PROBES):
        pmids = [pool.take() for _ in range(26)] + recent[3 * i:3 * i + 3] + [books.take(used)]; rng.shuffle(pmids)
        rows.append({"id": f"{FAMILY}-{i + 1:03d}", "family": FAMILY, "input": {"pmids": pmids}})
    write_jsonl(ROOT / "probes" / f"{FAMILY}.jsonl", rows)

def answer(probe):
    params = {"pmids": ",".join(probe["pmids"]), "fl": "pmid,citation_count,relative_citation_ratio"}
    try: data = json.loads(fetch(URL, params))["data"]
    except (ValueError, KeyError): data = json.loads(fetch(URL, params, cache=False))["data"]
    found = {str(row["pmid"]): row for row in data}
    items = []
    for pmid in probe["pmids"]:
        row = found.get(pmid, {}); count = row.get("citation_count")
        items.append({"pmid": pmid, "citation_count": None if count is None else int(count), "rcr": row.get("relative_citation_ratio")})
    return {"answer": {"items": items}}

if __name__ == "__main__":
    generate() if sys.argv[1] == "generate" else run(answer)
