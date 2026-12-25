"""refcheck through `pubmed-search check-refs FILE`, the five references as one numbered list.

pmid: the record the tool names for the reference; null for NOT_FOUND, NOT_CHECKED and UNSURE. (UNSURE is the tool's
word for "PubMed cannot confirm the match", and its record may be another paper; that PMID is in stated.items.)
wrong_field: the field of the tool's correction, in its own names: year, volume, first_page, journal, first_author, or
another it reports, such as title. Two or more are joined with "+" in alphabetical order, since the tool does not say
which one is the error; null when it corrects nothing. A retraction or erratum is not a wrong field.
"""
import sys; from pathlib import Path; sys.path.insert(0, str(Path(__file__).resolve().parent))
import common
from _command import Tool

UNIDENTIFIED = {"NOT_FOUND", "NOT_CHECKED", "UNSURE"}


def answer(probe):
    tool, references = Tool(), probe["references"]
    text = "".join(f"{n}. {' '.join(reference.split())}\n" for n, reference in enumerate(references, 1))
    rows = {row["n"]: row for row in tool.rows("check-refs", "FILE", text=text) or []}
    tool.stated["items"] = [{k: row.get(k) for k in ("n", "verdict", "pmid", "detail", "corrections", "differences")} for row in rows.values()]
    items = []
    for n in range(1, len(references) + 1):
        row = rows.get(n, {"verdict": "NOT_CHECKED"})
        found = row["verdict"] not in UNIDENTIFIED
        fields = sorted({c["field"] for c in row.get("corrections") or []}) if found else []
        items.append({"n": n, "pmid": row["pmid"] if found else None, "wrong_field": "+".join(fields) or None})
    return {"answer": {"items": items}, "stated": tool.stated}


if __name__ == "__main__": common.run(answer)
