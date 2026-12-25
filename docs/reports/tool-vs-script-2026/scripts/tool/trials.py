"""trials through `pubmed-search trials`, by NCT number or by --condition / --intervention with --all.

Same shape as ref/trials.py. Values are the registry's codes. phase joins the codes the tool lists with "/" in its order (PHASE2/PHASE3),
null when not stated; count is the number of rows; a number asked for that the tool has no row for keeps its place with nulls;
allocation is null when not stated; has_results says whether results are posted in the registry;
primary_completion_date is as registered, YYYY-MM or YYYY-MM-DD, and may be an estimate. Trials are sorted by number.
Search text is passed as written, so the registry's synonyms apply, as in its own search fields.
"""
import sys; from pathlib import Path; sys.path.insert(0, str(Path(__file__).resolve().parent))
import common
from _command import TRIALS, Tool

FIELDS = "nct,status,phase,enrollment,allocation,results_posted,primary_completion_date"
SEARCH = ("condition", "intervention", "term", "sponsor", "status", "allocation", "phase", "since", "until")


def answer(probe):
    tool = Tool(TRIALS)
    if probe.get("nct"):
        numbers = [probe["nct"]] if isinstance(probe["nct"], str) else probe["nct"]
        arguments = list(numbers)
    else:
        arguments = [part for name in SEARCH if probe.get(name) is not None for part in (f"--{name}", str(probe[name]))]
        arguments.append("--all")
    rows = tool.rows("trials", *arguments, "--fields", FIELDS)
    trials = None if rows is None else sorted(({
        "nct": r["nct"], "status": r["status"], "phase": "/".join(r["phase"] or []) or None, "enrollment": r["enrollment"],
        "allocation": r["allocation"], "has_results": {"yes": True, "no": False}.get(r["results_posted"]),
        "primary_completion_date": r["primary_completion_date"]} for r in rows), key=lambda t: t["nct"])
    if trials is not None and probe.get("nct"):
        held = {t["nct"] for t in trials}
        trials += [dict.fromkeys(("nct", "status", "phase", "enrollment", "allocation", "has_results", "primary_completion_date")) | {"nct": n} for n in arguments[:len(numbers)] if n not in held]
        trials.sort(key=lambda t: t["nct"])
    return {"answer": {"count": None if trials is None else len(trials), "trials": trials}, "stated": tool.stated}


if __name__ == "__main__": common.run(answer)
