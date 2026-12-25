"""shared through `pubmed-search shared PMID...` (works) and `shared PMID... --edges` (citations inside the set).

works: works cited by at least two papers of the set, a paper of the set itself included when two others cite it;
sorted by PMID. The tool counts versions of one work (co-publications) once: the answer has the PMID it lists, and the
other versions it names are in stated.co_published. edges: [citing, cited], sorted numerically.
"""
import sys; from pathlib import Path; sys.path.insert(0, str(Path(__file__).resolve().parent))
import common
from _command import Tool, numeric


def answer(probe):
    tool, pmids = Tool(), [str(p) for p in probe["pmids"]]
    works = tool.rows("shared", *pmids, "--min", "2", "--fields", "pmid")
    edges = tool.rows("shared", *pmids, "--edges")
    tool.stated["co_published"] = {r["pmid"]: r["co_published"] for r in works or [] if r.get("co_published")}
    return {"answer": {
        "works": None if works is None else [{"pmid": r["pmid"], "cited_by": numeric(r["cited_by"])} for r in sorted(works, key=lambda r: int(r["pmid"]))],
        "edges": None if edges is None else sorted(([r["citing"], r["cited"]] for r in edges), key=lambda e: (int(e[0]), int(e[1])))},
        "stated": tool.stated}


if __name__ == "__main__": common.run(answer)
