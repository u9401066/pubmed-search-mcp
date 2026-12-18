"""Fetch title+abstract for large CLEF TAR 2017 topics (stopping-rule replay data).

Usage: python fetch_large_topics.py <qrel_content_test.txt> <qrel_abs_test.txt> <out.json>
"""
import json
import sys
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

TITLES = {
    "CD009372": "Computed tomography angiography or magnetic resonance angiography for detection of intracranial vascular malformations in patients with intracerebral haemorrhage",
    "CD009786": "Laparoscopy for diagnosing resectability of disease in patients with advanced ovarian cancer",
    "CD009647": "Clinical and physical signs for identification of impending and current water-loss dehydration in older people",
    "CD009185": "Procalcitonin, C-reactive protein, and erythrocyte sedimentation rate for the diagnosis of acute pyelonephritis in children",
    "CD008803": "Optic nerve head and fibre layer imaging for diagnosing glaucoma",
}
EUTILS = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/efetch.fcgi"


def qrels(path):
    rows = {}
    for line in open(path):
        p = line.split()
        if len(p) >= 4 and p[0] in TITLES:
            rows.setdefault(p[0], {})[p[2]] = int(p[3])
    return rows


def fetch(pmids):
    out = {}
    for i in range(0, len(pmids), 200):
        chunk = pmids[i : i + 200]
        data = urllib.parse.urlencode({"db": "pubmed", "retmode": "xml", "id": ",".join(chunk), "tool": "benchmark", "email": "benchmark@example.invalid"}).encode()
        for attempt in range(4):
            try:
                xml = urllib.request.urlopen(EUTILS, data=data, timeout=120).read()
                break
            except Exception as exc:  # noqa: BLE001
                print("retry", exc, file=sys.stderr)
                time.sleep(3 * (attempt + 1))
        root = ET.fromstring(xml)
        for art in root.iter("PubmedArticle"):
            pmid = art.findtext(".//MedlineCitation/PMID")
            title = "".join(art.find(".//ArticleTitle").itertext()) if art.find(".//ArticleTitle") is not None else ""
            abstract = " ".join("".join(n.itertext()) for n in art.findall(".//Abstract/AbstractText"))
            out[pmid] = (title, abstract)
        time.sleep(0.4)
    return out


content, abstract = qrels(sys.argv[1]), qrels(sys.argv[2])
topics = {}
for topic, labels in content.items():
    pmids = list(labels)
    texts = fetch(pmids)
    topics[topic] = {
        "title": TITLES[topic],
        "candidates": [
            {"pmid": p, "title": texts.get(p, ("", ""))[0], "abstract": texts.get(p, ("", ""))[1], "label": labels[p], "abstract_label": abstract.get(topic, {}).get(p, 0)}
            for p in pmids
        ],
    }
    print(topic, len(pmids), "fetched", len(texts), "includes", sum(labels.values()), file=sys.stderr)
json.dump({"topics": topics}, open(sys.argv[3], "w"))
