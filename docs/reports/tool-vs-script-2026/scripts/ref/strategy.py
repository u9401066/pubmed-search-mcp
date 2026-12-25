"""strategy: a line-by-line search strategy, with the count of every line and which known papers it finds.

Input: `lines` {name: query}, where `#name` stands for the result of another line, and `seeds` (PMIDs known to be relevant).
Answer: {"lines": {name: {"count": n, "seeds_found": [PMIDs], "seeds_missed": [PMIDs]}}}; lists in numeric order.

`#name` is read as PubMed's search history does: the whole set of that line, so its text goes in as one bracketed unit,
at any depth. Names are matched whole (#1 is not the start of #10). The seeds of a line are the seeds that
`(line) AND (seed[uid] OR ...)` returns.

Rule for the 15 probes: the five shapes below in turn, three times. A sampled record (see pubmed_search.py) gives two of its MeSH
headings as the two concepts, A and B; free text comes from the entry terms of those headings (MeSH database, inverted forms left
out) and a truncated title word. Accepted when A AND B finds at least 20 records and the last line at least 5. Seeds, shuffled:
the sampled record; three random PMIDs from the last line; two from concept A outside the last line; one unrelated sampled record.
  words      heading and free text lines, joined by name, humans, dates
  numbers    numbered lines as in PubMed's history
  long       12 numbered lines, so that #1 stands beside #10, #11 and #12
  prefixes   names that begin alike (pop, pop_free), lines with OR left open, a publication type filter
  mixed      a line that joins #names with a query of its own, exploded against not exploded, major topic, NOT
"""
import os, re, sys
sys.path.append(os.path.dirname(os.path.abspath(__file__)))
import mesh, pubmed_search as ps


def expand(name, lines, above=()):
    """The text of one line with every #name replaced by that line in brackets."""
    if name in above: raise ValueError(f"#{name} refers to itself")
    def one(match):
        if match.group(1) not in lines: raise ValueError(f"no line #{match.group(1)}")
        return f"({expand(match.group(1), lines, (*above, name))})"
    return re.sub(r"#(\w+)", one, lines[name])


def free_text(heading, rng):
    """`"term"[tiab] OR "term"[tiab]` from the heading and up to two of its entry terms."""
    found = mesh.find(heading) or {"entry_terms": []}
    plain = [t.lower() for t in [heading.split(",")[0], *rng.sample(found["entry_terms"], len(found["entry_terms"]))] if re.fullmatch(r"[A-Za-z][A-Za-z0-9 -]{3,}", t)]
    return " OR ".join(f'"{t}"[tiab]' for t in list(dict.fromkeys(plain))[:3])


def shape(kind, a, b, af, bf, trunc, since, until):
    if kind == 0:
        return {"population": f'"{a}"[mh]', "population_text": af, "exposure": f'"{b}"[mh] OR {bf} OR {trunc}[tiab]',
                "both": "(#population OR #population_text) AND #exposure", "humans": "#both NOT (animals[mh] NOT humans[mh])", "dated": f"#humans AND {since}:{until}[dp]"}
    if kind == 1:
        return {"1": f'"{a}"[mh]', "2": af, "3": "#1 OR #2", "4": f'"{b}"[mh]', "5": bf, "6": "#4 OR #5", "7": "#3 AND #6", "8": "#7 AND english[la]"}
    if kind == 2:
        return {"1": f'"{a}"[mh:noexp]', "2": f'"{a}"[mh]', "3": af, "4": f"{trunc}[ti]", "5": "#2 OR #3 OR #4", "6": f'"{b}"[mh]', "7": bf, "8": "#6 OR #7",
                "9": "#5 AND #8", "10": "animals[mh] NOT humans[mh]", "11": "#9 NOT #10", "12": f"#11 AND {since}:{until}[dp]"}
    if kind == 3:
        return {"pop": f'"{a}"[mh] OR {af}', "pop_free": af, "exp": f'"{b}"[mh] OR {bf}', "exp_free": f"{bf} OR {trunc}[tiab]", "wide": "#pop AND #exp_free",
                "narrow": "#pop AND #exp", "text_only": "#pop_free AND #exp_free", "final": "#wide NOT (letter[pt] OR editorial[pt] OR comment[pt])"}
    return {"exploded": f'"{a}"[mh]', "exact": f'"{a}"[mh:noexp]', "narrower_only": "#exploded NOT #exact", "major": f'"{a}"[majr] AND #exploded',
            "topic": f'#exploded AND ("{b}"[mh] OR {bf} OR {trunc}[tiab])', "with_abstract": "#topic AND hasabstract"}


def generate():
    sampler, inputs = ps.Sampler("strategy"), []
    rng = sampler.rng
    while len(inputs) < 15:
        item = sampler.next(); long_words = [w for w in item["words"] if len(w) >= 8]
        if not long_words: continue
        (a, _), (b, _) = rng.sample(item["topics"], 2)
        if ps.search(f'"{a}"[mh] AND "{b}"[mh]')[0] < 20: continue
        years = sampler.years(item, 1); af, bf = free_text(a, rng), free_text(b, rng)
        if not af or not bf: continue
        lines = shape(len(inputs) % 5, a, b, af, bf, ps.stem(rng.choice(long_words)), years["since"], years["until"])
        names = list(lines); first, last = expand(names[0], lines), expand(names[-1], lines)
        count, inside, _ = ps.search(last, retmax=200)
        if count < 5: continue
        outside = ps.search(f"({first}) NOT ({last})", retmax=200)[1]
        seeds = [item["pmid"], *rng.sample(inside, 3), *rng.sample(outside, min(2, len(outside))), sampler.next()["pmid"]]
        seeds = list(dict.fromkeys(seeds)); rng.shuffle(seeds)
        inputs.append({"lines": lines, "seeds": seeds})
    ps.write("strategy", inputs)


def answer(probe):
    lines, seeds, out = probe["lines"], sorted(set(map(str, probe["seeds"])), key=int), {}
    uids = " OR ".join(f"{pmid}[uid]" for pmid in seeds)
    for name in lines:
        query = expand(name, lines); count = ps.search(query, retmax=1)[0]
        hits = ps.search(f"({query}) AND ({uids})", retmax=len(seeds) + 1)[1] if seeds else []
        if not set(hits) <= set(seeds): raise RuntimeError(f"line {name}: PubMed returned {sorted(set(hits) - set(seeds))}, which are not seeds")
        out[name] = {"count": count, "seeds_found": [s for s in seeds if s in hits], "seeds_missed": [s for s in seeds if s not in hits]}
    return {"answer": {"lines": out}}


if __name__ == "__main__": ps.main(generate, answer)
