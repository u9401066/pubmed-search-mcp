"""fulltext: section titles, table sizes and single table cells of an open-access article, from PMC XML (efetch db=pmc).

Sampling rule (seed 20261224): 30 articles, 6 in each band of publication years 2003-07, 2008-12, 2013-17, 2018-22,
2023-26 (PMC's XML tables are rare before 2003). Repeatedly a month of the band is drawn at random, then one random
article of `open access[filter]` for that month (among the first 9,999 ids PMC lists). In a band the first articles
drawn that fit are kept: 3 with a table that uses a row or column span, 2 with any XML table, 1 with any XML body.
Articles kept for their tables have at least 3 section titles and 5 cells to ask for.

Input: {"pmcid", "cells": [{"table", "row", "column"}], "convention"}. `table` is the printed label of the table, as
in the XML ("Table 2" or "Table 2."). Rows and columns count from 1 in the visual grid: row 1 is the first header row,
column 1 the leftmost. Up to 5 cells, random among the upper-left corners of non-empty cells without a formula, in
tables whose label occurs once; up to 2 of them have a grid column that differs from their place among the cells of
their row, because of a span.

Answer:
- sections: titles of every titled <sec> of the article's own body, subsections included, in document order, without
  the number when the XML keeps it apart in <label>. Not included: the abstract, back matter (acknowledgements,
  references, appendices, declarations) and peer-review or translation sub-articles. No titled section -> [].
- tables: [{"label", "rows", "columns"}] for every table of body, back matter and floats, in document order. rows
  counts every table row that prints something, header and footer included; a row whose cells are all empty (a spacer) or
  hold only a ruled line (<hr/>) is not a row of the printed table and has no number. columns is the width of the grid
  after spans are expanded.
  label is null when there is none. A table given only as a picture has rows and columns null. Several
  <table> parts under one label are panels of one printed table: one entry, the rows of the parts one after the other.
- cells: the input cells with "text". Text is the characters of the cell: super- and subscripts and footnote marks are
  written in line without a sign, line breaks and paragraphs become a space.
Spans follow the HTML table model: header rows first, footer rows last, and a row span ends with its row group.
"""
import json, random, re, sys, time
import xml.etree.ElementTree as ET
from pathlib import Path
sys.path.append(str(Path(__file__).resolve().parent))  # append: ref/types.py must not hide the standard library
from common import ROOT, SEED, eutils, fetch, run
from _links import write_probes

EFETCH = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/efetch.fcgi"
BANDS = [(2003, 2007), (2008, 2012), (2013, 2017), (2018, 2022), (2023, 2026)]
CONVENTION = "table = printed label; rows and columns from 1 in the visual grid, row 1 = first header row; blank rows and ruled lines are not counted"
OTHER_ARTICLES = {"sub-article", "response"}
BLOCKS = {"break", "p", "list", "list-item", "title", "disp-formula", "table", "tr", "td", "th", "sec", "def-item", "def"}
FORMULAS = {"inline-formula", "disp-formula", "math", "tex-math", "chem-struct", "table", "graphic", "inline-graphic"}


class NoBody(RuntimeError): pass


def name(element): return element.tag.rsplit("}", 1)[-1]


def article_xml(pmcid):
    """The <article> of one PMCID, checked to be that article and to have an XML body."""
    params = {"tool": "lit-eval", "email": "benchmark@example.invalid", "db": "pmc", "id": pmcid.removeprefix("PMC"),
              "retmode": "xml"}
    error = None
    for attempt in range(4):
        try:
            article = ET.fromstring(fetch(EFETCH, params, post=True, cache=attempt == 0)).find("article")
            if article is None: raise ValueError(f"no article for {pmcid}")
            break
        except (ET.ParseError, ValueError) as exc:
            error = exc; time.sleep(3)
    else: raise RuntimeError(f"efetch pmc: {error}")
    ids = {(e.text or "").strip() for e in article.findall("front/article-meta/article-id")
           if e.get("pub-id-type") in ("pmcid", "pmc", "pmcaid")}
    if not ids & {pmcid, pmcid.removeprefix("PMC")}: raise RuntimeError(f"asked for {pmcid}, got {sorted(ids)}")
    if article.find("body") is None: raise NoBody(f"{pmcid} has no body in XML")
    return article


def walk(element, skip=frozenset()):
    """Document order, without the subtrees named in skip."""
    yield element
    for child in element:
        if name(child) not in skip: yield from walk(child, skip)


def _characters(element):
    tag = name(element)
    if tag == "tex-math": return ""
    children = list(element)
    if tag == "alternatives":  # the same thing in several forms: read one of them
        forms = [c for c in children if name(c) not in ("tex-math", "graphic", "inline-graphic", "media")]
        return _characters(forms[0]) if forms else ""
    out = element.text or ""
    for child in children: out += _characters(child) + (child.tail or "")
    return f" {out} " if tag in BLOCKS else out


def text(element): return " ".join(_characters(element).split())


def sections(article):
    titles = [sec.find("title") for sec in walk(article.find("body"), OTHER_ARTICLES) if name(sec) == "sec"]
    return [t for t in (text(title) for title in titles if title is not None) if t]


def span(cell, key):
    match = re.match(r"\s*\+?(\d+)", cell.get(key) or "")
    return int(match.group(1)) if match else 1


def grid(table):
    """[{column: (cell element, True at its upper-left corner, its place in the row)}], one dict per row, 0-based."""
    head, body, foot, loose = [], [], [], None
    for child in table:
        tag = name(child)
        if tag == "tr":
            if loose is None: loose = []; body.append(loose)
            loose.append(child); continue
        if tag in ("thead", "tbody", "tfoot"):
            loose = None
            {"thead": head, "tbody": body, "tfoot": foot}[tag].append([r for r in child if name(r) == "tr"])
    out = []
    for group in head + body + foot:
        rows = [{} for _ in group]
        for y, tr in enumerate(group):
            x = 0
            for place, cell in enumerate(c for c in tr if name(c) in ("td", "th")):
                while x in rows[y]: x += 1
                wide, high = max(1, span(cell, "colspan")), span(cell, "rowspan")
                for down in range(y, len(rows) if high == 0 else min(len(rows), y + high)):
                    for across in range(x, x + wide):
                        rows[down].setdefault(across, (cell, down == y and across == x, place))
                x += wide
        out += rows
    return [row for row in out if printed(row)]


def printed(row):
    """False for a ruled line (<hr/>) or a blank spacer: a reader of the printed table does not count it as a row."""
    return any(text(cell) or any(name(e) in ("graphic", "inline-graphic", "media") for e in cell.iter()) for cell, _, _ in row.values())


def tables(article):
    """[(label or None, grid or None)] in document order."""
    out = []
    for part in ("body", "back", "floats-group"):
        for top in article.findall(part):
            for wrap in walk(top, OTHER_ARTICLES):
                if name(wrap) != "table-wrap": continue
                label = wrap.find("label")
                label = (text(label) or None) if label is not None else None
                parts = [grid(t) for t in _outer_tables(wrap)]
                out.append((label, sum(parts, []) if parts else None))
    return out


def _outer_tables(element):
    for child in element:
        if name(child) == "table": yield child
        elif name(child) != "table-wrap": yield from _outer_tables(child)


def width(rows): return max((max(r) + 1 for r in rows if r), default=0)


def by_label(found):
    labels = [label for label, _ in found]
    return {label: rows for label, rows in found if label and rows and labels.count(label) == 1}


def answer(item):
    article = article_xml(item["pmcid"])
    found = tables(article)
    unique = by_label(found)
    cells = [{**c, "text": text(unique[c["table"]][c["row"] - 1][c["column"] - 1][0])} for c in item["cells"]]
    return {"answer": {"sections": sections(article), "cells": cells,
                       "tables": [{"label": label, "rows": None if rows is None else len(rows),
                                   "columns": None if rows is None else width(rows)} for label, rows in found]}}


def pick_cells(rng, found):
    plain, moved = [], []
    for label, rows in by_label(found).items():
        for y, row in enumerate(rows):
            for x, (cell, corner, place) in sorted(row.items()):
                if not corner or not text(cell) or any(name(e) in FORMULAS for e in cell.iter()): continue
                (moved if x != place else plain).append({"table": label, "row": y + 1, "column": x + 1})
    chosen = rng.sample(moved, min(2, len(moved)))
    rest = [c for c in plain + moved if c not in chosen]
    return chosen + rng.sample(rest, min(5 - len(chosen), len(rest)))


def generate():
    inputs = []
    for first, last in BANDS:
        rng, need, seen = random.Random(f"{SEED}-fulltext-{first}"), {"span": 3, "table": 2, "any": 1}, set()
        while any(need.values()):
            month = f"{rng.randint(first, last)}/{rng.randint(1, 12):02d}"
            ids = json.loads(eutils("esearch", db="pmc", term=f"open access[filter] AND {month}:{month}[pubdate]",
                                    retmax=9999, retmode="json"))["esearchresult"]["idlist"]
            if not ids: continue
            pmcid = "PMC" + rng.choice(sorted(ids, key=int))
            if pmcid in seen: continue
            seen.add(pmcid)
            try: article = article_xml(pmcid)
            except NoBody: continue
            found = tables(article)
            cells = pick_cells(rng, found)
            grids = [rows for _, rows in found if rows]
            spans = any(not corner for rows in grids for row in rows for _, corner, _ in row.values())
            rich = len(cells) == 5 and len(sections(article)) >= 3
            kind = next((k for k, fits in (("span", rich and spans), ("table", rich), ("any", True)) if fits and need[k]), None)
            if not kind: continue
            need[kind] -= 1
            inputs.append({"pmcid": pmcid, "cells": cells, "convention": CONVENTION})
    write_probes(ROOT / "probes" / "fulltext.jsonl", "fulltext", inputs)


if __name__ == "__main__": generate() if sys.argv[1] == "generate" else run(answer)
