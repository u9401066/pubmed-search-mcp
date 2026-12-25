"""types through the tool: 'search --all --type TYPE --fields pmid', without --untagged, so only PubMed's own tag counts.
Reading: "tagged so by PubMed" is a match of PubMed's publication type field, which is what --type asks for; if PubMed
includes narrower types under a type, they are in. count is the total stated on stderr, pmids the records written."""
import sys; from pathlib import Path; sys.path.append(str(Path(__file__).resolve().parent))  # -I leaves it out; appended so that types.py shadows nothing
from common import run
from _cli import tool, total, years
TYPES = {"rct": "rct", "systematic_review": "systematic review", "meta_analysis": "meta", "review": "review", "case_reports": "case reports"}

def answer(probe):
    rows, stated = tool("search", "--all", "--type", TYPES[probe["type"]], "--fields", "pmid", *years(probe), "--", probe["query"])
    return {"answer": {"count": total(stated), "pmids": sorted({str(row["pmid"]) for row in rows}, key=int)}, "stated": {**stated, "rows": len(rows)}}

if __name__ == "__main__": run(answer)
