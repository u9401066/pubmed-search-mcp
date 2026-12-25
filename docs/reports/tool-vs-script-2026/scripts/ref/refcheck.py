"""refcheck: 60 probes of 5 references as strings -> the PMID each one means and the one field that is wrong.

Sampling rule (seed 20261224). 270 real articles: random PMIDs, every publication year 1975-2026 with equal weight,
kept if they have a personal first author, a volume, a first page, a title of at least five words that no other
PubMed record carries, and an original (not translated) title. 150 of them get one planted error, 30 each in year
(1-9 years off, never the year of the electronic or print date), volume, first page, journal (the name of another
journal in the sample) and first author (the surname of another author in the sample). 30 references are invented: a
title built from random MeSH headings that no PubMed record carries, with a random author, journal, year, volume and
pages. The order is random; each reference is written in one of six styles drawn at random: vancouver, vancouver with
DOI, apa, mla, nature, harvard. What was planted is in ref/expected/refcheck.jsonl.

How the answer is found. The string is split by the patterns of the six styles. PubMed is searched for the title
words; if that finds nothing, for the DOI, then for journal + volume + page, author + year + volume, author + volume + page and
year + volume + page. A record is the cited work if its title is the same (letters and digits only) or at least 0.9 alike.
Of several, the one with the fewest differing fields wins. No such record: pmid null, wrong_field null.

Reading of the fields: a field is wrong only if no form of it in PubMed fits.
- year: year of the journal issue or of the electronic publication.   - volume: same letters and digits.
- first_page: the page before the dash (MedlinePgn or StartPage).
- journal: ISO abbreviation, MEDLINE abbreviation, or full title with or without its subtitle.
- first_author: surname of the first listed author (accents ignored), or the group's name.
wrong_field is one of year, volume, first_page, journal, first_author, or null. Should two differ, both are given with
a comma; if three or more differ the record is taken for another work with the same title.
"""
import difflib, random, re, sys, unicodedata
from pathlib import Path
sys.path.append(str(Path(__file__).resolve().parent))
from common import ROOT, SEED, run
from pmxml import Pool, authors, efetch, esearch, is_book, record, text, write_jsonl, year_of

FAMILY, PROBES = "refcheck", 60
FIELDS = ("year", "volume", "first_page", "journal", "first_author")
STYLES = ("vancouver", "vancouver_doi", "apa", "mla", "nature", "harvard")

def bare(value):
    """Letters and digits only, accents off, lower case."""
    value = unicodedata.normalize("NFKD", value or "")
    return "".join(c for c in value if c.isalnum()).lower()

# ---------------------------------------------------------------- PubMed's forms of each field

def forms(element):
    article = element.find("MedlineCitation/Article"); issue = article.find("Journal/JournalIssue"); out = record("", element)
    full = text(article.find("Journal/Title")) or ""
    pages = {re.split(r"[-,;:\s]", p)[0] for p in (out["pages"], text(article.find("Pagination/StartPage"))) if p}
    return {"year": {str(y) for y in [year_of(issue.find("PubDate"))] + [year_of(d) for d in article.findall("ArticleDate")] if y},
            "volume": {bare(out["volume"])}, "first_page": {bare(p) for p in pages},
            "journal": {bare(j) for j in (out["journal"], text(element.find("MedlineCitation/MedlineJournalInfo/MedlineTA")), full, short(full)) if j},
            "first_author": {bare(out["first_author_last"])}}

def short(title):
    """'Cancer biology : official journal of ...' -> 'Cancer biology'; '(Clinical research ed.)' off."""
    return re.sub(r"\s*\([^)]*\)$", "", re.split(r"\s+[:=]\s+", title)[0]).strip().rstrip(".")

# ---------------------------------------------------------------- writing and reading the styles

def dotted(initials): return " ".join(f"{c}." for c in initials)

def write(ref, style):
    people, title = ref["authors"], ref["title"] if ref["title"][-1] in ".?!" else ref["title"] + "."
    pages = ref["first_page"] + (f"-{ref['last_page']}" if ref["last_page"] else ""); dash = pages.replace("-", "\u2013")
    issue = f"({ref['issue']})" if ref["issue"] else ""; year, volume = ref["year"], ref["volume"]
    if style.startswith("vancouver"):
        names = ", ".join(f"{l} {i}" for l, i in people[:6]) + (", et al" if len(people) > 6 else "")
        return f"{names}. {title} {ref['iso']}. {year};{volume}{issue}:{pages}." + (f" doi: {ref['doi']}" if style.endswith("doi") and ref["doi"] else "")
    if style == "apa":
        names = [f"{l}, {dotted(i)}" for l, i in people]
        names = f"{', '.join(names[:19])}, . . . {names[-1]}" if len(names) > 20 else names[0] if len(names) == 1 else f"{', '.join(names[:-1])}, & {names[-1]}"
        return f"{names} ({year}). {title} {ref['full']}, {volume}{issue}, {dash}."
    if style == "mla":
        l, i = people[0]; names = f"{l}, {dotted(i)}"
        if len(people) == 2: names += f", and {dotted(people[1][1])} {people[1][0]}."
        elif len(people) > 2: names += ", et al."
        number = f" no. {ref['issue']}," if ref["issue"] else ""
        return f"{names} \u201c{title}\u201d {ref['full']}, vol. {volume},{number} {year}, {'pp' if ref['last_page'] else 'p'}. {pages}."
    if style == "nature":
        names = [f"{l}, {dotted(i)}" for l, i in people]
        names = f"{names[0]} et al." if len(names) > 5 else names[0] if len(names) == 1 else f"{', '.join(names[:-1])} & {names[-1]}"
        return f"{names} {title} {ref['iso']} {volume}, {dash} ({year})."
    names = [f"{l} {i}" for l, i in people]
    names = f"{names[0]} et al." if len(names) > 3 else names[0] if len(names) == 1 else f"{', '.join(names[:-1])} and {names[-1]}"
    return f"{names} ({year}) '{title.rstrip('.')}', {ref['full']}, {volume}{issue}, {'pp' if ref['last_page'] else 'p'}. {pages}."

_PAGES = r"(?P<first_page>\w+)(?:[-\u2013]\w+)?"
_NAME = r"[^,]+, (?:\w\. ?)+"
PATTERNS = [re.compile(p) for p in (
    # mla
    r"^(?P<first_author>[^,]+), .*?\u201c(?P<title>.+)\u201d (?P<journal>.+), vol\. (?P<volume>[^,]+),(?: no\. .+?,)? (?P<year>\d{4}), pp?\. " + _PAGES + r"\.$",
    # harvard
    r"^(?P<first_author>.+?) \w+(?:,| and | et al\.| \().*?\(?(?P<year>\d{4})\) '(?P<title>.+)', (?P<journal>.+), (?P<volume>[^,(]+)(?:\([^,]+\))?, pp?\. " + _PAGES + r"\.$",
    # apa
    r"^(?P<first_author>[^,]+), .+? \((?P<year>\d{4})\)\. (?P<title>.+[.?!]) (?P<journal>[^.?!]+), (?P<volume>[^,(]+)(?:\([^,]+\))?, " + _PAGES + r"\.$",
    # vancouver
    r"^(?P<first_author>[^,.]+) \w+(?:, [^.]+)?\. (?P<title>.+[.?!]) (?P<journal>[^.?!]+)\. (?P<year>\d{4});(?P<volume>[^:(]+)(?:\([^:]+\))?:" + _PAGES + r"\.(?: doi: (?P<doi>\S+))?$",
    # nature
    r"^(?P<first_author>[^,]+), (?:\w\. ?)+(?:et al\. |(?:, " + _NAME + r")*& " + _NAME + r")?(?P<title>.+[.?!]) (?P<journal>[^.?!]+) (?P<volume>\S+), " + _PAGES + r" \((?P<year>\d{4})\)\.$",
)]

def read(reference):
    for pattern in PATTERNS:
        match = pattern.match(reference)
        if match: return match.groupdict()
    raise ValueError(f"style not recognised: {reference}")

# ---------------------------------------------------------------- finding the work

COMMON = set("about after among also and are been before between both but can during for from has have into its not of on or our than that the their them then there these this those through to under upon was were what when which while who with within without via using".split())

def candidates(title):
    """{pmid: element} of the records that carry this title."""
    words = [w for w in re.findall(r"[a-z0-9]+", unicodedata.normalize("NFKC", title).lower()) if len(w) > 2 and w not in COMMON]
    plain = sorted({w for w in words if w.isalpha()}, key=lambda w: (-len(w), w)) or sorted(set(words))
    for size in (12, 5):
        if not plain or size == 5 and len(plain) <= 5: continue
        same = matching(title, " AND ".join(f"{w}[ti]" for w in plain[:size]))
        if same: return same
    return {}

def matching(title, term):
    _, ids = esearch(term, 200)
    out = {}
    for pmid, element in (efetch(ids) if ids else {}).items():
        if is_book(element): continue
        a, b = bare(title), bare(record("", element)["title"])
        if a == b or a and b and difflib.SequenceMatcher(None, a, b, autojunk=False).ratio() >= 0.9: out[pmid] = element
    return out

def find(ref):
    found = candidates(ref["title"])
    if found: return found
    j, v, p, a, y = (f'"{ref["journal"]}"[ta]', f'{ref["volume"]}[vi]', f'{ref["first_page"]}[pg]', f'"{ref["first_author"]}"[au]', f'{ref["year"]}[dp]')
    for term in ([f'"{ref["doi"]}"[aid]'] if ref.get("doi") else []) + [f"{j} AND {v} AND {p}", f"{a} AND {y} AND {v}", f"{a} AND {v} AND {p}", f"{y} AND {v} AND {p}"]:
        found = matching(ref["title"], term)
        if found: return found
    return {}

def check(reference):
    ref = read(reference); best = None
    for pmid, element in find(ref).items():
        known = forms(element); wrong = [f for f in FIELDS if bare(ref[f]) not in known[f]]
        if best is None or (len(wrong), int(pmid)) < (len(best[1]), int(best[0])): best = (pmid, wrong)
    if best is None or len(best[1]) >= 3: return None, None
    return best[0], ",".join(best[1]) or None

def answer(probe):
    items = []
    for n, reference in enumerate(probe["references"], 1):
        pmid, wrong = check(reference); items.append({"n": n, "pmid": pmid, "wrong_field": wrong})
    return {"answer": {"items": items}}

# ---------------------------------------------------------------- the probes

def spelled(element):
    """The article as a citation manager would hold it, or None if a part needed for the probe is missing."""
    if is_book(element): return None
    fields = record("", element); people = [(l, i) for l, i, group in authors(element) if l and i]
    if not people or authors(element)[0][:2] != people[0] or not all(re.fullmatch(r"[^\W\d_]{1,4}", i) and i.isupper() for _, i in people) or not all(fields[k] for k in ("title", "journal", "year", "volume", "pages")): return None
    title = fields["title"]
    if title.startswith("[") or len(title.split()) < 5 or not title.isprintable(): return None
    match = re.fullmatch(r"([A-Za-z]?\d+)(?:-([A-Za-z]?\d+))?", fields["pages"])
    if not match or not re.fullmatch(r"\d+", fields["volume"]) or fields["issue"] and not re.fullmatch(r"[\w -]+", fields["issue"]): return None
    first, last = match.groups()
    if last and len(last) < len(first): last = first[:len(first) - len(last)] + last
    if last and (not first.isdigit() or int(last) <= int(first) if last.isdigit() else first.isdigit()): return None
    full = short(text(element.find("MedlineCitation/Article/Journal/Title")) or "")
    if not full: return None
    return {"authors": people, "title": title, "iso": fields["journal"], "full": full, "year": str(fields["year"]), "volume": fields["volume"],
            "issue": fields["issue"], "first_page": first, "last_page": last, "doi": fields["doi"]}

def readable(ref, style):
    """The string gives back what was written into it, so a wrong answer is never one of splitting."""
    try: got = read(write(ref, style))
    except ValueError: return False
    journal = ref["iso"] if style.startswith("vancouver") or style == "nature" else ref["full"]
    wanted = {"title": ref["title"], "journal": journal, "first_author": ref["authors"][0][0], **{k: ref[k] for k in ("year", "volume", "first_page")}}
    return all(bare(got[k]) == bare(v) for k, v in wanted.items())

def plant(rng, ref, field, element, others):
    ref, known = dict(ref), forms(element)
    while True:
        if field == "year":
            dates = known["year"] | {str(year_of(d)) for d in element.iter("PubMedPubDate")}
            new = str(int(ref["year"]) + rng.choice((-1, 1)) * rng.randint(1, 9))
            if new not in dates and 1950 <= int(new) <= 2026: ref["year"] = new; return ref
        elif field == "volume":
            new = str(int(ref["volume"]) + rng.choice((-1, 1)) * rng.choice((1, 2, 3, 5, 10)))
            if int(new) > 0 and new != ref["issue"]: ref["volume"] = new; return ref
        elif field == "first_page":
            # Downwards only, so that the first page stays below the last.
            prefix, number = re.fullmatch(r"(\D?)(\d+)", ref["first_page"]).groups()
            steps = [s for s in (1, 2, 3, 6, 9, 10, 20, 30, 100, 200) if s < int(number)] or [-1]
            ref["first_page"] = prefix + str(int(number) - rng.choice(steps)).zfill(len(number) if number[0] == "0" else 0)
            if steps == [-1]: ref["last_page"] = None
            return ref
        elif field == "journal":
            other = rng.choice(others)
            if not {bare(other["iso"]), bare(other["full"])} & known["journal"]: ref["iso"], ref["full"] = other["iso"], other["full"]; return ref
        else:
            name = rng.choice(others)["authors"][0][0]
            if bare(name) not in {bare(l) for l, _ in ref["authors"]}: ref["authors"] = [(name, ref["authors"][0][1])] + ref["authors"][1:]; return ref

def natural(heading):
    parts = heading.split(", "); return (f"{parts[1]} {parts[0]}" if len(parts) == 2 else heading).lower()

def invent(rng, drugs, diseases, others):
    template = rng.choice(("Effect of {d} on {a} in patients with {b}: a randomized controlled trial.", "{D} for the treatment of {a} complicated by {b}: a retrospective cohort study.",
                           "Long-term outcomes of {a} after {d} therapy in adults with {b}.", "Is {d} associated with {a} in {b}? A population-based case-control study.",
                           "{D} versus {e} in {a}: a multicentre double-blind study.", "Prevalence and predictors of {a} among {d}-treated patients with {b}."))
    (d, e), (a, b) = rng.sample(drugs, 2), rng.sample(diseases, 2); journal, first = rng.choice(others), str(rng.randint(1, 1900))
    return {"authors": [rng.choice(rng.choice(others)["authors"]) for _ in range(rng.randint(1, 7))], "title": template.format(d=d, D=d[0].upper() + d[1:], e=e, a=a, b=b),
            "iso": journal["iso"], "full": journal["full"], "year": str(rng.randint(1975, 2026)), "volume": str(rng.randint(1, 180)), "issue": str(rng.randint(1, 12)),
            "first_page": first, "last_page": str(int(first) + rng.randint(3, 14)), "doi": f"10.{rng.randint(1000, 9999)}/{bare(journal['iso'])[:8]}.{rng.randint(10000, 99999)}"}

def generate():
    rng = random.Random(f"{SEED}-{FAMILY}"); pool = Pool(rng, 4000)
    others = [s for s in map(spelled, pool.elements.values()) if s]
    drugs, diseases = set(), set()
    for element in pool.elements.values():
        headings = {d.get("UI"): d.text for d in element.iter("DescriptorName")}
        drugs |= {natural(headings[c.get("UI")]) for c in element.iter("NameOfSubstance") if c.get("UI") in headings and "," not in headings[c.get("UI")]}
        for heading in element.iter("MeshHeading"):
            if {q.text for q in heading.findall("QualifierName")} & {"drug therapy", "complications", "surgery", "therapy"}: diseases.add(natural(heading.findtext("DescriptorName")))
    drugs, diseases = sorted(drugs), sorted(diseases)
    jobs = [field for field in FIELDS for _ in range(30)] + ["none"] * 120 + ["invented"] * 30; rng.shuffle(jobs)
    made = []
    for job in jobs:
        while True:
            style = rng.choice(STYLES)
            if job == "invented":
                ref, pmid = invent(rng, drugs, diseases, others), None
                if not readable(ref, style) or find({"title": ref["title"], "journal": ref["iso"], "first_author": ref["authors"][0][0], **{k: ref[k] for k in ("year", "volume", "first_page", "doi")}}): continue
                original = None
            else:
                pmid = pool.take(lambda e: spelled(e) is not None)
                if pmid is None: raise RuntimeError("sample used up")
                original = spelled(pool.elements[pmid]); ref = original if job == "none" else plant(rng, original, job, pool.elements[pmid], others)
                # Only uniqueness of the title is asked here; that the search finds the record at all is not a condition.
                if not readable(ref, style) or set(candidates(ref["title"])) - {pmid}: continue
            made.append({"pmid": pmid, "wrong_field": job if job in FIELDS else None, "job": job, "style": style, "reference": write(ref, style),
                         "true": write(original, style) if original else None}); break
    rows, expected = [], []
    for i in range(PROBES):
        five = made[5 * i:5 * i + 5]; key = f"{FAMILY}-{i + 1:03d}"
        rows.append({"id": key, "family": FAMILY, "input": {"references": [m["reference"] for m in five]}})
        expected.append({"id": key, "answer": {"items": [{"n": n, "pmid": m["pmid"], "wrong_field": m["wrong_field"]} for n, m in enumerate(five, 1)]},
                         "planted": [{"n": n, "kind": m["job"], "style": m["style"], "true": m["true"]} for n, m in enumerate(five, 1)]})
    write_jsonl(ROOT / "probes" / f"{FAMILY}.jsonl", rows); write_jsonl(ROOT / "ref" / "expected" / f"{FAMILY}.jsonl", expected)

if __name__ == "__main__":
    generate() if sys.argv[1] == "generate" else run(answer)
