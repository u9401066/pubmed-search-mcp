"""records: 70 probes of 6 PMIDs -> bibliographic fields read from the raw PubMed XML (efetch).

Sampling rule (seed 20261224). Slots 1-4 of every probe: random PMIDs, every publication year 1975-2026 with equal
weight (pmxml.Pool). Slots 5-6: awkward records, going round twelve strata: books and chapters, no abstract,
MedlineDate, first author a group, no author, markup in the title, title '[Not Available]', ahead of print, preprint,
group author anywhere, erratum notice, and a random MeSH heading. The six are shuffled. Where a
stratum holds no more records in the sample (MedlineDate, group first), an ordinary random PMID takes the place.

Reading of the fields
- title: ArticleTitle as PubMed prints it, inline markup dropped, brackets of a translated title and the final period
  kept; for a book the chapter title, else the book title. An empty ArticleTitle falls back to VernacularTitle.
- journal: ISOAbbreviation, else MedlineTA (the two were the same in all 3,468 sampled articles). Null for a book.
- year: year of the journal issue (first year of a MedlineDate range), else ArticleDate; for a book Book/PubDate.
- doi, pmcid: ids of the record itself, never of its references; doi falls back to a valid ELocationID.
- volume, issue, pages: as printed (MedlinePgn, so '123-9' stays short). An article number that PubMed holds only as
  ELocationID pii is not a page: null.
- first_author_last: LastName of the first listed author; the group's name if a group is listed first; null without
  authors. Editors of a book are not authors, nor is the heading 'Authors' that some books carry as a group name.
- A PMID that PubMed does not hold gives null in every field.
"""
import random, sys
from pathlib import Path
sys.path.append(str(Path(__file__).resolve().parent))
from common import ROOT, SEED, run
from pmxml import Pool, Stratum, authors, efetch, record, write_jsonl

FAMILY, PROBES = "records", 70

def generate():
    rng = random.Random(f"{SEED}-{FAMILY}"); pool = Pool(rng, 4000); used = pool.used
    def issue_date(e): return e.find("MedlineCitation/Article/Journal/JournalIssue/PubDate/MedlineDate") is not None
    def group_first(e): return bool(authors(e)) and authors(e)[0][0] is None and authors(e)[0][2] is not None
    def markup(e): t = e.find("MedlineCitation/Article/ArticleTitle"); return t is not None and len(t) > 0
    headings = sorted({d.text for e in pool.elements.values() for d in e.iter("DescriptorName")})
    def heading():
        while True:
            stratum = Stratum(rng, f'"{rng.choice(headings)}"[mh]', batch=1)
            try: return stratum.take(used)
            except RuntimeError: continue
    esearch_strata = {
        "book": Stratum(rng, "pubmed books[sb]", 1993), "no abstract": Stratum(rng, "all[sb] NOT hasabstract"),
        "not available": Stratum(rng, '"not available"[ti]'), "ahead of print": Stratum(rng, "pubstatusaheadofprint", 2003),
        "preprint": Stratum(rng, "preprint[pt]", 2015), "group": Stratum(rng, "group[cn]", 1985),
        "erratum": Stratum(rng, "published erratum[pt]")}
    strata = [("book", lambda: esearch_strata["book"].take(used)), ("medline date", lambda: pool.take(issue_date)),
              ("not available", lambda: esearch_strata["not available"].take(used)), ("group first", lambda: pool.take(group_first)),
              ("no abstract", lambda: esearch_strata["no abstract"].take(used)), ("markup", lambda: pool.take(markup)),
              ("ahead of print", lambda: esearch_strata["ahead of print"].take(used)), ("no author", lambda: pool.take(lambda e: not authors(e))),
              ("preprint", lambda: esearch_strata["preprint"].take(used)), ("mesh", heading),
              ("group", lambda: esearch_strata["group"].take(used)), ("erratum", lambda: esearch_strata["erratum"].take(used))]
    # Rare strata first, so that the ordinary slots do not use them up.
    special = []
    for i in range(2 * PROBES):
        name, take = strata[i % len(strata)]; pmid = take()
        if pmid is None: print(f"stratum used up: {name}", file=sys.stderr); pmid = pool.take()
        special.append(pmid)
    rows = []
    for i in range(PROBES):
        pmids = [pool.take() for _ in range(4)] + special[2 * i:2 * i + 2]; rng.shuffle(pmids)
        rows.append({"id": f"{FAMILY}-{i + 1:03d}", "family": FAMILY, "input": {"pmids": pmids}})
    write_jsonl(ROOT / "probes" / f"{FAMILY}.jsonl", rows)

def answer(probe):
    found = efetch(probe["pmids"])
    return {"answer": {"records": [record(pmid, found.get(pmid)) for pmid in probe["pmids"]]}}

if __name__ == "__main__":
    generate() if sys.argv[1] == "generate" else run(answer)
