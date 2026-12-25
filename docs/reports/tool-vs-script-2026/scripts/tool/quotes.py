"""quotes through `pubmed-search check-quotes FILE` (PMID, tab, quote).

verbatim: true for OK, false for FAIL. For a record with a notice (RETRACTED ...) the verdict is about the record, and
the tool says "quote is verbatim" or "quote is not verbatim" in detail: that is read. null when the tool has no
such record or says neither. Only title and abstract are searched, by the tool's own definition.
"""
import re, sys; from pathlib import Path; sys.path.insert(0, str(Path(__file__).resolve().parent))
import common
from _command import Tool


def verbatim(row):
    if row["verdict"] in ("OK", "FAIL"): return row["verdict"] == "OK"
    said = re.match(r"quote is (not )?verbatim", row.get("detail") or "")
    return None if said is None else said.group(1) is None


def quotes(probe):
    for key in ("quotes", "items"):
        if key in probe: return probe[key]
    raise KeyError("quotes")


def answer(probe):
    tool, asked = Tool(), quotes(probe)
    text = "".join(f"{q['pmid']}\t{' '.join(q['quote'].split())}\n" for q in asked)
    rows = {row["n"]: row for row in tool.rows("check-quotes", "FILE", text=text) or []}
    tool.stated["items"] = [{k: row.get(k) for k in ("n", "verdict", "pmid", "detail")} for row in rows.values()]
    return {"answer": {"items": [{"n": n, "verbatim": verbatim(rows[n]) if n in rows else None} for n in range(1, len(asked) + 1)]}, "stated": tool.stated}


if __name__ == "__main__": common.run(answer)
