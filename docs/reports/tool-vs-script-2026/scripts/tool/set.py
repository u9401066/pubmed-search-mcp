"""set through the tool: 'search --all --fields pmid', with --since/--until when given.
count is the total the tool states on stderr ("N of M records": M), pmids are the records it wrote; if the two differ
the tool was incomplete or wrong. Years: print or online date, as the tool's help says."""
import sys; from pathlib import Path; sys.path.append(str(Path(__file__).resolve().parent))  # -I leaves it out; appended so that types.py shadows nothing
from common import run
from _cli import tool, total, years

def answer(probe):
    rows, stated = tool("search", "--all", "--fields", "pmid", *years(probe), "--", probe["query"])
    return {"answer": {"count": total(stated), "pmids": sorted({str(row["pmid"]) for row in rows}, key=int)}, "stated": {**stated, "rows": len(rows)}}

if __name__ == "__main__": run(answer)
