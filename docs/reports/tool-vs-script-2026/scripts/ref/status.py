"""status: 60 probes of 5 PMIDs -> retracted / concern / corrected, read from the raw PubMed XML (efetch).

Sampling rule (seed 20261224). Every probe holds one retracted article, one with an expression of concern and one with
an erratum (PubMed's hasretractionin, hasexpressionofconcernin, haserratumin; a random publication year, then a random
hit). The other two go round: a random PMID (equal weight per year), a retraction notice, corrected and republished,
a random PMID, a notice of an expression of concern, retracted and republished, an erratum notice, a random PMID, a
partial retraction (words in the title), a random PMID. The five are shuffled.

Reading of the fields: only what PubMed's own record says, not words in a title or a publisher's page.
- retracted: publication type 'Retracted Publication', a RetractionIn link, or 'Retracted and republished in' (often the only
  mark of an article retracted and replaced). PubMed puts this last link on the notice as well, and a notice is not itself
  retracted: a record that calls itself a notice (publication type, RetractionOf link, or a title that opens with 'Retraction ...' or
  'Notice of Retraction ...') does not count. NLM files a partial retraction as an erratum, so it counts as corrected, not retracted.
- concern: an ExpressionOfConcernIn link, also when the article was retracted later.
- corrected: an ErratumIn link, or 'Corrected and republished in' (RepublishedIn in today's XML, formerly
  CorrectedandRepublishedIn). A plain reprint (ReprintIn) or an update (UpdateIn) is not a correction.
- notice_pmids: PMIDs of the RetractionIn links, sorted, and of a 'Retracted and republished in' link when the record it leads to
  calls itself a notice as above; the replacement article alone is not a notice. A notice without a PMID is left out, so a
  retracted article may have an empty list.
- For a PMID that PubMed does not hold all four fields are null.
"""
import random, re, sys
from pathlib import Path
sys.path.append(str(Path(__file__).resolve().parent))
from common import ROOT, SEED, run
from pmxml import Pool, Stratum, efetch, publication_types, record, relations, write_jsonl

FAMILY, PROBES = "status", 60

def generate():
    rng = random.Random(f"{SEED}-{FAMILY}"); pool = Pool(rng, 1000); used = pool.used
    strata = {name: Stratum(rng, term, first) for name, term, first in (
        ("retracted", "hasretractionin", 1975), ("concern", "hasexpressionofconcernin", 1990), ("corrected", "haserratumin", 1975),
        ("retraction notice", "hasretractionof", 1980), ("republished", "hascorrectedrepublishedin", 1980),
        ("concern notice", "hasexpressionofconcernfor", 1995), ("retracted and republished", "hasretractedandrepublishedin", 2010),
        ("erratum notice", "haserratumfor", 1980), ("partial", '"partial retraction"[ti]', 1990))}
    others = ["random", "retraction notice", "republished", "random", "concern notice", "retracted and republished",
              "erratum notice", "random", "partial", "random"]
    rows = []
    for i in range(PROBES):
        kinds = ["retracted", "concern", "corrected", others[2 * i % 10], others[(2 * i + 1) % 10]]
        pmids = [pool.take() if kind == "random" else strata[kind].take(used) for kind in kinds]; rng.shuffle(pmids)
        rows.append({"id": f"{FAMILY}-{i + 1:03d}", "family": FAMILY, "input": {"pmids": pmids}})
    write_jsonl(ROOT / "probes" / f"{FAMILY}.jsonl", rows)

def is_notice(element):
    return (bool(publication_types(element) & {"Retraction of Publication", "Retraction Notice"}) or "RetractionOf" in relations(element)
            or bool(re.match(r"\W*(notice of )?retraction\b", record("", element)["title"] or "", re.I)))

def republished(element): return [p for p in relations(element).get("RetractedandRepublishedIn", []) if p]

def status(pmid, element, targets):
    if element is None: return {"pmid": pmid, "retracted": None, "concern": None, "corrected": None, "notice_pmids": None}
    links = relations(element); notices = {p for p in links.get("RetractionIn", []) if p}
    replaced = "RetractedandRepublishedIn" in links and not is_notice(element)
    if replaced: notices |= {p for p in republished(element) if p in targets and is_notice(targets[p])}
    return {"pmid": pmid,
            "retracted": "Retracted Publication" in publication_types(element) or "RetractionIn" in links or replaced,
            "concern": "ExpressionOfConcernIn" in links,
            "corrected": any(kind in links for kind in ("ErratumIn", "RepublishedIn", "CorrectedandRepublishedIn")),
            "notice_pmids": sorted(notices, key=int)}

def answer(probe):
    found = efetch(probe["pmids"]); wanted = sorted({p for element in found.values() for p in republished(element)}, key=int)
    targets = efetch(wanted) if wanted else {}
    return {"answer": {"items": [status(pmid, found.get(pmid), targets) for pmid in probe["pmids"]]}}

if __name__ == "__main__":
    generate() if sys.argv[1] == "generate" else run(answer)
