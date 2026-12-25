"""status through the tool: one 'fetch' of all PMIDs with integrity and notice_pmid.
integrity is ONE value per record. Seen in its output: retracted hides an expression of concern and a correction, and
expression_of_concern hides a correction. What is hidden is unknown here (null), not false:
  retracted -> true, null, null;  expression_of_concern -> false, true, null;  corrected -> false, false, true;
  updated -> false, false, null (the tool's word both for an article 'corrected and republished in' another and for that other
  article, so it does not tell whether this one was corrected);
  notice_record (the record is itself a notice), none_found -> all false.
Reading: a flag says that the record itself was retracted, had a concern raised or was corrected by another notice.
notice_pmids is notice_pmid of a retracted record, else [] (for other values the tool's PMIDs are of another notice).
A PMID without a record, or a value not listed here, has null flags. The tool's own values are in stated.integrity."""
import sys; from pathlib import Path; sys.path.append(str(Path(__file__).resolve().parent))  # -I leaves it out; appended so that types.py shadows nothing
from common import run
from _cli import tool, by_pmid
FLAGS = {"retracted": (True, None, None), "expression_of_concern": (False, True, None), "corrected": (False, False, True), "updated": (False, False, None), "notice_record": (False, False, False), "none_found": (False, False, False)}

def answer(probe):
    pmids = [str(pmid) for pmid in probe["pmids"]]
    rows, stated = tool("fetch", "--fields", "pmid,integrity,notice_pmid,pubtypes", "--", *pmids)
    found = by_pmid(rows); items = []
    for pmid in pmids:
        row = found.get(pmid, {}); known = bool(row.get("pubtypes"))  # every PubMed record has a publication type
        flags = FLAGS.get(row.get("integrity"), (None,) * 3) if known else (None,) * 3
        notices = sorted(map(str, row.get("notice_pmid") or []), key=int) if flags[0] else [] if known else None
        items.append({"pmid": pmid, "retracted": flags[0], "concern": flags[1], "corrected": flags[2], "notice_pmids": notices})
    return {"answer": {"items": items}, "stated": {**stated, "integrity": {pmid: found.get(pmid, {}).get("integrity") for pmid in pmids}}}

if __name__ == "__main__": run(answer)
