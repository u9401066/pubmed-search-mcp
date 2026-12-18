#!/usr/bin/env bash
# Reproduce the R5 stopping-rule replay (docs/reports/beyond_context_r5_2026-12-18.md, section 2).
# Usage: bash run_all.sh <work dir>
#   <work dir> must already hold data/clef_topics.json from
#   docs/reports/decision-model-2026/scripts/run_all.sh (the seven evaluation topics).
# Writes only under <work dir>; runs the replay with the repository's environment.
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
E="$(cd "${1:?usage: run_all.sh <work dir>}" && pwd)"
REPO="${REPO:-$(cd "$HERE/../../../.." && pwd)}"
RAW="$E/data/raw"
mkdir -p "$RAW"
BASE=https://raw.githubusercontent.com/CLEF-TAR/tar/dbc13d02bb3e2f8ebc90e62ff47f5eb591e5ca20/2017-TAR/testing/qrels
[ -f "$RAW/qrel_content_test.txt" ] || curl -sSf -o "$RAW/qrel_content_test.txt" "$BASE/qrel_content_test.txt"
[ -f "$RAW/qrel_abs_test.txt" ] || curl -sSf -o "$RAW/qrel_abs_test.txt" "$BASE/qrel_abs_test.txt"
echo "cfe6a968968e3199a43b7974a29ad887a891c00113146414bdfb572fb5ba59f9  $RAW/qrel_content_test.txt" | sha256sum -c -
echo "00ab98d18905ccb6b36daf2a6d275750953dcc94fdfe1e59a4223b5f807ab7e9  $RAW/qrel_abs_test.txt" | sha256sum -c -
# Five large topics (1,615-5,220 candidates): titles and abstracts from PubMed (<= 3 requests/s).
[ -f "$E/data/large_topics.json" ] || python3 -I "$HERE/fetch_large_topics.py" \
  "$RAW/qrel_content_test.txt" "$RAW/qrel_abs_test.txt" "$E/data/large_topics.json"
cd "$REPO"
# Batches of 25 ranked by the shipped deciders; abstract-level decisions revealed.
uv run --frozen python -I "$HERE/replay_stopping.py" "$E/data/clef_topics.json" "$E/data/large_topics.json" \
  "$RAW/qrel_abs_test.txt" 25 "$E/data/stopping_b25.json"
