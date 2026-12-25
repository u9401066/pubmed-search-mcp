"""One call of the pubmed-search command for the adapters citing, refs, shared, refcheck, quotes, fulltext and trials.

Data come from stdout as JSON lines, without change. `stated` keeps every call's arguments, exit code and stderr.
As in _cli.py, the shared lock of common.py is held while the tool works and for R8_TOOL_REST seconds (default 2) after it, so
that a second stream never adds its requests to the tool's own. A call is not repeated.
NCBI_EMAIL is the address SPEC.md prescribes: the tool names that variable on stderr for sources that need one.
"""
import fcntl, json, os, subprocess, tempfile, time
import common

RELEASE = os.environ["R8_TOOL"].split()  # the build under test
TRIALS = RELEASE
TIMEOUT = 900
REST = float(os.environ.get("R8_TOOL_REST", "2"))


class Tool:
    def __init__(self, command=RELEASE):
        self.command, self.stated = command, {"calls": []}

    def rows(self, *arguments, text=None):
        """Rows of one call; None when the tool gave no data and did not call that complete (exit 3).
        Raises when the tool rejected the call or broke. `text` is the content of the file argument "FILE"."""
        name = None
        try:
            if text is not None:
                with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False, encoding="utf-8") as file: file.write(text)
                name = file.name
            environment = {k: v for k, v in os.environ.items() if k != "UV_NATIVE_TLS"}
            if "UV_NATIVE_TLS" in os.environ: environment.setdefault("UV_SYSTEM_CERTS", os.environ["UV_NATIVE_TLS"])
            environment["NCBI_EMAIL"] = "benchmark@example.invalid"
            with open(common.CACHE / ".lock", "a+") as lock:
                fcntl.flock(lock, fcntl.LOCK_EX)
                try: done = subprocess.run([*self.command, *(name if a == "FILE" else a for a in arguments), "--format", "jsonl"],
                                           capture_output=True, encoding="utf-8", env=environment, stdin=subprocess.DEVNULL, timeout=TIMEOUT)
                finally: time.sleep(REST); lock.seek(0); lock.truncate(); lock.write(str(time.time()))
        finally:
            if name: os.unlink(name)
        self.stated["calls"].append({"arguments": list(arguments), "exit": done.returncode, "stderr": done.stderr.strip()})
        if done.returncode not in (0, 1, 3) or "Traceback (most recent call last)" in done.stderr:
            raise RuntimeError(f"exit {done.returncode}: {done.stderr.strip()[-2000:]}")
        rows = [json.loads(line) for line in done.stdout.split("\n") if line.strip()]
        return None if done.returncode == 3 and not rows else rows


def numeric(values):
    return sorted(set(values), key=int)
