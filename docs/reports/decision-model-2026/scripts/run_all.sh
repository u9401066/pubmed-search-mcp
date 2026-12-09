#!/usr/bin/env bash
# End-to-end reproduction of the laya decision-point evaluation.
# Usage: bash run_all.sh <work dir>   (needs about 6 GB free: venv, weights, data)
# Writes only under <work dir>; reads (never modifies) the repository at $REPO.
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
E="$(mkdir -p "${1:?usage: run_all.sh <work dir>}" && cd "$1" && pwd)"
REPO="${REPO:-$(cd "$HERE/../../../.." && pwd)}"  # the pubmed-search-mcp checkout
export REPO
mkdir -p "$E/scripts" && cp "$HERE"/*.py "$E/scripts/"
export HF_HOME="$E/hf_cache" EVAL_THREADS=4
cd "$E"

# 1. scratch venv (never the repo venv): CPU torch first, then laya + baselines
if [ ! -x venv/bin/python ]; then
  uv venv --python 3.12 venv
  uv pip install --python venv/bin/python --index-url https://download.pytorch.org/whl/cpu torch
  uv pip install --python venv/bin/python "laya[serve]==0.5.13" scikit-learn rank-bm25 numpy scipy psutil
fi

# 2. data: CLEF TAR 2017 qrels (sha256-checked) + topic titles, PubMed efetch (<=3 req/s)
mkdir -p data/raw
[ -f data/raw/qrel_content_test.txt ] || curl -sSf -o data/raw/qrel_content_test.txt \
  https://raw.githubusercontent.com/CLEF-TAR/tar/dbc13d02bb3e2f8ebc90e62ff47f5eb591e5ca20/2017-TAR/testing/qrels/qrel_content_test.txt
echo "cfe6a968968e3199a43b7974a29ad887a891c00113146414bdfb572fb5ba59f9  data/raw/qrel_content_test.txt" | sha256sum -c -
if [ ! -d data/raw/tar_repo/2017-TAR/testing/topics ]; then
  git clone --filter=blob:none --no-checkout -q https://github.com/CLEF-TAR/tar.git data/raw/tar_repo
  git -C data/raw/tar_repo checkout -q dbc13d02bb3e2f8ebc90e62ff47f5eb591e5ca20 -- 2017-TAR/testing/topics
fi
python3 -I scripts/fetch_data.py "$E"

# 3. study-design truth + today's heuristic, from the repo's own classifier
(cd "$REPO" && uv run --frozen python "$E/scripts/design_truth.py" "$E/data/design_records.json" "$E/data/design_truth.json")

# 4. bulk laya inference (resumable jsonl)
venv/bin/python -I scripts/run_laya.py "$E" design
venv/bin/python -I scripts/run_laya.py "$E" screening

# 5. laya-serve wire samples (one noul, one choice with the evaluated 9-family question, /health)
venv/bin/python -I scripts/serve_samples.py "$E"

# 6. clean latency run (keep the machine otherwise idle)
venv/bin/python -I scripts/latency.py "$E"

# 7. arms + metrics, then results.json / summary.md, the ledger replay and the abstain curve
OMP_NUM_THREADS=1 venv/bin/python -I scripts/eval_screening.py "$E"
OMP_NUM_THREADS=1 venv/bin/python -I scripts/eval_design.py "$E"
venv/bin/python -I scripts/make_report.py "$E"
python3 -I scripts/simulate_ledger_policy.py "$E" p1_include
python3 -I scripts/simulate_ledger_policy.py "$E" p2_relevant_study
python3 -I scripts/design_abstain_curve.py "$E"
