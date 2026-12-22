"""Rank real screening agents' exclusions by likeness to their includes, and see where the missed studies land.

Usage: python second_look.py <decisions.json> <qrel_content_test.txt> <qrel_abs_test.txt> <out.json>
Calls no model. Titles and abstracts of the decided records come from PubMed. The qrels are the pinned
CLEF TAR 2017 files that docs/reports/r5-2026/scripts/run_all.sh downloads.
"""

import json
import sys
import time

import httpx
from defusedxml import ElementTree

from pubmed_search.application.deciders.text_models import fit_logistic, predict_logistic, tfidf_matrix, tokenize

EFETCH = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/efetch.fcgi"
FOLDS = 10
DEPTHS = (10, 20, 30, 50)


def qrels(path):
    rows = {}
    for line in open(path, encoding="utf-8"):
        parts = line.split()
        if len(parts) >= 4 and parts[3] == "1":
            rows.setdefault(parts[0], set()).add(parts[2])
    return rows


def fetch(pmids):
    out = {}
    for start in range(0, len(pmids), 200):
        form = {"db": "pubmed", "retmode": "xml", "id": ",".join(pmids[start : start + 200]), "tool": "benchmark"}
        root = ElementTree.fromstring(httpx.post(EFETCH, data=form, timeout=120).raise_for_status().content)
        for article in root.iter("PubmedArticle"):
            title = article.find(".//ArticleTitle")
            text = ["".join(title.itertext()) if title is not None else ""]
            text += ["".join(node.itertext()) for node in article.findall(".//Abstract/AbstractText")]
            out[article.findtext(".//MedlineCitation/PMID")] = " ".join(text)
        time.sleep(0.4)
    return out


def rank_exclusions(included, excluded, texts):
    """Cross-fitted: the model that scores an exclusion never saw that exclusion's own decision."""
    pmids = sorted([*included, *excluded], key=int)
    chosen = set(included)
    matrix = tfidf_matrix([tokenize(texts.get(pmid, "")) for pmid in pmids])
    rows = [index for index, pmid in enumerate(pmids) if pmid not in chosen]
    scores = {}
    for fold in range(FOLDS):
        held = rows[fold::FOLDS]
        train = [index for index in range(len(pmids)) if index not in set(held)]
        model = fit_logistic(matrix.take(train), [int(pmids[index] in chosen) for index in train])
        for index, score in zip(held, predict_logistic(matrix.take(held), model), strict=True):
            scores[pmids[index]] = float(score)
    return sorted(scores, key=lambda pmid: (-scores[pmid], int(pmid)))


decisions_path, content_path, abstract_path, out_path = sys.argv[1:]
runs = json.load(open(decisions_path, encoding="utf-8"))["runs"]
content, abstract = qrels(content_path), qrels(abstract_path)
texts = fetch(sorted({pmid for run in runs for key in ("include", "exclude") for pmid in run[key]}, key=int))
results = []
for run in runs:
    order = rank_exclusions(run["include"], run["exclude"], texts)
    place = {pmid: position for position, pmid in enumerate(order, 1)}
    final = {pmid: place[pmid] for pmid in order if pmid in content[run["topic"]]}
    abstract_level = [place[pmid] for pmid in order if pmid in abstract[run["topic"]]]
    results.append(
        {
            "run": run["run"],
            "topic": run["topic"],
            "included": len(run["include"]),
            "excluded": len(order),
            "missed_final_includes": final,
            "missed_abstract_includes": len(abstract_level),
            "abstract_found_within": {str(d): sum(p <= d for p in abstract_level) for d in DEPTHS},
        }
    )
misses = [(position, row["excluded"]) for row in results for position in row["missed_final_includes"].values()]
summary = {
    "runs": len(results),
    "missed_final_includes": len(misses),
    "distinct_missed_studies": len({pmid for row in results for pmid in row["missed_final_includes"]}),
    "found_within": {str(d): sum(position <= d for position, _ in misses) for d in DEPTHS},
    "expected_at_random": {str(d): round(sum(d / total for _, total in misses), 2) for d in DEPTHS},
}
json.dump({"folds": FOLDS, "summary": summary, "runs": results}, open(out_path, "w", encoding="utf-8"), indent=1)
print(json.dumps(summary))
