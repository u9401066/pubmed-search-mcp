"""quotes: 40 probes of 5 {pmid, quote} -> does the quote stand word for word in the PubMed record?

Sampling rule (seed 20261224). 200 random PMIDs, every publication year 1975-2026 with equal weight. 180 quotes come
from the abstract: 126 whole sentences, 54 stretches of 10-20 words from inside a sentence. 20 quotes are titles, 10 of
them of records without an abstract. 90 of the 200, drawn at random, are changed in one place: 40 in one number, 50 in
one word (an opposite where the quote holds a word with a listed opposite, else an ordinary word taken from another
abstract). Five titles due a changed number held none and got a changed word. Order is random. What was planted is in ref/expected/quotes.jsonl.

Reading of `verbatim`: true if the quote is found in the title, in the abstract (each section by itself, or all joined,
with or without the section labels) or in the abstract in another language or by another body (OtherAbstract), after
NFKC, whitespace collapsing and lower case, inline markup dropped. It must begin and end at a word or number boundary:
'5 patients' is not a quote from '15 patients' or '2.5 patients'. Null if PubMed does not hold the PMID.
"""
import random, re, sys
from pathlib import Path
sys.path.append(str(Path(__file__).resolve().parent))
from common import ROOT, SEED, run
from pmxml import Pool, abstract, clean, efetch, norm, record, text, write_jsonl

FAMILY, PROBES = "quotes", 40
OPPOSITES = dict(pair for a, b in (
    ("increased", "decreased"), ("increase", "decrease"), ("higher", "lower"), ("high", "low"), ("more", "less"),
    ("greater", "smaller"), ("before", "after"), ("with", "without"), ("positive", "negative"), ("improved", "worsened"),
    ("significant", "nonsignificant"), ("significantly", "slightly"), ("early", "late"), ("men", "women"), ("male", "female"),
    ("left", "right"), ("acute", "chronic"), ("first", "second"), ("always", "never"), ("all", "some"), ("many", "few"),
    ("effective", "ineffective"), ("longer", "shorter"), ("faster", "slower"), ("largest", "smallest"), ("short", "long"))
    for pair in ((a, b), (b, a)))
NUMBER = re.compile(r"(?<![\w.,/^-])\d+(?:\.\d+)?(?![\w,/^-]|\.\d)")
WORD = re.compile(r"(?<![\w-])[a-z]{5,12}(?![\w-])")

def passages(element):
    sections = abstract(element)
    out = [record("", element)["title"]] + [body for _, body in sections]
    out.append(" ".join(body for _, body in sections))
    out.append(" ".join(f"{label}: {body}" if label else body for label, body in sections))
    for other in element.iter("OtherAbstract"):
        bodies = [text(node) for node in other.findall("AbstractText") if text(node)]
        out += bodies + [" ".join(bodies)]
    return [passage for passage in out if passage]

def verbatim(quote, element):
    quote = norm(quote)
    if not quote: return False
    for passage in map(norm, passages(element)):
        at = passage.find(quote)
        while at >= 0:
            before, after = passage[:at], passage[at + len(quote):]
            open_left = before and before[-1].isalnum() and quote[0].isalnum() or re.search(r"\d[.,]$", before) and quote[0].isdigit()
            open_right = after and after[0].isalnum() and quote[-1].isalnum() or re.match(r"[.,]\d", after) and quote[-1].isdigit()
            if not open_left and not open_right: return True
            at = passage.find(quote, at + 1)
    return False

def sentences(element):
    out = []
    for _, body in abstract(element):
        for part in re.split(r"(?<=[.!?])\s+(?=[A-Z0-9])", body):
            if 8 <= len(part.split()) <= 45 and "ABSTRACT TRUNCATED" not in part: out.append(part)
    return out

def change_number(rng, quote):
    """One digit of one number replaced; never a leading zero, never the same value."""
    found = [m for m in NUMBER.finditer(quote)]
    if not found: return None
    match = rng.choice(found); number = match.group()
    places = [i for i, c in enumerate(number) if c.isdigit()]
    at = rng.choice(places)
    options = [d for d in "0123456789" if d != number[at] and not (d == "0" and at == 0)]
    changed = number[:at] + rng.choice(options) + number[at + 1:]
    return None if float(changed) == float(number) else quote[:match.start()] + changed + quote[match.end():]

def change_word(rng, quote, donors):
    known = [m for m in re.finditer(r"(?<![\w-])[a-z]+(?![\w-])", quote) if m.group() in OPPOSITES]
    if known: match = rng.choice(known); new = OPPOSITES[match.group()]
    else:
        ordinary = list(WORD.finditer(quote))
        if not ordinary: return None
        match = rng.choice(ordinary); new = rng.choice(donors)
        # A singular for a plural or the like would not be a clear change of a word.
        if new[:4] == match.group()[:4]: return None
    return quote[:match.start()] + new + quote[match.end():]

def generate():
    rng = random.Random(f"{SEED}-{FAMILY}"); pool = Pool(rng, 3000)
    donors = sorted({w for e in pool.elements.values() for _, body in abstract(e) for w in WORD.findall(body)})
    kinds = ["sentence"] * 126 + ["stretch"] * 54 + ["title"] * 10 + ["title, no abstract"] * 10; rng.shuffle(kinds)
    changes = ["number"] * 45 + ["word"] * 45 + [None] * 110; rng.shuffle(changes)
    quotes = []
    for kind, change in zip(kinds, changes):
        while True:
            if kind.startswith("title"):
                pmid = pool.take(lambda e: len((record("", e)["title"] or "").split()) >= 5 and bool(abstract(e)) == (kind == "title"))
                original = clean(record("", pool.elements[pmid])["title"].rstrip("."))
            else:
                def options(element): return [s for s in sentences(element) if change != "number" or NUMBER.search(s)]
                pmid = pool.take(options)
                original = rng.choice(options(pool.elements[pmid]))
                if kind == "stretch":
                    words = original.split(); size = min(len(words) - 1, rng.randint(10, 20)); start = rng.randint(0, len(words) - size)
                    original = " ".join(words[start:start + size])
            quote, done = original, change
            if change == "number":
                quote = change_number(rng, original)
                if quote is None and kind.startswith("title"): done, quote = "word", change_word(rng, original, donors)
            elif change == "word": quote = change_word(rng, original, donors)
            if quote is None or not verbatim(original, pool.elements[pmid]): continue
            if change and verbatim(quote, pool.elements[pmid]): continue
            quotes.append((pmid, quote, original, kind, done)); break
    rows, expected = [], []
    for i in range(PROBES):
        five = quotes[5 * i:5 * i + 5]; key = f"{FAMILY}-{i + 1:03d}"
        rows.append({"id": key, "family": FAMILY, "input": {"quotes": [{"pmid": p, "quote": q} for p, q, *_ in five]}})
        expected.append({"id": key, "answer": {"items": [{"n": n, "verbatim": done is None} for n, (*_, done) in enumerate(five, 1)]},
                         "planted": [{"n": n, "pmid": p, "kind": kind, "change": done, "original": original} for n, (p, _, original, kind, done) in enumerate(five, 1)]})
    write_jsonl(ROOT / "probes" / f"{FAMILY}.jsonl", rows); write_jsonl(ROOT / "ref" / "expected" / f"{FAMILY}.jsonl", expected)

def answer(probe):
    quotes = probe["quotes"]; found = efetch(list(dict.fromkeys(q["pmid"] for q in quotes)))
    return {"answer": {"items": [{"n": n, "verbatim": verbatim(q["quote"], found[q["pmid"]]) if q["pmid"] in found else None}
                                 for n, q in enumerate(quotes, 1)]}}

if __name__ == "__main__":
    generate() if sys.argv[1] == "generate" else run(answer)
