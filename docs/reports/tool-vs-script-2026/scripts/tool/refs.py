"""refs through `pubmed-search refs PMID`: every reference with a PMID that PubMed or NIH iCite lists for the article.

An article without a reference list is an empty list (the tool says so on stderr); an answer the tool calls incomplete
and that holds no record is null.
"""
import sys; from pathlib import Path; sys.path.insert(0, str(Path(__file__).resolve().parent))
import common
from _command import Tool, numeric


def answer(probe):
    tool = Tool()
    rows = tool.rows("refs", str(probe["pmid"]), "--fields", "pmid")
    return {"answer": {"pmids": None if rows is None else numeric(r["pmid"] for r in rows)}, "stated": tool.stated}


if __name__ == "__main__": common.run(answer)
