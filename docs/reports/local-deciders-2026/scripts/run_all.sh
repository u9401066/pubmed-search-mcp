#!/usr/bin/env bash
# Reproduce the 0.17.0 local-decider measurements.
# Usage: bash run_all.sh <work dir>
#   <work dir> must already hold data/ from docs/reports/decision-model-2026/scripts/run_all.sh
#   (CLEF TAR candidates with abstracts, laya screening answers, design records and truth).
# Writes only under <work dir>; runs the scripts with the repository's environment.
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
E="$(cd "${1:?usage: run_all.sh <work dir>}" && pwd)"
REPO="${REPO:-$(cd "$HERE/../../../.." && pwd)}"
mkdir -p "$E/data/raw"
QRELS="$E/data/raw/qrel_abs_test.txt"
[ -f "$QRELS" ] || curl -sSf -o "$QRELS" \
  https://raw.githubusercontent.com/CLEF-TAR/tar/dbc13d02bb3e2f8ebc90e62ff47f5eb591e5ca20/2017-TAR/testing/qrels/qrel_abs_test.txt
echo "00ab98d18905ccb6b36daf2a6d275750953dcc94fdfe1e59a4223b5f807ab7e9  $QRELS" | sha256sum -c -
cd "$REPO"
# 1. screening: replay next_batch with the shipped rank_screening (insertion, lexical->learned, lexical+model->learned)
uv run --frozen python -I "$HERE/replay_local_deciders.py" "$E" 15
uv run --frozen python -I "$HERE/replay_local_deciders.py" "$E" 15 --abstract-qrels "$QRELS"
uv run --frozen python -I "$HERE/replay_local_deciders.py" "$E" 50
# 2. study design: in-topic and leave-one-topic-out accuracy by margin, training size, unindexed fills
uv run --frozen python -I "$HERE/eval_learned_design.py" "$E" "$E/data/learned_design.json"
