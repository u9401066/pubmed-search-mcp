"""Build the working manuscript from pinned local evidence, without running benchmarks.

Use --prepare-only for offline validation; PDF compilation requires Tectonic.
Only an explicit source allowlist enters the arXiv ZIP. Nothing is submitted.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import re
import shutil
import statistics
import subprocess
import zipfile
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parents[1]
PUBLICATION = Path("docs/publication")
SOURCE_FILES = (
    "main.tex",
    "references.bib",
    "evidence.tex",
    "amplification-figure.tex",
    "amplification-table.tex",
    "frontier-table.tex",
    "screening-table.tex",
    "retrieval-table.tex",
    "execution-table.tex",
)
#: R1 scores are published to two decimals, so an interval must clear zero by more than that.
ROUNDING = 0.01
R1_MODELS = ("Haiku", "Sonnet", "Opus")
R1_ROW = re.compile(rf"\| (S\w+) \| ({'|'.join(R1_MODELS)}) \| (.*) \|$")
R1_CELL = re.compile(r"([\d.]+) ±([\d.]+) · \$([\d.]+)$")


def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def load_evidence(root: Path) -> dict[str, Any]:
    """Refuse changed evidence or paths outside the repository's report directory."""
    manifest = json.loads((root / PUBLICATION / "evidence.json").read_text(encoding="utf-8"))
    records = {}
    for role, record in manifest["records"].items():
        path = (root / record["path"]).resolve()
        if not path.is_relative_to((root / "docs/reports").resolve()):
            raise ValueError(f"Evidence path is outside docs/reports: {record['path']}")
        if digest(path) != record["sha256"]:
            raise ValueError(f"Evidence hash mismatch: {record['path']}")
        text = path.read_text(encoding="utf-8")
        # R1 published its results only as a report table; the report itself is the pinned record.
        records[role] = text if path.suffix == ".md" else json.loads(text)
    return records


def baseline_comparisons(report: str) -> list[dict[str, Any]]:
    """Read native (A) and plugin (P) cells from the R1 report's result table."""
    rows = []
    for line in report.splitlines():
        match = R1_ROW.match(line.strip())
        if not match:
            continue
        cells = [R1_CELL.match(cell.strip()) for cell in match[3].split("|")[:2]]
        if len(cells) != 2 or None in cells:
            raise ValueError(f"Unreadable R1 result row: {line}")
        (native, native_ci, native_cost), (plugin, plugin_ci, plugin_cost) = (
            tuple(map(float, cell.groups())) for cell in cells if cell
        )
        difference, half_width = plugin - native, math.hypot(native_ci, plugin_ci)
        margin = abs(difference) - half_width
        rows.append(
            {
                "task": match[1],
                "model": match[2],
                "native": native,
                "plugin": plugin,
                "difference": difference,
                "half_width": half_width,
                "cost_ratio": plugin_cost / native_cost,
                "effect": "none" if margin <= ROUNDING + 1e-9 else "gain" if difference > 0 else "loss",
            }
        )
    if len(rows) != 15 or len({(row["task"], row["model"]) for row in rows}) != 15:
        raise ValueError(f"Expected 15 distinct R1 model-task rows, found {len(rows)}")
    return rows


def stopping_summary(record: dict[str, Any]) -> dict[str, Any]:
    """Replay outcome of the shipped rule: the earlier of the budget and 100 consecutive excludes."""
    stops = []
    for topic in record["topics"].values():
        met = [topic["stops"][rule] for rule in ("budget", "run100") if rule in topic["stops"]]
        first = min(met, key=lambda stop: stop["screened"]) if met else {"fraction": 1.0, "recall": 1.0}
        stops.append((topic["candidates"], first["fraction"], first["recall"]))
    large = [fraction for candidates, fraction, _ in stops if candidates >= 1600]
    return {
        "topics": len(stops),
        "mean": sum(fraction for _, fraction, _ in stops) / len(stops),
        "large_topics": len(large),
        "large_mean": sum(large) / len(large),
        "min_recall": min(recall for _, _, recall in stops),
    }


def validate_citations(manuscript: str, bibliography: str) -> None:
    """Check the manuscript's simple citation syntax before invoking a TeX engine."""
    entries = re.findall(r"@\w+\s*\{\s*([^,\s]+)\s*,", bibliography)
    if len(entries) != len(set(entries)):
        raise ValueError("Duplicate bibliography keys")
    cited = {
        key.strip()
        for group in re.findall(r"\\cite(?:p|t)?(?:\[[^\]]*\])*\{([^}]+)\}", manuscript)
        for key in group.split(",")
    }
    missing, unused = cited - set(entries), set(entries) - cited
    if missing or unused:
        raise ValueError(f"Bibliography mismatch: missing={sorted(missing)}, unused={sorted(unused)}")


def write_table(path: Path, columns: str, heading: str, rows: list[str], caption: str, label: str) -> None:
    path.write_text(
        "\\begin{table}[htbp]\n\\centering\\small\n"
        f"\\begin{{tabular}}{{{columns}}}\n\\toprule\n{heading} \\\\\n\\midrule\n"
        + "\n".join(row + r" \\" for row in rows)
        + f"\n\\bottomrule\n\\end{{tabular}}\n\\caption{{{caption}}}\\label{{{label}}}\n\\end{{table}}\n",
        encoding="utf-8",
    )


def macro_file(values: dict[str, str]) -> str:
    return "".join(f"\\newcommand{{\\{name}}}{{{value}}}\n" for name, value in values.items())


def signed(value: float, digits: int) -> str:
    return f"${value:+.{digits}f}$"


def amplification_sources(output: Path, rows: list[dict[str, Any]]) -> None:
    """Write the R1 figure and table."""
    marks = {"Haiku": ("seriesblue", "*"), "Sonnet": ("seriesorange", "square*"), "Opus": ("seriesaqua", "triangle*")}
    plots = []
    for model in R1_MODELS:
        color, mark = marks[model]
        size = 4 if mark == "triangle*" else 3
        points = "\n".join(
            f"({row['cost_ratio']:.4f},{row['difference']:.4f}) +- (0,{row['half_width']:.4f})"
            for row in rows
            if row["model"] == model
        )
        plots.append(
            f"\\addplot+[only marks,mark={mark},mark size={size}pt,color={color},mark options={{fill={color},draw=white}},"
            "error bars/.cd,y dir=both,y explicit,error bar style={line width=0.5pt,opacity=0.55},error mark=none]\n"
            f"coordinates {{\n{points}\n}};\n\\addlegendentry{{{model}}}"
        )
    offsets = {("S8", "Haiku"): "left", ("S9", "Haiku"): "left", ("S9", "Sonnet"): "right", ("S2b", "Sonnet"): "right"}
    labels = "\n".join(
        f"\\node[anchor={'east' if side == 'left' else 'west'},font=\\footnotesize,inner sep=6pt] at "
        f"(axis cs:{row['cost_ratio']:.4f},{row['difference']:.4f}) {{{model} {task}}};"
        for (task, model), side in offsets.items()
        for row in rows
        if (row["task"], row["model"]) == (task, model)
    )
    (output / "amplification-figure.tex").write_text(
        "\\begin{figure}[htbp]\n\\centering\n\\begin{tikzpicture}\n\\begin{axis}[width=0.92\\linewidth,height=8.2cm,"
        "xmode=log,log basis x=2,xmin=0.16,xmax=11.5,ymin=-0.55,ymax=0.95,xtick={0.25,0.5,1,2,4,8},"
        "xticklabels={$\\frac14\\times$,$\\frac12\\times$,$1\\times$,$2\\times$,$4\\times$,$8\\times$},"
        "ytick={-0.4,-0.2,0,0.2,0.4,0.6,0.8},yticklabel style={/pgf/number format/.cd,fixed,precision=1},"
        "xlabel={Cost with the plugin relative to native tools},ylabel={Score difference (plugin $-$ native)},"
        "axis lines=left,axis line style={black!45},tick style={black!45},grid=major,grid style={black!8},"
        "legend style={draw=none,at={(0.98,0.97)},anchor=north east,font=\\footnotesize},legend cell align=left]\n"
        "\\draw[black!45,line width=0.5pt] (axis cs:0.16,0) -- (axis cs:11.5,0);\n"
        "\\draw[black!45,line width=0.5pt] (axis cs:1,-0.55) -- (axis cs:1,0.95);\n"
        + "\n".join(plots)
        + f"\n{labels}\n\\end{{axis}}\n\\end{{tikzpicture}}\n"
        "\\caption{What the plugin added and what it cost in R1: five tasks and three models, ten runs per model, "
        "task, and arm. Up is a better score; left is cheaper. Bars are approximate 95\\% intervals. "
        "Labeled points have an interval that excludes zero by more than rounding error.}\\label{fig:amplification}\n\\end{figure}\n",
        encoding="utf-8",
    )
    write_table(
        output / "amplification-table.tex",
        "llrrrrl",
        "Task & Model & Native & Plugin & Difference & Cost ratio & Effect",
        [
            f"{row['task']} & {row['model']} & {row['native']:.2f} & {row['plugin']:.2f}"
            f" & ${row['difference']:+.2f} \\pm {row['half_width']:.2f}$ & {row['cost_ratio']:.2f}"
            f" & {'--' if row['effect'] == 'none' else row['effect']}"
            for row in rows
        ],
        "R1 scores by task and model, ten runs per cell. The cost ratio is plugin cost over native cost. An effect is "
        "named only when the approximate 95\\% interval excludes zero by more than rounding error.",
        "tab:amplification",
    )


def frontier_table(output: Path, r3: dict[str, Any], r5: dict[str, Any]) -> None:
    """Write the strong-model results of R3 and R5, one row per arm."""
    arms = {"A": "Native", "P": "Plugin", "P-guided": "Plugin, guided"}
    layout = (
        ("S10", "R3", r3, ("A", "P", "P-guided")),
        ("S10", "R5", r5, ("P",)),
        ("S11", "R3", r3, ("A", "P", "P-guided")),
        ("S11", "R5", r5, ("P-guided",)),
        ("S12", "R5", r5, ("A", "P", "P-guided")),
    )
    rows = []
    for task, round_name, record, names in layout:
        for arm in names:
            cell = record["cells"]["opus"][task][arm]
            runs = cell["runs"]
            rows.append(
                f"{task} & {round_name} & {arms[arm]} & {runs} & ${cell['score']['mean']:.3f} \\pm {cell['score']['ci95']:.3f}$"
                f" & {cell['tool_calls']['mean']:.1f} & {cell['wall_s']['mean']:.0f}"
                f" & {cell['input_tokens'] / runs / 1000:.0f} & {cell['cost_usd_total'] / runs:.2f}"
            )
    write_table(
        output / "frontier-table.tex",
        "lllrrrrrr",
        "Task & Round & Arm & Runs & Score & Calls & Seconds & Input (k) & Cost (\\$)",
        rows,
        "Opus on a research history (S10), a 348-record screen (S11), and a 2,074-record screen (S12). Intervals are "
        "95\\% $t$ intervals. Calls, seconds, thousands of input tokens, and list-price cost are means per run.",
        "tab:frontier",
    )


def screening_table(output: Path, replay: dict[str, Any]) -> None:
    policies = {
        "insertion": "Unordered",
        "lexical only": "BM25 on the question",
        "learned only": "Learner only",
        "lexical -> learned": "BM25, then learner (default)",
        "lexical+model -> learned": "BM25 and external model, then learner",
    }
    write_table(
        output / "screening-table.tex",
        "lrrr",
        "Order & WSS@95 & Found in first 10\\% & Found in first 20\\%",
        [
            f"{label} & {signed(result['macro_wss95'], 3)} & {result['recall_10pct'] * 100:.1f}\\%"
            f" & {result['recall_20pct'] * 100:.1f}\\%"
            for key, label in policies.items()
            for result in [replay["results"][key]]
        ],
        f"Screening order replayed on {replay['topics']} CLEF TAR 2017 reviews in batches of {replay['batch']}, "
        "revealing the reviewers' own decisions. Means over reviews.",
        "tab:screening",
    )


def recall_completion(runs: list[dict[str, Any]]) -> dict[str, Any]:
    """The R6 comparison over its one complete pass: one run per review and arm."""
    cells = {(run["task"], run["arm"]): run for run in runs if run["repeat"] == 0}
    tasks = sorted({task for task, _ in cells})
    result: dict[str, Any] = {"missed": sum(cells[task, "A-shell"]["missed"] for task in tasks)}
    for arm in ("A-shell", "P-shell", "P-shell-guided"):
        row = [cells[task, arm] for task in tasks]
        recalls = [run["found"] / run["missed"] for run in row]
        native = [cells[task, "A-shell"]["found"] / cells[task, "A-shell"]["missed"] for task in tasks]
        gains = [a - b for a, b in zip(recalls, native, strict=True)]
        result[arm] = {
            "found": sum(run["found"] for run in row),
            "shown": sum(run["found"] + run["shown_not_returned"] for run in row),
            "cost": statistics.mean(run["cost_usd"] for run in row),
            "diff": statistics.mean(gains),
            # Student's t, 5 degrees of freedom: six reviews.
            "ci95": 2.571 * statistics.stdev(gains) / len(tasks) ** 0.5,
        }
    return result


def blind_macros(baseline: list[dict[str, Any]], retest: list[dict[str, Any]]) -> dict[str, str]:
    """Mean ratings of the two blind rounds, and the command's lead over own scripts per task."""

    def mean(rows: list[dict[str, Any]], option: str) -> str:
        return f"{statistics.mean(row['ratings'][option]['score'] for row in rows):.1f}"

    leads = [row["ratings"]["command"]["score"] - row["ratings"]["own_scripts"]["score"] for row in retest]
    if any(row["first_choice"] != "command" for row in retest):
        raise ValueError("The manuscript says that every evaluator used the command first")
    return {
        "BlindBaseTasks": str(len(baseline)),
        "BlindBaseScripts": mean(baseline, "own_scripts"),
        "BlindBaseServer": mean(baseline, "server"),
        "BlindBaseNative": mean(baseline, "native"),
        "BlindTasks": str(len(retest)),
        "BlindCommand": mean(retest, "command"),
        "BlindScripts": mean(retest, "own_scripts"),
        "BlindServer": mean(retest, "server"),
        "BlindNative": mean(retest, "native"),
        "BlindMinDiff": str(min(leads)),
        "BlindMaxDiff": str(max(leads)),
    }


def evidence_macros(records: dict[str, Any], baseline: list[dict[str, Any]]) -> dict[str, str]:
    """Every measured number that the manuscript's prose repeats outside a generated table."""
    comparison = records["retrieval"]["splits"]["test"]["comparison"]
    ndcg, recall = comparison["ndcg@10"], comparison["recall@100"]
    execution = records["execution_after"]["scenarios"]["staggered"]["comparison"]["mcp"]["p50_reduction_percent"]
    r3, r5 = records["r3_summary"], records["r5_summary"]
    s12 = r5["cells"]["opus"]["S12"]
    guided, unguided = (r5["differences"]["opus"]["S12"][key] for key in ("P-guided-A", "P-A"))
    s10 = r3["cells"]["opus"]["S10"]
    adoption = r5["friction"]["opus"]["S10"]["P"]
    stopping = stopping_summary(records["stopping"])
    pairs = records["gaps"]["pairs"]
    second = records["second_look"]["summary"]
    haiku = [row["cost_ratio"] for row in baseline if row["model"] == "Haiku"]
    larger = [row["cost_ratio"] for row in baseline if row["model"] != "Haiku"]
    r6, replay = recall_completion(records["r6_runs"]), records["recall_replay"]["summary"]
    native, plugin, guided6 = (r6[arm] for arm in ("A-shell", "P-shell", "P-shell-guided"))
    cost = {arm: cell["cost_usd_total"] / cell["runs"] for arm, cell in s12.items()}
    tokens = {arm: cell["input_tokens"] / cell["runs"] for arm, cell in s12.items()}
    return blind_macros(records["blind_baseline"], records["blind_retest"]) | {
        "RoneCells": str(len(baseline)),
        "RoneGains": str(sum(row["effect"] == "gain" for row in baseline)),
        "RoneLosses": str(sum(row["effect"] == "loss" for row in baseline)),
        "RoneUnchanged": str(sum(row["effect"] == "none" for row in baseline)),
        "HaikuCostLow": f"{min(haiku):.2f}",
        "HaikuCostHigh": f"{max(haiku):.2f}",
        "LargerCostLow": f"{min(larger):.1f}",
        "LargerCostHigh": f"{max(larger):.1f}",
        "GuidedGain": signed(guided["diff"], 3),
        "GuidedGainCI": f"{guided['ci95']:.3f}",
        "UnguidedGain": signed(unguided["diff"], 3),
        "UnguidedGainCI": f"{unguided['ci95']:.3f}",
        "NativeRecall": f"{s12['A']['recall']['mean']:.2f}",
        "GuidedRecall": f"{s12['P-guided']['recall']['mean']:.2f}",
        "GuidedCostRatio": f"{cost['P-guided'] / cost['A']:.1f}",
        "GuidedTokenRatio": f"{tokens['P-guided'] / tokens['A']:.1f}",
        "NativeLinkPrecision": f"{s10['A']['link_precision']['mean']:.3f}",
        "GuidedLinkPrecision": f"{s10['P-guided']['link_precision']['mean']:.3f}",
        "NativeLinkRecall": f"{s10['A']['link_recall']['mean']:.3f}",
        "GuidedLinkRecall": f"{s10['P-guided']['link_recall']['mean']:.3f}",
        "ChronicleAdopted": str(adoption["runs_using_server_tool"]["build_research_chronicle"]),
        "ChronicleRuns": str(adoption["runs"]),
        "StopTopics": str(stopping["topics"]),
        "StopMean": f"{stopping['mean'] * 100:.0f}",
        "StopLargeTopics": str(stopping["large_topics"]),
        "StopLargeMean": f"{stopping['large_mean'] * 100:.0f}",
        "StopMinRecall": f"{stopping['min_recall']:.2f}",
        "GapCandidates": str(pairs["candidates"]),
        "GapBridged": str(round(pairs["candidates"] * pairs["candidate"]["bridged_share"])),
        "GapComparison": str(pairs["low_link_dissimilar_pairs"]),
        "GapComparisonBridged": f"{pairs['low_link_dissimilar']['bridged_share'] * 100:.0f}",
        "GapRate": f"{pairs['candidate']['mean_bridge_rate']:.3f}",
        "GapComparisonRate": f"{pairs['low_link_dissimilar']['mean_bridge_rate']:.3f}",
        "GapWins": str(pairs["structures_where_candidates_bridge_more"]),
        "GapCompared": str(pairs["structures_compared"]),
        "SecondRuns": str(second["runs"]),
        "SecondMisses": str(second["missed_final_includes"]),
        "SecondStudies": str(second["distinct_missed_studies"]),
        "SecondFound": str(second["found_within"]["20"]),
        "SecondRandom": f"{second['expected_at_random']['20']:.1f}",
        "NdcgDelta": f"{ndcg['delta']:.4f}",
        "NdcgLow": f"{ndcg['paired_bootstrap_95_interval'][0]:.4f}",
        "NdcgHigh": f"{ndcg['paired_bootstrap_95_interval'][1]:.4f}",
        "RecallDelta": f"{recall['delta']:.4f}",
        "RecallLow": f"{recall['paired_bootstrap_95_interval'][0]:.4f}",
        "RecallHigh": f"{recall['paired_bootstrap_95_interval'][1]:.4f}",
        "StaggeredReduction": f"{execution:.1f}",
        "RsixMissed": str(r6["missed"]),
        "RsixNativeFound": str(native["found"]),
        "RsixPluginFound": str(plugin["found"]),
        "RsixGuidedFound": str(guided6["found"]),
        "RsixNativeShown": str(native["shown"]),
        "RsixGuidedShown": str(guided6["shown"]),
        "RsixDiff": signed(plugin["diff"], 3),
        "RsixDiffCI": f"{plugin['ci95']:.2f}",
        "RsixGuidedDiff": signed(guided6["diff"], 3),
        "RsixGuidedDiffCI": f"{guided6['ci95']:.2f}",
        "RsixCostRatio": f"{plugin['cost'] / native['cost']:.1f}",
        "RecallClefBefore": f"{replay['clef']['recall_query']:.2f}",
        "RecallClefAfter": f"{replay['clef']['recall_completed']:.2f}",
        "RecallClefBroad": f"{replay['clef']['recall_broader_query_same_reading']:.2f}",
        "RecallSynergyBefore": f"{replay['synergy']['recall_query']:.2f}",
        "RecallSynergyAfter": f"{replay['synergy']['recall_completed']:.2f}",
        "RecallSynergyBroad": f"{replay['synergy']['recall_broader_query_same_reading']:.2f}",
    }


def prepare(root: Path, output: Path) -> dict[str, Any]:
    """Validate inputs and generate a portable TeX source directory."""
    records = load_evidence(root)
    manuscript = (root / PUBLICATION / "main.tex").read_text(encoding="utf-8")
    bibliography = (root / PUBLICATION / "references.bib").read_text(encoding="utf-8")
    validate_citations(manuscript, bibliography)
    output.mkdir(parents=True, exist_ok=True)
    for filename in SOURCE_FILES[:2]:
        shutil.copyfile(root / PUBLICATION / filename, output / filename)

    baseline = baseline_comparisons(records["r1_report"])
    (output / "evidence.tex").write_text(macro_file(evidence_macros(records, baseline)), encoding="utf-8")
    amplification_sources(output, baseline)
    frontier_table(output, records["r3_summary"], records["r5_summary"])
    screening_table(output, records["screening_replay"])
    rows = []
    for split, data in records["retrieval"]["splits"].items():
        for metric in ("ndcg@10", "recall@100", "precision@10"):
            before, after = data["before"][metric], data["after"][metric]
            rows.append(
                f"{split} ({data['query_count']}) & {metric} & {before:.6f} & {after:.6f} & {after - before:+.6f}"
            )
    write_table(
        output / "retrieval-table.tex",
        "llrrr",
        "Split ($n$) & Metric & Before & After & Difference",
        rows,
        "Historical NFCorpus lexical-scorer comparison (September 9, 2026). These are not full-agent scores.",
        "tab:retrieval",
    )
    rows = []
    for name, after in records["execution_after"]["scenarios"].items():
        before = records["execution_before"]["scenarios"][name]
        for field in ("signature", "provider_operations", "mcp_calls_per_sample"):
            if before[field] != after[field]:
                raise ValueError(f"Execution comparison changes required work: {name}/{field}")
        label = name.replace("_", "-")
        rows.append(
            f"{label} & {before['executor']['p50_ms']:.3f} & {after['executor']['p50_ms']:.3f}"
            f" & {before['mcp']['p50_ms']:.3f} & {after['mcp']['p50_ms']:.3f}"
            f" & {after['comparison']['mcp']['p50_reduction_percent']:+.2f}"
        )
    write_table(
        output / "execution-table.tex",
        "lrrrrr",
        "Scenario & Exec. before & Exec. after & MCP before & MCP after & Reduction (\\%)",
        rows,
        "Offline median latency in milliseconds, 20 repetitions per condition (September 18, 2026). "
        "Positive reduction means faster; negative means slower. Providers use fixed-delay fixtures.",
        "tab:execution",
    )
    citation = yaml.safe_load((root / "CITATION.cff").read_text(encoding="utf-8"))
    authors = " and ".join(f"{a['family-names']}, {a['given-names']}" for a in citation["authors"])
    software_bib = (
        "@software{pubmed_search_mcp,\n"
        f"  author = {{{authors}}},\n  title = {{{citation['title']}}},\n"
        f"  version = {{{citation['version']}}},\n  year = {{{str(citation['date-released'])[:4]}}},\n"
        f"  url = {{{citation['preferred-citation']['url']}}}\n}}\n"
    )
    (output / "software-citation.bib").write_text(software_bib, encoding="utf-8")
    return {
        "status": "prepared; not compiled or submitted",
        "software_version": citation["version"],
        "evidence_manifest_sha256": digest(root / PUBLICATION / "evidence.json"),
        "evidence": json.loads((root / PUBLICATION / "evidence.json").read_text(encoding="utf-8"))["records"],
        "builder_sha256": digest(root / "scripts/build_publication.py"),
        "citation_cff_sha256": digest(root / "CITATION.cff"),
        "source_sha256": {name: digest(output / name) for name in SOURCE_FILES},
    }


def source_bundle(output: Path) -> Path:
    """Package only sources and the compiled bibliography, excluding local artifacts."""
    paths = [output / name for name in (*SOURCE_FILES, "main.bbl")]
    for path in paths:
        if path.is_symlink() or not path.is_file():
            raise ValueError(f"Missing or unsafe publication source: {path.name}")
    bundle = output / "arxiv-source.zip"
    with zipfile.ZipFile(bundle, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for path in paths:
            info = zipfile.ZipInfo(path.name, date_time=(2026, 12, 24, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            archive.writestr(info, path.read_bytes())
    return bundle


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=ROOT / "build/publication")
    parser.add_argument(
        "--prepare-only", action="store_true", help="Validate and generate sources without TeX or network"
    )
    parser.add_argument("--tectonic", default="tectonic", help="Path to a locally installed Tectonic executable")
    args = parser.parse_args()
    output = args.output.resolve()
    if output == (ROOT / PUBLICATION).resolve() or (ROOT / PUBLICATION).resolve().is_relative_to(output):
        parser.error("Output must not overwrite the canonical publication workspace or its parents")
    # Stale output must not appear to validate this build, including prepare-only builds.
    for filename in ("main.pdf", "main.bbl", "main.log", "arxiv-source.zip", "manifest.json"):
        (output / filename).unlink(missing_ok=True)
    receipt = prepare(ROOT, output)
    if not args.prepare_only:
        result = subprocess.run(
            [args.tectonic, "--keep-intermediates", "--keep-logs", "--outdir", str(output), str(output / "main.tex")],
            check=False,
            capture_output=True,
            text=True,
        )
        print(result.stdout + result.stderr)
        result.check_returncode()
        log = (output / "main.log").read_text(encoding="utf-8", errors="replace")
        if re.search(r"undefined (?:citations|references)|Citation .+ undefined|Reference .+ undefined", log):
            raise ValueError("Unresolved citations or references in compiled manuscript")
        receipt["status"] = "compiled locally; not submitted"
        receipt["artifacts"] = {name: digest(output / name) for name in ("main.pdf", source_bundle(output).name)}
    (output / "manifest.json").write_text(json.dumps(receipt, indent=2) + "\n", encoding="utf-8")
    print(f"Publication: {receipt['status']}; output: {output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
