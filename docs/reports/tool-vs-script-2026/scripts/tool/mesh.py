"""mesh through the tool (the version with a mesh command): 'mesh TERM'.
Keys: ui, name, tree_numbers, entry_terms. Reading: the heading the term leads to, whether it is the heading itself or an
entry term of it; tree_numbers and entry_terms are sets (sorted), the preferred name is not repeated among the entry terms
unless the tool does. A term without an exact heading has null name and ui, and null lists; the tool's candidates are not
taken as an answer but kept in "stated" with match, kind and matched_term."""
import sys; from pathlib import Path; sys.path.append(str(Path(__file__).resolve().parent))  # -I leaves it out; appended so that types.py shadows nothing
from common import run
from _cli import tool, TRIALS

def answer(probe):
    rows, stated = tool("mesh", "--", probe["term"], command=TRIALS)
    row = rows[0] if rows else {}; exact = bool(row.get("id"))
    listed = lambda name: sorted(row[name]) if exact and row.get(name) is not None else None
    return {"answer": {"ui": row.get("id"), "name": row["heading"] if exact else None, "tree_numbers": listed("tree_numbers"), "entry_terms": listed("entry_terms")},
            "stated": {**stated, **{name: row.get(name) for name in ("match", "kind", "matched_term", "candidates")}}}

if __name__ == "__main__": run(answer)
