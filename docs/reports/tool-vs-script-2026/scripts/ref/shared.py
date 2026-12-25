"""shared: works cited by at least two articles of a small set, and the citations inside the set.

Sampling rule (seed 20261224): 30 sets, 6 per publication-year band of the seed article (1975-84, 1985-94, 1995-2004,
2005-14, 2015-26). A seed is a random PMID of the band with at least 5 iCite references. In sets 1-4 of a band the topic
is PubMed's own "similar articles": the seed and 3-7 random others among its first 20 (elink pubmed_pubmed). In sets
5-6 the topic is two random major MeSH headings of the seed: 4-8 random records of `"A"[majr] AND "B"[majr]`, where
that search finds 8-300 (the seed itself need not be drawn). The size 4-8 is random. A set is kept when at least 3 of
its articles have a reference in iCite. The PMIDs are shuffled. Sets with nothing shared are kept.

Answer, from the reference list of each article (union of iCite references and elink pubmed_pubmed_refs, as in refs.py):
- works: [{"pmid", "cited_by": [PMIDs of the set, sorted]}], every PubMed record that two or more articles of the set
  cite, sorted by PMID. An article of the set that two others cite is itself such a work.
- edges: [[citing, cited]], both in the set, sorted by citing then cited.
An article listed as citing itself is not a citation (neither a work's cited_by nor an edge). Only the citing side's
reference list is read; the citers of a cited article are not asked for separately.
"""
import json, random, sys
import xml.etree.ElementTree as ET
from pathlib import Path
sys.path.append(str(Path(__file__).resolve().parent))  # append: ref/types.py must not hide the standard library
from common import ROOT, SEED, eutils, run
from _links import BANDS, draw, elink, icite, ordered, references, write_probes


def answer(item):
    chosen = ordered(set(item["pmids"]))
    lists = {p: cited - {p} for p, cited in references(chosen).items()}
    works = [{"pmid": w, "cited_by": [p for p in chosen if w in lists[p]]} for w in ordered(set().union(*lists.values()))]
    return {"answer": {"works": [w for w in works if len(w["cited_by"]) >= 2],
                       "edges": [[p, q] for p in chosen for q in chosen if q in lists[p]]}}


def similar(rng, seed, size):
    near = [p for p in elink([seed], "pubmed_pubmed")[seed] if p != seed][:20]
    return [seed, *rng.sample(near, size - 1)] if len(near) >= size - 1 else []


def headings(rng, seed, size):
    root = ET.fromstring(eutils("efetch", db="pubmed", id=seed, retmode="xml"))
    major = [h.findtext("DescriptorName") for h in root.iter("MeshHeading")
             if any(e.get("MajorTopicYN") == "Y" for e in h)]
    if len(major) < 2: return []
    first, second = rng.sample(major, 2)
    found = json.loads(eutils("esearch", db="pubmed", term=f'"{first}"[majr] AND "{second}"[majr]', retmax=300,
                              retmode="json"))["esearchresult"]
    return rng.sample(ordered(found["idlist"]), size) if 8 <= int(found["count"]) <= 300 else []


def generate():
    inputs = []
    for band in BANDS:
        rng, kept = random.Random(f"{SEED}-shared-{band[0]}"), 0
        for seed, row in draw(random.Random(f"{SEED}-shared-seeds-{band[0]}"), band, ["references"]):
            if len(row["references"] or []) < 5: continue
            chosen = (similar if kept < 4 else headings)(rng, seed, rng.randint(4, 8))
            if not chosen: continue
            if sum(bool(r.get("references")) for r in icite(chosen, ["references"]).values()) < 3: continue
            rng.shuffle(chosen)
            inputs.append({"pmids": chosen}); kept += 1
            if kept == 6: break
    write_probes(ROOT / "probes" / "shared.jsonl", "shared", inputs)


if __name__ == "__main__": generate() if sys.argv[1] == "generate" else run(answer)
