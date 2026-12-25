#!/bin/bash
# Runs every "answer" step: per family the reference, then the tool; families in at most two parallel streams. Then compares.
#
#   R8_INTERVAL=1 ./run_all.sh [family ...]      default: all 15 families
#
# R8_INTERVAL    seconds between two requests of the reference programs, over both streams together (default 1)
# R8_STREAMS     1 or 2 (default 2)
# R8_TOOL_REST   seconds of rest after each run of the tool (default: R8_INTERVAL). The tool paces its own requests; the shared lock
#                is held while it runs, so the two streams never send at the same time.
# R8_RETRY=1     first drops the rows that hold an error, so that those probes are asked again
# R8_CACHE       folder of the raw responses of this run (default out/raw). Not raw/: that is what 'generate' read, and an older
#                answer beside today's tool would look like a tool error.
#
# Resumable: start it again after a stop. Finished probes are skipped, a half-written last line is removed. Log: out/run.log.
set -u
root="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"; cd "$root" || exit 1
export R8_INTERVAL="${R8_INTERVAL:-1}"
export R8_TOOL_REST="${R8_TOOL_REST:-$R8_INTERVAL}" R8_CACHE="${R8_CACHE:-$root/out/raw}" R8_RETRY="${R8_RETRY:-0}"
streams="${R8_STREAMS:-2}"; [ "$streams" = 1 ] || streams=2
mkdir -p out/ref out/tool "$R8_CACHE"
exec 9>out/.run_all.lock; flock -n 9 || { echo "run_all.sh is already running" >&2; exit 1; }

clean() {  # removes a cut-off last line and, with R8_RETRY=1, error rows
  [ -f "$1" ] && python3 -I - "$1" <<'PY'
import json, os, sys
path, kept, dropped = sys.argv[1], [], 0
for line in open(path, encoding="utf-8"):
    try: row = json.loads(line)
    except ValueError: dropped += 1; continue
    if "error" in row and os.environ["R8_RETRY"] == "1": dropped += 1; continue
    kept.append(line if line.endswith("\n") else line + "\n")
if dropped:
    with open(path + ".new", "w", encoding="utf-8") as out: out.writelines(kept)
    os.replace(path + ".new", path); print(f"{path}: {dropped} rows dropped")
PY
  return 0
}

one() {
  local family="$1" side start code
  for side in ref tool; do
    clean "out/$side/$family.jsonl"; start=$SECONDS
    python3 -I "$side/$family.py" answer "probes/$family.jsonl" "out/$side/$family.jsonl" 2>>"out/$side/$family.err"; code=$?
    printf '%s %-9s %-4s exit %s  %4s s  %s of %s probes, %s errors\n' "$(date -u +%FT%TZ)" "$family" "$side" "$code" "$((SECONDS - start))" \
      "$(wc -l <"out/$side/$family.jsonl")" "$(wc -l <"probes/$family.jsonl")" "$(grep -c '^{"id": "[^"]*", "error"' "out/$side/$family.jsonl")" | tee -a out/run.log
  done
}
export -f one clean

# Slow and quick families alternate, so that the two streams end at about the same time.
families=("$@"); [ $# -gt 0 ] || families=(refcheck fulltext records status set types quotes citing count shared refs metrics strategy trials mesh)
printf '%s\n' "${families[@]}" | xargs -P "$streams" -I{} bash -c 'one "$1"' _ {} 9>&-
python3 -I compare.py --root "$root" | tee -a out/run.log
