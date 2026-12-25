"""citing: every PubMed record that cites one article.

Sampling rule (seed 20261224): five publication-year bands (1975-84, 1985-94, 1995-2004, 2005-14, 2015-26), 10 probes
each. In a band, PMIDs are drawn uniformly from a range that covers its years; the first ones that fill the size cells
5-19 (3), 20-99 (3), 100-499 (2) and 500-3000 (2) citers are kept, in the order drawn. Size and year are iCite's
(citation_count); a draw is dropped if the union with elink leaves 5-3000. The band order is not shuffled.

Answer: {"pmids": [...]} = union of iCite cited_by and elink pubmed_pubmed_citedin, unique, sorted as numbers. The
union is taken as the providers give it: a record listed as citing itself, or later deleted, is not removed. A PMID
iCite does not hold counts as no iCite citers.
"""
import random, sys
from pathlib import Path
sys.path.append(str(Path(__file__).resolve().parent))  # append: ref/types.py must not hide the standard library
from common import ROOT, SEED, run
from _links import BANDS, citers, draw, ordered, write_probes

CELLS = [(5, 19, 3), (20, 99, 3), (100, 499, 2), (500, 3000, 2)]


def answer(item):
    return {"answer": {"pmids": ordered(citers([item["pmid"]])[item["pmid"]])}}


def generate():
    inputs = []
    for band in BANDS:
        need = [n for _, _, n in CELLS]
        for pmid, row in draw(random.Random(f"{SEED}-citing-{band[0]}"), band, ["citation_count"]):
            size = row["citation_count"] or 0
            cell = next((i for i, (low, high, _) in enumerate(CELLS) if low <= size <= high), None)
            if cell is None or not need[cell] or not 5 <= len(citers([pmid])[pmid]) <= 3000: continue
            need[cell] -= 1
            inputs.append({"pmid": pmid})
            if not any(need): break
    write_probes(ROOT / "probes" / "citing.jsonl", "citing", inputs)


if __name__ == "__main__": generate() if sys.argv[1] == "generate" else run(answer)
