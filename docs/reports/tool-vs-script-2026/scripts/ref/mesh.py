"""mesh: the MeSH descriptor a term belongs to.

Input: `term`. Answer: {"ui": "D009203", "name": preferred name, "tree_numbers": [...], "entry_terms": [...]}; both lists sorted, all four
null when no descriptor has the term. The term matches a descriptor when it equals, ignoring case, its preferred name or
one of its entry terms.

Source: the MeSH database of NCBI (ESearch, ESummary db=mesh); ESummary does not give the UI, so that comes from NLM's own lookup
service (id.nlm.nih.gov) by exact preferred name, which also leaves out supplementary concepts. `entry_terms` is the full list on
the NCBI MeSH page, with plural and inverted forms ("Infarction, Myocardial") and without the preferred name. The MeSH Browser
of NLM leaves inverted forms out, so a shorter list there is a difference of source, not an error.

Rule for the 5 probes: UIs drawn at random from D000001-D068999 and, as often as their share of all numbers, from the newer nine-digit
series D000066000-D000098999; the first five that are active topical descriptors (SPARQL at id.nlm.nih.gov) with two or more entry terms. Probes 1, 3 and 5 give a random entry term in lower case, probes 2 and 4 the preferred name.
"""
import json, os, random, sys
sys.path.append(os.path.dirname(os.path.abspath(__file__)))
import common, pubmed_search as ps

NLM = "https://id.nlm.nih.gov/mesh/"


def ui_of(name):
    """UI of the descriptor with exactly this preferred name, else None."""
    rows = json.loads(common.fetch(NLM + "lookup/descriptor", {"label": name, "match": "exact"}))
    return next((row["resource"].rsplit("/", 1)[1] for row in rows if row["label"].casefold() == name.casefold()), None)


def summaries(uids):
    def check(root):
        if root.tag != "eSummaryResult" or root.find("DocSum") is None: raise ValueError(ps.text(root)[:200] or "empty")
    found = []
    for node in ps.call("esummary", check, db="mesh", id=",".join(uids)).findall("DocSum"):
        items = {item.get("Name"): item for item in node.findall("Item")}
        terms = [ps.text(term) for term in items["DS_MeshTerms"].findall("Item")] if "DS_MeshTerms" in items else []
        trees = {ps.text(tree) for tree in node.iter("Item") if tree.get("Name") == "TreeNum" and ps.text(tree)}
        if terms: found.append({"name": terms[0], "tree_numbers": sorted(trees), "entry_terms": sorted(set(terms[1:]) - {terms[0]})})
    return found


def find(term):
    """The descriptor whose preferred name, or failing that an entry term, is `term`; None when there is none."""
    wanted = term.casefold()
    for query in (f'"{term}"[MeSH Terms]', f'"{term}"', term):
        ids = ps.search(query, retmax=200, db="mesh")[1]
        items = summaries(ids) if ids else []
        named = [i for i in items if i["name"].casefold() == wanted] + [i for i in items if wanted in {t.casefold() for t in i["entry_terms"]}]
        for item in named:
            ui = ui_of(item["name"])
            if ui: return {"ui": ui, **item}
    return None


def draw(rng):
    """Names of the active topical descriptors among 40 random UIs, in the order drawn."""
    numbers = [rng.randrange(101999) for _ in range(40)]
    uis = [f"D{n + 1:06d}" if n < 68999 else f"D{n - 68999 + 66000:09d}" for n in numbers]
    query = f"""PREFIX meshv: <http://id.nlm.nih.gov/mesh/vocab#> PREFIX mesh: <http://id.nlm.nih.gov/mesh/> SELECT DISTINCT ?d ?name
FROM <http://id.nlm.nih.gov/mesh> WHERE {{ VALUES ?d {{ {" ".join("mesh:" + ui for ui in uis)} }}
?d a meshv:TopicalDescriptor ; meshv:active true ; <http://www.w3.org/2000/01/rdf-schema#label> ?name }}"""
    rows = json.loads(common.fetch(NLM + "sparql", {"query": query, "format": "JSON"}))["results"]["bindings"]
    names = {row["d"]["value"].rsplit("/", 1)[1]: row["name"]["value"] for row in rows}
    return [(ui, names[ui]) for ui in uis if ui in names]


def generate():
    rng, inputs = random.Random(f"{common.SEED}-mesh"), []
    while len(inputs) < 5:
        for ui, name in draw(rng):
            item = find(name)
            if not item or item["ui"] != ui: raise RuntimeError(f"{ui} {name}: NCBI gives {item and item['ui']}")
            if len(item["entry_terms"]) >= 2: inputs.append({"term": name if len(inputs) % 2 else rng.choice(item["entry_terms"]).lower()})
            if len(inputs) == 5: break
    ps.write("mesh", inputs)


def answer(probe):
    return {"answer": find(probe["term"]) or {"ui": None, "name": None, "tree_numbers": None, "entry_terms": None}}


if __name__ == "__main__": ps.main(generate, answer)
