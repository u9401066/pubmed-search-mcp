"""refs: the PubMed records in one article's reference list.

Sampling rule (seed 20261224): five publication-year bands (1975-84, 1985-94, 1995-2004, 2005-14, 2015-26), 8 probes
each. In a band, PMIDs are drawn uniformly from a range that covers its years; the first ones that fill the cells
0 (1), 1-9 (1), 10-29 (2), 30-79 (2) and 80 or more (2) references are kept, in the order drawn. Size and year are
iCite's; "0" also asks that elink lists none, so its right answer is an empty list.

Answer: {"pmids": [...]} = union of iCite references and elink pubmed_pubmed_refs, unique, sorted as numbers, as the
providers give it. References without a PMID are outside the family.
"""
import random, sys
from pathlib import Path
sys.path.append(str(Path(__file__).resolve().parent))  # append: ref/types.py must not hide the standard library
from common import ROOT, SEED, run
from _links import BANDS, draw, ordered, references, write_probes

CELLS = [(0, 0, 1), (1, 9, 1), (10, 29, 2), (30, 79, 2), (80, 10**6, 2)]


def answer(item):
    return {"answer": {"pmids": ordered(references([item["pmid"]])[item["pmid"]])}}


def generate():
    inputs = []
    for band in BANDS:
        need = [n for _, _, n in CELLS]
        for pmid, row in draw(random.Random(f"{SEED}-refs-{band[0]}"), band, ["references"]):
            cell = next(i for i, (low, high, _) in enumerate(CELLS) if low <= len(row["references"] or []) <= high)
            if not need[cell] or (cell == 0 and references([pmid])[pmid]): continue
            need[cell] -= 1
            inputs.append({"pmid": pmid})
            if not any(need): break
    write_probes(ROOT / "probes" / "refs.jsonl", "refs", inputs)


if __name__ == "__main__": generate() if sys.argv[1] == "generate" else run(answer)
