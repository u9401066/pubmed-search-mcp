"""count: how many PubMed records a query finds.

Input: `query`, optional `since`, `until` (publication years, inclusive). Answer: {"count": n}, the Count of ESearch.

Rule for the 60 probes: the 19 query templates of pubmed_search.py in turn, three times round, then the first three again;
each on the next sampled record (see pubmed_search.py). Every second probe has year limits, in turn both ends,
since only, both ends, until only. A record is passed over only if it has no part of the kind the template needs or the query finds nothing.
There is no upper bound, so single headings can find hundreds of thousands.
"""
import os, sys
sys.path.append(os.path.dirname(os.path.abspath(__file__)))
import pubmed_search as ps

DATES = [0, 1, 0, 2, 0, 1, 0, 3]


def generate():
    sampler, inputs = ps.Sampler("count"), []
    while len(inputs) < 60:
        template, shape = ps.TEMPLATES[len(inputs) % len(ps.TEMPLATES)], DATES[len(inputs) % len(DATES)]
        item = sampler.next(); query = template(sampler.rng, item)
        if not query: continue
        years = sampler.years(item, shape)
        if ps.search(query, **years)[0]: inputs.append({"query": query, **years})
    ps.write("count", inputs)


def answer(probe):
    # retmax=1 keeps this request apart from generate's in the cache, so the answer is as fresh as the answer run
    return {"answer": {"count": ps.search(probe["query"], probe.get("since"), probe.get("until"), 1)[0]}}


if __name__ == "__main__": ps.main(generate, answer)
