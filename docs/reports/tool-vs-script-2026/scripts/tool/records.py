"""records through the tool: one 'fetch' of all PMIDs with the fields needed, records in the order of the probe.
All values are the tool's own except first_author_last, which it has no field for: 'authors' is a list of "Last First"
strings without a mark between the two. Rule: a first author that reads as a group (group, consortium, society ...) has
no last name (null); otherwise leading particles (van, de, la, al ...) and one word; when every author of the record
has initials only ("Lopez Bravo A", "Herrera T"), all words before the initials. A double surname before a full first
name cannot be told from a first and middle name and yields its first word only. The tool's string is kept in
stated.first_authors: a last name that is only the start or an extension of the right one there is a limit of the
tool's format and of this rule, not a wrong record.
A PMID the tool has no record for keeps its place with all other fields null."""
import sys; from pathlib import Path; sys.path.append(str(Path(__file__).resolve().parent))  # -I leaves it out; appended so that types.py shadows nothing
import re
from common import run
from _cli import tool, by_pmid
FIELDS = ["title", "journal", "year", "doi", "pmcid", "volume", "issue", "pages"]
PARTICLES = set("van von vom zu zur zum de del della delle dello degli dei der den des di da dal dalla das do dos du la las le les lo los el al ten ter te 't op in het y e bin ibn ben abu abd st st. san santa mac mc o'".split())
GROUP = re.compile(r"\b(groups?|consorti\w+|investigators?|collaborat\w+|society|committee|network|association|teams?|initiative|centers?|centres?|institutes?|organi[sz]ation|department|commission|council|federation|foundation|academy|college|university|program(me)?|project|panel|board|agency|workshop|partnership|alliance|registry|task force|writing|trialists|researchers|members|study)\b", re.I)

INITIALS = re.compile(r"[^\W\d_a-z]{1,3}|[^\W\d_a-z](-[^\W\d_a-z])+")

def split(author):
    """(words before the trailing initials, whether there are initials, number of leading particles)."""
    words = author.split(); end = len(words)
    while end > 1 and INITIALS.fullmatch(words[end - 1]) and words[end - 1].isupper(): end -= 1
    lead = 0
    while lead < end - 1 and words[lead].lower() in PARTICLES: lead += 1
    return words[:end], end < len(words), lead

def last_name(authors):
    if not authors or GROUP.search(authors[0]): return None
    parts = [split(author) for author in authors if not GROUP.search(author)]
    only_initials = all(initials for _, initials, _ in parts) and any(len(words) == lead + 1 for words, _, lead in parts)
    words, _, lead = parts[0]
    return " ".join(words if only_initials else words[:lead + 1])

def answer(probe):
    pmids = [str(pmid) for pmid in probe["pmids"]]
    rows, stated = tool("fetch", "--fields", ",".join(["pmid", *FIELDS, "authors"]), "--", *pmids)
    found = by_pmid(rows); authors = {pmid: found.get(pmid, {}).get("authors") or [] for pmid in pmids}
    records = [{"pmid": pmid, **{name: found.get(pmid, {}).get(name) for name in FIELDS}, "first_author_last": last_name(authors[pmid])} for pmid in pmids]
    return {"answer": {"records": records}, "stated": {**stated, "first_authors": {pmid: (names or [None])[0] for pmid, names in authors.items()}}}

if __name__ == "__main__": run(answer)
