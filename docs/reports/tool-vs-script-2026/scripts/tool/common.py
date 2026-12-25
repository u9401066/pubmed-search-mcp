"""Shared HTTP for the reference programs: one polite request at a time across processes, retries, a disk cache."""
import fcntl, hashlib, json, os, sys, time, urllib.error, urllib.parse, urllib.request
from pathlib import Path
ROOT = Path(__file__).resolve().parent.parent
CACHE = ROOT / "raw"; CACHE.mkdir(exist_ok=True)
STORE = Path(os.environ.get("R8_CACHE") or CACHE); STORE.mkdir(parents=True, exist_ok=True)  # responses; the lock stays in CACHE for every run
INTERVAL = float(os.environ.get("R8_INTERVAL", "1.0"))
SEED = 20261224

def _wait():
    with open(CACHE / ".lock", "a+") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX); lock.seek(0); last = float(lock.read() or 0)
        time.sleep(max(0.0, min(INTERVAL, last + INTERVAL - time.time())))
        lock.seek(0); lock.truncate(); lock.write(str(time.time()))

def fetch(url, params=None, post=False, cache=True):
    """Bytes of one response. Raises RuntimeError after five tries."""
    query = urllib.parse.urlencode(params or {}, doseq=True)
    path = STORE / hashlib.sha256(f"{post}|{url}|{query}".encode()).hexdigest()
    if cache and path.exists(): return path.read_bytes()
    error = None
    for attempt in range(5):
        _wait()
        try:
            request = urllib.request.Request(url if post or not query else f"{url}?{query}", data=query.encode() if post else None, headers={"User-Agent": "lit-eval/1.0"})
            with urllib.request.urlopen(request, timeout=90) as response: body = response.read()
            if cache:
                temporary = path.with_suffix(f".{os.getpid()}"); temporary.write_bytes(body); temporary.replace(path)
            return body
        except urllib.error.HTTPError as exc:
            error = exc
            if exc.code in (400, 404): break
        except Exception as exc: error = exc
        time.sleep(3 * (attempt + 1))
    raise RuntimeError(f"{url}: {error}")

def eutils(name, **params):
    """POST to one E-utility; pass retmode yourself. A body with an error is not cached: check it and call again."""
    return fetch(f"https://eutils.ncbi.nlm.nih.gov/entrez/eutils/{name}.fcgi", {"tool": "lit-eval", "email": "benchmark@example.invalid", **params}, post=True)

def run(answer):
    """Command line `answer IN OUT` for a function probe_input -> {"answer": {...}} (adapters add "stated"); resumable."""
    source, target = sys.argv[2:4]; done = set()
    if Path(target).exists(): done = {json.loads(line)["id"] for line in open(target, encoding="utf-8")}
    with open(target, "a", encoding="utf-8") as out:
        for line in open(source, encoding="utf-8"):
            probe = json.loads(line)
            if probe["id"] in done: continue
            try: row = {"id": probe["id"], **answer(probe["input"])}
            except Exception as exc: row = {"id": probe["id"], "error": f"{type(exc).__name__}: {exc}"}
            out.write(json.dumps(row, ensure_ascii=False) + "\n"); out.flush()
