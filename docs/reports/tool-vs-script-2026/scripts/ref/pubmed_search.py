"""PubMed search helpers shared by ref/count.py, set.py, types.py, strategy.py and mesh.py (one ESearch client, one query sampler).

SEARCH. A query is sent to ESearch (db=pubmed) unchanged. `since`/`until` are publication years, both inclusive, sent
as datetype=pdat with mindate/maxdate, which PubMed runs as [Date - Publication] (print or electronic date). An open
end is 1000 or 3000, so records dated ahead of today stay in. A query PubMed only partly understands (a phrase absent from its
index, say) is answered with what PubMed returns; it is not repaired. A set over 9,999 is read by bisecting
on the create date [crdt], and every list is checked to be exactly as long as the count PubMed gives for it.

SAMPLING. `Sampler(family)` draws PMIDs uniformly from 1-43,200,000 (seed 20261224 plus the family name), reads them
with EFetch, and keeps records of 1975-2026 with a title and at least two MeSH headings that are not check tags. Each probe takes
the next record from five periods in turn (1975-89, 1990-99, 2000-09, 2010-19, 2020-26), so old and new topics weigh the
same. A query template then builds the query from that record's own headings, title words, journal, author and
substances, as a searcher starting from one known paper would.
"""
import os, random, re, sys, xml.etree.ElementTree as ET
sys.path.append(os.path.dirname(os.path.abspath(__file__)))  # at the end: ref/types.py must never hide the standard one
import common

LIMIT = 9999


def call(name, check, **params):
    """Parsed XML of one E-utility call; common.py also caches bodies that hold an error, so those are asked for again uncached."""
    error = None
    for attempt in range(5):
        if attempt == 0: body = common.eutils(name, retmode="xml", **params)
        else:
            body = common.fetch(f"https://eutils.ncbi.nlm.nih.gov/entrez/eutils/{name}.fcgi", {"tool": "lit-eval", "email": "benchmark@example.invalid", "retmode": "xml", **params}, post=True, cache=False)
        try:
            root = ET.fromstring(body)
            check(root)
            return root
        except (ET.ParseError, ValueError) as exc: error = exc
    raise RuntimeError(f"{name}: {error}")


def _check_search(root):
    problem = root.findtext("ERROR") or root.findtext("ErrorList/ERROR")
    if problem or not (root.findtext("Count") or "").isdigit(): raise ValueError(problem or "no Count in the answer")


def dates(since=None, until=None):
    return {} if since is None and until is None else {"datetype": "pdat", "mindate": str(since or 1000), "maxdate": str(until or 3000)}


def search(term, since=None, until=None, retmax=0, db="pubmed"):
    """(count, ids, root) of one ESearch."""
    root = call("esearch", _check_search, db=db, term=term, retmax=str(retmax), **dates(since, until))
    return int(root.findtext("Count")), [node.text for node in root.findall("IdList/Id")], root


def whole(term, since=None, until=None):
    """(count, every PMID in numeric order). Raises when the list cannot be made complete."""
    for _ in range(3):
        count, ids, _root = search(term, since, until, LIMIT)
        if count <= LIMIT: found = ids
        else:
            found = []
            _bisect(term, since, until, 1800 * 12, 2100 * 12 - 1, found)
        if len(set(found)) == count == len(found): return count, sorted(found, key=int)
    raise RuntimeError(f"PubMed says {count} but {len(set(found))} PMIDs were read")


def _bisect(term, since, until, low, high, found):
    span = f"{low // 12:04d}/{low % 12 + 1:02d}:{high // 12:04d}/{high % 12 + 1:02d}[crdt]"
    count, ids, _root = search(f"({term}) AND {span}", since, until, LIMIT)
    if count <= LIMIT: found += ids
    elif low == high: raise RuntimeError(f"over {LIMIT} records created in one month")
    else:
        middle = (low + high) // 2
        _bisect(term, since, until, low, middle, found); _bisect(term, since, until, middle + 1, high, found)


CHECK_TAGS = set("""humans|animals|male|female|adult|aged|aged, 80 and over|middle aged|young adult|adolescent|child|child, preschool|infant|
infant, newborn|pregnancy|mice|rats|time factors|in vitro techniques|follow-up studies|retrospective studies|prospective studies|treatment outcome|
risk factors|reproducibility of results""".replace("\n", "").split("|"))
STOP = set("""about above after against among analysis approach assessment associated association based because before being between both cases
characteristics clinical comparative comparison concerning considerations could current data determination different differences during effect effects
evaluation evidence experience factors first following found from further general have high human impact important improved including increased influence
investigation investigations into large level levels long method methods model models novel observations other outcome outcomes over patient patients
performance possible potential preliminary present presence problem problems properties recent related relationship report results review role several short some
special specific studies study such than that their therapy these they this those three through toward towards treatment type under update upon using
various very versus were what when where which while with within without your case series trial randomized controlled systematic meta-analysis""".split())
PERIODS = [(1975, 1989), (1990, 1999), (2000, 2009), (2010, 2019), (2020, 2026)]


def text(node): return re.sub(r"\s+", " ", "".join(node.itertext())).strip() if node is not None else ""


def article(node):
    """The parts of one PubmedArticle that a query can be built from."""
    year = re.search(r"(1[89]|20)\d\d", text(node.find(".//Journal/JournalIssue/PubDate")))
    headings = [(text(h.find("DescriptorName")), [text(q) for q in h.findall("QualifierName")]) for h in node.findall(".//MeshHeadingList/MeshHeading")]
    title = text(node.find(".//Article/ArticleTitle"))
    words, run, runs = [], [], []
    for token in re.findall(r"[A-Za-z][A-Za-z-]*|[^A-Za-z\s]+", title):
        plain = token.lower().strip("-")
        if len(plain) > 4 and plain not in STOP and re.fullmatch(r"[a-z]+(-[a-z]+)*", plain): run.append(plain); words.append(plain)
        else: runs.append(run); run = []
    runs.append(run)
    author = node.find(".//AuthorList/Author[LastName]")
    return {"pmid": node.findtext("MedlineCitation/PMID"), "year": int(year.group()) if year else 0, "title": title,
            "topics": [(name, quals) for name, quals in headings if name.lower() not in CHECK_TAGS and '"' not in name],
            "words": list(dict.fromkeys(words)), "phrases": [" ".join(r[i:i + 2]) for r in runs for i in range(len(r) - 1)],
            "journal": text(node.find(".//MedlineJournalInfo/MedlineTA")), "language": text(node.find(".//Article/Language")),
            "author": f"{author.findtext('LastName')} {author.findtext('Initials') or ''}".strip() if author is not None else "",
            "substances": [text(s) for s in node.findall(".//ChemicalList/Chemical/NameOfSubstance")]}


class Sampler:
    def __init__(self, family):
        self.rng = random.Random(f"{common.SEED}-{family}"); self.pool = {p: [] for p in PERIODS}; self.turn = 0

    def _fill(self):
        ids = [str(self.rng.randint(1, 43_200_000)) for _ in range(200)]
        def check(root):
            if root.tag != "PubmedArticleSet": raise ValueError(f"EFetch answered {root.tag}")
        for node in call("efetch", check, db="pubmed", id=",".join(ids)).findall("PubmedArticle"):
            item = article(node)
            for period in PERIODS:
                if period[0] <= item["year"] <= period[1] and len(item["topics"]) >= 2 and len(item["words"]) >= 2: self.pool[period].append(item)

    def next(self):
        period = PERIODS[self.turn % len(PERIODS)]; self.turn += 1
        while not self.pool[period]: self._fill()
        return self.pool[period].pop(0)

    def years(self, item, shape):
        """Publication-year limits around the record's own year. shape: 0 none, 1 both ends, 2 since only, 3 until only."""
        since, until = item["year"] - self.rng.randint(0, 10), min(2026, item["year"] + self.rng.randint(0, 10))
        return [{}, {"since": since, "until": until}, {"since": since}, {"until": until}][shape]


def stem(word): return word[:max(5, len(word) - 3)] + "*"


def topic(rng, item, n=1): return [f'"{name}"' for name, _ in rng.sample(item["topics"], n)]


def words(rng, item, n=2, longest=1):
    good = [w for w in item["words"] if len(w) >= longest]
    return rng.sample(good, n) if len(good) >= n else None


# Each template: (rng, record) -> query, or None when the record has no part of that kind.
def t_exploded(rng, a): return f"{topic(rng, a)[0]}[mh]"
def t_noexp(rng, a): return f"{topic(rng, a)[0]}[mh:noexp]"
def t_major(rng, a): h, k = topic(rng, a, 2); return f"{h}[majr] AND {k}[mh]"
def t_two_headings(rng, a): h, k = topic(rng, a, 2); return f"{h}[mh] AND {k}[mh:noexp]"
def t_block(rng, a):
    w = words(rng, a)
    if not a["phrases"] or not w: return None
    h, k = topic(rng, a, 2); return f'({h}[mh] OR "{rng.choice(a["phrases"])}"[tiab]) AND ({k}[mh] OR {w[0]}[tiab])'
def t_animals(rng, a):
    w = words(rng, a, 1, 8); return w and f"({topic(rng, a)[0]}[mh] OR {stem(w[0])}[tiab]) NOT (animals[mh] NOT humans[mh])"
def t_truncation(rng, a):
    w = words(rng, a, 2, 8); return w and f"{stem(w[0])}[tiab] AND {stem(w[1])}[tiab]"
def t_words(rng, a):
    w = words(rng, a, 3); return w and f"{w[0]}[tiab] AND ({w[1]}[tiab] OR {w[2]}[ti])"
def t_phrase(rng, a): return f'"{rng.choice(a["phrases"])}"[tiab]' if a["phrases"] else None
def t_untagged(rng, a): return " ".join(words(rng, a))
def t_qualifier(rng, a):
    pairs = [f'"{name}/{q}"[mh]' for name, quals in a["topics"] for q in quals]; return rng.choice(pairs) if pairs else None
def t_journal(rng, a): return f'{topic(rng, a)[0]}[mh] AND "{a["journal"]}"[ta]' if a["journal"] else None
def t_limits(rng, a): return f"{topic(rng, a)[0]}[mh] AND {words(rng, a, 1)[0]}[tw] AND humans[mh] AND {'english' if a['language'] == 'eng' else a['language']}[la]"
def t_date_inside(rng, a): return f"{topic(rng, a)[0]}[majr] AND {a['year'] - rng.randint(0, 5)}/01/01:{a['year']}/{rng.randint(1, 12):02d}/28[dp]"
def t_author(rng, a): return f'{a["author"]}[au] NOT {topic(rng, a)[0]}[mh]' if re.fullmatch(r"[A-Za-z' -]+ [A-Z]+", a["author"]) else None
def t_substance(rng, a): return f'"{rng.choice(a["substances"])}"[nm] AND {words(rng, a, 1)[0]}[tiab]' if a["substances"] else None
def t_proximity(rng, a): w = words(rng, a); return f'"{w[0]} {w[1]}"[tiab:~{rng.randint(2, 8)}]'
def t_abstract_not_type(rng, a): return f"{topic(rng, a)[0]}[mh] AND hasabstract NOT (letter[pt] OR editorial[pt] OR comment[pt])"
def t_nested(rng, a):
    w = words(rng, a, 2)
    h, k = topic(rng, a, 2); return f"(({h}[mh] AND {w[0]}[tiab]) OR ({k}[mh] AND {w[1]}[tiab])) NOT review[pt]"

TEMPLATES = [t_exploded, t_noexp, t_major, t_two_headings, t_block, t_animals, t_truncation, t_words, t_phrase, t_untagged,
             t_qualifier, t_journal, t_limits, t_date_inside, t_author, t_substance, t_proximity, t_abstract_not_type, t_nested]


def write(family, inputs):
    import json
    path = common.ROOT / "probes" / f"{family}.jsonl"
    lines = [json.dumps({"id": f"{family}-{i:03d}", "family": family, "input": value}, ensure_ascii=False) for i, value in enumerate(inputs, 1)]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8"); print(f"{path}: {len(lines)} probes")


def main(generate, answer):
    if len(sys.argv) == 2 and sys.argv[1] == "generate": generate()
    elif len(sys.argv) == 4 and sys.argv[1] == "answer": common.run(answer)
    else: sys.exit("usage: generate | answer IN.jsonl OUT.jsonl")
