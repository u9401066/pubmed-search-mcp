"""strategy through the tool: one 'count --file - --seeds a,b,c' with a "name: query" line per entry, in the probe's order.
Reading: seeds_found and seeds_missed are lists of PMIDs. The tool lists the missed ones and gives only the number found,
so seeds_found is the seeds it does not list as missed; if their number is not the tool's, seeds_found is null.
The tool's numbers are kept in stated.seeds_found."""
import sys; from pathlib import Path; sys.path.append(str(Path(__file__).resolve().parent))  # -I leaves it out; appended so that types.py shadows nothing
from common import run
from _cli import tool

def answer(probe):
    seeds = [str(seed) for seed in probe.get("seeds") or []]
    text = "".join(f"{name}: {' '.join(query.split())}\n" for name, query in probe["lines"].items())
    rows, stated = tool("count", "--file", "-", *(["--seeds", ",".join(seeds)] if seeds else []), stdin=text)
    lines = {str(row["line"]): row for row in rows}; result = {}
    for name in probe["lines"]:
        row = lines.get(name, {}); number = row.get("seeds_found"); missed = found = None
        if number is not None:
            missed = sorted(map(str, row.get("seeds_missed") or []), key=int); found = sorted(set(seeds) - set(missed), key=int)
            if len(found) != number: found = None
        result[name] = {"count": row.get("count"), "seeds_found": found, "seeds_missed": missed}
    return {"answer": {"lines": result}, "stated": {**stated, "seeds_found": {name: row.get("seeds_found") for name, row in lines.items()}, "not_found": {name: row["not_found"] for name, row in lines.items() if row.get("not_found")}}}

if __name__ == "__main__": run(answer)
