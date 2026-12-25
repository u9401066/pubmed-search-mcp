"""metrics through the tool: one 'fetch --fields pmid,citations,rcr' for all PMIDs, items in the order of the probe.
citation_count is the tool's 'citations', rcr is its 'rcr', neither rounded; null where the tool gives none (its help
does not say why a value is missing, stderr is in "stated")."""
import sys; from pathlib import Path; sys.path.append(str(Path(__file__).resolve().parent))  # -I leaves it out; appended so that types.py shadows nothing
from common import run
from _cli import tool, by_pmid

def answer(probe):
    pmids = [str(pmid) for pmid in probe["pmids"]]
    rows, stated = tool("fetch", "--fields", "pmid,citations,rcr", "--", *pmids)
    found = by_pmid(rows)
    return {"answer": {"items": [{"pmid": pmid, "citation_count": found.get(pmid, {}).get("citations"), "rcr": found.get(pmid, {}).get("rcr")} for pmid in pmids]}, "stated": stated}

if __name__ == "__main__": run(answer)
