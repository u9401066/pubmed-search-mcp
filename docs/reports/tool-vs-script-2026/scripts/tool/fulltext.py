"""fulltext through `pubmed-search fulltext PMCID --toc`, then `--table LABEL` once per table.

sections: the headings of the body at every level, in document order, as bare titles. The tool lists paths such as
"Methods > Statistical analysis" and marks a parent that has text of its own with "(own text)"; a parent without
own text appears only in its children's paths, so each level is taken from the path the first time it occurs. Abstract,
Figures, Tables, Back matter, References and Body are the tool's own containers, not headings of the body.
tables: label as printed; rows with the heading rows; columns is the widest row.
cells: the text at 1-based row and column, row 1 being the first heading row (the tool's own numbering); an index below
1 or outside the table is null. Data that spans is repeated by the tool; in heading rows it writes "<-" (an arrow) for a
column covered by the heading to its left, which is read here as that heading.
"""
import re, sys; from pathlib import Path; sys.path.insert(0, str(Path(__file__).resolve().parent))
import common
from _command import Tool

CONTAINERS = {"Abstract", "Figures", "Tables", "Back matter", "References", "Body"}
OWN = " (own text)"


def contents(rows):
    """(headings, table labels) of a --toc listing."""
    sections, tables, before = [], [], []
    for row in rows:
        path = row["section"].removesuffix(OWN).split(" > ")
        if row["table_rows"] is not None: tables.append(path.pop())
        if not path or path[0] in CONTAINERS: continue
        same = 0
        while same < min(len(path), len(before)) and path[same] == before[same]: same += 1
        if same == len(path) == len(before) and row["table_rows"] is None: same -= 1  # a second section of that name
        sections += path[same:]
        before = path
    return sections, tables


def uncovered(cells):
    out = []
    for cell in cells: out.append(out[-1] if cell == "\u2190" and out else cell)
    return out


def key(label):
    return re.sub(r"[\s.:]+", " ", str(label)).strip().lower()


def answer(probe):
    tool, pmcid = Tool(), probe["pmcid"]
    toc = tool.rows("fulltext", pmcid, "--toc")
    if toc is None: return {"answer": {"sections": None, "tables": None, "cells": None}, "stated": tool.stated}
    sections, labels = contents(toc)
    grids = [[uncovered(row["cells"]) for row in tool.rows("fulltext", pmcid, "--table", label) or []] for label in labels]
    by_label = {}
    for label, grid in zip(labels, grids): by_label.setdefault(key(label), grid)
    cells = []
    for asked in probe.get("cells") or []:
        grid, row, column = by_label.get(key(asked["table"]), []), asked["row"], asked["column"]
        inside = 1 <= row <= len(grid) and 1 <= column <= len(grid[row - 1])
        cells.append({"table": asked["table"], "row": row, "column": column, "text": grid[row - 1][column - 1] if inside else None})
    return {"answer": {"sections": sections, "cells": cells,
                       "tables": [{"label": label, "rows": len(grid) or None, "columns": max(map(len, grid), default=None)} for label, grid in zip(labels, grids)]},
            "stated": tool.stated}


if __name__ == "__main__": common.run(answer)
