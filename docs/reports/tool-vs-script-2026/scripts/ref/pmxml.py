"""Shared by records, status, metrics, refcheck, quotes: raw PubMed XML -> fields, and the sampling rules.

Sampling. `Pool(rng, n)` draws n integers uniformly from 1..43,234,803 (the highest PMID on 2026-12-24), fetches
them, keeps records whose publication year is 1975-2026, and hands them out one publication year after another
(shuffled years), so every year has the same weight. `Stratum(rng, term)` draws a random year in a stated range,
searches `term AND year[dp]` (a random month of it if the year holds over 9,998) and hands out random hits.
"""
import json, re, sys, unicodedata
import xml.etree.ElementTree as ET
from common import eutils, fetch

HIGHEST_PMID = 43234803
YEARS = range(1975, 2027)

# ---------------------------------------------------------------- requests

def checked(name, valid, **params):
    """eutils() that asks again, past the cache, while the body is an error or cut short (common.fetch caches any 200)."""
    body = eutils(name, **params)
    for _ in range(4):
        try:
            result = valid(body)
            if result is not None: return result
        except (ET.ParseError, ValueError, KeyError): pass
        body = fetch(f"https://eutils.ncbi.nlm.nih.gov/entrez/eutils/{name}.fcgi",
                     {"tool": "lit-eval", "email": "benchmark@example.invalid", **params}, post=True, cache=False)
    result = valid(body)
    if result is None: raise RuntimeError(f"{name}: {body[:200]!r}")
    return result

def esearch(term, retmax=20, retstart=0):
    """(count, [pmid]) in PubMed's default order (newest first). NCBI serves only the first 9,999."""
    def valid(body):
        data = json.loads(body, strict=False)["esearchresult"]
        return None if "ERROR" in data or "count" not in data else (int(data["count"]), data["idlist"])
    return checked("esearch", valid, db="pubmed", term=term, retmode="json", retmax=retmax, retstart=retstart)

def efetch(pmids):
    """{pmid: element} for PubmedArticle and PubmedBookArticle; PMIDs that PubMed does not hold are absent."""
    found = {}
    for start in range(0, len(pmids), 200):
        chunk = pmids[start:start + 200]
        def valid(body):
            root = ET.fromstring(body)
            return root if root.tag == "PubmedArticleSet" else None
        for element in checked("efetch", valid, db="pubmed", id=",".join(chunk), retmode="xml"):
            node = element.find("MedlineCitation/PMID") if element.tag == "PubmedArticle" else element.find("BookDocument/PMID")
            if node is not None: found[node.text.strip()] = element
    return found

# ---------------------------------------------------------------- fields

def clean(value):
    value = " ".join((value or "").split())
    return value or None

def text(node):
    """All text of a node, inline markup (<i>, <sub>, MathML) dropped."""
    return None if node is None else clean("".join(node.itertext()))

def norm(value):
    """SPEC: NFKC, whitespace collapsed, lower case."""
    return " ".join(unicodedata.normalize("NFKC", value or "").split()).lower()

def is_book(element): return element.tag == "PubmedBookArticle"

def year_of(node):
    """Year of a PubDate/ArticleDate; in a MedlineDate ('1998 Dec-1999 Jan') the first year."""
    if node is None: return None
    match = re.search(r"\b(1[5-9]|20)\d\d\b", node.findtext("Year") or node.findtext("MedlineDate") or "")
    return int(match.group()) if match else None

def article_id(element, kind):
    """An id of the record itself (the ArticleIdLists inside ReferenceList belong to cited works)."""
    for path in ("PubmedData/ArticleIdList", "BookDocument/ArticleIdList", "PubmedBookData/ArticleIdList"):
        for node in element.findall(f"{path}/ArticleId"):
            if node.get("IdType") == kind and clean(node.text): return clean(node.text)
    return None

def authors(element):
    """[(last or None, initials or None, collective or None)] in order, ValidYN='N' forms left out."""
    if is_book(element):
        lists = [n for n in element.findall("BookDocument/AuthorList") + element.findall("BookDocument/Book/AuthorList")
                 if (n.get("Type") or "authors") == "authors"]
    else: lists = element.findall("MedlineCitation/Article/AuthorList")
    out = []
    for node in (lists[0].findall("Author") if lists else []):
        if node.get("ValidYN", "Y") == "N": continue
        # Some books (CADTH) open the list with the heading "Authors" as a CollectiveName.
        if text(node.find("CollectiveName")) == "Authors": continue
        out.append((text(node.find("LastName")), text(node.find("Initials")), text(node.find("CollectiveName"))))
    return out

def record(pmid, element):
    """The `records` answer for one PMID; see records.py for the reading of each field."""
    out = dict.fromkeys(("pmid", "title", "journal", "year", "doi", "pmcid", "volume", "issue", "pages", "first_author_last"))
    out["pmid"] = pmid
    if element is None: return out
    out["doi"] = article_id(element, "doi")
    pmc = re.match(r"PMC\d+", article_id(element, "pmc") or "", re.I)
    out["pmcid"] = pmc.group().upper() if pmc else None
    people = authors(element)
    if people: out["first_author_last"] = people[0][0] or people[0][2]
    if is_book(element):
        document = element.find("BookDocument"); book = document.find("Book")
        out["title"] = text(document.find("ArticleTitle")) or text(book.find("BookTitle"))
        out["year"] = year_of(book.find("PubDate"))
        out["volume"] = text(book.find("Volume"))
        pagination = document.find("Pagination")
    else:
        article = element.find("MedlineCitation/Article"); issue = article.find("Journal/JournalIssue")
        out["title"] = text(article.find("ArticleTitle")) or text(article.find("VernacularTitle"))
        out["journal"] = text(article.find("Journal/ISOAbbreviation")) or text(element.find("MedlineCitation/MedlineJournalInfo/MedlineTA"))
        out["year"] = year_of(issue.find("PubDate")) or year_of(article.find("ArticleDate"))
        out["volume"], out["issue"] = text(issue.find("Volume")), text(issue.find("Issue"))
        pagination = article.find("Pagination")
        if not out["doi"]:
            for node in article.findall("ELocationID"):
                if node.get("EIdType") == "doi" and node.get("ValidYN", "Y") == "Y": out["doi"] = clean(node.text); break
    if pagination is not None:
        first, last = text(pagination.find("StartPage")), text(pagination.find("EndPage"))
        out["pages"] = text(pagination.find("MedlinePgn")) or (f"{first}-{last}" if first and last else first)
    return out

def relations(element):
    """{RefType: [pmid or None]} from CommentsCorrectionsList."""
    out = {}
    for node in element.findall("MedlineCitation/CommentsCorrectionsList/CommentsCorrections"):
        out.setdefault(node.get("RefType"), []).append(clean(node.findtext("PMID")))
    return out

def publication_types(element): return {text(node) for node in element.iter("PublicationType")}

def abstract(element):
    """[(label or None, text)] of the main abstract."""
    path = "BookDocument/Abstract/AbstractText" if is_book(element) else "MedlineCitation/Article/Abstract/AbstractText"
    return [(clean(node.get("Label")), text(node)) for node in element.findall(path) if text(node)]

# ---------------------------------------------------------------- sampling

class Pool:
    def __init__(self, rng, size):
        self.rng, self.elements, self.by_year = rng, {}, {year: [] for year in YEARS}
        draws = [str(n) for n in rng.sample(range(1, HIGHEST_PMID + 1), size)]
        found = efetch(draws)
        for pmid in draws:
            if pmid not in found: continue
            year = record(pmid, found[pmid])["year"]
            if year in self.by_year: self.elements[pmid] = found[pmid]; self.by_year[year].append(pmid)
        self.used, self.queue = set(), []

    def take(self, wanted=lambda element: True):
        """Next unused PMID that satisfies `wanted`, going round the years; None when there is no such record left."""
        for _ in range(2 * len(YEARS)):
            if not self.queue: self.queue = self.rng.sample(list(YEARS), len(YEARS))
            for pmid in self.by_year[self.queue.pop()]:
                if pmid not in self.used and wanted(self.elements[pmid]): self.used.add(pmid); return pmid
        return None

class Stratum:
    def __init__(self, rng, term, first=1975, last=2026, batch=3):
        self.rng, self.term, self.span, self.batch, self.ready = rng, term, (first, last), batch, []

    def take(self, used):
        for _ in range(300):
            while self.ready:
                pmid = self.ready.pop()
                if pmid not in used: used.add(pmid); return pmid
            year = self.rng.randint(*self.span); term = f"({self.term}) AND {year}[dp]"
            count, ids = esearch(term, 9998)
            if count > 9998: _, ids = esearch(f"({self.term}) AND {year}/{self.rng.randint(1, 12):02d}[dp]", 9998)
            self.ready = self.rng.sample(ids, min(self.batch, len(ids)))
        raise RuntimeError(f"nothing left for {self.term}")

def write_jsonl(path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows), encoding="utf-8")
