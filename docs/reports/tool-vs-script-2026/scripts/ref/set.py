"""set: every PMID a query finds.

Input: `query`, optional `since`, `until` (publication years, inclusive). Answer: {"count": n, "pmids": [...]}, the whole set in
numeric order, checked to be as long as PubMed's own count.

Rule for the 60 probes: the query templates of pubmed_search.py in turn, each on the next sampled record. Probes ask
in turn for a set of 20-199, 200-999 and 1,000-4,000 records, and every second probe has year limits (in turn both ends, since only,
both ends, until only). A record whose query finds a set outside the wanted size is passed over; after 25 such records the
probe moves on to the next template.
"""
import os, sys
sys.path.append(os.path.dirname(os.path.abspath(__file__)))
import pubmed_search as ps

DATES = [0, 1, 0, 2, 0, 1, 0, 3]
SIZES = [(20, 199), (200, 999), (1000, 4000)]


def generate():
    sampler, inputs, turn = ps.Sampler("set"), [], 0
    while len(inputs) < 60:
        template, shape, (low, high) = ps.TEMPLATES[turn % len(ps.TEMPLATES)], DATES[len(inputs) % len(DATES)], SIZES[len(inputs) % 3]
        turn += 1
        for _ in range(25):
            item = sampler.next(); query = template(sampler.rng, item)
            if not query: continue
            years = sampler.years(item, shape)
            if low <= ps.search(query, **years)[0] <= high: inputs.append({"query": query, **years}); break
    ps.write("set", inputs)


def answer(probe):
    count, pmids = ps.whole(probe["query"], probe.get("since"), probe.get("until"))
    return {"answer": {"count": count, "pmids": pmids}}


if __name__ == "__main__": ps.main(generate, answer)
