"""Citation links shared by citing.py, refs.py and shared.py: NIH iCite and NCBI elink, read raw.

A provider that fails raises, so a probe is an error rather than a short list. elink sometimes answers HTTP 200 with
an <ERROR>, or with an empty LinkSet; both are asked again without the cache before they are believed.
"""
import json, time
import xml.etree.ElementTree as ET
from common import fetch

ICITE = "https://icite.od.nih.gov/api/pubs"
ELINK = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/elink.fcgi"
BANDS = [(1975, 1984, 1, 6_600_000), (1985, 1994, 2_800_000, 8_000_000), (1995, 2004, 7_500_000, 15_700_000),
         (2005, 2014, 15_300_000, 25_600_000), (2015, 2026, 25_000_000, 42_500_000)]  # years, PMID range that covers them


def icite(pmids, fields):
    """{pmid: record}; a PMID iCite does not hold is absent. At most 200 PMIDs a request (the URL has a size limit)."""
    out = {}
    for start in range(0, len(pmids), 200):
        params = {"pmids": ",".join(pmids[start:start + 200]), "fl": ",".join(["pmid", *fields])}
        for attempt in range(4):
            try:
                rows = json.loads(fetch(ICITE, params, cache=attempt == 0))["data"]
                break
            except (ValueError, KeyError) as exc:
                if attempt == 3: raise RuntimeError(f"iCite: {exc!r}")
                time.sleep(3)
        out.update({str(row["pmid"]): row for row in rows})
    return out


def _parse_elink(body, linkname):
    root = ET.fromstring(body)
    errors = [e.text for e in root.iter() if e.tag.upper() == "ERROR"]
    if errors or root.tag != "eLinkResult": raise ValueError(f"elink: {errors or root.tag}")
    out = {}
    for linkset in root.findall("LinkSet"):
        source = [e.text.strip() for e in linkset.findall("IdList/Id")]
        if len(source) != 1: raise ValueError(f"elink: LinkSet for {source}")
        out[source[0]] = [e.text.strip() for block in linkset.findall("LinkSetDb")
                          if block.findtext("LinkName") == linkname for e in block.findall("Link/Id")]
    return out


def elink(pmids, linkname):
    """{pmid: [linked pmids in the provider's order]}, one LinkSet per input PMID."""
    params = {"tool": "lit-eval", "email": "benchmark@example.invalid", "dbfrom": "pubmed", "db": "pubmed",
              "linkname": linkname, "retmode": "xml", "id": pmids}
    good, last = [], None
    for attempt in range(6):
        try:
            got = _parse_elink(fetch(ELINK, params, post=True, cache=attempt == 0), linkname)
            if set(got) != set(pmids): raise ValueError(f"elink answered for {sorted(got)}")
        except (ValueError, ET.ParseError) as exc:
            last = exc; time.sleep(3); continue
        good.append(got)
        if all(got.values()) or len(good) == 2: break
    if not good: raise RuntimeError(f"{last}")
    return {p: max((g[p] for g in good), key=len) for p in pmids}


def linked(pmids, icite_field, linkname):
    """{pmid: set of PMIDs}: iCite and elink together."""
    left, right = icite(pmids, [icite_field]), elink(pmids, linkname)
    return {p: {str(x) for x in (left.get(p, {}).get(icite_field) or [])} | set(right[p]) for p in pmids}


def references(pmids): return linked(pmids, "references", "pubmed_pubmed_refs")
def citers(pmids): return linked(pmids, "cited_by", "pubmed_pubmed_citedin")
def ordered(pmids): return sorted(pmids, key=int)


def draw(rng, band, fields, limit=200):
    """Endless iCite records of random PMIDs whose iCite year is inside the band, in the order drawn."""
    first, last, low, high = band
    seen = set()
    for _ in range(limit):
        block = [str(rng.randint(low, high)) for _ in range(200)]
        rows = icite(block, ["year", *fields])
        for pmid in block:
            row = rows.get(pmid)
            if pmid in seen or not row or not first <= (row.get("year") or 0) <= last: continue
            seen.add(pmid)
            yield pmid, row
    raise RuntimeError(f"no more candidates in {band}")


def write_probes(path, family, inputs):
    with open(path, "w", encoding="utf-8") as out:
        for n, item in enumerate(inputs, 1):
            out.write(json.dumps({"id": f"{family}-{n:03d}", "family": family, "input": item}, ensure_ascii=False) + "\n")
