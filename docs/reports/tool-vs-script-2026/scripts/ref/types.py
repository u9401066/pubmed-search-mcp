"""types: the records of one publication type within a query.

Input: `query`, `type` (rct, systematic_review, meta_analysis, review, case_reports). Answer: {"count": n, "pmids": [...]},
both for the records of that type only, in numeric order.

"Tagged so by PubMed" is read as a librarian's `AND "..."[pt]`, which is also what the Article Type filter of the website does. PubMed
includes narrower types: "Review"[pt] holds systematic reviews, whose record itself often names only
"Systematic Review", and "Randomized Controlled Trial"[pt] holds pragmatic and equivalence trials. No words of
the title are looked at.

Rule for the 40 probes: the five types in turn, eight each; the query templates of pubmed_search.py in turn, without the
two that name publication types themselves, each on the next sampled record. Accepted when 5-20,000 records have the type. No year limits.
"""
if __name__ == "types":
    # The file name is given by the specification. Should this folder come first on sys.path, be the standard library's `types`.
    import os
    _path = os.path.join(os.path.dirname(os.__file__), "types.py")
    with open(_path, encoding="utf-8") as _file: exec(compile(_file.read(), _path, "exec"), globals())
else:
    import os, sys
    sys.path.append(os.path.dirname(os.path.abspath(__file__)))
    import pubmed_search as ps

    TYPES = {"rct": "Randomized Controlled Trial", "systematic_review": "Systematic Review", "meta_analysis": "Meta-Analysis",
             "review": "Review", "case_reports": "Case Reports"}
    TEMPLATES = [t for t in ps.TEMPLATES if t not in (ps.t_abstract_not_type, ps.t_nested)]

    def term(query, kind): return f'({query}) AND "{TYPES[kind]}"[pt]'

    def generate():
        sampler, inputs, turn, names = ps.Sampler("types"), [], 0, list(TYPES)
        while len(inputs) < 40:
            template, kind = TEMPLATES[turn % len(TEMPLATES)], names[len(inputs) % 5]
            turn += 1
            for _ in range(15):
                query = template(sampler.rng, sampler.next())
                if query and 5 <= ps.search(term(query, kind))[0] <= 20000: inputs.append({"query": query, "type": kind}); break
        ps.write("types", inputs)

    def answer(probe):
        count, pmids = ps.whole(term(probe["query"], probe["type"]))
        return {"answer": {"count": count, "pmids": pmids}}

    if __name__ == "__main__": ps.main(generate, answer)
