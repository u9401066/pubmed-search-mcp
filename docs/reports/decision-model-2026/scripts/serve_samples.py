"""Start laya-serve locally once, send ONE POST /v1/systemone per question type, save exact
request/response JSON plus GET /health, then stop the server.

Usage: venv/bin/python -I serve_samples.py <eval_root>
"""
from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path(sys.argv[1]).resolve()
sys.path.insert(0, str(ROOT / "scripts"))
from laya_common import design_question, record_state, screening_questions  # noqa: E402

PORT = 8765
BASE = f"http://127.0.0.1:{PORT}"


def http(method: str, path: str, body: dict | None = None):
    data = None if body is None else json.dumps(body).encode()
    req = urllib.request.Request(BASE + path, data=data, method=method,
                                 headers={"content-type": "application/json"} if data else {})
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))  # localhost: bypass proxy
    t0 = time.perf_counter()
    with opener.open(req, timeout=300) as resp:
        raw = resp.read()
        return resp.status, json.loads(raw), time.perf_counter() - t0, dict(resp.headers)


def main() -> None:
    env = dict(os.environ, LAYA_HOST="127.0.0.1", LAYA_PORT=str(PORT), LAYA_MODELS="english", LAYA_PRELOAD="1",
               LAYA_DEFAULT_MODEL="english", LAYA_THREADS=os.environ.get("EVAL_THREADS", "4"),
               LAYA_REVISION="reviewed", LAYA_MAX_LOADED="1")
    env_shown = {k: v for k, v in env.items() if k.startswith("LAYA_")}
    log = open(ROOT / "logs_serve.txt", "w")
    t_start = time.perf_counter()
    proc = subprocess.Popen([str(ROOT / "venv" / "bin" / "laya-serve")], env=env, stdout=log, stderr=subprocess.STDOUT,
                            start_new_session=True)
    try:
        health = None
        for _ in range(600):
            try:
                status, health, _, _ = http("GET", "/health")
                if status == 200 and health.get("loaded"):
                    break
            except Exception:  # noqa: BLE001
                pass
            if proc.poll() is not None:
                raise RuntimeError(f"laya-serve exited with {proc.returncode}; see logs_serve.txt")
            time.sleep(1)
        ready_s = time.perf_counter() - t_start

        clef = json.loads((ROOT / "data" / "clef_topics.json").read_text())
        topic_id = clef["meta"]["chosen"][0]
        topic = clef["topics"][topic_id]
        cand = next(c for c in topic["candidates"] if c["label"] == 1)
        noul_req = {
            "model": "english",
            "state": record_state(cand["title"], cand["abstract"]),
            "questions": screening_questions(topic["title"])["p1_include"],
        }
        design = json.loads((ROOT / "data" / "design_records.json").read_text())
        rec = next(iter(design["topics"].values()))["records"][0]
        info_path = ROOT / "data" / "laya_design_info.json"
        fams = (json.loads(info_path.read_text())["families"] if info_path.exists()
                else ["trial", "evidence_synthesis", "observational", "review", "case_report", "other"])
        choice_req = {
            "model": "english",
            "state": record_state(rec["title"], rec["abstract"]),
            "questions": design_question(fams),  # the exact question used in the bulk evaluation
        }
        samples = {"server_env": env_shown, "server_ready_seconds": ready_s,
                   "health_before": {"method": "GET", "path": "/health", "response": health}}
        for name, req in (("noul", noul_req), ("choice", choice_req)):
            status, resp, dt, headers = http("POST", "/v1/systemone", req)
            samples[name] = {"method": "POST", "path": "/v1/systemone", "request": req, "status": status,
                             "response": resp, "client_seconds": dt,
                             "response_content_type": headers.get("content-type"),
                             "source": {"pmid": cand["pmid"], "topic": topic_id, "label": cand["label"]}
                             if name == "noul" else {"pmid": rec["pmid"]}}
        status, health2, _, _ = http("GET", "/health")
        samples["health_after"] = {"method": "GET", "path": "/health", "status": status, "response": health2}
        (ROOT / "serve_samples.json").write_text(json.dumps(samples, indent=1))
        print(json.dumps(samples, indent=1)[:4000])
    finally:
        os.killpg(proc.pid, signal.SIGTERM)
        try:
            proc.wait(timeout=30)
        except subprocess.TimeoutExpired:
            os.killpg(proc.pid, signal.SIGKILL)
        print("server stopped, returncode", proc.returncode)


if __name__ == "__main__":
    main()
