"""Runs the command-line tool under test for the adapters count, set, types, records, status, metrics, strategy, mesh.

One run at a time: the shared lock of common.py is held while the tool works, and for R8_TOOL_REST seconds (default 2)
after it, because one run can send a few requests of its own at its own pace.
Nothing is retried and no value is repaired: an exit code other than 0 goes to "stated" with whatever was written.
"""
import fcntl, json, os, re, subprocess, time
from common import CACHE
RELEASE = os.environ["R8_TOOL"].split()  # the build under test
TRIALS = RELEASE
REST = float(os.environ.get("R8_TOOL_REST", "2"))

def tool(*arguments, stdin=None, command=RELEASE):
    """(rows, stated) of one run with --format jsonl; stated = {"exit", "stderr" (lines), "command"}."""
    environment = {k: v for k, v in os.environ.items() if k != "UV_NATIVE_TLS"}
    if "UV_NATIVE_TLS" in os.environ: environment["UV_SYSTEM_CERTS"] = os.environ["UV_NATIVE_TLS"]  # same setting, no uv warning on stderr
    name, *rest = arguments
    line = [*command, name, "--format", "jsonl", *rest]
    with open(CACHE / ".lock", "a+") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try: done = subprocess.run(line, input=stdin, stdin=None if stdin is not None else subprocess.DEVNULL, capture_output=True, text=True, encoding="utf-8", env=environment, timeout=1800)
        finally:
            time.sleep(REST); lock.seek(0); lock.truncate(); lock.write(str(time.time()))
    rows = [json.loads(row) for row in done.stdout.split("\n") if row.strip()]
    return rows, {"exit": done.returncode, "stderr": [text for text in done.stderr.split("\n") if text.strip()], "command": line[len(command):]}

def total(stated):
    """M of the tool's "N of M records", or null when it states none."""
    for text in stated["stderr"]:
        found = re.match(r"pubmed-search: (?:INCOMPLETE: )?[\d,]+ of ([\d,]+) records", text)
        if found: return int(found[1].replace(",", ""))
    return None

def years(probe):
    return [part for name in ("since", "until") if probe.get(name) is not None for part in (f"--{name}", str(probe[name]))]

def by_pmid(rows): return {str(row["pmid"]): row for row in rows if row.get("pmid")}
