"""Fetch evaluation data for both decision points.

Part A (screening): CLEF TAR 2017 test qrels (content level) + topic titles, deterministic
topic selection, PubMed efetch of all candidate PMIDs.
Part B (study design): ESearch (relevance order) for three topics, efetch, first N records
with an abstract per topic.

Network: NCBI E-utilities only, <= 3 requests/second, tool=pubmed-search-mcp-eval.
`email` is sent only if NCBI_EMAIL is already set in the environment.

Usage: python -I fetch_data.py <eval_root>
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import sys
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path

ROOT = Path(sys.argv[1]).resolve()
RAW = ROOT / "data" / "raw"
DATA = ROOT / "data"
QRELS = RAW / "qrel_content_test.txt"
QRELS_SHA = "cfe6a968968e3199a43b7974a29ad887a891c00113146414bdfb572fb5ba59f9"
TOPICS_DIR = RAW / "tar_repo" / "2017-TAR" / "testing" / "topics"
EUTILS = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/"
TOOL = "pubmed-search-mcp-eval"
EMAIL = os.environ.get("NCBI_EMAIL") or None
MIN_INTERVAL = 0.4  # seconds between requests (< 3 req/s)

MAX_CANDIDATES = 1500
MIN_INCLUDED = 5
TARGET_TOTAL = 4000

B_TOPICS = ["remimazolam", "ketamine depression", "sepsis biomarkers"]
B_PER_TOPIC = 300
B_ESEARCH_RETMAX = 900

_last = [0.0]


def _get(endpoint: str, params: dict) -> bytes:
    params = dict(params, tool=TOOL)
    if EMAIL:
        params["email"] = EMAIL
    wait = MIN_INTERVAL - (time.monotonic() - _last[0])
    if wait > 0:
        time.sleep(wait)
    data = urllib.parse.urlencode(params).encode()
    for attempt in range(5):
        _last[0] = time.monotonic()
        try:
            req = urllib.request.Request(EUTILS + endpoint, data=data, method="POST")
            with urllib.request.urlopen(req, timeout=120) as resp:
                return resp.read()
        except Exception as exc:  # noqa: BLE001
            print(f"  retry {attempt + 1} {endpoint}: {exc}", flush=True)
            time.sleep(2 * (attempt + 1))
    raise RuntimeError(f"failed {endpoint}")


def _text(el) -> str:
    return " ".join("".join(el.itertext()).split()) if el is not None else ""


def parse_efetch(xml_bytes: bytes) -> dict[str, dict]:
    root = ET.fromstring(xml_bytes)
    out: dict[str, dict] = {}
    for art in root.iter("PubmedArticle"):
        mc = art.find("MedlineCitation")
        pmid = mc.findtext("PMID")
        a = mc.find("Article")
        title = _text(a.find("ArticleTitle"))
        parts = []
        for ab in a.findall("Abstract/AbstractText"):
            label = ab.get("Label")
            txt = _text(ab)
            if txt:
                parts.append(f"{label}: {txt}" if label else txt)
        pts = [_text(p) for p in a.findall("PublicationTypeList/PublicationType")]
        mesh = []
        for mh in mc.findall("MeshHeadingList/MeshHeading"):
            d = _text(mh.find("DescriptorName"))
            quals = [_text(q) for q in mh.findall("QualifierName")]
            mesh.append(d)
            mesh.extend(f"{d}/{q}" for q in quals)
        out[pmid] = {
            "pmid": pmid,
            "title": title,
            "abstract": " ".join(parts),
            "publication_types": pts,
            "mesh_terms": mesh,
            "medline_status": mc.get("Status"),
            "year": mc.findtext("Article/Journal/JournalIssue/PubDate/Year") or "",
        }
    for book in root.iter("PubmedBookArticle"):
        bd = book.find("BookDocument")
        pmid = bd.findtext("PMID")
        title = _text(bd.find("ArticleTitle")) or _text(bd.find("Book/BookTitle"))
        parts = [_text(ab) for ab in bd.findall("Abstract/AbstractText") if _text(ab)]
        out[pmid] = {"pmid": pmid, "title": title, "abstract": " ".join(parts),
                     "publication_types": [_text(p) for p in bd.findall("PublicationType")],
                     "mesh_terms": [], "medline_status": "book", "year": ""}
    return out


def efetch_all(pmids: list[str], cache_dir: Path) -> dict[str, dict]:
    cache_dir.mkdir(parents=True, exist_ok=True)
    records: dict[str, dict] = {}
    for i in range(0, len(pmids), 200):
        batch = pmids[i:i + 200]
        key = hashlib.sha256(",".join(batch).encode()).hexdigest()[:16]
        f = cache_dir / f"efetch_{i // 200:04d}_{key}.xml"
        if not f.exists():
            xml = _get("efetch.fcgi", {"db": "pubmed", "retmode": "xml", "id": ",".join(batch)})
            f.write_bytes(xml)
            print(f"  efetch batch {i // 200} ({len(batch)} ids) -> {len(xml)} bytes", flush=True)
        records.update(parse_efetch(f.read_bytes()))
    return records


def part_a() -> dict:
    sha = hashlib.sha256(QRELS.read_bytes()).hexdigest()
    assert sha == QRELS_SHA, f"qrels sha256 mismatch: {sha}"
    order: dict[str, list[tuple[str, int]]] = {}
    for line in QRELS.read_text().splitlines():
        if not line.strip():
            continue
        topic, _, pmid, rel = line.split()
        order.setdefault(topic, []).append((pmid, int(rel)))
    titles = {}
    for f in sorted(TOPICS_DIR.iterdir()):
        txt = f.read_text(encoding="utf-8", errors="replace")
        t = re.search(r"Topic:\s*(\S+)", txt).group(1)
        ti = re.search(r"Title:\s*(.+)", txt).group(1).strip()
        titles[t] = {"title": ti, "file": f"2017-TAR/testing/topics/{f.name}"}
    stats = {t: {"n": len(v), "n_inc": sum(r for _, r in v)} for t, v in order.items()}
    eligible = [t for t in sorted(order) if stats[t]["n"] <= MAX_CANDIDATES and stats[t]["n_inc"] >= MIN_INCLUDED]
    chosen, total = [], 0
    for t in eligible:
        if total >= TARGET_TOTAL:
            break
        chosen.append(t)
        total += stats[t]["n"]
    # held-out calibration topics for laya_calibrated: every non-chosen topic with <= 1500 candidates
    # and >= 3 includes, lexical order. Used ONLY for temperature fitting, never for evaluation.
    calib = [t for t in sorted(order) if t not in chosen and stats[t]["n"] <= MAX_CANDIDATES and stats[t]["n_inc"] >= 3]
    pmids = []
    seen = set()
    for t in chosen + calib:
        for p, _ in order[t]:
            if p not in seen:
                seen.add(p)
                pmids.append(p)
    recs = efetch_all(pmids, RAW / "efetch_clef")
    topics = {}
    for t in chosen + calib:
        cands = []
        for p, r in order[t]:
            rec = recs.get(p)
            cands.append({"pmid": p, "label": r, "found": rec is not None,
                          "title": rec["title"] if rec else "", "abstract": rec["abstract"] if rec else ""})
        topics[t] = {"title": titles[t]["title"], "topic_file": titles[t]["file"], "candidates": cands,
                     "n": len(cands), "n_inc": sum(c["label"] for c in cands),
                     "n_not_found": sum(not c["found"] for c in cands),
                     "n_missing_abstract": sum(c["found"] and not c["abstract"] for c in cands),
                     "n_inc_missing_abstract": sum(c["found"] and not c["abstract"] and c["label"] for c in cands),
                     "role": "eval" if t in chosen else "calibration_holdout"}
    meta = {"qrels_sha256": sha, "selection_rule": (
        f"topics with <= {MAX_CANDIDATES} candidate PMIDs and >= {MIN_INCLUDED} included (content-level qrels), "
        f"lexical order, added until total candidates >= {TARGET_TOTAL} or eligible topics run out"),
        "eligible": eligible, "chosen": chosen, "total_candidates": sum(stats[t]["n"] for t in chosen),
        "calibration_topics": calib, "calibration_rule": "all non-chosen topics with <= 1500 candidates and >= 3 "
        "included, lexical order (used only to fit laya temperature)", "all_topic_stats": stats, "titles": titles,
        "n_unique_pmids_fetched": len(pmids), "n_records_returned": len(recs)}
    return {"meta": meta, "topics": topics}


def part_b() -> dict:
    out = {"meta": {"topics": B_TOPICS, "per_topic": B_PER_TOPIC, "esearch_retmax": B_ESEARCH_RETMAX,
                    "rule": "ESearch db=pubmed sort=relevance, efetch in that order, keep first N with non-empty abstract"},
           "topics": {}}
    for q in B_TOPICS:
        js = json.loads(_get("esearch.fcgi", {"db": "pubmed", "term": q, "sort": "relevance",
                                               "retmax": B_ESEARCH_RETMAX, "retmode": "json"}))
        ids = js["esearchresult"]["idlist"]
        count = js["esearchresult"]["count"]
        recs = efetch_all(ids, RAW / ("efetch_b_" + re.sub(r"\W+", "_", q)))
        kept = []
        n_no_abs = 0
        for p in ids:
            r = recs.get(p)
            if r is None:
                continue
            if not r["abstract"]:
                n_no_abs += 1
                continue
            kept.append(r)
            if len(kept) >= B_PER_TOPIC:
                break
        out["topics"][q] = {"esearch_count": count, "n_ids": len(ids), "records": kept,
                            "n_skipped_no_abstract": n_no_abs}
        print(f"B {q}: count={count} kept={len(kept)} skipped_no_abstract={n_no_abs}", flush=True)
    return out


if __name__ == "__main__":
    a = part_a()
    (DATA / "clef_topics.json").write_text(json.dumps(a, indent=1))
    print("A chosen", a["meta"]["chosen"], a["meta"]["total_candidates"], "calib", a["meta"]["calibration_topics"])
    for t, v in a["topics"].items():
        print(t, v["n"], v["n_inc"], "not_found", v["n_not_found"], "no_abs", v["n_missing_abstract"],
              "inc_no_abs", v["n_inc_missing_abstract"])
    b = part_b()
    (DATA / "design_records.json").write_text(json.dumps(b, indent=1))
    print("email used:", bool(EMAIL))
