"""citing through `pubmed-search citing PMID`: every article PubMed or NIH iCite lists as citing the given one.

The whole set is taken (the command has no default limit). An article without citers is an empty list; an answer the
tool calls incomplete and that holds no record is null.
"""
import sys; from pathlib import Path; sys.path.insert(0, str(Path(__file__).resolve().parent))
import common
from _command import Tool, numeric


def answer(probe):
    tool = Tool()
    rows = tool.rows("citing", str(probe["pmid"]), "--fields", "pmid")
    return {"answer": {"pmids": None if rows is None else numeric(r["pmid"] for r in rows)}, "stated": tool.stated}


if __name__ == "__main__": common.run(answer)
