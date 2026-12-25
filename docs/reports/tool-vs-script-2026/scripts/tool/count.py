"""count through the tool. Without years: 'count QUERY'. With since/until: 'search --since --until -n 1', whose
stderr line "1 of M records" states the total ('count' has no year options).
Reading: a publication year is print or online date (PubMed's [dp]), as the tool's help says of --since/--until."""
import sys; from pathlib import Path; sys.path.append(str(Path(__file__).resolve().parent))  # -I leaves it out; appended so that types.py shadows nothing
from common import run
from _cli import tool, total, years

def answer(probe):
    if years(probe):
        _, stated = tool("search", "--fields", "pmid", "-n", "1", *years(probe), "--", probe["query"])
        return {"answer": {"count": total(stated)}, "stated": stated}
    rows, stated = tool("count", "--", probe["query"])
    return {"answer": {"count": rows[0]["count"] if rows else None}, "stated": {**stated, "not_found": rows[0].get("not_found") if rows else None}}

if __name__ == "__main__": run(answer)
