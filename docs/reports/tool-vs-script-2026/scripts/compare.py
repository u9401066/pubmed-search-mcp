"""Compares the answers of ref/ and tool/ field by field.

    python3 -I compare.py [--root FOLDER]     FOLDER holds probes/ and out/ (default: the folder of this file)

Reads probes/<family>.jsonl, out/ref/<family>.jsonl, out/tool/<family>.jsonl; for refcheck and quotes also ref/expected (or expected/).
Writes out/diffs.jsonl, one line per difference, and out/summary.json. Neither side is assumed right.

Normalisation (SPEC.md): text after NFKC, whitespace collapsing and lower case; ids and lists that are sets as sets; an empty
string is unknown (null); decimals equal within 1e-6 (relative). Beyond SPEC.md, because the two sides mean the same:
- first_author_last: the tool has no such field, only "Last First" strings; it agrees when its first author's string begins
  with the reference's name as whole words.
- wrong_field: several names are a set, whichever sign joins them.
- table labels: a final full stop or colon is not compared. Everything else of a label is.

A difference is of one of three kinds ("kind"):
- stated    the tool said so itself. A value or list member is missing AND the tool called the answer incomplete (exit code 3 or
            the word INCOMPLETE), or gave the item a verdict of doubt (UNSURE, NOT_CHECKED), or named the item in a message
            on stderr, or named the versions of a work it merged (shared). A wrong value beside an "incomplete" is not excused.
- not_told  only status: the tool has ONE integrity value per record, so for a retracted record its output holds no word
            on concern and correction, and "updated" does not say whether the record was corrected. The adapter leaves null. Not a wrong value, and not announced on stderr either.
- silent    everything else: a wrong value, or a missing one without a word.
"pair" says which two are compared: tool-ref, ref-expected or tool-expected. "note" is a hint for the judge, such as "punctuation
only". A list difference is ONE difference: ref_value holds what only the reference has and tool_value what only the tool has,
at most 200 members each, with the full numbers in "only_ref" and "only_tool".

summary.json, per family: probes; answered_by_both; agree_fully (no tool-ref difference); stated_incomplete (probes whose
differences are all stated or not_told); silent_probes and silent_differences; stated_differences; not_told, and of these not_told_true (the reference says yes); tool_said_incomplete
(probes where the tool called its answer incomplete, different or not); errors_ref, errors_tool; missing_ref, missing_tool (no
line in out/ yet); fields_compared; fields_differing (by field, silent only). For refcheck and quotes "expected" gives both sides
against the planted answers.
"""
import collections, json, math, re, sys, unicodedata
from pathlib import Path

FAMILIES = "count set types records status metrics citing refs shared refcheck quotes fulltext strategy trials mesh".split()
PLANTED = ("refcheck", "quotes")  # families whose answers were planted; without them two equal mistakes look like agreement
CAP = 200
SAID_INCOMPLETE = re.compile(r"\bINCOMPLETE\b")


def norm(value):
    if isinstance(value, str): return " ".join(unicodedata.normalize("NFKC", value).split()).lower() or None
    return value


def same(a, b):
    a, b = norm(a), norm(b)
    if isinstance(a, bool) or isinstance(b, bool): return a is b
    if isinstance(a, (int, float)) and isinstance(b, (int, float)): return math.isclose(a, b, rel_tol=1e-6, abs_tol=1e-9)
    return a == b


def letters(value): return "".join(c for c in unicodedata.normalize("NFKD", str(value)) if c.isalnum()).lower()


class Said:
    """What the tool stated beside its answer, whichever of the two runners wrote it."""
    def __init__(self, stated):
        self.raw = stated or {}
        calls = self.raw.get("calls") or [self.raw]
        lines = [c.get("stderr") or [] for c in calls]
        self.lines = [t for part in lines for t in (part.split("\n") if isinstance(part, str) else part) if t.strip()]
        self.exits = [c.get("exit") for c in calls]
        self.incomplete = 3 in self.exits or any(SAID_INCOMPLETE.search(t) for t in self.lines)

    def about(self, item):
        """Messages that name this item (not the echo of the call: stderr only)."""
        return [t for t in self.lines if item and re.search(rf"(?<!\w){re.escape(str(item))}(?!\w)", t)]

    def brief(self, item=None):
        return {"exit": self.exits, "stderr": (self.about(item) or self.lines)[:6]}


class Pair:
    """Differences of one probe between two answers."""
    def __init__(self, family, key, pair, said):
        self.family, self.key, self.pair, self.said, self.rows, self.fields = family, key, pair, said, [], 0

    def add(self, item, field, a, b, kind, note=None, **extra):
        row = {"family": self.family, "id": self.key, "pair": self.pair, "item": item, "field": field, "ref_value": a, "tool_value": b, **extra, "kind": kind}
        if note: row["note"] = note
        if self.said and self.pair != "ref-expected": row["stated"] = self.said.brief(item)
        self.rows.append(row)

    def kind(self, item, missing):
        if self.pair == "ref-expected" or not self.said: return "silent"
        return "stated" if missing and (self.said.incomplete or self.said.about(item)) else "silent"

    def value(self, item, field, a, b, kind=None, note=None):
        self.fields += 1
        if same(a, b): return
        if note is None and isinstance(a, str) and isinstance(b, str) and letters(a) == letters(b): note = "punctuation or accents only"
        self.add(item, field, a, b, kind or self.kind(item, b is None), note)

    def members(self, item, field, a, b, kind=None, note=None, key=lambda m: m):
        """Two sets. null is not an empty list."""
        self.fields += 1
        if a is None or b is None:
            if a is not b: self.add(item, field, None if a is None else a[:CAP], None if b is None else b[:CAP], kind or self.kind(item, b is None), note)
            return
        left, right = {key(m) for m in a}, {key(m) for m in b}
        only_a, only_b = [m for m in a if key(m) not in right], [m for m in b if key(m) not in left]
        if only_a or only_b:
            self.add(item, field, only_a[:CAP], only_b[:CAP], kind or self.kind(item, bool(only_a) and not only_b), note, only_ref=len(only_a), only_tool=len(only_b))


def by(rows, key): return {str(row[key]): row for row in rows or []}


def text_key(value): return norm(value)


def label(value): return re.sub(r"\s*[.:]+$", "", norm(value) or "") or None


# ---------------------------------------------------------------- one function per family: (pair, probe input, ref answer, tool answer)

def c_count(p, _probe, a, b): p.value(None, "count", a["count"], b["count"])


def c_set(p, _probe, a, b):
    p.value(None, "count", a["count"], b["count"])
    p.members(None, "pmids", a["pmids"], b["pmids"])


def c_links(p, _probe, a, b): p.members(None, "pmids", a["pmids"], b["pmids"])


def c_records(p, _probe, a, b):
    tool, first = by(b["records"], "pmid"), p.said.raw.get("first_authors") or {}
    for row in a["records"]:
        other = tool.get(row["pmid"], {})
        for field, value in row.items():
            if field == "pmid": continue
            got = other.get(field)
            if field == "first_author_last":
                raw = norm(first.get(row["pmid"])); name = norm(value)
                if raw and name and (raw + " ").startswith(name + " "): p.fields += 1; continue
                p.value(row["pmid"], field, value, first.get(row["pmid"]), note="tool_value is the tool's whole first author string")
            else: p.value(row["pmid"], field, value, got)


def c_status(p, _probe, a, b):
    tool, raw = by(b["items"], "pmid"), p.said.raw.get("integrity") or {}
    for row in a["items"]:
        pmid = row["pmid"]; other = tool.get(pmid, {}); word = raw.get(pmid)
        for field in ("retracted", "concern", "corrected"):
            hidden = field != "retracted" and other.get(field) is None and word in ("retracted", "expression_of_concern", "updated")
            p.value(pmid, field, row[field], other.get(field), kind="not_told" if hidden else None, note=f"the tool's integrity value: {word}")
        p.members(pmid, "notice_pmids", row["notice_pmids"], other.get("notice_pmids"))


def c_metrics(p, _probe, a, b):
    tool = by(b["items"], "pmid")
    for row in a["items"]:
        for field in ("citation_count", "rcr"): p.value(row["pmid"], field, row[field], tool.get(row["pmid"], {}).get(field))


def c_shared(p, _probe, a, b):
    merged = p.said.raw.get("co_published") or {}
    versions = {str(v): str(main) for main, others in merged.items() for v in (others if isinstance(others, list) else re.findall(r"\d+", str(others)))}
    left, right = by(a["works"], "pmid"), by(b["works"], "pmid")
    p.fields += 1
    if b["works"] is None: p.add(None, "works", list(left)[:CAP], None, p.kind(None, True)); right = {}
    else:
        for kind, note, chosen in (("stated", "versions of one work, which the tool names", True), (None, None, False)):
            only_a = [w for w in left if w not in right and (w in versions) is chosen]
            only_b = [w for w in right if w not in left and (w in merged) is chosen]
            if only_a or only_b: p.add(None, "works", only_a[:CAP], only_b[:CAP], kind or p.kind(None, bool(only_a) and not only_b), note, only_ref=len(only_a), only_tool=len(only_b))
    for pmid in left.keys() & right.keys(): p.members(pmid, "cited_by", left[pmid]["cited_by"], right[pmid]["cited_by"], kind="stated" if pmid in merged else None)
    p.members(None, "edges", a["edges"], b["edges"], key=tuple)


def fields_of(value): return sorted(re.split(r"\s*[,+]\s*", value)) if value else None


def c_refcheck(p, _probe, a, b):
    tool = by(b["items"], "n"); verdicts = by((p.said.raw.get("items") if p.said else None) or [], "n")
    for row in a["items"]:
        n = str(row["n"]); other = tool.get(n, {}); word = verdicts.get(n, {}).get("verdict") if p.pair != "ref-expected" else None
        kind = "stated" if word in ("UNSURE", "NOT_CHECKED") else None
        note = f"verdict {word}: {verdicts[n].get('detail')}" if word else None
        wrong = [fields_of(r.get("wrong_field")) for r in (row, other)]
        p.value(n, "pmid", row["pmid"], other.get("pmid"), kind=kind or "silent", note=note)
        p.fields += 1
        if wrong[0] != wrong[1]: p.add(n, "wrong_field", row["wrong_field"], other.get("wrong_field"), kind or "silent", note)


def c_quotes(p, _probe, a, b):
    tool = by(b["items"], "n"); verdicts = by((p.said.raw.get("items") if p.said else None) or [], "n")
    for row in a["items"]:
        n = str(row["n"]); note = f"{verdicts[n]['verdict']}: {verdicts[n]['detail']}" if n in verdicts and p.pair != "ref-expected" else None
        p.value(n, "verbatim", row["verbatim"], tool.get(n, {}).get("verbatim"), note=note)


def c_fulltext(p, _probe, a, b):
    p.fields += 1
    left, right = a["sections"], b["sections"]
    if left is None or right is None:
        if left != right: p.add(None, "sections", left, right, p.kind(None, right is None))
    elif [text_key(t) for t in left] != [text_key(t) for t in right]:
        x, y = collections.Counter(map(text_key, left)), collections.Counter(map(text_key, right))
        only_a, only_b = list((x - y).elements()), list((y - x).elements())
        bare = [letters(t) for t in left] == [letters(t) for t in right]
        p.add(None, "sections", only_a, only_b, p.kind(None, bool(only_a) and not only_b), "punctuation or accents only" if bare else None if only_a or only_b else "same titles, other order", only_ref=len(only_a), only_tool=len(only_b))
    left, right = a["tables"], b["tables"]
    if right is None or len(left) != len(right):
        p.fields += 1; p.add(None, "tables", [t["label"] for t in left], None if right is None else [t["label"] for t in right], p.kind(None, right is None or len(right) < len(left)), "number of tables")
        rest, pairs = list(right or []), []
        for t in left:  # by label, in order, as the number differs
            found = next((o for o in rest if label(o["label"]) == label(t["label"])), None)
            if found: rest.remove(found); pairs.append((t, found))
    else: pairs = list(zip(left, right))
    for n, (t, o) in enumerate(pairs, 1):
        name = t["label"] or f"table {n}"; p.fields += 1
        if label(t["label"]) != label(o["label"]): p.add(name, "label", t["label"], o["label"], p.kind(name, o["label"] is None))
        for field in ("rows", "columns"): p.value(name, field, t[field], o[field])
    for n, cell in enumerate(a["cells"] or []):
        other = (b["cells"] or [])[n] if n < len(b["cells"] or []) else {}
        p.value(f"{cell['table']} row {cell['row']} column {cell['column']}", "cell", cell["text"], other.get("text"), kind=p.kind(cell["table"], other.get("text") is None))


def c_strategy(p, _probe, a, b):
    for name, row in a["lines"].items():
        other = b["lines"].get(name) or {}
        p.value(f"#{name}", "count", row["count"], other.get("count"))
        for field in ("seeds_found", "seeds_missed"): p.members(f"#{name}", field, row[field], other.get(field))


def c_trials(p, _probe, a, b):
    left, right = by(a["trials"], "nct"), by(b["trials"], "nct")
    p.members(None, "trials", list(left), None if b["trials"] is None else list(right))
    for nct in left.keys() & right.keys():
        for field, value in left[nct].items():
            if field != "nct": p.value(nct, field, value, right[nct].get(field))


def c_mesh(p, _probe, a, b):
    for field in ("ui", "name"): p.value(None, field, a[field], b[field])
    for field in ("tree_numbers", "entry_terms"): p.members(None, field, a[field], b[field], key=text_key)


COMPARE = {"count": c_count, "set": c_set, "types": c_set, "records": c_records, "status": c_status, "metrics": c_metrics, "citing": c_links, "refs": c_links,
           "shared": c_shared, "refcheck": c_refcheck, "quotes": c_quotes, "fulltext": c_fulltext, "strategy": c_strategy, "trials": c_trials, "mesh": c_mesh}


def load(path):
    if not path.exists(): return {}
    return {row["id"]: row for row in map(json.loads, filter(str.strip, path.open(encoding="utf-8")))}  # a repeated id: the last line counts


def planted_answers(root, name):
    """The answers known when the questions were made: beside the reference programs after a run, in expected/ in the repository."""
    for folder in (root / "ref" / "expected", root / "expected"):
        if (folder / f"{name}.jsonl").exists(): return load(folder / f"{name}.jsonl")
    sys.exit(f"no planted answers for {name}: expected {root}/ref/expected/{name}.jsonl or {root}/expected/{name}.jsonl")


def family(root, name):
    probes, sides = load(root / "probes" / f"{name}.jsonl"), {side: load(root / "out" / side / f"{name}.jsonl") for side in ("ref", "tool")}
    planted = planted_answers(root, name) if name in PLANTED and probes else {}
    count, silent, differences = collections.Counter(), collections.Counter(), []
    expected = {side: collections.Counter() for side in ("ref", "tool")}
    for key, probe in probes.items():
        ref, tool = sides["ref"].get(key), sides["tool"].get(key); said = Said((tool or {}).get("stated"))
        for side, row in (("ref", ref), ("tool", tool)):
            if row is None: count[f"missing_{side}"] += 1
            elif "error" in row:
                count[f"errors_{side}"] += 1
                differences.append({"family": name, "id": key, "pair": "tool-ref", "item": None, "field": "error", "ref_value": None, "tool_value": None, "kind": f"error_{side}", "stated": row["error"]})
        good = {side: row["answer"] for side, row in (("ref", ref), ("tool", tool)) if row and "error" not in row}
        count["tool_said_incomplete"] += "tool" in good and said.incomplete
        for side in good if key in planted else ():
            pair = Pair(name, key, f"{side}-expected", said); COMPARE[name](pair, probe["input"], planted[key]["answer"], good[side])
            for row in pair.rows: row["expected"] = row.pop("ref_value"); row[f"{side}_value"] = row.pop("tool_value")
            differences += pair.rows; score = expected[side]; score["probes"] += 1; score["agree_fully"] += not pair.rows; score["fields_compared"] += pair.fields
            score["fields_differing"] += len(pair.rows); score["silent_differences"] += sum(r["kind"] == "silent" for r in pair.rows)
        if len(good) < 2: continue
        pair = Pair(name, key, "tool-ref", said); COMPARE[name](pair, probe["input"], good["ref"], good["tool"])
        kinds = collections.Counter(row["kind"] for row in pair.rows); differences += pair.rows
        count["answered_by_both"] += 1; count["fields_compared"] += pair.fields; count["agree_fully"] += not pair.rows
        count["stated_incomplete"] += bool(pair.rows) and not kinds["silent"]; count["silent_probes"] += bool(kinds["silent"])
        count["not_told_true"] += sum(row["kind"] == "not_told" and row["ref_value"] is True for row in pair.rows)
        for kind, field in (("silent", "silent_differences"), ("stated", "stated_differences"), ("not_told", "not_told")): count[field] += kinds[kind]
        silent.update(row["field"] for row in pair.rows if row["kind"] == "silent")
    keys = ("answered_by_both", "agree_fully", "stated_incomplete", "silent_probes", "silent_differences", "stated_differences", "not_told", "not_told_true", "tool_said_incomplete",
            "errors_ref", "errors_tool", "missing_ref", "missing_tool", "fields_compared")
    result = {"probes": len(probes), **{k: int(count[k]) for k in keys}, "fields_differing": dict(silent.most_common())}
    if planted: result["expected"] = {side: dict(score) for side, score in expected.items()}
    return result, differences


def main():
    root = Path(sys.argv[sys.argv.index("--root") + 1]).resolve() if "--root" in sys.argv else Path(__file__).resolve().parent
    summary, everything = {}, []
    for name in FAMILIES: summary[name], rows = family(root, name); everything += rows
    totals = collections.Counter()
    for row in summary.values(): totals.update({k: v for k, v in row.items() if isinstance(v, int)})
    summary["total"] = dict(totals)
    (root / "out").mkdir(exist_ok=True)
    (root / "out" / "diffs.jsonl").write_text("".join(json.dumps(row, ensure_ascii=False) + "\n" for row in everything), encoding="utf-8")
    (root / "out" / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    columns = ("probes", "answered_by_both", "agree_fully", "stated_incomplete", "silent_probes", "silent_differences", "stated_differences", "not_told", "errors_ref", "errors_tool", "fields_compared")
    print(f"{'family':10}" + "".join(f"{c[:12]:>13}" for c in columns))
    for name, row in summary.items(): print(f"{name:10}" + "".join(f"{row.get(c, 0):>13}" for c in columns))


if __name__ == "__main__": main()
